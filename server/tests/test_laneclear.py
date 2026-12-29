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
import roads  # noqa: E402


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

    @unittest.skipUnless(hasattr(laneclear.fast._ef, "corner_posts"), "the loaded earthfast has no corner check")
    def test_a_gate_on_a_paved_corner_goes_behind_its_kerb(self):
        """New Britain, 41.666058,-72.775499: beside the road, but on the asphalt of the junction's rounded corner."""
        a = np.radians(180.0 + 7.5 * np.arange(13))
        arc = np.c_[8.0 + 8.0 * np.cos(a), 13.0 + 8.0 * np.sin(a), np.zeros(13)]      # (kerb lines y = 5 and x = 0)
        fill = np.vstack([[-5.0, 0.0, 0.0], arc])
        at = laneclear.corners([{"pts": arc}, {"corner": {"arc": arc, "fill": fill}}, {"corner": {"fill": None}}])
        gate = ["rrgate", 1.5, 6.2, 0.0, 90.0, 1.0]
        rows, moved, dropped = laneclear.clear_posts([gate], self.ways(road()), slope, at)
        self.assertEqual((moved, dropped), (1, 0))
        self.assertAlmostEqual(float(np.hypot(rows[0][1] - 8.0, rows[0][2] - 13.0)), 6.8, delta=0.05)
        self.assertEqual(laneclear.clear_posts([gate], self.ways(road()), slope)[1:], (0, 0))
        self.assertIsNone(laneclear.corners([{"pts": arc}]))

    @unittest.skipUnless(hasattr(laneclear.fast._ef, "tunnel_street_runs"), "the loaded earthfast has no street runs")
    def test_an_underpass_drawn_at_street_level_opens_the_median(self):
        """Portici, 40.819374,14.352919: the A3's median barrier stood across the street drawn over it."""
        import medians
        sides = []
        for y, way in ((-7.0, 1), (7.0, -1)):
            spec = roads.Spec(12.0, "paved", False, "motorway", True, 2.5, 1)
            line = np.c_[np.linspace(-400, 400, 41), np.full(41, y), np.zeros(41)]
            sides.append((f"a{y}", spec, line[::way], 0.0))
        street = roads.Spec(7.0, "paved", False, "residential", False, 2.5, None)
        xy, z = np.array([[0.0, -16.0], [0.0, 0.0], [0.0, 16.0]]), np.zeros(3)
        flat = lambda p: np.zeros(len(p))       # noqa: E731
        under = laneclear.street_tunnels([("t", street, xy, z - 0.3, 0.0)], flat)
        self.assertEqual([len(r[2]) for r in under], [3])
        self.assertEqual(laneclear.street_tunnels([("t", street, xy, z - 6.0, 0.0)], flat), [])
        box = (-128.0, -128.0, 128.0, 128.0)
        whole, opened = (medians.modules(r, box, country="IT") for r in (sides, sides + under))
        near = lambda m: (np.abs((m[:, 2] + m[:, 4]) / 2) < 4.0).sum()      # noqa: E731
        self.assertGreater(near(whole), 0)
        self.assertEqual(near(opened), 0)
        self.assertGreater(len(opened), len(whole) / 3)

    @unittest.skipUnless(hasattr(laneclear.fast._ef, "tunnel_street_runs"), "the loaded earthfast has no street runs")
    def test_only_the_ground_near_the_tile_is_asked_for(self):
        """Baltimore's harbour, tile 37659_49969: a tunnel's far end lay on an airport, whose ground was made for it."""
        box = (0.0, 0.0, 100.0, 100.0)
        asked = []

        def flat(p):
            asked.extend(p[:, 0].tolist())
            return np.zeros(len(p))
        x = np.arange(-1000.0, 2001.0, 100.0)
        part = ("t", None, np.c_[x, np.full(len(x), 50.0)], np.zeros(len(x)), 0.0)
        (_f, _s, line, _l), = laneclear.street_tunnels([part], flat, box)
        self.assertEqual((asked[0], asked[-1], len(asked)), (-200.0, 300.0, 6))
        self.assertEqual(line[:, 0].tolist(), asked)
        away = ("t", None, part[2] + [0.0, 400.0], part[3], 0.0)
        self.assertEqual(laneclear.street_tunnels([away], flat, box), [])
        self.assertEqual(len(asked), 6)
        # (one segment across the tile, both its ends far off: looked at)
        over = ("t", None, np.array([[-900.0, 50.0], [900.0, 50.0]]), np.zeros(2), 0.0)
        self.assertEqual(len(laneclear.street_tunnels([over], flat, box)[0][2]), 2)
        # (a height not known far off: the run is no road here either, as in the tile it lies in)
        z = np.zeros(len(x))
        z[0] = np.nan
        z[1:3] = 0.5
        torn = laneclear.street_tunnels([("t", None, part[2], z, 0.0)], flat, box)
        self.assertEqual([len(r[2]) for r in torn], [len(x)])

    @unittest.skipUnless(hasattr(laneclear.fast._ef, "tunnel_street_runs"), "the loaded earthfast has no street runs")
    def test_a_motorways_own_shallow_underpass_gets_no_median(self):
        import medians
        sides, own = [], []
        for y, way in ((-7.0, 1), (7.0, -1)):
            spec = roads.Spec(12.0, "paved", False, "motorway", True, 2.5, 1)
            for name, x0, x1, out in (("a", -400, -40, sides), ("t", -40, 40, own), ("b", 40, 400, sides)):
                x = np.linspace(x0, x1, 21)
                out.append((f"{name}{y}", spec, np.c_[x, np.full(21, y), np.zeros(21)][::way], 0.0))
        flat = lambda p: np.zeros(len(p))       # noqa: E731
        under = laneclear.street_tunnels([(f, s, ln[:, :2], ln[:, 2] - 0.5, lon) for f, s, ln, lon in own], flat)
        self.assertEqual(len(under), 2)
        box = (-128.0, -128.0, 128.0, 128.0)
        before, along = (medians.modules(r, box, country="IT") for r in (sides, sides + under))
        now = medians.modules(sides + laneclear.crossing_median(under, "IT"), box, country="IT")
        self.assertGreater(len(along), len(before))             # (what it would get)
        np.testing.assert_array_equal(now, before)              # (the approaches keep theirs)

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
