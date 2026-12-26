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
from test_roads import features, FRAME, LAT, LON, M_LAT, M_LON  # noqa: E402
from test_grading import FakeMD  # noqa: E402

MARSH = 8.0


class Recorder(dict):
    """A planner's dgcells that counts its reads (a tunnel portal's ground never reads it, tq425)."""

    def __init__(self, *a):
        super().__init__(*a)
        self.reads = 0

    def get(self, *a):
        self.reads += 1
        return super().get(*a)

    def __getitem__(self, k):
        self.reads += 1
        return super().__getitem__(k)

    def __contains__(self, k):
        self.reads += 1
        return super().__contains__(k)


def poisoned(dg):
    """A cell's corrected decks [(deck key, line, half, rows)] with their sides' ground 500 m down."""
    out = []
    for dk, line, half, rows in dg:
        r = np.array(rows, np.float64, copy=True)
        r[:, 1:3] = -500.0
        out.append((dk, line, half, r))
    return out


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


def deck_over_tunnel():
    """deck_road, and a street mapped in a tunnel under its middle (x = 0, y -40 to 40): a trench the bridge crosses."""
    return features([[(-300.0, 0.0), (300.0, 0.0)], [(0.0, -40.0), (0.0, 40.0)]], ["motorway", "residential"],
                    flags=[(0, "is_bridge", 0.2, 0.8), (1, "is_tunnel")])


def cut(la, lo):
    """The banks at 8 m; a motorway's cut along y = 0 (|y| < 15) at 0 m, but under the deck crossing it (x = 0, a
    primary's 10 m) the elevation holds the deck at the banks' height, 15 m either side of its line (10 m past its
    sides, within grading.UNDER_DECK_SIDE_M): I-90 in the Turnpike's cut under the BU Bridge's decks, fork #318."""
    e, n = enu(la, lo)
    return np.where((np.abs(n) < 15.0) & (np.abs(e) > 15.0), 0.0, 8.0)


def cut_roads():
    """A road along x = 0 from y -300 to 300, a bridge over its middle 120 m (the cut); the motorway along y = 0 on the
    ground in the cut."""
    return features([[(0.0, -300.0), (0.0, 300.0)], [(-300.0, 0.0), (300.0, 0.0)]], ["primary", "motorway"],
                    flags=[(0, "is_bridge", 0.4, 0.6)])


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
        # (the ground over a deck's road is lowered to it whatever the elevation holds, grading.under_decks, #195: the
        # ridge is left in what the plans read and grade, and would stand in the ground but for that rule)
        with mock.patch.object(grading, "DECK_GROUND_ON", False):
            with mock.patch.object(grading, "under_decks", lambda px, py, z, decks: np.asarray(z, np.float64).ravel()):
                z = g.apply(la, lo, ridge(la, lo))
            pl = g.store.planners_of(la[:1], lo[:1])[0][0]
            self.assertGreater(float(np.max(pl.elev(la, lo))), 100.0)
            self.assertLess(float(g.apply(la, lo, ridge(la, lo))[2]), 30.0)     # (under the deck: its road's height)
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
        the street: no lowering at an end no other deck goes on from; I-405's decks read their ends 5 m low (a 21 %
        climb on the deck, a ledge off the fill). The ends' height is the solve's (grade3d, #116 /
        #121: the earth follows the road; the deck, costing no earthwork, sits nearest its ground and its approaches
        bend to it), not the fill's top; past an end the road's last height goes on under the deck's first metres, at
        its top, as far as the road's core reaches round (#235: no dip before the joint), the abutment's slope down
        from there."""
        with mock.patch.object(grading, "DECK_GROUND_ON", True):
            g = grading.Grader(FRAME, FakeMD(overpass_road()), fill)
        la, lo, _e, _n = grid([-19.0, 19.0], [0.0])
        g.apply(la, lo, fill(la, lo))
        ends = [(float(p.xy[i, 0]), float(p.z[i]), p.half) for p in g.plans(la, lo)
                for i, abut in ((0, p.abut[0]), (-1, p.abut[1])) if abut]
        self.assertEqual(sorted(round(x) for x, _z, _h in ends), [-20, 20])
        for x, end, half in ends:
            # (the end on the approach's fill, not metres low)
            self.assertGreater(end, MARSH + 8.0 - 1.0)
            past = np.array([0.0, 1.0, 3.0, half])
            la, lo, _e, _n = grid(x - np.sign(x) * past, [0.0])
            z = g.apply(la, lo, fill(la, lo))
            # (no ledge at the end; under the deck within the road's round end, its last height)
            np.testing.assert_allclose(z[:3], end, atol=0.1)
            # (past it, the abutment's slope down from the end, 1 in SLOPE_RUN)
            self.assertAlmostEqual(float(z[3]), end - half / grading.SLOPE_RUN, delta=0.1)
        # (the street under the deck's middle is the marsh)
        la, lo, _e, _n = grid([0.0], [0.0])
        self.assertLess(float(g.apply(la, lo, fill(la, lo))[0]), MARSH + 0.5)

    def test_a_road_in_a_cut_under_a_deck_is_in_its_cut(self):
        """Looking across the deck the banks stand as high as it: no ridge. Along the motorway passing under it, its own
        ground either side is the cut, and the ground under the deck along it is lowered to it, for the plans' own
        elevation (the 3D solve's) and the ground they grade alike; the banks beside the motorway under the deck stay."""
        with mock.patch.object(grading, "DECK_GROUND_ON", True):
            g = grading.Grader(FRAME, FakeMD(cut_roads()), cut)
        la, lo, _e, _n = grid(np.arange(-12.0, 13.0, 4.0), [0.0])
        self.assertEqual(float(cut(la, lo).min()), 8.0)
        z = g.apply(la, lo, cut(la, lo))
        pl = g.store.planners_of(la[:1], lo[:1])[0][0]
        np.testing.assert_allclose(pl.elev(la, lo), 0.0, atol=0.05)
        self.assertLess(float(z.max()), 1.0)               # (the motorway's graded surface in its cut)
        la, lo, _e, _n = grid([0.0], [40.0, -40.0])        # (the deck's banks, off the motorway: as read)
        np.testing.assert_allclose(pl.elev(la, lo), 8.0, atol=1e-9)

    def test_under_strips_pure(self):
        deck = np.array([[0.0, -60.0], [0.0, 60.0]])
        road = np.array([[-100.0, 0.0], [100.0, 0.0]])
        (pts, gh), = grading.deck_under_roads(deck, 8.0, [(road, 10.0), (road + [0.0, 200.0], 10.0)])
        self.assertEqual(gh, 10.0)
        z = np.where(np.abs(pts[:, 0]) > 20.0, 1.0 + 0.01 * pts[:, 0], 9.0)
        (ln, half, rows), = grading.deck_under_strips(deck, 8.0, pts, z, gh, [(deck, 8.0)])
        self.assertEqual(half, 10.0)
        # (the straight line between its ground either side, never over the elevation)
        np.testing.assert_allclose(rows[:, 1], 1.0 + 0.01 * ln[:, 0], atol=1e-6)
        self.assertTrue((rows[:, 1] <= np.interp(ln[:, 0], pts[:, 0], z) + 1e-9).all())
        # a deck's own approach (going on from its end) is not under it; nor is ground lower than the line
        self.assertEqual(grading.deck_under_roads(deck, 8.0, [(np.array([[0.0, 60.0], [0.0, 200.0]]), 5.0)]), [])
        self.assertEqual(grading.deck_under_strips(deck, 8.0, pts, 1.0 + 0.01 * pts[:, 0], gh, [(deck, 8.0)]), [])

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

    def test_tunnel_networks_read_the_plans_ground(self):
        """The tunnel networks read their cover on the ground the plans read (Grader.tunnel_ground: the planner's own
        correction, by the decks round each point whatever was planned before), not on the elevation as read: the
        bridge it holds over a trench was cover, a tube (a low arch where it is lower) under the deck, its portals'
        lintels standing through it (Barcelona's Ronda, the street bridge over the trunk's trench)."""
        import roads
        md = FakeMD(deck_over_tunnel())
        with mock.patch.object(grading, "DECK_GROUND_ON", True):
            g = grading.Grader(FRAME, md, ridge)
        la, lo, _e, _n = grid([-6.0, 0.0, 6.0], np.arange(-40.0, 41.0, 5.0))
        self.assertGreater(float(ridge(la, lo).max()), 100.0)
        np.testing.assert_allclose(g.tunnel_ground(la, lo), MARSH, atol=0.05)
        # the same where nothing was planned first and where everything was (one source: the plans' own elevation)
        g.apply(la, lo, ridge(la, lo))
        pl = g.store.planners_of(la[:1], lo[:1])[0][0]
        np.testing.assert_allclose(g.tunnel_ground(la, lo), pl.elev(la, lo), atol=1e-9)
        # ... the planner's own tunnel networks read it too (_tunnel_chains)
        st = pl._tunnel_chains().store_at(float(la[0]), float(lo[0]))
        np.testing.assert_allclose(st.raw(la, lo), MARSH, atol=0.05)
        f = md.feats

        def chunks(raw):
            tp = roads.TunnelProfiles(FRAME, lambda key: f, ridge)
            tp.raw = raw
            return roads._tunnel_chunks(tp, [f], (-128.0, -128.0, 128.0, 128.0))
        self.assertTrue(any(c.get("tunnel") for c in chunks(ridge)), "(on the elevation as read: a tube)")
        ch = chunks(g.tunnel_ground)
        self.assertTrue(ch)
        self.assertFalse(any(c.get("tunnel") for c in ch), "the trench under the deck in the open: no tube, no portals")

    # -- tq425 (P1-3, ~/bnge-aiops/handoffs/tq425/investigation.md items 1, 2 and 7): apply(roads_only) is the ground a
    # tunnel's portals stand on (_tunnel_chains' ends: roads_ground_points). In production its base is the raw elevation
    # (tunnel_raw), so the corrected decks kept per planned cell (_deck_pack_cells(keys) <- self.dgcells) are its only
    # deck correction; dgcells is filled only by _plan_cell and _import. Asked before the points' cells are planned in
    # this process, or by another process that reads their plans from the plan cache (_cell_road_plans drops the decks
    # kept with them, kept[4]), it read the elevation's bridge; after, the ground under it. The fix: a portal's cells'
    # corrected decks are made for it (_portal_cell_decks), never read from dgcells.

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
        loads, stages, makes = [], [], []
        real_stage = grading._Planner._road_stage
        real_make = grading._Planner._make_cell

        def road_stage(pl, key):
            stages.append(key)
            return real_stage(pl, key)

        def make_cell(pl, key):
            makes.append(key)
            return real_make(pl, key)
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
            with mock.patch.object(grading._Planner, "_road_stage", road_stage), \
                    mock.patch.object(grading._Planner, "_make_cell", make_cell):
                disk = b.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
        return cold, warm, disk, {"loads": loads, "stages": stages, "makes": makes, "map": md.calls}

    def test_roads_only_warm_reads_the_ground_under_the_deck(self):
        """(the fixture of the test below: planned here, roads_only reads the marsh, not the ridge; the second Grader
        read every cell's full plans, with their corrected decks, from the cache: no road stage and no cell made again.
        tq425: it fetches the map's road data now, to make the portal's corrected decks itself (_portal_cell_decks:
        never the kept copies, dgcells), so no "no road data fetched" here any more)"""
        _cold, warm, _disk, read = self.roads_only_three()
        np.testing.assert_allclose(warm, MARSH, atol=0.05)
        self.assertTrue(read["loads"], "the disk case read the plan cache")
        self.assertTrue(all(ok and decks for _k, ok, decks in read["loads"]), read["loads"])
        self.assertEqual(read["stages"], [], "no road stage made instead of the cache's plans")
        self.assertEqual(read["makes"], [], "no cell's plans made instead of the cache's")

    def test_roads_only_same_cold_warm_and_from_disk(self):
        """tq425: apply(roads_only) bitwise the same whatever this process planned before and whichever process
        planned the cells. Before the fix: cold and from the plan cache 48 m beside the deck (15 m off) and 108 m under
        it, warm 8 m (the marsh) everywhere."""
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
        return self.portal_state(order, raw)["tun"]

    def portal_state(self, order, raw=True):
        """portal_plans' run, and what else it kept of cell K: {"tun": portal_plans', "covers", "opens": K's in the
        planner, "kept": (the plan cache's copy of K: {fid: (z, xy)} of its tunnel plans, covers, opens, the identity of
        its corrected decks), "complete": K known complete and not short, "ground": roads_ground_points at the south
        portal (60, -5) in this Grader and in a second one reading the same plan cache}."""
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

            def tun(plans):
                got = {}
                for fid, p in plans:
                    if grading.TUNNEL_TAG in fid:
                        xy = np.asarray(p.xy, np.float64)
                        la, lo, _ = pl.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
                        got[fid] = (np.array(p.z, np.float64), np.stack(enu(la, lo), axis=1))
                return got
            out = {"tun": tun(pl._cell_plans(k)), "covers": list(pl.covers.get(k, [])),
                   "opens": list(pl.opens.get(k, []))}
            kept = g.shared.load(k)
            self.assertIsNotNone(kept, "K's plans are in the plan cache")
            out["kept"] = (tun(kept[0]), kept[2], kept[3], grading.deck_patches_id(kept[4]))
            out["complete"] = (bool(g.shared.known_complete(k)) and not g.shared.is_short(k) and k not in pl.short)
            pla, plo, _ = FRAME.enu_to_geodetic(np.array([60.0]), np.array([-5.0]), 0.0)
            pla, plo = np.asarray(pla, np.float64), np.asarray(plo, np.float64)
            ground = [grading.roads_ground_points(g, pla, plo, elev(pla, plo))]
            h = grading.Grader(FRAME, CellMD(), elev)
            if raw:
                h.tunnel_raw = elev
            h.shared = plancache.for_grader(root, h, None, None)
            ground.append(grading.roads_ground_points(h, pla, plo, elev(pla, plo)))
            out["ground"] = ground
        return out

    def test_portal_plans_reach_the_south_portal_in_both_orders(self):
        """(the fixture of the order test below, as it runs: with tunnel_raw, either order plans the tube's
        tunnel plans in K, from its south portal under the deck, x 60 y -5)"""
        for order in ("KN", "NK"):
            got = self.portal_plans(order)
            self.assertTrue(got, f"{order}: the fixture's tube has tunnel plans")
            xy = np.concatenate([v[1] for v in got.values()])
            south = xy[np.argmin(xy[:, 1])]
            np.testing.assert_allclose(south, [60.0, -5.0], atol=1.0, err_msg=order)

    def test_portal_plans_order_free_on_the_decked_ground(self):
        """(the fixture of the order test below: without tunnel_raw the tunnels' ground is the decked elevation,
        _elev_decked, which hides the bug: the same plans in both orders, the portal on the marsh)"""
        kn, nk = self.portal_plans("KN", raw=False), self.portal_plans("NK", raw=False)
        self.assertTrue(kn)
        self.assertEqual(sorted(kn), sorted(nk))
        for fid in kn:
            np.testing.assert_array_equal(kn[fid][0], nk[fid][0], fid)
        # (upstream's check that the portal lies on the marsh is not kept: the fork's 3D solve sets the portal's height
        # from its approach road's line, AGENTS.md invariant 1)

    def test_portal_plans_the_same_whichever_cell_is_planned_first(self):
        """tq425 end to end: cell K's tunnel plans (plans.npz ':tun' z, kept under PLANS_FORMAT and shared) bitwise the
        same with K planned before or after its neighbour N. Before the fix: K first, the portal under the deck was on
        the raw ridge (the mouth's first z 88.09 m, the section after it 19 points); N first, N's corrected decks were
        in dgcells when the tube was solved: the mouth at 8.15 m (the marsh), ~80 m lower, the section 18 points.
        Also the same: their xy, K's covers and opens, the plan cache's copy of all of them and of K's corrected decks,
        and the portal's ground read by a second process from that cache."""
        kn, nk = self.portal_state("KN"), self.portal_state("NK")
        firsts = "; ".join(f"{o} " + ", ".join(f"{f.split('#', 1)[-1]} {float(v[0][0]):.2f}"
                                               for f, v in sorted(p["tun"].items()))
                           for o, p in (("K first", kn), ("N first", nk)))

        def same_tun(a, b, what):
            self.assertEqual(sorted(a), sorted(b), f"{what}: the tunnel plans' ids: " + firsts)
            for fid in a:
                np.testing.assert_array_equal(a[fid][0], b[fid][0], f"{what} {fid} z: " + firsts)
                np.testing.assert_array_equal(a[fid][1], b[fid][1], f"{what} {fid} xy")

        def same_lines(a, b, what):
            self.assertEqual(len(a), len(b), what)
            for la, lb in zip(a, b):        # ((line, width) or, the fork's covers, (line, width, ...))
                np.testing.assert_array_equal(np.asarray(la[0]), np.asarray(lb[0]), what)
                self.assertEqual(len(la), len(lb), what)
                for wa, wb in zip(la[1:], lb[1:]):
                    np.testing.assert_array_equal(np.asarray(wa), np.asarray(wb), what)
        same_tun(kn["tun"], nk["tun"], "planned")
        same_lines(kn["covers"], nk["covers"], "covers")
        same_lines(kn["opens"], nk["opens"], "opens")
        same_tun(kn["kept"][0], nk["kept"][0], "cached")
        same_lines(kn["kept"][1], nk["kept"][1], "cached covers")
        same_lines(kn["kept"][2], nk["kept"][2], "cached opens")
        self.assertEqual(kn["kept"][3], nk["kept"][3], "cached corrected decks")
        for o, st in (("KN", kn), ("NK", nk)):
            self.assertTrue(st["complete"], f"{o}: K complete, not short")
            xy = np.concatenate([v[1] for v in st["tun"].values()])
            z = np.concatenate([v[0] for v in st["tun"].values()])
            self.assertTrue(np.isfinite(z[np.argmin(xy[:, 1])]), f"{o}: the south mouth solved (its height: the fork's solve)")
            np.testing.assert_array_equal(st["ground"][0], st["ground"][1], f"{o}: the portal's ground, second process")
        np.testing.assert_array_equal(kn["ground"][0], nk["ground"][0], "the portal's ground, KN vs NK")

    def deck_points(self):
        """roads_only_three's points beside and under the deck, and the ridge at them."""
        la, lo, _e, _n = grid(np.arange(-150.0, 151.0, 30.0), [-15.0, 0.0, 15.0])
        return la, lo, ridge(la, lo)

    def test_roads_only_never_reads_dgcells(self):
        """tq425: a portal's ground (apply roads_only) never reads the corrected decks kept with the cells planned here
        (dgcells): after a full apply they are replaced by poisoned copies (their sides' ground 500 m down) that count
        their reads. (i) The full path's pack of the portal's exact cells made from the poison first: roads_only still
        reads what a fresh Grader reads, the marsh under the deck (a pack memo shared with the full path fails here);
        (ii) no pack kept: no read of dgcells at all."""
        la, lo, base = self.deck_points()
        with mock.patch.object(grading, "DECK_GROUND_ON", True):
            cold = grading.Grader(FRAME, FakeMD(deck_road()), ridge).apply(la, lo, base, grading.ROAD_LIFT,
                                                                           roads_only=True)
            g = grading.Grader(FRAME, FakeMD(deck_road()), ridge)
            g.apply(la, lo, base)
            recs = []
            for pl in g.store.planners.values():
                self.assertTrue(pl.dgcells, "the full apply planned the cells here")
                pl.dgcells = Recorder({k: poisoned(v) for k, v in pl.dgcells.items()})
                pl.__dict__.get("_dg_cell_packs", {}).clear()
                recs.append(pl.dgcells)
            pl = g.store.planners_of(la[:1], lo[:1])[0][0]
            keys = pl._keys(la, lo, grading.PORTAL_REACH_M)
            pl._deck_pack_cells(keys)
            mk = tuple(sorted(str(k) for k in keys))
            self.assertTrue(any(k == mk or k == (mk, False) for k in pl.__dict__.get("_dg_cell_packs", {})),
                            "the full path's pack of the portal's cells is kept")
            self.assertLess(float(np.min(pl._deck_ground(la, lo, base, keys=keys))), -100.0, "the poison works")
            got = g.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
            np.testing.assert_array_equal(got, cold, "(i) roads_only after the full path's pack of its cells")
            np.testing.assert_allclose(got, MARSH, atol=0.05)
            for p in g.store.planners.values():
                p.__dict__.get("_dg_cell_packs", {}).clear()
            for r in recs:
                r.reads = 0
            got = g.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
            self.assertEqual(sum(r.reads for r in recs), 0, "(ii) dgcells read")
            np.testing.assert_array_equal(got, cold, "(ii) roads_only, no pack kept")

    def test_roads_only_short_corrections_never_kept(self):
        """tq425: a portal's corrected decks made while the elevation read failed are used for that read alone (its
        reader is told: not kept either), never kept (_portal_decks) nor their pack; once their retry time is past, the
        next read makes them complete and keeps them, the same as a Grader that never failed."""
        import revisit
        la, lo, base = self.deck_points()
        state = {"fail": True}

        def elev(la_, lo_):
            if state["fail"]:
                revisit.fault(here=True)
            return ridge(la_, lo_)
        with mock.patch.object(grading, "DECK_GROUND_ON", True):
            clean = grading.Grader(FRAME, FakeMD(deck_road()), ridge).apply(la, lo, base, grading.ROAD_LIFT,
                                                                            roads_only=True)
            g = grading.Grader(FRAME, FakeMD(deck_road()), elev)
            with revisit.scope() as rd:
                g.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
            self.assertGreater(rd.n, 0, "the reader is told its read was short")
            pl = g.store.planners_of(la[:1], lo[:1])[0][0]
            self.assertTrue(pl.__dict__.get("_dg_faulted"), "the short corrections are the faulted ones")
            self.assertEqual(dict(pl.__dict__.get("_portal_decks", {})), {}, "short corrections kept")
            self.assertEqual([k for k in pl.__dict__.get("_dg_cell_packs", {}) if k[1] is True], [], "short pack kept")
            state["fail"] = False
            # (their retry time past: DECK_GROUND_RETRY_S)
            faulted = pl.__dict__["_dg_faulted"]
            for k, v in list(faulted.items()):
                faulted[k] = (v[0] - grading.DECK_GROUND_RETRY_S - 1.0,) + tuple(v[1:])
            again = g.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
            self.assertTrue(pl.__dict__.get("_portal_decks"), "complete corrections kept")
        np.testing.assert_array_equal(again, clean)
        np.testing.assert_allclose(again, MARSH, atol=0.05)

    def test_portal_corrections_made_once_and_only_for_portals(self):
        """tq425's cost: a full apply never makes a portal's corrected decks; a portal read again makes none."""
        la, lo, base = self.deck_points()
        calls, made = [], []
        real_portal = grading._Planner._portal_cell_decks
        real_cell = grading._Planner._cell_deck_patches

        def portal(pl, key):
            calls.append(key)
            return real_portal(pl, key)

        def cell(pl, key):
            made.append(key)
            return real_cell(pl, key)
        with mock.patch.object(grading, "DECK_GROUND_ON", True):
            g = grading.Grader(FRAME, FakeMD(deck_road()), ridge)
            with mock.patch.object(grading._Planner, "_portal_cell_decks", portal):
                g.apply(la, lo, base)
            self.assertEqual(calls, [], "a full apply made a portal's corrected decks")
            first = g.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
            pl = g.store.planners_of(la[:1], lo[:1])[0][0]
            n = pl.__dict__["_dg_stats"]["portal_made"]
            self.assertGreater(n, 0)
            with mock.patch.object(grading._Planner, "_cell_deck_patches", cell):
                again = g.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
                part = g.apply(la[:4], lo[:4], base[:4], grading.ROAD_LIFT, roads_only=True)
            self.assertEqual(made, [], "a portal read again made corrected decks")
            self.assertEqual(pl.__dict__["_dg_stats"]["portal_made"], n)
        np.testing.assert_array_equal(again, first)
        np.testing.assert_array_equal(part, first[:4])

    def test_roads_only_by_a_region_edge_reads_the_foreign_cell_the_same(self):
        """tq425: a portal within PORTAL_REACH_M of a planning region's edge, beside a deck in the next region's cells:
        its ground the same before and after that foreign cell is planned and read in (_import: its corrected decks
        mapped into dgcells), after its own cells are planned, and in another process reading their plans from the
        plan cache; the deck's correction moves it (the portal's corrected decks are made in its own planner's
        frame, never imported)."""
        import geotiles
        import shutil
        import tempfile
        import plancache
        rx, ry = geotiles.region_of(LAT, LON)
        lon_b = rx * 360.0 / (1 << geotiles.PLAN_Z) - 180.0       # (the region's west edge)
        self.assertEqual(geotiles.region_of(LAT, lon_b + 1e-6), (rx, ry))
        self.assertEqual(geotiles.region_of(LAT, lon_b - 1e-6), (rx - 1, ry))
        x_deck = (lon_b - LON) * M_LON - 4.0        # (the deck 4 m west of the edge, in the west region's cells)
        lon_deck = LON + x_deck / M_LON
        deck = features([[(x_deck, -300.0), (x_deck, 300.0)]], ["motorway"], flags=[(0, "is_bridge", 0.2, 0.8)],
                        ids=["deck"])
        far = features([[(x_deck + 2000.0, 2000.0), (x_deck + 2100.0, 2000.0)]], ["residential"], ids=["far"])

        class EdgeMD:       # (the deck in the west region's cells alone)
            def cell(self, key, layers=None, kind=None):
                c = type("C", (), {})()
                c.layers = {"roads": deck if geotiles.region_of_cell(key) == (rx - 1, ry) else far}
                return c

        def elev(la_, lo_):
            d = (np.asarray(lo_, np.float64) - lon_deck) * M_LON
            n = (np.asarray(la_, np.float64) - LAT) * M_LAT
            return MARSH + 100.0 * np.clip(1.0 - np.abs(d) / 25.0, 0.0, None) * (np.abs(n) < 180.0)
        d, n = np.meshgrid([2.0, 6.0, 10.0, 20.0], [-10.0, 0.0, 10.0])
        lo = lon_b + d.ravel() / M_LON
        la = LAT + n.ravel() / M_LAT
        base = elev(la, lo)
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        env = mock.patch.dict(os.environ, {plancache.RUN_ENV: "deckground-edge"})
        with env, mock.patch.object(grading, "DECK_GROUND_ON", True):
            g = grading.Grader(FRAME, EdgeMD(), elev)
            g.shared = plancache.for_grader(root, g, None, None)
            before = g.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
            self.assertEqual(len(g.store.planners_of(la, lo)), 1, "the points in one region")
            pa = g.store.planners_of(la, lo)[0][0]
            self.assertEqual(pa.region, (rx, ry))
            keys = pa._keys(la, lo, grading.PORTAL_REACH_M)
            foreign = [k for k in keys if pa._foreign(k) is not None]
            self.assertTrue(foreign, "a portal cell in the next region")
            for k in foreign:
                pa._cell_plans(k)
            self.assertTrue(all(k in dict(pa.dgcells) for k in foreign), "the foreign cell's decks read in")

            def forget():           # (nothing kept of the portal's reads before: made again)
                for p in g.store.planners.values():
                    p.__dict__.get("_dg_cell_packs", {}).clear()
                    p.__dict__.get("_portal_decks", {}).clear()
            forget()
            after = g.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
            g.apply(la, lo, base)       # (its own cells planned too)
            forget()
            planned = g.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
            h = grading.Grader(FRAME, EdgeMD(), elev)
            h.shared = plancache.for_grader(root, h, None, None)
            disk = h.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
        np.testing.assert_array_equal(after, before, "after the foreign cell is read in")
        np.testing.assert_array_equal(planned, before, "after its own cells are planned")
        np.testing.assert_array_equal(disk, before, "another process, from the plan cache")
        self.assertLess(float(np.min(before - base)), -20.0, "the foreign deck's correction moves the portal")

    def test_roads_only_on_a_raceway_band_reads_no_planned_state(self):
        """tq425: a portal on a raceway's band (a deck crossing it, bumpy ground along it): roads_only skips the raceway
        step (its smoothing switched on by the carriageways kept with the cells planned here, its surface sampled from
        the decked elevation without a cell's stack: dgcells), so its ground is the same after the cells are planned
        by a full apply elsewhere as on a fresh Grader, and reads neither the elevation of the plans nor dgcells."""
        f = features([[(-400.0, 0.0), (400.0, 0.0)], [(40.0, -300.0), (40.0, 300.0)]], ["raceway", "motorway"],
                     flags=[(1, "is_bridge", 0.2, 0.8)])

        def ground(la_, lo_):
            e, n = enu(la_, lo_)
            return (MARSH + 0.4 * np.sin(2 * np.pi * e / 9.0) + 2.0 * np.sin(2 * np.pi * e / 300.0)
                    + 100.0 * np.clip(1.0 - np.abs(e - 40.0) / 25.0, 0.0, None) * (np.abs(n) < 180.0))
        la, lo, _e, _n = grid([10.0, 40.0, 70.0], [0.0])
        fla, flo, _e, _n = grid([10.0, 40.0, 70.0], [-60.0, 60.0])
        base = ground(la, lo)
        # (smoothing on and the default raceway branch whatever the environment says: BNE_RACEWAY_SMOOTH and
        # BNE_RACEWAY_DIG are read once, at import; with smoothing off the check passes on the unfixed code too)
        import racedig
        with mock.patch.object(grading, "DECK_GROUND_ON", True), \
                mock.patch.object(grading, "RACEWAY_SMOOTH_ON", True), mock.patch.object(racedig, "ON", False):
            cold = grading.Grader(FRAME, FakeMD(f), ground).apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
            g = grading.Grader(FRAME, FakeMD(f), ground)
            g.apply(fla, flo, ground(fla, flo))         # (off the band: plans the cells, their kept carriageways)
            pl = g.store.planners_of(la[:1], lo[:1])[0][0]
            keys = pl._keys(la, lo, grading.PORTAL_REACH_M)
            self.assertEqual(sorted(map(str, pl._planned_keys(keys))), sorted(map(str, keys)), "the cells planned")
            self.assertTrue(any(pl.keeps.get(k) for k in keys), "the raceway kept with them")
            calls = []
            real = pl.elev

            def counted(*a, **k):
                calls.append(1)
                return real(*a, **k)
            pl.elev = counted
            pl.dgcells = rec = Recorder(dict(pl.dgcells))
            got = g.apply(la, lo, base, grading.ROAD_LIFT, roads_only=True)
        self.assertEqual(len(calls), 0, "the plans' elevation read")
        self.assertEqual(rec.reads, 0, "dgcells read")
        np.testing.assert_array_equal(got, cold, "on the band, cells planned vs a fresh Grader")

    def test_points_asked_apart_or_together_agree(self):
        g = self.grader(ridge)
        la, lo, _e, _n = grid(np.arange(-150.0, 151.0, 50.0), np.arange(-60.0, 61.0, 20.0))
        whole = g.apply(la, lo, ridge(la, lo))
        one = np.array([g.apply(la[i:i + 1], lo[i:i + 1], ridge(la[i:i + 1], lo[i:i + 1]))[0] for i in range(len(la))])
        np.testing.assert_allclose(whole, one, atol=1e-9)


if __name__ == "__main__":
    unittest.main()
