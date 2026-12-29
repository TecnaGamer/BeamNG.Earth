"""railways._carry_bridge_ends (BNE_RAIL_END_CLEAR, earthfast rail_bridge_ends): a rail bridge whose mapped line
ends over the motorway it spans carried on over it, not a wall of embankment across the lanes (the Norfolk Southern
line over I-75 / I-85 at 17th Street, Atlanta, the user's reports 2026-11-20 and 2026-12-02)."""
import importlib
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fast  # noqa: E402
import bakepack  # noqa: E402
import railways  # noqa: E402
import revisit  # noqa: E402

HAVE = fast.AVAILABLE and hasattr(fast._ef, "rail_bridge_ends")


def _line(a, b, step=railways.STEP_M):
    a, b = np.asarray(a, float), np.asarray(b, float)
    n = int(round(np.hypot(*(b - a)) / step))
    return a + (b - a) * np.linspace(0, 1, n + 1)[:, None]


ROAD = [(np.array([[-200.0, 0.0], [200.0, 0.0]]), 7.0 + railways.END_CLEAR_SIDE_M)]


@unittest.skipUnless(HAVE, "earthfast without rail_bridge_ends")
class CarryBridgeEndsTest(unittest.TestCase):
    """A motorway along y = 0 (half width 7 m); a track crossing it diagonally, its bridge ending inside its lanes."""

    def run_rule(self, rails, roads_=None):
        with mock.patch.object(railways, "_spanned_roads", lambda frame, cells, boxes: ROAD if roads_ is None
                               else roads_):
            return railways._carry_bridge_ends(rails, SimpleNamespace(), [])

    def test_bridge_carried_past_the_motorway(self):
        bridge = _line((-40.0, -40.0), (6.0, 6.0))        # (ends 6 m off the road's line: inside its lanes)
        ground = _line((6.0, 6.0), (60.0, 60.0))
        got = self.run_rule([("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", ground)])
        self.assertEqual([k for _f, _c, k, _xy in got], ["bridge", "bridge", "ground"])
        self.assertEqual([f for f, _c, _k, _xy in got], ["a", "b", "b"])
        added = got[1][3]
        np.testing.assert_array_equal(added[0], ground[0])     # (from the bridge's end ...)
        clear = 7.0 + railways.END_CLEAR_SIDE_M + railways.FOOT_MAX_M + railways.STEP_M
        self.assertGreater(abs(added[-1, 1]), clear - railways.STEP_M)   # (... until the embankment clears the road)
        self.assertLessEqual(abs(added[-2, 1]), clear)
        np.testing.assert_array_equal(got[2][3][0], added[-1])
        self.assertEqual(len(added) + len(got[2][3]) - 1, len(ground))  # (the lattice kept)

    def test_a_bridge_ending_in_the_near_half_of_a_single_carriageway(self):
        """The bridge stops in the near lanes, short of the road's line: its ground part crosses the line (the review
        of #1556). A ground part that stops short of the line too, or no ground part, is no crossing."""
        bridge = _line((-40.0, -40.0), (-4.0, -4.0))
        ground = _line((-4.0, -4.0), (60.0, 60.0))
        got = self.run_rule([("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", ground)])
        self.assertEqual([k for _f, _c, k, _xy in got], ["bridge", "bridge", "ground"])
        clear = 7.0 + railways.END_CLEAR_SIDE_M + railways.FOOT_MAX_M + railways.STEP_M
        self.assertGreater(got[1][3][-1, 1], clear - railways.STEP_M)
        short = _line((-4.0, -4.0), (-1.0, -1.0), step=1.0)
        rails = [("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", short)]
        self.assertEqual(self.run_rule(rails), rails)
        # (split short of the line, the next ground part over it: the walk goes on into it)
        rest = _line((-1.0, -1.0), (60.0, 60.0))
        got = self.run_rule([*rails, ("c", "standard_gauge", "ground", rest)])
        self.assertEqual([(f, k) for f, _c, k, _xy in got], [("a", "bridge"), ("b", "bridge"), ("c", "bridge"),
                                                             ("c", "ground")])

    def test_from_the_ground_parts_far_end(self):
        bridge = _line((-40.0, -40.0), (6.0, 6.0))
        ground = _line((60.0, 60.0), (6.0, 6.0))            # (drawn toward the bridge: its last points over the road)
        got = self.run_rule([("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", ground)])
        self.assertEqual([k for _f, _c, k, _xy in got], ["bridge", "ground", "bridge"])
        np.testing.assert_array_equal(got[2][3][-1], ground[-1])

    def test_bridge_ending_clear_of_the_road_unchanged(self):
        bridge = _line((-40.0, -40.0), (30.0, 30.0))
        ground = _line((30.0, 30.0), (60.0, 60.0))
        rails = [("a", "standard_gauge", "bridge", bridge), ("a", "standard_gauge", "ground", ground)]
        self.assertEqual(self.run_rule(rails), rails)

    def test_road_the_bridge_does_not_cross_unchanged(self):
        bridge = _line((-40.0, -60.0), (-10.0, -10.0))    # (ends short of the road: a road beside, not under it)
        ground = _line((-10.0, -10.0), (-10.0, 60.0))
        rails = [("a", "standard_gauge", "bridge", bridge), ("a", "standard_gauge", "ground", ground)]
        self.assertEqual(self.run_rule(rails), rails)

    def test_another_class_unchanged(self):
        bridge = _line((-40.0, -40.0), (6.0, 6.0))
        ground = _line((6.0, 6.0), (60.0, 60.0))
        rails = [("a", "standard_gauge", "bridge", bridge), ("b", "subway", "ground", ground)]
        self.assertEqual(self.run_rule(rails), rails)

    def test_no_motorway_near_unchanged(self):
        bridge = _line((-40.0, -40.0), (6.0, 6.0))
        ground = _line((6.0, 6.0), (60.0, 60.0))
        rails = [("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", ground)]
        self.assertEqual(self.run_rule(rails, []), rails)

    def test_at_most_end_clear_max(self):
        # (a bridge ending inside a very wide carriageway (half width 60 m), its ground part crossing on over it)
        roads_ = [(np.array([[-200.0, 0.0], [200.0, 0.0]]), 60.0)]
        bridge = _line((0.0, -100.0), (0.0, 0.0))
        ground = _line((0.0, 0.0), (0.0, 120.0))
        got = self.run_rule([("a", "standard_gauge", "bridge", bridge), ("a", "standard_gauge", "ground", ground)],
                            roads_)
        self.assertEqual([k for _f, _c, k, _xy in got], ["bridge", "bridge", "ground"])
        self.assertLessEqual(railways._arc(got[1][3])[-1], railways.END_CLEAR_MAX_M + railways.STEP_M + 1e-6)

    def test_a_ground_part_all_over_the_road_is_one_bridge(self):
        bridge = _line((-40.0, -40.0), (2.0, 2.0))          # (over the road's line)
        ground = _line((2.0, 2.0), (8.0, 8.0))              # (short: inside the band, the next bridge on from it)
        bridge2 = _line((8.0, 8.0), (40.0, 40.0))
        got = self.run_rule([("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", ground),
                             ("c", "standard_gauge", "bridge", bridge2)])
        self.assertEqual([(f, k) for f, _c, k, _xy in got], [("a", "bridge"), ("b", "bridge"), ("c", "bridge")])
        np.testing.assert_array_equal(got[1][3], ground)


    def test_a_bridge_ending_in_the_verge_unchanged(self):
        """A bridge ending in the verge (10 m off the road's line, its half width 8: past the lanes and the shoulder):
        as mapped (Perth's line in the Tonkin Highway's median, its bridges over a cross motorway ending 10.7-15.5 m
        off its line, test_drivability's perth_915)."""
        bridge = _line((-40.0, -40.0), (10.0, 10.0))
        ground = _line((10.0, 10.0), (60.0, 60.0))
        rails = [("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", ground)]
        self.assertEqual(self.run_rule(rails), rails)

    def test_a_dual_carriageway_both_cleared(self):
        """A motorway mapped as two one-way carriageways (y = -10 and y = +10, half widths 8): the bridge's line crosses
        the first and its mapped end is over the second's lanes short of its line (the review of the rule)."""
        roads_ = [(np.array([[-200.0, -10.0], [200.0, -10.0]]), 8.0), (np.array([[-200.0, 10.0], [200.0, 10.0]]), 8.0)]
        bridge = _line((-40.0, -40.0), (4.0, 4.0))
        ground = _line((4.0, 4.0), (60.0, 60.0))
        got = self.run_rule([("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", ground)],
                            roads_)
        self.assertEqual([k for _f, _c, k, _xy in got], ["bridge", "bridge", "ground"])
        clear = 10.0 + 8.0 + railways.FOOT_MAX_M + railways.STEP_M
        self.assertGreater(got[1][3][-1, 1], clear - railways.STEP_M)      # (past the second carriageway's band)

    def test_on_into_the_next_ground_part(self):
        """The ground way next to the bridge split short (an abutment's node): the walk goes on into the next."""
        bridge = _line((-40.0, -40.0), (4.0, 4.0))
        short = _line((4.0, 4.0), (8.0, 8.0))
        rest = _line((8.0, 8.0), (60.0, 60.0))
        got = self.run_rule([("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", short),
                             ("c", "standard_gauge", "ground", rest)])
        self.assertEqual([(f, k) for f, _c, k, _xy in got],
                         [("a", "bridge"), ("b", "bridge"), ("c", "bridge"), ("c", "ground")])
        clear = 7.0 + railways.END_CLEAR_SIDE_M + railways.FOOT_MAX_M + railways.STEP_M
        self.assertGreater(abs(got[2][3][-1, 1]), clear - railways.STEP_M)

    def test_a_bridge_ending_clear_of_the_band_unchanged(self):
        """A bridge whose mapped end is past the band (half width + side + foot + step, 16 m here): its embankment
        stays clear of the lanes, as mapped."""
        bridge = _line((-40.0, -40.0), (17.0, 17.0))
        ground = _line((17.0, 17.0), (60.0, 60.0))
        rails = [("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", ground)]
        self.assertEqual(self.run_rule(rails), rails)

    def test_a_line_along_a_motorways_median_unchanged(self):
        """A line in a motorway's median (Perth's along the Tonkin Highway, test_drivability's perth_915), its bridge
        over a cross street ending on the median: the ground part runs along the motorway, not over it."""
        roads_ = [(np.array([[0.0, -200.0], [0.0, 200.0]]), 15.0),      # (the motorway along x = 0, the line on it)
                  (np.array([[-200.0, -30.0], [200.0, -30.0]]), 5.0)]   # (a ramp the bridge crosses)
        bridge = _line((0.5, -60.0), (0.5, -2.0))
        ground = _line((0.5, -2.0), (0.5, 80.0))
        rails = [("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", ground)]
        self.assertEqual(self.run_rule(rails, roads_), rails)

    def test_parts_carries_with_the_switch_on(self):
        bridge = _line((-40.0, -40.0), (6.0, 6.0))
        ground = _line((6.0, 6.0), (60.0, 60.0))
        rails = [("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", ground)]
        with mock.patch.object(railways, "END_CLEAR_ON", True), \
                mock.patch.object(railways, "_spanned_roads", lambda frame, cells, box: ROAD), \
                mock.patch.object(railways, "_drop_stubs", lambda r, links=False: r), \
                mock.patch.object(railways, "level_bridges", lambda f, c, r, n: r), \
                mock.patch.object(fast._ef, "rail_parts_select", lambda *a: list(rails)), \
                mock.patch.object(railways, "_rail_index", lambda f, fr: None):
            got = railways.parts(SimpleNamespace(), [], (0, 0, 1, 1), underpasses=[])
        self.assertEqual([k for _f, _c, k, _xy in got], ["bridge", "bridge", "ground"])


class SwitchTest(unittest.TestCase):
    def test_motorways_only(self):
        self.assertEqual(railways.END_CLEAR_CLASSES, {"motorway", "trunk", "motorway_link", "trunk_link"})

    def test_off_by_default(self):
        try:
            for v, on in ((None, False), ("on", True), ("off", False)):
                env = {k: x for k, x in os.environ.items() if k != "BNE_RAIL_END_CLEAR"}
                if v is not None:
                    env["BNE_RAIL_END_CLEAR"] = v
                with mock.patch.dict(os.environ, env, clear=True):
                    self.assertEqual(importlib.reload(railways).END_CLEAR_ON, on, v)
        finally:
            importlib.reload(railways)

    def test_the_plans_and_the_bake_packs_keyed_by_it(self):
        """The rail beds feed the plans: a pack baked without the rule is refused with it on (the review of #1556)."""
        def keys(env):
            clean = {k: x for k, x in os.environ.items() if k != "BNE_RAIL_END_CLEAR"}
            with mock.patch.dict(os.environ, {**clean, **env}, clear=True), \
                    mock.patch.object(bakepack, "_switches", []), mock.patch.object(revisit, "_switches", []):
                return revisit.plans_switches_key(), bakepack.switches()
        off, on = keys({}), keys({"BNE_RAIL_END_CLEAR": "on"})
        self.assertNotEqual(on[0], off[0])
        self.assertNotEqual(on[1], off[1])

    def test_off_leaves_the_parts_as_mapped(self):
        bridge = _line((-40.0, -40.0), (6.0, 6.0))
        ground = _line((6.0, 6.0), (60.0, 60.0))
        rails = [("a", "standard_gauge", "bridge", bridge), ("b", "standard_gauge", "ground", ground)]
        calls = []
        with mock.patch.object(railways, "END_CLEAR_ON", False), \
                mock.patch.object(railways, "_carry_bridge_ends", lambda *a: calls.append(a) or a[0]), \
                mock.patch.object(fast, "require", lambda *a: None), \
                mock.patch.object(railways, "_drop_stubs", lambda r, links=False: r), \
                mock.patch.object(railways, "level_bridges", lambda f, c, r, n: r), \
                mock.patch.object(railways, "_cut_worn_at_motorways", lambda *a: a[0]), \
                mock.patch.object(fast._ef, "rail_parts_select", lambda *a: list(rails), create=True), \
                mock.patch.object(railways, "_rail_index", lambda f, fr: None):
            got = railways.parts(SimpleNamespace(), [], (0, 0, 1, 1), underpasses=[])
        self.assertEqual(calls, [])
        self.assertEqual(got, rails)


if __name__ == "__main__":
    unittest.main()
