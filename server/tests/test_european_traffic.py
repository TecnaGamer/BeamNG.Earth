"""Roundabout circulation/priority, narrow streets and curved AI routes, independent of a specific location."""
import math
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import furniture
import islands
import navgraph
import roads
import roadwidth
from test_islands import arc
from test_roads import FRAME, features, flat, rules


def roundabout(reverse_alternate=False, mapped=False):
    lines, connectors, oneway = [], [], []
    for k in range(6):
        p = arc(18, k * math.pi / 3, (k + 1) * math.pi / 3, 9)[:, :2]
        reverse = reverse_alternate and k % 2 == 1
        lines.append(p[::-1] if reverse else p)
        a, b = ((k + 1) % 6, k) if reverse else (k, (k + 1) % 6)
        connectors.extend([(k, f"R{a}", 0, 0), (k, f"R{b}", 1, 1)])
        if mapped:
            oneway.append((k, -1.0 if reverse else 1.0))
    lines.append(np.array([(18.0, 0.0), (120.0, 0.0)]))
    connectors.extend([(6, "R0", 0, 0), (6, "entry", 1, 1)])
    f = features(lines, ["primary"] * 7, widths=[(i, 5.0 if i < 6 else 6.0) for i in range(7)])
    f.rules["connectors"] = rules(connectors)
    f.rules["oneway"] = rules(oneway, "float")
    return f


def cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


def _arm(fid, cls, u, link=False, oneway=False, d=0, start=True):
    spec = roads.Spec(8.0 if cls in furniture.MAJOR else 6.0, "paved", False, cls, oneway)._replace(link=link, dir=d)
    return (fid, spec, np.array(u, float), np.zeros(3), start, 100.0)


class PriorityStops(unittest.TestCase):
    """Road-class right of way at unsignalised junctions (furniture.PRIORITY_STOPS, PR #728 / #773; off by default)."""

    def cross(self, a="primary", b="primary", c="residential", d="residential"):
        return [_arm("p1", a, (1, 0)), _arm("p2", b, (-1, 0)), _arm("r1", c, (0, 1)), _arm("r2", d, (0, -1))]

    def test_off_by_default_nothing_changes(self):
        self.assertFalse(furniture.PRIORITY_STOPS)
        self.assertEqual(furniture.priority_stop_arms(self.cross()), [])

    def test_lower_arms_stop_and_hierarchy_beats_guessed_signals(self):
        with mock.patch.object(furniture, "PRIORITY_STOPS", True):
            controls = furniture.junction_controls(self.cross(), None)
            self.assertEqual({a[0] for a, what in controls if what == furniture.G_STOP}, {"r1", "r2"})
            self.assertNotIn(furniture.G_SIGNAL, [what for _, what in controls])

    def test_mapped_signal_wins(self):
        with mock.patch.object(furniture, "PRIORITY_STOPS", True):
            controls = furniture.junction_controls(self.cross(), None, signals=np.array([[0.0, 0.0]]))
            self.assertEqual([what for _, what in controls], [furniture.G_SIGNAL] * 4)

    def test_the_road_through_never_stops_where_its_class_changes(self):
        with mock.patch.object(furniture, "PRIORITY_STOPS", True):
            stops = furniture.priority_stop_arms(self.cross("primary", "secondary", "residential", "tertiary"))
            self.assertEqual({a[0] for a in stops}, {"r1", "r2"}, "the secondary goes on through the primary")

    def test_ramps_motorways_and_service_roads_left_as_before(self):
        with mock.patch.object(furniture, "PRIORITY_STOPS", True):
            merge = [_arm("m1", "trunk", (1, 0)), _arm("m2", "trunk", (-1, 0)), _arm("ramp", "trunk", (0, 1), link=True)]
            self.assertEqual(furniture.priority_stop_arms(merge), [], "no stop on an on-ramp's merge")
            drive = [_arm("a", "residential", (1, 0)), _arm("b", "residential", (-1, 0)), _arm("s", "service", (0, 1))]
            self.assertEqual(furniture.priority_stop_arms(drive), [], "no stop sign at every driveway")

    def test_sweden_keeps_its_own_rules(self):
        with mock.patch.object(furniture, "PRIORITY_STOPS", True):
            self.assertEqual(furniture.priority_controls(self.cross(), country="SE"), [])

    def test_no_stop_sign_on_a_one_way_arm_leaving(self):
        out = _arm("r2", "residential", (0, -1), oneway=True, d=1, start=True)
        arms = self.cross()[:3] + [out]
        controls = furniture.junction_controls(arms, None, signals=np.zeros((0, 2)))
        self.assertEqual({a[0] for a, what in controls if what == furniture.G_STOP}, {"r1"})


class RoundaboutTraffic(unittest.TestCase):
    def test_unmapped_ring_follows_the_driving_side_in_either_geometry_direction(self):
        f = roundabout(reverse_alternate=True)
        for left_hand in (False, True):
            with self.subTest(left_hand=left_hand):
                g = navgraph.build(FRAME, [f], flat, (0, 0), left_hand=left_hand, mph=False)
                ring = [e for e in g["edges"] if not any("id006" in str(n) or n == "centry" for n in e[:2])]
                self.assertTrue(ring)
                for e in ring:
                    self.assertEqual(e[2], 1, "the whole ring is one-way, including previously unmapped arcs")
                    self.assertEqual(e[4], 0)
                    turn = cross(g["nodes"][e[0]], g["nodes"][e[1]])
                    self.assertLess(turn if left_hand else -turn, 0)
                    self.assertLessEqual(e[5], navgraph.RING_MS + 0.01)

    def test_ring_has_priority_over_a_same_class_entry_and_no_stop_controller(self):
        g = navgraph.build(FRAME, [roundabout()], flat, (0, 0), mph=False)
        incident = [e for e in g["edges"] if "cR0" in e[:2]]
        entry = [e for e in incident if "id006" in e[0] or "id006" in e[1]]
        ring = [e for e in incident if e not in entry]
        self.assertEqual((len(entry), len(ring)), (1, 2))
        self.assertTrue(all(e[6] == 1.0 for e in ring))
        self.assertLess(entry[0][6], min(e[6] for e in ring), "stock AI uses this difference to give way")
        self.assertEqual(g["signals"], [], "a ring never acquires a stop-sign controller or traffic light")

    def test_mapped_circulation_is_preserved_even_when_country_fallback_differs(self):
        g = navgraph.build(FRAME, [roundabout(True, True)], flat, (0, 0), left_hand=True)
        ring = [e for e in g["edges"] if e[2] == 1]
        self.assertTrue(ring)
        self.assertTrue(all(cross(g["nodes"][e[0]], g["nodes"][e[1]]) > 0 for e in ring))

    def test_source_cell_order_does_not_change_the_graph(self):
        ring = roundabout(True)
        other = features([[(-100, 150), (100, 150)]], ["residential"], ids=["other"])
        a = navgraph.build(FRAME, [ring, other], flat, (0, 0))
        b = navgraph.build(FRAME, [other, ring], flat, (0, 0))
        self.assertEqual(a["nodes"], b["nodes"])
        self.assertEqual(sorted(a["edges"]), sorted(b["edges"]))

    def test_ring_under_a_viaduct_is_still_one_way(self):
        """A motorway viaduct over a roundabout (GitHub #1703, the A3 over a ring in Larnaca): the graph's ring takes
        the road tiles' ground parts, so the deck over it is no through road and the ring stays one-way."""
        for flags, one_way in (([(0, "is_bridge", 0.2, 0.8)], True), ([], False)):
            with self.subTest(bridge=bool(flags)):
                over = features([[(0.0, -60.0), (0.0, 60.0)]], ["motorway"], flags=flags, ids=["viaduct"])
                g = navgraph.build(FRAME, [roundabout(), over], flat, (0, 0), mph=False)
                self.assert_arcs(g, one_way)

    def assert_arcs(self, g, one_way):
        """Every edge of all six of roundabout()'s arcs is one-way, or every one is two-way."""
        for k in range(6):
            arc_edges = [e for e in g["edges"] if any(f"sid00{k}_" in str(n) for n in e[:2])]
            self.assertTrue(arc_edges, f"arc {k} has edges")
            self.assertEqual({e[2] == 1 for e in arc_edges}, {one_way}, f"arc {k}")

    def test_ring_partly_on_a_bridge_or_in_a_tunnel_is_still_one_way(self):
        """The gap in the ring's ground parts must not lose the ring (Codex review of PR #1724)."""
        for flag in ("is_bridge", "is_tunnel"):
            with self.subTest(flag=flag):
                f = roundabout()
                f.rules["flags"] = rules([(0, flag, 0.2, 0.8)])
                floor = np.array([(18.0, 0.0), (9.0, 15.6)]), np.array([10.0, 10.0])
                g = navgraph.build(FRAME, [f], flat, (0, 0), mph=False,
                                   tunnels={"id000": [floor]} if flag == "is_tunnel" else None)
                self.assert_arcs(g, True)

    def test_loop_of_another_piece_leaves_the_road_two_way(self):
        """A loop closed by a later line part, or by the ground piece past a bridge, says nothing of the rest of its
        feature (Codex review of PR #1724)."""
        circle = [tuple(q) for q in arc(18, 0, 2 * math.pi, 73)[:, :2]]
        circle[-1] = circle[0]
        far = features([[(0.0, 200.0), (50.0, 200.0)]], ["primary"], flags=[(0, "is_bridge", 0.2, 0.8)], ids=["far"])
        multi = features([[(60.0, 0.0), (100.0, 0.0)], circle], ["primary"] * 2)
        multi.ids, multi.kind = np.array(["multi"]), multi.kind[:1]
        multi.part_off = np.array([0, 2], np.int64)
        multi.attrs = {k: v[:1] for k, v in multi.attrs.items()}
        self.assertEqual(len(multi.parts(0)), 2)
        total = 82.0 + 2 * math.pi * 18
        tail = features([[(100.0, 0.0), *circle]], ["primary"], ids=["tail"],
                        flags=[(0, "is_bridge", 20.0 / total, 82.0 / total)])
        for f, name in ((multi, "smulti_"), (tail, "stail_")):
            with self.subTest(name):
                g = navgraph.build(FRAME, [f, far], flat, (0, 0), mph=False)
                edges = [e for e in g["edges"] if any(name in str(n) for n in e[:2])]
                self.assertTrue(edges)
                self.assertEqual({e[2] for e in edges}, {0})

    def test_ground_pieces_meet_the_ring_ends_in_their_source_order(self):
        """Piece 10 sorted before piece 2 joined the two ends of an open loop (Codex review of PR #1724)."""
        def multipart(lines, fid, flags=()):
            f = features(lines, ["primary"] * len(lines), flags=flags)
            f.ids, f.kind, f.part_off = np.array([fid]), f.kind[:1], np.array([0, len(lines)], np.int64)
            f.attrs = {k: v[:1] for k, v in f.attrs.items()}
            return f
        far = multipart([[(218.0, y), (268.0, y)] for y in (200.0, -1.0, 250.0, 300.0, 350.0, 1.0)], "far",
                        [(0, "is_bridge", 0.2, 0.8)])
        multi = multipart([arc(18, 0, -2 * math.pi + 1 / 9, 73, cx=200)[:, :2], [(60.0, 0.0), (100.0, 0.0)]], "multi")
        for order in ([far, multi], [multi, far]):
            g = navgraph.build(FRAME, order, flat, (0, 0), mph=False)
            edges = [e for e in g["edges"] if any("smulti_" in str(n) for n in e[:2])]
            self.assertTrue(edges)
            self.assertEqual({e[2] for e in edges}, {0})

    def test_loop_crossed_by_a_road_keeps_its_two_way_connections(self):
        spec = roads.Spec(5.0, "paved", False, "residential", False)
        ring = [(f"r{k}", spec, arc(18, k * math.pi / 3, (k + 1) * math.pi / 3, 9), None) for k in range(6)]
        ring.append(("through", spec, np.array([(-30, 0, 0), (30, 0, 0)], float), None))
        self.assertEqual(islands.ring_directions(ring), {})

    def test_give_way_signs_only_face_external_incoming_arms(self):
        sp = roads.Spec(5.0, "paved", False, "primary", True, 1.0, 1)
        p = np.zeros(3)
        arms = [("r1", sp, np.array([0.0, 1.0]), p, True, 40),
                ("r2", sp, np.array([0.0, -1.0]), p, False, 40),
                ("in", sp, np.array([1.0, 0.0]), p, False, 60),
                ("out", sp, np.array([-1.0, 0.0]), p, True, 60)]
        signs = furniture.junction_controls(arms, None, ring={"r1", "r2"})
        self.assertEqual([(a[0], kind) for a, kind in signs], [("in", furniture.G_YIELD)])

    def test_rural_roundabout_has_visible_give_way_signs(self):
        sp = roads.Spec(5.0, "paved", False, "primary", True, 1.0, 1)
        entry = roads.Spec(6.0, "paved", False, "primary", False)
        rs = [(f"r{k}", sp, arc(18, k * math.pi / 3, (k + 1) * math.pi / 3, 9), None) for k in range(6)]
        rs.append(("entry", entry, np.array([(18, 0, 0), (120, 0, 0)], float), None))
        props = furniture.junction_props(rs, (-150, -150, 150, 150))
        self.assertEqual([r[0] for r in props], [furniture.G_YIELD])


class NarrowAndCurvedStreets(unittest.TestCase):
    def test_close_buildings_produce_a_narrow_street_without_overlapping_sidewalks(self):
        for row in (4.2, 6.0, 8.0, 18.0):
            with self.subTest(row=row):
                cw, walk = roadwidth.split(row)
                self.assertGreaterEqual(cw, roadwidth.CARRIAGE_MIN - 1e-8)
                self.assertGreaterEqual(walk, roadwidth.WALK_NARROW_MIN)
                self.assertAlmostEqual(cw + 2 * walk, row)
        f = features([[(0, 0), (100, 0)]], ["residential"])
        urban = lambda la, lo: np.ones(np.shape(la), bool)
        spec = roads.road_specs(f, urban, lambda fid, ll: roadwidth.split(6.0))[0]
        self.assertEqual((spec.width, spec.walk), (3.0, 1.5))
        g = navgraph.build(FRAME, [f], flat, (0, 0), urban_fn=urban,
                           widths=lambda fid, ll: roadwidth.split(6.0))
        self.assertTrue(g["edges"])
        self.assertTrue(all(e[7] == 1.5 and e[5] <= navgraph.NARROW_MS + 0.01 for e in g["edges"]))

    def test_a_narrow_rural_road_keeps_its_limit(self):
        # GitHub #451: the Netherlands' 60 km/h country roads (~5 m wide) were all held to 30 km/h
        f = features([[(0, 0), (200, 0)]], ["unclassified"])
        f.attrs["osm_maxspeed"] = np.array([60.0])
        rural = lambda la, lo: np.zeros(np.shape(la), bool)
        g = navgraph.build(FRAME, [f], flat, (0, 0), urban_fn=rural)
        self.assertTrue(g["edges"])
        self.assertTrue(all(e[5] > navgraph.NARROW_MS + 1.0 for e in g["edges"]))

    def test_shallow_s_bends_in_a_three_metre_street_are_not_straightened(self):
        f = features([[(0, 0), (20, 0.4), (40, -0.4), (60, 0)]], ["residential"], widths=[(0, 3.0)])
        g = navgraph.build(FRAME, [f], flat, (0, 0))
        ys = [n[1] for n in g["nodes"].values()]
        self.assertGreater(max(ys), 0.3)
        self.assertLess(min(ys), -0.3)

    def test_rdp_does_not_erase_a_collinear_hairpin_reversal(self):
        p = np.array([(0, 0), (10, 0), (20, 0), (5, 0)], float)
        keep = navgraph._rdp(p, 0.2)
        self.assertIn(2, keep)

    def test_bends_slow_traffic_before_the_turn_in_both_directions(self):
        xy = np.array([(0, 0), (40, 0), (60, 0), (60, 10), (60, 30), (60, 70)], float)
        speeds = navgraph._speed_profile(xy, 6.0, False, 80 / 3.6)
        self.assertLess(speeds[2], 30 / 3.6)
        self.assertLess(speeds[1], 80 / 3.6, "braking starts on the straight approach")
        self.assertLess(speeds[4], 80 / 3.6, "the opposite direction has braking room too")
        self.assertTrue(np.isfinite(speeds).all())
        self.assertTrue(np.allclose(speeds, navgraph._speed_profile(xy[::-1], 6.0, False, 80 / 3.6)[::-1]))

    def test_straight_motorways_keep_the_mapped_limit(self):
        f = features([[(0, 0), (500, 0)]], ["motorway"])
        f.rules["max_speed_kmh"] = rules([(0, 120)], "float")
        g = navgraph.build(FRAME, [f], flat, (0, 0), mph=False)
        self.assertTrue(all(abs(e[5] - 120 / 3.6) < 0.01 for e in g["edges"]))

    def test_a_long_road_crossing_the_window_is_not_lost_between_far_endpoints(self):
        f = features([[(-3000, 0), (3000, 0)]], ["primary"])
        g = navgraph.build(FRAME, [f], flat, (0, 0), window=500)
        self.assertTrue(g["edges"])
        self.assertTrue(any(n[0] < -400 for n in g["nodes"].values()))
        self.assertTrue(any(n[0] > 400 for n in g["nodes"].values()))

    def test_limit_changes_along_a_segment_and_posted_limits_stay_separate(self):
        f = features([[(0, 0), (300, 0)]], ["primary"])
        f.rules["max_speed_kmh"] = rules([(0, 30, 0, 0.25), (0, 80, 0.25, 0.75), (0, 50, 0.75, 1)], "float")
        g = navgraph.build(FRAME, [f], flat, (0, 0), mph=False)
        for e in g["edges"]:
            x = (g["nodes"][e[0]][0] + g["nodes"][e[1]][0]) / 2
            limit = 30 if x < 74 else 80 if x < 224 else 50
            self.assertAlmostEqual(e[5], limit / 3.6, delta=0.02)
        sp = roads.road_specs(f)[0]
        self.assertAlmostEqual(navgraph.road_mph(f, 0, sp, mph=False) * 1.609344, 80)


if __name__ == "__main__":
    unittest.main()
