"""Where the app's folders and programs are, chosen by the player (the user, 2026-10-25: "with beamMP if beamNG is
installed in a diffrent place or diffrent launcher let the player set the location. and for setting location for the
beamng, beammp, or the cache. Open the explorer for that operating system but have a text input for the path as
fallback"): the game's folder, the download cache's folder (GitHub #254) and the BeamMP launcher (bmplaunch.remember).

The launcher's remembered choices are app.json in data_dir() ({"cacheDir": ..., "gameDir": ..., "launchMode": ...}:
launchMode is written by the launcher only, gameinstall.py); the launcher reads
them at its start, the world server writes them from the settings page (they apply at the next start). pick() opens
the system's own file or folder window: PowerShell's dialogs on Windows, kdialog or zenity on Linux; ("none", None) when
there is none (Wine, Steam's Game Mode, no desktop), and the caller asks for the path as text (ask_path in a console,
the settings page's text box in the game). confirm() asks a yes / no question in a window of the system's, and
Approvals keeps the answers (approvals.json in data_dir(): docs/ADDONS.md, "Permission to run a program"). Beside
launcher.py (the server imports it from one folder up)."""
import base64
import contextlib
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time

IS_WIN = os.name == "nt"
APP_SETTINGS = "app.json"       # in data_dir(): the launcher's own remembered choices
PICK_S = 900                    # a file window left open this long: given up (the caller asks for text)
APPROVALS = "approvals.json"    # in data_dir(): the player's answers to confirm() (Approvals)
CONFIRM_S = 75                  # a question left open this long is closed: no answer
CONFIRM_HOLD_S = 3              # its buttons work from this long after it opened (Windows)
SHOWN_MAX = 300                 # a longer path is not asked about: the window shows all of it
ASK_MAX = 4                     # questions refused or left unanswered in one run of the app: then no more are asked
ASK_TIMEOUTS = 2                # ... and one question left unanswered this often is not asked again
GAME_WIN = "BeamNG.drive.exe"
GAME_LINUX = os.path.join("BinLinux", "BeamNG.drive.x64")


def _fast():
    root = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    server = os.path.join(root, "server")
    if server not in sys.path:
        sys.path.insert(0, server)
    import fast
    return fast


def native_missing():
    """fast.NativeMissing for an except clause (evaluated only once something was raised)."""
    return _fast().NativeMissing


def _native_kernel(what, *markers):
    """The native module with the interfaces named by markers, checked when a call needs them: a start that reads no
    setting loads nothing."""
    fast = _fast()
    fast.require(718, what)
    for marker in markers:
        if getattr(fast._ef, marker, None) != 1:
            raise fast.NativeMissing(f"{what} needs {marker} 1: {fast.REBUILD}")
    return fast._ef


@functools.cache
def launcher_kernel(abi, what):
    """_native_kernel for the launcher's own process, checked once per interface."""
    return _native_kernel(what, abi)


def data_dir():
    """Where the launcher keeps its files (logs, the gcpatch copy, app.json): the server's cache folder's parent."""
    if IS_WIN:
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        return os.path.join(base, "beamng-earth")
    return os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth")


def default_cache_dir():
    """The server's download cache without a choice (earthd --cache-dir's default)."""
    return os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth")


def _profile_native(abi, *required):
    return _native_kernel("installer and profile settings", abi, *required)


def app_settings(dd=None):
    return _profile_native("PROFILE_PREFS_ABI").profile_app_settings(dd, data_dir, APP_SETTINGS, os, open, json)


def save_app_settings(dd=None, **kw):
    _profile_native("PROFILE_PREFS_ABI").profile_save_app_settings(
        dd, kw, data_dir, app_settings, APP_SETTINGS, (os, open, json))


def drive_relative(path):
    """Is path a Windows drive-relative path ("c:games\\x", "c:games"): a drive letter with no separator after it?
    That is what c:\\games\\beamng-cache becomes when a shell drops its backslashes (Git Bash, MSYS, unquoted), and
    Windows takes it as relative to that drive's current folder: GitHub #895, the cache went to the home folder."""
    p = (path or "").strip().strip('"').strip("'").strip()
    return len(p) >= 2 and p[0].isalpha() and p[1] == ":" and (len(p) == 2 or p[2] not in "\\/")


def drive_relative_problem(path):
    """The player's message for a drive_relative path, or None."""
    if not drive_relative(path):
        return None
    p = (path or "").strip().strip('"').strip("'").strip()
    return (f"{p} has no \\ or / after the drive letter, so Windows would put it in the current folder (were the "
            f"backslashes removed by the terminal?). Write it with / (e.g. {p[:2]}/games/beamng-cache) or in quotes")


def clean(path):
    """A path as typed or pasted: quotes and spaces around it gone, ~ and variables expanded, absolute."""
    path = (path or "").strip().strip('"').strip("'").strip()
    return os.path.abspath(os.path.expandvars(os.path.expanduser(path))) if path else ""


# --- the game's user folder, as the game itself reported it -----------------------------------------

def saved_user_dir(dd=None):
    """The user's game folder, if it still exists."""
    return _profile_native("PROFILE_PREFS_ABI").profile_saved_user_dir(dd, app_settings, os)


def set_user_dir(path, dd=None):
    _profile_native("PROFILE_PREFS_ABI").profile_set_user_dir(path, dd, save_app_settings, os)


def same_dir(a, b):
    """Two folder paths naming the same folder (case and separators on Windows; links resolved)."""
    if not a or not b:
        return False
    try:
        if os.path.exists(a) and os.path.exists(b):
            return os.path.samefile(a, b)
    except OSError:
        pass
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def inside(path, folder):
    """Is path the folder itself or in it, links resolved? By name, then by the folders above it (another spelling of
    the same folder: a network name of a local drive, another case)."""
    if not path or not folder:
        return False
    a, b = (os.path.normcase(os.path.realpath(p)) for p in (path, folder))
    try:
        if os.path.commonpath([a, b]) == b:
            return True
    except ValueError:              # (another drive)
        pass
    while True:
        try:
            if os.path.samefile(a, b):
                return True
        except OSError:
            pass
        up = os.path.dirname(a)
        if up == a:
            return False
        a = up


def in_user_folder(path, user_dir):
    """Is path in the game's user folder (user_dir: its version folder; all of the folder above it counts)? What lies
    there belongs to the game and its mods: no program and no download cache is taken from it."""
    import gameinstall
    return inside(path, gameinstall.user_base(user_dir))


def other_user_folder(path, user_dir):
    """Is path a folder in user_dir's user folder other than a version folder of it ("current", a numbered one)? The
    game keeps its files in a version folder, so such a path is not a user folder of its own."""
    import gameinstall
    base = gameinstall.user_base(user_dir)
    return inside(path, base) and (same_dir(path, base) or not same_dir(gameinstall.user_base(path), base))


def on_a_drive(path):
    """Is the absolute path on one of this computer's drives, by its spelling alone (nothing is looked up)? Not a
    network one: \\\\host\\share, //host/share."""
    return bool(re.match(r"[A-Za-z]:[\\/]", path)) if IS_WIN else not path.startswith(("//", "\\\\"))


# --- the download cache ---------------------------------------------------------------------------

def saved_cache_dir(dd=None):
    return _profile_native("PROFILE_PREFS_ABI").profile_saved_cache_dir(dd, app_settings)


def set_cache_dir(path, dd=None):
    """Keep path as the download cache's folder for the next starts ("" or "default": the default folder again).
    Returns (the folder or None for the default, error text or None). The folder is made and must be writable; files
    already downloaded stay where they were (the player moves them over, or they are downloaded again)."""
    if (path or "").strip().strip('"').lower() in ("", "default"):
        save_app_settings(dd, cacheDir=None)
        return None, None
    bad = drive_relative_problem(path)
    if bad:
        return None, bad
    path = clean(path)
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".bnge-write-test")
        with open(probe, "w") as f:
            f.write("ok")
        os.remove(probe)
    except OSError as e:
        return None, f"cannot use {path}: {e.strerror or e}"
    save_app_settings(dd, cacheDir=path)
    return path, None


# --- the game --------------------------------------------------------------------------------------

def game_folder(path):
    """The game's folder for path: the folder with BeamNG.drive.exe (Windows) or BinLinux/BeamNG.drive.x64 (Linux),
    given as that folder, a folder in it (Bin64, BinLinux) or the program itself; None when the game is not there."""
    path = clean(path)
    if not path:
        return None
    if os.path.isfile(path):
        path = os.path.dirname(path)
    exe = GAME_WIN if IS_WIN else GAME_LINUX
    for d in (path, os.path.dirname(path)):
        if os.path.isfile(os.path.join(d, exe)):
            return d
    return None


def saved_game_dir(dd=None):
    p = app_settings(dd).get("gameDir")
    return p if isinstance(p, str) and game_folder(p) else None


def set_game_dir(path, dd=None):
    """Keep the game's folder (a game outside Steam, or in a Steam library not found): returns it, or None when the
    game is not there. "default" forgets it (found as before)."""
    if (path or "").strip().strip('"').lower() == "default":
        save_app_settings(dd, gameDir=None)
        return None
    d = game_folder(path)
    if d:
        save_app_settings(dd, gameDir=d)
    return d


LAUNCH_MODES = ("steam", "direct")      # app.json launchMode (unset: "auto"; gameinstall.py)


def saved_launch_mode(dd=None):
    """How the game is started (gameinstall.resolve_mode): "steam", "direct", or "auto" (unset or not understood).
    The launcher's own setting: only --launch and the launcher's questions write it (never the game's settings page:
    PR #1309's page wrote its absent value back over the saved one)."""
    v = app_settings(dd).get("launchMode")
    return v if v in LAUNCH_MODES else "auto"


def set_launch_mode(mode, dd=None):
    """Keep the launch mode for the next starts ("auto" forgets it). ValueError for anything else."""
    mode = (mode or "").strip().lower()
    if mode not in ("auto",) + LAUNCH_MODES:
        raise ValueError(f"launch mode must be auto, steam or direct, not {mode!r}")
    save_app_settings(dd, launchMode=None if mode == "auto" else mode)
    return mode


def in_steam_library(path):
    """Whether a game folder is a Steam library's (started through Steam as before) or one of the player's own."""
    parts = [p.lower() for p in os.path.normpath(path).split(os.sep)]
    return "steamapps" in parts


# --- the system's file window ----------------------------------------------------------------------

def _env():
    """The environment for a dialog program: without the packaged app's own libraries (bmplaunch.child_env: in the
    AppImage a system program found the app's older libraries first)."""
    try:
        import bmplaunch
        return bmplaunch.child_env()
    except Exception:
        return dict(os.environ)


def _linux_tools(order=None):
    """The dialog programs on this desktop, the one to use first (order: else the desktop's own first); none without a
    desktop or in Steam's Game Mode (no windows to show)."""
    env = os.environ
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return []
    if env.get("GAMESCOPE_WAYLAND_DISPLAY") or "gamescope" in env.get("XDG_CURRENT_DESKTOP", "").lower():
        return []
    kde = "kde" in env.get("XDG_CURRENT_DESKTOP", "").lower()
    order = order or (("kdialog", "zenity") if kde else ("zenity", "kdialog"))
    return [name for name in order if shutil.which(name)]


# Windows' own folder window (the Explorer-style one: IFileOpenDialog with FOS_PICKFOLDERS; WinForms'
# FolderBrowserDialog is the old tree, 2026-10-25), owned by a hidden topmost window so it opens in front
PS_FOLDER = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class BnePickFolder {
    [ComImport, Guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")] class FileOpenDialog {}
    [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellItem {
        void BindToHandler(IntPtr pbc, ref Guid bhid, ref Guid riid, out IntPtr ppv);
        void GetParent(out IShellItem ppsi);
        void GetDisplayName(uint sigdn, [MarshalAs(UnmanagedType.LPWStr)] out string name);
        void GetAttributes(uint mask, out uint attribs);
        void Compare(IShellItem psi, uint hint, out int order);
    }
    [ComImport, Guid("42f85136-db7e-439c-85f1-e4075d135fc8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IFileDialog {
        [PreserveSig] int Show(IntPtr parent);
        void SetFileTypes(uint count, IntPtr specs);
        void SetFileTypeIndex(uint index);
        void GetFileTypeIndex(out uint index);
        void Advise(IntPtr events, out uint cookie);
        void Unadvise(uint cookie);
        void SetOptions(uint fos);
        void GetOptions(out uint fos);
        void SetDefaultFolder(IShellItem psi);
        void SetFolder(IShellItem psi);
        void GetFolder(out IShellItem psi);
        void GetCurrentSelection(out IShellItem psi);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
        void GetFileName([MarshalAs(UnmanagedType.LPWStr)] out string name);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetResult(out IShellItem psi);
    }
    [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
    static extern void SHCreateItemFromParsingName(string path, IntPtr pbc, ref Guid riid, out IShellItem item);
    public static string Pick(IntPtr owner, string title, string start) {
        IFileDialog d = (IFileDialog)new FileOpenDialog();
        uint fos; d.GetOptions(out fos);
        d.SetOptions(fos | 0x20 | 0x40 | 0x800);       // FOS_PICKFOLDERS, FOS_FORCEFILESYSTEM, FOS_PATHMUSTEXIST
        if (!String.IsNullOrEmpty(title)) d.SetTitle(title);
        if (!String.IsNullOrEmpty(start)) {
            try { Guid g = typeof(IShellItem).GUID; IShellItem it; SHCreateItemFromParsingName(start, IntPtr.Zero, ref g, out it); d.SetFolder(it); } catch {}
        }
        if (d.Show(owner) != 0) return null;           // cancelled (HRESULT_FROM_WIN32(ERROR_CANCELLED))
        IShellItem r; d.GetResult(out r);
        string path; r.GetDisplayName(0x80058000, out path);      // SIGDN_FILESYSPATH
        return path;
    }
}
'@
$owner = New-Object System.Windows.Forms.Form -Property @{TopMost = $true; ShowInTaskbar = $false}
$start = if ($env:BNGE_PICK_START -and (Test-Path -LiteralPath $env:BNGE_PICK_START)) { $env:BNGE_PICK_START } else { "" }
$path = [BnePickFolder]::Pick($owner.Handle, $env:BNGE_PICK_TITLE, $start)
if ($path) { [Console]::Out.Write($path) }
"""

PS_FILE = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form -Property @{TopMost = $true; ShowInTaskbar = $false}
$d = New-Object System.Windows.Forms.OpenFileDialog
$d.Title = $env:BNGE_PICK_TITLE
$d.Filter = $env:BNGE_PICK_FILTER
if ($env:BNGE_PICK_START -and (Test-Path -LiteralPath $env:BNGE_PICK_START)) { $d.InitialDirectory = $env:BNGE_PICK_START }
if ($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($d.FileName) }
"""


def pick_command(want, title, start, name=None, tool=None):
    """(argv, extra environment) for the system's window choosing a folder (want "folder") or a file (want "file",
    name: the program looked for), or None when there is none."""
    start = start if start and os.path.isdir(start) else os.path.expanduser("~")
    if IS_WIN:
        ps = shutil.which("powershell") or shutil.which("powershell.exe")
        if not ps:
            return None
        flt = (f"{name}|{name}|Programs (*.exe)|*.exe|All files|*.*" if name else "All files|*.*")
        script = PS_FOLDER if want == "folder" else PS_FILE
        enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")     # (no quoting through the command line)
        return ([ps, "-NoProfile", "-NonInteractive", "-STA", "-EncodedCommand", enc],
                {"BNGE_PICK_TITLE": title, "BNGE_PICK_START": start, "BNGE_PICK_FILTER": flt})
    tool = tool or next(iter(_linux_tools()), None)
    if tool == "zenity":
        argv = ["zenity", "--file-selection", "--title", title, "--filename", start.rstrip("/") + "/"]
        return (argv + (["--directory"] if want == "folder" else []), {})
    if tool == "kdialog":
        flag = "--getexistingdirectory" if want == "folder" else "--getopenfilename"
        return ([tool, flag, start, "--title", title], {})
    return None


def pick(want, title, start=None, name=None, run=None):
    """The system's own window to choose a folder or a file: ("ok", path), ("cancel", None) or ("none", None) when
    there is no such window here (the caller asks for the path as text)."""
    if IS_WIN and os.environ.get("WINEPREFIX"):
        return "none", None
    cmd = pick_command(want, title, start, name)
    if not cmd:
        return "none", None
    argv, extra = cmd
    env = dict(_env(), **extra)
    run = run or subprocess.run
    kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if IS_WIN else {}
    try:
        r = run(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=PICK_S, **kw)
    except (OSError, subprocess.SubprocessError):
        return "none", None
    out = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
    path = out[-1].strip() if out else ""
    if r.returncode == 0 and path:
        return "ok", path
    if r.returncode in (0, 1) or r.returncode < 0:      # cancelled (zenity / kdialog: 1; PowerShell: nothing
        return "cancel", None                           # written) or the window closed from outside
    return "none", None


# --- a yes / no question outside the game -----------------------------------------------------------

# Allow needs its box ticked first, and nothing in the window works for the first CONFIRM_HOLD_S. The box is not beside
# the buttons in one panel, so the arrow keys do not reach it from them. The window closes by itself at the time limit
# and when the server that asked is gone.
PS_ASK = r"""
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$hold, $limit, $server = [double]$env:BNGE_ASK_HOLD, [double]$env:BNGE_ASK_LIMIT, [int]$env:BNGE_ASK_SERVER
$a = @{got = "Timeout"; clock = [Diagnostics.Stopwatch]::StartNew()}
$form = New-Object System.Windows.Forms.Form -Property @{Text = $env:BNGE_ASK_TITLE; TopMost = $true; AutoSize = $true
    AutoSizeMode = "GrowAndShrink"; StartPosition = "CenterScreen"; FormBorderStyle = "FixedDialog"
    MinimizeBox = $false; MaximizeBox = $false}
$page = New-Object System.Windows.Forms.FlowLayoutPanel -Property @{FlowDirection = "TopDown"; WrapContents = $false
    AutoSize = $true; AutoSizeMode = "GrowAndShrink"; Padding = (New-Object System.Windows.Forms.Padding 12)}
$row = New-Object System.Windows.Forms.FlowLayoutPanel -Property @{AutoSize = $true; AutoSizeMode = "GrowAndShrink"}
$text = New-Object System.Windows.Forms.Label -Property @{Text = $env:BNGE_ASK_TEXT; UseMnemonic = $false
    AutoSize = $true; MaximumSize = (New-Object System.Drawing.Size 520, 0)}
$sure = New-Object System.Windows.Forms.CheckBox -Property @{Text = $env:BNGE_ASK_SURE; UseMnemonic = $false
    AutoSize = $true; Enabled = $false; Margin = (New-Object System.Windows.Forms.Padding 3, 14, 3, 10)}
$no = New-Object System.Windows.Forms.Button -Property @{Text = $env:BNGE_ASK_NO; UseMnemonic = $false
    AutoSize = $true; Enabled = $false; DialogResult = "Cancel"}
$yes = New-Object System.Windows.Forms.Button -Property @{Text = $env:BNGE_ASK_YES; UseMnemonic = $false
    AutoSize = $true; Enabled = $false}
$row.Controls.AddRange(@($no, $yes))
$page.Controls.AddRange(@($text, $sure, $row))
$form.Controls.Add($page)
$form.CancelButton = $no
$sure.Add_CheckedChanged({ $yes.Enabled = $sure.Checked })
$yes.Add_Click({ if ($sure.Checked) { $a.got = "Yes"; $form.Close() } })
$timer = New-Object System.Windows.Forms.Timer -Property @{Interval = 250}
$timer.Add_Tick({
    $s = $a.clock.Elapsed.TotalSeconds
    if ($s -ge $limit -or -not (Get-Process -Id $server -ErrorAction SilentlyContinue)) {
        $a.got = "Timeout"
        $form.Close()
    } elseif ($s -ge $hold -and -not $no.Enabled) {
        $a.got = "No"
        $no.Enabled = $true
        $sure.Enabled = $true
        [void]$no.Focus()
    }
})
$form.Add_Shown({ $a.clock.Restart(); $timer.Start(); $form.Activate() })
[void]$form.ShowDialog()
$timer.Stop()
[Console]::Out.Write($a.got)
"""
SURE = "I asked for this myself"        # the box to tick before Allow (Windows)
ALLOW_WORD = "allow"                    # the word to type for a Yes (Linux): the driving keys do not spell it
TYPE_IT = f"To allow it, type the word {ALLOW_WORD} below and press Enter. Anything else, or nothing, means no."

# a dialog program that did not start (the loader's or the toolkit's own messages): not an answer
DIALOG_BROKEN = re.compile(r"error while loading shared libraries|symbol lookup error|version `[^']*' not found|"
                           r"(?:cannot|failed to) open display|could not connect to display", re.I)


def _confirm_commands(title, text, yes, no):
    """[(tool, argv, extra environment)] that ask it here, in the order to try; each opens with No as its answer."""
    if IS_WIN:
        ps = shutil.which("powershell") or shutil.which("powershell.exe")
        if os.environ.get("WINEPREFIX") or not ps:
            return []
        enc = base64.b64encode(PS_ASK.encode("utf-16-le")).decode("ascii")
        return [("powershell", [ps, "-NoProfile", "-NonInteractive", "-STA", "-EncodedCommand", enc],
                 {"BNGE_ASK_TITLE": title, "BNGE_ASK_TEXT": text, "BNGE_ASK_YES": yes, "BNGE_ASK_NO": no,
                  "BNGE_ASK_SURE": SURE, "BNGE_ASK_HOLD": str(CONFIRM_HOLD_S), "BNGE_ASK_LIMIT": str(CONFIRM_S),
                  "BNGE_ASK_SERVER": str(os.getpid())})]
    # (an empty text box, not buttons or a list: there arrows, Space and Enter could choose Allow. Both programs read \n
    # and \\ in their text. zenity's entry takes it as plain text, no markup, with _ marking a shortcut key; kdialog's
    # takes & as that mark and a text with a tag as rich text)
    lines = "\n".join(textwrap.fill(line, 90) for line in f"{text}\n\n{TYPE_IT}".split("\n")).replace("\\", "\\\\")
    limit = ["timeout", str(CONFIRM_S)] if shutil.which("timeout") else []      # (kdialog has no time limit of its own)
    argv = {"zenity": ["zenity", "--entry", "--title", title, "--text", lines.replace("_", "__"), "--timeout",
                       str(CONFIRM_S)],
            "kdialog": limit + ["kdialog", "--title", title, "--inputbox",
                                lines.replace("&", "&&").replace("<", "\u2039"), ""]}
    return [(tool, argv[tool], {}) for tool in _linux_tools(("zenity", "kdialog"))]


def confirm(title, text, yes, no, run=None):
    """Ask the player in a window of the system's, outside the game: "yes", "no", "timeout" (closed after CONFIRM_S) or
    "none" (no such window here). yes, no: the buttons' texts on Windows; on Linux only ALLOW_WORD typed gives "yes"."""
    run = run or subprocess.run
    kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if IS_WIN else {}
    for tool, argv, extra in _confirm_commands(title, text, yes, no):
        try:
            r = run(argv, env=dict(_env(), **extra), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, timeout=CONFIRM_S + 5, **kw)
        except subprocess.TimeoutExpired:
            return "timeout"
        except (OSError, subprocess.SubprocessError):
            continue
        out = (r.stdout or b"").decode("utf-8", "replace").strip()
        if DIALOG_BROKEN.search((r.stderr or b"").decode("utf-8", "replace")):
            continue
        if tool == "powershell":
            got = {"Yes": "yes", "No": "no", "Timeout": "timeout"}.get(out) if r.returncode == 0 else None
        else:                           # (zenity's own time limit: 5; the timeout program's, for kdialog: 124)
            got = {0: "yes" if out.lower() == ALLOW_WORD else "no", 1: "no",
                   5 if tool == "zenity" else 124: "timeout"}.get(r.returncode)
        if got:
            return got
    return "none"


_REPO = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}")     # (addons._REPO)


def addon_key(repo):
    """The Approvals key of a GitHub repository's program (owner/name, any case), or None when it is not one."""
    return f"addon:{repo.lower()}" if isinstance(repo, str) and _REPO.fullmatch(repo) and ".." not in repo else None


ASK_BEAMMP = ("The game wants BeamNG.Earth to use this program as your BeamMP launcher, and to run it at every start:"
              "\n\n{path}\n\nOnly allow it if you chose this file yourself.")
ASK_CACHE = ("The game wants BeamNG.Earth to keep its downloads in this folder from the next start:"
             "\n\n{path}\n\nOnly allow it if you typed this yourself.")
WAITING = "Waiting for your answer: BeamNG.Earth has opened a window outside the game (Alt+Tab)."
_REFUSED = "Not allowed. To be asked again, close BeamNG.Earth and start it again."
_ANSWERS = {
    "no": _REFUSED, "limit": _REFUSED,
    "timeout": "No answer in the window outside the game. Press the button again to be asked once more.",
    "busy": "Another question from BeamNG.Earth is already open outside the game. Answer that one first.",
    "unsaved": "Your answer could not be saved (is the disk full?).",
    "removed": "Remove was pressed in the meantime: nothing was allowed or started.",
    "none": "This needs your permission outside the game, and no window can be shown here. On a Steam Deck, start "
            "BeamNG.Earth once in Desktop Mode and press the button there. Otherwise start it once with {option}."}


def answer_text(answer, option):
    """What the game shows for an answer of Approvals.ask other than "yes"; option: the app's own option for it."""
    return _ANSWERS.get(answer, _REFUSED).format(option=option)


_window = threading.Lock()          # one question at a time
_file = threading.RLock()           # approvals.json's reads and writes in this process (_locked: every process's)
LOCK_S = 10                         # another process's lock waited for this long, then done without it


def _try_lock(fd, on):
    """Lock (on) or unlock the open file fd; the lock ends with its process. BlockingIOError / PermissionError: another
    process has it."""
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK if on else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB if on else fcntl.LOCK_UN)


@contextlib.contextmanager
def _locked(path):
    """One reader or writer of path at a time, in this process and the others (the launcher and the world server both
    keep answers), by a lock on path.lock. Without it where there can be none (a read-only folder)."""
    with _file:
        fd, locked = None, False
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            fd = os.open(path + ".lock", os.O_RDWR | os.O_CREAT, 0o644)
            end = time.monotonic() + LOCK_S
            while not locked:
                try:
                    _try_lock(fd, True)
                    locked = True
                except (BlockingIOError, PermissionError):
                    if time.monotonic() >= end:
                        break
                    time.sleep(0.02)
        except OSError:
            pass
        try:
            yield
        finally:
            if fd is not None:
                if locked:
                    with contextlib.suppress(OSError):
                        _try_lock(fd, False)
                os.close(fd)


class Approvals:
    """The player's answers given outside the game, in <dd>/approvals.json: {allowed: {key: date}, refused: {run,
    items: {key: ["no" | "timeout", ...]}}}. Written only for an answer in confirm()'s window or an option of the app
    itself, never for anything the game sends. run: this run of the app (the launcher's pid: a restarted world server
    is the same run); the refusals of another run are forgotten. A file that cannot be read allows nothing."""

    def __init__(self, dd=None, confirm=confirm, run=None):
        self.path = os.path.join(dd or data_dir(), APPROVALS)
        self.confirm = confirm
        self.run = str(run or os.environ.get("BNGEARTH_PARENT") or os.getpid())
        self._unsaved = None        # this run's refusals when the file could not be written
        self._forgets = {}          # key -> how often forget() was called for it (forgets)

    def _read(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = None
        d = d if isinstance(d, dict) else {}
        allowed, refused = d.get("allowed"), d.get("refused")
        items = refused.get("items") if isinstance(refused, dict) and refused.get("run") == self.run else None
        items = {k: v for k, v in items.items() if isinstance(v, list)} if isinstance(items, dict) else {}
        return allowed if isinstance(allowed, dict) else {}, items if self._unsaved is None else self._unsaved

    def _write(self, allowed, items):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = f"{self.path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"allowed": allowed, "refused": {"run": self.run, "items": items}}, f, indent=2)
        os.replace(tmp, self.path)
        self._unsaved = None

    def allowed(self, key):
        with _locked(self.path):
            return bool(key) and key in self._read()[0]

    def forgets(self, key):
        """How often key was forgotten here: a Yes asked for before the last time does not count (allow, ask: since)."""
        return self._forgets.get(key, 0)

    def allow(self, key, since=None):
        """Keep a Yes (OSError when it cannot be written). since: forgets(key) when it was asked for; False, and
        nothing kept, when key was forgotten after that."""
        with _locked(self.path):
            if since is not None and self.forgets(key) != since:
                return False
            allowed, items = self._read()
            allowed[key] = time.strftime("%Y-%m-%d")
            items.pop(key, None)
            self._write(allowed, items)
            return True

    def forget(self, key):
        """Take a Yes back (OSError when the file cannot be read or written: the Yes may still be there)."""
        with _locked(self.path):
            self._forgets[key] = self.forgets(key) + 1      # (first: a question open now is over either way)
            with contextlib.suppress(FileNotFoundError):
                open(self.path, "rb").close()       # (_read takes a file it cannot open for an empty one)
            allowed, items = self._read()
            if allowed.pop(key, None) is not None:
                self._write(allowed, items)

    def _refuse(self, key, answer):
        with _locked(self.path):
            allowed, items = self._read()
            items.setdefault(key, []).append(answer)
            try:
                self._write(allowed, items)
            except OSError:
                self._unsaved = items

    def ask(self, key, text, keep=True, opening=None, since=None):
        """The player's answer to text: "yes" at once when key is allowed already, else from the window (opening():
        called just before it opens). keep: a Yes holds from then on, unless key was forgotten after since
        (forgets(key), by default as it is now). Otherwise "no", "timeout" (may be asked once more), "limit" (asked
        enough in this run), "busy" (another question is open), "none" (no window here), "unsaved" or "removed"
        (forgotten meanwhile)."""
        if since is None:
            since = self.forgets(key)
        if keep and self.allowed(key):
            return "yes"
        if not _window.acquire(blocking=False):
            return "busy"
        try:
            with _locked(self.path):
                allowed, items = self._read()
            if keep and key in allowed:
                return "yes"
            before = items.get(key, [])
            if "no" in before:
                return "no"
            if len(before) >= ASK_TIMEOUTS or sum(len(v) for v in items.values()) >= ASK_MAX:
                return "limit"
            if keep and self.forgets(key) != since:
                return "removed"
            if opening:
                opening()
            got = self.confirm("BeamNG.Earth", text, "Allow", "Don't allow")
            if got == "yes" and keep:
                try:
                    if not self.allow(key, since):
                        return "removed"
                except OSError:
                    return "unsaved"
            elif got in ("no", "timeout"):
                self._refuse(key, got)
                if got == "timeout" and len(before) + 1 >= ASK_TIMEOUTS:
                    return "limit"
            return got
        finally:
            _window.release()


def ask_path(question, want, accept, ask=None, say=print, name=None, start=None, tries=3):
    """In a console: the path of something, from the system's window (Enter) or typed / pasted. accept(path) gives the
    value to keep or None when it is not there; returns that value, or None (skipped: an empty answer with no window,
    "s", or tries wrong answers)."""
    from localization import t

    ask = ask or input
    window = True
    for _ in range(tries):
        hint = t("launcher.path.window") if window else \
            t("launcher.path.type")
        try:
            answer = ask(f"  {question}\n  {hint}")
        except (EOFError, OSError):
            return None
        answer = (answer or "").strip()
        if answer.lower() in ("s", "skip"):
            return None
        if not answer:
            if not window:
                return None
            state, path = pick(want, question, start=start, name=name)
            if state == "none":
                say(t("launcher.path.noWindow"))
                window = False
                continue
            if state == "cancel":
                say(t("launcher.path.cancelled"))
                continue
            answer = path
        value = accept(answer)
        if value:
            return value
        say(t("launcher.path.missing", path=answer))
    return None
