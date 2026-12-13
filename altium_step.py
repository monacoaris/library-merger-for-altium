"""Embed a separate STEP file (SamacSys, Ultra Librarian ... ship it next to the PcbLib) as the 3D body of a
footprint that has none.

The STEP is stored compressed in the PcbLib's Library/Models storage, exactly like a model embedded by Altium.
The footprint gets a 3D body on the board's 3D-body layer: a rectangle around the model's outline, standoff and
overall height from the model, model placed at the footprint origin without rotation (the providers export
footprint and model with the same origin).
"""
import os
import re
import struct
import uuid
import zipfile
import zlib

import altium_layers as lay

UNIT_MM = 2.54e-6                      # 1 internal unit = 1/10000 mil
STEP_EXT = (".stp", ".step")

# 3D body text, as Altium writes it (taken from a body Altium created); {..} are filled in
BODY_TEXT = ("V7_LAYER=MECHANICAL{mech}|NAME= |KIND=0|SUBPOLYINDEX=-1|UNIONINDEX=0|ARCRESOLUTION=0.5mil|"
             "ISSHAPEBASED=FALSE|CAVITYHEIGHT=0mil|STANDOFFHEIGHT={standoff}mil|OVERALLHEIGHT={height}mil|"
             "BODYPROJECTION=0|ARCRESOLUTION=0.5mil|BODYCOLOR3D=8421504|BODYOPACITY3D=1.000|IDENTIFIER=|TEXTURE=|"
             "TEXTURECENTERX=0mil|TEXTURECENTERY=0mil|TEXTURESIZEX=0mil|TEXTURESIZEY=0mil|"
             "TEXTUREROTATION= 0.00000000000000E+0000|MODELID={mid}|MODEL.CHECKSUM={ck}|MODEL.EMBED=TRUE|"
             "MODEL.NAME={name}|MODEL.2D.X=0mil|MODEL.2D.Y=0mil|MODEL.2D.ROTATION=0.000|MODEL.3D.ROTX=0.000|"
             "MODEL.3D.ROTY=0.000|MODEL.3D.ROTZ=0.000|MODEL.3D.DZ=0mil|MODEL.MODELTYPE=1|"
             "MODEL.MODELSOURCE=Undefined")
BODY_PREFIX = b"\x0c\x00" + b"\xff" * 10 + b"\x00" * 5   # same in every body Altium wrote


# ---------------------------------------------------------------- STEP reading
def _mil(mm):
    return ("%.4f" % (mm / 0.0254)).rstrip("0").rstrip(".")


def step_box(data):
    """(xmin, xmax, ymin, ymax, zmin, zmax) in mm from the model's vertices. Raises ValueError if the file
    can't be measured reliably (unknown unit, no vertices, parts moved/rotated inside the file)."""
    t = data.decode("latin-1")
    if not t.lstrip().startswith("ISO-10303-21"):
        raise ValueError("not a STEP file")
    if re.search(r"SI_UNIT\s*\(\s*\.MILLI\.\s*,\s*\.METRE\.", t):
        scale = 1.0
    elif re.search(r"CONVERSION_BASED_UNIT\s*\(\s*'INCH'", t, re.I):
        scale = 25.4
    elif re.search(r"SI_UNIT\s*\(\s*\$\s*,\s*\.METRE\.", t):
        scale = 1000.0
    else:
        raise ValueError("unknown length unit")
    ent = {m.group(1): m.group(2) for m in re.finditer(r"#(\d+)\s*=\s*([^;]*);", t)}

    def nums(ref):
        m = re.search(r"\(([^()]*)\)\s*\)?\s*$", ent.get(ref, ""))
        return tuple(float(x) for x in m.group(1).split(",")) if m else None

    # sub-parts placed with a transform: only identity placements are understood
    for v in ent.values():
        if v.startswith("ITEM_DEFINED_TRANSFORMATION"):
            for ax in re.findall(r"#(\d+)", v):
                refs = re.findall(r"#(\d+)", ent.get(ax, ""))
                if len(refs) != 3 or nums(refs[0]) is None:
                    raise ValueError("assembly placement not understood")
                p, z, x = nums(refs[0]), nums(refs[1]), nums(refs[2])
                if (any(abs(a) > 1e-9 for a in p) or z is None or x is None
                        or any(abs(a - b) > 1e-9 for a, b in zip(z, (0, 0, 1)))
                        or any(abs(a - b) > 1e-9 for a, b in zip(x, (1, 0, 0)))):
                    raise ValueError("the model's parts are moved or rotated inside the file")
    pts = []
    for v in ent.values():
        if v.startswith("VERTEX_POINT"):
            r = re.findall(r"#(\d+)", v)
            p = nums(r[-1]) if r else None
            if p and len(p) == 3:
                pts.append(p)
    if len(pts) < 4:
        raise ValueError("no vertices found")
    xs, ys, zs = ([p[i] * scale for p in pts] for i in range(3))
    return min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)


def steps_of(src):
    """STEP files that came with a download: {name: bytes}. Zip: every .stp/.step inside; loose files: STEP
    files in the same folder with the same name as the PcbLib."""
    out = {}
    try:
        if src.kind == "zip":
            with zipfile.ZipFile(src.path) as z:
                for m in z.namelist():
                    if m.lower().endswith(STEP_EXT):
                        out[m] = z.read(m)
        elif src.kind == "loose" and src.pcb_member:
            folder = os.path.dirname(src.path)
            stem = os.path.splitext(src.pcb_member)[0].lower()
            for fn in os.listdir(folder):
                if fn.lower().endswith(STEP_EXT) and os.path.splitext(fn)[0].lower() == stem:
                    with open(os.path.join(folder, fn), "rb") as f:
                        out[fn] = f.read()
    except (OSError, zipfile.BadZipFile):
        pass
    return out


def pick_step(steps, footprint, parts=()):
    """the STEP for this footprint: the only one, or the one named like the footprint or one of its parts"""
    if len(steps) == 1:
        return next(iter(steps))
    keys = [k.upper() for k in (footprint,) + tuple(parts) if k]
    for name in steps:
        stem = os.path.splitext(os.path.basename(name))[0].upper()
        if stem in keys:
            return name
    return None


# ---------------------------------------------------------------- footprint side
def has_body(storage):
    _, prims = lay._prims(storage["Data"])
    return any(t == 12 for t, _ in prims)


def _s32(v):
    v &= 0xFFFFFFFF
    return v - 2 ** 32 if v >= 2 ** 31 else v


def embed(pcb, fp_key, step_name, step_data, mech=1):
    """adds the STEP as an embedded model + a 3D body on Mechanical <mech> to footprint fp_key (a key of
    pcb.tree). Returns a short description; raises ValueError (nothing changed) if it can't be done."""
    st = pcb.tree[fp_key]
    if has_body(st):
        raise ValueError("already has a 3D body")
    x0, x1, y0, y1, z0, z1 = step_box(step_data)
    if x1 - x0 < 0.05 or y1 - y0 < 0.05 or z1 <= 0:
        raise ValueError("model size not plausible")
    if not 1 <= mech <= 16:
        raise ValueError("3D layer is not Mechanical 1-16")
    name = os.path.basename(step_name)
    mid = "{%s}" % str(uuid.uuid4()).upper()
    # Altium's own checksum algorithm is not published; it only marks the copy of the file
    ck = _s32(zlib.crc32(step_data))
    text = BODY_TEXT.format(mech=mech, standoff=_mil(max(z0, 0.0)), height=_mil(z1), mid=mid, ck=ck,
                            name=name).encode("cp1252", "replace") + b"\x00"
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    verts = struct.pack("<I", 4) + b"".join(struct.pack("<dd", round(x / UNIT_MM), round(y / UNIT_MM))
                                              for x, y in corners)
    body = bytes([56 + mech]) + BODY_PREFIX + struct.pack("<I", len(text)) + text + verts

    # ---- footprint: primitive + count + id table (3D body = object type 90)
    pre, prims = lay._prims(st["Data"])
    new = dict(st)
    new["Data"] = lay._build(pre, prims + [(12, [body])])
    new["Header"] = struct.pack("<I", len(prims) + 1)
    pg = st.get("PrimitiveGuids")
    if isinstance(pg, dict) and "Data" in pg:
        d = pg["Data"]
        if len(d) % 24 or struct.unpack_from("<I", pg.get("Header", b"\0\0\0\0"), 0)[0] != len(d) // 24:
            raise ValueError("footprint id table not understood")
        d += struct.pack("<II", 90, len(prims)) + uuid.uuid4().bytes
        new["PrimitiveGuids"] = dict(pg, Data=d, Header=struct.pack("<I", len(d) // 24))
    # footprint height parameter (shown in Altium's footprint list) if it was empty
    par = st.get("Parameters")
    if isinstance(par, bytes) and re.search(rb"\|HEIGHT=0(?:mil)?\|", par):
        body_p = par[4:].replace(b"|HEIGHT=0mil|", b"|HEIGHT=%smil|" % _mil(z1).encode(), 1)
        body_p = body_p.replace(b"|HEIGHT=0|", b"|HEIGHT=%smil|" % _mil(z1).encode(), 1)
        new["Parameters"] = struct.pack("<I", len(body_p)) + body_p

    # ---- library: embedded model
    lib = pcb.tree["Library"]
    ms = lib.setdefault("Models", {"Header": struct.pack("<I", 0), "Data": b""})
    n = len(pcb.models())
    r = ("EMBED=TRUE|MODELSOURCE=Undefined|ID=%s|ROTX=0.000|ROTY=0.000|ROTZ=0.000|DZ=0|CHECKSUM=%d|NAME=%s"
         % (mid, ck, name)).encode("cp1252", "replace") + b"\x00"
    ms["Data"] = ms.get("Data", b"") + struct.pack("<I", len(r)) + r
    ms[str(n)] = zlib.compress(step_data, 9)
    ms["Header"] = struct.pack("<I", n + 1)
    pcb.tree[fp_key] = new
    return "3D model %s embedded (%.2f x %.2f mm, height %.2f mm)" % (name, x1 - x0, y1 - y0, z1)


def mech_3d(std):
    """the board's 3D-body (top) layer, Mechanical 1 when unknown"""
    if std is not None:
        for n, (_, kind, _) in std.layers.items():
            if kind == "3DBodyTop" and 1 <= n <= 16:
                return n
    return 1


def add_missing(pcb, sources, std=None, log=print):
    """every footprint of the library without a 3D body whose download (still in the starting folder) has a
    STEP file gets it embedded. Returns the number of footprints that got a model."""
    by_fp = {}
    for s in sources:
        if s.pcb is not None:
            for n in s.pcb.names():
                by_fp.setdefault(n.upper(), s)
    cache, done = {}, 0
    for name in pcb.names():
        key = next((k for k in pcb.tree if k.upper() == name.upper() and isinstance(pcb.tree[k], dict)), None)
        src = by_fp.get(name.upper())
        if key is None or src is None or has_body(pcb.tree[key]):
            continue
        if id(src) not in cache:
            cache[id(src)] = steps_of(src)
        steps = cache[id(src)]
        if not steps:
            continue
        pick = pick_step(steps, name, tuple(src.sch.librefs()))
        if pick is None:
            log("  %s: no 3D body; %d STEP files in %s, none named like the footprint" % (name, len(steps), src.label))
            continue
        try:
            log("  %s: %s [from %s]" % (name, embed(pcb, key, pick, steps[pick], mech_3d(std)), src.label))
            done += 1
        except ValueError as e:
            log("  ! %s: 3D model %s not embedded: %s" % (name, pick, e))
    return done
