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


def archive_kernel():
    import fast
    fast.require(734, "add-on archives")
    if getattr(fast._ef, "ADDON_ARCHIVE_ABI", None) != 1:
        raise fast.NativeMissing("add-on archives need ADDON_ARCHIVE_ABI 1: " + fast.REBUILD)
    return fast._ef


def mod_code(path, game_dir=None):
    """The installed mod's live-loadable GE code, overrides, UI, vehicles and optional manifest."""
    kernel = archive_kernel()
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            manifest = kernel.addon_manifest(z, names, json.loads)
    except ZIP_ERRORS:
        names, manifest = [], None

    def stock(name):
        return os.path.isfile(os.path.join(game_dir, *name.split("/"))) if game_dir else None

    return kernel.addon_mod_code(names, manifest, None if game_dir is None else stock)


def command(script, args=()):
    """The command that runs a companion's file with this app's own Python."""
    return _companion_kernel().companion_command(bool(getattr(sys, "frozen", False)), sys.executable,
                                                 LAUNCHER, script, args)


def _companion_kernel():
    import fast
    fast.require(734, "companion processes")
    if getattr(fast._ef, "COMPANION_PROCESS_ABI", None) != 1:
        raise fast.NativeMissing(f"companion processes need COMPANION_PROCESS_ABI 1: {fast.REBUILD}")
    return fast._ef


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
            return _companion_kernel().companion_running(self.procs, self.exits, aid)

    def start(self, aid, args=(), extra_env=None):
        """Run the installed file; raises RuntimeError with the reason for the player."""
        with self.starting:
            _companion_kernel().companion_start(self, aid, args, extra_env)

    def _spawn(self, aid, st, args, extra_env):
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
        env, kw = _companion_kernel().companion_launch(childenv, os, self.feed_url, extra_env)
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
        kernel = _companion_kernel()
        with self.lock:
            got = self.procs.pop(aid, None)
        if kernel.companion_stop(got, aid, self.exits, subprocess.TimeoutExpired):
            log.info("add-ons: %s stopped", aid)

    def stop_all(self):
        for aid in list(self.procs):
            self.stop(aid)

    def info(self, aid):
        """{installed, version, sha256, running, autostart, exit, log} for the page."""
        return _companion_kernel().companion_info(self, aid)

    def _log_path(self, aid):
        return os.path.join(self.dir(aid), LOG)

    def log_tail(self, aid, n=20):
        return _store_kernel().store_log_tail(os.path.join(self.dir(aid), LOG), n)
