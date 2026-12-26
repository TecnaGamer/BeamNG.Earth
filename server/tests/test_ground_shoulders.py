"""A road's carriageway on the ground drawn where its shoulders fit after the solve (#161: "build shoulders only where
they fit"; the user's decision on Bowker, "Paint first, then merge"): roads.cut_fn, cut_line, the dirt strips
(_surface_pieces) and the ground's paint (surface.paint_roads), each side its own; and the solved surface under a road
ending each side at the grading's line (#173: grading.lane_surface)."""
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


def _hook(left, right, laid_on_ground=False):
    """NARROW_HOOK giving every line its band narrowed by left / right m (the 3D solve's shoulders): a road on the
    ground's core, a deck's slab, or its road's core where the solve laid the deck as that road (laid_on_ground)."""
    return lambda frame, lines, fids, deck: (None if frame is None and not lines else
                                             [(np.full(len(ln), left), np.full(len(ln), right),
                                               np.full(len(ln), not deck or laid_on_ground)) for ln in lines])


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

    def test_a_deck_the_solve_laid_as_a_road_on_the_ground_has_that_roads_verge(self):
        # (a deck the solve made of a road on the ground over a tube: its band is the road's core, 8 m out, so its
        # 5 m slab whole is that band narrowed by 3 m, and narrowed by 4 m it loses 1 m; taken off the slab as it is,
        # the SR17's deck at Popoli lost its travel lanes on one side at each end, #193)
        pts = np.c_[np.arange(5.0), np.zeros(5)]
        with mock.patch.object(roads, "ROAD_CORE_HOOK", lambda spec: 8.0):
            with mock.patch.object(roads, "NARROW_HOOK", _hook(3.0, 3.0, laid_on_ground=True)):
                self.assertIsNone(roads.cut_fn(None, True)("d", self.spec, pts))
            with mock.patch.object(roads, "NARROW_HOOK", _hook(4.0, 3.0, laid_on_ground=True)):
                cl, cr = roads.cut_fn(None, True)("d", self.spec, pts)
        self.assertTrue(np.allclose(cl, 1.0) and np.allclose(cr, 0.0))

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


class GroundLineSurfaceTest(unittest.TestCase):
    """The solved surface under a road (lane_surface, #154) ends each side at the road's line, the Plan.cut line the
    kernel ends its core at, and the points inside a road's line are its own (#173). Vienna's S1 at Breitenleer: the S1
    along y = 0 (carriageway 4.93 m each side, core 5.93 m) and, 6.44 m to its left and 6 m up, the primary 90d1d708
    (carriageway 4.25 m, core 7.15 m), the 3D solve fitting the S1's left edge to its carriageway and the primary's
    right edge to its lanes (2.40 m)."""
    X = np.arange(0.0, 121.0, 4.0)
    BAND = grading.WALL_FLAT_M + grading.WALL_T_M

    def _pair(self, walls=True):
        x = self.X
        low = grading.Plan(np.c_[x, np.zeros(len(x))], np.zeros(len(x)), 5.93, road_half=4.93)
        low.rid, low.rank = 1, 118
        high = grading.Plan(np.c_[x, np.full(len(x), 6.44)], np.full(len(x), 6.0), 7.15, road_half=4.25)
        high.rid, high.rank = 2, 114
        plans = [("s1", low), ("primary", high)]
        if walls:
            edges = {0: np.c_[np.full(len(x), 4.93), np.full(len(x), 5.93)],
                     1: np.c_[np.full(len(x), 7.15), np.full(len(x), 2.40)]}
            self.assertEqual(grading.level_walls(plans, [None, None], edges.__getitem__), 2)
        return plans

    def face(self):
        return (6.44 + 4.93 + self.BAND - 2.40) / 2 - self.BAND        # (the S1's face, its edge less the band's share)

    def surface(self, plans, y):
        return grading.lane_surface(np.full(len(y), 60.0), y, grading.PlanPack([p for _f, p in plans]))

    def test_each_road_ends_at_its_line(self):
        """The S1's surface up to its face, none over the wall's band, the primary's from its fall behind the band."""
        plans = self._pair()
        face = self.face()
        np.testing.assert_allclose(np.asarray(plans[0][1].cut)[:, 0], face)
        np.testing.assert_allclose(np.asarray(plans[1][1].cut)[:, 3], 6.44 - face - self.BAND)
        y = np.arange(-3.5, 8.01, 0.25)
        surf, share = self.surface(plans, y)
        s1 = y <= face - 0.05
        np.testing.assert_allclose(surf[s1], 0.0, atol=1e-9)
        np.testing.assert_allclose(share[s1], 1.0)
        band = (y > face + 0.05) & (y < face + self.BAND - 0.05)
        np.testing.assert_allclose(share[band], 0.0)
        primary = y >= face + self.BAND + 0.05
        np.testing.assert_allclose(surf[primary], 6.0, atol=1e-9)

    def test_a_line_holds_the_lanes_against_a_road_without_one(self):
        """The primary's line missing (Breitenleer: one of its two plans held none): its mapped core, the deeper from
        2.61 m off the S1's centre, does not take the lanes inside the S1's face; past the face it holds its level."""
        plans = self._pair()
        plans[1][1].cut = None
        face = self.face()
        y = np.arange(-3.5, 8.01, 0.25)
        surf, share = self.surface(plans, y)
        s1 = y <= face - 0.05
        np.testing.assert_allclose(surf[s1], 0.0, atol=1e-9)
        np.testing.assert_allclose(share[s1], 1.0)
        past = y >= face + 0.05
        np.testing.assert_allclose(surf[past], 6.0, atol=1e-9)

    def test_a_line_holds_no_point_round_past_its_segment(self):
        """A road's plan stopping at a bridge's abutment, its line inside its core (a level wall's face at 6.0 m of
        a 6.57 m core), its round end reaching over the road under the deck 5.3 m lower: the road under keeps its level
        past the plan's end (the A61, Porte Maillot)."""
        x = np.arange(0.0, 41.0, 4.0)
        high = grading.Plan(np.c_[x, np.zeros(len(x))], np.full(len(x), 5.3), 6.57, road_half=5.57)
        high.rid, high.rank = 1, 116
        high.cut = np.full((len(x) - 1, 6), np.nan)
        high.cut[:, 3] = 6.0
        y = np.arange(-20.0, 20.01, 1.0)
        low = grading.Plan(np.c_[np.full(len(y), 44.0), y], np.zeros(len(y)), 7.4, road_half=3.5)
        low.rid, low.rank = 2, 112
        py = np.arange(-3.0, 3.01, 0.5)
        surf, share = grading.lane_surface(np.full(len(py), 44.0), py, grading.PlanPack([high, low]))
        np.testing.assert_allclose(surf, 0.0, atol=1e-9)
        np.testing.assert_allclose(share, 1.0)

    def test_a_line_holds_round_a_bend(self):
        """Kennedy (#174): the secondary bends at (40, 0), its line toward the outside of the bend 2.05 m; a primary
        2.6 m higher, its core reaching over the bend's outside with no line there. On the outside of the bend a point
        lies past one segment's end and before the next one's start: the plan's inner vertex, not its end, and the
        secondary keeps its lanes there."""
        low = grading.Plan(np.array([[0.0, 0.0], [40.0, 0.0], [80.0, -40.0]]), np.zeros(3), 7.4, road_half=3.55)
        low.rid, low.rank = 1, 112
        low.cut = np.full((2, 6), np.nan)
        low.cut[:, 0] = 2.05
        x = np.arange(0.0, 81.0, 4.0)
        high = grading.Plan(np.c_[x, np.full(len(x), 9.5)], np.full(len(x), 2.6), 8.95, road_half=5.95)
        high.rid, high.rank = 2, 114
        r = np.arange(0.25, 2.01, 0.25)        # (from the vertex out, along its outside's bisector)
        u = np.array([np.sin(np.pi / 8), np.cos(np.pi / 8)])
        surf, share = grading.lane_surface(40.0 + r * u[0], r * u[1], grading.PlanPack([low, high]))
        np.testing.assert_allclose(surf, 0.0, atol=1e-9)
        np.testing.assert_allclose(share, 1.0)

    def test_a_line_past_the_core_holds_against_a_road_without_one(self):
        """Storrow (#174): the trunk's left line past its core (10.80 m against 6.8 m) says its ground reaches its core;
        a road 4.4 m higher, 6 m to its left, with no line there, does not take the trunk's lanes."""
        x = np.arange(0.0, 81.0, 4.0)
        low = grading.Plan(np.c_[x, np.zeros(len(x))], np.zeros(len(x)), 6.8, road_half=3.8)
        low.rid, low.rank = 1, 116
        low.cut = np.full((len(x) - 1, 6), np.nan)
        low.cut[:, 0], low.cut[:, 3] = 10.8, 2.5
        high = grading.Plan(np.c_[x, np.full(len(x), 6.0)], np.full(len(x), 4.4), 15.2, road_half=12.2)
        high.rid, high.rank = 2, 116
        y = np.arange(-2.0, 3.51, 0.25)
        surf, share = grading.lane_surface(np.full(len(y), 40.0), y, grading.PlanPack([low, high]))
        np.testing.assert_allclose(surf, 0.0, atol=1e-9)
        np.testing.assert_allclose(share, 1.0)

    def test_without_lines_the_deeper_core_decides(self):
        """No line on either: the overlap law as before, the primary's mapped core the deeper from 2.61 m off the S1's
        centre, its surface 6 m up over the S1's lanes at full share (the step drivability measured there on main)."""
        y = np.arange(2.75, 3.51, 0.25)
        surf, share = self.surface(self._pair(walls=False), y)
        np.testing.assert_allclose(surf, 6.0, atol=1e-9)
        np.testing.assert_allclose(share, 1.0)


if __name__ == "__main__":
    unittest.main()
