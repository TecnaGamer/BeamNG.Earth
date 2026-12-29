"""Adjacent street pieces are not the two carriageways of a divided road (roads.navigation_specs, PR #1286)."""
import math
import os
from pathlib import Path
import sys
import unittest

import numpy as np

HERE = Path(__file__).resolve().parent
os.environ.setdefault("BNE_REGIONAL_DIR", str(HERE / "fixtures/regional"))
sys.path[:0] = [str(HERE.parent), str(HERE)]
import navgraph
import roads
from test_roads import FRAME, features, flat, rules


def urban(la, lo):
    return np.ones(np.shape(la), bool)


def named(lines):
    f = features(lines, ["secondary"] * len(lines))
    f.attrs["name"] = np.array(["Connected Street"] * len(lines))
    return f


def street():
    # Relative geometry of the Chicago junction: two short pieces connect long
    # stretches of the same two-way street, with a small bend at each join.
    points = [(-192.79, -8.81), (0., 0.), (7.57, .44), (12.47, .89),
              (19.59, .88), (136.69, 3.51)]
    f = named([[a, b] for a, b in zip(points, points[1:])])
    f.rules["connectors"] = rules([(i, f"joint{i}", 0., 0.) for i in range(5)] +
                                  [(i, f"joint{i + 1}", 1., 1.) for i in range(5)])
    return f


class CarriagewayOverlapTest(unittest.TestCase):
    def both(self, f, left_hand=False):
        drawn = roads.road_specs(f, urban, left_hand=left_hand)
        return drawn, roads.navigation_specs(f, drawn, left_hand)

    def test_short_connected_street_pieces_keep_two_way_access(self):
        for left_hand in (False, True):
            with self.subTest(left_hand=left_hand):
                f = street()
                drawn, nav = self.both(f, left_hand)
                self.assertTrue(any(sp.oneway for sp in drawn))     # (the drawn roads' own rule, which this is about)
                self.assertFalse(any(sp.oneway or sp.dir for sp in nav))
                # Reading navigation directions must not change the physical specs or their cache.
                self.assertEqual(roads.road_specs(f, urban, left_hand=left_hand), drawn)
                for n, d in zip(nav, drawn):
                    self.assertEqual(n._replace(oneway=d.oneway, dir=d.dir), d)

    def test_a_vertex_on_the_next_piece_does_not_put_it_beside(self):
        # both ends of the first piece lie before the second one's start; its vertex at 10 m is no nearer point
        for b in ([(0., 8.), (20., 8.)], [(0., 8.), (10., 8.), (20., 8.)]):
            for reverse in (False, True):
                with self.subTest(b=b, reverse=reverse):
                    _drawn, nav = self.both(named([[(-9., 0.), (-1., 0.)], b[::-1] if reverse else b]))
                    self.assertFalse(any(sp.oneway for sp in nav))

    def test_real_divided_streets_keep_their_inferred_directions(self):
        angle = math.radians(20.)
        bend = [(0., 0.), (50., 0.), (50. + 50. * math.cos(angle), 50. * math.sin(angle))]
        beside = [(0., 12.), (50. - 12. * math.tan(angle / 2.), 12.),
                  (bend[-1][0] - 12. * math.sin(angle), bend[-1][1] + 12. * math.cos(angle))]
        for lines in ([[(0., 0.), (100., 0.)], [(100., 12.), (0., 12.)]], [bend, beside[::-1]]):
            for left_hand in (False, True):
                with self.subTest(lines=lines, left_hand=left_hand):
                    drawn, nav = self.both(named(lines), left_hand)
                    self.assertEqual([sp.dir for sp in nav], [-1, -1] if left_hand else [1, 1])
                    self.assertEqual(nav, drawn)

    def test_a_mapped_one_way_street_stays_one(self):
        f = street()
        f.rules["oneway"] = rules([(i, 1, 0., 1.) for i in range(5)])
        drawn, nav = self.both(f)
        self.assertTrue(all(sp.oneway for sp in drawn))
        self.assertEqual(nav, drawn)

    def test_graph_can_cross_the_loaded_junction_both_ways(self):
        graph = navgraph.build(FRAME, [street()], flat, (0., 0.),
                               urban_fn=urban, signals=[], country="US", window=300.)
        links = {name: set() for name in graph["nodes"]}
        for a, b, one_way, *_ in graph["edges"]:
            links[a].add(b)
            if not one_way:
                links[b].add(a)
        for start, end in (("cjoint0", "cjoint5"), ("cjoint5", "cjoint0")):
            pending, seen = [start], set()
            while pending:
                name = pending.pop()
                if name in seen:
                    continue
                seen.add(name)
                pending.extend(links[name] - seen)
            self.assertIn(end, seen)


if __name__ == "__main__":
    unittest.main()
