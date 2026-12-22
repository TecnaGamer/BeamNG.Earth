"""Which BeamNG.drive copy the app starts, and how (the user's go, 2026-11-15; research:
.claude/work/codex-launch-without-steam-2026-11-15.md; the direct Windows command from PR #1309 by ProxyFirewall202).

A copy (Install) is its folder, the store it came from ("steam", "epic", "other") and where it was found. The launcher
looks in this order: --game-dir, the saved choice (app.json gameDir, checked again at every start), BeamNG's own INI
and registry key (Windows: %LOCALAPPDATA%\\BeamNG\\BeamNG.drive.ini installPath, HKCU\\Software\\BeamNG\\BeamNG.drive
rootpath), Steam's libraries, the Epic Games Launcher's manifests (Windows: %ProgramData%\\Epic\\EpicGamesLauncher\\
Data\\Manifests\\*.item), then it asks the player for the folder. Several copies: the player picks one (asked once,
kept); no copy is preferred silently. The store comes from what the copy is, not from where it was found: a folder in a
Steam library is Steam's, one an Epic manifest installed is Epic's (an INI path pointing at an Epic copy too).

The launch mode (one setting: app.json launchMode, apppaths.saved_launch_mode; --launch MODE sets it):
  steam   through Steam, as before (Steam's overlay, Steam Input, play time)
  direct  the game's own program, -nosteam -userpath <the user folder>: no Steam client needed (Windows:
          <root>\\Bin64\\BeamNG.drive.x64.exe, which skips BeamNG's launcher window; Linux: <root>/BinLinux/
          BeamNG.drive.x64)
  auto    (unset) a Steam copy through Steam, an Epic copy directly, a copy in a folder of the player's own as before
          (its BeamNG.drive.exe / BinLinux program in its folder: mode "folder")
The resolved record (Launch) is made once, before anything starts; start_game follows it.

Pure functions with their inputs passed in (the registry, the INI, folders), so the tests need no Windows or Steam."""
import os
from typing import NamedTuple, Optional

STORE_NAME = {"steam": "Steam", "epic": "Epic Games", "other": "a folder of your own"}
MODES = ("steam", "direct")                 # the setting's values (unset: "auto")
WIN_LAUNCHER = "BeamNG.drive.exe"           # BeamNG's launcher window (renderer, safe mode), at the copy's root
WIN_GAME = os.path.join("Bin64", "BeamNG.drive.x64.exe")       # the game itself
LINUX_GAME = os.path.join("BinLinux", "BeamNG.drive.x64")
MANIFEST_MAX = 1 << 20                      # an Epic manifest is a few KB: a bigger file is not read


class Install(NamedTuple):
    root: str
    store: str                  # "steam" | "epic" | "other"
    source: str                 # "saved" | "ini" | "registry" | "steam" | "epic" | "manual"

    def label(self):
        return f"{self.root}  ({STORE_NAME.get(self.store, self.store)})"


class Launch(NamedTuple):
    install: Optional[Install]  # None: not found (through Steam, as before)
    build: str                  # "windows" | "native" | "proton" (Linux: which build of the game)
    user_base: Optional[str]    # the folder -userpath names (the game puts its "current" in it)
    chosen: str                 # the setting: "auto" | "steam" | "direct"
    mode: str                   # what is done: "steam" | "direct" | "folder"
    exe: Optional[str]          # the program a direct / folder start runs
    note: str = ""              # why the mode differs from the setting (said once at the start)


def _native():
    # Load lazily so launcher help and setup still work before a kernel is installed.
    import modtextures
    ef = modtextures.native()
    if getattr(ef, "VERSION", 0) < 703 or getattr(ef, "GAME_INSTALL_ABI", None) != 1:
        raise RuntimeError("game discovery needs GAME_INSTALL_ABI 1: rebuild with python3 tools/build_native.py")
    return ef


def user_base(user_dir):
    return _native().game_user_base(user_dir)


def read_registry_values(path=r"Software\BeamNG\BeamNG.drive"):
    """[(name, value)] under HKEY_CURRENT_USER\\path ([] off Windows or without the key)."""
    try:
        import winreg
    except ImportError:
        return []
    out = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:
            i = 0
            while True:
                try:
                    name, v, _ = winreg.EnumValue(k, i)
                except OSError:
                    break
                out.append((name, v))
                i += 1
    except OSError:
        pass
    return out


def read_steam_path():
    """Steam's folder from HKCU\\Software\\Valve\\Steam SteamPath, or None."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            v = winreg.QueryValueEx(k, "SteamPath")[0]
            return v if isinstance(v, str) and v else None
    except (ImportError, OSError):
        return None


def steam_roots(homes):
    return _native().game_steam_roots(list(homes))


def epic_manifest_dir(environ=None):
    """%ProgramData%\\Epic\\EpicGamesLauncher\\Data\\Manifests (from the variable, not a C: drive), or None."""
    environ = os.environ if environ is None else environ
    base = environ.get("ProgramData") or environ.get("PROGRAMDATA") or environ.get("ALLUSERSPROFILE")
    return os.path.join(base, "Epic", "EpicGamesLauncher", "Data", "Manifests") if base else None


def epic_installs(manifest_dir):
    return _native().game_epic_installs(manifest_dir or None)


def _folder(value):
    return value if isinstance(value, str) and value else None


def find_windows(saved=None, ini=None, registry=(), steam_path=None, manifest_dir=None):
    """Adapt the registry and BeamNG INI text values to the native search."""
    values = [(str(name or ""), value) for name, value in registry if _folder(value)]
    entries = _native().game_find(True, _folder(saved), _folder((ini or {}).get("installPath")),
                                  values, steam_path or None, manifest_dir or None, [])
    return [Install(*row) for row in entries]


def find_linux(saved=None, steam_roots=()):
    entries = _native().game_find(False, _folder(saved), None, [], None, None, list(steam_roots))
    return [Install(*row) for row in entries]


def resolve_mode(chosen, install, build, gamescope=False):
    return _native().game_resolve(chosen, install.store if install else None, build, bool(gamescope))


def launch_exe(install, mode, windows):
    return _native().game_exe(install.root if install else None, mode, windows)


def direct_args(base_dir, game_args=()):
    return _native().game_args(base_dir, list(game_args or ()))
