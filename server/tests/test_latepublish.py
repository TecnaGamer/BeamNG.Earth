"""earthd.Server.late_publish: the server's plan store exchanged whole while its threads read it."""
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blockworker  # noqa: E402
import earthd  # noqa: E402
import grading  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
