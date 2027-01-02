"""plancache: a cell's road plans shared between the server's processes: the same heights from the cache, one
process plans a cell while the others wait (not behind a less favoured one), stale locks, old runs pruned."""
import json
import os
import shutil
import sys
import tempfile
import threading
from types import SimpleNamespace
import time
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import grading  # noqa: E402
import mapcells  # noqa: E402
import plancache  # noqa: E402
import xproc  # noqa: E402
from test_grading import FakeMD  # noqa: E402
from test_roads import features, FRAME  # noqa: E402

KEY = (14, 4000, 6000)


class PlanCacheTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.environ[plancache.RUN_ENV] = "test"
        self.addCleanup(os.environ.pop, plancache.RUN_ENV, None)

    def grader(self, md, shared=True):
        g = grading.Grader(FRAME, md, lambda la, lo: 10.0 + 0.01 * np.asarray(la) * 0)
        if shared:
            g.shared = plancache.for_grader(self.dir, g, None, None)
        return g

    def _plan(self, i, **fields):
        xy = np.array([[0.0, 0.0], [10.0, 1.0 + i], [20.0, -0.0]])
        p = grading.Plan(xy, np.array([1.0, -0.0, 3.5 + i]), 3.25, (True, False), fields.pop("cut", None), 3.0 + i)
        widen = fields.pop("widen", None)
        for k, v in fields.items():
            setattr(p, k, v)
        if widen is not None:
            grading.set_widen(p, widen)
        return (100 + i, p)

    def _plans(self):
        cut = np.arange(6.0).reshape(3, 2)
        return [self._plan(0), self._plan(1, tunnel_ramp=True, rid=7, rank=3, cut=cut),
                self._plan(2, tunnel_mouth=True, open_tunnel=True, bank=np.array([0.1, -0.0, 0.2])),
                self._plan(3, steep=True, surface_width=True, max_wall=2.5, widen=np.array([0.0, 1.5, 0.0])),
                self._plan(4, cut=cut + 9.0, bank=np.zeros(3), widen=np.ones(3))]

    def _same_plan(self, a, b):
        for name in grading.Plan.__slots__:         # (every field: a later one cannot be lost unnoticed)
            # (mouth has no value but while a road stage is made: grading.Plan)
            x, y = (getattr(p, name, None) if name == "mouth" else getattr(p, name) for p in (a, b))
            if isinstance(x, np.ndarray):
                self.assertEqual((x.dtype, x.shape, x.tobytes()), (y.dtype, y.shape, y.tobytes()), name)
            else:
                self.assertEqual(x, y, name)

    def test_every_plan_field_comes_back(self):
        """Through the JSON fields and an npz as store writes them, under a prefix too."""
        plans = self._plans()
        flags = {n for n in grading.Plan.__slots__ if isinstance(getattr(plans[0][1], n, None), bool)}
        for n in flags:                 # (a new flag must be set in _plans, so that its loss shows)
            self.assertTrue(any(getattr(p, n) for _f, p in plans), n)
        for pre in ("", "s"):
            arrays = {}
            plancache._pack_plans(arrays, plans, pre)
            path = os.path.join(self.dir, "plans.npz")
            np.savez(path, **arrays)
            meta = json.loads(json.dumps(plancache._plans_meta(plans)))
            with np.load(path, allow_pickle=False) as f:
                got = plancache._plans_from(meta, f, pre)
            self.assertEqual([f for f, _p in got], [f for f, _p in plans])
            for (_f, a), (_g, b) in zip(plans, got):
                self._same_plan(a, b)

    def test_road_stage_fields(self):
        """Every plan field comes back from a road stage too, the tunnel flags with them (tunnel_ramp is set while the
        stage is made: a process that adopted one planned the cell without it), through the stage's file as well."""
        plans = self._plans()
        arrays = {}
        plancache._pack_plans(arrays, plans)
        meta = json.loads(json.dumps(plancache._plans_meta(plans)))
        cache = plancache.PlanCache(self.dir, "s")
        self.assertEqual(cache.stage_claim(KEY), (None, True))
        self.assertTrue(cache.stage_store(KEY, plans, [], False))
        cache.stage_release(KEY)
        for got in (plancache._plans_from(meta, arrays, stage=True), cache.stage_load(KEY)[0]):
            self.assertEqual([f for f, _p in got], [f for f, _p in plans])
            for (_f, a), (_g, b) in zip(plans, got):
                self._same_plan(a, b)

    def test_pack_refuses_mixed_arrays(self):
        with self.assertRaises(ValueError):
            plancache._pack({}, "p", [np.zeros(2), np.zeros(2, np.float32)])
        arrays = {}
        plancache._pack(arrays, "p", [])
        self.assertEqual((list(arrays), arrays["p_n"].dtype, len(arrays["p_n"])), (["p_n"], np.dtype(np.int64), 0))

    def test_split_gives_views_and_mixed_shapes_are_refused(self):
        nan = np.array([0x7ff8000000000017], np.uint64).view(np.float64)[0]
        x = np.array([[0.0, nan], [-0.0, 1.0], [2.0, 3.0], [4.0, 5.0]])
        items = [x[::-2], x[:0], x[::2]]
        column = {}
        plancache._pack(column, "x", items)
        column["x"].flags.writeable = False
        parts = plancache._split(column, "x")
        self.assertEqual(len(parts), len(items))
        for part, item in zip(parts, items):
            self.assertEqual((part.shape, part.tobytes()), (item.shape, item.tobytes()))
            self.assertFalse(part.flags.writeable)
            if len(part):
                self.assertTrue(np.shares_memory(part, column["x"]))
        a = np.arange(6, dtype=np.float64).reshape(3, 2)
        arrays = {}
        with self.assertRaisesRegex(ValueError, "plancache: mixed arrays in xy"):
            plancache._pack(arrays, "xy", [a, a[:, :1]])
        self.assertEqual(list(arrays), ["xy_n"], "no payload")

    def test_road_ends_without_the_land_cover_have_their_own_plans(self):
        """A store without the built-up land cover (tools) grades other turning circles: not under the server's key."""
        import drivefeat
        f = features([[(-300, 20), (300, 20)]], ["residential"])

        def signature(urban):
            store = grading.PlanStore(FakeMD(f), lambda la, lo: la * 0, roadend_urban=urban)
            g = grading.Grader(FRAME, store.md, store.elev, store=store)
            return plancache.for_grader(self.dir, g, None, None).signature
        with mock.patch.object(drivefeat, "ENDS", True):
            self.assertNotEqual(signature(None), signature(lambda la, lo: la > 0))
        with mock.patch.object(drivefeat, "ENDS", False):
            self.assertEqual(signature(None), signature(lambda la, lo: la > 0))

    def test_delegated_cell_is_read_not_planned_here(self):
        """grading.PlanStore.delegate (the server's own process): the cell another process planned is read from the
        plan cache; when the delegate could not, it is planned here as before."""
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        a = self.grader(FakeMD(f))                  # (the other process)
        b = self.grader(FakeMD(f))
        asked = []

        def elsewhere(key):
            asked.append(key)
            a.store.planner_of_cell(key)._cell_plans(key)
            return True
        b.store.delegate = elsewhere
        za = a.apply(la, lo, np.full(50, 10.0))
        shutil.rmtree(os.path.join(self.dir, "plans"), True)     # (b asks first: the delegate plans them, in a)
        a = self.grader(FakeMD(f))
        made = []
        orig = grading._Planner._make_cell
        with mock.patch.object(grading._Planner, "_make_cell", lambda self, key: made.append(key) or orig(self, key)):
            zb = b.apply(la, lo, np.full(50, 10.0))
        self.assertEqual(made, [])                  # (nothing planned in b's process: read)
        np.testing.assert_array_equal(za, zb)
        c = self.grader(FakeMD(f))
        c.store.delegate = lambda key: (_ for _ in ()).throw(RuntimeError("no worker"))
        shutil.rmtree(os.path.join(self.dir, "plans"), True)
        zc = c.apply(la, lo, np.full(50, 10.0))     # (planned here after all)
        np.testing.assert_array_equal(za, zc)

    def test_other_process_reads_the_same_heights(self):
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        a = self.grader(FakeMD(f))
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        za = a.apply(la, lo, np.zeros(50))
        md = FakeMD(f)
        b = self.grader(md)                     # (another process: its own Grader over the same cache)
        zb = b.apply(la, lo, np.zeros(50))
        self.assertEqual(md.calls, 0, "no road data fetched: the plans came from the cache")
        self.assertGreater(b.shared.stats["read"], 0)
        self.assertTrue(np.array_equal(za, zb))
        self.assertTrue(np.array_equal(self.grader(FakeMD(f), shared=False).apply(la, lo, np.zeros(50)), za),
                        "the same as without the cache")

    def test_complete_plans_kept_for_the_next_run(self):
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        za = self.grader(FakeMD(f)).apply(la, lo, np.zeros(50))
        os.environ[plancache.RUN_ENV] = "next"          # (a later server run: its own run folder, empty)
        md = FakeMD(f)
        b = self.grader(md)
        zb = b.apply(la, lo, np.zeros(50))
        self.assertEqual(md.calls, 0, "planned in the last run: read from the revisit cache")
        self.assertTrue(np.array_equal(za, zb))

    def test_has(self):
        """PlanCache.has: a cell's plans on disk, this run's or (a later run) the revisit cache's; nothing read."""
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        a = self.grader(FakeMD(f))
        keys = sorted({k for pl, idx in a.store.planners_of(np.asarray(la), np.asarray(lo))
                       for k in pl._keys(np.asarray(la)[idx], np.asarray(lo)[idx])})
        self.assertFalse(any(a.shared.has(k) for k in keys), "nothing planned yet")
        a.apply(la, lo, np.zeros(50))
        self.assertTrue(all(a.shared.has(k) for k in keys), "this run's plans")
        os.environ[plancache.RUN_ENV] = "next"          # (a later server run: its own run folder, empty)
        b = self.grader(FakeMD(f))
        self.assertTrue(all(b.shared.has(k) for k in keys), "the revisit cache's copy")
        self.assertFalse(b.shared.has((14, 1, 1)), "another cell")

    def test_incomplete_plans_not_kept(self):
        import revisit
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)

        def faulty(la_, lo_):           # (an elevation download failed while planning)
            revisit.fault()
            return 10.0 + 0.0 * np.asarray(la_)
        g = grading.Grader(FRAME, FakeMD(f), faulty)
        g.shared = plancache.for_grader(self.dir, g, None, None)
        g.apply(la, lo, np.zeros(50))
        os.environ[plancache.RUN_ENV] = "next"
        md = FakeMD(f)
        self.grader(md).apply(la, lo, np.zeros(50))
        self.assertGreater(md.calls, 0, "planned again: the last run's plans were not complete")

    def test_no_run_no_cache(self):
        os.environ.pop(plancache.RUN_ENV, None)
        self.assertIsNone(plancache.for_grader(self.dir, self.grader(FakeMD(None), False), None, None))

    def test_waits_for_an_equal_planner(self):
        c = plancache.PlanCache(self.dir, "s")
        state, mine = c.claim(KEY)
        self.assertEqual((state, mine), (None, True))
        other = plancache.PlanCache(self.dir, "s")
        got = []
        t = threading.Thread(target=lambda: got.append(other.claim(KEY)))
        t.start()
        time.sleep(0.3)
        self.assertEqual(got, [], "waiting")
        c.store(KEY, [], [], [], [])
        c.release(KEY)
        t.join(5)
        self.assertEqual(got[0][1], False)
        self.assertEqual(got[0][0], ([], [], [], [], [], None))     # (the corrected decks, then the road stage: none)
        self.assertEqual(other.stats["waited"], 1)

    def test_long_wait_logged_with_its_holder(self):
        """A wait for another process's plans past LONG_WAIT_S is logged with the cell and that process (a road tile
        "may be stuck": whose plans it waited for)."""
        c = plancache.PlanCache(self.dir, "s")
        c.claim(KEY)
        other = plancache.PlanCache(self.dir, "s")
        got = []
        with mock.patch.object(plancache, "LONG_WAIT_S", 0.2), self.assertLogs("earthd.plancache", "WARNING") as cm:
            t = threading.Thread(target=lambda: got.append(other.claim(KEY)))
            t.start()
            time.sleep(0.4)
            c.store(KEY, [], [], [], [])
            c.release(KEY)
            t.join(5)
        self.assertIn(str(os.getpid()), cm.output[0])
        self.assertIn("they came", cm.output[0])

    def test_does_not_wait_behind_a_less_favoured_planner(self):
        c = plancache.PlanCache(self.dir, "s")
        with mock.patch.object(xproc, "PRIORITY", 5):
            self.assertEqual(c.claim(KEY), (None, True))
        t0 = time.monotonic()
        self.assertEqual(c.claim(KEY), (None, False), "plans it itself")
        self.assertLess(time.monotonic() - t0, 0.5)

    def test_stale_lock_taken_over(self):
        c = plancache.PlanCache(self.dir, "s")
        self.assertEqual(c.claim(KEY), (None, True))
        lock = c._path(KEY) + ".lock"
        old = time.time() - xproc.STALE_S - 5
        os.utime(lock, (old, old))
        self.assertEqual(c.claim(KEY), (None, True))

    def test_failed_fetch_not_stored(self):
        class Failing:
            def cell(self, key, layers=None, kind=None):
                raise OSError("offline")
        g = self.grader(Failing())
        la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0]), np.array([0.0]), 0.0)
        g.apply(la, lo, np.zeros(1))
        self.assertEqual(g.shared.stats["written"], 0)
        locks = [n for _r, _d, fs in os.walk(self.dir) for n in fs if n.endswith(".lock")]
        self.assertEqual(locks, [], "its lock released")

    def test_prune_old_runs(self):
        root = os.path.join(self.dir, "plans")
        for run in ("old", "new"):
            os.makedirs(os.path.join(root, run, "anchor", "sig"))
        old = time.time() - plancache.KEEP_S - 60
        for d in ("old", "old/anchor", "old/anchor/sig", "new", "new/anchor"):
            os.utime(os.path.join(root, d), (old, old))
        self.assertEqual(plancache.prune(root), 1)
        self.assertEqual(os.listdir(root), ["new"], "a run still writing (its newest folder) is kept")

    def test_prune_sees_the_salted_signature_folder(self):
        """tq557 iso-F (Codex designF P2-4): a run's cells under r10/iso1/<sig> (frames_dir): a run writing only there
        is kept."""
        root = os.path.join(self.dir, "plans")
        for run in ("old", "new"):
            os.makedirs(plancache.PlanCache(os.path.join(root, run), "sig").dir)
        old = time.time() - plancache.KEEP_S - 60
        for run in ("old", "new"):
            subs = ["", plancache.FRAMES, os.path.join(plancache.FRAMES, "iso1")]
            if run == "old":
                subs.append(os.path.join(plancache.FRAMES, "iso1", "sig"))
            for sub in subs:
                os.utime(os.path.join(root, run, sub), (old, old))
        self.assertEqual(plancache.prune(root), 1)
        self.assertEqual(os.listdir(root), ["new"], "its signature folder written lately: kept")


class ShortStatusRaceTest(unittest.TestCase):
    """(tq431) A cell's plans made short of something are replaced in the run's folder by complete ones (a late try):
    a reader never takes the old short plans as complete. The order of store's steps is forced by a hook on its
    os.replace (no sleeps): a reader runs exactly between them."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.w = plancache.PlanCache(self.dir, "s")

    @staticmethod
    def plans(z):
        return [("f1", grading.Plan(np.array([[0.0, 0.0], [10.0, 0.0]]), np.full(2, float(z)), 3.0))]

    def store(self, z, persist):
        return self.w.store(KEY, self.plans(z), [], [], [], persist=persist)

    @staticmethod
    def read(cache):
        """(z of the plans load read, is_short, known_complete), or None."""
        got = cache.load(KEY)
        if got is None:
            return None
        return float(got[0][0][1].z[0]), cache.is_short(KEY), cache.known_complete(KEY)

    def around_replace(self, before=None, after=None, fail=False):
        """A patch of os.replace: before / after run around the replace of the cell's plan file (fail: it raises)."""
        real = os.replace
        path = self.w._path(KEY)

        def hooked(src, dst):
            if dst != path:
                return real(src, dst)
            if before is not None:
                before()
            if fail:
                raise PermissionError("the plan file is held open (Windows)")
            real(src, dst)
            if after is not None:
                after()
        return mock.patch.object(plancache.os, "replace", hooked)

    def test_a_reader_between_the_steps_of_a_complete_store_never_reads_the_old_short_plans_complete(self):
        """T1 (Codex's repro, tq428 codex-diff4): a short 50 m plan, then a clean 10 m store; a fresh (late) reader and
        a plain one read just before and just after its replace. Each reads nothing, the new plans, or the old ones
        short: never the old 50 m plans as complete."""
        self.store(50.0, persist=False)
        fresh = plancache.PlanCache(self.dir, "s")
        fresh.fresh = True
        seen = []

        def look():
            seen.append((self.read(fresh), self.read(plancache.PlanCache(self.dir, "s"))))
        with self.around_replace(before=look, after=look):
            self.assertTrue(self.store(10.0, persist=True))
        self.assertEqual(len(seen), 2)
        for got in (g for pair in seen for g in pair):
            if got is not None and got[0] == 50.0:
                self.assertTrue(got[1], f"the old short plans read as not short: {seen}")
                self.assertFalse(got[2], f"the old short plans read as known complete: {seen}")
        self.assertEqual(self.read(plancache.PlanCache(self.dir, "s")), (10.0, False, True), "then: the new plans")

    def test_a_planner_taken_over_never_puts_its_short_plans_over_the_new_ones_complete_plans(self):
        """Another process took its claim over and stores complete plans, before this one's short store or in the
        middle of it (its marker written, its replace not yet done)."""
        lock = self.w._path(KEY) + ".lock"

        def new():
            with xproc._guard(xproc.where(lock), 30.0) as g:
                self.assertTrue(g.ok)
                with open(xproc.where(lock), "w") as f:
                    f.write("1 0 1 another")
            plancache.PlanCache(self.dir, "s").store(KEY, self.plans(10.0), [], [], [], persist=True)
        for when in ("before", "in the middle"):
            with self.subTest(when):
                shutil.rmtree(self.w.dir, True)
                self.assertEqual(self.w.claim(KEY), (None, True))
                t = threading.Thread(target=new)
                if when == "before":
                    t.start()
                    t.join()
                    self.store(50.0, persist=False)
                else:
                    def middle():
                        if t.ident is None:
                            t.start()
                            t.join(1.0)     # (ends here unless the store holds the claim's guard)
                    with self.around_replace(before=middle):
                        self.store(50.0, persist=False)
                    t.join()
                self.w.release(KEY)
                self.assertEqual(self.read(plancache.PlanCache(self.dir, "s")), (10.0, False, True))
                self.assertEqual([n for n in os.listdir(self.w.dir) if n.endswith(".tmp")], [])

    def test_is_short_answers_for_the_plans_load_read(self):
        """T2: is_short / known_complete answer for the plans this thread's load read, by the ".short" marker as it was
        BEFORE the file was opened: a complete store after the load, or between the marker's check and the file's
        open, does not make short plans read complete."""
        self.store(50.0, persist=False)
        r = plancache.PlanCache(self.dir, "s")
        self.assertEqual(r.load(KEY)[0][0][1].z[0], 50.0)
        self.store(10.0, persist=True)
        self.assertTrue(r.is_short(KEY), "the short plans it read")
        self.assertFalse(r.known_complete(KEY))
        # (the marker seen, then a complete store, then the file opened: the status seen before the open stands)
        self.store(50.0, persist=False)
        q = plancache.PlanCache(self.dir, "s")
        real = np.load
        once = []

        def load(*a, **k):
            if not once:
                once.append(1)
                self.store(10.0, persist=True)
            return real(*a, **k)
        with mock.patch.object(plancache.np, "load", load):
            got = self.read(q)
        self.assertEqual(once, [1])
        self.assertEqual(got, (10.0, True, False), "read short: its marker was there when load looked")

    def test_a_short_store_between_the_marker_check_and_the_open_reads_short(self):
        """T4 (Codex, impl review): a complete file without a marker; load checks the marker, then, before it opens the
        file, a claimant replans the cell short (touch ".short", replace). load reads the new short plans: short, as
        the marker after the read says."""
        self.store(10.0, persist=True)
        q = plancache.PlanCache(self.dir, "s")
        real = np.load
        once = []

        def load(*a, **k):
            if not once:
                once.append(1)
                self.store(50.0, persist=False)
            return real(*a, **k)
        with mock.patch.object(plancache.np, "load", load):
            got = self.read(q)
        self.assertEqual(once, [1])
        self.assertEqual(got, (50.0, True, False), "the short plans it read, read short")

    def test_a_failed_complete_replace_leaves_the_old_short_plans_short(self):
        """T3: a complete store whose replace fails (a reader holds the file on Windows; a process killed there) leaves
        the old short plans, and a new reader reads them short."""
        self.store(50.0, persist=False)
        with self.around_replace(fail=True):
            self.assertFalse(self.store(10.0, persist=True))
        self.assertTrue(os.path.exists(self.w._path(KEY) + ".short"))
        self.assertEqual(self.read(plancache.PlanCache(self.dir, "s")), (50.0, True, False))
        fresh = plancache.PlanCache(self.dir, "s")
        fresh.fresh = True
        self.assertIsNone(fresh.load(KEY), "a late retry's reader does not read them")


class PortalStageTest(unittest.TestCase):
    """(t1k) A tunnel's portals are graded by its cells' road stage alone (grading._Planner._cell_road_plans), the same
    whether those cells are planned yet, here, in another process (the run's plan cache) or in an earlier run (the
    revisit cache): where the cell's plans replaced some of the stage's under their own ids (an underwater tunnel's
    lowered approaches, _approach_plans) the stage is kept beside them (stages, plancache's s* groups)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.environ[plancache.RUN_ENV] = "test"
        self.addCleanup(os.environ.pop, plancache.RUN_ENV, None)
        import roads

        def lowered(plans, appr):       # (every road plan 1 m lower under its own id, as an approach's)
            return [(f, p) if grading.TUNNEL_TAG in f else (f, grading._replan(p, p.xy, np.asarray(p.z) - 1.0, cut=True))
                    for f, p in plans]
        for patch in (mock.patch.object(roads, "UNDERWATER_BOX", True),
                      mock.patch.object(grading._Planner, "_approach_plans", staticmethod(lowered)),
                      mock.patch.object(grading._Planner, "_approach_profiles", lambda self, key: [])):
            patch.start()
            self.addCleanup(patch.stop)

    def grader(self, md, shared=True):
        g = grading.Grader(FRAME, md, lambda la, lo: 10.0 + 0.01 * np.asarray(la) * 0)
        if shared:
            g.shared = plancache.for_grader(self.dir, g, None, None)
        return g

    @staticmethod
    def zs(plans):
        return sorted((f, np.asarray(p.z, np.float64).tobytes()) for f, p in plans)

    def test_the_portals_ground_is_the_stage_planned_or_not(self):
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        cold = self.grader(FakeMD(f), shared=False)
        zc = cold.apply(la, lo, np.zeros(50), grading.ROAD_LIFT, roads_only=True)     # (nothing planned yet)
        a = self.grader(FakeMD(f))
        za = a.apply(la, lo, np.zeros(50))                      # (planned: their roads 1 m lower)
        self.assertFalse(np.array_equal(za, a.apply(la, lo, np.zeros(50), grading.ROAD_LIFT, roads_only=True)))
        keys = sorted({k for pl, idx in a.store.planners_of(np.asarray(la), np.asarray(lo))
                       for k in pl._keys(np.asarray(la)[idx], np.asarray(lo)[idx])})
        for key in keys:
            pl = a.store.planner_of_cell(key)
            if not pl.cells.get(key):
                continue
            self.assertIn(key, pl.stages, "the stage kept beside the plans that replaced its plans")
            st = self.zs(cold.store.planner_of_cell(key)._road_stage(key)[1])
            self.assertEqual(self.zs(pl._cell_road_plans(key)), st, "planned here")
            got = a.shared.load(key)
            self.assertEqual(self.zs(got[5]), st, "the stage in the plans' own file")
            self.assertNotEqual(self.zs([(f_, p) for f_, p in got[0] if grading.TUNNEL_TAG not in f_]), st)
        warm = self.grader(FakeMD(f))                           # (another process: the plans from the run's cache)
        np.testing.assert_array_equal(warm.apply(la, lo, np.zeros(50), grading.ROAD_LIFT, roads_only=True), zc)
        np.testing.assert_array_equal(a.apply(la, lo, np.zeros(50), grading.ROAD_LIFT, roads_only=True), zc)
        os.environ[plancache.RUN_ENV] = "next"                  # (a later run: the revisit cache's copy)
        md = FakeMD(f)
        later = self.grader(md)
        np.testing.assert_array_equal(later.apply(la, lo, np.zeros(50)), za)
        self.assertEqual(md.calls, 0, "read from the revisit cache")
        np.testing.assert_array_equal(later.apply(la, lo, np.zeros(50), grading.ROAD_LIFT, roads_only=True), zc)

    def test_no_stage_where_nothing_was_replaced(self):
        """Default mode (no underwater box): the plans' files as before, no stage in them."""
        import roads
        with mock.patch.object(roads, "UNDERWATER_BOX", False):
            f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
            la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
            a = self.grader(FakeMD(f))
            a.apply(la, lo, np.zeros(50))
            for pl in a.store.planners_of(np.asarray(la), np.asarray(lo)):
                self.assertEqual(pl[0].stages, {})
            for key in [k for pl, _i in a.store.planners_of(np.asarray(la), np.asarray(lo)) for k in pl.cells]:
                got = a.shared.load(key)
                if got is not None:
                    self.assertIsNone(got[5])


class RoadStageTest(unittest.TestCase):
    """A cell's road stage shared by the run's processes (plancache's stage_*, earthfast's stageshare; grading
    _Planner._road_stage): made by one, read by the others, the same plans and heights as each making its own."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.environ[plancache.RUN_ENV] = "test"
        self.addCleanup(os.environ.pop, plancache.RUN_ENV, None)

    def other_pid(self):
        """Another live process's id (a child that sleeps; os.getppid is not there on every platform's test host)."""
        import subprocess
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p.pid

    @staticmethod
    def uptime_ms():
        """The machine's uptime clock, as the claims' (stageshare.rs uptime_ms)."""
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_uint64
            return int(ctypes.windll.kernel32.GetTickCount64())
        try:
            with open("/proc/uptime") as fh:
                return int(float(fh.read().split()[0]) * 1000)
        except OSError:
            return int(time.time() * 1000)

    def grader(self, md, elev=None):
        g = grading.Grader(FRAME, md, elev or (lambda la, lo: 10.0 + 0.01 * np.asarray(la) * 0))
        g.shared = plancache.for_grader(self.dir, g, None, None)
        return g

    def cells(self, g, la, lo):
        return sorted({k for pl, idx in g.store.planners_of(np.asarray(la), np.asarray(lo))
                       for k in pl._keys(np.asarray(la)[idx], np.asarray(lo)[idx])})

    def test_round_trip_is_exact(self):
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        a = self.grader(FakeMD(f))
        key = self.cells(a, la, lo)[0]
        pl = a.store.planner_of_cell(key)
        feats, plans, keeps = pl._road_stage(key)
        self.assertGreater(len(plans), 0)
        self.assertGreater(a.shared.stats.get("stage_written", 0), 0, "kept for the run's other processes")
        got = a.shared.stage_load(key)
        self.assertIsNotNone(got)
        rp, rk, short, decks = got
        self.assertFalse(short)
        self.assertEqual(decks, grading.deck_patches_id(pl._cell_deck_patches(key)))
        self.assertEqual([fid for fid, _p in rp], [fid for fid, _p in plans])
        for (_f, x), (_g, y) in zip(plans, rp):
            for name in ("xy", "z", "cut", "bank", "widen"):
                u, v = getattr(x, name), getattr(y, name)
                self.assertEqual(u is None, v is None, name)
                if u is not None:
                    self.assertEqual((np.asarray(u).dtype, np.asarray(u).shape), (v.dtype, v.shape), name)
                    self.assertEqual(np.ascontiguousarray(u).tobytes(), v.tobytes(), name)
                    self.assertTrue(v.flags.writeable, "arrays of the reader's own")
            self.assertEqual((x.half, x.abut, x.road_half, x.rid, x.rank, x.max_wall, x.steep, x.bbox),
                             (y.half, y.abut, y.road_half, y.rid, y.rank, y.max_wall, y.steep, y.bbox))
        self.assertEqual(len(rk), len(keeps))

    def test_a_stage_keeps_every_mark_of_a_plan(self):
        """All a whole plan keeps, the tunnels' marks too: a stage kept its own shorter list without them."""
        xy, z = np.array([[0.0, 0.0], [10.0, 0.0]]), np.array([1.0, 2.0])
        marks = ("steep", "open_tunnel", "tunnel_ramp", "tunnel_mouth", "surface_width")
        plans = [("none", grading.Plan(xy, z, 3.0))]
        for name in marks:
            plans.append((name, grading.Plan(xy, z, 3.0)))
            setattr(plans[-1][1], name, True)
        c = plancache.PlanCache(self.dir, "s")
        self.assertEqual(c.stage_claim(KEY), (None, True))
        self.assertTrue(c.stage_store(KEY, plans, [], False))
        got = c.stage_load(KEY)[0]
        c.stage_release(KEY)
        self.assertEqual([(fid, [m for m in marks if getattr(p, m)]) for fid, p in got],
                         [("none", [])] + [(m, [m]) for m in marks])

    def test_a_tunnels_approach_planned_from_an_adopted_stage_is_clear(self):
        """The approach is marked while the stage is made (_approach_plans: Plan.tunnel_ramp). A process that took the
        stage planned the cell without the mark: a small street 7 m over the approach's lanes kept its ground in them."""
        import roads
        f = features([[(-300, 0), (300, 0)], [(-300, 4), (300, 4)]], ["motorway", "residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.repeat(np.linspace(-200, 200, 41), 7), np.tile(np.linspace(-3, 3, 7), 41), 0.0)
        real = grading._Planner._make_cell_roads

        def planned(mark, share=True):
            def make(planner, key):
                got = real(planner, key)
                for _fid, p in got[1]:
                    if p.rank == grading.grade_rank(roads.Spec(14.0, "paved", False, "motorway")):
                        p.z, p.tunnel_ramp = np.asarray(p.z) - 7.0, mark
                return got
            self.dir = tempfile.mkdtemp()               # (a cache of its own: finished plans outlive a run)
            self.addCleanup(shutil.rmtree, self.dir, True)
            with mock.patch.object(grading._Planner, "_make_cell_roads", make), \
                    mock.patch.object(plancache, "STAGE_ON", share):
                g = self.grader(FakeMD(f))
                if share:
                    for key in self.cells(g, la, lo):
                        g.store.planner_of_cell(key)._road_stage(key)
                    g = self.grader(FakeMD(f))          # (another process: it takes the stages)
                z = g.apply(la, lo, np.zeros(len(la)))
            self.assertEqual(g.shared.stats.get("stage_read", 0) > 0, share)
            return z
        alone = planned(True, share=False)
        self.assertGreater(float(np.abs(alone - planned(False, share=False)).max()), 1.0, "the mark matters here")
        self.assertEqual(planned(True).tobytes(), alone.tobytes(), "the same heights as planned alone")

    def test_other_process_reads_the_stage_and_plans_the_same(self):
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        a = self.grader(FakeMD(f))
        for key in self.cells(a, la, lo):                   # (one process made the cells' road stages, not their plans)
            a.store.planner_of_cell(key)._road_stage(key)
            self.assertFalse(a.shared.has(key))
        b = self.grader(FakeMD(f))                          # (another process plans the cell: it takes the stage)
        with mock.patch.object(grading._Planner, "_make_cell_roads", side_effect=AssertionError("made again")):
            zb = b.apply(la, lo, np.zeros(50))
        self.assertGreater(b.shared.stats.get("stage_read", 0), 0)
        os.environ[plancache.RUN_ENV] = "alone"             # (a run where nothing was shared)
        with mock.patch.object(plancache, "STAGE_ON", False):
            c = self.grader(FakeMD(f))
            zc = c.apply(la, lo, np.zeros(50))
            self.assertEqual(c.shared.stats.get("stage_written", 0), 0)
        self.assertEqual(zb.tobytes(), zc.tobytes(), "the same heights as planned alone")

    def test_cells_planned_side_by_side_claim_no_stage(self):
        """A process planning several cells at once (a block's: one interpreter lock for all) takes no stage claim and
        keeps no stage for the others (they make their own meanwhile, as before), but reads theirs."""
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        a = self.grader(FakeMD(f))
        key = self.cells(a, la, lo)[0]
        with grading._STAGE_CROWD_LOCK:
            grading._STAGE_CROWD[0] += 2
        try:
            seen = []
            real = a.shared.stage_claim
            a.shared.stage_claim = lambda k, **kw: (seen.append(kw.get("hold")), real(k, **kw))[1]
            a.store.planner_of_cell(key)._road_stage(key)
            self.assertEqual(seen, [False])
            self.assertEqual(a.shared.stats.get("stage_written", 0), 0)
            self.assertIsNone(a.shared.stage_load(key))
            b = self.grader(FakeMD(f))
            self.assertEqual(b.shared.stage_claim(key), (None, True), "free for a process that makes it alone")
            p = grading.Plan(np.array([[0.0, 0.0], [10.0, 0.0]]), np.array([1.0, 2.0]), 3.0)
            b.shared.stage_store(key, [("a", p)], [], False)
            b.shared.stage_release(key)
            got, mine = a.shared.stage_claim(key, hold=False)
            self.assertEqual((got[0][0][0], mine), ("a", False), "another process's stage read")
        finally:
            with grading._STAGE_CROWD_LOCK:
                grading._STAGE_CROWD[0] -= 2
        self.assertEqual(grading._STAGE_CROWD[0], 0)

    def test_short_stage_read_short(self):
        import revisit
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)

        def faulty(la_, lo_):           # (an elevation download failed while the stage was made)
            revisit.fault()
            return 10.0 + 0.0 * np.asarray(la_)
        a = self.grader(FakeMD(f), faulty)
        key = self.cells(a, la, lo)[0]
        a.store.planner_of_cell(key)._road_stage(key)
        self.assertTrue(a.shared.stage_load(key)[2], "made short of something")
        b = self.grader(FakeMD(f))
        b.apply(la, lo, np.zeros(50))
        self.assertTrue(b.shared.is_short(key), "plans made from a short stage are short: not kept for later visits")

    def test_one_maker_the_others_wait(self):
        c = plancache.PlanCache(self.dir, "s")
        self.assertEqual(c.stage_claim(KEY), (None, True))
        other = plancache.PlanCache(self.dir, "s")
        with mock.patch.object(os, "getpid", return_value=self.other_pid()):    # (another live process asks)
            t0 = time.monotonic()
            self.assertEqual(other.stage_claim(KEY, wait_s=0.3), (None, False), "made there after the wait")
            self.assertGreaterEqual(time.monotonic() - t0, 0.3)
            got = []
            t = threading.Thread(target=lambda: got.append(other.stage_claim(KEY, wait_s=20.0)))
            t.start()
            time.sleep(0.2)
            self.assertEqual(got, [], "waiting")
            p = grading.Plan(np.array([[0.0, 0.0], [10.0, 0.0]]), np.array([1.0, 2.0]), 3.0)
            self.assertTrue(c.stage_store(KEY, [("a", p)], [], False))
            c.stage_release(KEY)
            t.join(5.0)
        self.assertEqual(len(got), 1)
        (plans, keeps, short, _decks), mine = got[0]
        self.assertFalse(mine)
        self.assertEqual((plans[0][0], plans[0][1].z.tolist(), keeps, short), ("a", [1.0, 2.0], [], False))

    def test_dead_or_less_favoured_holder_not_waited_for(self):
        c = plancache.PlanCache(self.dir, "s")
        path = c._stage_path(KEY)
        os.makedirs(os.path.dirname(path))
        with open(path + ".claim", "w") as fh:
            fh.write(f"1 0 4000000000 1 5 {self.uptime_ms()}")      # (its process is gone)
        self.assertEqual(c.stage_claim(KEY), (None, True), "taken over")
        c.stage_release(KEY)
        self.assertFalse(os.path.exists(path + ".claim"))
        with open(path + ".claim", "w") as fh:          # (a road tile's process, below this one)
            fh.write(f"1 3 {self.other_pid()} 0 7 {self.uptime_ms()}")
        t0 = time.monotonic()
        self.assertEqual(c.stage_claim(KEY), (None, False), "made here without the claim")
        self.assertLess(time.monotonic() - t0, 1.0)
        with xproc.favoured():                          # (itself a road tile's process on a first block's cell)
            with mock.patch.object(xproc, "PRIORITY", 3):
                self.assertEqual(xproc._rank("demand"), (1, 0))
        with mock.patch.object(xproc, "PRIORITY", 3):
            self.assertEqual(xproc._rank("demand"), (1, 3))

    def test_damaged_stage_made_again(self):
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        a = self.grader(FakeMD(f))
        key = self.cells(a, la, lo)[0]
        a.store.planner_of_cell(key)._road_stage(key)
        path = a.shared._stage_path(key)
        with open(path, "r+b") as fh:
            fh.seek(os.path.getsize(path) // 2)
            fh.write(b"\xff\xfe")
        self.assertIsNone(a.shared.stage_load(key))
        md = FakeMD(f)
        b = self.grader(md)
        made = b.store.planner_of_cell(key)._road_stage(key)
        self.assertGreater(md.calls, 0, "made here")
        self.assertGreater(b.shared.stats.get("stage_damaged", 0), 0)
        self.assertGreater(b.shared.stats.get("stage_written", 0), 0, "and written again, under its claim")
        self.assertFalse(os.path.exists(path + ".claim"))
        again = b.shared.stage_load(key)
        self.assertIsNotNone(again, "the run's other processes read it again")
        self.assertEqual([fid for fid, _p in again[0]], [fid for fid, _p in made[1]])
        with mock.patch.object(grading._Planner, "_make_cell_roads", side_effect=AssertionError("made again")):
            c = self.grader(FakeMD(f))
            self.assertIsNotNone(c.store.planner_of_cell(key)._road_stage(key))
        os.environ[plancache.RUN_ENV] = "alone"
        with mock.patch.object(plancache, "STAGE_ON", False):
            alone = self.grader(FakeMD(f)).apply(la, lo, np.zeros(50))
        os.environ[plancache.RUN_ENV] = "test"
        self.assertEqual(c.apply(la, lo, np.zeros(50)).tobytes(), alone.tobytes())

    def test_a_damaged_stage_is_repaired_by_one_process(self):
        """Readers of a damaged stage: one takes the claim to write it again, the others wait for it; a claim held
        for the repair by another process is not taken twice."""
        c = plancache.PlanCache(self.dir, "s")
        self.assertEqual(c.stage_claim(KEY), (None, True))
        p = grading.Plan(np.array([[0.0, 0.0], [10.0, 0.0]]), np.array([1.0, 2.0]), 3.0)
        self.assertTrue(c.stage_store(KEY, [("a", p)], [], False))
        c.stage_release(KEY)
        path = c._stage_path(KEY)
        with open(path, "r+b") as fh:
            fh.truncate(os.path.getsize(path) - 5)
        a, b = plancache.PlanCache(self.dir, "s"), plancache.PlanCache(self.dir, "s")
        self.assertEqual(a.stage_claim(KEY), (None, True), "the damaged file is its to write again")
        with mock.patch.object(os, "getpid", return_value=self.other_pid()):
            self.assertEqual(b.stage_claim(KEY, wait_s=0.3), (None, False), "another process waits, then makes its own")
            self.assertFalse(b.stage_store(KEY, [("b", p)], [], False), "without the claim it keeps nothing")
            got = []
            t = threading.Thread(target=lambda: got.append(b.stage_claim(KEY, wait_s=20.0)))
            t.start()
            time.sleep(0.2)
            self.assertEqual(got, [])
            self.assertTrue(a.stage_store(KEY, [("a", p)], [], False))
            a.stage_release(KEY)
            t.join(5.0)
        self.assertEqual((got[0][0][0][0][0], got[0][1]), ("a", False), "read once it is written again")

    def test_only_the_claims_owner_keeps_and_releases(self):
        """A claim taken over (its holder past the lease): the first owner's late result and release leave its
        successor's claim and result alone."""
        a, b = plancache.PlanCache(self.dir, "s"), plancache.PlanCache(self.dir, "s")
        self.assertEqual(a.stage_claim(KEY), (None, True))
        path = a._stage_path(KEY)
        with open(path + ".claim") as fh:
            f = fh.read().split()
        up = self.uptime_ms()       # (taken long ago on the uptime clock; a machine up for less than the lease, 300 s:
        f[5] = "0" if up > 300_000 else str(up + 600_000)       # before its restart, past the lease as well)
        with open(path + ".claim", "w") as fh:
            fh.write(" ".join(f))
        self.assertEqual(b.stage_claim(KEY), (None, True), "past its lease: taken over")
        p = grading.Plan(np.array([[0.0, 0.0], [10.0, 0.0]]), np.array([1.0, 2.0]), 3.0)
        self.assertFalse(a.stage_store(KEY, [("old", p)], [], False))
        a.stage_release(KEY)
        self.assertTrue(os.path.exists(path + ".claim"), "the successor's claim is still there")
        self.assertIsNone(b.stage_load(KEY))
        self.assertTrue(b.stage_store(KEY, [("new", p)], [], False))
        b.stage_release(KEY)
        self.assertFalse(os.path.exists(path + ".claim"))
        self.assertEqual(b.stage_load(KEY)[0][0][0], "new")

    def test_fault_in_the_deck_patches_makes_the_stage_short(self):
        """The cell's corrected decks are part of its road stage: made short of something (an elevation read that
        failed while they were prepared), the stage kept for the run is short, and a process that adopts it keeps
        no plans for later visits."""
        import revisit
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        a = self.grader(FakeMD(f))
        keys = self.cells(a, la, lo)

        def faulty(planner, key):       # (a side probe's elevation failed: fallback corrections)
            revisit.fault(here=True)
            return []
        with mock.patch.object(grading._Planner, "_cell_deck_patches", faulty):
            for key in keys:
                a.store.planner_of_cell(key)._road_stage(key)
        for key in keys:
            self.assertTrue(a.shared.stage_load(key)[2], "kept as short")
        b = self.grader(FakeMD(f))      # (its own reads all succeed)
        with mock.patch.object(grading._Planner, "_make_cell_roads", side_effect=AssertionError("made again")):
            b.apply(la, lo, np.zeros(50))
        for key in keys:
            self.assertTrue(b.shared.is_short(key), "plans from a short stage are short")
            self.assertFalse(revisit.has(self.dir, "plans", b.shared._revisit_key(key)), "and not kept for later visits")

    def test_deck_patches_say_they_are_short_at_every_read(self):
        """A deck's correction made while something it read failed is remembered as short: every later read of it
        (another cell's stage, the same cell's again) is short too, and an error while they are prepared is one."""
        import revisit
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        g = self.grader(FakeMD(f))
        pl = g.store.planner_of_cell(self.cells(g, la, lo)[0])
        decks = {("d", 1): (np.array([[0.0, 0.0], [30.0, 0.0]]), 4.0)}

        def make(todo, decks_, now, fail):
            if fail:
                revisit.fault()
            return {k: (None, True, (0, 0)) for k in todo}, ((1, 0) if fail else (0, 0))
        with mock.patch.object(pl, "_deck_patches_make", lambda t, d, n, s=None: make(t, d, n, True)):
            with revisit.scope() as b1:
                pl._deck_patches(decks)
            with revisit.scope() as b2:         # (read again: from the short ones' memo, said again)
                pl._deck_patches(decks)
        self.assertTrue(b1.n and b2.n)
        other = {("d", 2): (np.array([[0.0, 9.0], [30.0, 9.0]]), 4.0)}
        with mock.patch.object(pl, "_deck_patches_make", lambda t, d, n, s=None: make(t, d, n, False)):
            with revisit.scope() as b3:
                pl._deck_patches(other)
                pl._deck_patches(other)
        self.assertEqual(b3.n, 0, "a complete one is not")
        if grading.DECK_GROUND_ON:
            with mock.patch.object(pl, "_decks_in", side_effect=RuntimeError("no data")):
                with revisit.scope() as b4:
                    self.assertEqual(pl._cell_deck_patches(self.cells(g, la, lo)[0]), [])
            self.assertTrue(b4.n, "prepared with an error: short")

    def deck_fixture(self):
        """(grader, cells, la, lo, state): a place whose cells have one deck each to correct; state["fail"]: the
        elevation read of a correction's making fails (a fault), state["made"]: how many were made."""
        import revisit
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        g = self.grader(FakeMD(f))
        state = {"fail": True, "made": 0, "fail_keys": None, "stores": []}

        def decks_in(planner, keys, seen=None):
            out = {}
            for k in keys:
                e, n, _ = planner.frame.geodetic_to_enu(*k.center(), 0.0)
                for j in (0, 1):
                    out[("deck", str(k), j)] = (np.array([[float(e) - 20, float(n) + 9 * j], [float(e) + 20, float(n) + 9 * j]]), 4.0)
            return out, False

        def make(planner, todo, decks, now, seen=None):
            state["made"] += len(todo)
            state["stores"].append(planner.store)
            fail = state["fail"] and (state["fail_keys"] is None or any(k in state["fail_keys"] for k in todo))
            if fail:
                revisit.fault()
            return {k: (None, True, (0, 0)) for k in todo}, ((1, 0) if fail else (0, 0))
        for name, fn in (("_decks_in", decks_in), ("_deck_patches_make", make)):
            pch = mock.patch.object(grading._Planner, name, fn)
            pch.start()
            self.addCleanup(pch.stop)
        pch = mock.patch.object(grading, "DECK_GROUND_ON", True)
        pch.start()
        self.addCleanup(pch.stop)
        return g, self.cells(g, la, lo), la, lo, state

    def late_state(self, md):
        """A process of the late pool (blockworker._State, _LATE): what late_plan and the late geotile builds run in.
        Late ground is on here (off by default): late_plan then compares, and answers with the changed boxes."""
        import blockworker
        import lateground
        on = mock.patch.object(lateground, "ON", True)
        on.start()
        self.addCleanup(on.stop)

        class Dem:
            def sample(self, lat, lon, zoom, progress=None):
                return np.full(np.shape(lat), 10.0)
        st = blockworker._State.__new__(blockworker._State)
        st.lock = threading.Lock()
        st.cache_dir, st.md, st.widths, st.sea, st.dem, st.grading = self.dir, md, None, None, Dem(), True
        st.graders, st.chunks = {}, {}
        old, late = getattr(blockworker, "_s", None), blockworker._LATE[0]
        blockworker._s, blockworker._LATE[0] = st, True
        self.addCleanup(setattr, blockworker, "_s", old)
        self.addCleanup(blockworker._LATE.__setitem__, 0, late)
        self.addCleanup(blockworker._geo_graders.clear)
        return st

    def test_a_transient_deck_fault_recovers_in_the_same_worker(self):
        """A deck correction made while its elevation read failed: the cell's plans are short and not kept. Once the
        inputs are there a late retry in the same late process makes complete plans that are kept, the same as
        planned with nothing failing: its planning state was dropped whole after the tries that read something
        short, and is kept and used again while nothing is."""
        import revisit
        import blockworker
        g, keys, la, lo, state = self.deck_fixture()
        z1 = g.apply(la, lo, np.zeros(50))          # (the session's process: short, not kept)
        for key in keys:
            self.assertTrue(g.shared.is_short(key))
            self.assertFalse(revisit.has(self.dir, "plans", g.shared._revisit_key(key)))
        st = self.late_state(g.md)
        for n, key in enumerate(keys):              # (late tries while the elevation still fails: short, not kept)
            self.assertIs(blockworker.late_plan(*key), False)
            self.assertNotIn("plan_store", st.__dict__, "a state that read something short is dropped whole")
            self.assertEqual((st.late_resets, st.graders, blockworker._geo_graders), (n + 1, {}, {}))
        tried = st.late_resets
        state["fail"] = False                       # (the elevation is there now)
        for key in keys:
            self.assertEqual(blockworker.late_plan(*key), [], "kept after the late retry, the same ground")
        self.assertEqual(st.late_resets, tried, "nothing short: the state is kept and used again")
        self.assertTrue(st.plan_store.shared.fresh)
        self.assertFalse(g.shared.fresh)
        self.assertEqual(blockworker.late_plan(*keys[0]), [], "kept before: answered at once")
        os.environ[plancache.RUN_ENV] = "next"      # (a later run reads the kept plans)
        z2 = self.grader(FakeMD(features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]],
                                         ["residential", "secondary"]))).apply(la, lo, np.zeros(50))
        z3 = grading.Grader(FRAME, FakeMD(features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]],
                                                   ["residential", "secondary"])),
                            lambda la_, lo_: 10.0 + 0.0 * np.asarray(la_)).apply(la, lo, np.zeros(50))
        self.assertEqual(z2.tobytes(), z3.tobytes(), "the same as planned with nothing failing")
        self.assertEqual(z1.tobytes(), z3.tobytes())

    def test_a_late_retry_reads_nothing_of_an_earlier_short_try(self):
        """After a late try that read something short, the next try (a cell's plans, a geotile's build) asks nothing
        of the planners that try used (any of them asked would fail here) and reads none of the run's short plan
        files: it plans on a new store, from the disk."""
        import revisit
        import blockworker
        g, keys, la, lo, state = self.deck_fixture()
        st = self.late_state(g.md)
        self.assertIs(blockworker.late_plan(*keys[0]), False)       # (a first try, the elevation failing)
        old = [s for s in state["stores"] if s is not g.store]
        self.assertTrue(old)
        self.assertTrue(any(pl.short or pl.stage_short or pl.__dict__.get("_dg_faulted")
                            for s_ in old for pl in s_.planners.values()), "it left short things in its planners")

        def poisoned(*a, **k):
            raise AssertionError("a planner of the try that read something short was asked")
        for s_ in old:
            for pl in s_.planners.values():
                for name in ("_cell_plans", "_plan_cell", "_road_stage", "_cell_road_plans", "_deck_patches",
                             "_cell_deck_patches", "_deck_pack_cells", "_plan_set", "_make_cell", "apply", "_cell_enu"):
                    pch = mock.patch.object(pl, name, poisoned)
                    pch.start()
                    self.addCleanup(pch.stop)
        state["fail"] = False
        loads = []
        real_load = plancache.PlanCache.load

        def load(cache, key):
            got = real_load(cache, key)
            if cache.fresh and got is not None:
                loads.append(cache.is_short(key))
            return got
        with mock.patch.object(plancache.PlanCache, "load", load):
            for key in keys:
                self.assertIsInstance(blockworker.late_plan(*key), list)
            # (a late geotile's build: its frame's grader, the process's store)
            seen = []

            def content():
                gr = blockworker._frame_grader(FRAME)
                seen.append(gr.store)
                return gr.apply(la, lo, np.zeros(50))
            z = blockworker.late_job(lambda: True, content)
        self.assertFalse(any(loads), "no short plans of the run read")
        self.assertTrue(all(s_ not in old for s_ in seen + [st.plan_store]))
        self.assertEqual(z.tobytes(), grading.Grader(
            FRAME, FakeMD(features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])),
            lambda la_, lo_: 10.0 + 0.0 * np.asarray(la_)).apply(la, lo, np.zeros(50)).tobytes())

    def test_a_late_geotile_build_that_read_something_short_leaves_no_state(self):
        """blockworker.prebuild_geo in a late process is a job of its own planning state: a build that read
        something short, or whose content was not kept, drops the store, the chain stores and the frames' graders
        (their mapped copies); a clean, kept one leaves them for the next."""
        import revisit
        import blockworker
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        st = self.late_state(FakeMD(f))
        kept = {"v": False}
        calls = []

        def geo_content(gx, gy, zoom, out_dir, vfs_dir, *a, **k):
            gr = blockworker._frame_grader(FRAME)
            st.__dict__.setdefault("chain_stores", {})["tunnels"] = object()
            gr.apply(la, lo, np.zeros(50))
            calls.append(gr.store)
            if not kept["v"]:
                revisit.fault()

        real_has = revisit.has
        with mock.patch.object(blockworker, "_geo_content", geo_content), \
                mock.patch.object(blockworker, "_geo_content_key", lambda *a, **k: "k"), \
                mock.patch.object(revisit, "has", lambda d, kind, k: kept["v"] if kind == "roadsg" else real_has(d, kind, k)):
            scratch = os.path.join(self.dir, "scratch")
            self.assertIsNone(blockworker.prebuild_geo(1, 2, 16, scratch, False, False, True, False))
            self.assertEqual(len(calls), 1)
            self.assertNotIn("plan_store", st.__dict__)
            self.assertEqual((st.chain_stores, st.graders, blockworker._geo_graders, st.late_resets), ({}, {}, {}, 1))
            self.assertIsNone(blockworker.prebuild_geo(1, 2, 16, scratch, False, False, True, False))
            self.assertIsNot(calls[0], calls[1], "the next try plans on a new store")
            self.assertEqual(st.late_resets, 2)
            blockworker._LATE[0] = False            # (another pool's process: its state is its own for good)
            self.assertIsNone(blockworker.prebuild_geo(1, 2, 16, scratch, False, False, True, False))
            self.assertIn("plan_store", st.__dict__)
            self.assertEqual(st.late_resets, 2)
            blockworker._LATE[0] = True
        self.assertEqual(blockworker._LATE_JOB[0], 0)

    def test_a_mapped_copy_of_short_plans_is_read_short(self):
        """A grader's mapped copy of a cell's plans made short of something says so at every read, as the plans."""
        import revisit
        g, keys, la, lo, state = self.deck_fixture()
        with revisit.scope() as b1:
            first = g._cell_plans(keys[0])
        with revisit.scope() as b2:
            self.assertIs(g._cell_plans(keys[0]), first, "the mapped copy")
        self.assertTrue(b1.n and b2.n)
        state["fail"] = False
        os.environ[plancache.RUN_ENV] = "clean"
        c = self.grader(g.md)
        c._cell_plans(keys[0])
        with revisit.scope() as b3:
            c._cell_plans(keys[0])
        self.assertEqual(b3.n, 0)

    def test_corrections_from_kept_geometry_on_the_lidar_rule_stay_short(self):
        """A cell's geometry made on the lidar rule is kept with that mark and says so at every read. A batch of deck
        corrections that made it, the single corrections made again after a failed elevation read (they read the kept
        geometry: no new fault of theirs) and a later making from the kept copy alone are all short of the lidar:
        none is ever kept as complete."""
        import revisit
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        state = {"elev_fail": True, "calcs": 0}

        def elev(la_, lo_):
            if state["elev_fail"]:
                revisit.fault()
            return 10.0 + 0.0 * np.asarray(la_)
        g = grading.Grader(FRAME, FakeMD(f), elev)
        g.shared = plancache.for_grader(self.dir, g, None, None)
        key = self.cells(g, la, lo)[0]
        pl = g.store.planner_of_cell(key)

        def calc(planner, k, ground):               # (the cell's parts read on the lidar rule)
            state["calcs"] += 1
            revisit.fault(lidar=True)
            return {"cell": k}

        def rows(planner, c):
            e, n, _ = planner.frame.geodetic_to_enu(*c["cell"].center(), 0.0)
            return [(("deck", str(c["cell"]), j),
                     np.array([[float(e) - 20, float(n) + 30 * j], [float(e) + 20, float(n) + 30 * j]]), 4.0) for j in (0, 1)]
        with mock.patch.object(grading._Planner, "_cell_enu_calc", calc), \
                mock.patch.object(grading._Planner, "_deck_rows", rows), \
                mock.patch.object(grading, "ENU_AHEAD_ON", False):
            with revisit.scope() as b0:
                decks = {k: v for k, v in pl._decks_in([key])[0].items() if k[1] == str(key)}
            self.assertEqual(len(decks), 2)
            self.assertTrue(b0.lidar, "made on the rule")
            with revisit.scope() as b0b:
                pl._cell_enu(key, ground=False)
            self.assertTrue(b0b.lidar, "and the kept copy says so again")
            made = state["calcs"]
            # (the batch: its elevation read fails, so each correction is made again alone, from the kept geometry)
            with revisit.scope() as b1:
                pl._deck_patches(decks)
            self.assertTrue(b1.n and b1.lidar)
            self.assertEqual(pl.__dict__["_dg_stats"]["alone"], 2)
            self.assertEqual(set(pl.__dict__["_dg_faulted"]), set(decks))
            self.assertFalse(set(decks) & set(pl.__dict__["_dg_memo"]), "never kept as complete")
            # (made again with the elevation there: the kept geometry is still the rule's)
            state["elev_fail"] = False
            with mock.patch.object(grading, "DECK_GROUND_RETRY_S", 0.0), revisit.scope() as b2:
                pl._deck_patches(decks)
            self.assertEqual(b2.n, 0)
            self.assertTrue(b2.lidar)
            self.assertEqual({k: v[2] for k, v in pl.__dict__["_dg_faulted"].items()}, {k: True for k in decks},
                             "short of the lidar alone now")
            self.assertFalse(set(decks) & set(pl.__dict__["_dg_memo"]))
            self.assertEqual(state["calcs"], made, "the geometry itself was read from memory throughout")

    def test_a_faulted_deck_correction_is_made_again_after_a_moment(self):
        """Without any late retry: a faulted correction is used for DECK_GROUND_RETRY_S at most, then made again; a
        complete one is kept and never made again."""
        import revisit
        g, keys, la, lo, state = self.deck_fixture()
        pl = g.store.planner_of_cell(keys[0])
        decks = pl._decks_in([keys[0]])[0]
        with revisit.scope() as b1:
            pl._deck_patches(decks)
        made = state["made"]
        with revisit.scope() as b2:                 # (at once: the faulted ones, said again, not made again)
            pl._deck_patches(decks)
        self.assertTrue(b1.n and b2.n)
        self.assertEqual(state["made"], made)
        state["fail"] = False
        with mock.patch.object(grading, "DECK_GROUND_RETRY_S", 0.0), revisit.scope() as b3:
            pl._deck_patches(decks)
        self.assertEqual(b3.n, 0, "made again with its inputs there: complete")
        self.assertGreater(state["made"], made)
        made = state["made"]
        with revisit.scope() as b4:
            pl._deck_patches(decks)
        self.assertEqual((b4.n, state["made"]), (0, made), "kept")
        self.assertFalse(pl.__dict__["_dg_faulted"])

    def test_one_failed_read_does_not_mark_the_whole_batch(self):
        import revisit
        g, keys, la, lo, state = self.deck_fixture()
        pl = g.store.planner_of_cell(keys[0])
        decks = pl._decks_in([keys[0]])[0]
        bad = sorted(decks)[0]
        state["fail_keys"] = {bad}
        with revisit.scope() as b1:
            pl._deck_patches(decks)
        self.assertTrue(b1.n)
        self.assertEqual(set(pl.__dict__["_dg_faulted"]), {bad}, "only the correction whose own read failed")
        self.assertEqual(set(pl.__dict__["_dg_memo"]), set(decks) - {bad})
        with revisit.scope() as b2:
            pl._deck_patches({k: v for k, v in decks.items() if k != bad})
        self.assertEqual(b2.n, 0, "the others are complete")

    def enu_fixture(self):
        """(planner, cell, state): a cell with two decks in its kept geometry; state["elev_fail"]: the elevation read
        of their corrections fails."""
        import revisit
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        state = {"elev_fail": True}

        def elev(la_, lo_):
            if state["elev_fail"]:
                revisit.fault()
            return 10.0 + 0.0 * np.asarray(la_)
        g = grading.Grader(FRAME, FakeMD(f), elev)
        key = self.cells(g, la, lo)[0]

        def calc(planner, k, ground):
            return {"cell": k}

        def rows(planner, c):
            e, n, _ = planner.frame.geodetic_to_enu(*c["cell"].center(), 0.0)
            return [(("deck", str(c["cell"]), j),
                     np.array([[float(e) - 20, float(n) + 30 * j], [float(e) + 20, float(n) + 30 * j]]), 4.0) for j in (0, 1)]
        for target, name, fn in ((grading._Planner, "_cell_enu_calc", calc), (grading._Planner, "_deck_rows", rows),
                                 (grading, "ENU_AHEAD_ON", False), (grading, "DECK_GROUND_ON", True)):
            pch = mock.patch.object(target, name, fn)
            pch.start()
            self.addCleanup(pch.stop)
        return g.store.planner_of_cell(key), key, state

    # -- tq428 (~/bnge-aiops/handoffs/tq428/investigation.md): _deck_patches decided whether a deck's correction was
    # complete by looking its cells' fault marks up in the shared enu_short table AFTER the make (_enu_marks), not by
    # what the make read. Between the read and that look-up a mark can go: route 1, the faulted cell X is evicted from
    # the ENU LRU (its mark popped with it); route 2, a timed-out waiter published X short, then the slow original maker
    # publishes X clean (its mark popped). With another deck of the batch faulted (B in Y), the batch's backstop does
    # not fire, so deck A (made from X's short geometry) was memoized complete and every later read of it clean. The
    # fix: each deck's faults are captured as its kept geometry is read (_home_copies, _decks_in per cell set).

    def enu_mark_case(self, route, y_short=True, shared=False):
        """One batch of two decks, A in cell X and B in cell Y, both cells' kept geometry made short (here); the
        elevation clean. At the batch's elevation read (_deck_patches_make, elev_raw: after the kept geometry was read,
        before _deck_patches looks the marks up), as another thread would: route None, nothing; "evict", Y is touched
        and a clean Z inserted with ENU_CACHE_MAX 2: X evicted, its mark popped; "remade", X's kept copy is published
        again clean (the slow original maker after a timed-out waiter's short copy): its mark popped. What it returns:
        the batch's and a later read's (n, lidar), the memo and faulted keys, the marked and kept cells after it.
        y_short False: Y's geometry is made clean. shared: two more decks D, each with its first point (its home) in
        the clean cell W east of X and lying in X too (one cell set, {W, X}, read once for both), and W's own deck."""
        import revisit
        state = {"hook": None, "fired": 0}

        def elev(la_, lo_):
            hook, state["hook"] = state["hook"], None
            if hook:
                state["fired"] += 1
                hook()
            return 10.0 + 0.0 * np.asarray(la_)
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        g = grading.Grader(FRAME, FakeMD(f), elev)
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-6000, 6000, 400), np.zeros(400), 0.0)
        by = {}
        for pl_, idx in g.store.planners_of(np.asarray(la), np.asarray(lo)):
            by.setdefault(id(pl_), (pl_, set()))[1].update(pl_._keys(np.asarray(la)[idx], np.asarray(lo)[idx]))
        pl, ks = max(by.values(), key=lambda v: len(v[1]))
        self.assertGreaterEqual(len(ks), 3)
        X, Y, Z = sorted(ks, key=str)[:3]
        bad = {str(X), str(Y)} if y_short else {str(X)}
        W, D = None, []
        if shared:
            W = type(X)(X.z, X.x + 1, X.y)
            self.assertIn(W, ks)
            Z = [k for k in sorted(ks, key=str) if k not in (X, Y, W)][0]
            lat_c = X.center()[0]
            eb, nb, _ = pl.frame.geodetic_to_enu(lat_c, X.bounds()[2], 0.0)       # (X's east edge, W's west)
            D = [(("deck", str(W), j), np.array([[float(eb) + 30, float(nb) + 9 * j], [float(eb) - 30, float(nb) + 9 * j]]),
                  4.0) for j in (1, 2)]

        def calc(planner, k, ground):
            if str(k) in bad:
                revisit.fault(here=True)
            return {"cell": k}

        def rows(planner, c):
            e, n, _ = planner.frame.geodetic_to_enu(*c["cell"].center(), 0.0)
            return [(("deck", str(c["cell"]), 0), np.array([[float(e) - 20, float(n)], [float(e) + 20, float(n)]]), 4.0)
                    ] + (D if c["cell"] in (X, W) else [])

        def other_thread():
            if route == "evict":
                with pl.lock:                                       # (another thread's hit on Y: in its own scope)
                    for k in [k for k in pl.enu_cache if k[0] == str(Y)]:
                        pl.enu_cache.move_to_end(k)
                with mock.patch.object(grading, "ENU_CACHE_MAX", 2):
                    pl._cell_enu(Z, ground=False)                   # (... and it inserts Z: X evicted, its mark popped)
            elif route == "remade":
                with pl.lock:
                    gone = [k for k in pl.enu_cache if k[0] == str(X)]
                    for k in gone:
                        del pl.enu_cache[k]
                bad.discard(str(X))
                for k in gone:                                      # (the slow maker publishes X clean)
                    pl._cell_enu(X, ground=k[1])
        for target, name, fn in ((grading._Planner, "_cell_enu_calc", calc), (grading._Planner, "_deck_rows", rows),
                                 (grading, "ENU_AHEAD_ON", False), (grading, "DECK_GROUND_ON", True)):
            pch = mock.patch.object(target, name, fn)
            pch.start()
            self.addCleanup(pch.stop)
        with revisit.scope() as b0:
            decks = pl._decks_in([X, Y] + ([W] if shared else []))[0]
        A = [k for k in decks if k[1] == str(X)]
        B = [k for k in decks if k[1] == str(Y)]
        self.assertEqual((len(A), len(B), len(decks)), (1, 1, 5 if shared else 2), sorted(decks))
        A, B = A[0], B[0]
        primed = sorted({k[0] for k in pl.__dict__.get("enu_short", {})})
        state["hook"] = other_thread
        with revisit.scope() as b1:
            pl._deck_patches(decks)
        state["hook"] = None
        after = {"memo": set(pl.__dict__["_dg_memo"]), "faulted": set(pl.__dict__["_dg_faulted"]),
                 "marked": sorted({k[0] for k in pl.__dict__.get("enu_short", {})}),
                 "kept": sorted({k[0] for k in pl.enu_cache}), "alone": pl.__dict__["_dg_stats"]["alone"]}
        with revisit.scope() as b2:
            pl._deck_patches({A: decks[A]})
        return {"X": str(X), "Y": str(Y), "A": A, "B": B, "D": [d[0] for d in D], "primed": primed, "prime_n": b0.n, "fired": state["fired"],
                "batch": (b1.n, b1.lidar), "later": (b2.n, b2.lidar), **after}

    def assert_enu_mark_fixture(self, c, x_kept):
        """(the fixture as it runs, today and after the fix: both cells marked when read; the batch's reader short;
        B, whose cell is still marked, faulted; X's mark gone by the look-up, X kept again or not as the route says)"""
        self.assertTrue(c["prime_n"], "the cells' geometry was made short")
        self.assertEqual(c["primed"], sorted([c["X"], c["Y"]]))
        self.assertEqual((c["fired"], c["alone"]), (1, 0), "one clean elevation read: the batch made once, not alone")
        self.assertTrue(c["batch"][0], "the batch's own reader is short")
        self.assertIn(c["B"], c["faulted"], "B (its cell still marked) is faulted: the backstop does not fire")
        self.assertNotIn(c["B"], c["memo"])
        self.assertEqual(c["marked"], [c["Y"]], "X's mark is gone by the time the marks are looked up")
        self.assertEqual(c["X"] in c["kept"], x_kept)

    def test_enu_mark_fixture_without_a_lost_mark_faults_both(self):
        """(the control of the tq428 tests below: no mark lost, A is faulted and a later read of it is short)"""
        c = self.enu_mark_case(None)
        self.assertEqual((c["fired"], c["alone"]), (1, 0))
        self.assertEqual(c["faulted"], {c["A"], c["B"]})
        self.assertFalse(c["memo"])
        self.assertTrue(c["later"][0])

    def test_enu_mark_fixture_evicted(self):
        """(the fixture of the tq428 test below, route 1: X evicted from the ENU cache with its mark)"""
        c = self.enu_mark_case("evict")
        self.assert_enu_mark_fixture(c, x_kept=False)

    def test_enu_mark_fixture_remade_clean(self):
        """(the fixture of the tq428 test below, route 2: X made again clean, its mark popped)"""
        c = self.enu_mark_case("remade")
        self.assert_enu_mark_fixture(c, x_kept=True)

    @staticmethod
    def enu_mark_msg(c):
        return (f"A {c['A']}: in memo {c['A'] in c['memo']}, in faulted {c['A'] in c['faulted']}; "
                f"later read n {c['later'][0]} lidar {c['later'][1]}; batch n {c['batch'][0]}")

    def test_deck_made_from_an_evicted_short_cell_is_not_kept_complete(self):
        """tq428 route 1: deck A, made from cell X's short kept geometry, stays short after X (and its mark) is evicted
        from the ENU cache before the batch ends: its fault is said as X is read, not looked up after (before the fix A
        was memoized complete, in _dg_memo, and a later read of A said nothing)."""
        c = self.enu_mark_case("evict")
        msg = self.enu_mark_msg(c)
        self.assertNotIn(c["A"], c["memo"], msg)
        self.assertIn(c["A"], c["faulted"], msg)
        self.assertTrue(c["later"][0], msg)

    def test_deck_made_from_a_short_cell_remade_clean_is_not_kept_complete(self):
        """tq428 route 2: deck A, made from cell X's short kept geometry, stays short after X is published again clean
        (a slow original maker after a timed-out waiter's short copy) before the batch ends (before the fix A was
        memoized complete and a later read of A said nothing)."""
        c = self.enu_mark_case("remade")
        msg = self.enu_mark_msg(c)
        self.assertNotIn(c["A"], c["memo"], msg)
        self.assertIn(c["A"], c["faulted"], msg)
        self.assertTrue(c["later"][0], msg)

    def test_only_the_deck_made_from_a_short_cell_is_short(self):
        """tq428, nothing mocked in the making: X short, Y clean, no mark lost. Deck A (in X) is short, deck B (in Y)
        is kept complete: each deck's faults are its own reads', not the batch's."""
        c = self.enu_mark_case(None, y_short=False)
        msg = self.enu_mark_msg(c)
        self.assertEqual((c["fired"], c["alone"]), (1, 0))
        self.assertIn(c["A"], c["faulted"], msg)
        self.assertNotIn(c["A"], c["memo"], msg)
        self.assertIn(c["B"], c["memo"], msg)
        self.assertNotIn(c["B"], c["faulted"], msg)
        self.assertTrue(c["later"][0], msg)

    def test_every_deck_of_a_cell_set_with_a_short_cell_is_short(self):
        """tq428: two decks D whose home is a clean cell W and which lie in short X too: the cell set {W, X} is read
        once for both (by_cells); both are short of X, not only the first one made, also with X's mark gone (evicted)
        by the batch's end and another deck (B, in short Y) short, so that the batch's backstop does not fire."""
        c = self.enu_mark_case("evict", shared=True)
        self.assertEqual(len(c["D"]), 2)
        self.assertIn(c["B"], c["faulted"])
        for d in c["D"]:
            self.assertIn(d, c["faulted"], f"{d}: memo {sorted(c['memo'])}, faulted {sorted(c['faulted'])}")
            self.assertNotIn(d, c["memo"])
        self.assertIn(c["A"], c["faulted"])

    def fallback_case(self, mode="miss"):
        """(planner, X, K, short line, clean line, state): tq428 (Codex P1) fixture. Deck K's line in cell X's short
        kept geometry starts in the clean cell W east of X (W's own parts do not hold K) and runs into X; X's clean copy
        has K wholly inside X. A ridge under both lines (the elevation holds the bridge: a correction is made).
        state["swap"]: right after the next _decks_in (the decks' discovery) X is made again clean, as another thread
        would, before the patches are made: K's home (W) then has no row for it, and its patch falls back to the line
        found short. mode "alt": W's parts hold K too (its own copy, from W's side of the edge): K's home chosen from the
        line found short is W, which has it (Codex round 2, P1a). mode "retry": nothing short; X's copy of K is the one
        starting in W (W's too), and W's road data failed a moment ago (asked again after RETRY_S): state["expire"]
        drops W's failure right after K's home was read, as RETRY_S running out would (Codex round 2, P1b). mode
        "clean": nothing short, K only in X (its clean copy)."""
        import revisit
        geo = {}

        def elev(la_, lo_):
            z = 10.0 + 0.0 * np.asarray(la_, np.float64)
            if not geo:
                return z
            e, n, _ = geo["frame"].geodetic_to_enu(np.asarray(la_, np.float64), np.asarray(lo_, np.float64), 0.0)
            e, n = np.asarray(e, np.float64), np.asarray(n, np.float64)
            return z + 100.0 * np.clip(1.0 - np.abs(n - geo["n"]) / 25.0, 0.0, None) * (np.abs(e - geo["e"]) < 200.0)
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        g = grading.Grader(FRAME, FakeMD(f), elev)
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-6000, 6000, 400), np.zeros(400), 0.0)
        by = {}
        for pl_, idx in g.store.planners_of(np.asarray(la), np.asarray(lo)):
            by.setdefault(id(pl_), (pl_, set()))[1].update(pl_._keys(np.asarray(la)[idx], np.asarray(lo)[idx]))
        pl, ks = max(by.values(), key=lambda v: len(v[1]))
        X = sorted(ks, key=str)[0]
        W = type(X)(X.z, X.x + 1, X.y)
        eb, nb, _ = pl.frame.geodetic_to_enu(X.center()[0], X.bounds()[2], 0.0)     # (X's east edge, W's west)
        eb, nb = float(eb), float(nb)
        geo.update(frame=pl.frame, e=eb - 100.0, n=nb)
        K = ("deck", str(X), 7)
        ls = np.array([[eb + 20.0, nb], [eb - 220.0, nb]])
        lc = np.array([[eb - 220.0, nb], [eb - 20.0, nb]])
        bad = {str(X)} if mode not in ("retry", "clean") else set()
        state = {"swap": False, "swapped": 0, "expire": False}

        def calc(planner, k, ground):
            short = str(k) in bad
            if short:
                revisit.fault(here=True)
            return {"cell": k, "short": short}

        def rows(planner, c):
            if c["cell"] == W and mode in ("alt", "retry"):
                return [(K, ls.copy(), 4.0)]
            if c["cell"] != X:
                return []
            return [(K, (ls if c["short"] or mode == "retry" else lc).copy(), 4.0)]
        real = grading._Planner._decks_in
        real_home = grading._Planner._home_copies

        def home_copies(planner, *a, **kw):
            out = real_home(planner, *a, **kw)
            if state["expire"]:
                state["expire"] = False
                with planner.lock:
                    planner.failed.pop(W, None)
            return out

        def decks_in(planner, keys, *a, **kw):
            out = real(planner, keys, *a, **kw)
            if state["swap"]:
                state["swap"] = False
                state["swapped"] += 1
                with planner.lock:
                    gone = [k for k in planner.enu_cache if k[0] == str(X)]
                    for k in gone:
                        del planner.enu_cache[k]
                bad.discard(str(X))
                for k in gone:
                    planner._cell_enu(X, ground=k[1])
            return out
        for target, name, fn in ((grading._Planner, "_cell_enu_calc", calc), (grading._Planner, "_deck_rows", rows),
                                 (grading._Planner, "_decks_in", decks_in), (grading._Planner, "_home_copies", home_copies),
                                 (grading, "ENU_AHEAD_ON", False),
                                 (grading, "DECK_GROUND_ON", True), (grading, "DECK_GROUND_RETRY_S", 0.0)):
            pch = mock.patch.object(target, name, fn)
            pch.start()
            self.addCleanup(pch.stop)
        state["W"] = W
        return pl, X, K, ls, lc, state

    @staticmethod
    def forget_decks(pl):
        """(drop every deck correction, pack and cell's deck rows the planner keeps: its next read is a cold one)"""
        for name in ("_dg_memo", "_dg_faulted", "_dg_short", "_portal_decks", "_dg_near_packs", "_dg_near_cells",
                     "_dg_rows", "_dg_cell_packs"):
            pl.__dict__.pop(name, None)

    def assert_portal_as_cold(self, pl, X, K):
        """A clean portal read of X now keeps K's correction with the same bytes as a cold clean read."""
        import revisit
        with revisit.scope() as b:
            dg, kept = pl._portal_cell_decks(X)
        self.assertEqual((b.n, b.lidar, kept), (0, 0, True))
        self.forget_decks(pl)
        with revisit.scope() as b:
            cold, kept = pl._portal_cell_decks(X)
        self.assertEqual((b.n, b.lidar, kept), (0, 0, True))
        got, want = [d for d in dg if d[0] == K], [d for d in cold if d[0] == K]
        self.assertEqual((len(got), len(want)), (1, 1))
        for a_, b_ in zip(got[0][1:], want[0][1:]):
            np.testing.assert_array_equal(np.asarray(a_), np.asarray(b_), "the kept correction is a cold clean one")

    def near_points(self, pl, ls):
        pla, plo, _ = pl.frame.enu_to_geodetic(ls[:, 0] - np.array([5.0, -5.0]), ls[:, 1] + 3.0, 0.0)
        return np.asarray(pla, np.float64), np.asarray(plo, np.float64)

    def assert_deck_short(self, pl, K):
        msg = f"memo {list(pl.__dict__['_dg_memo'])}, faulted {list(pl.__dict__.get('_dg_faulted', {}))}"
        self.assertNotIn(K, pl.__dict__["_dg_memo"], msg)
        self.assertIn(K, pl.__dict__["_dg_faulted"], msg)

    def assert_pack_short(self, pl, K):
        packs = pl.__dict__["_dg_near_packs"]
        msg = f"memo {list(pl.__dict__['_dg_memo'])}, packs {[(mk, v[1], v[2]) for mk, v in packs.items()]}"
        self.assertNotIn(K, pl.__dict__["_dg_memo"], msg)
        self.assertFalse([mk for mk, v in packs.items() if K in mk and v[1] is None], msg)

    def test_a_deck_found_short_whose_home_has_it_is_short(self):
        """tq428 (Codex round 2, P1a), _cell_deck_patches' route: K found in X's short copy (its first point in W),
        X made again clean before the patches: K's home, chosen from the line found short, is W, which has its own copy
        (read clean). The correction depends on the short finding: not kept complete; a later clean portal read keeps
        the same bytes as a cold clean read."""
        import revisit
        pl, X, K, ls, lc, state = self.fallback_case("alt")
        state["swap"] = True
        with revisit.scope() as b1:
            dg = pl._cell_deck_patches(X)
        self.assertEqual(state["swapped"], 1)
        self.assertTrue(b1.n, "the discovery read X short")
        self.assertTrue([d for d in dg if d[0] == K], "a correction made (the ridge)")
        self.assert_deck_short(pl, K)
        self.assert_portal_as_cold(pl, X, K)

    def test_a_near_pack_of_a_deck_found_short_whose_home_has_it_is_not_whole(self):
        """tq428 (Codex round 2, P1a), _near_pack's route of the case above: not memoized, the pack not kept whole."""
        import revisit
        pl, X, K, ls, lc, state = self.fallback_case("alt")
        state["swap"] = True
        pla, plo = self.near_points(pl, ls)
        with revisit.scope() as b1:
            pack = pl._near_pack(pla, plo)
        self.assertEqual(state["swapped"], 1)
        self.assertTrue(b1.n, "the discovery read X short")
        self.assertIsNotNone(pack, "a correction made (the ridge)")
        self.assert_pack_short(pl, K)

    def test_a_deck_whose_home_is_in_its_retry_time_is_short(self):
        """tq428 (Codex round 2, P1b): K's home W failed a moment ago: its read says nothing more (None, asked again
        after RETRY_S) and K's correction is made from the line found in X; W's retry time runs out before K's cells
        are read (all of them clean then). The correction is short (made without its home's copy): not kept."""
        import revisit
        pl, X, K, ls, lc, state = self.fallback_case("retry")
        import time as _time
        with pl.lock:
            pl.failed[state["W"]] = _time.monotonic()
        state["expire"] = True
        with revisit.scope():
            dg = pl._cell_deck_patches(X)
        self.assertTrue([d for d in dg if d[0] == K], "a correction made (the ridge)")
        self.assert_deck_short(pl, K)
        self.assert_portal_as_cold(pl, X, K)

    def edge_case(self):
        """(planner, west, east, K, {cell: its copy of K}, state): tq428 (Codex r3) fixture. Two copies of deck K (one
        deck_key) start 2e-5 m apart across the edge of cells west and east (each copy's home its own cell). West is
        made short (its road data read short: no rows) until state["broken"] is cleared, which the first finding with
        seen does right after its read (west evicted from the ENU cache: it is made again clean at its next read). The
        finding that read west short found only east's copy, homed in east (clean): the correction depends on west's
        short read, as a cold clean read takes west's copy."""
        import revisit
        pl, west, _k, line, _lc, state = self.fallback_case("clean")
        east = state["W"]
        e0, n = line[0] - np.array([20.0, 0.0])

        def home(e):
            lat, lon, _ = pl.frame.enu_to_geodetic(float(e), float(n), 0.0)
            return mapcells.cell_of(float(lat), float(lon))
        low, high = e0 - 20.0, e0 + 20.0
        for _ in range(40):
            mid = (low + high) / 2.0
            if home(mid) == west:
                low = mid
            else:
                high = mid
        edge = (low + high) / 2.0
        lines = {west: np.array([[edge - 0.00001, n], [e0 - 220.0, n]]),
                 east: np.array([[edge + 0.00001, n], [e0 - 220.0, n]])}
        key = grading.deck_key(lines[west], 4.0)
        self.assertEqual(key, grading.deck_key(lines[east], 4.0))
        self.assertEqual((home(lines[west][0][0]), home(lines[east][0][0])), (west, east))
        real = grading._Planner._decks_in
        st = {"broken": True}

        def calc(planner, cell, ground):
            short = st["broken"] and cell == west
            if short:
                revisit.fault(here=True)
            return {"cell": cell, "short": short}

        def rows(planner, c):
            cell = c["cell"]
            return [] if c["short"] or cell not in lines else [(key, lines[cell], 4.0)]

        def discover(planner, cells, seen=None):
            result = real(planner, cells, seen)
            if st["broken"] and seen is not None:
                st["broken"] = False
                planner.enu_cache.pop((str(west), False), None)
            return result
        for target, name, fn in ((grading._Planner, "_cell_enu_calc", calc), (grading._Planner, "_deck_rows", rows),
                                 (grading._Planner, "_decks_in", discover)):
            pch = mock.patch.object(target, name, fn)
            pch.start()
            self.addCleanup(pch.stop)
        return pl, west, east, key, lines, st

    def test_a_deck_found_while_another_cell_was_short_is_short(self):
        """tq428 (Codex r3), _cell_deck_patches' route: the finding read west short (no rows) and found K only in
        east's copy, homed in east and read clean. K's correction is short (every deck of a finding with a fault, a
        missing or a short cell, is short of it): not memoized; read again (west clean now) within its retry time, it
        is short; later a clean portal read keeps the same bytes as a cold clean read."""
        import revisit
        pl, west, east, K, lines, st = self.edge_case()
        with mock.patch.object(grading, "DECK_GROUND_RETRY_S", 20.0):
            with revisit.scope() as b1:
                dg = pl._cell_deck_patches(west)
            self.assertFalse(st["broken"])
            self.assertTrue(b1.n, "west read short")
            self.assertTrue([d for d in dg if d[0] == K], "a correction made (the ridge)")
            self.assert_deck_short(pl, K)
            with revisit.scope() as b2:
                pl._cell_deck_patches(west)
            self.assertTrue(b2.n, "read again in its retry time: short")
        self.assert_portal_as_cold(pl, west, K)

    def test_a_near_pack_found_while_another_cell_was_short_is_short_at_every_read(self):
        """tq428 (Codex r3), _near_pack's route of the case above: the pack is not whole and its record says the
        finding's faults, so its reuse in the retry time is short; made again later, its bytes are a cold clean read's."""
        import revisit
        pl, west, east, K, lines, st = self.edge_case()
        query = self.near_points(pl, lines[west])
        with mock.patch.object(grading, "DECK_GROUND_RETRY_S", 20.0):
            with revisit.scope() as b1:
                first = pl._near_pack(*query)
            self.assertTrue(b1.n, "west read short")
            self.assertIsNotNone(first, "a correction made (the ridge)")
            self.assert_pack_short(pl, K)
            self.assertTrue(pl.__dict__["_dg_near_packs"][(K,)][2][0], "the record says the finding's fault")
            with revisit.scope() as b2:
                pl._near_pack(*query)
            self.assertTrue(b2.n, "reused in its retry time: short")
        with revisit.scope() as b3:
            later = pl._near_pack(*query)
        self.assertEqual((b3.n, b3.lidar), (0, 0))
        self.forget_decks(pl)
        with revisit.scope():
            cold = pl._near_pack(*query)
        for a_, b_ in zip(later, cold):
            np.testing.assert_array_equal(np.asarray(a_), np.asarray(b_), "made again: a cold clean read's bytes")

    def test_a_near_pack_found_with_a_cell_missing_is_not_whole(self):
        """tq428 audit: _near_pack's decks found while a cell round the points was missing (W in its retry time): the
        pack is used but not kept whole (made again later), as the decks of the missing cell may be among those that
        reach the points; the deck's own correction is short too (every deck of a short finding, Codex r3)."""
        import revisit
        pl, X, K, ls, lc, state = self.fallback_case("clean")
        import time as _time
        with pl.lock:
            pl.failed[state["W"]] = _time.monotonic()
        pla, plo = self.near_points(pl, lc)
        with revisit.scope() as b1:
            pack = pl._near_pack(pla, plo)
        self.assertTrue(b1.n, "W missing: the reader is short")
        self.assertIsNotNone(pack, "a correction made (the ridge)")
        self.assert_deck_short(pl, K)
        packs = pl.__dict__["_dg_near_packs"]
        self.assertFalse([mk for mk, v in packs.items() if v[1] is None], [(mk, v[1]) for mk, v in packs.items()])

    def test_a_near_pack_of_a_deck_whose_home_is_in_its_retry_time_is_not_whole(self):
        """tq428 (Codex round 2, P1b), _near_pack's route of the case above."""
        import revisit
        pl, X, K, ls, lc, state = self.fallback_case("retry")
        import time as _time
        with pl.lock:
            pl.failed[state["W"]] = _time.monotonic()
        state["expire"] = True
        pla, plo = self.near_points(pl, ls)
        with revisit.scope():
            pack = pl._near_pack(pla, plo)
        self.assertIsNotNone(pack, "a correction made (the ridge)")
        self.assert_pack_short(pl, K)

    def test_a_deck_found_short_whose_home_misses_it_is_not_kept(self):
        """tq428 (Codex P1): deck K found in X's short geometry (_cell_deck_patches' discovery), X made again clean
        before the patches are made. K's home (W) has no row for it: its patch is made from the line found short, whose
        read was short, so it is not kept complete (before: memoized, and a later clean portal read of X took that
        stale correction and kept it)."""
        import revisit
        pl, X, K, ls, lc, state = self.fallback_case()
        state["swap"] = True
        with revisit.scope() as b1:
            dg = pl._cell_deck_patches(X)
        self.assertEqual(state["swapped"], 1)
        self.assertTrue(b1.n, "the discovery read X short")
        self.assertTrue([d for d in dg if d[0] == K], "a correction made (the ridge)")
        msg = f"memo {list(pl.__dict__['_dg_memo'])}, faulted {list(pl.__dict__['_dg_faulted'])}"
        self.assertNotIn(K, pl.__dict__["_dg_memo"], msg)
        self.assertIn(K, pl.__dict__["_dg_faulted"], msg)
        with revisit.scope() as b2:                     # (later, X clean: a portal's read keeps what it makes)
            dg, kept = pl._portal_cell_decks(X)
        self.assertEqual((b2.n, b2.lidar, kept), (0, 0, True))
        got = [d for d in dg if d[0] == K]
        self.assertEqual(len(got), 1)
        np.testing.assert_array_equal(got[0][1], lc, "kept from X's clean line, not the stale short one")

    def test_a_near_pack_of_a_deck_found_short_whose_home_misses_it_is_not_whole(self):
        """tq428 (Codex P1), _near_pack's route: the same deck found short by _near_decks, X made again clean before
        its patch; the patch (from the line found short) is not memoized complete and the pack is not kept whole."""
        import revisit
        pl, X, K, ls, lc, state = self.fallback_case()
        pla, plo, _ = pl.frame.enu_to_geodetic(ls[:, 0] - np.array([5.0, -5.0]), ls[:, 1] + 3.0, 0.0)
        pla, plo = np.asarray(pla, np.float64), np.asarray(plo, np.float64)
        state["swap"] = True
        with revisit.scope() as b1:
            pack = pl._near_pack(pla, plo)
        self.assertEqual(state["swapped"], 1)
        self.assertTrue(b1.n, "the discovery read X short")
        self.assertIsNotNone(pack, "a correction made (the ridge)")
        packs = pl.__dict__["_dg_near_packs"]
        msg = f"memo {list(pl.__dict__['_dg_memo'])}, packs {[(mk, v[1]) for mk, v in packs.items()]}"
        self.assertNotIn(K, pl.__dict__["_dg_memo"], msg)
        self.assertFalse([mk for mk, v in packs.items() if K in mk and v[1] is None], msg)
        self.assertTrue(packs[(K,)][2][0], msg)

    def test_near_decks_read_from_a_short_cell_are_not_kept(self):
        """tq428 sibling: _near_decks keeps a cell set's deck lines for _near_pack. Read from cell X's short kept
        geometry (its read says so, though every cell was read), they are not kept: once X is made again clean (its
        decks under other keys), a later pack is made from X's clean decks, never from a stale short deck patched as
        complete (its home cell no longer holds it, so its own read was clean) and its pack kept whole."""
        import revisit
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        g = grading.Grader(FRAME, FakeMD(f), lambda la_, lo_: 10.0 + 0.0 * np.asarray(la_))
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-6000, 6000, 400), np.zeros(400), 0.0)
        by = {}
        for pl_, idx in g.store.planners_of(np.asarray(la), np.asarray(lo)):
            by.setdefault(id(pl_), (pl_, set()))[1].update(pl_._keys(np.asarray(la)[idx], np.asarray(lo)[idx]))
        pl, ks = max(by.values(), key=lambda v: len(v[1]))
        X = sorted(ks, key=str)[0]
        bad = {str(X)}

        def calc(planner, k, ground):
            short = str(k) in bad
            if short:
                revisit.fault(here=True)
            return {"cell": k, "short": short}

        def rows(planner, c):       # (the short copy's deck has another key than the clean one's)
            e, n, _ = planner.frame.geodetic_to_enu(*c["cell"].center(), 0.0)
            return [(("deck", str(c["cell"]), 0 if c["short"] else 1),
                     np.array([[float(e) - 20, float(n)], [float(e) + 20, float(n)]]), 4.0)]
        for target, name, fn in ((grading._Planner, "_cell_enu_calc", calc), (grading._Planner, "_deck_rows", rows),
                                 (grading, "ENU_AHEAD_ON", False), (grading, "DECK_GROUND_ON", True),
                                 (grading, "DECK_GROUND_RETRY_S", 0.0)):
            pch = mock.patch.object(target, name, fn)
            pch.start()
            self.addCleanup(pch.stop)
        e, n, _ = pl.frame.geodetic_to_enu(*X.center(), 0.0)
        pla, plo, _ = pl.frame.enu_to_geodetic(float(e) + np.array([-10.0, 0.0, 10.0]), float(n) + np.zeros(3), 0.0)
        pla, plo = np.asarray(pla, np.float64), np.asarray(plo, np.float64)
        stale = ("deck", str(X), 0)
        with revisit.scope() as b1:
            pl._near_pack(pla, plo)
        self.assertTrue(b1.n, "read from X's short copy: short")
        self.assertIn(stale, pl.__dict__["_dg_faulted"])
        with pl.lock:                               # (X made again clean)
            for k in [k for k in pl.enu_cache if k[0] == str(X)]:
                del pl.enu_cache[k]
        bad.discard(str(X))
        with revisit.scope() as b2:
            pl._near_pack(pla, plo)
        packs = pl.__dict__["_dg_near_packs"]
        kept_whole = [mk for mk, v in packs.items() if v[1] is None]
        msg = f"memo {sorted(pl.__dict__['_dg_memo'])}, whole packs {kept_whole}, near cells {list(pl.__dict__['_dg_near_cells'])}"
        self.assertNotIn(stale, pl.__dict__["_dg_memo"], msg)
        self.assertFalse([mk for mk in kept_whole if stale in mk], msg)
        self.assertIn(("deck", str(X), 1), pl.__dict__["_dg_memo"], msg)
        self.assertEqual(b2.n, 0, "the clean pack")

    def test_a_short_near_pack_is_short_for_every_reader(self):
        """The pack of the corrected decks round some points (_near_pack), made of corrections whose elevation read
        failed: every planning scope that reads the kept pack is short, not only the one that made it; made again with
        the elevation there, it is complete."""
        import revisit
        pl, key, state = self.enu_fixture()
        lat, lon = (np.array([v]) for v in key.center())
        with revisit.scope() as b1:
            p1 = pl._near_pack(lat, lon)
        with revisit.scope() as b2:                 # (another cell's planning, a moment later)
            p2 = pl._near_pack(lat, lon)
        self.assertTrue(b1.n and b2.n, "both readers of the short pack are short")
        self.assertIs(p1, p2, "the kept one")
        state["elev_fail"] = False
        with revisit.scope() as b3:                 # (still the kept short pack until its corrections are made again)
            pl._near_pack(lat, lon)
        self.assertTrue(b3.n)
        with mock.patch.object(grading, "DECK_GROUND_RETRY_S", 0.0), revisit.scope() as b4:
            pl._near_pack(lat, lon)
        with revisit.scope() as b5:
            pl._near_pack(lat, lon)
        self.assertEqual((b4.n, b5.n), (0, 0), "made again from complete corrections: complete, and kept so")

    def test_decks_of_a_cell_that_failed_a_moment_ago_are_short(self):
        """A cell whose road data failed is not asked again for RETRY_S: the decks of a cell set with it in, and a
        cell's deck corrections found through it, are short of it in every scope, with or without any deck found."""
        import revisit
        pl, key, state = self.enu_fixture()
        state["elev_fail"] = False
        other = mapcells.CellKey(key.z, key.x + 1, key.y)
        with pl.lock:
            pl.failed[other] = time.monotonic()     # (its read failed in an earlier job)
        with revisit.scope() as b1:
            decks, short = pl._decks_in([key, other])
        self.assertTrue(short and b1.n and len(decks) == 2)
        with revisit.scope() as b2:
            self.assertEqual(pl._decks_in([other]), ({}, True))
        self.assertTrue(b2.n, "also with no deck found at all")
        with revisit.scope() as b3:                 # (the cell's corrections: other is among the cells round it)
            pl._cell_deck_patches(key)
        self.assertTrue(b3.n)
        with pl.lock:
            pl.failed.clear()
        with revisit.scope() as b4:
            pl._decks_in([key])
        self.assertEqual(b4.n, 0)

    def test_kept_answers_made_short_say_so_again(self):
        """The planner's kept answers (_marked: chain candidates, pin heights, junction and abutment lifts, crossing
        solves, grade matches, carriageway cells and regions, the decks near a cell) made while a read failed are short
        for every later reader; one made complete is not."""
        import revisit
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        g = self.grader(FakeMD(f))
        pl = g.store.planner_of_cell(self.cells(g, la, lo)[0])
        fail = {"v": True, "calls": 0}

        def calc(planner, xy):
            fail["calls"] += 1
            if fail["v"]:
                revisit.fault(lidar=True)
            return None
        with mock.patch.object(grading._Planner, "_end_lift_calc", calc), \
                mock.patch.object(grading._Planner, "_grade_match_calc", calc):
            for ask in (pl._end_lift, pl._grade_match):
                fail["v"] = True
                with revisit.scope() as b1:
                    ask(np.array([5.0, 7.0]))
                with revisit.scope() as b2:
                    ask(np.array([5.0, 7.0]))
                self.assertTrue(b1.lidar and b2.lidar)
                fail["v"] = False
                with revisit.scope() as b3:
                    ask(np.array([50.0, 70.0]))
                    ask(np.array([50.0, 70.0]))
                self.assertEqual((b3.n, b3.lidar), (0, 0))
        self.assertEqual(fail["calls"], 4, "each made once")
        for name in ("_chain_cands", "_stronger_z", "_junction_lift", "_cw_cell_parts", "_cw_region", "_end_lift",
                     "_decks_near", "_xsolve", "_grade_match", "_end_lift_raw"):
            self.assertEqual(getattr(grading._Planner, name).__name__, name)
            self.assertTrue(getattr(getattr(grading._Planner, name), "marked", None), name + " keeps its marks")

    def test_both_pin_ends_kept_by_one_making_carry_its_marks(self):
        """A part planned whole keeps the pin heights of both its ends (_strong_keep): made while a read failed, the
        other end, read later in a fresh scope, is short too; and so is each one of those planned at once
        (_stronger_zs)."""
        import revisit
        f = features([[(-60, 20), (60, 20)], [(0, -60), (0, 60)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-50, 50, 20), np.linspace(-30, 30, 20), 0.0)
        g = self.grader(FakeMD(f))
        key = self.cells(g, la, lo)[0]
        pl = g.store.planner_of_cell(key)
        cands = pl._chain_cands(key)
        self.assertTrue(cands)
        real = grading.plan_roads
        state = {"fail": True}

        def plan_roads(*a, **k):
            if state["fail"]:
                revisit.fault()
            return real(*a, **k)
        with mock.patch.object(grading, "plan_roads", plan_roads):
            c = cands[0]
            k0, k1 = (grading._Planner._strong_key(c, last, None) for last in (False, True))
            with revisit.scope() as b1:
                pl._stronger_z(c, False)
            self.assertTrue(b1.n)
            self.assertIn(k1, pl.__dict__["_strong_memo"], "a short part: both ends kept by the one making")
            state["fail"] = False
            with revisit.scope() as b2:
                pl._stronger_z(c, True)             # (the other end: from memory, in a fresh scope)
            self.assertTrue(b2.n, "short of what its making read")
            with revisit.scope() as b3:
                pl._stronger_z(c, False)
            self.assertTrue(b3.n)
            # (several planned at once: every end they keep)
            state["fail"] = True
            pl2 = self.grader(FakeMD(f)).store.planner_of_cell(key)
            asks = [(c2, last) for c2 in pl2._chain_cands(key) for last in (False,)]
            with revisit.scope() as b4:
                pl2._stronger_zs(asks, key)
            self.assertTrue(b4.n)
            state["fail"] = False
            for c2, _last in asks:
                for last in (False, True):
                    kk = grading._Planner._strong_key(c2, last, key)
                    if kk in pl2.__dict__["_strong_memo"]:
                        with revisit.scope() as b5:
                            pl2._stronger_z(c2, last, key)
                        self.assertTrue(b5.n, kk)
            # (made with nothing failing: none)
            pl3 = self.grader(FakeMD(f)).store.planner_of_cell(key)
            with revisit.scope() as b6:
                pl3._stronger_zs([(c3, False) for c3 in pl3._chain_cands(key)], key)
                pl3._stronger_z(pl3._chain_cands(key)[0], True, key)
            self.assertEqual(b6.n, 0)

    def test_a_fallback_after_an_error_is_short_when_it_is_the_datas(self):
        """A handler that goes on with a fallback (grading._caught): any error makes what is kept and built on it
        short, with no fault raised before it (a read's, or a ValueError / IndexError / KeyError of malformed data
        deep in a kernel); only the few errors of the computation itself (grading._COMPUTED) on complete inputs do
        not (logged with the cell), and in a making that had read something short they do too; pools.Abandoned goes
        on up."""
        import revisit
        import pools
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        g = self.grader(FakeMD(f))
        pl = g.store.planner_of_cell(self.cells(g, la, lo)[0])
        err = {"e": None, "fault": False}

        def calc(planner, xy):
            if err["fault"]:
                revisit.fault(lidar=True)
            raise err["e"]
        with mock.patch.object(grading._Planner, "_end_lift_calc", calc), \
                mock.patch.object(grading._Planner, "_grade_match_calc", calc), \
                mock.patch.object(grading._Planner, "_xsolve_calc", lambda planner, bridge: calc(planner, bridge)):
            asks = (lambda v: pl._end_lift(np.array([v, 7.0])), lambda v: pl._grade_match(np.array([v, 7.0])),
                    lambda v: pl._xsolve(np.array([[v, 0.0], [v + 20.0, 0.0]])))
            for n, ask in enumerate(asks):
                for m, e in enumerate((OSError("read failed"), TimeoutError("slow"), LookupError("a cell unread"),
                                       ValueError("operands could not be broadcast"), IndexError("index 9 is out of bounds"),
                                       KeyError("bridges"))):
                    err["e"], err["fault"] = e, False
                    v = 100.0 * n + 10.0 * m
                    with revisit.scope() as b1:
                        self.assertIsNone(ask(v))
                    with revisit.scope() as b2:         # (the kept fallback, read again)
                        self.assertIsNone(ask(v))
                    self.assertTrue(b1.n and b2.n, (n, type(e).__name__))
                err["e"] = ZeroDivisionError(f"a part of no length {n}")    # (the computation's own, complete inputs)
                with self.assertLogs("earthd.grading", "WARNING") as logs, revisit.scope() as b3:
                    self.assertIsNone(ask(100.0 * n + 85.0))
                    self.assertIsNone(ask(100.0 * n + 85.0))
                self.assertEqual((b3.n, b3.lidar), (0, 0))
                self.assertTrue(any("complete inputs" in ln for ln in logs.output))
                err["fault"] = True                             # (the same error after a short read: short)
                with revisit.scope() as b4:
                    ask(100.0 * n + 90.0)
                with revisit.scope() as b5:
                    ask(100.0 * n + 90.0)
                self.assertTrue(b4.n and b4.lidar and b5.n and b5.lidar)
                err["e"], err["fault"] = pools.Abandoned(), False
                with self.assertRaises(pools.Abandoned):
                    ask(100.0 * n + 95.0)
        self.assertEqual(grading.log.name, "earthd.grading")
        self.assertEqual(set(grading._COMPUTED), {ZeroDivisionError, FloatingPointError, OverflowError})

    def test_near_points_never_share_an_answer(self):
        """A kept answer is the asked point's own, to the bit, whichever of two points near each other was asked first:
        kept per half metre, a road end got the lift worked out for its neighbour, if this process had asked for that one
        before (0.28 mm in a ramp in Washington DC, planned after other cells or alone)."""
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        a, b = np.array([5.0, 7.0]), np.array([5.0 + 1e-9, 7.1])

        def own(planner, xy, *_a):
            return (float(xy[0]), float(xy[1]))

        def lift(planner, xy):          # (_end_lift_raw_calc's mark of a deck over a freeway, by the point)
            if xy[1] > 7.05:
                planner.__dict__.setdefault("_jr_ok", set()).add(grading._point_key(xy))
            return own(planner, xy)
        with mock.patch.object(grading._Planner, "_end_lift_calc", lift), \
                mock.patch.object(grading._Planner, "_grade_match_calc", own), \
                mock.patch.object(grading._Planner, "_xsolve_calc", lambda pl, ln: ln.tobytes()):
            runs = []
            for order in ((a, b), (b, a)):
                g = self.grader(FakeMD(f))
                pl = g.store.planner_of_cell(self.cells(g, la, lo)[0])
                got = {}
                for p in order:
                    line = np.array([p, p + (3.0, 0.02), p + (20.0, 0.0)])
                    got[tuple(p)] = (pl._end_lift(p), pl._jr_at(p), pl._grade_match(p), pl._xsolve(line))
                bent = np.array([a, a + (3.0, 0.03), a + (20.0, 0.0)])     # (the same ends, another line between)
                self.assertEqual(pl._xsolve(bent), bent.tobytes())
                for p in order:
                    self.assertEqual(got[tuple(p)][0], tuple(p))
                    self.assertEqual(got[tuple(p)][2], tuple(p))
                runs.append(got)
            self.assertEqual(*runs)
            self.assertEqual([runs[0][tuple(p)][1] for p in (a, b)], [False, True])
        k = grading._Planner._junction_key
        self.assertNotEqual(k(a, b), k(b, b))
        self.assertNotEqual(k(a, a), k(a, b))

    def test_the_marks_said_are_those_of_the_entry_returned(self):
        """A reader takes a kept answer made short of something; before it has said so, the entry is put out and a
        complete one put in its place (the memory emptied at its size, the cell made again): the reader is still short
        of the one it was given, and the next reader, given the complete one, is not."""
        import revisit
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        g = self.grader(FakeMD(f))
        pl = g.store.planner_of_cell(self.cells(g, la, lo)[0])
        state = {"fail": True}

        def calc(planner, xy):
            if state["fail"]:
                revisit.fault()
            return ("lift", state["fail"])
        xy = np.array([5.0, 7.0])
        k = (5.0, 7.0)
        with mock.patch.object(grading._Planner, "_end_lift_calc", calc):
            with revisit.scope() as b0:
                first = pl._end_lift(xy)
            self.assertTrue(b0.n)
            swapped = []

            class Seen(list):           # (the wrapper takes its slot back when the method has returned: there, with
                def pop(self_, *a):     # the entry in hand and its marks not said yet, another thread's swap)
                    if not swapped:
                        swapped.append(k)
                        with pl.lock:
                            pl.end_cache[k] = ("lift", False)
                            pl.__dict__["_marks"].pop(("end_cache", k), None)
                    return list.pop(self_, *a)
            grading._MAKING.seen = Seen()
            self.addCleanup(grading._MAKING.__dict__.pop, "seen", None)
            with revisit.scope() as b1:
                got = pl._end_lift(xy)
            self.assertEqual(swapped, [k])
            self.assertIs(got, first, "the short entry was the one returned")
            self.assertTrue(b1.n, "and its marks the ones said")
            with revisit.scope() as b2:
                self.assertEqual(pl._end_lift(xy), ("lift", False))
            self.assertEqual(b2.n, 0, "the complete entry put in its place says nothing")
        # (every kept answer's marks are read where its entry is taken out)
        import inspect
        for name in ("_chain_cands", "_stronger_z", "_junction_lift", "_cw_cell_parts", "_cw_region", "_end_lift",
                     "_decks_near", "_xsolve", "_grade_match", "_end_lift_raw"):
            fn = getattr(grading._Planner, name)
            memo = fn.marked[0]
            src = inspect.getsource(fn.__closure__[[c for c in fn.__code__.co_freevars].index("fn")].cell_contents)
            self.assertIn(f'_marks_seen("{memo}"', src, name)

    def test_malformed_survey_arrays_are_refused_or_short(self):
        """A survey's arrays that do not fit each other are refused where they come in (roadz.Lines: a data error,
        read again from the source); should such lines reach the kernels all the same, the ValueError / IndexError
        they raise there makes the fallback short."""
        import revisit
        import roadz
        ll = np.array([[0.0, 0.0], [0.001, 0.0], [0.002, 0.0], [0.003, 0.0]])
        z = np.zeros(4)
        ok = roadz.Lines(ll, z, [0, 2, 4], [0, 0], ["a", "b"], ["", ""])
        self.assertEqual(len(ok), 2)
        for off, zz, level in (([0, 2, 9], z, [0, 0]),         # (a range past the vertices)
                               ([0, 3, 2, 4], z, [0, 0, 0]),   # (ranges out of order: a negative count)
                               ([1, 2, 4], z, [0, 0]),         # (not from the first vertex)
                               ([0, 2, 4], z[:3], [0, 0]),     # (a height missing)
                               ([0, 2, 4], z, [0])):           # (a level missing)
            with self.assertRaises(roadz.SurveyDataError):
                roadz.Lines(ll, zz, off, level, [], [])
        self.assertTrue(issubclass(roadz.SurveyDataError, ValueError), "as the callers of Lines.load catch it")
        path = os.path.join(self.dir, "lines.npz")
        np.savez(path, lonlat=ll, z=z, off=np.array([0, 3, 2, 4]), level=np.zeros(3, np.int8), ref=np.zeros(0, "U1"),
                 name=np.zeros(0, "U1"), corrected=np.array(False))
        with self.assertRaises(roadz.SurveyDataError):
            roadz.Lines.load(path)
        # (such lines in the kernel, as before the check: its error, no fault of its own, in a fallback handler)
        owner = next(c for c in vars(roadz).values() if isinstance(c, type) and "_segments" in vars(c))
        errors = []
        for off in ([0, 3, 2, 4], [0, 2, 9]):
            bad = roadz.Lines.__new__(roadz.Lines)
            bad.lonlat, bad.z, bad.off = ll, z, np.asarray(off, np.int64)
            stub = SimpleNamespace(_lock=threading.Lock(), _enu={})
            try:
                segs = owner._segments(stub, FRAME, "src", str(off), bad)
                errors.append(None if len(segs[2]) == len(segs[0]) else "lengths")
            except (ValueError, IndexError) as e:
                errors.append(e)
        self.assertTrue(any(isinstance(e, (ValueError, IndexError)) for e in errors), errors)
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        g = self.grader(FakeMD(f))
        pl = g.store.planner_of_cell(self.cells(g, la, lo)[0])
        bad = roadz.Lines.__new__(roadz.Lines)
        bad.lonlat, bad.z, bad.off = ll, z, np.asarray([0, 3, 2, 4], np.int64)

        def calc(planner, xy):          # (a measured height asked of the malformed survey)
            owner._segments(SimpleNamespace(_lock=threading.Lock(), _enu={}), FRAME, "src", "k", bad)
        with mock.patch.object(grading._Planner, "_end_lift_calc", calc):
            with revisit.scope() as b1:
                self.assertIsNone(pl._end_lift(np.array([1.0, 2.0])))
            with revisit.scope() as b2:
                self.assertIsNone(pl._end_lift(np.array([1.0, 2.0])))
        self.assertTrue(b1.n and b2.n, "short, and short again from memory")

    def test_adopted_stage_made_under_other_decks_is_not_kept(self):
        """A stage adopted from another process was made under that process's corrected decks: when they are not the
        ones this process keeps with the cell's plans, the plans are not kept for later visits."""
        import revisit
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        a = self.grader(FakeMD(f))
        keys = self.cells(a, la, lo)
        other = [(("d", 1), np.array([[0.0, 0.0], [30.0, 0.0]]), 4.0, np.zeros((2, 6)))]
        with mock.patch.object(grading, "deck_patches_id", lambda dg: "other decks"):
            for key in keys:
                a.store.planner_of_cell(key)._road_stage(key)
        self.assertNotEqual(grading.deck_patches_id(other), grading.deck_patches_id([]))
        b = self.grader(FakeMD(f))
        b.apply(la, lo, np.zeros(50))
        for key in keys:
            self.assertFalse(revisit.has(self.dir, "plans", b.shared._revisit_key(key)))
        os.environ[plancache.RUN_ENV] = "same"          # (the same decks on both sides: kept)
        c = self.grader(FakeMD(f))
        for key in keys:
            c.store.planner_of_cell(key)._road_stage(key)
        d = self.grader(FakeMD(f))
        d.apply(la, lo, np.zeros(50))
        self.assertTrue(all(revisit.has(self.dir, "plans", d.shared._revisit_key(key)) for key in keys))


class _Holder:
    """A Python process running code that prints its own pid once it holds its lock. pid: the holder's os.getpid()
    (on Windows a venv's python.exe is a launcher whose child is the interpreter: Popen's pid is not the holder's)."""

    def __init__(self, code):
        import subprocess
        self.p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, encoding="utf-8")
        line = self.p.stdout.readline().strip()
        if not line.isdigit():
            self.wait()
            raise AssertionError(f"the holder did not start: {line!r}")
        self.pid = int(line)

    def wait(self):
        try:
            self.p.wait(120)
        finally:
            self.p.stdout.close()


def _read(path):
    """path's text, or None when it is not there yet."""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


class LockTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.lock = os.path.join(self.dir, "x.lock")

    def tearDown(self):
        # (a failed test must not leave its locks to the next: holds_none() and the heartbeat's put-off retries are
        # this process's, shared by every test)
        with xproc._HELD_LOCK:
            for table in (xproc._HELD, xproc._PENDING):
                for lk in [k for k in table if k.startswith(self.dir)]:
                    del table[lk]
        getattr(xproc._MINE, "held", set()).clear()
        xproc.set_cancel(None)
        shutil.rmtree(self.dir, ignore_errors=True)

    def take(self, lock, kind="demand"):
        """xproc.take, tried again until it says yes (up to 60 s): another test's heartbeat retry or another process
        sharing the guard file (256 shards) may have the guard for a moment, which says "not now"."""
        end = time.monotonic() + 60.0
        while True:
            if xproc.take(lock, kind):
                return True
            if time.monotonic() > end:
                return False
            time.sleep(0.02)

    def test_a_full_disk_leaves_no_empty_lock(self):
        """The lock's file could be made and its holder not written: left there it named no one, so every process that
        wanted the work waited its whole time for it."""
        real = os.write

        def write(fd, data):
            if data.startswith(b"0 ") or b" %d " % os.getpid() in data:
                raise OSError(28, "No space left on device")
            return real(fd, data)
        with mock.patch.object(xproc.os, "write", write):
            self.assertTrue(self.take(self.lock), "the work is done unlocked")
        self.assertFalse(os.path.exists(self.lock))
        self.assertNotIn(self.lock, xproc._HELD)
        self.assertTrue(self.take(self.lock))
        self.assertTrue(os.path.exists(self.lock))
        xproc.release(self.lock)

    def test_release_tries_again_while_the_file_is_open_elsewhere(self):
        # Windows: a lock another process has open cannot be removed (WinError 32); a release that gave up at once left
        # the lock behind and every process after it waited (GitHub #435)
        self.assertTrue(self.take(self.lock))
        real, calls = os.remove, []

        def busy(path):
            calls.append(path)
            if len(calls) < 3:
                raise PermissionError(32, "in use")
            real(path)
        with mock.patch.object(xproc.os, "remove", busy):
            xproc.release(self.lock)
        self.assertEqual(len(calls), 3)
        self.assertFalse(os.path.exists(self.lock))

    def test_a_dead_holders_lock_is_taken_over(self):
        # the game closed mid-download (the server's processes end with it): its locks were waited out for STALE_S
        import subprocess
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        with open(self.lock, "w") as f:
            f.write(f"{xproc.KIND_RANK['demand']} 0 {p.pid}")
        t0 = time.monotonic()
        got, mine = xproc.once(self.lock, lambda: None, 60.0, "demand")
        self.assertEqual((got, mine), (None, True), "taken over")
        self.assertLess(time.monotonic() - t0, 30.0, "not waited out to wait_s")
        xproc.release(self.lock)

    def test_a_holder_that_dies_while_waited_for_is_noticed(self):
        # a holder alive when first looked at that dies later (a road tile's worker killed, a process ended mid-build):
        # its lock was waited out to wait_s (BUILD_WAIT_S, 180 s), its pid never looked at again
        import subprocess
        import threading
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.6)"])
        reaper = threading.Thread(target=p.wait)        # (reaped at once, as the server's pools do: no zombie)
        reaper.start()
        with open(self.lock, "w") as f:
            f.write(f"{xproc.KIND_RANK['demand']} 0 {p.pid}")
        t0 = time.monotonic()
        try:
            got, mine = xproc.once(self.lock, lambda: None, 60.0, "demand")
        finally:
            reaper.join()
        self.assertEqual((got, mine), (None, True), "taken over")
        self.assertLess(time.monotonic() - t0, 30.0, "noticed, not waited out to wait_s")
        xproc.release(self.lock)

    def test_alive(self):
        self.assertTrue(xproc.alive(os.getpid()))
        self.assertTrue(xproc.alive(None))

    def test_a_held_lock_is_kept_fresh(self):
        # a holder still at work: its lock never STALE_S old (a London cell planned for 2+ minutes on a busy PC had its
        # claim taken over by every process waiting for it, 2026-11-13); a released one is no longer touched
        self.assertTrue(self.take(self.lock))
        old = time.time() - xproc.STALE_S - 5
        os.utime(self.lock, (old, old))
        xproc._touch_held()
        self.assertLess(time.time() - os.path.getmtime(self.lock), 30.0)
        self.assertFalse(xproc.take(self.lock), "not stale: held")
        xproc.release(self.lock)
        with open(self.lock, "w") as f:      # (a lock left behind: a failed release on Windows)
            f.write(f"{xproc.KIND_RANK['demand']} 0 {os.getpid()}")
        os.utime(self.lock, (old, old))
        xproc._touch_held()
        self.assertGreater(time.time() - os.path.getmtime(self.lock), xproc.STALE_S, "not touched once released")
        self.assertTrue(self.take(self.lock), "taken over")
        xproc.release(self.lock)

    def test_a_slow_live_holder_is_waited_for_past_stale_s(self):
        # another process holding a lock longer than STALE_S while it works: waited for, its result read, not done
        # here beside it (before: taken over at STALE_S, then the holder's own release removed the taker's lock)
        h, ready = self.holder(None)
        try:
            with mock.patch.object(xproc, "STALE_S", 1.5):
                got, mine = xproc.once(self.lock, self.finish_after(h, ready, 2.2), 60.0, "demand")
        finally:
            h.go()
            h.wait()
        self.assertEqual((got, mine), ("done", False), "the holder's result, waited for")
        self.assertFalse(os.path.exists(self.lock))

    def holder(self, seconds, heartbeat=0.1):
        """(_Holder, ready): a process holding self.lock (touching it every heartbeat s) for seconds, or until h.go()
        (seconds None: only that; a safety stop after 120 s), then writing the result file ready() reads (made whole
        by a rename: never read half written)."""
        result = os.path.join(self.dir, "result")
        go = self.go_file = os.path.join(self.dir, "go")
        code = ("import os, sys, time; sys.path.insert(0, %r); import xproc; xproc.HEARTBEAT_S = %r\n"
                "end = time.monotonic() + 30\n"
                "while not xproc.take(%r):\n"
                "    assert time.monotonic() < end, 'the lock never had'\n"
                "    time.sleep(0.02)\n"
                "print(os.getpid(), flush=True)\n"
                "stop = time.monotonic() + (%r if %r is not None else 120.0)\n"
                "while time.monotonic() < stop and (%r is not None or not os.path.exists(%r)):\n"
                "    time.sleep(0.01)\n"
                "f = open(%r + '.tmp', 'w', encoding='utf-8'); f.write('done'); f.close(); os.replace(%r + '.tmp', %r)\n"
                "xproc.release(%r)\n"
                ) % (os.path.dirname(xproc.__file__), heartbeat, self.lock, seconds, seconds, seconds, go,
                     result, result, result, self.lock)
        h = _Holder(code)
        h.go = lambda: open(go, "w").close()
        return h, (lambda: _read(result))

    @staticmethod
    def finish_after(h, ready, after_s, when=lambda: True):
        """ready(), letting the holder finish once the wait has gone on for after_s and when() is true: it is still
        at work whatever the machine's load (a sleep of the holder's own could run out before the waiter looked)."""
        t0 = time.monotonic()

        def r():
            if time.monotonic() - t0 > after_s and when():
                h.go()
            return ready()
        return r

    def test_a_working_holder_is_waited_for_past_wait_s(self):
        # live_s: a holder still at work is waited for by a thread holding no lock (London's cells planned again by
        # every process that stopped waiting at WAIT_S, 2026-11-13)
        h, ready = self.holder(None)
        try:
            got, mine = xproc.once(self.lock, self.finish_after(h, ready, 0.8), 0.3, "demand", live_s=60.0)
        finally:
            h.go()
            h.wait()
        self.assertEqual((got, mine), ("done", False))

    def test_a_waiter_holding_a_lock_keeps_wait_s(self):
        # (a thread holding a lock of its own could close a circle of waits: wait_s as before)
        h, ready = self.holder(None)            # (at work until told: never done before the wait ends)
        other = os.path.join(self.dir, "other.lock")
        try:
            self.assertTrue(self.take(other))
            self.assertFalse(xproc.holds_none())
            t0 = time.monotonic()
            got, mine = xproc.once(self.lock, ready, 0.3, "demand", live_s=60.0)
            self.assertEqual((got, mine), (None, False))
            self.assertLess(time.monotonic() - t0, 30.0, "wait_s, not live_s")
            self.assertIsNone(ready(), "the holder still at work when the wait ended")
        finally:
            xproc.release(other)
            h.go()
            h.wait()
        self.assertTrue(xproc.holds_none())

    def test_a_holder_without_heartbeat_keeps_wait_s(self):
        # (a lock not touched lately: its holder not known to be at work)
        h, ready = self.holder(None, heartbeat=600.0)
        try:
            with mock.patch.object(xproc, "LIVE_FRESH_S", 0.2):
                time.sleep(0.3)
                t0 = time.monotonic()
                got, mine = xproc.once(self.lock, ready, 0.3, "demand", live_s=60.0)
            self.assertEqual((got, mine), (None, False))
            self.assertLess(time.monotonic() - t0, 30.0, "wait_s, not live_s")
            self.assertIsNone(ready(), "the holder still at work when the wait ended")
        finally:
            h.go()
            h.wait()

    def test_release_leaves_another_live_holders_lock(self):
        # this process's lock taken over meanwhile: its release must not remove the new holder's
        import subprocess
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertTrue(self.take(self.lock))
            with open(self.lock, "w") as f:         # (taken over: another process's, another token)
                f.write(f"{xproc.KIND_RANK['demand']} 0 {p.pid} theirs")
            xproc.release(self.lock)
            self.assertTrue(os.path.exists(self.lock), "a live holder's lock kept")
            self.assertFalse(xproc.break_dead(self.lock), "alive: not broken")
        finally:
            p.kill()
            p.wait()
        self.assertTrue(xproc.break_dead(self.lock))
        self.assertFalse(os.path.exists(self.lock), "a dead holder's lock removed")

    def dead_pid(self):
        import subprocess
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        return p.pid

    def test_two_reclaimers_never_remove_the_new_holders_lock(self):
        # two waiters saw the same dead holder: the first breaks its lock and a new planner takes it; the second's
        # break must leave the new planner's (before: both removed, a third process planned beside the new one)
        import subprocess
        with open(self.lock, "w") as f:
            f.write(f"{xproc.KIND_RANK['demand']} 0 {self.dead_pid()} t0")
        self.assertTrue(xproc.break_dead(self.lock, "t0"), "the first waiter")
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            with open(self.lock, "w") as f:
                f.write(f"{xproc.KIND_RANK['demand']} 0 {p.pid} t1")
            self.assertFalse(xproc.break_dead(self.lock, "t0"), "the second waiter: another token")
            self.assertFalse(xproc.break_dead(self.lock), "the second waiter: a live holder")
            self.assertEqual(xproc._token(self.lock), "t1")
        finally:
            p.kill()
            p.wait()

    def test_a_break_is_one_step_under_the_guard(self):
        # the interleaving: waiter B has read the dead holder and is about to remove; waiter A breaks the lock and a
        # new planner takes it meanwhile. Under the folder's guard A waits for B's step, then finds nothing to break,
        # and the new planner's lock stays
        import threading
        dead = self.dead_pid()
        with open(self.lock, "w") as f:
            f.write(f"{xproc.KIND_RANK['demand']} 0 {dead} t0")
        inside, real = threading.Event(), xproc.alive

        def slow_alive(pid):
            if pid == dead and threading.current_thread().name == "B":
                inside.set()
                time.sleep(0.3)
            return real(pid)
        got = {}
        with mock.patch.object(xproc, "alive", slow_alive):
            b = threading.Thread(target=lambda: got.setdefault("B", xproc.break_dead(self.lock, "t0")), name="B")
            b.start()
            self.assertTrue(inside.wait(60))
            got["A"] = xproc.break_dead(self.lock, "t0")        # (waits for B's step)
            got["planner"] = self.take(self.lock)
            b.join(60)
        self.assertEqual(got, {"B": True, "A": False, "planner": True})
        with xproc._HELD_LOCK:
            mine = xproc._HELD.get(self.lock)
        self.assertEqual(xproc._token(self.lock), mine, "the new planner's lock kept")
        xproc.release(self.lock)
        self.assertFalse(os.path.exists(self.lock))

    def test_a_retried_release_is_not_overtaken(self):
        # Windows: a release whose remove fails while a waiter has the lock open retries; meanwhile a process taking
        # the lock over as stale waits for the guard, so the retry never removes that process's new lock
        import threading
        self.assertTrue(self.take(self.lock))
        real, calls, racer = os.remove, [], {}

        def busy(path):
            calls.append(path)
            if len(calls) == 1:
                old = time.time() - xproc.STALE_S - 5
                os.utime(self.lock, (old, old))         # (stale to the racer)
                t = threading.Thread(target=lambda: racer.setdefault("took", xproc.take(self.lock)))
                t.start()
                racer["t"] = t
            if len(calls) < 3:
                time.sleep(0.15)
                raise PermissionError(32, "in use")
            real(path)
        with mock.patch.object(xproc.os, "remove", busy):
            xproc.release(self.lock)
            racer["t"].join(60)
        self.assertEqual(racer["took"], True)
        self.assertEqual(len(calls), 3)
        with xproc._HELD_LOCK:
            mine = xproc._HELD.get(self.lock)
        self.assertIsNotNone(mine)
        self.assertEqual(xproc._token(self.lock), mine, "the racer's lock, not removed by the retry")
        xproc.release(self.lock)

    def test_a_long_live_wait_is_logged(self):
        h, ready = self.holder(None)
        try:
            with mock.patch.object(xproc, "LIVE_WARN_S", 0.4), self.assertLogs("earthd.xproc", "WARNING") as cm:
                # (the holder finishes once the warning is logged: never before it, however slow the machine)
                got, mine = xproc.once(self.lock, self.finish_after(h, ready, 0.0, lambda: bool(cm.records)), 0.2,
                                       "demand", live_s=60.0, live_note="cell 14/1/2's plans")
        finally:
            h.go()
            h.wait()
        self.assertEqual((got, mine), ("done", False))
        self.assertIn("cell 14/1/2's plans", cm.output[0])
        self.assertIn(str(h.pid), cm.output[0])

    class _GuardHeld:
        """self.lock's guard held by another owner (its own descriptor: as another process holding it)."""

        def __init__(self, lock):
            self.path = xproc._guard_path(lock)

        def __enter__(self):
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
            end = time.monotonic() + 60.0       # (another test's put-off retry or process may have it for a moment)
            while not xproc._try_lock(self.fd):
                assert time.monotonic() < end, "the guard free at the start"
                time.sleep(0.02)
            return self

        def __exit__(self, *exc):
            os.close(self.fd)           # (its OS lock goes with it)
            return False

    def snapshot(self):
        with open(self.lock, "rb") as f:
            return f.read(), os.stat(self.lock).st_mtime_ns

    def test_a_busy_guard_changes_nothing(self):
        # a guard not had in GUARD_WAIT_S: no lock created, taken over or removed, "not now" said in bounded time (it
        # went on unguarded before, and a reclaimer paused with a stale read removed the new holder's lock)
        with open(self.lock, "w", encoding="utf-8") as f:
            f.write(f"{xproc.KIND_RANK['demand']} 0 {self.dead_pid()} t0")
        old = time.time() - xproc.STALE_S - 5
        os.utime(self.lock, (old, old))
        before = self.snapshot()
        with mock.patch.object(xproc, "GUARD_WAIT_S", 0.2), self._GuardHeld(self.lock):
            t0 = time.monotonic()
            self.assertFalse(xproc.take(self.lock), "stale, but its guard busy: not taken")
            self.assertFalse(xproc.break_dead(self.lock, "t0"), "dead, but its guard busy: not broken")
            self.assertLess(time.monotonic() - t0, 4.0, "bounded (GUARD_WAIT_S 0.2 each; unpatched 5 s each)")
            self.assertEqual(self.snapshot(), before, "nothing changed")
        self.assertTrue(self.take(self.lock), "the guard free: the stale lock taken over")
        xproc.release(self.lock)

    def test_a_release_with_its_guard_busy_is_put_off(self):
        # release cannot have the guard: the lock stays, no longer kept fresh (it goes stale, and is a dead holder's
        # once this process is gone), and is removed when the guard comes free
        self.assertTrue(self.take(self.lock))
        token = xproc._token(self.lock)
        with mock.patch.object(xproc, "GUARD_WAIT_S", 0.2), self._GuardHeld(self.lock):
            t0 = time.monotonic()
            xproc.release(self.lock)
            self.assertLess(time.monotonic() - t0, 4.0, "bounded (GUARD_WAIT_S 0.2; unpatched 5 s)")
            self.assertEqual(xproc._token(self.lock), token, "left as it was")
            old = time.time() - 30
            os.utime(self.lock, (old, old))
            xproc._touch_held()
            self.assertLess(os.stat(self.lock).st_mtime, time.time() - 20, "not kept fresh")
            xproc._retry_pending()
            self.assertTrue(os.path.exists(self.lock), "the guard still busy: still there")
        end = time.monotonic() + 60.0
        while os.path.exists(self.lock) and time.monotonic() < end:
            xproc._retry_pending()
            time.sleep(0.05)
        self.assertFalse(os.path.exists(self.lock), "removed once the guard came free")
        with xproc._HELD_LOCK:
            self.assertNotIn(self.lock, xproc._PENDING)

    def test_a_windows_guard_timeout_changes_nothing(self):
        # Windows' byte lock busy for GUARD_WAIT_S (msvcrt.locking failing): nothing changed, as on Linux
        fake = SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, calls=0)

        def locking(fd, mode, n):
            fake.calls += 1
            raise PermissionError(13, "locked")
        fake.locking = locking
        with open(self.lock, "w", encoding="utf-8") as f:
            f.write(f"{xproc.KIND_RANK['demand']} 0 {self.dead_pid()} t0")
        old = time.time() - xproc.STALE_S - 5
        os.utime(self.lock, (old, old))
        before = self.snapshot()
        with mock.patch.object(xproc, "GUARD_WAIT_S", 0.2), mock.patch.object(xproc.sys, "platform", "win32"), \
                mock.patch.dict(sys.modules, {"msvcrt": fake}):
            t0 = time.monotonic()
            self.assertFalse(xproc.take(self.lock))
            self.assertFalse(xproc.break_dead(self.lock, "t0"))
            self.assertLess(time.monotonic() - t0, 4.0, "bounded (GUARD_WAIT_S 0.2 each; unpatched 5 s each)")
        self.assertGreater(fake.calls, 2, "polled, not blocked")
        self.assertEqual(self.snapshot(), before, "nothing changed")

    def test_a_held_guard_never_holds_a_waiter_past_its_deadline(self):
        # a process stopped or stuck holding a shard's guard: once and roadz's part wait still end at their own
        # deadlines, and a cancelled job still stops (Linux took the guard with a blocking flock before)
        import pools
        import roadz
        with mock.patch.object(xproc, "GUARD_WAIT_S", 0.2), self._GuardHeld(self.lock):
            t0 = time.monotonic()
            self.assertEqual(xproc.once(self.lock, lambda: None, 0.5, "demand"), (None, False))
            self.assertLess(time.monotonic() - t0, 4.0, "ends at its own deadline (unpatched guard wait: 5 s)")
            t0 = time.monotonic()
            self.assertEqual(roadz._await_part(self.lock, os.path.join(self.dir, "part"), 0.5), (None, False))
            self.assertLess(time.monotonic() - t0, 4.0, "ends at its own deadline (unpatched guard wait: 5 s)")
            xproc.set_cancel(lambda: True)
            try:
                t0 = time.monotonic()
                with self.assertRaises(pools.Abandoned):
                    xproc.once(self.lock, lambda: None, 30.0, "demand")
                self.assertLess(time.monotonic() - t0, 4.0, "ends at its own deadline (unpatched guard wait: 5 s)")
            finally:
                xproc.set_cancel(None)
        self.assertFalse(os.path.exists(self.lock), "no lock made without its guard")

    def test_a_dead_holder_behind_a_busy_guard_keeps_the_deadline(self):
        # a dead holder's lock whose guard another process holds for good: break_dead fails each time, and the waits
        # still end at their deadlines and on cancel (they went round breaking it again before those checks); fresh
        # and stale (take waiting on the same guard)
        import pools
        import roadz
        dead = self.dead_pid()
        for stale in (False, True):
            with open(self.lock, "w", encoding="utf-8") as f:
                f.write(f"{xproc.KIND_RANK['demand']} 0 {dead} t0")
            if stale:
                old = time.time() - xproc.STALE_S - 5
                os.utime(self.lock, (old, old))
            before = self.snapshot()
            with mock.patch.object(xproc, "GUARD_WAIT_S", 0.2), self._GuardHeld(self.lock):
                t0 = time.monotonic()
                self.assertEqual(xproc.once(self.lock, lambda: None, 0.5, "demand"), (None, False))
                self.assertLess(time.monotonic() - t0, 4.0, "ends at its own deadline (unpatched guard wait: 5 s)")
                t0 = time.monotonic()
                self.assertEqual(roadz._await_part(self.lock, os.path.join(self.dir, "part"), 0.5), (None, False))
                self.assertLess(time.monotonic() - t0, 4.0, "ends at its own deadline (unpatched guard wait: 5 s)")
                xproc.set_cancel(lambda: True)
                try:
                    t0 = time.monotonic()
                    with self.assertRaises(pools.Abandoned):
                        xproc.once(self.lock, lambda: None, 30.0, "demand")
                    self.assertLess(time.monotonic() - t0, 4.0, "ends at its own deadline (unpatched guard wait: 5 s)")
                finally:
                    xproc.set_cancel(None)
            self.assertEqual(self.snapshot(), before, "nothing changed without its guard")
            os.remove(self.lock)

    def test_put_off_releases_never_starve_the_held_locks(self):
        # many releases put off behind busy guards: a beat still touches the held locks first and takes no longer
        # than its batch (25 busy guards cost 5 s each before, the held locks went stale past STALE_S)
        locks = [os.path.join(self.dir, f"p{n}.lock") for n in range(25)]
        active = os.path.join(self.dir, "active.lock")
        held = {}
        try:
            for lk in locks:
                self.assertTrue(self.take(lk))
            for lk in locks:
                path = xproc._guard_path(lk)
                if path not in held:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
                    end = time.monotonic() + 60.0   # (another test's put-off retry or process may have it a moment)
                    while not xproc._try_lock(fd):
                        if time.monotonic() > end:
                            os.close(fd)
                            self.fail("a guard busy at the start")
                        time.sleep(0.02)
                    held[path] = fd
            with mock.patch.object(xproc, "GUARD_WAIT_S", 0.01):
                for lk in locks:
                    xproc.release(lk)
            with xproc._HELD_LOCK:
                self.assertTrue(all(lk in xproc._PENDING for lk in locks), "all put off")
            n = 0
            while xproc._guard_path(active) in held:        # (one whose own guard is free: not needed by a touch)
                n += 1
                active = os.path.join(self.dir, f"active{n}.lock")
            self.assertTrue(self.take(active))
            for _ in range(3):
                old = time.time() - 30
                os.utime(active, (old, old))
                xproc._NEXT_TOUCH[0] = 0.0          # (a touch due)
                t0 = time.monotonic()
                xproc._beat()
                self.assertLess(time.monotonic() - t0, xproc.PENDING_BATCH_S + 4.0, "a beat bounded")
                self.assertGreater(os.stat(active).st_mtime, time.time() - 20, "the held lock touched")
            with xproc._HELD_LOCK:
                self.assertTrue(all(lk in xproc._PENDING for lk in locks), "still put off: guards busy")
        finally:
            for fd in held.values():
                os.close(fd)
        end = time.monotonic() + 60.0
        while any(os.path.exists(lk) for lk in locks) and time.monotonic() < end:
            xproc._beat()
            time.sleep(0.05)
        self.assertFalse([lk for lk in locks if os.path.exists(lk)], "released once their guards came free")
        xproc.release(active)

    def test_waiter_reads_the_holders_urgency_once(self):
        self.assertTrue(xproc.take(self.lock, "demand"))
        with mock.patch.object(xproc, "_holder_at", wraps=xproc._holder_at) as lu:    # (once's: the lock mapped once)
            got, mine = xproc.once(self.lock, lambda: None, 0.3, "demand")
        self.assertEqual((got, mine), (None, False), "waited out wait_s")
        self.assertEqual(lu.call_count, 1)
        xproc.release(self.lock)


class AirportTagTest(unittest.TestCase):
    """#1588 unit G, the drop (the user, 2026-12-14): the tunnel solve reads no airport ground (blockworker's and
    earthd's tunnel_raw and the tunnel chain stores' raw: ground(..., airports=False), as tq410 left the bus yards out),
    so no road plan depends on the airports: every cell keeps dev's plans key with airports on or off, near a runway
    too, takes baked, decided and shared plans and shares its own as on dev (the per-cell tag of Codex r1 F2,
    airportgrade.cell_tags / ACTIVE / plancache.airport_tags, is gone). PLANS_FORMAT 194 and FACTS_FORMAT 70."""

    def setUp(self):
        import airportgrade
        from test_airportsmooth import BOUNDARY, MID_LON, SOUTH_M, RollingDem, boundary_world
        self.ag_mod, self.dem, self.world = airportgrade, RollingDem(), boundary_world
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.pc = plancache.PlanCache(os.path.join(self.dir, "plans", "test"), "w0s0")
        self.pc.persist = (self.dir, (plancache.FRAMES, "w0s0", None))
        south = mapcells.cell_of(BOUNDARY - SOUTH_M / 111320.0, MID_LON)
        self.key_in = tuple(south)                                  # the runway's own cell
        self.key_reach = (south.z, south.x, south.y - 1)            # north of the boundary: the smoothing's reach only
        self.key_out = (south.z, south.x, south.y - 2)              # wholly past the reach
        self.key_far = tuple(mapcells.cell_of(44.0, 6.0))           # no airport near
        self.cells = (self.key_in, self.key_reach, self.key_out, self.key_far)

    def grader(self, **kw):
        return self.ag_mod.AirportGrader(self.world(**kw), self.dem)

    def key(self, grader, k, pc=None):
        """The plans' revisit key of cell k with grader the process's airports (None: off), set wherever a process
        could keep it (the old seam airportgrade.ACTIVE included: nothing reads it)."""
        with mock.patch.object(self.ag_mod, "ACTIVE", grader, create=True):
            return (pc or self.pc)._revisit_key(k)

    def dev_key(self, k):
        """The key dev made (no airport part)."""
        import revisit
        import roadsurf
        import roadz
        return revisit.format_key("plans", plancache.plans_format(), *self.pc.persist[1],
                                  (int(k[0]), int(k[1]), int(k[2])), *roadz.hk_tags(k), *roadz.tlm_tags(k),
                                  *roadsurf.cell_tags(k))

    def test_the_per_cell_tag_is_gone(self):
        for name in ("ACTIVE", "cell_tags", "TAGS_KEPT"):
            self.assertFalse(hasattr(self.ag_mod, name), f"airportgrade.{name}")
        self.assertFalse(hasattr(self.ag_mod.AirportGrader, "cell_digest"))
        self.assertFalse(hasattr(plancache, "airport_tags"))

    def test_every_cell_keeps_devs_key(self):
        on, moved = self.grader(), self.grader(length_m=3010.0)
        for k in self.cells:
            want = self.dev_key(k)
            self.assertEqual({self.key(None, k), self.key(on, k), self.key(moved, k)}, {want},
                             f"cell {k}: dev's key whatever the airports")

    def test_far_cells_keep_devs_pinned_key(self):
        """PLANS_FORMAT 194 and FACTS_FORMAT 70 (bridges past an underpass; 193 and 69: the seventh tunnel batch; 192: a short lid at a tunnel's end; 191: one tunnel network from every cell; FACTS_FORMAT 68: the fifth tunnel batch), and cells keep the very key dev gave them (literals made on dev
        d8f3237ec's plancache, the format marker pinned: plans_switches_key reads BNE_*); the runway's cells the dev
        formula above."""
        import revisit
        import roads
        self.assertEqual((plancache.PLANS_FORMAT, roads.FACTS_FORMAT), (194, 70))
        want = {(14, 8465, 5957): "876996ba20b2cfce2ee3906f729522b807605eac",     # no airport near
                (14, 8511, 5891): "a63ef6fee58fdaed2163221123a4c8a06fcbbfd4"}     # past the runway's reach
        self.assertEqual(sorted(want), sorted((self.key_far, self.key_out)))
        with mock.patch.object(revisit, "format_marker", lambda kind, fmt: f"fmt:{kind}:{fmt}:pinned"), \
                mock.patch.object(plancache, "plans_format", lambda: "114.35"):
            for grader in (None, self.grader(), self.grader(length_m=3010.0)):
                for k, h in sorted(want.items()):
                    self.assertEqual(self.key(grader, k), h, f"cell {k}, airports {'on' if grader else 'off'}")
                for k in (self.key_in, self.key_reach):
                    self.assertEqual(self.key(grader, k), self.dev_key(k))

    def test_cells_near_a_runway_take_baked_and_shared_plans(self):
        """A runway's cells ask the packs and are shared and taken from other players, as on dev."""
        import bakepack
        import mpshare
        on = self.grader()
        asked = []

        def find(*a, **kw):
            asked.append(a[1])
            return None
        with mock.patch.object(self.ag_mod, "ACTIVE", on, create=True), \
                mock.patch.object(bakepack, "find", find), mock.patch.object(bakepack, "packs", lambda d: []):
            for k in (self.key_in, self.key_reach):
                self.assertFalse(mpshare.local_only(k), f"cell {k}: shared as on dev")
                self.pc._baked(k)
        self.assertEqual(len(asked), 2, "each runway cell asks the packs")

    def test_the_workers_set_no_seam(self):
        """blockworker.load_airports makes a grader and sets no plans seam (airportgrade.ACTIVE is gone)."""
        import airports
        import blockworker
        db = self.world()
        with mock.patch.object(airports.Store, "load", lambda s, **kw: db):
            g = blockworker.load_airports(self.dir, self.dem, blockworker.AIRPORTS_POINTER)
        self.assertIsNotNone(g)
        self.assertFalse(hasattr(self.ag_mod, "ACTIVE"))

    def test_the_hubs_share_store_follows(self):
        """earthd's share_store (the BeamMP hub's PlanCache) keys every cell as dev, airports on or off."""
        import earthd
        for grader in (None, self.grader()):
            srv = SimpleNamespace(cache_dir=self.dir, road_widths=None, sea=None, mapdata=None, airports=grader)
            hub = earthd.Server.share_store(srv)
            for k in self.cells:
                self.assertEqual(self.key(grader, k, pc=hub), self.key(grader, k),
                                 f"airports {'on' if grader else 'off'}, cell {k}: the hub's key = the processes'")
                self.assertEqual(self.key(grader, k, pc=hub), hub._revisit_key(k))


class AirportPlanGuardTest(unittest.TestCase):
    """Static guard of the drop (#1588 unit G, the user 2026-12-14): no planning path reaches the airport grader.
    (1) the planning modules (plans, cell facts, the tunnel solve, the plans' sharing and archives) name no airport
    module nor any airport state; (2) every ground the tunnel solve reads (an assignment to tunnel_raw, or to a tunnel
    chain store's raw) is ground(..., airports=False), and every ground(..., yards=False) call (the tunnels' raw ground)
    leaves the airports out too; (3) blockworker.ground(..., airports=False) never calls the process's grader."""

    PLANNING = ("grading", "roads", "roadsys", "plancache", "mpshare", "decisions", "bakepack", "gradesep", "portals",
                "deckseat", "deckspans", "tunnellids", "roadz", "roadshape", "roadsmooth", "roadstate", "railways",
                "sharehelper")
    AIRPORT_MODULES = {"airportgrade", "airportsmooth", "airports", "runwaygeom", "runwaymarks"}

    @staticmethod
    def tree(mod):
        import ast
        from pathlib import Path
        path = Path(__file__).resolve().parents[1] / f"{mod}.py"
        return ast.parse(path.read_text(encoding="utf-8"), str(path))

    @staticmethod
    def _mode_args(tree):
        """The nodes stating a blockworker.init / init_late call's airports mode as blockworker.AIRPORTS_POINTER (its
        9th argument or airports=): sharehelper's worker init (dev passed a literal True there; design3: every caller
        states its mode, test_airportgrade RunFileTest). Naming the mode reaches no airport module."""
        import ast
        out = set()
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("init", "init_late")
                    and getattr(n.func.value, "id", "") in ("bw", "blockworker")):
                continue
            arg = next((k.value for k in n.keywords if k.arg == "airports"), None)
            if arg is None and len(n.args) > 8:
                arg = n.args[8]
            if (isinstance(arg, ast.Attribute) and arg.attr == "AIRPORTS_POINTER"
                    and getattr(arg.value, "id", "") in ("bw", "blockworker")):
                out.add(id(arg))
        return out

    def test_planning_modules_name_no_airport(self):
        import ast
        for mod in self.PLANNING:
            hits = []
            tree = self.tree(mod)
            mode = self._mode_args(tree)
            for node in ast.walk(tree):
                if id(node) in mode:
                    continue
                if isinstance(node, ast.Import):
                    hits += [a.name for a in node.names if a.name.split(".")[0] in self.AIRPORT_MODULES]
                elif isinstance(node, ast.ImportFrom):
                    if (node.module or "").split(".")[0] in self.AIRPORT_MODULES:
                        hits.append(node.module)
                elif isinstance(node, ast.Name) and ("airport" in node.id.lower() or "runway" in node.id.lower()):
                    hits.append(node.id)
                elif isinstance(node, ast.Attribute) and ("airport" in node.attr.lower()
                                                          or "runway" in node.attr.lower()):
                    hits.append(node.attr)
                elif isinstance(node, ast.Constant) and node.value in self.AIRPORT_MODULES:
                    hits.append(node.value)         # (sys.modules.get("airportgrade"), importlib)
            self.assertEqual(hits, [], f"{mod}.py reaches the airports")

    @staticmethod
    def _ground_calls(node):
        import ast
        for n in ast.walk(node):
            if isinstance(n, ast.Call):
                f = n.func
                name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
                if name == "ground":
                    yield n

    @staticmethod
    def _kw(call, name):
        import ast
        for k in call.keywords:
            if k.arg == name:
                return k.value.value if isinstance(k.value, ast.Constant) else k.value
        return None

    def test_the_tunnels_ground_leaves_the_airports_out(self):
        import ast
        seen = 0
        for mod in ("blockworker", "earthd"):
            tree = self.tree(mod)
            for c in self._ground_calls(tree):
                if self._kw(c, "yards") is False:
                    self.assertIs(self._kw(c, "airports"), False,
                                  f"{mod}.py:{c.lineno}: ground(yards=False) is the tunnels' raw ground")
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Attribute) and t.attr in ("tunnel_raw", "raw") and \
                                isinstance(node.value, ast.Lambda):
                            calls = list(self._ground_calls(node.value))
                            if t.attr == "tunnel_raw":
                                self.assertTrue(calls, f"{mod}.py:{node.lineno}: tunnel_raw is ground(...)")
                            for c in calls:
                                seen += 1
                                self.assertIs(self._kw(c, "airports"), False,
                                              f"{mod}.py:{node.lineno}: the tunnels' ground with the airports")
        self.assertEqual(seen, 5, "blockworker: the anchor's and the frame grader's tunnel_raw and tunnel_profiles' "
                                  "raw; earthd: grader_for's tunnel_raw and tunnels_of's raw")

    def test_the_tunnel_stores_own_ground_leaves_the_airports_out(self):
        """Codex r2 #5: the chain store hands each tunnel store the caller's (airport-aware) elev, read by _ground (a
        portal's end without the grading's ends, the bore fit's crossings): every tunnel store setup (the one that sets
        .raw) sets .elev = airport_free(...) too."""
        import ast
        seen = 0
        for mod in ("blockworker", "earthd"):
            for fn in ast.walk(self.tree(mod)):
                if not isinstance(fn, ast.FunctionDef) or fn.name != "setup":     # (ChainStore's setup(profiles))
                    continue
                sets = {t.attr: node.value for node in ast.walk(fn) if isinstance(node, ast.Assign)
                        for t in node.targets if isinstance(t, ast.Attribute)}
                if not isinstance(sets.get("raw"), ast.Lambda):
                    continue
                seen += 1
                v = sets.get("elev")
                f = v.func if isinstance(v, ast.Call) else None
                name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
                self.assertEqual(name, "airport_free", f"{mod}.py:{fn.lineno}: a tunnel store's elev with the airports")
        self.assertEqual(seen, 2, "blockworker.tunnel_profiles' setup and earthd chain_view's tunnel setup")

    @staticmethod
    def _witness():
        """Codex r2 #5's witness: a 3 km runway (le end at (45, 7), heading 090) and a DEM hump 500 m north of its
        middle, where a dry tunnel portal sits (inside the smoothing's full zone). (grader, dem, la, lo): the portal."""
        import airportgrade
        from test_airportgrade import one_runway
        pla, plo = 45.0 + 500.0 / 111320.0, 7.0 + 1500.0 / (111320.0 * np.cos(np.radians(45.0)))

        class HumpDem:
            def sample(self, la, lo, zoom, progress=None):
                la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
                d2 = ((la - pla) * 111320.0) ** 2 + ((lo - plo) * 78715.0) ** 2
                return 100.0 + 30.0 * np.exp(-d2 / 150.0 ** 2)
        dem = HumpDem()
        return (airportgrade.AirportGrader(one_runway(45.0, 7.0), dem), dem,
                np.array([pla, pla + 0.0002]), np.array([plo, plo]))

    def _check_store(self, prof, la, lo, free, aware):
        xy = np.column_stack(prof.frame.geodetic_to_enu(la, lo, np.zeros(len(la)))[:2])
        la2, lo2, _ = prof.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        want = prof.frame.geodetic_to_enu(la2, lo2, free(la2, lo2))[2]
        with_air = prof.frame.geodetic_to_enu(la2, lo2, aware(la2, lo2))[2]
        self.assertGreater(float(np.abs(with_air - want).max()), 1.0, "the witness: the smoothing moves the hump")
        np.testing.assert_allclose(prof._ends_ground(xy), want, rtol=0, atol=1e-6,
                                   err_msg="grading off: the portal's end on the airport-free ground")
        np.testing.assert_allclose(prof._ground(xy), want, rtol=0, atol=1e-6,
                                   err_msg="the tunnel store's ground (the bore fit's crossings) airport-free")

    def test_the_live_tunnel_store_reads_no_airport_ground_blockworker(self):
        """Roads and airports on, grading off (g None: no ends): the worker's tunnel store (tunnel_profiles) as the
        anchor tiles make it (deckseat.tile_elev over blockworker.ground)."""
        import blockworker
        import deckseat
        import geodesy
        ag, dem, la, lo = self._witness()
        saved = blockworker._s
        self.addCleanup(setattr, blockworker, "_s", saved)
        blockworker._s = SimpleNamespace(airports=ag, lids=None, sea=None, dem=dem, md=None, lock=threading.Lock(),
                                         tunnels={})
        frame = geodesy.EnuFrame(45.0, 7.02)
        elev = deckseat.tile_elev(frame, dem.sample, 17, None, blockworker.ground)
        view = blockworker.tunnel_profiles(None, frame, elev, None)
        self._check_store(view.cs.store_at(la[0], lo[0]), la, lo,
                          lambda a, o: blockworker.ground(None, a, o, dem.sample(a, o, 17), airports=False),
                          lambda a, o: blockworker.ground(None, a, o, dem.sample(a, o, 17)))
        np.testing.assert_allclose(view._ground(np.column_stack(frame.geodetic_to_enu(la, lo, np.zeros(2))[:2])),
                                   frame.geodetic_to_enu(la, lo, elev(la, lo))[2], rtol=0, atol=1e-6,
                                   err_msg="the view's read side (portal walls on the terrain) keeps the terrain")

    def test_the_live_tunnel_store_reads_no_airport_ground_earthd(self):
        """The same through earthd.Server.chain_view (the server's own tunnel store, tunnels_of)."""
        import earthd
        import geodesy
        ag, dem, la, lo = self._witness()
        srv = earthd.Server.__new__(earthd.Server)
        srv.airports, srv.lids, srv.sea, srv.dem, srv.mapdata = ag, None, None, dem, None
        anchor = SimpleNamespace(frame=geodesy.EnuFrame(45.0, 7.02))

        def elev(a, o):
            return srv.ground(anchor.frame, a, o, dem.sample(a, o, 17), None)
        view = srv.chain_view(anchor, "tunnels", elev, None)
        self._check_store(view.cs.store_at(la[0], lo[0]), la, lo,
                          lambda a, o: srv.ground(None, a, o, dem.sample(a, o, 17), airports=False), elev)

    def test_ground_without_airports_never_calls_the_grader(self):
        import blockworker

        class Boom:
            def apply(self, *a, **kw):
                raise AssertionError("the airport grader called")
        saved = blockworker._s
        self.addCleanup(setattr, blockworker, "_s", saved)
        blockworker._s = SimpleNamespace(airports=Boom(), lids=None, sea=None)
        la, lo = np.array([45.0, 45.001]), np.array([7.0, 7.001])
        z = np.array([100.0, 101.0])
        got = blockworker.ground(None, la, lo, z, yards=False, airports=False)
        blockworker._s = SimpleNamespace(airports=None, lids=None, sea=None)
        np.testing.assert_array_equal(got, blockworker.ground(None, la, lo, z, yards=False))
        with self.assertRaises(AssertionError):
            blockworker._s = SimpleNamespace(airports=Boom(), lids=None, sea=None)
            blockworker.ground(None, la, lo, z, yards=False)        # (the guard is discriminating)


class PortalDecksStoreTest(unittest.TestCase):
    """A cell's corrected decks for the tunnel portals' ground in the revisit cache (portal_load / portal_store)."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name

    def cache(self, versions=("a",), signature="s"):
        pc = plancache.PlanCache(os.path.join(self.dir, "run"), signature, versions=versions)
        pc.persist = (self.dir, (plancache.FRAMES, pc.signature, versions))
        return pc

    def test_round_trip_and_what_it_is_kept_by(self):
        rng = np.random.default_rng(3)
        lines = [rng.normal(0, 900, (k, 2)) for k in (2, 7)]
        decks = [(grading.deck_key(ln, 4.25), ln, 4.25, rng.normal(0, 50, (m, 6))) for ln, m in zip(lines, (3, 11))]
        decks.sort()
        region = (3, -4)
        pc = self.cache()
        item, got = pc.portal_load(KEY, region)
        self.assertIsNotNone(item)
        self.assertIsNone(got)
        self.assertTrue(pc.portal_store(item, KEY, region, decks))
        back = self.cache().portal_load(KEY, region)[1]
        self.assertEqual([(k, h) for k, _l, h, _r in back], [(k, h) for k, _l, h, _r in decks])
        for (_k, ln, _h, r), (_k2, ln2, _h2, r2) in zip(back, decks):
            self.assertEqual((ln.dtype, ln.shape, ln.tobytes()), (ln2.dtype, ln2.shape, ln2.tobytes()))
            self.assertEqual((r.dtype, r.shape, r.tobytes()), (r2.dtype, r2.shape, r2.tobytes()))
        # another region's frame, map data or settings: none
        self.assertIsNone(pc.portal_load(KEY, (3, -5))[1])
        self.assertIsNone(self.cache(versions=("b",)).portal_load(KEY, region)[1])
        self.assertIsNone(self.cache(signature="t").portal_load(KEY, region)[1])
        # no decks near a cell is an answer too
        item, _ = pc.portal_load(KEY, (9, 9))
        self.assertTrue(pc.portal_store(item, KEY, (9, 9), []))
        self.assertEqual(self.cache().portal_load(KEY, (9, 9))[1], [])

    def test_not_kept(self):
        pc = self.cache()
        item, _ = pc.portal_load(KEY, (1, 1))
        # (the map data changed while they were made: neither the old key nor the new one gets them)
        pc.persist = (self.dir, (plancache.FRAMES, pc.signature, ("b",)))
        self.assertFalse(pc.portal_store(item, KEY, (1, 1), []))
        self.assertIsNone(self.cache().portal_load(KEY, (1, 1))[1])
        self.assertIsNone(self.cache(versions=("b",)).portal_load(KEY, (1, 1))[1])
        # without a revisit cache, or a planner without a region
        self.assertEqual(plancache.PlanCache(self.dir, "s").portal_load(KEY, (1, 1)), (None, None))
        self.assertEqual(pc.portal_load(KEY, None), (None, None))
        self.assertFalse(pc.portal_store(None, KEY, None, []))
        # rows that are not one table: made again, never an error in the reader's job
        item, _ = pc.portal_load(KEY, (1, 1))
        ln = np.zeros((2, 2))
        self.assertFalse(pc.portal_store(item, KEY, (1, 1), [((1,), ln, 1.0, np.zeros((2, 6))), ((2,), ln, 1.0, np.zeros((2, 5)))]))

    def test_an_unreadable_one_is_made_again(self):
        import revisit
        pc = self.cache()
        item, _ = pc.portal_load(KEY, (1, 1))
        self.assertTrue(revisit.store(self.dir, "portaldecks", item, {"decks.npz": b"not one"}))
        self.assertEqual(pc.portal_load(KEY, (1, 1)), (item, None))


if __name__ == "__main__":
    unittest.main()
