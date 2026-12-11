"""tq449 slice 1, instrumentation only (BNGE_JOBTRACE): mtarchive.Archives.fetch's waits on its read pool's futures
(the dem-archive range reads past the first, which the calling thread reads itself) as f_mtarchive helper waits of a
plan window's thread (jobtrace.fut_result, tq441's machinery: recorded only on a thread with an open plan window, only
when the future was not done, a "wait" record when BLOCK_REC_S or longer). Off: the call as before (one test of
jobtrace.ON per future), nothing of jobtrace called. Either way the same tiles, the same Deferred / failures."""
import ast
import os
import subprocess
import sys
import threading
import time as _real_time
import types
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
sys.path.insert(0, str(SERVER))

import jobtrace  # noqa: E402
import mtarchive  # noqa: E402
import netfetch  # noqa: E402

# three z16 tiles apart in one archive (gaps between them: three range reads, MERGE_GAP 0) and one it lacks
LOC = {(16, 100, 200): (0, 10), (16, 101, 200): (1000, 11), (16, 102, 200): (2000, 12)}
GONE = (16, 103, 200)
TILES = {k: bytes([i + 1]) * ln for i, (k, (_off, ln)) in enumerate(sorted(LOC.items()))}
KEYS = sorted(LOC) + [GONE]


class _Region:
    """A Region as fetch uses it: locate (directories) and get (one range read); reads past the first wait for gate
    (so the pool's futures are not done when the calling thread reaches them); fail: {offset: exception}."""

    def __init__(self, gate=None, fail=None):
        self.gate, self.fail = gate, dict(fail or {})
        self.blob = bytearray(3000)
        for k, (off, ln) in LOC.items():
            self.blob[off:off + ln] = TILES[k]
        self.reads = []
        self._lock = threading.Lock()

    def locate(self, ks, kind):
        return {k: LOC.get(k) for k in ks}

    def get(self, a, b, kind):
        with self._lock:
            self.reads.append(a)
        if a != 0 and self.gate is not None:
            self.gate.wait(60)
        if a in self.fail:
            raise self.fail[a]
        return bytes(self.blob[a:b])


def _ranges(offs, lens, gap, max_run):
    """pmt_ranges for tiles that never touch (as the native one gives them: one run each, in offset order)."""
    return [(offs[i], offs[i] + lens[i], [i]) for i in sorted(range(len(offs)), key=lambda i: offs[i])]


class _DonePool:
    """A pool whose futures are done when submit returns (the calling thread never blocks on them)."""

    def submit(self, fn, *a):
        f = Future()
        try:
            f.set_result(fn(*a))
        except BaseException as e:      # noqa: BLE001 (handed to the future, as a pool does)
            f.set_exception(e)
        return f


def archives(region, pool=None):
    """An Archives with its region lookup stubbed (every key in region) and its read pool."""
    arc = mtarchive.Archives.__new__(mtarchive.Archives)
    arc.pool = pool if pool is not None else ThreadPoolExecutor(2, thread_name_prefix="dem-archive")
    arc.stats = {"reads": 0, "tiles": 0, "missing": 0}
    arc._group = lambda keys: {region: list(dict.fromkeys(keys))}
    return arc


def stub_ranges():
    """A patcher (with / start-stop) of mtarchive's native module: its pmt_ranges _ranges (no earthfast needed)."""
    return mock.patch.object(mtarchive, "fast", types.SimpleNamespace(_ef=types.SimpleNamespace(pmt_ranges=_ranges)))


def expected():
    return {**TILES, GONE: None}


class FakeEf:
    """The native writer's calls the glue makes, recorded (as test_jobtrace_cpu's)."""

    def __init__(self):
        self.lines = []
        self._fr = threading.local()

    def _frames(self):
        if not hasattr(self._fr, "s"):
            self._fr.s = []
        return self._fr.s

    def jobtrace_frame_begin(self):
        self._frames().append({})
        return len(self._frames()) - 1

    def jobtrace_wait(self, kind, secs):
        for fr in self._frames():
            e = fr.setdefault(kind, [0.0, 0])
            e[0] += secs
            e[1] += 1

    def jobtrace_frame_end(self, tok, ev, fields):
        fr = self._frames()[tok]
        del self._frames()[tok:]
        self.lines.append(dict(fields, ev=ev, waits=fr))
        return True

    def jobtrace_emit(self, ev, fields=None):
        self.lines.append(dict(fields or {}, ev=ev))
        return True

    def jobtrace_stats(self):
        return True, 0, 0

    def of(self, ev):
        return [r for r in self.lines if r["ev"] == ev]


def _guarded(node, parents):
    """Whether node sits in an `if jobtrace.ON` branch or the true arm of `... if jobtrace.ON else ...` (never
    `not jobtrace.ON`; an `and` with it an operand counts)."""
    def flag(n):
        return (isinstance(n, ast.Attribute) and n.attr == "ON" and isinstance(n.value, ast.Name)
                and n.value.id == "jobtrace")

    def is_on(t):
        return flag(t) or (isinstance(t, ast.BoolOp) and isinstance(t.op, ast.And) and any(flag(v) for v in t.values))
    child = node
    for p in reversed(parents):
        if isinstance(p, ast.If) and is_on(p.test) and child in p.body:
            return True
        if isinstance(p, ast.IfExp) and is_on(p.test) and child is p.body:
            return True
        child = p
    return False


def _fetch_def():
    tree = ast.parse((SERVER / "mtarchive.py").read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Archives")
    return tree, next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "fetch")


class OffPathTest(unittest.TestCase):
    def test_every_jobtrace_use_in_fetch_is_behind_the_flag(self):
        """Archives.fetch names jobtrace only behind jobtrace.ON (its f_mtarchive wait); the off arm is the call as it
        was (self._safe(f.result)); mtarchive imports jobtrace at its top."""
        tree, fn = _fetch_def()
        self.assertTrue(any(isinstance(n, ast.Import) and any(a.name == "jobtrace" for a in n.names)
                            for n in tree.body), "mtarchive imports jobtrace")
        uses, stack = [], []

        def visit(n):
            if (isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "jobtrace"
                    and n.attr != "ON"):
                uses.append(n)
                self.assertTrue(_guarded(n, stack), f"mtarchive.py:{n.lineno}: jobtrace.{n.attr} not behind "
                                                    "jobtrace.ON")
            stack.append(n)
            for c in ast.iter_child_nodes(n):
                visit(c)
            stack.pop()
        visit(fn)
        self.assertEqual([u.attr for u in uses], ["fut_result"], "the one hook: fut_result")
        ifexp = [n for n in ast.walk(fn) if isinstance(n, ast.IfExp) and _guarded(n.body, [n])]
        self.assertEqual(len(ifexp), 1)
        self.assertEqual(ast.unparse(ifexp[0].body), "self._safe(jobtrace.fut_result, 'f_mtarchive', f)")
        self.assertEqual(ast.unparse(ifexp[0].orelse), "self._safe(f.result)")

    def test_off_calls_nothing_and_returns_every_tile(self):
        """Off (BNGE_JOBTRACE unset): jobtrace's hooks patched to raise (a BaseException: _safe cannot swallow it), a
        fetch of 3 runs whose pool futures are not done when reached returns every tile and the missing one; no
        jobtrace thread."""
        code = r'''
import sys, threading
sys.path.insert(0, sys.argv[1])
import jobtrace
assert not jobtrace.ON
called = []
class Called(BaseException):
    pass
def boom(*a, **k):
    called.append(a)
    raise Called("called with the trace off")
for name in ("fut_result", "ev_wait", "locked", "plan_begin", "_into", "_blocked", "_tick_ensure", "_sched"):
    setattr(jobtrace, name, boom)
import test_mtarchive_trace as t
gate = threading.Event()
threading.Timer(0.1, gate.set).start()
region = t._Region(gate)
arc = t.archives(region)
with t.stub_ranges():
    got = arc.fetch(t.KEYS)
arc.pool.shutdown()
assert got == t.expected(), got
assert sorted(region.reads) == [0, 1000, 2000], region.reads
assert arc.stats == {"reads": 3, "tiles": 3, "missing": 1}, arc.stats
assert not called, called
assert not [x for x in threading.enumerate() if x.name.startswith("jobtrace")], threading.enumerate()
print("ok")
'''
        env = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_JOBTRACE")}
        env["PYTHONPATH"] = str(SERVER) + os.pathsep + env.get("PYTHONPATH", "")
        r = subprocess.run([sys.executable, "-c", code, str(TESTS)], env=env, cwd=str(SERVER), capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        self.assertEqual(r.stdout.split()[-1], "ok")


HOLD_S = 0.25      # s the fake clock moves while the calling thread is inside its first future wait


class _Clock:
    """jobtrace's time module with perf_counter (the helper waits' clock) a fake one the test moves; the rest real."""

    def __init__(self):
        self.now = 1000.0

    def perf_counter(self):
        return self.now

    def __getattr__(self, name):
        return getattr(_real_time, name)


class OnTest(unittest.TestCase):
    """The trace on with a fake writer (no native module, no file) and a fake wait clock: no real sleep is measured.
    The held reads are released only once the calling thread has entered its first future wait (jobtrace._into, which
    fut_result calls only for a future not done), so every run has exactly one HOLD_S wait whatever the machine's
    load; the later futures' waits (if any) last 0 fake s, under BLOCK_REC_S."""

    def setUp(self):
        self.ef = FakeEf()
        self.clock = _Clock()
        for p in (mock.patch.object(jobtrace, "ON", True), mock.patch.object(jobtrace, "_ef", self.ef),
                  mock.patch.dict(jobtrace._windows, clear=True), mock.patch.dict(jobtrace._waiting, clear=True),
                  mock.patch.object(jobtrace, "_tick_loop", lambda: None),
                  mock.patch.dict(jobtrace._tick, pid=None, thread=None, census=None), stub_ranges(),
                  mock.patch.object(jobtrace, "time", self.clock)):
            p.start()
            self.addCleanup(p.stop)

    def _fetch(self, region, pool=None, window=True):
        """Fetch KEYS; region.gate (if any) set by a helper thread once the calling thread is inside a future wait
        (then the fake clock moved HOLD_S first); (tiles, plan record or None)."""
        entered = threading.Event()
        real_into = jobtrace._into

        def into(kind):
            try:
                return real_into(kind)          # (its t0 read before the clock moves)
            finally:
                entered.set()

        def release():
            entered.wait(60)        # (never set: a bug; the reads go on after the gate's own timeout, the test fails)
            self.clock.now += HOLD_S
            region.gate.set()
        if region.gate is not None:
            t = threading.Thread(target=release, daemon=True)
            t.start()
            self.addCleanup(t.join, 90)
        arc = archives(region, pool)
        if isinstance(arc.pool, ThreadPoolExecutor):
            self.addCleanup(arc.pool.shutdown)
        tok = jobtrace.plan_begin((14, 1, 1)) if window else None
        try:
            with mock.patch.object(jobtrace, "_into", into):
                got = arc.fetch(KEYS)
        finally:
            if window:
                jobtrace.plan_end(tok, (14, 1, 1), True, mock.Mock(n=0, lidar=0), [])
        if region.gate is not None:
            self.assertTrue(entered.is_set(), "the calling thread never waited on a future")
        plans = self.ef.of("plan")
        return got, (plans[0] if plans else None)

    def _waits(self):
        return [r for r in self.ef.of("wait") if r.get("kind") == "f_mtarchive"]

    def test_a_blocked_read_in_a_plan_window_is_an_f_mtarchive_wait(self):
        got, plan = self._fetch(_Region(threading.Event()))
        self.assertEqual(got, expected())
        self.assertIn("f_mtarchive", plan["waits"])
        self.assertAlmostEqual(plan["waits"]["f_mtarchive"][0], HOLD_S, places=6)
        w = self._waits()
        self.assertEqual([(r["s"], r["cls"]) for r in w], [(HOLD_S, "helper")], self.ef.lines)
        self.assertEqual(jobtrace._waiting, {})
        self.assertEqual(jobtrace._windows, {})

    def test_outside_a_plan_window_nothing(self):
        got, plan = self._fetch(_Region(threading.Event()), window=False)
        self.assertEqual(got, expected())
        self.assertIsNone(plan)
        self.assertEqual(self.ef.lines, [])
        self.assertEqual(jobtrace._waiting, {})

    def test_done_futures_no_wait(self):
        got, plan = self._fetch(_Region(), pool=_DonePool())
        self.assertEqual(got, expected())
        self.assertNotIn("f_mtarchive", plan["waits"])
        self.assertEqual(self._waits(), [])

    def test_failures_and_deferred_as_off(self):
        """A read failing (FetchError, OSError, ValueError) or refused (Deferred) on a pool future: the same tiles
        (or the same Deferred raised) with the trace on as off; the wait still recorded, the thread's state clean."""
        cases = {"fetcherror": {1000: netfetch.FetchError("boom")}, "oserror": {2000: OSError("disk")},
                 "valueerror": {1000: ValueError("bad")},
                 "deferred_one": {1000: netfetch.Deferred("busy")},
                 "deferred_all": {0: netfetch.Deferred("busy"), 1000: netfetch.Deferred("busy"),
                                  2000: netfetch.Deferred("busy")}}
        for name, fail in cases.items():
            with self.subTest(name):
                out = {}
                for on in (False, True):
                    self.ef.lines.clear()
                    # (off: no hook to release a gate on, and the result does not depend on timing: reads not held)
                    with mock.patch.object(jobtrace, "ON", on):
                        try:
                            out[on] = self._fetch(_Region(threading.Event() if on else None, fail), window=on)[0]
                        except netfetch.Deferred as e:
                            out[on] = ("raised", type(e).__name__)
                    if on:
                        self.assertEqual([r["s"] for r in self._waits()], [HOLD_S], self.ef.lines)
                    else:
                        self.assertEqual(self.ef.lines, [])
                self.assertEqual(out[True], out[False])
                self.assertEqual(jobtrace._waiting, {})
                self.assertEqual(jobtrace._windows, {})
        self.assertEqual(out[True], ("raised", "Deferred"), "deferred_all: every run refused")

    def test_an_unexpected_exception_still_propagates(self):
        """An exception _safe does not catch (RuntimeError) leaves fetch as before, the wait still closed."""
        with self.assertRaises(RuntimeError):
            self._fetch(_Region(threading.Event(), {1000: RuntimeError("bug")}))
        self.assertEqual(jobtrace._waiting, {})


class NamesTest(unittest.TestCase):
    def test_new_names_collide_with_no_gated_state(self):
        """(tq441 failed its first gate on a `.last` collision) the names this change loads in the planning's reach
        (jobtrace.ON, jobtrace.fut_result, the kind "f_mtarchive") are no GATED_WRITES_OK target and no
        GATED_CALLS_OK callee or kind of test_plan_neutral."""
        sys.path.insert(0, str(TESTS))
        import test_plan_neutral as pn
        new = {"jobtrace", "ON", "fut_result", "f_mtarchive"}
        for (_env, _q, w) in pn.GATED_WRITES_OK:
            parts = set(w.replace("[", ".").replace("]", ".").split("."))
            self.assertFalse(new & parts, w)
        for (_env, _q, c), (_why, (_kind, what)) in pn.GATED_CALLS_OK.items():
            self.assertFalse(new & set(c.replace("(", ".").split(".")), c)
            self.assertNotEqual(what, "f_mtarchive")
            self.assertNotIn(what, (("mtarchive", "Archives.fetch"), ("jobtrace", "fut_result")))


if __name__ == "__main__":
    unittest.main()
