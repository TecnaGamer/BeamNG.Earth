"""An inferred bridge spans the whole cut (gradesep._rim_to_rim) and never lies lower over what it crosses than the
ground envelope's profile (roads.deck_profile's inferred)."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import gradesep  # noqa: E402
import roads  # noqa: E402

FRAME = SimpleNamespace(enu_to_geodetic=lambda x, y, z: (np.asarray(y), np.asarray(x), z))


def md_of(gx, gz):
    """A map whose ground is a profile along x (m): the heights gz at gx."""
    return SimpleNamespace(dem=SimpleNamespace(sample=lambda la, lo, zoom: np.interp(np.asarray(lo), gx, gz)))


def street(x0=-80.0, x1=60.0):
    pts = np.array([[x0, 0.0], [-10.0, 0.0], [x1, 0.0]])
    return pts, np.array([0, 3], np.int64)


# a cut with two carriageways on its floor (5.4 m, rims 11.3 and 12.2 m): the span found over the first one alone
CUT = ([-80.0, -30.0, -24.0, -20.0, 28.0, 32.0, 36.0, 60.0], [11.8, 11.3, 10.5, 5.4, 5.4, 7.6, 12.2, 12.2])


class RimToRimTest(unittest.TestCase):
    def spans(self, ground, sp, line=None, kept=(11.6,)):
        # kept: x of the carriageways kept as tunnels (lines south to north), after the street in `every`
        pts, starts = line or street()
        allp = np.concatenate([pts] + [np.array([[x, -100.0], [x, 100.0]]) for x in kept])
        alls = np.concatenate([starts, len(pts) + 2 * np.arange(1, len(kept) + 1)]).astype(np.int64)
        tubes = np.array([False] + [True] * len(kept))
        return gradesep._rim_to_rim(md_of(*ground), FRAME, pts, starts, sp, (allp, alls), tubes)

    def test_span_goes_on_over_the_kept_carriageway_to_the_rim(self):
        # (arcs from the line's start at x -80: the span x -19..+11.5 ended on the floor, at the second carriageway)
        (ln, a, b, how), = self.spans(CUT, [(0, 61.0, 91.5, 1)])
        self.assertEqual((ln, a, how), (0, 61.0, 1), "the end with no kept tunnel past it stays")
        x1 = b - 80.0
        self.assertGreaterEqual(float(np.interp(x1, *CUT)), 5.4 + gradesep.SEP_M, f"the end on the rim: {x1}")
        self.assertTrue(34.0 <= x1 <= 40.0, f"at the rim, not past it: {x1}")
        # carriageways kept either side: both ends, rim to rim
        (_, a, b, _), = self.spans(CUT, [(0, 71.0, 85.0, 1)], kept=(-14.0, 11.6))
        self.assertTrue(-32.0 <= a - 80.0 <= -24.0 and 34.0 <= b - 80.0 <= 40.0, f"{a - 80.0} {b - 80.0}")

    def test_no_kept_tunnel_before_the_rim_no_change(self):
        self.assertEqual(self.spans(CUT, [(0, 61.0, 91.5, 1)], kept=()), [(0, 61.0, 91.5, 1)])
        self.assertEqual(self.spans(CUT, [(0, 61.0, 91.5, 1)], kept=(50.0, -50.0)), [(0, 61.0, 91.5, 1)])

    def test_ends_on_the_rims_or_the_wall_stay(self):
        sp = [(0, 50.0, 116.0, 1)]
        self.assertEqual(self.spans(CUT, sp), [(0, 50.0, 116.0, 1)])
        # x 33: on the wall, over SIDE_M above the floor, a kept tunnel right by it
        self.assertEqual(self.spans(CUT, [(0, 61.0, 113.0, 1)], kept=(32.0,)), [(0, 61.0, 113.0, 1)])

    def test_no_rim_no_change(self):
        # an underpass under an embankment: the street's ground is flat either side
        flat = ([-80.0, 60.0], [20.0, 20.5])
        self.assertEqual(self.spans(flat, [(0, 61.0, 91.5, 1)]), [(0, 61.0, 91.5, 1)])
        # a rim one side only: that end alone moves
        one = ([-80.0, -30.0, -20.0, 60.0], [11.3, 11.3, 5.4, 5.4])
        (_, a, b, _), = self.spans(one, [(0, 61.0, 91.5, 1)], kept=(-22.0, 11.6))
        self.assertLess(a, 61.0)
        self.assertEqual(b, 91.5)

    def test_hillside_still_climbing_is_no_rim(self):
        hill = ([-80.0, -20.0, 12.0, 60.0], [5.4, 5.4, 5.4, 29.4])      # 50 % on and on past the span's end
        self.assertEqual(self.spans(hill, [(0, 61.0, 91.5, 1)]), [(0, 61.0, 91.5, 1)])

    def test_rim_past_the_reach_or_the_line_is_no_rim(self):
        far = ([-80.0, 11.5, 11.5 + gradesep.RIM_REACH_M + 6.0, 200.0], [5.4, 5.4, 5.4, 60.0])
        self.assertEqual(self.spans(far, [(0, 61.0, 91.5, 1)])[0][2], 91.5)
        self.assertEqual(self.spans(CUT, [(0, 61.0, 91.5, 1)], street(x1=30.0))[0][2], 91.5)

    def test_other_spans_and_missing_heights_stay(self):
        self.assertEqual(self.spans(CUT, [(0, 61.0, 91.5, 2)]), [(0, 61.0, 91.5, 2)])
        nan = (CUT[0], [np.nan] * len(CUT[0]))
        self.assertEqual(self.spans(nan, [(0, 61.0, 91.5, 1)]), [(0, 61.0, 91.5, 1)])

    def test_version(self):
        self.assertGreaterEqual(gradesep.VERSION, 5)
        self.assertTrue(gradesep.RIMS)


class InferredDeckTest(unittest.TestCase):
    S = np.arange(0.0, 30.1, 2.0)
    XY = np.c_[S, np.zeros_like(S)]
    CROSS = [(0, 15.0, 5.4)]

    @staticmethod
    def ground(q):
        # a rim at 11.3 m, the cut's floor at 5.4 m, the deck's far end on the floor
        return np.interp(q[:, 0], [0, 4, 8, 25, 30], [11.3, 10.5, 5.4, 5.4, 6.2])

    def at(self, z):
        return float(np.interp(15.0, self.S, z))

    def test_never_lower_over_a_crossing_than_the_envelope(self):
        if roads.bridge_profile_mode() != "curve":
            self.skipTest("the curve mode's rule")
        curve = roads.deck_profile([self.XY], self.ground, self.CROSS)[0]
        env = roads.deck_profile_once([self.XY], self.ground, self.CROSS, curve=False)[0]
        got = roads.deck_profile([self.XY], self.ground, self.CROSS, inferred=True)[0]
        self.assertLess(self.at(curve), self.at(env) - 0.5, "the case: the free curve dives under the envelope")
        self.assertGreaterEqual(self.at(got), self.at(env) - roads.INFERRED_OVER_M)
        self.assertTrue(roads._lower_over([self.XY], [curve], [env], self.CROSS))
        self.assertFalse(roads._lower_over([self.XY], [env], [env], self.CROSS))

    def test_a_mapped_deck_and_a_higher_curve_stay(self):
        curve = roads.deck_profile([self.XY], self.ground, self.CROSS)
        with mock.patch.object(roads, "_lower_over", return_value=False):
            got = roads.deck_profile([self.XY], self.ground, self.CROSS, inferred=True)
        np.testing.assert_array_equal(got[0], curve[0])
        # nothing crossed: nothing asked
        np.testing.assert_array_equal(roads.deck_profile([self.XY], self.ground, inferred=True)[0],
                                      roads.deck_profile([self.XY], self.ground)[0])


if __name__ == "__main__":
    unittest.main()
