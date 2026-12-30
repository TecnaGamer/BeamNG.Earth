"""India's building density (buildings.road_clearance's India branch, the skyline's lower area floor): a machine-learned
roadside house is cut back to the lane edge instead of left out, and the skyline keeps 20-40 m2 houses. Elsewhere both
are as before."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import buildings as bld  # noqa: E402
import countrybounds  # noqa: E402
import fast  # noqa: E402
import geodesy  # noqa: E402
import germany  # noqa: E402
import revisit  # noqa: E402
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


class IndiaKeyTest(unittest.TestCase):
    """The building tiles' keys name the border data the India rules read (buildings.india_key), and a lookup that fails
    neither stops a tile nor lets it be kept (germany.code_at)."""
    BOX = (0.0, 0.0, 256.0, 256.0)

    def setUp(self):
        germany._failed[:] = [-float("inf"), 0]
        self.addCleanup(germany._failed.__setitem__, slice(None), [-float("inf"), 0])

    def borders(self, index):
        return mock.patch.object(countrybounds, "bundled", index if callable(index) else lambda: index)

    def test_the_key_part_says_whether_the_borders_were_there(self):
        with self.borders(countrybounds.Absent()):
            absent = bld.india_key(INDIA, self.BOX)
            self.assertEqual(bld.india_key(FRANCE, self.BOX), ())
        present = bld.india_key(INDIA, self.BOX)
        self.assertNotEqual(absent, present)
        self.assertEqual(len(present), 1)
        self.assertEqual(bld.india_key(FRANCE, self.BOX), ())
        self.assertEqual(bld.india_key(USA, self.BOX), ())

    def keys(self, lat, lon):
        """Every building tile's revisit key at the place, by kind (the build itself not run)."""
        import blockworker as bw
        import geotiles

        class Stop(Exception):
            pass
        real, got = revisit.key, {}

        def key(kind, *parts):
            got[kind] = real(kind, *parts)
            raise Stop
        st = SimpleNamespace(md=None, cache_dir="/nonexistent", grading=False, widths=None, surface=None, dem=None)
        gx, gy = geotiles.tile_of(lat, lon)
        with mock.patch.object(bw, "_s", st), mock.patch.object(bw, "_md_versions", lambda *a: "md"), \
                mock.patch.object(bw, "_ground_rules", lambda: "rules"), \
                mock.patch.object(bw, "_airport_area", lambda *a: ()), \
                mock.patch.object(bw, "_tile_seat", lambda *a: None), mock.patch.object(revisit, "key", key):
            for f in (lambda: bw._geo_content_key(geotiles.key(gx, gy), 15, True, False, True, False, 0.0, None, None),
                      lambda: bw._roads_tile_cached("a", lat, lon, 15, 0, 0, "/x/o", "/v", True, 0.0, True, False, True,
                                                    None, False, 0.0, None),
                      lambda: bw.far_buildings_tile("a", lat, lon, 15, 0, 0, "/x/o", "/v"),
                      lambda: bw.skyline_tile("a", lat, lon, 15, 0, 0, "/x/o", "/v")):
                with self.assertRaises(Stop):
                    f()
            for kind in ("bldfar", "bldpack", "bldsky", "bldhz", "brfar"):
                z = bw.far_geo_zoom(kind)
                before = got.pop(kind, None)
                with self.assertRaises(Stop):
                    bw.far_geo(kind, *geotiles.tile_of(lat, lon, z), 15, "/x/o", "/v")
                got["geo " + kind] = got.pop(kind)
                if before is not None:
                    got[kind] = before
        return got

    def test_every_building_tile_kind_is_keyed_by_it_in_india_only(self):
        kept = ("roadsg", "roads", "bldfar", "bldsky", "geo bldfar", "geo bldpack", "geo bldsky", "geo bldhz")
        for lat, lon, moves in ((27.857, 79.885, kept), (48.8566, 2.3522, ())):
            with self.borders(countrybounds.Absent()):
                absent = self.keys(lat, lon)
            present = self.keys(lat, lon)
            self.assertEqual(sorted(present), sorted(kept + ("geo brfar",)))
            self.assertEqual({k for k in present if present[k] != absent[k]}, set(moves))

    def test_a_failed_lookup_leaves_the_old_rule_and_the_tile_is_not_kept(self):
        def broken():
            raise OSError("band file")
        house = [ring(INDIA, 20, 102.2, 12, 10)]
        with self.borders(broken), self.assertLogs(germany.log.name, "WARNING"):
            for again in ("the failure", "its back-off"):
                with revisit.scope() as f0:
                    out, stats = clear(INDIA, house)
                self.assertEqual((out, stats), ([], {"ml_dropped": 1}), again)
                self.assertFalse(f0.complete, again)


if __name__ == "__main__":
    unittest.main()
