"""tq410 slice A2: a tunnel's solve reads no bus station yard. The tunnels' raw ground (grading's tunnel_raw, the chain
stores' raw) went through blockworker.ground / earthd.Server.ground, whose last terms level the yards of the bus
stations this process's road tiles had streamed in (_level_yards_of); with --grading off the chain stores' portals
(TunnelProfiles._ends_ground) fell back to the store's own yard-levelled ground. So a tunnel under a yard was solved on
one ground or another by whether a station tile had come first, and its plans, kept and shared under one key, differed
by job order (Codex's probe: 142.57 m covered without the pad, 308.91 m with it). Every callback here is the one the
production setup makes (blockworker._State.anchor, _frame_grader, tunnel_profiles; earthd.Server.grader_for,
chain_view), never one assigned by the test; each pad state is tried in both arrival orders (before the setup, and
streamed in after it, before the solve).

Slice A2b (Codex r1): with --grading off a portal stands on the store's own ground at its own DEM zoom (the zoom the
approach road is built at), yards left out, not on raw at PROFILE_ZOOM (a floor 4 m off its approaches where the two
zooms differ); and the solve's reads of the roads crossing over a tube (_bore_crossings, _bore_fit, _road_caps) leave
the yards out too (a yard under a crossing road lowered a trunk tube from 6.8 m to 5 m under one key)."""
import hashlib
import io
import os
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import blockworker as bw  # noqa: E402
import grading  # noqa: E402
import mapcells  # noqa: E402
import roadsys  # noqa: E402
import surface  # noqa: E402
from test_grading import FakeMD  # noqa: E402
from test_roads import FRAME, LAT, LON, features  # noqa: E402

BOX = (-260.0, -60.0, 260.0, 60.0)
ORDERS = ("never", "before", "after")       # the pad: never streamed, in before the setup, streamed in after it


def dem(la, lo, zoom=None):
    """A hill over x = 0 (20 m + 14 m), the tunnel's cover."""
    x, y, _ = FRAME.geodetic_to_enu(la, lo, 0.0)
    return 20.0 + 14.0 * np.exp(-(np.asarray(x) / 65.0) ** 2) + 0.0 * np.asarray(y)


TERRAIN_Z = grading.PROFILE_ZOOM - 1       # the stores' own ground's zoom here (the blocks' / physics zoom)
ZOOM_STEP_M = 4.0                           # the DEM at TERRAIN_Z this much over PROFILE_ZOOM's (Codex r1's probe)


def dem_z(la, lo, zoom=None):
    """dem with zoom TERRAIN_Z ZOOM_STEP_M higher than every other zoom."""
    return dem(la, lo) + (ZOOM_STEP_M if zoom == TERRAIN_Z else 0.0)


def ridge(la, lo, zoom=None):
    """A ridge over x = 0 (20 m + 12 m) under a road crossing over the tube; a yard 200 m wide over it levels the
    crossing road's ground ~5 m down (the crossing fixture)."""
    x, y, _ = FRAME.geodetic_to_enu(la, lo, 0.0)
    return 20.0 + 12.0 * np.exp(-(np.asarray(x) / 40.0) ** 2) + 0.0 * np.asarray(y)


def tunnel():
    return features([[(-220.0, 0.0), (220.0, 0.0)]], ["secondary"], flags=[(0, "is_tunnel", 0.1, 0.9)],
                    ids=["tunnel"])


def crossed():
    """A trunk tunnel under a secondary road crossing over its middle (x = 0)."""
    return features([[(-220.0, 0.0), (220.0, 0.0)], [(0.0, -200.0), (0.0, 200.0)]], ["trunk", "secondary"],
                    flags=[(0, "is_tunnel", 0.1, 0.9)], ids=["tunnel", "over"])


PADS = {"middle": (-150.0, 150.0), "portal": (110.0, 260.0)}     # x span of a yard 90 m deep: over the tube's middle
                                                                # (Codex's probe), over its east portal (x 176 m)
CROSSING_PADS = {"crossing": (-100.0, 100.0)}                   # ... under the road crossing over the tube (crossed)


def pad_items(where):
    """A bus station's yard over the tunnel (PADS, CROSSING_PADS)."""
    x0, x1 = {**PADS, **CROSSING_PADS}[where]
    la, lo, _ = FRAME.enu_to_geodetic(np.array([x0, x1, x1, x0]), np.array([-45.0, -45.0, 45.0, 45.0]), 0.0)
    return [("bus:fixture", [(la, lo)])]


def bare_surface(pad=None):
    surf = surface.Surface.__new__(surface.Surface)
    surf._lock = threading.RLock()
    surf._fuel_pads, surf._frontage_pads = {}, {}
    surf.gas_pads, surf.bus_pads = False, True
    if pad is not None:
        surf.add_fuel_pads(pad_items(pad))
    return surf


def npz_of(key, made):
    """The plans.npz bytes PlanCache.store writes for cell key's (plans, keeps, covers, opens, stage)."""
    import mpshare
    import plancache
    import revisit
    plans, keeps, covers, opens, stage = made
    pc = plancache.PlanCache("/unwritten/plan_run", "w0s0", versions={})
    pc.persist = ("/unwritten", (plancache.FRAMES, pc.signature, {}))
    with patch("builtins.open", side_effect=lambda *a, **kw: io.BytesIO()), \
            patch.object(plancache.os, "makedirs"), patch.object(plancache.os, "replace"), \
            patch.object(plancache.os, "remove"), patch.object(mpshare, "note_built"), \
            patch.object(revisit, "store") as kept:
        assert pc.store(key, plans, keeps, covers, opens, persist=True, stage=stage)
    return hashlib.sha256(kept.call_args.args[3]["plans.npz"]).hexdigest()


def covered_m(covers):
    xy = np.asarray(covers[0][0], np.float64)
    return round(float(xy[-1, 0] - xy[0, 0]), 2)


class _Base(unittest.TestCase):
    def setUp(self):
        self._saved = (bw._s, bw._main, dict(bw._geo_graders))
        bw._geo_graders.clear()
        bw._main = None
        env = patch.dict(os.environ)
        env.start()
        os.environ.pop("BNGE_PLAN_RUN", None)       # (no plan cache: every plan made here)
        self.addCleanup(env.stop)

    def tearDown(self):
        bw._s, bw._main = self._saved[0], self._saved[1]
        bw._geo_graders.clear()
        bw._geo_graders.update(self._saved[2])

    def assert_order_free(self, run, pads=PADS):
        """run(order, pad) for every pad order and place: all the same."""
        never = run("never", None)
        for pad in pads:
            for order in ORDERS[1:]:
                with self.subTest(pad=pad, order=order):
                    self.assertEqual(run(order, pad), never, f"a yard ({pad}) streamed in {order} the setup moved "
                                                             "the tunnel")
        return never


class GradedTunnelPlansTest(_Base):
    """--grading on: the cell's tunnel plans (plans.npz bytes, covered span) the same with or without a yard."""

    def worker_state(self, surf):
        return SimpleNamespace(md=FakeMD(tunnel()), dem=SimpleNamespace(sample=dem), grading=True, widths=None,
                               surface=surf, airports=None, sea=None, lids=None, cache_dir=None, lock=threading.RLock(),
                               chunks={}, graders={})

    def plan(self, grader, surf, order, pad):
        if order == "after":
            surf.add_fuel_pads(pad_items(pad))
        key = mapcells.cell_of(LAT, LON)
        made = grader.store.planner_of_cell(key)._make_cell(key)
        self.assertTrue(made[2], "the fixture's tunnel is covered")
        return npz_of(key, made), covered_m(made[2])

    def test_a_geotiles_grader_plans_a_tunnel_the_same_under_a_yard(self):     # blockworker._frame_grader
        def run(order, pad):
            surf = bare_surface(pad if order == "before" else None)
            bw._s = self.worker_state(surf)
            bw._geo_graders.clear()         # (a new process each time, not the last run's memo)
            return self.plan(bw._frame_grader(FRAME), surf, order, pad)
        self.assertGreater(self.assert_order_free(run)[1], 100.0)

    def test_a_road_tiles_anchor_plans_a_tunnel_the_same_under_a_yard(self):      # blockworker._State.anchor
        def run(order, pad):
            surf = bare_surface(pad if order == "before" else None)
            bw._s = st = self.worker_state(surf)
            grader, _chunks = bw._State.anchor(st, 1, LAT, LON)
            return self.plan(grader, surf, order, pad)
        self.assert_order_free(run)

    def test_the_servers_anchor_plans_a_tunnel_the_same_under_a_yard(self):       # earthd.Server.grader_for
        import earthd

        def run(order, pad):
            surf = bare_surface(pad if order == "before" else None)
            s = earthd.Server.__new__(earthd.Server)
            s.mapdata, s.dem, s.surface = FakeMD(tunnel()), SimpleNamespace(sample=dem), surf
            s.grading, s.road_widths, s.sea, s.airports, s.lids, s.cache_dir = True, None, None, None, None, None
            s.grader_lock = threading.Lock()
            bw._s = None
            with patch.object(earthd, "PLAN_ELSEWHERE", False):
                grader = s.grader_for(SimpleNamespace(id=1, lat=LAT, lon=LON, frame=FRAME, grader=None))
                return self.plan(grader, surf, order, pad)
        self.assert_order_free(run)


class UngradedTunnelPortalsTest(_Base):
    """--grading off: the tunnel chain stores' floors (raw ground and portals) and tubes the same with or without a
    yard, their portals on the stores' own ground (its zoom, TERRAIN_Z, PROFILE_ZOOM's ground ZOOM_STEP_M under it)."""

    @staticmethod
    def floors(view, feats=None):
        feats = tunnel() if feats is None else feats
        parts = view.parts([feats], BOX)
        assert parts, "the fixture's tunnel is covered"
        return tuple((str(fid), len(z), hashlib.sha256(np.asarray(xy, np.float64).tobytes()).hexdigest()[:16],
                      hashlib.sha256(np.asarray(z, np.float64).tobytes()).hexdigest()[:16], round(float(np.min(z)), 3),
                      round(float(view.height(fid)), 3), tuple(round(float(u), 3) for u in view.portal_ups(fid)),
                      view.cap_m(fid))
                     for fid, _sp, xy, z, _lo in sorted(parts, key=lambda p: str(p[0])))

    @staticmethod
    def worker_view(surf, feats, sample):                       # blockworker.tunnel_profiles
        bw._s = SimpleNamespace(md=FakeMD(feats), dem=SimpleNamespace(sample=sample), grading=False, widths=None,
                                surface=surf, airports=None, sea=None, lids=None, lock=threading.RLock())

        def elev(la, lo):           # (the block's physics ground with no grader: yards levelled, as it stays)
            return bw.ground(FRAME, la, lo, sample(la, lo, TERRAIN_Z))
        return bw.tunnel_profiles(None, FRAME, elev, None), elev

    @staticmethod
    def server_view(surf, feats, sample):                       # earthd.Server.chain_view
        import earthd
        s = earthd.Server.__new__(earthd.Server)
        s.mapdata, s.dem, s.surface = FakeMD(feats), SimpleNamespace(sample=sample), surf
        s.sea, s.airports, s.lids = None, None, None
        bw._s = None

        def elev(la, lo):           # (Server's physics ground with no grader: yards levelled, as it stays)
            return s.ground(FRAME, la, lo, sample(la, lo, TERRAIN_Z))
        return s.chain_view(SimpleNamespace(frame=FRAME), "tunnels", elev, None), elev

    def order_run(self, make, feats, sample, place=PADS):
        def run(order, pad):
            surf = bare_surface(pad if order == "before" else None)
            view, _elev = make(surf, feats, sample)
            if order == "after":
                surf.add_fuel_pads(pad_items(pad))
            return self.floors(view, feats)
        return self.assert_order_free(run, place)

    def test_a_workers_tunnel_store_solves_the_same_under_a_yard(self):
        self.order_run(self.worker_view, tunnel(), dem_z)

    def test_the_servers_tunnel_store_solves_the_same_under_a_yard(self):
        self.order_run(self.server_view, tunnel(), dem_z)

    def test_a_tube_under_a_crossing_road_is_the_same_over_a_yard(self):
        """(BNE_ROADSYS=surface) the yard under the road crossing over the tube: the tube's height, floor and faces as
        without it, in both stores (_bore_crossings, _bore_fit, _road_caps read the crossing road's ground)."""
        for name, make in (("worker", self.worker_view), ("server", self.server_view)):
            with self.subTest(store=name), patch.object(roadsys, "SURFACE", True):
                never = self.order_run(make, crossed(), ridge, CROSSING_PADS)
                self.assertEqual({h for _f, _n, _x, _z, _m, h, _u, _c in never}, {6.8}, "a full tube without the yard")

    def test_the_portals_meet_their_approaches_at_the_stores_zoom(self):
        """No yard: the tunnel's floor at its two portals (the open parts' ends at x = +-176 m) on the store's own
        ground (TERRAIN_Z), where its approach road is built, not PROFILE_ZOOM's ZOOM_STEP_M under it."""
        for name, make in (("worker", self.worker_view), ("server", self.server_view)):
            with self.subTest(store=name):
                view, elev = make(bare_surface(None), tunnel(), dem_z)
                view.parts([tunnel()], BOX)
                mouths = 0
                for fid, _sp, xy, z, _lo in view.open_parts([tunnel()], BOX):
                    xy, z = np.asarray(xy, np.float64), np.asarray(z, np.float64)
                    at = [i for i in (0, -1) if abs(xy[i, 0]) > 150.0]
                    la, lo, _ = FRAME.enu_to_geodetic(xy[at, 0], xy[at, 1], 0.0)
                    ground = FRAME.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))[2]
                    np.testing.assert_allclose(z[at], ground, atol=0.01, err_msg=f"{fid}: a portal off its approach")
                    mouths += len(at)
                self.assertEqual(mouths, 2, "both portals checked")

    def test_the_physics_ground_keeps_the_yard(self):
        """Only the tunnels' ground leaves the yards out: the terrain under a yard stays levelled."""
        bw._s = SimpleNamespace(dem=SimpleNamespace(sample=dem), surface=bare_surface("middle"), airports=None, sea=None,
                                lids=None)
        la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0]), np.array([0.0]), 0.0)
        z = dem(la, lo)
        self.assertGreater(float(np.abs(bw.ground(FRAME, la, lo, z) - z).max()), 1.0, "the yard levelled")


if __name__ == "__main__":
    unittest.main()
