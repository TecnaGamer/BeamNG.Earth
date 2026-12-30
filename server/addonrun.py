"""Companion add-ons run beside the game (kind "companion": Live GPS), and what a game mod's code is (mod_code) so the
mod can load and unload it live (the user, 2026-11-07: "when a lua mod is added/removed make sure the game gets properly
reloaded so it applies"). docs/ADDONS.md.

A companion is one Python file of its author's release (or a local file: addons' local list), installed into
<data>/addons/<id>/ and run by BeamNG.Earth's own Python (the packaged app's: `BeamNG.Earth --run-addon FILE ARGS`, the
dev tree's: `python3 launcher.py --run-addon FILE ARGS`; launcher.run_addon), so a player needs no Python of their own.
It gets the companion feed's address (BNE_FEED, companionfeed.py: the car's position, read-only) and ends with the
server (BNGEARTH_PARENT: launcher.watch_parent), and every run's output goes to run.log beside it. Start / Stop from
the Add-ons page; "Start with BeamNG.Earth" (autostart) starts it when the server starts. Runner.start asks its allow
check first, every time (addons.Addons._blocked: the installed file's source, installed.json "source", and the player's
permission).
"""
import json
import logging
import os
import subprocess
import sys
import threading
import time
import zipfile
import zlib

log = logging.getLogger("addons")

HERE = os.path.dirname(os.path.abspath(__file__))
LAUNCHER = os.path.join(os.path.dirname(HERE), "launcher.py")
STATE = "installed.json"
LOG = "run.log"
LOG_MAX = 4 << 20           # a run's log is cut back to its last part past this many bytes (at the next start)
STOP_WAIT_S = 3.0           # Stop: this long after terminate() before the process is killed


# Top folders of lua/ge/extensions/ that are the game's own (a mod's file there replaces the game's: it is not
# unloaded live, the page asks for a restart). Used when the game's own folder is not known (BNGEARTH_GAME_DIR).
STOCK_TOP = {"core", "ui", "gameplay", "career", "editor", "util", "freeroam", "scenario", "campaign", "flowgraph",
             "render", "trackbuilder", "spawn", "test", "tech", "physicsBenchmark", "dynamicDecals", "map", "mp",
             "simTimeAuthority", "ge_utils", "extensions", "commands", "settings", "screenshot", "photoMode",
             "quickrace", "bigMap", "missions", "hints", "levels", "multiplayer"}
CODE_MAX = 6000             # names sent at most (the Trucking mod has ~910)


# What reading a zip someone else made can raise (tq273, Codex r273, r273b): a bad or truncated archive (BadZipFile,
# EOFError, OSError), damaged compressed data (zlib.error, lzma.LZMAError, compression.zstd.ZstdError on Python 3.14),
# a CRC or size check (BadZipFile, RuntimeError: encrypted), a method the zipfile module lacks (NotImplementedError), a
# name flagged UTF-8 that is not (UnicodeDecodeError, a ValueError). Each one means "not a usable zip", never an
# exception for the caller. The one tuple for addons, addonrun and hklidar; where one damaged entry must only skip
# that entry (a manifest, a CRC test), the handler is `except Exception`.
def _zip_errors():
    out = [zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError, NotImplementedError, ValueError]
    try:
        import lzma
        out.append(lzma.LZMAError)
    except ImportError:             # (a Python without _lzma: zipfile cannot read LZMA entries at all, NotImplemented)
        pass
    try:
        from compression import zstd    # (Python 3.14+; the release runtime is 3.12, which has no Zstandard entries)
        out.append(zstd.ZstdError)
    except ImportError:
        pass
    return tuple(out)


ZIP_ERRORS = _zip_errors()


def mod_code(path, game_dir=None):
    """What a mod zip's GE Lua is, for loading it live: {extensions: [names of its own extensions: lua/ge/extensions/a/b.lua
    -> a_b], modules: [their require names: a/b], overrides: n (the game's own files it replaces: a restart applies
    those), ui: has ui/ files, vehicle: has vehicle Lua or vehicles}. BeamNG.Earth's own names are never listed."""
    manifest = None
    try:
        with zipfile.ZipFile(path) as z:
            names = [n.replace("\\", "/") for n in z.namelist()]
            if "beamngEarth_addon.json" in names:      # (the author's own declaration: its options; addons.py)
                try:
                    raw = z.read("beamngEarth_addon.json")
                    manifest = json.loads(raw.decode("utf-8")) if len(raw) <= 64 * 1024 else None
                except Exception:       # (a damaged manifest alone, whatever it raises: the code is still listed)
                    manifest = None
    except ZIP_ERRORS:
        return {"extensions": [], "modules": [], "overrides": 0, "ui": False, "vehicle": False, "manifest": None}
    ext, mods, over = [], [], 0
    pre = "lua/ge/extensions/"
    for n in names:
        if not (n.startswith(pre) and n.endswith(".lua")) or ".." in n.split("/"):
            continue
        rel = n[len(pre):-4]
        top = rel.split("/")[0]
        stock = os.path.isfile(os.path.join(game_dir, *n.split("/"))) if game_dir else top in STOCK_TOP
        if stock or rel.lower().startswith("beamngearth"):
            over += 1 if stock else 0
            continue
        ext.append(rel.replace("/", "_"))
        mods.append(rel)
    return {"extensions": ext[:CODE_MAX], "modules": mods[:CODE_MAX], "overrides": over,
            "ui": any(n.startswith("ui/") for n in names),
            "vehicle": any(n.startswith(("lua/vehicle/", "vehicles/")) for n in names),
            "manifest": manifest if isinstance(manifest, dict) else None}


def command(script, args=()):
    """The command that runs a companion's file with this app's own Python."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run-addon", script, *args]
    return [sys.executable, LAUNCHER, "--run-addon", script, *args]


def _store_kernel():
    import fast
    fast.require(734, "companion records")
    fast.require_abi("ADDON_STORE_ABI", 1, "companion records")
    return fast._ef


def safe_file(name):
    return _store_kernel().store_safe_file(name)


class Runner:
    """The companions' processes: one at most per add-on, ended with the server (stop_all, and their own parent
    watch)."""

    def __init__(self, folder, feed_url="", clock=time.time, allow=None):
        self.folder = folder                # <data>/addons
        self.feed_url = feed_url
        self.clock = clock
        self.allow = allow                  # (id) -> why its installed file may not start, "" when it may; none: never
        self.procs = {}                     # id -> (Popen, started)
        self.exits = {}                     # id -> the last run's exit code
        self._removes = {}                  # id -> how often remove() was called for it (removes)
        self.lock = threading.Lock()
        self.saving = threading.Lock()      # one save_state at a time
        self.starting = threading.RLock()   # one start at a time (the autostart's thread and the page's Start); also
        #                                     held while files are removed or a new one is put in place

    def dir(self, aid):
        return os.path.join(self.folder, aid)

    # --- what is installed ---
    def state(self, aid):
        return _store_kernel().store_state(os.path.join(self.dir(aid), STATE), json)

    def save_state(self, aid, **kw):
        path = os.path.join(self.dir(aid), STATE)
        with self.saving:
            _store_kernel().store_save(self, aid, path, kw, os)

    @staticmethod
    def _write_record(path, record):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(record, f)

    def installed(self, aid):
        return _store_kernel().store_installed(self, aid)

    def removes(self, aid):
        """How often aid was removed here: an install begun before the last time puts nothing in place."""
        return _store_kernel().store_removes(self._removes, aid)

    def end_installs(self, aid):
        """An install or update of aid under way puts nothing in place and starts nothing (removes)."""
        with self.starting:
            _store_kernel().store_end_installs(self, aid)

    def remove(self, aid):
        """Stop it and delete its files (its data folder too: the add-on's own records live beside it). A start under
        way ends first, so what it started is stopped."""
        with self.starting:
            _store_kernel().store_remove(self, aid, False, STATE, os)

    def drop_record(self, aid):
        """Stop it and delete its record (STATE) alone: a program file without one is not installed and never starts.
        Everything else in its folder stays (the player's own data); an empty folder goes. OSError when the record
        cannot be deleted."""
        with self.starting:
            _store_kernel().store_remove(self, aid, True, STATE, os)

    # --- running ---
    def running(self, aid):
        with self.lock:
            got = self.procs.get(aid)
            if got is None:
                return False
            if got[0].poll() is None:
                return True
            self.exits[aid] = got[0].returncode
            del self.procs[aid]
            return False

    def start(self, aid, args=(), extra_env=None):
        """Run the installed file; raises RuntimeError with the reason for the player."""
        with self.starting:
            self._start(aid, args, extra_env)

    def _start(self, aid, args, extra_env):
        st = self.installed(aid)
        if st is None:
            raise RuntimeError("not installed")
        why = self.allow(aid) if self.allow is not None else "it has no permission to run"
        if why:
            raise RuntimeError(why)
        if self.running(aid):
            return
        d = self.dir(aid)
        script = os.path.join(d, st["file"])
        logp = os.path.join(d, LOG)
        try:
            if os.path.getsize(logp) > LOG_MAX:
                with open(logp, "rb") as f:
                    f.seek(-LOG_MAX // 4, os.SEEK_END)
                    tail = f.read()
                with open(logp, "wb") as f:
                    f.write(tail)
        except OSError:
            pass
        import childenv
        env = childenv.canonical(os.environ)
        childenv.put(env, "PYTHONUNBUFFERED", "1")
        if self.feed_url:
            childenv.put(env, "BNE_FEED", self.feed_url)
        for k, v in (extra_env or {}).items():
            childenv.put(env, k, v)
        # the runner's parent guard after the add-on's variables, in any case variant (Windows keeps the last-inserted
        # of a case-folded name): an option cannot empty it (tq259 round 7, Codex r259f #1)
        childenv.put(env, "BNGEARTH_PARENT", str(os.getpid()))
        childenv.drop_worker_only(env)      # (a companion is no worker: never the ledger's key, tq334)
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = 0x08000000 | 0x00000200     # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
        out = open(logp, "ab")
        out.write(f"\n--- started {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n".encode())
        out.flush()
        try:
            p = subprocess.Popen(command(script, args), cwd=d, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                 stderr=subprocess.STDOUT, **kw)
        except OSError as e:
            raise RuntimeError(f"could not start it ({e})") from e
        finally:
            out.close()
        with self.lock:
            self.procs[aid] = (p, self.clock())
        log.info("add-ons: %s started (pid %d): %s", aid, p.pid, st["file"])

    def stop(self, aid):
        with self.lock:
            got = self.procs.pop(aid, None)
        if got is None:
            return
        p = got[0]
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(STOP_WAIT_S)
            except subprocess.TimeoutExpired:
                p.kill()
                try:
                    p.wait(STOP_WAIT_S)
                except subprocess.TimeoutExpired:
                    pass
        # (stopped by the player: no error to show, whatever terminate() left as its exit code: -15 here, 1 on
        # Windows; the card said "stopped with an error" after Stop, 2026-11-07)
        self.exits.pop(aid, None)
        log.info("add-ons: %s stopped", aid)

    def stop_all(self):
        for aid in list(self.procs):
            self.stop(aid)

    def info(self, aid):
        """{installed, version, sha256, running, autostart, exit, log} for the page."""
        st = self.installed(aid)
        if st is None:
            return {"installed": False, "running": False, "autostart": False}
        run = self.running(aid)
        return {"installed": True, "version": str(st.get("tag", "")), "sha256": str(st.get("sha256", "")),
                "running": run, "autostart": st.get("autostart") is True,
                "exit": None if run else self.exits.get(aid), "log": os.path.join(self.dir(aid), LOG)}

    def log_tail(self, aid, n=20):
        return _store_kernel().store_log_tail(os.path.join(self.dir(aid), LOG), n)
