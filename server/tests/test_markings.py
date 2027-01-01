"""markings: country styles, real dashes and the lines lane by lane from OpenStreetMap's lane tags."""
import collections
import sys
import unittest
from unittest import mock
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import markings  # noqa: E402
import roads  # noqa: E402


class StyleTest(unittest.TestCase):
    def test_countries(self):
        self.assertEqual(markings.style("US").centre, "line_yellow")
        self.assertEqual(markings.style("NO").centre, "line_yellow", "Norway paints its centre lines yellow")
        self.assertEqual(markings.style("NO").left_edge, "line_yellow",
                         "Norway: a divided road's line next to oncoming traffic is yellow too (E6 Vist)")
        self.assertIsNone(markings.style("FI").left_edge, "Finland not verified: white left edge as before")
        self.assertEqual(markings.style("DE").centre_rural, (6.0, 12.0))
        self.assertEqual(markings.style("GB").lane_urban, (1.0, 5.0))
        self.assertEqual(markings.style(None, -100.0).centre, "line_yellow", "unknown: by longitude")
        self.assertEqual(markings.style(None, 10.0).centre, "line_white")
        self.assertEqual(markings.style("SE").centre_rural, (3.0, 9.0))
        self.assertEqual(markings.style("HK").centre_urban, (3.0, 5.0), "Hong Kong: one centre line module")
        self.assertEqual(markings.style("PL").centre_rural, (4.0, 8.0))
        self.assertEqual(markings.style("PL").centre_urban, (2.0, 4.0))
        self.assertEqual(markings.style("PL").centre, "line_white", "Poland's permanent markings are white")
        self.assertEqual(markings.style("PL").edge_motorway, 0.24)

    def test_belgium_has_its_own_lines_not_frances(self):
        be = markings.style("BE")
        self.assertIsNot(be, markings.style("FR"))
        for name in ("centre_rural", "centre_urban", "lane_rural", "lane_urban", "lane_motorway"):
            self.assertEqual(getattr(be, name), (2.5, 10.0), f"{name}: MB 11-10-1976 art. 14.3, one module everywhere")
        self.assertEqual((be.w, be.w_motorway, be.edge, be.edge_motorway), (0.15, 0.20, 0.15, 0.30))
        self.assertEqual(markings.style("FR").centre_rural, (3.0, 10.0), "France keeps its T1")
        self.assertIs(markings.style("MC"), markings.style("FR"))

    def test_spain_has_the_lines_of_its_norm(self):
        es = markings.style("ES")
        self.assertEqual((es.centre, es.w, es.w_motorway, es.edge, es.edge_motorway, es.double_gap),
                         ("line_white", 0.10, 0.10, 0.15, 0.20, 0.10))
        self.assertEqual((es.centre_urban, es.lane_urban), ((2.0, 5.5),) * 2, "M-1.3")
        self.assertEqual((es.centre_rural, es.lane_rural), ((3.5, 9.0),) * 2, "M-1.2")
        self.assertEqual(es.lane_motorway, (5.0, 12.0), "M-1.1")
        self.assertIsNot(markings.style("PT"), es, "Portugal keeps the common style")

    def test_spanish_roads_are_drawn_with_them(self):
        line = np.array([[0.0, 0, 0], [99.0, 0, 0]])

        def drawn(spec, kind, osm=None):
            return [(w, round(float(np.ptp(np.asarray(ln)[:, 0])), 3)) for lk, w, ln in
                    roads.extras(spec, line, 4.5, country="ES", osm=osm) if lk.get("kind") == kind]
        town = drawn(roads.Spec(7.0, "paved", True, "secondary", False), "centre")
        self.assertEqual({w for w, _ in town}, {0.10})
        self.assertEqual(max(m for _, m in town), 2.0)
        self.assertEqual(max(m for _, m in drawn(roads.Spec(7.0, "paved", False, "secondary", False), "centre")), 3.5)
        four = drawn(roads.Spec(14.0, "paved", True, "primary", False, lanes=4), "centre")
        self.assertEqual(four, [(0.10, 99.0)] * 2, "M-2.3: a double solid line")
        motorway = roads.Spec(11.0, "paved", False, "motorway", True, lanes=2)
        self.assertEqual(max(m for _, m in drawn(motorway, "lane")), 5.0)
        self.assertEqual({w for w, _ in drawn(motorway, "edge")}, {0.20})
        bus = drawn(roads.Spec(7.0, "paved", True, "primary", True, lanes=2), "lane",
                    {"lanes": "2", "bus:lanes": "no|designated"})
        self.assertEqual({w for w, _ in bus}, {0.30})
        self.assertEqual(max(m for _, m in bus), 1.0, "M-1.7")

    def test_belgian_zebras_have_half_metre_bars(self):
        import junctions
        got = markings.crosswalk_look(junctions.CROSSWALK, markings.style("BE"))
        self.assertEqual((got["tl"], got["w"], got["m"]), (4.0, junctions.CROSSWALK["w"], junctions.CROSSWALK["m"]))
        self.assertEqual(markings.crosswalk_look(junctions.CROSSWALK, markings.style("ES")), got, "Spain's M-4.3 too")
        for country in ("FR", "NL", "DE", "SE", "US", "GB"):
            self.assertIs(markings.crosswalk_look(junctions.CROSSWALK, markings.style(country)), junctions.CROSSWALK)

    def test_belgian_roads_are_drawn_with_them(self):
        line = np.array([[0.0, 0, 0], [99.0, 0, 0]])

        def drawn(spec, kind, country="BE", osm=None):
            return [(w, np.asarray(ln)) for lk, w, ln in roads.extras(spec, line, 4.5, country=country, osm=osm)
                    if lk.get("kind") == kind]
        for urban in (False, True):
            got = drawn(roads.Spec(7.0, "paved", urban, "secondary", False), "centre")
            self.assertEqual({w for w, _ in got}, {0.15})
            self.assertEqual(len(got), 8, "a dash every 12.5 m of 99 m")
            np.testing.assert_allclose([ln[-1][0] - ln[0][0] for _, ln in got], 2.5)
        motorway = roads.Spec(11.0, "paved", False, "motorway", True, lanes=2)
        self.assertEqual({w for w, _ in drawn(motorway, "lane")}, {0.20})
        self.assertEqual({w for w, _ in drawn(motorway, "edge")}, {0.30})

    def test_a_belgian_bus_lane_has_a_wide_broken_line(self):
        line = np.array([[0.0, 0, 0], [34.5, 0, 0]])
        sp = roads.Spec(7.0, "paved", True, "primary", True, lanes=2)
        osm = {"lanes": "2", "bus:lanes": "no|designated"}

        def lanes(country, tags):
            return [(w, float(np.ptp(np.asarray(ln)[:, 0]))) for lk, w, ln in
                    roads.extras(sp, line, 4.5, country=country, osm=tags) if lk.get("kind") == "lane"]
        got = lanes("BE", osm)
        self.assertEqual(len(got), 10, "MB art. 14.5: 2.5 m dashes, 1 m apart")
        self.assertEqual({w for w, _ in got}, {0.30})
        np.testing.assert_allclose([m for _, m in got], 2.5)
        self.assertEqual(len(lanes("FR", osm)), 1, "elsewhere solid as before")
        solid = lanes("BE", {**osm, "change:lanes": "no|no"})
        self.assertEqual([m for _, m in solid], [34.5], "a mapped no-change line stays solid")

    def test_a_belgian_bus_lane_line_starts_where_its_lane_opens(self):
        x = np.arange(0.0, 101.0, 1.0)
        line = np.c_[x, np.zeros(len(x)), np.zeros(len(x))]
        sp = roads.Spec(10.5, "paved", True, "primary", True, lanes=3)
        drive, lanes = roads.lane_layout(sp)
        missing = np.clip(2.0 - x / 25.0, 0.0, 2.0) * drive / lanes     # (two outside lanes open over 50 m: the
        #                                                                  second one, the bus lane, from 25 m)

        def drawn(tags, side, width, growth=True):
            got = [(w, np.asarray(ln)) for lk, w, ln in
                   roads.extras(sp, line, 4.5, country="BE", osm={"lanes": "3", **tags},
                                lane_growth=(side, 0, missing) if growth else None) if lk.get("kind") == "lane"]
            return sorted((round(float(ln[:, 0].min()), 2), round(float(np.ptp(ln[:, 0])), 2)) for w, ln in got
                          if abs(w - width) < 1e-6)
        for side, tag in ((-1, "no|no|designated"), (1, "designated|no|no")):
            with self.subTest(tag):
                bus = drawn({"bus:lanes": tag}, side, 0.30)
                self.assertTrue(bus)
                self.assertGreaterEqual(bus[0][0], 24.9, "no line before the bus lane is there")
                self.assertTrue(all(m <= 2.5 + 1e-6 for _, m in bus), "still 2.5 m dashes")
                whole = drawn({"bus:lanes": tag}, side, 0.30, growth=False)
                self.assertLess(whole[0][0], 1.0)
                self.assertTrue({s for s, m in bus if m == 2.5} <= {s for s, _ in whole}, "the dashes stay in phase")
        self.assertEqual(markings.style("BG").lane_motorway, (4.0, 12.0))


class DashTest(unittest.TestCase):
    def test_dashes_follow_the_line_and_its_phase(self):
        pts = np.array([[0.0, 0, 0], [10, 0, 1], [10, 20, 2]])
        d = markings.dashes(pts, (3.0, 9.0))
        self.assertEqual(len(d), 3)
        np.testing.assert_allclose(d[0][[0, -1]], [[0, 0, 0], [3, 0, 0.3]])
        np.testing.assert_allclose(d[1][[0, -1], :2], [[10, 2], [10, 5]], err_msg="round the corner")
        moved = markings.dashes(pts, (3.0, 9.0), phase=11.0)
        np.testing.assert_allclose(moved[0][0, :2], [1, 0], err_msg="the cycle 11 m on: 1 m into the next dash")


class NoPassingTest(unittest.TestCase):
    """GitHub #1152: a curve on a two-lane North American road out of town closes the centre line."""
    T = np.linspace(0.0, 1.2, 40)
    LINE = np.vstack([[[0.0, 0, 0]], np.c_[900 + 150 * np.sin(T), 150 * (1 - np.cos(T)), 0 * T],
                      [[900 + 150 * np.sin(1.2) + 900 * np.cos(1.2), 150 * (1 - np.cos(1.2)) + 900 * np.sin(1.2), 0.0]]])

    def centre(self, osm=None, country="CA", urban=False, line=None, **kw):
        sp = roads.Spec(7.6, "paved", urban, "primary", False)._replace(**kw)
        return [(lk, w, p) for lk, w, p in roads.extras(sp, self.LINE if line is None else line, -118.0,
                                                        country=country, osm=osm) if lk.get("kind") == "centre"]

    def test_a_curve_has_solid_lines_and_the_straights_do_not(self):
        for osm in (None, {"lanes": "2"}):
            with self.subTest(osm=osm):
                got = self.centre(osm)
                solid = [p for lk, _w, p in got if not lk.get("dash")]
                self.assertEqual(len(solid), 2, "a double line round the curve")
                for p in solid:
                    self.assertLess(float(np.hypot(*(p[:, :2] - self.LINE[20, :2]).T).max()), 450.0)
                dashes = [p for lk, _w, p in got if lk.get("dash")]
                self.assertTrue(any(p[0, 0] < 300.0 for p in dashes))
                self.assertFalse(any(np.hypot(*(p[0, :2] - self.LINE[20, :2])) < 15.0 for p in dashes))

    def test_only_there(self):
        straight = np.array([[0.0, 0, 0], [2000.0, 0, 0]])
        for name, got in (("straight", self.centre(line=straight)), ("Germany", self.centre(country="DE")),
                          ("mapped", self.centre({"lanes": "2", "overtaking": "yes"}))):
            with self.subTest(name):
                self.assertTrue(got)
                self.assertTrue(all(lk.get("dash") for lk, _w, _p in got))

    def test_kinds_and_length(self):
        got = markings.no_passing(self.LINE)
        self.assertEqual([how for _p, how, _s in got], [None, "double", None])
        length = lambda p: float(np.hypot(*np.diff(p[:, :2], axis=0).T).sum())      # noqa: E731
        self.assertAlmostEqual(sum(length(p) for p, _h, _s in got), length(self.LINE), places=6)
        for (p, _h, _s), (q, _h2, _s2) in zip(got, got[1:]):
            np.testing.assert_allclose(p[-1], q[0], atol=1e-9)


class LanePlanTest(unittest.TestCase):
    def test_none_without_tags(self):
        self.assertIsNone(markings.lane_plan({}, True, 7.0, 2))
        self.assertIsNone(markings.lane_plan(None, True, 7.0, 2))

    def test_uneven_directions_move_the_centre_line(self):
        plan = markings.lane_plan({"lanes:forward": "2", "lanes:backward": "1"}, True, 9.9, 3)
        self.assertEqual([r for _, r, _ in plan], ["centre", "lane"])
        self.assertAlmostEqual(plan[0][0], 1.65, "one lane left of it, two right (right-hand traffic)")
        lh = markings.lane_plan({"lanes:forward": "2", "lanes:backward": "1"}, True, 9.9, 3, left_hand=True)
        self.assertAlmostEqual(lh[-1][0], -1.65, msg="driving on the left: mirrored")

    def test_two_way_turn_lane_and_passing(self):
        plan = markings.lane_plan({"lanes:both_ways": "1"}, True, 15.0, 5)
        self.assertEqual([(round(o, 2), r, h) for o, r, h in plan],
                         [(4.5, "lane", False), (1.5, "twltl", 1), (-1.5, "twltl", -1), (-4.5, "lane", False)])
        self.assertEqual(markings.lane_plan({"overtaking": "no"}, True, 7.0, 2)[0][2], "double")
        self.assertEqual(markings.lane_plan({"overtaking:forward": "no"}, True, 7.0, 2)[0][2], "solid_right")

    def test_change_lanes_makes_lines_solid(self):
        plan = markings.lane_plan({"change:lanes": "no|yes|yes"}, False, 10.5, 3)
        self.assertEqual([h for _, _, h in plan], [True, False])

    def test_a_bus_lane_boundary_is_solid(self):
        plan = markings.lane_plan({"bus:lanes": "designated|no"}, False, 7.0, 2)
        self.assertEqual([h for _, _, h in plan], ["bus"], "solid (truthy), and Sweden's M6")
        same = markings.lane_plan({"bus:lanes": "designated|designated"}, False, 7.0, 2)
        self.assertEqual([h for _, _, h in same], [False], "two bus lanes share the ordinary broken line")
        psv = markings.lane_plan({"psv:lanes": "yes|no"}, False, 7.0, 2)
        self.assertEqual([h for _, _, h in psv], ["bus"])
        both = markings.lane_plan({"bus:lanes": "designated|no", "change:lanes": "no|no"}, False, 7.0, 2)
        self.assertEqual([h for _, _, h in both], [True], "a mapped no-change line stays solid")
        two = markings.lane_plan({"lanes:forward": "2", "lanes:backward": "1",
                                  "bus:lanes:forward": "designated|no"}, True, 9.9, 3)
        self.assertEqual([(r, h) for _, r, h in two if r == "lane"], [("lane", "bus")])

    def test_extras_draws_the_plan(self):
        sp = roads.Spec(10.0, "paved", False, "primary", False)
        line = np.array([[0.0, 0, 0], [100, 0, 0]])
        lk = [(lk.get("kind"), round(float(ln[0][1]), 2)) for lk, w, ln in
              roads.extras(sp, line, -76.0, country="US", osm={"lanes:forward": "1", "lanes:backward": "1",
                                                                "overtaking": "no"}) if lk.get("kind") == "centre"]
        self.assertEqual(sorted(set(lk)), [("centre", -0.12), ("centre", 0.12)], "a double solid yellow line")


class NewZealandCentreLineTest(unittest.TestCase):
    """New Zealand's solid no-passing lines are yellow, its broken centre lines white."""
    LINE = np.array([[0.0, 0, 0], [100.0, 0, 0]])

    def centre(self, country, lanes=None, **osm):
        sp = roads.Spec(10.0, "paved", False, "primary", False)
        tags = dict({"lanes:forward": "1", "lanes:backward": "1"}, **osm)
        if lanes:
            sp = roads.Spec(14.0, "paved", False, "primary", False)._replace(lanes=lanes)
            tags = None
        return [(round(float(ln[0][1]), 2), lk["m"]) for lk, _w, ln in
                roads.extras(sp, self.LINE, 175.0, left_hand=True, country=country, osm=tags) if lk.get("kind") == "centre"]

    def test_colours(self):
        for country in ("AU", "GB"):
            self.assertEqual({m for _, m in self.centre(country, overtaking="no")}, {"line_white"}, country)
        self.assertEqual({m for _, m in self.centre("NZ")}, {"line_white"}, "a broken centre line: white")
        both = self.centre("NZ", overtaking="no")
        self.assertEqual(sorted(m for _, m in both), ["line_yellow", "line_yellow"], "a double yellow line")
        for way in ("forward", "backward"):
            one = self.centre("NZ", **{f"overtaking:{way}": "no"})
            self.assertEqual({m for _, m in one}, {"line_yellow", "line_white"}, way)
        self.assertEqual({m for _, m in self.centre("NZ", lanes=4)}, {"line_yellow"}, "four lanes: nobody crosses")


class CrosswalkChunksTest(unittest.TestCase):
    """A crosswalk's paint by its mapped style (drivefeat.restyle) and the country's ladder."""
    CW = {"a": np.array([0.0, -4.0, 0.0]), "b": np.array([0.0, 4.0, 0.0]), "w": 3.0}

    def mats(self, cw, ladder):
        return [(c["m"], c["w"]) for c in roads.crosswalk_chunks(cw, roads.junctions.CROSSWALK, ladder)]

    def test_styles(self):
        bars = (roads.junctions.CROSSWALK["m"], 3.0)
        side = (roads.EDGE_LINE["m"], roads.LADDER_LINE_W)
        self.assertEqual(self.mats(self.CW, True), [bars, side, side], "guessed, a ladder country: as before")
        self.assertEqual(self.mats(self.CW, False), [bars], "guessed elsewhere: as before")
        for ladder in (True, False):
            self.assertEqual(self.mats({**self.CW, "style": "zebra"}, ladder), [bars], "a mapped zebra: bars alone")
            self.assertEqual(self.mats({**self.CW, "style": "ladder"}, ladder), [bars, side, side])
            self.assertEqual(self.mats({**self.CW, "style": "lines"}, ladder), [side, side], "the two lines alone")
        stop = {**self.CW, "w": 0.45, "stop": True, "style": "lines"}
        self.assertEqual(self.mats(stop, True), [(roads.junctions.STOP_LINE["m"], 0.45)], "a stop line as before")
        # the side lines along the crosswalk's edges
        sides = roads.crosswalk_chunks({**self.CW, "style": "lines"}, roads.junctions.CROSSWALK, False)
        self.assertEqual(sorted(round(c["n"][0][0], 2) for c in sides), [-1.5, 1.5])


class BulgariaTest(unittest.TestCase):
    """Наредба № 2 от 2001: line widths and broken-line patterns (annex 3), M2 on roads of more than three lanes,
    solid edge lines 0.15 / 0.25 m."""
    LINE = np.array([[0.0, 0, 0], [120, 0, 0]])     # (whole cycles of 3 + 6, 3 + 9, 4 + 12)

    # (a line ending right on a cycle's end leaves a 0 m piece there)
    lines = staticmethod(lambda ex, kind: [x for x in SwedenTest.lines(ex, kind) if x[2] > 0.0])

    def extras(self, width=9.0, cls="primary", urban=False, oneway=False, lanes=None):
        sp = roads.Spec(width, "paved", urban, cls, oneway)._replace(lanes=lanes)
        return roads.extras(sp, self.LINE, 25.0, country="BG")

    def test_a_two_lane_road(self):
        ex = self.extras()
        centre = self.lines(ex, "centre")
        self.assertEqual({(w, n) for w, _, n in centre}, {(0.10, 3.0)}, "M3 0.10/3/6")
        self.assertEqual(len(centre), 14, "3 + 6 m over 120 m")
        self.assertEqual({(w, n) for w, _, n in self.lines(ex, "edge")}, {(0.15, 120.0)}, "solid, 0.15 m")

    def test_more_than_three_lanes_a_double_solid_centre_line(self):
        ex = self.extras(15.0, "trunk", lanes=4)
        self.assertEqual(sorted(self.lines(ex, "centre")), [(0.10, -0.10, 120.0), (0.10, 0.10, 120.0)],
                         "M2: two 0.10 m lines 0.10 m apart")
        self.assertEqual({n for _, _, n in self.lines(ex, "lane")}, {3.0})
        self.assertEqual(len(self.lines(ex, "lane")), 2 * 10, "3 + 9 m between the lanes of each direction")
        self.assertEqual({w for w, _, _ in self.lines(ex, "edge")}, {0.25})

    def test_a_motorway(self):
        ex = self.extras(11.0, "motorway", oneway=True, lanes=2)
        self.assertEqual({(w, n) for w, _, n in self.lines(ex, "lane")}, {(0.15, 4.0)}, "0.15/4/12")
        self.assertEqual(len(self.lines(ex, "lane")), 8)
        self.assertEqual({w for w, _, _ in self.lines(ex, "edge")}, {0.25})

    def test_a_town_street(self):
        got = self.lines(self.extras(urban=True), "centre")
        self.assertEqual(({w for w, _, _ in got}, len(got)), ({0.10}, 14), "3 / 6 in town too")


class BuswayStripeTest(unittest.TestCase):
    LINE = np.array([[0.0, 0, 0], [80.0, 0, 0]])

    def kinds(self, spec, country="NL", osm=None):
        return {lk.get("kind") for lk, _, _ in roads.extras(spec, self.LINE, 4.67, country=country, osm=osm)}

    def test_a_busway_is_edge_lined_where_a_style_lists_its_own_classes(self):
        us = markings.style("US")
        self.assertNotIn("busway", us.edge_classes)
        self.assertTrue(roads.paints_edge_line("busway", us))
        self.assertFalse(roads.paints_edge_line("tertiary", us))
        self.assertTrue(roads.paints_edge_line("busway", markings.style("NL")))

    def test_a_one_lane_busway_has_edge_lines_and_no_invented_dash(self):
        one = roads.Spec(7.0, "paved", False, "busway", True)
        for country in ("NL", "US"):
            kinds = self.kinds(one, country)
            self.assertIn("edge", kinds, country)
            self.assertNotIn("centre", kinds, country)
            self.assertNotIn("lane", kinds, country)
        town = self.kinds(roads.Spec(7.0, "paved", True, "busway", True))
        self.assertNotIn("lane", town, "the 7 m default is not a second lane")

    def test_a_two_way_busway_has_a_centre_line(self):
        kinds = self.kinds(roads.Spec(7.0, "paved", False, "busway", False))
        self.assertIn("centre", kinds)
        self.assertIn("edge", kinds)
        self.assertNotIn("lane", kinds)

    def test_mapped_lanes_are_dashed_and_a_bus_lane_on_a_road_is_solid(self):
        dashed = self.kinds(roads.Spec(7.0, "paved", False, "busway", True)._replace(lanes=2))
        self.assertIn("lane", dashed)
        self.assertNotIn("centre", dashed)
        sp = roads.Spec(10.0, "paved", False, "primary", True)._replace(lanes=2)
        drawn = [(lk.get("kind"), lk.get("dash", False)) for lk, _, _ in
                 roads.extras(sp, self.LINE, 4.67, country="NL", osm={"bus:lanes": "designated|no"})]
        self.assertIn(("lane", False), drawn, "the bus lane's boundary is solid")


class SwedenTest(unittest.TestCase):
    LINE = np.array([[0.0, 0, 0], [118, 0, 0]])     # (no dash ends right at its end)

    @staticmethod
    def lines(ex, kind):
        return [(round(float(w), 2), round(float(ln[0][1]), 2), round(float(np.hypot(*(ln[-1] - ln[0])[:2])), 1))
                for lk, w, ln in ex if lk.get("kind") == kind]

    def extras(self, width=9.0, cls="primary", urban=False, oneway=False, osm=None, kmh=None):
        sp = roads.Spec(width, "paved", urban, cls, oneway)._replace(kmh=kmh)
        return roads.extras(sp, self.LINE, 12.0, country="SE", osm=osm)

    def test_a_bus_lane_is_set_off_by_m6(self):
        # TSFS 2010:171 2 kap. 11 §: 3.0 m dashes, at least 0.20 m; VGU 2024 figure 12.2.1.3.6-1: 3.0 m gaps
        sp = roads.Spec(7.0, "paved", True, "secondary", True)._replace(lanes=2)
        lane = self.lines(roads.extras(sp, self.LINE, 12.0, country="SE", osm={"bus:lanes": "designated|no"}), "lane")
        self.assertEqual({(w, n) for w, _, n in lane}, {(0.2, 3.0)})
        self.assertEqual(len(lane), 20, "3 + 3 m over 118 m")
        plain = self.lines(roads.extras(sp, self.LINE, 12.0, country="SE", osm={"lanes": "2"}), "lane")
        self.assertTrue(plain)
        self.assertEqual({w for w, _, _ in plain}, {0.1}, "the ordinary lane line is not widened")

    def test_a_rural_road_has_broken_edge_lines(self):
        ex = self.extras()
        self.assertEqual({(w, n) for w, _, n in self.lines(ex, "edge")}, {(0.15, 1.0)}, "M2: 1 m dashes, 0.15 m")
        self.assertEqual(len(self.lines(ex, "edge")), 2 * 40, "1 + 2 m both sides")
        self.assertEqual({n for _, _, n in self.lines(ex, "centre")}, {3.0})
        self.assertEqual(len(self.lines(ex, "centre")), 10, "M1: 3 + 9 m")

    def test_a_town_road_is_1_to_1_and_narrower(self):
        got = self.lines(self.extras(urban=True), "centre")
        self.assertEqual({w for w, _, _ in got}, {0.10})
        self.assertEqual(len(got), 20)

    def test_a_motorway_edge_is_solid(self):
        self.assertEqual({(w, n) for w, _, n in self.lines(self.extras(14.0, "motorway", oneway=True), "edge")},
                         {(0.30, 118.0)})

    def test_no_overtaking_is_a_double_line_or_a_warning_line_on_a_narrow_road(self):
        osm = {"lanes:forward": "1", "lanes:backward": "1", "overtaking": "no"}
        self.assertEqual(sorted(self.lines(self.extras(osm=osm), "centre")), [(0.15, -0.15, 118.0), (0.15, 0.15, 118.0)])
        got = self.lines(self.extras(6.0, osm=osm), "centre")
        self.assertEqual(({n for _, _, n in got}, len(got)), ({9.0}, 10), "M3: 9 + 3 m")

    def test_a_2_plus_1_road_has_solid_lines_round_its_barrier(self):
        osm = {"lanes": "3", "lanes:forward": "2", "lanes:backward": "1"}
        ex = self.extras(11.0, osm=osm, kmh=100.0)
        centre = self.lines(ex, "centre")
        self.assertEqual({(w, n) for w, _, n in centre}, {(0.30, 118.0)}, "no centre line: the left edge lines")
        self.assertAlmostEqual(abs(centre[0][1] - centre[1][1]), 2 * markings.BARRIER_LINE_M, 1)
        self.assertEqual({(w, n) for w, _, n in self.lines(ex, "edge")}, {(0.20, 118.0)})
        self.assertEqual({n for _, _, n in self.lines(ex, "lane")}, {3.0})

    def test_a_2_plus_1_segments_lines_follow_each_way(self):
        class Feats:
            attrs = {}
            rules = {}
        sp = roads.Spec(11.0, "paved", False, "primary", False)._replace(kmh=100.0, lanes=3)
        a = {"lanes": "3", "lanes:forward": "2", "lanes:backward": "1"}
        b = {"lanes": "3", "lanes:forward": "1", "lanes:backward": "2"}
        parts = [(0.0, 0.5, "w1", a), (0.5, 1.0, "w2", b)]
        with mock.patch.object(roads, "lane_tag_parts", return_value=parts), \
                mock.patch.object(roads, "level_ranges", return_value=[]):
            ex = roads.way_lines(roads.extras(sp, self.LINE, 12.0, country="SE", osm=a), Feats, 0, sp, self.LINE, 12.0,
                                 False, "SE")
        mids = {round(float(ln[0][1]), 1) for lk, _, ln in ex if lk.get("kind") == "centre"}
        self.assertEqual(len(mids), 4, f"each way's two lines, on its own side of the middle: {mids}")


class HongKongTest(unittest.TestCase):
    """Hong Kong's lines (the Transport Department's manual, Volume 3 chapter 5): lane lines as Britain's, its own
    centre line, every line 100 mm."""
    LINE = np.array([[0.0, 0, 0], [118, 0, 0]])

    @staticmethod
    def lines(ex, kind):
        return collections.Counter((round(float(w), 2), round(float(np.hypot(*(ln[-1] - ln[0])[:2])), 1))
                                   for lk, w, ln in ex if lk.get("kind") == kind)

    def extras(self, width=9.0, cls="primary", urban=False, oneway=False, country="HK"):
        return roads.extras(roads.Spec(width, "paved", urban, cls, oneway), self.LINE, 114.2, left_hand=True,
                            country=country)

    def test_lane_lines_are_1_and_5_m_in_town_and_2_and_7_m_on_fast_roads(self):
        self.assertEqual(self.lines(self.extras(urban=True, oneway=True), "lane"), {(0.10, 1.0): 20}, "RM 1101")
        fast = self.lines(self.extras(14.0, "motorway", oneway=True), "lane")
        self.assertEqual(fast, {(0.10, 2.0): 13, (0.10, 1.0): 1}, "RM 1102: 2 + 7 m, the last dash cut at the end")
        self.assertEqual(self.lines(self.extras(11.0, "trunk", oneway=True), "lane"), fast)

    def test_the_centre_line_is_3_and_5_m_everywhere(self):
        for urban in (True, False):
            self.assertEqual(self.lines(self.extras(urban=urban), "centre"), {(0.10, 3.0): 15}, "RM 1103")

    def test_edge_lines_are_100_mm_on_a_motorway_too(self):
        for kw in (dict(), dict(width=14.0, cls="motorway", oneway=True)):
            self.assertEqual(self.lines(self.extras(**kw), "edge"), {(0.10, 118.0): 2}, "RM 1109")

    def test_britain_keeps_its_own(self):
        self.assertIs(markings.style("IE"), markings.style("GB"))
        self.assertEqual(self.lines(self.extras(urban=True, country="GB"), "centre"), {(0.10, 2.0): 20})
        self.assertEqual(self.lines(self.extras(14.0, "motorway", oneway=True, country="GB"), "edge"),
                         {(0.20, 118.0): 2})


class PolandTest(unittest.TestCase):
    LINE = np.array([[0.0, 0, 0], [118, 0, 0]])

    lines = staticmethod(SwedenTest.lines)

    def extras(self, width=7.0, cls="primary", urban=False, oneway=False, osm=None):
        sp = roads.Spec(width, "paved", urban, cls, oneway)
        return roads.extras(sp, self.LINE, 19.0, country="PL", osm=osm)

    def test_a_rural_road_is_p1a_with_a_0_12_m_edge_line(self):
        ex = self.extras()
        self.assertEqual({(w, n) for w, _, n in self.lines(ex, "centre")}, {(0.12, 4.0)}, "P-1a: 4 + 8 m")
        self.assertEqual(len(self.lines(ex, "centre")), 10)
        self.assertEqual({(w, n) for w, _, n in self.lines(ex, "edge")}, {(0.12, 118.0)}, "P-7d, solid")

    def test_a_town_road_is_p1b(self):
        got = self.lines(self.extras(urban=True), "centre")
        self.assertEqual({(w, n) for w, _, n in got}, {(0.12, 2.0)}, "P-1b: 2 + 4 m")
        self.assertEqual(len(got), 20)

    def test_a_motorway_has_a_0_24_m_edge_and_0_12_m_lane_lines(self):
        ex = self.extras(14.0, "motorway", oneway=True)
        self.assertEqual({(w, n) for w, _, n in self.lines(ex, "edge")}, {(0.24, 118.0)}, "P-7b")
        lanes = self.lines(self.extras(14.0, "motorway", oneway=True), "lane")
        self.assertEqual({(w, n) for w, _, n in lanes}, {(0.12, 4.0)})

    def test_a_dual_carriageway_has_the_p7b_edge_whatever_its_class(self):
        # (one carriageway of a divided expressway / primary: the divided-road classification, Spec.median)
        for cls in ("trunk", "primary"):
            sp = roads.Spec(7.0, "paved", False, cls, True, median=20.0)
            got = self.lines(roads.extras(sp, self.LINE, 19.0, country="PL"), "edge")
            self.assertEqual({(w, n) for w, _, n in got}, {(0.24, 118.0)}, cls)
        one_way = self.lines(self.extras(7.0, "primary", oneway=True), "edge")
        self.assertEqual({(w, n) for w, _, n in one_way}, {(0.12, 118.0)}, "a one-way street, not divided: P-7d")
        hk = roads.Spec(7.0, "paved", False, "trunk", True, median=20.0)
        got = self.lines(roads.extras(hk, self.LINE, 114.2, country="HK"), "edge")
        self.assertEqual({w for w, _, _ in got}, {markings.style("HK").edge}, "Hong Kong's own widths kept")

    def test_a_road_under_5_8_m_has_no_centre_line(self):
        self.assertEqual(self.lines(self.extras(5.7), "centre"), [])
        self.assertTrue(self.lines(self.extras(5.9), "centre"))

    def test_no_overtaking_is_two_solid_lines(self):
        # (P-4: two continuous 0.12 m lines at the style's double_gap)
        osm = {"lanes:forward": "1", "lanes:backward": "1", "overtaking": "no"}
        got = self.lines(self.extras(osm=osm), "centre")
        self.assertEqual(sorted(got), [(0.12, -0.12, 118.0), (0.12, 0.12, 118.0)])


class AiLanesTest(unittest.TestCase):
    def test_the_ai_drives_the_painted_lanes(self):
        import navgraph
        for sp in (roads.Spec(12.8, "paved", True, "tertiary", False), roads.Spec(13.2, "paved", False, "primary", False),
                   roads.Spec(11.0, "paved", False, "motorway", True, 2.5, 1)):
            self.assertAlmostEqual(navgraph.driving_width(sp), roads.lane_layout(sp)[0])


class GiveWayLineTest(unittest.TestCase):
    """M14, TSFS 2010:171 4 kap. 7 §: triangles 0.70 m high on a 0.50 m base, 0.50 m apart."""

    def arm(self, width=8.0, oneway=False, wide=5.0):
        spec = roads.Spec(width, "paved", True, "residential", oneway)
        return ("a", spec, np.array([[0.0, 0.0, 3.0], [0.0, 60.0, 3.0]]), wide)    # the road runs north from the junction

    def test_triangles_across_the_lanes_coming_in(self):
        teeth, gone = markings.give_way_lines([self.arm()], [])
        self.assertEqual(gone, set())
        self.assertEqual(len(teeth), 4, "3.5 m of lane: four teeth at 1 m")
        pts = np.concatenate(teeth)
        self.assertTrue((pts[:, 0] < 0).all(), "traffic heading south keeps to the west half")
        self.assertAlmostEqual(pts[:, 1].min(), 6.0, 3, "1 m back from the crossing road's edge")
        self.assertAlmostEqual(pts[:, 1].max(), 6.7, 3, "0.70 m high")
        self.assertAlmostEqual(np.ptp(teeth[0][:2, 0]), 0.5, 6, "on a 0.50 m base")
        self.assertAlmostEqual(teeth[0][2, 1], 6.7, 3, "pointing at the drivers")
        self.assertTrue(np.allclose(np.diff(sorted(t[:, 0].mean() for t in teeth)), 1.0), "0.50 m apart")
        self.assertTrue((pts[:, 2] == 3.0).all())

    def test_belgiums_points_are_070_apart(self):
        # (ministerieel besluit of 11 October 1976, art. 18.2: 0.70 m high, a 0.50 m base, the points 0.70 m apart)
        self.assertEqual(markings.teeth_gap("SE"), markings.M14_GAP)
        teeth, _ = markings.give_way_lines([self.arm()], [], gap=markings.teeth_gap("BE"))
        self.assertEqual(len(teeth), 5)
        self.assertTrue(np.allclose(np.diff(sorted(t[2, 0] for t in teeth)), 0.70))
        self.assertAlmostEqual(np.ptp(teeth[0][:2, 0]), 0.5, 6)

    def test_belgiums_stop_lines_are_where_drivers_must_stop(self):
        # (art. 18.1; a crosswalk's own stop line stands before every one: junctions.find)
        at = lambda y, w, **kw: {"a": np.array([-4.0, y, 3.0]), "b": np.array([4.0, y, 3.0]), "w": w, **kw}   # noqa: E731
        zebra, line = at(9.0, 3.0), at(12.0, 0.45, stop=True)
        teeth, cws = markings.belgian_lines([], [], [zebra, line])
        self.assertEqual((teeth, [cw is zebra for cw in cws]), ([], [True]), "priority to the right: no line")
        teeth, cws = markings.belgian_lines([], [self.arm() + ("stop",)], [zebra, line])
        self.assertEqual((teeth, len(cws)), ([], 2), "a STOP sign or traffic lights: the line stays")
        teeth, cws = markings.belgian_lines([self.arm()], [], [zebra, line])
        self.assertEqual((len(teeth), [cw is zebra for cw in cws]), (5, [True]), "giving way: triangles instead")
        self.assertEqual(len(markings.belgian_lines([], None, [zebra, line])[1]), 2, "signals not known: as it was")

    def test_belgiums_stop_lines_off_the_junctions_arms_stay_at_lights(self):
        # (a crossing with lights between two junctions; a junction on a road the map does not split there)
        at = lambda y: {"a": np.array([-4.0, y, 3.0]), "b": np.array([4.0, y, 3.0]), "w": 0.45, "stop": True}   # noqa: E731
        near, mid = at(12.0), at(80.0)
        arms = [self.arm()]         # (60 m long: its first half is this junction's)
        lights, sign = np.array([[0.0, 84.0]]), np.array([[0.0, 84.0, 1.0]])
        kept = lambda halts: [cw["a"][1] for cw in markings.belgian_lines([], [], [near, mid], arms=arms,   # noqa: E731
                                                                          halts=halts)[1]]
        self.assertEqual(kept(markings.halts(lights, None)), [80.0], "the arm's goes, the crossing with lights keeps its")
        self.assertEqual(kept(markings.halts(None, sign)), [80.0], "as with a mapped stop sign")
        self.assertEqual(kept(markings.halts(np.zeros((0, 2)), sign * [1, 1, 0])), [], "a give-way sign stops nobody")
        self.assertEqual(kept(np.array([[0.0, 10.0]])), [], "lights near an arm that has none itself: it goes")
        self.assertEqual(kept(np.array([[0.0, 110.0]])), [], "lights 30 m off are another crossing's")

    def test_left_hand_and_one_way(self):
        self.assertTrue((np.concatenate(markings.give_way_lines([self.arm()], [], True)[0])[:, 0] > 0).all())
        self.assertEqual(len(markings.give_way_lines([self.arm(oneway=True)], [])[0]), 7, "the whole width")

    def test_it_takes_the_place_of_a_stop_line_behind_a_crosswalk(self):
        at = lambda y, w, **kw: {"a": np.array([-4.0, y, 3.0]), "b": np.array([4.0, y, 3.0]), "w": w, **kw}
        teeth, gone = markings.give_way_lines([self.arm()], [at(9.0, 3.0), at(12.0, 0.45, stop=True)])
        self.assertEqual(gone, {1})
        self.assertGreaterEqual(np.concatenate(teeth)[:, 1].min(), 11.5)

    def test_a_stub_has_no_line(self):
        fid, spec, _, wide = self.arm()
        self.assertEqual(markings.give_way_lines([(fid, spec, np.array([[0.0, 0.0, 0.0], [0.0, 6.0, 0.0]]), wide)], [])[0], [])


class WaitLineTest(unittest.TestCase):
    """Germany's Wartelinie Z 341 where a 205 stands (VwV-StVO zu Zeichen 341 Rn. 1): a Breitstrich 0.50 m wide of
    0.50 m dashes 0.25 m apart (RMS 4.7.2), at the spot stop_lines stands a line."""

    def arm(self, width=8.0, oneway=False, wide=5.0, length=60.0):
        spec = roads.Spec(width, "paved", True, "residential", oneway)
        return ("a", spec, np.array([[0.0, 0.0, 3.0], [0.0, length, 3.0]]), wide)    # the road runs north from it

    def test_dashes_across_the_half_coming_in(self):
        dashes, cuts = markings.wait_lines([self.arm()], [])
        self.assertEqual(len(dashes), 5, "3.5 m of lane (0.2 m off the middle, 0.3 m off the edge): five dashes")
        for q in dashes:
            self.assertEqual(q.shape, (4, 3))
            self.assertAlmostEqual(np.ptp(q[:, 0]), 0.50, 6, msg="dashes 0.50 m long, across the lane")
            self.assertAlmostEqual(np.ptp(q[:, 1]), 0.50, 6, msg="a Breitstrich 0.50 m wide")
            self.assertTrue((q[:, 2] == 3.0).all())
        pts = np.concatenate(dashes)
        self.assertTrue((pts[:, 0] < 0).all(), "traffic heading south keeps to the west half")
        self.assertAlmostEqual(pts[:, 0].max(), -0.2, 6)
        self.assertAlmostEqual(pts[:, 0].min(), -3.7, 6)
        mids = sorted(float(q[:, 0].mean()) for q in dashes)
        self.assertTrue(np.allclose(np.diff(mids), 0.75), "0.25 m gaps")
        self.assertAlmostEqual(float(pts[:, 1].mean()), 6.0, 6, msg="1 m from the crossing road's edge (stop_lines')")
        self.assertEqual(list(cuts), ["a"])
        self.assertAlmostEqual(cuts["a"][0][2], 6.0, msg="the road's lines end at it")

    def test_whole_dashes_centred(self):
        dashes, _ = markings.wait_lines([self.arm(width=9.0)], [])
        pts = np.concatenate(dashes)
        self.assertEqual(len(dashes), 5, "4.0 m: five dashes (3.5 m), 0.25 m to spare each side")
        self.assertAlmostEqual(pts[:, 0].max(), -0.45, 6)
        self.assertAlmostEqual(pts[:, 0].min(), -3.95, 6)
        self.assertEqual(len(markings.wait_lines([self.arm(oneway=True)], [])[0]), 10, "a one-way: its whole width")

    def test_left_hand_mirror(self):
        right = np.concatenate(markings.wait_lines([self.arm()], [])[0])
        left = np.concatenate(markings.wait_lines([self.arm()], [], True)[0])
        self.assertTrue((left[:, 0] > 0).all(), "traffic heading south keeps to the east half")
        np.testing.assert_allclose(sorted(left[:, 0]), sorted(-right[:, 0]))

    def test_past_a_crossing(self):
        cw = {"a": np.array([-4.0, 9.0, 3.0]), "b": np.array([4.0, 9.0, 3.0]), "w": 3.0}
        dashes, cuts = markings.wait_lines([self.arm()], [cw])
        self.assertAlmostEqual(float(np.concatenate(dashes)[:, 1].mean()), 11.5, 6, msg="1 m past it (no car between)")
        self.assertAlmostEqual(cuts["a"][0][2], 11.5)

    def test_a_stub_gets_none(self):
        self.assertEqual(markings.wait_lines([self.arm(length=7.0)], []), ([], {}))


class StopLineWidthTest(unittest.TestCase):
    def test_germany_passes_its_haltlinie(self):
        spec = roads.Spec(8.0, "paved", True, "residential", False)
        arm = ("a", spec, np.array([[0.0, 0.0, 0.0], [0.0, 60.0, 0.0]]), 5.0, "stop")
        self.assertEqual(markings.stop_lines([arm], [])[0][0]["w"], markings.M13_W, "Sweden's M13 as it was")
        self.assertEqual(markings.stop_lines([arm], [], w=markings.Z294_W)[0][0]["w"], 0.50, "Z 294 (RMS 4.6)")


class M20Test(unittest.TestCase):
    def test_arrow_ends_at_its_tip_and_points_right_of_the_lane(self):
        polys = markings.m20((10.0, 20.0), (0.0, 1.0))       # heading north
        pts = np.concatenate(polys)
        self.assertAlmostEqual(pts[:, 1].max(), 20.0, 6, "its tip is the most forward")
        self.assertAlmostEqual(pts[:, 1].min(), 12.5, 6, "7.5 m long")
        tail = pts[pts[:, 1] < 13.0]
        tip = pts[np.argmax(pts[:, 1])]
        self.assertLess(tail[:, 0].mean(), tip[0], "the tail on the left: it turns right")
        self.assertAlmostEqual(np.ptp(tail[:, 0]), 0.30, 6, "0.30 m wide")


if __name__ == "__main__":
    unittest.main()


class GoreTest(unittest.TestCase):
    def test_an_exit_gets_chevrons_pointing_back_at_traffic(self):
        main = roads.Spec(11.0, "paved", False, "motorway", True, 2.5, 1)
        ramp = roads.Spec(6.0, "paved", False, "motorway", True, 2.5, 1, link=True)
        mpts = np.array([[0.0, 0, 0], [400, 0, 0]])
        # the ramp leaves the carriageway's centre line at x = 100 and drifts right (south) by 1 m every 10 m
        rx = np.arange(100.0, 401.0, 10.0)
        rpts = np.c_[rx, -(rx - 100) / 10.0, np.zeros(len(rx))]
        g = markings.gores([("m", main, mpts, 0.0), ("r", ramp, rpts, 0.0)])
        stripes = [l for k, _, l in g if k == "stripe"]
        self.assertTrue(any(k == "channel" for k, _, _ in g))
        self.assertGreater(len(stripes), 4)
        a, apex = stripes[0]
        self.assertLess(apex[0], a[0], "the point toward the traffic coming from the split")
        for l in stripes:
            self.assertTrue(np.all(l[:, 1] <= -(main.width / 2 - roads.edge_inset(main, -1)) + 1e-6),
                            "in the wedge, off the driving lanes")

    def test_a_belgian_gore_has_wide_close_chevrons_between_its_lines(self):
        x = np.arange(0.0, 601.0, 10.0)
        main = roads.Spec(16.8, "paved", False, "motorway", True, 2.5, 1, lanes=3)
        ramp = roads.Spec(6.0, "paved", False, "motorway", True, 2.5, 1, lanes=1, link=True)
        area = lambda p: 0.5 * float(np.sum(p[:, 0] * np.roll(p[:, 1], -1) - np.roll(p[:, 0], -1) * p[:, 1]))  # noqa: E731
        for slope, (w, gap) in ((0.1, (1.0, 2.0)), (0.3, (0.4, 0.6))):         # (a long gore, and one under 50 m)
            rows = [("m", main, np.c_[x, np.zeros((len(x), 2))], 0.0),
                    ("r", ramp, np.c_[x + 100, -slope * x, np.zeros(len(x))], 0.0)]
            g = markings.gores(rows, "BE")
            self.assertEqual({k for k, _, _ in g}, {"channel", "fill", "arm"})
            self.assertEqual([cw for k, cw, _ in g if k == "channel"], [0.30])
            arms = [p for k, _, p in g if k == "arm"]
            edge = -markings._paint_edge(main, -1)
            with self.subTest(slope=slope):
                self.assertGreater(len(arms), 20)
                for p in arms:
                    self.assertGreater(area(p), 0.0, "counterclockwise")
                    self.assertLessEqual(p[:, 1].max(), edge + 1e-6, "none over the carriageway's edge line")
                far = arms[1::2]        # (the arms from the carriageway's edge line)
                feet = np.array([p[p[:, 1] > p[:, 1].max() - 0.2][:, 0].mean() for p in far])
                np.testing.assert_allclose(np.diff(feet), (w + gap) * np.sqrt(2.0), rtol=0.06)
                p = far[len(far) // 2]
                long_ = max(np.hypot(*(p[i] - p[i - 1])[:2]) for i in range(4))
                self.assertAlmostEqual(area(p) / long_, w, delta=0.08 * w, msg="as wide as the circular says")
                apex, foot = p[:, 1].min(), p[:, 1].max()
                self.assertLess(p[p[:, 1] < apex + 0.2][:, 0].mean(), p[p[:, 1] > foot - 0.2][:, 0].mean(),
                                "the point toward the traffic")
        self.assertEqual([k for k, *_ in markings.gores(rows, "DE")], [k for k, *_ in markings.gores(rows)])

    def test_stripes_end_on_the_painted_edge_lines(self):
        # a one-way highway's shoulders differ (1 / 3 left / right), so its edge lines are not half the driving width
        # off the centre line: the stripes hung loose beside the carriageway's and the ramp had two lines side by side
        x = np.arange(0.0, 401.0, 10.0)
        main = roads.Spec(16.8, "paved", False, "motorway", True, 2.5, 1, lanes=3)
        ramp = roads.Spec(6.0, "paved", False, "motorway", True, 2.5, 1, lanes=1, link=True)

        def edges(spec, pts):
            return [np.asarray(ln)[:, :2] for lk, _w, ln in roads.extras(spec, pts, 4.8, country="BE")
                    if lk.get("kind") == "edge"]

        def off(line, p):
            return markings._nearest(np.c_[line, np.zeros(len(line))], np.asarray(p, float))[1]
        for hand in (1, -1):            # (the ramp on the right, and on the left)
            for turned in (False, True):        # (a line mapped against its direction of travel)
                mpts = np.c_[x, np.zeros((len(x), 2))]
                rpts = np.c_[x + 100, -hand * x / 10.0, np.zeros(len(x))]
                ms, rs = main, ramp
                if turned:
                    mpts, rpts, ms, rs = mpts[::-1], rpts[::-1], main._replace(dir=-1), ramp._replace(dir=-1)
                g = markings.gores([("m", ms, mpts, 0.0), ("r", rs, rpts, 0.0)])
                arms = [l for k, _, l in g if k == "stripe"]
                channel = next(l for k, _, l in g if k == "channel")
                self.assertGreater(len(arms), 4)
                with self.subTest(hand=hand, turned=turned):
                    for a, b in zip(arms[::2], arms[1::2]):
                        self.assertLess(min(off(e, a[0]) for e in edges(rs, rpts)), 0.05, "on the ramp's edge line")
                        if b[-1][0] < 400:
                            self.assertLess(min(off(e, b[-1]) for e in edges(ms, mpts)), 0.05, "on the carriageway's")
                    self.assertLess(max(min(off(e, p) for e in edges(rs, rpts)) for p in channel[1:-1]), 0.05,
                                    "one line along the ramp, not two")


class ArrowTest(unittest.TestCase):
    def test_turn_lanes_get_two_arrows_each_before_the_end(self):
        pts = np.array([[0.0, 0, 0], [100, 0, 0]])
        a = markings.arrows({"turn:lanes": "left|through|through;right"}, pts, False, 9.9, 3)
        self.assertEqual(len(a), 6)
        self.assertEqual(sorted({k for _, _, k in a}), ["left", "through"])
        lefts = sorted(round(float(c[0]), 1) for c, _, k in a if k == "left")
        self.assertEqual(lefts, [55.0, 88.0], "12 m and 45 m before the end")
        self.assertTrue(all(abs(float(c[1]) - 3.3) < 1e-6 for c, _, k in a if k == "left"), "the leftmost lane")
        self.assertEqual(markings.arrows({"turn:lanes": "through|through"}, pts, False, 6.6, 2), [], "no turn lane")

    def test_backward_lanes_point_back(self):
        pts = np.array([[0.0, 0, 0], [100, 0, 0]])
        a = markings.arrows({"turn:lanes:backward": "left|through", "lanes:forward": "1"}, pts, True, 9.9, 3)
        self.assertTrue(a and all(t[0] < 0 for _, t, _ in a), "travelling against the way")
        self.assertTrue(all(float(c[1]) > -1e-6 for c, _, _ in a), "on the way's left (driving on the right)")
        lt = [float(c[1]) for c, _, k in a if k == "left"]
        self.assertTrue(lt and all(abs(y) < 1e-6 for y in lt), "the left-turn lane next to the centre line")

    def test_quad_uv_is_one_cell(self):
        corners, uv = markings.arrow_quad(np.zeros(3), np.array([1.0, 0.0]), "right")
        self.assertAlmostEqual(float(corners[0][0]), 2.0)
        # the sheet's top row (the shape's V runs up from the bottom: 0.75 .. 1), the tip (corners 0, 1) at its top; the
        # bottom row is the game 0.40 sheet's "EXIT" (it showed upside down where straight arrows belong, 2026-10-29)
        self.assertEqual(uv.min(0).tolist(), [0.25, 0.75])
        self.assertEqual(uv.max(0).tolist(), [0.5, 1.0])
        self.assertEqual(uv[0][1], 1.0)


class UsStopLineDedupTest(unittest.TestCase):
    """BNE_NODE_MARKINGS on and off: the US post-pass leaves at most one stop line on an arm, at the shared station."""

    def test_mapped_and_junction_stop_lines_on_one_us_arm_collapse_to_one(self):
        import furniture
        import geodesy
        frame = geodesy.EnuFrame(33.8740, -117.7660, 0.0)
        roads_list = []
        for a, b, width, cls, fid in (((-100.0, 0.0), (0.0, 0.0), 8.6, "primary", "w"),
                                      ((0.0, 0.0), (100.0, 0.0), 8.6, "primary", "e"),
                                      ((0.0, -100.0), (0.0, 0.0), 7.2, "residential", "s")):
            pts = np.array([[a[0], a[1], 0.0], [b[0], b[1], 0.0]])
            la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
            roads_list.append((fid, roads.Spec(width, "paved", True, cls, False, 2.5, 0), pts, float(np.mean(lo))))
        fn = getattr(furniture, "us_align_stop_lines", None)
        self.assertIsNotNone(fn, "the US stop-line pass exists")
        arms = furniture._arms(roads_list)
        arms = next(v for v in arms.values() if len(v) == 3)
        arm = next(a for a in arms if a[0] == "s")
        pri = np.array([[0.0, -12.0, 1.0, 0.0, 0.0]])
        stations = furniture.us_stop_stations(roads_list, np.zeros((0, 2)), "US", pri, [])
        u = np.asarray(arm[2], float)[:2]
        p = np.asarray(arm[3], float)[:2]
        side = np.array([-u[1], u[0]])
        rows = []
        for along in (6.8, 12.0):          # junctions.find's line and BNE_NODE_MARKINGS' mapped line
            mid = p + u * along
            rows.append({"a": np.r_[mid + side * 1.5, 0.0], "b": np.r_[mid - side * 1.5, 0.0], "w": 0.45,
                         "stop": True})
        out, stats = fn(rows, roads_list, stations)
        lines = [c for c in out if c.get("stop")]
        self.assertEqual(len(lines), 1, "one stop line on the arm with BNE_NODE_MARKINGS on/off")
        self.assertEqual(stats["dropped"], 1)
        moved = 0.5 * (np.asarray(lines[0]["a"], float)[:2] + np.asarray(lines[0]["b"], float)[:2])
        self.assertAlmostEqual(float((moved - p) @ u), stations[furniture.us_stop_arm_key(arm)], delta=1e-6)
