"""The exit while a daemon thread waits for the network (the cloud switch's refresh, a dataset's download): no Rust
frame may be on that thread then. fast.py's exit hook waits up to EXIT_WAIT_S for threads running Python on top of a
kernel, and a request that ended just after that wait was unwound through the kernel's frames: with the requests made
from Rust, the packaged app's Python 3.12 left 3 s late, and crashed (SIGABRT, SIGSEGV) when the answer came at 3.31 s
(PRs 2160 and 2145, 2026-12-27). The map cells, elevations and manifests that other ports asked their callers' functions
for wait the same way (PRs 2147, 2167, 2171, 2207, 2209, 2210, 2123, 2124, 2125 and 2133: CALLBACKS), and so do the
datasets' manifests and session pins (PR 2430: PINS) and the locks of the baked packs' list and of the turbine index
(PRs 2431 and 2433: LOCKS), the archives and encoders of the private cliff assets (PR 2434: STOCK), the provisional
blocks' workers and the shared stand-in photo (PR 2436: PROVISIONAL) and the deadline scheduler's jobs and waits (PR
2437: SCHEDULER). Each case is a child process whose request is still open when its main thread ends.
Python 3.14 registers no hook, so the child runs it itself there: the wait shows the frames on every version."""
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))
import fast  # noqa: E402

CHILD = textwrap.dedent("""
    import os, sys, threading, time
    sys.path[:0] = [{server!r}, os.path.join({server!r}, "tests")]
    import fast, cdn, netfetch, pagesdata
    case, wait, cache = {case!r}, {wait!r}, {cache!r}
    asked = threading.Event()

    class Net:
        offline = False

        def get(self, url, **kw):
            if case.startswith("pages") and "data.example" in url:
                raise OSError("the data host is down")
            asked.set()
            time.sleep(wait)
            raise OSError("too late")

    net = Net()

    def manifest():
        m = pagesdata.Manifest(cache, net, "a", base="https://pages.example/a")
        m.data, m.built, m.any_build = "https://data.example/a", "b1", case == "pages_any"
        return m

    def fetch_data():
        return pagesdata.fetch_data(net, "https://data.example/a", "https://pages.example/a", "x")

    def ask(*args, **kw):
        return net.get("https://cells.example/x")

    class Cells:                # a map data whose cells are downloads (cell), with or without MapData.cells
        cell = staticmethod(ask)

    def turbine(call):
        import windturbines
        from test_roads import FRAME, LAT, LON
        t = windturbines.Turbine("n1", LAT + 1e-4, LON + 1e-4, {{}}, 1)
        windturbines.near = lambda *box: [t]
        return lambda: call(windturbines, FRAME, t)

    def load_cells(many):
        import mapcells
        md = Cells()
        if many:
            md.cells = ask
        return lambda: mapcells.load_cells(md, [mapcells.cell_of(40.0, -75.0)], ("roads",))

    def layer():
        import worldprops
        return lambda: worldprops._layer(Cells(), [1], "roads")

    def lamp():
        import worldprops
        return lambda: worldprops.pedestrian_lamp({{}}, ask, 0.0, 0.0, "streetlight")

    def osm_geometry():
        import osmtags
        from test_roadlanes import highway
        f = highway([[(20, 0), (80, 0)]])
        tags = {{99: {{"lanes": 4, "lane_hw": "motorway", "osm_oneway": "yes"}}}}
        return lambda: osmtags.join(f, tags, ask)

    def drive_infra():
        import drivefeat
        return lambda: drivefeat.infra_points(Cells(), [1], None, ("gate",))

    def drive_ground():
        import drivefeat
        from test_roads import FRAME
        return lambda: drivefeat._on_ground(FRAME, ask, [("dp_gate", 0.0, 0.0, 0.0, 1.35, 0.1)])

    def verges():
        import types
        import roadwear
        from test_roads import FRAME
        road = types.SimpleNamespace(kind="paved", urban=False, cls="secondary", width=7.0)
        rows = [("a", road, [[0.0, 0.0, 0.0], [50.0, 0.0, 0.0]], None)]
        return lambda: roadwear.verges(FRAME, rows, ask, lambda spec: False, 1.0)

    def bake_get():
        import bakepack
        import types
        return lambda: bakepack._get(types.SimpleNamespace(session=ask), "https://pages.example/x", cache + "/x", 1)

    def bus_keep():
        import busstationkeep
        from test_roads import FRAME
        return lambda: busstationkeep.keepout(Cells, FRAME, (0.0, 0.0, 200.0, 200.0))

    def bus_ground():
        import types
        import numpy as np
        import busstationpark
        import busstations
        from test_roads import FRAME
        bay = types.SimpleNamespace(c=np.array([1.0, 1.0]))
        st = types.SimpleNamespace(confident=lambda: True, group_frame=None, _bus_bays=[(bay, 0.0)])
        busstations.stations_near = lambda *a, **kw: [st]
        return lambda: busstationpark.rows(FRAME, Cells, (-9.0, -9.0, 9.0, 9.0), ask)

    def far_writer():
        import asyncio
        import types
        import farowner
        loop = asyncio.new_event_loop()
        jobs = []                   # (what a pool's worker would run: a real pool's threads are joined at the exit)
        farowner.dispatch(loop, types.SimpleNamespace(submit=jobs.append), ask)
        return jobs[0]

    def share_tick():
        import mpshare
        hub = mpshare.Hub(lambda msg: None, cache, ask)
        return lambda: hub.tick(None, None)

    def parking_cells():
        import parking
        from test_roads import FRAME
        return lambda: parking.tile_lot_spots(FRAME, 0, 0, Cells(), ask)

    def parking_ground(name):
        import numpy as np
        import parking
        lot = np.array([(10.0, 10.0), (90.0, 10.0), (90.0, 60.0), (10.0, 60.0)])
        return lambda: getattr(parking, name)([lot], (0.0, 0.0, 256.0, 256.0), ask)

    def place_labels():
        import placenames
        names = object.__new__(placenames.PlaceNames)
        names.cell = ask
        return lambda: names.labels(40.0, -75.0, 1000.0, fetch=True)

    def place_rows():
        import places
        return lambda: places.place_rows((ask() for _ in range(1)), 40.0, -75.0, 1000.0)

    def ground_ahead():
        import types
        import groundahead
        from test_roads import FRAME
        return lambda: groundahead.highest(types.SimpleNamespace(sample=ask), FRAME, 0.0, 0.0, 50.0, 0.0)

    def route_done():
        import types
        import routeahead
        store = types.SimpleNamespace(has=ask)
        return lambda: routeahead.done_count(store, store, [(11, 1, 1)], [])

    def warm_next():
        import types
        import blockworker
        shared = types.SimpleNamespace(has=ask, busy=lambda k: False)
        g = types.SimpleNamespace(planned=lambda k: False, shared=shared)
        return lambda: blockworker._warm_next([(g, (11, 1, 1))], False)

    def session_files():
        import types
        import earthd
        s = types.SimpleNamespace(root=cache, _touch=lambda sid: None, _session_paths=ask)
        return lambda: earthd.Server._session_sweep_files(s, [], [("gone", 0.0)], 0.0)

    def route_plan(**how):
        import routing
        return lambda: routing.plan(40.0, -75.0, 40.1, -75.1, net, **how)

    # (made before the thread starts: the slow imports are not part of the exit)
    def map_pick():             # (the world map's pick without the preloader: its elevation tiles)
        from types import SimpleNamespace as NS
        import earthd
        server = NS(dem=NS(keys_around=lambda *a: [], prefetch=ask), layout=NS(block=256), mapdata=None, imagery=None)
        earthd.Connection.preload_place_dev(NS(s=server), {{"lat": 40.0, "lon": -75.0}})

    def cog_sample():           # (the blocks under the points: range reads)
        import types
        import numpy as np
        import cog
        import rangeread
        fixture = os.path.join({server!r}, "tests", "fixtures", "dem_strips_lzw.tif")
        with open(fixture, "rb") as fh:
            c = cog.Cog(rangeread.MemoryRange(fh.read()))
        c.remote = types.SimpleNamespace(read=ask)
        return lambda: c.sample_bilinear(np.array([3.0]), np.array([3.0]))

    def horizon():              # (an anchor's coarse elevation tiles)
        import types
        import farfield
        from test_roads import FRAME
        half = farfield.level_size(farfield.HORIZON_MAX_LEVEL)
        return lambda: farfield.horizon_grid(FRAME, types.SimpleNamespace(tiles=ask, sample=ask), half)

    def manifest_first():       # (a first run: the process waits for its own request)
        m = pagesdata.Manifest(cache, net, "a", base="https://pages.example/a", wait_s=60.0)
        return m.current

    def manifest_second():      # (another thread's request is open: this one waits for its event)
        m = pagesdata.Manifest(cache, net, "a", base="https://pages.example/a", wait_s=60.0)
        threading.Thread(target=m.current, daemon=True).start()
        if not asked.wait(30):
            sys.exit("no first request")
        asked.clear()
        real = m.fetching

        class Event:            # (says when the second caller has come to its wait)
            set, is_set = real.set, real.is_set

            def wait(self, s=None):
                asked.set()
                return real.wait(s)

        with m.lock:
            m.fetching = Event()
        return m.current

    def manifest_refresh():     # (a pin past its time: asked again in the background)
        m = pagesdata.Manifest(cache, net, "a", base="https://pages.example/a", ttl=1.0)
        os.makedirs(m.dir)
        path = os.path.join(m.dir, "manifest.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{{"built": "b1"}}')
        os.utime(path, (time.time() - 3600.0,) * 2)
        return m.current

    def pin_wait():             # (another process's record is half written: the wait for it, its first short sleep
        import types            # made as long as a request, as the real 100 end before the exit's own wait)
        ident = "a|https://pages.example/a"
        with open(pagesdata._entry(pagesdata.start_session(cache), ident), "w", encoding="utf-8") as fh:
            fh.write('{{"ident":')

        def sleep(s):
            asked.set()
            time.sleep(wait)

        pagesdata.time = types.SimpleNamespace(**dict(vars(time), sleep=sleep))
        return lambda: pagesdata.session_put(cache, ident, "mine")

    class Held:                 # (a lock another thread holds as long as a request)
        def __enter__(self):
            asked.set()
            time.sleep(wait)

        def __exit__(self, *error):
            pass

    def pack_lock():            # (another thread reads the packs' indexes)
        import bakepack
        os.makedirs(os.path.join(cache, bakepack.SUBDIR))
        bakepack._lock = Held()
        return lambda: bakepack.find(cache, "k", {{}})

    def turbine_lock():         # (another thread unpacks the turbine index)
        import windturbines
        windturbines._index_lock = Held()
        return lambda: windturbines.near(41.0, -106.0, 42.0, -104.0)

    def stock(slow, kind="models"):     # (the private cliff assets prepared from a small game folder, slow at one step)
        import types
        import zipfile
        import numpy as np
        sys.path.insert(0, os.path.dirname({server!r}))
        import cdae
        import cliffstock
        game, user = os.path.join(cache, "game"), os.path.join(cache, "user")
        corners = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]])
        plain = cdae.encode(corners, [[0, 1, 2]], material="utah_rocks_b", packed=False)
        files = {{"content/levels/" + level + ".zip": {{"levels/" + level + "/art/shapes/rocks/" + name + ".cdae": plain
                                                      for name in names}}
                 for level, names in cliffstock.MODEL_SOURCES.items()}}
        ends = [*cliffstock.COPIES, "_h.png", "_b.png"]
        files["content/assets/materials/terrain.zip"] = {{cliffstock.PREFIX + end: b"DDS " for end in ends}}
        for path, members in files.items():
            path = os.path.join(game, path)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with zipfile.ZipFile(path, "w") as z:
                for name, data in members.items():
                    z.writestr(name, data)
        encoder = types.SimpleNamespace(TEXDDS_ID="test", cdae_unpack=lambda data: data, cliff_contact_maps=ask,
                                        cliff_contact_color_factor=ask)
        prepare = dict(models=cliffstock.prepare_models, contact=cliffstock.prepare)[kind]
        said = []

        def run():
            return prepare(game, user, enabled=True, native=encoder, diagnostic=said.append)

        if slow == "check":             # (a cache hit: the members are only read for their CRC)
            if run() is None:
                sys.exit(said[-1])
            zipfile.ZipFile.open = ask
        elif slow == "read":
            zipfile.ZipFile.read = ask
        elif slow == "open":
            zipfile.ZipFile.__init__ = ask
            zipfile.ZipFile.__del__ = lambda self: None
        elif kind == "models":
            encoder.cdae_unpack = ask
        return run

    def late(**more):           # (a future whose result takes as long as a request)
        import types
        return types.SimpleNamespace(result=ask, done=lambda: False, **more)

    def provisional(name, *more):       # (its worker process builds)
        import contextlib
        import types
        import earthd
        earthd.PROVISIONAL_ELSEWHERE = True
        s = types.SimpleNamespace(
            photo_pool=types.SimpleNamespace(submit=lambda *args, **kw: late()), block_pools=None, near_visual="fast",
            imagery=None, dem=None, layout=types.SimpleNamespace(block=1024), out_dir=cache, anchor_q=lambda a: 1.0,
            writing_block=lambda key: contextlib.nullcontext(("a.ter", "a.png")))
        anchor = types.SimpleNamespace(id=1, lat=40.0, lon=-75.0, hm_zoom=14)
        return lambda: getattr(earthd.Server, name)(s, anchor, 0.0, 0.0, *more)

    def photo(running):         # (a block's stand-in photo: made here, or being made by another thread)
        import types
        import earthd
        s = types.SimpleNamespace(out_dir=cache, quick_lock=threading.Lock(), quick_made={{}}, quick_running=running)
        return lambda: earthd.Server._quick_once(s, types.SimpleNamespace(id=1), 0.0, 0.0, ask)

    def scheduler():            # (kept in a global, as v2host's: dropped only when the modules are cleared)
        import pools
        global host
        host = fast._ef.Sched("test", pools.Abandoned, 2, 4)
        return host

    def sched_job():
        s = scheduler()
        lane = s.lane("a", 1)
        return lambda: s.submit(lane, 1, None, None, None, ask)

    def sched_wait():
        s = scheduler()
        return lambda: s.wait(late(), None)

    callbacks = {{
        "stock_open": lambda: stock("open"),
        "stock_read": lambda: stock("read"),
        "stock_check": lambda: stock("check"),
        "stock_unpack": lambda: stock("encoder"),
        "stock_maps": lambda: stock("encoder", "contact"),
        "prov_first": lambda: provisional("make_provisional", None),
        "prov_follow": lambda: provisional("make_provisional_follow"),
        "prov_again": lambda: provisional("remake_provisional"),
        "photo_make": lambda: photo({{}}),
        "photo_wait": lambda: photo({{(1, 0.0, 0.0): late()}}),
        "sched_job": sched_job,
        "sched_wait": sched_wait,
        "pack_lock": pack_lock,
        "turbine_lock": turbine_lock,
        "manifest_first": manifest_first,
        "manifest_second": manifest_second,
        "manifest_refresh": manifest_refresh,
        "pin_wait": pin_wait,
        "cog_sample": cog_sample,
        "horizon": horizon,
        "session_take": lambda: lambda: pagesdata.session_take(cache, "a|https://pages.example/a", ask),
        "load_cells": lambda: load_cells(False),
        "load_cells_many": lambda: load_cells(True),
        "layer": layer,
        "lamp": lamp,
        "osm_geometry": osm_geometry,
        "drive_infra": drive_infra,
        "drive_ground": drive_ground,
        "verges": verges,
        "bake_get": bake_get,
        "bus_keep": bus_keep,
        "bus_ground": bus_ground,
        "far_writer": far_writer,
        "share_tick": share_tick,
        "turbine_cover": lambda: turbine(lambda wt, frame, t: wt.worldcover_built_fn(Cells())(t.lat, t.lon)),
        "turbine_keep": lambda: turbine(lambda wt, frame, t: wt.keep([t], ask)),
        "turbine_rows": lambda: turbine(lambda wt, frame, t: wt.rows_for_features(frame, [t], ask)),
        "turbine_tile": lambda: turbine(lambda wt, frame, t: wt.tile_turbines(frame, 0, 0, ask)),
        "parking_cells": parking_cells,
        "parking_spots": lambda: parking_ground("lot_spots"),
        "parking_lines": lambda: parking_ground("lot_markings"),
        "place_labels": place_labels,
        "place_rows": place_rows,
        "ground_ahead": ground_ahead,
        "route_done": route_done,
        "warm_next": warm_next,
        "session_files": session_files,
        "route_plan": route_plan,
        "route_avoid": lambda: route_plan(avoid_highways=True),
        "map_pick": map_pick,
    }}
    run = callbacks[case]() if case in callbacks else {{
        "clouds": lambda: cdn._refresh_clouds(net, cache),
        "switch": lambda: cdn.switch(net, cache),
        "chain": lambda: cdn.chain(("usgs",), net, cache),
        "dem_release": lambda: cdn.dem_release(net, cache),
        "decisions_on": lambda: cdn.decisions_on(net, cache),
        "lidarz_on": lambda: cdn.lidarz_on(net, cache),
        "snowpack_version": lambda: cdn.snowpack_version(net, cache),
        "bnwt_base": lambda: cdn.bnwt_base(net, cache, "r"),
        "cip_build": lambda: cdn.cip_build(net, cache, "r"),
        "data": lambda: manifest().fetch("x"),
        "pages": lambda: manifest().fetch("x"),
        "pages_any": lambda: manifest().fetch("x"),
        "data_plain": fetch_data,
        "pages_plain": fetch_data,
    }}[case]
    threading.Thread(target=run, daemon=True).start()
    if not asked.wait(30):
        sys.exit("no request")
    time.sleep(0.3)
    print("exit", time.monotonic(), flush=True)
    if sys.version_info >= (3, 14):
        fast._exit_hook()
""")
CASES = ("clouds", "switch", "chain", "dem_release", "decisions_on", "lidarz_on", "snowpack_version", "bnwt_base",
         "cip_build", "data", "pages", "pages_any", "data_plain", "pages_plain")
CALLBACKS = ("session_take", "load_cells", "load_cells_many", "layer", "lamp", "osm_geometry", "turbine_cover",
             "turbine_keep", "turbine_rows", "turbine_tile", "drive_infra", "drive_ground",
             "verges", "bake_get", "bus_keep", "bus_ground",
             "far_writer", "share_tick", "parking_cells", "parking_spots", "parking_lines",
             "place_labels", "place_rows", "ground_ahead", "route_done", "route_plan", "route_avoid",
             "warm_next", "session_files", "map_pick", "cog_sample", "horizon")
PINS = ("manifest_first", "manifest_second", "manifest_refresh", "pin_wait")
LOCKS = ("pack_lock", "turbine_lock")
STOCK = ("stock_open", "stock_read", "stock_check", "stock_unpack", "stock_maps")
PROVISIONAL = ("prov_first", "prov_follow", "prov_again", "photo_make", "photo_wait")
SCHEDULER = ("sched_job", "sched_wait")


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 622, "needs earthfast 622 (begin_exit)")
class ExitDuringARequestTest(unittest.TestCase):

    def run_child(self, case, wait):
        with tempfile.TemporaryDirectory() as cache:
            code = CHILD.format(server=str(SERVER), case=case, wait=wait, cache=cache)
            p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=90,
                               env=dict(os.environ, PYTHONFAULTHANDLER="1"))
            ended = time.monotonic()
        self.assertEqual(p.returncode, 0, (case, p.stderr[-2000:]))
        word, at = p.stdout.split()[:2]
        self.assertEqual(word, "exit")
        return ended - float(at)

    def test_the_exit_does_not_wait_for_a_request(self):
        for case in CASES + CALLBACKS:
            with self.subTest(case=case):
                self.assertLess(self.run_child(case, 30.0), fast.EXIT_WAIT_S - 0.5)

    @unittest.skipUnless(getattr(fast._ef, "MANIFEST_ABI", None) == getattr(fast._ef, "SESSION_PINS_ABI", None) == 2,
                         "needs an earthfast with MANIFEST_ABI 2 and SESSION_PINS_ABI 2 (742)")
    def test_the_exit_does_not_wait_for_a_manifest_or_a_pin(self):
        """With the wait for another process's record made in Rust, pin_wait's child left 3 s late (module 739)."""
        for case in PINS:
            with self.subTest(case=case):
                self.assertLess(self.run_child(case, 30.0), fast.EXIT_WAIT_S - 0.5)
        for case in ("manifest_first", "pin_wait"):
            with self.subTest(case=case, ends="just after the exit's wait"):
                self.run_child(case, 3.31)

    @unittest.skipUnless(getattr(fast._ef, "BAKE_PACK_ABI", None) == getattr(fast._ef, "WIND_TURBINE_ABI", None) == 3,
                         "needs an earthfast with BAKE_PACK_ABI 3 and WIND_TURBINE_ABI 3 (742)")
    def test_the_exit_does_not_wait_for_a_lock(self):
        """With the locks taken in Rust, both children left 3 s late (module 739)."""
        for case in LOCKS:
            with self.subTest(case=case):
                self.assertLess(self.run_child(case, 30.0), fast.EXIT_WAIT_S - 0.5)
            with self.subTest(case=case, ends="just after the exit's wait"):
                self.run_child(case, 3.31)

    def no_wait(self, cases, just_after):
        for case in cases:
            with self.subTest(case=case):
                self.assertLess(self.run_child(case, 30.0), fast.EXIT_WAIT_S - 0.5)
        with self.subTest(case=just_after, ends="just after the exit's wait"):
            self.run_child(just_after, 3.31)

    @unittest.skipUnless(getattr(fast._ef, "STOCK_ASSETS_ABI", None) == 2,
                         "needs an earthfast with STOCK_ASSETS_ABI 2 (743)")
    def test_the_exit_does_not_wait_for_a_stock_archive(self):
        """With the preparation run by Rust, every child left 3 s late (module 739)."""
        self.no_wait(STOCK, "stock_read")

    @unittest.skipUnless(getattr(fast._ef, "PROVISIONAL_ABI", None) == 1,
                         "needs an earthfast with PROVISIONAL_ABI 1 (743)")
    def test_the_exit_does_not_wait_for_a_provisional_block_or_its_photo(self):
        """With the waits made by Rust, every child left 3 s late (module 739)."""
        self.no_wait(PROVISIONAL, "photo_wait")

    @unittest.skipUnless(getattr(fast._ef, "SCHED_ABI", None) == 1, "needs an earthfast with SCHED_ABI 1 (743)")
    def test_the_exit_does_not_wait_for_the_scheduler(self):
        """With the workers and the wait in Rust, both children left 3 s late (module 739)."""
        self.no_wait(SCHEDULER, "sched_job")

    def test_a_request_ending_just_after_the_exit_wait(self):
        """The answer 3.31 s after the question: the first two were found crashing on 3.12."""
        for case in ("clouds", "data", "layer", "turbine_rows"):
            with self.subTest(case=case):
                self.run_child(case, 3.31)


if __name__ == "__main__":
    unittest.main()
