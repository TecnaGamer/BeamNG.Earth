"""The native loops for frontage paving, line thinning, segment distances and ring areas against the Python they replaced
(kept here as the reference), bit for bit."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fast
import roadmesh


def without(name):
    """fast._ef without one kernel."""
    real = fast._ef

    class Less:
        def __getattr__(self, key):
            if key == name:
                raise AttributeError(key)
            return getattr(real, key)
    return mock.patch.object(fast, "_ef", Less())


class FrontageTest(unittest.TestCase):
    def test_the_same_refined_pavement(self):
        rng, grown = np.random.default_rng(4), 0
        for _ in range(40):
            val = np.kron(rng.uniform(0, 1.6, (8, 8)), np.ones((12, 12))).clip(0, 1).astype(np.float32)
            mask = np.array([-3.0, -3.0]), val
            n = 200
            P = np.c_[(rng.uniform(-2, 18, (n, 1, 2)) + rng.uniform(-3, 3, (n, 3, 2))).reshape(-1, 2),
                      rng.normal(40, 1, 3 * n)]
            T = np.arange(3 * n).reshape(-1, 3)
            P[T[3, 1]] = P[T[3, 0]]
            P[T[4, 2]] = 2 * P[T[4, 1]] - P[T[4, 0]]
            args = P, T, rng.uniform(0, 9, (3 * n, 2)), rng.integers(0, 2, n), np.arange(n), 1, mask, 3.7
            got = roadmesh._refine_frontage(*args)
            with without("frontage_refine"):
                want = roadmesh._refine_frontage(*args)
            for a, b in zip(got, want):
                self.assertEqual((a.dtype, a.shape, a.tobytes()), (b.dtype, b.shape, b.tobytes()))
            grown += len(got[0]) - len(P)
        self.assertGreater(grown, 1000)


if __name__ == "__main__":
    unittest.main()
