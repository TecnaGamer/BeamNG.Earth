"""railstationmesh._on_ground (BNE_PLATFORM_ON_GROUND): a platform is drawn where it stands on the ground beside its
track, not where the track runs on a bridge high over the ground (the platform mapped at Atlanta's Peachtree Station
ran on onto the Norfolk Southern bridge over I-75 / I-85: a 13 m concrete wall across the motorway, the user's reports
2026-11-20 and 2026-12-02)."""
import importlib
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import busstationmesh as bm  # noqa: E402
import railstationmesh as rm  # noqa: E402
from test_railstationmesh import BIG, no_links  # noqa: E402
from test_railstations import stations_of  # noqa: E402


def kerb_low(m):
    """The lowest kerb-wall vertex of a mesh (rm.mesh's tuple)."""
    V, T, _UV, mats, idx = m
    k = mats.index(rm.KERB[0])
    return float(V[np.unique(T[np.asarray(idx) == k])][:, 2].min())


def tops_over(m, x0, half, mat=rm.TOP[0]):
    """How many triangles of the platforms' tops (or of mat) have their middle within half of x0 (rm.mesh's tuple)."""
    V, T, _UV, mats, idx = m
    k = mats.index(mat)
    return int((np.abs(V[T[np.asarray(idx) == k]][:, :, 0].mean(axis=1) - x0) < half).sum())


class OnGroundTest(unittest.TestCase):
    def test_on_ground(self):
        with mock.patch.object(rm, "ON_GROUND", True):
            self.assertEqual(rm._on_ground([101.0, 101.0, 110.0], [100.0, 97.0, 100.0]).tolist(), [True, True, False])
        with mock.patch.object(rm, "ON_GROUND", False):
            self.assertTrue(rm._on_ground([110.0], [100.0]).all())

    def test_ground_runs_of_a_ring(self):
        runs = rm._ground_runs(np.array([True, True, False, True, True, True, False, True]))
        self.assertEqual([r.tolist() for r in runs], [[3, 4, 5], [7, 0, 1]])

    def test_no_wall_down_into_a_drop_under_the_platform(self):
        st = no_links(stations_of("passau")[0])
        st.country = "DE"
        xy = np.concatenate([p.ring for p in st.platforms])
        x0 = float(np.median(xy[:, 0]))
        # (a 12 m wide drop under the platform's middle: a road under the track's bridge, its ground 15 m below)
        drop = bm.DrawnGround(lambda q: np.where(np.abs(np.asarray(q)[:, 0] - x0) < 6.0, 85.0, 100.0))
        flat = bm.DrawnGround(lambda q: np.full(len(q), 100.0))
        with mock.patch.object(rm, "ON_GROUND", True):
            on = rm.mesh(None, BIG, [st], drop, (0.0, 0.0, 0.0))
        self.assertIsNotNone(on)
        self.assertGreater(kerb_low(on), 95.0)          # (no kerb wall reaches down into the drop)
        with mock.patch.object(rm, "ON_GROUND", False):
            off = rm.mesh(None, BIG, [st], drop, (0.0, 0.0, 0.0))
        # off: a deck over the drop (_slab's cuts), its kerb wall not down into it either; on: no slab there
        self.assertGreater(kerb_low(off), 95.0)
        self.assertGreater(tops_over(off, x0, 5.0), 0)
        self.assertEqual(tops_over(on, x0, 5.0), 0)
        self.assertEqual(tops_over(on, x0, 5.0, rm.KERB[0]), 0)     # (nor a kerb wall across it)
        with mock.patch.object(rm, "ON_GROUND", True):
            flat_m = rm.mesh(None, BIG, [st], flat, (0.0, 0.0, 0.0))
        with mock.patch.object(rm, "ON_GROUND", False):
            self.assertAlmostEqual(kerb_low(flat_m), kerb_low(rm.mesh(None, BIG, [st], flat, (0.0, 0.0, 0.0))))

    def test_the_kerb_wall_never_closes_across_the_drop(self):
        """The walls of a run stand between its neighbouring points only: none from its last point back to its first
        across the part left out, a wall the car would hit (the review of #1556)."""
        got = []
        mesh = mock.Mock(add=lambda mat, p, uv, t: got.append(np.asarray(p)))
        run = np.array([[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]])
        bm.wall_run(mesh, "m", 1.0, run, np.zeros(4), np.array([1.0, 2.0, 3.0, 4.0]))
        self.assertEqual([(p[0, :2].tolist(), p[1, :2].tolist()) for p in got],
                         [([0.0, 0.0], [10.0, 0.0]), ([10.0, 0.0], [10.0, 10.0]), ([10.0, 10.0], [0.0, 10.0])])
        self.assertEqual([p[3, 2] for p in got], [1.0, 2.0, 3.0])       # (each point's own height)
        got.clear()
        bm.wall_run(mesh, "m", 1.0, run[::-1], np.zeros(4), np.array([4.0, 3.0, 2.0, 1.0]))
        self.assertEqual(got[0][0, :2].tolist(), [0.0, 10.0])           # (the order given, whichever way round it runs)

    def test_off_by_default(self):
        try:
            for v, on in ((None, False), ("off", False), ("on", True)):
                env = {k: x for k, x in os.environ.items() if k != "BNE_PLATFORM_ON_GROUND"}
                if v is not None:
                    env["BNE_PLATFORM_ON_GROUND"] = v
                with mock.patch.dict(os.environ, env, clear=True):
                    self.assertEqual(importlib.reload(rm).ON_GROUND, on, v)
        finally:
            importlib.reload(rm)


if __name__ == "__main__":
    unittest.main()
