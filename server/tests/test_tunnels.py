"""Tunnels (2026-10-17, the user: "tunnels through terrain need to be added"): the floor profile, the tube mesh and the
terrain block's holes at the portals."""
import math
import sys
import types
import unittest
from unittest import mock
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import grading  # noqa: E402
import roadmesh  # noqa: E402
import roads  # noqa: E402

Spec = roads.Spec


def line(x0, x1, step=4.0, y=0.0):
    xs = np.arange(x0, x1 + 1e-9, step)
    return np.c_[xs, np.full(len(xs), y)]


def hill(xy):
    """A mountain over a 1 km tunnel: steep portal faces (1:1) up to 80 m over the line, the portals at 100 m and
    110 m."""
    x = np.asarray(xy, np.float64)[:, 0]
    return 100.0 + 0.01 * x + np.minimum(80.0, np.minimum(x, 1000.0 - x))


class Profile(unittest.TestCase):
    def test_mountain_tunnel_is_straight_between_the_portals(self):
        ln = line(0, 1000)
        z = roads.tunnel_profile([ln], hill)[0]
        self.assertAlmostEqual(z[0], 100.0, places=3)
        self.assertAlmostEqual(z[-1], 110.0, places=3)
        mid = len(z) // 2
        self.assertLess(abs(z[mid] - 105.0), 0.5)               # the straight line, not the ridge
        self.assertTrue((np.diff(z) > -1e-6).all())             # rising steadily

    def test_split_tunnel_is_one_chain(self):
        a, b = line(0, 500), line(500, 1000)
        za, zb = roads.tunnel_profile([a, b], hill)
        self.assertAlmostEqual(za[-1], zb[0], places=6)        # the joint is not a portal at the ridge's height
        self.assertLess(abs(za[-1] - 105.0), 0.5)

    def test_under_a_hollow_it_dips_no_steeper_than_the_grade(self):
        def bay(xy):            # flat land at 5 m, a 1.5 km bay at -10 m in the middle
            x = np.asarray(xy, np.float64)[:, 0]
            return np.where((x > 300) & (x < 1700), -10.0, 5.0)
        ln = line(0, 2000)
        z = roads.tunnel_profile([ln], bay)[0]
        self.assertAlmostEqual(z[0], 5.0, places=3)
        self.assertLess(z[len(z) // 2], -10.0 - roads.TUNNEL_COVER + 1.0)     # under the bed with cover
        s = np.r_[0, np.cumsum(np.hypot(*np.diff(ln, axis=0).T))]
        self.assertTrue((z >= 5.0 - roads.TUNNEL_GRADE * np.minimum(s, s[-1] - s) - 0.5).all())



class SillTest(unittest.TestCase):
    """The ground is cut away in whole 1 m squares, the floor ends at the mouth's own line: a slit across the lanes."""

    def tops(self, portal):
        n = [[0.0, 0.0, 10.0], [10.0, 0.0, 9.5], [20.0, 0.0, 9.0]]
        ch = {"m": "asphalt", "w": 8.0, "tl": 10.0, "p": 1, "n": n, "fixed": True, "deck": True, "tunnel": True, "portal": portal}
        P, T, _uv, _mats, _m = roadmesh.deck([ch], (0.0, 0.0, 0.0))
        tri = P[T]
        nz = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])[:, 2]
        return tri[nz > 1e-6]

    def test_a_floor_goes_on_under_the_ground_before_its_mouth_alone(self):
        self.assertAlmostEqual(self.tops([False, False])[:, :, 0].min(), 0.0, places=3)
        tops = self.tops([True, False])
        self.assertAlmostEqual(tops[:, :, 0].min(), -roadmesh.SILL_M, places=3)
        self.assertAlmostEqual(tops[:, :, 0].max(), 20.0, places=3)
        out = tops.reshape(-1, 3)
        out = out[out[:, 0] < -1e-3]
        # on along the floor's grade (5 %) and SILL_FALL_M under it, as wide as the floor
        np.testing.assert_allclose(out[:, 2], 10.0 + 0.05 * roadmesh.SILL_M - roadmesh.SILL_FALL_M, atol=1e-3)
        self.assertGreaterEqual(np.ptp(out[:, 1]), 8.0 - 1e-3)
        self.assertGreater(roadmesh.SILL_M, 2 ** 0.5 * 1.0)         # (a square's diagonal)


class Holes(unittest.TestCase):
    def test_a_cut_into_a_cliff_opens(self):
        # GitHub #403 (Malibu Canyon Road): the road at the cliff's foot, the next sample far over the vault: no sample
        # between floor and vault, yet the square from the road up the cliff stood across the opening. The squares
        # crossing the opening are cut, the road in front stays, the rock over the vault stays.
        n, sq = 64, 2.0
        x0 = -n * sq / 2
        xs = x0 + np.arange(n) * sq
        X, Y = np.meshgrid(xs, xs)
        u = np.where(X <= 0, 10.0, 40.0)
        part = ("t", Spec(7.0, "paved", False, "primary", False), line(0, 40), np.full(11, 10.0), 0.0)
        m = roads.tunnel_hole_mask([part], u, 0.0, 0.0, sq)
        ix0 = int(np.flatnonzero(xs == 0.0)[0])
        on = np.abs(xs + sq / 2) <= 3.5          # squares across the carriageway
        self.assertTrue(m[on, ix0].all())         # the square from x 0 (the road) to 2 (the cliff): cut
        self.assertFalse(m[:, :ix0 - 1].any())    # the road in front: kept
        self.assertFalse(m[:, ix0 + 1:].any())    # the rock over the vault: kept

    def test_portal_opening_only(self):
        n, sq = 256, 2.0
        cx = cy = 0.0
        x0 = -n * sq / 2
        xs = x0 + np.arange(n) * sq
        X, Y = np.meshgrid(xs, xs)
        u = np.where(X < 0, 10.0, 10.0 + (X / 2.0))             # flat, then a hillside rising 1 m per 2 m
        part = ("t", Spec(7.0, "paved", False, "primary", False), line(0, 200), np.full(51, 10.0), 0.0)
        m = roads.tunnel_hole_mask([part], u, cx, cy, sq)
        hit = np.argwhere(m)
        self.assertTrue(len(hit) > 0)
        hx = xs[hit[:, 1]] + sq / 2         # (a hole sample cuts the engine square it is the south-west corner of)
        hy = xs[hit[:, 0]] + sq / 2
        self.assertTrue((hx >= -2.0).all() and (hx <= 2 * (roadmesh.TUNNEL_H + 1.0)).all())   # the mouth only
        self.assertTrue((np.abs(hy) <= 7.0 / 2 + roadmesh.TUNNEL_SHOULDER + 1.0).all())        # the tube's width
        self.assertFalse(m[:, xs > 40].any())                    # rock over the vault stays


class Mesh(unittest.TestCase):
    def test_tube_and_portal(self):
        pts = np.c_[line(0, 40), np.full(11, 5.0)]
        ch = roads._chunk({**roads.TUNNEL, "deck": True, "tunnel": True}, 7.0, pts)
        ch.update(fixed=True, deck=True, tunnel=True, portal=[True, False])
        P, T, UV, mats, M = roadmesh.tunnel([ch], (0.0, 0.0, 0.0))
        self.assertEqual(mats, [roadmesh.TUNNEL_SIDE, roadmesh.TUNNEL_LIGHT, roadmesh.TUNNEL_INNER])   # (the inside darker)
        lamp = T[M == 1]
        self.assertGreater(len(lamp), 0)                          # the lamps: on both walls, faced into the tube
        self.assertTrue((P[lamp][:, :, 2] < 5.0 + roadmesh.TUNNEL_WALL_H).all())
        ln = np.cross(P[lamp[:, 1]] - P[lamp[:, 0]], P[lamp[:, 2]] - P[lamp[:, 0]])
        cy = P[lamp].mean(1)[:, 1]
        self.assertTrue((ln[:, 1] * cy < 0).all())               # towards the axis (y = 0)
        self.assertTrue((cy > 0).any() and (cy < 0).any())
        self.assertAlmostEqual(P[:, 2].max(), 5.0 + roadmesh.TUNNEL_H + roadmesh.PORTAL_FRAME, places=3)
        tube = P[P[:, 0] > 1.0]                                   # past the portal face
        self.assertAlmostEqual(tube[:, 2].max(), 5.0 + roadmesh.TUNNEL_H, places=3)
        self.assertAlmostEqual(np.abs(tube[:, 1]).max(), 3.5 + roadmesh.TUNNEL_SHOULDER, places=3)
        # tube faces look inward: towards the axis
        tri = T[(P[T[:, 0], 0] > 1.0) & (P[T[:, 1], 0] > 1.0) & (P[T[:, 2], 0] > 1.0)]
        nrm = np.cross(P[tri[:, 1]] - P[tri[:, 0]], P[tri[:, 2]] - P[tri[:, 0]])
        cen = P[tri].mean(axis=1)
        to_axis = np.c_[np.zeros(len(cen)), -cen[:, 1], 5.0 + roadmesh.TUNNEL_H / 2 - cen[:, 2]]
        self.assertTrue(((nrm * to_axis).sum(1) > -1e-9).all())

    def test_tubes_that_meet_are_one_hollow(self):
        # a bore branching off another inside the hill: no wall of either across the other's lanes (GitHub
        # #1213), the walls between them still there; one passing 2.5 m higher keeps its own
        def bore(pts, **more):
            ch = roads._chunk({**roads.TUNNEL, "deck": True, "tunnel": True}, 7.0, pts)
            return {**ch, "fixed": True, "deck": True, "tunnel": True, "portal": [False, False], **more}

        def walls(chunks):
            """(walls 1 m over the floor, near the branch's line y = 4 .. 15, x = 20; near the main bore's line)."""
            P, T, _uv, _mats, M = roadmesh.tunnel(chunks, (0.0, 0.0, 0.0))
            tri = P[T]
            at = (tri[:, :, 2].min(1) < 6.0) & (tri[:, :, 2].max(1) > 6.0)
            self.assertEqual(len(M), len(T))
            lo, hi = tri[:, :, :2].min(1), tri[:, :, :2].max(1)
            mouth = at & (lo[:, 0] < 21.0) & (hi[:, 0] > 19.0) & (lo[:, 1] < 6.0) & (hi[:, 1] > 4.0)
            own = at & (lo[:, 0] < 21.0) & (hi[:, 0] > 19.0) & (lo[:, 1] < 1.0) & (hi[:, 1] > -1.0)
            return int(mouth.sum()), int(own.sum()), int(at.sum())
        main = bore(np.c_[line(0, 40), np.full(11, 5.0)])
        side = np.c_[np.full(11, 20.0), np.linspace(0.0, 40.0, 11), np.full(11, 5.0)]
        alone = walls([main])
        self.assertGreater(alone[0], 0)
        got = walls([main, bore(side)])
        self.assertEqual(got[:2], (0, 0))
        self.assertGreater(got[2], alone[2])
        self.assertGreater(walls([main, bore(side + [0.0, 0.0, 2.5])])[0], 0)
        # a lane in the open going out through the wall (part of a mapped tunnel): as wide as the lane
        out = {**roads._chunk(roads.DECK, 4.0, side), "open_lane": True}
        self.assertEqual(walls([main, out])[0], 0)

    def test_no_tunnel_no_mesh(self):
        ch = roads._chunk(roads.DECK, 7.0, np.c_[line(0, 40), np.full(11, 5.0)])
        self.assertIsNone(roadmesh.tunnel([ch], (0.0, 0.0, 0.0)))


class OpenUnderpass(unittest.TestCase):
    def chunks(self, elev):
        from test_roads import features, FRAME, M_LAT
        f = features([[(-100, 0), (100, 0)]], ["residential"], flags=[(0, "is_tunnel")])
        tp = roads.TunnelProfiles(FRAME, lambda key: f, elev)
        return roads._tunnel_chunks(tp, [f], (-128.0, -128.0, 128.0, 128.0))

    def test_flat_ground_is_a_road_in_the_open(self):
        # a 'tunnel' under a park bridge in a trench: the ground over it never rises TUNNEL_OPEN_COVER over the road
        ch = self.chunks(lambda la, lo: np.full(np.shape(la), 10.0))
        self.assertTrue(ch)
        self.assertFalse(any(c.get("tunnel") for c in ch), "no tube or portals")
        self.assertTrue(any(c["m"] == roads.LOOK["paved"]["m"] for c in ch), "the road on the ground")

    def test_under_a_hill_keeps_its_tube(self):
        from test_roads import LON, M_LON

        def hill(la, lo):
            e = (np.asarray(lo) - LON) * M_LON
            return 10.0 + np.maximum(0.0, 40.0 - np.abs(e) * 0.4)
        ch = self.chunks(hill)
        self.assertTrue(any(c.get("tunnel") for c in ch))


class LowArch(unittest.TestCase):
    @mock.patch.object(roads, "MAPPED_RANGES", lambda: False)     # (the default mode's arch: t1k's clearance rule aside)
    def test_a_park_bridge_is_a_low_stone_arch(self):
        # 5 m of ground over a short 'tunnel' (Central Park's West Drive over the 86th Street Transverse): a tube that
        # fits under it (ground - TUNNEL_SOIL_M), of stone, straight between its portals; no lamps
        from test_roads import features, FRAME, LON, M_LON
        f = features([[(-20, 0), (20, 0)]], ["residential"], flags=[(0, "is_tunnel")])

        def arch(la, lo):
            e = (np.asarray(lo) - LON) * M_LON
            return 10.0 + np.where(np.abs(e) < 15.0, 5.0, 0.0)
        tp = roads.TunnelProfiles(FRAME, lambda key: f, arch)
        ch = roads._tunnel_chunks(tp, [f], (-128.0, -128.0, 128.0, 128.0))
        tube = [c for c in ch if c.get("tunnel")]
        self.assertTrue(tube)
        h = tube[0]["tunnel_h"]
        self.assertAlmostEqual(h, 5.0 - roads.TUNNEL_SOIL_M, delta=0.3)
        zs = np.concatenate([np.asarray(c["n"])[:, 2] for c in tube])
        self.assertLess(np.ptp(zs), 0.1, "straight, no dip")
        for c in tube:
            c["portal"] = [True, True]
        P, T, UV, mats, M = roadmesh.tunnel(tube, (0.0, 0.0, 0.0))
        self.assertIn(roadmesh.TUNNEL_STONE, mats)
        self.assertNotIn(1, set(M.tolist()), "no lamps under an arch")
        # its face to just over the ground over the portal (15 m here; the entrance's headwall a parapet over it,
        # portals.LOOKS), its top stone under that
        import portals
        self.assertLess(P[:, 2].max(), 15.0 + max(roads.PORTAL_GROUND_M, portals.LOOKS[3][4] if portals.ON else 0) + 0.01)


    def test_a_tube_too_low_for_its_way_stays_under_a_road(self):
        # GitHub #1688, #1292 (roads.MAPPED_RANGES): a farm track's 40 m under a motorway's 5 m bank, too short for its
        # floor to go down the 0.9 m its clearance asks for. Opened, its trench ran 4 m deep through the motorway.
        from test_roads import features, FRAME, LON, M_LON

        def bank(la, lo):
            e = (np.asarray(lo) - LON) * M_LON
            return 10.0 + np.where(np.abs(e) < 15.0, 5.0, 0.0)

        def tubes(over):
            lines, cls, fl = [[(-20, 0), (20, 0)]], ["service"], [(0, "is_tunnel")]
            if over:
                lines, cls = lines + [[(0, -100), (0, 100)]], cls + ["motorway"]
            f = features(lines, cls, flags=fl)
            tp = roads.TunnelProfiles(FRAME, lambda key: f, bank)
            return [c for c in roads._tunnel_chunks(tp, [f], (-128.0, -128.0, 128.0, 128.0)) if c.get("tunnel")]
        with mock.patch.object(roads, "MAPPED_RANGES", lambda: True):
            self.assertFalse(tubes(False), "(no road over it: an open cutting, as before)")
            tube = tubes(True)
        self.assertTrue(tube, "covered under the motorway")
        self.assertLess(max(c["tunnel_h"] for c in tube) + 10.0 + roads.UNDER_ROAD_SOIL_M, 15.0, "under its lanes")

    def test_the_lowest_tube_under_a_road(self):
        room = lambda h: h + roads.UNDER_ROAD_SOIL_M - roads.BORE_FIT_M      # noqa: E731
        self.assertEqual(roads.low_tube_under(room(5.0), 3.6), 3.6)
        self.assertAlmostEqual(roads.low_tube_under(room(3.0), 3.6), 3.0)
        self.assertIsNone(roads.low_tube_under(room(2.5), 3.6), "no room for one")

    def test_a_motorway_s_low_arch_is_concrete(self):
        # the Gotthard road tunnel's portal at Goeschenen (a cut-and-cover box under a meadow) stood as a park's stone arch
        from test_roads import features, FRAME, LON, M_LON
        f = features([[(-20, 0), (20, 0)]], ["motorway"], flags=[(0, "is_tunnel")])

        def arch(la, lo):
            e = (np.asarray(lo) - LON) * M_LON
            return 10.0 + np.where(np.abs(e) < 15.0, 5.0, 0.0)
        tp = roads.TunnelProfiles(FRAME, lambda key: f, arch)
        tube = [c for c in roads._tunnel_chunks(tp, [f], (-128.0, -128.0, 128.0, 128.0)) if c.get("tunnel")]
        self.assertTrue(tube and all(c.get("concrete") for c in tube))
        for c in tube:
            c["portal"] = [True, True]
        _P, _T, _UV, mats, M = roadmesh.tunnel(tube, (0.0, 0.0, 0.0))
        used = {mats[i] for i in set(M.tolist())}
        self.assertFalse(used & {roadmesh.TUNNEL_STONE, roadmesh.TUNNEL_STONE_IN}, used)


class PortalCover(unittest.TestCase):
    def test_a_major_road_s_shallow_open_end_is_covered_a_park_road_s_is_not(self):
        # the Gotthard road tunnel's north portal: a cut-and-cover box under ~3 m of meadow, then the mountain
        kinds = np.array([0, 0, 0, 0, 2, 2, 2, 2, 0])
        cover = np.array([3.0, 3.0, 2.5, 3.5, 50.0, 80.0, 60.0, 9.0, 0.2])
        trunk = Spec(9.0, "paved", False, "trunk")
        got = roads.portal_cover(kinds, cover, trunk)
        self.assertEqual(got[:4].tolist(), [1, 1, 1, 1])
        self.assertEqual(got[-1], 0, "no ground over it: an open approach stays open")
        park = Spec(7.0, "paved", False, "secondary")
        self.assertEqual(roads.portal_cover(kinds, cover, park).tolist(), kinds.tolist())
        self.assertEqual(roads.portal_cover(np.zeros(5, np.int64), np.full(5, 3.0), trunk).tolist(), [0] * 5)

    def test_a_ramp_out_of_a_street_is_covered_only_where_the_ground_over_it_is(self):
        # I-395's ramp in Washington: it leaves a street at grade, the ground over it rising to the tube; covered whole
        # (the run's median) its box stood 5 m out of the street it leaves
        trunk = Spec(9.0, "paved", False, "motorway")
        kinds = np.array([0, 0, 0, 0, 0, 0, 0, 0, 1, 1])
        cover = np.array([0.0, 0.5, 1.0, 1.6, 1.8, 2.0, 2.4, 3.0, 5.0, 6.0])
        s = np.arange(10) * 4.0
        with mock.patch.object(roads, "PORTAL_RUN_ON", True):
            self.assertEqual(roads.portal_cover(kinds, cover, trunk, s).tolist(), [0, 0, 0, 1, 1, 1, 1, 1, 1, 1])
        with mock.patch.object(roads, "PORTAL_RUN_ON", False):
            self.assertEqual(roads.portal_cover(kinds, cover, trunk, s).tolist(), [1] * 10)

    def test_a_short_end_run_is_the_tube_it_leads_into(self):
        # CA-1's northbound Tom Lantos bore: a 4 m low arch before the full tube, a notch of sky over its short face
        trunk = Spec(5.8, "paved", False, "trunk")
        kinds = np.array([0, 2, 2, 2, 2])
        cover = np.array([3.0, 20.0, 50.0, 60.0, 40.0])
        self.assertEqual(roads.portal_cover(kinds, cover, trunk, np.array([0.0, 4.0, 8.0, 12.0, 16.0])).tolist(),
                         [2, 2, 2, 2, 2])
        self.assertEqual(roads.portal_cover(kinds, cover, trunk, np.array([0.0, 30.0, 34.0, 38.0, 42.0]))[0], 1,
                         "a long one stays a low arch")



class ArchRaise(unittest.TestCase):
    def test_ground_over_a_low_arch_stays_over_its_vault(self):
        xy = np.array([[0.0, 0.0], [30.0, 0.0]])
        part = ("a", Spec(7.0, "paved", False, "residential"), xy, np.array([10.0, 10.0]), 0.0)
        px = np.array([1.0, 15.0, 15.0, 15.0, 40.0])
        py = np.array([0.0, 0.0, 4.0, 20.0, 0.0])
        z = np.array([10.0, 12.0, 12.0, 12.0, 12.0])
        out = roads.arch_raise([part], {"a": 4.0}, px, py, z)
        self.assertAlmostEqual(out[0], 9.98, msg="the mouth: flat at the floor (cut away)")
        wet = roads.arch_raise([part], {"a": 4.0}, px, py, z, handover_parts={"a"})
        self.assertAlmostEqual(wet[0], 10.0)
        self.assertAlmostEqual(out[1], 10.0 + 4.0 + roads.ARCH_SOIL_MIN)
        self.assertAlmostEqual(out[2], 10.0 + 4.0 + roads.ARCH_SOIL_MIN, msg="beside the vault too")
        self.assertEqual(out[3], 12.0, "away from it as it was")
        self.assertEqual(out[4], 12.0, "past its portal as it was")
        self.assertTrue(np.array_equal(roads.arch_raise([part], {}, px, py, z), z), "a full tunnel: nothing")

    def test_the_ground_on_the_outer_side_of_a_bend_is_raised_too(self):
        # a slip road's tunnel curving under a motorway: single samples past one segment's end and before the next one's
        # start stayed at the ground below, and the squares round them were holes in the motorway's lanes
        a = np.radians(np.arange(0.0, 61.0, 6.0))
        line = np.cumsum(np.r_[[[0.0, 0.0]], 4.0 * np.c_[np.cos(a), np.sin(a)]], axis=0)
        sp = Spec(13.0, "paved", False, "trunk")
        grid = np.arange(-64.0, 64.0)
        x, y = np.meshgrid(grid, grid)
        # (and one sharp bend beside each portal, its flat mouth reaching over the bend)
        ends = np.array([[-20.0, 1.0], [-18.0, 0.0], [20.0, 0.0], [22.0, 1.0]])
        for xy in (line, line[::-1].copy(), line * [1.0, -1.0], ends, ends[::-1].copy()):
            part = ("a", sp, xy, np.full(len(xy), 10.0), 0.0)
            z = roads.arch_raise([part], {"a": 5.0}, x.ravel(), y.ravel(), np.full(x.size, 13.0))
            d, s = np.full(x.size, np.inf), np.zeros(x.size)
            arc = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
            for j, (p, q) in enumerate(zip(xy[:-1], xy[1:])):
                t = np.clip((np.c_[x.ravel(), y.ravel()] - p) @ (q - p) / ((q - p) @ (q - p)), 0.0, 1.0)
                e = np.hypot(*(p + t[:, None] * (q - p) - np.c_[x.ravel(), y.ravel()]).T)
                near = e < d
                d[near], s[near] = e[near], (arc[j] + t * (arc[j + 1] - arc[j]))[near]
            over = (d < sp.width / 2 + 1.0) & (s > roads.LOW_HOLE_M + 0.01) & (s < arc[-1] - roads.LOW_HOLE_M - 0.01)
            self.assertGreater(int(over.sum()), 300)
            np.testing.assert_allclose(z[over], 15.0 + roads.ARCH_SOIL_MIN)
            # (so no square further in than a mouth's own is a hole)
            mask = roads.tunnel_hole_mask([part], z.reshape(x.shape), 0.0, 0.0, 1.0, {"a": 5.0})
            self.assertTrue(mask.any(), "the mouths are cut")
            inside = (s > roads.LOW_HOLE_M + 3.0) & (s < arc[-1] - roads.LOW_HOLE_M - 3.0)
            self.assertFalse((mask.ravel() & inside).any())

    def test_a_ramp_that_turns_back_near_itself_keeps_the_ground_over_its_higher_leg(self):
        a = np.radians(np.arange(-90.0, 91.0, 10.0))
        xy = np.r_[[[-30.0, -6.0]], 6.0 * np.c_[np.cos(a), np.sin(a)], [[-30.0, 6.0]]]
        arc = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
        zf, hw = 10.0 + 0.08 * arc, 9.0 / 2 + 1.0
        x, y = (v.ravel() for v in np.meshgrid(np.arange(-20.0, 14.0), np.arange(-13.0, 14.0)))
        z = roads.arch_raise([("a", Spec(9.0, "paved", False, "trunk"), xy, zf, 0.0)], {"a": 5.0}, x, y, np.full(x.size, 12.0))
        n = 0
        for j, (p, q) in enumerate(zip(xy[:-1], xy[1:])):
            t = (np.c_[x, y] - p) @ (q - p) / ((q - p) @ (q - p))
            on = (t >= 0) & (t <= 1) & (np.hypot(*(p + t[:, None] * (q - p) - np.c_[x, y]).T) <= hw)
            roof = (zf[j] + t * (zf[j + 1] - zf[j]) + 5.0 + roads.ARCH_SOIL_MIN)[on]
            n += len(roof)
            self.assertTrue((z[on] >= roof - 1e-6).all())
        self.assertGreater(n, 300)

    def test_adjacent_box_fill_keeps_the_graded_lane_at_a_box_mouth(self):
        sp = Spec(7., "paved", False, "motorway")
        road = ("a", sp, np.array([[0., 0.], [30., 0.]]), np.zeros(2), 0.)
        cross = ("b", sp, np.array([[-1., -20.], [-1., 20.]]), np.zeros(2), 0.)
        x = np.array([-0.5, -0.5])
        y = np.array([0., 10.])
        heights = {"a": 5., "b": 5.}
        mouths = {"a": (True, False), "b": (False, False)}
        for parts in ([road, cross], [cross, road]):
            z = roads.arch_raise(parts, heights, x, y, np.zeros(2), mouths, {"a", "b"})
            self.assertEqual(z[0], 0.)
            self.assertEqual(z[1], 5. + roads.ARCH_SOIL_MIN)

class Sections(unittest.TestCase):
    """A long 'tunnel' cut by its cover (Central Park's 79th Street Transverse, 683 m in the map: a sunken road with
    arches and a short rock tunnel, drawn as one concrete tube, 2026-10-17)."""

    def ground(self):
        s = np.arange(0.0, 400.0 + 1e-9, 4.0)
        g = np.full(len(s), 10.0)
        g[(s > 60) & (s < 100)] = 15.5           # a park bridge: a low arch
        g[(s > 200) & (s < 300)] = 25.0          # a hill: a full tunnel
        return s, g

    def test_kinds(self):
        s, g = self.ground()
        floor, k = roads.tunnel_sections(s, g)
        self.assertTrue(np.allclose(floor, 10.0))
        self.assertTrue((k[(s > 64) & (s < 96)] == 1).all())
        self.assertTrue((k[(s > 204) & (s < 296)] == 2).all())
        self.assertTrue((k[(s < 56) | ((s > 104) & (s < 196)) | (s > 304)] == 0).all())

    def test_short_gaps_merge(self):
        s, g = self.ground()
        g[(s > 240) & (s < 246)] = 11.0          # a dip under a full tunnel's cover: one tunnel still
        _f, k = roads.tunnel_sections(s, g)
        self.assertTrue((k[(s > 204) & (s < 296)] == 2).all())

    @mock.patch.object(roads, "MAPPED_RANGES", lambda: False)     # (the default mode's arch: t1k's clearance rule aside)
    def test_one_line_three_parts(self):
        from test_roads import features, FRAME, LON, M_LON
        f = features([[(-200, 0), (200, 0)]], ["residential"], flags=[(0, "is_tunnel")])
        s0, g0 = self.ground()

        def elev(la, lo):
            e = (np.asarray(lo) - LON) * M_LON + 200.0
            return np.interp(e, s0, g0)
        tp = roads.TunnelProfiles(FRAME, lambda key: f, elev)
        box = (-256.0, -256.0, 256.0, 256.0)
        ch = roads._tunnel_chunks(tp, [f], box)
        tube = [c for c in ch if c.get("tunnel")]
        hs = sorted({round(c["tunnel_h"], 2) for c in tube})
        self.assertEqual(len(hs), 2, "a low arch and a full tube")
        self.assertAlmostEqual(hs[0], 5.5 - roads.TUNNEL_SOIL_M, delta=0.3)
        self.assertEqual(hs[1], roadmesh.TUNNEL_H)
        self.assertTrue(any(c["m"] == roads.LOOK["paved"]["m"] for c in ch), "open road between them")
        parts = tp.parts([f], box)
        self.assertEqual(len(parts), 2)
        self.assertTrue(all(tp.mouth(p[0]) == (True, True) for p in parts))

    def test_no_hole_where_an_arch_meets_a_tunnel(self):
        # a low arch running straight on into a full tunnel: no mouth inside the hill
        xy = np.array([[0.0, 0.0], [30.0, 0.0]])
        part = ("a", Spec(7.0, "paved", False, "residential"), xy, np.array([10.0, 10.0]), 0.0)
        sq, n = 1.0, 64
        u = np.full((n, n), 15.0)
        u[:, :] = 10.0 + 0.0 * u                 # ground at the floor: a mouth would be cut
        m_both = roads.tunnel_hole_mask([part], u, 15.0, 0.0, sq, {"a": 4.0})
        m_one = roads.tunnel_hole_mask([part], u, 15.0, 0.0, sq, {"a": 4.0}, {"a": (True, False)})
        xs = 15.0 - n * sq / 2 + np.arange(n) * sq
        # (the squares from the flat mouth band, LOW_HOLE_M, up to the soil: about LOW_HOLE_M in from each portal)
        self.assertTrue(m_both[:, xs > 25].any())
        self.assertFalse(m_one[:, xs > 25].any())
        self.assertTrue(m_one[:, xs < 4].any())

    def test_a_low_arch_s_mouth_cuts_no_square_past_its_portal(self):
        # GitHub #450 (Malaga): a portal facing +x had the squares of its last samples cut, reaching a grid step out
        # past the face into the open road in front (a hole cars fell through)
        for sq in (1.0, 2.0):
            xy = np.array([[0.0, 0.0], [30.0, 0.0]])
            part = ("a", Spec(7.0, "paved", False, "residential"), xy, np.array([10.0, 10.0]), 0.0)
            n = 64
            u = np.full((n, n), 10.0)
            m = roads.tunnel_hole_mask([part], u, 15.0, 0.0, sq, {"a": 4.0})
            xs = 15.0 - n * sq / 2 + np.arange(n) * sq
            iy, ix = np.nonzero(m)
            self.assertTrue(len(ix))
            self.assertLessEqual((xs[ix] + sq).max(), 30.0 + 1e-6, sq)      # (a square spans [x, x + sq])
            self.assertGreaterEqual(xs[ix].min(), 0.0 - 1e-6, sq)

    def test_an_underwater_box_s_mouth_band_is_cut_but_never_past_its_portal_or_beside_it(self):
        # (BNE_ROADSYS=surface, earthfast 640) an underwater tunnel's box: its flat mouth band, level with its floor, was
        # terrain under the box's floor (Fort McHenry, 2026-11-26); cut with band, only the squares wholly on the arch
        sq, n = 1.0, 64
        xy = np.array([[0.0, 0.0], [30.0, 0.0]])
        part = ("p.0#0", Spec(7.0, "paved", False, "motorway"), xy, np.array([10.0, 10.0]), 0.0)
        u = np.full((n, n), 10.0 - 0.02)            # (arch_raise: the band 2 cm under the floor; the rest too here)
        xs = 15.0 - n * sq / 2 + np.arange(n) * sq
        ys = -n * sq / 2 + np.arange(n) * sq
        with mock.patch.object(roads, "UNDERWATER_BOX", True), mock.patch.object(roads, "MOUTH_HANDOVER", False):
            plain = roads.tunnel_hole_mask([part], u, 15.0, 0.0, sq, {"p.0#0": 5.0})
            other = roads.tunnel_hole_mask([part], u, 15.0, 0.0, sq, {"p.0#0": 5.0}, None, {"q.0"})
            cut = roads.tunnel_hole_mask([part], u, 15.0, 0.0, sq, {"p.0#0": 5.0}, None, {"p.0"})
        # (t1i, MOUTH_HANDOVER: the band keeps its terrain, lowered under the slab and handed over on the lattice)
        with mock.patch.object(roads, "UNDERWATER_BOX", True), mock.patch.object(roads, "MOUTH_HANDOVER", True):
            np.testing.assert_array_equal(
                roads.tunnel_hole_mask([part], u, 15.0, 0.0, sq, {"p.0#0": 5.0}, None, {"p.0"}), plain)
        with mock.patch.object(roads, "UNDERWATER_BOX", False):
            off = roads.tunnel_hole_mask([part], u, 15.0, 0.0, sq, {"p.0#0": 5.0}, None, {"p.0"})
        np.testing.assert_array_equal(plain, other)        # (not a solved underwater part: as before)
        np.testing.assert_array_equal(plain, off)          # (off: as before)
        self.assertTrue((cut & ~plain).any(), "the band cut")
        self.assertFalse((plain & ~cut).any())
        iy, ix = np.nonzero(cut & ~plain)           # (the band's own squares)
        self.assertLessEqual((xs[ix] + sq).max(), 30.0 + 1e-6)         # (never past the portal: GitHub #450)
        self.assertGreaterEqual(xs[ix].min(), 0.0 - 1e-6)
        hw = 3.5 + roadmesh.TUNNEL_SHOULDER + roads.TUNNEL_HOLE_MARGIN
        self.assertLessEqual(np.abs(np.r_[ys[iy], ys[iy] + sq]).max(), hw + 1e-6)    # (never beside the tube)
        # the band itself: the squares wholly within LOW_HOLE_M of the west portal, across the floor
        band = (xs[ix] >= 0.0) & (xs[ix] + sq <= roads.LOW_HOLE_M) & (np.abs(ys[iy] + sq / 2) < 3.5)
        self.assertGreaterEqual(int(band.sum()), 2 * 6)


class TwinTunnels(unittest.TestCase):
    """GitHub #84: two carriageways 9.5 m apart, each an 11 m road in its own tube, the tubes through each other."""

    def parts(self, gap=9.5, length=220.0, dz=0.0):
        a = ("a", Spec(11.0, "paved", False, "trunk"), np.array([[0.0, 0.0], [length, 0.0]]), np.array([10.0, 11.0]), 0.0)
        b = ("b", Spec(11.0, "paved", False, "trunk"), np.array([[length, gap], [0.0, gap]]),
             np.array([11.0 + dz, 10.0 + dz]), 0.0)
        return [a, b]

    def test_found_with_a_midline_and_a_width_round_both(self):
        tw = roads.twin_tunnels(self.parts())
        self.assertEqual(len(tw), 1)
        i, j, mid, width = tw[0]
        self.assertEqual((i, j), (0, 1))
        self.assertTrue(np.allclose(mid[:, 1], 4.75))
        self.assertAlmostEqual(width, 9.5 + 11.0)
        self.assertAlmostEqual(float(mid[0, 2]), 10.0, places=6)
        self.assertEqual(roads.twin_tunnels(self.parts(gap=40.0)), [], "apart: two tubes")
        self.assertEqual(roads.twin_tunnels(self.parts(dz=5.0)), [], "one over the other: two tubes")

    def test_underwater_twin_shoulders_follow_each_floor_between_axis_samples(self):
        # The two floors bend in opposite directions, leaving the shared axis level.
        sp = Spec(7.0, "paved", False, "motorway")
        x = np.arange(0.0, 21.0, 2.0)
        dz = np.maximum(0.0, 0.10 - np.abs(x - 6.0) * 0.025)
        parts = [("a.0#0", sp, np.c_[x, x * 0], -dz, 0.0),
                 ("b.0#0", sp, np.c_[x, x * 0 + 9.0][::-1], dz[::-1], 0.0)]
        tunnels = types.SimpleNamespace(subsea={"a.0", "b.0"}, parts=lambda cells, box: parts)
        with mock.patch.object(roads, "UNDERWATER_BOX", True):
            chunks = roads._tunnel_chunks(tunnels, [], (-1.0, -20.0, 21.0, 20.0))
        shell, = [c for c in chunks if c.get("tube_only")]
        verts = roadmesh.tunnel([shell], (0.0, 0.0, 0.0))[0]
        at = verts[np.isclose(verts[:, 0], 6.0, atol=0.05)]
        for left, height in ((True, 0.10), (False, -0.10)):
            shoulder = at[(at[:, 1] > 4.5) == left]
            self.assertTrue(np.any(np.isclose(shoulder[:, 2], height, atol=0.002)))
        self.assertAlmostEqual(float(at[:, 2].max()), roadmesh.TUNNEL_H, places=3)

    def test_own_sections_and_continuations_not_twins(self):
        # CA-1's northbound Tom Lantos bore: a 4 m low-arch section at its portal, then the 1.3 km tube, paired as
        # twins, the tube left out (2026-11-09)
        sp = Spec(5.8, "paved", False, "trunk")
        stub = ("w.0#0", sp, np.array([[0.0, 0.0], [4.0, 0.0]]), np.array([10.0, 10.1]), 0.0)
        tube = ("w.0#1", sp, np.array([[4.0, 0.0], [600.0, 0.0]]), np.array([10.1, 22.0]), 0.0)
        self.assertEqual(roads.twin_tunnels([stub, tube]), [], "one tunnel's own sections")
        other = ("v.0#0", sp, np.array([[0.0, 0.0], [4.0, 0.0]]), np.array([10.0, 10.1]), 0.0)
        self.assertEqual(roads.twin_tunnels([other, tube]), [], "another segment going on from its end")
        # (twin bores still pair when one is mapped as several sections)
        a, b = self.parts()
        self.assertEqual(len(roads.twin_tunnels([("a.0#1",) + a[1:], ("b.0#0",) + b[1:]])), 1)

    def test_chunks_one_tube_round_both(self):
        class T:
            def __init__(self, parts):
                self._p = parts

            def parts(self, cells, exact):
                return self._p
        ch = roads._tunnel_chunks(T(self.parts()), [], (-50.0, -50.0, 300.0, 300.0))
        tubes = [c for c in ch if c.get("tunnel") and not c.get("no_tube")]
        self.assertTrue(tubes and all(c.get("tube_only") and not c.get("deck") for c in tubes))
        floors = [c for c in ch if c.get("no_tube")]
        self.assertEqual(len({round(c["n"][0][1], 1) for c in floors}), 2, "both carriageways' floors")
        self.assertTrue(all(c.get("deck") for c in floors))
        mesh = roadmesh.tunnel(ch, (0.0, 0.0, 0.0))
        self.assertIsNotNone(mesh)
        P = mesh[0]
        self.assertLess(float(P[:, 1].min()), -5.5)     # the walls outside both carriageways
        self.assertGreater(float(P[:, 1].max()), 9.5 + 5.5)

    def test_a_row_of_four_underwater_bores_one_tube(self):
        # (t1g, UNDERWATER_BOX) Fort McHenry's four 14 m bores 11-15 m apart: twin_tunnels paired two and two, the
        # inner tubes' walls in the neighbouring bores' lanes; a row of solved underwater bores is one tube round all
        sp = Spec(14.0, "paved", True, "motorway")
        ys, x0s = (0.0, 11.3, 25.9, 36.6), (0.0, 4.5, 9.0, 13.5)
        parts = [(f"w{k}.0#0", sp, np.array([[x0, y], [400.0, y]]), np.array([-3.0, -3.0]), 0.0)
                 for k, (y, x0) in enumerate(zip(ys, x0s))]

        class T:
            subsea = frozenset(f"w{k}.0" for k in range(4))

            def parts(self, cells, exact):
                return parts
        with mock.patch.object(roads, "UNDERWATER_BOX", True):
            ch = roads._tunnel_chunks(T(), [], (-50.0, -50.0, 450.0, 100.0))
            rows = roads.bore_rows(parts, T.subsea)
            self.assertEqual(roads.bore_rows(parts, frozenset()), [], "not solved underwater: none")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], [0, 1, 2, 3])
        tubes = [c for c in ch if c.get("tunnel") and not c.get("no_tube")]
        self.assertTrue(tubes and all(c.get("tube_only") for c in tubes))
        self.assertEqual({round(float(c["w"]), 3) for c in tubes}, {36.6 + 14.0})
        floors = [c for c in ch if c.get("no_tube")]
        self.assertEqual(len({round(c["n"][0][1], 1) for c in floors}), 4)
        self.assertTrue(all(c.get("twin_floor") for c in floors))
        # off (the default mode): paired two and two as before
        ch0 = roads._tunnel_chunks(T(), [], (-50.0, -50.0, 450.0, 100.0))
        self.assertGreater(len({round(float(c["w"]), 3) for c in ch0 if c.get("tube_only")}), 0)
        self.assertFalse(any(c.get("twin_floor") for c in ch0))

    def test_holes_round_both_and_their_mouths(self):
        parts = self.parts()
        n, sq = 128, 2.0
        u = np.full((n, n), 30.0)                       # a hill over them: the tubes' insides are not cut ...
        xs = 110.0 - n * sq / 2 + np.arange(n) * sq
        m = roads.tunnel_hole_mask(parts, u, 110.0, 0.0, sq)
        ys = 0.0 - n * sq / 2 + np.arange(n) * sq
        mid_row = int(np.argmin(np.abs(ys - 4.75)))
        self.assertTrue(m[mid_row, (xs > 0) & (xs < 4)].any(), "... but the shared mouth is, between them too")
        self.assertFalse(m[mid_row, (xs > 20) & (xs < 200)].any())


class LineNearTest(unittest.TestCase):
    def test_many_points_at_once_are_the_same_as_one_by_one(self):
        r = np.random.default_rng(1)
        for k in range(60):
            xy, ln = (np.cumsum(r.normal(0, 3, (int(n), 2)), 0) for n in (r.integers(1, 90), r.integers(2, 60)))
            if k % 3 == 0:                      # (ties: the first of equal segments)
                xy, ln = np.round(xy), np.round(ln)
            with mock.patch.object(roads, "LINE_NEAR_CELLS", int(r.choice([1, 100, 1 << 16]))):
                d, q = roads._line_near(xy, ln)
            one = [roads._line_near(xy[i:i + 1], ln) for i in range(len(xy))]
            self.assertEqual(d.tobytes(), b"".join(o[0].tobytes() for o in one))
            self.assertEqual(q.tobytes(), b"".join(o[1].tobytes() for o in one))
            a, v = ln[:-1], np.diff(ln, axis=0)
            for p, e in zip(xy, d):
                t = np.clip(((p - a) * v).sum(1) / np.maximum((v * v).sum(1), 1e-12), 0.0, 1.0)
                self.assertAlmostEqual(np.hypot(*(a + t[:, None] * v - p).T).min(), e, places=9)

    def test_lines_apart_by_their_boxes(self):
        a, b, c = line(0, 100), line(0, 100, y=30.0) + [150.0, 0.0], line(0, 10)
        c[1] = np.nan
        g = roads._box_gaps([a, b, c, a[:0]])
        self.assertEqual((g[0, 1], g[1, 0], g[0, 0]), (50.0, 50.0, 0.0))
        self.assertTrue(np.isnan(g[2:]).all() and np.isnan(g[:, 2:]).all(), "not known: looked at")


class FloorAt(unittest.TestCase):
    def test_in_the_tube_and_beside_it(self):
        # a teleport into a park arch: the car on its floor, not the soil over it
        part = ("a", Spec(7.0, "paved", False, "residential"), np.array([[-20.0, 0.0], [20.0, 0.0]]),
                np.array([10.0, 12.0]), 0.0)
        self.assertAlmostEqual(roads.tunnel_floor_at([part], 0.0, 1.0), 11.0)
        self.assertIsNone(roads.tunnel_floor_at([part], 0.0, 3.5 + roadmesh.TUNNEL_SHOULDER + 0.5))
        self.assertIsNone(roads.tunnel_floor_at([part], 25.0, 0.0), "past its portal")


class SegmentalArch(unittest.TestCase):
    def test_low_vault_is_a_shallow_arc(self):
        sec = roadmesh._tunnel_section(6.0, 5.0, low=True)
        top = sec[:, 1].max()
        self.assertAlmostEqual(top, 5.0)
        vault = sec[2:-2]
        self.assertAlmostEqual(vault[0, 1], 5.0 * (1 - roadmesh.LOW_RISE))
        self.assertAlmostEqual(abs(vault[0, 0]), 6.0)
        # a circular arc: one radius from one centre on the axis
        r = (36 + (5.0 * roadmesh.LOW_RISE) ** 2) / (2 * 5.0 * roadmesh.LOW_RISE)
        d = np.hypot(vault[:, 0], vault[:, 1] - (5.0 - r))
        self.assertTrue(np.allclose(d, r))

class PortalClearTest(unittest.TestCase):
    """GitHub #2: an underpass under the E6 in Norway mapped to end 0.7 m off the carriageway: its floor rose to the
    road's level at that end and its portal stood across the lanes."""

    def ends(self, lines, classes, flags):
        from test_roads import features, LAT, LON, M_LAT, M_LON
        f = features(lines, classes, flags=flags)
        out = []
        for ring in roads.tunnel_parts(f, 0):
            out.append([((p[0] - LON) * M_LON, (p[1] - LAT) * M_LAT) for p in (ring[0], ring[-1])])
        return out

    def test_end_under_a_road_carried_past_it(self):
        with mock.patch.object(roads, "MAPPED_RANGES", lambda: False):     # (the default mode's rule)
            (a, b), = self.ends([[(0, -40), (0, 7)], [(-200, 0), (200, 0)]], ["service", "trunk"], [(0, "is_tunnel")])
        hw = roads.carriageway("trunk", "paved", False) / 2
        self.assertAlmostEqual(a[1], -40.0, delta=0.1, msg="the far end stays")
        self.assertGreaterEqual(b[1], hw + grading.T_MAX - 0.1, "past the road's graded ground")
        self.assertLessEqual(b[1], 7.0 + roads.PORTAL_EXTEND_MAX_M + 0.1)
        self.assertAlmostEqual(b[0], 0.0, delta=0.1, msg="straight on")

    def test_road_beside_it_not_over_it(self):
        (a, b), = self.ends([[(0, -60), (0, -10)], [(8, -100), (8, 100)]], ["service", "trunk"], [(0, "is_tunnel")])
        self.assertAlmostEqual(a[1], -60.0, delta=0.1)
        self.assertAlmostEqual(b[1], -10.0, delta=0.1)

    def test_mapped_ranges_keep_the_mapped_end(self):
        """(t1k) BNE_ROADSYS=surface (roads.MAPPED_RANGES: the map's tag strictly): the end under the road stays where
        it is mapped (it was carried 11 m on over the road beside it, Mysen's E18 underpass)."""
        with mock.patch.object(roads, "MAPPED_RANGES", lambda: True):
            (a, b), = self.ends([[(0, -40), (0, 7)], [(-200, 0), (200, 0)]], ["service", "trunk"], [(0, "is_tunnel")])
        self.assertAlmostEqual(a[1], -40.0, delta=0.1)
        self.assertAlmostEqual(b[1], 7.0, delta=0.1)


class FloorPadTest(unittest.TestCase):
    def test_a_padded_floor_slab_is_wider_than_its_carriageway(self):
        """(t1k) roads.BOX_FLOOR_PAD_M: a tunnel floor's slab ("slab_pad") reaches that far past its carriageway each
        side (a crack along the lanes where its edge stood short of the tube's shoulders or the next section's)."""
        c = {"m": "asphalt", "w": 7.0, "tl": 10.0, "p": 0, "deck": True, "fixed": True,
             "n": [[0.0, 0.0, 1.0], [20.0, 0.0, 1.0]]}
        (l0, r0, *_), = [r for r in roadmesh.ribbons([c])]
        (l1, r1, *_), = [r for r in roadmesh.ribbons([{**c, "slab_pad": roads.BOX_FLOOR_PAD_M}])]
        self.assertTrue(np.allclose(l0[:, 1] - r0[:, 1], 7.0))
        self.assertTrue(np.allclose(l1[:, 1] - r1[:, 1], 7.0 + 2 * roads.BOX_FLOOR_PAD_M))


class PortalAtABridge(unittest.TestCase):
    """Pittsburgh's Fort Pitt Tunnel: its upper road comes out of the hill onto a bridge 6 m over the slope there."""

    def _floor(self, deck):
        """The floor's (first, last) height of a tunnel 400 m long under a hill, 38 m at its far end; a bridge goes on from
        its last point, measured at `deck` (None: not measured) over ground at 42 m."""
        import roadz
        from test_roads import FRAME, features
        f = features([[(-400.0, 0.0), (200.0, 0.0)]], ["motorway"],
                     flags=[(0, "is_tunnel", 0.0, 400 / 600), (0, "is_bridge", 400 / 600, 1.0)])

        def ground(la, lo):
            e = np.asarray(FRAME.geodetic_to_enu(la, lo, 0.0)[0])
            return np.interp(e, [-400.0, -360.0, -20.0, -6.0, 0.0, 200.0], [38.0, 90.0, 90.0, 47.0, 42.0, 42.0])
        prov = types.SimpleNamespace(enabled=True, observed=lambda frame, xy, half, lvl, name="", **kw:
                                     None if deck is None or lvl <= 0 else np.full(len(xy), deck))
        old, roadz.PROVIDER = roadz.PROVIDER, prov
        try:
            tp = roads.TunnelProfiles(FRAME, lambda key: f, ground)
            tp.raw = ground
            got = [p for p in tp.parts([f], (-500.0, -100.0, 300.0, 100.0))]
        finally:
            roadz.PROVIDER = old
        self.assertTrue(got)
        xy = np.concatenate([np.asarray(p[2])[:, :2] for p in got])
        z = np.concatenate([np.asarray(p[3]) for p in got])
        return float(z[xy[:, 0].argmin()]), float(z[xy[:, 0].argmax()])

    def test_the_floor_meets_the_bridge(self):
        a, b = self._floor(48.0)
        self.assertAlmostEqual(a, 38.0, delta=1.0)
        self.assertAlmostEqual(b, 48.0, delta=0.3)

    def test_without_a_measured_bridge_the_ground_there(self):
        self.assertAlmostEqual(self._floor(None)[1], 42.0, delta=1.0)


class MeetingTubes(unittest.TestCase):
    """Tromso's roundabouts in the mountain, seen in the game: walls and their feet across the lanes where tubes meet."""
    SP = Spec(8.0, "paved", False, "primary")

    def _mesh(self, parts, boxes=((-100.0, -100.0, 100.0, 100.0),)):
        tunnels = types.SimpleNamespace(parts=lambda cells, box: parts, height=lambda fid: roadmesh.TUNNEL_H,
                                        mouth=lambda fid: (False, False))
        got = []
        for box in boxes:
            mesh = roadmesh.tunnel(roads._tunnel_chunks(tunnels, [], box), (0.0, 0.0, 0.0))
            if mesh is not None:
                got.append(np.asarray(mesh[0])[np.asarray(mesh[1])])
        return np.concatenate(got)

    def _part(self, fid, *pts):
        xy = np.array(pts, np.float64)
        return fid, self.SP, xy, np.full(len(xy), 0.0), 0.0

    def _in_lanes(self, tri, parts, side=3.5):
        """The mesh's points (its triangles sampled) from 0.05 to 4 m over a part's lanes."""
        w = np.array([(i, j, 12 - i - j) for i in range(13) for j in range(13 - i)]) / 12.0
        P = np.einsum("kc,tcd->tkd", w, tri).reshape(-1, 3)
        P = P[(P[:, 2] > 0.05) & (P[:, 2] < 4.0)]
        return P[np.any([roads._line_near(P[:, :2], p[2])[0] < side for p in parts], axis=0)]

    def test_a_tubes_wall_beside_an_open_approach_leaves_its_lanes(self):
        """Baltimore's Harbor Tunnel, tubes mapped 9.7 m apart: one road still in the open beside the other's tube had
        that tube's wall and portal in its right lane."""
        parts = [self._part("a#0", (-80.0, 0.0), (0.0, 0.0)), self._part("b#0", (-80.0, 6.5), (-40.0, 6.5))]
        from test_roads import FRAME, features
        f = features([[(-80.0, 0.0), (90.0, 0.0)], [(-80.0, 6.5), (90.0, 6.5)]], ["primary", "primary"],
                     flags=[(0, "is_tunnel", 0.0, 80 / 170), (1, "is_tunnel", 0.0, 40 / 170)])
        f.ids[:] = ["a", "b"]
        found = []
        for z in (0.0, 9.0):            # (the approach at the tube's level; one far over it is no neighbour)
            tunnels = types.SimpleNamespace(parts=lambda cells, box: parts, height=lambda fid: roadmesh.TUNNEL_H,
                                            mouth=lambda fid: (False, True), frame=FRAME, cell_fn=lambda key: f,
                                            elev=lambda la, lo, z=z: np.full(np.shape(la), z))
            mesh = roadmesh.tunnel(roads._tunnel_chunks(tunnels, [f], (-100.0, -100.0, 100.0, 100.0)), (0.0, 0.0, 0.0))
            tri = np.asarray(mesh[0])[np.asarray(mesh[1])]
            P = self._in_lanes(tri, [("b", None, np.array([(-38.0, 6.5), (20.0, 6.5)]))])
            found.append(len(P))
        self.assertEqual(found[0], 0, "in the lanes")
        self.assertGreater(found[1], 0, "the wall is there without the approach")

    def _roofed(self, tri, xy):
        a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
        d = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])
        on = (np.abs(d) > 1e-9) & (tri[:, :, 2].min(1) > 3.0)
        a, b, c, d = a[on], b[on], c[on], d[on]
        out = []
        for x, y in xy:
            u = ((x - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (y - a[:, 1])) / d
            v = ((b[:, 0] - a[:, 0]) * (y - a[:, 1]) - (x - a[:, 0]) * (b[:, 1] - a[:, 1])) / d
            out.append(bool(((u > -1e-6) & (v > -1e-6) & (u + v < 1 + 1e-6)).any()))
        return np.array(out)

    def test_two_bores_ending_a_few_metres_apart_at_an_entrance_have_one_portal(self):
        # (Norway's E6 and 5 more places: a second portal 2 m past the shared one, over the ground beside it)
        mid = np.array([(0.0, 0.0, 0.0), (0.0, 50.0, 0.0)])
        pts = lambda y: np.array([(-6.0, 0.0, 0.0), (-6.0, y, 0.0)])        # noqa: E731
        runs = lambda y, *m: roads._outside_shared(pts(y), mid, 24.0, 10.0, *m)      # noqa: E731
        self.assertEqual(runs(54.0, (False, True)), [], "the shared tube's portal")
        self.assertEqual(len(runs(54.0)), 1, "inside the hill: a roof to its end")
        self.assertEqual(len(runs(54.0, (True, False))), 1, "(the other end's entrance)")
        far = runs(70.0, (False, True))
        self.assertEqual(len(far), 1, "20 m on without the other: a tube of its own")
        self.assertAlmostEqual(float(far[0][-1, 1]), 70.0)

    def test_nothing_stands_in_the_lanes_down_to_the_floor(self):
        parts = [self._part("main", (-60.0, 0.0), (60.0, 0.0)), self._part("arm", (0.0, 0.0), (0.0, 60.0))]
        self.assertEqual(len(self._in_lanes(self._mesh(parts), parts)), 0)
        with mock.patch.object(roadmesh, "_open_joins", lambda P, T, UV, M, *_: (P, T, UV, M)):
            self.assertGreater(len(self._in_lanes(self._mesh(parts), parts)), 0, "the test sees the walls")

    def test_nor_where_a_tile_s_edge_runs_through(self):
        # (the edge 3 m beside the main tunnel's line: its wall over the edge, the arm in the next tile)
        parts = [self._part("main", (-60.0, 0.0), (60.0, 0.0)), self._part("arm", (0.0, 4.0), (0.0, 60.0))]
        boxes = ((-100.0, -100.0, 100.0, 3.0), (-100.0, 3.0, 100.0, 100.0))
        self.assertEqual(len(self._in_lanes(self._mesh(parts, boxes), parts)), 0)
        with mock.patch.object(roads, "_tunnel_next", lambda *a: []):
            self.assertGreater(len(self._in_lanes(self._mesh(parts, boxes), parts)), 0, "the test sees the wall")

    def _roundabout(self):
        """A ring of 12 m radius in four pieces and two arms that end 2 m short of it, each beside the ring's next piece
        (Tromsø's upper roundabout), and the road each arm leads to."""
        at = lambda r, d: (r * np.cos(np.radians(d)), r * np.sin(np.radians(d)))        # noqa: E731
        ring = [self._part(f"ring{n}", *[at(12.0, d) for d in range(a, b + 1, 10)])
                for n, (a, b) in enumerate(((0, 60), (60, 180), (180, 240), (240, 360)))]
        arms = [self._part(f"arm{n}", at(14.0, d), at(17.0, d + 40), at(40.0, d + 60)) for n, d in enumerate((0, 180))]
        return ring + arms + [self._part(f"road{n}", at(40.0, d + 60), at(90.0, d + 60)) for n, d in enumerate((0, 180))]

    def _open_rays(self, tri, parts):
        """How many of the level rays from the ring's road, 1.5 m over it, meet no wall (but out along the two roads)."""
        d = tri[:, :, 2] - 1.5
        walls = []
        for t, h in zip(tri[(d.min(1) < 0) & (d.max(1) > 0)], d[(d.min(1) < 0) & (d.max(1) > 0)]):
            walls.append([t[a, :2] + (t[b, :2] - t[a, :2]) * h[a] / (h[a] - h[b])
                          for a, b in ((0, 1), (1, 2), (2, 0)) if h[a] * h[b] < 0][:2])
        walls = np.array(walls)
        a, v = walls[:, 0], walls[:, 1] - walls[:, 0]
        ends = np.array([p[2][-1] for p in parts if p[0].startswith("road")])
        n = 0
        for p in np.concatenate([p[2][::2] for p in parts if p[0].startswith("ring")]):
            for g in np.radians(np.arange(0.5, 360.0, 3.0)):
                u = np.array([np.cos(g), np.sin(g)])
                det = u[0] * -v[:, 1] + u[1] * v[:, 0]
                w = a - p
                with np.errstate(divide="ignore", invalid="ignore"):
                    far = (w[:, 0] * -v[:, 1] + w[:, 1] * v[:, 0]) / det
                    on = (u[0] * w[:, 1] - u[1] * w[:, 0]) / det
                if not ((far > 0) & (on >= -1e-6) & (on <= 1 + 1e-6)).any():
                    n += not any(np.dot(e - p, u) > 0 and abs(u[0] * (e - p)[1] - u[1] * (e - p)[0]) < 6.0 for e in ends)
        return n

    def test_a_roundabout_in_a_hill_is_closed_all_round(self):
        parts = self._roundabout()
        inside = {p[0]: (False, False) for p in parts}
        self.assertEqual(roads.twin_tunnels(parts, inside), [], "a ring's piece and its arm: no two bores")
        pair = [p for p in parts if p[0] in ("ring0", "arm0")]
        self.assertEqual(roads.twin_tunnels(pair, inside), [], "nor in a tile that has only the two")
        self.assertEqual(len(roads.twin_tunnels(pair, {**inside, "arm0": (False, True)})), 1, "one portal round both")
        tri = self._mesh(parts)
        self.assertEqual(self._open_rays(tri, parts), 0)
        # (2.9 m: the ring's own wall stands 2.98 to 3 m from the arm's first point, and the wall that closes the arm's end
        # reaches it; at 3.0 m nothing did, because a slit was left open between the two)
        self.assertEqual(len(self._in_lanes(tri, parts, 2.9)), 0, "and nothing in the lanes")
        with mock.patch.object(roadmesh, "_end_walls", lambda P, T, UV, M, *_: (P, T, UV, M)):
            gaps = self._open_rays(self._mesh(parts), parts)
            self.assertGreater(gaps, 0, "the test sees the gaps beside the arms")
            # (the walls at the tubes' ends close these too since they reach the next tube's)
            # (the ring's pieces first: by id the arms take other partners then, and these rays miss their gaps)
            with mock.patch.object(roads, "_is_fork", lambda *_: False), mock.patch.object(roads, "_by_id", list):
                self.assertGreater(self._open_rays(self._mesh(parts), parts), gaps, "and those of one straight tube round both")

    def test_a_tube_that_gets_lower_is_closed_over_the_lower_one(self):
        # (Fort McHenry's bores, seen in the game: 6.8 m high, then 5.3 m, daylight between the two roofs)
        chunk = lambda a, b, h, **k: {"n": np.array([(x, 0.0, 0.0) for x in np.linspace(a, b, 9)]), "w": 8.0, "tl": 1.0,    # noqa: E731
                                      "m": "asphalt", "p": 0, "deck": True, "fixed": True,
                                      "tunnel": True, "concrete": True, "tunnel_h": h, "portal": (False, False), **k}
        high, low = chunk(-20.0, 0.0, 6.8, tube_end=[False, True]), chunk(0.0, 20.0, 5.3, tube_end=[True, False])
        floor = {**chunk(0.0, 20.0, 5.3), "no_tube": True}       # (a second road's floor in the same tube)

        def closed(chunks):
            P, T, *_ = roadmesh.tunnel(chunks, np.zeros(3))
            tri = np.asarray(P)[np.asarray(T)]
            t = tri[(np.abs(tri[:, :, 0]) < 0.5).all(1) & (np.ptp(tri[:, :, 0], axis=1) < 1e-6)]    # (across the road)
            return [any(q[:, 1].min() <= y <= q[:, 1].max() and q[:, 2].min() <= z <= q[:, 2].max() for q in t)
                    for y, z in ((0.0, 6.0), (0.0, 5.6), (2.0, 5.6), (-2.0, 5.6), (0.0, 5.0), (0.0, 1.0), (3.0, 1.0))]
        for chunks in ([high, low], [high, low, floor]):
            self.assertEqual(closed(chunks), [True] * 4 + [False] * 3)

    def test_twins_that_part_keep_a_tube_each(self):
        # (20 m side by side, then one turns away and goes on: its rest had no tube, and the shared one's end stood in it)
        a = self._part("a", (0.0, 0.0), (22.0, 0.0))
        b = self._part("b", (0.0, 9.0), (18.0, 9.0), (40.0, 26.0), (60.0, 60.0))
        self.assertEqual(len(roads.twin_tunnels([a, b])), 1)
        tri = self._mesh([a, b])
        self.assertEqual(len(self._in_lanes(tri, [a, b])), 0)
        line_ = np.array([(18.0 + 22.0 * k, 9.0 + 17.0 * k) for k in np.linspace(0.0, 1.0, 12)] + [(50.0, 43.0), (58.0, 56.6)])
        self.assertTrue(self._roofed(tri, line_).all())

    def test_tubes_at_an_angle_close_at_their_joint(self):
        a = self._part("a", (-40.0, 0.0), (0.0, 0.0))
        b = self._part("b", (0.0, 0.0), (28.0, -28.0))
        turn = roads._joint_turns([a, b])
        half = 4.0 + roadmesh.TUNNEL_SHOULDER
        self.assertAlmostEqual(turn["a", 1], half * np.tan(np.pi / 8), places=6)
        self.assertEqual(set(turn), {("a", 1), ("b", 0)})
        self.assertEqual(roads._joint_turns([a, self._part("c", (0.0, 0.0), (40.0, 1.0))]), {}, "straight on")
        # the outer corner of the lanes, between the two tubes' square ends
        self.assertTrue(self._roofed(self._mesh([a, b]), [(0.6, 3.4), (1.2, 3.0)]).all())


class Flat:
    """A frame whose roads are drawn by the test's own mapgeom.enu_xy."""
    geodetic_to_enu = None


class MouthsKeptOpen(unittest.TestCase):
    def test_a_mouth_whose_last_metres_are_a_cutting_stays_open(self):
        # (Tromso's Breivik mouth, seen in the game: the tunnel's last 3.3 m in the open, its road from there on: that
        # road taken for one beside the tunnel, 52 of the mouth's 53 holes filled with terrain again)
        sp = Spec(10.0, "paved", False, "primary")
        tube = ("t.0#0", sp, line(-100.0, 0.0), None, 0.0)

        class Feats:
            ids = ["road"]

            def __len__(self):
                return 1
        road = line(3.3, 80.0)
        mask = np.zeros((40, 40), bool)
        mask[15:25, 17:24] = True                    # (x -3 ... 3, y -5 ... 4)
        for length, kept in ((3.3, True), (40.0, False)):
            open_xy = np.array([[0.0, 0.0], [length, 0.0]])
            tunnels = types.SimpleNamespace(open_parts=lambda cells, box: [("t.0#1", sp, open_xy, None, 0.0)])
            ends = roads._open_ends(tunnels, [], None)
            with mock.patch.object(roads, "road_specs", return_value=[sp]), \
                    mock.patch.object(roads, "ground_parts", return_value=[road]), \
                    mock.patch.object(roads.mapgeom, "enu_xy", lambda feats, frame, ring: (ring[:, 0], ring[:, 1])):
                got = roads.spare_carriageways(mask, [tube], [Feats()], Flat(), 0.0, 0.0, 1.0, ends)
            self.assertEqual(bool((got == mask).all()), kept)
        self.assertEqual(roads._open_ends(types.SimpleNamespace(), [], None), [])

    def test_a_street_over_the_tunnel_behind_its_mouth_leaves_no_wall_in_the_opening(self):
        # (Tromso's Hansjordnes mouth, seen in the game: a street crosses 4 m behind it; the ground fell 6.4 m from the
        # street's edge to the tunnel's floor, across all lanes, where the hole was filled for the street)
        sp = Spec(10.0, "paved", False, "primary")
        tube = ("t.0#0", sp, line(-40.0, 0.0), np.zeros(len(line(-40.0, 0.0))), 0.0)
        street = np.array([[-8.0, -30.0], [-8.0, 30.0]])

        class Feats:
            ids = ["street"]

            def __len__(self):
                return 1
        x = np.arange(40) - 20.0
        u = np.tile(np.where(x < -4.0, 6.4, 0.0), (40, 1))
        mask = np.zeros((40, 40), bool)
        mask[15:25, 8:20] = True                    # (x -12 ... -1, y -5 ... 4)
        with mock.patch.object(roads, "road_specs", return_value=[Spec(7.4, "paved", False, "residential")]), \
                mock.patch.object(roads, "ground_parts", return_value=[street]), \
                mock.patch.object(roads.mapgeom, "enu_xy", lambda feats, frame, ring: (ring[:, 0], ring[:, 1])):
            got = roads.spare_carriageways(mask, [tube], [Feats()], Flat(), 0.0, 0.0, 1.0, (), u)
            old = roads.spare_carriageways(mask, [tube], [Feats()], Flat(), 0.0, 0.0, 1.0)
        self.assertFalse(old[20, 15], "the test sees the wall")
        self.assertTrue(got[15:25, 15].all(), "open where the ground falls across the lanes")
        self.assertFalse(got[15:25, 9:15].any(), "closed under the street")
        self.assertTrue(got[15:25, 16:20].all())


class RoadsAtTubes(unittest.TestCase):
    """The ground round tubes that lie close together or under a street (roads._block_arch_raise)."""
    SPEC = Spec(10.0, "paved", False, "motorway")

    def _ground(self, street, x, y, z, tube_h=None):
        """The ground z at (x, y) round one tube along x (-60 to 0, its floor at 0) and the street, whose middle is at 6 m."""
        tube = ("t.0#0", self.SPEC, line(-60.0, 0.0), np.zeros(len(line(-60.0, 0.0))), 0.0)

        class Frame:
            def geodetic_to_enu(self, la, lo, h):
                return lo, la, h

            def enu_to_geodetic(self, e, n, u):
                return n, e, u

        class Feats:
            ids = ["street"]

            def __len__(self):
                return 1
        tunnels = types.SimpleNamespace(parts=lambda cells, box: [tube], elev=lambda la, lo: np.full(len(la), 6.0),
                                        heights={"t.0#0": tube_h} if tube_h else {}, mouths={},
                                        cell_fn=lambda key: None)       # (the street runs into no tunnel)
        x, y = np.asarray(x, float), np.asarray(y, float)
        with mock.patch.object(roads, "road_specs", return_value=[Spec(8.0, "paved", False, "residential")]), \
                mock.patch.object(roads, "ground_parts", return_value=[street]), \
                mock.patch.object(roads.mapcells, "cells_for_frame_box", return_value=["k"]), \
                mock.patch.object(roads.mapgeom, "enu_xy", lambda feats, frame, ring: (ring[:, 0], ring[:, 1])):
            return roads._block_arch_raise(tunnels, lambda key: Feats(), Frame(), y, x, np.asarray(z, float),
                                           (-80.0, -40.0, 40.0, 40.0))

    def test_the_trench_before_a_mouth_does_not_reach_under_the_street_over_it(self):
        # (Fort McHenry's west mouth, seen in the game: East McComas Street's sidewalk hung from the street down to the
        # motorway, a wall in the lane)
        street = np.array([[-10.0, -30.0], [-10.0, 30.0]])
        got = self._ground(street, [-10.0, -4.5, -2.0, -4.5], [0.0, 0.0, 0.0, 20.0], [6.0, 0.0, 0.0, 0.0])
        self.assertEqual(got.tolist(), [6.0, 6.0, 0.0, 0.0], "the street, its sidewalk, past it, beside the tube")
        far = np.array([[60.0, -30.0], [60.0, 30.0]])
        self.assertEqual(self._ground(far, [-4.5], [0.0], [0.0]).tolist(), [0.0])

    def test_a_low_mouths_cut_leaves_the_ramp_along_the_top_of_the_cutting(self):
        """An exit beside a motorway tunnel: the cut at the tunnel's low mouth, wider than its lanes, took a pit 7 m
        deep and 3 m long out of the ramp's outer lane. The tunnel's own lanes stay cut, and so does ground no road is on."""
        ramp = np.array([[-70.0, 10.5], [30.0, 10.5]])
        at = ([-1.0, -1.0, -1.0, -1.0], [0.0, 5.3, 6.6, -6.6], [7.0, 7.0, 7.0, 7.0])
        for got, want in zip(self._ground(ramp, *at, tube_h=5.0).tolist(), (-0.02, -0.02, 7.0, -0.02)):
            self.assertAlmostEqual(got, want, places=6)
        # (a road at the tunnel's level there keeps the cut it had)
        self.assertAlmostEqual(float(self._ground(ramp, [-1.0], [6.6], [2.0], tube_h=5.0)[0]), -0.02, places=6)

    def test_a_roof_leaves_the_mouth_beside_it_open(self):
        # (the Harbor Tunnel's tubes are mapped 9.7 m apart: the ground over one stood in the other's right lane)
        a = ("a#0", self.SPEC, line(0.0, 90.0), np.zeros(len(line(0.0, 90.0))), 0.0)
        xy = line(20.0, 90.0) + [0.0, 9.7]
        b = ("b#0", self.SPEC, xy, np.ones(len(xy)), 0.0)
        heights, mouths = {"a#0": 5.0, "b#0": 5.0}, {"a#0": (False, False), "b#0": (True, False)}
        n, sq = 40, 1.0
        ax = np.arange(n) * sq
        x, y = np.meshgrid(ax + 10.0, ax - 12.0)
        at = lambda px, py: float(z.reshape(n, n)[int(py + 12), int(px - 10)])     # noqa: E731
        for parts in ([a, b], [b, a]):
            z = roads.arch_raise(parts, heights, x.ravel(), y.ravel(), np.full(n * n, 1.0), mouths)
            self.assertAlmostEqual(at(21, 6), 0.98, msg="its lane at the mouth")
            self.assertGreater(at(30, 3), 5.0)
            self.assertGreater(at(30, 6), 5.0)
        road = [(np.array([[-40.0, 9.7], [20.0, 9.7]]), 5.0)]
        z = roads.arch_raise([a, b], heights, x.ravel(), y.ravel(), np.full(n * n, 1.0), mouths, None, road)
        self.assertEqual(at(12, 6), 1.0, "and before it")
        # (what is left between the two is a cliff in the tubes: cut away)
        u = z.reshape(n, n)
        mask = roads.tunnel_hole_mask([a, b], u, 10.0 + n / 2, -12.0 + n / 2, sq, heights, mouths)
        for i in range(12, n - 1):                                  # (x 22 on: between b's walls, behind its mouth's line)
            for j in range(14, 24):
                q = u[j:j + 2, i:i + 2]
                if q.max() > 2.5 and q.min() < 4.0:
                    self.assertTrue(mask[j, i], (i, j, q.tolist()))


class StreetsByBoxes(unittest.TestCase):
    """roads._street_runs and _hold_streets ask the kernels about what is near only: the same bytes as all of it asked."""

    def _place(self, seed):
        rng = np.random.default_rng(seed)
        size = float(rng.choice([128.0, 512.0]))

        def line(n, step):
            a = np.cumsum(rng.normal(0.0, 0.3, n)) + rng.uniform(0.0, 2 * np.pi)
            p = np.c_[np.cumsum(np.cos(a)), np.cumsum(np.sin(a))] * step
            return p - p[n // 2] + rng.uniform(-size / 2, size / 2, 2)
        parts = [line(int(rng.integers(2, 40)), 12.0) for _ in range(int(rng.integers(1, 9)))]
        starts = np.cumsum([0] + [len(p) for p in parts]).astype(np.int64)
        tubes = (np.concatenate([np.c_[p, rng.uniform(-9.0, -5.0, len(p))] for p in parts]), starts,
                 rng.uniform(5.0, 12.0, len(parts)), rng.uniform(4.0, 7.0, len(parts)),
                 rng.choice([0.0, 4.75], (len(parts), 2)))
        return rng, size, line, tubes

    def test_same_bytes(self):
        import fast
        held = found = 0
        for seed in range(60):
            rng, size, line, tubes = self._place(seed)
            runs, widths = [], []
            for _ in range(12):
                xy, w = line(int(rng.integers(2, 30)), float(rng.choice([1.0, 9.0, 40.0]))), float(rng.uniform(2.0, 9.0))
                want = fast._ef.street_runs_over_tubes(np.ascontiguousarray(xy), w, roads.STREET_OVER_STEP_M, *tubes)
                got = roads._street_runs(xy, w, tubes)
                self.assertEqual([r.tobytes() for r in got], [r.tobytes() for r in want], seed)
                runs += want
                widths += [w] * len(want)
            found += len(runs)
            if not runs:
                continue
            xy = np.concatenate(runs)
            streets = (np.c_[xy, rng.uniform(-1.0, 1.0, len(xy))], np.cumsum([0] + [len(r) for r in runs]).astype(np.int64),
                       np.asarray(widths), *tubes)
            at = np.arange(-size / 2, size / 2, 2.0)
            e, n = (v.ravel() + rng.normal(0.0, 1e-9, v.size) for v in np.meshgrid(at, at))
            z = rng.uniform(-9.0, 1.0, len(e))
            opened = [(line(5, 20.0), 4.0) for _ in range(int(rng.integers(0, 3)))]
            want, got = z.copy(), z.copy()
            fast._ef.hold_streets_over_tubes(want, e, n, *streets, *roads._joined([p[0] for p in opened], 2),
                                             np.array([p[1] for p in opened], np.float64))
            roads._hold_streets(got, e, n, streets, opened)
            self.assertEqual(got.tobytes(), want.tobytes(), seed)
            held += int((want != z).sum())
        self.assertGreater(found, 100)
        self.assertGreater(held, 1000)

    def test_holes_filled_by_the_roads_near_them(self):
        every, filled, left = roads._ground_roads, 0, 0
        for seed in range(40):
            rng, size, line, _tubes = self._place(seed)
            rings = [line(int(rng.integers(2, 12)), float(rng.choice([4.0, 30.0]))) for _ in range(25)]
            specs = [Spec(float(rng.uniform(3.0, 14.0)), "paved", False, "primary") for _ in rings]

            class Feats:
                ids = [f"r{i}" for i in range(len(rings))]

                def __len__(self):
                    return len(rings)
            at = line(2, 1.0)[0] * 0.5
            iy, ix = (int(v + size / 2) for v in (at[1], at[0]))
            mask = np.zeros((int(size), int(size)), bool)
            mask[max(iy - 9, 0):iy + 9, max(ix - 12, 0):ix + 12] = True
            tube = ("t.0#0", Spec(10.0, "paved", False, "primary"), line(3, 9.0), np.zeros(3), 0.0)
            with mock.patch.object(roads, "road_specs", return_value=specs), \
                    mock.patch.object(roads, "ground_parts", lambda feats, i: [rings[i]]), \
                    mock.patch.object(roads.mapgeom, "enu_xy", lambda feats, frame, ring: (ring[:, 0], ring[:, 1])):
                got = roads.spare_carriageways(mask, [tube], [Feats()], Flat(), 0.0, 0.0, 1.0)
                with mock.patch.object(roads, "_ground_roads", lambda p, c, f, ends, box: every(p, c, f, ends)):
                    want = roads.spare_carriageways(mask, [tube], [Feats()], Flat(), 0.0, 0.0, 1.0)
                holes = (at[0] - 12, at[1] - 9, at[0] + 12, at[1] + 9)
                left += 25 - len(every([tube], [Feats()], Flat(), (), holes))
            self.assertEqual(got.tobytes(), want.tobytes(), seed)
            filled += int((want != mask).sum())
        self.assertGreater(filled, 100)
        self.assertGreater(left, 100)


class SectionFloors(unittest.TestCase):
    def test_a_floor_is_not_cut_by_the_section_before_it(self):
        # (Fort McHenry, seen in the game: 14 m bores 14 m apart on a 5 % slope, each in two sections that meet end on:
        # 8 m past the joint the first one's end lies 0.4 m lower, and both edges were cut off there)
        ch = {"m": "asphalt", "w": 14.6, "tl": 10.0, "p": 0, "deck": True, "fixed": True, "tunnel": True, "twin_floor": True}
        x = np.arange(0.0, 60.1, 4.0)
        chunks = [{**ch, "n": np.c_[x + x0, np.full(len(x), y), 0.05 * (x + x0)].tolist()}
                  for y in (0.0, 14.0) for x0 in (-60.0, 0.0)]
        for r, c in roadmesh.trim_overlaps(roadmesh.ribbon_pairs(chunks)):
            self.assertAlmostEqual(float(np.min(np.hypot(*(r[0] - r[1]).T))), 14.6, places=6)
        # (a deck that runs on from another's end is not cut past it either, TRIM_RUN_ON_M: off here, to see the cut)
        with mock.patch.object(roadmesh, "TRIM_RUN_ON_M", 0.0):
            got = roadmesh.trim_overlaps(roadmesh.ribbon_pairs([{**c, "tunnel": False} for c in chunks]))
        self.assertLess(min(float(np.min(np.hypot(*(r[0] - r[1]).T))) for r, c in got), 12.0, "the test sees the cut")

    def floors(self, *rows, **more):
        """[(right edge, left edge)] of floors along x, each (y, width, height), as a road tile trims them."""
        x = np.arange(0.0, 60.1, 4.0)
        ch = {"m": "asphalt", "tl": 10.0, "p": 0, "deck": True, "fixed": True, "tunnel": True, **more}
        chunks = [{**ch, "fid": f"f{i}", "w": w, "n": np.c_[x, np.full(len(x), y), np.full(len(x), z)].tolist()}
                  for i, (y, w, z) in enumerate(rows)]
        return [(float(r[1][5, 1]), float(r[0][5, 1])) for r, _c in roadmesh.trim_overlaps(roadmesh.ribbon_pairs(chunks))]

    def test_two_floors_side_by_side_at_nearly_one_height_meet_halfway(self):
        """A city motorway's tunnel: the southbound road 0.05-0.27 m over the northbound one lay over most of its
        left lane (kept whole up to TRIM_DZ apart, as two bridges still are)."""
        for dz in (0.05, 0.14, 0.27, 0.5):
            with self.subTest(dz=dz):
                (r0, l0), (r1, l1) = self.floors((0.0, 17.1, 5.0), (12.6, 15.6, 5.0 + dz))
                np.testing.assert_allclose((r0, l0, r1, l1), (-8.55, 6.3, 6.3, 20.4), atol=1e-6)
        (r0, l0), (r1, l1) = self.floors((0.0, 17.1, 5.0), (12.6, 15.6, 5.0))
        np.testing.assert_allclose((r0, l0, r1, l1), (-8.55, 8.55, 4.8, 20.4), atol=1e-6)
        (r0, l0), (r1, l1) = self.floors((0.0, 17.1, 5.0), (12.6, 15.6, 5.27), tunnel=False)
        np.testing.assert_allclose((r0, l0, r1, l1), (-8.55, 8.55, 4.8, 20.4), atol=1e-6)

    def test_a_floor_keeps_the_side_no_other_floor_lies_under(self):
        """A narrow ramp inside its wide road's floor: the wide one was cut to the line between the two centre lines on
        both sides of the narrow one, and past that one's far edge there was no floor at all."""
        for dz in (0.08, 0.5):
            with self.subTest(dz=dz):
                wide, ramp = self.floors((0.0, 15.6, 5.0), (0.74, 8.3, 5.0 + dz))
                np.testing.assert_allclose(wide, (-7.8, 7.8), atol=1e-6)
                self.assertAlmostEqual(ramp[1], 0.74 + 4.15, places=6)

    def test_no_kerb_of_a_tube_stands_in_the_lanes_beside_it(self):
        """Two bores in one hollow, the second's floor a little higher: its shoulder lay in the first one's lanes."""
        def bore(y, w, z):
            pts = np.c_[line(0, 40), np.full(11, z)]
            pts[:, 1] = y
            ch = roads._chunk({**roads.TUNNEL, "deck": True, "tunnel": True}, w, pts)
            return {**ch, "fixed": True, "deck": True, "tunnel": True, "portal": [False, False]}

        def flat_over(chunks, y0, y1):
            P, T, *_ = roadmesh.tunnel(chunks, (0.0, 0.0, 0.0))
            tri = P[T]
            low = tri[:, :, 2].max(1) < 5.4
            return int((low & (tri[:, :, 2].max(1) > 5.0) & (tri[:, :, 1].min(1) >= y0) & (tri[:, :, 1].max(1) <= y1)
                        & (np.ptp(tri[:, :, 2], axis=1) < 0.01)).sum())
        for dz in (0.05, 0.14):
            with self.subTest(dz=dz):
                one, two = bore(0.0, 17.1, 5.0), bore(12.6, 15.6, 5.0 + dz)
                self.assertGreater(flat_over([two], 3.0, 8.5), 0, "alone its shoulder is there")
                self.assertEqual(flat_over([one, two], 3.0, 8.5), 0)
                self.assertEqual(flat_over([one, two], 20.0, 22.0), flat_over([two], 20.0, 22.0), "its outer one stays")


class NextTileFloors(unittest.TestCase):
    """Two carriageways with the edge between two road tiles along their median:
    each tile drew its own whole, the higher one's slab in the other's left lane."""
    WEST, EAST = (-256.0, -128.0, 0.0, 128.0), (0.0, -128.0, 256.0, 128.0)

    class Tunnels:
        def __init__(self, dz=0.46):
            y = np.linspace(-200.0, 200.0, 81)
            bend = 6.0 * np.cos(y / 70.0)               # (the two cross the tiles' edge x = 0 with it)
            sp = Spec(17.1, "paved", False, "motorway")
            sq = Spec(15.6, "paved", False, "motorway")
            self.asked = []
            self.p = [("s.0#0", sp, np.c_[bend - 8.0, y], 5.0 + dz + y * 0.002, 0.0),
                      ("n.0#0", sq, np.c_[bend + 4.6 + y * 0.004, y], 5.0 + y * 0.002, 0.0)]

        def parts(self, cells, box):
            self.asked.append(tuple(box))
            return self.p

    def tile(self, tunnels, box):
        near = []
        chunks = roads._tunnel_chunks(tunnels, [], box, next_floors=near)
        return [c for c in chunks if c.get("deck")], near

    def slabs(self, chunks, near):
        ctx, near = roadmesh._split_next(near)
        self.assertEqual(ctx, [])
        return roadmesh._slab_ribbons(chunks, near, {})[1]

    def edges(self, slabs, y):
        """[(x of the slab's west edge, of its east edge)] of the slabs that cross the line y."""
        out = []
        for r, _c in slabs:
            for a, b in ((r[0], r[1]),):
                if a[:, 1].min() <= y <= a[:, 1].max() and b[:, 1].min() <= y <= b[:, 1].max():
                    xs = []
                    for e in (a, b):
                        o = np.argsort(e[:, 1])
                        xs.append(float(np.interp(y, e[o, 1], e[o, 0])))
                    out.append((min(xs), max(xs)))
        return sorted(out)

    def test_floors_of_two_tiles_end_on_one_line(self):
        t = self.Tunnels()
        west, east = (self.slabs(*self.tile(t, box)) for box in (self.WEST, self.EAST))
        alone = [self.slabs(self.tile(t, box)[0], []) for box in (self.WEST, self.EAST)]
        seen = overlap = 0
        for y in np.arange(-60.0, 60.0, 1.7):
            got = sorted(self.edges(west, y) + self.edges(east, y))
            was = sorted(self.edges(alone[0], y) + self.edges(alone[1], y))
            if len(got) != 2 or len(was) != 2:
                continue
            seen += 1
            overlap = max(overlap, was[0][1] - was[1][0])
            self.assertLess(abs(got[0][1] - got[1][0]), 0.01, f"one line at {y}")
            self.assertAlmostEqual(got[0][0], was[0][0], places=6)      # (the outer edges as they were)
            self.assertAlmostEqual(got[1][1], was[1][1], places=6)
        self.assertGreater(seen, 20)
        self.assertGreater(overlap, 3.0, "each tile alone: one in the other's lane")

    def test_a_curved_floor_ends_on_one_line_at_the_tiles_edge(self):
        """Each tile's floor was cut square to its own piece: a wedge in neither."""
        t = self.Tunnels()
        a = np.linspace(-0.9, 0.9, 41)                          # (a bend of 60 m radius across x = 0, 40 degrees to it)
        xy = 60.0 * np.c_[np.sin(a + 0.4) - np.sin(0.4), np.cos(a + 0.4) - np.cos(0.4)]
        t.p = [("c.0#0", t.p[0][1], xy, np.full(len(a), 5.0), 0.0)]
        ends = []
        for box in (self.WEST, self.EAST):
            chunks, _near = self.tile(t, box)
            rows = [(r[0][e, :2], r[1][e, :2]) for r, _c in roadmesh.ribbon_pairs(chunks) for e in (0, -1)
                    if abs((r[0][e, 0] + r[1][e, 0]) / 2) < 2e-3]
            self.assertEqual(len(rows), 1)
            ends.append(sorted(tuple(p) for p in rows[0]))
        self.assertLess(np.abs(np.array(ends[0]) - np.array(ends[1])).max(), 0.005)

    def test_two_shared_tubes_with_the_plain_portal_face(self):
        """Two pairs of bores in one tile, each pair in one tube: the first one's plain face (no ground at hand) took the
        list of floors the second one's shoulders come in to, and the tile was not built at all."""
        y = np.linspace(-60.0, 60.0, 31)
        t = self.Tunnels()
        t.p = [(f"{n}.0#0", t.p[0][1], np.c_[np.full(31, x), y], np.full(31, 5.0), 0.0)
               for n, x in (("a", -110.0), ("b", -100.5), ("c", -40.0), ("d", -30.5))]
        chunks = roads._tunnel_chunks(t, [], self.WEST)
        self.assertEqual(sum(bool(c.get("tube_only")) for c in chunks), 2)
        with mock.patch.object(roadmesh.portals, "ON", False):
            points = roadmesh.tunnel(chunks, (0.0, 0.0, 0.0))[0]
        self.assertTrue((points[:, 0] < -90.0).any() and (points[:, 0] > -50.0).any())

    def test_no_shoulder_across_a_floor_of_the_next_tile(self):
        """A tile's edge at an angle to the road: the tube's last metres lie beside a floor that is the next tile's. Its
        shoulder came in to the one floor of its own tile, a slanted plate 0.1 m high across the other's lanes."""
        d = np.array([1.0, 1.0]) / np.sqrt(2.0)
        across = np.array([d[1], -d[0]])
        line = np.linspace(-150.0, 150.0, 61)[:, None] * d
        t = self.Tunnels()
        t.p = [("s.0#0", t.p[0][1], line, np.full(61, 5.27), 0.0), ("n.0#0", t.p[1][1], line + 12.6 * across, np.full(61, 5.0), 0.0)]

        def in_lane(box, with_next):
            near = []
            chunks = roads._tunnel_chunks(t, [], box, next_floors=near)
            p = roadmesh.tunnel(chunks, (0.0, 0.0, 0.0), context=near if with_next else ())[0]
            off = p[:, :2] @ across - 12.6
            return int(((np.abs(off) < 7.0) & (p[:, 2] > 4.5) & (p[:, 2] < 5.5)).sum())
        self.assertEqual([in_lane(box, True) for box in (self.WEST, self.EAST)], [0, 0])
        self.assertGreater(sum(in_lane(box, False) for box in (self.WEST, self.EAST)), 0)

    def test_either_tile_first_gives_the_same(self):
        def built(order):
            t = self.Tunnels()
            out = {}
            for box in order:
                chunks, near = self.tile(t, box)
                out[box] = [np.asarray(a).tobytes() for a in roadmesh.deck(chunks, (0.0, 0.0, 0.0), context=near)[:3]]
            return out
        self.assertEqual(built((self.WEST, self.EAST)), built((self.EAST, self.WEST)))

    def test_nothing_more_is_read_for_the_floors_past_the_edge(self):
        """The same parts of the same one call: what makes a tile's own tunnels short (revisit.fault) or its key change
        (the map data's versions) is all that can change these floors."""
        t = self.Tunnels()
        with mock.patch.object(roads, "_tunnel_next", lambda *a: []):
            chunks, near = self.tile(t, self.WEST)
            self.assertEqual(t.asked, [self.WEST])
            self.assertTrue(near and all(c["next_tile"] and "waterguard" not in c for c in near))
            alone = [c for c in roads._tunnel_chunks(t, [], self.WEST) if c.get("deck")]
        self.assertEqual(repr(chunks), repr(alone), "the tile's own chunks as without them")

    def test_a_changed_floor_past_the_edge_changes_the_tile(self):
        def mesh(dz):
            t = self.Tunnels()
            t.p[1] = t.p[1][:3] + (t.p[1][3] + dz,) + t.p[1][4:]
            chunks, near = self.tile(t, self.WEST)
            return roadmesh.deck(chunks, (0.0, 0.0, 0.0), context=near)[0].tobytes()
        self.assertEqual(mesh(0.0), mesh(0.0))
        self.assertNotEqual(mesh(0.0), mesh(-9.0), "far under it: no cut")

    def test_a_floor_far_from_the_edge_is_left_out(self):
        t = self.Tunnels()
        t.p = [(f, s, xy + (120.0 if f == "n.0#0" else -40.0, 0.0), z, lon) for f, s, xy, z, lon in t.p]
        near = self.tile(t, self.WEST)[1]
        self.assertTrue(near, "its own floor going on north and south")
        self.assertLess(max(p[0] for c in near for p in c["n"]), 0.0)

    def test_no_parapet_or_median_by_a_floor_past_the_edge(self):
        deck = {"m": "asphalt", "w": 8.0, "tl": 10.0, "p": 0, "deck": True, "fixed": True, "fid": "b",
                "n": [[0.0, 0.0, 5.0], [40.0, 0.0, 5.0]]}
        near = {**deck, "fid": "t", "tunnel": True, "next_tile": True, "n": [[0.0, 8.6, 5.0], [40.0, 8.6, 5.0]]}
        one, two = (roadmesh.deck([deck], (0.0, 0.0, 0.0), context=ctx) for ctx in ((), [near]))
        for a, b in zip(one[:3], two[:3]):
            np.testing.assert_array_equal(a, b)

    def test_an_edge_line_is_not_left_over_the_lower_floor(self):
        x = np.arange(0.0, 60.1, 4.0)

        def chunk(y, w, z, **more):
            return {"m": "asphalt", "w": w, "tl": 10.0, "p": 0, "fixed": True,
                    "n": np.c_[x, np.full(len(x), y), np.full(len(x), z)].tolist(), **more}
        floor = {"deck": True, "tunnel": True}
        line_ = {"m": "line_yellow"}
        chunks = [chunk(0.0, 17.1, 5.0, fid="a", **floor), chunk(12.6, 15.6, 5.27, fid="b", **floor),
                  chunk(5.0, 0.12, 5.27, **line_), chunk(-8.0, 0.12, 5.0, **line_)]
        rb = roadmesh.ribbon_pairs(chunks)
        self.assertEqual([r[4] for r, _c in rb][2:], ["mark", "mark"])
        got = roadmesh._trim_skin_ribbons(rb, chunks, [], {})
        self.assertEqual([round(float((r[0] + r[1])[0, 1] / 2), 2) for r, _c in got if r[4] == "mark"], [-8.0])


class TubeShoulderReach(unittest.TestCase):
    """The one tube round two bores is wider than their floors where one of them turns away: its shoulders come in to where
    the floors end (roadmesh._reach_floors). A city motorway's tunnel had 1.2 m of
    nothing between floor and walk."""

    def shoulders(self, floors, **tube):
        n = np.c_[np.arange(0.0, 101.0, 5.0), np.zeros(21), np.full(21, 5.0)]
        look = {"tunnel": True, "tube_only": True, "tl": 8.0, **tube}
        chunks = [{**look, "n": n, "w": 16.0}] + [{"tunnel": True, "no_tube": True, "n": q, "w": w, "tl": 8.0} for q, w in floors]
        axis, u = n.copy(), np.tile([0.0, 1.0], (21, 1))
        rows = np.zeros((4, 21, 3))
        for r, y in zip(rows, (8.0, 9.2, -9.2, -8.0)):
            r[:] = axis + [0.0, y, 0.0]
        roadmesh._reach_floors(rows, axis, u, 9.2, [c for c in chunks if c.get("no_tube")])
        return rows

    def test_a_shoulder_comes_in_to_a_floor_that_ends_short_of_it(self):
        x = np.arange(0.0, 101.0, 5.0)
        left = np.c_[x, 4.0 - x / 100.0, np.full(21, 5.05)]         # (turns away by 1 m over the tube's length)
        right = np.c_[x, np.full(21, -4.0), np.full(21, 5.0)]
        rows = self.shoulders([(left, 8.0), (right, 8.0)])
        self.assertEqual(rows[0, 0].tolist(), [0.0, 8.0, 5.0])      # (still beside it: as it was)
        np.testing.assert_allclose(rows[0, -1], [100.0, 7.0 - roadmesh.REACH_LAP_M, 5.05 - roadmesh.SHOULDER_SINK_M])
        np.testing.assert_allclose(rows[0, 4:, 1], 8.0 - x[4:] / 100.0 - roadmesh.REACH_LAP_M)
        self.assertTrue((rows[-1, :, 1] == -8.0).all() and (rows[-1, :, 2] == 5.0).all())
        self.assertTrue((rows[1, :, 1] == 9.2).all(), "the wall stays")

    def test_no_floor_at_its_level_moves_nothing(self):
        high = np.c_[np.arange(0.0, 101.0, 5.0), np.zeros(21), np.full(21, 9.0)]
        self.assertTrue((self.shoulders([(high, 6.0)])[0, :, 1] == 8.0).all())
        self.assertTrue((self.shoulders([])[0, :, 1] == 8.0).all())


class KeepEdgesTest(unittest.TestCase):
    def test_a_floor_in_its_own_tube_meets_the_one_beside_it_in_the_same_room(self):
        """("keep_edges") within JOIN_LEVEL_M of each other two tubes are one room: both floors end halfway."""
        lo = {"m": "asphalt", "w": 8.0, "tl": 10.0, "p": 0, "deck": True, "fixed": True, "tunnel": True, "fid": "lo",
              "keep_edges": True, "n": [[x, 0.0, 1.0] for x in (0.0, 10.0, 30.0, 40.0)]}
        for dz, right in ((0.5, 3.0), (3.3, 4.0)):
            with self.subTest(dz=dz):
                hi = {**lo, "fid": "hi", "n": [[x, 6.0, 1.0 + dz] for x in (0.0, 10.0, 30.0, 40.0)]}
                (a, _), (b, _) = roadmesh.trim_overlaps(roadmesh.ribbon_pairs([lo, hi]))
                np.testing.assert_allclose((a[0][1, 1], b[1][1, 1]), (right, (6.0 - 3.0) if dz < 1.0 else 2.0), atol=1e-6)

    def test_a_floor_in_its_own_tube_keeps_its_width_under_a_deck_over_it(self):
        """(t1k) roadmesh.trim_overlaps: a tunnel floor in its own tube ("keep_edges") is not pulled in under another
        deck running along it 1.5 m over it (its tube is built at its whole width); that deck still is."""
        lo = {"m": "asphalt", "w": 8.0, "tl": 10.0, "p": 0, "deck": True, "fixed": True, "fid": "lo",
              "n": [[0.0, 0.0, 1.0], [40.0, 0.0, 1.0]]}
        hi = {**lo, "fid": "hi", "n": [[0.0, 6.0, 2.5], [40.0, 6.0, 2.5]]}

        def widths(chunks):
            got = roadmesh.trim_overlaps(roadmesh.ribbon_pairs(chunks))
            return [float(np.max(np.hypot(*(r[0] - r[1]).T))) for r, _c in got]
        w_lo, w_hi = widths([lo, hi])
        self.assertLess(w_lo, 8.0 - 1e-6, "pulled in, as before")
        w_lo2, w_hi2 = widths([{**lo, "keep_edges": True}, hi])
        self.assertAlmostEqual(w_lo2, 8.0, places=6)
        self.assertAlmostEqual(w_hi2, w_hi, places=6)


class LanesInBoxTest(unittest.TestCase):
    """(t1k) The safety net: any sample of a public road's carriageway under an underwater box's roof, over its floor
    and short of the road's clearance (TunnelProfiles._lanes_in_box, earthfast tunnel_lanes_in_box), builds the network
    as without the box; one on the box's floor, on its roof, past its end or a footway does not. The ground roads at
    their built heights (the road stage's grading, not the raw terrain)."""

    def _profiles(self, ground_z, built_z=None):
        import threading
        tp = object.__new__(roads.TunnelProfiles)
        tp._tls = threading.local()
        tp._gcls = {("svc", "g"): "service", ("walk", "g"): "footway", ("st", "g"): "residential"}
        tp._hw = {("svc", "g"): 1.75, ("walk", "g"): 1.0, ("st", "g"): 3.5}
        tp._ground = lambda xy: np.full(len(xy), ground_z)
        if built_z is not None:         # (a grading: the road stage's heights, the terrain under them raw)
            tp.stage = lambda la, lo: None
            tp.raw = lambda la, lo: None
            tp._stage_ground = lambda xy: np.full(len(xy), built_z)
            tp._raw_ground = lambda xy: np.full(len(xy), ground_z)
        return tp

    def _net(self, tp, th):
        main = roads.Spec(7.0, "paved", False, "motorway", False)
        bore = ("bore", 0)
        pool = {bore: (main, np.array([[0.0, 0.0], [50.0, 0.0], [100.0, 0.0]]))}
        tp._tls.staged = {bore: ([(0, 2, 2 if th > 6 else 1)], {0: (1, th, None, (True, True), None)}, True, {}, None,
                                 True)}
        return [bore], pool, {bore: np.array([-5.0, -5.0, -5.0])}, [np.array([-5.0, -5.0, -5.0])]

    def _check(self, tp, ground, th=roadmesh.TUNNEL_H):
        # (a full tube by default, its roof 1.8 m: the blocks raise no ground over it)
        comp, pool, uwf, zs = self._net(tp, th)
        return tp._lanes_in_box(comp, pool, uwf, zs, ground)

    def test_a_lane_under_the_roof_falls_back_one_over_it_or_on_foot_not(self):
        beside = {("svc", "g"): [np.array([[10.0, 3.0], [60.0, 3.0]])]}
        for gz, want in ((-1.0, True), (2.0, False), (-4.9, False)):
            self.assertEqual(self._check(self._profiles(gz), beside), want, gz)
        tp = self._profiles(-1.0)
        self.assertFalse(self._check(tp, {("walk", "g"): [np.array([[10.0, 3.0], [60.0, 3.0]])]}),
                         "a footway is no public road's lane")
        self.assertFalse(self._check(tp, {("svc", "g"): [np.array([[106.0, 0.0], [140.0, 0.0]])]}),
                         "a road going on from the box's end, past its roof, is no lane under it")

    def test_a_skew_crossing_clipping_the_box_s_corner(self):
        # (a service road at 45 degrees over the box's far corner: under 3 m of its centre line under the roof)
        tp = self._profiles(-1.0)
        self.assertTrue(self._check(tp, {("svc", "g"): [np.array([[93.0, 10.0], [108.0, -5.0]])]}))

    def test_an_edge_only_intrusion(self):
        # (a 7 m street beside the box: its centre line 7 m off, outside the roof's 5 m span, its edge 3.5 m off)
        half = 3.5 + 1.2 + roads.TunnelProfiles.LANE_BOX_WALL_M
        self.assertGreater(7.0, half)
        self.assertTrue(self._check(self._profiles(-1.0), {("st", "g"): [np.array([[10.0, 7.0], [60.0, 7.0]])]}))
        self.assertFalse(self._check(self._profiles(-1.0), {("st", "g"): [np.array([[10.0, 9.0], [60.0, 9.0]])]}),
                         "its edge 5.5 m off: outside")

    def test_the_built_height_not_the_raw_terrain(self):
        # (the raw terrain over the roof, the road stage's cut taking the street under it)
        street = {("svc", "g"): [np.array([[10.0, 3.0], [60.0, 3.0]])]}
        self.assertFalse(self._check(self._profiles(2.0), street), "on the raw terrain: over the roof")
        self.assertTrue(self._check(self._profiles(2.0, built_z=-1.0), street), "as built: under it")

    def test_a_lane_between_a_row_s_bores_is_under_the_tube_round_them(self):
        # (t1k, Codex round 2: the meshes build one tube round a row of three side-by-side underwater bores, tube_groups;
        # a lane in the gap between two bores' own spans (10.3 m apart: 0.3 m, the row's widest) lies under that tube's
        # roof, and the net checks it there)
        tp = self._profiles(-2.0)               # (3 m over the floors, the row tube's vault 3.5 m over it there)
        main = roads.Spec(7.0, "paved", False, "motorway", False)
        x = np.arange(0.0, 101.0, 10.0)
        comp, pool, uwf, zs = [], {}, {}, []
        for j, y in enumerate((0.0, 10.3, 20.6)):
            k = (f"bore{j}", 0)
            comp.append(k)
            pool[k] = (main, np.c_[x, np.full(len(x), y)])
            uwf[k] = np.full(len(x), -5.0)
            zs.append(np.full(len(x), -5.0))
        tp._tls.staged = {k: ([(0, len(x) - 1, 2)], {0: (2, roadmesh.TUNNEL_H, None, (True, True), None)}, True, {},
                              None, True) for k in comp}
        own = 3.5 + roadmesh.TUNNEL_SHOULDER + roads.TunnelProfiles.LANE_BOX_WALL_M
        self.assertLess(own, 5.07)                  # (the lane's edges 5.07 m and 5.23 m off the first bore's line)
        self.assertLess(5.23, 10.3 - own)
        gap = {("svc", "g"): [np.array([[20.0, 5.15], [80.0, 5.15]])]}
        tp._hw[("svc", "g")] = 0.08
        self.assertEqual(len(roads.tube_groups([(f"bore{j}.0#0", main, pool[k][1], zs[j], None)
                                                for j, k in enumerate(comp)],
                                               {f"bore{j}.0" for j in range(3)})[0]), 1, "one row")
        self.assertTrue(tp._lanes_in_box(comp, pool, uwf, zs, gap), "under the row's tube between the bores")
        self.assertFalse(tp._lanes_in_box(comp, pool, uwf, zs, {("svc", "g"): [np.array([[20.0, 60.0],
                                                                                       [80.0, 60.0]])]}))

    def test_diverging_member_meets_the_shared_wall_at_floor_height(self):
        tp = self._profiles(10.0)
        comp, pool, uwf, zs = self._net(tp, 5.0)
        k = ("second", 0)
        sp, axis = pool[comp[0]]
        second = axis + [0.0, 8.0]
        pool[k] = (sp, second)
        uwf[k] = zs[0].copy()
        tp._tls.staged[k] = tp._tls.staged[comp[0]]
        comp.append(k)
        zs.append(uwf[k])
        # Isolate the clearance check on the same shared tube in both cases.
        shell = np.c_[axis + [0.0, 4.0], zs[0]]
        with mock.patch.object(roads, "tube_groups", return_value=([], [(0, 1, shell, 15.0)])):
            self.assertFalse(tp._lanes_in_box(comp, pool, uwf, zs, {}))
            second[-1, 1] += 5.0
            with mock.patch.object(roads, "_shell_lines", return_value=[(0, True, 15., shell, shell)]):
                self.assertTrue(tp._lanes_in_box(comp, pool, uwf, zs, {}))
            self.assertTrue(tp._lanes_in_box(comp, pool, uwf, zs, {}), "the outside branch cannot clear both walls")

    def test_shared_box_ends_at_a_diverging_lane_and_the_next_box_survives(self):
        tp = self._profiles(10.0)
        sp = Spec(7.0, "paved", False, "motorway")
        x = np.arange(0.0, 101.0, 5.0)
        paths = [np.c_[x, x * 0], np.c_[x, x * 0 + 9],
                 np.array([[60., 9.], [100., 21.]]), np.array([[100., 0.], [170., 0.]])]
        comp = [(fid, 0) for fid in ("a", "b", "ramp", "continuation")]
        zs = [np.full(len(xy), -5.0) for xy in paths]
        pool = {k: (sp, xy) for k, xy in zip(comp, paths)}
        tp._tls.staged = {k: ([(0, len(xy) - 1, 1)], {0: (1, 5.0, None, (True, False), None)},
                              True, {}, None, True) for k, xy in zip(comp, paths)}
        self.assertTrue(tp._lanes_in_box(comp, pool, dict(zip(comp, zs)), zs, {}),
                        "the candidate has a gap on the ramp despite the surviving mainline and continuation")
        parts = [(tp._part_id(k) + "#0", sp, xy, z, 0.) for k, xy, z in zip(comp, paths, zs)]
        view = types.SimpleNamespace(parts=lambda cells, box: parts, subsea={tp._part_id(k) for k in comp},
                                     height=lambda fid: 5., mouth=lambda fid: (True, False))
        with mock.patch.object(roads, "UNDERWATER_BOX", True):
            chunks = roads._tunnel_chunks(view, [], (-5., -30., 175., 30.))
        shell = [c for c in chunks if c.get("tube_only") and c["w"] > sp.width]
        self.assertTrue(shell)
        end = max(c["n"][-1][0] for c in shell if c["n"][0][0] == 0.)
        self.assertGreater(end, 40.)
        self.assertLessEqual(end, 70.)
        self.assertFalse(any(c["portal"][-1] for c in shell if c["n"][-1][0] == end))
        self.assertTrue(any(c.get("tube_only") and c["w"] == sp.width and c["n"][0][0] >= end
                            and c["n"][0][1] == 0. for c in chunks), "the clear branch resumes in its own tube")
        floors = [c for c in chunks if c.get("deck") and c.get("twin_floor")]
        self.assertEqual(sum(c["n"][-1][0] == 100. for c in floors if c.get("no_tube")), 2)
        self.assertTrue(any(c["n"][-1][0] == 170. and not c.get("no_tube") for c in floors))
        self.assertTrue(all(p[2] == -5. for c in floors for p in c["n"]))

    def test_cut_roofs_cover_every_closed_lane_between_mismatched_vertices(self):
        tp = self._profiles(10.)
        sp = Spec(4., "paved", False, "residential")
        comp = [(name, 0) for name in ("left", "right", "approach")]
        paths = [np.array([[0., y], [50., y], [100., y]]) for y in (-4., 4.)]
        paths.append(np.array([[85., 8.], [85., 12.]]))  # an open lane crosses the outer shared wall only
        zs = [np.full(len(xy), -5.) for xy in paths]
        pool = {k: (sp if i < 2 else Spec(0.2, "paved", False, "service"), paths[i])
                for i, k in enumerate(comp)}
        closed = ([(0, 2, 1)], {0: (1, 5., None, (False, False), None)}, True, {}, None, True)
        tp._tls.staged = {comp[0]: closed, comp[1]: closed, comp[2]: ([(0, 1, 0)], {}, False, {}, None, False)}
        floors = dict(zip(comp[:2], zs[:2]))
        shell = np.array([[0., 0., -5.], [60., 0., -5.], [100., 0., -5.]])
        parts = [(tp._part_id(k) + "#0", pool[k][0], xy, z, 0.) for k, xy, z in zip(comp, paths, zs)]
        view = types.SimpleNamespace(parts=lambda *_: parts[:2], open_parts=lambda *_: parts[2:],
                                     subsea={tp._part_id(k) for k in floors}, height=lambda _: 5.,
                                     mouth=lambda _: (False, False))
        with mock.patch.object(roads, "tube_groups", return_value=([], [(0, 1, shell, 16.)])):
            self.assertFalse(tp._lanes_in_box(comp, pool, floors, zs, {}))
            with mock.patch.object(roads, "UNDERWATER_BOX", True):
                chunks = roads._tunnel_chunks(view, [], (-1., -20., 101., 20.))
            emitted = [np.asarray(c["n"]) for c in chunks if c.get("tube_only")]
            for y in (-4., 4.):
                intervals = sorted((r[0, 0], r[-1, 0]) for r in emitted if r[0, 1] in (0., y))
                self.assertEqual(intervals, [(0., 60.), (60., 100.)])
            # A 1 cm gap between samples on just the right lane rejects the entire cut.
            shells = roads._shell_lines
            def gap(*args):
                for owner, shared, w, original, run in shells(*args):
                    if owner == 1 and not shared:
                        run = run.copy()
                        run[0, 0] += 0.01
                    yield owner, shared, w, original, run
            with mock.patch.object(roads, "_shell_lines", gap):
                self.assertTrue(tp._lanes_in_box(comp, pool, floors, zs, {}))

    def test_packed_row_closes_the_missing_span_when_individual_walls_do_not_fit(self):
        x = np.array([0., 30., 60., 100.])
        z = np.full(len(x), -5.)
        shell = np.c_[x, 0. * x, z]
        sp = Spec(6., "paved", False, "motorway")
        parts = [(str(i), sp, np.c_[x, i * np.array([6., 6., 8., 8.])], z, None) for i in (-1, 0, 1)]
        runs = list(roads._shell_lines(parts, (0, 1, 2), shell, 17.2, 1, roads._shell_lanes(parts),
                                       lambda _: 5., lambda _: (0., 0.)))
        self.assertEqual([(shared, w) for _, shared, w, _, _ in runs], [(True, 17.2), (True, 22.)])
        np.testing.assert_array_equal(runs[0][-1][-1], runs[1][-1][0])
        roofs = roads._roof_arrays([(r, w, 5.) for _, _, w, _, r in runs])
        for _, _, xy, z, _ in parts:
            self.assertTrue(roads.fast._ef.tunnel_roofs_cover(np.c_[xy, z], *roofs, [0., 0.], roads.TWIN_DZ_M))

    def test_short_terminal_branch_uses_only_its_own_mouth_transition(self):
        sp = Spec(4., "paved", False, "residential")
        axis = np.array([[0., 0., -5.], [50., 0., -5.], [61., 0., -5.]])
        shell = axis.copy()
        shell[1, 0] = 60.
        parts = [(str(i), sp, axis[:, :2] + [0., y], axis[:, 2], None) for i, y in enumerate((-4., 4.))]
        crossing = ("open", Spec(.2, "paved", False, "service"), np.array([[60.5, 8.], [60.5, 12.]]),
                    np.full(2, -5.), None)
        runs = list(roads._shell_lines(parts, (0, 1), shell, 16., 0, roads._shell_lanes([*parts, crossing]),
                                       lambda _: 5., lambda q: (0., 3.) if q == 0 else (3., 0.)))
        self.assertEqual([(owner, shared, run[0, 0], run[-1, 0]) for owner, shared, _, _, run in runs],
                         [(0, True, 0., 60.), (1, False, 60., 61.)])

    def test_coverage_requires_the_lane_floor_and_an_actual_mouth_band(self):
        lane = np.array([[0., 0., -5.], [50., 0., -5.]])
        roof = lane.copy()
        roof[0, 0] = 3.
        packed = roads._roof_arrays([(roof, 7., 5.)])
        cover = roads.fast._ef.tunnel_roofs_cover
        self.assertTrue(cover(lane, *packed, [3., 0.], roads.TWIN_DZ_M))
        self.assertFalse(cover(lane, *packed, [0., 3.], roads.TWIN_DZ_M))
        self.assertFalse(cover(lane + [0., 0., -8.], *packed, [3., 0.], roads.TWIN_DZ_M))
        r, _, w, h = packed
        for invalid in ((r[:, :2], [0, 2], w), (r, [0, 3], w), (r, [0, 2], [np.nan])):
            with self.assertRaises(ValueError):
                cover(lane, invalid[0], np.array(invalid[1]), np.array(invalid[2]), h, [0., 0.], 2.)
        with self.assertRaises(ValueError):
            cover(lane * np.nan, *packed, [0., 0.], 2.)

    def test_over_a_low_box_the_blocks_raise_the_ground_over_its_roof(self):
        # (arch_raise: ARCH_SOIL_MIN over a low box's roof, cut to its floor at its mouths: no lane under it)
        street = {("svc", "g"): [np.array([[10.0, 3.0], [60.0, 3.0]])]}
        self.assertFalse(self._check(self._profiles(-1.0), street, th=5.0))


class RoadStageSamplerTest(unittest.TestCase):
    """(t1k, Codex round 2) The tunnels' stores read the road stage point by point (grading.roads_ground_points): a
    point's height the same whatever other points it is asked with, and on either side of a planning region's edge."""

    def test_the_same_heights_alone_or_together_across_a_region_edge(self):
        class Planner:
            def __init__(self, off):
                self.off = off

            def apply(self, la, lo, base, lift, roads_only=False):
                # (a batch's plans are every cell its points reach: here the height moves with the batch's size)
                return np.asarray(base, np.float64) + self.off + 0.01 * len(base)

        class Store:
            planners = {0: Planner(1.0), 1: Planner(2.0)}

            def planners_of(self, la, lo):
                return [(self.planners[int(float(np.asarray(lo).ravel()[0]) > 0.0)], None)]

        g = types.SimpleNamespace(store=Store())
        la = np.array([10.0, 10.0, 10.0, 10.0])
        lo = np.array([-0.002, -0.001, 0.001, 0.002])
        base = np.array([5.0, 6.0, 7.0, 8.0])
        together = grading.roads_ground_points(g, la, lo, base)
        alone = np.array([grading.roads_ground_points(g, la[q:q + 1], lo[q:q + 1], base[q:q + 1])[0] for q in range(4)])
        np.testing.assert_array_equal(together, alone)
        np.testing.assert_array_equal(together, base + np.array([1.0, 1.0, 2.0, 2.0]) + 0.01)

    def test_the_stores_reach_one_fallback_decision(self):
        # (the grading's store reads the road stage through its planner (_roads_ground), a block's or a tile's through
        # the grader over the store (TunnelProfiles.stage): both roads_ground_points, so a lane across a region's edge
        # gets the same heights, asked in any grouping, and the same verdict whichever store solved the network)
        import threading
        from test_roads import FRAME, LON

        class Planner:
            def __init__(self, off, store=None):
                self.off, self.store = off, store

            def apply(self, la, lo, base, lift, roads_only=False):
                return np.asarray(base, np.float64) + self.off - 0.01 * len(base)

        class Store:
            def __init__(self):
                self.p = {0: Planner(-4.0, self), 1: Planner(-3.5, self)}

            def planners_of(self, la, lo):
                return [(self.p[int(float(np.asarray(lo).ravel()[0]) > LON)], None)]

        store = Store()
        grader = types.SimpleNamespace(store=store)     # (the blocks' and the tiles' g: the grader over the store)
        raw = lambda la, lo: np.full(np.shape(la), 3.0)      # noqa: E731
        stages = {"grading": lambda la, lo: grading.roads_ground_points(store.p[0], la, lo, raw(la, lo)),
                  "block": lambda la, lo: grading.roads_ground_points(grader, la, lo, raw(la, lo))}
        xy = np.c_[np.linspace(-40.0, 40.0, 81), np.full(81, 3.0)]
        got, verdicts = {}, {}
        for name, stage in stages.items():
            tp = object.__new__(roads.TunnelProfiles)
            tp.frame, tp.stage, tp.raw = FRAME, stage, raw
            got[name] = (tp._stage_ground(xy), np.concatenate([tp._stage_ground(xy[:30]), tp._stage_ground(xy[30:])]))
            tp._tls = threading.local()
            tp._gcls, tp._hw = {("svc", "g"): "service"}, {("svc", "g"): 1.75}
            comp, pool, uwf, zs = LanesInBoxTest()._net(tp, roadmesh.TUNNEL_H)
            pool[comp[0]] = (pool[comp[0]][0], np.array([[-50.0, 0.0], [0.0, 0.0], [50.0, 0.0]]))
            verdicts[name] = tp._lanes_in_box(comp, pool, uwf, zs, {("svc", "g"): [xy]})
        np.testing.assert_array_equal(got["grading"][0], got["grading"][1])
        np.testing.assert_array_equal(got["grading"][0], got["block"][0])
        np.testing.assert_array_equal(got["block"][0], got["block"][1])
        self.assertEqual(verdicts["grading"], verdicts["block"])
        self.assertTrue(verdicts["grading"], "the lane east of the edge (0.5 m higher) is under the roof too")


class DipForCrossingsTest(unittest.TestCase):
    """(t1k) A low tube's floor goes down by what every road crossing over it lacks, wholly under each crossing (a
    crossing in the dip's eased stretch near a mouth too), and the final floor and vault are checked against each:
    else the section is open road (TunnelProfiles._dip_for)."""

    def _tp(self, road_z):
        tp = object.__new__(roads.TunnelProfiles)
        tp._ground = lambda pts: np.full(len(pts), road_z)
        return tp

    def test_a_crossing_in_the_eased_stretch_gets_the_whole_dip(self):
        s = np.arange(0.0, 241.0, 1.0)
        xy = np.c_[s, np.zeros(len(s))]
        floor = np.full(len(s), 0.0)
        cover = np.full(len(s), 20.0)
        a, b = 80, 160                       # (the section; the crossing 2 m inside its start: ARCH_SIZE_SKIP_M)
        ground = {("x", "g"): [np.array([[82.0, -20.0], [82.0, 20.0]])]}
        need = 4.5
        tp = self._tp(4.0)                   # (the road over it 4 m over the floor: 1.2 m short for a 4.5 m tube)
        got = tp._dip_for(s, floor, cover, a, b, 1, need, math.inf, (False, False), xy, ground)
        self.assertIsNotNone(got)
        self.assertLessEqual(float(np.interp(82.0, s, got)) + need + roads.BORE_FIT_M, 4.0 + 1e-6,
                             "the vault under the crossing by BORE_FIT_M")
        # (a crossing the floor cannot go down for, the section's start a joint: open road)
        self.assertIsNone(tp._dip_for(s, floor, cover, a, b, 1, need, math.inf, (True, False), xy, ground))

    def test_the_cover_s_room_below_zero_is_lowered_by_all_of_it(self):
        s = np.arange(0.0, 501.0, 1.0)
        xy = np.c_[s, np.zeros(len(s))]
        floor = np.zeros(len(s))
        cover = np.full(len(s), 0.5)
        tp = self._tp(100.0)
        got = tp._dip_for(s, floor, cover, 200, 300, 1, 4.5, 0.5 - roads.TUNNEL_SOIL_M, (False, False), xy, {})
        self.assertIsNotNone(got)
        self.assertGreaterEqual(float((cover + floor - got)[205:296].min()) - roads.TUNNEL_SOIL_M, 4.5 - 1e-6,
                                "lowered by the whole lack (5.0 m), not the room clamped at 0 (4.5 m)")


class BoxCoverTest(unittest.TestCase):
    """(t1k) An underwater box's cover top lies COVER_OVER_BOX over its flat roof (portals.cover over=): 0.3 m stood
    over the ground beside Holland's mouths, where the ground lay 0.13 m over the roof."""

    def test_the_box_cover_stays_under_thin_ground(self):
        import portals
        mid = np.c_[np.arange(0, 21, 2.0), np.zeros(11)]
        left = np.c_[np.zeros(11), np.ones(11)]
        z, ground = np.zeros(11), np.full(11, 5.13)
        tops = {}
        for ov in (portals.COVER_OVER, portals.COVER_OVER_BOX):
            P = np.asarray(portals.cover(mid, left, z, ground, 4.7, 5.0, (False, False), 4.0, 4.0, None,
                                         over=ov)[0])
            tops[ov] = float(P[:, 2].max())
        self.assertAlmostEqual(tops[portals.COVER_OVER], 5.3)
        self.assertLessEqual(tops[portals.COVER_OVER_BOX], 5.13, "under the ground over the roof")

class TubeClearanceTest(unittest.TestCase):
    """(t1k) A low tube clears its way (roads.tube_clearance: the mapped maxheight, else by class) by its floor going down
    (roads.dip_floor), never by its vault going up."""

    def test_the_clearance_a_way_needs(self):
        sp = lambda cls: roads.Spec(7.0, "paved", False, cls, False)      # noqa: E731
        self.assertEqual(roads.tube_clearance(sp("primary")), roads.CLEAR_MAJOR_M)
        self.assertEqual(roads.tube_clearance(sp("residential")), roads.CLEAR_MINOR_M)
        self.assertEqual(roads.tube_clearance(sp("cycleway")), roads.CLEAR_CYCLE_M)
        self.assertEqual(roads.tube_clearance(sp("footway")), roads.CLEAR_FOOT_M)
        self.assertEqual(roads.tube_clearance(sp("residential"), 3.2), 3.2, "the mapped maxheight")

    def test_an_arch_tall_enough_for_its_edges(self):
        road = roads.Spec(4.0, "paved", False, "unclassified", False)
        h = roads.tube_height_for(road, 3.6)
        self.assertAlmostEqual(roads.arch_edge_clear(h, 4.0), roads.CLEAR_MINOR_M, places=6)
        self.assertEqual(roads.tube_height_for(road, 6.0), 6.0)

    def test_the_floor_goes_down_within_its_limits_or_not_at_all(self):
        s = np.arange(0.0, 201.0, 1.0)
        floor = np.full(len(s), 10.0)
        got = roads.dip_floor(s, floor, 90, 110, 1.0, (False, False))
        self.assertIsNotNone(got)
        self.assertEqual(float(got[0]), 10.0)
        self.assertEqual(float(got[-1]), 10.0)
        self.assertTrue(np.allclose(got[90:111], 9.0))
        self.assertLessEqual(float(np.abs(np.diff(got)).max()), roads.DIP_GRADE_MAX + 1e-9)
        self.assertIsNone(roads.dip_floor(s, floor, 5, 195, 1.0, (False, False)), "too near its portals")
        self.assertIsNone(roads.dip_floor(s, floor, 90, 110, 1.0, (True, False)), "an end a joint")


class ShallowFullTest(unittest.TestCase):
    def kinds(self, length, cover):
        s = np.arange(0.0, length + 40.0 + 1e-9, 2.0)
        g = np.full(len(s), 10.0)
        g[(s > 20) & (s < 20 + length)] = 10.0 + cover
        return roads.tunnel_sections(s, g)[1][(s > 24) & (s < 16 + length)]

    def test_short_embankment_low_arch(self):
        self.assertTrue((self.kinds(30.0, 9.0) == 1).all(), "under an embankment: a low arch")
        self.assertTrue((self.kinds(80.0, 9.0) == 2).all(), "long: a full tunnel")
        self.assertTrue((self.kinds(30.0, 20.0) == 2).all(), "deep: a full tunnel")


class LowMouths(unittest.TestCase):
    """A full tube (6.8 m) under a terrace a few metres over its floor for the first 60 m, a mountain past it: its mouth
    stood out of the ground (service tunnels under the A7 in Hamburg, the NorthConnex ramps in Sydney)."""

    def sections(self, on, terrace=5.0):
        from test_roads import features, FRAME, LON, M_LON
        f = features([[(-250, 0), (250, 0)]], ["motorway"], flags=[(0, "is_tunnel")])

        def ground(la, lo):
            d = 250.0 - np.abs((np.asarray(lo) - LON) * M_LON)      # m inside the portals
            return 30.0 + np.where(d > 0.5, terrace, 0.0) + np.clip(d - 60.0, 0.0, 40.0)
        with mock.patch.object(roads, "LOW_MOUTHS", on), mock.patch.object(roads, "BURY_ON", False):
            tp = roads.TunnelProfiles(FRAME, lambda key: f, ground)
            got = tp.parts([f], (-300.0, -64.0, 300.0, 64.0))
        return sorted((float(p[2][0, 0]), float(p[2][-1, 0]), float(tp.height(p[0]))) for p in got)

    def test_a_full_tube_s_shallow_mouths_are_low(self):
        whole = self.sections(False)
        self.assertEqual(len(whole), 1, whole)
        self.assertAlmostEqual(whole[0][2], roadmesh.TUNNEL_H)
        secs = self.sections(True)
        self.assertEqual(len(secs), 3, secs)
        self.assertLess(secs[0][2], roadmesh.TUNNEL_H - 1.0)
        self.assertAlmostEqual(secs[1][2], roadmesh.TUNNEL_H)
        self.assertLess(secs[2][2], roadmesh.TUNNEL_H - 1.0)
        # (as long as before, and the low part as far as the terrace)
        self.assertAlmostEqual(secs[0][0], whole[0][0], delta=0.01)
        self.assertAlmostEqual(secs[2][1], whole[0][1], delta=0.01)
        self.assertTrue(55.0 < secs[0][1] - secs[0][0] < 75.0, secs)

    def test_a_mouth_under_enough_ground_stays_a_full_tube(self):
        self.assertEqual(self.sections(True, terrace=8.0), self.sections(False, terrace=8.0))


class Underwater(unittest.TestCase):
    """GitHub #128 (the Burnley Tunnel, Melbourne): an underwater tunnel split into a dry piece and a wet one is
    left out whole; the dry piece alone was built as a trench ending at the river."""

    def setup(self, wet_from_m):
        from test_roads import features, FRAME, LON, M_LON
        f = features([[(-200, 0), (0, 0)], [(0, 0), (200, 0)]], ["primary", "primary"],
                     flags=[(0, "is_tunnel"), (1, "is_tunnel")])
        tp = roads.TunnelProfiles(FRAME, lambda key: f, lambda la, lo: np.full(np.shape(la), 30.0))
        tp.wet = lambda la, lo: np.where((np.asarray(lo) - LON) * M_LON > wet_from_m, 8.0, 0.0)
        return tp, f

    def fresh(self, tp, f):
        t = roads.TunnelProfiles(tp.frame, lambda key: f, tp.elev)
        t.wet = tp.wet
        return t

    def test_the_dry_piece_of_an_underwater_tunnel_goes_too(self):
        tp, f = self.setup(20.0)                # the second piece is under water from 20 m on
        box = (-256.0, -64.0, 0.0, 64.0)
        self.assertEqual(tp.parts([f], box), [], "no piece of it on land")
        self.assertEqual(tp.open_parts([f], box), [], "no open trench either")
        self.assertTrue(self.fresh(tp, f).drowned((str(f.ids[0]), 0), roads.tunnel_parts(f, 0)[0]),
                        "the grader's question gets the same answer")

    def test_a_dry_tunnel_stays(self):
        tp, f = self.setup(1000.0)              # no water near it
        box = (-256.0, -64.0, 256.0, 64.0)
        self.assertTrue(tp.parts([f], box) or tp.open_parts([f], box))
        self.assertFalse(self.fresh(tp, f).drowned((str(f.ids[0]), 0), roads.tunnel_parts(f, 0)[0]))

    def test_the_graders_answer_is_the_same_before_and_after_a_solve(self):
        """A solve takes the dry tunnels that only cross the wet one out of its marks again (subsea's membership): a cell
        planned after a neighbour's solve got another answer, so other ramps, than one planned before it."""
        import subsea
        tp, f = self.setup(20.0)
        dry, ring = (str(f.ids[0]), 0), roads.tunnel_parts(f, 0)[0]
        before = self.fresh(tp, f).drowned(dry, ring)

        def profiles(owner, comp, pool, ground):
            return {}, {k: str(k[0]) != dry[0] for k in comp}       # (the first piece is a dry tunnel of its own)
        solved = self.fresh(tp, f)
        with mock.patch.object(subsea, "profiles", profiles):
            solved.parts([f], (-256.0, -64.0, 256.0, 64.0))
        self.assertFalse(solved._drowned[solved._part_id(solved._canon_key(dry))], "(the solve's own mark)")
        self.assertEqual(solved.drowned(dry, ring), before)
        asked = self.fresh(tp, f)
        asked.drowned(dry, ring)
        self.assertEqual(asked._drowned, {}, "a question marks nothing for the solves")

    def test_a_dry_tunnel_crossed_by_an_underwater_one_has_a_wet_ones_approach(self):
        """The dry tunnels an underwater one crosses are solved with it, and so are their approaches: by its own network
        alone one came up 1.6 m deeper than the twin beside it. Not one that is only near it, nor where the underwater one ends
        in the water, so is not built (with the Revamped roads all of them, as before)."""
        from test_roads import features, FRAME, LON, M_LON
        f = features([[(-200, 0), (200, 0)], [(0, -200), (0, 200)], [(-150, 30), (-150, 200)]], ["primary"] * 3,
                     flags=[(0, "is_tunnel"), (1, "is_tunnel"), (2, "is_tunnel")])
        tp = roads.TunnelProfiles(FRAME, lambda key: f, lambda la, lo: np.full(np.shape(la), 30.0))
        for sea_to, boxes, want in ((160.0, False, [True, True, False]), (1000.0, False, [True, False, False]),
                                    (1000.0, True, [True, True, True])):
            def wet(la, lo, sea_to=sea_to):         # (under the first alone)
                e = (np.asarray(lo) - LON) * M_LON
                return np.where((e > 60.0) & (e < sea_to), 8.0, 0.0)
            tp.wet = wet
            with mock.patch.object(roads, "UNDERWATER_BOX", boxes):
                t = self.fresh(tp, f)
                got = [t.drowned((str(f.ids[i]), 0), roads.tunnel_parts(f, i)[0]) for i in (0, 1, 2)]
            self.assertEqual(got[:2], want[:2])
            self.assertIn(got[2], (want[2], False))         # (read with them or not: never wet with standard roads)

    def test_an_answer_from_water_read_short_is_not_kept(self):
        import revisit
        tp, f = self.setup(20.0)
        key, ring, water = (str(f.ids[0]), 0), roads.tunnel_parts(f, 0)[0], tp.wet

        def short(la, lo):
            revisit.fault()
            return np.zeros(np.shape(la))
        t = self.fresh(tp, f)
        t.wet = short
        for _ in range(2):              # (every plan made with it has the fault, not the first alone)
            with revisit.scope() as read:
                self.assertFalse(t.drowned(key, ring))
            self.assertFalse(read.complete)
        t.wet = water
        with revisit.scope() as read:
            self.assertTrue(t.drowned(key, ring), "the water is there now")
        self.assertTrue(read.complete)
        t.wet = short
        with revisit.scope() as read:
            self.assertTrue(t.drowned(key, ring), "a complete answer is kept")
        self.assertTrue(read.complete)

    def test_a_bridge_ahead_whose_heights_fail_is_a_fault(self):
        import revisit
        import roadz
        from test_roads import features, FRAME
        f = features([[(-200, 0), (0, 0)], [(0, 0), (200, 0)]], ["motorway", "motorway"],
                     flags=[(0, "is_tunnel"), (1, "is_bridge")])
        tp = roads.TunnelProfiles(FRAME, lambda key: f, lambda la, lo: np.full(np.shape(la), 30.0))

        def ask(observed):
            with mock.patch.object(roadz, "PROVIDER", types.SimpleNamespace(enabled=True, lidar=False, observed=observed)), \
                    revisit.scope() as read:
                return tp._deck_ahead_z(np.zeros(2), np.array([1.0, 0.0])), read.complete

        def broken(*_a):
            raise OSError("cut short")
        z, complete = ask(lambda frame, q, *_a: np.full(len(q), 36.0))
        self.assertIsNotNone(z)
        self.assertTrue(complete)
        self.assertEqual(ask(broken), (None, False), "the ground there this time, and nothing made of it is kept")

    def one_piece(self, wet_fn):
        from test_roads import features, FRAME
        f = features([[(-300, 0), (300, 0)]], ["motorway"], flags=[(0, "is_tunnel")])
        tp = roads.TunnelProfiles(FRAME, lambda key: f, lambda la, lo: np.full(np.shape(la), 30.0))
        tp.wet = wet_fn
        return tp, f

    def test_a_long_tunnel_under_a_river_goes(self):
        # the Burnley Tunnel: 70 m under the Yarra in 3.2 km (2 %): under the share, but under water in its middle
        from test_roads import LON, M_LON
        tp, f = self.one_piece(lambda la, lo: np.where(np.abs((np.asarray(lo) - LON) * M_LON) < 20, 6.0, 0.0))
        box = (-256.0, -64.0, 256.0, 64.0)
        self.assertEqual(tp.parts([f], box) + tp.open_parts([f], box), [])

    def test_a_mountain_lake_far_over_a_deep_tunnel_is_no_river(self):
        # the Gotthard road tunnel: one pond ~900 m over it left all 17 km out (2026-10-28)
        from test_roads import features, FRAME, LON, M_LON
        f = features([[(-300, 0), (300, 0)]], ["motorway"], flags=[(0, "is_tunnel")])
        mountain = lambda la, lo: 30.0 + np.maximum(0.0, 600.0 - 2.0 * np.abs((np.asarray(lo) - LON) * M_LON))
        tp = roads.TunnelProfiles(FRAME, lambda key: f, mountain)
        tp.wet = lambda la, lo: np.where(np.abs((np.asarray(lo) - LON) * M_LON) < 20, 3.0, 0.0)
        box = (-256.0, -64.0, 256.0, 64.0)
        self.assertTrue(tp.parts([f], box) + tp.open_parts([f], box))

    def test_a_portal_on_a_bank_stays(self):
        # Fort Pitt: one end a little "in" the river, the tunnel itself under the hill
        from test_roads import LON, M_LON
        tp, f = self.one_piece(lambda la, lo: np.where((np.asarray(lo) - LON) * M_LON > 290, 6.0, 0.0))
        box = (-256.0, -64.0, 256.0, 64.0)
        self.assertTrue(tp.parts([f], box) + tp.open_parts([f], box))

    def test_wet_run_inside(self):
        xy = np.c_[np.arange(0, 100, 2.0), np.zeros(50)]
        w = np.zeros(50, bool)
        w[20:30] = True
        self.assertAlmostEqual(roads.wet_run_inside(xy, w), 22.0)       # between the dry points either side
        w = np.zeros(50, bool)
        w[40:] = True
        self.assertEqual(roads.wet_run_inside(xy, w), 0.0)              # at an end: a portal on a bank


class PortalDecks(unittest.TestCase):
    """roads._portal_decks: a short ground gap between a tunnel's portal and a bridge of the same road is bridge (CA-1's
    northbound Tom Lantos bore: 18 m of ground between them graded as a 22 % drop onto the bridge, 2026-11-09)."""

    def feats(self, gap_m, side_road=False):
        from test_roads import features
        # 1000 m west-east: tunnel 0-0.5, then gap_m of ground, then a bridge to 0.8
        a = 0.5 + gap_m / 1000.0
        lines, classes = [[(-500, 0), (500, 0)]], ["trunk"]
        if side_road:                           # (a road ending in the gap: a junction there)
            lines.append([(gap_m / 2, 0), (gap_m / 2, 50)])
            classes.append("residential")
        return features(lines, classes, flags=[(0, "is_tunnel", 0.0, 0.5), (0, "is_bridge", a, 0.8)])

    def ranges(self, f):
        return [(round(a, 3), round(b, 3), k) for a, b, k in roads._portal_decks(f, 0, roads.tag_level_ranges(f, 0))]

    def test_a_short_gap_is_bridge(self):
        self.assertEqual(self.ranges(self.feats(18.0)), [(0.0, 0.5, "tunnel"), (0.5, 0.8, "bridge")])

    def test_a_long_gap_or_a_junction_stays_ground(self):
        self.assertEqual(self.ranges(self.feats(60.0)), [(0.0, 0.5, "tunnel"), (0.56, 0.8, "bridge")])
        self.assertEqual(self.ranges(self.feats(18.0, side_road=True)), [(0.0, 0.5, "tunnel"), (0.518, 0.8, "bridge")])


@unittest.skipIf(roads.MAPPED_RANGES(), "the map's ranges strictly")
class RampInTheLanes(unittest.TestCase):
    """A tunnel under a street 9 m up, and a ramp mapped 7 m beside it, into its lanes, that comes down from that street to the
    tunnel's mouth (a city interchange: the ground over the tunnel's roof stood 5.6 m high across the ramp)."""

    def opened(self, ramp=((0, 7), (150, 7)), street=None, ends=(False, True)):
        import geodesy
        from types import SimpleNamespace
        tp = roads.TunnelProfiles(geodesy.EnuFrame(46.6, 8.6), lambda key: None, None)
        s = np.arange(0.0, 101.0, 4.0)
        lines = {("r", "0"): [np.array(ramp, float)]}
        if street is not None:
            lines["s", "0"] = [np.array(street, float)]
        tp._hw = dict.fromkeys(lines, 6.0)
        tp._ground = lambda q: np.clip((100.0 - np.asarray(q)[:, 0]) * 0.15, 0.0, 9.0)      # (down from 40 m on)
        kinds, fit = tp._open_at_ramps(("t", "0"), SimpleNamespace(cls="motorway", width=13.0), np.c_[s, 0.0 * s], s,
                                       0.0 * s, np.ones(len(s), int), lines, ends)
        return None if kinds is None else (float(s[kinds != 0][-1]), {float(a): round(float(h), 2) for a, h in zip(s, fit) if h == h})

    def test_the_tunnel_ends_where_the_ramp_is_below_its_lowest_roof(self):
        # (3.6 m and half a metre over it: 4.1 m, at 72.7 m)
        self.assertEqual(self.opened(), (72.0, {64.0: 5.4, 68.0: 4.8, 72.0: 4.2}))

    def test_under_a_street_at_an_angle_it_goes_on_to_the_streets_far_edge(self):
        end, low = self.opened(street=((20, -45), (110, 45)))       # (over the tunnel at 65 m, 45 degrees)
        # (its far edge leaves the tunnel's lanes 15 m on: 6 m and 0.7 of the tunnel's 6.5 m, over 0.7)
        self.assertEqual(end, 80.0)
        self.assertEqual(low, {64.0: 5.4, 68.0: 4.8, 72.0: 4.2, 76.0: 4.1, 80.0: 4.1})

    def test_no_ramp_in_its_lanes_or_no_mouth_there_opens_nothing(self):
        self.assertIsNone(self.opened(ramp=((0, 13), (150, 13))))
        self.assertIsNone(self.opened(ramp=((60, -50), (60, 50))))
        self.assertIsNone(self.opened(ends=(True, False)))

    def test_a_lid_on_the_first_sample_alone_makes_no_section(self):
        """The first sample is every portal's own: a section of it alone has no length, and the tunnel's own section then no mouth."""
        from test_roads import features, FRAME
        f = features([[(-250, 0), (250, 0)]], ["motorway"], flags=[(0, "is_tunnel")])

        def lid(_self, _k, _spec, _xy, s, _floor, kinds, *_a):
            return np.ones(len(s), int), np.where(np.arange(len(s)) == 0, 4.5, np.nan)
        got = {}
        for on in (False, True):
            tp = roads.TunnelProfiles(FRAME, lambda key: f, lambda la, lo: np.full(np.shape(la), 30.0) + 12.0 * (
                np.abs(FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)[0]) < 249.0))
            with mock.patch.object(roads.TunnelProfiles, "_open_at_ramps", lid if on else roads.TunnelProfiles._open_at_ramps):
                parts = tp.parts([f], (-300.0, -64.0, 300.0, 64.0))
            got[on] = [(len(p[2]) > 1 and float(np.hypot(*(p[2][-1, :2] - p[2][0, :2]))) > 1.0, tp.mouths[p[0]]) for p in parts]
        self.assertTrue(all(long for long, _m in got[True]), got)
        self.assertEqual(got[True][0][1], got[False][0][1])

    def test_a_lid_shorter_than_the_mouths_band_makes_no_section(self):
        """A lid over the first or the last metres of a tunnel, fewer than a mouth's flat band (roads.LOW_HOLE_M), the tube
        going on behind them: no section of their own. The tube's section had no mouth then, and its ground rose uncut
        across the lanes right inside the portal (2 m of lid at a city trunk road's portal: the tunnel was shut)."""
        from test_roads import features, FRAME
        f = features([[(-250, 0), (-248, 0), (248, 0), (250, 0)]], ["motorway"], flags=[(0, "is_tunnel")])
        seen = {}

        def lid(end):
            def low(_self, _k, _spec, _xy, s, _floor, kinds, *_a):
                at = (s <= s[1]) if end == 0 else (s >= s[-1])
                seen[end] = float(s[1] - s[0]) if end == 0 else float(s[-1] - s[-2])
                return np.where(at, 1, kinds), np.where(at, 4.5, np.nan)
            return low
        got = {}
        for end in (None, 0, 1):
            tp = roads.TunnelProfiles(FRAME, lambda key: f, lambda la, lo: np.full(np.shape(la), 30.0) + 12.0 * (
                np.abs(FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)[0]) < 249.0))
            with mock.patch.object(roads.TunnelProfiles, "_open_at_ramps",
                                   roads.TunnelProfiles._open_at_ramps if end is None else lid(end)):
                parts = tp.parts([f], (-300.0, -64.0, 300.0, 64.0))
            got[end] = [(round(float(np.hypot(*(p[2][-1, :2] - p[2][0, :2]))), 1), tp.mouths.get(p[0]), tp.heights.get(p[0]))
                        for p in parts]
        for end in (0, 1):
            self.assertLess(seen[end], roads.LOW_HOLE_M)        # (the lid's piece is shorter than the band)
            self.assertEqual(got[end], got[None], (end, got))

    @staticmethod
    def _lidded(lines, ground, at, low=4.1):
        """[(length m, mouths, height)] per part id of tunnels (lines) under ground(x), with a lid low m high where at(key, x)."""
        from test_roads import features, FRAME
        f = features(lines, ["primary"] * len(lines), flags=[(n, "is_tunnel") for n in range(len(lines))])

        def lid(_self, k, _spec, xy, _s, _floor, kinds, *_a):
            on = at(str(k[0]), np.asarray(xy)[:, 0])
            return (np.where(on, 1, kinds), np.where(on, low, np.nan)) if on.any() else (None, None)
        tp = roads.TunnelProfiles(FRAME, lambda key: f, lambda la, lo: ground(
            np.asarray(FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)[0])))
        out = {}
        with mock.patch.object(roads.TunnelProfiles, "_open_at_ramps", lid):
            for p in tp.parts([f], (-300.0, -64.0, 300.0, 64.0)):
                out.setdefault(next(q for q in ("id000", "id001") if q in str(p[0])), []).append((round(float(np.hypot(*np.diff(p[2][:, :2], axis=0).T).sum()), 1),
                                                           tp.mouths.get(p[0]), tp.heights.get(p[0])))
        return out

    def test_a_short_low_tunnel_with_its_last_metre_under_a_street_is_one_low_tube(self):
        """A low tunnel 24 m long, its last metres covered only for the street there: one tube of the lid's height with
        both its mouths. As without the lid the street broke off into its open end (GitHub #201); with a section of their own
        the tube had no mouth at that end."""
        ground = lambda x: 30.0 + 5.2 * (np.abs(x) < 11.9)      # noqa: E731
        got = self._lidded([[(-12, 0), (-10, 0), (10, 0), (12, 0)]], ground, lambda _k, x: x > 11.0)
        self.assertEqual(len(got["id000"]), 1, got)
        long, mouths, high = got["id000"][0]
        self.assertAlmostEqual(long, 24.0, delta=0.2)
        self.assertEqual((mouths, round(high, 2)), ((True, True), 3.6))     # (4.1 m, half a metre of roof)

    def test_a_high_lid_raises_no_mound_over_a_short_tunnel_in_shallow_ground(self):
        """The street over the last metres leaves 7 m, the tunnel's own ground 4.2 m: the tube is as low as that ground needs
        (at the lid's height it stood 2.9 m out of it), whichever way the tunnel is drawn."""
        line = [(-12, 0), (-10, 0), (10, 0), (12, 0)]
        ground = lambda x: 30.0 + 4.2 * (np.abs(x) < 11.2)      # noqa: E731
        for ln, long in ((line, 24.0), (line[::-1], 22.0)):     # (the last spacing before an end without a lid is open)
            got = self._lidded([ln], ground, lambda _k, x: x > 11.0, 7.0)["id000"]
            self.assertEqual([(m, h) for _l, m, h in got], [((True, True), roads.TUNNEL_LOW_H)], got)
            self.assertAlmostEqual(got[0][0], long, delta=0.2)

    def test_a_bank_at_its_far_mouth_does_not_lower_a_short_tunnel(self):
        """The ground slopes up over the first 6 m of a tunnel that has 7.5 m of it further in, its last metres under a street
        7 m up: as high as that street and the ground inside leave room for, not 3.6 m all along for the bank."""
        ground = lambda x: 30.0 + np.where(np.abs(x) < 15.2, np.clip(2.0 + 5.5 * (x + 16.0) / 6.0, 2.0, 7.5), 0.0)      # noqa: E731
        got = self._lidded([[(x, 0) for x in range(-16, 17, 2)]], ground, lambda _k, x: x > 15.5, 7.0)["id000"]
        self.assertEqual(len(got), 1, got)
        self.assertGreater(got[0][2], 6.0, got)

    def test_a_short_lid_at_a_joint_inside_the_hill_opens_nothing(self):
        """Two tunnels that go on in each other: the second one's first metres under a lid. There is no portal there, so
        nothing is opened (it stood open in the hill, its ground uncut)."""
        def hill(dip):
            return lambda x: 30.0 + 12.0 * (np.abs(x) < 249.0) - dip * ((x > -0.5) & (x < 2.5))
        lines = [[(-250, 0), (0, 0)], [(0, 0), (2, 0), (250, 0)]]
        seen = []

        def at(k, x):
            on = (k == "id001") & (x < 2.5)
            seen.append(int(on.sum()))
            return on
        plain = self._lidded(lines, hill(0.0), lambda _k, x: x > 1e9)["id001"]
        got = self._lidded(lines, hill(12.0), at)["id001"]      # (a dip down to the road: open there without the lid)
        self.assertGreater(max(seen), 1)
        self.assertAlmostEqual(sum(v[0] for v in got), sum(v[0] for v in plain), delta=0.1, msg=got)     # (covered all along)
        self.assertEqual((got[0][1][0], got[-1][1][1]), (False, True), got)      # (its one mouth is the far one)

    def test_a_short_lid_at_a_joint_with_an_open_part_keeps_the_mouth(self):
        """The first tunnel lies open up to the joint, the second one's first 2 m under a lid: it has its mouth there as
        without the lid (a wall 4.2 m high stood across the lanes), a short low one too."""
        for far, roof in ((250, 12.0), (24, 5.2)):
            lines = [[(-60, 0), (0, 0)], [(0, 0), (2, 0), (far - 2, 0), (far, 0)]]
            ground = lambda x: 30.0 + roof * ((x > 2.5) & (x < far - 1.0))      # noqa: E731, B023
            seen = []

            def at(k, x):
                on = (k == "id001") & (x < 2.5)
                seen.append(int(on.sum()))      # noqa: B023
                return on
            plain = self._lidded(lines, ground, lambda _k, x: x > 1e9)
            got = self._lidded(lines, ground, at)
            self.assertGreater(max(seen), 1)
            self.assertEqual(got, plain)
            self.assertTrue(got["id001"][0][1][0], got)


class PortalsUnderALid(unittest.TestCase):
    """A tunnel whose mapped end lies under its lid in the elevation, at joints and under crossing streets (Perth's
    Northbridge Tunnel, Brisbane's Inner City Bypass, New York's Hugh L. Carey Tunnel: open trenches on dev)."""

    def _xy(self, ring):
        from test_roads import LAT, LON, M_LAT, M_LON
        r = np.asarray(ring, float)
        return np.c_[(r[:, 0] - LON) * M_LON, (r[:, 1] - LAT) * M_LAT]

    def test_the_last_metres_before_a_long_tunnel_stay_where_a_carriageway_joins(self):
        from test_roads import features
        # two carriageways, 8 m of tunnel at the end of each, meet at the long tunnel's start
        f = features([[(300, 60), (0, 0)], [(300, 20), (0, 0)], [(0, 0), (-900, 0)]], ["motorway"] * 3,
                     flags=[(0, "is_tunnel", 0.974, 1.0), (1, "is_tunnel", 0.988, 1.0), (2, "is_tunnel", 0.0, 1.0)])
        for i in (0, 1):
            self.assertEqual([k for _a, _b, k in roads.level_ranges(f, i)], ["tunnel"], i)
        # (a service tunnel that ends in the lanes, in no tunnel with them, is still none)
        f = features([[(300, 60), (0, 0)], [(300, 9), (-300, -3)], [(0, 0), (-900, 0)]], ["motorway"] * 3,
                     flags=[(0, "is_tunnel", 0.974, 1.0)])
        self.assertEqual(roads.level_ranges(f, 0), [])

    def test_a_road_ends_where_its_tunnel_is_carried_on_to(self):
        from test_roads import features
        # an underpass of 60 m mapped to the middle of the street over its east end
        f = features([[(-200, 0), (200, 0)], [(30, -80), (30, 80)]], ["motorway", "primary"],
                     flags=[(0, "is_tunnel", 0.425, 0.575)])
        tube = self._xy(roads.tunnel_parts(f, 0)[0])
        self.assertGreater(tube[-1, 0], 34.0, "past the street")
        starts = sorted(float(self._xy(r)[:, 0].min()) for r in roads.ground_parts(f, 0))
        self.assertAlmostEqual(starts[-1], tube[-1, 0], delta=0.1, msg="the road goes on from the tunnel's end")

    def test_two_tunnel_parts_still_meet_under_a_street(self):
        from test_roads import features
        lines = [[(-60, 0), (0, 0)], [(0, 0), (60, 0)], [(3, -80), (3, 80)]]
        f = features(lines, ["motorway", "motorway", "primary"],
                     flags=[(0, "is_tunnel", 0.0, 1.0), (1, "is_tunnel", 0.0, 1.0)])
        a, b = (self._xy(roads.tunnel_parts(f, i)[0]) for i in (0, 1))
        self.assertAlmostEqual(a[-1, 0], 0.0, places=2)
        self.assertAlmostEqual(b[0, 0], 0.0, places=2)

    def test_a_road_with_a_bridge_elsewhere_keeps_its_moved_portals(self):
        # (the bridges' own rule read the road's tunnels as mapped: I-895 has a bridge 1 km from the Harbor Tunnel)
        from test_roads import features
        lines = [[(0, 0), (2000, 0)], [(601, -50), (601, 50)], [(1800, -50), (1800, 50)]]
        flags = [(0, "is_tunnel", 0.1, 0.3), (0, "is_bridge", 0.88, 0.92)]
        want = None
        for n in (1, 2):
            f = features(lines, ["motorway", "residential", "residential"], flags=flags[:n])
            got = roads.level_ranges(f, 0)
            self.assertEqual([r[2] for r in got], ["tunnel", "bridge"][:n])
            self.assertGreater(got[0][1] * 2000, 601.0)
            want = want or got[0]
            np.testing.assert_allclose(got[0][:2], want[:2])

    def test_a_lid_before_a_longer_tunnel_is_no_underpass(self):
        # (Baltimore's I-895: 49 m under a service road, 28 m before the Harbor Tunnel's lid)
        import gradesep
        import mapgeom
        from test_roads import features

        def kinds(*tunnels):
            f = features([[(0, 0), (1000, 0)]], ["motorway"], flags=[(0, "is_tunnel", a / 1000, b / 1000) for a, b in tunnels])
            cuts = [0.0, *(v / 1000 for t in tunnels for v in t), 1.0]          # (each piece and each gap a way of its own)
            f.rules["src_ways"] = mapgeom.rule_table([(0, f"w{n}@1", list(w)) for n, w in enumerate(zip(cuts, cuts[1:]))])
            return [int(k) for k in gradesep._layer_rows(f)[3]]
        self.assertEqual(kinds((100, 149)), [0, 3, 0], "an underpass")
        self.assertEqual(kinds((100, 149), (183, 300)), [0, 4, 0, 3, 0])
        self.assertEqual(kinds((183, 300), (330, 379)), [0, 3, 0, 4, 0])
        self.assertEqual(kinds((100, 149), (200, 300)).count(3), 2, "too far from it")
        self.assertEqual(kinds((100, 149), (170, 215)).count(3), 2, "two underpasses, one per carriageway")

    def test_a_portal_in_another_cell_is_moved_as_there(self):
        # (I-895's home cell is 3 km from the Harbor Tunnel's north mouths, and Keith Avenue, over them, is not in it)
        import mapcells
        from test_roads import LAT, LON, M_LON, features
        near = mapcells.cell_of(LAT, LON)
        edge = (near.bounds()[2] - LON) * M_LON                     # (the cell's east side)
        far = mapcells.cell_of(LAT, LON + (edge + 300.0) / M_LON)
        line = [(edge - 100.0, 0.0), (edge + 500.0, 0.0)]
        street = [(edge + 396.0, -50.0), (edge + 396.0, 50.0)]       # 4 m before the tunnel's end
        flags = [(0, "is_tunnel", 0.3, 5.0 / 6.0)]
        home = features([line], ["motorway"], ids=["m"], flags=flags)
        away = features([line, street], ["motorway", "primary"], ids=["m", "t"], flags=flags)
        for f, cell, other in ((home, near, away), (away, far, home)):
            f.__dict__["_bnge_cell"] = (str(cell), "x")
            f.__dict__["_bnge_neighbours"] = lambda other=other: [other]
        self.assertNotEqual(near, far)
        width = roads.road_specs(away)[1].width
        (a, b, kind), = roads.level_ranges(home, 0)
        self.assertEqual(kind, "tunnel")
        self.assertAlmostEqual(b * 600, 496 + width / 2 + roads.TUNNEL_PORTAL_CLEAR_M, delta=0.1)
        np.testing.assert_allclose(roads.level_ranges(away, 0)[0][:2], (a, b), atol=1e-9)
        alone = features([line], ["motorway"], ids=["m"], flags=flags)
        self.assertAlmostEqual(roads.level_ranges(alone, 0)[0][1], 5.0 / 6.0)

    def test_two_carriageways_out_of_one_mouth_are_open_together(self):
        # (Perth's Graham Farmer Freeway: 1.6 m of ground over one's last metres, 1.3 m over the other's)
        x = np.arange(0.0, 61.0, 4.0)

        def part(y, over, back=False, mouth=20.0):
            xy = np.c_[x, np.full(len(x), float(y))]
            ground, kinds = np.where(x >= mouth, 9.0, over), np.where(x >= mouth, 2, 0)
            row = (ground, None, [False, False], np.zeros(len(x)), kinds, False)
            spec = Spec(14.0, "paved", False, "motorway")
            return (row, (spec, xy)) if not back else (tuple(
                v[::-1] if isinstance(v, np.ndarray) else v for v in row), (spec, xy[::-1]))
        both = lambda a, b: roads.TunnelProfiles._open_beside({"a": a[0], "b": b[0]}, {"a": a[1], "b": b[1]})  # noqa: E731,E501
        for back in (False, True):
            self.assertEqual(both(part(0, 1.6, back), part(10, 1.3)), {"a": [-1.0, 20.0] if back else [20.0, -1.0]})
        self.assertEqual(both(part(0, 1.6), part(10, 1.6)), {}, "both roofed")
        self.assertEqual(both(part(0, 1.6), part(40, 1.3)), {}, "a mouth of its own")
        self.assertEqual(both(part(0, 1.6, mouth=24.0), part(10, 1.3, mouth=4.0)), {"a": [4.0, -1.0]}, "as far as beside")
        # (Porte Maillot: 120 m under a street are no last metres)
        self.assertEqual(both(part(0, 1.6, mouth=48.0), part(10, 1.3, mouth=4.0)), {})

    def test_an_undersea_tunnel_is_roofed_on_land_where_a_low_box_fits(self):
        # (the Holland Tunnel's ramp: 45 m under two streets and a railway 5 to 6 m over it, an open trench)
        import fast
        s = np.arange(0.0, 201.0, 5.0)
        cover = np.interp(s, [0.0, 60.0, 110.0, 200.0], [0.0, 5.2, 5.8, 20.0])
        got = np.asarray(fast._ef.tunnel_underwater_land_kinds(
            s, cover, float(roads.TUNNEL_COVER - .02), float(roads.LAND_BOX_M), float(roads.SECTION_MIN_M)))
        self.assertTrue((got[cover >= roads.LAND_BOX_M] > 0).all())
        self.assertFalse(got[cover < 3.0].any())
        self.assertLess(roads.LAND_BOX_M, roads.BURY_OPEN_M)

    def _cut(self, cls, ahead):
        z = np.array([10.0])
        roads.TunnelProfiles._mouth_cuts(
            z, np.zeros((1, 2)), [(0, np.array([1.0, 0.0]), Spec(14.0, "paved", False, cls))],
            {("m", "g"): [np.array([[0.0, 0.0], [400.0, 0.0]])]}, lambda xy: ahead(np.asarray(xy)[:, 0]))
        return float(z[0])

    def test_a_network_is_solved_from_the_cut_before_its_portal(self):
        lid = lambda x: np.interp(x, [0.0, 10.0, 400.0], [10.0, 4.0, 6.0])      # noqa: E731
        self.assertLess(self._cut("motorway", lid), 5.0, "the lid's edge smeared over the last 10 m")
        self.assertEqual(self._cut("motorway", lambda x: 10.0 - 0.03 * x), 10.0, "a road that really climbs to it")
        self.assertEqual(self._cut("residential", lid), 10.0, "a street may be that steep")

    def test_a_short_piece_before_a_joint_is_covered(self):
        s = np.arange(0.0, 7.6, 1.5)
        g = np.array([4.5, 6.0, 9.0, 9.8, 10.2, 4.1])
        cover = np.r_[g[:-1], 10.3]
        kinds = roads.tunnel_sections(s, np.r_[4.1, g[1:]], cover_g=cover)[1]
        self.assertTrue((kinds > 0).all(), kinds)
        low = np.array([4.5, 5.0, 5.2, 5.4, 9.8, 10.3])
        self.assertFalse((roads.tunnel_sections(s, np.r_[4.1, low[1:-1], 4.1], cover_g=low)[1] > 0).any())


class SplitRanges(unittest.TestCase):
    """roads.tag_level_ranges joins a segment's tunnel ranges only where one source way runs on
    through the gap (2026-11-08, Potaarde under the R0 at Strombeek-Bever: three underpasses of a track, 24 m and 8 m
    of open track between them, merged into one 157 m tunnel and graded as an open cut through the R0's lanes)."""

    def feats(self, src_ways, tunnels=((0.0, 0.15), (0.25, 0.5), (0.55, 0.8))):
        from test_roads import features, rules
        # 200 m east-west; by default tunnel ranges 0-0.15, 0.25-0.5 and 0.55-0.8 (gaps of 20 m and 10 m)
        f = features([[(-100, 0), (100, 0)]], ["track"], flags=[(0, "is_tunnel", a, b) for a, b in tunnels])
        if src_ways is not None:
            f.rules["src_ways"] = rules([(0, v, a, b) for v, a, b in src_ways])
        return f

    def ranges(self, f):
        return [(round(a, 3), round(b, 3), k) for a, b, k in roads.tag_level_ranges(f, 0)]

    def test_gaps_that_are_ways_of_their_own_stay_open(self):
        f = self.feats([("w1@9", 0.0, 0.15), ("w2@8", 0.15, 0.25), ("w3@9", 0.25, 0.5), ("w4@8", 0.5, 0.55),
                        ("w5@10", 0.55, 0.8), ("w6@10", 0.8, 1.0)])
        self.assertEqual(self.ranges(f), [(0.0, 0.15, "tunnel"), (0.25, 0.5, "tunnel"), (0.55, 0.8, "tunnel")])

    def test_a_split_inside_one_way_is_one_tunnel(self):
        # (the Fort McHenry Tunnel: one OSM way per bore, its Overture range split inside it)
        f = self.feats([("w7@3", 0.0, 0.05), ("w8@12", 0.05, 0.9), ("w9@3", 0.9, 1.0)])
        self.assertEqual(self.ranges(f), [(0.0, 0.8, "tunnel")])

    def test_only_the_gap_inside_a_way_is_joined(self):
        f = self.feats([("w1@1", 0.0, 0.15), ("w2@1", 0.15, 0.25), ("w3@1", 0.25, 0.9), ("w4@1", 0.9, 1.0)])
        self.assertEqual(self.ranges(f), [(0.0, 0.15, "tunnel"), (0.25, 0.8, "tunnel")])

    def test_a_segment_of_one_way_joins_all_its_gaps(self):
        self.assertEqual(self.ranges(self.feats(None)), [(0.0, 0.8, "tunnel")])

    def test_a_long_gap_inside_one_way_is_joined_too(self):
        f = self.feats([("w7@3", 0.0, 0.05), ("w8@12", 0.05, 0.6), ("w9@3", 0.6, 1.0)], tunnels=((0.0, 0.1), (0.3, 0.5)))
        self.assertEqual(self.ranges(f), [(0.0, 0.5, "tunnel")])         # (40 m: the way's tag covers it all)


class ChainPins(unittest.TestCase):
    """A tunnel mapped as several parts: its joints inside the hill at the floor of the whole tunnel, not at the
    ground over them (GitHub #1160 #1161; Tromsø's roundabouts inside the mountain)."""

    def _profiles(self):
        import geodesy
        fr = geodesy.EnuFrame(46.6, 8.6)
        t = roads.TunnelProfiles(fr, lambda key: None, None)

        def raw(la, lo):
            e, n, _ = fr.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return hill(np.c_[np.asarray(e), np.asarray(n)])
        t.raw = raw
        return t

    def test_a_split_tunnel_s_joint_is_at_its_floor(self):
        t = self._profiles()
        trunk = Spec(8.0, "paved", False, "trunk")
        a, b = line(0.0, 400.0), line(400.0, 1000.0)
        pool = {("A", 0): (trunk, a, 8.6, -1.0, len(a), ""), ("B", 0): (trunk, b, 8.6, -1.0, len(b), "")}
        ground = {("R1", "g"): [line(-60.0, 0.0)], ("R2", "g"): [line(1000.0, 1060.0)]}
        pins = t._chain_pins(sorted(pool), pool, ground)
        za = pins[("A", 0)]
        self.assertTrue(np.isnan(za[0]), "a portal keeps its own ground")
        # the hull through the portals (100 m and 110 m): 104 m at 400 m (the frame's z, curvature aside)
        self.assertAlmostEqual(za[1], 104.0, delta=0.1)
        self.assertAlmostEqual(pins[("B", 0)][0], za[1], places=6)
        self.assertTrue(np.isnan(pins[("B", 0)][1]))
        h0, h1 = t.part_pins(("A", 0), None)
        self.assertTrue(np.isnan(h0))
        self.assertAlmostEqual(h1, 104.0, delta=0.1)
        with mock.patch.object(roads, "CHAIN_PINS", False):
            self.assertEqual(t._chain_pins(sorted(pool), pool, ground), {})

    def test_a_branch_meets_the_middle_of_a_tunnel_at_its_floor(self):
        # (the side exit of the gallery above Goeschenen, GitHub #1461: no part of the tunnel ends where it leaves)
        t = self._profiles()
        t.ends = t.raw
        trunk, side = Spec(8.0, "paved", False, "trunk"), Spec(4.0, "paved", False, "service")
        a = line(0.0, 1000.0)
        y = np.arange(0.0, 300.1, 4.0)
        b = np.c_[np.full(len(y), 400.0), y]            # (from the tunnel's middle to a closed end in the hill)
        c = np.c_[np.full(len(y), 600.0), -y]           # (and one on to a road outside)
        pool = {("A", 0): (trunk, a, 8.6, -1.0, len(a), ""), ("B", 0): (side, b, 4.0, -1.0, len(b), ""),
                ("C", 0): (side, c, 4.0, -1.0, len(c), "")}
        ground = {("R1", "g"): [line(-60.0, 0.0)], ("R2", "g"): [line(1000.0, 1060.0)],
                  ("R3", "g"): [np.c_[np.full(16, 600.0), np.linspace(-300.0, -360.0, 16)]]}
        pins = t._chain_pins(sorted(pool), pool, ground)
        self.assertTrue(np.isnan(pins[("A", 0)]).all(), "the tunnel itself keeps its portals")
        self.assertAlmostEqual(pins[("B", 0)][0], 104.0, delta=0.1)
        self.assertAlmostEqual(pins[("C", 0)][0], 106.0, delta=0.1)
        self.assertTrue(np.isnan(pins[("C", 0)][1]), "a portal keeps its own ground")
        nk, _, crossing = t._chain_edges(pool, ground)
        self.assertEqual({k for k in crossing if crossing[k]}, set(pool), "solved as one network")

    def test_a_roundabout_the_map_leaves_loose_belongs_to_its_tunnels(self):
        # (Tromso's upper roundabout: its four arms end 2 m short of its ring, which had no portal and no joint with
        # them: laid on the top of the mountain, 55 m over its tunnels)
        t = self._profiles()
        t.ends = t.raw
        trunk = Spec(8.0, "paved", False, "trunk")
        a = np.linspace(0.0, np.pi, 13)
        ring = [np.c_[500.0 + 14.0 * np.cos(q), 14.0 * np.sin(q)] for q in (np.pi + a, a)]     # (486 ... 514 and back)
        for gap, joined in ((2.0, True), (6.0, False)):
            pool = {(k, 0): (trunk, xy, 8.6, -1.0, len(xy), "") for k, xy in (
                ("W", line(0.0, 486.0 - gap)), ("N", ring[0]), ("S", ring[1]), ("E", line(514.0 + gap, 1000.0)))}
            ground = {("R1", "g"): [line(-60.0, 0.0)], ("R2", "g"): [line(1000.0, 1060.0)]}
            crossing = t._chain_edges(pool, ground)[2]
            self.assertEqual(bool(crossing.get(("W", 0), set()) & {("N", 0), ("S", 0)}), joined, "solved together")
            if joined:
                pins = t._chain_pins(sorted(pool), pool, ground)
                self.assertTrue(np.isnan([pins[("W", 0)][0], pins[("E", 0)][1]]).all(), "the portals' own ground")
                for z in (*pins[("N", 0)], *pins[("S", 0)], pins[("W", 0)][1], pins[("E", 0)][0]):
                    self.assertAlmostEqual(z, 105.0, delta=0.3)
        # (a loose end by a joint at a portal, a road outside going on from it: two portals)
        pool = {("A", 0): (trunk, line(0.0, 500.0), 8.6, -1.0, 0, ""), ("B", 0): (trunk, line(500.0, 1000.0), 8.6, -1.0, 0, ""),
                ("C", 0): (trunk, line(500.0, 900.0) + [0.0, 2.0], 8.6, -1.0, 0, "")}
        ground = {("R1", "g"): [line(-60.0, 0.0)], ("R2", "g"): [line(1000.0, 1060.0)],
                  ("R3", "g"): [line(900.0, 960.0) + [0.0, 2.0]], ("R4", "g"): [line(440.0, 500.0) + [0.0, 2.0]]}
        self.assertTrue(np.isnan(t._chain_pins(sorted(pool), pool, ground)[("C", 0)][0]))

    def test_a_branch_too_short_for_its_drop_is_not_joined(self):
        # (Tromso: a service tunnel 37 m long, its portal 27 m over the tunnel it ends on, was a 74 % ramp down to it)
        t = self._profiles()
        t.ends = t.raw
        trunk, side = Spec(8.0, "paved", False, "trunk"), Spec(4.0, "paved", False, "service")
        a = line(0.0, 1000.0)
        for length, joined in ((40.0, False), (400.0, True)):
            y = np.arange(0.0, length + 0.1, 4.0)
            b = np.c_[np.full(len(y), 500.0), y]
            pool = {("A", 0): (trunk, a, 8.6, -1.0, len(a), ""), ("B", 0): (side, b, 4.0, -1.0, len(b), "")}
            ground = {("R1", "g"): [line(-60.0, 0.0)], ("R2", "g"): [line(1000.0, 1060.0)],
                      ("R3", "g"): [np.c_[np.full(16, 500.0), np.linspace(length, length + 60.0, 16)]]}
            end = t._chain_pins(sorted(pool), pool, ground)[("B", 0)][0]
            self.assertEqual(bool(np.isfinite(end)), joined, (length, end))
        # (off a branch that itself comes down to the tunnel: it stood high when the short one was joined to it)
        y = np.arange(0.0, 400.1, 4.0)
        d = np.c_[np.full(len(y), 500.0), y]
        for x1, joined in ((540.0, False), (900.0, True)):
            b = line(500.0, x1) + [0.0, 200.0]
            pool = {("A", 0): (trunk, a, 8.6, -1.0, len(a), ""), ("B", 0): (side, b, 4.0, -1.0, len(b), ""),
                    ("D", 0): (side, d, 4.0, -1.0, len(d), "")}
            ground = {("R1", "g"): [line(-60.0, 0.0)], ("R2", "g"): [line(1000.0, 1060.0)],
                      ("R3", "g"): [line(x1, x1 + 60.0) + [0.0, 200.0]],
                      ("R4", "g"): [np.c_[np.full(16, 500.0), np.linspace(400.0, 460.0, 16)]]}
            pins = t._chain_pins(sorted(pool), pool, ground)
            self.assertAlmostEqual(pins[("D", 0)][0], 105.0, delta=0.1)
            self.assertEqual(bool(np.isfinite(pins[("B", 0)][0])), joined, (x1, pins))

    def test_a_long_tunnel_s_cut_copies_are_one_line(self):
        # (the Gotthard road tunnel: each map cell's copy ends six cells out, GitHub #1649)
        t = self._profiles()
        trunk = Spec(8.0, "paved", False, "trunk")
        part = lambda a, b: (trunk, line(a, b), 8.6, -1.0, 2, "")       # noqa: E731
        copies = {"14/1/1": part(0.0, 11200.0), "14/1/2": part(3000.0, 16800.0), "14/1/3": part(5600.0, 17200.0)}
        t._cell_entries = lambda key: ([(("A", 0), copies[str(key)])], [])
        one = {("A", 0): copies["14/1/1"]}
        self.assertTrue(t._canon_pool(one, sorted(copies)))
        many, _ = t._merged_pool(sorted(copies))
        for pool in (one, many):
            xy = pool[("A", 0)][1]
            self.assertAlmostEqual(xy[0][0], 0.0)
            self.assertAlmostEqual(xy[-1][0], 17200.0)
            step = np.diff(xy[:, 0])
            self.assertTrue(((step > 1.0) & (step < 8.0)).all())
        self.assertFalse(t._canon_pool(one, sorted(copies)), "settled")
        self.assertIs(t._whole(copies["14/1/2"], [copies["14/1/2"][1]]), copies["14/1/2"])

    def test_a_part_alone_keeps_its_ends(self):
        t = self._profiles()
        trunk = Spec(8.0, "paved", False, "trunk")
        a = line(0.0, 1000.0)
        pool = {("A", 0): (trunk, a, 8.6, -1.0, len(a), "")}
        self.assertEqual(t._chain_pins([("A", 0)], pool, {}), {})

    def test_sections_read_the_cover_on_the_real_ground_at_a_pinned_end(self):
        s = np.arange(0.0, 400.1, 4.0)
        g = hill(np.c_[s, np.zeros(len(s))])
        gp = g.copy()
        gp[-1] = 104.0              # (the joint's floor)
        floor, kinds = roads.tunnel_sections(s, gp, cover_g=g)
        self.assertAlmostEqual(floor[-1], 104.0)
        self.assertEqual(int(kinds[-1]), 2, "deep in the hill at the joint: the tube goes on")


class BuriedStreets(unittest.TestCase):
    """GitHub #1656 (Bucharest's Obor underpass): a road mapped as a tunnel under a level crossroads, too short to be
    roofed on the burial's ramps, was dug 5 m deep and roofed nowhere: an open pit across the streets over it."""

    @staticmethod
    def _solve(half, streets, cls="residential"):
        from test_roads import features, FRAME
        lines = [[(-half - 200, 0), (half + 200, 0)]] + [[(x, -150), (x, 150)] for x in streets]
        a = 200.0 / (2 * half + 400)
        f = features(lines, ["primary"] + [cls] * len(streets), flags=[(0, "is_tunnel", a, 1.0 - a)])
        tp = roads.TunnelProfiles(FRAME, lambda key: f, lambda la, lo: np.full(np.shape(la), 20.0))
        box = (-half - 50, -50, half + 50, 50)
        rows = [(np.asarray(xy)[:, 0], np.asarray(z), True) for _f, _s, xy, z, _l in tp.open_parts([f], box)]
        rows += [(np.asarray(xy)[:, 0], np.asarray(z), False) for _f, _s, xy, z, _l in tp.parts([f], box)]
        assert rows
        return rows

    def _at(self, rows, x):
        """(m of ground over the floor, is it open there) at x."""
        got = []
        for xs, z, is_open in rows:
            if xs.min() - 1e-6 <= x <= xs.max() + 1e-6:
                o = np.argsort(xs)
                got.append((20.0 - float(np.interp(x, xs[o], z[o])), is_open))
        self.assertTrue(got, x)
        return got[0]

    def test_a_short_one_under_a_crossroads_is_no_pit(self):
        rows = self._solve(85.0, [-24.0, 24.0])
        for x in (-24.0, 24.0):
            deep, is_open = self._at(rows, x)
            self.assertTrue(not is_open or deep < 1.0, (x, deep, is_open))

    def test_a_long_one_goes_under_the_streets_it_can(self):
        rows = self._solve(400.0, [-370.0, 0.0])
        deep, is_open = self._at(rows, 0.0)
        self.assertTrue(deep >= roads.BURY_OPEN_M - 0.01 and not is_open, (deep, is_open))
        deep, is_open = self._at(rows, -370.0)      # (30 m in: no ramp gets under it, the road crosses it at the ground)
        self.assertTrue(deep < 1.0, deep)

    def test_a_service_way_over_it_holds_nothing(self):
        deep, _open = self._at(self._solve(400.0, [-340.0], "service"), -340.0)
        self.assertGreater(deep, 2.0)


class LevelBores(unittest.TestCase):
    """Two carriageways side by side in one tube lie at one height (TunnelProfiles._level_bores):
    each bore's floor followed its own portals, so the Milchbucktunnel's two one-way roads lay up to 2.8 m apart in the
    one tube they share (GitHub #1535)."""

    def floors(self, surface, drop, apart=9.0, cls="trunk"):
        import geodesy
        import roadsys
        t = roads.TunnelProfiles(geodesy.EnuFrame(46.6, 8.6), lambda key: None, None)
        gfn = lambda xy: hill(xy) - np.where(np.asarray(xy)[:, 1] > apart / 2, drop, 0.0)       # noqa: E731
        t._ends_ground = gfn
        spec = Spec(8.0, "paved", False, cls)
        a, b = line(0.0, 1000.0), line(0.0, 1000.0, y=apart)
        pool = {("A", 0): (spec, a, 8.6, -1.0, len(a), ""), ("B", 0): (spec, b, 8.6, -1.0, len(b), "")}
        laid = {k: t._dry_floor(k, pool, {}, gfn, {}) for k in pool}
        if surface:
            t._level_bores(laid, pool)
        return laid[("A", 0)][3], laid[("B", 0)][3]

    def test_no_roof_over_a_joint_in_a_level_roads_lane(self):
        """The 3rd Street Tunnel's south end, Washington: 36 m before its fork lie under high ground but open to a road beside
        them at their level, whose lane leaves theirs. Covered from the joint, a wall 6 m high stood in it."""
        import geodesy
        x = np.arange(0.0, 65.0, 2.0)
        xy = np.c_[x, np.zeros(len(x))]
        ground = np.where(x <= 4.0, 11.0, 6.5)
        def kinds(level, off=7.0):
            t = roads.TunnelProfiles(geodesy.EnuFrame(46.6, 8.6), lambda key: None, None)
            gfn = lambda q: np.interp(np.asarray(q)[:, 0], x, ground)       # noqa: E731
            t._ends_ground = t._raw_ground = gfn
            t._ground = lambda q: np.full(len(q), 6.0 + level)
            t._hw = {("R", "g"): 4.0}
            pool = {("A", 0): (Spec(8.0, "paved", False, "trunk"), xy, 8.6, -1.0, len(x), "")}
            beside = {("R", "g"): [np.array([[-20.0, off], [64.0, off]])]}
            return np.asarray(t._dry_floor(("A", 0), pool, beside, gfn, {("A", 0): (6.0, np.nan)})[4])
        self.assertTrue((kinds(0.0, off=30.0)[:3] > 0).all())
        self.assertTrue((kinds(0.0) == 0).all())
        self.assertTrue((kinds(5.0)[:3] > 0).all())         # (a street on the ground over it)
        self.assertTrue((kinds(-20.0)[:3] > 0).all())       # (a road far under it)
        # (only the joint that road runs beside loses its roof)
        t = roads.TunnelProfiles(geodesy.EnuFrame(46.6, 8.6), lambda key: None, None)
        t._ground, t._hw = (lambda q: np.full(len(q), 6.0)), {("R", "g"): 4.0}
        at = np.r_[True, True, np.zeros(len(x) - 5, bool), np.ones(3, bool)]
        got = t._level_beside(("A", 0), Spec(8.0, "paved", False, "trunk"), xy, np.full(len(x), 6.0),
                              {("R", "g"): [np.array([[-20.0, 7.0], [30.0, 7.0]])]}, at)
        self.assertEqual(np.flatnonzero(got).tolist(), [0, 1])

    def test_side_by_side_bores_share_the_lower_floor(self):
        a0, b0 = self.floors(False, 2.0)
        self.assertGreater(float(np.abs(a0 - b0)[35:-35].max()), 1.5)
        a, b = self.floors(True, 2.0)
        self.assertLess(float(np.abs(a - b)[35:-35].max()), 0.05)
        np.testing.assert_allclose(b, b0, atol=0.05)                    # (the lower one stays)
        self.assertAlmostEqual(a[0], a0[0], places=3)                   # (each portal at its own ground)
        self.assertAlmostEqual(a[-1], a0[-1], places=3)
        self.assertLess(float(np.abs(np.diff(a)).max()) / 4.0, 0.04)    # (no step where it comes down)

    def test_an_open_stretch_keeps_its_floor(self):
        # (Porte Maillot, GitHub #1083: the avenue over the open cutting stepped down 4 m more)
        import geodesy
        t = roads.TunnelProfiles(geodesy.EnuFrame(46.6, 8.6), lambda key: None, None)
        spec = Spec(8.0, "paved", False, "trunk")
        a, b = line(0.0, 1000.0), line(0.0, 1000.0, y=9.0)
        pool = {("A", 0): (spec, a), ("B", 0): (spec, b)}
        shut = np.ones(len(a), int)
        shut[:60] = 0                                   # (A's first 240 m lie open)
        laid = {("A", 0): [None, None, None, np.full(len(a), 100.0), shut, False],
                ("B", 0): [None, None, None, np.full(len(b), 98.0), np.ones(len(b), int), False]}
        t._level_bores(laid, pool)
        z = laid[("A", 0)][3]
        np.testing.assert_array_equal(z[:61], 100.0)
        self.assertAlmostEqual(z[150], 98.0, places=6)
        np.testing.assert_array_equal(laid[("B", 0)][3], 98.0)

    def test_two_levels_bores_apart_and_service_roads_stay_as_they_are(self):
        for case in ((5.0, 9.0), (2.0, 30.0), (2.0, 9.0, "service")):
            for z0, z in zip(self.floors(False, *case), self.floors(True, *case)):
                np.testing.assert_allclose(z, z0, atol=1e-9)


class CanonicalPool(unittest.TestCase):
    """One tunnel network, the same parts whichever cell asked for it (TunnelProfiles._resolve): two map cells hold
    copies of one part whose coordinates differ (each cell's tile quantises them: I-395's copies 0.33 m apart), and the
    copy a solve took was the asker's first cell's. Wacker Drive's network was asked from two cells by two threads and
    solved from different copies; whichever published first won: two builds' tunnel and road meshes differed
    (2026-11-25). Now the home copy (the cell the part starts in) whichever cell asked, not the first in key order."""

    def test_the_home_copy_from_either_cell(self):
        import geodesy
        import mapcells
        lat0, lon0 = 41.8856, -87.6368
        a = mapcells.cell_of(lat0, lon0)
        b = mapcells.CellKey(a.z, a.x - 1, a.y)          # (west of a: first in key order)
        edge = mapcells._lon_of(a.x, 2 ** a.z)            # (a's west edge)
        frame = geodesy.EnuFrame(lat0, edge)
        spec = Spec(7.0, "paved", False, "primary", False)
        base = line(20, -20, step=-4.0)                   # (from 20 m inside a across its west edge into b)
        self.assertEqual(str(mapcells.cell_of(lat0, edge + 0.0002)), str(a))
        copies = {str(a): base + 1e-6, str(b): base - 1e-6}

        def entries(key):
            if str(key) not in copies:      # (the cells round a loose end: nothing mapped)
                return [], []
            xy = copies[str(key)]
            return [((("f", 0)), (spec, xy, lon0, -1.0, len(xy), ""))], []

        got = []
        for first in (b, a):
            tp = roads.TunnelProfiles(frame, lambda key: None, lambda la, lo: np.zeros(np.shape(la)))
            tp._cell_entries = entries
            pool, ground, loaded = {}, {}, set()
            for ck in (first, a if first is b else b):  # (the asker's cell first, as _chain_solve loads its ends')
                loaded.add(str(ck))
                tp._load(ck, pool, ground)
            comp = tp._resolve(("f", 0), pool, ground, loaded)
            self.assertEqual(comp, [("f", 0)])
            got.append(np.asarray(pool[("f", 0)][1]))
        self.assertTrue(np.array_equal(got[0], got[1]), "the copy depended on the asker's cell")
        self.assertTrue(np.array_equal(got[0], copies[str(a)]), "not the home copy")


class CanonicalNetwork(unittest.TestCase):
    """(BNE_ROADSYS=surface, TUNNEL_CANON, earthfast 640) One tunnel network, the same cells, parts and keys whichever
    part and whichever cell's copy of it asks (TunnelProfiles._resolve_canon): a piece's copies in two cells key it
    apart (mapdata's copies have their own extents: the range's start is another fraction of each) and came into one
    network twice, and a network asked from another cell held other parts (I-395's motorway: 2, 6 or 16 parts by the
    asking cell, round 5, 2026-11-26)."""

    def test_every_start_gives_one_network(self):
        import fast
        import geodesy
        import mapcells
        if getattr(fast._ef, "VERSION", 0) < 640:
            self.skipTest("earthfast < 640")
        lat0, lon0 = 41.8856, -87.6368
        a = mapcells.cell_of(lat0, lon0)
        b = mapcells.CellKey(a.z, a.x - 1, a.y)          # (west of a)
        c = mapcells.CellKey(a.z, a.x + 1, a.y)          # (east of a)
        n = 2 ** a.z
        frame = geodesy.EnuFrame(lat0, mapcells._lon_of(a.x, n))     # (x 0: the b | a edge)
        e_ac = float(np.asarray(frame.geodetic_to_enu(np.array([lat0]), np.array([mapcells._lon_of(a.x + 1, n)]),
                                                      0.0)[0])[0])  # (the a | c edge, m east)
        spec = Spec(7.0, "paved", False, "primary", False)
        p = line(20, -40, step=-4.0)                      # piece P of road f: from 20 m inside a into b
        q = line(20, e_ac + 40.0)                         # piece Q of road g: on from P's end in a into c
        far = line(e_ac + 200.0, e_ac + 300.0, y=500.0)   # another road's tunnel in c, apart (not this network)

        def ent(k, xy):
            return (k, (spec, np.ascontiguousarray(xy, np.float64), lon0, -1.0, len(xy), ""))
        cells = {str(b): [ent(("f", 100), p + [0.0, 0.2])],                 # (each cell's copy, its own key)
                 str(a): [ent(("f", 116), p), ent(("g", 0), q)],
                 str(c): [ent(("g", 32), q[q[:, 0] > e_ac - 30.0] - [0.0, 0.25]), ent(("h", 0), far)]}

        def entries(key):
            return cells.get(str(key), []), []

        got = []
        for start, first in ((("f", 100), b), (("f", 116), a), (("g", 0), a), (("g", 32), c)):
            with mock.patch.object(roads, "TUNNEL_CANON", True):
                tp = roads.TunnelProfiles(frame, lambda key: None, lambda la, lo: np.zeros(np.shape(la)))
                tp._cell_entries = entries
                pool, ground, loaded = {}, {}, {str(first)}
                tp._load(first, pool, ground)
                comp = tp._resolve(start, pool, ground, loaded)
                self.assertIn(tp._canon_key(start), comp, start)
                got.append((comp, sorted(loaded), [np.asarray(pool[k][1]).tobytes() for k in comp]))
        for g in got[1:]:
            self.assertEqual(g, got[0], "the network depended on the asking part or cell")
        comp = got[0][0]
        self.assertEqual(len(comp), 2, "each piece once: P's two copies one part, Q's two one part")
        self.assertEqual(sorted(k[0] for k in comp), ["f", "g"])
        self.assertNotIn(("h", 0), comp)
        # (read with the store's lock held, as grading's _tunnel_sections does: its own lock, no deadlock)
        with tp.lock:
            self.assertEqual(tp._canon_key(("f", 100)), tp._canon_key(("f", 116)))


class SameTunnelFromEveryCell(unittest.TestCase):
    """A tunnel through the map cell in the middle, its ends in the cells beside, with standard roads too: the same network
    and floors whichever part, from whichever cell's copy, is asked for first (one planned from
    the north or from the south; GitHub #1457)."""

    def setUp(self):
        import mapcells
        from test_roads import FRAME, LAT, LON, M_LAT, M_LON
        self.mid = mapcells.cell_of(LAT, LON)
        n = 2 ** self.mid.z
        west, east = ((mapcells._lon_of(x, n) - LON) * M_LON for x in (self.mid.x, self.mid.x + 1))
        x = (west + east) / 2
        self.x, self.west, self.east, self.frame = x, west, east, FRAME
        self.line = [(v, 0.0) for v in (west - 400.0, west - 200.0, west + 100.0, x, east - 100.0, east + 200.0,
                                        east + 400.0)]

        def hill(la, lo):
            e, n_ = (np.asarray(lo) - LON) * M_LON, (np.asarray(la) - LAT) * M_LAT
            return 60.0 + 14.0 * np.sin((e + 0.7 * n_) / 150.0 + 1.0) + 9.0 * np.sin((e - 0.4 * n_) / 90.0)
        self.elev = hill

    def feats(self, line, branch):
        from test_roads import features
        a, b = line[0][0], line[-1][0]
        t0, t1 = self.line[1][0], self.line[-2][0]
        flags = [(0, "is_tunnel", (max(t0, a) - a) / (b - a), (min(t1, b) - a) / (b - a))]
        lines, classes, ids = [line], ["motorway"], ["main"]
        if branch:                      # (a branch from its middle: its end the main road's own point)
            lines.append([(self.x, 0.0), (self.x, 150.0), (self.x, 300.0), (self.x, 400.0)])
            classes.append("secondary")
            ids.append("branch")
            flags.append((1, "is_tunnel", 0.0, 0.75))
        return features(lines, classes, ids=ids, flags=flags)

    def answers(self, cut, branch):
        """{asked: {(its part's name, its line's and floor's bytes) by every order it was asked in}}; the middle cell's
        own copy of the road ends `cut` m inside the cell (negative: outside; None: whole)."""
        import itertools
        import mapcells
        whole, line = self.feats(self.line, False), self.line
        if cut is not None:
            line = [(self.west + cut, 0.0), (self.west + 150.0, 0.0), (self.x, 0.0), (self.east - 150.0, 0.0),
                    (self.east - cut, 0.0)]
        middle = self.feats(line, branch)
        cells = {str(mapcells.CellKey(self.mid.z, self.mid.x + d, self.mid.y)): middle if d == 0 else whole
                 for d in (-1, 0, 1)}
        ask = [(whole, 0, "west"), (middle, 0, "middle")] + ([(middle, 1, "branch")] if branch else [])
        out = {}
        for order in itertools.permutations(ask):
            tp = roads.TunnelProfiles(self.frame, lambda key: cells.get(str(key)), self.elev)
            for f, i, name in order:
                key = (str(f.ids[i]), roads._keyed(tp.keys_of, tp.parts_of, f, i)[0][0])
                got = roads.BridgeProfiles.parts_todo(tp, [(key, f, i)])
                self.assertEqual(len(got), 1, name)
                out.setdefault(name, set()).add((got[0][0], np.asarray(got[0][2]).tobytes(), np.asarray(got[0][3]).tobytes()))
        return out

    def test_every_order(self):
        for cut in (None, 60.0, -60.0):
            for branch in (False, True):
                with self.subTest(cut=cut, branch=branch):
                    got = self.answers(cut, branch)
                    for name, seen in got.items():
                        self.assertEqual(len(seen), 1, f"{name}: by the order the cells were planned in")
                    self.assertEqual(got["west"], got["middle"], "one tunnel, one floor")

    def test_past_the_limit_of_cells(self):
        with mock.patch.object(roads, "TUNNEL_CANON_CELLS", 2):     # (three cells: read in part, still there from each)
            for name, seen in self.answers(None, True).items():
                self.assertTrue(all(z for _k, _xy, z in seen), name)

    def loose_end(self, neighbour):
        """The middle cell's cut copy asked for, the cells round it answering by neighbour(key): (its parts, complete?)."""
        import revisit
        only = self.feats([(self.west + 60.0, 0.0), (self.x, 0.0), (self.east - 60.0, 0.0)], False)
        tp = roads.TunnelProfiles(self.frame, lambda key: only if str(key) == str(self.mid) else neighbour(key), self.elev)
        key = (str(only.ids[0]), roads._keyed(tp.keys_of, tp.parts_of, only, 0)[0][0])
        with revisit.scope() as read:
            got = roads.BridgeProfiles.parts_todo(tp, [(key, only, 0)])
        return got, read.complete

    def test_a_cell_beside_it_that_cannot_be_read(self):
        # (it stands as the cells at hand have it, and is planned again later: no tunnel that vanished for a neighbour's
        # failed download)
        def down(key):
            raise OSError("no answer")
        good, complete = self.loose_end(lambda key: None)
        self.assertTrue(complete)
        got, complete = self.loose_end(down)
        self.assertFalse(complete)
        self.assertEqual(len(got), 1)
        self.assertTrue(np.array_equal(got[0][3], good[0][3]))

    def test_whole_again_once_the_cells_answer(self):
        # (built cut while the cells beside were not at hand: solved again when due, one tunnel, nothing of the cut one
        # left; and a cell that does not answer is asked for once a solve, not at each end)
        import mapcells
        import revisit
        whole = self.feats(self.line, False)
        cut = self.feats([(self.west + 60.0, 0.0), (self.x, 0.0), (self.east - 60.0, 0.0)], False)
        cells = {str(mapcells.CellKey(self.mid.z, self.mid.x + d, self.mid.y)): cut if d == 0 else whole
                 for d in (-1, 0, 1)}
        down, asked = [True], []

        def cell(key):
            if down[0] and str(key) != str(self.mid):
                asked.append(str(key))
                raise OSError("no answer")
            return cells.get(str(key))

        def ask(tp):
            key = (str(cut.ids[0]), roads._keyed(tp.keys_of, tp.parts_of, cut, 0)[0][0])
            with revisit.scope() as read:
                got = tp.parts_todo([(key, cut, 0)]) + tp.parts_todo([(key, cut, 0)], open_=True)
            return {g[0]: (np.asarray(g[2]).tobytes(), np.asarray(g[3]).tobytes()) for g in got}, read.complete
        now = [1000.0]
        with mock.patch.object(roads.time, "monotonic", lambda: now[0]):
            tp = roads.TunnelProfiles(self.frame, cell, self.elev)
            first, complete = ask(tp)
            self.assertFalse(complete)
            self.assertEqual(len(asked), len(set(asked)))
            down[0] = False
            self.assertEqual(ask(tp), (first, False))       # (not due yet)
            now[0] += roads.TUNNEL_RETRY_S + 1.0
            again, complete = ask(tp)
        fresh = roads.TunnelProfiles(self.frame, cell, self.elev)
        self.assertEqual((again, complete), ask(fresh))
        self.assertTrue(complete)
        self.assertNotEqual(again, first)
        self.assertEqual(set(tp.done), set(fresh.done))
        for name in ("sections", "heights", "ups", "mouths", "caps", "open"):
            self.assertEqual(set(getattr(tp, name)), set(getattr(fresh, name)), name)

    def after_an_outage(self, no_answer, healing=None, first=0):
        """The middle cell's cut copy asked for while the cells beside give no_answer(), then, once they answer and its time has
        come, the whole road's copy (what a neighbour's plan asks) and the cut one, the first of them first: ([(floor,
        complete?)] of these two, those of a fresh store, that store); healing(store): just before."""
        import mapcells
        import revisit
        whole = self.feats(self.line, False)
        cut = self.feats([(self.west + 60.0, 0.0), (self.x, 0.0), (self.east - 60.0, 0.0)], False)
        cells = {str(mapcells.CellKey(self.mid.z, self.mid.x + d, self.mid.y)): cut if d == 0 else whole
                 for d in (-1, 0, 1)}
        down, now = [True], [1000.0]

        def ask(tp, f):
            key = (str(f.ids[0]), roads._keyed(tp.keys_of, tp.parts_of, f, 0)[0][0])
            with revisit.scope() as read:
                got = tp.parts_todo([(key, f, 0)]) + tp.parts_todo([(key, f, 0)], open_=True)
            return sorted((g[0], np.asarray(g[3]).tobytes()) for g in got), read.complete
        with mock.patch.object(roads.time, "monotonic", lambda: now[0]):
            tp = roads.TunnelProfiles(self.frame, lambda key: no_answer() if down[0] and str(key) != str(self.mid)
                                      else cells.get(str(key)), self.elev)
            self.assertFalse(ask(tp, cut)[1])
            down[0] = False
            now[0] += roads.TUNNEL_RETRY_S + 1.0
            if healing is not None:
                healing(tp)
            asks = (whole, cut)[first:] + (whole, cut)[:first]
            got = [ask(tp, f) for f in asks]
            fresh = roads.TunnelProfiles(self.frame, lambda key: cells.get(str(key)), self.elev)
            return got, [ask(fresh, f) for f in asks], tp

    def test_whole_again_whichever_copy_asks_first(self):
        # (asked by the neighbour's copy the short part's time was not looked at: the network solved whole beside it, and it
        # stayed short for good)
        got, fresh, tp = self.after_an_outage(self.fail_read)
        self.assertEqual(got, fresh)
        self.assertTrue(all(complete for _g, complete in got))
        self.assertFalse(tp.__dict__.get("profile_retry"))

    def test_a_cell_that_came_empty_for_want_of_its_data(self):
        # (no error, only the note that something was missing: solved again all the same)
        import revisit
        got, fresh, _tp = self.after_an_outage(lambda: revisit.fault(), first=1)
        self.assertEqual(got, fresh)
        self.assertTrue(all(complete for _g, complete in got))

    def test_let_go_by_another_thread_right_after_its_resolve(self):
        # (its copies' names go with it: the asked copy is still found by the name its own resolve gave it)
        def healing(tp):
            real = tp._resolve

            def resolve(*a, **kw):
                comp = real(*a, **kw)
                with tp.lock:
                    tp._let_go(set(comp))
                return comp
            tp._resolve = resolve
        got, _fresh, _tp = self.after_an_outage(self.fail_read, healing)
        self.assertTrue(all(g for g, _complete in got))

    def remembered(self, spoil):
        """The middle cell's cut copy asked for once more, from a store that knows the network's cells, after spoil(store,
        the part's key, state): (its parts' floors, those of a fresh store with the cells beside at hand)."""
        import mapcells
        whole = self.feats(self.line, False)
        cut = self.feats([(self.west + 60.0, 0.0), (self.x, 0.0), (self.east - 60.0, 0.0)], False)
        cells = {str(mapcells.CellKey(self.mid.z, self.mid.x + d, self.mid.y)): cut if d == 0 else whole
                 for d in (-1, 0, 1)}
        state = {"down": False}

        def cell(key):
            return self.fail_read() if state["down"] and str(key) != str(self.mid) else cells.get(str(key))
        key = (str(cut.ids[0]), roads._keyed(roads.TunnelProfiles.keys_of, roads.TunnelProfiles.parts_of, cut, 0)[0][0])

        def ask(tp):
            return [np.asarray(g[3]).tobytes() for g in roads.BridgeProfiles.parts_todo(tp, [(key, cut, 0)])]
        fresh = ask(roads.TunnelProfiles(self.frame, cell, self.elev))
        tp = roads.TunnelProfiles(self.frame, cell, self.elev)
        self.assertEqual(ask(tp), fresh)
        self.assertTrue(tp._net_cells)
        tp.done.clear()
        spoil(tp, key, state)
        return ask(tp), fresh

    def test_the_cells_of_another_piece_by_the_same_key(self):
        # (two cut pieces of a road can go by one key: the remembered cells are the piece's own by its ends)
        import mapcells
        far = frozenset({str(mapcells.CellKey(self.mid.z, self.mid.x + d, self.mid.y)) for d in range(-1, 9)})

        def spoil(tp, key, _state):
            for k in [*tp._net_cells, key]:
                tp._net_cells[k] = (far, np.array([[9e3, 0.0], [9.5e3, 0.0]]))
            tp._read = []
            real = tp._cell_entries
            tp._cell_entries = lambda c: (tp._read.append(str(c)), real(c))[1]
            self.addCleanup(lambda: self.assertNotIn(max(far, key=lambda c: int(c.split("/")[1])), tp._read))
        got, fresh = self.remembered(spoil)
        self.assertEqual(got, fresh)

    def test_a_remembered_cell_that_cannot_be_read_any_more(self):
        # (its entries let go, the read fails: built from the cells at hand, no failure of the asker's)
        def spoil(tp, _key, state):
            tp.cell_entries.clear()
            state["down"] = True
        got, _fresh = self.remembered(spoil)
        self.assertEqual(len(got), 1)

    def test_a_cell_down_for_long(self):
        # (asked every 5 s for 20 minutes: solved again ever more seldom, not each minute)
        down = lambda key: only if str(key) == str(self.mid) else self.fail_read()      # noqa: E731
        only = self.feats([(self.west + 60.0, 0.0), (self.x, 0.0), (self.east - 60.0, 0.0)], False)
        now = [0.0]
        with mock.patch.object(roads.time, "monotonic", lambda: now[0]):
            tp = roads.TunnelProfiles(self.frame, down, self.elev)
            key = (str(only.ids[0]), roads._keyed(tp.keys_of, tp.parts_of, only, 0)[0][0])
            with mock.patch.object(tp, "_solve", wraps=tp._solve) as solve:
                for _ in range(240):
                    self.assertTrue(tp.parts_todo([(key, only, 0)]) + tp.parts_todo([(key, only, 0)], open_=True))
                    now[0] += 5.0
        self.assertLessEqual(solve.call_count, 6)
        self.assertGreaterEqual(solve.call_count, 3)

    @staticmethod
    def fail_read():
        raise OSError("no answer")

    def test_an_end_where_a_street_only_passes(self):
        # (a street through the cut copy's end is no road going on from it: the cells beside are still read)
        import mapcells
        from test_roads import features
        whole = self.feats(self.line, False)
        line = [(self.west + 60.0, 0.0), (self.x, 0.0), (self.east - 60.0, 0.0)]
        streets = [[(x, -80.0), (x, 80.0)] for x in (line[0][0], line[-1][0])]
        middle = features([line] + streets, ["motorway", "residential", "residential"], ids=["main", "s1", "s2"],
                          flags=[(0, "is_tunnel", 0.0, 1.0)])
        cells = {str(mapcells.CellKey(self.mid.z, self.mid.x + d, self.mid.y)): middle if d == 0 else whole
                 for d in (-1, 0, 1)}
        got = []
        for f, i in ((middle, 0), (whole, 0)):
            tp = roads.TunnelProfiles(self.frame, lambda key: cells.get(str(key)), self.elev)
            key = (str(f.ids[i]), roads._keyed(tp.keys_of, tp.parts_of, f, i)[0][0])
            ((_k, _f, xy, z, *_),) = [(g[0], g[1], g[2], g[3]) for g in roads.BridgeProfiles.parts_todo(tp, [(key, f, i)])]
            got.append((np.asarray(xy).tobytes(), np.asarray(z).tobytes()))
        self.assertEqual(got[0], got[1])

    def test_a_short_copy_alone_is_only_that(self):
        # (no other cell carries it on: nothing is read for good, and it is still a tunnel)
        import mapcells
        only = self.feats([(self.west + 60.0, 0.0), (self.x, 0.0), (self.east - 60.0, 0.0)], False)
        read = []

        def cell(key):
            read.append(str(key))
            return only if str(key) == str(self.mid) else None
        tp = roads.TunnelProfiles(self.frame, cell, self.elev)
        key = (str(only.ids[0]), roads._keyed(tp.keys_of, tp.parts_of, only, 0)[0][0])
        self.assertEqual(len(roads.BridgeProfiles.parts_todo(tp, [(key, only, 0)])), 1)
        self.assertNotIn(str(mapcells.CellKey(self.mid.z, self.mid.x - 1, self.mid.y)), tp._tls.read)
        self.assertIn(str(mapcells.CellKey(self.mid.z, self.mid.x - 1, self.mid.y)), read)


class DryTunnelBesideAWetOne(unittest.TestCase):
    """An underwater tunnel that cannot be solved is left out alone: the dry tunnels that cross it, one network with it
    since both are read together, stay as they are without it."""

    def solved(self, wet_road, second=False, extra=(), sea_to=np.inf):
        import mapcells
        from test_roads import FRAME, LAT, LON, M_LAT, M_LON, features
        lines, ids = [[(-300.0, 0.0), (-150.0, 0.0), (0.0, 0.0), (150.0, 0.0), (300.0, 0.0)]], ["dry"]
        flags = [(0, "is_tunnel", 0.25, 0.75)]
        if wet_road:                    # (into the water, and nothing mapped beyond)
            lines.append([(20.0, -200.0), (20.0, -100.0), (20.0, 100.0), (20.0, 400.0)])
            ids.append("wet")
            flags.append((1, "is_tunnel", 1.0 / 6.0, 1.0))
        if second:                      # (one that joins the dry one at its end)
            lines.append([(150.0, 0.0), (250.0, 60.0), (350.0, 120.0)])
            ids.append("dry2")
            flags.append((len(lines) - 1, "is_tunnel", 0.0, 1.0))
        for line, name, a, b in extra:
            lines.append(line)
            ids.append(name)
            flags.append((len(lines) - 1, "is_tunnel", a, b))
        f = features(lines, ["primary"] * len(lines), ids=ids, flags=flags)
        here = str(mapcells.cell_of(LAT, LON))
        north = lambda la: (np.asarray(la) - LAT) * M_LAT       # noqa: E731
        sea = lambda la: (north(la) > 200.0) & (north(la) < sea_to)      # noqa: E731

        def elev(la, lo):
            e = (np.asarray(lo) - LON) * M_LON
            return np.where(sea(la), -5.0, 10.0 + 25.0 * np.exp(-(e / 90.0) ** 2) * np.exp(-(north(la) / 90.0) ** 2))
        depth = lambda la, lo: np.where(sea(la), 6.0, 0.0)     # noqa: E731
        tp = roads.TunnelProfiles(FRAME, lambda key: f if str(key) == here else None, elev)
        tp.wet = depth
        tp.water = lambda la, lo: (depth(la, lo), np.zeros(np.shape(la)))
        todo = [((str(f.ids[i]), roads._keyed(tp.keys_of, tp.parts_of, f, i)[0][0]), f, i) for i in range(len(f))]
        got = tp.parts_todo(todo) + tp.parts_todo(todo, open_=True)
        drowned = {str(k[0]): tp.drowned(k, roads._keyed(tp.keys_of, tp.parts_of, f, i)[0][1], (f, i)) for k, f, i in todo}
        return {str(p[0]): (np.asarray(p[2]).tobytes(), np.asarray(p[3]).tobytes()) for p in got}, drowned

    def test_the_dry_one_stays(self):
        alone, _d = self.solved(False)
        self.assertTrue(alone)
        both, drowned = self.solved(True)
        self.assertFalse([k for k in both if k.startswith("wet")])
        self.assertEqual(both, alone)
        self.assertEqual(drowned, {"dry": False, "wet": True})

    def test_its_joint_with_another_dry_one(self):
        self.assertEqual(self.solved(True, second=True)[0], self.solved(False, second=True)[0])

    def test_past_the_limit_of_cells(self):
        # (more cells than are read at most: the underwater one waits, its cell not kept as complete; the dry one stays)
        import revisit
        alone, _d = self.solved(False)
        with mock.patch.object(roads, "TUNNEL_CANON_CELLS", 1), revisit.scope() as read:
            both, _d = self.solved(True)
        self.assertEqual(both, alone)
        self.assertFalse(read.complete)

    # (two underwater tunnels that can be built, both shores mapped, and one that ends in the water: "wet")
    GOOD = ([(-400.0, y) for y in (-900.0, -500.0, -150.0, 500.0, 1000.0, 1700.0, 2100.0)], "good", 0.12, 0.88)
    TWIN = ([(-391.0, y) for y in (-900.0, -500.0, -150.0, 500.0, 1000.0, 1700.0, 2100.0)], "twin", 0.12, 0.88)

    def shores(self, wet_road, *extra):
        """solved() with the water between 200 and 1,000 m north, and land again behind it."""
        return self.solved(wet_road, extra=extra, sea_to=1000.0)

    def test_an_unsolvable_one_takes_no_other_along(self):
        # (the underwater one that can be built is, as without the other; so is the dry one)
        alone, _d = self.shores(False, self.GOOD)
        both, drowned = self.shores(True, self.GOOD)
        self.assertIn("good", {k.split(".")[0] for k in alone})
        self.assertEqual(both, alone)
        self.assertEqual(drowned, {"dry": False, "wet": True, "good": True})

    def test_twins_keep_one_floor(self):
        # (solved together, also beside one that can't be solved: each alone gets its own floor)
        alone, _d = self.shores(False, self.GOOD, self.TWIN)
        self.assertEqual({k.split(".")[0] for k in alone}, {"dry", "good", "twin"})
        self.assertEqual(self.shores(True, self.GOOD, self.TWIN)[0], alone)

    def test_twins_beside_one_that_ends_at_the_shore(self):
        # (a dry tunnel whose last point alone is wet: no solve holds it; the twins are solved together without it)
        shore = ([(-250.0, y) for y in (-600.0, -300.0, -200.0, -50.0, 201.0)], "shore", 0.3, 1.0)
        floors = lambda got: {k: v for k, v in got.items() if k.split(".")[0] in ("good", "twin")}      # noqa: E731
        alone = floors(self.shores(False, self.GOOD, self.TWIN)[0])
        self.assertTrue(alone)
        self.assertEqual(floors(self.shores(False, self.GOOD, self.TWIN, shore)[0]), alone)


class PartJustPastACellsEdge(unittest.TestCase):
    """A tunnel part a few metres past a map cell's edge is in that cell's plans too (grading.TUNNEL_OWN_MARGIN_M), whichever
    of the two cells is planned first, or alone. The cell's own copy of the road has other extents, so another key for the
    part, and the cell the part lies in had none by that key: I-395's 81bf71fa at Washington had its open ramp in cell
    14/4686/6267 only where the neighbour had been planned before (Revamped roads), or never (standard)."""

    def setUp(self):
        import mapcells
        from test_roads import FRAME, LAT, LON, M_LON, features
        self.east = mapcells.cell_of(LAT, LON)
        self.west = mapcells.CellKey(self.east.z, self.east.x - 1, self.east.y)
        x = (mapcells._lon_of(self.east.x, 2 ** self.east.z) - LON) * M_LON + 7.0

        def copy(y0, y1):               # (the road from y0 to y1, its tunnel on the same metres of it)
            return features([[(x, y0), (x, 0.0), (x, 60.0), (x, y1)]], ["motorway"], ids=["i395"],
                            flags=[(0, "is_tunnel", (0.0 - y0) / (y1 - y0), (60.0 - y0) / (y1 - y0))])
        self.cells = {str(self.east): copy(-300.0, 300.0), str(self.west): copy(-250.0, 300.0)}
        self.frame = FRAME
        self.ground = lambda la, lo: np.full(np.shape(la), 10.0)
        self.wet = None

    def planner(self):
        import types
        import grading
        md = types.SimpleNamespace(cell=lambda key, *a, **kw: types.SimpleNamespace(
            layers={"roads": self.cells[str(key)]} if str(key) in self.cells else {}))
        ground = self.ground
        pl = grading._Planner(self.frame, md, ground)
        pl.tunnel_raw, pl.wet = ground, self.wet
        return pl

    def sections(self, order):
        """{cell: its tunnels' sections, whole or short} of a fresh process that plans the cells in this order."""
        import revisit
        pl, out = self.planner(), {}
        for key in order:
            with revisit.scope() as read:
                got = pl._tunnel_sections(self.cells[str(key)], key)
            out[str(key)] = ([(f, xy.tobytes(), z.tobytes(), k) for f, _sp, xy, z, k in got], read.complete)
        return out

    def test_the_two_cells_in_both_orders_and_each_alone(self):
        w, e = self.west, self.east
        keys = [roads._keyed(roads.TunnelProfiles.keys_of, roads.tunnel_parts, self.cells[str(c)], 0)[0][0] for c in (w, e)]
        self.assertNotEqual(*keys, "(the two copies key the part apart, or this tests nothing)")
        for canon in (False, True):         # (standard roads; BNE_ROADSYS=surface)
            with self.subTest(canon=canon), mock.patch.object(roads, "TUNNEL_CANON", canon):
                runs = [self.sections(o) for o in ((w,), (e,), (w, e), (e, w))]
                for c in (w, e):
                    got = [r[str(c)] for r in runs if str(c) in r]
                    self.assertTrue(got[0][0], f"the part is in the plans of cell {c}")
                    self.assertTrue(all(whole for _s, whole in got), "nothing is short: the map was read whole")
                    for g in got[1:]:
                        self.assertEqual(g, got[0], f"cell {c}'s plans depended on what was planned before")
                self.assertEqual(runs[2][str(w)], runs[2][str(e)], "one piece, one floor, one name in both")

    def road_in_sections(self, *cuts, off=0.0, road="i395"):
        """The road of the eastern cell's copy as its lane sections (lanesections.split), cut at these metres north, each
        with an id of its own; off: m its line is placed beside the road's."""
        import mapcells
        from test_roads import LON, M_LON, features
        x = (mapcells._lon_of(self.east.x, 2 ** self.east.z) - LON) * M_LON + 7.0 + off
        ys = (-300.0, *cuts, 300.0)
        spans = list(zip(ys[:-1], ys[1:]))
        lines = [[(x, y) for y in sorted({a, b, *[y for y in (0.0, 60.0) if a < y < b]})] for a, b in spans]
        flags = [(n, "is_tunnel", (max(a, 0.0) - a) / (b - a), (min(b, 60.0) - a) / (b - a))
                 for n, (a, b) in enumerate(spans) if b > 0.0 and a < 60.0]
        return features(lines, ["motorway"] * len(lines), flags=flags,
                        ids=[f"{road}~lanes{int((a + 300) * 1e6):09d}-{int((b + 300) * 1e6):09d}" for a, b in spans])

    def of_both(self, order):
        """The names of the parts a reader of both cells' copies gets, in either order."""
        tp = roads.TunnelProfiles(self.frame, lambda key: self.cells.get(str(key)), self.ground)
        todo = [((str(f.ids[i]), k), f, i) for f in (self.cells[str(c)] for c in order) for i in range(len(f))
                for k, _r in roads._keyed(tp.keys_of, tp.parts_of, f, i)]
        return sorted(p[0] for p in roads.BridgeProfiles.parts_todo(tp, todo))

    def test_a_road_whole_in_one_cell_and_in_lane_sections_in_the_next(self):
        """I-95 east of the Fort McHenry Tunnel (39.2637, -76.5639): whole in cell 14/4707/6245, in lane sections in 6246,
        where the tunnel lies. The one cell's part got a second tunnel through the other's, its floor up to 5 m off."""
        w, e, whole = self.west, self.east, dict(self.cells)
        for off in (0.0, 3.7, 5.55):            # (a section's line is placed up to a lane and a half beside the road's)
            for home_whole in (False, True):
                parts = self.road_in_sections(-100.0, 200.0, off=off)
                self.cells = {str(e): whole[str(e)], str(w): parts} if home_whole else {str(e): parts, str(w): whole[str(w)]}
                for canon in (False, True):
                    with self.subTest(off=off, home_whole=home_whole, canon=canon), \
                            mock.patch.object(roads, "TUNNEL_CANON", canon):
                        runs = [self.sections(o) for o in ((w,), (e,), (w, e), (e, w))]
                        for c in (w, e):
                            got = [r[str(c)] for r in runs if str(c) in r]
                            self.assertTrue(got[0][0] and all(full for _s, full in got))
                            self.assertTrue(all(g == got[0] for g in got), "the order changed nothing")
                        self.assertEqual(runs[2][str(w)], runs[2][str(e)], "one tunnel, the home cell's, in both")
                        both = [self.of_both(o) for o in ((w, e), (e, w))]
                        self.assertEqual(len(both[0]), 1)
                        self.assertEqual(*both)

    def test_a_road_whose_lane_sections_change_inside_the_tunnel(self):
        """No one section of the home cell's is the asked piece: its sections are the tunnel, once, whoever asks first."""
        w, e, whole = self.west, self.east, dict(self.cells)
        self.cells = {str(e): self.road_in_sections(30.0), str(w): whole[str(w)]}
        for canon in (False, True):
            with self.subTest(canon=canon), mock.patch.object(roads, "TUNNEL_CANON", canon):
                runs = [self.sections(o) for o in ((w,), (e,), (w, e), (e, w))]
                self.assertEqual([r[str(w)] for r in runs if str(w) in r], [([], True)] * 3)
                got = [r[str(e)] for r in runs if str(e) in r]
                self.assertTrue(all(g == got[0] for g in got))
                self.assertEqual(len({q[0].split("#")[0] for q in got[0][0]}), 2)
                self.assertEqual([len(self.of_both(o)) for o in ((w, e), (e, w))], [2, 2])
        # (nine tenths in one section: that one names it, and the piece is in both cells' plans)
        self.cells[str(e)] = self.road_in_sections(56.0)
        with mock.patch.object(roads, "TUNNEL_CANON", False):
            for o in ((w,), (w, e), (e, w)):
                self.assertTrue(self.sections(o)[str(w)][0])

    def test_a_tunnel_whose_middle_lies_in_the_cell_that_has_the_road_whole(self):
        """Both ends in the eastern cell, whose lane sections change inside the tunnel, the middle in the western one, which
        has the road whole: the western cell's plans have the tunnel over their own ground, whoever is planned first."""
        import mapcells
        from test_roads import LON, M_LON, features
        w, e = self.west, self.east
        edge = (mapcells._lon_of(e.x, 2 ** e.z) - LON) * M_LON
        ys = [(-400.0, 60.0), (-200.0, 60.0), (-100.0, -60.0), (0.0, -60.0), (100.0, -60.0), (200.0, 60.0), (400.0, 60.0)]
        pts = [(edge + dx, y) for y, dx in ys]

        def layer(lines, ids):          # (the road is a tunnel from its second point to the last but one)
            flags = []
            for n, ln in enumerate(lines):
                s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(np.asarray(ln), axis=0).T))])
                on = [v for v, p in zip(s, ln) if -200.0 <= p[1] <= 200.0]
                flags.append((n, "is_tunnel", on[0] / s[-1], on[-1] / s[-1]))
            return features(lines, ["motorway"] * len(lines), flags=flags, ids=ids)
        whole = layer([pts], ["i395"])
        parts = layer([pts[:4], pts[3:]], ["i395~lanes000000000-500000000", "i395~lanes500000000-1000000000"])
        self.cells = {str(e): parts, str(w): whole}
        for canon in (False, True):
            with self.subTest(canon=canon), mock.patch.object(roads, "TUNNEL_CANON", canon):
                runs = [self.sections(o) for o in ((w,), (w, e), (e, w))]
                for r in runs:
                    xy = [np.frombuffer(q[1], np.float64).reshape(-1, 2) for q in r[str(w)][0]]
                    self.assertTrue(xy, "the western cell has the tunnel")
                    xy = np.concatenate(xy)
                    for y in np.arange(-90.0, 91.0, 10.0):
                        self.assertLess(np.hypot(xy[:, 0] - (edge - 60.0), xy[:, 1] - y).min(), 12.0, "no gap in it")
                    self.assertTrue(r[str(w)][1])
                self.assertTrue(all(r[str(w)] == runs[0][str(w)] for r in runs), "the order changed nothing")

    def test_another_road_beside_it_is_not_its_copy(self):
        """Two roads of the map (the other carriageway, one over the other) have two ids before the suffix too: they stay
        two tunnels, though one lies within a lane of the other. One id's sections lie end on along one line."""
        w, e, whole = self.west, self.east, dict(self.cells)
        for off in (0.0, 3.7):
            self.cells = {str(e): self.road_in_sections(-100.0, 200.0, off=off, road="i395n"), str(w): whole[str(w)]}
            for canon in (False, True):
                with self.subTest(off=off, canon=canon), mock.patch.object(roads, "TUNNEL_CANON", canon):
                    for o in ((w, e), (e, w)):
                        self.assertEqual(len(self.of_both(o)), 2)

    def test_a_reader_of_both_copies_gets_the_part_once(self):
        for canon in (False, True):
            for order in ((self.west, self.east), (self.east, self.west)):
                with self.subTest(canon=canon, order=order), mock.patch.object(roads, "TUNNEL_CANON", canon):
                    tp = roads.TunnelProfiles(self.frame, lambda key: self.cells.get(str(key)),
                                              lambda la, lo: np.full(np.shape(la), 10.0))
                    todo = [((str(f.ids[0]), k), f, 0) for f in (self.cells[str(c)] for c in order)
                            for k, _r in roads._keyed(tp.keys_of, tp.parts_of, f, 0)]
                    self.assertEqual(len(roads.BridgeProfiles.parts_todo(tp, todo)), 1)

    def test_a_long_tunnel_is_the_same_in_each_of_its_cells(self):
        """A tunnel over several rows of cells, cut inside it in some copies: a copy's name for it is another copy's that
        has yet another in its own cells. The same sections, by name and kind, whichever cells were planned before."""
        import mapcells
        from test_roads import LAT, LON, M_LAT, M_LON, features
        rows = [mapcells.CellKey(self.east.z, self.east.x, self.east.y - n) for n in range(4)]
        rows += [mapcells.CellKey(c.z, c.x - 1, c.y) for c in rows]
        x = (mapcells._lon_of(self.east.x, 2 ** self.east.z) - LON) * M_LON + 7.0
        a, b = 3600.9186911214424, 6028.232841928066           # (the tunnel, m north; each cell's copy of the road below)
        self.cells = {}
        for c, (y0, y1) in zip(rows, ((-1985, 4705), (-334, 5766), (2553, 8009), (2956, 8663),
                                      (-861, 2685), (937, 5842), (3374, 6374), (4847, 9980))):
            ys = sorted({y0, y1, *[y for y in (a, b) if y0 < y < y1], *np.arange(np.ceil(y0 / 200) * 200, y1, 200.0)})
            self.cells[str(c)] = features([[(x, float(y)) for y in ys]], ["motorway"], ids=["i395"], flags=[
                (0, "is_tunnel", (max(a, y0) - y0) / (y1 - y0), (min(b, y1) - y0) / (y1 - y0))] if y1 > a else ())
        rows = [c for c in rows if c != rows[4]]        # (its copy ends before the tunnel)

        def hills(la, lo):
            y = (np.asarray(la) - LAT) * M_LAT
            return 10.0 + 12.0 * np.sin(y / 130.0) + 15.0 * np.sin(y / 700.0)
        self.ground = hills
        for canon in (False, True):
            with self.subTest(canon=canon), mock.patch.object(roads, "TUNNEL_CANON", canon):
                alone = {str(c): self.sections((c,))[str(c)] for c in rows}
                self.assertTrue(all(whole for _q, whole in alone.values()), "none short")
                self.assertGreater(len(alone[str(rows[-1])][0]), 5, "open roads, low arches and full tunnels")
                for order in (rows, rows[::-1], sorted(rows, key=lambda c: (-c.y, -c.x))):
                    got = self.sections(order)
                    for c in rows:
                        self.assertEqual([(q[0], q[3]) for q in got[str(c)][0]],
                                         [(q[0], q[3]) for q in alone[str(c)][0]], f"cell {c}: other sections")

    def test_two_askers_of_one_key_keep_their_own_names(self):
        """Copies cut inside the tunnel at different places share key 0, one at home under it and one named otherwise. The
        other one asked in the middle of the first one's solve (two planning threads) changes neither answer."""
        import mapcells
        from test_roads import LAT, LON, M_LAT, M_LON, features
        z, n = self.east.z, 2 ** self.east.z
        x = (mapcells._lon_of(self.east.x, n) - LON) * M_LON + 7.0
        top = [(float(np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * (self.east.y - r) / n))))) - LAT) * M_LAT
               for r in range(4)]
        a, b = top[0] + 300.0, top[2] + 900.0
        cell = lambda w, r: mapcells.CellKey(z, self.east.x - w, self.east.y - r)       # noqa: E731
        self.cells = {}
        for c, y0, y1 in ((cell(0, 3), a - 500, b + 700), (cell(0, 1), a - 900, b + 300), (cell(1, 3), top[1] + 400, b + 400),
                          (cell(0, 2), top[1] + 100, b + 200), (cell(1, 1), top[0] + 700, top[1] - 300)):
            ys = sorted({y0, y1, *[y for y in (a, b) if y0 < y < y1], *np.arange(np.ceil(y0 / 200) * 200, y1, 200.0)})
            self.cells[str(c)] = features([[(x, float(y)) for y in ys]], ["motorway"], ids=["i395"], flags=[
                (0, "is_tunnel", (max(a, y0) - y0) / (y1 - y0), (min(b, y1) - y0) / (y1 - y0))])
        self.ground = lambda la, lo: 10.0 + 12.0 * np.sin((np.asarray(la) - LAT) * M_LAT / 130.0)
        two = (cell(1, 3), cell(1, 1))
        got = lambda pl, c: [(q[0], q[2].tobytes(), q[4]) for q in pl._tunnel_sections(self.cells[str(c)], c)]  # noqa: E731
        with mock.patch.object(roads, "TUNNEL_CANON", False):
            keys = [roads._keyed(roads.TunnelProfiles.keys_of, roads.tunnel_parts, self.cells[str(c)], 0)[0][0] for c in two]
            self.assertEqual(keys, [0, 0], "(one key, or this tests nothing)")
            alone = {c: got(self.planner(), c) for c in two}
            self.assertNotEqual(*[alone[c][0][0].split("#")[0] for c in two], "(two names)")
            for first, other in (two, two[::-1]):
                pl, solve, inside = self.planner(), roads.TunnelProfiles._chain_solve, []

                def between(store, *args, **kw):
                    if not inside:
                        inside.append(None)
                        inside[0] = got(pl, other)
                    return solve(store, *args, **kw)
                with mock.patch.object(roads.TunnelProfiles, "_chain_solve", between):
                    mine = got(pl, first)
                self.assertEqual(mine, alone[first])
                self.assertEqual(inside[0], alone[other])

    def test_a_cell_read_short_is_asked_again(self):
        import revisit
        whole = self.sections((self.west,))[str(self.west)]
        for canon in (False, True):
            with self.subTest(canon=canon), mock.patch.object(roads, "TUNNEL_CANON", canon):
                pl, real = self.planner(), self.cells[str(self.east)]

                def short(key, *a, **kw):
                    if key != self.west:
                        revisit.fault()
                    return real_cell(key, *a, **kw)
                real_cell, pl.md.cell = pl.md.cell, short
                del self.cells[str(self.east)]
                with revisit.scope() as read:
                    pl._tunnel_sections(self.cells[str(self.west)], self.west)
                self.assertFalse(read.complete)
                pl.md.cell, self.cells[str(self.east)] = real_cell, real
                with revisit.scope() as read:
                    got = pl._tunnel_sections(self.cells[str(self.west)], self.west)
                self.assertTrue(read.complete, "whole once its cells are")
                self.assertEqual([(f, xy.tobytes(), z.tobytes(), k) for f, _sp, xy, z, k in got], whole[0])

    def test_a_cell_read_short_leaves_no_tunnel_out(self):
        """The plan is short then, but a tunnel at home in the cell is in it as ever: only its name is not kept."""
        import revisit
        from test_roads import LAT, LON
        faults = {"lidar": lambda: revisit.fault(lidar=True), "plain": revisit.fault, "expires": lambda: revisit.expires(2e9)}
        for canon in (False, True):
            with mock.patch.object(roads, "TUNNEL_CANON", canon):
                whole = self.sections((self.east,))[str(self.east)][0]
                self.assertTrue(whole)
                for name, fault in faults.items():
                    with self.subTest(canon=canon, fault=name):
                        pl = self.planner()
                        real = pl.md.cell

                        def cell(key, *a, **kw):
                            fault()
                            return real(key, *a, **kw)
                        pl.md.cell = cell
                        with revisit.scope() as read:
                            got = pl._tunnel_sections(self.cells[str(self.east)], self.east)
                        self.assertEqual([(f, xy.tobytes(), z.tobytes(), k) for f, _sp, xy, z, k in got], whole)
                        self.assertFalse(read.complete)
                        self.assertEqual(pl._tunnel_chains().store_at(LAT, LON).__dict__.get("_named", {}), {})

    def test_a_very_long_tunnel_s_copy_covers_the_asking_cell(self):
        """A tunnel longer than a road's copy (six cells each way of its own): the copy with the most vertices began
        km past the asking cell, which got none of its tunnel, or a mouth in the middle of it."""
        import mapcells
        from test_roads import LAT, LON, M_LAT, M_LON, features
        n, reach = 2 ** self.east.z, 6
        y_of = lambda row: (mapcells._lat_of(row, n) - LAT) * M_LAT
        x = (mapcells._lon_of(self.east.x, n) - LON) * M_LON + 300.0
        for a, b in ((300.0, 20300.0), (1500.0, 17400.0)):
            self.cells, rows = {}, []
            for d in range(-8, 24):
                y0, y1 = y_of(self.east.y - d + reach + 1), y_of(self.east.y - d - reach)
                if y1 <= a or y0 >= b:
                    continue
                key = mapcells.CellKey(self.east.z, self.east.x, self.east.y - d)
                ys = sorted({y0, y1, *[y for y in (a, b) if y0 < y < y1],
                             *np.arange(np.ceil(y0 / 100) * 100, y1, 100.0)})
                self.cells[str(key)] = features(
                    [[(x, float(y)) for y in ys]], ["motorway"], ids=["t"],
                    flags=[(0, "is_tunnel", (max(a, y0) - y0) / (y1 - y0), (min(b, y1) - y0) / (y1 - y0))])
                if d in (1, 2, 3):
                    rows.append(key)
            for key in rows:
                with self.subTest(tunnel=(a, b), cell=str(key)):
                    pl = self.planner()
                    got = pl._tunnel_sections(self.cells[str(key)], key)
                    lo, hi = max(a, y_of(key.y + 1)), min(b, y_of(key.y))
                    at = lo
                    for y0, y1 in sorted((float(xy[:, 1].min()), float(xy[:, 1].max())) for _f, _sp, xy, _z, _k in got):
                        if y0 <= at + 10.0:
                            at = max(at, y1)
                    self.assertGreaterEqual(at, hi - 10.0, "its own metres have the tunnel")
            # the cell whose own copy is at home: the same after a neighbour that went by its own copy beside it
            home, beside = self.east, rows[0]
            with self.subTest(tunnel=(a, b), cell=str(home), after=str(beside)):
                self.assertEqual(self.sections((beside, home))[str(home)], self.sections((home,))[str(home)])

    def test_a_part_no_solve_finds_makes_the_plan_short(self):
        import revisit
        for canon in (False, True):
            with self.subTest(canon=canon), mock.patch.object(roads, "TUNNEL_CANON", canon), \
                    mock.patch.object(roads.TunnelProfiles, "_copy_into", lambda *a: None):
                with revisit.scope() as read:
                    got = self.planner()._tunnel_sections(self.cells[str(self.west)], self.west)
                self.assertEqual(got, [])
                self.assertFalse(read.complete, "never complete without it")

    def test_an_underwater_part_is_one_for_both_cells(self):
        import revisit
        self.wet = lambda la, lo: np.full(np.shape(la), 8.0)
        for canon in (False, True):
            with self.subTest(canon=canon), mock.patch.object(roads, "TUNNEL_CANON", canon):
                f = self.cells[str(self.west)]
                k, ring = roads._keyed(roads.TunnelProfiles.keys_of, roads.tunnel_parts, f, 0)[0]
                st = self.planner()._tunnel_chains().store_at(float(ring[0][1]), float(ring[0][0]))
                with revisit.scope() as read:
                    self.assertTrue(st.drowned((str(f.ids[0]), k), ring, (f, 0)))
                self.assertTrue(read.complete)


class MouthHandover(unittest.TestCase):
    """(t1i, roads.MOUTH_HANDOVER) an underwater box's mouth is a ground end of its floor slab: the ground under its
    first metres lowered as under a deck's (native/roadsys handover.rs), whatever the map's cells hold."""

    def tunnels(self, th=5.0, mouths=(True, False)):
        import types
        part = ("f.0#0", types.SimpleNamespace(width=14.0), line(0.0, 100.0), np.linspace(-2.0, -8.0, 26), 0.0)
        other = ("g.0#0", types.SimpleNamespace(width=14.0), line(0.0, 100.0, y=200.0), np.linspace(-2.0, -8.0, 26), 0.0)
        return types.SimpleNamespace(parts=lambda cells, box: [part, other], subsea=frozenset({"f.0"}),
                                     mouths={"f.0#0": mouths}, heights={} if th is None else {"f.0#0": th, "g.0#0": 5.0})

    def drop(self, tun, pts):
        import geodesy
        frame = geodesy.EnuFrame(39.26, -76.58)
        pts = np.asarray(pts, np.float64)
        la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], np.zeros(len(pts)))
        with mock.patch.object(roads, "MOUTH_HANDOVER", True), mock.patch.object(roads, "UNDERWATER_BOX", True):
            d = roads.mouth_drop(tun, lambda key: None, frame, la, lo, (-20.0, -20.0, 120.0, 20.0))
            z = roads.block_arch_raise(types_none(), lambda key: None, frame, la, lo, np.zeros(len(pts)), (-20.0, -20.0, 120.0, 20.0))
        return d, z

    def test_the_ground_under_the_slab_s_first_metres_is_lowered(self):
        import heightmap
        s = float(heightmap.SQUARE)
        pts = [(1.0 * s, 0.0), (3.0 * s, 0.0), (3.0 * s, 6.9), (3.0 * s, 7.5), (-3.0, 0.0), (20.0, 0.0), (97.0, 0.0),
               (3.0 * s, 200.0)]
        d, _z = self.drop(self.tunnels(), pts)
        # before 1.5 squares in: the approach's ground; then the drop within the road's half width; none past its taper,
        # at its far end (inside the tube: no mouth), nor under a box that is no underwater tunnel's
        np.testing.assert_allclose(d, [0.0, 0.3, 0.3, 0.0, 0.0, 0.0, 0.0, 0.0], atol=1e-9)

    def test_a_full_tube_or_an_end_inside_the_hill_has_none(self):
        pts = [(3.0, 0.0), (97.0, 0.0)]
        self.assertIsNone(self.drop(self.tunnels(th=None), pts)[0])                 # (a full tube: its own hole rule)
        self.assertIsNone(self.drop(self.tunnels(mouths=(False, False)), pts)[0])   # (no portal: no ground end)

    def test_the_whole_floor_is_the_hand_over_s_reference_top(self):
        import geodesy
        frame = geodesy.EnuFrame(39.26, -76.58)
        with mock.patch.object(roads, "MOUTH_HANDOVER", True), mock.patch.object(roads, "UNDERWATER_BOX", True):
            t = roads.mouth_tops(self.tunnels(), lambda key: None, frame, (-20.0, -20.0, 120.0, 20.0))
        f = t.reshape(-1, 3, 3)
        # up faces over the slab's width (the road's and BOX_FLOOR_PAD_M each side, t1k), the floor's own heights,
        # MOUTH_TOPS_M in from the mouth (not the far end)
        n = np.cross(f[:, 1] - f[:, 0], f[:, 2] - f[:, 0])
        self.assertTrue((n[:, 2] > 0).all())
        self.assertAlmostEqual(float(np.abs(f[:, :, 1]).max()), 7.0 + roads.BOX_FLOOR_PAD_M)
        self.assertAlmostEqual(float(f[:, :, 2].max()), -2.0)
        self.assertLessEqual(float(f[:, :, 0].max()), roads.MOUTH_TOPS_M + 4.0 + 1e-9)
        self.assertGreaterEqual(float(f[:, :, 0].max()), roads.MOUTH_TOPS_M)

    def test_off_nothing_is_read(self):
        tun = self.tunnels()
        tun.parts = None                # (never asked)
        with mock.patch.object(roads, "MOUTH_HANDOVER", False):
            self.assertIsNone(roads.mouth_ends(tun, lambda key: None, None, (0.0, 0.0, 1.0, 1.0)))


def types_none():
    """A tunnels object with no parts (block_arch_raise's own read)."""
    import types
    return types.SimpleNamespace(parts=lambda cells, box: [], heights={}, subsea=frozenset(), mouths={})


class WetPortalLines(unittest.TestCase):
    """The road before an underwater tunnel's portal comes down to its floor (standard roads), whatever a dry tunnel
    beside it does: Baltimore's Harbor Tunnel had a 5 m wall before its north entrances (measured offline)."""

    def lines_(self, wet):
        from test_roads import FRAME, features, LON, LAT, M_LON, M_LAT
        # (two tunnels 9 m apart from x = 0 on, a road to each; the hill over the second one's mouth is no smeared
        # hillside, 30 m: its road keeps its height)
        f = features([[(0.0, y), (200.0, y)] for y in (0.0, 9.0)] + [[(-300.0, y), (0.0, y)] for y in (0.0, 9.0)],
                     ["motorway"] * 4, flags=[(0, "is_tunnel"), (1, "is_tunnel")])

        def elev(la, lo):
            e, n = (np.asarray(lo) - LON) * M_LON, (np.asarray(la) - LAT) * M_LAT
            return np.where(e > -8.0, np.where(n > 4.5, 30.0, 8.0), 0.0)
        md = types.SimpleNamespace(cell=lambda key, layers=(), kind=None: types.SimpleNamespace(layers={"roads": f}))
        g = grading._Planner(FRAME, md, elev)
        ids = {str(f.ids[0])} if wet else set()
        store = types.SimpleNamespace(drowned=lambda k, ring, copy=None: k[0] in ids)
        with mock.patch.object(roads, "UNDERWATER_BOX", False), \
                mock.patch.object(type(g), "_tunnel_chains", lambda *_: types.SimpleNamespace(store_at=lambda la, lo: store)):
            return [(a[0][0], a[1][0], a[3]) for a in g._mouth_ramps(roads.mapcells.cell_of(LAT, LON))]

    def test_a_dry_tunnel_beside_it_holds_no_wet_one_up(self):
        got = [q for q in self.lines_(True) if abs(q[0][0]) < 1.0]
        self.assertEqual([(round(float(q[0][1])), q[2]) for q in got], [(0, True)])
        self.assertLess(got[0][1], 1.0, "the road's height, not the hill's 8 m")
        self.assertEqual([q for q in self.lines_(False) if abs(q[0][0]) < 1.0], [], "(two dry ones: one surface)")


class OpenCutBetweenLids(unittest.TestCase):
    """Both mouths at the ends of a short open cut start at its road, a street over one of the lids or not: Baltimore's
    I-895 climbed 3 m in 12 m there, one end cut down to the road and the other held at its lid's edge (measured offline)."""

    def mouths(self, hill, street=True):
        from test_roads import FRAME, features, LON, LAT, M_LON, M_LAT
        lines = [[(-200.0, 0.0), (0.0, 0.0)], [(0.0, 0.0), (30.0, 0.0)], [(30.0, 0.0), (230.0, 0.0)]]
        # (at 24 degrees over the eastern lid, 10 m behind its portal)
        lines += [[(-60.0, 44.5), (100.0, -26.7)]] * street
        f = features(lines, ["motorway"] * 3 + ["primary"] * street, flags=[(0, "is_tunnel"), (2, "is_tunnel")])

        def elev(la, lo):
            e = (np.asarray(lo) - LON) * M_LON
            out = np.maximum(-e, e - 30.0)      # (m behind the portals)
            low = np.maximum(-3.0, 0.3 + 0.33 * out) if hill else -3.0      # (hill: smeared over 10 m before them)
            return np.where(out > -0.5, 0.3, low)
        md = types.SimpleNamespace(cell=lambda key, layers=(), kind=None: types.SimpleNamespace(layers={"roads": f}))
        g = grading._Planner(FRAME, md, elev)
        store = types.SimpleNamespace(drowned=lambda k, ring, copy=None: False)
        with mock.patch.object(type(g), "_tunnel_chains", lambda *_: types.SimpleNamespace(store_at=lambda la, lo: store)):
            got = g._mouth_ramps(roads.mapcells.cell_of(LAT, LON))
        return {round(float(a[0][0][0])): round(float(a[1][0]), 1) for a in got}

    def test_a_street_over_one_lid_does_not_hold_its_mouth_up(self):
        free = self.mouths(False, street=False)
        self.assertEqual(sorted(free), [0, 30])
        self.assertLess(max(free.values()), -2.5)
        self.assertEqual(self.mouths(False), free)

    def test_a_street_on_a_hill_before_the_mouth_still_does(self):
        self.assertIn(30, self.mouths(True, street=False))
        self.assertNotIn(30, self.mouths(True))


class NoRecordTunnels(unittest.TestCase):
    """(tq259 round 14, THE CUT, after Codex r259k-roadfix) The record-built tunnel is REMOVED from the server, not
    switched off: no server code asks the kernel for a tunnel record or reads one, every tunnel is TunnelProfiles' own
    (legacy) solve and dev's mesher, and no environment variable, setting or argument changes that. The native record
    code (roadsys tunnel.rs, earthfast tunnelrec.rs, roadsys_square's tunnels argument, roadsys_pins_legacy) stays
    compiled with no server caller until a follow-up after the roadgen merge: these tests are what keeps it unreached."""

    SERVER = Path(__file__).resolve().parents[1]
    REPO = SERVER.parent
    GONE = {"tunnelrec", "roadsys_tunnel_kinds", "roadsys_tunnel_mouths", "tunnel_record_holes", "roadsys_pins_legacy",
            "feature_legacy", "_feat_legacy", "_legacy_line", "_legacy_run", "TUNNELS_KERNEL", "LEGACY_REACH_M",
            "FOLLOW_DIP", "COVER_EDGE_M"}
    SWITCH = "BNE_ROADSYS_TUNNELS"

    def _modules(self):
        import ast
        for p in sorted(self.SERVER.glob("*.py")):
            yield p, ast.parse(p.read_text(encoding="utf-8"), str(p))

    @staticmethod
    def _docstrings(tree):
        import ast
        out = set()
        for n in ast.walk(tree):
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body:
                b = n.body[0]
                if isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant) and isinstance(b.value.value, str):
                    out.add(id(b.value))
        return out

    def test_no_server_module_reads_a_global_it_never_binds(self):
        """(tq259 round 14, own pass) The cut's WIP commit 2cdf4fd13 deleted roadsys._square_pins beside the record helpers
        while pins_near still called it: every BNE_ROADSYS=heights pins query raised NameError, and grading._pin_field
        swallowed it (graded without pins), on a path no default test ran. A deleted name read only on a rarely run path
        is found here statically: per scope (symtable), a name read as a global that the module never binds (an
        assignment, import, def or class at its top level, or a `global` name assigned in a function) and builtins lack.
        A module with `import *` is skipped (it binds names this cannot see)."""
        import builtins
        import symtable
        known = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__builtins__", "__spec__", "__loader__",
                                      "__path__", "__annotations__", "__package__", "__cached__"}
        bad = []
        for p in sorted(self.SERVER.glob("*.py")):
            src = p.read_text(encoding="utf-8")
            if "import *" in src:
                continue
            top = symtable.symtable(src, str(p), "exec")
            bound = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported()}
            reads = []

            def walk(t, bound=bound, reads=reads, top=top):
                for s in t.get_symbols():
                    if t is not top and s.is_declared_global() and s.is_assigned():
                        bound.add(s.get_name())
                    # (is_local: a method named "top" reads its own locals as module-scope in symtable's eyes)
                    if s.is_referenced() and s.is_global() and not (t is not top and s.is_local()):
                        reads.append((s.get_name(), t.get_name(), t.get_lineno()))
                for c in t.get_children():
                    walk(c)
            walk(top)
            bad += [f"{p.name}:{line} {name} (in {scope})" for name, scope, line in reads
                    if name not in bound and name not in known and not (name.startswith("__") and name.endswith("__"))]
        self.assertEqual(sorted(set(bad)), [])

    def test_no_server_code_names_the_record(self):
        """Code, not comments or docstrings: no name, attribute, import or string of a server module (tests aside)
        names tunnelrec, the record's kernel calls or the deleted Python; no square reads tunnel_lines; the old switch's
        name is a string only in revisit.NOT_SWITCHES; server/tunnelrec.py does not exist."""
        import ast
        self.assertFalse((self.SERVER / "tunnelrec.py").exists())
        bad, switch = [], []
        for p, tree in self._modules():
            docs = self._docstrings(tree)
            for n in ast.walk(tree):
                names = []
                if isinstance(n, ast.Name):
                    names = [n.id]
                elif isinstance(n, ast.Attribute):
                    names = [n.attr]
                    if n.attr == "tunnel_lines" and not (isinstance(n.value, ast.Name) and n.value.id == "bld"):
                        bad.append((p.name, n.lineno, "tunnel_lines"))
                    if n.attr == "TUNNELS" and isinstance(n.value, ast.Name) and n.value.id == "roadsys":
                        bad.append((p.name, n.lineno, "roadsys.TUNNELS"))
                elif isinstance(n, (ast.Import, ast.ImportFrom)):
                    names = [a.name.split(".")[0] for a in n.names] + ([n.module.split(".")[0]] if getattr(n, "module", None) else [])
                elif isinstance(n, ast.FunctionDef):
                    names = [n.name]
                elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
                    names = [w for w in self.GONE if w in n.value]
                    if self.SWITCH in n.value:
                        switch.append((p.name, n.lineno))
                bad += [(p.name, getattr(n, "lineno", 0), x) for x in names if x in self.GONE]
        self.assertEqual(bad, [])
        self.assertEqual({f for f, _ in switch}, {"revisit.py"}, switch)
        import revisit
        self.assertIn(self.SWITCH, revisit.NOT_SWITCHES)

    def test_no_module_has_the_switch_or_the_record(self):
        import blockworker
        import grading
        import plancache
        import portals
        import roadsys
        for mod, names in ((roadsys, ("TUNNELS", "TUNNELS_KERNEL", "_legacy_line", "_legacy_run", "LEGACY_REACH_M")),
                           (roads.TunnelProfiles, ("feature_legacy", "_feat_legacy", "holes")),
                           (roads, ("observed_blend", "_observed_heights", "_observed_section")),
                           (portals, ("inset", "_follow", "FOLLOW_DIP", "COVER_EDGE_M")),
                           (blockworker, ("_pins_legacy",))):
            for k in names:
                self.assertFalse(hasattr(mod, k), (getattr(mod, "__name__", mod), k))
        self.assertTrue(hasattr(roads.TunnelProfiles, "_observed_floor"), "dev's one observed floor")
        import inspect
        self.assertNotIn("legacy", inspect.signature(roadsys.pins_near).parameters)
        self.assertNotIn("rec", inspect.signature(portals.cover).parameters)
        self.assertEqual(list(inspect.signature(roads.tube_groups).parameters), ["parts", "subsea", "mouths"])
        self.assertEqual(list(inspect.signature(roads.twin_tunnels).parameters), ["parts", "mouths"])
        del grading, plancache

    def test_the_square_is_asked_with_six_arguments(self):
        """Every roadsys_square call passes six arguments: the native seventh (tunnels, the "TUN1" record block) is
        never given, so the kernel's default (no record) is the only square the server makes."""
        import ast
        calls = []
        for p, tree in self._modules():
            for n in ast.walk(tree):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "roadsys_square":
                    calls.append((p.name, n.lineno, len(n.args), [k.arg for k in n.keywords],
                                  any(isinstance(a, ast.Starred) for a in n.args)))
        self.assertTrue(calls)
        for c in calls:
            self.assertEqual(c[2:], (6, [], False), c)

    def test_a_leftover_switch_value_changes_no_key(self):
        """BNE_ROADSYS_TUNNELS=on (or =1) in the environment: revisit keys nothing by it, plancache's plans format is
        the unset one (no .rst part: none exists any more), whichever road system mode."""
        import os
        import plancache
        import revisit
        import roadsys
        env = {k: v for k, v in os.environ.items() if k != self.SWITCH}

        def keys(v):
            e = dict(env) if v is None else dict(env, **{self.SWITCH: v})
            with mock.patch.dict(os.environ, e, clear=True):
                revisit._switches.clear()
                try:
                    return revisit.switches_key(), revisit.keyed_env(self.SWITCH), plancache.plans_format()
                finally:
                    revisit._switches.clear()
        for heights, surface in ((False, False), (True, True)):
            with mock.patch.object(roadsys, "HEIGHTS", heights), mock.patch.object(roadsys, "SURFACE", surface):
                unset = keys(None)
                self.assertFalse(unset[1])
                self.assertNotIn(".rst", unset[2])
                for v in ("on", "1", "true", "off"):
                    self.assertEqual(keys(v), unset, (v, heights))

    def test_nothing_outside_the_server_sets_the_switch(self):
        """No launcher, mod, build, packaging, CI or tool script names BNE_ROADSYS_TUNNELS (only the server's retired
        entry and history comments, the native record's own docs, and two corpus notes quoting 2026-11 runs)."""
        import os
        allow = {"server/revisit.py", "server/experimental.py", "server/roadsys.py", "tools/gallerycorpus.json",
                 "tools/tunnelcorpus.json"}
        exts = {".py", ".lua", ".sh", ".ps1", ".bat", ".cmd", ".js", ".ts", ".json", ".toml", ".cfg", ".ini", ".yml",
                ".yaml", ".iss", ".nsi", ".spec", ".txt", ".md", ".html"}
        skip = {".git", "native", "node_modules", "__pycache__", "target", "local_models"}
        hits = []
        for root, dirs, files in os.walk(self.REPO):
            rel = os.path.relpath(root, self.REPO).replace(os.sep, "/")
            dirs[:] = [d for d in dirs if d not in skip and not (rel == "server" and d == "tests")
                       and not d.startswith(".") or d == ".github"]
            for f in files:
                if os.path.splitext(f)[1].lower() not in exts:
                    continue
                path = os.path.join(root, f)
                r = os.path.relpath(path, self.REPO).replace(os.sep, "/")
                if r in allow or os.path.getsize(path) > 50_000_000:
                    continue
                try:
                    with open(path, "rb") as fh:
                        if self.SWITCH.encode() in fh.read():
                            hits.append(r)
                except OSError:
                    continue
        self.assertEqual(hits, [])


class BlockHolesShortTest(unittest.TestCase):
    def test_holes_that_failed_are_a_fault(self):
        """A block whose tunnel holes could not be made is not one to keep (roads.block_tunnel_holes)."""
        import revisit
        import roads
        from unittest import mock
        from test_roads import FRAME
        keep = {"lat": np.zeros((2, 2)), "lon": np.zeros((2, 2)), "u": np.zeros((2, 2))}
        whole = mock.Mock(parts=mock.Mock(return_value=[]))
        broken = mock.Mock(parts=mock.Mock(side_effect=RuntimeError("left")))
        for tunnels, cell, rail, complete in ((whole, lambda k: None, None, True), (broken, lambda k: None, None, False),
                                              (whole, mock.Mock(side_effect=OSError), None, False),
                                              (whole, lambda k: None, mock.Mock(side_effect=OSError), False)):
            with revisit.scope() as b:
                self.assertIsNone(roads.block_tunnel_holes(tunnels, cell, FRAME, keep, 0.0, 0.0, 1.0, rail))
            self.assertEqual(b.complete, complete)


class OpeningInTheDrawnRoads(unittest.TestCase):
    """roads.mouth_openings, roadmesh.build's openings."""

    def test_no_road_surface_stands_across_a_mouth(self):
        """(#450) The lanes of a road over a tunnel's mouth, laid on the ground: they came down the 10 m from the tunnel's
        cover to its floor, a sheet across the opening which stopped no car. The road before the mouth, the road over
        the cover and the tunnel's own floor stay."""
        from test_roads import FRAME
        spec = Spec(8.0, "paved", False, "secondary")
        xy = line(0.0, 40.0)
        part = ("t#0", spec, xy, np.zeros(len(xy)), 0.0)
        tunnels = types.SimpleNamespace(parts=lambda cells, box: [part], heights={}, mouths={"t#0": (True, False)})

        def ground(la, lo):         # (geodetic m: the floor's level before the mouth, 10 m from 2 m into it on)
            e, n, _ = FRAME.geodetic_to_enu(la, lo, 0.0)
            return np.asarray(FRAME.enu_to_geodetic(e, n, np.where(np.asarray(e) > 2.5, 10.0, 0.0))[2])

        box = (-30.0, -30.0, 30.0, 30.0)
        got = roads.mouth_openings(tunnels, lambda key: None, FRAME, ground, box, 1.0)
        self.assertEqual(len(got), 1)
        mask, i0, j0 = got[0]
        rows, cols = np.nonzero(mask)
        self.assertEqual(set((cols + i0).tolist()), {2}, "the one row of squares that rises")
        self.assertTrue(set(range(-4, 4)) <= set((rows + j0).tolist()))
        over = {"m": "road_asphalt_2lane", "w": 24.0, "tl": 10.0, "p": 20, "n": [[4.0, -28.0, 0.0], [4.0, 28.0, 0.0]]}
        floor = {"m": "road_asphalt_2lane", "w": 8.0, "tl": 10.0, "p": 20, "deck": True, "fixed": True, "tunnel": True,
                 "n": [[float(x), 0.0, 0.0] for x in range(0, 21, 4)]}

        def sheet(openings):        # the triangles in the opening: between the floor and the vault
            P, T, *_ = roadmesh.build(FRAME, [over, floor], ground, (0.0, 0.0, 0.0), 0.02, follow=True, q=1 / 256,
                                      openings=openings)
            c = P[T].mean(1)
            return int(((np.abs(c[:, 1]) < 4.0) & (c[:, 2] > 0.6) & (c[:, 2] < 5.0)).sum()), P, T

        self.assertGreater(sheet(())[0], 0, "the test sees the sheet")
        n, P, T = sheet(got)
        self.assertEqual(n, 0)

        def covered(x, y, z):       # is there a surface at the point?
            a, b, c = (P[T[:, k]] for k in range(3))
            side = lambda p, q: (q[:, 0] - p[:, 0]) * (y - p[:, 1]) - (q[:, 1] - p[:, 1]) * (x - p[:, 0])    # noqa: E731
            d = np.stack([side(a, b), side(b, c), side(c, a)])
            hit = ((d >= -1e-9).all(0) | (d <= 1e-9).all(0)) & (np.abs(P[T][:, :, 2].mean(1) - z) < 0.4)
            return bool(hit.any())
        self.assertTrue(covered(-1.3, 0.4, 0.0) and covered(1.4, 0.4, 0.0), "the road before the mouth")
        self.assertTrue(covered(6.3, 0.4, 10.0), "the road over the cover")
        self.assertTrue(covered(2.5, 0.4, 0.0) and covered(9.5, 0.4, 0.0), "the tunnel's own floor")
        self.assertEqual(roads.mouth_openings(None, None, FRAME, ground, box, 1.0), [])

    def test_a_cell_not_at_hand_costs_no_road(self):
        """The rest of a tunnel's chain unreadable (offline): the tile's roads as laid, and not kept."""
        import revisit
        from test_roads import FRAME

        def parts(cells, box):
            raise OSError("offline")
        with revisit.scope() as f:
            got = roads.mouth_openings(types.SimpleNamespace(parts=parts, heights={}, mouths={}), lambda key: None, FRAME,
                                       lambda la, lo: np.zeros(np.shape(la)), (-30.0, -30.0, 30.0, 30.0), 1.0)
        self.assertEqual(got, [])
        self.assertEqual(f.n, 1)


class ShortDigTest(unittest.TestCase):
    """tunnelchain.rs buried_floor_short."""

    def test_no_step_at_a_joint_inside(self):
        # A short part between two joints of a buried network, a street over its middle: dug below the street it dropped
        # its whole depth in the first metres after the joint, which keeps its height (up to 60 %).
        for length, cover in ((80, 5.0), (80, 5.8), (140, 4.5), (80, 3.0)):
            s = np.arange(0.0, length + 1.0, 4.0)
            top = np.zeros(len(s))
            g = top.copy()
            g[0] = g[-1] = -cover
            street = (np.abs(s - length / 2) <= 6.0).astype(float)
            floor = np.asarray(roads.tunnel_sections(s, g, cover_g=top, sides=(top, top), portals=(False, False),
                                                     net_buried=True, street=street)[0])
            self.assertLessEqual(float(np.abs(np.diff(floor)).max() / 4.0), roads.BURY_MAX_GRADE + 1e-6, (length, cover))


class DeckOverTubeTest(unittest.TestCase):
    """(Washington, D Street over the 3rd Street Tunnel's mouth: a 60 m bridge's 2.2 m of slab and girders hung through
    the tunnel's roof, 3.9 m left over the lanes)"""

    def _dd(self, deck_z, **tube):
        ch = {"deck": True, "w": 10.0, "dd": 2.2, "n": [[-30.0, 0.0, deck_z], [30.0, 0.0, deck_z]]}
        roads._decks_over_tubes([ch], [{"tunnel": True, "w": 14.0, "tunnel_h": 5.0,
                                        "n": [[0.0, -50.0, 0.0], [0.0, 50.0, 0.0]], **tube}])
        return ch["dd"]

    def test_deck_ends_in_the_roof(self):
        self.assertAlmostEqual(self._dd(6.5), 1.5, places=3)    # its underside at the ceiling, 5 m over the floor
        self.assertEqual(self._dd(5.1), roads.DECK_OVER_TUBE_MIN)

    def test_other_levels_keep_their_depth(self):
        self.assertEqual(self._dd(8.0), 2.2)                    # room for all of it
        self.assertEqual(self._dd(-3.0), 2.2)                   # a bridge under the tunnel
        self.assertEqual(self._dd(6.5, no_tube=True), 2.2)      # a floor without a tube of its own
        self.assertEqual(self._dd(6.5, n=[[0.0, 20.0, 0.0], [0.0, 50.0, 0.0]]), 2.2)     # it starts past the bridge
