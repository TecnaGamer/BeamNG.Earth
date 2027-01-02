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
import contextlib
import json
import logging
import os
import secrets
import shutil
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
# (the page shows its own translation of exactly this text: earthAddonsStore.js)
NOT_REMOVED = "Not all of its files could be deleted. Close the programs that use them, then press Remove again."
MANIFEST_MAX = 64 * 1024    # a mod's own declaration (addons.MANIFEST): a larger one is not read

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


def _kernel(abi, what):
    import fast
    fast.require(738, what)
    fast.require_abi(abi, 1, what)
    return fast._ef


def archive_kernel():
    return _kernel("ADDON_ARCHIVE_ABI", "add-on archives")


def _companion_kernel():
    return _kernel("COMPANION_PROCESS_ABI", "companion processes")


def _store_kernel():
    return _kernel("ADDON_STORE_ABI", "companion records")


def mod_code(path, game_dir=None):
    """What a mod zip's GE Lua is, for loading it live: {extensions: [names of its own extensions: lua/ge/extensions/a/b.lua
    -> a_b], modules: [their require names: a/b], overrides: n (the game's own files it replaces: a restart applies
    those), ui: has ui/ files, vehicle: has vehicle Lua or vehicles}. BeamNG.Earth's own names are never listed."""
    kernel = archive_kernel()
    manifest = None
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if "beamngEarth_addon.json" in names:      # (the author's own declaration: its options; addons.py)
                try:
                    with z.open("beamngEarth_addon.json") as f:
                        raw = f.read(MANIFEST_MAX + 1)      # (a stored or deflated one is never unpacked whole)
                    manifest = json.loads(raw.decode("utf-8")) if len(raw) <= MANIFEST_MAX else None
                except Exception:       # (a damaged manifest alone, whatever it raises: the code is still listed)
                    manifest = None
    except ZIP_ERRORS:
        names, manifest = [], None
    game = None                 # (the game's folder is not known: its stock top folders decide)
    if game_dir:
        game = {n for n in kernel.addon_code_files(names) if os.path.isfile(os.path.join(game_dir, *n.split("/")))}
    return kernel.addon_mod_code(names, game, manifest if isinstance(manifest, dict) else None)


def command(script, args=()):
    """The command that runs a companion's file with this app's own Python."""
    return _companion_kernel().companion_command(bool(getattr(sys, "frozen", False)), sys.executable, LAUNCHER,
                                                 script, args)


def safe_file(name):
    """Whether a companion's file may have this name: a plain .py name, no folder."""
    return _store_kernel().store_safe_file(name)


def _is_link(path):
    isjunction = getattr(os.path, "isjunction", None)          # (Python 3.12+)
    return os.path.islink(path) or bool(isjunction and isjunction(path))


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
        try:
            with open(os.path.join(self.dir(aid), STATE), encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) and safe_file(str(d.get("file", ""))) else None
        except (OSError, ValueError, RecursionError):
            return None

    def save_state(self, aid, **kw):
        p = os.path.join(self.dir(aid), STATE)
        with self.saving:
            d = self.state(aid) or {}
            d.update(kw)
            os.makedirs(self.dir(aid), exist_ok=True)
            with open(p + ".tmp", "w", encoding="utf-8") as f:
                json.dump(d, f)
            os.replace(p + ".tmp", p)

    def installed(self, aid):
        st = self.state(aid)
        return st if st and os.path.isfile(os.path.join(self.dir(aid), st["file"])) else None

    def removes(self, aid):
        """How often aid was removed here: an install begun before the last time puts nothing in place."""
        return self._removes.get(aid, 0)

    def end_installs(self, aid):
        """An install or update of aid under way puts nothing in place and starts nothing (removes)."""
        with self.starting:
            self._removes[aid] = self.removes(aid) + 1

    def remove(self, aid):
        """Stop it and delete its files (its data folder too: the add-on's own records live beside it). A start under
        way ends first, so what it started is stopped. RuntimeError (NOT_REMOVED) when some of them stay: it then still
        counts as installed, for a new try."""
        with self.starting:
            self.end_installs(aid)          # (first: an install that misses a file knows why)
            self.stop(aid)
            try:
                self._delete(aid)
            except OSError as err:
                log.warning("add-ons: %s not removed: %s", aid, err)
                raise RuntimeError(NOT_REMOVED) from err

    def _delete(self, aid):
        """aid's folder deleted, and nothing outside it: renamed first, in one step, to a name nobody else uses, so what
        is looked at is what is deleted, whatever comes to stand at its own name meanwhile (and on Windows a file in use
        stops it before anything is gone). Links in it go, not what they point to; a folder that is a link itself is
        refused. Its program and record go last: after an OSError what is left is back in place and still installed."""
        d, away = self.dir(aid), os.path.join(self.folder, f".removing-{secrets.token_hex(8)}")
        try:
            os.rename(d, away)
        except FileNotFoundError:
            return
        try:
            if _is_link(away):
                raise OSError("its folder is a link")
            for name in sorted(os.listdir(away), key=lambda n: n == STATE or n.endswith(".py")):
                p = os.path.join(away, name)
                if os.path.isdir(p) and not _is_link(p):
                    shutil.rmtree(p)        # (follows no link either)
                else:
                    os.remove(p)
            os.rmdir(away)
        except OSError:
            try:
                os.rename(away, d)
            except OSError as err:
                log.warning("add-ons: what is left of %s stays in %s: %s", aid, away, err)
            raise

    def drop_record(self, aid):
        """Stop it and delete its record (STATE) alone: a program file without one is not installed and never starts.
        Everything else in its folder stays (the player's own data); an empty folder goes. OSError when the record
        cannot be deleted."""
        with self.starting:
            self.stop(aid)
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(self.dir(aid), STATE))
            with contextlib.suppress(OSError):          # (not empty, or none)
                os.rmdir(self.dir(aid))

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
        env, kw = _companion_kernel().companion_launch(dict(os.environ), self.feed_url, extra_env or {}, os.getpid(),
                                                       childenv.WIN, os.name == "nt")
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
        run = st is not None and self.running(aid)
        return _companion_kernel().companion_info(st, run, self.exits.get(aid), os.path.join(self.dir(aid), LOG))

    def log_tail(self, aid, n=20):
        return _store_kernel().store_log_tail(os.path.join(self.dir(aid), LOG), n)
