"""A block whose deck seat was built from stand-in inputs (seatComplete False) is built again with a backoff, sooner only
once a new input is in, and a block the mod asks for never waits behind such a rebuild (tq187: one block was built 23
times in 30 min, every ~70 s, each queued 38-72 s in the late pool ahead of the follow requests)."""
import asyncio
import sys
import time
import types
import unittest
from collections import OrderedDict
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import earthd  # noqa: E402

KEY = (1, 128.0, 256.0)


def _done(info):
    return types.SimpleNamespace(cancelled=lambda: False, exception=lambda: None, result=lambda: dict(info))


SHORT = {"ter": "t.ter", "zoom": 16, "seconds": 1.0, "zBase": 0.0, "maxHeight": 100.0, "q": 1 / 64,
         "seatComplete": False}
FULL = {k: v for k, v in SHORT.items() if k != "seatComplete"}


def _server():
    s = earthd.Server.__new__(earthd.Server)
    s.hm, s.hm_inflight, s.hm_removing = OrderedDict(), {}, {}
    s.hm_pool, s.block_pools = None, None
    s.roads_rebuild, s.roads_need = set(), {}
    s.evict_heightmaps = lambda **kw: None
    s.retire_terrain = lambda files: None
    return s


class Clock:
    """earthd's time.monotonic (only earthd's: the event loop keeps the real clock)."""

    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def _clocked(clock):
    fake = types.SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")})
    fake.monotonic = clock
    return patch.object(earthd, "time", fake)


class BackoffTableTest(unittest.TestCase):
    """The backoffs are exact whole seconds (integer shifts, no pow: test_determinism's no-platform-maths rule), with the
    growth (x4 a seat build, x2 a repaint) and caps they had."""

    def test_seat_retry_table(self):
        got = [earthd.seat_retry_s(n) for n in (0, 1, 2, 3, 4, 5, 6, 50, 10 ** 9)]
        self.assertEqual(got, [3, 3, 12, 48, 192, 600, 600, 600, 600])
        self.assertTrue(all(type(w) is int for w in got))

    def test_repaint_retry_table(self):
        got = [earthd.repaint_retry_s(n) for n in (0, 1, 2, 3, 4, 5, 6, 50, 10 ** 9)]
        self.assertEqual(got, [5, 5, 10, 20, 40, 80, 120, 120, 120])
        self.assertTrue(all(type(w) is int for w in got))


class SeatRetryTest(unittest.TestCase):
    def test_backoff_grows_capped_and_resets_when_complete(self):
        s, clock = _server(), Clock()
        waits = []
        with _clocked(clock):
            for _ in range(8):
                s._hm_done(KEY, _done(SHORT), clock.t)
                waits.append(s.hm[KEY]["seatRetryAt"] - clock.t)
                clock.t += 1.0
            self.assertEqual(waits[0], earthd.SEAT_RETRY_S)
            self.assertTrue(all(b >= a for a, b in zip(waits, waits[1:])))
            self.assertGreater(waits[3], 8 * waits[0])
            self.assertEqual(waits[-1], earthd.SEAT_RETRY_MAX_S)
            s._hm_done(KEY, _done(FULL), clock.t)
            self.assertNotIn(KEY, s.seat_tries)
            s._hm_done(KEY, _done(SHORT), clock.t)
            self.assertEqual(s.hm[KEY]["seatRetryAt"] - clock.t, earthd.SEAT_RETRY_S)

    def test_a_handful_of_retries_in_30_minutes(self):
        # (the player's log: each rebuild ~70 s; the block stays short for good)
        for build_s in (5.0, 70.0):
            s, clock = _server(), Clock()
            builds = 0
            with _clocked(clock):
                t_end = clock.t + 1800.0
                s._hm_done(KEY, _done(SHORT), clock.t)
                while clock.t < t_end:
                    clock.t += 1.0          # (roads_refresh asks at every pose)
                    if s.seat_retry_due(KEY):
                        started = clock.t
                        clock.t += build_s
                        builds += 1
                        s._hm_done(KEY, _done(SHORT), started)
            self.assertLessEqual(builds, 7, build_s)
            self.assertGreaterEqual(builds, 3, build_s)     # (still retried: an input may come back on its own)

    def test_new_input_retries_sooner(self):
        s, clock = _server(), Clock()
        with _clocked(clock):
            for _ in range(5):
                s._hm_done(KEY, _done(SHORT), clock.t)
            self.assertGreater(s.hm[KEY]["seatRetryAt"] - clock.t, 100.0)
            clock.t += earthd.SEAT_INPUT_MIN_S + 1
            self.assertFalse(s.seat_retry_due(KEY))         # (no new input: backing off)
            s.seat_input()
            self.assertTrue(s.seat_retry_due(KEY))
            s._hm_done(KEY, _done(SHORT), clock.t)          # (built again after it, still short)
            self.assertFalse(s.seat_retry_due(KEY))         # (that input was seen: backing off again)
            s.seat_input()
            clock.t += 1.0
            self.assertFalse(s.seat_retry_due(KEY))         # (a new one, but not before SEAT_INPUT_MIN_S)

    def test_requested_block_keeps_short_seat_block(self):
        s, clock = _server(), Clock()
        calls = []

        def make(anchor, cx, cy, progress, lane, *a):
            calls.append(lane)
            return dict(SHORT, ter=f"t{len(calls)}.ter")
        s.make_heightmap = make
        anchor = types.SimpleNamespace(id=KEY[0])

        async def go():
            first = await s.terrain(anchor, KEY[1], KEY[2])
            clock.t += 3600.0                               # (its retry long due)
            again = await s.terrain(anchor, KEY[1], KEY[2])
            return first, again
        with _clocked(clock):
            first, again = asyncio.run(go())
            self.assertIs(again, first)
            self.assertEqual(len(calls), 1)

            async def prefetch():
                return await s.terrain(anchor, KEY[1], KEY[2], lane=earthd.LANE_PREFETCH)
            s.hm[KEY]["seatRetryAt"] = clock.t + 10.0
            self.assertIs(asyncio.run(prefetch()), first)    # (not due: kept)
            clock.t += 11.0
            self.assertIsNot(asyncio.run(prefetch()), first)  # (due: built again)
            self.assertEqual(len(calls), 2)

    def test_requested_block_never_routed_to_the_late_pool(self):
        s = _server()
        req, pre, late = object(), object(), object()
        s.block_pools, s.late_pool = {earthd.LANE_REQUEST: [req], earthd.LANE_PREFETCH: [pre]}, late
        s.hm[KEY], s.roads_need[KEY] = dict(SHORT), "seat"
        self.assertIs(s.block_pool(KEY, earthd.LANE_REQUEST, None), req)
        self.assertIs(s.block_pool(KEY, earthd.LANE_PREFETCH, None), late)    # (roads_refresh's replacement)
        s.hm[KEY] = dict(FULL)
        self.assertIs(s.block_pool(KEY, earthd.LANE_PREFETCH, None), pre)
        del s.hm[KEY]               # (evicted: roads_need outlives it and routes nothing, Codex r294-livelate P2 #2)
        self.assertIs(s.block_pool(KEY, earthd.LANE_PREFETCH, None), pre)

    def test_roads_refresh_honours_the_backoff(self):
        s, clock = _server(), Clock()
        s.mapdata = types.SimpleNamespace(has=lambda *a: True)
        s.hm_committed = [KEY]
        s.hm_sent = []
        s.anchors = {}
        with _clocked(clock):
            for _ in range(4):
                s._hm_done(KEY, _done(SHORT), clock.t)
            self.assertEqual(s.roads_need[KEY], "seat")
            anchor = types.SimpleNamespace(id=KEY[0], stale=(), swap_gate=None,
                                           frame=types.SimpleNamespace(enu_to_geodetic=lambda e, n, h: (
                                               [36.0, 36.01], [138.0, 138.01], h)))
            s.anchors[KEY[0]] = anchor
            s.layout = types.SimpleNamespace(block=1024)
            spawned = []
            c = types.SimpleNamespace(s=s, roads_busy=False, spawn=lambda coro: (spawned.append(1), coro.close()))
            clock.t += 60.0
            earthd.Connection.roads_refresh(c, KEY[0])
            self.assertEqual(spawned, [])                   # (backing off)
            clock.t = s.hm[KEY]["seatRetryAt"]
            earthd.Connection.roads_refresh(c, KEY[0])
            self.assertEqual(spawned, [1])


class RepaintRetryTest(unittest.TestCase):
    """A repaint that failed or was abandoned keeps its mark and is tried again after a bounded cooldown (Codex
    stallfix #7: the old short revision was kept and never painted again)."""

    def _setup(self, clock):
        s = _server()
        s.mapdata = types.SimpleNamespace(has=lambda *a: True)
        s.hm[KEY] = dict(FULL)
        s.hm_committed, s.hm_sent = [KEY], []
        s.pads_rebuild, s.pads_changed_at = set(), 0.0
        s.base_stale = set()
        s.anchors = {KEY[0]: types.SimpleNamespace(id=KEY[0], stale=(), swap_gate=None,
                                                   frame=types.SimpleNamespace(enu_to_geodetic=lambda e, n, h: (
                                                       [36.0, 36.01], [138.0, 138.01], h)))}
        s.layout = types.SimpleNamespace(block=1024)
        spawned = []
        c = types.SimpleNamespace(s=s, roads_busy=False, pads_busy=False, vel=(0.0, 0.0), spawn=spawned.append,
                                  send=lambda m: None, terrain_msg=lambda key, info: {})
        return s, c, spawned

    def _run(self, s, c, refresh, marks, error, clock):

        async def fail(anchor, cx, cy, **kw):      # (the build fails: the server's repaint task gives the mark back)
            raise error
        s.terrain = fail
        marks.add(KEY)
        spawned = []
        c.spawn = spawned.append
        refresh(c, KEY[0])
        self.assertEqual(len(spawned), 1)
        self.assertNotIn(KEY, marks)
        asyncio.run(spawned.pop())
        self.assertIn(KEY, marks)                           # (the mark is back)
        refresh(c, KEY[0])
        self.assertEqual(spawned, [])                       # (cooling down)
        first = s.repaint_retry[KEY][1] - clock.t
        clock.t += first
        refresh(c, KEY[0])
        self.assertEqual(len(spawned), 1)                   # (tried again)
        asyncio.run(spawned.pop())
        self.assertGreater(s.repaint_retry[KEY][1] - clock.t, first)    # (longer, bounded)
        for _ in range(12):
            clock.t = s.repaint_retry[KEY][1]
            refresh(c, KEY[0])
            asyncio.run(spawned.pop())
        self.assertLessEqual(s.repaint_retry[KEY][1] - clock.t, earthd.REPAINT_RETRY_MAX_S)

        async def ok(anchor, cx, cy, **kw):
            return dict(FULL)
        s.terrain = ok
        clock.t = s.repaint_retry[KEY][1]
        refresh(c, KEY[0])
        asyncio.run(spawned.pop())
        self.assertNotIn(KEY, s.repaint_retry)              # (cleared on success)

    def test_roads_refresh_failure_requeued_with_cooldown(self):
        clock = Clock()
        with _clocked(clock):
            for error in (RuntimeError("build failed"), earthd.poolsmod.Abandoned()):
                s, c, _ = self._setup(clock)
                s.roads_need[KEY] = "roads"
                self._run(s, c, earthd.Connection.roads_refresh, s.roads_rebuild, error, clock)

    def test_pads_refresh_failure_requeued_with_cooldown(self):
        clock = Clock()
        with _clocked(clock), patch.object(earthd, "PADS_REFRESH_IN_USE", True):
            s, c, _ = self._setup(clock)
            self._run(s, c, earthd.Connection.pads_refresh, s.pads_rebuild, RuntimeError("build failed"), clock)

    def test_disconnect_keeps_the_mark(self):
        """Round 2 #7: the connection's waiter cancelled (a disconnect) while the shielded repaint builds; its later
        failure still gives the mark back and starts the cooldown (the server's task finalizes it)."""
        clock = Clock()
        with _clocked(clock):
            s, c, spawned = self._setup(clock)
            s.roads_need[KEY] = "roads"
            s.roads_rebuild.add(KEY)

            async def go():
                gate = asyncio.Event()

                async def slow(anchor, cx, cy, **kw):
                    await gate.wait()
                    raise RuntimeError("build failed")
                s.terrain = slow
                earthd.Connection.roads_refresh(c, KEY[0])
                waiter = asyncio.ensure_future(spawned.pop())
                await asyncio.sleep(0.01)
                waiter.cancel()                         # (the connection gone)
                await asyncio.sleep(0.01)
                gate.set()
                for _ in range(5):
                    await asyncio.sleep(0.01)
            asyncio.run(go())
            self.assertIn(KEY, s.roads_rebuild)
            self.assertEqual(s.repaint_retry[KEY][0], 1)

    def test_roads_and_pads_one_repaint(self):
        """Round 2 #13: a pads refresh while the roads' repaint of the block builds leaves its mark for after it; one
        failure backs off once, and a success is sent once."""
        clock = Clock()
        with _clocked(clock), patch.object(earthd, "PADS_REFRESH_IN_USE", True):
            for fails in (True, False):
                s, c, spawned = self._setup(clock)
                s.roads_need[KEY] = "roads"
                s.roads_rebuild.add(KEY)
                s.pads_rebuild.add(KEY)
                sent = []
                c.send = sent.append

                async def go():
                    gate = asyncio.Event()

                    async def slow(anchor, cx, cy, **kw):
                        await gate.wait()
                        if fails:
                            raise RuntimeError("build failed")
                        return dict(FULL)
                    s.terrain = slow
                    earthd.Connection.roads_refresh(c, KEY[0])
                    earthd.Connection.pads_refresh(c, KEY[0])
                    self.assertEqual(len(spawned), 1)
                    self.assertIn(KEY, s.pads_rebuild)      # (left for after it)
                    task = asyncio.ensure_future(spawned.pop())
                    await asyncio.sleep(0.01)
                    gate.set()
                    await task
                asyncio.run(go())
                if fails:
                    self.assertEqual(s.repaint_retry[KEY][0], 1)
                    self.assertIn(KEY, s.roads_rebuild)
                else:
                    self.assertEqual(len(sent), 1)

    def test_failure_of_a_dropped_block_keeps_nothing(self):
        """Round 2 #14: a late failure for a block no longer cached records no retry state and no mark."""
        s = _server()
        marks = set()
        earthd.Server.repaint_failed(s, KEY, marks)
        self.assertEqual(getattr(s, "repaint_retry", {}), {})
        self.assertEqual(marks, set())


class RebuildReasonTest(unittest.TestCase):
    """One log line with the reason for each block built again, and the last build's seat handed to the job."""

    def _line(self, info, inflight=False, **kw):
        s = _server()
        if info is not None:
            s.hm[KEY] = info
        s.make_heightmap = lambda *a: dict(FULL)

        async def go():
            if inflight:
                fut = s.hm_inflight[KEY] = asyncio.get_running_loop().create_future()
                fut.set_result(dict(FULL))
            await s.terrain(types.SimpleNamespace(id=KEY[0]), KEY[1], KEY[2], lane=earthd.LANE_PREFETCH, **kw)
        with self.assertLogs("earthd", "INFO") as logs:
            asyncio.run(go())
            earthd.log.info("end")
        return [r.getMessage() for r in logs.records if "built again" in r.getMessage()]

    def test_reasons(self):
        for info, kw, want in (
                (dict(SHORT, heightsMissed=3), {}, "3 reads of its roads' terrain targets failed"),
                (SHORT, {}, "its bridges' ends were seated without all of their inputs"),
                (dict(FULL, roadsComplete=False), {"force": True}, "its road cells came after it"),
                (dict(FULL, surfaceComplete=False), {"force": True}, "its land cover came after it"),
                (FULL, {"force": True, "why": "new pads on it (gas station pad)"}, "new pads on it (gas station pad)")):
            with self.subTest(want=want):
                self.assertEqual(self._line(dict(info), **kw), [f"block {KEY}: built again: {want}"])
        self.assertEqual(self._line(None), [])              # (a first build)
        self.assertEqual(self._line(dict(FULL)), [])        # (from memory)
        self.assertEqual(self._line(None, inflight=True, force=True, why="new pads"),
                         [f"block {KEY}: built again asked, the build under way taken: new pads"])

    def test_pad_kinds(self):
        self.assertEqual([earthd.Server.pad_kind(k) for k in ("n1", "bus:7", "frontage:1/2")],
                         ["gas station pad", "bus station yard", "paved frontage"])


class RepaintKeepsRevisionTest(unittest.TestCase):
    """A repaint keeps the cached revision, pinned, while the replacement builds: a request for that centre meanwhile is
    answered with it at once, not made to wait on the late pool's build (Codex stallfix #8)."""

    @patch.object(earthd.staging, "REUSE", True)
    def test_only_a_fresh_road_repaint_consumes_existing_pad_work(self):
        async def check(mode):
            s = _server()
            s.hm[KEY] = dict(FULL)
            s.pads_rebuild, s.pads_why = {KEY}, {KEY: {"old"}}
            if mode == "joining":
                s.hm_inflight[KEY] = object()

            async def build(*args, **kw):
                self.assertEqual(KEY in s.pads_rebuild, mode == "joining")
                if mode == "changed":
                    s.pads_rebuild.add(KEY)
                    s.pads_why[KEY].add("new")
                if mode == "failed":
                    raise RuntimeError("failed")
                return dict(FULL)

            s.terrain = build
            job = s.repaint_terrain(None, KEY, s.roads_rebuild)
            if mode == "failed":
                with self.assertLogs("earthd", "ERROR"), self.assertRaises(RuntimeError):
                    await job
                self.assertIn(KEY, s.roads_rebuild)
            else:
                await job
            self.assertEqual(KEY in s.pads_rebuild, mode != "combined")
            self.assertEqual(KEY in s.pads_why, mode != "combined")

        for mode in ("combined", "changed", "failed", "joining"):
            with self.subTest(mode=mode):
                asyncio.run(check(mode))

    def test_request_during_repaint_gets_the_old_revision(self):
        import threading
        s = _server()
        old = dict(FULL, ter="old.ter")
        s.hm[KEY] = old
        release, calls = threading.Event(), []

        def make(anchor, cx, cy, progress, lane, *a):
            calls.append(lane)
            release.wait(5)
            return dict(FULL, ter="new.ter")
        s.make_heightmap = make
        anchor = types.SimpleNamespace(id=KEY[0])

        async def go():
            repaint = asyncio.ensure_future(s.repaint_terrain(anchor, KEY))
            while not calls:
                await asyncio.sleep(0.005)
            self.assertIn(KEY, s.hm)
            s.hm_committed, s.hm_sent, s.connections, s.anchors = [], [], set(), {}
            with patch.object(earthd, "HM_CACHE", 0):
                earthd.Server.evict_heightmaps(s)          # (pinned while it builds)
            self.assertIs(s.hm.get(KEY), old)
            try:
                got = await asyncio.wait_for(s.terrain(anchor, KEY[1], KEY[2]), 1.0)
            finally:
                release.set()
            new = await repaint
            return got, new
        got, new = asyncio.run(go())
        self.assertIs(got, old)
        self.assertEqual(new["ter"], "new.ter")
        self.assertEqual(s.hm[KEY]["ter"], "new.ter")
        self.assertEqual(calls, [earthd.LANE_PREFETCH])
        self.assertEqual(s.hm_repainting, {})

    def test_request_delivers_the_revision_cached_at_delivery(self):
        """Round 2 #8: a request that captured the old revision, which a repaint then swapped out (its files retired),
        is answered with the cached one at delivery, in the step that claims its files."""
        s = _server()
        old, new = dict(FULL, ter="old.ter"), dict(FULL, ter="new.ter")
        s.hm[KEY] = old
        anchor = types.SimpleNamespace(id=KEY[0], swap_gate=None)

        async def terrain(anchor, cx, cy, **kw):
            async def later():
                await asyncio.sleep(0)
                s.hm[KEY] = new                 # (_hm_done of the repaint, before the request resumes)
            asyncio.ensure_future(later())
            return old
        s.terrain = terrain
        got = []
        ef = types.SimpleNamespace(terrain_start=lambda c, m, n, l: (KEY[0], anchor, KEY[1], KEY[2]),
                                   provisional_eligible=lambda *a: False,
                                   terrain_ready=lambda c, req, aid, k, info, *a: got.append(info),
                                   terrain_failed=lambda *a: got.append(None))
        c = types.SimpleNamespace(s=s, terrain_wait=0)
        c.provisional_follow = lambda *a: earthd.Connection.provisional_follow(c, *a)
        with patch.object(earthd.fast, "_ef", ef), patch.object(earthd.fast, "require", lambda *a: None):
            asyncio.run(earthd.Connection.prepare_terrain(c, {"requestId": 1}))
        self.assertEqual(got, [new])

    def test_a_request_whose_place_was_left_is_no_failure_in_the_log(self):
        """A teleport's old request (pools.Abandoned) is one info line. Any other end keeps its error and traceback.
        The mod gets its terrain_error both times, and the request is over."""
        import logging
        import pools
        anchor = types.SimpleNamespace(id=KEY[0], swap_gate=None)
        ef = types.SimpleNamespace(terrain_start=lambda c, m, n, l: (KEY[0], anchor, KEY[1], KEY[2]),
                                   provisional_eligible=lambda *a: False,
                                   terrain_failed=earthd.fast._ef.terrain_failed)
        for error, level, text in ((pools.Abandoned(), logging.INFO, "terrain request 7 dropped: its place was left"),
                                   (RuntimeError("no heights"), logging.ERROR, "terrain request 7 failed")):
            async def terrain(anchor, cx, cy, **kw):
                raise error
            s, sent = _server(), []
            s.terrain = terrain
            c = types.SimpleNamespace(s=s, terrain_wait=0, active=None, send=sent.append)
            c.provisional_follow = lambda *a: earthd.Connection.provisional_follow(c, *a)
            with self.subTest(error=error), patch.object(earthd.fast, "_ef", ef), \
                    patch.object(earthd.fast, "require", lambda *a: None), \
                    self.assertLogs(earthd.log, logging.INFO) as logs:
                asyncio.run(earthd.Connection.prepare_terrain(c, {"requestId": 7}))
                (line,) = logs.records
                self.assertEqual((line.levelno, line.getMessage()), (level, text))
                self.assertEqual(bool(line.exc_info), level == logging.ERROR)
                self.assertEqual(sent, [{"type": "terrain_error", "requestId": 7, "anchorId": KEY[0],
                                         "error": f"{type(error).__name__}: {error}"}])
                self.assertEqual(c.terrain_wait, 0)


if __name__ == "__main__":
    unittest.main()
