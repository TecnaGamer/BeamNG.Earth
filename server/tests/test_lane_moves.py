"""Lane lines where the lane count changes (GitHub fork #282, part 2 of #274; the user, 2026-12-03: "a road goes two to
three lanes and it's quite abrupt ... road suddenly goes three lanes and traffic jerks"): the lines go on through the
joint (each where the road with fewer lanes has it), the lanes added open from nothing next to the centre line (a
one-way road's in its middle) and run to their own places over the road's taper (roads.lane_moves); the AI's lanes are
the painted ones (navgraph._lane_fit). At the SR17 delle Svolte di Popoli (1 + 1 into 2 + 1) the centre line stepped
1.4 m at the joint and the AI's lane centres 0.69 m."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import navgraph  # noqa: E402
import railtags  # noqa: E402
import roads  # noqa: E402
from test_roads import FRAME, features, flat, rules  # noqa: E402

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


def painted(f, i, x):
    """Road i's painted lane boundaries at x (left to right of its own line, its drive edges first and last), as
    roads.extras lays them: lane_lines spread with the drawn width's taper, moved by lane_move_at."""
    sp = roads.road_specs(f)[i]
    lines = roads.lane_lines(sp, roads.lane_tags(f, i))
    la, lo, _ = FRAME.enu_to_geodetic(np.array([float(x)]), np.array([0.0]), 0.0)
    ws = roads.taper_widths(sp.width, roads.road_tapers(f)[i], lo, la)
    w = sp.width if ws is None else float(ws[0])
    drive = roads.lane_layout(sp)[0]
    d = max(drive + (w - sp.width), 0.5)
    mv = roads.lane_move_at(roads.lane_moves(f)[i], lo, la)
    mv = np.zeros(len(lines)) if mv is None else mv[0]
    doff = roads.driving_offset(sp)
    return np.r_[doff + d / 2, [b + o * d / max(drive, 0.5) + m for (b, o, _r), m in zip(lines, mv)], doff - d / 2]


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
        # at the joint: the same edges, the centre line where the 1 + 1 road has it, the added lane of no width there
        self.assertAlmostEqual(a[0], b[0], delta=0.01)
        self.assertAlmostEqual(a[-1], b[-1], delta=0.01)
        self.assertAlmostEqual(b[1], a[1], delta=0.01, msg=(a, b))         # (the centre line)
        self.assertAlmostEqual(b[2], b[1], delta=0.01, msg=b)              # (the forward lanes' line: from it)
        # past the taper: its own lines (2 + 1 lanes of equal width)
        span = roads.road_tapers(f)[1][0][3]
        far = painted(f, 1, JOINT + span + 1.0)
        self.assertTrue(np.allclose(np.diff(far), np.diff(far)[0], atol=0.01), far)
        # in between: every line moves steadily, no lane narrower than at the joint
        xs = np.linspace(JOINT, JOINT + span, 61)
        cols = np.array([painted(f, 1, x) for x in xs])
        for c in range(cols.shape[1]):
            self.assertTrue(np.all(np.diff(cols[:, c]) * np.sign(cols[-1, c] - cols[0, c]) >= -1e-6), c)
        self.assertLess(float(np.abs(np.diff(cols, axis=0)).max()), 0.15, "no step")

    def test_one_way_two_into_three_opens_in_the_middle(self):
        f = road_pair((2, 3), oneway=1)
        self.assertEqual(roads.lane_moves(f)[0], ())
        a, b = painted(f, 0, JOINT), painted(f, 1, JOINT)
        # (the 2-lane road's line in the middle: both lines of the 3-lane road start from it)
        self.assertAlmostEqual(b[1], a[1], delta=0.01, msg=(a, b))
        self.assertAlmostEqual(b[2], a[1], delta=0.01, msg=(a, b))

    def test_line_reversed(self):
        """The second road drawn against the first: the same lines, in its own frame."""
        f = road_pair((2, 3), (None, {"lanes:forward": "1", "lanes:backward": "2"}), reverse_second=True)
        a, b = painted(f, 0, JOINT), in_x(f, 1, painted(f, 1, JOINT))
        self.assertAlmostEqual(b[1], a[1], delta=0.01, msg=(a, b))
        self.assertAlmostEqual(b[2], a[1], delta=0.01, msg=(a, b))

    def test_two_plus_one_passing_lane_changing_sides(self):
        """2 + 1 into 1 + 2 at one width (a 2 + 1 road's passing lane changing sides): both roads move their centre
        line half way, each its passing lane opening from it; the kernel tapers both at one width."""
        f = road_pair((3, 3), ({"lanes:forward": "2", "lanes:backward": "1"},
                               {"lanes:forward": "1", "lanes:backward": "2"}))
        specs = roads.road_specs(f)
        self.assertAlmostEqual(specs[0].width, specs[1].width)
        self.assertTrue(all(roads.road_tapers(f)), "a taper at one width")
        self.assertTrue(all(roads.lane_moves(f)))
        a, b = painted(f, 0, JOINT), painted(f, 1, JOINT)
        ca, cb = a[1 + [r for _b, _o, r in roads.lane_lines(specs[0], roads.lane_tags(f, 0))].index("centre")], \
            b[1 + [r for _b, _o, r in roads.lane_lines(specs[1], roads.lane_tags(f, 1))].index("centre")]
        self.assertAlmostEqual(ca, cb, delta=0.01, msg=(a, b))
        self.assertAlmostEqual(ca, 0.0, delta=0.01, msg="half way between theirs")

    def test_taper_as_long_as_the_added_lane_asks(self):
        """The road adding a lane tapers over the length a lane's width asks at its speed (not half the width change)."""
        f = road_pair((2, 3), (None, {"lanes:forward": "2", "lanes:backward": "1"}))
        sp = roads.road_specs(f)[1]
        lw = roads.lane_counts(roads.lane_lines(sp, roads.lane_tags(f, 1)), sp)[2]
        fewer, more = roads.road_tapers(f)[0][0][3], roads.road_tapers(f)[1][0][3]
        self.assertGreater(more, fewer, "its added lane's length, not half the width's")
        self.assertGreater(lw, 2.5)

    def test_same_lanes_no_moves(self):
        f = road_pair((2, 2))
        self.assertEqual(list(roads.lane_moves(f)), [(), ()])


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
        """Along the 2 + 1 road the AI's lane centres are the painted lanes' (each lane wider than 1 m)."""
        f = road_pair((2, 3), (None, {"lanes:forward": "2", "lanes:backward": "1"}))
        g = self._graph(f)
        for e in g["edges"]:
            for nm in e[:2]:
                q = g["nodes"][nm]
                if not JOINT + 0.5 < q[0] < 560.0:
                    continue
                b = painted(f, 1, q[0])
                mids, widths = (b[:-1] + b[1:]) / 2, b[:-1] - b[1:]
                ai = ai_lanes({"edges": [e], "nodes": g["nodes"]}, nm)[0]
                for m, w in zip(mids, widths):
                    if w > 1.0:
                        self.assertLess(min(abs(m - c) for c in ai), 0.05, (q, b, ai))

    def test_one_way_lane_centres_go_on(self):
        f = road_pair((2, 3), oneway=1)
        at = ai_lanes(self._graph(f), "cJ")
        sets = list(at.values())
        two, three = (sets if len(sets[0]) == 2 else sets[::-1])
        for c in two:
            self.assertLess(min(abs(c - d) for d in three), 0.02, (two, three))


if __name__ == "__main__":
    unittest.main()
