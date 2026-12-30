"""Underwater tunnel consumers: synthetic geography, real generated profiles and water-volume bounds."""
import sys
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import roads
import grading
import geotiles
import roadmesh
import roadz
from test_roads import FRAME, LON, M_LON, features
from test_server import ServerHarness


class SubseaProfileTest(unittest.TestCase):
    def setup_bay(self, reverse=False, surface=None):
        lines = [[(-1200., 0.), (-400., 0.)], [(-400., 0.), (400., 0.)], [(400., 0.), (1200., 0.)]]
        if reverse: lines[1].reverse()
        f = features(lines, ["primary"] * 3, flags=[(i, "is_tunnel") for i in range(3)],
                     surfaces=[(i, surface) for i in range(3)] if surface else ())
        def ground(lat, lon):
            x = (np.asarray(lon) - LON) * M_LON
            return np.where(np.abs(x) < 600., -30., 5.)
        def water(lat, lon):
            x = (np.asarray(lon) - LON) * M_LON
            d = np.where(np.abs(x) < 600., 30., 0.)
            return d, np.where(d > 0, 0., np.nan)
        tp = roads.TunnelProfiles(FRAME, lambda key: f, ground)
        tp.raw = ground
        tp.wet = lambda lat, lon: water(lat, lon)[0]
        tp.water = water
        return tp, f

    def test_a_mapped_subsea_chain_is_built_including_its_landward_parts(self):
        tp, f = self.setup_bay()
        parts = tp.parts([f], (-1300., -100., 1300., 100.))
        self.assertTrue(parts, "a mapped subsea tunnel must not be discarded solely because its chain crosses water")
        self.assertGreaterEqual(len(parts), 3)
        samples = [(xy, z) for _fid, _spec, xy, z, _lon in parts]
        inside = np.concatenate([z[np.abs(xy[:, 0]) < 500.] for xy, z in samples])
        self.assertTrue(len(inside))
        self.assertLessEqual(float(inside.max()), -30. - roads.TUNNEL_COVER + .02)

    def test_a_bore_passes_below_a_dry_tunnel_it_crosses(self):
        # (GitHub #1059, New York: the Hugh L. Carey Tunnel 2-3 m under the Battery Park Underpass, walls in the lanes)
        def ground(lat, lon):
            return np.where(np.abs((np.asarray(lon) - LON) * M_LON) < 600., -6., 5.)

        def water(lat, lon):
            d = np.where(np.abs((np.asarray(lon) - LON) * M_LON) < 600., 6., 0.)
            return d, np.where(d > 0, 0., np.nan)

        def floors(cls, x=-900.0):
            f = features([[(-1200., 0.), (1200., 0.)], [(x, -300.), (x, 300.)]], ["primary", cls],
                         flags=[(i, "is_tunnel") for i in range(2)])
            tp = roads.TunnelProfiles(FRAME, lambda key: f, ground)
            tp.raw, tp.wet, tp.water = ground, lambda lat, lon: water(lat, lon)[0], water
            tp.parts([f], (-1300., -400., 1300., 400.))
            (_s, xy, z, _lo), dry = [tp.done[(str(fid), 0)] for fid in f.ids]
            return xy, z, (np.interp(0., dry[1][:, 1], dry[2]) if dry is not None else np.nan)

        xy, z, over = floors("motorway")
        at = float(np.interp(-900., xy[:, 0], z))
        self.assertLess(at + roadmesh.TUNNEL_H, over - 0.5)                 # its vault under the other's floor
        s = np.r_[0., np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
        self.assertLessEqual(np.max(np.abs(np.diff(z) / np.diff(s))), .08001)
        # a garage's way over it changes nothing, nor does a crossing too near the portal to get below
        _xy, plain, _o = floors("service")
        self.assertGreater(float(np.interp(-900., xy[:, 0], plain)), at + 1.)
        _xy, near, _o = floors("motorway", -1180.0)
        np.testing.assert_allclose(near, plain, atol=1e-6)

    def test_reversed_source_parts_have_one_floor_and_no_internal_portals(self):
        tp, f = self.setup_bay(reverse=True)
        tp.parts([f], (-1300., -100., 1300., 100.))
        a, b, c = [tp.done[(str(fid), 0)] for fid in f.ids]
        self.assertAlmostEqual(a[2][-1], b[2][-1], delta=1e-5)
        self.assertAlmostEqual(b[2][0], c[2][0], delta=1e-5)
        for pid, sections in tp.sections.items():
            for index, (a, b, kind) in enumerate(sections):
                if not kind: continue
                mouth = tp.mouth(f"{pid}#{index}")
                if pid.startswith(str(f.ids[1]) + "."): self.assertEqual(mouth, (False, False))
        for _sp, xy, z, _lo in tp.done.values():
            s = np.r_[0., np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
            self.assertLessEqual(np.max(np.abs(np.diff(z) / np.diff(s))), .08001)

    def test_grading_reads_the_same_region_profile_without_reentering_a_grader(self):
        tp, f = self.setup_bay()
        md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={"roads": f}))
        pl = grading._Planner(FRAME, md, tp.raw)
        pl.wet, pl.water, pl.tunnel_raw = tp.wet, tp.water, tp.raw
        portals = {}
        sections = pl._tunnel_sections(f, portals=portals)
        self.assertTrue(sections)
        def setup(st):
            st.raw, st.water, st.wet = tp.raw, tp.water, tp.wet
        cs = roads.ChainStore(roads.TunnelProfiles, lambda _key: f, tp.raw, setup)
        mesh = roads.ChainView(cs, FRAME)
        covered = mesh.parts([f], (-1300., -100., 1300., 100.))
        self.assertTrue(covered)
        by_id = {fid: (xy, z) for fid, _sp, xy, z, _lo in covered}
        for fid, _sp, xy, z, kind in sections:
            if not kind: continue
            mxy, mz = by_id[fid]
            la, lo, _h = geotiles.world_to_geodetic(FRAME, np.c_[mxy, mz])
            datum = FRAME.geodetic_to_enu(la, lo, z + grading.ROAD_LIFT)[2]
            np.testing.assert_allclose(datum, mz, atol=1e-6)
            p = grading.Plan(xy, z, 5.)
            physical = grading.grade_points(xy[:, 0], xy[:, 1], np.zeros(len(xy)), [p], grading.ROAD_LIFT)
            expected = FRAME.geodetic_to_enu(la, lo, physical)[2]
            # The existing local grade_points blend averages adjacent segments near sample boundaries.
            # Check its physical handoff separately from the exact shared profile datum above.
            np.testing.assert_allclose(expected, mz, atol=.02)
            np.testing.assert_allclose(xy, mxy, atol=1e-6)
        mouths = pl._mouth_plans(sections, portals)
        self.assertTrue(mouths)
        self.assertFalse(any(fid.startswith(str(f.ids[1]) + ".0#") for fid, _p in mouths),
                         "source joints must not cut new mouths")

    def test_on_land_it_is_roofed_from_where_a_box_fits(self):
        # The Holland Tunnel's and Mobile's Wallace Tunnel's ramps (standard roads): open trenches up to 8 m of cover, 6 to
        # 8 m under the streets lying over them.
        f = features([[(-900., 0.), (900., 0.)], [(-1200., 0.), (-900., 0.)], [(900., 0.), (1200., 0.)]],
                     ["motorway"] * 3, widths=[(i, 14.0) for i in range(3)], flags=[(0, "is_tunnel")])

        def ground(lat, lon):
            return np.where(np.abs((np.asarray(lon) - LON) * M_LON) < 300., -20., 3.)

        def water(lat, lon):
            d = np.where(np.abs((np.asarray(lon) - LON) * M_LON) < 300., 20., 0.)
            return d, np.where(d > 0, 0., np.nan)

        def run(on):
            with patch.object(roads, "UNDERWATER_BOX", False), patch.object(roads, "UNDERWATER_LAND", on):
                tp = roads.TunnelProfiles(FRAME, lambda key: f, ground)
                tp.raw, tp.wet, tp.water = ground, (lambda la, lo: water(la, lo)[0]), water
                box = (-1000., -100., 1000., 100.)
                closed, opened = tp.parts([f], box), tp.open_parts([f], box)
            rows = [(p[2][0, 0], p[2][-1, 0], round(float(tp.height(p[0])), 1), 3. - p[3][[0, -1]]) for p in closed]
            return sorted(rows, key=lambda r: r[0]), sum(p[2][-1, 0] - p[2][0, 0] for p in opened)

        (full,), trench = run(False)
        self.assertEqual(full[2], 6.8)
        rows, less = run(True)
        self.assertEqual([r[2] for r in rows][1], 6.8, rows)
        self.assertEqual(len(rows), 3, rows)
        self.assertLess(rows[0][2], 6.8)
        self.assertLess(less, trench - 40.0, "the trench is that much shorter")
        # (its mouth: from LAND_BOX_M of ground on, a low box and a little soil; read here 0.2 m off)
        self.assertTrue(roads.LAND_BOX_M - 0.3 <= rows[0][3][0] <= roads.LAND_BOX_M + 0.6, rows)

    def test_a_portal_on_top_of_its_wall_is_as_low_as_the_road_before_it(self):
        # Fort McHenry (standard roads): the approach comes in 7 m under the ground beside it, and the elevation at the
        # portal's own point is the top of the wall over it. A street over the tunnel turns round 8 m beside the portal.
        f = features([[(-900., 0.), (900., 0.)], [(-1200., 0.), (-900., 0.)], [(900., 0.), (1200., 0.)],
                      [(-700., 40.), (-880., 40.), (-893., 25.), (-893., 8.), (-880., 8.), (-700., 9.)]],
                     ["motorway"] * 3 + ["service"], widths=[(i, 14.0) for i in range(3)], flags=[(0, "is_tunnel")])

        def ground(lat, lon):
            x = np.abs((np.asarray(lon) - LON) * M_LON)
            return np.where(x < 300., -20., np.where(x < 901., 3., np.minimum(-4. + .03 * (x - 900.), 3.)))

        def water(lat, lon):
            d = np.where(np.abs((np.asarray(lon) - LON) * M_LON) < 300., 20., 0.)
            return d, np.where(d > 0, 0., np.nan)

        def run():
            with patch.object(roads, "UNDERWATER_BOX", False):
                tp = roads.TunnelProfiles(FRAME, lambda key: f, ground)
                tp.raw, tp.wet, tp.water = ground, (lambda la, lo: water(la, lo)[0]), water
                box = (-1000., -100., 1000., 100.)
                closed, opened = tp.parts([f], box), tp.open_parts([f], box)
            _sp, xy, z, _lo = tp.done[(str(f.ids[0]), 0)]
            return z, sum(float(p[2][-1, 0] - p[2][0, 0]) for p in opened)

        z, trench = run()
        self.assertLess(abs(z[0] + 4.), .5, "the road comes to it level")
        self.assertLess(abs(z[-1] + 4.), .5)
        self.assertLess(trench, 10., "roofed to its portals")
        with patch("subsea._road_portals", lambda *a: {}):
            z, trench = run()
        self.assertGreater(z[0], 2., "(the wall's top)")
        self.assertGreater(trench, 100.)

    def test_a_bank_over_the_mouth_of_a_short_cut_is_tunnelled_under(self):
        # Baltimore's Harbor Tunnel (revamped roads): 40 m of open cut between a lid and the underwater tunnel, a railway's
        # bank over the tunnel's mouth. No profile leads from the cut to within APPROACH_CUT_M of that bank, and the portal
        # stayed pinned on top of it: the road climbed 8 m in 20 m and the tunnel behind it was an open road on the ground.
        import subsea
        f = features([[(-900., 0.), (900., 0.)], [(-940., 0.), (-900., 0.)], [(900., 0.), (940., 0.)]],
                     ["motorway"] * 3, widths=[(i, 14.0) for i in range(3)], flags=[(0, "is_tunnel")])

        def ground(lat, lon):
            x = np.abs((np.asarray(lon) - LON) * M_LON)
            return np.where(x < 300., -20., np.interp(x, [900., 903., 915.], [3., 2.5, -5.]))

        def water(lat, lon):
            d = np.where(np.abs((np.asarray(lon) - LON) * M_LON) < 300., 20., 0.)
            return d, np.where(d > 0, 0., np.nan)

        def run():
            with patch.object(roads, "UNDERWATER_BOX", True):
                tp = roads.TunnelProfiles(FRAME, lambda key: f, ground)
                tp.raw, tp.wet, tp.water = ground, (lambda la, lo: water(la, lo)[0]), water
                box = (-1000., -100., 1000., 100.)
                closed, opened = tp.parts([f], box), tp.open_parts([f], box)
            _sp, _xy, z, _lo = tp.done[(str(f.ids[0]), 0)]
            return tp, z, sum(float(p[2][-1, 0] - p[2][0, 0]) for p in opened), len(closed)

        tp, z, trench, closed = run()
        for at in (0, -1):
            self.assertLess(abs(z[at] + 5.), 1., "the road goes in level")
        self.assertTrue(closed and trench < 1., (closed, trench))
        got = next(iter(tp.approaches.values()))
        self.assertEqual(len(got), 2)
        for _last, _la, _lo, h, hg, back in got:
            self.assertLess(back, 11., "the road is back at its own height, the solve's, over the last quarter")
            self.assertLess(float(np.ptp(h)), 1., "no climb out of the cut")
            self.assertGreater(float(hg[0] - h[0]), 6., "the cut is the one under the bank as it is")
        with patch.object(subsea, "_road_lines", lambda *a: {}):
            tp, z, trench, _closed = run()
        self.assertGreater(z[0], 2., "(the bank's top)")
        self.assertFalse(tp.approaches)
        self.assertGreater(trench, 100.)

    @staticmethod
    def _short_approach(f, ground, sea=300., depth=20.):
        """(the profiles solved, closed and open lengths, the kernel's calls [(plans' xy, heights, starts, keywords, answer)]
        of the lane check) of the tunnels f under a bay |x| < sea, one profile through their portals."""
        import fast
        calls, real = [], fast._ef.tunnel_approach_apply

        def spy(*a, **kw):
            got = real(*a, **kw)
            calls.append((np.array(a[0]).reshape(-1, 2), np.array(a[1]), np.array(a[2]), kw, np.array(got[0])))
            return got

        def water(lat, lon):
            d = np.where(np.abs((np.asarray(lon) - LON) * M_LON) < sea, depth, 0.)
            return d, np.where(d > 0, 0., np.nan)
        ef = fast._ef
        proxy = type("Spy", (), {"__getattr__": lambda _s, k: spy if k == "tunnel_approach_apply" else getattr(ef, k)})()
        with patch.object(roads, "UNDERWATER_BOX", True), patch.object(fast, "_ef", proxy):
            tp = roads.TunnelProfiles(FRAME, lambda key: f, ground)
            tp.raw, tp.wet, tp.water = ground, (lambda la, lo: water(la, lo)[0]), water
            box = (-1200., -100., 1200., 100.)
            closed, opened = ([float(abs(p[2][-1, 0] - p[2][0, 0])) for p in ps]
                              for ps in (tp.parts([f], box), tp.open_parts([f], box)))
        return tp, sum(closed), sum(opened), calls

    @staticmethod
    def _laid(tp, f):
        """The approaches of tp as the grading reads them for its plans (_Planner._approach_profiles)."""
        import mapcells
        md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={"roads": f}))
        pl = grading._Planner(FRAME, md, tp.raw)
        out = {}
        with patch.object(pl, "_tunnel_chains", lambda: SimpleNamespace(store_at=lambda la, lo: tp)):
            for x in (-950., 950.):
                la, lo, _ = FRAME.enu_to_geodetic(np.array([x]), np.zeros(1), 0.)
                for a in pl._approach_profiles(mapcells.cell_of(float(la[0]), float(lo[0]))):
                    out[tuple(np.round(a[0][[0, -1]].reshape(-1), 3))] = a
        return [out[k] for k in sorted(out)]

    def test_the_lane_check_lays_an_approach_as_the_grading_does(self):
        # two bores 7 m apart under a bank over their mouths, the second's portals 44 m further out: the first's approaches
        # are that short. The lane check eased them over their whole length, the grading over the last quarter: the road was
        # read in the second bore's tube, and the network built without its box, 76 m of open trench.
        w, length = 7., 44.
        f = features([[(-900., 0.), (900., 0.)], [(-900. - length, 0.), (-900., 0.)], [(900., 0.), (900. + length, 0.)],
                      [(-900. - length, w), (900. + length, w)], [(-1100., w), (-900. - length, w)],
                      [(900. + length, w), (1100., w)]],
                     ["motorway"] * 6, widths=[(i, 9.0) for i in range(6)], flags=[(0, "is_tunnel"), (3, "is_tunnel")])

        def ground(lat, lon):
            x = np.abs((np.asarray(lon) - LON) * M_LON)
            return np.where(x < 300., -20., np.interp(x, [900., 903., 913.], [5., 5., -5.]))
        tp, closed, opened, calls = self._short_approach(f, ground)
        self.assertGreater(closed, 3600.)
        self.assertLess(opened, 1.)
        self.assertTrue(calls, "the lane check read the roads beside the tubes")
        appr = self._laid(tp, f)
        self.assertEqual(len(appr), 4)
        self.assertEqual(sum(a[3] < 48. for a in appr), 2)
        for xy, z, starts, kw, got in calls:
            self.assertEqual(sorted(kw["blends"].tolist()), sorted(a[3] for a in appr))
            # (the lane check's heights are the frame's, the plans' the ground's own: 7 cm of the earth's curve out here)
            z, got = (np.asarray(FRAME.enu_to_geodetic(xy[:, 0], xy[:, 1], v)[2]) for v in (z, got))
            plans = []
            for q, (a, b) in enumerate(zip(starts[:-1], starts[1:])):
                p = grading.Plan(xy[a:b], z[a:b].copy(), 4.5)
                p.rank, p.rid = 5, q
                plans.append((f"r{q}", p))
            out = grading._Planner._approach_plans(plans, appr)
            np.testing.assert_allclose(np.concatenate([p.z for _f, p in out]), got, rtol=0., atol=1e-4)
            self.assertGreater(float(np.abs(got - z).max()), 1., "(the approaches move it)")

    def _junction(self, length, sea, lid=False):
        """(the approaches as laid, their road's distances from the portal, its own height there) of a tunnel in flat ground
        whose approach ends `length` m out: at a cross street, or (lid) at another tunnel."""
        e = 900. + length
        lines = [[(-900., 0.), (900., 0.)], [(-e, 0.), (-900., 0.)], [(900., 0.), (e, 0.)]]
        lines += [[(-e - 200., 0.), (-e, 0.)], [(e, 0.), (e + 200., 0.)]] if lid else [
            [(s * e, a), (s * e, b)] for s in (-1., 1.) for a, b in ((-80., 0.), (0., 80.))]
        f = features(lines, ["secondary"] * len(lines), widths=[(i, 9.0) for i in range(len(lines))],
                     flags=[(i, "is_tunnel") for i in ((0, 3, 4) if lid else (0,))])

        def ground(lat, lon):
            return np.where(np.abs((np.asarray(lon) - LON) * M_LON) < sea, -14., 3.)
        tp, *_ = self._short_approach(f, ground, sea, 14.)
        return self._laid(tp, f)

    def test_a_short_approach_under_its_road_at_a_junction_is_eased_over_its_whole_length(self):
        # the solve still 0.5 to 3 m under the road at the cross street: made up in the last quarter alone, a step (24 % ->
        # 55 % on 24 m, 36 % -> 103 % on 16 m; 0.5 m on 24 m 13 % -> 21 %)
        for length, sea, most in ((24., 640., 0.26), (16., 640., 0.38), (24., 600., 0.14), (40., 640., 0.17)):
            appr = self._junction(length, sea)
            self.assertEqual(len(appr), 2)
            s = np.arange(0., length + .01, 2.)
            for a in appr:
                self.assertLess(float(a[2][-1]), -.5, (length, a[2]))
                self.assertAlmostEqual(a[3], length, delta=1.)
                x = np.sign(a[0][0, 0]) * (900. + s)
                p = grading.Plan(np.c_[x, np.zeros_like(x)], np.full(len(x), 3. - grading.ROAD_LIFT), 4.5)
                p.rank, p.rid = 5, 1
                z = grading._Planner._approach_plans([("r", p)], [a])[0][1].z
                self.assertLess(float(np.abs(np.diff(z)).max()) / 2., most, length)

    def test_a_short_approach_to_another_tunnel_keeps_the_solve_to_its_last_quarter(self):
        for length in (24., 40.):
            for lid, back in ((True, length / 4.), (False, length)):
                appr = self._junction(length, 640., lid)
                self.assertEqual(len(appr), 2)
                for a in appr:
                    self.assertAlmostEqual(a[3], back, delta=1., msg=(length, lid))

    def test_side_by_side_bores_share_one_floor_eased_to_their_own_portals(self):
        # (BNE_ROADSYS=surface, subsea TWIN_*, earthfast 640) two 14 m bores 13 m apart under a bay, the ground over the
        # second 0.3 m higher on land: each floor solved under its own ground line came apart at their meeting floors
        # (Fort McHenry's 12-14 cm lips, 2026-11-26); held at the lower, each portal at its own height
        lines = [[(-1200., 0.), (1200., 0.)], [(-1200., 13.), (1200., 13.)],
                 [(-1500., 0.), (-1200., 0.)], [(1200., 0.), (1500., 0.)],
                 [(-1500., 13.), (-1200., 13.)], [(1200., 13.), (1500., 13.)]]      # (t1j: their approach roads)
        f = features(lines, ["motorway"] * 6, widths=[(i, 14.0) for i in range(6)],
                     flags=[(0, "is_tunnel"), (1, "is_tunnel")])

        def ground(lat, lon):
            x = (np.asarray(lon) - LON) * M_LON
            y = (np.asarray(lat) - 39.2834) * 111320.0
            return np.where(np.abs(x) < 600., -30., 5. + .3 * (y > 6.5) + .002 * np.abs(x))

        def water(lat, lon):
            x = (np.asarray(lon) - LON) * M_LON
            d = np.where(np.abs(x) < 600., 30., 0.)
            return d, np.where(d > 0, 0., np.nan)

        def floors(box_on):
            with patch.object(roads, "UNDERWATER_BOX", box_on):
                tp = roads.TunnelProfiles(FRAME, lambda key: f, ground)
                tp.raw, tp.wet, tp.water = ground, (lambda la, lo: water(la, lo)[0]), water
                parts = tp.parts([f], (-1300., -100., 1300., 100.))
            out = {}
            for fid, _sp, xy, z, _lo in parts:
                out.setdefault(1 if float(np.mean(xy[:, 1])) > 6.5 else 0, []).append((xy, z))
            ret = []
            for b in (0, 1):
                xy = np.concatenate([p[0] for p in sorted(out[b], key=lambda p: p[0][0, 0])])
                z = np.concatenate([p[1] for p in sorted(out[b], key=lambda p: p[0][0, 0])])
                o = np.argsort(xy[:, 0], kind="stable")
                ret.append((xy[o, 0], z[o]))
            return ret

        (xa, za), (xb, zb) = floors(True)
        # (t1j: solved as one profile through the portals, each bore's approach with it, held at one floor right
        # through the mouths)
        xs = np.linspace(-1200., 1200., 49)
        fa, fb = np.interp(xs, xa, za), np.interp(xs, xb, zb)
        self.assertLess(float(np.abs(fa - fb).max()), 1e-3, "one floor all along")
        self.assertAlmostEqual(float(zb[0] - za[0]), 0.0, delta=1e-3)       # (the solver's tolerance)
        (xa0, za0), (xb0, zb0) = floors(False)
        self.assertGreater(float(np.abs(np.interp(xs, xa0, za0) - np.interp(xs, xb0, zb0)).max()), .05)
        self.assertGreater(float(zb0[0] - za0[0]), .25)                     # (off: each portal at its own ground)

    def test_one_profile_through_the_portal(self):
        # (t1j, subsea.ONE_PROFILE) a motorway tunnel under a bay, its approach roads mapped on from both portals: each
        # approach is solved with the floor as one profile (no pin at the portal: its height is an output, under the
        # road's own surface), the grade continuous through the mouth, back on the road's own height at its outer end
        import subsea
        lines = [[(-1500., 0.), (-1200., 0.)], [(-1200., 0.), (1200., 0.)], [(1200., 0.), (1500., 0.)]]
        f = features(lines, ["motorway"] * 3, widths=[(i, 14.0) for i in range(3)], flags=[(1, "is_tunnel")])

        def ground(lat, lon):
            x = (np.asarray(lon) - LON) * M_LON
            return np.where(np.abs(x) < 600., -30., 5. + .002 * np.abs(x))

        def water(lat, lon):
            x = (np.asarray(lon) - LON) * M_LON
            d = np.where(np.abs(x) < 600., 30., 0.)
            return d, np.where(d > 0, 0., np.nan)

        def solve(on):
            with patch.object(roads, "UNDERWATER_BOX", True), patch.object(subsea, "ONE_PROFILE", on):
                tp = roads.TunnelProfiles(FRAME, lambda key: f, ground)
                tp.raw, tp.wet, tp.water = ground, (lambda la, lo: water(la, lo)[0]), water
                parts = tp.parts([f], (-1600., -100., 1600., 100.))
            xy = np.concatenate([p[2] for p in parts])
            z = np.concatenate([p[3] for p in parts])
            o = np.argsort(xy[:, 0], kind="stable")
            return tp, xy[o, 0], z[o]

        tp, x, z = solve(True)
        self.assertEqual(len(tp.approaches), 1)
        got = next(iter(tp.approaches.values()))
        self.assertEqual(len(got), 2)
        for last, ala, alo, ah, _ag, _back in got:
            ae, an, az = (np.asarray(v, np.float64) for v in FRAME.geodetic_to_enu(ala, alo, ah))
            axy = np.c_[ae, an]
            sign = 1.0 if last else -1.0
            px = float(x[-1] if last else x[0])
            self.assertAlmostEqual(float(axy[0, 0]), px, delta=0.01)                         # (from its portal ...)
            self.assertAlmostEqual(float(abs(axy[-1, 0] - px)), subsea.APPROACH_M, delta=subsea.STEP)    # (... outward)
            g = 5. + .002 * np.abs(axy[:, 0])
            self.assertLessEqual(float((az - g).max()), 1e-3)                                # (never over the road)
            self.assertGreaterEqual(float((az - g).min()), -subsea.APPROACH_CUT_M - 1e-3)    # (the cut bounded)
            self.assertLess(abs(float(az[-1] - g[-1])), 0.25)        # (its outer end: near the road's own; the grading
                                                                     # eases the rest over grading.APPROACH_BLEND_M)
            self.assertLess(float(az[0]), float(g[0]) - 0.5)                                 # (the portal: under the ground)
            fz = z[-1] if last else z[0]
            self.assertAlmostEqual(float(az[0]), float(fz), delta=1e-6)                      # (the floor's height there)
            # (the grade out of the portal against the floor's into it, over 8 m each side: one curve, the solver's K)
            fin = np.interp(px - sign * 8.0, x, z)
            gin = (float(fz) - float(fin)) / 8.0
            gout = (float(az[2]) - float(az[0])) / float(np.hypot(*(axy[2] - axy[0])))
            self.assertLess(abs(gout - gin), 16.0 / (subsea.K * 100.0) + 1e-3)
            self.assertGreater(gout, 0.02)                                                   # (the approach falls to it)
        # (off: the portal pinned to the ground there, nothing solved outside)
        tp0, x0, z0 = solve(False)
        self.assertFalse(tp0.approaches)
        self.assertFalse(tp0.subsea)                    # (... and nothing of the box: built as without it)
        self.assertTrue(tp.subsea)

    def test_side_by_side_bores_take_one_set_of_sections(self):
        # (t1g, UNDERWATER_BOX) two bores 11 m apart under dry ground, the first with 10 m over its floor for its first
        # 100 m, the other 6 m: alone, the first a full tube there, the other a box; together both a box
        x = np.arange(0.0, 400.1, 4.0)
        xy_a, xy_b = np.c_[x, np.zeros_like(x)], np.c_[x, np.full_like(x, 11.0)]
        floor = np.full(len(x), -5.0)
        g_a = np.where(x < 100.0, 5.0, 1.0)
        g_b = np.full(len(x), 1.0)
        spec = SimpleNamespace(width=10.0)
        pool = {"a": (spec, xy_a), "b": (spec, xy_b)}
        gfn = lambda xy: g_a if float(np.mean(xy[:, 1])) < 5.0 else g_b      # noqa: E731
        tp = SimpleNamespace(frame=FRAME, water=lambda la, lo: (np.zeros(np.shape(la)), np.full(np.shape(la), np.nan)))
        alone = roads.TunnelProfiles._underwater_kinds(tp, ["a"], pool, gfn, {"a": floor})
        self.assertEqual(alone, {})                                     # (one part: _solve as before)
        got = roads.TunnelProfiles._underwater_kinds(tp, ["a", "b"], pool, gfn, {"a": floor, "b": floor})
        self.assertTrue((got["a"][1] == got["b"][1]).all())
        self.assertTrue((got["a"][1] == 1).all(), got["a"][1])
        np.testing.assert_array_equal(got["a"][0], g_a)                 # (the ground it read, for _solve)

    def test_missing_surface_datum_keeps_the_safe_exclusion(self):
        tp, f = self.setup_bay()
        water = tp.water
        tp.water = lambda la, lo: (water(la, lo)[0], np.full(np.shape(la), np.nan))
        self.assertEqual(tp.parts([f], (-1300., -100., 1300., 100.)), [])

    def test_solver_failure_does_not_publish_a_flat_road_across_the_bay(self):
        tp, f = self.setup_bay()
        with patch("subsea._profiles", side_effect=RuntimeError("infeasible fixture")):
            self.assertEqual(tp.parts([f], (-1300., -100., 1300., 100.)), [])

    def test_infeasible_cover_and_grade_do_not_publish_an_infeasibility_certificate(self):
        tp, f = self.setup_bay()
        old_ground, old_water = tp.raw, tp.water
        tp.raw = lambda la, lo: np.where(old_ground(la, lo) < 0, -250., 5.)
        tp.water = lambda la, lo: (np.where(old_water(la, lo)[0] > 0, 250., 0.), old_water(la, lo)[1])
        self.assertEqual(tp.parts([f], (-1300., -100., 1300., 100.)), [])

    def test_real_mesh_consumers_and_serialized_protection_cover_the_bore(self):
        tp, f = self.setup_bay()
        chunks = roads._tunnel_chunks(tp, [f], (-128., -128., 128., 128.))
        self.assertTrue(chunks)
        floor = roadmesh.deck(chunks, (0., 0., 0.))
        tube = roadmesh.tunnel(chunks, (0., 0., 0.))
        self.assertIsNotNone(floor, "the drivable deck must be emitted as well as the walls")
        self.assertIsNotNone(tube)
        self.assertLess(float(floor[0][:, 2].max()), -30.)
        with tempfile.TemporaryDirectory() as tmp:
            roads.write_tile(tmp, "/test", 1, 0, 0, chunks)
            data = json.loads((Path(tmp) / "roads_1_0_0.json").read_text())
        self.assertTrue(data["waterguard"])
        for r in data["waterguard"]:
            xy = np.array(r["nodes"])
            self.assertGreaterEqual(r["r"], 5.)
            self.assertGreater(r["h"], 6.)
            self.assertLess(xy[:, 2].max(), -30.)
            # Full sections survive tile clipping: no water can leak in at a tile border.
            self.assertGreater(np.ptp(xy[:, 1]) * M_LON, 700.)

    def test_terrain_painted_surfaces_still_have_an_underground_collision_floor(self):
        for surface in ("grass", "rock"):
            with self.subTest(surface=surface):
                tp, f = self.setup_bay(surface=surface)
                chunks = roads._tunnel_chunks(tp, [f], (-128., -128., 128., 128.), terrain_paint=True)
                self.assertTrue(any(c.get("tunnel") and c.get("deck") for c in chunks))
                self.assertIsNotNone(roadmesh.deck(chunks, (0., 0., 0.)))


class SubseaHandshakeTest(ServerHarness):
    def test_an_older_mod_still_gets_its_world_and_is_told(self):
        # (a mod without the water guard: told its underwater tunnels may flood, but its world loads: refusing every
        # world job left BeamMP players, whose mod is the server's copy, in an empty world, 2026-11-07)
        self.server.sea = object()
        hello = {"type": "hello", "protocol": 4, "format": self.MOD_FORMAT, "modVersion": "0.4.0", "vegFlat": True}
        self.c.send(hello)
        m, _seen = self.c.until(lambda m: m["type"] == "status" and "older than your app" in m.get("text", ""))
        self.assertIn("older than your app", m["text"])
        poses = []
        self.conn().on_pose = poses.append
        self.c.send({"type": "pose"})
        self.c.send(dict(hello, waterguard=1))  # FIFO acknowledgement: the old client's pose was processed first
        m, _seen = self.c.until(lambda m: m["type"] == "hello" and "waterguard" in m)    # (the older one's reply first)
        self.assertEqual(m["waterguard"], 1)
        self.assertEqual(len(poses), 1, "the older mod's pose was handled")



class CapturedRyfylkeTest(unittest.TestCase):
    def test_long_captured_3d_bore_uses_the_survey_below_an_inferred_bed(self):
        fixture = json.loads((Path(__file__).parent / "fixtures" / "ryfylke_nvdb.json").read_text())
        rows = roadz.parse_nvdb(fixture["objects"])
        bores = [r for r in rows if r[2] < 0]
        self.assertEqual(len(bores), 2)
        # Original survey geometry; the DEM/water here deliberately are a model, not a captured game world.
        f = features([[(0., 0.), (1., 0.)]] * len(bores), ["primary"] * len(bores),
                     flags=[(i, "is_tunnel") for i in range(len(bores))])
        f.lonlat = np.concatenate([r[0] for r in bores])
        f.coord_off = np.r_[0, np.cumsum([len(r[0]) for r in bores])].astype(np.int64)
        frame = geotiles.frame(*geotiles.tile_of(59.038578, 5.932688, geotiles.CHAIN_Z), geotiles.CHAIN_Z)
        portals = np.array([bores[0][0][0], bores[-1][0][-1]])
        pe, pn, _ = frame.geodetic_to_enu(portals[:, 1], portals[:, 0], 0.)
        ports = np.c_[pe, pn]
        ground_datum = {(round(float(la), 8), round(float(lo), 8)): float(z)
                        for ll, zs, lvl, _ref, _name in rows if lvl == 0
                        for (lo, la), z in zip(ll, zs)}
        def water(la, lo):
            e, n, _ = frame.geodetic_to_enu(la, lo, 0.)
            q = np.c_[np.ravel(e), np.ravel(n)]
            inland = np.min(np.linalg.norm(q[:, None] - ports[None], axis=2), axis=1) < 1000.
            d = np.where(inland, 0., 80.).reshape(np.shape(la))
            return d, np.where(d > 0, 0., np.nan)
        def ground(la, lo, *_args):
            d = water(la, lo)[0]
            z = np.where(d > 0, -80., 5.)
            return np.array([ground_datum.get((round(float(a), 8), round(float(b), 8)), float(c))
                             for a, b, c in zip(np.ravel(la), np.ravel(lo), np.ravel(z))]).reshape(np.shape(la))
        provider = roadz.RoadZ(None, object(), SimpleNamespace(dem=SimpleNamespace(sample=ground)))
        provider.enabled = True
        provider.lines = lambda _src, _key: roadz.Lines.build(rows)
        tp = roads.TunnelProfiles(frame, lambda _key: f, ground)
        tp.raw, tp.water, tp.wet = ground, water, lambda la, lo: water(la, lo)[0]
        # The existing endpoint grader is deliberately unusable: the wet path must not recurse into planning.
        tp.ends = lambda *_args: self.fail("wet profile re-entered the endpoint grader")
        with patch.object(roadz, "PROVIDER", provider):
            parts = tp.parts([f], (-20000., -20000., 20000., 20000.))
        self.assertTrue(parts)
        self.assertEqual(len(tp._subsea), 2)
        h = np.concatenate([geotiles.world_to_geodetic(frame, np.c_[xy, z])[2]
                            for _fid, _spec, xy, z, _lon in parts])
        self.assertLess(float(h.min()), -280., "the survey must not be replaced by an inferred -88 m floor")
        errors = []
        length = 0.
        for _spec, xy, z, _lon in tp.done.values():
            length += float(np.hypot(*np.diff(xy, axis=0).T).sum())
            observed = provider.observed(frame, xy, 5., -1, "")
            self.assertIsNotNone(observed)
            actual = geotiles.world_to_geodetic(frame, np.c_[xy, z])[2]
            errors.extend(np.abs(actual - observed)[np.isfinite(observed)])
        self.assertGreater(length, 14000.)
        self.assertLess(float(np.median(errors)), 1., "the constrained profile should follow the captured survey")


if __name__ == "__main__": unittest.main()
