#!/usr/bin/env python3
"""Before and after an Earth change: every junction of a set (server/evals/junctions.json) drawn by server/evals/earth_view.py from two Earth
trees, one picture per junction and a report of what moved, so a change shows where it lands and where it should not.

    python server/evals/earth_eval.py --before . --after . --out eval-out
    python server/evals/earth_eval.py --before ... --after ... --out eval-out --only popoli_sr17_aldo_moro,yokohama
    python server/evals/earth_eval.py --before ... --after ... --out eval-out --at 42.1779,13.8246 --radius 40     (a point of its own)

Each junction is built twice in its own folder (<out>/<name>/before, <out>/<name>/after; earth_view --dump, its own process
per tree, Earth's plan cache off), then:

  <out>/<name>.png      3 x 2: the before views in the top row, the after views under them; by default the overview (1 km
                        round the point in 3D from the south-west, the after one with the ground that rose red and the ground
                        that fell blue, ev.CHANGED_M or more), the close-up from above and from the south-west; the verdict
                        in the title
  <out>/<name>_diff.png the close-up's change seen from straight above: red where the surface rose, blue where it fell, grey
                        where something else is there (a road where the ground was, a deck gone), white where it is the same;
                        and its key with the numbers
  <out>/report.md       one row per junction: same / changed, how much of the surface changed what it is, how far the
                        ground, the roads, the decks and the rails moved (max and 99th percentile, m), and the geometry
                        checks' counts before -> after (earth_checks: vehicles hitting a road or rail not their own, crossings
                        at different levels whose meshes cut each other, in the close-up and in the 1 km overview); a
                        junction where one grows is "worse" whatever else
  <out>/<name>/<side>/view_drivability.json  each built side's roads measured in its own process by earth_drivability.py
                        (score, steps, parts, tracks signature; the report's Drivability table compares the sides)
  <out>/report.json     the same numbers

A junction is "same" when nothing moved more than SAME_M, "minor" when no more than MINOR_KIND of it changed what it is and nothing
moved more than MINOR_M (a rebuild's noise), else "changed". --fail-on-change exits 1 when one did, or got worse, that
is not in --expect (the junctions the change is about). --fail-fast stops at the first red junction (an error, a vehicle
hitting, meshes cutting) and an after side's build at its first infeasible system, Python error or failed allocation, one
junction at a time; with --history <json> the junctions red last time run first, the quickest first. --before-from <a former run's out> takes the before sides from
that run as they are (an upstream capture made once: python server/evals/earth_eval.py --before <upstream tree> --after <tree>
--out <capture> --labels upstream,latest; then each run --before-from <capture>, only the after tree built), and
server/evals/eval_page.py makes one page of a run. --reuse draws from the data a former run left (no build). In
--mode iteration a side that builds longer than SIDE_LIMIT_S (10 minutes, counted from its process's start) is stopped
with its processes and the junction is timed out: an error row "timeout after N s", the run exits 1, and
junction_page.py lists it under Timed out (invariant 13). A build fetches the map data the cache lacks, as the game
does. An after side that stopped at a 3D block with no answer has what contradicts there searched
(<out>/<name>/after/conflict.log, server/evals/block_conflict.py): Earth names only where. Both modes record the
py-spy profile of each built after side by default (#814): the report row links `<name>/after/profile.txt`. A missing
py-spy stops the run at the start, before the lock (`pip install py-spy`); if its recording fails during a build, the
row notes it (`no profile: ...`) without failing the junction. The build seconds are read before py-spy's finish wait.
--history defaults to one shared file `~/earth-evals/history.json` (not `<out>/history.json`) so a fresh --out keeps
the failed-last-time ordering; writes merge under a lock beside the file and replace it atomically (two runs ending
together keep both entries).

--mode iteration (#900) is the run while working on a change, bounded by --iteration-limit (10 minutes for the whole
run, counted from when it has the heavy-run lock). It runs the junctions the change is about (--expect, or --only;
all when neither), likeliest to fail first (--history). Each junction gets one outcome for this tree: ok, failed (with
its reason) or cut (the deadline stopped that very step); the first failed or cut step decides it and later steps for
it are skipped (no drivability read after a failed build). The 3D blocks are solved alone first
(server/evals/solve_check.py), the blocks that failed last time for the junction (from --history, else
--solve-baseline) first, then the blocks under the site, then the rest, stopping at the first block with no answer;
their failed block's id is stored in --history and the solve_check baseline. Meshes are built only when they solve. Against main's last result (--baseline, a
report.json of a run on main; --solve-baseline, a solve_check --out json, optional: without it a failed block has "no
result on main"): worse only when main has an ok result for the junction and this tree failed or measured worse (a
higher check count, a missing or failed drivability read, a higher drivability score or more steps, an after side over
the build gate); a failure where main failed too is "fails on main too", a junction main has no result for is "no
result on main"; neither is worse and neither stops the run early, but the run still exits 1 when this tree failed.
Only a worse junction stops the run early. A side timed out at its own limit is a failure. Every step (each side's
build, the wait for free memory, the drivability read) takes its limit from the time left; a step stopped by the
deadline makes the run a cut: it says what it was waiting on, exits 1 and is never written to --history. Every ok or
failed outcome is written to --history, the solve stage's included. A failed block's conflict search is not run (its
command is printed to run by hand). At the end the stage reached and the junctions not run are printed. An iteration
run takes the machine's heavy-run lock in the queue like any other heavy run (server/tests/heavylock.py; a full eval
build gives a queued run its turn between junctions, not inside one yet).

--mode full (#900) is the run that posts results for a change's pull request: no side limit and no run limit, every
junction built and measured to completion or its own error, one failure never stopping the others; one junction at a
time. An exception in one junction is that row's failure; the others go on and the table is always posted. A missing
or failed before side is not our failure: this tree is built and judged on its own and the row says there is no
upstream capture. Each junction's result is written to `<out>/results/<name>.json` as it ends, and `<out>/full-state.json`
records the after tree's state: its HEAD commit, plus a digest of its changes to tracked files and of untracked files
under server/ and native/ when there are any (a clean tree is HEAD alone). Running the same command with the same --out
and state goes on with the junctions not done yet; a different state in that --out stops with a message naming both
(--reuse redraws done junctions from their built sides instead of skipping them). A build process killed from outside
(its marker was never written and its exit code is not a fault exception) is an interruption: the run stops and saves
nothing for that junction; a hard crash (access violation, abort: no marker, a fault exit code) is a failed junction
with its exit code and the others go on. With --pr N the
results table is posted once, at the end, through the gh on PATH (cafe's gh; a new comment per run whose first line
names the commit it is for, no artifact link): junction, built or failed with the reason, build seconds, whether the
after side ran over 120 s (invariant 13), drivability main -> this tree, and the label from the same rule as iteration
mode.

--baseline, --before-from and --history have defaults so the two short commands are enough:
    python server/evals/earth_eval.py --mode iteration --expect NAME --out DIR
    python server/evals/earth_eval.py --mode full --pr N --out DIR
--before-from defaults to ~/earth-evals/upstream-f70b321-capture, --baseline to ~/earth-evals/main-report.json
(required when the mode needs it: a missing default file fails with a message naming it, no fallback), and --history
to ~/earth-evals/history.json (one shared file across --out folders).
"""
import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))     # the Earth tree these evals live in
sys.path.insert(0, HERE)
import earth_view as ev  # noqa: E402
import earth_profile  # noqa: E402
DRIVABILITY = os.path.join(HERE, "earth_drivability.py")
DRIVABILITY_S = 600.0            # s one side's drivability read may take (its own process, no build)

SAME_M = 0.02                   # m a surface may move and still be the same (the height lattice's rounding)
MINOR_M = 0.25                  # m ... and still be a minor change (a rebuild's noise, a smoothing pass)
MINOR_KIND = 0.001              # the share of the surface that may change what it is in a minor change
DEFAULT_SET = os.path.join(HERE, "junctions.json")
PANEL = "520x360"               # one view's pixels in the eval picture
SIDES = ("before", "after")
GROUPS = {"ground": (ev.GROUND, ev.MOVED), "road": (ev.ROAD,), "deck": (ev.DECK,), "rail": (ev.RAIL,)}
UP_RGB, DOWN_RGB, KIND_RGB, SAME_RGB = (0.85, 0.1, 0.1), (0.1, 0.25, 0.9), (0.45, 0.45, 0.45), (1.0, 1.0, 1.0)
LIDAR_WAIT_S = "900"            # s each side may wait for a place's lidar (build_side)
VIEW_COMMIT_GB = 4.0            # GB a side's earth_view commits at its peak (one process): of 6 sides of main's eval
                                # (2026-12-14, PeakPagefileUsage, #572) Popoli sr17_aldo_moro's after side 3.89, then 3.77,
                                # 3.75 (Popoli), Yokohama's before 3.01, the rest 1.1 to 1.5
DIFF_FULL_M = 2.0               # m of rise or fall drawn at the full colour
# (--fail-fast: an after side's build line that already makes the junction red, the build stopped there: an interchange
# system or road network the solver could not satisfy, a Python error, a native allocation that failed. Shanghai's eval
# logged its first infeasible system in its first hour and solved on for two more; the A5's build died of memory after
# its first two regions)
FAIL_LINES = re.compile(r"infeasible system|infeasible network|Traceback \(most recent call last\)|"
                        r"memory allocation of \d+ bytes failed")
WATCH_S = 2.0                   # s between two reads of a watched build's log
SIDE_LIMIT_S = 600.0            # s a side's build may take (--side-limit): then its process tree is stopped and the junction is timed
                                # out, a failure and a critical zone (invariant 13)
GATE_S = 120.0                  # s the after side may take for the merge (invariant 13: nothing merges unless every junction builds
                                # in under 2 minutes). Its wall time for now: whether it counts the whole build or only the solve
                                # and the earth is open with the coordinator (#583): the decision changes this one line
CONFLICT_S = 3600              # s a stopped side's search for what contradicts may take (name_conflict)
ITERATION_S = 600.0             # s an iteration run may take for the whole run (--mode iteration, #900): the stage reached
                                # and what was not run are printed at the end
SOLVE_CACHE = os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth")
SOLVE_ANSWERS = os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth-solve-check")  # (solve_check's own)
EVALS_HOME = os.path.join(os.path.expanduser("~"), "earth-evals")          # (the short commands' defaults, below)
DEFAULT_BEFORE_FROM = os.path.join(EVALS_HOME, "upstream-f70b321-capture")  # (the upstream before sides)
DEFAULT_BASELINE = os.path.join(EVALS_HOME, "main-report.json")            # (main's last report.json)
DEFAULT_HISTORY = os.path.join(EVALS_HOME, "history.json")                 # (one shared history, every --out)
FULL_STATE = "full-state.json"                                             # (<out>/full-state.json: {commit})
FULL_RESULTS = "results"                                                   # (<out>/results/<name>.json: each result)


def load_set(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["junctions"]


def junction_args(j):
    """earth_view's arguments for junction j (a junctions.json entry)."""
    at = j.get("at")
    if "anchor" in j:
        anchor = j["anchor"]
    elif at:
        anchor = [round(float(at[0]), 2), round(float(at[1]), 2)]
    else:
        raise ValueError(f"{j['name']}: xy needs an anchor")
    out = [f"--anchor={anchor[0]},{anchor[1]}", "--aid", str(int(j.get("aid", 9))), "--radius", str(float(j.get("radius", 40)))]
    out += [f"--at={at[0]},{at[1]}"] if at else [f"--xy={j['xy'][0]},{j['xy'][1]}"]
    if j.get("q"):
        out += ["--q", str(float(j["q"]))]
    for g in j.get("geometry", []):
        out += ["--geometry", g if os.path.isabs(g) else os.path.join(HERE, g)]     # (relative to the set's folder)
    return out


def side_dir(a, name, side):
    """Where junction name's side is drawn: <out>/<name>/<side>, the before side <before-from>/<name>/before when given
    (a former run's, such as the upstream capture: not built again)."""
    if side == "before" and getattr(a, "before_from", None):
        return os.path.join(a.before_from, name, "before")
    return os.path.join(a.out, name, side)


def build_side(j, side, tree, a, log, res=None):
    """Draw junction j from Earth tree into its side's folder (side_dir; earth_view, its own process). Returns the error or
    None. The before side taken from --before-from is not built: an error if that run has no such junction. res (the
    junction's result): its "seconds"[side] the wall seconds of the side's process (None for a side not built here) and its
    "timed_out" the sides stopped at the side limit (a.side_limit, SIDE_LIMIT_S), a critical zone."""
    out = side_dir(a, j["name"], side)
    if res is not None:
        res.setdefault("seconds", {})[side] = None
        res.setdefault("timed_out", [])
    if side == "before" and getattr(a, "before_from", None):
        ok = os.path.isfile(os.path.join(out, "view_surface.npz"))
        log(f"  {side}: from {out}" + ("" if ok else ", missing"))
        return None if ok else f"no before side in {out} (capture it: earth_eval.py --out {a.before_from} ...)"
    deadline = getattr(a, "deadline", None)
    limit = getattr(a, "side_limit", SIDE_LIMIT_S)
    limit = None if limit is None else float(limit)
    if deadline is not None and deadline - time.monotonic() <= 0:
        log(f"  {side}: no time left")
        if res is not None:
            res["seconds"][side] = 0.0
            res["timed_out"].append(side)
            res["cut"] = f"{side} build: no time left"
        return f"timed out at {limit:g} s (a critical zone)"
    os.makedirs(out, exist_ok=True)
    marker = os.path.join(out, ".earth-eval-ended")
    if os.path.isfile(marker):
        os.remove(marker)
    cmd = [sys.executable, os.path.join(HERE, "earth_view.py"), "--earth", tree, "--out", out, "--name", "view", "--dump",
           "--label-prefix", f"{getattr(a, 'labels', SIDES)[SIDES.index(side)]}: ", "--image", a.image, "--views", a.views] + junction_args(j)
    if side == "after":         # (the overview marks the ground that moved since before)
        cmd += ["--compare-data", os.path.join(side_dir(a, j["name"], "before"), "data")]
    for flag in ("reuse", "no_buildings"):
        if getattr(a, flag):
            cmd.append("--" + flag.replace("_", "-"))
    if a.cache:
        cmd += ["--cache", a.cache]
    script, rest = cmd[1], cmd[2:]
    launch = ("import runpy, sys\n"
              "sys.argv = sys.argv[1:]\n"
              "code = 0\n"
              "try:\n"
              "    runpy.run_path(sys.argv[0], run_name='__main__')\n"
              "except SystemExit as ex:\n"
              "    code = ex.code if isinstance(ex.code, int) else (1 if ex.code else 0)\n"
              "    if isinstance(ex.code, str):\n"
              "        sys.stderr.write(ex.code + '\\n')\n"
              "finally:\n"
              f"    open({marker!r}, 'w', encoding='utf-8').write('ended')\n"
              "sys.exit(code)\n")
    cmd = [sys.executable, "-c", launch, script] + rest
    # (both sides built under the same conditions: Earth plans a place without its lidar when the lidar's read takes
    # longer than BNE_LIDAR_GAPS_WAIT (8 s), and the first side to build a cold place fetched it while the second found it
    # cached: Boston's Bowker "fell" 4-6 m between two identical trees. The wait pre-cache uses, so neither side gives up)
    env = dict(os.environ, BNGE_PLANCACHE="off", BNGE_BLOCKCACHE="off", BNE_LIDAR_GAPS_WAIT=LIDAR_WAIT_S)
    # (its process starts only while the machine can commit a side's peak: the sides building beside it, other runs and
    # programs took the commit after the build began, and sides died of std::bad_alloc with RAM to spare, #572)
    sys.path.append(os.path.join(REPO, "server", "tests"))
    import heavylock
    try:
        waited = heavylock.room(VIEW_COMMIT_GB, f"earth_eval {j['name']} {side}", sys.stdout, deadline=deadline)
    except heavylock.RoomTimeout as ex:
        log(f"  {side}: cut waiting for memory: {ex}")
        if res is not None:
            res["seconds"][side] = 0.0
            res["cut"] = f"{side} build: {ex}"
        return f"timed out waiting for memory: {ex}"
    if waited >= 1.0:
        log(f"  {side}: waited {waited:.0f} s for memory")
    base_limit = limit
    deadline_limited = False
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0:
            log(f"  {side}: no time left")
            if res is not None:
                res["seconds"][side] = 0.0
                res["timed_out"].append(side)
                res["cut"] = f"{side} build: no time left after waiting for memory"
            return f"timed out at {limit:g} s (a critical zone)"
        if limit is None or left <= limit:
            deadline_limited = True
        limit = left if limit is None else min(limit, left)
    watch = FAIL_LINES if side == "after" and getattr(a, "fail_fast", False) else None
    raw = None
    if side == "after" and not a.reuse and getattr(a, "profile", True):     # (our side's build is profiled, every run, #814)
        raw = os.path.join(out, earth_profile.RAW)
        for p in (raw, os.path.join(out, earth_profile.TXT)):
            if os.path.isfile(p):
                os.remove(p)
    timing = []
    rc, line, timed, spy_err = run_watched(cmd, os.path.join(out, "view.log"), env, REPO, watch, limit, raw,
                                           timing=timing)
    if rc != 0 and not timed and line is None and not os.path.isfile(marker) and not build_crashed(rc):
        raise KeyboardInterrupt(f"{side}: build was killed from outside (exit {rc}): {out}/view.log")
    secs = timing[0] if timing else 0.0                                    # (before py-spy's finish wait)
    if res is not None:
        res["seconds"][side] = round(secs, 1)
        if timed:
            res["timed_out"].append(side)
            if deadline_limited:
                res["cut"] = f"{side} build stopped by the iteration limit"
    if spy_err:
        log(f"  {side}: NO PROFILE: {spy_err}")
        if res is not None:
            res["profile_error"] = spy_err
    elif raw:
        log(f"  {side}: profile {earth_profile.write_summary(j['name'], raw, tree, round(secs, 1))}")
    if side == "after" and (line is not None or rc != 0 or timed):
        if getattr(a, "search_conflict", True):
            name_conflict(out, tree, a, env, log)
        else:
            log("  after: what contradicts not searched in iteration mode; run by hand: "
                + subprocess.list2cmdline(conflict_cmd(out, tree, a)))
    if timed:
        log(f"  {side}: timed out after {secs:.0f} s")
        return f"timed out at {limit:g} s (a critical zone)"
    if line is not None:
        log(f"  {side}: stopped after {secs:.0f} s at: {line[:200]}")
        return f"failed early: {line[:300]}"
    log(f"  {side}: {secs:.0f} s{'' if rc == 0 else f', failed ({rc}): see {out}/view.log'}")
    return None if rc == 0 else f"earth_view exited {rc} (see {side}/view.log)"


def build_crashed(rc):
    """Whether exit code rc of a build that ended without its marker is a hard crash of the build itself (an access
    violation, stack overflow, abort, illegal instruction: a fault exception), not a kill from outside. On Windows
    runguard.crash_name names a fault exit code (its NTSTATUS exceptions and the C runtime's abort 3), while
    TerminateProcess gives 1 and PowerShell's Stop-Process 0xFFFFFFFF; on POSIX a fault signal is negative (SIGSEGV,
    SIGABRT, SIGBUS, SIGILL, SIGFPE, SIGSYS), while an outside kill is SIGKILL, SIGTERM, SIGINT or SIGHUP."""
    if rc is None:
        return False
    if sys.platform == "win32":
        sys.path.append(os.path.join(REPO, "server", "tests"))
        import runguard
        return runguard.crash_name(rc) is not None
    import signal
    faults = {signal.SIGABRT, signal.SIGBUS, signal.SIGFPE, signal.SIGILL, signal.SIGSEGV}
    if hasattr(signal, "SIGSYS"):
        faults.add(signal.SIGSYS)
    return rc < 0 and -rc in faults


def conflict_cmd(out, tree, a):
    """The command that searches what contradicts a failed after side (server/evals/block_conflict.py)."""
    cmd = [sys.executable, os.path.join(tree, "server", "evals", "block_conflict.py"), "--log",
           os.path.join(out, "view.log"), "--out", os.path.join(out, "conflict.log")]
    if a.cache:
        cmd += ["--cache", a.cache]
    return cmd


def name_conflict(out, tree, a, env, log):
    """An after side's build that stopped at a 3D block with no answer: what contradicts there, searched by the after
    tree's own server/evals/block_conflict.py into <side>/conflict.log (eval_page shows it under the error). Earth's
    NotSolved names only where the block is: the search solves it again and again, never where a player waits (#210)."""
    p = os.path.join(out, "view.log")
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            named = "has no answer" in f.read()
    except OSError:
        return
    tool = os.path.join(tree, "server", "evals", "block_conflict.py")
    if not named or not os.path.isfile(tool):
        return
    cmd = conflict_cmd(out, tree, a)
    t = time.time()
    timeout = CONFLICT_S
    deadline = getattr(a, "deadline", None)
    if deadline is not None:
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            log("  after: no time left in the iteration limit: what contradicts not searched")
            return
        timeout = min(CONFLICT_S, timeout)
    try:
        rc = subprocess.run(cmd, env=env, cwd=tree, timeout=timeout, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL).returncode
    except subprocess.TimeoutExpired:
        rc = f"stopped at its {timeout:g} s limit"
    log(f"  after: what contradicts searched in {time.time() - t:.0f} s ({'ok' if rc == 0 else rc}): {out}/conflict.log")


def kill_tree(p):
    """Stop process p and every process it started (earth_view starts Earth's server, which starts its workers)."""
    if p.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        import signal
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            p.kill()
    p.wait()


def run_watched(cmd, log_path, env, cwd, watch=None, limit=None, profile=None, timing=None):
    """(returncode, the first log line watch matched or None, timed out, the profile's error or None): cmd run with its
    output in log_path, polled every WATCH_S; with watch (a regex), its log read as it is written and the process tree
    stopped at the first line watch matches. A run still going after limit seconds (None: no limit) has its process tree
    stopped (kill_tree: earth_view, its server, its workers) and is timed out (True). With profile (a path), py-spy records
    the process and the ones it starts there until it ends or is stopped (earth_profile)."""
    start = time.time()
    with open(log_path, "w", encoding="utf-8") as f:
        p = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, env=env, cwd=cwd,
                             start_new_session=sys.platform != "win32")
        spy, spy_err = None, None
        if profile:
            try:
                spy = earth_profile.start(p.pid, profile)
            except SystemExit as ex:
                spy_err = str(ex)
        got = _watch(p, log_path, watch, limit)
        if timing is not None:
            timing.append(time.time() - start)     # (the build's own time, before py-spy's finish wait)
        if spy is not None:
            return got + (earth_profile.finish(spy, profile) or spy_err,)
        return got + (spy_err,)


def _watch(p, log_path, watch, limit):
    """run_watched's wait for process p: (returncode, the line watch matched or None, timed out)."""
    start = time.monotonic()
    pos, rest = 0, ""
    while True:
        done = p.poll() is not None
        if watch is not None:
            with open(log_path, encoding="utf-8", errors="replace") as r:
                r.seek(pos)
                chunk = r.read()
                pos = r.tell()
            lines = (rest + chunk).split("\n")
            rest = lines.pop()          # (a line still being written: read whole next time)
            if done:
                lines.append(rest)
            for ln in lines:
                if watch.search(ln):
                    kill_tree(p)
                    return p.returncode, ln.strip(), False
        if done:
            return p.returncode, None, False
        left = None if limit is None else limit - (time.monotonic() - start)
        if left is not None and left <= 0:
            kill_tree(p)
            return p.returncode, None, True
        try:
            p.wait(WATCH_S if left is None else min(WATCH_S, left))     # (returns as the process ends)
        except subprocess.TimeoutExpired:
            pass


def compare(before, after, same_m=SAME_M):
    """The numbers of two surface grids (earth_view.surface_grid's (class, height) pairs of the same box): {"kind_changed": the
    fraction of samples whose class changed, "<group>": {"max", "p99", "n"} of |height change| (m) where both are of that group,
    "changed": bool}."""
    (cb, zb), (ca, za) = before, after
    out = {"kind_changed": float(np.mean(cb != ca)) if cb.size else 0.0}
    moved = 0.0
    for name, classes in GROUPS.items():
        m = np.isin(cb, classes) & np.isin(ca, classes) & np.isfinite(zb) & np.isfinite(za)
        dz = np.abs(za[m] - zb[m])
        out[name] = {"max": float(dz.max()) if dz.size else 0.0, "p99": float(np.percentile(dz, 99)) if dz.size else 0.0,
                     "n": int(dz.size)}
        moved = max(moved, out[name]["max"])
    same_kind = (cb == ca) & np.isfinite(zb) & np.isfinite(za)
    if same_kind.any():
        moved = max(moved, float(np.abs(za[same_kind] - zb[same_kind]).max()))
    out["moved"] = moved
    if out["kind_changed"] == 0.0 and moved <= same_m:
        out["verdict"] = "same"
    elif out["kind_changed"] <= MINOR_KIND and moved <= MINOR_M:
        out["verdict"] = "minor"
    else:
        out["verdict"] = "changed"
    out["changed"] = out["verdict"] == "changed"
    return out


def diff_image(before, after, W, H, same_m=SAME_M):
    """The change seen from straight above, an image (H, W, 3 floats) the size of a panel: white the same, red risen and blue
    fallen (full colour at DIFF_FULL_M), grey a sample now something else; north up, the box fitted with its aspect kept."""
    (cb, zb), (ca, za) = before, after
    h, w = cb.shape
    img = np.ones((h, w, 3))
    dz = np.where(np.isfinite(za) & np.isfinite(zb), za - zb, 0.0)
    t = np.clip(np.abs(dz) / DIFF_FULL_M, 0.0, 1.0)[..., None]
    up, down = (dz > same_m)[..., None], (dz < -same_m)[..., None]
    img = np.where(up, (1 - t) * 1.0 + t * np.array(UP_RGB), img)
    img = np.where(down, (1 - t) * 1.0 + t * np.array(DOWN_RGB), img)
    img[cb != ca] = KIND_RGB
    img = img[::-1]                                             # (north up)
    s = min(W / w, H / h)
    nw, nh = max(1, int(w * s)), max(1, int(h * s))
    yi = np.minimum((np.arange(nh) / s).astype(int), h - 1)
    xi = np.minimum((np.arange(nw) / s).astype(int), w - 1)
    out = np.ones((H, W, 3))
    oy, ox = (H - nh) // 2, (W - nw) // 2
    out[oy:oy + nh, ox:ox + nw] = img[yi][:, xi]
    return out


def key_panel(W, H, res):
    """A panel with the diff's key and the junction's numbers."""
    from PIL import Image, ImageDraw
    pic = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(pic)
    f, b = ev._font(15), ev._font(18)
    y = 10
    d.text((10, y), "change, seen from straight above", fill=(0, 0, 0), font=b)
    y += 34
    for rgb, name in ((UP_RGB, f"risen (full colour at {DIFF_FULL_M:g} m)"), (DOWN_RGB, "fallen"),
                      (KIND_RGB, "now something else (class changed)"), (SAME_RGB, f"the same (within {SAME_M:g} m)")):
        d.rectangle([10, y + 2, 38, y + 18], fill=tuple(int(c * 255) for c in rgb), outline=(0, 0, 0))
        d.text((46, y + 1), name, fill=(0, 0, 0), font=f)
        y += 24
    y += 10
    if res.get("error"):
        d.text((10, y), res["error"], fill=(200, 0, 0), font=f)
        return pic
    d.text((10, y), {"changed": "CHANGED", "minor": "minor change"}.get(res["verdict"], "same") + f"; class changed on {100 * res['kind_changed']:.2f} % of it",
           fill=(200, 0, 0) if res["changed"] else (0, 120, 0), font=b)
    y += 30
    for g in GROUPS:
        r = res[g]
        if r["n"]:
            d.text((10, y), f"{g}: moved up to {r['max']:.2f} m (99 %: {r['p99']:.2f} m)", fill=(0, 0, 0), font=f)
            y += 22
    y += 8
    for k, name in CHECKS:
        b, a_ = res.get("checks", {}).get(k, [None, None])
        if b is None and a_ is None:
            continue
        bad = k in res.get("worse", [])
        d.text((10, y), f"{name}: {b} before, {a_} after", fill=(200, 0, 0) if bad else (0, 0, 0), font=f)
        y += 22
    return pic


def verdict_line(res):
    """The junction's result in a line: the verdict and how far each surface moved."""
    if res.get("error"):
        return "error: " + res["error"]
    parts = [f"{g} up to {res[g]['max']:.2f} m" for g in GROUPS if res[g]["n"] and res[g]["max"] > SAME_M]
    ck = res.get("checks", {})
    short = {"vehicles_hit": "vehicles hitting", "crossings_cut": "crossings cutting", "overview_crossings_cut": "in 1 km"}
    hits = ", ".join(f"{short[k]} {b} -> {a}" for k, (b, a) in ck.items() if b is not None or a is not None)
    return (("WORSE, " if res.get("worse") else "") + {"changed": "CHANGED", "minor": "minor change"}.get(res["verdict"], "same") +
            f": class changed on {100 * res['kind_changed']:.2f} % of the close-up" + ("; " + ", ".join(parts) if parts else "") +
            (f"; checks {hits}" if hits else ""))


def eval_picture(j, a, res, log):
    """<out>/<name>.png: the before views over the after views (3 x 2 by default: overview, top, SW), the verdict in the title;
    <out>/<name>_diff.png: the close-up's change from straight above and its key."""
    from PIL import Image
    W, H = (int(v) for v in a.image.lower().split("x"))
    views = [v.strip() for v in a.views.split(",") if v.strip()]
    grey = lambda: Image.new("RGB", (W, H), (230, 230, 230))    # noqa: E731
    panels = []
    for side in SIDES:
        for v in views:
            p = os.path.join(side_dir(a, j["name"], side), f"view_panel_{ev.view_name(v)}.png")
            panels.append(Image.open(p).convert("RGB") if os.path.isfile(p) else grey())
    sub = verdict_line(res) + f"      before: {os.path.basename(a.before)}   after: {os.path.basename(a.after)}"
    title = f"{j['name']}: {j.get('what', '')}"
    used = res.get("_used", [ev.GROUND, ev.ROAD])
    has_line = bool(j.get("geometry")) or any(ev.is_overview(v) for v in views)
    pic = ev.compose(panels, title, sub, ev.legend_entries(used, has_line, True), cols=len(views))
    path = os.path.join(a.out, f"{j['name']}.png")
    pic.save(path)
    log(f"  wrote {path}")
    diff = [Image.fromarray((res["_diff"] * 255 + 0.5).astype(np.uint8)) if "_diff" in res else grey(), key_panel(W, H, res)]
    dpath = os.path.join(a.out, f"{j['name']}_diff.png")
    ev.compose(diff, title + ": the close-up's change", f"before: {a.before}   after: {a.after}", [], cols=2).save(dpath)
    log(f"  wrote {dpath}")
    return path


CHECKS = (("vehicles_hit", "vehicles hitting a road or rail not their own"),
          ("crossings_cut", "crossings at different levels with meshes cutting each other"),
          ("overview_crossings_cut", "the same in the 1 km overview"))


def load_checks(path):
    """earth_view's <name>_checks.json (earth_checks' counts), {} without one."""
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def compare_checks(before, after):
    """{"checks": {key: [before, after]}, "worse": [keys that grew]}: the geometry checks' counts, before and after; a count
    one side lacks is None and never worse."""
    out = {k: [before.get(k), after.get(k)] for k, _n in CHECKS}
    worse = [k for k, (b, a) in out.items() if b is not None and a is not None and a > b]
    return {"checks": out, "worse": worse}


def load_surface(path):
    with np.load(path, allow_pickle=False) as f:
        return (f["cls"], f["z"]), [int(u) for u in f["used"]]


SOLVER_LINES = ((re.compile(r"grading: road laws .*, ([0-9.]+) s\s*$"), "laws_s"),
                (re.compile(r"grading: SHAPES pid \d+ region .*find ([0-9.]+) s, solve ([0-9.]+) s"), "shapes_s"))


def load_timing(side):
    """{block_s, tiles_s, tiles, build_s, laws_s, shapes_s, solver_s} of a side's folder: Earth's build time
    (data/timing.json, written by earth_view when it built the place) and the time the interchange shapes and the road
    laws logged in its view.log (summed over their cells and regions: a share of the build); {} without a timing."""
    t = {}
    try:
        with open(os.path.join(side, "data", "timing.json"), encoding="utf-8") as f:
            t = json.load(f)
    except (OSError, ValueError):
        return {}
    t["build_s"] = round(float(t.get("block_s", 0.0)) + float(t.get("tiles_s", 0.0)), 2)
    sums = {"laws_s": 0.0, "shapes_s": 0.0}
    try:
        with open(os.path.join(side, "view.log"), encoding="utf-8", errors="replace") as f:
            for line in f:
                for rx, k in SOLVER_LINES:
                    m = rx.search(line)
                    if m:
                        sums[k] += sum(float(g) for g in m.groups())
    except OSError:
        pass
    t.update({k: round(v, 2) for k, v in sums.items()})
    t["solver_s"] = round(sums["laws_s"] + sums["shapes_s"], 2)
    return t


def measure_drivability(j, side, tree, a, side_path, log):
    """Measure side_path (a built side's data/) with earth_drivability.py in its own process (the side's tree loaders,
    no build); writes side_path/view_drivability.json. Returns its JSON or {"error": ...}."""
    out = os.path.join(side_path, "view_drivability.json")
    if not tree or not os.path.isfile(os.path.join(tree, "server", "blockworker.py")):
        log(f"  drivability {side}: no Earth tree at {tree}")
        return {"error": f"no Earth tree at {tree}"}
    cmd = [sys.executable, DRIVABILITY, "--tree", tree, "--side", side_path, "--out", out, "--name", j["name"]]
    ja = junction_args(j)
    i = 0
    while i < len(ja):
        if ja[i] == "--geometry":
            i += 2
            continue
        cmd.append(ja[i])
        i += 1
    if a.cache:
        cmd += ["--cache", a.cache]
    log_path = os.path.join(side_path, "view_drivability.log")
    timeout = None if getattr(a, "unbounded", False) else DRIVABILITY_S
    deadline = getattr(a, "deadline", None)
    deadline_limited = False
    if deadline is not None:
        left = deadline - time.monotonic()
        deadline_limited = left <= DRIVABILITY_S
        timeout = max(0.05, min(DRIVABILITY_S, left))
    t = time.time()
    rc, _line, timed, _spy = run_watched(cmd, log_path, dict(os.environ), REPO, None, timeout, None)
    if timed:
        rc = None
    secs = time.time() - t
    if rc != 0 or not os.path.isfile(out):
        tail = ""
        try:
            with open(log_path, encoding="utf-8", errors="replace") as f:
                lines = [ln.strip() for ln in f if ln.strip()]
            tail = lines[-1] if lines else ""
        except OSError:
            pass
        log(f"  drivability {side}: failed ({rc}): {tail[:200]}")
        r = {"error": f"drivability exited {rc}: {tail[:300]}"}
        if timed and deadline_limited:
            r["cut"] = f"drivability {side} read stopped by the iteration limit"
        return r
    try:
        with open(out, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        log(f"  drivability {side}: unreadable {out}: {e}")
        return {"error": f"unreadable drivability: {e}"}
    log(f"  drivability {side}: score {d.get('score')} steps {d.get('steps')} bad {d.get('bad')} "
        f"({secs:.1f} s)")
    return d


def drivability_rows(results):
    """The report's drivability table (the built sides' road measures, when measured), [] without any."""
    rows = ["## Drivability", "",
            "| junction | before score | after score | change | before steps | after steps | bad before → after |",
            "|---|---|---|---|---|---|---|"]
    tb = ta = 0.0
    seen = False
    for r in results:
        d = r.get("drivability") or {}
        b, a_ = d.get("before") or {}, d.get("after") or {}
        if not b and not a_:
            continue
        seen = True
        def cell(e, key):  # noqa: E306
            if e.get("cut"):
                return "cut"
            if e.get("error"):
                return "failed"
            v = e.get(key)
            return f"{v:g}" if isinstance(v, (int, float)) else "-"
        both = isinstance(b.get("score"), (int, float)) and isinstance(a_.get("score"), (int, float))
        if both:
            tb, ta = tb + b["score"], ta + a_["score"]
        change = f"{a_['score'] - b['score']:+.2f}" if both else "-"
        ok_b = bool(b) and not (b.get("error") or b.get("cut"))
        ok_a = bool(a_) and not (a_.get("error") or a_.get("cut"))
        bad_b = b.get("bad", len(b.get("parts", {}))) if ok_b else "-"
        bad_a = a_.get("bad", len(a_.get("parts", {}))) if ok_a else "-"
        rows.append(f"| {r['name']} | {cell(b, 'score')} | {cell(a_, 'score')} | {change} | {cell(b, 'steps')} | "
                    f"{cell(a_, 'steps')} | {bad_b} → {bad_a} |")
    if not seen:
        return []
    if tb or ta:
        rows.append(f"| **total** | {tb:.2f} | {ta:.2f} | {ta - tb:+.2f} | | | |")
    rows.append("")
    return rows


def run_junction(j, a, log):
    log(f"{j['name']}: {j.get('what', '')}")
    res = {"name": j["name"], "what": j.get("what", ""), "seconds": {s: None for s in SIDES}, "timed_out": []}
    iteration = bool(getattr(a, "iteration", False))
    main_before = iteration and "before" in getattr(a, "sides", SIDES) and not getattr(a, "before_from", None)
    errs = []
    for side, tree in zip(SIDES, (a.before, a.after)):
        if side not in getattr(a, "sides", SIDES):
            continue
        e = build_side(j, side, tree, a, log, res)
        if e:
            if side == "before" and not res.get("cut"):
                if main_before:
                    res["main_error"] = e        # (main's build failed: not this tree's outcome)
                    log(f"  before: main failed: {e}")
                else:
                    res["no_before"] = e         # (missing or failed upstream side: not this tree's outcome)
                    log(f"  before: no upstream capture: {e}")
                continue
            errs.append(e)
            if iteration:
                break                            # (the first failed or cut step decides the junction)
    if tuple(getattr(a, "sides", SIDES)) == ("before",):      # (a capture of the before side only: no comparison)
        if errs:
            res["error"] = "; ".join(errs)
        return res
    paths = [os.path.join(side_dir(a, j["name"], side), "view_surface.npz") for side in SIDES]
    if (res.get("main_error") or res.get("no_before")) and not errs:
        pass                                     # (main failed or no upstream capture: this tree built on its own)
    elif errs or not all(os.path.isfile(p) for p in paths):
        res["error"] = "; ".join(errs) or "no surface grid written"
    else:
        (sb, ub), (sa, ua) = load_surface(paths[0]), load_surface(paths[1])
        if sb[0].shape != sa[0].shape:
            res["error"] = f"the grids differ in size ({sb[0].shape} / {sa[0].shape})"
        else:
            res.update(compare(sb, sa))
            W, H = (int(v) for v in a.image.lower().split("x"))
            res["_diff"] = diff_image(sb, sa, W, H)
            res["_used"] = sorted(set(ub) | set(ua))
    res.update(compare_checks(*(load_checks(os.path.join(side_dir(a, j["name"], side), "view_checks.json")) for side in SIDES)))
    res["timing"] = {side: load_timing(side_dir(a, j["name"], side)) for side in SIDES}
    drv = {}
    if not (iteration and (res.get("error") or res.get("cut"))):     # (no drivability read after a failed build)
        for side, tree in (("before", getattr(a, "before_tree", a.before)), ("after", a.after)):
            if side not in getattr(a, "sides", SIDES):
                continue
            if side == "before" and (res.get("main_error") or res.get("no_before")):
                continue                         # (main's build failed or no upstream capture: no read of it)
            sp = side_dir(a, j["name"], side)
            if not os.path.isdir(os.path.join(sp, "data")):
                continue
            d = measure_drivability(j, side, tree, a, sp, log)
            drv[side] = d
            if iteration and side == "after" and (d.get("cut") or d.get("error")):
                break                              # (this tree's failed or cut read decides the junction)
    if drv:
        res["drivability"] = drv
        da = drv.get("after")
        if isinstance(da, dict) and da.get("cut"):
            res["cut"] = da["cut"]
    if not ((res.get("main_error") or res.get("no_before")) and not res.get("error")):
        res["picture"] = eval_picture(j, a, res, log)
    return {k: v for k, v in res.items() if not k.startswith("_")}


def over_gate(res):
    """Whether junction result res's after side ran over GATE_S (its wall seconds) or timed out: it does not merge."""
    s = (res.get("seconds") or {}).get("after")
    return "after" in (res.get("timed_out") or []) or (s is not None and s > GATE_S)


def red(res):
    """Why junction result res is red (an error, a build stopped early, a vehicle hitting, meshes cutting in the close-up or
    the 1 km overview, after the change), or None when it is not."""
    if res.get("error"):
        return res["error"]
    what = [f"{(res.get('checks', {}).get(k) or [None, None])[1]} {name}" for k, name in CHECKS
            if (res.get("checks", {}).get(k) or [None, None])[1]]
    return "; ".join(what) or None


def load_history(path):
    """{name: {"red": bool, "s": the last run's seconds}} of former runs (--history), {} without one."""
    if not path or not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json_atomic(path, obj):
    """Write obj as JSON at path through a temporary file in the same folder and os.replace: a reader never sees a
    partial file."""
    import tempfile
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".earth-eval-", suffix=".json", dir=d)
    os.close(fd)
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _lock_file(f):
    """Lock f exclusively (POSIX flock; Windows msvcrt byte lock, waiting); returns the unlock function."""
    try:
        import msvcrt
    except ImportError:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        return lambda: fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    f.seek(0, os.SEEK_END)
    if f.tell() == 0:
        f.write(b"0")
        f.flush()
    f.seek(0)
    while True:
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            break
        except OSError:
            time.sleep(0.05)

    def unlock():
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    return unlock


def save_history(path, name, entry, history=None):
    """Put one junction's entry in the history file at path: a lock beside it serializes the read-modify-write, and
    the new file replaces the old atomically. An entry another run wrote since this one started is kept. history (the
    in-memory dict, when given) also takes the entry."""
    if history is not None:
        history[name] = entry
    lock_path = os.path.abspath(path) + ".lock"
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(lock_path, "a+b") as lf:
        unlock = _lock_file(lf)
        try:
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as f:
                    got = json.load(f)
            else:
                got = {}
            got[name] = entry
            write_json_atomic(path, got)
        finally:
            unlock()


def fail_first(junctions, history):
    """junctions in the order that fails soonest: those that failed last time first (worse in iteration mode, else
    red), then those never run, then the rest; the quickest first within each (a heavy junction never queued in front of
    a quick one known to fail)."""
    def key(j):
        h = history.get(j["name"])
        if h is None:
            return (1, 0.0)
        return (0 if h.get("worse", h.get("red")) else 2, float(h.get("s") or 0.0))
    return sorted(junctions, key=key)


def load_report(path):
    """A former run's report.json ({"junctions": [...]}), {} without one."""
    if not path or not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def baseline_junction(report, name):
    """The junction entry for name in a former run's report (load_report), or None."""
    for r in report.get("junctions", []):
        if r.get("name") == name:
            return r
    return None


def junction_outcome(res):
    """("ok", None), ("failed", reason) or ("cut", reason) of a junction result for this tree (its after side): a cut is
    the run's deadline stopping that very step (res["cut"]); an error, a side timed out at its own limit or a failed
    after drivability read is a failure with its reason. The before side's drivability read is only the comparison: its
    failure or cut does not decide the junction."""
    if res.get("cut"):
        return "cut", res["cut"]
    if res.get("error"):
        return "failed", res["error"]
    d = (res.get("drivability") or {}).get("after")
    if isinstance(d, dict):
        if d.get("cut"):
            return "cut", d["cut"]
        if d.get("error"):
            return "failed", f"drivability read failed (after): {d['error']}"
    if "after" in (res.get("timed_out") or []):
        return "failed", f"after timed out at its side limit ({(res.get('seconds') or {}).get('after')} s)"
    return "ok", None


def worse_than_ok(res, base):
    """The reasons an ok junction result res measured worse than an ok main result base (report entry), [] when not: a
    geometry check count that grew, a missing or failed drivability read, a higher drivability score or more steps, an
    after side over the build gate."""
    out = []
    for k, _n in CHECKS:
        a_ = (res.get("checks", {}).get(k) or [None, None])[1]
        b_ = (base.get("checks", {}).get(k) or [None, None])[1]
        if a_ is not None and b_ is not None and a_ > b_:
            out.append(f"{k} {b_} -> {a_}")
    da = (res.get("drivability") or {}).get("after")
    db = (base.get("drivability") or {}).get("after")
    da = da if isinstance(da, dict) else {}
    db = db if isinstance(db, dict) else {}
    if da.get("error"):
        out.append(f"drivability read failed: {da['error']}")
    elif isinstance(db.get("score"), (int, float)):
        if not isinstance(da.get("score"), (int, float)):
            out.append(f"no drivability read (main {db['score']:.2f})")
        elif da["score"] > db["score"] + 1e-6:
            out.append(f"drivability {db['score']:.2f} -> {da['score']:.2f}")
        elif isinstance(da.get("steps"), int) and isinstance(db.get("steps"), int) and da["steps"] > db["steps"]:
            out.append(f"drivability steps {db['steps']} -> {da['steps']}")
    if over_gate(res) and not over_gate(base):
        out.append(f"after {(res.get('seconds') or {}).get('after')} s over the {GATE_S:g} s gate")
    return out


def against_main(outcome, reason, res, base, main_state=None):
    """(label, worse) of a junction outcome against main's last result: worse only when main has an ok result for the
    junction and this tree failed or measured worse. If main failed, for whatever reason, a failure is "fails on main
    too"; with no result on main it is "no result on main"; neither is worse. main_state ("ok"/"failed"/"none") overrides
    the report entry base (the solve stage compares main's solve_check result); main's state from base is the same
    junction_outcome this tree's result uses (a failed drivability read on main is main failing too)."""
    if outcome == "cut":
        return f"cut: {reason}", False
    if main_state is None:
        main_state = "none" if base is None else ("ok" if junction_outcome(base)[0] == "ok" else "failed")
    if outcome == "failed":
        if main_state == "ok":
            return f"failed (worse than main): {reason}", True
        if main_state == "failed":
            return f"failed (fails on main too): {reason}", False
        return f"failed (no result on main): {reason}", False
    if main_state == "none":
        return "no result on main", False
    if main_state == "failed":
        return "ok (main failed)", False
    reasons = worse_than_ok(res, base)
    if reasons:
        return "worse than main: " + "; ".join(reasons), True
    return "ok", False


def judge_junction(res, base=None, main_state=None):
    """(outcome, label, worse) of a junction result res against main's last result base (a report entry or None):
    junction_outcome then against_main. worse only when main has an ok result for the junction and this tree failed or
    measured worse; a cut is never worse. A failed build of the before side (--before <tree>: main's tree) is main's
    outcome (res["main_error"]), not this tree's: main_state is "failed" for the comparison."""
    outcome, reason = junction_outcome(res)
    if main_state is None and res.get("main_error"):
        main_state = "failed"
    label, worse = against_main(outcome, reason, res, base, main_state)
    return outcome, label, worse


def _md_cell(v):
    """A markdown table cell: pipes escaped, one line."""
    return str(v).replace("|", "\\|").replace("\n", " ").strip()


def tree_commit(path):
    """The short commit of the Earth tree at path (its folder name if git cannot tell)."""
    try:
        p = subprocess.run(["git", "-C", path, "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                           timeout=30)
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return os.path.basename(os.path.abspath(path)) or str(path)


def tree_state(path):
    """The state a tree's full-run results belong to: its HEAD commit, plus a digest of its changes to tracked files
    and of untracked files under server/ and native/ when there are any (a clean tree is HEAD alone)."""
    commit = tree_commit(path)
    try:
        diff = subprocess.run(["git", "-C", path, "diff", "HEAD", "--binary"], capture_output=True, timeout=120)
        others = subprocess.run(["git", "-C", path, "ls-files", "--others", "--exclude-standard", "--", "server",
                                 "native"], capture_output=True, text=True, timeout=60)
        if diff.returncode != 0 or others.returncode != 0:
            return commit
        h = hashlib.sha256()
        dirty = bool(diff.stdout)
        h.update(diff.stdout)
        for rel in sorted(others.stdout.splitlines()):
            dirty = True
            h.update(rel.encode("utf-8", "replace"))
            try:
                with open(os.path.join(path, rel), "rb") as f:
                    h.update(f.read())
            except OSError:
                pass
        return f"{commit}+{h.hexdigest()[:12]}" if dirty else commit
    except (OSError, subprocess.SubprocessError):
        return commit


def _pr_score(entry):
    """The drivability score of one side's result in the PR table: a number, 'failed', 'cut' or '-'."""
    if not isinstance(entry, dict) or not entry:
        return "-"
    if entry.get("cut"):
        return "cut"
    if entry.get("error"):
        return "failed"
    s = entry.get("score")
    return f"{s:.2f}" if isinstance(s, (int, float)) else "-"


def pr_results_body(results, baseline):
    """The full run's results table for the pull request (--pr): a row per junction: built or failed with the reason
    (and no upstream capture where the before side is missing or failed), build seconds, over the 120 s gate or not,
    drivability main -> this tree, and the label from the iteration rule against main's last result (baseline). No
    profile path here."""
    rows = [f"| junction | result | build s | over {GATE_S:g} s | drivability main -> this tree | label |",
            "|---|---|---|---|---|---|"]
    for r in results:
        name = r.get("name", "?")
        base = baseline_junction(baseline, name) if baseline else None
        _outcome, label, _worse = judge_junction(r, base)
        result = f"failed: {r['error']}" if r.get("error") else "built"
        if r.get("no_before"):
            result += " (no upstream capture)"
        secs = (r.get("seconds") or {}).get("after")
        secs_txt = f"{secs:.0f}" if isinstance(secs, (int, float)) else "-"
        over = "-" if secs is None else ("yes" if over_gate(r) else "no")
        main_d = ((base or {}).get("drivability") or {}).get("after")
        ours_d = (r.get("drivability") or {}).get("after")
        drv = f"{_pr_score(main_d)} -> {_pr_score(ours_d)}"
        rows.append("| " + " | ".join(_md_cell(v) for v in (name, result, secs_txt, over, drv, label)) + " |")
    return "\n".join(rows) + "\n"


def post_pr_comment(pr, body, commit, log):
    """Post body to pull request pr through the gh on PATH (cafe's, never gh.exe directly): a new comment per run whose
    first line names the commit it is for. cafe's gh offers no comment edit."""
    import shutil
    import tempfile
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("gh is not on PATH")
    fd, path = tempfile.mkstemp(prefix="earth-eval-pr-", suffix=".md")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"Earth eval, full run for commit {commit}\n\n{body}")
        p = subprocess.run([gh, "issue", "comment", str(pr), "--body-file", path], capture_output=True, text=True,
                           cwd=REPO)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout or "").strip() or f"gh exited {p.returncode}")
    log(f"pr: commented on #{pr} for commit {commit}")
    return p.stdout


def flagged_junctions(results):
    """[(name, [(what, count)])] of the junctions whose after side has a vehicle hitting (yellow) or meshes cutting (red), most
    first: the pictures to look at; the others need no look unless they changed."""
    out = []
    for r in results:
        what = [(name, (r.get("checks", {}).get(k) or [None, None])[1]) for k, name in
                (("vehicles_hit", "yellow"), ("crossings_cut", "red"), ("overview_crossings_cut", "red in 1 km"))]
        what = [(n, v) for n, v in what if v]
        if what:
            out.append((r["name"], what))
    return sorted(out, key=lambda t: -sum(v for _n, v in t[1]))


def timing_rows(results):
    """The report's build time table: per junction Earth's build time before and after, its change, and the share of the
    after side's the solver passes logged; the totals over the junctions both sides have a timing of."""
    rows = ["## Build time", "", "| junction | before (s) | after (s) | change | solver passes after (s) | after wall (s) |",
            "|---|---|---|---|---|---|"]
    tb = ta = ts = 0.0
    for r in results:
        t = r.get("timing") or {}
        b, a_ = (t.get("before") or {}).get("build_s"), (t.get("after") or {}).get("build_s")
        s = (t.get("after") or {}).get("solver_s")
        if b and a_:
            tb, ta, ts = tb + b, ta + a_, ts + (s or 0.0)
        ch = f"{100.0 * (a_ - b) / b:+.0f} %" if b and a_ else "-"
        wall = (r.get("seconds") or {}).get("after")
        wall_cell = ("**timed out**" if "after" in (r.get("timed_out") or []) else
                     "-" if wall is None else f"**{wall:.0f} (over {GATE_S:g} s)**" if wall > GATE_S else f"{wall:.0f}")
        rows.append(f"| {r['name']} | {b if b is not None else '-'} | {a_ if a_ is not None else '-'} | {ch} | "
                    f"{s if s is not None else '-'} | {wall_cell} |")
    if tb:
        rows.append(f"| **total** | {tb:.0f} | {ta:.0f} | {100.0 * (ta - tb) / tb:+.0f} % | {ts:.0f} | |")
    rows += ["", f"After wall: the after side's process, wall seconds; the merge gate is under {GATE_S:g} s for every junction "
                 f"(invariant 13), a value over it is marked.", "",
             "Earth's own build of the place (the block and its road tiles); the solver passes' time is what the "
                 "interchange shapes and the road laws logged, summed over their cells and worker processes (CPU time: it can exceed "
                 "the wall time). Comparable when both sides are built in the same run, one junction at a time (--jobs 1), "
                 "with warm caches. A side reused from an earlier run "
                 "has the timing of that run (none before this table existed)."]
    return rows


def write_report(results, a):
    rows = ["| junction | result | class changed | ground max / p99 (m) | road max | deck max | rail max | vehicles hitting "
            "| crossings cutting | cutting in 1 km | profile |",
            "|---|---|---|---|---|---|---|---|---|---|---|"]

    def profile_cell(r):
        if r.get("profile_error"):
            return "no profile: " + r["profile_error"]
        rel = f"{r['name']}/after/{earth_profile.TXT}"
        if os.path.isfile(os.path.join(a.out, rel)):
            return f"[{rel}]({rel})"
        return "-"

    for r in results:
        pc = profile_cell(r)
        if r.get("error"):
            extra = " (no upstream capture)" if r.get("no_before") else ""
            rows.append(f"| {r['name']} | error: {r['error']}{extra} | | | | | | | | | {pc} |")
            continue
        if r.get("no_before") and "ground" not in r:
            rows.append(f"| {r['name']} | built (no upstream capture) | | | | | | | | | {pc} |")
            continue
        if r.get("main_error") and "ground" not in r:
            rows.append(f"| {r['name']} | ok (main failed: {r['main_error']}) | | | | | | | | | {pc} |")
            continue
        g = r["ground"]
        ck = r.get("checks", {})
        cells = []
        for k, _n in CHECKS:
            b, a_ = ck.get(k, [None, None])
            c = "-" if b is None and a_ is None else f"{b} → {a_}"
            cells.append(f"**{c}**" if k in r.get("worse", []) else c)
        result = ("**worse**, " if r.get("worse") else "") + ("**changed**" if r["changed"] else r["verdict"])
        rows.append(f"| {r['name']} | {result} | {100 * r['kind_changed']:.2f} % | "
                    f"{g['max']:.2f} / {g['p99']:.2f} | " + " | ".join(
                        f"{r[k]['max']:.2f}" if r[k]["n"] else "-" for k in ("road", "deck", "rail")) + " | " +
                    " | ".join(cells) + f" | {pc} |")
    flagged = flagged_junctions(results)
    look = (["## Look at these: yellow or red after the change", ""] +
            [f"- **{n}** (`{n}.png`): " + ", ".join(f"{name} {v}" for name, v in what) for n, what in flagged] +
            [""] if flagged else ["No junction has yellow or red after the change.", ""])
    limit = getattr(a, "side_limit", SIDE_LIMIT_S)
    limit = None if limit is None else float(limit)
    timed = [{"junction": r["name"], "sides": list(r["timed_out"]), "limit_s": limit} for r in results if r.get("timed_out")]
    over = [r["name"] for r in results if over_gate(r)]
    lim_txt = f"{limit:g} s" if limit is not None else "its side limit"
    stopped = (["## Timed out", ""] + [f"- **{t['junction']}**: {', '.join(t['sides'])} side stopped at {lim_txt} (a critical zone)"
                                       for t in timed] + [""] if timed else ["## Timed out", "", "None.", ""])
    md = [f"# Earth before / after: {len(results)} junctions", "", f"- before: `{a.before}`", f"- after: `{a.after}`", "",
          *stopped, *look, *rows, "", *drivability_rows(results), *timing_rows(results), "", "Each junction's picture is `<name>.png` (before over after), its close-up's change `<name>_diff.png`; "
          f"where its build's time went `<name>/after/{earth_profile.TXT}`, the run's `{earth_profile.ROLLUP}`.", ""]
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(md))
    with open(os.path.join(a.out, "report.json"), "w", encoding="utf-8") as f:
        json.dump({"before": a.before, "after": a.after, "labels": list(getattr(a, "labels", SIDES)),
                   "timed_out": timed, "gate": {"limit_s": GATE_S, "over_120_s": over}, "junctions": results}, f, indent=1)
    earth_profile.rollup(a.out, results, a.after, GATE_S)
    return "\n".join(rows)


def run_iteration(a, junctions, log):
    """--mode iteration (#900): the junctions (already chosen: the change's, ordered likeliest to fail first). Each
    junction has one outcome for this tree: ok, failed (with reason) or cut (the run's deadline stopped that very step);
    the first failed or cut step decides it and later steps for it are skipped. The 3D blocks are solved alone first
    (solve_check), then built, and each outcome is judged by one rule against main's last result (--baseline report.json;
    --solve-baseline for the solve stage, optional: without it a failed block has "no result on main"). With
    --before <tree> the before side is main's tree: a failed before build is main's outcome (res["main_error"]), this
    tree is still built in the time left and judged on its own (ok reads "ok (main failed)", failed reads "fails on main
    too"); if the deadline cuts the before side the run is a cut. Only a junction where main is ok and this tree failed
    or measured worse (worse) stops the run early; "fails on main too" and "no result on main" continue and still exit 1
    when this tree failed. A cut stops the run, exits 1 and is never written to --history; every ok or failed outcome
    is, solve stage included. Bounded by --iteration-limit for the whole run."""
    import solve_check
    t0 = time.monotonic()
    a.deadline = t0 + float(a.iteration_limit)
    left = lambda: max(0.0, a.deadline - time.monotonic())     # noqa: E731
    baseline = load_report(a.baseline)
    solve_base = load_report(a.solve_baseline) if a.solve_baseline else {}
    history = load_history(a.history)

    def note(name, res, label, worse, seconds, timed_out=False, blocks=None):
        if not a.history:
            return
        if not blocks:
            blocks = solve_check.failed_blocks({"label": label or "", "error": (res or {}).get("error") or ""})
        entry = {"red": bool(red(res)) or junction_outcome(res)[0] == "failed", "worse": bool(worse),
                 "s": round(seconds, 1), "timed_out": bool(timed_out), "label": label}
        if blocks:
            entry["failed_blocks"] = list(blocks)
        save_history(a.history, name, entry, history)

    def solve_main(name):
        if not solve_base or name not in solve_base:
            return "none"
        return "ok" if solve_base[name].get("status") == "ok" else "failed"

    names = [j["name"] for j in junctions]
    by_name = {j["name"]: j for j in junctions}
    not_run = list(names)
    results = []
    skipped = set()
    failed_names = []
    stage = "solve"
    why = None
    stop = False
    if not a.reuse:
        specs = solve_check.specs([by_name[n] for n in names])
        for spec in specs:
            name = spec[0]
            if left() <= 0:
                why = f"the {a.iteration_limit:g} s limit reached"
                stop = True
                break
            rem = left()
            timeout = min(solve_check.TIMEOUT_S, rem)
            deadline_limited = rem <= solve_check.TIMEOUT_S
            t = time.time()
            first = solve_check.failed_blocks(history.get(name))
            if not first:
                first = solve_check.failed_blocks(solve_base.get(name, {})) if solve_base else []
            run_spec = spec + (first, True) if first else spec + ((), True)
            got = solve_check.run([run_spec], a.cache or SOLVE_CACHE, timeout,
                                  None if a.solve_answers == "off" else a.solve_answers, log)
            r = got[name]
            if r.get("status") == "ok":
                continue
            if name in not_run:
                not_run.remove(name)
            secs = time.time() - t
            if r.get("status") == "timeout" and deadline_limited:
                label = f"cut: solve stopped by the iteration limit ({timeout:.0f} s)"
                log(f"iteration: {name}: {label}")
                why = f"the {a.iteration_limit:g} s limit reached: {label}"
                stop = True
                break
            reason = "; ".join(r.get("failures", [])) or ("solve timed out at its own limit" if r.get("status") == "timeout"
                                                          else f"solve {r.get('status')}")
            reason = reason[:300]
            res_s = {"name": name, "error": reason, "seconds": {"before": None, "after": None}, "timed_out": []}
            label, worse = against_main("failed", reason, res_s, None, solve_main(name))
            note(name, res_s, label, worse, secs, r.get("status") == "timeout", r.get("failed_blocks"))
            results.append({"name": name, "error": label, "seconds": {"before": None, "after": None}, "timed_out": []})
            skipped.add(name)
            log(f"iteration: {name}: {label}")
            if worse:
                why = f"{name}: {label}"
                stop = True
                break
            failed_names.append(name)
    if not stop and any(n not in skipped for n in names):
        stage = "build"
        base_limit = float(a.side_limit)
        try:
            for name in names:
                if name in skipped:
                    continue
                if left() <= 0:
                    why = f"the {a.iteration_limit:g} s limit reached"
                    stop = True
                    break
                j = by_name[name]
                a.side_limit = min(base_limit, max(0.05, left()))
                t = time.time()
                res = run_junction(j, a, lambda m, n=name: log(f"[{n}] {m.strip()}"))
                results.append(res)
                if name in not_run:
                    not_run.remove(name)
                outcome, label, worse = judge_junction(res, baseline_junction(baseline, name))
                secs = time.time() - t
                log(f"iteration: {name}: {label}")
                if outcome == "cut":
                    why = f"the {a.iteration_limit:g} s limit reached: {res.get('cut') or label}"
                    stop = True
                    break
                note(name, res, label, worse, secs, "after" in (res.get("timed_out") or []))
                if worse:
                    why = f"{name}: {label}"
                    stop = True
                    break
                if outcome == "failed":
                    failed_names.append(name)
        finally:
            a.side_limit = base_limit
    elapsed = time.monotonic() - t0
    if stop:
        log(f"iteration: stopped at stage {stage} after {elapsed:.0f} s: {why}")
    elif failed_names:
        log(f"iteration: failed in {elapsed:.0f} s: {', '.join(failed_names)}")
    else:
        log(f"iteration: completed solve and build in {elapsed:.0f} s")
    log(f"iteration: stage reached: {stage}; not run: {', '.join(n for n in names if n in not_run) or 'none'}")
    if results and a.sides != ["before"]:
        log(write_report(results, a))
    return 1 if stop or failed_names else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--before", help="the Earth tree before the change (its server/); not needed with --before-from")
    ap.add_argument("--after", default=REPO, help="the Earth tree after it (default: the one these evals live in)")
    ap.add_argument("--out", default="earth-eval")
    ap.add_argument("--set", default=DEFAULT_SET, help="the junctions (default server/evals/junctions.json)")
    ap.add_argument("--only", help="comma list of the set's junction names to run")
    ap.add_argument("--at", type=ev.parse_pair, help="lat,lon of a point of its own instead of the set")
    ap.add_argument("--radius", type=float, default=40.0, help="m round --at")
    ap.add_argument("--name", default="point", help="--at's name")
    ap.add_argument("--views", default="overview,top,SW", help="the picture's columns (earth_view's views); default "
                    "overview,top,SW: 3 x 2 with before and after")
    ap.add_argument("--image", default=PANEL, help="one view's pixels, WxH")
    ap.add_argument("--reuse", action="store_true", help="draw from the data a former run left (no build)")
    ap.add_argument("--before-from", help="a former run's --out whose before sides are taken as they are (the upstream "
                    "capture): only the after tree is built (default when neither --before nor --before-from is given: "
                    f"{DEFAULT_BEFORE_FROM}; a missing default fails naming it)")
    ap.add_argument("--sides", default="before,after", help="the sides built: before (a capture for --before-from: no "
                    "comparison), or before,after")
    ap.add_argument("--jobs", type=int, default=1, help="junctions built at once (each side its own process)")
    ap.add_argument("--labels", default="before,after", help="the two sides' names on the views, e.g. upstream,latest")
    ap.add_argument("--side-limit", type=float, default=SIDE_LIMIT_S, metavar="SECONDS",
                    help="--mode iteration: s a side's build may take from its process's start (the wait for the "
                    "machine's memory not counted): then its process tree is stopped and the junction is timed out, a "
                    "failure and a critical zone (default %(default)g); full mode has no side limit")
    ap.add_argument("--no-buildings", action="store_true")
    ap.add_argument("--cache", help="Earth's map data cache (earth_view's default otherwise)")
    ap.add_argument("--fail-fast", action="store_true", help="stop at the first red junction (exit 1), one junction at a "
                    "time, and stop an after side's build at its first infeasible system / network, Python error or "
                    "failed allocation (FAIL_LINES); with --history, the junctions red last time first")
    ap.add_argument("--history", help="a json of each junction's last result (red, worse, seconds, label), read for the "
                    f"order and written after each junction (default: {DEFAULT_HISTORY}, shared by every --out; safe "
                    "for two runs ending together)")
    ap.add_argument("--fail-on-change", action="store_true", help="exit 1 if a junction not in --expect changed")
    ap.add_argument("--expect", default="", help="comma list of the junctions the change is about")
    ap.add_argument("--mode", choices=("full", "iteration"), default="full",
                    help="iteration: the work loop's bounded mode: the change's junctions (--expect or --only), their 3D "
                         "blocks solved alone first, builds stopped at the first failure worse than main's last "
                         "(--baseline), --iteration-limit for the whole run. full: no side limit and no run limit, "
                         "every junction to completion or its own error, with --pr N the results table posted to the PR")
    ap.add_argument("--iteration-limit", type=float, default=ITERATION_S, metavar="SECONDS",
                    help="s --mode iteration may take for the whole run, from when it has the heavy-run lock "
                         "(default %(default)g)")
    ap.add_argument("--baseline", help="a report.json of a run on main: main's last result for the outcome labels "
                    f"(default for --mode iteration and --mode full --pr: {DEFAULT_BASELINE}; a missing default fails "
                    "naming it)")
    ap.add_argument("--pr", type=int, metavar="N", help="--mode full: post the results table to pull request N "
                    "through gh (a new comment per run naming its commit)")
    ap.add_argument("--solve-baseline", help="a solve_check --out json of main: the solve stage's main's last result "
                    "(optional; without it a failed block reads no result on main, never new)")
    ap.add_argument("--solve-answers", default=SOLVE_ANSWERS,
                    help="the folder solve_check keeps each program's answer in ('off': none; --mode iteration)")
    a = ap.parse_args(ev.joined_pairs(sys.argv[1:] if argv is None else argv, ("--at",)))
    if not (a.before or a.before_from):
        if not os.path.isdir(DEFAULT_BEFORE_FROM):
            sys.exit(f"--before / --before-from not given and the default capture is missing: {DEFAULT_BEFORE_FROM}")
        a.before_from = DEFAULT_BEFORE_FROM
    if a.mode == "iteration":
        if not a.baseline:
            if not os.path.isfile(DEFAULT_BASELINE):
                sys.exit(f"--baseline not given and the default is missing: {DEFAULT_BASELINE}")
            a.baseline = DEFAULT_BASELINE
        elif not os.path.isfile(a.baseline):
            sys.exit(f"--baseline file is missing: {a.baseline}")
        a.fail_fast = True
        a.profile = True
        a.search_conflict = False
        a.iteration = True
        a.unbounded = False
        if a.jobs != 1:
            ap.error("--mode iteration runs one junction at a time")
    else:
        if a.baseline and not os.path.isfile(a.baseline):
            sys.exit(f"--baseline file is missing: {a.baseline}")
        if a.pr and not a.baseline:
            if not os.path.isfile(DEFAULT_BASELINE):
                sys.exit(f"--baseline not given and the default is missing: {DEFAULT_BASELINE}")
            a.baseline = DEFAULT_BASELINE
        a.profile = True
        a.search_conflict = True
        a.iteration = False
        a.unbounded = True
        a.side_limit = None
        if a.jobs != 1:
            ap.error("--mode full runs one junction at a time")
    a.deadline = None
    a.before_tree = a.before
    a.before = a.before or a.before_from     # (what the report and the pictures name as before)
    a.before, a.after, a.out = os.path.abspath(a.before), os.path.abspath(a.after), os.path.abspath(a.out)
    a.before_from = os.path.abspath(a.before_from) if a.before_from else None
    a.history = os.path.abspath(a.history) if a.history else DEFAULT_HISTORY
    a.labels = [s.strip() for s in a.labels.split(",")]
    a.sides = [s.strip() for s in a.sides.split(",") if s.strip()]
    if a.sides not in (["before"], ["before", "after"]):
        sys.exit("--sides: before, or before,after")
    if len(a.labels) != 2 or not all(a.labels):
        sys.exit("--labels: two names, before,after")
    if not a.reuse and "after" in a.sides and a.profile:
        earth_profile.pyspy()           # (stops here without py-spy: no run without its profiles, #814)
    os.makedirs(a.out, exist_ok=True)
    turn = (lambda: None)
    if not a.reuse:             # (a build: one heavy run at a time on the machine, drivability and the suite too, #326)
        sys.path.append(os.path.join(REPO, "server", "tests"))
        import heavylock
        heavylock.take("earth_eval " + a.out)
        # (between its junctions a build lets a run queued behind it go first, and goes on after it, #419: a
        # drivability run waited hours behind a whole set's build)
        turn = (lambda: heavylock.turn("earth_eval " + a.out, sys.stdout))

    if hasattr(sys.stdout, "reconfigure"):      # (the report's arrows on a redirected Windows console: cp1252 could not)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    def log(msg):
        print(msg, flush=True)

    def named(n):       # (every line with its junction's name: junction_page reads '[name] after: N s')
        return lambda m: log(f"[{n}] {m.strip()}")

    if a.at:
        junctions = [{"name": a.name, "what": f"the point {a.at[0]}, {a.at[1]}", "at": list(a.at), "radius": a.radius}]
    else:
        junctions = load_set(a.set)
        if a.only:
            want = {s.strip() for s in a.only.split(",") if s.strip()}
            unknown = want - {j["name"] for j in junctions}
            if unknown:
                sys.exit(f"not in {a.set}: {', '.join(sorted(unknown))}")
            junctions = [j for j in junctions if j["name"] in want]
    if a.mode == "iteration" and a.expect:
        want = {s.strip() for s in a.expect.split(",") if s.strip()}
        unknown = want - {j["name"] for j in junctions}
        if unknown:
            sys.exit(f"not in {a.set}: {', '.join(sorted(unknown))}")
        junctions = [j for j in junctions if j["name"] in want]
    history = load_history(a.history)
    if a.mode == "iteration":
        return run_iteration(a, fail_first(junctions, history), log)
    baseline = load_report(a.baseline) if a.baseline else {}
    all_junctions = list(junctions)
    full = a.mode == "full" and a.sides != ["before"]
    resume = full and not a.reuse
    results_by_name = {}
    if full:
        state = tree_state(a.after)
        state_path = os.path.join(a.out, FULL_STATE)
        if os.path.isfile(state_path):
            try:
                with open(state_path, encoding="utf-8") as f:
                    old = json.load(f).get("commit")
            except (OSError, ValueError):
                old = None
            if old != state:
                sys.exit(f"--out {a.out} holds full results for tree {old}, not {state}: use another --out")
        else:
            write_json_atomic(state_path, {"commit": state})
        if resume:
            for j in all_junctions:
                p = os.path.join(a.out, FULL_RESULTS, j["name"] + ".json")
                if os.path.isfile(p):
                    try:
                        with open(p, encoding="utf-8") as f:
                            results_by_name[j["name"]] = json.load(f)
                    except (OSError, ValueError) as ex:     # noqa: BLE001 (an unreadable saved result runs again)
                        log(f"full: ignoring unreadable {p}: {ex}")
            done_here = sum(j["name"] in results_by_name for j in junctions)
            if done_here:
                log(f"full: resuming in {a.out} for tree {state}: {done_here} junctions already done")
            junctions = [j for j in junctions if j["name"] not in results_by_name]
    if a.fail_fast:
        junctions = fail_first(junctions, history)
    results = []

    def post_table():
        if not a.pr:
            return True
        try:
            post_pr_comment(a.pr, pr_results_body(results, baseline), tree_commit(a.after), log)
            return True
        except Exception as ex:                 # noqa: BLE001 (gh's failure is reported, the run still exits 1)
            log(f"pr: could not post to #{a.pr}: {ex}")
            return False

    if a.jobs > 1 and not a.fail_fast:     # (each side is its own earth_view process: junctions side by side)
        from concurrent.futures import ThreadPoolExecutor
        for b in range(0, len(junctions), a.jobs):  # (a.jobs at a time, the lock's turn given between them)
            if b:
                turn()
            def one(j):
                res = run_junction(j, a, named(j["name"]))
                if full:
                    if resume:
                        results_by_name[j["name"]] = res
                    write_json_atomic(os.path.join(a.out, FULL_RESULTS, j["name"] + ".json"), res)
                return res

            with ThreadPoolExecutor(a.jobs) as ex:
                results += list(ex.map(one, junctions[b:b + a.jobs]))
    else:
        for i, j in enumerate(junctions):
            if i:
                turn()
            t = time.time()
            try:
                res = run_junction(j, a, named(j["name"]))
            except Exception as ex:             # noqa: BLE001 (one junction's failure is its row; the others go on)
                res = {"name": j["name"], "what": j.get("what", ""), "error": f"{type(ex).__name__}: {ex}",
                       "seconds": {"before": None, "after": None}, "timed_out": []}
                log(f"{j['name']}: failed with exception: {res['error']}")
            results.append(res)
            if full:
                if resume:
                    results_by_name[j["name"]] = res
                write_json_atomic(os.path.join(a.out, FULL_RESULTS, j["name"] + ".json"), res)
            base = baseline_junction(baseline, j["name"]) if baseline else None
            outcome, label, worse = judge_junction(res, base) if a.sides != ["before"] else ("ok", None, False)
            why = red(res) if a.sides != ["before"] else res.get("error")
            if a.history:
                entry = {"red": bool(why), "s": round(time.time() - t, 1), "timed_out": bool(res.get("timed_out"))}
                if baseline:
                    entry.update({"worse": bool(worse), "label": label})
                save_history(a.history, j["name"], entry, history)
            if a.pr and label is not None:
                log(f"{j['name']}: {label}")
            if a.fail_fast and why:
                left = [x["name"] for x in junctions[i + 1:]]
                log(f"fail-fast: {j['name']} is red ({why}); stopped" + (f", not run: {', '.join(left)}" if left else ""))
                break
    if resume:
        results = [results_by_name[j["name"]] for j in all_junctions if j["name"] in results_by_name]
    if a.sides == ["before"]:
        bad = [r["name"] for r in results if r.get("error")]
        log(f"captured {len(results) - len(bad)} of {len(results)} before sides" + (f"; failed: {', '.join(bad)}" if bad else ""))
        return 1 if bad else 0
    posted = post_table()
    log(write_report(results, a))
    if not posted:
        return 1
    if a.fail_fast and any(red(r) for r in results):
        return 1
    timed = [r["name"] for r in results if r.get("timed_out")]
    if timed:
        lim = f"{a.side_limit:g} s" if a.side_limit is not None else "their own limit"
        log(f"timed out at {lim}: {', '.join(timed)}")
        return 1
    expect = {s.strip() for s in a.expect.split(",") if s.strip()}
    bad = [r["name"] for r in results if (r.get("changed") or r.get("worse")) and r["name"] not in expect]
    if a.fail_on_change and bad:
        log(f"changed and not expected: {', '.join(bad)}")
        return 1
    judged = [judge_junction(r, baseline_junction(baseline, r["name"]) if baseline else None) for r in results]
    if any(outcome in ("failed", "cut") or worse for outcome, _label, worse in judged):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
