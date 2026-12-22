"""laneclear: no lamp, crossing device or barrier module stands in a lane of the roads as they are drawn."""
import os
import sys
import types
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import furniture  # noqa: E402
import guardrails  # noqa: E402
import laneclear  # noqa: E402


def road(width=10.0, cls="residential", y=0.0, z=0.0, **k):
    spec = types.SimpleNamespace(cls=cls, kind="asphalt", width=width, lanes=2, oneway=k.get("oneway", False), link=False,
                                 urban=k.get("urban", True), street=None, mountain=False, dir=None)
    return ("f", spec, np.array([[-60.0, y, z], [0.0, y, z], [60.0, y, z]]), 0.0)


def lamp(x, y, z=0.0, yaw=0.0, group=None):
    return [group or furniture.G_LAMP, x, y, z, yaw, 1.0, furniture.LAMP_H[furniture.G_LAMP], 0.0]


def rail(x, y, yaw_vec, group=0, z=0.0):
    ux, uy = yaw_vec
    return [group, x, y, z, 0.0, 0.0, 0.9, 0.5, ux, uy, 0.0, -uy, ux, 0.0, 0.0, 0.0, 1.0]


def slope(xy):
    return np.asarray(xy)[:, 1] * 0.1


@unittest.skipUnless(laneclear.available(), "the loaded earthfast has no lane check")
class LaneClearTest(unittest.TestCase):
    def ways(self, *r, decks=()):
        return laneclear.ways(r, decks)

    def test_a_lamp_in_the_road_goes_beside_it_with_its_lenses(self):
        row = lamp(5.0, 3.0, z=0.3)
        lenses = furniture.lamp_lenses([row])
        self.assertTrue(lenses)
        other = lamp(5.0, 9.0, z=0.9)
        rows, moved, dropped = laneclear.clear_posts([row, *lenses, other], self.ways(road()), slope)
        self.assertEqual((moved, dropped), (1, 0))
        self.assertEqual(rows[0][:4], [furniture.G_LAMP, 5.0, 5.6, 0.56])
        self.assertEqual(rows[-1], other)
        want = {tuple(r[:1]) + tuple(np.round(r[1:4], 1)) for r in furniture.lamp_lenses([rows[0]])}
        self.assertEqual({tuple(r[:1]) + tuple(np.round(r[1:4], 1)) for r in rows[1:-1]}, want)

    def test_a_lamp_with_nowhere_to_go_leaves_with_its_lenses(self):
        row = lamp(5.0, 0.0)
        rows, moved, dropped = laneclear.clear_posts([row, *furniture.lamp_lenses([row])], self.ways(road(24.0)), slope)
        self.assertEqual((rows, moved, dropped), ([], 0, 1))

    def test_crossing_devices_stand_beside_the_drawn_road(self):
        rows, moved, _ = laneclear.clear_posts([["rrgate_eu", 0.0, 4.0, 0.4, 90.0, 1.0, 8.25, 0.0]], self.ways(road()), slope)
        self.assertEqual((moved, rows[0][2]), (1, 6.2))

    def test_other_rows_and_utility_poles_stay(self):
        rows = [["bench", 0.0, 1.0, 0.0, 0.0, 1.0, 1.0, 0.0], lamp(0.0, 1.0, group=furniture.G_POLELAMP),
                ["pole", 0.0, 1.0, 0.0, 0.0, 1.0, 9.0, 0.0]]
        self.assertEqual(laneclear.clear_posts(rows, self.ways(road()), slope), (rows, 0, 0))

    def test_no_barrier_module_stands_across_a_lane(self):
        across, along = rail(0.0, 1.0, (0.0, 1.0)), rail(0.0, 4.9, (1.0, 0.0))
        jersey_along = rail(0.0, 4.9, (0.0, 1.0), group=guardrails.G_JERSEY)       # (its line is the second axis)
        post = rail(0.0, 1.0, (0.0, 1.0), group=9)
        rows, n = laneclear.clear_barriers([across, along, jersey_along, post], self.ways(road()))
        self.assertEqual((rows, n), ([along, jersey_along, post], 1))

    def test_a_bridges_rail_is_not_in_the_road_below_and_a_decks_lanes_count(self):
        over = rail(0.0, 0.0, (0.0, 1.0), z=6.0)
        self.assertEqual(laneclear.clear_barriers([over], self.ways(road()))[1], 0)
        f, spec, line, lon = road(z=6.0)
        self.assertEqual(laneclear.clear_barriers([over], self.ways(decks=[(f, spec, line[:, :2], line[:, 2], lon)]))[1], 1)

    def test_no_roads_leave_everything(self):
        self.assertIsNone(laneclear.ways([], []))
        self.assertEqual(laneclear.clear_barriers([rail(0, 0, (0, 1))], None)[1], 0)


if __name__ == "__main__":
    unittest.main()
