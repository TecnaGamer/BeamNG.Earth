"""India's building density (buildings.road_clearance's India branch, the skyline's lower area floor): a machine-learned
roadside house is cut back to the lane edge instead of left out, and the skyline keeps 20-40 m2 houses. Elsewhere both
are as before."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import buildings as bld  # noqa: E402
import countrybounds  # noqa: E402
import fast  # noqa: E402
import geodesy  # noqa: E402
from test_buildings import Feats  # noqa: E402

INDIA = geodesy.EnuFrame(27.857, 79.885, 0.0)       # Shahjahanpur
FRANCE = geodesy.EnuFrame(48.8566, 2.3522, 0.0)
USA = geodesy.EnuFrame(39.2834, -76.5934, 0.0)
NEPAL = geodesy.EnuFrame(27.70, 85.32, 0.0)         # (inside the box, outside the border)


class _Borders:
    """Stand-in border index (the fixtures carry no India): IN west of 84 E, NP east of it, else FR."""

    def at(self, lat, lon):
        return "IN" if lon < 84.0 and lon > 68.0 else "NP" if lon > 84.0 and lon < 88.0 else "FR"


def setUpModule():
    patcher = mock.patch.object(countrybounds, "bundled", lambda: _Borders())
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


def flat(la, lo):
    return np.zeros(np.shape(la))


def ring(frame, x, y, w, d):
    e = np.array([x, x + w, x + w, x, x], np.float64)
    n = np.array([y, y, y + d, y + d, y], np.float64)
    la, lo, _ = frame.enu_to_geodetic(e, n, 0.0)
    return np.stack([lo, la], 1)


def street(half=4.0, y=100.0):
    return np.array([[-100.0, y, 400.0, y]]), np.array([half])


def clear(frame, rings, ml=True):
    n = len(rings)
    attrs = {"class": ["house"] * n, "height": [7.0] * n, "roof_shape": ["flat"] * n,
             "src_dataset": ["Google Open Buildings" if ml else "OpenStreetMap"] * n}
    f = Feats([f"b{i}" for i in range(n)], rings, **attrs)
    stats = {}
    out = bld.tile_buildings(frame, 0, 0, 256, 256, [f], flat, carriageways=street(), clear_stats=stats)
    return out, stats


def sky(frame, rings, min_size):
    n = len(rings)
    f = Feats([f"s{i}" for i in range(n)], rings, **{"class": ["house"] * n, "height": [7.0] * n})
    return bld.tile_buildings(frame, 0, 0, 256, 256, [f], flat, min_size=min_size)


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 243, "earthfast 243")
class IndiaDensityTest(unittest.TestCase):
    def test_an_indian_roadside_ml_house_1_8_m_in_is_cut_and_kept(self):
        out, stats = clear(INDIA, [ring(INDIA, 20, 102.2, 12, 10)])      # lanes' edge at y = 104
        self.assertEqual(stats, {"ml_trimmed": 1})
        self.assertEqual(len(out), 1)
        self.assertGreaterEqual(out[0][0].ring[:, 1].min(), 104.0 + bld.ROAD_CLEAR_MARGIN_M - 1e-6)

    def test_the_same_house_elsewhere_is_left_out_as_before(self):
        for frame in (FRANCE, USA, NEPAL):
            out, stats = clear(frame, [ring(frame, 20, 102.2, 12, 10)])
            self.assertEqual(stats, {"ml_dropped": 1})
            self.assertEqual(out, [])

    def test_3_m_in_is_left_out_in_india_too(self):
        out, stats = clear(INDIA, [ring(INDIA, 20, 101.0, 12, 10)])
        self.assertEqual(stats, {"ml_dropped": 1})
        self.assertEqual(out, [])

    def test_a_cut_that_leaves_a_sliver_is_left_out(self):
        out, stats = clear(INDIA, [ring(INDIA, 20, 102.2, 12, 3.0)])    # 1.8 m in, 1.2 m left: thinner than 3 m
        self.assertEqual(stats, {"ml_dropped": 1})

    def test_a_mapped_footprint_is_unchanged(self):
        out, stats = clear(INDIA, [ring(INDIA, 20, 102.2, 12, 10)], ml=False)
        self.assertEqual(stats, {"osm_trimmed": 1})

    def test_the_skyline_keeps_a_25_m2_indian_house_not_a_french_one(self):
        r = 5.0
        india = sky(INDIA, [ring(INDIA, 100, 100, r, r)], (30.0, bld.SKY_MIN_AREA_M2_IN, bld.SKY_MIN_AREA_M2))
        france = sky(FRANCE, [ring(FRANCE, 100, 100, r, r)], (30.0, bld.SKY_MIN_AREA_M2_IN, bld.SKY_MIN_AREA_M2))
        old = sky(FRANCE, [ring(FRANCE, 100, 100, r, r)], (30.0, bld.SKY_MIN_AREA_M2))
        self.assertEqual(len(india), 1)
        self.assertEqual(len(france), 0)
        self.assertEqual(len(old), 0)
        self.assertEqual(bld.SKY_MIN_AREA_M2_IN, 20.0)

    def test_the_skyline_still_drops_a_15_m2_indian_shed(self):
        out = sky(INDIA, [ring(INDIA, 100, 100, 3.0, 5.0)], (30.0, bld.SKY_MIN_AREA_M2_IN, bld.SKY_MIN_AREA_M2))
        self.assertEqual(len(out), 0)

    def test_the_cut_rule_follows_the_centroid_at_a_tile_origin(self):
        # _india_cut_ok adds the tile origin (x0, y0) to the footprint's centroid before asking which country it is in:
        # the same footprint is India's from a frame in India, Nepal's once the origin carries it ~450 km east, and
        # India's again from a Nepal frame whose origin carries it back west
        from types import SimpleNamespace
        local = np.array([[20, 102.2], [32, 102.2], [32, 112.2], [20, 112.2], [20, 102.2]], np.float64)
        spec = SimpleNamespace(ring=local)
        cut = local[:-1]
        east, west = 450000.0, -450000.0
        self.assertTrue(bld._india_cut_ok(spec, cut, .2, 1.8, INDIA, 0.0, 0.0))
        self.assertFalse(bld._india_cut_ok(spec, cut, .2, 1.8, INDIA, east, 0.0), "centroid in Nepal: the old rule")
        self.assertFalse(bld._india_cut_ok(spec, cut, .2, 1.8, NEPAL, 0.0, 0.0))
        self.assertTrue(bld._india_cut_ok(spec, cut, .2, 1.8, NEPAL, west, 0.0), "centroid in India: the India rule")
        self.assertTrue(bld._india_cut_ok(spec, cut, .2, 1.8, INDIA, 0.0, 1000.0), "a y0 shift stays inside India")

    def test_deterministic(self):
        rs = [ring(INDIA, 20, 102.2, 12, 10), ring(INDIA, 60, 101.5, 11, 9)]
        a, sa = clear(INDIA, rs)
        b, sb = clear(INDIA, rs)
        self.assertEqual(sa, sb)
        self.assertEqual(len(a), len(b))
        for (x, _, _), (y, _, _) in zip(a, b):
            np.testing.assert_array_equal(x.ring, y.ring)


if __name__ == "__main__":
    unittest.main()
