#!/usr/bin/env python3
"""Start the BeamNG.Earth world server with the recommended options (Windows and Linux).

    python start.py                 start the server (leave the window open while you play)
    python start.py --keep-mod      leave the game's copy of the mod as it is (by default a copy that differs
                                    from this folder's, an older version, is replaced: one zip, one version)
    python start.py -- --verbose    anything after -- goes to server/earthd.py as is

It uses the Python in .venv (made by install.py) and the BeamNG.drive user folder install.py found.
"""

import argparse
import os
from functools import cache
import subprocess
import sys

import install

ROOT = install.ROOT
EARTHD = os.path.join(ROOT, "server", "earthd.py")

# The recommended options. Ones the server does not know (an older or newer server) are left out.
RECOMMENDED = [
    ("--deshadow", "full"),
    ("--near-visual", "detail"),
    ("--airports", "on"),
    ("--sea", "on"),
    ("--trees", "on"),
    ("--buildings", "on"),
    ("--gas-stations", "on"),
]


def server_flags(py):
    r = subprocess.run([py, EARTHD, "--help"], capture_output=True, text=True, errors="replace", cwd=ROOT)
    if r.returncode != 0:
        install.fail("the server does not start:\n" + (r.stderr or r.stdout).strip() +
                     "\n  Run the installer again: python install.py")
    return r.stdout


@cache
def _native():
    # The source installer can invoke us outside the server's venv.
    here = os.path.join(ROOT, "server")
    if here not in sys.path:
        sys.path.insert(0, here)
    if "fast" in sys.modules:
        import fast
        fast.require(703, "source supervisor")
    import earthfast
    if getattr(earthfast, "VERSION", 0) < 703 or getattr(earthfast, "SOURCE_SUPERVISOR_ABI", None) != 1:
        raise RuntimeError("source supervisor needs SOURCE_SUPERVISOR_ABI 1, rebuild with python3 tools/build_native.py")
    return earthfast


def has_flag(help_text, flag):
    return _native().source_flag(help_text, flag)


def main():
    ap = argparse.ArgumentParser(description="Start the BeamNG.Earth world server with the recommended options.")
    ap.add_argument("--update-mod", action="store_true", help="(the default now) copy the mod into the game when it differs")
    ap.add_argument("--keep-mod", action="store_true", help="leave the game's copy of the mod as it is")
    ap.add_argument("--user-dir", help="BeamNG.drive user folder (default: the one install.py found)")
    ap.add_argument("--yes", "-y", action="store_true", help="with --update-mod: replace the installed mod without asking")
    ap.add_argument("extra", nargs=argparse.REMAINDER, help="after --: more options for server/earthd.py")
    args = ap.parse_args()

    cfg = install.load_config()
    user_dir = args.user_dir or cfg.get("user_dir")
    if not user_dir:
        found = install.candidate_user_dirs()
        user_dir = found[0] if found else None
    if not user_dir:
        install.fail("no BeamNG.drive user folder known. Run the installer first: python install.py")

    install_now = not args.keep_mod     # (after the first start's settings read below: one cliff choice, round 7)

    py = install.venv_python()
    if not os.path.isfile(py):
        install.fail("the server's Python environment (.venv) is missing. Run the installer first: python install.py")
    try:
        with open(install.REQ_STAMP, encoding="utf-8") as f:
            stamped = f.read().strip()
    except OSError:
        stamped = None
    if stamped != install.requirements_hash():
        install.say("Python packages: checking the server's packages ...")
        install.setup_venv(dry_run=False)

    help_text = server_flags(py)
    mod_dir = user_dir      # (the game's folder, where install_mod put the mod: the cliff preparation's, own pass)
    # anonymous usage reports (server/telemetry.py), as the app's launcher: BNE_TELEMETRY=off turns them off
    telemetry = os.environ.get("BNE_TELEMETRY", "on").lower() not in ("off", "0", "false", "no") \
        and not os.environ.get("CI")        # (never the CI's or a test's servers: they are not players)
    cmd, user_dir, extra, skipped, refused = server_command(py, user_dir, args.extra, help_text, telemetry)
    if refused is not None:     # (earthd's error or --help, printed as earthd would; nothing read or prepared: F5)
        print(refused[0], end="" if refused[0].endswith("\n") else "\n")
        sys.exit(refused[1])

    base_env = dict(os.environ)
    pick = overture_pick(extra)     # (the map data's release: decided once, while the start goes on)
    # the first start's environment, its one settings read: the lines below, the mod's texture plan and that start
    # (run_restarting) all use it, no separate banner read (tq259 round 7, design review r259g F2)
    first = server_env(user_dir, base_env, ())     # (the map release added at the start: run_restarting waits for it)
    experimental = first[1]
    # a new version unzipped over (or next to) the old one: the game gets this folder's mod, the server this
    # folder's packages, without running the installer again (2026-10-15: easy setup)
    if install_now:
        install.install_mod(mod_dir, True, dry_run=False, env=install_env(first[0], cmd[4:]))

    install.say(f"BeamNG.Earth {install.version()}: starting the world server")
    install.say(f"  BeamNG.drive user folder: {user_dir}")
    if experimental:
        install.say("  Experimental features on (the settings page): " + ", ".join(experimental))
    from launcher import reports_on, server_profile
    on = reports_on(server_profile("", cmd[2:]).args, env=base_env)    # (earthd's rule on the final argv and the
    install.say("  Telemetry: " + ("on: anonymous player count and data-source load, no location "    # child's env)
                                    "(BNE_TELEMETRY=off turns it off)" if on else "off"))
    if skipped:
        install.say(f"  (this server version has no {', '.join(skipped)}; left out)")
    install.say("  Leave this window open while you play; close it (or press Ctrl+C) to stop the server.")
    install.say("  Now start BeamNG.drive and pick the 'BeamNG.Earth' level in Freeroam.")
    log_path = server_log_path(rotate=False)
    if log_path:
        install.say(f"  Server log: {log_path}")
    install.say("")
    try:
        sys.exit(run_restarting(cmd, user_dir, base_env, pick=pick, mod_dir=mod_dir, first_env=first))
    except KeyboardInterrupt:
        sys.exit(0)


def server_command(py, user_dir, args_extra, help_text, telemetry=False):
    """(cmd, profile, extra, skipped, refused): the server's command for this start, the user folder it serves and the
    player's options as given (launcher.server_profile: the final argv, "--telemetry on" appended when telemetry, this
    server has the flag and the parsed options neither say --offline nor give --telemetry, parsed with earthd's own
    option table, nothing of the player's rewritten: tq259 round 7, design review r259g F5; the start's settings read,
    the lines below and every restart use the profile), the recommended flags this server version does not have, and
    (text, status) when earthd would refuse the command or answer its --help instead of serving (profile None then)."""
    return _native().source_command(sys.modules[__name__], py, user_dir, args_extra, help_text, bool(telemetry))


def install_env(server_env_, options=()):
    """This process's environment with the first start's frozen cliff choice (cliffsettings.CHOICES_ENV) when it has
    one: the mod's texture plan takes that choice, never a read of its own (round 7, design review r259g F2); no
    inherited choice when that start froze none: the defaults ("{}") then, never a fall-through to an inherited
    START_ENV (round 9, Codex r259n P3 #6; round 8, r259j #6); the preparation's offline flag when earthd's parse of
    the child's options says --offline (round 8, r259j #4c)."""
    env = dict(os.environ)
    _native().source_install(env, server_env_, options)
    return env


def run_restarting(cmd, user_dir, base_env, run=None, limiter=None, pick=None, mod_dir=None, first_env=None):
    """Run the server (run_logged), and again with the same options when it exits asking for it (srvrestart.EXIT_CODE:
    the settings page's "Restart world server"), each time in an environment made anew from base_env with the settings
    read again (server_env: the Experimental switches, the ground grid), at most srvrestart.MAX_RESTARTS in WINDOW_S
    (the server is told its restarts so far and refuses one past it). Any other exit code is returned. pick: the map
    data's release (overturepick.Pick), the same for every start of this run (server_env). user_dir: the folder the
    server serves (its settings); mod_dir: the game's, where the mod is (the cliff preparation; default user_dir).
    first_env: the first start's (env, ids) when main made it already (its one read; the banner and the mod's plan)."""
    return _native().source_run(sys.modules[__name__], cmd, user_dir, base_env, run or run_logged,
                                limiter or _srvrestart().Limiter(), pick, mod_dir or user_dir, first_env)


def _prep_offline(env, options):
    """The cliff preparation's offline flag (clifftextures.OFFLINE_ENV = "1" when earthd's parse of the child's options
    says --offline; tq259 round 8, Codex r259j #4c): put into the preparation's env, popped before the child starts."""
    _native().source_offline(env, options)


def _srvrestart():
    here = os.path.join(ROOT, "server")
    if here not in sys.path:
        sys.path.insert(0, here)
    import srvrestart
    return srvrestart


def overture_pick(extra):
    """The map data's Overture release for this run (server/overturepick.py), started now in a thread of its own: the
    first start takes it (waiting overturepick.PICK_S from now at most), every restart the same. None: the server's
    own default."""
    try:
        here = os.path.join(ROOT, "server")
        if here not in sys.path:
            sys.path.insert(0, here)
        import overturepick
        from launcher import options_cache, server_profile     # (earthd's parse, not their text: round 7 own pass)
        if server_profile("", list(extra)).refused is not None:
            return None     # (a command earthd refuses never serves: no Pick; main exits first, round 8 #3)
        import apppaths         # (earthd's rules: the last --cache-dir, relative to its folder ROOT, else the saved one)
        saved = apppaths.app_settings().get("cacheDir")
        default = saved if isinstance(saved, str) and saved else apppaths.default_cache_dir()
        return overturepick.Pick(*options_cache(extra, default))
    except Exception:
        return None


def server_env(user_dir, base_env, times=(), overture_release=None):
    """(the server's environment, the Experimental ids on): base_env with the settings page's start-time settings as
    the app's launcher applies them (the Experimental switches, the ground grid, the Ground's source: a variable set by
    hand wins), marked
    as a server this script starts again when it asks (srvrestart.supervisor_env, from what was applied)."""
    return _native().source_env(sys.modules[__name__], user_dir, base_env, times, overture_release)


def experimental_env(user_dir, env, settings=None):
    """The settings page's Experimental switches (server/experimental.py) into env before the server starts, as the
    app's launcher does (launcher.experimental_env): its modules read them at import, in every process alike. Returns
    the ids turned on (the defaults' when the file cannot be read)."""
    return _native().source_experiments(user_dir, env, settings)


def server_log_path(rotate=True):
    """The server's log file: the launcher's (apppaths.data_dir()/logs/server.log, the downloaded app's), with the last
    two runs kept beside it (rotate: moved aside now, for a run about to start); None when its folder cannot be made.
    (Tann2019, 2026-11-05: a source run's log was only in its console window, which cannot be copied from easily.)"""
    try:
        import apppaths
        path = os.path.join(apppaths.data_dir(), "logs", "server.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except (ImportError, OSError):
        return None
    if not rotate:
        return path
    try:                                # (the launcher's keep_previous_log: server.log.1, .2)
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            if os.path.isfile(path + ".1"):
                os.replace(path + ".1", path + ".2")
            os.replace(path, path + ".1")
    except OSError:
        pass                            # (still open somewhere: overwritten)
    return path


def run_logged(cmd, log_path, env=None):
    """Run the server (in env, default this process's), its output shown here as before and written to log_path too;
    its exit code."""
    env = dict(os.environ if env is None else env)
    if not log_path:
        return subprocess.call(cmd, cwd=ROOT, env=env)
    env["PYTHONUNBUFFERED"] = "1"       # (lines as they come, not in blocks through the pipe)
    try:
        log = open(log_path, "wb")
    except OSError:
        return subprocess.call(cmd, cwd=ROOT, env=env)
    with log:
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = getattr(sys.stdout, "buffer", None)
        try:
            for line in iter(proc.stdout.readline, b""):
                log.write(line)
                log.flush()
                if out is not None:
                    out.write(line)
                    out.flush()
        except KeyboardInterrupt:       # (Ctrl+C reaches the server too: it stops, its last lines still logged)
            for line in proc.stdout:
                log.write(line)
            raise
        finally:
            proc.stdout.close()
        return proc.wait()


if __name__ == "__main__":
    main()
