"""BNE_ROADSYS (the road surface + bridge rewrite; server/roadsys.py, native/roadsys): off unless set; no key switch at off
or shadow (M1: changes nothing the player sees), a key switch at heights (M2: today's decks and grading take its
profiles); the kernels' products functions of their declared inputs only: the same bytes whatever the input order, the
copies or the lane-section duplicates in the read; tiles sharing a side make the same seam; a piece's key moves with an
input inside its read list and only then; a profile square is the same whichever order its map comes in, round-trips
its bytes, and two squares agree inside their shared band."""
import importlib
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import fast  # noqa: E402
import revisit  # noqa: E402

STYLE = ("white", "", 0.12, 0.15, 0.15, 0.2, (3.0, 9.0), (3.0, 9.0), (3.0, 9.0), False)


def seg(fid, pts, cls=4, lanes=2, oneway=0, kmh=50.0, cons=(), bridge=None, cell="14/0/0", code="US"):
    """One segment row: (id, cell, texts, nums, ints, points, connectors [(id, vertex)], ranges [(a, b, kind, v)])."""
    rng = [(bridge[0], bridge[1], 0.0, 0.0), (bridge[0], bridge[1], 2.0, 1.0)] if bridge else []
    return (fid, cell, (code, "secondary", "", "", ""), (7.0, 7.0, kmh, 3.5),
            (lanes, 0, cls, 0, oneway, lanes, -1, -1, 0), np.asarray(pts, np.float64), list(cons), rng)


def table(rows):
    ids, cells, texts, nums, ints, pts, off = [], [], [], [], [], [], [0]
    cs, ci, cv, rs, rr = [], [], [], [], []
    for g, (fid, cell, t, n, i, p, cons, rng) in enumerate(rows):
        ids.append(fid)
        cells.append(cell)
        texts.append(t)
        nums.append(n)
        ints.append(i)
        pts.append(p)
        off.append(off[-1] + len(p))
        for c, v in cons:
            cs.append(g)
            ci.append(c)
            cv.append(v)
        for x in rng:
            rs.append(g)
            rr.append(x)
    return fast._ef.RoadsysSegments(ids, cells, texts, np.asarray(nums, np.float64), np.asarray(ints, np.int64),
                                    np.concatenate(pts), np.asarray(off, np.int64), np.asarray(cs, np.int64), ci,
                                    np.asarray(cv, np.int64), np.asarray(rs, np.int64),
                                    np.asarray(rr, np.float64).reshape(-1, 4), STYLE)


def network():
    """A crossroads of two streets, a third street ending on one of them and a motorway on a bridge over a street."""
    return [
        seg("a", [[-400, 0], [0, 0]], cons=[("n0", 1)]),
        seg("b", [[0, 0], [400, 0]], cons=[("n0", 0), ("n1", 1)]),
        seg("c", [[0, -400], [0, 0]], cons=[("n0", 1)]),
        seg("d", [[0, 0], [0, 400]], cons=[("n0", 0)]),
        seg("e", [[400, 0], [400, 300]], cons=[("n1", 0)]),
        seg("m", [[-300, -600], [-300, 600]], cls=1, lanes=2, oneway=1, kmh=100.0, bridge=(0.45, 0.55)),
    ]


def ground(e, n):
    return 10.0 + 0.01 * np.asarray(e) + 0.02 * np.asarray(n)


QUAD = [(-128.0, -128.0), (128.0, -128.0), (128.0, 128.0), (-128.0, 128.0)]


def build(rows, quad=QUAD, tid=(0, 0)):
    fast._ef.roadsys_clear()
    text, data = fast._ef.roadsys_build(table(rows), quad, tid, 1, ground)
    import json
    return json.loads(text), bytes(data)


def bridge_network(dx=0.0):
    """A street crossing and a motorway on a bridge over one of the streets (frame metres, offset by dx)."""
    return [
        seg("a|0", [[-600 + dx, 0], [dx, 0]], cons=[("n0", 1)]),
        seg("b|0", [[dx, 0], [600 + dx, 0]], cons=[("n0", 0)]),
        seg("c|0", [[dx, -600], [dx, 0]], cons=[("n0", 1)]),
        seg("m|0", [[-300 + dx, -900], [-300 + dx, 900]], cls=1, lanes=2, oneway=1, kmh=100.0, bridge=(0.48, 0.52)),
    ]


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 602, "earthfast 602 (roadsys squares, M3) required")
class SquareTest(unittest.TestCase):
    def square(self, rows, sq=(-1, 0)):
        fast._ef.roadsys_clear()
        return fast._ef.roadsys_square(table(rows), sq, ground)

    def test_same_square_whatever_the_order(self):
        a = self.square(bridge_network())
        b = self.square(list(reversed(bridge_network())))
        self.assertEqual(a.info()[1], b.info()[1])
        self.assertEqual(bytes(a.to_bytes()), bytes(b.to_bytes()))

    def test_bytes_round_trip_and_are_checked(self):
        a = self.square(bridge_network())
        data = bytes(a.to_bytes())
        back = fast._ef.RoadsysSquare.from_bytes(data)
        self.assertEqual(bytes(back.to_bytes()), data)
        bad = bytearray(data)
        bad[len(bad) // 2] ^= 1
        with self.assertRaises(ValueError):
            fast._ef.RoadsysSquare.from_bytes(bytes(bad))

    def test_deck_heights_on_its_own_feature_only(self):
        a = self.square(bridge_network())
        pts = np.array([[-300.0, -20.0], [-300.0, 0.0], [-300.0, 20.0]])
        tans = np.array([[0.0, 1.0]] * 3)
        z = fast._ef.roadsys_blend([a], pts, tans, ["m"] * 3, True)
        self.assertTrue(np.isfinite(z).all())
        street = 10.0 + 0.01 * -300.0
        self.assertGreater(float(z[1]), street + 1.0, "the deck over the street")
        self.assertTrue(np.isnan(fast._ef.roadsys_blend([a], pts, tans, ["a"] * 3, True)).all(), "another feature: none")

    def test_neighbours_agree_in_their_band(self):
        rows = bridge_network(200.0)        # (the bridge 100 m west of the line between squares (-1, 0) and (0, 0))
        a, b = self.square(rows, (-1, 0)), self.square(rows, (0, 0))
        pts, tans = np.array([[-100.0, 0.0]]), np.array([[0.0, 1.0]])
        za = fast._ef.roadsys_blend([a], pts, tans, ["m"], True)[0]
        zb = fast._ef.roadsys_blend([b], pts, tans, ["m"], True)[0]
        self.assertLess(abs(za - zb), 0.01)
        self.assertLess(abs(fast._ef.roadsys_blend([a, b], pts, tans, ["m"], True)[0] - za), 0.01)

    def test_pins_are_ground_runs_of_the_component(self):
        pins = self.square(bridge_network()).pins()
        self.assertTrue(pins)
        for feat, pts, tans, w, share, half, hand, low in pins:
            self.assertEqual(len(pts), len(w))
            self.assertTrue(((w >= 0) & (w <= 1)).all())
            self.assertGreater(half, 1.0)
            self.assertEqual(len(hand), len(pts))
            self.assertTrue(((hand >= 0) & (hand <= 1) & (low >= 0) & (low <= 1)).all())

    def test_pins_own_the_ground_round_deck_ends_and_dig_under_decks(self):
        """(M3) hand: 1 at the motorway's deck ends, falling away from them; low: the street under the deck, round
        its crossing; the motorway's knots far from its deck hand nothing over."""
        pins = self.square(bridge_network()).pins()
        mw = [(pts, hand, w) for feat, pts, tans, w, share, half, hand, low in pins if feat == "m"]
        st = [(pts, low) for feat, pts, tans, w, share, half, hand, low in pins if feat in ("a", "b")]
        self.assertTrue(mw and st)
        ends = [-900 + 1800 * 0.48, -900 + 1800 * 0.52]
        for pts, hand, w in mw:
            d = np.min(np.abs(pts[:, 1][:, None] - np.array(ends)[None, :]), axis=1)
            self.assertTrue((hand[d < 1.0] > 0.99).all(), "full at the deck end")
            self.assertTrue((w[d < 1.0] > 0.99).all(), "never faded at the deck end")
            if (d > 250).any():
                self.assertTrue((hand[d > 250] < 0.01).all(), "the plans' own far away")
        near = [low[np.abs(pts[:, 0] + 300.0) < 2.0] for pts, low in st]
        self.assertTrue(any(len(v) and v.max() > 0.99 for v in near), "the street dug under the deck")

    def test_a_deck_depth_row_is_its_structures_depth(self):
        """(M3) a segment's depth row (kind 3): the drawn depth roadsys_deck_depth answers on its structure (the floors'
        and the deck builder's); none given: the full depth (2.2 m, roads.DECK_FULL_DEPTH)."""
        rows = bridge_network()
        a = self.square(rows)
        pts, tans = np.array([[-300.0, 0.0]]), np.array([[0.0, 1.0]])
        self.assertAlmostEqual(float(fast._ef.roadsys_deck_depth([a], pts, tans, ["m"])[0]), 2.2)
        fid, cell, t, n, i, p, cons, rng = rows[3]
        rows[3] = (fid, cell, t, n, i, p, cons, rng + [(0.0, 1.0, 3.0, 1.1)])
        b = self.square(rows)
        self.assertAlmostEqual(float(fast._ef.roadsys_deck_depth([b], pts, tans, ["m"])[0]), 1.1)
        self.assertTrue(np.isnan(fast._ef.roadsys_deck_depth([b], pts, tans, ["a"])[0]))
        # (a thinner deck clears the street with less height: never more)
        za = float(fast._ef.roadsys_blend([a], pts, tans, ["m"], True)[0])
        zb = float(fast._ef.roadsys_blend([b], pts, tans, ["m"], True)[0])
        self.assertLessEqual(zb, za + 1e-6)

    def test_end_lifts_raise_a_chain_onto_its_abutments_only_so_far(self):
        """(M3) roadsys_end_lifts: a free end under the plans' approach is lifted onto it (at most lift_max), never
        dropped; a joint takes the harmonic blend; the binding checks its shapes."""
        a = (np.array([[0.0, 0.0], [50.0, 0.0]]), np.array([10.0, 11.0]))
        b = (np.array([[50.0, 0.0], [100.0, 0.0]]), np.array([11.0, 10.0]))
        l = fast._ef.roadsys_end_lifts([a, b], [(10.6, float("nan")), (float("nan"), 9.0)], 1.0)
        self.assertAlmostEqual(float(l[0][0]), 0.6)
        self.assertAlmostEqual(float(l[1][1]), 0.0)
        self.assertAlmostEqual(float(l[0][1]), float(l[1][0]))
        l = fast._ef.roadsys_end_lifts([a, b], [(14.0, float("nan")), (float("nan"), 9.0)], 1.0)
        self.assertAlmostEqual(float(l[0][0]), 1.0)
        with self.assertRaises(ValueError):
            fast._ef.roadsys_end_lifts([a], [], 1.0)
        # dropped onto a lower approach, back on the profile by the part's hold (a floor it holds at 25 m)
        a3 = (np.array([[0.0, 0.0], [25.0, 0.0], [50.0, 0.0]]), np.array([10.0, 10.5, 11.0]))
        l = fast._ef.roadsys_end_lifts([a3], [(9.0, 11.0)], float("inf"), float("inf"), [[25.0]])
        self.assertAlmostEqual(float(l[0][0]), -1.0)
        self.assertAlmostEqual(float(l[0][1]), 0.0)
        self.assertAlmostEqual(float(l[0][2]), 0.0)

    @unittest.skipUnless(hasattr(fast._ef, "roadsys_couple_lifts"), "the compiled module predates it")
    def test_couple_lifts_brings_neighbouring_decks_together(self):
        """(BNE_ROADSYS 19, GitHub #514) roadsys_couple_lifts: the lower of two decks side by side rises to the other, a deck
        apart from them keeps its lift; the binding checks its shapes."""
        def deck(y, lift):
            x = np.arange(0.0, 201.0, 5.0)
            return np.ascontiguousarray(np.column_stack((x, np.full(len(x), y)))), np.full(len(x), 10.0), 4.0, \
                np.full(len(x), lift), []
        parts = [deck(0.0, 0.0), deck(8.2, 0.5), deck(40.0, 0.3)]
        low, high, apart = fast._ef.roadsys_couple_lifts(parts, [(False, False)] * 3)
        self.assertGreater(float(low.min()), 0.4)
        self.assertLess(float(np.abs(high - low).max()), 0.05)
        np.testing.assert_array_equal(apart, parts[2][3])
        with self.assertRaises(ValueError):
            fast._ef.roadsys_couple_lifts(parts, [])

    def test_floor_points_are_the_decks_over_other_roads(self):
        """(M3) roadsys_floor_points: the motorway's floor over the street, on its own feature."""
        a = self.square(bridge_network())
        got = fast._ef.roadsys_floor_points([a], [-400.0, -100.0, -200.0, 100.0])
        self.assertTrue(any(f == "m" and abs(x + 300.0) < 1.0 and abs(y) < 1.0 for x, y, f in got), got)
        self.assertFalse(any(f != "m" for _x, _y, f in got))

    def test_floor_grounds_are_the_roads_under_the_decks(self):
        """roadsys_floor_grounds: floor_points' floors, each with the ground street's points under the deck; the room
        _floor_gives reads there is what the plans dug it, 0 where they did not or have no ground."""
        import roadsys
        a = self.square(bridge_network())
        if not hasattr(fast._ef, "roadsys_floor_grounds"):
            self.skipTest("a kernel without roadsys_floor_grounds")
        box = [-400.0, -100.0, -200.0, 100.0]
        got = fast._ef.roadsys_floor_grounds([a], box)
        self.assertEqual([(x, y, f) for x, y, f, _l in got], fast._ef.roadsys_floor_points([a], box))
        low = [q for x, y, _f, l in got if abs(x + 300.0) < 1.0 for q in l]
        self.assertEqual(len(low), 3, got)
        self.assertTrue(all(abs(y) < 1.0 for _x, y, _z in low) and len({x for x, _y, _z in low}) == 3, low)
        _fid, frame = roadsys.region(40.0, -75.0)
        z = {x: h for x, _y, h in low}

        def gives(ground):
            class Store:
                @staticmethod
                def elev(la, lo):
                    e = frame.geodetic_to_enu(la, lo, 0.0)[0]
                    return np.array([ground(z[min(z, key=lambda k: abs(k - x))]) for x in np.asarray(e)])
            return [g for x, _y, _f, g in roadsys._floor_gives(Store, frame, [a], box) if abs(x + 300.0) < 1.0]
        for ground, want in ((lambda h: h - 8.0, 8.0), (lambda h: h + 1.0, 0.0), (lambda h: float("nan"), 0.0)):
            for g in gives(ground):
                self.assertAlmostEqual(g, want, places=6)

    def test_chain_heights_through_a_store(self):
        """roadsys.chain_heights on a store standing in for roads.BridgeProfiles: the deck at the squares' heights,
        in the store's frame; a deck of no structure: None (today's)."""
        import roadsys
        import geotiles
        import mapcells
        lat0, lon0 = 40.0, -75.0
        fid, frame = roadsys.region(lat0, lon0)
        rows = bridge_network()

        class Feats:          # (one cell holding every row: the segments are given in the region frame)
            pass

        cc = roadsys._Cells(cell_fn=lambda k: None)
        tab = None

        def fake_table(key):        # (every cell holds a copy of every row: the copies are one segment)
            return dict(tab, cell=str(key))
        home = mapcells.cell_of(lat0, lon0)
        cc.table = fake_table
        cc.entry = lambda key, snapshot=None: (None, fake_table(key))   # (roadsys.square reads (stamp, table))
        # rows -> a table in lon / lat (the module's own layout), every row in the home cell
        ids, texts, nums, ints, lls, cons, rng = [], [], [], [], [], [], []
        for fid_, _cell, t, n, i, p, c, r in rows:
            la, lo, _ = frame.enu_to_geodetic(p[:, 0], p[:, 1], 0.0)
            ids.append(fid_); texts.append(t); nums.append(n); ints.append(i)
            lls.append(np.column_stack((np.asarray(lo), np.asarray(la)))); cons.append(list(c)); rng.append(list(r))
        tab = dict(ids=ids, texts=texts, nums=nums, ints=ints, ll=lls, cons=cons, rng=rng, cell=str(home))
        roadsys._cells_of[roadsys._reads_of(fake_table)[0]] = (roadsys._reads_of(fake_table)[1], cc)
        store = type("S", (), {})()
        store.frame = geotiles.WorldFrame(lat0, lon0)
        store.cell_fn = fake_table
        store.elev = lambda la, lo: np.full(np.shape(la), 5.0)

        def g_ll(la, lo):
            e, n, _ = frame.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return ground(e, n)
        la, lo, _ = frame.enu_to_geodetic(np.array([-300.0, -300.0, -300.0]), np.array([-30.0, 0.0, 30.0]), 0.0)
        e, n, _ = store.frame.geodetic_to_enu(la, lo, 0.0)
        deck = np.column_stack((e, n))
        roadsys._squares.clear()
        got = roadsys.chain_heights(store, [("m", 0)], {("m", 0): (None, deck, np.zeros(3), None)}, g_ll)
        self.assertIsNotNone(got)
        z = got["deck_z"][("m", 0)]
        self.assertEqual(len(z), 3)
        self.assertTrue(np.isfinite(z).all())
        e2, n2, _ = store.frame.geodetic_to_enu(la, lo, 0.0)
        self.assertIsNone(roadsys.chain_heights(store, [("a", 0)], {("a", 0): (None, deck + [400.0, 400.0], np.zeros(3), None)}, g_ll))
        roadsys._cells_of.pop(id(fake_table), None)
        roadsys._squares.clear()


    def test_same_chain_heights_whatever_the_order_chains_are_solved(self):
        """(M5 round 6) Two bridge chains solved one order in a fresh process state, then the other: each chain's deck
        heights and depths the same bytes, its digest the same (its squares, end lifts and floors its own inputs'
        alone, whichever chain solved the squares they share first)."""
        import roadsys
        import geotiles
        import mapcells
        lat0, lon0 = 40.0, -75.0
        _fid, frame = roadsys.region(lat0, lon0)
        rows = bridge_network() + [
            seg("n|0", [[300, -900], [300, 900]], cls=1, lanes=2, oneway=1, kmh=100.0, bridge=(0.48, 0.52))]
        ids, texts, nums, ints, lls, cons, rng = [], [], [], [], [], [], []
        for fid_, _cell, t, n, i, p, c, r in rows:
            la, lo, _ = frame.enu_to_geodetic(p[:, 0], p[:, 1], 0.0)
            ids.append(fid_); texts.append(t); nums.append(n); ints.append(i)
            lls.append(np.column_stack((np.asarray(lo), np.asarray(la)))); cons.append(list(c)); rng.append(list(r))
        tab = dict(ids=ids, texts=texts, nums=nums, ints=ints, ll=lls, cons=cons, rng=rng,
                   cell=str(mapcells.cell_of(lat0, lon0)))

        def fake_table(key):
            return dict(tab, cell=str(key))
        cc = roadsys._Cells(cell_fn=lambda k: None)
        cc.table = fake_table
        cc.entry = lambda key, snapshot=None: (None, fake_table(key))   # (roadsys.square reads (stamp, table))
        store = type("S", (), {})()
        store.frame = geotiles.WorldFrame(lat0, lon0)
        store.cell_fn = fake_table

        def elev(la, lo):           # (the abutments' ground: sloping, so the end lifts take a part)
            e, n, _ = frame.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return ground(e, n) - 1.5
        store.elev = elev

        def g_ll(la, lo):
            e, n, _ = frame.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return ground(e, n)

        def deck(x):
            la, lo, _ = frame.enu_to_geodetic(np.full(5, x), np.linspace(-36.0, 36.0, 5), 0.0)
            e, n, _ = store.frame.geodetic_to_enu(la, lo, 0.0)
            return np.column_stack((e, n))
        chains = {"m": ([("m", 0)], {("m", 0): (None, deck(-300.0), np.zeros(5), None)}),
                  "n": ([("n", 0)], {("n", 0): (None, deck(300.0), np.zeros(5), None)})}

        def solve(order):
            roadsys._squares.clear()
            roadsys._short_sq.clear()
            roadsys._cells_of[roadsys._reads_of(fake_table)[0]] = (roadsys._reads_of(fake_table)[1], cc)
            out = {}
            for c in order:
                got = roadsys.chain_heights(store, chains[c][0], chains[c][1], g_ll)
                self.assertIsNotNone(got, c)
                out[c] = (b"".join(str(k).encode() + np.ascontiguousarray(v, np.float64).tobytes()
                                   for k, v in sorted(got["deck_z"].items(), key=str))
                          + repr(sorted(got["depth"].items(), key=str)).encode(), got["digest"])
            return out
        try:
            a, b = solve(["m", "n"]), solve(["n", "m"])
        finally:
            roadsys._cells_of.pop(id(fake_table), None)
            roadsys._squares.clear()
            roadsys._short_sq.clear()
        self.assertEqual(a, b)


class MissingLidarCellTest(unittest.TestCase):
    """GitHub #1584: a square whose bridge passes a cell without lidar takes the measured heights of the other cells
    (roadz.observed, partial), and is neither kept: its asker is faulted, and no memo or disk has it."""

    def setUp(self):
        import geodesy
        import mapcells
        import roadsys
        import roadz
        self.rs, self.rz = roadsys, roadz
        self.gone = mapcells.CellKey(14, 4779, 6206)
        lon0, lat0, _lon1, _lat1 = self.gone.bounds()
        self.fid, self.frame = roadsys.region(lat0 + 1e-4, lon0 + 1e-4)
        self.assertIsInstance(self.frame, geodesy.EnuFrame)
        x, y, _ = self.frame.geodetic_to_enu(lat0, lon0, 0.0)
        # (a motorway north over the cells' border, its bridge 360 m long, half of it in either cell)
        x, y = float(x) + 600.0, float(y)
        self.sq = (int(np.floor(x / 2000.0)), int(np.floor(y / 2000.0)))
        rows = [seg("m", [[x, y - 600.0], [x, y + 600.0]], cls=1, oneway=1, kmh=100.0, bridge=(0.35, 0.65)),
                seg("s", [[x - 300.0, y + 40.0], [x + 300.0, y + 40.0]])]
        ll = []
        for r in rows:
            la, lo, _ = self.frame.enu_to_geodetic(r[5][:, 0], r[5][:, 1], 0.0)
            ll.append(np.column_stack((np.asarray(lo), np.asarray(la))))
        tab = dict(ids=[r[0] for r in rows], texts=[r[2] for r in rows], nums=[r[3] for r in rows],
                   ints=[r[4] for r in rows], ll=ll, cons=[[] for _ in rows], rng=[r[7] for r in rows])
        self.cc = roadsys._Cells(cell_fn=lambda k: None)
        self.cc.entry = lambda key, snapshot=None: (None, dict(tab, cell=str(key)))
        yy = np.linspace(y - 180.0, y + 180.0, 91)
        la, lo, _ = self.frame.enu_to_geodetic(np.full(91, x), yy, 0.0)
        lines = roadz.Lines.build([(np.column_stack((np.asarray(lo), np.asarray(la))), np.full(91, 21.5), 1, "", "")])
        self.near = sorted({mapcells.cell_of(float(a), float(o)) for a, o in zip(np.asarray(la), np.asarray(lo))},
                           key=str)
        self.assertEqual(len(self.near), 2)
        self.assertIn(self.gone, self.near)
        self.kept = {}
        prov = self.prov = roadz.RoadZ(None, object(), type("Dem", (), {
            "sample": lambda s, a, o, z=None: np.full(len(np.atleast_1d(a)), 10.0)})())
        prov.enabled = True
        prov._rail_topped = lambda key, ln: None
        for k in self.near:                 # (both cells' lidar read, the run's answer for each given)
            prov._mem[("lidar", str(k))] = lines
            prov._off[("gapans", "lidar", str(k))] = []
        for p in (mock.patch.object(roadz, "PROVIDER", prov),
                  mock.patch.object(roadz, "sources_at", lambda la, lo, lidar=None: ["lidar"]),
                  mock.patch.object(roadsys, "DISK", (self.kept.get, self.kept.__setitem__))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.clear)
        self.clear()

    def clear(self):
        self.rs._squares.clear()
        self.rs._short_sq.clear()

    def solve(self):
        n0 = self.rs.STATS["obs_measured"]
        with revisit.scope() as reads:
            got = self.rs.square(self.fid, self.frame, self.sq, self.cc,
                                 lambda la, lo: np.full(len(np.atleast_1d(la)), 10.0))
        self.assertIsNotNone(got)
        self.assertGreater(self.rs.STATS["obs_measured"], n0, "the other cell's measured heights are taken")
        return got.to_bytes(), reads

    def missing(self):
        """A square solved now is short; once the cell's lidar is there it is solved again, and that one kept."""
        short, reads = self.solve()
        self.assertGreater(reads.lidar + reads.n, 0)
        self.assertFalse(reads.complete)
        self.assertFalse(reads.kept_until()[0], "what is made from it (a tile, a plan) is not kept")
        self.assertEqual((self.kept, dict(self.rs._squares)), ({}, {}))
        return short

    def there(self):
        self.clear()
        whole, reads = self.solve()
        self.assertTrue(reads.complete)
        self.assertEqual((len(self.kept), len(self.rs._squares)), (1, 1))
        return whole

    def test_kept_with_every_cell(self):
        self.there()

    def test_its_file_not_to_be_had(self):
        lines = self.prov._mem.pop(("lidar", str(self.gone)))
        for why in (OSError("offline"), self.rz._NoProduct(str(self.gone))):    # (the latter: left to the prefetch)
            with self.subTest(why=type(why).__name__), \
                    mock.patch.object(self.prov, "_lidar", side_effect=why):
                self.clear()
                short = self.missing()
        self.prov._mem[("lidar", str(self.gone))] = lines
        self.assertNotEqual(self.there(), short)

    def test_the_runs_decision_to_go_without_it(self):
        self.prov._off[("gapans", "lidar", str(self.gone))] = None
        short = self.missing()
        self.prov._off[("gapans", "lidar", str(self.gone))] = []
        self.assertNotEqual(self.there(), short)


class CellsShortTableTest(unittest.TestCase):
    def test_stand_in_layer_cannot_supply_the_final_table(self):
        import lanegraph
        import roadsys

        class Layer:
            def __init__(self, name):
                self.name = name

            def __len__(self):
                return 1

        stand_in = True
        def cell(key):
            if stand_in:
                revisit.fault(lidar=True)
            return Layer("stand-in" if stand_in else "real")

        cc = roadsys._Cells(cell_fn=cell)
        with mock.patch.object(lanegraph, "_cell_lane_segments", return_value=({}, None)), \
                mock.patch.object(roadsys, "_table", side_effect=lambda key, feats, rows: feats.name):
            with revisit.scope() as reads:
                self.assertEqual(cc.table("cell"), "stand-in")
            self.assertGreater(reads.lidar, 0)
            self.assertFalse(cc.rows)
            stand_in = False
            self.assertEqual(cc.table("cell"), "real")
            self.assertEqual(cc.table("cell"), roadsys._Cells(cell_fn=cell).table("cell"))

    def test_a_table_built_during_a_fault_faults_again_when_reused(self):
        """_Cells.table kept a table built short (a read failed meanwhile) for good: a square solved later in a clean
        scope was taken as complete (kept on disk). Now each use inside SHORT_TTL_S faults, then it is read again."""
        import roadsys
        import lanegraph
        feats = type("F", (), {"_road_revision": 3, "__len__": lambda self: 1})()
        calls = []
        short = [True]

        def lane_rows(key, cell_fn, memo):
            calls.append(1)
            if short[0]:
                revisit.fault(lidar=True)
            return {}, None

        cc = roadsys._Cells(cell_fn=lambda k: feats)
        with mock.patch.object(lanegraph, "_cell_lane_segments", lane_rows), \
                mock.patch.object(roadsys, "_table", lambda key, f, rows: ("tab", len(calls))):
            with revisit.scope() as b1:
                first = cc.table("k")
            self.assertFalse(b1.complete)
            with revisit.scope() as b2:
                again = cc.table("k")
            self.assertFalse(b2.complete)           # (failed before: the cached table hid the fault)
            self.assertEqual(again, first)
            self.assertEqual(len(calls), 1)
            short[0] = False
            with mock.patch.object(roadsys.time, "monotonic", return_value=time.monotonic() + roadsys.SHORT_TTL_S + 1):
                with revisit.scope() as b3:
                    fresh = cc.table("k")
            self.assertTrue(b3.complete)
            self.assertEqual(len(calls), 2)
            with revisit.scope() as b4:
                self.assertEqual(cc.table("k"), fresh)
            self.assertTrue(b4.complete)
            self.assertEqual(len(calls), 2)


def _areas(x=0.0, build=1):
    ring = np.array([[x, 0.0], [x + 10.0, 0.0], [x + 10.0, 10.0]])
    return fast._ef.RoadsysAreas(np.array([2], np.uint64), ["secondary"], np.zeros(1, np.int64), np.zeros(1, np.int64),
                                 np.zeros(1, np.int64), np.zeros(1, np.int64), np.array([0, 3], np.int64), ring, build)


class DeckSegmentsTest(unittest.TestCase):
    """roadsys._deck_segments: one RoadsysSegments (and its network) for the decks' reads over the same tables."""

    def setUp(self):
        import geodesy
        import lanegraph
        import roadsys
        self.rs = roadsys
        self.feats = {k: type("F", (), {"_road_revision": 1, "__len__": lambda self: 1})() for k in "ab"}
        self.short = False
        self.cc = roadsys._Cells(cell_fn=self.cell)
        self.frame = geodesy.EnuFrame(39.0, -84.0)
        self.made = []
        for patch in (mock.patch.object(lanegraph, "_cell_lane_segments", return_value=({}, None)),
                      mock.patch.object(roadsys, "_table", lambda key, f, rows: (key, f._road_revision)),
                      mock.patch.object(roadsys, "_segments", self.segments)):
            patch.start()
            self.addCleanup(patch.stop)

    def cell(self, key):
        if self.short:
            revisit.fault(lidar=True)
        return self.feats[key]

    def segments(self, tables, frame, style, areas=None, fit=False, row_ids=None):
        self.made.append(tables)
        return object()

    def get(self, keys="ab", frame=None, style=("s",), areas=None, fit=False):
        return self.rs._deck_segments(self.cc, list(keys), {}, frame or self.frame, style, areas, fit)

    def test_the_same_tables_share_one(self):
        tables, segs = self.get()
        self.assertEqual(tables, [("a", 1), ("b", 1)])
        again = self.get()
        self.assertEqual(again[0], tables)
        self.assertIs(again[1], segs)
        self.assertEqual(len(self.made), 1)

    def test_every_input_makes_its_own(self):
        import geodesy
        segs = [self.get()[1], self.get("a")[1], self.get(style=("t",))[1],
                self.get(frame=geodesy.EnuFrame(39.0, -84.5))[1], self.get(frame=geodesy.EnuFrame(39.0, -84.0, 5.0))[1],
                self.get(areas=_areas())[1], self.get(areas=_areas(), fit=True)[1], self.get(areas=_areas(1.0))[1]]
        self.assertEqual(len(self.made), len(segs))
        self.assertEqual(len({id(s) for s in segs}), len(segs))
        # (the areas by what they hold: read again they are another object)
        self.assertIs(self.get(areas=_areas())[1], segs[5])
        self.feats["b"]._road_revision = 2              # (lane tags joined after the first read)
        tables, fresh = self.get()
        self.assertEqual(tables[1], ("b", 2))
        self.assertIsNot(fresh, segs[0])

    def test_a_stand_in_layer_is_not_kept(self):
        self.short = True
        for n in (1, 2):
            with revisit.scope() as b:
                self.get()
            self.assertFalse(b.inputs_complete, "each use is faulted")
            self.assertEqual(len(self.made), n)
        self.assertFalse(self.cc.segs)
        self.short = False
        with revisit.scope() as b:
            self.get()
        self.assertTrue(b.inputs_complete)
        self.assertEqual(len(self.made), 3)

    def test_a_table_read_again_after_a_fault_is_another(self):
        """The rebuilt table has the short one's stamp: the short one's segments must not answer for it."""
        import lanegraph
        with mock.patch.object(lanegraph, "_cell_lane_segments",
                               side_effect=lambda *a: (revisit.fault(lidar=True), ({}, None))[1]):
            with revisit.scope() as b:
                short = self.get()[1]
            self.assertFalse(b.complete)
        with mock.patch.object(self.rs.time, "monotonic", return_value=time.monotonic() + self.rs.SHORT_TTL_S + 1):
            with revisit.scope() as b:
                fresh = self.get()[1]
            self.assertTrue(b.complete)
        self.assertIsNot(fresh, short)

    def test_the_oldest_unused_goes_first(self):
        first = self.get()[1]
        for i in range(self.rs.DECK_SEGS_KEPT):
            self.get(style=(i,))
            self.assertIs(self.get()[1], first)
        self.assertEqual(len(self.cc.segs), self.rs.DECK_SEGS_KEPT)
        n = len(self.made)
        self.get(style=(0,))
        self.assertEqual(len(self.made), n + 1)


class ChainEndsTest(unittest.TestCase):
    def test_an_end_on_another_deck_of_the_chain_is_no_abutment(self):
        """(M5) roadsys._ends_on_decks: a viaduct's two parts 1.8 m apart (past endmatch's JOIN_M): each end's
        approach point lies on the other part, so neither is lifted or dropped to the ground under it; a real
        abutment's point (past the chain's outer end) is on no deck; a part never covers its own end."""
        import roadsys
        a = np.array([[0.0, 0.0], [50.0, 0.0]])
        b = np.array([[51.8, 0.0], [120.0, 0.0]])
        spec = type("Spec", (), {"width": 8.3})()
        decks = [("a", a, roadsys._half_width((spec, a))), ("b", b, roadsys._half_width((spec, b)))]
        pts = np.array([[-0.5, 0.0], [50.5, 0.0], [51.3, 0.0], [120.5, 0.0]])
        got = roadsys._ends_on_decks(pts, ["a", "a", "b", "b"], decks)
        self.assertEqual(got.tolist(), [False, True, True, False])
        self.assertEqual(roadsys._half_width((None, a)), roadsys.DECK_HALF_MIN_M)


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 689, "earthfast 689 (roadsys keep_ends) required")
class EndGroundTest(unittest.TestCase):
    def test_a_free_ends_abutment_ground_is_the_plans_undug(self):
        """(688/689, tq240) chain_heights brings a free deck end onto the plans' ground just past it, undug: 687 took
        off it the dig a floor's lower road gets there (the motorway m passes under the road u's deck 24 m past its own
        deck's north end, so a low reaches the end's approach point), and a partial dig brought whole decks 0.4-0.6 m
        down onto the lanes of the decks under them (seal). The ends handed to roadsys_end_lifts are the plans' ground
        (store.elev, 30 m: over the deck end, where the dig would have lowered it)."""
        from unittest import mock
        import roadsys
        import geotiles
        import mapcells
        lat0, lon0 = 40.0, -75.0
        fid, frame = roadsys.region(lat0, lon0)
        rows = bridge_network() + [seg("u|0", [[-600, 60], [0, 60]], cls=3, bridge=(0.4, 0.6))]
        # (a low reaches the deck end's approach point: m is the lower road of u's floor there)
        fast._ef.roadsys_clear()
        sq = fast._ef.roadsys_square(table(rows), (-1, 0), ground)
        reach = [float(l[7][i]) for l in sq.pins() if l[0] == "m" for i in range(len(l[1]))
                 if abs(l[1][i][0] + 300.0) < 1.0 and 36.0 < l[1][i][1] < 40.0]
        self.assertTrue(reach and max(reach) > 0.05, reach)
        cc = roadsys._Cells(cell_fn=lambda k: None)
        tab = None

        def fake_table(key):
            return dict(tab, cell=str(key))
        home = mapcells.cell_of(lat0, lon0)
        cc.table = fake_table
        cc.entry = lambda key, snapshot=None: (None, fake_table(key))   # (roadsys.square reads (stamp, table))
        ids, texts, nums, ints, lls, cons, rng = [], [], [], [], [], [], []
        for fid_, _cell, t, n, i, p, c, r in rows:
            la, lo, _ = frame.enu_to_geodetic(p[:, 0], p[:, 1], 0.0)
            ids.append(fid_); texts.append(t); nums.append(n); ints.append(i)
            lls.append(np.column_stack((np.asarray(lo), np.asarray(la)))); cons.append(list(c)); rng.append(list(r))
        tab = dict(ids=ids, texts=texts, nums=nums, ints=ints, ll=lls, cons=cons, rng=rng, cell=str(home))
        roadsys._cells_of[roadsys._reads_of(fake_table)[0]] = (roadsys._reads_of(fake_table)[1], cc)
        self.addCleanup(roadsys._cells_of.pop, id(fake_table), None)
        self.addCleanup(roadsys._squares.clear)
        store = type("S", (), {})()
        store.frame = geotiles.WorldFrame(lat0, lon0)
        store.cell_fn = fake_table
        store.elev = lambda la, lo: np.full(np.shape(la), 30.0)

        def g_ll(la, lo):
            e, n, _ = frame.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return ground(e, n)
        ys = np.linspace(-36.0, 36.0, 7)
        la, lo, _ = frame.enu_to_geodetic(np.full(7, -300.0), ys, 0.0)
        e, n, _ = store.frame.geodetic_to_enu(la, lo, 0.0)
        deck = np.column_stack((e, n))
        seen = []
        real = fast._ef.roadsys_end_lifts

        def spy(plist, ends, *a, **kw):
            seen.append(list(ends))
            return real(plist, ends, *a, **kw)
        roadsys._squares.clear()
        with mock.patch.object(fast._ef, "roadsys_end_lifts", spy):
            got = roadsys.chain_heights(store, [("m", 0)], {("m", 0): (None, deck, np.zeros(7), None)}, g_ll)
        self.assertIsNotNone(got)
        self.assertEqual(len(seen), 1)
        z = got["deck_z"][("m", 0)]
        self.assertLess(float(z[-1]), 30.0 - 1.0, "the deck end under the plans' ground: a dig would lower it")
        self.assertEqual(len(seen[0]), 1)
        for gu, (a, b) in zip(seen[0][0], ((deck[0], deck[1]), (deck[-1], deck[-2]))):
            d = a - b
            pt = a + d / np.hypot(d[0], d[1]) * roadsys.END_PAST_M
            pla, plo, _ = store.frame.enu_to_geodetic(np.array([pt[0]]), np.array([pt[1]]), 0.0)
            want = float(np.asarray(store.frame.geodetic_to_enu(pla, plo, np.array([30.0]))[2])[0])
            self.assertAlmostEqual(gu, want, places=9)
        # approaches raised to the profile (a bridge newer than its survey): the end is there already, no ground of its
        # own, except where the plans have the approach higher than that: the deck comes up to it (GitHub #1717, a deck
        # 5 m under both its roads)
        with mock.patch.object(fast._ef, "roadsys_end_lifts", spy), \
                mock.patch.object(roadsys, "_filled_ends", lambda *_a, **_k: np.ones(2, bool)):
            for ground_z, own in ((30.0, False), (1.0, True)):
                store.elev = lambda la, lo, z=ground_z: np.full(np.shape(la), z)
                seen.clear()
                self.assertIsNotNone(roadsys.chain_heights(store, [("m", 0)], {("m", 0): (None, deck, np.zeros(7), None)},
                                                           g_ll))
                self.assertEqual([bool(np.isnan(g)) for g in seen[0][0]], [own, own], ground_z)
            # raised part of the way: the deck's end comes to where that ground stands, none of it left under the end nor
            # standing over it (counted as wholly raised from half way on, 0.3 m was: the review of PR 2161)
            store.elev = lambda la, lo: np.full(np.shape(la), 1.0)
            bare = None
            for share in (0.0, 0.3, 0.6):
                ends = []

                def part_way(sqs, fast, ep_ll, frame, parts, sf, w=share):
                    ends.extend((float(parts[0][1][0]), float(parts[0][1][-1])))
                    return np.full(2, w)
                seen.clear()
                with mock.patch.object(roadsys, "_filled_ends", part_way):
                    self.assertIsNotNone(roadsys.chain_heights(store, [("m", 0)],
                                                               {("m", 0): (None, deck, np.zeros(7), None)}, g_ll))
                bare = bare or list(seen[0][0])         # (the plans' own ground)
                for gu, g0, z_end in zip(seen[0][0], bare, ends):
                    self.assertGreater(z_end - g0, 0.5)
                    self.assertAlmostEqual(gu, g0 + share * (z_end - g0), places=6)


class KeptEndsTest(unittest.TestCase):
    """(M5 round 8, surface 12) A short chain keeps its profile's deck end where the plans' ground past it lies in a
    hollow, and its approach is ramped to it: the kept end's approach read along its own map feature to the first
    junction (approach_run), the decision (kept_ends: a 32 m trunk deck, its north end's ground 2 m under its profile
    end, 60 m of approach free: kept, a 33.3 m ramp; the same with a junction 40 m on: not), and pins_near's ramp from
    the deck end's height at its read point back to the plans' own at the ramp's length (ramp_dz)."""

    def test_decision_and_ramp(self):
        import roadsys
        fast.require(roadsys.KEPT_KERNEL, "test")
        part = (np.array([[0.0, 0.0], [0.0, -32.0]]), np.array([70.0, 69.7]))
        prm = (roadsys.KEEP_SHORT_M, roadsys.KEEP_DZ_M, roadsys.RAMP_MIN_M, roadsys.RAMP_CLEAR_M, roadsys.RAMP_RIDE_A)
        trunk = type("Spec", (), {"cls": "trunk", "link": False, "width": 10.0})()
        g, v = roadsys._class_grade(trunk), roadsys._class_speed(trunk)
        self.assertEqual(g, 0.06)
        # (130 m free: the curve's limit at 60 mph, v sqrt(6 x 2 / a) = 54 m, over the grade's 33 m)
        got = fast._ef.roadsys_kept_ends([part], [(68.0, 69.9)], [(130.0, 130.0)], [g], [v], prm)
        self.assertAlmostEqual(got[0][0], v * (12.0 / roadsys.RAMP_RIDE_A) ** 0.5)
        self.assertEqual(got[0][1], 0.0, "wholly kept")
        self.assertTrue(np.isnan(got[0][2]), "0.2 m off: lifted as before")
        got = fast._ef.roadsys_kept_ends([part], [(68.0, 69.9)], [(60.0, 60.0)], [g], [v], prm)
        self.assertTrue(np.isnan(got[0][0]), "a junction 60 m on: 40 m of ramp take only part of it: not kept")
        got = fast._ef.roadsys_kept_ends([part], [(68.0, 69.9)], [(35.0, 60.0)], [g], [v], prm)
        self.assertTrue(np.isnan(got[0][0]), "no room before the junction")
        dz = np.asarray(fast._ef.roadsys_ramp_dz(np.array([0.0, 10.0, 33.3, 40.0]), 2.0, 33.3))
        self.assertEqual(dz[0], 2.0)
        self.assertTrue(0.0 < dz[1] < 2.0 and dz[2] == 0.0 and dz[3] == 0.0, dz)

    def test_approach_run_stops_at_the_first_junction(self):
        import roadsys
        fast.require(roadsys.KEPT_KERNEL, "test")
        # the deck's feature goes on north from y = 0 to y = 100; another road joins it at y = 70
        lines = [(np.array([[0.0, 0.0], [0.0, 100.0]]), [(0.0, 1), (70.0, 2), (100.0, 3)], [0.0]),
                 (np.array([[0.0, 70.0], [60.0, 70.0]]), [(0.0, 2)], [])]
        run, pts = fast._ef.roadsys_approach_run(lines, 0, 0.5, True, 170.0)
        self.assertAlmostEqual(run, 69.5)
        self.assertAlmostEqual(float(pts[-1][1]), 70.0)

    def test_ramp_pins_come_whole_from_the_kept_ends(self):
        import roadsys
        fast.require(roadsys.KEPT_KERNEL, "test")
        ll = np.column_stack((np.linspace(54.0, 54.0003, 18), np.full(18, 12.6)))
        arc = np.linspace(0.0, 33.36, 18)
        entry = (ll, arc, 2.0, 33.3, 5.0)
        with mock.patch.object(roadsys, "_kept_near", lambda g0, h0, g1, h1, cell_fn: [entry]):
            pins = roadsys._ramp_pins(53.9999, 12.5999, 54.0001, 12.6001, None, lambda la, lo: np.full(len(la), 68.0))
        self.assertEqual(len(pins), 1)
        pla, plo, dz, t, half, w, share = pins[0]
        self.assertEqual(len(pla), 18)
        self.assertEqual(float(dz[0]), 2.0)
        self.assertEqual(float(dz[-1]), 0.0)
        self.assertEqual(float(t[0]), 68.0)
        self.assertEqual(half, 5.0)
        self.assertGreaterEqual(revisit.ROADSYS_SURFACE_VERSION, 12)


class DeckTopsKeptTest(unittest.TestCase):
    """roadsys.deck_tops_kept: a bridge end's deck tops made once for every job that seats it."""

    def setUp(self):
        import roadsys
        self.rs = roadsys
        old = roadsys.GROUND_STATE
        roadsys.clear_memory()
        self.addCleanup(roadsys.set_ground_state, old)
        self.layers = {k: self.layer(k) for k in ("a", "b")}
        self.made = 0
        self.status = "ok"
        self.short = False

    @staticmethod
    def layer(key, version="v1", revision=0):
        f = type("F", (), {})()
        f._bnge_cell = (key, "roads", version)
        f._road_revision = revision
        return f

    def make(self, layers):
        self.made += 1
        for k in ("a", "b"):
            self.rs._road_layer(self.layers.get, k, layers)
        if self.short:
            revisit.fault(lidar=True)
        return (self.status, np.full((3, 3), float(self.made)), np.array([[0, 1, 2]]), "chains")

    def get(self, key=(1, 2)):
        with revisit.scope() as b:
            out = self.rs.deck_tops_kept(key, self.layers.get, self.make)
        return out, b

    def test_the_same_end_is_made_once(self):
        first, _ = self.get()
        again, b = self.get()
        self.assertIs(again, first)
        self.assertTrue(b.complete)
        self.assertEqual(self.made, 1)
        with self.assertRaises(ValueError):
            again[1][0, 0] = 5.0            # (one job cannot change another's)
        self.get((1, 3))
        self.assertEqual(self.made, 2)

    def test_a_changed_map_layer_makes_it_again(self):
        self.get()
        for n, changed in enumerate((self.layer("b", "v2"), self.layer("b", "v2", 1)), 2):
            self.layers["b"] = changed
            self.get()
            self.assertEqual(self.made, n)
            self.get()
            self.assertEqual(self.made, n)
        self.layers["b"] = self.layer("b", "v2", 1)     # (decoded again: the same layer)
        self.get()
        self.assertEqual(self.made, 3)

    def test_a_layer_gone_short_is_not_answered_for(self):
        self.get()
        good = self.layers.pop("b")
        _, b = self.get()
        self.assertEqual(self.made, 2)
        self.assertFalse(b.complete)
        self.layers["b"] = good
        _, b = self.get()
        self.assertTrue(b.complete)

    def test_a_short_read_is_not_kept(self):
        self.short = True
        for n in (1, 2):
            _, b = self.get()
            self.assertEqual(self.made, n)
            self.assertFalse(b.complete)
        self.short = False
        self.status = "short"
        self.get()
        self.get()
        self.assertEqual(self.made, 4)
        self.assertFalse(self.rs._tops_memo)

    def test_a_layer_without_its_version_is_not_kept(self):
        del self.layers["a"]._bnge_cell
        self.get()
        self.get()
        self.assertEqual(self.made, 2)

    def test_another_ground_state_makes_it_again(self):
        self.get()
        self.rs.set_ground_state(("lids",))
        self.get()
        self.assertEqual(self.made, 2)
        self.assertTrue(all(k[-1] == ("lids",) for k in self.rs._tops_memo))

    def test_only_so_many_are_kept(self):
        for i in range(self.rs.TOPS_KEPT + 5):
            self.get((i,))
        self.assertEqual(len(self.rs._tops_memo), self.rs.TOPS_KEPT)


class EmbankTest(unittest.TestCase):
    """(M5 round 8, surface 14) A road's embankment in the surface model's ground (embankfield, earthfast embank_lift /
    embank_along): the ground filter's cut given back where it is the road's own (0bff: filtered 68.4, raw 76.6 at
    the road, 75.0 / 73.2 at 35 m beside: 8.2 m); nothing in a trough, beside a building, over lidar, for a cut deeper
    than EMBANK_MAX_M; laid over the plans' ground within a road's half width and its taper only; and nothing at all
    unless BNE_ROADSYS_EMBANK=on with BNE_ROADSYS=surface."""

    def test_lift(self):
        import embankfield as ef_
        fast.require(ef_.EMBANK_KERNEL, "test")
        prm = (ef_.EMBANK_MATCH_M, ef_.EMBANK_CUT_MIN, ef_.EMBANK_CREST_MIN, ef_.EMBANK_CREST_FULL, ef_.EMBANK_MAX_M)
        a = lambda *v: np.array(v, np.float64)      # noqa: E731
        got = np.asarray(fast._ef.embank_lift(a(68.4, 68.4, 68.4, 71.0, 99.0), a(68.4, 68.4, 68.4, 68.4, 99.0),
                                              a(76.6, 70.0, 76.6, 76.6, 125.0), a(75.0, 75.0, 75.0, 75.0, 123.0),
                                              a(73.2, 73.2, 73.2, 73.2, 123.5), np.array([0, 0, 1, 0, 0], bool), prm))
        self.assertAlmostEqual(got[0], 8.2)
        self.assertEqual(got[1:].tolist(), [0.0, 0.0, 0.0, 0.0], "trough, building, lidar, a 26 m cut")

    def test_field_near_the_road_only(self):
        import embankfield as ef_
        import mapcells
        fast.require(ef_.EMBANK_KERNEL, "test")
        fld = ef_.Field(None, None, None)
        line = (np.full(11, 54.0), np.linspace(12.6, 12.601, 11), np.full(11, 6.0), 5.0)
        with mock.patch.object(ef_.Field, "_lines", lambda self, key: [line] if str(key) == str(mapcells.cell_of(54.0, 12.6005)) else []):
            # (on the line, 10 m off (within the half width + taper), 40 m off)
            la = np.array([54.0, 54.0 + 10.0 / 111320.0, 54.0 + 40.0 / 111320.0])
            got = fld.apply(la, np.full(3, 12.6005), np.full(3, 70.0))
        self.assertAlmostEqual(float(got[0]), 76.0, places=3)
        self.assertTrue(70.0 < float(got[1]) < 76.0, got)
        self.assertEqual(float(got[2]), 70.0, "away from the road: the ground as it was")

    def test_off_by_default(self):
        import embankfield as ef_
        import roadsys
        state = type("S", (), {"md": object(), "dem": type("D", (), {"sample_raw12": None})(), "widths": None})()
        with mock.patch.object(ef_, "ON", False):
            self.assertIsNone(ef_.of(state))
        with mock.patch.object(ef_, "ON", True), mock.patch.object(roadsys, "SURFACE", False):
            self.assertIsNone(ef_.of(state))
        self.assertGreaterEqual(revisit.ROADSYS_SURFACE_VERSION, 14)


class StructureDepthTest(unittest.TestCase):
    def test_some_bridges_are_thicker_than_others(self):
        """(M5) roadsys.structure_depth: a through truss's floor system whatever its span, a deck truss a tenth of its
        span or so, girders span / 22 within 0.6-4.0 m (a short slab thin, a long flyover deep)."""
        import bridgetypes as bt
        import roadsys
        self.assertEqual(roadsys.structure_depth(120.0, bt.NBI_THROUGH_TRUSS), roadsys.DEPTH_FLOOR_SYSTEM_M)
        self.assertAlmostEqual(roadsys.structure_depth(60.0, bt.NBI_DECK_TRUSS), 5.0)
        self.assertAlmostEqual(roadsys.structure_depth(8.0), 0.6)
        self.assertAlmostEqual(roadsys.structure_depth(44.0), 2.0)
        self.assertAlmostEqual(roadsys.structure_depth(200.0, bt.PLAIN), 4.0)
        self.assertLess(roadsys.structure_depth(15.0), roadsys.structure_depth(60.0))

    def test_railway_clearance_by_line_and_country(self):
        """(M5) roadsys.rail_clearance: a catenary's by country, a loading gauge's otherwise, light rail and metro
        their own; trams and lines not built hold no floor (RAIL_CLASSES)."""
        import roadsys
        self.assertEqual(roadsys.rail_clearance("US", "standard_gauge", False), 7.0)
        self.assertEqual(roadsys.rail_clearance("DE", "standard_gauge", True), 5.7)
        self.assertEqual(roadsys.rail_clearance("DE", "standard_gauge", False), 5.0)
        self.assertEqual(roadsys.rail_clearance("gb", "standard_gauge", False), 4.8)
        self.assertEqual(roadsys.rail_clearance("XX", "standard_gauge", True), 6.0)
        self.assertEqual(roadsys.rail_clearance("US", "light_rail", True), 5.0)
        self.assertNotIn("tram", roadsys.RAIL_CLASSES)
        self.assertNotIn("unknown", roadsys.RAIL_CLASSES)


def _pool_way(lon0, lat0, legs):
    """A lon / lat way from (lon0, lat0): legs [(bearing deg, length m)] stepped on a sphere's local scale."""
    pts = [(lon0, lat0)]
    for brg, m in legs:
        lon, lat = pts[-1]
        b = np.radians(brg)
        pts.append((lon + m * np.sin(b) / (111320.0 * np.cos(np.radians(lat))), lat + m * np.cos(b) / 110574.0))
    return np.asarray(pts, np.float64)


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 695, "earthfast 695 (pool_stations) required")
class PoolMetricTest(unittest.TestCase):
    """(695, tq259, Codex r259-roadfix #1) ONE CUT METRIC: a mapped range's fraction (bridge, tunnel; level and maxh
    ranges ride the same remap) lands where the pool cuts it (roads.sub_polyline: lon scaled by the cos of the mean
    lat), for every roadsys reader: RoadsysSegments(ll=)'s ranges (the square's ends: net.rs seg_ranges, cut_nodes,
    on_structure, tpts) and earthfast.pool_stations (_run_lines' stops); the pool part's end and the square's are one
    point. Brute force over random ways (corners to 170 degrees, segments to 600 m, lat -70..70)."""

    def _segs(self, ll, xy, rngs, with_ll=True):
        n = len(rngs)
        kw = {"ll": np.ascontiguousarray(ll)} if with_ll else {}
        return fast._ef.RoadsysSegments(
            ["w|0"], ["14/0/0"], [("US", "secondary", "", "", "")], np.asarray([(7.0, 7.0, 50.0, 3.5)], np.float64),
            np.asarray([(2, 0, 4, 0, 0, 2, -1, -1, 0)], np.int64), np.ascontiguousarray(xy), np.asarray([0, len(xy)], np.int64),
            np.zeros(0, np.int64), [], np.zeros(0, np.int64), np.zeros(n, np.int64),
            np.asarray(rngs, np.float64).reshape(-1, 4), STYLE, **kw)

    @staticmethod
    def _frame(ll):
        import geotiles
        fr = geotiles.WorldFrame(float(ll[0, 1]), float(ll[0, 0]))
        e, n, _u = fr.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.0)
        return fr, np.ascontiguousarray(np.column_stack((e, n)), np.float64)

    @staticmethod
    def _at(xy, x):
        """The point station x m along xy (geom::Line's arc: its segments' lengths summed in order) and the length."""
        d = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
        k = int(min(max(np.searchsorted(d, x, side="right") - 1, 0), len(xy) - 2))
        u = (x - d[k]) / (d[k + 1] - d[k]) if d[k + 1] > d[k] else 0.0
        return xy[k] + u * (xy[k + 1] - xy[k]), float(d[-1])

    @staticmethod
    def _pool_pt(fr, ll, f):
        import roads
        part = np.asarray(roads.sub_polyline(np.ascontiguousarray(ll), f, 1.0) if f < 1.0 else
                          roads.sub_polyline(np.ascontiguousarray(ll), 0.0, 1.0)[-1:], np.float64)
        e, n, _u = fr.geodetic_to_enu(part[:1, 1], part[:1, 0], 0.0)
        return np.array([float(e[0]), float(n[0])])

    def _worst(self, ll, fracs, with_ll=True):
        """The farthest (m) any range end the kernel reads lies from the pool's cut point of the same fraction."""
        fr, xy = self._frame(ll)
        # (alternate bridges and tunnels; ranges() gives the bridges first, then the tunnels, each in the given order)
        rngs = [(a, b, float(j % 2), 0.0) for j, (a, b) in enumerate(fracs)]
        order = [j for kd in (0, 1) for j in range(len(fracs)) if j % 2 == kd]
        got = self._segs(ll, xy, rngs, with_ll).ranges()
        self.assertEqual([g[1] for g in got], [j % 2 for j in order])
        st = fast._ef.pool_stations(np.ascontiguousarray(ll), xy, [f for ab in fracs for f in ab])
        worst = 0.0
        for j, (fid, _kd, a, b) in zip(order, got):
            self.assertEqual(fid, "w|0")
            for f_map, f_seg, x in ((fracs[j][0], a, st[2 * j]), (fracs[j][1], b, st[2 * j + 1])):
                L = self._at(xy, 0.0)[1]
                q, _L = self._at(xy, f_seg * L)
                worst = max(worst, float(np.hypot(*(q - self._pool_pt(fr, ll, f_map)))))
                if with_ll:
                    self.assertAlmostEqual(f_seg * L, x, delta=1e-6)        # (_run_lines' stops: the same station)
        return worst

    def test_codex_fixture_east_then_north_at_the_equator(self):
        """Codex r259-roadfix #1: 0.01 deg east then 0.01 deg north at the equator, a range ending at 0.4: the pool cuts
        it 890.56 m along, the projected line's own fraction (694) 887.58 m; with ll= the square's end is the pool's."""
        ll = np.asarray([(0.0, 0.0), (0.01, 0.0), (0.01, 0.01)], np.float64)
        fr, _xy = self._frame(ll)
        self.assertAlmostEqual(float(self._pool_pt(fr, ll, 0.4)[0]), 890.56, delta=0.05)
        self.assertGreater(self._worst(ll, [(0.1, 0.4), (0.4, 0.7)], with_ll=False), 1.0)   # (the 694 reading)
        self.assertLess(self._worst(ll, [(0.1, 0.4), (0.4, 0.7)]), 0.05)

    def test_every_range_end_is_the_pools_point(self):
        rng = np.random.default_rng(259)
        worst = 0.0
        for _ in range(300):
            k = int(rng.integers(1, 7))
            brg = float(rng.uniform(0, 360))
            legs = []
            for _j in range(k):
                legs.append((brg, float(rng.uniform(0.5, 30.0) if rng.random() < 0.3 else rng.uniform(5.0, 600.0))))
                brg += float(rng.uniform(-170, 170) if rng.random() < 0.5 else rng.uniform(-10, 10))
            ll = _pool_way(float(rng.uniform(-170, 170)), float(rng.uniform(-70, 70)), legs)
            # (random fractions, the way's ends, and its vertices' own pool fractions: a range ending on a corner)
            arc = np.r_[0.0, np.cumsum(np.hypot(np.diff(ll[:, 0]) * np.cos(np.radians(np.mean(ll[:, 1]))), np.diff(ll[:, 1])))]
            cand = sorted(set([0.0, 1.0] + [float(x) for x in rng.uniform(0, 1, 4)] + [float(x / arc[-1]) for x in arc[1:-1]]))
            fracs = []
            for _j in range(3):
                a, b = sorted(rng.choice(cand, 2, replace=False))
                fracs.append((float(a), float(b)))
            worst = max(worst, self._worst(ll, fracs))
        self.assertLess(worst, 0.05)

    def test_run_lines_puts_a_connector_at_its_vertex(self):
        """(Codex r259c-roadfix #3) _run_lines' connectors lie at the vertex the lane graph picks (connector_vertices),
        at that vertex's arc on the line: Codex's equator two-leg way, a connector at fraction 0.5 (the corner): start
        * L was about 3.7 m before the vertex, where the remapped stops are measured on the line itself."""
        import mapcells
        import roadsys
        ll = np.asarray([(0.0, 0.0), (0.01, 0.0), (0.01, 0.01)], np.float64)
        fr, xy = self._frame(ll)

        class Table:
            start, value = np.asarray([0.5, 0.0]), np.asarray(["c1", "c0"])
            rows = staticmethod(lambda i: np.asarray([0, 1]))

        class Feats:
            ids, part_off, rules = ["w"], np.asarray([0, 1]), {"connectors": Table}
            __len__ = lambda self: 1
            parts = staticmethod(lambda i: [[ll]])
        feats = Feats()
        feats.__dict__["_tag_ranges"] = [[(0.1, 0.4, 1)]]
        home = mapcells.cell_of(0.0, 0.0)
        roadsys._run_memo.clear()
        lines, index = roadsys._run_lines(lambda k: feats if str(k) == str(home) else [], home, fr)
        roadsys._run_memo.clear()
        _xy, nodes, stops = lines[index[roadsys.feature("w")]]
        arc = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
        self.assertEqual([round(a, 6) for a, _id in nodes], [0.0, round(float(arc[1]), 6)])
        self.assertGreater(abs(0.5 * arc[-1] - arc[1]), 3.0, "start * L is metres off the vertex here")
        self.assertEqual(len(stops), 2)
        self.assertAlmostEqual(stops[1], 890.56, delta=0.05)

    def test_long_leg_bend_is_the_stated_bound(self):
        """(Codex r259c-roadfix #3) A two-vertex east-west leg of 0.2 degrees at 60 degrees latitude: the pool's cut
        (the interpolated lon/lat, projected) and the remapped station's point on the projected chord agree ALONG the
        line and part ACROSS it by L^2 tan(lat) / 8R (subpoly::pool_station's note): 4.2 m at the middle, Codex's
        4.22 m. Under 1 m on any single segment shorter than sqrt(8R / tan(lat)). (tq259 round 14: the 1 m was
        tunnelrec.OWN_M, a record mouth's ownership reach; tunnelrec is gone with the record-built tunnels, the bound
        itself is still the pool metric's stated one (bridges, levels and the legacy tunnel ranges read the remap), so
        it stays as a literal.)"""
        OWN_M = 1.0
        R = 6371000.0
        for lat, dlon in ((60.0, 0.2), (60.0, 0.05), (30.0, 0.2), (-60.0, 0.2)):
            ll = np.asarray([(10.0, lat), (10.0 + dlon, lat)], np.float64)
            fr, xy = self._frame(ll)
            L = self._at(xy, 0.0)[1]
            bound = L * L * np.tan(np.radians(abs(lat))) / (8.0 * R)
            worst = along = 0.0
            for f in (0.1, 0.25, 0.5, 0.75, 0.9):
                st = float(fast._ef.pool_stations(np.ascontiguousarray(ll), xy, [f])[0])
                q, _L = self._at(xy, st)
                d = self._pool_pt(fr, ll, f) - q
                t = (xy[1] - xy[0]) / L
                along = max(along, abs(float(d @ t)))
                worst = max(worst, abs(float(d[0] * t[1] - d[1] * t[0])))
            self.assertLess(along, 0.02, "the station is right along the line (3 mm on 11 km at 60, 1.1 cm on 19 km at 30)")
            self.assertLess(worst, bound * 1.02)
            self.assertGreater(worst, bound * 0.95, "reached at the middle")
            self.assertEqual(worst > OWN_M, L > np.sqrt(8.0 * R / np.tan(np.radians(abs(lat)))))
        ll = np.asarray([(10.0, 60.0), (10.2, 60.0)], np.float64)
        fr, xy = self._frame(ll)
        q, _L = self._at(xy, float(fast._ef.pool_stations(np.ascontiguousarray(ll), xy, [0.5])[0]))
        self.assertAlmostEqual(float(np.hypot(*(self._pool_pt(fr, ll, 0.5) - q))), 4.22, delta=0.1)

    def test_pool_stations_edge_cases(self):
        """A ring of no length keeps f of the projected line (sub_polyline gives its first point, no part); NaN stays
        NaN; fractions past the ends clamp to them; xy must be the ring's points."""
        ll = np.asarray([(5.0, 40.0), (5.0, 40.0)], np.float64)
        xy = np.asarray([(0.0, 0.0), (0.0, 0.0)], np.float64)
        self.assertEqual(fast._ef.pool_stations(ll, xy, [0.5]), [0.0])
        ll = np.asarray([(5.0, 40.0), (5.001, 40.0)], np.float64)
        _fr, xy = self._frame(ll)
        got = fast._ef.pool_stations(ll, xy, [-0.5, 0.0, 1.0, 2.0, float("nan")])
        L = float(np.hypot(*(xy[1] - xy[0])))
        self.assertEqual(got[:4], [0.0, 0.0, L, L])
        self.assertTrue(np.isnan(got[4]))
        with self.assertRaises(ValueError):
            fast._ef.pool_stations(ll, xy[:1], [0.5])


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 596, "earthfast 596 (roadsys) required")
class KernelTest(unittest.TestCase):
    def test_same_bytes_whatever_the_order(self):
        a, da = build(network())
        b, db = build(list(reversed(network())))
        self.assertGreater(a["tris"], 100)
        self.assertEqual(da, db)
        self.assertEqual(a["keys"], b["keys"])
        self.assertEqual(a["tile_hash"], b["tile_hash"])

    def test_store_reuse_gives_the_same_bytes(self):
        fast._ef.roadsys_clear()
        t1, d1 = fast._ef.roadsys_build(table(network()), QUAD, (0, 0), 1, ground)
        t2, d2 = fast._ef.roadsys_build(table(network()), QUAD, (0, 0), 1, ground)
        self.assertEqual(bytes(d1), bytes(d2))
        import json
        self.assertGreater(json.loads(t2)["profile"]["reused"], 0, "the second build reuses the solves")

    def test_one_copy_per_segment(self):
        rows = network()
        # a shorter copy of b in another cell: the longer one is read
        rows.append(seg("b", [[0, 0], [400, 0]], cons=[("n0", 0), ("n1", 1)], cell="14/0/1"))
        rows[1] = seg("b", [[0, 0], [200, 0], [400, 0]], cons=[("n0", 0), ("n1", 2)])
        rows2 = [r for r in rows if not (r[0] == "b" and r[1] == "14/0/1")]
        self.assertEqual(table(rows).counts()[:2], (6, 1))
        self.assertEqual(build(rows)[1], build(rows2)[1])

    def test_copies_are_one_segment_whatever_their_row_ids(self):
        """A row's id ends in its first point, which two cells' copies give differently: still one segment (the copy
        with the most points, all of its parts)."""
        rows = network()
        rows[1] = seg("b|0,0", [[0, 0], [200, 0], [400, 0]], cons=[("n0", 0), ("n1", 2)])
        other = rows + [seg("b|0.00002,0", [[0.02, 0], [400, 0]], cons=[("n0", 0), ("n1", 1)], cell="14/0/1")]
        self.assertEqual(table(other).counts()[:2], (6, 1))
        self.assertEqual(build(other)[1], build(rows)[1])

    def test_a_road_never_both_whole_and_as_its_sections(self):
        whole = network()
        sections = [r for r in whole if r[0] != "b"] + [
            seg("b~lanes000000000-500000000", [[0, 0], [200, 0]], cons=[("n0", 0), ("s", 1)], cell="14/0/1"),
            seg("b~lanes500000000-1000000000", [[200, 0], [400, 0]], cons=[("s", 0), ("n1", 1)], cell="14/0/1")]
        both = sections + [r for r in whole if r[0] == "b"]
        self.assertEqual(table(both).counts()[2], 1, "the whole road dropped for its covering sections")
        self.assertEqual(build(both)[1], build(sections)[1])
        partial = [r for r in both if r[0] != "b~lanes500000000-1000000000"]
        self.assertEqual(table(partial).counts()[3], 1, "a partial set of sections dropped for the whole road")
        self.assertEqual(build(partial)[1], build(whole)[1])

    def test_neighbours_share_their_seam(self):
        east = [(128.0, -128.0), (384.0, -128.0), (384.0, 128.0), (128.0, 128.0)]
        a, _ = build(network(), QUAD, (0, 0))
        b, _ = build(network(), east, (1, 0))
        self.assertEqual(a["seams"][1], b["seams"][3])
        self.assertNotEqual(a["seams"][1].split(":")[0], "0", "a road crosses the seam")

    def test_keys_follow_the_read_list(self):
        base, _ = build(network())
        far = network() + [seg("far", [[9000, 9000], [9400, 9000]])]
        self.assertEqual(build(far)[0]["keys"], base["keys"], "a segment outside every read list moves no key")
        near = network()
        near[4] = seg("e", [[400, 0], [400, 300]], lanes=4, cons=[("n1", 0)])
        moved = build(near)[0]["keys"]
        self.assertNotEqual(moved, base["keys"], "a lane count inside the read list moves the keys")

    def test_reads_cover_the_tile_and_its_strokes(self):
        boxes, fids, counts, _cpu = fast._ef.roadsys_reads(table(network()), [-128.0, -128.0, 128.0, 128.0])
        self.assertIn("a", fids)
        self.assertGreater(counts[0], 0)
        x0 = min(b[0] for b in boxes)
        # (a street with no fork and no lane change reads the arms at its nodes, 60 m: its lane program walks nothing;
        # a fork's walks would read 920 m)
        self.assertLessEqual(x0, -400 - 50, "the whole stroke and the arms at its nodes")
        self.assertGreater(x0, -400 - 900, "no lane-graph walk without a fork or a lane change")

    def test_segments_read_again_give_a_fresh_read(self):
        """The network kept with the segments serves any box, features and cut as a table of its own does."""
        shared = table(network())
        for box in ([-128.0, -128.0, 128.0, 128.0], [390.0, -10.0, 410.0, 10.0], [-310.0, -20.0, -290.0, 20.0]):
            for cut in ((4000.0, 2000.0), (300.0, 150.0), (4000.0, 2000.0)):
                for field in (False, True):
                    for features in (None, ["m"], ["b"]):
                        got = fast._ef.roadsys_reads(shared, box, cut, field, features=features)
                        want = fast._ef.roadsys_reads(table(network()), box, cut, field, features=features)
                        self.assertEqual(got[:3], want[:3])

    def test_areas_digest_follows_what_they_hold(self):
        self.assertEqual(_areas().digest(), _areas().digest())
        self.assertEqual(len({_areas().digest(), _areas(1.0).digest(), _areas(build=2).digest()}), 3)

    def test_the_read_list_is_all_a_build_needs(self):
        rows = network() + [seg("far", [[9000, 9000], [9400, 9000]], cons=[("x", 0)]),
                            seg("far2", [[9400, 9000], [9400, 9400]], cons=[("x", 0)])]
        boxes, _fids, _counts, _cpu = fast._ef.roadsys_reads(table(rows), [-128.0, -128.0, 128.0, 128.0])
        fast._ef.roadsys_clear()
        _t, whole = fast._ef.roadsys_build(table(rows), QUAD, (0, 0), 1, ground)
        fast._ef.roadsys_clear()
        _t, part = fast._ef.roadsys_build(table(rows), QUAD, (0, 0), 1, ground, boxes=boxes)
        self.assertEqual(bytes(whole), bytes(part))

    def test_audit_binding(self):
        import struct
        n = 4
        blob = b"RSAUDIT1" + np.array([-30, -30, 30, -30, 30, 30, -30, 30], "<f8").tobytes()
        blob += struct.pack("<Iqq", n, -2, -2) + np.zeros(n * n, "<f4").tobytes() + bytes(n * n)
        blob += struct.pack("<I", 0) + struct.pack("<I", 0)
        import json
        # (the auditor's measuring rules are stamped on every result, audit.rs AUDIT_VERSION: not a count)
        got = json.loads(fast._ef.roadsys_audit(blob))
        self.assertFalse(any(v for k, v in got.items() if k != "audit_version"), "an empty scene: nothing counted")
        with self.assertRaises(ValueError):
            fast._ef.roadsys_audit(b"nope")


class KernelFloorTest(unittest.TestCase):
    """The BNE_ROADSYS solve kernels' guards are ONE number, the newest roadsys line in fast.py's version notes, and no
    higher than the native source's VERSION (tq259 round 15, Codex r259o B2: SURFACE_KERNEL stayed at 686 while the
    solve it reads moved to 695, so a module between 686 and 694 passed the surface guard and failed later inside the
    heights solve; a merge that bumps one guard and not another leaves the same gap). PIN_TAPER_KERNEL is included
    when a branch defines it (roads-general-rule round 15 deleted it)."""

    def test_one_floor_equal_to_the_newest_roadsys_native(self):
        import re
        import grading
        import roadsys
        floors = {"HEIGHTS_KERNEL": roadsys.HEIGHTS_KERNEL, "SURFACE_KERNEL": roadsys.SURFACE_KERNEL,
                  "POOL_KERNEL": roadsys.POOL_KERNEL}
        if hasattr(grading, "PIN_TAPER_KERNEL"):
            floors["PIN_TAPER_KERNEL"] = grading.PIN_TAPER_KERNEL
        self.assertEqual(len(set(floors.values())), 1, floors)
        n = next(iter(floors.values()))
        notes = [int(m.group(1)) for m in re.finditer(r"^# (\d{3})\b[^\n]*\broadsys\b", (HERE / "fast.py").read_text(),
                                                      re.M)]
        self.assertTrue(notes, "fast.py has no roadsys version line")
        self.assertEqual(n, max(notes), "the guards are the newest roadsys native line in fast.py")
        lib = HERE.parent / "native" / "earthfast" / "src" / "lib.rs"
        if not lib.exists():
            self.skipTest("no native source beside the server (a package)")
        v = re.search(r'm\.add\("VERSION",\s*(\d+)\)', lib.read_text())
        self.assertIsNotNone(v)
        self.assertLessEqual(n, int(v.group(1)), "a guard above the native source's VERSION refuses every build")


class SwitchTest(unittest.TestCase):
    def test_off_unless_set(self):
        import roadsys
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BNE_ROADSYS", None)
            importlib.reload(roadsys)
            self.assertFalse(roadsys.SHADOW)
            self.assertFalse(roadsys.HEIGHTS)
            self.assertIsNone(roadsys.enqueue(0, 0, object(), object(), "/nonexistent"))
            self.assertIsNone(roadsys._q, "no thread when off")
        with mock.patch.dict(os.environ, {"BNE_ROADSYS": "shadow"}):
            importlib.reload(roadsys)
            self.assertTrue(roadsys.SHADOW)
            self.assertFalse(roadsys.HEIGHTS)
        with mock.patch.dict(os.environ, {"BNE_ROADSYS": "heights"}):
            importlib.reload(roadsys)
            self.assertTrue(roadsys.HEIGHTS)
            self.assertFalse(roadsys.SHADOW)
        importlib.reload(roadsys)

    def test_a_key_switch_only_at_heights(self):
        """off / shadow change nothing: no key holds them; heights changes the decks and the plans: the tiles', the
        plans' and the facts' keys hold it (switches_key, plans_switches_key) and the plans' format has its suffix."""
        self.assertNotIn("BNE_ROADSYS", revisit.NOT_SWITCHES)
        self.assertNotIn("BNE_ROADSYS", revisit.PLAN_NEUTRAL)
        revisit._switches.clear()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BNE_ROADSYS", None)
            revisit._switches.clear()
            base, base_p = revisit.switches_key(), revisit.plans_switches_key()
            self.assertFalse(revisit.keyed_env("BNE_ROADSYS"))
            for v in ("shadow", "off", " Shadow "):
                with mock.patch.dict(os.environ, {"BNE_ROADSYS": v}):
                    revisit._switches.clear()
                    self.assertFalse(revisit.keyed_env("BNE_ROADSYS"))
                    self.assertEqual((revisit.switches_key(), revisit.plans_switches_key()), (base, base_p))
            with mock.patch.dict(os.environ, {"BNE_ROADSYS": "heights"}):
                revisit._switches.clear()
                self.assertTrue(revisit.keyed_env("BNE_ROADSYS"))
                self.assertNotEqual(revisit.switches_key(), base)
                self.assertNotEqual(revisit.plans_switches_key(), base_p)
                self.assertIn("@v", revisit.keyed_value("BNE_ROADSYS", "heights"))
        revisit._switches.clear()

    def test_plans_format_suffix_at_heights(self):
        import plancache
        import roadsys
        with mock.patch.object(roadsys, "HEIGHTS", False):
            off = plancache.plans_format()
        with mock.patch.object(roadsys, "HEIGHTS", True):
            on = plancache.plans_format()
        self.assertNotEqual(off, on)
        self.assertTrue(on.startswith(off))

    def test_heights_joins_the_joint_profile_plumbing(self):
        """blockworker: the bridge stores on the plans' first stage, the plans' second stage from the squares' terrain
        targets, the profiles on the plans' own ground, only with heights (or P3b)."""
        src = (HERE / "blockworker.py").read_text(encoding="utf-8")
        self.assertIn("return roadshape.PROFILE_BUILT or roadsys.HEIGHTS", src)
        self.assertIn("if _joint_built():\n    gradingmod.PROFILE_PINS = _profile_pins", src)
        i = src.index("if roadsys.HEIGHTS and not roadshape.PROFILE_BUILT:")
        self.assertIn("roadsys.pins_near(", src[i:i + 400])

    def test_only_with_the_revamped_roads_setting(self):
        # (the user, 2026-11-24: "make sure the revamped roads toggle uses the updated rewritten roads": no page entry
        # of its own, only inside Revamped roads, at the M4 surface mode with the areas fit and cross-sections)
        import experimental
        holders = [sid for sid, env, _n in experimental.FEATURES if any(k.startswith("BNE_ROADSYS") for k in env)]
        self.assertEqual(holders, ["expRoadRevamp"])
        env = {sid: env for sid, env, _n in experimental.FEATURES}["expRoadRevamp"]
        self.assertEqual((env["BNE_ROADSYS"], env["BNE_ROADSYS_AREAS"], env["BNE_ROADSYS_XSEC"]), ("surface", "on", "on"))

    def test_the_tile_path_only_reads_the_flag(self):
        src = (HERE / "blockworker.py").read_text(encoding="utf-8")
        i = src.index("roadsys.enqueue(")
        self.assertIn("if roadsys.SHADOW:", src[i - 200:i])


def _ends(bridges, grounds, tunnels=(), s=1.0):
    return fast._ef.RoadsysEnds([(np.asarray(p, np.float64), hw) for p, hw in bridges],
                                [(np.asarray(p, np.float64), hw) for p, hw in grounds],
                                [np.asarray(p, np.float64) for p in tunnels], s)


def _deck(x0, x1, hw, z, step=2.0):
    """A flat deck top (material 1) from x0 to x1, |y - 0.2| <= hw, in rows of step m: (p, uv, t, m)."""
    P, T = [], []
    x = x0
    while x < x1 - 1e-9:
        xn = min(x + step, x1)
        b = len(P)
        P += [[x, 0.2 - hw, z], [xn, 0.2 - hw, z], [xn, 0.2 + hw, z], [x, 0.2 + hw, z]]
        T += [[b, b + 1, b + 2], [b, b + 2, b + 3]]
        x = xn
    P = np.asarray(P, np.float64)
    return P, np.zeros((len(P), 2)), np.asarray(T, np.int64), np.ones(len(T), np.int64)


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 603, "earthfast 603 (roadsys structures, M3) required")
class StructuresTest(unittest.TestCase):
    """BNE_ROADSYS=structures (M3): heights plus the deck ends' hand-over; keyed apart from heights; the ground's drop a
    function of the map's parts alone (any order, any copies, any batch); the deck's top meets the terrain's own nodes."""

    def test_structures_is_heights_and_more(self):
        import roadsys
        with mock.patch.dict(os.environ, {"BNE_ROADSYS": "structures"}):
            importlib.reload(roadsys)
            self.assertTrue(roadsys.HEIGHTS and roadsys.STRUCTURES)
            self.assertFalse(roadsys.SHADOW)
        with mock.patch.dict(os.environ, {"BNE_ROADSYS": "heights"}):
            importlib.reload(roadsys)
            self.assertTrue(roadsys.HEIGHTS)
            self.assertFalse(roadsys.STRUCTURES)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BNE_ROADSYS", None)
            importlib.reload(roadsys)
            self.assertFalse(roadsys.STRUCTURES)
            self.assertEqual(roadsys.handover_drop(None, None, np.zeros(3), np.zeros(3)).tolist(), [0.0] * 3)
        importlib.reload(roadsys)

    def test_keyed_apart_from_heights(self):
        h = revisit.keyed_value("BNE_ROADSYS", "heights")
        st = revisit.keyed_value("BNE_ROADSYS", "structures")
        self.assertNotEqual(h, st)
        self.assertIn(f"s{revisit.ROADSYS_STRUCTURES_VERSION}", st)
        self.assertIn(f"@v{revisit.SWITCH_VERSIONS['BNE_ROADSYS']}", st, "heights' meaning moves it too")
        keys = {}
        for v in ("heights", "structures"):
            with mock.patch.dict(os.environ, {"BNE_ROADSYS": v}):
                revisit._switches.clear()
                keys[v] = (revisit.switches_key(), revisit.plans_switches_key())
        revisit._switches.clear()
        self.assertNotEqual(keys["heights"][0], keys["structures"][0])
        self.assertNotEqual(keys["heights"][1], keys["structures"][1])

    def test_every_ground_evaluator_drops_alike(self):
        """roads.block_arch_raise (the blocks', the skins' and the content's drawn ground) is the one place the drop is
        applied; the exact deck reads its nodes through heightmap.surface and the same drop."""
        src = (HERE / "roads.py").read_text(encoding="utf-8")
        i = src.index("def block_arch_raise(")
        self.assertIn("roadsys.ground_cut(frame, cell_fn, la, lo, z, box, elev)", src[i:i + 1700])
        bw = (HERE / "blockworker.py").read_text(encoding="utf-8")
        # (666: every evaluator hands its own ground to the abutment's seat's decision, so they all decide alike)
        import re
        ed = (HERE / "earthd.py").read_text(encoding="utf-8")
        for text in (bw, ed):
            for m in re.finditer(r"roadsmod\.block_arch_raise\(", text):
                depth, k = 1, m.end()
                while depth:
                    depth += {"(": 1, ")": -1}.get(text[k], 0)
                    k += 1
                # (but the hand-over's unseated ground, drawn as without the seat on purpose: its choices are made on it)
                if text.rfind("def unseated(la, lo):", 0, m.start()) > text.rfind("\n    def ", 0, m.start()) - 1:
                    continue
                self.assertTrue(text[m.end():k - 1].rstrip().endswith("elev"), text[m.start():k])
        for caller in ("def gen(la, lo):", "def drawn(la, lo):"):
            j = bw.index(caller)
            self.assertIn("block_arch_raise(", bw[j:j + 400])
        j = bw.index("def _deck_handover(")
        # (to the end of _handover_zone, which _deck_handover calls: t1k's skin follow sits between them)
        z = bw.index("def _handover_group(")
        body = bw[j:bw.index("\ndef ", z + 1) if "\ndef " in bw[z + 1:] else len(bw)]
        self.assertIn("heightmap.surface(fr, drawn, xs, ys, keep)", body)
        self.assertIn('roadsys.handover_drop(fr, cell_fn, keep["lat"], keep["lon"])', body)
        # (M5: under surface the lattice's lowering is the drop and the ceiling together, from the same ground before)
        # (666: the zone's lattice as without the seat, through the terrain's own path and quantisation, then the
        # seat's raises, the terrain block's own: deckseat.Seat; the zone decides by the unseated one and the plan's tops)
        self.assertIn("heightmap.surface(fr, pre.unseated, xs, ys, keep)", body)
        self.assertIn("rais = seat.raises((gx0, gy0, gx1, gy1))", body)
        self.assertIn("zq = np.rint((u + R) * (1.0 / q)) * q", body)

    def test_ground_cut_is_the_drop_alone_under_structures(self):
        import roadsys
        try:
            with mock.patch.dict(os.environ, {"BNE_ROADSYS": "structures"}):
                importlib.reload(roadsys)
                self.assertFalse(roadsys.CEIL)
                with mock.patch.object(roadsys, "handover_drop", lambda f, c, la, lo: np.full(np.shape(la), 0.25)):
                    got = roadsys.ground_cut(None, None, np.zeros(3), np.zeros(3), np.array([1.0, 2.0, 3.0]))
                    self.assertEqual(got.tolist(), [0.75, 1.75, 2.75])
                    self.assertEqual(roadsys.ground_lowering(None, None, np.zeros(3), np.zeros(3), np.ones(3)).tolist(),
                                     [0.25] * 3)
        finally:
            importlib.reload(roadsys)
        z = np.array([1.0, 2.0])
        self.assertIs(roadsys.ground_cut(None, None, np.zeros(2), np.zeros(2), z), z)     # (off: untouched)

    def test_ends_are_the_maps_alone(self):
        deck = ([[0.3, 0.2], [60.0, 0.2]], 4.0)
        app = ([[-40.0, 0.2], [0.3, 0.2]], 4.0)
        far = ([[60.0, 0.2], [90.0, 0.2]], 4.0)     # (the far end goes on as another deck: no ground end)
        other = ([[4.0, -30.0], [4.0, 30.0]], 0.4)  # (a road crossing under it keeps its ground)
        section = ([[0.3, 0.2], [30.0, 0.2]], 4.0)  # (a copy of the deck from its end: the same end)
        x = np.linspace(-5, 30, 141)
        y = np.concatenate([np.zeros(141), np.full(141, 3.9), np.full(141, 4.6)])
        x = np.tile(x, 3)
        a = _ends([deck, far], [app, other])
        b = _ends([far, deck, section, deck], [other, app, app])
        self.assertEqual(a.count(), 1)
        da, db = a.drops(x, y), b.drops(x, y)
        self.assertEqual(da.tobytes(), db.tobytes())
        # one point at a time: the same values (no batch effects)
        one = np.array([a.drops(np.array([u]), np.array([v]))[0] for u, v in zip(x, y)])
        self.assertEqual(one.tobytes(), da.tobytes())
        self.assertTrue((da[(x < 1.5) & (y == 0)] == 0).all())
        self.assertTrue((da[(x > 2) & (x < 5) & (abs(x - 4) > 1.0) & (y == 0)] > 0).all())
        self.assertTrue((da[(abs(x - 4) < 0.8) & (y == 0)] == 0).all(), "the crossing road's surface keeps its ground")
        self.assertTrue((da[(x > 9) & (y == 0)] == 0).all(), "only the hand-over's metres")
        self.assertTrue((da[y == 4.6] == 0).all(), "beside the deck")

    def test_the_deck_meets_the_terrains_own_nodes(self):
        """The zone's free edges toward the approach lie on lattice edges at the terrain's quantised node heights (a 0 mm
        lip) though the deck stood 3 cm over its ground; its slab past the end cleared; the same bytes twice."""
        ends = _ends([([[0.3, 0.2], [60.0, 0.2]], 4.0)], [([[-40.0, 0.2], [0.3, 0.2]], 4.0)])
        i0, j0, n = -45, -20, 90
        xs, ys = np.meshgrid((i0 + np.arange(n)).astype(float), (j0 + np.arange(n)).astype(float))
        drop = ends.drops(xs.ravel(), ys.ravel()).reshape(n, n)
        q = 1.0 / 64
        z = np.rint((10.0 + 0.01 * xs) / q) * q - drop
        P, UV, T, M = _deck(0.3, 40.0, 4.45, 0.0)
        P[:, 2] = 10.03 + 0.01 * P[:, 0]
        P2, UV2, T2, M2 = _deck(-5.0, 0.3, 4.45, 0.0)
        P2[:, 2] = 10.02 + 0.01 * P2[:, 0]
        P = np.vstack([P, P2]); UV = np.vstack([UV, UV2]); T = np.vstack([T, T2 + len(P) - len(P2)]); M = np.concatenate([M, M2])
        out = fast._ef.roadsys_handover_zone(ends, P, UV, T, M, 1, i0, j0, 1.0, z, drop, 4.0)
        again = fast._ef.roadsys_handover_zone(ends, P, UV, T, M, 1, i0, j0, 1.0, z, drop, 4.0)
        for a, b in zip(out[:4], again[:4]):
            self.assertEqual(np.asarray(a).tobytes(), np.asarray(b).tobytes())
        p, t = np.asarray(out[0]), np.asarray(out[2])
        self.assertFalse(((p[:, 0] < 0) & (p[:, 2] < 11)).any(), "the slab past the end is cleared")
        edges = {}
        for tri in t:
            for k in range(3):
                a, b = tuple(np.round(p[tri[k]] * 1000).astype(int)), tuple(np.round(p[tri[(k + 1) % 3]] * 1000).astype(int))
                if a != b:
                    key = (min(a, b), max(a, b))
                    edges[key] = edges.get(key, 0) + 1
        free = [(np.array(a) / 1000, np.array(b) / 1000) for (a, b), c in edges.items() if c == 1]
        near = [(a, b) for a, b in free if max(a[0], b[0]) < 3.0 and abs((a[1] + b[1]) / 2 - 0.2) < 3.0]
        self.assertTrue(near)
        ter = lambda x: np.rint((10.0 + 0.01 * x) / q) * q   # noqa: E731
        for a, b in near:
            self.assertTrue(a[0] == round(a[0]) and b[0] == round(b[0]) or a[1] == round(a[1]) and b[1] == round(b[1]))
            self.assertAlmostEqual(a[2], ter(a[0]), places=3)
            self.assertAlmostEqual(b[2], ter(b[0]), places=3)

    def _exact_deck(self, bridges, tunnels, floors, hill=0.0, turn=0.0, grounds=()):
        """The exact variant of a tile's deck shape, built, written, read back and handed over on ground at 10 m:
        bridges and tunnels [(line, half width)] (bridge and tunnel parts of the map; a bridge drawn from its line's
        ends, top 10.12 m), floors: the lines the tunnels' floor slabs are drawn along (8.4 m wide, 9.95 m), hill: m the
        ground rises a metre from x = -7 back, over the tunnel. turn: all of it turned about the origin. Returns (the
        shape's triangles before, after ((k, 3, 3), turned back), whether each is concrete)."""
        import blockworker
        import cdae
        import deckseat
        import geotiles
        import heightmap
        import roadmesh
        import roads
        import roadsys
        c, s = np.cos(turn), np.sin(turn)
        R = np.array([[c, -s], [s, c]])

        def rot(q):
            return np.ascontiguousarray(np.asarray(q, np.float64) @ R.T)
        rows = [("b", f"b{k}", 0, rot(q), hw) for k, (q, hw) in enumerate(bridges)]
        rows += [("t", f"t{k}", 0, rot(q), hw) for k, (q, hw) in enumerate(tunnels)]
        rows += [("g", f"g{k}", 0, rot(q), hw) for k, (q, hw) in enumerate(grounds)]
        with mock.patch.object(roadsys, "_road_layer", return_value=[0]), \
                mock.patch.object(roadsys, "_end_rows", return_value=rows), \
                mock.patch.object(roadsys, "_to_frame_many", side_effect=lambda _f, ls: [np.array(v) for v in ls]), \
                mock.patch.object(roadsys, "SKEW", False), mock.patch.object(roadsys, "XSEC", False):
            ends = roadsys._ends_from(None, None, [0], (-120.0, -120.0, 120.0, 120.0))

        chunks = []
        for q, _hw in bridges:                  # (the road system's own faces, 8.9 m wide: roadsys._deck_faces)
            a, b = np.asarray(q, np.float64)
            left = np.array([a[1] - b[1], b[0] - a[0]]) / np.hypot(*(b - a)) * 4.45
            chunks.append({"m": "road_asphalt_2lane", "w": 0.0, "tl": 11.0, "p": 20, "n": [], "tri": True, "fixed": True,
                           "xy": rot([a - left, b - left, b + left, a + left]), "T": np.array([[0, 1, 2], [0, 2, 3]]),
                           "deck_z": np.full(4, 10.12), "deck_depth": 1.2, "rs_face": True})
        chunks += [{"m": "road_asphalt_2lane", "w": 8.4, "tl": 11.0, "p": 20, "deck": True, "fixed": True, "tunnel": True,
                    "fid": f"t{k}", "n": np.c_[rot(q), np.full(len(q), 9.95)].tolist()} for k, q in enumerate(floors)]
        P, T, UV, mats, M = roadmesh.deck(chunks, (0., 0., 0.), parapets=[])
        blob = cdae.encode(P, T, uvs=UV, material=mats, tri_materials=M, object_name="road")
        tile = geotiles.geobox(65536, 64004)
        frame = tile.frame

        def pre(la, lo):
            x, y, _ = frame.geodetic_to_enu(la, lo, 0.)
            back = np.asarray(x) * c + np.asarray(y) * s
            return np.where(back < -7.0, 10.0 + hill * np.minimum(-7.0 - back, 9.0), 10.0)

        def unseated(la, lo):
            x, y, _ = frame.geodetic_to_enu(la, lo, 0.)
            return pre(la, lo) - ends.drops(np.ravel(x), np.ravel(y)).reshape(np.shape(la))
        pre.elev, pre.unseated = pre, unseated
        with mock.patch.object(roadsys, "CEIL", True), mock.patch.object(deckseat, "ON", False), \
                mock.patch.object(heightmap, "SQUARE", 1.), mock.patch.object(roads, "MOUTH_HANDOVER", True), \
                mock.patch.object(blockworker, "_anchor_drawn", return_value=(frame, unseated, None, pre, None)), \
                mock.patch.object(roadsys, "ends_for_box", return_value=ends), \
                mock.patch.object(roads, "mouth_ends", return_value=None):
            out = blockworker._deck_handover(blob, (0., 0., 0.), tile, frame, 0., 1, frame.lat0, frame.lon0, 15, 1/64)
        self.assertIsNotNone(out)

        def soup(b):
            d = cdae.decode(b)
            p, _uv, t, m = cdae.drawn_triangles([q for q in d["meshes"] if q["type"] == 0])
            p = np.c_[p[:, :2] @ R, p[:, 2]]
            return p[t], np.array([d["materials"][k]["name"] == roadmesh.DECK_SIDE for k in m])
        return soup(blob), soup(out)

    @staticmethod
    def _floor_area(soup):          # (m2 of the tunnels' floor slabs: the concrete facing up at their level, down under it)
        import roadmesh
        v, side = soup
        nz = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0])[:, 2] / 2
        at = [side & (np.abs(v[:, :, 2] - z) < 0.01).all(1) for z in (9.95, 9.95 - roadmesh.DECK_DEPTH)]
        return float(nz[at[0] & (nz > 0)].sum()), float(-nz[at[1] & (nz < 0)].sum())

    @staticmethod
    def _face_area(soup, line, half=5.0):   # (m2 of concrete across the end line of the bridge part `line` starts, the
        # triangles that reach within `half` of its middle)
        v, side = soup
        a, b = (np.asarray(q, np.float64) for q in line[:2])
        u = (b - a) / np.hypot(*(b - a))
        q = v[:, :, :2] - a
        lat = q @ np.array([-u[1], u[0]])
        on = side & (np.abs(q @ u) < 0.004).all(1) & (lat.min(1) < half) & (lat.max(1) > -half)
        return float(np.sqrt((np.cross(v[on][:, 1] - v[on][:, 0], v[on][:, 2] - v[on][:, 0]) ** 2).sum(1)).sum() / 2)

    def test_a_tunnels_floor_is_not_the_deck_that_hands_over(self):
        """The road train, 2026-12-26 (Fort Pitt's outbound tube lost the floor of its last 21 m to its bridge's hand-over;
        rules on where a piece lies then left the end face of a deck near a second bridge end across the lanes): a
        tunnel's floor is the tunnel's by what drew it. Whatever ends are near, all of it stays, and every deck's end face
        goes."""
        h = 4.0
        cases = {}
        for xe in (0.3, 0.7):
            cases[f"one bridge at {xe}, a hill over the tunnel"] = (
                [([[xe, .2], [60., .2]], h)], [([[-100., .2], [xe, .2]], h)], [[[-60., .2], [xe - .5, .2]]], 1.0, 0.0)
            for gap in (12., 20., 20.4, 28.4, 34.):
                for turn in (0.0, np.radians(30.0)):
                    x1 = xe - gap
                    cases[f"{gap} m tunnel between two bridges, end {xe}, turned {turn:.2f}"] = (
                        [([[xe, .2], [xe + 45., .2]], h), ([[x1, .2], [x1 - 45., .2]], h)], [([[x1, .2], [xe, .2]], h)],
                        [[[x1 + .5, .2], [xe - .5, .2]]], 0.0, turn)
        for deg, far in ((8., 38.), (12., 35.), (20., 33.)):
            u = np.array([np.cos(np.radians(deg)), np.sin(np.radians(deg))])
            j, e = np.array([-25., .2]), np.array([-25., .2]) + far * u
            cases[f"a branch at {deg} degrees in the tunnel, its bridge farther on"] = (
                [([[.7, .2], [45.7, .2]], h), ([e, e + 45. * u], h)],
                [([[-100., .2], j], h), ([j, [.7, .2]], h), ([j, e], h)],
                [[[-60., .2], [.2, .2]], [j + 20. * u, e - .5 * u]], 0.0, 0.0)
        for sep in (7., 8., 11.):
            cases[f"twin bridges {sep} m apart, one's end 10 m farther on"] = (
                [([[.7, .2], [45.7, .2]], h), ([[10.7, .2 + sep], [55.7, .2 + sep]], h)],
                [([[-100., .2], [.7, .2]], h), ([[-100., .2 + sep], [10.7, .2 + sep]], h)],
                [[[-60., .2], [.2, .2]], [[-60., .2 + sep], [10.2, .2 + sep]]], 0.0, 0.0)
        for name, (bridges, tunnels, floors, hill, turn) in cases.items():
            with self.subTest(name):
                was, got = self._exact_deck(bridges, tunnels, floors, hill, turn)
                self.assertGreater(min(self._floor_area(was)), 50.0)
                for a, b in zip(self._floor_area(got), self._floor_area(was)):
                    self.assertAlmostEqual(a, b, delta=0.05, msg="the floor's top and its underside")
                # (a tunnel's floor changes nothing of what becomes of the decks)
                _, bare = self._exact_deck(bridges, tunnels, [], hill, turn)
                for line, _hw in bridges:
                    self.assertGreater(self._face_area(was, line), 10.0)
                    self.assertAlmostEqual(self._face_area(got, line), self._face_area(bare, line), places=3)
                    self.assertEqual(self._face_area(got, line, 2.5), 0.0, "a deck's end face across the lanes")

    def test_the_floor_slabs_are_a_slot_of_their_own_in_the_shape(self):
        """deck() marks a tunnel's floor slab by a second slot of the same concrete, read back from the written shape; a
        tile without a tunnel has the same bytes as ever."""
        import roadmesh
        deck = {"m": "road_asphalt_2lane", "w": 8., "tl": 11., "p": 20, "deck": True, "fixed": True, "n": [[0, 0, 20.], [50, 0, 20.]]}
        floor = dict(deck, tunnel=True, n=[[-50, 0, 20.], [0, 0, 20.]])
        P, T, _uv, mats, M = roadmesh.deck([deck, floor], (0., 0., 0.), parapets=[])
        self.assertEqual(mats, [roadmesh.DECK_SIDE, roadmesh.DECK_TOP, roadmesh.DECK_SIDE])
        own = roadmesh.floor_slot(mats)
        self.assertEqual(own, 2)
        self.assertLessEqual(P[T[M == own]][:, :, 0].max(), 0.0)
        self.assertGreaterEqual(P[T[M != own]][:, :, 0].min(), 0.0)
        self.assertEqual(roadmesh.deck([deck], (0., 0., 0.), parapets=[])[3], [roadmesh.DECK_SIDE, roadmesh.DECK_TOP])
        self.assertIsNone(roadmesh.floor_slot([roadmesh.DECK_SIDE, roadmesh.DECK_TOP]))

    def _exact_mouth(self, bridge, floor, mouth=True):
        """A tile's deck shape as deck() writes it (bridge: a deck from x = .3 to 40, floor: a tunnel's floor slab 12 m
        beside it, ending at x = 30), handed over with the deck's ground end at (.3, .2) and (mouth) a box mouth at
        (30, 8.2), its zone over both. Returns (the materials read back, each pass's (top, the materials given to it),
        the area of the asphalt facing up in the shape handed over, its triangles)."""
        import blockworker
        import cdae
        import deckseat
        import geotiles
        import heightmap
        import roadmesh
        import roads
        import roadsys
        chunks = []
        if bridge:
            chunks.append({"m": "road_asphalt_2lane", "w": 0.0, "tl": 11.0, "p": 20, "n": [], "tri": True, "fixed": True,
                           "xy": np.array([[.3, -4.25], [40., -4.25], [40., 4.65], [.3, 4.65]]),
                           "T": np.array([[0, 1, 2], [0, 2, 3]]), "deck_z": np.full(4, 10.12), "deck_depth": 1.2,
                           "rs_face": True})
        if floor:
            chunks.append({"m": "road_asphalt_2lane", "w": 8.4, "tl": 11.0, "p": 20, "deck": True, "fixed": True,
                           "tunnel": True, "fid": "t0", "n": [[-40., 12.2, 9.95], [30., 12.2, 9.95]]})
        P, T, UV, mats, M = roadmesh.deck(chunks, (0., 0., 0.), parapets=[])
        blob = cdae.encode(P, T, uvs=UV, material=mats, tri_materials=M, object_name="road")
        read = [m["name"] for m in cdae.decode(blob)["materials"]]
        tile = geotiles.geobox(65536, 64004)
        frame = tile.frame

        def ends_at(y):
            return _ends([([[0.3, y], [60., y]], 4.)], [([[-40., y], [0.3, y]], 4.)])
        ends = ends_at(.2)
        mouths = _ends([([[30., 8.2], [-30., 8.2]], 4.)], [([[70., 8.2], [30., 8.2]], 4.)])     # (the box runs back, -x)
        ref = np.array([[-40., 8., 9.95, 30., 8., 9.95, 30., 16.4, 9.95], [-40., 8., 9.95, 30., 16.4, 9.95, -40., 16.4, 9.95]])

        def pre(la, lo):
            return np.full(np.shape(la), 10.0)

        def unseated(la, lo):
            x, y, _ = frame.geodetic_to_enu(la, lo, 0.)
            drops = ends.drops(x.ravel(), y.ravel()) + mouths.drops(x.ravel(), y.ravel())
            return pre(la, lo) - drops.reshape(la.shape)
        pre.elev, pre.unseated = pre, unseated
        passes, zone = [], blockworker._handover_zone

        def spy(_ends_, _W, _UV, T_, M_, top, *args):
            passes.append((top, set(M_.tolist())))
            return zone(_ends_, _W, _UV, T_, M_, top, *args)
        with mock.patch.object(roadsys, "CEIL", True), mock.patch.object(deckseat, "ON", False), \
                mock.patch.object(heightmap, "SQUARE", 1.), mock.patch.object(roads, "MOUTH_HANDOVER", True), \
                mock.patch.object(blockworker, "_anchor_drawn", return_value=(frame, unseated, None, pre, None)), \
                mock.patch.object(blockworker, "_handover_zone", spy), \
                mock.patch.object(roadsys, "ends_for_box", return_value=ends), \
                mock.patch.object(roads, "mouth_ends", return_value=mouths if mouth else None), \
                mock.patch.object(roads, "mouth_tops", return_value=ref):
            out = blockworker._deck_handover(blob, (0., 0., 0.), tile, frame, 0., 1, frame.lat0, frame.lon0, 15, 1/64)
        self.assertIsNotNone(out)
        d = cdae.decode(out)
        p, _uv, t, m = cdae.drawn_triangles([q for q in d["meshes"] if q["type"] == 0])
        names = [q["name"] for q in d["materials"]]
        v = p[t]
        nz = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0])[:, 2] / 2
        top = np.array([names[k] == roadmesh.DECK_TOP for k in m])
        return read, passes, float(nz[top & (nz > 0)].sum()), v

    def test_the_mouths_take_the_floor_alone_beside_a_deck(self):
        import roadmesh
        read, passes, area, _v = self._exact_mouth(True, True)
        self.assertEqual(read, [roadmesh.DECK_SIDE, roadmesh.DECK_TOP, roadmesh.DECK_SIDE])
        self.assertEqual(passes, [(1, {0, 1}), (2, {2})])
        self.assertGreater(area, 300.0)
        self.assertAlmostEqual(area, self._exact_mouth(True, True, mouth=False)[2], delta=0.05)

    def test_the_mouths_take_nothing_of_a_bridge_without_a_floor(self):
        """The written shape drops the floors' unused slot: its DECK_SIDE is the bridge's concrete, not a floor."""
        import roadmesh
        read, passes, area, _v = self._exact_mouth(True, False)
        self.assertEqual(read, [roadmesh.DECK_SIDE, roadmesh.DECK_TOP])
        self.assertEqual(passes, [(1, {0, 1})])
        self.assertGreater(area, 300.0)
        self.assertAlmostEqual(area, self._exact_mouth(True, False, mouth=False)[2], delta=0.05)

    def test_a_floor_alone_hands_over_at_its_mouth(self):
        import roadmesh
        read, passes, _area, v = self._exact_mouth(False, True)
        self.assertEqual(read, [roadmesh.DECK_SIDE])
        self.assertEqual(passes, [(0, {0})])
        self.assertGreater(len(v), 100)         # (rebuilt on the lattice: the slab as built is far fewer)

    def test_exact_tile_rebuilds_deck_and_box_mouth(self):
        import blockworker
        import cdae
        import deckseat
        import geotiles
        import heightmap
        import roadmesh
        import roads
        import roadsys

        tile = geotiles.geobox(65536, 64004)
        frame = tile.frame

        def ends_at(y):
            return _ends([([[0.3, y], [60., y]], 4.)], [([[-40., y], [0.3, y]], 4.)])

        bridge, mouth = ends_at(0.2), ends_at(20.2)
        p, uv, tris, mats = _deck(-5., 40., 4.45, 0.03)
        floor = p + [0., 20., 0.]
        ref = floor[tris].reshape(-1, 9)
        # (as deck() writes a bridge and a floor: the deck's concrete, its asphalt top, the floors' own slot)
        blob = cdae.encode(np.vstack((p, floor, p - [0., 0., 1.])),
                           np.vstack((tris, tris + len(p), tris[:, ::-1] + 2 * len(p))), uvs=np.vstack((uv, uv, uv)),
                           material=[roadmesh.DECK_SIDE, roadmesh.DECK_TOP, roadmesh.DECK_SIDE],
                           tri_materials=np.r_[mats, mats * 2, mats * 0])
        self.assertEqual(roadmesh.floor_slot([m["name"] for m in cdae.decode(blob)["materials"]]), 2)

        def pre(la, lo):
            return np.zeros_like(la)

        def unseated(la, lo):
            x, y, _ = frame.geodetic_to_enu(la, lo, 0.)
            drops = bridge.drops(x.ravel(), y.ravel()) + mouth.drops(x.ravel(), y.ravel())
            return -drops.reshape(la.shape)

        pre.elev, pre.unseated = pre, unseated
        seat = mock.Mock()
        seat.raises.return_value = {(1, 0): 0.03}
        seat.tops.return_value = [(1, 0, 0.03)]
        follow = []
        read_ends = roadsys.ends_for_box
        with mock.patch.object(roadsys, "CEIL", True), mock.patch.object(deckseat, "ON", True), \
                mock.patch.object(heightmap, "SQUARE", 1.), mock.patch.object(roads, "MOUTH_HANDOVER", True), \
                mock.patch.object(blockworker, "_anchor_drawn", return_value=(frame, unseated, None, pre, None)), \
                mock.patch.object(roadsys, "ends_for_box", return_value=bridge), \
                mock.patch.object(roads, "mouth_ends", return_value=mouth), mock.patch.object(roads, "mouth_tops", return_value=ref), \
                mock.patch.object(roads, "mouth_drop", side_effect=AssertionError("mouth drop already included in unseated")), \
                mock.patch.object(blockworker, "_seat_for", return_value=seat), \
                mock.patch.object(fast._ef, "roadsys_handover_zone", wraps=fast._ef.roadsys_handover_zone) as zone:
            def rebuild(follow):
                return blockworker._deck_handover(blob, (0., 0., 0.), tile, frame, 0., 1, frame.lat0, frame.lon0,
                                                  15, 1/64, follow)

            # A missing road cell leaves the deck intact while the box mouth can still hand over.
            with mock.patch.object(roadsys, "ends_for_box", lambda fr, fn, box: read_ends(fr, lambda k: None, box)), \
                    revisit.scope() as reads:
                self.assertIsNotNone(rebuild([]))
                self.assertFalse(reads.complete)
                self.assertEqual(zone.call_count, 1)
                self.assertIs(zone.call_args.kwargs["ref_tops"], ref)
            zone.reset_mock()
            with mock.patch.object(blockworker, "HANDOVER_GRID_MAX", 1), revisit.scope() as reads:
                self.assertIsNone(rebuild([]))
                self.assertTrue(reads.complete)
                zone.assert_not_called()
            out = rebuild(follow)
        self.assertIsNotNone(out)
        self.assertEqual(len(follow), 1)
        old, new = follow[0]
        for centre in (0.2, 20.2):
            before = old[np.abs(old[:, 0, 1] - centre) < 6.]
            after = new[np.abs(new[:, 0, 1] - centre) < 6.]
            self.assertLess(before[:, :, 0].min(), -4.)
            self.assertGreater(after[:, :, 0].min(), -1.)
        deck_call, mouth_call = zone.call_args_list
        self.assertIs(deck_call.kwargs["tops"], seat.tops.return_value)
        self.assertIsNotNone(deck_call.kwargs["zpre"])
        self.assertIsNone(deck_call.kwargs["ref_tops"])
        self.assertIsNone(mouth_call.kwargs["tops"])
        self.assertIs(mouth_call.kwargs["ref_tops"], ref)
        np.testing.assert_equal(mouth_call.kwargs["own"], tile.quad)
        i0, j0 = mouth_call.args[6:8]
        self.assertAlmostEqual(mouth_call.args[10][20 - j0, 3 - i0], 0.3)

    def test_exact_always_for_a_handing_over_deck(self):
        import geotiles
        import roads
        tf = geotiles.frame(*geotiles.parse("g17_22540_52454")[1:])
        got = roads.geo_exact_auto(tf, tf, {"deck": {"pivot": 3.0, "relief": 0.0, "col": True, "ho": True},
                                            "bld": {"pivot": 3.0, "relief": 0.0}})
        self.assertEqual(got, {"deck": {"pivot": 3.0}})



@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 606, "earthfast 606 (roadsys surface, M4) required")
class SurfaceTest(unittest.TestCase):
    """BNE_ROADSYS=surface (M4): structures plus the decks drawn from the road system's own faces; keyed apart from
    structures; the decks take today's deck heights (flat across), parapets on the free edges only, the same bytes
    whatever the map's order; today's deck chunks the faces stand in for are drawn by neither mesh."""

    MOTORWAY = [(-300.0, -900.0), (-300.0, 900.0)]

    def lines(self, z_end=10.0):
        # (today's deck over the street: m|0 from 0.48 to 0.52 of its 1800 m, its middle 6 m up)
        y0, y1 = -900.0 + 0.48 * 1800.0, -900.0 + 0.52 * 1800.0
        g0, g1 = ground(-300.0, y0), ground(-300.0, y1)
        return [("m", np.array([[-300.0, y0, g0 + z_end - 10.0], [-300.0, 0.0, ground(-300.0, 0.0) + 6.0],
                                [-300.0, y1, g1 + z_end - 10.0]], np.float64))]

    def decks(self, rows, lines):
        quad = [(-428.0, -128.0), (-172.0, -128.0), (-172.0, 128.0), (-428.0, 128.0)]
        return fast._ef.roadsys_decks(table(rows), quad, ground, lines)

    def test_surface_is_structures_and_more(self):
        import roadsys
        with mock.patch.dict(os.environ, {"BNE_ROADSYS": "surface"}):
            importlib.reload(roadsys)
            self.assertTrue(roadsys.HEIGHTS and roadsys.STRUCTURES and roadsys.SURFACE)
        with mock.patch.dict(os.environ, {"BNE_ROADSYS": "structures"}):
            importlib.reload(roadsys)
            self.assertTrue(roadsys.STRUCTURES)
            self.assertFalse(roadsys.SURFACE)
        importlib.reload(roadsys)
        self.assertFalse(roadsys.SURFACE)

    def test_the_surface_version_moves_the_surface_keys_alone(self):
        # (t1k, Codex round 2: the round's solve changes a surface network's sections, so a plan made at 19 misses)
        self.assertGreaterEqual(revisit.ROADSYS_SURFACE_VERSION, 20)
        keys = {}
        for ver in (19, revisit.ROADSYS_SURFACE_VERSION):
            with mock.patch.object(revisit, "ROADSYS_SURFACE_VERSION", ver):
                for env in ({"BNE_ROADSYS": "surface"}, {}):
                    with mock.patch.dict(os.environ, env):
                        if not env:
                            os.environ.pop("BNE_ROADSYS", None)
                        revisit._switches.clear()
                        keys[(ver, bool(env))] = revisit.switches_key()
        revisit._switches.clear()
        self.assertNotEqual(keys[(19, True)], keys[(revisit.ROADSYS_SURFACE_VERSION, True)], "a 19 surface plan misses")
        self.assertEqual(keys[(19, False)], keys[(revisit.ROADSYS_SURFACE_VERSION, False)], "the default's key stays")

    def test_keyed_apart_from_structures(self):
        st = revisit.keyed_value("BNE_ROADSYS", "structures")
        su = revisit.keyed_value("BNE_ROADSYS", "surface")
        self.assertNotEqual(st, su)
        self.assertIn(f"u{revisit.ROADSYS_SURFACE_VERSION}", su)
        keys = {}
        for v in ("structures", "surface"):
            with mock.patch.dict(os.environ, {"BNE_ROADSYS": v}):
                revisit._switches.clear()
                keys[v] = revisit.switches_key()
        revisit._switches.clear()
        self.assertNotEqual(keys["structures"], keys["surface"])

    def test_decks_take_todays_heights_and_parapets_on_free_edges(self):
        V, T, K, F, D, feats, runs, MV, MT, MC, fallback, js = self.decks(bridge_network(), self.lines())
        self.assertEqual(list(fallback), [])
        self.assertEqual(list(feats), ["m"])
        V, T, K = np.asarray(V), np.asarray(T), np.asarray(K)
        top = T[K != 9]
        self.assertGreater(len(top), 10)
        mid = [V[i] for t in top for i in t if abs(V[i][1]) < 0.3]
        self.assertTrue(mid)
        for p in mid:           # (flat across: every vertex of the middle row at today's middle height)
            self.assertAlmostEqual(p[2], ground(-300.0, 0.0) + 6.0, delta=0.02)
        self.assertEqual(len(runs), 2, js)       # (one along each side; none across the deck's ends)
        for pts, nrm, closed, _f in runs:
            pts = np.asarray(pts)
            self.assertFalse(closed)
            self.assertGreater(float(np.ptp(pts[:, 1])), 60.0)
            self.assertLess(float(np.ptp(pts[:, 0])), 1.0)

    def test_no_deck_heights_is_todays_deck(self):
        out = self.decks(bridge_network(), [])
        self.assertEqual(list(out[10]), ["m"])
        self.assertEqual(len(out[1]), 0)

    def test_same_decks_whatever_the_order(self):
        a = self.decks(bridge_network(), self.lines())
        b = self.decks(list(reversed(bridge_network())), self.lines())
        self.assertEqual(np.asarray(a[0]).tobytes(), np.asarray(b[0]).tobytes())
        self.assertEqual(np.asarray(a[1]).tobytes(), np.asarray(b[1]).tobytes())

    def test_ground_end_meets_the_ground(self):
        V, T, K, F, D, feats, runs, MV, MT, MC, fallback, js = self.decks(bridge_network(), self.lines(z_end=10.4))
        V = np.asarray(V)
        y0 = -900.0 + 0.48 * 1800.0
        end = [p for p in V if abs(p[1] - y0) < 0.05 and abs(p[0] + 300.0) < 4.0]
        self.assertTrue(end)
        want = float(ground(-300.0, y0 - 0.5))
        for p in end:
            self.assertAlmostEqual(p[2], want, delta=0.02)

    def test_hidden_chunks_are_drawn_by_neither_mesh(self):
        import roadmesh
        c = {"m": "asphalt", "w": 7.0, "n": [[0.0, 0.0, 5.0], [20.0, 0.0, 5.0]], "deck": True, "fixed": True}
        self.assertIsNotNone(roadmesh.deck([dict(c)], (0.0, 0.0, 0.0)))
        self.assertIsNone(roadmesh.deck([dict(c, rs_hide=True)], (0.0, 0.0, 0.0)))
        self.assertEqual(roadmesh.parapet_runs([dict(c, rs_hide=True)]), [])
        self.assertEqual(roadmesh._shown([dict(c), dict(c, rs_hide=True)]), [dict(c)])


class CeilTest(unittest.TestCase):
    """M5 round 4 (BNE_ROADSYS=surface, earthfast 630): the ground under a deck at most at its soffit less 0.3 m
    (bridgerewrite/DESIGN.md G5), eased in from its free ends past the hand-over's own metres, a road under it and its
    lattice square kept; one value per point whatever the order of the decks; the drop as before where no deck is."""

    DECK = [[0.0, 0.0], [30.0, 0.0], [60.0, 0.0]]

    def ceil(self, decks, grounds=(), rails=()):
        e = _ends([(self.DECK, 5.0)], [([[-50.0, 0.0], [0.0, 0.0]], 5.0), ([[60.0, 0.0], [110.0, 0.0]], 5.0)] + list(grounds))
        return e, e.ceil([(np.asarray(p, np.float64), hw, d) for p, hw, d in decks],
                         [np.asarray(r, np.float64) for r in rails])

    def low(self, top=10.0, depth=1.2):
        return [[x, y, top] for x, y in self.DECK], 5.0, depth

    def test_under_a_low_deck_at_most_its_soffit_less_clearance(self):
        e, c = self.ceil([self.low()])
        x = np.array([30.0, 30.0, 3.0, 1.0, 7.0, 30.0, -3.0])
        y = np.array([0.0, 4.9, 0.0, 0.0, 0.0, 5.5, 0.0])
        got = c.ground(x, y, np.full(7, 10.0))
        want = [10.0 - 1.5, 10.0 - 1.5, 9.7, 10.0, 10.0 - 1.3, 10.0, 10.0]
        self.assertEqual(np.round(got, 9).tolist(), want)
        # (where no deck is: the drop alone, as before)
        np.testing.assert_array_equal(c.ground(x, y + 40.0, np.full(7, 10.0)), 10.0 - e.drops(x, y + 40.0))
        # (a deck high over its ground cuts nothing)
        _e, hi = self.ceil([self.low(top=30.0)])
        self.assertEqual(hi.ground(np.array([30.0]), np.array([0.0]), np.array([10.0])).tolist(), [10.0])

    def test_a_road_under_it_keeps_its_ground(self):
        _e, c = self.ceil([self.low()], grounds=[([[30.0, -40.0], [30.0, 40.0]], 3.0)])
        got = c.ground(np.array([30.0, 35.5, 36.5, 42.0]), np.array([1.0, 1.0, 1.0, 1.0]), np.full(4, 10.0))
        self.assertEqual(np.round(got, 9).tolist(), [10.0, 10.0, 9.5, 8.5])

    def test_a_narrow_roads_fill_does_not_stand_over_a_decks_end(self):
        # (Fort Pitt, 2026-12-26: a 3 m service road ending on the motorway's approach, its fill 4 m over the deck's end)
        x, y = np.array([0.0, 1.0, 1.0, 3.0, -1.0, 1.0]), np.array([0.0, 4.5, 0.0, 0.0, 0.0, 5.5])
        z = np.full(6, 14.0)
        _e, c = self.ceil([self.low()], grounds=[([[-2.0, -40.0], [-2.0, 0.0]], 1.5)])
        self.assertEqual(np.round(c.ground(x, y, z), 9).tolist(), [9.7, 9.7, 9.7, 9.7, 14.0, 14.0])
        # a road as wide as the deck across the approach keeps its ground, and the ground the deck meets stays as it was
        _e, c = self.ceil([self.low()], grounds=[([[-2.0, -40.0], [-2.0, 40.0]], 5.0)])
        self.assertEqual(c.ground(x[:3], y[:3], z[:3]).tolist(), [14.0] * 3)
        _e, c = self.ceil([self.low()])
        self.assertEqual(c.ground(x[:3], y[:3], np.full(3, 10.25)).tolist(), [10.25] * 3)

    def test_same_ground_whatever_the_order_of_the_decks(self):
        a = self.low()
        b = ([[20.0, -20.0, 9.0], [20.0, 20.0, 9.0]], 4.0, 0.8)
        rv = ([list(p) for p in reversed(a[0])], a[1], a[2])
        _e, c1 = self.ceil([a, b])
        _e, c2 = self.ceil([b, rv, a])
        g = np.mgrid[-10:70:0.5, -25:25:0.5].reshape(2, -1)
        z = np.full(g.shape[1], 12.0)
        self.assertEqual(c1.ground(g[0], g[1], z).tobytes(), c2.ground(g[0], g[1], z).tobytes())
        self.assertGreater(len(c1.input()), 100)

    def test_ground_cut_reads_the_cells_ceilings(self):
        """roadsys.ground_cut under surface: each point by its own map cell's ceiling (ceil_of_cell), the ground
        before the drop and the ceiling in, the lowering what it took off."""
        import roadsys
        _e, c = self.ceil([self.low()])

        class F:
            lat0 = lon0 = 0.0

            def geodetic_to_enu(self, la, lo, h):
                return np.asarray(lo, np.float64) * 1e5, np.asarray(la, np.float64) * 1e5, np.zeros(np.shape(la))
        try:
            with mock.patch.dict(os.environ, {"BNE_ROADSYS": "surface"}):
                importlib.reload(roadsys)
                self.assertTrue(roadsys.CEIL)
                with mock.patch.object(roadsys, "ceil_of_cell", lambda f, cf, k, box=None: c):
                    la = np.array([0.0, 0.0, 4e-4])
                    lo = np.array([3e-4, -3e-5, 3e-4])
                    z = np.full(3, 10.0)
                    got = roadsys.ground_cut(F(), None, la, lo, z)
                    self.assertEqual(np.round(got, 9).tolist(), [8.5, 10.0, 10.0])
                    self.assertEqual(np.round(roadsys.ground_lowering(F(), None, la, lo, z), 9).tolist(), [1.5, 0.0, 0.0])
        finally:
            importlib.reload(roadsys)

    def test_the_seat_is_one_plan_applied_alike(self):
        """(666) deckseat.Seat: the hand-over's plan (node -> raise) is what every reader gets: the terrain's final pass
        raises its lattice nodes by it in node order, a point reader the same at a node and on the terrain's own
        triangles between them (its diagonal by the global lattice parity); a failed plan: no seat; ground_cut adds it
        only for a pre with .seat."""
        import deckseat
        import heightmap
        import roadsys

        class F:
            lat0 = lon0 = 0.0

            def geodetic_to_enu(self, la, lo, h):
                return np.asarray(lo, np.float64) * 1e5, np.asarray(la, np.float64) * 1e5, np.asarray(h, np.float64)

            def enu_to_geodetic(self, x, y, h):
                return np.asarray(y, np.float64) / 1e5, np.asarray(x, np.float64) / 1e5, np.zeros(np.shape(x))
        st = deckseat.Seat.__new__(deckseat.Seat)
        st.s = float(heightmap.SQUARE)
        s = st.s
        r = {(3, 4): 0.2, (4, 4): 0.1}
        st.raises = lambda box: dict(r)
        # (at the nodes: their raise exactly; elsewhere none)
        e = np.array([3 * s, 4 * s, 9 * s]); n = np.array([4 * s, 4 * s, 9 * s])
        self.assertEqual(st.raise_at(e, n).tolist(), [0.2, 0.1, 0.0])
        # (between them: on the terrain's triangles, the diagonal by the parity of i + j)
        mid = st.raise_at(np.array([3.5 * s]), np.array([4.25 * s]))[0]
        self.assertTrue(0.0 < mid < 0.2, mid)
        # (the terrain's final pass: the nodes in its grid, in node order)
        u = np.zeros((3, 3))
        st.apply_grid(u, 3, 3, (0.0, 0.0, 10 * s, 10 * s))
        self.assertEqual(u.tolist(), [[0.0, 0.0, 0.0], [0.2, 0.1, 0.0], [0.0, 0.0, 0.0]])
        # (a failed plan: no seat)
        st.raises = lambda box: {}
        self.assertEqual(st.raise_at(e, n).tolist(), [0.0, 0.0, 0.0])
        # (ground_cut: a pre with .seat gets it, one without none)
        st.raises = lambda box: dict(r)
        pre = lambda a, b: np.zeros(np.shape(a))      # noqa: E731
        pre.seat = st
        try:
            with mock.patch.dict(os.environ, {"BNE_ROADSYS": "surface"}):
                importlib.reload(roadsys)
                with mock.patch.object(roadsys, "ceil_of_cell", lambda f, cf, k, box=None: None):
                    la, lo, z = np.array([4 * s / 1e5]), np.array([3 * s / 1e5]), np.array([10.0])
                    self.assertEqual(np.round(roadsys.ground_cut(F(), None, la, lo, z, None, pre), 9).tolist(), [10.2])
                    self.assertEqual(roadsys.ground_cut(F(), None, la, lo, z, None, lambda a, b: z).tolist(), [10.0])
        finally:
            importlib.reload(roadsys)

    def test_a_short_ceiling_answers_a_while_and_is_never_kept(self):
        import mapcells
        import roadsys
        e, _c = self.ceil([self.low()])
        calls = []

        def inputs(frame, cell_fn, keys, reg, view):
            calls.append(1)
            revisit.fault()             # (a short read)
            return [], []

        class F:
            lat0 = lon0 = 0.0

            def geodetic_to_enu(self, la, lo, h):
                return np.asarray(lo, np.float64) * 1e5, np.asarray(la, np.float64) * 1e5, np.zeros(np.shape(la))
        key = mapcells.CellKey(mapcells.ZOOM, 1, 1)
        roadsys._ceil_memo.clear()
        with mock.patch.object(roadsys, "ends_of_cell", lambda f, cf, k: e), \
                mock.patch.object(roadsys, "_decks_view", lambda f, gs: object()), \
                mock.patch.object(roadsys, "_ceil_inputs", inputs):
            for _ in range(3):
                with revisit.scope() as b:
                    roadsys.ceil_of_cell(F(), lambda k: [], key)
                self.assertFalse(b.complete, "every use of a short ceiling is short")
            self.assertEqual(len(calls), 1)
            with mock.patch.object(roadsys, "CEIL_SHORT_TTL_S", -1.0):
                roadsys.ceil_of_cell(F(), lambda k: [], key)
            self.assertEqual(len(calls), 2, "read again once its time is up")
        roadsys._ceil_memo.clear()

    def test_a_jobs_box_reads_one_ceiling_for_all_its_queries(self):
        """(wg1126) ground_cut with the job's box (a block's, a road tile's): every query's points inside it read the
        same ceiling, one per cell for the job, not one per query."""
        import mapcells
        import roadsys
        e, _c = self.ceil([self.low()])
        regs = []

        def inputs(frame, cell_fn, keys, reg, view):
            regs.append(reg)
            return [], []

        class F:
            lat0 = lon0 = 0.0

            def geodetic_to_enu(self, la, lo, h):
                return np.asarray(lo, np.float64) * 1e5, np.asarray(la, np.float64) * 1e5, np.zeros(np.shape(la))

            def enu_to_geodetic(self, e, n, h):
                return n / 1e5, e / 1e5, h

        key = mapcells.CellKey(mapcells.ZOOM, 1 << (mapcells.ZOOM - 1), (1 << (mapcells.ZOOM - 1)) - 1)
        la0, lo0, la1, lo1 = roadsys._cell_bounds(key)
        roadsys._ceil_memo.clear()
        try:
            with mock.patch.dict(os.environ, {"BNE_ROADSYS": "surface"}):
                importlib.reload(roadsys)
                roadsys._ceil_memo.clear()
                with mock.patch.object(roadsys, "ends_of_cell", lambda f, cf, k: e), \
                        mock.patch.object(roadsys, "ends_for_box", lambda f, cf, b: e), \
                        mock.patch.object(roadsys, "_decks_view", lambda f, gs: object()), \
                        mock.patch.object(roadsys, "ceil_reach", lambda cf, keys: 50.0), \
                        mock.patch.object(roadsys, "_ceil_inputs", inputs):
                    mid = (la0 + la1) / 2
                    box = (lo0 * 1e5 + 1.0, mid * 1e5 - 300.0, lo0 * 1e5 + 400.0, mid * 1e5 + 300.0)
                    for d in (2e-5, 5e-4, 1e-3):        # (three queries, their points far apart inside the box)
                        roadsys.ground_cut(F(), None, np.array([mid, mid + 1e-5]), np.array([lo0 + d, lo0 + d + 1e-5]),
                                           np.full(2, 5.0), box)
                    self.assertEqual(len(regs), 1, "one ceiling for the job's box")
                    roadsys.ground_cut(F(), None, np.array([mid, mid]), np.array([lo0 + 2e-5, lo0 + 6e-3]),
                                       np.full(2, 5.0), box)
                    self.assertEqual(len(regs), 2, "a point outside the box widens it: another read")
        finally:
            importlib.reload(roadsys)
            roadsys._ceil_memo.clear()

    def test_the_same_lambda_made_again_shares_its_tables(self):
        """(wg1126) _cells_for: each job's own `lambda key: md.cell(...)` reads the same store: one _Cells for them
        all (its tables converted once a process); another function or other closed-over values: its own."""
        import roadsys
        roadsys._cells_of.clear()
        stores = [object(), object()]

        def make(st):
            return lambda key: (st, key)
        a, b, c = make(stores[0]), make(stores[0]), make(stores[1])
        self.assertIs(roadsys._cells_for(a), roadsys._cells_for(b))
        self.assertIsNot(roadsys._cells_for(a), roadsys._cells_for(c))
        self.assertIsNot(roadsys._cells_for(a), roadsys._cells_for(lambda key: (stores[0], key)))
        roadsys._cells_of.clear()

    def test_projecting_many_lines_at_once_is_each_ones_projection(self):
        import geodesy
        import roadsys
        fr = geodesy.EnuFrame(39.28, -76.59)
        rng = np.random.default_rng(3)
        lls = [np.c_[-76.59 + rng.normal(0, 0.01, n), 39.28 + rng.normal(0, 0.01, n)] for n in (2, 7, 1, 40)]
        got = roadsys._to_frame_many(fr, lls)
        for ll, xy in zip(lls, got):
            e, n, _u = fr.geodetic_to_enu(ll[:, 1], ll[:, 0], np.zeros(len(ll)))
            self.assertEqual(xy.tobytes(), np.ascontiguousarray(np.column_stack((e, n)), np.float64).tobytes())

    def test_a_ceiling_reads_the_decks_near_the_points_asked(self):
        """(M5 r5) ground_cut asks each cell's ceiling for its points' box snapped out to CEIL_SNAP_M; the decks are
        read within the cell + 60 m and that box + ceil_reach (their chains alone solved: the whole cell's made the
        corpus' first visits x5-20 CPU), one ceiling per cell and box."""
        import mapcells
        import roadsys
        e, _c = self.ceil([self.low()])
        regs = []

        def inputs(frame, cell_fn, keys, reg, view):
            regs.append(reg)
            return [], []

        class F:
            lat0 = lon0 = 0.0

            def geodetic_to_enu(self, la, lo, h):
                return np.asarray(lo, np.float64) * 1e5, np.asarray(la, np.float64) * 1e5, np.zeros(np.shape(la))

            def enu_to_geodetic(self, e, n, h):
                return n / 1e5, e / 1e5, h

        key = mapcells.CellKey(mapcells.ZOOM, 1 << (mapcells.ZOOM - 1), (1 << (mapcells.ZOOM - 1)) - 1)
        la0, lo0, la1, lo1 = roadsys._cell_bounds(key)
        roadsys._ceil_memo.clear()
        try:
            with mock.patch.dict(os.environ, {"BNE_ROADSYS": "surface"}):
                importlib.reload(roadsys)
                roadsys._ceil_memo.clear()
                with mock.patch.object(roadsys, "ends_of_cell", lambda f, cf, k: e), \
                        mock.patch.object(roadsys, "ends_for_box", lambda f, cf, b: e), \
                        mock.patch.object(roadsys, "_decks_view", lambda f, gs: object()), \
                        mock.patch.object(roadsys, "ceil_reach", lambda cf, keys: 50.0), \
                        mock.patch.object(roadsys, "_ceil_inputs", inputs):
                    la = np.array([(la0 + la1) / 2, (la0 + la1) / 2 + 1e-5])
                    lo = np.array([lo0 + 2e-5, lo0 + 3e-5])
                    for _ in range(2):
                        roadsys.ground_cut(F(), None, la, lo, np.full(2, 5.0))
                    self.assertEqual(len(regs), 1, "one ceiling per cell and box")
                    x, y = lo * 1e5, la * 1e5
                    box = roadsys._snap_box(x, y)
                    self.assertTrue(box[0] <= x.min() and box[2] >= x.max() and box[1] <= y.min() and box[3] >= y.max())
                    self.assertEqual([v % roadsys.CEIL_SNAP_M for v in box], [0.0] * 4)
                    reg = regs[0]
                    self.assertEqual(reg[0], max(lo0 * 1e5 - 60.0, box[0] - 50.0))     # (the cell's own edge + 60 m)
                    self.assertEqual(reg[2], box[2] + 50.0)
                    self.assertEqual(reg[1], max(la0 * 1e5 - 60.0, box[1] - 50.0))
                    self.assertEqual(reg[3], min(la1 * 1e5 + 60.0, box[3] + 50.0))
                    roadsys.ceil_of_cell(F(), None, key)                # (no box: the whole cell, as before)
                    self.assertEqual(regs[-1], (lo0 * 1e5 - 60.0, la0 * 1e5 - 60.0, lo1 * 1e5 + 60.0, la1 * 1e5 + 60.0))
        finally:
            importlib.reload(roadsys)
            roadsys._ceil_memo.clear()

    def test_a_ceilings_reach_is_the_widest_structure_rounds(self):
        """ceil_reach: CEIL_EASE_M + 3.74 x the widest bridge's half width round the cell + CEIL_XY_TOL_M, less the
        parts' NEAR_M (their boxes come that near the asked box)."""
        import roads
        import roadsys

        class Sp:
            def __init__(self, w):
                self.width = w

        class Fe(list):
            ids = ["w1", "w2"]
        specs = {"a": [None, Sp(12.0)], "b": [Sp(18.0), None], "c": [None, None]}
        cells = {k: Fe([1, 2]) for k in specs}
        for k, f in cells.items():
            f.k = k
        with mock.patch.object(roadsys, "XSEC", False), \
                mock.patch.object(roads, "bridge_specs", lambda f: specs[f.k]):
            got = roadsys.ceil_reach(lambda k: cells[k], ["a", "b", "c"])
        self.assertAlmostEqual(got, roadsys.CEIL_EASE_M + 3.74 * 9.0 + roadsys.CEIL_XY_TOL_M - roads.NEAR_M)

    def test_the_ceiling_takes_a_short_chain_as_published(self):
        """(M5 r5) the ceiling's read (ChainView.parts_published: parts_todo retry=False) takes a part published short
        as it is, its note making the reader short; it never asks the chain to be solved again (every ceiling box
        asked a short chain again each PROFILE_RETRY_S: railramp's corpus visit solved 11 chains more)."""
        import threading
        import roads
        st = roads.BridgeProfiles.__new__(roads.BridgeProfiles)
        st.lock = threading.Lock()
        st.done = {("w1", 0): ("spec", np.zeros((2, 2)), np.zeros(2), 0.0)}
        st.__dict__["short"] = {("w1", 0): (1, 0)}
        st.__dict__["profile_retry"] = {("w1", 0): ("c", 0.0)}
        asked = []
        st._retry_due = lambda k: asked.append(k)
        st._part_id = lambda k: k[0]
        with mock.patch.object(roads.BridgeProfiles, "CANON_LOAD", False):
            with revisit.scope() as b:
                got = st.parts_todo([(("w1", 0), None, 0)], part_ids=True, retry=False)
            self.assertEqual([g[0] for g in got], [("w1", 0)])
            self.assertFalse(b.complete, "its reader is short")
            self.assertEqual(asked, [])
            st.parts_todo([(("w1", 0), None, 0)], part_ids=True)
            self.assertEqual(asked, [("w1", 0)], "the other readers ask it again as before")

    def test_the_ceiling_keeps_every_drawn_railways_ground(self):
        """(M5 r5) _ceil_rails: the floors' railways and every line railways draws on the ground (its "ground"
        pieces: a short tunnel mapped under a road bridge is drawn there with its collider; 0bff's 19 lips)."""
        import railways
        import roads
        import roadsys

        class Fe(list):
            pass
        f = Fe([1, 2, 3])
        floor = np.array([[0.0, 0.0], [1.0, 0.0]])
        short = [np.array([[0.0, 1.0], [0.0, 2.0]])]
        with mock.patch.object(roadsys, "_rails", lambda feats: [("r0", floor, 5.0)]), \
                mock.patch.object(roads, "_rail_drawn", lambda feats, i: i != 1), \
                mock.patch.object(railways, "_pieces", lambda feats, i: [("ground", short), ("bridge", [floor + i])]):
            got = roadsys._ceil_rails(f)
        self.assertEqual([g.tolist() for g in got], [floor.tolist(), short[0].tolist(), short[0].tolist()])

    def test_keyed_and_wired(self):
        self.assertGreaterEqual(revisit.ROADSYS_SURFACE_VERSION, 8)
        self.assertGreaterEqual(fast.MIN_VERSION, 632)
        bw = (HERE / "blockworker.py").read_text(encoding="utf-8")
        self.assertIn("_roadsys.DECKS_FN = lambda frame: _bridges(None, frame, _elev_stage1)", bw)


class SkewTest(unittest.TestCase):
    """(627) The deck-end skew under BNE_ROADSYS=surface: the hand-over's skewed ends, the ground roads cut along them."""

    def test_the_hand_overs_ends_skew_by_the_rule(self):
        if getattr(fast._ef, "VERSION", 0) < 627:
            self.skipTest("earthfast < 627")
        b = (np.array([[0.3, 0.2], [40.3, 0.2]]), 4.0)
        gnd = (np.array([[-40.0, 0.2], [0.3, 0.2]]), 4.0)
        road = (np.array([[-4.7, -43.10127], [45.3, 43.50127]]), 3.5)
        e = fast._ef.RoadsysEnds([b], [gnd, road], [], 1.0, [], [None])
        sk = e.skews()
        self.assertEqual(len(sk), 1)
        x, y, dx, dy = sk[0]
        self.assertAlmostEqual(x, 0.3)
        self.assertAlmostEqual(dx, 0.5, places=4)
        self.assertAlmostEqual(dy, 0.8660254, places=4)
        self.assertEqual(fast._ef.RoadsysEnds([b], [gnd, road], [], 1.0).skews(), [])     # (no skew asked: square)
        # the inventory's record of a square structure: square
        self.assertEqual(fast._ef.RoadsysEnds([b], [gnd, road], [], 1.0, [], [(0.0, 40.0, 1.0, 0.0)]).skews(), [])

    def test_a_ground_road_ending_at_a_skewed_end_takes_its_line(self):
        import roads
        import roadmesh
        g = {"m": "asphalt", "w": 7.0, "n": [[-40.0, 0.0, 5.0], [0.0, 0.0, 5.0]]}
        far = {"m": "asphalt", "w": 7.0, "n": [[-40.0, 30.0, 5.0], [0.0, 30.0, 5.0]]}
        chunks = [dict(g), dict(far)]
        roads._rs_skew_ground_ends(chunks, [(0.0, 0.0, -0.5, -0.8660254037844386)])
        self.assertEqual(chunks[0].get("rs_sk1"), [0.5, 0.866025])       # (to the chunk's left there: +y)
        self.assertNotIn("rs_sk1", chunks[1])
        got = roadmesh.ribbon_pairs([chunks[0]])
        r = got[0][0] if isinstance(got[0], tuple) and len(got[0]) == 2 else got[0]
        le, ri = r[0], r[1]
        # the ribbon's end row along the line: left 3.5 m up at x = 3.5 cot 60, right at -3.5 cot 60
        self.assertAlmostEqual(float(le[-1][0]), 3.5 * 0.5 / 0.8660254037844386, places=3)
        self.assertAlmostEqual(float(ri[-1][0]), -3.5 * 0.5 / 0.8660254037844386, places=3)



class KernelVersionTest(unittest.TestCase):
    """(753: QP_FORMAT 20, SQ_FORMAT 17; 748: handover.rs, the formats stay; 747: QP_FORMAT 19, SQ_FORMAT 16; 740: the ninth bridge batch, the formats stay; 729: QP_FORMAT 18, SQ_FORMAT 15; 717: QP_FORMAT 17; 711: QP_FORMAT 16, SQ_FORMAT 14; 710 after the road train's pictures, 709 after its drives: SQ_FORMAT 13; 708 the road train: QP_FORMAT 15, SQ_FORMAT 12; before it 694, Codex r252r; 697 after the tq265 friday merge with roads-worse-fix's 695) the heights and surface kernels need the native module of QP_FORMAT 11 (the landing's knot
    bounds) and R1: an R1-only build claimed 690. (tq259 r15: R2's qtaper, PIN_TAPER_KERNEL, cut.)"""

    def test_the_kernels_name_753(self):
        import grading
        import roadsys
        self.assertEqual((roadsys.HEIGHTS_KERNEL, roadsys.SURFACE_KERNEL, roadsys.STRUCTURES_KERNEL), (753, 753, 748))
        self.assertFalse(hasattr(grading, "PIN_TAPER_KERNEL"))
        self.assertFalse(hasattr(roadsys, "dig_taper"))


def _keep_blob(qs, cases=()):
    """(694, tq257) square.rs legacy_blob in Python, for fake tunnel_lines: qs [(feature, (x, y))]; cases [(x, own, me,
    arms)], own / an arm's mouths (fixed, built [end], mapped [end]), an arm (id, start, (out x, y), fin, fout, deck,
    reach, mouths)."""
    import struct

    def u(v):
        return struct.pack("<Q", int(v))

    def f(v):
        return struct.pack("<d", float(v))

    def end(e):
        fb = e[0].encode()
        return u(len(fb)) + fb + f(e[1][0]) + f(e[1][1])

    def mouths(m):
        fixed, built, mapped = m
        return (u(bool(fixed)) + u(len(built)) + b"".join(end(e) for e in built) + u(len(mapped))
                + b"".join(end(e) for e in mapped))
    b = b"RSKC" + u(len(qs)) + b"".join(end(q) for q in qs) + u(len(cases))
    for x, own, me, arms in cases:
        b += f(x) + mouths(own) + u(me) + u(len(arms))
        for aid, start, out, fin, fout, deck, reach, m in arms:
            b += u(aid) + u(int(start) | int(fin) << 1 | int(fout) << 2 | int(deck) << 3 | int(reach) << 4) + f(out[0]) + f(out[1])
            b += mouths(m)
    return b


NOM = (False, (), ())           # (no mouths)


def _arm(aid, deg, deck, m=NOM):
    import math
    r = math.radians(deg)
    return (aid, True, (math.cos(r), math.sin(r)), True, True, deck, deck, m)


class GroundStateMemoTest(unittest.TestCase):
    """(694, tq257, Codex r238b #6) The whole invariant: no memo of this module answers with another ground state's
    result. clear_memory lets go of EVERY module dict (a sweep: a memo added later and not let go fails here);
    set_ground_state always goes through it; each memo that reads the ground or the decks carries the state in its key
    (a result computed before a change and stored after it is under the old key)."""

    NOT_MEMOS = {"_sq_locks"}       # (one lock per square for single-flight builds: no answer kept in it)

    def _memos(self):
        import roadsys
        return sorted(k for k, v in vars(roadsys).items()
                      if isinstance(v, dict) and k.startswith("_") and not k.startswith("__") and k not in self.NOT_MEMOS)

    def test_clear_memory_and_set_ground_state_let_go_of_every_memo(self):
        import roadsys
        names = self._memos()
        for want in ("_squares", "_short_sq", "_pins", "_cells_of", "_run_memo", "_kept_memo", "_views", "_ceil_memo",
                     "_ends_memo", "_tops_memo"):
            self.assertIn(want, names)
        old = roadsys.GROUND_STATE
        try:
            for go in (roadsys.clear_memory, lambda: roadsys.set_ground_state(old),
                       lambda: roadsys.set_ground_state(("lids",))):
                for k in names:
                    getattr(roadsys, k)[("sentinel", k)] = "the last state's"
                go()
                self.assertEqual([k for k in names if getattr(roadsys, k)], [])
        finally:
            roadsys.set_ground_state(old)

    def test_the_same_box_reads_its_ramps_again_after_a_state_change(self):
        """_kept_near (surface pins' ramps) over a real DECKS_FN path at one box: the second query is a memo hit (the
        view not made again); a new ground state (a worker made again with lids) makes the view and the ramps again and
        answers with the new ones (693 kept _kept_memo by frame and box, _views by frame: the last state's ramps)."""
        import roadsys
        made = []

        class View:
            def __init__(self, dz):
                self.dz = dz

            def parts_published_short(self, cells, reg, m):
                return [("part", None, None, None, None)]

            def kept_of_part(self, key):
                return [(None, np.array([[54.0, 12.6], [54.0001, 12.6]]), np.array([0.0, 11.0]), self.dz, 30.0, 4.0)]

        def decks(frame):
            made.append(frame)
            return View(1.0 if roadsys.GROUND_STATE == () else 2.0)
        old = roadsys.GROUND_STATE
        box = (53.9999, 12.5999, 54.0001, 12.6001)
        try:
            roadsys.set_ground_state(())
            with mock.patch.object(roadsys, "DECKS_FN", decks):
                a = roadsys._kept_near(*box, lambda k: object())
                b = roadsys._kept_near(*box, lambda k: object())
                self.assertEqual(len(made), 1, "a memo hit")
                self.assertEqual([x[2] for x in a], [1.0])
                self.assertIs(a, b)
                roadsys.set_ground_state(("lids",))
                c = roadsys._kept_near(*box, lambda k: object())
                self.assertEqual(len(made), 2, "the view made again")
                self.assertEqual([x[2] for x in c], [2.0])
                self.assertTrue(all(k[-1] == ("lids",) for k in roadsys._kept_memo))
                self.assertTrue(all(k[-1] == ("lids",) for k in roadsys._views))
        finally:
            roadsys.set_ground_state(old)


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 694, "earthfast 694 (keep cases, one question per tunnel end) required")
class LegacyKeepTest(unittest.TestCase):
    """(694, tq257, Codex r238b #1 #3) The keep cases are the stored problem, resolved under the legacy flags in Rust (the
    active mouths first, then one matching per node). (tq259 round 14: no server code calls the native
    roadsys_pins_legacy any more: the record-built tunnels and the Python that asked the legacy question per tunnel end
    are gone. The native function stays compiled until a follow-up after the roadgen merge removes the native record
    code (a kernel change in files roadgen edits), so its two native-only tests stay with it; the tests of the deleted
    Python (_legacy_line / _legacy_run's need, one question per range, pins_near's legacy()) went with it.)"""

    def test_pins_legacy_resolves_the_keep_cases_under_the_flags(self):
        """Point 0: an own-stroke case by a built mouth (kw 0.9) and one by the mapped end of the same tunnel end (0.6):
        0.9 unflagged, 0.6 flagged. Points 1 / 2: Codex r238b #1's node, decks at 180 and 210 degrees, tunnel ta at 0
        (its built mouth at the node, no mapped end there) and tb at 5 (built and mapped there): the 180 deck is kept
        whatever is flagged; the 210 deck only while ta's mouth is there (693 kept 210 with tb when ta was flagged)."""
        A, TA, TB = ("a", (1.0, 2.0)), ("ta", (3.0, 4.0)), ("tb", (5.0, 6.0))
        qs = [A, TA, TB]
        arms = [_arm(1, 180.0, True), _arm(2, 210.0, True), _arm(3, 0.0, False, (False, [TA], [])),
                _arm(4, 5.0, False, (False, [TB], [TB]))]
        cases = [(0.0, (False, [A], []), 0, []), (0.0, (False, [], [A]), 0, []), (0.0, NOM, 0, arms), (0.0, NOM, 1, arms)]
        blob = _keep_blob(qs, cases)
        kws = [np.array([0.9, 0, 0]), np.array([0.6, 0, 0]), np.array([0, 0.5, 0]), np.array([0, 0, 0.7])]
        wf, dbase = np.ones(3), np.zeros(3)
        for fa in (False, True):
            for fta in (False, True):
                for ftb in (False, True):
                    flags = [fa, fta, ftb]
                    w, low = fast._ef.roadsys_pins_legacy(wf, dbase, 30.0, [], flags, kws, blob)
                    k = [0.6 if fa else 0.9, 0.5, 0.0 if fta else 0.7]
                    np.testing.assert_allclose(np.asarray(low), [1.0 - x for x in k], rtol=0, atol=1e-12, err_msg=str(flags))
                    np.testing.assert_array_equal(np.asarray(w), wf)
        with self.assertRaises(ValueError):         # (one flag per question, every byte read)
            fast._ef.roadsys_pins_legacy(wf, dbase, 30.0, [], [False, False], kws, blob)
        with self.assertRaises(ValueError):
            fast._ef.roadsys_pins_legacy(wf, dbase, 30.0, [], [False] * 3, kws, blob + b"\0")

    def test_legacy_low_is_each_ends_own_lows_brute_force(self):
        """(694, tq257, Codex r238b #4) roadsys_pins_legacy's low over random lines with no keep case, against the rule
        written out: the base lows (dbase) and each UNFLAGGED end's crossing lows over its range (dx) dig as one
        distance, each unflagged end's record mouths (dm) on their own, the larger; a flagged end's are gone (the
        recordless solve has neither), bit for bit."""
        rng = np.random.default_rng(2574)
        sm = lambda u: (lambda c: c * c * (3.0 - 2.0 * c))(np.clip(u, 0.0, 1.0))
        for trial in range(200):
            n = int(rng.integers(1, 6))
            nq = int(rng.integers(1, 5))
            qs = [("t%d" % i, (float(i), float(trial))) for i in range(nq)]
            hand_m = float(rng.choice([0.5, 20.0, 40.0]))
            vals = [0.0, 3.0, hand_m - 0.1, hand_m + 5.0, np.inf]
            dbase = rng.choice(vals, n)
            tuns = []
            for _ in range(int(rng.integers(0, 3))):
                q0, q1 = int(rng.integers(0, nq)), int(rng.integers(0, nq))
                tuns.append((int(rng.integers(0, 2)), q0, q1, np.full(n, 500.0)) + tuple(rng.choice(vals, n) for _ in range(4)))
            flags = [bool(rng.random() < 0.5) for _ in range(nq)]
            _w, low = fast._ef.roadsys_pins_legacy(np.ones(n), dbase, hand_m, tuns, flags, [], _keep_blob(qs, []))
            hm = max(hand_m, 1.0)
            lw = lambda d: np.where(np.isfinite(d), sm(1.0 - d / hm), 0.0)
            db, dm = dbase.copy(), np.full(n, np.inf)
            for _f, q0, q1, _dt, dm0, dm1, dx0, dx1 in tuns:
                for q, m, x in ((q0, dm0, dx0), (q1, dm1, dx1)):
                    if not flags[q]:
                        db, dm = np.minimum(db, x), np.minimum(dm, m)
            np.testing.assert_array_equal(np.asarray(low), np.maximum(lw(db), lw(dm)), err_msg=f"trial {trial}")


@unittest.skipUnless(fast.AVAILABLE, "earthfast required")
class SquarePinsTest(unittest.TestCase):
    """_square_pins / _square_pins_in / pins_near over one fake square, for real (tq259 round 14: the record-built
    tunnels are gone, so the square's lines are the plain 9-tuples dev has with BNE_ROADSYS_TUNNELS off; the earlier
    tests patched _square_pins whole and never reached this path, tq255: an unbound keeps there failed every pins query
    with the switch off). The tests of the switch's on side (the keep cases' questions, legacy(), the line outside the
    box asking nothing) went with the code they tested: that requirement no longer exists."""

    def _square_env(self):
        """A context running _square_pins / _square_pins_in for real over one fake square: one two-point line, z 0,
        low 0.2. The fake square has no tunnel_lines: reading it fails the test (no server code asks for it)."""
        import contextlib
        import roadsys
        lat0, lon0 = 40.0, -75.0
        fid, frame = roadsys.region(lat0, lon0)
        e, n, _ = frame.geodetic_to_enu(np.array([lat0, lat0]), np.array([lon0, lon0 + 0.0002]), 0.0)
        xy = np.column_stack((np.asarray(e), np.asarray(n)))
        one = np.ones(2)
        sq = (int(np.floor(xy[0, 0] / roadsys.SQUARE_M)), int(np.floor(xy[0, 1] / roadsys.SQUARE_M)))

        class Square:
            def __init__(self, q):
                self.q = tuple(q)

            def pins(self):
                if self.q != sq:        # (pins_near's box spans more squares: the line is the home square's)
                    return []
                return [("f1", xy, np.tile([1.0, 0.0], (2, 1)), one, one, 4.0, np.zeros(2), np.full(2, 0.2))]

            def info(self):
                return (0, "fake", 0)

        @contextlib.contextmanager
        def env():
            with mock.patch.dict(roadsys._pins, clear=True), \
                    mock.patch.object(roadsys, "square", lambda f, fr, q, *a, **k: Square(q)), \
                    mock.patch.object(fast._ef, "roadsys_squares_of_box", lambda box: [sq]), \
                    mock.patch.object(fast._ef, "roadsys_blend", lambda nb, pts, *a: np.zeros(len(pts))), \
                    mock.patch.object(roadsys, "_ramp_pins", lambda *a: []):
                yield
        return env, (lat0, lon0, fid, frame, sq)

    def test_square_pins_are_the_plain_lines(self):
        """The plain line: 11 items, no extra (no tunnel ranges, no keep cases), nothing raised (fill), and no
        exception (551fccf91 read an unbound keeps here: 62 of 65 gate places graded without pins)."""
        import roadsys
        env, (lat0, lon0, fid, frame, sq) = self._square_env()
        with env():
            got = roadsys._square_pins(fid, frame, sq, None, None)
        self.assertEqual(len(got), 1)
        self.assertEqual(len(got[0]), 11)
        np.testing.assert_allclose(got[0][8], [0.2, 0.2])
        np.testing.assert_allclose(got[0][9], [0.0, 0.0])
        np.testing.assert_allclose(got[0][10], [0.0, 0.0])

    def test_a_deck_end_under_other_decks_has_its_say(self):
        """A road onto its own deck that passes under other decks too (low 0.2) carries that on its own line, weight and
        all (profile_pin_field's qhold): a target a centimetre off its ground is still its ground's. Without it the
        street dug beside a deck's end near Pittsburgh ran 0.8 m deep across the lanes."""
        import roadsys
        env, (lat0, lon0, fid, frame, sq) = self._square_env()
        with env():
            kind = type(roadsys.square(fid, frame, sq))
            with mock.patch.object(kind, "ontos", lambda q: [np.array([1.0, 0.25]) for _ in q.pins()], create=True):
                got = roadsys.pins_near(lat0 - 0.0001, lon0 - 0.0001, lat0 + 0.0001, lon0 + 0.0003, 10.0, None,
                                        lambda a, b: np.full(np.shape(a), 0.05))
        self.assertEqual(len(got), 1)
        np.testing.assert_allclose(got[0][2], [-0.01, -0.01])
        np.testing.assert_allclose(got[0][5], [1.0, 1.0])
        np.testing.assert_allclose(got[0][8], [1.0, 0.5])

    def test_pins_near_through_the_squares(self):
        """pins_near over _square_pins for real: the line's own low (0.2 against a 5 m today: dz -1), no other
        argument (pins_near has no legacy parameter any more). Asserted on roadsys.pins_near's own answer, not on what
        it hands roadshape.pins_near (tq259 round 15, Codex r259o B2: roads-general-rule's pins_near body need not go
        through that helper; the contract is the targets the grading reads)."""
        import inspect
        import roadsys
        self.assertNotIn("legacy", inspect.signature(roadsys.pins_near).parameters)
        env, (lat0, lon0, fid, frame, sq) = self._square_env()
        with env():
            got = roadsys.pins_near(lat0 - 0.0001, lon0 - 0.0001, lat0 + 0.0001, lon0 + 0.0003, 10.0, None,
                                    lambda a, b: np.full(np.shape(a), 5.0))
        self.assertEqual(len(got), 1)
        np.testing.assert_allclose(got[0][2], [-1.0, -1.0])
        np.testing.assert_allclose(got[0][3], [5.0, 5.0])

    def test_ground_without_its_targets_is_let_go(self):
        """GitHub #1744, the road at two heights: a block made while a profile square could not be read stood at the old
        ground, and the next blocks took its chunks from the memory for good. It is let go and built again; one whose
        squares were whole is kept."""
        import blockworker
        import heightmap
        import roadsys
        env, (lat0, lon0, _fid, _frame, _sq) = self._square_env()

        def ask():
            return roadsys.pins_near(lat0 - 0.0001, lon0 - 0.0001, lat0 + 0.0001, lon0 + 0.0003, 10.0, None,
                                     lambda a, b: np.full(np.shape(a), 5.0))
        chunks, size = heightmap.ChunkCache(), 2 * heightmap.CHUNK
        ks = [k for _i, _j, k in heightmap.block_chunks(0, 0, size)]
        for k in ks + [(9, 9)]:
            chunks.put(k, np.zeros((heightmap.CHUNK, heightmap.CHUNK)))
        with env():
            n = roadsys.MISSED[0]
            self.assertTrue(ask())
            self.assertNotIn("seatComplete", blockworker.heights_whole({}, n, chunks, 0, 0, size))
            self.assertTrue(all(chunks.get(k) is not None for k in ks))
            with mock.patch.object(roadsys, "square", lambda *a, **k: None):
                roadsys._pins.clear()
                self.assertFalse(ask())
            info = blockworker.heights_whole({}, n, chunks, 0, 0, size)
            self.assertIs(info["seatComplete"], False)
            self.assertEqual(info["heightsMissed"], roadsys.MISSED[0] - n)      # (the reason its rebuild logs)
        self.assertTrue(all(chunks.get(k) is None for k in ks))
        self.assertIsNotNone(chunks.get((9, 9)))        # (another block's)

    def test_pins_near_raises_the_approaches_of_a_bridge_newer_than_its_survey(self):
        """(SQ_FORMAT 8) where a square's line is filled (RoadsysSquare.fills) the target is the profile's height also
        above today's ground; where it is not, a line above it still asks for nothing."""
        import roadsys
        env, (lat0, lon0, fid, frame, sq) = self._square_env()
        box = (lat0 - 0.0001, lon0 - 0.0001, lat0 + 0.0001, lon0 + 0.0003, 10.0, None,
               lambda a, b: np.full(np.shape(a), -5.0))
        with env():
            self.assertEqual(roadsys.pins_near(*box), [])
        with env():
            plain = roadsys.square

            def filled(*a, **k):
                q = plain(*a, **k)
                q.fills = lambda: [np.array([1.0, 0.5])] if q.pins() else []
                return q
            with mock.patch.object(roadsys, "square", filled):
                got = roadsys.pins_near(*box)
        self.assertEqual(len(got), 1)
        np.testing.assert_allclose(got[0][2], [5.0, 2.5])
        # (how far the ground takes the road's height over its whole width goes with the line, profile_pin_field's qflat)
        np.testing.assert_allclose(got[0][7], [1.0, 0.5])

    def test_pins_near_lowers_an_approach_the_plans_raised_too_high(self):
        """(GitHub #1457) where a filled line's road lies well under the plans' ground beside a cliff in it, that ground
        comes down to it, at most to the elevation; within OVER_PLAN_M, and with no cliff at hand (#1717: the deck comes
        up to an approach raised evenly), it stays the plans'. A line that is not filled, or that a floor digs, asks
        what it did."""
        import roadsys
        env, (lat0, lon0, fid, frame, sq) = self._square_env()

        def ask(today, fill, low=0.0, elev=-1.0, cliff=1.0):
            with env(), mock.patch.object(roadsys, "GROUND", lambda a, b: np.full(np.shape(a), elev)), \
                    mock.patch.object(roadsys, "_by_cliff", lambda a, b, t: np.full(len(t), cliff)):
                plain = roadsys.square

                def filled(*a, **k):
                    q = plain(*a, **k)
                    lines = [x[:7] + (np.full(2, low),) for x in q.pins()]
                    q.pins = lambda: lines
                    q.fills = lambda: [np.full(2, fill)] if lines else []
                    return q
                with mock.patch.object(roadsys, "square", filled):
                    return [list(x[2]) for x in roadsys.pins_near(lat0 - 0.0001, lon0 - 0.0001, lat0 + 0.0001, lon0 + 0.0003, 10.0,
                                                                  None, lambda a, b: np.full(np.shape(a), today))]
        self.assertEqual(ask(4.0, 1.0), [[-4.0, -4.0]])
        self.assertEqual(ask(4.0, 0.5), [[-2.0, -2.0]])
        self.assertEqual(ask(4.0, 1.0, elev=3.0), [[-1.0, -1.0]])      # (the elevation's own hill: only what they raised)
        self.assertEqual(ask(4.0, 1.0, elev=4.5), [])
        self.assertEqual(ask(4.0, 1.0, elev=np.nan), [])
        self.assertEqual(ask(0.3, 1.0), [])
        self.assertEqual(ask(4.0, 0.0), [])
        self.assertEqual(ask(4.0, 1.0, low=0.2), [[-0.8, -0.8]])
        self.assertEqual(ask(4.0, 1.0, cliff=0.0), [])
        self.assertEqual(ask(4.0, 1.0, cliff=0.5), [[-2.0, -2.0]])

    def test_a_cliff_in_the_plans_ground(self):
        """(GitHub #1457) _by_cliff: a step no road runs up reaches 30 m along the line either way and is gone at 40; an
        even slope, however long, is none."""
        import roadsys
        x = np.arange(0.0, 121.0)
        la, lo = 40.0 + x / 110574.0, np.full(len(x), -75.0)
        w = roadsys._by_cliff(la, lo, np.where(x <= 50.0, 218.0, 225.0))
        np.testing.assert_allclose(w[[9, 10, 15, 20, 50, 51, 81, 86, 91, 120]], [0, 0, 0.5, 1, 1, 1, 1, 0.5, 0, 0], atol=1e-3)
        self.assertFalse(roadsys._by_cliff(la, lo, 218.0 + 0.12 * x).any())
        self.assertFalse(roadsys._by_cliff(la, lo, np.where(x <= 50.0, 218.0, 218.9)).any())

    @unittest.skipUnless(hasattr(fast._ef, "PIN_FLAT"), "the compiled module predates it")
    def test_a_raised_approach_is_level_across_the_road(self):
        """(BNE_ROADSYS 19) _pin_field hands a raised line's flat over: ground that falls 7 % across the road ends level at
        the road's height; a line without it, or beside a raised one, keeps its crossfall."""
        import grading
        import geotiles
        g = grading._Planner.__new__(grading._Planner)
        g.frame = geotiles.WorldFrame(40.0, -75.0)
        x = np.array([0.0, 60.0])
        la, lo, _ = g.frame.enu_to_geodetic(x, np.zeros(2), 0.0)
        one = np.ones(2)
        pin = (np.asarray(la), np.asarray(lo), 5.0 * one, 10.0 * one, 8.0, one, one)
        e, n = np.array([30.0, 30.0]), np.array([6.0, -6.0])
        z = 10.0 - 0.07 * n
        pla, plo, _ = g.frame.enu_to_geodetic(e, n, 0.0)
        for pins, want in (([pin], [14.58, 15.42]), ([pin + (one,)], [15.0, 15.0])):
            with mock.patch.object(grading, "PROFILE_PINS", lambda *_a, _p=pins: _p):
                dz = g._pin_field(np.asarray(pla), np.asarray(plo), e, n, z)
            np.testing.assert_allclose(z + dz, want, atol=1e-4)

    @unittest.skipUnless(hasattr(fast._ef, "PIN_HOLD"), "the compiled module predates it")
    def test_a_dug_road_leaves_the_road_onto_the_bridge_over_it(self):
        """(BNE_ROADSYS 20, GitHub #1700) A road dug 5 m under a bridge: its side slope no longer runs on into the ground
        of the road leading onto that bridge (a hold line, weight 0, its hold in p[8]); without the line it does, and
        the dug road itself is as deep with it as without."""
        import grading
        import geotiles
        g = grading._Planner.__new__(grading._Planner)
        g.frame = geotiles.WorldFrame(40.0, -75.0)

        def line(x, y, dz, half, *rest):
            la, lo, _ = g.frame.enu_to_geodetic(np.array(x), np.array(y), 0.0)
            return (np.asarray(la), np.asarray(lo), np.full(2, dz), np.full(2, 10.0), half) + tuple(np.full(2, v) for v in rest)
        dug = line([0.0, 0.0], [-50.0, 50.0], -5.0, 5.0, 1.0, 1.0)
        onto = line([5.0, 60.0], [0.0, 0.0], 0.0, 6.0, 0.0, 0.0, 0.0, 1.0)
        e, n = np.array([8.0, 0.0]), np.zeros(2)
        pla, plo, _ = g.frame.enu_to_geodetic(e, n, 0.0)
        got = []
        for pins in ([dug], [dug, onto]):
            with mock.patch.object(grading, "PROFILE_PINS", lambda *_a, _p=pins: _p):
                got.append(g._pin_field(np.asarray(pla), np.asarray(plo), e, n, np.full(2, 10.0)))
        self.assertLess(got[0][0], -3.0)
        self.assertAlmostEqual(float(got[1][0]), 0.0, places=6)
        np.testing.assert_allclose([got[0][1], got[1][1]], -5.0, atol=0.05)

    @unittest.skipUnless(hasattr(fast._ef, "PIN_HOLD"), "the compiled module predates it")
    def test_raised_ground_ends_at_the_road_beside_it(self):
        """(BNE_ROADSYS 22, GitHub #1785) A ramp's ground raised 3 m, its side slope 12 m wide, and a motorway 11 m beside
        it that stays where it is: pins_near hands the motorway's line over too (no change, no weight), its lanes keep
        their height up to their edge; a street across the ramp is as without a line; with nothing raised no line comes."""
        import grading
        import roadsys
        lat0, lon0 = 40.0, -75.0
        fid, frame = roadsys.region(lat0, lon0)
        x0, y0, _ = (float(np.ravel(v)[0]) for v in frame.geodetic_to_enu(np.array([lat0]), np.array([lon0]), 0.0))

        def line(x, y, z, fill):
            xy = np.array([x, y], np.float64).T + [x0, y0]
            la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            one = np.ones(len(xy))
            return (xy, np.asarray(la), np.asarray(lo), z * one, 4.0, one, one, 0.0 * one, 0.0 * one, fill * one, 0.0 * one)
        ramp = line([0.0, 50.0, 100.0], [0.0, 0.0, 0.0], 13.0, 1.0)
        beside = line([-50.0, 50.0, 150.0], [11.0, 11.0, 11.0], 10.0, 0.0)
        across = line([50.0, 50.0], [4.0, 60.0], 10.0, 0.0)
        e, n = np.array([50.0, 50.0, 50.0]) + x0, np.array([0.0, 8.0, 11.0]) + y0
        pla, plo, _ = (np.asarray(v) for v in frame.enu_to_geodetic(e, n, 0.0))

        def moved(*lines):
            one = [True]        # (each line from one square of the region)

            def squares(*_a):
                return list(lines) if one and one.pop() else []
            with mock.patch.object(roadsys, "_square_pins", squares), mock.patch.object(roadsys, "KEEP_ON", False):
                pins = roadsys.pins_near(float(pla.min()), float(plo.min()), float(pla.max()), float(plo.max()), 28.0,
                                         None, lambda a, b: np.full(np.shape(a), 10.0))
            if not pins:
                return pins
            g = grading._Planner.__new__(grading._Planner)
            g.frame = frame
            with mock.patch.object(grading, "PROFILE_PINS", lambda *_a: pins):
                return g._pin_field(pla, plo, e, n, np.full(3, 10.0))
        alone = moved(ramp)
        self.assertGreater(alone[1], 1.0)
        both = moved(ramp, beside)
        self.assertAlmostEqual(float(both[0]), 3.0, places=3)
        self.assertLess(abs(float(both[1])), 0.1)
        self.assertLess(abs(float(both[2])), 0.01)
        np.testing.assert_allclose(moved(ramp, across), alone, atol=1e-9)
        self.assertEqual(moved(beside), [])

    @unittest.skipUnless(hasattr(fast._ef, "PIN_HOLD"), "the compiled module predates it")
    def test_a_spot_has_one_height_however_far_a_query_reads(self):
        """(GitHub #1785) A road dug 2 m with a wide road beside it that keeps its height here and changes 120 m on: that
        road's part in the ground is the same whether a query sees where it changes or not."""
        import grading
        import roadsys
        lat0, lon0 = 40.0, -75.0
        fid, frame = roadsys.region(lat0, lon0)
        x0, y0, _ = (float(np.ravel(v)[0]) for v in frame.geodetic_to_enu(np.array([lat0]), np.array([lon0]), 0.0))
        x = np.arange(-60.0, 261.0, 10.0)

        def line(y, z, half, low, fill):
            xy = np.column_stack((x + x0, np.full(len(x), y + y0)))
            la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            one = np.ones(len(x))
            return (xy, np.asarray(la), np.asarray(lo), z * one, half, one, one, 0.0 * one, low * one, fill * one, 0.0 * one)
        lines = [line(0.0, 8.0, 5.0, 1.0, 0.0), line(16.0, np.where(x > 120.0, 12.0, 10.0), 8.0, 0.0, 1.0)]
        n = np.arange(-4.0, 24.0, 2.0) + y0
        e = np.full(len(n), x0)
        pla, plo, _ = (np.asarray(v) for v in frame.enu_to_geodetic(e, n, 0.0))

        def ground(pad):
            one = [True]

            def squares(*_a):
                return lines if one and one.pop() else []
            with mock.patch.object(roadsys, "_square_pins", squares), mock.patch.object(roadsys, "KEEP_ON", False):
                pins = roadsys.pins_near(float(pla.min()), float(plo.min()), float(pla.max()), float(plo.max()), pad,
                                         None, lambda a, b: np.full(np.shape(a), 10.0))
            g = grading._Planner.__new__(grading._Planner)
            g.frame = frame
            with mock.patch.object(grading, "PROFILE_PINS", lambda *_a: pins):
                return g._pin_field(pla, plo, e, n, np.full(len(n), 10.0))
        near, far = ground(28.0), ground(200.0)
        np.testing.assert_allclose(near, far, atol=1e-9)
        self.assertAlmostEqual(float(near[2]), -2.0, places=3)      # (the dug road)
        self.assertLess(abs(float(near[10])), 0.01)                 # (the road beside it, on its line)

    def test_pin_field_swallows_no_roadsys_pins_error(self):
        """grading._pin_field catches every PROFILE_PINS exception (the player gets a world), logs it at ERROR once per
        type and records it in grading._PIN_FAILED: the hook a test reads. Over roadsys.pins_near on the real square
        path nothing is swallowed (551fccf91's UnboundLocalError was: that gate graded without pins)."""
        import logging
        import types
        import grading
        import roadsys
        env, (lat0, lon0, fid, frame, sq) = self._square_env()
        pins = lambda pl, a0, b0, a1, b1, pad: roadsys.pins_near(  # noqa: E731
            a0, b0, a1, b1, pad, None, lambda a, b: np.full(np.shape(a), 5.0))
        planner = types.SimpleNamespace(frame=frame)
        lat = np.array([lat0, lat0 + 0.00001])
        lon = np.array([lon0 + 0.0001, lon0 + 0.0001])
        with env(), mock.patch.object(grading, "PROFILE_PINS", pins), mock.patch.object(grading, "_PIN_FAILED", set()):
            with self.assertNoLogs("earthd.grading", level=logging.ERROR):
                got = grading._Planner._pin_field(planner, lat, lon, None, None, np.zeros(2))
            self.assertEqual(grading._PIN_FAILED, set())
        self.assertIsNotNone(got)

        # (the hook itself: a pins error is swallowed, logged and recorded)
        def boom(*a):
            raise UnboundLocalError("keeps")
        with mock.patch.object(grading, "PROFILE_PINS", boom), mock.patch.object(grading, "_PIN_FAILED", set()), \
                mock.patch.object(revisit, "fault", lambda *a, **k: None):
            with self.assertLogs("earthd.grading", level=logging.ERROR) as cm:
                self.assertIsNone(grading._Planner._pin_field(types.SimpleNamespace(frame=frame), lat, lon, None, None,
                                                              np.zeros(2)))
            self.assertEqual(grading._PIN_FAILED, {"UnboundLocalError"})
        self.assertIn("road profile pins failed", cm.output[0])

if __name__ == "__main__":
    unittest.main()
