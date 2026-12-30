"""Projection through the same road and deck tests as the fence and stone-wall planners."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fences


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
