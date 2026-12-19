"""Offline replay of I-80 / Otto Road at 41.10022, -105.06194.

The fixture contains real Overture geometry and captured DEM point samples,
not solved heights. Grading, bridge solving, chunking and meshes run afresh.
"""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import geodesy
import grading
import mapcells
import mapgeom
import revisit
import roadlaws
import roadmesh
import roads

LAT, LON = 41.10022, -105.06194
NEAR_DEG = 2e-5     # ~2 m
FAR_M = 600.0       # m from the bridge past which a missing sample takes the nearest (the banking's joined roads reach
                    # further than the 1.7.0 capture, PR #410; nothing there shapes these decks)
FIDS = ("a4ce4242-6c0c-4f09-af3f-4ef16198fae5", "c055323a-f109-486c-9a9d-ad07f216b366")
LOWER_FID = "5392e289-872d-44fc-af72-4840d57a5e07"    # Otto Road, under the I-80 decks (lower_xy)


class OttoBridgeTest(TestCase):
    @classmethod
    def setUpClass(cls):
        patch = mock.patch.object(revisit, "ON", False)
        patch.start()
        cls.addClassCleanup(patch.stop)
        with np.load(Path(__file__).parent / "fixtures" / "otto_wyoming.npz", allow_pickle=False) as archive:
            cls.data = {k: archive[k] for k in archive.files}
        cls.frame = geodesy.EnuFrame(LAT, LON)
        cls.cells = cells = {str(key): mapgeom.Features.from_arrays("roads", cls.data, f"cell{i}.")
                 for i, key in enumerate(cls.data["cells"])}
        origin = cls.data["sample_origin"]
        samples = {tuple(k.astype(np.int64) + origin): float(z)
                   for k, z in zip(cls.data["sample_keys"], cls.data["sample_z"])}

        skeys = np.array(list(samples), np.int64)
        svals = np.array(list(samples.values()), np.float64)
        # (lookup speed only, the same answers: a missing key's answer is kept, and a key with a captured sample
        # within NEAR_DEG finds it among the 3 x 3 buckets of NEAR_DEG round it, the lowest index of the nearest as
        # argmin over all; the planner asks the same points many times, the scan over all 143,962 keys each time took
        # minutes)
        step = int(round(NEAR_DEG * 1e9))
        buckets = {}
        for i, (a0, b0) in enumerate(skeys[:, :2].tolist()):
            buckets.setdefault((a0 // step, b0 // step), []).append(i)
        answered = {}

        def nearest(k):
            bx, by = int(k[0]) // step, int(k[1]) // step
            near = sorted(i for dx in (-1, 0, 1) for dy in (-1, 0, 1) for i in buckets.get((bx + dx, by + dy), ()))
            if near:
                d = np.abs(skeys[near, :2] - k[:2]).max(1)
                n = int(np.argmin(d))
                if d[n] <= NEAR_DEG * 1e9:
                    return d[n], near[n]
            d = np.abs(skeys[:, :2] - k[:2]).max(1)
            n = int(np.argmin(d))
            return d[n], n

        def sample(la, lo):
            a, b = np.broadcast_arrays(la, lo)
            keys = np.c_[np.rint(a.ravel() * 1e9).astype(np.int64),
                         np.rint(b.ravel() * 1e9).astype(np.int64),
                         np.full(a.size, 16, dtype=np.int64)]
            # Missing queries fail explicitly; no synthetic terrain or network. (Exception: the curve deck profile
            # looks at the ground up to its approaches' tangent points past each abutment, points the 1.7.0 capture
            # never asked for: those take the nearest captured sample within NEAR_DEG, still real terrain.)
            out = []
            for k in keys:
                z = samples.get(tuple(k))
                if z is None:
                    z = answered.get(tuple(k))
                if z is None:
                    dn, n = nearest(k)
                    far = max(abs(k[0] / 1e9 - LAT) * 111320.0,
                              abs(k[1] / 1e9 - LON) * 111320.0 * np.cos(np.radians(LAT))) > FAR_M
                    if dn > NEAR_DEG * 1e9 and not far:
                        raise KeyError(tuple(k))
                    z = answered[tuple(k)] = svals[n]
                out.append(z)
            return np.array(out).reshape(a.shape)

        def cell(key, **kwargs):
            return SimpleNamespace(layers={"roads": cells[str(key)]})

        # (planned in the capture's frame: its DEM samples are those the 1.7.0 planner asked for in it; the planning
        # regions' frames ask at other points)
        md = SimpleNamespace(cell=cell)
        store = grading.PlanStore(md, sample)
        store.frame_of = lambda region: cls.frame
        cls.grader = grading.Grader(cls.frame, md, sample, store=store)

        def elev(la, lo):
            return cls.grader.apply(la, lo, sample(la, lo), grading.ROAD_LIFT)

        cls.elev = staticmethod(elev)
        cls.bridges = roads.BridgeProfiles(cls.frame, lambda k: cells[str(k)], elev)
        cls.parts = cls.bridges.parts([cells[str(mapcells.cell_of(LAT, LON))]], (-300, -300, 300, 300))

    def test_real_spans_meet_approaches_without_clearance_crests(self):
        self.assertEqual(tuple(p[0] for p in self.parts), FIDS)
        for i, (fid, spec, xy, z, lon) in enumerate(self.parts):
            s = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
            self.assertGreater(s[-1], 30.0)
            self.assertLess(s[-1], 36.0)
            chord = z[0] + (z[-1] - z[0]) * s / s[-1]
            self.assertLess(float(np.max(z - chord)), 0.10, fid)
            slopes = np.diff(z) / np.diff(s)
            self.assertLess(float(np.abs(slopes).max()), 0.02, fid)
            self.assertLess(float(np.abs(np.diff(slopes)).max()), 0.014, fid)
            approach = self.bridges._ground(self.data[f"approach{i}.xy"])
            # Fixed before/after reference: the motorway approaches are not lifted.
            # (1 cm: the banking's joined-road context, PR #410, moves the far approach point by ~5 mm; 2.5 cm since the
            # segments' lines are carried on past their joints, grading.EXTRAP_M: 1.9 cm at this junction)
            np.testing.assert_allclose(approach, self.data[f"approach{i}.z"], atol=0.025, rtol=0)
            # (the deck's ends land on the ground at its own ends: the re-captured approach points lie 1-8 cm off them,
            # #770, on a road that climbs there, #778)
            np.testing.assert_allclose(z[[0, -1]], self.bridges._ground(xy[[0, -1]]), atol=1e-6, rtol=0)
            entering = (approach[0] - approach[1]) / 4.0
            leaving = (approach[6] - approach[5]) / 4.0
            self.assertLess(abs(slopes[0] - entering), 0.015)
            self.assertLess(abs(slopes[-1] - leaving), 0.015)

    def test_girders_clear_the_full_width_of_otto_road(self):
        points = self.data["footprint_xy"]
        ground = self.bridges._ground(points)
        for fid, spec, xy, z, lon in self.parts:
            ab = np.diff(xy, axis=0)
            t = np.clip(((points[:, None] - xy[None, :-1]) * ab[None]).sum(2)
                        / (ab * ab).sum(1), 0, 1)
            projection = xy[None, :-1] + t[:, :, None] * ab[None]
            distance = np.linalg.norm(points[:, None] - projection, axis=2)
            j = np.argmin(distance, axis=1)
            under = distance[np.arange(len(points)), j] <= spec.width / 2
            top = z[j] + t[np.arange(len(points)), j] * (z[j + 1] - z[j])
            usable = top - ground - roads.deck_depth(roads.geom_span([xy]))   # (its depth from its span)
            self.assertGreater(int(under.sum()), 20)
            self.assertGreaterEqual(float(usable[under].min()), roads.MIN_BRIDGE_HEADROOM_M, fid)

    def test_connected_lower_road_and_junctions_stay_drivable(self):
        xy = self.data["lower_xy"]
        z = self.bridges._ground(xy)
        s = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
        slopes = np.diff(z) / np.diff(s)
        # (its class's grade law, as the 3D solve poses it: roadlaws.laws. Under the decks it is stacked, where its
        # class's laws hold; the terrain rule only loosens them where it lies on its ground, AGENTS.md 3, #777)
        feats = next(f for f in self.cells.values() if f.index(LOWER_FID) >= 0)
        spec = roads.road_specs(feats, None, None)[feats.index(LOWER_FID)]
        self.assertLess(float(np.abs(slopes).max()), roadlaws.laws(spec)[0])
        self.assertLess(float(np.abs(np.diff(slopes)).max()), 0.035)
        # Every road incident at either real Otto Road ramp junction agrees.
        plans = self.grader._cell_plans(mapcells.cell_of(LAT, LON))
        for point in (xy[0], xy[-1]):
            # (the junction is the plans' node nearest the captured end: the roads' lines as placed today end 5-22 cm
            # from the capture's, #777; every plan ending at that node)
            node = min((p.xy[at] for _fid, p in plans for at in (0, -1)), key=lambda q: float(np.linalg.norm(q - point)))
            self.assertLess(float(np.linalg.norm(node - point)), roadlaws.NODE_M)
            ends = [float(p.z[at]) for _fid, p in plans for at in (0, -1)
                    if np.linalg.norm(p.xy[at] - node) < 0.01]
            self.assertGreaterEqual(len(ends), 3)
            # Original south-junction profiles differ by 2.01 cm. Common
            # lowering must not amplify that existing sampling discrepancy.
            self.assertLess(max(ends) - min(ends), 0.025)

    def test_surface_barriers_and_collision_share_the_solved_profile(self):
        for fid, spec, xy, z, lon in self.parts:
            chunks = roads._deck_chunks([(fid, spec, np.c_[xy, z], lon)], (-100, -100, 100, 150))
            chunks = [c for c in chunks if c.get("deck") and not c.get("ctx")]
            for c in chunks:
                left, right, _, _, _, h = roadmesh.ribbons([c])[0]
                np.testing.assert_allclose(np.linalg.norm(left - right, axis=1), spec.width, atol=0.003)
                surface, *_ = roadmesh.build(self.frame, [c], None, (0, 0, 0))
                collision, *_ = roadmesh.deck([c], (0, 0, 0))
                k = len(h)
                np.testing.assert_allclose(surface[:k, 2], h + roadmesh.DECK_SKIN)
                # (the parapet is a closed jersey solid on the deck's edge, its toe 7 cm in, its top further in,
                # and 4 m sloped ends at a run's ends: the deck at the edge, the full height between the ends)
                run = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(left, axis=0), axis=1))]
                for edge in (left, right):
                    for pt, height, s in zip(edge, h, run):
                        d = np.linalg.norm(collision[:, :2] - pt, axis=1)
                        self.assertTrue(np.any(np.isclose(collision[d < 0.1, 2], height, rtol=0, atol=1e-6)))
                        if 4.5 < s < run[-1] - 4.5:
                            self.assertTrue(np.any(np.isclose(collision[d < 0.6, 2], height + roadmesh.PARAPET_H,
                                                             rtol=0, atol=0.01)))
