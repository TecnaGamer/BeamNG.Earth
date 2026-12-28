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
    def spans(self, ground, sp, line=None, kept=(11.6,), streets=None, kept_half=0.0):
        # kept: x of the carriageways kept as tunnels (lines south to north), after the street in `every`;
        # streets: (x, half width) of other streets on the ground (south to north), after the street in the lines
        pts, starts = line or street()
        allp = np.concatenate([pts] + [np.array([[x, -100.0], [x, 100.0]]) for x in kept])
        alls = np.concatenate([starts, len(pts) + 2 * np.arange(1, len(kept) + 1)]).astype(np.int64)
        tubes = np.array([False] + [True] * len(kept))
        if streets is None:
            return gradesep._rim_to_rim(md_of(*ground), FRAME, pts, starts, sp, (allp, alls), tubes)
        n = len(pts)
        pts = np.concatenate([pts] + [np.array([[x, -100.0], [x, 100.0]]) for x, _ in streets])
        starts = np.concatenate([starts, n + 2 * np.arange(1, len(streets) + 1)]).astype(np.int64)
        halves = np.array([3.1] + [h for _, h in streets])
        every = (allp, alls, None, np.array([3.1] + [kept_half] * len(kept)))
        return gradesep._rim_to_rim(md_of(*ground), FRAME, pts, starts, sp, every, tubes,
                                    (np.zeros(len(halves), np.int64), halves, np.arange(len(halves))))

    def test_end_stops_short_of_a_street_on_the_rim(self):
        # the rim's first level ground (x 37.5) lies in a street along the rim (x 40, 3 m either side): the end stays
        # RIM_CLEAR_M off its carriageway, on the wall
        (_, a, b, _), = self.spans(CUT, [(0, 61.0, 91.5, 1)], streets=((40.0, 3.0),))
        self.assertEqual(a, 61.0)
        self.assertAlmostEqual(b - 80.0, 40.0 - 3.0 - gradesep.RIM_CLEAR_M, places=6)
        self.assertGreaterEqual(float(np.interp(b - 80.0, *CUT)), 5.4 + gradesep.SIDE_M)
        # a street far past the rim, and none: to the rim
        for streets in (((60.0, 3.0),), ()):
            (_, a, b, _), = self.spans(CUT, [(0, 61.0, 91.5, 1)], streets=streets)
            self.assertTrue(34.0 <= b - 80.0 <= 40.0, f"{streets}: {b - 80.0}")
        # a wide one on the rim (x 36, 8 m) reaches down to the floor: no end off the floor before it, no change
        self.assertEqual(self.spans(CUT, [(0, 61.0, 91.5, 1)], streets=((36.0, 8.0),)), [(0, 61.0, 91.5, 1)])
        # a street on the cut's floor (x 22, 2 m): the span goes over it, to the rim
        (_, _, b, _), = self.spans(CUT, [(0, 61.0, 91.5, 1)], streets=((22.0, 2.0),))
        self.assertTrue(34.0 <= b - 80.0 <= 40.0, f"{b - 80.0}")

    def among(self, others, x1=60.0, kept=((11.6, 9),), own_tunnel=None, sp=(0, 61.0, 91.5, 1), ground=CUT):
        # the street x -80..x1 (group 0) among other ground lines [(points, half width)], each a feature of its own;
        # kept: (x, group) of the kept tunnels; own_tunnel: the points of one of the street's own feature
        pts, starts = street(x1=x1)
        lines = [np.asarray(p, np.float64) for p, _ in others]
        tun = [np.array([[x, -100.0], [x, 100.0]]) for x, _ in kept]
        feat = [g for _, g in kept]
        if own_tunnel is not None:
            tun, feat = tun + [np.asarray(own_tunnel, np.float64)], feat + [0]

        def pack(ls):
            return np.concatenate(ls), np.r_[0, np.cumsum([len(v) for v in ls])].astype(np.int64)
        halves = np.array([3.1] + [h for _, h in others])
        groups = np.r_[0, 100 + np.arange(len(others))].astype(np.int64)
        allp, alls = pack([pts] + tun)
        every = (allp, alls, None, np.array([3.1] * (1 + len(tun))), np.array([0] + feat, np.int64))
        pts, starts = pack([pts] + lines)
        (row,) = gradesep._rim_to_rim(md_of(*ground), FRAME, pts, starts, [sp], every,
                                      np.array([False] + [True] * len(tun)),
                                      (np.zeros(len(halves), np.int64), halves, groups))
        return row

    def test_an_open_road_on_the_floor_left_before_the_rim(self):
        # the west end (x -10) stays on the floor, 14 m from its rim (the ground is off the floor from x -21.6):
        # it does so only while no open road is on that floor
        sp = (0, 70.0, 91.5, 1)
        slip = [[-15.0, -90.0], [-15.0, 90.0]]
        stay = self.among([], sp=sp)
        self.assertEqual((stay[1], round(stay[2] - 80.0, 6)), (70.0, 37.5))
        self.assertEqual(self.among([(slip, 3.0)], sp=sp), sp, "a slip road crossing the strip")
        arms = [([[-15.0, 0.0], [-15.0, 90.0]], 3.0), ([[-15.0, -90.0], [-15.0, 0.0]], 3.0)]
        self.assertEqual(self.among(arms, sp=sp), sp, "the same one split at the street")
        # past the strip (x -40, on the rim), under the span (x 0) or short of the street: no matter
        for other in ([[-40.0, -90.0], [-40.0, 90.0]], [[0.0, -90.0], [0.0, 90.0]], [[-15.0, 8.0], [-15.0, 90.0]]):
            self.assertEqual(self.among([(other, 3.0)], sp=sp), stay, f"{other}")
        # off the floor, up the wall (x -23: 9.2 m over 5.4)
        self.assertEqual(self.among([([[-23.0, -90.0], [-23.0, 90.0]], 3.0)], sp=sp), stay)
        # ... the same at the other end, the street drawn the other way: the cut mirrored
        gx, gz = [-x for x in CUT[0]][::-1], CUT[1][::-1]
        ground = ([*gx, 100.0], [*gz, gz[-1]])
        sp = (0, 68.5, 90.0, 1)
        stay = self.among([], sp=sp, ground=ground, kept=((-11.6, 9),))
        self.assertEqual(stay[2], 90.0)
        self.assertLess(stay[1], 68.5)
        self.assertEqual(self.among([([[15.0, -90.0], [15.0, 90.0]], 3.0)], sp=sp, ground=ground,
                                    kept=((-11.6, 9),)), sp)

    def test_the_streets_own_next_way_is_no_road_on_the_rim(self):
        # the street's way ends on the rim (x 40) and goes on as another feature: to the rim (37.5), as if it were one way
        rim = self.among([])[2]
        self.assertAlmostEqual(rim - 80.0, 37.5, places=6)
        on = [[40.0, 0.0], [70.0, 1.0], [100.0, 0.0]]
        self.assertEqual(self.among([(on, 3.1)], x1=40.0)[2], rim)
        self.assertEqual(self.among([(on[::-1], 3.1)], x1=40.0)[2], rim, "drawn the other way round")
        # ... a next way 1 m long, then a wide one: both are the street
        two = [([[40.0, 0.0], [41.0, 0.0]], 3.1), ([[41.0, 0.0], [100.0, 0.0]], 6.0)]
        self.assertEqual(self.among(two, x1=40.0)[2], rim)
        self.assertEqual(self.among(two[::-1], x1=40.0)[2], rim, "the lines' order")
        # ... on into a tunnel of the street's own feature
        self.assertEqual(self.among([], x1=40.0, own_tunnel=[[40.0, 0.0], [100.0, 0.0]])[2], rim)

    def test_a_cross_street_split_at_the_joint_is_one(self):
        # a cross street (3 m either side) of two ways ending at the joint (x 40), the street going on past it: the end
        # stays RIM_CLEAR_M off its carriageway
        on = ([[40.0, 0.0], [100.0, 0.0]], 3.1)
        arms = [([[40.0, 0.0], [40.0, 90.0]], 3.0), ([[40.0, -90.0], [40.0, 0.0]], 3.0)]
        for others in (arms + [on], [on] + arms, arms):
            self.assertAlmostEqual(self.among(others, x1=40.0)[2] - 80.0, 40.0 - 3.0 - gradesep.RIM_CLEAR_M, places=6)

    def test_end_partway_up_the_wall_does_not_move(self):
        # a service road along the rim, 6 m either side (x 40): the end short of it (x 33) is off the floor (8.8 m over
        # 5.4) but 3.4 m under the rim, on the cut's wall: nothing moves
        self.assertEqual(self.spans(CUT, [(0, 61.0, 91.5, 1)], streets=((40.0, 6.0),)), [(0, 61.0, 91.5, 1)])

    def test_kept_tunnel_on_the_rim_is_a_street_one_on_the_floor_is_not(self):
        # a kept tunnel is drawn on the ground: on the rim (x 42, 5 m either side) the end stops short of it
        (_, _, b, _), = self.spans(CUT, [(0, 61.0, 91.5, 1)], kept=(11.6, 42.0), streets=(), kept_half=5.0)
        self.assertAlmostEqual(b - 80.0, 42.0 - 5.0 - gradesep.RIM_CLEAR_M, places=6)
        self.assertGreaterEqual(float(np.interp(b - 80.0, *CUT)), 5.4 + gradesep.SIDE_M)
        # on the floor (x 22, 2 m), past the old end: the span goes over it, to the rim
        (_, _, b, _), = self.spans(CUT, [(0, 61.0, 91.5, 1)], kept=(11.6, 22.0), streets=(), kept_half=2.0)
        self.assertTrue(34.0 <= b - 80.0 <= 40.0, f"{b - 80.0}")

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
        # a rim one side only, the floor going on past the other end: a road in the cut, nothing moves
        one = ([-80.0, -30.0, -20.0, 60.0], [11.3, 11.3, 5.4, 5.4])
        self.assertEqual(self.spans(one, [(0, 61.0, 91.5, 1)], kept=(-22.0, 11.6)), [(0, 61.0, 91.5, 1)])
        # ... the other end on that side's wall (not on the floor): the end on the floor moves to its rim
        wall = ([-80.0, -30.0, -20.0, 28.0, 36.0, 60.0], [11.3, 11.3, 5.4, 5.4, 12.2, 12.2])
        (_, a, b, _), = self.spans(wall, [(0, 55.0, 91.5, 1)])
        self.assertEqual(a, 55.0)
        self.assertTrue(34.0 <= b - 80.0 <= 40.0, f"{b - 80.0}")

    def test_a_road_along_the_floor_stays(self):
        # (Porte Maillot: 139 m along a trench's floor, over a tube 1 m lower, then the trench's 8 m wall with a kept tunnel)
        gx, gz = [-80.0, 8.0, 14.0, 17.0, 20.0, 60.0], [34.3, 34.3, 33.2, 33.7, 41.3, 41.3]
        self.assertEqual(self.spans((gx, gz), [(0, 78.0, 96.0, 1)], kept=(18.0,)), [(0, 78.0, 96.0, 1)])
        # ... as it is: a rim 33 m before the span, the floor between (the deck would climb from the floor to the far rim)
        gx, gz = [-80.0, -37.0, -31.0, 8.0, 14.0, 17.0, 20.0, 60.0], [39.5, 39.5, 34.2, 34.3, 33.2, 33.7, 41.3, 41.3]
        self.assertEqual(self.spans((gx, gz), [(0, 78.0, 96.0, 1)], kept=(18.0,)), [(0, 78.0, 96.0, 1)])
        # with a kept tunnel that side too both ends go to their rims
        (_, a, b, _), = self.spans((gx, gz), [(0, 78.0, 96.0, 1)], kept=(-6.0, 18.0))
        self.assertTrue(a - 80.0 <= -31.0 and b - 80.0 >= 19.0, f"{a - 80.0} {b - 80.0}")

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
        self.assertGreaterEqual(gradesep.VERSION, 6)
        self.assertTrue(gradesep.RIMS)


class SwitchKeyTest(unittest.TestCase):
    """BNE_GRADESEP_RIMS changes the spans (the cell facts, the plans, the tiles): it is a build switch in every key
    the BNE_* switches enter, the plans' and facts' (revisit.plans_switches_key) included."""
    NAME = "BNE_GRADESEP_RIMS"

    def keys(self, value):
        import revisit
        env = {k: v for k, v in os.environ.items() if k != self.NAME}
        if value is not None:
            env[self.NAME] = value
        with mock.patch.dict(os.environ, env, clear=True):
            revisit._switches.clear()
            try:
                return revisit.switches_key(), revisit.plans_switches_key()
            finally:
                revisit._switches.clear()

    def test_the_switch_is_in_the_switch_keys_of_the_plans_too(self):
        import revisit
        self.assertTrue(revisit.keyed_env(self.NAME))
        for exempt in ("NOT_SWITCHES", "PLAN_NEUTRAL", "ON_ONLY", "UNKEYED_VALUES", "KEYED_ONLY_OFF"):
            self.assertNotIn(self.NAME, getattr(revisit, exempt), exempt)
        unset, off = self.keys(None), self.keys("off")
        self.assertNotEqual(unset[0], off[0], "switches_key (code_key's switches)")
        self.assertNotEqual(unset[1], off[1], "plans_switches_key: the plans' and cell facts' keys, archives, packs")
        self.assertEqual(self.keys("off"), off)

    def test_the_module_reads_that_name(self):
        with open(gradesep.__file__, encoding="utf-8") as f:
            self.assertIn('RIMS = os.environ.get("BNE_GRADESEP_RIMS", "on") != "off"', f.read())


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
        # a curve that leaves a van's height under its girders is kept, lower than the envelope or not
        self.assertFalse(roads._lower_over([self.XY], [curve], [env], [(0, 15.0, self.at(curve) - 2.2 - 3.01)]))
        self.assertTrue(roads._lower_over([self.XY], [curve], [env], [(0, 15.0, self.at(curve) - 2.2 - 2.9)]))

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
