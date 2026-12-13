"""Mechanical layers: put every footprint item on YOUR board's layer of the same kind.

The board (.PcbDoc) is the standard: its mechanical layers have kinds (Component Outline, Designator,
3D Body, Courtyard, Component Center...). For a footprint, each mechanical item is classified by
  1. the kind the source library gives its layer (MECHKIND),
  2. the layer name ('Top Courtyard', 'Assembly'...),
  3. the usual numbering of untyped downloads (Mech 1 = 3D body, 13 = outline, 15 = courtyard, 16 = center),
  4. what the item is (a 3D body is always 3D body; a .Designator text always goes to the designator layer),
and moved to the board layer of that kind. Assembly drawings go to Component Outline. If a footprint
then has no outline at all, the lines of its 3D-body layer (the body outline) become the outline.
Items that can't be classified stay where they are and are reported.
"""
import re, struct
import olefile
import altium_merge_core as core

MECH_V7 = 0x01020000          # V7 layer id of Mechanical N = MECH_V7 + N
KINDS = {"AssemblyTop", "AssemblyBottom", "ComponentCenterTop", "ComponentCenterBottom", "ComponentOutlineTop",
         "ComponentOutlineBottom", "CourtyardTop", "CourtyardBottom", "DesignatorTop", "DesignatorBottom",
         "3DBodyTop", "3DBodyBottom"}
# what each kind becomes on your board (assembly drawing = the component outline)
TARGET = {"AssemblyTop": "ComponentOutlineTop", "AssemblyBottom": "ComponentOutlineBottom"}
NAME_RULES = [(r"court|crtyd", "Courtyard"), (r"assembly|assy|\bfab", "Assembly"), (r"3d|body", "3DBody"),
              (r"outline", "ComponentOutline"), (r"designator|ref\.?\s*des", "Designator"),
              (r"cent(er|re)|centroid|origin", "ComponentCenter")]
UNTYPED = {1: "3DBodyTop", 13: "AssemblyTop", 15: "CourtyardTop", 16: "ComponentCenterTop"}
TYPE_NAME = {1: "arc", 3: "via", 4: "track", 5: "text", 6: "fill", 11: "region", 12: "3D body"}


def kv_of(hdr):
    """PcbLib/PcbDoc header (with or without length prefix) -> dict"""
    if hdr[:4] != b"|" and len(hdr) > 4 and struct.unpack_from("<I", hdr, 0)[0] == len(hdr) - 4:
        hdr = hdr[4:]
    t = hdr.rstrip(b"\0").decode("cp1252", "replace").replace("\r", "").replace("\n", "")
    return dict(f.split("=", 1) for f in t.split("|") if "=" in f)


def mech_of(L):
    return L - 56 if 57 <= L <= 72 else None


def _side(kind):
    return "Bottom" if kind and kind.endswith("Bottom") else "Top"


class Standard:
    """the mechanical layers of your board"""
    def __init__(self, pcbdoc):
        self.path = pcbdoc
        o = olefile.OleFileIO(pcbdoc)
        try:
            self.kv = kv_of(o.openstream("Board6/Data").read())
            self.lkm = o.openstream("LayerKindMapping/Data").read() if o.exists("LayerKindMapping/Data") else None
        finally:
            o.close()
        self.layers = {}       # mech number -> (name, kind or None, enabled)
        for n in range(1, 17):
            L = 56 + n
            self.layers[n] = (self.kv.get("LAYER%dNAME" % L, "Mechanical %d" % n),
                              self.kv.get("LAYER%dMECHKIND" % L), self.kv.get("LAYER%dMECHENABLED" % L, "FALSE"))
        for k, v in self.kv.items():
            m = re.match(r"LAYER_V8_(\d+)LAYERID$", k)
            if m and MECH_V7 < int(v) <= MECH_V7 + 1024:
                n, i = int(v) - MECH_V7, m.group(1)
                if n > 16:
                    self.layers[n] = (self.kv.get("LAYER_V8_%sNAME" % i, "Mechanical %d" % n),
                                      self.kv.get("LAYER_V8_%sMECHKIND" % i),
                                      self.kv.get("LAYER_V8_%sMECHENABLED" % i, "FALSE"))
        self.by_kind = {}
        for n, (_, kind, _) in sorted(self.layers.items()):
            if kind and kind not in self.by_kind:
                self.by_kind[kind] = n
        self.pairs = [(k, v.strip()) for k, v in self.kv.items() if re.match(r"MECHPAIR\d+L[12]$", k)]

    def target(self, kind):
        """mechanical layer number for a kind (None if the board has no such layer)"""
        return self.by_kind.get(TARGET.get(kind, kind))

    def describe(self, n):
        return "Mech %d (%s)" % (n, self.layers.get(n, ("?",))[0])


# ------------------------------------------------------------ classification
def layer_kind(kv, L):
    """kind of mechanical layer L (57..72) in a source library header, or None"""
    n = mech_of(L)
    if n is None:
        return None
    kind = kv.get("LAYER%dMECHKIND" % L)
    if kind in KINDS:
        return kind
    name = kv.get("LAYER%dNAME" % L, "")
    if name and not re.fullmatch(r"\s*Mechanical\s*\d+\s*", name, re.I):
        side = "Bottom" if re.search(r"bot", name, re.I) else "Top"
        for rx, k in NAME_RULES:
            if re.search(rx, name, re.I):
                return k + side
    return UNTYPED.get(n)


def _untyped(kv, L):
    """layer kind was only guessed from the usual numbering (no layer kind, no telling name)"""
    if kv.get("LAYER%dMECHKIND" % L) in KINDS:
        return False
    name = kv.get("LAYER%dNAME" % L, "")
    return not (name and not re.fullmatch(r"\s*Mechanical\s*\d+\s*", name, re.I))


def _pad_box(prims):
    """bounding box of all pads (internal units), None without pads"""
    pads = []
    for t, b in prims:
        if t == 2 and len(b) > 4 and len(b[4]) >= 60:
            x, y, sx, sy = struct.unpack_from("<iiii", b[4], 13)
            rot = struct.unpack_from("<d", b[4], 52)[0] % 180
            if abs(rot - 90) < 0.01:
                sx, sy = sy, sx
            elif rot > 0.01:
                sx = sy = max(sx, sy)
            if sx > 0 and sy > 0:
                pads.append((x - sx / 2, y - sy / 2, x + sx / 2, y + sy / 2))
    if not pads:
        return None
    return (min(a[0] for a in pads), min(a[1] for a in pads), max(a[2] for a in pads), max(a[3] for a in pads))


def _line_box(b0, t):
    if t == 4:
        x1, y1, x2, y2 = struct.unpack_from("<iiii", b0, 13)
        return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)
    x, y, r = struct.unpack_from("<iii", b0, 13)
    return x - r, y - r, x + r, y + r


def _guess_by_shape(prims, cls, kv):
    """untyped layers (UNTYPED numbering is Ultra Librarian's; SamacSys uses 15 = body outline,
    16 = courtyard): the layer whose outline is the largest one around all pads is the courtyard, an untyped
    layer guessed as courtyard that is not becomes the assembly outline. {layer byte: new kind}"""
    boxes = {}
    for i, (n, k) in cls.items():
        t, b = prims[i]
        L = b[0][0]
        if t in (1, 4) and _untyped(kv, L) and not (k or "").startswith(("3DBody", "Designator")):
            bx = _line_box(b[0], t)
            o = boxes.get(L)
            boxes[L] = bx if o is None else (min(o[0], bx[0]), min(o[1], bx[1]), max(o[2], bx[2]), max(o[3], bx[3]))
    pb = _pad_box(prims)
    if pb is None or len(boxes) < 2:
        return {}
    enclosing = [L for L, bx in boxes.items()
                 if bx[0] <= pb[0] and bx[1] <= pb[1] and bx[2] >= pb[2] and bx[3] >= pb[3]]
    if not enclosing:
        return {}
    court = max(enclosing, key=lambda L: (boxes[L][2] - boxes[L][0]) * (boxes[L][3] - boxes[L][1]))
    cur = {prims[i][1][0][0]: k for i, (n, k) in cls.items() if prims[i][1][0][0] in boxes}
    if cur.get(court) == "CourtyardTop":
        return {}
    out = {court: "CourtyardTop"}
    for L, k in cur.items():
        if L != court and k == "CourtyardTop":
            out[L] = "AssemblyTop"
    return out


def _set_text(blk, fn):
    """region / 3D-body block: [layer][17 bytes][uint32 text length incl. NUL][text NUL][rest]; returns the block
    with fn(text) and the length updated. ValueError if the block doesn't look like that."""
    if len(blk) < 22:
        raise ValueError("record too short")
    n = struct.unpack_from("<I", blk, 18)[0]
    if 22 + n > len(blk) or n < 1 or blk[22 + n - 1] != 0:
        raise ValueError("record text not understood")
    text = fn(blk[22:22 + n - 1]) + b"\x00"
    return blk[:18] + struct.pack("<I", len(text)) + text + blk[22 + n:]


def text_lengths_ok(storage):
    """every region / 3D-body record has a consistent inner text length"""
    for t, b in _prims(storage["Data"])[1]:
        if t in (11, 12):
            try:
                _set_text(b[0], lambda x: x)
            except ValueError:
                return False
    return True


def _prims(data):
    """footprint Data stream -> (prefix, [(type, [blocks])]); None if it can't be parsed exactly"""
    q = 4 + struct.unpack_from("<I", data, 0)[0]
    pre, out = data[:q], []
    while q < len(data):
        t = data[q]
        q += 1
        blocks = []
        for _ in range({2: 6, 5: 2}.get(t, 1)):
            l = struct.unpack_from("<I", data, q)[0]
            q += 4
            blocks.append(data[q:q + l])
            q += l
        out.append((t, blocks))
    if q != len(data):
        raise ValueError("footprint data not understood")
    return pre, out


def _build(pre, prims):
    out = bytearray(pre)
    for t, blocks in prims:
        out.append(t)
        for b in blocks:
            out += struct.pack("<I", len(b)) + b
    return bytes(out)


def plan_footprint(storage, kv, std):
    """returns (moves, unknown): moves = {prim index: (old mech, new mech, kind)}, unknown = {mech: count}"""
    pre, prims = _prims(storage["Data"])
    cls = {}
    for i, (t, b) in enumerate(prims):
        if t in (2, 3) or not b or not b[0]:
            continue
        n = mech_of(b[0][0])
        if n is None:
            continue
        lk = layer_kind(kv, b[0][0])
        if t == 12:
            kind = "3DBody" + _side(lk)
        elif t == 5 and len(b) > 1 and re.search(rb"\.Designator", b[1], re.I):
            kind = "Designator" + _side(lk)
        else:
            kind = lk
        cls[i] = (n, kind)
    for L, kind in _guess_by_shape(prims, cls, kv).items():
        for i, (n, k) in list(cls.items()):
            if prims[i][1][0][0] == L and prims[i][0] != 12 and not (k or "").startswith("Designator"):
                cls[i] = (n, kind)
    # no outline after mapping -> the body-outline lines of the 3D layer become the outline
    # (per side: a stray bottom-outline line must not hide the top body outline)
    for side in ("Top", "Bottom"):
        if not any(k and TARGET.get(k, k) == "ComponentOutline" + side for _, k in cls.values()):
            for i, (n, k) in list(cls.items()):
                if k == "3DBody" + side and prims[i][0] in (1, 4):
                    cls[i] = (n, "ComponentOutline" + side)
    # lines / fills drawn on the 3D-body layer next to a real 3D body only hide its filled 2D look: dropped
    has_body = any(t == 12 for t, _ in prims)
    drops = {i for i, (n, k) in cls.items()
             if has_body and k and k.startswith("3DBody") and prims[i][0] in (1, 4, 6, 11)}
    moves, unknown = {}, {}
    for i, (n, kind) in cls.items():
        if i in drops:
            continue
        new = std.target(kind) if kind else None
        if new is None:
            unknown[n] = unknown.get(n, 0) + 1
        elif new != n:
            moves[i] = (n, new, TARGET.get(kind, kind))
    return moves, unknown, drops


def _drop_prims(storage, prims, drops):
    """remove primitives and renumber the per-primitive side tables. Returns the new storage dict, or raises
    ValueError when the side tables don't look as expected (then nothing is removed)."""
    keep = [i for i in range(len(prims)) if i not in drops]
    newpos = {old: new for new, old in enumerate(keep)}
    st = dict(storage)
    # PrimitiveGuids: 24-byte records (object type, position in Data, guid); record 0 is the footprint itself.
    # The object type is the primitive type, except region (11) = 89 and 3D body (12) = 90.
    pg = storage.get("PrimitiveGuids")
    if isinstance(pg, dict) and "Data" in pg:
        d = pg["Data"]
        if len(d) % 24:
            raise ValueError("PrimitiveGuids size")
        recs = [struct.unpack_from("<II16s", d, o) for o in range(0, len(d), 24)]
        for t, i, _ in recs[1:]:
            if i >= len(prims) or {11: 89, 12: 90}.get(prims[i][0], prims[i][0]) != t:
                raise ValueError("PrimitiveGuids do not match the primitives")
        out = [recs[0]] + [(t, newpos[i], g) for t, i, g in recs[1:] if i not in drops]
        st["PrimitiveGuids"] = dict(pg, Data=b"".join(struct.pack("<II16s", *r) for r in out),
                                    Header=struct.pack("<I", len(out)))
    # UniqueIDPrimitiveInformation: |PRIMITIVEINDEX=<position in Data>|...
    ui = storage.get("UniqueIDPrimitiveInformation")
    if isinstance(ui, dict) and ui.get("Data"):
        d, q, out = ui["Data"], 0, []
        while q < len(d):
            body, q = core.rec_body(d, q)
            m = re.search(rb"\|PRIMITIVEINDEX=(\d+)", body)
            if not m or int(m.group(1)) >= len(prims):
                raise ValueError("UniqueIDPrimitiveInformation not understood")
            old = int(m.group(1))
            if old in drops:
                continue
            out.append(core.rec(core.fset(body, b"PRIMITIVEINDEX", str(newpos[old]).encode())))
        st["UniqueIDPrimitiveInformation"] = dict(ui, Data=b"".join(out), Header=struct.pack("<I", len(out)))
    if "Header" in storage:
        if struct.unpack_from("<I", storage["Header"])[0] != len(prims):
            raise ValueError("primitive count in Header differs")
        st["Header"] = struct.pack("<I", len(keep))
    return st


def remap_footprint(storage, moves, drops=()):
    """new footprint storage with the planned items moved (and `drops` removed). Items whose layer can't be
    changed safely are left and returned in `skipped`."""
    pre, prims = _prims(storage["Data"])
    skipped = []
    for i, (old, new, _) in moves.items():
        if new > 16:
            skipped.append((i, old, new, "board layer above Mechanical 16"))
            continue
        t, blocks = prims[i]
        b = bytearray(blocks[0])
        b[0] = 56 + new
        ov, nv = struct.pack("<I", MECH_V7 + old), struct.pack("<I", MECH_V7 + new)
        hits = [m.start() for m in re.finditer(re.escape(ov), bytes(b[1:]))]
        if len(hits) > 1:
            skipped.append((i, old, new, "layer stored ambiguously"))
            continue
        for h in hits:
            b[1 + h:1 + h + 4] = nv
        if t in (11, 12):
            # region / 3D body: text with its own length at offset 18 - keep that length right (a wrong one
            # makes Altium drop the body when it saves the library)
            try:
                b = _set_text(bytes(b), lambda x: re.sub(rb"(V7_LAYER=)MECHANICAL%d(?!\d)" % old,
                                                          rb"\g<1>MECHANICAL%d" % new, x))
            except ValueError as e:
                skipped.append((i, old, new, str(e)))
                continue
        blocks = list(blocks)
        blocks[0] = b
        prims[i] = (t, blocks)
    st = dict(storage)
    if drops:
        try:
            st = _drop_prims(storage, prims, set(drops))
            prims = [x for i, x in enumerate(prims) if i not in drops]
        except ValueError as e:
            skipped.append((None, 0, 0, "3D-layer lines kept: %s" % e))
    st["Data"] = _build(pre, prims)
    if not text_lengths_ok(st):
        raise ValueError("internal check failed: a region / 3D-body record would be written inconsistently")
    return st, skipped


# ------------------------------------------------------------ library header
def apply_standard_header(pcb, std):
    """give the library the board's mechanical layer names, kinds and pairs (all header copies + kind table)"""
    body = pcb.hdr[4:].rstrip(b"\0")
    def setf(b, k, v):
        return core.fset(b, k.encode(), v.encode("cp1252", "replace"))

    def delf(b, k):
        return re.sub(rb"\|" + re.escape(k.encode()) + rb"=[^|]*", b"", b)
    kv = kv_of(body)
    groups = []   # (key prefix, mech number)
    for n in range(1, 17):
        groups.append(("LAYER%d" % (56 + n), n))
    for k, v in kv.items():
        m = re.match(r"(LAYER_V8_\d+|V9_CACHE_LAYER\d+_)LAYERID$", k)
        if m and v.isdigit() and MECH_V7 < int(v) <= MECH_V7 + 1024:
            groups.append((m.group(1), int(v) - MECH_V7))
    for prefix, n in groups:
        if n not in std.layers:
            continue
        name, kind, en = std.layers[n]
        if (prefix + "NAME") not in kv:
            continue
        body = setf(body, prefix + "NAME", name)
        body = setf(body, prefix + "MECHENABLED", en)
        body = setf(body, prefix + "MECHKIND", kind) if kind else delf(body, prefix + "MECHKIND")
    for k in [k for k in kv if re.match(r"MECHPAIR\d+L[12]$", k)]:
        body = delf(body, k)
    for k, v in std.pairs:
        body = setf(body, k, v)
    pcb.hdr = core.rec(body)
    lib = pcb.tree["Library"]
    lib["Data"] = pcb.hdr + struct.pack("<I", len(pcb.name_entries)) + b"".join(pcb.name_entries)
    if std.lkm:
        lib.setdefault("LayerKindMapping", {"Header": struct.pack("<I", 1)})["Data"] = std.lkm


def header_matches(pcb, std):
    """True when the library already has the board's mechanical layer kinds (Fix layers was run)"""
    kv = kv_of(pcb.hdr)
    return all(kv.get("LAYER%dMECHKIND" % (56 + n)) == std.layers[n][1] for n in range(1, 17))


def find_board(dest_dir):
    """the .PcbDoc of the project the library folder belongs to (searched upwards, then down)"""
    import os
    d = os.path.abspath(dest_dir)
    for _ in range(3):
        hits = []
        for root, dirs, files in os.walk(d):
            dirs[:] = [x for x in dirs if not x.startswith(("History", "Project Outputs", "__", "."))]
            hits += [os.path.join(root, f) for f in files if f.lower().endswith(".pcbdoc")]
            if len(hits) > 20:
                break
        if hits:
            return sorted(hits, key=len)[0]
        d = os.path.dirname(d)
    return ""


# ------------------------------------------------------------ ace_shared drawing norms
UNIT_MM = 2.54e-6                      # Altium internal unit (1/10000 mil) in mm
LINE_W = round(0.1 / UNIT_MM)          # outline and courtyard lines: 0.1 mm, as in ace_shared_library
MIN_COURTYARD_MM = 0.2                 # courtyard clearance around the pads below which a footprint is flagged
WIDTH_AT = {4: 29, 1: 41}              # track / arc: offset of the line width in the first block


def _norm_layers(std):
    kinds = ("ComponentOutlineTop", "ComponentOutlineBottom", "CourtyardTop", "CourtyardBottom")
    return {56 + std.by_kind[k] for k in kinds if std.by_kind.get(k, 99) <= 16}


def normalize_widths(storage, std):
    """outline and courtyard lines -> 0.1 mm. Returns (storage, number of lines changed)"""
    pre, prims = _prims(storage["Data"])
    layers, n = _norm_layers(std), 0
    for i, (t, blocks) in enumerate(prims):
        off = WIDTH_AT.get(t)
        if off is None or not blocks[0] or blocks[0][0] not in layers or len(blocks[0]) < off + 4:
            continue
        if struct.unpack_from("<i", blocks[0], off)[0] != LINE_W:
            b = bytearray(blocks[0])
            struct.pack_into("<i", b, off, LINE_W)
            prims[i] = (t, [bytes(b)] + list(blocks[1:]))
            n += 1
    if not n:
        return storage, 0
    st = dict(storage)
    st["Data"] = _build(pre, prims)
    return st, n


def courtyard_margin(storage, std):
    """smallest distance (mm) from the pads to the top courtyard, negative = courtyard cuts into the pads;
    None when the footprint has no courtyard lines or no pads"""
    cy = std.by_kind.get("CourtyardTop")
    if not cy or cy > 16:
        return None
    pads, lines = [], []
    for t, b in _prims(storage["Data"])[1]:
        if t == 2 and len(b) > 4 and len(b[4]) >= 60:
            x, y, sx, sy = struct.unpack_from("<iiii", b[4], 13)
            rot = struct.unpack_from("<d", b[4], 52)[0] % 180
            if abs(rot - 90) < 0.01:
                sx, sy = sy, sx
            elif rot > 0.01:
                sx = sy = max(sx, sy)
            if sx > 0 and sy > 0:
                pads.append((x - sx / 2, y - sy / 2, x + sx / 2, y + sy / 2))
        elif t == 4 and b[0] and b[0][0] == 56 + cy:
            x1, y1, x2, y2 = struct.unpack_from("<iiii", b[0], 13)
            lines.append((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)))
        elif t == 1 and b[0] and b[0][0] == 56 + cy:
            x, y, r = struct.unpack_from("<iii", b[0], 13)
            lines.append((x - r, y - r, x + r, y + r))
    if not pads or not lines:
        return None
    p0, p1 = min(a[0] for a in pads), min(a[1] for a in pads)
    p2, p3 = max(a[2] for a in pads), max(a[3] for a in pads)
    c0, c1 = min(a[0] for a in lines), min(a[1] for a in lines)
    c2, c3 = max(a[2] for a in lines), max(a[3] for a in lines)
    return round(min(p0 - c0, p1 - c1, c2 - p2, c3 - p3) * UNIT_MM, 3)


def summary(moves):
    agg = {}
    for o, n, k in moves.values():
        agg[(o, n, k)] = agg.get((o, n, k), 0) + 1
    return "; ".join("%d× Mech %d → %d (%s)" % (c, o, n, k) for (o, n, k), c in sorted(agg.items()))


def remap_into(pcb, name, kv, std):
    """remap footprint `name` of `pcb` in place. Returns (moved count, report text or '')"""
    moves, unknown, drops = plan_footprint(pcb.tree[name], kv, std)
    text = summary(moves)
    if moves or drops:
        pcb.tree[name], skipped = remap_footprint(pcb.tree[name], moves, drops)
        if drops and not any(i is None for i, *_ in skipped):
            text += ("; " if text else "") + "%d line(s) removed from the 3D-body layer (the 3D body shows " \
                                              "filled)" % len(drops)
        if skipped:
            text += "; NOT done: " + ", ".join(why if i is None else "Mech %d→%d (%s)" % (o, n, why)
                                               for i, o, n, why in skipped)
    if unknown:
        text += ("; " if text else "") + "left as is (layer kind unknown): " + ", ".join(
            "%d× Mech %d" % (c, m) for m, c in sorted(unknown.items()))
    pcb.tree[name], nw = normalize_widths(pcb.tree[name], std)
    if nw:
        text += ("; " if text else "") + "%d outline/courtyard line(s) set to 0.1 mm" % nw
    m = courtyard_margin(pcb.tree[name], std)
    if m is not None and m < MIN_COURTYARD_MM:
        text += ("; " if text else "") + ("⚠ courtyard cuts into the pads (%.2f mm)" % m if m < 0 else
                                          "⚠ courtyard only %.2f mm from the pads (ace_shared: 0.2-0.25 mm)" % m)
    return len(moves) + len(drops) + nw, text


def fix_library(pcb, std, kv_for, log=print):
    """remap every footprint of a library (kv_for(name) -> header dict of its original library) and give the
    library the board's layer setup. Returns number of footprints changed."""
    changed = 0
    standard_already = header_matches(pcb, std)   # then the library's own layer kinds are the board's: reliable
    for name in pcb.names():
        key = next((k for k in pcb.tree if k.upper() == name.upper() and isinstance(pcb.tree[k], dict)), None)
        if key is None:
            log("  ! %s: stored under another name - skipped" % name)
            continue
        # once the library follows the board, its own layer kinds describe every footprint
        kv, origin = (kv_of(pcb.hdr), None) if standard_already else kv_for(name)
        n, text = remap_into(pcb, key, kv, std)
        changed += bool(n)
        if text:
            log("  %s%s: %s" % (name, " [layers read from %s]" % origin if origin else
                                " [⚠ check in Altium: download not in the starting folder, layer kinds taken "
                                "from this library's layer names]" if n and not standard_already else "", text))
    apply_standard_header(pcb, std)
    return changed


# ------------------------------------------------------------ courtyard redraw (ace_shared style)
COURTYARD_MM = 0.25                    # ace_shared: 0.25 mm around pads and body on small parts
TRACK_TEMPLATE = bytes.fromhex("450c00ffffffffffffffffffff") + bytes(16) + struct.pack("<i", LINE_W) + bytes(8) + \
    struct.pack("<I", 0x01020000 + 13) + bytes(4)        # a 49-byte track as Altium writes it (layer patched)


def _track(layer_mech, x1, y1, x2, y2):
    b = bytearray(TRACK_TEMPLATE)
    b[0] = 56 + layer_mech
    struct.pack_into("<iiiii", b, 13, x1, y1, x2, y2, LINE_W)
    struct.pack_into("<I", b, 41, 0x01020000 + layer_mech)
    return bytes(b)


def redraw_courtyard(storage, std, margin_mm=COURTYARD_MM):
    """replace the top courtyard by a rectangle margin_mm around all pads and the component outline (rounded
    out to 0.05 mm), lines 0.1 mm. Returns (storage, (w, h) in mm); raises ValueError if it can't."""
    import uuid
    cy, ol = std.by_kind.get("CourtyardTop"), std.by_kind.get("ComponentOutlineTop")
    if not cy or cy > 16:
        raise ValueError("the board has no Top Courtyard layer on Mechanical 1-16")
    pre, prims = _prims(storage["Data"])
    pb = _pad_box(prims)
    if pb is None:
        raise ValueError("no pads")
    x0, y0, x1, y1 = pb
    for t, b in prims:
        if t in (1, 4) and b[0] and b[0][0] == 56 + (ol or 0):
            bx = _line_box(b[0], t)
            x0, y0, x1, y1 = min(x0, bx[0]), min(y0, bx[1]), max(x1, bx[2]), max(y1, bx[3])
    m, step = margin_mm / UNIT_MM, 0.05 / UNIT_MM
    import math
    x0, y0 = math.floor((x0 - m) / step) * step, math.floor((y0 - m) / step) * step
    x1, y1 = math.ceil((x1 + m) / step) * step, math.ceil((y1 + m) / step) * step
    x0, y0, x1, y1 = (int(round(v)) for v in (x0, y0, x1, y1))
    drops = {i for i, (t, b) in enumerate(prims) if t in (1, 4) and b[0] and b[0][0] == 56 + cy}
    st = _drop_prims(storage, prims, drops) if drops else dict(storage)   # side tables only
    prims = [p for i, p in enumerate(prims) if i not in drops]
    new = [_track(cy, x0, y0, x1, y0), _track(cy, x1, y0, x1, y1), _track(cy, x1, y1, x0, y1),
           _track(cy, x0, y1, x0, y0)]
    n0 = len(prims)
    prims = prims + [(4, [b]) for b in new]
    st["Data"] = _build(pre, prims)
    st["Header"] = struct.pack("<I", len(prims))
    pg = st.get("PrimitiveGuids")
    if isinstance(pg, dict) and "Data" in pg:
        d = pg["Data"] + b"".join(struct.pack("<II", 4, n0 + k) + uuid.uuid4().bytes for k in range(4))
        st["PrimitiveGuids"] = dict(pg, Data=d, Header=struct.pack("<I", len(d) // 24))
    return st, ((x1 - x0) * UNIT_MM, (y1 - y0) * UNIT_MM)
