"""Server.late_switch: cells planned again are published where no block is in use, their road geotiles replaced at once,
and no block on them is started meanwhile (lateground.py)."""
import asyncio
import concurrent.futures
import os
import subprocess
import sys
import threading
import types
import unittest
from collections import OrderedDict, deque
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import earthd  # noqa: E402
import geotiles  # noqa: E402
import lateground  # noqa: E402
import mapcells  # noqa: E402
from test_roads import FRAME  # noqa: E402


_DEFAULT, _ON = lateground.ON, mock.patch.object(lateground, "ON", True)     # (the switch is off by default)


def setUpModule():
    _ON.start()


def tearDownModule():
    _ON.stop()


KEY = (1, 0.0, 0.0)


def tile_at(x, y):
    la, lo, _ = FRAME.enu_to_geodetic(x, y, 0.0)
    return tuple(int(v) for v in geotiles.tile_of(float(la), float(lo)))


HALF = lateground.block_box(KEY, 1024)[2]
AT = (HALF + 200.0, 0.0)            # the changed ground, 200 m east of KEY's block
OFF = (1, -2 * HALF - 1024.0, 0.0)  # ... and a block clear of it
OVER = (1, AT[0], 0.0)              # ... one on it


def box(x, y, r=20.0):
    la, lo, _ = FRAME.enu_to_geodetic(np.array([x - r, x + r]), np.array([y - r, y + r]), 0.0)
    return float(la[0]), float(lo[0]), float(la[1]), float(lo[1])


CELL = tuple(int(v) for v in mapcells.cell_of(*(float(v) for v in FRAME.enu_to_geodetic(*AT, 0.0)[:2])))


def server(boxes=None):
    s = earthd.Server.__new__(earthd.Server)
    s.hm, s.hm_inflight, s.hm_repainting = OrderedDict(), {}, {}
    s.hm_committed, s.hm_sent = deque(maxlen=3), deque(maxlen=2)
    s.late_log = [lateground.entry(CELL, [box(*AT)] if boxes is None else boxes, [])]
    s.late, s.out_dir, s.layout = None, "", types.SimpleNamespace(block=1024)
    s.anchors, s.connections = {1: types.SimpleNamespace(id=1, frame=FRAME)}, set()
    return s


def game(s, key, at=None, vel=(0.0, 0.0)):
    c = earthd.Connection.__new__(earthd.Connection)
    c.s, c.active, c.pose_aid, c.hm_key, c.terrain_wait = s, 1, 1, key, 0
    c.focus, c.vel = at or key[1:], vel
    c.roads = earthd.roadsmod.GeoTracker()
    s.connections.add(c)
    return c


class InUseTest(unittest.TestCase):
    def test_each_kind_of_block_in_use_holds_the_area(self):
        boxes = np.array([box(*AT)])
        s = server()
        game(s, OFF)
        self.assertTrue(earthd.Server.late_clear(s, boxes))
        b = game(s, KEY)                # (the other game: its block is in none of the server's lists any more)
        self.assertFalse(earthd.Server.late_clear(s, boxes), "only a game's hm_key")
        b.hm_key = None
        for name in ("hm_committed", "hm_sent"):
            getattr(s, name).append(KEY)
            self.assertFalse(earthd.Server.late_clear(s, boxes), name)
            getattr(s, name).clear()
        for name in ("hm_inflight", "hm_repainting"):
            getattr(s, name)[KEY] = 1
            self.assertFalse(earthd.Server.late_clear(s, boxes), name)
            getattr(s, name).clear()
        s.hm[KEY] = {}
        s.hm_sent.append((7, *KEY[1:]))
        self.assertTrue(earthd.Server.late_clear(s, boxes), "cached only, and one of an anchor gone")


    def test_another_games_blocks_do_not_push_out_a_sent_one(self):
        boxes, s = np.array([box(*AT)]), server()
        s.hm_sent = earthd._SentLog(maxlen=2)
        s.anchors[2] = types.SimpleNamespace(id=2, frame=FRAME)
        a, b = game(s, OFF), game(s, OFF)
        b.active = 2
        s.hm_sent.append(KEY)                               # (sent to a, not committed yet)
        for i in range(3):
            s.hm_sent.append((2, OFF[1] - 256.0 * i, 0.0))
        self.assertNotIn(KEY, s.hm_sent)
        self.assertFalse(earthd.Server.late_clear(s, boxes))
        s.connections.discard(a)
        self.assertTrue(earthd.Server.late_clear(s, boxes), "its game left")


class NearestGameTest(unittest.TestCase):
    def test_the_nearest_game_counts_and_one_that_left_does_not(self):
        s, item = server(), ("c", *CELL)
        s.late, s.late_at = types.SimpleNamespace(where=None), {}
        s.anchors[2] = types.SimpleNamespace(id=2, frame=FRAME)
        a, b = game(s, KEY), game(s, KEY, at=(50000.0, 0.0))
        b.active = b.pose_aid = 2
        s.late_focus(s.anchors[1], 0.0, 0.0)
        s.late_focus(s.anchors[2], 50000.0, 0.0)            # (the last caller: the far game)
        self.assertLess(s.late.where(item), 3000.0)
        s.connections.discard(a)
        self.assertGreater(s.late.where(item), 40000.0, "the near game left")
        b.preparing_aid = 3                                 # (a teleport back, its first block not built yet)
        s.late_focus(types.SimpleNamespace(id=3, frame=FRAME), 0.0, 0.0)
        s.late_focus(s.anchors[2], 50000.0, 0.0)
        self.assertLess(s.late.where(item), 3000.0)
        s.connections.clear()
        self.assertEqual(s.late.where(item), 0.0, "no game: nothing dropped")


class SwitchTest(unittest.TestCase):
    def setUp(self):
        self.log = []
        for name, v in (("LOOK_S", 0.0), ("POLL_S", 0.005), ("SWITCH_S", 20.0)):
            p = mock.patch.object(lateground, name, v)
            p.start()
            self.addCleanup(p.stop)

    def server(self, boxes=None):
        s = server(boxes)
        s.late_look_at, s.late_task, s.late_switching, s.late_old = float("-inf"), None, None, set()
        s.block_pools, s.hm_removing = None, {}
        s.hm_pool = concurrent.futures.ThreadPoolExecutor(1)
        self.addCleanup(s.hm_pool.shutdown)
        s.late_publish = lambda cells: self.log.append(("published", cells))
        s.make_heightmap = lambda _a, cx, cy, *_r: self.log.append(("built", (1, cx, cy))) or {"ter": "new"}
        s._hm_done = lambda key, fut, t=None: (s.hm_inflight.pop(key, None), s.hm.__setitem__(key, fut.result()))
        return s

    def game(self, s, key, tiles=(), **kw):
        c = game(s, key, **kw)
        c.roads.sent = set(tiles)
        return c

    async def told(self, s):
        s.late_look()
        for _ in range(400):
            await asyncio.sleep(0.005)
            if s.late_task.done() or s.late_switching is not None and s.late_switching.told:
                return

    def go(self, coro):
        asyncio.run(asyncio.wait_for(coro, 30.0))

    def test_a_block_there_starts_only_after_the_road_tiles(self):
        async def go():
            s = self.server()
            t, far = tile_at(*AT), tile_at(HALF * 9, 0.0)
            a, b = self.game(s, OFF, [t, far]), self.game(s, OFF, [t])
            s.hm.update({OVER: {"ter": "old"}, OFF: {"ter": "off"}})
            with mock.patch.object(s, "retire_terrain", create=True):
                await self.told(s)
            self.assertEqual((self.log, s.late_log), ([("published", {CELL})], []))
            self.assertEqual(list(s.hm), [OFF], "the cached block on it goes")
            self.assertEqual((a.roads.redo, b.roads.redo), ({t}, {t}), "both games' tiles at once")
            job = asyncio.ensure_future(s.terrain(s.anchors[1], *OVER[1:]))
            self.assertEqual(await s.terrain(s.anchors[1], *OFF[1:]), {"ter": "off"}, "another block waits for nothing")
            a.roads.redo.clear()
            await asyncio.sleep(0.05)
            self.assertFalse(job.done(), "the other game's tile is not out")
            b.roads.redo.clear()
            self.assertEqual(await job, {"ter": "new"})
            await s.late_task
            self.assertIsNone(s.late_switching)
            self.assertEqual(s.late_old, set(), "built after the publish")
        self.go(go())

    def test_a_block_built_during_the_publish_is_not_kept(self):
        async def go():
            s = self.server()
            c = self.game(s, OFF, vel=(45.0, 0.0))
            c.focus = (OFF[1] + HALF - 300.0, 0.0)          # (in a hurry: waits for nothing)
            told, builds = threading.Event(), []
            s.late_publish = lambda cells: told.wait(10.0)
            s.make_heightmap = lambda *_a: builds.append(told.is_set()) or {"ter": len(builds)}
            ask = lambda: s.terrain(s.anchors[1], *OVER[1:])        # noqa: E731
            s.late_look()
            while s.late_switching is None:
                await asyncio.sleep(0.005)
            self.assertEqual((await ask(), s.late_switching.told), ({"ter": 1}, False))
            told.set()
            await s.late_task
            self.assertEqual((builds, s.late_old), ([False], {OVER}))
            self.assertEqual(await ask(), {"ter": 1}, "still in a hurry")
            c.hm_key, c.focus = OVER, OVER[1:]
            self.assertEqual(await ask(), {"ter": 1}, "the block in use is never built again")
            nxt = (1, OVER[1] + 256.0, 0.0)
            self.assertEqual(await s.terrain(s.anchors[1], *nxt[1:]), {"ter": 2}, "the next block: the new plans")
            c.hm_key, c.focus = nxt, nxt[1:]
            self.assertEqual([await ask(), await ask()], [{"ter": 3}] * 2, "back on it: built again, once")
            self.assertEqual((builds, s.late_old), ([False, True, True], set()))
        self.go(go())

    def test_the_wait_ends_after_its_time(self):
        async def go():
            s = self.server()
            self.game(s, OFF, [tile_at(*AT)])
            with mock.patch.object(lateground, "SWITCH_S", 0.2):
                await self.told(s)
            await s.terrain(s.anchors[1], *OVER[1:])
            await s.late_task
            self.assertIsNone(s.late_switching)
        self.go(go())

    def test_a_car_near_its_edge_a_first_block_and_a_left_game_do_not_wait(self):
        async def go():
            for what in ("edge", "first", "gone", "teleport"):
                s = self.server()
                c = self.game(s, OFF, [tile_at(*AT)], vel=(45.0, 0.0))
                await self.told(s)
                self.assertFalse(s.late_task.done())
                if what == "edge":              # (45 m/s: 5 s and 150 m)
                    self.assertFalse(earthd.Server.late_hurry(s))
                    c.focus = (OFF[1] + HALF - 370.0, 0.0)
                elif what == "gone":
                    s.connections.clear()
                elif what == "teleport":
                    c.active = 2
                job = s.terrain(s.anchors[1], *OVER[1:], progress={} if what == "first" else None)
                await asyncio.wait_for(job, 5.0)
                c.roads.redo.clear()
                await s.late_task
                self.assertIsNone(s.late_switching, what)
        self.go(go())

    def test_no_switch_with_a_block_in_use_there(self):
        async def go():
            s = self.server()
            self.game(s, OFF)
            other = self.game(s, KEY)
            await self.told(s)
            self.assertEqual((self.log, len(s.late_log)), ([], 1))
            other.hm_key, other.terrain_wait = None, 1
            await self.told(s)
            self.assertEqual(self.log, [], "a block is being handed out")
            other.terrain_wait = 0
            await self.told(s)
            self.assertEqual(self.log, [("published", {CELL})])
        self.go(go())

    def test_no_switch_while_a_new_anchors_first_block_is_built(self):
        async def go():
            s = self.server()
            self.game(s, OFF)
            s.hm_inflight[(2, *KEY[1:])] = 1            # (a rebase: its anchor joins s.anchors once this is built)
            await self.told(s)
            self.assertEqual((self.log, len(s.late_log)), ([], 1))
            s.hm_inflight.clear()
            await self.told(s)
            self.assertEqual(self.log, [("published", {CELL})])
        self.go(go())

    def test_an_older_version_that_stays_does_not_block_for_ever(self):
        async def go():
            for how in ("held", "left"):
                s = self.server()
                self.game(s, OFF)
                b = self.game(s, OFF)
                b.active = 2
                s.anchors[2] = types.SimpleNamespace(id=2, frame=FRAME, stale=("old",), stale_held=False, swap_gate=1)
                self.log.clear()
                await self.told(s)
                s.anchors[2].swap_gate = None
                await self.told(s)
                self.assertEqual(self.log, [], "its swap is to come")
                if how == "held":
                    s.anchors[2].stale_held = True      # (Connection.stale_run: a swap failed)
                else:
                    s.connections.discard(b)
                await self.told(s)
                self.assertEqual(self.log, [("published", {CELL})], how)
        self.go(go())

    def test_published_on_the_maps_threads(self):
        async def go():
            s = self.server()
            self.game(s, OFF)
            s.ui_pool = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="map-ui")
            self.addCleanup(s.ui_pool.shutdown)
            s.late_publish = lambda cells: self.log.append(threading.current_thread().name)
            await self.told(s)
            self.assertEqual(self.log, ["map-ui_0"])
        self.go(go())

    def test_no_change_published_at_once(self):
        async def go():
            s = self.server([])
            c = self.game(s, KEY, [tile_at(*AT)])
            await self.told(s)
            await s.late_task
            self.assertEqual((self.log, c.roads.redo), ([("published", {CELL})], set()))
        self.go(go())

    def test_a_failed_publishing_is_tried_again(self):
        async def go():
            s = self.server()
            self.game(s, OFF)
            ok, s.late_publish = s.late_publish, mock.Mock(side_effect=OSError("disk full"))
            with self.assertLogs("earthd", "ERROR"):
                await self.told(s)
                await s.late_task
            self.assertEqual((len(s.late_log), s.late_switching), (1, None))
            s.late_publish, s.late_look_at = ok, float("-inf")
            await self.told(s)
            await s.late_task
            self.assertEqual((self.log, s.late_log), ([("published", {CELL})], []))
        self.go(go())


class OffTest(unittest.TestCase):
    """Without BNGE_LATE_GROUND: late builds are made and kept, the session is left alone."""
    server, game = SwitchTest.server, SwitchTest.game

    def setUp(self):
        SwitchTest.setUp(self)
        p = mock.patch.object(lateground, "ON", _DEFAULT)
        p.start()
        self.addCleanup(p.stop)

    def test_off_unless_turned_on(self):
        def on(**env):
            env = {**{k: v for k, v in os.environ.items() if k != "BNGE_LATE_GROUND"}, **env}
            return subprocess.run([sys.executable, "-B", "-c", "import lateground; print(lateground.ON)"], env=env,
                                  cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
                                  timeout=60).stdout.strip()
        self.assertEqual([on(), on(BNGE_LATE_GROUND="off"), on(BNGE_LATE_GROUND="on")], ["False", "False", "True"])

    def test_late_builds_kept_none_noted_nothing_waited_for(self):
        s, seats, jobs = self.server(), [], []
        s.late_log, s.late_lock, s.mapdata = [], threading.Lock(), object()
        s.late_short, s.cache_dir = (float("-inf"), frozenset()), "x"
        s.seat_input = lambda: seats.append(1)
        s.late_scan = lambda: [("c", *CELL)]        # (short in this run, never published)

        def submit(fn, *a):
            jobs.append(a)
            f = concurrent.futures.Future()
            f.set_running_or_notify_cancel()
            f.set_result([box(*AT)])
            return f
        s.late_pool = types.SimpleNamespace(submit=submit)
        self.assertIs(s.late_build(("c", *CELL)), True)
        self.assertEqual((jobs, seats, s.late_log), ([CELL], [1], []))
        self.assertFalse(s.late_waits(("g", *tile_at(*AT))), "a geotile there is built")
        s.block_pools, s.hm[OVER] = {earthd.LANE_PREFETCH: [None]}, {"seatComplete": False}
        self.assertIs(s.block_pool(OVER, earthd.LANE_PREFETCH, None), s.late_pool)

    def test_no_publish_and_no_block_waits(self):
        async def go():
            s = self.server()                       # (a cell noted all the same)
            c = self.game(s, OFF, [tile_at(*AT)])
            s.hm[OVER] = {"ter": "old"}
            s.late_look()
            self.assertIsNone(s.late_task)
            await asyncio.sleep(0.05)
            self.assertEqual((s.late_switching, c.roads.redo, s.hm[OVER]), (None, set(), {"ter": "old"}))
            del s.hm[OVER]
            self.assertEqual(await s.terrain(s.anchors[1], *OVER[1:]), {"ter": "new"})
            self.assertEqual((self.log, len(s.late_log)), ([("built", OVER)], 1))
        SwitchTest.go(self, go())

    def test_no_late_process_on_a_small_computer(self):
        with mock.patch.object(earthd.latework, "ON", True), mock.patch.object(earthd.revisitmod, "ON", True):
            self.assertEqual((earthd.late_builds(True), earthd.late_builds(False)), (False, True))
            with mock.patch.object(lateground, "ON", True):
                self.assertTrue(earthd.late_builds(True))


class CompareTest(unittest.TestCase):
    """roads.GeoTracker.compare: a road geotile built again is sent only where it differs."""

    def test_the_same_tile_is_not_sent_again(self):
        tr, k = earthd.roadsmod.GeoTracker(), (5, 7)
        tr.aid, tr.frame, tr.sent, tr.skins = 1, FRAME, {k}, {k}
        tr.info[k], tr.skin_h[k] = {"h": "a", "parts": {}}, "s"
        out = []
        conn = types.SimpleNamespace(send=out.append, s=None)

        def built(h, skin="s"):
            tr.compare({k})
            self.assertEqual((tr.redo, k in tr.sent), ({k}, True), "the mod keeps the one it has meanwhile")
            f = concurrent.futures.Future()
            f.set_result({"content": ("c.json", 1, {"h": h, "parts": {}}), "skin": ("s.json", {"h": skin})})
            tr._built(conn, 1, k, f, True, True, "auto")
            return [m["type"] for m in out]
        self.assertEqual(built("a"), [])
        self.assertEqual((tr.redo, tr.compared), (set(), set()))
        self.assertEqual(built("b"), ["roads_tile", "roads_skin"])

    def test_a_job_from_before_is_dropped(self):
        tr, k = earthd.roadsmod.GeoTracker(), (5, 7)
        f = tr.futs[k] = concurrent.futures.Future()
        tr.building.add(k)
        tr.compare({k})
        self.assertEqual((tr.invalidated_jobs, tr.redo), ({f}, set()), "not sent yet: built as any tile")


class AreaTest(unittest.TestCase):
    def test_changes_that_meet_go_together(self):
        z, x, y = CELL
        log = []
        for cell, at in ((CELL, (0.0, 0.0)), ((z, x + 1, y), (45.0, 0.0)), ((z, x, y + 1), (500.0, 0.0)),
                         ((z, x + 1, y + 1), None)):
            log.append(lateground.entry(cell, [box(*at)] if at else [], log))
        self.assertEqual(sorted(sorted(c for c, _b, _l in a) for a in lateground.areas(log)),
                         sorted([sorted([CELL, (z, x + 1, y)]), [(z, x, y + 1)], [(z, x + 1, y + 1)]]))
        self.assertEqual(len(lateground.areas(log[1:])), 3, "its partner gone")

    def test_a_change_away_from_the_edge_does_not_chain_the_next_cell(self):
        """Two cells of one road over their edge: one area only when it moved at the edge in both."""
        from test_roads import FRAME as frame
        s, w, n, e = lateground.cell_degrees(CELL)
        z, x, y = CELL
        mid, dx = (s + n) / 2, e - w

        def cell_boxes(cell, lons):
            ex, ny, _ = frame.geodetic_to_enu(np.full(len(lons), mid), np.array(lons), 0.0)
            deck = ("k", np.column_stack([ex, ny]), 5.0, np.array([[0.0, 3.0, 1.0]]))
            none = ([], [], [], [], [], None)
            return lateground.changed_boxes(none, none[:4] + ([deck], None), frame, cell)
        east = (z, x + 1, y)
        for start, chained in ((e, True), (e + dx * 0.04, False)):      # (0.04 cell: ~70 m, in the edge's square)
            log = [lateground.entry(CELL, cell_boxes(CELL, [e - dx * 0.3, e]), [])]
            log.append(lateground.entry(east, cell_boxes(east, [start, start + dx * 0.3]), log))
            self.assertEqual(len(lateground.areas(log)), 1 if chained else 2)


class GeotileWaitsTest(unittest.TestCase):
    def test_waits_for_its_cells_to_be_published(self):
        import geotiles
        s = earthd.Server.__new__(earthd.Server)
        tile = tile_at(0.0, 0.0)
        la, lo = geotiles.centre(*tile)
        cell = tuple(int(v) for v in mapcells.cell_of(la, lo))
        short, done = [], set()
        s.late_short, s.cache_dir = (float("-inf"), frozenset()), "x"
        s.late_scan = lambda: short
        with mock.patch.object(lateground, "LOOK_S", 0.0), \
                mock.patch.object(earthd.plancachemod, "published", lambda p: done):
            self.assertFalse(s.late_waits(("g", *tile)))
            short.append(("c", *cell))
            self.assertTrue(s.late_waits(("g", *tile)))
            s.late_pool = s.mapdata = object()
            s.late_own = s.make_late_pool = None
            self.assertEqual(s.late_build(("g", *tile)), earthd.latework.WAITS, "not a try")
            done.add("%d_%d_%d" % cell)
            self.assertFalse(s.late_waits(("g", *tile)))

    def test_a_short_seat_goes_to_the_late_pool_only_once_published(self):
        s = server()
        cell = tuple(int(v) for v in mapcells.cell_of(*(float(v) for v in FRAME.enu_to_geodetic(0.0, 0.0, 0.0)[:2])))
        s.late_pool, normal = object(), object()
        s.block_pools, s.hm[KEY] = {earthd.LANE_PREFETCH: [normal]}, {"seatComplete": False}
        s.cache_dir, short, done = "x", [], set()
        s.late_scan = lambda: short
        with mock.patch.object(earthd.plancachemod, "published", lambda p: done):
            for cells, published, want in (([], (), s.late_pool), ([cell], (), normal), ([cell], [cell], s.late_pool),
                                           ([(cell[0], cell[1] + 9, cell[2])], (), s.late_pool)):
                short[:] = [("c", *c) for c in cells]
                done.clear()
                done.update("%d_%d_%d" % c for c in published)
                self.assertIs(s.block_pool(KEY, earthd.LANE_PREFETCH, None), want, (cells, published))


if __name__ == "__main__":
    unittest.main()
