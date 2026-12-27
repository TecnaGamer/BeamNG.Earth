"""roads.mapped_ranges: Revamped roads' bridges end where the map ends them, but not over a road that passes under them
(GitHub #1782: Interstate 90's bridge ends above the ramp that leaves from under it, whose cut took I-90's lanes 2.6 m
down behind the bridge's end)."""
import math
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import mapcells  # noqa: E402
import roads  # noqa: E402
import roadsys  # noqa: E402
from test_gradesep import KEY, LON, roads_m_lon  # noqa: E402
from test_roads import features  # noqa: E402

L = 600.0
A, B = float(np.float32(0.4)), float(np.float32(0.6))     # (the map's shares are single precision)


def _place(at, deg=40.0, bridge=(0.4, 0.6), x0=-300.0, under="motorway"):
    """A motorway of 600 m along x, bridge its bridge range, and a road crossing under it at x = at (m along it) at deg."""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    p = x0 + at
    return features([[(x0, 0.0), (x0 + L, 0.0)], [(p - 200 * c, -200 * s), (p + 200 * c, 200 * s)]], ["motorway", under],
                    ids=["up", "low"], flags=[(0, "is_bridge") + tuple(bridge)])


class MappedRangesTest(unittest.TestCase):
    def test_a_bridge_ending_over_a_road_goes_on_past_it(self):
        f = _place(352.0)                                   # (its end 8 m past the crossing)
        (a, b, kind), = roads.mapped_ranges(f, 0)
        self.assertEqual((a, kind), (A, "bridge"))
        up, low = (float(roads._structure_width(f, i)) for i in (0, 1))
        sin, cos = math.sin(math.radians(40.0)), math.cos(math.radians(40.0))
        need = (low / 2 + roads.END_REACH_MARGIN_M) / sin + up / 2 * cos / sin
        self.assertAlmostEqual(b * L, 352.0 + need, delta=0.2)      # (clear of it across the bridge's whole width)
        self.assertGreater(b * L, 360.0 + 5.0)
        self.assertLessEqual(b * L, 360.0 + roads.SKEW_MAX_M + 0.01)
        self.assertEqual(roads.tag_level_ranges(f, 0), [(A, B, "bridge")])      # (the map's own stays)

    def test_every_other_mapped_end_stays(self):
        # a road well inside the bridge, one just past its end (its own ground approach), and none
        for f in (_place(300.0, deg=90.0), _place(385.0, deg=90.0), _place(30.0)):
            self.assertEqual(roads.mapped_ranges(f, 0), [(A, B, "bridge")])
            self.assertEqual(roads.mapped_ranges(f, 1), [])
        # far enough inside for the lanes, not for an abutment's slope: the deck builder's rule lengthens this one
        f = _place(350.5, deg=90.0, under="residential")
        self.assertEqual(roads.mapped_ranges(f, 0), [(A, B, "bridge")])
        self.assertGreater(roads._skew_decks(f, 0, roads.raw_level_ranges(f, 0))[0][1], 0.601)

    def test_a_road_with_a_tunnel_keeps_its_own(self):
        f = features([[(-300.0, 0.0), (300.0, 0.0)], [(55.0, -200.0), (55.0, 200.0)]], ["motorway", "motorway"],
                     flags=[(0, "is_bridge", 0.4, 0.6), (0, "is_tunnel", 0.7, 0.9)])
        self.assertEqual(roads.mapped_ranges(f, 0), roads.tag_level_ranges(f, 0))

    def test_the_roads_joined_at_the_bridge_s_end_stay_as_mapped(self):
        # (#896: a bridge ending where two ramps part does not go on into them)
        f = features([[(-300.0, 0.0), (0.0, 0.0)], [(0.0, 0.0), (300.0, 0.0)], [(-153.0, -200.0), (147.0, 200.0)]],
                     ["motorway"] * 3, flags=[(0, "is_bridge", 0.5, 1.0)])
        self.assertEqual(roads.mapped_ranges(f, 0), [(0.5, 1.0, "bridge")])
        self.assertEqual(roads.mapped_ranges(f, 1), [])

    def test_an_end_already_clear_of_the_road_stays(self):
        # (its end clear of the road under it, by less than the margin: #1785's moved 0.1 to 1.1 m)
        up, low = (float(roads._structure_width(_place(352.0), i)) for i in (0, 1))
        f = _place(360.0 - low / 2 - roads.END_REACH_MARGIN_M / 2, deg=90.0)
        self.assertEqual(roads.mapped_ranges(f, 0), [(A, B, "bridge")])
        self.assertGreater(roads.mapped_ranges(_place(360.0 - low / 2 + 0.5, deg=90.0), 0)[0][1], B)

    def test_a_road_joined_just_inside_the_bridge_s_end_is_not_under_it(self):
        # (Vienna, 48.19243, 16.41535: the map's bridge ends 0.18 m past the junction with a service road leaving at 18
        # degrees; taken for a road under the bridge, it made the bridge 30 m longer)
        c, s = math.cos(math.radians(18.0)), math.sin(math.radians(18.0))
        for sign, bridge in ((1.0, (0.4, 0.6)), (-1.0, (0.4, 0.6))):        # (at the bridge's end, at its start)
            x = sign * (60.0 - 0.18)
            up = sorted([(-300.0, 0.0), (x, 0.0), (300.0, 0.0)])
            side = [(x, 0.0), (x + sign * 200 * c, 200 * s)]
            through = [(x - sign * 200 * c, -200 * s)] + side
            for low in (side, side[::-1], through):         # (leaving there, ending there, crossing there on the level)
                f = features([up, low], ["motorway", "service"], flags=[(0, "is_bridge") + bridge])
                self.assertEqual(roads.mapped_ranges(f, 0), [(A, B, "bridge")], (sign, low))
            # the same road with no point of its own on the bridge's line passes under it (#1782) ...
            f = features([up, [through[0], through[2]]], ["motorway", "service"], flags=[(0, "is_bridge") + bridge])
            (a, b, _), = roads.mapped_ranges(f, 0)
            self.assertGreater(b - B if sign > 0 else A - a, 20.0 / L)
            # ... and a road joined there still counts where it passes under the bridge
            back = [(x, 0.0), (x + sign * 20, 15.0), (x - sign * 2, 15.0), (x - sign * 2, -100.0)]
            f = features([up, back], ["motorway", "motorway"], flags=[(0, "is_bridge") + bridge])
            (a, b, _), = roads.mapped_ranges(f, 0)
            self.assertGreater(b - B if sign > 0 else A - a, 3.0 / L)

    def test_a_road_joined_well_inside_the_bridge_still_counts(self):
        # (END_NODE_M is for the map's own slack at the end: 3 m inside, the rule is as it was)
        s, c = math.sin(math.radians(18.0)), math.cos(math.radians(18.0))
        f = features([[(-300.0, 0.0), (57.0, 0.0), (300.0, 0.0)], [(57.0, 0.0), (57.0 + 200 * c, 200 * s)]],
                     ["motorway", "service"], flags=[(0, "is_bridge", 0.4, 0.6)])
        self.assertGreater(roads.mapped_ranges(f, 0)[0][1], B + 20.0 / L)

    def test_which_ranges_the_road_system_takes(self):
        f = _place(352.0)
        with mock.patch.object(roads, "MAPPED_RANGES", lambda: True):
            want = roads.mapped_ranges(f, 0)
            self.assertEqual(roads.structure_ranges(f, 0), want)
            self.assertEqual(roads.level_ranges(f, 0), want)
            self.assertEqual(roads._level_lists(f, [0]), {0: want})
        with mock.patch.object(roads, "MAPPED_RANGES", lambda: False):
            self.assertEqual(roads.structure_ranges(f, 0), [(A, B, "bridge")])


class CellCopiesTest(unittest.TestCase):
    """A road's copies in two cells: the one without the road under its bridge's end takes the other's answer."""

    def copies(self, end_in_east, by=40.0):
        edge = (KEY.bounds()[2] - LON) * roads_m_lon()
        east = mapcells.CellKey(KEY.z, KEY.x + 1, KEY.y)
        # the bridge's end (360 m along) this far into the east cell, or short of it
        x0 = edge - 360.0 + (by if end_in_east else -by)
        both = _place(352.0, x0=x0)
        alone = features([[(x0, 0.0), (x0 + L, 0.0)]], ["motorway"], ids=["up"], flags=[(0, "is_bridge", 0.4, 0.6)])
        here, there = (alone, both) if end_in_east else (both, alone)
        here.__dict__.update(_bnge_cell=(str(KEY), "roads", ()), _bnge_neighbours=lambda: [there])
        there.__dict__.update(_bnge_cell=(str(east), "roads", ()), _bnge_neighbours=lambda: [here])
        return here, there, both

    def test_both_copies_have_the_bridge_the_cell_of_its_end_finds(self):
        for end_in_east in (True, False):
            with self.subTest(end_in_east=end_in_east):
                here, there, both = self.copies(end_in_east)
                a, b = roads.mapped_ranges(here, 0), roads.mapped_ranges(there, 0)
                self.assertGreater(b[0][1], 0.605)
                np.testing.assert_allclose([r[:2] for r in a], [r[:2] for r in b], atol=1e-9)
                self.assertEqual(roads._mapped_rows(both)[0][0][0][2], "bridge")

    def test_a_bridge_over_a_border_that_needs_nothing_keeps_the_map_s_exact_shares(self):
        # (another copy's shares come back with rounding: #1371 lost 350 lane samples to ends moved under a millimetre)
        here, there, _both = self.copies(True)
        far = _place(30.0, x0=float(here.lonlat[0][0] - LON) * roads_m_lon())
        far.__dict__.update(_bnge_cell=there.__dict__["_bnge_cell"], _bnge_neighbours=lambda: [here])
        here.__dict__["_bnge_neighbours"] = lambda: [far]
        self.assertEqual(roads.mapped_ranges(here, 0), [(A, B, "bridge")])

    def test_a_neighbour_not_at_hand_leaves_the_map_s_end(self):
        here, _there, _both = self.copies(True)
        here.__dict__["_bnge_neighbours"] = lambda: []
        self.assertEqual(roads.mapped_ranges(here, 0), [(A, B, "bridge")])

    def test_an_end_far_from_a_cell_asks_no_other_cell(self):
        # (each cell asked for is one more cell of map data to load: #1371 read 421 for 203; not a road whose home cell
        # it is: the next test)
        here, _there, _both = self.copies(True, by=roads.END_NEAR_M + 130.0)     # (its bridge is 120 m long)
        here.__dict__["_bnge_neighbours"] = mock.Mock(side_effect=AssertionError("asked"))
        with mock.patch.object(roads, "_home_cells", lambda feats: ["elsewhere"] * len(feats)):
            self.assertEqual(roads.mapped_ranges(here, 0), [(A, B, "bridge")])
            self.assertEqual(roads._mapped_rows(here)[1], {})

    def test_a_road_s_home_cell_asks_as_far_as_its_whole_deck_reaches(self):
        # (its deck is drawn from that copy: ended as the map has it, 3.7 m short of the ground the other cell cut back, #1457)
        for by, asks in ((roads.END_NEAR_M + 130.0, True), (roads.END_HOME_M + 130.0, False)):
            with self.subTest(by=by):
                here, there, _both = self.copies(True, by=by)
                with mock.patch.object(roads, "_home_cells", lambda feats: [str(KEY)] * len(feats)):
                    a = roads.mapped_ranges(here, 0)
                self.assertEqual(a[0][1] > 0.605, asks)
                if asks:
                    self.assertAlmostEqual(a[0][1], roads.mapped_ranges(there, 0)[0][1], places=9)


class JoinedBridgesTest(unittest.TestCase):
    """roadsys._joined_bridges: the network's copies of one road, one table a cell, have one bridge."""

    LL = np.array([[8.0, 47.0], [8.01, 47.0]])

    def table(self, cell, rng, ll=None):
        return dict(cell=cell, ids=["r|0"], ll=[self.LL if ll is None else ll], rng=[rng])

    def test_each_end_is_the_farthest_copy_s_and_the_deck_the_deepest(self):
        a = [(0.4, 0.62, 0.0, 0.0), (0.7, 0.8, 1.0, 0.0), (0.0, 1.0, 3.0, 1.2), (0.0, 1.0, 2.0, 1.0)]
        b = [(0.38, 0.6, 0.0, 0.0), (0.7, 0.8, 1.0, 0.0), (0.0, 1.0, 3.0, 1.5), (0.0, 1.0, 2.0, 1.0)]
        want = {"r|0": [(0.38, 0.62, 0.0, 0.0), (0.7, 0.8, 1.0, 0.0), (0.0, 1.0, 2.0, 1.0), (0.0, 1.0, 3.0, 1.5)]}
        for tabs in ([self.table("1/0/0", a), None, self.table("1/0/1", b)],
                     [self.table("1/0/1", b), self.table("1/0/0", a)]):
            self.assertEqual(roadsys._joined_bridges(tabs), want)

    def test_equal_copies_and_another_line_s_are_left_alone(self):
        a, b = [(0.4, 0.6, 0.0, 0.0)], [(0.4, 0.7, 0.0, 0.0)]
        self.assertEqual(roadsys._joined_bridges([self.table("1/0/0", a), self.table("1/0/1", list(a))]), {})
        self.assertEqual(roadsys._joined_bridges([self.table("1/0/0", a), self.table("1/0/1", b, self.LL + 1e-3)]), {})

    def test_copies_a_rounding_apart_are_one_line(self):
        # (each cell's points in its own rounding: Pittsburgh's 9th Street Bridge, 3.5e-10 degrees apart, #1457)
        a, b = [(0.4, 0.6, 0.0, 0.0)], [(0.4, 0.7, 0.0, 0.0)]
        for ll in (self.LL + 3.5e-10, self.LL - 3.5e-10):
            got = roadsys._joined_bridges([self.table("1/0/0", a), self.table("1/0/1", b, ll)])
            self.assertEqual(got, {"r|0": [(0.4, 0.7, 0.0, 0.0)]})
        more = np.vstack([self.LL, [[8.02, 47.0]]])
        self.assertEqual(roadsys._joined_bridges([self.table("1/0/0", a), self.table("1/0/1", b, more)]), {})


class BeforeWallsTest(unittest.TestCase):
    """roadsys._before_walls: a bridge end mapped just before the top of the wall it rests on (GitHub #1457)."""

    class Frame:
        def enu_to_geodetic(self, e, n, u):
            return np.asarray(e), np.asarray(n), u

        def geodetic_to_enu(self, la, lo, h):
            return la, lo, np.asarray(h)

    class Store:
        def __init__(self, wall, top):
            self.wall, self.top = wall, top

        def elev(self, la, _lo):
            return np.where(np.asarray(la) > 100.0 + self.wall, self.top, 0.0)

    def walls(self, wall, top, deck=6.0):
        # a deck from x = 0 to 100, its ground read END_PAST_M past each end; a wall this far past the far one
        p = roadsys.END_PAST_M
        ep, gu = np.array([[-p, 0.0], [100.0 + p, 0.0]]), np.zeros(2)
        parts = [(np.array([[0.0, 0.0], [100.0, 0.0]]), None)]
        return roadsys._before_walls(self.Store(wall, top), self.Frame(), parts, ep, gu, np.array([deck, deck])).tolist()

    def test_only_an_end_with_its_own_height_just_past_it(self):
        self.assertEqual(self.walls(3.0, 6.0), [False, True])
        self.assertEqual(self.walls(3.0, 6.4), [False, True])
        self.assertEqual(self.walls(3.0, 7.0), [False, False], "the wall's top is not the deck's height")
        self.assertEqual(self.walls(3.0, 4.0), [False, False], "ground half way up: an approach to raise")
        self.assertEqual(self.walls(8.0, 6.0), [False, False], "the wall farther off")
        self.assertEqual(self.walls(3.0, 1.5, deck=1.5), [False, False], "a low step, no wall")


if __name__ == "__main__":
    unittest.main()
