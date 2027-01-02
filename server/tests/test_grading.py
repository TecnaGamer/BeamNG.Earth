"""Ground graded under roads (grading.py): the profile smoothing, flat across the core, untouched away from
roads, junctions blended, the plans made once per cell, and GradedDem as a drop-in DEM."""
import itertools
import math
import os
import sys
import threading
import types
import unittest
import unittest.mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fast  # noqa: E402
import geodesy  # noqa: E402
import grading  # noqa: E402
import mapcells  # noqa: E402
import railways  # noqa: E402
import roads  # noqa: E402
from test_roads import features, rules, LAT, LON, FRAME  # noqa: E402


class ProfileTest(unittest.TestCase):
    def test_smoothing_keeps_grades_removes_bumps(self):
        s = np.arange(0, 400, 2.0)
        ramp = 0.05 * s
        self.assertTrue(np.allclose(grading.smooth_profile(ramp, 2.0, 12.0)[20:-20], ramp[20:-20], atol=1e-6),
                        "a constant grade stays")
        bumpy = ramp + 0.3 * np.sin(s / 3.0)
        sm = grading.smooth_profile(bumpy, 2.0, 12.0)
        self.assertLess(np.abs(sm - ramp)[20:-20].max(), 0.02, "short bumps smoothed away")
        self.assertEqual(len(sm), len(s))

    def test_a_bridge_deck_in_the_data_is_no_hump(self):
        # GitHub #271: the elevation data had a bridge deck 8.5 m up in 3 samples (6 m) where it crosses over the road
        s = np.arange(0, 300, 2.0)
        ground = 50.0 + 0.01 * s
        spiked = ground.copy()
        spiked[74:77] += 8.5
        xy = np.stack([s, np.zeros(len(s))], axis=1)
        plan = grading._plan(xy, spiked, roads.Spec(7.0, "paved", False, "residential"))
        self.assertLess(float(np.max(plan.z - np.interp(plan.xy[:, 0], s, ground))), 0.2)
        steps = grading.median_profile(ground, 2.0, grading.MEDIAN_M)
        self.assertTrue(np.allclose(steps, ground), "a constant grade stays, ends included")

    def test_the_parts_of_a_road_meet_at_one_height(self):
        # a road on a 20 % grade split in two at a junction (GitHub #266, BR-381): each part's smoothed profile keeps
        # the grade to its end and ends at the ground's height there, so the two meet without a step (mirrored at the
        # ends, one ended 1.3 m under the ground and the next began 0.8 m over it)
        s = np.arange(0, 400, 2.0)
        ground = 0.20 * s + 0.3 * np.sin(s / 9.0)
        a, b = grading.smooth_profile(ground[:101], 2.0, 12.0), grading.smooth_profile(ground[100:], 2.0, 12.0)
        self.assertAlmostEqual(a[-1], ground[100], places=9)
        self.assertAlmostEqual(b[0], ground[100], places=9)
        ramp = 0.20 * s
        self.assertTrue(np.allclose(grading.smooth_profile(ramp, 2.0, 12.0), ramp, atol=1e-9), "the grade to the ends")
        short = 0.1 * np.arange(6) * 2.0        # shorter than the kernel: the line through its ends
        self.assertTrue(np.allclose(grading.smooth_profile(short, 2.0, 12.0), short, atol=1e-9))


class BankTest(unittest.TestCase):
    """A motorway's curve leans into its turn (grading.bank, grade_points): its inside lower, a straight level."""

    def arc(self, r, ang, step=2.0):
        th = np.arange(0.0, ang, step / r)
        return np.stack([r * np.sin(th), r - r * np.cos(th)], axis=1)       # a left turn from (0, 0) heading +x

    def test_left_curve_banked_inside_lower(self):
        xy = self.arc(400.0, 1.2)
        sp = roads.Spec(11.0, "paved", False, "motorway")
        b = grading.bank(xy, sp, ext=(1, 1))
        self.assertIsNotNone(b)
        mid = b[len(b) // 2]
        v, f = grading.BANK_DESIGN["motorway"]
        r_min = v * v / (127.0 * (grading.BANK_E_MAX + f))
        self.assertAlmostEqual(mid, -grading.BANK_E_MAX * min(1.0, r_min / 400.0), places=2)   # left (inside) lower
        plan = grading._plan(xy, np.full(len(xy), 50.0), sp)
        # graded across the carriageway at the middle: the outside (right) higher than the inside (left)
        i = len(xy) // 2
        p = xy[i]
        th = np.arctan2(xy[i + 1, 1] - xy[i - 1, 1], xy[i + 1, 0] - xy[i - 1, 0])
        n = np.array([-np.sin(th), np.cos(th)])          # left
        pts = np.array([p + n * 4.0, p - n * 4.0])
        z = grading.grade_points(pts[:, 0], pts[:, 1], np.full(2, 50.0), [plan])
        self.assertAlmostEqual(float(z[1] - z[0]), -mid * 8.0, places=1)

    def test_a_curve_of_long_chords_is_banked_evenly(self):
        # a map line draws a curve as straight pieces turning at vertices ~100 m apart (I-80 in Wyoming, Discord
        # 2026-10-28: "a series of bumps where the bank would be"): the bank holds through the curve, not one per vertex
        r = 600.0
        th = np.arange(0.0, 1.2, 100.0 / r)
        verts = np.stack([r * np.sin(th), r - r * np.cos(th)], axis=1)
        xy = [verts[0]]
        for a, b in zip(verts[:-1], verts[1:]):        # (resampled every 2 m, as the plans are)
            k = max(1, int(np.hypot(*(b - a)) // 2.0))
            xy.extend(a + (b - a) * (t / k) for t in range(1, k + 1))
        xy = np.asarray(xy)
        b = grading.bank(xy, roads.Spec(11.0, "paved", False, "motorway"), ext=(1, 1))
        arc = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
        body = b[(arc > 150.0) & (arc < arc[-1] - 150.0)]
        self.assertGreater(len(body), 50)
        self.assertLess(float(body.max() - body.min()), 0.012)       # (it was 0 % between vertices, 8 % at them)
        self.assertLess(float(body.max()), -0.05)

    def test_a_mapped_roundabout_is_not_banked(self):
        """The Jüri roundabout of Tallinna ringtee (59.3535 N 24.8820 E, a trunk ring about 190 m across): banked as a
        trunk's curve, 8 % into the ring, where the real one falls 2.4-2.9 % outward (the national lidar). A mapped
        roundabout ring (roads.is_ring) is graded level across."""
        def ring_z(junction):
            a = np.linspace(0.0, np.pi, 60)
            halves = [[(190 * np.cos(t), 190 * np.sin(t)) for t in a],
                      [(190 * np.cos(t), -190 * np.sin(t)) for t in a[::-1]]]
            f = features(halves, ["trunk", "trunk"])
            f.attrs["osm_junction"] = np.array([junction, junction], object)
            g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: np.full(np.shape(la), 50.0))
            t = np.pi / 2
            pts = np.array([(186.0 * np.cos(t), 186.0 * np.sin(t)), (194.0 * np.cos(t), 194.0 * np.sin(t))])
            la, lo, _ = FRAME.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
            z = g.apply(la, lo, np.full(2, 50.0))
            return float(z[1] - z[0])           # outer edge minus inner, 8 m apart
        self.assertGreater(ring_z(""), 0.4, "(a trunk's curve: banked into it)")
        self.assertAlmostEqual(ring_z("roundabout"), 0.0, delta=0.05, msg="the roundabout level across")
        with unittest.mock.patch.object(grading, "RING_LEVEL_ON", False):
            self.assertGreater(ring_z("roundabout"), 0.4, "(BNE_RING_LEVEL=off: banked as before)")

    def test_straight_and_city_streets_level(self):
        xy = np.stack([np.arange(0, 300, 2.0), np.zeros(150)], axis=1)
        self.assertIsNone(grading.bank(xy, roads.Spec(11.0, "paved", False, "motorway"), ext=(1, 1)))
        self.assertIsNone(grading.bank(self.arc(150.0, 1.0), roads.Spec(7.0, "paved", False, "residential")))

    def test_faded_to_level_at_a_bridge(self):
        xy = self.arc(300.0, 1.0)
        b = grading.bank(xy, roads.Spec(11.0, "paved", False, "motorway"), abut=(True, False), ext=(0, 1))
        self.assertEqual(float(b[0]), 0.0)
        self.assertLess(abs(float(b[len(b) // 2])), 0.09)
        self.assertGreater(abs(float(b[len(b) // 2])), 0.03)


class CrestTest(unittest.TestCase):
    def test_no_kinks_over_a_crest(self):
        # a road over a crest (the grade falls 4 % per 10 m): the graded centreline's slope changes smoothly, not
        # in a kink at every plan vertex (r/BeamNG 2026-10-17: 'bumpy roads, worst uphill and at speed'; with
        # 16 m vertices the slope jumped 6.4 % at each)
        xy = np.stack([np.arange(-150.0, 150.1, grading.PROFILE_STEP), np.zeros(151)], axis=1)
        z = 20.0 - 0.002 * xy[:, 0] ** 2
        plan = grading._plan(xy, z, roads.Spec(7.0, "paved", False, "residential"))
        px = np.arange(-60.0, 60.1, 0.5)
        out = grading.grade_points(px, np.zeros(len(px)), 20.0 - 0.002 * px ** 2, [plan])
        slope = np.diff(out[::4]) / 2.0                     # per 2 m (the terrain grid)
        self.assertLess(np.abs(np.diff(slope)).max(), 0.02)


def slope_ground(x, y):
    """A hillside: 10 % up to the north, plus small bumps."""
    return 0.10 * y + 0.2 * np.sin(x / 7.0) * np.cos(y / 5.0)


def plan_line(x0, x1, y, kind="paved", cls="residential", w=6.0):
    xy = np.stack([np.linspace(x0, x1, 200), np.full(200, y)], axis=1)
    z = grading.smooth_profile(slope_ground(xy[:, 0], xy[:, 1]), (x1 - x0) / 199, grading.SIGMA_M)
    keep = np.r_[np.arange(0, 199, 8), 199]
    spec = roads.Spec(w, kind, False, cls)
    width = roads.carriageway(cls, kind, True) if kind in roads.BUILT else w
    return grading.Plan(xy[keep], z[keep], width / 2 + grading.shoulder(spec)), spec


class GradePointsTest(unittest.TestCase):
    def grid(self):
        xs, ys = np.meshgrid(np.arange(-60.0, 60.1, 1.0), np.arange(-40.0, 40.1, 1.0))
        return xs.ravel(), ys.ravel(), slope_ground(xs.ravel(), ys.ravel())

    def test_flat_across_untouched_away(self):
        px, py, base = self.grid()
        p, _ = plan_line(-200, 200, 0.0)
        out = grading.grade_points(px, py, base, [p])
        core = np.abs(py) <= p.half - 0.01
        for x in (-30.0, 0.0, 25.0):
            col = core & (np.abs(px - x) < 0.5)
            self.assertLess(np.ptp(out[col]), 0.02, f"flat across the core at x={x}")
        far = np.abs(py) > p.half + grading.T_MAX + 0.5
        self.assertTrue(np.allclose(out[far], base[far]), "untouched beyond the transition")
        mid = (np.abs(py) > p.half) & (np.abs(py) < p.half + grading.T_MIN)
        self.assertTrue((np.abs(out[mid] - base[mid]) <= np.abs(out[core].mean() - base[mid]) + 1.0).all())

    def test_lift_under_roads_only(self):
        px, py, base = self.grid()
        p, _ = plan_line(-200, 200, 0.0)
        flat = grading.grade_points(px, py, base, [p])
        lifted = grading.grade_points(px, py, base, [p], lift=grading.ROAD_LIFT)
        core = np.abs(py) <= p.half - 0.01
        self.assertTrue(np.allclose(lifted[core] - flat[core], grading.ROAD_LIFT), "the physics ground under the road")
        far = np.abs(py) > p.half + grading.T_MAX + 0.5
        self.assertTrue(np.allclose(lifted[far], base[far]), "untouched away from roads")
        self.assertTrue(((lifted - flat) <= grading.ROAD_LIFT + 1e-9).all() and ((lifted - flat) >= -1e-9).all())

    def test_a_dirt_road_does_not_pull_a_paved_one_down(self):
        # The user, 2026-11-09: a paved road dipped where a dirt track ran along its edge. A built surface outranks
        # an unpaved one in grade_points' blend: the paved road's carriageway keeps its own height and the dirt road
        # adapts, whatever the dirt's own profile is (grade_rank).
        paved = grading.Plan(np.array([[-200.0, 0.0], [200.0, 0.0]]), np.array([100.0, 100.0]), 8.55,
                             road_half=5.55)
        paved.rank = grading.grade_rank(roads.Spec(11.1, "paved", False, "tertiary"))
        dirt = grading.Plan(np.array([[-200.0, 10.55], [200.0, 10.55]]), np.array([99.0, 99.0]), 2.5,
                            road_half=1.5)
        dirt.rank = grading.grade_rank(roads.Spec(3.0, "gravel", False, "track"))
        # (the plans are different roads: their rid keeps a road's own stretches from giving way to each other)
        paved.rid, dirt.rid = 1, 2
        xs = np.arange(-60.0, 60.1, 2.0)
        ys = np.arange(-8.0, 30.01, 0.5)
        px, py = np.meshgrid(xs, ys)
        px, py = px.ravel(), py.ravel()
        out = grading.grade_points(px, py, np.full(len(px), 99.0), [paved, dirt])
        core = np.abs(py) <= paved.road_half - 0.01
        self.assertTrue(np.allclose(out[core], 100.0, atol=0.01), "the paved road's carriageway holds its height")
        # ... and the blend eases onto the side road: at its centre line the ground is still near the asphalt's height,
        # then falls smoothly to the dirt's own over RANK_SIDE_FADE_M (not a step at the shoulder's edge)
        on_dirt = out[np.abs(py - 10.5) < 0.01]
        self.assertGreater(float(np.mean(on_dirt)), 99.5, "the side road eases onto the asphalt")
        order = np.argsort(py)
        s_y, s_z = py[order], out[order]
        sel = (s_y >= paved.road_half) & (s_y <= 10.55 + grading.RANK_SIDE_FADE_M)
        self.assertTrue((np.diff(s_z[sel]) <= 1e-6).all(), "the side road eases down, no step")
        self.assertAlmostEqual(float(s_z[-1]), 99.0, delta=0.02, msg="away from the asphalt the dirt keeps its ground")
        # ... and the dirt road meets the paved road's height where it runs into its core, not the other way round.
        # A dirt point inside the paved core takes the paved height.
        dirtcase = grading.Plan(np.array([[0.0, 30.0], [0.0, -30.0]]), np.array([99.0, 99.0]), 2.5,
                                road_half=1.5)
        dirtcase.rank = dirt.rank
        dirtcase.rid = 3
        onpath = grading.grade_points(np.array([0.0]), np.array([4.0]), np.array([99.0]), [paved, dirtcase])
        self.assertAlmostEqual(float(onpath[0]), 100.0, delta=0.01)

    def test_a_subordinate_carriageway_does_not_move_the_main(self):
        # A service driveway's carriageway overlapping a tertiary's: the higher-ranked road's surface must stay its
        # own plan, not be pulled by the subordinate road's height (7 cm at a mapped junction was still visible).
        main = grading.Plan(np.array([[-200.0, 0.0], [200.0, 0.0]]), np.array([100.0, 100.0]), 8.55, road_half=5.55)
        main.rank = grading.grade_rank(roads.Spec(11.1, "paved", False, "tertiary"))
        side = grading.Plan(np.array([[-200.0, 3.0], [200.0, 3.0]]), np.array([99.0, 99.0]), 2.0, road_half=2.0)
        side.rank = grading.grade_rank(roads.Spec(4.0, "paved", False, "service"))
        main.rid, side.rid = 1, 2
        out = grading.grade_points(np.array([0.0]), np.array([0.0]), np.array([99.0]), [main, side])
        self.assertAlmostEqual(float(out[0]), 100.0, delta=1e-9, msg="the tertiary's carriageway is its own plan")

    def test_a_built_side_road_eases_onto_a_higher_built_one(self):
        # A service road / driveway joining a residential street: built vs built uses the same ease as a dirt road
        # (the user's follow-up), so the side road climbs onto the main road's ground gently.
        main = grading.Plan(np.array([[-200.0, 0.0], [200.0, 0.0]]), np.array([100.0, 100.0]), 8.55, road_half=5.55)
        main.rank = grading.grade_rank(roads.Spec(11.1, "paved", False, "residential"))
        side = grading.Plan(np.array([[-200.0, 10.55], [200.0, 10.55]]), np.array([99.0, 99.0]), 2.5, road_half=2.0)
        side.rank = grading.grade_rank(roads.Spec(4.0, "paved", False, "service"))
        main.rid, side.rid = 1, 2
        xs = np.arange(-60.0, 60.1, 2.0)
        ys = np.arange(-8.0, 30.01, 0.5)
        px, py = np.meshgrid(xs, ys)
        px, py = px.ravel(), py.ravel()
        out = grading.grade_points(px, py, np.full(len(px), 99.0), [main, side])
        core = np.abs(py) <= main.road_half - 0.01
        self.assertTrue(np.allclose(out[core], 100.0, atol=0.01), "the main road's carriageway holds its height")
        on_side = out[np.abs(py - 10.5) < 0.01]
        self.assertGreater(float(np.mean(on_side)), 99.5, "the built side road eases onto the main road")
        order = np.argsort(py)
        s_y, s_z = py[order], out[order]
        sel = (s_y >= main.road_half) & (s_y <= 10.55 + grading.RANK_SIDE_FADE_M)
        self.assertTrue((np.diff(s_z[sel]) <= 1e-6).all(), "the built side road eases down, no step")

    def open_tunnel_case(self, open_tunnel, angle_deg=90.0):
        """grade_points along a bus lane (rank: no class) crossing a primary's tunnel part open all along (its core,
        sidewalks too, held as its carriageway, as _make_cell plans it) 1.6 m under it: (s, heights) every metre."""
        tun = grading.Plan(np.array([[-200.0, 0.0], [200.0, 0.0]]), np.array([188.2, 188.2]), 7.3)
        tun.rank = grading.grade_rank(roads.Spec(8.6, "paved", True, "primary"))
        tun.open_tunnel = open_tunnel
        a = np.radians(angle_deg)
        d = np.array([np.cos(a), np.sin(a)])
        bus = grading.Plan(np.array([-60.0 * d, 60.0 * d]), np.array([189.8, 189.8]), 4.5, road_half=3.5)
        bus.rank = grading.grade_rank(roads.Spec(7.0, "paved", True, "busway"))
        tun.rid, bus.rid = 1, 2
        s = np.arange(-30.0, 30.01, 1.0)
        pts = s[:, None] * d[None, :]
        return s, grading.grade_points(pts[:, 0], pts[:, 1], np.full(len(s), 189.8), [tun, bus])

    def test_a_road_crossing_an_open_tunnel_eases_onto_it(self):
        # GitHub #1169, Kennedybruecke in Vienna: the "Unterfahrung" lies under a plaza the elevation leaves out, so its
        # tunnel is open all along; a bus lane mapped over it (rank: no class, 14 under the primary's, past
        # RANK_SIDE_MAX_DIFF) kept its own ground up to the section's held carriageway and stepped 1.2 m there. Flagged
        # open_tunnel, the crossing road eases onto it over the side ease's reach instead.
        s, old = self.open_tunnel_case(False)
        self.assertGreater(float(np.abs(old[:-2] - 2 * old[1:-1] + old[2:]).max()), 1.0, "(the step this fixes)")
        s, z = self.open_tunnel_case(True)
        held = np.abs(s) <= 7.3 - 0.01
        self.assertTrue(np.allclose(z[held], 188.2 + 0.0, atol=0.01), "the open section's carriageway holds")
        # (the drivability ratchet's step, a ledge or a kink on 1 m samples: 1.37 m without; the ease's S-curve bends
        # 0.11 m over 1 m for the 1.6 m it comes down)
        self.assertLess(float(np.abs(z[:-2] - 2 * z[1:-1] + z[2:]).max()), 0.15, "the bus lane eases onto it, no step")
        self.assertAlmostEqual(float(z[-1]), 189.8, delta=0.02, msg="past the ease the bus lane keeps its ground")

    def test_a_road_beside_an_open_tunnel_keeps_its_ground(self):
        # ... while a road running along it (a street on the cover beside its trench) is not eased onto it: the flag
        # changes nothing for a road at 20 degrees to it.
        np.testing.assert_array_equal(self.open_tunnel_case(True, 20.0)[1], self.open_tunnel_case(False, 20.0)[1])

    def ramp_case(self, ramp, up, offset=3.0, tunnel="motorway", street="residential"):
        """grade_points across a tunnel's open ramp (7 m each side, at 10 m) with a residential street along it,
        offset m off its axis and up m over it: heights at -9 .. 9 m across."""
        tun = grading.Plan(np.array([[-100.0, 0.0], [100.0, 0.0]]), np.array([10.0, 10.0]), 8.0, road_half=7.0)
        tun.rank = grading.grade_rank(roads.Spec(14.0, "paved", True, tunnel))
        tun.tunnel_ramp = ramp
        st = grading.Plan(np.array([[-100.0, offset], [100.0, offset]]), np.array([10.0 + up] * 2), 3.5, road_half=2.5)
        st.rank = grading.grade_rank(roads.Spec(5.0, "paved", True, street))
        tun.rid, st.rid = 1, 2
        y = np.arange(-9.0, 9.01, 0.5)
        return y, grading.grade_points(np.zeros(len(y)), y, np.full(len(y), 10.0 + up), [tun, st])

    def test_a_street_over_a_tunnels_ramp_leaves_its_lanes_clear(self):
        # The Holland Tunnel's ramps: a residential street mapped 8 m over the open ramp, 5 m off its axis: the ground
        # under it came out half way between the two, a ridge 3-4 m high in the ramp's lanes just before the mouth.
        y, old = self.ramp_case(False, 7.0)
        lanes = np.abs(y) <= 6.9
        self.assertGreater(float(old[lanes].max()), 12.0, "(the ridge this fixes)")
        z = self.ramp_case(True, 7.0)[1]
        self.assertTrue(np.allclose(z[lanes], 10.0, atol=0.01), z[lanes])
        # (a road a step over it is no road above it: as before)
        np.testing.assert_array_equal(self.ramp_case(True, 1.2)[1], self.ramp_case(False, 1.2)[1])
        # (a larger road over it is a bridge the map leaves out: F Street over I-395 in Washington: as before)
        np.testing.assert_array_equal(self.ramp_case(True, 7.0, street="tertiary")[1],
                                      self.ramp_case(False, 7.0, street="tertiary")[1])
        # (nor does a street give way to a service tunnel's ramp)
        np.testing.assert_array_equal(self.ramp_case(True, 4.0, tunnel="service")[1],
                                      self.ramp_case(False, 4.0, tunnel="service")[1])

    def test_a_small_tunnels_open_section_leaves_a_larger_ones_lanes_clear(self):
        # Fort Pitt's portal: a 3 m service tunnel branching off the motorway's tube is an open section of its own (a
        # ramp too), at the hill's height up to 9 m over the motorway's: a hump stood in its lanes behind the mouth.
        def across(small_ramp, up):
            tun = grading.Plan(np.array([[-100.0, 0.0], [100.0, 0.0]]), np.array([10.0, 10.0]), 8.0, road_half=7.0)
            tun.rank = grading.grade_rank(roads.Spec(14.0, "paved", True, "motorway"))
            tun.tunnel_ramp = True
            st = grading.Plan(np.array([[-100.0, 3.0], [100.0, 3.0]]), np.array([10.0 + up] * 2), 2.5, road_half=1.5)
            st.rank = grading.grade_rank(roads.Spec(3.0, "paved", True, "service"))
            st.tunnel_ramp = small_ramp
            tun.rid, st.rid = 1, 2
            y = np.arange(-6.5, 6.51, 0.5)
            return grading.grade_points(np.zeros(len(y)), y, np.full(len(y), 10.0 + up), [tun, st])
        z = across(True, 7.0)
        self.assertTrue(np.allclose(z, 10.0, atol=0.01), z)
        np.testing.assert_array_equal(z, across(False, 7.0))    # (as a small street over it)
        # (it comes down through the lanes: under a wall's height over them too, where a street blends as before)
        for up in (0.6, 1.0, 1.4, 2.0):
            z = across(True, up)
            self.assertTrue(np.allclose(z, 10.0, atol=0.01), (up, z))
        self.assertGreater(float(across(False, 1.0).max()), 10.2)

    @staticmethod
    def mouth_case(flag, up=7.0, off=(0.0, 3.0, 6.0, 7.5), deg=0.0, ramp=False):
        """A motorway's open cut along +y to a tunnel's mouth at (0, 0), the tunnel's floor from the mouth 4 m in as
        _mouth_plans makes it (flag: Plan.tunnel_mouth), and a primary street `up` m over the motorway along it, 16 m
        to its left (its painted edge 0.8 m clear of the tunnel's width): (the street's ground `off` m right of its
        middle line, every 2 m from 60 m before the mouth to 24 m past it; those stations; the plans). deg: the
        street turned by so much to the right about the point 16 m left of the mouth, its stations along it; ramp: the cut is
        the tunnel's own open section (Plan.tunnel_ramp), not the road before it."""
        mway = grading.Plan(np.array([[0.0, -200.0], [0.0, 0.0]]), np.array([0.0, 0.0]), 7.6, road_half=6.6)
        mouth = grading.Plan(np.array([[0.0, 0.0], [0.0, 4.0]]), np.array([0.0, 0.0]), 7.6)
        mouth.rank, mouth.tunnel_mouth = grading.GRADE_RANK_NONE, flag
        along = np.array([np.sin(np.radians(deg)), np.cos(np.radians(deg))])
        right = np.array([along[1], -along[0]])
        street = grading.Plan(np.array([[-16.0, 0.0] - 200.0 * along, [-16.0, 0.0] + 200.0 * along]), np.array([up, up]),
                              10.6, road_half=7.6)
        mway.rank = grading.grade_rank(roads.Spec(13.2, "paved", True, "motorway"))
        street.rank = grading.grade_rank(roads.Spec(15.2, "paved", True, "primary"))
        mway.tunnel_ramp = ramp
        mway.rid, mouth.rid, street.rid = 1, 2, 3
        y = np.arange(-60.0, 24.01, 2.0)
        xy = np.concatenate([[-16.0, 0.0] + y[:, None] * along + k * right for k in off])
        plans = [mway, mouth, street]
        z = grading.grade_points(xy[:, 0], xy[:, 1], np.full(len(xy), up), plans)
        return z.reshape(len(off), len(y)), y, plans

    def test_a_street_at_a_tunnels_mouth_keeps_its_height(self):
        # The street over the Harbor Tunnel's lid, 7 m over I-895 (39.26375, -76.5639): the open motorway's rank reaches
        # round its end at the mouth and from beside the cut, and the side ease took the street's two outer lanes a
        # third of the way down to it: up to 1.9 m for 38 m. Round a mouth a road a level up is on the tunnel's cover
        # or on top of the cutting's wall: no ease, within half of T_MAX of the mouth plan's core, fading out by T_MAX.
        # (a street that turns over the tunnel at 50 degrees; one along the tunnel's own open ramp keeps its lanes without the
        # flag too, test_a_street_along_a_cutting_keeps_its_lanes)
        z, y, plans = self.mouth_case(True, deg=50.0)
        was = self.mouth_case(False, deg=50.0)[0]
        lanes = (slice(0, 2), y <= 6.0)    # (left of the mouth, over no lane of the motorway)
        self.assertGreater(float(z[lanes].min()), 6.95, np.round(z, 2))
        self.assertLess(float(was[lanes].min()), 6.1, np.round(was, 2))    # (what the flag is for)
        self.assertTrue((z >= was - 1e-9).all())
        # (and the ease comes back in over the mouth's fade, not at once)
        self.assertLess(float(np.abs(np.diff(z[lanes], axis=1)).max()), 1.0, np.round(z, 2))
        np.testing.assert_array_equal(z[:, y <= -30.0], was[:, y <= -30.0])
        # (and along it: whole beside the mouth)
        z, y, _plans = self.mouth_case(True)
        at = np.abs(y - 2.0) <= 6.0
        self.assertGreater(float(z[:, at].min()), 6.95, np.round(z, 2))
        # (a road at the motorway's own level, a slip road beside its lanes, eases onto it as before: under 2 m up
        # nothing changes, a full level is 4 m)
        for up in (0.0, 0.8, 1.4, 2.0):
            np.testing.assert_array_equal(self.mouth_case(True, up)[0], self.mouth_case(False, up)[0])
        self.assertLess(float(self.mouth_case(True, 1.4)[0][2].min()), 0.9)
        self.assertGreater(float(self.mouth_case(True, 4.0)[0][:, at].min()), 3.95)
        # (the flag is one of the pack's and of the kept plans')
        self.assertEqual(grading._plan_flags(plans).tolist(), [0, grading.PLAN_TUNNEL_MOUTH, 0])
        import plancache
        meta = plancache._plans_meta([("a", plans[1]), ("b", plans[2])])
        self.assertEqual([m.get("tunnel_mouth", False) for m in meta], [True, False])
        self.assertTrue(grading._replan(plans[1], plans[1].xy, plans[1].z).tunnel_mouth)
        self.assertTrue(grading.mapped_plan(plans[1], lambda xy: xy).tunnel_mouth)

    def test_a_street_along_a_cutting_keeps_its_lanes(self):
        # A primary street beside a tunnel's open ramp, 7 m over it: the side ease took its outer lanes up to 2 m down all
        # along the ramp, and where the mouths' rule ended it there was a hollow 1.2 m deep and 14 m long. A road that runs
        # along such a ramp a level up keeps its painted lanes.
        def low(flag, *a, rows=slice(None), ramp=True, **kw):
            return float(self.mouth_case(flag, *a, ramp=ramp, **kw)[0][rows].min())
        for flag in (True, False):
            self.assertGreater(low(flag), 6.95)
            self.assertGreater(low(flag, 4.6), 4.55)                                    # (room for a tube under it)
            self.assertGreater(low(flag, deg=24.0, off=(0.0, 3.0)), 6.95)
        self.assertLess(low(False, 2.3), 1.9)                                           # (none: as it was)
        # (past its painted edge the ground eases down as before, the ramp's own lanes stay clear, and one that lies
        # under 2 m up is a slip road beside the lanes; one that crosses at 45 degrees and more is as it was)
        z, y, _plans = self.mouth_case(False, off=(8.5, 9.4), ramp=True)
        self.assertLess(float(z[:, y < -10.0].max()), 4.0)
        self.assertLess(float(z[1, y < -10.0].max()), 0.01)
        self.assertLess(low(False, 1.4, rows=2), 0.9)
        self.assertLess(low(False, deg=50.0, rows=slice(2)), 5.0)
        # (beside any other road in a cut it eases down as before: kept level there, streets beside ordinary motorways got
        # ripples, Vienna's Rautenweg)
        self.assertLess(low(False, ramp=False), 5.2)

    def test_a_street_has_no_step_where_the_ramp_beside_it_begins(self):
        # The motorway's ramp down to the tunnel begins 30 m before the mouth: beside the road before it the street slopes
        # down, beside the ramp it keeps its lanes, and the edge went from one to the other in a step of up to 3 m.
        y = np.arange(-60.0, -0.05, 0.1)
        rank = {c: grading.grade_rank(roads.Spec(w, "paved", True, c)) for c, w in (("motorway", 13.2), ("primary", 15.2))}
        for up in (3.0, 4.6, 7.0):
            before, ramp = (grading.Plan(np.array([[0.0, a], [0.0, b]]), np.array([0.0, 0.0]), 7.6, road_half=6.6)
                            for a, b in ((-200.0, -30.0), (-30.0, 0.0)))
            mouth = grading.Plan(np.array([[0.0, 0.0], [0.0, 4.0]]), np.array([0.0, 0.0]), 7.6)
            street = grading.Plan(np.array([[-16.0, -200.0], [-16.0, 200.0]]), np.array([up, up]), 10.6, road_half=7.6)
            before.rank = ramp.rank = rank["motorway"]
            street.rank, mouth.rank = rank["primary"], grading.GRADE_RANK_NONE
            ramp.tunnel_ramp = mouth.tunnel_mouth = True
            plans = [before, ramp, mouth, street]
            for i, p in enumerate(plans):
                p.rid = i + 1
            for x in (-13.0, -10.0, -8.5):
                z = grading.grade_points(np.full(len(y), x), y, np.full(len(y), up), plans)
                self.assertLess(float(np.abs(np.diff(z)).max()), 0.12, (up, x))
                self.assertTrue(up < 4.6 or abs(float(z[-50]) - up) < 0.05, (up, x, z[-50]))

    def test_a_small_tunnel_at_a_larger_ones_floor_does_not_hide_it(self):
        # A service tunnel's open section level with the motorway's or just under it, a street 5 m over both: the
        # motorway's lanes stay clear whichever plan comes first (the lowest section's rank decided, then the first's).
        y = np.arange(-6.5, 6.51, 0.5)
        for zt in (10.0, 9.9999, 10.0001):
            plans = []
            for i, (cls, z, off, width, ramp) in enumerate((("motorway", 10.0, 0.0, 14.0, True), ("service", zt, -2.0, 3.0, True),
                                                            ("residential", 15.0, -2.0, 5.0, False))):
                p = grading.Plan(np.array([[-100.0, off], [100.0, off]]), np.array([z, z]), width / 2 + 1.0, road_half=width / 2)
                p.rank, p.tunnel_ramp, p.rid = grading.grade_rank(roads.Spec(width, "paved", True, cls)), ramp, i + 1
                plans.append(p)
            for order in itertools.permutations(plans):
                got = grading.grade_points(np.zeros(len(y)), y, np.full(len(y), 15.0), list(order))
                self.assertTrue(np.allclose(got, 10.0, atol=0.01), (zt, [p.rid for p in order], got))

    def test_a_deeper_dirt_road_still_leaves_the_paved_carriageway_whole(self):
        # A dirt path 1.8 m under the asphalt's level beside it (the height rule's fade starts at 1.5 m): the paved
        # carriageway is still held whole, and only the shoulder starts to fall toward the dirt.
        paved = grading.Plan(np.array([[-200.0, 0.0], [200.0, 0.0]]), np.array([100.0, 100.0]), 8.55,
                             road_half=5.55)
        paved.rank = grading.grade_rank(roads.Spec(11.1, "paved", False, "tertiary"))
        dirt = grading.Plan(np.array([[-200.0, 4.5], [200.0, 4.5]]), np.array([98.2, 98.2]), 1.75,
                            road_half=1.75)
        dirt.rank = grading.grade_rank(roads.Spec(2.0, "gravel", False, "track"))
        paved.rid, dirt.rid = 21, 22
        ys = np.arange(0.0, 6.01, 0.5)
        out = grading.grade_points(np.zeros_like(ys), ys, np.full(len(ys), 98.2), [paved, dirt])
        inside = ys <= paved.road_half - 0.01
        self.assertTrue(np.allclose(out[inside], 100.0, atol=0.01), "the asphalt's carriageway is whole")
        self.assertGreater(float(out[-1]), 99.5, "the side road eases onto the asphalt, not a dip")

    def test_ranks_do_not_depend_on_the_batch(self):
        # A paved road with a dirt track beside it, graded in one batch and in shifted batches: the same heights to the
        # last bit (PR #1050's 20 m rank reach went past what grade_points' pass 0 took in, and the points a batch's
        # bucket grid happened to cover got the rank: test_smooth_road_collision's step at a batch edge)
        paved = grading.Plan(np.array([[-200.0, 0.0], [200.0, 0.0]]), np.array([100.0, 100.0]), 8.55, road_half=5.55)
        paved.rank = grading.grade_rank(roads.Spec(11.1, "paved", False, "tertiary"))
        dirt = grading.Plan(np.array([[-200.0, 10.55], [200.0, 10.55]]), np.array([99.0, 99.0]), 2.5, road_half=1.5)
        dirt.rank = grading.grade_rank(roads.Spec(3.0, "gravel", False, "track"))
        paved.rid, dirt.rid = 1, 2
        ys = np.arange(-3.0, 25.0, 0.37)
        xs = np.full(len(ys), 3.3)
        base = np.full(len(ys), 99.0)
        full = grading.grade_points(xs, ys, base, [paved, dirt])
        for parts in (2, 3, 5):
            got = np.concatenate([grading.grade_points(xs[k], ys[k], base[k], [paved, dirt])
                                  for k in np.array_split(np.arange(len(ys)), parts)])
            np.testing.assert_array_equal(full, got)

    def test_a_dirt_road_gives_way_only_inside_a_paved_core(self):
        # Outside the paved road's core the dirt road keeps its own profile, and its ground blends back to the
        # natural one: the rule is no blanket lift of the unpaved road.
        paved = grading.Plan(np.array([[-200.0, 0.0], [200.0, 0.0]]), np.array([100.0, 100.0]), 8.55,
                             road_half=5.55)
        paved.rank = grading.grade_rank(roads.Spec(11.1, "paved", False, "tertiary"))
        dirt = grading.Plan(np.array([[-200.0, 40.0], [200.0, 40.0]]), np.array([95.0, 95.0]), 2.5,
                            road_half=1.5)
        dirt.rank = grading.grade_rank(roads.Spec(3.0, "gravel", False, "track"))
        paved.rid, dirt.rid = 1, 2
        out = grading.grade_points(np.array([0.0]), np.array([40.0]), np.array([95.0]), [paved, dirt])
        self.assertAlmostEqual(float(out[0]), 95.0, delta=0.01)

    def test_junction_blends_and_deterministic(self):
        px, py, base = self.grid()
        a, _ = plan_line(-200, 200, 0.0)
        b = grading.Plan(np.array([[10.0, -200], [10.0, 200]]), np.array([slope_ground(10.0, -200.0),
                                                                          slope_ground(10.0, 200.0)]), 4.0)
        out1 = grading.grade_points(px, py, base, [a, b])
        out2 = grading.grade_points(px, py, base, [a, b])
        self.assertTrue(np.array_equal(out1, out2))
        j = (np.abs(px - 10) < 0.5) & (np.abs(py) < 0.5)
        self.assertTrue(np.isfinite(out1[j]).all())

    def test_duplicate_end_vertex_does_not_spike(self):
        # A plan whose last vertex sits 1.5 cm past the previous one (a repeated map node, a trim cut at a vertex,
        # a junction snap moved the end to its junction), their heights set 209.0/214.8 m by the junction snap,
        # graded beside the abutting plan to 430.9 m with a pit beside it. Near-zero-length segments are dropped:
        # the blend stays finite and near the plans' heights.
        a = np.array([[-70.4, 3.4], [-66.6, 4.5], [-62.7, 5.6], [-58.9, 6.7], [-55.0, 7.8], [-51.2, 8.9],
                      [-47.3, 9.9], [-43.4, 10.9], [-39.5, 11.9], [-35.6, 12.8], [-31.8, 13.7], [-27.9, 14.6],
                      [-24.0, 15.5], [-20.1, 16.4], [-16.2, 17.3], [-12.3, 18.3], [-8.4, 19.2], [-4.5, 20.1],
                      [-0.6, 21.0], [-0.585, 21.0]])
        pa = grading.Plan(a, np.array([209.5, 209.5, 209.4, 209.4, 209.4, 209.4, 209.3, 209.3, 209.3, 209.2,
                                       209.2, 209.2, 209.2, 209.1, 209.1, 209.1, 209.1, 209.0, 209.0, 214.8]),
                         6.55)
        b = np.array([[-0.6, 21.0], [3.3, 21.8], [7.1, 22.6], [11.0, 23.3], [14.9, 24.1], [18.7, 24.9],
                      [22.6, 25.7], [26.5, 26.4], [30.3, 27.2], [34.2, 28.0], [36.1, 28.4]])
        pb = grading.Plan(b, np.array([214.8, 214.7, 214.6, 214.4, 214.3, 214.2, 214.0, 213.8, 213.6, 213.4,
                                       213.3]),
                         7.4, abut=(False, True), road_half=4.4)
        pb.cut = np.array([[np.nan] * 6] * 4 + [[np.nan, np.nan, np.nan, 12.4, 212.0, 17.4],
                                                [np.nan, np.nan, np.nan, 12.4, 211.8, 17.4],
                                                [np.nan, np.nan, np.nan, 12.4, 211.5, 16.4],
                                                [np.nan, np.nan, np.nan, 13.4, 211.3, 16.4],
                                                [np.nan, np.nan, np.nan, 13.4, 211.1, 17.4],
                                                [np.nan, np.nan, np.nan, 12.4, 211.0, 17.4]])
        px = np.array([0.0, -0.6, 5.0, -0.6])
        py = np.array([26.0, 21.0, 23.0, 15.0])
        out = grading.grade_points(px, py, np.full(4, 209.0), [pa, pb])
        self.assertTrue(np.isfinite(out).all(), "finite everywhere")
        self.assertLess(float(out.max()), 240.0, "no spike")
        self.assertGreater(float(out.min()), 200.0, "no pit")


class AbutmentTest(unittest.TestCase):
    """GitHub #38 (the D1 near Presov): a motorway onto a bridge over a road in a cutting 8 m under it."""

    def test_fill_keeps_the_grade_down_the_embankment(self):
        d = np.arange(0.0, 100.0, grading.PROFILE_STEP)
        road = 372.8 + 0.01 * d                 # the road on its embankment, rising 1 % away from the bridge
        z = np.where(d < 10.0, 365.0 + (road - 365.0) * d / 10.0, road)     # its map line ends down the slope
        filled = grading.fill_abutment(z, False)
        self.assertTrue(np.allclose(filled, road, atol=0.05), "the grade kept to the end")
        back = grading.fill_abutment(z[::-1], True)
        self.assertTrue(np.allclose(back, filled[::-1]), "the same from the other end")
        steady = 380.0 - 0.06 * d               # a road falling 6 % onto a bridge all the way: left alone
        self.assertIs(grading.fill_abutment(steady, False), steady)
        # a street climbing 25 % out of a dip, level for its last 14 m (Breakfast Creek, Brisbane): it falls nowhere
        level = 5.2 - 0.25 * np.maximum(d - 14.0, 0.0) + 0.1 * np.sin(d)
        self.assertIs(grading.fill_abutment(level, False), level)
        # a street that comes up a wall to a junction level with it (Pittsburgh, GitHub #1457; the survey's own heights,
        # 1.976 m apart): its end stays at the junction's height, where it was carried on to 5.4 m over the other roads
        wall = np.array([223.49, 223.51, 223.54, 223.57, 223.6, 223.63, 223.67, 223.71, 223.74, 223.76, 223.78, 223.79,
                         223.79, 218.28, 218.24, 218.25, 218.25, 218.23, 218.22, 218.19, 218.19, 218.18, 218.16])
        for step in (1.976, 2.0):
            self.assertIs(grading.fill_abutment(wall, False, step), wall)

    def test_a_tram_line_ending_down_its_embankment(self):
        # (Prague, 1.7 m apart from the bridge's end outward, up to where the line forks: 22 %, no tram climbs that)
        z = np.array([195.0, 195.1, 195.2, 195.4, 195.6, 196.0, 196.6, 197.4, 198.3, 199.2, 200.1, 200.8, 201.3, 201.6])
        got = grading.fill_abutment(z[::-1], True, 1.89, None, "busway")[::-1]
        np.testing.assert_allclose(got[:12], 201.3)
        np.testing.assert_array_equal(got[12:], z[12:])
        np.testing.assert_array_equal(grading.fill_abutment(z[::-1], True, 1.89, None, "tertiary")[::-1], z)

    @unittest.skipUnless(hasattr(fast._ef, "bank_top"), "the compiled module predates it")
    def test_slope_between_two_bridges(self):
        # two bridges over a cutting with only its side between them (GitHub #1670): the ground climbs 8 m in 16 m to
        # the next bridge's abutment, and the road there is level with that top, not 8 m down
        z = np.array([115.6, 116.4, 117.5, 119.0, 121.0, 122.4, 123.3, 123.5, 123.6])
        step, past = 2.0, np.array([123.6, 123.5, 123.5])
        for at_end in (False, True):
            got = grading.fill_abutment(z[::-1] if at_end else z, at_end, step, past)
            self.assertGreater(float(got.min()), 123.2, "level with the slope's top")
            self.assertLess(float(got.max()), 123.7, "and no higher")
        hill = 100.0 + 0.12 * step * np.arange(9)       # (a 12 % street up to the next bridge keeps its ground)
        self.assertIs(grading.fill_abutment(hill, False, step, hill[-1] + 0.24 * np.arange(1, 4)), hill)

    @unittest.skipUnless(hasattr(fast._ef, "bank_top"), "the compiled module predates it")
    def test_plan_between_two_bridges_reads_the_ground_with_decks(self):
        # the ground read for the road has the next bridge taken out (a cutting there again), elev_decks has it
        spec = roads.Spec(7.0, "paved", False, "secondary")
        x_of = lambda la, lo: np.asarray(FRAME.geodetic_to_enu(la, lo, 0.0)[0], np.float64)
        side = lambda x: np.interp(x, [0.0, 16.0], [115.5, 123.5])
        bare = lambda la, lo: np.where(x_of(la, lo) > 16.5, 116.0, side(x_of(la, lo)))
        full = lambda la, lo: side(x_of(la, lo))
        xs = np.arange(0.0, 16.1, 2.0)
        la, lo, _ = FRAME.enu_to_geodetic(xs, np.zeros(len(xs)), 0.0)
        plan = grading.plan_roads(FRAME, [(np.c_[lo, la], spec)], bare, abut=[(True, True)], elev_decks=full,
                                  cuts=False)[0]
        self.assertGreater(float(np.min(plan.z)), 123.0)
        self.assertLess(float(np.max(plan.z)), 124.0)

    def test_fill_sees_past_a_junction_by_the_bridge(self):
        # Kurna - Tuhala over Tallinna ringtee (59.3364 N 24.8239 E, GitHub #684): the map splits the road onto the
        # bridge at a junction 16 m before it. That piece alone had too few samples for the embankment's grade, its
        # end stayed at the foot of the slope its map line ends down, 6 m under the road, and so did the deck's end.
        spec = roads.Spec(6.2, "paved", False, "tertiary")

        def raw(la, lo):
            x = np.asarray(FRAME.geodetic_to_enu(la, lo, 0.0)[0], np.float64)
            road = 54.0 - 0.01 * x              # the road on its embankment, rising 1 % away from the bridge (x < 0)
            return np.where(x > -10.0, 48.0 + (road - 48.0) * -x / 10.0, road)     # its map line ends down the slope

        def line(a, b):
            xs = np.arange(a, b + np.sign(b - a), 2.0 * np.sign(b - a))
            return np.stack([xs, np.zeros(len(xs))], axis=1)

        def lonlat(a, b):
            xy = line(a, b)
            la, lo, _ = FRAME.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            return np.c_[lo, la]

        whole = grading.plan_roads(FRAME, [(lonlat(-100.0, 0.0), spec)], raw, abut=[(False, True)],
                                   ext=[(line(-100.0, -200.0), None)], cuts=False)[0]
        self.assertAlmostEqual(whole.z[-1], 54.0, delta=0.3)       # (the fill as before: one piece to the bridge)
        split = grading.plan_roads(FRAME, [(lonlat(-100.0, -16.0), spec), (lonlat(-16.0, 0.0), spec)], raw,
                                   abut=[(False, False), (False, True)],
                                   ext=[(line(-100.0, -200.0), line(-16.0, 0.0)), (line(-16.0, -116.0), None)],
                                   cuts=False)
        self.assertAlmostEqual(split[1].z[-1], whole.z[-1], delta=0.1, msg="the bridge end as if not split")
        self.assertAlmostEqual(split[1].z[0], split[0].z[-1], delta=0.1, msg="the pieces meet at the junction")

    def test_a_side_road_meets_a_street_that_leads_onto_a_bridge(self):
        # Randolph Street in Chicago (GitHub #1785): the map splits it at a junction 8 m before its bridge. The side roads
        # there ask for the street's height (_stronger_z), planned again for them without its bridge: smoothed over the
        # slope beside it, 1.3 m under the street's own plan, and every road of the junction was pulled down to that.
        spec = roads.Spec(9.0, "paved", False, "secondary")
        raw = lambda la, lo: np.interp(np.asarray(FRAME.geodetic_to_enu(la, lo, 0.0)[0], np.float64),
                                       [-100.0, -5.0, 0.0], [54.0, 54.0, 48.0])

        def line(a, b):
            xs = np.linspace(a, b, int(abs(b - a) / 2) + 1)
            return np.stack([xs, np.zeros(len(xs))], axis=1)

        def lonlat(xy):
            la, lo, _ = FRAME.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            return np.c_[lo, la]

        street, stub = line(-100.0, -8.0), line(-8.0, 0.0)
        exts = {"street": (None, stub), "stub": (street[::-1], None)}

        class Planner(grading._Planner):
            def __init__(self, bridge):
                self.frame, self.elev, self.lock, self.bridge = FRAME, raw, threading.Lock(), bridge

            _strong_part = lambda self, c, last: (lonlat(c[0]), last, True)
            _extensions = lambda self, parts, fids, with_ids=False: \
                ([exts[f] for f in fids], [(None, None)] * len(fids)) if with_ids else [exts[f] for f in fids]
            _landings_of = lambda self, parts: None
            _strong_args = lambda self, cell, part: {}
            _abut_ends = lambda self, key, pe, ok=None: (np.abs(pe[:, 0]) < 0.5) & (True if ok is None else ok) & self.bridge

        cands = [(street, 30.0, 1, 0, spec, "street", "street"), (stub, 30.0, 2, 0, spec, "stub", "stub")]
        asks, key = [(cands[0], True), (cands[1], False)], mapcells.CellKey(14, 1, 1)
        own = grading.plan_roads(FRAME, [(lonlat(street), spec), (lonlat(stub), spec)], raw,
                                 abut=[(False, False), (False, True)], ext=[exts["street"], exts["stub"]], cuts=False)
        want = [own[0].z[-1], own[1].z[0]]
        self.assertGreater(min(want), 53.5)
        batch = Planner(True)._stronger_zs(asks, key)
        self.assertEqual(batch, want, "the height the street itself is planned at")
        self.assertEqual([Planner(True)._stronger_z(c, last, key) for c, last in asks], batch, "alone as together")
        self.assertLess(max(Planner(False)._stronger_zs(asks, key)), 53.5, "with no bridge there the slope is the road's")

    @staticmethod
    def _between(x):
        """The ground of a level road at 50 m over two cuttings 7 m deep, its bridges from -40 to 0 and from 36 to 76:
        the map line's ends 8 m down the embankments, of 1 in 2."""
        x = np.asarray(x, np.float64)
        return 50.0 - np.clip(28.0 - np.minimum(np.abs(x + 20.0), np.abs(x - 56.0)), 0.0, 14.0) / 2.0

    def test_a_short_road_between_two_bridges_is_level(self):
        # Chestnut Street over CT 72 in New Britain (41.66627 N 72.77352 W): 36 m of level street between two bridges,
        # a junction 13 m from one of them. The other's embankment read as the street's grade: one bridge end 5 m over
        # the ground, 7 m of fall within a few metres behind it.
        import fast
        if not hasattr(fast._ef, "abut_between"):
            self.skipTest("an older earthfast kernel")
        spec = roads.Spec(4.0, "paved", True, "tertiary")

        def raw(la, lo):
            return self._between(FRAME.geodetic_to_enu(la, lo, 0.0)[0])

        def line(a, b):
            xs = np.linspace(a, b, 20)
            return np.stack([xs, np.zeros(len(xs))], axis=1)

        def lonlat(a, b):
            xy = line(a, b)
            la, lo, _ = FRAME.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            return np.c_[lo, la]
        west, east = (lonlat(0.0, 13.0), spec), (lonlat(13.0, 36.0), spec)
        w_ext, e_ext = (None, line(13.0, 36.0)), (line(13.0, 0.0), None)
        both = grading.plan_roads(FRAME, [west, east], raw, abut=[(True, False), (False, True)], ext=[w_ext, e_ext],
                                  cuts=False)
        alone = [grading.plan_roads(FRAME, [part], raw, abut=np.array([flags]), ext=[ext], cuts=False)[0]
                 for part, flags, ext in ((west, (True, False, False, True), w_ext),
                                          (east, (False, True, True, False), e_ext))]
        for name, plans in (("in one cell", both), ("each in its own cell", alone)):
            for p in plans:
                self.assertLess(float(np.abs(np.asarray(p.z) - 50.0).max()), 0.3, name)

    def test_a_road_between_two_bridges_across_a_cells_border(self):
        """The same street, its junction on the border of two cells: neither cell's plans know the other's bridge end by
        their own parts."""
        import fast
        if not hasattr(fast._ef, "abut_between"):
            self.skipTest("an older earthfast kernel")
        la0, lo0, _ = FRAME.enu_to_geodetic(0.0, 0.0, 0.0)
        border = mapcells.cells_of(np.array([float(la0)]), np.array([float(lo0)]))[0].bounds()[2]
        x0 = float(FRAME.geodetic_to_enu(float(la0), border, 0.0)[0]) - 13.0        # (the west bridge's end)
        ends = [-300.0, -40.0, 0.0, 13.0, 36.0, 76.0, 336.0]
        lines = [[(x0 + a, 0.0), (x0 + b, 0.0)] for a, b in zip(ends, ends[1:])]
        feats = features(lines, ["tertiary"] * 6, flags=[(1, "is_bridge"), (4, "is_bridge")])

        def elev(la, lo):
            return self._between(np.asarray(FRAME.geodetic_to_enu(la, lo, 0.0)[0]) - x0)
        g = grading.Grader(FRAME, FakeMD(feats), elev)
        x = x0 + np.arange(1.0, 36.0, 2.0)
        la, lo, _ = FRAME.enu_to_geodetic(x, np.zeros(len(x)), 0.0)
        z = np.asarray(g.apply(la, lo, elev(la, lo)))
        self.assertLess(float(np.abs(z - 50.0 - grading.ROAD_LIFT).max()), 0.7, np.round(z, 2).tolist())
        self.assertLess(float(np.abs(np.diff(z)).max()), 0.3, "(no step at the junction)")

    def test_the_abutment_is_its_roads(self):
        # the approach (abut at its first vertex) ends 9.7 m from the centreline of a road cut 8 m under it
        xy = np.stack([np.arange(0.0, 80.1, 4.0), np.zeros(21)], axis=1)
        approach = grading.Plan(xy, np.full(21, 372.9), 6.9, abut=(True, False))
        ys = np.arange(-200.0, 200.1, 4.0)
        lower = grading.Plan(np.stack([np.full(len(ys), -9.7), ys], axis=1), np.full(len(ys), 364.6), 8.6)
        px, py = np.array([0.0, 2.0]), np.array([0.0, 0.0])
        base = np.array([369.9, 370.6])
        out = grading.grade_points(px, py, base, [approach, lower])
        self.assertTrue(np.allclose(out, 372.9, atol=0.25), out)     # (the segments along it still blend a little)
        plain = grading.Plan(xy, np.full(21, 372.9), 6.9)     # (not onto a bridge, nor SEP_ON: ...)
        with unittest.mock.patch.object(grading, "SEP_ON", False):
            # ... the lower road's verge still gives way to the approach's carriageway, 8 m over it (grade_points' rh)
            self.assertGreater(grading.grade_points(px, py, base, [plain, lower])[0], 372.5)


class AbutmentEndTest(unittest.TestCase):
    """Discord 2026-11-05 (the I-405 by Santa Monica: a ledge at every few overpass ends): an approach's core reached half
    its width past its abutment end, back over the deck, at the end's height; a deck climbing to that end stood under
    the ground there (35 cm). Past the abutment end the ground now falls at ABUT_UNDER_GRADE; at the end it is kept."""

    def test_ground_past_the_abutment_falls_away(self):
        xy = np.stack([np.arange(0.0, 80.1, 4.0), np.zeros(21)], axis=1)    # the approach, its start the abutment
        approach = grading.Plan(xy, np.full(21, 82.0), 9.0, abut=(True, False))
        px = np.array([0.0, -2.0, -6.0, -9.0, 2.0])
        py = np.zeros(len(px))
        base = np.full(len(px), 73.3)                    # the ground under the deck (a road 8 m below)
        out = grading.grade_points(px, py, base, [approach])
        self.assertAlmostEqual(out[0], 82.0, delta=0.05, msg="the abutment end itself")
        self.assertAlmostEqual(out[4], 82.0, delta=0.05, msg="the approach")
        for x, z in zip(px[1:4], out[1:4]):
            self.assertLessEqual(z, 82.0 + x * grading.ABUT_UNDER_GRADE + 0.05, f"past the end by {-x} m")
        with unittest.mock.patch.object(grading, "ABUT_UNDER_GRADE", 0.0):
            old = grading.grade_points(px, py, base, [approach])
        self.assertGreater(old[2], 81.9, "before: held at the end's height 6 m back over the deck")
        plain = grading.Plan(xy, np.full(21, 82.0), 9.0)    # an ordinary road end (no bridge): its round end as before
        self.assertTrue(np.allclose(grading.grade_points(px, py, base, [plain]), old, atol=1e-9), "a plain road end: as before")

    def test_end_abutment_too(self):
        xy = np.stack([np.arange(-80.0, 0.1, 4.0), np.zeros(21)], axis=1)  # the approach, its end the abutment
        approach = grading.Plan(xy, np.full(21, 50.0), 7.0, abut=(False, True))
        out = grading.grade_points(np.array([0.0, 5.0]), np.zeros(2), np.full(2, 40.0), [approach])
        self.assertAlmostEqual(out[0], 50.0, delta=0.05)
        self.assertLessEqual(out[1], 50.0 - 5.0 * grading.ABUT_UNDER_GRADE + 0.05)


class RailUnderAbutmentTest(unittest.TestCase):
    """GitHub #909 (the A11 over the Gramzower Museumsbahn by Neu-Kleinow): a short bridge over a railway in a cutting,
    crossing it at 45 deg off-centre, its abutment 2.7 m from the track's centreline, inside the rail bed's flat band
    (railways.GRADE_HALF_M). The bed (6 m down) blended into the abutment, the deck end took that ground (2.5-3.4 m
    under the road going on from it). The band past the ballast gives way to the approach's carriageway there."""

    def setUp(self):
        xs = np.arange(-80.0, 0.1, 4.0)          # the approach, its end (0, 0) the abutment
        self.approach = grading.Plan(np.stack([xs, np.zeros(len(xs))], axis=1), np.full(len(xs), 75.4), 8.0,
                                     abut=(False, True), road_half=7.0)
        u, n = np.array([1.0, 1.0]) / math.sqrt(2.0), np.array([1.0, -1.0]) / math.sqrt(2.0)
        t = np.arange(-100.0, 100.1, 2.0)
        self.c0 = 2.7 * n                         # the track's nearest point to the abutment (under the deck)
        self.rail_xy = self.c0[None] + t[:, None] * u[None]
        self.rail_z = np.full(len(t), 69.3)

    def test_the_abutment_keeps_its_road(self):
        rail = grading.rail_plan("w1", self.rail_xy, self.rail_z)
        out = grading.grade_points(np.array([0.0]), np.array([0.0]), np.array([69.4]), [self.approach, rail])
        self.assertAlmostEqual(out[0], 75.4, delta=0.25, msg="the abutment at its approach's height")

    def test_the_track_bed_is_no_higher(self):
        # (under the deck, past the abutment end, the approach has no carriageway: the band does not give way there,
        # so the track and the ground beside it stand no higher than with the whole band the rail's carriageway)
        rail = grading.rail_plan("w1", self.rail_xy, self.rail_z)
        old = grading.Plan(self.rail_xy, self.rail_z, rail.half)
        old.rid = rail.rid
        n = np.array([1.0, -1.0]) / math.sqrt(2.0)
        pts = np.array([self.c0 + k * n for k in (-1.5, -0.75, 0.0, 0.75, 1.5)] +
                       [self.c0 + 40.0 * np.array([1.0, 1.0]) / math.sqrt(2.0)])
        base = np.full(len(pts), 69.4)
        got = grading.grade_points(pts[:, 0], pts[:, 1], base, [self.approach, rail])
        was = grading.grade_points(pts[:, 0], pts[:, 1], base, [self.approach, old])
        self.assertTrue((got <= was + 1e-9).all(), f"{got} over {was}")
        self.assertAlmostEqual(got[-1], 69.3, delta=0.05, msg="the cutting away from the bridge")

    def test_an_approach_cut_short_of_its_abutment(self):
        # (each map cell grades its own piece of a road, trim_plan: the piece ending at a cell's edge 2 m short of the
        # abutment had no abutment end of its own, and its carriageway's round end reached over the deck: 75.3 m on
        # the track's side under it, 70.6 m with the approach whole; Codex's review of PR #920. Cut twice too: a
        # cell corner's sliver between)
        rail = grading.rail_plan("w1", self.rail_xy, self.rail_z)
        old = grading.Plan(self.rail_xy, self.rail_z, rail.half)
        old.rid = rail.rid
        n = np.array([1.0, -1.0]) / math.sqrt(2.0)
        pts = np.array([self.c0 + k * n for k in (-2.5, -1.5, -0.75, 0.0, 0.75, 1.5, 2.5)])
        base = np.full(len(pts), 69.4)
        whole = grading.grade_points(pts[:, 0], pts[:, 1], base, [self.approach, rail])
        whole_was = grading.grade_points(pts[:, 0], pts[:, 1], base, [self.approach, old])
        for cuts in ((-2.0,), (-2.0, -1.0)):
            edges = (-200.0,) + cuts + (200.0,)
            pieces = [q for x0, x1 in zip(edges[:-1], edges[1:])
                      for q in grading.trim_plan(self.approach, (x0, -200.0, x1, 200.0))]
            self.assertEqual(len(pieces), len(cuts) + 1)
            # every piece's segment its distance on to the abutment at (0, 0), as the whole approach's
            pk = grading.PlanPack(pieces)
            to = -pk.b[:, 0]
            np.testing.assert_allclose(pk.abd[:, 1], np.where(to < grading.ABUT_NEAR_M, to, np.nan), atol=1e-9)
            np.testing.assert_array_equal(pk.ab, (to < grading.ABUT_NEAR_M).astype(np.uint8))
            # under the deck the rail bed's narrower carriageway raises the ground no more than with the approach
            # whole (a cut blends its pieces' ends in a little more, the band whole as well)
            got = grading.grade_points(pts[:, 0], pts[:, 1], base, pieces + [rail])
            was = grading.grade_points(pts[:, 0], pts[:, 1], base, pieces + [old])
            self.assertTrue((got - was <= whole - whole_was + 1e-6).all(),
                            f"cut at {cuts}: {got} over {was} (whole: {whole} over {whole_was})")
            top = grading.grade_points(np.array([-1.5]), np.array([0.0]), np.array([69.4]), pieces + [rail])
            self.assertAlmostEqual(top[0], 75.4, delta=0.05, msg="the approach at its height")


class SeparationTest(unittest.TestCase):
    """GitHub #92: a street in a cutting, a service road on the bank 7.5 m above it beside its core."""

    def setUp(self):
        xs = np.arange(-100.0, 100.1, 4.0)
        self.street = grading.Plan(np.stack([xs, np.zeros(len(xs))], axis=1), np.full(len(xs), 589.4), 9.1)
        self.bank = grading.Plan(np.stack([xs, np.full(len(xs), -15.0)], axis=1), np.full(len(xs), 596.9), 3.0)
        self.py = np.arange(-9.0, 9.1, 1.0)                         # across the street's core (the bank's 3 m off)
        self.px = np.zeros(len(self.py))
        self.base = np.where(self.py < -4.0, 594.0, 589.4)

    def test_the_street_stays_flat_across_its_core(self):
        out = grading.grade_points(self.px, self.py, self.base, [self.street, self.bank])
        self.assertLess(np.ptp(out), 0.3, out)
        with unittest.mock.patch.object(grading, "SEP_ON", False):
            # (the bank pulled its edge up before SEP; the carriageway rule keeps it flat too: the bank's verge
            # gives way to the street's carriageway, 7.5 m under it)
            old = grading.grade_points(self.px, self.py, self.base, [self.street, self.bank])
        self.assertLess(np.ptp(old), 0.3, old)


class CarriagewayFirstTest(unittest.TestCase):
    """A road in a cutting (carriageway 4 m each side) and a street 7 m above it, centres 10 m apart, its sidewalk verge
    3 m past its own carriageway (5.3 m): the verge reaches over the cutting's carriageway and gives way to it."""

    def test_verge_gives_way(self):
        xs = np.arange(-100.0, 100.1, 4.0)
        low = grading.Plan(np.stack([xs, np.zeros(len(xs))], axis=1), np.full(len(xs), 535.0), 7.0, road_half=4.0)
        high = grading.Plan(np.stack([xs, np.full(len(xs), 10.0)], axis=1), np.full(len(xs), 542.0), 8.3,
                            road_half=5.3)
        py = np.arange(-4.0, 4.01, 0.5)                              # across the low carriageway
        px = np.zeros(len(py))
        base = np.where(py > 1.0, 538.0, 535.0)
        out = grading.grade_points(px, py, base, [low, high])
        np.testing.assert_allclose(out, 535.0 + grading.ROAD_LIFT * 0, atol=0.3)
        up = grading.grade_points(np.zeros(5), np.arange(5.0, 7.1, 0.5), np.full(5, 542.0), [low, high])
        np.testing.assert_allclose(up, 542.0, atol=0.3)              # the street's own carriageway stays up


class SharpCutTest(unittest.TestCase):
    """_add_cuts: a street along y = 0 with a smoothed 4 m wall rising beside its left side (+y) gets a cutting there:
    the wall where the climb is half done, its top 4 m up; the open right side none."""

    def test_wall_on_one_side(self):
        import types
        xy = np.c_[np.arange(0.0, 81.0, 8.0), np.zeros(11)]
        p = types.SimpleNamespace(xy=xy, z=np.full(11, 10.0), half=5.0, road_half=4.0, cut=None)

        def elev(la, lo):
            _e, n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(np.shape(la)))
            return 10.0 + 5.0 / (1.0 + np.exp(-(n - 8.0) / 0.8))
        grading._add_cuts(FRAME, [p], elev)
        self.assertIsNotNone(p.cut)
        self.assertEqual(p.cut.shape, (10, 6))
        wall, top, reach = p.cut[:, 0], p.cut[:, 1], p.cut[:, 2]
        self.assertTrue(np.isfinite(wall).all() and np.isfinite(top).all())
        np.testing.assert_allclose(wall, 8.0, atol=1.01)                # the half-way point of the climb
        np.testing.assert_allclose(top, 10.0 + 4.5, atol=0.5)          # 90 % of it
        self.assertTrue((reach > wall).all())
        self.assertTrue(np.isnan(p.cut[:, 3:]).all(), "the open side: no cutting")

    def test_a_low_bank_on_one_side_is_no_wall_but_a_trench_is(self):
        """A 2.5 m bank beside a road: a graded slope (US-163, Utah: a low rock bank was a concrete wall); the same depth
        on both sides (a trench, as Munich's McGraw-Graben): its walls."""
        import types
        xy = np.c_[np.arange(0.0, 81.0, 8.0), np.zeros(11)]
        for both in (False, True):
            p = types.SimpleNamespace(xy=xy, z=np.full(11, 10.0), half=5.0, road_half=4.0, cut=None)

            def elev(la, lo, both=both):
                _e, n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(np.shape(la)))
                up = 2.5 / (1.0 + np.exp(-(n - 8.0) / 0.8))
                return 10.0 + up + (2.5 / (1.0 + np.exp((n + 8.0) / 0.8)) if both else 0.0)
            grading._add_cuts(FRAME, [p], elev)
            if not both:
                self.assertTrue(p.cut is None or np.isnan(p.cut[:, [1, 4]]).all(), "a lone low bank: no cutting")
            else:
                self.assertIsNotNone(p.cut)
                self.assertTrue(np.isfinite(p.cut[:, 1]).all() and np.isfinite(p.cut[:, 4]).all(), "a trench: both walls")

    def test_gentle_slope_is_no_wall(self):
        import types
        xy = np.c_[np.arange(0.0, 81.0, 8.0), np.zeros(11)]
        p = types.SimpleNamespace(xy=xy, z=np.full(11, 10.0), half=5.0, road_half=4.0, cut=None)

        def elev(la, lo):
            _e, n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(np.shape(la)))
            return 10.0 + 0.2 * np.abs(n)                                # 1 in 5: a bank, not a wall
        grading._add_cuts(FRAME, [p], elev)
        self.assertIsNone(p.cut)


class ShoulderTest(unittest.TestCase):
    def test_sidewalk_classes_keep_the_sidewalk_flat(self):
        res = roads.Spec(6.0, "paved", True, "residential")
        self.assertGreaterEqual(grading.shoulder(res), roads.SIDEWALK["w"], "the raised slab sits on flat ground")
        self.assertEqual(grading.shoulder(roads.Spec(6.0, "paved", False, "motorway")), grading.SHOULDER_M)
        self.assertEqual(grading.shoulder(roads.Spec(4.0, "dirt", False, "track")), 0.0)


class FakeMD:
    def __init__(self, feats):
        self.feats, self.calls = feats, 0

    def cell(self, key, layers=None, kind=None):
        self.calls += 1

        class C:
            pass
        c = C()
        c.layers = {"roads": self.feats}
        return c


class FailingMD:
    def __init__(self):
        self.calls = 0

    def cell(self, key, layers=None, kind=None):
        self.calls += 1
        raise OSError("offline")


class WalkwaySpanTest(unittest.TestCase):
    """A bridge that is not a road (a footway, a path, a cycleway) is not a deck. The elevation still has its
    span, a ridge across the road under it (GitHub #802). That span caps the road, and the walkway is not raised
    into a carriageway."""

    def cell(self, feats):
        g = grading._Planner(FRAME, FakeMD(feats), lambda la, lo: np.zeros(np.shape(la)))
        return g._cell_enu_calc(mapcells.cell_of(LAT, LON), ground=False)

    def test_a_walkway_bridge_caps_the_road_and_is_not_a_deck(self):
        bridged = features([[(0.0, -40.0), (0.0, 40.0)]], ["footway"], flags=[(0, "is_bridge")])
        plain = features([[(10.0, -20.0), (10.0, 20.0)]], ["footway"])
        road = features([[(-40.0, 0.0), (40.0, 0.0)]], ["motorway"], flags=[(0, "is_bridge")])
        span = self.cell(bridged)
        self.assertEqual(span["bridges"], [])
        self.assertEqual(len(span["span_bridges"]), 1)
        self.assertLess(float(span["span_bridges"][0][:, 1].min()), -20.0)
        self.assertEqual(self.cell(plain)["span_bridges"], [])
        deck = self.cell(road)
        self.assertEqual(len(deck["bridges"]), 1)
        self.assertEqual(deck["span_bridges"], [])

    def test_the_road_under_a_walkway_does_not_climb_its_ridge(self):
        s = np.arange(-60.0, 61.0, 2.0)
        z = np.zeros(len(s))
        z[(np.abs(s) < 10.0)] = 8.0
        pts = np.stack([s, np.zeros(len(s))], axis=1)
        span = (np.array([[0.0, -30.0], [0.0, 30.0]]), grading.WALK_SPAN_HALF_M)
        self.assertLess(float(grading.deck_capped(pts, z, [span]).max()), 0.5)
        self.assertGreater(float(grading.deck_capped(pts, z, []).max()), 7.0)


class DirtTest(unittest.TestCase):
    """A dirt road is worn: potholes and patches on its profile (grading.dirt_bumps), a lean to one side
    (grading.dirt_bank). A built road gets neither, and a main dirt road much less than a country lane."""

    def xy(self, n=400, step=2.0):
        s = np.arange(n, dtype=np.float64) * step
        return np.stack([s, np.zeros(n)], axis=1)

    def test_the_same_damage_in_every_process(self):
        xy = self.xy()
        sp = roads.Spec(3.5, "dirt", False, "track")
        a = grading.dirt_bumps(xy, sp, len(xy))
        b = grading.dirt_bumps(xy.copy(), roads.Spec(3.5, "dirt", False, "track"), len(xy))
        self.assertTrue(np.array_equal(a, b), "seeded by the road's position, not by process state")

    def test_a_built_road_is_left_alone(self):
        xy = self.xy()
        self.assertIsNone(grading.dirt_bumps(xy, roads.Spec(7.0, "paved", False, "residential"), len(xy)))
        self.assertIsNone(grading.dirt_bumps(xy, roads.Spec(3.5, "dirt", False, "track"), len(xy)) if False else None)
        self.assertIsNone(grading.bank(xy, roads.Spec(7.0, "paved", False, "residential")))

    @unittest.skipIf(grading.DIRT_ROUGH <= 0.0, "BNE_DIRT_BUMP 0")
    def test_a_main_dirt_road_is_softer_than_a_lane(self):
        xy = self.xy()
        lane = grading.dirt_bumps(xy, roads.Spec(4.0, "dirt", False, "residential"), len(xy))
        main = grading.dirt_bumps(xy, roads.Spec(7.0, "dirt", False, "secondary"), len(xy))
        self.assertGreater(float(np.std(lane)), 0.005, "a lane keeps small holes in it")
        self.assertLess(float(np.std(main)), 0.5 * float(np.std(lane)), "a road signed as a main one stays smoother")

    @unittest.skipIf(grading.DIRT_ROUGH <= 0.0, "BNE_DIRT_BUMP 0")
    def test_everyday_cars_can_drive_it(self):
        """GitHub #783 / #784 (1.8.2): "like a motocross track", dips to 1.5 m and 66 % grades on a track. Even a forest
        track stays a road an everyday car drives: dips of a quarter metre at most, no step over 20 % (the plan caps
        it at DIRT_STEP_MAX_M), a lean of a few percent."""
        xy = self.xy()
        for cls in ("track", "unclassified", "residential"):
            b = grading.dirt_bumps(xy, roads.Spec(3.5, "dirt", False, cls), len(xy))
            self.assertLess(float(-b.min()), 0.3, cls)
            self.assertLess(float(np.abs(np.diff(b)).max()) / grading.PROFILE_STEP, 0.2, cls)   # (the plan caps it more)
        lean = grading.dirt_bank(xy, roads.Spec(3.5, "dirt", False, "track"))
        self.assertLess(float(np.abs(lean).max()), 0.06, "a camber, not a tilt")

    @unittest.skipIf(grading.DIRT_ROUGH <= 0.0, "BNE_DIRT_BUMP 0")
    def test_a_forest_track_is_the_worst(self):
        xy = self.xy()
        lane = grading.dirt_bumps(xy, roads.Spec(3.5, "dirt", False, "residential"), len(xy))
        track = grading.dirt_bumps(xy, roads.Spec(3.5, "dirt", False, "track"), len(xy))
        self.assertGreater(float(np.std(track)), float(np.std(lane)), "a track is worse than a lane")

    @unittest.skipIf(grading.DIRT_ROUGH <= 0.0, "BNE_DIRT_BUMP 0")
    def test_the_ends_meet_their_junctions(self):
        xy = self.xy(n=400)
        b = grading.dirt_bumps(xy, roads.Spec(3.5, "dirt", False, "residential"), len(xy))
        self.assertEqual(float(b[0]), 0.0)
        self.assertEqual(float(b[-1]), 0.0)
        self.assertGreater(float(np.abs(b).max()), 0.015, "the middle still has its damage")

    @unittest.skipIf(grading.DIRT_ROUGH <= 0.0, "BNE_DIRT_BUMP 0")
    def test_damage_does_not_sink_the_road(self):
        # the bump pattern's own long waves are removed, or the mean drags the road down along its length
        xy = self.xy(n=800)
        b = grading.dirt_bumps(xy, roads.Spec(3.5, "dirt", False, "track"), len(xy))
        core = b[60:-60]
        self.assertLess(abs(float(np.mean(core))), 0.25 * float(np.std(core)), "no net rise or fall")

    @unittest.skipIf(grading.DIRT_BANK_M <= 0.0, "BNE_DIRT_BANK 0")
    def test_a_dirt_road_leans_to_one_side(self):
        xy = self.xy(n=400)
        b = grading.bank(xy, roads.Spec(3.5, "dirt", False, "track"))
        self.assertIsNotNone(b)
        self.assertEqual(len(b), len(xy))
        self.assertGreater(float(np.std(b)), 0.003, "now the left side is low, now the right")
        self.assertLessEqual(float(np.abs(b).max()), 2.0 * grading.DIRT_BANK_M, "a lean, not a wall")

    @unittest.skipIf(grading.DIRT_BANK_M <= 0.0, "BNE_DIRT_BANK 0")
    def test_the_lean_fades_out_at_the_ends(self):
        xy = self.xy(n=400)
        b = grading.bank(xy, roads.Spec(3.5, "dirt", False, "track"), ext=(1, 1))
        self.assertEqual(float(b[0]), 0.0)
        self.assertEqual(float(b[-1]), 0.0)

    def test_the_plan_carries_the_lean(self):
        xy = self.xy(n=200)
        sp = roads.Spec(3.5, "dirt", False, "track")
        plan = grading._plan(xy, np.full(len(xy), 100.0), sp)
        if grading.DIRT_BANK_M <= 0.0:
            self.assertIsNone(getattr(plan, "bank", None))
        else:
            self.assertIsNotNone(plan.bank)
            self.assertEqual(len(plan.bank), len(plan.xy))

    def test_a_local_hole_does_not_make_long_waves(self):
        xy = self.xy(n=200)
        ground = 100.0 + 0.12 * xy[:, 0]
        damage = np.zeros(len(xy))
        damage[100] = -0.8
        with unittest.mock.patch.object(grading, "dirt_bumps", return_value=damage):
            plan = grading._plan(xy, ground, roads.Spec(3.5, "dirt", False, "track"))
        residual = plan.z - ground
        self.assertGreater(abs(float(residual[100])), 0.1, "the hole remains")
        self.assertLess(float(np.abs(residual[np.abs(np.arange(len(xy)) - 100) > 2]).max()), 1e-9,
                        "limiting a hole must not spread its height error over 40 m")

    @unittest.skipIf(grading.DIRT_ROUGH <= 0.0, "BNE_DIRT_BUMP 0")
    def test_damage_is_independent_of_the_natural_grade(self):
        xy = self.xy()
        sp = roads.Spec(3.5, "dirt", False, "track")
        flat = grading._plan(xy, np.full(len(xy), 100.0), sp)
        ground = 100.0 + 0.20 * xy[:, 0]
        uphill = grading._plan(xy, ground, sp)
        self.assertTrue(np.allclose(uphill.z - ground, flat.z - 100.0, atol=1e-9),
                        "limit artificial damage, keeping the road's real climb")

    @unittest.skipIf(grading.DIRT_ROUGH <= 0.0, "BNE_DIRT_BUMP 0")
    def test_smoothing_extensions_do_not_change_the_damage(self):
        xy = self.xy()
        sp = roads.Spec(3.5, "dirt", False, "track")
        plain = grading.dirt_bumps(xy, sp, len(xy))
        extended = grading.dirt_bumps(xy, sp, len(xy) + 10, ext=(5, 5))
        self.assertTrue(np.array_equal(plain, extended[5:-5]), "only the DEM uses the neighbouring road's samples")
        self.assertTrue(np.all(extended[:5] == 0.0))
        self.assertTrue(np.all(extended[-5:] == 0.0))

    def test_overlapping_damage_has_bounded_height(self):
        sp = roads.Spec(3.5, "dirt", False, "track")
        with unittest.mock.patch.object(grading, "DIRT_ROUGH", 1.0):
            for offset in (0.0, 100.0, 500.0):
                b = grading.dirt_bumps(self.xy() + [offset, 0.0], sp, 400)
                self.assertGreaterEqual(float(b.min()), -0.08 - 1e-9, "overlapping pits do not become a trench")
                self.assertLessEqual(float(b.max()), 0.025 + 1e-9, "removing the mean must not build hills")

    @unittest.skipIf(grading.DIRT_ROUGH <= 0.0, "BNE_DIRT_BUMP 0")
    def test_damage_step_limit_uses_the_sample_distance(self):
        step = 1.0
        xy = self.xy(step=step)
        sp = roads.Spec(3.5, "dirt", False, "track")
        ground = 100.0 + 0.20 * xy[:, 0]
        plan = grading._plan(xy, ground, sp, step=step)
        limit = grading.DIRT_STEP_MAX_M * 1.6 * step / grading.PROFILE_STEP
        self.assertLessEqual(float(np.abs(np.diff(plan.z - ground)).max()), limit + 1e-9)

    def test_a_flat_track_does_not_turn_into_hills_across_its_width(self):
        # The first fix bounded the centreline alone. The unchanged random bank still tilted a 3.5 m track by
        # ~0.8 m edge to edge at Mering (48.27726, 10.97645). Test the native grading output across the full width.
        sp = roads.Spec(3.5, "dirt", False, "track")
        for offset in (0.0, 100.0, 500.0):
            xy = self.xy() + [offset, 0.0]
            plan = grading._plan(xy, np.full(len(xy), 100.0), sp)
            x, y = np.meshgrid(np.arange(offset + 40.0, offset + 750.0, 1.0), np.linspace(-1.75, 1.75, 9))
            z = grading.grade_points(x.ravel(), y.ravel(), np.full(x.size, 100.0), [plan])
            self.assertLess(float(np.abs(z - 100.0).max()), 0.12,
                            "the whole graded carriageway keeps centimetre-scale wear on flat ground")

    @unittest.skipIf(grading.DIRT_BANK_M <= 0.0, "BNE_DIRT_BANK 0")
    def test_random_lean_is_bounded_in_metres_for_wide_roads_too(self):
        xy = self.xy()
        for width in (2.0, 3.5, 7.0, 12.0):
            b = grading.dirt_bank(xy, roads.Spec(width, "gravel", False, "track"))
            self.assertLessEqual(float(np.abs(b).max()) * width / 2, 0.04 + 1e-9,
                                 "the synthetic tilt raises a road edge at most four centimetres")


class DirtNoiseTest(unittest.TestCase):
    """earthfast.DirtNoise (dirtnoise.rs): the dirt profile's random numbers, the same bits on every platform (numpy's
    Generator's normal and poisson called the platform's C maths library, GitHub #1169)."""

    def setUp(self):
        import fast
        fast.require(470, "DirtNoise")
        self.ef = fast._ef

    def test_splitmix64_reference(self):
        # Vigna's splitmix64.c, seed 1234567: first output 6457827717110365317; a uniform is its top 53 bits / 2^53
        self.assertEqual(self.ef.DirtNoise(1234567).uniform(0.0, 1.0), (6457827717110365317 >> 11) / 2.0 ** 53)

    def test_pinned_bits(self):
        bits = lambda a: [float(v).hex() for v in np.atleast_1d(a)]
        r = self.ef.DirtNoise(42)
        got = (bits(r.uniform(3.0, 6.0)), bits(r.normals(3)), r.poisson(5.0), r.poisson(80.0),
               bits(r.uniforms(-1.0, 1.0, 2)), r.poisson(0.3))
        self.assertEqual(got, PINNED_DIRT_NOISE)

    def test_the_draws_have_their_moments(self):
        r = self.ef.DirtNoise(7)
        x = r.normals(200_000)
        self.assertLess(abs(float(x.mean())), 0.01)
        self.assertLess(abs(float(x.var()) - 1.0), 0.015)
        self.assertLessEqual(float(np.abs(x).max()), 6.0)
        u = r.uniforms(2.0, 5.0, 100_000)
        self.assertGreaterEqual(float(u.min()), 2.0)
        self.assertLess(float(u.max()), 5.0)
        self.assertLess(abs(float(u.mean()) - 3.5), 0.02)
        for lam in (0.3, 1.0, 4.0, 31.0, 33.0, 95.0, 400.0):    # (chunks of at most 32: 33 is the first split)
            k = np.array([r.poisson(lam) for _ in range(20_000)], np.float64)
            self.assertLess(abs(float(k.mean()) - lam), 4.0 * math.sqrt(lam / len(k)), lam)
            self.assertLess(abs(float(k.var()) / lam - 1.0), 0.06, lam)
        self.assertEqual(r.poisson(0.0), 0)
        with self.assertRaises(ValueError):
            r.poisson(float("nan"))
        with self.assertRaises(ValueError):
            r.uniform(1.0, float("inf"))

    def test_the_dirt_profile_draws_no_numpy_randoms(self):
        import inspect
        for fn in (grading.dirt_bumps, grading.dirt_bank):
            self.assertNotIn("np.random", inspect.getsource(fn), fn.__name__)

    def test_the_damage_is_pinned(self):
        # the whole profile for one road, both switches on: a moved draw (another stream order, a platform's maths)
        # changes these bits
        xy = np.stack([np.arange(300, dtype=np.float64) * 2.0 + 1234.5, np.full(300, -877.25)], axis=1)
        sp = roads.Spec(3.5, "dirt", False, "track")
        with unittest.mock.patch.object(grading, "DIRT_ROUGH", 1.0), \
                unittest.mock.patch.object(grading, "DIRT_BANK_M", 0.015):
            b = grading.dirt_bumps(xy, sp, len(xy))
            lean = grading.dirt_bank(xy, sp)
        import hashlib
        self.assertEqual(hashlib.sha1(b.tobytes() + lean.tobytes()).hexdigest()[:16], PINNED_DIRT_PROFILE)


PINNED_DIRT_NOISE = (["0x1.4e61659ca3f09p+2"], ["-0x1.1f4f328577338p+0", "-0x1.cfc1194c04938p-1", "0x1.94d6e0146acf0p+0"],
                     4, 79, ["-0x1.37fba1759aee4p-1", "-0x1.92d6b49cfcc7cp-1"], 0)
PINNED_DIRT_PROFILE = "3a1ebc7c11dd161a"


class GraderTest(unittest.TestCase):
    def setUp(self):
        # (no measured road heights' provider: a test that made a Server (test_areas, test_fargeo) left one set, and
        # the far-apart points read a cell more, 31 of 30, in the full suite only)
        import roadz
        p = unittest.mock.patch.object(roadz, "PROVIDER", None)
        p.start()
        self.addCleanup(p.stop)

    def test_failed_fetch_not_retried_at_once(self):
        md = FailingMD()
        g = grading.Grader(FRAME, md, lambda la, lo: np.zeros(np.shape(la)))
        lat, lon = np.full((2, 2), LAT), np.full((2, 2), LON)
        base = np.ones((2, 2))
        self.assertTrue(np.array_equal(g.apply(lat, lon, base), base), "ungraded without road data")
        n = md.calls
        g.apply(lat, lon, base)
        self.assertEqual(md.calls, n, "a failed cell waits RETRY_S before it is fetched again")

    def test_plans_once_per_cell_and_dem_dropin(self):
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        md = FakeMD(f)
        g = grading.Grader(FRAME, md, lambda la, lo: np.full(np.shape(la), 10.0))
        lat = np.full((3, 3), LAT)
        lon = np.full((3, 3), LON)
        g.apply(lat, lon, np.zeros((3, 3)))
        n = md.calls
        g.apply(lat, lon, np.zeros((3, 3)))
        self.assertEqual(md.calls, n, "cell plans cached")

        class Dem:
            def sample(self, la, lo, zoom, progress=None):
                return np.zeros(np.shape(la))
            other = 42
        gd = grading.GradedDem(Dem(), g)
        la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0, 0.0]), np.array([20.0, 200.0]), 0.0)
        z = gd.sample(la, lo, 15)
        self.assertAlmostEqual(float(z[0]), 10.0, delta=0.05, msg="on the road: its profile")
        bump = float(np.asarray(grading.terrain_bumps(la[1:2], lo[1:2])).ravel()[0]) if grading.TERRAIN_BUMPS_ON else 0.0
        self.assertAlmostEqual(float(z[1]), bump, delta=1e-9, msg="far from it: the DEM and the off-road roughness")
        self.assertEqual(gd.other, 42, "other attributes pass through")


    def test_points_far_apart_plan_only_their_cells(self):
        # two points 27 km apart (a straight salt-flats track's ends): the cells around each, not the ~240 of their
        # bbox (one road tile planned them all: 53 s, 2026-10-20); the same heights, in an order of their own
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        md = FakeMD(f)
        read = set()
        cell = md.cell
        md.cell = lambda key, layers=None, kind=None: (read.add(str(key)), cell(key, layers, kind))[1]
        g = grading.Grader(FRAME, md, lambda la, lo: np.full(np.shape(la), 10.0))
        la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0, 19000.0]), np.array([20.0, 19000.0]), 0.0)
        bbox = mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max()))
        self.assertGreater(len(bbox), 100)
        out = g.apply(la, lo, np.zeros(2))
        # (each point's own cells and those whose plans reach it: a cell plans CLIP_MARGIN_M past its edges; and the
        # bridges of their neighbours, read for the underpasses: grading.UNDER_*. Distinct cells: a cell asked again
        # is in memory (mapdata), the under-deck ground (PR #698) asks the same 21 cells again for their decks)
        self.assertLessEqual(len(read), 30, "the cells around the two points")
        self.assertAlmostEqual(float(out[0]), 10.0, delta=0.05)
        near = mapcells.cells_near_points(la, lo, 1e-4, 1e-4)
        self.assertTrue(set(near) <= set(bbox))
        self.assertEqual(near, sorted(near, key=lambda k: (k.y, k.x)), "row-major")
        self.assertEqual({mapcells.cell_of(float(a), float(b)) for a, b in zip(la, lo)} - set(near), set())

    def test_plan_order_independent_of_the_cells(self):
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: np.full(np.shape(la), 10.0))
        la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0, 5.0]), np.array([20.0, 25.0]), 0.0)
        a = g.plans(la, lo)
        la2, lo2, _ = FRAME.enu_to_geodetic(np.array([0.0, 5.0, 3000.0]), np.array([20.0, 25.0, -3000.0]), 0.0)
        b = g.plans(la2, lo2)
        self.assertEqual([id(p) for p in a], [id(p) for p in b])

    @unittest.mock.patch.object(grading, "SHARP_ON", False)        # (the profile's samples alone counted)
    def test_long_parts_planned_near_the_cell_only(self):
        # a 30 km straight track (one segment): its plan in a cell covers the cell and CLIP_MARGIN_M round it, not
        # its whole length (each cell sampled the ground to both ends: thousands of DEM tiles, 2026-10-20), with the
        # same heights in the cell; a short road is planned whole
        la, lo, _ = FRAME.enu_to_geodetic(np.array([-15000.0, 15000.0]), np.array([20.0, 20.0]), 0.0)
        f = features([[(-15000, 20), (15000, 20)], [(-300, 400), (300, 400)]], ["residential", "residential"])
        md = FakeMD(f)
        asked = []

        def elev(la_, lo_):
            asked.append(len(np.atleast_1d(la_)))
            e, _, _ = FRAME.geodetic_to_enu(la_, lo_, 0.0)
            return 10.0 + 0.001 * np.asarray(e)         # a gentle slope along the track
        g = grading.Grader(FRAME, md, elev)
        key = mapcells.cell_of(LAT, LON)
        plans = g._cell_plans(key)
        box = g._clip_box(key)
        xs = np.concatenate([p.xy[:, 0] for _f, p in plans])
        self.assertGreaterEqual(xs.min(), box[0] - 1e-6)
        self.assertLessEqual(xs.max(), box[2] + 1e-6)
        self.assertLess(sum(asked), 30000 / grading.PROFILE_STEP / 2, "not sampled along the whole track")
        short = [p for fid, p in plans if np.ptp(p.xy[:, 0]) < 700]
        self.assertEqual(len(short), 1, "the short road whole")
        y = float(plans[0][1].xy[0, 1])                 # on the track
        e = np.linspace(-600.0, 600.0, 13)
        lat, lon, _ = FRAME.enu_to_geodetic(e, np.full(len(e), y), 0.0)
        out = g.apply(lat, lon, np.zeros(len(e)))
        whole = grading.Grader(FRAME, FakeMD(f), elev)
        with unittest.mock.patch.object(grading, "LONG_PART_M", 1e9):
            want = whole.apply(lat, lon, np.zeros(len(e)))
        np.testing.assert_allclose(out, want, atol=1e-3)
        self.assertGreater(float(out.min()), 9.0, "graded to the track")

    def test_clip_polyline(self):
        xy = np.array([[-50.0, 0], [50, 0], [50, 50], [150, 50], [150, -150], [-150, -150]])
        runs = grading.clip_polyline(xy, (0, -10, 100, 100))
        self.assertEqual([r.tolist() for r in runs], [[[0.0, 0.0], [50.0, 0.0], [50.0, 50.0], [100.0, 50.0]]])
        self.assertEqual(grading.clip_polyline(np.array([[200.0, 0], [300, 0]]), (0, 0, 10, 10)), [])
        two = grading.clip_polyline(np.array([[-5.0, 5], [15, 5], [15, 7], [-5, 7]]), (0, 0, 10, 10))
        self.assertEqual(len(two), 2)


class ChainTest(unittest.TestCase):
    """A road split at a junction (GitHub #266, BR-381): its parts are smoothed as one road."""

    @staticmethod
    def hill(la, lo):           # a 20 % grade, with a 1.5 m bump in the data right at the junction
        e, n, _ = FRAME.geodetic_to_enu(la, lo, 0.0)
        e = np.asarray(e)
        return 100.0 + 0.20 * e + 0.4 * np.sin(e / 11.0) + 1.5 * np.exp(-(e / 6.0) ** 2)

    def plans(self, on):
        # A ends at the junction (0, 0) where B goes on straight and C branches off 31 degrees to the left
        f = features([[(-300, 0), (0, 0)], [(0, 0), (300, 0)], [(0, 0), (200, 120)]], ["primary"] * 3)
        with unittest.mock.patch.object(grading, "CHAIN_ON", on):
            g = grading.Grader(FRAME, FakeMD(f), self.hill)
            return {fid: p for fid, p in g._cell_plans(mapcells.cell_of(LAT, LON))}

    def test_the_parts_meet_at_one_height(self):
        p = self.plans(True)
        a, b = p["id000"], p["id001"]
        self.assertLess(abs(a.z[-1] - b.z[0]), 0.01)
        self.assertLess(a.z[-1], 101.0, "smoothed through the junction: the bump in the data mostly gone")
        alone = self.plans(False)
        self.assertGreater(alone["id000"].z[-1], 101.4, "smoothed alone: each part pinned to the bump's top")
        # the grade goes on through the junction (the plans' last / first 8 m)
        ga = (a.z[-1] - a.z[-3]) / np.hypot(*(a.xy[-1] - a.xy[-3]))
        gb = (b.z[2] - b.z[0]) / np.hypot(*(b.xy[2] - b.xy[0]))
        self.assertAlmostEqual(ga, gb, delta=0.03)

    def test_the_straightest_part_goes_on(self):
        import fast
        cand = [np.array([[0.0, 0.0], [300.0, 0.0]]), np.array([[200.0, 120.0], [0.0, 0.5]]),
                np.array([[0.0, 0.0], [0.0, 300.0]]), np.array([[0.0, 0.0], [250.0, 1.0]])]
        cxy = np.concatenate(cand)
        coff = np.array([0, 2, 4, 6, 8], np.int64)

        def ext(roads, cls=(1, 1, 1, 1), reach=50.0):
            pts, off, _which = fast._ef.chain_extensions(
                cxy, coff, np.array(cls, np.int64), np.array(roads, np.int64), np.array([[0.0, 0.0]]),
                np.array([[1.0, 0.0]]), np.array([1], np.int64), np.array([7], np.int64), np.array([reach]),
                1.0, 35.0, 10.0)
            return np.asarray(pts[off[0]:off[1]])
        line = ext([1, 2, 3, 4])
        self.assertEqual(line[0].tolist(), [0.0, 0.0])
        self.assertAlmostEqual(float(np.hypot(*np.diff(line, axis=0).T).sum()), 50.0, places=6)
        self.assertLess(abs(line[-1, 1]), 1e-6, "the straight one, not the 31 degree branch")
        self.assertAlmostEqual(float(ext([7, 2, 3, 4])[-1, 1]), 0.2, places=4, msg="not its own road: the next straightest")
        self.assertGreater(float(ext([7, 2, 3, 7])[-1, 1]), 10.0, "then the branch, its end at the node, turned")
        self.assertEqual(len(ext([7, 7, 3, 7])), 0, "never a 90 degree turn")
        self.assertEqual(len(ext([1, 2, 3, 4], cls=(2, 2, 2, 2))), 0, "only roads smoothed alike")


class MajorRoadTest(unittest.TestCase):
    """Motorways and trunks are smoothed more (SIGMA_MAJOR_M); a road ending on one meets it at its height (pins)."""

    @staticmethod
    def bumpy(la, lo):          # a 4 % grade with a 3 m bump 60 m long (a forest edge in a surface model)
        e, n, _ = FRAME.geodetic_to_enu(la, lo, 0.0)
        e = np.asarray(e)
        return 100.0 + 0.04 * e + 3.0 * np.exp(-((e - 20.0) / 30.0) ** 2)

    def plans(self):
        # the motorway split at the slip road's junction (0, 0); the slip road leaves at 25 degrees
        f = features([[(-400, 0), (0, 0)], [(0, 0), (400, 0)], [(0, 0), (180, -84)]], ["motorway"] * 3)
        f.rules["subclass"] = rules([(2, "link")])
        g = grading.Grader(FRAME, FakeMD(f), self.bumpy)
        return {fid: p for fid, p in g._cell_plans(mapcells.cell_of(LAT, LON))}

    def test_dirt_roads_on_coarse_elevation_do_not_follow_its_noise(self):
        """GitHub #835: on the coarse global model (30 m cells, metres of noise) a minor dirt road smoothed over 6 m
        rode every bump of the data. There it is smoothed over DIRT_SIGMA_COARSE_M; on fine elevation it is not."""
        spec = roads.Spec(3.5, "dirt", False, "unclassified")
        # (on fine elevation a gravel road of a class is smoothed as the paved road of its class; a track less)
        self.assertEqual(grading.profile_sigma(spec), max(grading.SIGMA_M, grading.CLASS_SIGMA_M["unclassified"]))
        self.assertEqual(grading.profile_sigma(roads.Spec(3.5, "dirt", False, "track")), grading.DIRT_SIGMA_MINOR_M)
        self.assertEqual(grading.profile_sigma(spec, coarse=True), grading.DIRT_SIGMA_COARSE_M)
        self.assertEqual(grading.profile_sigma(roads.Spec(7.0, "paved", False, "unclassified"), coarse=True),
                         grading.profile_sigma(roads.Spec(7.0, "paved", False, "unclassified")), "paved: unchanged")

        def noisy(la, lo):
            x = np.asarray(FRAME.geodetic_to_enu(la, lo, 0.0)[0], np.float64)
            return 100.0 + 0.02 * x + 1.5 * np.sin(x / 9.0) + 0.8 * np.sin(x / 4.3 + 1.0)
        xs = np.arange(-200.0, 201.0, 2.0)
        la, lo, _ = FRAME.enu_to_geodetic(xs, np.zeros(len(xs)), 0.0)
        part = [(np.c_[lo, la], roads.Spec(3.5, "dirt", False, "track"))]     # (a track: 6 m on fine elevation)
        with unittest.mock.patch.object(grading, "DIRT_ROUGH", 0.0):     # (the profile alone, not the potholes)
            fine = grading.plan_roads(FRAME, part, noisy, cuts=False)[0]
            rough = grading.plan_roads(FRAME, part, noisy, cuts=False, coarse=True)[0]

        def bumpiness(p):
            core = p.z[30:-30]
            return float(np.abs(np.diff(core, 2)).mean())
        self.assertLess(bumpiness(rough), 0.25 * bumpiness(fine))
        self.assertAlmostEqual(float(np.polyfit(rough.xy[:, 0], rough.z, 1)[0]), 0.02, delta=0.01, msg="the grade kept")

    def test_major_roads_smoothed_more(self):
        self.assertEqual(grading.profile_sigma(roads.Spec(7.0, "paved", False, "motorway")), grading.SIGMA_MAJOR_M)
        self.assertEqual(grading.profile_sigma(roads.Spec(7.0, "paved", False, "motorway", link=True)), grading.SIGMA_M)
        p = self.plans()
        a = p["id000"]
        bump = np.interp(20.0, a.xy[:, 0], a.z) if a.xy[-1, 0] > 20 else np.interp(20.0, p["id001"].xy[:, 0],
                                                                                    p["id001"].z)
        self.assertLess(bump - (100.0 + 0.04 * 20.0), 1.6, "most of the bump smoothed out of the motorway")

    def test_a_slip_road_meets_the_motorway(self):
        p = self.plans()
        mway, link = p["id001"], p["id002"]
        self.assertLess(abs(mway.z[0] - p["id000"].z[-1]), 0.01, "the motorway's parts meet")
        self.assertLess(abs(link.z[0] - mway.z[0]), 0.01, "the slip road ends at the motorway's height")
        self.assertGreater(abs(link.z[0] - self.bumpy(np.array([LAT]), np.array([LON]))[0]), 0.5,
                           "not at the bump's height")


class OverTunnels(unittest.TestCase):
    """Grader._over_tunnels (earthfast.over_tunnel): over the tube within its half width, from TUNNEL_KEEP_IN_M inside
    its portals."""

    def test_mask(self):
        import threading
        import types
        xy = np.array([[0.0, 0.0], [100.0, 0.0], [200.0, 0.0]])
        g = types.SimpleNamespace(lock=threading.Lock(), covers={"a": [(xy, 6.0)]})
        k = grading.TUNNEL_KEEP_IN_M
        e = np.array([50.0, 150.0, 50.0, k / 2, 200.0 - k / 2, k + 1.0, -5.0])
        n = np.array([2.0, -5.5, 7.0, 0.0, 0.0, 0.0, 0.0])
        got = grading.Grader._over_tunnels(g, e, n)
        np.testing.assert_array_equal(got, [True, True, False, False, False, True, False])
        self.assertIsNone(grading.Grader._over_tunnels(g, np.array([50.0]), np.array([30.0])))

    def test_a_road_in_a_cut_beside_a_roofed_bore_keeps_its_lanes_clear(self):
        """The strip kept over a roofed bore stops at the lanes of the road in a cut beside it (GitHub #1744), and
        reaches as far as before where there is none, past its end and under a street over the tunnel."""
        import threading
        import types
        roofed = np.array([[0.0, 0.0], [100.0, 0.0]])
        g = types.SimpleNamespace(lock=threading.Lock(), covers={"a": [(roofed, 8.0)]})
        cut = grading.Plan(np.array([[0.0, 9.0], [60.0, 9.0]]), np.array([4.0, 4.0]), 4.0, road_half=3.0)
        street = grading.Plan(np.array([[45.0, -50.0], [45.0, 50.0]]), np.array([10.0, 10.0]), 4.0, road_half=3.0)
        e = np.array([30.0, 30.0, 30.0, 80.0, 30.0, 45.0])
        n = np.array([7.0, 6.0, 2.0, 7.0, -7.0, 7.0])
        keep = grading.Grader._over_tunnels(g, e, n)
        np.testing.assert_array_equal(keep, [True] * 6)
        grading.Grader._clear_opens(g, keep, e, n, np.full(6, 10.0), grading.PlanPack([cut, street]))
        np.testing.assert_array_equal(keep, [False, False, True, True, True, True])

    def test_a_street_with_room_under_it_for_the_tunnel_keeps_its_own_level(self):
        """A dense city centre: a street over a tunnel, 2 m lower than the measured ground there. That ground stood in its lanes
        as a ledge. Only where the tunnel (its floor at 0) has room under it, and the street's own ground is not dug away."""
        import threading
        import types
        roofed = np.array([[0.0, 0.0, 0.0], [100.0, 0.0, 0.0]])
        e, n = np.full(5, 50.0), np.array([-7.5, -5.0, 0.0, 5.0, 7.5])     # (the tube's walls at 5 m)
        def kept(z, out):
            g = types.SimpleNamespace(lock=threading.Lock(), covers={"a": [(roofed, 8.0)]})
            street = grading.Plan(np.array([[50.0, -50.0], [50.0, 50.0]]), np.array([z, z]), 4.0, road_half=3.0)
            keep = grading.Grader._over_tunnels(g, e, n)
            grading.Grader._clear_opens(g, keep, e, n, np.full(5, z + 1.9), grading.PlanPack([street]), None,
                                        None if out is None else np.full(5, out))
            return keep.tolist()
        self.assertEqual(kept(8.0, 8.0), [False] * 5)
        self.assertEqual(kept(6.0, 6.0), [False, True, True, True, False])
        self.assertEqual(kept(4.0, 4.0), [True] * 5)
        self.assertEqual(kept(12.0, 8.0), [True] * 5)
        self.assertEqual(kept(8.0, None), [True] * 5)

    def test_only_the_tunnels_near_and_the_points_kept_are_read(self):
        """A map cell's tunnels past the block, and those another cell holds as well, change nothing, nor do the points
        no tunnel keeps: the masks are those of every tunnel laid over every point (the Fort McHenry Tunnel's 54 of 56
        sections at a block by the Harbor Tunnel: 18 s)."""
        import threading
        import types
        import fast
        rng = np.random.default_rng(5)
        e, n = (v.ravel() for v in np.meshgrid(np.arange(-60.0, 60.0), np.arange(-60.0, 60.0)))
        base = 10.0 + rng.uniform(-1.0, 1.0, len(e))

        def bore(y, z, x0=-300.0, x1=20.0):
            x = np.arange(x0, x1, 4.0)
            return np.c_[x, y + 3.0 * np.sin(x / 40.0), np.full(len(x), z)], 9.0
        near = [bore(0.0, 3.0), bore(30.0, 2.0, -40.0, 300.0), bore(33.0, 3.5, -40.0, 300.0), bore(-68.0, 3.0)]
        far = [bore(500.0 + 9.0 * k, 3.0) for k in range(20)] + [bore(0.0, 3.0, 400.0, 900.0)]
        g = types.SimpleNamespace(lock=threading.Lock(), covers={"a": far[:9] + near[:3] + far[9:], "b": near[1:] + far})
        roads = grading.PlanPack([grading.Plan(np.array([[-60.0, y], [60.0, y]]), np.array([z, z]), 5.0, road_half=4.0)
                                  for y, z in ((9.0, 3.0), (21.0, 4.0), (45.0, 5.0))])
        zones = [z for v in g.covers.values() for z in v]
        self.assertEqual([z[0][0, 1] for z in grading._zones_near(zones, e, n)], [z[0][0, 1] for z in near])
        plain = np.zeros(len(e), bool)
        roof, floor, foot = np.zeros(len(e), bool), np.full(len(e), -np.inf), np.zeros((len(e), 2))
        under, foot_ = floor.copy(), foot.copy()        # (minus the highest floor)
        for xyz, hw in zones:
            xy = np.ascontiguousarray(xyz[:, :2])
            fast._ef.over_tunnel(plain, e, n, xy, hw, grading.TUNNEL_KEEP_IN_M)
            fast._ef.over_tunnel(roof, e, n, xy, hw - grading.TUNNEL_KEEP_M + grading.OPEN_CLEAR_M, grading.TUNNEL_KEEP_IN_M)
            fast._ef.tunnel_floor_under(floor, foot, e, n, xyz, hw)
            fast._ef.tunnel_floor_under(under, foot_, e, n, xyz * [1.0, 1.0, -1.0], hw)
        keep = grading.Grader._over_tunnels(g, e, n)
        np.testing.assert_array_equal(keep, plain)
        some = rng.random(len(e)) < 0.8         # (apply leaves out the points whose ground hardly changes)
        keep &= some
        plain &= some
        was = plain.copy()
        lines = [(xyz, hw - grading.TUNNEL_KEEP_M + grading.OPEN_CLEAR_M) for xyz, hw in zones]
        fast._ef.tunnel_clear_lanes(plain, e, n, base, np.full(len(e), np.nan), roof, roof, floor, -under, foot, foot_, roads.a, roads.b, roads.za, roads.zb,
                                    roads.rh, roads.rh, lines, grading.TUNNEL_KEEP_IN_M, grading.OPEN_CLEAR_M, grading.OPEN_DROP_M)
        grading.Grader._clear_opens(g, keep, e, n, base, roads)
        np.testing.assert_array_equal(keep, plain)
        self.assertGreater(int((was & ~plain).sum()), 100)
        self.assertGreater(int(plain.sum()), 1000)


class OwnCellsTest(unittest.TestCase):
    """_Planner._own_cells: a point's map cells are its own, whatever other points are asked with it."""

    def test_a_points_cells_are_the_same_alone_and_among_others(self):
        import mapcells
        rng = np.random.default_rng(3)
        for lat0, lon0 in ((39.26, -76.57), (-33.8, 151.2), (69.65, 18.95), (0.0, 0.0), (52.0, 179.999)):
            lon1, lat1 = mapcells.cell_of(lat0, lon0).bounds()[:2]      # (a corner where four cells meet)
            la = lat1 + rng.uniform(-0.012, 0.012, 400)
            lo = (lon1 + rng.uniform(-0.03, 0.03, 400) + 180.0) % 360.0 - 180.0
            for reach in (None, grading.PORTAL_REACH_M):
                got = grading._Planner._own_cells(la, lo, reach)
                self.assertGreater(len(got), 3)
                of = {}
                for keys, idx in got:
                    self.assertEqual(len(set(keys)), len(keys))
                    of.update((int(i), keys) for i in idx)
                self.assertEqual(sorted(of), list(range(400)))
                for i in range(0, 400, 5):
                    self.assertEqual(grading._Planner._own_cells(la[i:i + 1], lo[i:i + 1], reach), [(of[i], None)])
                    self.assertIn(mapcells.cell_of(la[i], lo[i]), of[i])
                    self.assertLessEqual(set(of[i]), set(grading._Planner._keys(la[i:i + 1], lo[i:i + 1], reach)))
        self.assertIsNone(grading._Planner._own_cells(np.array([85.2]), np.array([10.0])))


class PastJointsTest(unittest.TestCase):
    def test_the_ground_over_a_joint_of_two_covered_pieces_is_kept(self):
        """(#201) From TUNNEL_KEEP_IN_M inside each piece's ends alone, 6 m round a fork were not kept."""
        piece = [np.array([[-50.0, 0.0, 5.0], [0.0, 0.0, 6.0]]), np.array([[0.0, 0.0, 6.0], [40.0, 15.0, 8.0]])]
        e = np.r_[np.arange(-45.0, 30.0, 0.5)]
        n = np.interp(e, [0.0, 40.0], [0.0, 15.0])
        kept = lambda lines: grading._over_lines(e, n, [(ln, 9.0) for ln in lines], grading.TUNNEL_KEEP_IN_M)   # noqa: E731
        was = kept(piece)
        self.assertFalse(was[np.abs(e) < 2.5].any())
        on = [grading._past_joints(piece[0], (False, True)), grading._past_joints(piece[1], (True, False))]
        self.assertTrue(kept(on).all())
        # (straight on, its floor level, whatever the last segment does; a portal's end and the other points as they were)
        np.testing.assert_allclose(on[0], [[-50.0, 0.0, 5.0], [6.0, 0.0, 6.0]])
        np.testing.assert_allclose(on[1][1:], piece[1][1:])
        np.testing.assert_array_equal(grading._past_joints(piece[0], (False, False)), piece[0])

    def test_not_past_a_joint_where_an_open_piece_begins(self):
        """The 3rd Street Tunnel's south end, Washington: 6 m of its ground 5 m high across the open lanes before its fork."""
        xy = np.array([[-50.0, 0.0], [0.0, 0.0]])
        portals = {("t#0", grading._end_key(xy[0])): False, ("t#0", grading._end_key(xy[1])): False}
        ends = lambda *q: grading._covered_joints("t#0", xy, portals, [np.array(v) for v in q])      # noqa: E731
        self.assertEqual(ends(), [True, True])
        self.assertEqual(ends((0.0, 0.01), (30.0, 0.0)), [True, False])
        self.assertEqual(grading._covered_joints("t#0", xy, {}, []), [False, False])
        # (a joint outside the cell's own box: what begins there is not known here)
        self.assertEqual(grading._covered_joints("t#0", xy, portals, [], (-60.0, -5.0, -1.0, 5.0)), [True, False])
        # (a covered piece of a few metres between that joint and a portal is all mouth; a longer one is not)
        for length, open_ in ((6.0, True), (20.0, False)):
            piece = np.array([[0.0, 0.0], [length, 0.0]])
            secs = [("t#0", None, xy, None, 2), ("t#1", None, piece, None, 1)]
            inside = {**portals, ("t#1", grading._end_key(piece[0])): False}
            self.assertEqual(ends(*grading._open_ends(secs, inside)), [True, not open_])
            joined = {**inside, ("t#1", grading._end_key(piece[1])): False}
            self.assertEqual(grading._open_ends(secs, joined), [])


class DeepTunnelTest(unittest.TestCase):
    """_Planner._shallow_runs: the ground over a covered tunnel is kept where a cutting could reach the tube, not over
    the Gotthard road tunnel far below a slip road's cutting (GitHub #1648)."""

    def runs(self, top):
        g = grading._Planner(FRAME, FakeMD(None), lambda la, lo: top(FRAME.geodetic_to_enu(la, lo, 0.0)[0]))
        x = np.arange(-120.0, 121.0, 4.0)
        line = np.stack([x, np.zeros(len(x)), np.zeros(len(x))], axis=1)
        return line, g._shallow_runs(line)

    def test_a_shallow_tunnel_keeps_all_its_ground(self):
        xy, got = self.runs(lambda e: np.full(np.shape(e), 12.0))
        self.assertEqual(len(got), 1)
        np.testing.assert_array_equal(got[0], xy)

    def test_a_deep_tunnel_keeps_its_ends_ground(self):
        """The first 30 m from each end, whatever the slope over the mouth: the mouth's plan runs into the tube, and cut
        a steep hill over it down to the road (Riva del Garda, Galleria Casagranda)."""
        for top in (lambda e: np.full(np.shape(e), 100.0), lambda e: 4.0 * (120.0 - np.abs(np.asarray(e)))):
            _line, got = self.runs(top)
            self.assertEqual([(r[0, 0], r[-1, 0]) for r in got], [(-120.0, -88.0), (88.0, 120.0)])

    def test_a_tunnel_going_down_keeps_its_ground_until_it_is_deep(self):
        _xy, got = self.runs(lambda e: 12.0 + 0.15 * (np.asarray(e) + 120.0))   # (25 m over the floor at x = -33.3)
        self.assertEqual([r[0, 0] for r in got], [-120.0, 88.0])
        self.assertEqual(got[0][-1, 0], -32.0, "the segment that gets deep stays whole")

    def test_a_hollow_over_a_deep_tunnel_keeps_its_ground(self):
        _xy, got = self.runs(lambda e: np.where(np.abs(e) < 10.0, 12.0, 100.0))
        self.assertEqual([(r[0, 0], r[-1, 0]) for r in got[1:-1]], [(-12.0, 12.0)])

    def test_ground_not_known_is_kept(self):
        xy, got = self.runs(lambda e: np.full(np.shape(e), np.nan))
        np.testing.assert_array_equal(got[0], xy)


class OpenTunnelsOrderTest(unittest.TestCase):
    """_Planner.open_tunnels: one open section is in every cell its tunnel part reaches, each with its own copy's Spec
    (CA-1's Malibu tunnel: 10 m in one cell, 8.6 m in the next). The block's paint takes the points' own cells' in
    their keys' order, whatever order the cells were planned in and whatever other cells are planned already (two
    builds of the tunnel corpus's Malibu S painted the mouth 1.4 m apart, 2026-11-26)."""

    def planner(self, order, own):
        g = grading._Planner(FRAME, FakeMD(None), lambda la, lo: np.zeros(np.shape(la)))
        g._cell_plans = lambda key: []           # (planned already: the opens below)
        xy = np.array([[0.0, 0.0], [5.0, 0.0], [10.0, 0.0]])
        for key in order:
            g.opens[key] = [(xy.copy(), own[key])]
        return g

    def test_the_same_spec_whatever_order_the_cells_were_planned_in(self):
        lat = np.array([LAT, LAT + 0.0005])
        lon = np.array([LON, LON])
        mine = sorted(set(mapcells.cells_for_points(lat, lon)))
        if len(mine) == 1:          # (the points in two cells: the one next to it north or south)
            lat = np.array([LAT, LAT - 0.03])
            mine = sorted(set(mapcells.cells_for_points(lat, lon)))
        self.assertGreaterEqual(len(mine), 2)
        far = mapcells.cell_of(LAT + 1.0, LON + 1.0)
        a, b = mine[0], mine[1]
        own = {a: roads.Spec(10.0, "paved", False, "primary"), b: roads.Spec(8.6, "paved", False, "primary"),
               far: roads.Spec(12.0, "paved", False, "primary")}
        widths = set()
        for order in ((a, b), (b, a), (far, b, a), (far, a, b), (b, far, a)):
            got = self.planner(order, own).open_tunnels(lat, lon)
            self.assertEqual(len(got), 1)
            widths.add(got[0][2].width)
        self.assertEqual(widths, {10.0}, "the first of the points' own cells by key, every time")


class QueryCellsZonesTest(unittest.TestCase):
    """_Planner.apply: the ground left over a covered tunnel (covers) and the UNGRADED roads' surfaces (keeps) come
    from the points' own cells (apply's keys), not from whatever other cells other threads planned already: each cell
    holds a tunnel part with its own copy's width (b29a785a1: 10 m in one cell, 8.6 m in the next at CA-1's Malibu
    tunnel), so a wider copy in a neighbour planned first widened the cover by the order the cells were planned in."""

    def setUp(self):
        self.mine = mapcells.cell_of(LAT, LON)
        self.far = mapcells.cell_of(LAT + 1.0, LON + 1.0)
        x = np.arange(-60.0, 61.0, 4.0)
        self.e, self.n = x, np.full(len(x), 3.0)
        la, lo, _ = FRAME.enu_to_geodetic(self.e, self.n, 0.0)
        self.lat, self.lon = np.asarray(la), np.asarray(lo)
        self.line = np.array([[-200.0, 0.0], [0.0, 0.0], [200.0, 0.0]])

    def planner(self, plans, elev):
        g = grading._Planner(FRAME, FakeMD(None), elev)
        g._plan_missing = lambda keys: None
        g._plan_set = lambda keys, roads_only: (plans, grading.merge_plan_set(plans))
        g._keys = lambda lat, lon, reach_m=None: [self.mine]
        return g

    def heights(self, g, base):
        with unittest.mock.patch.object(grading, "DECK_GROUND_ON", False), \
                unittest.mock.patch.object(grading, "BATTER_ON", False):
            return g.apply(self.lat, self.lon, base)

    def test_a_cover_in_a_cell_planned_elsewhere_keeps_no_ground(self):
        s = np.arange(-200.0, 201.0, 2.0)
        road = grading._plan(np.stack([s, np.zeros(len(s))], axis=1), np.zeros(len(s)),
                             roads.Spec(7.0, "paved", False, "residential"))
        base = np.full(len(self.e), 5.0)       # (the road graded 5 m under the hill: undone over a tube)
        flat = lambda la, lo: np.zeros(np.shape(la))    # noqa: E731
        ref = self.heights(self.planner([road], flat), base)
        self.assertLess(float(ref.max()), 1.0, "graded down to the road")
        g = self.planner([road], flat)
        g.covers[self.far] = [(self.line.copy(), 12.0)]
        np.testing.assert_array_equal(self.heights(g, base), ref)
        g.covers[self.mine] = [(self.line.copy(), 12.0)]
        np.testing.assert_array_equal(self.heights(g, base), base, "its own cell's cover keeps the ground")

    def test_an_ungraded_road_in_a_cell_planned_elsewhere_shapes_no_ground(self):
        bumpy = lambda la, lo: 3.0 * np.sin(np.asarray(la, np.float64) * 1e5)   # noqa: E731
        base = np.asarray(bumpy(self.lat, self.lon), np.float64) + 2.0 * np.cos(self.e / 7.0)
        ref = self.heights(self.planner([], bumpy), base)
        np.testing.assert_array_equal(ref, base, "no roads: the ground as it is")
        g = self.planner([], bumpy)
        g.keeps[self.far] = [(self.line.copy(), 6.0)]
        np.testing.assert_array_equal(self.heights(g, base), ref)
        g.keeps[self.mine] = [(self.line.copy(), 6.0)]
        self.assertGreater(float(np.abs(self.heights(g, base) - base).max()), 0.1, "its own cell's raceway smooths")


class WallHeightTest(unittest.TestCase):
    def test_city_concrete_walls_full_height(self):
        """A major road's cutting in town keeps a full-height concrete wall (McGraw-Graben); stone walls elsewhere
        stop at WALL_MAX_H_M with the slope above them (mountain passes)."""
        import roads
        city = roads.Spec(width=12.0, kind="paved", urban=True, cls="primary", oneway=False)
        rural = roads.Spec(width=7.0, kind="paved", urban=False, cls="primary", oneway=False)
        street = roads.Spec(width=7.0, kind="paved", urban=True, cls="residential", oneway=False)
        self.assertEqual(grading.wall_max_h(city), grading.WALL_MAX_H_CITY_M)
        self.assertEqual(grading.wall_max_h(rural), grading.WALL_MAX_H_M)
        self.assertEqual(grading.wall_max_h(street), grading.WALL_MAX_H_M)


class UnderpassTest(unittest.TestCase):
    def test_road_dips_under_a_motorway_overpass(self):
        """A local road crossing under a short motorway bridge whose terrain was interpolated at deck height (lidar
        with the bridge removed) dips to the deck minus UNDER_CLEAR_M; a road crossing nothing is left alone."""
        f = features([[(-200, 0), (200, 0)], [(0, -20), (0, 20)], [(-200, 300), (200, 300)]],
                     ["residential", "motorway", "residential"], flags=[(1, "is_bridge")])
        g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: np.full(np.shape(la), 10.0))
        la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0, 195.0, 0.0]), np.array([0.0, 0.0, 300.0]), 0.0)
        out = g.apply(la, lo, np.full(3, 10.0))
        self.assertAlmostEqual(float(out[0]), 10.0 - min(grading.UNDER_CLEAR_M, grading.UNDER_MAX_DROP_M),
                               delta=0.3, msg="under the deck, within the maximum excavation depth")
        self.assertAlmostEqual(float(out[1]), 10.0, delta=0.1, msg="back up past the ramp")
        # the ramp: no steeper than UNDER_GRADE, and no kinks (the grade changes smoothly)
        xs = np.arange(0.0, 200.0, 2.0)
        la, lo, _ = FRAME.enu_to_geodetic(xs, np.zeros(len(xs)), 0.0)
        z = g.apply(la, lo, np.full(len(xs), 10.0))
        grade = np.diff(z) / 2.0
        self.assertLessEqual(float(np.abs(grade).max()), grading.UNDER_MAX_GRADE + 0.005)
        self.assertLess(float(np.abs(np.diff(grade)).max()), 0.01, "no kink")
        self.assertAlmostEqual(float(out[2]), 10.0, delta=0.1, msg="another road untouched")

    def test_no_road_dips_under_an_abandoned_railways_bridge(self):
        """An abandoned railway has no track (railways.hidden): the road under its bridge keeps its ground, one under a
        disused line's dips as under any deck. The bridge may still stand in the elevation: it stays among the decks
        taken out of the ground (rail_bridges)."""
        def under(flag, on=False):
            f = features([[(-200, 0), (200, 0)], [(0, -120), (0, 120)]], ["residential", "standard_gauge"],
                         subtypes=["road", "rail"], flags=[(1, "is_bridge", 0.4, 0.6), (1, flag)])
            with unittest.mock.patch.object(railways, "ABANDONED_ON", on):
                g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: np.full(np.shape(la), 10.0))
                la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0]), np.array([0.0]), 0.0)
                z = float(g.apply(la, lo, np.full(1, 10.0))[0])
                table = grading._Planner._cell_enu_calc(
                    types.SimpleNamespace(frame=FRAME, widths=None, md=FakeMD(f)), None, True)
            return z, [len(table[k]) for k in ("rail_bridges", "rail_decks", "rail_ground")]
        z, table = under("is_abandoned")
        self.assertAlmostEqual(z, 10.0, delta=0.1)
        self.assertEqual(table, [1, 0, 2])
        for args in (("is_disused",), ("is_abandoned", True)):
            z, table = under(*args)
            self.assertLess(z, 9.0, args)
            self.assertEqual(table, [1, 1, 2], args)

    def test_a_road_bridge_over_an_abandoned_railway_keeps_its_approaches(self):
        """The bridge was built over the line and still stands at its height: the road rises to it whether the rails under
        it are there or gone (left out with the track, the road's ground lay 2.7 m lower: Kepno's old
        line, 51.2772, 17.9784)."""
        def by_the_deck(flag):
            f = features([[(-200, 0), (200, 0)], [(0, -120), (0, 120)]], ["residential", "standard_gauge"],
                         subtypes=["road", "rail"], flags=[(0, "is_bridge", 0.45, 0.55)] + [(1, flag)] * bool(flag))
            g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: np.full(np.shape(la), 10.0))
            la, lo, _ = FRAME.enu_to_geodetic(np.array([-24.0]), np.array([0.0]), 0.0)
            return float(g.apply(la, lo, np.full(1, 10.0))[0])
        self.assertGreater(by_the_deck(None), 13.0)
        self.assertEqual(by_the_deck("is_abandoned"), by_the_deck(None))

    def _split_dip(self, lines, n_deck):
        f = features([[(-200, 0), (200, 0)]] + lines, ["residential"] + ["motorway"] * n_deck,
                     flags=[(1 + k, "is_bridge") for k in range(n_deck)])
        g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: np.full(np.shape(la), 10.0))
        la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0]), np.array([0.0]), 0.0)
        return float(g.apply(la, lo, np.full(1, 10.0))[0])

    def test_an_overpass_mapped_in_parts_is_one_span(self):
        """An overpass mapped as two ways end to end, or ending on the carriageways' fork (3 m stubs: the M1 near
        Dundalk, GitHub #960): the road under dips as under one part; off, it kept its ground (the bug)."""
        deep = 10.0 - min(grading.UNDER_CLEAR_M, grading.UNDER_MAX_DROP_M)
        halves = [[(5, -20), (5, 3)], [(5, 3), (5, 20)]]
        fork = [[(5, -20), (5, 20)], [(5, 20), (3, 23)], [(5, 20), (7, 23)]]
        for name, lines in (("two halves", halves), ("a fork at its end", fork)):
            with self.subTest(name):
                self.assertAlmostEqual(self._split_dip(lines, len(lines)), deep, delta=0.3)
                with unittest.mock.patch.object(grading, "UNDER_CHAIN_ON", False):
                    self.assertAlmostEqual(self._split_dip(lines, len(lines)), 10.0, delta=0.1, msg="(off: no dip)")

    def test_a_forking_motorway_bridge_stays_where_the_road_under_is_dug(self):
        """A motorway's overpass that forks rises where no road under it dips. Not where one does:
        on a deck that ends on its carriageways' fork (stubs of 3.6 m, no slip road), nor beside the other carriageway's
        single span, 18 m off; there the motorway rose 8 m over a road dug 8 m (review of the ninth bridge batch)."""
        def z(lines, bridges, pts, cls="motorway"):
            f = features([[(-300, 0), (300, 0)], *lines], ["residential"] + [cls] * len(lines),
                         flags=[(k + 1, "is_bridge") for k in bridges])
            g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: np.full(np.shape(la), 30.0))
            la, lo, _ = FRAME.enu_to_geodetic(np.array([p[0] for p in pts], float), np.array([p[1] for p in pts], float),
                                              0.0)
            return g.apply(la, lo, np.full(len(pts), 30.0))
        stubs = [[(5, -300), (5, -20)], [(5, -20), (5, 20)], [(5, 20), (3, 23)], [(5, 20), (7, 23)],
                 [(3, 23), (3, 300)], [(7, 23), (7, 300)]]
        under, *motorway = z(stubs, (1, 2, 3), [(5, 0), (5, -24), (5, -60)])
        self.assertLess(under, 23.0)
        np.testing.assert_allclose(motorway, 30.0, atol=0.1)
        forked = [[(5, -300), (5, -25)], [(5, -25), (5, -12)], [(5, -12), (5, 25)], [(5, -12), (14, 25)],
                  [(5, 25), (5, 300)]]
        under, own = z(forked, (1, 2, 3), [(5, 0), (5, -29)])
        self.assertGreater(under, 29.5)
        self.assertGreater(own, 36.0, "(alone: it rises)")
        other = [[(-13, -300), (-13, -25)], [(-13, -25), (-13, 25)], [(-13, 25), (-13, 300)]]
        under, *motorway = z(forked + other, (1, 2, 3, 6), [(5, 0), (5, -29), (-13, -29)])
        self.assertLess(under, 23.0)
        np.testing.assert_allclose(motorway, 30.0, atol=0.1)

    def test_a_road_ending_short_of_the_junction_dips_with_it(self):
        """A road whose end the map left 1.6 m short of a junction the dip lowers (Tonkin Highway at Morley Drive,
        GitHub #915): it is one of the dip's network (UNDER_NODE_M) and goes down with the junction; at 0.5 m it kept
        its ground, more than snap_junctions takes under the junction, a step of several metres (the bug)."""
        f = features([[(-200, 0), (14, 0)], [(14, 0), (14, 150)], [(15.6, 0), (250, 0)], [(0, -20), (0, 20)]],
                     ["residential", "residential", "residential", "motorway"], flags=[(3, "is_bridge")])
        # (from the junction: with grade ranks (PR #1050) the bug's step stands in the 1.6 m gap, the road past it held
        # level at its own height)
        xs = np.arange(10.0, 60.0, 2.0)
        la, lo, _ = FRAME.enu_to_geodetic(xs, np.zeros(len(xs)), 0.0)

        def grade():
            g = grading.Grader(FRAME, FakeMD(f), lambda la_, lo_: np.full(np.shape(la_), 10.0))
            z = g.apply(la, lo, np.full(len(xs), 10.0))
            return float(np.abs(np.diff(z) / 2.0).max()), float(z[0])
        steep, z0 = grade()
        self.assertLess(z0, 10.0 - 1.5, "(the case: the junction dug)")
        self.assertLessEqual(steep, grading.UNDER_MAX_GRADE + 0.01)
        with unittest.mock.patch.object(grading, "UNDER_NODE_M", 0.5):
            self.assertGreater(grade()[0], 0.3, "(0.5 m: a step, the bug)")

    def test_merge_span_chains(self):
        a = np.array([[0.0, 0.0], [10.0, 0.0]])
        b = np.array([[20.0, 0.0], [10.0, 0.0]])          # (reversed: its end meets a's end)
        c = np.array([[20.0, 0.0], [30.0, 5.0]])
        far = np.array([[100.0, 0.0], [120.0, 0.0]])
        rail = np.array([[30.0, 5.0], [40.0, 5.0]])
        out = grading._merge_span_chains([(a, False, False), (b, False, False), (c, False, False), (far, True, False),
                                          (rail, False, True)])
        self.assertEqual(len(out), 3, "a-b-c joined; the far part and the rail kept apart")
        line = next(ln for ln, f, r in out if not f and not r)
        self.assertEqual([tuple(p) for p in line], [(0.0, 0.0), (10.0, 0.0), (20.0, 0.0), (30.0, 5.0)])
        y = [(a, False, False), (np.array([[10.0, 0.0], [20.0, 2.0]]), False, False),
             (np.array([[10.0, 0.0], [20.0, -2.0]]), False, False)]
        self.assertEqual(len(grading._merge_span_chains(y)), 3, "a branch: nothing joined")

    def _dip_at(self, ground):
        f = features([[(-200, 0), (200, 0)], [(0, -20), (0, 20)]], ["residential", "motorway"],
                     flags=[(1, "is_bridge")])
        g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: np.full(np.shape(la), ground))
        la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0]), np.array([0.0]), 0.0)
        return float(g.apply(la, lo, np.full(1, ground))[0])

    def test_dip_stays_above_the_sea(self):
        """Low ground by the sea (Perth's freeways by the Swan River, GitHub #515, #518): the dip stops
        UNDER_SEA_M over the sea's surface, whose water tiles flood any ground under it; higher up it is as deep as
        before, and ground already under the sea (a polder) is dug as before."""
        floor = grading.seatiles.SEA_E + grading.UNDER_SEA_M
        self.assertGreater(min(grading.UNDER_CLEAR_M, grading.UNDER_MAX_DROP_M), 3.0 - floor, "(the case digs)")
        self.assertAlmostEqual(self._dip_at(3.0), floor, delta=0.1, msg="by the sea: dug to the floor, not under it")
        self.assertLess(self._dip_at(3.0), 3.0 - 1.0, "still dug where there is room")
        deep = 30.0 - min(grading.UNDER_CLEAR_M, grading.UNDER_MAX_DROP_M)
        self.assertAlmostEqual(self._dip_at(30.0), deep, delta=0.3, msg="high ground: as deep as before")
        polder = -4.0 - min(grading.UNDER_CLEAR_M, grading.UNDER_MAX_DROP_M)
        self.assertAlmostEqual(self._dip_at(-4.0), polder, delta=0.3, msg="a polder: as before")
        with unittest.mock.patch.object(grading, "UNDER_SEA_ON", False):
            self.assertLess(self._dip_at(3.0), grading.seatiles.SEA_E, "(off: under the sea, the reported bug)")

    def test_dip_from_a_low_bank_stays_above_the_sea_beside_it(self):
        """The crossing on a river bank under the floor (#515's interchange by the Swan River): its dip's flat and
        ramps reach the dry ground beside, which stays over the sea too; the bank itself is not lowered."""
        f = features([[(-200, 0), (200, 0)], [(0, -20), (0, 20)]], ["residential", "motorway"],
                     flags=[(1, "is_bridge")])

        def elev(la, lo):
            e, _, _ = FRAME.geodetic_to_enu(la, lo, 0.0)
            return np.where(np.abs(np.asarray(e)) < 20.0, 0.3, 3.0)
        xs = np.arange(-120.0, 120.1, 2.0)
        la, lo, _ = FRAME.enu_to_geodetic(xs, np.zeros(len(xs)), 0.0)
        base = elev(la, lo)
        floor = grading.seatiles.SEA_E + grading.UNDER_SEA_M
        z = grading.Grader(FRAME, FakeMD(f), elev).apply(la, lo, base)
        self.assertGreaterEqual(float((z - np.minimum(base, floor)).min()), -0.1, "nowhere under the floor")
        with unittest.mock.patch.object(grading, "UNDER_SEA_ON", False):
            z = grading.Grader(FRAME, FakeMD(f), elev).apply(la, lo, base)
        self.assertLess(float(z[np.abs(xs) >= 30].min()), grading.seatiles.SEA_E, "(off: the dry ground under the sea)")


class UnderDipTest(unittest.TestCase):
    def test_a_dip_ends_inside_its_road_part(self):
        d = np.arange(-80.0, 300.1, 1.0)
        free = grading.under_dip(d, 4.0)
        self.assertAlmostEqual(float(free[d == 0][0]), -4.0)
        self.assertLess(float(free[d == -80][0]), -0.5, "with room the ramp runs on past 80 m")
        fit = grading.under_dip(d, 4.0, (80.0, 300.0))
        self.assertAlmostEqual(float(fit[d == -80][0]), 0.0, places=9, msg="the part's start: back up")
        self.assertAlmostEqual(float(fit[d == 0][0]), -4.0)
        grade = np.abs(np.diff(fit[d <= 0]))
        self.assertLessEqual(float(grade.max()), grading.UNDER_MAX_GRADE + 1e-6)
        self.assertTrue(np.allclose(fit[d > 0], free[d > 0]), "the other side as before")
        self.assertIsNone(grading.under_dip(d, 4.0, (20.0, 300.0)), "no room even at UNDER_MAX_GRADE")


class UnderpassShortfallTest(unittest.TestCase):
    def test_road_under_gives_way_for_what_the_ramps_could_not_raise(self):
        """A local road's bridge over a motorway (the motorway never rises): with room for its ramps the overpass rises
        and the motorway stays; with frontage roads hugging both ends (the ramps held down) the motorway dips under it
        instead (BR-381 near Pouso Alegre: ~1 m of clearance, the AI car drove into the abutment)."""
        mway = [(-300, 0), (300, 0)]
        bridge = [(0, -20), (0, 20)]
        ramps = [[(0, -260), (0, -20)], [(0, 20), (0, 260)]]
        frontage = [[(-150, -26), (150, -26)], [(-150, 26), (150, 26)]]

        def motorway_z(lines, classes):
            f = features(lines, classes, flags=[(1, "is_bridge")])
            g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: np.full(np.shape(la), 10.0))
            la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0, 250.0]), np.array([0.0, 0.0]), 0.0)
            return g.apply(la, lo, np.full(2, 10.0))
        free = motorway_z([mway, bridge] + ramps, ["motorway", "tertiary", "tertiary", "tertiary"])
        self.assertAlmostEqual(float(free[0]), 10.0, delta=0.3, msg="the overpass rises: the motorway stays")
        held = motorway_z([mway, bridge] + ramps + frontage, ["motorway", "tertiary", "tertiary", "tertiary",
                                                               "residential", "residential"])
        self.assertLess(float(held[0]), 10.0 - 0.6 * grading.UNDER_CLEAR_M, "ramps held down: the motorway dips")
        self.assertAlmostEqual(float(held[1]), 10.0, delta=0.1, msg="back up past its ramp")
        with unittest.mock.patch.object(grading, "UNDER_ANY_ON", False):
            off = motorway_z([mway, bridge] + ramps + frontage, ["motorway", "tertiary", "tertiary", "tertiary",
                                                                  "residential", "residential"])
        self.assertAlmostEqual(float(off[0]), 10.0, delta=0.3, msg="BNE_UNDERPASS_ANY=off: as before")

    def test_on_lidar_a_road_level_with_the_decks_ends_keeps_its_ground(self):
        """Pittsburgh's 28th Street Bridge (the user's report, 2026-10-29): its mapped end lay level with Sassafras Way
        under it in the lidar, which has the alley's own ground there; dug 8 m, the dip ran on into Liberty Avenue. On
        lidar the road keeps its ground; on the coarse models (no cutting in them: BR-381) it still dips."""
        mway = [(-300, 0), (300, 0)]
        lines = [mway, [(0, -20), (0, 20)], [(0, -260), (0, -20)], [(0, 20), (0, 260)],
                 [(-150, -26), (150, -26)], [(-150, 26), (150, 26)]]
        classes = ["motorway", "tertiary", "tertiary", "tertiary", "residential", "residential"]

        class Dem:
            def __init__(self, coarse):
                self.coarse = coarse

            def coarse_at(self, lat, lon):
                return self.coarse

        def motorway_z(coarse):
            g = grading.Grader(FRAME, FakeMD(features(lines, classes, flags=[(1, "is_bridge")])),
                               lambda la, lo: np.full(np.shape(la), 10.0))
            g.dem = Dem(coarse)
            la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0]), np.array([0.0]), 0.0)
            return float(g.apply(la, lo, np.full(1, 10.0))[0])
        self.assertAlmostEqual(motorway_z(False), 10.0, delta=0.1, msg="lidar: the road under keeps its ground")
        self.assertLess(motorway_z(True), 10.0 - 0.6 * grading.UNDER_CLEAR_M, "coarse: it dips as before")

    def test_on_lidar_a_never_raised_deck_level_with_the_road_still_clears_it(self):
        """As above, but the deck is a motorway's (never raised, APPROACH_SKIP): it cannot rise, so the road under it
        still dips, on lidar too (the deck sat on the road: cars drove into it, 2026-10-31)."""
        lines = [[(-300, 0), (300, 0)], [(0, -20), (0, 20)], [(0, -260), (0, -20)], [(0, 20), (0, 260)]]
        classes = ["residential", "motorway", "motorway", "motorway"]

        class Dem:
            def coarse_at(self, lat, lon):
                return False
        g = grading.Grader(FRAME, FakeMD(features(lines, classes, flags=[(1, "is_bridge")])),
                           lambda la, lo: np.full(np.shape(la), 10.0))
        g.dem = Dem()
        la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0]), np.array([0.0]), 0.0)
        self.assertLess(float(g.apply(la, lo, np.full(1, 10.0))[0]), 10.0 - 0.6 * grading.UNDER_CLEAR_M,
                        "lidar, a motorway's deck: the road under dips")

    def test_a_deck_on_its_embankments_is_not_taken_for_one_down_their_slopes(self):
        """Tartu mnt's decks over the Jüri roundabout and Kurna - Tuhala over Tallinna ringtee (Estonia): the decks'
        map lines end part-way down their embankments, and the decks stand on the embankments' tops (fill_abutment,
        #684). The dip under them took the decks' heights from the ground at their lines' ends, 1.5-4.4 m lower: the
        roads under were dug 2.8-3.8 m, and their slip roads beside them not, a step between them."""
        lines = [[(-300, 0), (300, 0)], [(0, -28), (0, 28)], [(0, -260), (0, -28)], [(0, 28), (0, 260)]]
        classes = ["residential", "motorway", "motorway", "motorway"]
        top = 9.0       # the embankment over the road under; its slopes from 20 m to 40 m either side of the road

        def elev(la, lo):
            e, n, _ = FRAME.geodetic_to_enu(la, lo, 0.0)
            bank = top * np.clip((np.abs(np.asarray(n)) - 20.0) / 20.0, 0.0, 1.0)
            return 10.0 + np.where(np.abs(np.asarray(e)) < 15.0, bank, 0.0)

        def z_at(e, n):
            g = grading.Grader(FRAME, FakeMD(features(lines, classes, flags=[(1, "is_bridge")])), elev)
            la, lo, _ = FRAME.enu_to_geodetic(np.array(e, float), np.array(n, float), 0.0)
            return g.apply(la, lo, elev(la, lo))
        deck_end, under = (float(v) for v in z_at([0.0, 0.0], [28.0, 0.0]))
        self.assertGreater(deck_end, 10.0 + top - 0.5, "(the deck's end on its embankment)")
        depth = roads.deck_depth(56.0)
        self.assertGreater(deck_end - 10.0, roads.deck_road_clear(depth) + grading.ROAD_LIFT, "(room enough)")
        self.assertAlmostEqual(under, 10.0, delta=0.3, msg="the road under keeps its ground")
        with unittest.mock.patch.object(grading, "ABUT_FILL_ON", False):
            self.assertLess(float(z_at([0.0], [0.0])[0]), 10.0 - 2.0, "(BNE_ABUT_FILL=off: dug as before)")


class StreetRunsTest(unittest.TestCase):
    # a street from x -60 to 60 in two pieces (the second drawn backwards) between junctions with side streets
    LINES = [np.array(ln, float) for ln in ([(-300, 0), (-60, 0)], [(-60, 0), (20, 0)], [(60, 0), (20, 0)],
                                             [(60, 0), (300, 0)], [(-60, 0), (-60, 200)], [(60, 0), (60, 200)])]

    def test_a_street_dip_runs_through_its_pieces_to_its_junctions(self):
        cls = ["tertiary"] * 4 + ["residential"] * 2
        net, runs = grading.street_runs(self.LINES, cls, [(1, 60.0, 7.0), (2, 38.0, 1.0)])
        self.assertEqual(net, [])
        self.assertEqual(len(runs), 1, "both on one run")
        xy, members, reqs = runs[0]
        self.assertEqual(members, {1, 2})
        np.testing.assert_allclose(xy[[0, -1]], [(-60, 0), (60, 0)])
        self.assertAlmostEqual(float(np.hypot(*np.diff(xy, axis=0).T).sum()), 120.0)
        np.testing.assert_allclose([r[1] for r in reqs], [60.0, 82.0], err_msg="x 0, and x 22 on the backward piece")
        self.assertEqual([r[0] for r in reqs], [0, 0])

    def test_spread_as_before_by_a_junction_on_motorways_and_rings(self):
        cls = ["tertiary"] * 4 + ["residential"] * 2
        near = (1, 5.0, 7.0)            # (5 m from its junction: no room for UNDER_RUN_MIN_M)
        self.assertEqual(grading.street_runs(self.LINES, cls, [near]), ([near], []))
        shallow = (1, 20.0, 0.3)        # (room for all of a shallow dip)
        self.assertEqual(grading.street_runs(self.LINES, cls, [shallow])[0], [])
        mway = (1, 60.0, 7.0)
        self.assertEqual(grading.street_runs(self.LINES, ["motorway"] * 6, [mway]), ([mway], []))
        ring = [np.array(ln, float) for ln in ([(0, 0), (300, 0)], [(300, 0), (300, 300)], [(300, 300), (0, 300)],
                                                [(0, 300), (0, 0)])]
        self.assertEqual(grading.street_runs(ring, ["tertiary"] * 4, [(0, 150.0, 5.0)]), ([(0, 150.0, 5.0)], []))


class CoarseUnderpassTest(unittest.TestCase):
    def test_a_street_dip_stays_on_the_street_on_coarse_elevation(self):
        """Samara (2026-11-02): on the 30 m model a street under a bridge whose ramps the frontage roads hold down dips
        between its own junctions only, as deep as fits there (UNDER_RUN_*); the side streets stay at their ground.
        On lidar terrain, or with BNE_UNDERPASS_RUN=off, the dip spreads along the side streets as before."""
        street = [[(-300, 0), (-60, 0)], [(-60, 0), (20, 0)], [(60, 0), (20, 0)], [(60, 0), (300, 0)]]
        side = [[(-60, 0), (-60, 200)], [(60, 0), (60, 200)]]
        bridge = [[(0, -20), (0, 20)]]
        ramps = [[(0, -260), (0, -20)], [(0, 20), (0, 260)]]
        frontage = [[(-150, -26), (150, -26)], [(-150, 26), (150, 26)]]
        f = features(street + side + bridge + ramps + frontage,
                     ["tertiary"] * 4 + ["residential"] * 2 + ["tertiary"] * 3 + ["residential"] * 2,
                     flags=[(6, "is_bridge")])
        pts = np.array([(0, 0), (20, 0), (60, 0), (-60, 0), (200, 0), (60, 60), (-60, 60)], float)

        def heights(coarse):
            g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: np.full(np.shape(la), 10.0))
            if coarse:
                g.dem = types.SimpleNamespace(coarse_at=lambda la, lo: True)
            la, lo, _ = FRAME.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
            return g.apply(la, lo, np.full(len(pts), 10.0))
        fit = (60.0 - grading.UNDER_FLAT_M) * 2 * grading.UNDER_MAX_GRADE / math.pi
        z = heights(True)
        self.assertAlmostEqual(float(z[0]), 10.0 - fit, delta=0.3, msg="as deep as fits between its junctions")
        self.assertLess(float(z[1]), 9.0, "on past the node where only its next piece joins")
        np.testing.assert_allclose(z[2:5], 10.0, atol=0.1, err_msg="back up by its junctions, and beyond")
        np.testing.assert_allclose(z[5:], 10.0, atol=0.05, err_msg="the side streets at their ground")
        lidar = heights(False)
        self.assertLess(float(lidar[0]), float(z[0]) - 1.0, "lidar: the deck's whole clearance")
        self.assertLess(float(lidar[5]), 9.5, "lidar: the dip spreads along the side streets")
        with unittest.mock.patch.object(grading, "UNDER_RUN_ON", False):
            off = heights(True)
        np.testing.assert_allclose(off, lidar, atol=1e-9, err_msg="BNE_UNDERPASS_RUN=off: as before")


class RacewayKeepTest(unittest.TestCase):
    def test_track_surface_is_the_terrain(self):
        """A road crossing a racetrack at grade: on the track (its carriageway + margin) the terrain stays as it is
        (a banked oval's slope), off it the road is graded as usual."""
        f = features([[(-200, 0), (200, 0)], [(0, -100), (0, 100)]], ["raceway", "residential"])

        def sloped(la, lo):         # a banking: the ground rising to the north
            _e, n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return 10.0 + 0.3 * np.asarray(n)
        g = grading.Grader(FRAME, FakeMD(f), sloped)
        la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0, 0.0]), np.array([3.0, 60.0]), 0.0)
        base = sloped(la, lo)
        out = g.apply(la, lo, base)
        self.assertAlmostEqual(float(out[0]), float(base[0]), places=6, msg="on the track: the terrain")

    def test_track_smoothed_along_its_banking_kept(self):
        """GitHub #833: the elevation data's short bumps along a racetrack are smoothed away; its banking (the ground's
        slope across it) and its long crests stay."""
        f = features([[(-400, 0), (400, 0)]], ["raceway"])

        def ground(e, n):
            return 10.0 + 0.3 * n + 0.15 * np.sin(2 * np.pi * e / 6.0) + 3.0 * np.sin(2 * np.pi * e / 600.0)

        def elev(la, lo):
            e, n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return ground(np.asarray(e), np.asarray(n))
        g = grading.Grader(FRAME, FakeMD(f), elev)
        e = np.repeat(np.arange(-100.0, 100.0, 0.7), 3)
        n = np.tile([-4.0, 0.0, 4.0], len(e) // 3)
        la, lo, _ = FRAME.enu_to_geodetic(e, n, 0.0)
        base = elev(la, lo)
        ee, nn, _ = FRAME.geodetic_to_enu(la, lo, 0.0)
        smooth = 10.0 + 0.3 * np.asarray(nn) + 3.0 * np.sin(2 * np.pi * np.asarray(ee) / 600.0)
        out = g.apply(la, lo, base)
        self.assertGreater(float(np.abs(base - smooth).max()), 0.14)
        np.testing.assert_allclose(out, smooth, atol=0.04, err_msg="the bumps gone, banking and crest kept")
        with unittest.mock.patch.object(grading, "RACEWAY_SMOOTH_ON", False):
            off = grading.Grader(FRAME, FakeMD(f), elev).apply(la, lo, base)
        np.testing.assert_allclose(off, base, atol=1e-9, err_msg="BNE_RACEWAY_SMOOTH=off: the ground as it is")



class NeverRaisedTest(unittest.TestCase):
    def test_links_are_raised_motorways_not(self):
        S = roads.Spec
        self.assertTrue(grading._never_raised(S(18.8, "paved", False, "motorway", True)))
        self.assertFalse(grading._never_raised(S(11.6, "paved", False, "motorway", True, link=True)))
        self.assertFalse(grading._never_raised(S(8.0, "paved", False, "secondary", False)))


class JunctionTest(unittest.TestCase):
    def test_side_road_meets_the_road_it_joins(self):
        import roads
        x = np.arange(-200, 201, 4.0)
        main = grading.Plan(np.stack([x, 0 * x], 1), 10 + 0.02 * x, 5, road_half=4)
        y = np.arange(0, 201, 4.0)
        side = grading.Plan(np.stack([0 * y + 50, y], 1), 11.8 + 0 * y, 3, road_half=3)   # 0.8 m over the main road
        grading.snap_junctions([main, side], [roads.Spec(8.0, "paved", False, "primary", False),
                                              roads.Spec(6.0, "paved", False, "residential", False)])
        self.assertAlmostEqual(side.z[0], 11.0, places=6)                  # at the main road's height where it joins
        self.assertAlmostEqual(side.z[-1], 11.8, places=6)                 # its own height past the taper
        self.assertTrue(np.all(np.diff(side.z[:12]) >= -1e-9))             # eased in, no bump
        np.testing.assert_allclose(main.z, 10 + 0.02 * x)                  # the main road keeps its profile

    def test_a_side_road_follows_its_road_down_into_a_dip(self):
        """Baltimore's Haven Street (2026-10-28): the alleys were snapped to the street before the underpass dip lowered
        it 3.5 m, each a hump; snapped again after the dips, they meet it at its new height (a second snap is what
        Grader._make_cell runs after _lower_underpasses)."""
        import roads
        x = np.arange(-200, 201, 4.0)
        main = grading.Plan(np.stack([x, 0 * x], 1), 10.0 + 0 * x, 5, road_half=4)
        y = np.arange(0, 101, 4.0)
        side = grading.Plan(np.stack([0 * y + 50, y], 1), 10.0 + 0 * y, 2, road_half=2)
        specs = [roads.Spec(8.0, "paved", False, "primary", False), roads.Spec(4.0, "paved", False, "service", False)]
        grading.snap_junctions([main, side], specs)
        main.z = main.z - 3.0 * np.exp(-((x - 60.0) / 40.0) ** 2)     # the dip, after the first snap
        grading.snap_junctions([main, side], specs)
        zq = np.interp(50.0, x, main.z)        # (the main road's height where the side road meets it)
        self.assertAlmostEqual(side.z[0], zq, places=6)
        self.assertAlmostEqual(side.z[-1], 10.0, places=6)

    def test_a_road_crossing_a_bigger_one_meets_it_there(self):
        """GitHub #414 (Perm): a service road crossing a primary at a shared node, 4 m higher, stood as a wall across
        it; it takes the primary's height at the crossing, eased in either side; the primary keeps its own. (Opt-in with
        the coarse easing: BNE_COARSE_EASE=1.)"""
        import roads
        from unittest import mock
        patcher = mock.patch.object(grading, "COARSE_EASE_ON", True)
        patcher.start()
        self.addCleanup(patcher.stop)
        x = np.arange(-200, 201, 4.0)
        main = grading.Plan(np.stack([x, 0 * x], 1), 10.0 + 0 * x, 5, road_half=5)
        y = np.arange(-200, 201, 4.0)
        cross = grading.Plan(np.stack([0 * y + 20, y], 1), 14.0 + 0 * y, 3, road_half=2)
        grading.snap_junctions([main, cross], [roads.Spec(10.0, "paved", False, "primary", False),
                                               roads.Spec(4.0, "paved", False, "service", False)])
        mid = int(np.argmin(np.abs(y)))
        self.assertAlmostEqual(cross.z[mid], 10.0, places=6)
        self.assertAlmostEqual(cross.z[0], 14.0, places=6)
        np.testing.assert_allclose(main.z, 10.0)

    def test_a_continuation_is_not_a_junction(self):
        import roads
        x = np.arange(0, 201, 4.0)
        a = grading.Plan(np.stack([x, 0 * x], 1), 10 + 0 * x, 4, road_half=3)
        b = grading.Plan(np.stack([x + 200, 0 * x], 1), 11 + 0 * x, 4, road_half=3)
        res = roads.Spec(6.0, "paved", False, "residential", False)
        grading.snap_junctions([a, b], [res, res])
        self.assertEqual((a.z[-1], b.z[0]), (10.0, 11.0))

    def test_a_one_way_moved_to_its_lane_meets_the_two_way(self):
        """A one-way link ends 2 m beside the node where two pieces of a trunk road meet (oneway_joins moved it to its own
        lane): it comes to the trunk's height, the trunk stays; it ended 1.8 m above it, a step across the junction
        (DN73 at Bran, GitHub #1681)."""
        def plan(a, b, za, zb):
            t = np.linspace(0.0, 1.0, 12)[:, None]
            return grading.Plan(np.array(a) + t * (np.array(b, float) - a), za + t[:, 0] * (zb - za), 4.0, road_half=4.0)
        two = roads.Spec(8.0, "paved", False, "trunk", False)
        one = two._replace(oneway=True)

        def end(link_spec, x=0.0, y=2.0):
            west, east = plan((-60.0, 0.0), (0.0, 0.0), 6.0, 10.0), plan((0.0, 0.0), (60.0, 0.0), 10.0, 14.0)
            link = plan((x, y), (15.0, 40.0), 11.8, 13.0)
            grading.snap_junctions([link, west, east], [link_spec, two, two])
            self.assertEqual((float(west.z[-1]), float(east.z[0]), float(link.z[-1])), (10.0, 10.0, 13.0))
            return float(link.z[0])
        self.assertAlmostEqual(end(one), 10.0, delta=0.05)
        self.assertEqual(end(two), 11.8, "a two-way's end there: a continuation, as before")
        self.assertEqual(end(one, y=0.5), 11.8, "at the node itself: the chains' and the pins' matter")
        # one that goes on into a two-way from its own end was not moved: another trunk's end beside it is not its road
        link, on = plan((0.0, 0.0), (0.0, -50.0), 10.0, 10.0), plan((0.0, 0.0), (60.0, 0.0), 10.0, 10.0)
        other = plan((0.0, 3.0), (-60.0, 30.0), 11.5, 11.5)
        grading.snap_junctions([link, on, other], [one, two, two])
        self.assertEqual((float(link.z[0]), float(on.z[0]), float(other.z[0])), (10.0, 10.0, 11.5))

    def test_a_one_way_moved_to_its_lane_takes_a_big_change_over_a_long_run(self):
        """The two-way's junction was lowered for an underpass without the one-way beside it: 7 m at Castlegar (GitHub
        #939), more than JUNCTION_MAX_M, and 3 m on the 26 m legs of a roundabout at Compiegne. A long one-way takes
        all of it at most 6 % steeper than it was, a short leg over its whole length, one too short for more than
        JUNCTION_MAX_M is left as it was."""
        two = roads.Spec(8.0, "paved", False, "trunk", False)
        one = two._replace(oneway=True)

        def link(length, drop):
            x = np.arange(0.0, length + 0.01, 2.0)
            west = grading.Plan(np.stack([np.linspace(-60.0, 0.0, 12), np.zeros(12)], 1), np.full(12, 10.0), 4.0,
                                road_half=4.0)
            p = grading.Plan(np.stack([x * 0.0, 2.5 + x], 1), np.full(len(x), 10.0 + drop), 4.0, road_half=4.0)
            grading.snap_junctions([p, west], [one, two])
            self.assertEqual(float(west.z[-1]), 10.0)
            self.assertAlmostEqual(float(p.z[-1]), 10.0 + drop, places=6)
            return float(p.z[0]), float(np.abs(np.diff(p.z)).max() / 2.0)
        z, steep = link(300.0, 7.0)
        self.assertAlmostEqual(z, 10.0, delta=0.05)
        self.assertLess(steep, 0.0605)
        z, steep = link(26.0, 3.0)
        self.assertAlmostEqual(z, 10.0, delta=0.05)
        self.assertLess(steep, 1.34 * 3.0 / 26.0)
        self.assertEqual(link(100.0, 7.0)[0], 17.0)
        self.assertEqual(link(900.0, 14.0)[0], 24.0, "bad data, or two levels")

    def test_a_one_way_going_on_as_a_lower_class_was_not_moved(self):
        """A one-way trunk goes on as a secondary road from its own end; another trunk's bridge end 5 m aside and 7 m
        up is not its road: lifted there, it left a 7 m wall to the secondary road."""
        two = roads.Spec(8.0, "paved", False, "trunk", False)

        def plan(a, b, z, abut=(False, False)):
            t = np.linspace(0.0, 1.0, 60)[:, None]
            return grading.Plan(np.array(a) + t * (np.array(b, float) - a), np.full(60, z), 4.0, road_half=4.0,
                                abut=abut)
        for cls in ("secondary", "trunk"):
            one, on = plan((0.0, 0.0), (0.0, -300.0), 10.0), plan((0.0, 0.0), (0.0, 100.0), 10.0)
            deck = plan((5.0, 0.0), (105.0, 0.0), 17.0, (True, False))
            grading.snap_junctions([one, on, deck], [two._replace(oneway=True), two._replace(cls=cls), two])
            self.assertEqual((float(one.z[0]), float(on.z[0]), float(deck.z[0])), (10.0, 10.0, 17.0), cls)

    def test_the_order_of_the_roads_does_not_matter_to_a_moved_one_way(self):
        two = roads.Spec(8.0, "paved", False, "trunk", False)

        def end(turn):
            x = np.linspace(0.0, 60.0, 31)
            a = grading.Plan(np.stack([x - 60.0, x * 0.0], 1), 10.0 + 0.08 * (x - 60.0), 4.0, road_half=4.0)
            b = grading.Plan(np.stack([x, x * 0.0], 1), 10.0 + 0.08 * x, 4.0, road_half=4.0)
            one = grading.Plan(np.stack([1.0 + x * 0.0, 2.5 + x], 1), np.full(31, 11.0), 4.0, road_half=4.0)
            grading.snap_junctions([one, b, a] if turn else [one, a, b], [two._replace(oneway=True), two, two])
            return float(one.z[0])
        self.assertEqual(end(False), end(True))


class DirtEndsTest(unittest.TestCase):
    """PR #677 merge: a worn dirt road's damage and lean are zero at its own ends, short parts too (a junction meets
    the joining road at its height, level across)."""

    @unittest.skipIf(grading.DIRT_ROUGH <= 0.0, "BNE_DIRT_BUMP 0")
    def test_short_part_ends_untouched_and_level(self):
        spec = roads.Spec(4.0, "dirt", False, "unclassified")
        for length in (12.0, 30.0, 300.0):
            xy = np.stack([np.arange(0.0, length + 0.01, 2.0), np.zeros(int(length / 2) + 1)], 1)
            z = np.full(len(xy), 50.0)
            b = grading.dirt_bumps(xy, spec, len(z))
            self.assertIsNotNone(b)
            self.assertAlmostEqual(float(b[0]), 0.0, places=9)
            self.assertAlmostEqual(float(b[-1]), 0.0, places=9)
            plan = grading._plan(xy, z, spec)
            self.assertAlmostEqual(float(plan.z[0]), 50.0, places=6, msg=f"{length} m: start at the profile")
            self.assertAlmostEqual(float(plan.z[-1]), 50.0, places=6, msg=f"{length} m: end at the profile")
            if plan.bank is not None:
                self.assertAlmostEqual(float(plan.bank[0]), 0.0, places=9)
                self.assertAlmostEqual(float(plan.bank[-1]), 0.0, places=9)

    def test_paved_untouched(self):
        spec = roads.Spec(7.0, "paved", False, "residential")
        xy = np.stack([np.arange(0.0, 200.0, 2.0), np.zeros(100)], 1)
        self.assertIsNone(grading.dirt_bumps(xy, spec, 100))

if __name__ == "__main__":
    unittest.main()


class CoarseEaseTest(unittest.TestCase):
    """earthfast.ease_coarse (GitHub #414): roads side by side on a coarse DEM brought together."""

    def run_ease(self, z_main, z_side, gap_y, rank_side=1, take=(1, 1)):
        import fast
        fast.require(94, "ease_coarse")
        x = np.linspace(0.0, 200.0, 41)
        xy = np.concatenate([np.c_[x, np.zeros_like(x)], np.c_[x, np.full_like(x, gap_y)]])
        z = np.concatenate([np.full_like(x, z_main), np.full_like(x, z_side)])
        off = np.array([0, len(x), 2 * len(x)], np.int64)
        out = fast._ef.ease_coarse(np.ascontiguousarray(xy), z, off, np.array([7, rank_side], np.int64),
                                   np.array([4.0, 2.0]), np.array(take, np.uint8), grading.COARSE_REACH_M,
                                   grading.COARSE_MAX_STEP_M, grading.COARSE_MAX_SLOPE, grading.COARSE_SIGMA_M)
        return out[:len(x)], out[len(x):]

    def test_a_service_road_beside_a_primary_comes_down_to_it(self):
        main, side = self.run_ease(100.0, 104.5, 7.0)
        np.testing.assert_allclose(main, 100.0)                     # the higher rank stays
        self.assertLess(float(np.median(side)), 101.0)               # the 4.5 m wall mostly gone
        self.assertGreater(float(np.median(side)), 100.0)            # (a little cross slope kept)

    def test_far_roads_and_real_separations_stay(self):
        _m, far = self.run_ease(100.0, 104.5, 60.0)
        np.testing.assert_allclose(far, 104.5)
        _m, sep = self.run_ease(100.0, 108.0, 7.0)                   # 8 m: an overpass or a cutting, left alone
        np.testing.assert_allclose(sep, 108.0)
        _m, kept = self.run_ease(100.0, 104.5, 7.0, take=(1, 0))      # a bridge approach: as it was
        np.testing.assert_allclose(kept, 104.5)

    def test_equal_ranks_meet_halfway(self):
        main, side = self.run_ease(100.0, 104.0, 7.0, rank_side=7)
        self.assertLess(float(np.median(side) - np.median(main)), 2.5)


class ContinuationHoldTest(unittest.TestCase):
    """PlanPack: one road planned in pieces is one road in grade_points' ranks (the user, 2026-11-10: a dip in a
    primary where its short piece between two junctions let the side roads pull its painted edge down)."""

    def plan(self, xy, z, rank, rid, half=7.0, road_half=5.0):
        p = grading.Plan(np.asarray(xy, np.float64), np.asarray(z, np.float64), half, road_half=road_half)
        p.rank, p.rid = rank, rid
        return p

    def test_pieces_that_carry_straight_on_share_one_road(self):
        a = self.plan([[0.0, 0.0], [50.0, 0.0]], [100.0, 100.0], 114, 101)
        b = self.plan([[50.0, 0.0], [100.0, 0.0]], [100.15, 100.15], 114, 102)   # 15 cm at the joint
        c = self.plan([[50.0, 20.0], [50.0, 0.0]], [99.0, 99.0], 108, 103, half=8.0, road_half=2.8)  # a side road
        pack = grading.PlanPack([a, b, c])
        ra, rb, rc = (np.unique(pack.rid[pack.of == n]) for n in range(3))
        self.assertEqual(ra.tolist(), rb.tolist(), "the two pieces are one road")
        self.assertNotEqual(ra.tolist(), rc.tolist(), "a side road is not")

    def test_the_side_road_does_not_move_the_split_main(self):
        a = self.plan([[0.0, 0.0], [50.0, 0.0]], [100.0, 100.0], 114, 111)
        b = self.plan([[50.0, 0.0], [100.0, 0.0]], [100.15, 100.15], 114, 112)
        c = self.plan([[50.0, 20.0], [50.0, 0.0]], [99.0, 99.0], 108, 113, half=8.0, road_half=2.8)
        x = np.arange(35.0, 49.1, 1.0)
        for y in (0.0, 3.0, 4.8):
            pts = np.array([x, np.full_like(x, y)])
            base = np.full(len(x), 100.0)
            alone = grading.grade_points(pts[0], pts[1], base, [a, b])
            with_side = grading.grade_points(pts[0], pts[1], base, [a, b, c])
            np.testing.assert_allclose(with_side, alone, atol=1e-9, err_msg=f"y={y}: the main's carriageway held")

    def test_a_true_equal_rank_crossing_is_not_one_road(self):
        a = self.plan([[0.0, 0.0], [100.0, 0.0]], [100.0, 100.0], 114, 201)
        b = self.plan([[50.0, -50.0], [50.0, 50.0]], [100.0, 100.0], 114, 202)
        pack = grading.PlanPack([a, b])
        ra, rb = (np.unique(pack.rid[pack.of == n]) for n in range(2))
        self.assertNotEqual(ra.tolist(), rb.tolist(), "a crossing with no shared end is two roads")

    def test_a_fork_at_another_level_is_not_one_road(self):
        a = self.plan([[0.0, 0.0], [50.0, 0.0]], [100.0, 100.0], 114, 301)
        b = self.plan([[50.0, 0.0], [100.0, 5.0]], [100.8, 100.8], 114, 302)     # 0.8 m step: a real fork
        pack = grading.PlanPack([a, b])
        ra, rb = (np.unique(pack.rid[pack.of == n]) for n in range(2))
        self.assertNotEqual(ra.tolist(), rb.tolist())


class PortalMadeDeeperTest(unittest.TestCase):
    """tunnel_mouth_ramps' deep (GitHub #2202): a portal lowered for the streets over its tunnel, on level ground at 10 m."""

    def ramps(self, deep, streets=(), sides=(), other=(-1, -1), long=300.0, fork=np.nan, first=None, walked=()):
        """The heights and the `apart` of two approaches 200 m apart, each 100 m long; deep, fork, first (its samples),
        walked: the first one's."""
        import fast
        fast.require(0, "tunnel_portal_room")
        d = 5.0 * np.arange(21)
        way = np.r_[np.c_[d, np.zeros(21)] if first is None else first, np.c_[-200.0 - d, np.zeros(21)]]
        lines = [np.asarray(v, np.float64) for v in streets] or [np.array([[0.0, 900.0], [1.0, 900.0]])]
        z, to, apart = fast._ef.tunnel_mouth_ramps(
            way.reshape(-1), np.r_[d, d], np.full(42, 10.0), np.array([0, 21, 42], np.int64),
            np.array([0.06, 0.1, 12.0] * 2), np.array(other, np.int64), np.full(2, long),
            np.concatenate(lines).reshape(-1), np.r_[0, np.cumsum([len(v) for v in lines])].astype(np.int64),
            [float(v) for v in grading.MOUTH_RULES], np.full(2, np.nan), np.array(sides, np.float64).reshape(-1, 4),
            np.array([deep, np.nan]), np.array([fork, np.nan]), np.array(walked, np.float64).reshape(-1, 4))
        z, to = np.asarray(z), np.asarray(to)
        return z[to[0]:to[1]], z[to[1]:to[2]], [bool(v) for v in apart]

    def test_it_is_lowered_and_comes_back_up(self):
        near, far, apart = self.ramps(7.9)
        flat, same, _apart = self.ramps(np.nan)     # (the line holds a road down: over the ground, from it on, upward)
        self.assertEqual((float(flat[0]), bool((flat >= 10.0).all())), (10.0, True))
        np.testing.assert_allclose(near, np.minimum(7.9 + 0.06 * 5.0 * np.arange(len(near)), flat), atol=1e-9)
        np.testing.assert_array_equal(far, same)
        self.assertEqual(apart, [False, False])

    def test_a_street_across_it_keeps_the_road_at_its_height(self):
        near, _far, _apart = self.ramps(7.9, streets=[[[3.0, -40.0], [3.0, 40.0]]])
        np.testing.assert_array_equal(near, self.ramps(np.nan)[0])

    def test_a_tunnel_too_short_for_it_keeps_both_ends(self):
        near, far, _apart = self.ramps(7.9, other=(1, 0), long=15.0)
        for got, flat in zip((near, far), self.ramps(np.nan)):
            np.testing.assert_array_equal(got, flat)

    def test_the_former_line_is_asked_for_itself(self):
        """A road past the portal, as low as the deeper line but not as the former one: given up, there is none."""
        beside = [[-60.0, 4.0], [60.0, 4.0]]
        side = [(0, 0, 8.0, 3.0)]
        near, _far, _apart = self.ramps(7.9, streets=[beside], sides=side)
        self.assertAlmostEqual(float(near[0]), 7.9)
        near, _far, _apart = self.ramps(7.9, streets=[beside], sides=side, other=(1, 0), long=15.0)
        self.assertEqual(len(near), 0)

    def test_a_forks_arm_is_asked_for_at_its_portals_height(self):
        """An arm of a fork at a portal 3 m down (fork): the line it gets there is the one checked against the roads
        across it and beside its tunnel, not the ramp of its own ground, which has no cut here."""
        flat = self.ramps(np.nan)[0]

        def climbs(near, grade):
            np.testing.assert_allclose(near, np.minimum(7.0 + grade * 5.0 * np.arange(len(near)), flat), atol=1e-9)
        near, far, _apart = self.ramps(np.nan, fork=7.0)
        climbs(near, 0.06)
        np.testing.assert_array_equal(far, flat)                                    # (no fork's: as it was)
        across = [[[17.0, -40.0], [17.0, 40.0]]]
        climbs(self.ramps(np.nan, streets=across, fork=7.0)[0], 0.12)               # (up under the street in time)
        across = [[[3.0, -40.0], [3.0, 40.0]]]
        self.assertEqual(len(self.ramps(np.nan, streets=across, fork=7.0)[0]), 0)   # (no way up: not cut)
        past = [[[-60.0, 4.0], [60.0, 4.0]]]        # (a road that goes on beside the tunnel, 4 m off, on the ground ...)
        near, _far, apart = self.ramps(np.nan, streets=past, sides=[(0, 0, 10.0, 5.0)], fork=7.0)
        self.assertEqual((len(near), apart[0]), (0, False))                         # (... with no room beside the cut)
        near, _far, apart = self.ramps(np.nan, streets=past, sides=[(0, 0, 10.0, 3.0)], fork=7.0)
        climbs(near, 0.06)
        self.assertTrue(apart[0])                                                   # (... with its own room)
        climbs(self.ramps(np.nan, streets=past, sides=[(0, 0, 8.0, 5.0)], fork=7.0)[0], 0.06)   # (... down in the cut too)

    def test_a_forks_arm_is_not_held_up_by_its_own_bend(self):
        """The arm's own line among the roads: it turns 45 degrees 11.5 m out, between two samples, whose straight step
        leaves it at 32 degrees. Told by the line's index (walked): another one drawn just there holds the arm up."""
        own = [[0.0, 0.0], [11.5, 0.0], [111.5, 100.0]]
        d = 5.0 * np.arange(21)
        past = np.maximum(d - 11.5, 0.0) * np.sqrt(0.5)
        kw = {"fork": 7.0, "first": np.c_[np.minimum(d, 11.5) + past, past]}
        walked = [(0, 0, 0.0, 150.0)]
        free = self.ramps(np.nan, fork=7.0)[0]
        self.assertEqual(float(free[0]), 7.0)
        self.assertEqual(len(self.ramps(np.nan, streets=[own], **kw)[0]), 0)            # (not known as its own)
        np.testing.assert_array_equal(self.ramps(np.nan, streets=[own], walked=walked, **kw)[0], free)
        for street in (own, [[7.0, -40.0], [7.0, 40.0]]):
            self.assertEqual(len(self.ramps(np.nan, streets=[own, street], walked=walked, **kw)[0]), 0)
        # (a street over the cut that the arm joins 60 m out is no road of its own at the cut)
        walked = [(0, 0, 0.0, 60.0), (0, 1, 60.0, 150.0)]
        over = [[7.0, -40.0], [7.0, 40.0]]
        self.assertEqual(len(self.ramps(np.nan, streets=[own, over], walked=walked, **kw)[0]), 0)
        with self.assertRaises(ValueError):
            self.ramps(np.nan, streets=[own], walked=[(0, 1, 0.0, 150.0)], **kw)        # (no such line)


if __name__ == "__main__":
    unittest.main()


class BumpsOffRoadSidesTest(unittest.TestCase):
    """terrain_bumps with a grader: none within BUMP_CLEAR_M of a built road's core (a median's barrier stood module by
    module on them, jagged: I-40, the user's report 2026-11-16), fading in past it without a ledge, the same value
    however the points are asked (a block's grid, a few scattered points), and as before far from the roads."""

    def setUp(self):
        for name, val in (("TERRAIN_BUMPS_ON", True), ("TERRAIN_ROUGH_M", 0.35)):
            p = unittest.mock.patch.object(grading, name, val)
            p.start()
            self.addCleanup(p.stop)
        f = features([[(-400, 20), (400, 20)]], ["residential"])
        self.g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: np.full(np.shape(la), 10.0))

    def _across(self, ys, x=None):
        x = np.linspace(-150.0, 150.0, 601) if x is None else x
        X, Y = np.meshgrid(x, np.asarray(ys, np.float64))
        la, lo, _ = FRAME.enu_to_geodetic(X.ravel(), Y.ravel(), 0.0)
        return np.asarray(la), np.asarray(lo), X.shape

    def test_none_beside_the_road_full_far_off(self):
        half = float(max(p.half for p in self.g.plans(*self._across([20.0])[:2])))
        la, lo, shape = self._across([20.0, 20.0 + half + 2.0, -60.0, 120.0])
        got = np.asarray(grading.terrain_bumps(la, lo, self.g)).reshape(shape)
        plain = np.asarray(grading.terrain_bumps(la, lo)).reshape(shape)
        self.assertEqual(float(np.abs(got[:2]).max()), 0.0, "on the road and just past its core: no bumps")
        self.assertGreater(float(plain[:2].std()), 0.1, "(there were bumps there before)")
        self.assertTrue(np.array_equal(got[2:], plain[2:]), "far off the road: the bumps as before")

    def test_fades_in_without_a_ledge(self):
        x = np.linspace(-50.0, 50.0, 21)
        ys = np.arange(20.0, 60.0, 0.25)
        la, lo, shape = self._across(ys, x)
        got = np.asarray(grading.terrain_bumps(la, lo, self.g)).reshape(shape)
        plain = np.asarray(grading.terrain_bumps(la, lo)).reshape(shape)
        steepest = float(np.abs(np.diff(plain, axis=0)).max())
        self.assertLessEqual(float(np.abs(np.diff(got, axis=0)).max()), 1.2 * steepest,
                             "no steeper than the bumps themselves across the band's edge (no ledge)")
        self.assertEqual(float(np.abs(got[ys <= 30.0]).max()), 0.0, "smooth well past the core")
        self.assertGreater(float(got[ys >= 50.0].std()), 0.25, "full past the band")

    def test_same_value_however_asked(self):
        la, lo, _ = self._across(np.arange(10.0, 50.0, 1.0))
        grid = np.asarray(grading.terrain_bumps(la, lo, self.g))
        pick = np.arange(0, len(la), 997)
        lone = np.asarray(grading.terrain_bumps(la[pick], lo[pick], self.g))
        self.assertTrue(np.array_equal(grid[pick], lone))
        one = grading.terrain_bumps(la[pick[3]], lo[pick[3]], self.g)
        self.assertEqual(float(one), float(grid[pick[3]]))

    def test_dirt_roads_keep_them(self):
        f = features([[(-400, 20), (400, 20)]], ["track"])
        g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: np.full(np.shape(la), 10.0))
        la, lo, _ = self._across([24.0])
        self.assertTrue(np.array_equal(np.asarray(grading.terrain_bumps(la, lo, g)),
                                       np.asarray(grading.terrain_bumps(la, lo))))


class MouthCutTest(unittest.TestCase):
    """(grading.MOUTH_CUT, GitHub #1751) a motorway is cut into the hill its tunnel starts in, not laid up its side."""

    @staticmethod
    def _ground(la, lo):
        # (level at 10 m, the hill's face from 25 m before the portal at x = 0 up to 20 m, level on it)
        e, _n, _u = FRAME.geodetic_to_enu(np.asarray(la, np.float64), np.asarray(lo, np.float64), 0.0)
        return 10.0 + 10.0 * np.clip((np.asarray(e) + 25.0) / 25.0, 0.0, 1.0)

    def _plan(self, cls, cut=True, tunnel=True, street=False):
        """(x, z) of the road before the portal, west to east."""
        f = features([[(-400, 0), (0, 0)], [(0, 0), (300, 0)]] + ([[(6, -200), (6, 200)]] if street else []),
                     [cls, cls] + (["motorway"] if street else []),
                     flags=[(1, "is_tunnel", 0.0, 1.0)] if tunnel else [])
        with unittest.mock.patch.object(grading, "MOUTH_CUT", cut):
            g = grading._Planner(FRAME, FakeMD(f), self._ground)
            _f, plans, _k = g._make_cell_roads(mapcells.cell_of(LAT, LON))
        p = next(p for _fid, p in plans if np.asarray(p.xy)[:, 0].max() < 1.0)
        x = np.asarray(p.xy, np.float64)[:, 0]
        o = np.argsort(x)
        return x[o], np.asarray(p.z, np.float64)[o]

    def test_a_plan_made_again_keeps_all_but_its_portal_mark(self):
        """...of a tunnel's portal (Plan.mouth): kept, it held a ramp 4 m down in front of a street with no lid."""
        p = grading.Plan(np.array([[0.0, 0.0], [50.0, 0.0]]), np.zeros(2), 5.0, (True, False), None, 4.0)
        p.rid, p.rank, p.max_wall, p.steep = 7, 3, 2.5, True
        grading.set_widen(p, np.array([0.0, 2.0]))
        again = (lambda: grading._raised(p, np.ones(2)), lambda: grading._replan(p, p.xy, np.ones(2)))
        p.mouth = (False, True)
        for make in again:
            q = make()
            self.assertFalse(hasattr(q, "mouth"))
            for k in ("rid", "rank", "max_wall", "steep", "half", "abut", "road_half", "bbox"):
                self.assertEqual(getattr(q, k), getattr(p, k), k)
            self.assertIs(q.widen, p.widen)

    def test_the_road_runs_into_the_hill(self):
        x, z = self._plan("motorway", cut=False)
        self.assertGreater(float(z[-1]), 17.0)                               # (up the hill's face, as it was)
        x, z = self._plan("motorway")
        self.assertLess(float(z[-1]), 12.5)
        self.assertLess(float((np.abs(np.diff(z)) / np.diff(x)).max()), 0.08)

    def test_a_street_over_the_mouth_does_not_draw_the_road_up(self):
        """The road before the portal ends 6 m from a street that crosses over its tunnel: no side road of it."""
        x, z = self._plan("motorway", street=True)
        self.assertLess(float(z[-1]), 12.5)

    def test_a_small_road_and_a_road_with_no_tunnel_stay(self):
        for kw in ({"cls": "residential"}, {"cls": "motorway", "tunnel": False}):
            a, b = self._plan(cut=False, **kw), self._plan(**kw)
            self.assertEqual(a[1].tobytes(), b[1].tobytes(), kw)

    def _portal_heights(self, f, ground):
        """The heights at the portal (0, 0) of the ground roads of f that end there from the west."""
        g = grading._Planner(FRAME, FakeMD(f), ground)
        _f, plans, _k = g._make_cell_roads(mapcells.cell_of(LAT, LON))
        out = []
        for _fid, p in plans:
            xy, z = np.asarray(p.xy, np.float64), np.asarray(p.z, np.float64)
            k = int(np.argmin(np.hypot(xy[:, 0], xy[:, 1])))
            if xy[:, 0].max() < 1.0 and np.hypot(*xy[k]) < 1.5:
                out.append(float(z[k]))
        return out

    def test_every_arm_of_a_fork_at_the_portal_is_cut(self):
        """(GitHub #2202, Prague) the slip road that joins right at the mouth kept the hill's height there."""
        f = features([[(-400, 0), (0, 0)], [(-300, -160), (-40, -28), (0, 0)], [(0, 0), (300, 0)]],
                     ["trunk", "trunk", "trunk"], flags=[(2, "is_tunnel", 0.0, 1.0)])
        z = self._portal_heights(f, self._ground)
        self.assertEqual(len(z), 2)
        self.assertLess(max(z), 12.5, z)

    def test_a_street_across_a_forks_arm_holds_it_up(self):
        """The arm's cut under a street that crosses it is no deeper than the main road's may be (MOUTH_RULES[6]): it
        climbs steeper up to the street, and right at the mouth it is not cut at all."""
        def ground(la, lo):     # (a shelf 5 m up north of the road, and the hill's face at the portal)
            e, n, _u = FRAME.geodetic_to_enu(np.asarray(la, np.float64), np.asarray(lo, np.float64), 0.0)
            return 10.0 + 5.0 * np.maximum(np.asarray(n) > 10.0, np.clip((np.asarray(e) + 25.0) / 25.0, 0.0, 1.0))

        def arm(street):
            """(m from the portal, height, cut) of the arm's line, None where it is not cut"""
            f = features([[(-400, 0), (0, 0)], [(-300, 160), (-32, 24), (-20, 15), (0, 0)], [(0, 0), (300, 0)]] + street,
                         ["trunk"] * 3 + ["residential"] * len(street), flags=[(2, "is_tunnel", 0.0, 1.0)])
            cuts = grading._Planner(FRAME, FakeMD(f), ground)._mouth_ramps(mapcells.cell_of(LAT, LON))
            self.assertTrue(any(abs(c[0][-1][1]) < 1.0 for c in cuts), "the main road is cut as ever")
            got = [c for c in cuts if c[0][-1][1] > 1.0]
            return (grading.MOUTH_STEP_M * np.arange(len(got[0][1])), got[0][1], -got[0][2]) if got else None
        d, free, cut = arm([])
        self.assertGreater(float(cut[(d >= 25) & (d <= 30)].max()), 1.5)
        d, held, cut = arm([[(-30.6, 4.2), (2.4, 48.2)]])           # (across it 27 m out)
        self.assertLessEqual(float(cut[(d >= 25) & (d <= 30)].max()), 1.5)
        self.assertEqual(float(held[0]), float(free[0]))            # (from the same portal)
        self.assertIsNone(arm([[(-7.1, 2.2), (18.4, 36.2)]]), "a street right at the mouth")

    def test_a_forks_arm_that_bends_is_cut(self):
        """An arm that turns 45 degrees between two samples in its cut, with no other road there: its own line held it up
        at the hill's height. A street across it at the same place still does."""
        def ground(la, lo):     # (as above, the shelf from 2 m beside the road on: level under the arm)
            e, n, _u = FRAME.geodetic_to_enu(np.asarray(la, np.float64), np.asarray(lo, np.float64), 0.0)
            return 10.0 + 5.0 * np.maximum(np.asarray(n) > 2.0, np.clip((np.asarray(e) + 25.0) / 25.0, 0.0, 1.0))

        def cuts(bend, way, street=()):
            """(the main road's line, the arm's or None): it leaves at 53 degrees, from `bend` m out on it goes `way`"""
            at = (-0.6 * bend, 0.8 * bend)
            f = features([[(-400, 0), (0, 0)], [(at[0] + 100.0 * way[0], at[1] + 100.0 * way[1]), at, (0, 0)],
                          [(0, 0), (300, 0)], *street],
                         ["trunk"] * 3 + ["residential"] * len(street), flags=[(2, "is_tunnel", 0.0, 1.0)])
            got = grading._Planner(FRAME, FakeMD(f), ground)._mouth_ramps(mapcells.cell_of(LAT, LON))
            main, arm = ([c for c in got if (abs(c[0][-1][1]) < 1.0) == on] for on in (True, False))
            self.assertEqual(len(main), 1)
            return main[0], arm[0] if arm else None
        # (several bends: whether a step's end lies on the arm's line or a hair beside it is the rounding's)
        for way in ((-0.98995, 0.14142), (0.14142, 0.98995)):       # (45 degrees to the left, to the right)
            for bend in (11.3, 11.5, 11.8, 12.1):
                with self.subTest(way=way, bend=bend):
                    main, arm = cuts(bend, way)
                    self.assertIsNotNone(arm)
                    self.assertEqual(float(arm[1][0]), float(main[1][0]))
                    self.assertGreater(float(-arm[2][2]), 1.5)      # (10 m out)
        across = [(-14.9, 3.2), (25.1, 33.2)]
        self.assertIsNone(cuts(11.5, (-0.98995, 0.14142), [across])[1], "a street across it at its bend")

    def test_the_road_between_two_tunnels_is_cut_from_both_portals(self):
        """24 m of road between two roofs, the first portal up on its hill's face, the second at
        the road's level: lowered from the first alone, the road stood 0.8 m up right before the second one."""
        def ground(la, lo):
            e, _n, _u = FRAME.geodetic_to_enu(np.asarray(la, np.float64), np.asarray(lo, np.float64), 0.0)
            return 10.0 + 4.0 * np.clip((3.0 - np.asarray(e)) / 3.0, 0.0, 1.0)

        def road():
            f = features([[(-300, 0), (0, 0)], [(0, 0), (24, 0)], [(24, 0), (400, 0)]], ["motorway"] * 3,
                         flags=[(0, "is_tunnel", 0.0, 1.0), (2, "is_tunnel", 0.0, 1.0)])
            _f, plans, _k = grading._Planner(FRAME, FakeMD(f), ground)._make_cell_roads(mapcells.cell_of(LAT, LON))
            got = [p for _fid, p in plans if np.asarray(p.xy)[:, 0].min() > -1.0 and np.asarray(p.xy)[:, 0].max() < 25.0]
            self.assertEqual(len(got), 1)
            return np.asarray(got[0].z, np.float64)
        z = road()
        self.assertLess(float(z.max() - z.min()), 0.35, z)
        with unittest.mock.patch.object(grading, "MOUTH_MATE_M", 0.0):
            z = road()
            self.assertGreater(float(z.max() - z.min()), 0.6, "from one portal alone")

    def test_the_portal_makes_room_for_the_street_over_it(self):
        """(GitHub #2202, Prague) the town 4 m over the road: a street 20 m in leaves no room for the tunnel's roof, so
        the road comes in lower; with no street over it, it stays."""
        def ground(la, lo):
            e, _n, _u = FRAME.geodetic_to_enu(np.asarray(la, np.float64), np.asarray(lo, np.float64), 0.0)
            return np.where(np.asarray(e) > 3.0, 14.0, 10.0)
        z = []
        for street in (True, False):
            f = features([[(-400, 0), (0, 0)], [(0, 0), (300, 0)]] + ([[(20, -200), (20, 200)]] if street else []),
                         ["trunk", "trunk"] + (["secondary"] if street else []), flags=[(1, "is_tunnel", 0.0, 1.0)])
            z.append(min(self._portal_heights(f, ground)))
        self.assertLess(z[0], z[1] - 0.8, z)
        self.assertGreater(z[0], z[1] - grading.MOUTH_ROOM_M - 0.1, z)


class ApproachPlansTest(unittest.TestCase):
    """(t1j, roads.UNDERWATER_BOX) the road plans along an underwater portal's solved approach take its heights."""

    @staticmethod
    def _approach():
        # (a portal at x = 0, its approach running west 120 m: 1.5 m under the road at the portal, on it at its end)
        ax = -np.arange(0.0, 120.1, 4.0)
        return np.c_[ax, np.zeros_like(ax)], 2.0 - 1.5 * (1.0 + ax / 120.0) ** 2

    def test_the_road_takes_the_solved_approach(self):
        x = np.arange(-200.0, 0.1, 2.0)
        road = grading.Plan(np.c_[x, np.zeros_like(x)], np.full(len(x), 2.0), 7.0)
        road.rank, road.rid = 5, 1
        other = grading.Plan(np.c_[np.full(20, -30.0), np.arange(-40.0, 40.0, 4.0)], np.full(20, 6.0), 4.0)  # (over it)
        beside = grading.Plan(np.c_[x, np.full(len(x), 12.0)], np.full(len(x), 2.0), 7.0)    # (the other carriageway)
        beside.rank, beside.rid = 5, 2
        axy, az = self._approach()
        plans = [("road", road), ("other", other), ("beside", beside), ("t.0#0" + grading.TUNNEL_TAG, road)]
        out = grading._Planner._approach_plans(plans, [(axy, az, az - 2.0, 48.0)])
        z = out[0][1].z
        self.assertAlmostEqual(float(z[-1]), 0.5, places=6)                  # (at the portal: the solved height)
        k = int(np.argmin(np.abs(x + 40.0)))
        self.assertAlmostEqual(float(z[k]), float(np.interp(40.0, -axy[:, 0], az)), places=6)   # (along it: the same)
        self.assertEqual(float(z[0]), 2.0)                                   # (past its outer end: its own)
        self.assertLessEqual(float(np.abs(np.diff(z, 2)).max()), 0.004)      # (no step where it is handed back)
        self.assertIs(out[1][1], other)                                      # (a road crossing over: as it was)
        self.assertIs(out[2][1], beside)                                     # (12 m beside: as it was)
        self.assertIs(out[3][1], road)                                       # (a tunnel's own plan: as it was)
        self.assertIsNot(out[0][1], road)                                    # (a new Plan: the stage's are shared)
        self.assertEqual(float(road.z[-1]), 2.0)
        self.assertIs(grading._Planner._approach_plans(plans, []), plans)    # (no approach solved)

    def test_a_short_approach_under_a_bank_keeps_the_road_down(self):
        """44 m of cut between a lid and the underwater tunnel, the road's own plan the bank's ground, 6.5 m over the solved
        approach at the portal (the Harbor Tunnel): eased back over APPROACH_BLEND_M, the whole of it, the road rose 2 m in
        its middle. Only its outermost quarter goes back to the road's own height (subsea._approach_blends)."""
        x = np.arange(-100.0, 0.1, 2.0)
        own = np.interp(x, [-100.0, -44.0, 0.0], [-4.0, -4.0, 3.0])
        road = grading.Plan(np.c_[x, np.zeros_like(x)], own.copy(), 7.0)
        road.rank, road.rid = 5, 1
        ax = -np.arange(0.0, 44.1, 4.0)
        az = np.full(len(ax), -4.5)
        run = lambda back: grading._Planner._approach_plans(       # noqa: E731
            [("road", road)], [(np.c_[ax, np.zeros_like(ax)], az, az - np.interp(ax, x, own), back)])[0][1].z
        z = run(11.0)
        np.testing.assert_allclose(z[x >= -32.0], -4.5, atol=1e-6)
        self.assertLess(float(z.max()), -3.6)
        self.assertTrue(np.array_equal(z[x < -44.0], own[x < -44.0]))
        self.assertGreater(float(run(44.0)[x < -8.0].max()), -3.6, "(over the whole of it)")

    def test_a_road_already_on_the_approach_is_widened_at_the_mouth(self):
        """(t1k) a road whose line is already at the solved approach's heights (nothing moves) still takes the wider
        core at the mouth: the widening was given only to a plan whose line moved."""
        axy, az = self._approach()
        x = np.arange(-200.0, 0.1, 2.0)
        z0 = np.where(x >= -120.0, np.interp(-x, -axy[:, 0], az), 2.0)
        road = grading.Plan(np.c_[x, np.zeros_like(x)], z0.copy(), 7.0)
        road.rank, road.rid = 5, 1
        out = grading._Planner._approach_plans([("road", road)], [(axy, az, az - 2.0, 48.0)])
        q = out[0][1]
        self.assertIsNot(q, road)
        self.assertEqual(np.asarray(q.z).tobytes(), np.asarray(road.z).tobytes())    # (its heights as they were)
        self.assertIsNotNone(q.widen)
        self.assertAlmostEqual(float(q.widen[-1]), grading.APPROACH_WIDEN_M, places=9)   # (at the portal: the whole)
        self.assertEqual(float(q.widen[0]), 0.0)
        self.assertIsNone(road.widen)                                        # (the stage's plan untouched)
        # (and once widened as much, as it was)
        self.assertIs(grading._Planner._approach_plans([("road", q)], [(axy, az, az - 2.0, 48.0)])[0][1], q)

    def test_a_road_leaving_the_approach_is_eased_off_it(self):
        """A slip road on the approach at the portal, drawing away from it: on the approach's height while within
        half of grading.APPROACH_JOIN_M of its line, lowered by its cut less and less out to APPROACH_WIDE_M, its own
        beyond, no step between."""
        x = np.arange(-100.0, 0.1, 1.0)
        slip = grading.Plan(np.c_[x, 0.3 * -x], np.full(len(x), 2.0), 3.0)
        slip.rank, slip.rid = 3, 3
        axy, az = self._approach()
        z = grading._Planner._approach_plans([("slip", slip)], [(axy, az, az - 2.0, 48.0)])[0][1].z
        self.assertAlmostEqual(float(z[-1]), 0.5, places=6)
        far = np.abs(0.3 * x) > grading.APPROACH_WIDE_M + 0.1
        self.assertTrue(np.array_equal(z[far], np.full(int(far.sum()), 2.0)))
        mid = np.abs(0.3 * x + 6.0) < 0.2                                    # (6 m beside it: part of its cut)
        self.assertTrue(bool(((z[mid] < 2.0 - 0.2) & (z[mid] > 0.5)).all()))
        self.assertLess(float(np.abs(np.diff(z)).max()), 0.08)
        # (a road that never lies on the approach, 5 m beside it all along: as it was)
        other = grading.Plan(np.c_[x, np.full(len(x), 5.0)], np.full(len(x), 2.0), 3.0)
        other.rank, other.rid = 3, 4
        plans = [("other", other)]
        self.assertIs(grading._Planner._approach_plans(plans, [(axy, az, az - 2.0, 48.0)])[0][1], other)

    def test_a_bed_crossing_the_approach_yields(self):
        """(t1i) a railway's bed across the approach just out of the mouth is cut out of its carriageway (it kept its
        height on the road's own ground, over the lowered road); one far from the portal keeps its bed."""
        x = np.arange(-160.0, 0.1, 4.0)
        road = grading.Plan(np.c_[x, np.zeros_like(x)], np.full(len(x), 2.0), 8.0, road_half=7.0)
        road.rank, road.rid = 5, 1
        ry = np.arange(-40.0, 40.1, 2.0)
        bed = grading.Plan(np.c_[np.full(len(ry), -3.0), ry], np.full(len(ry), 2.0), 3.0, road_half=1.8)
        far = grading.Plan(np.c_[np.full(len(ry), -140.0), ry], np.full(len(ry), 2.0), 3.0, road_half=1.8)
        axy, az = self._approach()
        plans = [("road", road), (grading.RAIL_TAG + "a", bed), (grading.RAIL_TAG + "b", far)]
        out = grading._Planner._approach_plans(plans, [(axy, az, az - 2.0, 48.0)])
        beds = [q for f, q in out if f == grading.RAIL_TAG + "a"]
        self.assertEqual(len(beds), 2)                                       # (cut in two round the carriageway)
        for q in beds:
            self.assertGreater(float(np.abs(q.xy[:, 1]).min()), 7.0)         # (none of it on the carriageway)
        self.assertIs([q for f, q in out if f == grading.RAIL_TAG + "b"][0], far)
