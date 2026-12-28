"""Buildings kept off the drawn carriageways (buildings.road_clearance, earthfast 243 bldclear) and a town street's
carriageway kept clear of the walls along it (roads._wall_capped, roadwidth.clearance_row): the user's "houses
blocking the road", GitHub #523 #543 #1184 #433 #74."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import buildings as bld  # noqa: E402
import fast  # noqa: E402
import geodesy  # noqa: E402
import roads  # noqa: E402
import roadwidth  # noqa: E402
from test_buildings import Feats  # noqa: E402
from test_roads import features  # noqa: E402

FRAME = geodesy.EnuFrame(39.2834, -76.5934, 0.0)


def flat(la, lo):
    return np.zeros(np.shape(la))


def ll(x, y, w, d):
    e = np.array([x, x + w, x + w, x, x], np.float64)
    n = np.array([y, y, y + d, y + d, y], np.float64)
    la, lo, _ = FRAME.enu_to_geodetic(e, n, 0.0)
    return np.stack([lo, la], 1)


def street(half=4.0, y=100.0):
    """An 8 m street along y (tile-relative, tile (0, 0)), as carriageway_segments gives it."""
    return np.array([[-100.0, y, 400.0, y]]), np.array([half])


def items_of(rings, cw, ml=None, heights=None, classes=None, roofs=None, decks=None, ground=flat, levels=None,
             stations=None, min_heights=None, roads_xy=None):
    n = len(rings)
    attrs = {"class": classes or ["house"] * n, "height": heights or [7.0] * n, "roof_shape": roofs or ["flat"] * n}
    if ml is not None:
        attrs["src_dataset"] = ["Microsoft ML Buildings" if m else "OpenStreetMap" for m in ml]
    if levels is not None:
        attrs["level"] = levels
    if min_heights is not None:
        attrs["min_height"] = min_heights
    f = Feats([f"b{i}" for i in range(n)], rings, **attrs)
    stats = {}
    out = bld.tile_buildings(FRAME, 0, 0, 256, 256, [f], ground, carriageways=cw, clear_stats=stats,
                             decks=decks, stations=stations, roads_xy=roads_xy)
    return out, stats


def line(*pts):
    e, n = np.array(pts, np.float64).T
    la, lo, _ = FRAME.enu_to_geodetic(e, n, 0.0)
    return np.stack([lo, la], 1)


def stations_of(tracks=(), marks=(), track_classes=None, mark_classes=None):
    """bld.station_marks over a roads layer of railway tracks (polylines, tile metres) and an infrastructure layer of
    transit features (rings), as the cells give them."""
    rl = Feats([f"r{i}" for i in range(len(tracks))] or ["none"], [line(*t) for t in tracks] or [line((0, 0), (1, 0))],
               subtype=["rail"] * len(tracks) or ["road"], **{"class": track_classes or ["subway"] * len(tracks)
                                                             or ["residential"]})
    il = Feats([f"m{i}" for i in range(len(marks))] or ["none"], list(marks) or [ll(0, 0, 1, 1)],
               **{"class": mark_classes or ["platform"] * len(marks) or ["kerb"]})
    return bld.station_marks(FRAME, [rl], [il], 0, 0)


LENOX = ll(20, 10, 137, 197)        # (Lenox MARTA's outline: 137 x 197 m over the junction, the street through it)
LENOX_TRACK = ((80, -40), (80, 260))      # (the North Line through it, under the streets)
LENOX_PLATFORM = ll(75, 130, 10, 60)
# (the public streets round it, as road_lines gives them: on the real tile none runs inside the outline (road_through 0
# m); the carriageway the cut can't clear is the station's own drive, a service road road_lines doesn't take)
LENOX_STREETS = [np.array([[-100.0, -30.0], [400.0, -30.0]]), np.array([[-10.0, -100.0], [-10.0, 400.0]])]


def depth(items, cw):
    specs = [s for s, _a, _b in items if bld._clearable(s)]
    if not specs:
        return -np.inf
    rings = [np.asarray(bld.drawn_ring(s), np.float64)[:, :2] for s in specs]
    off = np.r_[0, np.cumsum([len(r) for r in rings])].astype(np.int64)
    return float(np.max(fast._ef.footprint_road_overlap(np.concatenate(rings), off, cw[0], cw[1], 0.5)[1]))


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 243, "earthfast 243")
class RoadClearanceTest(unittest.TestCase):
    def test_a_wall_over_the_edge_is_cut_to_it(self):
        cw = street()
        out, stats = items_of([ll(20, 102, 12, 10)], cw)          # 2 m into the 8 m street's lanes
        self.assertEqual(len(out), 1)
        self.assertEqual(stats, {"osm_trimmed": 1})
        self.assertGreaterEqual(out[0][0].ring[:, 1].min(), 104.0 + bld.ROAD_CLEAR_MARGIN_M - 1e-6)
        self.assertEqual(len(out[0][0].gring), len(out[0][0].ring))
        self.assertLessEqual(depth(out, cw), 0.0)

    def test_a_pitched_roofs_box_stays_a_box(self):
        cw = street()
        out, _ = items_of([ll(20, 103, 12, 9)], cw, roofs=["gabled"])
        spec = out[0][0]
        self.assertNotEqual(spec.roof, "flat")
        self.assertEqual(len(bld.drawn_ring(spec)), 4)
        self.assertLessEqual(depth(out, cw), 0.0)

    def test_clear_and_slight_overlaps_are_left(self):
        cw = street()
        out, stats = items_of([ll(20, 105, 12, 10), ll(60, 103.9, 12, 10)], cw)     # clear; 0.1 m in (TOL)
        self.assertEqual(stats, {})
        self.assertAlmostEqual(abs(bld._area2(out[1][0].ring)) / 2, 120.0, delta=0.01)

    def test_a_machine_learned_footprint_deep_in_the_lanes_is_left_out(self):
        cw = street()
        out, stats = items_of([ll(20, 98, 12, 10), ll(60, 103.5, 12, 10)], cw, ml=[True, True])
        self.assertEqual(stats.get("ml_dropped"), 1, stats)
        self.assertEqual(stats.get("ml_trimmed"), 1, stats)          # (0.5 m in: its outline's slop, cut)
        self.assertEqual(len(out), 1)

    def test_a_tall_mapped_building_the_road_runs_through_is_a_passage(self):
        cw = street()
        out, stats = items_of([ll(20, 80, 20, 40)], cw, heights=[15.0])
        self.assertEqual(stats, {"osm_passage": 1})
        over = [s for s, _a, _b in out if s.min_h > 0.5]
        ground = [s for s, _a, _b in out if s.min_h <= 0.5]
        self.assertEqual(len(over), 1, "the whole of it over the road")
        self.assertAlmostEqual(over[0].min_h, bld.ROAD_CLEAR_PASSAGE_H)
        self.assertAlmostEqual(over[0].min_h + over[0].height, 15.0, delta=0.01)
        self.assertEqual(len(ground), 2, "a piece either side")
        self.assertTrue(all(abs(s.height - bld.ROAD_CLEAR_PASSAGE_H) < 1e-9 for s in ground))
        self.assertLessEqual(depth(out, cw), 0.0)
        # its pieces' tops meet the part over the road
        under = [bld.base_z(s, a, b) + s.min_h for s, a, b in out if s.min_h > 0.5][0]
        for s, a, b in out:
            if s.min_h <= 0.5:
                self.assertAlmostEqual(bld.base_z(s, a, b) + s.height, under, places=6)

    def test_a_station_complex_outline_the_road_runs_through_is_left_out(self):
        """Lenox MARTA station, Atlanta: building=train_station drawn 137 x 197 m over the open junction, the North
        Line's tracks and the platform inside it (2026-11-21), its drive's carriageway through it and the public streets
        round it (as the real tile has them: road_tile_items passes roads_xy)."""
        cw = street()
        st = stations_of([LENOX_TRACK], [LENOX_PLATFORM])
        for given in ("marks", "a call"):
            with self.subTest(given), mock.patch.object(bld, "ROAD_CLEAR_STATION_ON", True):
                out, stats = items_of([LENOX], cw, heights=[15.0], classes=["train_station"], roads_xy=LENOX_STREETS,
                                      stations=st if given == "marks" else (lambda: st))
                self.assertEqual(stats, {"osm_station_dropped": 1})
                self.assertEqual(out, [])
        with mock.patch.object(bld, "ROAD_CLEAR_STATION_ON", False):
            out, stats = items_of([LENOX], cw, heights=[15.0], classes=["train_station"], roads_xy=LENOX_STREETS,
                                  stations=st)
        self.assertEqual(stats, {"osm_passage": 1})

    def test_a_real_terminus_over_its_own_tracks_stays_by_default(self):
        """The review of #1556 (2026-12-27): the rule's evidence (a large outline, its tracks and a platform inside it)
        describes a real terminus hall too, and one service road no cut clears then deleted it. The sizes and heights
        are the map's of the buildings that went; no switch patched: what a player gets."""
        for name, w, d, h in (("London Paddington", 120.0, 252.0, 6.6), ("Kyoto", 100.0, 206.0, 24.0),
                              ("Amsterdam Centraal", 100.0, 168.0, 6.6)):
            hall = ll(10, 100.0 - d / 2, w, d)
            st = stations_of([((30, -60), (30, 300)), ((40, -60), (40, 300))], [ll(32, 40, 6, 100)])
            with self.subTest(name):
                out, stats = items_of([hall], street(), heights=[h], classes=["train_station"], stations=st)
                self.assertNotIn("osm_station_dropped", stats)
                self.assertGreater(sum(abs(bld._area2(np.asarray(s.ring)[:, :2])) / 2 for s, _a, _b in out), 0.8 * w * d)
                # (its evidence is the rule's: with it on the hall goes, why it is in no setting)
                with mock.patch.object(bld, "ROAD_CLEAR_STATION_ON", True):
                    self.assertEqual(items_of([hall], street(), heights=[h], classes=["train_station"], stations=st)[1],
                                     {"osm_station_dropped": 1})

    def test_the_station_rule_is_in_no_setting(self):
        import experimental
        self.assertNotIn("BNE_ROAD_CLEAR_STATION", open(experimental.__file__, encoding="utf-8").read())

    def test_a_station_a_public_street_runs_through_stands_over_it_as_before(self):
        """A public street through the outline for ROAD_THROUGH_M or more makes it a structure over the street
        (tile_buildings' over-road lift), before road_clearance: the station rule never sees it."""
        cw = street()
        st = stations_of([LENOX_TRACK], [LENOX_PLATFORM])
        calls = []
        orig = bld._station_outline
        with mock.patch.object(bld, "ROAD_CLEAR_STATION_ON", True), \
                mock.patch.object(bld, "_station_outline", lambda *a: calls.append(1) or orig(*a)):
            out, stats = items_of([LENOX], cw, heights=[15.0], classes=["train_station"], stations=st,
                                  roads_xy=LENOX_STREETS + [np.array([[-100.0, 100.0], [400.0, 100.0]])])
        self.assertNotIn("osm_station_dropped", stats)
        self.assertEqual(calls, [])
        self.assertTrue(out and all(s.min_h > 0.5 for s, _a, _b in out))

    def test_a_pitched_station_is_measured_on_its_footprint_not_its_roof_box(self):
        """An L-shaped pitched-roof station of 1,900 m2 (its drawn roof: the 3,600 m2 box) with the tracks in the box's
        empty corner: not an outline."""
        ring = line((20, 10), (80, 10), (80, 30), (40, 30), (40, 70), (20, 70), (20, 10))
        self.assertLess(abs(bld._area2(np.c_[np.array([20, 80, 80, 40, 40, 20.0]), np.array([10, 10, 30, 30, 70, 70.0])]))
                        / 2, bld.ROAD_CLEAR_STATION_MIN_M2)
        st = stations_of([((65, -40), (65, 260))], [ll(60, 40, 10, 20)])
        with mock.patch.object(bld, "ROAD_CLEAR_STATION_ON", True):
            out, stats = items_of([ring], street(y=20.0), heights=[12.0], classes=["train_station"], roofs=["gabled"],
                                  stations=st)
        self.assertNotIn("osm_station_dropped", stats)
        self.assertTrue(out)

    def test_a_station_with_only_a_road_crossing_keeps_its_passage(self):
        """The review of #1556: a failed trim or a road crossing is no evidence of a complex outline: no tracks or no
        platform inside it (or none near the tile) keeps the passage / pieces rule, tall or low."""
        cw = street()
        for name, st in (("no evidence passed", None), ("none near", stations_of()),
                         ("tracks only", stations_of([LENOX_TRACK])), ("platform only", stations_of(marks=[LENOX_PLATFORM])),
                         ("tracks beside it", stations_of([((200, -40), (200, 260))], [LENOX_PLATFORM])),
                         # (300 m of track over a 20 m wide outline is 20 m inside it, wherever the segment's middle lies)
                         ("a track across", stations_of([((-110, 100), (190, 100))], [ll(35, 90, 10, 10)])),
                         ("a tram", stations_of([LENOX_TRACK], [LENOX_PLATFORM], track_classes=["tram"])),
                         ("a bus stop's kerb", stations_of([LENOX_TRACK], [LENOX_PLATFORM], mark_classes=["kerb"])),
                         ("a stop position", stations_of([LENOX_TRACK], [LENOX_PLATFORM],
                                                         mark_classes=["stop_position"]))):
            with self.subTest(name), mock.patch.object(bld, "ROAD_CLEAR_STATION_ON", True):
                own = ll(30, 10, 20, 197) if name == "a track across" else LENOX
                out, stats = items_of([own], cw, heights=[15.0], classes=["train_station"], stations=st)
                self.assertEqual(stats, {"osm_passage": 1})
                self.assertTrue(out)
                out, stats = items_of([own], cw, heights=[3.0], classes=["train_station"], stations=st)
                self.assertNotIn("osm_station_dropped", stats)

    def test_a_real_concourse_over_a_street_keeps_its_passage(self):
        """The review of #1556: a station concourse mapped over the street (level 1: Buckhead's over GA-400, its
        tracks and platform under it; or a min_height) is a building over the road, not an outline: as before."""
        cw = street()
        st = stations_of([LENOX_TRACK], [LENOX_PLATFORM])
        with mock.patch.object(bld, "ROAD_CLEAR_STATION_ON", True):
            out, stats = items_of([LENOX], cw, heights=[15.0], classes=["train_station"], levels=[1.0], stations=st,
                                  roads_xy=LENOX_STREETS)
            self.assertEqual(stats, {"osm_passage": 1})
            self.assertEqual(len([s for s, _a, _b in out if s.min_h > 0.5]), 1, "its passage over the road")
            out, stats = items_of([LENOX], cw, heights=[15.0], classes=["train_station"], min_heights=[6.0],
                                  stations=st, roads_xy=LENOX_STREETS)
            self.assertEqual(stats, {})
            self.assertEqual([round(s.min_h, 1) for s, _a, _b in out], [6.0], "the whole of it over the road")

    def test_a_small_station_or_a_bus_terminal_a_road_runs_through_keeps_its_passage(self):
        cw = street()
        st = stations_of([LENOX_TRACK], [LENOX_PLATFORM])
        with mock.patch.object(bld, "ROAD_CLEAR_STATION_ON", True):
            for cls, ring in (("train_station", ll(60, 80, 30, 60)), ("transportation", LENOX)):
                out, stats = items_of([ring], cw, heights=[15.0], classes=[cls], stations=st)
                self.assertEqual(stats, {"osm_passage": 1}, cls)

    def test_station_marks(self):
        """Tracks at every level but trams, transit platforms / stations only, each feature once."""
        tracks, marks = stations_of([LENOX_TRACK, ((0, 0), (10, 0))], [LENOX_PLATFORM, ll(5, 5, 2, 2)],
                                    track_classes=["subway", "tram"], mark_classes=["platform", "bicycle_parking"])
        self.assertEqual(len(tracks), 1)
        self.assertAlmostEqual(float(tracks[0][0, 1]), -40.0, delta=0.01)
        self.assertEqual(len(marks), 5)
        self.assertTrue((np.abs(marks[:, 0] - 80) <= 5.01).all())
        far = stations_of([((2000, 0), (2100, 0))], [ll(2000, 0, 5, 5)])
        self.assertEqual((len(far[0]), len(far[1])), (0, 0))

    def test_a_low_shed_on_the_roads_line_is_left_out_a_low_house_keeps_its_pieces(self):
        cw = street()
        out, stats = items_of([ll(20, 97, 6, 6), ll(60, 85, 10, 40)], cw, heights=[3.0, 3.0])
        self.assertEqual(stats.get("osm_dropped"), 1, stats)
        self.assertEqual(stats.get("osm_pieces"), 1, stats)
        self.assertTrue(all(s.min_h <= 0.5 for s, _a, _b in out))
        self.assertLessEqual(depth(out, cw), 0.0)

    def test_canopies_and_off_switch(self):
        cw = street()
        out, stats = items_of([ll(20, 90, 20, 20)], cw, classes=["roof"])     # a fuel station's canopy: driven under
        self.assertEqual(stats, {})
        try:
            bld.ROAD_CLEAR_ON = False
            out, stats = items_of([ll(20, 102, 12, 10)], cw)
            self.assertEqual(stats, {})
            self.assertGreater(depth(out, cw), 1.5)
        finally:
            bld.ROAD_CLEAR_ON = True

    def test_carriageway_segments_follow_the_road_specs(self):
        f = features([[(-200, 100), (300, 100)], [(-200, 50), (300, 50)]], ["residential", "service"],
                     subclasses=[(1, "driveway")])
        seg, half = bld.carriageway_segments(FRAME, [f, f], 0, 0)
        self.assertTrue(np.allclose(seg[:, [1, 3]], 100.0, atol=0.5), "the driveway left out, the street once")
        self.assertAlmostEqual(float(half[0]), roads.road_specs(f)[0].width / 2, places=6)

    def test_roads_of_unknown_class_are_cleared_like_streets(self):
        # (Overture's "unknown" roads are drawn; buildings stood 2.5 m into one at Beja, GitHub #1500)
        f = features([[(-200, 100), (300, 100)]], ["unknown"], ids=["osm-unknown-1500"])
        cw = bld.carriageway_segments(FRAME, [f], 0, 0)
        self.assertIsNotNone(cw, "its carriageway is cleared")
        seg, half = cw
        self.assertAlmostEqual(float(half[0]), roads.road_specs(f)[0].width / 2, places=6)
        edge = float(seg[0, 1]) + float(half[0])
        out, stats = items_of([ll(20, edge - 0.6, 12, 10)], (seg, half))       # a house 0.6 m over the edge
        self.assertEqual(stats, {"osm_trimmed": 1})
        self.assertLessEqual(depth(out, (seg, half)), 0.0)

    def test_raceways_are_cleared_like_streets(self):
        # Spa-Francorchamps: machine-learned footprints 4-5 m from the track's centre line, on its 12 m asphalt
        f = features([[(-200, 100), (300, 100)]], ["raceway"], ids=["osm-raceway-126835638"])
        cw = bld.carriageway_segments(FRAME, [f], 0, 0)
        self.assertIsNotNone(cw, "a raceway's carriageway is cleared")
        seg, half = cw
        self.assertAlmostEqual(float(half[0]), roads.road_specs(f)[0].width / 2, places=6)
        h = float(half[0])
        out, stats = items_of([ll(20, 96, 20, 14)], (seg, half), ml=[True])    # its centre 3 m off the line
        self.assertEqual(stats, {"ml_dropped": 1})
        self.assertEqual(out, [])
        edge = float(seg[0, 1]) + h
        out, stats = items_of([ll(20, edge - 0.6, 12, 10)], (seg, half))       # a pit building 0.6 m over the edge
        self.assertEqual(stats, {"osm_trimmed": 1})
        self.assertLessEqual(depth(out, (seg, half)), 0.0)


def inland(la, lo):
    return np.full(np.shape(la), 10.0)          # (at sea level a building beside a deck stands on it: on_deck)


def bridge(z, y=100.0, width=8.0):
    """A bridge deck along y, z over the inland ground, as blockworker._tile_decks gives it."""
    return [(np.array([[-100.0, y], [400.0, y]]), np.array([10 + z, 10 + z], np.float64), width)]


@unittest.skipUnless(hasattr(fast._ef, "footprint_deck_clear"), "the loaded earthfast has no footprint_deck_clear")
class DeckClearanceTest(unittest.TestCase):
    """GitHub #1437: a building stands up through the road of a bridge's low end."""

    def test_a_mapped_wall_through_the_deck_is_cut_to_its_edge(self):
        out, stats = items_of([ll(20, 102, 12, 10)], None, decks=bridge(2.5), ground=inland)
        self.assertEqual(stats, {"osm_trimmed": 1})
        self.assertGreaterEqual(out[0][0].ring[:, 1].min(), 104.0 + bld.ROAD_CLEAR_MARGIN_M - 1e-6)

    def test_a_machine_learned_block_deep_in_the_deck_is_left_out(self):
        self.assertEqual(items_of([ll(20, 102, 12, 10)], None, ml=[True], decks=bridge(2.5), ground=inland), ([], {"ml_dropped": 1}))

    def test_a_building_under_or_beside_the_deck_stays(self):
        for ring, z in ((ll(20, 102, 12, 10), 7.5), (ll(20, 104.2, 12, 10), 2.5)):
            out, stats = items_of([ring], None, ml=[True], decks=bridge(z), ground=inland)
            self.assertEqual((len(out), stats), (1, {}), f"deck at {z}")


def tunnel(points, width=5.5):
    """A residential street's 'tunnel' along points (tile-relative), as tunnel_lines gives it (a RoadLines)."""
    t = bld.RoadLines([np.asarray(points, np.float64)])
    t.half.append(width / 2)
    return t


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 243, "earthfast 243")
class TunnelPassageTest(unittest.TestCase):
    """A building a mapped tunnel runs through: an open one (a building passage on the street's level, OSM
    tunnel=building_passage: London's mews arches floated whole buildings 7.5 m over the street, 2026-11-12) leaves it
    on the ground with an arch over the way; a covered one (into rising ground) still lifts its portal building."""

    def build(self, elev, height=15.0, line=((30, 70), (30, 130))):
        f = Feats(["b0"], [ll(20, 80, 20, 40)], **{"class": ["apartments"], "height": [height], "roof_shape": ["flat"]})
        stats = {}
        out = bld.tile_buildings(FRAME, 0, 0, 256, 256, [f], elev, tunnels_xy=tunnel(line),
                                 carriageways=None, clear_stats=stats)
        return out, stats

    def test_an_open_tunnel_is_an_arch_through_a_building_on_the_ground(self):
        out, stats = self.build(flat)
        self.assertEqual(stats, {"osm_passage": 1})
        over = [s for s, _a, _b in out if s.min_h > 0.5]
        ground = [s for s, _a, _b in out if s.min_h <= 0.5]
        self.assertEqual(len(over), 1)
        self.assertAlmostEqual(over[0].min_h, bld.ROAD_CLEAR_PASSAGE_H)
        self.assertAlmostEqual(over[0].min_h + over[0].height, 15.0, delta=0.01, msg="its top kept")
        self.assertEqual(len(ground), 2, "its ground floor either side of the way")
        xs = sorted(float(np.asarray(s.ring)[:, 0].mean()) for s in ground)
        self.assertLess(xs[0], 30 - 2.75)
        self.assertGreater(xs[1], 30 + 2.75)
        self.assertFalse(any(s.portal for s in over))

    def test_a_low_building_over_an_open_tunnel_keeps_its_pieces(self):
        out, stats = self.build(flat, height=5.0)
        self.assertEqual(stats, {"osm_pieces": 1})
        self.assertTrue(all(s.min_h <= 0.5 for s, _a, _b in out))

    def test_a_covered_tunnel_still_lifts_its_portal_building(self):
        def hill(la, lo):           # a 20 m hill north of the building's middle: the tube goes through it
            e, n, _ = FRAME.geodetic_to_enu(np.asarray(la, np.float64), np.asarray(lo, np.float64),
                                           np.zeros(np.shape(la)))
            n = np.asarray(n)
            return np.clip(np.minimum(n - 100.0, 230.0 - n) * 0.8, 0.0, 20.0)
        out, stats = self.build(hill, line=[(30, 70), (30, 250)])
        self.assertEqual(stats, {})
        self.assertEqual(len(out), 1)
        self.assertGreater(out[0][0].min_h, 5.0)
        self.assertTrue(out[0][0].portal)


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 266, "earthfast 266")
class TwinFootprintTest(unittest.TestCase):
    def test_the_same_building_mapped_twice_is_drawn_once(self):
        # two OSM multipolygons on the same outer ways (75-76 Berners Street, London): z-fighting facades
        rings = [ll(20, 20, 40, 60), ll(20.1, 20.1, 40, 60), ll(100, 20, 10, 10)]
        f = Feats(["a", "b", "c"], rings, **{"class": ["commercial", "retail", "house"],
                                              "height": [25.8, np.nan, 6.0], "num_floors": [np.nan, 5.0, np.nan],
                                              "height_src": ["Microsoft ML Buildings", "", ""]})
        out = bld.tile_buildings(FRAME, 0, 0, 256, 256, [f], flat)
        self.assertEqual(len(out), 2)
        big = [s for s, _a, _b in out if abs(bld._area2(np.asarray(s.ring)[:, :2])) / 2 > 1000]
        self.assertEqual(len(big), 1)
        self.assertEqual(big[0].floors, 5, "the mapped floors kept over the machine-learned height")


class _Walls:
    def __init__(self, segs):
        self.w = roadwidth.Walls(np.asarray(segs, np.float64))


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 243, "earthfast 243")
class WallCapTest(unittest.TestCase):
    def row(self, segs, line):
        return roadwidth.clearance_row(np.asarray(line, np.float64), roadwidth.Walls(np.asarray(segs, np.float64)))

    def test_walls_both_sides_give_the_room_and_the_street(self):
        walls = [[-50, 3, 150, 3], [-50, -2, 150, -2]]
        near, row = self.row(walls, [[0, 0], [100, 0]])
        self.assertAlmostEqual(near, 4.0)
        self.assertAlmostEqual(row, 5.0)

    def test_one_house_over_the_line_does_not_narrow_the_street(self):
        walls = [[-50, 6, 150, 6], [-50, -6, 150, -6], [40, 1, 50, 1]]
        near, row = self.row(walls, [[0, 0], [100, 0]])
        self.assertAlmostEqual(near, 12.0)

    def test_no_walls_no_limit(self):
        near, row = self.row([[-50, 40, 150, 40]], [[0, 0], [100, 0]])
        self.assertIsNone(near)
        self.assertIsNone(row)

    def _capped(self, near, row, **kw):
        f = features([[(-100, 0), (100, 0)]], ["residential"])
        sp = roads.road_specs(f)[0]._replace(urban=True, **kw)

        class W:
            def cap(self, fid, ll):
                return near, row

            def get(self, fid, ll):
                return None
        return roads._wall_capped(f, [sp], W().get)[0], sp

    def test_a_town_street_between_close_walls_is_narrowed(self):
        got, sp = self._capped(4.6, 4.6, width=10.6)
        self.assertAlmostEqual(got.width, 4.0, delta=0.01)      # (one lane between the walls, the slack off)

    def test_walls_near_on_one_side_keep_two_lanes(self):
        got, _ = self._capped(4.0, 14.0, width=10.6)
        self.assertAlmostEqual(got.width, roads.CAP_TWO_WAY_M)

    def test_room_enough_leaves_it(self):
        got, sp = self._capped(30.0, 30.0, width=10.6)
        self.assertEqual(got, sp)


if __name__ == "__main__":
    unittest.main()
