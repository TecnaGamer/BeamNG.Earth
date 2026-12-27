"""revisit's build scopes (revisit.scope / begin, task): a fault counts for the builds that read what failed, not for
every build of the process; a fault no scope covers still counts for all (a first visit kept almost nothing while
every fault was the process's, 2026-11-13). Both sides: a build that read something short is never kept."""
import os
import sys
import tempfile
import threading
import unittest
import unittest.mock
from concurrent.futures import ThreadPoolExecutor as StdPool
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import revisit  # noqa: E402
from runtimeprofiler import ThreadPoolExecutor  # noqa: E402


def in_thread(fn):
    t = threading.Thread(target=fn)
    t.start()
    t.join()


class ScopeTest(unittest.TestCase):
    def test_another_builds_fault_does_not_spoil_this_one(self):
        with revisit.scope() as mine:
            def other():
                with revisit.scope() as theirs:
                    revisit.fault()
                    revisit.fault(lidar=True)
                self.assertFalse(theirs.complete)
            in_thread(other)
        self.assertTrue(mine.complete, "another build's fault in its own thread")

    def test_own_faults_and_nested_scopes(self):
        with revisit.scope() as outer:
            with revisit.scope() as inner:
                revisit.fault(lidar=True)
            self.assertFalse(inner.complete)
        self.assertFalse(outer.complete, "what the inner build read, the outer one read too")
        with revisit.scope() as b:
            revisit.fault(here=True)
        self.assertFalse(b.complete)

    def test_a_fault_no_scope_covers_spoils_every_running_build(self):
        with revisit.scope() as b:
            in_thread(revisit.fault)            # (a background thread of its own: anyone may read what it made)
        self.assertFalse(b.complete)
        with revisit.scope() as b:
            in_thread(lambda: revisit.fault(lidar=True))     # (said where it is read: not the process's)
            in_thread(lambda: revisit.fault(here=True))
        self.assertTrue(b.complete)

    def test_a_pool_task_counts_for_its_submitter_and_whoever_takes_its_result(self):
        ex = ThreadPoolExecutor(2)
        try:
            with revisit.scope() as sub:
                ex.submit(revisit.fault).result()
            self.assertFalse(sub.complete, "its helper task read short")
            with revisit.scope() as quiet:
                ex.submit(lambda: None).result()
            self.assertTrue(quiet.complete)
            fut = ex.submit(revisit.fault)      # (submitted outside any build: a shared download)
            fut.result()
            with revisit.scope() as waiter:     # (another build waiting for the same download)
                fut.result()
            self.assertFalse(waiter.complete, "the shared task's failure reached the build that took its result")
            with revisit.scope() as bystander:
                done = threading.Event()
                in_thread(lambda: ex.submit(revisit.fault).add_done_callback(lambda f: done.set()))
                done.wait(5)                    # (a prefetch another thread asked for, nobody waits for)
            self.assertTrue(bystander.complete, "a task's fault with nobody taking its result")
        finally:
            ex.shutdown(wait=True)

    def test_exceptions_reach_takers_too(self):
        ex = ThreadPoolExecutor(1)
        try:
            def boom():
                revisit.fault()
                raise OSError("down")
            fut = ex.submit(boom)
            with revisit.scope() as b:
                self.assertIsInstance(fut.exception(), OSError)
            self.assertFalse(b.complete)
        finally:
            ex.shutdown(wait=True)

    def test_a_plain_pool_thread_is_no_scope(self):
        """A stdlib pool's thread carries nothing: its fault is the process's (conservative)."""
        with StdPool(1) as ex, revisit.scope() as b:
            ex.submit(revisit.fault).result()
        self.assertFalse(b.complete)

    def test_end_pops_its_own_scope(self):
        d = revisit.depth()
        a = revisit.begin()
        b = revisit.begin()
        revisit.end(a)
        revisit.fault()
        revisit.end(b)
        self.assertTrue(a.complete)
        self.assertFalse(b.complete)
        self.assertEqual(revisit.depth(), d)
        c = revisit.begin()                     # (a job that raised before it ended its scope: blockworker.build)
        revisit.unwind(d)
        self.assertEqual(revisit.depth(), d)
        self.assertNotIn(c, revisit._tl.stack)


class ExpiryTest(unittest.TestCase):
    """revisit.expires: a build read an answer that holds only for a time (the roofs' photo "nothing there", a miss
    with its TTL): kept only until then (Build.kept_until, store(until=), load: none after it); never forever."""

    def test_a_build_on_an_expiring_answer_is_kept_until_it_expires(self):
        import time
        with revisit.scope() as b:
            revisit.expires(time.time() + 600)
            revisit.expires(time.time() + 300)
        self.assertFalse(b.complete, "not kept for good")
        keep, until = b.kept_until()
        self.assertTrue(keep)
        self.assertAlmostEqual(until, time.time() + 300, delta=5)
        self.assertIn("expire", b.why_not())
        with revisit.scope() as b2:
            revisit.fault()
            revisit.expires(time.time() + 600)
        self.assertFalse(b2.kept_until()[0])

    def test_through_a_pool_task_and_without_a_scope(self):
        import time
        ex = ThreadPoolExecutor(2)
        try:
            with revisit.scope() as sub:
                ex.submit(revisit.expires, time.time() + 100).result()
            self.assertIsNotNone(sub.until, "its helper task read it")
        finally:
            ex.shutdown()
        with revisit.scope() as b:
            in_thread(lambda: revisit.expires(time.time() + 100))     # (no scope to carry the time: a fault)
        self.assertFalse(b.kept_until()[0])

    def test_an_item_kept_until_is_gone_after(self):
        import time
        from unittest import mock
        from earthd import Server
        with tempfile.TemporaryDirectory() as d:
            k = revisit.key("roadsg", "expiry-test")
            server = mock.Mock(cache_dir=d)
            server.geo_content_key.return_value = k
            self.assertFalse(revisit.store(d, "roadsg", k, {"a": b"x"}, {"n": 1}, until=time.time() - 1),
                             "expired already: not kept")
            deadline = time.time() + 60
            self.assertTrue(revisit.store(d, "roadsg", k, {"a": b"x"}, {"n": 1}, until=deadline))
            blobs, extra = revisit.load(d, "roadsg", k)
            self.assertEqual((blobs["a"], extra["n"]), (b"x", 1))
            self.assertEqual(Server.geo_prebuilt(server, 0, 0), k)
            later = deadline
            with mock.patch.object(revisit.time, "time", lambda: later):
                self.assertIsNone(Server.geo_prebuilt(server, 0, 0))
                self.assertIsNone(revisit.load(d, "roadsg", k), "past its time: built again")
            k2 = revisit.key("roadsg", "no-expiry")
            self.assertTrue(revisit.store(d, "roadsg", k2, {"a": b"y"}, {"n": 2}))
            with mock.patch.object(revisit.time, "time", lambda: later + 1e9):
                self.assertIsNotNone(revisit.load(d, "roadsg", k2))


class ShortPlansTest(unittest.TestCase):
    def test_plans_made_short_are_marked_for_other_processes(self):
        import plancache
        with tempfile.TemporaryDirectory() as d:
            pc = plancache.PlanCache(d, "w1s1")
            key = (14, 4705, 6245)
            self.assertTrue(pc.store(key, [], [], [], [], persist=False))
            self.assertTrue(pc.is_short(key), "made short: the readers are short too")
            self.assertTrue(pc.store(key, [], [], [], [], persist=True))
            self.assertFalse(pc.is_short(key))

    def test_reading_a_short_plan_spoils_the_reader_alone(self):
        import grading
        g = grading._Planner.__new__(grading._Planner)
        g.lock = threading.Lock()
        g.short, g.stage_short = {(14, 1, 2)}, {(14, 3, 4)}
        with revisit.scope() as b:
            g._short_read([(14, 9, 9)])
        self.assertTrue(b.complete)
        for k in ((14, 1, 2), (14, 3, 4)):
            with revisit.scope() as b:
                g._short_read([(14, 9, 9), k])
            self.assertFalse(b.complete)
        with revisit.scope() as b:
            in_thread(lambda: g._short_read([(14, 1, 2)]))      # (another thread's read: not this build's)
        self.assertTrue(b.complete)

    def test_a_road_only_set_made_on_a_short_stage_is_not_kept(self):
        # (tq390: the stage made short, then made again complete (or its cell planned whole): stage_short is cleared,
        # and a set kept from the short stage was read later as complete: a portal graded on it kept and shared)
        import numpy as np
        from unittest import mock
        import grading
        key = (14, 3, 4)
        g = grading._Planner.__new__(grading._Planner)
        g.lock = threading.Lock()
        g.cells, g.short, g.stage_short = {}, set(), {key}
        g._road_stages = {key: "stage"}

        class P:
            def __init__(self, x):
                self.xy = np.array([[x, 0.0]])
        made = {"plans": [("w1", P(1.0))]}

        def road_plans(k):
            g._stage_read(k)
            return made["plans"]
        g._cell_road_plans = road_plans
        with mock.patch.object(grading, "merge_plan_set", lambda plans: tuple(plans)):
            with revisit.scope() as b:
                short = g._plan_set([key], True)[0]
            self.assertFalse(b.complete)
            g.stage_short.discard(key)          # (its stage made again, complete)
            made["plans"] = [("w1", P(2.0))]
            with revisit.scope() as b:
                again = g._plan_set([key], True)[0]
            self.assertTrue(b.complete)
            self.assertIsNot(again[0], short[0], "the set of the short stage read later as complete")
            with revisit.scope() as b:          # (a set made complete: kept)
                self.assertIs(g._plan_set([key], True)[0][0], again[0])
            self.assertTrue(b.complete)

    def test_a_set_made_over_a_cell_read_as_nothing_is_not_kept(self):
        # (tq390, Codex r1: the cell's fetch failed a moment ago (RETRY_S: read as nothing), and another thread made its
        # stage before the set was put in: the set without its roads was kept)
        from unittest import mock
        import grading
        key = (14, 3, 4)
        g = grading._Planner.__new__(grading._Planner)
        g.lock = threading.Lock()
        g.cells, g.stages, g.short, g.stage_short, g._road_stages = {}, {}, set(), set(), {}
        g.failed = {key: grading.time.monotonic()}
        g.shared = None

        g._foreign = lambda k: None

        def merge(plans):
            g._road_stages[key] = "made by another thread"  # (after this read's look, before the set is put in)
            return tuple(plans)
        with mock.patch.object(grading, "merge_plan_set", merge):
            self.assertEqual(g._plan_set([key], True)[0], [])
        self.assertFalse(g.__dict__.get("_plan_sets"), "a set made over a cell read as nothing was kept")

    def test_a_cell_read_as_nothing_makes_the_reader_short(self):
        # (tq390, Codex r2: a tunnel's portals graded without the roads of a cell whose fetch failed a moment ago were
        # kept as complete)
        import grading
        key = (14, 3, 4)
        g = grading._Planner.__new__(grading._Planner)
        g.lock = threading.Lock()
        g.cells, g.stages, g.short, g.stage_short, g._road_stages = {}, {}, set(), set(), {}
        g.failed = {key: grading.time.monotonic()}
        g.shared = None
        g._foreign = lambda k: None
        with revisit.scope() as b:
            self.assertEqual(g._cell_road_plans(key), [])
        self.assertFalse(b.complete)

    def test_a_cell_planned_whole_drops_its_short_stage_in_one_hold(self):
        # (tq390, Codex r2: its stage's short mark cleared in one hold of the lock, the stage dropped in a later one: a
        # reader between them read the old short stage as complete)
        import grading
        key = (14, 3, 4)
        g = grading._Planner.__new__(grading._Planner)
        seen = []

        class Spy:
            def __init__(self):
                self.lk = threading.Lock()

            def __enter__(self):
                self.lk.acquire()

            def __exit__(self, *a):
                seen.append(key in g._road_stages and key not in g.stage_short)
                self.lk.release()
        g.lock = Spy()
        g.cells, g.stages, g.keeps, g.covers, g.opens, g.dgcells = {}, {}, {}, {}, {}, {}
        g.failed, g.short, g.stage_short, g._road_stages = {}, set(), {key}, {key: "stage"}
        g.key_locks, g.store, g.shared = {}, None, None
        g._dg_local = threading.local()
        g._cell_deck_patches = lambda k: []
        g._stack_entry = lambda k, dg: None
        g._make_cell = lambda k: ([], [], [], [], None)
        g._plan_cell(key)
        self.assertNotIn(key, g._road_stages)
        self.assertNotIn(key, g.stage_short)
        self.assertFalse(any(seen), "the short stage was left readable without its mark")


class LidarRuleMemoTest(unittest.TestCase):
    def test_a_cell_product_made_on_the_rule_stays_short(self):
        import roads
        from test_roads import features
        f = features([[(0, 0), (100, 0)]], ["residential"])

        def make():
            revisit.fault(lidar=True)
            return ["made"]
        with revisit.scope() as b:
            self.assertEqual(roads._cell_memo(f, "_x", make), ["made"])
        self.assertFalse(b.complete)
        with revisit.scope() as b:              # (the memo read again by a later build)
            self.assertEqual(roads._cell_memo(f, "_x", make), ["made"])
        self.assertFalse(b.complete, "a product made on the lidar rule read later")
        g = features([[(0, 0), (100, 0)]], ["residential"])
        with revisit.scope() as b:
            roads._cell_memo(g, "_x", lambda: ["clean"])
            roads._cell_memo(g, "_x", lambda: ["again"])
        self.assertTrue(b.complete)


class ShortCellMemoTest(unittest.TestCase):
    """A cell product made short on a layer already marked short is made once until the layer is decoded again, its
    fault handed to every reader (each rail node of a cell made the whole cell's tunnel specs anew while the OSM road
    tags could not be reached)."""

    def layer(self):
        from test_roads import features
        return features([[(0, 0), (100, 0)]], ["residential"])

    def read(self, f, made, fault=True):
        import roads

        def make():
            made.append(1)
            if fault:
                revisit.fault(here=True)
            return ["made"]
        with revisit.scope() as b:
            self.assertEqual(roads._cell_memo(f, "_x", make), ["made"])
        return b

    def test_made_once_and_every_reader_faulted(self):
        import roads
        f, made = self.layer(), []
        roads._mark(f.__dict__)
        for _ in range(3):
            self.assertFalse(self.read(f, made).complete, "a short product read as a whole one")
        self.assertEqual(len(made), 1)
        self.assertNotIn("_x", f.__dict__, "a short product kept as a clean one")
        self.assertTrue(self.read(self.layer(), made, fault=False).complete)    # (the layer decoded again)
        self.assertEqual(len(made), 2)

    def test_an_unmarked_layer_asks_again(self):
        import roads
        f, made = self.layer(), []
        self.assertFalse(self.read(f, made).complete)
        self.assertFalse(roads._marked(f.__dict__), "the memo itself marks no layer")
        self.assertTrue(self.read(f, made, fault=False).complete)
        self.assertEqual(len(made), 2)

    def specs(self, f, made, fault=True):
        """road_specs(f) in a build of its own, its makes counted in made, each short of an input where fault."""
        import roads
        real = roads._road_specs

        def make(*a, **k):
            made.append(1)
            if fault:
                revisit.fault(here=True)
            return real(*a, **k)
        with unittest.mock.patch.object(roads, "_road_specs", make), revisit.scope() as b:
            got = roads.road_specs(f)
        return got, b

    def test_road_specs_made_once_and_every_reader_faulted(self):
        # (each rail node's window asks the specs of every cell round it: railways._road_crossings)
        import roads
        f, made = self.layer(), []
        roads._mark(f.__dict__)
        whole, _b = self.specs(self.layer(), [], fault=False)
        for _ in range(3):
            got, b = self.specs(f, made)
            self.assertEqual(got, whole)
            self.assertFalse(b.complete, "short specs read as whole ones")
        self.assertEqual(len(made), 1)
        self.assertFalse(f.__dict__["_road_specs"], "short specs kept as clean ones")
        self.assertTrue(self.specs(self.layer(), made, fault=False)[1].complete)    # (the layer decoded again)
        self.assertEqual(len(made), 2)

    def test_road_specs_of_an_unmarked_layer_ask_again(self):
        f, made = self.layer(), []
        self.assertFalse(self.specs(f, made)[1].complete)
        self.assertTrue(self.specs(f, made, fault=False)[1].complete)
        self.assertEqual(len(made), 2)

    def test_tags_joined_later_drop_the_short_specs(self):
        import drivefeat
        import drivetags
        import mapcells
        import roadlanes
        import roads
        tags = SimpleNamespace(version=lambda: 1, way_values=lambda _k, ids, _la, _lo: [None] * len(ids))

        def join(f):
            with unittest.mock.patch.object(drivefeat, "UNPAVED", True):
                self.assertTrue(drivetags.join(tags, f, mapcells.CellKey(14, 0, 0)))
        for drop in (roadlanes.invalidate, join):
            f, made = self.layer(), []
            roads._mark(f.__dict__)
            self.specs(f, made)
            roads._short_put(f.__dict__, "_tunnel_specs", [None], "ordinary")
            roads._short_put(f.__dict__, "_lane_flow", [None], "ordinary")
            drop(f)
            self.assertIs(roads._short_get(f.__dict__, "_tunnel_specs"), roads._MISS)
            roads._mark(f.__dict__)
            self.specs(f, made)
            self.assertEqual(len(made), 2, "specs of before the join handed back")

    def test_a_fallback_copys_short_values_stay_off_the_original(self):
        # (a layer on the lidar rule has a short side and, by design, no mark: nothing would age the copy's value there)
        import roads
        import roadsys
        f = self.layer()
        roads._short_put(f.__dict__, "_lane_flow", ["rule"], "lidar-rule")

        def cell(_key):
            revisit.fault(lidar=True, here=True)
            return f
        with revisit.scope():
            copy = roadsys._road_layer(cell, "k", {})
            self.assertIsNot(copy, f)
            self.assertEqual(roads._short_get(copy.__dict__, "_lane_flow"), ["rule"])
            roads._mark(copy.__dict__)
            made = []
            self.specs(copy, made)
            self.specs(copy, made)
        self.assertEqual(len(made), 1)
        self.assertFalse(roads._marked(f.__dict__))
        self.assertTrue(self.specs(f, made, fault=False)[1].complete, "the original handed out its copy's short specs")
        self.assertEqual(len(made), 2)

    def test_a_fallback_copys_rows_and_widths_stay_off_the_original(self):
        # (the short side's two entries filled in place: a row the copy made short of a source reached the original,
        # which handed it out as short of its own lidar rule only)
        import numpy as np
        import roads
        import roadsys
        f = self.layer()
        st = f.__dict__
        roads._short_rows_entry(st, "lidar-rule").raw[7] = ["rule"]
        roads._short_put(st, "_structure_w", (np.zeros(1, np.uint8), np.full(1, np.nan)), "lidar-rule")
        for name in ("_level_layer", "_level_layer@twin"):
            roads._short_put(st, name, (object(),), "lidar-rule")

        def cell(_key):
            revisit.fault(lidar=True, here=True)
            return f
        with revisit.scope():
            copy = roadsys._road_layer(cell, "k", {})
            ct = copy.__dict__
            self.assertEqual(roads._short_rows_get(ct, "raw", [7]), {7: ["rule"]}, "the copy starts with the rows made")
            for part in ("raw", "rul", "lvl"):
                roads._rows_put(ct, None, part, [0], [["short"]], "ordinary")
                self.assertEqual(roads._short_rows_get(ct, part, [0]), {0: ["short"]})
                self.assertEqual(roads._short_rows_get(st, part, [0]), {}, part)
            sk, sw = roads._short_get(ct, "_structure_w")
            sw[0], sk[0] = 9.0, 2
            sk, sw = roads._short_get(st, "_structure_w")
            self.assertEqual(int(sk[0]), 0)
            self.assertTrue(np.isnan(sw[0]))
            for name in ("_level_layer", "_level_layer@twin"):
                self.assertIs(roads._short_get(ct, name), roads._MISS)
                self.assertIsNot(roads._short_get(st, name), roads._MISS)
        self.assertEqual(st["_faulty"]["rows"][1], "lidar-rule")
        self.assertTrue(roads._marked(ct))
        self.assertFalse(roads._marked(st))


if __name__ == "__main__":
    unittest.main()
