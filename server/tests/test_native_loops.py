"""The native loops for frontage paving, line thinning, segment distances and ring areas against the Python they replaced
(kept here as the reference), bit for bit."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import buildings
import dnp
import fast
import roadmesh
import roads
import sidewalks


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


class ThinTest(unittest.TestCase):
    def test_the_same_points_stay(self):
        rng, dropped = np.random.default_rng(6), 0
        for n in range(4000):
            k, cols = int(rng.integers(2, 60)), int(rng.integers(2, 5))
            p = np.cumsum(rng.normal(0, rng.choice([.02, .3, 3.]), (k, cols)) + rng.normal(0, 1, cols), axis=0)
            if n % 5 == 0:
                p[-1] = p[0]
            if n % 7 == 0:
                p = np.round(p)
            tol, ztol = float(rng.choice([.02, .1, .5])), [None, .05, .3][n % 3]
            got = sidewalks.simplify(p, tol), roads.simplify(p, tol, ztol)
            with without("line_thin"):
                want = sidewalks.simplify(p, tol)
            np.testing.assert_array_equal(got[0], want)
            self.assertEqual(got[0].dtype, want.dtype)
            with without("line_thin_xy"):
                want = roads.simplify(p, tol, ztol)
            self.assertEqual((got[1].shape, got[1].tobytes()), (want.shape, want.tobytes()))
            dropped += k - len(want)
        self.assertGreater(dropped, 1000)


class SegDistTest(unittest.TestCase):
    def test_lines_of_five_to_nine_columns(self):
        rng = np.random.default_rng(8)
        for k in range(400):
            pts = np.cumsum(rng.normal(0, 1.0, (30, 5 + k % 5)), axis=0)
            j = 20        # (a tolerance at a distance of the line itself: the last bit decides)
            t = float(np.dot(pts[j] - pts[0], pts[-1] - pts[0]) / np.dot(pts[-1] - pts[0], pts[-1] - pts[0]))
            tol = float(np.sqrt((((pts[j] - pts[0]) - np.clip(t, 0, 1) * (pts[-1] - pts[0])) ** 2).sum()))
            got = sidewalks.simplify(pts, tol)
            with without("line_thin"):
                np.testing.assert_array_equal(got, sidewalks.simplify(pts, tol))

    def test_the_same_distances(self):
        rng = np.random.default_rng(7)
        for _ in range(2000):
            p, a, b = (rng.normal(0, 40, (int(n), 2)) for n in (rng.integers(0, 6), *[rng.integers(0, 40)] * 2))
            if len(a) > 2:
                b[1] = a[1]
            got = roads._seg_dist(p, a, b)
            with without("seg_dists"):
                want = roads._seg_dist(p, a, b)
            self.assertEqual((got.dtype, got.shape, got.tobytes()), (want.dtype, want.shape, want.tobytes()))


class AreaTest(unittest.TestCase):
    def test_the_same_area(self):
        def reference(p):
            x, y = p[:, 0], p[:, 1]
            return float(dnp.dot(x, np.concatenate((y[1:], y[:1]))) - dnp.dot(np.concatenate((x[1:], x[:1])), y))
        rng = np.random.default_rng(3)
        self.assertIsNotNone(buildings._ring_area2)
        for k in range(3000):
            p = rng.normal(0, 10.0 ** rng.integers(-3, 6), (int(rng.integers(1, 12 if k % 3 else 400)), 2 + k % 2))
            for q in (p, p[::-1], np.asfortranarray(p), p[::2]):
                self.assertEqual(np.float64(buildings._area2(q)).tobytes(), np.float64(reference(q)).tobytes())
        self.assertEqual(buildings._area2(np.array([[0, 0], [2, 0], [2, 2], [0, 2]])), 8.0)
        self.assertEqual(buildings._area2(np.empty((0, 2))), 0.0)


class OddInputTest(unittest.TestCase):
    def same(self, name, call):
        got = call()
        with without(name):
            want = call()
        self.assertEqual((got.dtype, got.shape), (want.dtype, want.shape))
        np.testing.assert_array_equal(got, want)        # (a NaN equals a NaN)

    def test_nan_infinite_empty_and_zero_length(self):
        rng = np.random.default_rng(9)

        def spoil(x, v):
            x = x.copy()
            if x.size:
                x[tuple(int(rng.integers(0, n)) for n in x.shape)] = v
            return x
        with np.errstate(all="ignore"):
            for _ in range(300):
                n = int(rng.integers(0, 6))
                p, a, b = (rng.normal(0, 9, (k, 2)) for k in (int(rng.integers(0, 5)), n, n))
                self.same("seg_dists", lambda: roads._seg_dist(p, a[:0], b[:0]))
                self.same("seg_dists", lambda: roads._seg_dist(p, a, a.copy()))
                line = np.cumsum(rng.normal(0, 1, (int(rng.integers(3, 14)), 3)), axis=0)
                lines = [np.ones_like(line), np.repeat(line, 2, axis=0)]
                for v in (np.nan, np.inf, -np.inf):
                    for q in ((spoil(p, v), a, b), (p, spoil(a, v), b), (p, a, spoil(b, v))):
                        self.same("seg_dists", lambda: roads._seg_dist(*q))
                    lines.append(spoil(line, v))
                for pts in lines:
                    self.same("line_thin", lambda: sidewalks.simplify(pts, .2))
                    for ztol in (None, .1):
                        self.same("line_thin_xy", lambda: roads.simplify(pts, .2, ztol))


if __name__ == "__main__":
    unittest.main()
