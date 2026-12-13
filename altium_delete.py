"""Deleting a part: from a SchLib/PcbLib pair (destination libraries, or a downloaded source library)
and from the starting folder (zip or loose files, which go to the Recycle Bin).
A footprint is only removed when no other part of the same library still uses it; a 3D model only
when no remaining footprint uses it.
"""
import copy, os, re, struct, tempfile, zipfile
import altium_merge_core as core

_SEG_KEY = re.compile(rb"\|(%UTF8%)?([A-Za-z]+)(\d+)=")


# ---------------------------------------------------------------- SchLib
def remove_component(sch, libref):
    """remove one part from a core.SchLib (tree + header updated in place). Returns its footprint names."""
    refs = sch.librefs()
    if libref not in refs:
        raise KeyError("part '%s' not in the library" % libref)
    i = refs.index(libref)
    recs = sch.comp_records(libref) or []
    fps = core.comp_info(recs)["fps"]
    h = sch.header
    start = h.index(b"|LibRef0=")
    segs = [sch.header_segment(k) for k in range(len(refs))]
    if b"".join(segs) != h[start:]:
        raise RuntimeError("unexpected library header layout - nothing deleted")
    out = []
    for k, seg in enumerate(segs):
        if k == i:
            continue
        n = len(out)
        out.append(_SEG_KEY.sub(lambda m: m.group(0) if int(m.group(3)) != k else
                                b"|%s%s%d=" % (m.group(1) or b"", m.group(2), n), seg))
    h = h[:start] + b"".join(out)
    h = core.fset(h, b"CompCount", str(len(refs) - 1).encode())
    w = int(core.fget(h, b"Weight") or 0)
    if w:
        h = core.fset(h, b"Weight", str(max(0, w - len(recs))).encode())
    storage = sch.storage_of(libref)
    sch.tree.pop(storage, None)
    if libref in sch.section_keys:
        del sch.section_keys[libref]
        if sch.section_keys:
            body = b"|KeyCount=%d" % len(sch.section_keys)
            for n, (lr, key) in enumerate(sch.section_keys.items()):
                body += b"|LibRef%d=%s|SectionKey%d=%s" % (n, lr.encode("cp1252", "replace"),
                                                           n, key.encode("cp1252", "replace"))
            sch.tree["SectionKeys"] = core.rec(body)
        else:
            sch.tree.pop("SectionKeys", None)
    sch.header = h
    sch.tree["FileHeader"] = core.rec(h)
    return fps


def used_footprints(sch):
    used = set()
    for lr in sch.librefs():
        used |= {f.upper() for f in core.comp_info(sch.comp_records(lr))["fps"]}
    return used


# ---------------------------------------------------------------- PcbLib
def remove_footprints(pcb, names):
    """remove footprints (and the 3D models only they use) from a core.PcbLib.
    Returns (removed footprint names, number of 3D models removed, notes)."""
    want = {n.upper() for n in names}
    removed, notes, gone_storages = [], [], []
    keep_entries = []
    for e in pcb.name_entries:
        nm = e[5:].decode("cp1252")
        if nm.upper() not in want:
            keep_entries.append(e)
            continue
        key = next((k for k in pcb.tree if k.upper() == nm.upper() and isinstance(pcb.tree[k], dict)), None)
        if key is None:
            notes.append("footprint %s kept (stored under another name - delete it in Altium)" % nm)
            keep_entries.append(e)
            continue
        gone_storages.append(pcb.tree.pop(key))
        removed.append(nm)
    if not removed:
        return removed, 0, notes
    pcb.name_entries = keep_entries
    lib = pcb.tree["Library"]
    lib["Data"] = pcb.hdr + struct.pack("<I", len(keep_entries)) + b"".join(keep_entries)
    # component parameter table
    gone = {n.upper() for n in removed}
    toc = lib.get("ComponentParamsTOC")
    if isinstance(toc, dict) and "Data" in toc:
        lines = [l for l in core.rec_body(toc["Data"])[0].split(b"\r\n") if l]
        lines = [l for l in lines if (core.fget(b"|" + l, b"Name") or b"").decode("cp1252").upper() not in gone]
        toc["Data"] = core.rec(b"".join(l + b"\r\n" for l in lines))
    # 3D models used only by the removed footprints
    ids = lambda node: {m.upper() for m in re.findall(rb"MODELID=(\{[0-9A-Fa-f\-]+\})", core._flat_bytes(node))}
    cand = set().union(*(ids(s) for s in gone_storages))
    still = set()
    for e in keep_entries:
        nm = e[5:].decode("cp1252")
        st = next((pcb.tree[k] for k in pcb.tree if k.upper() == nm.upper() and isinstance(pcb.tree[k], dict)), None)
        if st is not None:
            still |= ids(st)
    drop = cand - still
    n_models = 0
    M = lib.get("Models")
    if drop and isinstance(M, dict):
        models = pcb.models()
        if any(m[1] in drop for m in models):
            newM = {k: v for k, v in M.items() if not k.isdigit() and k not in ("Header", "Data")}
            data, n = b"", 0
            for r, mid, stream in models:
                if mid in drop:
                    n_models += 1
                    continue
                data += r
                if stream is not None:
                    newM[str(n)] = stream
                n += 1
            newM["Header"], newM["Data"] = struct.pack("<I", n), data
            lib["Models"] = newM
    return removed, n_models, notes


def delete_part(sch, pcb, libref):
    """remove a part and the footprints no other part uses. Returns a human-readable summary list."""
    fps = remove_component(sch, libref)
    done = ["symbol %s" % libref]
    if pcb is not None and fps:
        used = used_footprints(sch)
        unused = [f for f in fps if f.upper() not in used]
        shared = [f for f in fps if f.upper() in used]
        rf, nm, notes = remove_footprints(pcb, unused)
        if rf:
            done.append("footprint " + ", ".join(rf))
        if nm:
            done.append("%d 3D model(s)" % nm)
        if shared:
            done.append("footprint %s kept (used by other parts)" % ", ".join(shared))
        done += notes
    return done


# ---------------------------------------------------------------- files
def to_recycle_bin(paths):
    """move files to the Windows Recycle Bin (undo = restore from there)"""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 4, 0x10, 0x40, 0x400
    files = "".join(os.path.abspath(p) + "\0" for p in paths) + "\0"
    op = SHFILEOPSTRUCTW(None, FO_DELETE, files, None,
                         FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI, False, None, None)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc or op.fAnyOperationsAborted or any(os.path.exists(p) for p in paths):
        raise OSError("could not move to the Recycle Bin (code %s): %s" % (rc, ", ".join(paths)))


def _cfb_bytes(tree):
    fd, tmp = tempfile.mkstemp(suffix=".cfb")
    os.close(fd)
    try:
        core.write_cfb(tree, tmp)
        core.verify_file(tmp, tree)
        with open(tmp, "rb") as f:
            return f.read()
    finally:
        os.remove(tmp)


def delete_from_source(src, libref):
    """remove a part from the starting folder. A file that only held this part goes to the Recycle Bin;
    a zip / library with other parts is rewritten without it (the original goes to the Recycle Bin).
    Returns a summary string."""
    path = src.path
    only = len(src.sch.librefs()) == 1
    if src.kind == "loose":
        files = [os.path.join(os.path.dirname(path), m) for m in (src.sch_member, src.pcb_member) if m]
        if only:
            to_recycle_bin(files)
            return "moved %s to the Recycle Bin" % " + ".join(os.path.basename(f) for f in files)
        sch_b, pcb_b, done = _reduced(src, libref)
        to_recycle_bin(files)
        with open(files[0], "wb") as f:
            f.write(sch_b)
        if pcb_b is not None and len(files) > 1:
            with open(files[1], "wb") as f:
                f.write(pcb_b)
        return "removed %s from %s (old file in the Recycle Bin)" % (", ".join(done), os.path.basename(files[0]))
    # zip
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()
        blobs = {i.filename: z.read(i.filename) for i in infos}
    drop = set()
    if only:
        drop = {m for m in (src.sch_member, src.pcb_member) if m}
        left = [n for n in blobs if n not in drop and n.lower().endswith(".schlib")]
        if not left:
            to_recycle_bin([path])
            return "moved %s to the Recycle Bin" % os.path.basename(path)
        what = "removed %s from %s" % (" + ".join(os.path.basename(m) for m in sorted(drop)), os.path.basename(path))
    else:
        sch_b, pcb_b, done = _reduced(src, libref)
        blobs[src.sch_member] = sch_b
        if pcb_b is not None:
            blobs[src.pcb_member] = pcb_b
        what = "removed %s from %s" % (", ".join(done), os.path.basename(path))
    tmp = path + ".delete_tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for i in infos:
            if i.filename not in drop:
                z.writestr(i, blobs[i.filename], compress_type=zipfile.ZIP_DEFLATED)
    try:
        with zipfile.ZipFile(tmp) as z:
            if z.testzip() is not None:
                raise RuntimeError("new zip is damaged")
        to_recycle_bin([path])
    except Exception:
        os.remove(tmp)
        raise
    os.replace(tmp, path)
    return what + " (old zip in the Recycle Bin)"


def _reduced(src, libref):
    """bytes of the source SchLib/PcbLib without the part (src objects are re-read, not changed)"""
    sch = core.SchLib(copy.deepcopy(src.sch.tree))
    pcb = core.PcbLib(copy.deepcopy(src.pcb.tree)) if src.pcb is not None else None
    done = delete_part(sch, pcb, libref)
    return _cfb_bytes(sch.tree), (_cfb_bytes(pcb.tree) if pcb is not None else None), done
