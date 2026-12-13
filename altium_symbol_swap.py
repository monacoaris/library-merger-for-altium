"""Swap a downloaded schematic symbol for one of your own template symbols
(e.g. GeneralSchLib.SchLib), mapping pins BY FUNCTION (anode/cathode, G/D/S, +/-)
and verifying that every footprint pad still connects to the right pin.

If no template fits, or anything cannot be verified, the downloaded symbol is kept.
"""
import json, os, re, struct

import altium_part_edit as pe

# ====================================================================== pins
GRAPHIC_RECORDS = {b"3", b"4", b"5", b"6", b"7", b"8", b"9", b"10", b"11", b"12", b"13", b"14", b"28", b"30"}
FONT_KEYS = (b"FontName", b"Size", b"Rotation", b"Bold", b"Italic", b"Underline", b"StrikeOut")


def _pstr(b, p):
    n = b[p]
    return b[p + 1:p + 1 + n].decode("cp1252", "replace"), p + 1 + n


class Pin:
    """a pin record; idx = position in the record list, ordinal = n-th pin"""
    def __init__(self, idx, ordinal, kind, payload):
        self.idx, self.ordinal, self.kind = idx, ordinal, kind
        if kind != 0:           # binary pin
            b = payload
            p = 4 + 1
            self.part = struct.unpack_from("<h", b, p)[0]; p += 2
            p += 1 + 4
            _, p = _pstr(b, p)
            p += 2
            self._flags_at = p
            self.flags = b[p]; p += 1
            self.length = struct.unpack_from("<h", b, p)[0]; p += 2
            self.x, self.y = struct.unpack_from("<hh", b, p); p += 4
            p += 4
            self._name_at = p
            self.name, p = _pstr(b, p)
            self._des_at = p
            self.des, p = _pstr(b, p)
        else:                   # text pin (older libraries)
            t = payload
            self.part = int(pe._get(t, b"OwnerPartId") or 1)
            self.flags = int(pe._get(t, b"PinConglomerate") or 0)
            self.length = int(pe._get(t, b"PinLength") or 0)
            self.x = int(pe._get(t, b"Location.X") or 0)
            self.y = int(pe._get(t, b"Location.Y") or 0)
            self.name = pe.get_field(t, b"Name") or ""
            self.des = pe.get_field(t, b"Designator") or ""
        self.rot = self.flags & 3
        self.name_visible = bool(self.flags & 0x08)


def is_pin(kind, t):
    if kind != 0:
        return len(t) >= 4 and struct.unpack_from("<i", t, 0)[0] == 2
    return pe._rtype(t) == b"2"


def parse_pins(records):
    pins = []
    for i, (k, t) in enumerate(records):
        if is_pin(k, t):
            pins.append(Pin(i, len(pins), k, t))
    return pins


PIN_DES_VISIBLE = 0x10   # pin flag: show the pin number (designator); 0x08 = show the pin name


def hide_pin_numbers(records):
    """hide the pin numbers of every pin (pin names stay as they are)"""
    out = []
    for k, t in records:
        if is_pin(k, t):
            if k == 0:
                f = int(pe._get(t, b"PinConglomerate") or 0)
                t = pe.set_field(t, b"PinConglomerate", str(f & ~PIN_DES_VISIBLE))
            else:
                at = Pin(0, 0, k, t)._flags_at
                t = t[:at] + bytes([t[at] & ~PIN_DES_VISIBLE]) + t[at + 1:]
        out.append([k, t])
    return out


# IC body style (as in the Altium Manufacturer Part Search ICs): dark-red border, light-yellow solid fill,
# smallest border width (no LineWidth field)
IC_BORDER_COLOR = "128"
IC_FILL_COLOR = "11599871"


def style_ic_body(records):
    """give every body rectangle (plain and rounded) the standard IC border, fill and smallest line width"""
    out = []
    for k, t in records:
        if k == 0 and pe._rtype(t) in (b"14", b"10"):
            t = pe.del_field(t, b"LineWidth")
            t = pe.set_field(t, b"Color", IC_BORDER_COLOR)
            t = pe.set_field(t, b"AreaColor", IC_FILL_COLOR)
            t = pe.set_field(t, b"IsSolid", "T")
            t = pe.del_field(t, b"Transparent")
        out.append([k, t])
    return out


# IC pins: every pin 200 mil long and electrical type Passive
IC_PIN_LENGTH = 20        # in 10-mil units (Altium's DXP unit) = 200 mil
PIN_ELECTRICAL_PASSIVE = 4


def style_ic_pins(records):
    """set every pin to 200 mil length and electrical type Passive. The pin keeps its body end
    (Location); only the outer (connection) end moves."""
    out = []
    for k, t in records:
        if is_pin(k, t):
            if k == 0:
                t = pe.set_field(t, b"PinLength", str(IC_PIN_LENGTH))
                t = pe.del_field(t, b"PinLength_Frac")
                t = pe.set_field(t, b"Electrical", str(PIN_ELECTRICAL_PASSIVE))
            else:
                at = Pin(0, 0, k, t)._flags_at       # electrical byte right before flags, length right after
                t = (t[:at - 1] + bytes([PIN_ELECTRICAL_PASSIVE]) + t[at:at + 1] +
                     struct.pack("<h", IC_PIN_LENGTH) + t[at + 3:])
        out.append([k, t])
    return out


def set_pin(kind, payload, des=None, name=None):
    if kind == 0:
        if des is not None:
            payload = pe.set_field(payload, b"Designator", des)
        if name is not None:
            payload = pe.set_field(payload, b"Name", name)
        return payload
    pin = Pin(0, 0, kind, payload)
    b = payload
    nm = (name if name is not None else pin.name).encode("cp1252", "replace")[:255]
    ds = (des if des is not None else pin.des).encode("cp1252", "replace")[:255]
    after_des = pin._des_at + 1 + b[pin._des_at]
    return b[:pin._name_at] + bytes([len(nm)]) + nm + bytes([len(ds)]) + ds + b[after_des:]


# ====================================================================== pads
def footprint_pads(storage):
    """pad designators of a PcbLib footprint storage (list, may repeat)"""
    data = storage.get("Data") if isinstance(storage, dict) else None
    if not data:
        return None
    try:
        p = 4 + struct.unpack_from("<I", data, 0)[0]
        out = []
        while p < len(data):
            t = data[p]
            p += 1
            blocks = []
            for _ in range({2: 6, 5: 2}.get(t, 1)):
                l = struct.unpack_from("<I", data, p)[0]
                p += 4
                blocks.append(data[p:p + l])
                p += l
            if t == 2 and blocks[0]:
                out.append(blocks[0][1:1 + blocks[0][0]].decode("cp1252", "replace"))
        return out if p == len(data) else None
    except Exception:  # noqa
        return None


# ====================================================================== roles
ROLE_LABEL = {"A": "Anode", "K": "Cathode", "G": "Gate", "D": "Drain", "S": "Source", "B": "Base",
              "C": "Collector", "E": "Emitter", "+": "Plus (+)", "-": "Minus (-)", "IN+": "Input +",
              "IN-": "Input -", "OUT": "Output", "V+": "Supply +", "V-": "Supply -", "~": "no polarity",
              "NC": "not connected"}
ROLE_CHOICES = ["A", "K", "G", "D", "S", "B", "C", "E", "+", "-", "IN+", "IN-", "OUT", "V+", "V-", "~"]

VOCAB = {
    "A": {"A", "AN", "ANODE", "ANODE1"},
    "K": {"K", "C", "CA", "CAT", "CATH", "CATHODE", "KATHODE"},
    "G": {"G", "GATE"},
    "D": {"D", "DRAIN", "TAB", "DRAINTAB"},
    "S": {"S", "SOURCE"},
    "B": {"B", "BASE"},
    "C": {"C", "COLLECTOR", "COL"},
    "E": {"E", "EMITTER", "EMIT"},
    "+": {"+", "P", "PLUS", "POS", "POSITIVE", "A", "ANODE"},
    "-": {"-", "N", "MINUS", "NEG", "NEGATIVE", "K", "C", "CATHODE"},
    "IN+": {"IN+", "+IN", "INP", "NONINV", "NONINVERTING", "+", "INA+", "IN1+"},
    "IN-": {"IN-", "-IN", "INN", "INV", "INVERTING", "-", "INA-", "IN1-"},
    "OUT": {"OUT", "OUTPUT", "VOUT", "O", "OUTA", "OUT1"},
    "V+": {"V+", "VCC", "VDD", "+VS", "VS+", "VPOS", "VS", "V+S", "VCC+"},
    "V-": {"V-", "VEE", "VSS", "-VS", "VS-", "VNEG", "GND"},
}
NC_NAMES = {"NC", "N.C.", "N/C", "DNC", "NOCONNECT", "NOTCONNECTED"}
POLAR_NAMES = VOCAB["A"] | VOCAB["K"] | {"+", "-", "PLUS", "MINUS", "POS", "NEG"}


def norm(name):
    return re.sub(r"[\s_]", "", (name or "").upper()).replace("\\", "")


def role_of(name, roles):
    """match a downloaded pin name against the roles a template offers"""
    n = norm(name)
    if n in NC_NAMES:
        return "NC"
    cands = [r for r in roles if r != "~" and (n == r or n in VOCAB.get(r, {r}))]
    if not cands:
        n2 = re.sub(r"\d+$", "", n)       # S1, S2, D3 ...
        if n2 and n2 != n:
            cands = [r for r in roles if r != "~" and (n2 == r or n2 in VOCAB.get(r, {r}))]
    return cands[0] if len(cands) == 1 else None


# ====================================================================== templates
DIODE_WORDS = ("diode", "zener", "schottky", "shottky", "tvs", "led", "rectifier")
NONPOLAR_WORDS = ("resistor", "capacitor", "inductor", "ferrite", "fuse", "bead")


def diode_roles_from_drawing(records, pins):
    """2-pin diode: the apex of the triangle points to the cathode. Returns roles per pin, ['~','~']
    for two opposite triangles (bidirectional), or None when the drawing is not clear."""
    if len(pins) != 2:
        return None
    p1, p2 = pins
    if p1.x == p2.x and p1.y == p2.y:
        return None
    horiz = abs(p1.x - p2.x) >= abs(p1.y - p2.y)
    axis = (lambda x, y: x) if horiz else (lambda x, y: y)
    dirs = []
    for k, t in records:
        if k != 0 or pe._rtype(t) not in (b"6", b"7"):
            continue
        try:
            n = int(pe._get(t, b"LocationCount") or 0)
            pts = [(int(pe._get(t, b"X%d" % i) or 0), int(pe._get(t, b"Y%d" % i) or 0)) for i in range(1, n + 1)]
        except ValueError:
            continue
        if len(pts) == 4 and pts[0] == pts[3]:
            pts = pts[:3]                            # closed polyline drawn as a triangle
        elif pe._rtype(t) == b"6":
            continue                                 # open polyline: not a triangle
        if len(pts) != 3:
            continue
        a = [axis(x, y) for x, y in pts]
        for i in range(3):
            others = [a[j] for j in range(3) if j != i]
            if others[0] == others[1] and a[i] != others[0]:
                dirs.append((1 if a[i] > others[0] else -1, (a[i] + others[0]) / 2))
    if not dirs:
        return None
    if len({d for d, _ in dirs}) > 1:
        return ["~", "~"]
    d, centre = dirs[0]
    c1, c2 = axis(p1.x, p1.y) - centre, axis(p2.x, p2.y) - centre
    if c1 * d > 0 > c2 * d:
        return ["K", "A"]
    if c2 * d > 0 > c1 * d:
        return ["A", "K"]
    return None


class Template:
    def __init__(self, name, tree_storage, records, fonts):
        self.name, self.storage, self.records, self.fonts = name, tree_storage, records, fonts
        self.pins = parse_pins(records)
        self.roles, self.source = self._auto_roles()
        self.confirmed = False

    def r0(self):
        return self.records[0][1]

    def multipart(self):
        try:
            return int(pe._get(self.r0(), b"PartCount") or 2) > 2
        except ValueError:
            return False

    def _auto_roles(self):
        n = self.name.lower()
        pins = self.pins
        # 1. meaningful pin names
        by_name = []
        for p in pins:
            nn = norm(p.name)
            r = None
            for role in ("G", "D", "S", "B", "E", "IN+", "IN-", "OUT", "V+", "V-", "A", "K"):
                if nn == role or nn in VOCAB[role]:
                    r = role
                    break
            if "capacitor" in n and nn in ("P", "+", "PLUS", "POS"):
                r = "+"
            if "capacitor" in n and nn in ("N", "-", "MINUS", "NEG"):
                r = "-"
            if "transistor" in n or "bjt" in n or "npn" in n or "pnp" in n:
                r = {"B": "B", "C": "C", "E": "E"}.get(nn, r)
            by_name.append(r)
        if pins and all(by_name) and len(set(by_name)) == len(by_name):
            return by_name, "pin names"
        # 2. non-polar 2-pin parts
        if len(pins) == 2 and any(w in n for w in NONPOLAR_WORDS) and "polar" not in n:
            return ["~", "~"], "non-polar part"
        # 3. diodes: read the drawing
        if len(pins) == 2 and any(w in n for w in DIODE_WORDS):
            r = diode_roles_from_drawing(self.records, pins)
            if r == ["~", "~"]:
                return r, "drawing: bidirectional"      # two opposite triangles - unambiguous
            if r:
                return r, "drawing (please confirm)"
        return [None] * len(pins), "unknown - please assign"

    def pin_label(self, p):
        return p.des if p.des == p.name or not p.name else "%s (%s)" % (p.des, p.name)

    def ready(self):
        if not self.pins or any(r is None for r in self.roles):
            return False, "pin functions not assigned (Symbol templates...)"
        if self.source.startswith("drawing (") and not self.confirmed:
            return False, "pin functions read from the drawing - confirm them once in 'Symbol templates...'"
        polar = [r for r in self.roles if r != "~"]
        if len(set(polar)) != len(polar):
            return False, "two template pins have the same function"
        if self.multipart():
            return False, "multi-part template not supported"
        return True, ""


class TemplateLib:
    def __init__(self, path):
        import altium_merge_core as core
        self.path = path
        self.lib = core.SchLib(core.read_tree(path))
        fonts = {}
        n = int(pe._get(self.lib.header, b"FontIdCount") or 0)
        for i in range(1, n + 1):
            fonts[i] = {k: pe._get(self.lib.header, k + b"%d" % i) for k in FONT_KEYS}
        self.templates = {}
        for lr in self.lib.librefs():
            recs = self.lib.comp_records(lr)
            if recs:
                self.templates[lr] = Template(lr, self.lib.tree[self.lib.storage_of(lr)], recs, fonts)
        self.roles_path = os.path.splitext(path)[0] + ".pinroles.json"
        try:
            with open(self.roles_path, encoding="utf-8") as f:
                saved = json.load(f)
        except Exception:  # noqa
            saved = {}
        for name, d in saved.items():
            t = self.templates.get(name)
            if not t or len(d.get("roles", [])) != len(t.pins):
                continue
            if "names" in d and d["names"] != [p.name for p in t.pins]:
                continue                       # pins renamed in the library since: use the new names
            if t.source == "pin names" and d["roles"] == t.roles:
                t.confirmed = True
                continue
            t.roles, t.source, t.confirmed = d["roles"], "confirmed by you", True
        self.type_map = saved.get("__type_map__", {}) if isinstance(saved.get("__type_map__"), dict) else {}

    def save(self):
        data = {n: {"roles": t.roles, "pins": [p.des for p in t.pins], "names": [p.name for p in t.pins]}
                for n, t in self.templates.items()
                if t.confirmed}
        if self.type_map:
            data["__type_map__"] = self.type_map
        with open(self.roles_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)

    # ---------------- automatic template choice
    FAMILIES = (("tvs diode", ("tvs",)), ("capacitor", ("capacitor",)))

    def candidates(self, ptype, desc, n_pins):
        """first choice, then the other templates of the same family (e.g. TVS uni/bidirectional,
        polarized/non-polar capacitor) - plan_swap decides which one really fits the pins"""
        first = self.choose(ptype, desc, n_pins)
        out = [first] if first else []
        if ptype in self.type_map:
            return out
        for fam, words in self.FAMILIES:
            if (ptype or "").lower() == fam:
                out += [n for n in self.templates if n not in out and any(w in n.lower() for w in words)]
        return out

    def choose(self, ptype, desc, n_pins):
        if ptype in self.type_map:
            return self.type_map[ptype] or None
        d = (desc or "").lower()
        t = (ptype or "").lower()
        names = {n.lower(): n for n in self.templates}

        def find(*words, exclude=()):
            for ln, n in names.items():
                if all(w in ln for w in words) and not any(x in ln for x in exclude):
                    return n
            return None
        if t == "zener diode":
            return find("zener")
        if t == "schottky diode":
            return find("schottky") or find("shottky")
        if t == "tvs diode":
            return find("tvs")
        if t == "led":
            return find("led")
        if t == "diode":
            return names.get("diode") or find("diode", exclude=("zener", "schottky", "shottky", "tvs", "led"))
        if t == "mosfet":
            if re.search(r"p-?ch|pmos|p-type|p channel", d):
                return find("p", "mosfet", exclude=("n-",)) if find("p-mosfet") else None
            return find("n-mosfet") or find("n", "mosfet")
        if t == "resistor":
            if n_pins == 4 or re.search(r"sense|shunt|kelvin", d):
                return find("sense") if n_pins == 4 else (names.get("resistor") or find("resistor", exclude=("sense",)))
            return names.get("resistor") or find("resistor", exclude=("sense",))
        if t == "capacitor":
            if re.search(r"electrolytic|tantalum|polymer|polarized|polarised", d):
                return find("polarized") or find("polarised")
            return names.get("capacitor") or find("capacitor", exclude=("polar",))
        if t == "inductor":
            return names.get("inductor") or find("inductor")
        if t == "op-amp":
            return find("operational") or find("op-amp") or find("opamp")
        if t == "transformer" or "transformer" in d:
            return find("transformer")
        return None


# ====================================================================== the swap plan
class SwapPlan:
    def __init__(self):
        self.template = None
        self.ok = False
        self.reason = ""
        self.rows = []            # (pad, downloaded pin label, function, template pin label, status)
        self.pad_report = []      # strings
        self.assign = {}          # template pin ordinal -> [designators]
        self.names = {}           # designator -> downloaded pin name
        self.expected = {}        # designator -> function

    def summary(self):
        if not self.template:
            return "downloaded symbol" + (" (%s)" % self.reason if self.reason else "")
        return ("✓ " + self.template) if self.ok else ("downloaded symbol - %s: %s" % (self.template, self.reason))


def plan_swap(records, tlib, template_name, footprint_pads_by_name, ptype="", desc=""):
    sp = SwapPlan()
    sp.template = template_name
    if not template_name:
        sp.reason = "no matching symbol in your template library"
        return sp
    t = tlib.templates.get(template_name)
    if t is None:
        sp.reason = "template not found"
        return sp
    ok, why = t.ready()
    if not ok:
        sp.reason = why
        return sp
    try:
        if int(pe._get(records[0][1], b"PartCount") or 2) > 2:
            sp.reason = "downloaded part has several sub-parts - not swapped"
            return sp
    except ValueError:
        pass
    dl = parse_pins(records)
    if not dl:
        sp.reason = "downloaded symbol has no pins"
        return sp
    for p in dl:
        sp.names[p.des] = p.name
    troles = t.roles
    nc = []

    if all(r == "~" for r in troles):
        # non-polar / bidirectional: any orientation is electrically identical
        if len(dl) != len(t.pins):
            sp.reason = "template has %d pins, part has %d" % (len(t.pins), len(dl))
            return sp
        polar = [p for p in dl if norm(p.name) in POLAR_NAMES]
        if polar and "tvs" not in template_name.lower():
            sp.reason = "part has polarized pins (%s) but the template has no polarity" % ", ".join(
                "%s=%s" % (p.des, p.name) for p in polar)
            return sp
        if polar:
            sp.reason = "part is polarized (%s) but the template is bidirectional" % ", ".join(p.name for p in polar)
            return sp
        dl_sorted = sorted(dl, key=lambda p: (len(p.des), p.des))
        t_sorted = sorted(t.pins, key=lambda p: (len(p.des), p.des))
        for tp, p in zip(t_sorted, dl_sorted):
            sp.assign[tp.ordinal] = [p.des]
            sp.expected[p.des] = "~"
    else:
        roles_avail = [r for r in troles if r != "~"]
        by_role = {}
        found = {p.des: role_of(p.name, roles_avail) for p in dl}
        how = "pin names"
        if any(r is None for r in found.values()):
            # pin names say nothing (e.g. '1', '2'): try the pad designators (A/K pads) ...
            by_des = {p.des: (found[p.des] or role_of(p.des, roles_avail)) for p in dl}
            if all(by_des.values()) and len(set(by_des.values())) == len(by_des):
                found, how = by_des, "pad designators"
            # ... then, for diodes, the downloaded drawing (triangle apex = cathode)
            elif len(dl) == 2 and sorted(roles_avail) == ["A", "K"]:
                r = diode_roles_from_drawing(records, dl)
                if r and r != ["~", "~"]:
                    found, how = {p.des: x for p, x in zip(dl, r)}, "downloaded drawing"
        if how != "pin names":
            sp.pad_report.append("⚠ pin functions taken from the %s (the pin names did not say)" % how)
        for p in dl:
            r = found[p.des]
            if r == "NC":
                nc.append(p.des)
                continue
            if r is None:
                sp.reason = "pin %s '%s' of the part has no matching function in '%s'" % (p.des, p.name, template_name)
                return sp
            by_role.setdefault(r, []).append(p)
        for r, ps in by_role.items():
            if len(ps) > 1:
                same = len({norm(p.name) for p in ps}) == 1
                single_fet = r in ("D", "S") and len(by_role.get("G", [])) == 1
                if not (same or single_fet):
                    sp.reason = ("pins %s all look like '%s' but have different names - they may be separate "
                                 "nets, not stacked" % (", ".join(p.des for p in ps), ROLE_LABEL.get(r, r)))
                    return sp
        for tp, r in zip(t.pins, troles):
            ps = by_role.get(r)
            if not ps:
                sp.reason = "template pin %s (%s) has no pin in the part" % (t.pin_label(tp), ROLE_LABEL.get(r, r))
                return sp
            sp.assign[tp.ordinal] = [p.des for p in ps]
            for p in ps:
                sp.expected[p.des] = r

    # rows for display
    tp_by_des = {}
    for tp in t.pins:
        for d in sp.assign.get(tp.ordinal, []):
            tp_by_des[d] = tp
    for p in sorted(dl, key=lambda p: (len(p.des), p.des)):
        if p.des in nc:
            sp.rows.append((p.des, p.name, "not connected", "-", "pad left unconnected"))
            continue
        tp = tp_by_des.get(p.des)
        r = sp.expected.get(p.des)
        sp.rows.append((p.des, p.name or "-", ROLE_LABEL.get(r, r), t.pin_label(tp) if tp else "?",
                        "✓" if tp else "✖"))

    # pad check against every footprint that will be linked
    new_des = set(sp.expected)
    dl_des = {p.des for p in dl}
    for fp, pads in footprint_pads_by_name.items():
        if pads is None:
            sp.pad_report.append("? %s: footprint not available - pads not checked" % fp)
            continue
        padset = {x for x in pads if x}
        missing_pin = sorted(padset - new_des - set(nc))
        missing_pad = sorted(new_des - padset)
        pre = sorted(padset - dl_des)
        if missing_pad:
            sp.reason = "symbol pin(s) %s have no pad in footprint %s" % (", ".join(missing_pad), fp)
            return sp
        if missing_pin and set(missing_pin) - set(pre):
            sp.reason = "pad(s) %s of %s would lose their pin" % (", ".join(missing_pin), fp)
            return sp
        line = "✓ %s: pads %s all connected" % (fp, ", ".join(sorted(padset, key=lambda x: (len(x), x))))
        if missing_pin:
            line = "⚠ %s: pad(s) %s have no pin (same as in the downloaded symbol)" % (fp, ", ".join(missing_pin))
        sp.pad_report.append(line)
    if new_des != dl_des - set(nc):
        sp.reason = "pin designators would change (%s vs %s)" % (sorted(new_des), sorted(dl_des))
        return sp
    sp.ok = True
    return sp


# ====================================================================== building the new symbol
def build_swapped(records, tlib, sp):
    """returns (new_records, extra_streams, font_table) - template drawing + pins, downloaded data"""
    t = tlib.templates[sp.template]
    trec = t.records

    def owner(tt):
        v = pe._get(tt, b"OwnerIndex")
        return int(v) if v is not None and v.lstrip(b"-").isdigit() else None

    # downloaded records to keep: everything except drawing and pins
    keep_d = []
    dropped = set()
    for i, (k, tt) in enumerate(records):
        if i == 0:
            continue
        if is_pin(k, tt) or k != 0 or pe._rtype(tt) in GRAPHIC_RECORDS:
            dropped.add(i)
            continue
        o = owner(tt)
        if o is not None and o in dropped:
            dropped.add(i)
            continue
        keep_d.append(i)
    # template records to take: drawing + pins (+ their children)
    take_t = []
    took = set()
    for i, (k, tt) in enumerate(trec):
        if i == 0:
            continue
        o = owner(tt) if k == 0 else None
        if is_pin(k, tt) or (k == 0 and pe._rtype(tt) in GRAPHIC_RECORDS) or (o is not None and o in took):
            take_t.append(i)
            took.add(i)

    tmpl_des = next((tt for k, tt in trec if k == 0 and pe._rtype(tt) == b"34"), None)
    tmpl_com = next((tt for k, tt in trec if k == 0 and pe._rtype(tt) == b"41"
                     and (pe.get_field(tt, b"Name") or "").lower() == "comment"), None)

    FONT_OFFSET = 1000
    out = []
    r0 = records[0][1]
    for key in (b"PartCount", b"DisplayModeCount", b"CurrentPartId"):
        v = pe._get(t.r0(), key)
        if v is not None:
            r0 = pe.set_field(r0, key, v.decode())
    out.append([0, r0])
    origin = [None]                       # per output record: 't' (template) or 'd' (downloaded)
    tmap, dmap = {0: 0}, {0: 0}
    stacked = False
    for i in take_t:
        k, tt = trec[i]
        if k == 0:
            f = pe._get(tt, b"FontID")
            if f is not None and f.isdigit():
                tt = pe.set_field(tt, b"FontID", str(int(f) + FONT_OFFSET))
        if is_pin(k, tt):
            tp = next(p for p in t.pins if p.idx == i)
            des_list = sp.assign[tp.ordinal]
            stacked = stacked or len(des_list) > 1
            for d in des_list:               # several designators = stacked pins (same net)
                nm = None if tp.name_visible else (sp.names.get(d) or tp.name)
                tmap.setdefault(i, len(out))
                out.append([k, set_pin(k, tt, des=d, name=nm)])
                origin.append("t")
            continue
        tmap[i] = len(out)
        out.append([k, tt])
        origin.append("t")
    for i in keep_d:
        k, tt = records[i]
        if k == 0 and pe._rtype(tt) == b"34" and tmpl_des is not None:
            for key in (b"Location.X", b"Location.Y", b"Orientation", b"Justification"):
                v = pe._get(tmpl_des, key)
                tt = pe.set_field(tt, key, v.decode()) if v is not None else pe.del_field(tt, key)
        if (k == 0 and pe._rtype(tt) == b"41" and tmpl_com is not None
                and (pe.get_field(tt, b"Name") or "").lower() == "comment"):
            for key in (b"Location.X", b"Location.Y", b"Orientation", b"Justification"):
                v = pe._get(tmpl_com, key)
                tt = pe.set_field(tt, key, v.decode()) if v is not None else pe.del_field(tt, key)
        dmap[i] = len(out)
        out.append([k, tt])
        origin.append("d")
    # re-number OwnerIndex with the map of the library each record came from
    for n, (k, tt) in enumerate(out):
        if k != 0 or n == 0:
            continue
        o = owner(tt)
        if o is None:
            continue
        m = tmap if origin[n] == "t" else dmap
        if o in m:
            out[n][1] = re.sub(rb"\|OwnerIndex=-?\d+", b"|OwnerIndex=%d" % m[o], tt, count=1)
    npins = sum(1 for k, tt in out if is_pin(k, tt))
    if pe._get(out[0][1], b"AllPinCount") is not None:
        out[0][1] = pe.set_field(out[0][1], b"AllPinCount", str(npins))
    # per-pin side streams (custom pin text etc.) are indexed by pin order -> only valid without stacking
    extra = {} if stacked else {k: v for k, v in t.storage.items() if k != "Data"}
    fonts = {fid + FONT_OFFSET: f for fid, f in t.fonts.items()}
    return out, extra, fonts


# ====================================================================== verification
def symbol_pad_check(records, pads, expected=None, template=None, assign=None):
    """returns list of problems ([] = ok)"""
    probs = []
    pins = parse_pins(records)
    des = [p.des for p in pins]
    if pads is not None:
        padset = {x for x in pads if x}
        for d in sorted(set(des) - padset):
            probs.append("pin %s has no pad" % d)
        for d in sorted(padset - set(des)):
            probs.append("pad %s has no pin" % d)
    if expected is not None and template is not None and assign is not None:
        # every template pin (in drawing order) must carry exactly the designators planned for it
        t_pins = template.pins
        pos = 0
        for tp in t_pins:
            want = assign[tp.ordinal]
            got = des[pos:pos + len(want)]
            if got != want:
                probs.append("template pin %s carries %s, expected %s" % (template.pin_label(tp), got, want))
            pos += len(want)
        if pos != len(des):
            probs.append("unexpected number of pins (%d vs %d)" % (len(des), pos))
    return probs


def check_library(sch_path, pcb_path, log=print):
    import altium_merge_core as core
    s = core.SchLib(core.read_tree(sch_path))
    p = core.PcbLib(core.read_tree(pcb_path))
    fps = {n.upper(): n for n in p.names()}
    bad = 0
    log("Checking %d component(s) in %s against %s ..." % (s.count(), os.path.basename(sch_path),
                                                            os.path.basename(pcb_path)))
    for lr in s.librefs():
        recs = s.comp_records(lr)
        if recs is None:
            log("  ✖ %s: data missing" % lr)
            bad += 1
            continue
        info = core.comp_info(recs)
        pins = parse_pins(recs)
        if not info["fps"]:
            log("  - %s: no footprint linked (%d pins)" % (lr, len(pins)))
            continue
        for fp in info["fps"]:
            if fp.upper() not in fps:
                log("  ? %s: footprint %s is not in this PcbLib" % (lr, fp))
                continue
            pads = footprint_pads(p.tree[fps[fp.upper()]])
            probs = symbol_pad_check(recs, pads)
            stacked = sorted({d for d in [x.des for x in pins] if [x.des for x in pins].count(d) > 1})
            if probs:
                bad += 1
                log("  ✖ %s ↔ %s: %s" % (lr, fp, "; ".join(probs)))
            else:
                log("  ✓ %s ↔ %s: %d pins / pads match%s" % (lr, fp, len(pins),
                                                          (" (stacked: %s)" % ", ".join(stacked)) if stacked else ""))
    log("Library check done: %s" % ("no problems found" if not bad else "%d problem(s)" % bad))
    return bad
