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

    def test_points_asked_apart_or_together_agree(self):
        g = self.grader(ridge)
        la, lo, _e, _n = grid(np.arange(-150.0, 151.0, 50.0), np.arange(-60.0, 61.0, 20.0))
        whole = g.apply(la, lo, ridge(la, lo))
        one = np.array([g.apply(la[i:i + 1], lo[i:i + 1], ridge(la[i:i + 1], lo[i:i + 1]))[0] for i in range(len(la))])
        np.testing.assert_allclose(whole, one, atol=1e-9)


if __name__ == "__main__":
    unittest.main()
