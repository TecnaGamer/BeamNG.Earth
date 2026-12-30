"""Projection through the same road and deck tests as the fence and stone-wall planners, and bit for bit against the
numpy it replaced."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dnp  # noqa: E402
import fences  # noqa: E402


class ProjectionTest(unittest.TestCase):
    def test_first_segment_controls_height_on_an_exact_tie(self):
        # The line doubles back above itself. Both feet are (2, 0), at heights 2 and 12.
        line = np.array([[0., 0., 0.], [4., 0., 4.], [0., 0., 20.]])
        road = [("road", SimpleNamespace(width=6.), line, None)]
        points = np.array([[2., 1.], [2., 1.], [2., 1.]])
        heights = np.array([2. + fences.WALL_LEVEL_M, np.nextafter(2. + fences.WALL_LEVEL_M, np.inf), 12.])
        np.testing.assert_array_equal(fences._on_road(points, heights, road), [True, False, False])

    def test_strict_stone_gap_inclusive_deck_reach(self):
        line = np.array([[0., 0.], [5., 0.]])
        width = 4.
        reach = width / 2 + fences.STONE_ROAD_GAP_M
        points = np.array([[2., reach], [2., np.nextafter(reach, 0.)]])
        road = [("road", SimpleNamespace(width=width), line, None)]
        np.testing.assert_array_equal(fences._near_road(points, road), [False, True])

        reach = width / 2 + fences.DECK_WIDE_REACH_M
        points = np.array([[2., reach], [2., np.nextafter(reach, np.inf)]])
        distance, half, cosine = fences._along_deck(points, np.array([[1., 0.], [1., 0.]]),
                                                   [{"n": line, "w": width}])
        np.testing.assert_array_equal(distance, [reach, np.inf])
        np.testing.assert_array_equal(half, [width / 2, 0.])
        np.testing.assert_array_equal(cosine, [1., 0.])


def old_projection(points, line):
    """fences.py's formula before #2401 (_on_road's; every other copy had the same steps), with its foot kept."""
    a, b = line[:-1, :2], line[1:, :2]
    d = b - a
    l2 = np.maximum((d * d).sum(1), 1e-12)
    v = points[:, None, :] - a[None, :, :]
    t = np.clip((v * d[None]).sum(2) / l2[None], 0.0, 1.0)
    q = a[None, :, :] + t[:, :, None] * d[None, :, :]
    dm = dnp.hypot(q[:, :, 0] - points[:, None, 0], q[:, :, 1] - points[:, None, 1])
    k = np.argmin(dm, axis=1)
    rr = np.arange(len(points))
    return k, dm[rr, k], q[rr, k], t[rr, k]


class OldFormulaTest(unittest.TestCase):
    """Index, distance, foot and fraction, signed zeros included (a NaN's own bits are not compared)."""

    def same(self, points, line):
        with np.errstate(all="ignore"):
            want = old_projection(points, line)
        got = fences._project(points, line)
        for name, g, w in zip(("segment", "distance", "foot", "fraction"), got, want):
            self.assertEqual((g.dtype, g.shape), (w.dtype, w.shape), name)
            lost = np.isnan(w)
            np.testing.assert_array_equal(np.isnan(g), lost, name)
            self.assertEqual(g[~lost].tobytes(), w[~lost].tobytes(), (name, points.tolist(), line.tolist()))
        return got

    def test_random_lines(self):
        rng = np.random.default_rng(2401)
        for i in range(400):
            scale = (1e-7, 1.0, 90.0, 4e4)[i % 4]
            m, n = int(rng.integers(2, 60)), int(rng.integers(1, 40))
            line = np.cumsum(rng.normal(size=(m, 2 + i % 3)), axis=0) * scale
            self.same(rng.normal(size=(n, 2)) * scale * np.sqrt(m), line)

    def test_exact_ties_and_zero_length_segments(self):
        rng = np.random.default_rng(2402)
        ties = 0
        for _ in range(600):        # (whole numbers: feet shared by two segments, repeated vertices, both zeros)
            line = rng.integers(-2, 3, (int(rng.integers(2, 9)), 3)) * 1.0
            points = rng.integers(-2, 3, (int(rng.integers(1, 9)), 2)) * 1.0
            line[rng.random(line.shape) < 0.2] *= -1.0
            points[rng.random(points.shape) < 0.2] *= -1.0
            dist = self.same(points, line)[1]
            each = np.array([old_projection(points, line[k:k + 2])[1] for k in range(len(line) - 1)])
            ties += int(((each == dist).sum(0) > 1).sum())
        self.assertGreater(ties, 500)
        point = np.array([[1.0, 2.0]])
        self.same(point, np.repeat(point, 4, axis=0))
        self.same(point, np.array([[1.0, 2.0], [1.0 + 1e-7, 2.0], [1.0, 2.0]]))     # (shorter than l2's floor)

    def test_nan_and_infinity(self):
        rng = np.random.default_rng(2403)
        lost = 0
        for i in range(400):
            line = rng.integers(-3, 4, (int(rng.integers(2, 8)), 3)) * 1.0
            points = rng.integers(-3, 4, (int(rng.integers(1, 6)), 2)) * 1.0
            line[rng.random(line.shape) < 0.1] = np.inf if i % 4 == 0 else np.nan
            points[rng.random(points.shape) < 0.05] = np.nan
            lost += int(np.isnan(self.same(points, line)[1]).sum())
        self.assertGreater(lost, 100)

    def test_no_points_and_array_layouts(self):
        line = np.array([[0.0, 0.0, 1.0], [4.0, 0.0, 2.0], [4.0, 4.0, 3.0]])
        got = self.same(np.zeros((0, 2)), line)
        self.assertEqual([len(g) for g in got], [0, 0, 0, 0])
        points = np.array([[1.0, 1.0], [5.0, 3.0], [9.0, 9.0]])
        self.same(points[::-1], np.asfortranarray(line)[::-1])
        self.same(np.asfortranarray(points), np.repeat(line, 2, axis=1)[:, ::2])


if __name__ == "__main__":
    unittest.main()
