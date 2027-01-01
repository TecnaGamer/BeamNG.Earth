"""firstground.py: while a teleport's graded first block is awaited the near jobs (road / tree geotiles) and the far
tiles start only into the slots the critical path leaves, near before far; released by the ground, a failure and the
time limits; nothing waits without such a block (a cached place's ends at once). A fake clock and fake workers."""
import os
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import firstground as fg  # noqa: E402

N, F, C = fg.NEAR, fg.FAR, fg.COARSE
ZERO = {N: 0, F: 0, C: 0}


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def gate(threads=4, idle=None):
    c = Clock()
    box = {"idle": idle}
    g = fg.Gate(clock=c, threads=lambda: threads, idle=lambda: box["idle"])
    return g, c, box


class Workers:
    """Fake workers: queued jobs (kind, aid) start in the queue's order whenever the gate lets them."""

    def __init__(self, g):
        self.g, self.queue, self.run, self.order = g, [], [], []

    def add(self, *jobs):
        self.queue += jobs

    def pump(self):
        self.g.waiting[N] = sum(1 for k, _ in self.queue if k == N)     # (as Gate.turn counts its sleepers)
        for j in list(self.queue):
            if self.g.try_enter(*j):
                self.queue.remove(j)
                self.run.append(j)
                self.order.append(j)
                self.g.waiting[N] = sum(1 for k, _ in self.queue if k == N)
        return len(self.run)

    def finish(self, j):
        self.run.remove(j)
        self.g.leave(j[0])


@patch.object(fg, "ON", True)
class OrderTest(unittest.TestCase):
    def test_nothing_held_without_a_first_block(self):
        g, c, _ = gate()
        w = Workers(g)
        w.add(*[(F, 1)] * 20, *[(N, 1)] * 20)
        self.assertEqual(w.pump(), 40, "driving, revisits, follow blocks: no hold was begun, every job starts")

    def test_critical_first_then_near_then_far(self):
        g, c, _ = gate(threads=4)
        g.begin(1)
        w = Workers(g)
        w.add((F, 1), (F, 1), (N, 1), (N, 1), (F, None))
        self.assertEqual(w.pump(), 1, "4 threads: 3 for the critical path, one slot for the rest")
        self.assertEqual(w.order, [(N, 1)], "the near job takes it though the far ones were queued first")
        w.finish((N, 1))
        w.pump()
        self.assertEqual(w.order, [(N, 1), (N, 1)])
        c.t += 30
        self.assertEqual(w.pump(), 1)
        self.assertNotIn(F, [k for k, _ in w.order], "no far tile while a near job waits for the ground")
        g.ground(1, now=c.t)                    # the graded block is out
        w.add(*[(N, 1)] * 5)
        w.pump()
        self.assertEqual(len([j for j in w.run if j[0] == N]), 6, "near jobs start freely after the ground")
        self.assertEqual(len([j for j in w.run if j[0] == F]), 1, "far tiles: the one slot the near jobs leave")
        for _ in range(6):
            w.finish((N, 1))
        w.pump()
        self.assertEqual(len(w.queue), 0, "the near jobs done: 3 far slots, every far tile runs")

    def test_no_idle_thread(self):
        g, c, box = gate(threads=4)
        g.begin(1)
        w = Workers(g)
        w.add(*[(N, 1)] * 6)
        self.assertEqual(w.pump(), 1)
        box["idle"] = 2.0                       # the plans wait for their helpers: two threads measured idle
        c.t += fg.SAMPLE_S
        self.assertEqual(w.pump(), 3, "one more job for each idle thread")
        box["idle"] = 0.0                       # full again: the extra slots go back one per reading as jobs end
        c.t += fg.SAMPLE_S
        w.finish((N, 1))
        self.assertEqual(w.pump(), 2)
        c.t += fg.SAMPLE_S
        w.finish((N, 1))
        self.assertEqual(w.pump(), 1, "never under the one fixed slot")
        c.t += fg.SAMPLE_S
        w.finish((N, 1))
        self.assertEqual(w.pump(), 1)

    def test_more_threads_more_slots(self):
        g, c, _ = gate(threads=16)              # (a big machine, or the loading boost widened the server's CPUs)
        g.begin(1)
        w = Workers(g)
        w.add(*[(F, 1)] * 20)
        self.assertEqual(w.pump(), 13)

    def test_release_on_failure(self):
        g, c, _ = gate()
        g.begin(1)
        w = Workers(g)
        w.add(*[(F, 1)] * 5, *[(N, 1)] * 5)
        w.pump()
        g.drop(1)                               # failed, or a teleport left it
        self.assertEqual(w.pump(), 10)
        self.assertFalse(g.pending())

    def test_time_limits(self):
        g, c, _ = gate()
        g.begin(1)
        w = Workers(g)
        w.add(*[(N, 1)] * 4, *[(F, 1)] * 8)
        self.assertEqual(w.pump(), 1)
        c.t += fg.GROUND_MAX_S - 0.1
        self.assertEqual(w.pump(), 1, "still held just before the limit")
        c.t += 0.1                              # the ground never came
        w.pump()
        self.assertEqual(len([j for j in w.run if j[0] == N]), 4, "near jobs free at GROUND_MAX_S")
        self.assertEqual(len([j for j in w.run if j[0] == F]), 1, "far tiles behind them still")
        c.t += fg.FAR_AFTER_S
        self.assertEqual(w.pump(), 12, "every far tile started GROUND_MAX_S + FAR_AFTER_S after the request")
        self.assertEqual(g.holds, {}, "the hold is gone")

    def test_far_limit_after_the_ground(self):
        g, c, _ = gate()
        g.begin(1)
        c.t += 20
        g.ground(1, now=c.t)
        w = Workers(g)
        w.add(*[(N, 1)] * 8, *[(F, 1)] * 8)
        w.pump()
        self.assertEqual(len([j for j in w.run if j[0] == F]), 1)
        c.t += fg.FAR_AFTER_S
        self.assertEqual(w.pump(), 16)

    def test_cached_place_unaffected(self):
        g, c, _ = gate()
        g.begin(1)
        c.t += 0.2
        g.ground(1, now=c.t)                    # the graded block came from the disk
        w = Workers(g)
        w.add(*[(F, 1)] * 6, *[(N, 1)] * 2)
        w.pump()
        self.assertEqual(len([j for j in w.run if j[0] == N]), 2)
        for i in range(6):                      # (cheap jobs: each ends at once, the next starts at once)
            far = [j for j in w.run if j[0] == F]
            self.assertTrue(far, "a far tile always runs")
            w.finish(far[0])
            w.pump()
        self.assertEqual([j for j in w.queue if j[0] == F], [])

    def test_other_players_not_held(self):
        g, c, _ = gate()
        g.begin(2, solo=False)                  # a second player teleports
        w = Workers(g)
        w.add(*[(N, 1)] * 5, *[(F, 1)] * 5, *[(F, None)] * 3, (N, 2), (N, 2), (F, 2))
        w.pump()
        self.assertEqual([j for j in w.queue if j[1] != 2], [], "the driving player's jobs and the global tiles start")
        self.assertEqual(len([j for j in w.queue if j[1] == 2]), 3, "anchor 2's own wait (the slots are taken)")

    def test_a_player_joining_in_the_middle_of_a_hold(self):
        """(review P3) solo is asked at every look: the second player's jobs, and the far tiles, are free at once."""
        g, c, _ = gate()
        players = [1]
        g.begin(1, solo=lambda: len(players) <= 1)
        g.running[N] = 1                            # the one near slot taken
        self.assertFalse(g.try_enter(N, 2))
        self.assertFalse(g.try_enter(F))
        players.append(2)
        self.assertTrue(g.try_enter(N, 2), "another player's job is not held")
        self.assertTrue(g.try_enter(F), "nor a global far tile")
        self.assertFalse(g.try_enter(N, 1), "the teleporting player's own still are")
        self.assertTrue(g.pending(1))
        self.assertFalse(g.pending(2))
        players.pop()
        self.assertFalse(g.try_enter(N, 2), "alone again: held again")

    def test_a_job_nobody_waits_for_is_not_run(self):
        """(review P2) alive() False at the job's start or at a look while it waits: Left, no slot, no thread kept."""
        g = fg.Gate(threads=lambda: 4, idle=lambda: None)
        g.begin(1)
        with self.assertRaises(fg.Left):
            with g.turn(C, None, lambda: False):
                self.fail("run")
        self.assertEqual(g.running, ZERO)
        alive, out = [True], []

        def job():
            try:
                with g.turn(C, None, lambda: alive[0]):
                    out.append("run")
            except fg.Left:
                out.append("left")
        g.running[C], g.waiting[N] = 1, 1           # the cover's slot busy, a near job waiting
        t = threading.Thread(target=job)
        t.start()
        time.sleep(0.1)
        self.assertEqual((out, g.waiting[C]), ([], 1))
        alive[0] = False
        t.join(5)
        self.assertEqual((out, g.waiting[C], g.running[C]), (["left"], 0, 1))

    def test_warm_keys(self):
        g, c, _ = gate()
        keys = [(15, 1, 1), (15, 1, 2), (15, 2, 2)]
        self.assertIs(g.warm_keys(1, keys), keys)
        g.begin(1, cells=[(15, 1, 2), (15, 9, 9)])
        self.assertEqual(g.warm_keys(1, keys), [(15, 1, 2)])
        self.assertIs(g.warm_keys(7, keys), keys, "another anchor's cells as they are")
        g.ground(1, now=c.t)
        self.assertIs(g.warm_keys(1, keys), keys)

    def test_road_lookahead_never_waits_for_job_admission(self):
        g, c, _ = gate()
        keys = [(15, 1, 1), (15, 1, 2)]
        g.begin(1, cells=keys[:1])
        result = []
        with g.cv:
            t = threading.Thread(target=lambda: result.append(g.warm_keys(1, keys)))
            t.start()
            t.join(2)
            blocked = t.is_alive()
        t.join(2)
        self.assertFalse(blocked)
        self.assertEqual(result, [keys[:1]])
        self.assertIs(g.warm_keys(1, keys, now=c.t + fg.GROUND_MAX_S), keys)
        g.drop(1)
        self.assertIs(g.warm_keys(1, keys), keys)

    def test_coarse_cover_keeps_a_slot(self):
        g, c, _ = gate(threads=4)
        g.begin(1)
        w = Workers(g)
        w.add(*[(N, 1)] * 3, *[(C, None)] * 3, (F, None))
        w.pump()
        self.assertEqual(sorted(k for k, _ in w.run), [C, N], "one cover tile builds though near jobs wait")
        w.finish((C, None))
        w.pump()
        self.assertEqual(sorted(k for k, _ in w.run), [C, N], "the next one follows; no plain far tile")
        c.t += 20
        g.ground(1, now=c.t)
        w.pump()
        self.assertEqual(len([j for j in w.run if j[0] == N]), 3)
        self.assertEqual(len([j for j in w.run if j[0] == C]), 1, "after the ground too: its slot, the far one's taken")
        self.assertEqual(len([j for j in w.run if j[0] == F]), 0, "(the far slot went to the cover tile running)")
        c.t += fg.FAR_AFTER_S
        w.pump()
        self.assertEqual(w.queue, [])

    def test_coarse_cover_as_before_on_many_threads(self):
        g, c, _ = gate(threads=16)
        g.begin(1)
        w = Workers(g)
        w.add((N, 1), *[(C, None)] * 20)
        w.pump()
        self.assertIn((N, 1), w.run)
        self.assertEqual(len([j for j in w.run if j[0] == C]), 12, "no near job waits: the cover takes the far slots")

    def test_jobs_before_the_hold_take_no_near_slot(self):
        g, c, _ = gate(threads=4)
        w = Workers(g)
        w.add(*[(C, None)] * 6, *[(F, 1)] * 3)
        self.assertEqual(w.pump(), 9, "no hold yet: all start")
        g.begin(1)
        w.add((N, 1), (N, 1), (C, None))
        w.pump()
        self.assertEqual(w.queue, [(N, 1), (C, None)], "the near job has its slot at once; the rest waits")

    def test_drop_after_the_ground_keeps_the_far_order(self):
        g, c, _ = gate()
        g.begin(1)
        g.ground(1, now=c.t)
        g.drop(1)                               # (the graded block's task ended: after its ground)
        self.assertIn(1, g.holds)
        c.t += fg.FAR_AFTER_S
        self.assertFalse(g.pending())
        self.assertTrue(g.try_enter(F, 1))
        self.assertEqual(g.holds, {})

    def test_turn_waits_and_ends(self):
        g = fg.Gate(threads=lambda: 4, idle=lambda: None)
        g.begin(1)
        got = []

        def job(kind):
            with g.turn(kind, 1):
                got.append(kind)
                time.sleep(0.05)
        with g.turn(N, 1):                      # the one slot taken
            ts = [threading.Thread(target=job, args=(k,)) for k in (F, N)]
            ts[0].start()
            time.sleep(0.1)
            ts[1].start()
            time.sleep(0.1)
            self.assertEqual(got, [])
        for t in ts:
            t.join(5)
        self.assertEqual(got, [N, F], "the near job first though the far one waited longer")
        self.assertGreater(g.held_s, 0.1)
        self.assertEqual(g.running, ZERO)


class IdleTest(unittest.TestCase):
    def meter(self):
        c = Clock()
        box = {"got": (10.0, frozenset((12, 13, 14, 15)))}
        return fg.IdleMeter(clock=c, read=lambda: box["got"]), c, box

    def test_idle_threads_of_its_own_cpus(self):
        m, c, box = self.meter()
        self.assertIsNone(m(), "the first reading")
        c.t += 0.5
        box["got"] = (11.0, box["got"][1])
        self.assertAlmostEqual(m(), 2.0)

    def test_repinned_between_two_readings(self):
        m, c, box = self.meter()
        m()
        c.t += 0.5
        box["got"] = (40.0, frozenset(range(6, 16)))        # the loading boost: 10 CPUs' idle time now
        self.assertIsNone(m(), "sums of different CPUs: no reading, not 60 idle threads")
        c.t += 0.5
        box["got"] = (40.5, frozenset(range(6, 16)))
        self.assertAlmostEqual(m(), 1.0, msg="the next one is of the new CPUs alone")

    def test_unreadable(self):
        c = Clock()

        def read():
            raise OSError("no /proc")
        m = fg.IdleMeter(clock=c, read=read)
        m()
        c.t += 1
        self.assertIsNone(m())

    @patch.object(fg, "ON", True)
    def test_windows_has_no_reading(self):
        with patch.object(fg.sys, "platform", "win32"):
            self.assertIsNone(fg.read_idle(), "GetSystemTimes is the machine's: the game's idle cores are not ours")
            c = Clock()
            g = fg.Gate(clock=c, threads=lambda: 4)
            g.begin(1)
            w = Workers(g)
            w.add(*[(N, 1)] * 4)
            for _ in range(6):
                c.t += fg.SAMPLE_S
                w.pump()
            self.assertEqual((len(w.run), g.bonus), (1, 0), "the fixed slot alone")


class KeysTest(unittest.TestCase):
    def test_switch_moves_no_key(self):
        import revisit
        name = "BNE_FIRST_GROUND"
        self.assertIn(name, revisit.NOT_SWITCHES)
        self.assertFalse(revisit.keyed_env(name))
        env = {k: v for k, v in os.environ.items() if k != name}

        def keys(v):
            with patch.dict(os.environ, env if v is None else dict(env, **{name: v}), clear=True):
                revisit._switches.clear()
                try:
                    return revisit.switches_key(), revisit.plans_switches_key()
                finally:
                    revisit._switches.clear()
        unset = keys(None)
        for v in ("on", "off", "1", "0", ""):
            self.assertEqual(keys(v), unset, v)


class SwitchTest(unittest.TestCase):
    def test_on_by_default(self):
        for v, on in ((None, True), ("on", True), ("off", False), ("0", False), (" OFF ", False), ("no", False)):
            self.assertEqual(fg.switch({} if v is None else {"BNE_FIRST_GROUND": v}), on, v)
        self.assertEqual(fg.ON, fg.switch())

    @patch.object(fg, "ON", False)
    def test_off_is_inert(self):
        g, c, _ = gate()
        g.begin(1)
        self.assertEqual(g.holds, {})
        calls = []
        f = fg.held(F)(lambda *a: calls.append(a) or 7)
        self.assertEqual(f(1, 2), 7)
        self.assertEqual(g.running, ZERO)

    @patch.object(fg, "ON", True)
    def test_decorator_counts_and_passes_the_anchor(self):
        seen = []
        with patch.object(fg, "GATE", fg.Gate(threads=lambda: 4, idle=lambda: None)):
            f = fg.held(N, lambda s, aid: aid)(lambda s, aid: seen.append(dict(fg.GATE.running)) or aid)
            self.assertEqual(f(None, 5), 5)
            self.assertEqual(seen, [{N: 1, F: 0, C: 0}])
            self.assertEqual(fg.GATE.running, ZERO)


@patch.object(fg, "ON", True)
class HooksTest(unittest.TestCase):
    """earthd's hooks: the graded first block's end releases its hold; the three job kinds are the gated ones."""

    def refine(self, terrain):
        import asyncio
        import types
        import earthd
        g = fg.Gate(threads=lambda: 4, idle=lambda: None)
        sent = []
        s = types.SimpleNamespace(terrain=terrain, hm_sent=[])
        conn = types.SimpleNamespace(s=s, refining=set(), send=sent.append, terrain_msg=lambda key, info: {},
                                     retire_provisional=lambda *a: None)
        anchor = types.SimpleNamespace(id=3)
        with patch.object(fg, "GATE", g), patch.object(earthd.firstgroundmod, "GATE", g):
            g.begin(3)
            self.assertTrue(g.pending(3))
            asyncio.run(earthd.Connection.refine_first(conn, anchor, 0.0, 0.0, {}, 0.0))
        return g, sent

    def test_ground_out(self):
        async def terrain(anchor, cx, cy):
            return {"ter": "a.ter"}
        g, sent = self.refine(terrain)
        self.assertFalse(g.pending(3), "near jobs free")
        self.assertIsNotNone(g.holds[3][1], "far tiles behind them from the ground's time on")
        self.assertEqual(len(sent), 1)

    def test_failed_block_releases(self):
        async def terrain(anchor, cx, cy):
            raise RuntimeError("no block")
        g, sent = self.refine(terrain)
        self.assertEqual(g.holds, {})

    def test_left_by_a_teleport_releases(self):
        import pools

        async def terrain(anchor, cx, cy):
            raise pools.Abandoned()
        g, sent = self.refine(terrain)
        self.assertEqual(g.holds, {})

    def test_no_hold_for_a_resync(self):
        self.assertTrue(fg.wanted(True, "teleport"))
        self.assertTrue(fg.wanted(True, None), "a session's first place")
        self.assertFalse(fg.wanted(True, "resync"), "a restarted server: the game is paused for the near roads")
        self.assertFalse(fg.wanted(False, "teleport"), "no graded block follows")
        with patch.object(fg, "ON", False):
            self.assertFalse(fg.wanted(True, "teleport"))

    def test_request_order(self):
        import inspect
        import earthd
        src = inspect.getsource(earthd.Connection._prepare_anchor)
        begin = src.index("firstgroundmod.wanted(provisional, msg.get(\"purpose\"))")
        self.assertLess(begin, src.index("self.s.first_ground_begin("))
        self.assertLess(src.index("firstgroundmod.claim(progress, anchor.id)"), src.index("self.prebuild_coarse("),
                        "the hold is there before the coarse cover's builds start")
        self.assertLess(src.index("self.spawn(self.refine_first("), src.index("firstgroundmod.settle(progress, task)"))
        self.assertIn("firstgroundmod.settle(progress)", inspect.getsource(earthd.Connection._prep_end))

    def test_request_ended_without_a_graded_block(self):
        import earthd
        g = fg.Gate(threads=lambda: 4, idle=lambda: None)
        with patch.object(fg, "GATE", g):
            g.begin(3)
            progress = {"stage": "finalizing", "done": False}
            fg.claim(progress, 3)
            conn = types.SimpleNamespace()
            earthd.Connection._prep_end(conn, progress)     # (an error at the ground's height, a disconnect, ...)
            self.assertEqual(g.holds, {}, "released at once, not at 45 / 60 s")
            g.begin(4)
            earthd.Connection._prep_end(conn, {"done": False})
            self.assertIn(4, g.holds, "another request's hold is not this one's")

    def test_graded_block_task_owns_the_hold(self):
        import asyncio
        g = fg.Gate(threads=lambda: 4, idle=lambda: None)

        async def first_block(aid):         # (refine_first: the ground of its own anchor)
            g.ground(aid)

        async def run():
            progress = {}
            g.begin(3)
            fg.claim(progress, 3)
            task = asyncio.get_running_loop().create_task(first_block(3))
            fg.settle(progress, task)
            self.assertEqual(progress, {})
            fg.settle(progress)                 # (the request's own exit after that: nothing)
            self.assertIn(3, g.holds)
            task.cancel()                       # (the connection closed before the task's first step)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertEqual(g.holds, {}, "cancelled before it ran: its finally never did, the task's end releases")
            g.begin(5)
            fg.claim(progress, 5)
            task = asyncio.get_running_loop().create_task(first_block(5))
            fg.settle(progress, task)
            await task
            await asyncio.sleep(0)
            self.assertIsNotNone(g.holds[5][1], "a task that gave the ground leaves the far tiles' order")
        with patch.object(fg, "GATE", g):
            asyncio.run(run())

    def test_coarse_tiles_are_the_cover_s(self):
        import earthd
        import farfield
        g = fg.Gate(threads=lambda: 4, idle=lambda: None)
        seen = []
        tile = farfield.GTile(5, 1, 2, 3, (), 1000.0)
        key = tile.key
        srv = types.SimpleNamespace(coarse_keys={key}, cover_jobs={}, connections=[], far_gate=threading.Lock(),
                                    cover_waited=lambda t: earthd.Server.cover_waited(srv, t),
                                    _make_tile=lambda a, t, p: seen.append(dict(g.running)))
        with patch.object(fg, "GATE", g), \
                patch.object(earthd.urgencymod, "wait_turn", lambda: None):
            earthd.Server.make_tile(srv, None, tile)
            srv.coarse_keys.clear()             # (the ramp is over: a far tile as any other)
            earthd.Server.make_tile(srv, None, tile)
        self.assertEqual(seen, [{N: 0, F: 0, C: 1}, {N: 0, F: 1, C: 0}])
        self.assertEqual(g.running, ZERO)

    def test_a_tile_queued_as_the_cover_s_stays_it(self):
        """(review P1) The ramp given up (coarse_keys cleared) while a cover tile waits: the cover's slot and size."""
        import earthd
        import farfield
        g = fg.Gate(threads=lambda: 4, idle=lambda: None)
        seen = []
        tile = farfield.GTile(5, 1, 2, 3, (), 1000.0)
        srv = types.SimpleNamespace(coarse_keys=set(), cover_jobs={tile.key: None}, connections=[],
                                    far_gate=threading.Lock(), tex_size=lambda level: 2048,
                                    pvs_px_many=lambda a, ts, pxs: pxs,
                                    cover_waited=lambda t: earthd.Server.cover_waited(srv, t),
                                    _make_tile=lambda a, t, p: seen.append(dict(g.running)))
        with patch.object(fg, "GATE", g), patch.object(earthd.urgencymod, "wait_turn", lambda: None):
            earthd.Server.make_tile(srv, None, tile)
            px = earthd.Server.tile_tex_px_many(srv, types.SimpleNamespace(id=1), [tile])
            del srv.cover_jobs[tile.key]            # (built)
            full = earthd.Server.tile_tex_px_many(srv, types.SimpleNamespace(id=1), [tile])
        self.assertEqual(seen, [{N: 0, F: 0, C: 1}])
        self.assertEqual(full, [2048])
        self.assertLess(px[0], 2048, "the cover's few photos")
        with patch.object(fg, "ON", False):
            srv.cover_jobs[tile.key] = None
            self.assertEqual(earthd.Server.tile_tex_px_many(srv, types.SimpleNamespace(id=1), [tile]), [2048],
                             "off: coarse_keys alone, as before")

    def test_gated_jobs(self):
        import earthd
        for name in ("make_tile", "build_roads_geo", "build_veg_geo"):
            self.assertTrue(hasattr(getattr(earthd.Server, name), "__wrapped__"), name)


class Stop(Exception):
    pass


class CoverJobsTest(unittest.TestCase):
    """Server.tile's cover jobs (review P1, P2) on a real Server: fake builds (_make_tile), a fake clock's gate."""

    def setUp(self):
        import tempfile
        import earthd
        import farfield
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.srv = srv = earthd.Server(tmp.name, tmp.name)
        self.addCleanup(lambda: [p.shutdown(wait=True) for p in (srv.tile_pool, srv.hm_pool, srv.restore_pool)])
        self.g, self.clock, _ = gate()
        for q in (patch.object(fg, "ON", True), patch.object(fg, "GATE", self.g),
                  patch.object(earthd.urgencymod, "wait_turn", lambda: None)):
            q.start()
            self.addCleanup(q.stop)
        self.built = []

        def release():                      # (before the pools' shutdown: no job of a failed test sleeps on)
            with self.g.cv:
                self.g.holds.clear()
                self.g.cv.notify_all()
        self.addCleanup(release)

        def make(anchor, tile, prev):
            self.built.append((tile.key, anchor.id, dict(self.g.running), srv.tile_tex_px(anchor, tile)))
            raise Stop()                    # (nothing published: the test ends at the build's start)
        srv._make_tile = make
        srv.pvs_px_many = lambda a, ts, pxs: pxs
        srv.tex_size = lambda level: 2048
        self.tiles = [farfield.GTile(5, 1, 2 + i, 3, (), 1000.0) for i in range(3)]
        self.a1, self.a2 = (types.SimpleNamespace(id=i, lat=0.0, lon=0.0) for i in (1, 2))
        self.conn = type("Conn", (), dict(active=None, preparing_aid=1, teleport_pending=True, first_ramp=None))()
        srv.connections.add(self.conn)
        srv.anchors_preparing[1] = self.a1
        srv.coarse_keys.update(t.key for t in self.tiles)
        # the first block is awaited, a near job waits and the cover's slot is busy: every cover tile waits
        self.g.begin(1)
        self.g.waiting[N] = 1
        self.g.running[C] = 1

    def free(self):
        with self.g.cv:
            self.g.running[C] = 0
            self.g.cv.notify_all()

    def test_ramp_given_up_while_queued(self):
        import asyncio
        srv, t = self.srv, self.tiles[0]

        async def go():
            fut = srv.tile(self.a1, t, shield=False)
            self.assertEqual(srv.cover_jobs, {t.key: 1})
            await asyncio.sleep(0.1)
            self.assertEqual(self.built, [], "it waits for the cover's slot")
            srv.coarse_keys.clear()             # (FIRST_RAMP_MAX_S: the ramp given up, the full selection next)
            self.conn.active, self.conn.preparing_aid, self.conn.teleport_pending = 1, None, False
            self.free()
            with self.assertRaises(Stop):
                await fut
            await asyncio.sleep(0)
            self.assertEqual(srv.cover_jobs, {}, "listed until built only")
        asyncio.run(go())
        full = srv.tile_tex_px(self.a1, t)
        self.assertEqual([(b[0], b[2]) for b in self.built], [(t.key, {N: 0, F: 0, C: 1})], "the cover's slot")
        self.assertLess(self.built[0][3], full, "at the cover's size, not its full one")
        self.assertEqual(self.g.running, {N: 0, F: 0, C: 0})

    def test_cover_left_by_a_second_teleport(self):
        import asyncio
        srv = self.srv
        ta, tb, tc = self.tiles

        async def go():
            futs = [srv.tile(self.a1, t, shield=False) for t in self.tiles]
            self.conn.active, self.conn.preparing_aid, self.conn.teleport_pending = 1, None, False   # committed
            del srv.anchors_preparing[1]
            srv.tile(self.a1, tc, shield=False)         # (its selection asks for one: a join)
            self.assertEqual(srv.cover_jobs, {ta.key: 1, tb.key: 1, tc.key: None})
            await asyncio.sleep(0.4)
            self.assertFalse(any(f.done() for f in futs), "waited for: they keep their place")
            # the second teleport: the new place prepared, its cover has one tile of the old one's
            self.conn.preparing_aid, self.conn.teleport_pending = 2, True
            srv.anchors_preparing[2] = self.a2
            srv.tile(self.a2, tb, shield=False)
            with self.assertRaises(fg.Left):
                await asyncio.wait_for(futs[0], 5)
            self.assertEqual(self.built, [], "skipped at its look, nothing built")
            self.assertEqual(srv.cover_jobs, {tb.key: 2, tc.key: None})
            self.assertEqual(self.g.waiting[C], 2)
            self.free()
            for f in futs[1:]:
                with self.assertRaises(Stop):
                    await asyncio.wait_for(f, 5)
            await asyncio.sleep(0)
            self.assertEqual(srv.cover_jobs, {})
        asyncio.run(go())
        self.assertEqual(sorted(b[0] for b in self.built), sorted([tb.key, tc.key]))
        self.assertEqual(self.g.running, {N: 0, F: 0, C: 0})
        self.assertEqual(self.g.waiting[C], 0)

    def test_off_lists_nothing(self):
        import asyncio
        srv, t = self.srv, self.tiles[0]

        async def go():
            with patch.object(fg, "ON", False):
                fut = srv.tile(self.a1, t, shield=False)
                self.assertEqual(srv.cover_jobs, {})
                with self.assertRaises(Stop):
                    await asyncio.wait_for(fut, 5)
        asyncio.run(go())
        self.assertEqual(len(self.built), 1)


if __name__ == "__main__":
    unittest.main()
