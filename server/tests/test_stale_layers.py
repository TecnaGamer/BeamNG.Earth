"""The memos keyed by map layers' ids let go of the layers the map data dropped (MapData.sweep_memos: roads' Placements,
roadcorners' entries; budget.sweep runs it in every process), and the generated ground's memos dropped by a memory shed
(genground.clear_memory): what is asked again is the same."""
import gc
import os
import sys
import threading
import time
import unittest
import weakref
from collections import OrderedDict
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import budget  # noqa: E402
import genground as gg  # noqa: E402
import geodesy  # noqa: E402
import mapdata  # noqa: E402
import roadcorners  # noqa: E402
import roads  # noqa: E402
from test_genground_far import _Im  # noqa: E402
from test_genground_v3 import _Surf  # noqa: E402
from test_placement import carriageways  # noqa: E402
from test_roadcorners import crossing  # noqa: E402
from test_roads import FRAME, features  # noqa: E402
from test_tq448_shed_memory import BOUNDS, canon  # noqa: E402

IDLE = mapdata.SWEEP_IDLE_S


def layer(f, cell="c"):
    """f as MapData decodes a roads layer (its cell on it)."""
    f.__dict__["_bnge_cell"] = (cell, "roads", "{}")
    return f


def bare_mapdata():
    """A MapData's memory cache alone (no files, no network)."""
    md = mapdata.MapData.__new__(mapdata.MapData)
    md._mem, md._mem_bytes, md._mem_lock = OrderedDict(), 0, threading.Lock()
    return md


class SweepTest(unittest.TestCase):
    def setUp(self):
        self.t = [1000.0]
        clock = mock.Mock(wraps=time, monotonic=lambda: self.t[0])
        for obj, name, new in ((roads, "_PLACEMENT_LRU", []), (roadcorners, "_CACHE", OrderedDict()),
                               (roads, "time", clock), (roadcorners, "time", clock)):
            p = mock.patch.object(obj, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.md = bare_mapdata()

    def keep(self, name, f):
        self.md._remember((name, "roads"), (f, None, 60e6))

    def ask(self, cells):
        return roads.placement_context(cells), roadcorners._entry(cells, frame=FRAME, bounds=BOUNDS)

    def kept(self):
        return len(roads._PLACEMENT_LRU), len(roadcorners._CACHE)

    def test_every_layer_kept_stays(self):
        a, b = layer(crossing(), "a"), layer(carriageways()[0], "b")
        self.keep("a", a)
        self.keep("b", b)
        got = self.ask([a, b])
        self.t[0] += 100 * IDLE
        self.md.sweep_memos()
        self.assertEqual(self.kept(), (1, 1), "hours old, but its layers are the map data's own: the next ask hits")
        again = self.ask([a, b])
        self.assertIs(again[0], got[0])
        self.assertIs(again[1], got[1])

    def test_a_dropped_layers_entries_go_once_nobody_asks(self):
        """Fresh: kept (a build under way holds the old layers); asked for within IDLE: kept; then let go, and the
        layer with them by its reference counts alone (the server's own process sheds without a collection)."""
        a, b = layer(crossing(), "a"), layer(carriageways()[0], "b")
        with mock.patch.object(mapdata, "MEM_MB", 128):
            self.keep("a", a)
            self.keep("b", b)
            self.ask([a, b])[0].joints(b, 0, str(b.ids[0]))
            before = canon(self.ask([a, b])[1])
            self.keep("c", layer(crossing(), "c"))      # (over MEM_MB: a's layer goes)
        self.assertNotIn(("a", "roads"), self.md._mem)
        self.md.sweep_memos()
        self.assertEqual(self.kept(), (1, 1), "just asked for")
        self.t[0] += 0.75 * IDLE
        self.ask([a, b])
        self.t[0] += 0.75 * IDLE
        self.md.sweep_memos()
        self.assertEqual(self.kept(), (1, 1), "asked for within IDLE: its build still runs")
        self.t[0] += 0.3 * IDLE
        gone, stays = weakref.ref(a), weakref.ref(b)
        gc.collect()
        gc.disable()
        try:
            self.md.sweep_memos()
            self.assertEqual(self.kept(), (0, 0))
            self.assertIsNotNone(gone(), "(the test's own reference)")
            del a
            self.assertIsNone(gone(), "nothing else held the dropped layer")
        finally:
            gc.enable()
        self.assertIsNotNone(stays(), "the map data's own layer stays")
        new = layer(crossing(), "a")                    # (decoded again: the same entry)
        self.assertEqual(canon(self.ask([new, b])[1]), before)

    def test_only_map_layers_and_only_the_stale_ones(self):
        plain, a, old = crossing(), layer(crossing(), "a"), layer(crossing(), "old")
        self.keep("a", a)
        for f in (plain, a, old):
            self.ask([f])
        self.t[0] += 2 * IDLE
        self.md.sweep_memos()
        self.assertEqual([p.cells[0] for _k, p in roads._PLACEMENT_LRU], [plain, a], "in their order")
        self.assertEqual([v[0][0][0] for v in roadcorners._CACHE.values()], [plain, a])

    def test_the_ids_of_empty_cells_stay_taken(self):
        """The Placement's key names the empty layers too, which its cells leave out: freed, another layer could have
        been made at the same id and got this Placement."""
        f, empty = crossing(), features([], [])
        self.assertEqual(len(empty), 0)
        pl = roads.placement_context([f, empty])
        self.assertEqual(pl.cells, [f])
        ref = weakref.ref(empty)
        del empty
        self.assertIsNotNone(ref(), "alive while the entry names its id")
        roads.clear_placements()
        del pl
        self.assertIsNone(ref())

    def test_an_empty_dropped_layer_makes_it_stale(self):
        f, empty = layer(crossing(), "a"), layer(features([], []), "e")
        self.keep("a", f)
        roads.placement_context([f, empty])
        self.t[0] += 2 * IDLE
        self.md.sweep_memos()
        self.assertEqual(roads._PLACEMENT_LRU, [], "no new asker has that empty layer")

    def test_sweeps_beside_builds(self):
        """Swept without pause (nothing counted as in use) and cleared while other threads ask: the same results, no
        error."""
        fs = [layer(crossing(), "a"), layer(carriageways()[0], "b")]
        want = []
        for f in fs:
            pl, e = self.ask([f])
            want.append((canon(e), [pl.joints(f, i, str(f.ids[i])) for i in range(len(f))]))
        errs, stop = [], threading.Event()

        def build(k):
            try:
                for n in range(25):
                    f = fs[(k + n) % 2]
                    pl, e = self.ask([f])
                    got = (canon(e), [pl.joints(f, i, str(f.ids[i])) for i in range(len(f))])
                    self.assertEqual(got, want[(k + n) % 2])
            except BaseException as ex:
                errs.append(ex)

        def sweeper():
            try:
                while not stop.is_set():
                    self.md.sweep_memos()
                    roads.clear_placements()
                    roadcorners.clear_memory()
            except BaseException as ex:
                errs.append(ex)
        with mock.patch.object(mapdata, "SWEEP_IDLE_S", 0.0):
            ts = [threading.Thread(target=build, args=(k,)) for k in range(3)]
            s = threading.Thread(target=sweeper)
            s.start()
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            stop.set()
            s.join()
        self.assertEqual(errs, [])


class RegisteredTest(unittest.TestCase):
    def test_sweep_runs_each_and_outlives_an_error(self):
        ran = []

        def bad():
            raise ValueError("a sweep that fails")
        with mock.patch.object(budget, "_sweepers", []):
            budget.register_sweep(bad)
            budget.register_sweep(lambda: ran.append(1))
            budget.sweep()
        self.assertEqual(ran, [1])

    def test_the_servers_own_thread_and_the_workers_sweep(self):
        done = threading.Event()

        def once():
            done.set()
            raise SystemExit            # (ends the thread: sweep passes on an Exception only)
        for start in (budget.tree_publisher, lambda: threading.Thread(target=budget._idle_loop, daemon=True).start()):
            done.clear()
            with mock.patch.object(budget, "_sweepers", [once]), mock.patch.object(budget, "IDLE_CHECK_S", 0.01):
                start()
                self.assertTrue(done.wait(10))


class GenGroundClearTest(unittest.TestCase):
    """genground.clear_memory: the fields and the older far squares let go, what is asked next the same bits."""

    def setUp(self):
        gg._far_sq.clear()
        gg.clear_memory()
        self.addCleanup(gg.clear_memory)
        self.addCleanup(gg._far_sq.clear)
        p = mock.patch.object(gg, "ON", True)
        p.start()
        self.addCleanup(p.stop)
        self.frame = geodesy.EnuFrame(40.877, -77.566)

    def test_fields(self):
        sf = _Surf()
        gg.texel_fields(self.frame, -640.5, -576.5, 256.0, 256, sf)
        want, _ = gg.texel_fields(self.frame, -512.5, -640.5, 256.0, 256, sf)      # (its overlap reused)
        self.assertTrue(gg._fields_last)
        gg.clear_memory()
        self.assertEqual(gg._fields_last, [])
        got, ok = gg.texel_fields(self.frame, -512.5, -640.5, 256.0, 256, sf)
        self.assertTrue(ok)
        for n in gg.FIELD_NAMES:
            self.assertEqual((got[n].dtype, got[n].tobytes()), (want[n].dtype, want[n].tobytes()), n)

    def test_far_squares(self):
        im = _Im()
        want, used = gg.render_far(im, self.frame, 768.0, 768.0, 512.0, 256, None, None)
        self.assertEqual(len(gg._far_sq), 4)
        gg.clear_memory()
        self.assertEqual(len(gg._far_sq), 4)        # (new ones stay: the next tiles share them)
        now = gg._now()
        with mock.patch.object(gg, "_now", lambda: now + gg.FAR_SHED_S + 5.0):
            gg.clear_memory()
        self.assertEqual(gg._far_sq, {})
        got, used2 = gg.render_far(im, self.frame, 768.0, 768.0, 512.0, 256, None, None)
        self.assertEqual((got.dtype, got.tobytes(), used2), (want.dtype, want.tobytes(), used))

    def test_cleared_while_builds_run(self):
        im, sf = _Im(), _Surf()
        want = gg.render_far(im, self.frame, 768.0, 768.0, 512.0, 256, None, None)[0].tobytes()
        fields, _ = gg.texel_fields(self.frame, -512.5, -640.5, 128.0, 128, sf)
        errs, stop = [], threading.Event()

        def build():
            try:
                for _ in range(6):
                    self.assertEqual(gg.render_far(im, self.frame, 768.0, 768.0, 512.0, 256, None, None)[0].tobytes(),
                                     want)
                    got, _ok = gg.texel_fields(self.frame, -512.5, -640.5, 128.0, 128, sf)
                    for n in gg.FIELD_NAMES:
                        np.testing.assert_array_equal(got[n], fields[n], n)
            except BaseException as ex:
                errs.append(ex)

        def clear():
            while not stop.is_set():
                gg.clear_memory()
                time.sleep(0.001)
        p = mock.patch.object(gg, "FAR_SHED_S", -1.0)       # (every far square goes)
        p.start()
        self.addCleanup(p.stop)
        c, ts = threading.Thread(target=clear), [threading.Thread(target=build) for _ in range(3)]
        for t in [c] + ts:
            t.start()
        for t in ts:
            t.join()
        stop.set()
        c.join()
        self.assertEqual(errs, [])


if __name__ == "__main__":
    unittest.main()
