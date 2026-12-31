"""Selection before and after the distant cover query."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import farcliffs
import fast


class CliffProject(unittest.TestCase):
    def setUp(self):
        fast.require_abi("CLIFF_PROJECT_ABI", 1, "distant cliff projection")
        self.ef = fast._ef
        self.tri = np.tile(np.array([2, 0, 3], np.int64), (49, 1))
        self.weights = np.array([0., 0., 0., 1.])

    def test_road_cut(self):
        self.assertIsNone(self.ef.cliff_project_kind(np.array([.5]), 4.))
        self.assertIs(self.ef.cliff_project_kind(np.array([.49]), 4.), False)
        self.assertIsNone(self.ef.cliff_project_kind(np.array([.49]), np.nextafter(4., 5.)))
        self.assertIs(self.ef.cliff_project_kind(np.array([.3, .4] * 8), 16.), True)

    def test_all_corners_in_vertex_order(self):
        self.assertIsNone(self.ef.cliff_project_sample(self.tri[:47], self.weights))
        idx, sample = self.ef.cliff_project_sample(self.tri[:48], self.weights)
        self.assertEqual(idx.tolist(), list(range(48)))
        self.assertEqual(sample.tolist(), [0, 2, 3])

    def test_cover_masks_only_after_acceptance(self):
        cover = np.array([10., 20., 30., 60.] * 2 + [80.])
        p = np.zeros((9, 3))
        p[0, 0] = p[3, 1] = 1.
        w = np.full(9, .5)
        self.tri[1] = [2, 0, 8]

        def labels():
            return self.ef.cliff_project_labels(
                p, self.tri, np.arange(49, dtype=np.int64), np.arange(9, dtype=np.int64),
                np.full(9, .4), w, cover, False, (10, 20, 30, 60))

        cover[0] = 316.
        self.assertIsNone(labels())
        self.assertEqual(w[-1], .5)
        cover[0] = 10.
        self.assertEqual(labels()[:2].tolist(), [0, -1])
        self.assertEqual(w[-1], 0.)

    def test_keep_ground_and_clear_edges(self):
        labels = np.zeros(49, np.int8)

        def split(*edges):
            return self.ef.cliff_project_split(self.tri, labels, self.weights, np.array(edges, np.int64))

        self.assertIsNone(split())
        labels[1] = -1
        idx, ground = split()
        self.assertEqual(len(idx), 48)
        self.assertEqual(np.flatnonzero(ground).tolist(), [1])
        self.assertIsNone(split(3))
        self.assertFalse(self.weights.any())

    def test_bad_indices_and_layout(self):
        with self.assertRaises(ValueError):
            self.ef.cliff_project_sample(self.tri.T.copy(), self.weights)
        with self.assertRaises(ValueError):
            self.ef.cliff_project_sample(np.asfortranarray(self.tri), self.weights)
        self.tri[0, 2] = 4
        with self.assertRaises(IndexError):
            self.ef.cliff_project_sample(self.tri, self.weights)

    def test_wrong_abi(self):
        tile = SimpleNamespace(grid=np.zeros((3, 3)), size=8.)
        with patch.object(self.ef, "CLIFF_PROJECT_ABI", 0):
            with self.assertRaises(fast.NativeMissing):
                farcliffs.projected(tile, SimpleNamespace(lat0=0), None, None, None, object(), object())

    def test_single_precision_mask_updates_source(self):
        weights = self.weights.astype(np.float32)
        idx, sample = self.ef.cliff_project_sample(self.tri, weights)
        self.assertEqual((len(idx), len(sample)), (49, 3))
        labels = np.zeros(len(idx), np.int8)
        self.assertIsNone(self.ef.cliff_project_split(self.tri, labels, weights, np.array([3], np.int64)))
        self.assertFalse(weights.any())
