"""Area boundaries and publication order for late lidar updates."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import npyguard  # noqa: E402,F401
import numpy as np  # noqa: E402

import fast  # noqa: E402
import lateground as late  # noqa: E402


class LateAreasTest(unittest.TestCase):
    def test_missing_partner_and_repeated_cells(self):
        a, b, c = (14, 10, 11), (14, 11, 11), (14, 12, 11)
        boxes = np.array([[0., 0., 1., 1.]])
        first = late.entry(a, boxes, [])
        second = late.entry(b, boxes, [first])
        third = late.entry(c, boxes, [first])
        again = late.entry(b, [], [])
        self.assertEqual(third[2], {a})
        groups = late.areas([second, third, again])
        self.assertEqual(list(map(len, groups)), [2, 1])
        self.assertIs(groups[0][0], second)
        self.assertIs(groups[0][1], again)
        self.assertIs(groups[1][0], third)
        self.assertEqual(len(late.areas([first, second, third, again])), 1)

    def test_strided_boxes_and_one_ulp_gap(self):
        a = np.array([[0., 0., 1., 1.]])
        edge = 1. + late.TOUCH_DEG
        b = np.tile([edge, 0., 2., 1.], (20, 1))[::-2]
        self.assertTrue(late.touch(a, b))
        self.assertFalse(late.on_block(b, a[0].tolist()))
        b[:, 0] = np.nextafter(edge, np.inf)
        self.assertFalse(late.touch(a, b))
        b[-1, 0] = 1.
        self.assertFalse(late.on_block(b, a[0].tolist()))
        b[-1, 0] = np.nextafter(1., 0.)
        self.assertTrue(late.on_block(b, a[0].tolist()))

    def test_tile_lookups_are_ordered_and_only_interior_counts(self):
        calls = []

        def info(x, y):
            calls.append(x)
            return 0., 0., x, y, x + 1., y + 1.

        def tiles():
            for x in range(520):
                self.assertEqual(len(calls), x)
                yield x, 0

        boxes = np.array([[255., 0., 257., 1.], [519., 0., 520., 1.]])
        with mock.patch.object(late.geotiles, "info", info):
            self.assertEqual(late.tiles_on(tiles(), boxes[:0]), set())
            self.assertEqual(late.tiles_on(tiles(), boxes), {(255, 0), (256, 0), (519, 0)})
        self.assertEqual(calls, list(range(520)))

    def test_wrong_binary_refused(self):
        with mock.patch.object(fast._ef, "LATE_AREA_ABI", 0):
            with self.assertRaisesRegex(fast.NativeMissing, "LATE_AREA_ABI"):
                late.entry((14, 0, 0), [], [])
