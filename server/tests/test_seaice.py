"""seaice: the ice on the lake tiles near the car (message 'sea_ice'): the photo's own colour, all or nothing a tile, sent when it
changed, to a mod that asked."""
import asyncio
import sys
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import earthd  # noqa: E402
import geodesy  # noqa: E402
import revisit  # noqa: E402
import seaice  # noqa: E402
import seatiles  # noqa: E402
import snowcover  # noqa: E402
import test_snowcover  # noqa: E402  (not its classes by name: they would run here again)
from test_snowcover import PLAINS, winter  # noqa: E402

WATER_RGB = (40, 52, 56)        # snowlook/sheet.rs WINTER_WATER
BLOCK_M = 2048.0


def lake(key="L512_0_0_3000", x=300.0, y=200.0, size=512.0):
    return seatiles.Tile(key, x, y, 300.0, size, 0.0, 0.0)


class Sea:
    """SeaCarver's part of it: moving(lat, lon) -> in a river's outline."""
    md = None

    def __init__(self, moving=None):
        self.warm_asked, self.moving, self.absent = 0, moving, False

    def outline_at(self, lat, lon, later=None):
        if self.absent:
            self.warm_asked += 1
            if later is not None:
                later.append((0, 0))
        return np.zeros(np.shape(lat), bool) if self.moving is None else self.moving(lat, lon)


class SheetsOfTilesTest(unittest.TestCase):
    def setUp(self):
        self.frame = geodesy.EnuFrame(*PLAINS)

    def state(self, sc, small, wide, depth=4, age=0):
        """Snow at every height, the lakes' ice in eighths; a wide lake everywhere."""
        sc.set_packs(test_snowcover.LookTest.water_packs(lambda la, lo: np.full(np.broadcast_shapes(la.shape, lo.shape), 240)))
        self.addCleanup(snowcover.set_packs, None)
        rows = tuple((z, 8, depth, 8, depth, age, small, wide) for z in (150, 300, 450))
        sc.set_provider(lambda *_: sc.Field(0.25, uniform=sc.Table(rows, sc.NO_ROAD, 0)))

    def rows(self, lakes, sea=None):
        return seaice.sheets(self.frame, lakes, sea or Sea(), BLOCK_M)

    def photo(self, sc):
        """The block's photo of still water over the tile's middle."""
        size, px = BLOCK_M, 256
        x0 = y0 = -size / 2
        img = np.zeros((px, px, 3), np.uint8)
        img[...] = WATER_RGB
        spec = sc.spec_for_square(self.frame, x0, y0, size)
        out = sc.look(spec, self.frame, x0, y0, size, np.full((65, 65), 300.0), x0, y0, size / 64, None,
                      np.full((px, px), sc.WATER_STILL, np.uint8)).apply(img)
        i, j = int((y0 + size - 200.0) / size * px), int((300.0 - x0) / size * px)
        return out[i, j].astype(int)

    def test_a_sheet_is_what_the_photo_paints(self):
        with winter("real") as sc:
            for ice in (6, 7, 8):
                for depth in (2, 4):
                    for age in (0, 1, 3):
                        self.state(sc, ice, ice, depth, age)
                        (key, *rgb), = self.rows([lake()])
                        self.assertEqual(key, "L512_0_0_3000")
                        self.assertTrue(all(type(v) is int for v in rgb))
                        d = np.abs(np.array(rgb) - self.photo(sc)).max()
                        self.assertLessEqual(d, 2, (ice, depth, age, rgb, self.photo(sc)))

    def test_open_and_thin_ice_stay_water(self):
        with winter("real") as sc:
            for ice in (0, 2, 4):
                self.state(sc, ice, ice)
                self.assertEqual(self.rows([lake()]), [])
            self.state(sc, 8, 0)
            self.assertEqual(self.rows([lake()]), [], "the wide lakes' own ice")
        with winter(on=False):
            self.assertEqual(self.rows([lake()]), [])
        self.assertEqual(self.rows([]), [])

    def test_a_river_s_mouth_stays_water(self):
        east = float(self.frame.enu_to_geodetic(1000.0, 200.0, 0.0)[1])
        with winter("real") as sc:
            self.state(sc, 8, 8)
            two = [lake(), lake("L512_2_0_3000", 1300.0)]
            self.assertEqual([r[0] for r in self.rows(two)], [t.key for t in two])
            got = self.rows(two, Sea(lambda la, lo: np.asarray(lo) > east))
            self.assertEqual([r[0] for r in got], [two[0].key])

    def test_not_known_is_not_open(self):
        with winter("real") as sc:
            self.state(sc, 8, 8)
            sea = Sea()
            sea.absent = True           # (a cell not at hand: SeaCarver.warm)
            self.assertIs(self.rows([lake()], sea), seaice.BUILDING)

            def another(lat, lon):      # (the water plans' thread met one meanwhile, not one of these)
                busy.warm_asked += 1
                return np.zeros(np.shape(lat), bool)
            busy = Sea(another)
            self.assertEqual(len(self.rows([lake()], busy)), 1)
            short = types.SimpleNamespace(short=True)
            with mock.patch.object(sc, "spec_for_square", return_value=short), mock.patch.object(sc, "look") as look:
                self.assertIsNone(self.rows([lake()]))
                look.assert_not_called()        # (it would mark this thread's build as not to be kept)


    def test_a_failed_read_is_no_other_build_s(self):
        """A lake pack read that fails here is said in this thread, where no build is: not of every build running now."""
        def failing(*a, **k):
            revisit.fault()
            return types.SimpleNamespace(short=True)
        build = revisit.begin()
        self.addCleanup(revisit.end, build)
        with winter("real") as sc, mock.patch.object(sc, "spec_for_square", failing), ThreadPoolExecutor(1) as pool:
            self.assertIsNone(pool.submit(self.rows, [lake()]).result())
        self.assertTrue(build.complete)


class ShapeTest(unittest.TestCase):
    def test_the_file_is_what_the_tool_writes(self):
        """The body of a .cdae is packed: its square, normals and material are what cdae.encode is given."""
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        self.addCleanup(sys.path.remove, sys.path[0])
        import make_weather_assets as tool
        name = "bne_ice_sheet.cdae"
        with mock.patch.object(tool, "write_shape") as write:
            tool.ice_sheet()
        (path, P, T, UV, material), _ = write.call_args
        self.assertEqual((Path(path).name, material), (name, "bngEarthIce"))
        self.assertEqual((P.min(0).tolist(), P.max(0).tolist()), ([-.5, -.5, 0], [.5, .5, 0]))
        up = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
        self.assertEqual(up.tolist(), [[0, 0, 1]] * 2, "both triangles face up, half the square each")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), tool.cdae.encode(P, T, uvs=UV, material=material, close=False))


class MessageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.pool = ThreadPoolExecutor(1)
        self.addCleanup(self.pool.shutdown)
        self.out, self.tasks, self.asked = [], [], []
        self.rows = [["L1", 200, 205, 210]]
        layout = types.SimpleNamespace(block=1024)
        self.frame = geodesy.EnuFrame(*PLAINS)
        s = types.SimpleNamespace(snow_gen=0, sea_pool=self.pool, layout=layout, sea=Sea(), dem=None,
                                  anchors={1: types.SimpleNamespace(frame=self.frame)}, grader_for=lambda a: None)
        self.conn = types.SimpleNamespace(s=s, send=self.out.append, spawn=self.spawn)

        def sheets(frame, lakes, sea, level_m):
            self.asked.append([t.key for t in lakes])
            if isinstance(self.rows, Exception):
                raise self.rows
            return self.rows
        for p in (mock.patch.object(seaice, "sheets", sheets), mock.patch.object(seaice, "EVERY_S", 0.0)):
            p.start()
            self.addCleanup(p.stop)
        self.ice = seaice.Sheets(self.conn)

    def spawn(self, coro):
        self.conn.loop = asyncio.get_running_loop()
        self.tasks.append(asyncio.ensure_future(coro))
        return self.tasks[-1]

    async def settle(self):
        while self.tasks:
            await self.tasks.pop(0)

    async def plan(self, *keys, aid=1):
        self.ice.planned(aid, self.frame, [lake(k) for k in keys])
        await self.settle()

    async def pose(self, aid=1):
        self.ice.on_pose(aid)
        await self.settle()

    async def test_sent_when_it_changed(self):
        await self.plan("64_0_0", "L1")
        self.assertEqual(self.asked, [["L1"]], "the lakes' tiles alone, not the sea's")
        self.assertEqual(self.out, [{"type": "sea_ice", "anchorId": 1, "v": 1, "tiles": self.rows}])
        await self.plan("64_0_0", "L1")
        await self.pose()
        self.assertEqual((len(self.asked), len(self.out)), (1, 1), "nothing changed: not even asked")
        self.conn.s.snow_gen += 1           # Server.snow_changed
        await self.pose()
        self.assertEqual((len(self.asked), len(self.out)), (2, 1), "asked, the same rows: not sent")
        self.conn.s.snow_gen += 1
        self.rows = []
        await self.pose()
        self.assertEqual(self.out[1:], [{"type": "sea_ice", "anchorId": 1, "v": 1, "tiles": []}], "a thaw clears them")
        await self.plan("L1", "L2")
        self.assertEqual(len(self.out), 2, "still none")

    async def test_nothing_frozen_sends_nothing(self):
        self.rows = []
        await self.plan("L1")
        self.assertEqual(self.out, [])

    async def test_another_anchor_is_sent_again(self):
        await self.plan("L1")
        await self.pose(aid=2)
        self.assertEqual(len(self.asked), 1, "no plan in that anchor yet")
        await self.plan("L1", aid=2)
        self.assertEqual([m["anchorId"] for m in self.out], [1, 2])

    async def test_back_in_an_anchor_whose_ice_the_mod_dropped(self):
        """The 'sea' of anchor 2 made the mod drop anchor 1's rows, though 2's own never went out."""
        rows = self.rows
        for meanwhile in ("not known", "superseded"):
            self.out.clear()
            await self.plan("L1")
            if meanwhile == "superseded":
                self.ice.planned(2, self.frame, [lake("L1")])
            else:
                self.rows = None
                await self.plan("L1", aid=2)
                self.rows = rows
            self.ice.planned(1, self.frame, [lake("L1")])
            while self.tasks:
                await self.settle()
            self.assertEqual([m["anchorId"] for m in self.out][-1:], [1], meanwhile)
            self.assertEqual(len(self.out), 2 if meanwhile == "not known" else 1, meanwhile)

    async def test_not_known_or_failed_keeps_the_last_and_asks_again(self):
        await self.plan("L1")
        for bad in (None, RuntimeError("no kernel")):
            self.rows = bad
            self.conn.s.snow_gen += 1
            if bad is None:
                await self.pose()
            else:
                with self.assertLogs("earthd.seaice", "WARNING"):
                    await self.pose()
            n = len(self.asked)
            await self.pose()
            self.assertEqual(len(self.asked), n, "not at every pose")
            await self.plan("L1")
            self.assertEqual(len(self.asked), n, "nor at every plan of the same tiles")
            self.ice.at -= seaice.AGAIN_S
            self.rows = [["L1", 200, 205, 210]]
            await self.pose()
            self.assertEqual((len(self.asked), len(self.out)), (n + 1, 1))

    async def test_not_known_other_tiles_ask_at_once(self):
        self.rows = None
        await self.plan("L1")
        await self.plan("L1", "L2")
        self.assertEqual(self.asked, [["L1"], ["L1", "L2"]])

    async def test_cells_being_built_are_asked_for_sooner(self):
        self.rows = seaice.BUILDING
        await self.plan("L1")
        await self.pose()
        self.assertEqual((len(self.asked), self.out), (1, []))
        self.ice.at -= seaice.SOON_S
        self.rows = [["L1", 200, 205, 210]]
        await self.pose()
        self.assertEqual((len(self.asked), len(self.out)), (2, 1))

    async def test_a_download_holds_up_no_water_plan(self):
        """The ice of one place waits for a pack: the next place's water, planned in sea_pool, does not; its ice is asked for
        once, after."""
        go, c = threading.Event(), self.conn
        self.addCleanup(go.set)

        def sheets(frame, lakes, sea, level_m):
            self.asked.append([t.key for t in lakes])
            go.wait(20.0)
            return self.rows
        with mock.patch.object(seaice, "sheets", sheets):
            self.ice.planned(1, self.frame, [lake("L1")])
            while not self.asked:
                await asyncio.sleep(0.01)
            await asyncio.wait_for(c.loop.run_in_executor(c.s.sea_pool, time.monotonic), 5.0)
            for k in ("L2", "L3"):
                self.ice.planned(1, self.frame, [lake(k)])
            go.set()
            await self.settle()
        self.assertEqual(self.asked, [["L1"], ["L3"]])

    async def test_tiles_planned_meanwhile(self):
        self.ice.planned(1, self.frame, [lake("L1")])
        self.ice.planned(1, self.frame, [lake("L2")])
        while self.tasks:
            await self.settle()
        self.assertEqual(self.asked, [["L1"], ["L2"]])
        self.assertEqual(len(self.out), 1, "the rows of tiles gone are not sent")

    async def test_who_gets_it(self):
        with winter("real"), mock.patch.object(seaice.fast, "_ef", types.SimpleNamespace(NEAR_ICE_ABI=1)):
            self.assertIsNone(seaice.begin(self.conn, {}), "an older mod")
            with mock.patch.object(seaice, "ON", False):
                self.assertIsNone(seaice.begin(self.conn, {"seaIce": 1}))
            ice = seaice.begin(self.conn, {"seaIce": 1})
            self.assertIsInstance(ice, seaice.Sheets)
            self.conn.near_ice = self.ice = ice
            await self.plan("L1")
            self.assertIs(seaice.begin(self.conn, {"seaIce": 1}), ice)
            await self.pose()
            self.assertEqual(len(self.out), 2, "said hello again: sent anew")
            with mock.patch.object(seaice.fast, "_ef", types.SimpleNamespace()), self.assertLogs("earthd.seaice", "WARNING"):
                self.assertIsNone(seaice.begin(self.conn, {"seaIce": 1}), "an older native module")
        with winter(on=False):
            self.assertIsNone(seaice.begin(self.conn, {"seaIce": 1}))

    async def test_after_the_water_never_instead(self):
        """Connection.sea_tiles: 'sea', then its ice; with the ice failing 'sea' alone; without a Sheets nothing new."""
        for ice, rows, want in ((True, [["L1", 1, 2, 3]], ["sea", "sea_ice"]), (True, RuntimeError("x"), ["sea"]),
                                (False, [["L1", 1, 2, 3]], ["sea"])):
            self.rows, c = rows, self.conn
            self.out.clear()
            c.sea_busy, c.sea_checked, c.sea_sent, c.loop = False, None, None, asyncio.get_running_loop()
            c.near_ice = seaice.Sheets(c) if ice else None
            with mock.patch.object(earthd.seatilesmod, "plan", return_value=[]), \
                    mock.patch.object(earthd.seatilesmod, "plan_lakes", return_value=[lake("L1")]), \
                    mock.patch.object(earthd.riverlinesmod, "plan", return_value=[]), \
                    mock.patch.object(earthd.seacarvemod, "shore_plan", return_value=[]):
                earthd.Connection.sea_tiles(c, 1, 0.0, 0.0)
                await self.settle()
            self.assertEqual([m["type"] for m in self.out], want)
            n = len(self.asked)
            c.s.snow_gen += 1               # (later poses in the same square: no new plan of the water)
            earthd.Connection.sea_tiles(c, 1, 0.0, 0.0)
            await self.settle()
            self.assertEqual(len(self.asked), n + (want == ["sea", "sea_ice"]), "one that failed waits")


if __name__ == "__main__":
    unittest.main()
