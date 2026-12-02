"""Tunnel entrances (2026-11-12, the user: "focus on tunnel entrances ... Many entrances are broken or ugly and look
nothing like the real version"): the structure at a mouth built from the ground round it (portals.fit / structure,
earthfast.portal_mesh), the tube's outside where the ground does not cover it (portals.cover), the look from the
road and the ground (earthfast.portal_style)."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import portals  # noqa: E402
import roadmesh  # noqa: E402
import roads  # noqa: E402


def _tube(cls, elev, line=((-100, 0), (100, 0))):
    from test_roads import features, FRAME
    f = features([list(line)], [cls], flags=[(0, "is_tunnel")])
    tp = roads.TunnelProfiles(FRAME, lambda key: f, elev)
    ch = roads._tunnel_chunks(tp, [f], (-128.0, -128.0, 128.0, 128.0))
    return [c for c in ch if c.get("tunnel")]


def _ridge(peak=40.0, slope=0.8, half=30.0):
    """A ridge over x in (-half, half) rising `slope` per m from 10 m to 10 + peak, flat ground beyond."""
    from test_roads import LON, M_LON

    def elev(la, lo):
        e = (np.asarray(lo) - LON) * M_LON
        return 10.0 + np.clip((half + 20.0 - np.abs(e)) * slope, 0.0, peak)
    return elev


@unittest.skipUnless(portals.ON, "BNE_PORTALS=0")
class Entrance(unittest.TestCase):
    def test_only_an_overhead_crossing_shortens_a_projecting_hood(self):
        args = (True, 6.8, 10.0, 0.0)
        base = portals.fast._ef.portal_style(*args)
        self.assertEqual(base, 0)
        for samples, expected in (([0.0, np.nan], base), ([8.0, np.nan], base), ([5.0, np.nan], 1)):
            crossing = (np.array(samples), roads.TUNNEL_LOW_H, portals.LINTEL_MIN)
            self.assertEqual(portals.fast._ef.portal_style(*args, crossing), expected)

    def test_an_underwater_tube_s_cover_lies_under_thin_ground(self):
        # (t1k, Codex round 2) a solved underwater part's tube chunks carry "uw_cover" out of _tunnel_chunks, and
        # roadmesh.tunnel tops its cover (the tube's outside where the ground covers it under COVER_NEED)
        # portals.COVER_OVER_BOX over the crown, not COVER_OVER: at Holland's mouths 0.3 m stood over the sidewalk
        from unittest import mock
        from test_roads import features, FRAME
        box = (-128.0, -128.0, 128.0, 128.0)
        f = features([[(-100, 0), (100, 0)]], ["primary"], flags=[(0, "is_tunnel")])
        tp = roads.TunnelProfiles(FRAME, lambda key: f, _ridge())
        base = [c for c in roads._tunnel_chunks(tp, [f], box) if c.get("tunnel")]
        ids = {str(p[0]).split("#")[0] for p in tp.parts([f], box)}
        self.assertTrue(ids)
        with mock.patch.object(roads, "UNDERWATER_BOX", True), \
                mock.patch.object(roads.TunnelProfiles, "subsea", property(lambda self: ids)):
            uw = [c for c in roads._tunnel_chunks(tp, [f], box) if c.get("tunnel")]
        self.assertTrue(uw and all(c.get("uw_cover") for c in uw))
        self.assertFalse(any(c.get("uw_cover") for c in base))
        th = max(float(c.get("tunnel_h") or roadmesh.TUNNEL_H) for c in uw)

        def tops(chunks):
            P = roadmesh.tunnel(chunks, (0.0, 0.0, 0.0))[0]
            z0 = min(float(np.asarray(c["n"])[:, 2].min()) for c in chunks)
            return P[:, 2] - z0
        b, u = tops(base), tops(uw)
        self.assertTrue(np.isclose(b, th + portals.COVER_OVER, atol=0.02).any(), "the cover's top as before")
        self.assertFalse(np.isclose(u, th + portals.COVER_OVER, atol=0.02).any())
        self.assertTrue(np.isclose(u, th + portals.COVER_OVER_BOX, atol=0.02).any(), "its top 5 cm over the crown")

    def test_a_mountain_bore_gets_a_headwall_not_a_slab(self):
        tube = _tube("primary", _ridge())
        self.assertTrue(tube)
        fits = [f for c in tube for f in (c.get("fit") or []) if f is not None]
        self.assertTrue(fits, "each mouth has its ground fit")
        P, T, UV, mats, M = roadmesh.tunnel(tube, (0.0, 0.0, 0.0))
        # the old face stood PORTAL_FRAME (6 m) beside the opening at the vault's height + 6 m: a slab on the hillside.
        # Now nothing of the structure stands more than its parapet over the ground beside the opening ...
        th = max(float(c.get("tunnel_h") or roadmesh.TUNNEL_H) for c in tube)
        hw = float(tube[0]["w"]) / 2 + roadmesh.TUNNEL_SHOULDER
        self.assertLess(np.abs(P[:, 1]).max(), hw + portals.FACE_SIDE + 2.0, "no frame 6 m beside the opening")
        # ... and its top over the opening is no higher than the opening needs (th + top_max)
        z0 = min(float(np.asarray(c["n"])[:, 2].min()) for c in tube)
        self.assertLess(P[:, 2].max(), z0 + th + max(lk[6] for lk in portals.LOOKS.values()) + 0.5)

    def test_a_road_over_the_mouth_keeps_its_surface(self):
        # the user's report 72 (Atlanta's infield tunnel, 2026-11-17): a service road passing over a mouth had the
        # headwall's parapet standing across its lanes. BNE_TUNNEL_ROAD_OVER: fit gives each column a crossing road
        # covers its cap (the road's lowest sample over the floor), whatever higher bank stands behind it
        from test_roads import features, FRAME
        elev = _ridge()
        x = -43.0               # (the mapped tube from x = -50; the road over it covered out to there: 7 m in)

        def fits(on):
            was = portals.ROAD_OVER_ON
            portals.ROAD_OVER_ON = on
            try:
                f = features([[(-100, 0), (100, 0)], [(x, -60), (x, 60)]], ["service", "residential"],
                             flags=[(0, "is_tunnel", 0.25, 0.75)])
                tp = roads.TunnelProfiles(FRAME, lambda key: f, elev)
                ch = [c for c in roads._tunnel_chunks(tp, [f], (-128.0, -128.0, 128.0, 128.0)) if c.get("tunnel")]
                return [ft for c in ch for ft in (c.get("fit") or []) if ft is not None]
            finally:
                portals.ROAD_OVER_ON = was
        off, on = fits(False), fits(True)
        self.assertTrue(off)
        self.assertTrue(all(ft.get("cap") is None for ft in off))
        capped = [ft for ft in on if ft.get("cap")]
        self.assertTrue(capped)
        for ft in capped:
            for c, g in zip(ft["cap"], ft["fg"]):
                self.assertTrue(c is None or c <= g + 1e-9)

    def test_the_generated_wall_stays_under_a_narrow_crossing_backed_by_a_bank(self):
        # Codex review of 80e9b3da: the road read on the 3 m row, a bank 9 m up on the 5 m row: taking the parapet
        # off the road's samples before the rows' max let the bank win, the parapet on top. The cap is per column
        # after the max, through to the mesh (portals.capped), the lintel LINTEL_MIN over the crown at least
        fitd = {"st": 1, "fx": [-8.0, -5.0, -2.5, 0.0, 2.5, 5.0, 8.0], "fg": [9.0] * 7, "ws": [2.0, 4.0], "wl": None,
                "wr": None, "rz": [0.0, 0.0], "sl": 3.0, "sr": 3.0, "sb": 0.0,
                "cap": [None, 6.0, 6.0, 6.0, 6.0, 6.0, None]}
        sec = roadmesh._tunnel_section(4.0, 4.5)
        args = (np.zeros(3), np.array([0.0, 1.0]), np.array([1.0, 0.0]), sec, 4.5, 4.0, 4.0)
        P, _T, _UV, _C = portals.structure(fitd, *args)
        on_road = np.abs(P[:, 1]) <= 4.9
        self.assertLessEqual(float(P[on_road, 2].max()), 6.0 + 1e-6)
        self.assertLessEqual(portals.crown_top(fitd, 4.5), 6.0 + 1e-6)
        P0, _T0, _UV0, _C0 = portals.structure(dict(fitd, cap=None), *args)
        self.assertGreater(float(P0[np.abs(P0[:, 1]) <= 4.9, 2].max()), 6.5, "(without the cap: the bank, th + top_max)")
        # a lone capped column beside the opening's core (the kernel puts its breakpoint at the core, between the
        # samples, and drops the sample near it): the generated top over it still under the road
        lone = dict(fitd, fx=[-8.0, -5.0, -4.5, -2.5, 0.0, 2.5, 5.0, 8.0], fg=[9.0] * 8,
                    cap=[None, None, 6.0, None, None, None, None, None])
        P1, _T1, _UV1, _C1 = portals.structure(lone, *args)
        near = np.abs(P1[:, 1] + 4.5) <= 0.3
        self.assertTrue(near.any())
        self.assertLessEqual(float(P1[near, 2].max()), 6.0 + 1e-6)
        # a road nearer the crown than LINTEL_MIN: the lintel stands LINTEL_MIN over the crown, said so
        _fg, tmin, short = portals.capped(dict(fitd, cap=[None, 4.6, 4.6, 4.6, 4.6, 4.6, None]), 4.5)
        self.assertEqual(tmin, portals.LINTEL_MIN)
        self.assertTrue(short)

    def test_flat_ground_beside_the_mouth_brings_the_headwall_down(self):
        # the headwall's top: the parapet over the ground where it is high, sloping down to end_min where it is low
        fitd = {"st": 1, "fx": [-8.0, -5.0, 0.0, 5.0, 8.0], "fg": [0.0, 0.0, 9.0, 0.0, 0.0], "ws": [2.0, 4.0],
                "wl": None, "wr": None, "rz": [0.0, 0.0], "sl": 3.0, "sr": 3.0}
        sec = roadmesh._tunnel_section(5.0, 6.8)
        P, T, UV, C = portals.structure(fitd, np.zeros(3), np.array([0.0, 1.0]), np.array([1.0, 0.0]), sec, 6.8, 5.0,
                                        4.0)
        self.assertTrue(len(T))
        ends = P[np.abs(P[:, 1]) > 7.9]
        lk = portals.LOOKS[1]
        self.assertLessEqual(ends[:, 2].max(), lk[8] + 1e-6, "the wall's ends at end_min where the ground is low")
        mid = P[np.abs(P[:, 1]) < 0.2]
        self.assertGreaterEqual(mid[:, 2].max(), 6.8 + lk[5] - 1e-6, "over the opening at least th + top_min")

    def test_thin_ground_over_a_full_tube_is_covered(self):
        # a long tube under a low saddle (the ground 1 m over its vault in the middle): the outside built there
        mid = np.c_[np.arange(0.0, 50.0, 5.0), np.zeros(10)]
        left = np.tile([0.0, 1.0], (10, 1))
        z = np.zeros(10)
        g = np.full(10, 20.0)
        g[4:6] = 6.0                    # under th + COVER_NEED
        sec = roadmesh._tunnel_section(5.0, 6.8)
        P, T, UV, C = portals.cover(mid, left, z, g, 5.0, 6.8, (False, False), 4.0, 1.0, sec)
        self.assertTrue(len(T))
        self.assertGreaterEqual(P[:, 2].max(), 6.8 + portals.COVER_OVER - 1e-6)
        self.assertTrue((np.asarray(C) == 1).any(), "soil on its top")
        self.assertTrue(((P[:, 0] >= 10.0 - 1e-6) & (P[:, 0] <= 35.0 + 1e-6)).all(), "only round the thin rows")
        # its ends inside the hill leave the tube's opening clear (no wall across the road)
        tri = P[np.asarray(T)]
        cen = tri.mean(1)
        ends = np.all(np.abs(tri[:, :, 0] - tri[:, :1, 0]) < 1e-6, axis=1)
        inside = ends & (np.abs(cen[:, 1]) < 4.0) & (cen[:, 2] > 0.2) & (cen[:, 2] < 4.0)
        self.assertFalse(inside.any(), "an end cap across the tube's opening")

    def test_a_record_s_cover_lies_under_the_ground_it_follows(self):
        # (T1) the ground 7.5 m over the floor: under th + COVER_NEED (bare), over th + COVER_OVER (the top follows it):
        # a record's tube's top FOLLOW_DIP under it (at the ground it was a second surface under the terrain: Seal
        # Beach), the same rows bare; a legacy tube's top as before
        import roadsys
        old = roadsys.TUNNELS
        self.addCleanup(setattr, roadsys, "TUNNELS", old)
        mid = np.c_[np.arange(0.0, 50.0, 5.0), np.zeros(10)]
        left = np.tile([0.0, 1.0], (10, 1))
        z = np.zeros(10)
        g = np.full(10, 20.0)
        g[3:7] = 7.5
        sec = roadmesh._tunnel_section(5.0, 6.8)

        def soil_top(rec, on):
            roadsys.TUNNELS = on
            P, T, UV, C = portals.cover(mid, left, z, g, 5.0, 6.8, (False, False), 4.0, 1.0, sec, rec=rec)
            tri = P[np.asarray(T)][np.asarray(C) == 1]
            tri = tri[(tri[:, :, 0].min(1) >= 15.0 - 1e-6) & (tri[:, :, 0].max(1) <= 30.0 + 1e-6)]     # (the thin rows)
            return float(tri[:, :, 2].max()), (float(P[:, 0].min()), float(P[:, 0].max()))
        top, span = soil_top(True, True)
        self.assertAlmostEqual(top, 7.5 - portals.FOLLOW_DIP, places=6)
        top0, span0 = soil_top(True, False)
        self.assertAlmostEqual(top0, 6.8 + portals.COVER_OVER, places=6)
        self.assertEqual(span, span0, "the same rows bare")
        self.assertAlmostEqual(soil_top(False, True)[0], 6.8 + portals.COVER_OVER, places=6)

    def test_styles_from_the_ground(self):
        import fast
        fast.require(portals.VERSION, "portal_style")
        ef = fast._ef
        self.assertEqual(ef.portal_style(True, 6.8, 10.0, 0.5), 0)    # a motorway bore into a mountain: a raked hood
        self.assertEqual(ef.portal_style(False, 6.8, 10.0, 0.5), 2)   # a lane's in a hillside
        self.assertEqual(ef.portal_style(True, 6.8, 1.0, 0.0), 1)     # under flat ground: cut-and-cover
        self.assertEqual(ef.portal_style(True, 6.8, 10.0, 4.0), 0)    # out of a rock cut into a hill: still a hood
        self.assertEqual(ef.portal_style(True, 6.8, 10.0, 9.5), 1)    # out of a trough deeper than the opening


class Box(unittest.TestCase):
    def test_a_major_road_s_low_tube_is_a_box(self):
        sec = roadmesh._tunnel_section(9.0, 5.0, low=True, box=True)
        top = sec[sec[:, 1] > 4.9]
        self.assertGreaterEqual(len(top), 2)
        self.assertGreater(np.ptp(top[:, 0]), 15.0, "a flat roof across")
        self.assertAlmostEqual(sec[:, 1].max(), 5.0)


@unittest.skipUnless(portals.ON, "BNE_PORTALS=0")
class NorwegianBareRock(unittest.TestCase):
    @staticmethod
    def fitted(country, enabled, **overrides):
        import countrybounds
        from geodesy import EnuFrame

        chunk = dict(n=[[0.0, 0.0, 10.0], [100.0, 0.0, 10.0]], m="road", deck=True, fixed=True, tunnel=True,
                     portal=[True, False], tunnel_len=100.0, tunnel_h=roadmesh.TUNNEL_H, w=7.0, **overrides)
        tunnels = SimpleNamespace(frame=EnuFrame(60.3, 12.0), _ground=lambda p: np.where(p[:, 0] >= 1.0, 25.0, 10.0))
        border = Mock()
        border.at.return_value = country
        with patch.object(portals, "NORWAY_ROCK_ON", enabled), patch.object(countrybounds, "bundled", return_value=border):
            return portals.fit(roads, tunnels, [], [chunk], [])[0]

    def test_foreign_mesh_is_byte_identical(self):
        foreign = [self.fitted("SE", mode) for mode in (False, True)]
        self.assertEqual(foreign[0], foreign[1])
        for before, after in zip(*(roadmesh.tunnel([ch], (0.0, 0.0, 0.0)) for ch in foreign)):
            if isinstance(before, np.ndarray):
                self.assertEqual(before.tobytes(), after.tobytes())
            else:
                self.assertEqual(before, after)

    def test_water_and_crossings_keep_existing_style(self):
        for change in ({"uw_cover": True}, {"cap_m": (7.0, None)}):
            self.assertEqual(self.fitted("NO", True, **change)["fit"][0]["st"], 2)

    @unittest.skipUnless(hasattr(portals.fast._ef, "portal_style_no"), "build earthfast with Norway rock portals")
    def test_compact_rock_face_preserves_the_aperture(self):
        base, rock = (self.fitted("NO", mode) for mode in (False, True))
        self.assertEqual(base["fit"][0]["st"], 2)
        self.assertEqual(rock["fit"][0]["st"], portals.BARE_ROCK)
        self.assertEqual((rock["n"], rock["tunnel_h"], rock["w"]), (base["n"], base["tunnel_h"], base["w"]))
        points, indices, _, materials, material_ids = roadmesh.tunnel([rock], (0.0, 0.0, 0.0))
        self.assertNotIn(roadmesh.PORTAL_COLLAR, materials)
        tris = points[indices[material_ids == materials.index(roadmesh.WALL_SCREE)]]
        self.assertGreater(len(tris), 0)
        self.assertLessEqual(float(tris[:, :, 2].max()), 10.0 + rock["tunnel_h"] + 0.81)
        # A forward ray through the open centre must miss the front and backing rock walls at driving height.
        face = tris[np.ptp(tris[:, :, 0], axis=1) <= 1e-8][:, :, 1:]
        self.assertGreater(len(face), 0)
        a, b, c = face.transpose(1, 0, 2)
        directions = np.stack((b - a, c - b, a - c), axis=1)
        for lateral in (-2.0, 0.0, 2.0):
            delta = np.array([lateral, 12.0]) - face
            cross = directions[:, :, 0] * delta[:, :, 1] - directions[:, :, 1] * delta[:, :, 0]
            self.assertFalse((np.all(cross > 0, axis=1) | np.all(cross < 0, axis=1)).any())


if __name__ == "__main__":
    unittest.main()
