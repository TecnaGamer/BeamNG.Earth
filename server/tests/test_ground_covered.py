"""What lies under the ground is not drawn on it: ballast over a railway tunnel, a lot over an underground car park; and
the lawns mapped in a square stay green (genground, surface, plazas, parking, worldprops). Pure."""
import json
import os
import sys
import types
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import genground  # noqa: E402
import geodesy  # noqa: E402
import mapgeom  # noqa: E402
import parking  # noqa: E402
import plazas  # noqa: E402
import surface  # noqa: E402
import worldprops  # noqa: E402

LAT, LON = 41.387, 2.170            # (any town: the rules have no place)


def sq(lo, la, d):
    return np.array([[lo, la], [lo + d, la], [lo + d, la + d], [lo, la + d], [lo, la]], np.float64)


def feats(rings, attrs, kind=mapgeom.POLYGON, layer="land_use"):
    n = len(rings)
    return mapgeom.Features(
        layer, np.array([f"f{k}" for k in range(n)]), np.full(n, kind, np.uint8), np.arange(n + 1), np.arange(n + 1),
        np.concatenate([[0], np.cumsum([len(r) for r in rings])]), np.concatenate(rings),
        attrs={k: np.array(v, object) for k, v in attrs.items()})


class UndergroundParkingTest(unittest.TestCase):
    TAGS = [{"parking": "underground", "level": "-3"}, {"parking": "surface"}, {}, {"level": "-1;-2"},
            {"layer": "-1", "parking": "multi-storey"}, {"location": "underground"}, {"level": "-1;0"}, {"level": "-3-0"}]
    UNDER = [True, False, False, True, False, True, False, False]

    def lots(self, tags):
        return feats([sq(LON, LAT, .0012)] * len(tags), {"class": ["parking"] * len(tags),
                                                       "tags": [json.dumps(t) for t in tags]}, layer="infrastructure")

    def test_which_car_parks_are_underground(self):
        self.assertEqual(parking.buried(self.lots(self.TAGS)).tolist(), self.UNDER)
        self.assertIsNone(parking.buried(self.lots([{"parking": "surface"}, {}])))

    def test_no_asphalt_or_stalls_over_one(self):
        f = self.lots(self.TAGS)
        frame = geodesy.EnuFrame(LAT, LON)
        self.assertEqual(surface._parking(f).tolist(), [not u for u in self.UNDER])
        self.assertEqual(len(parking.lot_rings(frame, [None, f])), self.UNDER.count(False))
        n = 64
        la, lo = np.meshgrid(np.linspace(LAT, LAT + .0012, n), np.linspace(LON, LON + .0012, n), indexing="ij")
        lawn = np.full((n, n), surface.LAWN, np.uint8)
        self.assertTrue((surface.paint_lots(lawn, la, lo, [self.lots(self.TAGS[:1])]) == surface.LAWN).all())
        self.assertTrue((surface.paint_lots(lawn, la, lo, [self.lots(self.TAGS[1:2])]) == surface.ASPHALT).any())


class SquareLawnTest(unittest.TestCase):
    def setUp(self):
        rings = [sq(LON, LAT, .002), sq(LON + .001, LAT + .001, .0003), sq(LON + .01, LAT, .0003), sq(LON - .2, LAT - .2, .5)]
        self.f = feats(rings, {"class": ["plaza", "grass", "garden", "park"],
                               "subtype": ["pedestrian", "park", "park", "park"]})

    def test_the_lawn_in_a_square_is_its_hole(self):
        got = plazas.lawn_holes(self.f.parts(0)[0][0], plazas.lawns([self.f, None]))
        self.assertEqual(len(got), 1)                   # (not the garden away from it, nor the park it lies in)
        np.testing.assert_array_equal(got[0], self.f.parts(1)[0][0])
        self.assertEqual(len(plazas.polygons([self.f])[0][1]), 1)
        self.assertEqual(plazas.lawn_holes(self.f.parts(0)[0][0], plazas.lawns([])), [])

    def test_the_material_map_and_the_generated_ground_show_it(self):
        n = 200
        la, lo = np.meshgrid(np.linspace(LAT + .002, LAT, n), np.linspace(LON, LON + .002, n), indexing="ij")
        idx = surface.paint_plazas(np.full((n, n), surface.ASPHALT, np.uint8), la, lo, [self.f])
        inside = (np.abs(la - LAT - .00115) < .0001) & (np.abs(lo - LON - .00115) < .0001)
        self.assertTrue((idx[inside] == surface.LAWN).all())
        self.assertFalse((idx[:20] == surface.LAWN).any())
        frame = geodesy.EnuFrame(LAT + .001, LON + .001)
        poly, kinds, _dirs, _ph = genground.polygons(frame, -80., -80., 160., 160, [("land_use", self.f)])
        x, y, _ = frame.geodetic_to_enu(LAT + .00115, LON + .00115, 0.)
        at = poly[int(80 - y), int(x + 80)]
        self.assertEqual(kinds[at - 1], genground.LAND_USE_KIND["grass"])
        self.assertEqual(kinds[poly[150, 10] - 1], genground.PAVERS)


    def test_a_big_park_round_a_small_square_stays_under_what_is_in_it(self):
        # the park's middle lies in the square: it is not a lawn of the square, the orchard in the park stays drawn
        rings = [sq(LON - .0016, LAT - .0016, .004), sq(LON - .0002, LAT - .0002, .0004),
                 sq(LON + .0008, LAT + .0008, .0004)]
        f = feats(rings, {"class": ["park", "plaza", "orchard"], "subtype": ["park", "pedestrian", "agriculture"]})
        frame = geodesy.EnuFrame(LAT, LON)
        poly, kinds, _dirs, _ph = genground.polygons(frame, -200., -200., 400., 400, [("land_use", f)])

        def kind_at(lat, lon):
            x, y, _ = frame.geodetic_to_enu(lat, lon, 0.)
            return kinds[poly[int(200 - y), int(x + 200)] - 1]

        self.assertEqual(kind_at(LAT, LON), genground.PAVERS)
        self.assertEqual(kind_at(LAT + .001, LON + .001), genground.LAND_USE_KIND["orchard"])


class BallastTest(unittest.TestCase):
    def rail(self, flags, cls="standard_gauge", subtype="rail"):
        f = feats([np.array([[LON, LAT], [LON + .002, LAT]])], {"class": [cls], "subtype": [subtype]},
                  mapgeom.LINE, "roads")
        if flags:
            f.rules["flags"] = mapgeom.RuleTable(np.zeros(len(flags), np.int32), np.array([v for _, _, v in flags]),
                                                 np.array([a for a, _, _ in flags], np.float32),
                                                 np.array([b for _, b, _ in flags], np.float32))
        return f

    def drawn(self, f):
        frame = geodesy.EnuFrame(LAT, LON + .001)
        line, _kinds = genground.lines(frame, -100., -100., 200., 200, [f], [], [])
        return (line[95:105] > 0).any(0)

    def test_none_over_the_tunnel(self):
        self.assertTrue(self.drawn(self.rail(())).mean() > .8)
        got = self.drawn(self.rail([(.3, .7, "is_tunnel")]))
        self.assertFalse(got[75:125].any())
        self.assertTrue(got[25:55].all() and got[145:175].all())

    def test_a_path_goes_on_over_its_bridge(self):
        """footbridges.py builds no deck for a short or a low footbridge: the path is drawn on its bridge, as before
        PR #2339, and not over its tunnel; a railway's bridge has no ballast under it."""
        def got(flag, *kind):
            return self.drawn(self.rail([(.3, .7, flag)], *kind))[75:125]
        self.assertTrue(got("is_bridge", "footway", "road").all())
        self.assertFalse(got("is_tunnel", "footway", "road").any())
        self.assertFalse(got("is_bridge").any())

    def test_the_pieces_of_a_line(self):
        r = np.array([[0., 0.], [10., 0.], [20., 0.]])
        self.assertIs(genground.on_ground(r, ())[0], r)
        self.assertEqual([p[:, 0].tolist() for p in genground.on_ground(r, ((.25, .4), (.3, .75)))],
                         [[0., 5.], [15., 20.]])
        self.assertEqual(genground.on_ground(r, ((0., 1.),)), [])


class GroundTankTest(unittest.TestCase):
    def test_a_low_tank_building_gets_no_lattice_tower(self):
        def one(tags, h=float("nan")):
            return types.SimpleNamespace(attrs={"tags": [json.dumps(tags)], "height": [h]})
        self.assertTrue(worldprops.ground_tank(one({"building": "yes", "building:levels": "1"}), 0))
        for tags in ({}, {"building": "no", "building:levels": "1"}, {"building": "yes"},
                     {"building": "yes", "building:levels": "6"}, {"building": "yes", "building:levels": "x"}):
            self.assertFalse(worldprops.ground_tank(one(tags), 0), tags)
        self.assertFalse(worldprops.ground_tank(one({"building": "yes", "building:levels": "1"}, 60.), 0))


if __name__ == "__main__":
    unittest.main()
