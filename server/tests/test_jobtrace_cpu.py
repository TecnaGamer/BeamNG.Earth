"""tq441, instrumentation only (BNGE_JOBTRACE): a plan holder's wall made attributable. The trace's per-process sampler
("cpu" records every jobtrace.SAMPLE_S: the process's CPU, its live threads, the threads in a recorded wait, and each
open plan window's thread CPU and run-queue wait), the plan record's run-queue wait, process CPU and OS thread id, and
the in-process helper waits (f_ futures, e_ another thread's in-flight fetch, l_ a thread lock) of a plan window's
thread. Off: nothing started, and every new hook sits behind a test of jobtrace.ON."""
import ast
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import jobtrace  # noqa: E402

LINUX = sys.platform.startswith("linux")


class FakeEf:
    """The native writer's calls the glue makes, recorded: frames per thread (as earthfast's are), lines in order."""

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


class Traced(unittest.TestCase):
    """The glue with the trace on and a fake writer (no native module, no file)."""

    def setUp(self):
        self.ef = FakeEf()
        for p in (mock.patch.object(jobtrace, "ON", True), mock.patch.object(jobtrace, "_ef", self.ef),
                  mock.patch.dict(jobtrace._windows, clear=True), mock.patch.dict(jobtrace._waiting, clear=True),
                  mock.patch.dict(jobtrace._wseq, clear=True),
                  mock.patch.object(jobtrace, "_tick_loop", lambda: None),     # (no real tick thread's samples)
                  mock.patch.dict(jobtrace._tick, pid=None, thread=None, census=None)):
            p.start()
            self.addCleanup(p.stop)


def _pool_spin_here(stop):
    """Busy in its own frame nearly always (a loop of is_set() alone gives the interpreter lock away inside is_set)."""
    x = 0
    while not stop.is_set():
        for _ in range(10000):
            x += 1
    return x


def _spin(stop):
    x = 0
    while not stop.is_set():
        for i in range(2000):
            x += i
    return x


class SamplerTest(Traced):
    def test_no_frame_cycle_after_a_sample(self):
        """tq456 (D1c's swallowed BufferError): a sample that read every thread's frames (a plan thread in no recorded
        wait) leaves no reference cycle: the frames dict and the sampler's own frames freed at once, never by the cycle
        collector (which kept other threads' returned locals alive till then); stacks_more the same."""
        import gc
        import types
        ev, ready = threading.Event(), threading.Event()
        t = threading.Thread(target=lambda: (ready.set(), ev.wait(10)), daemon=True)
        t.start()
        ready.wait(5)
        mine = {jobtrace._Sampler.sample.__code__, jobtrace._frames.__code__, jobtrace.stacks_more.__code__}
        try:
            jobtrace._windows[t.ident] = [t.native_id, "plans", ["14_1_1"], None]
            gc.collect()
            gc.disable()
            flags = gc.get_debug()
            gc.set_debug(gc.DEBUG_SAVEALL)
            try:
                f = jobtrace._Sampler().sample()
                dump = jobtrace.stacks_more("")
                gc.collect()
                bad = [o for o in gc.garbage if isinstance(o, types.FrameType) and o.f_code in mine]
                dicts = sum(1 for o in gc.garbage if isinstance(o, dict) and t.ident in o
                            and isinstance(o.get(t.ident), types.FrameType))
            finally:
                gc.set_debug(flags)
                gc.garbage.clear()
                gc.enable()
        finally:
            ev.set()
            t.join(5)
        self.assertEqual(len(f["plans"][0]) > 6, True, f)    # (the frames read: where it was)
        self.assertEqual((bad, dicts), ([], 0))
        self.assertIn("14_1_1", dump, dump)                  # (stacks_more really captured the parked plan thread)
        self.assertNotIn(threading.get_ident(), jobtrace._frames())     # (the sampler's: not its own tick thread)
        self.assertIn(threading.get_ident(), jobtrace._frames(True))    # (stacks_more's: the dumping thread kept)

    def test_pool_threads_top_frames(self):
        """tq469: a thread of a POOL_PREFIXES pool (named <prefix>_<n>) is in the sample's "pool" record at its top
        frame ("file.py:func", no line) with its wchan; a thread of another name is not; a name or a function that
        only looks like a pool's or holds an address-like part is never written verbatim."""
        stop = threading.Event()
        ns = {"stop": stop}
        src = "def f_0x7ffd1234(stop):\n    x = 0\n    while not stop.is_set():\n        for _ in range(10000):\n            x += 1\n"
        exec(compile(src, "/x/pooltest.py", "exec"), ns)      # (a plain file name: only the function's is odd)
        ts = [threading.Thread(target=_pool_spin_here, args=(stop,), name="gradesep-cells_0", daemon=True),
              threading.Thread(target=_pool_spin_here, args=(stop,), name="veg-geo_0", daemon=True),
              threading.Thread(target=_pool_spin_here, args=(stop,), name="gradesep-cells-192.0.2.7", daemon=True),
              threading.Thread(target=ns["f_0x7ffd1234"], args=(stop,), name="mapdata-layer_3", daemon=True)]
        for t in ts:
            t.start()
        try:
            got = None
            end = time.monotonic() + 20
            while time.monotonic() < end:   # (until both pool threads are seen in their own functions)
                f = jobtrace._Sampler().sample()
                got = {(e[0], e[1]) for e in f.get("pool") or ()}
                if {("gradesep_cells", "test_jobtrace_cpu.py:_pool_spin_here"), ("mapdata_layer", "other")} <= got:
                    break
                time.sleep(0.02)
        finally:
            stop.set()
            for t in ts:
                t.join(5)
        self.assertIn(("gradesep_cells", "test_jobtrace_cpu.py:_pool_spin_here"), got, f)
        self.assertIn(("mapdata_layer", "other"), got, f)
        self.assertEqual(sum(e[3] for e in f["pool"]), 2, f)       # (only the two pool-named threads read)
        e = [e for e in f["pool"] if e[0] == "gradesep_cells"][0]
        if LINUX:
            self.assertIsInstance(e[2], str)
        text = json.dumps(f)
        for bad in ("veg", "192.0.2.7", "0x7ffd", "f_0x"):
            self.assertNotIn(bad, text)
        self.assertEqual([x for x in self.ef.of("cpu") if "pool" in x][-1]["pool"], f["pool"])

    def test_pool_record_bounded(self):
        """tq469: 200 pool threads at 200 distinct frames: at most POOL_KEYS entries, the rest in pool_other; at most
        POOL_MAX threads read."""
        def fr(i):
            return types.SimpleNamespace(f_code=types.SimpleNamespace(co_filename=f"/x/mod_{i}.py", co_name=f"fn_{i}"),
                                         f_lineno=1)
        fake = [types.SimpleNamespace(name=f"mapdata-layer_{i}", ident=10000 + i, native_id=None) for i in range(200)]
        frames = {10000 + i: fr(i) for i in range(200)}
        f = {}
        with mock.patch.object(jobtrace.threading, "enumerate", lambda: fake):
            jobtrace._Sampler()._pools(f, frames)
        self.assertEqual(len(f["pool"]), jobtrace.POOL_KEYS)
        self.assertEqual(sum(e[3] for e in f["pool"]) + f["pool_other"], 200)
        self.assertLessEqual(len(json.dumps(f)), 64 * 64, len(json.dumps(f)))
        self.assertEqual(jobtrace._pool_frame(fr(7)), "mod_7.py:fn_7")
        self.assertEqual(jobtrace._pool_frame(types.SimpleNamespace(
            f_code=types.SimpleNamespace(co_filename="<frozen importlib._bootstrap>", co_name="_find"), f_lineno=1)),
            "other")
        self.assertEqual(jobtrace._pool_frame(fr(12345)), "other")

    def test_pool_wchan_and_suffix_rules(self):
        """tq469 fix 1 (Codex P2, P3): a wchan with an address-like or dotted part is written "other" ("0", running,
        kept); a thread whose suffix is not ASCII digits ("gradesep-cells_²") is not read."""
        fake = [types.SimpleNamespace(name=n, ident=i, native_id=i) for i, n in
                enumerate(("gradesep-cells_0", "gradesep-cells_1", "gradesep-cells_2", "gradesep-cells_3",
                           "gradesep-cells_\u00b2"))]
        wchans = {0: "0x7ffd1234", 1: "192.0.2.7", 2: "futex_wait_queue", 3: "0", 4: "futex_wait_queue"}
        f = {}
        with mock.patch.object(jobtrace.threading, "enumerate", lambda: fake), \
                mock.patch.object(jobtrace, "_wchan", lambda ntid: wchans[ntid]):
            jobtrace._Sampler()._pools(f, {})
        self.assertEqual(sorted((e[2], e[3]) for e in f["pool"]),
                         [("0", 1), ("futex_wait_queue", 1), ("other", 2)], f)
        self.assertNotIn("pool_other", f)

    def test_pool_labels_fit_the_writer(self):
        """tq469 fix 1 (Codex P1): the native writer keeps 32 rows of a list and 96 characters of a string (earthfast
        jobtrace.rs MAX_LIST, STR_MAX): 40 pool threads at 40 distinct frames give at most 32 rows, the rest in
        pool_other, every thread counted; a label past 96 characters is "other"; through the real writer the record
        reads back as made."""
        self.assertEqual(jobtrace.POOL_KEYS, 32)
        long_fn = types.SimpleNamespace(f_code=types.SimpleNamespace(co_filename="/x/" + "m" * 60 + ".py",
                                                                     co_name="f" * 60), f_lineno=1)
        self.assertEqual(jobtrace._pool_frame(long_fn), "other")
        with tempfile.TemporaryDirectory(prefix="bnge-jt-") as tmp:
            d = os.path.join(tmp, "trace")
            code = (
                "import json, types, threading, jobtrace\n"
                "assert jobtrace.ON\n"
                "def fr(i):\n"
                "    return types.SimpleNamespace(f_code=types.SimpleNamespace(co_filename='/x/mod_%d.py' % i,\n"
                "        co_name='fn_' + 'x' * 70 + '_%d' % i), f_lineno=1)\n"
                "fake = [types.SimpleNamespace(name='mapdata-layer_%d' % i, ident=10000 + i, native_id=None)\n"
                "        for i in range(40)]\n"
                "frames = {10000 + i: fr(i) for i in range(40)}\n"
                "threading.enumerate = lambda: fake\n"
                "f = {}\n"
                "jobtrace._Sampler()._pools(f, frames)\n"
                "jobtrace.emit('cpu', **f)\n"
                "jobtrace.flush(3000)\n"
                "print(json.dumps(f))\n")
            env = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_JOBTRACE")}
            env.update(BNGE_JOBTRACE=d, PYTHONPATH=str(HERE) + os.pathsep + env.get("PYTHONPATH", ""))
            r = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(HERE), capture_output=True, text=True,
                               timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            made = json.loads(r.stdout.strip().splitlines()[-1])
            recs = [json.loads(ln) for f in sorted(Path(d).glob("jt-*.jsonl"))
                    for ln in f.read_text(encoding="utf-8").splitlines()]
            got = [x for x in recs if x.get("ev") == "cpu" and "pool" in x]
        self.assertLessEqual(len(made["pool"]), 32, made)
        self.assertEqual(sum(e[3] for e in made["pool"]) + made.get("pool_other", 0), 40, made)
        self.assertTrue(all(len(e[1]) <= 96 for e in made["pool"]), made)
        self.assertEqual(len({e[1] for e in made["pool"]}), len(made["pool"]), "no two rows the same frame")
        self.assertEqual(len(got), 1, recs)
        self.assertEqual((got[0]["pool"], got[0].get("pool_other")), (made["pool"], made.get("pool_other")))

    def test_busy_and_sleeping_plan_threads(self):
        """A plan window's busy thread shows its CPU in the samples, a sleeping one ~0; both plan records carry the
        process CPU over the window, the OS thread id and (Linux) the run-queue wait."""
        stop, opened = threading.Event(), threading.Barrier(3)

        def plan(cell, busy):
            tok = jobtrace.plan_begin(cell)
            opened.wait()
            if busy:
                _spin(stop)
            else:
                stop.wait()
            jobtrace.plan_end(tok, cell, True, mock.Mock(n=0, lidar=0), [])
        ts = [threading.Thread(target=plan, args=((14, 1, 1), True), name="plans_0"),
              threading.Thread(target=plan, args=((14, 1, 2), False), name="plans_1")]
        for t in ts:
            t.start()
        opened.wait()
        s = jobtrace._Sampler()
        time.sleep(0.6)
        f = s.sample()
        stop.set()
        for t in ts:
            t.join(5)
        self.assertEqual(self.ef.of("cpu"), [dict(f, ev="cpu")], "one cpu record a sample")
        self.assertGreater(f["dt"], 0.5)
        self.assertGreater(f["pcpu"], 0.2, "the process's CPU over the sample (the busy thread's)")
        self.assertGreaterEqual(f["threads"], 3)
        by = {p[1]: p for p in f["plans"]}
        self.assertEqual(sorted(by), ["14_1_1", "14_1_2"])
        busy, sleep = by["14_1_1"], by["14_1_2"]
        self.assertEqual((busy[5], sleep[5]), ("plans_0", "plans_1"))
        if LINUX:
            self.assertGreater(busy[2], 0.2, busy)
            self.assertLess(sleep[2], 0.05, sleep)
            self.assertGreaterEqual(sleep[3], 0.0)
            self.assertIn("run", f, "the machine's runnable count (/proc/loadavg)")
        plans = {r["cell"]: r for r in self.ef.of("plan")}
        self.assertEqual(sorted(plans), ["14_1_1", "14_1_2"])
        for r in plans.values():
            self.assertIn("pcpu", r)
            self.assertIsInstance(r["ntid"], int)
            if LINUX:
                self.assertGreaterEqual(r["rq"], 0.0)
        self.assertGreater(plans["14_1_1"]["cpu"], 0.2)
        self.assertLess(plans["14_1_2"]["cpu"], 0.05)
        self.assertGreater(plans["14_1_2"]["pcpu"], 0.2, "the process ran while the sleeper's window was open")
        self.assertEqual(jobtrace._windows, {}, "the windows closed")
        g = jobtrace._Sampler().sample()
        self.assertNotIn("plans", g, "no open window: no plan entries")

    def test_waiting_threads_counted(self):
        jobtrace._waiting[1] = "net_a_example"
        jobtrace._waiting[2] = "net_a_example"
        jobtrace._waiting[3] = "f_dem"
        f = jobtrace._Sampler().sample()
        self.assertEqual(f["waiting"], {"net_a_example": 2, "f_dem": 1})

    def test_tracked_threads_capped(self):
        for i in range(jobtrace.TRACK_MAX + 5):
            jobtrace._windows[10_000 + i] = [999_999_000 + i, "plans", ["14_0_%d" % i], None]
        f = jobtrace._Sampler().sample()
        self.assertEqual(len(f["plans"]), jobtrace.TRACK_MAX)
        self.assertEqual(f["plans_more"], 5)

    def test_windows_fallback(self):
        """No /proc (Windows, macOS): the process CPU only, the plan entries without thread numbers, no rq in the
        plan record; nothing raises."""
        with mock.patch.object(jobtrace, "_LINUX", False):
            tok = jobtrace.plan_begin((14, 3, 4))
            f = jobtrace._Sampler().sample()
            jobtrace.plan_end(tok, (14, 3, 4), True, mock.Mock(n=0, lidar=0), [])
        self.assertIn("pcpu", f)
        self.assertNotIn("run", f)
        self.assertEqual(f["plans"][0][1], "14_3_4")
        self.assertEqual(f["plans"][0][2:4], [None, None])
        p = self.ef.of("plan")[0]
        self.assertNotIn("rq", p)
        self.assertIn("pcpu", p)
        self.assertIsNone(jobtrace._sched(threading.get_native_id()) if not LINUX else None)

    @unittest.skipUnless(LINUX, "/proc/self/task")
    def test_sched_own_thread(self):
        got = jobtrace._sched(threading.get_native_id())
        self.assertEqual(len(got), 2)
        self.assertGreater(got[0], 0.0)
        self.assertIsNone(jobtrace._sched(2 ** 30), "a thread that is gone: None, never raised")

    def test_nested_window(self):
        a = jobtrace.plan_begin((14, 1, 1))
        b = jobtrace.plan_begin((14, 1, 2))
        self.assertEqual(jobtrace._windows[threading.get_ident()][2], ["14_1_1", "14_1_2"])
        jobtrace.plan_end(b, (14, 1, 2), True, mock.Mock(n=0, lidar=0), [])
        self.assertEqual(jobtrace._windows[threading.get_ident()][2], ["14_1_1"])
        jobtrace.plan_end(a, (14, 1, 1), True, mock.Mock(n=0, lidar=0), [])
        self.assertEqual(jobtrace._windows, {})


class HelperWaitTest(Traced):
    def _later(self, fn, s=0.15):
        t = threading.Timer(s, fn)
        t.start()
        self.addCleanup(t.cancel)

    def test_future_wait_in_a_plan_window(self):
        fut = Future()
        self._later(lambda: fut.set_result(7))
        tok = jobtrace.plan_begin((14, 1, 1))
        self.assertEqual(jobtrace.fut_result("f_test", fut), 7)
        done = Future()
        done.set_result(8)
        self.assertEqual(jobtrace.fut_result("f_done", done), 8, "a done future: no wait")
        jobtrace.plan_end(tok, (14, 1, 1), True, mock.Mock(n=0, lidar=0), [])
        p = self.ef.of("plan")[0]
        self.assertIn("f_test", p["waits"])
        self.assertGreater(p["waits"]["f_test"][0], 0.1)
        self.assertNotIn("f_done", p["waits"])
        w = [r for r in self.ef.of("wait") if r["kind"] == "f_test"]
        self.assertEqual(len(w), 1)
        self.assertGreater(w[0]["s"], 0.1)
        self.assertEqual(jobtrace._waiting, {})

    def test_future_exception_unchanged(self):
        fut = Future()
        self._later(lambda: fut.set_exception(KeyError("x")))
        tok = jobtrace.plan_begin((14, 1, 1))
        with self.assertRaises(KeyError):
            jobtrace.fut_result("f_test", fut)
        jobtrace.plan_end(tok, (14, 1, 1), True, mock.Mock(n=0, lidar=0), [])
        self.assertIn("f_test", self.ef.of("plan")[0]["waits"])
        self.assertEqual(jobtrace._waiting, {})

    def test_outside_a_plan_window_nothing(self):
        fut = Future()
        self._later(lambda: fut.set_result(1), 0.05)
        self.assertEqual(jobtrace.fut_result("f_test", fut), 1)
        ev = threading.Event()
        self._later(ev.set, 0.05)
        self.assertTrue(jobtrace.ev_wait("e_test", ev, 5.0))
        self.assertEqual(self.ef.lines, [])

    def test_event_and_lock_waits(self):
        ev = threading.Event()
        self._later(ev.set)
        lk = threading.Lock()
        lk.acquire()
        self._later(lk.release, 0.3)
        tok = jobtrace.plan_begin((14, 1, 1))
        self.assertTrue(jobtrace.ev_wait("e_test", ev, 5.0))
        self.assertFalse(jobtrace.ev_wait("e_none", threading.Event(), 0.02), "a timeout returns False as before")
        with jobtrace.locked("l_test", lk):
            self.assertTrue(lk.locked())
        self.assertFalse(lk.locked(), "released at the block's end")
        free = threading.Lock()
        with jobtrace.locked("l_free", free):
            pass
        jobtrace.plan_end(tok, (14, 1, 1), True, mock.Mock(n=0, lidar=0), [])
        w = self.ef.of("plan")[0]["waits"]
        self.assertGreater(w["e_test"][0], 0.1)
        self.assertIn("e_none", w)
        self.assertGreater(w["l_test"][0], 0.1)
        self.assertNotIn("l_free", w, "a lock taken at once: no wait")

    def test_interrupt_in_the_bookkeeping_leaves_the_lock_free(self):
        """(Codex P2) an exception (KeyboardInterrupt) raised by the wait's bookkeeping after the lock was taken leaves
        the lock free, as `with lk:` would: never a key lock held with no `with` body to release it."""
        lk, tok = threading.Lock(), jobtrace.plan_begin((14, 5, 5))
        lk.acquire()
        threading.Timer(0.05, lk.release).start()

        def boom(*a):
            raise KeyboardInterrupt
        with mock.patch.object(jobtrace, "_blocked", boom):
            with self.assertRaises(KeyboardInterrupt):
                with jobtrace.locked("l_test", lk):
                    self.fail("the body runs only with the lock taken and its bookkeeping done")
        self.assertTrue(lk.acquire(False), "the lock was left held")
        lk.release()
        jobtrace.plan_end(tok, (14, 5, 5), True, mock.Mock(n=0, lidar=0), [])

    def test_sample_skips_a_window_closed_while_read(self):
        """(Codex P3) a plan window closed while the sample read its thread: no entry for it (no cell None)."""
        ident, w = 12345, [threading.get_native_id(), "plans_x", ["14_6_6"], None]
        jobtrace._windows[ident] = w
        real = jobtrace._sched

        def closing(ntid):
            w[2].pop()
            jobtrace._windows.pop(ident, None)
            return real(ntid)
        with mock.patch.object(jobtrace, "_sched", closing):
            f = jobtrace._Sampler().sample()
        self.assertNotIn("plans", f)

    def test_sampler_sees_the_wait(self):
        fut = Future()
        seen = []
        tok = jobtrace.plan_begin((14, 1, 1))

        def look():
            seen.append(jobtrace._Sampler().sample())
            fut.set_result(1)
        self._later(look, 0.1)
        jobtrace.fut_result("f_test", fut)
        jobtrace.plan_end(tok, (14, 1, 1), True, mock.Mock(n=0, lidar=0), [])
        self.assertEqual(seen[0]["waiting"], {"f_test": 1})
        self.assertEqual(seen[0]["plans"][0][4], "f_test", "the plan thread's state: in that wait")


class UnrecordedWhereTest(Traced):
    def test_where_a_plan_thread_sleeps_and_pool_cpu(self):
        """tq449: a plan window's thread in no recorded wait: its sample entry adds top (innermost frame), at (the
        innermost frame in the server's folder) and wchan; one in a recorded wait adds none. Pool threads' CPU by name
        prefix from the second sample."""
        import revisit
        stop, opened = threading.Event(), threading.Barrier(2)

        def plan():
            tok = jobtrace.plan_begin((14, 1, 3))
            opened.wait()
            revisit.scoped_call(stop.wait, 5)
            jobtrace.plan_end(tok, (14, 1, 3), True, mock.Mock(n=0, lidar=0), [])
        t = threading.Thread(target=plan, name="plans_3")
        t.start()
        self.addCleanup(t.join)
        self.addCleanup(stop.set)
        opened.wait()
        time.sleep(0.1)
        s = jobtrace._Sampler()
        busy = threading.Event()
        with __import__("concurrent.futures").futures.ThreadPoolExecutor(1, thread_name_prefix="tqhelp") as ex:
            ex.submit(_spin, busy)
            s.sample()
            time.sleep(0.3)
            f = s.sample()
            busy.set()
        e = f["plans"][0]
        self.assertEqual(len(e), 10, e)
        self.assertEqual(e[9], 1, "asleep in the same window since the last sample: steady")
        self.assertIsNone(e[4])
        self.assertTrue(e[6].startswith("threading.py:"), e)
        self.assertTrue(e[7].startswith("revisit.py:") and e[7].endswith(":scoped_call"), e)
        if LINUX:
            self.assertIsInstance(e[8], str)
            self.assertGreater(f["helpers"]["tqhelp"], 0.1, f.get("helpers"))
        stop.set()
        t.join(5)
        jobtrace._waiting[1] = "net_x"
        jobtrace._windows[1] = [threading.get_native_id(), "p", ["14_1_1"], None]
        self.assertEqual(len(jobtrace._Sampler().sample()["plans"][0]), 6, "in a recorded wait: as before")

    def test_steady_only_in_the_same_state(self):
        """fix 1: a sample's entry is steady (e[9] 1) only when the thread was in no recorded wait and the same plan
        window at the last sample and this one: the window's first sample, a wait begun and ended between two samples,
        a window opened inside it: 0 (the report's "transition"); a wait begun while the entry was read: its top, at
        and wchan dropped."""
        me = threading.get_ident()
        tok = jobtrace.plan_begin((14, 1, 4))
        try:
            s = jobtrace._Sampler()
            steady = lambda: s.sample()["plans"][0]
            self.assertEqual(steady()[9], 0, "the window's first sample: it opened inside the interval")
            self.assertEqual(steady()[9], 1)
            jobtrace._wset(me, "f_x")
            jobtrace._wset(me, None)            # (a recorded wait begun and ended between two samples)
            self.assertEqual(steady()[9], 0)
            self.assertEqual(steady()[9], 1)
            inner = jobtrace.plan_begin((14, 1, 5))
            e = steady()
            self.assertEqual((e[1], e[9]), ("14_1_5", 0), "a window opened inside it")
            jobtrace.plan_end(inner, (14, 1, 5), True, mock.Mock(n=0, lidar=0), [])
            self.assertEqual(steady()[9], 0, "and closed")
            real = jobtrace._where

            def where(fr, ntid):
                jobtrace._wset(me, "f_y")       # (a wait begun while its frame and wchan were read)
                return real(fr, ntid)
            with mock.patch.object(jobtrace, "_where", where):
                e = steady()
            self.assertEqual((e[4], e[6:]), (None, [None, None, None, 0]))
            jobtrace._wset(me, None)
        finally:
            jobtrace.plan_end(tok, (14, 1, 4), True, mock.Mock(n=0, lidar=0), [])

    def test_inner_window_opened_and_closed_between_samples(self):
        """fix 2 (Codex trace3 P2): an inner plan window opened and closed between two samples leaves the same outer
        window, depth and cell, yet the interval is a transition (0): the thread's change count moved."""
        tok = jobtrace.plan_begin((14, 1, 6))
        try:
            s = jobtrace._Sampler()
            steady = lambda: s.sample()["plans"][0]
            steady()
            self.assertEqual(steady()[9], 1)
            inner = jobtrace.plan_begin((14, 1, 7))
            jobtrace.plan_end(inner, (14, 1, 7), True, mock.Mock(n=0, lidar=0), [])
            e = steady()
            self.assertEqual((e[1], e[9]), ("14_1_6", 0), "the same cell and depth, a window between: transition")
            self.assertEqual(steady()[9], 1)
        finally:
            jobtrace.plan_end(tok, (14, 1, 6), True, mock.Mock(n=0, lidar=0), [])

    def test_wait_race_with_the_cpu_read(self):
        """fix 2 (Codex trace3 P2): the count is read before the CPU counters and again after the wchan. A recorded
        wait begun and ended after this thread's CPU counters were read: this sample a transition and the next one too
        (its CPU delta, from those counters, spans the wait); a wait the thread was in when read, ended after its
        counters were read: the next sample a transition."""
        me, my_ntid = threading.get_ident(), threading.get_native_id()
        tok = jobtrace.plan_begin((14, 1, 8))
        real = jobtrace._sched
        try:
            s = jobtrace._Sampler()
            steady = lambda: s.sample()["plans"][0]
            steady()
            self.assertEqual(steady()[9], 1)

            def hooked(action):
                fired = []

                def sched(ntid):
                    st = real(ntid)
                    if ntid == my_ntid and not fired:
                        fired.append(1)
                        action()
                    return st
                return mock.patch.object(jobtrace, "_sched", sched)
            # (a) begun and ended after the CPU read, before the wchan's
            with hooked(lambda: (jobtrace._wset(me, "f_x"), jobtrace._wset(me, None))):
                e = steady()
            self.assertEqual((e[4], e[6:]), (None, [None, None, None, 0]), "read across it: transition")
            self.assertEqual(steady()[9], 0, "the next interval's CPU delta spans that wait: transition too")
            self.assertEqual(steady()[9], 1)
            # (b) in a recorded wait when read, the wait ended after the CPU read
            jobtrace._wset(me, "f_y")
            self.assertEqual(len(steady()), 6, "in a recorded wait")
            with hooked(lambda: jobtrace._wset(me, None)):
                self.assertEqual(len(steady()), 6, "read as in that wait")
            self.assertEqual(steady()[9], 0, "the wait ended inside its interval: transition")
            self.assertEqual(steady()[9], 1)
        finally:
            jobtrace.plan_end(tok, (14, 1, 8), True, mock.Mock(n=0, lidar=0), [])

    def test_wait_counts_of_ended_threads_not_kept(self):
        """fix 2 (Codex trace3 P2): many short-lived threads' recorded waits (outside a plan window, inside one, a
        window inside a wait) leave no _wseq, _waiting or _windows entry once they end."""
        def lock_wait(lock, *a):
            return None, True

        def window_in_wait(lock, *a):
            t = jobtrace.plan_begin((14, 2, 2))
            jobtrace.plan_end(t, (14, 2, 2), True, mock.Mock(n=0, lidar=0), [])
            return None, True

        def work(i):
            if i % 3 == 0:
                jobtrace.once_wait(lock_wait, f"/x/cache/a{i}.lock")
            elif i % 3 == 1:
                t = jobtrace.plan_begin((14, 2, i))
                me = threading.get_ident()
                jobtrace._wset(me, "f_x")
                jobtrace._wset(me, None)
                jobtrace.plan_end(t, (14, 2, i), True, mock.Mock(n=0, lidar=0), [])
            else:
                jobtrace.once_wait(window_in_wait, f"/x/cache/b{i}.lock")
        for i in range(0, 300, 30):
            ts = [threading.Thread(target=work, args=(j,)) for j in range(i, i + 30)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(5)
        self.assertEqual((len(jobtrace._wseq), len(jobtrace._waiting), len(jobtrace._windows)), (0, 0, 0))


class HelperKeysTest(unittest.TestCase):
    @unittest.skipUnless(LINUX, "pool threads' CPU: /proc")
    def test_pool_prefixes_survive_the_native_writer(self):
        """fix 1: pool name prefixes such as "gradesep-cells" and the "other_" bucket as keys the native writer keeps
        (earthfast jobtrace.rs plain_name): through the real writer, the written "helpers" map holds every key the
        sample made."""
        import json
        import tempfile
        with tempfile.TemporaryDirectory(prefix="bnge-jt-") as tmp:
            d = os.path.join(tmp, "trace")
            code = (
                "import json, threading, time, jobtrace\n"
                "assert jobtrace.ON\n"
                "jobtrace.HELPER_PREFIXES = 1\n"
                "stop = threading.Event()\n"
                "def spin():\n"
                "    while not stop.is_set():\n"
                "        sum(range(2000))\n"
                "ts = [threading.Thread(target=spin, name=n) for n in ('gradesep-cells_0', 'Mapdata-Layer_1')]\n"
                "[t.start() for t in ts]\n"
                "s = jobtrace._Sampler()\n"
                "s.sample()\n"
                "time.sleep(0.3)\n"
                "f = s.sample()\n"
                "stop.set()\n"
                "[t.join() for t in ts]\n"
                "jobtrace.flush(3000)\n"
                "print(json.dumps(sorted(f['helpers'])))\n")
            env = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_JOBTRACE")}
            env.update(BNGE_JOBTRACE=d, PYTHONPATH=str(HERE) + os.pathsep + env.get("PYTHONPATH", ""))
            r = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(HERE), capture_output=True, text=True,
                               timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            made = json.loads(r.stdout.strip().splitlines()[-1])
            self.assertEqual(set(made) - {"gradesep_cells", "mapdata_layer"}, {"other_"}, made)
            recs = [json.loads(ln) for f in sorted(Path(d).glob("jt-*.jsonl"))
                    for ln in f.read_text(encoding="utf-8").splitlines()]
            got = [x["helpers"] for x in recs if x.get("ev") == "cpu" and x.get("helpers")]
            self.assertEqual(len(got), 1, recs)
            self.assertEqual(sorted(got[0]), made, "every key written: none dropped by the writer")
        self.assertEqual(jobtrace._plain_key("gradesep-cells"), "gradesep_cells")
        self.assertEqual(jobtrace._plain_key("~other"), "_other")
        self.assertEqual(len(jobtrace._plain_key("x" * 40)), 24)


NEW_HOOKS = {"plan_begin", "fut_result", "ev_wait", "locked"}


def _guarded(node, parents):
    """Whether a call sits in an `if jobtrace.ON` branch or the true arm of `... if jobtrace.ON else ...`."""
    def flag(n):
        return (isinstance(n, ast.Attribute) and n.attr == "ON" and isinstance(n.value, ast.Name)
                and n.value.id == "jobtrace")

    def is_on(t):       # (the test is jobtrace.ON, or an `and` with it an operand: never `not jobtrace.ON`)
        return flag(t) or (isinstance(t, ast.BoolOp) and isinstance(t.op, ast.And) and any(flag(v) for v in t.values))
    child = node
    for p in reversed(parents):
        if isinstance(p, ast.If) and is_on(p.test) and child in p.body:
            return True
        if isinstance(p, ast.IfExp) and is_on(p.test) and child is p.body:
            return True
        child = p
    return False


class OffPathTest(unittest.TestCase):
    def test_every_new_hook_is_behind_the_flag(self):
        """Off: the new hooks are never called. Each call of them in the server's modules is in an `if jobtrace.ON`
        branch or a conditional expression's traced arm (the off arm the call as it was)."""
        found = []
        for f in sorted(HERE.glob("*.py")):
            if f.name == "jobtrace.py":
                continue
            src = f.read_text(encoding="utf-8")
            if "jobtrace." not in src:
                continue
            tree = ast.parse(src)
            stack = []

            def visit(n):
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in NEW_HOOKS
                        and isinstance(n.func.value, ast.Name) and n.func.value.id == "jobtrace"):
                    found.append(f"{f.name}:{n.lineno}")
                    self.assertTrue(_guarded(n, stack), f"{f.name}:{n.lineno}: jobtrace.{n.func.attr} not behind "
                                                        "jobtrace.ON")
                stack.append(n)
                for c in ast.iter_child_nodes(n):
                    visit(c)
                stack.pop()
            visit(tree)
        self.assertGreaterEqual(len(found), 9, found)
        self.assertTrue(any(x.startswith("grading.py") for x in found))

    def test_guard_check_rejects_an_inverted_flag(self):
        """(Codex P3) `if not jobtrace.ON` / `x if not jobtrace.ON else y` is no guard; `if jobtrace.ON and x` is."""
        def calls(src):
            tree, out = ast.parse(src), []

            def visit(n, stack):
                if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "plan_begin":
                    out.append(_guarded(n, stack))
                for c in ast.iter_child_nodes(n):
                    visit(c, stack + [n])
            visit(tree, [])
            return out
        self.assertEqual(calls("if not jobtrace.ON:\n    jobtrace.plan_begin(k)\n"), [False])
        self.assertEqual(calls("x = jobtrace.plan_begin(k) if not jobtrace.ON else None\n"), [False])
        self.assertEqual(calls("if jobtrace.ON and k:\n    jobtrace.plan_begin(k)\n"), [True])
        self.assertEqual(calls("x = jobtrace.plan_begin(k) if jobtrace.ON else None\n"), [True])

    def test_off_starts_no_sampler_and_calls_nothing(self):
        """Off (the flag unset): importing the modules with hooks starts no thread; the hooks and the readers patched
        to raise, the dem and overture future waits run as before."""
        code = r'''
import threading, sys
n0 = {t.name for t in threading.enumerate()}
import jobtrace
assert not jobtrace.ON
called = []
class Called(BaseException):    # (not an Exception: the dem / overture waits' `except Exception` cannot swallow it)
    pass
def boom(*a, **k):
    called.append(a)
    raise Called("called with the trace off")
for name in ("plan_begin", "fut_result", "ev_wait", "locked", "_tick_ensure", "_sched", "_blocked"):
    setattr(jobtrace, name, boom)
jobtrace._Sampler._pools = boom   # (tq469: no pool-thread frames read with the trace off)
_pool = threading.Event()
threading.Thread(target=_pool.wait, args=(30,), name="gradesep-cells_0", daemon=True).start()
import dem, overture, rangeread, pmtiles, mapdata, decisions, grading, roadz
from concurrent.futures import Future, ThreadPoolExecutor
f = Future(); f.set_result(3)
dem.Dem._wait([f])
class O: pass
o = O(); o.pool = ThreadPoolExecutor(1)
overture.Reader._parallel(o, [lambda: 1, lambda: 2])
o.pool.shutdown()
# a plan window (the key lock, plan_begin's place, plan_end's) with the trace off: as before, nothing new called
g = grading._Planner.__new__(grading._Planner)
g.lock = threading.Lock()
g.cells, g.stages, g.keeps, g.covers, g.opens, g.dgcells = {}, {}, {}, {}, {}, {}
g.failed, g.short, g.stage_short, g._road_stages = {}, set(), set(), {}
g.key_locks, g.store, g.shared = {}, None, None
g._dg_local = threading.local()
g._cell_deck_patches = lambda k: []
g._stack_entry = lambda k, dg: None
made = []
g._make_cell = lambda k: made.append(k) or ([], [], [], [], None)
assert g._cell_plans((14, 3, 4)) == [] and made == [(14, 3, 4)], made
assert jobtrace._windows == {} and jobtrace._waiting == {}
assert jobtrace.census_start(object()) is None
assert not [t for t in threading.enumerate() if t.name.startswith("jobtrace")], threading.enumerate()
assert not called, called
print("ok")
'''
        env = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_JOBTRACE")}
        env["PYTHONPATH"] = str(HERE) + os.pathsep + env.get("PYTHONPATH", "")
        r = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(HERE), capture_output=True, text=True,
                           timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        self.assertEqual(r.stdout.split()[-1], "ok")


class TickTest(Traced):
    def test_one_thread_for_samples_and_census(self):
        """One daemon thread a process ("jobtrace-tick"): started once (a pool worker's proc, a plan window, the
        census), the census riding on it."""
        saved = dict(jobtrace._tick)
        self.addCleanup(lambda: (jobtrace._tick.clear(), jobtrace._tick.update(saved)))
        jobtrace._tick.update(pid=None, thread=None, census=None)
        with mock.patch.object(jobtrace, "_tick_loop", lambda: time.sleep(0.2)):
            t = jobtrace._tick_ensure()
            self.assertTrue(t.daemon)
            self.assertEqual(t.name, "jobtrace-tick")
            self.assertIs(jobtrace._tick_ensure(), t)
            self.assertIs(jobtrace.census_start(object(), every=60), t)
            self.assertIsNotNone(jobtrace._tick["census"])
        t.join(2)


if __name__ == "__main__":
    unittest.main()
