"""The scenery phase of a saved area (areascenery.py; areas.py mode "world"): the plan has every far tile play asks for from
a car anywhere in the area (against earthd's own trackers), a job's keys are the builder's own, the area is done only with
its scenery, and what stands in the cache keeps its pin while a pass runs. No network: stub producers (test_areas)."""
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import areas  # noqa: E402
import areascenery  # noqa: E402
import geotiles  # noqa: E402
import revisit  # noqa: E402
from test_areas import BOX, ROUTE, StubServer, wait_for  # noqa: E402


def tiles_of(box, route):
    return areas.route_tiles(route) if route is not None else areas.box_tiles(box)


def built(build):
    """{kind: the tiles} the steps of a plan build."""
    import blockworker
    out = {}
    for st in build:
        kind = "trees" if st[0] == "trees" else st[4]
        z = geotiles.Z if kind == "trees" else blockworker.far_geo_zoom(kind)
        out.setdefault(kind, set()).update(areascenery.under(*st[1:4], z))
    return out


class PlanTest(unittest.TestCase):
    def test_every_tile_play_asks_for(self):
        import earthd
        import geodesy
        for scale in (1.0, 1.5):
            _, build = areascenery.steps(BOX, None, tiles_of, scale, True, True)
            have = built(build)
            c = types.SimpleNamespace(bldfar=None, bldsky=None, brfar=None, building_scale=scale, far_pack=True,
                                      far_hz=True, view_cap=None)
            earthd.Connection.make_far_trackers(c, True)
            for la, lo in ((BOX[0], BOX[1]), (BOX[2], BOX[3]), (BOX[0], BOX[3]), (39.285, -76.60)):
                for kind in areascenery.KINDS:
                    asked = set()
                    tr = getattr(c, kind)
                    tr.building, tr.sent, tr._gate, tr.per_pose = set(), set(), None, 10 ** 6
                    with mock.patch.object(tr, "_start", lambda conn, loop, b, key: asked.add(tuple(key))):
                        tr.on_pose(types.SimpleNamespace(), 1, 0.0, 0.0, None, None, frame=geodesy.EnuFrame(la, lo))
                    self.assertTrue(asked, kind)
                    if kind == "bldhz":     # (built to HORIZON_M: the ring's last tiles are play's)
                        self.assertLess(len(asked - have[kind]), 0.35 * len(asked))
                    else:
                        self.assertLessEqual(asked, have[kind], (kind, scale))
            self.assertLessEqual(set(areas.box_tiles(BOX)(geotiles.Z, 0)), have["trees"])

    def test_pure_and_split(self):
        a = areascenery.steps(BOX, None, tiles_of, 1.0, True, True)
        self.assertEqual(a, areascenery.steps(BOX, None, tiles_of, 1.0, True, True))
        cells, build = areascenery.steps(BOX, None, tiles_of, 1.0, True, False)
        self.assertEqual((cells, {st[0] for st in build}), ([], {"trees"}))
        self.assertEqual({st[0] for st in areascenery.steps(BOX, None, tiles_of, 1.0, False, True)[1]}, {"far"})
        near = {st[4] for st in areascenery.steps(BOX, None, tiles_of, 0.6, False, True)[1]}
        self.assertNotIn("bldhz", near, "no horizon ring at the near distance")
        route = {"lat": ROUTE[0], "lon": ROUTE[1], "half": 300.0}
        _, build = areascenery.steps(areas.route_bounds(route), route, tiles_of, 1.0, True, True)
        self.assertLess(len(built(build)["bldfar"]), len(built(a[1])["bldfar"]) * 2)


class JobTest(unittest.TestCase):
    """The key a job answers is the one the builder asked the cache for, and only of a tile that is kept."""

    def setUp(self):
        import blockworker
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir, self.kept = d.name, {}
        self.load = lambda cache_dir, kind, k: self.kept.get(k)
        for o, n, v in ((blockworker, "_s", types.SimpleNamespace(cache_dir=d.name)), (revisit, "load", self.load),
                        (revisit, "has", lambda cache_dir, kind, k: k in self.kept)):
            p = mock.patch.object(o, n, v)
            p.start()
            self.addCleanup(p.stop)

    def far_geo(self, kind, gx, gy, zoom, out_dir, vfs, lamps):
        k = f"{kind}{gx}_{gy}_{zoom}_{lamps}"
        t = threading.Thread(target=revisit.load, args=(self.dir, kind, "another thread's"))
        t.start()
        t.join()
        revisit.load(self.dir, "plans", "another kind's")
        if revisit.load(self.dir, kind, k) is None:
            self.builds.append((gx, gy))
            if gx == 3:
                raise OSError("no heights")
            if gx != 2:
                self.kept[k] = k
        return None

    def test_keys(self):
        self.builds = []
        T = [(i, 7, 15, "us") for i in range(3)]
        with mock.patch("blockworker.far_geo", self.far_geo):
            want = (["bldsky0_7_15_us", "bldsky1_7_15_us", None], None)
            self.assertEqual(areascenery.far_job("bldsky", T, self.dir + "/s"), want)
            self.assertEqual(areascenery.far_job("bldsky", T, self.dir + "/s"), want)
            self.assertEqual(self.builds, [(0, 7), (1, 7), (2, 7), (2, 7)], "what is kept is not built again")
            keys, err = areascenery.far_job("bldsky", [(3, 7, 15, "us"), (4, 7, 15, "us")], self.dir + "/s")
            self.assertEqual(keys, [None, "bldsky4_7_15_us"], "the other tile of the step: its key too")
            self.assertRegex(str(err), "no heights")
            self.assertIn("bldsky4_7_15_us", self.kept, "the other tiles of the step still")
        self.assertIs(revisit.load, self.load)
        self.assertEqual(os.listdir(self.dir + "/s"), [])

    def test_no_cache_key_changes(self):
        here = os.path.dirname(os.path.abspath(areascenery.__file__))
        for n in ("areascenery.py", "areas.py", "earthd.py"):
            self.assertNotIn(n, revisit.source_closure(here))


class Server(StubServer):
    def __init__(self):
        super().__init__()
        self.bad = None                 # a far kind with a tile that fails in every step
        self.veg, self.scenery, self.refuse, self.moving = object(), [], set(), False

    def far_geo_ok(self):
        return True

    def driving(self):
        return self.moving

    def prebuild_trees(self, x, y):
        self.scenery.append(("trees", x, y))
        return [f"t{x}_{y}", None if (x, y) in self.refuse else f"u{x}_{y}"], None

    def prebuild_far(self, kind, z, x, y):
        self.scenery.append((kind, x, y))
        bad = kind == self.bad
        return [f"{kind}{x}_{y}", *([None] if bad else [])], OSError("no heights at 14/4711/6262") if bad else None


class AreaTest(unittest.TestCase):
    def setUp(self):
        # (Areas.close does not wait for its thread, which may still write its list while the folder is deleted: Windows)
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        self.dir = d.name
        import roadz
        self.addCleanup(setattr, roadz, "PROVIDER", roadz.PROVIDER)
        self.addCleanup(setattr, revisit, "CACHE_DIR", revisit.CACHE_DIR)
        for name, v in (("IDLE_WAIT_S", 0.01), ("STATUS_S", 0.0), ("PASS_RETRY_S", 0.0)):
            p = mock.patch.object(areas, name, v)
            p.start()
            self.addCleanup(p.stop)

    def go(self, s, **kw):
        a = areas.Areas(self.dir, s)
        self.addCleanup(a.close)
        a.start()
        ok, aid = a.add(*BOX, name="Town", mode="world", **kw)
        self.assertTrue(ok, aid)
        return a

    def done(self, a):
        self.assertTrue(wait_for(lambda: a.areas[0]["complete"], 60), a.areas[0]["msg"])
        with a.lock:                    # (its list of keys is written in the same hold)
            pass

    def test_part_of_the_area(self):
        for fast in (False, True):
            with self.subTest(fast=fast), tempfile.TemporaryDirectory() as self.dir:
                s = Server()
                a = self.go(s, fast=fast)
                self.done(a)
                self.assertEqual({k for k, *_ in s.scenery}, {"trees", *areascenery.KINDS})
                self.assertEqual(len(s.scenery), len(set(s.scenery)))
                self.assertEqual(s.scenery[0][0], "trees")
                pins = areas.pinned_world(self.dir)
                self.assertTrue({"k" + "%d_%d" % t for t in s.built} <= pins)
                self.assertTrue({f"bldpack{x}_{y}" for k, x, y in s.scenery if k == "bldpack"} <= pins)
                outside = set(areas.box_tiles(areascenery.grown(BOX, None, 4800.0)[0])(14, 0))
                self.assertLessEqual({(14, *t) for t in outside}, {k for k, _ in s.mapdata.got})
                a.close()

    def test_estimate(self):
        a, b = areas.Areas(self.dir, StubServer()), areas.Areas(self.dir, Server())
        p, q = a.plan(*BOX, mode="world"), b.plan(*BOX, mode="world")
        self.assertGreater(q["diskBytes"], p["diskBytes"])
        self.assertGreater(q["seconds"], p["seconds"])
        self.assertGreater(q["missing"], p["missing"], "the map cells round it")
        self.assertEqual(a.plan(*BOX), b.plan(*BOX), "the data alone: as before")

    def test_what_cannot_be_kept_is_tried_again(self):
        s = Server()
        cell = areas.box_tiles(BOX)(14, 0)[0]
        s.refuse = {tuple(cell)}
        a = self.go(s)
        self.done(a)
        self.assertEqual(s.scenery.count(("trees", *cell)), areas.MAX_FAILED_PASSES)
        self.assertEqual(a.areas[0]["unavailable"], 1)
        self.assertIn("trees not complete", a.areas[0]["msg"])
        self.assertIn("t%d_%d" % tuple(cell), areas.pinned_world(self.dir))

    def test_a_failing_tile_keeps_the_others_pinned(self):
        for fast in (False, True):
            with self.subTest(fast=fast), tempfile.TemporaryDirectory() as self.dir:
                s = Server()
                s.bad = "bldsky"
                a = self.go(s, fast=fast)
                self.done(a)
                built = {f"bldsky{x}_{y}" for k, x, y in s.scenery if k == "bldsky"}
                self.assertTrue(built and built <= areas.pinned_world(self.dir))
                self.assertEqual(a.areas[0]["unavailable"], len(built))
                self.assertIn("far buildings not complete", a.areas[0]["msg"])
                self.assertNotIn("4711", a.areas[0]["msg"], "no tile numbers: the reason is logged")
                a.close()

    def test_heights_round_the_area_come_ahead(self):
        """Every height tile the far tiles read is a download of the area's own (Dem.predownload: its lane and share of a
        day), in the estimate, and had before the first far tile is built."""
        import dem as demmod
        s = Server()
        a = self.go(s)
        early = []
        real = s.prebuild_far
        s.prebuild_far = lambda *k: (early.append(set(s.dem.got)), real(*k))[1]
        self.done(a)
        hm = a._hm_zooms(BOX)
        n = 0
        for st in a.phase_steps("scenery", BOX):
            if st[0] != "far":
                continue
            z = demmod.GLOBAL_ZOOM if st[4] == "bldhz" else hm(st[2] >> (st[1] - 6), st[3] >> (st[1] - 6))
            want = ({(z, *t) for t in areascenery.under(*st[1:4], z)} if z >= st[1] else
                    {(z, st[2] >> (st[1] - z), st[3] >> (st[1] - z))})
            self.assertLessEqual(want, early[0], st)
            n += 1
        self.assertTrue(n)
        b = areas.Areas(self.dir, Server())
        steps = [st for st in b.steps(BOX, "world") if st[0] in ("dem", "fardem")]
        self.assertEqual(len(steps), len({st[1:] for st in steps}), "each tile once")
        self.assertEqual(dict((h, r) for h, r, _ in b.plan(*BOX, mode="world")["hosts"])["tiles.mapterhorn.com"],
                         len(steps))

    def test_where_there_are_no_fine_heights(self):
        """A tile Mapterhorn has not: the coarser one the builders read instead, ahead too."""
        d = StubServer().dem
        d._path = lambda src, z, x, y: __file__ if z <= 14 else "/nowhere"
        a = areas.Areas(self.dir, types.SimpleNamespace(dem=d))
        st = ("fardem", 16, 18800, 24900)
        self.assertFalse(a._present(st))
        a._fetch({}, st)
        self.assertEqual(d.got, [(16, 18800, 24900), (15, 9400, 12450), (14, 4700, 6225)])
        self.assertTrue(a._present(st))

    def test_too_large_with_its_skyline(self):
        """A long narrow route: its roads and trees are made, its skyline is not, and the list says so."""
        lats, lons = [39.0 + i * 0.1 for i in range(37)], [-77.0] * 37          # 400 km
        s = Server()
        a = areas.Areas(self.dir, s)
        route = {"lat": lats, "lon": lons, "half": 490.0}
        box = areas.route_bounds(route)
        kinds = {st[0] for st in a.phase_steps("scenery", box, route)}
        self.assertEqual(kinds, {"trees"}, "no far tile, no map cell and no heights for one")
        self.assertTrue(a.plan_route(lats, lons, 490.0, "world")["ok"])
        ok, aid = a.add_route(lats, lons, 490.0, mode="world")
        a.areas[0].update(state="running")
        self.assertEqual(a.message()["areas"][0]["msg"], areas.NO_SKYLINE)
        a.areas[0].update(state="done", complete=True)
        self.assertEqual(a.progress()[0]["msg"], areas.NO_SKYLINE)
        short = dict(route, lat=lats[:5], lon=lons[:5])
        self.assertIn("far", {st[0] for st in a.phase_steps("scenery", areas.route_bounds(short), short)})
        ok, aid = a.add_route(short["lat"], short["lon"], 490.0, mode="world")
        a.areas[1].update(state="done", complete=True)
        self.assertEqual(a.progress()[1]["msg"], "")

    def test_what_the_skyline_reads_is_pinned(self):
        a = areas.Areas(self.dir, Server())
        out = next(st for st in a.phase_steps("scenery", BOX) if st[0] == "cell")
        z, x, y = out[1:4]
        keys = [f"mapdata/v1/roads/{z}/{x}/{y}.bin", f"imagery/esri/{z}/{x}/{y}.jpg"]
        self.assertEqual(a.pinned(keys), [False, False])
        self.assertTrue(a.add(*BOX, mode="world")[0])
        self.assertEqual(a.pinned(keys), [True, False])

    def test_not_started_while_driving(self):
        s = Server()
        s.moving = True
        a = self.go(s)
        with mock.patch.object(areas, "DUTY_DRIVE", 1.0):
            self.assertTrue(wait_for(lambda: a.message()["areas"][0]["msg"] == "waiting until you stop", 60))
            self.assertEqual(s.scenery, [])
            s.moving = False
            self.done(a)
        self.assertEqual(a.message()["areas"][0]["msg"], "")

    def test_an_area_saved_before_gets_nothing_unasked(self):
        """An area saved without its scenery: an update that walks it again downloads and builds none of it, whether it was
        done or not. Saved anew it has it, and not one of its road tiles is built again."""
        old = StubServer()
        with mock.patch.object(areas.Areas, "validity", lambda self, a: "old"):
            a = self.go(old)
            self.done(a)
            a.close()
        n = old.prebuilds
        s = Server()
        s.dem, s.mapdata, s.built = old.dem, old.mapdata, old.built
        got = len(s.mapdata.got)
        b = areas.Areas(self.dir, s)
        self.addCleanup(b.close)
        with mock.patch.object(areas.Areas, "validity", lambda self, a: "new"):
            b.start()
            self.assertTrue(wait_for(lambda: b.areas[0].get("valid") == "new" and b.areas[0]["complete"], 60))
            self.assertEqual((s.scenery, len(s.mapdata.got)), ([], got))
            b.areas[0].update(complete=False, state="queued")
            b.wake.set()
            self.done(b)
            self.assertEqual((s.scenery, len(s.mapdata.got)), ([], got))
            ok, aid = b.add(*BOX, name="Again", mode="world")
            self.assertTrue(wait_for(lambda: b.areas[1]["complete"], 60))
        self.assertTrue(s.scenery)
        self.assertGreater(len(s.mapdata.got), got)
        self.assertEqual((old.prebuilds, getattr(s, "prebuilds", 0)), (n, 0))

    def test_an_area_walked_again_and_its_pins(self):
        """After an update an area is looked through again: the list of pinned keys keeps the old ones until every tile was
        seen."""
        s = Server()
        with mock.patch.object(areas.Areas, "validity", lambda self, a: "old"):
            a = self.go(s)
            self.done(a)
            a.close()
        n, pins = s.prebuilds, areas.pinned_world(self.dir)
        with open(os.path.join(self.dir, "areas", "a1.world"), "a") as f:
            f.write("older\n")
        real, seen, shown = s.prebuild_trees, [], []
        s.prebuild_trees = lambda x, y: (seen.append(areas.pinned_world(self.dir)), real(x, y))[1]
        with mock.patch.object(areas.Areas, "validity", lambda self, a: "new"):
            b = areas.Areas(self.dir, s, notify=lambda: shown.append(b.message()["areas"][0]))
            self.addCleanup(b.close)
            b.start()
            self.assertTrue(wait_for(lambda: b.areas[0].get("valid") == "new" and b.areas[0]["complete"], 60))
        self.assertEqual(s.prebuilds, n)
        self.assertTrue(shown and all(m["done"] > 0.4 * m["total"] for m in shown), "never as if it began anew")
        self.assertLessEqual({"trees", "far"}, {m.get("phase") for m in shown})
        self.assertTrue(seen and all(pins | {"older"} <= p for p in seen))
        self.assertTrue(wait_for(lambda: "older" not in areas.pinned_world(self.dir)))

    def test_deleted_meanwhile(self):
        s = Server()
        real = s.prebuild_trees
        s.prebuild_trees = lambda x, y: (time.sleep(0.05), real(x, y))[1]
        a = self.go(s)
        self.assertTrue(wait_for(lambda: s.scenery, 60))
        self.assertTrue(a.command("a1", "delete"))
        self.assertTrue(wait_for(lambda: a.current is None))
        self.assertEqual(areas.pinned_world(self.dir), set())

    def test_the_building_distance_is_remembered(self):
        a = areas.Areas(self.dir, Server())
        n = len(a.steps(BOX, "world"))
        a.areas.append(dict(id="a1", name="", route=None, s=BOX[0], w=BOX[1], n=BOX[2], e=BOX[3], created=0, paused=True,
                            complete=False, total=0, diskBytes=0, mode="data"))
        a.set_far_scale(1.5)
        b = areas.Areas(self.dir, Server())
        self.assertGreater(len(b.steps(BOX, "world")), n)


if __name__ == "__main__":
    unittest.main()
