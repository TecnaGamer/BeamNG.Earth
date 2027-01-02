"""US stop signs: the AI's road graph has a node at each stop point (navgraph._stop_nodes). The stock AI can only stop
at a point of its plan; where the nearest node was 10 m and more from the stop it drove through 11 of 14 times
(33.879790, -117.765839, 2027-01-01)."""
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import navgraph  # noqa: E402
import test_navgraph  # noqa: E402


def t_roads(stem=60.0, oneway=False):
    return [dict(fid="id000", cls="primary", pts=[(-60.0, 0.0), (0.0, 0.0)], cons=[("W", "start"), ("J", "end")]),
            dict(fid="id001", cls="primary", pts=[(0.0, 0.0), (60.0, 0.0)], cons=[("J", "start"), ("E", "end")]),
            dict(fid="id002", cls="residential", pts=[(0.0, -stem), (0.0, 0.0)],
                 cons=[("S", "start"), ("J", "end")])]


def graph(roads=None, country="US"):
    return test_navgraph._fixture_graph(roads or t_roads(), country=country)


def without_stop_nodes(roads):
    orig = navgraph._stop_nodes
    navgraph._stop_nodes = lambda nodes, edges, stops, made=None: edges
    try:
        return graph(roads)
    finally:
        navgraph._stop_nodes = orig


def stops(g):
    return [(s["j"], a) for s in g["signals"] if s["kind"] == "stop" for a in s["app"]]


class StopNodesTest(unittest.TestCase):
    def test_a_node_stands_at_the_stop(self):
        g = graph()
        (j, a), = stops(g)
        self.assertEqual(a[0], "sid002_stopb")
        n, jn = g["nodes"][a[0]], g["nodes"][j]
        back = (a[1] - n[0]) * a[4] + (a[2] - n[1]) * a[5]
        self.assertAlmostEqual(back, navgraph.STOP_NODE_BACK_M, delta=0.02, msg="just before the stop point")
        self.assertAlmostEqual(n[0], jn[0], delta=0.01, msg="on the road's centreline")
        self.assertLess(min(math.hypot(a[1] - v[0], a[2] - v[1]) for v in g["nodes"].values()), 2.5)

    def test_the_stop_lies_on_the_piece_between_the_node_and_the_junction(self):
        g = graph()
        (j, a), = stops(g)
        q, d = (a[1], a[2]), (a[4], a[5])
        import numpy as np
        dist, edge = test_navgraph._closest_edge(g, np.array(q), np.array(d))
        self.assertEqual(edge, {a[0], j})
        rest = {**g, "edges": [e for e in g["edges"] if {e[0], e[1]} != edge]}
        self.assertGreater(test_navgraph._closest_edge(rest, np.array(q), np.array(d))[0], dist + 0.03, "no tie")

    def test_nothing_else_about_the_road_changes(self):
        was, now = without_stop_nodes(t_roads()), graph()
        new = set(now["nodes"]) - set(was["nodes"])
        self.assertEqual(new, {"sid002_stopb"})
        self.assertEqual({k: v for k, v in now["nodes"].items() if k not in new}, was["nodes"])
        self.assertEqual([(s["j"], a[1:]) for s in was["signals"] for a in s["app"]],
                         [(s["j"], a[1:]) for s in now["signals"] for a in s["app"]], "no stop moved")
        a, b = [e for e in now["edges"] if new & set(e[:2])]
        self.assertEqual(a[2:], b[2:], "both parts have the edge's lanes, speed and width")
        self.assertEqual(a[1], b[0], "in the edge's direction, one after the other")
        whole = [a[0], b[1]] + a[2:]
        self.assertEqual(sorted(map(str, was["edges"])),
                         sorted(map(str, [e for e in now["edges"] if not new & set(e[:2])] + [whole])))

    def test_the_same_node_in_every_graph(self):
        roads = t_roads()
        self.assertEqual(graph(roads)["nodes"]["sid002_stopb"], graph(roads)["nodes"]["sid002_stopb"])

    def test_no_second_node_beside_one_that_is_there(self):
        a = stops(graph())[0][1]
        roads = t_roads()
        s = 60.0 + a[2] - 0.5               # (a connector of a path right at the stop)
        roads[2]["cons"].insert(1, ("PATH", s / 60.0))
        g = graph(roads)
        self.assertNotIn("sid002_stopb", g["nodes"])
        self.assertEqual(len(stops(g)), 1)

    def test_both_ends_of_a_short_block(self):
        nodes = {"cA": [0.0, 0.0, 0.0, 4.0], "cB": [20.0, 0.0, 10.0, 4.0]}
        edge = ["cA", "cB", 0, 1, 1, 11.0, 1.0, 4.0, 3.0, [25, 1]]
        rows = [["cB", 8.0, 2.0, 0, -1.0, 0.0, 0], ["cA", 14.0, -2.0, 0, 1.0, 0.0, 0]]
        out = navgraph._stop_nodes(nodes, [edge], [(["cA", "cB"], "a", rows[0]), (["cB", "cA"], "b", rows[1])])
        self.assertEqual([e[:2] for e in out], [["cA", "a"], ["a", "b"], ["b", "cB"]])
        self.assertEqual([rows[0][0], rows[1][0]], ["a", "b"])
        self.assertEqual(nodes["a"], [8.5, 0.0, 4.25, 3.58], "on the edge's own slope and width")
        self.assertEqual([e[2:7] + e[9:] for e in out], [edge[2:7] + edge[9:]] * 3)
        self.assertEqual([e[7:9] for e in out], [[4.0, 3.58], [3.58, 3.33], [3.33, 3.0]])

    def test_the_graph_lists_its_stop_nodes_with_their_edge(self):
        g = graph()
        was, = (e for e in without_stop_nodes(t_roads())["edges"] if e[1] == "cJ" and e[0].startswith(("sid002", "cS")))
        self.assertEqual(g["stopNodes"], {"sid002_stopb": was[:2]}, "the far end, then the junction's")
        short = navgraph.short_ids(g)
        (name, ends), = short["stopNodes"].items()
        self.assertTrue({name, *ends} <= set(short["nodes"]), "under the names the game gets")
        self.assertEqual(name, stops(short)[0][1][0])
        self.assertNotIn("stopNodes", graph(country="DE"))
        self.assertNotIn("stopNodes", navgraph.short_ids(graph(country="DE")))

    def test_a_node_behind_a_bend_is_listed_too(self):
        roads = t_roads()
        roads[2]["pts"] = [(-4.0, -80.0), (0.0, -6.0), (0.0, 0.0)]
        g = graph(roads)
        (_j, a), = stops(g)
        self.assertNotEqual(a[0], "sid002_stopb", "the approach's own node is the bend")
        (far, near, app, junction), = g["stopNodes"].values()
        self.assertEqual((near, app, junction), (a[0], a[0], _j))
        self.assertIn([far, near], [e[:2] for e in without_stop_nodes(roads)["edges"]])

    def test_two_stops_at_one_spot_share_a_node(self):
        nodes = {"cA": [0.0, 0.0, 0.0, 4.0], "cB": [20.0, 0.0, 0.0, 4.0]}
        rows = [["cB", 10.0, 2.0, 0, -1.0, 0.0, 0], ["cA", 10.0, -2.0, 0, 1.0, 0.0, 0]]
        out = navgraph._stop_nodes(nodes, [["cA", "cB", 0, 1, 1, 11.0, 1.0, 4.0]],
                                   [(["cA", "cB"], "a", rows[0]), (["cB", "cA"], "b", rows[1])])
        self.assertEqual(len(out), 2)
        self.assertEqual(rows[1][0], "cA", "its approach node is one of the graph's")
        self.assertTrue(all(n in nodes for e in out for n in e[:2]))

    def test_other_countries_and_traffic_lights_have_none(self):
        for country in ("GB", "DE", "CA", "MX", None):
            with self.subTest(country=country):
                self.assertFalse([n for n in graph(country=country)["nodes"] if "_stop" in n])


if __name__ == "__main__":
    unittest.main()
