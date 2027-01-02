"""Shared road-weather request ordering and retention across the binding."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast
import roadstate


class LevelRequests(unittest.TestCase):
    def setUp(self):
        self.ef = roadstate._ef()
        self.assertEqual(self.ef.ROAD_LEVELS_ABI, 1)

    def test_integer_and_live_cells(self):
        for cell in ((720, 176), (46.0, 0.0)):
            rows = [(cell, 80, 1, 0), ((-4, 5), 99, 0, 0), (cell, 80, -1, 1000)]
            self.assertEqual(self.ef.road_level_groups(rows + rows), [[1], [2, 0]])
        with self.assertRaises(ValueError):
            self.ef.road_level_groups([((float("nan"), 0.), 4, 0, 0)])

    def test_hits_precede_evaluations(self):
        self.assertEqual(self.ef.road_level_batch([False, True, True, False]), ([1, 2], [0, 3]))
        self.assertEqual(self.ef.road_level_batch([]), ([], []))

    def test_retry_only_advertised_missing_shards(self):
        known = [True, False]
        self.assertEqual(self.ef.road_level_finish(known, False, True), (0, [False, False]))
        self.assertEqual(self.ef.road_level_finish(known, False, False), (0, known))
        self.assertEqual(self.ef.road_level_finish(known, True, False), (2, known))
        a, b = (0., 1.), (0., 2.)
        self.assertEqual(self.ef.road_level_retries([a], 5, [(b, 5), (a, 5), (a, 4)]), [1])

    def test_binding_required_before_live_provider(self):
        from types import SimpleNamespace
        obj = roadstate.RoadState(SimpleNamespace(), None)
        with patch.object(self.ef, "ROAD_LEVELS_ABI", 0), patch.object(obj, "_forcing") as read:
            with self.assertRaises(fast.NativeMissing):
                obj._outputs({(1, 0): ((0., 1.), 2, 0, 0)}, 0)
            read.assert_not_called()
