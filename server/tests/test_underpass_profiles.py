"""Underpass troughs follow connected roads and preserve crossing allowances."""
import math
import os
import sys
from unittest import TestCase

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import grading


def line(start, end, spacing=2.0):
    start, end = np.asarray(start, float), np.asarray(end, float)
    length = float(np.linalg.norm(end - start))
    return np.linspace(start, end, int(np.ceil(length / spacing)) + 1)


class UnderpassProfilesTest(TestCase):
    def test_two_crossings_keep_targets_measured_from_original_profile(self):
        xy = line((-600, 0), (600, 0))
        original = 100.0 + 0.01 * xy[:, 0]
        source_x, depths = (-24.0, 24.0), (4.0, 5.0)
        requirements = [(0, x + 600.0, depth) for x, depth in zip(source_x, depths)]
        before = list(requirements)
        offset, = grading.underpass_offsets([xy], requirements)
        lowered = original + offset
        for x, depth in zip(source_x, depths):
            target = float(np.interp(x, xy[:, 0], original)) - depth
            self.assertLessEqual(float(np.interp(x, xy[:, 0], lowered)), target + 1e-9)
        self.assertEqual(requirements, before)
        self.assertTrue(np.all(offset <= 0.0))
        self.assertLessEqual(float(-offset.min()), grading.UNDER_MAX_DROP_M)

    def test_overlapping_troughs_do_not_add_their_full_depths(self):
        xy = line((-600, 0), (600, 0))
        first, = grading.underpass_offsets([xy], [(0, 576.0, 4.0)])
        second, = grading.underpass_offsets([xy], [(0, 624.0, 5.0)])
        combined, = grading.underpass_offsets([xy], [(0, 576.0, 4.0), (0, 624.0, 5.0)])
        both = (first < -0.1) & (second < -0.1)
        self.assertTrue(both.any())
        self.assertTrue(np.all(combined <= np.minimum(first, second) + 1e-9))
        self.assertTrue(np.all(combined[both] > first[both] + second[both] + 1e-6))

    def test_joined_roads_share_lowering_across_junction_footprint(self):
        # A short crossing part continues into ramps; one ramp branches at its
        # start. The trough must extend through that node instead of ending there.
        lines = [line((0, 0), (150, 0)), line((-450, 0), (0, 0)),
                 line((0, 0), (0, 450)), line((150, 0), (600, 0))]
        offsets = grading.underpass_offsets(lines, [(0, 80.0, 4.0)])
        self.assertLess(offsets[0][0], -0.1)
        self.assertAlmostEqual(offsets[0][0], offsets[1][-1], places=9)
        self.assertAlmostEqual(offsets[0][0], offsets[2][0], places=9)
        self.assertAlmostEqual(offsets[0][-1], offsets[3][0], places=9)
        # Equal lowering across the shared footprint prevents terrain grading
        # from blending incident roads with opposing artificial ramp slopes.
        for i, distance in ((0, lines[0][:, 0]), (1, -lines[1][:, 0]),
                            (2, lines[2][:, 1])):
            np.testing.assert_allclose(offsets[i][distance <= 12.0], offsets[0][0])

    def test_nearby_disconnected_road_is_untouched(self):
        connected = line((-600, 0), (600, 0))
        nearby = connected + [0.0, 5.0]
        offsets = grading.underpass_offsets([connected, nearby], [(0, 600.0, 5.0)])
        self.assertLess(float(offsets[0].min()), -4.9)
        np.testing.assert_array_equal(offsets[1], np.zeros(len(nearby)))

    def test_road_through_the_junction_follows_the_lowered_one(self):
        """A driveway whose middle passes the junction of two lowered roads (Hospental, 46.62053 8.57108: it stood 1.8 m
        over their lanes) comes down to them; one held (a motorway) does not, and the lowered roads' dip is the same."""
        lines = [line((-300, 0), (0, 0)), line((0, 0), (300, 0)), line((1, -150), (1, 150))]
        reqs = [(0, 290.0, 4.0)]
        got = grading.underpass_offsets(lines, reqs)
        held = grading.underpass_offsets(lines, reqs, None, [False, False, True])
        for a, b in zip(got[:2], held[:2]):
            np.testing.assert_array_equal(a, b)
        np.testing.assert_array_equal(held[2], np.zeros(len(lines[2])))
        y = lines[2][:, 1]
        self.assertAlmostEqual(float(got[2][np.argmin(np.abs(y))]), float(got[1][0]), delta=0.05)
        self.assertLess(float(got[1][0]), -3.5)
        self.assertLessEqual(float(np.max(np.abs(np.diff(got[2]) / np.diff(y)))), grading.UNDER_THROUGH_GRADE + 1e-6)
        np.testing.assert_array_equal(got[2][[0, -1]], [0.0, 0.0])

    def test_true_loose_ends_stay_pinned(self):
        xy = line((0, 0), (100, 0))
        offset, = grading.underpass_offsets([xy], [(0, 50.0, 4.0)])
        np.testing.assert_array_equal(offset[[0, -1]], [0.0, 0.0])
        self.assertTrue(np.isfinite(offset).all())
        self.assertTrue(np.all(offset <= 0.0))
        self.assertLess(float(offset.min()), 0.0)

    def test_full_clearance_interval_and_ramp_grade_are_preserved(self):
        xy = line((-600, 0), (600, 0), spacing=1.0)
        offset, = grading.underpass_offsets([xy], [(0, 600.0, 5.0)])
        np.testing.assert_allclose(offset[np.abs(xy[:, 0]) <= grading.UNDER_FLAT_M], -5.0)
        slope = np.diff(offset) / np.diff(xy[:, 0])
        self.assertLessEqual(float(np.abs(slope).max()), grading.UNDER_GRADE)
        self.assertLess(float(np.abs(np.diff(slope)).max()), 0.002)

    def test_without_clearance_requirements_roads_are_unchanged(self):
        lines = [line((0, 0), (100, 0)), line((100, 0), (200, 100))]
        offsets = grading.underpass_offsets(lines, [])
        for xy, offset in zip(lines, offsets):
            np.testing.assert_array_equal(offset, np.zeros(len(xy)))


class CoveredTest(TestCase):
    """earthfast.lines_covered: a bridge piece lying along a longer one of its group (a deck clipped at one cell's box
    beside the whole deck from the next: grading._lower_underpasses drops it before joining chains, #1020)."""

    def test_a_clipped_copy_is_covered_and_nothing_else(self):
        import fast
        fast.require(175, "lines_covered")
        lines = [[(0.0, 0.0), (0.0, 38.0)],              # the whole deck
                 [(0.1, 38.0), (0.1, 12.0)],             # its copy clipped at a cell's box, the other way round
                 [(10.0, 0.0), (10.0, 30.0)],            # the other carriageway's deck
                 [(0.0, 5.0), (0.0, 20.0)],              # a railway's deck along it: another group
                 [(0.0, 30.0), (0.0, 50.0)]]             # going on past its end: not along it
        xy = np.array([p for ln in lines for p in ln], np.float64)
        starts = np.r_[0, np.cumsum([len(ln) for ln in lines])].astype(np.int64)
        got = fast._ef.lines_covered(xy, starts, np.array([0, 0, 0, 1, 0], np.int64), 0.75)
        self.assertEqual(got.tolist(), [False, True, False, False, False])

    def test_two_equal_copies_keep_one(self):
        import fast
        xy = np.array([(0.0, 0.0), (0.0, 20.0), (0.0, 0.0), (0.0, 20.0)], np.float64)
        got = fast._ef.lines_covered(xy, np.array([0, 2, 4], np.int64), np.zeros(2, np.int64), 0.75)
        self.assertEqual(got.tolist(), [False, True])


class LoweredUnderDecksTest(TestCase):
    """_Planner._lower_underpasses whole, on level ground: a road along x under a 60 m bridge along y. Its records of the
    ground roads are read in every switch's branch (three of them read an entry the record no longer had, the review of
    PR 2161: with that switch on, the cell's roads stayed as high as they were under their bridges)."""

    def _lowered(self, cls, deck_z=None, across=None, pins=None, **switches):
        """The road's (x, z), or with across = (class, link) those of a road along y through a junction at x = 32."""
        import contextlib
        from types import SimpleNamespace
        from unittest import mock
        import geodesy
        import roads
        road, deck = line((-400, 0), (400, 0), 4.0), line((0, -30), (0, 30), 4.0)
        how = grading.road_smoothing(roads.Spec(11.0, "paved", False, cls, True))
        cell = {"bridges": [deck], "bridge_half": [6.0], "bridge_cls": ["primary"], "ground": [(road, 6.0, cls)],
                "ground_ids": [("r", 0, how)], "ground_box": np.array([[-400.0, 0.0, 400.0, 0.0]])}
        side = line((32, -300), (32, 300), 4.0)
        if across is not None:
            cell["ground"].append((side, 6.0, across[0]))
            cell["ground_ids"].append(("s", 0, how))
            cell["ground_box"] = np.array([[-400.0, 0.0, 400.0, 0.0], [32.0, -300.0, 32.0, 300.0]])
            cell["ground_link"] = [False, across[1]]
        cell.update(pins or {})
        empty = {"bridges": [], "ground": [], "ground_ids": [], "ground_box": np.zeros((0, 4))}
        key = grading.mapcells.cell_of(40.0, -75.0)
        g = grading._Planner(geodesy.EnuFrame(40.0, -75.0), SimpleNamespace(dem=None),
                             lambda la, lo: np.full(np.shape(la), 20.0))
        plans = [("r", grading.Plan(road, np.full(len(road), 20.0), 6.0))]
        if across is not None:
            plans.append(("s", grading.Plan(side, np.full(len(side), 20.0), 6.0)))
        cw = None if deck_z is None else (lambda b, pts, fid=None: np.full(len(pts), deck_z) if b is deck else None)
        with contextlib.ExitStack() as on:
            for name, fn in {"_clip_box": lambda k, pad=0.0: (-400.0, -400.0, 400.0, 400.0),
                             "_cell_enu": lambda k: cell if k == key else empty, "_coarse": lambda k: False,
                             "_end_raised": lambda xy: 0.0, "_end_filled": lambda b, at: 20.0,
                             "_measured_corridor": lambda b, c: None, "_xsolve": lambda b: None,
                             "_cw_z_at": cw or (lambda b, pts, fid=None: None)}.items():
                on.enter_context(mock.patch.object(g, name, fn))
            for name, v in switches.items():
                on.enter_context(mock.patch.object(roads if name == "LEVEL_SPACING" else grading, name, v))
            g._lower_underpasses(key, plans)
        if across is not None:
            return side[:, 1], np.asarray(plans[1][1].z)
        return road[:, 0], np.asarray(plans[0][1].z)

    def test_the_road_goes_down_under_the_bridge_with_every_switch(self):
        x, z = self._lowered("motorway")
        self.assertLess(z[np.abs(x) < 5.0].max(), 16.0)
        self.assertEqual(z[0], 20.0)
        _x, own = self._lowered("motorway", LEVEL_SPACING=True)     # (its class's own clearance)
        self.assertLess(own[np.abs(x) < 5.0].max(), 16.0)
        _x, fast = self._lowered("motorway", UNDER_SPEED=True)      # (a fast road: a longer, gentler dip as deep)
        self.assertAlmostEqual(float(fast.min()), float(z.min()), places=3)
        self.assertLess(np.abs(np.diff(fast)).max(), np.abs(np.diff(z)).max())
        _x, street = self._lowered("primary", UNDER_SPEED=True)     # (any other road: as without)
        np.testing.assert_array_equal(street, self._lowered("primary")[1])

    def test_a_road_forking_off_on_the_ramp_keeps_the_others_height_beside_it(self):
        # (a 3 m dip on a street joined at both ends, so on its long ramps; a lane leaves it 60 m on at 8.5 degrees)
        street = np.array([[0.0, 0.0], [500.0, 0.0], [560.0, 0.0], [1000.0, 0.0]])
        joined = [np.array([[x, 0.0], [x, y]]) for x in (0.0, 1000.0) for y in (300.0, -300.0)]
        lane = np.array([[560.0, 0.0], [720.0, 24.0]])
        d = np.arange(0.0, 60.0, 4.0)
        along = np.stack([560.0 + d * 160.0 / math.hypot(160.0, 24.0), d * 24.0 / math.hypot(160.0, 24.0)], 1)
        z, road = grading.underpass_offsets([street, *joined, lane], [(0, 500.0, 3.0)],
                                            [(5, along), (0, np.stack([along[:, 0], np.zeros(len(d))], 1))])
        self.assertLess(road[0], -1.5)
        self.assertGreater(road[-1], road[0] + 0.5)
        np.testing.assert_allclose(z, road, atol=0.05)

    def test_a_slip_road_through_the_dip_follows_it_and_a_motorway_does_not(self):
        x, z = self._lowered("primary")
        dip = float(np.interp(32.0, x, z))
        self.assertLess(dip, 18.0)
        for across in (("residential", False), ("motorway", True)):
            y, s = self._lowered("primary", across=across)
            self.assertAlmostEqual(float(np.interp(0.0, y, s)), dip, delta=0.05, msg=str(across))
            self.assertEqual((s[0], s[-1]), (20.0, 20.0))
        for held in ("motorway", "trunk"):
            np.testing.assert_array_equal(self._lowered("primary", across=(held, False))[1], 20.0)

    def test_a_street_through_the_dip_keeps_its_height_at_its_own_bridge_or_tunnel(self):
        across = ("residential", False)
        y, free = self._lowered("primary", across=across)
        for name in ("ends", "mouths"):
            _y, z = self._lowered("primary", across=across, pins={name: np.array([[32.0, 24.0]])})
            self.assertLess(free[y == 24.0][0], 19.0)
            self.assertEqual(z[y == 24.0][0], 20.0, name)
            np.testing.assert_array_equal(z[y <= 4.0], free[y <= 4.0], err_msg="on the lowered road and before it")
            # (level 6 m past the road, then evenly up to the bridge)
            self.assertLessEqual(np.abs(np.diff(z)).max() / 4.0, (20.0 - z.min()) / (24.0 - 6.0) + 1e-9)

    def test_under_a_carriageways_deck(self):
        """(CW_ON, BNE_INTERCHANGE) A street goes down under a deck solved at 23 m; a motorway there is solved with it."""
        x, z = self._lowered("primary", deck_z=23.0, CW_ON=True)
        self.assertLess(z[np.abs(x) < 5.0].max(), 19.0)
        _x, z = self._lowered("motorway", deck_z=23.0, CW_ON=True)
        np.testing.assert_array_equal(z, 20.0)
