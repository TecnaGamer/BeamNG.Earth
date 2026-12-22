"""GitHub #1356: the S7 near Nowa Wies, Poland. The elevation shows the underpass of a street as an open cut without
its lid: the motorway, 163.7 m high on both sides, sagged 3 m into it (grading.over_tubes), and the street's end at
the tunnel's mouth, 6.7 m from the motorway's line, was taken for a junction with it and raised 5.7 m onto it
(grading.snap_junctions' tubes). Both in Rust: earthfast tubenotch.rs."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fast  # noqa: E402
import grading  # noqa: E402
import mapcells  # noqa: E402
import roads  # noqa: E402
from test_roads import FRAME, LAT, LON, features  # noqa: E402
from test_grading import FakeMD  # noqa: E402

TOP, FOOT = 163.7, 157.5            # the motorway's ground each side of the street, the street's
MOUTH = 8.0                         # m from the motorway's line to the tunnel's mouths
NEW = hasattr(fast._ef, "over_tubes") and hasattr(fast._ef, "tube_ends")


def elev(la, lo):
    """An embankment along north, 24 m wide at its top, cut open where the street crosses under it."""
    e, n, _ = FRAME.geodetic_to_enu(la, lo, 0.0)
    e, n = np.abs(np.asarray(e, np.float64)), np.abs(np.asarray(n, np.float64))
    bank = np.interp(e, [12.0, 24.0], [TOP, FOOT])
    return np.where(n < 6.0, FOOT, np.minimum(bank, np.interp(n, [6.0, 14.0], [FOOT, TOP])))


def plans():
    """{id: [Plan]} of the cell: a motorway north-south over a street east-west, the street's middle 16 m a tunnel."""
    f = features([[(0.0, -300.0), (0.0, 300.0)], [(-100.0, 0.0), (100.0, 0.0)]], ["motorway", "residential"],
                 flags=[(1, "is_tunnel", 0.5 - MOUTH / 200.0, 0.5 + MOUTH / 200.0)])
    planner = grading._Planner(FRAME, FakeMD(f), elev)
    out = {}
    for fid, p in planner._cell_road_plans(mapcells.cell_of(LAT, LON)):
        out.setdefault(str(fid)[:5], []).append(p)
    return out


@unittest.skipUnless(NEW, "needs an earthfast with over_tubes and tube_ends")
class OpenUnderpassTest(unittest.TestCase):
    def setUp(self):
        self.plans = plans()

    def test_the_motorway_goes_straight_over_the_street(self):
        p = max(self.plans["id000"], key=lambda q: len(q.xy))
        near = np.abs(p.xy[:, 1]) < 60.0
        self.assertGreater(int(near.sum()), 10)
        self.assertGreater(float(np.min(p.z[near])), TOP - 0.3)

    def test_the_street_stays_down_to_the_mouth(self):
        ends = 0
        for p in self.plans["id001"]:
            m = (np.abs(p.xy[:, 0]) < 60.0) & (np.abs(p.xy[:, 0]) >= MOUTH - 0.5)
            ends += bool(m.any())
            self.assertLess(float(np.max(p.z[m], initial=-np.inf)), FOOT + 0.6)
        self.assertGreaterEqual(ends, 2, "both sides of the motorway")


@unittest.skipUnless(NEW, "needs an earthfast with over_tubes and tube_ends")
class MouthIsNoJunctionTest(unittest.TestCase):
    """The street's end 6.7 m from the line of a motorway 14 m wide, as at Nowa Wies."""

    def snapped(self, line, cls, tubes):
        """The heights of a street west of (0, 0), ending there, beside a road along line at TOP."""
        x = np.arange(-120.0, 1.0, 4.0)
        street = grading.Plan(np.stack([x, 0 * x], 1), np.full(len(x), FOOT), 5, road_half=3.5)
        y = np.arange(-100.0, 101.0, 4.0)
        other = grading.Plan(np.stack([0 * y + line, y], 1), np.full(len(y), TOP - 1.0), 9, road_half=7)
        grading.snap_junctions([other, street], [roads.Spec(14.0, "paved", False, cls, False),
                                                 roads.Spec(7.0, "paved", False, "residential", False)], tubes)
        return street.z

    tube = np.array([[0.0, 0.0], [40.0, 0.0]])

    def test_a_road_beside_the_mouth_is_not_joined(self):
        self.assertAlmostEqual(float(self.snapped(6.7, "motorway", ())[-1]), TOP - 1.0, places=6)      # (the fault)
        np.testing.assert_array_equal(self.snapped(6.7, "motorway", [self.tube]), FOOT)
        np.testing.assert_array_equal(self.snapped(6.7, "motorway", [self.tube[::-1]]), FOOT)

    def test_a_road_through_the_mouth_is(self):
        self.assertAlmostEqual(float(self.snapped(0.0, "secondary", [self.tube])[-1]), TOP - 1.0, places=6)


@unittest.skipUnless(NEW, "needs an earthfast with over_tubes and tube_ends")
class TubesNearTest(unittest.TestCase):
    road = np.stack([np.zeros(76), np.arange(-150.0, 151.0, 4.0)], 1)
    tube = np.array([[-MOUTH, 0.0], [MOUTH, 0.0]])

    def test_the_tunnels_level_is_its_own_roads(self):
        pts, off, lev = grading._tubes_near([self.road], [self.tube, self.tube + 5000.0], elev, FRAME)
        self.assertEqual(off.tolist(), [0, 2])                          # (the far one left out)
        np.testing.assert_allclose(lev, [[FOOT, FOOT]], atol=0.01)
        la, lo, _ = FRAME.enu_to_geodetic(self.road[:, 0], self.road[:, 1], 0.0)
        z = np.asarray(elev(la, lo), np.float64)
        got = grading.over_tubes(self.road, z, (pts, off, lev))
        np.testing.assert_allclose(got, TOP, atol=0.01)
        self.assertIs(grading.over_tubes(self.road, got, (pts, off, lev)), got)     # (nothing left to raise)

    def test_none_near_nothing_read(self):
        self.assertIsNone(grading._tubes_near([self.road], [], elev, FRAME))
        self.assertIsNone(grading._tubes_near([self.road], [self.tube + 5000.0], None, FRAME))


if __name__ == "__main__":
    unittest.main()
