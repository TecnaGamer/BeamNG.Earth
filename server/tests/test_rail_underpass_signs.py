"""A short rail bridge on a long Overture rail segment is kept, and a road under a bridge with a height limit (a maxheight
sign) is read as one: the limit's polyline, the clearance it asks (plan 045; II/301 under the line at Zdar nad Metuji)."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import grading
import overture
import railways
import roads
from test_roads import FRAME, features, rules


class RailPiecesTest(unittest.TestCase):
    def setUp(self):
        railways._GROUND_MEMO.clear()

    def test_a_short_bridge_of_a_long_segment_is_kept(self):
        # a 20 km rail segment with an 11 m bridge in its middle: 0.055 % of it, under roads.MIN_PART (0.1 %) of it
        a, b = 0.49972, 0.50028
        f = features([[(-10000, 0), (10000, 0)]], ["standard_gauge"], subtypes=["rail"],
                     flags=[(0, "is_bridge", a, b)], levels=[(0, 1.0, a, b)])
        def metres(r):
            r = np.asarray(r, np.float64)
            e, n, _ = FRAME.geodetic_to_enu(r[:, 1], r[:, 0], 0.0)
            return float(np.hypot(np.diff(e), np.diff(n)).sum())
        kinds = {kind: [metres(r) for r in rings] for kind, rings in railways._pieces_of(f, 0, [(a, b, "bridge")])}
        self.assertEqual(len(kinds["bridge"]), 1)
        self.assertAlmostEqual(kinds["bridge"][0], 11.2, delta=0.5)
        self.assertEqual(len(kinds["ground"]), 2)

    def test_a_rail_bridges_level_is_the_maps(self):
        f = features([[(0.0, 0.0), (1000.0, 0.0)]], ["standard_gauge"], subtypes=["rail"],
                     flags=[(0, "is_bridge", 0.2, 0.4), (0, "is_bridge", 0.6, 0.8)], levels=[(0, 3.0, 0.2, 0.4)])
        self.assertEqual(len(dict(railways._pieces(f, 0))["bridge"]), 2)
        self.assertEqual(railways.bridge_levels(f, 0), [3.0, 1.0], "(the viaduct's own level, 1 with none mapped)")

    def test_a_sliver_of_a_short_line_still_goes(self):
        # (a 300 m line: 1e-3 of it is 0.3 m, under MIN_PART_M: as before)
        a, b = 0.5, 0.5008
        f = features([[(-150, 0), (150, 0)]], ["standard_gauge"], subtypes=["rail"])
        kinds = dict(railways._pieces_of(f, 0, [(a, b, "bridge")]))
        self.assertEqual(kinds["bridge"], [])


class HeightLimitTest(unittest.TestCase):
    def test_overture_reads_a_maxheight_restriction(self):
        veh = [{"dimension": "height", "comparison": "greater_than", "value": 3.3, "unit": "m"}]
        self.assertAlmostEqual(overture.height_limit_m("denied", None, None, None, None, veh), 3.3)
        feet = [{"dimension": "height", "comparison": "greater_than", "value": 12, "unit": "ft"}]
        self.assertAlmostEqual(overture.height_limit_m("denied", None, None, None, None, feet), 3.6576)
        # not a limit: a heading (one-way), a time, a weight, an allowance, a value that is no clearance
        self.assertIsNone(overture.height_limit_m("denied", "forward", None, None, None, veh))
        self.assertIsNone(overture.height_limit_m("denied", None, [{"x": 1}], None, None, veh))
        self.assertIsNone(overture.height_limit_m("allowed", None, None, None, None, veh))
        self.assertIsNone(overture.height_limit_m("denied", None, None, None, None,
                                                  [{"dimension": "weight", "comparison": "greater_than", "value": 7.5,
                                                    "unit": "t"}]))
        self.assertIsNone(overture.height_limit_m("denied", None, None, None, None,
                                                  [{"dimension": "height", "comparison": "greater_than", "value": 33,
                                                    "unit": "m"}]))
        self.assertIsNone(overture.height_limit_m("denied", None, None, None, None, None))

    def test_a_limit_is_the_polyline_of_its_range(self):
        f = features([[(0, 0), (1000, 0)]], ["secondary"])
        f.rules["max_height_m"] = rules([(0, 3.3, 0.5, 0.52)], "float")
        (ring, h), = roads.height_limit_lines(f)
        self.assertAlmostEqual(h, 3.3, places=5)
        e, n, _ = FRAME.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
        self.assertAlmostEqual(float(e.min()), 500.0, delta=1.0)
        self.assertAlmostEqual(float(e.max()), 520.0, delta=1.0)
        self.assertEqual(roads.height_limit_lines(features([[(0, 0), (10, 0)]], ["secondary"])), [])

    def test_a_car_park_aisle_without_a_sign_has_a_cars_limit(self):
        # (car parks are signed 2.0-2.3 m: La Defense's spiral and the lot under the Pregerson stack held a truck's 4 m)
        f = features([[(0, 0), (100, 0)], [(0, 50), (100, 50)]], ["service", "service"],
                     subclasses=[(0, "parking_aisle"), (1, "driveway")])
        (ring, h), = roads.height_limit_lines(f)
        self.assertEqual(h, roads.CAR_PARK_HEADROOM_M)
        e, n, _ = FRAME.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
        self.assertAlmostEqual(float(e.min()), 0.0, delta=1.0)
        self.assertAlmostEqual(float(e.max()), 100.0, delta=1.0)
        self.assertLess(float(np.abs(n).max()), 1.0)          # (the aisle's; the driveway keeps a truck's)
        # (a sign over a part of it: the sign's there, a car's either side)
        f = features([[(0, 0), (100, 0)]], ["service"], subclasses=[(0, "parking_aisle")])
        f.rules["max_height_m"] = rules([(0, 2.1, 0.4, 0.6)], "float")
        got = sorted((round(float(h), 3), round(float(FRAME.geodetic_to_enu(r[:, 1], r[:, 0], 0.0)[0].min()))) for r, h in
                     roads.height_limit_lines(f))
        self.assertEqual(got, [(2.1, 40), (roads.CAR_PARK_HEADROOM_M, 0), (roads.CAR_PARK_HEADROOM_M, 60)])


def lonlat_box(e0, n0, e1, n1):
    """A ring (5, 2) lon/lat of the box between ENU corners (e0, n0) and (e1, n1) in FRAME."""
    e = np.array([e0, e1, e1, e0, e0], np.float64)
    n = np.array([n0, n0, n1, n1, n0], np.float64)
    la, lo, _ = FRAME.enu_to_geodetic(e, n, 0.0)
    return np.stack([np.asarray(lo, np.float64), np.asarray(la, np.float64)], axis=1)


def spans(lims):
    """[(limit m, east min, east max)] of height_limit_lines' entries, rounded to the metre."""
    out = []
    for r, h in lims:
        e, _n, _ = FRAME.geodetic_to_enu(r[:, 1], r[:, 0], 0.0)
        out.append((round(float(h), 3), round(float(e.min())), round(float(e.max()))))
    return sorted(out)


class CarParkTest(unittest.TestCase):
    """A car park's own roads inside its storeys, its ramps the map does not tag as aisles, have a car's storey of
    headroom (the user, 2026-12-04, #318: Barcelona's ramps stacked in a two-level car park held a truck's 4 m)."""

    def assertSpans(self, got, want):
        """spans(got) as want, its ends within a CAR_PARK_STEP_M (a car park's edge is read every step)."""
        got = spans(got)
        self.assertEqual([h for h, _a, _b in got], [h for h, _a, _b in want], got)
        for (_h, a, b), (_w, wa, wb) in zip(got, want):
            self.assertLessEqual(abs(a - wa), roads.CAR_PARK_STEP_M, got)
            self.assertLessEqual(abs(b - wb), roads.CAR_PARK_STEP_M, got)

    def test_the_service_road_inside_a_car_park_has_a_cars_limit(self):
        f = features([[(0, 0), (100, 0)], [(0, 20), (100, 20)]], ["service", "primary"])
        f.__dict__["_car_parks"] = [lonlat_box(30, -40, 70, 40)]
        # (the service road's stretch inside it; the street across its outline keeps a truck's)
        self.assertSpans(roads.height_limit_lines(f), [(roads.CAR_PARK_HEADROOM_M, 30, 70)])

    def test_read_when_first_asked(self):
        f = features([[(0, 0), (100, 0)]], ["service"])
        asked = []
        f.__dict__["_car_parks"] = lambda: asked.append(1) or [lonlat_box(30, -40, 70, 40)]
        self.assertSpans(roads.height_limit_lines(f), [(roads.CAR_PARK_HEADROOM_M, 30, 70)])
        self.assertEqual(asked, [1])

    def test_a_sign_wins_and_an_aisle_is_not_read_twice(self):
        f = features([[(0, 0), (100, 0)]], ["service"], subclasses=[(0, "parking_aisle", 0.0, 0.5)])
        f.rules["max_height_m"] = rules([(0, 2.1, 0.6, 0.7)], "float")
        f.__dict__["_car_parks"] = [lonlat_box(30, -40, 90, 40)]
        self.assertSpans(roads.height_limit_lines(f), [(2.1, 60, 70), (roads.CAR_PARK_HEADROOM_M, 0, 50),
                                                       (roads.CAR_PARK_HEADROOM_M, 50, 60),
                                                       (roads.CAR_PARK_HEADROOM_M, 70, 90)])

    def test_a_sign_too_low_for_a_road_leaves_the_car_park_its_storey(self):
        # (Vienna's City Stephansplatz garage, #803: maxheight=1.5 on its tunnel aisle and its ramps. Under SIGN_MIN_M no
        # road honours it, and the aisle, counted as signed, was left with no limit at all: a truck's 4 m under its ramp)
        f = features([[(0, 0), (100, 0)]], ["service"], subclasses=[(0, "parking_aisle", 0.0, 1.0)])
        f.rules["max_height_m"] = rules([(0, 1.5, 0.0, 1.0)], "float")
        lims = [(np.stack(FRAME.geodetic_to_enu(r[:, 1], r[:, 0], 0.0)[:2], axis=1), h) for r, h in roads.height_limit_lines(f)]
        self.assertEqual(roads.road_sign_at(lims, (50.0, 0.0)), roads.CAR_PARK_HEADROOM_M)

    def test_a_layered_service_road_drawn_beside_the_car_park_is_in_it(self):
        # (Heidelberg's A5: a service=driveway, layer=1, along a multi-storey car park's side, 1-6 m outside its outline)
        box = lonlat_box(0, 0, 100, 60)
        f = features([[(0, -4), (100, -4)]], ["service"], levels=[(0, 1.0, 0.0, 1.0)])
        f.__dict__["_car_parks"] = [box]
        self.assertSpans(roads.height_limit_lines(f), [(roads.CAR_PARK_HEADROOM_M, 0, 100)])
        self.assertTrue(all(isinstance(h, roads.CarPark) for _r, h in roads.height_limit_lines(f)))
        f = features([[(0, -4), (100, -4)]], ["service"])       # (on the ground: the street beside the car park)
        f.__dict__["_car_parks"] = [box]
        self.assertEqual(roads.height_limit_lines(f), [])
        f = features([[(0, -40), (100, -40)]], ["service"], levels=[(0, 1.0, 0.0, 1.0)])     # (a layered road far from it)
        f.__dict__["_car_parks"] = [box]
        self.assertEqual(roads.height_limit_lines(f), [])

    def test_no_car_park_no_limit(self):
        f = features([[(0, 0), (100, 0)]], ["service"])
        self.assertEqual(roads.height_limit_lines(f), [])
        f = features([[(0, 0), (100, 0)]], ["service"])
        f.__dict__["_car_parks"] = [lonlat_box(300, -40, 370, 40)]
        self.assertEqual(roads.height_limit_lines(f), [])

    def test_the_car_parks_with_storeys(self):
        import json
        import mapgeom
        tags = [{"amenity": "parking", "parking": "multi-storey"}, {"amenity": "parking", "building:levels": "2"},
                {"amenity": "parking", "parking": "surface"}, {"amenity": "parking", "building:levels": "1"},
                {"amenity": "parking", "parking": "multi-storey"}]
        ring = lonlat_box(0, 0, 10, 10)

        class Infra:
            kind = np.array([mapgeom.POLYGON] * 4 + [mapgeom.LINE], np.uint8)
            attrs = {"class": np.array(["parking"] * 5), "tags": np.array([json.dumps(t) for t in tags])}

            def parts(self, i):
                return [[ring]]

            def __len__(self):
                return 5
        got = roads.car_park_rings(Infra())
        self.assertEqual(len(got), 2, "(multi-storey, and a parking area of two levels; not a lot, one level, a line)")
        self.assertIsNone(roads.car_park_rings(None) or None)

    def test_a_car_parks_limits_are_marked(self):
        f = features([[(0, 0), (100, 0)]], ["service"], subclasses=[(0, "parking_aisle", 0.0, 0.5)])
        f.rules["max_height_m"] = rules([(0, 2.1, 0.6, 0.7)], "float")
        f.__dict__["_car_parks"] = [lonlat_box(60, -40, 90, 40)]
        kinds = sorted((round(float(h), 2), isinstance(h, roads.CarPark)) for _r, h in roads.height_limit_lines(f))
        self.assertEqual(kinds, [(2.1, False), (roads.CAR_PARK_HEADROOM_M, True), (roads.CAR_PARK_HEADROOM_M, True)],
                         "(the aisle's and the car park's are a car park's storey; the sign is a sign)")


class CarParkRampTest(unittest.TestCase):
    """A car park's entrance ramp is the road from the street to its entrance, whatever its class, ending at its first join
    with a road that is not a car park's (invariant 10, the user, 2026-12-17, #723)."""

    def scene(self, flags=()):
        # a street along y = 0; a residential road leaves it at (100, 0), south to (100, -100); a car park's box under y = -60
        f = features([[(0, 0), (200, 0)], [(100, 0), (100, -100)]], ["residential", "residential"], flags=flags)
        f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "S", 0.5, 0.5), (0, "B", 1.0, 1.0),
                                       (1, "S", 0.0, 0.0), (1, "E", 1.0, 1.0)])
        return f

    def ramp(self, got):
        (ring, h), = [(r, h) for r, h in got if isinstance(h, roads.CarParkRamp)]
        e, n, _ = FRAME.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
        return np.stack([e, n], axis=1), h

    def reach(self, head, covered=False):
        """m of a ramp from its entrance (roads.car_park_ramp_length)."""
        return roads.car_park_ramp_length(head, covered)

    def test_a_ramp_is_as_long_as_its_storey_needs_from_the_entrance(self):
        # (the user, 2026-12-18: the landing, the storey's rise at the ramp's grade and its two vertical curves; past it
        # the road is its own: a 60 m road from the entrance to the street is not a ramp all the way)
        self.assertAlmostEqual(self.reach(2.1), 5.0 + 2.45 / 0.15 + 2 * 15.0 * 0.15, places=6)
        self.assertAlmostEqual(self.reach(2.3, True), 5.0 + 2.65 / 0.18 + 2 * 15.0 * 0.18, places=6)
        f = self.scene()
        la, lo, _ = FRAME.enu_to_geodetic(np.array([100.0]), np.array([-60.0]), 0.0)
        f.__dict__["_car_park_entrances"] = [(float(lo[0]), float(la[0]), 2.1)]
        f.__dict__["_car_park_areas"] = [lonlat_box(50, -100, 150, -60.5)]
        xy, h = self.ramp(roads.height_limit_lines(f))
        self.assertAlmostEqual(float(h), 2.1, places=3)                     # (the entrance's sign)
        self.assertTrue(h.landing)
        self.assertAlmostEqual(float(xy[:, 1].min()), -60.0, delta=0.6)    # (from the entrance, not into the car park)
        self.assertLess(float(np.hypot(*(xy[0] - [100.0, -60.0 + self.reach(2.1)]))), 0.6, "(its outer end first)")
        self.assertTrue(roads.car_park_road(xy, [(xy, h)]))
        (landing,) = roads.car_park_ramp(xy, [(xy, h)])
        self.assertLess(float(np.hypot(landing[0] - 100.0, landing[1] - (-60.0 + self.reach(2.1)))), 0.6)
        self.assertIsNone(roads.car_park_ramp(np.array([[100.0, 0.0], [100.0, -30.0]]), [(xy, h)]), "(the road beyond)")

    def test_an_entrances_sign_too_low_for_a_road_is_none(self):
        f = self.scene()        # (Vienna's two entrances, maxheight=1.5, #803: the ramp has a storey's headroom)
        la, lo, _ = FRAME.enu_to_geodetic(np.array([100.0]), np.array([-60.0]), 0.0)
        f.__dict__["_car_park_entrances"] = [(float(lo[0]), float(la[0]), 1.5)]
        f.__dict__["_car_park_areas"] = [lonlat_box(50, -100, 150, -60.5)]
        _xy, h = self.ramp(roads.height_limit_lines(f))
        self.assertEqual(float(h), roads.CAR_PARK_HEADROOM_M)

    def test_a_tunnel_into_a_car_park_with_no_entrance_mapped_is_one_too(self):
        f = self.scene(flags=[(1, "is_tunnel", 0.6, 1.0)])
        f.__dict__["_car_park_areas"] = [lonlat_box(50, -100, 150, -60.5)]
        xy, h = self.ramp(roads.height_limit_lines(f))
        self.assertAlmostEqual(float(h), roads.CAR_PARK_HEADROOM_M, places=3)
        # (from the entrance at the outline out to the street: in the open, its tunnel is inside the car park)
        self.assertLess(float(np.hypot(*(xy[0] - [100.0, -60.5 + self.reach(2.3)]))), 1.2)

    def test_a_road_ending_on_the_car_parks_own_road_at_its_outline_is_its_ramp(self):
        # (Compiegne's Solferino, (c): its residential ramp (incline=up, 14 m) ends on the car park's service ring 4 m
        # outside the outline, no entrance mapped; at its other end two streets join): the service road runs inside the
        # box to (100, -62), the ramp north to (100, -48), where two streets leave east and west
        f = features([[(100, -100), (100, -62)], [(100, -62), (100, -48)], [(100, -48), (160, -48)], [(100, -48), (40, -48)]],
                     ["service", "residential", "residential", "residential"])
        f.rules["connectors"] = rules([(0, "E", 0.0, 0.0), (0, "N3", 1.0, 1.0), (1, "N3", 0.0, 0.0), (1, "N2", 1.0, 1.0),
                                       (2, "N2", 0.0, 0.0), (2, "X", 1.0, 1.0), (3, "N2", 0.0, 0.0), (3, "W", 1.0, 1.0)])
        f.__dict__["_car_park_areas"] = [lonlat_box(50, -110, 150, -66)]     # (the road's end 4 m outside it)
        xy, h = self.ramp(roads.height_limit_lines(f))
        self.assertTrue(h.landing)
        self.assertLess(float(np.hypot(*(xy[0] - [100.0, -48.0]))), 0.5, "(its street end first: shorter than its reach)")
        self.assertAlmostEqual(float(xy[:, 1].min()), -62.0, delta=0.6)
        f.__dict__.pop("_height_limit_lines", None)
        f.__dict__["_car_park_areas"] = [lonlat_box(50, -300, 150, -250)]   # (a car park far from the road's end)
        self.assertEqual([h for _r, h in roads.height_limit_lines(f) if isinstance(h, roads.CarParkRamp)], [])

    def test_an_aisle_tunnelling_in_is_the_ramps_first_stretch(self):
        # (Compiegne's Solferino: a service tunnel aisle into the car park from a node where residential pieces lead to the
        # street, no parking_entrance node near it): the aisle, a tunnel, runs south from (100, -30) into the car park
        # box from y = -40; at (100, -30) the road to the street (100, 0) joins it
        f = features([[(0, 0), (200, 0)], [(100, 0), (100, -30)], [(100, -30), (100, -100)]],
                     ["residential", "residential", "service"], flags=[(2, "is_tunnel", 0.0, 1.0)],
                     subclasses=[(2, "parking_aisle", 0.0, 1.0)])
        f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "S", 0.5, 0.5), (0, "B", 1.0, 1.0),
                                       (1, "S", 0.0, 0.0), (1, "J", 1.0, 1.0), (2, "J", 0.0, 0.0), (2, "E", 1.0, 1.0)])
        f.__dict__["_car_park_areas"] = [lonlat_box(50, -100, 150, -40)]
        got = [(r, h) for r, h in roads.height_limit_lines(f) if isinstance(h, roads.CarParkRamp)]
        self.assertEqual(len(got), 2, "(the aisle's stretch outside the car park and the road's first metres)")
        (ring, h), = [(r, h) for r, h in got if h.landing]
        e, n, _ = FRAME.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
        self.assertLess(float(np.hypot(e[0] - 100.0, n[0] - (-40.0 + self.reach(2.3, True)))), 1.2, "(its outer end first)")

    def test_no_street_no_ramp(self):
        f = features([[(100, 0), (100, -100)]], ["residential"])      # (a road with nothing joining it)
        f.rules["connectors"] = rules([(0, "S", 0.0, 0.0), (0, "E", 1.0, 1.0)])
        la, lo, _ = FRAME.enu_to_geodetic(np.array([100.0]), np.array([-60.0]), 0.0)
        f.__dict__["_car_park_entrances"] = [(float(lo[0]), float(la[0]), None)]
        f.__dict__["_car_park_areas"] = [lonlat_box(50, -100, 150, -60.5)]
        self.assertEqual(roads.height_limit_lines(f), [])


class CarParkRoadTest(unittest.TestCase):
    """A road lying on a car park's limit lines over most of its length is a car park's road (roads.car_park_road), held
    to a car park's laws (the user, 2026-12-04, #318)."""

    def line(self, x0, x1, y=0.0):
        return np.array([[x, y] for x in np.arange(x0, x1 + 0.5, 5.0)], np.float64)

    def test_most_of_its_length_on_a_car_parks_line(self):
        park = [(self.line(0, 60), roads.CarPark(roads.CAR_PARK_HEADROOM_M))]
        self.assertTrue(roads.car_park_road(self.line(0, 100), park))       # (60 of 100 m)
        self.assertFalse(roads.car_park_road(self.line(0, 150), park))      # (60 of 150 m)

    def test_a_sign_is_not_a_car_park(self):
        self.assertFalse(roads.car_park_road(self.line(0, 100), [(self.line(0, 100), 2.3)]))

    def test_a_road_beside_is_not_on_it(self):
        park = [(self.line(0, 100), roads.CarPark(roads.CAR_PARK_HEADROOM_M))]
        self.assertTrue(roads.car_park_road(self.line(0, 100, y=0.5), park))
        self.assertFalse(roads.car_park_road(self.line(0, 100, y=3.0), park), "(a road 3 m beside: another road)")

    def test_no_limits(self):
        self.assertFalse(roads.car_park_road(self.line(0, 100), []))


if __name__ == "__main__":
    unittest.main()
