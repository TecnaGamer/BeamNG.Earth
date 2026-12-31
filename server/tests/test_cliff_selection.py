"""Distant cliffs use ordered material rules and preserve source face order."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast


class CliffSelectionTest(unittest.TestCase):
    def setUp(self):
        fast.require_abi("FACE_AXIS_ABI", 1, "distant cliff selection")

    def labels(self, ids, rim, cover, families):
        return fast._ef.cliff_far_labels(
            5, np.asarray(ids, np.int64), np.asarray(rim, bool),
            np.asarray(cover, np.uint8), np.asarray(families, np.int16),
            [(1, 0, False), (2, 1, True), (2, 2, False), (3, -1, True)],
            (20, 30, 60), 10)

    def test_rim_is_required_for_forest(self):
        labels = self.labels([4, 0], [False, True], [10, 10], [1, 1])
        self.assertEqual(labels.dtype, np.int8)
        self.assertEqual(labels.tolist(), [0, -1, -1, -1, -1])

    def test_last_matching_rule_and_unknown_cover(self):
        labels = self.labels([4, 3, 2, 1], [True]*4, [20, 0, 0, 60], [2, 2, 1, 3])
        self.assertEqual(labels.tolist(), [-1, -1, -1, 1, 2])

    def test_protected_classes_override_slope(self):
        labels = self.labels(range(5), [True]*5, [40, 50, 70, 80, 90], [2]*5)
        self.assertEqual(labels.tolist(), [-1]*5)

    def test_bad_candidate_data(self):
        for ids in ([-1], [5], [0, 1]):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                self.labels(ids, [True], [60], [1])

    def test_noncontiguous_faces(self):
        p = np.asfortranarray([[0., 0., 0.], [8., 0., 40.], [0., 8., 0.]])
        t = np.array([[2, 1, 0]], np.int64)[:, ::-1]
        ids, centers, rim = fast._ef.cliff_far_candidates(p, t, 8.)
        self.assertEqual(ids.tolist(), [0])
        self.assertEqual(centers.tolist(), [[8/3, 8/3, 40/3]])
        self.assertEqual(rim.tolist(), [True])
