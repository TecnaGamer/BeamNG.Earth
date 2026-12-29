"""tools/worldlab/railcheck.py ("rails DIR"): what a wheelset down a capture's routes finds, over made-up solids: every
fault is told once, one on the second of two routes that share a stretch too, and nothing where no tile has come."""
import os
import sys
import types
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(1, os.path.join(HERE, "..", "..", "tools", "worldlab"))     # (before tools/, run_tests.py's own folder:
#                                                                            tools/drive.py is another module)
import railcheck  # noqa: E402

GAUGE = 1.435


def boxes(line, gauge=GAUGE, lift=(0.0, 0.0), gap=None):
    """The tops of two rails 0.3 m wide along line ((n, 2)), top at 0; gap: (from, to) stations without the left one."""
    line = np.asarray(line, float)
    u = np.gradient(line, axis=0)
    n = np.c_[-u[:, 1], u[:, 0]] / np.hypot(*u.T)[:, None]
    P, T = [], []
    for k, sg in enumerate((1, -1)):
        for i in range(len(line) - 1):
            if gap and k == 0 and gap[0] <= i < gap[1]:
                continue
            b = 4 * len(P)
            q = [line[j] + n[j] * sg * (gauge / 2 + w) for j, w in ((i, 0), (i + 1, 0), (i + 1, 0.3), (i, 0.3))]
            P.append(np.c_[np.array(q), np.full(4, lift[k])])
            T += [(b, b + 1, b + 2), (b, b + 2, b + 3)]
    return np.concatenate(P), np.array(T)


def slab(x, y, z, w=0.4):
    return np.array([(x - w, y - w, z), (x + w, y - w, z), (x + w, y + w, z), (x - w, y + w, z)]), np.array([(0, 1, 2), (0, 2, 3)])


def box(x, thick, tall):
    """A closed box across the track from x on, its floor at -1."""
    c = np.array([(a, b, h) for h in (-1.0, tall) for b in (-4.0, 4.0) for a in (x, x + thick)])
    q = [(0, 1, 3, 2), (4, 5, 7, 6), (0, 1, 5, 4), (2, 3, 7, 6), (0, 2, 6, 4), (1, 3, 7, 5)]
    return c, np.array([t for a, b, d, e in q for t in ((a, b, d), (a, d, e))])


def right_up(dz):
    """A track whose right rail is dz higher from 50 m on."""
    P, T = boxes([(float(x), 0.0) for x in range(0, 101, 2)])
    P = P.copy()
    P[(P[:, 1] < 0) & (np.repeat(P.reshape(-1, 4, 3)[..., 0].mean(1), 4) > 50), 2] += dz
    return P, T


class RailCheckTest(unittest.TestCase):
    def check(self, lines, solids, here=lambda x, y: np.ones(len(x), bool), rows=()):
        objs, shapes = [], {}
        for k, (p, t) in enumerate(solids):
            shapes[k] = types.SimpleNamespace(tris=t)
            objs.append(types.SimpleNamespace(id=f"roads:{k}", key=f"t{k}", what="rail", blob=k, world=lambda _s, p=p: p,
                                              box=lambda _s, p=p: (p.min(0), p.max(0))))
        sc = types.SimpleNamespace(objs=objs, cap=types.SimpleNamespace(shape=shapes.get), rail_routes={}, block=None, rows=rows,
                                   latlon_of=lambda x, y: (y / 1e5, x / 1e5))
        with mock.patch.object(railcheck.drive, "_judged", lambda _s, x, y: (here(x, y), None)), \
                mock.patch.object(railcheck.drive, "terrain_height", lambda _b, x, y: np.full(len(x), -1.0)):
            return railcheck.check(sc, [(np.c_[np.asarray(x, float), np.zeros(len(x))], "t0") for x in lines])

    def kinds(self, r):
        return sorted(f["kind"] for f in r["faults"])

    straight = [(float(x), 0.0) for x in range(0, 101, 2)]

    def test_whole_track(self):
        for g in (GAUGE, 1.067, 1.0, 0.914, 0.9, 0.76, 0.6):
            r = self.check([self.straight], [boxes(self.straight, g)])
            self.assertEqual(r["faults"], [], g)
            self.assertGreater(r["track_m"], 85)

    def test_each_kind(self):
        x = self.straight
        cases = {"left": ([boxes(x, gap=(20, 23))], 1), "hit": ([boxes(x), slab(50, 0, -0.05)], 1),
                 "wall": ([boxes(x), slab(50, 0, 1.5)], 1), "tilt": ([boxes(x, lift=(0.08, 0.0))], 1),
                 "step": ([boxes(x[:26]), tuple(a + b for a, b in zip(boxes(x[25:]), (np.array([0, 0, 0.1]), 0)))], 1),
                 "gauge": ([boxes(x[:26]), boxes(x[25:], GAUGE - 0.1)], 1)}
        for kind, (solids, n) in cases.items():
            self.assertEqual(self.kinds(self.check([x], solids)).count(kind), n, kind)

    def test_a_post_in_the_track(self):
        def rows(name, y, height=4.0):
            return types.SimpleNamespace(groups=[name], group=[0], height=np.array([height]), kind="props",
                                         world=lambda _s: np.array([[50.0, y, -0.8]]))
        for row, there in ((rows("rrgate", 0.5), True), (rows("rrgate", 2.4), False), (rows("rrbuffer", 0.0), False),
                           (rows("shrub", 0.0), False), (rows("rrgate", 0.5, 0.9), False)):
            r = self.check([self.straight], [boxes(self.straight)], rows=[row])
            self.assertEqual(self.kinds(r), ["wall"] if there else [], (row.groups, there))

    def test_the_other_kinds(self):
        x = self.straight
        self.assertIn("right", self.kinds(self.check([x], [self.right_gone()])))
        # both rails 0.1 m to the side at once; the line's way on, the rails' another
        for y in (0.1, -0.1):
            self.assertIn("aside", self.kinds(self.check([x], [boxes(x[:26]), boxes([(a, y) for a, _y in x[25:]])])), y)
        away = [(float(a), max(0, a - 40) ** 2 / 600) for a in range(0, 101, 2)]
        self.assertIn("lost", self.kinds(self.check([x], [boxes(away)])))

    @staticmethod
    def right_gone():
        """A track without its right rail between 40 and 46 m."""
        P, T = boxes([(float(x), 0.0) for x in range(0, 101, 2)])
        mid = P[T].mean(1)
        return P, T[~((mid[:, 1] < 0) & (mid[:, 0] > 40) & (mid[:, 0] < 46))]

    def test_a_raw_corner_is_told_an_eased_one_not(self):
        for deg, told in ((9.0, True), (12.0, True), (3.0, False)):
            t = np.radians(deg)
            line = [(float(x), 0.0) for x in range(0, 51, 2)] + [(50 + a * np.cos(t), a * np.sin(t)) for a in range(2, 51, 2)]
            self.assertEqual("turn" in self.kinds(self.check([line], [boxes(line)])), told, deg)
        curve = [(100 * np.sin(a), 100 - 100 * np.cos(a)) for a in np.arange(0, 0.9, 0.02)]
        self.assertEqual(self.check([curve], [boxes(curve)])["faults"], [])

    def test_a_short_or_tall_thing_is_not_missed_wherever_the_run_began(self):
        x = self.straight
        for y in np.arange(50, 50.5, 0.11):
            for tall in (2.0, 3.5, 9.0):
                self.assertIn("wall", self.kinds(self.check([x], [boxes(x), box(y, 0.2, tall)])), (y, tall))
            self.assertIn("hit", self.kinds(self.check([x], [boxes(x), slab(y, 0, -0.05, 0.1)])), y)
            cut = [boxes([(a, 0.0) for a in (0.0, 20.0, y)]), boxes([(a, 0.0) for a in (y + 0.3, 70.0, 100.0)])]
            self.assertTrue({"left", "right"} <= set(self.kinds(self.check([x], cut))), y)

    def test_one_wheels_step_and_a_foreign_rail_in_its_tread(self):
        x = self.straight
        self.assertIn("step", self.kinds(self.check([x], [right_up(0.045)])))
        P, T = slab(50, GAUGE / 2 + 0.3, 0.07, 0.22)          # (0.08 m from the inner face outward)
        self.assertIn("step", self.kinds(self.check([x], [boxes(x), (P, T)])))

    def test_a_route_that_ends_on_its_own_is_kept(self):
        told = {"pos": (0, 0), "junctions": [{"a": [0, 0, 0, 300, 0, 0], "b": [0, 0, 0, 285, 0, 0, 299, 4, 0], "c": [280, 0, 0]}]}
        sc = types.SimpleNamespace(rail_routes={"t": (told, None, None)}, origin=None)
        with mock.patch.object(railcheck.scenemod, "placement", lambda *_a: (np.eye(3), np.zeros(3))):
            self.assertEqual(len(railcheck.routes(sc)), 2)

    def test_another_captures_routes_are_placed_in_this_ones_world(self):
        """(the two can end on other origins: the routes lay a kilometre off, and nothing was judged)"""
        told = {"pos": (0, 0), "junctions": [], "x": [[0, 0, 0, 100, 0, 0]]}
        here, there = (53.32, 10.18), (53.32, 10.19)
        sc = types.SimpleNamespace(rail_routes={"t": (told, here, 0.0)}, origin=there)
        (own, _), = railcheck.routes(sc)
        (line, _), = railcheck.routes(sc, here)
        self.assertGreater(abs(own[0, 0]), 500)
        self.assertLess(np.abs(line - [[0, 0, 0], [100, 0, 0]]).max(), 0.01)

    def test_nothing_judged_is_said(self):
        r = self.check([self.straight], [boxes(self.straight)], here=lambda x, y: x < -1)
        self.assertEqual(r["track_m"], 0)
        self.assertIn("nothing was judged", railcheck.text(r))

    def test_a_fault_past_a_shared_stretch_is_told_and_told_once(self):
        side = [(float(x), max(0, x - 40) ** 2 / 600) for x in range(0, 101, 2)]
        solids = [boxes(self.straight[:21]), boxes(side), slab(20, 0, 1.5), slab(90, side[45][1], 1.5)]
        alone = self.check([self.straight], [boxes(self.straight), solids[2]])
        self.assertEqual(self.kinds(alone), ["wall"])
        r = self.check([self.straight, side], solids)
        self.assertEqual(self.kinds(r).count("wall"), 2)

    def test_nothing_is_judged_where_no_tile_has_come(self):
        r = self.check([self.straight], [boxes(self.straight[:26])], here=lambda x, y: x < 48)
        self.assertEqual(r["faults"], [])


if __name__ == "__main__":
    unittest.main()
