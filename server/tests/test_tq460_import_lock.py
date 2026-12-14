"""tq460: _Planner._import takes the destination planner's lock only after releasing the source's.

Two regions' planners importing short cells from each other used to nest the locks in opposite orders (src.lock, then
self.lock) and could deadlock. Hard timeouts: a deadlock fails the test, it never hangs the run."""
import os
import sys
import threading
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import geodesy  # noqa: E402
import geotiles  # noqa: E402
import grading  # noqa: E402

FRAME_A = geodesy.EnuFrame(39.2834, -76.5934, 0.0)
FRAME_B = geodesy.EnuFrame(39.2900, -76.6000, 0.0)
KEY_A, KEY_B = (10, 20), (11, 20)
TIMEOUT_S = 5.0


class _MeetingCells(dict):
    """A planner's cells whose first `key in cells` per thread waits at a barrier: _import's membership test is made
    with the source lock held, so both threads hold their source's lock when they pass it."""

    def __init__(self, barrier, *a):
        super().__init__(*a)
        self._barrier, self._tl = barrier, threading.local()

    def __contains__(self, key):
        if not getattr(self._tl, "met", False):
            self._tl.met = True
            self._barrier.wait()
        return super().__contains__(key)


def _planner(frame):
    return grading._Planner(frame, None, None)


SHORT = (True, False, False)       # (a cell's short marks: the fork's planner keeps them per key, revisit.marks_of)


def _plan(xy):
    p = grading.Plan(np.asarray(xy, np.float64), np.array([1.0, 2.0, 3.0]), 3.5, (True, False), None, 3.0)
    p.rid, p.rank = 7, 2
    return p


class ImportLockOrder(unittest.TestCase):

    def test_reciprocal_short_imports_do_not_deadlock(self):
        barrier = threading.Barrier(2, timeout=TIMEOUT_S)
        a, b = _planner(FRAME_A), _planner(FRAME_B)
        a.cells, b.cells = _MeetingCells(barrier, {KEY_A: []}), _MeetingCells(barrier, {KEY_B: []})
        a.short[KEY_A], b.short[KEY_B] = SHORT, SHORT
        a.unders[KEY_A], b.unders[KEY_B] = [], []    # (the cells' deck unders known: none; the fork's _import hands them over)
        errors, done = [], []

        def run(dst, src, key):
            try:
                dst._import(src, key)
                done.append(key)
            except Exception as e:      # (a broken barrier: reported, not hung)
                errors.append(e)

        ts = [threading.Thread(target=run, args=(a, b, KEY_B), daemon=True),
              threading.Thread(target=run, args=(b, a, KEY_A), daemon=True)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=TIMEOUT_S)
        alive = [t.name for t in ts if t.is_alive()]
        self.assertEqual(alive, [], "reciprocal _import deadlocked (lock order: dst.lock taken inside src.lock)")
        self.assertEqual(errors, [])
        self.assertEqual(sorted(done), sorted([KEY_A, KEY_B]))
        self.assertIn(KEY_B, a.short)
        self.assertIn(KEY_A, b.short)

    def _src(self, short):
        src = _planner(FRAME_B)
        xy = np.array([[0.0, 0.0], [10.0, 5.0], [20.0, 0.0]])
        src.cells[KEY_B] = [(101, _plan(xy))]
        src.stages[KEY_B] = [(102, _plan(xy + 1.0))]
        src.keeps[KEY_B] = [(xy + 2.0, 4.0)]
        src.covers[KEY_B] = [(xy + 3.0, 5.0)]
        src.opens[KEY_B] = [(xy + 4.0, "spec")]
        src.dgcells[KEY_B] = [(("d", 1), xy + 5.0, 6.0, "rows")]
        src.unders[KEY_B] = []          # (its deck unders known: none, handed over with its plans)
        if short:
            src.short[KEY_B] = SHORT
        return src, xy

    def _check_state(self, dst, xy):
        m = lambda v: geotiles.world_xy_map(FRAME_B, FRAME_A, v)      # noqa: E731

        def plans(got, fid, want_xy):
            self.assertEqual([f for f, _ in got], [fid])
            p = got[0][1]
            np.testing.assert_array_equal(p.xy, m(want_xy))
            np.testing.assert_array_equal(p.z, [1.0, 2.0, 3.0])
            self.assertEqual((p.half, p.road_half, p.abut, p.rid, p.rank), (3.5, 3.0, (True, False), 7, 2))
        self.assertEqual(list(dst.cells), [KEY_B])
        plans(dst.cells[KEY_B], 101, xy)
        plans(dst.stages[KEY_B], 102, xy + 1.0)
        for memo, off, w in ((dst.keeps, 2.0, 4.0), (dst.covers, 3.0, 5.0), (dst.opens, 4.0, "spec")):
            (got_xy, got_w), = memo[KEY_B]
            np.testing.assert_array_equal(got_xy, m(xy + off))
            self.assertEqual(got_w, w)
        (dk, line, half, rows), = dst.dgcells[KEY_B]
        self.assertEqual((dk, half, rows), (("d", 1), 6.0, "rows"))
        np.testing.assert_array_equal(line, m(xy + 5.0))

    def test_single_import_state_unchanged(self):
        """One import of a short cell: dst's short, cells, stages, keeps, covers, opens, dgcells as before the fix."""
        src, xy = self._src(short=True)
        dst = _planner(FRAME_A)
        got = dst._import(src, KEY_B)
        self.assertIs(got, dst.cells[KEY_B])
        self.assertEqual(dst.short, {KEY_B: SHORT})
        self._check_state(dst, xy)
        self.assertEqual(src.short, {KEY_B: SHORT})

    def test_single_import_not_short(self):
        src, xy = self._src(short=False)
        dst = _planner(FRAME_A)
        dst._import(src, KEY_B)
        self.assertEqual(dst.short, {})
        self._check_state(dst, xy)

    def test_failed_source_cell_leaves_dst_alone(self):
        src = _planner(FRAME_B)
        src.short[KEY_B] = SHORT
        src.cells[KEY_A] = []           # (_cell_plans finds KEY_B missing; no map data: stub its plan step)
        src._plan_cell = lambda key: []
        dst = _planner(FRAME_A)
        self.assertEqual(dst._import(src, KEY_B), [])
        self.assertEqual((dst.short, dst.cells, dst.dgcells), ({}, {}, {}))


if __name__ == "__main__":
    unittest.main()
