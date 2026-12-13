"""Start from Altium: the toolbar button runs altium/LibraryMerger.pas, which starts the tool with
--project <the focused .PrjPcb>. The tool then uses that project's libraries and board. If the window is
already open, the new start only hands the project over (request file) and the open window comes to the front.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REQUEST = os.path.join(HERE, ".altium_request")
ALTIUM_DIR = os.path.join(HERE, "altium")
_mutex = None


def project_arg(argv):
    """the .PrjPcb given on the command line (--project X, or just a path), or None"""
    a = list(argv)
    for i, x in enumerate(a):
        if x == "--project" and i + 1 < len(a):
            return a[i + 1]
    return next((x for x in a if x.lower().endswith(".prjpcb")), None)


def project_libs(prj):
    """(library folder, SchLib name, PcbLib name, board path) of a .PrjPcb; libraries outside the project
    folder (shared libraries like ace_shared_library) are only used when the project has no own ones"""
    folder = os.path.dirname(os.path.abspath(prj))
    with open(prj, encoding="cp1252", errors="replace") as f:
        docs = [m.strip() for m in re.findall(r"(?mi)^DocumentPath=(.+)$", f.read())]
    full = [os.path.normpath(os.path.join(folder, d)) for d in docs]

    def pick(ext):
        hits = [p for p in full if p.lower().endswith(ext) and os.path.isfile(p)]
        own = [p for p in hits if os.path.normcase(p).startswith(os.path.normcase(folder + os.sep))] or hits
        stem = os.path.splitext(os.path.basename(prj))[0].lower()
        same = [p for p in own if os.path.splitext(os.path.basename(p))[0].lower() == stem]
        return (same or own or [None])[0]

    sch, pcb, board = pick(".schlib"), pick(".pcblib"), pick(".pcbdoc")
    lib = sch or pcb
    if lib is None:
        raise ValueError("the project has no .SchLib / .PcbLib")
    return (os.path.dirname(lib), os.path.basename(sch) if sch else "", os.path.basename(pcb) if pcb else "",
            board or "")


# ---------------------------------------------------------------- one window only
def first_instance():
    """True for the first running tool; later starts return False"""
    global _mutex
    try:
        import ctypes
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "LibraryMerger.Altium.SingleInstance")
        return ctypes.windll.kernel32.GetLastError() != 183      # ERROR_ALREADY_EXISTS
    except Exception:  # noqa
        return True


def send_request(prj):
    with open(REQUEST, "w", encoding="utf-8") as f:
        f.write(prj or "")


def take_request():
    """None = no request; '' = just come to the front; else the project path"""
    try:
        with open(REQUEST, encoding="utf-8") as f:
            v = f.read().strip()
        os.remove(REQUEST)
        return v
    except OSError:
        return None


# ---------------------------------------------------------------- the Altium side
PAS = r"""{ Library Merger - starts the tool from Altium Designer with the focused project.
  Written by LibraryMerger.pyw (it rewrites the two paths below when the tool is moved). }

Const
    PythonW = '%(pythonw)s';
    Tool    = '%(tool)s';

Procedure RunLibraryMerger;
Var
    Workspace : IWorkspace;
    Project   : IProject;
    Args      : String;
Begin
    Args := '';
    Workspace := GetWorkspace;
    If Workspace <> Nil Then
    Begin
        Project := Workspace.DM_FocusedProject;
        If Project <> Nil Then
            If AnsiCompareText(ExtractFileExt(Project.DM_ProjectFullPath), '.PrjPcb') = 0 Then
                Args := ' --project "' + Project.DM_ProjectFullPath + '"';
    End;
    RunApplication('"' + PythonW + '" "' + Tool + '"' + Args);
End;
"""

PRJSCR = """[Design]
Version=1.0
HierarchyMode=0
ChannelRoomNamingStyle=0
OutputPath=
LogFolderPath=
ChannelDesignatorFormatString=$Component_$RoomName
ChannelRoomLevelSeperator=_
OpenOutputs=1
ArchiveProject=0
TimestampOutput=0
SeparateFolders=0
TemplateLocationPath=
PinSwapBy_Netlabel=1
PinSwapBy_Pin=1
AllowPortNetNames=0
AllowSheetEntryNetNames=1
AppendSheetNumberToLocalNets=0
NetlistSinglePinNets=0
DefaultConfiguration=
UserID=0xFFFFFFFF
DefaultPcbProtel=1
DefaultPcbPcad=0
ReorderDocumentsOnCompile=1
NameNetsHierarchically=0
PowerPortNamesTakePriority=0
PushECOToAnnotationFile=1
DItemRevisionGUID=
ReportSuppressedErrorsInMessages=0

[Document1]
DocumentPath=LibraryMerger.pas
AnnotationEnabled=1
AnnotateStartValue=1
AnnotationIndexControlEnabled=0
AnnotateSuffix=
AnnotateScope=All
AnnotateOrder=-1
DoLibraryUpdate=1
DoDatabaseUpdate=1
ClassGenCCAutoEnabled=1
ClassGenCCAutoRoomEnabled=1
ClassGenNCAutoScope=None
DItemRevisionGUID=
"""


def pythonw():
    exe = sys.executable
    w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return w if os.path.isfile(w) else exe


def write_altium_script():
    """(re)write altium/LibraryMerger.pas + .PrjScr with this tool's paths; True if something changed"""
    os.makedirs(ALTIUM_DIR, exist_ok=True)
    files = {
        os.path.join(ALTIUM_DIR, "LibraryMerger.pas"):
            PAS % {"pythonw": pythonw().replace("'", "''"),
                   "tool": os.path.join(HERE, "LibraryMerger.pyw").replace("'", "''")},
        os.path.join(ALTIUM_DIR, "LibraryMerger.PrjScr"): PRJSCR,
    }
    changed = False
    for path, text in files.items():
        try:
            with open(path, encoding="utf-8") as f:
                if f.read() == text:
                    continue
        except OSError:
            pass
        with open(path, "w", encoding="utf-8", newline="\r\n") as f:
            f.write(text)
        changed = True
    return changed
