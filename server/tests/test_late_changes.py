"""The changed stretches sent to the late pool's planning frame."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import npyguard  # noqa: E402,F401
import numpy as np  # noqa: E402

import fast  # noqa: E402
import lateground as late  # noqa: E402


class LateChangesTest(unittest.TestCase):
    def setUp(self):
        self.xy = np.array([[0., 0.], [10., 0.], [20., 0.], [30., 0.]], np.float32)
        self.frame = mock.Mock()
        self.frame.enu_to_geodetic.side_effect = lambda x, y, z: (y, x, z)

    def plans(self, *levels, xy=None, bank=None, decks=None):
        def road(z):
            return "road", SimpleNamespace(xy=self.xy if xy is None else xy, half=4., road_half=3., max_wall=0.,
                                           z=np.full(4, z), bank=bank, cut=None, widen=None)
        return [road(z) for z in levels], [], [], [], decks, None

    def compare(self, a, b):
        with mock.patch.object(late, "cell_degrees", return_value=(0., 0., 16., 16.)):
            return late.changed_boxes(a, b, self.frame, (14, 1, 2))

    def test_duplicate_roads_are_paired_fifo(self):
        self.assertEqual(self.compare(self.plans(0., 5.), self.plans(.1, 5.)), [])
        self.frame.enu_to_geodetic.assert_not_called()
        self.assertTrue(self.compare(self.plans(0., 5.), self.plans(5., 0.)))

    def test_original_key_bytes_precede_cast(self):
        for xy in (self.xy.astype(float), self.xy.copy()):
            xy[0, 1] = -0. if xy.dtype == np.float32 else 0.
            self.assertTrue(self.compare(self.plans(1.), self.plans(1., xy=xy)))
            self.assertEqual(len(self.frame.enu_to_geodetic.call_args.args[0]), 12)

    def test_bank_scales_by_half_width(self):
        old = self.plans(0., bank=np.zeros(4))
        bank = np.array([0., 0., 0., .025])
        self.assertEqual(self.compare(old, self.plans(0., bank=bank)), [])
        bank[-1] = np.nextafter(.025, 1.)
        self.assertTrue(self.compare(old, self.plans(0., bank=bank)))
        np.testing.assert_array_equal(self.frame.enu_to_geodetic.call_args.args[0], [20., 30.])

    def test_deck_nan_and_missing_rows(self):
        def plans(rows):
            return self.plans(decks=[("deck", self.xy[::-1], 5., rows)])
        old = plans([[0., np.nan]])
        self.assertEqual(self.compare(old, plans([[.1, np.nan]])), [])
        for rows in ([[0., 0.]], None, [[0., np.nan, 1.]]):
            self.assertTrue(self.compare(old, plans(rows)))
            np.testing.assert_array_equal(self.frame.enu_to_geodetic.call_args.args[0], [30., 20., 20., 10., 10., 0.])

    def test_stale_module_rejected_before_projection(self):
        with mock.patch.object(fast._ef, "LATE_CHANGE_ABI", 0), self.assertRaises(fast.NativeMissing):
            self.compare(self.plans(), self.plans(1.))
        self.frame.enu_to_geodetic.assert_not_called()
