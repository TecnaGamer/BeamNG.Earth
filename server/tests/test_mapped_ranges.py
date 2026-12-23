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
        # (each cell asked for is one more cell of map data to load: #1371 read 421 for 203)
        here, _there, _both = self.copies(True, by=roads.END_NEAR_M + 130.0)     # (its bridge is 120 m long)
        here.__dict__["_bnge_neighbours"] = mock.Mock(side_effect=AssertionError("asked"))
        self.assertEqual(roads.mapped_ranges(here, 0), [(A, B, "bridge")])
        self.assertEqual(roads._mapped_rows(here)[1], {})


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


if __name__ == "__main__":
    unittest.main()
