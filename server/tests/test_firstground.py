"""firstground.py: while a teleport's graded first block is awaited the near jobs (road / tree geotiles) and the far
tiles start only into the slots the critical path leaves, near before far; released by the ground, a failure and the
time limits; nothing waits without such a block (a cached place's ends at once). A fake clock and fake workers."""
import os
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import firstground as fg  # noqa: E402

N, F = fg.NEAR, fg.FAR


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

    def test_warm_keys(self):
        g, c, _ = gate()
        keys = [(15, 1, 1), (15, 1, 2), (15, 2, 2)]
        self.assertIs(g.warm_keys(1, keys), keys)
        g.begin(1, cells=[(15, 1, 2), (15, 9, 9)])
        self.assertEqual(g.warm_keys(1, keys), [(15, 1, 2)])
        self.assertIs(g.warm_keys(7, keys), keys, "another anchor's cells as they are")
        g.ground(1, now=c.t)
        self.assertIs(g.warm_keys(1, keys), keys)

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
        self.assertEqual(g.running, {N: 0, F: 0})


class SwitchTest(unittest.TestCase):
    def test_off_by_default_and_inert(self):
        self.assertFalse(fg.ON, "off until a timing run shows the gain")
        g, c, _ = gate()
        g.begin(1)
        self.assertEqual(g.holds, {})
        calls = []
        f = fg.held(F)(lambda *a: calls.append(a) or 7)
        self.assertEqual(f(1, 2), 7)
        self.assertEqual(g.running, {N: 0, F: 0})

    @patch.object(fg, "ON", True)
    def test_decorator_counts_and_passes_the_anchor(self):
        seen = []
        with patch.object(fg, "GATE", fg.Gate(threads=lambda: 4, idle=lambda: None)):
            f = fg.held(N, lambda s, aid: aid)(lambda s, aid: seen.append(dict(fg.GATE.running)) or aid)
            self.assertEqual(f(None, 5), 5)
            self.assertEqual(seen, [{N: 1, F: 0}])
            self.assertEqual(fg.GATE.running, {N: 0, F: 0})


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

    def test_gated_jobs(self):
        import earthd
        for name in ("make_tile", "build_roads_geo", "build_veg_geo"):
            self.assertTrue(hasattr(getattr(earthd.Server, name), "__wrapped__"), name)


if __name__ == "__main__":
    unittest.main()
