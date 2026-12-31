"""earthd.Server.late_publish: the server's plan store exchanged whole while its threads read it."""
import concurrent.futures
import logging
import multiprocessing
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blockworker  # noqa: E402
import earthd  # noqa: E402
import grading  # noqa: E402
import lateground  # noqa: E402
import latework  # noqa: E402
import mapcells  # noqa: E402
import plancache  # noqa: E402
import revisit  # noqa: E402
import xproc  # noqa: E402
from test_grading import FakeMD  # noqa: E402
from test_roads import features, FRAME  # noqa: E402


_DEFAULT, _ON = lateground.ON, mock.patch.object(lateground, "ON", True)     # (the switch is off by default)


def setUpModule():
    _ON.start()


def tearDownModule():
    _ON.stop()


LINES = ([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])


def _worker(late, cache):
    """A session's block process whose lidar is not in (ground 10 m, planned short), or a late one (12 m, complete)."""
    def elev(la, lo):
        if not late:
            revisit.fault(lidar=True)
        return (12.0 if late else 10.0) + 0.0 * np.asarray(la)
    (blockworker.init_late if late else blockworker.init)(cache, True, True, True, False, False, None, logging.WARNING)
    blockworker._s.md, blockworker.plan_elev = FakeMD(features(*LINES)), elev
    blockworker._s.dem = types.SimpleNamespace(sample=lambda la, lo, z: elev(la, lo))      # (none offline)


def _places():
    la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
    return np.asarray(la), np.asarray(lo)


def _heights():
    return blockworker._s.anchor(1, 0.0, 0.0)[0].apply(*_places(), np.zeros(50))


def _before_job():
    return repr(earthd.poolsmod.BEFORE_JOB)


def _rss():
    import budget
    return budget.resident_mb()


class TwoProcessTest(unittest.TestCase):
    def test_the_next_job_after_the_publish_reads_complete(self):
        """Real processes, started as on Windows (spawn): the run's file is all that tells the session's."""
        cache = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, cache, True)
        ctx = multiprocessing.get_context("spawn")
        with mock.patch.dict(os.environ, {plancache.RUN_ENV: "run1", xproc.RUN_ENV: "run1", "BNGE_LATE_GROUND": "on"}):
            live, late = (earthd.poolsmod.RespawningPool(name, 1, mp_context=ctx, initializer=_worker,
                                                         initargs=(name == "late", cache)) for name in ("live", "late"))
            try:
                short = live.submit(_heights).result(120)
                cells = sorted({tuple(int(v) for v in mapcells.cell_of(a, b)) for a, b in zip(*_places())})
                boxes = [late.submit(blockworker.late_plan, *c).result(120) for c in cells]
                self.assertTrue(all(isinstance(b, list) and b for b in boxes), boxes)
                if os.environ.get("BNGE_TEST_RSS"):
                    print("late process: %.0f MB" % late.submit(_rss).result(60))
                np.testing.assert_array_equal(live.submit(_heights).result(120), short, "read before the publish")
                plancache.late_append(blockworker.late_file(cache), cells)
                after = live.submit(_heights).result(120)
                self.assertFalse(np.array_equal(after, short))
                np.testing.assert_array_equal(after, late.submit(_heights).result(120), "not the complete plans")
            finally:
                live.shutdown(wait=True)
                late.shutdown(wait=True)

    def test_off_a_process_looks_for_nothing_before_a_job(self):
        cache = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, cache, True)
        env = {k: v for k, v in os.environ.items() if k != "BNGE_LATE_GROUND"}
        with mock.patch.dict(os.environ, {**env, plancache.RUN_ENV: "run1", xproc.RUN_ENV: "run1"}, clear=True):
            live = earthd.poolsmod.RespawningPool("live", 1, mp_context=multiprocessing.get_context("spawn"),
                                                  initializer=_worker, initargs=(False, cache))
            try:
                self.assertEqual(live.submit(_before_job).result(120), "None")
            finally:
                live.shutdown(wait=True)


class SwapTest(unittest.TestCase):
    def test_readers_never_find_half_a_swap(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.addCleanup(setattr, grading, "_ACTIVE_STORE", grading._ACTIVE_STORE)
        s = earthd.Server.__new__(earthd.Server)
        s.mapdata = FakeMD(features([[(-300, 20), (300, 20)]], ["residential"]))
        s.dem = types.SimpleNamespace(sample=lambda la, lo, z: 10.0 + 0.0 * np.asarray(la))
        s.cache_dir, s.grading, s.road_widths, s.sea, s.lids, s.surface = tmp, True, None, None, None, None
        s.grader_lock, s.plan_store, s.airports_db = threading.RLock(), None, None
        a = types.SimpleNamespace(id=1, lat=0.0, lon=0.0, frame=FRAME, grader=None, bridges=None, tunnels=None,
                                  chunks=earthd.heightmap.ChunkCache())
        s.anchors = {1: a}
        bad, seen, stop = [], set(), threading.Event()
        elev = lambda la, lo: 0.0 * np.asarray(la)      # noqa: E731

        def read():
            try:
                while not stop.is_set():
                    store = s.plan_store
                    g = s.grader_for(a)
                    seen.add(id(store))
                    if store is None or store.shared is None or g.store.shared is None or g.tunnel_raw is None:
                        bad.append("a store not set up")
                    if grading._ACTIVE_STORE.shared is None:
                        bad.append("the hook's store not set up")
                    if blockworker._frame_grader(FRAME) is None:
                        bad.append("no frame view")
                    for of in (s.bridges_of, s.tunnels_of):
                        if of(a, elev, g) is None:
                            bad.append("no chains")
            except Exception as e:
                bad.append(repr(e))
        with mock.patch.dict(os.environ, {plancache.RUN_ENV: "run1"}), mock.patch.object(blockworker, "_s", None), \
                mock.patch.object(blockworker, "_main", None):
            blockworker.attach_main(s)
            old = s.grader_for(a)
            kept = s.bridges_of(a, elev, old)
            chunks = s._chunks_of(a, old)
            self.assertIs(chunks, a.chunks)
            ts = [threading.Thread(target=read) for _ in range(3)]
            switch = sys.getswitchinterval()
            sys.setswitchinterval(1e-5)
            try:
                for t in ts:
                    t.start()
                for i in range(40):
                    s.late_publish({(14, i, 2)})
                end = time.monotonic() + 20.0           # (on a busy machine 40 swaps can pass before a reader's next look)
                while len(seen) < 2 and not bad and time.monotonic() < end:
                    i += 1
                    s.late_publish({(14, i, 2)})
                    time.sleep(0.001)
            finally:
                stop.set()
                for t in ts:
                    t.join()
                sys.setswitchinterval(switch)
            self.assertEqual(bad[:3], [])
            self.assertGreater(len(seen), 1, "the readers saw no swap")
            self.assertIsNot(s.grader_for(a), old)
            self.assertIs(s.plan_store, s.grader_for(a).store)
            self.assertIsNot(a.chunks, chunks, "heights on the short plans stay for a later block")
            self.assertIs(s._chunks_of(a, s.grader_for(a)), a.chunks)
            self.assertIsNone(s._chunks_of(a, old), "a build on the old grader leaves its heights to nobody")
            # a job still on the old grader: chains of its own, none of them left for the next
            s.__dict__.pop("chain_stores", None)
            a.bridges = None
            self.assertIsNot(s.bridges_of(a, elev, old), kept)
            self.assertIsNone(a.bridges)
            self.assertNotIn("chain_stores", s.__dict__)
            with open(blockworker.late_file(tmp)) as f:
                self.assertEqual(len(f.read().split()), i + 1)       # (40, and the swaps after them)


class OwnProcessTest(unittest.TestCase):
    """Server.late_open / late_close: no late process kept (under 20 GB), one while there is something to build."""

    def server(self):
        s = earthd.Server.__new__(earthd.Server)
        s.late_pool = s.late_own = s.road_pool = None
        s.anchors_preparing, s.late_lock, s.late_log = 0, threading.Lock(), []
        s.mapdata, self.made, self.shut, self.jobs = object(), [], [], []

        def submit(fn, *a):
            self.jobs.append(a)
            f = concurrent.futures.Future()
            f.set_running_or_notify_cancel()
            f.set_result([])
            return f

        def make():
            self.made.append(1)
            return types.SimpleNamespace(submit=submit, shutdown=lambda **k: self.shut.append(k))
        s.make_late_pool = make
        return s

    def wait(self, cond):
        for _ in range(500):
            if cond():
                return True
            time.sleep(0.01)
        return False

    def test_started_once_for_the_ready_and_let_go(self):
        s, state = self.server(), {}
        lidar = types.SimpleNamespace(lidar_wanted=lambda c: True, lidar_on_disk=lambda c: state.get(c) == "done",
                                      prefetch_state=state.get, prefetch=lambda cs: None)
        a, b, down = ("c", 14, 1, 1), ("c", 14, 2, 2), ("c", 14, 3, 3)
        state.update({a[1:]: "done", b[1:]: "done", down[1:]: "failed"})
        with mock.patch.object(latework, "LATE_CLOSE_S", 0.2), mock.patch.object(latework, "LATE_POLL_S", 0.01), \
                mock.patch.object(earthd.poolsmod, "burst_fits", lambda n, k: self.room), \
                mock.patch("budget.free_gb", lambda: 8.0), mock.patch.object(latework, "LATE_RETRY_S", 0.05):
            self.room = False
            w = latework.LateWork(s.late_build, s.late_kept, lambda i: [i[1:]], lidar, 1, None, s.late_idle,
                                  rest=s.late_close, blind_ok=False)
            try:
                w.note_item(down)
                w.note_item(a)
                time.sleep(0.2)
                self.assertEqual((self.made, self.jobs), ([], []), "no room")
                self.room = True
                w.note_item(b)
                self.assertTrue(self.wait(lambda: self.shut))
                self.assertEqual((len(self.made), sorted(self.jobs)), (1, [a[1:], b[1:]]))
                self.assertEqual(list(w.q), [down], "waits for its lidar, no build without it")
                self.assertIsNone(s.late_own)
                self.assertEqual(len(s.late_log), 2)
                state[down[1:]] = "done"
                w.lidar_in(down[1:])
                w.q[down][1] = 0.0
                self.assertTrue(self.wait(lambda: len(self.shut) == 2))
                self.assertEqual((len(self.made), len(self.jobs)), (2, 3))
            finally:
                w.stop = True

    def test_waiting_geotiles_do_not_keep_it_open(self):
        for answer, closed in ((latework.WAITS, 1), (True, 0)):     # (a built geotile does put it off)
            rests = []
            with mock.patch.object(latework, "LATE_CLOSE_S", 100.0):
                w = latework.LateWork(lambda k: answer, lambda k: False, lambda k: [], rest=lambda: rests.append(1))
                w.q[("g", 1, 1)] = [0, 0.0]
                w.built = was = time.monotonic() - 99.0
                w._one(("g", 1, 1), 0)
                self.assertEqual((w.built == was, w.tried), (answer is latework.WAITS, {}))
                w.built -= 2.0
                w._maybe_rest()
                self.assertEqual(len(rests), closed)

    def test_a_kept_pool_is_used_and_little_free_memory_starts_none(self):
        s = self.server()
        with mock.patch.object(earthd.poolsmod, "burst_fits", lambda n, k: True):
            with mock.patch("budget.free_gb", lambda: 1.0):
                self.assertIsNone(s.late_open())
            s.late_pool = pool = object()
            self.assertIs(s.late_open(), pool)
        self.assertEqual(self.made, [])


if __name__ == "__main__":
    unittest.main()
