"""navgraph: the drivable roads as the stock map's graph: connectors shared at junctions, one-way direction,
lanes, speed limits, clipped to the window."""
import math
import os
os.environ.setdefault("BNE_REGIONAL_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures",
                                                       "regional"))     # (PR #505's data: the tests' slice)
import sys
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import borderfixtures  # noqa: E402
import geodesy  # noqa: E402
import navgraph  # noqa: E402
import roads  # noqa: E402
from test_roads import FRAME, features, flat, rules  # noqa: E402


def setUpModule():
    borderfixtures.require()        # (no border data: the German graph tests would pass on today's graph)


def graph(lines, classes, connectors=(), oneway=(), speeds=(), subclass=(), centre=(0.0, 0.0), window=1100.0):
    f = features(lines, classes)
    f.rules["connectors"] = rules(list(connectors))
    f.rules["oneway"] = rules(list(oneway), "float")
    f.rules["max_speed_kmh"] = rules(list(speeds), "float")
    f.rules["subclass"] = rules(list(subclass))
    return navgraph.build(FRAME, [f], flat, centre, window=window)


class ShortIdsTest(unittest.TestCase):
    """navgraph.short_ids: one short stable name per node in the nodes, edges and signals (the game decodes the file at
    every rebuild; the long names were most of it), the same name in every graph."""

    def test_names_short_stable_and_consistent(self):
        a, b = "s3d0fc61b-e9c6-487c-9938-418f4c654cb6_6831d", "s3d0fc61b-e9c6-487c-9938-418f4c654cb6_7555d"
        g = {"nodes": {a: [0, 0, 0, 3], b: [10, 0, 0, 3]}, "edges": [[a, b, 1, 1, 0, 13.4, 1.0, 3.0]],
             "signals": [{"j": b, "kind": "stop", "app": [[a, 1.0, 2.0, 0.0, 1.0, 0.0, 0]]}], "lines": [[0, 0, 1, 1, 1]],
             "rules": {"rightHandDrive": True}}
        s = navgraph.short_ids(g)
        na, nb = navgraph.short_ids({"nodes": {a: [0, 0, 0, 1]}})["nodes"].popitem()[0], None
        self.assertEqual(set(s["nodes"]), {s["edges"][0][0], s["edges"][0][1]})
        self.assertEqual(s["edges"][0][0], na, "the same node: the same short name in another graph")
        self.assertEqual(s["signals"][0]["j"], s["edges"][0][1])
        self.assertEqual(s["signals"][0]["app"][0][0], s["edges"][0][0])
        self.assertEqual(s["edges"][0][2:], g["edges"][0][2:])
        self.assertEqual((s["lines"], s["rules"]), (g["lines"], g["rules"]))
        self.assertTrue(all(len(k) == 13 for k in s["nodes"]))
        self.assertIn(a, g["nodes"], "the input is not changed")


class GraphTest(unittest.TestCase):
    def test_submetre_source_road_keeps_its_connection_and_direction(self):
        lines = [[(0, 0), (100, 0)], [(100, 0), (100.74, 0)], [(100.74, 0), (200, 0)]]
        con = [(0, "A", 0, 0), (0, "B", 1, 1), (1, "B", 0, 0), (1, "C", 1, 1),
               (2, "C", 0, 0), (2, "D", 1, 1)]
        for direction in (0, 1, -1):
            with self.subTest(direction=direction):
                g = graph(lines, ["primary"] * 3, connectors=con, oneway=[(1, direction)] if direction else [])
                edge = next((e for e in g["edges"] if {e[0], e[1]} == {"cB", "cC"}), None)
                self.assertIsNotNone(edge, "a mapped short link must not split an otherwise connected road")
                if edge is not None:
                    self.assertEqual(edge[:3], ["cC", "cB", 1] if direction < 0 else ["cB", "cC", int(bool(direction))])

    def test_degenerate_short_roads_do_not_create_invalid_edges(self):
        for length in (0., .001, .03):
            with self.subTest(length=length):
                g = graph([[(0, 0), (length, 0)]], ["primary"])
                self.assertEqual(g["edges"], [])

    def test_distant_copy_does_not_hide_road_inside_window(self):
        distant = features([[(10000, 0), (10200, 0)]], ["secondary"], ids=["shared"])
        local = features([[(-100, 0), (100, 0)]], ["secondary"], ids=["shared"])
        expected = navgraph.build(FRAME, [local], flat, (0., 0.), window=500.)
        self.assertTrue(expected["edges"])
        for cells in ([distant, local], [local, distant], [distant, local, local]):
            with self.subTest(distant_first=cells[0] is distant, copies=len(cells)):
                actual = navgraph.build(FRAME, cells, flat, (0., 0.), window=500.)
                self.assertEqual(actual["nodes"], expected["nodes"])
                self.assertEqual(actual["edges"], expected["edges"])

    def test_rumble_heuristic_is_country_and_road_type_scoped(self):
        motorway = SimpleNamespace(kind="paved", cls="motorway", urban=True, link=False)
        rural_primary = SimpleNamespace(kind="paved", cls="primary", urban=False, link=False)
        urban_primary = SimpleNamespace(kind="paved", cls="primary", urban=True, link=False)
        link = SimpleNamespace(kind="paved", cls="motorway", urban=False, link=True)
        gravel = SimpleNamespace(kind="unpaved", cls="primary", urban=False, link=False)
        self.assertTrue(navgraph.rumble_eligible("AU", motorway))
        self.assertTrue(navgraph.rumble_eligible("NZ", rural_primary))
        self.assertTrue(navgraph.rumble_eligible("US", rural_primary))
        self.assertFalse(navgraph.rumble_eligible("AU", urban_primary))
        self.assertFalse(navgraph.rumble_eligible("GB", rural_primary))
        self.assertFalse(navgraph.rumble_eligible("AU", link))
        self.assertFalse(navgraph.rumble_eligible("AU", gravel))

    def test_rumble_flag_is_serialized_for_rural_australian_highway(self):
        f = features([[(0, 0), (500, 0)]], ["primary"])
        f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0)])
        rural = navgraph.build(FRAME, [f], flat, (0.0, 0.0), mph=False, country="AU",
                               urban_fn=lambda lat, lon: np.zeros_like(lat, dtype=bool))
        self.assertTrue(rural["edges"])
        self.assertTrue(all(len(e) > 11 and e[11] is True and e[10] is False for e in rural["edges"]),
                        "rural eligible edges carry the optional rumble flag (after the rough-road flag)")
        urban = navgraph.build(FRAME, [f], flat, (0.0, 0.0), mph=False, country="AU",
                               urban_fn=lambda lat, lon: np.ones_like(lat, dtype=bool))
        self.assertTrue(all(len(e) <= 11 or e[11] is not True for e in urban["edges"]),
                        "urban non-motorway edges do not get rumble metadata")

    def test_graph_has_a_traffic_profile(self):
        g = graph([[(0, 0), (300, 0)]], ["primary"], connectors=[(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0)])
        p = g["trafficProfile"]
        self.assertEqual(p["sampleRadiusM"], 750)
        self.assertAlmostEqual(p["roadDensityKmKm2"], 0.3 / (np.pi * 0.75 ** 2), places=2)
        self.assertEqual(p["roadClass"], "primary")
        self.assertIn("target", p)
        self.assertTrue(all(len(e) == 8 for e in g["edges"]), "the edges as before")

    def test_traffic_profile_motorway_over_service_road_and_order_independence(self):
        # Service road directly under an elevated motorway bridge (both crossing at (0, 0) AND with service road
        # closer in XY at y=0 while motorway runs at y=5): the profile aggregates deterministically without the
        # service road pulling the motorway down to 0.10x, regardless of feature/layer candidate order.
        for mw_y in (0.0, 5.0):
            mw_line = [(-300, mw_y), (300, mw_y)]
            svc_line = [(0, -300), (0, 300)]

            def build_order(swap, multi_layer):
                if multi_layer:
                    f_mw = features([mw_line], ["motorway"], levels=[(0, 1.0)], ids=["mw"])
                    f_mw.rules["connectors"] = rules([(0, "M0", 0.0, 0.0), (0, "M1", 1.0, 1.0)])
                    f_mw.rules["oneway"] = rules([(0, 1.0)], "float")
                    f_svc = features([svc_line], ["service"], ids=["svc"])
                    f_svc.rules["connectors"] = rules([(0, "S0", 0.0, 0.0), (0, "S1", 1.0, 1.0)])
                    layers = [f_svc, f_mw] if swap else [f_mw, f_svc]
                    return navgraph.build(FRAME, layers, flat, (0.0, 0.0))
                lines = [svc_line, mw_line] if swap else [mw_line, svc_line]
                classes = ["service", "motorway"] if swap else ["motorway", "service"]
                ids = ["svc", "mw"] if swap else ["mw", "svc"]
                mw_idx = 1 if swap else 0
                svc_idx = 0 if swap else 1
                f = features(lines, classes, levels=[(mw_idx, 1.0)], ids=ids)
                f.rules["connectors"] = rules([(mw_idx, "M0", 0.0, 0.0), (mw_idx, "M1", 1.0, 1.0),
                                               (svc_idx, "S0", 0.0, 0.0), (svc_idx, "S1", 1.0, 1.0)])
                f.rules["oneway"] = rules([(mw_idx, 1.0)], "float")
                return navgraph.build(FRAME, [f], flat, (0.0, 0.0))

            with self.subTest(mw_y=mw_y):
                p_ref = build_order(False, False)["trafficProfile"]
                for swap, multi in ((True, False), (False, True), (True, True)):
                    self.assertEqual(build_order(swap, multi)["trafficProfile"], p_ref,
                                     "candidate ordering must not affect trafficProfile")
                self.assertEqual(p_ref["roadClass"], "motorway")
                self.assertGreater(p_ref["roadMultiplier"], 1.8)
                self.assertTrue(p_ref["divided"])

    def test_traffic_profile_keeps_tagged_and_untagged_links_at_unit_multiplier(self):
        # Untagged motorway link (no osm_lanes, no oneway), oneway untagged link, tagged 2-lane link (rules and attrs),
        # vs a motorway mainline.
        untagged_two_way = features([[(-200, 0), (200, 0)]], ["motorway"], subclasses=[(0, "link")])
        untagged_oneway = features([[(-200, 0), (200, 0)]], ["motorway"], subclasses=[(0, "link")])
        untagged_oneway.rules["oneway"] = rules([(0, 1.0)], "float")

        tagged_lanes_rules = features([[(-200, 0), (200, 0)]], ["motorway"], subclasses=[(0, "link")])
        tagged_lanes_rules.rules["oneway"] = rules([(0, 1.0)], "float")
        tagged_lanes_rules.attrs["osm_lanes"] = np.array([2.0], np.float64)

        tagged_lanes_attrs = features([[(-200, 0), (200, 0)]], ["motorway"])
        tagged_lanes_attrs.attrs["subclass"] = np.array(["link"], dtype=object)
        tagged_lanes_attrs.attrs["osm_lanes"] = np.array([2.0], np.float64)

        mainline = features([[(-200, 0), (200, 0)]], ["motorway"])
        mainline.rules["oneway"] = rules([(0, 1.0)], "float")

        for name, f in (("untagged_two_way", untagged_two_way),
                        ("untagged_oneway", untagged_oneway),
                        ("tagged_lanes_rules", tagged_lanes_rules),
                        ("tagged_lanes_attrs", tagged_lanes_attrs)):
            with self.subTest(case=name):
                p = navgraph.build(FRAME, [f], flat, (0.0, 0.0))["trafficProfile"]
                self.assertEqual(p["roadMultiplier"], 1.0, p)
                self.assertTrue(p["roadLink"], p)
                self.assertFalse(p["divided"], p)

        p_main = navgraph.build(FRAME, [mainline], flat, (0.0, 0.0))["trafficProfile"]
        self.assertEqual(p_main["roadMultiplier"], 2.0)
        self.assertFalse(p_main["roadLink"])
        self.assertTrue(p_main["divided"])

    def test_rough_osm_smoothness_marks_road_without_changing_speed_targets(self):
        """Roughness is metadata for the traffic driver profile, not a fabricated speed limit."""
        f = features([[(0, 0), (500, 0)]], ["primary"])
        f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0)])
        f.rules["max_speed_kmh"] = rules([(0, 110.0)], "float")
        f.attrs["osm_smoothness"] = np.array(["bad"], dtype=object)
        g = navgraph.build(FRAME, [f], flat, (0.0, 0.0), mph=False)
        self.assertTrue(g["edges"])
        self.assertTrue(all(abs(e[5] - 110.0 / 3.6) < 0.1 for e in g["edges"]), g["edges"])
        self.assertTrue(all(len(e) > 10 and e[10] is True for e in g["edges"]), "rough flag follows optional edge metadata")
        f.attrs["osm_smoothness"] = np.array(["good"], dtype=object)
        smooth = navgraph.build(FRAME, [f], flat, (0.0, 0.0), mph=False)
        self.assertTrue(all(len(e) <= 10 or e[10] is not True for e in smooth["edges"]),
                        "good/unknown smoothness does not mark the road rough")

    def test_priority_stops_in_the_graph(self):
        """furniture.PRIORITY_STOPS: a residential crossing a primary stops (a stop junction for the AI), its approaches
        below the primary's in drivability, the primary's a little slower than with it off."""
        lines = [[(-100, 0), (0, 0)], [(0, 0), (100, 0)], [(0, -100), (0, 0)], [(0, 0), (0, 100)]]
        con = [(0, "W", 0.0, 0.0), (0, "J", 1.0, 1.0), (1, "J", 0.0, 0.0), (1, "E", 1.0, 1.0),
               (2, "S", 0.0, 0.0), (2, "J", 1.0, 1.0), (3, "J", 0.0, 0.0), (3, "N", 1.0, 1.0)]
        cls = ["primary", "primary", "residential", "residential"]
        import furniture
        off = graph(lines, cls, connectors=con)
        with mock.patch.object(furniture, "PRIORITY_STOPS", True):
            on = graph(lines, cls, connectors=con)
        stops = [s for s in on["signals"] if s["j"] == "cJ"]
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["kind"], "stop")
        self.assertEqual(len(stops[0]["app"]), 2, "the two residential approaches")

        res_on = [e for e in on["edges"] if "cJ" in e[:2] and e[6] < 0.8]
        self.assertTrue(res_on and all(e[6] == furniture.PRIORITY_DRIVABILITY[4] for e in res_on))
        prim_on = sorted(e[5] for e in on["edges"] if "cJ" in e[:2] and e[6] > 0.9)
        prim_off = sorted(e[5] for e in off["edges"] if "cJ" in e[:2] and e[6] > 0.9)
        self.assertEqual(len(prim_on), len(prim_off))
        self.assertTrue(all(a < b for a, b in zip(prim_on, prim_off)), (prim_on, prim_off))

    def test_junction_shares_the_connector(self):
        g = graph([[(0, 0), (100, 0)], [(100, 0), (100, 100)]], ["residential", "residential"],
                  connectors=[(0, "A", 0.0, 0.0), (0, "J", 1.0, 1.0), (1, "J", 0.0, 0.0), (1, "B", 1.0, 1.0)])
        self.assertIn("cJ", g["nodes"])
        links = [e for e in g["edges"] if "cJ" in e[:2]]
        self.assertEqual(len(links), 2, "both roads end at the junction node")
        x, y, z, r = g["nodes"]["cJ"]
        self.assertAlmostEqual(x, 100.0, delta=0.5)
        self.assertAlmostEqual(y, 0.0, delta=0.5)
        self.assertEqual(z, 10.0)
        for e in g["edges"]:
            self.assertEqual((e[3], e[4]), (1, 1), "a two-way residential street: one lane each way")
            self.assertAlmostEqual(e[5], 25 * navgraph.MPH, places=2)

    def test_offset_connector_at_the_widest_road(self):
        """A ramp's line ends 3.3 m off the motorway's joint at their shared connector (I-83 in Baltimore): the node
        stands on the motorway's line, whichever road comes first."""
        for order in (0, 1):
            lines = [[(0, -200), (0, 0)], [(0, 0), (0, 200)], [(60, -150), (3.3, 0)]]
            classes = ["primary", "primary", "residential"]
            con = [(0, "J", 1.0, 1.0), (1, "J", 0.0, 0.0), (2, "J", 1.0, 1.0)]
            if order:
                lines, classes = lines[::-1], classes[::-1]
                con = [(2 - f, c, a, b) for f, c, a, b in con]
            x, y, _z, _r = graph(lines, classes, connectors=con)["nodes"]["cJ"]
            self.assertAlmostEqual(x, 0.0, delta=0.05, msg=order)
            self.assertAlmostEqual(y, 0.0, delta=0.05)

    def test_a_median_crossover_is_kept_from_traffic(self):
        """I-94 near Huntley MT (2026-11-05): a service road across the median between the two carriageways' connectors
        took traffic across into the ditch: it has a track's drivability (below the stock traffic's minimum). A rest
        area's service road between two ramps, and one from the motorway to a frontage road, stay service roads."""
        lines = [[(0, 0), (500, 0)], [(500, 30), (0, 30)],                  # the two carriageways
                 [(250, 0), (250, 30)],                                     # the crossover
                 [(400, -10), (400, -60)],                                  # a ramp off the eastbound
                 [(400, -60), (300, -60)],                                  # the rest area's road, ramp to ramp
                 [(300, -60), (300, -10)],                                  # the ramp back
                 [(100, 0), (100, -80)]]                                    # a service road to a frontage road
        classes = ["motorway", "motorway", "service", "motorway", "service", "motorway", "service"]
        con = [(0, "W", 0.0, 0.0), (0, "X1", 0.5, 0.5), (0, "E", 1.0, 1.0),
               (1, "E2", 0.0, 0.0), (1, "X2", 0.5, 0.5), (1, "W2", 1.0, 1.0),
               (2, "X1", 0.0, 0.0), (2, "X2", 1.0, 1.0),
               (3, "R1", 0.0, 0.0), (3, "R2", 1.0, 1.0), (4, "R2", 0.0, 0.0), (4, "R3", 1.0, 1.0),
               (5, "R3", 0.0, 0.0), (5, "R4", 1.0, 1.0),
               (6, "F0", 0.0, 0.0), (6, "F1", 1.0, 1.0)]
        g = graph(lines, classes, connectors=con, subclass=[(3, "link"), (5, "link")], oneway=[(0, 1.0), (1, 1.0)])
        drive = {frozenset(e[:2]): e[6] for e in g["edges"]}
        self.assertEqual(drive[frozenset(("cX1", "cX2"))], navgraph.DRIVE["track"][0])
        rest = [e[6] for e in g["edges"] if any(n.startswith("s") for n in e[:2]) and {"cR2", "cR3"} & set(e[:2])]
        self.assertTrue(rest and all(d == navgraph.DRIVE["service"][0] for d in rest), "a rest area's road")
        self.assertIn(navgraph.DRIVE["service"][0], [d for k, d in drive.items() if "cF1" in k], "to a frontage road")

    def test_long_edges_split_and_oneway_against_the_geometry(self):
        g = graph([[(0, 0), (300, 0)]], ["secondary"], connectors=[(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0)],
                  oneway=[(0, -1.0)], speeds=[(0, 72.0)])
        self.assertGreaterEqual(len(g["edges"]), 4, "300 m in edges of at most MAX_EDGE_M")
        for e in g["edges"]:
            self.assertEqual(e[2], 1)
            self.assertLess(g["nodes"][e[1]][0], g["nodes"][e[0]][0], "one-way -1: drives against the geometry")
            self.assertEqual((e[3], e[4]), (e[3], 0))
            self.assertAlmostEqual(e[5], 20.0, places=2)
        self.assertTrue(any(e[1] == "cA" for e in g["edges"]))

    def test_not_drivable_and_window(self):
        g = graph([[(0, 0), (50, 0)], [(0, 10), (50, 10)], [(0, 20), (50, 20)], [(5000, 0), (5100, 0)]],
                  ["footway", "service", "residential", "residential"], subclass=[(1, "parking_aisle")])
        ys = {round(n[1]) for n in g["nodes"].values()}
        self.assertEqual(ys, {20}, "only the residential street in the window")

    def test_even_lanes_and_no_parking_lanes(self):
        import roads
        for cls in ("residential", "tertiary", "secondary", "primary"):
            sp = roads.Spec(roads.carriageway(cls, "paved", True), "paved", True, cls, False)
            w = navgraph.driving_width(sp)
            self.assertLessEqual(w, sp.width)
            lo, li = navgraph._lanes(w, False)
            self.assertEqual(lo, li, cls)

    def test_mountain_road_inside_its_edges(self):
        """A switchback pass road (roads._mountain_roads): the AI's half width MOUNTAIN_EDGE_M inside its edge lines
        (a wall and a parapet right at the edge), wider round its widened hairpins; an ordinary rural secondary at its
        lanes' edge."""
        from test_roads import _zigzag
        g = graph([_zigzag(4)], ["secondary"])
        radii = {round(e[7], 2) for e in g["edges"]}
        sp = roads.road_specs(__import__("test_roads").features([_zigzag(4)], ["secondary"]))[0]
        self.assertTrue(sp.mountain)
        leg = round(navgraph.driving_width(sp) / 2 - navgraph.MOUNTAIN_EDGE_M, 2)
        self.assertEqual(min(radii), leg, "the legs: inside the edge lines")
        self.assertGreater(max(radii), leg + 1.0, "round the hairpins: wider (roads.HAIRPIN_WIDEN_M)")
        self.assertLessEqual(max(radii), leg + roads.HAIRPIN_WIDEN_M / 2 + 0.01)
        flat_ = graph([[(0, 0), (300, 0)]], ["secondary"])
        sp2 = roads.road_specs(__import__("test_roads").features([[(0, 0), (300, 0)]], ["secondary"]))[0]
        self.assertEqual({round(e[7], 2) for e in flat_["edges"]}, {round(navgraph.driving_width(sp2) / 2, 2)})

    def test_motorway_defaults_two_lanes(self):
        import roads
        for urban, n in ((False, 2), (True, 2)):
            sp = roads.Spec(roads.carriageway("motorway", "paved", urban, None, True), "paved", urban, "motorway", True)
            self.assertEqual(navgraph._lanes(navgraph.driving_width(sp), True), (n, 0), urban)
        ramp = roads.Spec(roads.LINK_M[1], "paved", False, "motorway", True, link=True, lanes=1)
        self.assertAlmostEqual(navgraph.driving_width(ramp), 4.8)
        self.assertEqual(navgraph._lanes(navgraph.driving_width(ramp), True, ramp.lanes), (1, 0), "a ramp: one lane (GitHub #107)")

    def test_nodes_on_the_curve_of_the_earth(self):
        """10 km from the anchor the ground drawn lies ~7.8 m under the flat plane (the anchor frame's up): the nodes
        too, not at the raw height (the AI's nodes and traffic lights stood over the ground, PR #112's finding)."""
        g = graph([[(0, 10000), (200, 10000)]], ["primary"], centre=(100.0, 10000.0))
        zs = np.array([n[2] for n in g["nodes"].values()])
        self.assertTrue(len(zs))
        drop = 10000.0 ** 2 / (2 * 6371000.0)
        np.testing.assert_allclose(zs, 10.0 - drop, atol=0.15)

    def test_tracks_for_the_follow_ai_not_for_traffic(self):
        """A track is in the graph (GitHub #756: an AI following the player down one drove into the trees) below the
        stock traffic's spawn floor (0.5) and its cars' minimum (0.25), at a slow speed."""
        f = features([[(0, 0), (300, 0)]], ["track"])
        f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0)])
        g = navgraph.build(FRAME, [f], flat, (0.0, 0.0))
        self.assertTrue(g["edges"])
        self.assertTrue(all(e[6] < 0.25 and e[5] <= 15 * navgraph.MPH + 0.01 for e in g["edges"]), g["edges"][:2])

    def test_tunnel_stretch_left_out(self):
        f = features([[(0, 0), (300, 0)]], ["primary"], levels=[(0, -1.0, 0.4, 0.7)])
        f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0)])
        f.rules["max_speed_kmh"] = rules([(0, 70.0)], "float")
        g = navgraph.build(FRAME, [f], flat, (0.0, 0.0))
        for e in g["edges"]:
            mid = (g["nodes"][e[0]][0] + g["nodes"][e[1]][0]) / 2
            self.assertFalse(130 < mid < 200, "an edge over the tunnel")
        self.assertTrue(g["edges"])
        # ... but drawn on the minimap (its "lines"): the stretch from 120 to 210 m covered, end to end
        xs = sorted(x for ln in g["lines"] for x in (ln[0], ln[2]))
        self.assertTrue(g["lines"] and xs[0] <= 130 and xs[-1] >= 200, g["lines"])
        self.assertTrue(all(len(ln) == 6 and abs(ln[1]) < 1 and abs(ln[3]) < 1 for ln in g["lines"]))
        self.assertTrue(all(abs(ln[5] - 70.0 / 3.6) < 0.01 for ln in g["lines"]),
                        "the separate tunnel minimap lines retain the mapped legal limit in m/s")

    def test_a_built_tunnel_is_the_ais_at_its_floor(self):
        """A tunnel the road tiles build (roads.TunnelProfiles' parts: tunnels=) is driven through, its nodes at the
        tunnel's floor; one not built (none given) stays the minimap's line only."""
        f = features([[(0, 0), (300, 0)]], ["primary"], levels=[(0, -1.0, 0.4, 0.7)])
        f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0)])
        fid = str(f.ids[0])
        floor = (np.array([[110.0, 0.0], [220.0, 0.0]]), np.array([3.0, 3.0]))
        g = navgraph.build(FRAME, [f], flat, (0.0, 0.0), tunnels={fid: [floor]})
        if not navgraph.AI_TUNNELS:     # (off until the portals fit their roads: the minimap's line only)
            self.assertTrue(g["lines"])
            with mock.patch.object(navgraph, "AI_TUNNELS", True):
                g = navgraph.build(FRAME, [f], flat, (0.0, 0.0), tunnels={fid: [floor]})
        inside = [n for n in g["nodes"].values() if 130 < n[0] < 200]
        self.assertTrue(inside, "nodes in the tunnel")
        self.assertTrue(all(abs(n[2] - 3.0) < 0.05 for n in inside), [n[2] for n in inside])
        mids = [(g["nodes"][e[0]][0] + g["nodes"][e[1]][0]) / 2 for e in g["edges"]]
        self.assertTrue(any(130 < m < 200 for m in mids), "an edge through it")
        self.assertFalse(g["lines"], "nothing left for the minimap alone")

    def test_open_underpass_uses_the_rendered_road_with_tube_ai_off(self):
        # (an open section: with tunnels under flat ground buried by default, PLANS_FORMAT 57, this flat fixture is
        # only open without the burial)
        self.enterContext(mock.patch.object(roads, "BURY_ON", False))
        f = features([[(-150, 0), (150, 0)]], ["motorway"], flags=[(0, "is_tunnel")])
        f.rules["oneway"] = rules([(0, 1.0)], "float")
        profiles = roads.TunnelProfiles(FRAME, lambda key: f, flat)
        box = (-256, -128, 256, 128)
        chunks = roads._tunnel_chunks(profiles, [f], box)
        self.assertTrue(chunks and not any(c.get("tunnel") for c in chunks), "the renderer builds an open road")
        with mock.patch.object(navgraph, "AI_TUNNELS", False):
            closed, opened = navgraph.tunnel_floors(profiles, [f], box)
            g = navgraph.build(FRAME, [f], flat, (0, 0), tunnels=closed, open_tunnels=opened)
        self.assertTrue(opened)
        self.assertFalse(closed)
        self.assertFalse(g["lines"], "the rendered ground road is connected in the AI graph")
        self.assertTrue(g["edges"])
        self.assertTrue(all(e[2] == 1 and g["nodes"][e[0]][0] < g["nodes"][e[1]][0] for e in g["edges"]),
                        "one-way direction survives")
        plain = features([[(-150, 0), (150, 0)]], ["motorway"])
        plain.rules["oneway"] = f.rules["oneway"]
        expected = navgraph.build(FRAME, [plain], flat, (0, 0))
        self.assertEqual([e[2:] for e in g["edges"]], [e[2:] for e in expected["edges"]],
                         "open roads keep ordinary lanes, speeds and width, without portal narrowing")

    def test_missing_open_floor_elevation_stays_out_of_the_ai_graph(self):
        f = features([[(-150, 0), (150, 0)]], ["motorway"], flags=[(0, "is_tunnel")])

        def missing(lat, lon):
            return np.full(np.broadcast(lat, lon).shape, np.nan)

        profiles = roads.TunnelProfiles(FRAME, lambda key: f, missing)
        box = (-256, -128, 256, 128)
        self.assertFalse(roads._tunnel_chunks(profiles, [f], box), "the renderer skips the invalid floor")
        with mock.patch.object(navgraph, "AI_TUNNELS", False):
            closed, opened = navgraph.tunnel_floors(profiles, [f], box)
            g = navgraph.build(FRAME, [f], flat, (0, 0), tunnels=closed, open_tunnels=opened)
        self.assertFalse(opened, "an unbuilt open floor cannot supply AI heights")
        self.assertFalse(g["edges"], "no AI road crosses the unbuilt section")
        self.assertTrue(all(np.isfinite(n).all() for n in g["nodes"].values()))

    def test_tunnel_floors_skip_invalid_sections_without_losing_valid_ones(self):
        xy = np.array([[0., 0.], [100., 0.]])
        heights = ([3., 4.], [3., np.nan], [np.inf, 4.], [3., -np.inf])
        parts = [(f"road.0#{i}", None, xy, z, 0.) for i, z in enumerate(heights)]
        profiles = SimpleNamespace(parts=lambda *_: parts, open_parts=lambda *_: parts)
        with mock.patch.object(navgraph, "AI_TUNNELS", True):
            closed, opened = navgraph.tunnel_floors(profiles, [], (0, 0, 100, 100))
        for floors in (closed, opened):
            self.assertEqual(set(floors), {"road"})
            self.assertEqual(len(floors["road"]), 1, "skip invalid parts, keeping their valid sibling")
            np.testing.assert_array_equal(floors["road"][0][1], [3., 4.])

    def test_open_profiles_do_not_enable_closed_or_missing_tunnels(self):
        f = features([[(0, 0), (300, 0)]], ["primary"], levels=[(0, -1.0, 0.4, 0.7)])
        fid = str(f.ids[0])
        floor = (np.array([[110.0, 0.0], [220.0, 0.0]]), np.array([3.0, 3.0]))
        with mock.patch.object(navgraph, "AI_TUNNELS", False):
            g = navgraph.build(FRAME, [f], flat, (0, 0), tunnels={fid: [floor]}, open_tunnels={})
        self.assertTrue(g["lines"], "built closed tubes still require their separate opt-in")
        self.assertFalse(any(130 < n[0] < 200 for n in g["nodes"].values()))

    def test_open_floor_coverage_cannot_join_separate_open_sections(self):
        f = features([[(0, 0), (300, 0)]], ["primary"], levels=[(0, -1.0, 0.2, 0.8)])
        fid = str(f.ids[0])
        opened = {fid: [(np.array([[60., 0.], [140., 0.]]), np.array([3., 3.])),
                        (np.array([[150., 0.], [240., 0.]]), np.array([3., 3.]))]}
        with mock.patch.object(navgraph, "AI_TUNNELS", False):
            g = navgraph.build(FRAME, [f], flat, (0, 0), open_tunnels=opened)
        self.assertTrue(any(min(ln[0], ln[2]) < 140 and max(ln[0], ln[2]) > 150 for ln in g["lines"]),
                        "two open sections cannot bridge an unbuilt closed section between them")
        self.assertFalse(navgraph._open_floor(opened[fid], []))

    def test_open_floor_covers_only_the_tunnel_part_of_a_boundary_edge(self):
        f = features([[(0, 0), (300, 0)]], ["primary"], levels=[(0, -1.0, 0.4, 0.7)])
        fid = str(f.ids[0])
        opened = {fid: [(np.array([[120., 0.], [210., 0.]]), np.array([3., 3.]))]}
        with mock.patch.object(navgraph, "AI_TUNNELS", False):
            g = navgraph.build(FRAME, [f], flat, (0, 0), open_tunnels=opened)
        self.assertFalse(g["lines"], "a partly ordinary-road edge needs coverage only over its mapped tunnel range")
        inside = [n for n in g["nodes"].values() if 130 < n[0] < 200]
        self.assertTrue(inside)
        self.assertTrue(all(abs(n[2] - 3.) < .05 for n in inside), "the graph uses the rendered open floor")

    def test_a_one_lane_tunnel_is_the_ais_on_a_motorway_only(self):
        """A one-lane ramp or bore of a motorway or trunk road is driven through (Zurich's Milchbucktunnel was left out);
        a city street's (Park Avenue in Manhattan, a street corner at its mouth) stays the minimap's line."""
        for cls, driven in (("motorway", True), ("trunk", True), ("primary", False), ("service", False)):
            f = features([[(0, 0), (300, 0)]], [cls], levels=[(0, -1.0, 0.4, 0.7)])
            fid = str(f.ids[0])
            floor = (np.array([[120.0, 0.0], [210.0, 0.0]]), np.array([3.0, 3.0]))
            with mock.patch.object(navgraph, "AI_TUNNELS", True), mock.patch.object(navgraph, "driving_width",
                                                                                    lambda spec: 3.8):
                g = navgraph.build(FRAME, [f], flat, (0.0, 0.0), tunnels={fid: [floor]})
            inside = [n for n in g["nodes"].values() if 130 < n[0] < 200]
            self.assertEqual(bool(inside), driven, cls)
            self.assertEqual(not g["lines"], driven, cls)
            self.assertTrue(all(abs(n[2] - 3.0) < 0.05 for n in inside), cls)

    def test_the_approach_narrows_to_the_tube_at_the_portal(self):
        """A road wider than its tunnel's tube narrows to the tube's AI half width at the portal over PORTAL_LEAD_M
        (Fort Pitt: the AI spread its lanes over the wide approach into the pier): the portal node's radius is the
        tube's, the edges near it carry both ends' radii (edge[7] at edge[0], edge[8] at edge[1])."""
        L = navgraph.PORTAL_LEAD_M
        xs = [-200.0, -100.0, -L, -L / 2, 0.0, 50.0, 100.0]       # the portal at 0, the tube from 0 to 100
        nodes = {f"n{k}": [x, 0.0, 0.0, 6.0] for k, x in enumerate(xs)}
        edges = [[f"n{k}", f"n{k + 1}", 0, 2, 2, 25.0, 1.0, 6.0] for k in range(4)]
        tube = [[f"n{k}", f"n{k + 1}", 0, 2, 2, 25.0, 1.0, 4.0] for k in (4, 5)]
        side = ["n9", "n0", 0, 1, 1, 10.0, 1.0, 3.0]         # a narrower road: never widened
        nodes["n9"] = [-200.0, 50.0, 0.0, 3.0]
        navgraph.portal_taper(nodes, edges + tube + [side], {id(e) for e in tube}, {"n5"})

        def r(e):
            return e[7], (e[8] if len(e) > 8 else e[7])
        self.assertEqual(r(edges[0]), (6.0, 6.0), "farther than PORTAL_LEAD_M: as it was")
        self.assertEqual(r(edges[1]), (6.0, 6.0))
        self.assertEqual(r(edges[2]), (6.0, 5.0), "a straight taper")
        self.assertEqual(r(edges[3]), (5.0, 4.0), "the tube's at the portal")
        self.assertEqual(nodes["n4"][3], 4.0, "the portal node's own radius")
        self.assertEqual(nodes["n2"][3], 6.0)
        self.assertEqual([r(e) for e in tube], [(4.0, 4.0)] * 2, "the tube's own edges as they were")
        self.assertEqual(r(side), (3.0, 3.0))
        # a road narrower than the tube: nothing changes
        n2 = {k: list(v) for k, v in nodes.items()}
        e2 = [[f"n{k}", f"n{k + 1}", 0, 1, 1, 25.0, 1.0, 3.0] for k in range(4)]
        navgraph.portal_taper(n2, e2 + tube, {id(e) for e in tube}, {"n5"})
        self.assertTrue(all(len(e) == 8 for e in e2))

    def test_nodes_on_a_bridge_take_its_deck(self):
        f = features([[(0, 0), (200, 0)]], ["primary"])
        f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0)])
        decks = {"id000": [(np.array([(50.0, 0.0), (150.0, 0.0)]), np.array([10.0, 14.0]))]}
        g = navgraph.build(FRAME, [f], flat, (0.0, 0.0), decks=decks)
        on = [n for n in g["nodes"].values() if 55 < n[0] < 145]
        off = [n for n in g["nodes"].values() if n[0] < 40 or n[0] > 160]
        self.assertTrue(on and off)
        for n in on:
            self.assertAlmostEqual(n[2], 10.0 + 4.0 * (n[0] - 50.0) / 100.0, delta=0.05)
        self.assertTrue(all(n[2] == 10.0 for n in off), "the ground (flat 10 m) off the bridge")

    def test_a_lane_section_takes_its_roads_deck(self):
        """A road's lane section ("<road>~lanes<a>-<b>", lanesections.split) stands on the deck planned under the
        road's own id, and the road on its sections' decks: the A7's southbound Zillbach viaduct (2026-11-16) was a
        section in the graphs centred south of its middle and its nodes stood on the valley floor 22-28 m under it."""
        deck = (np.array([(50.0, 0.0), (150.0, 0.0)]), np.array([10.0, 14.0]))
        for fid, key in (("id000~lanes000000000-1000000000", "id000"), ("id000", "id000~lanes200000000-800000000")):
            f = features([[(0, 0), (200, 0)]], ["primary"])
            f.ids = np.array([fid], dtype=object)
            f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0)])
            g = navgraph.build(FRAME, [f], flat, (0.0, 0.0), decks={key: [deck]})
            on = [n for n in g["nodes"].values() if 55 < n[0] < 145]
            self.assertTrue(on, fid)
            for n in on:
                self.assertAlmostEqual(n[2], 10.0 + 4.0 * (n[0] - 50.0) / 100.0, delta=0.05, msg=(fid, key))
            self.assertTrue(all(n[2] == 10.0 for n in g["nodes"].values() if n[0] < 40 or n[0] > 160))
        f = features([[(0, 0), (200, 0)]], ["primary"])
        f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0)])
        g = navgraph.build(FRAME, [f], flat, (0.0, 0.0), decks={"id001~lanes000000000-1000000000": [deck]})
        self.assertTrue(all(n[2] == 10.0 for n in g["nodes"].values()), "another road's deck is never read")

    def test_family_reach_follows_section_placement(self):
        """A section placed further off its road's line than SECTION_DECK_M (a five-lane motorway's right_of:1: 6 m)
        still reads its road's deck, as far as its own placement and no further (Codex review of PR #1395)."""
        deck = (np.array([(0.0, 0.0), (100.0, 0.0)]), np.array([20.0, 20.0]))
        sec = "r~lanes000000000-500000000"
        fam = navgraph._Roads({"r": [deck]}, {"r": 6.0})
        self.assertEqual(navgraph._deck_z(fam, sec, 50.0, 6.5), 20.0)
        self.assertIsNone(navgraph._deck_z(fam, sec, 50.0, 10.5), "past its placement + SECTION_DECK_M")
        self.assertIsNone(navgraph._deck_z(navgraph._Roads({"r": [deck]}), sec, 50.0, 6.5), "no placement known: 4 m")
        self.assertIsNone(navgraph._deck_z(fam, sec, 103.2, 0.0), "the wider reach is sideways: not 3 m past an end")
        self.assertIsNone(navgraph._deck_z(fam, sec, -3.2, 2.0), "nor before its start")
        self.assertEqual(navgraph._deck_z(fam, sec, 101.0, 5.0), 20.0, "1.5 m past an end, placed beside it")
        f = features([[(0, 0), (200, 0)]], ["motorway"])
        f.ids = np.array([sec], dtype=object)
        col = np.empty(1, object)
        col[0] = {"offset": -6.0, "shift": -2.0, "extra": 3.5, "end_off": (-4.0, -6.0)}
        f.attrs[navgraph.lanesections.PROFILE] = col
        self.assertEqual(navgraph._section_shifts([f, None]), {"r": 6.0})

    def test_open_floor_family_reach(self):
        """A lane section placed 6 m beside its road's line still finds the open floor planned under the road's id
        (all the edge's points within the family's sideways reach), not past the floor's ends."""
        floor = (np.array([(0.0, 0.0), (100.0, 0.0)]), np.array([5.0, 5.0]))
        sec = "r~lanes000000000-500000000"
        fam = navgraph._Roads({"r": [floor]}, {"r": 6.0})
        self.assertTrue(navgraph._open_floor_of(fam, sec, [(20.0, 6.0), (80.0, 6.0)]))
        self.assertFalse(navgraph._open_floor_of(fam, sec, [(20.0, 6.0), (104.0, 6.0)]))
        self.assertFalse(navgraph._open_floor_of(navgraph._Roads({"r": [floor]}), sec, [(20.0, 6.0)]))
        self.assertTrue(navgraph._open_floor_of(fam, "r", [(20.0, 1.0)]))
        self.assertFalse(navgraph._open_floor_of(fam, "r", [(20.0, 6.0)]), "the road's own floor: 1.5 m as before")

    def test_deck_keys(self):
        deck = (np.array([(0.0, 0.0), (100.0, 0.0)]), np.array([20.0, 20.0]))
        fam = navgraph._Roads({"r": [deck], "q": [deck]})
        self.assertEqual(navgraph._deck_keys(fam, "r~lanes1-2"), ["r"])
        self.assertEqual(navgraph._deck_keys(fam, "r"), ["r"])
        self.assertEqual(navgraph._deck_keys(fam, "x"), [])
        self.assertEqual(navgraph._deck_keys({"r": [deck]}, "r~lanes1-2"), [])

    def test_deck_z_family_lookup(self):
        deck = (np.array([(0.0, 0.0), (100.0, 0.0)]), np.array([20.0, 20.0]))
        plain = {"r": [deck]}
        self.assertIsNone(navgraph._deck_z(plain, "r~lanes000000000-500000000", 50.0, 0.0), "a plain dict: as before")
        fam = navgraph._Roads(plain)
        self.assertEqual(navgraph._deck_z(fam, "r~lanes000000000-500000000", 50.0, 3.0), 20.0,
                         "a section placed a lane off its road's line still finds the deck")
        self.assertIsNone(navgraph._deck_z(fam, "r~lanes000000000-500000000", 50.0, 5.0), "SECTION_DECK_M")
        self.assertIsNone(navgraph._deck_z(fam, "r", 50.0, 3.0), "its own parts keep the 1.5 m reach")
        self.assertIsNone(navgraph._deck_z(fam, "r~lanes000000000-500000000", 110.0, 0.0), "past the deck's end")
        self.assertIsNone(navgraph._deck_z(fam, "q", 50.0, 0.0), "no other road's")
        self.assertTrue(navgraph._has_parts(fam, "r~lanes1-2") and not navgraph._has_parts(fam, "q"))
        self.assertEqual(navgraph._road_parts(fam, "r~lanes1-2"), [deck])
        self.assertEqual(navgraph._road_parts(fam, "r"), [deck])
        self.assertEqual(navgraph._road_parts({"x": [deck]}, "x~lanes1-2"), ())



def _fixture_graph(roads, country="US", signals=None, oneway=(), window=1100.0, priority=None, urban=True):
    lines, classes, ids, con = [], [], [], []
    for i, r in enumerate(roads):
        pts = [tuple(map(float, p)) for p in r["pts"]]
        ids.append(r["fid"])
        classes.append(r["cls"])
        lines.append(pts)
        arr = np.asarray(pts, float)
        seg = np.hypot(*np.diff(arr, axis=0).T)
        s = np.concatenate([[0.0], np.cumsum(seg)])
        L = float(s[-1])
        for name, at in r["cons"]:
            if at == "start":
                f = 0.0
            elif at == "end":
                f = 1.0
            elif isinstance(at, (tuple, list, np.ndarray)):
                q = np.asarray(at, float)
                best = (1e9, 0.0)
                for j in range(len(arr) - 1):
                    a, b = arr[j], arr[j + 1]
                    ab = b - a
                    l2 = float(ab @ ab)
                    if l2 < 1e-12:
                        continue
                    t = min(1.0, max(0.0, float((q - a) @ ab) / l2))
                    p = a + t * ab
                    d = float(np.hypot(*(q - p)))
                    if d < best[0]:
                        best = (d, (s[j] + t * (s[j + 1] - s[j])) / L)
                f = best[1]
            else:
                f = float(at)
            con.append((i, name, round(f, 6), round(f, 6)))
    f = features(lines, classes, ids=ids, widths=[(i, r["width"]) for i, r in enumerate(roads) if r.get("width")])
    import mapgeom
    f.rules["connectors"] = mapgeom.RuleTable(
        np.array([e[0] for e in con], np.int32), np.array([e[1] for e in con], "<U64"),
        np.array([e[2] for e in con], np.float32), np.array([e[3] for e in con], np.float32))
    f.rules["oneway"] = rules(list(oneway), "float")
    f.rules["max_speed_kmh"] = rules([], "float")
    f.rules["subclass"] = rules([(i, r["subclass"]) for i, r in enumerate(roads) if r.get("subclass")])
    sig = np.zeros((0, 2)) if signals is None else signals
    urban_fn = (lambda la, lo: np.ones(np.shape(la), bool)) if urban else (lambda la, lo: np.zeros(np.shape(la), bool))
    return navgraph.build(FRAME, [f], flat, (0.0, 0.0), urban_fn,
                          signals=sig, country=country, window=window, priority=priority)


def _seg_dist(q, a, b):
    ab = b - a
    l2 = float(ab @ ab)
    t = 0.0 if l2 < 1e-12 else min(1.0, max(0.0, float((q - a) @ ab) / l2))
    return float(np.hypot(*(q - (a + t * ab)))), t


def _closest_edge(g, q, heading):
    nodes = g["nodes"]
    best = (math.inf, None)
    for e in g["edges"]:
        pa = np.asarray(nodes[e[0]][:2], float)
        pb = np.asarray(nodes[e[1]][:2], float)
        d = pb - pa
        L = float(np.hypot(*d))
        if L < 0.1:
            continue
        dot = float((d / L) @ heading)
        if not (dot > 0.5 or (e[2] == 0 and dot < -0.5)):
            continue
        dist, _ = _seg_dist(q, pa, pb)
        if dist < best[0]:
            best = (dist, {e[0], e[1]})
    return best


class SignalsTest(unittest.TestCase):
    def test_no_stop_on_a_link_inside_one_intersection(self):
        import furniture
        roads = [
            dict(fid="id000", cls="residential", pts=[(0.0, 0.0), (0.0, 8.0)],
                 cons=[("J", "start"), ("K", "end")]),
            dict(fid="id001", cls="residential", pts=[(-40.0, 0.0), (0.0, 0.0)],
                 cons=[("W", "start"), ("J", "end")]),
            dict(fid="id002", cls="residential", pts=[(0.0, 0.0), (40.0, 0.0)],
                 cons=[("J", "start"), ("E", "end")]),
            dict(fid="id003", cls="residential", pts=[(0.0, -40.0), (0.0, 0.0)],
                 cons=[("S", "start"), ("J", "end")]),
            dict(fid="id004", cls="residential", pts=[(-40.0, 8.0), (0.0, 8.0)],
                 cons=[("KW", "start"), ("K", "end")]),
            dict(fid="id005", cls="residential", pts=[(0.0, 8.0), (40.0, 8.0)],
                 cons=[("K", "start"), ("KE", "end")]),
            dict(fid="id006", cls="residential", pts=[(0.0, 8.0), (0.0, 48.0)],
                 cons=[("K", "start"), ("KN", "end")]),
        ]
        orig = furniture.junction_controls
        furniture.junction_controls = lambda a, *args, **kw: [(x, furniture.G_STOP) for x in a]
        try:
            g = _fixture_graph(roads, country="US")
        finally:
            furniture.junction_controls = orig
        # (each approach node is its stop's own, navgraph._stop_nodes: the road's far end is behind it)
        far = {"id000": "K/J", "id001": "cW", "id002": "cE", "id003": "cS", "id004": "cKW", "id005": "cKE", "id006": "cKN"}
        by_j = {sg["j"]: {far.get(a[0][1:6], a[0]) for a in sg["app"]} for sg in g["signals"]}
        self.assertEqual(by_j.get("cJ"), {"cW", "cE", "cS"}, "the 8 m link from the next connector gets no stop")
        self.assertEqual(by_j.get("cK"), {"cKW", "cKE", "cKN"}, "and its far arms still stop")
        self.assertNotIn("cK", by_j.get("cJ", set()))
        self.assertNotIn("cJ", by_j.get("cK", set()))

    def _long_road(self, conn="CROSS", dist=5.0, country="US", signals=None, extra=()):
        roads = [
            dict(fid="id000", cls="residential", pts=[(-60.0, 0.0), (0.0, 0.0)],
                 cons=[("W", "start"), ("J", "end")]),
            dict(fid="id001", cls="residential", pts=[(0.0, 0.0), (60.0, 0.0)],
                 cons=[("J", "start"), ("E", "end")]),
            dict(fid="id002", cls="residential", pts=[(0.0, -60.0), (0.0, 0.0)],
                 cons=[("SFAR", "start"), (conn, 1.0 - dist / 60.0), ("J", "end")]),
        ] + list(extra)
        return _fixture_graph(roads, country=country, signals=signals)

    def test_stop_kept_when_an_interior_connector_is_short_of_it(self):
        """Synthetic long road with a crosswalk, sidewalk or driveway connector 5 to 9 m before cJ: the stop is
        emitted at the standard distance and on the approach edge that contains it."""
        for conn in ("CROSS", "SWALK", "DRIVE"):
            anchor = None
            for dist in (5.0, 8.0, 9.0):
                with self.subTest(connector=conn, dist=dist):
                    g = self._long_road(conn, dist)
                    got = {sg["j"] for sg in g["signals"]}
                    self.assertIn("cJ", got)
                    sg = next(s for s in g["signals"] if s["j"] == "cJ")
                    self.assertEqual(len(sg["app"]), 1)
                    app = sg["app"][0]
                    q = np.asarray(app[1:3], float)
                    jxy = np.asarray(g["nodes"]["cJ"][:2], float)
                    cname = "c" + conn
                    cxy = np.asarray(g["nodes"][cname][:2], float)
                    qdist = float(np.hypot(*(q - jxy)))
                    cdist = float(np.hypot(*(cxy - jxy)))
                    if qdist > cdist:
                        self.assertNotEqual(app[0], cname, "stop point before the connector stays on its edge")
                        near = cname
                    else:
                        self.assertEqual(app[0], cname)
                        near = "cJ"
                    heading = np.asarray(app[4:6], float)
                    self.assertGreater(float(heading @ (jxy - q) / max(np.hypot(*(jxy - q)), 1e-9)), 0.9,
                                       "stop direction is toward the junction")
                    edge = {app[0], near}
                    self.assertIn(edge, [{e[0], e[1]} for e in g["edges"]], "app[0] is a graph node on the edge")
                    pa, pb = (np.asarray(g["nodes"][x][:2], float) for x in edge)
                    perp, t = _seg_dist(q, pa, pb)
                    self.assertLessEqual(perp, 5.0)
                    self.assertTrue(0.0 <= t <= 1.0, "stop point projects onto the approach edge")
                    dmin, best = _closest_edge(g, q, heading)
                    self.assertEqual(best, edge)
                    if anchor is None:
                        anchor = q
                    else:
                        self.assertLess(float(np.hypot(*(q - anchor))), 0.1,
                                        "the connector's distance does not move the standard stop point")
                    if dist == 5.0:
                        self.assertGreater(qdist, cdist, "crosswalk 5 m out: stop line stays before it")

    def _interior_with_service(self, join_at, cls="service"):
        y = -8.0 if join_at == "CROSS" else -11.0
        roads = [
            dict(fid="id000", cls="residential", pts=[(-60.0, 0.0), (0.0, 0.0)],
                 cons=[("W", "start"), ("J", "end")]),
            dict(fid="id001", cls="residential", pts=[(0.0, 0.0), (60.0, 0.0)],
                 cons=[("J", "start"), ("E", "end")]),
            dict(fid="id002", cls="residential", pts=[(0.0, -60.0), (0.0, 0.0)],
                 cons=[("SFAR", "start"), ("PREV", 49.0 / 60.0), ("CROSS", 52.0 / 60.0), ("J", "end")]),
            dict(fid="id003", cls=cls, pts=[(30.0, y), (0.0, y)],
                 cons=[("SVFAR", "start"), (join_at, "end")]),
        ]
        return _fixture_graph(roads, country="US")

    def test_service_driveway_connector_is_looked_past_as_interior(self):
        """A service road (driveway/alley) touching the approach road is an interior connector, not a real
        junction: the stop is emitted both when it touches the near connector and when it touches an earlier
        connector under 15 m from cJ; a residential road in either place still keeps the skip."""
        for join_at in ("CROSS", "PREV"):
            with self.subTest(join_at=join_at, road="service"):
                g = self._interior_with_service(join_at, "service")
                got = [s for s in g["signals"] if s["j"] == "cJ"]
                self.assertEqual(len(got), 1, "service driveway is looked past as an interior point")
                self.assertEqual(got[0]["kind"], "stop")
                self.assertEqual(len(got[0]["app"]), 1)
            with self.subTest(join_at=join_at, road="residential"):
                g = self._interior_with_service(join_at, "residential")
                self.assertEqual([s for s in g["signals"] if s["j"] == "cJ"], [],
                                 "a real road junction keeps the short-approach skip")

    def test_a_service_crossing_behind_the_stop_has_no_stop_line_of_its_own(self):
        """Two service roads meeting the approach 9 m before the junction: one stop line, the junction's (whatever the
        all-way coin says at the service roads' connector)."""
        import furniture
        extra = [dict(fid="id003", cls="service", pts=[(30.0, -9.0), (0.0, -9.0)],
                      cons=[("SE", "start"), ("CROSS", "end")]),
                 dict(fid="id004", cls="service", pts=[(-30.0, -9.0), (0.0, -9.0)],
                      cons=[("SW", "start"), ("CROSS", "end")])]
        for coin in (0.0, 1.0):
            with self.subTest(coin=coin), mock.patch.object(furniture, "_h01", lambda *a, c=coin: c):
                g = self._long_road("CROSS", 9.0, extra=extra)
                self.assertEqual([(s["j"], len(s["app"])) for s in g["signals"]], [("cJ", 1)])

    def test_short_link_between_two_real_junctions_still_skips(self):
        roads = [
            dict(fid="id000", cls="primary", pts=[(-60.0, 0.0), (0.0, 0.0)],
                 cons=[("W1", "start"), ("J1", "end")]),
            dict(fid="id001", cls="primary", pts=[(0.0, 0.0), (60.0, 0.0)],
                 cons=[("J1", "start"), ("E1", "end")]),
            dict(fid="id002", cls="primary", pts=[(-60.0, -12.0), (0.0, -12.0)],
                 cons=[("W2", "start"), ("J2", "end")]),
            dict(fid="id003", cls="primary", pts=[(0.0, -12.0), (60.0, -12.0)],
                 cons=[("J2", "start"), ("E2", "end")]),
            dict(fid="id004", cls="residential", pts=[(0.0, -12.0), (0.0, 0.0)],
                 cons=[("J2", "start"), ("XM", 0.5), ("J1", "end")]),
        ]
        g = _fixture_graph(roads)
        self.assertEqual(g["signals"], [], "a crosswalk on a 12 m link between real junctions keeps the skip")

    def test_signals_and_non_us_short_approach_unchanged(self):
        sig = np.array([[0.0, 0.0]])
        g = self._long_road("CROSS", 9.0, country="US", signals=sig)
        sg = next(s for s in g["signals"] if s["j"] == "cJ")
        self.assertEqual(sg["kind"], "signal")
        got = {a[0] for a in sg["app"]}
        self.assertEqual(len(got), 2)
        self.assertNotIn("cCROSS", got)
        self.assertNotIn("cSFAR", got)
        self.assertTrue(any(g["nodes"][a][0] < -20.0 for a in got))
        self.assertTrue(any(g["nodes"][a][0] > 20.0 for a in got))
        for country in ("GB", "DE"):
            with self.subTest(country=country):
                g = self._long_road("CROSS", 9.0, country=country)
                self.assertEqual([s for s in g["signals"] if s["j"] == "cJ"], [])

    def test_stop_point_clamped_to_the_approach_edge(self):
        """Another road closer to the standard stop point than the approach: the stop point is clamped onto the
        approach edge on the same road (the three candidate-edge exceptions in the offline probe)."""
        extra = [dict(fid="id003", cls="residential", pts=[(2.6, -20.0), (2.6, 8.0)],
                      cons=[("OVS", "start"), ("OVN", "end")])]
        g = self._long_road("CROSS", 5.0, extra=extra)
        got = {sg["j"] for sg in g["signals"]}
        self.assertIn("cJ", got)
        app = next(s for s in g["signals"] if s["j"] == "cJ")["app"][0]
        q = np.asarray(app[1:3], float)
        jxy = np.asarray(g["nodes"]["cJ"][:2], float)
        self.assertNotEqual(app[0], "cCROSS")
        self.assertGreater(q[0], jxy[0] + 0.3, "still on the side coming in, not on the centreline")
        self.assertLess(q[0], jxy[0] + 1.3, "and nearer to it than to the other road")
        self.assertGreater(float(np.hypot(*(q - jxy))), 5.0)
        d, edge = _closest_edge(g, q, np.asarray(app[4:6], float))
        self.assertAlmostEqual(d, q[0] - jxy[0], delta=0.05)
        self.assertEqual(edge, {app[0], "cCROSS"})

    def test_us_stop_point_compensates_car_front_and_projects_on_approach_edge(self):
        """A US stop with a mapped node 10 m out: the AI point is S + 2.7 m (the mapped station plus the 0.5 m sign
        and 2.2 m stock-AI front overrun), on the approach edge's incoming half (not edge + 2.0 as on base)."""
        roads = [
            dict(fid="id000", cls="primary", pts=[(-60.0, 0.0), (0.0, 0.0)], cons=[("W", "start"), ("J", "end")]),
            dict(fid="id001", cls="primary", pts=[(0.0, 0.0), (60.0, 0.0)], cons=[("J", "start"), ("E", "end")]),
            dict(fid="id002", cls="residential", pts=[(0.0, -60.0), (0.0, 0.0)],
                 cons=[("SFAR", "start"), ("J", "end")]),
        ]
        pri = np.array([[0.0, -10.0, 1.0, 0.0, 0.0]])
        g = _fixture_graph(roads, priority=pri, urban=False)
        sg = next(s for s in g["signals"] if s["j"] == "cJ")
        self.assertEqual(sg["kind"], "stop")
        app = sg["app"][0]
        q = np.asarray(app[1:3], float)
        jxy = np.asarray(g["nodes"]["cJ"][:2], float)
        heading = np.asarray(app[4:6], float)
        along = float((q - jxy) @ np.asarray([0.0, -1.0]))
        self.assertAlmostEqual(along, 10.0 + 2.7, delta=0.05,
                               msg="AI stop point at the mapped station S + 2.7 m (base: edge + 2.0)")
        self.assertTrue(sg.get("calibrated"), "US stop entries are marked calibrated for the Lua driver styles")
        edge = {app[0], "cJ"}
        self.assertIn(edge, [{e[0], e[1]} for e in g["edges"]])
        perp, t = _seg_dist(q, np.asarray(g["nodes"][app[0]][:2], float), jxy)
        self.assertTrue(0.0 <= t <= 1.0 and perp <= 5.0, "stop point projects on the approach edge")
        self.assertEqual(_closest_edge(g, q, heading)[1], edge)

    def test_us_stop_point_follows_bending_approach_centerline(self):
        """US stop on a stem that bends west just after the junction: S + 2.7 m measured along the bent centreline,
        offset to the kerb-side half lane from the local tangent (the old point uses the junction
        ray and lands off the pavement)."""
        bend = [(0.0, 0.0), (0.0, -2.0), (-0.5, -4.0), (-2.0, -6.0), (-4.5, -8.0), (-7.5, -10.0),
                (-11.0, -12.0), (-15.0, -14.0)]
        roads = [
            dict(fid="id000", cls="primary", width=8.6, pts=[(-100.0, 0.0), (0.0, 0.0)],
                 cons=[("W", "start"), ("J", "end")]),
            dict(fid="id001", cls="primary", width=8.6, pts=[(0.0, 0.0), (100.0, 0.0)],
                 cons=[("J", "start"), ("E", "end")]),
            dict(fid="id002", cls="residential", width=7.2, pts=[(x, y) for x, y in bend[::-1]],
                 cons=[("SFAR", "start"), ("J", "end")]),
        ]
        g = _fixture_graph(roads, country="US")
        sg = next(s for s in g["signals"] if s["j"] == "cJ")
        app = sg["app"][0]
        q = np.asarray(app[1:3], float)
        width = 7.2
        station = 8.6 / 2 + 4.5 + 2.7
        pts = np.asarray(bend, float)
        seg = pts[1:] - pts[:-1]
        L = np.hypot(seg[:, 0], seg[:, 1])
        ss = np.concatenate([[0.0], np.cumsum(L)])
        v = q - pts[:-1]
        t = np.clip((v * seg).sum(1) / (L * L), 0.0, 1.0)
        proj = pts[:-1] + t[:, None] * seg
        k = int(np.hypot(*(proj - q).T).argmin())
        u = seg[k] / L[k]
        right = np.array([-u[1], u[0]])
        arc = float(ss[k] + t[k] * L[k])
        lat = float((q - proj[k]) @ right)
        self.assertAlmostEqual(arc, station, delta=0.15,
                               msg="AI stop at S + 2.7 m measured along the bent street centreline")
        self.assertAlmostEqual(lat, width / 4, delta=0.05,
                               msg="AI stop offset to the kerb-side half lane along the local tangent")
        self.assertLessEqual(lat - width / 2, 0.01, "AI stop on the pavement")
        old_q = np.array([width / 4, -station])
        v0 = old_q - pts[:-1]
        t0 = np.clip((v0 * seg).sum(1) / (L * L), 0.0, 1.0)
        proj0 = pts[:-1] + t0[:, None] * seg
        old_dist = float(np.hypot(*(proj0 - old_q).T).min())
        self.assertGreater(old_dist - width / 2, 1.0, "fixture: the old junction-ray stop is off the bent pavement")
        self.assertTrue(sg.get("calibrated"))

    def test_us_stop_ignores_a_sidewalk_connector_without_a_painted_crosswalk(self):
        """A sidewalk's connector on the approach, no crosswalk painted there and no mapped stop: the sign and the line
        cannot know of it, so the AI stop keeps to their station too (4.5 m from the edge, and 2.7 m behind it)."""
        import furniture
        for dist in (6.0, 12.0):
            with self.subTest(connector_m=dist):
                roads = [
                    dict(fid="id000", cls="primary", pts=[(-60.0, 0.0), (0.0, 0.0)],
                         cons=[("W", "start"), ("J", "end")]),
                    dict(fid="id001", cls="primary", pts=[(0.0, 0.0), (60.0, 0.0)],
                         cons=[("J", "start"), ("E", "end")]),
                    dict(fid="id002", cls="residential", pts=[(0.0, -60.0), (0.0, 0.0)],
                         cons=[("SFAR", "start"), ("CROSS", (60.0 - dist) / 60.0), ("J", "end")]),
                    dict(fid="id003", cls="residential", subclass="sidewalk", pts=[(30.0, -dist), (0.0, -dist)],
                         cons=[("SWFAR", "start"), ("CROSS", "end")]),
                ]
                seen = []
                real = furniture.us_stop_station

                def station(wide, mapped_s=None, crosswalk_edge=None, length=float("inf")):
                    seen.append((wide, mapped_s, crosswalk_edge))
                    return real(wide, mapped_s, crosswalk_edge, length)
                with mock.patch.object(furniture, "us_stop_station", station):
                    g = _fixture_graph(roads)
                app = next(s for s in g["signals"] if s["j"] == "cJ")["app"][0]
                self.assertEqual([s[1:] for s in seen], [(None, None)], "no mapped stop, no painted crosswalk")
                q = np.asarray(app[1:3], float) - np.asarray(g["nodes"]["cJ"][:2], float)
                self.assertAlmostEqual(-float(q[1]), seen[0][0] + furniture.US_STOP_DEFAULT_M
                                       + furniture.US_STOP_AI_OFFSET_M, delta=0.08)

    def _anaheim_790(self):
        return [
            dict(fid="405d8969-78a3-48cd-a563-b3eeca009698", cls="residential",
                 pts=[(-224.83, 434.22), (-28.23, 593.18), (-20.36, 593.78), (-15.81, 594.19), (-14.9, 594.27)],
                 cons=[("941339cb-afcf-4976-9736-4d82b244621e", "start"),
                       ("684aa0dc-3ad6-442c-a78f-a1fd9b126063", (-20.59, 593.76)),
                       ("cab786bd-71b6-4b2f-9421-97d6c0c28f1c", "end")]),
            dict(fid="023237ab-6bda-4163-a37b-072089b839f2", cls="tertiary",
                 pts=[(-17.87, 695.54), (-17.87, 685.66), (-14.9, 594.27)],
                 cons=[("d66c30c4-47b1-4a49-815a-723def0de035", "start"),
                       ("59b4f8ce-d09b-447c-8db6-fa07e050c2d3", (-17.87, 685.66)),
                       ("cab786bd-71b6-4b2f-9421-97d6c0c28f1c", "end")]),
            dict(fid="c8f1cd65-0086-42fd-94b3-2c52b6fdcfd6", cls="tertiary",
                 pts=[(-14.9, 594.27), (-9.0, 500.0), (-4.97, 297.87)],
                 cons=[("cab786bd-71b6-4b2f-9421-97d6c0c28f1c", "start"),
                       ("341e10c8-b807-4ebd-8635-06239771e669", "end")]),
            dict(fid="7161ec84-37d9-475b-8c76-7775c3329af8", cls="residential",
                 pts=[(-14.9, 594.27), (-2.99, 594.77)],
                 cons=[("cab786bd-71b6-4b2f-9421-97d6c0c28f1c", "start"),
                       ("136965e7-1839-464e-a3ed-afeb05c595f6", "end")]),
            dict(fid="e4842827-0046-4107-8138-4883b83de446", cls="tertiary",
                 pts=[(60.0, 584.0), (-2.99, 594.77)],
                 cons=[("FarE", "start"), ("136965e7-1839-464e-a3ed-afeb05c595f6", "end")]),
            dict(fid="77a68daa-9b29-4fcc-ae58-24843c5faa23", cls="tertiary",
                 pts=[(-2.99, 594.77), (60.0, 600.0)],
                 cons=[("136965e7-1839-464e-a3ed-afeb05c595f6", "start"), ("Far77", "end")]),
        ]

    def test_anaheim_879790_stop_before_interior_sidewalk_connector(self):
        """Overture 2026-11-18.0 layout at 33.879790,-117.765839: sidewalk connector 684aa0dc 5.7 m before
        ccab786bd. The shared painted-crosswalk station puts the stop farther back on the 405d8969 approach edge,
        still before the painted crosswalk and on the edge nearest the stop point (not on the median link)."""
        g = _fixture_graph(self._anaheim_790())
        jn = "ccab786bd-71b6-4b2f-9421-97d6c0c28f1c"
        xnode = "c684aa0dc-3ad6-442c-a78f-a1fd9b126063"
        got = {sg["j"] for sg in g["signals"]}
        self.assertIn(jn, got)
        app = next(s for s in g["signals"] if s["j"] == jn)["app"][0]
        q = np.asarray(app[1:3], float)
        jxy = np.asarray(g["nodes"][jn][:2], float)
        xxy = np.asarray(g["nodes"][xnode][:2], float)
        self.assertTrue(str(app[0]).startswith("s405d8969-"), app[0])
        self.assertNotEqual(app[0], xnode)
        self.assertGreater(float(np.hypot(*(q - jxy))), float(np.hypot(*(xxy - jxy))),
                           "stop line stays before the crosswalk connector")
        heading = np.asarray(app[4:6], float)
        edge = _closest_edge(g, q, heading)[1]          # the painted crosswalk station lies past the connector
        self.assertIn(app[0], edge)
        self.assertTrue(all(str(nm).startswith("s405d8969-") or nm == xnode for nm in edge), edge)
        self.assertIn(edge, [{e[0], e[1]} for e in g["edges"]])
        other = next(nm for nm in edge if nm != app[0])
        perp, t = _seg_dist(q, np.asarray(g["nodes"][app[0]][:2], float),
                            np.asarray(g["nodes"][other][:2], float))
        self.assertTrue(0.0 <= t <= 1.0 and perp <= 5.0)
        self.assertEqual(_closest_edge(g, q, heading)[1], edge)
        self.assertNotIn("c136965e7-1839-464e-a3ed-afeb05c595f6",
                         {a[0] for s in g["signals"] if s["j"] == jn for a in s["app"]},
                         "the 11.9 m median link 7161ec84 at 33.879916 stays skipped")

    def test_anaheim_879916_median_link_stays_skipped(self):
        """Overture 2026-11-18.0 layout: the 11.9 m median link 7161ec84 at 33.879916,-117.765571 stays skipped."""
        g = _fixture_graph(self._anaheim_790())
        cab = "ccab786bd-71b6-4b2f-9421-97d6c0c28f1c"
        c136 = "c136965e7-1839-464e-a3ed-afeb05c595f6"
        self.assertFalse([s for s in g["signals"] if s["j"] == c136])
        self.assertFalse([a for s in g["signals"] if s["j"] == cab for a in s["app"] if a[0] == c136])

    def _anaheim_720(self):
        return [
            dict(fid="c166c82d-a8e0-4afb-b486-bc7ee5c7b447", cls="residential",
                 pts=[(-129.04, 770.13), (-41.39, 698.73), (-38.54, 698.11), (-35.67, 697.63),
                      (-32.78, 697.27), (-25.32, 696.53), (-19.73, 695.8), (-18.8, 695.67), (-17.87, 695.54)],
                 cons=[("780d72ab-f881-4d31-9482-4c4c51c95d27", "start"),
                       ("e7f7b17d-eef9-4698-891f-e1b92856df87", (-25.2, 696.51)),
                       ("d66c30c4-47b1-4a49-815a-723def0de035", "end")]),
            dict(fid="023237ab-6bda-4163-a37b-072089b839f2", cls="tertiary",
                 pts=[(-17.87, 695.54), (-17.87, 685.66), (-14.9, 594.27)],
                 cons=[("d66c30c4-47b1-4a49-815a-723def0de035", "start"),
                       ("59b4f8ce-d09b-447c-8db6-fa07e050c2d3", (-17.87, 685.66)),
                       ("cab786bd-71b6-4b2f-9421-97d6c0c28f1c", "end")]),
            dict(fid="d2029f0f-c12d-4503-b62d-b4b9bd87fb27", cls="tertiary",
                 pts=[(81.38, 928.7), (-17.87, 695.54)],
                 cons=[("c7ac493b-4017-4df9-bb3b-5601a54ea6eb", "start"),
                       ("d66c30c4-47b1-4a49-815a-723def0de035", "end")]),
            dict(fid="2ab78181-e479-4ca7-8da3-6056b05c421a", cls="residential",
                 pts=[(-17.87, 695.54), (-6.46, 694.55)],
                 cons=[("d66c30c4-47b1-4a49-815a-723def0de035", "start"),
                       ("7dd0528c-1989-4f5c-8211-1e310fbb64b6", "end")]),
            dict(fid="684e771e-1665-4459-9d5a-74caefeb0fc3", cls="tertiary",
                 pts=[(-6.46, 694.55), (40.0, 680.0)],
                 cons=[("7dd0528c-1989-4f5c-8211-1e310fbb64b6", "start"), ("Far684", "end")]),
            dict(fid="fcb44173-2a64-475f-89e7-9cc59db4343f", cls="residential",
                 pts=[(-6.46, 694.55), (0.91, 693.58), (50.0, 685.0)],
                 cons=[("7dd0528c-1989-4f5c-8211-1e310fbb64b6", "start"),
                       ("392fc5d4-aaa2-4ad1-afe2-d35cdba22485", (0.91, 693.58)), ("FarFcb", "end")]),
        ]

    def test_anaheim_880720_stop_and_880808_median_link(self):
        """Overture 2026-11-18.0 layout at 33.880720,-117.765887 and the 11.5 m median link 2ab78181 at
        33.880808,-117.765597 (cd66c30c4 to c7dd0528c)."""
        g = _fixture_graph(self._anaheim_720())
        jn = "cd66c30c4-47b1-4a49-815a-723def0de035"
        other = "c7dd0528c-1989-4f5c-8211-1e310fbb64b6"
        self.assertIn(jn, {sg["j"] for sg in g["signals"]})
        app = next(s for s in g["signals"] if s["j"] == jn)["app"][0]
        q = np.asarray(app[1:3], float)
        heading = np.asarray(app[4:6], float)
        near = jn if app[0] == "ce7f7b17d-eef9-4698-891f-e1b92856df87" else "ce7f7b17d-eef9-4698-891f-e1b92856df87"
        edge = {app[0], near}
        self.assertIn(edge, [{e[0], e[1]} for e in g["edges"]])
        perp, t = _seg_dist(q, np.asarray(g["nodes"][app[0]][:2], float),
                            np.asarray(g["nodes"][near][:2], float))
        self.assertTrue(0.0 <= t <= 1.0 and perp <= 5.0)
        self.assertEqual(_closest_edge(g, q, heading)[1], edge)
        self.assertFalse([a for s in g["signals"] if s["j"] == jn for a in s["app"] if a[0] == other])
        self.assertFalse([a for s in g["signals"] if s["j"] == other for a in s["app"] if a[0] == jn],
                         "the 11.5 m median link 2ab78181 at 33.880808 stays skipped")

    def test_anaheim_873519_stop_at_interior_bridleway_connector(self):
        """Overture 2026-11-18.0 layout at 33.873519,-117.768882: bridleway connector cfdb214cb 10.4 m before
        cc7b1e250 on road ec52d980; the painted-crosswalk station keeps the stop on that approach edge."""
        roads = [
            dict(fid="ec52d980-804b-4336-b2a2-98c8fe37ca2c", cls="residential",
                 pts=[(-313.68, -62.26), (-302.66, -96.64), (-299.29, -103.76), (-296.04, -110.59),
                      (-294.82, -113.14)],
                 cons=[("f12436f7-0581-4f3d-9041-49b2043f06c6", "start"),
                       ("fdb214cb-4a50-4515-bcfc-1d72cf08081e", (-299.29, -103.76)),
                       ("c7b1e250-7f37-4b06-b787-3e03abb5c60c", "end")]),
            dict(fid="b673f913-ac78-41ac-bc03-a5ff7ded4ec1", cls="primary",
                 pts=[(-286.39, -109.19), (-294.82, -113.14)],
                 cons=[("63191331-4569-4460-9cd3-3c8dd9e7d3c8", "start"),
                       ("c7b1e250-7f37-4b06-b787-3e03abb5c60c", "end")]),
            dict(fid="f0d0ed91-4bc4-4acd-a860-b4d5a61856d5", cls="primary",
                 pts=[(-294.82, -113.14), (-295.68, -113.57), (-309.35, -120.39), (-531.58, -262.83)],
                 cons=[("c7b1e250-7f37-4b06-b787-3e03abb5c60c", "start"),
                       ("34e9ac05-4986-4e38-a90f-e3f83ee8d9a7", "end")]),
            dict(fid="e7c16a99-3d16-42a0-a143-5a4f33a5c8c1", cls="residential",
                 pts=[(-294.82, -113.14), (-289.86, -123.52)],
                 cons=[("c7b1e250-7f37-4b06-b787-3e03abb5c60c", "start"),
                       ("58cdc7fa-1d9f-40e0-aed7-a4fbc9396664", "end")]),
        ]
        g = _fixture_graph(roads, oneway=[(0, 1.0)])
        jn = "cc7b1e250-7f37-4b06-b787-3e03abb5c60c"
        self.assertIn(jn, {sg["j"] for sg in g["signals"]})
        app = next(s for s in g["signals"] if s["j"] == jn)["app"][0]
        q = np.asarray(app[1:3], float)
        edge = _closest_edge(g, q, np.asarray(app[4:6], float))[1]
        self.assertIn(app[0], edge)
        self.assertTrue(all(str(nm).startswith("sec52d980-") or nm == "cfdb214cb-4a50-4515-bcfc-1d72cf08081e"
                            for nm in edge), edge)
        self.assertIn(edge, [{e[0], e[1]} for e in g["edges"]])
        other = next(nm for nm in edge if nm != app[0])
        perp, t = _seg_dist(q, np.asarray(g["nodes"][app[0]][:2], float),
                            np.asarray(g["nodes"][other][:2], float))
        self.assertTrue(0.0 <= t <= 1.0 and perp <= 5.0)
        self.assertEqual(_closest_edge(g, q, np.asarray(app[4:6], float))[1], edge)

    def _blaine(self):
        return [
            dict(fid="604d570e-bd53-4307-9789-976dfe8b40d9", cls="unclassified",
                 pts=[(-19.61, -7.27), (-8.82, -6.93), (-7.84, -6.87), (-7.7, -6.86), (-7.61, -6.84),
                      (-7.52, -6.81), (-7.43, -6.77), (-7.34, -6.73), (-7.26, -6.68), (-7.18, -6.62),
                      (-5.71, -5.27), (-3.49, -3.05), (-0.4, 0.29), (0.93, 1.77), (1.58, 2.52)],
                 cons=[("f387315a-be00-4eae-85da-57d86908de92", "start"),
                       ("0fa084da-22b8-481c-9416-5a2cfa0aec0c", (-8.05, -6.89)),
                       ("1e63f015-e704-49e4-83d0-ff63843ef1ab", "end")]),
            dict(fid="b221b8bb-4405-4a9b-91cc-0720e073459f", cls="unclassified",
                 pts=[(-10.59, 2.52), (1.58, 2.52)],
                 cons=[("e53da96b-c9d3-4f29-94ec-7a293a939f10", "start"),
                       ("1e63f015-e704-49e4-83d0-ff63843ef1ab", "end")]),
            dict(fid="fa7005e5-cc5a-41d6-9328-e55b959e3f49", cls="unclassified",
                 pts=[(1.58, 2.52), (7.08, 2.52)],
                 cons=[("1e63f015-e704-49e4-83d0-ff63843ef1ab", "start"),
                       ("c07b3703-ec1a-4aad-bf28-453c5afd5d29", "end")]),
            dict(fid="8bb1ad0f-c236-417a-aee9-1027d84a0f68", cls="residential",
                 pts=[(7.08, 2.52), (7.08, 37.35)],
                 cons=[("c07b3703-ec1a-4aad-bf28-453c5afd5d29", "start"),
                       ("e43f2057-5335-4dc6-bda5-93caafc85a71", (7.08, 13.56)),
                       ("a59f5e77-db7d-4670-907e-3e4489472ab9", (7.08, 16.77)),
                       ("162da30d-faae-4e8b-84c2-b0f66a1f3f32", "end")]),
            dict(fid="ded9d423-8631-4656-b450-70c150cb3522", cls="residential",
                 pts=[(7.08, -31.14), (7.08, 2.52)],
                 cons=[("cbde8309-2699-4f9b-8c7b-eb084a9b401d", "start"),
                       ("c07b3703-ec1a-4aad-bf28-453c5afd5d29", "end")]),
        ]

    def test_blaine_short_link_keeps_feeder_stop_only(self):
        """Overture 2026-11-18.0 layout at Blaine 48.997510,-122.749901: 5.5 m link fa7005e5 between
        c1e63f015 and cc07b3703 keeps the base feeder stop at 48.997470,-122.749917 and gets no second stop."""
        g = _fixture_graph(self._blaine())
        jn = "c1e63f015-e704-49e4-83d0-ff63843ef1ab"
        other = "cc07b3703-ec1a-4aad-bf28-453c5afd5d29"
        sigs = [s for s in g["signals"] if s["j"] == jn]
        self.assertEqual(len(sigs), 1)
        self.assertEqual(len(sigs[0]["app"]), 1)
        app = sigs[0]["app"][0]
        # (the shared US stop station: painted/default line station, AI point 2.7 m behind it; the feeder 604d570e
        # bends near the junction, so the stop follows its centreline: 0.65 m off the old junction-ray point
        # (-4.56, -8.39), still on the feeder approach before the short link)
        self.assertAlmostEqual(app[1], -5.19, delta=0.1)
        self.assertAlmostEqual(app[2], -8.19, delta=0.1)
        self.assertFalse([s for s in g["signals"] if s["j"] == other],
                         "no second stop on the 5.5 m link fa7005e5")
        self.assertNotIn(other, {a[0] for s in g["signals"] for a in s["app"] if s["j"] == jn})

    def test_via_santana_short_link_has_no_second_stop(self):
        """Overture 2026-11-18.0 layout at Via Santana 33.877184,-117.765007: 8.4 m link 164858d8 between
        c813e5d3e and c911165ea gets no second stop; the c813e5d3e feeder stop stays."""
        roads = [
            dict(fid="164858d8-22b3-49a9-b4da-51212ec071e0", cls="residential",
                 pts=[(52.6, 295.9), (52.1, 304.3)],
                 cons=[("813e5d3e-220a-4310-b1a1-b9d79f95f2d9", "start"),
                       ("911165ea-1455-427b-85f9-cdf6815d5ae3", "end")]),
            dict(fid="49bd202f-d430-4998-81b1-01e4e7c045f2", cls="residential",
                 pts=[(6.44, 298.37), (52.65, 293.89)],
                 cons=[("a57c8d07-409d-4c4c-92a5-18a1a03bfc85", "start"),
                       ("813e5d3e-220a-4310-b1a1-b9d79f95f2d9", "end")]),
            dict(fid="54ca81f7-9645-4ff8-a8da-53d0affebab0", cls="residential",
                 pts=[(54.09, 257.86), (52.6, 295.9)],
                 cons=[("d8e191a9-ad6e-429e-aec7-251ac3721747", "start"),
                       ("813e5d3e-220a-4310-b1a1-b9d79f95f2d9", "end")]),
            dict(fid="5f86c7e7-44b8-4e5e-b1b4-b06e8e07b44c", cls="residential",
                 pts=[(120.09, 524.62), (52.1, 304.3)],
                 cons=[("68a3aa75-4767-42de-83a7-03030281dad0", "start"),
                       ("911165ea-1455-427b-85f9-cdf6815d5ae3", "end")]),
            dict(fid="7b221d06-6cb3-49ca-8e8c-b3cb3898c07b", cls="residential",
                 pts=[(52.0, 306.3), (6.44, 298.37)],
                 cons=[("911165ea-1455-427b-85f9-cdf6815d5ae3", "start"),
                       ("a57c8d07-409d-4c4c-92a5-18a1a03bfc85", "end")]),
        ]
        g = _fixture_graph(roads, oneway=[(4, 1.0)])
        link_a = "c813e5d3e-220a-4310-b1a1-b9d79f95f2d9"
        link_b = "c911165ea-1455-427b-85f9-cdf6815d5ae3"
        self.assertFalse([s for s in g["signals"] if s["j"] == link_b],
                         "the 8.4 m link 164858d8 gets no second stop at its far junction")
        self.assertFalse([a for s in g["signals"] if s["j"] == link_a for a in s["app"] if a[0] == link_b])
        feeder = [s for s in g["signals"] if s["j"] == link_a]
        self.assertEqual(len(feeder), 1)
        # (the shared US stop station: painted/default line station, AI point 2.7 m behind it; 5.2 m farther back)
        self.assertAlmostEqual(feeder[0]["app"][0][1], 40.55, delta=1.0)
        self.assertAlmostEqual(feeder[0]["app"][0][2], 293.89, delta=1.0)

    def test_left_hand_signal_heads_stand_as_the_props(self):
        """The switchable heads stand where furniture.junction_props stands the static booms, turned the same way: in
        left-hand traffic too (GitHub #595: they faced away from the drivers), the stop points on the left half."""
        import furniture
        import roads
        sp = roads.Spec(10.0, "paved", True, "tertiary", False)
        nodes = {"cJ": [0.0, 0.0, 0.0, 4], "cN": [0.0, 40.0, 0.0, 2], "cS": [0.0, -40.0, 0.0, 2],
                 "cW": [-40.0, 0.0, 0.0, 2], "cE": [40.0, 0.0, 0.0, 2]}
        arms = {"cJ": [("n", sp, np.array([0.0, 1.0]), 0.0, 1), ("s", sp, np.array([0.0, -1.0]), 0.0, 0),
                       ("w", sp, np.array([-1.0, 0.0]), 0.0, 1), ("e", sp, np.array([1.0, 0.0]), 0.0, 0)]}
        approaches = {("cJ", "n", 1): ("cN", True), ("cJ", "s", 0): ("cS", True), ("cJ", "w", 1): ("cW", True),
                      ("cJ", "e", 0): ("cE", True)}
        orig = furniture.junction_controls
        furniture.junction_controls = lambda a, k, link_ok=None, ring=None, signals=None, **_kw: [(x, furniture.G_SIGNAL)
                                                                                          for x in a]
        try:
            rh = {ap[0]: ap for ap in navgraph._signals(arms, approaches, nodes)[0]["app"]}
            lh = {ap[0]: ap for ap in navgraph._signals(arms, approaches, nodes, left_hand=True)[0]["app"]}
        finally:
            furniture.junction_controls = orig
        self.assertEqual(set(rh), {"cN", "cS", "cW", "cE"})
        for nb in rh:
            self.assertEqual(len(rh[nb]), 11, "right-hand layout unchanged")
            self.assertEqual(lh[nb][11], 1, "left-hand shape marker")
            self.assertEqual(lh[nb][10], rh[nb][10], f"{nb}: both heads face incoming drivers")
        self.assertLess(lh["cS"][7], 0.0, "northbound head on the left kerb")
        self.assertGreater(rh["cS"][7], 0.0, "right-hand head on the right kerb")
        self.assertLess(lh["cS"][1], 0.0, "northbound stop point on the west (left) half")
        self.assertGreater(rh["cS"][1], 0.0, "and on the east half for right-hand traffic")

    def test_a_heads_ground_is_asked_once(self):
        """The ground under a head's spot (0.3 ms a question on real ground) is not asked again for its height."""
        import furniture
        import roads
        sp = roads.Spec(10.0, "paved", True, "tertiary", False)
        nodes = {"cJ": [0.0, 0.0, 0.0, 4], "cN": [0.0, 40.0, 0.0, 2], "cS": [0.0, -40.0, 0.0, 2],
                 "cW": [-40.0, 0.0, 0.0, 2]}
        arms = {"cJ": [("n", sp, np.array([0.0, 1.0]), 0.0, 1), ("s", sp, np.array([0.0, -1.0]), 0.0, 0),
                       ("w", sp, np.array([-1.0, 0.0]), 0.0, 1)]}
        approaches = {("cJ", "n", 1): ("cN", True), ("cJ", "s", 0): ("cS", True), ("cJ", "w", 1): ("cW", True)}
        asked = []

        def ground(x, y):
            asked.append((x, y))
            return np.array([0.01 * x - 0.02 * y])
        with mock.patch.object(furniture, "junction_controls",
                               lambda a, k, *_a, **_kw: [(x, furniture.G_SIGNAL) for x in a]):
            app = navgraph._signals(arms, approaches, nodes, ground=ground)[0]["app"]
        self.assertEqual(len(app), 3)
        for ap in app:
            self.assertAlmostEqual(ap[9], 0.01 * ap[7] - 0.02 * ap[8] + 0.15, delta=0.011)
        self.assertTrue(asked)
        self.assertTrue(all(a != b for a, b in zip(asked, asked[1:])), "asked twice in a row for one spot")


class ShortLinkClassStopTest(unittest.TestCase):
    """A class-rule stop the road tiles leave off a short link (`furniture._stop_link_check`, PR #1756) is left out of
    the AI too: `navgraph._signals` passes the same guard to `furniture.junction_controls`. A side street crossing a
    divided (secondary) road meets it at two junctions a few metres apart; the short residential link between them is a
    minor road meeting the higher-ranked carriageways again, so neither store stops it."""

    LINK_LEN = 11.0

    def _roads(self):
        def seg(fid, cls, pts):
            pts = np.asarray(pts, np.float64)
            return (fid, roads.Spec(7.0, "paved", True, cls, False, 2.5, 0), np.c_[pts, np.zeros(len(pts))], 0.0)
        L = self.LINK_LEN
        return [seg("an", "secondary", [(0.0, 0.0), (0.0, 100.0)]),
                seg("as", "secondary", [(0.0, 0.0), (0.0, -100.0)]),
                seg("bn", "secondary", [(L, 0.0), (L, 100.0)]),
                seg("bs", "secondary", [(L, 0.0), (L, -100.0)]),
                seg("link", "residential", [(0.0, 0.0), (L, 0.0)])]

    def _arms_with(self, fid):
        import furniture
        for arms in furniture._arms(self._roads()).values():
            if any(a[0] == fid for a in arms):
                return arms
        self.fail("no junction has arm %r" % fid)

    def test_the_props_leave_the_class_stop_off_the_short_link(self):
        import furniture
        roads_list = self._roads()
        stop_link = furniture._stop_link_check(furniture._arms(roads_list))
        arms = self._arms_with("link")
        without = [(a[0], w) for a, w in furniture.junction_controls(arms, 0, signals=np.zeros((0, 2)),
                                                                    country="US", priority=None)]
        self.assertEqual(without, [("link", furniture.G_STOP)], "the class rule alone stops the short link")
        with_guard = furniture.junction_controls(arms, 0, signals=np.zeros((0, 2)), country="US", priority=None,
                                                 stop_link=stop_link)
        self.assertEqual(with_guard, [], "the guard keeps the sign off the short link")

    def test_the_ai_leaves_the_short_link_stop_out_too(self):
        import furniture
        junctions = furniture._arms(self._roads())
        nav_arms, nodes, approaches, fid_by = {}, {}, {}, {}
        for jn, arms in enumerate(junctions.values()):
            if len(arms) < 3:
                continue
            name = "c%d" % jn
            c = np.mean([[a[3][0], a[3][1]] for a in arms], axis=0)
            nodes[name] = [float(c[0]), float(c[1]), 0.0, 6]
            nav = [(a[0], a[1], a[2], a[3], 0 if a[4] else 1, a[5]) for a in arms]
            nav_arms[name] = nav
            for a in nav:
                nb = "%s_%d" % (name, len(fid_by))
                fid_by[nb] = a[0]
                nodes[nb] = [float(a[3][0] + a[2][0] * 40.0), float(a[3][1] + a[2][1] * 40.0), 0.0, 2]
                approaches[(name, a[0], a[4])] = (nb, True)
        out = navgraph._signals(nav_arms, approaches, nodes, signals=np.zeros((0, 2)), country="US", priority=None)
        link_stops = [ap for s in out for ap in s["app"] if fid_by[ap[0]] == "link"]
        self.assertEqual(link_stops, [], "no AI stop controller on the short link the class rule also leaves off")


DE_FRAME = geodesy.EnuFrame(48.561, 11.262, 0.0)        # Schrobenhausen (test_designs' JunctionGlueTest.FRAME)
NO_SIGNALS = np.zeros((0, 2))       # the map's traffic signals: none mapped (None: guessed where 3 major roads meet)
ARMS = {"w": [(-100, 0), (0, 0)], "e": [(0, 0), (100, 0)], "n": [(0, 0), (0, 100)], "s": [(0, 0), (0, -100)]}


def town(la, lo):
    """An urban_fn: in town everywhere."""
    return np.ones(np.shape(la), bool)


def in_germany(f):
    """test_roads' features (round Baltimore) moved to the same east / north metres round Schrobenhausen."""
    from test_roads import LAT, LON, M_LAT, M_LON
    lat, lon, _ = DE_FRAME.enu_to_geodetic((f.lonlat[:, 0] - LON) * M_LON, (f.lonlat[:, 1] - LAT) * M_LAT, 0.0)
    f.lonlat = np.column_stack([np.asarray(lon, np.float64), np.asarray(lat, np.float64)])
    return f


def junction(classes):
    """(lines, classes, connectors) of a junction J at (0, 0): classes {arm: class}, the arms w, e, n, s (ARMS: 100 m
    each, to the connectors W, E, N, S), ids id000 ... in the dict's order."""
    lines, con = [], []
    for i, (d, _c) in enumerate(classes.items()):
        lines.append(ARMS[d])
        at = 1.0 if d == "w" else 0.0
        con += [(i, "J", at, at), (i, d.upper(), 1.0 - at, 1.0 - at)]
    return lines, list(classes.values()), con


def de_graph(lines, classes, connectors, oneway=(), signs=(), **kw):
    """The road graph of these roads round Schrobenhausen (graph()'s, in Germany): signs, the lane shards' sign nodes
    in the cell [(x, y, traffic_sign)] (railtags.sign_nodes'); kw: navgraph.build's (de_on, priority, urban_fn ...),
    no traffic signal mapped unless given."""
    import railtags
    f = in_germany(features(lines, classes))
    f.rules["connectors"] = rules(list(connectors))
    f.rules["oneway"] = rules(list(oneway), "float")
    f.rules["max_speed_kmh"] = rules([], "float")
    f.rules["subclass"] = rules([])
    nodes = []
    for x, y, code in signs:
        lat, lon, _ = DE_FRAME.enu_to_geodetic(np.array(float(x)), np.array(float(y)), 0.0)
        nodes.append((float(lon), float(lat), {"traffic_sign": code}))
    f.__dict__["_sign_nodes"] = nodes
    assert railtags.sign_nodes(f) == nodes
    kw.setdefault("signals", NO_SIGNALS)
    return navgraph.build(DE_FRAME, [f], flat, (0.0, 0.0), **kw)


def stops(g):
    """[(junction, kind, sorted approach nodes)] of the graph's controlled junctions."""
    return [(s["j"], s["kind"], sorted(a[0] for a in s["app"])) for s in g["signals"]]


def into(g, j="cJ"):
    """{the other node: drivability} of the edges at node j (its approaches)."""
    return {(e[1] if e[0] == j else e[0]): e[6] for e in g["edges"] if j in e[:2]}


FIXTURES = {"stretch T": dict(w="secondary", e="secondary", s="residential"),
            "residential T": dict(w="residential", e="residential", s="residential"),
            "residential cross": dict(w="residential", e="residential", n="residential", s="residential"),
            "secondary T": dict(w="secondary", e="secondary", s="secondary"),
            "mixed cross": dict(w="secondary", e="secondary", n="secondary", s="residential")}
# today's graph of FIXTURES in town (urban_fn town), no signal mapped (and "lit T": the secondary T with one at J), the
# German junction signs off: (stops(), into()) recorded from navgraph.build at 41c0dea6 (literals, no git show)
TODAY = {
    "stretch T": ([("cJ", "stop", ["sid002_333d"])], {"sid000_500d": 1.0, "sid001_500d": 1.0, "sid002_333d": 0.8}),
    "residential T": ([("cJ", "stop", ["sid002_333d"])],
                      {"sid000_667d": 0.8, "sid001_333d": 0.8, "sid002_333d": 0.8}),
    "residential cross": ([("cJ", "stop", ["sid000_667d", "sid001_333d", "sid002_333d", "sid003_333d"])],
                          {"sid000_667d": 0.8, "sid001_333d": 0.8, "sid002_333d": 0.8, "sid003_333d": 0.8}),
    "secondary T": ([], {"sid000_500d": 1.0, "sid001_500d": 1.0, "sid002_500d": 1.0}),
    "mixed cross": ([("cJ", "stop", ["sid003_333d"])],
                    {"sid000_500d": 1.0, "sid001_500d": 1.0, "sid002_500d": 1.0, "sid003_333d": 0.8}),
    "lit T": ([("cJ", "signal", ["sid000_500d", "sid001_500d", "sid002_500d"])],
              {"sid000_500d": 1.0, "sid001_500d": 1.0, "sid002_500d": 1.0}),
}


class UsMappedGiveWayTest(unittest.TestCase):
    """The United States' mapped give-way nodes: a mapped highway=give_way drives the AI's yielding by
    edge priority, not only a prop. The stock AI gives way on an incoming edge of lower drivability than another at
    the node, so navgraph._mapped_give_way steps the giving-way approach below the junction's other arms (as the
    German 205); a mapped stop is an AI stop controller instead, no edge step. Through navgraph.build, the whole
    chain (_signals' mapped_yields -> _mapped_give_way)."""

    def us_graph(self, priority):
        lines, classes, con = junction(dict(w="secondary", e="secondary", n="secondary", s="secondary"))
        f = features(lines, classes)
        f.rules["connectors"] = rules(list(con))
        f.rules["oneway"] = rules([], "float")
        f.rules["max_speed_kmh"] = rules([], "float")
        f.rules["subclass"] = rules([])
        return navgraph.build(FRAME, [f], flat, (0.0, 0.0), signals=NO_SIGNALS, country="US", priority=priority)

    def test_a_mapped_give_way_lowers_the_approach(self):
        """A mapped give-way (secrossings.nodes' priority: 1 at a stop, 0 at a give-way) on the south arm: its incoming
        edge a step below the other three (secondary, 1.0), and no stop controller."""
        g = self.us_graph(np.array([[0.0, -10.0, 0.0]]))
        self.assertEqual(g["signals"], [], "a give-way is edge priority, not a stop controller")
        got = into(g)
        self.assertEqual(sorted(got.values()), [0.98, 1.0, 1.0, 1.0])
        low = [nm for nm, v in got.items() if v < 1.0]
        self.assertEqual(len(low), 1)
        self.assertLess(g["nodes"][low[0]][1], 0.0, "the stepped approach is the south arm, the map's give-way")

    def test_without_a_give_way_nothing_is_stepped(self):
        """No mapped point: all four approaches as before; a mapped STOP is a controller, not an edge step."""
        self.assertEqual(sorted(into(self.us_graph(None)).values()), [1.0, 1.0, 1.0, 1.0], "no map: unchanged")
        g = self.us_graph(np.array([[0.0, -10.0, 1.0]]))     # the map's STOP instead of a give-way
        self.assertEqual(sorted(into(g).values()), [1.0, 1.0, 1.0, 1.0], "a stop is a controller, not an edge step")
        self.assertEqual([s["kind"] for s in g["signals"]], ["stop"])


class GermanJunctionTest(unittest.TestCase):
    """The traffic AI at Germany's junctions (de_on, the junction point inside Germany): designs.controls' decision,
    the road tiles' own (the same arms, context and arm lines): a stop controller on the 206 and right-before-left arms
    (the spec's B4: an invisible stop for the AI at right before left), a drivability step on the 205 arms' and the
    exits' (StVO § 10) approaches below the arms they give way to (the stock AI gives way on an incoming edge of lower
    drivability: the roundabouts' method), signals and roundabouts as today, nothing at a node not decided."""

    def build(self, name, **kw):
        lines, classes, con = junction(FIXTURES[name])
        return de_graph(lines, classes, con, **kw)

    def test_de_give_way_lowers_the_approach(self):
        """A T on a stretch (secondary, 1.0) with a residential side road (0.8, 205): already lower, unchanged; three
        secondaries (the straightest pair through, S 205): S's approach 0.98, the pair's 1.0; no stop on either."""
        g = self.build("stretch T", de_on=True)
        self.assertEqual(into(g), {"sid000_500d": 1.0, "sid001_500d": 1.0, "sid002_333d": 0.8})
        self.assertEqual(g["signals"], [])
        g = self.build("secondary T", de_on=True)
        self.assertEqual(into(g), {"sid000_500d": 1.0, "sid001_500d": 1.0, "sid002_500d": 0.98})
        self.assertEqual(g["signals"], [])
        self.assertEqual(self.build("stretch T", de_on=True, urban_fn=town)["signals"], [],
                         "in town too: no stop on a 205 (today's stem stop is gone)")

    def test_de_stop_only_on_mapped(self):
        """A mapped stop on S (Overture's highway=stop 10 m out, or the lane shards' DE:206 node there) of the stretch
        T: one stop junction, one approach (S); E and W (306) none. A mixed cross (N secondary 205, S's stop): the stop
        on S only, N's approach stepped."""
        for kw in (dict(priority=np.array([[0.0, -10.0, 1.0]])), dict(signs=[(0.0, -10.0, "DE:206")])):
            g = self.build("stretch T", de_on=True, **kw)
            self.assertEqual(stops(g), [("cJ", "stop", ["sid002_333d"])], kw)
            self.assertEqual(len(g["signals"][0]["app"][0]), 11, "the app's layout")
            g = self.build("mixed cross", de_on=True, **kw)
            self.assertEqual(stops(g), [("cJ", "stop", ["sid003_333d"])], kw)
            self.assertEqual(into(g), {"sid000_500d": 1.0, "sid001_500d": 1.0, "sid002_500d": 0.98, "sid003_333d": 0.8})
        g = self.build("mixed cross", de_on=True)
        self.assertEqual(g["signals"], [], "without it: N and S both give way")

    def test_de_rvl_all_arms_stop(self):
        """A residential crossroads (right before left): a stop on all four approaches, out of town too (today's graph
        has none there); in a residential T on its three."""
        for urban in (None, town):
            g = self.build("residential cross", de_on=True, urban_fn=urban)
            self.assertEqual(stops(g), [("cJ", "stop", ["sid000_667d", "sid001_333d", "sid002_333d", "sid003_333d"])])
            self.assertTrue(all(a[7:] == [None] * 4 for a in g["signals"][0]["app"]), "no head: no stop sign stands")
            self.assertEqual(set(into(g).values()), {0.8}, "no step")
        self.assertEqual(stops(self.build("residential T", de_on=True)),
                         [("cJ", "stop", ["sid000_667d", "sid001_333d", "sid002_333d"])])

    def test_de_short_approach(self):
        """A short approach: a 205 arm (S of three secondaries) 10 m from its approach node (the next connector K): its
        edge stepped all the same, no stop, nothing raised; a right-before-left arm that short: no stop (today's skip),
        the other three stop."""
        lines = [ARMS["w"], ARMS["e"], [(0, 0), (0, -10)], [(0, -10), (0, -100)]]
        con = [(0, "W", 0.0, 0.0), (0, "J", 1.0, 1.0), (1, "J", 0.0, 0.0), (1, "E", 1.0, 1.0),
               (2, "J", 0.0, 0.0), (2, "K", 1.0, 1.0), (3, "K", 0.0, 0.0), (3, "S", 1.0, 1.0)]
        g = de_graph(lines, ["secondary"] * 4, con, de_on=True)
        self.assertEqual(into(g)["cK"], 0.98)
        self.assertEqual(g["signals"], [])
        lines = [ARMS["w"], ARMS["e"], ARMS["n"], [(0, 0), (0, -10)], [(0, -10), (0, -100)]]
        con = [(0, "W", 0.0, 0.0), (0, "J", 1.0, 1.0), (1, "J", 0.0, 0.0), (1, "E", 1.0, 1.0), (2, "J", 0.0, 0.0),
               (2, "N", 1.0, 1.0), (3, "J", 0.0, 0.0), (3, "K", 1.0, 1.0), (4, "K", 0.0, 0.0), (4, "S", 1.0, 1.0)]
        g = de_graph(lines, ["residential"] * 5, con, de_on=True)
        self.assertEqual(stops(g), [("cJ", "stop", ["sid000_667d", "sid001_333d", "sid002_333d"])])

    def test_de_off_or_outside_is_todays(self):
        """The setting off: today's graph (recorded), Germany's border data untouched; on, with Germany patched away
        (outside Germany): the same graph."""
        import countrybounds
        import germany

        def untouched(*a, **k):
            raise AssertionError("Germany's border data asked with the setting off")

        def nowhere(lon, lat):
            return np.zeros(np.size(lon), bool)
        cases = dict((name, (name, {})) for name in FIXTURES)
        cases["lit T"] = ("secondary T", dict(signals=np.array([[5.0, 5.0]])))
        cases["mixed cross"] = ("mixed cross", dict(priority=np.array([[0.0, -10.0, 1.0]])))
        for case, (name, kw) in cases.items():
            with mock.patch.object(germany, "contains", untouched), \
                    mock.patch.object(countrybounds, "bundled", untouched):
                off = self.build(name, urban_fn=town, **kw)
                self.assertEqual(self.build(name, urban_fn=town, de_on=False, **kw), off, case)
            self.assertEqual((stops(off), into(off)), TODAY[case], case)
            with mock.patch.object(germany, "contains", nowhere):
                self.assertEqual(self.build(name, urban_fn=town, de_on=True, **kw), off, case)

    def test_de_the_junction_point_decides(self):
        """A window across the border (Germany patched to the half-plane west of x = cut): the residential crossroads J
        at (0, 0) is decided where its point is in Germany (a stop on all four), as today where it is not (here: none,
        out of town), whatever else of the window is (designs.decide's rule)."""
        import germany
        for cut, want in ((-300.0, []), (50.0, [("cJ", "stop", ["sid000_667d", "sid001_333d", "sid002_333d",
                                                                "sid003_333d"])])):
            lon_cut = float(DE_FRAME.enu_to_geodetic(np.array(cut), np.array(0.0), 0.0)[1])
            west = lambda lon, lat: np.atleast_1d(np.asarray(lon, float) <= lon_cut)     # noqa: E731
            with mock.patch.object(germany, "contains", west):
                self.assertEqual(stops(self.build("residential cross", de_on=True)), want, cut)

    def test_de_signals_and_roundabouts_as_today(self):
        """A signalised junction in Germany (a signal mapped at J) and a roundabout's entry (the ring's own
        drivability method, no stop): today's graph."""
        lit = dict(signals=np.array([[5.0, 5.0]]), urban_fn=town)
        self.assertEqual(self.build("secondary T", de_on=True, **lit), self.build("secondary T", **lit))
        from test_european_traffic import roundabout
        f = in_germany(roundabout())
        on, off = (navgraph.build(DE_FRAME, [f], flat, (0.0, 0.0), signals=NO_SIGNALS, de_on=v) for v in (True, False))
        self.assertEqual(on, off)
        self.assertEqual(on["signals"], [])

    def test_de_exits_give_way(self):
        """StVO § 10: an arm that is no street (here of class unknown, 0.6) at a living street junction (0.5,
        right before left among them) gives way: its approach a step below theirs, no stop on it."""
        lines, classes, con = junction(dict(w="living_street", e="living_street", n="living_street", s="unknown"))
        g = de_graph(lines, classes, con, de_on=True)
        ways = into(g)
        exit_ = next(k for k in ways if k.startswith("sid003_"))
        self.assertEqual(ways[exit_], 0.48)
        self.assertEqual({v for k, v in ways.items() if k != exit_}, {0.5})
        self.assertEqual(len(g["signals"]), 1)
        self.assertEqual(len(g["signals"][0]["app"]), 3)
        self.assertNotIn(exit_, [a[0] for a in g["signals"][0]["app"]])

    # A side road that goes on through the next junction as its priority road (one graph edge, 30 m): J a primary
    # W - E with a secondary J - K south; K: J - K going on as K - S, K - Q east (205); Q: K - Q going on as Q - R,
    # Q - T south (205)
    CHAIN = ([ARMS["w"], ARMS["e"], [(0, 0), (0, -30)], [(0, -30), (0, -130)], [(0, -30), (30, -30)],
              [(30, -30), (130, -30)], [(30, -30), (30, -60)], [(30, -60), (30, -160)]],
             ["primary", "primary"] + ["secondary"] * 6,
             [(0, "W", 0.0, 0.0), (0, "J", 1.0, 1.0), (1, "J", 0.0, 0.0), (1, "E", 1.0, 1.0), (2, "J", 0.0, 0.0),
              (2, "K", 1.0, 1.0), (3, "K", 0.0, 0.0), (3, "S", 1.0, 1.0), (4, "K", 0.0, 0.0), (4, "Q", 1.0, 1.0),
              (5, "Q", 0.0, 0.0), (5, "R", 1.0, 1.0), (6, "Q", 0.0, 0.0), (6, "T", 1.0, 1.0), (7, "T", 0.0, 0.0),
              (7, "U", 1.0, 1.0)])
    # ... and a cycle of them: a triangle of secondaries (30 m sides) A (0, 0), B (30, 0), C (15, 26), each corner's
    # road out (100 m) straight on from one side: A's from C - A, B's from A - B, C's from B - C; so A - B is A's 205
    # and B's priority road, B - C B's 205 and C's, C - A C's 205 and A's
    CYCLE = ([[(0, 0), (30, 0)], [(30, 0), (15, 25.98)], [(15, 25.98), (0, 0)], [(0, 0), (-50, -86.6)],
              [(30, 0), (130, 0)], [(15, 25.98), (-35, 112.58)]], ["secondary"] * 6,
             [(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0), (1, "B", 0.0, 0.0), (1, "C", 1.0, 1.0), (2, "C", 0.0, 0.0),
              (2, "A", 1.0, 1.0), (3, "A", 0.0, 0.0), (3, "XA", 1.0, 1.0), (4, "B", 0.0, 0.0), (4, "XB", 1.0, 1.0),
              (5, "C", 0.0, 0.0), (5, "XC", 1.0, 1.0)])

    def test_de_give_way_through_a_shared_approach(self):
        """J - K is J's 205 (0.98 below J's primary) and K's priority road; K - Q, K's 205,
        a step below that (0.96): strictly below the road from J, the stock AI's give-way there."""
        lines, classes, con = self.CHAIN
        g = de_graph(lines[:5], classes[:5], con[:10], de_on=True)
        self.assertEqual(into(g, "cJ")["cK"], 0.98)
        k = into(g, "cK")
        self.assertEqual((k["cJ"], k[next(n for n in k if n.startswith("sid003_"))]), (0.98, 1.0))
        self.assertEqual(k["cQ"], 0.96)

    def test_de_give_way_along_a_chain(self):
        """Three junctions in a chain (J, K, Q): each 205 a step below the one before, 0.98, 0.96, 0.94; the priority
        roads through as they were."""
        g = de_graph(*self.CHAIN, de_on=True)
        self.assertEqual((into(g, "cJ")["cK"], into(g, "cK")["cQ"], into(g, "cQ")["cT"]), (0.98, 0.96, 0.94))
        q = into(g, "cQ")
        self.assertEqual(q[next(n for n in q if n.startswith("sid005_"))], 1.0)
        self.assertEqual({v for n, v in into(g, "cJ").items() if n != "cK"}, {1.0})

    def test_de_give_way_cycle_stops_at_the_cap(self):
        """A cycle of such junctions would step down for ever: after the four passes (the cap, DE_YIELD_PASSES) its
        three sides stand at 1.0 - 4 x 0.02 (each one's 205 tied with its priority road again: the cap's cost); the
        roads out as they were."""
        g = de_graph(*self.CYCLE, de_on=True, urban_fn=town)
        self.assertEqual(g["signals"], [])
        self.assertEqual((into(g, "cA")["cB"], into(g, "cB")["cC"], into(g, "cC")["cA"]), (0.92, 0.92, 0.92))
        for j, out in (("cA", "sid003_"), ("cB", "sid004_"), ("cC", "sid005_")):
            got = into(g, j)
            self.assertEqual(got[next(n for n in got if n.startswith(out))], 1.0, j)

    def test_de_give_way_in_any_order(self):
        """The steps do not depend on the order the junctions are taken in (each pass from the values at its start,
        min only): the chain's and the cycle's give-way pass rerun on their graphs' edges, the junctions shuffled."""
        import copy
        import random
        real, seen = navgraph._give_way, []

        def record(edges, approaches, yields):
            seen.append((copy.deepcopy(edges), approaches, list(yields)))
            return real(edges, approaches, yields)
        for name, roads_ in (("chain", self.CHAIN), ("cycle", self.CYCLE)):
            seen.clear()
            with mock.patch.object(navgraph, "_give_way", record):
                de_graph(*roads_, de_on=True)
            edges, approaches, yields = seen[0]
            self.assertGreaterEqual(len(yields), 3, name)
            want = copy.deepcopy(edges)
            real(want, approaches, yields)
            self.assertNotEqual(want, edges, name)
            for seed in range(8):
                order = list(yields)
                random.Random(seed).shuffle(order)
                got = copy.deepcopy(edges)
                real(got, approaches, order)
                self.assertEqual(got, want, (name, seed))

    def test_de_town_before_the_drawing(self):
        """The kernel's town is the land cover's before the drawing's overrides (the graph's context, as the road
        tiles'): an unclassified crossroads in town, one arm a mapped roundabout's way (drawn rural: roads.road_specs),
        is right before left (in town), a stop on all four; by the arms' drawn specs it would be a rural 301 / 205."""
        lines, classes, con = junction(dict(w="unclassified", e="unclassified", n="unclassified", s="unclassified"))
        import railtags
        f = in_germany(features(lines, classes))
        f.attrs["osm_junction"] = np.array([None, "roundabout", None, None], object)
        f.rules["connectors"] = rules(con)
        for k in ("oneway", "max_speed_kmh"):
            f.rules[k] = rules([], "float")
        f.rules["subclass"] = rules([])
        self.assertFalse(roads.road_specs(f, town)[1].urban, "(drawn rural)")
        self.assertEqual(railtags.sign_nodes(f), [])
        g = navgraph.build(DE_FRAME, [f], flat, (0.0, 0.0), town, signals=NO_SIGNALS, de_on=True)
        self.assertEqual([(s["j"], len(s["app"])) for s in g["signals"]], [("cJ", 4)])

    def test_de_not_decided_is_nothing(self):
        """A carriageway split (a two-way residential street parting into its two one-way carriageways) in town:
        not decided, no German change and no US stop either (the road tiles sign nothing there)."""
        lines = [ARMS["w"], [(0, 0), (100, 15)], [(100, -15), (0, 0)]]
        con = [(0, "W", 0.0, 0.0), (0, "J", 1.0, 1.0), (1, "J", 0.0, 0.0), (1, "O", 1.0, 1.0),
               (2, "I", 0.0, 0.0), (2, "J", 1.0, 1.0)]
        args = (lines, ["residential"] * 3, con, [(1, 1.0), (2, 1.0)])
        self.assertTrue(de_graph(*args, urban_fn=town)["signals"], "(today: the US stem stop)")
        g = de_graph(*args, urban_fn=town, de_on=True)
        self.assertEqual(g["signals"], [])
        self.assertEqual(into(g), into(de_graph(*args, urban_fn=town)))

    def test_de_one_decision_with_the_road_tiles(self):
        """Junctions A (0, 0) and B (30, 0), all residential, joined by a road bowing out 12 m (42.8 m long) with a
        mapped give-way 20.4 m along it from A (22.4 m from B: test_designs' bowed road): the road tiles' decision
        (designs.decide: measured along the road) is A's 205, B's right before left; so here: A's approach on it a step
        below A's 301 pair, B a stop on all three (along each end's first direction both would claim it)."""
        lines = [[(0, 0), (8, 12), (22, 12), (30, 0)], [(0, 0), (-80, 0)], [(0, 0), (0, -80)], [(30, 0), (110, 0)],
                 [(30, 0), (30, -80)]]
        con = [(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0), (1, "A", 0.0, 0.0), (1, "W", 1.0, 1.0), (2, "A", 0.0, 0.0),
               (2, "S", 1.0, 1.0), (3, "B", 0.0, 0.0), (3, "E", 1.0, 1.0), (4, "B", 0.0, 0.0), (4, "T", 1.0, 1.0)]
        g = de_graph(lines, ["residential"] * 5, con, de_on=True, priority=np.array([[14.0, 12.5, 0.0]]))
        self.assertEqual([(s["j"], s["kind"], len(s["app"])) for s in g["signals"]], [("cB", "stop", 3)])
        a = into(g, "cA")
        self.assertEqual(a[next(k for k in a if k.startswith("sid000_"))], 0.78)
        self.assertEqual({v for k, v in a.items() if not k.startswith("sid000_")}, {0.8})
        self.assertEqual(set(into(g, "cB").values()), {0.8})

    def test_de_one_decision_cross_check(self):
        """The road tiles and the road graph make one decision of each German junction: designs.controls recorded (its
        real answer) while roads.build_tile (de_on) and navgraph.build (de_on) take the same roads: per junction point
        the same [(arm, what, plate)], on the bowed road between two junctions with its mapped give-way, a stretch T
        with a mapped 205 (the lane shards' node) on its stem, or on its east arm (the stretch's: W and S then the pair,
        301, whichever side missed the node would differ) and a residential crossroads."""
        import designs
        import railtags
        bowed = ([[(0, 0), (8, 12), (22, 12), (30, 0)], [(0, 0), (-80, 0)], [(0, 0), (0, -80)], [(30, 0), (110, 0)],
                  [(30, 0), (30, -80)]], ["residential"] * 5,
                 [(0, "A", 0.0, 0.0), (0, "B", 1.0, 1.0), (1, "A", 0.0, 0.0), (1, "W", 1.0, 1.0), (2, "A", 0.0, 0.0),
                  (2, "S", 1.0, 1.0), (3, "B", 0.0, 0.0), (3, "E", 1.0, 1.0), (4, "B", 0.0, 0.0), (4, "T", 1.0, 1.0)])
        cases = {"bowed road": bowed + (np.array([[14.0, 12.5, 0.0]]), ()),
                 "stretch T": junction(FIXTURES["stretch T"]) + (None, [(0.0, -10.0, "DE:205")]),
                 "stretch T, 205 east": junction(FIXTURES["stretch T"]) + (None, [(10.0, 0.0, "DE:205")]),
                 "residential cross": junction(FIXTURES["residential cross"]) + (None, ())}
        at = np.array([100.0, 100.0])           # (every junction inside road tile (0, 0))
        real = designs.controls
        for name, (lines, classes, con, priority, signs) in cases.items():
            f = in_germany(features([[tuple(np.add(p, at)) for p in ln] for ln in lines], classes))
            f.rules["connectors"] = rules(list(con))
            for k in ("oneway", "max_speed_kmh"):
                f.rules[k] = rules([], "float")
            f.rules["subclass"] = rules([])
            nodes = []
            for x, y, code in signs:
                lat, lon, _ = DE_FRAME.enu_to_geodetic(np.array(x + at[0]), np.array(y + at[1]), 0.0)
                nodes.append((float(lon), float(lat), {"traffic_sign": code}))
            f.__dict__["_sign_nodes"] = nodes
            self.assertEqual(railtags.sign_nodes(f), nodes)
            rows = None if priority is None else priority + [at[0], at[1], 0.0]
            got = {}
            for side in ("tile", "graph"):
                seen = got.setdefault(side, {})

                def record(arms, *a, **k):
                    out = real(arms, *a, **k)
                    seen[tuple(np.round(np.asarray(arms[0][3][:2], np.float64), 1))] = sorted(
                        (str(x[0]), w, int(p)) for x, w, p in out)
                    return out
                with mock.patch.object(designs, "controls", side_effect=record):
                    if side == "tile":
                        nodes_in = None if rows is None else {"crossings": [], "de_crossings": [], "priority": rows,
                                                              "stop_lines": np.zeros((0, 2))}
                        roads.build_tile(DE_FRAME, 0, 0, [f], flat, town, walks=[], props=[], signals=NO_SIGNALS,
                                         country="DE", nodes=nodes_in, de_on=True)
                    else:
                        navgraph.build(DE_FRAME, [f], flat, tuple(at), town, signals=NO_SIGNALS, priority=rows,
                                       de_on=True)
            self.assertTrue(got["tile"], name)
            self.assertEqual(got["graph"], got["tile"], name)
            self.assertTrue(all(isinstance(w, int) and w for ctl in got["tile"].values() for _, w, _ in ctl), name)


class RulesTest(unittest.TestCase):
    def test_default_speeds_by_country(self):
        class F:            # a feature without a mapped limit
            rules = {}
        mw = roads.Spec(11.0, "paved", False, "motorway", True)
        self.assertAlmostEqual(navgraph.road_mph(F, 0, mw), 65.0)
        self.assertAlmostEqual(navgraph.road_mph(F, 0, mw, mph=False) * 1.609344, 120.0)
        town = roads.Spec(9.0, "paved", True, "primary", False)
        self.assertAlmostEqual(navgraph.road_mph(F, 0, town, mph=False) * 1.609344, 50.0, msg="in town: the urban cap")
        self.assertAlmostEqual(navgraph.road_mph(F, 0, town), 35.0, msg="in town, mph: the urban cap")
        res = roads.Spec(6.0, "paved", True, "residential", False)
        self.assertAlmostEqual(navgraph.road_mph(F, 0, res, mph=False) * 1.609344, 40.0)
        self.assertAlmostEqual(navgraph.road_mph(F, 0, res), 25.0)

    def test_kmh_defaults_are_limits_a_km_h_country_posts(self):
        # (an unmapped tertiary through Nuerburg drove and posted 35 mph, a 55 km/h sign)
        import speedsigns

        class F:
            rules = {}
        for cls in navgraph.DRIVE:
            for urban in (False, True):
                sp = roads.Spec(7.0, "paved", urban, cls, False)
                kmh = navgraph.road_mph(F, 0, sp, mph=False) * 1.609344
                self.assertAlmostEqual(kmh, round(kmh / 10.0) * 10.0, places=6, msg=(cls, urban, kmh))
                self.assertEqual(speedsigns.posted(navgraph.road_mph(F, 0, sp, mph=False), mph=False) % 10, 0,
                                 (cls, urban))
        tertiary = roads.Spec(7.0, "paved", False, "tertiary", False)
        self.assertEqual(speedsigns.posted(navgraph.road_mph(F, 0, tertiary, mph=False), mph=False), 60.0)
        for cls in ("primary", "secondary", "tertiary"):
            town = roads.Spec(7.0, "paved", True, cls, False)
            self.assertEqual(speedsigns.posted(navgraph.road_mph(F, 0, town, mph=False), mph=False), 50.0, cls)

    def test_us_motorways_default_to_their_states_limit(self):
        # Tann2019 2026-11-05: Montana's I-94 near Huntley (no mapped limit) is 80, the traffic drove the flat 65
        def at(lat, lon):
            class F:
                rules = {}
                attrs = {"cx": np.array([lon]), "cy": np.array([lat])}
            return F
        rural = roads.Spec(11.0, "paved", False, "motorway", True)
        urban = rural._replace(urban=True)
        ramp = rural._replace(link=True)
        huntley, billings = at(45.87295, -108.33252), at(45.7833, -108.5007)
        self.assertEqual(navgraph.road_mph(huntley, 0, rural, country="US"), 80.0)
        self.assertEqual(navgraph.road_mph(billings, 0, urban, country="US"), 65.0, "Montana's urban interstates")
        self.assertEqual(navgraph.road_mph(huntley, 0, urban, country="US"), 80.0,
                         "built up beside it past a small town (Huntley): still the rural limit, no city near")
        self.assertEqual(navgraph.road_mph(huntley, 0, ramp, country="US"), 65.0, "a ramp: the class default")
        self.assertEqual(navgraph.road_mph(at(39.2834, -76.5934), 0, rural, country="US"), 70.0, "Maryland")
        self.assertEqual(navgraph.road_mph(at(31.0, -100.0), 0, rural, country="US"), 75.0, "Texas")
        self.assertEqual(navgraph.road_mph(huntley, 0, rural), 65.0, "no country: as before")
        self.assertEqual(navgraph.road_mph(at(49.5, -97.0), 0, rural, country="US"), 65.0, "outside the states: 65")
        self.assertEqual(len(navgraph.US_MOTORWAY_MPH), 51)

    def test_us_rural_highways_default_to_55(self):
        """GitHub #888: a Texas farm-to-market road with no mapped limit was driven at town speeds; outside towns the
        fast classes take the usual rural limit, in town (and anywhere outside the US) as before."""
        class F:
            rules = {}
        rural = roads.Spec(7.0, "paved", False, "secondary", False)
        self.assertEqual(navgraph.road_mph(F, 0, rural, country="US"), 55.0)
        self.assertEqual(navgraph.road_mph(F, 0, rural._replace(cls="tertiary"), country="US"), 45.0)
        self.assertEqual(navgraph.road_mph(F, 0, rural._replace(cls="trunk"), country="US"), 65.0)
        self.assertEqual(navgraph.road_mph(F, 0, rural._replace(urban=True), country="US"), 35.0, "in town: the cap")
        self.assertEqual(navgraph.road_mph(F, 0, rural._replace(link=True), country="US"), 40.0, "a slip road")
        self.assertEqual(navgraph.road_mph(F, 0, rural._replace(cls="unclassified"), country="US"), 30.0)
        self.assertEqual(navgraph.road_mph(F, 0, rural), 40.0, "no country: as before")

        class Mapped:
            class _T:
                start, end, value = [0.0], [1.0], [72.42]

                def rows(self, i):
                    return [0]
            rules = {"max_speed_kmh": _T()}
        self.assertAlmostEqual(navgraph.road_mph(Mapped, 0, rural, country="US"), 45.0, places=1, msg="mapped wins")

    def test_swedish_defaults_are_the_law(self):
        class F:
            rules = {}
        kmh = lambda spec: navgraph.road_mph(F, 0, spec, mph=False, country="SE") * 1.609344    # noqa: E731
        self.assertAlmostEqual(kmh(roads.Spec(11.0, "paved", False, "motorway", True)), 110.0)
        self.assertAlmostEqual(kmh(roads.Spec(9.0, "paved", False, "primary", False)), 70.0)
        self.assertAlmostEqual(kmh(roads.Spec(9.0, "paved", True, "primary", False)), 50.0)
        self.assertAlmostEqual(kmh(roads.Spec(6.0, "paved", True, "residential", False)), 50.0)
        self.assertLess(kmh(roads.Spec(4.0, "paved", True, "service", False)), 25.0)

    def test_spanish_streets_take_the_law(self):
        """RGC art. 50.1 (RD 970/2020): 20 on one level, 30 with one lane each way, 50 with two or more."""
        import speedsigns

        class F:
            rules = {}

        def kmh(cls, urban=True, oneway=False, country="ES", **spec):
            sp = roads.Spec(7.0, "paved", urban, cls, oneway)._replace(**spec)
            return round(navgraph.road_mph(F, 0, sp, mph=False, country=country) * 1.609344, 6)
        self.assertEqual(kmh("living_street"), 20.0)
        for cls in navgraph.ES_STREETS:
            self.assertEqual(kmh(cls), 30.0, cls)
            self.assertEqual(kmh(cls, lanes=2), 30.0, "one lane each way")
            self.assertEqual(kmh(cls, oneway=True, lanes=1), 30.0)
            self.assertEqual(kmh(cls, oneway=True, lanes=2), 50.0)
            self.assertEqual(kmh(cls, lanes=4), 50.0)
            self.assertEqual(kmh(cls, urban=False), navgraph.kmh_default(cls, False), "out of town: the class's")
        for cls in ("primary", "secondary"):
            self.assertEqual(kmh(cls), 50.0, "it may be a through road")
        self.assertEqual(kmh("residential", country="PT"), navgraph.kmh_default("residential", True))
        self.assertIsNone(navgraph._es_kmh(roads.Spec(5.0, "paved", True, "tertiary", True)._replace(link=True)))
        sp = roads.Spec(7.0, "paved", True, "residential", False)
        self.assertEqual(speedsigns._limits(F, 0, sp, False, speedsigns.STYLE_VIENNA, speedsigns.law_of("ES")),
                         [(0.0, 30.0)], "the sign shows what the traffic drives")

        class Mapped:
            class _T:
                start, end, value = [0.0], [1.0], [40.0]

                def rows(self, i):
                    return [0]
            rules = {"max_speed_kmh": _T()}
        self.assertAlmostEqual(navgraph.road_mph(Mapped, 0, sp, mph=False, country="ES") * 1.609344, 40.0,
                               msg="mapped wins")

    def test_belgian_defaults_are_the_law_of_the_region(self):
        import belgium
        import countrybounds

        def kmh(at, cls="secondary", urban=False, border="BE", **spec):
            class F:
                rules = {}
                attrs = {"cx": [at[1]], "cy": [at[0]]}
            navgraph._be_memo.clear()
            sp = roads.Spec(7.0, "paved", urban, cls, False)._replace(**spec)
            index = mock.Mock(at=lambda lat, lon: border)
            with mock.patch.object(countrybounds, "bundled", lambda: index):
                return round(navgraph.road_mph(F, 0, sp, mph=False, country="BE") * 1.609344, 6)
        boutersem, jodoigne, brussels = (50.835, 4.835), (50.723, 4.869), (50.846, 4.352)
        self.addCleanup(navgraph._be_memo.clear)
        for cls in navgraph.BE_THROUGH:
            self.assertEqual(kmh(boutersem, cls), 70.0, cls)
        for cls in navgraph.BE_ROADS:
            self.assertEqual(kmh(brussels, cls), 30.0, "the whole region, " + cls)
            self.assertEqual([kmh(p, cls, True) for p in (boutersem, jodoigne, brussels)], [50.0, 50.0, 30.0], cls)
        self.assertEqual(kmh(boutersem, "primary", border=None), 70.0, "no border data yet")
        self.assertEqual(kmh(boutersem, "primary", oneway=True), 70.0, "a junction's one-way piece: as the road it belongs to")
        for name, got, cls, urban in (
                ("across the border", kmh(boutersem, "primary", border="NL"), "primary", False),
                ("outside a town in Wallonia: villages read as open land", kmh(jodoigne, "tertiary"), "tertiary", False),
                ("a narrow lane", kmh(boutersem, "unclassified"), "unclassified", False),
                ("a slip road", kmh(boutersem, "primary", link=True), "primary", False),
                ("a motorway", kmh(boutersem, "motorway", oneway=True), "motorway", False),
                ("a service road", kmh(boutersem, "service", True), "service", True)):
            self.assertEqual(got, navgraph.kmh_default(cls, urban), name)
        for name, at, region in (("Comines", (50.77, 2.99), belgium.WALLONIA), ("Mouscron", (50.744, 3.214), belgium.WALLONIA),
                                 ("Eupen", (50.63, 6.03), belgium.WALLONIA), ("Arlon", (49.683, 5.816), belgium.WALLONIA),
                                 ("Waterloo", (50.716, 4.398), belgium.WALLONIA), ("Halle", (50.734, 4.237), belgium.FLANDERS),
                                 ("Kortrijk", (50.827, 3.265), belgium.FLANDERS), ("Voeren", (50.752, 5.79), belgium.FLANDERS),
                                 ("Ypres", (50.85, 2.885), belgium.FLANDERS), ("Riemst", (50.81, 5.60), belgium.FLANDERS)):
            self.assertEqual(belgium.region(*at), region, name)

    def test_a_border_lookup_that_raises_leaves_the_road(self):
        """The graph goes on without the borders: the limit by the region alone, asked again next time."""
        import germany

        class F:
            rules = {}
            attrs = {"cx": [4.835], "cy": [50.835]}

        def broken(lat, lon):
            raise OSError("band file")
        self.addCleanup(navgraph._be_memo.clear)
        navgraph._be_memo.clear()
        sp = roads.Spec(7.0, "paved", False, "primary", False)
        with mock.patch.object(germany, "_index", lambda: mock.Mock(at=broken)), mock.patch.object(germany, "_fail"):
            self.assertAlmostEqual(navgraph.road_mph(F, 0, sp, mph=False, country="BE") * 1.609344, 70.0)
        self.assertFalse(navgraph._be_memo)

    def test_belgian_roads_on_both_sides_of_a_border(self):
        """A road's limit is its own place's, whichever road beside it was asked first."""
        import countrybounds
        sp = roads.Spec(7.0, "paved", False, "primary", False)

        def kmh(lat):
            class F:
                rules = {}
                attrs = {"cx": [4.823], "cy": [lat]}
            return round(navgraph.road_mph(F, 0, sp, mph=False, country="BE") * 1.609344, 6)
        want = {50.7757: 80.0, 50.7763: 70.0}       # (Wallonia: the class's default; Flanders)
        self.addCleanup(navgraph._be_memo.clear)
        with mock.patch.object(countrybounds, "bundled", lambda: mock.Mock(at=lambda lat, lon: "BE")):
            for order in (sorted(want), sorted(want, reverse=True)):
                navgraph._be_memo.clear()
                self.assertEqual({lat: kmh(lat) for lat in order}, want)

    def test_belgian_signs_post_the_law(self):
        """The speed-limit signs show what the traffic drives."""
        import speedsigns

        class F:
            rules = {}
            attrs = {"cx": [4.835], "cy": [50.835]}
        sp = roads.Spec(7.0, "paved", False, "primary", False)
        self.addCleanup(navgraph._be_memo.clear)
        import countrybounds
        with mock.patch.object(countrybounds, "bundled", lambda: mock.Mock(at=lambda lat, lon: "BE")):
            self.assertEqual(speedsigns._limits(F, 0, sp, False, speedsigns.STYLE_VIENNA, "BE"), [(0.0, 70.0)])
            self.assertEqual(speedsigns._limits(F, 0, sp, False, speedsigns.STYLE_VIENNA), [(0.0, 80.0)])
    def test_bulgarian_defaults_are_the_law(self):
        """ЗДвП чл. 21 (1), category B: 50 km/h in a populated place, 90 outside it, 140 on a motorway; a mapped limit
        still wins."""
        class F:
            rules = {}
        kmh = lambda spec: navgraph.road_mph(F, 0, spec, mph=False, country="BG") * 1.609344    # noqa: E731
        self.assertAlmostEqual(kmh(roads.Spec(11.0, "paved", False, "motorway", True)), 140.0)
        self.assertAlmostEqual(kmh(roads.Spec(9.0, "paved", False, "primary", False)), 90.0)
        self.assertAlmostEqual(kmh(roads.Spec(6.0, "paved", False, "unclassified", False)), 90.0)
        self.assertAlmostEqual(kmh(roads.Spec(9.0, "paved", True, "primary", False)), 50.0)
        self.assertAlmostEqual(kmh(roads.Spec(6.0, "paved", True, "residential", False)), 50.0)
        self.assertLess(kmh(roads.Spec(4.0, "paved", True, "service", False)), 25.0)

    def test_slovak_defaults_are_the_law(self):
        """Act 8/2009 Z. z. § 16: 50 km/h urban, 90 km/h rural, 130 km/h motorway."""
        class F:
            rules = {}
        kmh = lambda spec: navgraph.road_mph(F, 0, spec, mph=False, country="SK") * 1.609344    # noqa: E731
        self.assertAlmostEqual(kmh(roads.Spec(11.0, "paved", False, "motorway", True)), 130.0)
        self.assertAlmostEqual(kmh(roads.Spec(9.0, "paved", False, "primary", False)), 90.0)
        self.assertAlmostEqual(kmh(roads.Spec(6.0, "paved", False, "unclassified", False)), 90.0)
        self.assertAlmostEqual(kmh(roads.Spec(9.0, "paved", True, "primary", False)), 50.0)
        self.assertAlmostEqual(kmh(roads.Spec(6.0, "paved", True, "residential", False)), 50.0)

    def test_german_zone_roads_drive_the_zones_limit(self):
        """A road of a German zone without a mapped limit drives the zone's (its 274.1's) with the German junction
        signs on; off, or with a mapped limit, as before."""
        class F:
            rules = {}
            attrs = {"osm_zone_maxspeed": np.array(["DE:20", "DE:30", None, "DE:50"], object)}
        res = roads.Spec(6.0, "paved", True, "residential", False)
        kmh = lambda i, on: navgraph.road_mph(F, i, res, mph=False, country="DE", de_on=on) * 1.609344   # noqa: E731
        self.assertAlmostEqual(kmh(0, True), 20.0)
        self.assertAlmostEqual(kmh(1, True), 30.0)
        self.assertAlmostEqual(kmh(0, False), 40.0, msg="off: the class default (km/h)")
        self.assertAlmostEqual(kmh(2, True), 40.0, msg="no zone")
        self.assertAlmostEqual(kmh(3, True), 40.0, msg="not a zone of the family")
        class Mapped(F):
            rules = {"max_speed_kmh": rules([(0, 10.0)], "float")}
        self.assertAlmostEqual(navgraph.road_mph(Mapped, 0, res, mph=False, de_on=True) * 1.609344, 10.0,
                               msg="a mapped limit first")

    def test_refresh_drops_a_build_of_the_old_setting(self):
        """Tracker.refresh (the German junction signs switched): the next pose builds again where the player stands,
        and a build running at the switch lands unsent."""
        import asyncio
        import threading
        sent, builds = [], []
        conn = mock.Mock(send=sent.append)
        gate = threading.Event()

        def build(aid, x, y, serial):
            builds.append(serial)
            return f"g{serial}", 1, 1

        def slow(aid, x, y, serial):
            gate.wait(5)
            return build(aid, x, y, serial)

        async def run():
            loop = asyncio.get_running_loop()
            t = navgraph.Tracker()
            t.on_pose(conn, 1, 0.0, 0.0, loop, build)
            await asyncio.sleep(0.05)
            self.assertEqual([m["serial"] for m in sent], [1])
            t.on_pose(conn, 1, 0.0, 0.0, loop, build)
            self.assertEqual(builds, [1], "not moved: no build")
            t.refresh()
            t.on_pose(conn, 1, 0.0, 0.0, loop, build)
            await asyncio.sleep(0.05)
            self.assertEqual([m["serial"] for m in sent], [1, 2], "built again in place")
            t.on_pose(conn, 1, 9999.0, 0.0, loop, slow)     # (moved away: a build, still running at the switch)
            await asyncio.sleep(0.02)
            t.refresh()
            gate.set()
            await asyncio.sleep(0.05)
            self.assertEqual([m["serial"] for m in sent], [1, 2], "the old setting's build is not sent")
            t.on_pose(conn, 1, 9999.0, 0.0, loop, build)
            await asyncio.sleep(0.05)
            self.assertEqual([m["serial"] for m in sent], [1, 2, 4])
            t.close()
        asyncio.run(run())

    def test_driving_side_and_signals_by_country(self):
        self.assertEqual(navgraph.road_rules("US"), {"rightHandDrive": False, "turnOnRed": True, "redYellow": False,
                                                     "country": "US", "mph": True})
        self.assertFalse(navgraph.road_rules("CH")["mph"])
        self.assertTrue(navgraph.road_rules("GB")["mph"])
        self.assertTrue(navgraph.road_rules("gb")["rightHandDrive"], "the game's name: true = driving on the left")
        self.assertTrue(navgraph.road_rules("GB")["redYellow"])
        self.assertFalse(navgraph.road_rules("NL")["redYellow"], "Dutch signals: red straight to green")
        self.assertFalse(navgraph.road_rules("BE")["redYellow"], "Belgium: green comes after red (highway code 61.3.1)")
        self.assertFalse(navgraph.road_rules("DE")["rightHandDrive"])
        self.assertTrue(navgraph.road_rules("JP")["rightHandDrive"])
        self.assertFalse(navgraph.road_rules(None)["rightHandDrive"], "unknown: US rules")
        for cc in ("BS", "BZ", "AG", "LC", "PW", "MH"):         # mph outside the US and the UK
            self.assertTrue(navgraph.road_rules(cc)["mph"], cc)
        self.assertTrue(navgraph.road_rules("BS")["rightHandDrive"], "the Bahamas: mph, on the left")
        self.assertFalse(navgraph.road_rules("BZ")["rightHandDrive"], "Belize: mph, on the right")
        self.assertTrue(navgraph.road_rules("NF")["rightHandDrive"], "Norfolk Island drives on the left")
        self.assertFalse(navgraph.road_rules("FR")["mph"])


class NearestRunwayTest(unittest.TestCase):
    def test_the_index_finds_the_same_one(self):
        import airports
        rng = np.random.default_rng(3)
        mid = np.concatenate([np.stack([rng.uniform(-89.9, 89.9, 1500), rng.uniform(-180, 180, 1500)], -1),
                              np.stack([rng.uniform(38, 41, 300), rng.uniform(-78, -75, 300)], -1)])
        mid[700] = mid[20]                      # (two as near: the first)
        order = np.argsort(mid[:, 0], kind="stable")
        db = SimpleNamespace(_mid=mid)
        db._near_mid = lambda la, lo, r: airports._band(mid[order, 0], order, la, lo, mid[:, 1], r)
        asked = [tuple(mid[700]), (89.99, 10.0), (-89.99, -170.0), (0.0, 179.99), (0.0, -180.0)]
        asked += list(zip(rng.uniform(-90, 90, 300), rng.uniform(-180, 180, 300)))
        asked += list(zip(rng.uniform(38, 41, 300), rng.uniform(-78, -75, 300)))
        near = 0
        for la, lo in asked:
            navgraph._NEAREST.clear()
            d = airports._hav(la, lo, mid[:, 0], mid[:, 1])
            near += d.min() < navgraph.NEAREST_LOOK_M - 1000.0
            self.assertEqual(navgraph._nearest_runway(db, la, lo), int(np.argmin(d)))
        self.assertGreater(near, 300)
        self.assertLess(near, len(asked) - 50)


if __name__ == "__main__":
    unittest.main()


class PostedLimitTest(unittest.TestCase):
    """GitHub #1061: an edge's posted limit (e[9]) where its AI target (e[5]) is not it, or not mapped."""

    def test_posted_field(self):
        import navgraph as ng
        self.assertIsNone(ng.posted_field(24.6, 24.6, True))          # (the target is the limit: nothing)
        self.assertIsNone(ng.posted_field(24.6, 24.6, False))
        self.assertEqual(ng.posted_field(24.6, 18.0, True), 24.6)     # (a bend: the limit)
        self.assertEqual(ng.posted_field(24.6, 18.0, False), -24.6)   # (the class's default: negative)
        self.assertIsNone(ng.posted_field(None, 10.0, True))
