"""A road's carriageway on the ground drawn where its shoulders fit after the solve (#161: "build shoulders only where
they fit"; the user's decision on Bowker, "Paint first, then merge"): roads.cut_fn, cut_line, the dirt strips
(_surface_pieces) and the ground's paint (surface.paint_roads), each side its own; and the grading's core and
carriageway each side as built (#173: grading.core_edges, gradebins, lane_surface)."""
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import grading
import roads
import surface
import test_roads
from test_roads import LAT, LON, M_LAT, M_LON


def _hook(left, right):
    """NARROW_HOOK giving every line its band narrowed by left / right m (the 3D solve's shoulders)."""
    return lambda frame, lines, fids, deck: (None if frame is None and not lines else
                                             [(np.full(len(ln), left), np.full(len(ln), right)) for ln in lines])


class GroundCutTest(unittest.TestCase):
    spec = roads.Spec(10.0, "paved", False, "primary")

    def test_only_what_reaches_past_the_verge_cuts_the_carriageway(self):
        # (a 10 m carriageway, its core 8 m out: its band narrowed 4 m on the left takes 1 m of asphalt, 1 m on the
        # right only the verge)
        with mock.patch.object(roads, "NARROW_HOOK", _hook(4.0, 1.0)), \
                mock.patch.object(roads, "ROAD_CORE_HOOK", lambda spec: 8.0):
            cl, cr = roads.cut_fn(None, False)("r", self.spec, np.c_[np.arange(5.0), np.zeros(5)])
            self.assertTrue(np.allclose(cl, 1.0) and np.allclose(cr, 0.0))
            self.assertIsNone(roads.cut_fn(None, False)("r", self.spec, np.c_[np.arange(5.0), np.zeros(5)][:0]))
        with mock.patch.object(roads, "NARROW_HOOK", _hook(3.0, 0.5)), \
                mock.patch.object(roads, "ROAD_CORE_HOOK", lambda spec: 8.0):
            self.assertIsNone(roads.cut_fn(None, False)("r", self.spec, np.c_[np.arange(5.0), np.zeros(5)]))

    def test_a_deck_has_no_verge(self):
        with mock.patch.object(roads, "NARROW_HOOK", _hook(0.0, 2.5)):
            cl, cr = roads.cut_fn(None, True)("d", self.spec, np.c_[np.arange(5.0), np.zeros(5)])
        self.assertTrue(np.allclose(cl, 0.0) and np.allclose(cr, 2.5))

    def test_the_line_moves_by_half_the_difference(self):
        pts = np.c_[np.arange(0.0, 50.0, 5.0), np.zeros(10), np.zeros(10)]
        line, take = roads.cut_line(pts, (np.full(10, 2.0), np.zeros(10)))
        self.assertTrue(np.allclose(line[:, 1], -1.0) and np.allclose(take, 1.0))

    def test_a_dirt_strip_loses_its_side(self):
        look = roads.look_of(roads.Spec(6.0, "dirt", False, "track"), "s")
        pts = np.c_[np.arange(-60.0, 61.0, 5.0), np.zeros(25), np.zeros(25)]
        cut = (np.zeros(25), np.full(25, 2.0))
        pieces = roads._surface_pieces(look, 6.0, pts, (-40.0, -30.0, 40.0, 30.0), cut=cut)
        self.assertTrue(pieces)
        for ch in pieces:
            self.assertTrue(np.allclose(ch["ws"], 4.0, atol=0.01), ch["ws"])
            self.assertTrue(np.allclose(np.asarray(ch["n"])[:, 1], 1.0, atol=0.01))


class GroundEndsTest(unittest.TestCase):
    """The paint reads where a road's own ground ends from the grading's own lines (Plan.cut: grading._ground_ends,
    _narrow_hook), so its asphalt never runs past the ground at its level (the user's choice on #169)."""

    def _store(self, cut):
        import threading
        import geodesy
        import grading
        frame = geodesy.EnuFrame(LAT, LON)
        x = np.arange(0.0, 101.0, 4.0)
        plan = grading.Plan(np.c_[x, np.zeros(len(x))], np.zeros(len(x)), 8.0, cut=cut(len(x) - 1), road_half=5.0)
        pl = mock.Mock()
        pl.frame, pl.lock = frame, threading.Lock()
        pl._cell_plans = lambda key: [("r", plan), ("r~lanes0-1", None), ("other", plan)]
        pl._homes_of = lambda xy: ["k"]
        pl._narrowed = lambda key: frozenset()
        store = mock.Mock()
        store.planner_of_cell = lambda key: pl
        store.planners_of = lambda la, lo: [(pl, None)]
        return store, frame

    @staticmethod
    def _face_left(n):          # (a face 3 m left of its line, its top at 6 m; nothing on the right)
        c = np.full((n, 6), np.nan)
        c[:, 0], c[:, 1], c[:, 2] = 3.0, 6.0, 4.8
        return c

    def test_each_side_ends_where_the_grading_ends_its_ground(self):
        import grading
        store, frame = self._store(self._face_left)
        xs = np.arange(20.0, 81.0, 5.0)
        la, lo, _ = frame.enu_to_geodetic(xs, np.full(len(xs), 0.5), 0.0)
        left, right, core = grading._ground_ends(store, np.asarray(la), np.asarray(lo), "r", ["k"])
        self.assertTrue(np.allclose(left, 2.5, atol=0.01), left)          # (the line 0.5 m left of the plan's)
        self.assertTrue(np.isnan(right).all() and np.allclose(core, 8.0))
        left, right, _ = grading._ground_ends(store, np.asarray(la)[::-1], np.asarray(lo)[::-1], "r", ["k"])
        self.assertTrue(np.isnan(left).all() and np.allclose(right, 2.5, atol=0.01), right)   # (run the other way)
        la2, lo2, _ = frame.enu_to_geodetic(xs, np.full(len(xs), 20.0), 0.0)     # (off its plan: none)
        self.assertTrue(np.isnan(grading._ground_ends(store, np.asarray(la2), np.asarray(lo2), "r", ["k"])[0]).all())

    def test_the_carriageway_is_cut_to_it(self):
        import grading
        store, frame = self._store(self._face_left)
        spec = roads.Spec(10.0, "paved", False, "primary")
        pts = np.c_[np.arange(20.0, 81.0, 5.0), np.zeros(13)]
        with mock.patch.object(grading, "_ACTIVE_STORE", store), \
                mock.patch.object(roads, "ROAD_CORE_HOOK", lambda sp: 8.0):
            cl, cr = roads.cut_fn(frame, False)("r", spec, pts)
            self.assertTrue(np.allclose(cl, 2.0, atol=0.01) and np.allclose(cr, 0.0), (cl, cr))   # (5 m to 3 m)
            self.assertIsNone(roads.cut_fn(frame, True)("r", spec, pts))     # (a deck: no ground of its own)


class GroundLinesTest(unittest.TestCase):
    def _lines(self, spec, cut):
        pts = np.c_[np.arange(0.0, 101.0, 5.0), np.zeros(21), np.zeros(21)]
        out = {}
        for look, _w, line in roads.extras(spec, pts, LON, cut=cut):
            out.setdefault((look.get("kind") or look["m"], look.get("side")), []).append(
                round(float(np.mean(np.asarray(line)[:, 1])), 2))
        return {k: sorted(set(v)) for k, v in out.items()}

    def test_a_cut_side_moves_its_edge_line_and_curb_not_the_lanes(self):
        spec = roads.road_specs(test_roads.features([[(0.0, 0.0), (100.0, 0.0)]], ["primary"],
                                                    widths=[(0, 10.0)]))[0]
        whole = self._lines(spec, None)
        cut = self._lines(spec, (np.zeros(21), np.full(21, 1.0)))
        self.assertEqual(set(whole), set(cut))
        for key in whole:
            moved = [b - a for a, b in zip(sorted(whole[key]), sorted(cut[key]))]
            if key[0] in ("centre", "lane"):
                self.assertTrue(np.allclose(moved, 0.0), (key, whole[key], cut[key]))
        edges = [v for (kind, _side), v in whole.items() if kind == "edge"]
        self.assertTrue(edges, whole)           # (a curbless primary: its edge lines 0.3 m in from each edge)
        right = min(min(v) for v in edges)
        right_cut = min(min(v) for (kind, _s), v in cut.items() if kind == "edge")
        self.assertAlmostEqual(right_cut - right, 1.0, delta=0.01)

    def test_an_edge_line_at_its_lanes_stays_until_the_cut_reaches_it(self):
        # (a motorway with 3 m shoulders: its edge lines at its lanes' edge, 6 m out)
        spec = roads.road_specs(test_roads.features([[(0.0, 0.0), (100.0, 0.0)]], ["motorway"],
                                                    widths=[(0, 18.0)]))[0]
        lines = lambda d: sorted(x for (kind, _s), v in d.items() if kind == "edge" for x in v)  # noqa: E731
        with mock.patch.object(roads, "highway_shoulders", lambda sp: True), \
                mock.patch.object(roads, "edge_margin", lambda sp, side=None: 3.0):
            whole = self._lines(spec, None)
            small = self._lines(spec, (np.zeros(21), np.full(21, 2.0)))
            big = self._lines(spec, (np.zeros(21), np.full(21, 5.0)))
        self.assertEqual(lines(whole), [-6.0, 6.0])
        self.assertEqual(lines(small), lines(whole))
        self.assertAlmostEqual(min(lines(big)), -(9.0 - 5.0 - roads.EDGE_LINE["inset"]), delta=0.01)


class GroundPaintTest(unittest.TestCase):
    def test_the_asphalt_ends_at_the_side_that_fits(self):
        """A 10 m primary along x, its band narrowed 4 m on its left (+y) by the road beside it: the ground's asphalt
        ends 4 m left of its line, not 5 m; its right edge stays."""
        feats = test_roads.features([[(0.0, 0.0), (200.0, 0.0)]], ["primary"], widths=[(0, 10.0)])
        spec = roads.road_specs(feats)[0]
        core = 8.0
        square = 0.25
        xs, ys = np.meshgrid(100.0 + square * np.arange(4), -8.0 + square * np.arange(65))
        lat, lon = LAT + ys / M_LAT, LON + xs / M_LON

        def paint():
            return surface.paint_roads(np.full(xs.shape, surface.LAWN), lat, lon, [feats], square)
        with mock.patch.object(roads, "ROAD_CORE_HOOK", lambda sp: core):
            whole = paint()
            with mock.patch.object(roads, "NARROW_HOOK", _hook(core - spec.width / 2 + 1.0, 0.0)):
                cut = paint()
        asphalt = surface.ROAD_MATERIAL[roads.surface_material_kind(spec)]
        y = ys[:, 1]

        def edges(img):
            on = np.flatnonzero(img[:, 1] == asphalt)
            return float(y[on].min()), float(y[on].max())
        lo, hi = edges(whole)
        lo2, hi2 = edges(cut)
        self.assertAlmostEqual(lo2, lo, delta=square)
        self.assertAlmostEqual(hi2, hi - 1.0, delta=square)


class GroundCoresTest(unittest.TestCase):
    """The grading's core and carriageway each side as built (#173, after "Merge, then cores" on #170): two roads at other
    levels, a 2-lane road on the ground along y = 0 (carriageway 4 m each side, core 5 m) and, 12 m to its left and 6 m
    up, a ramp mapped 33.5 m wide (Bowker's: carriageway 16.75 m each side, core 17.75 m) whose shoulder toward the
    lower road the 3D solve fits to 5 m. Equal ranks: the overlap law alone decides between them."""
    X = np.arange(0.0, 121.0, 4.0)

    def _pair(self, narrow=True):
        x = self.X
        low = grading.Plan(np.c_[x, np.zeros(len(x))], np.zeros(len(x)), 5.0, road_half=4.0)
        low.rid, low.rank = 1, 116
        high = grading.Plan(np.c_[x, np.full(len(x), 12.0)], np.full(len(x), 6.0), 17.75, road_half=16.75)
        high.rid, high.rank = 2, 116
        plans = [("low", low), ("high", high)]
        if narrow:          # (the high road's right side, toward the low road, built 5 m out; the low road as mapped)
            edges = {0: np.full((len(x), 2), 5.0), 1: np.c_[np.full(len(x), 17.75), np.full(len(x), 5.0)]}
            self.assertEqual(grading.core_edges(plans, [None, None], edges.__getitem__), 1)
        return plans

    def test_the_narrowing_rides_in_the_cut_rows(self):
        plans = self._pair()
        low, high = plans[0][1], plans[1][1]
        self.assertIsNone(low.cut)                       # (narrowed nowhere: as it was)
        cut = np.asarray(high.cut)
        self.assertEqual(cut.shape, (len(self.X) - 1, grading.CUT_COLS))
        c = grading.CUT_NARROW
        self.assertTrue(np.isnan(cut[:, :c]).all())
        np.testing.assert_allclose(cut[:, c:c + 2], 0.0)            # (its left as mapped)
        np.testing.assert_allclose(cut[:, c + 2:c + 4], 12.75)      # (its right 12.75 m narrower, at both ends)
        pack = grading.PlanPack([p for _f, p in plans])
        np.testing.assert_allclose(np.asarray(pack.cut)[len(self.X) - 1:, c + 2:c + 4], 12.75)

    def test_each_road_keeps_its_ground_under_its_carriageway_as_built(self):
        """The low road's lanes keep their level; the high road's from its edge as built. With the mapped widths the
        high road's carriageway reached 4.75 m past the low road's centre, deeper there than the low road's own, and
        the two blended over the low road's lanes: 1.1-3.0 m over its level."""
        y = np.arange(-4.0, 14.01, 0.25)

        def ground(plans):
            return grading.grade_points(np.full(len(y), 60.0), y, np.full(len(y), 3.0), [p for _f, p in plans])
        z = ground(self._pair())
        lanes = np.abs(y) <= 3.5
        self.assertLess(float(np.abs(z[lanes]).max()), 0.05, np.round(z, 2).tolist())
        high = (y >= 12.0 - 5.0 + grading.YIELD_RAMP_M) & (y <= 14.0)
        self.assertLess(float(np.abs(z[high] - 6.0).max()), 0.05, np.round(z, 2).tolist())
        mapped = ground(self._pair(narrow=False))
        self.assertGreater(float(np.abs(mapped[lanes]).min()), 1.0, np.round(mapped, 2).tolist())

    def test_the_solved_surface_holds_each_side_as_built(self):
        """lane_surface (#154): under the low road's lanes the surface is its own, not the high road's mapped one."""
        y = np.arange(-3.5, 3.51, 0.5)
        x = np.full(len(y), 60.0)
        surf, share = grading.lane_surface(x, y, grading.PlanPack([p for _f, p in self._pair()]))
        np.testing.assert_allclose(surf, 0.0, atol=1e-9)
        np.testing.assert_allclose(share, 1.0)
        surf, _share = grading.lane_surface(x, y, grading.PlanPack([p for _f, p in self._pair(narrow=False)]))
        self.assertTrue((surf > 5.0).all(), surf)

    def test_the_level_walls_columns_are_kept(self):
        """core_edges after level_walls (the planner's order): the wall's line stays, the narrowing beside it."""
        plans = self._pair(narrow=False)
        e = {0: np.full((len(self.X), 2), 5.0), 1: np.c_[np.full(len(self.X), 17.75), np.full(len(self.X), 5.0)]}
        self.assertEqual(grading.level_walls(plans, [None, None], e.__getitem__), 2)
        before = [np.asarray(p.cut).copy() for _f, p in plans]
        self.assertEqual({b.shape[1] for b in before}, {grading.CUT_COLS})     # (one width for every plan)
        grading.core_edges(plans, [None, None], e.__getitem__)
        c = grading.CUT_NARROW
        for b, (_f, p) in zip(before, plans):
            np.testing.assert_array_equal(np.asarray(p.cut)[:, :c], b[:, :c])
        np.testing.assert_allclose(np.asarray(plans[1][1].cut)[:, c + 2:c + 4], 12.75)


if __name__ == "__main__":
    unittest.main()
