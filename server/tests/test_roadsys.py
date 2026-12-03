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
import types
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

    def test_floor_points_are_the_decks_over_other_roads(self):
        """(M3) roadsys_floor_points: the motorway's floor over the street, on its own feature."""
        a = self.square(bridge_network())
        got = fast._ef.roadsys_floor_points([a], [-400.0, -100.0, -200.0, 100.0])
        self.assertTrue(any(f == "m" and abs(x + 300.0) < 1.0 and abs(y) < 1.0 for x, y, f in got), got)
        self.assertFalse(any(f != "m" for _x, _y, f in got))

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
        entry = (ll, arc, 2.0, 33.3, 5.0, "k", 0)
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
        blob = cdae.encode(np.vstack((p, floor)), np.vstack((tris, tris + len(p))), uvs=np.vstack((uv, uv)),
                           material=[roadmesh.DECK_TOP, roadmesh.DECK_SIDE], tri_materials=np.r_[mats * 0, mats])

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
                mock.patch.object(roadsys, "_decks_view", lambda f: object()), \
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
                        mock.patch.object(roadsys, "_decks_view", lambda f: object()), \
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
                        mock.patch.object(roadsys, "_decks_view", lambda f: object()), \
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



class DigTaperTest(unittest.TestCase):
    """(690, tq252 R2) a dig pin's own taper: its wall at most 8 % across (|dz| / 0.08), never under the plans' 12 m,
    at most DIG_MAX_M / 0.08; the query pad grows to that reach (each query box sees the same pins: no seams)."""

    def test_dig_taper(self):
        import roadsys
        got = roadsys.dig_taper(np.array([0.0, -0.5, -2.0, -4.0, -10.0, 3.0]))
        self.assertEqual(got.tolist(), [12.0, 12.0, 25.0, 50.0, 62.5, 37.5])
        self.assertEqual(roadsys.DIG_TAPER_MAX_M, 62.5)

    def test_dig_pins_carry_their_taper(self):
        import roadsys
        old = roadsys._square_pins
        self.addCleanup(setattr, roadsys, "_square_pins", old)
        la = np.linspace(40.0, 40.0005, 6)
        lo = np.full(6, -74.0)
        z = np.array([5.0, 5.0, 3.0, 3.0, 5.0, 5.0])
        line = (np.zeros((6, 2)), la, lo, z, 4.0, np.ones(6), np.ones(6), np.zeros(6), np.ones(6))
        roadsys._square_pins = lambda fid, frame, sq, cell_fn, ground_ll: [line]
        pins = roadsys.pins_near(40.0, -74.0, 40.0005, -74.0, 5.0, None, lambda a, b: np.full(len(a), 7.0))
        self.assertEqual(len(pins), 1)
        self.assertEqual(len(pins[0]), 8)
        self.assertEqual(pins[0][7].tolist(), roadsys.dig_taper(pins[0][2]).tolist())
        self.assertEqual(pins[0][7].tolist(), [25.0, 25.0, 50.0, 50.0, 25.0, 25.0])

    def test_pins_differing_in_taper_are_both_kept(self):
        import roadshape
        la = np.linspace(40.0, 40.0005, 3)
        lo = np.full(3, -74.0)
        base = (la, lo, np.full(3, -1.0), np.full(3, 7.0), 4.0, np.ones(3), np.ones(3))
        a = base + (np.full(3, 12.5),)
        b = base + (np.full(3, 20.0),)
        got = roadshape.pins_near([{"pins": [b, a, base]}], 40.0, -74.0, 40.0005, -74.0, 5.0)
        self.assertEqual(len(got), 3)
        self.assertEqual(repr(got), repr(roadshape.pins_near([{"pins": [a, base, b]}], 40.0, -74.0, 40.0005, -74.0, 5.0)))

    def test_pin_pad_covers_the_widest_dig(self):
        import grading
        import roadshape
        import roadsys
        with mock.patch.object(roadsys, "HEIGHTS", True), mock.patch.object(roadshape, "PROFILE_BUILT", False):
            self.assertEqual(grading.pin_pad(), roadsys.DIG_TAPER_MAX_M + roadshape.PIN_HALF_MAX_M + 1.0)
        with mock.patch.object(roadsys, "HEIGHTS", False):
            self.assertEqual(grading.pin_pad(), grading.PIN_TAPER_M + roadshape.PIN_HALF_MAX_M + 1.0)


class PinBoxTest(unittest.TestCase):
    """(694, Codex r252r P1) a point's pin change is a property of the point and the roads, not of the query box: a
    line whose visible part has no dig was dropped in a small box and kept in a larger one that saw its dig 250 m on,
    so the same point moved 4.27 m in one query and 0.0025 m in the other."""

    def _setup(self, shapes=None):
        """Lines (e, n, z) in the region's frame (default: two 400 m parallel lines 20 m apart, the first with a 5 m dig
        from 250 m on, the second dug 5 m all along; today 7 m), one square's."""
        import grading
        import roadsys
        fid, frame = roadsys.region(40.0, -74.0)
        e0, n0 = 100.0, 100.0
        if shapes is None:
            nk = 161                                    # 400 m at 2.5 m
            n = n0 + 2.5 * np.arange(nk)
            shapes = [(np.full(nk, e0 + de), n, np.where(n - n0 >= digfrom, 2.0, 7.0))
                      for de, digfrom in ((0.0, 250.0), (20.0, 0.0))]
        lines = []
        for e, n, z in shapes:
            nk = len(e)
            la, lo, _ = frame.enu_to_geodetic(e, n, 0.0)
            la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
            lines.append((np.stack([e, n], axis=1), la, lo, np.asarray(z, np.float64), 4.0, np.ones(nk), np.ones(nk),
                          np.zeros(nk), np.ones(nk)))
        sq = (int(e0 // roadsys.SQUARE_M), int(n0 // roadsys.SQUARE_M))
        old = roadsys._square_pins
        self.addCleanup(setattr, roadsys, "_square_pins", old)
        roadsys._square_pins = lambda f, fr, q, cell_fn, ground_ll: list(lines) if (f, tuple(q)) == (fid, sq) else []
        today = lambda a, b: np.full(len(a), 7.0)
        for patch in (mock.patch.object(roadsys, "HEIGHTS", True), mock.patch.object(roadsys, "KEEP_ON", False),
                      mock.patch.object(grading, "PROFILE_PINS",
                                        lambda pl, a, b, c, d, pad: roadsys.pins_near(a, b, c, d, pad, None, today))):
            patch.start()
            self.addCleanup(patch.stop)
        return frame, e0, n0

    def _field(self, frame, pe, pn, box):
        """The change at the points (pe, pn) asked with the query box (e0, n0, e1, n1) (its corners are points too,
        as a block's are)."""
        import grading
        from types import SimpleNamespace
        e = np.concatenate([np.asarray(pe, np.float64), [box[0], box[2]]])
        n = np.concatenate([np.asarray(pn, np.float64), [box[1], box[3]]])
        la, lo, _ = frame.enu_to_geodetic(e, n, 0.0)
        got = grading._Planner._pin_field(SimpleNamespace(frame=frame), np.asarray(la, np.float64),
                                          np.asarray(lo, np.float64), e, n, np.full(len(e), 7.0))
        return np.asarray(got if got is not None else np.zeros(len(e)), np.float64)[:len(pe)]

    def test_a_point_changes_alike_in_every_box(self):
        frame, e0, n0 = self._setup()
        pe, pn = np.array([e0, e0 + 10.0, e0 + 20.0]), np.array([n0 + 50.0, n0 + 50.0, n0 + 50.0])
        small = self._field(frame, pe, pn, (e0 - 5.0, n0 + 45.0, e0 + 25.0, n0 + 55.0))
        large = self._field(frame, pe, pn, (e0 - 5.0, n0 + 45.0, e0 + 25.0, n0 + 400.0))
        other = self._field(frame, pe, pn, (e0 - 200.0, n0 - 100.0, e0 + 25.0, n0 + 60.0))
        self.assertEqual(small.tobytes(), large.tobytes(), (small, large))
        self.assertEqual(small.tobytes(), other.tobytes(), (small, other))
        # (on the line without a dig here its own ground holds; the dug line's own 5 m dig)
        self.assertLess(abs(small[0]), 0.05)
        self.assertAlmostEqual(small[2], -5.0, places=3)

    def test_a_line_leaving_and_reentering_the_box_counts_once(self):
        """A U-shaped line (legs 30 m apart, its bottom 300 m on) seen as two runs in a small box is still one member:
        its nearest segment once, not each leg's (the far leg's 2 m dig pulled the near leg's 5 m)."""
        e0, n0 = 100.0, 100.0
        up = n0 + 2.5 * np.arange(121)
        e = np.concatenate([np.full(121, e0), e0 + 2.5 * np.arange(1, 12), np.full(121, e0 + 30.0)])
        n = np.concatenate([up, np.full(11, up[-1]), up[::-1]])
        z = np.concatenate([np.full(121 + 6, 2.0), np.full(5 + 121, 5.0)])
        frame, _, _ = self._setup([(e, n, z)])
        pe, pn = np.array([e0 + 12.0]), np.array([n0 + 50.0])
        a = self._field(frame, pe, pn, (e0 + 7.0, n0 + 45.0, e0 + 17.0, n0 + 55.0))
        b = self._field(frame, pe, pn, (e0 - 50.0, n0 - 50.0, e0 + 70.0, n0 + 450.0))
        self.assertEqual(a.tobytes(), b.tobytes(), (a, b))


class PinMissingTest(unittest.TestCase):
    """(tq259, Codex r252r2 finding 1 / r252r3) ONE rule for a pin knot: a knot with any non-finite input (today's
    height, the plans' height z, hand, low, fade w, share, or the dz they make) is MISSING: every value of it
    roadsys.MISSING_MARK, and the native field takes its two segments out of its member and nothing else (no fill from a
    neighbour: round 3's fill read a knot the query might not have clipped in, 1.25 m vs 0 m by the box)."""

    K = 80                              # (the bad knot: 200 m along a 400 m line dug 5 m all along)
    _setup = PinBoxTest._setup
    _field = PinBoxTest._field

    def _run(self, name=None, bad=None):
        import grading
        import roadsys
        e0, n0 = 100.0, 100.0
        nk = 161
        n = n0 + 2.5 * np.arange(nk)
        cols = {"z": np.full(nk, 2.0), "w": np.ones(nk), "share": np.ones(nk), "hand": np.zeros(nk), "low": np.ones(nk)}
        if name in cols:
            cols[name][self.K] = bad
        frame, _, _ = self._setup([(np.full(nk, e0), n, cols["z"])])
        fid = roadsys.region(40.0, -74.0)[0]
        xy, la, lo, z, half = roadsys._square_pins(fid, frame, (0, 0), None, None)[0][:5]
        line = (xy, la, lo, z, half, cols["w"], cols["share"], cols["hand"], cols["low"])
        roadsys._square_pins = lambda f, fr, q, cell_fn, ground_ll: [line] if (f, tuple(q)) == (fid, (0, 0)) else []
        tk = la[self.K]
        tv = np.nan if name is None else (bad if name == "today" else 7.0)
        today = lambda a, b: np.where(a == tk, tv, 7.0)
        patch = mock.patch.object(grading, "PROFILE_PINS",
                                  lambda pl, a, b, c, d, pad: roadsys.pins_near(a, b, c, d, pad, None, today))
        patch.start()
        self.addCleanup(patch.stop)
        # (beside the bad knot, in its two segments, and on the line far from it)
        yk = n0 + 2.5 * self.K
        pe = np.full(4, e0 + 1.0)
        pn = np.array([yk, yk + 1.25, yk - 1.25, n0 + 50.0])
        # (and the pins themselves, bit for bit: the knot's every value the missing knot's)
        la0, lo0, _ = frame.enu_to_geodetic(np.array([e0 - 5.0]), np.array([yk - 5.0]), 0.0)
        la1, lo1, _ = frame.enu_to_geodetic(np.array([e0 + 5.0]), np.array([yk + 5.0]), 0.0)
        pins = roadsys.pins_near(float(la0[0]), float(lo0[0]), float(la1[0]), float(lo1[0]), 80.0, None, today)
        self.assertEqual(len(pins), 1)
        blob = b"".join(np.asarray(v, np.float64).tobytes() for v in pins[0])
        return self._field(frame, pe, pn, (e0 - 5.0, yk - 5.0, e0 + 5.0, yk + 5.0)), blob, pins[0]

    def test_every_non_finite_input_is_a_missing_knot(self):
        import roadsys
        ref, rblob, pin = self._run()                   # (today NaN at the knot: a missing knot)
        self.assertTrue(np.isfinite(ref).all(), ref)
        # (beside the missing knot and in its two segments: the next segments' full dig (their foot at the knot
        # before or after, within the half width), never a notch toward 0)
        self.assertEqual(ref[0], -5.0, ref)
        self.assertEqual(ref[1], -5.0, ref)
        self.assertEqual(ref[2], -5.0, ref)
        self.assertAlmostEqual(ref[3], -5.0, places=3)
        # (the missing knot's every value is the one mark, its taper too: never read; its neighbours' finite)
        kk = int(np.flatnonzero(np.isnan(pin[2]))[0])
        mark = np.float64(roadsys.MISSING_MARK).tobytes()
        for c in (2, 3, 5, 6, 7):
            self.assertEqual(np.asarray(pin[c], np.float64)[kk].tobytes(), mark, c)
            self.assertEqual(int(np.isnan(np.asarray(pin[c], np.float64)).sum()), 1, c)
        for name in ("today", "z", "hand", "low", "w", "share"):
            for bad in (np.nan, np.inf, -np.inf):
                with self.subTest(name=name, bad=bad):
                    got, blob, _ = self._run(name, bad)
                    self.assertEqual(blob, rblob)
                    self.assertEqual(got.tobytes(), ref.tobytes(), (name, bad, got, ref))
        # (finite operands whose dz overflows (Codex r252r3: NaN dz then raised 'bad qtaper'): the same missing knot)
        for name, bad in (("hand", -1e308), ("low", 1e308)):
            with self.subTest(name=name, bad=bad):
                got, blob, _ = self._run(name, bad)
                self.assertEqual(blob, rblob)
                self.assertEqual(got.tobytes(), ref.tobytes())

    def _two_lines(self):
        """(tq259 r259) Line A dug 5 m all along and line B 6 m beside it (z 7 m: no dig), one square's; field(lines,
        tv, at_k) the change 10 m along from B's knot K (where a member's zero change at full weight holds its ground)
        with today tv at B's knot K (at_k: B's K by its lat/lon)."""
        import grading
        import roadsys
        e0, n0, nk = 100.0, 100.0, 161
        n = n0 + 2.5 * np.arange(nk)
        frame, _, _ = self._setup([(np.full(nk, e0), n, np.full(nk, 2.0)), (np.full(nk, e0 + 6.0), n, np.full(nk, 7.0))])
        fid = roadsys.region(40.0, -74.0)[0]
        a, b = roadsys._square_pins(fid, frame, (0, 0), None, None)
        bk = (float(b[1][self.K]), float(b[2][self.K]))
        state = {"tv": 7.0}
        today = lambda la, lo: np.array([state["tv"] if (x, y) == bk else 7.0 for x, y in zip(la, lo)], np.float64)
        patch = mock.patch.object(grading, "PROFILE_PINS",
                                  lambda pl, x0, y0, x1, y1, pad: roadsys.pins_near(x0, y0, x1, y1, pad, None, today))
        patch.start()
        self.addCleanup(patch.stop)
        yk = n0 + 2.5 * self.K
        pe, pn = np.array([e0 + 6.0, e0 + 4.5, e0 + 3.0]), np.full(3, yk + 10.0)

        def field(lines, tv=7.0):
            state["tv"] = tv
            roadsys._square_pins = lambda f, fr, q, cell_fn, ground_ll: list(lines) if (f, tuple(q)) == (fid, (0, 0)) else []
            return self._field(frame, pe, pn, (e0 - 5.0, yk - 5.0, e0 + 10.0, yk + 15.0))
        return a, b, nk, field

    @staticmethod
    def _at(ln, col, v, k):
        ln = list(ln)
        ln[col] = np.array(ln[col], np.float64)
        ln[col][k] = v
        return tuple(ln)

    VALUE_COLS = {"today": None, "lat": 1, "lon": 2, "z": 3, "share": 6}       # (a knot's value inputs)
    VOTE_COLS = {"w": 5, "hand": 7, "low": 8}                                  # (its membership inputs: could_dig)

    def _knock(self, field, line, name, bad, k):
        """The field with line's knot k missing input name (bad), line B the second line."""
        a, ln = line
        if name == "today":
            return field([a, ln], tv=bad)
        col = self.VALUE_COLS.get(name, self.VOTE_COLS.get(name))
        return field([a, self._at(ln, col, bad, k)])

    def test_membership_is_one_rule_for_every_missing_input(self):
        """(tq259, Codex r259 P2) ONE rule: a missing knot takes only its own two segments out; each knot votes for its
        line's membership by its OWN membership inputs (hand, low, w: could_dig), and a knot lacking one votes no,
        whichever it is. B's only knot that could dig is K, beside a dug line A:
        - a value input of K missing (today, lat, lon, z, share; NaN, +inf, -inf): K votes by its factors: B a member
          (held), K's segments out;
        - a membership input of K missing (hand, low, w): K votes no, whichever: B no member (alone), the same as K with
          a known zero factor and today missing (its segments out, no vote);
        - Codex r259's case (hand 0, low 0, w 1 at K: missing today kept B out, missing low brought B in, -4.999 vs
          -2.967 m): out whichever input is missing.
        Round 1 (could_dig "an unknown factor never rules out") let a missing membership input ADD a member."""
        import roadsys
        a, b, nk, field = self._two_lines()
        alone = field([a])
        hand1 = b[:7] + (np.ones(nk), b[8])               # (hand 1: no knot can dig: no member)
        self.assertEqual(field([a, hand1]).tobytes(), alone.tobytes())
        onlyk = self._at(hand1, 7, 0.0, self.K)            # (K alone could dig: a member, its ground held)
        held = field([a, onlyk], tv=np.nan)               # (the reference: K's today missing)
        self.assertGreater(float(held[0]), float(alone[0]) + 1.0, (held, alone))
        self.assertEqual(field([a, onlyk]).tobytes(), held.tobytes())     # (K holds 0 dz itself: the same field)
        novote = field([a, self._at(onlyk, 8, 0.0, self.K)], tv=np.nan)    # (K: low 0 known, today missing)
        self.assertEqual(novote.tobytes(), alone.tobytes())
        codex = self._at(self._at(hand1, 7, 0.0, self.K), 8, 0.0, self.K)    # (Codex r259: hand 0, low 0, w 1 at K)
        for bad in (np.nan, np.inf, -np.inf):
            for name in self.VALUE_COLS:
                with self.subTest(value=name, bad=bad):
                    self.assertEqual(self._knock(field, (a, onlyk), name, bad, self.K).tobytes(), held.tobytes())
                    self.assertEqual(self._knock(field, (a, hand1), name, bad, self.K).tobytes(), alone.tobytes())
                    self.assertEqual(self._knock(field, (a, codex), name, bad, self.K).tobytes(), alone.tobytes())
            for name in self.VOTE_COLS:
                with self.subTest(vote=name, bad=bad):
                    for ln in (onlyk, hand1, codex):
                        self.assertEqual(self._knock(field, (a, ln), name, bad, self.K).tobytes(), alone.tobytes())
        self.assertEqual(roadsys.could_dig([0.0, 1.0, 0.2, np.nan, np.nan, np.inf, 0.0], [1.0, 1.0, 0.0, 1.0, 0.0, 1.0, np.nan],
                                           [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]).tolist(),
                         [True, False, False, False, False, False, False])

    def test_membership_property_whichever_single_input_is_missing(self):
        """(tq259, Codex r259 P2) Property over random lines B (hand, low, w per knot from {0, 0.3, 1} x {0, 1} x {0, 0.5,
        1}, z 2 or 7 m) and every knot k near the point: the field with k missing ONE input equals, bit for bit, the
        reference made of finite factors only: a value input -> k's today missing (k votes by its factors); a
        membership input -> k's low 0 and today missing (k votes no). So the other knots' votes and segments never
        depend on which input of k went missing, and within each class nothing depends on which input it was."""
        a, b, nk, field = self._two_lines()
        rng = np.random.default_rng(259)
        for trial in range(6):
            hand = rng.choice([0.0, 0.3, 1.0], nk)
            low = rng.choice([0.0, 1.0], nk, p=[0.85, 0.15])
            w = rng.choice([0.0, 0.5, 1.0], nk)
            z = rng.choice([2.0, 7.0], nk, p=[0.3, 0.7])
            ln = (b[0], b[1], b[2], z, b[4], w, b[6], hand, low)
            for k in (self.K - 1, self.K, self.K + 1, self.K + 4):
                ka = self._at(ln, 1, ln[1][k], k)
                ref_v = field([a, ka], tv=np.nan) if k == self.K else None
                if k != self.K:     # (today's NaN is K's alone (_two_lines): the value reference by z's own NaN)
                    ref_v = field([a, self._at(ln, 3, np.nan, k)])
                ref_m = field([a, self._at(self._at(ln, 8, 0.0, k), 3, np.nan, k)])
                for name in list(self.VALUE_COLS) + list(self.VOTE_COLS):
                    if name == "today" and k != self.K:
                        continue
                    bad = (np.nan, np.inf, -np.inf)[(trial + k) % 3]
                    with self.subTest(trial=trial, k=k, name=name, bad=bad):
                        got = self._knock(field, (a, ln), name, bad, k)
                        ref = ref_m if name in self.VOTE_COLS else ref_v
                        self.assertEqual(got.tobytes(), ref.tobytes(), (name, got, ref))

    def test_a_point_changes_alike_in_every_box_whatever_is_missing(self):
        """(tq259, Codex r252r3 P1) The same points asked through different boxes take bit-identical changes with runs of
        missing knots anywhere (today or z missing, runs of 1 to 60 knots: longer than a small box's clip, a straight line
        and a U whose legs leave and re-enter the box; today's height steps 5 m every 20 knots, so the heights before and
        after a run differ): a missing knot's segments are out, nothing of it is read, so nothing depends on which knots
        a box clipped in. Codex's case: a run of missing heights, the point at the first segment back to valid ground,
        cut 1.25 m in a small box and 0 m in a larger one (round 3's fill took the height before the run)."""
        import roadsys
        e0, n0 = 100.0, 100.0
        rng = np.random.default_rng(259)
        up = n0 + 2.5 * np.arange(121)
        shapes = {
            "straight": (np.full(161, e0), n0 + 2.5 * np.arange(161)),
            "u": (np.concatenate([np.full(121, e0), e0 + 2.5 * np.arange(1, 12), np.full(121, e0 + 30.0)]),
                  np.concatenate([up, np.full(11, up[-1]), up[::-1]])),
        }
        checked = 0
        for name, (e, n) in shapes.items():
            nk = len(e)
            for trial in range(4):
                miss_t = np.zeros(nk, bool)
                miss_z = np.zeros(nk, bool)
                for _ in range(3):
                    s0 = int(rng.integers(2, nk - 30))
                    (miss_t if rng.random() < 0.6 else miss_z)[s0:s0 + int(rng.integers(1, 61))] = True
                miss_t[-2:] = miss_z[-2:] = False
                tv = 7.0 + 5.0 * ((np.arange(nk) // 20) % 2)
                z = np.where(miss_z, np.nan, np.where(np.arange(nk) % 40 < 25, tv - 5.0, tv))
                frame, _, _ = self._setup([(e, n, z)])
                fid = roadsys.region(40.0, -74.0)[0]
                ln = roadsys._square_pins(fid, frame, (0, 0), None, None)[0]
                hts = {(float(x), float(y)): (np.nan if m else float(h)) for x, y, m, h in zip(ln[1], ln[2], miss_t, tv)}
                import grading
                today = lambda la, lo, hts=hts: np.array([hts.get((x, y), 7.0) for x, y in zip(la, lo)])
                with mock.patch.object(grading, "PROFILE_PINS",
                                       lambda pl, a, b, c, d, pad, t=today: roadsys.pins_near(a, b, c, d, pad, None, t)):
                    # (points at the first and last knots of each missing run and the segments next to them)
                    ks = np.flatnonzero(miss_t | miss_z)
                    edge = np.unique(np.concatenate([ks[np.r_[True, np.diff(ks) > 1]] - 1, ks[np.r_[np.diff(ks) > 1, True]] + 1]))
                    edge = edge[(edge > 0) & (edge < nk - 1)]
                    pe = np.concatenate([e[edge] + 1.0, (e[edge] + e[edge - 1]) / 2 + 1.0, (e[edge] + e[edge + 1]) / 2 - 1.0])
                    pn = np.concatenate([n[edge], (n[edge] + n[edge - 1]) / 2, (n[edge] + n[edge + 1]) / 2])
                    ref = None
                    for v in range(len(pe)):
                        boxes = [(pe[v] - 3.0, pn[v] - 3.0, pe[v] + 3.0, pn[v] + 3.0),
                                 (pe[v] - 40.0, pn[v] - 2.0, pe[v] + 2.0, pn[v] + 70.0),
                                 (e0 - 60.0, n0 - 60.0, e0 + 90.0, n0 + 460.0)]
                        got = [self._field(frame, pe[v:v + 1], pn[v:v + 1], bx) for bx in boxes]
                        for g in got[1:]:
                            self.assertEqual(g.tobytes(), got[0].tobytes(), (name, trial, v, got))
                        checked += 1
                    # (and all the points in one small box round each: the same bits as each asked alone, largest box)
                    whole = self._field(frame, pe, pn, (e0 - 60.0, n0 - 60.0, e0 + 90.0, n0 + 460.0))
                    self.assertTrue(np.isfinite(whole).all())
        self.assertGreater(checked, 50)


class PinProducersTest(unittest.TestCase):
    """(tq259, Codex r252r3 P2) Every producer of pins marks a missing knot the same way and keeps the rest: a station
    without a blended height (roadsys_blend NaN) stays in its line (round 3 split the line there into two members), a
    kept ramp's knot without today's height is a missing knot in the ramp (round 3 dropped the whole ramp)."""

    def test_a_station_without_a_blended_height_is_a_missing_knot_like_a_missing_today(self):
        import grading
        import roadsys
        e0, n0, nk, K = 100.0, 100.0, 161, 80
        fid, frame = roadsys.region(40.0, -74.0)
        n = n0 + 2.5 * np.arange(nk)
        pts = np.ascontiguousarray(np.stack([np.full(nk, e0), n], axis=1))
        tans = np.ascontiguousarray(np.tile([0.0, 1.0], (nk, 1)))
        one = np.ones(nk)

        class Sq:
            def pins(self):
                return [("w1", pts, tans, one, one, 4.0, np.zeros(nk), one)]

            def info(self):
                return (0, 0, 0)
        state = {"blend": np.full(nk, 2.0), "tv": 7.0}
        la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
        tk = float(np.asarray(la)[K])
        today = lambda a, b: np.where(np.asarray(a) == tk, state["tv"], 7.0)
        sq = (int(e0 // roadsys.SQUARE_M), int(n0 // roadsys.SQUARE_M))
        for p in (mock.patch.object(roadsys, "square", lambda f, fr, q, c, g: Sq()),
                  mock.patch.object(roadsys, "TUNNELS", False), mock.patch.object(roadsys, "KEEP_ON", False),
                  mock.patch.object(roadsys, "HEIGHTS", True),
                  mock.patch.object(fast._ef, "roadsys_blend", lambda nb, p_, t_, f_, d_: state["blend"].copy()),
                  mock.patch.object(grading, "PROFILE_PINS",
                                    lambda pl, a, b, c, d, pad: roadsys.pins_near(a, b, c, d, pad, None, today))):
            p.start()
            self.addCleanup(p.stop)

        def run(blend, tv):
            state["blend"], state["tv"] = blend, tv
            roadsys._pins.clear()
            lines = roadsys._square_pins(fid, frame, sq, None, None)
            pe, pn = np.full(3, e0 + 1.0), n0 + 2.5 * K + np.array([0.0, 1.25, -1.25])
            f = PinBoxTest._field(self, frame, pe, pn, (e0 - 5.0, pn[0] - 5.0, e0 + 5.0, pn[0] + 5.0))
            return len(lines), f
        self.addCleanup(roadsys._pins.clear)
        nl, ref = run(np.full(nk, 2.0), np.nan)
        bz = np.full(nk, 2.0)
        bz[K] = np.nan
        nl2, got = run(bz, 7.0)
        self.assertEqual((nl, nl2), (1, 1))             # (one line: not split at the missing station)
        self.assertEqual(got.tobytes(), ref.tobytes(), (got, ref))
        self.assertEqual(ref.tolist(), [-5.0, -5.0, -5.0])

    def test_a_kept_ramp_keeps_its_other_knots(self):
        import roadsys
        nk = 21
        ll = np.ascontiguousarray(np.stack([40.0 + 2.5 / 110574.0 * np.arange(nk), np.full(nk, -74.0)], axis=1))
        arc = np.ascontiguousarray(2.5 * np.arange(nk))
        found = [(ll, arc, 2.0, 50.0, 4.0, "k", 0)]
        bad = float(ll[7, 0])
        today = lambda a, b: np.where(np.asarray(a) == bad, np.nan, 7.0)
        with mock.patch.object(roadsys, "_kept_near", lambda *a: found):
            got = roadsys._ramp_pins(39.9, -74.1, 40.1, -73.9, None, today)
            ok = roadsys._ramp_pins(39.9, -74.1, 40.1, -73.9, None, lambda a, b: np.full(len(a), 7.0))
        self.assertEqual(len(got), 1)
        mark = np.float64(roadsys.MISSING_MARK).tobytes()
        for c in (2, 3, 5, 6):
            self.assertEqual(np.asarray(got[0][c])[7].tobytes(), mark, c)
            self.assertEqual(np.delete(np.asarray(got[0][c]), 7).tobytes(), np.delete(np.asarray(ok[0][c]), 7).tobytes(), c)
        with mock.patch.object(roadsys, "_kept_near", lambda *a: found):
            self.assertEqual(roadsys._ramp_pins(39.9, -74.1, 40.1, -73.9, None, lambda a, b: np.full(len(a), np.nan)), [])

    def _square_run(self):
        """A one-line square through the REAL _square_pins_in (square and roadsys_blend mocked): run(pts, blend, tv)
        -> (lines, field beside knot K)."""
        import grading
        import roadsys
        e0, n0, nk, K = 100.0, 100.0, 161, 80
        fid, frame = roadsys.region(40.0, -74.0)
        n = n0 + 2.5 * np.arange(nk)
        base = np.ascontiguousarray(np.stack([np.full(nk, e0), n], axis=1))
        tans = np.ascontiguousarray(np.tile([0.0, 1.0], (nk, 1)))
        one = np.ones(nk)
        state = {"pts": base, "blend": np.full(nk, 2.0), "tv": 7.0, "seen": []}

        class Sq:
            def pins(self):
                return [("w1", state["pts"], tans, one, one, 4.0, np.zeros(nk), one)]

            def info(self):
                return (0, 0, 0)

        def blend(nb, p_, t_, f_, d_):
            state["seen"].append(np.asarray(p_).copy())
            if not np.isfinite(np.asarray(p_)).all():
                raise ValueError("a non-finite station reached the blend")
            return state["blend"][:len(p_)].copy() if len(p_) == nk else np.full(len(p_), 2.0)
        la, lo, _ = frame.enu_to_geodetic(base[:, 0], base[:, 1], 0.0)
        tk = float(np.asarray(la)[K])

        def today(a, b):
            a = np.asarray(a)
            if not np.isfinite(a).all():
                raise ValueError("Web Mercator: a non-finite latitude")
            return np.where(a == tk, state["tv"], 7.0)
        sq = (int(e0 // roadsys.SQUARE_M), int(n0 // roadsys.SQUARE_M))
        for p in (mock.patch.object(roadsys, "square", lambda f, fr, q, c, g: Sq()),
                  mock.patch.object(roadsys, "TUNNELS", False), mock.patch.object(roadsys, "KEEP_ON", False),
                  mock.patch.object(roadsys, "HEIGHTS", True), mock.patch.object(fast._ef, "roadsys_blend", blend),
                  mock.patch.object(grading, "PROFILE_PINS",
                                    lambda pl, a, b, c, d, pad: roadsys.pins_near(a, b, c, d, pad, None, today))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(roadsys._pins.clear)

        def run(pts=base, blend_z=None, tv=7.0):
            state["pts"], state["blend"], state["tv"] = pts, np.full(nk, 2.0) if blend_z is None else blend_z, tv
            roadsys._pins.clear()
            lines = roadsys._square_pins(fid, frame, sq, None, None)
            pe, pn = np.full(3, e0 + 1.0), n0 + 2.5 * K + np.array([0.0, 1.25, -1.25])
            f = PinBoxTest._field(self, frame, pe, pn, (e0 - 5.0, pn[0] - 5.0, e0 + 5.0, pn[0] + 5.0))
            return lines, f
        return run, base, nk, K

    def test_a_station_without_coordinates_is_a_missing_knot(self):
        """(tq259, Codex r259 P2) A station whose x or y is not finite is a missing knot like any other value: never an
        input of the square box, the blend, the region cut (round 2: ValueError in Web Mercator, the provider's
        fallback lost every pin of the query) or today's read; the line stays one, the field the missing-blend one's."""
        run, base, nk, K = self._square_run()
        bz = np.full(nk, 2.0)
        bz[K] = np.nan
        lines, ref = run(blend_z=bz)
        self.assertEqual(len(lines), 1)
        self.assertEqual(ref.tolist(), [-5.0, -5.0, -5.0])
        for c in (0, 1):
            for bad in (np.nan, np.inf, -np.inf):
                with self.subTest(col=c, bad=bad):
                    pts = base.copy()
                    pts[K, c] = bad
                    lines, got = run(pts)
                    self.assertEqual(len(lines), 1)               # (one line: not split, not dropped)
                    self.assertTrue(np.isnan(lines[0][1][K]) and np.isnan(lines[0][2][K]))
                    self.assertEqual(got.tobytes(), ref.tobytes(), (got, ref))
        # (at the line's ends: kept in place as missing knots, voting (r259b, Codex P2: ce76e7022 trimmed them))
        pts = base.copy()
        pts[0, 0] = pts[-1, 1] = np.nan
        lines, _ = run(pts)
        self.assertEqual((len(lines), len(lines[0][1])), (1, nk))
        self.assertEqual(np.flatnonzero(np.isnan(lines[0][1])).tolist(), [0, nk - 1])

    def test_a_station_far_out_of_its_square_is_a_missing_knot(self):
        """(tq259 adversarial pass) square.rs pins keeps a square's stations inside it and one 2.5 m step past: a station
        farther than roadsys.PIN_OUT_M out of its square is a missing knot like a NaN x, so a line's box spans at most
        3 x 3 squares (a finite 1e12 x asked ~5e8 squares of roadsys_squares_of_box at eed58e4a4; an infinite one
        OOM-killed 63231f7cc)."""
        import roadsys
        run, base, nk, K = self._square_run()
        real = fast._ef.roadsys_blend_squares
        asked = []

        def bounded(p):
            # (r259d: the squares read are the present stations' own (roadsys_blend_squares), each within PIN_OUT_M of
            # the square: never a far or non-finite point)
            p = np.asarray(p)
            asked.append(len(p))
            lo, hi = -roadsys.PIN_OUT_M, roadsys.SQUARE_M + roadsys.PIN_OUT_M
            if not (np.isfinite(p).all() and (p >= lo).all() and (p <= hi).all()):
                raise MemoryError("a point out of its square: %r" % (p,))
            return real(p)
        bz = np.full(nk, 2.0)
        bz[K] = np.nan
        with mock.patch.object(fast._ef, "roadsys_blend_squares", bounded):
            _lines, ref = run(blend_z=bz)
            for c in (0, 1):
                for bad in (1e12, -1e12, 1e308, roadsys.SQUARE_M + roadsys.PIN_OUT_M + 1.0):
                    with self.subTest(col=c, bad=bad):
                        pts = base.copy()
                        pts[K, c] = bad
                        lines, got = run(pts)
                        self.assertEqual(len(lines), 1)
                        self.assertTrue(np.isnan(lines[0][1][K]) and np.isnan(lines[0][2][K]))
                        self.assertEqual(got.tobytes(), ref.tobytes(), (got, ref))
            # (a station 2.5 m past the square's edge, as square.rs keeps one: present, the same bits as before)
            pts = base.copy()
            pts[K, 0] = -2.5
            lines, _ = run(pts)
            self.assertTrue(np.isfinite(lines[0][1][K]))
        self.assertTrue(asked)

    def test_built_vote_reads_membership_inputs_only(self):
        """(tq259 adversarial pass) P3b votes as roadsys.could_dig: a station lacking a MEMBERSHIP input (the solve's
        height, the ground's: dz; the fade) adds no movement, but one lacking only a VALUE input (here today's height qh,
        the conversion's NaN) is a missing knot that keeps its vote (eed58e4a4 dropped the approach: any missing votes no,
        unlike a square line's missing today)."""
        import roadshape
        import roadsys
        lift = np.zeros(60)
        lift[45] = 5.0
        y45 = 100.0 + 2.0 * 45
        real = roadsys.region(40.0, -74.0)[1]

        class Fr:
            def __getattr__(self, k):
                return getattr(real, k)

            def enu_to_geodetic(self, e, n, h):
                la, lo, hh = (np.array(v, np.float64) for v in real.enu_to_geodetic(e, n, h))
                if np.ndim(h) and np.any(np.asarray(h) != 0.0):
                    hh[np.abs(np.asarray(n) - y45) < 1e-9] = np.nan
                return la, lo, hh
        nk = 60
        xy = np.ascontiguousarray(np.stack([np.full(nk, 100.0), 100.0 + 2.0 * np.arange(nk)], axis=1))
        got = roadshape._built([], {}, [], [], [0, nk], 0, [(0, 0, -1, 1)], xy, 7.0 + lift, [4.0], Fr(),
                               lambda q: np.full(len(q), 7.0))
        got = _members(got)
        self.assertEqual(len(got), 1)                       # (a member: knot 45 votes by its dz and fade)
        dz = np.asarray(got[0][2])
        self.assertEqual(int(np.isnan(dz).sum()), 1)        # (knot 45 itself missing: its two segments out)
        self.assertEqual(self._built(lift=lift, ground_bad=(y45,))[0], [])     # (a membership input missing: votes no)

    def test_rounding_never_packs_a_non_finite_value(self):
        """(tq259, Codex r259 P2) roadsys.knots rounds first, then masks: a finite value that rounds to inf (1e308 to 4
        decimals) is a missing knot, MISSING_MARK in every value; round 2 packed a ramp's height inf with a live dz and
        fade (and an own pin's dz -inf from today 1e308)."""
        import roadsys
        nk = 21
        ll = np.ascontiguousarray(np.stack([40.0 + 2.5 / 110574.0 * np.arange(nk), np.full(nk, -74.0)], axis=1))
        found = [(ll, np.ascontiguousarray(2.5 * np.arange(nk)), 2.0, 50.0, 4.0, "k", 0)]
        bad = float(ll[7, 0])
        mark = np.float64(roadsys.MISSING_MARK).tobytes()
        for big in (1e308, -1e308):
            with self.subTest(big=big), mock.patch.object(roadsys, "_kept_near", lambda *a: found):
                got = roadsys._ramp_pins(39.9, -74.1, 40.1, -73.9, None, lambda a, b: np.where(np.asarray(a) == bad, big, 7.0))
                for c in (2, 3, 5, 6):
                    self.assertEqual(np.asarray(got[0][c])[7].tobytes(), mark, c)
                    self.assertEqual(int(np.isfinite(np.asarray(got[0][c])).sum()), nk - 1, c)
        ok, (v,) = roadsys.knots(np.ones(3, bool), (np.array([1.0, 1e308, np.nan]), 4))
        self.assertEqual(ok.tolist(), [True, False, False])
        self.assertEqual(v[1].tobytes(), mark)

    def test_a_half_width_that_places_nothing_is_no_line(self):
        """(tq259, Codex r259 P2) One rule (roadsys.half_ok: finite and >= 0) at every producer: a kept ramp, a square
        line (pins_near) and a P3b approach (test_built_*) with a NaN, infinite or negative half width are no line (P3b
        made NaN and +inf 15 m; a negative one aborted the whole native call)."""
        import roadsys
        nk = 21
        ll = np.ascontiguousarray(np.stack([40.0 + 2.5 / 110574.0 * np.arange(nk), np.full(nk, -74.0)], axis=1))
        for half in (np.nan, np.inf, -np.inf, -1.0):
            with self.subTest(half=half):
                self.assertFalse(roadsys.half_ok(half))
                found = [(ll, np.ascontiguousarray(2.5 * np.arange(nk)), 2.0, 50.0, half, "k", 0)]
                with mock.patch.object(roadsys, "_kept_near", lambda *a: found):
                    self.assertEqual(roadsys._ramp_pins(39.9, -74.1, 40.1, -73.9, None, lambda a, b: np.full(len(a), 7.0)), [])
        self.assertTrue(roadsys.half_ok(0.0) and roadsys.half_ok(4.0))

    def _built(self, ground_bad=(), zsol_bad=(), half=4.0, lift=None):
        """roadshape._built on one approach (60 knots 2 m apart, the solve 0.5 m over today's 7 m, or lift per knot),
        ground NaN at the stations in ground_bad, the solve NaN at the knots in zsol_bad."""
        import roadshape
        import roadsys
        frame = roadsys.region(40.0, -74.0)[1]
        nk = 60
        xy = np.ascontiguousarray(np.stack([np.full(nk, 100.0), 100.0 + 2.0 * np.arange(nk)], axis=1))
        zsol = np.full(nk, 7.5) if lift is None else 7.0 + np.asarray(lift, np.float64)
        zsol[list(zsol_bad)] = np.nan
        st = {}

        def ground(q):
            q = np.asarray(q, np.float64)
            st["q"] = q
            g = np.full(len(q), 7.0)
            for y in ground_bad:
                g[np.abs(q[:, 1] - y) < 1e-9] = np.nan
            return g
        got = roadshape._built([], {}, [], [], [0, nk], 0, [(0, 0, -1, 1)], xy, zsol, [half], frame, ground)
        return _members(got), st.get("q")

    def test_built_a_missing_station_is_the_same_knot_whichever_input(self):
        """(tq259, Codex r259 P2) P3b: a station without the solve's height and one without the ground's are the same
        missing knot, coordinates included (round 2 converted with the missing ground: NaN coordinates for one, finite
        for the other, and byte dedup kept both as two members, -3.000 vs -2.333 m): its lat/lon its geometry's at
        height 0, every value MISSING_MARK; one member after roadshape.pins_near's dedup."""
        import roadshape
        import roadsys
        pins_z, q = self._built(zsol_bad=(40,))
        dz = np.asarray(pins_z[0][2])
        self.assertTrue(np.isnan(dz).any())
        # (the stations the solve's NaN made missing: the ground NaN at exactly those)
        sl0 = len(q) - len(dz)
        ys = [float(q[sl0 + i, 1]) for i in np.flatnonzero(np.isnan(dz))]
        pins_g, _ = self._built(ground_bad=ys)
        self.assertEqual(len(pins_g), 1)
        for c in range(7):
            self.assertEqual(np.asarray(pins_g[0][c], np.float64).tobytes(), np.asarray(pins_z[0][c], np.float64).tobytes(), c)
        self.assertTrue(np.isfinite(np.asarray(pins_g[0][0])).all() and np.isfinite(np.asarray(pins_g[0][1])).all())
        recs = [{"pins": pins_g}, {"pins": pins_z}]
        la, lo = float(np.nanmean(pins_g[0][0])), float(np.nanmean(pins_g[0][1]))
        self.assertEqual(len(roadshape.pins_near(recs, la, lo, la, lo, 50.0)), 1)

    def test_built_membership_by_the_present_stations(self):
        """(tq259, Codex r259 P2) P3b's membership is could_dig's rule: the approach is pinned iff a PRESENT station moved
        (PIN_MIN_DZ_M); a missing one adds no movement whichever input it lacks (the solve's or the ground's), and never
        adds a member. A NaN / infinite / negative half width: no line."""
        lift = np.zeros(60)
        lift[45] = 5.0                       # (the one station that moves: knot 45, past the fine stations)
        full, q = self._built(lift=lift)
        self.assertEqual(len(full), 1)
        y45 = 100.0 + 2.0 * 45
        self.assertEqual(self._built(lift=lift, ground_bad=(y45,))[0], [])
        lz = lift.copy()
        lz[45] = np.nan
        self.assertEqual(self._built(lift=lz)[0], [])
        for half in (np.nan, np.inf, -1.0):
            with self.subTest(half=half):
                self.assertEqual(self._built(half=half)[0], [])


class PinVoteInvariantTest(unittest.TestCase):
    """(tq259 r259b, Codex 4 x P2) ONE invariant over every producer: a knot's vote depends only on its own membership
    inputs, and a missing (or unpackable) input of a knot removes only that knot's own segments. Enumerated whole, not
    by repro: the REAL _square_pins_in and pins_near (square and roadsys_blend mocked) for every station of a line and
    every way its knot can go missing (x, y non-finite or far out, no blended height, no today), the station the sole
    yes-vote or not, inside one region or across a region edge; the REAL roadshape._built for every station of an
    approach (its ground, its converted height or coordinates missing, its dz or height overflowing the packet), and
    the stated solve boundary (a non-finite knot of the solve's geometry: that approach has no stations)."""

    def _square(self, fid, frame, sq, lines, blend_of, gone=()):
        """run(variant) -> field at the points: lines [(feat, pts, low)], blend_of(feat, p) -> z; variant (kind, line
        index, station): 'x'/'y' (NaN), 'xinf', 'xfar', 'blend', 'today', 'blendk' (station: a list, each NaN blended,
        matched by its point), ('todayraise', line, station, exception class: today's read raises for any batch
        holding that station) or None (all finite); gone: squares not at hand (square() None, as a short read)."""
        import grading
        import roadsys
        state = {"var": None}

        class Sq:
            def pins(self):
                out = []
                for li, (feat, pts, low) in enumerate(lines):
                    nk = len(pts)
                    p = np.array(pts, np.float64)
                    v = state["var"]
                    if v is not None and v[1] == li:
                        k = v[2]
                        if v[0] == "x":
                            p[k, 0] = np.nan
                        elif v[0] == "y":
                            p[k, 1] = np.nan
                        elif v[0] == "xinf":
                            p[k, 0] = np.inf
                        elif v[0] == "xfar":
                            p[k, 0] = 1e12
                    tans = np.tile([0.0, 1.0], (nk, 1))
                    out.append((feat, np.ascontiguousarray(p), tans, np.ones(nk), np.ones(nk), 4.0, np.zeros(nk),
                                np.asarray(low, np.float64)))
                return out

            def info(self):
                return (0, 0, 0)
        blank = types.SimpleNamespace(info=lambda: (0, 0, 0), pins=lambda: [])
        miss = {}

        def blend(nb, p, t, feats, deck):
            z = np.asarray(blend_of(feats[0], np.asarray(p)), np.float64).copy()
            v = state["var"]
            if v is not None and v[0] == "blend" and feats[0] == lines[v[1]][0]:
                z[np.asarray(p)[:, 1] == lines[v[1]][1][v[2]][1]] = np.nan
            if v is not None and v[0] == "blendk" and feats[0] == lines[v[1]][0]:
                pp = np.asarray(p)
                for k in v[2]:
                    z[(pp[:, 0] == lines[v[1]][1][k][0]) & (pp[:, 1] == lines[v[1]][1][k][1])] = np.nan
            return z

        def today(a, b):
            a, b = np.asarray(a), np.asarray(b)
            assert np.isfinite(a).all() and np.isfinite(b).all()
            t = np.full(len(a), 7.0)
            if "ll" in miss:
                at = (a == miss["ll"][0]) & (b == miss["ll"][1])
                if "raise" in miss and at.any():
                    raise miss["raise"]("today not at hand")
                t[at] = np.nan
            return t
        def sqfn(f, fr, q, c, g):
            if tuple(q) in gone:
                revisit.fault(here=True)        # (as square() does for a short read)
                return None
            return Sq() if (f, tuple(q)) == (fid, sq) else blank
        for p in (mock.patch.object(roadsys, "square", sqfn),
                  mock.patch.object(roadsys, "TUNNELS", False), mock.patch.object(roadsys, "KEEP_ON", False),
                  mock.patch.object(roadsys, "HEIGHTS", True), mock.patch.object(fast._ef, "roadsys_blend", blend),
                  mock.patch.object(grading, "PROFILE_PINS",
                                    lambda pl, a, b, c, d, pad: roadsys.pins_near(a, b, c, d, pad, None, today))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(roadsys._pins.clear)

        def run(var, pe, pn):
            state["var"] = var
            miss.clear()
            if var is not None and var[0] in ("today", "todayraise"):
                k = lines[var[1]][1][var[2]]
                la, lo, _ = frame.enu_to_geodetic(np.array([k[0]]), np.array([k[1]]), 0.0)
                miss["ll"] = (round(float(np.asarray(la)[0]), 9), round(float(np.asarray(lo)[0]), 9))
                if var[0] == "todayraise":
                    miss["raise"] = var[3]
            roadsys._pins.clear()
            box = (float(np.min(pe)) - 5.0, float(np.min(pn)) - 5.0, float(np.max(pe)) + 5.0, float(np.max(pn)) + 5.0)
            return PinBoxTest._field(self, frame, pe, pn, box)
        return run

    def test_a_square_knot_missing_any_input_is_the_same_whatever_it_votes(self):
        """Codex r259b P2 1a: a line B beside a digging line A, B's only yes-vote at one station K (each K in turn,
        the ends included): K missing x, y, an infinite or far x, or its blended height is the field of K missing
        today (its segments out, its vote kept). ce76e7022 trimmed a missing-x END station from the packet, its vote
        lost: -4.985 vs -1.612 m."""
        import roadsys
        fid, frame = roadsys.region(40.0, -74.0)
        nk = 30
        n = 100.0 + 2.5 * np.arange(nk)
        a_pts = np.stack([np.full(nk, 100.0), n], axis=1)
        b_pts = np.stack([np.full(nk, 106.0), n], axis=1)
        pe, pn = np.array([106.0, 103.0, 106.0]), np.array([140.0, 140.0, 101.0])
        checked = 0
        for K in range(nk):
            low = np.zeros(nk)
            low[K] = 1.0
            run = self._square(fid, frame, (0, 0), [("A", a_pts, np.ones(nk)), ("B", b_pts, low)],
                               lambda f, p: np.full(len(p), 2.0 if f == "A" else 7.0))
            ref = run(("today", 1, K), pe, pn)
            for kind in ("x", "y", "xinf", "xfar", "blend"):
                with self.subTest(K=K, kind=kind):
                    got = run((kind, 1, K), pe, pn)
                    self.assertEqual(got.tobytes(), ref.tobytes(), (K, kind, got, ref))
                    checked += 1
            # (and B is a member by K's vote: without it, A alone)
            if K == 0:
                alone = run(("today", 1, K), pe, pn)
                self.assertTrue(np.any(ref != 0.0))
                run0 = self._square(fid, frame, (0, 0), [("A", a_pts, np.ones(nk))], lambda f, p: np.full(len(p), 2.0))
                self.assertNotEqual(run0(None, pe, pn).tobytes(), alone.tobytes())
        self.assertEqual(checked, 5 * nk)

    def _edge(self):
        """A line crossing a region edge (FRAME_Z 8: lon -73.125) and back: stations 0-1 and 3-9 west (this region),
        station 2 east (the other region's)."""
        import roadsys
        edge = -73.125
        fid, frame = roadsys.region(40.0, edge - 1e-5)
        x, y, _ = frame.geodetic_to_enu(40.0, edge, 0.0)
        x, y = float(x), float(y)
        xs = x + np.array([-1.0, -1.0, 0.3, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0])
        ys = y + 2.5 * np.arange(10)
        la, lo, _ = frame.enu_to_geodetic(xs, ys, 0.0)
        own = (roadsys._regions_of(np.asarray(la, np.float64), np.asarray(lo, np.float64)) == fid).tolist()
        self.assertEqual(own, [True, True, False] + [True] * 7)
        sq = (int(x // roadsys.SQUARE_M), int(y // roadsys.SQUARE_M))
        return fid, frame, sq, np.stack([xs, ys], axis=1), x, y

    def test_a_region_edge_clips_knots_never_members_or_votes(self):
        """Codex r259b P2 1b: across a region edge, each station K (each the sole yes-vote, or every station voting):
        K missing x, y or its height is the field of K not present: K missing today where K is this region's, the
        line as it is where K is the other region's (station 2). ce76e7022 cut the line into two members at the
        other region's station but joined them where its x went missing: -4.015 vs -5.000 m."""
        fid, frame, sq, pts, x, y = self._edge()
        nk = len(pts)
        own = [True, True, False] + [True] * 7
        pe, pn = np.array([x - 1.0, x - 2.0, x - 1.5]), np.array([y + 1.0, y + 6.0, y + 12.0])
        dig = lambda f, p: np.where(np.asarray(p)[:, 1] < y + 3.75, 2.0, 7.0)    # (the first stations dig)
        for vote in ("all", "one"):
            for K in range(nk):
                low = np.ones(nk) if vote == "all" else np.eye(nk)[K]
                run = self._square(fid, frame, sq, [("B", pts, low)], dig)
                ref = run(("today", 0, K) if own[K] else None, pe, pn)
                for kind in ("x", "y", "blend"):
                    with self.subTest(vote=vote, K=K, kind=kind):
                        got = run((kind, 0, K), pe, pn)
                        self.assertEqual(got.tobytes(), ref.tobytes(), (vote, K, kind, got, ref))

    def test_the_square_packet_keeps_every_station(self):
        """The packet is the whole line in place (a missing or other-region station MISSING_MARK in lat/lon and
        height), so its votes are every station's, the same with or without any station's coordinates."""
        import roadsys
        fid, frame, sq, pts, x, y = self._edge()
        nk = len(pts)
        self._square(fid, frame, sq, [("B", pts, np.ones(nk))], lambda f, p: np.full(len(p), 2.0))
        roadsys._pins.clear()
        got = roadsys._square_pins(fid, frame, sq, None, None)
        self.assertEqual(len(got), 1)
        la = got[0][1]
        self.assertEqual(len(la), nk)
        self.assertEqual(np.flatnonzero(np.isnan(la)).tolist(), [2])
        self.assertTrue(np.isnan(got[0][3][2]))
        self.assertEqual(len(got[0][8]), nk)

    def test_an_unavailable_square_takes_out_only_the_stations_that_read_it(self):
        """Codex r259c P2 1: a neighbour square not at hand (square() None, the scope faulted) is the field of exactly
        the stations whose own blend reads it (roadsys_squares_of_box of the point: x past 1750 m reads square (1, 0))
        missing, every other station and line as with it at hand. Line A (x 1700-1745, every station digging 5 m)
        never reads it; line B (x 1730-1770) crosses the band, voting not at all, everywhere, or at one station K
        (each in turn). a0c0d7c66 returned None for the whole square: A's -5 m cut lost (Codex: one endpoint across
        the band made a separate line's cut vanish)."""
        import fast
        import roadsys
        fid, frame = roadsys.region(40.0, -74.0)
        ax = 1700.0 + 2.5 * np.arange(19)
        bx = 1730.0 + 2.5 * np.arange(17)
        a_pts = np.stack([ax, np.full(len(ax), 1000.0)], axis=1)
        b_pts = np.stack([bx, np.full(len(bx), 1006.0)], axis=1)
        # (r259d: the stations that READ (1, 0) are square.rs weights' (roadsys_blend_squares), not squares_of_box's)
        need = [k for k in range(len(bx)) if (1, 0) in [tuple(q) for q in fast._ef.roadsys_blend_squares(
            np.array([[float(bx[k]), 1006.0]]))[0]]]
        self.assertTrue(0 < len(need) < len(bx))
        self.assertFalse(any((1, 0) in [tuple(q) for q in r] for r in fast._ef.roadsys_blend_squares(a_pts)))
        pe, pn = np.array([1720.0, 1740.0, 1755.0, 1765.0]), np.array([1000.0, 1003.0, 1006.0, 1004.0])
        dig = lambda f, p: np.full(len(p), 2.0)
        votes = [("none", np.zeros(len(bx))), ("all", np.ones(len(bx)))] + [
            ("one%d" % K, np.eye(len(bx))[K]) for K in range(len(bx))]
        for name, low in votes:
            with self.subTest(vote=name):
                lines = [("A", a_pts, np.ones(len(ax))), ("B", b_pts, low)]
                ref = self._square(fid, frame, (0, 0), lines, dig)(("blendk", 1, need), pe, pn)
                got = self._square(fid, frame, (0, 0), lines, dig, gone={(1, 0)})(None, pe, pn)
                self.assertEqual(got.tobytes(), ref.tobytes(), (name, got, ref))
                self.assertAlmostEqual(got[0], -5.0, places=3)

    def test_a_zero_weight_square_at_a_band_edge_takes_out_no_station(self):
        """Codex r259d P2 1: at x = 1750 m (a band's edge) square.rs gives square (1, 0) weight exactly 0, so a line
        with stations at 1747.5, 1750, 1752.5 m reads (1, 0) only at 1752.5: (1, 0) not at hand is that one station
        missing (the field -5 m from the first segment), never also the 1750 m station (c502aaa55: 0 m)."""
        import fast
        import roadsys
        if not hasattr(fast._ef, "roadsys_blend_squares"):
            self.skipTest("earthfast roadsys_blend_squares (697 at the merge)")
        fid, frame = roadsys.region(40.0, -74.0)
        pts = np.array([[1747.5, 1000.0], [1750.0, 1000.0], [1752.5, 1000.0]])
        self.assertEqual([(1, 0) in [tuple(q) for q in r] for r in fast._ef.roadsys_blend_squares(pts)],
                         [False, False, True])
        pe, pn = np.array([1748.5]), np.array([1000.5])
        lines = [("A", pts, np.ones(3))]
        dig = lambda f, p: np.full(len(p), 2.0)
        ref = self._square(fid, frame, (0, 0), lines, dig)(("blendk", 0, [2]), pe, pn)
        got = self._square(fid, frame, (0, 0), lines, dig, gone={(1, 0)})(None, pe, pn)
        self.assertEqual(got.tobytes(), ref.tobytes(), (got, ref))
        self.assertAlmostEqual(float(got[0]), -5.0, places=3)

    def test_today_not_at_hand_at_one_square_station_takes_only_that_station(self):
        """Codex r259d P2 1 (square lines): today's read raising dem.DemUnavailable / netfetch.FetchError for any batch
        holding station K (each K of the sole yes-voting line B, ends included) is the field of K's today NaN (that
        station missing, its vote kept), the build faulted; c502aaa55 raised out of pins_near (blockworker dropped
        every pin of the query: an unrelated -5 m cut became 0 m)."""
        import dem
        import netfetch
        import roadsys
        fid, frame = roadsys.region(40.0, -74.0)
        nk = 12
        n = 100.0 + 2.5 * np.arange(nk)
        a_pts = np.stack([np.full(nk, 100.0), n], axis=1)
        b_pts = np.stack([np.full(nk, 106.0), n], axis=1)
        pe, pn = np.array([106.0, 103.0, 106.0]), np.array([120.0, 120.0, 101.0])
        checked = 0
        for K in range(nk):
            low = np.zeros(nk)
            low[K] = 1.0
            run = self._square(fid, frame, (0, 0), [("A", a_pts, np.ones(nk)), ("B", b_pts, low)],
                               lambda f, p: np.full(len(p), 2.0 if f == "A" else 7.0))
            ref = run(("today", 1, K), pe, pn)
            for kind in (dem.DemUnavailable, netfetch.FetchError):
                with self.subTest(K=K, kind=kind.__name__):
                    f0 = revisit.faults()
                    got = run(("todayraise", 1, K, kind), pe, pn)
                    self.assertGreater(revisit.faults(), f0)
                    self.assertEqual(got.tobytes(), ref.tobytes(), (K, got, ref))
                    checked += 1
        f0 = revisit.faults()
        run(None, pe, pn)
        self.assertEqual(revisit.faults(), f0)
        self.assertEqual(checked, 2 * nk)

    def test_today_not_at_hand_at_one_ramp_station_takes_only_that_station(self):
        """Codex r259d P2 1 (kept ramps): today's read raising for any batch holding ramp station K is exactly K's
        today NaN (MISSING_MARK in its values, every other station's bytes, the other ramp whole), the build faulted;
        c502aaa55 raised out of _ramp_pins."""
        import dem
        import netfetch
        import roadsys
        nk = 21
        ll = np.ascontiguousarray(np.stack([40.0 + 2.5 / 110574.0 * np.arange(nk), np.full(nk, -74.0)], axis=1))
        ll2 = np.ascontiguousarray(np.stack([ll[:, 0], np.full(nk, -74.0001)], axis=1))
        arc = np.ascontiguousarray(2.5 * np.arange(nk))
        found = [(ll, arc, 2.0, 50.0, 4.0, "k", 0), (ll2, arc, -1.0, 50.0, 4.0, "k", 1)]
        checked = 0
        for K in range(nk):
            bad = (float(ll[K, 0]), float(ll[K, 1]))

            def nan_today(a, b):
                a, b = np.asarray(a), np.asarray(b)
                return np.where((a == bad[0]) & (b == bad[1]), np.nan, 7.0)
            for kind in (dem.DemUnavailable, netfetch.FetchError):
                def raising(a, b, kind=kind):
                    a, b = np.asarray(a), np.asarray(b)
                    if np.any((a == bad[0]) & (b == bad[1])):
                        raise kind("today not at hand")
                    return np.full(len(a), 7.0)
                with self.subTest(K=K, kind=kind.__name__), mock.patch.object(roadsys, "_kept_near", lambda *a: found):
                    ref = roadsys._ramp_pins(39.9, -74.1, 40.1, -73.9, None, nan_today)
                    f0 = revisit.faults()
                    got = roadsys._ramp_pins(39.9, -74.1, 40.1, -73.9, None, raising)
                    self.assertGreater(revisit.faults(), f0)
                    self.assertEqual(len(got), 2)
                    self.assertEqual(len(got), len(ref))
                    for g, r in zip(got, ref):
                        for c in range(7):
                            self.assertEqual(np.asarray(g[c], np.float64).tobytes(), np.asarray(r[c], np.float64).tobytes(), c)
                    mark = np.float64(roadsys.MISSING_MARK).tobytes()
                    self.assertEqual(np.asarray(got[0][2])[K].tobytes(), mark)
                    checked += 1
        self.assertEqual(checked, 2 * nk)

    def test_a_non_finite_converted_coordinate_is_that_station_missing(self):
        """Codex r259c P2 1 (second probe): one station's converted latitude (or longitude) NaN with finite x/y is that
        station missing (the field of it missing today), never a raise in _regions_of that dropped every pin of the
        query (a0c0d7c66). Every station of B in turn, B voting at that station only or everywhere."""
        import roadsys
        fid, frame = roadsys.region(40.0, -74.0)
        nk = 12
        n = 100.0 + 2.5 * np.arange(nk)
        a_pts = np.stack([np.full(nk, 100.0), n], axis=1)
        b_pts = np.stack([np.full(nk, 106.0), n], axis=1)
        pe, pn = np.array([106.5, 103.0, 106.5]), np.array([111.0, 111.0, 101.0])     # (off every station)
        real = type(frame).enu_to_geodetic
        bad = {}

        def conv(self_, e, n_, h):
            la, lo, hh = (np.array(v, np.float64) for v in real(self_, e, n_, h))
            if bad and np.ndim(e):
                m = (np.asarray(e) == bad["p"][0]) & (np.asarray(n_) == bad["p"][1])
                (la if bad["c"] == "la" else lo)[m] = np.nan
            return la, lo, hh
        p = mock.patch.object(type(frame), "enu_to_geodetic", conv)
        p.start()
        self.addCleanup(p.stop)
        for vote in ("one", "all"):
            for K in range(nk):
                low = np.eye(nk)[K] if vote == "one" else np.ones(nk)
                run = self._square(fid, frame, (0, 0), [("A", a_pts, np.ones(nk)), ("B", b_pts, low)],
                                   lambda f, p_: np.full(len(p_), 2.0 if f == "A" else 7.0))
                ref = run(("today", 1, K), pe, pn)
                for c in ("la", "lo"):
                    with self.subTest(vote=vote, K=K, c=c):
                        bad.update(p=tuple(b_pts[K]), c=c)
                        try:
                            got = run(None, pe, pn)
                        finally:
                            bad.clear()
                        self.assertEqual(got.tobytes(), ref.tobytes(), (vote, K, c, got, ref))

    def test_p3b_a_ground_read_not_at_hand_takes_only_its_station(self):
        """Codex r259c P2 1 (P3b): the ground not at hand (dem.DemUnavailable, netfetch.FetchError) at one station is
        that station missing, exactly as a NaN ground there, every other station's bytes the finite approach's, and the
        build faulted (revisit: re-solved, never kept). a0c0d7c66's one ground call raised out of _built: the whole
        built profile dropped (roads.py: today's heights)."""
        import dem
        import netfetch
        import roadsys
        st = {}

        def ground(q):
            q = np.asarray(q)
            if "i" in st and np.any((q[:, 0] == st["p"][0]) & (q[:, 1] == st["p"][1])):
                if st["kind"] == "nan":
                    g = np.full(len(q), 7.0)
                    g[(q[:, 0] == st["p"][0]) & (q[:, 1] == st["p"][1])] = np.nan
                    return g
                raise st["kind"]("not at hand")
            return np.full(len(q), 7.0)
        pts = {}
        self._approach(ground=lambda q: (pts.__setitem__("q", np.array(q)), np.full(len(q), 7.0))[1])
        base = self._approach()
        nq = len(pts["q"])
        checked = 0
        for i in range(0, nq, 5):
            st.update(i=i, p=tuple(pts["q"][i]), kind="nan")
            ref = self._approach(ground=ground)
            for kind in (dem.DemUnavailable, netfetch.FetchError):
                with self.subTest(i=i, kind=kind.__name__):
                    st["kind"] = kind
                    f0 = revisit.faults()
                    got = self._approach(ground=ground)
                    self.assertGreater(revisit.faults(), f0)
                    self.assertEqual(len(got), len(ref))
                    for g, r in zip(got, ref):
                        for c in range(7):
                            self.assertEqual(np.asarray(g[c], np.float64).tobytes(), np.asarray(r[c], np.float64).tobytes(), c)
                    checked += 1
        st.clear()
        f0 = revisit.faults()
        again = self._approach(ground=ground)
        self.assertEqual(revisit.faults(), f0)             # (every read at hand: no fault, the same bytes)
        self.assertEqual([np.asarray(p[2]).tobytes() for p in again], [np.asarray(p[2]).tobytes() for p in base])
        self.assertGreater(checked, 10)

    def _approach(self, frame=None, zsol=None, ground=None, xy=None, nk=60):
        import roadshape
        import roadsys
        fr = frame or roadsys.region(40.0, -74.0)[1]
        if xy is None:
            xy = np.ascontiguousarray(np.stack([np.full(nk, 100.0), 100.0 + 2.0 * np.arange(nk)], axis=1))
        z = np.full(nk, 7.5) if zsol is None else zsol
        g = ground or (lambda q: np.full(len(q), 7.0))
        return _members(roadshape._built([], {}, [], [], [0, nk], 0, [(0, 0, -1, 1)], xy, z, [4.0], fr, g))

    def test_p3b_every_station_missing_any_input_takes_only_itself(self):
        """Each station i of an approach (fine and knot stations): its ground NaN / +-inf, its converted height or
        latitude NaN, its converted height overflowing the packet (1e308): station i is MISSING_MARK in every value,
        its coordinates its geometry's at height 0, every other station's bytes the finite approach's."""
        import roadsys
        real = roadsys.region(40.0, -74.0)[1]
        base = self._approach()
        self.assertEqual(len(base), 1)
        n = len(base[0][2])
        mark = np.float64(roadsys.MISSING_MARK).tobytes()
        st = {}

        class Fr:
            def __getattr__(self, k):
                return getattr(real, k)

            def enu_to_geodetic(self, e, n_, h):
                la, lo, hh = (np.array(v, np.float64) for v in real.enu_to_geodetic(e, n_, h))
                if np.ndim(h) and np.any(np.asarray(h) != 0.0) and "i" in st:
                    j = st["i"] + st["off"]
                    if st["kind"] == "qh":
                        hh[j] = np.nan
                    elif st["kind"] == "qhbig":
                        hh[j] = 1e308
                    elif st["kind"] == "qla":
                        la[j] = np.nan
                return la, lo, hh

        def ground(q):
            g = np.full(len(q), 7.0)
            if st.get("kind") in ("gnan", "ginf", "gninf"):
                g[st["i"] + st["off"]] = {"gnan": np.nan, "ginf": np.inf, "gninf": -np.inf}[st["kind"]]
            return g
        # (the packet is the approach's stations from sl.start on: off maps a packet index to its ground read)
        st["off"] = 0
        probe = self._approach(ground=lambda q: (st.__setitem__("nq", len(q)), np.full(len(q), 7.0))[1])
        st["off"] = st["nq"] - len(probe[0][2])
        for i in range(0, n, 7):
            for kind in ("gnan", "ginf", "gninf", "qh", "qhbig", "qla"):
                with self.subTest(i=i, kind=kind):
                    st["i"], st["kind"] = i, kind
                    got = self._approach(frame=Fr(), ground=ground)
                    self.assertEqual(len(got), 1)
                    for c in (2, 3, 5, 6):
                        self.assertEqual(np.asarray(got[0][c])[i].tobytes(), mark, c)
                        self.assertEqual(np.delete(np.asarray(got[0][c]), i).tobytes(),
                                         np.delete(np.asarray(base[0][c]), i).tobytes(), c)
                    for c in (0, 1):
                        self.assertEqual(np.delete(np.asarray(got[0][c]), i).tobytes(),
                                         np.delete(np.asarray(base[0][c]), i).tobytes(), c)
                        self.assertTrue(np.isfinite(np.asarray(got[0][c])[i]))
            st.pop("i", None)

    def test_p3b_packet_overflow_never_vetoes_the_vote(self):
        """Codex r259b P2 3: the sole moving station's dz overflowing the packet (1e308: rounding to 4 decimals is inf)
        is a missing knot that KEEPS its vote, the same packet as its converted height overflowing (a value input):
        ce76e7022 vetoed the vote (rounded dz) while it measured movement unrounded: the approach gone, -4.630 vs
        -4.995 m beside it."""
        import roadsys
        real = roadsys.region(40.0, -74.0)[1]
        y45 = 100.0 + 2.0 * 45
        zsol = np.full(60, 7.0)
        zsol[45] = 1e308
        big_dz = self._approach(zsol=zsol)

        class Fr:
            def __getattr__(self, k):
                return getattr(real, k)

            def enu_to_geodetic(self, e, n, h):
                la, lo, hh = (np.array(v, np.float64) for v in real.enu_to_geodetic(e, n, h))
                if np.ndim(h) and np.any(np.asarray(h) != 0.0):
                    hh[np.asarray(n) == y45] = 1e308
                return la, lo, hh
        zsol2 = np.full(60, 7.0)
        zsol2[45] = 12.0
        big_qh = self._approach(frame=Fr(), zsol=zsol2)
        self.assertEqual((len(big_dz), len(big_qh)), (1, 1))
        for c in range(7):
            self.assertEqual(np.asarray(big_dz[0][c], np.float64).tobytes(), np.asarray(big_qh[0][c], np.float64).tobytes(), c)
        self.assertEqual(int(np.isnan(np.asarray(big_dz[0][2])).sum()), 1)
        # (a MEMBERSHIP input missing, not overflowing, still votes no: could_dig's rule)
        zsol[45] = np.nan
        self.assertEqual(self._approach(zsol=zsol), [])

    def test_p3b_solve_boundary_a_non_finite_knot_is_no_approach(self):
        """Codex r259b P2 2: an approach's knots are the solve's geometry (profile_solve read them, a missing ground at
        them fails the whole solve upstream): a non-finite knot or arc gives that approach no stations, stated in
        _built (ce76e7022: a NaN length's empty filter, the same outcome by accident), and another approach of the
        chain keeps its pins."""
        import roadshape
        import roadsys
        frame = roadsys.region(40.0, -74.0)[1]
        nk = 60
        xy1 = np.stack([np.full(nk, 100.0), 100.0 + 2.0 * np.arange(nk)], axis=1)
        xy2 = np.stack([np.full(nk, 300.0), 100.0 + 2.0 * np.arange(nk)], axis=1)
        calls = []
        real_st = roadshape._pin_stations
        lon1 = np.asarray(self._approach()[0][1]).max()

        def spy(xy, two):
            calls.append(np.asarray(xy).copy())
            return real_st(xy, two)
        for bad in (np.nan, np.inf, -np.inf, 1e308):
            with self.subTest(bad=bad), mock.patch.object(roadshape, "_pin_stations", spy):
                calls.clear()
                a = xy1.copy()
                a[40, 0] = bad
                allxy = np.ascontiguousarray(np.concatenate([a, xy2]))
                got = roadshape._built([], {}, [], [], [0, nk, 2 * nk], 0, [(0, 0, -1, 1), (0, 0, -1, 1)], allxy,
                                       np.full(2 * nk, 7.5), [4.0], frame, lambda q: np.full(len(q), 7.0))["pins"]
                self.assertEqual(len(got), 1)
                self.assertTrue(np.all(np.asarray(got[0][1]) > lon1))
                self.assertEqual(len(calls), 1)
                self.assertTrue(all(np.isfinite(c).all() for c in calls))


def _members(rec):
    """(tq259 r13 I1) A _built record's members as the field sees them: pins_near over the whole world (the presence
    and movement gates run on the merged member there, no longer in _built: its "pins" list every placed approach)."""
    import roadshape
    return roadshape.pins_near([rec], -89.0, -180.0, 89.0, 180.0, 0.0)


def _ref_pin_field(pxy, pz, qxy, qoff, cols, half, prm, qtaper=None, drop=()):
    """(tq259) A plain-Python earthfast pins.rs field_core (the same IEEE operations in the same order, sqrt correctly
    rounded in both): the missing-knot reference, knots in drop taking their two segments out explicitly."""
    import math

    def smooth(f):
        f = min(max(f, 0.0), 1.0)
        return f * f * (3.0 - 2.0 * f)

    def c01(v):
        return min(max(v, 0.0), 1.0)
    taper0, g0, g1 = prm[0], prm[1], prm[2]
    out = []
    for v in range(len(pxy)):
        px, py = float(pxy[v][0]), float(pxy[v][1])
        sw2 = swdz = wmax = 0.0
        for i in range(len(half)):
            ks = list(range(qoff[i], qoff[i + 1]))
            ok = [k not in drop for k in ks]
            own = qtaper is not None
            tmax = max([0.0] + [float(qtaper[k]) for k, o in zip(ks, ok) if o]) if own else 0.0
            xs = [float(qxy[k][0]) for k, o in zip(ks, ok) if o]
            ys = [float(qxy[k][1]) for k, o in zip(ks, ok) if o]
            reach = half[i] + (tmax if own else taper0)
            if not xs or px < min(xs) - reach or px > max(xs) + reach or py < min(ys) - reach or py > max(ys) + reach:
                continue
            best, bdz, bh, bw, bs, bt = math.inf, 0.0, 0.0, 0.0, 0.0, taper0
            for j in range(len(ks) - 1):
                if not (ok[j] and ok[j + 1]):
                    continue
                a, b = ks[j], ks[j + 1]
                s0x, s0y, s1x, s1y = float(qxy[a][0]), float(qxy[a][1]), float(qxy[b][0]), float(qxy[b][1])
                ex, ey = s1x - s0x, s1y - s0y
                l2 = ex * ex + ey * ey
                t = min(max(((px - s0x) * ex + (py - s0y) * ey) / l2, 0.0), 1.0) if l2 > 1e-12 else 0.0
                fx, fy = s0x + t * ex - px, s0y + t * ey - py
                d = math.sqrt(fx * fx + fy * fy)
                if d < best:
                    best = d
                    col = {c: (float(cols[c][a]), float(cols[c][b])) for c in ("dz", "h", "w", "s")}
                    bdz = col["dz"][0] + t * (col["dz"][1] - col["dz"][0])
                    bh = col["h"][0] + t * (col["h"][1] - col["h"][0])
                    bw = col["w"][0] + t * (col["w"][1] - col["w"][0])
                    bs = col["s"][0] + t * (col["s"][1] - col["s"][0])
                    if own:
                        bt = float(qtaper[a]) + t * (float(qtaper[b]) - float(qtaper[a]))
            tp, rch = (bt, half[i] + bt) if own else (taper0, reach)
            if not best < rch:
                continue
            wl = 1.0 if best <= half[i] else smooth(1.0 - (best - half[i]) / tp)
            residual = float(pz[v]) + (prm[3] if len(prm) == 4 else 0.0) - bh
            if len(prm) == 4:
                cr = 0.08 * best
                cl = -cr if residual < -cr else cr if residual > cr else residual
                bdz += cl - residual
            dh = abs(residual)
            wg = 1.0 if dh <= g0 else smooth(1.0 - (dh - g0) / (g1 - g0))
            w = wl * wg * c01(bw)
            if w > 0.0:
                wa = smooth(1.0 - best / rch) * wg * c01(bw) * c01(bs)
                w2 = wa * wa
                w8 = (w2 * w2) * (w2 * w2)
                w8 = (w8 * w8) * (w8 * w8)
                sw2 += w8
                swdz += w8 * bdz
                if w > wmax:
                    wmax = w
        out.append(swdz / sw2 * wmax if sw2 > 0.0 else 0.0)
    return np.array(out, np.float64)


def roadsys_region():
    import roadsys
    return roadsys.region(40.0, -74.0)[1]


class PinIdentityTest(unittest.TestCase):
    """(tq259 r259c, Codex P2 2) A member is identified and ordered by its SOURCE, never by its packet: two P3b approaches
    of one geometry are one member whichever of them misses which input (round 4 dedup by packet bytes: three records'
    members became two when the second took the first's hole, a point well away from it moved -1 vs -2 m), the same
    member count and the same field away from the hole, in every record order; a station missing the solve's height and
    one missing the ground's give the same identity. Kept ramps: ordered by their kept end, not by a hole's bytes."""

    def _built(self, e0, lift, ground_bad=(), zsol_bad=(), canon=None):
        import roadshape
        import roadsys
        frame = roadsys.region(40.0, -74.0)[1]
        nk = 60
        xy = np.ascontiguousarray(np.stack([np.full(nk, e0), 100.0 + 2.0 * np.arange(nk)], axis=1))
        zsol = np.full(nk, 7.0 + lift)
        zsol[list(zsol_bad)] = np.nan
        st = {}

        def ground(q):
            q = np.asarray(q, np.float64)
            st["q"] = q
            g = np.full(len(q), 7.0)
            for y in ground_bad:
                g[np.abs(q[:, 1] - y) < 1e-9] = np.nan
            return g
        got = roadshape._built([], {}, [], [], [0, nk], 0, [(0, 0, -1, 1)], xy, zsol, [4.0], frame, ground, canon)
        return got, st["q"], frame

    def _field(self, recs, frame, pe, pn):
        import grading
        import roadshape
        import roadsys
        with mock.patch.object(roadsys, "HEIGHTS", False), mock.patch.object(
                grading, "PROFILE_PINS", lambda pl, a, b, c, d, pad: roadshape.pins_near(recs, a, b, c, d, pad)):
            return PinBoxTest._field(self, frame, pe, pn, (pe[0] - 2.0, pn[0] - 2.0, pe[0] + 2.0, pn[0] + 2.0))

    def test_one_member_per_source_whichever_inputs_are_missing(self):
        import itertools
        import roadshape
        if getattr(fast._ef, "VERSION", 0) < 694:
            self.skipTest("earthfast 694")
        ref, q, frame = self._built(100.0, -1.0)
        yh = float(q[60, 1])                     # (the hole: one station mid-approach)
        far = (np.array([101.5]), np.array([float(q[120, 1])]))   # (beside both approaches, 20 m on from the hole)
        y_rec = self._built(103.0, -2.0, canon=[("y", False)])[0]      # (a second source 3 m over, its own deck end)
        la, lo, _ = frame.enu_to_geodetic(far[0], far[1], 0.0)
        la, lo = float(np.asarray(la)[0]), float(np.asarray(lo)[0])
        seen = set()
        # (a hole of either kind: the ground at one station, or the solve at knot 30 (its stations 20+ m from far))
        holes = {"none": {}, "ground": {"ground_bad": (yh,)}, "solve": {"zsol_bad": (30,)}}
        self.assertGreater(abs(far[1][0] - 160.0), 20.0)
        for ha, hb in itertools.product(holes, repeat=2):
            xa = self._built(100.0, -1.0, **holes[ha])[0]
            xb = self._built(100.0, -1.0, **holes[hb])[0]
            self.assertEqual(xa.get("pin_ids"), ref.get("pin_ids"))
            for perm in itertools.permutations([xa, xb, y_rec]):
                with self.subTest(ha=ha, hb=hb):
                    n = len(roadshape.pins_near(list(perm), la, lo, la, lo, 50.0))
                    f = self._field(list(perm), frame, *far)
                    seen.add((n, f.tobytes()))
        self.assertEqual(len(seen), 1, seen)
        self.assertEqual(next(iter(seen))[0], 2)

    def test_a_missing_solve_and_a_missing_ground_give_one_identity(self):
        got_z, q, _f = self._built(100.0, -1.0, zsol_bad=(30,))
        dz = np.asarray(got_z["pins"][0][2])
        ys = [float(q[i, 1]) for i in np.flatnonzero(np.isnan(dz))]
        self.assertTrue(ys)
        got_g = self._built(100.0, -1.0, ground_bad=ys)[0]
        full = self._built(100.0, -1.0)[0]
        self.assertEqual(got_z["pin_ids"], got_g["pin_ids"])
        self.assertEqual(got_z["pin_ids"], full["pin_ids"])
        self.assertEqual(len(got_z["pin_ids"]), len(got_z["pins"]))

    def _chain(self, decks, hole=None):
        """profile_chain (native solve) of one chain: decks [(part key, deck line (m, 2), deck height)], one ground road
        from (100, 100) east; hole: an x where the stations' ground read is NaN (never a solve knot's)."""
        import roadshape
        from types import SimpleNamespace
        fr = roadsys_region()
        spec = SimpleNamespace(cls="primary", link=False, width=8.0, kind="paved")
        gl = [np.array([[100.0, 100.0], [350.0, 100.0]])]
        st = {"calls": []}

        def ground(q):
            q = np.asarray(q, np.float64)
            st["calls"].append(q.copy())
            out = np.full(len(q), 7.0)
            if hole is not None and len(st["calls"]) > 1:
                out[np.abs(q[:, 0] - hole) < 1e-8] = np.nan
            return out
        store = SimpleNamespace(frame=fr, _ground=ground)
        parts = {k: (spec, np.asarray(ln, np.float64), np.full(len(ln), h + 7.0), None, 1) for k, ln, h in decks}
        with mock.patch.object(roadshape, "_ground_lines", return_value=gl):
            rec = roadshape.profile_chain(store, [k for k, _l, _h in decks], parts, {}, None)
        return rec["_built"], st["calls"], fr

    def _near(self, recs, fr, x):
        import grading
        import roadshape
        from types import SimpleNamespace
        e, n = np.array([x]), np.array([100.0])
        la, lo = (np.asarray(v, np.float64) for v in fr.enu_to_geodetic(e, n, 0.0)[:2])
        pins = roadshape.pins_near(recs, la[0], lo[0], la[0], lo[0], 50.0)
        with mock.patch.object(grading, "PROFILE_PINS", lambda *a: pins):
            f = grading._Planner._pin_field(SimpleNamespace(frame=fr), la, lo, e, n, np.full(1, 7.0))
        return len(pins), np.asarray(f, np.float64).tobytes()

    def test_two_chains_one_ground_road_are_two_members_whatever_is_missing(self):
        """Codex r259d P2 2: two chains (decks ('x', 0) 100 m and ('xx', 0) 130 m, both ending at (100, 100), heights 2
        and 4 m over the ground) each hang an approach off their own deck end onto ONE ground road: two members (two
        sources), whichever record misses its first station's ground, in either record order, the field 44.95 m on
        unchanged by the hole. c502aaa55: one id (the approach geometry), the least packet chose: +0.227 vs +0.467 m."""
        import itertools
        if getattr(fast._ef, "VERSION", 0) < 694:
            self.skipTest("earthfast 694")
        xa, calls_a, fr = self._chain([(("x", 0), [[0.0, 100.0], [100.0, 100.0]], 2.0)])
        xb, _c, _f = self._chain([(("xx", 0), [[-30.0, 100.0], [100.0, 100.0]], 4.0)])
        self.assertEqual((len(xa["pins"]), len(xb["pins"])), (1, 1))
        self.assertTrue(xa["pin_ids"] != xb["pin_ids"], "two chains, one id")
        knots = calls_a[0][:, 0]
        st = [x for x in calls_a[1][:, 0] if not np.any(np.abs(knots - x) < 1e-8)]
        hole = float(min(st))
        ha = self._chain([(("x", 0), [[0.0, 100.0], [100.0, 100.0]], 2.0)], hole)[0]
        hb = self._chain([(("xx", 0), [[-30.0, 100.0], [100.0, 100.0]], 4.0)], hole)[0]
        self.assertTrue(np.isnan(np.asarray(ha["pins"][0][2])).any() or (np.asarray(ha["pins"][0][2]) > 1e300).any())
        self.assertEqual(ha["pin_ids"], xa["pin_ids"])
        seen = set()
        for pair in ([xa, xb], [ha, xb], [xa, hb], [ha, hb]):
            for perm in itertools.permutations(pair):
                seen.add(self._near(list(perm), fr, 145.0))
        self.assertEqual(len(seen), 1, seen)
        self.assertEqual(next(iter(seen))[0], 2)
        # (each chain's own field differs from the two's: both members count)
        self.assertNotEqual(self._near([xa], fr, 145.0)[1], next(iter(seen))[1])
        self.assertNotEqual(self._near([xb], fr, 145.0)[1], next(iter(seen))[1])

    def test_a_deck_copy_under_two_keys_is_one_source_in_every_order(self):
        """Codex r259d P2 2 (copies): one deck published under two part keys (('x', 0) as drawn, ('x', 1) the other way
        round, a copy per cell), comp listing either first: the approach's id is the canonical (least key, its end in
        that copy's way round) and the owner the same keys; two such records, a station hole in either or neither, in
        every order: one member, the same field everywhere asked (the owner's solve digest picks the record, never
        a packet). c502aaa55 keyed the kept copy (comp's first): ('x', 1) end 0 and ('x', 0) end 1 differed."""
        import itertools
        if getattr(fast._ef, "VERSION", 0) < 694:
            self.skipTest("earthfast 694")
        fwd = [[0.0, 100.0], [50.0, 100.0], [100.0, 100.0]]
        dk = [(("x", 0), fwd, 2.0), (("x", 1), fwd[::-1], 2.0)]
        r1, calls, fr = self._chain(dk)
        r2 = self._chain(dk[::-1])[0]
        self.assertEqual(len(r1["pins"]), 1)
        self.assertEqual(r1["pin_ids"], r2["pin_ids"])
        self.assertTrue(r1["pin_ids"] == [repr(((repr(("x", 0)), 1),)).encode()], "not the canonical (least key, end)")
        self.assertEqual(r1["pin_owner"].split("|")[0], r2["pin_owner"].split("|")[0])
        knots = calls[0][:, 0]
        st = [x for x in calls[1][:, 0] if not np.any(np.abs(knots - x) < 1e-8)]
        hole = float(min(st))
        h1 = self._chain(dk, hole)[0]
        h2 = self._chain(dk[::-1], hole)[0]
        self.assertNotEqual(r1["pin_owner"], r2["pin_owner"])     # (two solves: the digest decides, not a packet)
        self.assertEqual(h1["pin_owner"], r1["pin_owner"])        # (a station hole is no part of the owner)
        for x in (120.0, 145.0):                                  # (20 m and more on from the hole)
            seen = set()
            for pair in ([r1, r2], [h1, r2], [r1, h2], [h1, h2]):
                for perm in itertools.permutations(pair):
                    seen.add(self._near(list(perm), fr, x))
            with self.subTest(x=x):
                self.assertEqual(len(seen), 1, seen)
                self.assertEqual({n for n, _f in seen}, {1})

    def test_pin_id_rules(self):
        """(tq259 r259d own adversarial pass) pin_id: a gap approach found from either deck end is one id (the sorted
        pair), a copy that runs the other way flips the end, the least key of a copy group whichever copy was kept,
        and a deck end's id never equals a gap's that contains it (a single source vs a pair)."""
        import roadshape
        canon = roadshape.pin_canon([[(("b", 1), False), (("a", 7), True)], [(("c", 0), False)]])
        self.assertEqual(canon, [(str(("a", 7)), True), (str(("c", 0)), False)])
        self.assertEqual(roadshape.pin_source(canon, 0, 0), (str(("a", 7)), 1))
        g01 = roadshape.pin_id(canon, (0, 1, 2 * 1 + 0, 2))
        g10 = roadshape.pin_id(canon, (1, 0, 2 * 0 + 1, 2))
        self.assertEqual(g01, g10)
        self.assertNotEqual(roadshape.pin_id(canon, (0, 1, -1, 1)), g01)
        self.assertNotEqual(roadshape.pin_id(canon, (0, 1, -1, 1)), roadshape.pin_id(canon, (0, 0, -1, 1)))
        self.assertEqual(roadshape.pin_id(None, (3, 1, -1, 0)), repr((("#3", 1),)).encode())

    def test_kept_near_keeps_each_kept_end_by_part_and_end(self):
        """Codex r259d P2 2 (kept ramps): _kept_near is one entry per kept end (part key, end), sorted by it, whatever
        their content: two ends with the same ramp (line, arc, dz, ramp, half) are two ramps, a part met from two cells
        once. c502aaa55 deduplicated by content (one ramp) and sorted by it."""
        import roadsys
        nk = 5
        ll = np.ascontiguousarray(np.stack([40.0 + 2.5 / 110574.0 * np.arange(nk), np.full(nk, -74.0)], axis=1))
        arc = np.ascontiguousarray(2.5 * np.arange(nk))
        kept = {("b", 0): [(1, ll, arc, 2.0, 50.0, 4.0)], ("a", 3): [(0, ll, arc, 2.0, 50.0, 4.0),
                                                                    (1, ll, arc, 2.0, 50.0, 4.0)]}

        class View:
            def parts_published_short(self, cells, reg, m):
                for k in (("b", 0), ("a", 3), ("a", 3)):
                    yield k, None, None, None, None

            def kept_of_part(self, k):
                return kept.get(k, ())
        roadsys._kept_memo.clear()
        self.addCleanup(roadsys._kept_memo.clear)
        with mock.patch.object(roadsys, "_decks_view", lambda fr: View()):
            got = roadsys._kept_near(39.9999, -74.0001, 40.0001, -73.9999, lambda k: None)
        self.assertEqual([(g[5], g[6]) for g in got], [(str(("a", 3)), 0), (str(("a", 3)), 1), (str(("b", 0)), 1)])

    def test_kept_ramps_order_by_their_kept_end(self):
        import roadshape
        import roadsys
        nk = 21
        ll = np.ascontiguousarray(np.stack([40.0 + 2.5 / 110574.0 * np.arange(nk), np.full(nk, -74.0)], axis=1))
        arc = np.ascontiguousarray(2.5 * np.arange(nk))
        found = [(ll, arc, -2.0, 50.0, 4.0, "a", 1), (ll, arc, -3.0, 50.0, 4.0, "b", 0)]
        out = []
        for bad in (None, 0, 1):
            calls = {"n": 0}

            def today(a, b):
                calls["n"] += 1
                t = np.full(len(a), 7.0)
                if bad is not None and calls["n"] == 1:
                    t[bad * nk + 0] = np.nan       # (a hole at the first knot of ramp `bad`)
                return t
            # (through the producer's own path: roadsys.pins_near, no square lines)
            with mock.patch.object(roadsys, "_kept_near", lambda *a: found), \
                    mock.patch.object(roadsys, "KEEP_ON", True), \
                    mock.patch.object(roadsys, "_square_pins", lambda *a: []):
                got = roadsys.pins_near(40.0, -74.0, 40.0, -74.0, 50.0, None, today)
            out.append([float(np.asarray(p[2])[1]) for p in got])      # (each ramp by its second knot's dz: present)
        self.assertEqual(out[0], out[1])
        self.assertEqual(out[0], out[2])
        ids = []
        with mock.patch.object(roadsys, "_kept_near", lambda *a: found):
            pins = roadsys._ramp_pins(39.9, -74.1, 40.1, -73.9, None, lambda a, b: np.full(len(a), 7.0), ids)
        self.assertEqual(len(ids), len(pins))
        self.assertEqual(len(set(ids)), 2)


class PinAntimeridianTest(unittest.TestCase):
    """(tq259 r259c, Codex P2 3, pre-existing) Longitude is compared as it is or a turn either way (roadsys.lon_in /
    lon_overlap) at pins_near's station clip, _box_out and blockworker._profile_pins' part filter: a square line just
    west of +180 pins a point just east of -180 (round 4: no pin in a one-point query, -5 m once the query held a point
    on the line), the same as the point asked at its longitude + 360; away from +-180 the raw compares' bits."""

    def test_a_line_across_the_antimeridian_pins_the_point(self):
        import grading
        import roadsys
        from types import SimpleNamespace
        if getattr(fast._ef, "VERSION", 0) < 694:
            self.skipTest("earthfast 694")
        fid, frame = roadsys.region(10.0, 179.9999)
        e1, n1, _ = frame.geodetic_to_enu(np.array([10.0]), np.array([179.99999]), 0.0)
        e1, n1 = float(e1[0]), float(n1[0])
        nk = 161
        n = n1 - 200.0 + 2.5 * np.arange(nk)
        e = np.full(nk, e1)
        la, lo, _ = frame.enu_to_geodetic(e, n, 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        self.assertTrue((lo > 179.9999).all() and (lo < 180.0).all())
        line = (np.stack([e, n], axis=1), la, lo, np.full(nk, 2.0), 4.0, np.ones(nk), np.ones(nk), np.zeros(nk),
                np.ones(nk))
        sq = (int(e1 // roadsys.SQUARE_M), int(n[80] // roadsys.SQUARE_M))
        today = lambda a, b: np.full(len(a), 7.0)
        for p in (mock.patch.object(roadsys, "_square_pins",
                                    lambda f, fr, q, c, g: [line] if (f, tuple(q)) == (fid, sq) else []),
                  mock.patch.object(roadsys, "HEIGHTS", True), mock.patch.object(roadsys, "KEEP_ON", False),
                  mock.patch.object(grading, "PROFILE_PINS",
                                    lambda pl, a, b, c, d, pad: roadsys.pins_near(a, b, c, d, pad, None, today))):
            p.start()
            self.addCleanup(p.stop)
        pe, pn = np.array([e1 + 3.42]), np.array([float(n[80])])
        qla, qlo, _ = frame.enu_to_geodetic(pe, pn, 0.0)
        qla, qlo = np.asarray(qla, np.float64), np.asarray(qlo, np.float64)
        self.assertLess(float(qlo[0]), -179.9999)                     # (the point east of -180)

        def field(lon):
            got = grading._Planner._pin_field(SimpleNamespace(frame=frame), qla, lon, pe, pn, np.full(1, 7.0))
            return np.asarray(got if got is not None else np.zeros(1), np.float64)
        west = field(qlo)
        turned = field(qlo + 360.0)
        self.assertEqual(west.tobytes(), turned.tobytes(), (west, turned))
        self.assertAlmostEqual(float(west[0]), -5.0, places=3)
        self.assertEqual(len(roadsys.pins_near(float(qla[0]), float(qlo[0]), float(qla[0]), float(qlo[0]), 28.0, None,
                                               today)), 1)

    def test_blockworker_keeps_a_part_across_the_antimeridian(self):
        """blockworker._profile_pins' part filter (P3b chains): a part just west of +180 is near a box just east of
        -180 (its chain asked), one 1 degree off is not."""
        import threading
        import blockworker
        import mapcells
        import roadshape
        import roadsys
        asked = []

        class St:
            region = 1
            lock = threading.Lock()

            def parts_todo(self, todo):
                asked.extend(k for k, _f, _i in todo)
        st = St()
        parts = [("near", None, 0, (10.0, 179.9999), (9.999, 179.9998, 10.001, 179.99999)),
                 ("far", None, 1, (10.0, 178.9), (9.999, 178.8, 10.001, 178.9))]
        with mock.patch.object(roadsys, "HEIGHTS", False), \
                mock.patch.object(blockworker, "_chain_store", lambda *a: types.SimpleNamespace(store_at=lambda la, lo: st)), \
                mock.patch.object(blockworker, "_cell_bridge_parts", lambda key: list(parts)), \
                mock.patch.object(mapcells, "cells_for_bbox", lambda *a, **k: ["k"]), \
                mock.patch.object(roadshape, "pins_near", lambda recs, *a: []):
            blockworker._profile_pins(None, 10.0, -179.99998, 10.0, -179.99998, 28.0)
        self.assertEqual(asked, ["near"])

    def test_away_from_the_antimeridian_the_raw_compare(self):
        import roadsys
        rng = np.random.default_rng(259)
        lo = np.concatenate([rng.uniform(-180.0, 180.0, 20000), [np.nan, np.inf, -np.inf, -180.0, 180.0, 0.0]])
        for _ in range(300):
            h0, h1 = np.sort(rng.uniform(-179.9, 179.9, 2))
            if rng.random() < 0.3:
                h1 = min(179.9, h0 + rng.uniform(0.0, 1e-3))
            raw = (lo >= h0) & (lo <= h1)
            self.assertEqual(roadsys.lon_in(lo, h0, h1).tobytes(), raw.tobytes())
            for a, b in zip(lo[:-6:200], lo[1:-6:200]):
                a, b = min(a, b), max(a, b)
                self.assertEqual(roadsys.lon_overlap(a, b, h0, h1), not (b < h0 or a > h1), (a, b, h0, h1))
        for a, b in ((np.nan, 1.0), (1.0, np.nan), (np.nan, np.nan)):
            self.assertTrue(roadsys.lon_overlap(a, b, 0.0, 2.0))     # (never outside, as the raw compares)
        # (across: a range just west of +180 meets a box just east of -180, and a box grown past -180)
        self.assertTrue(roadsys.lon_overlap(179.99, 179.999, -180.001, -179.99))
        self.assertTrue(roadsys.lon_in(np.array([179.99999]), -180.0001, -179.9999)[0])
        self.assertFalse(roadsys._box_out(np.array([10.0, 10.001]), np.array([179.9999, 179.99999]), 9.99, 10.01,
                                          -180.0001, -179.999))


class RegionEdgeCompareTest(unittest.TestCase):
    """(tq259 r259c) The finite region-edge change of a0c0d7c66, synthetic (tools/roadsys_region_edge.py: round 694's
    per-region-run members against one member per line, through the native field): a line crossing the edge once with
    its dig on the evaluated region's side, or no dig, is bit-identical; with its dig only across the edge it is now a
    member here (its zero change holds its own ground against a neighbour's dig: the change Codex measured, -4.985 vs
    -1.612 m). The acceptance and the real-corpus compare are the coordinator's (p259-roadgen.md Round 4)."""

    def test_the_change_is_confined_to_the_stated_categories(self):
        if getattr(fast._ef, "VERSION", 0) < 694:
            self.skipTest("earthfast 694")
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        try:
            import roadsys_region_edge
        finally:
            sys.path.pop(0)
        got = roadsys_region_edge.compare(n=30, seed=259)
        for cat in ("in", "none"):
            self.assertEqual(got[cat]["identical"], 30, (cat, got[cat]))
        self.assertEqual(got["across"]["changed"], 30, got["across"])
        self.assertGreater(got["across"]["max_abs_m"], 1.0)


class NativePinMissingTest(unittest.TestCase):
    """(tq259) earthfast.profile_pin_field: a knot with a non-finite x, y, dz, height today, fade, share or own taper is
    MISSING: its two segments are out of its member, nothing else changes (_ref_pin_field with the knot dropped, bit
    for bit), whichever caller built the pins; a point with a non-finite graded height takes no change; configuration
    that is not finite raises. Finite inputs: the reference's bits too (and PinBoxTest, the module's own tests)."""

    def setUp(self):
        if getattr(fast._ef, "VERSION", 0) < 694:
            self.skipTest("earthfast 694")
        self.pxy = np.array([[50.0, 1.0], [51.25, 1.0], [48.75, 1.0], [50.0, 8.0], [10.0, 0.5], [90.0, 6.0],
                             [1.0, 1.0], [99.0, 1.0], [26.0, 2.0], [74.0, -3.0], [37.0, 4.5]])
        self.pz = np.array([10.0, 10.2, 9.8, 10.0, 11.5, 10.0, 10.0, 10.0, 10.4, 9.0, 10.0])
        # (two members: one along y = 0 with 5 knots, a second along y = 6 with 3)
        self.qxy = np.array([[0.0, 0.0], [25.0, 0.0], [50.0, 0.0], [75.0, 0.0], [100.0, 0.0],
                             [0.0, 6.0], [50.0, 6.0], [100.0, 6.0]])
        self.qoff = [0, 5, 8]
        self.cols = {"dz": np.array([-3.0, -3.0, -4.0, -3.0, -2.0, -1.0, -1.5, -1.0]),
                     "h": np.array([10.0, 10.5, 10.0, 9.5, 10.0, 10.0, 10.0, 10.0]),
                     "w": np.array([1.0, 1.0, 1.0, 0.8, 0.5, 1.0, 1.0, 1.0]),
                     "s": np.array([1.0, 1.0, 0.9, 0.8, 0.7, 1.0, 1.0, 1.0])}
        self.tp = np.array([12.0, 20.0, 30.0, 20.0, 12.0, 12.0, 62.5, 12.0])

    def _prm(self, robust):
        return [12.0, 1.0, 3.0] + ([0.0] if robust else [])

    def _field(self, cols, pz=None, robust=False, qtaper=None, qxy=None, qoff=None, half=(4.0, 4.0), prm=None):
        kw = {} if qtaper is None else {"qtaper": np.ascontiguousarray(qtaper, np.float64)}
        return np.asarray(fast._ef.profile_pin_field(
            np.ascontiguousarray(self.pxy), np.ascontiguousarray(self.pz if pz is None else pz),
            np.ascontiguousarray(self.qxy if qxy is None else qxy), self.qoff if qoff is None else qoff,
            *(np.ascontiguousarray(cols[c], np.float64) for c in ("dz", "h", "w", "s")), list(half),
            self._prm(robust) if prm is None else prm, **kw), np.float64)

    def _ref(self, robust=False, qtaper=None, drop=()):
        return _ref_pin_field(self.pxy, self.pz, self.qxy, self.qoff, self.cols, [4.0, 4.0], self._prm(robust),
                              qtaper, set(drop))

    def test_finite_inputs_are_the_references_bits(self):
        for robust in (False, True):
            for qtaper in (None, self.tp):
                got = self._field(self.cols, robust=robust, qtaper=qtaper)
                ref = self._ref(robust, qtaper)
                self.assertEqual(got.tobytes(), ref.tobytes(), (robust, qtaper is not None, got, ref))
                self.assertTrue((got != 0.0).sum() >= 6, got)

    def test_a_non_finite_knot_input_takes_its_segments_out(self):
        for k in range(8):                               # (every knot: ends and middles of both members)
            for robust in (False, True):
                for qtaper in (None, self.tp):
                    ref = self._ref(robust, qtaper, drop=(k,))
                    self.assertTrue(np.isfinite(ref).all())
                    for c in ("x", "y", "dz", "h", "w", "s") + (("tp",) if qtaper is not None else ()):
                        for bad in (np.nan, np.inf, -np.inf):
                            with self.subTest(k=k, c=c, bad=bad, robust=robust, tp=qtaper is not None):
                                cols = {cc: v.copy() for cc, v in self.cols.items()}
                                qxy, tp = self.qxy.copy(), None if qtaper is None else qtaper.copy()
                                if c in ("x", "y"):
                                    qxy[k, "xy".index(c)] = bad
                                elif c == "tp":
                                    tp[k] = bad
                                else:
                                    cols[c][k] = bad
                                got = self._field(cols, robust=robust, qtaper=tp, qxy=qxy)
                                self.assertEqual(got.tobytes(), ref.tobytes(), (got, ref))

    def test_the_missing_knots_taper_is_never_read(self):
        """(Codex r252r3 P2: round 3 kept the supplied taper at a missing knot: 62.5 m vs 12 m moved a point 0.421 m)"""
        cols = {c: v.copy() for c, v in self.cols.items()}
        cols["h"][2] = np.nan
        outs = set()
        for t in (12.0, 30.0, 62.5, np.inf, np.nan):
            tp = self.tp.copy()
            tp[2] = t
            outs.add(self._field(cols, qtaper=tp).tobytes())
        self.assertEqual(len(outs), 1)

    def test_runs_of_missing_knots(self):
        cols = {c: v.copy() for c, v in self.cols.items()}
        cols["h"][2], cols["dz"][3] = -np.inf, np.nan
        self.assertEqual(self._field(cols).tobytes(), self._ref(drop=(2, 3)).tobytes())
        cols["w"][1] = np.nan
        self.assertEqual(self._field(cols).tobytes(), self._ref(drop=(1, 2, 3)).tobytes())

    def test_a_member_with_every_knot_missing_is_none(self):
        cols = {c: v.copy() for c, v in self.cols.items()}
        cols["h"][5:8] = np.nan
        got = self._field(cols)
        ref = self._field({c: v[:5] for c, v in self.cols.items()}, qxy=self.qxy[:5], qoff=[0, 5], half=(4.0,))
        self.assertEqual(got.tobytes(), ref.tobytes(), (got, ref))

    def test_a_point_without_a_height_takes_no_change(self):
        for robust in (False, True):
            base = self._field(self.cols, robust=robust)
            self.assertTrue((base[:3] != 0.0).all(), base)
            for bad in (np.nan, np.inf, -np.inf):
                pz = self.pz.copy()
                pz[1] = bad
                got = self._field(self.cols, pz=pz, robust=robust)
                self.assertEqual(got[1], 0.0, (bad, got))
                self.assertEqual(np.delete(got, 1).tobytes(), np.delete(base, 1).tobytes())

    def test_configuration_that_is_not_finite_raises(self):
        """(Codex r252r3 P3: a +inf taper, gate or half width silently extended every cut)"""
        for prm in ([np.inf, 1.0, 3.0], [12.0, 1.0, np.inf], [12.0, -np.inf, 3.0], [np.nan, 1.0, 3.0],
                    [12.0, 1.0, 3.0, np.nan], [12.0, 1.0, 3.0, np.inf], [0.0, 1.0, 3.0], [12.0, 3.0, 3.0]):
            with self.subTest(prm=prm), self.assertRaises(ValueError):
                self._field(self.cols, prm=prm)
        for half in ((np.inf, 4.0), (4.0, np.nan), (-1.0, 4.0)):
            with self.subTest(half=half), self.assertRaises(ValueError):
                self._field(self.cols, half=half)
        for t in (0.0, -5.0):
            tp = self.tp.copy()
            tp[3] = t
            with self.subTest(tp=t), self.assertRaises(ValueError):
                self._field(self.cols, qtaper=tp)


class AntimeridianCellsTest(unittest.TestCase):
    """(tq259 r259d, Codex P2 3, pre-existing) Longitudes are unwrapped round the frame's origin before any bound is
    taken: roadshape._ground_lines (an 11 m deck west of +180: CellBudgetExceeded, 16384 vs 4096 cells), roads
    lonlat_len_m (parts_published_short: a 21.93 m deck across +-180 measured ~40000 km), the same bits off the seam."""

    def test_ground_lines_of_a_deck_at_the_seam_read_its_few_cells(self):
        import roadshape
        import roadsys
        from types import SimpleNamespace
        fr = roadsys.region(10.0, 179.9995)[1]
        x, y, _ = fr.geodetic_to_enu(10.0, 180.0, 0.0)
        x, y = float(x), float(y)
        deck = np.array([[x - 111.0, y], [x - 11.0, y]])
        asked = []
        with mock.patch.object(roadshape, "_cell_ground", lambda st, key: asked.append(key) or []):
            got = roadshape._ground_lines(SimpleNamespace(frame=fr), [deck])
        self.assertEqual(got, [])
        self.assertTrue(0 < len(asked) <= 16, len(asked))
        self.assertEqual(len({k.x for k in asked} & {0, (1 << asked[0].z) - 1}), 2)   # (both sides of the seam)
        # (off the seam: the cells_for_bbox call of round 694, the same cells)
        import mapcells
        fr2 = roadsys.region(40.0, -74.0)[1]
        deck2 = np.array([[100.0, 100.0], [200.0, 130.0]])
        seen = []
        with mock.patch.object(roadshape, "_cell_ground", lambda st, key: seen.append(key) or []):
            roadshape._ground_lines(SimpleNamespace(frame=fr2), [deck2])
        reach = roadshape.ANCHOR_MAX_M + roadshape.ANCHOR_PAD_M
        la, lo, _ = fr2.enu_to_geodetic(np.array([100.0 - reach, 200.0 + reach]), np.array([100.0 - reach, 130.0 + reach]), 0.0)
        old = mapcells.cells_for_bbox(float(min(la)), float(min(lo)), float(max(la)), float(max(lo)))
        self.assertEqual(sorted(map(str, seen)), sorted(map(str, old)))

    def test_a_short_deck_across_the_seam_is_short(self):
        import roads
        import dmath
        import math
        import dnp
        d = 21.93 / (111320.0 * math.cos(math.radians(10.0)))
        ring = np.array([[180.0 - d / 2, 10.0], [-180.0 + d / 2, 10.0]])
        self.assertAlmostEqual(roads.lonlat_len_m(ring), 21.93, places=3)
        self.assertAlmostEqual(roads.lonlat_len_m(ring[::-1]), 21.93, places=3)
        rng = np.random.default_rng(7)
        for _ in range(200):
            ll = np.cumsum(rng.normal(0, 1e-4, (6, 2)), axis=0) + rng.uniform([-179, -60], [179, 60])
            c = dmath.cos(math.radians(float(ll[0, 1])))
            old = float(np.sum(dnp.hypot(np.diff(ll[:, 0]) * c, np.diff(ll[:, 1])) * 111320.0))
            self.assertEqual(np.float64(roads.lonlat_len_m(ll)).tobytes(), np.float64(old).tobytes())


class PinTaperVersionTest(unittest.TestCase):
    """(694, Codex r252r P2) a dig pin's own taper (qtaper) needs a native module that has it: an R1-only build claimed
    690 too and passed the check, then rejected qtaper. Every distinct native behaviour its own version."""

    def test_pin_reads_kernel_moves_with_the_pin_taper_kernel(self):
        """(tq259 r259d) roadsys.PIN_READS_KERNEL (earthfast roadsys_blend_squares) is renumbered with
        grading.PIN_TAPER_KERNEL at the merge (694 -> 697): one constant's value, the binding rebuilt with it."""
        import grading
        import roadsys
        self.assertEqual(roadsys.PIN_READS_KERNEL, grading.PIN_TAPER_KERNEL)

    def _ask(self, version):
        import grading
        import roadsys
        from types import SimpleNamespace
        frame = roadsys.region(40.0, -74.0)[1]
        la = np.linspace(40.0, 40.0005, 3)
        lo = np.full(3, -74.0)
        pin = (la, lo, np.full(3, -2.0), np.full(3, 7.0), 4.0, np.ones(3), np.ones(3), np.full(3, 25.0))
        field = mock.Mock(return_value=[0.0, 0.0])
        real = fast._ef

        class Ef:       # (the loaded module but for its version and the field)
            VERSION = version
            profile_pin_field = field

            def __getattr__(self, name):
                return getattr(real, name)
        ef = Ef()
        with mock.patch.object(fast, "_ef", ef), mock.patch.object(grading, "PROFILE_PINS", lambda *a: [pin]):
            grading._Planner._pin_field(SimpleNamespace(frame=frame), la[:2], lo[:2], None, None, np.full(2, 7.0))
        return field

    def test_a_690_module_is_not_asked_for_qtaper(self):
        with self.assertRaises(fast.NativeMissing):
            self._ask(690)
        self.assertIn("qtaper", self._ask(694).call_args.kwargs)

    def test_every_call_site_refuses_an_older_kernel(self):
        """(tq259, Codex r259 P2) The field's missing-knot semantics are required at EVERY call of profile_pin_field
        (grading.require_pin_field), with or without qtaper: a P3b-only / ramp-only batch (no taper) and the
        embankments refuse a module under PIN_TAPER_KERNEL (round 2 asked those for 523/562/649 only); a native
        ValueError (an older module's 'bad qtaper') is the provider's fault: graded without pins, never escaping."""
        import grading
        import embankfield
        from types import SimpleNamespace
        old = grading.PIN_TAPER_KERNEL - 1
        frame = __import__("roadsys").region(40.0, -74.0)[1]
        la = np.linspace(40.0, 40.0005, 3)
        lo = np.full(3, -74.0)
        pin7 = (la, lo, np.full(3, -2.0), np.full(3, 7.0), 4.0, np.ones(3), np.ones(3))
        real = fast._ef

        def ef(version, field):
            class Ef:
                VERSION = version
                profile_pin_field = field

                def __getattr__(self, name):
                    return getattr(real, name)
            return Ef()
        with mock.patch.object(fast, "_ef", ef(old, mock.Mock(return_value=[0.0, 0.0]))), \
                mock.patch.object(grading, "PROFILE_PINS", lambda *a: [pin7]):
            with self.assertRaises(fast.NativeMissing):
                grading._Planner._pin_field(SimpleNamespace(frame=frame), la[:2], lo[:2], None, None, np.full(2, 7.0))
        fld = embankfield.Field(None, None, None)
        fld._lines = lambda key: [(la, lo, np.full(3, 1.0), 4.0)]
        with mock.patch.object(fast, "_ef", ef(old, mock.Mock(return_value=[0.0, 0.0]))):
            with self.assertRaises(fast.NativeMissing):
                fld.apply(la[:2], lo[:2], np.full(2, 7.0))
        boom = mock.Mock(side_effect=ValueError("profile_pin_field: bad qtaper"))
        with mock.patch.object(fast, "_ef", ef(grading.PIN_TAPER_KERNEL, boom)), \
                mock.patch.object(grading, "PROFILE_PINS", lambda *a: [pin7]), mock.patch.object(revisit, "fault"), \
                self.assertLogs(grading.log, "ERROR"):
            self.assertIsNone(grading._Planner._pin_field(SimpleNamespace(frame=frame), la[:2], lo[:2], None, None,
                                                         np.full(2, 7.0)))

    def test_the_kernels_name_694(self):
        import grading
        import roadsys
        self.assertEqual((grading.PIN_TAPER_KERNEL, roadsys.HEIGHTS_KERNEL, roadsys.SURFACE_KERNEL), (694, 694, 694))


# ------------------------------------------------------------------ tq259 round 12 (Codex r259e): the three invariants

def _pins_bytes(pins):
    """A pins list as bytes (every field of every member, in order): equal bytes, equal fields."""
    out = [np.int64(len(pins)).tobytes()]
    for p in pins:
        out.append(np.int64(len(p)).tobytes())
        for v in p:
            out.append(np.ascontiguousarray(np.asarray(v, np.float64)).tobytes())
    return b"".join(out)


class CopyProvenanceTest(unittest.TestCase):
    """(tq259 r12, Codex r259e P2 1; I1) Which record's copy of a pin member is used is a pure function of canonical
    source provenance: the owner is the record's canonical keys and a digest of its WHOLE solve (approach geometry,
    offsets, approach meta, half widths, heights), and copies of one owner merge station by station (a station present in
    any copy is present), so a hole changes only a station missing in every copy, in every record order. 8802dd9cf ranked
    equal owners by packet: one copy's hole at one station and a single failed read 19.75 m away in the other flipped
    the whole copy (-2.188 vs -2.203 m). blockworker._profile_pins passes every store's record (it kept the first)."""

    def _built(self, ground_bad=()):
        """One approach (60 knots 2 m apart) whose solve falls 4 cm a knot (the field differs station to station),
        today 7 m, the ground NaN at the stations ground_bad (northings)."""
        import roadshape
        import roadsys
        frame = roadsys.region(40.0, -74.0)[1]
        nk = 60
        xy = np.ascontiguousarray(np.stack([np.full(nk, 100.0), 100.0 + 2.0 * np.arange(nk)], axis=1))
        st = {}

        def ground(q):
            q = np.asarray(q, np.float64)
            st["q"] = q
            g = np.full(len(q), 7.0)
            for y in ground_bad:
                g[np.abs(q[:, 1] - y) < 1e-9] = np.nan
            return g
        got = roadshape._built([], {}, [], [], [0, nk], 0, [(0, 0, -1, 1)], xy, 6.0 - 0.04 * np.arange(nk), [4.0],
                               frame, ground, None)
        return got, st["q"], frame

    def test_equal_owner_copies_merge_station_by_station_in_every_order(self):
        import itertools
        import roadshape
        if getattr(fast._ef, "VERSION", 0) < 694:
            self.skipTest("earthfast 694")
        ref, q, frame = self._built()
        holes = [float(q[i, 1]) for i in (40, 60, 80)]
        for y in holes:              # (each hole takes out a packed station)
            got = self._built(ground_bad=(y,))[0]
            self.assertTrue(np.isnan(np.asarray(got["pins"][0][2])).any(), y)
            self.assertEqual(got["pin_owner"], ref["pin_owner"])
        la, lo, _ = frame.enu_to_geodetic(np.array([100.0]), np.array([float(q[60, 1])]), 0.0)
        la, lo = float(np.asarray(la)[0]), float(np.asarray(lo)[0])
        subsets = [s for r in range(len(holes) + 1) for s in itertools.combinations(holes, r)]
        built = {s: self._built(ground_bad=s)[0] for s in subsets}
        for sa, sb in itertools.product(subsets, repeat=2):
            want = _pins_bytes(roadshape.pins_near([built[tuple(y for y in sa if y in sb)]], la, lo, la, lo, 50.0))
            for perm in ([built[sa], built[sb]], [built[sb], built[sa]]):
                with self.subTest(a=sa, b=sb):
                    self.assertEqual(_pins_bytes(roadshape.pins_near(perm, la, lo, la, lo, 50.0)), want)

    def test_codex_case_the_field_at_a_station_held_by_either_copy(self):
        """Codex r259e: one copy's hole at one station, the other's a single failed read 19.75 m away: the field at
        each station is the field without either hole (both copies hold every station between them)."""
        if getattr(fast._ef, "VERSION", 0) < 694:
            self.skipTest("earthfast 694")
        ref, q, frame = self._built()
        ya, yb = float(q[60, 1]), float(q[68, 1])
        a = self._built(ground_bad=(ya,))[0]
        b = self._built(ground_bad=(yb,))[0]
        pe = np.array([101.5, 101.5, 101.5])
        pn = np.array([ya, yb, float(q[100, 1])])
        want = PinIdentityTest._field(self, [ref], frame, pe, pn)
        for recs in ([a, b], [b, a]):
            self.assertEqual(PinIdentityTest._field(self, recs, frame, pe, pn).tobytes(), want.tobytes())

    def test_owner_is_the_whole_solve(self):
        """The owner digest covers the canonical keys, approach geometry (allxy), offsets (koff), approach meta,
        half widths and solved heights; a station's read (the ground) is no part of it."""
        import roadshape
        import roadsys
        frame = roadsys.region(40.0, -74.0)[1]
        nk = 60

        def owner(e0=100.0, half=4.0, meta=(0, 0, -1, 1), zs=6.0, gbad=None):
            xy = np.ascontiguousarray(np.stack([np.full(nk, e0), 100.0 + 2.0 * np.arange(nk)], axis=1))

            def ground(qq):
                g = np.full(len(qq), 7.0)
                if gbad is not None:
                    g[gbad] = np.nan
                return g
            return roadshape._built([], {}, [], [], [0, nk], 0, [meta], xy, np.full(nk, zs), [half], frame, ground,
                                    None)["pin_owner"]
        base = owner()
        self.assertEqual(owner(gbad=5), base)
        self.assertNotEqual(owner(e0=100.5), base)
        self.assertNotEqual(owner(half=5.0), base)
        self.assertNotEqual(owner(meta=(0, 1, -1, 1)), base)
        self.assertNotEqual(owner(zs=6.5), base)

    def test_blockworker_passes_every_stores_record(self):
        """Two stores each holding a record of one chain key: both reach roadshape.pins_near, whichever store's
        part comes first (8802dd9cf: setdefault by str(ck), the first store's record alone)."""
        import threading
        import blockworker
        import mapcells
        import roadshape
        import roadsys
        r1, r2 = {"pins": [], "tag": 1}, {"pins": [], "tag": 2}

        def store(reg, rec):
            s = types.SimpleNamespace(region=reg, lock=threading.Lock(), profile_of={}, profiles={})
            s.parts_todo = lambda todo: s.profile_of.update({k: "ck" for k, _f, _i in todo}) or s.profiles.update(
                {"ck": rec})
            return s
        for order in ((1, 2), (2, 1)):
            sts = {1: store(1, r1), 2: store(2, r2)}
            parts = [("p%d" % i, None, i, (10.0, 20.0 + 0.0001 * i), (9.999, 19.999, 10.001, 20.001)) for i in order]
            got = []
            with mock.patch.object(roadsys, "HEIGHTS", False), \
                    mock.patch.object(blockworker, "_chain_store", lambda *a: types.SimpleNamespace(
                        store_at=lambda la, lo: sts[1 if lo < 20.00015 else 2])), \
                    mock.patch.object(blockworker, "_cell_bridge_parts", lambda key: list(parts)), \
                    mock.patch.object(mapcells, "cells_for_bbox", lambda *a, **k: ["k"]), \
                    mock.patch.object(roadshape, "pins_near", lambda recs, *a: got.extend(recs) or []):
                blockworker._profile_pins(None, 10.0, 20.0, 10.0, 20.0, 28.0)
            with self.subTest(order=order):
                self.assertEqual(sorted(r["tag"] for r in got), [1, 2])

    def test_box_test_on_the_merged_member(self):
        """(r12 own pass) The box test reads the MERGED member: a copy whose holes (non-finite coordinates) put its
        finite knots outside the box neither drops its present stations from the member nor changes the owner."""
        import roadshape
        nan = float("nan")
        la = 10.0 + 0.001 * np.arange(5)
        lo = np.full(5, 20.0)

        def copy(missing):
            m = np.zeros(5, bool)
            m[list(missing)] = True
            f = lambda v: np.where(m, nan, v)
            return (f(la), f(lo), f(np.full(5, -1.0)), f(np.full(5, 7.0)), 4.0, f(np.full(5, 1.0)), f(np.full(5, 1.0)))
        a = {"pins": [copy((0, 1))], "pin_ids": [b"x"], "pin_owner": "o"}
        b = {"pins": [copy((3, 4))], "pin_ids": [b"x"], "pin_owner": "o"}
        for recs in ([a, b], [b, a]):
            got = roadshape.pins_near(recs, 10.0, 20.0, 10.0, 20.0, 30.0)
            self.assertEqual(len(got), 1)
            self.assertTrue(np.isfinite(got[0][2]).all(), got[0][2])
            self.assertEqual(_pins_bytes(got), _pins_bytes(roadshape.pins_near([a, b], 10.0, 20.0, 10.0, 20.0, 30.0)))


class FaultNeverCachedTest(unittest.TestCase):
    """(tq259 r12, Codex r259e P2 2; I2) A faulted or unavailable read is never cached as a complete result and degrades
    only its own station (end, range), with the same answer whether the read raised or returned NaN / None: chain_heights'
    end ground (8802dd9cf: a raise at one end discarded the chain's profile, NaN kept the other end's), _run_lines (a
    stand-in or faulted layer memoised: the next call read nothing, complete), _legacy_asked (a raise answered the
    record's own, a None square legacy)."""

    def _end_fixture(self):
        import geotiles
        import mapcells
        import roadsys
        lat0, lon0 = 40.0, -75.0
        fid, frame = roadsys.region(lat0, lon0)
        rows = bridge_network()
        cc = roadsys._Cells(cell_fn=lambda k: None)
        tab = None

        def fake_table(key):
            return dict(tab, cell=str(key))
        home = mapcells.cell_of(lat0, lon0)
        cc.table = fake_table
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

        def g_ll(la, lo):
            e, n, _ = frame.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return ground(e, n)
        ys = np.linspace(-36.0, 36.0, 7)
        la, lo, _ = frame.enu_to_geodetic(np.full(7, -300.0), ys, 0.0)
        e, n, _ = store.frame.geodetic_to_enu(la, lo, 0.0)
        deck = np.column_stack((e, n))
        d = deck[0] - deck[1]
        p0 = deck[0] + d / np.hypot(d[0], d[1]) * roadsys.END_PAST_M
        la0 = float(np.asarray(store.frame.enu_to_geodetic(np.array([p0[0]]), np.array([p0[1]]), 0.0)[0])[0])
        return store, deck, g_ll, la0

    def test_chain_end_ground_raise_is_the_nan_answer(self):
        import dem
        import roadsys
        if not (fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 689):
            self.skipTest("earthfast 689")
        store, deck, g_ll, la0 = self._end_fixture()
        real = fast._ef.roadsys_end_lifts
        out = {}
        for how in ("nan", "raise"):
            def elev(la, lo, how=how):
                la = np.asarray(la, np.float64)
                hit = np.abs(la - la0) < 1e-12
                if hit.any() and how == "raise":
                    raise dem.DemUnavailable("end 0 not at hand")
                return np.where(hit, np.nan, 30.0)
            store.elev = elev
            seen = []

            def spy(plist, ends, *a, **kw):
                seen.append(repr(list(ends)))
                return real(plist, ends, *a, **kw)
            roadsys._squares.clear()
            with mock.patch.object(fast._ef, "roadsys_end_lifts", spy), mock.patch.object(roadsys, "KEEP_ON", False), \
                    revisit.scope() as b:
                got = roadsys.chain_heights(store, [("m", 0)], {("m", 0): (None, deck, np.zeros(7), None)}, g_ll)
            self.assertIsNotNone(got, how)
            out[how] = (seen, got["deck_z"][("m", 0)].tobytes(), b.complete)
        self.assertIn("nan", out["nan"][0][0])
        self.assertEqual(out["raise"][:2], out["nan"][:2])
        self.assertFalse(out["raise"][2], "a raise at the end ground must fault the build")

    def test_run_lines_never_memoises_a_stand_in_or_faulted_read(self):
        import copy
        import mapcells
        import mapgeom
        import roadsys
        frame = roadsys.region(40.0, -74.0)[1]
        home = mapcells.cell_of(40.0, -74.0)
        roadsys._run_memo.clear()
        self.addCleanup(roadsys._run_memo.clear)

        def stand_in(k):
            f = copy.copy(mapgeom.empty("roads"))
            f._bnge_fallback = 1.0
            return f

        def faulted(k):
            revisit.fault(here=True)
            return mapgeom.empty("roads")
        for bad in (stand_in, faulted):
            roadsys._run_memo.clear()
            with revisit.scope():
                roadsys._run_lines(bad, home, frame)
            n = []
            with revisit.scope() as b:
                roadsys._run_lines(lambda k: n.append(k) or mapgeom.empty("roads"), home, frame)
            with self.subTest(bad=bad.__name__):
                self.assertEqual(len(n), 9, "the next call read nothing: a faulted read was memoised")
                self.assertTrue(b.complete)
        # (a complete read is memoised: the next call reads nothing)
        roadsys._run_memo.clear()
        roadsys._run_lines(lambda k: mapgeom.empty("roads"), home, frame)
        n = []
        roadsys._run_lines(lambda k: n.append(k) or mapgeom.empty("roads"), home, frame)
        self.assertEqual(n, [])

    def test_legacy_asked_raise_is_legacy_as_an_unavailable_square(self):
        import dem
        import netfetch
        import roadsys
        for ex in (dem.DemUnavailable("x"), netfetch.FetchError("x")):
            def bad(*a, ex=ex):
                raise ex
            with revisit.scope() as b:
                got = roadsys._legacy_asked(bad, "f", 10.0, 20.0)
            self.assertIs(got, roadsys._legacy_asked(lambda *a: True, "f", 10.0, 20.0))   # (the None square's)
            self.assertFalse(b.complete)

        def boom(*a):
            raise ValueError("not data")
        with self.assertRaises(ValueError):
            roadsys._legacy_asked(boom, "f", 10.0, 20.0)


class LonSpanTest(unittest.TestCase):
    """(tq259 r12, Codex r259e P2 3; I3) ONE longitude unwrap at query entry, before any bounds: mapcells.lon_span(lon)
    -> (west, east), east may pass 180; every bounds site takes it (grading._pin_field's box, cells_for_coords /
    cells_for_points, roads._waterways, blockworker navgraph, roadshape._cells and its box overlaps). Off the seam the
    same bits as the raw min / max."""

    def test_lon_span(self):
        import mapcells
        w, e = mapcells.lon_span(np.array([179.9, -179.9, 179.95]))
        self.assertEqual(w, 179.9)
        self.assertAlmostEqual(e, 180.1, places=9)
        self.assertEqual(mapcells.lon_span(np.array([-170.0, -10.0, 100.0])), (-170.0, 100.0))   # (world: raw)
        self.assertEqual(mapcells.lon_span(np.array([5.0])), (5.0, 5.0))
        rng = np.random.default_rng(12)
        for _ in range(500):
            c = rng.uniform(-179.0, 179.0)
            lo = np.clip(c + rng.uniform(-0.5, 0.5, rng.integers(1, 9)), -180.0, 180.0)
            w, e = mapcells.lon_span(lo)
            self.assertEqual((np.float64(w).tobytes(), np.float64(e).tobytes()),
                             (np.float64(lo.min()).tobytes(), np.float64(lo.max()).tobytes()))

    def test_cells_for_coords_and_points_across_the_seam(self):
        import mapcells
        la = np.array([10.0, 10.0001])
        lo = np.array([179.99995, -179.99995])
        for got in (mapcells.cells_for_coords(la, lo), mapcells.cells_for_points(la, lo)):
            self.assertTrue(0 < len(got) <= 4, got)
            self.assertEqual({k.x for k in got}, {0, (1 << got[0].z) - 1})
        rng = np.random.default_rng(5)
        for _ in range(200):
            c = rng.uniform([-60.0, -179.0], [60.0, 179.0])
            ll = c + rng.uniform(-0.01, 0.01, (4, 2))
            raw = mapcells.cells_for_bbox(float(ll[:, 0].min()) - 1e-4, float(ll[:, 1].min()) - 2e-4,
                                          float(ll[:, 0].max()) + 1e-4, float(ll[:, 1].max()) + 2e-4)
            self.assertEqual(mapcells.cells_for_coords(ll[:, 0], ll[:, 1], pad_lat=1e-4, pad_lon=2e-4), raw)
            self.assertEqual(mapcells.cells_for_points(ll[:, 0], ll[:, 1], 1e-4, 2e-4), raw)

    def _seam(self):
        import roadsys
        frame = roadsys.region(10.0, 179.9999)[1]
        x, y, _ = frame.geodetic_to_enu(np.array([10.0]), np.array([179.99995]), 0.0)
        e = np.array([float(x[0]), float(x[0]) + 10.0])
        n = np.array([float(y[0]), float(y[0])])
        la, lo, _ = frame.enu_to_geodetic(e, n, 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        self.assertTrue(lo[0] > 179.9 and lo[1] < -179.9, lo)
        return frame, la, lo, e, n

    def test_pin_field_box_is_unwrapped(self):
        import grading
        from types import SimpleNamespace
        frame, la, lo, e, n = self._seam()
        got = []
        with mock.patch.object(grading, "PROFILE_PINS", lambda pl, a, b, c, d, pad: got.append((b, d)) or []):
            grading._Planner._pin_field(SimpleNamespace(frame=frame), la, lo, e, n, np.full(2, 7.0))
        (w, ea), = got
        self.assertTrue(0.0 <= ea - w < 0.001, (w, ea))
        self.assertAlmostEqual(w, float(lo[0]), places=9)

    def test_profile_pins_cells_at_the_seam(self):
        import grading
        import blockworker
        import roadsys
        from types import SimpleNamespace
        frame, la, lo, e, n = self._seam()
        asked, faults = [], []
        with mock.patch.object(roadsys, "HEIGHTS", False), \
                mock.patch.object(blockworker, "_chain_store", lambda *a: SimpleNamespace(store_at=lambda a, b: None)), \
                mock.patch.object(blockworker, "_cell_bridge_parts", lambda key: asked.append(key) or []), \
                mock.patch.object(grading, "_pin_fault", lambda ex: faults.append(ex)), \
                mock.patch.object(grading, "PROFILE_PINS", blockworker._profile_pins):
            grading._Planner._pin_field(SimpleNamespace(frame=frame), la, lo, e, n, np.full(2, 7.0))
        self.assertEqual(faults, [])
        self.assertTrue(0 < len(asked) <= 64, len(asked))

    def test_kept_near_frame_at_the_seam(self):
        import grading
        import roadsys
        from types import SimpleNamespace
        frame, la, lo, e, n = self._seam()
        frames = []
        today = lambda a, b: np.full(len(a), 7.0)
        roadsys._kept_memo.clear()
        self.addCleanup(roadsys._kept_memo.clear)
        with mock.patch.object(roadsys, "HEIGHTS", True), mock.patch.object(roadsys, "KEEP_ON", True), \
                mock.patch.object(roadsys, "_square_pins", lambda *a: []), \
                mock.patch.object(roadsys, "_decks_view", lambda fr: frames.append(fr) or None), \
                mock.patch.object(grading, "PROFILE_PINS",
                                  lambda pl, a, b, c, d, pad: roadsys.pins_near(a, b, c, d, pad, None, today)):
            grading._Planner._pin_field(SimpleNamespace(frame=frame), la, lo, e, n, np.full(2, 7.0))
        self.assertTrue(frames)
        for fr in frames:
            self.assertGreater(abs(float(fr.lon0)), 179.0, fr.lon0)

    def test_waterways_at_the_seam(self):
        import threading
        import roads
        import roadsys
        from types import SimpleNamespace
        fr = roadsys.region(10.0, 179.9995)[1]
        x, y, _ = fr.geodetic_to_enu(10.0, 180.0, 0.0)
        x, y = float(x), float(y)
        asked = []
        obj = SimpleNamespace(water_fn=lambda k: asked.append(k) or None, frame=fr, lock=threading.Lock())
        pool = {("d", 0): (None, np.array([[x - 40.0, y], [x - 5.0, y]]))}
        got = roads.BridgeProfiles._waterways(obj, [("d", 0)], pool)
        self.assertEqual(got, [])
        self.assertTrue(0 < len(asked) <= 16, len(asked))
        self.assertEqual(len({k.x for k in asked} & {0, (1 << asked[0].z) - 1}), 2)

    def test_navgraph_cells_at_the_seam(self):
        import blockworker
        import geodesy
        import mapcells
        import navgraph
        w = navgraph.WINDOW_M + 200.0
        got = blockworker._nav_cells(geodesy.EnuFrame(10.0, 179.999), 0.0, 0.0, w)
        self.assertTrue(0 < len(got) <= 1024, len(got))
        self.assertEqual(len({k.x for k in got} & {0, (1 << got[0].z) - 1}), 2)
        fr = geodesy.EnuFrame(40.0, -74.0)
        la, lo, _ = fr.enu_to_geodetic(np.array([-w, w]), np.array([-w, w]), 0.0)
        self.assertEqual(blockworker._nav_cells(fr, 0.0, 0.0, w),
                         mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max())))

    def _decks(self, rings):
        """roadshape.cell_decks stand-in: every cell holds every deck (raw boxes, as cell_decks makes them)."""
        spec = types.SimpleNamespace(width=8.0)
        return {k: (np.asarray(r, np.float64), spec, 1.0, np.r_[np.min(r, 0), np.max(r, 0)]) for k, r in rings.items()}

    def _simple(self, decks, key, end, ll):
        import roadshape
        import structures
        sizes = []

        def groups(members):
            sizes.append(len(members))
            return {"root": [0] * len(members), "dup": [-1] * len(members)}
        with mock.patch.object(roadshape, "cell_decks", lambda f: f), \
                mock.patch.object(structures, "_member", lambda k, spec, xy, *a: {"xy": xy, "k": k}), \
                mock.patch.object(structures, "groups", groups), \
                mock.patch.object(roadshape, "simple_members", lambda m, g: [True] * len(m)):
            got = roadshape.end_simple(lambda c: decks, key, end, ll)
        return got, max(sizes, default=0)

    def test_end_simple_groups_across_the_seam(self):
        d = 0.0003
        west = [[180.0 - 2 * d, 10.0], [180.0 - d / 10, 10.0]]
        east = [[-180.0 + d / 10, 10.00001], [-180.0 + 2 * d, 10.00001]]
        decks = self._decks({("a", 0): west, ("b", 0): east})
        got, n = self._simple(decks, ("a", 0), 1, west[1])
        self.assertEqual(n, 2, "the neighbour across +-180 is a member")
        across = self._decks({("c", 0): [[180.0 - d, 10.0], [-180.0 + d, 10.0]]})
        self.assertTrue(self._simple(across, ("c", 0), 0, across[("c", 0)][0][0])[0], "a deck across +-180: its cells")

    def test_deck_end_at_across_the_seam(self):
        import roadshape
        import roadsys
        fr = roadsys.region(10.0, 179.9999)[1]
        d = 0.0003
        decks = self._decks({("a", 0): [[180.0 - 2 * d, 10.0], [180.0 - d / 30, 10.0]]})
        x, y, _ = fr.geodetic_to_enu(np.array([10.0]), np.array([-180.0 + d / 30]), 0.0)
        with mock.patch.object(roadshape, "cell_decks", lambda f: f):
            got = roadshape.deck_end_at(lambda c: decks, fr, (float(x[0]), float(y[0])), 5.0)
        self.assertIsNotNone(got)
        self.assertEqual(got[:2], (("a", 0), 1))


def _brute_cells(lat, lon, z=14):
    """(tq259 r13, I3) Brute force for the cell discovery invariant: (required, allowed) cell sets of points (lat, lon):
    required = every point's own cell (mapcells.cell_of) and every cell meeting the OPEN box (the minimal longitude arc
    over the points, found by trying each point as its west end; rows by the open latitude range); allowed = those and
    every cell meeting the CLOSED box. Columns by their exact [l0, l1) edges (mapcells._lon_of), shifted -360 / 0 / +360;
    rows by CellKey.bounds()' (south, north] edges. None when the points span more than a half turn."""
    import mapcells
    lat = np.asarray(lat, np.float64).ravel()
    lon = np.asarray(lon, np.float64).ravel()
    best = None
    for w in lon.tolist():
        e = max((v if v >= w else v + 360.0) for v in lon.tolist())   # (the east end exactly: -180.0 + 360.0 is 180.0)
        if best is None or e - w < best[2] - best[1]:
            best = (None, w, e)
    W, E = best[1], best[2]
    best = (W, E - W)
    if best[1] > 180.0:
        return None
    S, N = float(lat.min()), float(lat.max())
    n = 1 << z
    c = np.arange(n)
    l0 = c / n * 360.0 - 180.0
    l1 = (c + 1) / n * 360.0 - 180.0
    col_open = np.zeros(n, bool)
    col_closed = np.zeros(n, bool)
    for k in (-360.0, 0.0, 360.0):
        col_open |= (l0 + k < E) & (l1 + k > W)
        col_closed |= (l0 + k <= E) & (l1 + k >= W)
    owners = {mapcells.cell_of(a, b) for a, b in zip(lat.tolist(), lon.tolist())}
    ys = sorted({k.y for k in owners})
    rows_open, rows_closed = [], []
    for y in range(max(0, ys[0] - 2), min(n, ys[-1] + 3)):
        _w, south, _e, north = mapcells.CellKey(z, 0, y).bounds()
        if south < N and north > S:
            rows_open.append(y)
        if south <= N and north >= S:
            rows_closed.append(y)
    req = set(owners) | {mapcells.CellKey(z, int(x), y) for x in np.flatnonzero(col_open) for y in rows_open}
    alw = set(owners) | {mapcells.CellKey(z, int(x), y) for x in np.flatnonzero(col_closed) for y in rows_closed}
    return req, alw, best[1]


class CellDiscoveryPropertyTest(unittest.TestCase):
    """(tq259 r13, Codex r259f P2 I3) Cell discovery for ANY longitude range is complete and wrap-correct: for every
    footprint, near +-180 (exactly 180.0, -180.0, 179.99999, -179.99999, spans across) and away from it, the cells of
    mapcells.cells_for_points / cells_for_coords hold every point's own cell and every cell of the open box, and nothing
    beyond the closed box (brute force, _brute_cells), each once, in the box's row-major order; lon_span is the minimal
    arc. f05af7158: [179.99999, -180.0] gave column 16383 alone (cell_of(-180.0) is column 0); the in-process navgraph
    and roadsurf3._cells_of asked 32768 cells at the seam (raw min / max)."""

    SPECIAL = (180.0, -180.0, 179.99999, -179.99999, 179.9999999, -179.9999999, 179.99, -179.99)

    def _cases(self):
        import itertools
        import mapcells
        rng = np.random.default_rng(13)
        n = 1 << 14
        y_edge = mapcells.CellKey(14, 0, 7734).bounds()[1]      # (a row's exact south edge)
        lats = (10.01, 10.0101, float(y_edge))
        for la in lats:
            for k in (1, 2, 3):
                for combo in itertools.combinations(self.SPECIAL, k):
                    yield np.full(k, la), np.array(combo)
        for _ in range(400):
            k = int(rng.integers(1, 5))
            span = float(rng.choice([1e-6, 1e-4, 1e-3, 0.05]))
            lo = 180.0 + rng.uniform(-span, span, k)
            lo = np.where(lo > 180.0, lo - 360.0, lo)
            if rng.random() < 0.2:
                lo[0] = float(rng.choice([180.0, -180.0]))
            la = float(rng.uniform(-60.0, 60.0)) + rng.uniform(0.0, span, k)
            yield la, lo
        for _ in range(200):           # (off the seam, and points exactly on column edges)
            k = int(rng.integers(1, 5))
            c0 = float(rng.uniform(-179.0, 179.0))
            lo = c0 + rng.uniform(0.0, 0.01, k)
            if rng.random() < 0.3:
                lo[-1] = (int(rng.integers(0, n)) / n) * 360.0 - 180.0
                lo[:-1] = lo[-1] - rng.uniform(0.0, 0.01, k - 1)
            yield float(rng.uniform(-60.0, 60.0)) + rng.uniform(0.0, 0.01, k), lo

    def _check(self, fn, la, lo):
        import mapcells
        bf = _brute_cells(la, lo)
        if bf is None:
            return
        req, alw, _ext = bf
        got = fn(la, lo)
        self.assertEqual(len(got), len(set(got)), (la, lo, got))
        gs = set(got)
        self.assertTrue(req <= gs, (fn.__name__, la.tolist(), lo.tolist(), sorted(map(str, req - gs))))
        self.assertTrue(gs <= alw, (fn.__name__, la.tolist(), lo.tolist(), sorted(map(str, gs - alw))))
        # (row-major in the box: rows north to south, then the columns east from the box's west column, wrapped)
        x0 = min(got, key=lambda k: (((k.x - got[0].x) % (1 << 14)), k.y)).x
        order = [(k.y, (k.x - x0) % (1 << 14)) for k in got]
        self.assertEqual(order, sorted(order), (fn.__name__, lo.tolist(), [str(k) for k in got]))

    def test_cells_for_points_and_coords_against_brute_force(self):
        import mapcells
        if not fast.AVAILABLE:
            self.skipTest("earthfast")
        for la, lo in self._cases():
            la = np.broadcast_to(np.asarray(la, np.float64), lo.shape).copy()
            self._check(mapcells.cells_for_points, la, lo)
            self._check(mapcells.cells_for_coords, la, lo)

    def test_lon_span_is_the_minimal_arc(self):
        import mapcells
        for la, lo in self._cases():
            bf = _brute_cells(np.full(lo.shape, 10.0), lo) if fast.AVAILABLE else None
            w, e = mapcells.lon_span(lo)
            self.assertLessEqual(w, e)
            if bf is not None:
                self.assertAlmostEqual(e - w, bf[2], delta=1e-9)
            for v in lo.tolist():
                self.assertTrue(any(w - 1e-12 <= v + s <= e + 1e-12 for s in (-360.0, 0.0, 360.0)), (lo, w, e, v))

    def test_seam_regression_point_owners(self):
        import mapcells
        if not fast.AVAILABLE:
            self.skipTest("earthfast")
        la, lo = np.array([10.01, 10.01]), np.array([179.99999, -180.0])
        self.assertEqual({str(k) for k in mapcells.cells_for_points(la, lo)}, {"14/16383/7734", "14/0/7734"})

    def test_navgraph_and_roadsurf3_siblings_at_the_seam(self):
        from types import SimpleNamespace as S
        import earthd
        import geotiles
        import mapcells
        import navgraph
        import roadsurf3
        import blockworker
        if not fast.AVAILABLE:
            self.skipTest("earthfast")
        fr = geotiles.WorldFrame(0.0, 179.99999)
        box = (-3.0, -3.0, 3.0, 3.0)
        self.assertEqual(sorted(roadsurf3._cells_of(fr, box), key=str), sorted(mapcells.cells_for_frame_box(fr, box), key=str))
        self.assertLessEqual(len(roadsurf3._cells_of(fr, box)), 4)
        seen = {}

        def load_cells(md, keys, layers):
            seen["keys"] = list(keys)
            raise RuntimeError("stop")
        s = S(anchors={0: S(frame=fr, zooms=[14])}, mapdata=object(), road_pool=None, out_dir="/nonexistent")
        with mock.patch.object(mapcells, "load_cells", load_cells):
            try:
                earthd.Server.build_navgraph(s, 0, 0.0, 0.0, 1)
            except Exception:
                pass
        want = blockworker._nav_cells(fr, 0.0, 0.0, navgraph.WINDOW_M + 200.0)
        self.assertEqual(sorted(seen.get("keys", ()), key=str), sorted(want, key=str))

    def test_deck_pack_applies_across_the_seam(self):
        import types
        import grading
        import geotiles
        line = np.array([[-500.0, 0.0], [500.0, 0.0]])
        rows = np.array([[0.0, 1.0, 1.0, 5.0, 5.0, 0.0], [1000.0, 1.0, 1.0, 5.0, 5.0, 0.0]])
        got = {}
        for lon0 in (20.0, 179.99999):
            fr = geotiles.WorldFrame(0.0, lon0)
            pl = types.SimpleNamespace(frame=fr)
            pack = grading._Planner._pack_of(pl, [(line, 5.0, rows)])
            la, lo, _ = fr.enu_to_geodetic(np.array([0.0]), np.array([0.0]), 0.0)
            with mock.patch.object(fast, "deck_ground_apply", return_value=np.array([-2.0])) as ap:
                got[lon0] = (float(grading._Planner._apply_pack(pl, pack, np.asarray(la), np.asarray(lo),
                                                               np.array([0.0]))[0]), ap.called)
        self.assertEqual(got[179.99999], got[20.0])


class ReadRecordTest(unittest.TestCase):
    """(tq259 r13, Codex r259f P2 I2) Every read failure class maps to ONE record: a NaN height, a None layer and a raised
    DemUnavailable / FetchError give the same answer AND the same status (short: the scope faulted), and only a
    complete answer is memoised (the second call reads again). f05af7158: station_reads' NaN run was complete, its raise
    short; _run_lines answered None for a None layer and raised for a FetchError; _kept_near and _deck_simple cached an
    empty answer from a None layer with complete scopes; feature_legacy answered a faulted empty mouth False, a raise
    (through _legacy_asked) True; the square's table read raised for a FetchError, None built a provisional square."""

    MODES = ("none", "raise", "stand")

    def _get(self, mode, bad, calls):
        import mapgeom
        import netfetch
        import revisit

        def get(k):
            calls.append(str(k))
            if bad is not None and str(k) not in bad:
                return mapgeom.empty("roads")
            if mode == "raise":
                raise netfetch.FetchError("cell")
            if mode == "none":
                return None
            revisit.fault(here=True)
            f = mapgeom.empty("roads")
            f._bnge_fallback = 1.0
            return f
        return get

    def test_station_reads_nan_is_the_raise_record(self):
        import dem
        import revisit
        import roadsys
        cols = (np.arange(6.0),)
        offs = [0, 3, 6]
        out = {}
        for how in ("nan", "raise"):
            def read(x, how=how):
                x = np.asarray(x)
                if how == "raise" and (x == 4.0).any():
                    raise dem.DemUnavailable("x")
                return np.where(x == 4.0, np.nan, x + 1.0)
            with revisit.scope() as s:
                got = roadsys.station_reads(read, cols, offs)
            out[how] = (got.tobytes(), s.complete)
        self.assertEqual(out["nan"], out["raise"])
        self.assertFalse(out["nan"][1])
        with revisit.scope() as s:
            roadsys.station_reads(lambda x: np.asarray(x) + 1.0, cols, offs)
        self.assertTrue(s.complete)

    def test_road_layer_one_record(self):
        import revisit
        import roadsys
        for mode in self.MODES:
            calls = []
            with revisit.scope() as s:
                f = roadsys.road_layer(self._get(mode, None, calls), "k")
            self.assertFalse(s.complete, mode)
            self.assertEqual(len(f), 0, mode)
            self.assertIn("_bnge_fallback", f.__dict__, mode)

    def test_run_lines_one_record_never_memoised(self):
        import mapcells
        import revisit
        import roadsys
        frame = roadsys.region(40.0, -74.0)[1]
        home = mapcells.cell_of(40.0, -74.0)
        ans = {}
        for mode in self.MODES:
            roadsys._run_memo.clear()
            calls = []
            get = self._get(mode, {str(home)}, calls)
            for _ in range(2):
                with revisit.scope() as s:
                    got = roadsys._run_lines(get, home, frame)
                self.assertFalse(s.complete, mode)
            self.assertEqual(len(calls), 18, mode)
            ans[mode] = repr(got)
        self.assertEqual(len(set(ans.values())), 1, ans)

    def test_kept_near_one_record_never_memoised(self):
        import revisit
        import roadsys
        view = mock.Mock()
        view.parts_published_short.return_value = []
        ans = {}
        with mock.patch.object(roadsys, "_decks_view", return_value=view):
            for mode in self.MODES:
                roadsys._kept_memo.clear()
                calls = []
                for _ in range(2):
                    with revisit.scope() as s:
                        got = roadsys._kept_near(40.0, -74.0, 40.0, -74.0, self._get(mode, None, calls))
                    self.assertFalse(s.complete, mode)
                self.assertEqual(len(roadsys._kept_memo), 0, mode)
                ans[mode] = repr(got)
        self.assertEqual(len(set(ans.values())), 1, ans)

    def test_deck_simple_one_record_never_memoised(self):
        import geotiles
        import revisit
        import roads
        frame = geotiles.WorldFrame(10.0, 20.0)
        k = ("d", 0)
        ans = {}
        for mode in self.MODES:
            calls = []
            p = roads.BridgeProfiles(frame, self._get(mode, None, calls), lambda la, lo: np.zeros_like(la))
            pool = {k: (None, np.array([[0.0, 0.0], [40.0, 0.0]]))}
            for _ in range(2):
                with revisit.scope() as s:
                    got = p._deck_simple(k, pool)
                self.assertFalse(s.complete, mode)
            self.assertEqual(p.__dict__.get("_simple_memo", {}), {}, mode)
            ans[mode] = got
        self.assertEqual(len(set(ans.values())), 1, ans)

    def test_feature_legacy_short_is_legacy(self):
        import geotiles
        import revisit
        import roads
        import roadsys
        frame = geotiles.WorldFrame(40.0, -74.0)
        ans = {}
        for mode in self.MODES:
            tp = roads.TunnelProfiles(frame, self._get(mode, None, []), lambda a, b: np.zeros_like(a))
            with revisit.scope() as s:
                ans[mode] = roadsys._legacy_asked(tp.feature_legacy, "f", 40.0, -74.0)
            self.assertFalse(s.complete, mode)
            self.assertEqual(tp.__dict__.get("_feat_legacy", {}), {}, mode)
        self.assertEqual(set(ans.values()), {True}, ans)

    def test_square_table_one_record(self):
        import revisit
        import roadsys
        for mode in self.MODES:
            cc = roadsys._Cells(cell_fn=self._get(mode, None, []))
            with revisit.scope() as s:
                tab = cc.table("14/0/0")
            self.assertIsNone(tab, mode)
            self.assertFalse(s.complete, mode)


class AdmissionBeforeFilterTest(unittest.TestCase):
    """(tq259 r13, Codex r259f P2 I1) A copy is admitted on canonical provenance BEFORE any hole / packet filter: the
    movement and presence gates run on the MERGED member (pins_near), so two equal-owner copies with complementary
    holes give the complete record's field (f05af7158: one copy lost the sole movement vote and emitted nothing, the
    other lost the adjacent station: -0.387 m became 0.000 m in both orders), and a hole never hands the member to
    another owner."""

    def _built(self, hole=None, lift=0.0, e0=100.0, bump=True):
        import revisit
        import roadshape
        import roadsys
        frame = roadsys.region(40.0, -74.0)[1]
        xy = np.c_[np.full(60, e0), 100.0 + 2 * np.arange(60.0)]

        def ground(q):
            g = np.where((q[:, 1] == 160.0) & bump, 12.0, 7.0)
            return np.where(q[:, 1] == hole, np.nan, g) if hole is not None else g
        with revisit.scope():
            r = roadshape._built([], {}, [], [], [0, 60], 0, [(0, 0, -1, 1)], xy, np.full(60, 7.0 + lift), [4.0],
                                 frame, ground)
        return r, frame

    def _field(self, recs, frame):
        return list(PinIdentityTest._field(PinIdentityTest(), recs, frame, np.array([100.0]), np.array([161.0])))

    def test_complementary_holes_give_the_complete_field(self):
        if getattr(fast._ef, "VERSION", 0) < 694:
            self.skipTest("earthfast 694")
        ref, frame = self._built()
        a, _ = self._built(160.0)
        b, _ = self._built(162.0)
        self.assertEqual(ref["pin_owner"], a["pin_owner"])
        want = self._field([ref], frame)
        self.assertNotEqual(want, [0.0])
        self.assertEqual(self._field([a, b], frame), want)
        self.assertEqual(self._field([b, a], frame), want)

    def test_a_hole_never_hands_the_member_to_another_owner(self):
        if getattr(fast._ef, "VERSION", 0) < 694:
            self.skipTest("earthfast 694")
        x, frame = self._built(160.0)           # (its only movement at the hole: f05af7158 emitted nothing)
        y = None
        for k in range(1, 40):                  # (another solve of the same deck end, a greater owner)
            c, _ = self._built(None, lift=0.001 * k)
            if c["pin_owner"] > x["pin_owner"]:
                y = c
                break
        self.assertIsNotNone(y)
        self.assertEqual(x["pin_ids"][:1], y["pin_ids"][:1])
        alone = self._field([x], frame)
        self.assertEqual(self._field([x, y], frame), alone)
        self.assertEqual(self._field([y, x], frame), alone)
        self.assertNotEqual(self._field([y], frame), alone)

    def test_a_member_that_never_moves_is_none(self):
        import roadshape
        # (the gate moved to the merged member, not changed: a copy whose stations never move PIN_MIN_DZ_M, alone or
        # beside a copy of itself, is no member, as before)
        flat, frame = self._built(None, lift=0.0, bump=False)
        self.assertEqual(roadshape.pins_near([flat], 39.0, -75.0, 41.0, -73.0, 50.0), [])
        self.assertEqual(roadshape.pins_near([flat, dict(flat)], 39.0, -75.0, 41.0, -73.0, 50.0), [])
        moved, _ = self._built(None)
        self.assertEqual(len(roadshape.pins_near([moved], 39.0, -75.0, 41.0, -73.0, 50.0)), 1)


if __name__ == "__main__":
    unittest.main()
