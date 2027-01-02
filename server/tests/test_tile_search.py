"""Search keys, coverage and LRU behaviour of the per-pose tile lookup."""
import sys
from pathlib import Path
import unittest
from collections import OrderedDict
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import npyguard  # noqa: E402,F401
import fast  # noqa: E402
import geodesy  # noqa: E402
import geotiles  # noqa: E402


class TileSearchTest(unittest.TestCase):
    def setUp(self):
        self.anchor = geodesy.EnuFrame(39.2834, -76.5934)
        self.memo = OrderedDict()
        memo = patch.object(geotiles, "_near_memo", self.memo)
        memo.start()
        self.addCleanup(memo.stop)

    def test_zero_radius_and_search_boundary(self):
        with patch.object(fast._ef, "geo_snap_search", wraps=fast._ef.geo_snap_search) as snap:
            got = geotiles.tiles_near(self.anchor, 0., -0., 0., z=10)
        snap.assert_called_once_with(39.2834, -76.5934, 0., -0., 0., 16.)
        self.assertEqual(got, [(294, 390, 0.)])
        key, = self.memo
        self.assertEqual(key[3].hex(), "0x1.3a4453f73e2a4p+5")
        self.assertEqual(key[4].hex(), "-0x1.325f93c762793p+6")
        self.assertEqual(key[5:], (0., True))

    def test_snap_hits_promote_and_exact_queries_do_not_alias(self):
        def search(x, exact=False):
            return geotiles.tiles_near(self.anchor, x, 0., 100., exact=exact)

        with patch.object(geotiles, "NEAR_MEMO", 2):
            first = search(0.)
            second = search(100.)
            self.assertIs(first, search(0.01))
            self.assertIsNot(first, search(0., exact=True))
            self.assertIs(first, search(0.))
            self.assertIsNot(second, search(100.))
            self.assertEqual(len(self.memo), 2)

    def test_expansion_covers_exact_search(self):
        for lat, lon in [(84., 179.999), (-33.4489, -70.6693), (0., 0.)]:
            frame = geodesy.EnuFrame(lat, lon, 333.)
            for x, y in [(7., -7.), (-125., 314.)]:
                exact, snapped = [{(a, b) for a, b, _ in geotiles.tiles_near(frame, x, y, 120., exact=mode)}
                                  for mode in (True, False)]
                self.assertTrue(exact)
                self.assertLessEqual(exact, snapped)

    def test_invalid_point_and_stale_module_leave_no_entry(self):
        with self.assertRaisesRegex(ValueError, "cannot convert float NaN to integer"):
            geotiles.tiles_near(self.anchor, float("nan"), 0., 100.)
        with patch.object(fast._ef, "TILE_SEARCH_ABI", 0), self.assertRaises(fast.NativeMissing):
            geotiles.tiles_near(self.anchor, 0., 0., 100.)
        self.assertFalse(self.memo)
