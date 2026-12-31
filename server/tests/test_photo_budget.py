"""Photo resolution decisions and ordered source lookup."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import earthd  # noqa: E402
import farfield  # noqa: E402
import farpvs  # noqa: E402
import fast  # noqa: E402
import geodesy  # noqa: E402
import imagery  # noqa: E402


class PhotoBudgetTest(unittest.TestCase):
    def test_zoom(self):
        self.assertEqual(imagery.ground_res(0., 0), 40075016.686 / 256.)
        self.assertEqual(imagery.ground_res(-90., 12), imagery.ground_res(imagery.MAX_LAT, 12))
        self.assertEqual(imagery.zoom_for(46., 2.), 16)
        self.assertEqual(imagery.zoom_for(46., 2., 13), 13)
        with self.assertRaises(ZeroDivisionError):
            imagery.zoom_for(46., 0.)
        with self.assertRaises(ValueError):
            imagery.zoom_for(46., -1.)

    def test_source_order(self):
        a = SimpleNamespace(frame=geodesy.EnuFrame(46., 7.))
        tile = farfield.Tile(4, 0, 0)
        calls = []

        def sharp(lat, lon, reach):
            calls.append((lat, lon, reach))
            if len(calls) == 2:
                raise LookupError("coverage")
            return 17 if len(calls) == 1 else 14

        s = SimpleNamespace(imagery=SimpleNamespace(sharp_zoom=sharp))
        with patch.object(farpvs, "UP_ON", True), patch.object(farpvs, "UP_PX_MAX", 2048):
            result = earthd.Server.up_px_many(s, a, [tile] * 3, [256] * 3)
        self.assertEqual(result, [2048, 256, 512])
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls, [calls[0]] * 3)
        self.assertEqual(calls[0][2], 16)
        self.assertTrue(all(type(px) is int for px in result))

    def test_disabled(self):
        s = SimpleNamespace(imagery=None)
        self.assertEqual(earthd.Server.up_px_many(s, None, [None], (384,)), [384])

    def test_required(self):
        imagery.require_photo_budget()
        for name in ("PHOTO_BUDGET_ABI", "photo_ground_res", "photo_zoom_for", "photo_request", "photo_pixels"):
            with self.subTest(name=name), patch.object(fast._ef, name, 0), self.assertRaises(fast.NativeMissing):
                imagery.require_photo_budget()
