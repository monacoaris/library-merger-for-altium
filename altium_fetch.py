"""Getting parts in: open a provider's search page for an MPN, and pick up the zips the browser
downloads (watch the Downloads folder, check each zip, move complete ones into the starting folder).
No GUI code here; nothing is downloaded by this module - the browser does that, logged in as you.
"""
import os, re, shutil, urllib.parse, webbrowser, zipfile

# provider name -> search URL ({q} = the URL-encoded part number). Order = default fallback order.
PROVIDERS = {
    "SamacSys": "https://componentsearchengine.com/search?term={q}",
    "Ultra Librarian": "https://app.ultralibrarian.com/search?queryText={q}",
    "SnapEDA": "https://www.snapeda.com/search/?q={q}",
}
DEFAULT_ORDER = list(PROVIDERS)

# files in a zip that show it is a CAD download (even when it has no Altium library in it)
CAD_EXT = (".schlib", ".pcblib", ".intlib", ".libpkg", ".step", ".stp", ".bxl", ".epw",
           ".kicad_mod", ".kicad_sym", ".lbr", ".olb", ".dra")
PARTIAL_EXT = (".crdownload", ".part", ".partial", ".download", ".tmp")


def search_url(provider, mpn):
    return PROVIDERS[provider].format(q=urllib.parse.quote(mpn.strip(), safe=""))


def open_search(provider, mpn):
    webbrowser.open(search_url(provider, mpn), new=2)


def downloads_folder():
    """the user's real Downloads folder (it can be moved, e.g. into OneDrive), else ~/Downloads"""
    try:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]
        fid = GUID(0x374DE290, 0x123F, 0x4565, (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
        p = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(p)) == 0:
            path = p.value
            ctypes.windll.ole32.CoTaskMemFree(p)
            if path and os.path.isdir(path):
                return path
    except Exception:  # noqa
        pass
    return os.path.join(os.path.expanduser("~"), "Downloads")


def norm_mpn(s):
    return re.sub(r"[^A-Z0-9]", "", s.upper())


class ZipCheck:
    """what a downloaded zip contains. complete = at least one SchLib with its PcbLib"""
    def __init__(self, path):
        self.path, self.error = path, None
        self.sch, self.pcb, self.cad, self.pairs = [], [], [], []
        try:
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
        except Exception as e:  # noqa
            self.error = str(e)
            return
        self.sch = [n for n in names if n.lower().endswith(".schlib")]
        self.pcb = [n for n in names if n.lower().endswith(".pcblib")]
        self.cad = [n for n in names if n.lower().endswith(CAD_EXT)]
        import altium_merge_core as core
        self.pairs = core._pair({n: n for n in self.sch + self.pcb})

    @property
    def complete(self):
        return any(p for _, p in self.pairs)

    @property
    def is_cad(self):
        return bool(self.cad)

    def missing(self):
        if not self.sch and not self.pcb:
            kinds = sorted({os.path.splitext(n)[1].lower() for n in self.cad})
            return "no Altium library in it (only %s)" % ", ".join(kinds) if kinds else "no Altium library in it"
        if not self.sch:
            return "no schematic symbol (.SchLib)"
        return "no footprint (.PcbLib) for the symbol"


class Watcher:
    """polls a folder; reports each NEW .zip once it is fully written (call poll() every ~2 s).
    Files already there when the watcher starts are ignored."""
    def __init__(self, folder):
        self.folder = folder
        self.seen = set(self._list())
        self.pending = {}   # name -> (size, mtime) at the last poll, until it stops changing

    def _list(self):
        try:
            return [f for f in os.listdir(self.folder) if f.lower().endswith(".zip")]
        except OSError:
            return []

    def poll(self):
        """returns the full paths of zips that are new and finished"""
        ready = []
        try:
            all_files = set(os.listdir(self.folder))
        except OSError:
            return ready
        names = self._list()
        self.seen &= set(names)   # a file moved away and downloaded again under the same name is new again
        for f in names:
            if f in self.seen:
                continue
            full = os.path.join(self.folder, f)
            # Firefox puts an empty placeholder .zip next to the .part file while downloading
            if any(f + ext in all_files for ext in PARTIAL_EXT):
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            sig = (st.st_size, st.st_mtime)
            if st.st_size == 0 or self.pending.get(f) != sig:
                self.pending[f] = sig       # still growing (or just appeared): look again next poll
                continue
            try:
                with zipfile.ZipFile(full):
                    pass
            except Exception:  # noqa  (not readable yet, or not a zip at all: try again later)
                continue
            self.pending.pop(f, None)
            self.seen.add(f)
            ready.append(full)
        return ready


def _same_file(a, b):
    if os.path.getsize(a) != os.path.getsize(b):
        return False
    with open(a, "rb") as fa, open(b, "rb") as fb:
        return fa.read() == fb.read()


def move_into(path, dest_dir):
    """move a zip into dest_dir. Returns (new_path, note). An identical file already there is not
    copied again (new_path None); a different file with the same name gets ' (2)' etc."""
    name = os.path.basename(path)
    target = os.path.join(dest_dir, name)
    if os.path.exists(target):
        if _same_file(path, target):
            return None, "already in the starting folder"
        stem, ext = os.path.splitext(name)
        n = 2
        while os.path.exists(os.path.join(dest_dir, "%s (%d)%s" % (stem, n, ext))):
            n += 1
        target = os.path.join(dest_dir, "%s (%d)%s" % (stem, n, ext))
    shutil.move(path, target)
    return target, ""
