#!/usr/bin/env python3
"""The server tests, each module in its own process, several at a time, with live progress and an ETA.

  python3 tools/run_tests.py                     every server/tests/test_*.py
  python3 tools/run_tests.py test_roads test_dem  just these modules
  python3 tools/run_tests.py --changed server/roads.py server/grade3d/laws.py [test_x ...]
                                                 the modules a change to these files can affect, and any named

  --changed F..  the files a change touches (repository paths: what `git diff --name-only <default branch>...` lists,
                 or the work tools' git_diff): the test modules whose imports reach one of them (affected()), with the
                 modules named. A pull request runs these and drivability, not the whole suite (CLAUDE.md, #396)

  --par N        modules at a time (default 6)
  --timeout S    a module still running after S seconds is killed with its child processes (default 1500);
                 shortly before, faulthandler prints every thread's stack (where it hangs)
  --logs DIR     one live log per module (pytest -v): tail -f DIR/<module>.log (default build/test-logs)
  --slow         also the tests too slow to run unasked (bnge_timeouts.SLOW: BNGE_SLOW=1); the whole suite on main asks

Every module runs under pytest, unittest TestCases and plain test functions alike, with server/tests/conftest.py's
guards (BNGE_GPU=0, no browser, the per-test time limits of bnge_timeouts.py). (The modules written for pytest alone,
plain functions, fixtures, parametrize, were reported as 0 tests or import errors while this ran unittest, 2026-12-03.)

Prints a line for every test that fails, errors, is skipped or takes over 5 s, a status line every 30 s (modules
done, the ETA, what is running and its current test) and a summary per module. The ETA comes from the earlier runs'
times (build/test_times.json); the longest modules start first. Exit status 1 when a module did not pass.
BNGE_SKIP_DRIVE=1 skips the drive test, as with unittest discover. Each module runs with BNGE_MIRROR_AUTO_PRUNE=0
(mapdata: no mirror pruner started by a write in the test process; tests start one themselves). The whole suite holds the machine's heavy-run lock (server/tests/heavylock.py,
#326): it waits for a drivability run or an eval build already running, and they for it. A module with a test marked
heavy_run (it builds sites in a pool of workers) runs alone, never beside the others (#568).

A module whose process crashed natively is CRASH, with the crash (its NTSTATUS) and the test it was in. No crash puts a
dialog on the desktop, and every process the run starts ends with it (server/tests/runguard.py, #568).
"""
import argparse
import concurrent.futures as cf
import contextlib
import glob
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
TESTS = os.path.join(REPO_ROOT, "server", "tests")
BUILD = os.path.join(REPO_ROOT, "build")
HISTORY = os.path.join(BUILD, "test_times.json")
DEFAULT_S = 30.0        # a module never timed before
SLOW_S = 5.0            # a passing test this slow gets its own line
STATUS_S = 30.0
# the worker's own lines (_Report), each on a line of its own whatever the test printed before it
MARK = re.compile(r"^BNGE-TEST (start|ok|FAIL|ERROR|skipped|xfail|xpass) (.*)$")
SERVER = os.path.join(REPO_ROOT, "server")
ROOTS = (SERVER, TESTS, HERE)   # where a top-level import is found, in this order (the tests put server/ first)
NATIVE = ("native/", "server/fast.py")      # a change to the native sources is one to fast, the module that loads them
sys.path.append(TESTS)
import heavylock  # noqa: E402
import runguard  # noqa: E402


def _module_files():
    """{module name: file} of the server's own Python modules: each root's files, server/'s packages (grade3d, ix ...)
    as "pkg" and "pkg.sub"."""
    out = {}
    for root in reversed(ROOTS):        # (the first root wins a name)
        for f in glob.glob(os.path.join(root, "*.py")):
            out[os.path.basename(f)[:-3]] = f
    for init in glob.glob(os.path.join(SERVER, "*", "__init__.py")):
        pkg = os.path.dirname(init)
        name = os.path.basename(pkg)
        out[name] = init
        for f in glob.glob(os.path.join(pkg, "*.py")):
            if not f.endswith("__init__.py"):
                out[name + "." + os.path.basename(f)[:-3]] = f
    return out


def _imports(path, files):
    """The files of the server's own modules that the file at path imports, at any depth of its code (the tests import
    much inside their functions): import a.b and from a import b, from . import x in a package."""
    import ast
    try:
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), path)
    except (OSError, SyntaxError, ValueError):
        return set()
    here = os.path.dirname(path)
    pkg = os.path.basename(here) if os.path.exists(os.path.join(here, "__init__.py")) else None
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                parts = a.name.split(".")
                names.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level and pkg:
                base = pkg + ("." + base if base else "")
            if base:
                names.add(base)
            names.update((base + "." if base else "") + a.name for a in node.names)
    return {files[n] for n in names if n in files}


def affected(changed):
    """The test modules (names) a change to the files changed (repository paths) can affect: each test module that
    imports a changed file, itself or through the tests' own helpers (server/tests' other modules, tools/: part of the
    test); a changed test module itself; and, for a changed file that is not Python (a fixture, a golden), each test
    module whose code or helpers name the file. Not followed through the server's own modules: they import one another
    round (grading, roads, ...), so every module would reach every file; what one server module does through another is
    drivability's to measure. A change to the native sources is one to fast.py; to the runner, conftest.py or a helper
    of conftest.py's (bnge_timeouts: its hooks run under every module), one to every module."""
    files = _module_files()

    def norm(q):
        return os.path.normcase(os.path.abspath(q))
    helpers = (norm(TESTS) + os.sep, norm(HERE) + os.sep)
    want, names = set(), set()
    for c in changed:
        c = c.replace(os.sep, "/")
        if c.startswith(NATIVE[0]):
            c = NATIVE[1]
        if c.endswith(".py"):
            want.add(norm(os.path.join(REPO_ROOT, c)))
        else:
            names.add(os.path.basename(c))
    mods = sorted(glob.glob(os.path.join(TESTS, "test_*.py")))
    deps, texts = {}, {}

    def reach(f):
        """f, the files it imports, and theirs through the tests' helpers only."""
        seen, todo = set(), [f]
        while todo:
            g = todo.pop()
            if g in seen:
                continue
            seen.add(g)
            if g == f or g.startswith(helpers):
                if g not in deps:
                    deps[g] = {norm(h) for h in _imports(g, files)}
                todo.extend(deps[g] - seen)
        return seen

    def names_one(g):
        if g not in texts:
            try:
                with open(g, encoding="utf-8") as fh:
                    texts[g] = fh.read()
            except (OSError, ValueError):
                texts[g] = ""
        return any(n in texts[g] for n in names)
    every = {g for g in reach(norm(os.path.join(TESTS, "conftest.py"))) if g.startswith(helpers)} | {norm(__file__)}
    if want & every:
        return [os.path.basename(m)[:-3] for m in mods]
    out = []
    for m in mods:
        got = reach(norm(m))
        if got & want or (names and any(names_one(g) for g in got if g == norm(m) or g.startswith(helpers))):
            out.append(os.path.basename(m)[:-3])
    return out


def heavy(module):
    """True when the test module has a test marked heavy_run (heavylock.MARK: it builds sites in worker processes, a
    worker per CPU): the runner runs it alone."""
    try:
        with open(os.path.join(TESTS, module.split(".")[0] + ".py"), encoding="utf-8") as f:
            return "pytest.mark." + heavylock.MARK in f.read()
    except OSError:
        return False


class _Gate:
    """The modules' turns: any number of the others at once, a heavy one alone (#568: test_drivability's worker per
    CPU beside five other modules ran the machine out of commit memory, its sites and theirs dead of MemoryError and
    native crashes). A heavy module waiting holds back the others not yet started, so it is not starved."""

    def __init__(self):
        self.c = threading.Condition()
        self.running, self.alone, self.waiting = 0, False, 0

    @contextlib.contextmanager
    def turn(self, alone):
        with self.c:
            if alone:
                self.waiting += 1
                self.c.wait_for(lambda: not self.alone and self.running == 0)
                self.waiting -= 1
                self.alone = True
            else:
                self.c.wait_for(lambda: not self.alone and self.waiting == 0)
                self.running += 1
        try:
            yield
        finally:
            with self.c:
                if alone:
                    self.alone = False
                else:
                    self.running -= 1
                self.c.notify_all()


class Runner:
    def __init__(self, mods, par, timeout, logs, hist):
        self.mods, self.par, self.timeout, self.logs, self.hist = mods, par, timeout, logs, hist
        self.heavy = {m for m in mods if heavy(m)}
        self.gate = _Gate()
        self.lock = threading.Lock()
        self.state = {}         # module -> {start, current, t_test, n, bad, proc, killed, done}
        self.t0 = time.time()

    def say(self, msg):
        with self.lock:
            line = f"[{time.time() - self.t0:6.0f}s] {msg}"
            enc = getattr(sys.stdout, "encoding", None) or "utf-8"
            # (a test's output in a character the console's code page lacks, e.g. U+FFFD on Windows cp1252, stopped
            # the whole run with UnicodeEncodeError, CI 2026-11-15)
            print(line.encode(enc, "replace").decode(enc, "replace"), flush=True)

    def expected(self, m):
        return self.hist.get(m, {}).get("secs", DEFAULT_S)

    def kill(self, st):
        """The module's process and everything it started (servers, pool workers: on Windows they outlive a
        killed parent)."""
        p = st.get("proc")
        if p is None or p.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        else:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def timed_out(self, st):
        st["killed"] = True
        self.kill(st)

    def run(self, m):
        with self.gate.turn(m in self.heavy):
            return self._run(m)

    def _run(self, m):
        st = self.state[m] = {"start": time.time(), "current": None, "t_test": time.time(), "n": 0, "bad": [],
                              "proc": None, "killed": False}
        # the stacks only: the timer kills the tree (an exit here would leave the module's servers behind)
        # --durations was introduced in Python 3.12; the companion supports 3.10+.
        with open(os.path.join(self.logs, f"{m}.log"), "w", encoding="utf-8") as log:
            p = st["proc"] = subprocess.Popen(
                [sys.executable, "-B", "-u", os.path.abspath(__file__), "--worker", m, str(self.timeout)], cwd=TESTS, env=dict(os.environ, PYTHONUNBUFFERED="1", BNGE_MIRROR_AUTO_PRUNE="0"),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                start_new_session=os.name != "nt")      # its own process group: killpg reaches its children
            timer = threading.Timer(self.timeout, self.timed_out, (st,))
            timer.start()
            try:
                for line in p.stdout:
                    log.write(line)
                    log.flush()
                    self.parse(m, st, line.rstrip())
                p.wait()
            finally:
                timer.cancel()
        dt = time.time() - st["start"]
        crash = runguard.crash_name(p.returncode)
        res = "HANG" if st["killed"] else "CRASH" if crash else "OK" if p.returncode == 0 and "result" in st else "FAIL"
        self.say(f"== {m:26} {res:6} {dt:6.1f}s  {st['n']} tests"
                 + (f"  {crash} in {st['current'] or 'no test'}" if crash else "")
                 + (f"  bad: {', '.join(st['bad'])}" if st["bad"] else ""))
        return m, res, dt

    def parse(self, m, st, line):
        summary = re.fullmatch(r"GATE pytest (\d+) (\d+)", line)
        if summary:
            st["result"] = True
            if int(summary[2]):
                self.say(f"{m}: {summary[2]} skipped, {summary[1]} tests reported")
        if line.startswith("Timeout ("):                        # faulthandler's dump before the timeout
            self.say(f"{m:29} slow    near its timeout: stacks in {os.path.join(self.logs, m + '.log')}")
        k = MARK.match(line)
        if not k:
            return
        verdict, name = k.group(1), k.group(2).split("::", 1)[-1].replace("::", ".")      # Class.test_x[case]
        if verdict == "start":
            st["current"], st["t_test"] = name, time.time()
            return
        dt = time.time() - st["t_test"]
        st["n"] += 1
        if verdict in ("FAIL", "ERROR"):
            st["bad"].append(name)
        if verdict != "ok" or dt > SLOW_S:
            self.say(f"{m:29} {verdict[:7]:7} {dt:6.1f}s  {name}")
        st["current"], st["t_test"] = None, time.time()

    def eta(self):
        """Seconds left: the running modules' expected rest and the queued ones' times, over --par slots."""
        now = time.time()
        with self.lock:
            rest = [max(5.0, self.expected(m) - (now - s["start"])) for m, s in self.state.items() if "done" not in s]
            queued = [self.expected(m) for m in self.mods if m not in self.state]
        slots = sorted(rest + [0.0] * max(0, self.par - len(rest)))
        for q in queued:                        # in start order, each into the slot that frees first
            slots[0] += q
            slots.sort()
        return max(slots) if slots else 0.0

    def progress(self, m, s):
        now = time.time()
        tests = self.hist.get(m, {}).get("tests")
        left = self.expected(m) - (now - s["start"])
        return (f"{m} {now - s['start']:.0f}s {s['n']}/{tests if tests else '?'}"
                + (f" ~{left:.0f}s left" if left > 0 else " (over its usual time)")
                + (f" in {s['current']} {now - s['t_test']:.0f}s" if s["current"] else ""))

    def ticker(self, stop):
        while not stop.wait(STATUS_S):
            with self.lock:
                running = [(m, s) for m, s in self.state.items() if "done" not in s]
                done = len(self.state) - len(running)
            if running:
                self.say(f"{done}/{len(self.mods)} modules done, ETA ~{self.eta() / 60:.1f} min | running: "
                         + "; ".join(self.progress(m, s) for m, s in running))

    def save(self, m, dt):
        self.hist[m] = {"secs": round(dt, 1), "tests": self.state[m]["n"]}
        os.makedirs(os.path.dirname(HISTORY), exist_ok=True)
        with open(HISTORY, "w", encoding="utf-8") as f:
            json.dump(self.hist, f, indent=1, sort_keys=True)

    def all(self):
        self.say(f"{len(self.mods)} modules, {self.par} at a time, timeout {self.timeout} s, "
                 f"ETA ~{self.eta() / 60:.1f} min, logs in {self.logs}")
        stop = threading.Event()
        threading.Thread(target=self.ticker, args=(stop,), daemon=True).start()
        res = []
        ex = cf.ThreadPoolExecutor(self.par)
        try:
            for f in cf.as_completed([ex.submit(self.run, m) for m in self.mods]):
                m, r, dt = f.result()
                self.state[m]["done"] = True
                res.append((m, r, dt))
                if r != "HANG":                         # a killed run's time says nothing
                    self.save(m, dt)
        except KeyboardInterrupt:
            self.say("interrupted: stopping the running modules")
            ex.shutdown(wait=False, cancel_futures=True)
            for s in list(self.state.values()):
                self.kill(s)
            return 130
        finally:
            stop.set()
        ex.shutdown()
        bad = [(m, r) for m, r, _ in res if r != "OK"]
        self.say(f"done: {len(res) - len(bad)} OK, {len(bad)} not OK"
                 + (": " + ", ".join(f"{m} ({r})" for m, r in bad) if bad else ""))
        # Each failed module's log tail in the ordinary CI log too: a failure stays diagnosable when the
        # artifact download is unavailable (Windows cleanup errors especially). PR #1214.
        for m, r in bad:
            try:
                with open(os.path.join(self.logs, m + '.log'), encoding='utf-8', errors='replace') as fh:
                    tail = fh.readlines()[-100:]
            except OSError as e:
                self.say(f"--- {m} ({r}): no log ({e}) ---")
                continue
            self.say(f"--- {m} ({r}): last {len(tail)} log lines ---")
            for line in tail:
                self.say(line.rstrip())
        return 1 if bad else 0


class _Report:
    """pytest plugin of the worker: a line per test for the parent ("BNGE-TEST start <id>" when it starts, then its
    verdict: ok, FAIL (its call), ERROR (its setup or teardown), skipped, xfail or xpass), and the gate's tallies."""

    def __init__(self):
        self.tests = 0
        self.skipped = []           # (node id, reason)
        self.xfailed = []
        self.verdict = {}

    @staticmethod
    def line(text):
        print(f"\nBNGE-TEST {text}", flush=True)       # (on a line of its own after whatever the test printed)

    def pytest_runtest_logstart(self, nodeid, location):
        self.line(f"start {nodeid}")

    def pytest_runtest_logreport(self, report):
        v = self.verdict.get(report.nodeid)
        if report.failed:
            v = "FAIL" if report.when == "call" else v if v == "FAIL" else "ERROR"
        elif report.skipped and v is None:
            if hasattr(report, "wasxfail"):
                v = "xfail"
                self.xfailed.append(report.nodeid)
            else:
                v = "skipped"
                reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
                self.skipped.append((report.nodeid, reason))
        elif report.when == "call" and v is None:
            v = "xpass" if hasattr(report, "wasxfail") else "ok"
        self.verdict[report.nodeid] = v
        if report.when == "teardown":
            self.tests += 1
            self.line(f"{v or 'ok'} {report.nodeid}")


def worker(module, timeout):
    """One module under pytest, in this process (the parent starts it in server/tests: conftest.py's guards apply).
    module: test_x, or test_x.Class[.test] for part of it."""
    import faulthandler
    import pytest
    faulthandler.dump_traceback_later(max(1, timeout - 10))
    sys.path.insert(0, os.path.join(REPO_ROOT, "server"))     # (the server's modules, as `python -m pytest` from server/)
    parts = module.split(".")
    target = "::".join([parts[0] + ".py"] + parts[1:])
    rep = _Report()
    # (-s: a test's output in the log as it prints it; no cache folder in server/tests; one module, one process)
    code = pytest.main([target, "-v", "-s", "-rfEsxX", "--durations=5", "-p", "no:cacheprovider", "-p", "no:xdist"],
                       plugins=[rep])
    print(f"GATE pytest {rep.tests} {len(rep.skipped)}")
    if os.environ.get("BNGE_QUALITY_GATE") == "1":
        required = {"test_bake_formats", "test_determinism", "test_drivability", "test_fast",
                    "test_ground_rules", "test_plan_neutral", "test_seamprobe"}
        if parts[0] in required:
            for nodeid, reason in rep.skipped:
                if nodeid != "test_plan_neutral.py::CorpusTest::test_plans_and_facts_identical" or os.environ.get("PLAN_NEUTRAL_CORPUS") == "1":
                    print(f"FAIL required coverage skipped: {nodeid} ({reason})")
                    return 1
            if rep.xfailed or rep.tests == 0:
                return 1
    return int(code != 0 or rep.tests == 0)


def main():
    ap = argparse.ArgumentParser(description="Run the server tests module by module, with live progress.")
    ap.add_argument("modules", nargs="*", help="test modules (default: every server/tests/test_*.py)")
    ap.add_argument("--par", type=int, default=6)
    ap.add_argument("--timeout", type=int, default=1500)
    ap.add_argument("--logs", default=os.path.join(BUILD, "test-logs"))
    ap.add_argument("--changed", nargs="+", metavar="FILE", help="the files a change touches: the modules it can affect")
    ap.add_argument("--slow", action="store_true", help="also the tests too slow to run unasked (bnge_timeouts.SLOW)")
    a = ap.parse_args()
    if a.slow:
        os.environ["BNGE_SLOW"] = "1"           # (the workers' environment)
    named = [m[:-3] if m.endswith(".py") else m for m in a.modules]
    if a.changed:
        named += affected(a.changed)
        if not named:
            print("no test module imports or names those files")
            return 0
        print("%d modules: %s" % (len(set(named)), " ".join(sorted(set(named)))))
    mods = named or sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(TESTS, "test_*.py")))
    os.makedirs(a.logs, exist_ok=True)
    try:
        with open(HISTORY, encoding="utf-8") as f:
            hist = json.load(f)
    except (OSError, ValueError):
        hist = {}
    mods = list(dict.fromkeys(mods))
    if not mods:
        ap.error("no Python test modules found")
    mods.sort(key=lambda m: -hist.get(m, {}).get("secs", DEFAULT_S))     # longest first: none ends the run alone
    runguard.guard()            # (a module's crash is a line of the run, no dialog; its processes end with the run, #568)
    if not named:               # (the whole suite: a heavy run, one at a time on the machine, #326)
        heavylock.take("tools/run_tests.py, the whole suite")
    return Runner(mods, max(1, a.par), a.timeout, os.path.abspath(a.logs), hist).all()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        sys.exit(worker(sys.argv[2], int(sys.argv[3])))
    sys.exit(main())
