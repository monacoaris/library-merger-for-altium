"""Core logic: merge components (symbol + footprint + 3D models) from downloaded
Altium libraries (zip files or loose .SchLib/.PcbLib pairs) into a destination
SchLib/PcbLib pair, writing new compound (OLE) files.

CLI (for testing):  python altium_merge_core.py <source_dir> <dest_dir> [--pref MFG|IPC_B|IPC_A|IPC_C|ALL] [--apply] [--backup DIR]
"""
import io, os, re, struct, zipfile, shutil, datetime, sys
import olefile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import altium_part_edit as pe  # noqa: E402
import altium_symbol_swap as sw  # noqa: E402
import altium_layers as lay  # noqa: E402
import altium_step as stp  # noqa: E402

# =====================================================================
# Compound file (CFB v3) reading / writing
# =====================================================================
FREE, EOC, FATSECT, NOSTREAM = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFF


def read_tree(src):
    """src: path or bytes. Returns nested dict name -> bytes | dict."""
    o = olefile.OleFileIO(io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else src)
    try:
        tree = {}
        for p in o.listdir(streams=True, storages=True):
            node = tree
            for part in p[:-1]:
                node = node.setdefault(part, {})
            if o.get_type("/".join(p)) == olefile.STGTY_STREAM:
                node[p[-1]] = o.openstream("/".join(p)).read()
            else:
                node.setdefault(p[-1], {})
        return tree
    finally:
        o.close()


def _cfb_key(name):
    return (len(name), name.upper())


class _Entry:
    def __init__(s, name, kind, data=None):
        s.name, s.kind, s.data = name, kind, data
        s.left = s.right = s.child = NOSTREAM
        s.color = 1
        s.start = EOC
        s.size = 0
        s.children = []


def write_cfb(tree, out_path):
    entries = []

    def build(name, node, kind):
        e = _Entry(name, kind, node if isinstance(node, bytes) else None)
        entries.append(e)
        if isinstance(node, dict):
            for k, v in node.items():
                e.children.append(build(k, v, 2 if isinstance(v, bytes) else 1))
        return e

    root = build("Root Entry", tree, 5)
    idx = {id(e): i for i, e in enumerate(entries)}

    # balanced red-black tree: all black except the incomplete deepest level (red)
    def mk(nodes, depth, maxd, perfect):
        if not nodes:
            return NOSTREAM
        m = len(nodes) // 2
        n = nodes[m]
        n.color = 0 if (depth == maxd and not perfect) else 1
        n.left = mk(nodes[:m], depth + 1, maxd, perfect)
        n.right = mk(nodes[m + 1:], depth + 1, maxd, perfect)
        return idx[id(n)]

    for e in entries:
        if e.children:
            ch = sorted(e.children, key=lambda c: _cfb_key(c.name))
            keys = [_cfb_key(c.name) for c in ch]
            if len(set(keys)) != len(keys):
                raise ValueError("duplicate entry names inside '%s'" % e.name)
            cnt, maxd = len(ch), 0
            while (2 ** (maxd + 1)) - 1 < cnt:
                maxd += 1
            e.child = mk(ch, 0, maxd, (2 ** (maxd + 1)) - 1 == cnt)

    mini, minifat, big = bytearray(), [], []
    for e in entries:
        if e.kind != 2:
            continue
        e.size = len(e.data)
        if e.size == 0:
            e.start = EOC
        elif e.size < 4096:
            nsec = (e.size + 63) // 64
            e.start = len(minifat)
            for i in range(nsec):
                minifat.append(e.start + i + 1 if i < nsec - 1 else EOC)
            mini += e.data + b"\0" * (nsec * 64 - e.size)
        else:
            big.append(e)

    sectors, fat = [], []

    def alloc(data):
        if not data:
            return EOC
        n = (len(data) + 511) // 512
        start = len(sectors)
        data = bytes(data) + b"\0" * (n * 512 - len(data))
        for i in range(n):
            sectors.append(data[i * 512:(i + 1) * 512])
            fat.append(start + i + 1 if i < n - 1 else EOC)
        return start

    for e in big:
        e.start = alloc(e.data)
    root.start = alloc(mini) if mini else EOC
    root.size = len(mini)
    mf = b"".join(struct.pack("<I", x) for x in minifat)
    mf_start = alloc(mf) if mf else EOC
    mf_count = (len(mf) + 511) // 512

    def dirent(e):
        if e is None:
            return (b"\0" * 64 + struct.pack("<HBBIII", 0, 0, 0, NOSTREAM, NOSTREAM, NOSTREAM)
                    + b"\0" * 36 + struct.pack("<IQ", 0, 0))
        nm = e.name.encode("utf-16-le")
        if len(nm) > 62:
            raise ValueError("entry name longer than 31 characters: " + e.name)
        if BAD_STORAGE_CHARS.search(e.name):
            raise ValueError("entry name contains a character not allowed in a library file (/ : ! or backslash): " + e.name)
        return (nm + b"\0" * (64 - len(nm)) +
                struct.pack("<HBBIII", len(nm) + 2, e.kind, e.color, e.left, e.right, e.child) +
                b"\0" * 36 + struct.pack("<IQ", e.start if e.kind != 1 else 0, e.size))

    d = b"".join(dirent(e) for e in entries)
    while len(d) % 512:
        d += dirent(None)
    dir_start = alloc(d)

    nfat = 0
    while True:
        need = (len(sectors) + nfat + 127) // 128
        if need <= nfat:
            break
        nfat = need
    if nfat > 109:
        raise ValueError("library too large (>7 MB) for this writer")
    fat_start = len(sectors)
    fat += [FATSECT] * nfat
    fat += [FREE] * (nfat * 128 - len(fat))
    fb = b"".join(struct.pack("<I", x) for x in fat)
    for i in range(nfat):
        sectors.append(fb[i * 512:(i + 1) * 512])

    hdr = (bytes.fromhex("D0CF11E0A1B11AE1") + b"\0" * 16 +
           struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\0" * 6 +
           struct.pack("<IIIIIIIII", 0, nfat, dir_start, 0, 4096, mf_start, mf_count, EOC, 0))
    hdr += b"".join(struct.pack("<I", x) for x in [fat_start + i for i in range(nfat)] + [FREE] * (109 - nfat))
    with open(out_path, "wb") as f:
        f.write(hdr)
        for s in sectors:
            f.write(s)


def _flatten(t, pre=""):
    out = {}
    for k, v in t.items():
        if isinstance(v, dict):
            out.update(_flatten(v, pre + k + "/"))
        else:
            out[pre + k] = v
    return out


def verify_file(path, tree):
    got, exp = _flatten(read_tree(path)), _flatten(tree)
    if set(got) != set(exp):
        raise RuntimeError("verification failed (entries differ) for " + path)
    for k in exp:
        if got[k] != exp[k]:
            raise RuntimeError("verification failed (%s differs) for %s" % (k, path))


# =====================================================================
# Record helpers
# =====================================================================
def rec(text):
    b = text + b"\0"
    return struct.pack("<I", len(b)) + b


def rec_body(b, p=0):
    n = struct.unpack_from("<I", b, p)[0] & 0xFFFFFF
    return b[p + 4:p + 4 + n].rstrip(b"\0"), p + 4 + n


def fget(text, key):
    m = re.search(rb"\|" + re.escape(key) + rb"=([^|]*)", text)
    return m.group(1) if m else None


def fget_str(text, key):
    u = fget(text, b"%UTF8%" + key)
    if u is not None:
        return u.decode("utf-8", "replace")
    v = fget(text, key)
    return None if v is None else v.decode("cp1252", "replace")


def fset(text, key, value):
    pat = rb"\|" + re.escape(key) + rb"=[^|]*"
    if re.search(pat, text):
        return re.sub(pat, lambda m: b"|" + key + b"=" + value, text, count=1)
    return text + b"|" + key + b"=" + value


def parse_sch_records(b):
    """list of [kind, payload]; kind 0 = text (payload w/o trailing NUL), else binary."""
    out, p = [], 0
    while p < len(b):
        h = struct.unpack_from("<I", b, p)[0]
        n, kind = h & 0xFFFFFF, h >> 24
        payload = b[p + 4:p + 4 + n]
        if kind == 0:
            payload = payload[:-1] if payload.endswith(b"\0") else payload
        out.append([kind, payload])
        p += 4 + n
    return out


def build_sch_records(recs):
    out = bytearray()
    for kind, payload in recs:
        if kind == 0:
            payload = payload + b"\0"
        out += struct.pack("<I", len(payload) | (kind << 24)) + payload
    return bytes(out)


# =====================================================================
# Footprint variant classification
# =====================================================================
PREF_LABELS = {
    "MFG": "MFG (manufacturer pattern)",
    "IPC_B": "IPC B - nominal",
    "IPC_A": "IPC A - most (big pads)",
    "IPC_C": "IPC C - least (dense)",
    "ALL": "Keep all footprints",
}
KEEP_ALL = "(keep all)"


def classify(fp):
    u = fp.upper()
    if re.search(r"MFG|MANUF", u):
        return "MFG"
    m = re.search(r"IPC[_\- ]?([ABC])$", u)
    if m:
        return "IPC_" + m.group(1)
    m = re.search(r"\d([NML])$", u)  # IPC-7351 style names: ...N nominal, M most, L least
    if m:
        return {"N": "IPC_B", "M": "IPC_A", "L": "IPC_C"}[m.group(1)]
    return "OTHER"


def choose_footprint(fps, current, pref):
    if len(fps) <= 1:
        return fps[0] if fps else None
    if pref == "ALL":
        return KEEP_ALL
    order = [pref] + [x for x in ("MFG", "IPC_B", "IPC_A", "IPC_C") if x != pref]
    for want in order:
        for fp in fps:
            if classify(fp) == want:
                return fp
    return current or fps[0]


# =====================================================================
# Library models
# =====================================================================
class SchLib:
    def __init__(self, tree):
        self.tree = tree
        self.header, _ = rec_body(tree["FileHeader"])
        self.section_keys = {}
        if "SectionKeys" in tree:
            sk, _ = rec_body(tree["SectionKeys"])
            n = int(fget(sk, b"KeyCount") or 0)
            for i in range(n):
                lr, key = fget(sk, b"LibRef%d" % i), fget(sk, b"SectionKey%d" % i)
                if lr is not None and key is not None:
                    self.section_keys[lr.decode("cp1252")] = key.decode("cp1252")

    def count(self):
        return int(fget(self.header, b"CompCount") or 0)

    def librefs(self):
        return [(fget(self.header, b"LibRef%d" % i) or b"").decode("cp1252") for i in range(self.count())]

    def storage_of(self, libref):
        if libref in self.section_keys or libref in self.tree:
            return self.section_keys.get(libref, libref)
        # Altium can drop the SectionKeys stream when it saves; it then finds 'A/B' stored as 'A_B'
        alt = BAD_STORAGE_CHARS.sub("_", libref)[:31]
        return alt if isinstance(self.tree.get(alt), dict) else libref

    def comp_records(self, libref):
        st = self.tree.get(self.storage_of(libref))
        if not isinstance(st, dict) or "Data" not in st:
            return None
        return parse_sch_records(st["Data"])

    def header_segment(self, i):
        """raw bytes of the |LibRef{i}=...|PartCount{i}=... part of the header"""
        h = self.header
        a = h.index(b"|LibRef%d=" % i)
        nxt = h.find(b"|LibRef%d=" % (i + 1), a)
        return h[a:] if nxt < 0 else h[a:nxt]

    def fonts(self):
        out = {}
        n = int(fget(self.header, b"FontIdCount") or 0)
        for i in range(1, n + 1):
            out[i] = tuple((fget(self.header, k + b"%d" % i) or b"").upper()
                           for k in (b"FontName", b"Size", b"Rotation", b"Bold", b"Italic", b"Underline", b"StrikeOut"))
        return out


MPN_KEYS = ("MANUFACTURER PART NUMBER", "MANUFACTURER PART NUMBER 1", "MPN", "PART NUMBER", "NEXARPARTID")


def comp_info(records):
    """returns dict with description, identity keys, footprints, current footprint"""
    info = {"desc": "", "keys": set(), "fps": [], "current": None, "comment": ""}
    if not records or records[0][0] != 0:
        return info
    r0 = records[0][1]
    info["desc"] = fget_str(r0, b"ComponentDescription") or ""
    for kind, t in records:
        if kind != 0:
            continue
        rt = fget(t, b"RECORD")
        if rt == b"41":
            name = (fget_str(t, b"Name") or "").strip().upper()
            text = (fget_str(t, b"Text") or "").strip()
            if name in MPN_KEYS and text and text != "*":
                info["keys"].add(("NEXAR=" if name == "NEXARPARTID" else "PN=") + text.upper())
            if name == "COMMENT":
                info["comment"] = text
        elif rt == b"45" and (fget(t, b"ModelType") or b"").upper() == b"PCBLIB":
            fp = (fget(t, b"ModelName") or b"").decode("cp1252")
            if fp and fp not in info["fps"]:
                info["fps"].append(fp)
            if fget(t, b"IsCurrent") == b"T":
                info["current"] = fp
    c = info["comment"]
    if c and not c.startswith("=") and c != "*" and len(c) >= 6:
        info["keys"].add("PN=" + c.upper())
    return info


def strip_footprints(records, keep):
    """remove PCBLIB implementations other than `keep` (plus their child records),
    re-number OwnerIndex, mark `keep` as current."""
    remove = set()
    for i, (kind, t) in enumerate(records):
        if kind == 0 and fget(t, b"RECORD") == b"45" and (fget(t, b"ModelType") or b"").upper() == b"PCBLIB":
            if (fget(t, b"ModelName") or b"").decode("cp1252") != keep:
                remove.add(i)
    changed = True
    while changed:
        changed = False
        for i, (kind, t) in enumerate(records):
            if i in remove or kind != 0:
                continue
            oi = fget(t, b"OwnerIndex")
            if oi is not None and int(oi) in remove:
                remove.add(i)
                changed = True
    newidx, out = {}, []
    for i, r in enumerate(records):
        if i not in remove:
            newidx[i] = len(out)
            out.append([r[0], r[1]])
    for r in out:
        if r[0] == 0:
            oi = fget(r[1], b"OwnerIndex")
            if oi is not None and int(oi) in newidx:
                r[1] = fset(r[1], b"OwnerIndex", str(newidx[int(oi)]).encode())
            if (fget(r[1], b"RECORD") == b"45" and (fget(r[1], b"ModelType") or b"").upper() == b"PCBLIB"):
                r[1] = fset(r[1], b"IsCurrent", b"T")
    return out


class PcbLib:
    def __init__(self, tree):
        self.tree = tree
        lib = tree["Library"]
        b = lib["Data"]
        n = struct.unpack_from("<I", b, 0)[0]
        self.hdr = b[:4 + n]
        p = 4 + n
        cnt = struct.unpack_from("<I", b, p)[0]
        p += 4
        self.name_entries = []
        for _ in range(cnt):
            l = struct.unpack_from("<I", b, p)[0]
            self.name_entries.append(b[p:p + 4 + l])
            p += 4 + l
        self.has_section_keys = "SectionKeys" in tree

    def names(self):
        return [e[5:].decode("cp1252") for e in self.name_entries]

    def toc_lines(self):
        st = self.tree["Library"].get("ComponentParamsTOC", {})
        if "Data" not in st:
            return []
        t, _ = rec_body(st["Data"])
        return [l for l in t.split(b"\r\n") if l]

    def models(self):
        """list of (record_bytes_with_prefix, id_upper, stream_bytes|None)"""
        M = self.tree["Library"].get("Models", {})
        out, b, p, i = [], M.get("Data", b""), 0, 0
        while p < len(b):
            n = struct.unpack_from("<I", b, p)[0]
            r = b[p:p + 4 + n]
            mid = (fget(b"|" + r[4:], b"ID") or b"").upper()
            out.append((r, mid, M.get(str(i))))
            p += 4 + n
            i += 1
        return out


def _ci_has(d, name):
    return name.upper() in (k.upper() for k in d)


BAD_STORAGE_CHARS = re.compile(r"[\\/:!\x00-\x1f]")


def safe_storage_name(name, tree):
    """internal (compound-file) name for a part: the name itself when legal, else Altium's way -
    illegal characters -> '_', cut to 31 chars, made unique. None when a legal name already exists."""
    legal = not BAD_STORAGE_CHARS.search(name) and len(name) <= 31
    if legal:
        return None if _ci_has(tree, name) else name
    base = BAD_STORAGE_CHARS.sub("_", name)[:31]
    cand, n = base, 1
    while _ci_has(tree, cand):
        suf = "_%d" % n
        cand, n = base[:31 - len(suf)] + suf, n + 1
    return cand


# =====================================================================
# Sources
# =====================================================================
class Source:
    def __init__(self, label, sch_bytes, pcb_bytes, path=None, kind=None, sch_member=None, pcb_member=None):
        self.label = label
        # where it came from: kind 'zip' (path = the zip, members = names inside) or 'loose' (path = the SchLib)
        self.path, self.kind, self.sch_member, self.pcb_member = path, kind, sch_member, pcb_member
        self.sch = SchLib(read_tree(sch_bytes))
        self.pcb = PcbLib(read_tree(pcb_bytes)) if pcb_bytes is not None else None


def _pair(files):
    """files: dict name -> loader(); returns list of (label, sch_name, pcb_name|None)"""
    schs = sorted(f for f in files if f.lower().endswith(".schlib"))
    pcbs = sorted(f for f in files if f.lower().endswith(".pcblib"))
    out = []
    for s in schs:
        stem = os.path.splitext(os.path.basename(s))[0].lower()
        match = [p for p in pcbs if os.path.splitext(os.path.basename(p))[0].lower() == stem]
        if not match and len(schs) == 1 and len(pcbs) == 1:
            match = pcbs
        out.append((s, match[0] if match else None))
    return out


def find_sources(source_dir, exclude_paths=(), log=print):
    excl = {os.path.normcase(os.path.abspath(p)) for p in exclude_paths}
    sources = []
    entries = sorted(os.listdir(source_dir))
    for fn in entries:
        full = os.path.join(source_dir, fn)
        if fn.lower().endswith(".zip") and os.path.isfile(full):
            try:
                with zipfile.ZipFile(full) as z:
                    members = {m: m for m in z.namelist() if m.lower().endswith((".schlib", ".pcblib"))}
                    pairs = _pair(members)
                    if not pairs:
                        log("  ! %s: no .SchLib inside (IntLib-only zips are not supported) - skipped" % fn)
                    for s, p in pairs:
                        label = fn if len(pairs) == 1 else "%s / %s" % (fn, os.path.basename(s))
                        sources.append(Source(label, z.read(s), z.read(p) if p else None, full, "zip", s, p))
            except Exception as e:  # noqa
                log("  ! %s: could not read (%s) - skipped" % (fn, e))
    loose = {fn: fn for fn in entries if os.path.isfile(os.path.join(source_dir, fn))
             and fn.lower().endswith((".schlib", ".pcblib"))
             and os.path.normcase(os.path.abspath(os.path.join(source_dir, fn))) not in excl}
    for s, p in _pair(loose):
        try:
            with open(os.path.join(source_dir, s), "rb") as f:
                sb = f.read()
            pb = None
            if p:
                with open(os.path.join(source_dir, p), "rb") as f:
                    pb = f.read()
            sources.append(Source(s, sb, pb, os.path.join(source_dir, s), "loose", s, p))
        except Exception as e:  # noqa
            log("  ! %s: could not read (%s) - skipped" % (s, e))
    return sources


# =====================================================================
# Planning
# =====================================================================
class Item:
    """one component found in a source (variant > 0: extra copy with its own edit)"""
    def __init__(self, src, index, libref, info, records=None):
        self.src, self.index, self.libref, self.info = src, index, libref, info
        self.status = "new"       # new | duplicate | error
        self.reason = ""
        self.keep = None          # footprint name, KEEP_ALL or None
        self.variant = 0
        self.edit = None          # altium_part_edit.PartEdit or None
        self.analysis = None
        self.symbol = None        # None = automatic, "" = keep downloaded, else template name
        self.swap = None          # altium_symbol_swap.SwapPlan
        self.dest_ref = None      # duplicate: the part in the destination library it matches
        if records:
            try:
                self.analysis = pe.Analysis(records, libref)
            except Exception:  # noqa
                self.analysis = None

    @property
    def footprints(self):
        return self.info["fps"]

    @property
    def key(self):
        return "%s|%s|%d" % (self.src.label, self.libref, self.variant)

    @property
    def new_libref(self):
        return self.edit.libref if self.edit else self.libref

    @property
    def new_desc(self):
        if self.edit and self.analysis:
            return pe.final_texts(self.analysis, self.edit)[1]
        return self.info["desc"]

    def identity(self):
        if self.edit and self.analysis:
            keys = {"PN=" + self.edit.mpn.strip().upper()}
            if not pe.mpn_changed(self.analysis, self.edit):
                keys |= {k for k in self.info["keys"] if k.startswith("NEXAR=")}
            return self.edit.libref.upper(), keys
        return self.libref.upper(), set(self.info["keys"])

    def variant_copy(self, n):
        import copy
        it = Item(self.src, self.index, self.libref, self.info)
        it.analysis, it.keep, it.variant, it.symbol = self.analysis, self.keep, n, self.symbol
        it.edit = copy.deepcopy(self.edit) if self.edit else None
        return it


def find_dest_libs(dest_dir):
    fs = sorted(os.listdir(dest_dir))
    return ([f for f in fs if f.lower().endswith(".schlib")], [f for f in fs if f.lower().endswith(".pcblib")])


EDITS_FILE = "_merger_edits.json"


def load_edits(source_dir):
    import json
    try:
        with open(os.path.join(source_dir, EDITS_FILE), encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa
        return {}


def save_edits(source_dir, items):
    import json
    data = {}
    for it in items:
        if (it.edit and (it.edit.touched or it.variant)) or it.symbol is not None:
            data[it.key] = {"edit": it.edit.to_dict() if it.edit else None, "keep": it.keep,
                            "symbol": it.symbol}
    path = os.path.join(source_dir, EDITS_FILE)
    if data:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)
    elif os.path.exists(path):
        os.remove(path)


def plan(source_dir, dest_sch_path, dest_pcb_path, pref, log=print, auto_clean=True, saved=None, tlib=None):
    dsch = SchLib(read_tree(dest_sch_path))
    dpcb = PcbLib(read_tree(dest_pcb_path))
    dsch.seen_refs = {r.upper(): r for r in dsch.librefs()}
    dsch.seen_keys = {}
    for lr in dsch.librefs():
        for k in comp_info(dsch.comp_records(lr))["keys"]:
            dsch.seen_keys[k] = lr
    sources = find_sources(source_dir, (dest_sch_path, dest_pcb_path), log)
    saved = saved if saved is not None else load_edits(source_dir)
    items = []
    for src in sources:
        for i, lr in enumerate(src.sch.librefs()):
            recs = src.sch.comp_records(lr)
            it = Item(src, i, lr, comp_info(recs), recs)
            if recs is None:
                it.status, it.reason = "error", "component data missing in source"
                items.append(it)
                continue
            it.keep = choose_footprint(it.footprints, it.info["current"], pref)
            if auto_clean and it.analysis:
                it.edit = pe.PartEdit(it.analysis)
            group = [it]
            n = 1
            while ("%s|%s|%d" % (src.label, lr, n)) in saved:
                group.append(it.variant_copy(n))
                n += 1
            for g in group:
                s = saved.get(g.key)
                if s:
                    try:
                        if "edit" in s:
                            g.edit = (pe.PartEdit.from_dict(g.analysis, s["edit"])
                                      if s["edit"] and g.analysis else None)
                        if s.get("keep") in g.footprints + [KEEP_ALL]:
                            g.keep = s["keep"]
                        if "symbol" in s:
                            g.symbol = s["symbol"]
                    except Exception:  # noqa
                        pass
            items.extend(group)
    recheck(items, dsch)
    for it in items:
        compute_swap(it, tlib, dpcb)
    return items, dsch, dpcb


def kept_footprints(it):
    if it.keep and it.keep != KEEP_ALL:
        return [it.keep]
    return list(it.footprints)


def pads_for(it, dpcb, fps):
    """pad lists of the footprints this part will link to (destination copy wins - it is the one reused)"""
    out = {}
    dn = {n.upper(): n for n in dpcb.names()}
    sn = {n.upper(): n for n in it.src.pcb.names()} if it.src.pcb else {}
    for fp in fps:
        u = fp.upper()
        if u in dn:
            out[fp] = sw.footprint_pads(dpcb.tree[dn[u]])
        elif u in sn:
            out[fp] = sw.footprint_pads(it.src.pcb.tree[sn[u]])
        else:
            out[fp] = None
    return out


def template_candidates(it, tlib):
    if it.symbol is not None:
        return [it.symbol] if it.symbol else []
    ptype = (it.edit.type if it.edit else (it.analysis.type if it.analysis else "")) or ""
    recs = it.src.sch.comp_records(it.libref)
    return tlib.candidates(ptype, it.info["desc"], len(sw.parse_pins(recs or [])))


def template_for(it, tlib):
    c = template_candidates(it, tlib)
    return c[0] if c else None


def compute_swap(it, tlib, dpcb, records=None):
    it.swap = None
    if tlib is None or it.status == "error":
        return None
    recs = records or it.src.sch.comp_records(it.libref)
    if not recs:
        return None
    if it.symbol == "":
        it.swap = sw.SwapPlan()
        it.swap.reason = "your choice"
        return it.swap
    # try the first choice, then the other symbols of the same family (TVS uni/bi, capacitor polar/non-polar)
    pads = pads_for(it, dpcb, kept_footprints(it))
    first = None
    for name in template_candidates(it, tlib) or [None]:
        sp = sw.plan_swap(recs, tlib, name, pads)
        first = first or sp
        if sp.ok:
            it.swap = sp
            return sp
    it.swap = first
    return it.swap


def recheck(items, dsch):
    """(re)compute new/duplicate status for all items, in order"""
    seen_refs = dict(dsch.seen_refs)
    seen_keys = dict(dsch.seen_keys)
    for it in items:
        if it.status == "error":
            continue
        name, keys = it.identity()
        dup, it.dest_ref = None, None
        if name in seen_refs:
            dup, ref = "same name '%s'" % seen_refs[name], seen_refs[name]
        else:
            for k in sorted(keys):
                if k in seen_keys:
                    dup, ref = "same %s (as '%s')" % ("part number" if k.startswith("PN=") else "Nexar id",
                                                       seen_keys[k]), seen_keys[k]
                    break
        if dup:
            it.status, it.reason = "duplicate", "already in library: " + dup
            # only a part that is really in the destination file (not an earlier row of this scan)
            it.dest_ref = ref if ref.upper() in dsch.seen_refs else None
            continue
        it.status, it.reason = "new", ""
        seen_refs[name] = it.new_libref
        for k in keys:
            seen_keys[k] = it.new_libref
        if it.footprints and it.src.pcb is None:
            it.reason = "no PcbLib in source - footprint links may be missing"


# =====================================================================
# Applying
# =====================================================================
def _merge_layers(dpcb, spcb, notes):
    def kv(h):
        return dict(f.split(b"=", 1) for f in h[4:].rstrip(b"\0").split(b"|") if b"=" in f)
    ko, kn = kv(dpcb.hdr), kv(spcb.hdr)
    body = dpcb.hdr[4:].rstrip(b"\0")
    changed = []
    for L in range(57, 73):
        default = b"Mechanical %d" % (L - 56)
        if ko.get(b"LAYER%dNAME" % L) != default or kn.get(b"LAYER%dNAME" % L, default) == default:
            continue
        for suffix in (b"NAME", b"MECHKIND", b"MECHENABLED"):
            k = b"LAYER%d%s" % (L, suffix)
            if k in ko and k in kn and ko[k] != kn[k]:
                if suffix == b"MECHENABLED" and ko[k] == b"TRUE":
                    continue
                body = fset(body, k, kn[k])
        changed.append(kn[b"LAYER%dNAME" % L].decode("cp1252"))
    if changed:
        dpcb.hdr = rec(body)
        notes.append("named mechanical layers: " + ", ".join(changed))
        # layer kind mapping: union of (layer, kind) pairs, destination wins
        dl, sl = dpcb.tree["Library"], spcb.tree["Library"]
        sm = sl.get("LayerKindMapping", {}).get("Data")
        dm = dl.get("LayerKindMapping", {}).get("Data")
        if sm and len(sm) > 20:
            if not dm or len(dm) <= 20:
                dl.setdefault("LayerKindMapping", {"Header": struct.pack("<I", 1)})["Data"] = sm
            else:
                try:
                    def pairs(b):
                        cnt = struct.unpack_from("<I", b, 16)[0]
                        return [struct.unpack_from("<II", b, 20 + 8 * i) for i in range(cnt)]
                    dp, sp = pairs(dm), pairs(sm)
                    have = {a for a, _ in dp}
                    allp = dp + [x for x in sp if x[0] not in have]
                    dl["LayerKindMapping"]["Data"] = dm[:16] + struct.pack("<I", len(allp)) + b"".join(
                        struct.pack("<II", *x) for x in allp)
                except Exception:  # noqa
                    pass


def apply(items, dsch, dpcb, log=print, tlib=None, std=None):
    """mutates dsch/dpcb trees; returns (n_components_added, n_footprints_added, n_models_added)"""
    added_c = added_f = added_m = 0
    sk_changed = False
    dsch.added = []
    fonts_dest = dsch.fonts()
    header = dsch.header
    n_comp = dsch.count()
    weight = int(fget(header, b"Weight") or 0)
    dest_fp_upper = {n.upper() for n in dpcb.names()}
    dmodels = dpcb.models()
    dmodel_ids = {m[1] for m in dmodels}
    lib = dpcb.tree["Library"]
    models_st = lib.setdefault("Models", {"Header": struct.pack("<I", 0), "Data": b""})
    model_count = len(dmodels)
    toc_add = []
    layers_done = set()
    steps_cache = {}

    for it in items:
        if it.status != "new":
            continue
        src = it.src
        notes = []
        recs = src.sch.comp_records(it.libref)
        if it.edit and it.analysis:
            recs = pe.apply_edit(recs, it.analysis, it.edit)
        recs = pe.detach_vault(recs)  # always: Source = this library, never the content vault
        if it.keep and it.keep != KEEP_ALL:
            recs = strip_footprints(recs, it.keep)
            fps = [it.keep]
        else:
            fps = list(it.footprints)

        # ---- symbol swap (only if the plan is still valid on the final records)
        extra_streams = None
        swap_info = None
        ftab = {}
        nfont = int(fget(src.sch.header, b"FontIdCount") or 0)
        for i in range(1, nfont + 1):
            ftab[i] = {k: fget(src.sch.header, k + b"%d" % i) for k in sw.FONT_KEYS}
        if tlib is not None and it.swap is not None and it.swap.ok:
            sp = sw.plan_swap(recs, tlib, it.swap.template, pads_for(it, dpcb, fps))
            if sp.ok:
                recs, extra_streams, tfonts = sw.build_swapped(recs, tlib, sp)
                ftab.update(tfonts)
                swap_info = sp
                notes.append("symbol: %s (%s)" % (sp.template, ", ".join(
                    "pad %s = %s" % (r[0], r[2]) for r in sp.rows)))
            else:
                notes.append("symbol NOT swapped: " + sp.reason)
        if swap_info is None and it.edit and pe.hides_pin_numbers(it.edit):
            recs = sw.hide_pin_numbers(recs)  # downloaded IC symbol: names only, no numbers
            notes.append("pin numbers hidden")
        if swap_info is None and it.edit and it.edit.type in pe.IC_TYPES:
            recs = sw.style_ic_body(recs)     # same border colour, fill and smallest border for every IC
            notes.append("IC body style")
            recs = sw.style_ic_pins(recs)     # every pin 200 mil long, electrical type Passive
            notes.append("IC pins 200 mil, passive")

        # ---- fonts
        sfonts = {fid: tuple((f.get(k) or b"").upper() for k in sw.FONT_KEYS) for fid, f in ftab.items()}
        used = set()
        for kind, t in recs:
            if kind == 0:
                f = fget(t, b"FontID")
                if f is not None and f.isdigit():
                    used.add(int(f))
        fmap = {}
        for fid in sorted(used):
            sig = sfonts.get(fid)
            if sig is None:
                continue
            match = next((k for k, v in fonts_dest.items() if v == sig), None)
            if match is None:
                match = len(fonts_dest) + 1
                fonts_dest[match] = sig
                add = b""
                for key in sw.FONT_KEYS:
                    val = ftab[fid].get(key)
                    if val is not None:
                        add += b"|" + key + b"%d=" % match + val
                pos = header.find(b"|UseMBCS=")
                if pos < 0:
                    pos = header.find(b"|CompCount=")
                header = header[:pos] + add + header[pos:]
                header = fset(header, b"FontIdCount", str(len(fonts_dest)).encode())
            if match != fid:
                fmap[fid] = match
        if fmap:
            for r in recs:
                if r[0] == 0:
                    f = fget(r[1], b"FontID")
                    if f is not None and f.isdigit() and int(f) in fmap:
                        r[1] = fset(r[1], b"FontID", str(fmap[int(f)]).encode())
            notes.append("fonts remapped")

        # ---- symbol storage. The part keeps its real name (e.g. 'V3F6HM3/H'); the internal storage name
        # must be <= 31 chars without / \ : ! - Altium then lists the pair in the SectionKeys stream.
        real_name = it.new_libref
        storage_name = safe_storage_name(real_name, dsch.tree)
        if storage_name is None:
            log("  ! %s: a part with this name already exists - skipped" % real_name)
            it.status, it.reason = "error", "storage name clash"
            continue
        if storage_name != real_name:
            dsch.section_keys[real_name] = storage_name
            sk_changed = True
            notes.append("stored internally as '%s'" % storage_name)
        if extra_streams is not None:
            st = dict(extra_streams)
        else:
            st = dict(src.sch.tree[src.sch.storage_of(it.libref)])
        st["Data"] = build_sch_records(recs)
        dsch.tree[storage_name] = st
        seg = b"|LibRef%d=" % n_comp + real_name.encode("cp1252", "replace")
        desc = pe.get_field(recs[0][1], b"ComponentDescription") or ""
        if desc:
            seg = pe.set_field(seg, b"CompDescr%d" % n_comp, desc)
        seg += b"|PartCount%d=" % n_comp + (fget(recs[0][1], b"PartCount") or b"1")
        header += seg
        n_comp += 1
        weight += len(recs)
        added_c += 1
        dsch.added.append({"name": real_name, "fps": fps, "plan": swap_info,
                           "template": tlib.templates[swap_info.template] if swap_info else None})

        # ---- footprints
        if src.pcb is not None:
            src_names = {n.upper(): (n, e) for n, e in zip(src.pcb.names(), src.pcb.name_entries)}
            src_models = {m[1]: m for m in src.pcb.models()}
            src_toc = {}
            for line in src.pcb.toc_lines():
                nm = fget(b"|" + line, b"Name")
                if nm:
                    src_toc[nm.decode("cp1252").upper()] = line
            for fp in fps:
                u = fp.upper()
                if u in dest_fp_upper:
                    notes.append("footprint %s already in PcbLib (reused)" % fp)
                    continue
                if u not in src_names:
                    notes.append("footprint %s not found in source PcbLib!" % fp)
                    continue
                name, entry = src_names[u]
                if (len(name) > 31 or BAD_STORAGE_CHARS.search(name) or src.pcb.has_section_keys
                        or _ci_has(dpcb.tree, name)):
                    notes.append("footprint %s skipped (long name / name clash)" % fp)
                    continue
                dpcb.tree[name] = src.pcb.tree[name]
                if std is not None:     # mechanical layers -> your board's layers of the same kind
                    _, txt = lay.remap_into(dpcb, name, lay.kv_of(src.pcb.hdr), std)
                    if txt:
                        notes.append("layers: " + txt)
                dpcb.name_entries.append(entry)
                dest_fp_upper.add(u)
                if u in src_toc:
                    toc_add.append(src_toc[u])
                added_f += 1
                # 3D models referenced by this footprint
                for mid in set(re.findall(rb"MODELID=(\{[0-9A-Fa-f\-]+\})", _flat_bytes(src.pcb.tree[name]))):
                    mid = mid.upper()
                    if mid in dmodel_ids or mid not in src_models:
                        continue
                    r, _, data = src_models[mid]
                    if data is None:
                        notes.append("3D model %s has no embedded data - skipped" % mid.decode())
                        continue
                    models_st["Data"] = models_st.get("Data", b"") + r
                    models_st[str(model_count)] = data
                    model_count += 1
                    dmodel_ids.add(mid)
                    added_m += 1
                # no 3D body in the footprint, but the download has a separate STEP file -> embed it
                if not stp.has_body(dpcb.tree[name]):
                    if id(src) not in steps_cache:
                        steps_cache[id(src)] = stp.steps_of(src)
                    steps = steps_cache[id(src)]
                    pick = stp.pick_step(steps, name, (it.libref, real_name)) if steps else None
                    if pick:
                        try:
                            assert len(dpcb.models()) == model_count
                            notes.append(stp.embed(dpcb, name, pick, steps[pick], stp.mech_3d(std)))
                            model_count += 1
                            added_m += 1
                        except (ValueError, AssertionError) as e:
                            notes.append("3D model %s not embedded: %s" % (pick, e or "model table"))
                    elif steps:
                        notes.append("no 3D body; %d STEP files in the download, none named like the footprint"
                                     % len(steps))
                if id(src) not in layers_done:
                    layers_done.add(id(src))
                    # embedded fonts
                    sf = src.pcb.tree["Library"].get("EmbeddedFonts")
                    df = lib.get("EmbeddedFonts")
                    if sf and len(sf) > 4 and (not df or len(df) <= 4):
                        lib["EmbeddedFonts"] = sf
                        notes.append("embedded fonts copied")
                    if std is None:
                        _merge_layers(dpcb, src.pcb, notes)
        log("  + %s  [%s]  footprint: %s%s" % (real_name, it.src.label, ", ".join(fps) or "-",
                                                ("  (" + "; ".join(notes) + ")") if notes else ""))

    # ---- finalize SchLib
    if sk_changed:
        body = b"|KeyCount=%d" % len(dsch.section_keys)
        for i, (lr, key) in enumerate(dsch.section_keys.items()):
            body += b"|LibRef%d=%s|SectionKey%d=%s" % (i, lr.encode("cp1252", "replace"),
                                                       i, key.encode("cp1252", "replace"))
        dsch.tree["SectionKeys"] = rec(body)
    header = fset(header, b"CompCount", str(n_comp).encode())
    if weight:
        header = fset(header, b"Weight", str(weight).encode())
    dsch.tree["FileHeader"] = rec(header)
    dsch.header = header

    # ---- finalize PcbLib
    # the header is switched to the board's layers only once every footprint follows them ('Fix layers'):
    # switching it earlier would make the old footprints' layers unreadable for Fix layers
    if std is not None and added_f:
        if lay.header_matches(dpcb, std):
            lay.apply_standard_header(dpcb, std)
        else:
            log("  >>> The new footprints use your board's layers; the older ones in this library don't yet - "
                "click 'Fix layers...' once.")
    lib["Data"] = dpcb.hdr + struct.pack("<I", len(dpcb.name_entries)) + b"".join(dpcb.name_entries)
    if toc_add:
        toc = lib.setdefault("ComponentParamsTOC", {"Header": struct.pack("<I", 1)})
        old = rec_body(toc["Data"])[0] if "Data" in toc else b""
        toc["Data"] = rec(old + b"".join(l + b"\r\n" for l in toc_add))
    models_st["Header"] = struct.pack("<I", model_count)
    models_st.setdefault("Data", b"")
    return added_c, added_f, added_m


def _flat_bytes(node):
    if isinstance(node, bytes):
        return node
    return b"".join(_flat_bytes(v) for v in node.values())


def write_with_backup(dsch, dpcb, sch_path, pcb_path, backup_dir, log=print):
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    bdir = os.path.join(backup_dir, stamp)
    os.makedirs(bdir, exist_ok=True)
    for p in (sch_path, pcb_path):
        shutil.copy2(p, bdir)
    log("Backup of the original libraries: " + bdir)
    # write + verify BOTH temporary files first; only then replace the originals (never half a merge)
    jobs = ((dsch.tree, sch_path), (dpcb.tree, pcb_path))
    try:
        for tree, path in jobs:
            write_cfb(tree, path + ".merge_tmp")
            verify_file(path + ".merge_tmp", tree)
    except Exception:
        for _, path in jobs:
            try:
                os.remove(path + ".merge_tmp")
            except OSError:
                pass
        raise
    for _, path in jobs:
        os.replace(path + ".merge_tmp", path)
        log("Written + verified: " + path)
    added = getattr(dsch, "added", [])
    if added:
        bad = verify_written(sch_path, pcb_path, added, log)
        if bad:
            for p in (sch_path, pcb_path):
                shutil.copy2(os.path.join(bdir, os.path.basename(p)), p)
            log("✖ Pin/pad check FAILED after writing - the original libraries were restored from the backup.")
            raise RuntimeError("pin/pad check failed after writing; libraries restored")
    return bdir


def verify_written(sch_path, pcb_path, added, log=print):
    """re-read the written files and check every added part: pins <-> pads, and for swapped
    symbols that every template pin carries exactly the planned pad numbers. Returns # of hard failures."""
    s = SchLib(read_tree(sch_path))
    p = PcbLib(read_tree(pcb_path))
    fps = {n.upper(): n for n in p.names()}
    bad = 0
    log("Pin/pad check of the written library:")
    for a in added:
        recs = s.comp_records(a["name"])
        if recs is None:
            log("  ✖ %s: not found after writing" % a["name"])
            bad += 1
            continue
        for fp in a["fps"] or [None]:
            pads = sw.footprint_pads(p.tree[fps[fp.upper()]]) if fp and fp.upper() in fps else None
            if a["plan"]:
                probs = sw.symbol_pad_check(recs, pads, a["plan"].expected, a["template"], a["plan"].assign)
                if probs:
                    bad += 1
                    log("  ✖ %s ↔ %s: %s" % (a["name"], fp, "; ".join(probs)))
                else:
                    log("  ✓ %s ↔ %s: symbol '%s', every pad on the right pin" % (a["name"], fp, a["plan"].template))
            else:
                probs = sw.symbol_pad_check(recs, pads) if pads is not None else ["footprint not in PcbLib"]
                log(("  ⚠ %s ↔ %s: %s (downloaded symbol, unchanged)" % (a["name"], fp, "; ".join(probs)))
                    if probs else "  ✓ %s ↔ %s: pins match pads (downloaded symbol)" % (a["name"], fp))
    return bad


# =====================================================================
# CLI
# =====================================================================
if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("dest")
    ap.add_argument("--pref", default="MFG", choices=list(PREF_LABELS))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--backup")
    a = ap.parse_args()
    schs, pcbs = find_dest_libs(a.dest)
    sp, pp = os.path.join(a.dest, schs[0]), os.path.join(a.dest, pcbs[0])
    items, dsch, dpcb = plan(a.source, sp, pp, a.pref)
    for it in items:
        print("%-10s %-30s %-40s keep=%s %s" % (it.status, it.libref, it.src.label, it.keep, it.reason))
    if a.apply:
        print(apply(items, dsch, dpcb))
        write_with_backup(dsch, dpcb, sp, pp, a.backup or os.path.join(a.source, "_library_backups"))
