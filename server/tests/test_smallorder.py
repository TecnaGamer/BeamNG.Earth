"""tq435 slice A: the small tier's road processes (the compact layout, far geotiles and trees in the 2 road processes)
take their jobs by class (smallorder.py): the far geotiles after the road tiles, signs and the navigation graph (low
class, with an aging bound), a trees batch in a bounded 'soon' lane; a teleport drops the old place's queued far and
tree jobs. Every other layout and route keeps today's submits and order (T2), and the change stays outside
revisit.source_closure (T4: kept roads, trees, plans and far tiles keep their keys)."""
import concurrent.futures
import os
import re
import sys
import threading
import unittest
import unittest.mock
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "..")
sys.path.insert(0, SERVER)
import blockworker  # noqa: E402
import earthd  # noqa: E402
import pools  # noqa: E402
import revisit  # noqa: E402
import smallorder  # noqa: E402

N, L, F, S = smallorder.NORMAL, smallorder.LOW, smallorder.FAR, smallorder.SOON


def simulate(lanes, script, slots=2, until=None):
    """A fake scheduler of `slots` slots over lanes (smallorder.Lanes), on a fake clock: script = [(t submit, name,
    lane, seconds, tag)]. Returns {name: (start, how, n)} (n: the start's rank). Asserts work conservation at every event (no slot idle while a
    job waits) and the soon lane's bound (one soon job running at once while normal jobs wait)."""
    events = sorted(script, key=lambda e: e[0])
    running = []                # [(finish t, name, how)]
    starts = {}
    i, now = 0, 0.0
    while i < len(events) or running or not lanes.empty():
        nxt = [running[0][0]] if running else []
        if i < len(events):
            nxt.append(events[i][0])
        now = min(nxt)
        if until is not None and now > until:
            break
        while running and running[0][0] <= now:
            _t, _n, how = running.pop(0)
            lanes.done(how)
        while i < len(events) and events[i][0] <= now:
            t, name, lane, dur, tag = events[i]
            lanes.put((name, dur), lane, t, tag)
            i += 1
        while len(running) < slots:
            got = lanes.pick(now)
            if got is None:
                break
            (name, dur), how = got
            starts[name] = (now, how, len(starts))
            running.append((now + dur, name, how))
            running.sort()
            soon_now = sum(1 for r in running if r[2] == "soon")
            if lanes.queued(N):
                assert soon_now <= 1, f"two soon jobs while normal ones wait at {now}"
        if len(running) < slots:
            assert lanes.empty(), f"a slot idle while a job waits at {now}"
    return starts


class LanesTest(unittest.TestCase):
    """T1: the fake two-slot scheduler."""

    def test_far_geotiles_after_road_jobs(self):
        """Far geotiles queued first still start after every normal job queued with them (2 slots, no aging yet)."""
        script = [(0.0, f"far{k}", F, 0.5, None) for k in range(6)]
        script += [(0.1, f"road{k}", N, 6.5, None) for k in range(8)]
        st = simulate(smallorder.Lanes(), script)
        last_road = max(st[f"road{k}"][0] for k in range(8))
        first_far = min(st[f"far{k}"][0] for k in range(6))
        # (the first 2 far geotiles start at 0.0, before any road job is queued: work-conserving)
        self.assertEqual(sorted(st[f"far{k}"][0] for k in range(6))[:2], [0.0, 0.0])
        later = sorted(st[f"far{k}"][0] for k in range(6))[2:]
        self.assertGreaterEqual(min(later), last_road)
        self.assertLess(first_far, 1.0)

    def test_low_class_fifo_shared_with_prebuilds(self):
        script = [(0.0, "busy0", N, 10.0, None), (0.0, "busy1", N, 20.0, None),
                  (1.0, "pre", L, 1.0, None), (2.0, "far", F, 1.0, None), (3.0, "road", N, 1.0, None)]
        st = simulate(smallorder.Lanes(), script)
        self.assertLess(st["road"][0], st["pre"][0])
        self.assertLessEqual(st["pre"][0], st["far"][0])

    def test_trees_soon_lane_bounded(self):
        """With a backlog of road tiles a trees batch waits at most K normal starts, never two run at once while
        normal jobs wait, and the next batch waits K more normal starts."""
        K = smallorder.SOON_EVERY
        script = [(0.0, f"road{k:03d}", N, 6.5, None) for k in range(40)]
        script += [(0.5, f"tree{k}", S, 0.5, 1) for k in range(4)]
        st = simulate(smallorder.Lanes(), script)
        order = sorted(st, key=lambda n: st[n][2])
        trees = [order.index(f"tree{k}") for k in range(4)]
        self.assertLessEqual(trees[0], 2 + K, order[:8])     # (2 roads started at 0.0, then at most K more)
        for a, b in zip(trees, trees[1:]):
            between = [n for n in order[a + 1:b] if n.startswith("road")]
            self.assertGreaterEqual(len(between), K, "one jump per K normal starts")
            self.assertLessEqual(len(between), K + 2)
        self.assertTrue(all(st[f"tree{k}"][1] == "soon" for k in range(4)))
        self.assertLess(st["tree3"][0], 60.0, "trees done in the road phase, not after it")

    def test_soon_jumps_at_once_when_no_road_queued(self):
        script = [(0.0, "road0", N, 5.0, None), (0.0, "far0", F, 6.0, None), (0.0, "far1", F, 5.0, None),
                  (1.0, "tree", S, 0.5, 1)]
        st = simulate(smallorder.Lanes(), script)
        self.assertEqual(st["tree"][0], 5.0, "the first slot released goes to the trees batch, before far1")
        self.assertGreater(st["far1"][0], st["tree"][0])

    def test_soon_falls_through_and_is_work_conserving(self):
        """Only soon jobs: both slots take them (no slot idle while a soon job waits)."""
        script = [(0.0, f"tree{k}", S, 1.0, 1) for k in range(4)]
        st = simulate(smallorder.Lanes(), script)
        self.assertEqual([st[f"tree{k}"][0] for k in range(4)], [0.0, 0.0, 1.0, 1.0])

    def test_low_jobs_drain_beside_the_soon_lane(self):
        """Normal queue empty, trees and low jobs waiting: one slot takes the trees, the other the low jobs."""
        script = [(0.0, f"tree{k}", S, 1.0, 1) for k in range(4)]
        script += [(0.0, f"far{k}", F, 1.0, None) for k in range(4)]
        st = simulate(smallorder.Lanes(), script)
        self.assertEqual(st["far0"][0], 0.0)
        self.assertEqual(st["far1"][0], 1.0)
        self.assertLess(st["far3"][0], st["tree3"][0] + 1.0)

    def test_forest_case_long_tree_batch(self):
        """A 22 s trees batch (forest tiles) holds one slot; road tiles keep the other; no second batch jumps meanwhile."""
        script = [(0.0, f"road{k:02d}", N, 2.0, None) for k in range(20)]
        script += [(0.1, "treeA", S, 22.0, 1), (0.2, "treeB", S, 22.0, 1)]
        st = simulate(smallorder.Lanes(), script)
        a, b = st["treeA"][0], st["treeB"][0]
        self.assertGreaterEqual(b, a + 22.0, "one soon batch at a time while roads wait")
        roads_during = [n for n in st if n.startswith("road") and a <= st[n][0] < a + 22.0]
        self.assertGreaterEqual(len(roads_during), 10, "the other slot kept taking road tiles")

    def test_aging_bound_under_constant_normal_stream(self):
        """A constant stream of normal jobs: a low job still starts by AGE_S (+ one slot's job), the next one after
        AGE_EVERY more normal starts, one aged job at a time."""
        X, E = smallorder.AGE_S, smallorder.AGE_EVERY
        script = [(0.0, f"far{k}", F, 0.5, None) for k in range(3)]
        script += [(0.0, f"busy{k}", N, 10.0, None) for k in range(2)]
        script += [(0.01 * k, f"road{k:04d}", N, 1.0, None) for k in range(2000)]
        st = simulate(smallorder.Lanes(), script, until=X + 200)
        self.assertIn("far0", st, "starved")
        self.assertLessEqual(st["far0"][0], X + 1.0)
        self.assertEqual(st["far0"][1], "aged")
        order = sorted(st, key=lambda n: st[n][2])
        i0, i1 = order.index("far0"), order.index("far1")
        roads = [n for n in order[i0 + 1:i1] if n.startswith("road")]
        self.assertGreaterEqual(len(roads), E)
        self.assertLessEqual(len(roads), E + 2)
        self.assertIn("far2", st)

    def test_no_aging_before_age_s(self):
        X = smallorder.AGE_S
        script = [(0.0, "far", F, 0.5, None)]
        script += [(0.0, f"road{k:04d}", N, 1.0, None) for k in range(int(4 * X))]
        st = simulate(smallorder.Lanes(), script)
        self.assertGreaterEqual(st["far"][0], X - 1.0)

    def test_teleport_drops_first_place_far_and_trees(self):
        """A second teleport: the first place's queued far geotiles and its trees batches leave the queue (their
        waiters released), prebuilds and normal jobs stay, another anchor's trees stay."""
        lanes = smallorder.Lanes()
        lanes.put("farA", F, 0.0)
        lanes.put("pre", L, 0.0)
        lanes.put("treeA", S, 0.0, 1)
        lanes.put("treeB", S, 0.0, 2)
        lanes.put("roadA", N, 0.0)
        gone = lanes.drop([1])
        self.assertEqual(sorted(gone), ["farA", "treeA"])
        lanes.put("roadB", N, 1.0)
        lanes.put("farB", F, 1.0)
        got = []
        while not lanes.empty():
            item, how = lanes.pick(2.0)
            got.append(item)
            lanes.done(how)
        self.assertNotIn("farA", got)
        self.assertLess(got.index("farB"), len(got))
        self.assertEqual(set(got), {"pre", "treeB", "roadA", "roadB", "farB"})
        self.assertLess(got.index("roadB"), got.index("farB"))

    def test_dead_entries_skipped_without_counting(self):
        lanes = smallorder.Lanes()
        lanes.put("dead", S, 0.0, 1)
        lanes.put("tree", S, 0.0, 1)
        item, how = lanes.pick(0.0, alive=lambda it: it != "dead")
        self.assertEqual((item, how), ("tree", "soon"))
        self.assertTrue(lanes.empty())


class FakeSlot:
    """pools.RespawningPool's part a SlotPool slot uses: submit runs the job on a thread, its future returned."""

    def __init__(self, *a, **k):
        self.cpu = SimpleNamespace(every=1.0)
        self.respawns = self.rotations = 0

    def submit(self, fn, *args, **kwargs):
        f = concurrent.futures.Future()

        def run():
            try:
                f.set_result(fn(*args, **kwargs))
            except BaseException as e:
                f.set_exception(e)
        threading.Thread(target=run, daemon=True).start()
        return f

    def shutdown(self, wait=True, cancel_futures=False):
        pass


class ClassedPoolTest(unittest.TestCase):
    """ClassedSlotPool (fake slot processes): the classes in its real loops, results and exceptions to the futures,
    a teleport's drop cancels the queued jobs (their waiters released), shutdown drains."""

    def make(self, n=1):
        with unittest.mock.patch.object(pools, "RespawningPool", FakeSlot):
            p = smallorder.ClassedSlotPool(None, "test", n)
        self.addCleanup(p.shutdown, wait=True, cancel_futures=True)
        return p

    def test_order_and_results(self):
        p = self.make(1)
        gate = threading.Event()
        got = []
        first = p.submit(gate.wait, 30)
        while not first.running():
            threading.Event().wait(0.01)
        far = p.submit_far(lambda: got.append("far") or "far")
        tree = p.submit_soon_lazy(lambda x: got.append("tree") or x, lambda: ((7,), {}), tag=1)
        pre = p.submit_low_lazy(lambda: got.append("pre") or "pre", lambda: ((), {}))
        road = p.submit(lambda: got.append("road") or "road")
        bad = p.submit(divmod, 1, 0)
        gate.set()
        self.assertEqual([f.result(timeout=30) for f in (first, road, tree, far, pre)], [True, "road", 7, "far", "pre"])
        with self.assertRaises(ZeroDivisionError):
            bad.result(timeout=30)
        self.assertEqual(got, ["tree", "road", "far", "pre"])
        self.assertEqual(p.inflight, 0)

    def test_place_left_cancels_queued(self):
        p = self.make(1)
        gate = threading.Event()
        first = p.submit(gate.wait, 30)
        while not first.running():
            threading.Event().wait(0.01)
        far = p.submit_far(abs, -1)
        tree_old = p.submit_soon_lazy(abs, lambda: ((-2,), {}), tag=5)
        tree_other = p.submit_soon_lazy(abs, lambda: ((-3,), {}), tag=6)
        pre = p.submit_low(abs, -4)
        self.assertEqual(p.place_left([5]), 2)
        self.assertTrue(far.cancelled() and tree_old.cancelled())
        gate.set()
        self.assertEqual((tree_other.result(timeout=30), pre.result(timeout=30)), (3, 4))
        self.assertEqual(p.inflight, 0)

    def test_shutdown_cancel_futures_drains_every_lane(self):
        p = self.make(1)
        gate = threading.Event()
        first = p.submit(gate.wait, 30)
        while not first.running():
            threading.Event().wait(0.01)
        q = [p.submit_far(abs, -1), p.submit_soon_lazy(abs, lambda: ((-2,), {}), tag=1), p.submit_low(abs, -3),
             p.submit(abs, -4)]
        gate.set()
        p.shutdown(wait=True, cancel_futures=True)
        self.assertTrue(all(f.cancelled() or f.done() for f in q))
        with self.assertRaises(RuntimeError):
            p.submit(abs, 1)


class FarStub:
    """A pool's submits recorded (the call each one made), the job not run: a done future of None."""

    def __init__(self, names):
        self.calls = []
        for n in names:
            setattr(self, n, self._rec(n))

    def _rec(self, name):
        def call(fn, *args, **kwargs):
            self.calls.append((name, fn, args, kwargs))
            f = concurrent.futures.Future()
            f.set_result(None)
            return f
        return call


def far_server(pool):
    return SimpleNamespace(far_bld_pool=pool, mapdata=object(), out_dir="/o", vfs_dir="/v",
                           geo_rules=lambda gx, gy, z: (True, False, 0, "lamps", "xx", 13))


class CallSitesTest(unittest.TestCase):
    """T2: the default layout and every non-classed route make the same submits as before; the classed pool gets the
    same function and arguments in its own lanes."""

    def test_far_geo_default_route_unchanged(self):
        for names in (("submit", "submit_low", "submit_low_lazy"), ("submit",)):     # (SlotPool / RespawningPool)
            pool = FarStub(names)
            earthd.Server.build_far_geo(far_server(pool), "bldfar", 3, 4)
            self.assertEqual(pool.calls, [("submit", blockworker.far_geo, ("bldfar", 3, 4, 13, "/o", "/v", "lamps"),
                                           {})])

    def test_far_geo_classed_route_same_args(self):
        pool = FarStub(("submit", "submit_low", "submit_low_lazy", "submit_far", "submit_soon_lazy"))
        earthd.Server.build_far_geo(far_server(pool), "bldsky", 3, 4)
        self.assertEqual(pool.calls, [("submit_far", blockworker.far_geo, ("bldsky", 3, 4, 13, "/o", "/v", "lamps"),
                                       {})])

    def test_far_geo_dropped_returns_none(self):
        """A teleport dropped the job (cancelled): the tracker's thread gets None (asked again on a later pose), its
        cap freed."""
        pool = FarStub(("submit", "submit_far"))

        def cancelled(fn, *a, **k):
            f = concurrent.futures.Future()
            f.cancel()
            return f
        pool.submit_far = cancelled
        s = far_server(pool)
        self.assertIsNone(earthd.Server.build_far_geo(s, "bldfar", 3, 4))
        self.assertNotIn(("bldfar", 3, 4), s.__dict__.get("_far_geo_done", {}))

    def veg(self, pool):
        s = SimpleNamespace(road_pool=pool, _veg_jobs={}, _veg_job_lock=threading.Lock(), out_dir="/o", vfs_dir="/v")
        return earthd.Server._veg_geo_job(s, SimpleNamespace(id=3, lat=1.0, lon=2.0), 15, 5, 6, False)

    def test_trees_default_route_unchanged(self):
        calls = []
        plain = SimpleNamespace(submit=None, submit_low=None,
                                submit_low_lazy=lambda fn, mk: calls.append(("submit_low_lazy", fn, mk))
                                or concurrent.futures.Future())
        self.veg(plain)
        self.assertEqual(calls[0][:2], ("submit_low_lazy", blockworker.veg_geo_many))
        # (made at handover, outside the batch's lock)
        self.assertEqual(calls[0][2](), ((3, 1.0, 2.0, 15, [(5, 6)], "/o", "/v", False), {}))

    def test_trees_classed_route_same_args(self):
        calls = []
        classed = SimpleNamespace(
            submit=None, submit_low=None, submit_low_lazy=None,
            submit_soon_lazy=lambda fn, mk, tag=None: calls.append(("soon", fn, tag)) or (
                calls.append(mk) or concurrent.futures.Future()))
        self.veg(classed)
        self.assertEqual(calls[0], ("soon", blockworker.veg_geo_many, 3))
        # (made at handover: the tile joined after the submit)
        self.assertEqual(calls[1](), ((3, 1.0, 2.0, 15, [(5, 6)], "/o", "/v", False), {}))

    def test_activation_table(self):
        """Bound once at startup: the small tier's compact layout on the local SlotPool route only."""
        w = smallorder.wanted
        self.assertTrue(w("small", True, False, True))
        self.assertFalse(w("small", False, False, True), "BNGE_SMALL_COMPACT=off: the small layout")
        self.assertFalse(w("small", True, True, True), "BNE_V2_HOST: the Rust scheduler's classes")
        self.assertFalse(w("small", True, False, False), "BNGE_ROAD_SLOTS=off: RespawningPool")
        for tier in (None, "default", "high", "lean", "emergency"):
            self.assertFalse(w(tier, True, False, True), tier)
            self.assertFalse(w(tier, False, False, True), tier)

    def test_v2_pool_routes(self):
        made = []
        with unittest.mock.patch.object(pools, "SlotPool", lambda *a, **k: made.append(("slot", a[0])) or "S"), \
                unittest.mock.patch.object(pools, "RespawningPool", lambda *a, **k: made.append(("resp",)) or "R"), \
                unittest.mock.patch.object(smallorder, "ClassedSlotPool",
                                           lambda *a, **k: made.append(("classed", a[0])) or "C"), \
                unittest.mock.patch.object(earthd.v2host, "ON", False):
            self.assertEqual(earthd.v2_pool("road tile", 2, 1, slots=True), "S")
            self.assertEqual(earthd.v2_pool("road tile", 2, 1, slots=False), "R")
            self.assertEqual(earthd.v2_pool("road tile", 2, 1, slots=True, classed=True), "C")
            self.assertEqual(earthd.v2_pool("road tile", 2, 1, slots=False, classed=True), "R")
        self.assertEqual(made, [("slot", None), ("resp",), ("classed", None), ("resp",)])

    def test_abandon_old_drops_the_old_place(self):
        left = []
        pool = SimpleNamespace(place_left=lambda aids: left.append(list(aids)) or 0)
        s = SimpleNamespace(connections=[], warm_cv=threading.Condition(), warm_want=[1], road_pool=pool)
        conn = SimpleNamespace(s=s)
        with unittest.mock.patch.object(earthd.Server, "set_abandoned", lambda *a, **k: True):
            earthd.Connection.abandon_old(conn, 4)
        self.assertEqual(left, [[4]])
        # (a plain pool: nothing called)
        s.road_pool = SimpleNamespace()
        with unittest.mock.patch.object(earthd.Server, "set_abandoned", lambda *a, **k: True):
            earthd.Connection.abandon_old(conn, 5)


class ClosureTest(unittest.TestCase):
    """T4: the files this change touches are outside revisit.source_closure (its code key, the kept roads, trees,
    plans and far tiles, unchanged), no closure module imports smallorder, and it reads no environment (no new key)."""
    CHANGED = ("earthd.py", "smallorder.py")

    def test_outside_the_closure(self):
        closure = revisit.source_closure(SERVER)
        self.assertIn("pools.py", closure, "pools.py is keyed: the lanes live outside it")
        self.assertEqual(set(self.CHANGED) & set(closure), set())
        for name in closure:
            with open(os.path.join(SERVER, name), encoding="utf-8") as f:
                self.assertNotRegex(f.read(), r"\bsmallorder\b", name)

    def test_no_environment_read(self):
        with open(os.path.join(SERVER, "smallorder.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIsNone(re.search(r"\benviron\b|getenv|import os\b", src))


if __name__ == "__main__":
    unittest.main()
