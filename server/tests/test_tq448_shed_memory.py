"""tq448 (tq444 RAM analysis, items 1 and 2): roadcorners' kept entries are dropped by a memory shed (the workers' and
the server's own, on its mem-table thread), the next ask builds the same bytes; a replaced (retired) pool worker drops
its caches once, between jobs."""
import ast
import asyncio
import os
import sys
import threading
import time
import unittest
from collections import OrderedDict
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import budget  # noqa: E402
import memwatch  # noqa: E402
import pools  # noqa: E402
import roadcorners  # noqa: E402
from test_roadcorners import crossing, tee  # noqa: E402
from test_roads import FRAME  # noqa: E402

BOUNDS = (-64.0, -64.0, 64.0, 64.0)


def canon(o):
    """A comparable form of an entry / pads / tile output: arrays by dtype, shape and bytes, floats by repr."""
    if isinstance(o, np.ndarray):
        return ("nd", o.dtype.str, o.shape, o.tobytes())
    if isinstance(o, dict):
        return ("d", tuple(sorted((repr(k), canon(v)) for k, v in o.items())))
    if isinstance(o, (list, tuple)):
        return (type(o).__name__, tuple(canon(v) for v in o))
    if isinstance(o, (float, np.floating)):
        return ("f", repr(float(o)))
    if hasattr(o, "lat0") and hasattr(o, "geodetic_to_enu"):        # (the entry's frame)
        return ("frame", repr((o.lat0, o.lon0, o.h0)))
    return ("v", repr(o))


class _Shedding(unittest.TestCase):
    def setUp(self):
        self._saved = (list(budget._shedders), budget._last_shed, budget.shed_count, budget.SHED_MB,
                       budget.LOW_FREE_GB, budget.TREE_MB)
        budget._last_shed = None
        p = mock.patch.object(roadcorners, "_CACHE", OrderedDict())
        p.start()
        self.addCleanup(p.stop)
        t = mock.patch.object(budget, "trim")
        t.start()
        self.addCleanup(t.stop)

    def tearDown(self):
        (budget._shedders[:], budget._last_shed, budget.shed_count, budget.SHED_MB, budget.LOW_FREE_GB,
         budget.TREE_MB) = self._saved


class CornerShedTest(_Shedding):
    def test_registered_shed_empties_the_cache_and_the_next_entry_is_the_same(self):
        """(1) a shed with roadcorners.clear_memory registered empties _CACHE; the next ask builds an equal entry."""
        f = crossing()
        e1 = roadcorners._entry([f], frame=FRAME, bounds=BOUNDS)
        self.assertEqual(len(roadcorners._CACHE), 1)
        self.assertIs(roadcorners._entry([f], frame=FRAME, bounds=BOUNDS), e1, "kept before the shed")
        before = canon(e1)
        budget._shedders[:] = [roadcorners.clear_memory]
        budget._shed(1000.0, "test", collect=False)
        self.assertEqual(len(roadcorners._CACHE), 0, "the shed let go of the kept entries")
        e2 = roadcorners._entry([f], frame=FRAME, bounds=BOUNDS)
        self.assertIsNot(e2, e1, "built again")
        self.assertEqual(canon(e2), before, "byte-identical arrays and the same corners")

    def test_main_shed_runs_on_the_mem_table_thread_and_leaves_pending_alone(self):
        """(2) the server's own shed (budget.tree_publisher's thread): never the event loop's thread, no full garbage
        collection, the builds in flight (_PENDING) untouched: a real build waiting in its _rows is kept after it."""
        roadcorners._entry([crossing()], frame=FRAME, bounds=BOUNDS)
        seen, done, started, release = {}, threading.Event(), threading.Event(), threading.Event()
        rows0 = roadcorners._rows

        def slow_rows(*a, **kw):
            started.set()
            self.assertTrue(release.wait(10))
            return rows0(*a, **kw)
        tee_f, built = tee(), []
        with mock.patch.object(roadcorners, "_rows", slow_rows):
            builder = threading.Thread(target=lambda: built.append(roadcorners._entry([tee_f], frame=FRAME,
                                                                                      bounds=BOUNDS)))
            builder.start()
            self.assertTrue(started.wait(10), "a build in flight")
        self.assertEqual(len(roadcorners._PENDING), 1)
        fut = next(iter(roadcorners._PENDING.values()))
        pkey = next(iter(roadcorners._PENDING))

        def corners():
            seen["thread"] = threading.current_thread().name
            try:
                asyncio.get_running_loop()
                seen["loop"] = True
            except RuntimeError:
                seen["loop"] = False
            roadcorners.clear_memory()
            seen["pending"] = roadcorners._PENDING.get(pkey)
            seen["cache"] = len(roadcorners._CACHE)

        def trimmed():
            done.set()
            raise SystemExit        # (ends the publisher's thread after the whole shed: _shed trims after gc.collect)
        budget._shedders[:] = [corners, lambda: None]       # (the callbacks return normally)
        budget.SHED_MB, budget.TREE_MB, budget.LOW_FREE_GB = 0, 0, 1.0
        try:
            with mock.patch.object(budget, "free_gb", return_value=0.1), \
                    mock.patch.object(budget, "memory_mb", return_value=2000.0), \
                    mock.patch.object(budget, "trim", side_effect=trimmed), \
                    mock.patch("gc.collect") as collect:
                budget.tree_publisher()
                self.assertTrue(done.wait(10), "the publisher's thread shed and trimmed")
                collect.assert_not_called()
        finally:
            release.set()
            builder.join(10)
        self.assertEqual(seen["thread"], "mem-table")
        self.assertFalse(seen["loop"], "no event loop runs in that thread")
        self.assertIs(seen["pending"], fut, "a build in flight is left to its askers")
        self.assertEqual(seen["cache"], 0)
        self.assertEqual(list(roadcorners._CACHE), [pkey], "the build in flight kept after the clear (whole)")
        self.assertIs(built[0], roadcorners._CACHE[pkey][1])
        self.assertNotIn(pkey, roadcorners._PENDING)

    def test_registered_in_the_main_and_the_workers_lists(self):
        """(3) budget.register_shed(roadcorners.clear_memory) in earthd's own shed block (the TREE_MB / LOW_FREE_GB
        one, with the map data's) and in the workers' list (blockworker, with railprofile's)."""
        def calls(path):
            with open(os.path.join(HERE, path), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            out = []
            for node in ast.walk(tree):
                if isinstance(node, ast.If):
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Call) and ast.unparse(sub.func) == "budget.register_shed":
                            out.append((ast.unparse(node.test), ast.unparse(sub.args[0])))
            return out, [ast.unparse(n.args[0]) for n in ast.walk(tree) if isinstance(n, ast.Call)
                         and ast.unparse(n.func) == "budget.register_shed"]
        in_ifs, _all = calls("earthd.py")
        main = {arg for test, arg in in_ifs if "LOW_FREE_GB" in test}
        self.assertIn("mapdata.clear_memory", main, "(the block found)")
        self.assertIn("roadcorners.clear_memory", main, "the server's own shed list")
        _, workers = calls("blockworker.py")
        self.assertIn("md.clear_memory", workers, "(the list found)")      # (railprofile is deleted in the fork, #118)
        self.assertIn("roadcorners.clear_memory", workers, "the workers' shed list")

    def test_no_clear_without_a_shed(self):
        """(4) memory fine: no shed, no clear; the corner calls themselves never clear."""
        f = tee()
        with mock.patch.object(roadcorners, "clear_memory") as clear:
            budget._shedders[:] = [clear]
            budget.SHED_MB, budget.LOW_FREE_GB, budget.TREE_MB = 10 ** 9, 0, 0
            with mock.patch.object(budget, "memory_mb", return_value=500.0):
                for _ in range(3):
                    roadcorners.pads([f], frame=FRAME, bounds=BOUNDS)
                    roadcorners.curb_pads([f], frame=FRAME, bounds=BOUNDS)
                    self.assertFalse(budget.maybe_shed())
            clear.assert_not_called()
        self.assertEqual(len(roadcorners._CACHE), 1, "kept: one entry served every ask")

    def test_corners_output_byte_identical_across_a_shed(self):
        """(6) byte-identity sample: test_roadcorners' crossing() (secondaries) and tee() (tertiaries) fixtures; the
        corner pads, curb pads and road-tile chunks and cuts the same before and after a shed."""
        box = (-40.0, -40.0, 40.0, 40.0)

        def outputs(f):
            src = roadcorners.source([f], frame=FRAME, bounds=BOUNDS)
            return canon((roadcorners.pads([f], frame=FRAME, bounds=BOUNDS, grow=0.5),
                          roadcorners.curb_pads([f], frame=FRAME, bounds=BOUNDS),
                          src, roadcorners.tile(src[1], box, True)))
        for make in (crossing, tee):
            f = make()
            before = outputs(f)
            self.assertTrue(roadcorners._CACHE)
            roadcorners.clear_memory()
            self.assertFalse(roadcorners._CACHE)
            self.assertEqual(outputs(f), before, make.__name__)


_FDS = []           # what to close at the end of a test: a pipe's fds (POSIX) or an event's handle (Windows)


def _close_fds():
    while _FDS:
        try:
            _FDS.pop()()
        except OSError:
            pass


def _kernel32():
    """Windows' kernel32 with the event calls typed (64-bit handles)."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateEventW.restype = wintypes.HANDLE
    k32.CreateEventW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    k32.SetEvent.argtypes = (wintypes.HANDLE,)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    return k32


class _Proc:
    """A pool process: its pid and its sentinel, ready once the process has ended: end(). The sentinel is what
    multiprocessing.connection.wait takes on the platform: a pipe's read end (POSIX), a signalled event (Windows,
    where an os.pipe fd is no waitable handle)."""

    def __init__(self, pid):
        self.pid = pid
        if sys.platform == "win32":
            k32 = _kernel32()
            self.sentinel = k32.CreateEventW(None, True, False, None)       # (manual reset, not signalled)
            self._end = lambda: k32.SetEvent(self.sentinel)
            _FDS.append(lambda: k32.CloseHandle(self.sentinel))
        else:
            self.sentinel, w = os.pipe()
            self._end = lambda: os.close(w)
            _FDS.extend((lambda: os.close(self.sentinel), lambda: os.close(w)))

    def end(self):
        self._end()


class _Cell:
    """A pools._Cell's running() (under pools._L)."""

    def __init__(self, pids):
        self.procs = [_Proc(pid) for pid in pids]

    def running(self):
        assert pools._L.held(), "looked up under pools._L, like sample()"
        return list(self.procs)


class _Pool:
    """A RespawningPool's sample / rotate (memwatch)."""

    def __init__(self, pids, name="road tile"):
        self.cell, self.pids, self.rotated = _Cell(pids), list(pids), []
        self.inflight, self.workers, self.name = 0, len(pids), name

    def sample(self):
        return self.cell, list(self.pids)

    def rotate(self, why, now=None, cell=None, no_backlog=False):
        self.rotated.append(why)
        self.pids = [p + 100 for p in self.pids]
        self.cell = _Cell(self.pids)
        return True


class RetiredShedTest(unittest.TestCase):
    """(5) a worker whose executor was replaced (memwatch: rotate) drops its caches once, after its running job and
    before its next one; never while a job holds budget.JOB_LOCK. The request names the process by its pid AND its
    birth (budget.proc_birth, read with memwatch's sample), and stays pending until a shed has run."""

    def setUp(self):
        self.saved = (budget._tree_shm, budget._tree_owner, budget._asked_seen, os.environ.get(budget.TREE_ENV),
                      list(budget._shedders), budget._last_shed, budget.SHED_MB, budget.LOW_FREE_GB, budget.TREE_MB,
                      budget._retire, budget._retire_next)
        budget._tree_shm = None
        budget._asked_seen = 0
        budget._last_shed = None
        budget._retire = None
        self.assertTrue(budget.tree_init())
        self.log = []
        budget._shedders[:] = [lambda: self.log.append("shed")]
        budget.SHED_MB, budget.LOW_FREE_GB, budget.TREE_MB = 10 ** 9, 0, 0     # (only the request sheds)
        self.me = os.getpid()
        self.births = {self.me: 5000}
        for name, kw in (("memory_mb", {"return_value": 1000.0}), ("trim", {}), ("tree_publish", {}),
                         ("IDLE_SHED_S", {"new": 0}),       # (no idle watcher thread started by job_ended)
                         ("proc_birth", {"side_effect": lambda pid, handle=None: self.births.get(pid)})):
            p = mock.patch.object(budget, name, **kw)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        _close_fds()
        budget.tree_close()
        (budget._tree_shm, budget._tree_owner, budget._asked_seen, env, budget._shedders[:], budget._last_shed,
         budget.SHED_MB, budget.LOW_FREE_GB, budget.TREE_MB, budget._retire, budget._retire_next) = self.saved
        if env is None:
            os.environ.pop(budget.TREE_ENV, None)
        else:
            os.environ[budget.TREE_ENV] = env

    def watch(self):
        return memwatch._Watch(clock=lambda: 1000.0), mock.patch.object(
            memwatch, "_state", dict(memwatch._state, limit=0.0, setting=0.0, peak=0.0, sheds=0, rotations=0))

    def test_sheds_between_jobs_not_mid_job(self):
        def job():
            self.log.append("job")
            if len([x for x in self.log if x == "job"]) == 1:
                self.assertTrue(budget.shed_retired([(self.me, 5000), (999999, 1)]))    # (replaced mid-job)
                got = []
                t = threading.Thread(target=lambda: got.append(budget.asked_idle_shed()))
                t.start()
                t.join()
                self.assertEqual(got, [False], "the idle check never sheds under a running job")
                self.assertNotIn("shed", self.log, "not mid-job")
        for _ in range(3):
            pools._call(job, (), {})
        self.assertEqual(self.log, ["job", "shed", "job", "job"], "once, right after the running job")

    def test_another_birth_with_the_pid_is_not_asked(self):
        """The record's birth is another process's (the pid's earlier owner; or this process's own unreadable)."""
        self.assertTrue(budget.shed_retired([(self.me, 4999)]))
        self.assertIsNone(budget.shed_asked(5000.0))
        self.assertFalse(budget.maybe_shed())
        self.births.pop(self.me)
        budget._retire = None
        self.assertTrue(budget.shed_retired([(self.me, 5000)]))
        self.assertIsNone(budget.shed_asked(5000.0), "no birth of its own: never matched")
        self.assertEqual(self.log, [])

    def test_a_pid_reused_before_the_request_is_published_is_not_asked(self):
        """Memwatch sampled the old executor (this pid, born 4000); that process exited and a replacement took its
        pid (born 5000: this process) before the next sample published the request: the replacement never sheds."""
        w, state = self.watch()
        pool = _Pool([self.me])
        self.births[self.me] = 4000
        with state:
            w.step({self.me: 100}, 100, 8000, [pool])
            self.births[self.me] = 5000                 # (the pid reused by a new process)
            pool.rotate("the pool's own memory watch")
            w.step({self.me + 100: 100}, 100, 8000, [pool])
        rec = [budget._retire_struct().unpack_from(budget._tree_shm.buf, budget._retire_at(k))
               for k in range(budget.RETIRE_SLOTS)]
        self.assertIn(self.me, [r[0] for r in rec], "(the request published)")
        self.assertEqual([r[1] for r in rec if r[0] == self.me], [4000], "with the birth sampled, not read later")
        self.assertIsNone(budget.shed_asked(5000.0))
        self.assertFalse(budget.maybe_shed())
        self.assertEqual(self.log, [])

    def records(self):
        return [budget._retire_struct().unpack_from(budget._tree_shm.buf, budget._retire_at(k))
                for k in range(budget.RETIRE_SLOTS)]

    def test_a_pid_reused_between_the_sample_and_the_birth_read_is_not_asked(self):
        """(Codex rv2 P2) sample() returned pid P of worker W1; before memwatch read its birth W1 exited, was reaped,
        and W2 (this process, born 5000) took P: the birth read is W2's. It is rejected (W1 seen ended after the
        read), and the executor's replacement later publishes no request W2 answers."""
        w, state = self.watch()
        pool = _Pool([self.me])
        w1 = pool.cell.procs[0]

        def reused(pid, handle=None):
            w1.end()                                    # (W1 ended and reaped, W2 given its pid)
            return 5000
        with state:
            budget.proc_birth.side_effect = reused
            w.step({self.me: 100}, 100, 8000, [pool])
            self.assertEqual(w.execs[id(pool)][2], [], "the birth read after the sampled process ended: rejected")
            budget.proc_birth.side_effect = lambda pid, handle=None: self.births.get(pid)
            pool.rotate("the pool's own memory watch")
            w.step({self.me + 100: 100}, 100, 8000, [pool])
        self.assertNotIn((self.me, 5000), [r[:2] for r in self.records()])
        self.assertIsNone(budget.shed_asked(5000.0))
        self.assertFalse(budget.maybe_shed())
        self.assertEqual(self.log, [])

    def test_a_met_request_is_not_scanned_again(self):
        """Met once (under the floor, then in the cooldown), the request is kept by the worker itself: the records
        overwritten after (16 newer requests) it still sheds once, and never meets it again after."""
        import time as _t
        self.assertTrue(budget.shed_retired([(self.me, 5000)]))
        self.assertIsNone(budget.shed_asked(budget.SHED_FLOOR_MB - 1), "met, under the floor")
        self.assertTrue(budget.shed_retired([(1, 1)] * budget.RETIRE_SLOTS))
        self.assertNotIn(self.me, [r[0] for r in self.records()], "(the record overwritten)")
        budget._last_shed = _t.monotonic()
        self.assertFalse(budget.maybe_shed(), "cooling down")
        with mock.patch.object(budget, "_retire_struct", side_effect=AssertionError("records scanned again")):
            budget._last_shed = _t.monotonic() - budget.ASKED_MIN_S - 1
            self.assertTrue(budget.maybe_shed(), "still pending, from its own state")
            self.assertEqual(self.log, ["shed"])
            budget._last_shed = _t.monotonic() - 10 * budget.ASKED_MIN_S
            self.assertFalse(budget.maybe_shed(), "answered: not met again")
        self.assertEqual(self.log, ["shed"])

    def test_memwatch_asks_right_after_its_own_rotation(self):
        """Memwatch's own rotation: the replaced executor's processes asked in the same step, once (not again at the
        next sample, which sees the new executor)."""
        asked = []
        w, state = self.watch()
        pool = _Pool([12, 13])
        self.births.update({12: 1, 13: 2})
        with mock.patch.object(budget, "shed_retired", side_effect=lambda procs: asked.append(list(procs))), \
                mock.patch.object(memwatch.fast, "ram_watch", return_value=("rotate", 0, 0.0)), state:
            self.assertEqual(w.step({12: 100, 13: 100}, 200, 8000, [pool]), "rotate")
            self.assertEqual(pool.rotated and asked, [[(12, 1), (13, 2)]], "asked in the rotating step")
        with mock.patch.object(budget, "shed_retired", side_effect=lambda procs: asked.append(list(procs))), state:
            w.step({112: 100, 113: 100}, 200, 8000, [pool])
        self.assertEqual(asked, [[(12, 1), (13, 2)]], "once")

    def test_pending_through_the_cooldown(self):
        """A request met within ASKED_MIN_S of the last shed is kept, answered by the first shed after it, once."""
        import time as _t
        self.assertTrue(budget.shed_retired([(self.me, 5000)]))
        budget._last_shed = _t.monotonic()
        self.assertFalse(budget.maybe_shed())
        self.assertFalse(budget.asked_idle_shed())
        self.assertEqual(self.log, [], "cooling down")
        budget._last_shed = _t.monotonic() - budget.ASKED_MIN_S - 1
        self.assertTrue(budget.maybe_shed(), "still pending after the cooldown")
        self.assertEqual(self.log, ["shed"])
        budget._last_shed = _t.monotonic() - 10 * budget.ASKED_MIN_S
        self.assertFalse(budget.maybe_shed())
        self.assertIsNone(budget.shed_asked(5000.0), "answered once")
        self.assertEqual(self.log, ["shed"])

    def test_under_the_floor_kept_pending(self):
        self.assertTrue(budget.shed_retired([(self.me, 5000)]))
        self.assertIsNone(budget.shed_asked(budget.SHED_FLOOR_MB - 1))
        self.assertIsNotNone(budget.shed_asked(5000.0), "kept: over the floor later")
        self.assertTrue(budget.maybe_shed())
        self.assertIsNone(budget.shed_asked(5000.0), "answered by the shed")

    def test_memwatch_asks_the_replaced_executors_processes(self):
        asked = []
        w, state = self.watch()
        own, other = _Pool([12, 13]), _Pool([21])
        self.births.update({12: 1, 13: 2, 21: 3})
        with mock.patch.object(budget, "shed_retired", side_effect=lambda procs: asked.append(list(procs))), state:
            w.step({1: 100, 12: 100, 13: 100, 21: 100}, 400, 8000, [own, other])
            self.assertEqual(asked, [], "nothing replaced: nothing asked")
            other.rotate("the pool's own memory watch")
            w.step({1: 100, 12: 100, 13: 100, 121: 100}, 400, 8000, [own, other])
            self.assertEqual(asked, [[(21, 3)]], "the replaced executor's processes with their births, once")
            w.step({1: 100, 12: 100, 13: 100, 121: 100}, 400, 8000, [own, other])
            self.assertEqual(asked, [[(21, 3)]])

    def test_memwatch_keeps_snapshots_of_the_sampled_pools_only(self):
        """A stopped burst (no longer sampled) leaves no executor snapshot behind (its cell, its processes)."""
        w, state = self.watch()
        base, burst = _Pool([12]), _Pool([31], name="far tile")
        burst_cell = burst.cell
        with state:
            w.step({12: 100, 31: 100}, 200, 8000, [base, burst])
            self.assertEqual(len(w.execs), 2)
            w.step({12: 100}, 100, 8000, [base])
        self.assertEqual(len(w.execs), 1)
        self.assertFalse(any(v is burst or burst_cell in (v if isinstance(v, tuple) else ())
                             for v in [x for e in w.execs.values() for x in e]), "the burst's snapshot let go")

    def test_zero_cost_with_the_controls_off(self):
        """SHED_MB, LOW_FREE_GB and TREE_MB all 0: memwatch neither snapshots executors nor reads births nor asks;
        a worker never scans the retire records (after a job or idle)."""
        budget.SHED_MB = budget.LOW_FREE_GB = budget.TREE_MB = 0
        w, state = self.watch()
        pool = _Pool([12])
        with mock.patch.object(budget, "shed_retired") as ask, state:
            w.step({12: 100}, 100, 8000, [pool])
            pool.rotate("the pool's own memory watch")
            w.step({112: 100}, 100, 8000, [pool])
            ask.assert_not_called()
        budget.proc_birth.assert_not_called()
        self.assertEqual(w.execs, {})
        budget.shed_retired([(self.me, 5000)])
        with mock.patch.object(budget, "_retired_ask") as scan:
            self.assertIsNone(budget.shed_asked(5000.0))
            self.assertFalse(budget.maybe_shed())
            self.assertFalse(budget.asked_idle_shed())
            pools._call(lambda: None, (), {})
            scan.assert_not_called()
        self.assertEqual(self.log, [])


if __name__ == "__main__":
    unittest.main()
