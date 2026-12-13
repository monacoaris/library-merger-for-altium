"""Library Merger for Altium Designer - GUI.
Pick a starting folder (downloaded component zips or .SchLib/.PcbLib pairs) and a
destination folder (your project's libraries), scan, edit parts / choose footprints, merge.
"""
import copy, json, os, sys, threading, traceback
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import altium_merge_core as core  # noqa: E402
import altium_part_edit as pe  # noqa: E402
import altium_symbol_swap as sw  # noqa: E402
import altium_fetch as fx  # noqa: E402
import altium_delete as dl  # noqa: E402
import altium_layers as lay
import altium_step as stp
import altium_launch as la  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(HERE, "settings.json")
# default symbol library: one next to the tool folder (your own) wins, else the example shipped in symbols/
DEFAULT_TEMPLATES = next((p for p in (os.path.join(os.path.dirname(HERE), "GeneralSchLib.SchLib"),
                                      os.path.join(HERE, "symbols", "GeneralSchLib.SchLib")) if os.path.exists(p)), "")
PREF_KEYS = list(core.PREF_LABELS)
TYPE_NAMES = [t for t, _ in pe.TYPES]
ICON_ICO = os.path.join(HERE, "merger_icon.ico")
ICON_PNG = os.path.join(HERE, "merger_icon_48.png")
TIP_DELAY_MS = 3000
WATCH_MS = 2000     # how often the Downloads folder is checked


class Tip:
    """tooltip: appears when the mouse rests on a widget for TIP_DELAY_MS"""
    def __init__(self, widget, text):
        self.w, self.text, self.job, self.top = widget, text, None, None
        widget.bind("<Enter>", self._arm, add="+")
        widget.bind("<Motion>", self._arm, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _arm(self, e=None):
        if self.top is not None:
            return
        if self.job:
            self.w.after_cancel(self.job)
        self.job = self.w.after(TIP_DELAY_MS, self._show)

    def _show(self):
        self.job = None
        try:
            x, y = self.w.winfo_pointerx() + 14, self.w.winfo_pointery() + 18
        except tk.TclError:
            return
        self.top = t = tk.Toplevel(self.w)
        t.wm_overrideredirect(True)
        t.attributes("-topmost", True)
        tk.Label(t, text=self.text, justify="left", wraplength=380, bg="#fffbe6", fg="#222",
                 relief="solid", bd=1, padx=8, pady=6, font=("Segoe UI", 9)).pack()
        t.update_idletasks()
        sw_, sh_ = t.winfo_screenwidth(), t.winfo_screenheight()
        x = min(x, sw_ - t.winfo_reqwidth() - 8)
        y = y if y + t.winfo_reqheight() < sh_ - 40 else y - t.winfo_reqheight() - 30
        t.geometry("+%d+%d" % (x, y))

    def _hide(self, e=None):
        if self.job:
            self.w.after_cancel(self.job)
            self.job = None
        if self.top is not None:
            self.top.destroy()
            self.top = None


def tip(widget, text):
    Tip(widget, text)
    return widget


class BigButton(tk.Button):
    """large coloured button for the main steps; turns grey when disabled"""
    def __init__(self, master, text, command, color, hover, **kw):
        self._c, self._h = color, hover
        super().__init__(master, text=text, command=command, font=("Segoe UI", 11, "bold"), fg="white",
                         bg=color, activebackground=hover, activeforeground="white", relief="flat", bd=0,
                         padx=18, pady=7, cursor="hand2", disabledforeground="#eef1f4", **kw)
        self.bind("<Enter>", lambda e: str(self["state"]) == "normal" and self.configure(bg=self._h), add="+")
        self.bind("<Leave>", lambda e: self._paint(), add="+")
        self._paint()

    def _paint(self):
        on = str(self["state"]) != "disabled"
        super().configure(bg=self._c if on else "#aab3bd", cursor="hand2" if on else "arrow")

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        if key == "state":
            self._paint()

    def configure(self, cnf=None, **kw):
        r = super().configure(cnf, **kw)
        if "state" in kw:
            self._paint()
        return r
    config = configure


def set_app_icon(win):
    try:
        win.iconbitmap(default=ICON_ICO)
    except Exception:  # noqa
        pass


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        # the mouse wheel must never change a (closed) drop-down; the event goes on to the window,
        # which scrolls the page instead. An opened drop-down list still scrolls normally.
        for ev in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind_class("TCombobox", ev, lambda e: None)
        self.title("Library Merger for Altium Designer")
        # fit the screen (with display scaling a laptop screen can be only ~720 units tall)
        sw_, sh_ = self.winfo_screenwidth(), self.winfo_screenheight()
        W, H = min(1280, sw_ - 20), min(780, sh_ - 80)
        self.geometry("%dx%d+%d+%d" % (W, H, max(0, (sw_ - W) // 2), max(0, min(20, sh_ - H - 70))))
        self.minsize(min(950, W), min(520, H))
        self.items, self.dsch, self.dpcb = [], None, None
        self.scanned_src = None
        self.tlib = None
        s = self._load()

        self.v_src = tk.StringVar(value=s.get("source", ""))
        self.v_dst = tk.StringVar(value=s.get("dest", ""))
        self.v_sch = tk.StringVar(value=s.get("schlib", ""))
        self.v_pcb = tk.StringVar(value=s.get("pcblib", ""))
        self.v_bak = tk.StringVar(value=s.get("backup", ""))
        self.v_pref = tk.StringVar(value=core.PREF_LABELS.get(s.get("pref", "MFG"), core.PREF_LABELS["MFG"]))
        self.v_auto = tk.BooleanVar(value=s.get("auto_clean", True))
        self.v_tpl = tk.StringVar(value=s.get("templates", DEFAULT_TEMPLATES))
        self.v_swap = tk.BooleanVar(value=s.get("use_templates", True))
        self.v_dl = tk.StringVar(value=s.get("downloads", "") or fx.downloads_folder())
        self.v_watch = tk.BooleanVar(value=s.get("watch_downloads", True))
        self.v_mpn = tk.StringVar()
        self.v_board = tk.StringVar(value=s.get("board", ""))
        self.v_layers = tk.BooleanVar(value=s.get("fix_layers", True))
        self._std_cache = (None, None)
        order = [p for p in s.get("providers", fx.DEFAULT_ORDER) if p in fx.PROVIDERS]
        self.providers = order or list(fx.DEFAULT_ORDER)
        self._next_provider = 0       # index in self.providers of the next one to try for this MPN
        self._watcher, self._scan_job = None, None

        set_app_icon(self)

        # ---- header
        hdr = tk.Frame(self, bg="#183470")
        hdr.pack(fill="x")
        try:
            self._logo = tk.PhotoImage(file=ICON_PNG)
            tk.Label(hdr, image=self._logo, bg="#183470").pack(side="left", padx=(12, 8), pady=8)
        except tk.TclError:
            pass
        tk.Label(hdr, text="Library Merger", fg="white", bg="#183470",
                 font=("Segoe UI", 16, "bold")).pack(side="left", pady=8)
        tk.Label(hdr, text="for Altium Designer   ·   downloaded parts  →  your project libraries", fg="#b8cbe8", bg="#183470",
                 font=("Segoe UI", 10)).pack(side="left", padx=14, pady=(14, 8))
        tip(tk.Label(hdr, text=" ? ", fg="white", bg="#2b4c92", font=("Segoe UI", 10, "bold"), cursor="question_arrow"),
            "How to use:\n1. Choose the starting folder (downloaded zips) and the destination folder (your libraries).\n"
            "2. SCAN to list the parts.\n3. EDIT PART to set the exact part number, ratings, footprint or symbol "
            "(optional).\n4. MERGE to add the new parts. Close the libraries in Altium first, then reopen them "
            "afterwards WITHOUT saving.\n\nHold the mouse on any button for 3 seconds to see what it does.").pack(
            side="right", padx=12)

        # ---- two tabs: Main (find, steps, parts, log) and Settings (folders, libraries, options)
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=6, pady=(6, 0))
        frm = ttk.Frame(self.nb, padding=10)
        sf = ttk.Frame(self.nb, padding=14)
        self.nb.add(frm, text="  Main  ")
        self.nb.add(sf, text="  Settings  ")
        self.tab_settings = sf
        frm.columnconfigure(1, weight=1)
        sf.columnconfigure(1, weight=1)
        bold = ("Segoe UI", 9, "bold")

        # ======================= Settings tab
        def section(r, text):
            ttk.Label(sf, text=text, font=("Segoe UI", 10, "bold"), foreground="#183470").grid(
                row=r, column=0, columnspan=3, sticky="w", pady=(14 if r else 0, 4))

        def path_row(r, label, var, cmd, tiptext):
            ttk.Label(sf, text=label, font=bold).grid(row=r, column=0, sticky="w", pady=4, padx=(0, 10))
            tip(ttk.Entry(sf, textvariable=var), tiptext).grid(row=r, column=1, sticky="ew", padx=6)
            tip(ttk.Button(sf, text="Browse...", command=cmd), tiptext).grid(row=r, column=2, sticky="ew")

        def option(r, widget):
            widget.grid(row=r, column=1, columnspan=2, sticky="w", padx=6, pady=(0, 4))

        section(0, "Folders")
        path_row(1, "Starting folder (downloads):", self.v_src, lambda: self._browse(self.v_src),
                 "The folder with the downloaded component zips (or .SchLib/.PcbLib pairs) from Manufacturer Part "
                 "Search. Only the top level of the folder is read.")
        path_row(2, "Downloads folder:", self.v_dl, self._browse_dl,
                 "The folder your browser saves downloads to.")
        option(3, tip(ttk.Checkbutton(sf, text="Auto-import: move new part zips to the starting folder and scan",
                                      variable=self.v_watch, command=self._toggle_watch),
                      "While this window is open, every new zip in the Downloads folder is checked. If it has an "
                      "Altium symbol AND footprint (.SchLib + .PcbLib) it is moved into the starting folder and "
                      "scanned. If something is missing it stays in Downloads and the log tells you to try the next "
                      "provider. Other zips are never touched."))

        section(4, "Destination")
        path_row(5, "Destination folder (libraries):", self.v_dst, self._browse_dest,
                 "Your project's library folder. The SchLib and PcbLib found there are listed below; the new parts "
                 "are added to them.")
        ttk.Label(sf, text="Destination libraries:", font=bold).grid(row=6, column=0, sticky="w", pady=4)
        libs = ttk.Frame(sf)
        libs.grid(row=6, column=1, columnspan=2, sticky="ew", padx=6, pady=4)
        ttk.Label(libs, text="SchLib").pack(side="left")
        self.cb_sch = tip(ttk.Combobox(libs, textvariable=self.v_sch, state="readonly", width=40),
                          "The schematic library the new symbols are added to.")
        self.cb_sch.pack(side="left", padx=(4, 20))
        ttk.Label(libs, text="PcbLib").pack(side="left")
        self.cb_pcb = tip(ttk.Combobox(libs, textvariable=self.v_pcb, state="readonly", width=40),
                          "The footprint library the new footprints (and their 3D models) are added to.")
        self.cb_pcb.pack(side="left", padx=4)
        path_row(7, "Board (layer standard):", self.v_board, self._browse_board,
                 "Your board (.PcbDoc). Its mechanical layers are the standard: footprint outlines, designators, "
                 "3D bodies, courtyards and center marks are moved to the board's layer of that kind. Found "
                 "automatically in the project of the destination folder.")
        option(8, tip(ttk.Checkbutton(sf, text="Use the board's layers for every merged footprint",
                                      variable=self.v_layers, command=self._save),
                      "Move the mechanical layers of every merged footprint to your board's layers (assembly "
                      "drawing -> Component Outline, .Designator -> Designator, 3D body -> 3D Body, courtyard -> "
                      "Courtyard...), outline/courtyard lines 0.1 mm."))

        section(9, "Parts")
        tpl_tip = "Your library of preferred symbols (GeneralSchLib.SchLib)."
        path_row(10, "My symbol library:", self.v_tpl, self._browse_tpl, tpl_tip)
        option(11, tip(ttk.Checkbutton(sf, text="Swap downloaded symbols to mine (pins mapped by function, pads "
                                                "checked)", variable=self.v_swap, command=self._toggle_swap),
                       "Replace each downloaded symbol by your own symbol of the same type. Pins are mapped by "
                       "FUNCTION (anode, cathode, gate, +, -...), never by number, and every pad link is checked. If "
                       "none of your symbols fits, the downloaded symbol is kept."))
        ttk.Label(sf, text="Footprint to keep:", font=bold).grid(row=12, column=0, sticky="w", pady=4)
        pf = ttk.Frame(sf)
        pf.grid(row=12, column=1, columnspan=2, sticky="w", padx=6, pady=4)
        cb = tip(ttk.Combobox(pf, textvariable=self.v_pref, state="readonly", width=30,
                              values=[core.PREF_LABELS[k] for k in PREF_KEYS]),
                 "Which footprint to keep when a download contains several variants: MFG = the manufacturer's "
                 "recommended land pattern; IPC A / B / C = most / nominal / least copper (IPC-7351). "
                 "Can be changed per part in Edit part.")
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self._apply_pref())
        ttk.Label(pf, text="  when a part has several (falls back MFG > B > A > C)", foreground="gray").pack(
            side="left")
        option(13, tip(ttk.Checkbutton(sf, text="Auto-clean: part number as name, description pattern, "
                                                "parameters as in ace_shared_library",
                                       variable=self.v_auto, command=self._toggle_auto),
                       "Name each part after its manufacturer part number, write the description as "
                       "'MPN, type, package, ratings, manufacturer' and keep only Comment, MPN, Manufacturer, "
                       "Value, Package and the ratings."))

        # ======================= Main tab
        # ---- find a part online: opens the provider's search in your browser (where you are logged in)
        ttk.Label(frm, text="Find part (MPN):", font=bold).grid(row=0, column=0, sticky="w", pady=(0, 3))
        ff = ttk.Frame(frm)
        ff.grid(row=0, column=1, columnspan=2, sticky="ew", padx=6, pady=(0, 3))
        ff.columnconfigure(0, weight=1)
        e_mpn = tip(ttk.Entry(ff, textvariable=self.v_mpn),
                    "Type a manufacturer part number and press Enter: the first provider's search opens in your "
                    "browser. Download the Altium files there; with 'Auto-import' on, the zip is moved into the "
                    "starting folder and scanned automatically.")
        e_mpn.grid(row=0, column=0, sticky="ew")
        e_mpn.bind("<Return>", lambda e: self.find_part())
        self.v_mpn.trace_add("write", lambda *a: self._reset_provider())
        self.b_find = tip(ttk.Button(ff, text="Search " + self.providers[0], command=self.find_part),
                          "Open the search for this part number at the first provider in your list.")
        self.b_find.grid(row=0, column=1, padx=(6, 2))
        self.b_next = tip(ttk.Button(ff, text="Next provider ›", command=self.find_next),
                          "The first provider has no symbol or footprint for this part? Open the search at the "
                          "next provider in the list (%s)." % " › ".join(self.providers))
        self.b_next.grid(row=0, column=2, padx=2)
        pl = ttk.Frame(ff)
        pl.grid(row=0, column=3, padx=(10, 0))
        ttk.Label(pl, text="or:", foreground="gray").pack(side="left")
        for p in self.providers:
            tip(ttk.Button(pl, text=p, width=len(p) + 1, command=lambda p=p: self.find_part(p)),
                "Search this part number at %s." % p).pack(side="left", padx=1)

        # where parts come from / go to (set in the Settings tab)
        self.lbl_where = tk.Label(frm, anchor="w", justify="left", fg="#5a6570", cursor="hand2",
                                  font=("Segoe UI", 9))
        self.lbl_where.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        self.lbl_where.bind("<Button-1>", lambda e: self.nb.select(self.tab_settings))
        tip(self.lbl_where, "Click to change these in the Settings tab.")
        for v in (self.v_src, self.v_dst, self.v_sch, self.v_pcb, self.v_board, self.v_layers):
            v.trace_add("write", lambda *a: self.after_idle(self._show_where))

        # ---- main steps (big) + secondary tools (small)
        bf = ttk.Frame(frm)
        bf.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(10, 8))

        def arrow():
            tk.Label(bf, text="›", font=("Segoe UI", 18), fg="#9aa5b1").pack(side="left", padx=6)
        self.b_scan = tip(BigButton(bf, "①  Scan", self.scan, "#1f6feb", "#1758c4"),
                          "Read the starting folder and list every component found. Parts already in the "
                          "destination library are marked and skipped. Nothing is written.")
        self.b_scan.pack(side="left")
        arrow()
        self.b_edit = tip(BigButton(bf, "✎  Edit part...", self.edit_selected, "#d97a1e", "#b8630f"),
                          "Change the selected part before merging: exact manufacturer part number, ratings "
                          "(voltage, current, power, resistance, capacitance), footprint and symbol. Comment and "
                          "description update automatically. Double-clicking a row does the same.")
        self.b_edit.pack(side="left")
        arrow()
        self.b_lay = tip(BigButton(bf, "▦  Fix layers...", self.fix_layers, "#7048c8", "#5a37a8"),
                         "Bring every footprint ALREADY in the destination PcbLib to your board's standard: "
                         "mechanical layers moved to the board's layers, the library gets the board's layer names "
                         "and kinds, lines next to 3D bodies removed, outline/courtyard lines 0.1 mm, courtyards "
                         "closer than 0.2 mm to the pads flagged. You see the full list of changes first; a backup "
                         "is taken. (New parts get all this when they are merged.)")
        self.b_lay.pack(side="left")
        arrow()
        self.b_merge = tip(BigButton(bf, "②  Merge into libraries", self.merge, "#1e8a3c", "#166b2e",
                                     state="disabled"),
                           "Add all NEW parts to the destination SchLib/PcbLib. The libraries are backed up "
                           "first, the written files are verified and every pin/pad link is checked - if "
                           "anything is wrong the backup is put back automatically.")
        self.b_merge.pack(side="left")

        small = ttk.Frame(frm)        # secondary tools: one row under the steps
        small.grid(row=3, column=0, columnspan=3, sticky="w", pady=(0, 8))
        self.b_var = tip(ttk.Button(small, text="Duplicate as variant", command=self.add_variant),
                         "Make a second copy of the selected download (e.g. the same diode with another "
                         "voltage) and edit it separately.")
        self.b_var.grid(row=0, column=0, padx=2, pady=1, sticky="ew")
        self.b_rmv = tip(ttk.Button(small, text="Remove variant", command=self.remove_variant),
                         "Delete the selected variant copy. The original download stays.")
        self.b_rmv.grid(row=0, column=1, padx=2, pady=1, sticky="ew")
        self.b_tpls = tip(ttk.Button(small, text="Symbol templates...", command=self.open_templates),
                          "Show the pin function (anode, cathode, gate, +, -...) of every symbol in your symbol "
                          "library, change them, or confirm the ones guessed from a drawing.")
        self.b_tpls.grid(row=0, column=2, padx=2, pady=1, sticky="ew")
        self.b_check = tip(ttk.Button(small, text="Check library", command=self.check_library),
                           "Check every part already in the destination library: each symbol pin must land on "
                           "the right footprint pad. Read-only, nothing is changed.")
        self.b_check.grid(row=0, column=3, padx=2, pady=1, sticky="ew")
        self.b_bak = tip(ttk.Button(small, text="Open backups", command=self.open_backups),
                         "Open the folder with the automatic backups taken before every merge "
                         "(<starting folder>\\_library_backups). To undo a merge, close the libraries in "
                         "Altium and copy the two files of a backup back into the destination folder.")
        self.b_bak.grid(row=0, column=4, padx=2, pady=1, sticky="ew")
        self.b_del = tip(ttk.Button(small, text="🗑 Delete part...", command=self.delete_selected),
                         "Delete the selected part from the starting folder (the zip goes to the Recycle Bin, or "
                         "the part is taken out of it if the zip holds other parts) and/or from the destination "
                         "library (with its footprint, if no other part uses it). You choose and confirm first.")
        self.b_del.grid(row=0, column=5, padx=2, pady=1, sticky="ew")

        self.lbl = ttk.Label(frm, text="Close the destination libraries in Altium before merging.",
                             foreground="#a05000", font=("Segoe UI", 9, "bold"))
        self.lbl.grid(row=6, column=0, columnspan=3, sticky="w", pady=(6, 0))

        cols = ("status", "name", "package", "desc", "symbol", "source", "footprints", "keep")
        self.tv = ttk.Treeview(frm, columns=cols, show="headings", height=10 if sh_ > 800 else 5,
                               selectmode="browse")
        for c, w, t in (("status", 75, "Status"), ("name", 160, "Name in library"), ("package", 95, "Package"),
                        ("desc", 320, "Description"), ("symbol", 230, "Symbol"), ("source", 140, "Source"),
                        ("footprints", 45, "# FPs"), ("keep", 210, "Footprint kept / note")):
            self.tv.heading(c, text=t)
            self.tv.column(c, width=w, stretch=c in ("desc", "keep", "source", "symbol"))
        st = ttk.Style(self)
        st.configure("Treeview", rowheight=24)
        st.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))
        self.tv.tag_configure("new", foreground="#0b5d1e")
        self.tv.tag_configure("dup", foreground="gray")
        self.tv.tag_configure("err", foreground="red")
        self.tv.grid(row=4, column=0, columnspan=3, sticky="nsew")
        sb = ttk.Scrollbar(frm, orient="vertical", command=self.tv.yview)
        sb.grid(row=4, column=3, sticky="ns")
        self.tv.configure(yscrollcommand=lambda a, b: (sb.set(a, b), self._place_pkg_badges()))
        self.tv.bind("<Double-1>", lambda e: self.edit_selected(self.tv.identify_row(e.y)))
        # ttk.Treeview cannot colour a single cell, so the package is drawn as a label on top of its cell;
        # it keeps its colour on greyed-out (duplicate) rows too
        self._pkg_badges = {}
        self.tv.bind("<Configure>", lambda e: self.after_idle(self._place_pkg_badges), add="+")
        self.tv.bind("<ButtonRelease-1>", lambda e: self.after_idle(self._place_pkg_badges), add="+")
        frm.rowconfigure(4, weight=3)

        self.log = tk.Text(frm, height=9 if sh_ > 800 else 6, wrap="word", font=("Consolas", 9))
        self.log.grid(row=5, column=0, columnspan=3, sticky="nsew", pady=(8, 0))
        self.log.tag_configure("ok", foreground="#ffffff", background="#1e8a3c", font=("Consolas", 10, "bold"),
                               spacing1=4, spacing3=4)
        self.log.tag_configure("err", foreground="#ffffff", background="#c0392b", font=("Consolas", 10, "bold"),
                               spacing1=4, spacing3=4)
        self.log.tag_configure("bad", foreground="#c0392b")
        self.log.tag_configure("warn", foreground="#b05000")
        self.log.tag_configure("good", foreground="#1e8a3c")
        frm.rowconfigure(5, weight=2)

        if self.v_dst.get():
            self._fill_dest_libs()
        self._show_where()
        if not (os.path.isdir(self.v_src.get()) and os.path.isdir(self.v_dst.get())):
            self.nb.select(self.tab_settings)        # first start: folders to choose
        self._start_watch()
        self.after(WATCH_MS, self._watch_tick)

    def _show_where(self):
        def short(path):
            parts = os.path.normpath(path).split(os.sep) if path else []
            return ("…\\" if len(parts) > 2 else "") + "\\".join(parts[-2:]) if parts else ""
        src = short(self.v_src.get().strip()) or "(not set)"
        dst = short(self.v_dst.get().strip())
        libs = " + ".join(x for x in (self.v_sch.get(), self.v_pcb.get()) if x) or "(no libraries)"
        board = os.path.basename(self.v_board.get().strip()) if self.v_layers.get() and self.v_board.get().strip() \
            else "off"
        self.lbl_where["text"] = "From %s  →  %s in %s  ·  layers: %s" % (
            src, libs, dst or "(not set)", board)

    # ---------------- find a part / auto-import from Downloads ----------------
    def _reset_provider(self):
        self._next_provider = 0
        self.b_next["text"] = "Next provider ›"

    def find_part(self, provider=None):
        mpn = self.v_mpn.get().strip()
        if not mpn:
            messagebox.showinfo("Library Merger", "Type a manufacturer part number first.")
            return
        provider = provider or self.providers[0]
        fx.open_search(provider, mpn)
        self._next_provider = self.providers.index(provider) + 1
        self.say("Opened %s for %s - download the Altium files there." % (provider, mpn))
        self._show_next()

    def find_next(self):
        if self._next_provider >= len(self.providers):
            self.say("⚠ %s: no more providers in the list (%s)." % (self.v_mpn.get().strip(),
                                                                   " › ".join(self.providers)))
            return
        self.find_part(self.providers[self._next_provider])

    def _show_next(self):
        n = self._next_provider
        self.b_next["text"] = ("Next: %s ›" % self.providers[n]) if n < len(self.providers) else "No more providers"

    def _browse_dl(self):
        self._browse(self.v_dl)
        self._save()
        self._start_watch()

    def _toggle_watch(self):
        self._save()
        self._start_watch()

    def _start_watch(self):
        d = self.v_dl.get().strip()
        if self.v_watch.get() and os.path.isdir(d):
            if self._watcher is None or os.path.normcase(self._watcher.folder) != os.path.normcase(d):
                self._watcher = fx.Watcher(d)
                self.say("Watching %s for downloaded part zips." % d)
        else:
            if self.v_watch.get() and d:
                self.say("! Downloads folder not found: " + d)
            self._watcher = None

    def _watch_tick(self):
        try:    # started again from Altium while open: come to the front, take over its project
            req = la.take_request()
            if req is not None:
                self.deiconify()
                self.lift()
                self.attributes("-topmost", True)
                self.after(300, lambda: self.attributes("-topmost", False))
                self.focus_force()
                if req:
                    self.open_project(req)
        except Exception:  # noqa
            pass
        try:
            if self._watcher is not None:
                if os.path.normcase(self._watcher.folder) != os.path.normcase(self.v_dl.get().strip()):
                    self._start_watch()      # folder typed by hand
                if self._watcher is not None:
                    for path in self._watcher.poll():
                        self._import(path)
        except Exception:  # noqa  (never let the watcher die)
            self.say("! auto-import: " + traceback.format_exc().strip().splitlines()[-1])
        self.after(WATCH_MS, self._watch_tick)

    def _import(self, path):
        name = os.path.basename(path)
        zc = fx.ZipCheck(path)
        mpn = fx.norm_mpn(self.v_mpn.get())
        if zc.error or not zc.is_cad:
            if mpn and mpn in fx.norm_mpn(name):
                self.say("⚠ %s: not a CAD library zip - left in Downloads." % name)
            return                      # any other zip is none of our business
        if not zc.complete:
            nxt = self._next_provider
            hint = (" Try the next provider: %s (button 'Next')." % self.providers[nxt]) if (
                mpn and nxt < len(self.providers)) else ""
            self.say("⚠ %s: %s - left in Downloads.%s" % (name, zc.missing(), hint))
            return
        src = self.v_src.get().strip()
        if not os.path.isdir(src):
            self.say("⚠ %s has a symbol and footprint, but the starting folder is not set - left in Downloads."
                     % name)
            return
        target, note = fx.move_into(path, src)
        if target is None:
            self.say("%s: %s - left in Downloads." % (name, note))
            return
        self.say("✓ Imported %s from Downloads (%d part(s))." % (os.path.basename(target), len(zc.pairs)))
        if self._scan_job:
            self.after_cancel(self._scan_job)
        self._scan_job = self.after(1500, self._auto_scan)   # several zips at once -> one scan

    def _auto_scan(self):
        self._scan_job = None
        if str(self.b_scan["state"]) == "disabled":           # a scan or merge is running
            self._scan_job = self.after(2000, self._auto_scan)
            return
        if any(isinstance(w, tk.Toplevel) for w in self.winfo_children()):
            self.say(">>> New parts imported - click ① Scan when you have closed the open window.")
            return
        try:
            self._paths()
        except Exception as e:  # noqa
            self.say(">>> New parts imported, not scanned: %s" % e)
            return
        self.scan(clear_log=False)

    def backup_dir(self):
        """backups always go to <starting folder>\\_library_backups (an older custom setting is still honoured)"""
        return self.v_bak.get().strip() or os.path.join(self.v_src.get().strip(), "_library_backups")

    def open_backups(self):
        d = self.backup_dir()
        if not self.v_src.get().strip() and not self.v_bak.get().strip():
            messagebox.showinfo("Library Merger", "Choose the starting folder first.")
            return
        if not os.path.isdir(d):
            messagebox.showinfo("Library Merger", "No backups yet - one is taken automatically before "
                                "every merge, in:\n\n" + d)
            return
        os.startfile(d)

    # ---------------- settings ----------------
    def _load(self):
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                return json.load(f)
        except Exception:  # noqa
            return {}

    def _save(self):
        d = {"source": self.v_src.get(), "dest": self.v_dst.get(), "schlib": self.v_sch.get(),
             "pcblib": self.v_pcb.get(), "backup": self.v_bak.get(), "pref": self._pref_key(),
             "auto_clean": self.v_auto.get(), "templates": self.v_tpl.get(), "use_templates": self.v_swap.get(),
             "board": self.v_board.get(), "fix_layers": self.v_layers.get(),
             "downloads": self.v_dl.get(), "watch_downloads": self.v_watch.get(), "providers": self.providers}
        try:
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump(d, f, indent=1)
        except Exception:  # noqa
            pass

    def _pref_key(self):
        for k, v in core.PREF_LABELS.items():
            if v == self.v_pref.get():
                return k
        return "MFG"

    # ---------------- helpers ----------------
    def _browse(self, var):
        d = filedialog.askdirectory(initialdir=var.get() or None)
        if d:
            var.set(os.path.normpath(d))

    def _browse_tpl(self):
        f = filedialog.askopenfilename(filetypes=[("Altium schematic library", "*.SchLib")],
                                       initialdir=os.path.dirname(self.v_tpl.get()) or None)
        if f:
            self.v_tpl.set(os.path.normpath(f))
            self._load_tlib(log=True)
            self._changed()

    def _load_tlib(self, log=False):
        self.tlib = None
        p = self.v_tpl.get().strip()
        if self.v_swap.get() and p:
            if not os.path.exists(p):
                self.say("! symbol library not found: " + p)
                return
            try:
                self.tlib = sw.TemplateLib(p)
                if log:
                    ready = [n for n, t in self.tlib.templates.items() if t.ready()[0]]
                    self.say("Symbol library: %d symbols, %d ready (%s)" % (
                        len(self.tlib.templates), len(ready), ", ".join(ready) or "-"))
                    todo = [n for n, t in self.tlib.templates.items() if not t.ready()[0]]
                    if todo:
                        self.say("  needs your confirmation in 'Symbol templates...': " + ", ".join(todo))
            except Exception as e:  # noqa
                self.say("! could not read symbol library: %s" % e)

    def _toggle_swap(self):
        self._load_tlib(log=True)
        self._save()
        self._changed()

    def open_templates(self):
        if self.tlib is None:
            self._load_tlib(log=True)
        if self.tlib is None:
            messagebox.showinfo("Library Merger", "Choose your symbol library and tick 'swap ...' first.")
            return
        TemplatesDialog(self)

    def check_library(self):
        try:
            _, sp, pp = self._paths()
        except Exception as e:  # noqa
            messagebox.showerror("Library Merger", str(e))
            return
        self.say("")
        try:
            bad = sw.check_library(sp, pp, log=self.say)
            if bad:
                self.say("✖ LIBRARY CHECK FINISHED (%s) - %d problem(s), see above" % (self._now(), bad), "err")
            else:
                self.say("✔ LIBRARY CHECK FINISHED (%s) - every pin matches its pad" % self._now(), "ok")
        except Exception:  # noqa
            self.say("ERROR:\n" + traceback.format_exc())
            self.say("✖ LIBRARY CHECK FAILED (%s)" % self._now(), "err")

    def open_project(self, prj):
        """use the libraries and the board of an Altium project (.PrjPcb) - from the Altium toolbar button"""
        try:
            folder, sch, pcb, board = la.project_libs(prj)
        except Exception as e:  # noqa
            self.say("! Altium project %s: %s" % (prj, e))
            return
        self.v_dst.set(folder)
        self._fill_dest_libs()
        if sch in self.cb_sch["values"]:
            self.v_sch.set(sch)
        if pcb in self.cb_pcb["values"]:
            self.v_pcb.set(pcb)
        if board:
            self.v_board.set(board)
        self._save()
        self.nb.select(0)
        self.say("Altium project: %s  ->  %s + %s%s" % (os.path.basename(prj), sch or "-", pcb or "-",
                                                         ", board " + os.path.basename(board) if board else ""))

    def _browse_dest(self):
        self._browse(self.v_dst)
        self._fill_dest_libs()

    def _browse_board(self):
        f = filedialog.askopenfilename(filetypes=[("Altium PCB", "*.PcbDoc")],
                                       initialdir=os.path.dirname(self.v_board.get()) or self.v_dst.get() or None)
        if f:
            self.v_board.set(os.path.normpath(f))
            self._save()

    def _std(self, log=True):
        """the board's layer standard, or None (layers then handled the old way)"""
        if not self.v_layers.get():
            return None
        b = self.v_board.get().strip()
        if not b and os.path.isdir(self.v_dst.get()):
            b = lay.find_board(self.v_dst.get())
            if b:
                self.v_board.set(b)
                self._save()
        if not b or not os.path.isfile(b):
            if log:
                self.say("! no board (.PcbDoc) set - mechanical layers are not changed")
            return None
        key = (b, os.path.getmtime(b))
        if self._std_cache[0] != key:
            try:
                self._std_cache = (key, lay.Standard(b))
            except Exception as e:  # noqa
                self.say("! could not read the board's layers: %s" % e)
                return None
        return self._std_cache[1]

    def fix_layers(self):
        try:
            src, sp, pp = self._paths()
        except Exception as e:  # noqa
            messagebox.showerror("Library Merger", str(e))
            return
        if not self.v_layers.get():
            self.v_layers.set(True)
        std = self._std()
        if std is None:
            messagebox.showerror("Library Merger", "Choose your board (.PcbDoc) first - its layers are the standard.")
            return
        self.say("")
        self.say("Layer standard: %s" % std.path)
        try:
            pcb = core.PcbLib(core.read_tree(pp))
            # a footprint's layers are read from the download it came from, when it is still in the starting folder
            origin = {}
            sources = core.find_sources(src, (sp, pp), log=lambda m: None)
            for s in sources:
                if s.pcb is not None:
                    for n in s.pcb.names():
                        origin.setdefault(n.upper(), (lay.kv_of(s.pcb.hdr), s.label))
            own = (lay.kv_of(pcb.hdr), None)
            lines = []
            n = lay.fix_library(pcb, std, lambda name: origin.get(name.upper(), own), log=lines.append)
            n3d = stp.add_missing(pcb, sources, std, log=lines.append)
        except Exception:  # noqa
            self.say("ERROR:\n" + traceback.format_exc())
            return
        for l in lines:
            self.say(l)
        if n3d:
            self.say("%d footprint(s) get the 3D model that came as a separate STEP file with their download."
                     % n3d)
        if not n and not n3d:
            self.say("✔ LAYERS ALREADY MATCH YOUR BOARD (%s) - only the layer names/kinds of the library would be "
                     "set" % self._now(), "ok")
        if not messagebox.askokcancel(
                "Library Merger", "%d footprint(s) in %s get new mechanical layers and %d get a 3D model (details "
                "in the log), and the library gets your board's layer names and kinds.\n\nA backup is taken first. "
                "Close the library in Altium now.\n\nApply?" % (n, os.path.basename(pp), n3d)):
            self.say("Nothing changed.")
            return
        try:
            for p in (sp, pp):
                with open(p, "r+b"):
                    pass
        except OSError:
            messagebox.showerror("Library Merger", "Cannot write the libraries - are they open in Altium?")
            return
        try:
            dsch = core.SchLib(core.read_tree(sp))
            dsch.added = []
            core.write_with_backup(dsch, pcb, sp, pp, self.backup_dir(), log=self.say)
            self.say("✔ LAYERS FIXED (%s) - %d footprint(s) changed, %d 3D model(s) added. In Altium: reopen "
                     "the library without saving the old one." % (self._now(), n, n3d), "ok")
        except Exception:  # noqa
            self.say("ERROR - see above:\n" + traceback.format_exc())
            self.say("✖ FIX LAYERS FAILED (%s)" % self._now(), "err")

    def _fill_dest_libs(self):
        d = self.v_dst.get()
        if not os.path.isdir(d):
            return
        schs, pcbs = core.find_dest_libs(d)
        self.cb_sch["values"], self.cb_pcb["values"] = schs, pcbs
        if self.v_sch.get() not in schs:
            self.v_sch.set(schs[0] if schs else "")
        if self.v_pcb.get() not in pcbs:
            self.v_pcb.set(pcbs[0] if pcbs else "")

    def say(self, msg, tag=None):
        """log a line; tag 'ok' = green banner, 'err' = red banner; ✓/✖/⚠ lines are coloured automatically"""
        if tag is None:
            st = msg.lstrip()
            tag = ("good" if st.startswith("✓") else "bad" if st.startswith(("✖", "ERROR"))
                   else "warn" if st.startswith(("⚠", "!", ">>>")) else None)

        def f():
            self.log.insert("end", (" %s \n" % msg) if tag in ("ok", "err") else msg + "\n", tag or ())
            self.log.see("end")
        self.after(0, f)

    @staticmethod
    def _now():
        import datetime
        return datetime.datetime.now().strftime("%H:%M:%S")

    def _busy(self, on):
        st = "disabled" if on else "normal"
        for b in (self.b_scan, self.b_edit, self.b_var, self.b_rmv, self.b_tpls, self.b_check, self.b_del, self.b_lay):
            b["state"] = st
        self.b_merge["state"] = "disabled" if on or not any(i.status == "new" for i in self.items) else "normal"
        self.config(cursor="watch" if on else "")

    def _paths(self):
        src, dst = self.v_src.get().strip(), self.v_dst.get().strip()
        if not os.path.isdir(src):
            raise ValueError("Starting folder does not exist.")
        if not os.path.isdir(dst):
            raise ValueError("Destination folder does not exist.")
        self._fill_dest_libs()
        if not self.v_sch.get() or not self.v_pcb.get():
            raise ValueError("Destination folder must contain a .SchLib and a .PcbLib.")
        return src, os.path.join(dst, self.v_sch.get()), os.path.join(dst, self.v_pcb.get())

    def _state(self):
        return {it.key: {"edit": it.edit.to_dict() if it.edit else None, "keep": it.keep, "symbol": it.symbol}
                for it in self.items}

    def _changed(self):
        if self.dsch is not None:
            core.recheck(self.items, self.dsch)
            for it in self.items:
                core.compute_swap(it, self.tlib, self.dpcb)
        if self.scanned_src:
            try:
                core.save_edits(self.scanned_src, self.items)
            except Exception as e:  # noqa
                self.say("could not save edits: %s" % e)
        self._refresh()

    def _refresh(self):
        sel = self.tv.selection()
        self.tv.delete(*self.tv.get_children())
        # new parts on top (display only: self.items keeps its order, which duplicate detection relies on)
        for n, it in sorted(enumerate(self.items), key=lambda x: x[1].status != "new"):
            tag = {"duplicate": "dup", "error": "err", "new": "new"}.get(it.status, "")
            note = it.reason if it.status != "new" else (it.keep or "-")
            if it.status == "new" and it.reason:
                note += "   (" + it.reason + ")"
            name = it.new_libref + ("   [variant %d]" % it.variant if it.variant else "")
            if it.edit and it.edit.touched:
                name = "✎ " + name
            sym = it.swap.summary() if it.swap else ("downloaded symbol" if self.tlib is None else "-")
            pkg = (it.edit.package if it.edit else (it.analysis.package if it.analysis else "")) or ""
            self.tv.insert("", "end", iid=str(n), tags=(tag,), values=(
                it.status, name, pkg, it.new_desc, sym, it.src.label, len(it.footprints), note))
        if sel and self.tv.exists(sel[0]):
            self.tv.selection_set(sel[0])
        self.after_idle(self._place_pkg_badges)
        new = sum(i.status == "new" for i in self.items)
        self.lbl["text"] = "%d new, %d already in library, %d errors   -  double-click a row to edit" % (
            new, sum(i.status == "duplicate" for i in self.items), sum(i.status == "error" for i in self.items))
        self.b_merge["state"] = "normal" if new else "disabled"

    def _place_pkg_badges(self):
        """draw each visible row's package as a highlighted label over its 'Package' cell"""
        seen = set()
        for iid in self.tv.get_children():
            pkg = self.tv.set(iid, "package")
            box = self.tv.bbox(iid, "package") if pkg else ""
            if not box or box[1] + box[3] > self.tv.winfo_height():  # row scrolled away / cut off at the bottom
                continue
            x, y, w, h = box
            lb = self._pkg_badges.get(iid)
            if lb is None:
                lb = tk.Label(self.tv, bg="#fff1a8", fg="#5a3d00", font=("Segoe UI", 9, "bold"),
                              anchor="w", padx=4, bd=0)
                lb.bind("<Button-1>", lambda e, i=iid: self.tv.selection_set(i))
                lb.bind("<Double-1>", lambda e, i=iid: self.edit_selected(i))
                self._pkg_badges[iid] = lb
            lb["text"] = pkg
            lb.place(x=x + 1, y=y + 2, width=w - 2, height=h - 4)
            seen.add(iid)
        for iid in list(self._pkg_badges):
            if iid not in seen:
                self._pkg_badges[iid].place_forget()
                if not self.tv.exists(iid):
                    self._pkg_badges.pop(iid).destroy()

    def _apply_pref(self):
        p = self._pref_key()
        for it in self.items:
            it.keep = core.choose_footprint(it.footprints, it.info["current"], p)
        self._changed()

    def _toggle_auto(self):
        for it in self.items:
            if it.analysis and not (it.edit and it.edit.touched) and not it.variant:
                it.edit = pe.PartEdit(it.analysis) if self.v_auto.get() else None
        self._save()
        self._changed()

    def _selected(self, iid=None):
        iid = iid or (self.tv.selection() or [None])[0]
        return (int(iid), self.items[int(iid)]) if iid not in (None, "") else (None, None)

    # ---------------- variants ----------------
    def add_variant(self):
        n, it = self._selected()
        if it is None or it.analysis is None:
            messagebox.showinfo("Library Merger", "Select a part first.")
            return
        group = [x for x in self.items if x.src is it.src and x.libref == it.libref]
        v = it.variant_copy(max(x.variant for x in group) + 1)
        if v.edit is None:
            v.edit = pe.PartEdit(v.analysis)
        v.edit.touched = True
        pos = self.items.index(group[-1]) + 1
        self.items.insert(pos, v)
        self._changed()
        self.tv.selection_set(str(pos))
        self.edit_selected(str(pos))

    def remove_variant(self):
        n, it = self._selected()
        if it is None or not it.variant:
            messagebox.showinfo("Library Merger", "Select a variant row (the original download can't be removed).")
            return
        self.items.remove(it)
        group = [x for x in self.items if x.src is it.src and x.libref == it.libref]
        for i, x in enumerate(group):
            x.variant = i
        self._changed()

    # ---------------- delete ----------------
    def delete_selected(self):
        n, it = self._selected()
        if it is None:
            messagebox.showinfo("Library Merger", "Select a part first.")
            return
        if it.variant:
            messagebox.showinfo("Library Merger", "This row is a variant copy, not a file - use 'Remove variant'.")
            return
        if self.scanned_src != self.v_src.get().strip():
            messagebox.showerror("Library Merger", "The starting folder changed - scan again first.")
            return
        DeleteDialog(self, it)

    # ---------------- edit dialog ----------------
    def edit_selected(self, iid=None):
        n, it = self._selected(iid)
        if it is None:
            messagebox.showinfo("Library Merger", "Select a part first.")
            return
        if it.analysis is None:
            messagebox.showerror("Library Merger", "This part could not be analysed.")
            return
        EditDialog(self, it)


class DeleteDialog(tk.Toplevel):
    """choose where to delete the selected part from, see exactly what goes, confirm"""
    def __init__(self, app, it):
        super().__init__(app)
        self.app, self.it = app, it
        self.title("Delete part - " + it.new_libref)
        self.transient(app)
        self.grab_set()
        self.resizable(False, False)
        f = ttk.Frame(self, padding=14)
        f.pack(fill="both", expand=True)
        src = it.src
        others = [x for x in app.items if x.src is src and x.libref != it.libref and not x.variant]
        variants = [x for x in app.items if x.src is src and x.libref == it.libref and x.variant]
        if src.kind == "zip":
            only = len(src.sch.librefs()) == 1
            whole = only and not [x for x in app.items if x.src is not src and x.src.path == src.path]
            what = ("move %s to the Recycle Bin" % os.path.basename(src.path) if whole else
                    "take it out of %s (the other %d part(s) in it stay; the old zip goes to the Recycle Bin)"
                    % (os.path.basename(src.path), len(others)) if not only else
                    "take its library out of %s (other libraries in the zip stay)" % os.path.basename(src.path))
        else:
            what = ("move %s%s to the Recycle Bin" % (src.sch_member, (" + " + src.pcb_member) if src.pcb_member
                                                     else "") if len(src.sch.librefs()) == 1 else
                    "take it out of %s (the other parts stay; the old file goes to the Recycle Bin)" % src.sch_member)
        if variants:
            what += "; its %d variant(s) go too" % len(variants)
        self.v_src = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="From the starting folder", variable=self.v_src).grid(row=0, column=0, sticky="w")
        ttk.Label(f, text=what, foreground="gray", wraplength=560).grid(row=1, column=0, sticky="w", padx=22)

        self.v_dst = tk.BooleanVar(value=it.dest_ref is not None)
        cb = ttk.Checkbutton(f, text="From the destination library", variable=self.v_dst)
        cb.grid(row=2, column=0, sticky="w", pady=(12, 0))
        if it.dest_ref is None:
            cb.state(["disabled"])
            dtext = "not in the destination library"
        else:
            try:   # dry run on copies: shows exactly what would be removed
                s2 = core.SchLib(copy.deepcopy(app.dsch.tree))
                p2 = core.PcbLib(copy.deepcopy(app.dpcb.tree))
                dtext = "remove " + "; ".join(dl.delete_part(s2, p2, it.dest_ref)) + \
                    "\nfrom %s / %s. A backup is taken first." % (app.v_sch.get(), app.v_pcb.get())
            except Exception as e:  # noqa
                dtext = "cannot be removed: %s" % e
                self.v_dst.set(False)
                cb.state(["disabled"])
        ttk.Label(f, text=dtext, foreground="gray", wraplength=560, justify="left").grid(
            row=3, column=0, sticky="w", padx=22)
        ttk.Label(f, text="Close the libraries in Altium first, and reopen them afterwards without saving.",
                  foreground="#a05000").grid(row=4, column=0, sticky="w", pady=(12, 0))
        bf = ttk.Frame(f)
        bf.grid(row=5, column=0, sticky="e", pady=(14, 0))
        ttk.Button(bf, text="Cancel", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(bf, text="Delete", command=self.ok).pack(side="right", padx=4)
        self.bind("<Escape>", lambda e: self.destroy())

    def ok(self):
        do_src, do_dst = self.v_src.get(), self.v_dst.get()
        if not (do_src or do_dst):
            self.destroy()
            return
        app, it = self.app, self.it
        try:
            _, sp, pp = app._paths()
        except Exception as e:  # noqa
            messagebox.showerror("Library Merger", str(e), parent=self)
            return
        if do_dst:
            for p in (sp, pp):
                try:
                    with open(p, "r+b"):
                        pass
                except OSError:
                    messagebox.showerror("Library Merger", "Cannot write %s - is it open in Altium?" % p, parent=self)
                    return
        self.destroy()
        app._busy(True)
        bak = app.backup_dir()

        def work():
            ok = True
            try:
                app.say("")
                if do_dst:
                    dsch = core.SchLib(core.read_tree(sp))      # fresh from disk, not the scanned copy
                    dpcb = core.PcbLib(core.read_tree(pp))
                    done = dl.delete_part(dsch, dpcb, it.dest_ref)
                    core.write_with_backup(dsch, dpcb, sp, pp, bak, log=app.say)
                    app.say("✓ Destination library: removed " + "; ".join(done))
                if do_src:
                    app.say("✓ Starting folder: " + dl.delete_from_source(it.src, it.libref))
            except Exception:  # noqa
                ok = False
                app.say("ERROR:\n" + traceback.format_exc())
            app.say(("✔ DELETED %s (%s)" if ok else "✖ DELETE FAILED for %s (%s) - see the messages above")
                    % (it.new_libref, app._now()), "ok" if ok else "err")
            app.after(0, lambda: (app._busy(False), app.scan(clear_log=False)))
        threading.Thread(target=work, daemon=True).start()


class EditDialog(tk.Toplevel):
    def __init__(self, app, it):
        super().__init__(app)
        self.app, self.it, self.an = app, it, it.analysis
        e = it.edit or pe.PartEdit(self.an)
        self.title("Edit part - " + it.libref + (" [variant %d]" % it.variant if it.variant else ""))
        self.transient(app)
        self.grab_set()
        self.resizable(True, True)
        # buttons stay fixed at the bottom; everything else scrolls when the screen is too small
        bf = ttk.Frame(self, padding=(12, 6, 12, 10))
        bf.pack(side="bottom", fill="x")
        ttk.Separator(self, orient="horizontal").pack(side="bottom", fill="x")
        body = ttk.Frame(self)
        body.pack(side="top", fill="both", expand=True)
        self._cv = cv = tk.Canvas(body, highlightthickness=0, bd=0)
        self._vsb = ttk.Scrollbar(body, orient="vertical", command=cv.yview)
        cv.configure(yscrollcommand=self._vsb.set)
        cv.pack(side="left", fill="both", expand=True)
        f = ttk.Frame(cv, padding=12)
        win = cv.create_window(0, 0, window=f, anchor="nw")
        f.bind("<Configure>", lambda e: (cv.configure(scrollregion=cv.bbox("all")), self._scroll_needed()))
        cv.bind("<Configure>", lambda e: (cv.itemconfigure(win, width=max(e.width, f.winfo_reqwidth())),
                                          self._scroll_needed()))
        self.bind("<MouseWheel>", self._wheel)
        self._body = f
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text="Downloaded as: %s   (%s)" % (self.an.mpn, it.src.label), foreground="gray").grid(
            row=0, column=0, columnspan=4, sticky="w")
        ttk.Label(f, text=self.an.desc, foreground="gray", wraplength=760).grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(0, 8))

        self.v_mpn = tk.StringVar(value=e.mpn)
        self.v_mfr = tk.StringVar(value=e.manufacturer)
        self.v_lib = tk.StringVar(value=e.libref)
        self.v_same = tk.BooleanVar(value=e.libref == e.mpn)
        self.v_type = tk.StringVar(value=e.type)
        self.v_pkg = tk.StringVar(value=e.package)

        r = 2
        for label, var, extra in (("Manufacturer part number:", self.v_mpn, None),
                                  ("Manufacturer:", self.v_mfr, "mfr"),
                                  ("Name in library:", self.v_lib, "same"),
                                  ("Type:", self.v_type, "type"),
                                  ("Package:", self.v_pkg, None)):
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", pady=2)
            if extra == "type":
                w = ttk.Combobox(f, textvariable=var, values=TYPE_NAMES)
            elif extra == "mfr":
                w = ttk.Combobox(f, textvariable=var, values=pe.MFR_CHOICES)
            else:
                w = ttk.Entry(f, textvariable=var)
            w.grid(row=r, column=1, columnspan=2, sticky="ew", padx=6)
            if extra == "same":
                self.e_lib = w
                ttk.Checkbutton(f, text="same as part number", variable=self.v_same,
                                command=self.refresh_view).grid(row=r, column=3, sticky="w")
            r += 1

        # ratings
        rf = ttk.LabelFrame(f, text="Ratings (leave 'New' as is to keep the downloaded value)", padding=8)
        rf.grid(row=r, column=0, columnspan=4, sticky="ew", pady=(10, 4))
        r += 1
        for c, t in enumerate(("Rating", "Parameter(s) in the part", "Downloaded", "New", "")):
            ttk.Label(rf, text=t, font=("Segoe UI", 9, "bold")).grid(row=0, column=c, sticky="w", padx=4)
        self.row_vars, self.row_prev = [], []
        for i, row in enumerate(self.an.rows):
            v = tk.StringVar(value=e.values.get(i, row.orig))
            ttk.Label(rf, text=pe.KIND_LABEL[row.kind]).grid(row=i + 1, column=0, sticky="w", padx=4)
            names = ", ".join(row.names)
            ttk.Label(rf, text=names if len(names) < 55 else names[:52] + "...").grid(
                row=i + 1, column=1, sticky="w", padx=4)
            ttk.Label(rf, text=row.orig).grid(row=i + 1, column=2, sticky="w", padx=4)
            ttk.Entry(rf, textvariable=v, width=14).grid(row=i + 1, column=3, sticky="w", padx=4)
            p = ttk.Label(rf, text="", foreground="#0060c0")
            p.grid(row=i + 1, column=4, sticky="w", padx=4)
            v.trace_add("write", lambda *a: self.refresh_view())
            self.row_vars.append(v)
            self.row_prev.append(p)
        if not self.an.rows:
            ttk.Label(rf, text="(no ratings found in the downloaded part - add them below)",
                      foreground="gray").grid(row=1, column=0, columnspan=4, sticky="w")

        self.af = ttk.Frame(rf)
        self.af.grid(row=len(self.an.rows) + 2, column=0, columnspan=5, sticky="w", pady=(6, 0))
        self.added = []
        for name, kind, val in e.added:
            self._add_row(name, val)
        tip(ttk.Button(rf, text="+ Add rating", command=lambda: self._add_row("Voltage Rating", "")),
            "Add a rating parameter the download does not have (e.g. a voltage rating).").grid(
            row=len(self.an.rows) + 3, column=0, sticky="w", padx=4, pady=(6, 0))

        # footprint
        ttk.Label(f, text="Footprint:").grid(row=r, column=0, sticky="w", pady=(8, 2))
        self.v_fp = tk.StringVar(value=it.keep or "")
        fps = it.footprints + ([core.KEEP_ALL] if len(it.footprints) > 1 else [])
        ttk.Combobox(f, textvariable=self.v_fp, values=fps, state="readonly").grid(
            row=r, column=1, columnspan=2, sticky="ew", padx=6, pady=(8, 2))
        r += 1

        # symbol
        ttk.Label(f, text="Symbol:").grid(row=r, column=0, sticky="w", pady=(8, 2))
        tl = app.tlib
        auto_name = None
        if tl:
            _sp = core.compute_swap(_AutoProbe(it), tl, app.dpcb)      # the family member that really fits
            auto_name = _sp.template if _sp and _sp.ok else core.template_for(_AutoProbe(it), tl)
        self.sym_auto = "(automatic: %s)" % (auto_name or "none fits - keep downloaded")
        self.sym_keep = "(keep downloaded symbol)"
        opts = [self.sym_auto, self.sym_keep] + (sorted(tl.templates) if tl else [])
        cur = self.sym_auto if it.symbol is None else (self.sym_keep if it.symbol == "" else it.symbol)
        self.v_sym = tk.StringVar(value=cur)
        cbs = ttk.Combobox(f, textvariable=self.v_sym, values=opts, state="readonly")
        cbs.grid(row=r, column=1, columnspan=2, sticky="ew", padx=6, pady=(8, 2))
        if tl is None:
            cbs["state"] = "disabled"
            ttk.Label(f, text="(set 'My symbol library' to enable)", foreground="gray").grid(row=r, column=3, sticky="w")
        r += 1
        # pin numbers on a kept (downloaded) symbol: hidden for ICs unless you choose otherwise
        self.v_hide = tk.BooleanVar(value=pe.hides_pin_numbers(e))
        self._hide_user = e.hide_pin_numbers is not None

        def _hide_clicked():
            self._hide_user = True
            self.refresh_view()
        tip(ttk.Checkbutton(f, text="Hide pin numbers (only names shown; applies when the downloaded symbol is kept)",
                            variable=self.v_hide, command=_hide_clicked),
            "On by default for ICs. Your own template symbols are never changed.").grid(
            row=r, column=1, columnspan=3, sticky="w", padx=6)
        r += 1
        self.map_txt = tk.Text(f, height=6, width=88, font=("Consolas", 9), relief="flat", background="#f4f4f4")
        self.map_txt.grid(row=r, column=0, columnspan=4, sticky="ew", padx=2, pady=(2, 4))
        r += 1
        self.v_sym.trace_add("write", lambda *a: self.refresh_view())
        self.v_fp.trace_add("write", lambda *a: self.refresh_view())

        # comment / description
        self.v_cauto = tk.BooleanVar(value=e.comment in (None, ""))
        self.v_dauto = tk.BooleanVar(value=e.description in (None, ""))
        self.v_com = tk.StringVar(value=e.comment or "")
        self.v_des = tk.StringVar(value=e.description or "")
        ttk.Label(f, text="Comment:").grid(row=r, column=0, sticky="w", pady=2)
        self.e_com = ttk.Entry(f, textvariable=self.v_com)
        self.e_com.grid(row=r, column=1, columnspan=2, sticky="ew", padx=6)
        ttk.Checkbutton(f, text="automatic", variable=self.v_cauto, command=self.refresh_view).grid(row=r, column=3, sticky="w")
        r += 1
        ttk.Label(f, text="Description:").grid(row=r, column=0, sticky="w", pady=2)
        self.e_des = ttk.Entry(f, textvariable=self.v_des, width=70)
        self.e_des.grid(row=r, column=1, columnspan=2, sticky="ew", padx=6)
        ttk.Checkbutton(f, text="automatic", variable=self.v_dauto, command=self.refresh_view).grid(row=r, column=3, sticky="w")
        r += 1
        ttk.Label(f, text="pattern: part number, type, package, ratings, manufacturer", foreground="gray").grid(
            row=r, column=1, sticky="w", padx=6)
        r += 1

        self.warn = ttk.Label(f, text="", foreground="#b05000", wraplength=760)
        self.warn.grid(row=r, column=0, columnspan=4, sticky="w", pady=(8, 0))
        r += 1

        tip(BigButton(bf, "✔  OK", self.ok, "#1e8a3c", "#166b2e"),
            "Keep these changes. They are saved next to the downloads (_merger_edits.json) and applied when "
            "you merge.").pack(side="right", padx=4)
        tip(ttk.Button(bf, text="Cancel", command=self.destroy),
            "Close without keeping the changes made in this window.").pack(side="right", padx=4)
        tip(ttk.Button(bf, text="Reset to downloaded", command=self.reset),
            "Undo all your changes to this part and go back to what was downloaded.").pack(side="right", padx=4)

        for v in (self.v_mpn, self.v_mfr, self.v_lib, self.v_type, self.v_pkg, self.v_com, self.v_des):
            v.trace_add("write", lambda *a: self.refresh_view())
        self.refresh_view()
        self._fit_to_screen(bf)

    def _fit_to_screen(self, bf):
        """size the window to its content, but never larger than the screen (minus the taskbar)"""
        self.update_idletasks()
        f = self._body
        sw_, sh_ = self.winfo_screenwidth(), self.winfo_screenheight()
        w = min(f.winfo_reqwidth() + 20, sw_ - 40)
        h = min(f.winfo_reqheight() + bf.winfo_reqheight() + 6, sh_ - 110)
        x = max(0, min(self.app.winfo_rootx() + (self.app.winfo_width() - w) // 2, sw_ - w - 10))
        y = max(0, min(self.app.winfo_rooty() + 20, sh_ - h - 80))
        self.geometry("%dx%d+%d+%d" % (w, h, x, y))
        self.minsize(min(w, 600), min(h, 320))

    def _scroll_needed(self):
        """show the scrollbar only when the content is taller than the window"""
        need = self._body.winfo_reqheight() > self._cv.winfo_height() + 2
        if need and not self._vsb.winfo_ismapped():
            self._vsb.pack(side="right", fill="y", before=self._cv)
        elif not need and self._vsb.winfo_ismapped():
            self._vsb.pack_forget()
            self._cv.yview_moveto(0)

    def _wheel(self, e):
        if self._vsb.winfo_ismapped() and not isinstance(e.widget, tk.Text):
            self._cv.yview_scroll(int(-e.delta / 120), "units")

    def _add_row(self, name, val):
        rowf = ttk.Frame(self.af)
        rowf.pack(anchor="w", pady=1)
        vn, vv = tk.StringVar(value=name), tk.StringVar(value=val)
        ttk.Combobox(rowf, textvariable=vn, values=[n for n, _ in pe.ADDABLE], width=22).pack(side="left", padx=4)
        ttk.Entry(rowf, textvariable=vv, width=14).pack(side="left", padx=4)
        prev = ttk.Label(rowf, text="", foreground="#0060c0")
        prev.pack(side="left", padx=4)
        entry = [vn, vv, prev, rowf]

        def rm():
            self.added.remove(entry)
            rowf.destroy()
            self.refresh_view()
        ttk.Button(rowf, text="remove", command=rm, width=8).pack(side="left", padx=4)
        self.added.append(entry)
        vn.trace_add("write", lambda *a: self.refresh_view())
        vv.trace_add("write", lambda *a: self.refresh_view())
        self.refresh_view() if hasattr(self, "warn") else None

    @staticmethod
    def _kind_of(name):
        d = dict(pe.ADDABLE)
        return d.get(name) or pe.classify_param(name, "") or "voltage"

    def build(self):
        e = pe.PartEdit(self.an)
        e.mpn = self.v_mpn.get().strip()
        e.manufacturer = self.v_mfr.get().strip()
        e.libref = e.mpn if self.v_same.get() else self.v_lib.get().strip()
        e.type = self.v_type.get().strip()
        e.package = self.v_pkg.get().strip()
        for i, v in enumerate(self.row_vars):
            val = v.get().strip()
            if val and val != self.an.rows[i].orig:
                e.values[i] = val
        e.added = [[vn.get().strip(), self._kind_of(vn.get().strip()), vv.get().strip()]
                   for vn, vv, _, _ in self.added if vn.get().strip() and vv.get().strip()]
        e.comment = None if self.v_cauto.get() else self.v_com.get()
        e.description = None if self.v_dauto.get() else self.v_des.get()
        e.hide_pin_numbers = self.v_hide.get() if self._hide_user else None
        e.touched = True
        return e

    def refresh_view(self, *a):
        if not hasattr(self, "warn"):
            return
        e = self.build()
        if not self._hide_user and self.v_hide.get() != pe.hides_pin_numbers(e):
            self.v_hide.set(pe.hides_pin_numbers(e))  # follows the type until you click it
        if self.v_same.get():
            if self.v_lib.get() != e.mpn:
                self.v_lib.set(e.mpn)
            self.e_lib["state"] = "disabled"
        else:
            self.e_lib["state"] = "normal"
        com, des = pe.final_texts(self.an, e)
        if self.v_cauto.get():
            if self.v_com.get() != pe.auto_comment(self.an, e):
                self.v_com.set(pe.auto_comment(self.an, e))
            self.e_com["state"] = "readonly"
        else:
            self.e_com["state"] = "normal"
        if self.v_dauto.get():
            if self.v_des.get() != pe.auto_description(self.an, e):
                self.v_des.set(pe.auto_description(self.an, e))
            self.e_des["state"] = "readonly"
        else:
            self.e_des["state"] = "normal"
        for i, p in enumerate(self.row_prev):
            nv = pe.new_value(self.an, e, i)
            p["text"] = ("→ " + nv) if nv != self.an.rows[i].orig else ""
        for vn, vv, prev, _ in self.added:
            prev["text"] = ("→ " + pe.normalize(vv.get(), "", self._kind_of(vn.get()))) if vv.get().strip() else ""
        w = []
        if pe.mpn_changed(self.an, e):
            w.append("⚠ Symbol and footprint come from %s - check that %s has the same package and pinout. "
                     "Supplier/vault links of the downloaded part will be removed." % (self.an.mpn, e.mpn or "?"))
        if len(e.libref) > 31 or core.BAD_STORAGE_CHARS.search(e.libref):
            w.append("ⓘ Name is long or contains / : ! or a backslash - fine: Altium stores it internally under a "
                     "shortened name, the part keeps this name.")
        if not e.mpn:
            w.append("✖ Part number is empty.")
        self.warn["text"] = "\n".join(w)
        self._show_mapping()

    def _symbol_choice(self):
        v = self.v_sym.get()
        return None if v == self.sym_auto else ("" if v == self.sym_keep else v)

    def _show_mapping(self):
        if not hasattr(self, "map_txt"):
            return
        tl = self.app.tlib
        t = self.map_txt
        t["state"] = "normal"
        t.delete("1.0", "end")
        if tl is None:
            t.insert("end", "Symbol swap is off - the downloaded symbol is used.")
        else:
            probe = _AutoProbe(self.it)
            probe.symbol = self._symbol_choice()
            probe.keep = self.v_fp.get() or self.it.keep
            probe.edit = self.build()
            sp = core.compute_swap(probe, tl, self.app.dpcb)
            if sp is None:
                t.insert("end", "-")
            elif not sp.template:
                t.insert("end", "Downloaded symbol is kept (%s)." % sp.reason)
            else:
                t.insert("end", ("✓ Symbol '%s' will be used.\n" % sp.template) if sp.ok else
                         ("✖ '%s' can NOT be used safely -> downloaded symbol is kept.\n   Reason: %s\n" %
                          (sp.template, sp.reason)))
                if sp.rows:
                    t.insert("end", "   %-6s %-12s %-16s %-16s %s\n" % ("Pad", "Part pin", "Function", "Your pin", ""))
                    for row in sp.rows:
                        t.insert("end", "   %-6s %-12s %-16s %-16s %s\n" % row)
                for line in sp.pad_report:
                    t.insert("end", "   " + line + "\n")
        t["state"] = "disabled"

    def reset(self):
        self.it.edit = pe.PartEdit(self.an)
        self.it.edit.touched = bool(self.it.variant)
        self.destroy()
        self.app._changed()

    def ok(self):
        e = self.build()
        if not e.mpn or not e.libref:
            messagebox.showerror("Edit part", "Part number and name must not be empty.", parent=self)
            return
        self.it.edit = e
        if self.v_fp.get():
            self.it.keep = self.v_fp.get()
        if hasattr(self, "v_sym"):
            self.it.symbol = self._symbol_choice()
        self.destroy()
        self.app._changed()


class _AutoProbe:
    """lightweight copy of an Item used to preview a symbol choice"""
    def __init__(self, it):
        self.src, self.libref, self.info, self.analysis = it.src, it.libref, it.info, it.analysis
        self.edit, self.keep, self.symbol, self.status = it.edit, it.keep, None, it.status
        self.footprints = it.footprints
        self.swap = None


class TemplatesDialog(tk.Toplevel):
    """assign / confirm the function of every pin of your template symbols"""
    def __init__(self, app):
        super().__init__(app)
        self.app, self.tl = app, app.tlib
        self.title("Symbol templates - " + os.path.basename(self.tl.path))
        self.transient(app)
        self.grab_set()
        self.geometry("820x520")
        f = ttk.Frame(self, padding=10)
        f.pack(fill="both", expand=True)
        ttk.Label(f, wraplength=780, text=(
            "For every pin of your symbols, set its FUNCTION. Imported parts are mapped by function "
            "(e.g. the part's cathode pad goes to your cathode pin), never by pin number. Pins NAMED A/K, "
            "+/-, G/D/S, B/C/E, IN+/IN-/OUT/V+/V- are recognised automatically. Functions guessed from "
            "a diode drawing must be confirmed once. Double-click a row to change it. "
            "'~' = no polarity (resistor, capacitor, inductor, bidirectional TVS).")).pack(anchor="w")
        cols = ("tmpl", "pin", "func", "source", "state")
        self.tv = ttk.Treeview(f, columns=cols, show="headings", selectmode="browse")
        for c, w, t in (("tmpl", 190, "Symbol"), ("pin", 90, "Pin"), ("func", 150, "Function"),
                        ("source", 190, "From"), ("state", 160, "Ready?")):
            self.tv.heading(c, text=t)
            self.tv.column(c, width=w)
        self.tv.pack(fill="both", expand=True, pady=8)
        self.tv.bind("<Double-1>", self._edit)
        bf = ttk.Frame(f)
        bf.pack(fill="x")
        tip(ttk.Button(bf, text="Reset selected symbol to automatic", command=self._reset),
            "Forget your settings for the selected symbol and read its pin functions again from the pin "
            "names or the drawing.").pack(side="left")
        tip(ttk.Button(bf, text="Cancel", command=self._cancel),
            "Close without saving the changes made in this window.").pack(side="right", padx=4)
        tip(BigButton(bf, "✔  Confirm all complete symbols & save", self._save, "#1e8a3c", "#166b2e"),
            "Mark every symbol whose pins all have a function as ready, and save it to "
            "GeneralSchLib.pinroles.json next to your symbol library.").pack(side="right", padx=4)
        self._backup = {n: (list(t.roles), t.source, t.confirmed) for n, t in self.tl.templates.items()}
        self._fill()

    def _fill(self):
        self.tv.delete(*self.tv.get_children())
        for n, t in self.tl.templates.items():
            ok, why = t.ready()
            for i, (p, r) in enumerate(zip(t.pins, t.roles)):
                self.tv.insert("", "end", iid="%s|%d" % (n, i), values=(
                    n, t.pin_label(p), ("%s (%s)" % (r, sw.ROLE_LABEL.get(r, r))) if r else "? not set",
                    t.source, "✓ ready" if ok else "✖ " + why.split(" (")[0].split(" - ")[0]))

    def _edit(self, ev):
        iid = self.tv.identify_row(ev.y)
        if not iid:
            return
        n, i = iid.rsplit("|", 1)
        t, i = self.tl.templates[n], int(i)
        top = tk.Toplevel(self)
        top.title("Pin function")
        top.transient(self)
        top.grab_set()
        ttk.Label(top, text="%s - pin %s:" % (n, t.pin_label(t.pins[i])), padding=10).pack()
        v = tk.StringVar(value=t.roles[i] or "")
        cb = ttk.Combobox(top, textvariable=v, values=["%s  %s" % (r, sw.ROLE_LABEL[r]) for r in sw.ROLE_CHOICES])
        cb.pack(padx=12)
        ttk.Label(top, text="(or type a custom function = the pin name used by parts, e.g. P1, SENSE+)",
                  foreground="gray", padding=6).pack()

        def ok():
            val = v.get().strip().split("  ")[0].strip()
            t.roles[i] = val or None
            t.source, t.confirmed = "set by you", False
            top.destroy()
            self._fill()
        ttk.Button(top, text="OK", command=ok).pack(pady=8)

    def _reset(self):
        sel = self.tv.selection()
        if not sel:
            return
        t = self.tl.templates[sel[0].rsplit("|", 1)[0]]
        t.roles, t.source = t._auto_roles()
        t.confirmed = False
        self._fill()

    def _save(self):
        n = 0
        for t in self.tl.templates.values():
            if t.pins and all(t.roles):
                t.confirmed = True
                if t.source != "set by you":
                    t.source = "confirmed by you"
                n += 1
        try:
            self.tl.save()
            self.app.say("Saved pin functions of %d symbol(s) to %s" % (n, self.tl.roles_path))
        except Exception as e:  # noqa
            messagebox.showerror("Symbol templates", "Could not save: %s" % e, parent=self)
            return
        self.destroy()
        self.app._changed()

    def _cancel(self):
        for n, (roles, src, conf) in self._backup.items():
            t = self.tl.templates[n]
            t.roles, t.source, t.confirmed = roles, src, conf
        self.destroy()


def _scan(self, clear_log=True):
    try:
        src, sp, pp = self._paths()
    except Exception as e:  # noqa
        messagebox.showerror("Library Merger", str(e))
        return
    self._save()
    if clear_log:
        self.log.delete("1.0", "end")
    else:
        self.say("")
    self.items = []
    self._busy(True)
    pref, auto = self._pref_key(), self.v_auto.get()
    self._load_tlib(log=True)
    tlib = self.tlib

    def work():
        try:
            self.say("Scanning %s ..." % src)
            items, dsch, dpcb = core.plan(src, sp, pp, pref, log=self.say, auto_clean=auto, tlib=tlib)
            self.items, self.dsch, self.dpcb, self.scanned_src = items, dsch, dpcb, src
            self.say("Found %d component(s)." % len(items))
            self.say("✔ SCAN FINISHED (%s) - %d new, %d already in library" % (
                self._now(), sum(i.status == "new" for i in items), sum(i.status == "duplicate" for i in items)), "ok")
            pend = sorted({i.swap.template for i in items if i.swap is not None and not i.swap.ok
                           and i.swap.template and ("confirm" in i.swap.reason or "not assigned" in i.swap.reason)})
            if pend:
                self.say(">>> Your symbol(s) %s would be used, but their pin functions are not confirmed yet. "
                         "Click 'Symbol templates...' -> 'Confirm all complete symbols & save' first." %
                         ", ".join("'%s'" % n for n in pend))
            if any(i.edit and i.edit.touched for i in items):
                self.say("Your earlier edits were restored from %s." % core.EDITS_FILE)
        except Exception:  # noqa
            self.say("ERROR:\n" + traceback.format_exc())
            self.say("✖ SCAN FAILED (%s)" % self._now(), "err")
        self.after(0, lambda: (self._refresh(), self._busy(False)))
    threading.Thread(target=work, daemon=True).start()


def _merge(self):
    try:
        src, sp, pp = self._paths()
    except Exception as e:  # noqa
        messagebox.showerror("Library Merger", str(e))
        return
    if src != self.scanned_src:
        messagebox.showerror("Library Merger", "The starting folder changed - scan again first.")
        return
    new = [i for i in self.items if i.status == "new"]
    if not new:
        return
    pending = [i for i in new if i.swap is not None and not i.swap.ok and i.swap.template
               and ("confirm" in i.swap.reason or "not assigned" in i.swap.reason)]
    if pending:
        names = sorted({i.swap.template for i in pending})
        ans = messagebox.askyesnocancel(
            "Library Merger",
            "%d part(s) could use your symbol(s) %s, but their pin functions are not confirmed yet:\n\n%s\n\n"
            "Yes = open 'Symbol templates...' now to confirm (then merge again)\n"
            "No = merge anyway with the DOWNLOADED symbols\nCancel = do nothing" % (
                len(pending), ", ".join("'%s'" % n for n in names),
                "\n".join("  • %s → %s" % (i.new_libref, i.swap.template) for i in pending[:10])))
        if ans is None:
            return
        if ans:
            self.open_templates()
            return
    lines = "\n".join("  • %s%s" % (i.new_libref, ("   [symbol: %s]" % i.swap.template) if i.swap and i.swap.ok
                                    else "   [downloaded symbol]") for i in new[:15]) + (
        "\n  ..." if len(new) > 15 else "")
    if not messagebox.askokcancel("Library Merger",
                                  "Add %d component(s):\n%s\n\nto\n%s\n%s ?\n\nThe current libraries are backed up first.\n"
                                  "Make sure they are closed in Altium." % (len(new), lines, sp, pp)):
        return
    for p in (sp, pp):
        try:
            with open(p, "r+b"):
                pass
        except OSError:
            messagebox.showerror("Library Merger", "Cannot write %s - is it open/locked?" % p)
            return
    self._save()
    bak = self.backup_dir()
    self._busy(True)
    state, pref, auto, tlib = self._state(), self._pref_key(), self.v_auto.get(), self.tlib
    std = self._std()
    try:
        core.save_edits(src, self.items)
    except Exception:  # noqa
        pass

    def work():
        try:
            # re-plan against the current files so nothing stale is written
            fresh, dsch, dpcb = core.plan(src, sp, pp, pref, log=lambda m: None, auto_clean=auto, saved=state,
                                          tlib=tlib)
            self.say("Merging ...")
            c, f, m = core.apply(fresh, dsch, dpcb, log=self.say, tlib=tlib, std=std)
            core.write_with_backup(dsch, dpcb, sp, pp, bak, log=self.say)
            self.say("Done: %d component(s), %d footprint(s), %d 3D model(s) added." % (c, f, m))
            self.say("In Altium: close the libraries WITHOUT saving, reopen them, check the new parts, then save.")
            self.say("✔ MERGE FINISHED SUCCESSFULLY (%s) - %d component(s), %d footprint(s), %d 3D model(s) added"
                     % (self._now(), c, f, m), "ok")
            fresh2, d2, p2 = core.plan(src, sp, pp, pref, log=lambda m: None, auto_clean=auto, saved=state,
                                       tlib=tlib)
            self.items, self.dsch, self.dpcb = fresh2, d2, p2
        except Exception:  # noqa
            self.say("ERROR - nothing was overwritten unless reported above:\n" + traceback.format_exc())
            self.say("✖ MERGE FAILED (%s) - see the messages above" % self._now(), "err")
        self.after(0, lambda: (self._refresh(), self._busy(False)))
    threading.Thread(target=work, daemon=True).start()


App.scan = _scan
App.merge = _merge

if __name__ == "__main__":
    try:    # own taskbar icon instead of the Python one
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LibraryMerger.App")
    except Exception:  # noqa
        pass
    prj = la.project_arg(sys.argv[1:])
    if not la.first_instance():          # already open: hand the project over, the window comes to the front
        la.send_request(prj or "")
        sys.exit(0)
    la.take_request()                    # stale request of an earlier session
    try:
        la.write_altium_script()         # the Altium toolbar script points to this tool
    except Exception:  # noqa
        pass
    app = App()
    if prj:
        app.after(400, lambda: app.open_project(prj))
    app.mainloop()
