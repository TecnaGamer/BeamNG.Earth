"""GitHub #1098: the Pont de Normandie's south approach (49.4263-49.4279 N, 0.2747 E). The elevation tiles hold the
bridge (a 60-150 m ridge exactly under the deck and its cables, over ~8 m of marsh: Copernicus GLO-30 is a surface
model), and the terrain block copied it as a sheer wall under the deck. Under a mapped deck, ground that stands well
over both sides of the deck is the bridge, not the ground: grading.DECK_GROUND_* lowers it to the line between the
sides (Rust: earthfast deckground.rs), for the plans' own elevation and the ground they grade alike."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import grading  # noqa: E402
import mapcells  # noqa: E402
from test_roads import features, FRAME  # noqa: E402
from test_grading import FakeMD  # noqa: E402

MARSH = 8.0


def enu(la, lo):
    e, n, _ = FRAME.geodetic_to_enu(np.asarray(la, np.float64), np.asarray(lo, np.float64), 0.0)
    return np.asarray(e, np.float64), np.asarray(n, np.float64)


def ridge(la, lo):
    """The marsh, with the deck (y = 0, -180 < x < 180) held as a ridge 100 m high, smeared 25 m either side."""
    e, n = enu(la, lo)
    return MARSH + 100.0 * np.clip(1.0 - np.abs(n) / 25.0, 0.0, None) * (np.abs(e) < 180.0)


def valley(la, lo):
    """A valley across the deck: the ground falls 30 % to its floor under the deck's middle."""
    e, _n = enu(la, lo)
    return 30.0 + 0.3 * np.abs(e)


def embankment(la, lo):
    """The marsh, with a road's 8 m embankment crossing under the deck along x = 60 (its top 16 m wide, 1:1 slopes)."""
    e, _n = enu(la, lo)
    return MARSH + np.clip(16.0 - np.abs(e - 60.0), 0.0, 8.0)


def fill(la, lo):
    """A motorway's 8 m fill along y = 0 (its top 12 m wide, 1:1 slopes) over the marsh, cut through by a street across
    it at |x| < 8: the elevation (a lidar model) under a short overpass, I-405 at 34.0492 N 118.4486 W."""
    e, n = enu(la, lo)
    bank = np.clip(14.0 - np.abs(n), 0.0, 8.0)
    return MARSH + np.where(np.abs(e) < 8.0, 0.0, bank)


def overpass_road():
    """A motorway along y = 0 from x -300 to 300, a 40 m bridge over the street (x -20 to 20)."""
    return features([[(-300.0, 0.0), (300.0, 0.0)]], ["motorway"], flags=[(0, "is_bridge", 280.0 / 600, 320.0 / 600)])


def deck_road():
    """A motorway along y = 0 from x -300 to 300, a bridge over its middle 360 m."""
    return features([[(-300.0, 0.0), (300.0, 0.0)]], ["motorway"], flags=[(0, "is_bridge", 0.2, 0.8)])


def grid(xs, ys):
    e, n = np.meshgrid(np.asarray(xs, np.float64), np.asarray(ys, np.float64))
    la, lo, _ = FRAME.enu_to_geodetic(e.ravel(), n.ravel(), 0.0)
    return np.asarray(la), np.asarray(lo), e.ravel(), n.ravel()


class DeckGroundTest(unittest.TestCase):
    def setUp(self):
        import roadz
        p = mock.patch.object(roadz, "PROVIDER", None)
        p.start()
        self.addCleanup(p.stop)

    def grader(self, elev, on=True):
        with mock.patch.object(grading, "DECK_GROUND_ON", on):
            return grading.Grader(FRAME, FakeMD(deck_road()), elev)

    def test_ridge_under_the_deck_is_the_marsh(self):
        g = self.grader(ridge)
        la, lo, _e, n = grid(np.arange(-150.0, 151.0, 30.0), np.arange(-100.0, 101.0, 5.0))
        z = g.apply(la, lo, ridge(la, lo))
        np.testing.assert_allclose(z, MARSH, atol=0.05)
        # the plans read it too (their own elevation: elev_raw as read)
        pl = g.store.planners_of(la[:1], lo[:1])[0][0]
        np.testing.assert_allclose(pl.elev(la, lo), MARSH, atol=0.05)
        self.assertGreater(float(np.max(pl.elev_raw(la, lo))), 100.0)

    def test_off_leaves_it(self):
        g = self.grader(ridge, on=False)
        la, lo, _e, _n = grid([0.0], np.arange(-10.0, 11.0, 5.0))
        with mock.patch.object(grading, "DECK_GROUND_ON", False):
            z = g.apply(la, lo, ridge(la, lo))
        self.assertGreater(float(z.max()), 100.0)

    def test_approach_past_the_deck_end_kept(self):
        g = self.grader(ridge)
        # (the elevation's ridge stops at the deck's ends here; 20 m onto the approach nothing is lowered)
        la, lo, _e, _n = grid([200.0, 240.0], np.arange(-100.0, 101.0, 10.0))
        base = ridge(la, lo) + 3.0          # (3 m over the marsh: not the ridge, and not lowered)
        np.testing.assert_allclose(g.apply(la, lo, base), self.grader(ridge, on=False).apply(la, lo, base),
                                   atol=1e-9)

    def test_valley_and_embankment_under_the_deck_stay(self):
        for elev in (valley, embankment):
            la, lo, _e, _n = grid(np.arange(-150.0, 151.0, 15.0), np.arange(-120.0, 121.0, 8.0))
            on = self.grader(elev).apply(la, lo, elev(la, lo))
            off = self.grader(elev, on=False).apply(la, lo, elev(la, lo))
            np.testing.assert_allclose(on, off, atol=1e-9, err_msg=elev.__name__)

    def test_abutment_on_its_fill_kept(self):
        """A short overpass's ends stand on the approach's fill, which the elevation holds along the deck right up to
        the street: no lowering at an end no other deck goes on from (DECK_GROUND_ABUT_M); I-405's decks read their
        ends 5 m low (a 21 % climb on the deck, a ledge off the fill)."""
        la, lo, _e, _n = grid([-19.0, -17.0, 17.0, 19.0], [0.0])
        with mock.patch.object(grading, "DECK_GROUND_ON", True):
            g = grading.Grader(FRAME, FakeMD(overpass_road()), fill)
        z = g.apply(la, lo, fill(la, lo))
        np.testing.assert_allclose(z, MARSH + 8.0, atol=0.5)
        # (the street under the deck's middle is the marsh)
        la, lo, _e, _n = grid([0.0], [0.0])
        self.assertLess(float(g.apply(la, lo, fill(la, lo))[0]), MARSH + 0.5)

    def test_abut_taper(self):
        line = np.array([[0.0, 0.0], [60.0, 0.0]])
        s = np.array([0.0, 5.0, 10.0, 30.0, 55.0, 60.0])
        t = grading.deck_ground_abut_taper(line, s, [], fade=10.0)
        np.testing.assert_allclose(t[[0, 2, 3, 4, 5]], [0.0, 1.0, 1.0, 0.5, 0.0], atol=1e-9)
        # a deck going on past the far end (a viaduct's next part): a joint there, lowered as before
        nxt = np.array([[60.0, 0.0], [200.0, 0.0]])
        t = grading.deck_ground_abut_taper(line, s, [nxt], fade=10.0)
        np.testing.assert_allclose(t[[0, 3, 5]], [0.0, 1.0, 1.0], atol=1e-9)
        # ... but not a copy of the same deck, nor a twin carriageway's deck 14 m beside it
        t = grading.deck_ground_abut_taper(line, s, [line.copy(), line + [0.0, 14.0]], fade=10.0)
        np.testing.assert_allclose(t[[0, 5]], [0.0, 0.0], atol=1e-9)

    def test_kept_with_the_plans(self):
        """Another process reading the cell's plans from the plan cache corrects the ground the same, without the
        map's road data (the corrected decks are kept with the plans)."""
        import shutil
        import tempfile
        import plancache
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.environ[plancache.RUN_ENV] = "deckground"
        self.addCleanup(os.environ.pop, plancache.RUN_ENV, None)
        la, lo, _e, _n = grid(np.arange(-150.0, 151.0, 30.0), np.arange(-100.0, 101.0, 10.0))
        a = self.grader(ridge)
        a.shared = plancache.for_grader(root, a, None, None)
        za = a.apply(la, lo, ridge(la, lo))
        md = FakeMD(deck_road())
        with mock.patch.object(grading, "DECK_GROUND_ON", True):
            b = grading.Grader(FRAME, md, ridge)
        b.shared = plancache.for_grader(root, b, None, None)
        zb = b.apply(la, lo, ridge(la, lo))
        self.assertEqual(md.calls, 0, "read from the cache: no road data fetched")
        np.testing.assert_allclose(zb, za, atol=1e-9)
        np.testing.assert_allclose(zb, MARSH, atol=0.05)
        # ... and the far tiles past the graded levels read them too (DeckGroundDem: only what is planned)
        np.testing.assert_allclose(b.deck_ground(la, lo, ridge(la, lo)), MARSH, atol=0.05)

    # -- tq425 (P1-3, ~/bnge-aiops/handoffs/tq425/investigation.md items 1, 2 and 7): apply(roads_only) is the ground a
    # tunnel's portals stand on (_tunnel_chains' ends: roads_ground_points). In production its base is the raw elevation
    # (tunnel_raw), so the corrected decks kept per planned cell (_deck_pack_cells(keys) <- self.dgcells) are its only
    # deck correction; dgcells is filled only by _plan_cell and _import. Asked before the points' cells are planned in
    # this process, or by another process that reads their plans from the plan cache (_cell_road_plans drops the decks
    # kept with them, kept[4]), it reads the elevation's bridge; after, the ground under it. The expectedFailure tests
    # fail today for exactly that; the fix makes them pass (an unexpected success then fails the run: drop the marks).

    def roads_only_three(self):
        """apply(roads_only) at points beside and under the deck: cold (nothing planned), warm (after a full apply
        planned the cells here) and from a second Grader reading the first's plan cache; and what that read did:
        {"loads": [(key, read, with its corrected decks)] of the cache's full-plan loads, "stages": [key] of the road
        stages made instead (_road_stage), "map": the map's road data fetched}."""
        import shutil
        import tempfile
        import plancache
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        la, lo, _e, _n = grid(np.arange(-150.0, 151.0, 30.0), [-15.0, 0.0, 15.0])
        base = ridge(la, lo)
        loads, stages = [], []
        real_stage = grading._Planner._road_stage

        def road_stage(pl, key):
            stages.append(key)
            return real_stage(pl, key)
        env = mock.patch.dict(os.environ, {plancache.RUN_ENV: "deckground-roadsonly"})
        with env, mock.patch.object(grading, "DECK_GROUND_ON", True):
            a = grading.Grader(FRAME, FakeMD(deck_road()), ridge)
            a.shared = plancache.for_grader(root, a, None, None)
            cold = a.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
            a.apply(la, lo, base)       # (plans the points' cells here: their corrected decks into dgcells)
            warm = a.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
            md = FakeMD(deck_road())
            b = grading.Grader(FRAME, md, ridge)
            b.shared = plancache.for_grader(root, b, None, None)
            real_load = b.shared.load

            def load(key):
                got = real_load(key)
                loads.append((key, got is not None, got is not None and got[4] is not None))
                return got
            b.shared.load = load
            with mock.patch.object(grading._Planner, "_road_stage", road_stage):
                disk = b.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
        return cold, warm, disk, {"loads": loads, "stages": stages, "map": md.calls}

    def test_roads_only_warm_reads_the_ground_under_the_deck(self):
        """(the fixture of the expectedFailure below: planned here, roads_only reads the marsh, not the ridge; the
        second Grader read every cell's full plans, with their corrected decks, from the cache: no road stage made
        again, no map data fetched)"""
        _cold, warm, _disk, read = self.roads_only_three()
        np.testing.assert_allclose(warm, MARSH, atol=0.05)
        self.assertTrue(read["loads"], "the disk case read the plan cache")
        self.assertTrue(all(ok and decks for _k, ok, decks in read["loads"]), read["loads"])
        self.assertEqual(read["stages"], [], "no road stage made instead of the cache's plans")
        self.assertEqual(read["map"], 0, "no road data fetched")

    @unittest.expectedFailure
    def test_roads_only_same_cold_warm_and_from_disk(self):
        """tq425: apply(roads_only) bitwise the same whatever this process planned before and whichever process
        planned the cells. Today: cold and from the plan cache 48 m beside the deck (15 m off) and 108 m under it, warm
        8 m (the marsh) everywhere."""
        cold, warm, disk, _read = self.roads_only_three()
        msg = "; ".join(f"{k} {float(np.min(v)):.2f}..{float(np.max(v)):.2f} m"
                        for k, v in (("cold", cold), ("warm", warm), ("disk", disk)))
        np.testing.assert_array_equal(cold, warm, "cold vs warm (after planning here): " + msg)
        np.testing.assert_array_equal(disk, warm, "from the plan cache vs warm: " + msg)

    def portal_plans(self, order, raw=True):
        """{fid: (z, xy in FRAME)} of cell K's tunnel plans (TUNNEL_TAG) with cells K (the tube's, north of the deck's
        line) and N (its neighbour south, the deck only) planned in order, in a fresh Grader (one process) on a fresh
        plan cache. The tube starts under the deck (x 60, y -5: in K, 7 m from N) and runs 300 m north under a hill;
        raw: the tunnels' ground is the raw elevation (tunnel_raw), as earthd and the block workers set it; None: the
        plans' own (decked) elevation, as the other tests' Graders."""
        import shutil
        import tempfile
        import plancache

        def elev(la, lo):
            e, n = enu(la, lo)
            return ridge(la, lo) + 40.0 * np.exp(-((n - 220.0) / 90.0) ** 2) * np.exp(-((e - 60.0) / 120.0) ** 2)
        def cell(x, y):
            la, lo, _ = FRAME.enu_to_geodetic(np.array([x]), np.array([y]), 0.0)
            return mapcells.cell_of(float(la[0]), float(lo[0]))
        k, n = cell(60.0, 100.0), cell(60.0, -40.0)
        self.assertNotEqual(k, n)
        deck = [(-300.0, 0.0), (300.0, 0.0)]
        both = features([deck, [(60.0, -5.0), (60.0, 600.0)]], ["motorway", "secondary"],
                        flags=[(0, "is_bridge", 0.2, 0.8), (1, "is_tunnel", 0.0, 0.6)], ids=["deck", "tube"])
        alone = features([deck], ["motorway"], flags=[(0, "is_bridge", 0.2, 0.8)], ids=["deck"])

        class CellMD:       # (each cell its own roads: the tube is in K alone)
            def cell(self, key, layers=None, kind=None):
                c = type("C", (), {})()
                c.layers = {"roads": both if key == k else alone}
                return c
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        env = mock.patch.dict(os.environ, {plancache.RUN_ENV: "deckground-portal"})
        with env, mock.patch.object(grading, "DECK_GROUND_ON", True):
            g = grading.Grader(FRAME, CellMD(), elev)
            if raw:
                g.tunnel_raw = elev
            g.shared = plancache.for_grader(root, g, None, None)
            for key in {"KN": (k, n), "NK": (n, k)}[order]:
                g.store.planner_of_cell(key)._cell_plans(key)
            pl = g.store.planner_of_cell(k)
            got = {}
            for fid, p in pl._cell_plans(k):
                if grading.TUNNEL_TAG in fid:
                    xy = np.asarray(p.xy, np.float64)
                    la, lo, _ = pl.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
                    got[fid] = (np.array(p.z, np.float64), np.stack(enu(la, lo), axis=1))
        return got

    def test_portal_plans_reach_the_south_portal_in_both_orders(self):
        """(the fixture of the expectedFailure below, as it runs: with tunnel_raw, either order plans the tube's
        tunnel plans in K, from its south portal under the deck, x 60 y -5)"""
        for order in ("KN", "NK"):
            got = self.portal_plans(order)
            self.assertTrue(got, f"{order}: the fixture's tube has tunnel plans")
            xy = np.concatenate([v[1] for v in got.values()])
            south = xy[np.argmin(xy[:, 1])]
            np.testing.assert_allclose(south, [60.0, -5.0], atol=1.0, err_msg=order)

    def test_portal_plans_order_free_on_the_decked_ground(self):
        """(the fixture of the expectedFailure below: without tunnel_raw the tunnels' ground is the decked elevation,
        _elev_decked, which hides the bug: the same plans in both orders, the portal on the marsh)"""
        kn, nk = self.portal_plans("KN", raw=False), self.portal_plans("NK", raw=False)
        self.assertTrue(kn)
        self.assertEqual(sorted(kn), sorted(nk))
        for fid in kn:
            np.testing.assert_array_equal(kn[fid][0], nk[fid][0], fid)
        self.assertLess(min(float(v[0].min()) for v in kn.values()), MARSH + 1.0)

    @unittest.expectedFailure
    def test_portal_plans_the_same_whichever_cell_is_planned_first(self):
        """tq425 end to end: cell K's tunnel plans (plans.npz ':tun' z, kept under PLANS_FORMAT and shared) bitwise the
        same with K planned before or after its neighbour N. Today: K first, the portal under the deck is on the raw
        ridge (the mouth's first z 88.09 m, the section after it 19 points); N first, N's corrected decks are in dgcells
        when the tube is solved: the mouth at 8.15 m (the marsh), ~80 m lower, the section 18 points."""
        kn, nk = self.portal_plans("KN"), self.portal_plans("NK")
        firsts = "; ".join(f"{o} " + ", ".join(f"{f.split('#', 1)[-1]} {float(v[0][0]):.2f}"
                                               for f, v in sorted(p.items()))
                           for o, p in (("K first", kn), ("N first", nk)))
        self.assertEqual(sorted(kn), sorted(nk), "the tunnel plans' ids: " + firsts)
        for fid in kn:
            np.testing.assert_array_equal(kn[fid][0], nk[fid][0], f"{fid}: " + firsts)

    def test_points_asked_apart_or_together_agree(self):
        g = self.grader(ridge)
        la, lo, _e, _n = grid(np.arange(-150.0, 151.0, 50.0), np.arange(-60.0, 61.0, 20.0))
        whole = g.apply(la, lo, ridge(la, lo))
        one = np.array([g.apply(la[i:i + 1], lo[i:i + 1], ridge(la[i:i + 1], lo[i:i + 1]))[0] for i in range(len(la))])
        np.testing.assert_allclose(whole, one, atol=1e-9)


if __name__ == "__main__":
    unittest.main()
