"""Saved areas (areas.py, native areacover.rs): the box checks and the deterministic plan, the estimate, the list's
store (resume after a restart, pause / resume / delete), the download thread's gates (never while the live pools are
busy or a teleport waits, a refused request tried again, a host's daily share used up: waiting for tomorrow), the pins
(cache keys in a saved area) and netfetch's PREDOWNLOAD_SHARE. No network: stub producers."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import areas  # noqa: E402
import fast  # noqa: E402
import netfetch  # noqa: E402
import pacer  # noqa: E402

BOX = (39.27, -76.62, 39.30, -76.58)        # ~3.4 km x 3.3 km round Baltimore's harbour (a benchmark place)
ROUTE = ([39.2834, 39.2900, 39.3000, 39.3076], [-76.5934, -76.6000, -76.6100, -76.6157])  # ~4 km through it


class StubDem:
    def __init__(self):
        self.have, self.got = set(), []
        self.fail = None

    def has(self, z, x, y):
        return (z, x, y) in self.have

    def _path(self, src, z, x, y):
        return __file__                 # (every tile is there once had)

    def predownload(self, z, x, y):
        if self.fail is not None:
            e, self.fail = self.fail, None
            raise e
        self.got.append((z, x, y))
        self.have.add((z, x, y))
        return True


class StubMapData:
    def __init__(self):
        self.have, self.got = set(), []

    def has(self, key, layer):
        return (tuple(key), layer) in self.have

    def predownload(self, key, layer):
        self.got.append((tuple(key), layer))
        self.have.add((tuple(key), layer))
        return True


class StubCache:
    def __init__(self, cap=20e9, keys=()):
        self.cap = cap
        self.ready = True
        self.pinned = None
        self.pinned_bytes = None
        self._sizes = [(k, 1000) for k in keys]

    def sizes(self, keys=None):
        return list(self._sizes)


class StubServer:
    def __init__(self, cap=20e9, keys=()):
        self.dem = StubDem()
        self.mapdata = StubMapData()
        self.imagery = None
        self.net = netfetch.Fetcher(offline=True)
        self.cache = StubCache(cap, keys)
        self.busy = False
        self.connections = []

    def live_busy(self):
        return self.busy

    # the world phase (earthd.Server.geo_prebuilt / prebuild_geo): a geotile's content "built" once
    built = None

    def geo_prebuilt(self, gx, gy):
        return f"k{gx}_{gy}" if self.built is not None and (gx, gy) in self.built else None

    def prebuild_geo(self, gx, gy):
        if self.built is None:
            self.built = set()
        self.built.add((gx, gy))
        self.prebuilds = getattr(self, "prebuilds", 0) + 1
        return f"k{gx}_{gy}"

    def driving(self):
        return False


def wait_for(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def areas_ended():
    """The areas' threads are gone (Windows cannot remove a folder a thread still writes into)."""
    for t in threading.enumerate():
        if t.name.startswith(("areas", "presave")) and t is not threading.current_thread():
            t.join(10)


class AreasTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(areas_ended)         # (after the areas are closed, before the folder goes)
        import revisit
        import roadz            # (a Server sets both for the process: put back, the later tests' own)
        self.addCleanup(setattr, roadz, "PROVIDER", roadz.PROVIDER)
        self.addCleanup(setattr, revisit, "CACHE_DIR", revisit.CACHE_DIR)
        for name, v in (("IDLE_WAIT_S", 0.02), ("DEFER_WAIT_S", 0.01), ("STATUS_S", 0.0)):
            p = mock.patch.object(areas, name, v)
            p.start()
            self.addCleanup(p.stop)

    def make(self, server=None, start=False):
        s = server or StubServer()
        a = areas.Areas(self.tmp.name, s)
        if start:
            a.start()
            self.addCleanup(a.close)
        return a, s

    def test_boxes(self):
        self.assertEqual(areas.check_box(*BOX), BOX)
        for bad in ((10, 0, 9, 1), (0, 10, 1, 9), (-86, 0, -84, 1), (0, 179.9, 1, 180.5), ("a", 0, 1, 1),
                    (float("nan"), 0, 1, 1), (0, 0, 1e-4, 1e-4)):
            with self.assertRaises(ValueError, msg=bad):
                areas.check_box(*bad)
        with self.assertRaisesRegex(ValueError, "square miles"):
            areas.check_box(39.0, -77.0, 40.0, -76.0)             # ~9,600 km2
        self.assertAlmostEqual(fast._ef.area_km2(*BOX), 11.4, delta=0.5)

    def test_plan_is_deterministic_and_ordered(self):
        a, _ = self.make()
        steps = a.steps(BOX)
        self.assertEqual(steps, a.steps(BOX))
        kinds = [st[0] for st in steps]
        self.assertEqual(kinds, sorted(kinds, key=["cell", "dem", "img"].index), "cells, then DEM, then imagery")
        cells = {st[1:4] for st in steps if st[0] == "cell"}
        core = fast._ef.area_tiles(*BOX, 14, 0)
        self.assertEqual(len(cells), len(fast._ef.area_tiles(*BOX, 14, areas.CELL_RING)))
        self.assertTrue({(14, x, y) for x, y in core} <= cells)
        layers = {st[4] for st in steps if st[0] == "cell"}
        self.assertEqual(layers, set(areas.area_layers()))
        dz = {st[1] for st in steps if st[0] == "dem"}
        self.assertTrue(set(areas.DEM_ZOOMS_FAR) <= dz)
        self.assertEqual(len({st[4] for st in steps if st[0] == "img"}), len(areas.IMG_STEPS))

    def test_estimate_counts_what_is_missing(self):
        a, s = self.make()
        p = a.plan(*BOX)
        self.assertTrue(p["ok"], p)
        self.assertGreater(p["downloadBytes"], 0)
        self.assertEqual(p["hosts"][0][0] in ("tiles.mapterhorn.com", "overturemaps-us-west-2.s3.us-west-2.amazonaws.com"),
                         True)
        # everything on disk: nothing to download
        for st in a.steps(BOX):
            if st[0] == "dem":
                s.dem.have.add(st[1:])
            elif st[0] == "cell":
                s.mapdata.have.add((st[1:4], st[4]))
        p2 = a.plan(*BOX)
        self.assertEqual((p2["downloadBytes"], p2["hosts"]), (0, []))
        self.assertFalse(a.plan(10, 0, 9, 1)["ok"])

    def test_add_download_resume_and_delete(self):
        a, s = self.make(start=True)
        ok, aid = a.add(*BOX, name="Harbour")
        self.assertTrue(ok, aid)
        self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done"))
        n_cells = sum(1 for st in a.steps(BOX) if st[0] == "cell")
        self.assertEqual(len(s.mapdata.got), n_cells)
        m = a.message()["areas"][0]
        self.assertEqual((m["name"], m["done"], m["total"]), ("Harbour", len(a.steps(BOX)), len(a.steps(BOX))))
        # the job is its mode's phases ("data": the downloads; "world": them, then the road geotiles: test_world_mode)
        self.assertEqual(m["mode"], "data")
        self.assertEqual(a.steps(BOX, "data"), a.phase_steps("data", BOX))
        self.assertEqual(a.steps(BOX, "world"), a.phase_steps("data", BOX) + a.phase_steps("world", BOX))
        with self.assertRaises(ValueError):
            a.phase_steps("nope", BOX)
        import json
        with open(os.path.join(self.tmp.name, areas.SUBDIR, areas.STORE)) as f:
            self.assertEqual(json.load(f)["areas"][0]["mode"], "data")
        a.close()
        # a restart: the list comes back, the done area is not walked again
        b, s2 = self.make(server=s, start=True)
        self.assertEqual(b.message()["areas"][0]["state"], "done")
        # resume: the plan walked again, nothing fetched (all on disk)
        before = len(s.dem.got)
        self.assertTrue(b.command(aid, "resume"))
        self.assertTrue(wait_for(lambda: b.message()["areas"][0]["state"] == "done"))
        self.assertEqual(len(s.dem.got), before)
        self.assertTrue(b.command(aid, "delete"))
        self.assertEqual(b.message()["areas"], [])
        self.assertFalse(b.command(aid, "pause"))
        self.assertFalse(b.command("x", "explode"))

    def test_a_stopped_server_resumes_where_it_left_off(self):
        s = StubServer()
        a, _ = self.make(server=s)
        ok, aid = a.add(*BOX)
        steps = a.steps(BOX)
        half = steps[: len(steps) // 2]
        for st in half:                     # (half of it downloaded before the restart)
            if st[0] == "dem":
                s.dem.have.add(st[1:])
            elif st[0] == "cell":
                s.mapdata.have.add((st[1:4], st[4]))
        b, _ = self.make(server=s, start=True)
        self.assertTrue(wait_for(lambda: b.message()["areas"][0]["state"] == "done"))
        fetched = len(s.dem.got) + len(s.mapdata.got)
        self.assertEqual(fetched, sum(1 for st in steps[len(half):] if st[0] in ("dem", "cell")))

    def test_gates_hold_the_downloads(self):
        s = StubServer()
        s.busy = True
        a, _ = self.make(server=s, start=True)
        a.add(*BOX)
        time.sleep(0.3)
        self.assertEqual(s.mapdata.got, [], "nothing while the live pools are busy")
        pacer.foreground_begin()
        try:
            s.busy = False
            time.sleep(0.3)
            self.assertEqual(s.mapdata.got, [], "nothing while a teleport's first block is built")
        finally:
            pacer.foreground_end()
        self.assertTrue(wait_for(lambda: len(s.mapdata.got) > 0))
        self.assertTrue(a.command(a.message()["areas"][0]["id"], "pause"))
        time.sleep(0.1)
        n = len(s.mapdata.got) + len(s.dem.got)
        time.sleep(0.2)
        self.assertEqual(len(s.mapdata.got) + len(s.dem.got), n, "paused: no more downloads")

    def test_items_failing_every_pass_end_as_unavailable(self):
        """GitHub #917: a DEM tile no host has failed every pass, and the area stood at 99 % all night (a pass every
        half hour). After MAX_FAILED_PASSES passes in a row the area is done, the tile counted unavailable; a restart
        keeps the note (a done area has no Resume button: the note says to Pre-cache again)."""
        s = StubServer()
        bad = next(st[1:] for st in areas.Areas(self.tmp.name, s).steps(BOX) if st[0] == "dem")
        real = s.dem.predownload

        def predownload(z, x, y):
            if (z, x, y) == bad:
                raise OSError("404 from every host")
            return real(z, x, y)
        s.dem.predownload = predownload
        with mock.patch.object(areas, "PASS_RETRY_S", 0.0):
            a, _ = self.make(server=s, start=True)
            ok, aid = a.add(*BOX)
            self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done"))
        m = a.message()["areas"][0]
        self.assertEqual(m["done"], m["total"])
        self.assertIn("1 items unavailable", m["msg"])
        a.close()
        b, _ = self.make(server=s)
        self.assertIn("unavailable", b.message()["areas"][0]["msg"], "the note survives a restart")
        self.assertTrue(b.command(aid, "resume"))
        self.assertEqual(b.areas[0]["failedPasses"], 0, "Resume: new tries")
        self.assertEqual(b.message()["areas"][0]["msg"], "")

    def test_unavailable_items_are_asked_again_when_the_player_asks(self):
        """Not at a server's start, nor in the run a held area gets when the game closes: it is done, else every close
        would start another run. Once more in a run the player starts, and after an update."""
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
        import launcher
        s, tries, stamp = StubServer(), [], ["v"]
        s.fast_precache = lambda on: None
        bad = next(st[1:] for st in areas.Areas(self.tmp.name, s).steps(BOX) if st[0] == "dem")
        real = s.dem.predownload

        def predownload(*k):
            if k == bad:
                tries.append(k)
                raise OSError("404 from every host")
            return real(*k)
        s.dem.predownload = predownload

        def run(asked=None):
            """A server's start, with the game (None) or without; until the areas are looked at and nothing is left."""
            n = len(tries)
            a, _ = self.make(server=s)
            if asked is not None:
                a.only = mock.Mock(asked=asked, may_start=lambda: True, take=lambda x: None)
            a.start()

            def over():
                with a.lock:
                    x = a.areas[0]
                    return x.get("_checked") if x["complete"] else a.waits(x)
            self.assertTrue(wait_for(over), a.areas[0])
            a.close()
            return len(tries) - n
        with mock.patch.object(areas, "PASS_RETRY_S", 0.0), \
                mock.patch.object(areas.Areas, "validity", lambda self, a: stamp[0]):
            self.make(server=s)[0].add(*BOX, name="Held", hold=True)
            self.assertEqual(run(), 0)
            self.assertEqual(launcher.held_areas(self.tmp.name), ["Held"])
            self.assertEqual(run(asked=False), areas.MAX_FAILED_PASSES)
            for _ in range(2):
                self.assertEqual(run(), 0)
                self.assertEqual(launcher.held_areas(self.tmp.name), [], "no run at the next close")
                self.assertEqual(run(asked=False), 0)
            self.assertEqual(run(asked=True), 1)
            stamp[0] = "w"              # (an update)
            run()
            self.assertEqual(launcher.held_areas(self.tmp.name), ["Held"])
            self.assertEqual(run(asked=False), areas.MAX_FAILED_PASSES)
            self.assertEqual(launcher.held_areas(self.tmp.name), [])
            s.dem.predownload = real
            run(asked=True)
        self.assertEqual(self.make(server=s)[0].message()["areas"][0]["msg"], "", "had now: the note is gone")

    def test_archive_blocks_pinned_by_one_thread(self):
        """os.replace as Windows does it: refused while another thread is at the file. Every step of a fast pass goes well
        and every block is pinned."""
        import decisions
        s = StubServer()
        s.cache_dir, s.grading = self.tmp.name, True
        s.mapdata.versions = lambda: {"v": 1}
        s.fast_precache = lambda on: None
        replace, busy, refused = os.replace, threading.Lock(), [2]

        def windows(a, b):
            if os.path.basename(b) != decisions.PINS:
                return replace(a, b)
            if refused[0] or not busy.acquire(blocking=False):
                refused[0] = max(0, refused[0] - 1)
                raise PermissionError(13, "Access is denied", b)
            try:
                time.sleep(0.002)
                replace(a, b)
            finally:
                busy.release()
        box = (39.0, -76.9, 39.4, -76.3)
        with mock.patch.object(os, "replace", windows), mock.patch.object(areas, "PIN_WAIT_S", 0.001), \
                mock.patch.object(decisions, "enabled", return_value=True), \
                mock.patch.object(decisions, "vkey", return_value=("vk", b"")), \
                mock.patch.object(decisions, "region_block_present", return_value=False), \
                mock.patch.object(decisions.Store, "manifest", return_value=None):
            a, _ = self.make(server=s)
            blocks = [st[2:4] for st in a.steps(box) if st[0] == "dec"]
            self.assertGreater(len(blocks), 20)
            a.start()
            self.addCleanup(a.close)
            a.add(*box, fast=True)
            self.assertTrue(wait_for(lambda: a.areas[0]["complete"], 60), a.areas[0])
        self.assertEqual((a.areas[0]["failedPasses"], a.areas[0]["unavailable"]), (0, 0))
        with open(os.path.join(self.tmp.name, decisions.SUBDIR, decisions.PINS), encoding="utf-8") as f:
            self.assertEqual({tuple(r[:2]) for r in json.load(f)["vk"]}, set(blocks))

    def test_refused_requests_wait_and_budgets_wait_for_tomorrow(self):
        s = StubServer()
        for st in areas.Areas(self.tmp.name, s).steps(BOX):     # (only the DEM left to fetch)
            if st[0] == "cell":
                s.mapdata.have.add((st[1:4], st[4]))
        s.dem.fail = netfetch.Deferred("bucket low")
        a, _ = self.make(server=s, start=True)
        a.add(*BOX)
        self.assertTrue(wait_for(lambda: len(s.dem.got) > 3), "a refused request is tried again")
        s.dem.fail = netfetch.BudgetExceeded("past 50 %", host="tiles.mapterhorn.com")
        self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] in ("waiting", "done")))
        m = a.message()["areas"][0]
        if m["state"] == "waiting":
            self.assertIn("tomorrow", m["msg"])
            self.assertIn("tiles.mapterhorn.com", m["msg"])

    def test_pins_and_room(self):
        keys = ["dem/mapterhorn/0.0.13/16/18823/24979.webp", "dem/mapterhorn/0.0.13/16/1/1.webp", "mapdata/raw/x.blk"]
        s = StubServer(cap=20e9, keys=keys)
        a, _ = self.make(server=s, start=True)
        self.assertEqual(s.cache.pinned, a.pinned)
        self.assertEqual(a.pinned(keys), [False, False, False], "no saved areas: nothing pinned")
        a.add(*BOX)
        self.assertEqual(a.pinned(keys), [True, False, False])
        a.count_pinned()
        self.assertEqual((a.pinned_bytes, s.cache.pinned_bytes), (1000, 1000))
        self.assertEqual(a.message()["pinnedBytes"], 1000)
        # a small cache: an area that would pin more than PIN_SHARE of it is refused
        small, _ = areas.Areas(os.path.join(self.tmp.name, "b"), StubServer(cap=1e6)), None
        ok, why = small.add(*BOX)
        self.assertFalse(ok)
        self.assertIn("not enough room", why)
        # no cache cap (0: no limit): the area must fit in the disk's free space less the cache's reserve
        import collections
        du = collections.namedtuple("du", "total used free")
        for free, want in ((2.5e9, False), (500e9, True)):
            srv = StubServer(cap=0)
            srv.cache.root, srv.cache.disk_usage = self.tmp.name, lambda _root, f=free: du(1000e9, 0, f)
            nocap = areas.Areas(os.path.join(self.tmp.name, f"c{int(free)}"), srv)
            ok, why = nocap.add(*BOX)
            self.assertEqual(ok, want, why)
            if not ok:
                self.assertIn("disk", why)

    def test_routes(self):
        # a corridor: the route's points and a half width; its plan walks the corridor's tiles in order along it
        lats, lons = list(ROUTE[0]), list(ROUTE[1])
        self.assertEqual(areas.check_route(lats, lons, 800), (lats, lons, 800.0))
        for bad in (([39.0], [-76.6], 800), (lats, lons[:1], 800), (lats, lons, 50), (lats, lons, 9000),
                    ([39.0, 99.0], lons, 800), ([39.0, float("nan")], lons, 800), (lats, lons, "x")):
            with self.assertRaises(ValueError, msg=bad):
                areas.check_route(*bad)
        with self.assertRaisesRegex(ValueError, "square miles"):
            areas.check_route([30.0, 45.0], [-100.0, -80.0], 5000)     # ~2,400 km long, 10 km wide
        a, s = self.make(server=StubServer(cap=20e9, keys=["dem/mapterhorn/0.0.13/16/18823/24979.webp",
                                                           "dem/mapterhorn/0.0.13/16/1/1.webp"]), start=True)
        route = {"lat": lats, "lon": lons, "half": 800.0}
        box = areas.route_bounds(route)
        steps = a.steps(box, route=route)
        self.assertEqual(steps, a.steps(box, route=route))
        self.assertEqual([st[0] for st in steps], sorted((st[0] for st in steps), key=["cell", "dem", "img"].index))
        cells = [st[1:4] for st in steps if st[0] == "cell"]
        ring = (2 * areas.CELL_RING + 1) ** 2      # (the start's ring tiles share its place along the route)
        self.assertIn((14,) + fast._ef.corridor_tiles(lats[:1], lons[:1], 0.0, 14, 0)[0][:2],
                      list(dict.fromkeys(cells))[:ring], "the route's start first")
        # a corridor has fewer cells than its bounds' box (the route is diagonal)
        self.assertLess(len(set(cells)), len(fast._ef.area_tiles(*box, 14, areas.CELL_RING)))
        p = a.plan_route(lats, lons, 800)
        self.assertTrue(p["ok"], p)
        self.assertAlmostEqual(p["km"], fast._ef.corridor_size(lats, lons, 800)[0] / 1000, delta=0.01)
        self.assertFalse(a.plan_route(lats[:1], lons[:1], 800)["ok"])
        ok, aid = a.add_route(lats, lons, 800, name="Commute")
        self.assertTrue(ok, aid)
        self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done"))
        m = a.message()["areas"][0]
        self.assertEqual((m["name"], m["total"]), ("Commute", len(steps)))
        self.assertEqual(m["route"][0], [round(lats[0], 6), round(lons[0], 6)])
        self.assertEqual(m["route"][-1], [round(lats[-1], 6), round(lons[-1], 6)])
        # pins: a key under the corridor's cells, not one far off; a DEM tile containing them (an ancestor) too
        x, y = fast._ef.corridor_tiles(lats[:1], lons[:1], 0.0, 16, 0)[0][:2]
        self.assertEqual(a.pinned([f"dem/mapterhorn/0.0.13/16/{x}/{y}.webp", "dem/mapterhorn/0.0.13/16/1/1.webp",
                                   f"dem/mapterhorn/0.0.13/10/{x >> 6}/{y >> 6}.webp", f"dem/mapterhorn/16/{x}/{y}.webp",
                                   "mapdata/raw/x.blk"]),
                         [True, False, True, False, False])
        a.close()
        # the store keeps the route
        b, _ = self.make(server=s)
        self.assertEqual(b.areas[0]["route"], route)
        self.assertEqual(b.message()["areas"][0]["state"], "done")
        self.assertFalse(b.add_route(lats, lons, 20, "")[0])

    def test_world_mode(self):
        # "world": the downloads, then every road geotile's content built ahead (z17 tiles of the box), listed in
        # <id>.world (pinned_world), none built twice
        a, s = self.make(start=True)
        p = a.plan(*BOX, mode="world")
        self.assertTrue(p["ok"], p)
        n17 = len(fast._ef.area_tiles(*BOX, areas.WORLD_Z, 0))
        self.assertEqual((p["worldTiles"], p["worldMissing"]), (n17, n17))
        self.assertGreater(p["diskBytes"], a.plan(*BOX)["diskBytes"] + 0.9 * n17 * areas.WORLD_TILE_BYTES - 1)
        self.assertEqual(a.plan(*BOX)["worldTiles"], 0, "data only: no world tiles")
        self.assertFalse(a.plan(*BOX, mode="nope")["ok"])
        ok, aid = a.add(*BOX, name="Harbour", mode="world")
        self.assertTrue(ok, aid)
        self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done"))
        self.assertEqual(s.prebuilds, n17)
        self.assertEqual(a.message()["areas"][0]["mode"], "world")
        self.assertEqual(len(areas.pinned_world(self.tmp.name)), n17)
        a.close()
        b, _ = self.make(server=s, start=True)          # a restart: done, nothing built again
        self.assertTrue(b.command(aid, "resume"))
        self.assertTrue(wait_for(lambda: b.message()["areas"][0]["state"] == "done"))
        self.assertEqual(s.prebuilds, n17)
        self.assertEqual(len(areas.pinned_world(self.tmp.name)), n17, "the list rewritten, the same keys")
        # a route can build its world too; too large an area cannot
        lats, lons = list(ROUTE[0]), list(ROUTE[1])
        self.assertGreater(b.plan_route(lats, lons, 800, "world")["worldTiles"], 0)
        with mock.patch.object(areas, "MAX_WORLD_KM2", 1.0):
            self.assertIn("too large", b.plan(*BOX, mode="world")["error"])
        self.assertTrue(b.command(aid, "delete"))
        self.assertEqual(areas.pinned_world(self.tmp.name), set(), "deleted: unpinned")

    def test_world_mode_fetches_the_gas_stations_cells_first(self):
        # a geotile's gas stations read OpenStreetMap's fuel cells from the cache only and fault the build while one
        # is missing (gasstations.tile_sites): the world phase fetches them before its geotiles
        class FuelMapData(StubMapData):
            def __init__(self):
                super().__init__()
                self.fuel = set()

            def osm_fuel_cached(self, key):
                return [] if tuple(key) in self.fuel else None

            def osm_fuel_fetch(self, key, kind="prefetch"):
                self.fuel.add(tuple(key))
                return []

        s = StubServer()
        s.mapdata = FuelMapData()
        s.gas_stations = True
        a, _ = self.make(server=s, start=True)
        steps = a.phase_steps("world", BOX)
        fuel = [st for st in steps if st[0] == "fuel"]
        self.assertTrue(fuel)
        kinds = [st[0] for st in steps if st[0] in ("lidar", "fuel", "geo")]
        self.assertEqual(kinds, sorted(kinds, key=["lidar", "fuel", "geo"].index), "fuel before the geotiles")
        ok, aid = a.add(*BOX, mode="world")
        self.assertTrue(ok, aid)
        self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done"))
        self.assertEqual({tuple(st[1:]) for st in fuel}, s.mapdata.fuel)

    def test_precache_gaps_wait_restores_the_live_values(self):
        # a world build may wait for its lidar; live play's short wait must be back after it
        import roadz
        old = roadz.LIDAR_GAPS_WAIT_S, roadz.LIDAR_GAPS_SLOW_WAIT_S
        with roadz.precache_gaps_wait(7.0):
            self.assertEqual((roadz.LIDAR_GAPS_WAIT_S, roadz.LIDAR_GAPS_SLOW_WAIT_S), (7.0, 7.0))
        self.assertEqual((roadz.LIDAR_GAPS_WAIT_S, roadz.LIDAR_GAPS_SLOW_WAIT_S), old)

    def test_fast_mode(self):
        # Tann2019 2026-11-05: "instead of an hour for the route i want it to be done in minutes, use all my cores,
        # pause the game physics": the gates go (the game is paused), a phase's steps run at once, the world's
        # geotiles only after every download; the server's side (its own road processes, every core) on meanwhile
        class SlowDem(StubDem):
            def __init__(self):
                super().__init__()
                self.lock, self.now, self.most = threading.Lock(), 0, 0

            def predownload(self, z, x, y):
                with self.lock:
                    self.now += 1
                    self.most = max(self.most, self.now)
                time.sleep(0.01)
                with self.lock:
                    self.now -= 1
                return super().predownload(z, x, y)

        s = StubServer()
        s.dem = SlowDem()
        s.busy = True                       # (live pools busy and the player driving: both ignored in fast mode)
        s.driving = lambda: True
        calls = []
        s.fast_precache = calls.append
        order = []
        build = s.prebuild_geo
        s.prebuild_geo = lambda gx, gy: (order.append(("geo", len(s.dem.got) + len(s.mapdata.got))), build(gx, gy))[1]
        a, _ = self.make(server=s, start=True)
        ok, aid = a.add(*BOX, mode="world", fast=True)
        self.assertTrue(ok, aid)
        self.assertEqual(a.message()["fast"], aid)
        self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done", 30.0))
        downloads = sum(1 for st in a.steps(BOX) if st[0] in ("dem", "cell"))
        self.assertEqual(len(s.dem.got) + len(s.mapdata.got), downloads, "every download, though busy and driving")
        self.assertGreater(s.dem.most, 4, "the steps at once")
        self.assertTrue(order and all(n == downloads for _, n in order), "the world's geotiles after the downloads")
        self.assertTrue(wait_for(lambda: a.message()["fast"] == ""), "fast mode ends with the area done")
        self.assertEqual((calls[0], calls[-1]), (True, False))
        # fast, then slow / pause / delete: fast mode ends; a done area cannot be made fast
        self.assertFalse(a.command(aid, "fast"))
        s.busy = True                       # (a box not on disk, held by the busy gate while slow)
        ok, b2 = a.add(BOX[0] + 0.1, BOX[1], BOX[2] + 0.1, BOX[3])
        self.assertTrue(ok, b2)
        self.assertTrue(a.command(b2, "fast"))
        self.assertEqual(a.message()["fast"], b2)
        self.assertTrue(a.command(b2, "slow"))
        self.assertEqual(a.message()["fast"], "")
        self.assertTrue(a.command(b2, "fast"))
        self.assertTrue(a.command(b2, "delete"))
        self.assertEqual(a.message()["fast"], "")
        self.assertIs(calls[-1], False)

    def test_world_mode_reads_the_road_lidar_first(self):
        # the road builds wait only seconds for the lidar: without it on disk a cold area stored no geotile at all
        # (downtown Portland, 2026-10-31: 0 of 72, every pass until a restart)
        class Provider:
            def __init__(self):
                self.have, self.read, self.fail = set(), [], 0

            def lidar_wanted(self, key):
                return key[1] % 2 == 0          # (only some cells lie in lidar's country)

            def lidar_sources(self, key):
                return ["lidar"] if self.lidar_wanted(key) else []

            def lidar_on_disk(self, key):
                return tuple(key) in self.have

            def lines(self, src, key):
                self.read.append((src, tuple(key)))
                if self.fail:
                    self.fail -= 1
                    return None
                self.have.add(tuple(key))
                return object()

        prov = Provider()
        with mock.patch.object(areas.roadz, "PROVIDER", prov):
            a, s = self.make(start=True)
            steps = a.phase_steps("world", BOX)
            lidar = [st for st in steps if st[0] == "lidar"]
            self.assertTrue(lidar)
            self.assertTrue(all(st[2] % 2 == 0 for st in lidar), "only where it is wanted")
            self.assertEqual(steps[:len(lidar)], lidar, "before every geotile")
            self.assertEqual(a.phase_steps("data", BOX), a.steps(BOX), "data areas read none")
            prov.fail = 1                       # one failed read: the area says so, the next pass reads it
            with mock.patch.object(areas, "PASS_RETRY_S", 0.5):     # (the note stands this long: at 0.01 s a slow machine missed it)
                ok, aid = a.add(*BOX, name="Harbour", mode="world")
                self.assertTrue(ok, aid)
                self.assertTrue(wait_for(lambda: "1 items failed" in a.message()["areas"][0]["msg"]))
                time.sleep(0.6)
                a.wake.set()
                self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done"))
            self.assertEqual({("lidar", st[1:]) for st in lidar}, {(src, k) for src, k in prov.read})
            self.assertEqual(len(prov.read), len(lidar) + 1, "each read once, the failed one twice")
            a.close()

    # --- GitHub #1573 -------------------------------------------------------------------------------
    def test_a_done_area_from_another_version_is_walked_again(self):
        """A route done on 1.9.1 kept its done flag on 1.10, though its road cells were in a folder 1.10 no longer
        reads: never pre-cached again, driving it downloaded and built everything. A done area's stamp (validity: the
        code key, the cells' folders, ...) is this server's or the area is walked again: what is on disk counted, the
        rest fetched, its imagery squares' list dropped; the same stamp next start: nothing walked."""
        s = StubServer()
        os.makedirs(os.path.join(self.tmp.name, areas.SUBDIR))
        with open(os.path.join(self.tmp.name, areas.SUBDIR, areas.STORE), "w") as f:
            json.dump({"v": 1, "next": 2, "areas": [{"id": "a1", "name": "Grenoble", "s": BOX[0], "w": BOX[1],
                                                     "n": BOX[2], "e": BOX[3], "created": 1.0, "paused": False,
                                                     "complete": True, "total": 99, "diskBytes": 1, "mode": "data"}]},
                      f)
        done = os.path.join(self.tmp.name, areas.SUBDIR, "a1.done")
        with open(done, "w") as f:
            f.write("13/1/2/17\n")
        a, _ = self.make(server=s)
        self.assertEqual(a.message()["areas"][0]["state"], "done", "as stored, until the thread looks")
        a.start()
        self.addCleanup(a.close)
        self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done" and s.mapdata.got))
        n_cells = sum(1 for st in a.steps(BOX) if st[0] == "cell")
        self.assertEqual(len(s.mapdata.got), n_cells, "the missing cells fetched")
        self.assertEqual(a.areas[0]["valid"], a.validity(a.areas[0]))
        self.assertNotIn("13/1/2/17", a._done_set("a1"), "the old imagery squares' list dropped: looked at again")
        a.close()
        got = len(s.mapdata.got) + len(s.dem.got)
        b, _ = self.make(server=s, start=True)
        self.assertTrue(wait_for(lambda: b.areas[0].get("_checked")))
        self.assertEqual(b.message()["areas"][0]["state"], "done")
        self.assertEqual(len(s.mapdata.got) + len(s.dem.got), got, "the same stamp: not walked again")
        # another code key (an update): walked again, nothing missing, done again
        b.close()
        import revisit
        with mock.patch.object(revisit, "code_key", return_value="another build"):
            c, _ = self.make(server=s)
            self.assertNotEqual(c.validity(c.areas[0]), c.areas[0]["valid"])
            self.assertTrue(c.recheck())
            self.assertEqual(c.message()["areas"][0]["state"], "queued")
            self.assertIn("checking again", c.message()["areas"][0]["msg"])

    def test_an_undecided_stamp_rechecks_later(self):
        """A stamp not decided yet (Mapterhorn's file list not had, no code key): the done area is left as it is
        and looked at again later, never walked for it; decided, it is compared then."""
        s = StubServer()
        a, _ = self.make(server=s)
        a.areas.append({"id": "a1", "name": "x", "route": None, "s": BOX[0], "w": BOX[1], "n": BOX[2], "e": BOX[3],
                        "created": 1.0, "paused": False, "complete": True, "total": 9, "diskBytes": 1, "done": 9,
                        "state": "done", "msg": "", "retry_at": 0.0, "mode": "data", "valid": "old"})
        s.dem._coverage = lambda: None          # (a DEM with a file list it cannot have now)
        self.assertIsNone(a.validity(a.areas[0]))
        self.assertFalse(a.recheck(), "not decided: asked again later")
        self.assertEqual(a.areas[0]["state"], "done")
        import revisit
        with mock.patch.object(revisit, "code_key", side_effect=OSError("no source")):
            del s.dem._coverage
            self.assertIsNone(a.validity(a.areas[0]))
            self.assertFalse(a.recheck())
        self.assertTrue(a.recheck())
        self.assertEqual(a.areas[0]["state"], "queued", "decided and another: walked again")

    def test_validity_keys_the_cells_folders_and_the_plan_inputs(self):
        """The stamp changes with where a layer's cells live (a layer version, the map source's format, ...) and
        with the area's plan inputs (the imagery chain, the DEM zooms under it from Mapterhorn's file list), never
        with the mode's world settings (checked by the geotiles' own keys at each pass); deterministic."""
        import dem as demmod
        import mapdata as mapdatamod
        with tempfile.TemporaryDirectory() as d:
            md = mapdatamod.MapData(d, fetcher=netfetch.Fetcher(offline=True))
            self.addCleanup(md.close)
            s = StubServer()
            s.mapdata = md
            a = areas.Areas(self.tmp.name, s)
            area = {"id": "a1", "s": BOX[0], "w": BOX[1], "n": BOX[2], "e": BOX[3], "route": None, "mode": "data"}
            v = a.validity(area)
            self.assertEqual(v, a.validity(dict(area)))
            with mock.patch.object(demmod.mtrelease, "MT_CDN_RELEASE", "0.0.14"):
                self.assertNotEqual(a.validity(area), v)
            with mock.patch.dict(mapdatamod.LAYER_VERSIONS, {"roads": mapdatamod.LAYER_VERSIONS.get("roads", 0) + 1}):
                self.assertNotEqual(a.validity(area), v)
            self.assertNotEqual(a.validity(dict(area, mode="world")), v)
            w = a.validity(dict(area, mode="world"))
            s.world_signature = lambda: {"buildings": True}
            self.assertEqual(a.validity(dict(area, mode="world")), w, "no settings in it")
            s.imagery = mock.Mock(chain=(mock.Mock(), ))
            s.imagery.chain[0].name = "eox2016"
            self.assertNotEqual(a.validity(area), v, "the imagery chain")
            s.imagery = None
            x6, y6 = fast._ef.area_tiles(*BOX, 6, 0)[0]
            s.dem._coverage = lambda: {(x6, y6): demmod.GLOBAL_ZOOM + 4}
            self.assertNotEqual(a.validity(area), v, "Mapterhorn's deeper tiles there")

    def test_the_stamp_is_the_one_the_pass_was_planned_with(self):
        """The stamp stored when an area is done is the one taken before its walk was planned (a setting changed
        meanwhile: not stamped with values its data was not fetched under)."""
        a, s = self.make()
        state = {"setting": "at the start"}
        a.validity = lambda area: state["setting"]
        real = a.steps

        def steps(*args, **kw):         # (a setting changes once the pass's walk is planned)
            out = real(*args, **kw)
            if threading.current_thread().name == "areas":
                state["setting"] = "changed meanwhile"
            return out
        a.steps = steps
        ok, aid = a.add(*BOX)
        a.start()
        self.addCleanup(a.close)
        self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done"))
        self.assertEqual(a.areas[0]["valid"], "at the start")

    def test_validity_is_the_same_across_starts_and_before_the_settings(self):
        """A world area's stamp is the same for two fresh servers, and before and after the mod's settings came (its
        switches: gas stations, German junction signs, town signs, road wear): a stamp with them walked every done
        world area at every start (Codex review)."""
        import earthd
        import mapdata as mapdatamod
        from test_server import FakeDem
        area = {"id": "a1", "s": BOX[0], "w": BOX[1], "n": BOX[2], "e": BOX[3], "route": None, "mode": "world"}
        got = []
        for n in range(2):
            root = os.path.join(self.tmp.name, f"srv{n}")
            cache = os.path.join(self.tmp.name, "cache")
            srv = earthd.Server(root, cache, tile_workers=1, imagery=None, near_visual="terrain")
            srv.dem = FakeDem()
            srv.mapdata = mapdatamod.MapData(cache, fetcher=netfetch.Fetcher(offline=True))
            self.addCleanup(srv.mapdata.close)
            a = areas.Areas(self.tmp.name, srv)
            got.append(a.validity(area))
            srv.set_gas_stations(not srv.gas_stations)
            srv.set_dej(True)
            srv.set_towns(True)
            srv.set_road_wear("full")
            got.append(a.validity(area))
        self.assertIsNotNone(got[0])
        self.assertEqual(len(set(got)), 1, got)

    def test_osm_road_tags_are_steps_of_their_own(self):
        """The roads cells' OSM tag tiles (joined at the roads' decode) were fetched beside the cell and not waited
        for: a tag host down left the cell done without them. A step of their own per roads cell: one that cannot be
        had is short (asked again later), done once on disk."""
        s = StubServer()
        tags = {"disk": set(), "fail": RuntimeError("OpenStreetMap road tags (osmtags shards) not reachable now")}

        def on_disk(key):
            return tuple(key) in tags["disk"]

        def predownload(key):
            if tags["fail"] is not None:
                raise tags["fail"]
            tags["disk"].add(tuple(key))
        s.mapdata.osm_tags_on_disk, s.mapdata.osm_tags_predownload = on_disk, predownload
        a, _ = self.make(server=s)
        steps = a.steps(BOX)
        ot = [st for st in steps if st[0] == "osmtags"]
        self.assertEqual(sorted(st[1:4] for st in ot), sorted({st[1:4] for st in steps if st[0] == "cell"}))
        with mock.patch.object(areas, "PASS_RETRY_S", 1e6), mock.patch.object(areas, "PASS_RETRY_MIN_S", 1e6):
            a.start()
            a.add(*BOX)
            self.assertTrue(wait_for(lambda: "short" in a.message()["areas"][0]["msg"]))
            a.close()
        self.assertIn("OpenStreetMap road tags: OpenStreetMap road tags (osmtags shards) not reachable now",
                      a.message()["areas"][0]["msg"])
        tags["fail"] = None
        with mock.patch.object(areas, "PASS_RETRY_S", 0.0):
            b, _ = self.make(server=s, start=True)
            self.assertTrue(wait_for(lambda: b.message()["areas"][0]["state"] == "done"))
        self.assertEqual(b.message()["areas"][0]["msg"], "")
        self.assertEqual(len(tags["disk"]), len(ot))

    def test_the_estimate_counts_each_kind(self):
        """France's measured buildings and the road tags missing are counted under their own names (not as fuel)."""
        s = StubServer()
        s.mapdata.osm_tags_on_disk = lambda key: False
        s.mapdata.osm_tags_predownload = lambda key: None

        class Src:
            def wanted(self, key):
                return True

            def on_disk(self, key):
                return False
        s.mapdata.bdtopo = Src()
        a, _ = self.make(server=s)
        steps = a.steps(BOX)
        p = a.plan(*BOX)
        n = sum(1 for st in steps if st[0] in ("cell", "dem", "osmtags", "bdtopo"))
        self.assertEqual(p["missing"], n)
        self.assertIn(["data.geopf.fr#ign_wfs", sum(1 for st in steps if st[0] == "bdtopo"), 0.0],
                      [[h, r, round(d, 1)] for h, r, d in p["hosts"]])


    def test_failed_passes_say_why_and_back_off(self):
        """Overture's tiles down (a circuit open) failed every cell of a route, and the area showed "queued" for
        half an hour with no word of why. The note names the commonest reason and the next try; the next pass comes
        after PASS_RETRY_MIN_S, 3x as long after each failed pass in a row, at most PASS_RETRY_S."""
        s = StubServer()
        for st in areas.Areas(self.tmp.name, s).steps(BOX):
            if st[0] == "dem":
                s.dem.have.add(st[1:4])

        def down(key, layer):
            raise netfetch.HostUnavailable("circuit open", "https://tiles.overturemaps.org/x", "tiles.overturemaps.org")
        s.mapdata.predownload = down
        a, _ = self.make(server=s, start=True)
        a.add(*BOX)
        self.assertTrue(wait_for(lambda: a.message()["areas"][0]["msg"].startswith(
            f"{sum(1 for st in a.steps(BOX) if st[0] == 'cell')} items failed")))
        m = a.message()["areas"][0]
        self.assertEqual(m["state"], "queued")
        self.assertIn("tiles.overturemaps.org not answering", m["msg"])
        self.assertIn("trying again in 2 min", m["msg"])
        self.assertAlmostEqual(a.areas[0]["retry_at"] - time.monotonic(), areas.PASS_RETRY_MIN_S, delta=5.0)
        self.assertEqual([areas.pass_retry_s(n) for n in (1, 2, 3, 9)],
                         [areas.PASS_RETRY_MIN_S, 3 * areas.PASS_RETRY_MIN_S, 9 * areas.PASS_RETRY_MIN_S,
                          areas.PASS_RETRY_S])

    def test_refused_steps_say_what_they_wait_for(self):
        """A step refused again and again (no spare requests) names the host it waits for while it waits."""
        s = StubServer()
        for st in areas.Areas(self.tmp.name, s).steps(BOX):
            if st[0] == "cell":
                s.mapdata.have.add((st[1:4], st[4]))
        hold = threading.Event()
        real = s.dem.predownload

        def busy(z, x, y):
            if not hold.is_set():
                raise netfetch.Deferred("no spare tokens", "https://tiles.mapterhorn.com/x", "tiles.mapterhorn.com")
            return real(z, x, y)
        s.dem.predownload = busy
        with mock.patch.object(areas, "DEFER_WAIT_S", 0.05):
            a, _ = self.make(server=s, start=True)
            a.add(*BOX)
            self.assertTrue(wait_for(lambda: "tiles.mapterhorn.com busy" in a.message()["areas"][0]["msg"]))
            hold.set()
            self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done"))
        self.assertEqual(a.message()["areas"][0]["msg"], "")

    def test_a_fallback_cell_is_short_and_asked_again(self):
        """A cell stored from its source's fallback (MapData.predownload "fallback": Overture's tiles down, the
        parquet files' cell) counts done but short: the area asks for it again later and, after MAX_FAILED_PASSES,
        is done with the note."""
        s = StubServer()
        for st in areas.Areas(self.tmp.name, s).steps(BOX):
            if st[0] == "dem":
                s.dem.have.add(st[1:4])
        s.mapdata.predownload = lambda key, layer: "fallback" if layer == "roads" else True
        with mock.patch.object(areas, "PASS_RETRY_S", 1e6), mock.patch.object(areas, "PASS_RETRY_MIN_S", 1e6):
            a, _ = self.make(server=s, start=True)
            a.add(*BOX)
            self.assertTrue(wait_for(lambda: "short" in a.message()["areas"][0]["msg"]))
            m = a.message()["areas"][0]
            self.assertEqual(m["state"], "queued")
            self.assertEqual(m["done"], m["total"], "short cells count as done")
            self.assertIn("map data from the fallback (roads)", m["msg"])
            a.close()
        with mock.patch.object(areas, "PASS_RETRY_S", 0.0):
            b, _ = self.make(server=s, start=True)
            self.assertTrue(wait_for(lambda: b.message()["areas"][0]["state"] == "done"))
        self.assertIn("unavailable (map data from the fallback (roads)", b.message()["areas"][0]["msg"])

    def test_frances_measured_buildings_are_steps_of_their_own(self):
        """France's measured buildings (IGN BD TOPO) were asked inside the buildings cell's step, at a kind the WFS's
        policy refused, and that never told the area. Now a step of their own per buildings cell there: one that
        cannot be had is short (the cell's map data stored, the area asks again later), a refusal that passes is
        waited for as any; done once they are on disk."""
        s = StubServer()

        class Src:
            def __init__(self):
                self.disk, self.calls, self.fail = set(), [], netfetch.PolicyDenied("no", "u", "data.geopf.fr#ign_wfs")

            def wanted(self, key):
                return True

            def on_disk(self, key):
                return tuple(key) in self.disk

            def load(self, key, kind="demand", raise_errors=False):
                self.calls.append((tuple(key), kind, raise_errors))
                if self.fail is not None:
                    raise self.fail
                self.disk.add(tuple(key))
        s.mapdata.bdtopo = src = Src()
        a, _ = self.make(server=s)
        steps = a.steps(BOX)
        bd = [st for st in steps if st[0] == "bdtopo"]
        cells = sorted({st[1:4] for st in steps if st[0] == "cell"})
        self.assertEqual(sorted(st[1:4] for st in bd), cells, "one per buildings cell")
        self.assertGreater(steps.index(bd[0]), max(i for i, st in enumerate(steps) if st[0] == "cell"))
        with mock.patch.object(areas, "PASS_RETRY_S", 1e6), mock.patch.object(areas, "PASS_RETRY_MIN_S", 1e6):
            a.start()
            a.add(*BOX)
            self.assertTrue(wait_for(lambda: "short" in a.message()["areas"][0]["msg"]))
            a.close()
        m = a.message()["areas"][0]
        self.assertIn("France's measured buildings: data.geopf.fr#ign_wfs not allowed ahead of play", m["msg"])
        self.assertEqual({(c[1], c[2]) for c in src.calls}, {("predownload", True)})
        self.assertEqual(len(s.mapdata.got), sum(1 for st in steps if st[0] == "cell"), "the cells' data stored")
        src.fail = None
        with mock.patch.object(areas, "PASS_RETRY_S", 0.0):
            b, _ = self.make(server=s, start=True)
            self.assertTrue(wait_for(lambda: b.message()["areas"][0]["state"] == "done"))
        self.assertEqual(b.message()["areas"][0]["msg"], "")
        self.assertEqual(src.disk, set(cells))

    def test_hong_kongs_street_lamps_are_steps_of_their_own(self):
        """Hong Kong's street lamp records (hklamps, the world tiles' lamps) were asked inside the infrastructure cell's
        step, which GitHub #1573 took out for France's: a step per cell there, after the cells, short when the host
        refuses (the cell's map data stored, asked again later), counted by the estimate under the CSDI host."""
        s = StubServer()

        class Src:
            def __init__(self):
                self.disk, self.calls, self.fail = set(), [], netfetch.HostUnavailable("down", "u", "portal.csdi.gov.hk")

            def wanted(self, key):
                return True

            def on_disk(self, key):
                return tuple(key) in self.disk

            def load(self, key, kind="demand", raise_errors=False):
                self.calls.append((tuple(key), kind, raise_errors))
                if self.fail is not None:
                    raise self.fail
                self.disk.add(tuple(key))
        s.mapdata.hklamps = src = Src()
        a, _ = self.make(server=s)
        steps = a.steps(BOX)
        hk = [st for st in steps if st[0] == "hklamps"]
        cells = sorted({st[1:4] for st in steps if st[0] == "cell"})
        self.assertEqual(sorted(st[1:4] for st in hk), cells, "one per cell")
        self.assertGreater(steps.index(hk[0]), max(i for i, st in enumerate(steps) if st[0] == "cell"))
        p = a.plan(*BOX)
        self.assertEqual(p["missing"], sum(1 for st in steps if st[0] in ("cell", "dem", "hklamps")))
        self.assertIn("portal.csdi.gov.hk", [h[0] for h in p["hosts"]])
        with mock.patch.object(areas, "PASS_RETRY_S", 1e6), mock.patch.object(areas, "PASS_RETRY_MIN_S", 1e6):
            a.start()
            a.add(*BOX)
            self.assertTrue(wait_for(lambda: "short" in a.message()["areas"][0]["msg"]))
            a.close()
        self.assertIn("Hong Kong's street lamps", a.message()["areas"][0]["msg"])
        self.assertEqual({(c[1], c[2]) for c in src.calls}, {("predownload", True)})
        src.fail = None
        with mock.patch.object(areas, "PASS_RETRY_S", 0.0):
            b, _ = self.make(server=s, start=True)
            self.assertTrue(wait_for(lambda: b.message()["areas"][0]["state"] == "done"))
        self.assertEqual(b.message()["areas"][0]["msg"], "")
        self.assertEqual(src.disk, set(cells))

    def test_hong_kongs_measured_buildings_are_steps_of_their_own_as_frances_are(self):
        """The Lands Department's heights (hkbuildings.py) follow bdtopo's flow: a step per buildings cell in Hong Kong,
        counted under its own name and host in the estimate; one that cannot be had is short (the cell's map data
        stored, asked again later) and done once the records are on disk."""
        s = StubServer()

        class Src:
            def __init__(self):
                self.disk, self.calls = set(), []
                self.fail = netfetch.HostUnavailable("down", "u", "portal.csdi.gov.hk")

            def wanted(self, key):
                return True

            def on_disk(self, key):
                return tuple(key) in self.disk

            def load(self, key, kind="demand", raise_errors=False):
                self.calls.append((tuple(key), kind, raise_errors))
                if self.fail is not None:
                    raise self.fail
                self.disk.add(tuple(key))
        s.mapdata.hkbuildings = src = Src()
        a, _ = self.make(server=s)
        steps = a.steps(BOX)
        hk = [st for st in steps if st[0] == "hkbuildings"]
        cells = sorted({st[1:4] for st in steps if st[0] == "cell"})
        self.assertEqual(sorted(st[1:4] for st in hk), cells, "one per buildings cell")
        p = a.plan(*BOX)
        self.assertEqual(p["missing"], sum(1 for st in steps if st[0] in ("cell", "dem", "hkbuildings")))
        self.assertIn(["portal.csdi.gov.hk", len(hk)], [[h, r] for h, r, _d in p["hosts"]])
        with mock.patch.object(areas, "PASS_RETRY_S", 1e6), mock.patch.object(areas, "PASS_RETRY_MIN_S", 1e6):
            a.start()
            a.add(*BOX)
            self.assertTrue(wait_for(lambda: "short" in a.message()["areas"][0]["msg"]))
            a.close()
        self.assertIn("Hong Kong's measured buildings:", a.message()["areas"][0]["msg"])
        self.assertEqual({(c[1], c[2]) for c in src.calls}, {("predownload", True)})
        self.assertEqual(len(s.mapdata.got), sum(1 for st in steps if st[0] == "cell"), "the cells' data stored")
        src.fail = None
        with mock.patch.object(areas, "PASS_RETRY_S", 0.0):
            b, _ = self.make(server=s, start=True)
            self.assertTrue(wait_for(lambda: b.message()["areas"][0]["state"] == "done"))
        self.assertEqual(src.disk, set(cells))

    def test_hkbuildings_load_says_why_for_a_saved_area(self):
        """hkbuildings.Source.load(raise_errors=True) raises the request's error (the area's note says why); without
        it None as before; on_disk tells a kept record set (an empty one too) without reading it."""
        import hkbuildings
        import mapcells

        class Down:
            def get(self, url, **kw):
                raise netfetch.HostUnavailable("down", url, "portal.csdi.gov.hk")
        with tempfile.TemporaryDirectory() as d:
            src = hkbuildings.Source(d, Down())
            key = mapcells.cell_of(22.2967, 114.2696)       # (in Hong Kong)
            self.assertTrue(src.wanted(key))
            with netfetch.stale_ok(True):
                self.assertIsNone(src.load(key, "predownload"))
                with self.assertRaises(netfetch.HostUnavailable):
                    src.load(key, "predownload", raise_errors=True)
            self.assertFalse(src.on_disk(key))

    def test_the_stamp_names_both_measured_buildings_folders(self):
        import mapdata as mapdatamod
        with tempfile.TemporaryDirectory() as d:
            md = mapdatamod.MapData(d, fetcher=netfetch.Fetcher(offline=True))
            self.addCleanup(md.close)
            s = StubServer()
            s.mapdata = md
            a = areas.Areas(self.tmp.name, s)
            area = {"id": "a1", "s": BOX[0], "w": BOX[1], "n": BOX[2], "e": BOX[3], "route": None, "mode": "data"}
            v = a.validity(area)
            self.assertIsNotNone(v)
            md.hkbuildings.dir = os.path.join(d, "hkbuildings", "v2")
            self.assertNotEqual(a.validity(area), v)

    def test_a_queued_area_says_what_it_waits_for(self):
        """One area downloads at a time: one queued behind another says so, and a running one held by live play
        says that (GitHub #1573: "Queued" and nothing else)."""
        s = StubServer()
        s.busy = True
        a, _ = self.make(server=s, start=True)
        a.add(*BOX, name="Grenoble")
        self.assertTrue(wait_for(lambda: a.current == a.areas[0]["id"]))
        a.add(*BOX, name="Crans-Montana")
        self.assertTrue(wait_for(lambda: a.message()["areas"][0]["msg"] == "paused while the world round the car loads"))
        self.assertEqual(a.message()["areas"][1]["state"], "queued")
        self.assertEqual(a.message()["areas"][1]["msg"], "waiting for Grenoble (one at a time)")
        s.busy = False
        self.assertTrue(wait_for(lambda: all(m["state"] == "done" for m in a.message()["areas"])))
        self.assertEqual([m["msg"] for m in a.message()["areas"]], ["", ""])

    def test_a_damaged_store_is_no_list(self):
        os.makedirs(os.path.join(self.tmp.name, areas.SUBDIR))
        with open(os.path.join(self.tmp.name, areas.SUBDIR, areas.STORE), "w") as f:
            f.write("{not json")
        a, _ = self.make()
        self.assertEqual(a.message()["areas"], [])
        ok, aid = a.add(*BOX)
        self.assertTrue(ok)


def _unpinned():
    import dem as demmod
    return demmod.Unpinned("no pinned Mapterhorn tile for 0.0.13", "https://tiles.mapterhorn.com/12/1/2.webp",
                           "tiles.mapterhorn.com")


def _busy():
    return netfetch.Deferred("no spare tokens", "https://tiles.mapterhorn.com/12/1/2.webp", "tiles.mapterhorn.com")


class UnpinnedStepTest(unittest.TestCase):
    """GitHub #1627: a fast pre-cache stood near 80 %. dem.Unpinned (only the unversioned Mapterhorn endpoint has the
    tile; a download ahead never reads it) is a netfetch.Deferred, and _step asked it again as a busy host's:
    FAST_DEFER_TRIES x FAST_DEFER_S (a minute) a tile on every fast thread, every pass. Asking again at once cannot
    change it: the step fails at once (one call a pass), the pass builds the rest and ends, the next pass asks again,
    and after MAX_FAILED_PASSES the tiles are unavailable. A real Deferred (a busy host) still waits as before."""
    setUp = AreasTest.setUp
    make = AreasTest.make

    def _server(self, err, n_bad=3):
        s = StubServer()
        steps = areas.Areas(self.tmp.name, s).steps(BOX)
        dems = [st[1:4] for st in steps if st[0] == "dem"]
        self.assertGreater(len(dems), n_bad)
        bad = set(dems[::len(dems) // n_bad][:n_bad])
        calls = {}
        lock = threading.Lock()
        real = s.dem.predownload

        def predownload(z, x, y):
            with lock:
                calls[(z, x, y)] = calls.get((z, x, y), 0) + 1
            if (z, x, y) in bad:
                raise err()
            return real(z, x, y)
        s.dem.predownload = predownload
        return s, steps, bad, calls

    def _first_pass(self, s, fast):
        if fast:
            s.fast_precache = lambda on: None
        a, _ = self.make(server=s, start=True)
        ok, aid = a.add(*BOX, fast=fast)
        self.assertTrue(ok, aid)
        self.assertTrue(wait_for(lambda: a.areas[0].get("failedPasses", 0) == 1, 30.0), a.message())
        return a

    def _check_skipped_once(self, a, s, steps, bad, calls):
        m = a.message()["areas"][0]
        self.assertEqual({k: calls[k] for k in bad}, {k: 1 for k in bad}, "an Unpinned tile is asked once a pass")
        dems = [st[1:4] for st in steps if st[0] == "dem"]
        self.assertEqual(sorted(calls), sorted(dems), "every DEM step asked")
        self.assertTrue(all(n == 1 for n in calls.values()))
        self.assertEqual(m["state"], "queued")
        self.assertEqual(m["done"], m["total"] - len(bad), "every step that can be had is done")
        self.assertEqual(len(s.mapdata.got), sum(1 for st in steps if st[0] == "cell"))
        self.assertIn(f"{len(bad)} items failed (tiles.mapterhorn.com unpinned (read during play only))", m["msg"])
        self.assertTrue(all(not s.dem.has(*k) for k in bad), "a skipped tile is not marked present")
        self.assertFalse(a.areas[0]["complete"])

    def test_unpinned_is_not_retried_fast(self):
        s, steps, bad, calls = self._server(_unpinned)
        with mock.patch.object(areas, "FAST_DEFER_S", 0.0):     # (the old loop: 240 calls a tile at once)
            a = self._first_pass(s, fast=True)
        self._check_skipped_once(a, s, steps, bad, calls)
        self.assertEqual(a.message()["fast"], "", "fast mode ends with the pass")

    def test_unpinned_is_not_retried_slow(self):
        s, steps, bad, calls = self._server(_unpinned)
        a = self._first_pass(s, fast=False)
        self._check_skipped_once(a, s, steps, bad, calls)
        dems = [st[1:4] for st in steps if st[0] == "dem"]
        self.assertEqual(s.dem.got, [k for k in dems if k not in bad], "the others in the plan's order, once each")

    def test_unpinned_tiles_end_unavailable(self):
        s, steps, bad, calls = self._server(_unpinned)
        with mock.patch.object(areas, "PASS_RETRY_S", 0.0), mock.patch.object(areas, "FAST_DEFER_S", 0.0):
            s.fast_precache = lambda on: None
            a, _ = self.make(server=s, start=True)
            a.add(*BOX, fast=True)
            self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done", 30.0), a.message())
        m = a.message()["areas"][0]
        self.assertEqual({k: calls[k] for k in bad}, {k: areas.MAX_FAILED_PASSES for k in bad}, "once a pass")
        self.assertTrue(all(n == 1 for k, n in calls.items() if k not in bad), "the others had in the first pass")
        self.assertEqual(a.areas[0]["unavailable"], len(bad))
        self.assertIn(f"{len(bad)} items unavailable (tiles.mapterhorn.com unpinned", m["msg"])
        self.assertTrue(all(not s.dem.has(*k) for k in bad))

    def _busy_first_pass(self, fast, tries):
        s, steps, bad, calls = self._server(_busy)
        with mock.patch.object(areas, "FAST_DEFER_S", 0.0):
            a = self._first_pass(s, fast=fast)
        self.assertEqual({k: calls[k] for k in bad}, {k: tries for k in bad}, "a busy host: asked as before")
        m = a.message()["areas"][0]
        self.assertEqual(m["done"], m["total"] - len(bad))
        self.assertIn("tiles.mapterhorn.com busy", m["msg"])

    def test_a_busy_host_still_waits_fast(self):
        self._busy_first_pass(True, areas.FAST_DEFER_TRIES)

    def test_a_busy_host_still_waits_slow(self):
        self._busy_first_pass(False, areas.DEFER_TRIES)

    def test_a_buildable_area_is_walked_as_before(self):
        s = StubServer()
        steps = areas.Areas(self.tmp.name, s).steps(BOX)
        a, _ = self.make(server=s, start=True)
        a.add(*BOX)
        self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done"))
        m = a.message()["areas"][0]
        self.assertEqual((m["done"], m["msg"], a.areas[0]["failedPasses"], a.areas[0]["unavailable"]),
                         (m["total"], "", 0, 0))
        self.assertEqual(s.dem.got, [st[1:4] for st in steps if st[0] == "dem"])
        self.assertEqual(s.mapdata.got, [(st[1:4], st[4]) for st in steps if st[0] == "cell"])

    def test_the_real_unpinned_skips_but_faults_no_build(self):
        """dem's own: a Deferred (netfetch.FetchError faults no build for one, so a guess's never spoils a live build's
        keep), with retry_soon False and its own reason; a busy host's Deferred keeps the old ones."""
        import dem as demmod
        import revisit
        from test_dem import TileSetFetcher
        with tempfile.TemporaryDirectory() as root, mock.patch.object(demmod.mtrelease, "MT_CDN_RELEASE", None):
            reader = demmod.Dem(root, fetcher=TileSetFetcher(lambda z, x, y: True))
            with revisit.scope() as build:
                with self.assertRaises(demmod.Unpinned) as got:
                    reader.predownload(11, 1, 3)
                for kind in ("prefetch", "background"):
                    with self.assertRaises(demmod.Unpinned):
                        reader._download(demmod.MAPTERHORN, 11, 1, 3, kind=kind)
            self.assertTrue(build.complete, build.why_not())
            self.assertFalse(reader.has(11, 1, 3))
        err = got.exception
        self.assertIsInstance(err, netfetch.Deferred)
        self.assertIs(err.retry_soon, False)
        self.assertEqual(areas.reason(err), "tiles.mapterhorn.com unpinned (read during play only)")
        self.assertIsNone(getattr(_busy(), "retry_soon", None))
        self.assertEqual(areas.reason(_busy()), "tiles.mapterhorn.com busy")


class ProducerHooksTest(unittest.TestCase):
    """The producers' download-ahead entry points: the imagery chain for a square (lazy sources and hosts without
    offline use left out and named), a DEM tile and a map data cell layer stored without being loaded."""

    def test_imagery_sources_for_a_square(self):
        import imagery
        with tempfile.TemporaryDirectory() as d:
            im = imagery.Imagery(d, ["virginia", "naip", "usgs", "eox2016"], fetcher=netfetch.Fetcher(offline=True))
            excluded = set()
            got = list(im.predownload_sources(13, 2353, 3122, 17, fetch_probes=False, excluded=excluded))
            # NAIP (lazy: only fetched while driving otherwise) at z17: 16 x 16 under the z13 square; USGS at z16 (its
            # deepest): 8 x 8; then EOX at z14: 2 x 2
            self.assertEqual([(s.name, len(k), k[0][1]) for s, k in got],
                             [("naip", 256, 17), ("usgs", 64, 16), ("eox2016", 4, 14)])
            self.assertEqual(excluded, {"virginia"}, "a regional service: no bulk downloads")
            key = got[1][1][0]
            self.assertFalse(im.on_disk_or_missing(key))
            jpg, miss = im._paths(*key)
            os.makedirs(os.path.dirname(miss), exist_ok=True)
            open(miss, "wb").close()
            self.assertTrue(im.on_disk_or_missing(key))
            self.assertFalse(im.on_disk(key))

    def test_dem_tile_ahead(self):
        import dem as demmod
        from test_netfetch import fetcher
        f, _, _, tr = fetcher({"mapterhorn": [(200, {}, b"RIFF\x00\x00\x00\x00WEBPVP8 tile", 0.0)]})
        # (the DEM packs off: with BNGE_DEM_CDN set the packs' index.bin was asked too, 2 calls; tq287)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(demmod, "ENDPOINT_RELEASE", demmod.MT_RELEASE), \
                mock.patch.object(demmod.mtrelease, "MT_CDN_RELEASE", None):
            dm = demmod.Dem(d, fetcher=f)
            self.assertTrue(dm.predownload(12, 1176, 1561))
            self.assertTrue(dm.has(12, 1176, 1561))
            self.assertFalse(dm.predownload(12, 1176, 1561), "on disk: nothing asked")
            self.assertEqual(len(tr.calls), 1)

    def test_osm_road_tags_ahead(self):
        """MapData.osm_tags_predownload / osm_tags_on_disk: the run's tag shard tile at "predownload"; the shards in use
        but unreachable now is an error (the area's cell short), not done; none in use for the run (the Layercake
        file): nothing to fetch, done; the tile on disk only once this process knows the build's manifest."""
        import mapcells
        import mapdata as mapdatamod
        import osmtagshards
        with tempfile.TemporaryDirectory() as d:
            md = mapdatamod.MapData(d, fetcher=netfetch.Fetcher(offline=True))
            self.addCleanup(md.close)
            key = mapcells.CellKey(14, 4705, 6244)
            sh = mock.Mock(LABEL="osmtags shards")
            md._osm_shards = lambda: sh
            sh.build_in_use.return_value = ""
            md.osm_tags_predownload(key)
            self.assertTrue(md.osm_tags_on_disk(key))
            sh.tile.assert_not_called()
            sh.build_in_use.return_value = "2026-11-23"
            sh.tile.side_effect = osmtagshards.NotInUse("unreachable a moment ago")
            with self.assertRaises(RuntimeError):
                md.osm_tags_predownload(key)
            self.assertEqual(sh.tile.call_args[0][1], "predownload")
            sh.tile.side_effect = netfetch.Deferred("busy", "u", "h")
            with self.assertRaises(netfetch.Deferred):
                md.osm_tags_predownload(key)
            sh.tile.side_effect = None
            md.osm_tags_predownload(key)
            sh.on_disk.return_value = False
            self.assertFalse(md.osm_tags_on_disk(key))
            sh.on_disk.assert_called_with("2026-11-23", key)
            sh.build_in_use.return_value = None             # (not known yet: not on disk)
            self.assertFalse(md.osm_tags_on_disk(key))
            # the shards' own test of the tile file (the run's build, its manifest's zoom)
            real = osmtagshards.TagShards.__new__(osmtagshards.TagShards)
            real._lock = threading.Lock()
            real._man = None
            real.pages = mock.Mock(dir=d)
            self.assertFalse(real.on_disk("b1", key), "no manifest read yet")
            real._man = ("b1", {"zoom": 10})
            p = os.path.join(real._dir("b1"), "tiles", f"{key.x >> 4}_{key.y >> 4}.otg")
            self.assertFalse(real.on_disk("b1", key))
            os.makedirs(os.path.dirname(p))
            open(p, "wb").close()
            self.assertTrue(real.on_disk("b1", key))
            self.assertFalse(real.on_disk("b2", key), "another build")

    def test_map_data_cell_ahead(self):
        import numpy as np
        import mapcells
        import mapdata as mapdatamod
        with tempfile.TemporaryDirectory() as d:
            md = mapdatamod.MapData(d, fetcher=netfetch.Fetcher(offline=True))
            key = mapcells.CellKey(14, 4705, 6244)
            with mock.patch.object(md, "_build", return_value={"x": np.zeros(3)}) as b:
                self.assertTrue(md.predownload(key, "water"))
                self.assertEqual(b.call_args[0][2], "predownload")
                self.assertTrue(md.has(key, "water"))
                self.assertFalse(md.predownload(key, "water"))
                self.assertEqual(b.call_count, 1)
            self.assertFalse(os.path.exists(os.path.join(d, "mapdata-mirror")), "not loaded or mirrored")


import test_server  # noqa: E402


class AreaMessagesTest(test_server.ServerHarness):
    """area_plan / area_add / area_cmd through a session, answered with area_plan_result and areas (the list after
    hello, and the add's result); without saved areas (no cache) an error."""

    def test_area_session(self):
        self.hello()
        self.c.send({"type": "area_plan", "id": 1, "s": BOX[0], "w": BOX[1], "n": BOX[2], "e": BOX[3]})
        m, _ = self.c.until(lambda m: m["type"] == "area_plan_result", timeout=10)
        self.assertEqual((m["id"], m["ok"]), (1, False))
        self.assertIn("download cache", m["error"])
        self.server.areas = areas.Areas(self.tmp.name, StubServer())
        self.c.send({"type": "area_plan", "id": 2, "s": BOX[0], "w": BOX[1], "n": BOX[2], "e": BOX[3]})
        m, _ = self.c.until(lambda m: m["type"] == "area_plan_result" and m["id"] == 2, timeout=10)
        self.assertTrue(m["ok"], m)
        self.assertGreater(m["items"], 0)
        self.c.send({"type": "area_add", "id": 3, "s": BOX[0], "w": BOX[1], "n": BOX[2], "e": BOX[3], "name": "Harbour"})
        m, _ = self.c.until(lambda m: m["type"] == "areas" and (m.get("result") or {}).get("id") == 3, timeout=10)
        self.assertTrue(m["result"]["ok"])
        self.assertEqual([a["name"] for a in m["areas"]], ["Harbour"])
        aid = m["result"]["area"]
        self.c.send({"type": "area_add", "id": 4, "s": 10, "w": 0, "n": 9, "e": 1})
        m, _ = self.c.until(lambda m: m["type"] == "areas" and (m.get("result") or {}).get("id") == 4, timeout=10)
        self.assertFalse(m["result"]["ok"])
        # a saved route: the session's last planned GPS route (none planned here: an error)
        self.c.send({"type": "area_plan", "id": 6, "route": "current", "half": 800})
        m, _ = self.c.until(lambda m: m["type"] == "area_plan_result" and m["id"] == 6, timeout=10)
        self.assertFalse(m["ok"])
        self.assertIn("no route", m["error"])
        # the saved route a failed re-plan kept (earthd.route, test_route_retry): pre-cache still sees it
        conn = next(iter(self.server.connections))
        conn.route_points = [[BOX[0], BOX[1]], [(BOX[0] + BOX[2]) / 2, (BOX[1] + BOX[3]) / 2], [BOX[2], BOX[3]]]
        self.c.send({"type": "area_plan", "id": 7, "route": "current", "half": 800})
        m, _ = self.c.until(lambda m: m["type"] == "area_plan_result" and m["id"] == 7, timeout=10)
        self.assertTrue(m["ok"], m)
        self.assertGreater(m["km"], 1)
        self.c.send({"type": "area_cmd", "id": 5, "area": aid, "op": "delete"})
        m, _ = self.c.until(lambda m: m["type"] == "areas" and (m.get("result") or {}).get("id") == 5, timeout=10)
        self.assertEqual((m["result"]["ok"], m["areas"]), (True, []))

    def test_live_busy_and_driving(self):
        """The gates' answers: a worker pool with jobs in flight or a loading line not full is busy; a player moving
        faster than a walk drives."""
        s = self.server
        self.hello()
        self.assertFalse(s.live_busy())
        self.assertFalse(s.driving())
        pool = mock.Mock(inflight=1)
        with mock.patch.object(s, "road_pool", pool):
            self.assertTrue(s.live_busy())
        c = next(iter(s.connections))
        c.progress_sent = ((1, 1), (3, 26), (0, 0), (10, 10))
        self.assertTrue(s.live_busy())
        c.progress_sent = ((1, 1), (26, 26), (0, 0), (10, 10))
        self.assertFalse(s.live_busy())
        # send_progress's counts as sent: the downloads [in flight, MB, MB/s] last, not a (done, wanted) pair (it
        # raised "too many values to unpack" in the saved areas' thread, which then never downloaded)
        c.progress_sent = ((1, 1), (26, 26), (0, 0), (10, 10), (3, 12.4, 1.1))
        self.assertFalse(s.live_busy())
        c.progress_sent = ((1, 1), (3, 26), (0, 0), (10, 10), (0, 0.0, 0.0))
        self.assertTrue(s.live_busy())
        c.vel = (12.0, 5.0)
        self.assertTrue(s.driving())


class PredownloadShareTest(unittest.TestCase):
    """netfetch: "predownload" requests stop at PREDOWNLOAD_SHARE of a host's daily budget (the rest is live play's),
    only on hosts that allow offline use, and their failures mark no build incomplete (revisit.fault)."""

    def test_share_and_policy(self):
        import revisit
        from test_netfetch import fetcher
        pol = {"tiles.example": netfetch.HostPolicy(rate=1000.0, burst=1000.0, max_conc=8, daily_budget=10,
                                                    allow_prefetch=True, offline_ok=True),
               "closed.example": netfetch.HostPolicy(rate=1000.0, burst=1000.0, daily_budget=10)}
        f, _, _, _ = fetcher(policies=pol)
        for i in range(5):
            f.get(f"https://tiles.example/{i}.png", kind="predownload")
        n = revisit.faults()
        with self.assertRaises(netfetch.BudgetExceeded):
            f.get("https://tiles.example/9.png", kind="predownload")
        self.assertEqual(revisit.faults(), n, "a download ahead's refusal is no build's fault")
        f.get("https://tiles.example/10.png")            # demand still goes
        with self.assertRaises(netfetch.PolicyDenied):
            f.get("https://closed.example/1.png", kind="predownload")

    def test_frances_measured_buildings_may_be_downloaded_ahead(self):
        """GitHub #1573: IGN's WFS lane (BD TOPO, open data) refused "predownload", so a saved area's French records
        never came. Allowed now (within PREDOWNLOAD_SHARE of its day); IGN's photo tiles still are not."""
        f = netfetch.Fetcher(offline=True)
        f._check_policy(f.host("data.geopf.fr#ign_wfs"), "https://data.geopf.fr/wfs/ows?x", "predownload")
        with self.assertRaises(netfetch.PolicyDenied):
            f._check_policy(f.host("data.geopf.fr"), "https://data.geopf.fr/wmts?x", "predownload")

    def test_bdtopo_load_says_why_for_a_saved_area(self):
        """bdtopo.Source.load(raise_errors=True) raises the request's error (the area's note says why); without it,
        None as before (the background downloads)."""
        import bdtopo
        import mapcells

        class Down:
            def get(self, url, **kw):
                raise netfetch.HostUnavailable("down", url, "data.geopf.fr#ign_wfs")
        with tempfile.TemporaryDirectory() as d:
            src = bdtopo.Source(d, Down())
            key = mapcells.cell_of(45.1885, 5.7245)         # (in France: a benchmark place)
            self.assertTrue(src.wanted(key))
            with netfetch.stale_ok(True):
                self.assertIsNone(src.load(key, "predownload"))
                with self.assertRaises(netfetch.HostUnavailable):
                    src.load(key, "predownload", raise_errors=True)
            self.assertFalse(src.on_disk(key))



class PhotoSquares:
    """An Imagery of LINZ's photos (a z15 parent of 16 z17 tiles a request) over a source that has every tile. bad: the
    parents (x, y) with a damaged file: their tiles but the first are never written."""

    def __init__(self, bad=(), parents=2):
        import imagery
        self.nz, self.eox = imagery.SOURCES["nzortho"], imagery.SOURCES["eox2016"]
        self.error, self.bad, self.parents = imagery.ImageryError, set(bad), parents
        self.lock = threading.Lock()
        self.disk, self.asked = set(), []

    def predownload_sources(self, pz, px, py, zw, fetch_probes=True, excluded=None, without=()):
        x0, y0 = px << 17 - pz, py << 17 - pz
        yield self.nz, [(self.nz, 17, x0 + x, y0 + y) for y in range(4) for x in range(4 * self.parents)]
        yield self.eox, [(self.eox, 14, px, py)]

    def on_disk(self, k):
        with self.lock:
            return k in self.disk

    on_disk_or_missing = on_disk

    def raw(self, src, z, x, y, kind="demand"):
        k = (src, z, x, y)
        with self.lock:
            self.asked.append((src.name, z, x, y))
        if src is self.eox:
            with self.lock:
                self.disk.add(k)
            return b"tile"
        px, py = x >> 2, y >> 2
        tiles = [(src, z, (px << 2) + i, (py << 2) + j) for j in range(4) for i in range(4)]
        good = tiles[:1] if (px, py) in self.bad else tiles
        with self.lock:
            self.disk.update(good)
        if k not in good:
            raise self.error("a damaged photo", damaged=True)
        return b"tile"


class DamagedPhotoTest(unittest.TestCase):
    """A damaged LINZ file (imagery.ImageryError.damaged) leaves its own hole in a saved square, nothing else."""
    setUp = AreasTest.setUp
    make = AreasTest.make
    STEP = ("img", 14, 100, 200, 17)

    def fetch(self, im):
        a, s = self.make()
        s.imagery = im
        os.makedirs(a.dir, exist_ok=True)
        area = {"id": "a1", "paused": False}
        a.areas.append(area)
        return a, area

    def test_the_rest_of_the_square_is_fetched(self):
        im = PhotoSquares(bad=[(200, 400)])             # (the square's first parent)
        a, area = self.fetch(im)
        with self.assertRaisesRegex(areas.Short, "damaged"):
            a._fetch(area, self.STEP)
        nz = [k for k in im.asked if k[0] == "nzortho"]
        self.assertEqual([k[2] >> 2 for k in nz], [200, 200, 201], "the damaged parent given up, the next one had")
        self.assertEqual(sum(k[0] is im.nz for k in im.disk), 1 + 16)
        self.assertIn((im.eox, 14, 100, 200), im.disk, "the next source stands in for the hole")
        self.assertFalse(a._done_set("a1"), "asked again by the next pass")
        im.asked.clear()
        with self.assertRaises(areas.Short):            # (the same pass tries the step again: not rendered again)
            a._fetch(area, self.STEP)
        self.assertEqual(im.asked, [])
        im.bad.clear()
        area["_damaged"] = set()                        # (the next pass, the file whole again)
        a._fetch(area, self.STEP)
        self.assertIn(areas.img_key(self.STEP), a._done_set("a1"))
        self.assertEqual(sum(k[0] is im.nz for k in im.disk), 32)

    def test_a_whole_square_asks_no_other_source(self):
        im = PhotoSquares()
        a, area = self.fetch(im)
        a._fetch(area, self.STEP)
        self.assertEqual({k[0] for k in im.asked}, {"nzortho"})
        self.assertIn(areas.img_key(self.STEP), a._done_set("a1"))

    def test_any_other_failure_still_ends_the_step(self):
        im = PhotoSquares()
        a, area = self.fetch(im)
        with mock.patch.object(im, "raw", side_effect=im.error("no answer")) as raw, \
                self.assertRaises(im.error):
            a._fetch(area, self.STEP)
        self.assertEqual(raw.call_count, 1)


class RockPhotoTest(unittest.TestCase):
    """A saved area's cliffs under aerial ground: the one Sentinel-2 picture the rock takes its hue from is fetched too
    (the imagery squares stop at the aerial photos), and a wall without it never holds the area up."""
    BOX = (37.0, -112.004, 37.004, -112.0)
    RED = (180, 115, 80)

    def setUp(self):
        AreasTest.setUp(self)
        import cliffcolors
        import imagery
        import roadz
        roadz.PROVIDER = None           # (another test's server's; setUp puts it back)
        self.imagery, self.cliffcolors = imagery, cliffcolors
        cliffcolors._tile.cache_clear()

    make = AreasTest.make

    def tile(self, rgb, noise=0):
        import io
        import numpy as np
        from PIL import Image
        px = np.full((256, 256, 3), rgb, np.int16) + np.random.default_rng(1).integers(-noise, noise + 1, (256, 256, 3))
        out = io.BytesIO()
        Image.fromarray(px.astype(np.uint8)).save(out, format="PNG")
        return out.getvalue()

    def area(self, chain="usgs,bngs2,bngs2fine", rock=True, fail=None, bad=0):
        """(Areas, server, the URLs asked). fail: what Sentinel-2's host answers; bad: its first packs are damaged."""
        import geotiles
        import numpy as np
        import revisit
        import sheerrock
        import tilepack
        env = mock.patch.dict(os.environ, {self.cliffcolors.PHOTO_CHAIN_ENV: chain})
        env.start()
        self.addCleanup(env.stop)
        s = StubServer()
        asked, lock, bads = [], threading.Lock(), [bad]
        aerial, red = self.tile((90, 110, 90), 20), self.tile(self.RED)
        net = netfetch.Fetcher(offline=True)

        def get(url, *, kind="demand", **_):
            with lock:
                asked.append(url)
            if "/s2wc/" not in url:
                return netfetch.Response(200, aerial)
            if fail is not None:
                raise fail(url)
            z, px, py = (int(v) for v in url.rsplit(".", 1)[0].split("/")[-3:])
            with lock:
                bads[0] -= 1
                data = b"no picture" if bads[0] >= 0 else red
            k = self.imagery.SOURCES["bngs2"].pack
            return netfetch.Response(200, tilepack.build(z, px, py, k, {i: data for i in range(4 ** k)}))
        net.get = get
        s.imagery = self.imagery.Imagery(os.path.join(self.tmp.name, "imagery"), chain.split(","), fetcher=net)
        self.addCleanup(s.imagery.close)
        s.rock_photo = self.cliffcolors.rock_source() if rock else ()
        s.tints, s.builds = {}, []

        def prebuild_geo(gx, gy):       # (every tile has a wall: its colour from the disk alone)
            s.builds.append((gx, gy))
            _, _, south, west, north, east = geotiles.info(gx, gy)
            n = len(asked)
            with revisit.scope():
                tint, missing = sheerrock._tint(self.tmp.name, np.array([south, north]), np.array([west, east]))
            self.assertEqual(len(asked), n)
            if missing == 2:
                return areas.NO_PHOTO
            s.tints[gx, gy] = tint
            s.built = (s.built or set()) | {(gx, gy)}
            return f"k{gx}_{gy}"
        s.prebuild_geo = prebuild_geo
        a, _ = self.make(server=s)
        return a, s, asked

    def run_area(self, a):
        with mock.patch.object(areas, "PASS_RETRY_MIN_S", 0.0):
            a.start()
            self.addCleanup(a.close)
            ok, aid = a.add(*self.BOX, mode="world")
            self.assertTrue(ok, aid)
            self.assertTrue(wait_for(lambda: a.message()["areas"][0]["state"] == "done", 60.0), a.message())
        return a.message()["areas"][0]

    def s2(self, asked):
        return [u for u in asked if "/s2wc/" in u]

    def packs(self, a, s):
        k = self.imagery.SOURCES["bngs2"].pack
        return {(st[1] - k, st[2] >> k, st[3] >> k) for st in a.steps(self.BOX) if st[0] == "rock"}

    def hue(self, s):
        return {round(float(t[0, 2] / t[0, 0]), 1) for t in s.tints.values()}

    def test_aerial_ground_fetches_the_rocks_photo_once_and_the_walls_have_the_hue(self):
        import geotiles
        a, s, asked = self.area()
        steps = a.steps(self.BOX, "world")
        rock = {st[2:] for st in steps if st[0] == "rock"}
        geo = [st[2:] for st in steps if st[0] == "geo"]
        for g in geo:
            self.assertLessEqual(set(self.cliffcolors.rock_tiles(*geotiles.info(*g)[2:])), rock, "the hue's margin too")
        kinds = [st[0] for st in steps]
        self.assertLess(max(i for i, k in enumerate(kinds) if k == "rock"), kinds.index("geo"))
        packs = self.packs(a, s)
        with_rock = a.plan(*self.BOX)
        s.rock_photo, was = (), s.rock_photo
        without = a.plan(*self.BOX)
        s.rock_photo = was
        self.assertEqual(with_rock["missing"] - without["missing"], len(rock))
        self.assertEqual(with_rock["downloadBytes"] - without["downloadBytes"], len(packs) * 64 * 25000)
        m = self.run_area(a)
        self.assertEqual((m["done"], m["msg"]), (m["total"], ""))
        self.assertEqual(len(self.s2(asked)), len(packs), "each pack once")
        self.assertEqual(sorted(s.builds), sorted(geo), "no wall built twice")
        self.assertEqual(self.hue(s), {round(80 / 180, 1)})
        self.assertEqual([st for st in steps if st[0] == "rock" and not a._present(st)], [])

    def test_rock_off_asks_for_nothing_more(self):
        a, s, asked = self.area(rock=False)
        self.assertFalse([st for st in a.steps(self.BOX, "world") if st[0] == "rock"])
        s.prebuild_geo = lambda gx, gy: StubServer.prebuild_geo(s, gx, gy)
        self.assertEqual(self.run_area(a)["msg"], "")
        self.assertEqual(self.s2(asked), [])

    def test_the_default_ground_fetches_no_more_than_the_margins_packs(self):
        got = []
        for rock in (False, True):
            self.tmp = tempfile.TemporaryDirectory()
            self.addCleanup(self.tmp.cleanup)
            a, s, asked = self.area("bngs2,bngs2fine", rock=rock)
            s.prebuild_geo = lambda gx, gy, s=s: StubServer.prebuild_geo(s, gx, gy)
            packs = self.packs(a, s) if rock else set()
            self.run_area(a)
            urls = self.s2(asked)
            self.assertEqual(len(urls), len(set(urls)))
            got.append(set(urls))
        self.assertLessEqual(got[0], got[1])
        inside = {(z - 3, x >> 3, y >> 3) for z in (self.cliffcolors.rock_source()[1],)
                  for x, y in areas.box_tiles(self.BOX)(z, 0)}
        self.assertEqual(len(got[1] - got[0]), len(packs - inside))

    def test_no_photo_there_is_no_failure(self):
        a, s, asked = self.area(fail=lambda url: netfetch.NotFound("404", url=url))
        packs = self.packs(a, s)
        self.assertEqual(self.run_area(a)["msg"], "")
        self.assertEqual(len(self.s2(asked)), len(packs))
        self.assertEqual(self.hue(s), {1.0}, "neutral rock")

    def test_a_photo_that_cannot_come_is_noted_and_the_area_completes(self):
        a, s, asked = self.area(fail=lambda url: netfetch.FetchError("500", url=url, host="s2"))
        with self.assertRaisesRegex(areas.Short, "colour photo: s2 failed"):
            a._fetch({"id": "x"}, next(st for st in a.steps(self.BOX) if st[0] == "rock"))
        m = self.run_area(a)
        self.assertEqual(m["done"], m["total"])
        photos = sum(st[0] == "rock" for st in a.steps(self.BOX))
        self.assertTrue(m["msg"].startswith(f"{photos} items unavailable (the cliffs' colour photo: s2 failed; "),
                        f"the photo's tiles, not the grey walls too: {m['msg']}")
        self.assertEqual(len(s.builds), len(set(s.builds)), "a wall is not built again before its photo is there")

    def test_a_damaged_photo_is_asked_for_again(self):
        a, s, asked = self.area(bad=1)
        packs = self.packs(a, s)
        self.assertEqual(self.run_area(a)["msg"], "")
        self.assertEqual(len(self.s2(asked)), len(packs) + 1)
        self.assertEqual(self.hue(s), {round(80 / 180, 1)})

    def test_the_stamp_names_the_photo_only_with_the_rock_on(self):
        a, s, _ = self.area()
        area = dict(zip("swne", self.BOX), id="a1", mode="world", photos=[], route=None)
        on = a.validity(area)
        s.rock_photo = ()
        off = a.validity(area)
        del s.rock_photo
        self.assertEqual(a.validity(area), off)
        self.assertNotIn(None, (on, off))
        self.assertNotEqual(on, off)


class LinzTurnsTest(unittest.TestCase):
    """Fast mode's many steps render at most LINZ_RENDERS of LINZ's photos at once; nothing else waits for a turn."""
    setUp = AreasTest.setUp
    make = AreasTest.make
    fetch = DamagedPhotoTest.fetch

    def start(self, a, area, n, errors):
        def one(i):
            try:
                a._fetch(area, ("img", 14, 100 + i, 200, 17))
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=one, args=(i,), daemon=True) for i in range(n)]
        for t in threads:
            t.start()
        return threads

    def held(self):
        """An Imagery whose saved-area requests of LINZ's wait for go; now / most: how many are in it."""
        im = PhotoSquares()
        im.go, im.now, im.most = threading.Event(), 0, 0
        self.addCleanup(im.go.set)
        real = im.raw

        def raw(src, z, x, y, kind="demand"):
            if src is not im.nz or kind != "predownload":
                return real(src, z, x, y, kind)
            with im.lock:
                im.now += 1
                im.most = max(im.most, im.now)
            try:
                im.go.wait(20.0)
                time.sleep(0.002)
                return real(src, z, x, y, kind)
            finally:
                with im.lock:
                    im.now -= 1
        im.raw = raw
        return im

    def test_two_at_once_and_the_photos_round_the_car_go_through(self):
        im = self.held()
        a, area = self.fetch(im)
        a.fast_id = "a1"
        errors = []
        threads = self.start(a, area, 12, errors)
        self.assertTrue(wait_for(lambda: im.now == areas.LINZ_RENDERS))
        # (with every turn taken: a live request of a parent that a waiting step wants)
        self.assertEqual(im.raw(im.nz, 17, 111 << 3, 200 << 3), b"tile")
        self.assertEqual(im.now, areas.LINZ_RENDERS)
        im.go.set()
        for t in threads:
            t.join(20.0)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(errors, [])
        self.assertEqual(im.most, areas.LINZ_RENDERS)
        self.assertEqual(len(a._done_set("a1")), 12)

    def test_a_paused_area_stops_waiting(self):
        im = self.held()
        a, area = self.fetch(im)
        a.fast_id = "a1"
        errors = []
        with mock.patch.object(areas, "LINZ_WAIT_S", 0.01):
            threads = self.start(a, area, 5, errors)
            self.assertTrue(wait_for(lambda: im.now == areas.LINZ_RENDERS))
            area["paused"] = True
            self.assertTrue(wait_for(lambda: len(errors) == 5 - areas.LINZ_RENDERS), "the waiting steps end")
            im.go.set()
            for t in threads:
                t.join(20.0)
        self.assertTrue(all(isinstance(e, netfetch.Deferred) for e in errors), errors)
        for _ in range(areas.LINZ_RENDERS):             # (every turn given back)
            self.assertTrue(a.linz.acquire(blocking=False))

    def test_a_failed_request_gives_its_turn_back(self):
        im = PhotoSquares()
        a, area = self.fetch(im)
        with mock.patch.object(im, "raw", side_effect=im.error("no answer")):
            for _ in range(areas.LINZ_RENDERS + 1):
                with self.assertRaises(im.error):
                    a._fetch(area, DamagedPhotoTest.STEP)

    def test_other_sources_take_no_turn(self):
        im = PhotoSquares()
        a, area = self.fetch(im)
        for _ in range(areas.LINZ_RENDERS):
            a.linz.acquire()
        with mock.patch.object(im, "predownload_sources", lambda *_, **kw: [(im.eox, [(im.eox, 14, 100, 200)])]):
            a._fetch(area, DamagedPhotoTest.STEP)
        self.assertEqual([k[0] for k in im.asked], ["eox2016"])


class FastPoolSizeTest(unittest.TestCase):
    """The fast pre-cache's road processes (PR #773): by CPU threads, total memory and the memory free when it starts
    (each holds ~1-1.5 GB; the paused game keeps its own)."""

    def test_free_memory_bounds_it(self):
        import earthd
        self.assertEqual(earthd.fast_pool_size(cpus=32, gb=64.0, free=6.0), 4)
        self.assertEqual(earthd.fast_pool_size(cpus=32, gb=64.0, free=60.0), 24)
        self.assertEqual(earthd.fast_pool_size(cpus=8, gb=64.0, free=60.0), 6)
        self.assertEqual(earthd.fast_pool_size(cpus=32, gb=16.0, free=1.0), 2, "never under two")

if __name__ == "__main__":
    unittest.main()
