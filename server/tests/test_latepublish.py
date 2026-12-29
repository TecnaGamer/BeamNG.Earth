"""earthd.Server.late_publish: the server's plan store exchanged whole while its threads read it."""
import concurrent.futures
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
import latework  # noqa: E402
import plancache  # noqa: E402
from test_grading import FakeMD  # noqa: E402
from test_roads import features, FRAME  # noqa: E402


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
        a = types.SimpleNamespace(id=1, lat=0.0, lon=0.0, frame=FRAME, grader=None, bridges=None, tunnels=None)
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
            ts = [threading.Thread(target=read) for _ in range(3)]
            switch = sys.getswitchinterval()
            sys.setswitchinterval(1e-5)
            try:
                for t in ts:
                    t.start()
                for i in range(40):
                    s.late_publish({(14, i, 2)})
            finally:
                stop.set()
                for t in ts:
                    t.join()
                sys.setswitchinterval(switch)
            self.assertEqual(bad[:3], [])
            self.assertGreater(len(seen), 1, "the readers saw no swap")
            self.assertIsNot(s.grader_for(a), old)
            self.assertIs(s.plan_store, s.grader_for(a).store)
            # a job still on the old grader: chains of its own, none of them left for the next
            s.__dict__.pop("chain_stores", None)
            a.bridges = None
            self.assertIsNot(s.bridges_of(a, elev, old), kept)
            self.assertIsNone(a.bridges)
            self.assertNotIn("chain_stores", s.__dict__)
            with open(blockworker.late_file(tmp)) as f:
                self.assertEqual(len(f.read().split()), 40)


class OwnProcessTest(unittest.TestCase):
    """Server.late_open / late_close: no late process kept (under 20 GB), one while there is something to build."""

    def server(self):
        s = earthd.Server.__new__(earthd.Server)
        s.late_pool = s.late_own = s.road_pool = None
        s.anchors_preparing, s.late_lock, s.late_log, s.late_on = 0, threading.Lock(), [], False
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
