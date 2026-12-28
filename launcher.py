#!/usr/bin/env python3
"""BeamNG.Earth launcher: one start for everything (the AppImage and the .exe run this; from the source folder:
python launcher.py).

  1. copies the mod into the game's user folder when it differs (one zip, one version),
  2. starts the world server (server/earthd.py) with the recommended options,
  3. starts BeamNG.drive unless it already runs. Linux: the native game directly, with tools/gcpatch preloaded
     (keeps the grass when the physics block moves; it checks the game build and does nothing on another), so no
     Steam launch options are needed — the direct start adopts them anyway (their environment, a wrapper command
     and the game's options after %command%), and puts the game on a hybrid laptop's discrete GPU when the default
     one is the weaker (the integrated one; --gpu off says no); through Steam when that is not possible (Steam not
     running) and for the Windows build under Proton (found from Steam's compatibility setting, else from the user
     folder the game wrote last). Windows: through Steam. Under Wine / Proton (the .exe started with protontricks)
     it cannot start the game: it asks you to press Play in Steam.
  4. stops the server when the game closes (or on Ctrl+C / closing the window).

It runs in a console window, like BeamMP's launcher: the .exe opens one when it has none, the AppImage opens a
terminal when started from a file manager (else it logs to ~/.cache/beamng-earth/logs).

    launcher.py                  everything
    launcher.py --no-game        only the server (start the game yourself)
    launcher.py --no-gcpatch     the game without the engine patches (tools/gcpatch, enginepatch.py)
    launcher.py --launch direct  start the game without Steam (-nosteam; kept; --launch steam / auto go back)
    launcher.py --choose-game    pick the copy of the game (Steam, Epic Games, a folder) and how it starts
    launcher.py --proton / --native   Linux: which build of the game to start (default: found)
    launcher.py --gpu off        hybrid graphics: never steer the game's GPU (auto does, discrete forces it)
    launcher.py --clear-cache    delete the map download cache first (instant; the files go in the background)
    launcher.py -- --verbose     anything after -- goes to the server
"""

import argparse
import multiprocessing
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

import apppaths
import gameinstall
from localization import configure as configure_locale, english_disclosure, prompt as localized_prompt, t

FROZEN = getattr(sys, "frozen", False)
ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
IS_WIN = os.name == "nt"
APP_ID = "284160"
GAME_EXE_LINUX = os.path.join("BinLinux", "BeamNG.drive.x64")
GAME_EXE_WIN = "BeamNG.drive.x64.exe"
GCPATCH_NAME = "libbngearth_gcpatch.so"
# the recommended server options (start.py's; test_gasstations checks they are the same: PR #220 added gas stations
# to start.py only, and the app's server never allowed them)
RECOMMENDED = ["--deshadow", "full", "--near-visual", "detail", "--airports", "on", "--sea", "on", "--trees", "on",
               "--buildings", "on", "--gas-stations", "on"]
SERVER_PORT = 47613         # earthd's default
GAME_GONE_S = 30            # no game process this long: the game closed (wait_for_game) ...
GAME_RESTART_WINDOW_S = 120  # ... while it starts (Steam's container restarts it then); after that GAME_CLOSED_S:
GAME_CLOSED_S = 5           # the launcher sat 30 s after the player closed the game (the user, 2026-11-04)
WINDOWS_GAME_GONE_S = 8     # Windows has no Steam container restart gap; prompt, but a few queries long (a player's
                            # launcher closed with the game still running, 2026-11-05: see game_pids)
GAME_START_S = 180          # waiting for the game's process after asking Steam
SERVER_START_S = 120        # imports/startup must finish before the game is launched
PROCESS_QUERY_S = 3         # a stuck process query must not hang the launcher
GAME_QUERY_S = 10           # tasklist for the game: slow on a loaded machine (the game and the server on 6 cores)
DIRECT_FAIL_S = 20          # a direct start that ends this soon did not work (no Steam client): through Steam


# the system's CA bundle on the common distributions (Debian/Ubuntu/Arch, Fedora/RHEL, openSUSE, Alpine)
CA_BUNDLES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
              "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem", "/etc/ssl/ca-bundle.pem", "/etc/ssl/cert.pem")


def ensure_ca_certs():
    """Linux, the packaged app: its OpenSSL (built on Ubuntu) looks for the CA certificates in /usr/lib/ssl, which
    only Debian / Ubuntu have; elsewhere (Fedora, Arch...) every HTTPS request failed ("tiles.mapterhorn.com
    unavailable (circuit open)", a player's report on Fedora 44, 2026-10-17). SSL_CERT_FILE (the server inherits
    it) points at the system's bundle, else at certifi's copy in the app."""
    if IS_WIN or os.environ.get("SSL_CERT_FILE"):
        return
    import ssl
    paths = ssl.get_default_verify_paths()
    if (paths.cafile and os.path.isfile(paths.cafile)) or \
            (paths.capath and os.path.isdir(paths.capath) and os.listdir(paths.capath)):
        return
    for f in CA_BUNDLES:
        if os.path.isfile(f):
            os.environ["SSL_CERT_FILE"] = f
            return
    try:
        import certifi
        os.environ["SSL_CERT_FILE"] = certifi.where()
    except ImportError:
        pass


def _out(text):
    try:
        print(text, flush=True)
    except (OSError, ValueError):       # the terminal window already closed
        pass


def say(msg=""):
    """A line of the launcher's own (indented under the title; the user, 2026-10-17: 'easier to read')."""
    _out(f"  {msg}" if msg else "")


def row(label, value):
    """A status line: label in a column, then its value."""
    _out(f"  {label:<14}{value}")


def title(text):
    _out("")
    _out(f"  {text}")
    _out("  " + "-" * max(24, len(text)))


DISCORD = "https://discord.gg/tgf"


def support_notice(multiplayer=False):
    """Where to get help (the BeamMP team, 2026-10-27: players kept asking them about BeamNG.Earth): the Discord once at
    every start; once BeamMP is up, what it means for multiplayer (said once each: the user, 2026-10-27)."""
    if not multiplayer:
        say(t("launcher.support.line1"))
        say(t("launcher.support.line2", url=DISCORD))
        return
    _out("")
    _out("  " + "=" * 78)
    _out("  BeamNG.Earth is not like a normal BeamNG mod: it needs this app running")
    _out("  next to the game. If something is not working in multiplayer, it is almost")
    _out("  certainly a BeamNG.Earth problem, not a BeamMP one: ask on the TGForever")
    _out("  Discord above, and do NOT contact the BeamMP team or open BeamMP support")
    _out("  tickets about it.")
    _out("  BeamNG.Earth servers are in the \"BeamNG.Earth\" tab of BeamMP's server browser.")
    _out("  " + "=" * 78)


def memory_notice(notice=None):
    """A computer with too little memory for the game (8 GB, 4 GB: server/budget.py's lean tiers, memory_notice): said
    at every start, set apart, before anything else happens. It never stops the start. True when shown."""
    import textwrap
    if notice is None:
        try:
            sys.path.insert(0, os.path.join(ROOT, "server"))
            import budget
            notice = budget.memory_notice()
        except Exception:           # (never in the way of a start)
            return False
    if not notice:
        return False
    head, text = notice
    _out("")
    _out("  " + "=" * 78)
    _out(f"  {head}:")
    for line in textwrap.wrap(text, 76):
        _out(f"  {line}")
    _out("  " + "=" * 78)
    return True


def problem(msg, hint=None):
    """Something that stops the start: set apart, with what to do about it."""
    import textwrap
    _out("")
    _out("  " + t("launcher.problem.prefix", message="\n           ".join(textwrap.wrap(msg, 78))))
    if hint:
        for line in textwrap.wrap(hint, 78):
            _out(f"           {line}")
    _out("")


# where the launcher keeps its files and remembered choices (app.json: cacheDir, gameDir), shared with the server's
# settings page (apppaths.py)
data_dir, app_settings, save_app_settings = apppaths.data_dir, apppaths.app_settings, apppaths.save_app_settings


def cache_dir_arg(given, dd=None):
    """The download cache's folder for the server (GitHub #254: "re locate the map files to a different hard drive"):
    --cache-dir PATH is remembered for the next starts, --cache-dir default forgets it. Returns the folder, or None
    (the server's default, .cache/beamng-earth in the home folder). Files already downloaded stay where they were: the
    player moves the folder over (or they are downloaded again)."""
    if given is not None:
        if given.strip().lower() in ("", "default"):
            save_app_settings(dd, cacheDir=None)
            return None
        bad = apppaths.drive_relative_problem(given)
        if bad:                         # (GitHub #895: not the current folder in silence)
            raise OSError(bad)
        path = os.path.abspath(os.path.expanduser(given.strip().strip('"')))
        os.makedirs(path, exist_ok=True)
        save_app_settings(dd, cacheDir=path)
        return path
    path = app_settings(dd).get("cacheDir")
    return path if isinstance(path, str) and path else None


def options_cache(extra, default):
    """(the download cache a server started with options extra uses, whether they say --offline), from earthd's own
    parse of them (server_profile; tq259 round 7 own pass: a scan of their text missed "--cache-d X" and "--off"):
    their --cache-dir in any form earthd takes, home expanded, relative to its folder ROOT, else default. Options earthd
    refuses: (default, True): offline, nothing is fetched for a command that never serves (both supervisors exit on the
    refusal; tq259 round 8, Codex r259j #3)."""
    import overturepick
    parsed = server_profile("", [str(x) for x in extra])
    if parsed.refused is not None or parsed.args.cache_dir is None:
        return overturepick.cache_dir_of([], default, ROOT), parsed.refused is not None or bool(parsed.args.offline)
    return os.path.abspath(os.path.join(ROOT, os.path.expanduser(parsed.args.cache_dir))), bool(parsed.args.offline)


def pick_cache_dir(given, extra, dd=None):
    """The download cache the server will use, without saving anything (cache_dir_arg saves), by the server's own
    rules (options_cache: the --cache-dir earthd's parse of its options takes, relative to its folder ROOT), else
    --cache-dir (given), else the saved folder, else the server's default."""
    default = apppaths.default_cache_dir()
    if given is not None and given.strip().lower() not in ("", "default"):
        default = os.path.abspath(os.path.expanduser(given.strip().strip('"')))
    elif given is None:
        saved = app_settings(dd).get("cacheDir")
        if isinstance(saved, str) and saved:
            default = saved
    return options_cache(extra, default)[0]


def overture_pick(args):
    """The map data's Overture release for this app session (server/overturepick.py), decided once: started now, in a
    thread of its own, while the start goes on; the first server start takes it (waiting overturepick.PICK_S from now
    at most) and every restart gets the same. None when it cannot be made (the server's own default then) or for a
    command earthd refuses (tq259 round 8, Codex r259j #3: "-- --help" started a Pick that fetched the switch file)."""
    try:
        sys.path.insert(0, os.path.join(ROOT, "server"))
        import overturepick
        extra = args.extra[1:] if args.extra[:1] == ["--"] else args.extra
        if server_profile("", RECOMMENDED + list(extra)).refused is not None:
            return None     # (a command earthd refuses or answers with --help never serves: no Pick, nothing fetched)
        return overturepick.Pick(pick_cache_dir(getattr(args, "cache_dir", None), extra),
                                 offline=options_cache(extra, None)[1])     # (earthd's parse: "--off" too)
    except Exception as e:              # (never in the way of a start)
        say(f"(map data release: the build's own: {type(e).__name__}: {e})")
        return None


def clear_cache(given):
    """--clear-cache (GitHub #1081: deleting the cache's many small files took a player very long): the download cache
    the server is about to use (given: its --cache-dir as earthd's own parse of the final argv took it, else the
    default) moved aside at once (cache.clear_all); the server deletes it in the background after it starts. Only while
    no server runs (the caller checked the port). given is resolved by earthd's rules (home expanded, relative to its
    folder ROOT), no longer by a scan of the options' text (tq259 round 7 own pass: "--cache-d X", "--cache-dir=~/c" or a
    relative folder from another cwd cleared another folder than the server's)."""
    path = apppaths.default_cache_dir() if given is None else \
        os.path.abspath(os.path.join(ROOT, os.path.expanduser(given)))
    sys.path.insert(0, os.path.join(ROOT, "server"))
    try:
        import cache as cachemod
        moved = cachemod.clear_all(path)
    except Exception as e:              # (never in the way of a start)
        row(t("launcher.label.downloadCache"), f"not cleared ({type(e).__name__}: {e})")
        return
    row(t("launcher.label.downloadCache"), f"cleared ({len(moved)} folders in {path}; their files are deleted in the background)"
        if moved else f"nothing to clear in {path}")


# --- the server -----------------------------------------------------------------------------------

def taskkill_tree(pid, timeout=10):
    """Windows: stop pid with its process tree (taskkill /T /F), threadless and bounded (tq259 round 16, Codex r259t
    P2-1): one Popen with stdin/stdout/stderr DEVNULL and a wait with a deadline. Not subprocess.run(capture_output=
    True): CPython 3.12 starts a reader thread per PIPE on Windows before it checks the timeout, and run()'s
    communicate() after a timeout has no deadline; on the parent watcher's path either kept the stop from its _exit.
    After the timeout: the taskkill itself is killed and waited for once more (1 s), never without a deadline.
    Returns taskkill's exit code only when it finished on its own within the deadline; None when it was not started
    or timed out, whatever the cleanup then did (round 17, Codex r259w P3-1: the killed taskkill's own code read as
    completion and the caller waited 15 s / 10 s more for a target taskkill never stopped)."""
    try:
        p = subprocess.Popen(["taskkill", "/T", "/F", "/PID", str(pid)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, ValueError):
        return None
    try:
        return p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            p.kill()
            p.wait(timeout=1)               # (reap it; its code is not taskkill's verdict on the target)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return None


def _aside_channel():
    """A way to say the parent watcher's lines that never blocks or starts anything on the watcher's own path (tq259
    round 9, Codex r259n P2 #3; round 6, r259e #1 before it): a queue drained by a thread of its own, started here,
    BEFORE the watcher, so the watcher's stop (killpg / taskkill, the retry's notice) only puts a line on a queue
    (SimpleQueue.put: no lock to wait on, no thread start: a Thread.start waits for the new thread, which a stalled
    process may never schedule, and held the stop from its _exit). A console that blocks holds only the drain; a line
    that cannot be written, or a drain that could not be started, is lost; the stop is not. Returns aside(text);
    aside(None) ends the drain (the watcher's last word)."""
    import queue
    lines = queue.SimpleQueue()

    def drain():
        while True:
            text = lines.get()
            if text is None:
                return
            try:
                print(text, flush=True)
            except Exception:
                pass
    try:
        threading.Thread(target=drain, name="watch-parent-log", daemon=True).start()
    except Exception:               # (no thread to be had: the lines are lost, the stop goes on)
        pass

    def aside(text):
        try:
            lines.put(text)
        except Exception:           # (MemoryError: the line is lost)
            pass
    return aside


def watch_parent(world_server=False):
    """The server's guard: it ends (with its worker processes) when the launcher that started it is gone, e.g. its
    terminal closed (SIGHUP) or it was killed. A server left behind kept the port, so the next start's server could
    not listen and the game talked to the old one (the user's AppImage, 2026-10-16)."""
    try:
        parent = int(os.environ.get("BNGEARTH_PARENT") or 0)
    except ValueError:
        parent = 0
    if parent <= 0:
        return
    import threading
    aside = _aside_channel()        # (made here, before the watcher: it starts no thread of its own, round 9)

    def gone():
        if IS_WIN:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            k32.WaitForSingleObject.restype = wintypes.DWORD
            k32.CloseHandle.argtypes = (wintypes.HANDLE,)
            k32.CloseHandle.restype = wintypes.BOOL
            warned = False
            while True:
                h = k32.OpenProcess(0x00100000, False, parent)  # SYNCHRONIZE
                if not h:
                    error = ctypes.get_last_error()
                    if error == 87:                           # ERROR_INVALID_PARAMETER: PID is gone
                        return True
                else:
                    try:
                        if world_server:
                            result = _srvrestart().wait_parent_or_stop(h)
                            if result == 1:
                                return False  # launcher explicitly requested a stop
                        else:
                            result = k32.WaitForSingleObject(h, 0xFFFFFFFF)
                        if result == 0:                      # WAIT_OBJECT_0: process exited
                            return True
                        error = ctypes.get_last_error()
                    finally:
                        k32.CloseHandle(h)
                # Access denied or a failed wait does not establish that the
                # launcher exited. Retry without killing a possibly live session.
                if not warned:
                    aside(f"[BeamNG.Earth] cannot confirm launcher state (Windows error {error}); retrying")
                    warned = True
                time.sleep(2)
        while os.getppid() == parent:
            time.sleep(2)
        return True

    def run():
        # (the stop first, its line after it: no thread is started and nothing is printed before the group's signal
        # (Linux) or the bounded taskkill (Windows), tq259 round 7, Codex r259f #4 / design review r259g: a
        # Thread.start waits for the new thread, a console can block; the line is put on the aside channel once the
        # kill is sent, and no thread is started on this path at all, round 9, Codex r259n P2 #3)
        parent_gone = gone()
        line = "[BeamNG.Earth] the launcher is gone: the world server stops" if parent_gone else None
        try:            # (whatever the tree's stop raises, _exit below is reached: tq259 round 6 own pass)
            if IS_WIN:
                try:            # (dev's drain only when the launcher ASKED for the stop (gone() False): on its death
                    # the taskkill is first, no thread before it, tq259 round 8, Codex r259j #2: a Thread.start that
                    # stalls skipped the join and the kill)
                    if world_server and not parent_gone:
                        cleanup = threading.Thread(target=_srvrestart().drain_before_kill, args=(10,),
                                                   name="server-stop", daemon=True)
                        cleanup.start()
                        cleanup.join(10)  # the existing forced tree cleanup also works with a hung disk
                except Exception:
                    pass
                try:            # (bounded and threadless: a taskkill that never returns cannot keep _exit away,
                    # its output is not read, round 16)
                    taskkill_tree(os.getpid(), timeout=10)
                except Exception:
                    pass
            else:
                try:
                    os.killpg(os.getpgid(0), signal.SIGTERM)
                except Exception:
                    pass
            if line:
                aside(line)
            aside(None)         # (the drain's end: after the line, nothing more to say)
            time.sleep(10)
        finally:
            os._exit(1)

    threading.Thread(target=run, name="watch-parent", daemon=True).start()


PDEATH_SIG = getattr(signal, "SIGUSR2", None)    # the kernel's word that the launcher died (arm_parent_death)
PR_SET_PDEATHSIG = 1
_PDEATH = {}                # "prev": the signal's handler before arm_parent_death, "mask": the signal mask it inherited
                            # (disarm puts both back)


def _launcher_pid():
    try:
        return int(os.environ.get("BNGEARTH_PARENT") or 0)
    except ValueError:
        return 0


def _set_pdeathsig(sig):
    """prctl(PR_SET_PDEATHSIG, sig) (Linux; 0 disarms); True when the kernel took it."""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        return libc.prctl(PR_SET_PDEATHSIG, int(sig), 0, 0, 0) == 0
    except (OSError, AttributeError, ValueError, TypeError):
        return False


def arm_parent_death():
    """Linux, the packaged server's guard from its first line (run_server, before `import earthd`; tq259 round 4,
    Codex r259c #2): the kernel sends PDEATH_SIG when the launcher dies (prctl PR_SET_PDEATHSIG), with no thread, so
    earthd's one-thread cores' split keeps its precondition and nothing from here to START_GUARD (the import, the
    argument and settings reads, a settings file that blocks on open, the split) can outlive the launcher (dev
    started its watch thread here). The kernel sends it when the launcher's *thread* that started this server ends
    (a restart started from a short-lived thread) as well as when the launcher dies: the handler stops the server only
    when its parent is no longer the launcher (BNGEARTH_PARENT). A launcher already gone when this is armed stops it
    at once. disarm_parent_death at START_GUARD hands over to the watch thread (dev's, which lets the log drain).
    Returns True when armed (False: run_server starts dev's watch thread instead, never no guard).
    The stop is killpg and _exit only (round 5, Codex r259d #2: no print or flush in the death path, a full or
    blocked stdout pipe never holds it). Its limits (residual, tq259 round 6, Codex r259e #1, kept with this guard):
    (1) Python runs the handler between bytecodes of the main thread, so one long native call there before
    START_GUARD (a numpy or earthfast call, a blocking open) delays the stop until it returns; (2) the window before
    this runs (the bootloader and the launcher's own imports) has no guard at all. The player's cost in either: a
    server left behind for that long, holding the port (the next start's port check says so and asks to close it).
    A strict guarantee would need a helper process blocked on a launcher-owned pipe (EOF when the launcher dies), in
    the server's process group, passed through every start and restart, with its own TERM-then-KILL (earthd's TERM
    handler is deferred by the same native call): more than this round could build and prove, so not done. Round 7
    (tq259 round 13) designed it and Codex's design review r259g cut it: the group would be disarmed at the leader's
    reap while workers may live, a reserved group id does not prove the helper can act, the restart has more than one
    owner of self.proc, and a host /bin/sh under the AppImage/Steam runtime is a new dependency. Kept: this guard and
    the watcher, whose stop sends the group's signal before any thread start or print (Windows: taskkill bounded at
    10 s, _exit in finally). Residuals (player cost: a server or worker left behind holding the port, the next start's
    port check asks to close it): the bootloader window before this runs; a native call holding the GIL delays the
    Python watcher indefinitely, also after START_GUARD with the port open; workers that outlive the server; Windows
    taskkill's process creation is outside its timeout, and _exit after a timeout can leave descendants; Windows names
    the launcher by its pid (BNGEARTH_PARENT): a launcher gone before the watcher's first OpenProcess, or during its
    retry after a denied one, whose pid another process took by then, is watched as that process (never stopped)."""
    parent = _launcher_pid()
    if IS_WIN or not sys.platform.startswith("linux") or parent <= 0 or PDEATH_SIG is None:
        return False

    def stop():
        try:
            os.killpg(os.getpgid(0), signal.SIGTERM)    # (its own session: start_server's start_new_session)
        finally:
            os._exit(1)

    def on(signum, frame):
        if os.getppid() != parent:
            stop()
    try:
        _PDEATH["prev"] = signal.signal(PDEATH_SIG, on)
        # (a mask is inherited across fork and exec: a launcher thread with SIGUSR2 blocked would leave it pending;
        # the inherited mask is kept for disarm to put back, so the worker processes inherit what the server did)
        _PDEATH["mask"] = signal.pthread_sigmask(signal.SIG_UNBLOCK, {PDEATH_SIG})
    except (OSError, ValueError, AttributeError):
        _put_back()
        return False
    if not _set_pdeathsig(PDEATH_SIG):     # (the kernel never took it: nothing to turn off)
        _put_back()
        return False
    if os.getppid() != parent:          # (gone before it was armed: the kernel sends nothing for that)
        stop()
    return True


def disarm_parent_death():
    """START_GUARD's hand-over: the watch thread runs now (watch_parent), the kernel's signal is off again, then the
    signal mask the server inherited and the handler before are put back (the worker processes, started after this,
    never inherit the handler). True when all of that held (or nothing was armed). False is an error: when the
    kernel's signal could not be turned off the handler (the launcher check) and the unblocked signal STAY, since the
    default SIGUSR2 action would end the server when a launcher thread ends (round 5, Codex r259d #2)."""
    if "prev" not in _PDEATH:
        return True
    if not _set_pdeathsig(0):
        return False
    return _put_back()


def _put_back():
    """The inherited mask of PDEATH_SIG and its handler before arm_parent_death back; True when both held."""
    if "prev" not in _PDEATH:
        return True
    prev, mask, ok = _PDEATH.pop("prev"), _PDEATH.pop("mask", None), True
    try:
        if mask is not None and PDEATH_SIG in mask:
            signal.pthread_sigmask(signal.SIG_BLOCK, {PDEATH_SIG})
    except (OSError, ValueError, AttributeError):
        ok = False
    try:
        signal.signal(PDEATH_SIG, signal.SIG_DFL if prev is None else prev)
    except (OSError, ValueError, TypeError):
        ok = False
    return ok


def run_server(argv):
    """In this process: server/earthd.py with argv (the --server mode of the packaged app). The guard that ends it
    when its launcher is gone, from its first line: Windows, the parent watch thread before `import earthd`, as dev
    (the split there is the process's mask, whatever its threads); Linux, the kernel's parent-death signal (no thread:
    arm_parent_death), then by earthd.main right after its cores' split (START_GUARD) the watch thread, which the
    split wants after it (tq259: cpupin.start_split puts the split on the whole process while it has one thread).
    The guard is first, before the CA discovery too (round 5, Codex r259d #2); a Linux signal that cannot be armed is
    dev's watch thread at once (the split is then dev's one class: two threads), never no guard."""
    armed = False
    if IS_WIN:
        watch_parent(world_server=True)
    else:
        try:
            armed = arm_parent_death()
        except Exception:               # (a surprise arming is not armed: the watch thread, never a server unguarded)
            armed = False
        if not armed:
            watch_parent(world_server=True)
    ensure_ca_certs()
    sys.path.insert(0, os.path.join(ROOT, "server"))
    import earthd
    if armed:
        def guard():
            watch_parent(world_server=True)
            if not disarm_parent_death():
                print("[BeamNG.Earth] the parent-death signal could not be turned off: its launcher check stays",
                      flush=True)
        earthd.START_GUARD = guard
    sys.argv = ["earthd"] + argv
    earthd.main()


def run_addon(argv):
    """--run-addon FILE ARGS: a companion add-on's Python file run with this app's own Python (addonrun.py: the packaged
    app has no other), ended when the server that started it ends (BNGEARTH_PARENT: watch_parent)."""
    watch_parent()
    import runpy
    script = argv[0]
    sys.argv = [script] + list(argv[1:])
    sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
    runpy.run_path(script, run_name="__main__")


def telemetry_on():
    """Anonymous usage reports (server/telemetry.py): on for players unless BNE_TELEMETRY=off; never under CI or a test
    run (the first night's 'players' were mostly the release workflow's Windows test servers: each a new install)."""
    if os.environ.get("CI") or "unittest" in sys.modules:
        return False
    return os.environ.get("BNE_TELEMETRY", "on").lower() not in ("off", "0", "false", "no")


SNAPSHOT_ENV = "BNGEARTH_SETTINGS_SNAPSHOT"     # (cpupin.SNAPSHOT_ENV, for when cpupin cannot load: a test keeps them one)
class _Refused(Exception):
    """earthd's parser refusing a command, or answering its --help: (text, exit status) as earthd would print them."""


def _probe_class():
    """earthargs.build_parser's parser class for a supervisor: what earthd would print and exit with is raised."""
    class Probe(argparse.ArgumentParser):
        def error(self, message):
            raise _Refused(f"{self.format_usage()}{self.prog}: error: {message}\n", 2)

        def exit(self, status=0, message=None):
            raise _Refused(message or "", status)

        def print_help(self, file=None):
            raise _Refused(self.format_help(), 0)
    return Probe


class ServerArgs(tuple):
    """server_profile's result: user_dir (the supervisor's own --user-dir token: its folder joined to its cwd, the
    components kept), profile (the folder the server serves, absolute, components kept; None when refused), args
    (earthd's parsed options, cache_dir and telemetry None when not given; None when refused), refused (the text earthd
    would print instead of serving: its error, its --help, or a Windows folder no start can name; else None) and
    status (the exit status that goes with it)."""
    __slots__ = ()
    user_dir = property(lambda s: s[0])
    profile = property(lambda s: s[1])
    args = property(lambda s: s[2])
    refused = property(lambda s: s[3])
    status = property(lambda s: s[4])


def server_profile(user_dir, options, root=None):
    """ServerArgs of the command ["--user-dir", <user_dir>] + options (RECOMMENDED, the player's forwarded options and
    the appended ones: the final argv after the supervisor's folder), parsed with earthd's own option table
    (earthargs.build_parser; tq259 round 7, design review r259g F5): the player's options are never rewritten, the
    folder served is the one earthd's argparse takes (the last --user-dir in any form it accepts, none after a "--"),
    and a command earthd refuses or answers with --help is refused here, so no supervisor reads or prepares a folder
    for a server that never serves it. A relative folder among the player's options is the child's (it runs in ROOT;
    before round 7 it was the supervisor's cwd's, rewritten); the supervisor's own folder is joined to its cwd. No
    abspath/normpath: "/bin/.." is the folder the kernel opens through the link (/usr), not "/". On Windows a folder
    relative to a drive's own current folder ("D:profile") is refused (the supervisor and the server could resolve it
    differently); UNC and "\\\\?\\" paths are kept as given."""
    server = os.path.join(ROOT, "server")
    if server not in sys.path:
        sys.path.insert(0, server)
    import earthargs
    import functools
    own = os.path.join(os.getcwd(), user_dir) if user_dir else user_dir
    ap = earthargs.build_parser(earthargs.LIGHT, parser_class=functools.partial(_probe_class(), prog="earthd"))
    ap.set_defaults(cache_dir=None, telemetry=None)     # (given or not: the supervisors' decisions on them)
    try:
        args = ap.parse_args(["--user-dir", own] + [str(x) for x in options])
        try:                    # (earthd.run's own refusals, before it fetches anything: the same text and status)
            bad = apppaths.drive_relative_problem(args.cache_dir) if args.cache_dir is not None else None
        except Exception:
            bad = None
        if bad:
            ap.error(f"--cache-dir: {bad}")
        lay = earthargs.layout_problem(args, earthargs.LIGHT)
        if lay:
            ap.error(lay)
    except _Refused as e:
        return ServerArgs((own, None, None, e.args[0], e.args[1]))
    except Exception as e:      # (a converter failing otherwise: earthd's start would end in the same exception)
        return ServerArgs((own, None, None, f"earthd: error: {type(e).__name__}: {e}\n", 1))
    served = args.user_dir
    if IS_WIN:      # (the raw tokens, before any join, on any drive: tq259 round 8, Codex r259j #5: the old check of
        import ntpath   # the joined folder passed "C:profile" when ROOT was on C:, the join having made it absolute)
        for raw in (user_dir, served):
            if raw and ntpath.splitdrive(raw)[0] and not ntpath.isabs(raw):
                return ServerArgs((own, None, None, f"earthd: error: --user-dir {raw}: a folder relative to "
                                   "a drive's current folder; give the full path\n", 2))
    if served:
        served = os.path.join(ROOT if root is None else root, served)
    return ServerArgs((own, served, args, None, None))


def reports_on(parsed, env=None):
    """Whether a server started with these parsed options (ServerArgs.args) in env (default server_base_env(): the
    child's base) sends usage reports at all: earthd's own rule, earthargs.reports_allowed (--telemetry on, not
    --offline, no CI, BNE_TELEMETRY not off; tq259 round 8, Codex r259j #8: CI and BNE_TELEMETRY were left out); the
    welcome page's choice still gates every report (telemetry.choices). The startup lines say this (tq259 round 7 own
    pass: a player's "--telemetry off" was shown as on)."""
    if parsed is None:
        return False
    import earthargs        # (server/ is on the path: parsed came from server_profile)
    return earthargs.reports_allowed(getattr(parsed, "telemetry", None), getattr(parsed, "offline", False),
                                     server_base_env() if env is None else env)


def server_options(user_dir, extra, telemetry=None):
    """(ServerArgs, options): the server's options after its --user-dir for this start (RECOMMENDED, then the
    player's extra, then "--telemetry on" when telemetry (default telemetry_on()) and the parsed options neither
    say --offline nor give --telemetry), and the ServerArgs of that final argv."""
    options = RECOMMENDED + list(extra)
    first = server_profile(user_dir, options)
    if first.refused is not None:
        return first, options
    if (telemetry_on() if telemetry is None else telemetry) and not first.args.offline and first.args.telemetry is None:
        options = options + ["--telemetry", "on"]
        return server_profile(user_dir, options), options
    return first, options


def served_folder(user_dir, extra):
    """The folder a server started with these options serves (server_options' profile; None when earthd refuses)."""
    return server_options(user_dir, extra)[0].profile


def start_settings(user_dir):
    """(settings, ok, text): the settings file read once for a server start (experimental.read_settings: {} when absent or
    unreadable), the one dict the ground grid, the Experimental switches, the Ground's source and the restart page's
    start view are all applied from (tq259: a file saved between two reads gave a server env and a START_ENV of
    different files). The dict is {} also when the reader cannot be loaded or raises (round 4, Codex r259c #3: None
    let each helper read for itself, a newer file); ok is False then, only for the log line (start_server): the
    restart page's START_ENV is of the same {} (what the server got; the cliff workers read it, not the file).
    The server gets this same dict (cpupin.SNAPSHOT_ENV, start_server) and reads no file of its own (round 5, Codex
    r259d #3); a dict too large for that variable is {} here too, so the start keeps one view. text is that
    variable's value, the one serialization the dict was checked with: start_server publishes it as it is, never a
    second serialization that could fail where this one did not (round 17, Codex r259w P3-4: the 2 m grid applied and
    "{}" published, so Performance cores became Auto)."""
    try:
        here = os.path.join(ROOT, "server")
        if here not in sys.path:
            sys.path.insert(0, here)
        import experimental
        import cpupin
        d = experimental.read_settings(user_dir)
        if not isinstance(d, dict):
            return {}, False, "{}"
        text, fits = cpupin.snapshot_text(d)
        return (d, True, text) if fits else ({}, False, "{}")
    except Exception:
        return {}, False, "{}"


def ground_square_setting(user_dir, settings=None):
    """The terrain block's square the player's settings page chose (cpupin.player_settings' ground_square: "2" for
    the lighter ground of the Low and Medium presets), or None (1 m, the server's default). Read at every server start:
    a change on the page holds from the next one (the block size is fixed for a server's run)."""
    try:
        here = os.path.join(ROOT, "server")
        if here not in sys.path:
            sys.path.insert(0, here)
        import cpupin
        return cpupin.player_settings(user_dir, d=settings).get("ground_square")
    except Exception:           # (an unreadable file: the default)
        return None


def experimental_env(user_dir, env, settings=None):
    """The settings page's Experimental switches (server/experimental.py: the BNE_* build switches the player turned
    on) into env, the server's environment, before it starts: its modules read them at import, in every process alike.
    A switch that is off adds nothing (the cache keys and the shared archives stay the defaults'); a default-on switch
    (experimental.DEFAULT_ON) adds its on-values unless the file says off; one set by hand stays. Read at every server start: a change on the page holds from the next one. Returns the ids turned on."""
    try:
        here = os.path.join(ROOT, "server")
        if here not in sys.path:
            sys.path.insert(0, here)
        import experimental
        ids = experimental.apply(env, user_dir, d=settings)
    except Exception as e:      # (an unreadable file: the defaults, the default-on switches too)
        say(t("launcher.settings.experimentsDefault", detail=f"{type(e).__name__}: {e}"))
        try:
            import experimental
            experimental.apply_defaults(env)
            return [sid for sid in experimental.chosen({}) if experimental.env_effective(env, sid)]   # (in force only)
        except Exception as e2:     # (experimental itself not importable: nothing can apply them)
            say(t("launcher.settings.experimentsOff", detail=f"{type(e2).__name__}: {e2}"))
            return []
    if ids:
        say("Experimental features on (the settings page): " + ", ".join(ids))
    return ids


def ground_source_env(user_dir, env, settings=None):
    """The settings page's Ground (srvrestart.apply_ground_source): "Aerial photos" puts BNE_GEN_GROUND=off into env,
    the server's environment, before it starts; the generated ground (the default) adds nothing. A variable set by
    hand stays. Read at every server start."""
    try:
        import experimental         # (experimental_env put the server folder on the path)
        _srvrestart().apply_ground_source(env, experimental.read_settings(user_dir) if settings is None else settings)
    except Exception as e:          # (an unreadable file: the default, the generated ground, unless set by hand)
        off = (env.get("BNE_GEN_GROUND") or "on").strip().lower() in ("off", "0", "no", "false")
        key = "launcher.settings.groundPhotosFallback" if off else "launcher.settings.groundGeneratedFallback"
        say(t(key, detail=f"{type(e).__name__}: {e}"))
        return
    if env.get("BNE_GEN_GROUND"):
        say(f"Ground: BNE_GEN_GROUND={env['BNE_GEN_GROUND']}")


def _srvrestart():
    here = os.path.join(ROOT, "server")
    if here not in sys.path:
        sys.path.insert(0, here)
    import srvrestart
    return srvrestart


def restart_env(user_dir, env, times=(), settings=None):
    """The server's environment (its settings applied) marked as one this launcher starts again when it asks
    (srvrestart.ENV: the settings page's "Restart world server"), with what was applied here (srvrestart.START_ENV:
    the page shows the button when one differs from the player's settings; the ones set by hand in this launcher's own
    environment are left out) and the restarts so far (times: the server refuses one this launcher would not honour)."""
    try:
        import experimental         # (experimental_env put the server folder on the path)
        _srvrestart().supervisor_env(env, experimental.read_settings(user_dir) if settings is None else settings,
                                     base_env=server_base_env(), times=times)   # (BNGE_SERVER_ENV's hand-set
        # names too: one base for every decision, tq259 round 8, Codex r259j #6/#7)
    except Exception as e:          # (no button then; the server runs as before)
        clear_restart_marks(env)
        say(f"(the restart button is off: {type(e).__name__}: {e})")


RESTART_MARKS = ("BNGEARTH_RESTARTABLE", "BNGEARTH_START_SETTINGS", "BNGEARTH_RESTART_TIMES")   # (srvrestart's)


def clear_restart_marks(env):
    """No restart marks in env (srvrestart.ENV, START_ENV, TIMES_ENV): a failed publication leaves none, inherited or
    partial, so the server is plainly not restartable (tq259 round 7, design review r259g F1)."""
    for k in RESTART_MARKS:
        env.pop(k, None)


class RestartingServer:
    """The world server's process, started again (start(): start_server with the same arguments, the settings read
    anew) when it exits asking for it: srvrestart.EXIT_CODE, the settings page's "Restart world server" (2026-11-15),
    at most srvrestart.MAX_RESTARTS in WINDOW_S. Any other exit (a crash, a stop) is the server's end, as before.
    poll / wait / pid / kill / returncode as the process's (wait_for_game, server_up, stop_server use it so)."""

    def __init__(self, start, port=SERVER_PORT, log_path=None, limiter=None):
        self.start, self.port, self.log_path = start, port, log_path
        self.limiter = limiter or _srvrestart().Limiter()   # (start() hands its times to the server: TIMES_ENV)
        self.stopping = False           # (stop_server: an exit now is the end, never restarted)
        self.restarts = 0
        self._claim = threading.RLock()     # (one decision per generation's exit, whoever observes it: _again)
        self._ended = None                  # (the generation whose exit was decided as the end)
        self.proc = start()

    @property
    def pid(self):
        return self.proc.pid

    @property
    def returncode(self):
        return self.proc.returncode

    def kill(self):
        return self.proc.kill()

    def poll(self):
        proc = self.proc
        code = proc.poll()
        if code is None or self._again(code, proc, block=False):
            return None
        return code

    def wait(self, timeout=None):
        while True:
            proc = self.proc
            code = proc.wait(timeout)
            if not self._again(code, proc):
                return code

    def _again(self, code, proc=None, block=True):
        """The server generation proc (default the published one) exited with code: started again when it asked
        (True), else False. Decided once per generation, under the claim lock, by the first observer (poll or wait on
        any thread, tq259 round 9, Codex r259n P3 #4: two observers of one exit both started a server, the second
        published over the first, which then ran unowned): a later observer of the same generation gets the decision
        (True: its successor is published; False: the end), never a second start or notice. block=False (poll): while
        another thread decides it (the port wait PORT_FREE_S, the whole start_server) True at once, a server not
        ended yet: the game loop's or wait_server_ready's poll never waits for another observer's restart (own pass)."""
        proc = self.proc if proc is None else proc
        if not self._claim.acquire(blocking=block):
            return True
        try:
            if self.proc is not proc:       # (another observer restarted this generation: its successor runs)
                return True
            if self._ended is proc:         # (another observer decided it is the end)
                return False
            again = self._restart(code)
            if not again:
                self._ended = self.proc     # (the end of this generation, or of a successor stopped as published)
            return again
        finally:
            self._claim.release()

    def _restart(self, code):
        sr = _srvrestart()
        if self.stopping or not sr.wants_restart(code):
            return False
        if not self.limiter.allow(time.time()):     # (the server refuses requests past it: srvrestart.budget_refusal)
            problem(f"The world server exited asking to restart more than {sr.MAX_RESTARTS} times in "
                    f"{sr.WINDOW_S / 60:g} minutes; it stays stopped.", "Close the game, then start BeamNG.Earth again.")
            return False
        self.restarts += 1
        row(t("launcher.label.worldServer"), "restarting (asked from the game's settings page): the settings are read again")
        self._clear_leftovers()
        deadline = time.monotonic() + PORT_FREE_S
        while server_port_busy(self.port) and time.monotonic() < deadline:
            time.sleep(0.25)
        self.proc = self.start()
        if self.stopping:           # (stop_server ran during the start, on the old proc: this one is stopped too,
            stop_server(self.proc)  # never left running unowned, tq259 round 8, Codex r259j #1)
            return False
        if self.log_path:
            threading.Thread(target=self._follow, args=(self.proc,), name="server-restart", daemon=True).start()
        return True

    def _clear_leftovers(self):
        """Linux: anything left of the old server's process group (its workers end with it, srvrestart.finish; this is
        only for one that did not) killed before the new server takes the port. Windows: the old server stopped its
        workers itself (a process id there may already be another program's)."""
        # Linux: no sweep (tq259 round 7, design review r259g F4): this runs after the old server was reaped, when its
        # pid no longer names its group for sure (a group whose members all ended frees the number, and a new session
        # leader can take it), so a killpg could reach another program's group. The old server's workers end with it
        # (srvrestart.finish, their PDEATHSIG/parent watch); a worker that did not is the documented residual: the
        # restart waits PORT_FREE_S for the port, as before.
        return

    def _follow(self, proc):
        if wait_server_ready(proc, self.log_path, self.port):
            row(t("launcher.label.worldServer"), t("launcher.server.runningAgain"))
        elif proc.poll() is None or not _srvrestart().wants_restart(proc.poll()):
            problem("the restarted world server did not start listening.",
                    server_start_diagnostic(proc, self.log_path) + f"\nFull startup log: {self.log_path}")


PORT_FREE_S = 20.0      # s a restart waits for the old server's port to be free


def restart_extra(own, first):
    """A restarted server's options: the player's own (own) with the download cache folder as saved now (the settings
    page's "Change...": "next start"), as a new start would take it; first (the first start's) when the player gave
    --cache-dir themselves (in any form earthd's parse takes: "--cache-d X", "--cache=X"; a scan of the text missed
    them, tq259 round 8 own pass), the options are refused, or the saved folder cannot be read."""
    parsed = server_profile("", [str(x) for x in own])
    if parsed.refused is not None or parsed.args.cache_dir is not None:
        return first
    try:
        cache = cache_dir_arg(None)
    except OSError:
        return first
    return (["--cache-dir", cache] if cache else []) + list(own)


PREP_OFFLINE_ENV = "BNGEARTH_PREP_OFFLINE"   # (clifftextures.OFFLINE_ENV: the cliff preparation of an --offline server)


def server_base_env():
    """The world server's base environment: this process's, canonical (childenv), with the developer's BNGE_SERVER_ENV
    items over it. start_server builds the child's env in this order (its own writes between); the installer's cliff
    choice (install.freeze_cliff_choice) and the Telemetry line take this same base, so a BNE_CLIFFS or BNE_TELEMETRY
    set in BNGE_SERVER_ENV is seen by every decision as by the child (tq259 round 8, Codex r259j #6)."""
    server = os.path.join(ROOT, "server")
    if server not in sys.path:
        sys.path.insert(0, server)
    import childenv
    return childenv.overlay(childenv.canonical(os.environ), os.environ.get("BNGE_SERVER_ENV", ""))


def install_env(user_dir, settings, served):
    """The mod's texture plan's environment (install.install_mod): the server's base (server_base_env) with this
    start's cliff choice frozen from settings, and PREP_OFFLINE_ENV when the server is started --offline (served:
    earthd's parse of the final argv), so the 4K texture resolver fetches nothing then (tq259 round 8, Codex r259j #4c
    #6)."""
    import install
    env = install.freeze_cliff_choice(user_dir, settings, env=server_base_env())
    if served.args is not None and served.args.offline:
        env = dict(env, **{PREP_OFFLINE_ENV: "1"})
    return env


def first_start(user_dir, served):
    """The first server generation's one settings read and its one cliff freeze (tq259 round 16, Codex r259t P3-3):
    ((settings, ok, text, the frozen CHOICES_ENV value or None), the mod's texture plan environment (install_env);
    text: start_settings' one serialization of settings). The
    first start_server takes this read and this choice for its preparation and its child, so the plan, the preparation
    and the server cannot disagree when one of two freezes failed (read before install_mod: round 7, r259g F2)."""
    import cliffsettings
    settings, ok, text = start_settings(served.profile)
    env = install_env(user_dir, settings, served)
    return (settings, ok, text, env.get(cliffsettings.CHOICES_ENV)), env


def start_server(user_dir, extra, log_path, game_running=None, restart_times=(), overture_release=None, read=None):
    # (the folder the server serves, its forwarded --user-dir included, once for all below: tq259 round 6; the game's
    # files, the cliff preparation's, stay in the launcher's folder, where install_mod put the mod: own pass)
    mod_dir = user_dir
    parsed, options = server_options(user_dir, extra)
    if parsed.refused is not None:      # (main refused it before anything started: a restart's options are the same)
        raise RuntimeError("the world server's options are refused: " + parsed.refused.strip())
    user_dir = parsed.profile
    cmd = [sys.executable] + ([] if FROZEN else [os.path.abspath(__file__)])
    cmd += ["--server", "--user-dir", parsed.user_dir] + options
    import childenv     # (canonical from the first lookup: one key per case-folded name on Windows, tq259 round 7)
    env = childenv.canonical(os.environ)
    if sys.platform.startswith("linux"):    # (gamescope's WSI layer aborted the server's GPU kernels: earthd.main)
        env.setdefault("DISABLE_GAMESCOPE_WSI", "1")
    try:            # (the game's own files: an add-on mod replacing one needs a restart, addonrun.mod_code)
        gd = game_install_dir()
        if gd:
            env["BNGEARTH_GAME_DIR"] = str(gd)
    except Exception:
        pass
    if game_running is not None:    # (whether a game ran before this start: earthd.game_running, its earlier sessions)
        env["BNGEARTH_GAME_AT_START"] = "1" if game_running else "0"
    # (one read of the settings file for all below, tq259; read: the first start's, made before install_mod so the
    # mod's texture plan had the same cliff choice, round 7 design review r259g F2)
    settings, settings_ok, *more = start_settings(user_dir) if read is None else read
    snapshot = more[0] if more else None        # (start_settings' one serialization of settings: published as it is)
    frozen = more[1] if len(more) > 1 else None     # (first_start's cliff choice: the first generation's one freeze)
    if snapshot is None:        # (a read given without its text: serialized here, once, before anything is applied;
        try:                    # a failure or a dict too large is the {} applied and published, round 17, r259w P3-4)
            import cpupin
            snapshot, fits = cpupin.snapshot_text(settings)
        except Exception:
            snapshot, fits = "{}", False
        if not fits:
            settings, settings_ok, snapshot = {}, False, "{}"
    if not env.get("BNGE_GROUND_SQUARE"):   # the settings page's ground grid (the Low / Medium presets: 2 m, GitHub #943)
        sq = ground_square_setting(user_dir, settings)
        if sq:
            env["BNGE_GROUND_SQUARE"] = sq
    experimental_env(user_dir, env, settings)   # the settings page's Experimental switches (server/experimental.py)
    ground_source_env(user_dir, env, settings)  # ... its Ground: the aerial photos' BNE_GEN_GROUND=off (srvrestart.py)
    # (dev: BNGE_SERVER_ENV="LD_PRELOAD=/usr/lib/libjemalloc.so MALLOC_CONF=prof:true": variables for the server
    # alone, not the game, e.g. a heap profiler)
    # (through childenv: on Windows a case variant, "bngearth_parent=", is the same name and becomes the upper-case
    # key, so the writes below and the cliff preparation's reads see what the child will: tq259 round 7, r259f #1)
    childenv.overlay(env, os.environ.get("BNGE_SERVER_ENV", ""))
    # the launcher's own variables after that overlay, which cannot replace them (tq259 round 6, Codex r259e #4: an
    # empty BNGEARTH_PARENT turned both parent guards off, a snapshot of its own made the server's a second view)
    childenv.put(env, "BNGEARTH_PARENT", str(os.getpid()))     # the server ends when this launcher does (watch_parent)
    # (the server applies the same read: cpupin.start_snapshot; {} of a failed read passed as well; the text the
    # dict was checked with, not a second serialization: round 17, Codex r259w P3-4)
    childenv.put(env, SNAPSHOT_ENV, snapshot)
    # ... and its "Restart world server" (server/srvrestart.py; RestartingServer), from what is applied now
    if not settings_ok:
        say(t("launcher.settings.unreadable"))
    restart_env(user_dir, env, restart_times, settings)
    try:            # (the cliff choice of the same read, frozen for the preparation below and the server: tq259 round 6;
        # the first generation's from first_start, frozen once with the mod's texture plan: round 16, r259t P3-3)
        import cliffsettings
        if frozen is not None:
            childenv.put(env, cliffsettings.CHOICES_ENV, frozen)
        else:
            env = cliffsettings.frozen_env(env, settings)
    except Exception:           # (the defaults published, as install.freeze_cliff_choice: no consumer falls through
        # to an inherited choice, CHOICES_ENV or START_ENV's values; put: the canonical key, ASCII fold only, tq259
        # round 9, Codex r259n P3 #6)
        childenv.put(env, "BNGEARTH_CLIFF_CHOICES", "{}")
    env = childenv.canonical(env)       # (the spawn boundary: the preparation reads what the child will see)
    # Prepare with the actual child environment, including server-only flags,
    # before its workers can stream. Cached maps also cover --keep-mod/restarts.
    import cliffstock
    if env.get("BNE_CLIFFS", "off").strip().lower() in {"1", "on", "true"}:
        given = parsed.args.cache_dir       # (earthd's parse of the final argv: "--cache-d X" too, round 7 F5; one
        # token: a value that starts with "-" ("--cache-dir=--maps") stays the value, round 9, Codex r259n P2 #1)
        childenv.put(env, "BNGE_CACHE_DIR", pick_cache_dir(None, [] if given is None else [f"--cache-dir={given}"]))
        if parsed.args.offline:     # (the preparation fetches nothing for an --offline server: tq259 round 8, #4c)
            childenv.put(env, PREP_OFFLINE_ENV, "1")
    cliffstock.prepare_enabled(game_install_dir, mod_dir, env=env, diagnostic=lambda text: row(t("launcher.label.cliffs"), text))
    env.pop(PREP_OFFLINE_ENV, None)     # (the preparation's alone, never the child's; canonical: upper-case)
    if overture_release:        # the session's map data release (overture_pick: the same for every start of it)
        childenv.put(env, "BNGE_OVERTURE_RELEASE", overture_release)
    kw = {"cwd": ROOT, "env": env}
    if IS_WIN:
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True          # its worker processes with it: stopped as one group
    # its full log to a file; the console shows only its warnings and errors (echo_server_log): the INFO lines
    # buried the launcher's own (the user, 2026-10-17: 'easier to read')
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    keep_previous_log(log_path)
    # (once Popen returns, this returns the child's handle: nothing after the spawn raises out of here, so the first
    # launch's cleanup and a restart's publication own the child; the console echo is best-effort, tq259 round 17,
    # Codex r259w P3-2: a follower's failed Thread.start left a new server unowned, the restart on the old pid)
    out = open(log_path, "w", encoding="utf-8")
    try:
        kw.update(stdout=out, stderr=subprocess.STDOUT)
        proc = ServerProc(subprocess.Popen(cmd, **kw))     # (its reaps and group signals under one lock)
    finally:
        try:
            out.close()         # (the child has its own handle of the log)
        except OSError:
            pass
    try:
        threading.Thread(target=echo_server_log, args=(log_path, proc), daemon=True).start()
    except Exception as e:      # (RuntimeError "can't start new thread", MemoryError: the log file still has it all)
        try:
            row(t("launcher.label.worldServer"), t("launcher.server.warningsNotShown", reason=type(e).__name__, path=log_path))
        except Exception:
            pass
    return proc


ECHO_LEVELS = (" WARNING ", " ERROR ", " CRITICAL ")


def echo_lines(lines, state):
    """The lines of the server's log the console shows: warnings, errors and tracebacks (with their lines up to
    the next log record), and 'Game connected' once. state: a dict kept between calls. Pure but for state."""
    out = []
    for line in lines:
        line = line.rstrip("\n")
        record = line[:4].isdigit() and line[4:5] == "-"        # '2026-10-17 07:04:50,488 INFO earthd: ...'
        if record or line.startswith("earthd listening"):
            state["tb"] = False
        if line.startswith("Traceback"):
            state["tb"] = True
        if "client connected" in line and not state.get("connected"):
            state["connected"] = True
            out.append("  Game          connected to the world server")
        elif state.get("tb") or (record and any(k in line for k in ECHO_LEVELS)):
            out.append("  server: " + (line[11:] if record else line))
    return out


def keep_previous_log(path, keep=2):
    """The last runs' logs as server.log.1 .. .<keep> (GitHub #687: a crashed session's log, with Python's fatal error
    dump, was overwritten by the next start before the player could attach it)."""
    try:
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            return
        for i in range(keep, 1, -1):
            older = f"{path}.{i - 1}"
            if os.path.isfile(older):
                os.replace(older, f"{path}.{i}")
        os.replace(path, path + ".1")
    except OSError:
        pass                    # (still open somewhere on Windows: overwritten as before)


def echo_server_log(path, proc):
    state = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            while True:
                lines = f.readlines()
                for text in echo_lines(lines, state):
                    _out(text)
                if not lines:
                    if proc.poll() is not None:
                        return
                    time.sleep(0.5)
    except OSError:
        pass


def server_port_busy(port=SERVER_PORT):
    """Something already listens on the world server's port (a server still running from an earlier start)."""
    import socket
    if IS_WIN:              # (the system's TCP table: a refused connection costs Windows ~1 s, bmplaunch.listening)
        import bmplaunch
        seen = bmplaunch.windows_listening(port)
        if seen is not None:
            return seen
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _startup_tail(log_path):
    """A bounded, complete-line tail: startup failures can produce very large tracebacks/logs."""
    try:
        with open(log_path, "rb") as stream:
            stream.seek(0, os.SEEK_END)
            start = max(0, stream.tell() - 65536)
            stream.seek(start)
            tail = stream.read(65536)
        return tail.partition(b"\n")[2] if start else tail
    except OSError:
        return b""


def _startup_phase(tail):
    phase = None
    for line in tail.decode("utf-8", errors="replace").splitlines():
        if " INFO earthd: startup: " in line:
            phase = line.split(" INFO earthd: startup: ", 1)[1][:180]
    return phase


def server_start_diagnostic(proc, log_path):
    """Describe exit versus deadline and the last known step/error, without dumping the whole log."""
    import re
    tail = _startup_tail(log_path)
    code = proc.poll()
    text = (f"The companion stopped before it was ready (exit code {code})." if code is not None else
            "The companion is still running but did not become ready before the startup deadline.")
    phase = _startup_phase(tail)
    if phase:
        text += " Last startup step: " + phase + "."
    error = None
    for line in tail.decode("utf-8", errors="replace").splitlines():
        if " ERROR " in line or " CRITICAL " in line or re.match(r"^[\w.]+(?:Error|Exception):", line):
            error = line.split(": ", 1)[-1] if " ERROR " in line or " CRITICAL " in line else line
    if error:
        error = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", error)[:400]
        text += " Last error: " + error
    return text


def wait_server_ready(proc, log_path, port=SERVER_PORT, timeout=SERVER_START_S):
    """Read the owned child's post-bind marker from its freshly truncated startup log.

    Do not connect to the game protocol just to test readiness: that creates a fake game session.
    Only the last 64 KiB are read each poll, even when startup produced a large log.
    """
    marker = b"earthd listening on 127.0.0.1:"
    deadline = time.monotonic() + timeout
    last_phase = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            tail = _startup_tail(log_path)
            phase = _startup_phase(tail)
            if phase and phase != last_phase:
                row(t("launcher.label.worldServer"), phase)
                last_phase = phase
            for line in tail.splitlines():
                if not line.startswith(marker):
                    continue
                number, separator, _ = line[len(marker):].partition(b" ")
                if separator and number.isdigit() and 0 < int(number) < 65536:
                    if port == 0 or int(number) == port:
                        return proc.poll() is None
        except OSError:
            pass
        time.sleep(0.25)
    return False


# The game is started before the world server is waited for (run): BNGE_GAME_FIRST=off waits for the server first, as
# before 2026-11-12
GAME_FIRST = os.environ.get("BNGE_GAME_FIRST", "on").lower() not in ("off", "0", "false", "no")


def server_up(server, log_path, port, game_started):
    """The world server's start followed (wait_server_ready's steps); one that does not come up stops this start with
    what went wrong (SystemExit)."""
    if wait_server_ready(server, log_path, port):
        row(t("launcher.label.worldServer"), t("launcher.server.running"))
        return
    problem("the world server did not start listening; " + (
        "close the game, then start BeamNG.Earth again." if game_started else "the game was not started."),
        server_start_diagnostic(server, log_path) + f"\nFull startup log: {log_path}")
    raise SystemExit(1)


class ServerProc:
    """The world server's Popen behind a reap lock the launcher owns (tq259 round 8 own pass, Codex r259j #1): every
    reap of the server (poll, wait: echo_server_log, wait_server_ready, RestartingServer._follow, stop_server, the run
    loop) goes through this handle and takes the lock, and signal_group decides "unreaped" and sends under it, so no
    thread can reap in between; an unreaped server, even a zombie, keeps its pid and group number. Nothing holds the
    lock across a blocking waitpid: wait() polls. The raw Popen is never handed out (start_server returns this), so
    CPython's private Popen._waitpid_lock is not relied on and any Python gives the same guarantee."""

    WAIT_STEP_S = 0.05

    def __init__(self, popen):
        self._p = popen
        self._reap_lock = threading.Lock()

    @property
    def pid(self):
        return self._p.pid

    @property
    def returncode(self):
        return self._p.returncode

    @property
    def args(self):
        return self._p.args

    def poll(self):
        with self._reap_lock:
            return self._p.poll()

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            code = self.poll()
            if code is not None:
                return code
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(self._p.args, timeout)
            time.sleep(self.WAIT_STEP_S)

    def kill(self):
        with self._reap_lock:
            if self._p.poll() is None:
                self._p.kill()

    def signal_group(self, sig):
        """Linux: sig to the server's process group only while it is unreaped (decided and sent under the reap
        lock). True when sent."""
        with self._reap_lock:
            if self._p.poll() is not None:
                return False
            os.killpg(self._p.pid, sig)
            return True


def signal_group(proc, sig):
    """Linux: sig to the server's process group (proc.pid, its session leader) only while proc is unreaped. A
    ServerProc (every server start_server makes) decides and sends under its own reap lock; anything else (a test
    double) is poll-then-signal. True when sent."""
    if isinstance(proc, ServerProc):
        return proc.signal_group(sig)
    if proc.poll() is not None:
        return False
    os.killpg(proc.pid, sig)
    return True


def wait_server(server):
    """Until the server (a RestartingServer: its restarts included) has ended, by polling (ServerProc.wait polls too:
    nothing holds its reap lock across a blocking waitpid, which would hold off stop_server's signal)."""
    while server.poll() is None:
        time.sleep(0.5)


def stop_server(proc):
    if isinstance(proc, RestartingServer):
        proc.stopping = True                    # (its exit now is the end: never started again; a restart starting
        proc = proc.proc                        # now stops its new server itself: RestartingServer._again)
    if proc is None or proc.poll() is not None:
        return
    row(t("launcher.label.worldServer"), t("launcher.server.stopping"))
    try:
        if IS_WIN:
            if _srvrestart().request_stop(proc.pid):
                try:
                    proc.wait(15)  # server and workers drain their log listeners
                    return
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if taskkill_tree(proc.pid, timeout=10) is None:  # (not started or timed out: the kill below, as before)
                raise subprocess.TimeoutExpired("taskkill", 10)
        else:
            signal_group(proc, signal.SIGTERM)  # (only while unreaped: a follower may reap it meanwhile, round 8)
        proc.wait(15)
    except (OSError, subprocess.TimeoutExpired):
        try:
            if IS_WIN:
                proc.kill()
            else:
                signal_group(proc, signal.SIGKILL)
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass


# --- the game -------------------------------------------------------------------------------------

def game_install_dir():
    """The game's install folder (its shaders/, BinLinux/ ...), or None: the chosen one, Windows' registry / Steam
    libraries, else the Steam libraries' BeamNG.drive (the Linux build or the Windows one under Proton)."""
    import install
    own = apppaths.saved_game_dir()
    if own:
        return own
    if os.name == "nt":
        try:
            return windows_game_dir()
        except Exception:
            return None
    for lib in install._steam_roots():
        d = os.path.join(lib, "steamapps", "common", "BeamNG.drive")
        if os.path.isdir(os.path.join(d, "shaders")):
            return d
    return None


def linux_game_exe():
    import install
    own = apppaths.saved_game_dir()         # (the folder the player chose: --game-dir, the start's question)
    if own:
        return os.path.join(own, GAME_EXE_LINUX)
    for lib in install._steam_roots():
        exe = os.path.join(lib, "steamapps", "common", "BeamNG.drive", GAME_EXE_LINUX)
        if os.path.isfile(exe):
            return exe
    return None


def windows_game_main_pids(pids):
    """Exclude only confirmed CEF helpers; inaccessible command lines remain game candidates."""
    if not pids:
        return pids
    import json
    import re
    command = ("Get-CimInstance -ClassName Win32_Process -Filter \"Name='BeamNG.drive.x64.exe'\" "
               "-Property ProcessId,CommandLine -ErrorAction Stop | "
               "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                                capture_output=True, timeout=PROCESS_QUERY_S,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode != 0:
            return pids
        data = json.loads((result.stdout or b"").decode("utf-8", errors="replace"))
        rows = data if isinstance(data, list) else [data]
        helpers = {row["ProcessId"] for row in rows if isinstance(row, dict)
                   and isinstance(row.get("CommandLine"), str)
                   and re.search(r'(?:^|\s|[\"])--type(?:=|\s)', row["CommandLine"])}
        return [pid for pid in pids if pid not in helpers]
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return pids


def game_pids():
    """The game's main processes (not its CEF helpers); None when Windows could not be asked (unknown)."""
    if IS_WIN:
        # bytes, decoded leniently: on a non-English Windows tasklist's "no tasks" message is in the console's code
        # page (German "ü" = 0x81 in cp850), which text=True's cp1252 could not decode (a player's report,
        # 2026-10-17: the launcher stopped with UnicodeDecodeError and r.stdout None)
        # (None, not []: a query that failed or ran out of time does not say the game is gone. A player's launcher,
        # 1.8.1 on a French Windows 11, i5-8600K: it closed and stopped the world server a few minutes in with the
        # game still running, the next start the same; one slow tasklist under load was "no game" for the 3 s grace)
        try:
            r = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {GAME_EXE_WIN}", "/FO", "CSV", "/NH"],
                               capture_output=True, timeout=GAME_QUERY_S)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode != 0:
            return None
        text = (r.stdout or b"").decode("utf-8", errors="replace")
        out = []
        for line in text.splitlines():
            if line.startswith(f'"{GAME_EXE_WIN}"'):
                try:
                    out.append(int(line.split('","')[1]))
                except (IndexError, ValueError):
                    pass
        return windows_game_main_pids(out)
    out = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/cmdline", "rb") as f:
                args = f.read().split(b"\0")
        except OSError:
            continue
        exe = args[0].decode(errors="replace") if args else ""
        # by the file name: inside Steam's runtime container (pressure-vessel, a Flatpak Steam) the path differs
        name = exe.replace("\\", "/").rsplit("/", 1)[-1]
        names = (os.path.basename(GAME_EXE_LINUX), GAME_EXE_WIN)
        if name not in names:
            # ... and argv[0] may not name the game at all: the executable itself (the world server's cpupin found a
            # Flatpak Steam's game this way while the launcher saw none, a player's video 2026-10-17: the server
            # stopped ~30 s after the game started, and a second start found no game and launched it again)
            try:
                name = os.path.basename(os.readlink(f"/proc/{d}/exe"))
            except OSError:
                continue
        if name in names and not any(b"--type=" in a for a in args):     # (its CEF helpers: one rewritten argv string)
            out.append(int(d))
    return out


def windows_visible_window(pids):
    """Has any of the processes pids a visible top-level window (Windows: EnumWindows; None elsewhere or when it
    could not be asked)? A game process left without one (a crashed game hanging in the background) kept the app
    saying "already running" and never started the game (GitHub #1038)."""
    if not IS_WIN or not pids:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32")
        want, found = set(int(p) for p in pids), []
        proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def each(hwnd, _lp):
            if user32.IsWindowVisible(hwnd):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value in want:
                    found.append(pid.value)
                    return False
            return True
        user32.EnumWindows(proto(each), 0)
        return bool(found)
    except Exception:
        return None


STUCK_GAME_S = 15.0     # a game "already running" without a window this long after the check: stuck (windowless_game)


def windowless_game(pids_fn=None, window_fn=None, wait_s=STUCK_GAME_S, sleep=time.sleep):
    """True when the game seen running has no visible window now and still none wait_s later (a game process left
    hanging in the background); False / None (it could not be told) otherwise."""
    pids_fn, window_fn = pids_fn or game_pids, window_fn or windows_visible_window
    pids = pids_fn()
    if not pids or window_fn(pids) is not False:
        return False if pids else None
    sleep(wait_s)
    pids = pids_fn()
    return bool(pids) and window_fn(pids) is False


def game_connected():
    """The game's mod is connected to the world server (Linux: an established TCP connection to SERVER_PORT in
    /proc/net/tcp). The game is running however its process looks inside a sandbox."""
    if IS_WIN:
        return False
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(path) as f:
                rows = f.read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            cols = row.split()
            if len(cols) > 3 and cols[3] == "01" and int(cols[1].rsplit(":", 1)[1], 16) == SERVER_PORT:
                return True
    return False


def game_alive():
    """True / False, or None when it could not be told (a process query that failed: not "gone")."""
    pids = game_pids()
    if pids is None:
        return True if game_connected() else None
    return bool(pids) or game_connected()


GAME_CLOSING_S = 8.0            # game_still_running: a game seen at the start is watched this long for closing


def game_still_running(alive=None, wait_s=GAME_CLOSING_S, step_s=1.5, sleep=time.sleep):
    """A game running when the launcher starts, still running a moment later: one that was closing (the app
    started again right after the game was closed) is not "already running" (the launcher then waited for a game
    that never came, telling the player to start it from Steam; seen 2026-11-05)."""
    alive = alive or game_alive
    if not alive():
        return False
    waited = 0.0
    while waited < wait_s:
        sleep(step_s)
        waited += step_s
        if not alive():
            return False
    return True


def steam_running():
    import install
    pidfiles = []
    for home in install.homes():        # (a container's own home inside the real one: GitHub #709)
        pidfiles += [os.path.join(home, ".steam", "steam.pid"),
                     os.path.join(home, ".var", "app", "com.valvesoftware.Steam", ".steam", "steam.pid")]
    for pidfile in pidfiles:
        try:
            with open(pidfile) as f:
                pid = int(f.read().strip())
            with open(f"/proc/{pid}/comm") as f:
                if f.read().strip() == "steam":
                    return True
        except (OSError, ValueError):
            pass
    # (a Flatpak Steam runs in its own PID namespace: its steam.pid names a pid the host cannot see — the user's
    # report, 2026-10-26: the app then started the game through Steam, where the GPU choice and the grass patch do
    # not reach the game — so a running client is also recognised by its process)
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/comm") as f:
                if f.read().strip() == "steam":
                    return True
        except OSError:
            continue
    return False


def steam_runtime(exe):
    """The Steam Linux Runtime ("sniper") container's entry point in the game's Steam library, or None. Steam runs the
    native game inside it; started on the host instead, the game's UI (CEF) failed on SteamOS: "failed to initialize
    application, shutting down" right after its window opened (a Steam Deck, 2026-10-20). LD_PRELOAD reaches the
    game through it (pressure-vessel carries preloaded libraries into the container)."""
    common = os.path.dirname(os.path.dirname(os.path.dirname(exe)))       # .../steamapps/common
    entry = os.path.join(common, "SteamLinuxRuntime_sniper", "_v2-entry-point")
    return entry if os.path.isfile(entry) and os.access(entry, os.X_OK) else None


def under_gamescope():
    """Linux: running in a Steam Deck's Game Mode (gamescope's session)."""
    return bool(os.environ.get("GAMESCOPE_WAYLAND_DISPLAY")) or os.environ.get("XDG_CURRENT_DESKTOP") == "gamescope"


def steam_overlay_lib():
    """Steam's 64-bit overlay library (gameoverlayrenderer.so), or None. In Game Mode gamescope shows only the windows
    it tags as the running Steam game, which this library does: the game started directly without it ran, but the
    screen kept Steam's loading spinner (a Steam Deck, 2026-10-20)."""
    import install
    for root in install._steam_roots():
        lib = os.path.join(root, "ubuntu12_64", "gameoverlayrenderer.so")
        if os.path.isfile(lib):
            return lib
    return None


def sandboxed_game(exe):
    """The game is installed by a Flatpak / snap Steam: it only runs inside that sandbox (through Steam)."""
    home = os.path.expanduser("~")
    return any(os.path.realpath(exe).startswith(os.path.realpath(os.path.join(home, *p)) + os.sep)
               for p in ((".var", "app"), ("snap",)))


def gcpatch_stale_source(lib):
    """In a source checkout: the newest tools/gcpatch/bngearth_*.c / .h modified after `lib` (a library built before
    its sources changed), else None. A bundle's library (ROOT/gcpatch, built by the release workflow) is never
    stale. (2026-12-05: a 2026-11-14 build left in tools/gcpatch/build reported texkeep and terfast "not applied" on
    the very game build the current signatures match; the 1.11.1 plan's P1 chased a signature drift that was not there.)"""
    src_dir = os.path.join(ROOT, "tools", "gcpatch")
    if os.path.dirname(os.path.dirname(lib)) != src_dir:
        return None
    try:
        built = os.path.getmtime(lib)
        srcs = [os.path.join(src_dir, n) for n in os.listdir(src_dir)
                if n.startswith("bngearth_") and n.endswith((".c", ".h"))]
        newest = max(((os.path.getmtime(p), p) for p in srcs), default=None)
    except OSError:
        return None
    return newest[1] if newest and newest[0] > built else None


def gcpatch_lib():
    """A copy of the gcpatch library outside the bundle (an AppImage's files go when it closes), or None."""
    for src in (os.path.join(ROOT, "gcpatch", GCPATCH_NAME),
                os.path.join(ROOT, "tools", "gcpatch", "build", GCPATCH_NAME)):
        if os.path.isfile(src):
            stale = gcpatch_stale_source(src)
            if stale:          # (said, not refused: the old build may still be what a test wants)
                problem(f"The engine patch library {src} is older than its source {os.path.basename(stale)}: its "
                        "status lines may not describe the current code.",
                        "Rebuild it: sh tools/gcpatch/build.sh")
            dst = os.path.join(data_dir(), "gcpatch", GCPATCH_NAME)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if not os.path.isfile(dst) or open(dst, "rb").read() != open(src, "rb").read():
                shutil.copyfile(src, dst + ".tmp")
                os.replace(dst + ".tmp", dst)
            return dst
    return None


def clean_env():
    """The environment for the game: without the frozen app's library path (PyInstaller keeps the original)."""
    env = dict(os.environ)
    for k in ("LD_LIBRARY_PATH",):
        orig = env.pop(k + "_ORIG", None)
        if FROZEN:
            if orig is not None:
                env[k] = orig
            else:
                env.pop(k, None)
    for k in ("APPDIR", "APPIMAGE", "ARGV0", "OWD"):      # AppImage runtime variables
        env.pop(k, None)
    return env


def steam_launch(game_args=()):
    """Through Steam, with game_args for the game (the Windows build's launcher skips its renderer dialog when
    given -gfx)."""
    if IS_WIN:
        os.startfile(f"steam://run/{APP_ID}//{' '.join(game_args)}/")
    else:
        steam = shutil.which("steam")
        cmd = [steam, "-applaunch", APP_ID, *game_args] if steam else \
            ["xdg-open", f"steam://run/{APP_ID}//{' '.join(game_args)}/"]
        if any(os.environ.get(k) for k in STEER_VARS) and steam_running():
            say("(a Steam client is already running: it starts the game in its own environment, where the GPU "
                "variables this app set do not reach it — quit Steam and start again for the direct start, or set "
                "the variables on Steam itself)")
        subprocess.Popen(cmd, env=clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)


# --- the hand-off to Steam (Windows): watched, retried, a direct start as the last resort -------------------------

STEAM_RETRY_S = 12.0        # no game and no word from Steam about it this long after steam://rungameid: asked again
STEAM_DIRECT_S = 30.0       # ... and still nothing this long after: the game started directly (BeamNG.drive.exe)
STEAM_COLD_S = 90.0         # added to both when Steam itself was not running yet (its own start: ~25 s on a test PC)
STEAM_SETTLE_S = 3.0        # Steam asking the player something must still ask after this long to be said
STEAM_SLOW_S = 6.0          # Steam's steps for the game are shown when the game has not come after this long
STEAM_WATCH_S = 900.0       # how long Steam's later steps are still echoed (a game update before the start)
STEAM_GAME_LINE = re.compile(r"GameAction \[AppID %s, ActionID \d+\] : (.*)" % APP_ID)


def windows_steam():
    """(steam.exe, its console log) on Windows from the registry (HKCU\\Software\\Valve\\Steam), each None if unknown."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            def get(name):
                try:
                    return winreg.QueryValueEx(k, name)[0]
                except OSError:
                    return None
            exe, root = get("SteamExe"), get("SteamPath")
    except (OSError, ImportError):
        return None, None
    exe = os.path.normpath(exe) if exe and os.path.isfile(exe) else None
    log = os.path.normpath(os.path.join(root, "logs", "console_log.txt")) if root else None
    return exe, log


def windows_steam_running():
    """Is Steam's client (steam.exe) running? None when Windows could not be asked."""
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq steam.exe", "/FO", "CSV", "/NH"],
                           capture_output=True, timeout=PROCESS_QUERY_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return '"steam.exe"' in (r.stdout or b"").decode("utf-8", errors="replace").lower()


class SteamLog:
    """Steam's console log (logs/console_log.txt) read from where it ended at the hand-off: what Steam does with the
    game. read() -> its new complete lines ([] when it cannot be read)."""

    def __init__(self, path):
        self.path = path
        try:
            self.pos = os.path.getsize(path) if path else None
        except OSError:
            self.pos = None

    def read(self):
        if self.path is None:
            return []
        try:
            size = os.path.getsize(self.path)
            if self.pos is None or size < self.pos:     # (written anew: Steam restarted)
                self.pos = 0
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                data = f.read()
        except OSError:
            return []
        cut = data.rfind(b"\n") + 1
        self.pos += cut
        return data[:cut].decode("utf-8", errors="replace").splitlines()


def steam_news(lines):
    """Steam's console log lines -> [(kind, text)] about this game: ("asked", url) Steam got our link (or -applaunch),
    ("step", what) a step of its start ("LaunchApp changed task to SynchronizingCloud with ..."), ("started", "") the
    game's process created."""
    out = []
    for line in lines:
        if APP_ID not in line:
            continue
        if "ExecuteSteamURL" in line or "ExecCommandLine" in line:
            out.append(("asked", line.split("]", 1)[-1].strip()))
        elif "Game process added" in line:
            out.append(("started", ""))
        else:
            m = STEAM_GAME_LINE.search(line)
            if m:
                out.append(("step", m.group(1).strip()))
    return out


def steam_step_text(step):
    """A step of Steam's start of the game in plain words, or None for the ordinary quick ones."""
    m = re.match(r"LaunchApp waiting for user response to (\w+)", step)
    if m:
        return f"waiting for you in Steam's window ({m.group(1)}): answer it there and the game starts"
    m = re.match(r"LaunchApp changed task to (\w+)", step)
    if m:
        task = m.group(1)
        if task in ("Completed", "CreatingProcess", "WaitingGameWindow"):
            return None
        return {"SynchronizingCloud": "synchronizing your Steam Cloud saves",
                "UpdatingApp": "updating BeamNG.drive first (Steam's Downloads page shows how far)",
                "WaitingForUpdate": "updating BeamNG.drive first (Steam's Downloads page shows how far)",
                }.get(task, task)
    if re.search(r"fail|error|cancel", step, re.I):
        return step
    return None


def windows_direct_start(win_args=(), options_line=None):
    """The game's own launcher (BeamNG.drive.exe) started directly, as BeamMP's launcher does, with the options of
    Steam's launch options line (a player's -userpath among them: the same user folder as through Steam). A Popen, or
    None when the game's folder is not known or it could not start."""
    d = windows_game_dir()
    if not d:
        return None
    line = steam_launch_options() if options_line is None else options_line
    opts = split_launch_options(line)[2] if line else []
    try:
        return subprocess.Popen([os.path.join(d, "BeamNG.drive.exe")] + list(win_args) + opts, cwd=d)
    except OSError as e:
        say(f"  could not start {os.path.join(d, 'BeamNG.drive.exe')} ({e})")
        return None


def steam_handoff(ask, retry, direct, alive, steam_log, steam_up=None, clock=time.monotonic, sleep=time.sleep,
                  report=None, meanwhile=None):
    """The game started through Steam (ask: steam://rungameid), watched until its process appears: Steam's console log
    (steam_log: SteamLog) tells what Steam does with it. Steam silent about the game (the link lost: Steam busy or
    still starting, a game it thinks still runs) and no game after STEAM_RETRY_S: asked again (retry: steam.exe
    -applaunch); after STEAM_DIRECT_S: the game started directly (direct() -> a Popen or None). Steam working on it (a
    cloud sync, an update, a question in its window) is never overtaken: what it does is said and the game waited for.
    A player's dev 401 start stopped at "starting through Steam" with nothing following, four times (Discord
    2026-11-12). Returns (how, proc): "started" (the game or its launcher runs), "steam" (Steam is on it), "direct"
    (proc: the direct start), "none" (nothing worked: the player is told what to do)."""
    report = report or (lambda text: row("Steam", text))
    up = steam_up() if steam_up else True
    extra = STEAM_COLD_S if up is False else 0.0
    if up is False:
        say("  (Steam is not running: it starts first, then the game)")
    t0 = clock()
    ask()
    if meanwhile:
        meanwhile()
    retried, busy, said, pending = False, None, set(), {}
    while True:
        now = clock() - t0
        if alive():
            return "started", None
        for kind, text in steam_news(steam_log.read()):
            if kind == "started":
                return "started", None
            if kind == "step":
                busy = now if busy is None else busy
                m = re.match(r"LaunchApp (?:waiting for user response to|continues with user response) \"?(\w+)", text)
                if m and text.startswith("LaunchApp waiting"):
                    pending[m.group(1)] = now
                elif m:
                    pending.pop(m.group(1), None)
                else:
                    msg = steam_step_text(text)
                    if msg and msg not in said and now >= STEAM_SLOW_S:
                        said.add(msg)
                        report(msg)
        for what, since in list(pending.items()):
            if now - since >= STEAM_SETTLE_S:
                msg = steam_step_text(f"LaunchApp waiting for user response to {what}")
                pending.pop(what)
                if msg not in said:
                    said.add(msg)
                    report(msg)
        if busy is not None and now - busy >= STEAM_SETTLE_S + 1:
            return "steam", None
        if busy is None and not retried and now >= STEAM_RETRY_S + extra:
            retried = True
            report("no word from Steam about the game yet: asking it again")
            retry()
        if busy is None and now >= STEAM_DIRECT_S + extra:
            report(f"Steam did not start the game within {STEAM_DIRECT_S + extra:.0f} s: starting BeamNG.drive "
                   "directly (without Steam Input and Steam's overlay)")
            proc = direct()
            return ("direct", proc) if proc is not None else ("none", None)
        sleep(0.5)


def steam_echo(steam_log, alive, until_s=STEAM_WATCH_S, clock=time.monotonic, sleep=time.sleep, report=None):
    """In the background after steam_handoff's "steam": Steam's later steps of the start said as they come (a game update
    first, a question in its window), until the game runs or until_s."""
    report = report or (lambda text: row("Steam", text))

    def run():
        t0, said = clock(), set()
        while clock() - t0 < until_s:
            if alive():
                return
            for kind, text in steam_news(steam_log.read()):
                if kind == "started":
                    return
                msg = steam_step_text(text) if kind == "step" else None
                if msg and msg not in said and not text.startswith("LaunchApp waiting"):
                    said.add(msg)
                    report(msg)
            sleep(2)

    threading.Thread(target=run, name="steam-echo", daemon=True).start()


def windows_steam_start(win_args=(), meanwhile=None):
    """Windows: the game through Steam (steam://rungameid), watched (steam_handoff). Returns a Popen when it had to be
    started directly after all, else None."""
    row(t("launcher.label.game"), t("launcher.game.steam"))
    steam_exe, log_path = windows_steam()
    steam_log = SteamLog(log_path)

    def ask():
        os.startfile(f"steam://rungameid/{APP_ID}")

    def retry():
        try:
            if steam_exe:
                subprocess.Popen([steam_exe, "-applaunch", APP_ID], close_fds=True)
            else:
                os.startfile(f"steam://rungameid/{APP_ID}")
        except OSError as e:
            say(f"  ({e})")

    def alive():
        return bool(game_pids()) or game_launcher_running()

    how, proc = steam_handoff(ask, retry, lambda: windows_direct_start(win_args), alive, steam_log,
                              steam_up=windows_steam_running, meanwhile=meanwhile)
    if how == "steam":
        steam_echo(steam_log, alive)
    elif how == "direct":
        row(t("launcher.label.game"), t("launcher.game.direct"))
    elif how == "none":
        problem("the game did not start: Steam did not start it, and BeamNG.drive's folder was not found to start it "
                "directly.", "Press Play on BeamNG.drive in Steam: the world server keeps running for it. Next time, "
                "--game-dir PATH --launch direct starts it without Steam.")
    return proc


def _ini(path):
    """key = value lines of an ini file (BeamNG's own, with a BOM)."""
    out = {}
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return out
    # UTF-8, else the Windows ANSI code page (a user folder named in it, "C:\Users\Mikołaj\..." in cp1250, read with
    # errors="replace" named a folder that did not exist: GitHub #770)
    for enc in ("utf-8-sig", "mbcs", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith((";", "#", "[")):
            k, v = line.split("=", 1)
            out[k.strip()] = os.path.expandvars(v.strip())
    return out


def windows_beamng_ini():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return _ini(os.path.join(base, "BeamNG", "BeamNG.drive.ini"))


def windows_installs():
    """Every BeamNG.drive copy on Windows (also inside a Proton prefix), in the search order (gameinstall.find_windows):
    the folder the player chose, installPath in %LOCALAPPDATA%\\BeamNG\\BeamNG.drive.ini (as BeamMP's launcher finds
    it), the game's registry key, Steam's libraries, the Epic Games Launcher's manifests."""
    return gameinstall.find_windows(saved=apppaths.saved_game_dir(), ini=windows_beamng_ini(),
                                    registry=gameinstall.read_registry_values(),
                                    steam_path=gameinstall.read_steam_path(),
                                    manifest_dir=gameinstall.epic_manifest_dir())


def windows_game_dir():
    """The game's folder on Windows: the first copy found (windows_installs), or None."""
    found = windows_installs()
    return found[0].root if found else None


# --gfx -> the game's -gfx value. The game knows "dx11" and "vk" but not "dx12" (2026-10-24, a Windows 10 / RTX 3060
# test PC: "-gfx dx12" listed no adapter at all, "There is no valid rendering device available."): DirectX 12 is
# "d3d12" (its log then: "NVIDIA GeForce RTX 3060 (D3D12)").
GFX_ARG = {"dx11": "dx11", "dx12": "d3d12", "vk": "vk"}


# --- the GPUs (Linux: a hybrid laptop's game on the discrete one, the launch options adopted) ------

STEER_VARS = ("DRI_PRIME", "__NV_PRIME_RENDER_OFFLOAD", "__GLX_VENDOR_LIBRARY_NAME", "MESA_VK_DEVICE_SELECT",
              "VK_DRIVER_FILES", "VK_ICD_FILENAMES")     # one set: the player (or their launch options) steer
GPU_VENDORS = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}


def gpu_scan():
    """Every PCI display controller, in DRM card order: (vendor, boot, vram, driver) — vendor from the PCI ID
    ("nvidia"/"amd"/"intel"/"other"), boot: the firmware starts it (the GPU apps get by default), vram: the bytes
    the driver reports (0: it does not say; NVIDIA's proprietary one never does), driver: the bound kernel
    module's name ("" none)."""
    import glob
    out = []
    for card in sorted(glob.glob("/sys/class/drm/card[0-9]*")):
        d = os.path.join(card, "device")
        try:
            with open(os.path.join(d, "class")) as f:
                if not f.read().strip().startswith("0x03"):    # a display controller (VGA, or NVIDIA's 3D one)
                    continue
            with open(os.path.join(d, "vendor")) as f:
                vendor = GPU_VENDORS.get(f.read().strip().lower(), "other")
        except OSError:
            continue                    # a non-PCI card (simpledrm, a VM's): nothing to read
        boot, vram, driver = False, 0, ""
        try:
            with open(os.path.join(d, "boot_vga")) as f:
                boot = f.read().strip() == "1"
        except OSError:
            pass
        for n in ("mem_info_vram_size", "mem_info_vram_total"):        # amdgpu's name, then nouveau's
            try:
                with open(os.path.join(d, n)) as f:
                    vram = int(f.read())
                    break
            except (OSError, ValueError):
                pass
        try:
            driver = os.path.basename(os.path.realpath(os.path.join(d, "driver")))
        except OSError:
            pass
        out.append((vendor, boot, vram, driver))
    return out


def _gb(n):
    """VRAM bytes as text (0: "unknown")."""
    return f"{n / (1 << 30):.1f} GB" if n else "unknown"


def gpu_plan(mode, environ=None, scan=None):
    """(env, note) that put the game (and the server's GPU work) on the discrete GPU of a hybrid-graphics machine,
    (None, note) when there is nothing to do (the note says why, for the log). mode: "auto" steers only when the
    default GPU looks weaker than another (a laptop's integrated one — the user's report, 2026-10-26: the game
    started directly rendered on the integrated GPU where Steam's start used the dedicated one), "discrete" does it
    whenever a discrete one can be named, "off" never. A steering variable already set (the player's, or Steam's
    launch options') wins: nothing is overridden.

    The variables: NVIDIA's driver wants __NV_PRIME_RENDER_OFFLOAD (the Vulkan loader then offers the NVIDIA device
    first) and the GL one __GLX_VENDOR_LIBRARY_NAME; Mesa's follow DRI_PRIME=1 (render offload: the GPU that is not
    the default one) through its device-select layer, which the server's wgpu compute sees too. Which of two Mesa
    GPUs is the discrete one comes from the VRAM they report; without that (and without the NVIDIA driver) auto
    gives up and discrete guesses DRI_PRIME=1."""
    environ = os.environ if environ is None else environ
    for k in STEER_VARS:
        if environ.get(k):
            return None, f"{k} is set already: the player steers, nothing done"
    if mode == "off":
        return None, ""
    gpus = scan if scan is not None else gpu_scan()
    if len(gpus) < 2:
        return None, ("one GPU: nothing to steer" if gpus else "no GPU seen: nothing to steer")
    boot = next((g for g in gpus if g[1]), gpus[0])
    nv = [g for g in gpus if g[0] == "nvidia" and g[3] == "nvidia"]
    if nv:
        if boot not in nv or mode == "discrete":
            return ({"__NV_PRIME_RENDER_OFFLOAD": "1", "__GLX_VENDOR_LIBRARY_NAME": "nvidia"},
                    "NVIDIA PRIME render offload: the game renders on the NVIDIA GPU" +
                    (" (--gpu discrete; the default GPU is the NVIDIA one already)" if boot in nv else ""))
        return None, "the default GPU is the NVIDIA one already: nothing to steer"
    big = max(gpus, key=lambda g: g[2])
    if big[2] <= boot[2]:
        if mode == "discrete" and not big[2] and not boot[2]:
            return {"DRI_PRIME": "1"}, "DRI_PRIME=1 (--gpu discrete; the drivers do not say which GPU has more VRAM)"
        return None, ("the default GPU has the most VRAM: nothing to steer" if big[2] else
                      "cannot tell which GPU has more VRAM: nothing steered (set DRI_PRIME=1, or --gpu discrete)")
    return {"DRI_PRIME": "1"}, (f"DRI_PRIME=1: the game renders on the {big[0]} GPU ({_gb(big[2])}; the default "
                                f"{boot[0]} one has {_gb(boot[2])})")


def _vdf(text):
    """Steam's VDF format as a dict tree ("key" "value" pairs in { } braces; // comments; a duplicate key keeps
    the last)."""
    import re
    text = re.sub(r"(^|\s)//[^\n]*", r"\1", text)
    out, stack, key = {}, [], None
    cur = out
    for quoted, brace in re.findall(r'"((?:\\.|[^"\\])*)"|([{}])', text):
        if brace == "{":
            stack.append((cur, key))
            cur, key = {}, None
        elif brace == "}":
            done, (cur, key) = cur, stack.pop()
            cur[key] = done
            key = None
        elif key is None:
            key = re.sub(r"\\(.)", r"\1", quoted)
        else:
            cur[key] = re.sub(r"\\(.)", r"\1", quoted)
            key = None
    return out


def _vdf_apps_options(tree, appid):
    """LaunchOptions of appid in a parsed VDF tree: the value under the appid key's dict, wherever it nests
    (config.vdf's InstallConfigStore/Software/Valve/Steam/apps, registry.vdf's HKCU/.../apps)."""
    found = []

    def walk(node):
        if not isinstance(node, dict):
            return
        for k, v in node.items():
            if k == appid and isinstance(v, dict) and "LaunchOptions" in v:
                found.append(str(v["LaunchOptions"] or ""))
            walk(v)

    walk(tree)
    return found[0] if found else ""


def steam_launch_options(roots=None):
    """The game's launch options line from Steam's config: config.vdf's apps (this client's per-game settings) and
    registry.vdf's apps (an older client's, this machine's ~/.steam one too), "" for none, None when there is no
    Steam config here. Steam writes the file when it saves the setting (a start through Steam applies the options
    itself, so only the direct start adopts them; the Windows game always starts through Steam)."""
    import install
    seen = False
    for root in roots if roots is not None else install._steam_roots():
        for name in (os.path.join("config", "config.vdf"), "registry.vdf"):
            try:
                with open(os.path.join(root, name), encoding="utf-8", errors="replace") as f:
                    tree = _vdf(f.read())
            except OSError:
                continue
            seen = True
            line = _vdf_apps_options(tree, APP_ID)
            if line:
                return line
    return "" if seen else None


def steam_user_path(line):
    """The version folder of a -userpath in Steam's launch options line (quoted or not), or None: -userpath names the
    folder the game puts its version folder in ("current"; a folder without one as it is)."""
    import re
    m = re.search(r'(?:^|\s)-userpath\s+(?:"([^"]+)"|(\S+))', line or "")
    if not m:
        return None
    p = apppaths.clean(m.group(1) or m.group(2))
    if not p or not os.path.isdir(p):
        return None
    cur = os.path.join(p, "current")
    return cur if os.path.isdir(cur) else p


def split_launch_options(line):
    """(env, wrapper, options) of Steam's launch options line: NAME=VALUE tokens before %command% are variables for
    the game's environment, other tokens before it are a command that wraps it (gamemoderun, mangohud), the tokens
    after it are the game's own options. Without %command% the whole line is the game's options (Steam needs
    %command% to export variables too, so none was meant). The part before %command% is split as a shell does (its
    quotes); a value's $NAME is expanded at the start (launch_env). The options after it are split at spaces (the
    Windows start reads them too: a shell's backslash rules would eat its paths)."""
    import re
    import shlex
    pre, have_cmd, post = line.partition("%command%")
    if not have_cmd:
        return {}, [], pre.split()
    env, wrapper = {}, []
    try:        # (Steam runs the line in a shell: VAR="a b" is one variable without its quotes; r290)
        words = shlex.split(pre)
    except ValueError:          # (an unbalanced quote: as before)
        words = pre.split()
    for t in words:
        name, eq, value = t.partition("=")
        if eq and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            env[name] = value
        else:
            wrapper.append(t)
    return env, wrapper, post.split()


_LAUNCH_VAR = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")


def launch_env(env, steam_env):
    """The Steam launch options' variables as Steam's shell gives them to the game: $NAME and ${NAME} in a value are
    env's (the game's environment before them; "" when unset), so the README's LD_PRELOAD=".../lib.so:$LD_PRELOAD" is
    a list of libraries, not a path with a quote and a literal $LD_PRELOAD in it (r290). (A single-quoted value is
    expanded too: split_launch_options keeps no quoting.)"""
    return {k: _LAUNCH_VAR.sub(lambda m: env.get(m.group(1) or m.group(2), ""), v) for k, v in steam_env.items()}


def game_preload(env, adopted, lib, overlay=None):
    """(LD_PRELOAD for the game or None, the gcpatch copies dropped): the one rule of both native starts (start_game,
    direct_start; what they print is what they pass). The libraries are env's, or the launch options' when they set
    LD_PRELOAD (adopted: launch_env's; the player's list wins for every other library), without any copy of the gcpatch
    library (GCPATCH_NAME: an older build there loaded instead of, or beside, the one the launcher checked; with
    --no-gcpatch none at all), then lib first and Steam's overlay library (overlay, Game Mode) after it."""
    raw = adopted["LD_PRELOAD"] if "LD_PRELOAD" in adopted else env.get("LD_PRELOAD", "")
    entries = [e.strip("\"'") for e in re.split(r"[:\s]+", raw or "")]      # (ld.so: colons or spaces)
    entries = [e for e in entries if e]
    dropped = [e for e in entries if os.path.basename(e) == GCPATCH_NAME and e != lib]
    entries = [e for e in entries if os.path.basename(e) != GCPATCH_NAME]
    if overlay and overlay not in entries:
        entries.insert(0, overlay)
    if lib:
        entries.insert(0, lib)
    return (":".join(entries) or None), dropped


def native_game_env(env, steam_env, lib, user_dir=None, overlay=None):
    """env (clean_env's, the Steam ids set) updated for a native game the launcher spawns: BNGEARTH_USER_DIR with the
    library (the launch options may set their own), the launch options' variables (launch_env), and LD_PRELOAD from
    game_preload last, so nothing after it changes what the start prints. Says each gcpatch copy it dropped."""
    adopted = launch_env(env, steam_env or {})
    preload, dropped = game_preload(env, adopted, lib, overlay)
    if lib and user_dir:            # where the mod raises the patch's level flag (tools/gcpatch)
        env["BNGEARTH_USER_DIR"] = user_dir
    env.update(adopted)             # (the launch options' variables after the patch's: the player's win)
    if preload:
        env["LD_PRELOAD"] = preload
    else:
        env.pop("LD_PRELOAD", None)
    for d in dropped:
        say(f"  (LD_PRELOAD named another copy of the engine patch library, {d}: not passed to the game; "
            + (f"it gets {lib})" if lib else "--no-gcpatch: it gets none)"))
    return env


# The game's compiled-shader cache (tq262). In one game test (tq260: native Vulkan, 0.40.6, one PC) BeamNG seemed to key
# temp/shaders/shaders.vk.db by shader path, stage and macros, not by the text, so after the sky patch it could keep
# serving the old build; -noLoadShaderCache made the game skip loading that cache for one start (it compiled the shaders
# it used and wrote its cache again; about 3 s longer). Every native Linux game argv the launcher spawns itself
# (start_game's and direct_start's, both through native_game_argv) has it right after the game's program. Steam,
# Proton, Flatpak/snap, Windows and a game already running get nothing from the launcher (tq262 r13: the flag only).
SHADER_CACHE_FLAG = "-noLoadShaderCache"


def native_game_argv(prefix, exe, options):
    """The argv of a native Linux game the launcher spawns: prefix (a wrapper command, the Steam runtime), the game's
    program, -noLoadShaderCache, then options (ours, BNGE_GAME_ARGS, Steam's launch options) exactly as given. A
    player's own copy of the flag stays where it was (the game then sees it twice; not tested in game). First after the
    program, so no option before it can take it as a value."""
    return [*prefix, exe, SHADER_CACHE_FLAG, *options]


def _spawn_native_game(argv, **kw):
    """subprocess.Popen of a native_game_argv argv, the process marked as started with the flag (the run's row)."""
    proc = subprocess.Popen(argv, **kw)
    proc.bnge_shader_flag = True
    return proc


def started_with_shader_flag(proc):
    """The game process start_game returned was spawned here with -noLoadShaderCache (False: through Steam, a Windows
    start, no process)."""
    return proc is not None and getattr(proc, "bnge_shader_flag", False) is True


def start_game(use_gcpatch, build="native", gfx="", user_dir=None, steam_args=({}, [], []), meanwhile=None,
               launch=None):
    """Start the game; returns a Popen when this process started it directly, else None (through Steam).

    launch: the copy and the launch mode chosen before the start (gameinstall.Launch, resolve_launch): "direct" starts
    the game's own program without Steam (direct_start; never through Steam after all), "folder" a copy of the player's
    own from its folder, "steam" as before. None: as before (a saved folder outside Steam's libraries from its folder,
    else through Steam).

    meanwhile: called once the game has been asked to start, before the start is watched (a direct Linux start's
    DIRECT_FAIL_S, the Windows hand-off to Steam): run follows the world server's start there.

    steam_args: (env, wrapper, options) adopted from Steam's launch options for the direct start (through Steam,
    Steam applies them itself): variables for the game's environment, a command that wraps it (gamemoderun,
    mangohud), the game's own options after %command%."""
    steam_env, wrapper, steam_opts = steam_args
    # (dev: BNGE_GAME_WRAPPER="perf record ... --" profiles the game alone, Linux direct start)
    wrapper = os.environ.get("BNGE_GAME_WRAPPER", "").split() + list(wrapper or [])
    win_args = ["-gfx", GFX_ARG.get(gfx, gfx)] if gfx else []
    extra = os.environ.get("BNGE_GAME_ARGS", "").split()     # (tests: e.g. "-bngetest car,damage")
    win_args += extra
    if launch is not None and launch.mode == "direct":
        return direct_start(launch, use_gcpatch, win_args if IS_WIN else extra, user_dir, steam_args, wrapper,
                            meanwhile)
    # a game folder the player chose outside Steam's libraries (another launcher, a copy of its own): started directly
    if launch is not None:
        own = launch.install.root if launch.mode == "folder" and launch.install else None
    else:
        own = apppaths.saved_game_dir()
        own = own if own and not apppaths.in_steam_library(own) else None
    if IS_WIN and not win_args and not under_wine() and not own:
        # through Steam on Windows itself: Steam Input (a Steam Controller), the overlay and Steam's play time reach
        # only a game Steam started (GitHub #218, 1.6.1 on Windows: "Steam doesn't pass input from the Steam
        # Controller into the game"). Not with start options (--gfx, tests): Steam asks the player whether to allow
        # them; not under Wine / Proton, where Steam's links do not reach Steam. Watched: a link Steam lost is asked
        # again, then the game started directly (windows_steam_start)
        return windows_steam_start(meanwhile=meanwhile)
    if IS_WIN:
        # as BeamMP's launcher: the game's own launcher (BeamNG.drive.exe) in its folder, waited on. Works under
        # Wine / Proton too (the .exe started with protontricks), where Steam's links do not reach Steam
        d = own or (launch.install.root if launch is not None and launch.install else None) or windows_game_dir()
        if d:
            row(t("launcher.label.game"), f"starting ({d})")
            try:
                return subprocess.Popen([os.path.join(d, "BeamNG.drive.exe")] + win_args, cwd=d)
            except OSError as e:
                say(f"could not start it ({e}); asking Steam")
    elif build == "proton":
        row(t("launcher.label.game"), "starting through Steam (the Windows build, Proton)")
        steam_launch(win_args)
        return None
    if not IS_WIN:
        exe = os.path.join(launch.install.root, GAME_EXE_LINUX) if launch is not None and launch.install else \
            linux_game_exe()
        if exe and sandboxed_game(exe):
            row(t("launcher.label.game"), "starting through Steam (a Flatpak / snap Steam: without the grass patch)")
            exe = None
        if exe and (steam_running() or own):
            env = clean_env()
            env["SteamAppId"] = APP_ID
            # (Game Mode: started from a Steam shortcut, the shortcut's id is the game gamescope shows)
            env["SteamGameId"] = os.environ.get("SteamGameId") if under_gamescope() and os.environ.get("SteamGameId") \
                else APP_ID
            overlay = steam_overlay_lib() if under_gamescope() else None
            lib = gcpatch_lib() if use_gcpatch else None
            native_game_env(env, steam_env, lib, user_dir, overlay)
            runtime = steam_runtime(exe)
            row(t("launcher.label.game"), t("launcher.server.starting") + ("  (with the grass patch)" if lib else ""))
            if wrapper or steam_opts:
                row(t("launcher.label.steamOptions"), " ".join(wrapper + ["%command%"] + steam_opts))
            # -userpath is the folder the game puts its version folder in ("current"): the launcher's user folder is
            # that version folder, so the game gets its parent (a Flatpak Steam's folder, the user's report
            # 2026-10-26 — without it the game made a second "current" in it, without the mod). A player's own
            # folder without the version naming goes as it is.
            game_user = gameinstall.user_base(user_dir)      # (one rule for the game and BeamMP: bmplaunch.start)
            argv = native_game_argv(([*wrapper] if wrapper else []) +
                                    ([runtime, "--verb=waitforexitandrun", "--"] if runtime else []),
                                    exe, (["-userpath", game_user] if game_user else []) + extra + list(steam_opts))
            proc = _spawn_native_game(argv, cwd=os.path.dirname(os.path.dirname(exe)), env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            if meanwhile:
                meanwhile()
            t0 = time.time()
            while time.time() - t0 < DIRECT_FAIL_S:
                if proc.poll() is not None:
                    break
                time.sleep(1)
            if proc.poll() is None:
                return proc
            say(f"the direct start ended (code {proc.returncode}); starting the game through Steam instead")
        elif exe:
            row(t("launcher.label.game"), "Steam is not running: starting through Steam (without the grass patch; --launch direct "
                        "starts the game without Steam)")
    row(t("launcher.label.game"), t("launcher.game.steam"))
    steam_launch(win_args if IS_WIN else ())
    return None


def direct_start(launch, use_gcpatch=False, game_args=(), user_dir=None, steam_args=({}, [], []), wrapper=(),
                 meanwhile=None):
    """The game's own program started without Steam (launch mode "direct", gameinstall.py): Windows
    <root>\\Bin64\\BeamNG.drive.x64.exe, Linux <root>/BinLinux/BeamNG.drive.x64, with -nosteam and -userpath (the same
    user folder as through Steam: the mod, the caches and the settings stay where they are). Never through Steam after
    all (PR #1309: no silent switch back): a program that is not there or ends at once is said and the app stops.
    game_args: Windows: a renderer's -gfx and tests' options; Linux: tests' options (Steam's launch options' own come
    from steam_args, their variables too; wrapper: start_game's, with their wrapper command). Returns the Popen."""
    inst, exe = launch.install, launch.exe
    store = inst.store if inst else ""
    if not inst or not exe or not os.path.isfile(exe):
        problem(f"BeamNG.drive's program for a start without Steam was not found: {exe or '(no game folder)'}",
                "Point the app at the game's folder with --game-dir PATH, or start through Steam again with "
                "--launch steam.")
        raise SystemExit(1)
    if not IS_WIN and sandboxed_game(exe):
        problem("this copy of BeamNG.drive belongs to a Flatpak / snap Steam: it runs only inside that sandbox, "
                "through Steam.", "Start with --launch steam (or --launch auto).")
        raise SystemExit(1)
    row(t("launcher.label.game"), f"starting without Steam ({exe})")
    say("  (Steam's overlay, Steam Input and play time are not there in this mode; --launch steam goes back)")
    if store == "epic":
        say("  (an Epic Games copy: if the game asks you to sign in or closes at once, open the Epic Games Launcher, "
            "start BeamNG.drive there once, then try again)")
    if IS_WIN:
        cmd, kw = [exe] + gameinstall.direct_args(launch.user_base, game_args), {"cwd": inst.root}
    else:
        steam_env, _, steam_opts = steam_args
        env = clean_env()
        for k in ("SteamAppId", "SteamGameId", "SteamOverlayGameId"):      # (no Steam: none of its ids)
            env.pop(k, None)
        lib = gcpatch_lib() if use_gcpatch else None
        native_game_env(env, steam_env, lib, user_dir)
        # (the Steam Linux Runtime of a Steam library's copy, when there: the game's UI needs its libraries on SteamOS;
        # it is files, not the Steam client)
        runtime = steam_runtime(exe)
        cmd = native_game_argv(list(wrapper or []) + ([runtime, "--verb=waitforexitandrun", "--"] if runtime else []),
                               exe, gameinstall.direct_args(launch.user_base,
                                                            list(game_args or []) + list(steam_opts or [])))
        kw = {"cwd": os.path.dirname(os.path.dirname(exe)), "env": env, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "start_new_session": True}
        if lib:
            row(t("launcher.label.game"), "with the grass patch")
    try:
        proc = subprocess.Popen(cmd, **kw) if IS_WIN else _spawn_native_game(cmd, **kw)
    except OSError as e:
        problem(f"BeamNG.drive could not be started without Steam: {exe} ({e})",
                "Check that the folder is the game's, or start through Steam with --launch steam.")
        raise SystemExit(1)
    if meanwhile:
        meanwhile()
    t0 = time.time()
    while time.time() - t0 < DIRECT_FAIL_S:
        if proc.poll() is not None:
            break
        time.sleep(1)
    if proc.poll() is None:
        return proc
    hint = {"epic": "Open the Epic Games Launcher, start BeamNG.drive from your library once, then start BeamNG.Earth "
                    "again. ",
            "steam": "This copy may need Steam: start BeamNG.Earth with --launch steam. "}.get(store, "")
    log = os.path.join(user_dir, "beamng.log") if user_dir else "beamng.log in the game's user folder"
    problem(f"BeamNG.drive ended right after its start without Steam (exit code {proc.returncode}): {exe}",
            hint + f"The game's own log may say why: {log}")
    raise SystemExit(1)


# A game update turns every mod off (core_modmanager.getModsDisabledAfterUpdate: "Mods will be disabled after updating
# from version ...") until the player turns them back on in the main menu; without that BeamNG.Earth is just not there
# (BeamNG 0.40, 2026-10-19). The game's log is read while it starts and the player told what to do.
MODS_OFF_LINES = ("Mods will be disabled after updating",       # (the first start after the update)
                  "Mods disabled by setting disableModsAfterUpdate")  # (each start while the setting is on)
GAME_LOG_WATCH_S = 600       # s after the game's start the log is watched


def clear_level_flag(user_dir):
    """The engine patches' level flag (temp/beamngearth_gcpatch_on, groundcover.lua) removed before a fresh game start:
    a game that crashed or was killed on the BeamNG.Earth map leaves it behind, and the patches would then run in the
    menus and on other maps until the mod next loads and unloads our level."""
    if not user_dir:
        return
    for name in ("beamngearth_gcpatch_on", "beamngearth_clouds_ctl"):
        try:
            os.remove(os.path.join(user_dir, "temp", name))
        except OSError:
            pass


def watch_game_log(user_dir, since):
    """In the background: the game's log (written anew at each start) read for the mods-off line."""
    path = os.path.join(user_dir, "beamng.log")

    def run():
        t0, pos = time.time(), 0
        while time.time() - t0 < GAME_LOG_WATCH_S:
            time.sleep(2)
            try:
                if os.path.getmtime(path) < since:
                    continue                    # the last run's log: the game has not started writing yet
                with open(path, "rb") as f:
                    if os.path.getsize(path) < pos:
                        pos = 0
                    f.seek(pos)
                    data = f.read()
                    pos += len(data)
            except OSError:
                continue
            if any(line.encode() in data for line in MODS_OFF_LINES):
                problem("BeamNG.drive was updated and turned all mods off, BeamNG.Earth too.",
                        "In the game's main menu, choose to enable your mods again (or Mods > Manage, turn "
                        "BeamNG.Earth on), then pick Freeroam > BeamNG.Earth. The world server keeps running; "
                        "from the next start BeamNG.Earth turns them back on itself.")
                return

    threading.Thread(target=run, name="watch-game-log", daemon=True).start()


# The engine patches' status files (tools/gcpatch: Linux; enginepatch.py / enginepatch_terfast.py: Windows), one line
# "<unix time> ...: <state>" each, written at the game's start and again whenever the BeamNG.Earth level starts. A patch
# that does not apply (a game update it does not recognise: BeamNG 0.40.6 dropped terfast and texkeep unseen, 2026-11-22)
# is said here as a problem, not left in a file nobody reads; the mod says it in the game too (enginepatches.lua).
ENGINE_PATCHES = {"gcpatch": "enginePatch.grass", "texkeep": "enginePatch.textures",
                  "terfast": "enginePatch.terrain", "dtsmooth": "enginePatch.speed",
                  "cloudctl": "enginePatch.clouds"}
PATCH_WATCH_S = 600         # s after the game's start the status files are watched (Windows: the attach waits for the game)


def patch_state(text, since=None):
    """(state, message) of a status file's text: "on", "off", "failed" or "none" (no line, or one from before since);
    the same rules as the mod's enginepatches.classify."""
    line = (text or "").splitlines()[0] if (text or "").strip() else ""
    head, sep, msg = line.partition(":")
    try:
        t = int(head.split()[0])
    except (ValueError, IndexError):
        return "none", None
    msg = msg.strip()
    if not sep or (since is not None and t < since - 3):
        return "none", None
    low = msg.lower()
    if any(k in low for k in ("half applied", "not applied", "could not be patched", "no thread")) or \
            low.startswith("stopped"):
        return "failed", msg
    if low.startswith("off"):
        return "off", msg
    if low.startswith(("applied", "ready", "stock", "installed", "already applied")):
        return "on", msg
    return "failed", msg


def clouds_switched_on(cache_dir):
    """Is the volumetric cloud settings feature (cloudctl) switched on: cdn.json's {"radar": {"clouds": true}} in the
    copy on disk the server keeps (server/cdn.py clouds_on; any age, as the server's stale-if-error). False when it
    cannot be read."""
    if not cache_dir:
        return False
    try:
        here = os.path.join(ROOT, "server")
        if here not in sys.path:
            sys.path.insert(0, here)
        import overturepick
        return overturepick.radar_clouds(overturepick.read_switch_file(os.path.join(cache_dir, "cdn", "cdn.json")))
    except Exception:
        return False


def optional_patches(cache_dir):
    """The engine patches that act only for a feature switched on, {name: is it switched on now}: while one is not,
    its status (another game build, say) is no problem (watch_patch_status)."""
    return {"cloudctl": lambda: clouds_switched_on(cache_dir)}


def patch_row(name, state, msg, optional=None):
    """watch_patch_status's verdict on one patch's first status line: ("problem", msg) or ("row", text)."""
    switched = (optional or {}).get(name)
    if switched is not None and not switched():
        return "row", f"{name}: off (not switched on)" + (f"; the patch says: {msg}" if state == "failed" else "")
    if state == "failed":
        return "problem", msg
    return "row", f"{name}: {state}"


def watch_patch_status(user_dir, since, names=tuple(ENGINE_PATCHES), optional=None):
    """In the background: each engine patch's first status line of this game start; a failed one is a problem (not one
    of optional's while its feature is not switched on: patch_row)."""
    def run():
        left, t0 = set(names), time.time()
        while left and time.time() - t0 < PATCH_WATCH_S:
            time.sleep(2)
            for name in sorted(left):
                try:
                    with open(os.path.join(user_dir, "temp", f"beamngEarth_{name}.txt"), errors="replace") as f:
                        state, msg = patch_state(f.read(), since)
                except OSError:
                    continue
                if state == "none":
                    continue
                left.discard(name)
                kind, text = patch_row(name, state, msg, optional)
                if kind == "problem":
                    problem(t("launcher.enginePatch.failed", patch=name, purpose=t(ENGINE_PATCHES[name]), detail=text),
                            t("launcher.enginePatch.hint", path=f"temp/beamngEarth_{name}.txt"))
                else:
                    row(t("launcher.label.enginePatch"), text)

    threading.Thread(target=run, name="watch-patch-status", daemon=True).start()


def game_launcher_running():
    """Windows: BeamNG's own launcher (BeamNG.drive.exe, its renderer / launch options window) is open: the game is
    starting, however long the player takes there."""
    if not IS_WIN:
        return False
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq BeamNG.drive.exe", "/FO", "CSV", "/NH"],
                           capture_output=True, timeout=PROCESS_QUERY_S)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return '"BeamNG.drive.exe"' in (r.stdout or b"").decode("utf-8", errors="replace")


# The world server's stop line names what its log shows of a crash with a label from these tables, never the log's own
# text (it can hold player names, paths, places, addresses, ids). Only lines that start the way a crash report starts
# count (never a log record: those start with their time), from the log's last 64 KB.
_LOG_TAIL = 64 * 1024
_WIN_FATAL = ("access violation", "stack overflow", "int divide by zero", "float divide by zero", "float overflow",
              "page error", "in page error", "illegal instruction")     # (Python's faulthandler on Windows)
_PY_FATAL = ("Segmentation fault", "Aborted", "Bus error", "Floating-point exception", "Floating point exception",
             "Illegal instruction")                                    # (Python's faulthandler on Linux)
_NTSTATUS = {0xC0000005: "access violation (Windows)", 0xC00000FD: "stack overflow (Windows)",
             0xC0000409: "fast fail (Windows)", 0xC0000017: "out of memory (Windows)",
             0xC0000374: "heap corruption (Windows)", 0xC000013A: "stopped by Ctrl+C (Windows)"}
_KNOWN_EXCEPTIONS = frozenset(
    {n for n, v in vars(__import__("builtins")).items() if isinstance(v, type) and issubclass(v, BaseException)} | {
        "sqlite3.OperationalError", "sqlite3.DatabaseError", "sqlite3.IntegrityError", "sqlite3.ProgrammingError",
        "urllib.error.URLError", "urllib.error.HTTPError", "http.client.HTTPException", "ssl.SSLError",
        "json.decoder.JSONDecodeError", "struct.error", "zlib.error", "duckdb.IOException", "duckdb.OutOfMemoryException",
        "duckdb.InvalidInputException", "duckdb.InternalException", "numpy.core._exceptions._ArrayMemoryError",
        "numpy._core._exceptions._ArrayMemoryError", "pyarrow.lib.ArrowInvalid", "pyarrow.lib.ArrowMemoryError"})
_OOM_EXCEPTIONS = ("MemoryError", "_ArrayMemoryError", "OutOfMemoryException", "ArrowMemoryError")
_TRACEBACK = "Traceback (most recent call last):"
_TRACEBACK_OWN = ("Traceback (", "During handling of the above exception", "The above exception was the direct cause")


def _exception_label(lines, i):
    """The label of the traceback whose header is lines[i]: its exception's class name when that is a known one."""
    for line in lines[i + 1:]:
        if not line or line[0].isspace() or line.startswith(_TRACEBACK_OWN):
            continue
        name = line.split(":", 1)[0].rstrip()
        if name not in _KNOWN_EXCEPTIONS:         # (a fixed set: only its names are ever shown)
            break
        if name.endswith(_OOM_EXCEPTIONS):
            return f"out of memory (Python {name.rsplit('.', 1)[-1]})"
        return f"Python traceback ({name})"
    return "Python traceback (exception not named)"


def _crash_label(lines, i):
    """The label of lines[i] when it starts a crash report, else None."""
    line = lines[i].rstrip()
    if line.startswith(_TRACEBACK):
        return _exception_label(lines, i)
    if line.startswith("Windows fatal exception:"):
        kind = line.split(":", 1)[1].strip()
        if kind in _WIN_FATAL:
            return f"{kind} (Windows)"
        m = re.fullmatch(r"code 0x([0-9a-fA-F]{8})", kind)
        return _NTSTATUS.get(int(m.group(1), 16) if m else None, "unrecognised Windows exception")
    if line.startswith("Fatal Python error:"):
        kind = line.split(":", 1)[1].strip()
        return f"Python fatal error: {kind}" if kind in _PY_FATAL else "Python fatal error"
    if re.match(r"thread '.*' (?:\(\d+\) )?panicked at", line):
        return "Rust panic"
    if re.match(r"memory allocation of \d+ bytes failed", line):
        return "out of memory (Rust allocation failed)"
    if line.startswith("fatal runtime error:"):
        return "Rust fatal runtime error"
    if re.match(r"(?i)fatal error\b", line):
        return "fatal error"
    return None


def log_crash_sign(path):
    """(readable, label): the label of the last crash report in a server log's last 64 KB (None when none is
    recognised); readable False when the log cannot be read. Never any of the log's text."""
    if not path:
        return False, None
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            start = max(0, f.tell() - _LOG_TAIL)
            f.seek(max(0, start - 1))
            data = f.read(_LOG_TAIL + (1 if start else 0))
    except (OSError, TypeError, ValueError):
        return False, None
    if start:               # (the tail's first line from its start only: a clipped one could look like a header)
        cut = data.find(b"\n")
        data = data[cut + 1:] if cut >= 0 else b""
    lines = data.decode("utf-8", errors="replace").splitlines()
    for i in range(len(lines) - 1, -1, -1):
        label = _crash_label(lines, i)
        if label:
            return True, label
    return True, None


def exit_code_label(code):
    """What a world server exit code says by itself (killed by a signal, a Windows crash status), or None."""
    if not isinstance(code, int):
        return None
    if code < 0:
        try:
            return f"killed by signal {-code} ({signal.Signals(-code).name})"
        except ValueError:
            return f"killed by signal {-code}"
    return _NTSTATUS.get(code)


def server_stopped_text(server, code):
    """The console line for a world server that exited by itself: its exit code and the kind of its log's last crash
    report (a fixed label: log_crash_sign)."""
    status = ""
    if code is not None:
        why = exit_code_label(code)
        exit_text = localized_prompt("launcher.server.exitCode", ("code",), code=str(code)) or f"exit code {code}"
        status = f" ({exit_text}{': ' + why if why else ''})"
    readable, label = log_crash_sign(getattr(server, "log_path", None))
    if not readable:
        detail = localized_prompt("launcher.server.logUnreadable") or "Its log could not be read."
    elif label:
        detail = (localized_prompt("launcher.server.crashSign", ("sign",), sign=label)
                  or f"Its log's last crash sign: {label}.")
    else:
        detail = localized_prompt("launcher.server.noCrashSign") or "No crash sign recognised in its log."
    text = t("launcher.server.stopped", status=status, detail=detail)
    return (text if text != "—" else
            f"The world server stopped{status}. {detail} See its log for details; restart BeamNG.Earth to reconnect.")


def wait_for_game(proc, server=None):
    """Follow the actual game, with bounded failed startup and cleanup when our server exits."""
    deadline = time.monotonic() + GAME_START_S
    grace = WINDOWS_GAME_GONE_S if IS_WIN else GAME_GONE_S
    started, dialog_seen, said = False, False, False
    gone_since = dialog_closed_since = first_seen = None
    while True:
        code = server.poll() if server is not None else None
        if server is not None and code is not None:
            say(server_stopped_text(server, code))
            return False
        now = time.monotonic()
        direct_alive = proc is not None and proc.poll() is None
        alive = game_alive()
        if alive is None:               # (could not be told: neither seen nor gone, the clocks keep their state)
            time.sleep(1 if IS_WIN else 3)
            continue
        if alive or (not IS_WIN and direct_alive):
            started = True
            gone_since = None
            if first_seen is None:
                first_seen = now
        elif started:
            # (the long grace only while the game starts: Steam's container restarts it then; a game that ran a
            # while and is gone was closed)
            wait = grace if IS_WIN or now - first_seen < GAME_RESTART_WINDOW_S else min(grace, GAME_CLOSED_S)
            if gone_since is None:
                gone_since = now
            elif now - gone_since >= wait:
                return True
        elif game_launcher_running() or (IS_WIN and direct_alive):
            # Never time out an open BeamNG launch dialog. Once the game has been seen, its bootstrap
            # process no longer keeps this launcher alive after the actual game closes.
            dialog_seen = True
            dialog_closed_since = None
        elif dialog_seen:
            if dialog_closed_since is None:
                dialog_closed_since = now
            elif now - dialog_closed_since >= grace:
                say("The BeamNG launch window closed without starting the game; stopping the world server.")
                return False
        elif now >= deadline and not said:
            # (said once; the server keeps waiting: a Steam start can take minutes, a game update or the first
            # shader build, and on Linux the launch options window is not seen; the 2026-10-24 rule)
            say("the game has not started yet (no BeamNG.drive process): start it from Steam; the server keeps "
                "running for it, Ctrl+C stops it")
            said = True
        time.sleep(1 if IS_WIN else 3)


# --- the console window ---------------------------------------------------------------------------

TERMINALS = [("konsole", ["-e"]), ("kgx", ["--"]), ("gnome-terminal", ["--"]), ("xfce4-terminal", ["-x"]),
             ("mate-terminal", ["-x"]), ("tilix", ["-e"]), ("alacritty", ["-e"]), ("kitty", []), ("foot", []),
             ("wezterm", ["start", "--"]), ("x-terminal-emulator", ["-e"]), ("xterm", ["-e"])]


def open_terminal():
    """Linux, started without a terminal (a file manager): run this again in a terminal window. True when one
    opened (this process then ends)."""
    if os.environ.get("BNGEARTH_TERMINAL") or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    me = [os.environ["APPIMAGE"]] if os.environ.get("APPIMAGE") else \
        [sys.executable] + ([] if FROZEN else [os.path.abspath(__file__)])
    desk = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    order = sorted(TERMINALS, key=lambda t: 0 if (("KDE" in desk and t[0] == "konsole") or
                                                  ("GNOME" in desk and t[0] in ("kgx", "gnome-terminal"))) else 1)
    term = os.environ.get("TERMINAL")
    if term and shutil.which(term):
        order.insert(0, (term, ["-e"]))
    env = clean_env()
    env["BNGEARTH_TERMINAL"] = "1"
    for name, flag in order:
        exe = shutil.which(name)
        if not exe:
            continue
        try:
            subprocess.Popen([exe] + flag + me + sys.argv[1:], env=env, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            continue
    return False


LOG_KEEP_BYTES = 512 * 1024     # launcher.log: the last starts kept (a start appends; trimmed at the next start)


class _Tee:
    """sys.stdout / stderr written to the console and to the log file too (attributes otherwise the console's)."""

    def __init__(self, stream, log):
        self._stream, self._log = stream, log

    def write(self, text):
        try:
            self._log.write(text)
            self._log.flush()
        except (OSError, ValueError):
            pass
        return self._stream.write(text) if self._stream is not None else len(text)

    def flush(self):
        if self._stream is not None:
            self._stream.flush()

    def __getattr__(self, name):
        return getattr(self._stream, name)


def tee_log(dd=None, windows=None):
    """Windows: what the launcher prints also goes to <data dir>/logs/launcher.log (appended per start, the last
    LOG_KEEP_BYTES kept), so a window that closed at once still leaves a log to send (a player's .exe opened "for a
    split second then closes", Discord 2026-11-05). Linux without a terminal logs there already (main). The log
    file's path, or None."""
    if not (IS_WIN if windows is None else windows):
        return None
    try:
        path = os.path.join(dd or data_dir(), "logs", "launcher.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            if os.path.getsize(path) > LOG_KEEP_BYTES:
                with open(path, "rb") as f:
                    f.seek(-LOG_KEEP_BYTES // 2, os.SEEK_END)
                    tail = f.read()
                with open(path, "wb") as f:
                    f.write(tail)
        except OSError:
            pass
        log = open(path, "a", encoding="utf-8", errors="replace")
        import datetime
        log.write(f"\n===== {datetime.datetime.now().isoformat(timespec='seconds')} {sys.executable} "
                  f"{' '.join(sys.argv[1:])}\n")
        log.flush()
        sys.stdout, sys.stderr = _Tee(sys.stdout, log), _Tee(sys.stderr, log)
        return path
    except Exception:           # never a reason not to start
        return None


def windows_console():
    """Windows: a console window of our own when there is none (Wine / Proton started us without one)."""
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        if not k32.GetConsoleWindow():
            k32.FreeConsole()
            if k32.AllocConsole():
                con = open("CONOUT$", "w", buffering=1, encoding="utf-8", errors="replace")
                if isinstance(sys.stdout, _Tee):        # (tee_log: the log goes on)
                    sys.stdout._stream = sys.stderr._stream = con
                else:
                    sys.stdout = sys.stderr = con
                sys.stdin = open("CONIN$", "r", encoding="utf-8", errors="replace")
        k32.SetConsoleTitleW("BeamNG.Earth")
    except (OSError, AttributeError):
        pass


def own_window():
    """Whether this console window closes with us (opened for us): then wait before closing on an error."""
    if os.environ.get("BNGEARTH_TERMINAL"):
        return True
    if IS_WIN:
        try:
            import ctypes
            arr = (ctypes.c_uint * 8)()
            return ctypes.windll.kernel32.GetConsoleProcessList(arr, 8) <= 2
        except (OSError, AttributeError):
            return False
    return False


def pause(msg):
    say(msg)
    try:
        input()
    except (EOFError, OSError):
        time.sleep(30)


# --- main -----------------------------------------------------------------------------------------

def under_wine():
    if not IS_WIN:
        return False
    try:
        import ctypes
        return hasattr(ctypes.WinDLL("ntdll"), "wine_get_version")
    except (OSError, AttributeError):
        return False


def steam_compat_tool():
    """Linux: the compatibility tool Steam is set to use for the game (its name: a Proton, or a Steam Linux Runtime
    container that runs the native build), "" for none, None when Steam's config does not say (it writes the setting
    when it exits)."""
    import install
    import re
    for root in install._steam_roots():
        try:
            with open(os.path.join(root, "config", "config.vdf"), encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        m = re.search(r'"CompatToolMapping"\s*\{(.*?)\n\t{4}\}', text, re.S)
        if not m:
            continue
        e = re.search(r'"%s"\s*\{[^}]*?"name"\s*"([^"]*)"' % APP_ID, m.group(1))
        return e.group(1) if e else ""
    return None


def is_proton(tool):
    """Is the compatibility tool tool (steam_compat_tool) a Proton, the Windows build's? (Steam also offers the Steam
    Linux Runtime containers, which run the native build: steamlinuxruntime_4 was taken for a Proton and a stale
    2024 Proton prefix used, GitHub #56.)"""
    return bool(tool) and "proton" in tool.lower()


def last_written(user_dir):
    """When the game last wrote its log in this user folder (0: never)."""
    import glob
    t = [os.path.getmtime(p) for p in glob.glob(os.path.join(user_dir, "beamng*.log"))]
    return max(t) if t else 0.0


def native_folder():
    """The native game's user folder: of those that exist, the one the game wrote its log in last (a Flatpak
    Steam's game writes inside the Flatpak's home; an earlier launcher may have made ~/.local/share's without the
    game ever using it); none yet: the Flatpak's when Steam is the Flatpak, else ~/.local/share's."""
    import install
    dirs = install.native_user_dirs()
    found = [d for d in dirs if os.path.isdir(d)]
    used = [d for d in found if last_written(d) > 0]
    if used:
        return max(used, key=last_written)
    if install.flatpak_steam() and not os.path.isdir(os.path.join(os.path.expanduser("~"), ".local", "share",
                                                                  "Steam")):
        return dirs[1]
    return found[0] if found else dirs[0]


def linux_build(force=None):
    """("native" | "proton", the BeamNG.drive user folder of that build) on Linux."""
    import install
    native = native_folder()
    natives = {os.path.realpath(d) for d in install.native_user_dirs()}
    dirs = install.candidate_user_dirs()
    proton_dirs = [d for d in dirs if os.path.realpath(d) not in natives]
    mode = force
    if mode is None:
        tool = steam_compat_tool()
        if is_proton(tool):
            mode = "proton"
        elif tool:                  # a Steam Linux Runtime container (steamlinuxruntime_4, _sniper): the native build
            mode = "native"
        elif not proton_dirs:
            mode = "native"
        elif tool is None or not os.path.isdir(native):
            # Steam has not saved the setting: the build that ran last
            mode = "proton" if max(map(last_written, proton_dirs)) > last_written(native) else "native"
        else:
            mode = "native"
    if mode == "proton":
        d = max(proton_dirs, key=last_written) if proton_dirs else None
        if d is None:
            say("no Proton user folder of BeamNG.drive yet: start the game once from Steam, then run this again")
            d = native
        return "proton", d
    os.makedirs(native, exist_ok=True)
    return "native", native


def known_user_folder():
    """The game's user folder when one exists already (nothing is created), or None."""
    import install
    # (first the folder the game itself said it uses, when it ever differed from ours: the world server saves it,
    # apppaths.set_user_dir; GitHub #770: the game's user folder elsewhere, our files written where it never looked)
    told = apppaths.saved_user_dir()
    if told and os.path.isdir(os.path.join(told, "mods")):
        return told
    if IS_WIN:
        uf = windows_beamng_ini().get("userFolder")       # a user folder moved in the game's launcher
        if uf and os.path.isdir(uf):
            return os.path.join(uf, "current") if os.path.isdir(os.path.join(uf, "current")) else uf
    found = install.candidate_user_dirs()
    return found[0] if found else None


def language_folder(args):
    """The user folder whose game settings name the player's language (localization.game_language), or None. Only read:
    the start itself picks the folder later (run), and a language is no reason to stop it."""
    if args.language or os.environ.get("BNE_LANGUAGE"):
        return None                     # (chosen for the launcher itself: the game's is not asked)
    try:
        return args.user_dir or known_user_folder()
    except Exception:
        return None


def user_folder():
    found = known_user_folder()
    if found:
        return found
    # the game never ran: its default folder (the game uses it on its first start)
    if IS_WIN:
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        d = os.path.join(base, "BeamNG", "BeamNG.drive", "current")
    else:
        d = os.path.join(os.path.expanduser("~"), ".local", "share", "BeamNG", "BeamNG.drive", "current")
    os.makedirs(d, exist_ok=True)
    return d


def hand_over():
    """A packaged copy with a newer one downloaded beside it by the in-game "Update now" (server selfupdate.py,
    GitHub #140): start that one with these arguments instead. True when it was started."""
    if not (FROZEN or os.environ.get("APPIMAGE")):
        return False
    try:
        sys.path.insert(0, os.path.join(ROOT, "server"))
        import install
        import selfupdate
        new = selfupdate.staged(install.version())
    except Exception:                   # the old copy runs as before
        return False
    if not new:
        return False
    env = clean_env()                   # (the new copy without this one's AppImage variables and library path)
    old = selfupdate.packaged_path()
    if old:                             # (the new copy keeps this file: the player's shortcut starts it, GitHub #900)
        env[selfupdate.HANDED_OVER_FROM] = old
    print(f"Starting the updated BeamNG.Earth: {os.path.basename(new)}", flush=True)
    try:
        proc = subprocess.Popen([new] + sys.argv[1:], env=env, cwd=os.path.dirname(new),
                                **({"creationflags": subprocess.CREATE_NEW_CONSOLE} if IS_WIN
                                   else {"start_new_session": True}))
    except OSError as e:
        code = str(e)
    else:
        # (a new copy that dies at once, blocked or removed by an antivirus, or a damaged download, made every start
        # of this one flash a window and close: "the .exe opens for a split second then closes", Discord 2026-11-05)
        try:
            code = proc.wait(timeout=HANDOVER_CHECK_S)
        except subprocess.TimeoutExpired:
            return True
        if code == 0:
            return True
    sac = smart_app_control_on() or "4551" in str(code)
    if sac:
        problem(f"Windows Smart App Control blocked the updated BeamNG.Earth ({os.path.basename(new)}).",
                "It only runs apps from a verified publisher, and BeamNG.Earth is not code-signed yet (it is "
                "planned). This version keeps working, and that version will not be offered again.")
    else:
        problem(f"The updated BeamNG.Earth ({os.path.basename(new)}) closed right after starting ({code}).",
                "Starting this version instead. An antivirus may have blocked it: the in-game Update now (Settings, "
                "About) downloads it again.")
    try:
        selfupdate.drop_staged(blocked_by="smart_app_control" if sac else None)
    except Exception:
        pass
    return False


def smart_app_control_on():
    """Is Windows 11's Smart App Control enforcing (it blocks unsigned apps without a "run anyway"; GitHub #823)?
    HKLM\\SYSTEM\\CurrentControlSet\\Control\\CI\\Policy VerifiedAndReputablePolicyState: 0 off, 1 on, 2 evaluation."""
    if not IS_WIN:
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy") as k:
            return int(winreg.QueryValueEx(k, "VerifiedAndReputablePolicyState")[0]) == 1
    except (OSError, ValueError):
        return False


def prune_old_copies(environ=None):
    """The packaged copy that runs (no newer one to hand over to): the old copies beside it that nothing needs are
    deleted (selfupdate.prune_old, GitHub #900), the one a hand-over started this from kept. Never fails the start."""
    environ = os.environ if environ is None else environ
    if not (FROZEN or environ.get("APPIMAGE")):
        return []
    try:
        sys.path.insert(0, os.path.join(ROOT, "server"))
        import install
        import selfupdate
        selfupdate.note_started_from(environ.get(selfupdate.HANDED_OVER_FROM))
        if environ.get("APPIMAGE"):
            selfupdate.clean_leftovers(environ["APPIMAGE"])
        gone = selfupdate.prune_old(install.version())
    except Exception:
        return []
    if gone:
        print(f"Removed {len(gone)} old BeamNG.Earth file(s): {', '.join(gone)}", flush=True)
    return gone


HANDOVER_CHECK_S = 5.0          # hand_over: the new copy must still run this long after its start (else: this one)


def update_popup(text, run=None, which=None, windows=None):
    """A pop-up the player sees before the game starts (yes / no): True, False, or None when none could be shown
    (then the question goes to the console window). Windows: the system's message box, in front of everything;
    Linux: zenity or kdialog when installed."""
    if not isinstance(text, str) or not any(c.isalnum() for c in text):
        return None
    title = localized_prompt("launcher.title.update") or "BeamNG.Earth update"
    windows = IS_WIN if windows is None else windows
    if windows:
        try:
            import ctypes
            # MB_YESNO | MB_ICONQUESTION | MB_SETFOREGROUND | MB_TOPMOST; IDYES = 6
            return ctypes.windll.user32.MessageBoxW(None, text, title, 0x4 | 0x20 | 0x10000 | 0x40000) == 6
        except Exception:
            return None
    which, run = which or shutil.which, run or subprocess.run
    # (shown as it is: zenity reads Pango markup in --text unless told not to, and kdialog, which has no such switch,
    # reads text with a tag as rich text: a catalog's <span font_family="{latest} {current}">Continue?</span> showed
    # only "Continue?", both versions hidden; such text goes to the console, Codex r2 P2 on #1484)
    for cmd in (["zenity", "--question", "--no-markup", "--title", title, "--text", text, "--no-wrap"],
                ["kdialog", "--title", title, "--yesno", text]):
        if not which(cmd[0]) or (cmd[0] == "kdialog" and "<" in text):
            continue
        try:
            # (clean_env: under the AppImage's own library path kdialog could not load its Qt libraries and exited 1,
            # read as "No": the update was never offered on KDE desktops, 2026-11-07)
            r = run(cmd, timeout=600, env=clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except (OSError, subprocess.SubprocessError):
            continue
        err = r.stderr.decode("utf-8", "replace") if isinstance(r.stderr, bytes) else str(r.stderr or "")
        if POPUP_BROKEN.search(err):
            continue                    # (the tool did not start: not an answer)
        if r.returncode in (0, 1):
            return r.returncode == 0
    return None


# a pop-up tool that failed to load (the dynamic loader's own messages), not the player's "No"
POPUP_BROKEN = re.compile(r"error while loading shared libraries|symbol lookup error|version `[^']*' not found")


UPDATE_CHECK_S = 4.0     # GitHub's answer about a newer version waited for this long at the start (then: none)


def bounded(fn, seconds):
    """fn() in a thread, its result if it ends within seconds, else None (it finishes on its own). The start's update
    question waited for api.github.com however slow it was (12 s and more while GitHub was having trouble), before
    anything else happened."""
    out = []
    t = threading.Thread(target=lambda: out.append(fn()), name="update-check", daemon=True)
    t.start()
    t.join(seconds)
    return out[0] if out else None


def update_at_start(args, ask=input, popup=update_popup, packaged=None, check=None, download=None, start=None):
    """Before the game starts: when GitHub has a newer BeamNG.Earth, ask in a pop-up (update_popup; the console window
    when no pop-up can be shown) whether to install it now; yes downloads it beside this file (selfupdate.download,
    the same as the in-game "Update now") and starts it instead. True when the new copy was started. Offline, up to
    date, a source copy, --no-update-check or nowhere to ask: False and nothing asked."""
    packaged = (FROZEN or bool(os.environ.get("APPIMAGE"))) if packaged is None else packaged
    if getattr(args, "no_update_check", False) or not packaged or os.environ.get("BNE_UPDATER_RESTARTED"):
        return False
    try:
        sys.path.insert(0, os.path.join(ROOT, "server"))
        import install
        import netfetch
        import selfupdate
        import updates
        net = netfetch.default_fetcher()
        current = install.version()
        got = bounded(lambda: (check or updates.check)(current, net), UPDATE_CHECK_S)
    except Exception:                   # never a reason not to start
        return False
    if not got:
        return False
    versions = {"latest": got.get("latest"), "current": got.get("current")}
    question = localized_prompt("launcher.update.question", ("latest", "current"), **versions)
    if question is None:
        return False
    row(t("launcher.label.update"), t("launcher.update.available", **versions))
    yes = popup(question)
    if yes is None:
        if not (sys.stdin and sys.stdin.isatty()):
            return False
        prompt = localized_prompt("launcher.update.prompt")
        if prompt is None:
            return False
        try:
            answer = ask(question + "\n\n" + prompt)
            yes = isinstance(answer, str) and answer.strip().casefold() in ("", "y", "yes", "t", "tak")
        except (EOFError, OSError, KeyboardInterrupt):
            return False
    if yes is not True:
        say(t("launcher.update.keep"))
        return False

    def progress(done, total):
        if total:
            _out("\r  " + t("launcher.update.progress", percent=done * 100 // total, done=done >> 20, total=total >> 20))

    try:
        # (the version the player said yes to is pinned whichever download runs: a newer one published meanwhile is
        # refused as a changed offer)
        version, new_path = (download or selfupdate.download)(net, current, None, progress,
                                                               expected_version=versions["latest"])
    except Exception as e:              # selfupdate.UpdateError or anything else: this version starts
        say()
        detail = str(e)
        if isinstance(e, selfupdate.UpdateOfferChanged):
            detail = localized_prompt("launcher.update.offerChanged") or detail
        problem(t("launcher.update.failure", error=detail), t("launcher.update.current"))
        return False
    say()
    row(t("launcher.label.update"), t("launcher.update.downloaded", version=version))
    replaced = False
    if not IS_WIN and asset_is_appimage():
        try:
            replaced = os.path.realpath(new_path) == os.path.realpath(os.environ.get(selfupdate.APP_PATH_ENV) or "")
        except Exception:
            replaced = False
    if replaced:                        # (Linux: this AppImage's file was replaced in place: run the file again)
        return (start or start_replaced)(new_path)
    return (start or hand_over)()


def asset_is_appimage():
    try:
        import selfupdate
        return selfupdate.asset_suffix(selfupdate.packaged_path()) == ".AppImage"
    except Exception:
        return False


def start_replaced(path):
    """The AppImage at path (the verified real path download() returned) was replaced in place by an update: start that
    file, by its absolute path, with these arguments instead of this running copy. A copy started so does not update and
    restart again (RESTARTED_ENV). True when it was started (and stays up for HANDOVER_CHECK_S)."""
    import selfupdate
    path = os.path.realpath(path)
    if not os.path.isabs(path) or not os.path.isfile(path) or not os.access(path, os.X_OK):
        problem(t("launcher.update.startFailed", detail=path), t("launcher.update.current"))
        return False
    print(t("launcher.update.launching", name=os.path.basename(path)), flush=True)
    env = clean_env()
    env[selfupdate.RESTARTED_ENV] = "1"
    try:
        proc = subprocess.Popen([path] + sys.argv[1:], env=env, cwd=os.path.dirname(path), start_new_session=True)
    except OSError as e:
        problem(t("launcher.update.startFailed", detail=str(e)), t("launcher.update.current"))
        return False
    try:
        code = proc.wait(timeout=HANDOVER_CHECK_S)
    except subprocess.TimeoutExpired:
        return True
    if code == 0:
        return True
    problem(t("launcher.update.exitedEarly", code=code), t("launcher.update.current"))
    return False


def beammp_wait_seconds(value):
    import math
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("BeamMP wait must be seconds greater than 0 and at most 600")
    if not math.isfinite(seconds) or not 0 < seconds <= 600:
        raise argparse.ArgumentTypeError("BeamMP wait must be seconds greater than 0 and at most 600")
    return seconds


def main():
    if len(sys.argv) > 2 and sys.argv[1] == "--run-addon":     # (before tee_log: its output is its own run.log)
        ensure_ca_certs()
        run_addon(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "--check-numpy":
        # (the release build's check: numpy imports with its AVX-512 targets held back, warnings as errors:
        # server/npyguard.py)
        sys.path.insert(0, os.path.join(ROOT, "server"))
        import npyguard
        ok, msg = npyguard.self_check()
        print(("ok: " if ok else "FAILED: ") + msg, flush=True)
        sys.exit(0 if ok else 1)
    if len(sys.argv) > 1 and sys.argv[1] == "--server":
        # (not tee_log: its output goes to server.log already. Teed, every line of the server's log was written a second
        # time into launcher.log, flushed line by line, and the launcher's own lines were trimmed out of it within a
        # session: a Windows test PC's launcher.log was 290 KB of server lines, 2026-11-12)
        run_server(sys.argv[2:])        # (ensure_ca_certs there, after the parent guard)
        return
    tee_log()
    ensure_ca_certs()
    try:                                # (the server and everything else this starts learn the AppImage's real path,
        sys.path.insert(0, os.path.join(ROOT, "server"))    # set afresh: an inherited value is never kept)
        import selfupdate
        selfupdate.note_app_path()
    except Exception:
        os.environ.pop("BNE_APP_PATH", None)
    if hand_over():
        return
    prune_old_copies()
    ap = argparse.ArgumentParser(description="Start the BeamNG.Earth world server and BeamNG.drive.")
    ap.add_argument("--no-game", action="store_true", help="only the server (start the game yourself)")
    ap.add_argument("--no-gcpatch", action="store_true",
                    help="the game without the engine patches (Linux: the preload library; Windows: enginepatch.py)")
    ap.add_argument("--keep-mod", action="store_true", help="leave the game's copy of the mod as it is")
    ap.add_argument("--no-beammp", action="store_true",
                    help="do not start BeamMP (multiplayer) with the game (bmplaunch.py)")
    ap.add_argument("--beammp-wait", type=beammp_wait_seconds, default=30.0, metavar="SECONDS",
                    help="wait up to this long for BeamMP, then continue in single player (default: 30; maximum: 600)")
    ap.add_argument("--cache-dir", metavar="PATH",
                    help="where the map download cache goes, e.g. another drive (kept for the next starts; "
                         "'default' goes back to .cache/beamng-earth in your home folder)")
    ap.add_argument("--clear-cache", action="store_true",
                    help="delete the map download cache before starting (at once: its folders are moved aside and "
                         "deleted in the background while you play; saved areas download again)")
    ap.add_argument("--beammp-launcher", metavar="PATH",
                    help="the BeamMP launcher you already have (its file or folder; kept for the next starts)")
    ap.add_argument("--allow-addon", metavar="OWNER/NAME",
                    help="allow the add-on program from this GitHub repository to run, where no window can ask "
                         "(docs/ADDONS.md; kept for the next starts)")
    ap.add_argument("--game-dir", metavar="PATH",
                    help="where BeamNG.drive is installed, when it is not found in Steam's libraries (another "
                         "launcher, a folder of its own; kept for the next starts, 'default' forgets it)")
    ap.add_argument("--choose-game", action="store_true",
                    help="ask which copy of BeamNG.drive to start (Steam, Epic Games, another folder) and how, even "
                         "when one was chosen before (asked by itself when several copies are found)")
    ap.add_argument("--launch", choices=["auto", "steam", "direct"],
                    help="how the game starts, kept for the next starts: steam (through Steam: its overlay, Steam "
                         "Input, play time), direct (the game's own program with -nosteam: no Steam client needed), "
                         "auto (the default: a Steam copy through Steam, an Epic Games copy directly)")
    ap.add_argument("--user-dir", help="BeamNG.drive user folder (default: found)")
    ap.add_argument("--proton", dest="build", action="store_const", const="proton",
                    help="Linux: the game is the Windows build under Proton")
    ap.add_argument("--native", dest="build", action="store_const", const="native",
                    help="Linux: the game is the native Linux build")
    # default: BeamNG's launch options dialog (renderer, safe mode...) shows, as when started from Steam (the user,
    # 2026-10-16); --gfx skips it
    ap.add_argument("--gfx", default="", choices=["dx11", "dx12", "vk", ""],
                    help="the Windows build's renderer, skipping its launch options dialog (default: the dialog)")
    ap.add_argument("--gpu", default="auto", choices=["auto", "discrete", "off"], metavar="MODE",
                    help="Linux: which GPU the game renders on when the machine has two (hybrid graphics): auto "
                         "(default) puts it on the discrete one when the default would be the weaker (the "
                         "integrated one), discrete forces that, off never steers; a GPU variable you or Steam's "
                         "launch options already set wins")
    ap.add_argument("--no-terminal", action="store_true", help="Linux: no terminal window (log to a file)")
    ap.add_argument("--no-update-check", action="store_true",
                    help="do not ask GitHub for a newer BeamNG.Earth before the game starts")
    ap.add_argument("extra", nargs=argparse.REMAINDER, help="after --: more options for the server")
    ap.add_argument("--language", metavar="LOCALE", help="launcher language (default: the language chosen in the "
                    "game's options, else the system language)")
    args = ap.parse_args()
    configure_locale(args.language, game=language_folder(args))
    if IS_WIN:
        windows_console()
    elif not (sys.stdout and sys.stdout.isatty()):
        if not args.no_terminal and open_terminal():
            return
        log = os.path.join(data_dir(), "logs", "launcher.log")     # no terminal at all: a log
        os.makedirs(os.path.dirname(log), exist_ok=True)
        sys.stdout = sys.stderr = open(log, "w", encoding="utf-8")
    if not IS_WIN:
        # the terminal window closed (SIGHUP) or a stop request: as Ctrl+C, so the server is stopped first
        def stop(*_):
            raise KeyboardInterrupt
        signal.signal(signal.SIGHUP, stop)
        signal.signal(signal.SIGTERM, stop)
    try:
        run(args)
    except KeyboardInterrupt:
        pass
    except SystemExit as e:
        if e.code not in (None, 0) and own_window():
            pause(t("launcher.close"))
        raise
    except Exception:
        import traceback
        traceback.print_exc()
        if own_window():
            problem(t("launcher.fatal"))
            pause(t("launcher.close"))
        sys.exit(1)


LAUNCH_TEXT = {"steam": "through Steam", "direct": "without Steam (-nosteam)", "folder": "from its folder"}


def find_installs():
    """Every copy of the game this system has, in the search order (gameinstall.py)."""
    if IS_WIN:
        return windows_installs()
    import install
    return gameinstall.find_linux(apppaths.saved_game_dir(), install._steam_roots())


def choose_game(installs, ask=None):
    """Several copies (or --choose-game): the player picks one, or another folder (M); kept (app.json gameDir). Returns
    the folder chosen, or None (no console to ask in, or nothing chosen)."""
    ask = ask or input
    say(t("launcher.game.pick"))
    for i, inst in enumerate(installs, 1):
        say(f"  {i}. {inst.label()}")
    say(t("launcher.game.otherFolder"))
    span = f"1-{len(installs)}, M" if installs else "M"
    for _ in range(3):
        try:
            a = (ask(t("launcher.game.choice", span=span)) or "").strip().lower()
        except (EOFError, OSError):
            return None
        if a == "m":
            return ask_game_dir(ask, searched=False)
        if a.isdigit() and 1 <= int(a) <= len(installs):
            root = installs[int(a) - 1].root
            if apppaths.set_game_dir(root):
                say(t("launcher.game.useInstall", path=root))
                return root
        say(t("launcher.game.chooseNumber"))
    return None


def ask_launch_mode(inst, ask=None):
    """With the copy just chosen, a Steam copy: through Steam, or directly without Steam (app.json launchMode)."""
    if inst.store != "steam":
        return
    ask = ask or input
    try:
        a = (ask(t("launcher.game.launchMode"))
             or "").strip().lower()
    except (EOFError, OSError):
        return
    apppaths.set_launch_mode("direct" if a in ("d", "direct") else "auto")


def resolve_launch(args, user_dir, build, can_ask=True, ask=None):
    """The copy of the game and how it starts, settled before anything starts (gameinstall.Launch): --launch (kept),
    the copy from --game-dir / the saved choice / BeamNG's records / Steam / Epic, the player asked when several
    copies are found (none is preferred silently) or none at all."""
    given = getattr(args, "launch", None)
    if given:
        apppaths.set_launch_mode(given)
        row(t("launcher.label.launch"), f"{given} (kept for the next starts; --launch auto goes back to the default)")
    gamescope = not IS_WIN and under_gamescope()
    can_ask = can_ask and not gamescope         # (Game Mode: no console; the start as before)
    build_name = "proton" if build == "proton" else "windows" if IS_WIN else "native"
    installs = [] if build_name == "proton" else find_installs()   # (the Windows build under Proton: through Steam)
    choose = getattr(args, "choose_game", False)
    pick = None
    if installs and installs[0].source == "saved" and not choose:
        pick = installs[0]
    elif can_ask and build_name != "proton" and (choose or len(installs) > 1):
        if choose_game(installs, ask):
            installs = find_installs()
            pick = installs[0] if installs else None
            if pick and not given:
                ask_launch_mode(pick, ask)
        elif installs:
            pick = installs[0]
            row(t("launcher.label.game"), f"nothing chosen: using {pick.root} this time (--choose-game asks again)")
    elif len(installs) > 1:
        pick = installs[0]
        row(t("launcher.label.game"), f"{len(installs)} copies of BeamNG.drive found, none chosen: using {pick.root} (start the app "
                    "with --choose-game in a console to pick)")
    elif installs:
        pick = installs[0]
    elif can_ask and build_name != "proton":
        if ask_game_dir(ask):
            installs = find_installs()
            pick = installs[0] if installs else None
    chosen = apppaths.saved_launch_mode()
    mode, note = gameinstall.resolve_mode(chosen, pick, build_name, gamescope)
    launch = gameinstall.Launch(pick, build_name, gameinstall.user_base(user_dir), chosen, mode,
                                gameinstall.launch_exe(pick, mode, IS_WIN), note)
    if pick:
        row(t("launcher.label.gameCopy"), f"{pick.label()}, {LAUNCH_TEXT[mode]}")
    if note:
        say(f"  ({note})")
    return launch


def ask_game_dir(ask=None, searched=True):
    """The game is found nowhere (Steam's libraries, BeamNG's own records, the Epic Games Launcher), or the player
    wants another folder: the player is asked where it is (the system's folder window, or the path typed), kept for
    the next starts. Skipped: through Steam as before."""
    if searched:
        say("BeamNG.drive was not found (Steam's libraries, BeamNG's own records" +
            (", the Epic Games Launcher)." if IS_WIN else ")."))
    exe = "BeamNG.drive.exe" if IS_WIN else "BinLinux/BeamNG.drive.x64"
    d = apppaths.ask_path(t("launcher.game.pickFolder", program=exe), "folder",
                          apppaths.set_game_dir, ask=ask, say=say)
    if d:
        say(t("launcher.game.useFolder", path=d))
    else:
        say(t("launcher.game.noFolder"))
    return d


_BEAMMP_NOTICE = "BeamMP (multiplayer: play on BeamNG.Earth servers with other players) is not installed."
_BEAMMP_QUESTIONS = {
    True: ("launcher.multiplayer.installWindows", "Install the official BeamMP launcher now (a few MB from GitHub)?"),
    False: ("launcher.multiplayer.buildLinux", "Build BeamMP's launcher from its source now (a few minutes, once)?"),
}
_BEAMMP_CHOICES = "[Y]es / [N]o / [D]on't ask again / [H]ave it already: "
_BEAMMP_REFUSAL = "BeamMP setup skipped because its English installation notice is unavailable or invalid."


def beammp_disclosure(windows):
    key, expected = _BEAMMP_QUESTIONS[windows]
    keys = ("launcher.multiplayer.install", key, "launcher.multiplayer.installChoices")
    english = [english_disclosure(k, text) for k, text in zip(keys, (_BEAMMP_NOTICE, expected, _BEAMMP_CHOICES))]
    if not all(english):
        return None
    local = [localized_prompt(k) or text for k, text in zip(keys, english)]
    disclosure = "\n".join(line.strip() for line in local[:2])
    if local[:2] != english[:2]:
        disclosure += "\n" + "\n".join(line.strip() for line in english[:2])
    return disclosure, local[2]


def beammp_install(user_dir, dd, ask=None):
    """BeamMP isn't installed: the player is asked (the user, 2026-10-24: "Yes/No/No and dont ask again", on both
    systems). Yes: the official launcher downloaded (bmplaunch.download). No: not this time. Don't ask again: the
    setting "Start BeamMP with BeamNG.Earth" turned off (turning it on again in the game asks again). Returns the
    launcher's path, or None."""
    import bmplaunch
    ask = ask or input
    disclosure = beammp_disclosure(IS_WIN)
    if disclosure is None:
        say(localized_prompt("launcher.multiplayer.noticeUnavailable") or _BEAMMP_REFUSAL)
        return None
    notice, choices = disclosure
    say(notice)
    try:
        answer = ask(choices)
    except (EOFError, OSError):
        return None                         # (no console to ask in: asked next time)
    answer = (answer or "").strip().casefold()
    if answer in ("h", "have", "have it", "have it already"):
        # (a player's own launcher in a folder of their own: they did not want a second one, Discord 2026-10-24)
        exe = apppaths.ask_path(t("launcher.multiplayer.pickLauncher", program=bmplaunch.EXE), "file",
                                lambda p: bmplaunch.remember(dd, p), ask=ask, say=say, name=bmplaunch.EXE)
        if exe:
            say(t("launcher.multiplayer.useLauncher", path=exe))
        else:
            say(t("launcher.multiplayer.noLauncher", program=bmplaunch.EXE))
        return exe
    if answer in ("d", "don't", "dont", "never"):
        bmplaunch.set_on_launch(user_dir, False)
        say("  Not installed, and not asked again. To use multiplayer later, turn on \"Start BeamMP with BeamNG.Earth\"")
        say("  in the game: Pause menu, Mods, BeamNG.Earth.")
        return None
    # A translated refusal or any other unrecognized input must leave setup untouched. Only "y" and whole words are
    # a yes: a bare "s" (Portuguese "sim", Spanish "sí") could be an English player's "skip" (the user, 2026-12-14).
    if answer not in ("y", "yes", "ja", "sí", "si", "oui", "はい", "예", "tak", "sim", "да", "так", "ano",
                      "是"):
        say(t("launcher.multiplayer.skipInstall"))
        return None
    import install
    ua = f"BeamNG.Earth/{install.version()}"
    if not IS_WIN:
        return bmplaunch.build_linux(dd, ua, say=lambda m: say("  " + m))
    exe = bmplaunch.download(dd, ua, say=lambda m: say("  " + m))
    if exe:          # (BeamMP's own installer sets the firewall up; started from here Windows asks once)
        say("  Windows Firewall may ask whether the BeamMP launcher may use the network: allow it, or multiplayer "
            "cannot connect.")
    return exe


def confirm_beammp(dd, user_dir, ask=None, approvals=None):
    """A BeamMP launcher saved by an older version (bmplaunch.unconfirmed), asked about once before it is used: in a
    window, else in this console. Yes keeps it, No leaves it out from then on (bmplaunch.refuse_launcher); not answered,
    it stays unused until the next start. Not asked while it is the one bmplaunch.find takes without the saved path."""
    import bmplaunch
    exe = bmplaunch.unconfirmed(dd)
    if not exe or not os.path.isfile(exe) or apppaths.same_dir(bmplaunch.find(dd, user_dir=user_dir), exe):
        return
    if not exe.isprintable() or len(exe) > apppaths.SHOWN_MAX or apppaths.in_user_folder(exe, user_dir):
        bmplaunch.refuse_launcher(dd, exe)
        say(f"  BeamMP launcher {exe!r}: not used (it is in the game's user folder, or its name cannot be shown)")
        return
    text = apppaths.ASK_BEAMMP.format(path=exe)
    got = (approvals or apppaths.Approvals(dd, run=os.getpid())).ask(f"beammp:{exe}", text, keep=False)
    if got == "none" and sys.stdin and sys.stdin.isatty():
        try:
            got = "yes" if (ask or input)(f"{text}\n\n  Allow this? [y/N] ").strip().casefold() in ("y", "yes") else "no"
        except (EOFError, OSError):
            pass
    if got == "yes":
        bmplaunch.keep_launcher(dd, exe)
    elif got == "no":
        bmplaunch.refuse_launcher(dd, exe)
        say(f"  BeamMP launcher {exe}: not used from now on (--beammp-launcher PATH uses it again)")
    else:
        say(f"  BeamMP launcher {exe}: not used until it is confirmed (--beammp-launcher PATH confirms it)")


def allow_addon(name, dd=None):
    """--allow-addon OWNER/NAME: the player's permission to run that GitHub repository's add-on program, kept as a Yes in
    the window outside the game is (apppaths.Approvals)."""
    key = apppaths.addon_key(name.strip())
    if key is None:
        say(f"  --allow-addon: {name!r} is not a GitHub repository (OWNER/NAME)")
        return
    try:
        apppaths.Approvals(dd or data_dir(), run=os.getpid()).allow(key)
    except OSError as e:
        say(f"  --allow-addon: could not be saved ({e})")
        return
    say(f"  Add-on program from github.com/{name.strip()}: allowed to run (kept for the next starts)")


def beammp_up(user_dir, build, args, launch=None):
    """BeamMP for multiplayer (bmplaunch.py): the official BeamMP launcher started before the game (it updates BeamMP's
    mod in the game, which then connects to it). Returns its process (stopped with the server), or None. Whatever the
    launch mode (launch: gameinstall.Launch): BeamMP never starts the game (--no-launch) and uses the game's user
    folder (a start without Steam on Windows names it to both: -userpath / --user-path)."""
    import bmplaunch
    if getattr(args, "no_beammp", False):
        return None
    if under_wine() or (not IS_WIN and build == "proton"):
        row(t("launcher.label.multiplayer"), "BeamMP not started with the Windows build under Proton / Wine (start it yourself)")
        return None
    if bmplaunch.running():
        row(t("launcher.label.multiplayer"), t("launcher.multiplayer.running"))
        return None
    dd = data_dir()
    own = apppaths.saved_game_dir()
    outside = (launch.install.store != "steam") if launch is not None and launch.install else \
        bool(own and not apppaths.in_steam_library(own))
    if not IS_WIN and outside:
        # (BeamMP's launcher looks for the game in Steam's libraries only on Linux, and has no option for a folder; it
        # does not need Steam running: a Steam library's copy started without Steam still has multiplayer)
        row(t("launcher.label.multiplayer"), "BeamMP not started: on Linux BeamMP needs BeamNG.drive in a Steam library for now (its "
                           "launcher finds the game only there). Single player works as usual.")
        return None
    if not bmplaunch.on_launch(user_dir, dd):
        row(t("launcher.label.multiplayer"), "BeamMP not started (turned off: BeamNG.Earth settings, \"Start BeamMP with BeamNG.Earth\")")
        return None
    if getattr(args, "beammp_launcher", None):
        if bmplaunch.remember(dd, args.beammp_launcher):
            say(f"  BeamMP launcher: {bmplaunch.remembered(dd)} (kept for the next starts)")
        else:
            say(f"  --beammp-launcher: no {bmplaunch.EXE} at {args.beammp_launcher}")
    else:
        confirm_beammp(dd, user_dir)
    mine = bmplaunch.remembered(dd)
    if mine and apppaths.in_user_folder(mine, user_dir):
        bmplaunch.forget_launcher(dd)
        say(f"  BeamMP launcher {mine}: not used, it is in the game's user folder; move it elsewhere")
    exe = bmplaunch.find(dd, user_dir=user_dir)
    if exe and not IS_WIN and bmplaunch.rebuild_due(dd) and exe == os.path.join(dd, "beammp", bmplaunch.EXE):
        if beammp_disclosure(False) is None:
            say(localized_prompt("launcher.multiplayer.noticeUnavailable") or _BEAMMP_REFUSAL)
        else:
            import install      # (the previously approved system build is too old for BeamMP's mod)
            exe = bmplaunch.build_linux(dd, f"BeamNG.Earth/{install.version()}", say=lambda m: say("  " + m)) or exe
    if not exe:
        exe = beammp_install(user_dir, dd)
    if exe and not IS_WIN:
        too_old = bmplaunch.system_too_old(exe)
        if too_old:
            row(t("launcher.label.multiplayer"), f"BeamMP cannot start: {too_old}")
            return None
    if not exe:
        row(t("launcher.label.multiplayer"), t("launcher.multiplayer.notInstalled"))
        return None
    log_path = os.path.join(dd, "logs", "beammp-launcher.log")
    proc = bmplaunch.start(exe, user_dir, log_path,
                           user_path=bool(IS_WIN and launch is not None and launch.mode == "direct"))
    timeout = getattr(args, "beammp_wait", 30.0)
    try:
        row(t("launcher.label.multiplayer"), f"starting BeamMP (up to {timeout:g}s; --no-beammp skips this) ...")
        ready = bmplaunch.wait_ready(proc, timeout=timeout)
    except BaseException:
        bmplaunch.stop(proc)
        raise
    if not ready:
        bmplaunch.stop(proc)
        row(t("launcher.label.multiplayer"), f"BeamMP did not become ready; continuing in single player. "
                           f"Use --beammp-wait for a longer wait, or --no-beammp to skip it. "
                           f"Logs: {log_path}; {os.path.join(os.path.dirname(exe), 'Launcher.log')}")
        return None
    try:
        version = bmplaunch.log_version(bmplaunch.read_log(log_path, exe))
        row(t("launcher.label.multiplayer"), f"BeamMP{' v' + version if version else ''} ready: in the game, Multiplayer, then a server "
            "running BeamNG.Earth")
        support_notice(multiplayer=True)
    except BaseException:
        bmplaunch.stop(proc)
        raise

    def watch():                            # (a launcher too old for BeamMP's current mod: said once, plainly)
        for _ in range(60):
            time.sleep(5)
            if proc.poll() is not None:
                return
            if bmplaunch.log_too_old(bmplaunch.read_log(log_path, exe)):
                if not IS_WIN and exe == os.path.join(dd, "beammp", bmplaunch.EXE):
                    bmplaunch.save_settings(dd, rebuild=True)
                    problem("BeamMP's launcher built here is older than BeamMP's mod (\"Invalid lua communication\").",
                            "It is built again from BeamMP's newest source at the next start of BeamNG.Earth.")
                    return
                problem(f"BeamMP's launcher{' v' + version if version else ''} ({exe}) cannot talk to BeamMP's mod in "
                        "the game (\"Invalid lua communication\" in its log): it is older than the mod it downloaded.",
                        "Update BeamMP's launcher (on Linux: build the latest from github.com/BeamMP/BeamMP-Launcher)."
                        " Multiplayer will not work until then; single player is not affected.")
                return
    try:
        threading.Thread(target=watch, daemon=True, name="beammp-watch").start()
    except BaseException:
        bmplaunch.stop(proc)
        raise
    return proc


def run(args):
    import install
    title(f"BeamNG.Earth {install.version()}")
    if getattr(args, "allow_addon", None):
        allow_addon(args.allow_addon)
    support_notice()
    pick = overture_pick(args)          # (decided while the start goes on; every server of this session gets it)
    if update_at_start(args):           # the new copy runs now (in its own window)
        return
    memory_notice()                     # (8 GB or less: what to expect; never stops the start)
    wine = under_wine()
    build = "native"
    if args.user_dir:
        user_dir = args.user_dir
        build = args.build or "native"
    elif not IS_WIN:
        build, user_dir = linux_build(args.build)
    else:
        user_dir = user_folder()
    tool = steam_compat_tool() if not IS_WIN and not args.user_dir else None
    if not args.user_dir and build != "proton":
        # the player's own -userpath in Steam's launch options: the game uses that folder whatever we pass, so the
        # mod and the world's files go there too (GitHub #770; Discord 2026-11-05: "the fix was removing the custom
        # launch option from steam")
        own = steam_user_path(steam_launch_options())
        if own and not apppaths.same_dir(own, user_dir):
            row(t("launcher.label.gameFolder"), f"{own}  (your Steam launch options' -userpath)")
            user_dir = own
    steam_args = ({}, [], [])
    if not IS_WIN:
        line = steam_launch_options()
        if line:
            steam_args = split_launch_options(line)
            if any(steam_args):
                row(t("launcher.label.steamOptions"), line)
        gpu_env, gpu_note = gpu_plan(args.gpu, environ=dict(os.environ, **steam_args[0]))
        if gpu_env:
            os.environ.update(gpu_env)      # the server inherits them too (its own GPU work: earthfast's compute)
        if gpu_note:
            row("GPU", gpu_note)
    row(t("launcher.label.gameFolder"), user_dir + ("  (the Windows build, Proton)" if build == "proton" else "")
        + (f"  (Steam compatibility tool: {tool})" if tool else ""))       # (which was read: GitHub #56)
    # the world server's options through earthd's own parser, before anything starts (tq259 round 7, design review
    # r259g F5): a command earthd refuses, or its --help, is printed here as earthd would, and nothing is read,
    # installed or prepared for a server that would never serve
    served = server_options(user_dir, args.extra[1:] if args.extra[:1] == ["--"] else args.extra)[0]
    if served.refused is not None:
        print(served.refused, end="" if served.refused.endswith("\n") else "\n")
        sys.exit(served.status)
    running = game_still_running()
    if getattr(args, "game_dir", None):
        if args.game_dir.strip().strip('"').lower() == "default":
            apppaths.set_game_dir("default")
            row(t("launcher.label.game"), "found as before (the chosen folder forgotten)")
        elif apppaths.set_game_dir(args.game_dir):
            row(t("launcher.label.game"), f"{apppaths.saved_game_dir()} (kept for the next starts)")
        else:
            say(f"  --game-dir: BeamNG.drive is not in {args.game_dir}")
    # the copy and the launch mode, before anything starts (gameinstall.py; asks when several copies are found)
    launch = resolve_launch(args, user_dir, build, can_ask=not (args.no_game or running or wine))
    if not running:
        install.clear_reload_files(user_dir)
    reload_game = False
    first_read = None
    if not args.keep_mod:
        # (the first start's settings read, now: the mod's texture plan and that start share one cliff choice, the
        # served folder's, tq259 round 7, design review r259g F2)
        first_read, plan_env = first_start(user_dir, served)     # (one cliff freeze with it: round 16, r259t P3-3)
        status = install.install_mod(user_dir, True, dry_run=False, quiet=True, game_running=running, env=plan_env)
        # the game read its mod list without this copy: its Lua is reloaded once the server runs (install.py)
        reload_game = running and status in ("updated", "installed", "enabled")
        row(t("launcher.label.mod"), {"current": t("launcher.mod.current"), "enabled": t("launcher.mod.enabled"), "updated": t("launcher.mod.updated"),
                    "installed": t("launcher.mod.installed"), "kept": t("launcher.mod.kept")}.get(status, status or ""))
        # the sky's haze from above the atmosphere (the 3D map from orbit; skypatch.py): from the game's own shader
        try:
            import skypatch
            sky = skypatch.apply(game_install_dir(), os.path.join(user_dir, "mods", "unpacked", install.MOD_NAME),
                                 os.path.join(apppaths.data_dir(), "skypatch"), user_dir)
            if sky == "patched":
                row(t("launcher.label.sky"), "the view from orbit fixed (two lines of the game's sky shader; original kept; the game "
                           "builds its shaders again once)")
        except Exception as e:      # (never in the way of a start)
            row(t("launcher.label.sky"), f"not patched ({type(e).__name__}: {e})")
    extra =args.extra[1:] if args.extra[:1] == ["--"] else args.extra
    port = served.args.port     # (earthd's parse: "--po 1" is its --port too, round 7 F5)
    own_extra = list(extra)             # (the player's own server options; the cache folder below, again at a restart)
    cache_given = served.args.cache_dir     # (the folder --clear-cache clears: earthd's parse, round 7 own pass)
    if served.args.cache_dir is None:      # (the player gave none, in any form earthd takes)
        try:
            cache = cache_dir_arg(args.cache_dir)
        except OSError as e:
            problem(f"the download cache folder {args.cache_dir} cannot be made ({e}).",
                    "Pick another folder (--cache-dir PATH), or --cache-dir default.")
            sys.exit(1)
        if cache:
            extra = ["--cache-dir", cache] + extra
            cache_given = cache
            row(t("launcher.label.downloadCache"), cache)
    if server_port_busy(port):
        problem(f"another BeamNG.Earth world server is already running (port {port} is in use), maybe "
                "left over from an earlier start.",
                "Close its window (or end 'BeamNG.Earth' in the task manager), then start again.")
        sys.exit(1)
    if getattr(args, "clear_cache", False):
        clear_cache(cache_given)
    log_path = os.path.join(data_dir(), "logs", "server.log")
    starts = []
    limiter = _srvrestart().Limiter()   # (its restarts so far go to each server: it refuses one past the limit)

    def start():                # (again for the settings page's "Restart world server": the game runs then)
        starts.append(True)
        rel = pick.release() if pick is not None else None      # (decided at the first start; the same after it)
        if len(starts) == 1:
            if rel:
                row(t("launcher.label.mapData"), f"Overture {rel} ({pick.why})")
            return start_server(user_dir, extra, log_path, game_running=bool(running), restart_times=limiter.times,
                                overture_release=rel, read=first_read)
        return start_server(user_dir, restart_extra(own_extra, extra), log_path, game_running=True,
                            restart_times=limiter.times, overture_release=rel)
    server = RestartingServer(start, port, log_path, limiter=limiter)
    beammp = None
    patch_stop = threading.Event()
    patch_thread = None
    try:
        row(t("launcher.label.worldServer"), t("launcher.server.starting"))
        row(t("launcher.label.serverLog"), log_path)
        row(t("launcher.label.telemetry"), "anonymous, no location: as chosen on the game's welcome page, nothing before that "
            "(BNE_TELEMETRY=off turns it off)" if reports_on(served.args) else "off")
        # The game starts as early as it can (GAME_FIRST): the world server starts beside it, while BeamMP and the game
        # start (the mod connects to it when it listens, and retries until then; the game takes far longer to reach its
        # menu). Waited for in turn, the server's start, BeamMP's and the game's added up to ten seconds of a start on a
        # Windows PC (a player: "a week ago ... within 2 seconds it was asking what render ... now its closer to 10
        # seconds", Discord 2026-11-12). BeamMP still before the game: its launcher puts BeamMP's mod in place before
        # the game reads its mods. A server that cannot start is said as before; the game is then already open.
        early = GAME_FIRST and not args.no_game and not running
        followed = []

        def follow_server():            # (once: while start_game watches the start, or after it)
            if not followed:
                followed.append(True)
                server_up(server, log_path, port, game_started=True)
        if not early:
            server_up(server, log_path, port, game_started=False)
        try:
            beammp = None if args.no_game else beammp_up(user_dir, build, args, launch)
        except OSError as e:
            # (multiplayer is optional: a damaged BeamMP launcher folder, WinError 1392 "the file or directory is
            # corrupted and unreadable", stopped the app before the game started, GitHub #282)
            row(t("launcher.label.multiplayer"), f"BeamMP not started ({e}); if this repeats, delete the BeamMP-Launcher folder in "
                               "%LOCALAPPDATA% (BeamNG.Earth downloads it again)")
            beammp = None
        if args.no_game:
            say()
            say(t("launcher.game.manualStart"))
            wait_server(server)
            return
        watch_game_log(user_dir, time.time() - 5)
        if running:
            if IS_WIN and windowless_game():
                problem("a BeamNG.drive process is running in the background without a window (left over from a "
                        "game that crashed or did not close?), so the game cannot start.",
                        "Open Task Manager (Ctrl+Shift+Esc) > Details, end every BeamNG.drive.x64.exe, then start "
                        "BeamNG.Earth again.")
            if not reload_game:
                row(t("launcher.label.game"), t("launcher.game.alreadyRunning"))
            elif install.reload_running_game(user_dir):
                row(t("launcher.label.game"), "already running: reloaded its Lua so it loads the mod")
            else:
                row(t("launcher.label.game"), "already running: it loads the mod on its next start")
            proc = None
        else:
            if wine:
                say("(under Wine / Proton: on Linux the AppImage runs the server natively, faster)")
            clear_level_flag(user_dir)
            started_at = time.time()
            proc = start_game(not args.no_gcpatch, build, args.gfx, user_dir, steam_args,
                              meanwhile=follow_server if early else None, launch=launch)
            if started_with_shader_flag(proc):      # (what the launcher did; whether the game honoured it: unchecked)
                row("Shader cache", f"the launcher passed {SHADER_CACHE_FLAG}")
            if user_dir and not args.no_gcpatch:
                try:
                    optional = optional_patches(pick_cache_dir(None, extra))
                except Exception:           # (never in the way of a start: then cloudctl counts as not switched on)
                    optional = optional_patches(None)
                watch_patch_status(user_dir, started_at,
                                   ("dtsmooth", "terfast", "cloudctl") if IS_WIN else tuple(ENGINE_PATCHES),
                                   optional=optional)
        if IS_WIN and not args.no_gcpatch:
            # the Windows game's engine patches, written into its memory once it runs (enginepatch.py: dtsmooth; off
            # with BNGEARTH_DTSMOOTH_WIN=0 or BNGEARTH_DTSMOOTH_OFF=1)
            try:
                import enginepatch
                patch_thread = threading.Thread(
                    target=enginepatch.attach, args=(user_dir,),
                    kwargs={"log": say, "with_cloudctl": True, "stop": patch_stop}, name="enginepatch", daemon=True)
                patch_thread.start()
            except Exception as e:      # (never in the way of the game)
                say(f"(engine patches: {e})")
            # ... and terfast (enginepatch_terfast.py: a terrain block swap's cell scans without their divisions;
            # off with BNGEARTH_TERFAST_WIN=0 or BNGEARTH_TERFAST_OFF=1)
            try:
                import enginepatch_terfast
                threading.Thread(target=enginepatch_terfast.attach, args=(user_dir,), kwargs={"log": say},
                                 name="enginepatch-terfast", daemon=True).start()
            except Exception as e:
                say(f"(engine patches, terfast: {e})")
        if early:
            follow_server()
        say()
        say(t("launcher.game.freeroam"))
        say()
        if wait_for_game(proc, server):
            row(t("launcher.label.game"), t("launcher.game.closed"))
    finally:
        patch_stop.set()
        if patch_thread is not None and patch_thread.ident is not None:
            patch_thread.join(5)        # (its last cloud restore; never holds up the close for long)
        if beammp is not None:
            import bmplaunch
            bmplaunch.stop(beammp)
        stop_server(server)


ORPHAN_EXIT = 3             # a spawned worker's exit code when its server process ended before it started (not 0:
#                             the worker did no work; not 1: Python's own for a traceback)
ERROR_ACCESS_DENIED = 5
PARENT_GONE_WAIT_MS = 2000  # a server process being ended is waited for this long before it is taken for alive


def _fork_parent_pid(argv):
    """The parent's process id in a spawned worker's command line ("--multiprocessing-fork parent_pid=N
    pipe_handle=H", multiprocessing.spawn), None when it is not one or names no parent."""
    from multiprocessing import spawn
    if not spawn.is_forking(argv):
        return None
    for arg in argv[2:]:
        name, _, value = arg.partition("=")
        if name == "parent_pid":
            try:
                return int(value) or None
            except ValueError:
                return None
    return None


def _process_gone(pid, wait_ms=PARENT_GONE_WAIT_MS):
    """True only when process pid is known to have ended (or ends within wait_ms); False when it runs or nothing can
    be told. Windows: its handle opened and waited on, never os.kill (signal 0 there is CTRL_C_EVENT, sent to the
    process's console group); elsewhere os.kill's signal 0 (a probe: nothing is sent)."""
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        import _winapi
        synchronize = 0x00100000
        try:
            h = _winapi.OpenProcess(synchronize, False, pid)
        except OSError as e:
            return getattr(e, "winerror", None) == 87       # (ERROR_INVALID_PARAMETER: no process of that id)
        try:
            return _winapi.WaitForSingleObject(h, int(wait_ms)) == _winapi.WAIT_OBJECT_0
        except OSError:
            return False
        finally:
            _winapi.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def _from_handle_copy(exc):
    """Was exc raised by the spawned worker's copy of its parent's pipe handle: the innermost frame of its traceback
    multiprocessing's reduction.duplicate or spawn.spawn_main itself (the handle calls are C), not anything later in
    the worker's start (its preparation, its unpickling, its job)?"""
    tb = exc.__traceback__
    if tb is None:
        return False
    while tb.tb_next is not None:
        tb = tb.tb_next
    code = tb.tb_frame.f_code
    where = (os.path.basename(code.co_filename), code.co_name)
    return where in (("reduction.py", "duplicate"), ("spawn.py", "spawn_main")) and \
        os.path.basename(os.path.dirname(code.co_filename)) == "multiprocessing"


def spawned_child():
    """multiprocessing.freeze_support(): in the packaged app, a worker process the server spawned runs its job here and
    exits. One failure is handled, every other is raised as before: a worker started just as its server process was
    ended cannot copy the server's pipe handle. That is an OSError with winerror 5 ("Access is denied") raised by the
    handle copy in spawn_main (_from_handle_copy) while the parent process named in the command line is gone
    (_process_gone). It leaves one line, not a traceback that reads like an error of its own, and exits ORPHAN_EXIT:
    nonzero, the worker did nothing (nobody is left to read the code; a live parent's pool would see a dead worker
    either way)."""
    try:
        multiprocessing.freeze_support()
    except OSError as e:
        if getattr(e, "winerror", None) != ERROR_ACCESS_DENIED or not _from_handle_copy(e):
            raise
        parent = _fork_parent_pid(sys.argv)
        if parent is None or not _process_gone(parent):
            raise
        try:
            sys.stderr.write("worker process: its server process ended before it started; exiting\n")
            sys.stderr.flush()
        except Exception:
            pass
        sys.exit(ORPHAN_EXIT)


if __name__ == "__main__":
    spawned_child()                         # the server's worker processes in the packaged app
    main()
