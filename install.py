#!/usr/bin/env python3
"""BeamNG.Earth installer (Windows and Linux; Python 3.10+, standard library only, and the server's native module
server/earthfast for the mod's textures).

What it does:
  1. finds your BeamNG.drive user folder (or takes --user-dir),
  2. copies the mod (mod/beamng_earth/) to <user folder>/mods/unpacked/beamng_earth and makes its DDS textures there
     from mod/texture_sources (modtextures.py, with the server's native module),
  3. makes a Python virtual environment in .venv and installs the server's packages into it,
  4. remembers the user folder in .beamng_earth.json for start.py and the run_server launchers.

Run it again at any time: it only changes what is out of date.

    python install.py                 (Windows: py install.py also works)
    python install.py --user-dir "D:\\BeamNG user folder\\current" --yes
    python install.py --no-venv       (only the mod)
    python install.py --dry-run       (show what would happen, change nothing)
"""

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

import modtextures

ROOT = os.path.dirname(os.path.abspath(__file__))
MOD_SRC = os.path.join(ROOT, "mod", "beamng_earth")
MOD_NAME = "beamng_earth"
VENV = os.path.join(ROOT, ".venv")
REQUIREMENTS = os.path.join(ROOT, "server", "requirements.txt")
CONFIG = os.path.join(ROOT, ".beamng_earth.json")
REQ_STAMP = os.path.join(VENV, ".requirements.sha256")
STEAM_APP_ID = "284160"
MIN_PY = (3, 10)
IS_WIN = os.name == "nt"


def say(msg=""):
    print(msg, flush=True)


def fail(msg, code=1):
    say("")
    say("ERROR: " + msg)
    sys.exit(code)


def version():
    try:
        with open(os.path.join(ROOT, "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "unknown"


# --- finding the BeamNG.drive user folder -------------------------------------------------------

def homes():
    """This user's home folders, ~ first. In a container with a home of its own inside the real one (distrobox
    --home, Bazzite: ~ was /home/<user>/distrobox/ubuntu, GitHub #709) Steam and the game use the real one, which the
    container still sees: the folders above ~ that hold a Steam or BeamNG folder come too."""
    home = os.path.expanduser("~")
    out = [home]
    marks = (os.path.join(".local", "share", "BeamNG"), os.path.join(".local", "share", "Steam"), ".steam",
             os.path.join(".var", "app", "com.valvesoftware.Steam"))
    p = os.path.abspath(home)
    while True:
        up = os.path.dirname(p)
        if up == p:
            break
        p = up
        if any(os.path.isdir(os.path.join(p, m)) for m in marks):
            out.append(p)
    seen, uniq = set(), []
    for h in out:
        key = os.path.realpath(h)
        if key not in seen:
            seen.add(key)
            uniq.append(h)
    return uniq


def _steam_roots():
    roots = []
    for home in homes():
        roots += [
            os.path.join(home, ".steam", "steam"),
            os.path.join(home, ".steam", "root"),
            os.path.join(home, ".local", "share", "Steam"),
            os.path.join(home, ".var", "app", "com.valvesoftware.Steam", ".local", "share", "Steam"),  # Flatpak
            os.path.join(home, "snap", "steam", "common", ".local", "share", "Steam"),
        ]
    libs = []
    for r in roots:
        if not os.path.isdir(r):
            continue
        libs.append(r)
        vdf = os.path.join(r, "steamapps", "libraryfolders.vdf")
        try:
            with open(vdf, encoding="utf-8", errors="replace") as f:
                libs += re.findall(r'"path"\s+"([^"]+)"', f.read())
        except OSError:
            pass
    out, seen = [], set()
    for lib in libs:
        lib = lib.replace("\\\\", "\\")
        key = os.path.realpath(lib)
        if key not in seen and os.path.isdir(lib):
            seen.add(key)
            out.append(lib)
    return out


FLATPAK_STEAM = "com.valvesoftware.Steam"


def native_user_dirs():
    """Where the native Linux game keeps its user folder: ~/.local/share, or inside the Steam Flatpak's own home
    (~/.var/app/com.valvesoftware.Steam: the game there never sees ~/.local/share, a player's report 2026-10-17)
    or the Steam snap's. Default first; not checked for existence."""
    tail = ("BeamNG", "BeamNG.drive", "current")
    out = []
    for home in homes():
        out += [os.path.join(home, ".local", "share", *tail),
                os.path.join(home, ".var", "app", FLATPAK_STEAM, ".local", "share", *tail),
                os.path.join(home, ".var", "app", FLATPAK_STEAM, "data", *tail),
                os.path.join(home, "snap", "steam", "common", ".local", "share", *tail)]
    return out


def flatpak_steam():
    """Steam is the Flatpak (its data folder exists)."""
    return any(os.path.isdir(os.path.join(h, ".var", "app", FLATPAK_STEAM, ".local", "share", "Steam")) for h in homes())


def candidate_user_dirs():
    """Every BeamNG.drive user folder that exists on this machine, best first."""
    cands = []
    if IS_WIN:
        local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        cands.append(os.path.join(local, "BeamNG", "BeamNG.drive", "current"))     # 0.32 and later
        old = sorted(glob.glob(os.path.join(local, "BeamNG.drive", "[0-9]*")), reverse=True)
        cands += [d for d in old if os.path.isdir(d)]                               # before 0.32: one per version
    else:
        cands += native_user_dirs()
        for lib in _steam_roots():                                                  # Windows build under Proton
            pfx = os.path.join(lib, "steamapps", "compatdata", STEAM_APP_ID, "pfx", "drive_c", "users", "steamuser",
                               "AppData", "Local")
            cands.append(os.path.join(pfx, "BeamNG", "BeamNG.drive", "current"))
            cands += sorted(glob.glob(os.path.join(pfx, "BeamNG.drive", "[0-9]*")), reverse=True)
    out, seen = [], set()
    for c in cands:
        key = os.path.realpath(c)
        if os.path.isdir(c) and key not in seen:
            seen.add(key)
            out.append(c)
    if not IS_WIN and len(out) > 1:
        # (the folder the game ran from last first: its beamng.log is the newest. A folder only this app made, in a
        # container's own home the game never sees, has none: GitHub #709. Same age: the order above)
        def ran(d):
            try:
                return os.path.getmtime(os.path.join(d, "beamng.log"))
            except OSError:
                return -1.0
        out.sort(key=ran, reverse=True)
    return out


def ask(prompt, assume_yes):
    if assume_yes:
        say(prompt + " yes (--yes)")
        return True
    try:
        return input(prompt + " [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def choose_user_dir(args):
    if args.user_dir:
        d = os.path.abspath(os.path.expanduser(args.user_dir))
        if not os.path.isdir(d):
            if args.dry_run:
                say(f"(dry run) the folder {d} does not exist yet; it would be created.")
            elif ask(f"The folder {d} does not exist. Create it?", args.yes):
                os.makedirs(d, exist_ok=True)
            else:
                fail("no BeamNG.drive user folder.")
        return d
    found = candidate_user_dirs()
    if not found:
        where = (r"%LOCALAPPDATA%\BeamNG\BeamNG.drive\current" if IS_WIN else
                 "~/.local/share/BeamNG/BeamNG.drive/current (native) or Steam's "
                 f"compatdata/{STEAM_APP_ID}/pfx/.../AppData/Local/BeamNG/BeamNG.drive/current (Proton)")
        fail("could not find your BeamNG.drive user folder.\n"
             "  Start BeamNG.drive once (it creates the folder), then run this again.\n"
             f"  It is usually {where}.\n"
             "  In the game: Options > Other > 'User folder' shows where it is; or pass it with\n"
             '  python install.py --user-dir "<that folder>"')
    if len(found) == 1:
        say(f"BeamNG.drive user folder: {found[0]}")
        return found[0]
    say("Found more than one BeamNG.drive user folder:")
    for i, d in enumerate(found, 1):
        say(f"  {i}. {d}")
    if args.yes:
        say(f"Using the first one (--yes): {found[0]}")
        return found[0]
    while True:
        try:
            pick = input(f"Which one does your game use? [1-{len(found)}, Enter = 1] ").strip() or "1"
        except EOFError:
            pick = "1"
        if pick.isdigit() and 1 <= int(pick) <= len(found):
            return found[int(pick) - 1]
        say("Please type one of the numbers.")


# --- the mod ------------------------------------------------------------------------------------

# files made in the installed copy at install time, not in the source (skypatch.py): not part of its hash. (The DDS
# textures made from mod/texture_sources, modtextures.py, are not either: they are checked against its stamp.)
GENERATED = ("lua/ge/extensions/beamngEarth/skypatch_flag.lua",)


def tree_hash(path, skip=()):
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, path).replace(os.sep, "/")
            if rel in GENERATED or rel in skip:
                continue
            h.update(rel.encode())
            with open(full, "rb") as f:
                h.update(hashlib.sha256(f.read()).digest())
    return h.hexdigest()


def ensure_mod_active(user_dir):
    """Turn the mod back on in the game's mod list (mods/db.json) if something turned it off: joining a BeamMP server
    turns off every mod the server doesn't send and leaves them off afterwards (2026-10-22). Only this mod's entry
    changes. True if it did."""
    path = os.path.join(user_dir, "mods", "db.json")
    try:
        with open(path, encoding="utf-8") as f:
            db = json.load(f)
    except (OSError, ValueError):
        return False
    entry = db.get("mods", {}).get(MOD_NAME) if isinstance(db, dict) else None
    if not isinstance(entry, dict) or entry.get("active") is not False:
        return False
    entry["active"] = True
    tmp = path + ".bnge-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, indent=2)
    os.replace(tmp, path)
    return True


def ensure_mods_not_disabled(user_dir):
    """Undo the game's "mods disabled after an update" (settings/settings.json disableModsAfterUpdate): after a game
    update BeamNG turns every mod off, and the setting keeps them all off at every start until the player turns them
    back on in the main menu, so BeamNG.Earth's level was simply missing (Discord, 2026-11-04/05: "the mods were
    disabled by the game itself after the update"). Clearing it is what the menu's button does
    (core_modmanager.enableModsAfterUpdate): each mod comes back as its db.json entry says. Only while the game is not
    running (it keeps its settings in memory and writes them back). True if it changed the file."""
    path = os.path.join(user_dir, "settings", "settings.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or data.get("disableModsAfterUpdate") is not True:
        return False
    data["disableModsAfterUpdate"] = False
    tmp = path + ".bnge-tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
    return True


def install_mod(user_dir, assume_yes, dry_run, quiet=False, game_running=False, env=None):
    """Copy the mod into the user folder (env: the start's environment with its cliff choice frozen, the caller's
    cliffsettings.frozen_env; default this process's: no choice frozen means the defaults, never a read here). Returns 'current', 'enabled' (current, but it had been turned off in the
    game's mod list), 'updated', 'installed', 'kept' or None (dry run); quiet: no messages but the notes (the launcher
    prints one status line); game_running: the game is open (its settings are not touched: ensure_mods_not_disabled)."""
    def note(msg):
        if not quiet:
            say(msg)
    if not os.path.isdir(MOD_SRC):
        fail(f"the mod folder is missing: {MOD_SRC}\n  Run install.py from the unzipped BeamNG.Earth folder.")
    dest = os.path.join(user_dir, "mods", "unpacked", MOD_NAME)
    packed = os.path.join(user_dir, "mods", MOD_NAME + ".zip")
    if os.path.isfile(packed):
        say(f"Note: there is also a zipped copy at {packed}; remove it so the game does not load two versions.")
    if not dry_run and not game_running and ensure_mods_not_disabled(user_dir):
        say("Mods: BeamNG.drive had turned all mods off after its update; turned them back on (as its main menu's "
            "\"enable mods\" button does).")
    enabled = not dry_run and ensure_mod_active(user_dir)
    if enabled:
        say("Mod: it had been turned off in the game's mod list (a BeamMP server does that); turned it back on.")
    try:
        todo = modtextures.plan(env=dict(os.environ if env is None else env, BNGE_USER_DIR=user_dir))
    except modtextures.TexturesError as e:
        fail(f"the mod's textures cannot be made: {e}")
    made = modtextures.generated(todo)
    keep = set()
    if os.path.isdir(dest):
        if tree_hash(dest, made) == tree_hash(MOD_SRC, made) and modtextures.current(dest, todo):
            note(f"Mod: already up to date in {dest}")
            return "enabled" if enabled else "current"
        if not (assume_yes and quiet) and not ask(f"Mod: an older copy is installed in {dest}. Replace it?", assume_yes):
            note("Mod: kept the installed copy (it may not match this server version).")
            return "kept"
        if dry_run:
            say(f"(dry run) would replace {dest}")
            return None
        # the textures made before that would be made the same now stay (an update encodes only the changed ones)
        keep = modtextures.reusable(dest, todo)
        _sync_tree_in_place(MOD_SRC, dest, keep | set(GENERATED))
        status = "updated"
    elif dry_run:
        say(f"(dry run) would copy the mod to {dest}")
        return None
    else:
        status = "installed"
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copytree(MOD_SRC, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
                        dirs_exist_ok=True)
    if len(keep) < len(todo):
        say(f"Mod: making its textures ({len(todo) - len(keep)} of {len(todo)}; once per update) ...")
    try:
        encoded, reused, secs = modtextures.build(dest, todo, keep)
    except modtextures.TexturesError as e:
        fail(f"the mod's textures could not be made: {e}")
    if encoded:
        note(f"Mod: {encoded} textures made in {secs:.1f} s ({reused} kept)")
    note(f"Mod: installed to {dest}")
    return status


def _sync_tree_in_place(src, dest, keep=()):
    """Update dest in place without deleting unchanged files (shutil.rmtree briefly removed
    levels/beamng_earth/main.level.json while a running game watched its user folder, causing
    core_levels to drop beamng_earth and break the pause menu/map). Preserves `keep`
    ('/'-separated paths relative to dest) and exact (atime_ns, mtime_ns) on unchanged files."""
    import filecmp
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")
    keep_set = set(keep)
    want_files = set()
    want_dirs = set()
    for dirpath, dirnames, filenames in os.walk(src):
        skipped = ignore(dirpath, dirnames + filenames)
        dirnames[:] = [d for d in dirnames if d not in skipped]
        rel_dir = os.path.relpath(dirpath, src)
        if rel_dir != ".":
            want_dirs.add(rel_dir)
            os.makedirs(os.path.join(dest, rel_dir), exist_ok=True)
        for name in filenames:
            if name in skipped:
                continue
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            rel_posix = rel.replace(os.sep, "/")
            want_files.add(rel_posix)
            s_path = os.path.join(src, rel)
            d_path = os.path.join(dest, rel)
            try:
                if os.path.isfile(d_path) and not os.path.islink(d_path):
                    st = os.stat(d_path)
                    if filecmp.cmp(s_path, d_path, shallow=False):
                        st_after = os.stat(d_path)
                        if (st_after.st_atime_ns, st_after.st_mtime_ns) != (st.st_atime_ns, st.st_mtime_ns):
                            os.utime(d_path, ns=(st.st_atime_ns, st.st_mtime_ns))
                        continue
            except OSError:
                pass
            os.makedirs(os.path.dirname(d_path), exist_ok=True)
            tmp = d_path + ".bnge-tmp"
            shutil.copyfile(s_path, tmp)
            os.utime(tmp, None)
            os.replace(tmp, d_path)
    keep_all = want_files | keep_set
    for dirpath, dirnames, filenames in os.walk(dest, topdown=False):
        rel_dir = os.path.relpath(dirpath, dest)
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel_posix = (name if rel_dir == "." else os.path.join(rel_dir, name)).replace(os.sep, "/")
            if rel_posix not in keep_all:
                try:
                    os.remove(full)
                except OSError:
                    pass
        for name in dirnames:
            full = os.path.join(dirpath, name)
            if os.path.islink(full):
                try:
                    os.remove(full)
                except OSError:
                    pass
        if rel_dir != "." and rel_dir not in want_dirs:
            try:
                os.rmdir(dirpath)
            except OSError:
                pass


# The game packs a terrain material's textures into its own cache (temp/art/terrainMaterialCache) and packs them again,
# 1.5-3 s each on its main thread, whenever a source file is newer than its cache entry ("cache outdated" in its log).
# An update copied every file with the build's times (a fresh checkout's: new), so the first session after each one
# repacked every ground material as it first appeared: freezes of ~2.7 s driving into new ground (the user,
# 2026-10-21: "freezes" in Pécs and Brisbane on 1.5.4, 13 repacks in the game's log). An unchanged file keeps the
# time of the copy it replaces; a changed one gets now, newer than any cache entry made from its old content.
def _unchanged_times(dest, src):
    """{relative path: (atime, mtime)} of the files in dest whose content is the same in src."""
    import filecmp
    out = {}
    for dirpath, _, filenames in os.walk(dest):
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, dest)
            other = os.path.join(src, rel)
            try:
                if os.path.isfile(other) and filecmp.cmp(full, other, shallow=False):
                    st = os.stat(full)
                    out[rel] = (st.st_atime, st.st_mtime)
            except OSError:
                pass
    return out


def _stamp_times(dest, old_times):
    """The installed files' times: an unchanged file's (old_times) as before, the others now."""
    for dirpath, _, filenames in os.walk(dest):
        for name in filenames:
            full = os.path.join(dirpath, name)
            try:
                os.utime(full, old_times.get(os.path.relpath(full, dest)))
            except OSError:
                pass


# --- a game already running: its Lua reloaded so it mounts the mod ------------------------------

# A game started before the app (by the BeamMP launcher, or by hand) read its mod list when it started: a mod installed,
# updated or turned back on since would load only on its next start (the user, 2026-10-23: "If the game is already
# running and you launch the .earth server. Force the game to reload so it loads the mod properly"). The game takes
# beamng: commands on a named pipe (BinLinux/BeamNG_scheme_handler.sh writes them there; Windows: the same name under
# \\.\pipe\), and one fires its Reload Lua action (Ctrl+L): a Lua reload reads the mod list again and mounts what is on.
# A level open through the reload is left behind the main menu (freeroam's state gone), so a one-shot script in the user
# folder (every modScript.lua runs when the mod list is read) starts it again and removes itself.
GAME_PIPE = r"\\.\pipe\BEAMNGCOMMANDLISTENER" if IS_WIN else "/tmp/BEAMNGCOMMANDLISTENER"
RELOAD_COMMAND = b"v1/core_input_actions/triggerDownUp/lua_reload"
RELOADED_FILES = {
    "scripts/beamng_earth_reload/modScript.lua": """\
-- Written by the BeamNG.Earth app, which asked the running game to reload its Lua (to mount the mod): loads
-- beamngEarthReloaded once after that reload (it removes both files).
if FS:fileExists('/lua/ge/extensions/beamngEarthReloaded.lua') then
  setExtensionUnloadMode('beamngEarthReloaded', 'manual')
end
""",
    "lua/ge/extensions/beamngEarthReloaded.lua": """\
-- Written by the BeamNG.Earth app; runs once after the Lua reload it asked for (the game was already running when the
-- app started, so it had read its mod list without the mod). A freeroam level open through the reload is left behind
-- the main menu with freeroam's state gone: it is started again. Then this file and its modScript are removed.
local M = {}
local frames, since, missionId, nudged, inAt, hides = 0, nil, nil, false, nil, 0
local HIDE_AT = { 3, 8, 15, 25, 40 }      -- s after the level is in

local function done()
  -- (the modScript first: left alone it asks for this extension at every mod-list read, "extension unavailable" in a
  -- Windows player's log)
  FS:removeFile('/scripts/beamng_earth_reload/modScript.lua')
  FS:directoryRemove('/scripts/beamng_earth_reload')
  FS:removeFile('/lua/ge/extensions/beamngEarthReloaded.lua')
  extensions.unload('beamngEarthReloaded')
end

function M.onUpdate(dtReal)
  frames = frames + 1
  if since then
    -- the restart: the UI is itself starting again after the reload and can miss the loading screen's messages
    since = since + math.min(dtReal or 0, 0.25)
    if not nudged and since > 2 and scenetree.MissionGroup and scenetree.MissionGroup:getId() == missionId then
      nudged = true                       -- the old level still there: the UI never confirmed the loading screen
      core_gamestate.loadingScreenActive()
    end
    if freeroam_freeroam.state.freeroamActive and not core_gamestate.loading() then
      -- the level in: its loading screen hidden again, a few times (a UI still starting misses the hides before it is
      -- up, ~10 s on a Steam Deck; one more when it is already hidden changes nothing)
      inAt = inAt or since
      if hides < #HIDE_AT and since - inAt > HIDE_AT[hides + 1] then
        hides = hides + 1
        guihooks.trigger('LoadingScreen', { active = false, gotoMainMenu = false, gameState = core_gamestate.state })
        if hides == #HIDE_AT then done() end
      end
    end
    if since > 180 then done() end
    return
  end
  if frames < 10 or not (core_modmanager and core_modmanager.isReady()) then return end
  local mission = getMissionFilename() or ''
  local level = mission:match('^/?(levels/[^/]+/)')
  local freeroamOn = freeroam_freeroam and freeroam_freeroam.state and freeroam_freeroam.state.freeroamActive
  local career = career_career and career_career.isActive and career_career.isActive()
  log('I', 'beamngEarth', 'Lua reloaded by the BeamNG.Earth app to mount the mod (level: ' .. (level or 'none') .. ')')
  if level and scenetree.MissionGroup and not freeroamOn and not career and freeroam_freeroam then
    missionId = scenetree.MissionGroup:getId()
    since = 0
    freeroam_freeroam.startFreeroam(level)
    return
  end
  done()
end

return M
""",
}


def _reload_files(user_dir):
    return [os.path.join(user_dir, *rel.split("/")) for rel in RELOADED_FILES]


def clear_reload_files(user_dir):
    """The one-shot reload script removed (left over from a reload that did not happen)."""
    for path in _reload_files(user_dir):
        try:
            os.remove(path)
        except OSError:
            pass
    try:
        os.rmdir(os.path.dirname(_reload_files(user_dir)[0]))
    except OSError:
        pass


def send_game_command(command):
    """A beamng: command (without 'beamng:') to the running game through its pipe. False if no game takes it (none
    running; the Windows build under Proton, whose pipe is inside Wine; a sandbox with its own /tmp)."""
    try:
        if IS_WIN:
            with open(GAME_PIPE, "wb", buffering=0) as f:
                f.write(command)
            return True
        # (non-blocking: a pipe left by a game that is gone has no reader, and the open fails instead of waiting)
        fd = os.open(GAME_PIPE, os.O_WRONLY | os.O_NONBLOCK)
        try:
            return os.write(fd, command) == len(command)
        finally:
            os.close(fd)
    except OSError:
        return False


def reload_running_game(user_dir):
    """The running game's Lua reloaded, so it mounts the mod as it is now; an open freeroam level is started again.
    False if the game could not be reached."""
    for path, text in zip(_reload_files(user_dir), RELOADED_FILES.values()):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    if send_game_command(RELOAD_COMMAND):
        return True
    clear_reload_files(user_dir)
    return False


# --- the server's Python environment ------------------------------------------------------------

def venv_python():
    return os.path.join(VENV, "Scripts", "python.exe") if IS_WIN else os.path.join(VENV, "bin", "python")


def setup_venv(dry_run):
    py = venv_python()
    if dry_run:
        say(f"(dry run) would {'reuse' if os.path.isfile(py) else 'create'} the virtual environment {VENV} "
            f"and pip-install {os.path.relpath(REQUIREMENTS, ROOT)}")
        return
    if not os.path.isfile(py):
        say(f"Python packages: creating a virtual environment in {VENV} ...")
        r = subprocess.run([sys.executable, "-m", "venv", VENV])
        if r.returncode != 0 or not os.path.isfile(py):
            hint = ("On Debian/Ubuntu: sudo apt install python3-venv" if not IS_WIN else
                    "Reinstall Python from python.org (keep the default options, tick 'Add python.exe to PATH').")
            fail("could not create the virtual environment. " + hint)
    say("Python packages: installing the server's requirements (numpy, Pillow, duckdb, fsspec) ...")
    cmd = [py, "-m", "pip", "install", "--disable-pip-version-check"]
    if IS_WIN:
        # Without a matching wheel (e.g. a newer Python), pip tries to compile DuckDB and fails without MSVC.
        cmd.append("--only-binary=duckdb")
    r = subprocess.run(cmd + ["-r", REQUIREMENTS])
    if r.returncode != 0:
        hint = "  Check your internet connection (and proxy/firewall), then run install.py again."
        if IS_WIN:
            hint = ("  For connection errors, check your internet connection (and proxy/firewall), then retry."
                    "\n  If pip reports 'No matching distribution found' for duckdb, no prebuilt package is available"
                    "\n  for this Python/platform. Try 64-bit Python 3.12 (used by the packaged release builds)."
                    "\n  Close the server, rename this folder's .venv to an unused backup name, then run:"
                    "\n    py -3.12 install.py"
                    "\n  Installing another Python alone does not replace an existing .venv."
                    "\n  Or use the standalone Windows .exe from the GitHub Releases page.")
        fail("pip could not install the packages (see the messages above).\n"
             + hint + "\n"
             "  The mod is installed already; only the server's packages are missing.")
    r = subprocess.run([py, "-c", "import numpy, PIL; print('numpy', numpy.__version__, '/ Pillow', PIL.__version__)"],
                       capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        fail("the packages were installed but do not import:\n" + r.stderr)
    say("Python packages: ready (" + r.stdout.strip() + ")")
    with open(REQ_STAMP, "w", encoding="utf-8") as f:     # start.py updates the packages when the list changes
        f.write(requirements_hash())


def requirements_hash():
    with open(REQUIREMENTS, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def save_config(user_dir, dry_run):
    cfg = {"user_dir": user_dir, "version": version()}
    if dry_run:
        say(f"(dry run) would write {CONFIG}: {cfg}")
        return
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def load_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def freeze_cliff_choice(user_dir, settings=None, env=None):
    """This start's environment with its cliff choice frozen (cliffsettings.frozen_env: from settings when given, else
    the settings file of user_dir read once), handed explicitly to the texture plan (install_mod) and the cliff
    preparation, so they share one choice and neither reads the file (tq259 round 7, Codex r259f #2, r259g F2). env:
    the server's base environment (launcher.server_base_env: BNGE_SERVER_ENV's BNE_CLIFFS is the child's, tq259 round
    8, Codex r259j #6), default this process's; never changed, a copy of it when the cliffs are off. When the reader
    cannot load, the defaults are published (CHOICES_ENV "{}", cliffsettings.choices({})): no inherited choice, in
    CHOICES_ENV or in the restart page's START_ENV values, can be taken instead (tq259 round 9, Codex r259n P3 #6)."""
    env = dict(os.environ if env is None else env)
    try:
        server = os.path.join(ROOT, "server")
        if server not in sys.path:
            sys.path.insert(0, server)
        import cliffsettings
        if settings is None and "BNE_CLIFFS" not in env and cliffsettings.CHOICES_ENV not in env:
            from experimental import read_settings
            settings = read_settings(user_dir)
        return cliffsettings.frozen_env(dict(env, BNGE_USER_DIR=user_dir), settings)
    except Exception:
        env["BNGEARTH_CLIFF_CHOICES"] = "{}"        # (cliffsettings.CHOICES_ENV: the defaults; env is canonical: a
        return env                                  # copy of os.environ or of server_base_env, upper-case on Windows)


def main():
    ap = argparse.ArgumentParser(description=f"Install BeamNG.Earth {version()}: the mod into BeamNG.drive and "
                                             "the companion server's Python packages into .venv.")
    ap.add_argument("--user-dir", help="BeamNG.drive user folder (default: found automatically)")
    ap.add_argument("--game-dir", help="BeamNG.drive installation for optional private cliff contact textures")
    ap.add_argument("--yes", "-y", action="store_true", help="answer yes to every question (replace an older mod copy, "
                                                             "pick the first user folder found)")
    ap.add_argument("--no-venv", action="store_true", help="only install the mod; skip the Python environment")
    ap.add_argument("--dry-run", action="store_true", help="show what would be done without changing anything")
    args = ap.parse_args()

    if sys.version_info < MIN_PY:
        fail(f"Python {MIN_PY[0]}.{MIN_PY[1]} or newer is needed (this is {sys.version.split()[0]}). "
             "Get it from https://www.python.org/downloads/")
    say(f"BeamNG.Earth {version()} installer")
    say("")
    user_dir = choose_user_dir(args)
    env = freeze_cliff_choice(user_dir)
    try:
        install_mod(user_dir, args.yes, args.dry_run, env=env)
        if not args.dry_run:
            import cliffstock
            cliffstock.prepare_enabled(args.game_dir, user_dir, env=env, diagnostic=say)
    except OSError as e:
        fail(f"could not copy the mod: {e}\n  Close BeamNG.drive if it is running and try again.")
    if args.no_venv:
        say("Python packages: skipped (--no-venv)")
    else:
        setup_venv(args.dry_run)
    save_config(user_dir, args.dry_run)

    launcher = "run_server.bat (double-click it)" if IS_WIN else "./run_server.sh"
    say("")
    say("Done. Next:")
    say(f"  1. Start the world server: {launcher}   (or: python start.py)")
    say("     Leave its window open while you play.")
    say("  2. Start BeamNG.drive, open Freeroam and pick the 'BeamNG.Earth' level.")
    say("  More help: docs/QUICKSTART.md")


if __name__ == "__main__":
    main()
