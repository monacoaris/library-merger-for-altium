"""Per-part edits: set the real manufacturer part number, change ratings
(voltage, current, power, resistance, capacitance, ...), and rebuild
name / comment / description with a fixed pattern:

    MPN, Type, Package, ratings..., Manufacturer
"""
import random, re, string

# ---------------------------------------------------------------- text fields
def _get(t, key):
    m = re.search(rb"\|" + re.escape(key) + rb"=([^|]*)", t)
    return m.group(1) if m else None


def get_field(t, key):
    u = _get(t, b"%UTF8%" + key)
    if u is not None:
        return u.decode("utf-8", "replace")
    v = _get(t, key)
    return None if v is None else v.decode("cp1252", "replace")


def set_field(t, key, value):
    """replace (or add) key=value in a text record, writing the %UTF8% twin when needed"""
    value = value.replace("|", "/")
    pat = rb"\|" + re.escape(key) + rb"=[^|]*"
    if value.isascii() and _get(t, b"%UTF8%" + key) is None and len(re.findall(pat, t)) == 1:
        return re.sub(pat, lambda m: b"|" + key + b"=" + value.encode("ascii"), t)  # in place
    t = re.sub(rb"\|(?:%UTF8%)?" + re.escape(key) + rb"=[^|]*", b"", t)
    t = re.sub(rb"\|{2,}", b"|", t).rstrip(b"|")
    try:
        enc = value.encode("ascii")
        return t + b"|" + key + b"=" + enc
    except UnicodeEncodeError:
        return (t + b"|%UTF8%" + key + b"=" + value.encode("utf-8") +
                b"|" + key + b"=" + value.encode("cp1252", "replace"))


def del_field(t, key):
    return re.sub(rb"\|(?:%UTF8%)?" + re.escape(key) + rb"=[^|]*", b"", t)


# ---------------------------------------------------------------- record list ops
def _owner(t):
    v = _get(t, b"OwnerIndex")
    return int(v) if v is not None and v.lstrip(b"-").isdigit() else None


def remove_records(recs, remove):
    remove = set(remove)
    changed = True
    while changed:
        changed = False
        for i, (k, t) in enumerate(recs):
            if i not in remove and k == 0 and _owner(t) in remove:
                remove.add(i)
                changed = True
    newidx, out = {}, []
    for i, r in enumerate(recs):
        if i not in remove:
            newidx[i] = len(out)
            out.append([r[0], r[1]])
    for r in out:
        if r[0] == 0:
            o = _owner(r[1])
            if o is not None and o in newidx and newidx[o] != o:
                r[1] = re.sub(rb"\|OwnerIndex=-?\d+", b"|OwnerIndex=%d" % newidx[o], r[1], count=1)
    return out


def insert_records(recs, pos, new):
    n = len(new)
    out = []
    for r in recs:
        k, t = r
        if k == 0:
            o = _owner(t)
            if o is not None and o >= pos:
                t = re.sub(rb"\|OwnerIndex=-?\d+", b"|OwnerIndex=%d" % (o + n), t, count=1)
        out.append([k, t])
    return out[:pos] + [[0, t] for t in new] + out[pos:]


def _uid():
    return "".join(random.choice(string.ascii_uppercase) for _ in range(8))


def _rtype(t):
    return _get(t, b"RECORD")


# ---------------------------------------------------------------- values
PREFIX = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "": 1.0,
          "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}
KIND_UNIT = {"resistance": "Ω", "capacitance": "F", "inductance": "H", "voltage": "V", "zener_voltage": "V",
             "current": "A", "power": "W", "tolerance": "%", "dielectric": "", "frequency": "Hz",
             "isolation_voltage": "V", "turns_ratio": ""}
KIND_LABEL = {"resistance": "Resistance", "capacitance": "Capacitance", "inductance": "Inductance",
              "voltage": "Voltage", "zener_voltage": "Zener voltage", "current": "Current", "power": "Power",
              "tolerance": "Tolerance", "dielectric": "Dielectric", "frequency": "Frequency",
              "isolation_voltage": "Isolation voltage", "turns_ratio": "Turns ratio"}
ADDABLE = [("Voltage Rating", "voltage"), ("Current Rating", "current"), ("Power Rating", "power"),
           ("Resistance", "resistance"), ("Capacitance", "capacitance"), ("Inductance", "inductance"),
           ("Tolerance", "tolerance"), ("Zener Voltage", "zener_voltage"), ("Dielectric", "dielectric"),
           ("Frequency", "frequency"), ("Turns Ratio", "turns_ratio"), ("Isolation Voltage", "isolation_voltage"),
           ("DC Resistance", "resistance")]
TEXT_KINDS = ("dielectric", "turns_ratio")  # kept as typed, no unit maths


def parse_value(s):
    """'4.7k' / '4k7' / '100 nF' / '0.2W' -> (float, prefix, unit) or None"""
    s = (s or "").strip().replace(" ", "").replace(",", ".")
    s = s.lstrip("±+")
    m = re.match(r"^(\d+)([RkKMmunpµμ])(\d+)(.*)$", s)  # 4k7, 4R7, 2n2
    if m:
        p = "" if m.group(2) == "R" else m.group(2)
        num = float(m.group(1) + "." + m.group(3))
        unit = m.group(4)
        return num * PREFIX.get(p, 1), p, unit
    m = re.match(r"^(\d+(?:\.\d+)?|\.\d+)([pnuµμmkKMG]?)(.*)$", s)
    if not m:
        return None
    num, p, unit = float(m.group(1)), m.group(2), m.group(3)
    return num * PREFIX.get(p, 1), p, unit


def _fmt_num(x):
    s = ("%.4g" % x)
    if "e" in s:
        s = repr(x)
    return s


def format_value(val, unit, micro="µ"):
    if val == 0:
        return "0" + unit
    for p, f in (("G", 1e9), ("M", 1e6), ("k", 1e3), ("", 1), ("m", 1e-3), (micro, 1e-6), ("n", 1e-9), ("p", 1e-12)):
        if abs(val) >= f * 0.9999:
            return _fmt_num(val / f) + p + unit
    return _fmt_num(val / 1e-12) + "p" + unit


def normalize(new_text, orig_text, kind):
    """turn user input into the same style as the original parameter"""
    new_text = (new_text or "").strip()
    if not new_text or kind in TEXT_KINDS:
        return new_text
    if kind == "tolerance":
        m = re.match(r"^[±+]?\s*(\d+(?:[.,]\d+)?)\s*%?$", new_text)
        return (m.group(1).replace(",", ".") + "%") if m else new_text
    pv = parse_value(new_text)
    if pv is None:
        return new_text
    val, _, unit = pv
    if not orig_text and unit:  # no original style to follow: keep the number as typed ("1500Vrms", "0.168Ω")
        return re.sub(r"(?i)ohms?$", "Ω", re.sub(r"\s", "", new_text))
    po = parse_value(orig_text) if orig_text else None
    if not unit:
        unit = po[2] if po and po[2] else KIND_UNIT.get(kind, "")
    unit = {"ohm": "Ω", "ohms": "Ω", "Ohm": "Ω", "R": "Ω"}.get(unit, unit)
    micro = "u" if orig_text and re.search(r"\du[A-Za-zΩ]", orig_text) else "µ"
    return format_value(val, unit, micro)


def same_value(a, b, kind):
    if a.strip().lower() == b.strip().lower():
        return True
    if kind in TEXT_KINDS:
        return False
    pa, pb = parse_value(a.replace("%", "")), parse_value(b.replace("%", ""))
    if not pa or not pb:
        return False
    return abs(pa[0] - pb[0]) <= 1e-9 * max(abs(pa[0]), abs(pb[0]), 1e-30)


# ---------------------------------------------------------------- analysis
def classify_param(name, text):
    n = name.lower()
    if any(w in n for w in ("temperature", "temp ", "weight", "height", "length", "width", "thickness",
                            "partid", "part number", "lifecycle", "datasheet", "url", "rohs", "mount",
                            "package", "case", "pin count", "configuration", "manufacturer")):
        if "temperature coefficient" not in n:
            return None
    if "turns ratio" in n or n == "ratio":
        return "turns_ratio"
    if ("isolation" in n or "insulation" in n or "hipot" in n) and "voltage" in n:
        return "isolation_voltage"
    if "zener" in n and "voltage" in n:
        return "zener_voltage"
    if "tolerance" in n:
        return "tolerance"
    if "dielectric" in n or "temperature coefficient" in n or "tempco" in n:
        return "dielectric"
    if "resistance" in n or n in ("rds(on)", "rds on"):
        return "resistance"
    if "capacitance" in n:
        return "capacitance"
    if "inductance" in n:
        return "inductance"
    if "frequency" in n:
        return "frequency"
    if "voltage" in n:
        return "voltage"
    if "current" in n:
        return "current"
    if "power" in n:
        return "power"
    if n == "value":
        pv = parse_value(text)
        if pv:
            u = pv[2].lower()
            return {"Ω": "resistance", "ohm": "resistance", "f": "capacitance", "h": "inductance",
                    "v": "voltage", "a": "current", "w": "power"}.get(u)
    return None


TYPES = [("Zener Diode", r"zener"), ("TVS Diode", r"\btvs\b|transient voltage"),
         ("Schottky Diode", r"schottky|\bsky\.? rect"),
         ("LED", r"\bled\b"), ("Diode", r"diode|rectifier|\brect\b"), ("MOSFET", r"mosfet"),
         ("Transistor", r"transistor|\bbjt\b|\bigbt\b"), ("Resistor", r"resistor"), ("Capacitor", r"capacitor"),
         ("Transformer", r"transformer"), ("Inductor", r"inductor|choke"), ("Ferrite Bead", r"ferrite bead|\bbead\b"), ("Crystal", r"crystal|resonator"),
         ("Fuse", r"\bfuse\b"), ("Connector", r"connector|header|terminal block"),
         ("Voltage Regulator", r"regulator|\bldo\b"), ("Op-Amp", r"op.?amp|operational amplifier"),
         ("MPPT Controller", r"mppt"), ("Gate Driver", r"gate driver"), ("Microcontroller", r"microcontroller|\bmcu\b"),
         ("IC", r"\bisolator\b|integrated circuit|\bic\b|transceiver|comparator|\bamplifier\b|converter|controller|"
                r"\bdriver\b|sensor|\binterface\b|\bmultiplexer\b|\beeprom\b|\bmemory\b|\bpmic\b")]
PASSIVE = {"Resistor", "Capacitor", "Inductor", "Ferrite Bead"}
# integrated circuits: their downloaded symbol is kept and its pin numbers are hidden by default
IC_TYPES = {"IC", "Voltage Regulator", "Op-Amp", "MPPT Controller", "Gate Driver", "Microcontroller"}
TYPE_KINDS = {
    "Resistor": ["resistance", "tolerance", "power", "voltage"],
    "Capacitor": ["capacitance", "voltage", "tolerance", "dielectric"],
    "Inductor": ["inductance", "current", "resistance", "tolerance"],
    "Ferrite Bead": ["resistance", "current"],
    "Zener Diode": ["zener_voltage", "power", "tolerance"],
    "TVS Diode": ["voltage", "power"],
    "MOSFET": ["voltage", "current", "resistance"],
    "Transformer": ["turns_ratio", "inductance", "resistance", "isolation_voltage", "current", "power", "frequency"],
}
DEFAULT_KINDS = ["zener_voltage", "resistance", "capacitance", "inductance", "voltage", "current", "power",
                 "tolerance", "dielectric", "frequency", "turns_ratio", "isolation_voltage"]
# offered in the Manufacturer drop-down (free text is still allowed); "" = none
MFR_CHOICES = ["", "Analog Devices", "Coilcraft", "EPC", "Hoelzle", "Huber+Suhner", "Infineon Technologies", "NXP",
               "Onsemi", "Phoenix Contact", "STMicroelectronics", "TDK", "TE Connectivity", "Vishay",
               "Würth Elektronik"]
MFR_ALIASES = {"infineon": "Infineon Technologies", "würth": "Würth Elektronik", "wurth": "Würth Elektronik",
               "wurth elektronik": "Würth Elektronik", "onsemi": "Onsemi", "on semiconductor": "Onsemi",
               "st microelectronics": "STMicroelectronics", "huber suhner": "Huber+Suhner", "hölzle": "Hoelzle",
               "efficient power conversion": "EPC", "nxp semiconductors": "NXP"}
MANUFACTURERS = ["Vishay", "Texas Instruments", "Analog Devices", "Murata", "Yageo", "Samsung", "TDK", "KEMET",
                 "Nexperia", "onsemi", "ON Semiconductor", "Infineon", "STMicroelectronics", "Microchip", "Rohm",
                 "ROHM", "Panasonic", "Bourns", "Diodes Incorporated", "Littelfuse", "Würth", "Wurth", "KYOCERA AVX",
                 "AVX", "Toshiba", "Renesas", "NXP", "Maxim", "Coilcraft", "Taiyo Yuden", "Molex", "TE Connectivity",
                 "Amphenol", "JST", "Wolfspeed", "Alpha & Omega", "Monolithic Power", "Richtek", "Eaton",
                 "Susumu", "Stackpole", "Walsin", "Kingbright", "Lite-On", "Torex", "Allegro", "Silicon Labs",
                 "Hoelzle", "Hölzle", "Huber+Suhner", "Huber Suhner", "Phoenix Contact", "Würth Elektronik",
                 "Wurth Elektronik", "Infineon Technologies", "Efficient Power Conversion", "EPC"]


# product-series names that give the manufacturer away when its name is not written anywhere
MFR_SERIES = [(r"(?<![A-Za-z0-9])(WE|WPME|WR|WL|WA|WP|WCAP|WPMDH)-[A-Z0-9]", "Würth Elektronik")]


def canonical_manufacturer(name):
    """map spellings of the standard manufacturers onto the drop-down spelling"""
    n = (name or "").strip()
    low = n.lower()
    for c in MFR_CHOICES:
        if c and c.lower() == low:
            return c
    return MFR_ALIASES.get(low, n)


def find_manufacturer(text):
    low = (text or "").lower()
    for m in sorted(set(MANUFACTURERS + [c for c in MFR_CHOICES if c]), key=len, reverse=True):
        if re.search(r"(?<![\w+])" + re.escape(m.lower()) + r"(?![\w+])", low):
            return canonical_manufacturer(m)
    for rx, m in MFR_SERIES:
        if re.search(rx, text or ""):
            return m
    return ""


# part-number patterns of the manufacturers (first match wins; only used when no name is found in the part).
# Multi-sourced generic numbers (LM317, BAT54, SMBJ..., 1N4148...) are deliberately not listed.
MFR_MPN = [
    (r"-(G3|E3|M3|HE3|GS08|GS18)(\b|_|/)", "Vishay"),                       # Vishay finish suffixes
    (r"^(CRCW|TNPW|IHLP|SIR\d|SIS\d|SQJ|SQS|SUD\d|VS-|SI\d{4}[A-Z]{0,3}-T1)", "Vishay"),
    (r"^(LTC?|LTM|ADP|ADUM|ADM|ADR|ADA|AD\d|ADL|HMC|MAX\d|DS\d{4}|LT\d)", "Analog Devices"),
    (r"^(TPS|TLV|OPA|INA\d|UCC|BQ\d|DRV\d|TCAN|ISO\d{4}|CSD\d|LMR\d|LMZ|LMG\d|MSP430|SN74|SN65|TMS320|"
     r"AMC\d|TMP\d|ADS\d{4}|DAC\d|LMV\d|LMH\d|TLC\d|THS\d)", "Texas Instruments"),
    (r"^(STM32|STM8|STP\d|STD\d|STL\d|STB\d|STF\d|STW\d|L78|L79|VIPER|LSM\d|LIS\d|STGAP|STSPIN|LD39|LDK)",
     "STMicroelectronics"),
    (r"^(IRF|IRL|IRS\d|IR\d{4}|IPB|IPD|IPP|IPW|IPT|IPA\d|IPL|IAUC|BSC\d|BSZ|TLE\d|TLF|XMC\d|1ED|2ED|IKW|IGW|"
     r"BTS\d|BTN\d|CY8C|CY7C|IMW|IMZ)", "Infineon Technologies"),
    (r"^(NCP\d|NCV\d|NTD\d|NTMFS|NVMFS|NTB|NVD|FDMS|FDD\d|FDB\d|FQP|FAN\d|MC33\d|MC34\d|NSR\d|NUP\d|NIS\d)",
     "Onsemi"),
    (r"^(LPC\d|S32K|TJA\d|MK[LV]?\d|MC9S|MIMX|PCA9|PCF\d|PCAL)", "NXP"),
    (r"^(EPC\d{4})", "EPC"),
    (r"^(XAL|XEL|XGL|XFL|XPL|LPS\d|MSS\d|LPD\d|DO\d{4}|SER\d|MSD\d|PFL\d|SLC\d|YA\d{4}|ZA\d{4}|PA\d{4}|POE\d|"
     r"LPR\d|ML\d{3}PY|0402HP|0603HP|0805HP)", "Coilcraft"),
    (r"^(7\d{8,9}|8\d{11}|6\d{11}|1801\d{7}[A-Z]?)$", "Würth Elektronik"),      # numeric Würth order codes
    (r"^(\d-\d{6,7}-\d|\d{6,7}-\d)$", "TE Connectivity"),                        # 1-2834011-5, 282836-2
    (r"^(MSTB|MKDS|FRONT-MSTB|PTSM|SPT\s|FK-MC|MC\s?1,5|PT\s?1,5)", "Phoenix Contact"),
    (r"^\d{2}_(SMA|SMB|MMCX|MCX|QMA|SMP|N)_", "Huber+Suhner"),
    (r"^(C\d{4}X[5-8][RST]|CGA\d|CGJ\d|MLF\d|VLS\d|SPM\d|B\d{5}[A-Z]|ACM\d|CLF\d|NTCG|MPZ\d|MMZ\d|TFM\d)", "TDK"),
    (r"^(GRM\d|GCM\d|GJM\d|GCJ\d|LQM\d|LQH\d|LQW\d|BLM\d|DFE\d|NFM\d|NCP15)", "Murata"),
    (r"^(RC\d{4}[FJ]R|RT\d{4}[BDF]R|CC\d{4}[KMJ]R|AC\d{4}[FJ]R)", "Yageo"),
    (r"^(CL\d{2}[A-C]\d)", "Samsung"),
    (r"^(ERJ-?|ECA-?|EEE-?|EEU-?|ERA-?|ETQ-?|EEH-?)", "Panasonic"),
    (r"^(SRR\d|SRN\d|SRP\d|SRU\d|PEC\d|CDSOT|TBU-|SM712)", "Bourns"),
    (r"^(PIC\d|ATMEGA|ATTINY|ATSAM|MCP\d|LAN\d{4}|KSZ\d|DSPIC)", "Microchip"),
    (r"^(DMN\d|DMP\d|DMG\d|SBR\d|PAM\d|AP\d{4}|AZ\d{4}|DMT\d)", "Diodes Incorporated"),
    (r"^(PSMN|BUK\d|PMV\d|PMEG|PESD|74LVC|74HC|74AHC)", "Nexperia"),
    (r"^(BD\d{4,}|BM\d{4}|SCT\d|RGT\d|MCR\d{2}|ESR\d{2}|RB\d{3}|RSX\d|RFN\d)", "Rohm"),
    (r"^(TPH\d|TPN\d|TK\d|SSM\d|TC7|TLP\d|TPW\d)", "Toshiba"),
    (r"^(ISL\d|RAA\d|R5F|R7F|HIP\d)", "Renesas"),
    (r"^(MP\d{4}|MPQ\d|MPM\d)", "Monolithic Power"),
    (r"^(C3M\d|C2M\d|CAB\d|CPM\d|E3M\d)", "Wolfspeed"),
    (r"^(ACS\d{3}|A\d{4}[A-Z]{3})", "Allegro"),
    (r"^(CP210|EFM32|EFR32|SI86\d|SI82\d|SI88\d)", "Silicon Labs"),
    (r"^(LTST-|LTL-)", "Lite-On"),
    (r"^(S\d+B-|B\d+B-|SM\d+B-|BM\d+B-)", "JST"),
]


def manufacturer_from_mpn(mpn):
    m = (mpn or "").strip().upper()
    for rx, name in MFR_MPN:
        if re.search(rx, m):
            return name
    return ""


# package codes inside part numbers (Analog Devices/Linear: LT8301ES5#..., TI: TPS62130RGTR)
_ADI_PKG = {"S5": "TSOT-23-5", "TS5": "TSOT-23-5", "S6": "TSOT-23-6", "TS6": "TSOT-23-6", "S8": "SOIC-8",
            "MS8": "MSOP-8", "MS8E": "MSOP-8-EP", "MS": "MSOP-10", "MSE": "MSOP-EP", "MS10": "MSOP-10",
            "DD": "DFN", "DDB": "DFN", "DC": "DFN", "DCB": "DFN", "UF": "QFN", "UD": "QFN", "UDC": "QFN",
            "UH": "QFN", "FE": "TSSOP-EP", "GN": "SSOP", "SW": "SOIC-W", "V": "LQFN", "Y": "BGA", "DE": "DFN"}
_TI_PKG = {"DBV": "SOT-23", "DCK": "SC-70", "DGK": "VSSOP-8", "DGS": "VSSOP-10", "DRL": "SOT-563",
           "DDC": "SOT-23-THIN", "DRV": "WSON-6", "DSG": "WSON-8", "PW": "TSSOP", "PWP": "HTSSOP", "DGN": "HVSSOP",
           "DDA": "SO-PowerPAD", "RGT": "VQFN-16", "RGW": "VQFN-20", "RTE": "WQFN-16", "RGE": "VQFN-24",
           "RHB": "VQFN-32", "DW": "SOIC-W", "DBZ": "SOT-23", "DYY": "SOT-23-THIN", "YZF": "DSBGA", "DRC": "VSON-10"}


def package_from_mpn(mpn, manufacturer=""):
    m = (mpn or "").strip().upper()
    if manufacturer == "Analog Devices" or re.match(r"^LT[CM]?\d", m):
        # letters after the number = grade/options + package code: LT8301JS5, LTC3588EMSE-1, LTC6655BHMS8
        g = re.match(r"^LT[CM]?\d{3,4}(?:-\d+)?([A-Z]+\d{0,2}E?)", m)
        if g:
            block = g.group(1)
            for i in range(len(block)):
                if block[i:] in _ADI_PKG:
                    return _ADI_PKG[block[i:]]
    if manufacturer == "Texas Instruments" or re.match(r"^(TPS|TLV|OPA|INA|UCC|LMR|LMZ|DRV|ISO|TMP|AMC)", m):
        # package code at the end, optionally followed by the reel letter R/T: TPS62130RGTR, INA240A1PWR
        tail = re.sub(r"Q1$", "", m)
        for t in ((tail[:-1],) if tail[-1:] in ("R", "T") else ()) + (tail,):
            for n in (3, 2):
                if len(t) > n and t[-n:] in _TI_PKG:
                    return _TI_PKG[t[-n:]]
    return ""


_IPC_SIZE = {"0603": "0201", "1005": "0402", "1608": "0603", "2012": "0805", "3216": "1206", "3225": "1210",
             "4532": "1812", "5025": "2010", "6332": "2512"}


def package_from_ipc(fp):
    """IPC-7351 footprint names: SOT95P280X100-5N -> SOT-23-5, RESC1608X55N -> 0603, SOIC127P600X175-8N -> SOIC-8"""
    f = (fp or "").upper()
    m = re.search(r"(RES|CAP|IND|LED|DIO|FUS)[CM](\d{4})X", f)
    if m and m.group(2) in _IPC_SIZE:
        return _IPC_SIZE[m.group(2)]
    m = re.search(r"SOT(\d+)P\d+X\d+-(\d+)N?", f)
    if m:
        base = {"95": "SOT-23", "65": "SC-70", "50": "SOT-563"}.get(m.group(1), "SOT")
        return base if m.group(2) == "3" and base == "SOT-23" else "%s-%s" % (base, m.group(2))
    m = re.search(r"(SOIC|SOP|QFN|DFN|SON|QFP|BGA)(\d+)P(\d+)X(\d+)(?:X\d+)?-(\d+)N?", f)
    if m:
        kind, pitch, w, n = m.group(1), m.group(2), int(m.group(3)), int(m.group(5))
        if kind == "SOP":
            kind = "TSSOP" if pitch == "65" and w >= 600 else "MSOP" if w < 550 else "SOP"
        if kind in ("QFN", "DFN", "SON") and n % 2:
            n -= 1  # odd count = exposed pad included
        return "%s-%d" % (kind, n)
    m = re.search(r"SOD(\d{4})X", f)
    if m:
        return {"3716": "SOD-123", "3718": "SOD-123", "2513": "SOD-323", "2512": "SOD-323",
                "1608": "SOD-523", "1006": "SOD-882"}.get(m.group(1), "")
    return ""


# ---------------------------------------------------------------- values written only in the description
_PFX = r"([pnuµμmkKMGUNP]?)"
_UNIT = r"(Vrms|VRMS|Vac|VAC|Vdc|VDC|VIN|Vin|V|A|W|Ω|Ohms?|OHMS?|ohms?|F|H|Hz|HZ|%)(?![A-Za-z])"
_NUM = r"(\d+(?:[.,]\d+)?)"
_PAIR_RX = re.compile(r"(?<![\w.:])" + _NUM + r"\s?:\s?" + _NUM + r"\s?" + _PFX + _UNIT)  # 0.168:0.168Ohm
_VAL_RX = re.compile(r"(?<![\w.:])" + _NUM + r"\s?" + _PFX + _UNIT)                        # 150V, 3A
_RATIO_RX = re.compile(r"(?<![\w.:])(\d+(?:\.\d+)?)\s?:\s?(\d+(?:\.\d+)?)(?![\w.:])")      # 1:1
_PKG_RX = re.compile(r"(?<![A-Za-z0-9-])(SOD-?\d{2,3}[A-Z]{0,2}|SOT-?\d{2,3}(?:-\d{1,2})?|SM[ABCFP]|"
                     r"DO-?\d{2,3}[A-Z]{0,2}|TO-?\d{2,3}[A-Z]{0,2}|(?:[TVUW]?QFN|[TVUW]?DFN|SOIC|[HT]?SSOP|MSOP|"
                     r"[LT]?QFP|BGA|[WVU]?SON|PowerPAK|D2PAK|DPAK)(?:-?\d{1,3}(?:[A-Z]{1,3}(?![A-Za-z]))?)?|"
                     r"0201|0402|0603|0805|1206|1210|1812|2010|2512)(?![A-Za-z0-9-])", re.I)  # SOIC-8NB, SOD-323


def _unit_kind(unit, type_):
    u = unit.lower()
    if u.startswith("v"):
        if type_ == "Transformer" and u in ("vrms", "vac"):
            return "isolation_voltage"
        return "zener_voltage" if type_ == "Zener Diode" else "voltage"
    if u.startswith("ohm") or u == "ω":
        return "resistance"
    return {"a": "current", "w": "power", "f": "capacitance", "h": "inductance", "hz": "frequency",
            "%": "tolerance"}[u]


def _clean_value(num, pfx, unit):
    """'150','M','A' -> '150mA' (catalogue text is often all caps)"""
    num = num.replace(",", ".")
    if pfx in ("U", "N", "P"):
        pfx = pfx.lower()
    if pfx == "M" and unit.upper() in ("A", "W", "V"):
        pfx = "m"
    u = unit.lower()
    if u.startswith("ohm"):
        unit = "Ω"
    elif u == "hz":
        unit = "Hz"
    elif u == "vin":
        unit = "V"
    elif u in ("vrms", "vac", "vdc"):
        unit = "V" + u[1:]
    return num + pfx + unit


def description_ratings(desc, type_, have_kinds=()):
    """ratings that are only written in the description, as [[name, kind, value], ...];
    kinds already present as parameters are skipped"""
    names = {k: n for n, k in reversed(ADDABLE)}
    names["resistance"] = "DC Resistance" if type_ in ("Transformer", "Inductor") else "Resistance"
    have = set(have_kinds)
    out = []
    text = desc or ""

    def add(name, kind, value):
        if kind not in have:
            have.add(kind)
            out.append([name, kind, value])

    for m in _PAIR_RX.finditer(text):  # primary : secondary
        a, b, pfx, unit = m.groups()
        kind = _unit_kind(unit, type_)
        label = names.get(kind, KIND_LABEL[kind])
        if float(a.replace(",", ".")) == float(b.replace(",", ".")):
            add(label, kind, _clean_value(a, pfx, unit))
        elif kind not in have:
            have.add(kind)
            out.append(["Primary " + label, kind, _clean_value(a, pfx, unit)])
            out.append(["Secondary " + label, kind, _clean_value(b, pfx, unit)])
    text = _PAIR_RX.sub(" ", text)
    if type_ == "Transformer":
        m = _RATIO_RX.search(text)
        if m:
            add("Turns Ratio", "turns_ratio", "%s:%s" % m.groups())
    text = _RATIO_RX.sub(" ", text)
    for m in _VAL_RX.finditer(text):
        num, pfx, unit = m.groups()
        kind = _unit_kind(unit, type_)
        name = "Max Input Voltage" if unit.lower() == "vin" else names.get(kind, KIND_LABEL[kind])
        add(name, kind, _clean_value(num, pfx, unit))
    return out


def description_package(desc):
    m = _PKG_RX.search(desc or "")
    return m.group(1).upper() if m else ""
MPN_NAMES = ("manufacturer part number", "manufacturer part number 1", "mpn", "part number", "mfr part number")
MFR_NAMES = ("manufacturer", "manufacturer 1", "mfr", "manufacturer name")
PKG_NAMES = ("case/package", "package", "package / case", "case", "case code", "package type", "package/case")
SUPPLIER_LINK_NAMES = ("nexarpartid", "supplier 1", "supplier part number 1", "supplier", "supplier part number",
                       "octopart url", "octopartid")


class Row:
    def __init__(self, kind, orig):
        self.kind, self.orig, self.names = kind, orig, []

    @property
    def primary(self):
        return any(not re.match(r"^(max|min|peak|typ)\b", n.lower()) and
                   not any(w in n.lower() for w in ("leakage", "surge", "junction", "impedance", "reverse leakage"))
                   for n in self.names)


class Analysis:
    def __init__(self, records, libref):
        self.libref = libref
        self.params = []  # (index, name, text)
        r0 = records[0][1]
        self.desc = get_field(r0, b"ComponentDescription") or ""
        for i, (k, t) in enumerate(records):
            if k == 0 and _rtype(t) == b"41":
                self.params.append((i, get_field(t, b"Name") or "", get_field(t, b"Text") or ""))
        p = {n.lower(): v for _, n, v in self.params}
        self.comment = p.get("comment", "")
        self.mpn = next((p[n] for n in MPN_NAMES if p.get(n) not in (None, "", "*")), None)
        if not self.mpn:
            c = self.comment
            self.mpn = c if c and c != "*" and not c.startswith("=") else libref
        self.footprints = [(get_field(t, b"ModelName") or "") for k, t in records
                           if k == 0 and _rtype(t) == b"45" and (_get(t, b"ModelType") or b"").upper() == b"PCBLIB"]
        self.n_pins = sum(1 for k, t in records if (k != 0 and t[:4] == b"\x02\x00\x00\x00") or
                          (k == 0 and _rtype(t) == b"2"))
        # the vault knows the manufacturer, the file often does not: look at description and footprint names
        self.manufacturer = canonical_manufacturer(
            next((p[n] for n in MFR_NAMES if p.get(n) not in (None, "", "*")), ""))
        if not self.manufacturer:
            self.manufacturer = (find_manufacturer(" ".join([self.desc] + self.footprints))
                                 or manufacturer_from_mpn(self.mpn) or manufacturer_from_mpn(self.comment))
        self.package = (next((p[n] for n in PKG_NAMES if p.get(n) not in (None, "", "*")), "")
                        or description_package(self.desc)
                        or package_from_mpn(self.mpn, self.manufacturer)
                        or next((pk for pk in map(package_from_ipc, self.footprints) if pk), "")
                        or next((pk for pk in map(description_package, self.footprints) if pk), ""))
        hay = (self.desc + " " + " ".join(n for _, n, _ in self.params)).lower()
        self.type = next((t for t, rx in TYPES if re.search(rx, hay)), "")
        if not self.type:
            kinds = {classify_param(n, v) for _, n, v in self.params}
            self.type = ("Resistor" if "resistance" in kinds and "capacitance" not in kinds else
                         "Capacitor" if "capacitance" in kinds else "Inductor" if "inductance" in kinds else
                         "IC" if self.n_pins >= 5 else "")
        self.rows = []
        for _, n, v in self.params:
            kind = classify_param(n, v)
            if not kind or not v or v == "*":
                continue
            row = next((r for r in self.rows if r.kind == kind and same_value(r.orig, v, kind)), None)
            if row is None:
                row = Row(kind, v)
                self.rows.append(row)
            row.names.append(n)
        # values only written in the description (e.g. "1:1, 0.168:0.168Ohm, 1500Vrms") -> suggested ratings
        self.desc_ratings = description_ratings(self.desc, self.type, {r.kind for r in self.rows})


# ---------------------------------------------------------------- the edit
class PartEdit:
    def __init__(self, an):
        self.mpn = an.mpn
        self.manufacturer = an.manufacturer
        self.libref = an.mpn
        self.type = an.type
        self.package = an.package
        self.values = {}          # row index -> new value text
        self.added = [list(x) for x in an.desc_ratings]  # [name, kind, value]; pre-filled from description
        self.comment = None       # None = automatic
        self.description = None   # None = automatic
        self.hide_pin_numbers = None  # None = automatic (hidden for ICs), True / False = your choice
        self.touched = False      # user edited -> saved to _merger_edits.json

    def to_dict(self):
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, an, d):
        e = cls(an)
        detected = {k: getattr(e, k) for k in ("manufacturer", "package", "type")}
        for k, v in d.items():
            if k == "values":
                v = {int(a): b for a, b in v.items()}
            setattr(e, k, v)
        # a field saved empty is filled by today's detection (it may have improved since); filled ones are yours
        for k, v in detected.items():
            if not (getattr(e, k) or "").strip() and v:
                setattr(e, k, v)
        return e


def hides_pin_numbers(e):
    """pin numbers hidden on a kept (downloaded) symbol?"""
    return e.hide_pin_numbers if e.hide_pin_numbers is not None else e.type in IC_TYPES


def new_value(an, e, i):
    r = an.rows[i]
    v = e.values.get(i)
    return normalize(v, r.orig, r.kind) if v not in (None, "") else r.orig


def ratings_for_description(an, e):
    kinds = TYPE_KINDS.get(e.type, DEFAULT_KINDS)
    items = [(r.kind, new_value(an, e, i), r.primary) for i, r in enumerate(an.rows)]
    items += [(k, normalize(v, "", k), True) for _, k, v in e.added if v]
    out = []
    for kind in kinds:
        cand = [v for k, v, prim in items if k == kind and prim] or (
            [v for k, v, prim in items if k == kind] if kind in TYPE_KINDS.get(e.type, []) else [])
        if cand:
            v = cand[0]
            out.append(("±" + v) if kind == "tolerance" and not v.startswith("±") else v)
    return out


def auto_description(an, e):
    parts = [e.mpn, e.type, e.package] + ratings_for_description(an, e) + [e.manufacturer]
    return ", ".join(p.strip() for p in parts if p and p.strip())


def auto_comment(an, e):
    if e.type in PASSIVE:
        kind = {"Resistor": "resistance", "Capacitor": "capacitance", "Inductor": "inductance",
                "Ferrite Bead": "resistance"}[e.type]
        vals = [new_value(an, e, i) for i, r in enumerate(an.rows) if r.kind == kind]
        vals += [normalize(v, "", k) for _, k, v in e.added if k == kind and v]
        if vals:
            v = vals[0]
            return v[:-1] if v.endswith("Ω") else v
    return e.mpn


def final_texts(an, e):
    return (e.comment if e.comment not in (None, "") else auto_comment(an, e),
            e.description if e.description not in (None, "") else auto_description(an, e))


def mpn_changed(an, e):
    return e.mpn.strip().upper() != (an.mpn or "").strip().upper()


VAULT_FIELDS = (b"VaultGUID", b"ItemGUID", b"RevisionGUID", b"SymbolVaultGUID", b"SymbolItemGUID",
                b"SymbolRevisionGUID", b"VaultHRID")


def detach_vault(records):
    """cut the link to Altium's content vault so the part belongs to the library it is in
    (Properties > Source then shows that library, and Altium never 'updates' it back from the vault)"""
    recs = [[k, t] for k, t in records]
    t = recs[0][1]
    for k in VAULT_FIELDS:
        t = del_field(t, k)
    recs[0][1] = set_field(t, b"SourceLibraryName", "*")
    return recs


def is_vault_linked(records):
    t = records[0][1]
    return any(_get(t, k) not in (None, b"") for k in VAULT_FIELDS) or _get(t, b"SourceLibraryName") not in (
        None, b"", b"*")


def apply_edit(records, an, e):
    """returns new record list with the edit applied"""
    recs = [[k, t] for k, t in records]
    comment, desc = final_texts(an, e)
    changed_mpn = mpn_changed(an, e)

    # header record
    t = recs[0][1]
    t = set_field(t, b"LibReference", e.libref)
    t = set_field(t, b"ComponentDescription", desc)
    if _get(t, b"DesignItemId") is not None:
        t = set_field(t, b"DesignItemId", e.libref)
    recs[0][1] = t  # vault link: removed for every merged part by detach_vault()

    # rating values
    targets = {}
    for i, r in enumerate(an.rows):
        nv = new_value(an, e, i)
        if nv != r.orig:
            for n in r.names:
                targets[n.lower()] = nv
    if e.package != an.package:
        for n in PKG_NAMES:
            targets[n] = e.package
    targets["comment"] = comment
    have = set()
    remove = set()
    for i, (k, t) in enumerate(recs):
        if k != 0 or _rtype(t) != b"41":
            continue
        n = (get_field(t, b"Name") or "").lower()
        if changed_mpn and n in SUPPLIER_LINK_NAMES:
            remove.add(i)
            continue
        if n in MPN_NAMES:
            recs[i][1] = set_field(t, b"Text", e.mpn)
            have.add("mpn")
        elif n in MFR_NAMES:
            recs[i][1] = set_field(t, b"Text", e.manufacturer)
            have.add("mfr")
        elif n in targets:
            recs[i][1] = set_field(t, b"Text", targets[n])
        have.add(n)
    if remove:
        recs = remove_records(recs, remove)

    # new parameters
    newp = []
    if "mfr" not in have and e.manufacturer:
        newp.append(("Manufacturer", e.manufacturer))
    if "mpn" not in have and e.mpn:
        newp.append(("MPN", e.mpn))
    for name, kind, v in e.added:
        if v and name.lower() not in have:
            newp.append((name, normalize(v, "", kind)))
    if newp:
        tmpl = next((t for k, t in recs if k == 0 and _rtype(t) == b"41" and _get(t, b"IsHidden") == b"T"), None)
        if tmpl is None:
            tmpl = b"|RECORD=41|OwnerPartId=-1|Color=8388608|FontID=1|IsHidden=T|Name=X|Text=X|UniqueID=X"
        tmpl = del_field(del_field(tmpl, b"IndexInSheet"), b"OwnerIndex")
        pos = next((i for i, (k, t) in enumerate(recs) if k == 0 and _rtype(t) == b"44"), len(recs))
        new = []
        for name, val in newp:
            r = set_field(set_field(set_field(tmpl, b"Name", name), b"Text", val), b"UniqueID", _uid())
            new.append(r)
        recs = insert_records(recs, pos, new)
    return ace_parameters(recs)


def ace_parameters(records):
    """keep the parameters the way ace_shared_library has them: Comment, MPN, Manufacturer, Value, Package and
    the ratings (voltage, current, tolerance...). MPN / manufacturer / package aliases get one name each;
    supplier links, dimensions, temperatures, RoHS, unnamed parameters... are removed."""
    recs = [[k, t] for k, t in records]
    canon = [(MPN_NAMES, "MPN"), (MFR_NAMES, "Manufacturer"), (PKG_NAMES, "Package")]
    seen, remove = set(), set()
    for i, (k, t) in enumerate(recs):
        if k != 0 or _rtype(t) != b"41":
            continue
        name = (get_field(t, b"Name") or "").strip()
        n = name.lower()
        target = next((c for names, c in canon if n in names), None)
        if target:
            if target in seen or (get_field(t, b"Text") or "").strip() in ("", "*"):
                remove.add(i)
            else:
                seen.add(target)
                if name != target:
                    recs[i][1] = set_field(t, b"Name", target)
        elif n in ("comment", "value") or (n and classify_param(name, get_field(t, b"Text") or "")):
            continue
        else:
            remove.add(i)
    return remove_records(recs, remove) if remove else recs
