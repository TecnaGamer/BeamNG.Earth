"""Lane lines where the lane count changes (GitHub fork #282, part 2 of #274; the user, 2026-12-03: "a road goes two to
three lanes and it's quite abrupt ... road suddenly goes three lanes and traffic jerks"; #331: "a real road keeps its
centre line and opens the new lane on its own side"): the lines go on through the joint (each where the road with fewer
lanes has it), the lanes kept and the centre line (a one-way road's kept edge) stay where they are, the road widens on
the added lane's side alone and the lane added opens from nothing at that edge over the road's taper (roads.lane_moves,
roads.road_layout, roads.Placement); the AI's lanes are the painted ones (navgraph._lane_fit). At the SR17 delle Svolte
di Popoli (1 + 1 into 2 + 1) the centre line stepped 1.4 m at the joint and the AI's lane centres 0.69 m; after #282
the centre line drifted 1.65 m over the taper and the lane opened in the middle."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import navgraph  # noqa: E402
import railtags  # noqa: E402
import roads  # noqa: E402
from test_roads import FRAME, driving_side, features, flat, rules  # noqa: E402

JOINT = 300.0


def road_pair(lanes, tags=(None, None), oneway=0, cls="primary", reverse_second=False):
    """Two roads end to end along x (0-300 m, 300-600 m) with these lane counts and lane tags; connectors A, J, B."""
    second = [(JOINT, 0.0), (600.0, 0.0)]
    lines = [[(0.0, 0.0), (JOINT, 0.0)], second[::-1] if reverse_second else second]
    f = features(lines, [cls, cls], ids=["a", "b"])
    f.attrs["osm_lanes"] = np.array(lanes, np.float64)
    for key in ("lanes:forward", "lanes:backward"):
        col = [None if t is None else t.get(key) for t in tags]
        if any(v is not None for v in col):
            f.attrs[railtags.lane_attr(key)] = np.array(col, object)
    j1 = 1.0 if reverse_second else 0.0
    f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "J", 1.0, 1.0), (1, "J", j1, j1),
                                   (1, "B", 1.0 - j1, 1.0 - j1)])
    if oneway:
        f.rules["oneway"] = rules([(0, float(oneway)), (1, float(-oneway if reverse_second else oneway))], "float")
    return f


def painted(f, i, x, left_hand=False):
    """Road i's painted lane boundaries at x (m left of its line in the map, its drive edges first and last), as
    roads.extras lays them on its line moved by roads.Placement: lane_lines spread with the drawn width's taper, moved
    by lane_move_at. left_hand: the layer's driving side (made within test_roads.driving_side), checked."""
    assert roads.left_hand_of(f) == bool(left_hand), "the layer keeps the other side: make it within driving_side"
    sp = roads.road_specs(f)[i]
    lines = roads.lane_lines(sp, roads.lane_tags(f, i), left_hand)
    la, lo, _ = FRAME.enu_to_geodetic(np.array([float(x)]), np.array([0.0]), 0.0)
    ws = roads.taper_widths(sp.width, roads.road_tapers(f)[i], lo, la)
    w = sp.width if ws is None else float(ws[0])
    drive = roads.lane_layout(sp)[0]
    d = max(drive + (w - sp.width), 0.5)
    mv = roads.lane_move_at(roads.lane_moves(f)[i], lo, la)
    mv = np.zeros(len(lines)) if mv is None else mv[0]
    doff = roads.driving_offset(sp)
    sh = roads.placement_context([f]).shift(f, i, lo, la, sp)
    sh = 0.0 if sh is None else float(sh[0])
    return sh + np.r_[doff + d / 2, [b + o * d / max(drive, 0.5) + m for (b, o, _r), m in zip(lines, mv)],
                      doff - d / 2]


def centre(f, i, b):
    """Road i's centre line among its painted boundaries b (painted)."""
    sp = roads.road_specs(f)[i]
    roles = [r for _b, _o, r in roads.lane_lines(sp, roads.lane_tags(f, i))]
    return b[1 + roles.index("centre")]


def in_x(f, i, b):
    """Boundaries b of road i in the x-axis frame (left = +y): flipped for a road whose line runs -x."""
    first = roads._ends_of(f, i)[0]
    return b if roads._ends_of(f, i)[1][0] > first[0] else -b[::-1]


def ai_lanes(g, node):
    """{edge index: (lane centres m left of +x, sorted)} of every edge at node (BeamNG's equal lanes: -r + (i - 0.5)
    2r / n about its line)."""
    out = {}
    for k, e in enumerate(g["edges"]):
        if node not in e[:2]:
            continue
        a, b = g["nodes"][e[0]], g["nodes"][e[1]]
        n = int(e[3]) + int(e[4])
        r = navgraph.end_radius(e, node)
        sign = 1.0 if b[0] >= a[0] else -1.0         # (left of the edge's direction, in +x's terms)
        q = g["nodes"][node]
        out[k] = sorted(float(q[1]) + sign * (-r + (j - 0.5) * 2 * r / n) for j in range(1, n + 1))
    return out


class LaneLinesGoOnTest(unittest.TestCase):
    def test_popoli_one_plus_one_into_two_plus_one(self):
        f = road_pair((2, 3), (None, {"lanes:forward": "2", "lanes:backward": "1"}))
        moves = roads.lane_moves(f)
        self.assertEqual(moves[0], (), "the road with fewer lanes keeps its lines")
        self.assertTrue(moves[1], "the other's go on from them")
        a, b = painted(f, 0, JOINT), painted(f, 1, JOINT)
        # at the joint: the same edges and lines, the added lane of no width at the right edge (its own side)
        self.assertAlmostEqual(a[0], b[0], delta=0.01, msg=(a, b))
        self.assertAlmostEqual(a[-1], b[-1], delta=0.01, msg=(a, b))
        self.assertAlmostEqual(b[1], a[1], delta=0.01, msg=(a, b))         # (the centre line)
        self.assertAlmostEqual(b[2], a[2], delta=0.01, msg=(a, b))         # (the forward lanes' line: at the edge)
        self.assertAlmostEqual(b[2], b[3], delta=0.01, msg=b)
        # past the taper: its own lines (2 + 1 lanes of equal width)
        span = roads.road_tapers(f)[1][0][3]
        far = painted(f, 1, JOINT + span + 1.0)
        self.assertTrue(np.allclose(np.diff(far), np.diff(far)[0], atol=0.01), far)
        # in between: the centre line and the left edge stay (on the map's line: the 1 + 1 road's), the right edge
        # and the added lane's line move out steadily, no step
        xs = np.linspace(JOINT - 50.0, JOINT + span + 50.0, 121)
        cols = np.array([painted(f, 0 if x < JOINT else 1, x)[[0, 1, -1]] for x in xs])
        self.assertLess(float(np.abs(cols[:, 1]).max()), 0.01, ("the centre line on the map's line", cols[:, 1]))
        self.assertLess(float(np.ptp(cols[:, 0])), 0.01, ("the left edge stays", cols[:, 0]))
        self.assertTrue(np.all(np.diff(cols[:, 2]) <= 1e-6), "the right edge widens only outward")
        self.assertLess(float(np.abs(np.diff(cols, axis=0)).max()), 0.15, "no step")
        inner = np.array([painted(f, 1, x) for x in np.linspace(JOINT, JOINT + span, 61)])
        for c in range(inner.shape[1]):
            self.assertTrue(np.all(np.diff(inner[:, c]) * np.sign(inner[-1, c] - inner[0, c]) >= -1e-6), c)

    def test_one_way_two_into_three_opens_at_the_driving_side(self):
        """A one-way road adding a lane without turn:lanes: its median edge (the left, right-hand traffic) and the lanes
        kept stay, the added lane opens at the right edge."""
        f = road_pair((2, 3), oneway=1)
        self.assertEqual(roads.lane_moves(f)[0], ())
        a, b = painted(f, 0, JOINT), painted(f, 1, JOINT)
        self.assertTrue(np.allclose(b[:3], a, atol=0.01), (a, b))
        self.assertAlmostEqual(b[3], a[-1], delta=0.01, msg=(a, b))
        span = roads.road_tapers(f)[1][0][3]
        far = painted(f, 1, JOINT + span + 1.0)
        self.assertAlmostEqual(far[0], a[0], delta=0.01, msg="the median edge stays")
        self.assertAlmostEqual(far[1], a[1], delta=0.01, msg="the lanes kept stay")
        self.assertTrue(np.allclose(np.diff(far), np.diff(far)[0], atol=0.01), far)

    def test_one_way_left_hand_traffic_opens_at_the_left(self):
        with driving_side(True):
            f = road_pair((2, 3), oneway=1)
            roads.left_hand_of(f)
        a, b = painted(f, 0, JOINT, True), painted(f, 1, JOINT, True)
        self.assertAlmostEqual(b[0], b[1], delta=0.01, msg=b)
        self.assertTrue(np.allclose(b[1:], a, atol=0.01), (a, b))
        span = roads.road_tapers(f)[1][0][3]
        far = painted(f, 1, JOINT + span + 1.0, True)
        self.assertAlmostEqual(far[-1], a[-1], delta=0.01, msg="the median edge (the right) stays")

    def test_one_way_turn_lanes_say_the_side(self):
        """turn:lanes with a lane leaving at the left (slight_left|through|through): that side, in right-hand traffic
        too."""
        f = road_pair((2, 3), oneway=1)
        f.attrs[railtags.lane_attr("turn:lanes")] = np.array([None, "slight_left|through|through"], object)
        self.assertEqual(roads.added_side({"turn:lanes": "slight_left|through|through"}, 3), 1)
        self.assertEqual(roads.added_side({"turn:lanes": "through|through|slight_right"}, 3), -1)
        self.assertEqual(roads.added_side({}, 3), -1)
        self.assertEqual(roads.added_side({}, 3, left_hand=True), 1)
        a, b = painted(f, 0, JOINT), painted(f, 1, JOINT)
        self.assertAlmostEqual(b[0], b[1], delta=0.01, msg=b)
        self.assertTrue(np.allclose(b[1:], a, atol=0.01), (a, b))

    def test_line_reversed(self):
        """The second road drawn against the first: the same lines, in its own frame."""
        f = road_pair((2, 3), (None, {"lanes:forward": "1", "lanes:backward": "2"}), reverse_second=True)
        a, b = painted(f, 0, JOINT), in_x(f, 1, painted(f, 1, JOINT))
        self.assertTrue(np.allclose(b[[0, 1, 2]], a, atol=0.01), (a, b))
        self.assertAlmostEqual(b[3], a[-1], delta=0.01, msg=(a, b))
        span = roads.road_tapers(f)[1][0][3]
        far = in_x(f, 1, painted(f, 1, JOINT + span + 1.0))
        self.assertAlmostEqual(centre(f, 1, in_x(f, 1, far)), 0.0, delta=0.01, msg="the centre line on its line")

    def test_one_way_reversed(self):
        f = road_pair((2, 3), oneway=1, reverse_second=True)
        a, b = painted(f, 0, JOINT), in_x(f, 1, painted(f, 1, JOINT))
        self.assertTrue(np.allclose(b[:3], a, atol=0.01), (a, b))
        span = roads.road_tapers(f)[1][0][3]
        far = in_x(f, 1, painted(f, 1, JOINT + span + 1.0))
        self.assertAlmostEqual(far[0], a[0], delta=0.01, msg="the median edge stays")

    def test_split_not_mapped_stays_on_the_line(self):
        """3 lanes without lanes:forward / backward, two pieces drawn against each other (the Tamar Bridge's A38): no
        piece moves off its line (the split is a guess from each way's own direction: they guessed it on opposite
        sides, and the joint read a passing lane changing sides, 3.8 m), both drawn as one road."""
        f = road_pair((3, 3), reverse_second=True)
        self.assertFalse(roads.split_mapped(roads.lane_tags(f, 0)))
        self.assertEqual([lay[2:] for lay in roads.road_layout(f)], [(0.0, 0.0), (0.0, 0.0)])
        pl = roads.placement_context([f])
        for i, x in ((0, 100.0), (0, JOINT), (1, JOINT), (1, 500.0)):
            la, lo, _ = FRAME.enu_to_geodetic(np.array([x]), np.array([0.0]), 0.0)
            sh = pl.shift(f, i, lo, la, roads.road_specs(f)[i])
            self.assertTrue(sh is None or abs(float(sh[0])) < 1e-6, (i, x, sh))
        self.assertEqual(list(roads.road_tapers(f)), [(), ()])

    def test_one_way_chain(self):
        """1 into 2 into 3 lanes: each road keeps the median edge of the one it goes on from."""
        f = features([[(0.0, 0.0), (300.0, 0.0)], [(300.0, 0.0), (600.0, 0.0)], [(600.0, 0.0), (900.0, 0.0)]],
                     ["primary"] * 3, ids=["a", "b", "c"])
        f.attrs["osm_lanes"] = np.array([1, 2, 3], np.float64)
        f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "J", 1.0, 1.0), (1, "J", 0.0, 0.0),
                                       (1, "K", 1.0, 1.0), (2, "K", 0.0, 0.0), (2, "B", 1.0, 1.0)])
        f.rules["oneway"] = rules([(0, 1.0), (1, 1.0), (2, 1.0)], "float")
        edges = [painted(f, i, x)[0] for i, x in ((0, 150.0), (1, 450.0), (2, 800.0))]
        self.assertTrue(np.allclose(edges, edges[0], atol=0.01), edges)

    def test_two_plus_one_passing_lane_changing_sides(self):
        """2 + 1 into 1 + 2 at one width (a 2 + 1 road's passing lane changing sides): neither goes on from a road of
        fewer lanes, so both stand in the middle of their line (as OpenStreetMap draws a way without placement); the
        edges go on and the centre line crosses over, one lane, along the lines' joint taper (lane_moves)."""
        f = road_pair((3, 3), ({"lanes:forward": "2", "lanes:backward": "1"},
                               {"lanes:forward": "1", "lanes:backward": "2"}))
        specs = roads.road_specs(f)
        self.assertAlmostEqual(specs[0].width, specs[1].width)
        self.assertEqual([lay[2:] for lay in roads.road_layout(f)], [(0.0, 0.0), (0.0, 0.0)])
        self.assertTrue(all(roads.lane_moves(f)))
        a, b = painted(f, 0, JOINT), painted(f, 1, JOINT)
        self.assertTrue(np.allclose(a[[0, -1]], b[[0, -1]], atol=0.01), (a, b))
        lw = roads.lane_counts(roads.lane_lines(specs[0], roads.lane_tags(f, 0)), specs[0])[2]
        far = [centre(f, i, painted(f, i, x)) for i, x in ((0, JOINT - 300.0), (1, JOINT + 300.0))]
        for i, c in enumerate(far):
            sp = specs[i]
            mid = [b + o for b, o, r in roads.lane_lines(sp, roads.lane_tags(f, i)) if r != "lane"]
            self.assertAlmostEqual(c, float(np.mean(mid)), delta=0.01, msg="its centre line where its lanes put it")
        self.assertAlmostEqual(abs(far[0] - far[1]), lw, delta=0.01, msg="the centre line crosses one lane")

    def test_taper_as_long_as_the_added_lane_asks(self):
        """The road adding a lane tapers over the length a lane's width asks at its speed (not half the width change)."""
        f = road_pair((2, 3), (None, {"lanes:forward": "2", "lanes:backward": "1"}))
        sp = roads.road_specs(f)[1]
        lw = roads.lane_counts(roads.lane_lines(sp, roads.lane_tags(f, 1)), sp)[2]
        tapers = roads.road_tapers(f)
        fewer = tapers[0][0][3] if tapers[0] else 0.0
        self.assertGreater(tapers[1][0][3], fewer, "its added lane's length, not half the width's")
        self.assertGreater(lw, 2.5)

    def test_placement_is_the_one_sum(self):
        """The 2 + 1 road's line moves by its layout for every reader (Placement.ring as shift): its pavement half the
        widths' difference toward its two lanes, all along past the taper."""
        f = road_pair((2, 3), (None, {"lanes:forward": "2", "lanes:backward": "1"}))
        pl = roads.placement_context([f])
        self.assertTrue(pl.on)
        s0, sp = roads.road_specs(f)
        la, lo, _ = FRAME.enu_to_geodetic(np.array([550.0]), np.array([0.0]), 0.0)
        self.assertAlmostEqual(float(pl.shift(f, 1, lo, la, sp)[0]), -(sp.width - s0.width) / 2.0, delta=1e-6)
        self.assertLess(-(sp.width - s0.width) / 2.0, -0.5, "toward its two lanes (the right)")
        self.assertIsNone(pl.shift(f, 0, *FRAME.enu_to_geodetic(np.array([100.0]), np.array([0.0]), 0.0)[1::-1],
                                   roads.road_specs(f)[0]))

    def test_a_lane_more_at_one_width_keeps_the_line(self):
        """1 + 1 into 2 + 1 mapped at one width (Boston's Massachusetts Avenue off the Harvard Bridge, 16.1 m each): the
        road does not widen, so neither moves off its line and the asphalt keeps its width through the joint; the
        lanes re-divide over the taper (its paint moves, its added lane opening at its edge)."""
        f = road_pair((2, 3), (None, {"lanes:forward": "2", "lanes:backward": "1"}))
        f.attrs["osm_width"] = np.array([16.1, 16.1])
        s0, s1 = roads.road_specs(f)
        self.assertAlmostEqual(s0.width, s1.width)
        self.assertEqual([lay[2:] for lay in roads.road_layout(f)], [(0.0, 0.0), (0.0, 0.0)])
        for i, t in enumerate(roads.road_tapers(f)):
            for row in t:
                self.assertAlmostEqual(row[2], s0.width, delta=1e-6, msg=(i, "no narrowing at the joint"))
        self.assertTrue(roads.lane_moves(f)[1], "its lines move over the taper")
        a, b = painted(f, 0, JOINT), painted(f, 1, JOINT)
        self.assertTrue(np.allclose(a[[0, -1]], b[[0, -1]], atol=0.01), (a, b))

    def test_same_lanes_no_moves(self):
        f = road_pair((2, 2))
        self.assertEqual(list(roads.lane_moves(f)), [(), ()])


class SidewalksGoOnTest(unittest.TestCase):
    def test_sidewalks_run_through_the_joint(self):
        """In town the 1 + 1 road's sidewalks go on into the 2 + 1 road's: each road cuts the other's walks only where
        it is drawn (its taper at the joint: 3.3 m from its line there, not its own 4.95; _TileRoads' halves), so no
        gap opens either side of the joint (Popoli, the first build of #331: 4 to 5 m each side)."""
        f = road_pair((2, 3), (None, {"lanes:forward": "2", "lanes:backward": "1"}))
        town = lambda la, lo: np.ones(np.shape(la), bool)       # noqa: E731
        self.assertTrue(roads.has_sidewalks(roads.road_specs(f, town)[0]))
        walks = []
        for ty in (-1, 0):
            roads.build_tile(FRAME, 1, ty, [f], flat, urban_fn=town, walks=walks, terrain_paint=False)
        for side_y in (1.0, -1.0):          # (the north walks, then the south)
            spans = sorted((float(np.min(p[:, 0])), float(np.max(p[:, 0])))
                           for p in (np.asarray(w["pts"], np.float64) for w in walks if "pts" in w)
                           if np.sign(np.mean(p[:, 1])) == side_y)
            reach = JOINT - 40.0            # (the runs' union from 40 m before the joint)
            for a, b in spans:
                if a <= reach + 0.5:
                    reach = max(reach, b)
            self.assertGreater(reach, JOINT + 40.0, (side_y, "a gap", spans))


class LinePointsTest(unittest.TestCase):
    def test_a_line_follows_its_taper_between_the_maps_points(self):
        """An 85 m way of two points whose lines move over its last 38 m (the SR17 at Popoli): the lines are laid at
        points along the move's curve (within LINE_BEND_M of it everywhere), not on the chord between the two points
        (that opened them straight over all 85 m); none added where nothing bends."""
        pts = np.array([[0.0, 0.0, 5.0], [0.0, 85.0, 7.0]])

        def move(lo, la):
            y = np.asarray(FRAME.geodetic_to_enu(la, lo, 0.0)[1], np.float64)
            x = np.clip((y - 47.0) / 38.0, 0.0, 1.0)
            return np.column_stack([-1.38 * x ** 3 * (10 - 15 * x + 6 * x * x)] * 2)
        got, (_w, _s, mv) = roads.line_points(pts, FRAME, (None, None, move))
        self.assertTrue(np.allclose(got[[0, -1]], pts))
        ys = got[:, 1]
        self.assertTrue(np.all(np.diff(ys) > 0))
        self.assertGreater(len(got), 10)
        self.assertGreater(ys[1], 47.0 - roads.LINE_STEP_M, "nothing added where nothing bends (y < 47 m)")
        self.assertTrue(np.allclose(got[:, 2], np.interp(ys, [0, 85], [5, 7])), "the line's own heights")
        fine = np.linspace(0, 85, 851)
        want = move(*(lambda la, lo: (lo, la))(*FRAME.enu_to_geodetic(np.zeros_like(fine), fine, 0.0)[:2]))[:, 0]
        self.assertLess(float(np.abs(np.interp(fine, ys, mv[:, 0]) - want).max()), 0.02)


class AiLanesFollowTest(unittest.TestCase):
    def _graph(self, f):
        return navgraph.build(FRAME, [f], flat, (JOINT, 0.0), window=1100.0)

    def test_popoli_lane_centres_go_on(self):
        """At the joint the 2 + 1 road's AI lanes hold the 1 + 1 road's (the added one between them, on the centre
        line): no lane centre moves there (0.69 m after #259, 1.65 m before)."""
        f = road_pair((2, 3), (None, {"lanes:forward": "2", "lanes:backward": "1"}))
        g = self._graph(f)
        at = ai_lanes(g, "cJ")
        sets = list(at.values())
        self.assertEqual(sorted(len(v) for v in sets), [2, 3])
        two, three = (sets if len(sets[0]) == 2 else sets[::-1])
        for c in two:
            self.assertLess(min(abs(c - d) for d in three), 0.02, (two, three))

    def test_ai_lanes_on_the_painted_lanes(self):
        """Past the taper the 2 + 1 road's AI lane centres are the painted lanes'; over it (the added lane opening at
        the edge, the AI's slot between the kept ones: BeamNG's even lanes about one node, navgraph._lane_fit) they
        stay inside the painted edges and move steadily from node to node."""
        f = road_pair((2, 3), (None, {"lanes:forward": "2", "lanes:backward": "1"}))
        g = self._graph(f)
        span = roads.road_tapers(f)[1][0][3]
        along = []
        for e in g["edges"]:
            for nm in e[:2]:
                q = g["nodes"][nm]
                if not JOINT + 0.5 < q[0] < 560.0:
                    continue
                b = painted(f, 1, q[0])
                ai = ai_lanes({"edges": [e], "nodes": g["nodes"]}, nm)[0]
                along.append((q[0], ai))
                if q[0] > JOINT + span + 0.5:
                    mids = (b[:-1] + b[1:]) / 2
                    for m in mids:
                        self.assertLess(min(abs(m - c) for c in ai), 0.05, (q, b, ai))
                else:
                    self.assertTrue(b[-1] - 0.05 < min(ai) and max(ai) < b[0] + 0.05, (q, b, ai))
        along.sort()
        for (x0, a0), (x1, a1) in zip(along[:-1], along[1:]):
            self.assertLess(float(np.abs(np.subtract(a1, a0)).max()), 0.05 * max(x1 - x0, 1.0) + 0.05,
                            ((x0, a0), (x1, a1)))

    def test_one_way_lane_centres_go_on(self):
        f = road_pair((2, 3), oneway=1)
        at = ai_lanes(self._graph(f), "cJ")
        sets = list(at.values())
        two, three = (sets if len(sets[0]) == 2 else sets[::-1])
        for c in two:
            self.assertLess(min(abs(c - d) for d in three), 0.02, (two, three))


if __name__ == "__main__":
    unittest.main()
