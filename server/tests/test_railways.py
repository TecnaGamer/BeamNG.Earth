"""Railway tracks (railways.py): the rail lines taken, the level crossings, the bed's heights and the mesh."""
import math
import os
import sys
import tempfile
import types
import unittest
import unittest.mock
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fast  # noqa: E402
import railways  # noqa: E402
import roads  # noqa: E402
from test_roads import FRAME, features  # noqa: E402


DRIVE = hasattr(fast._ef, "RAIL_DRIVE")         # (a kernel that makes the rails' boxes only when they are solid)


def flat(xy):
    return np.full(len(xy), 10.0)


def solid_mesh(feats, ground=flat):
    """tile_mesh with the rails solid (BNE_RAIL_COLLIDE=on), its five first members."""
    with mock.patch.object(railways, "RAIL_COLLIDE", True):
        return railways.tile_mesh(FRAME, 0, 0, feats, ground)[:5]


class RailwayTest(unittest.TestCase):
    def test_distant_bridge_of_a_nearby_feature_is_not_profiled(self):
        # One feature crosses the tile, but its last 100 m is a bridge 5 km away.
        f = features([[(-100.0, 100.0), (5000.0, 100.0), (5100.0, 100.0)]],
                     ["standard_gauge"], subtypes=["rail"],
                     flags=[(0, "is_bridge", 5100.0 / 5200.0, 1.0)])
        calls = []

        def ground(xy):
            calls.append(len(xy))
            self.assertLess(float(xy[:, 0].max()), 1000.0,
                            "a distant bridge must not trigger elevation work")
            return flat(xy)

        self.assertIsNotNone(railways.tile_mesh(FRAME, 0, 0, [f], ground))
        self.assertTrue(calls, "the nearby ground track is still built")

    def test_bridge_bbox_overlap_without_track_nearby_needs_no_work(self):
        # The bbox covers the tile, but all three sides of this U are far away.
        f = features([[(-1000.0, -1000.0), (-1000.0, 1000.0),
                       (1000.0, 1000.0), (1000.0, -1000.0)]],
                     ["standard_gauge"], subtypes=["rail"], flags=[(0, "is_bridge")])
        ground = mock.Mock(side_effect=AssertionError("no railway here to sample"))
        with mock.patch.object(railways, "_resample", wraps=railways._resample) as resample:
            self.assertIsNone(railways.tile_mesh(FRAME, 0, 0, [f], ground))
        ground.assert_not_called()
        resample.assert_not_called()

    def test_crossing_bridge_keeps_both_ends_outside_search_window(self):
        f = features([[(-500.0, 100.0), (800.0, 100.0)]],
                     ["standard_gauge"], subtypes=["rail"], flags=[(0, "is_bridge")])
        parts = railways.parts(FRAME, [f], roads.tile_bbox(0, 0), clip=True)
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0][2], "bridge")
        np.testing.assert_allclose(parts[0][3][[0, -1]], f.xy_in(FRAME)[[0, -1]], atol=1e-6, rtol=0)
        self.assertIsNotNone(railways.tile_mesh(FRAME, 0, 0, [f], flat))

    def test_bridge_in_context_outside_drawn_tile_is_kept(self):
        f = features([[(300.0, 100.0), (420.0, 100.0)]],
                     ["standard_gauge"], subtypes=["rail"], flags=[(0, "is_bridge")])
        parts = railways.parts(FRAME, [f], roads.tile_bbox(0, 0), clip=True)
        self.assertEqual(len(parts), 1, "the existing reach supplies bridge and approach context")
        np.testing.assert_allclose(parts[0][3][[0, -1]], f.xy_in(FRAME)[[0, -1]], atol=1e-6, rtol=0)

    def test_bridge_profile_agrees_across_adjacent_tiles(self):
        f = features([[(-400.0, 100.0), (100.0, 100.0)],
                      [(100.0, 100.0), (450.0, 100.0)],
                      [(450.0, 100.0), (900.0, 100.0)]],
                     ["standard_gauge"] * 3, subtypes=["rail"] * 3, flags=[(1, "is_bridge")])
        profiles = []
        for tx in (0, 1):
            parts = railways.parts(FRAME, [f], roads.tile_bbox(tx, 0), clip=True)
            bridge = next(i for i, part in enumerate(parts) if part[2] == "bridge")
            bed, _ = railways.profile(parts, flat)[bridge]
            profiles.append((parts[bridge][3], bed))
        np.testing.assert_allclose(profiles[0][0], profiles[1][0], atol=1e-6, rtol=0)
        np.testing.assert_allclose(profiles[0][1], profiles[1][1], atol=1e-6, rtol=0)

    def test_empty_tile_does_not_sample_ground(self):
        ground = mock.Mock(side_effect=AssertionError("empty tile"))
        self.assertIsNone(railways.tile_mesh(FRAME, 0, 0, [], ground))
        ground.assert_not_called()

    def test_track_mesh_along_a_line(self):
        f = features([[(-50.0, 100.0), (300.0, 100.0)]], ["standard_gauge"], subtypes=["rail"])
        mesh = railways.tile_mesh(FRAME, 0, 0, [f], flat, "fi")
        self.assertIsNotNone(mesh)
        P, T, UV, mats, M = mesh
        self.assertEqual(mats, [railways.BALLAST, railways.CONCRETE, railways.STEEL, railways.SLEEPER]
                         + ([] if DRIVE else [railways.COLLIDER]))
        self.assertLess(len(P), railways.VERTS_MAX)
        self.assertEqual(int(T.max()) + 1, len(P))
        steel = P[np.unique(T[M == 2])]
        self.assertAlmostEqual(float(steel[:, 2].max()),
                               10.0 + railways.BALLAST_H - railways.SLEEPER_SINK + railways.SLEEPER_H + railways.RAIL_H, 3)
        heads = np.unique(np.round(steel[:, 1] + 0.0, 2))      # (the tile's origin at y 0)
        gap = heads.max() - heads.min() - 2 * railways.RAIL_HEAD    # between the rails' inner faces
        self.assertAlmostEqual(gap, railways.FI_GAUGE_M, delta=0.011, msg="Finnish broad gauge")
        n_sleepers = (M == mats.index(railways.SLEEPER)).sum() // 10
        self.assertGreater(n_sleepers, 256 / railways.SLEEPER_EVERY * 0.95)
        self.assertGreaterEqual(P[:, 0].min(), -roads.OVERLAP - railways.STEP_M - 3.0)

    def test_lean_collider_without_the_sleepers(self):
        # (PR #41) the collider is the bed alone; BNE_RAIL_COLLIDE=on adds the rails' own boxes (plan 035)
        f = features([[(-50.0, 100.0), (300.0, 100.0)]], ["standard_gauge"], subtypes=["rail"])
        mesh = solid_mesh([f])
        P, T, UV, mats, M = mesh
        ball, coll = mats.index(railways.BALLAST), mats.index(railways.COLLIDER)
        self.assertFalse(railways.RAIL_COLLIDE, "the rails collide only with BNE_RAIL_COLLIDE=on (2.7x the collider)")
        with unittest.mock.patch.object(railways, "RAIL_COLLIDE", True):
            cP, cT, cUV, cmats, cM = railways.collision_mesh(mesh)
            sleepers_left = railways.collision_mesh((P, T[M == mats.index(railways.SLEEPER)], UV, mats,
                                                     M[M == mats.index(railways.SLEEPER)]))
        # BNE_RAIL_COLLIDE=on: the bed and the rails' boxes (GitHub #821, #845), not the drawn rails and the sleepers
        self.assertEqual({mats[k] for k in np.unique(cM)}, {railways.BALLAST, railways.COLLIDER})
        np.testing.assert_array_equal(cT, T[np.isin(M, [ball, coll])])
        self.assertIs(cP, P)
        self.assertIsNone(railways.collision_mesh(None))
        self.assertIsNone(sleepers_left, "nothing left: no collider")
        with unittest.mock.patch.object(railways, "RAIL_COLLIDE", False):     # the default: PR #41's
            lean = railways.collision_mesh(mesh)
            np.testing.assert_array_equal(lean[1], T[M == ball])
            self.assertIsNone(railways.collision_mesh((P, T[M == 2], UV, mats, M[M == 2])))
        # the drawn mesh has no boxes
        drawn = railways.render_mesh(mesh)
        self.assertEqual(len(drawn[1]), int((M != coll).sum()))
        self.assertNotIn(coll, set(np.asarray(drawn[4]).tolist()))
        self.assertIs(railways.render_mesh(None), None)
        with tempfile.TemporaryDirectory() as tmp:      # written by the road tile beside the drawn track
            path, _n = roads.write_tile(tmp, "/v", 1, 0, 0, [], rail_mesh=mesh)
            import json
            with open(os.path.join(tmp, os.path.basename(path))) as fh:
                data = json.load(fh)
            self.assertEqual(data["railcol"]["shape"], "/v/railcol_1_0_0.cdae")
            self.assertTrue(os.path.getsize(os.path.join(tmp, "railcol_1_0_0.cdae"))
                            < 0.5 * os.path.getsize(os.path.join(tmp, "rail_1_0_0.cdae")))
        self.assertEqual(roads.shape_files(1, 0, 0)["railcol"], "railcol_1_0_0.cdae")

    def test_rail_collider_boxes_hold_the_gauge_and_are_thick(self):
        f = features([[(-50.0, 100.0), (300.0, 100.0)]], ["standard_gauge"], subtypes=["rail"])
        P, T, UV, mats, M = solid_mesh([f])
        v = P[np.unique(T[M == mats.index(railways.COLLIDER)])]
        y = np.sort(v[:, 1])
        cl = [y[0]]
        for q in y[1:]:
            if q - cl[-1] > 0.05:
                cl.append(q)
        self.assertEqual(len(cl), 4, "an outer and an inner face a side")
        self.assertAlmostEqual(cl[2] - cl[1], railways.GAUGE_M, delta=0.01, msg="the inner faces are the gauge apart")
        self.assertAlmostEqual(cl[1] - cl[0], railways.COLLIDER_W, delta=0.01)
        self.assertAlmostEqual(cl[3] - cl[2], railways.COLLIDER_W, delta=0.01)
        self.assertGreaterEqual(float(v[:, 2].max() - v[:, 2].min()), 0.30, "at least 30 cm tall")

    def test_collider_runs_through_a_level_crossing_and_stops_in_a_switch(self):
        f = features([[(-50.0, 100.0), (300.0, 100.0)], [(120.0, 0.0), (120.0, 250.0)]],
                     ["standard_gauge", "secondary"], subtypes=["rail", "road"])
        P, T, UV, mats, M = solid_mesh([f])
        c = P[np.unique(T[M == mats.index(railways.COLLIDER)])]
        self.assertTrue(((c[:, 0] > 112) & (c[:, 0] < 128)).any(), "boxes across the road: the flange has its inner face")
        self.assertGreater(float(c[:, 0].max() - c[:, 0].min()), 250.0, "the boxes run the tile's length")
        # a side track leaving the main one at 20 degrees: the boxes of both stop where they meet
        g = features([[(-50.0, 100.0), (300.0, 100.0)], [(100.0, 100.0), (300.0, 190.0)]],
                     ["standard_gauge", "standard_gauge"], subtypes=["rail", "rail"])
        P, T, UV, mats, M = solid_mesh([g])
        c = P[np.unique(T[M == mats.index(railways.COLLIDER)])]
        near = (c[:, 0] > 101) & (c[:, 0] < 105) & (np.abs(c[:, 1] - 100.0) < 3.0)
        if not DRIVE:       # (the drivable rails keep the ones outside both gauges: test_raildrive)
            self.assertFalse(near.any(), "no box in the switch")
        self.assertTrue(((c[:, 0] > 200) & (np.abs(c[:, 1] - 100.0) < 2.0)).any(), "the through track goes on")

    def test_a_rail_tunnel_is_a_tube_over_a_flat_bed_with_portals(self):
        f = features([[(-50.0, 100.0), (300.0, 100.0)]], ["standard_gauge"], subtypes=["rail"],
                     flags=[(0, "is_tunnel", 0.3, 0.7)])
        hill = lambda xy: 10.0 + 12.0 * np.exp(-((xy[:, 0] - 125.0) / 60.0) ** 2)      # a hill over the tunnel
        with unittest.mock.patch.object(railways, "TUNNELS_ON", False):
            off = railways.tile_mesh(FRAME, 0, 0, [f], hill)
        with unittest.mock.patch.object(railways, "TUNNELS_ON", True):
            on = railways.tile_mesh(FRAME, 0, 0, [f], hill)
        self.assertIsNotNone(on)
        P, T, UV, mats, M = on
        conc = P[np.unique(T[M == mats.index(railways.CONCRETE)])]
        self.assertGreater(len(conc), 100, "a tube of concrete")
        inside = conc[(conc[:, 0] > 60) & (conc[:, 0] < 190)]
        self.assertGreater(float(inside[:, 2].max() - inside[:, 2].min()), 5.5, "6 m tall over the floor")
        self.assertLess(float(np.abs(inside[:, 1] - np.median(inside[:, 1])).max()), 6.0)
        steel = P[np.unique(T[M == mats.index(railways.STEEL)])]
        under = steel[(steel[:, 0] > 80) & (steel[:, 0] < 170)]
        self.assertTrue(len(under), "rails inside the tunnel")
        self.assertLess(float(under[:, 2].max()), 10.0 + 12.0 * 0.4, "the bed runs straight between the portals, not over the hill")
        self.assertTrue((M == mats.index(railways.CONCRETE)).sum() > ((np.asarray(off[4]) == off[3].index(railways.CONCRETE)).sum() if off else 0))

    def test_a_long_rail_tunnel_seen_in_part_runs_under_the_street(self):
        """The user's report #8 (2026-11-28, Baltimore): the Howard Street Tunnel, one 2.6 km way, was laid straight
        between the two points of the street where the tile's window clipped it, so its tube stood at the street: an
        open trench with walls (its vault drawn from inside only) and holes in the ground over it. A clipped end is no
        portal: the bed keeps the tube and its cover under the ground (railprof.rs tunnel_bed)."""
        f = features([[(-2000.0, 100.0), (3000.0, 100.0)]], ["standard_gauge"], subtypes=["rail"],
                     flags=[(0, "is_tunnel", 0.1, 0.9)])
        with unittest.mock.patch.object(railways, "TUNNELS_ON", True):
            parts = railways.parts(FRAME, [f], roads.tile_bbox(0, 0), clip=True)
            self.assertEqual([p[2] for p in parts], ["tunnel"], "only the tunnel near the tile")
            (zb, _zg), = railways.profile(parts, flat)
        np.testing.assert_allclose(zb, 10.0 - railways.TUNNEL_NEED_M, atol=1e-9,
                                   err_msg="the vault and its cover under the street, not a chord along it")
        with unittest.mock.patch.object(railways, "TUNNELS_ON", True), \
                unittest.mock.patch.object(railways, "cells_near", lambda *a, **k: [0]):
            got = railways.tunnel_hole_parts(FRAME, lambda k: f, lambda la, lo: np.full(np.shape(la), 10.0),
                                             roads.tile_bbox(0, 0))
        n, sq = 256, 1.0
        mask = railways.tunnel_hole_mask(got, np.full((n, n), 10.0), 128.0, 128.0, sq)
        self.assertFalse(mask.any(), "no hole in the street over a deep tunnel")

    def test_a_rail_tunnel_leaves_a_portal_in_flat_ground_at_the_grade(self):
        """From a portal in flat ground the bed runs down at the line's grade until the tube has its cover, then stays
        under the ground: the ground part before it keeps its own bed."""
        f = features([[(-300.0, 100.0), (2000.0, 100.0)]], ["standard_gauge"], subtypes=["rail"],
                     flags=[(0, "is_tunnel", 400.0 / 2300.0, 1.0)])
        box = (0.0, 0.0, 800.0, 256.0)
        with unittest.mock.patch.object(railways, "TUNNELS_ON", True):
            parts = railways.parts(FRAME, [f], box, clip=True)
            prof = railways.profile(parts, flat)
        kinds = [p[2] for p in parts]
        self.assertEqual(sorted(kinds), ["ground", "tunnel"])
        t = kinds.index("tunnel")
        xy, zb = parts[t][3], np.asarray(prof[t][0])
        s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
        if xy[0, 0] > xy[-1, 0]:        # (from the portal)
            s, zb = s[-1] - s, zb
        self.assertAlmostEqual(float(zb[np.argmin(s)]), 10.0, delta=1e-6, msg="held at the portal's bed")
        need = railways.TUNNEL_NEED_M
        near = s < need / railways.GRADE - 5.0
        # (within one step's rise of the straight ramp: the cover is had from the first point past need / GRADE)
        np.testing.assert_allclose(zb[near], 10.0 - railways.GRADE * s[near], atol=railways.GRADE * railways.STEP_M + 1e-6,
                                   err_msg="down from the portal at the grade")
        order = np.argsort(s)
        self.assertLessEqual(float(np.abs(np.diff(zb[order]) / np.diff(s[order])).max()), railways.GRADE + 1e-9)
        deep = s > need / railways.GRADE + 5.0
        self.assertTrue(deep.any())
        np.testing.assert_allclose(zb[deep], 10.0 - need, atol=1e-6, err_msg="then under the ground with its cover")

    def test_two_portals_too_near_for_the_full_cover_bury_what_they_can(self):
        """Codex's review of 61fc2e899: an 800 m tunnel under flat ground between two portals, too short for the full
        cover (8.3 m at 2 % needs 415 m each side): the bed went to the chord between the portals, the street's level,
        where it could be buried 8 m deep in the middle. Now the deepest the portals' grades allow, a V."""
        f = features([[(-300.0, 100.0), (1100.0, 100.0)]], ["standard_gauge"], subtypes=["rail"],
                      flags=[(0, "is_tunnel", 300.0 / 1400.0, 1100.0 / 1400.0)])
        with unittest.mock.patch.object(railways, "TUNNELS_ON", True):
            parts = railways.parts(FRAME, [f], (0.0, 0.0, 800.0, 256.0), reach=400.0, clip=True)
            prof = railways.profile(parts, flat)
        (xy, z), = [(np.asarray(p[3]), np.asarray(b)) for p, (b, _g) in zip(parts, prof) if p[2] == "tunnel"]
        s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
        mid = int(np.argmin(np.abs(s - s[-1] / 2)))
        self.assertAlmostEqual(float(z[0]), 10.0, delta=1e-6)
        self.assertAlmostEqual(float(z[-1]), 10.0, delta=1e-6)
        self.assertAlmostEqual(float(z[mid]), 10.0 - railways.GRADE * s[-1] / 2, delta=railways.GRADE * railways.STEP_M + 1e-6,
                               msg="down from both portals at the grade")
        top = z[mid] + railways.TUNNEL_NEED_M - railways.TUNNEL_COVER_M
        self.assertLess(float(top), 10.0, "the vault buried in the middle (not at the street)")

    def test_a_tunnel_split_in_two_segments_is_one_bed(self):
        """A tunnel the map splits into two segments 100 m into it (a connector inside it): the two parts are laid as
        one (railprof.rs tunnel_chains): the portal's ramp runs on into the second part, no step at the joint."""
        f = features([[(-300.0, 100.0), (100.0, 100.0)], [(100.0, 100.0), (2000.0, 100.0)]],
                     ["standard_gauge", "standard_gauge"], subtypes=["rail", "rail"],
                     flags=[(0, "is_tunnel", 0.75, 1.0), (1, "is_tunnel")])
        with unittest.mock.patch.object(railways, "TUNNELS_ON", True):
            parts = railways.parts(FRAME, [f], (0.0, 0.0, 800.0, 256.0), clip=True)
            prof = railways.profile(parts, flat)
        tun = [(np.asarray(p[3]), np.asarray(z)) for p, (z, _g) in zip(parts, prof) if p[2] == "tunnel"]
        self.assertEqual(len(tun), 2)
        xy = np.concatenate([t[0] for t in tun])
        z = np.concatenate([t[1] for t in tun])
        order = np.argsort(xy[:, 0], kind="stable")
        xs, zs = xy[order, 0], z[order]
        self.assertAlmostEqual(float(zs[0]), 10.0, delta=1e-6, msg="held at the portal")
        at = np.abs(xs - 100.0) < 0.6
        self.assertGreaterEqual(int(at.sum()), 2, "both parts' ends at the joint")
        self.assertLess(float(np.ptp(zs[at])), 1e-6, "no step at the joint")
        self.assertAlmostEqual(float(zs[at][0]), 10.0 - railways.GRADE * 100.0, delta=railways.GRADE * railways.STEP_M + 1e-6,
                               msg="the portal's ramp runs on through the joint")
        dz = np.diff(zs)
        dx = np.diff(xs)
        ok = dx > 0.5
        self.assertLessEqual(float(np.abs(dz[ok] / dx[ok]).max()), railways.GRADE + 1e-9)

    def test_rail_tunnel_holes_cut_the_hillside_at_the_portals(self):
        f = features([[(-50.0, 100.0), (300.0, 100.0)]], ["standard_gauge"], subtypes=["rail"],
                     flags=[(0, "is_tunnel", 0.3, 0.7)])
        elev = lambda la, lo: 10.0 + 12.0 * np.exp(-(((np.asarray(lo) - FRAME.lon0) * 111320.0 * math.cos(math.radians(FRAME.lat0)) - 125.0) / 60.0) ** 2)
        box = roads.tile_bbox(0, 0)
        with unittest.mock.patch.object(railways, "TUNNELS_ON", False):
            self.assertEqual(railways.tunnel_hole_parts(FRAME, lambda k: f, elev, box), [])
        with unittest.mock.patch.object(railways, "TUNNELS_ON", True),                 unittest.mock.patch.object(railways, "cells_near", lambda *a, **k: [0]):
            got = railways.tunnel_hole_parts(FRAME, lambda k: f, elev, box)
        self.assertEqual(len(got), 1)
        fid, xy, z = got[0]
        self.assertAlmostEqual(float(z[0] - z[-1]), 0.0, delta=0.5, msg="a level floor between level portals")
        n, sq = 256, 1.0
        u = np.full((n, n), 10.0)
        iy, ix = np.mgrid[0:n, 0:n]
        x, y = ix * sq - n * sq / 2 + 128.0, iy * sq - n * sq / 2 + 128.0
        u = 10.0 + 12.0 * np.exp(-((x - 125.0) / 60.0) ** 2)
        mask = railways.tunnel_hole_mask(got, u, 128.0, 128.0, sq)
        self.assertEqual(mask.shape, u.shape)
        self.assertTrue(mask.any(), "a hole at a portal")
        self.assertFalse(mask[:, :20].any(), "none on open ground")

    def test_a_road_that_only_ends_at_the_track_does_not_cut_it(self):
        track = [(-50.0, 100.0), (300.0, 100.0)]
        hw = 1.75
        t_end = features([track, [(120.0, 20.0), (120.0, 99.0)]], ["standard_gauge", "service"], subtypes=["rail", "road"])
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [t_end], flat)
        ball = P[np.unique(T[np.asarray(M) == mats.index(railways.BALLAST)])]
        self.assertTrue(((ball[:, 0] > 120 - hw) & (ball[:, 0] < 120 + hw)).any(), "the ballast runs on past a road's end")
        cross = features([track, [(120.0, 20.0), (120.0, 180.0)]], ["standard_gauge", "service"], subtypes=["rail", "road"])
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [cross], flat)
        ball = P[np.unique(T[np.asarray(M) == mats.index(railways.BALLAST)])]
        self.assertFalse(((ball[:, 0] > 120 - hw) & (ball[:, 0] < 120 + hw)).any(), "a road across does cut it")

    def test_a_dead_end_gets_a_buffer_stop_a_joint_does_not(self):
        f = features([[(40.0, 100.0), (200.0, 100.0)]], ["standard_gauge"], subtypes=["rail"])
        rows = []
        railways.tile_mesh(FRAME, 0, 0, [f], flat, furniture=rows)
        buf = [r for r in rows if r[0] == "rrbuffer"]
        self.assertEqual(len(buf), 2, "one at each end")
        top = 10.0 + railways.RAIL_TOP_M
        for r in buf:
            self.assertAlmostEqual(r[3], top, delta=0.02, msg="at the rail heads' height")
            self.assertEqual(r[6], railways.BUFFER_HEIGHT)
        # the model's +Y runs into the stop: for the east end, the train comes from the west: +Y is +X, so +X is the right (south)
        east = max(buf, key=lambda r: r[1])
        self.assertAlmostEqual(east[1], 200.0 - railways.BUFFER_BACK_M, delta=0.6)
        self.assertAlmostEqual(east[4], 270.0, delta=0.5)
        joined = features([[(40.0, 100.0), (120.0, 100.0)], [(120.0, 100.0), (200.0, 100.0)]], ["standard_gauge"] * 2,
                          subtypes=["rail"] * 2)
        rows = []
        railways.tile_mesh(FRAME, 0, 0, [joined], flat, furniture=rows)
        self.assertTrue(all(abs(r[1] - 120.0) > 10 for r in rows if r[0] == "rrbuffer"), "none at a joint")
        with unittest.mock.patch.object(railways, "STATION_FURNITURE_ON", False):
            rows = []
            railways.tile_mesh(FRAME, 0, 0, [f], flat, furniture=rows)
        self.assertEqual(rows, [], "BNE_RAIL_FURNITURE=off")

    def test_a_footway_across_the_track_gets_panels_flush_with_the_rails(self):
        track = [(-50.0, 100.0), (300.0, 100.0)]
        f = features([track, [(120.0, 60.0), (120.0, 140.0)], [(60.0, 90.0), (200.0, 90.5)]],
                     ["standard_gauge", "footway", "footway"], subtypes=["rail", "road", "road"])
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], flat)
        conc = P[np.unique(T[np.asarray(M) == mats.index(railways.CONCRETE)])]
        top = 10.0 + railways.RAIL_TOP_M - 0.012
        panel = conc[(np.abs(conc[:, 0] - 120.0) < 2.5) & (np.abs(conc[:, 2] - top) < 0.003)]
        self.assertGreater(len(panel), 8, "panels at the footway's crossing")
        wide = float(panel[:, 1].max() - panel[:, 1].min())
        self.assertAlmostEqual(wide, railways.GAUGE_M + 2 * (railways.RAIL_HEAD + 2 * railways.WALK_PANEL_OUT_M), delta=0.05)
        far = conc[(np.abs(conc[:, 0] - 180.0) < 20.0) & (np.abs(conc[:, 2] - top) < 0.003)]
        self.assertEqual(len(far), 0, "a footway running beside the track makes none")
        rows = []
        railways.tile_mesh(FRAME, 0, 0, [f], flat, furniture=rows)
        signs = sorted((r for r in rows if r[0] == "rrwalk"), key=lambda r: r[2])
        self.assertEqual(len(signs), 2, "a warning sign at each side of the track")
        self.assertLess(signs[0][2], 100.0 - 2.0)
        self.assertGreater(signs[1][2], 100.0 + 2.0)
        self.assertEqual(signs[0][6], railways.WALK_SIGN_HEIGHT)

    def test_walk_signs_stand_on_the_ballast_not_under_an_embankment(self):
        track = [(-50.0, 100.0), (300.0, 100.0)]
        f = features([track, [(120.0, 60.0), (120.0, 140.0)]], ["standard_gauge", "footway"], subtypes=["rail", "road"])
        low = lambda xy: np.where(np.abs(xy[:, 1] - 100.0) < 2.0, 10.0, 5.0)     # the land 5 m under the track's bed
        rows = []
        railways.tile_mesh(FRAME, 0, 0, [f], low, furniture=rows)
        signs = [r for r in rows if r[0] == "rrwalk"]
        self.assertEqual(len(signs), 2)
        for r in signs:
            self.assertGreater(r[3], 10.0 + railways.BALLAST_H - 1.5, "on the ballast's slope, not on the land 5 m under it")

    def test_a_pedestrian_way_with_a_level_crossing_node_gets_the_crossing_devices(self):
        f = features([[(-50.0, 100.0), (300.0, 100.0)], [(120.0, 40.0), (120.0, 160.0)]],
                     ["standard_gauge", "pedestrian"], subtypes=["rail", "road"])
        lon, lat = FRAME.lon0 + 120.0 / (111320.0 * math.cos(math.radians(FRAME.lat0))), FRAME.lat0 + 100.0 / 111320.0
        f.__dict__["_rail_nodes"] = [(lon, lat, {"railway": "level_crossing", "crossing:barrier": "full"})]
        rows = railways.crossing_props(FRAME, 0, 0, [f], flat, False, None, "CZ")
        self.assertEqual(len(rows), 2, "a kit at each approach")
        self.assertTrue(all(r[0].startswith("rrgate") for r in rows), "gates, from the node's barrier tag")
        self.assertTrue(all(abs(r[1] - 120.0) < 8.0 for r in rows))
        self.assertTrue(rows[0][2] < 100.0 < rows[1][2] or rows[1][2] < 100.0 < rows[0][2], "one each side of the track")
        f2 = features([[(-50.0, 100.0), (300.0, 100.0)], [(120.0, 40.0), (120.0, 160.0)]],
                      ["standard_gauge", "pedestrian"], subtypes=["rail", "road"])
        self.assertEqual(railways.crossing_props(FRAME, 0, 0, [f2], flat, False, None, "CZ"), [], "no node, no devices")

    def test_a_short_rail_bridge_over_a_road_on_level_ground_is_a_level_crossing(self):
        f = features([[(-50.0, 100.0), (300.0, 100.0)], [(120.0, 20.0), (120.0, 180.0)]], ["standard_gauge", "primary"],
                     subtypes=["rail", "road"], flags=[(0, "is_bridge", 160.0 / 350.0, 180.0 / 350.0)])
        box = roads.tile_bbox(0, 0)
        with unittest.mock.patch.object(railways, "RAW_ELEV", lambda la, lo: np.full(np.shape(la), 344.0)):
            kinds = {k for _f, _c, k, _xy in railways.parts(FRAME, [f], box, clip=True)}
            self.assertEqual(kinds, {"ground"}, "level ground: no bridge")
            with unittest.mock.patch.object(railways, "LEVEL_BRIDGES_ON", False):
                self.assertIn("bridge", {k for _f, _c, k, _xy in railways.parts(FRAME, [f], box, clip=True)})

        def valley(la, lo):        # (the road 6 m under the track's ends: a real underpass)
            e, _n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return 344.0 - 6.0 * (np.abs(np.asarray(e) - 120.0) < 6.0)
        with unittest.mock.patch.object(railways, "RAW_ELEV", valley):
            self.assertIn("bridge", {k for _f, _c, k, _xy in railways.parts(FRAME, [f], box, clip=True)})

        def cut(la, lo):            # (the bridge's mapped ends down the cut's sides: Nachod's road 14, 2026-11-09)
            e, _n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return 344.0 - 4.0 * (np.abs(np.asarray(e) - 120.0) < 11.0)
        with unittest.mock.patch.object(railways, "RAW_ELEV", cut):
            self.assertIn("bridge", {k for _f, _c, k, _xy in railways.parts(FRAME, [f], box, clip=True)})

    def test_a_road_crossing_at_grade_couples_the_bed_as_the_flush_crossing(self):
        xy = np.c_[np.arange(0.0, 101.0, 2.0), np.zeros(51)]
        zb = np.full(51, 100.0)
        road = (np.array([[50.0, -20.0], [50.0, 20.0]]), np.array([100.5, 100.5]), 4.0)
        beside = (np.array([[0.0, 10.0], [100.0, 10.0]]), np.array([101.0, 101.0]), 3.0)
        self.assertEqual(railways.seam_lowered(xy, zb, [road, beside]), (0,), "a road beside the track is as it is")
        self.assertAlmostEqual(railways.SEAM_LOWER_M, railways.RAIL_TOP_M - railways.FLUSH_LIFT_M)
        z = railways.flush_to_plans(xy, zb, [road])
        self.assertAlmostEqual(float(z[25]), 100.5 + railways.FLUSH_LIFT_M - railways.RAIL_TOP_M, places=6)
        self.assertEqual(float(z[0]), 100.0)

    def test_a_footway_over_a_double_track_is_one_crossing(self):
        f = features([[(-50.0, 100.0), (300.0, 100.0)], [(-50.0, 104.5), (300.0, 104.5)], [(120.0, 60.0), (120.0, 150.0)]],
                     ["standard_gauge", "standard_gauge", "footway"], subtypes=["rail", "rail", "road"])
        rows = []
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], flat, furniture=rows)
        signs = sorted((r for r in rows if r[0] == "rrwalk"), key=lambda r: r[2])
        self.assertEqual(len(signs), 2, "one sign at each end of the double track, none between the tracks")
        self.assertLess(signs[0][2], 100.0 - 2.5)
        self.assertGreater(signs[1][2], 104.5 + 2.5)
        conc = P[np.unique(T[np.asarray(M) == mats.index(railways.CONCRETE)])]
        top = 10.0 + railways.RAIL_TOP_M - 0.012
        gap = conc[(np.abs(conc[:, 0] - 120.0) < 2.0) & (np.abs(conc[:, 1] - 102.25) < 0.5) & (np.abs(conc[:, 2] - top) < 0.01)]
        self.assertGreater(len(gap), 0, "a panel over the gap between the tracks")

    def test_a_path_running_along_a_track_is_no_crossing(self):
        rails = [(0, "standard_gauge", "ground", np.c_[np.arange(0.0, 200.0, 2.0), np.full(100, 100.0)])]
        ex = (0.0, 0.0, 256.0, 256.0)
        across = [(np.array([[101.0, 60.0], [101.0, 140.0]]), 1.5)]
        got = railways.walk_crossings(rails, across, [], [], ex)
        self.assertEqual(len(got), 1, "a path square to the track crosses it")
        shallow = [(np.array([[41.0, 80.0], [161.0, 120.0]]), 1.5)]       # 18 deg to the line
        self.assertEqual(railways.walk_crossings(rails, shallow, [], [], ex), [], "one 18 degrees to it runs along it")
        slanted = [(np.array([[61.0, 70.0], [141.0, 130.0]]), 1.5)]        # 37 deg, but leaves it
        self.assertEqual(len(railways.walk_crossings(rails, slanted, [], [], ex)), 1)
        hugging = [(np.array([[41.0, 94.0], [91.0, 96.0], [111.0, 104.0], [161.0, 106.0]]), 1.5)]
        self.assertEqual(railways.walk_crossings(rails, hugging, [], [], ex), [], "one that stays beside the track")
        with unittest.mock.patch.object(railways, "WALK_STRICT_ON", False):
            self.assertEqual(len(railways.walk_crossings(rails, hugging, [], [], ex)), 1, "BNE_RAIL_WALK_STRICT=off")

    def test_a_crossing_node_without_a_way_still_gets_panels_and_signs(self):
        f = features([[(-50.0, 100.0), (300.0, 100.0)]], ["standard_gauge"], subtypes=["rail"])
        lon, lat = FRAME.lon0 + 150.0 / (111320.0 * math.cos(math.radians(FRAME.lat0))), FRAME.lat0 + 100.0 / 111320.0
        f.__dict__["_rail_nodes"] = [(lon, lat, {"railway": "crossing"}), (lon + 0.0004, lat, {"railway": "level_crossing"})]
        rows = []
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], flat, furniture=rows)
        conc = P[np.unique(T[np.asarray(M) == mats.index(railways.CONCRETE)])]
        top = 10.0 + railways.RAIL_TOP_M - 0.012
        panel = conc[(np.abs(conc[:, 0] - 150.0) < 2.0) & (np.abs(conc[:, 2] - top) < 0.003)]
        self.assertGreater(len(panel), 8, "panels where OSM has a crossing node, on a track with no way to it")
        self.assertEqual(len([r for r in rows if r[0] == "rrwalk"]), 2)
        self.assertFalse(((conc[:, 0] > 150.0 + 40.0) & (np.abs(conc[:, 2] - top) < 0.003)).any(), "a level_crossing node is not one")

    def test_a_tile_past_the_vertex_budget_keeps_its_main_lines(self):
        long = [[(-50.0, 20.0 + 6.0 * k), (300.0, 20.0 + 6.0 * k)] for k in range(8)]
        short = [[(100.0, 120.0 + 2.0 * k), (130.0, 120.0 + 2.0 * k)] for k in range(8)]
        f = features(long + short, ["standard_gauge"] * 16, subtypes=["rail"] * 16)
        with unittest.mock.patch.object(railways, "TILE_VERTS_MAX", 25000):
            got = railways.tile_mesh(FRAME, 0, 0, [f], flat)
        self.assertIsNotNone(got, "not the whole tile's track gone")
        self.assertLessEqual(len(got[0]), 25000)
        steel = got[0][np.unique(got[1][np.asarray(got[4]) == got[3].index(railways.STEEL)])]
        self.assertGreater(float(steel[:, 0].max() - steel[:, 0].min()), 250.0, "the long lines stay")
        self.assertLess(float(((steel[:, 0] > 100) & (steel[:, 0] < 130)).sum()), 8 * 4 * 60, "the shortest were left out")

    def test_roads_and_trams_are_not_tracks(self):
        f = features([[(0.0, 50.0), (200.0, 50.0)], [(0.0, 80.0), (200.0, 80.0)]], ["residential", "tram"],
                     subtypes=["road", "rail"])
        self.assertIsNone(railways.tile_mesh(FRAME, 0, 0, [f], flat))

    def test_level_crossing_cuts_the_track(self):
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(120.0, 0.0), (120.0, 250.0)]], ["standard_gauge", "secondary"],
                     subtypes=["rail", "road"])
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], flat)
        drawn = np.array([m != railways.COLLIDER for m in mats])[np.asarray(M)]      # (the physics boxes run on across it)
        x = P[np.unique(T[drawn])][:, 0]
        hw = roads.road_specs(f)[1].width / 2
        self.assertFalse(((x > 120 - hw) & (x < 120 + hw)).any(), "nothing drawn on the road")

    def test_an_abandoned_line_has_no_track_and_a_disused_one_does(self):
        """The user, 2026-12-22 (GitHub #837, #1652, #498): an abandoned line's rails are gone. No track, no bridge deck, no
        gap in the sidewalks; the road plans' parts keep it (no plan moves); BNE_ABANDONED_RAILS=on draws it."""
        f = features([[(0.0, 60.0), (250.0, 60.0)], [(0.0, 120.0), (250.0, 120.0)]], ["standard_gauge"] * 2,
                     subtypes=["rail"] * 2, flags=[(0, "is_abandoned"), (0, "is_bridge", 0.4, 0.6), (1, "is_disused")])

        def ys(on):
            with mock.patch.object(railways, "ABANDONED_ON", on):
                mesh, decks = railways.tile_mesh(FRAME, 0, 0, [f], flat, return_decks=True)
                cuts = railways.walk_cut_lines(FRAME, [f], roads.tile_bbox(0, 0))
            y = mesh[0][np.unique(mesh[1])][:, 1]
            return [bool((abs(y - at) < 5.0).any()) for at in (60.0, 120.0)], len(decks), len(cuts)
        self.assertEqual(ys(False), ([False, True], 0, 1))
        on = ys(True)
        self.assertEqual(on[0], [True, True])
        self.assertEqual(on[1], 1)
        self.assertGreater(on[2], 1)
        self.assertEqual({fid for fid, *_ in railways.parts(FRAME, [f], roads.tile_bbox(0, 0))}, {"id000", "id001"})

    @mock.patch.object(railways, "ABANDONED_ON", True)
    def test_abandoned_lines_are_drawn_but_not_graded(self):
        """GitHub #706 / #837: an abandoned line's bed graded to a 2 % line cut walls into mountainsides. It gets no
        grading plan (the ground stays as it is) but is still drawn, worn, on the ground; a disused one is graded."""
        f = features([[(0.0, 60.0), (250.0, 60.0)], [(0.0, 120.0), (250.0, 120.0)], [(0.0, 180.0), (250.0, 180.0)]],
                     ["standard_gauge"] * 3, subtypes=["rail"] * 3, flags=[(1, "is_abandoned"), (2, "is_disused")])

        def hill(la, lo):           # (a mountainside across the lines: 30 %)
            y = np.asarray(FRAME.geodetic_to_enu(la, lo, 0.0)[1], np.float64)
            return 100.0 + 0.3 * y
        plans = railways.grade_plans(FRAME, [f], roads.tile_bbox(0, 0), hill)
        self.assertEqual(sorted({fid for fid, *_ in plans}), ["id000", "id002"], "the abandoned line not graded")
        P, T, *_ = railways.tile_mesh(FRAME, 0, 0, [f], lambda xy: 100.0 + 0.3 * xy[:, 1])
        y = P[np.unique(T)][:, 1]
        self.assertTrue(((y > 110.0) & (y < 130.0)).any(), "its track still drawn")

    def test_worn_lines_are_cut_across_a_motorway(self):
        """GitHub #918: an abandoned or disused line mapped across a motorway on the ground (the A20, its old beds
        under the carriageway) is cut there, so its bed no longer dips the motorway; a line in use is not; an
        abandoned line is cut at a trunk road too, a disused one is not."""
        f = features([[(0.0, 60.0), (250.0, 60.0)], [(0.0, 100.0), (250.0, 100.0)], [(0.0, 140.0), (250.0, 140.0)],
                      [(0.0, 200.0), (250.0, 200.0)], [(0.0, 230.0), (250.0, 230.0)],
                      [(120.0, 0.0), (120.0, 180.0)], [(60.0, 190.0), (60.0, 250.0)]],
                     ["standard_gauge"] * 5 + ["motorway", "trunk"], subtypes=["rail"] * 5 + ["road"] * 2,
                     flags=[(1, "is_disused"), (2, "is_abandoned"), (3, "is_abandoned"), (4, "is_disused")])
        rails = railways.parts(FRAME, [f], roads.tile_bbox(0, 0))
        hw = roads.STYLE["motorway"][0] / 2

        def over(fid, x):
            return any(((xy[:, 0] > x - hw) & (xy[:, 0] < x + hw)).any() for i, _c, k, xy in rails if i == fid)
        self.assertTrue(over("id000", 120.0), "a line in use keeps its track (a missing bridge is another matter)")
        self.assertFalse(over("id001", 120.0), "a disused line cut at the motorway")
        self.assertFalse(over("id002", 120.0), "an abandoned line cut at the motorway")
        self.assertFalse(over("id003", 60.0), "an abandoned line cut at a trunk road")
        self.assertTrue(over("id004", 60.0), "a disused line kept at a trunk road (its level crossing)")
        self.assertEqual(len([1 for i, *_ in rails if i == "id002"]), 2, "both sides of the motorway kept")
        self.assertEqual(railways._cut_worn_at_motorways(rails, {}, []), rails)

    def test_worn_lines_cut_at_every_road_with_the_lifecycle_switch(self):
        """The road revamp's R1 (BNE_RAIL_LIFECYCLE): a disused or abandoned line is cut at a residential street too;
        a line in use is not; off, as before (kept at the street)."""
        f = features([[(0.0, 60.0), (250.0, 60.0)], [(0.0, 100.0), (250.0, 100.0)], [(0.0, 140.0), (250.0, 140.0)],
                      [(120.0, 0.0), (120.0, 180.0)]],
                     ["standard_gauge"] * 3 + ["residential"], subtypes=["rail"] * 3 + ["road"],
                     flags=[(1, "is_disused"), (2, "is_abandoned")])
        hw = roads.STYLE["residential"][0] / 2

        def over(rails, fid, x):
            return any(((xy[:, 0] > x - hw) & (xy[:, 0] < x + hw)).any() for i, _c, k, xy in rails if i == fid)
        rails = railways.parts(FRAME, [f], roads.tile_bbox(0, 0))
        self.assertTrue(over(rails, "id001", 120.0) and over(rails, "id002", 120.0), "off: kept at a street")
        cut = {1: frozenset(roads.STYLE), 2: frozenset(roads.STYLE)}
        with mock.patch.object(railways, "RAIL_LIFECYCLE", True), mock.patch.object(railways, "WORN_CUT_CLASSES", cut):
            rails = railways.parts(FRAME, [f], roads.tile_bbox(0, 0))
        self.assertTrue(over(rails, "id000", 120.0), "a line in use keeps its track")
        self.assertFalse(over(rails, "id001", 120.0), "a disused line cut at the street")
        self.assertFalse(over(rails, "id002", 120.0), "an abandoned line cut at the street")

    def test_heritage_lines_keep_their_crossings_with_the_lifecycle_switch(self):
        """The road revamp's R1h: a worn heritage line (usage=tourism, railway:preserved=yes) keeps its level crossing
        at a street with BNE_RAIL_LIFECYCLE (cut only where 1.9.0 cut worn lines: a motorway); a plain disused line
        is cut; the street track rails.py lays follows the same rule."""
        f = features([[(0.0, 60.0), (250.0, 60.0)], [(0.0, 100.0), (250.0, 100.0)], [(0.0, 140.0), (250.0, 140.0)],
                      [(0.0, 220.0), (250.0, 220.0)], [(120.0, 0.0), (120.0, 180.0)], [(60.0, 200.0), (60.0, 250.0)]],
                     ["standard_gauge"] * 4 + ["residential", "motorway"], subtypes=["rail"] * 4 + ["road"] * 2,
                     flags=[(0, "is_disused"), (1, "is_disused"), (2, "is_disused"), (3, "is_disused")])
        f.attrs["osm_usage"] = np.array([None, "tourism", None, "tourism", None, None], object)
        f.attrs["osm_railway:preserved"] = np.array([None, None, "yes", None, None, None], object)
        hw = roads.STYLE["residential"][0] / 2

        def over(rails, fid, x, h=hw):
            return any(((xy[:, 0] > x - h) & (xy[:, 0] < x + h)).any() for i, _c, k, xy in rails if i == fid)
        cut = {1: frozenset(roads.STYLE), 2: frozenset(roads.STYLE)}
        with mock.patch.object(railways, "RAIL_LIFECYCLE", True), mock.patch.object(railways, "WORN_CUT_CLASSES", cut):
            rails = railways.parts(FRAME, [f], roads.tile_bbox(0, 0))
        self.assertFalse(over(rails, "id000", 120.0), "a disused line cut at the street")
        self.assertTrue(over(rails, "id001", 120.0), "usage=tourism: its level crossing kept")
        self.assertTrue(over(rails, "id002", 120.0), "railway:preserved=yes: kept")
        self.assertFalse(over(rails, "id003", 60.0, roads.STYLE["motorway"][0] / 2), "still cut at a motorway")
        self.assertEqual(railways._cut_worn_at_motorways(rails, {}, [], {"id001"}), rails)
        rails_off = railways.parts(FRAME, [f], roads.tile_bbox(0, 0))
        self.assertTrue(all(over(rails_off, fid, 120.0) for fid in ("id000", "id001", "id002")), "off: as before")

    def test_short_tunnel_under_a_road_is_track_and_abandoned_lines_are_worn(self):
        """The line under a road bridge tagged is_tunnel for 12 m (OSM's habit) is track; a long tunnel is left out;
        an abandoned line beside it is drawn worn (Joensuu, 2026-10-25; the user, 2026-10-27: abandoned lines shown,
        grown over)."""
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(0.0, 110.0), (250.0, 110.0)], [(0.0, 150.0), (250.0, 150.0)]],
                     ["standard_gauge", "unknown", "standard_gauge"], subtypes=["rail"] * 3,
                     flags=[(0, "is_tunnel", 0.46, 0.51), (1, "is_abandoned"), (2, "is_tunnel", 0.2, 0.8)])
        worn = {}
        rails = railways.parts(FRAME, [f], roads.tile_bbox(0, 0), worn=worn)
        got = [(fid, kind, float(np.ptp(xy[:, 0]))) for fid, _c, kind, xy in rails]
        self.assertEqual(sorted(g[0] for g in got), ["id000", "id001", "id002", "id002"])
        self.assertEqual(worn, {"id001": 2}, "the abandoned line worn")
        self.assertEqual([c for fid, c, *_ in rails if fid == "id001"], ["standard_gauge"])
        self.assertAlmostEqual([g[2] for g in got if g[0] == "id000"][0], 250.0, 0, "track through the short tunnel")
        self.assertLess(max(g[2] for g in got if g[0] == "id002"), 60.0, "a long tunnel left out")

    def test_level_crossing_rails_meet_the_road_on_gentle_ramps(self):
        """The rails' top is flush with the road where the track crosses it (they stood 0.6 m over it at its edge), and
        the track ramps back to its own height at 1.7 %."""
        s = np.arange(0.0, 200.0, 2.0)
        zb = np.full(len(s), 10.0)
        blk = (s >= 96) & (s <= 104)
        z = railways._flush(s, zb, blk, np.full(int(blk.sum()), 10.0))
        top = z + railways.RAIL_TOP_M
        np.testing.assert_allclose(top[blk], 10.0 + railways.FLUSH_LIFT_M)
        self.assertLessEqual(float(np.abs(np.diff(z) / np.diff(s)).max()), railways.FLUSH_GRADE + 1e-9)
        self.assertEqual(float(z[0]), 10.0, "its own height away from the road")
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [features([[(0.0, 100.0), (250.0, 100.0)],
                                                                       [(120.0, 0.0), (120.0, 250.0)]],
                                                                      ["standard_gauge", "secondary"],
                                                                      subtypes=["rail", "road"])], flat)
        rails = P[np.unique(T[M == mats.index(railways.STEEL)])]
        edge = rails[np.abs(rails[:, 0] - 120.0) < 8.0]
        self.assertTrue(len(edge))
        self.assertLess(float(edge[:, 2].max()), flat(edge[:1, :2])[0] + railways.FLUSH_LIFT_M + 0.08, "flush")

    def test_level_crossing_kits_face_each_approach(self):
        """A secondary road's crossing gets a gate at each approach, on the kerb side of the traffic before the track,
        facing it; a residential street's a cross; an abandoned line's none."""
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(120.0, 0.0), (120.0, 250.0)], [(40.0, 0.0), (40.0, 250.0)],
                      [(0.0, 180.0), (250.0, 180.0)]],
                     ["standard_gauge", "secondary", "residential", "unknown"], subtypes=["rail", "road", "road", "rail"],
                     flags=[(3, "is_abandoned")])
        rows = railways.crossing_props(FRAME, 0, 0, [f], lambda xy: np.full(len(xy), 10.0))
        gates = [r for r in rows if r[0].startswith("rrgate")]
        crosses = [r for r in rows if r[0].startswith("rrcross")]
        self.assertEqual(len(gates), 2, rows)
        self.assertEqual(len(crosses), 2, rows)
        for g, x, y, z, yaw, *_ in gates:
            self.assertGreater(abs(y - 100.0), 3.0, "before the track")
            self.assertLess(abs(y - 100.0), 8.0)
            # (the kerb side: right of the traffic heading for the track; its local +x points there)
            travel = np.array([0.0, 1.0 if y < 100.0 else -1.0])
            right = np.array([travel[1], -travel[0]])
            self.assertGreater((x - 120.0) * right[0], 0.0, "on the right of the traffic")
            ux = np.array([math.cos(math.radians(yaw)), math.sin(math.radians(yaw))])
            np.testing.assert_allclose(ux, right, atol=1e-6)
            self.assertEqual(z, 10.0)
        left = railways.crossing_props(FRAME, 0, 0, [f], lambda xy: np.full(len(xy), 10.0), left_hand=True)
        self.assertTrue(all(r[0].endswith("_l") for r in left if r[0].startswith("rrgate")))

    def test_a_double_track_is_one_crossing_beside_the_drawn_road(self):
        """GitHub #667, #1428: one device per approach before the outer tracks, off the road at its drawn (town) width."""
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(0.0, 104.5), (250.0, 104.5)], [(120.0, 0.0), (120.0, 250.0)]],
                     ["standard_gauge", "standard_gauge", "secondary"], subtypes=["rail", "rail", "road"])
        flat = lambda xy: np.zeros(len(xy))       # noqa: E731
        town = lambda la, lo: np.ones(len(la), bool)    # noqa: E731
        for urban in (None, town):
            width = roads.road_specs(f, urban)[2].width
            rows = railways.crossing_props(FRAME, 0, 0, [f], flat, urban=urban)
            self.assertEqual(len(rows), 2, rows)
            for r in rows:
                self.assertFalse(97.0 < r[2] < 107.5, "never between the tracks")
                self.assertGreater(abs(r[1] - 120.0), width / 2 + 1.0, "beside the carriageway")

    def test_a_motorway_has_no_level_crossing(self):
        """GitHub #1777: Interstate 94 over a line with no bridge in the map had gates across it."""
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(120.0, 0.0), (120.0, 250.0)]], ["standard_gauge", "motorway"],
                     subtypes=["rail", "road"])
        self.assertEqual(railways.crossing_props(FRAME, 0, 0, [f], lambda xy: np.zeros(len(xy))), [])

    def test_light_rail_crossings_only_with_data(self):
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(120.0, 0.0), (120.0, 250.0)]], ["light_rail", "secondary"],
                     subtypes=["rail", "road"])
        ground = lambda xy: np.zeros(len(xy))     # noqa: E731
        self.assertEqual(railways.crossing_props(FRAME, 0, 0, [f], ground), [], "a street's light rail: none")
        rows = railways.crossing_props(FRAME, 0, 0, [f], ground, kits=lambda p, c: "gate")
        self.assertEqual(len(rows), 2, "the inventory says gates")

    def test_osm_railway_tags_decide_when_known(self):
        """The weekly rail file's OSM values (railtags.py): proposed out whatever Overture's class, disused worn, a
        gauge in mm; a crossing node's devices."""
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(0.0, 120.0), (250.0, 120.0)], [(0.0, 140.0), (250.0, 140.0)]],
                     ["standard_gauge", "standard_gauge", "unknown"], subtypes=["rail"] * 3)
        f.attrs["osm_railway"] = np.array(["proposed", "disused", "rail"], object)
        f.attrs["osm_gauge"] = np.array([None, None, "1520"], object)
        self.assertIsNone(railways.drawn(f, 0))
        self.assertEqual(railways.drawn(f, 1), ("standard_gauge", 1))
        self.assertEqual(railways.drawn(f, 2), ("standard_gauge", 0))
        self.assertAlmostEqual(railways.osm_gauge(f, 2), 1.52)
        self.assertEqual(railways.osm_kit_of({"railway": "level_crossing", "crossing:barrier": "half"}), "gate")
        self.assertEqual(railways.osm_kit_of({"railway": "level_crossing", "crossing:light": "yes"}), "flash")
        self.assertEqual(railways.osm_kit_of({"crossing:barrier": "no", "crossing:light": "no"}), "cross")
        self.assertIsNone(railways.osm_kit_of({"railway": "level_crossing"}), "no word: the road class's")

    def test_rail_trail_is_not_drawn(self):
        """An abandoned line that is now a road or path (OSM railway=abandoned + highway=*: the Via Verda d'Alcoi,
        GitHub #1103) has no rails; an abandoned line with no highway tag stays drawn, worn."""
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(0.0, 120.0), (250.0, 120.0)], [(0.0, 140.0), (250.0, 140.0)]],
                     ["standard_gauge"] * 3, subtypes=["rail"] * 3)
        f.attrs["osm_railway"] = np.array(["abandoned", "abandoned", "rail"], object)
        f.attrs["osm_highway"] = np.array(["track", None, "service"], object)
        self.assertIsNone(railways.drawn(f, 0))
        self.assertEqual(railways.drawn(f, 1), ("standard_gauge", 2))
        self.assertEqual(railways.drawn(f, 2), ("standard_gauge", 0), "a street running track in use is drawn")

    def test_drawn_follows_columns_added_after_a_first_ask(self):
        """drawn() keeps a layer's answers (earthfast.rail_drawn_cols) only while its columns are the same: the OSM
        tags railtags.py attaches later, or a new flags table, decide the next ask."""
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(0.0, 120.0), (250.0, 120.0)]], ["standard_gauge", "tram"],
                     subtypes=["rail"] * 2)
        self.assertEqual(railways.drawn(f, 0), ("standard_gauge", 0))
        self.assertIsNone(railways.drawn(f, 1))
        self.assertEqual(railways.drawn(f, 1, bridges=True), ("tram", 0), "a tram's bridges")
        f.attrs["osm_railway"] = np.array(["abandoned", "tram"], object)
        self.assertEqual(railways.drawn(f, 0), ("standard_gauge", 2))
        self.assertIsNone(railways.drawn(f, 1))
        f.rules["flags"] = railways.mapgeom.rule_table([(0, "is_under_construction", (0.0, 0.75))], "text")
        self.assertIsNone(railways.drawn(f, 0), "most of it under construction")

    def test_proposed_and_unbuilt_lines_are_not_drawn(self):
        """Overture's "unknown" rail with no abandoned or disused flag is OpenStreetMap's railway=proposed or
        construction (Link Union Station across US-101, 2026-10-27); a line under construction neither."""
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(0.0, 120.0), (250.0, 120.0)], [(0.0, 140.0), (250.0, 140.0)],
                      [(0.0, 160.0), (250.0, 160.0)]],
                     ["unknown", "standard_gauge", "unknown", "standard_gauge"], subtypes=["rail"] * 4,
                     flags=[(1, "is_under_construction"), (2, "is_disused"), (3, "is_disused")])
        # Even if OSM tags the way as "rail", an under-construction line must not be drawn
        f.attrs["osm_railway"] = np.array([None, "rail", "disused", "disused"], object)
        worn = {}
        got = sorted({fid for fid, *_ in railways.parts(FRAME, [f], roads.tile_bbox(0, 0), worn=worn)})
        self.assertEqual(got, ["id002", "id003"])
        self.assertEqual(worn, {"id002": 1, "id003": 1})

    def test_abandoned_line_loses_some_sleepers_the_same_in_every_tile(self):
        xy = np.c_[np.arange(0.0, 60.0, 2.0), np.zeros(30)]
        s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
        u = np.tile([0.0, 1.0], (30, 1))
        top = np.zeros(30)
        full = railways._sleepers(s, xy, u, top, 0, 29)[0]
        some = railways._sleepers(s, xy, u, top, 0, 29, railways.SLEEPERS_GONE[2])[0]
        part = railways._sleepers(s, xy, u, top, 10, 29, railways.SLEEPERS_GONE[2])[0]
        self.assertTrue(0.55 * len(full) < len(some) < 0.85 * len(full), (len(some), len(full)))
        np.testing.assert_allclose(some[some[:, 0] >= s[10]], part, err_msg="a tile's run keeps the same ones")

    def test_short_piece_on_its_own_is_left_out(self):
        f = features([[(0.0, 100.0), (120.0, 100.0)], [(120.0, 100.0), (250.0, 100.0)], [(50.0, 130.0), (62.0, 130.0)]],
                     ["standard_gauge"] * 3, subtypes=["rail"] * 3)
        got = sorted(fid for fid, *_ in railways.parts(FRAME, [f], roads.tile_bbox(0, 0)))
        self.assertEqual(got, ["id000", "id001"], "the 12 m stub goes, two short joined pieces of a line stay")

    def test_road_high_over_the_track_does_not_cut_it(self):
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(120.0, 0.0), (120.0, 250.0)]], ["standard_gauge", "secondary"],
                     subtypes=["rail", "road"])

        def cutting(xy):            # the track 7 m down a cutting, the road on its own level over it
            return np.where(np.abs(xy[:, 1] - 100.0) < 12.0, 10.0, 17.0)
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], cutting)
        x = P[np.unique(T[M == 2])][:, 0]
        self.assertTrue(((x > 115) & (x < 125)).any(), "the rails go on under the road")

    def test_bed_smooths_bumps_but_follows_hills(self):
        s = np.arange(0.0, 400.0, railways.STEP_M)
        z = 0.05 * s + 0.4 * np.sin(s / 3.0)
        zb = railways.bed_heights(z)
        mid = slice(20, -20)
        self.assertLess(np.abs(zb - 0.05 * s)[20:-20].max(), 0.1, "the bumps gone")
        self.assertLess(np.abs(zb - 0.05 * s).max(), 0.3, "the grade kept to the ends")

    def _bed(self, f, ground):
        rails = railways.parts(FRAME, [f], roads.tile_bbox(0, 0))
        prof = railways.profile(rails, ground)
        return rails, prof

    def _line(self, ground):
        f = features([[(-400.0, 100.0), (100.0, 100.0)], [(100.0, 100.0), (150.0, 100.0)],
                      [(150.0, 100.0), (640.0, 100.0)]], ["standard_gauge"] * 3, subtypes=["rail"] * 3,
                     flags=[(1, "is_bridge")])
        rails, prof = self._bed(f, ground)
        pts = np.concatenate([xy for *_, xy in rails])
        z = np.concatenate([zb for zb, _ in prof])
        o = np.argsort(pts[:, 0])
        return f, pts[o, 0], z[o]

    def test_a_deck_up_a_steep_line_does_not_lift_the_track_below(self):
        """GitHub #1051, Andermatt: a rack railway climbing ~10 % from the station to a bridge up the slope; the deck's
        height, carried down the track at GRADE, stood the station's tracks 14 m over their own ground. A deck at its
        line's level lifts nothing: the track below keeps its own bed."""
        def slope(xy):          # level to x = -100 (the station), then 10 % up
            return 1000.0 + 0.10 * np.maximum(xy[:, 0] + 100.0, 0.0)
        f, x, z = self._line(slope)
        ground = slope(np.c_[x, np.zeros(len(x))])
        station = x < -150
        self.assertLess(float(np.abs(z[station] - ground[station]).max()), 0.5, "the station on its own ground")

    def test_a_bridge_end_down_a_deep_bank_does_not_lift_the_line(self):
        """GitHub #1384, Findlay OH: a short rail bridge over a stream 11 m down its banks, its mapped west end in the
        channel, the line at grade on the floodplain either side. The deck stands at the banks' level; the bed read at
        that end (in the channel) is 11 m under it, and that 11 m was run out on top of the track's own level for
        hundreds of metres: an embankment 8-11 m high. The track keeps its ground; only the deck spans the stream."""
        def channel(xy):            # level at 10 m, an 11 m deep stream bed from x = 92 to 112 (the bridge: 100-150)
            return np.where((xy[:, 0] > 92) & (xy[:, 0] < 112), -1.0, 10.0)
        f, x, z = self._line(channel)
        ground = channel(np.c_[x, np.zeros(len(x))])
        line = (x < 80) | (x > 160)
        self.assertLess(float(np.abs(z[line] - ground[line]).max()), 0.5, "the track on its own ground")
        self.assertLess(float(z.max()), 10.0 + 0.5, "nothing over the banks' level")
        deck = (x >= 112) & (x <= 150)
        self.assertGreater(float(z[deck].min()), 9.0, "the deck at the banks' level over the stream")

    def test_bridge_over_a_dip_keeps_the_line_level(self):
        """A short bridge over a stream or an underpass road (the ground 3 m down under it): the deck straight at the
        line's height, no ramps (a 6 m clearance stood an 8 m culvert's track 6.8 m up on 4.5 m ramps, 2026-10-25)."""
        def dip(xy):
            return np.where((xy[:, 0] > 112) & (xy[:, 0] < 138), 7.0, 10.0)
        f, x, z = self._line(dip)
        self.assertLess(np.abs(z - 10.0).max(), 0.05, "on the ground's level everywhere, the bridge too")
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], dip)
        piers = P[np.unique(T[M == 1])]
        self.assertTrue(((piers[:, 2] < 7.0) & (piers[:, 0] > 100) & (piers[:, 0] < 150)).any(),
                        "a pier down to the stream bed")

    def test_bridge_ends_down_a_cutting_take_the_tracks_level(self):
        """The Abbey Line over the M1 near Bricket Wood (the user's screenshot, 2026-10-31): the track level on both
        sides, the mapped bridge's ends part way down the motorway cutting's slopes. The deck at the track's level, not
        laid between those low ends (it blocked the motorway)."""
        def cutting(xy):            # the track at 10 m, the cutting 6 m deep: its floor 50 m wide, its slopes 15 m
            return 10.0 - 6.0 * np.clip((40.0 - np.abs(xy[:, 0] - 125.0)) / 15.0, 0.0, 1.0)
        f, x, z = self._line(cutting)                       # (the bridge from 100 to 150: its ends at 5 m)
        deck = (x >= 100) & (x <= 150)
        self.assertLess(cutting(np.array([[100.0, 100.0]]))[0], 5.5, "(the mapped ends down the slopes)")
        self.assertGreater(float(z[deck].min()), 10.0 - railways.GRADE * railways.APPROACH_REACH_M, "the deck up")
        self.assertLess(float(z.max()), 10.0 + 0.05, "not over the track's own level")
        dz = np.abs(np.diff(z)) / np.maximum(np.diff(x), 1e-9)
        self.assertLessEqual(dz[np.diff(x) > 0.5].max(), railways.GRADE + 1e-6, "no step at the deck's ends")

    def test_a_hillside_on_from_the_bridge_does_not_raise_it(self):
        """The ground rising on from a bridge's ends without levelling out (the line climbs a hillside there): no
        level the track holds, the deck stays at its ends' ground."""
        def valley(xy):             # 8 % slopes up from the bridge's ends, a dip under it
            x = xy[:, 0]
            return np.where(x < 100, 10.0 + 0.08 * (100 - x), np.where(x > 150, 10.0 + 0.08 * (x - 150), 7.0))
        self.assertEqual(railways.approach_levels(np.array([[100.0, 100.0], [150.0, 100.0]]), valley), (None, None))

    @unittest.skipUnless(hasattr(fast._ef, "rail_deck_room"), "needs earthfast rail_deck_room")
    def test_a_track_keeps_its_level_over_a_deep_cutting(self):
        """8.4 m from the track down to a motorway's cutting under a bridge mapped down in it (GitHub #1761): the track
        lies as high past both ends, so the deck runs on at that level; as high past one end alone, it does not."""
        def cutting(xy):
            return np.where((xy[:, 0] > 98.0) & (xy[:, 0] < 152.0), 1.6, 10.0)

        def cliff(xy):
            return np.where(xy[:, 0] > 98.0, 1.6, 10.0)
        _f, x, z = self._line(cutting)
        deck = (x >= 100) & (x <= 150)
        self.assertGreater(float(z[deck].min()), 10.0 - railways.GRADE * railways.APPROACH_REACH_M)
        self.assertLess(float(z.max()), 10.05)
        bridge = np.array([[100.0, 100.0], [150.0, 100.0]])
        (a, _ra), (b, _rb) = railways.approach_levels(bridge, cutting)
        self.assertEqual((a, b), (10.0, 10.0), "the dip under it reads the same deck")
        self.assertEqual(railways.approach_levels(bridge, cliff), (None, None))
        _f, x, z = self._line(cliff)
        self.assertLess(float(z[x > 140].max()), 10.0 - 5.0, "no raise from one end alone")

    @unittest.skipUnless(hasattr(fast._ef, "rail_lowest_limits"), "needs earthfast rail_lowest_limits")
    def test_the_lowest_limit_near_each_point(self):
        """lowest_limits: the lowest of the height limits limit_near finds at each point, asked for all at once."""
        rng = np.random.default_rng(7)
        limits = [(np.cumsum(rng.uniform(-30.0, 30.0, (n, 2)), axis=0) + rng.uniform(-150.0, 150.0, 2), float(h))
                  for n, h in zip(rng.integers(1, 9, 60), rng.uniform(2.0, 5.0, 60))]
        limits += [(np.array([[0.0, 0.0], [0.0, 0.0]]), 1.5), (np.array([[200.0, 0.0], [260.0, 0.0]]), 3.0)]
        pts = np.concatenate([rng.uniform(-200.0, 200.0, (400, 2)), [[230.0, railways.LIMIT_NEAR_M], [230.0, 4.001], [2.0, 2.0]]])
        want = [min([h for xy, h in limits if railways.limit_near([(xy, h)], p)], default=float("inf")) for p in pts]
        self.assertTrue(np.isfinite(want).any() and np.isinf(want).any())
        self.assertEqual(want[-3:-1], [3.0, float("inf")])
        self.assertEqual(railways.lowest_limits(limits, pts), want)
        with mock.patch.object(fast, "_ef", object()):      # (an older module: a call each)
            self.assertEqual(railways.lowest_limits(limits, pts[-20:]), want[-20:])
        self.assertEqual(railways.lowest_limits([], pts[:2]), [float("inf")] * 2)

    @unittest.skipUnless(hasattr(fast._ef, "rail_deck_room"), "needs earthfast rail_deck_room")
    def test_a_long_viaduct_clears_the_road_under_it(self):
        """A 700 m viaduct on flat ground over a road half way (GitHub #1789, 1.5 m over Interstate 95): up over it at the
        track's grade, its ends where they were; a 40 m bridge there rises no more than its grade allows."""
        for x0, x1 in ((-250.0, 450.0), (80.0, 120.0)):
            f = features([[(-700.0, 100.0), (x0, 100.0)], [(x0, 100.0), (x1, 100.0)], [(x1, 100.0), (900.0, 100.0)],
                          [(100.0, -300.0), (100.0, 500.0)]], ["standard_gauge"] * 3 + ["motorway"],
                         subtypes=["rail"] * 3 + ["road"], flags=[(1, "is_bridge")])
            box = (-300.0, -300.0, 500.0, 500.0)
            rails = railways.parts(FRAME, [f], box)
            was = np.concatenate([zb for zb, _zg in railways.profile(rails, flat)])
            z = railways.clear_roads(FRAME, [f], box, rails, flat, was)
            xy = np.concatenate([r[3] for r in rails])
            deck = np.concatenate([np.full(len(r[3]), r[2] == "bridge") for r in rails])
            np.testing.assert_array_equal(z[~deck], was[~deck])
            top = float(z[deck & (np.abs(xy[:, 0] - 100.0) <= 5.0)].min())
            need = 10.0 + railways.OVER_ROAD_CLEAR_M + railways.DECK_D - railways.BALLAST_H
            self.assertAlmostEqual(top, min(need, 10.0 + railways.GRADE * (100.0 - x0)), delta=0.11)
            order = np.argsort(xy[deck][:, 0])
            on = z[deck][order]
            run = np.maximum(np.diff(xy[deck][order][:, 0]), 1e-9)
            self.assertLessEqual(float((np.abs(np.diff(on)) - railways.GRADE * run).max()), 1e-6)
            self.assertAlmostEqual(float(on[0]), 10.0, delta=0.01)

    def test_piers_stand_beside_a_road_under_the_bridge_on_the_ground(self):
        """A rail bridge over a road in a 5 m dip: no pier in the road's lanes, every pier's foot under the ground at
        all its corners (one stood in the lanes, one hung in the air, 2026-10-25)."""
        f = features([[(-300.0, 100.0), (60.0, 100.0)], [(60.0, 100.0), (190.0, 100.0)],
                      [(190.0, 100.0), (500.0, 100.0)], [(125.0, -100.0), (125.0, 300.0)]],
                     ["standard_gauge"] * 3 + ["secondary"], subtypes=["rail"] * 3 + ["road"], flags=[(1, "is_bridge")])

        def dip(xy):                # the ground falling 5 m to the road over 40 m either side of it
            return 10.0 - 5.0 * np.clip(1.0 - np.abs(xy[:, 0] - 125.0) / 40.0, 0.0, 1.0)
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], dip)
        con = P[np.unique(T[M == 1])]
        low = con[con[:, 2] < 8.5]          # the piers' feet (the deck's underside: 10 + BALLAST_H - DECK_D = 8.9)
        self.assertTrue(len(low), "piers there")
        hw = roads.road_specs(f)[3].width / 2
        self.assertFalse((np.abs(low[:, 0] - 125.0) < hw + 0.5).any(), "none in the road")
        self.assertTrue((low[:, 2] <= dip(low[:, :2]) - railways.PIER_FOOT_M + 1e-6).all(), "all in the ground")

    def test_a_pier_site_on_a_street_under_the_bridge_moves_off_it_and_its_footway(self):
        """The North London line over Caledonian Road (the user's report, London 2026-11-12): a long embankment piece
        mapped as a bridge, its pier every PIER_EVERY from the piece's start; the one that fell on the street stood on
        its kerb (the level crossings' list, which the pier test read, has no road under a bridge). The site moves along
        the deck off the street and the footway beside it."""
        f = features([[(-300.0, 100.0), (0.0, 100.0)], [(0.0, 100.0), (300.0, 100.0)],
                      [(100.0, -100.0), (100.0, 300.0)], [(108.0, -100.0), (108.0, 300.0)]],
                     ["standard_gauge", "standard_gauge", "primary", "footway"],
                     subtypes=["rail", "rail", "road", "road"], flags=[(1, "is_bridge")])

        def embankment(xy):          # the line 6 m up, the street in the dip under it
            return 10.0 - 6.0 * np.clip(1.0 - np.abs(xy[:, 0] - 100.0) / 30.0, 0.0, 1.0)
        oa, ob, half = railways.pier_obstacles(FRAME, [f], roads.tile_bbox(0, 0))
        self.assertTrue(len(oa), "the street and the footway are obstacles")
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], embankment)
        con = P[np.unique(T[M == 1])]
        feet = con[con[:, 2] < 4.5]                 # the piers' feet (the deck's underside is far over them)
        self.assertTrue(len(feet), "the pier is moved, not left out")
        street = roads.road_specs(f)[2].width / 2
        clear = street + railways.PIER_ROAD_M
        self.assertFalse((np.abs(feet[:, 0] - 100.0) < clear).any(), "none on the street or its kerb")
        self.assertFalse((np.abs(feet[:, 0] - 108.0) < 1.0 + railways.PIER_ROAD_M).any(), "none on the footway")

    def test_no_pier_stands_in_a_road_tunnel_near_its_portal(self):
        """Baltimore's Harbor Tunnel: a pier of the track over its portal went down through the roof into the lanes."""
        f = features([[(-300.0, 100.0), (0.0, 100.0)], [(0.0, 100.0), (300.0, 100.0)], [(100.0, -200.0), (100.0, 110.0)]],
                     ["standard_gauge", "standard_gauge", "primary"], subtypes=["rail", "rail", "road"],
                     flags=[(1, "is_bridge"), (2, "is_tunnel")])
        oa, ob, half = railways.pier_obstacles(FRAME, [f], roads.tile_bbox(0, 0))
        y = np.r_[oa[:, 1], ob[:, 1]]
        self.assertTrue(((y > 69.0) | (y < -159.0)).all(), "only near the portals")
        self.assertGreater(half.min(), roads.tunnel_specs(f)[2].width / 2)
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], lambda xy: np.where(np.abs(xy[:, 0] - 150) < 149, 0.0, 10.0))
        feet = P[np.unique(T[M == 1])]
        feet = feet[feet[:, 2] < 1.0]
        self.assertTrue(len(feet), "piers there")
        self.assertFalse((np.abs(feet[:, 0] - 100.0) < roads.tunnel_specs(f)[2].width / 2).any(), "none in the tunnel")

    def test_ground_through_a_deck_raises_it_on_gentle_ramps(self):
        """Ground under a bridge's middle higher than its ends (bad data, or a ridge): the deck over it, the line
        climbing to it at GRADE at most and back down to the ground past the ramps."""
        def hump(xy):
            return np.where((xy[:, 0] > 120) & (xy[:, 0] < 130), 11.0, 10.0)
        f, x, z = self._line(hump)
        deck = (x > 120) & (x < 130)
        self.assertGreaterEqual(z[deck].min(), 11.0 - 1e-6)
        dz = np.abs(np.diff(z)) / np.maximum(np.diff(x), 1e-9)
        self.assertLessEqual(dz[np.diff(x) > 0.5].max(), railways.GRADE + 1e-6)
        self.assertAlmostEqual(float(z[x < -300].max()), 10.0, 1, "back on the ground past the ramp")

    def test_single_bad_sample_under_a_deck_does_not_raise_it_100m(self):
        """One bad height under a bridge (an unfiltered building/tree in the surface model, a DEM spike: a rail
        viaduct stood ~100 m up with its piers and graded embankment): the deck
        rises over the chord between its ends by at most DECK_RAISE_MAX_M."""
        def spike(xy):
            return np.where((xy[:, 0] > 120) & (xy[:, 0] < 130), 110.0, 10.0)
        f, x, z = self._line(spike)
        chord = 10.0
        self.assertLess(float(z.max()), chord + railways.DECK_RAISE_MAX_M + railways.GRADE * 25.0 + 1e-6)
        dz = np.abs(np.diff(z)) / np.maximum(np.diff(x), 1e-9)
        self.assertLessEqual(dz[np.diff(x) > 0.5].max(), railways.GRADE + 1e-6, "no step at the deck's ends")
        self.assertLess(float(z[x > 500].max()) - 10.0, railways.SEED_LIFT_MAX_M,
                        "the ramp to the capped deck stays bounded too")

    def test_distant_high_deck_does_not_lift_a_ground_track_100m(self):
        """A high deck must not lift kilometres of connected ground track (and the ground graded to it) with it:
        the seeds' carry-over over a ground part's own bed is at most SEED_LIFT_MAX_M."""
        f = features([[(-400.0, 100.0), (100.0, 100.0)], [(100.0, 100.0), (150.0, 100.0)],
                      [(150.0, 100.0), (2000.0, 100.0)]], ["standard_gauge"] * 3, subtypes=["rail"] * 3,
                     flags=[(1, "is_bridge")])

        def plateau(xy):            # the bridge stands 90 m over the flat ground track on from it
            return np.where(xy[:, 0] < 100.0, 100.0, 10.0)
        rails, prof = self._bed(f, plateau)
        grounds = [(len(xy), zb) for (_, _, kind, xy), (zb, _zg) in zip(rails, prof) if kind == "ground"]
        self.assertTrue(grounds, "ground parts there")
        _n, bed = max(grounds, key=lambda t: t[0])
        self.assertLess(float(bed.max() - 10.0), railways.SEED_LIFT_MAX_M + 1e-6)
        dz = np.abs(np.diff(bed)) / railways.STEP_M
        self.assertLessEqual(float(dz.max()), railways.GRADE + 1e-6, "the ramp still climbs at GRADE at most")

    def test_bridge_over_a_valley_runs_straight(self):
        """A bridge over a 30 m deep valley between its banks: straight between them, piers down to the floor."""
        f = features([[(-200.0, 100.0), (60.0, 100.0)], [(60.0, 100.0), (200.0, 100.0)],
                      [(200.0, 100.0), (450.0, 100.0)]], ["standard_gauge"] * 3, subtypes=["rail"] * 3,
                     flags=[(1, "is_bridge")])

        def valley(xy):
            x = xy[:, 0]
            return np.where((x > 70) & (x < 190), -20.0, 10.0 + 0.01 * x)
        rails, prof = self._bed(f, valley)
        (zb, zg), = [p for p, (_, _, k, _) in zip(prof, rails) if k == "bridge"]
        line = np.linspace(zb[0], zb[-1], len(zb))
        self.assertLess(np.abs(zb - line).max(), 0.3)
        self.assertAlmostEqual(zb[0], 10.6, 0)
        self.assertAlmostEqual(zb[-1], 12.0, 0)
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], valley)
        self.assertLess(P[np.unique(T[M == 1])][:, 2].min(), -20.0)

    def test_track_follows_a_hill(self):
        f = features([[(-100.0, 100.0), (400.0, 100.0)]], ["standard_gauge"], subtypes=["rail"])

        def hill(xy):
            return 10.0 + 0.015 * xy[:, 0]
        rails, prof = self._bed(f, hill)
        zb, zg = prof[0]
        self.assertLess(np.abs(zb - zg)[10:-10].max(), 0.05)

    def test_ground_graded_to_the_bed(self):
        """A line through a 6 m ridge (a rock cutting the DEM half shows): the grader lays the ground to the track's
        bed, the walls back from it, so the track is not buried (2026-10-25: half a track under the rock)."""
        import grading
        from test_grading import FakeMD
        f = features([[(-400.0, 0.0), (400.0, 0.0)]], ["standard_gauge"], subtypes=["rail"])

        def ridge(la, lo):
            e, _n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return 10.0 + 6.0 * np.exp(-(np.asarray(e) / 40.0) ** 2)
        g = grading.Grader(FRAME, FakeMD(f), ridge)
        e = np.linspace(-60.0, 60.0, 25)
        for off in (0.0, 1.5, -1.5):
            la, lo, _ = FRAME.enu_to_geodetic(e, np.full(len(e), off), 0.0)
            raw = ridge(la, lo)
            got = g.apply(la, lo, raw)
            rails = railways.parts(FRAME, [f], (-60, -10, 60, 10))
            import railprofile      # (the bed is railprofile's: smoothed over the ridge, the cut at most MAX_CUT_M)
            railprofile._NODES.clear()
            (zb,) = railprofile.beds(FRAME, "ridge", lambda k: f, lambda xy: ridge(*FRAME.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)[:2]), rails)
            want = np.interp(e, rails[0][3][:, 0], zb)
            self.assertLess(np.abs(got - want).max(), 0.1, f"the ground at {off} m off the line is at its bed")
            self.assertLess(abs(float(got[12]) - float(raw[12])), railprofile.MAX_CUT_M + 0.3,
                            "over the ridge as it is, cut by the smoothing at most")
        self.assertLess(railways.FOOT_MAX_M, 10.0)

    def test_written_with_the_tile(self):
        f = features([[(-50.0, 100.0), (300.0, 100.0)]], ["standard_gauge"], subtypes=["rail"])
        mesh = railways.tile_mesh(FRAME, 0, 0, [f], flat)
        with tempfile.TemporaryDirectory() as d:
            roads.write_tile(d, "/vfs", 1, 0, 0, [], rail_mesh=mesh)
            self.assertTrue(os.path.exists(os.path.join(d, "rail_1_0_0.cdae")))
            self.assertIn("rail", roads.shape_files(1, 0, 0))



class RoadUnderpassTest(unittest.TestCase):
    """A tunnel flag on the lower road must also keep the railway above it open."""

    def setUp(self):
        railways._GROUND_MEMO.clear()

    def tearDown(self):
        railways._GROUND_MEMO.clear()

    def features(self, split=False, tunnel=True, parallel=False):
        track = [[(-200, 100), (120, 100)], [(120, 100), (450, 100)]] if split else [[(-200, 100), (450, 100)]]
        road = [(110, 90), (130, 90)] if parallel else [(120, 90), (120, 110)]
        return features(track + [road], ["standard_gauge"] * len(track) + ["secondary"],
                        subtypes=["rail"] * len(track) + ["road"],
                        flags=[(len(track), "is_tunnel")] if tunnel else [])

    def test_span_replaces_embankment_and_has_clearance(self):
        f = self.features()
        box = roads.tile_bbox(0, 0)
        tunnels = railways.road_underpasses(FRAME, [f], box)
        parts = railways.parts(FRAME, [f], box)
        self.assertTrue(any(p[2] == "bridge" for p in parts))
        prof = railways.profile(parts, flat, tunnels)
        for (_, _, kind, xy), (z, _) in zip(parts, prof):
            self.assertLessEqual(float((np.abs(np.diff(z)) / np.diff(railways._arc(xy))).max()),
                                 railways.GRADE + 1e-6)
            if kind == "bridge":
                self.assertGreaterEqual(float(z.min() + railways.BALLAST_H - railways.DECK_D),
                                        10 + railways.UNDERPASS_CLEAR_M - 0.5)
        P, T, _uv, _mats, _M = railways.tile_mesh(FRAME, 0, 0, [f], flat)
        # Check all vertices belonging to triangles over the actual lower lane,
        # including ballast skirts, the concrete deck, and support piers.
        tri = P[T]
        x = float(tunnels[0][0][:, 0].mean())
        over = (tri[:, :, 0].min(1) < x + 3) & (tri[:, :, 0].max(1) > x - 3)
        self.assertTrue(over.any())
        self.assertGreater(float(tri[over, :, 2].min()), 10 + railways.UNDERPASS_CLEAR_M - 0.1)

    def test_no_bridge_for_level_crossing_or_parallel_track(self):
        for f in (self.features(tunnel=False), self.features(parallel=True)):
            self.assertTrue(all(p[2] == "ground" for p in railways.parts(FRAME, [f], roads.tile_bbox(0, 0))))

    def test_tunnel_ending_beside_track_does_not_create_a_bridge(self):
        f = features([[(-200, 100), (450, 100)], [(120, 80), (120, 94)]],
                     ["standard_gauge", "secondary"], subtypes=["rail", "road"], flags=[(1, "is_tunnel")])
        self.assertTrue(all(p[2] == "ground" for p in railways.parts(FRAME, [f], roads.tile_bbox(0, 0))))

    def test_feature_split_and_adjacent_tiles_keep_the_same_span(self):
        f = self.features(split=True)
        a = railways.parts(FRAME, [f], (0, 0, 256, 256))
        b = railways.parts(FRAME, [f, f], (256, 0, 512, 256))
        spans_a = [(p[0], p[3]) for p in a if p[2] == "bridge"]
        spans_b = [(p[0], p[3]) for p in b if p[2] == "bridge"]
        self.assertEqual(len(spans_a), 2)
        self.assertEqual(len(spans_a), len(spans_b))
        for (fa, xa), (fb, xb) in zip(spans_a, spans_b):
            self.assertEqual(fa, fb)
            np.testing.assert_array_equal(xa, xb)
        np.testing.assert_allclose(spans_a[0][1][-1], spans_a[1][1][0], atol=1e-8)

    def test_grading_keeps_lower_road_at_its_floor(self):
        from types import SimpleNamespace
        import grading
        f = self.features()
        md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={"roads": f}))
        def embankment(la, lo):
            e, _, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return np.where(np.abs(e - 120.0) < 7.0, 10.0, 15.0)
        g = grading.Grader(FRAME, md, embankment)
        ring = f.parts(len(f) - 1)[0][0]
        e, n, _ = FRAME.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
        xy = np.c_[e, n]
        line = railways._resample(xy, 1.0)
        la, lo, _ = FRAME.enu_to_geodetic(line[:, 0], line[:, 1], 0.0)
        z = g.apply(la, lo, np.full(len(la), 10.0), grading.ROAD_LIFT)
        self.assertLess(float(np.abs(z - (10 + grading.ROAD_LIFT)).max()), 0.2,
                        "rail approach grading must not refill the lower road")



class UnderpassNeighbourTest(unittest.TestCase):
    """Only the track actually over the road gets a span and its clearance."""

    def test_return_decks_hands_the_bridge_decks_to_fences(self):
        # fences.py stands mapped noise walls on these instead of the ground under them.
        f = features([[(-400.0, 100.0), (100.0, 100.0)], [(100.0, 100.0), (150.0, 100.0)],
                      [(150.0, 100.0), (640.0, 100.0)]], ["standard_gauge"] * 3, subtypes=["rail"] * 3,
                     flags=[(1, "is_bridge")])
        mesh, decks = railways.tile_mesh(FRAME, 0, 0, [f], flat, return_decks=True)
        self.assertIsNotNone(mesh)
        self.assertEqual(len(decks), 1)
        line = np.asarray(decks[0]["n"], np.float64)
        self.assertEqual(line.shape[1], 3)
        self.assertLess(abs(float(line[:, 2].mean()) - (10.0 + railways.BALLAST_H)), 0.6)
        self.assertEqual(decks[0]["w"], 2 * railways.DECK_HALF_M)
        self.assertIsNone(railways.tile_mesh(FRAME, 0, 0, [], flat, return_decks=True)[0])
        plain = railways.tile_mesh(FRAME, 0, 0, [f], flat)
        self.assertEqual(len(plain), 5, "without return_decks the mesh tuple is unchanged")

    def test_a_rail_bridge_under_a_model_bridge_is_not_drawn(self):
        """GitHub #1071: Perth's Narrows and Mount Henry bridges' 3dmr models carry their railways; the rail decks were
        drawn through them. The bridge is left out, the track on the ground either side stays."""
        f = features([[(-400.0, 100.0), (100.0, 100.0)], [(100.0, 100.0), (150.0, 100.0)],
                      [(150.0, 100.0), (640.0, 100.0)]], ["standard_gauge"] * 3, subtypes=["rail"] * 3,
                     flags=[(1, "is_bridge")])
        model = lambda xy: (np.asarray(xy)[:, 0] > 95.0) & (np.asarray(xy)[:, 0] < 155.0)    # noqa: E731
        mesh, decks = railways.tile_mesh(FRAME, 0, 0, [f], flat, return_decks=True, under=model)
        self.assertIsNotNone(mesh)
        self.assertEqual(decks, [])
        P = mesh[0]
        self.assertFalse(((P[:, 0] > 105.0) & (P[:, 0] < 145.0)).any(), "nothing of the bridge")
        self.assertTrue((P[:, 0] < 90.0).any() and (P[:, 0] > 160.0).any(), "the track either side")
        mesh, decks = railways.tile_mesh(FRAME, 0, 0, [f], flat, return_decks=True,
                                         under=lambda xy: np.zeros(len(xy), bool))
        self.assertEqual(len(decks), 1)

    def test_non_crossing_neighbour_stays_on_ground(self):
        for y in (114.0, 122.0):
            with self.subTest(neighbour_y=y):
                f = features([[(-200, 100), (450, 100)], [(-200, y), (450, y)],
                              [(120, 90), (120, 110)]],
                             ["standard_gauge", "standard_gauge", "secondary"],
                             subtypes=["rail", "rail", "road"], flags=[(2, "is_tunnel")])
                box = roads.tile_bbox(0, 0)
                parts = railways.parts(FRAME, [f], box)
                neighbour = str(f.ids[1])
                selected = [p for p in parts if p[0] == neighbour]
                self.assertTrue(selected)
                self.assertTrue(all(p[2] == "ground" for p in selected))
                profiles = railways.profile(parts, flat, railways.road_underpasses(FRAME, [f], box))
                for part, (bed, _) in zip(parts, profiles):
                    if part[0] == neighbour:
                        np.testing.assert_allclose(bed, 10.0, atol=1e-6)

    def test_existing_neighbour_bridge_keeps_its_height(self):
        f = features([[(-200, 100), (450, 100)], [(-200, 114), (450, 114)],
                      [(120, 90), (120, 110)]],
                     ["standard_gauge", "standard_gauge", "secondary"],
                     subtypes=["rail", "rail", "road"], flags=[(1, "is_bridge"), (2, "is_tunnel")])
        box = roads.tile_bbox(0, 0)
        parts = railways.parts(FRAME, [f], box)
        profiles = railways.profile(parts, flat, railways.road_underpasses(FRAME, [f], box))
        neighbour = [(part, bed) for part, (bed, _) in zip(parts, profiles) if part[0] == str(f.ids[1])]
        self.assertTrue(neighbour)
        for part, bed in neighbour:
            self.assertEqual(part[2], "bridge")
            np.testing.assert_allclose(bed, 10.0, atol=1e-6,
                                       err_msg="a tunnel under a different track must not raise this bridge")

    def test_track_connected_far_away_does_not_get_another_span(self):
        # Both parallel legs belong to one feature, joined 330 m from the crossing.
        f = features([[(-200, 100), (450, 100), (450, 122), (-200, 122)],
                      [(120, 90), (120, 110)]], ["standard_gauge", "secondary"],
                     subtypes=["rail", "road"], flags=[(1, "is_tunnel")])
        spans = [p[3] for p in railways.parts(FRAME, [f], roads.tile_bbox(0, 0)) if p[2] == "bridge"]
        self.assertTrue(spans)
        self.assertTrue(all(float(xy[:, 1].max()) < 101 for xy in spans),
                        "the returning leg beside the tunnel is not another crossing")

    def test_span_continues_across_a_feature_split_beside_crossing(self):
        for split in (110, 114, 120, 126, 130):
            with self.subTest(split=split):
                f = features([[(-200, 100), (split, 100)], [(split, 100), (450, 100)],
                              [(120, 90), (120, 110)]],
                             ["standard_gauge", "standard_gauge", "secondary"],
                             subtypes=["rail", "rail", "road"], flags=[(2, "is_tunnel")])
                a = [p for p in railways.parts(FRAME, [f], roads.tile_bbox(0, 0)) if p[2] == "bridge"]
                b = [p for p in railways.parts(FRAME, [f, f], roads.tile_bbox(1, 0)) if p[2] == "bridge"]
                self.assertEqual({p[0] for p in a}, {str(f.ids[0]), str(f.ids[1])})
                self.assertEqual(len(a), len(b))
                for pa, pb in zip(a, b):
                    self.assertEqual(pa[:3], pb[:3])
                    np.testing.assert_array_equal(pa[3], pb[3])
                np.testing.assert_allclose(a[0][3][-1], a[1][3][0], atol=1e-6)

    def test_two_tracks_really_crossing_the_tunnel_both_get_clearance(self):
        f = features([[(-200, 100), (450, 100)], [(-200, 108), (450, 108)],
                      [(120, 90), (120, 118)]],
                     ["standard_gauge", "standard_gauge", "secondary"],
                     subtypes=["rail", "rail", "road"], flags=[(2, "is_tunnel")])
        box = roads.tile_bbox(0, 0)
        parts = railways.parts(FRAME, [f], box)
        profiles = railways.profile(parts, flat, railways.road_underpasses(FRAME, [f], box))
        raised = {part[0] for part, (bed, _) in zip(parts, profiles)
                  if part[2] == "bridge" and float(bed.max()) > 14.0}
        self.assertEqual(raised, {str(f.ids[0]), str(f.ids[1])})


class GroundMemoTest(unittest.TestCase):
    def test_a_points_height_whatever_point_asked_first(self):
        """The heights kept per centimetre (point_ground's, grade_plans'): the centimetre's own point's, not the first
        point that asked in it. Two cells' copies of a line lie ~1e-5 m apart, and a cell's rail beds were the first
        planned cell's (2026-11-12)."""
        def slope(la, lo):
            e, n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return 10.0 + 0.5 * np.asarray(e) + 0.25 * np.asarray(n)
        p, q = np.array([[12.3401, -4.5601]]), np.array([[12.3449, -4.5649]])     # (one centimetre)
        a = railways.point_ground(FRAME, slope, ("test-a",))
        b = railways.point_ground(FRAME, slope, ("test-b",))
        self.assertEqual(float(a(p)[0]), float(b(q)[0]))
        self.assertEqual(float(a(q)[0]), float(b(p)[0]))
        self.assertEqual(float(a(p)[0]), float(railways.point_ground(FRAME, slope)(np.array([[12.34, -4.56]]))[0]))

    def test_a_short_reads_heights_are_not_kept(self):
        """A height read short (revisit.fault: a lidar sheet not there yet) is asked again, not served from the memo with
        no fault: the rebuild on the full DEM would otherwise be kept with the short heights (review of #1248)."""
        import revisit
        short = [True]

        def elev(la, lo):
            if short[0]:
                revisit.fault()
                return np.zeros(np.shape(la))
            return np.full(np.shape(la), 7.0)
        g = railways.point_ground(FRAME, elev, ("test-short",))
        p = np.array([[1.0, 2.0]])
        self.assertAlmostEqual(float(g(p)[0]), 0.0, places=3)
        short[0] = False
        with revisit.scope() as b:
            self.assertAlmostEqual(float(g(p)[0]), 7.0, places=3)
        self.assertTrue(b.complete)


class StreetAlongBoundsTest(unittest.TestCase):
    def test_hoisted_bounds_equal_the_per_road_path(self):
        """street_along passes the track points' min / max once; every road's mask equals the old per-road call."""
        rng = np.random.default_rng(7)
        for _ in range(20):
            rail = [np.cumsum(rng.normal(0, 3, (int(rng.integers(5, 60)), 2)), axis=0) for _ in range(3)]
            cr = [(np.cumsum(rng.normal(0, 8, (int(rng.integers(2, 20)), 2)), axis=0) + rng.normal(0, 40, 2),
                   float(rng.uniform(0.5, 9))) for _ in range(12)]
            got = railways.street_along(rail, cr)
            pts = np.concatenate([np.asarray(x, np.float64)[:, :2] for x in rail])
            for k, (line, hw) in enumerate(cr):
                if hw <= railways.STREET_INSET_M:
                    self.assertIsNone(got[k])
                    continue
                m = roads._Segs({0: (np.asarray(line)[:, :2], float(hw))}).near(pts, -railways.STREET_INSET_M)
                if m.sum() * railways.STEP_M >= railways.STREET_ALONG_M:
                    np.testing.assert_array_equal(got[k], m)
                else:
                    self.assertIsNone(got[k])
            for j, (line, hw) in enumerate(cr):
                seg = roads._Segs({0: (np.asarray(line)[:, :2], float(hw))})
                np.testing.assert_array_equal(seg.near(pts, -1.0), seg.near(pts, -1.0, bounds=(pts.min(0), pts.max(0))))

if __name__ == "__main__":
    unittest.main()


class CoarseUnderpassTest(unittest.TestCase):
    """GitHub #414: on coarse elevation a rail bridge over a ground road rises over it (railways.coarse_underpasses)."""

    def test_crossings_are_found_along_the_road(self):
        road = np.array([[0.0, 0.0], [100.0, 0.0]])
        rail = np.array([[40.0, -20.0], [40.0, 20.0]])
        self.assertEqual([round(v, 6) for v in railways._seg_hits(road, rail)], [40.0])
        self.assertEqual(railways._seg_hits(road, rail + [0.0, 50.0]), [])

    @staticmethod
    def _loop_hits(a, b):
        """The crossings one pair of segments at a time: what _seg_hits must give, in this order."""
        out = []
        sa = railways._arc(a)
        for i in range(len(a) - 1):
            p, r = a[i], a[i + 1] - a[i]
            for j in range(len(b) - 1):
                q, t = b[j], b[j + 1] - b[j]
                den = r[0] * t[1] - r[1] * t[0]
                if abs(den) < 1e-12:
                    continue
                u = ((q[0] - p[0]) * t[1] - (q[1] - p[1]) * t[0]) / den
                v = ((q[0] - p[0]) * r[1] - (q[1] - p[1]) * r[0]) / den
                if 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0:
                    out.append(float(sa[i] + u * (sa[i + 1] - sa[i])))
        return out

    def test_crossings_as_one_pair_of_segments_at_a_time(self):
        rng = np.random.default_rng(414)
        found = 0
        for _ in range(300):
            a = np.cumsum(rng.normal(0.0, 6.0, (int(rng.integers(2, 12)), 2)), 0)
            b = np.cumsum(rng.normal(0.0, 6.0, (int(rng.integers(2, 12)), 2)), 0) + rng.normal(0.0, 5.0, 2)
            want = self._loop_hits(a, b)
            found += len(want)
            self.assertEqual(railways._seg_hits(a, b), want)
        self.assertGreater(found, 100)
        road = np.array([[0.0, 0.0], [50.0, 0.0], [100.0, 0.0], [100.0, 40.0]])
        for rail in (road + [0.0, 3.0],                                    # parallel beside it
                     road.copy(),                                           # the same line
                     np.array([[50.0, -10.0], [50.0, 10.0]]),               # through a vertex: both segments meet it
                     np.array([[20.0, 0.0], [20.0, 10.0]]),                 # ends on the road
                     np.array([[20.0, 5.0]]), np.zeros((0, 2))):            # no segment
            self.assertEqual(railways._seg_hits(road, rail), self._loop_hits(road, rail))
        self.assertEqual(railways._seg_hits(road, np.array([[50.0, -10.0], [50.0, 10.0]])), [50.0, 50.0])

    def test_long_lines_in_runs_give_the_same_crossings(self):
        t = np.linspace(0.0, 60.0, 400)
        a = np.c_[10.0 * t, 30.0 * np.sin(t)]
        b = np.c_[10.0 * t, 30.0 * np.cos(1.3 * t)]
        want = self._loop_hits(a, b)
        self.assertGreater(len(want), 20)
        with mock.patch.object(railways, "SEG_HITS_PAIRS", 1000):          # (two of a's segments per run)
            self.assertEqual(railways._seg_hits(a, b), want)
        self.assertEqual(railways._seg_hits(a, b), want)

    def test_sparse_crossing_avoids_dense_pair_arrays(self):
        a = np.c_[np.arange(4097.), np.zeros(4097)]
        b = np.c_[np.full(2049, 2048.), np.arange(-1024., 1025.)]
        with mock.patch.object(railways.np, "nonzero", side_effect=AssertionError("dense pair mask")):
            self.assertEqual(railways._seg_hits(a, b), [2048.] * 4)

    def test_run_boundaries_match_dense_bits(self):
        x = np.arange(98.)
        a = np.c_[x, np.zeros_like(x)]
        # Cross shared vertices and their immediate neighbours, including the last partial run.
        y = np.arange(-32., 35.)
        for at in (32., np.nextafter(32., 0.), np.nextafter(32., 33.), 96., 97.):
            b = np.c_[np.full_like(y, at), y]
            with mock.patch.object(railways, "SEG_HITS_PAIRS", 1):
                got = railways._seg_hits(a, b)
            self.assertEqual(np.asarray(got).tobytes(), np.asarray(railways._seg_hits(a, b)).tobytes())

    def test_parts_away_from_a_road_change_nothing(self):
        import geodesy
        frame = geodesy.EnuFrame(22.41, 114.21, 0.0)
        road = np.array([[0.0, 0.0], [100.0, 0.0], [200.0, 30.0]])
        side = np.array([[-50.0, 300.0], [250.0, 300.0]])                   # a road no part crosses
        over = [("a", "rail", "bridge", np.array([[40.0, -20.0], [40.0, 20.0]])),
                ("b", "rail", "bridge", np.array([[150.0, 60.0], [150.0, -60.0], [160.0, -60.0], [160.0, 60.0]]))]
        away = [("c", "rail", "bridge", np.array([[900.0, -20.0], [900.0, 20.0]])),
                ("d", "rail", "bridge", np.array([[40.0, 500.0], [40.0, 540.0]])),
                ("e", "rail", "ground", np.array([[70.0, -20.0], [70.0, 20.0]])),      # not a bridge
                ("f", "rail", "bridge", np.array([[-400.0, -400.0], [-300.0, -300.0]]))]
        with mock.patch.object(railways, "COARSE_AT", lambda la, lo: True), \
                mock.patch.object(railways, "crossings", lambda *a, **k: [(road, 3.5), (side, 2.0)]):
            few = railways.coarse_underpasses(frame, [], (0, 0, 10, 10), over)
            many = railways.coarse_underpasses(frame, [], (0, 0, 10, 10), away[:2] + [over[0]] + away[2:] + [over[1]])
        self.assertEqual(len(few), 3)                                      # one crossing of a, two of b
        self.assertEqual(len(many), len(few))
        for (xy, half), (xy2, half2) in zip(few, many):
            self.assertTrue(np.array_equal(xy, xy2))
            self.assertEqual(half, half2)
            self.assertEqual(half, 3.5 + railways.UNDERPASS_SIDE_M)
        self.assertLess(abs(float(few[0][0].mean(0)[0]) - 40.0), 1e-6)     # each piece centred on its crossing
        self.assertLess(abs(float(few[1][0][:, 0].mean()) - 150.0), 1.0)

    def test_only_on_coarse_elevation(self):
        import geodesy
        frame = geodesy.EnuFrame(58.1, 56.4, 0.0)
        saved = railways.COARSE_AT
        try:
            railways.COARSE_AT = None
            self.assertFalse(railways._coarse_here(frame, (0, 0, 10, 10)))
            railways.COARSE_AT = lambda la, lo: True
            self.assertTrue(railways._coarse_here(frame, (0, 0, 10, 10)))
            self.assertEqual(railways.coarse_underpasses(frame, [], (0, 0, 10, 10), []), [])   # no rail bridge
        finally:
            railways.COARSE_AT = saved


class SplitMeshTest(unittest.TestCase):
    """A tile's track past the engine's 16-bit indices is cut into shapes, none of its triangles lost."""

    @staticmethod
    def _mesh(n_quads):
        # n_quads separate quads (4 vertices, 2 triangles each), each in its own material slot k % 3
        P = np.zeros((4 * n_quads, 3))
        T = np.zeros((2 * n_quads, 3), np.int64)
        for q in range(n_quads):
            P[4 * q:4 * q + 4] = [[q, 0, 0], [q + 1, 0, 0], [q + 1, 1, 0], [q, 1, 0]]
            T[2 * q] = [4 * q, 4 * q + 1, 4 * q + 2]
            T[2 * q + 1] = [4 * q, 4 * q + 2, 4 * q + 3]
        return P, T, np.zeros((len(P), 2)), ["a", "b", "c"], np.arange(2 * n_quads) % 3

    def test_small_mesh_unchanged(self):
        m = self._mesh(10)
        self.assertEqual(railways.split_mesh(m), [m])
        self.assertEqual(railways.split_mesh(None), [])

    def test_cut_under_the_limit_keeping_every_triangle(self):
        m = self._mesh(5000)                                    # 20000 vertices
        parts = railways.split_mesh(m, limit=6000, parts_max=10)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p[0]) <= 6000 for p in parts))
        self.assertEqual(sum(len(p[1]) for p in parts), len(m[1]))
        # the same triangles, in the same order, with the same corners and materials
        got = np.concatenate([p[0][p[1]] for p in parts])
        want = m[0][m[1]]
        np.testing.assert_array_equal(got, want)
        np.testing.assert_array_equal(np.concatenate([p[4] for p in parts]), m[4])
        for p in parts:
            self.assertEqual(int(p[1].max()), len(p[0]) - 1)    # no unused vertex left in a part

    def test_parts_max(self):
        m = self._mesh(5000)
        self.assertEqual(len(railways.split_mesh(m, limit=6000, parts_max=2)), 2)

    def test_shape_names(self):
        names = roads.shape_files(1, 2, 3)
        for k in range(2, roads.RAIL_PARTS_MAX + 1):
            self.assertEqual(names[f"rail{k}"], f"rail_1_2_3_{k}.cdae")
            self.assertEqual(names[f"railcol{k}"], f"railcol_1_2_3_{k}.cdae")


class StreetRunningTest(unittest.TestCase):
    """A track down a street (Fells Point's disused trolley tracks in Thames Street, the user's reports 15 and 16)."""
    TRACK = np.c_[np.arange(0.0, 101.0, railways.STEP_M), np.zeros(51)]

    def test_a_street_the_track_runs_down_cuts_it(self):
        street = (np.array([[-20.0, 1.5], [120.0, 1.5]]), 4.75)       # the track 1.5 m off its centre line
        beside = (np.array([[-20.0, 9.0], [120.0, 9.0]]), 4.0)         # a road along the track, its edge 5 m off it
        ending = (np.array([[50.0, 40.0], [50.0, 0.5]]), 4.0)          # a road ending at the track
        crossing = (np.array([[70.0, -20.0], [70.0, 20.0]]), 3.0)
        got = railways.true_crossers([self.TRACK], [street, beside, ending, crossing])
        self.assertEqual([id(r[0]) for r in got], [id(street[0]), id(crossing[0])])

    def test_street_spans_cover_the_stretch_in_the_street(self):
        street = (np.array([[30.0, 1.0], [60.0, 1.0]]), 4.0)
        spans = railways.street_spans(self.TRACK, [street], pad=4.0)
        self.assertEqual(len(spans), 1)
        a, b = spans[0]
        self.assertTrue(20.0 <= a <= 30.0 and 60.0 <= b <= 70.0, spans)
        self.assertEqual(railways.street_spans(self.TRACK, [(np.array([[30.0, 9.0], [60.0, 9.0]]), 4.0)]), [])

    def test_no_crossbucks_on_a_street_track(self):
        street = ("s", types.SimpleNamespace(width=9.5), np.array([[-20.0, 1.5], [120.0, 1.5]]))
        side = ("x", types.SimpleNamespace(width=6.0), np.array([[50.0, -20.0], [50.0, 20.0]]))
        self.assertTrue(railways._street_crossing(self.TRACK, np.array([50.0, 0.0]), {}, 0, [street, side]))
        self.assertFalse(railways._street_crossing(self.TRACK, np.array([50.0, 0.0]), {}, 0, [side]))

    def test_no_buffer_stop_in_the_street(self):
        track = [("t", "standard_gauge", "ground", self.TRACK)]
        finals = [np.zeros(len(self.TRACK))]
        near = (-500.0, -500.0, 500.0, 500.0)
        self.assertEqual(len(railways.dead_ends(track, finals, {"t": 1}, near)), 2)
        street = (np.array([[90.0, -20.0], [90.0, 20.0]]), 12.0)       # the track's end at x = 100 on its carriageway
        ends = railways.dead_ends(track, finals, {"t": 1}, near, [street])
        self.assertEqual([round(float(p[0])) for p, _d, _z in ends], [0])


class RoadFitTest(unittest.TestCase):
    """BNE_RAIL_ROAD_FIT (railways.RAIL_ROAD_FIT): the user's in-game reports r63 / r64 / r92 (2026-11-17): buffer stops at
    the ends of sidings mapped up to each side of a paved-over crossing (Hahnstaetten), and the 3D track stopping up to
    2 m short of the crossing's deck (Schleiden's Oleftalbahn)."""

    @staticmethod
    def part(fid, x0, x1, y=0.0):
        xy = np.c_[np.arange(x0, x1 + 1e-9, railways.STEP_M), np.full(int(round((x1 - x0) / railways.STEP_M)) + 1, y)]
        return (fid, "standard_gauge", "ground", xy)

    def ends(self, rails, street, fit=True, finals=None, cut=None):
        finals = finals if finals is not None else [np.zeros(len(r[3])) for r in rails]
        near = (-500.0, -500.0, 500.0, 500.0)
        with unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", fit):
            return sorted(round(float(p[0])) for p, _d, _z in railways.dead_ends(rails, finals, {}, near, [street],
                                                                                 cut))

    def test_no_buffer_stop_where_the_same_track_goes_on_past_the_road(self):
        street = (np.array([[100.0, -30.0], [100.0, 30.0]]), 3.5)
        cut = [self.part("a", 0.0, 80.0), self.part("b", 120.0, 200.0)]       # (a siding each side of the street)
        self.assertEqual(self.ends(cut, street, fit=False), [0, 80, 120, 200], "off: as before")
        self.assertEqual(self.ends(cut, street), [0, 200], "no stop facing the street, the line going on beyond it")
        near_ = [self.part("a", 0.0, 90.0), self.part("b", 110.0, 200.0)]     # (mapped up to the street's edges)
        self.assertEqual(self.ends(near_, street), [0, 200])
        alone = [self.part("a", 0.0, 80.0)]                                     # (a siding's end before a street)
        self.assertEqual(self.ends(alone, street), [0, 80])
        at = [self.part("a", 0.0, 90.0)]                                        # (... mapped up to its edge: still one)
        self.assertEqual(self.ends(at, street), [0, 90], "a real end at a road keeps its stop")
        other = [self.part("a", 0.0, 80.0), self.part("b", 120.0, 200.0, y=8.0)]   # (another line, beside this one's)
        self.assertEqual(self.ends(other, street), [0, 80, 120, 200])
        across = [self.part("a", 0.0, 80.0),                                    # (a track across the line beyond it)
                  ("b", "standard_gauge", "ground", np.c_[np.full(41, 115.0), np.linspace(-40.0, 40.0, 41)])]
        self.assertIn(80, self.ends(across, street), "not running along it: not this track going on")
        high = [self.part("a", 0.0, 80.0), self.part("b", 120.0, 200.0)]      # (beyond it, 4 m higher: another level)
        self.assertEqual(self.ends(high, street, finals=[np.zeros(41), np.full(41, 4.0)]), [0, 80, 120, 200])
        inside = [self.part("a", 0.0, 80.0), self.part("b", 99.0, 101.0)]    # (a scrap of track on the street only)
        self.assertEqual(self.ends(inside, street)[:2], [0, 80], "a point on the carriageway is no far side")

    def test_a_worn_line_cut_at_a_street_just_ends(self):
        """The cut's provenance (parts' cut_ends): its two ends, whatever lies beyond (here nothing does)."""
        line = [self.part("w", 0.0, 200.0)]
        street = (np.array([[100.0, -30.0], [100.0, 30.0]]), 3.0, "residential")
        cut_ends = set()
        with unittest.mock.patch.object(railways, "WORN_CUT_CLASSES", {1: frozenset(roads.STYLE)}):
            cut = railways._cut_worn_at_motorways(line, {"w": 1}, [street], cut_ends=cut_ends)
        self.assertEqual(len(cut), 2)
        self.assertEqual(len(cut_ends), 2)
        self.assertEqual(self.ends(cut[:1], street[:2], cut=cut_ends), [0], "the cut end alone: no stop")
        self.assertEqual(self.ends(cut[:1], street[:2], fit=False, cut=cut_ends), [0, 90], "off: as before")

    @staticmethod
    def crossing(c):
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(c, 0.0), (c, 250.0)]], ["standard_gauge", "secondary"],
                     subtypes=["rail", "road"])
        (ln, hw), = railways.crossings(FRAME, [f], roads.tile_bbox(0, 0), reach=50.0)
        x0 = railways.parts(FRAME, [f], roads.tile_bbox(0, 0), clip=True)[0][3][0, 0]
        return f, float(np.interp(100.0, ln[:, 1], ln[:, 0])), hw + railways.CROSSING_PAD_M, float(x0)

    def mesh_x(self, fit):
        _f, cx, edge, x0 = self.crossing(120.0)
        c = 120.0 + 1.9 - ((cx - edge - x0) % railways.STEP_M)     # (the crossing's edge 1.9 m past a 2 m point)
        self.c_in = c                                               # (the road's x as given: the frame shifts it)
        f, cx, edge, x0 = self.crossing(c)
        self.assertAlmostEqual((cx - edge - x0) % railways.STEP_M, 1.9, delta=0.02)
        with unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", fit):
            P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], flat)
        steel = P[np.unique(T[np.asarray(M) == mats.index(railways.STEEL)])][:, 0]
        return f, cx, edge, float(steel[steel < cx].max()), float(steel[steel > cx].min())

    def test_the_track_runs_on_to_the_crossing_edge(self):
        _f, c, edge, west, east = self.mesh_x(False)
        self.assertGreater(c - edge - west, 1.5, "off: the rails stop at the last 2 m point")
        _f, c, edge, west, east = self.mesh_x(True)
        tol = 0.01
        self.assertAlmostEqual(west, c - edge, delta=tol)
        self.assertAlmostEqual(east, c + edge, delta=tol)
        self.assertLessEqual(west, c - edge + 1e-6, "never onto the crossing")
        self.assertGreaterEqual(east, c + edge - 1e-6)

    def test_the_deck_meets_the_track(self):
        """rails.py's deck runs exactly between the 3D track's ends (railways._run_ends), its rails at the track's gauge."""
        import rails
        import railxing
        f, c, edge, west, east = self.mesh_x(True)
        for xing in (True, False):
            with unittest.mock.patch.object(railxing, "ENABLED", xing), \
                    unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
                ch = rails.tile_chunks(FRAME, 0, 0, [f], records=railways.crossing_records(FRAME, 0, 0, [f], flat))
            look = rails.DECK["m"] if xing else rails.STREET_TRACK["m"]
            deck = [np.asarray(k["n"]) for k in ch if k["m"] == look]
            self.assertEqual(len(deck), 1)
            x = deck[0][:, 0]
            self.assertAlmostEqual(float(x.min()), west, delta=0.01)
            self.assertAlmostEqual(float(x.max()), east, delta=0.01)
            if xing:
                on = [np.asarray(k["n"]) for k in ch if k["m"] == rails.RAIL["m"]]
                self.assertEqual(len(on), 2)
                for r in on:
                    self.assertAlmostEqual(float(r[:, 0].min()), float(x.min()), delta=0.01, msg="no rail past it")
                ys = sorted(float(r[0, 1]) for r in on)
                self.assertAlmostEqual(ys[1] - ys[0], railways.GAUGE_M + railways.RAIL_HEAD, delta=0.002)

    def test_a_road_beside_the_track_does_not_stretch_the_deck(self):
        """The deck's roads are the ones that cut the 3D track (railways.true_crossers): a service road running beside the
        track from the crossing, its carriageway within CROSSING_PAD_M of the track's axis, left the 3D track drawn there
        while the deck ran on along it."""
        import rails
        import railxing
        _f, c, edge, west, east = self.mesh_x(True)
        ci = self.c_in
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(ci, 0.0), (ci, 250.0)], [(ci, 102.2), (ci + 25.0, 102.2)]],
                     ["standard_gauge", "secondary", "service"], subtypes=["rail", "road", "road"])
        with unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
            P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], flat)
            steel = P[np.unique(T[np.asarray(M) == mats.index(railways.STEEL)])][:, 0]
            with unittest.mock.patch.object(railxing, "ENABLED", True):
                ch = rails.tile_chunks(FRAME, 0, 0, [f], records=railways.crossing_records(FRAME, 0, 0, [f], flat))
        x = np.concatenate([np.asarray(k["n"])[:, 0] for k in ch if k["m"] == rails.DECK["m"]])
        self.assertAlmostEqual(float(steel[steel > c].min()), east, delta=0.01, msg="the 3D track as without it")
        self.assertAlmostEqual(float(x.max()), east, delta=0.01, msg="the deck stops where the track starts")

    def records_and_mesh(self, f, tx=0, ty=0, ground=flat):
        import rails
        import railxing
        with unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True), \
                unittest.mock.patch.object(railxing, "ENABLED", True):
            rec = railways.crossing_records(FRAME, tx, ty, [f], ground)
            P, T, UV, mats, M = railways.tile_mesh(FRAME, tx, ty, [f], ground, records=rec)
            ch = rails.tile_chunks(FRAME, tx, ty, [f], records=rec)
        steel = P[np.unique(T[np.isin(np.asarray(M), [k for k, m in enumerate(mats) if m in railways.STEEL_WORN])])]
        box = roads.tile_bbox(tx, ty)
        steel = steel + np.array([box[0], box[1], 0.0])     # (the mesh is about the tile's corner)
        decks = [np.asarray(k["n"])[:, :2] for k in ch if k["m"] == rails.DECK["m"]]
        return rec, steel, decks

    def assert_decks_meet_rails(self, rec, steel, decks, box):
        """Each deck end inside the tile meets the 3D rails: a rail vertex at the end's two rail offsets (the 3D track's
        last point before the crossing, its first after it)."""
        n_ends = 0
        for _fid, _c, line, hg in railways.crossing_panels(rec):
            for end, nxt in ((line[0], line[1]), (line[-1], line[-2])):
                if not (box[0] + 1 < end[0] < box[2] - 1 and box[1] + 1 < end[1] < box[3] - 1):
                    continue
                t = (nxt - end) / np.hypot(*(nxt - end))
                nrm = np.array([-t[1], t[0]])
                for side in (hg, -hg):
                    q = end + nrm * side
                    self.assertLess(float(np.min(np.hypot(*(steel[:, :2] - q).T))), 0.06, "a rail ends at the deck")
                n_ends += 1
        self.assertGreater(n_ends, 0)
        self.assertTrue(decks)

    def test_a_road_crossing_another_track_cuts_nothing_here_across_a_tile_seam(self):
        """Codex on ee2591a3: the deck's roads were the tile's true crossers, any track's: a road beside track A that
        crosses track B (in the next tile) stretched A's deck in one tile and not in the other. A crossing is a record
        of the track part it crosses, the same in every tile: A is cut only at the road crossing it, in both tiles."""
        lines = [[(-100.0, 100.0), (500.0, 100.0)],         # A, across the seam at x = 256
                 [(236.0, 0.0), (236.0, 250.0)],            # the road crossing A, 20 m before the seam
                 [(236.0, 102.2), (330.0, 102.2), (360.0, 160.0)],   # a road beside A, then across B, past the seam
                 [(345.0, -50.0), (345.0, 300.0)]]          # B, in the next tile
        f = features(lines, ["standard_gauge", "secondary", "service", "standard_gauge"],
                     subtypes=["rail", "road", "road", "rail"])
        got = {}
        for tx in (0, 1):
            rec, steel, decks = self.records_and_mesh(f, tx=tx)
            a = [(r, xy) for (fid, _c, _k, xy), r in zip(rec["rails"], rec["runs"]) if fid == "id000"]
            self.assertEqual(len(a), 1)
            r, xy = a[0]
            self.assertIsNotNone(r)
            self.assertEqual(len(r["runs"]), 1, "A cut at the road crossing it alone, not beside the other road")
            (ia, ib), = r["runs"].tolist()
            got[tx] = (float(xy[ia, 0]), float(xy[ib, 0]), float(r["start_t"][0]), float(r["end_t"][0]))
            self.assertLess(abs(float(xy[ia, 0]) - 232.0), 8.0)
            box = roads.tile_bbox(tx, 0)
            # the 3D track beside the service road (x 250..256 in tile 0, 258..320 in tile 1) is drawn
            beside = steel[(steel[:, 1] > 99.0) & (steel[:, 1] < 101.0)]
            lo, hi = (247.0, 256.0) if tx == 0 else (258.0, 320.0)
            xs = np.sort(beside[(beside[:, 0] > lo) & (beside[:, 0] < hi), 0])
            self.assertTrue(len(xs) and float(np.max(np.diff(np.r_[lo, xs, hi]))) < 3.0, "no gap beside the road")
            for d in decks:
                if np.abs(d[:, 1] - 100.0).max() < 1.0:
                    self.assertLess(float(d[:, 0].max()), 247.0, "no deck on A beside the service road")
            if tx == 0:
                self.assert_decks_meet_rails(rec, steel, decks, box)
        self.assertEqual(got[0], got[1], "the same crossing in both tiles")

    def test_a_road_over_the_track_in_plan_but_not_at_its_level_gets_no_deck(self):
        """The deck and the cut from one at-grade test: a road whose ground stands 3 m over the bed where it crosses in
        plan (a road on its own embankment, no bridge mapped) leaves the 3D track whole and gets no deck."""
        f = features([[(0.0, 100.0), (250.0, 100.0)], [(120.0, 0.0), (120.0, 250.0)]], ["standard_gauge", "secondary"],
                     subtypes=["rail", "road"])
        xy = np.c_[np.arange(0.0, 250.0, 2.0), np.full(125, 100.0)]
        road = np.c_[np.full(30, 120.0), np.linspace(0.0, 250.0, 30)]
        for dz, cut in ((0.4, True), (3.0, False)):
            crossers = [(road, 4.0, np.full(30, 10.0 + dz))]
            r = railways._part_crossings(xy, np.full(125, 10.0), crossers)
            self.assertEqual(r is not None, cut, dz)
            if r is not None:
                self.assertFalse(r["blk"][(xy[:, 0] < 110.0) | (xy[:, 0] > 130.0)].any())
        rec, steel, decks = self.records_and_mesh(f, ground=lambda q: np.where(np.abs(q[:, 0] - 120.5) < 30.0,
                                                                              10.0 + 0.0 * q[:, 0], 10.0))
        self.assertTrue(decks)          # (level: a deck)

    def test_skewed_and_curved_crossings_meet(self):
        """A road crossing the track at 35 degrees, and a track on a 120 m curve crossing a road: each deck end meets the
        3D rails (the records' edges), and no rail is drawn on the deck."""
        ang = np.radians(35.0)
        skew = features([[(0.0, 100.0), (250.0, 100.0)],
                         [(128.0 - 120.0 * np.cos(ang), 100.0 - 120.0 * np.sin(ang)),
                          (128.0 + 120.0 * np.cos(ang), 100.0 + 120.0 * np.sin(ang))]],
                        ["standard_gauge", "secondary"], subtypes=["rail", "road"])
        t = np.linspace(-0.9, 0.9, 60)
        arc = [(128.0 + 120.0 * np.sin(v), 120.0 - 120.0 * np.cos(v) + 20.0) for v in t]
        curve = features([arc, [(128.0, -20.0), (128.0, 250.0)]], ["standard_gauge", "tertiary"],
                         subtypes=["rail", "road"])
        for f in (skew, curve):
            rec, steel, decks = self.records_and_mesh(f)
            self.assert_decks_meet_rails(rec, steel, decks, roads.tile_bbox(0, 0))
            for _fid, _c, line, hg in railways.crossing_panels(rec):
                far = np.minimum(np.hypot(*(line - line[0]).T), np.hypot(*(line - line[-1]).T)) > 0.5
                mid = line[far]
                if len(mid):            # (no 3D rail over the deck's inner points)
                    t2 = np.gradient(line, axis=0)[far]
                    t2 /= np.hypot(*t2.T)[:, None]
                    q = mid + np.c_[-t2[:, 1], t2[:, 0]] * hg
                    d = np.min(np.hypot(*(steel[:, None, :2] - q[None, :, :]).T), axis=1)
                    self.assertGreater(float(d.min()), 0.2)

    def test_a_sparse_road_graded_in_one_tile_only_is_the_same_crossing_in_both(self):
        """Codex on b2a9b4b3: the at-grade test read a road's height at its segment's start through each tile's graded
        window (_mixed): a sparse road whose one segment starts 130 m from the crossing, inside tile 0's window on a
        3 m fill and outside tile 1's, was over the bed in tile 0 (no crossing, the track drawn) and at grade in tile 1
        (cut, a deck). The records read the road every STEP_M (its graded surface near the tile, the same at a point in
        every tile)."""
        f = features([[(-100.0, 100.0), (500.0, 100.0)], [(200.0, -30.0), (300.0, 230.0)]],
                     ["standard_gauge", "secondary"], subtypes=["rail", "road"])
        start = FRAME.geodetic_to_enu(*FRAME.enu_to_geodetic(200.0, -30.0, 0.0)[:2], 0.0)[:2]
        start = np.array([float(start[0]), float(start[1])])

        def graded(q):              # (the road's start on a 3 m fill the grading made)
            q = np.asarray(q, np.float64).reshape(-1, 2)
            return np.where(np.hypot(*(q - start).T) < 20.0, 13.0, 10.0)
        got = {}
        for tx in (0, 1):
            with unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
                rec = railways.crossing_records(FRAME, tx, 0, [f], graded, far_ground=flat)
            runs = [(xy, r) for (fid, _c, _k, xy), r in zip(rec["rails"], rec["runs"]) if fid == "id000"]
            self.assertEqual(len(runs), 1)
            xy, r = runs[0]
            self.assertIsNotNone(r, f"tile {tx}: the crossing")
            got[tx] = [(round(float(xy[a, 0]), 6), round(float(xy[b, 0]), 6), float(t0), float(t1))
                       for (a, b), t0, t1 in zip(r["runs"].tolist(), r["start_t"].tolist(), r["end_t"].tolist())]
        self.assertEqual(got[0], got[1])
        # (today's test, through tile 0's window: no crossing there)
        with unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", False):
            box = roads.tile_bbox(0, 0)
            ground = railways._mixed(graded, flat, box)
            (line, hw), = railways.crossings(FRAME, [f], box, reach=50.0)
            xy = railways.parts(FRAME, [f], box, clip=True)[0][3]
            blk = railways._blocked(xy, np.full(len(xy), 10.0),
                                    [(line, hw, np.asarray(ground(line), np.float64))])
            self.assertFalse(blk.any())

    def test_a_long_run_beside_the_road_never_crosses_the_seam_from_the_far_anchor(self):
        """Codex on 6e4f6408: a track inside a road's reach (not down the street) for 600 m, the road crossing it only
        past one tile's rail window: the next tile's run grew from that crossing back through the seam while the first
        tile, without the anchor, kept its track. A run reaches XING_RUN_MAX_M past its anchor at most: at the seam
        neither tile cuts."""
        f = features([[(-300.0, 100.0), (900.0, 100.0)],
                      [(0.0, 103.8), (660.0, 103.8), (700.0, 40.0)]],      # (3.8 m off: within 4.5, not 1 m inside)
                     ["standard_gauge", "secondary"], subtypes=["rail", "road"])
        for tx in (0, 1):
            with unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
                rec = railways.crossing_records(FRAME, tx, 0, [f], flat)
            (xy, r), = [(xy, r) for (fid, _c, _k, xy), r in zip(rec["rails"], rec["runs"]) if fid == "id000"]
            seam = np.abs(xy[:, 0] - 256.0) < 30.0
            self.assertFalse(r is not None and r["blk"][seam].any(), f"tile {tx}: nothing cut at the seam")
            if r is not None:
                for a, b in r["runs"].tolist():
                    self.assertGreater(float(xy[a, 0]), 660.0 - railways.XING_RUN_MAX_M - 10.0,
                                       "only round the crossing at x ~ 662")

    def test_the_roads_graded_surface_tells_the_crossing(self):
        """Codex on 6e4f6408: on the natural ground alone a road in a 4 m cut the grading made met the bed at grade (its
        track replaced by a deck on the road below), and a road filled up to the track's level across a dip did not.
        The records read the roads' graded surface near the tile."""
        f = features([[(-100.0, 100.0), (360.0, 100.0)], [(120.0, -100.0), (120.0, 300.0)]],
                     ["standard_gauge", "secondary"], subtypes=["rail", "road"])
        x0 = float(railways.crossings(FRAME, [f], roads.tile_bbox(0, 0), reach=50.0)[0][0][0, 0])

        def runs_of(graded, natural):
            with unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
                rec = railways.crossing_records(FRAME, 0, 0, [f], graded, far_ground=natural)
            return [r for (fid, _c, _k, _xy), r in zip(rec["rails"], rec["runs"]) if fid == "id000"][0]

        def on_road(q, inside, outside):
            q = np.asarray(q, np.float64).reshape(-1, 2)
            return np.where(np.abs(q[:, 0] - x0) < 1.0, inside, outside)
        # a cut: the graded road 4 m down where it crosses, the natural ground level with the bed
        self.assertIsNone(runs_of(lambda q: on_road(q, 6.0, 10.0), flat))
        # a fill across a dip: the natural ground 3 m down, the graded road at the track's level
        self.assertIsNotNone(runs_of(flat, lambda q: on_road(q, 7.0, 10.0)))

    def record_of(self, f, tx, ground, far_ground=None, fid="id000", lattice=False):
        with unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
            rec = railways.crossing_records(FRAME, tx, 0, [f], ground, far_ground=far_ground,
                                            **({"load": lambda k: None, "bed_elev": lambda la, lo: la * 0.0}
                                               if lattice else {}))
        (xy, r), = [(xy, r) for (i, _c, _k, xy), r in zip(rec["rails"], rec["runs"]) if i == fid]
        return xy, r

    @staticmethod
    def lattice(missing, bed=None):
        """railprofile's lattice standing in: bed(xy) (default the natural ground, 10 m: flat) at each point, NaN where
        missing(xy) holds (a point no node has) and for a tram (railprofile's own)."""
        import contextlib
        import railprofile

        def beds(_frame, _key, _load, _ground, rails_):
            out = []
            for _f, c_, _k, xy_ in rails_:
                q = np.asarray(xy_)[:, :2]
                z = np.full(len(xy_), 10.0) if bed is None else np.asarray(bed(q), np.float64)
                z[np.asarray(missing(q), bool)] = np.nan
                if c_ == "tram":
                    z[:] = np.nan
                out.append(z)
            return out
        stack = contextlib.ExitStack()
        stack.enter_context(unittest.mock.patch.object(railprofile, "ENABLED", True))
        stack.enter_context(unittest.mock.patch.object(railprofile, "beds", beds))
        return stack

    @staticmethod
    def runs_xy(xy, r):
        return [] if r is None else [(round(float(xy[a, 0]), 6), round(float(xy[b, 0]), 6), float(t0), float(t1))
                                     for (a, b), t0, t1 in zip(r["runs"].tolist(), r["start_t"].tolist(),
                                                               r["end_t"].tolist())]

    def test_a_shallow_crossing_past_the_seam_on_a_fill_is_one_crossing(self):
        """Codex on 2285667b: the bed the records tested was profiled on each tile's window (graded within 40 m of it,
        natural past it): a shallow crossing anchored 50 m past the seam, on a fill the grading made, had a graded bed in
        one tile and a natural one in the next, on either side of CROSSING_DZ, its run reaching back over the seam. In
        the server the bed is railprofile's lattice on the DEM, the same in every tile (here: the natural ground at the
        point, standing in for it); the roads' graded heights and the runs then agree in both tiles."""
        ang = np.radians(5.0)
        ax, ay = 305.0, 100.0
        road = [(ax - 200.0 * np.cos(ang), ay - 200.0 * np.sin(ang)), (ax + 200.0 * np.cos(ang), ay + 200.0 * np.sin(ang))]
        f = features([[(-300.0, 100.0), (900.0, 100.0)], road], ["standard_gauge", "secondary"],
                     subtypes=["rail", "road"])
        for fill, crossing in ((1.0, True), (2.5, False)):
            def graded(q, fill=fill):           # (a fill round the anchor, road and ground alike)
                q = np.asarray(q, np.float64).reshape(-1, 2)
                return np.where(np.abs(q[:, 0] - ax) < 30.0, 10.0 + fill, 10.0)
            got, blk = [], []
            for tx in (0, 1):
                with self.lattice(lambda xy_: np.zeros(len(xy_), bool)):
                    xy, r = self.record_of(f, tx, graded, far_ground=flat, lattice=True)
                got.append(self.runs_xy(xy, r))
                blk.append(r is not None and bool(r["blk"][np.abs(xy[:, 0] - ax) < 28.0].any()))
            self.assertEqual(got[0], got[1], f"fill {fill}: the same crossing in both tiles")
            self.assertEqual(blk, [crossing, crossing], f"fill {fill}: at grade on the fill or not, in both")
            if crossing:
                self.assertLess(min(a for a, _b, _t0, _t1 in got[0]), 260.0, "its run over the seam")

    def test_a_brush_by_the_seam_is_no_street_running_whatever_one_tile_sees_further_on(self):
        """Codex on 2285667b: street_along qualified a road by its samples on the whole clipped part: a 6 m brush by the
        seam became a cut in the tile that also held a 30 m street-running stretch 350 m on, not in the other. Each
        stretch qualifies on its own."""
        f = features([[(-300.0, 100.0), (900.0, 100.0)],
                      [(240.0, 112.0), (252.0, 102.0), (254.0, 102.0), (266.0, 112.0), (580.0, 112.0),
                       (592.0, 102.0), (632.0, 102.0), (644.0, 112.0)]],
                     ["standard_gauge", "secondary"], subtypes=["rail", "road"])
        for tx in (0, 1):
            xy, r = self.record_of(f, tx, flat)
            near = np.abs(xy[:, 0] - 253.0) < 20.0
            self.assertFalse(r is not None and r["blk"][near].any(), f"tile {tx}: nothing cut by the brush")
        xy, r = self.record_of(f, 1, flat)
        self.assertTrue(r is not None and r["blk"][np.abs(xy[:, 0] - 615.0) < 10.0].any(), "the street running cut")

    def test_a_lower_road_under_a_raised_approach_is_no_crossing(self):
        """Codex on 736a6b57: the records tested the natural ground while the mesh drew a raised approach: a road under it,
        level with the ground, was taken for a level crossing. The records test the bed the mesh draws (prof)."""
        line = np.c_[np.arange(0.0, 250.0, railways.STEP_M), np.full(125, 100.0)]
        raised = 10.0 + np.clip(4.0 - np.abs(line[:, 0] - 120.0) * 0.02, 0.0, None)
        road = np.c_[np.full(60, 120.0), np.linspace(0.0, 250.0, 60)]
        self.assertIsNone(railways._part_crossings(line, raised, [(road, 4.0, np.full(60, 10.0))]),
                          "4 m under the approach: no crossing")
        self.assertIsNotNone(railways._part_crossings(line, np.full(125, 10.0), [(road, 4.0, np.full(60, 10.0))]))

    def test_a_shallow_crossing_with_missing_lattice_beds_is_one_crossing_in_both_tiles(self):
        """Codex on 4a6ac09d: where the lattice has no bed the mesh and the records took railways.profile's bed on the
        tile's window (graded within 40 m of the tile, natural past it): a shallow crossing anchored 60 m inside one tile,
        on a road graded 2 m over the ground, met a graded bed in one tile and a natural one in the next. Those points
        are laid on the natural ground averaged along the part (_beds_fit), the same in both, and (a long gap) never
        decide a crossing (Codex on 2db52853): the same records in both tiles, none in the gap."""
        ang = np.radians(5.0)
        ax, ay = 316.0, 100.0                               # (60 m inside tile 1, 60 m past tile 0's box)
        road = [(ax - 200.0 * np.cos(ang), ay - 200.0 * np.sin(ang)), (ax + 200.0 * np.cos(ang), ay + 200.0 * np.sin(ang))]
        f = features([[(-300.0, 100.0), (900.0, 100.0)], road], ["standard_gauge", "secondary"],
                     subtypes=["rail", "road"])

        def graded(q):                                      # (the road and its ground filled 1.2 m round the anchor)
            q = np.asarray(q, np.float64).reshape(-1, 2)
            return np.where(np.abs(q[:, 0] - ax) < 40.0, 11.2, 10.0)
        got, beds = [], []
        for tx in (0, 1):
            with self.lattice(lambda xy_: np.abs(xy_[:, 0] - ax) < 70.0):     # (no node has these points)
                with unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
                    rec = railways.crossing_records(FRAME, tx, 0, [f], graded, far_ground=flat, load=lambda k: None,
                                                    bed_elev=lambda la, lo: la * 0.0)
            (xy, r, zb), = [(xy, r, zb) for (fid, _c, _k, xy), r, (zb, _zg) in zip(rec["rails"], rec["runs"], rec["prof"])
                            if fid == "id000"]
            got.append(self.runs_xy(xy, r))
            near = np.abs(xy[:, 0] - ax) < 60.0
            beds.append(dict(zip(np.round(xy[near, 0], 3).tolist(), zb[near].tolist())))
        self.assertEqual(got[0], got[1], "the same crossing in both tiles")
        self.assertFalse([a for a, b, _t0, _t1 in got[0] if a < ax + 70.0 and b > ax - 70.0],
                         "none decided in the long gap (its fallback bed only drawn)")
        shared = sorted(set(beds[0]) & set(beds[1]))
        self.assertTrue(shared)
        self.assertEqual([beds[0][x] for x in shared], [beds[1][x] for x in shared], "the same bed in both tiles")
        self.assertEqual(set(beds[0].values()), {10.0}, "the natural ground, not the graded window")

    def test_the_natural_ground_fallback_is_the_same_wherever_the_part_is_clipped(self):
        def hilly(q):
            q = np.asarray(q, np.float64).reshape(-1, 2)
            return 10.0 + 3.0 * np.sin(q[:, 0] / 17.0) + 0.01 * q[:, 1]
        line = np.c_[np.arange(-200.0, 700.0, railways.STEP_M), np.full(450, 100.0)]
        a, b = railways._smooth_ground(line[:300], hilly), railways._smooth_ground(line[150:], hilly)
        n = railways.FIT_SMOOTH_N
        np.testing.assert_array_equal(a[150 + n:300 - n], b[n:150 - n])

    def test_a_vertex_budget_retry_lays_no_deck_for_a_track_it_left_out(self):
        """Codex on fbd6197a: the decks came from the whole record while a vertex budget's retry left the lowest-ranked
        tracks out of the 3D mesh: panels on the road with the track gone either side. The decks are laid for the parts
        tile_mesh drew (records' kept)."""
        import rails
        import railxing
        f = features([[(-50.0, 100.0), (300.0, 100.0)], [(90.0, 140.0), (150.0, 140.0)],
                      [(120.0, 0.0), (120.0, 250.0)]],
                     ["standard_gauge", "standard_gauge", "secondary"], subtypes=["rail", "rail", "road"])
        with unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True), \
                unittest.mock.patch.object(railxing, "ENABLED", True), \
                unittest.mock.patch.object(railways, "_sleepers", lambda *a, **k: None):   # (ballast and rails only)
            rec = railways.crossing_records(FRAME, 0, 0, [f], flat)
            full = railways.tile_mesh(FRAME, 0, 0, [f], flat, records=rec)
            self.assertEqual(len(railways.crossing_panels(rec)), 2)
            rec = railways.crossing_records(FRAME, 0, 0, [f], flat)
            with unittest.mock.patch.object(railways, "TILE_VERTS_MAX", len(full[0]) - 1):
                cut = railways.tile_mesh(FRAME, 0, 0, [f], flat, records=rec)
            ch = rails.tile_chunks(FRAME, 0, 0, [f], records=rec)
        self.assertLess(len(cut[0]), len(full[0]))
        self.assertEqual(len(rec["kept"]), 1)
        panels = railways.crossing_panels(rec)
        self.assertEqual(len(panels), 1)
        self.assertEqual(panels[0][0], "id000", "the long track kept, the short one left out")
        decks = [np.asarray(k["n"])[:, 1] for k in ch if k["m"] == rails.DECK["m"]]
        self.assertTrue(decks and all(float(np.abs(y - 100.0).max()) < 1.0 for y in decks), "its deck alone")

    def test_a_shallow_street_entry_leaves_no_raised_track_in_the_carriageway(self):
        """Codex on 2e6a8130: the run's cap (60 m then) stopped a crossing 3 degrees shallow while the track still lay in
        the carriageway: its raised ballast in the lane 3.3 m from the road's centre. XING_RUN_MAX_M covers a crossing
        down to ~2 degrees: no 3D rail inside the carriageway."""
        ang = np.radians(3.0)
        road = [(128.0 - 400.0 * np.cos(ang), 100.0 - 400.0 * np.sin(ang)),
                (128.0 + 400.0 * np.cos(ang), 100.0 + 400.0 * np.sin(ang))]
        f = features([[(-200.0, 100.0), (500.0, 100.0)], road], ["standard_gauge", "secondary"],
                     subtypes=["rail", "road"])
        hw = roads.road_specs(f)[1].width / 2
        (line, _hw), = railways.crossings(FRAME, [f], roads.tile_bbox(0, 0), reach=50.0)
        rec, steel, decks = self.records_and_mesh(f)
        a, b = line[0, :2], line[-1, :2]
        t = np.clip(((steel[:, :2] - a) @ (b - a)) / float((b - a) @ (b - a)), 0.0, 1.0)
        d = np.hypot(*(steel[:, :2] - (a + t[:, None] * (b - a))).T)
        self.assertGreater(float(d.min()), hw - 0.05, "no rail on the carriageway")
        self.assertTrue(decks)

    def test_every_copy_of_a_road_is_a_crossing_candidate(self):
        """Codex on 2e6a8130: crossings() keeps the first copy of a road met: a cell's copy ending short of the track hid
        the next cell's copy holding the crossing in one tile, while the next tile, without the short copy, had it. The
        records take every copy."""
        track = [(-300.0, 100.0), (900.0, 100.0)]
        short = features([track, [(250.0, 0.0), (250.0, 60.0)]], ["standard_gauge", "secondary"],
                         subtypes=["rail", "road"])
        full = features([track, [(250.0, 0.0), (250.0, 250.0)]], ["standard_gauge", "secondary"],
                        subtypes=["rail", "road"])
        got = []
        for tx, cells in ((0, [short, full]), (1, [full])):
            with unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
                rec = railways.crossing_records(FRAME, tx, 0, cells, flat)
            (xy, r), = [(xy, r) for (fid, _c, _k, xy), r in zip(rec["rails"], rec["runs"]) if fid == "id000"]
            got.append(self.runs_xy(xy, r))
        self.assertEqual(got[0], got[1])
        self.assertTrue(got[0])

    def test_a_real_siding_beside_a_through_track_keeps_its_buffer_stop(self):
        """Codex on 4a6ac09d: any point of another part near the line ahead past the road counted as the siding going on,
        so a through track beside a real siding took its buffer stop. The far side must hold the other part's END,
        running on away from the road, of the same gauge and level."""
        street = (np.array([[100.0, -30.0], [100.0, 30.0]]), 3.5)
        siding = self.part("s", 0.0, 90.0)
        through = ("t", "standard_gauge", "ground", np.c_[np.arange(-50.0, 300.1, 2.0), np.full(176, 2.5)])
        self.assertIn(90, self.ends([siding, through], street), "a through track passing by: the stop stays")
        cont = [siding, self.part("b", 110.0, 200.0)]
        self.assertEqual(self.ends(cont, street), [0, 200], "the same track's end beyond: no stop")
        back = [siding, ("b", "standard_gauge", "ground", self.part("b", 110.0, 200.0)[3][::-1])]
        self.assertEqual(self.ends(back, street), [0, 200], "the far part mapped the other way round: its end still")
        narrow = [siding, ("b", "narrow_gauge", "ground", self.part("b", 110.0, 200.0)[3])]
        self.assertIn(90, self.ends(narrow, street), "another gauge: not this track")

    def test_crossing_edges_at_a_vertex_meet_the_visible_track(self):
        """Codex on 4a6ac09d: an edge fraction of exactly 0 or 1 adds no point (the vertex is the edge), so the deck must
        end at that vertex and the vertex be the visible run's end (not blocked); and two runs one clear sample apart
        leave no gap. Each deck end is a point the 3D track ends at."""
        xy = np.c_[np.arange(0.0, 40.0, 2.0), np.zeros(20)]
        zb = np.zeros(20)
        blk = np.zeros(20, bool)
        blk[[5, 6, 7, 9, 10]] = True
        cases = [([[5, 7], [9, 10]], [0.0, 0.25], [1.0, 1.0]),      # (edges at vertices 4 and 8, 8 shared, then 11)
                 ([[5, 7], [9, 10]], [0.5, 0.0], [0.5, 0.75]),       # (inside sections, and at vertex 8)
                 ([[5, 7], [9, 10]], [1.0, 1.0], [0.0, 0.0])]        # (at the runs' own first and last vertices)
        for runs, t0, t1 in cases:
            rec = {"blk": blk, "runs": np.asarray(runs, np.int64), "start_t": np.asarray(t0), "end_t": np.asarray(t1)}
            x2, z2, b2, src = railways._insert_edges(xy, zb, rec)
            self.assertFalse(b2[src < 0].any(), "an added edge is the visible track's")
            panels = railways.crossing_panels({"rails": [("t", "standard_gauge", "ground", xy)], "runs": [rec],
                                               "half_g": [0.75]})
            self.assertEqual(len(panels), 2)
            for _f, _c, line, _hg in panels:
                for end in (line[0], line[-1]):
                    k = int(np.argmin(np.hypot(*(x2 - end).T)))
                    self.assertLess(float(np.hypot(*(x2[k] - end))), 1e-9, "the deck ends at a point of the track")
                    self.assertFalse(b2[k], "a point the 3D track is drawn to")
            gap = panels[1][2][0][0] - panels[0][2][-1][0]
            self.assertGreaterEqual(gap, 0.0)
            if gap > 0.0:               # (between them the visible track: at least its two edge points)
                mid = (x2[:, 0] >= panels[0][2][-1][0] - 1e-9) & (x2[:, 0] <= panels[1][2][0][0] + 1e-9)
                self.assertFalse(b2[mid].any())

    def test_missing_lattice_beds_keep_bridges_and_approach_lifts(self):
        """Codex on 783eb768: every missing lattice bed went to the natural ground, so a tram bridge (railprofile never
        has trams) lay on the terrain under it and a raised approach with a missing stretch dropped to the ground (and a
        road under it became a level crossing). Bridges, tunnels and trams keep _beds' own; a ground part's gap is filled
        between the lattice's points either side."""
        lattice_kw = {"load": lambda k: None, "bed_elev": lambda la, lo: la * 0.0}
        # (a raised approach: the lattice's ramp 4 m up at x 120, its points 106..134 missing; a road under it there)
        f = features([[(-100.0, 100.0), (400.0, 100.0)], [(120.0, 0.0), (120.0, 250.0)]], ["standard_gauge", "secondary"],
                     subtypes=["rail", "road"])

        def ramp(q):
            return 10.0 + np.clip(4.0 - np.abs(q[:, 0] - 120.0) * 0.02, 0.0, None)
        with self.lattice(lambda q: np.abs(q[:, 0] - 120.0) < 14.0, ramp), \
                unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
            rec = railways.crossing_records(FRAME, 0, 0, [f], flat, far_ground=flat, **lattice_kw)
            mesh = railways.tile_mesh(FRAME, 0, 0, [f], flat, far_ground=flat, records=rec, **lattice_kw)
        (xy, zb, r), = [(xy, zb, r) for (fid, _c, _k, xy), (zb, _zg), r in zip(rec["rails"], rec["prof"], rec["runs"])
                        if fid == "id000"]
        gap = np.abs(xy[:, 0] - 120.0) < 14.0            # (28 m: under FIT_GAP_M)
        self.assertGreater(float(zb[gap].min()), 13.5, "the approach's lift kept across the missing stretch")
        self.assertIsNone(r, "the road 3.6 m under the approach: no crossing")
        self.assertIsNotNone(mesh)
        # (a tram bridge: no lattice bed at all; _beds' own, its deck as railways.profile lays it)
        t = features([[(-100.0, 140.0), (400.0, 140.0)]], ["tram"], subtypes=["rail"], flags=[(0, "is_bridge")])
        with self.lattice(lambda q: np.zeros(len(q), bool)), \
                unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
            rec = railways.crossing_records(FRAME, 0, 0, [t], flat, far_ground=flat, **lattice_kw)
            want = railways._beds(FRAME, rec["rails"], rec["ground"], [], lattice_kw["load"], lattice_kw["bed_elev"])
        self.assertTrue(rec["rails"])
        for (zb, _g), (zw, _gw) in zip(rec["prof"], want):
            np.testing.assert_array_equal(zb, zw)

    def test_a_lattice_gap_is_filled_the_same_wherever_the_part_is_clipped(self):
        """Codex on 81d8a18f: a gap's fill depended on whether the tile's clip held both its ends (one tile interpolated,
        the next held the one end it saw). A gap of FIT_GAP_M or less is filled between its ends (both inside every
        clip that draws near it), any other, or one running to the clip's end, on the natural ground: the same at
        every point in both clips but within FIT_GAP_M of their ends."""
        def hilly(q):
            q = np.asarray(q, np.float64).reshape(-1, 2)
            return 10.0 + 2.0 * np.sin(q[:, 0] / 23.0)
        line = np.c_[np.arange(0.0, 800.0, railways.STEP_M), np.full(400, 0.0)]
        z = 10.0 + 0.03 * line[:, 0]
        z[90:100] = np.nan                                  # (18 m: filled between its ends)
        z[200:300] = np.nan                                 # (200 m: the natural ground)
        for lo, hi in ((0, 260), (150, 400), (0, 400), (230, 400)):     # (clips holding one, both or no end of it)
            got = railways._fill_gaps(line[lo:hi], z[lo:hi], hilly)
            full = railways._fill_gaps(line, z, hilly)
            n = int(railways.FIT_GAP_M / railways.STEP_M) + railways.FIT_SMOOTH_N
            inner = slice(n if lo else 0, (hi - lo) - n if hi < 400 else hi - lo)
            np.testing.assert_array_equal(got[inner], full[lo:hi][inner], f"clip {lo}..{hi}")
        full = railways._fill_gaps(line, z, hilly)
        np.testing.assert_allclose(full[90:100], 10.0 + 0.03 * line[90:100, 0], atol=1e-9)
        np.testing.assert_array_equal(full[200:300], railways._smooth_ground(line, hilly)[200:300])

    def test_a_lattice_gap_across_the_seam_is_the_same_bed_in_both_tiles(self):
        """Codex on 81d8a18f: a lattice gap across the seam whose far end lay outside one tile's window was held at its
        near end there and interpolated in the next tile. Both tiles lay the same bed near the seam."""
        f = features([[(-300.0, 100.0), (900.0, 100.0)]], ["standard_gauge"], subtypes=["rail"])
        kw = {"load": lambda k: None, "bed_elev": lambda la, lo: la * 0.0}

        def ramp(q):
            return 10.0 + 0.02 * q[:, 0]
        beds = []
        for tx in (0, 1):
            with self.lattice(lambda q: (q[:, 0] > 200.0) & (q[:, 0] < 470.0), ramp), \
                    unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
                rec = railways.crossing_records(FRAME, tx, 0, [f], flat, far_ground=flat, **kw)
            (xy, zb), = [(xy, zb) for (fid, _c, _k, xy), (zb, _g) in zip(rec["rails"], rec["prof"]) if fid == "id000"]
            near = np.abs(xy[:, 0] - 256.0) < 40.0
            beds.append(dict(zip(np.round(xy[near, 0], 3).tolist(), zb[near].tolist())))
        shared = sorted(set(beds[0]) & set(beds[1]))
        self.assertTrue(shared)
        self.assertEqual([beds[0][x] for x in shared], [beds[1][x] for x in shared])

    def test_a_long_lattice_gap_never_makes_a_crossing(self):
        """Codex on 2db52853: a gap over FIT_GAP_M goes on the natural ground, and under a raised approach (a 44 m gap)
        that dropped the bed 3.6 m to the road below: a grade-separated road taken for a level crossing, the track cut
        and a deck laid. The fallback's heights are drawn, never a crossing: only the lattice's own beds and a short
        gap's decide one."""
        kw = {"load": lambda k: None, "bed_elev": lambda la, lo: la * 0.0}
        f = features([[(-100.0, 100.0), (400.0, 100.0)], [(120.0, 0.0), (120.0, 250.0)]], ["standard_gauge", "secondary"],
                     subtypes=["rail", "road"])

        def ramp(q):
            return 10.0 + np.clip(4.0 - np.abs(q[:, 0] - 120.0) * 0.02, 0.0, None)
        with self.lattice(lambda q: np.abs(q[:, 0] - 120.0) < 22.0, ramp), \
                unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
            rec = railways.crossing_records(FRAME, 0, 0, [f], flat, far_ground=flat, **kw)
            mesh = railways.tile_mesh(FRAME, 0, 0, [f], flat, far_ground=flat, records=rec, **kw)
        (xy, zb, r), = [(xy, zb, r) for (fid, _c, _k, xy), (zb, _zg), r in zip(rec["rails"], rec["prof"], rec["runs"])
                        if fid == "id000"]
        gap = np.abs(xy[:, 0] - 120.0) < 22.0
        self.assertLess(float(zb[gap].max()), 11.0, "the long gap drawn on the natural ground")
        self.assertIsNone(r, "but no crossing from it: the track kept, no deck")
        self.assertIsNotNone(mesh)
        # (the same road at the lattice's own level: a crossing)
        with self.lattice(lambda q: np.zeros(len(q), bool)), \
                unittest.mock.patch.object(railways, "RAIL_ROAD_FIT", True):
            rec = railways.crossing_records(FRAME, 0, 0, [f], flat, far_ground=flat, **kw)
        self.assertIsNotNone([r for (fid, *_x), r in zip(rec["rails"], rec["runs"]) if fid == "id000"][0])
