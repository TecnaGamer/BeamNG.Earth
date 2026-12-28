"""The frontage fade read for all triangles at once gives what one triangle at a time gave."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import roadmesh  # noqa: E402


class FrontageWeights(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(7)

    def test_frontage_weights_read_at_once(self):
        for _ in range(20):
            val = (np.kron(self.rng.uniform(0, 1.6, (8, 8)), np.ones((12, 12))).clip(0, 1)).astype(np.float32)
            mask = np.array([-3.0, -3.0]), val
            tris = self.rng.uniform(-2, 18, (200, 1, 2)) + self.rng.uniform(-3, 3, (200, 3, 2))
            tris[3, 1] = tris[3, 0]
            tris[4] = tris[4, :1] + self.rng.uniform(0, 0.2, (3, 2))
            fan, kept = np.array([[0, 1, 2]]), 0
            for p, w in zip(tris, roadmesh._frontage_edges(tris, mask)):
                want = roadmesh._frontage_mesh(p, fan, mask)
                kept += w is None
                self.assertEqual(w is None, want[0] is p)
                if w is not None:
                    got = roadmesh._frontage_mesh(p, fan, mask, w)
                    np.testing.assert_array_equal(got[0], want[0])
                    np.testing.assert_array_equal(got[1], want[1])
            self.assertTrue(0 < kept < 200)


if __name__ == "__main__":
    unittest.main()
