"""Connection.late_refresh: a block built before its cells' lidar came, replaced once with its road geotiles, never near
the car, and not at all when its ground is the same (lateground.py)."""
import asyncio
import concurrent.futures
import sys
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

KEY = (1, 0.0, 0.0)


def tile_at(x, y):
    la, lo, _ = FRAME.enu_to_geodetic(x, y, 0.0)
    return tuple(int(v) for v in geotiles.tile_of(float(la), float(lo)))


HALF = lateground.block_box(KEY, 1024)[2]
AT = (100.5 * earthd.heightmap.SQUARE - HALF,) * 2      # the changed ground, near the block's south-west corner
FAR = (HALF - 100, HALF - 100)                          # ... and a car clear of it, on the block
NEAR = (AT[0] + 60.0, AT[1])


def box(x, y, r=20.0):
    la, lo, _ = FRAME.enu_to_geodetic(np.array([x - r, x + r]), np.array([y - r, y + r]), 0.0)
    return float(la[0]), float(lo[0]), float(la[1]), float(lo[1])


CELL = tuple(int(v) for v in mapcells.cell_of(*(float(v) for v in FRAME.enu_to_geodetic(*AT, 0.0)[:2])))


class LateRefreshTest(unittest.TestCase):
    def setUp(self):
        self.old, self.new = np.zeros((1024, 1024)), np.zeros((1024, 1024))
        self.new[100, 100] = 4.0
        self.builds, self.published, self.on_build = [], [], None
        for p in (mock.patch.object(lateground, "NEAR_S", 0.0), mock.patch.object(lateground, "LOOK_S", 0.0),
                  mock.patch.object(lateground, "REBUILD_S", 0.0),
                  mock.patch.object(lateground, "read_heights",
                                    lambda _p, info: self.old if info["ter"] == "old" else self.new)):
            p.start()
            self.addCleanup(p.stop)

    def server(self, boxes, cell=CELL):
        s = earthd.Server.__new__(earthd.Server)
        s.hm, s.hm_inflight = OrderedDict({KEY: {"ter": "old"}}), {}
        s.hm_committed, s.hm_sent = deque([KEY]), deque([KEY])
        s.late_log, s.late_on = [lateground.entry(cell, boxes, [])], True
        s.late_look_at, s.late_publishing, s.late_rebuild, s.late_making = float("-inf"), None, set(), {}
        s.late_builds = {}
        s.late, s.out_dir, s.layout = None, "", types.SimpleNamespace(block=1024)
        s.anchors, s.connections = {1: types.SimpleNamespace(id=1, frame=FRAME)}, set()
        s.late_publish = self.published.append

        async def repaint(anchor, key, marks=None, why=None):
            self.builds.append(key)
            if self.on_build is not None:
                self.on_build()
            s.hm[key] = {"ter": "new"}
            return s.hm[key]
        s.repaint_terrain = repaint
        return s

    def game(self, s, at):
        c = earthd.Connection.__new__(earthd.Connection)
        c.s, c.loop, c.active, c.pose_aid, c.focus, c.hm_key = s, asyncio.get_running_loop(), 1, 1, at, KEY
        c.late_busy, c.late_held, c.late_tiles, c.late_at = False, None, set(), float("-inf")
        c.roads_busy = c.pads_busy = False
        c.roads = earthd.roadsmod.GeoTracker()
        c.roads.sent = {tile_at(*AT), tile_at(HALF * 3, HALF * 3)}
        c.out, c.asked = [], []
        c.roads.compare = lambda ks: c.asked.extend(ks)
        c.send = lambda m: c.out.append(m["type"])
        c.terrain_msg = lambda key, info: {"ter": info["ter"]}
        s.connections.add(c)
        return c

    async def poses(self, *games, n=8):
        for _ in range(n):
            for c in games:
                c.late_refresh(1, *c.focus)
            for _ in range(100):
                await asyncio.sleep(0.002)
                if not c.s.late_making and c.s.late_publishing is None:
                    break

    def test_not_published_near_then_sent_once_with_its_tiles(self):
        async def go():
            s = self.server([box(*AT)])
            c = self.game(s, NEAR)
            await self.poses(c)
            self.assertEqual((self.published, self.builds, c.out), ([], [], []), "the car is on it")
            c.focus = FAR
            await self.poses(c)
            self.assertEqual(self.published, [{CELL}], "told once")
            self.assertEqual((self.builds, c.out), ([KEY], ["terrain_refresh"]))
            self.assertIn(tile_at(*AT), c.asked, "the road tile with its ground")
            self.assertEqual((s.late_log, s.late_rebuild), ([], set()))
        asyncio.run(go())

    def test_held_when_the_car_came_back(self):
        async def go():
            s = self.server([box(*AT)])
            c = self.game(s, FAR)
            self.on_build = lambda: setattr(c, "focus", NEAR)
            await self.poses(c)
            self.assertEqual((self.builds, c.out, c.asked), ([KEY], [], []), "sent under the car")
            self.assertTrue(earthd.Connection.late_holds(c, KEY), "no other repaint brings it")
            c.focus = FAR
            await self.poses(c)
            self.assertEqual((self.builds, c.out), ([KEY], ["terrain_refresh"]))
            self.assertFalse(earthd.Connection.late_holds(c, KEY))
        asyncio.run(go())

    def test_same_ground_no_block_sent_its_deck_tiles_looked_at(self):
        self.new[100, 100] = 0.05

        async def go():
            c = self.game(self.server([box(*AT)]), FAR)
            await self.poses(c)
            self.assertEqual((self.builds, c.out, c.asked), ([KEY], [], [tile_at(*AT)]))
        asyncio.run(go())

    def test_a_deck_tile_waits_for_the_block_and_the_car(self):
        self.new[100, 100] = 0.0

        async def go():
            s = self.server([box(*AT)])
            c = self.game(s, FAR)
            self.on_build = lambda: (self.assertEqual(c.asked, []), setattr(c, "focus", NEAR))
            await self.poses(c)
            self.assertEqual((self.builds, c.out, c.asked), ([KEY], [], []), "the car is on it")
            c.focus = FAR
            await self.poses(c)
            self.assertEqual((self.builds, c.out, c.asked), ([KEY], [], [tile_at(*AT)]))
        asyncio.run(go())

    def test_a_block_is_built_again_three_times_at_most_while_a_game_is_on_it(self):
        async def go():
            s = self.server([box(*AT)])
            c = self.game(s, FAR)
            for _ in range(5):
                await self.poses(c, n=6)
                s.late_log = s.late_log or [lateground.entry(CELL, [box(*AT)], [])]
            self.assertEqual((len(self.builds), len(self.published)), (3, 3))
            c.hm_key = (1, 9000.0, 0.0)     # (off the block: published, the block built again when it comes back)
            await self.poses(c)
            self.assertEqual((len(self.builds), len(self.published), s.late_rebuild), (3, 4, {KEY}))
            c.hm_key = KEY
            await self.poses(c)
            self.assertEqual((len(self.builds), s.late_rebuild), (4, set()))
        asyncio.run(go())

    def test_not_published_right_after_a_build_of_its_block(self):
        async def go():
            s = self.server([box(*AT)])
            c = self.game(s, FAR)
            await self.poses(c)
            s.late_log = [lateground.entry(CELL, [box(*AT)], [])]
            with mock.patch.object(lateground, "REBUILD_S", 60.0):
                await self.poses(c)
                self.assertEqual(len(self.published), 1)
                s.late_builds[KEY] = (1, earthd.time.monotonic() - 61.0)
                await self.poses(c)
            self.assertEqual((len(self.published), len(self.builds)), (2, 2))
        asyncio.run(go())

    def test_a_game_in_the_menu_holds_nothing_up(self):
        async def go():
            s = self.server([box(*AT)])
            a, b = self.game(s, FAR), self.game(s, NEAR)
            b.active = b.pose_aid = None
            await self.poses(a)
            self.assertEqual(self.published, [], "it has a block and tiles, its place not known")
            b.hm_key = None
            await self.poses(a)
            self.assertEqual(self.published, [], "it has tiles")
            b.roads = earthd.roadsmod.GeoTracker()
            await self.poses(a)
            self.assertEqual((self.published, a.out, b.out), ([{CELL}], ["terrain_refresh"], []))
        asyncio.run(go())

    def test_no_change_published_at_once_nothing_built(self):
        async def go():
            c = self.game(self.server([]), NEAR)
            await self.poses(c)
            self.assertEqual((self.published, self.builds, c.out, c.asked), ([{CELL}], [], [], []))
        asyncio.run(go())

    def test_two_games_one_near_or_nowhere_known(self):
        async def go():
            s = self.server([box(*AT)])
            a, b = self.game(s, FAR), self.game(s, NEAR)
            await self.poses(a, b)
            self.assertEqual(self.published, [], "the other game's car is on it")
            b.focus, b.pose_aid = FAR, None
            await self.poses(a)
            self.assertEqual(self.published, [], "no pose of the other since its anchor's commit")
            b.pose_aid, b.teleport_pending = 1, True
            await self.poses(a)
            b.teleport_pending, b.active = False, None
            await self.poses(a)
            self.assertEqual(self.published, [])
            b.active = 1
            await self.poses(a, b)
            self.assertEqual((self.published, self.builds), ([{CELL}], [KEY]))
            for c in (a, b):
                self.assertEqual(c.out, ["terrain_refresh"], "each game on the block gets it")
                self.assertIn(tile_at(*AT), c.asked)
        asyncio.run(go())

    def test_published_while_the_block_builds_builds_it_once_more(self):
        async def go():
            s = self.server([box(*AT)])
            c = self.game(s, FAR)

            def publish_more():
                self.on_build = None
                earthd.Server.late_mark(s, np.array([box(*AT)]))
            self.on_build = publish_more
            await self.poses(c)
            self.assertEqual(self.builds, [KEY, KEY])
        asyncio.run(go())

    def test_a_failed_publishing_is_tried_again(self):
        async def go():
            s = self.server([box(*AT)])
            c = self.game(s, FAR)

            def fail(cells):
                raise OSError("disk full")
            s.late_publish = fail
            with self.assertLogs("earthd", "ERROR"):
                await self.poses(c, n=1)
            self.assertEqual(len(s.late_log), 1)
            s.late_publish, s.late_look_at = self.published.append, float("-inf")
            await self.poses(c)
            self.assertEqual((self.published, c.out), ([{CELL}], ["terrain_refresh"]))
        asyncio.run(go())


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

    def test_near(self):
        b = np.array([box(0.0, 0.0)])
        for x, y, want in ((0.0, 0.0, True), (415.0, 0.0, True), (425.0, 0.0, False), (0.0, -425.0, False)):
            la, lo, _ = FRAME.enu_to_geodetic(x, y, 0.0)
            self.assertIs(lateground.near(b, float(la), float(lo), 400.0), want, (x, y))
        date = np.array([[10.0, 179.99, 10.01, 180.0]])
        self.assertTrue(lateground.near(date, 10.0, -179.999, 400.0))
        self.assertFalse(lateground.near(date, 10.0, -179.99, 400.0))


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
            self.assertIsNone(s.late_build(("g", *tile)), "not a try")
            done.add("%d_%d_%d" % cell)
            self.assertFalse(s.late_waits(("g", *tile)))


if __name__ == "__main__":
    unittest.main()
