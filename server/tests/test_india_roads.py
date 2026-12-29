"""India's road profile: IRC:35 markings, IRC:73 / IRC:86 widths, footpaths only on the main streets (indiaroads.py)."""
import os
os.environ.setdefault("BNE_REGIONAL_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "regional"))
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "server"), str(Path(__file__).parent)]
import calming
import countrybounds
import geodesy
import indiaroads
import markings
import roads
import roadwidth
from test_roads import features, rules

DELHI = (28.61, 77.21)          # (test_countrybounds: "IN" in the fixture's border data)
TOWN = lambda la, lo: np.ones(np.shape(la), bool)      # (road_specs' urban_fn: built-up everywhere)


def indian_features(lines, classes, at=DELHI, **kw):
    f = features(lines, classes, **kw)
    frame = geodesy.EnuFrame(*at)
    xy = np.concatenate([np.asarray(line)[:, :2] for line in lines])
    la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.)
    f.lonlat[:] = np.c_[lo, la]
    return f


class IndiaTest(unittest.TestCase):
    def setUp(self):
        if isinstance(countrybounds.bundled(), countrybounds.Absent):
            self.skipTest("no border data (BNE_REGIONAL_DIR)")
        self.assertEqual(countrybounds.bundled().at(*DELHI), "IN")
        on = patch.object(indiaroads, "ON", True)
        on.start()
        self.addCleanup(on.stop)


class MarkingsTest(unittest.TestCase):
    def test_irc_35_style(self):
        st = markings.style("IN")
        self.assertEqual(st.centre, "line_white", "IRC:35 4.6: white centre lines")
        self.assertEqual((st.w, st.w_urban, st.w_motorway), (0.10, 0.15, 0.15), "100 mm open country, 150 mm urban")
        self.assertEqual(st.centre_rural, (3.0, 6.0), "3 m mark + 6 m gap (4.6.1)")
        self.assertEqual(st.lane_rural, (3.0, 6.0), "traffic lane lines the same (4.6.2, 4.7.1)")
        self.assertEqual((st.edge, st.edge_motorway), (0.15, 0.20), "edge lines 150 mm, 200 mm on expressways (4.5.3)")
        self.assertEqual(st.min_centre_m, 5.5, "no centre line under 5.5 m (4.1.1)")
        self.assertIsNone(st.left_edge)
        self.assertFalse(st.double_centre_urban)
        self.assertEqual(st.wide_double, "line_yellow", "a four-lane undivided road's double centre line is yellow")
        self.assertIsNone(markings.style("PK").wide_double, "other countries: as before")

    def _centre_lines(self, spec, country, osm=None):
        pts = np.c_[np.linspace(0., 60., 7), np.zeros(7), np.zeros(7)]
        out = roads.extras(spec, pts, 77.2, False, country, osm)
        return [(look["m"], width, line) for look, width, line in out if look.get("kind") == "centre"]

    def test_four_lane_undivided_gets_a_double_yellow_centre(self):
        wide = roads.Spec(14.0, "paved", True, "primary", False, lanes=4)
        got = self._centre_lines(wide, "IN")
        self.assertEqual([m for m, _, _ in got], ["line_yellow", "line_yellow"])
        ys = sorted(float(line[0, 1]) for _, _, line in got)
        self.assertAlmostEqual(ys[1] - ys[0], markings.style("IN").double_gap + 0.15, places=6, msg="150 mm lines in town")
        self.assertEqual([m for m, _, _ in self._centre_lines(wide, "PK")], ["line_white"],
                         "the fallback style: one solid white line")

    def test_two_lane_road_keeps_a_broken_white_line(self):
        two = roads.Spec(7.0, "paved", False, "primary", False)
        got = self._centre_lines(two, "IN")
        self.assertTrue(got and all(m == "line_white" for m, _, _ in got))
        self.assertEqual({width for _, width, _ in got}, {0.10}, "100 mm in open country")
        self.assertGreater(len(got), 3, "broken: 3 m dashes along 60 m")
        narrow = roads.Spec(5.0, "paved", False, "tertiary", False)
        self.assertEqual(self._centre_lines(narrow, "IN"), [], "under 5.5 m: no centre line")

    def test_mapped_lanes_double_is_yellow_too(self):
        wide = roads.Spec(14.0, "paved", True, "primary", False, lanes=4)
        got = self._centre_lines(wide, "IN", {"lanes": 4, "overtaking": "no"})
        self.assertEqual([m for m, _, _ in got], ["line_yellow", "line_yellow"])


class SpecsTest(IndiaTest):
    def test_rural_widths_from_irc_73(self):
        f = indian_features([[(0, 0), (200, 0)]] * 4, ["primary", "tertiary", "unclassified", "residential"])
        ss = roads.road_specs(f)
        self.assertEqual([s.width - 2 * roads.edge_margin(s) for s in ss], [7.0, 5.5, 3.75, 3.75],
                         "IRC's carriageways are what lane_layout leaves after the edge strips")
        self.assertEqual(roads.lane_layout(ss[0]), (7.0, 2), "the AI drives two 3.5 m lanes")
        self.assertEqual(roads.lane_layout(ss[1]), (5.5, 1), "IRC:73's intermediate lane: one wide lane")
        self.assertEqual([s.width for s in ss], [9.0, 5.5, 3.75, 5.75])

    def test_mapped_width_and_lanes_win(self):
        f = indian_features([[(0, 0), (200, 0)]] * 3, ["tertiary"] * 3, widths=[(0, 7.2)])
        f.attrs["osm_lanes"] = np.array([None, 3, None], object)
        ss = roads.road_specs(f)
        self.assertAlmostEqual(ss[0].width, 7.2, places=4)
        self.assertNotEqual(ss[1].width, 5.5, "a mapped lane count keeps the kernel's width")
        self.assertEqual(ss[2].width, 5.5)

    def test_minor_streets_have_no_footpath_unless_mapped(self):
        f = indian_features([[(0, 0), (200, 0)]] * 4, ["residential", "unclassified", "residential", "primary"])
        f.attrs["osm_sidewalk"] = np.array(["", "", "both", ""], object)
        ss = roads.road_specs(f)
        self.assertEqual(ss[0].sides, ())
        self.assertEqual(ss[1].sides, ())
        self.assertEqual(tuple(ss[2].sides), (1, -1), "the map's sidewalk tag stays")
        self.assertIsNone(ss[3].sides, "a primary keeps the class and land-cover rule")
        town = ss[0]._replace(urban=True)
        self.assertFalse(roads.has_sidewalks(town), "no raised footpath along a town's residential street")
        self.assertTrue(roads.has_sidewalks(ss[2]._replace(urban=True)))

    def test_footpaths_are_1_8_m(self):
        f = indian_features([[(0, 0), (200, 0)]] * 2, ["primary", "secondary"])
        ss = roads.road_specs(f)
        self.assertEqual([s.walk for s in ss], [1.8, 1.8])
        measured = roads.road_specs(f, widths=lambda fid, ll: (9.0, 2.2))
        self.assertEqual(measured[0].walk, 2.2, "a width measured between the buildings is not replaced")

    def test_outside_india_unchanged(self):
        f = indian_features([[(0, 0), (200, 0)]] * 2, ["tertiary", "residential"], at=(39.2834, -76.5934))
        ss = roads.road_specs(f)
        self.assertNotEqual(ss[0].width, 5.5)
        self.assertIsNone(ss[1].sides)

    def test_off_is_the_stock_result(self):
        f = indian_features([[(0, 0), (200, 0)]] * 2, ["tertiary", "residential"])
        with patch.object(indiaroads, "ON", False):
            off = roads.road_specs(f)
        on = roads.road_specs(f)
        self.assertNotEqual(off[0].width, 5.5)
        self.assertIsNone(off[1].sides)
        self.assertEqual(on[0].width, 5.5)
        self.assertEqual(on[1].sides, ())

    def test_town_streets_from_irc_86(self):
        f = indian_features([[(0, 0), (200, 0)]] * 4, ["residential", "unclassified", "living_street", "service"])
        ss = roads.road_specs(f, TOWN)
        self.assertTrue(all(s.urban for s in ss))
        self.assertEqual([s.width for s in ss], [5.5, 5.5, 4.5, 4.0], "IRC:86's local street; service the stock 4 m")
        self.assertTrue(all(roads.assumed_parking(s) == 0.0 for s in ss[:3]), "no parking lanes in a 5.5 m street")
        walled = roads.road_specs(f, TOWN, widths=lambda fid, ll: (4.2, 1.8))
        self.assertAlmostEqual(walled[0].width, 6.8, places=6, msg="walled, no footpath: wall to wall less the strips")
        open_land = roads.road_specs(f, TOWN, widths=lambda fid, ll: None)
        self.assertEqual([s.width for s in open_land], [5.5, 5.5, 4.5, 4.0], "nothing measured: not widened again")

    def test_one_way_town_streets(self):
        f = indian_features([[(0, 0), (200, 0)]] * 3, ["residential", "unclassified", "living_street"])
        f.rules["oneway"] = rules([(i, 1.0) for i in range(3)], "float")
        ss = roads.road_specs(f, TOWN)
        self.assertTrue(all(s.oneway and s.urban for s in ss))
        self.assertEqual([s.width for s in ss], [4.5, 4.5, 4.0])

    def test_town_street_mapped_width_and_lanes_win(self):
        f = indian_features([[(0, 0), (200, 0)]] * 4, ["residential"] * 4, widths=[(0, 8.2)])
        f.attrs["osm_lanes"] = np.array(["", 2, "", ""], object)
        f.attrs["osm_width"] = np.array(["", "", "6.4", ""], object)
        ss = roads.road_specs(f, TOWN)
        self.assertAlmostEqual(ss[0].width, 8.2, places=4, msg="the width rule")
        self.assertNotEqual(ss[1].width, 5.5, "a mapped lane count keeps the kernel's width")
        self.assertAlmostEqual(ss[2].width, 6.4, places=4, msg="OpenStreetMap's width")
        self.assertEqual(ss[3].width, 5.5)

    def test_town_streets_outside_india_and_off_unchanged(self):
        cls = ["residential", "unclassified", "living_street"]
        lines = [[(0, 0), (200, 0)]] * 3
        stock = roads.road_specs(indian_features(lines, cls, at=(39.2834, -76.5934)), TOWN)
        self.assertTrue(all(s.urban for s in stock))
        self.assertTrue(all(s.width > 5.5 for s in stock), [s.width for s in stock])
        f = indian_features(lines, cls)
        with patch.object(indiaroads, "ON", False):
            off = roads.road_specs(f, TOWN)
        self.assertTrue(all(s.width > 5.5 for s in off), [s.width for s in off])
        self.assertEqual([s.width for s in roads.road_specs(f, TOWN)], [5.5, 5.5, 4.5])

    def test_rural_one_way_keeps_the_stock_width(self):
        f = indian_features([[(0, 0), (200, 0)]], ["residential"])
        f.rules["oneway"] = rules([(0, 1.0)], "float")
        on = roads.road_specs(f)
        with patch.object(indiaroads, "ON", False):
            off = roads.road_specs(f)
        self.assertFalse(on[0].urban)
        self.assertEqual(on[0].width, off[0].width, "IRC:73's carriageways are two-way roads'")

    def test_links_keep_the_ramp_width(self):
        f = indian_features([[(0, 0), (200, 0)]] * 2, ["primary", "primary"], subclasses=[(1, "link")])
        ss = roads.road_specs(f)
        self.assertEqual(ss[0].width, 9.0)
        self.assertTrue(ss[1].link)
        self.assertNotEqual(ss[1].width, 9.0, "a slip road is one lane and its shoulders, not a two-lane highway")

    def test_trunk_roads_keep_their_two_default_lanes(self):
        f = indian_features([[(0, 0), (200, 0)]], ["trunk"])
        on = roads.road_specs(f)
        with patch.object(indiaroads, "ON", False):
            off = roads.road_specs(f)
        self.assertEqual(on[0].lanes, 2)
        self.assertEqual(on[0].width, off[0].width, "a national highway: the kernel's two lanes, not IRC:73's 7.0 m")

    def test_dual_carriageway_lanes_1_keeps_the_maps_count(self):
        """No count from the twin carriageway: another cell's copy of the road may lack the twin."""
        f = indian_features([[(0, 0), (200, 0)], [(200, 12), (0, 12)]], ["trunk", "trunk"])
        f.rules["oneway"] = rules([(0, 1.0), (1, 1.0)], "float")
        f.attrs["osm_lanes"] = np.array([1, 2], object)
        on = roads.road_specs(f)
        with patch.object(indiaroads, "ON", False):
            off = roads.road_specs(f)
        self.assertEqual([s.lanes for s in on], [1, 2])
        self.assertEqual([s.width for s in on], [s.width for s in off])

    def test_version_in_the_spec_key(self):
        with patch.object(indiaroads, "ON", True):
            self.assertIn(indiaroads.VERSION, roads._street_spec_key(None, None, False))
        with patch.object(indiaroads, "ON", False):
            self.assertNotIn(indiaroads.VERSION, roads._street_spec_key(None, None, False))

    def test_the_switch_is_in_the_facts_and_plans_keys(self):
        """The level ranges and plans hold India's deck widths and not VERSION: BNE_IN_ROADS is in their key's switches."""
        import revisit
        got = []
        for v in ("on", "off"):
            with patch.dict(os.environ, {"BNE_IN_ROADS": v}):
                revisit._switches.clear()
                got.append([revisit.format_marker(k, 1) for k in ("cellfacts", "plans")])
        revisit._switches.clear()
        self.assertNotEqual(got[0][0], got[1][0])
        self.assertNotEqual(got[0][1], got[1][1])

    def test_version_change_misses_the_stored_facts(self):
        """CONTRIBUTING: the cache filled, the input changed, the old result not served: the specs' facts key moves
        with VERSION (a stored cellfacts entry made with an older rule is not read)."""
        f = indian_features([[(0, 0), (200, 0)]], ["residential"])
        e1 = roads._specs_facts_extra(f, None, False)
        with patch.object(indiaroads, "VERSION", indiaroads.VERSION + "-next"):
            e2 = roads._specs_facts_extra(f, None, False)
        with patch.object(indiaroads, "ON", False):
            e3 = roads._specs_facts_extra(f, None, False)
        self.assertIn(indiaroads.VERSION, e1)
        self.assertNotEqual(e1, e2)
        self.assertNotIn(indiaroads.VERSION, e3)
        memo = f.__dict__.setdefault("_road_specs", {})
        roads.road_specs(f)
        self.assertTrue(memo, "the specs remembered on the layer")
        with patch.object(indiaroads, "VERSION", indiaroads.VERSION + "-next"):
            self.assertNotIn(roads._street_spec_key(None, None, False), memo, "a new VERSION: made again")

    def test_borders_missing_then_there(self):
        """Two asks of one layer without the borders: both a fault, nothing remembered or stored as India's; with the
        borders the same layer is Indian."""
        import revisit
        f = indian_features([[(0, 0), (200, 0)]], ["residential"])
        stored = []
        with patch.object(countrybounds, "bundled", lambda: countrybounds._ABSENT), \
                patch.object(roads, "_facts_store", lambda *a, **k: stored.append(a)):
            for _ in range(2):
                n0 = revisit.faults()
                self.assertFalse(indiaroads.indian_features(f).any())
                self.assertEqual(revisit.faults(), n0 + 1)
                n0 = revisit.faults()
                self.assertIsNone(roads.road_specs(f)[0].sides)
                self.assertGreater(revisit.faults(), n0)
        self.assertEqual(stored, [])
        self.assertNotIn(roads._street_spec_key(None, None, False), f.__dict__.get("_road_specs", {}))
        self.assertTrue(indiaroads.indian_features(f).all())
        self.assertEqual(roads.road_specs(f)[0].sides, ())

    def test_without_the_borders_nothing_is_kept(self):
        """countrybounds Absent (offline, a first start): the features in BOX are a revisit fault, so the stock result
        made then is not stored as India's; none counts as Indian."""
        import revisit
        f = indian_features([[(0, 0), (200, 0)]], ["residential"])
        with patch.object(countrybounds, "bundled", lambda: countrybounds._ABSENT):
            n0 = revisit.faults()
            self.assertFalse(indiaroads.indian_features(f).any())
            self.assertEqual(revisit.faults(), n0 + 1)
        f = indian_features([[(0, 0), (200, 0)]], ["residential"], at=(39.2834, -76.5934))
        with patch.object(countrybounds, "bundled", lambda: countrybounds._ABSENT):
            n0 = revisit.faults()
            self.assertFalse(indiaroads.indian_features(f).any())
            self.assertEqual(revisit.faults(), n0, "outside BOX the borders are not asked")


class DecksTest(IndiaTest):
    """Decks and tunnels as wide as the road they lie in (indiaroads.deck_specs, roads._india_structure_widths)."""
    CLASSES = ["primary", "tertiary", "unclassified", "residential"]

    def layer(self, flag, whole=False, at=DELHI, **kw):
        """A road of each class with a bridge or tunnel: from 0.4 to 0.6 of it, or (whole) along all of it."""
        lines = [[(0, 300 * k), (500, 300 * k)] for k in range(4)]
        span = () if whole else (0.4, 0.6)
        f = indian_features(lines, self.CLASSES, at=at, flags=[(i, flag, *span) for i in range(4)], **kw)
        return f

    def specs(self, f, flag):
        return (roads.bridge_specs if flag == "is_bridge" else roads.tunnel_specs)(f)

    def test_a_range_inside_a_road(self):
        for flag in ("is_bridge", "is_tunnel"):
            f = self.layer(flag)
            ground, deck = roads.road_specs(f), self.specs(f, flag)
            self.assertEqual([s.width for s in ground], [9.0, 5.5, 3.75, 5.75])
            self.assertEqual([(s.width, s.lanes) for s in deck], [(s.width, s.lanes) for s in ground], flag)
            sk, sw = roads._structure_widths(f, range(4))
            self.assertEqual((sk.tolist(), sw.tolist()), ([2] * 4, [s.width for s in ground]), flag)

    def test_a_whole_feature(self):
        road = roads.road_specs(indian_features([[(0, 0), (500, 0)]] * 4, self.CLASSES))
        for flag in ("is_bridge", "is_tunnel"):
            f = self.layer(flag, whole=True)
            self.assertEqual(roads.road_specs(f), [None] * 4, "no ground spec")
            self.assertEqual([(s.width, s.lanes) for s in self.specs(f, flag)], [(s.width, s.lanes) for s in road], flag)
            self.assertEqual(roads._structure_widths(f, range(4))[1].tolist(), [s.width for s in road], flag)

    def test_mapped_lanes_and_width_win(self):
        for whole in (False, True):
            f = self.layer("is_bridge", whole, widths=[(1, 7.2)])
            f.attrs["osm_lanes"] = np.array([3, None, None, None], object)
            on = self.specs(f, "is_bridge")
            with patch.object(indiaroads, "ON", False):
                g = self.layer("is_bridge", whole, widths=[(1, 7.2)])
                g.attrs["osm_lanes"] = np.array([3, None, None, None], object)
                off = self.specs(g, "is_bridge")
            self.assertEqual(on[:2], off[:2])
            self.assertEqual(on[2].width, 3.75)

    def test_outside_india_and_off_unchanged(self):
        def made(at):
            out = []
            for flag in ("is_bridge", "is_tunnel"):
                for whole in (False, True):
                    f = self.layer(flag, whole, at=at)
                    out.append((self.specs(f, flag), [a.tolist() for a in roads._structure_widths(f, range(4))]))
            return out
        baltimore = (39.2834, -76.5934)
        on = made(baltimore)
        with patch.object(indiaroads, "ON", False):
            self.assertEqual(on, made(baltimore))
            self.assertEqual([s.width for s in made(DELHI)[0][0]], [s.width for s in on[0][0]], "off: the stock decks")
        self.assertNotEqual(on[0][1], made(DELHI)[0][1])


class FakeWidths:
    """roadwidth.RoadWidths' shape for the tests: get (carriageway, footpath), cap (nearer wall's room, wall to wall)."""
    def __init__(self, measured=None, clearance=None):
        self.measured, self.clearance = measured, clearance

    def get(self, fid, lonlat):
        return self.measured

    def cap(self, fid, lonlat):
        return self.clearance

    def frontage(self, lonlat, width):
        return None


class WalledStreetTest(IndiaTest):
    def test_gali_without_footpath_is_paved_wall_to_wall(self):
        f = indian_features([[(0, 0), (200, 0)]] * 3, ["residential", "residential", "primary"])
        f.attrs["osm_sidewalk"] = np.array(["", "both", ""], object)
        ss = roads.road_specs(f, TOWN, widths=lambda fid, ll: (4.2, 1.8))       # 7.8 m between the walls
        self.assertAlmostEqual(ss[0].width, 7.8 - 2 * indiaroads.WALL_MARGIN_M, places=6)
        self.assertEqual(ss[0].sides, ())
        self.assertEqual(ss[1].width, 4.2, "a mapped footpath: roadwidth's split stands")
        self.assertEqual(ss[1].walk, 1.8)
        with patch.object(indiaroads, "ON", False):
            stock = roads.road_specs(f, TOWN, widths=lambda fid, ll: (4.2, 1.8))
        self.assertEqual(ss[2].width, stock[2].width, "a main street with footpaths: as the stock measurement")

    def test_measured_split_stands_outside_india_and_off(self):
        f = indian_features([[(0, 0), (200, 0)]], ["residential"], at=(39.2834, -76.5934))
        self.assertEqual(roads.road_specs(f, TOWN, widths=lambda fid, ll: (4.2, 1.8))[0].width, 4.2)
        f = indian_features([[(0, 0), (200, 0)]], ["residential"])
        with patch.object(indiaroads, "ON", False):
            self.assertEqual(roads.road_specs(f, TOWN, widths=lambda fid, ll: (4.2, 1.8))[0].width, 4.2)

    def test_a_main_road_without_sidewalks_is_not_a_gali(self):
        f = indian_features([[(0, 0), (200, 0)]], ["primary"])
        f.attrs["osm_sidewalk"] = np.array(["no"], object)
        got = roads.road_specs(f, TOWN, widths=lambda fid, ll: (11.0, 2.0))
        self.assertEqual((got[0].sides, got[0].width), ((), 11.0), "as measured, not capped at GALI_MAX_M")

    def test_wide_compound_walls_do_not_make_a_sheet(self):
        """Compound walls 15 m apart: a lane with earth verges (GALI_MAX_M), not a 14 m sheet of asphalt."""
        f = indian_features([[(0, 0), (200, 0)]], ["residential"])
        ss = roads.road_specs(f, TOWN, widths=lambda fid, ll: roadwidth.split(15.0))
        self.assertEqual(ss[0].width, indiaroads.GALI_MAX_M)
        self.assertEqual(ss[0].sides, ())
        sp = roads.Spec(5.5, "paved", True, "residential", False, sides=())
        got = indiaroads.measured_width(f, 0, sp, roadwidth.split(7.8))
        self.assertAlmostEqual(got[0], 6.8, places=6, msg="walls 7.8 m apart: wall to wall less the strips")
        self.assertEqual(got[1], roadwidth.split(7.8)[1])

    def test_one_sided_walls_keep_the_stock_floors(self):
        """The nearer wall's cap (roads._wall_capped) is the stock rule in India too: a two-way street keeps two lanes
        where the far side is open or unknown (the one-lane galis come from the wall-to-wall measurement)."""
        f = indian_features([[(0, 0), (200, 0)]], ["residential"])
        fw = FakeWidths(measured=None, clearance=(4.4, None))         # houses 2.2 m off the line on one side only
        on = roads.road_specs(f, TOWN, widths=fw.get)
        with patch.object(indiaroads, "ON", False):
            off = roads.road_specs(f, TOWN, widths=fw.get)
        self.assertEqual(on[0].width, off[0].width)
        self.assertGreaterEqual(on[0].width, roads.CAP_TWO_WAY_M)
        far = roads.road_specs(f, TOWN, widths=FakeWidths(clearance=(30.0, None)).get)
        self.assertEqual(far[0].width, 5.5, "walls far off: the IRC:86 default stands")


class CalmingTest(unittest.TestCase):
    def test_indian_humps_are_10_cm(self):
        self.assertAlmostEqual(calming.KINDS["hump"][0] * calming.TALL["IN"], 0.10, places=9)


class SwitchTest(unittest.TestCase):
    def test_off_takes_markings_and_humps_away_too(self):
        """BNE_IN_ROADS=off (read at process start): India's marking style and hump height are the stock ones."""
        code = ("import calming, indiaroads, markings; print(indiaroads.ON, markings.style('IN') == markings.style('PK'), "
                "calming.profile_of({'traffic_calming': 'hump'}, 'IN', 0.)[0] == calming.KINDS['hump'][0])")
        for flag, want in (("off", "False True True"), ("on", "True False False")):
            got = subprocess.run([sys.executable, "-B", "-c", code], cwd=str(ROOT / "server"), capture_output=True,
                                 text=True, env=dict(os.environ, BNE_IN_ROADS=flag))
            self.assertEqual(got.stdout.strip(), want, got.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
