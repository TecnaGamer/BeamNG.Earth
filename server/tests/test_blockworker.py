"""blockworker.roads_tile: a road tile built in a road process is the tile the server's own thread
builds (roads.build_tile + roadmesh + write_tile with the same inputs), files byte for byte."""
import os
os.environ.setdefault("BNE_REGIONAL_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures",
                                                       "regional"))     # (PR #505's data: the tests' slice)
import sys
import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import blockworker  # noqa: E402
import borderfixtures  # noqa: E402
import fast  # noqa: E402
import roadmesh  # noqa: E402
import roads  # noqa: E402
from test_roads import FRAME, LAT, LON, features  # noqa: E402


def setUpModule():
    borderfixtures.require()        # (no border data: the German read gates' tests would pass on today's reads)


class FakeMapData:
    """The roads layer of the tile's first cell only (every cell the same object would double them)."""

    def __init__(self, feats, first):
        self.feats, self.first = feats, first

    def cell(self, key, layers=(), kind="demand"):
        return SimpleNamespace(layers={"roads": self.feats if key == self.first else None})

    def warm(self, needs, kind="demand"):
        return 0

    def versions(self, buildings=False):    # (part of the revisit cache's key; buildings: as MapData.versions's)
        if buildings:
            import osmcolours
            import osmyears
            return dict(self.versions(), osmyears=osmyears.identity(self), osmcolours=osmcolours.identity(self))
        return {"pipeline": 0}

    def side_prefetch(self, keys):  # (mapdata.MapData's: the props' per-cell sources started early)
        return None


def tmp_cache(test):
    """A revisit cache folder of the test's own (the tiles' keep-for-the-next-visit cache), removed after it."""
    d = tempfile.TemporaryDirectory()
    test.addCleanup(d.cleanup)
    return d.name


class FakeDem:
    def sample(self, lat, lon, zoom, progress=None):
        return np.full(np.shape(lat), 10.0)


class RoadPublishTest(unittest.TestCase):
    @mock.patch.object(blockworker.staging, "REUSE", True)
    def test_replace_once_then_reuse_only_equal_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            src, dest = Path(d, "scratch"), Path(d, "session")
            src.write_bytes(b"first")
            with mock.patch.object(blockworker, "_write_bytes", side_effect=AssertionError("extra copy")):
                blockworker._publish_road_file(str(dest), b"first", str(src))
                self.assertFalse(src.exists())
                blockworker._publish_road_file(str(dest), b"first")
            self.assertEqual(dest.read_bytes(), b"first")
            # Keep a game slot's old bytes even on a same-length replacement.
            slot = Path(d, "slot")
            os.link(dest, slot)
            blockworker._publish_road_file(str(dest), b"other")
            self.assertEqual(dest.read_bytes(), b"other")
            self.assertEqual(slot.read_bytes(), b"first")

    @mock.patch.object(blockworker.staging, "REUSE", True)
    def test_cross_device_fallback_keeps_private_file(self):
        with tempfile.TemporaryDirectory() as d:
            src, dest = Path(d, "scratch"), Path(d, "session")
            src.write_bytes(b"mesh")
            replace = blockworker.staging.replace

            def across(a, b):
                if str(a) == str(src):
                    raise OSError("different volume")
                replace(a, b)

            with mock.patch.object(blockworker.staging, "replace", side_effect=across):
                blockworker._publish_road_file(str(dest), b"mesh", str(src))
            self.assertEqual(dest.read_bytes(), src.read_bytes())


class RoadsTileTest(unittest.TestCase):
    def test_same_as_in_process(self):
        f = features([[(-300, 100), (300, 100)], [(120, -100), (120, 300)]], ["secondary", "residential"])
        keys = roads.cells_of_tile(FRAME, 0, 0)
        md = FakeMapData(f, keys[0])
        blockworker._s = SimpleNamespace(md=md, dem=FakeDem(), widths=None, surface=None, airports=None, sea=None, lock=threading.Lock(),
                                         cache_dir=tmp_cache(self),
                                         bridges={}, anchor=lambda aid, lat, lon: (None, None))
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            got = blockworker.roads_tile(1, LAT, LON, 15, 0, 0, a, "/temp/x", True, 0.05)
            cells = [md.cell(k).layers.get("roads") for k in keys]
            # the server's ground (blockworker.ground: the land off the roads roughened), not the bare DEM
            elev = lambda la, lo: blockworker.ground(FRAME, la, lo, FakeDem().sample(la, lo, 15))   # noqa: E731
            walks = []
            bridges = roads.BridgeProfiles(FRAME, lambda k: md.cell(k).layers.get("roads"), elev)
            import roadwear       # (the worker's default road wear)
            chunks = roads.build_tile(FRAME, 0, 0, cells, elev, None, walks=walks, bridges=bridges,
                                      wear=roadwear.tier_of(None))
            x0, y0, _, _ = roads.tile_bbox(0, 0)
            want = roads.write_tile(b, "/temp/x", 1, 0, 0, chunks, walks,
                                    roadmesh.build(FRAME, chunks, elev, (x0, y0, 0.0), 0.05, clip=roads.tile_bbox(0, 0),
                                                   follow=True),
                                    roadmesh.deck(chunks, (x0, y0, 0.0)))
            self.assertEqual(got[:2], want)
            self.assertEqual(got[2], [], "no gas stations' pads (gas_stations off)")
            self.assertGreater(got[1], 0)
            self.assertEqual(sorted(os.listdir(a)), sorted(os.listdir(b)))
            for name in os.listdir(a):
                self.assertEqual(Path(a, name).read_bytes(), Path(b, name).read_bytes(), name)



class GermanRoutesTest(unittest.TestCase):
    """The cells' road_routes for the German junctions' ref ranks (blockworker._de_routes) reach roads.build_tile and
    navgraph.build the same in a road process and in the server's own thread (earthd.Server's in-process paths:
    --road-processes 0, --block-process off): behind the same gate (a tile near Germany: designs.near; the graph's
    window touching it: designs.reads_here) and over the same cells (the tile's, 200 m round it with the regional pole
    kit on), so a pool tile is the in-process tile there too (a tertiary Kreisstraße a stretch in both)."""
    MUNICH, SALZBURG, BALTIMORE = (48.137, 11.575), (47.800, 13.045), (39.2834, -76.5934)

    def server(self, at, out, on, poles):
        """earthd.Server's in-process stand-in for an anchor at at (test_highway_signs' server())."""
        import earthd
        frame = blockworker.geodesy.EnuFrame(at[0], at[1])
        anchor = SimpleNamespace(id=1, lat=at[0], lon=at[1], frame=frame, zooms=[15], bridges=None, tunnels=None)
        ns = SimpleNamespace(
            mapdata=FakeMapData(None, None), anchors={1: anchor}, road_pool=None, far_bld_pool=None, sign_pool=None,
            gas_stations=False, surface=None, grader_for=lambda a: None, ground=lambda f, la, lo, z: z, dem=FakeDem(),
            grader_lock=threading.Lock(), sea=None, buildings=False, road_widths=None, left_hand=lambda a: False,
            mph=lambda a: False, anchor_q=lambda a: None, buried=lambda a: 0.0, country=lambda a: "DE",
            lamp_region=lambda a: None, keep_fuel_pads=lambda pads: None, airports=None, airports_db=None,
            near_visual="detail", out_dir=out, vfs_dir="/temp/x", sidewalks=False, _tunnel_ground=lambda a, g: None,
            dej_on=on, regional_poles=poles)
        ns.chain_view = lambda *a, **kw: earthd.Server.chain_view(ns, *a, **kw)
        ns.seat_for = lambda *a, **kw: earthd.Server.seat_for(ns, *a, **kw)
        return ns

    def routes(self, kind, at, on=True, poles="off"):
        """(the road process's de_routes, the server thread's) that roads.build_tile (kind "tile": tile (0, 0)) or
        navgraph.build ("graph": round (0, 0)) gets for an anchor at at; _de_routes stands in as [its cells]."""
        import earthd
        import navgraph
        import secrossings
        from unittest import mock
        got = []

        def record(*a, **k):
            got.append(k.get("de_routes", ()))
            return {"nodes": {}, "edges": []}
        blockworker._s = SimpleNamespace(md=FakeMapData(None, None), dem=FakeDem(), widths=None, surface=None,
                                         airports=None, sea=None, lock=threading.Lock(), cache_dir=tmp_cache(self),
                                         bridges={}, anchor=lambda aid, lat, lon: (None, None))
        with mock.patch.object(blockworker, "_de_routes", lambda md, keys: [tuple(sorted(keys))]), \
                mock.patch.object(secrossings, "read", lambda md, frame, keys: None), \
                tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            ns = self.server(at, b, on, poles)
            if kind == "tile":
                with mock.patch.object(roads, "build_tile",
                                       side_effect=lambda *p, **k: got.append(k.get("de_routes", ())) or []):
                    blockworker.roads_tile(1, at[0], at[1], 15, 0, 0, a, "/temp/x", False, 0.0, country="DE",
                                           mph=False, pole_profile=earthd.Server.pole_profile(ns), de_junctions=on)
                    earthd.Server.build_roads_tile(ns, 1, 0, 0)
            else:
                with mock.patch.object(navgraph, "build", record), mock.patch.object(navgraph, "write",
                                                                                     lambda *p: "/temp/x/g.json"):
                    blockworker.navgraph(1, at[0], at[1], 15, 0.0, 0.0, a, "/temp/x", 7, False, False,
                                         {"country": "DE", "de_junctions": on})
                    earthd.Server.build_navgraph(ns, 1, 0.0, 0.0, 7)
        self.assertEqual(len(got), 2, kind)
        return [list(g) for g in got]

    def test_tile_routes_in_process_as_in_a_road_process(self):
        for at, on, poles, near in ((self.MUNICH, True, "off", True), (self.MUNICH, True, "europe", True),
                                    (self.MUNICH, False, "off", False), (self.SALZBURG, True, "off", True),
                                    (self.BALTIMORE, True, "off", False)):
            pool, here = self.routes("tile", at, on, poles)
            self.assertEqual(here, pool, (at, on, poles))
            self.assertEqual(bool(pool), near, (at, on, poles))
        wide = self.routes("tile", self.MUNICH, poles="europe")[0][0]
        self.assertGreater(len(wide), len(self.routes("tile", self.MUNICH)[0][0]), "the kit's 200 m: more cells")

    def test_a_thread_mode_tiles_fault_stays_its_own(self):
        # (tq515, Codex round 1: the in-process road tile, --road-processes 0, ran in no revisit scope: a fault met in
        # it - a cold 3dmr.eu search that failed, a model whose info failed - was the process's, and a build in
        # another thread, clean, was then not kept)
        import earthd
        import revisit
        import threedmr
        cache = tmp_cache(self)

        def build_tile(*a, **k):
            with mock.patch.object(threedmr, "_region_backoff", {}), \
                    mock.patch("threedmr._urllib_fetch", side_effect=OSError("network down")):
                if threedmr.region_ids(0.1, 0.1, cache) != []:
                    raise AssertionError("no models from a failed search")
            return []
        errors = []

        def tracker():
            try:
                earthd.Server.build_roads_tile(ns, 1, 0, 0)
            except BaseException as e:      # (reported in the test's thread)
                errors.append(e)
        with tempfile.TemporaryDirectory() as out, \
                mock.patch.object(roads, "build_tile", side_effect=build_tile) as built:
            ns = self.server(self.BALTIMORE, out, False, "off")
            with revisit.scope() as other:      # (another build, in this thread, reading nothing that failed)
                t = threading.Thread(target=tracker)
                t.start()
                t.join()
            self.assertEqual(errors, [])
            self.assertEqual(built.call_count, 1)
        self.assertTrue(other.kept_until()[0], "the road tile's fault is its own build's")

    def test_graph_routes_in_process_as_in_a_road_process(self):
        for at, on, want in ((self.MUNICH, True, True), (self.MUNICH, False, False), (self.SALZBURG, True, False)):
            pool, here = self.routes("graph", at, on)
            self.assertEqual(here, pool, (at, on))
            self.assertEqual(bool(pool), want, (at, on))


class MappedLampsTest(unittest.TestCase):
    """The mapped street lamps worldprops.tile_props makes reach roads.build_tile (97d0bcf2 had dropped them from the
    call: the road builder then guessed lamps along every mapped street and drew the mapped ones beside them)."""

    def test_road_tile_gets_the_mapped_lamps(self):
        import worldprops
        from unittest import mock
        row = ["streetlight", 10.0, 20.0, 0.0, 90.0, 1.0, 9.0, 0.0]
        got = []
        blockworker._s = SimpleNamespace(md=FakeMapData(None, None), dem=FakeDem(), widths=None, surface=None,
                                         airports=None, sea=None, lock=threading.Lock(), cache_dir=tmp_cache(self),
                                         bridges={}, anchor=lambda aid, lat, lon: (None, None))

        def props(frame, tx, ty, md, elev, lamps=None, **kw):
            lamps.append(row)
            return [], set()
        with mock.patch.object(worldprops, "tile_props", props), \
                mock.patch.object(roads, "build_tile", side_effect=lambda *p, **k: got.append(k.get("mapped_lamps")) or []), \
                tempfile.TemporaryDirectory() as out:
            blockworker.roads_tile(1, LAT, LON, 15, 0, 0, out, "/temp/x", False, 0.0, buildings=True)
        self.assertEqual(got, [[row]])

    def test_the_lamps_get_the_land_cover_widths_and_driving_side_the_road_builder_gets(self):
        import worldprops
        from unittest import mock
        seen, built = [], []
        widths = lambda *a: None    # noqa: E731 (a stand-in for the measured widths)
        blockworker._s = SimpleNamespace(md=FakeMapData(None, None), dem=FakeDem(), widths=widths, surface=None,
                                         airports=None, sea=None, lock=threading.Lock(), cache_dir=tmp_cache(self),
                                         bridges={}, anchor=lambda aid, lat, lon: (None, None))

        def props(frame, tx, ty, md, elev, lamps=None, spec_args=None):
            seen.append(spec_args)
            return [], set()
        with mock.patch.object(worldprops, "tile_props", props), \
                mock.patch.object(roads, "build_tile", side_effect=lambda *p, **k: built.append((p[5], k.get("widths"), k.get("left_hand"))) or []), \
                tempfile.TemporaryDirectory() as out:
            blockworker.roads_tile(1, LAT, LON, 15, 0, 0, out, "/temp/x", False, 0.0, buildings=True, left_hand=True)
        self.assertEqual(seen, [(built[0][0], built[0][1], built[0][2])], "the arguments of roads.build_tile's road_specs")
        self.assertEqual((seen[0][1], seen[0][2]), (widths, True))


class NavgraphTest(unittest.TestCase):
    """blockworker.navgraph: the graph built in a road process is the one navgraph.build makes with the same inputs
    (the server's way), its file written and the rules passed through."""

    def test_same_graph(self):
        import json
        import mapcells
        import navgraph
        f = features([[(-300, 100), (300, 100)], [(120, -100), (120, 300)]], ["secondary", "residential"])
        w = navgraph.WINDOW_M + 200.0
        la, lo, _ = FRAME.enu_to_geodetic(np.array([-w, w]), np.array([-w, w]), 0.0)
        keys = mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max()))
        md = FakeMapData(f, keys[0])
        blockworker._s = SimpleNamespace(md=md, dem=FakeDem(), widths=None, surface=None, airports=None, sea=None,
                                         lock=threading.Lock(), bridges={}, anchor=lambda aid, lat, lon: (None, None),
                                         cache_dir=tmp_cache(self))
        rules = {"rightHandDrive": False, "mph": True}
        with tempfile.TemporaryDirectory() as out:
            path, n_nodes, n_edges = blockworker.navgraph(1, LAT, LON, 15, 0.0, 0.0, out, "/temp/x", 7, False, True,
                                                          rules)
            self.assertEqual(path, "/temp/x/navgraph_1_7.json")
            got = json.loads(Path(out, "navgraph_1_7.json").read_text())
        elev = lambda la_, lo_: blockworker.ground(FRAME, la_, lo_, FakeDem().sample(la_, lo_, 15))   # noqa: E731
        want = navgraph.build(FRAME, [md.cell(k).layers.get("roads") for k in keys], elev, (0.0, 0.0), None,
                              decks={}, widths=None, left_hand=False, mph=True)
        want["rules"] = rules
        self.assertEqual(got, json.loads(json.dumps(navgraph.short_ids(want), separators=(",", ":"))))
        self.assertGreater(n_nodes, 2)
        self.assertEqual((n_nodes, n_edges), (len(want["nodes"]), len(want["edges"])))


class GermanReadGateTest(unittest.TestCase):
    """The German read gates in a road process: Overture's nodes (secrossings.read) for a road tile or a
    road graph when the German junction signs are on and the box it decides touches Germany (the tile's own ± its
    junctions' reach, roads.NEAR_M; the graph's window): one of its corners or its centre inside (or a point of
    designs.GRID_M's grid). Off: Germany's border data untouched, no read; outside Germany: no read."""
    MUNICH, SALZBURG = (48.137, 11.575), (47.800, 13.045)

    def reads(self, kind, at, on=True, west_of=None):
        """Whether the road tile (0, 0) or the road graph round (0, 0) of an anchor at (lat, lon) at reads the nodes;
        west_of: Germany patched to the half-plane west of this frame-local x (m)."""
        import contextlib
        import navgraph
        import secrossings
        import germany
        from unittest import mock
        calls = []
        blockworker._s = SimpleNamespace(md=FakeMapData(None, None), dem=FakeDem(), widths=None, surface=None,
                                         airports=None, sea=None, lock=threading.Lock(), cache_dir=tmp_cache(self),
                                         bridges={}, anchor=lambda aid, lat, lon: (None, None))
        with contextlib.ExitStack() as st:
            st.enter_context(mock.patch.object(secrossings, "read", lambda md, frame, keys: calls.append(keys)))
            if west_of is not None:
                frame = blockworker.geodesy.EnuFrame(at[0], at[1])
                cut = float(frame.enu_to_geodetic(np.array(float(west_of)), np.array(0.0), 0.0)[1])
                st.enter_context(mock.patch.object(germany, "contains",
                                                   lambda lon, lat: np.atleast_1d(np.asarray(lon, float) <= cut)))
            elif not on:            # (off: the border data is not to be asked at all)
                import countrybounds

                def untouched(*a, **k):
                    raise AssertionError("Germany's border data asked with the setting off")
                st.enter_context(mock.patch.object(germany, "contains", untouched))
                st.enter_context(mock.patch.object(countrybounds, "bundled", untouched))
            out = st.enter_context(tempfile.TemporaryDirectory())
            if kind == "tile":
                blockworker.roads_tile(1, at[0], at[1], 15, 0, 0, out, "/temp/x", True, 0.05, country="DE",
                                       de_junctions=on)
            else:
                st.enter_context(mock.patch.object(navgraph, "build", lambda *a, **k: {"nodes": {}, "edges": []}))
                blockworker.navgraph(1, at[0], at[1], 15, 0.0, 0.0, out, "/temp/x", 7, False, True,
                                     {"country": "DE", "de_junctions": on})
        return bool(calls)

    def test_off_reads_nothing(self):
        for kind in ("tile", "graph"):
            self.assertFalse(self.reads(kind, self.MUNICH, on=False), kind)

    def test_in_germany(self):
        for kind in ("tile", "graph"):
            self.assertTrue(self.reads(kind, self.MUNICH), kind)

    def test_outside_germany(self):
        for kind in ("tile", "graph"):
            self.assertFalse(self.reads(kind, self.SALZBURG), kind)

    def test_a_tile_across_the_border(self):
        """Tile (0, 0) is x 0 .. 256: its centre outside, Germany 20 m west of it, within its junctions' reach
        (roads.NEAR_M, 40 m): read; 60 m west, past the reach: not."""
        self.assertTrue(self.reads("tile", self.MUNICH, west_of=-20.0))
        self.assertFalse(self.reads("tile", self.MUNICH, west_of=-60.0))

    def test_the_graph_gets_the_cells_routes_in_germany(self):
        """The road graph's German context has the cells' road_routes (designs.context's ref ranks, as the road
        tiles': blockworker._de_routes over its window's cells) where its window touches Germany; none off or
        outside."""
        import navgraph
        from unittest import mock
        layer = object()
        for at, on, want in ((self.MUNICH, True, [layer]), (self.MUNICH, False, ()), (self.SALZBURG, True, ())):
            got = {}
            blockworker._s = SimpleNamespace(md=FakeMapData(None, None), dem=FakeDem(), widths=None, surface=None,
                                             airports=None, sea=None, lock=threading.Lock(), cache_dir=tmp_cache(self),
                                             bridges={}, anchor=lambda aid, lat, lon: (None, None))
            with mock.patch.object(blockworker, "_de_routes", lambda md, keys: [layer] if keys else []), \
                    mock.patch.object(navgraph, "build", lambda *a, **k: got.update(k) or {"nodes": {}, "edges": []}), \
                    tempfile.TemporaryDirectory() as out:
                blockworker.navgraph(1, at[0], at[1], 15, 0.0, 0.0, out, "/temp/x", 7, False, True,
                                     {"country": "DE", "de_junctions": on})
            self.assertEqual(list(got.get("de_routes", ())), list(want), (at, on))
            self.assertIs(got["de_on"], on)

    def test_a_graph_window_across_the_border(self):
        """The graph's window is (0, 0) +- navgraph.WINDOW_M + 200 m: Germany 50 m inside its west edge: read; 50 m past
        it: not."""
        import navgraph
        w = navgraph.WINDOW_M + 200.0
        self.assertTrue(self.reads("graph", self.MUNICH, west_of=-(w - 50.0)))
        self.assertFalse(self.reads("graph", self.MUNICH, west_of=-(w + 50.0)))


class BridgeSkinTest(unittest.TestCase):
    """An anchor's skin with the approaches of an imported bridge (#1615): kept with the content's hash, the ground box
    and its seat's key, and shown again only while all three hold."""

    BRIDGES = [(7654, [1.0, 2.0, 0.0], {"ax": 0, "z": np.array([[1.0, np.nan]])}, (0, -1.0, 0.0, 0.0, (-1.0, 1.0), None),
                [(3.0, 4.0, 8.0, "road_asphalt_2lane", np.array([[3.0, 4.0, 8.0], [60.0, 4.0, 8.0]]))], [])]

    def setUp(self):
        import geotiles
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.out = d.name
        self.tile = geotiles.geobox(*geotiles.tile_of(LAT, LON)[-2:])
        self.seat = SimpleNamespace(key=("deckseat", 1, "a"), cacheable=True)

    def show(self, mark, inputs, models=True, stale=False):
        """_geo_skin of a kept skin with this mark: its digest, or "built" when it was made again."""
        import revisit
        name = blockworker.geo_names(self.tile.key, 1)["json"]
        kept = ({name: b'{"anchorId":1}'}, {"h": "kept", **({"bridge": mark} if mark else {})})
        with mock.patch.object(blockworker, "_s", SimpleNamespace(cache_dir=self.out)), \
                mock.patch.object(blockworker, "_tile_seat", return_value=None), \
                mock.patch.object(blockworker, "_skin_key", return_value="k"), \
                mock.patch.object(blockworker, "_skin_inputs", return_value=inputs) as read, \
                mock.patch.object(blockworker, "_bridge_ground", return_value=(None, self.seat)), \
                mock.patch.object(blockworker, "_geo_skin_build", return_value=None) as build, \
                mock.patch.object(revisit, "ON", True), mock.patch.object(revisit, "load", return_value=kept), \
                mock.patch.object(revisit, "stale_only", return_value=stale):
            got = blockworker._geo_skin(1, LAT, LON, 15, self.tile.gx, self.tile.gy, self.out, "/v", True, 0.0, 0.1,
                                        lambda *a: None, ckey="c", models=models)
        self.read = read.call_count
        return "built" if build.called else got[1]["h"]

    def test_an_ordinary_skin_reads_nothing_more(self):
        self.assertEqual(self.show(None, {}, models=False), "kept")
        self.assertEqual(self.read, 0)

    def test_the_kept_skin_must_be_the_content_s_on_the_same_seat(self):
        import revisit
        mark = ["h1", [0.0, 0.0, 1.0, 1.0], ["deckseat", "1", "a"]]
        self.assertEqual(self.show(mark, {"bridge_hash": "h1"}), "kept")
        self.assertEqual(self.show(None, {}), "kept", "a model that is no bridge")
        self.assertEqual(self.show(mark, {"bridge_hash": "h2"}), "built", "another content")
        self.assertEqual(self.show(None, {"bridge_hash": "h1"}), "built", "an old skin without the approaches")
        self.assertEqual(self.show(mark, None, stale=True), "kept")
        self.assertEqual(self.read, 0, "an older generation's skin: not this session's content")
        self.seat.key = ("deckseat", 1, "b")
        self.assertEqual(self.show(mark, {"bridge_hash": "h1"}), "built", "another seat")
        with self.assertRaises(revisit.StaleMiss):
            self.show(mark, None, stale=True)

    def test_the_prebuild_asks_the_same(self):
        import revisit
        mark = ["h1", [0.0, 0.0, 1.0, 1.0], ["deckseat", "1", "a"]]
        def load(_dir, kind, _k):
            return {}, {"bridge": "h1" if kind == "roadsg" else mark}
        with mock.patch.object(blockworker, "_s", SimpleNamespace(cache_dir=self.out)), \
                mock.patch.object(blockworker, "_geo_content_key", return_value="c"), \
                mock.patch.object(blockworker, "_tile_seat", return_value=None), \
                mock.patch.object(blockworker, "_skin_key", return_value="k"), \
                mock.patch.object(blockworker, "_models_key", return_value=("3dmr", "x")), \
                mock.patch.object(blockworker, "_bridge_ground", return_value=(None, self.seat)), \
                mock.patch.object(blockworker, "roads_geo") as build, \
                mock.patch.object(revisit, "has", return_value=True), mock.patch.object(revisit, "load", side_effect=load):
            ask = lambda: blockworker.prebuild_geo_skin(1, LAT, LON, 15, self.tile.gx, self.tile.gy, 15, self.out, "/v",
                                                        True, 0.0, True, False, False, 0.1, True)
            self.assertEqual(ask(), {"content": True, "skin": True})
            build.assert_not_called()
            self.seat.key = ("deckseat", 1, "b")
            self.assertEqual(ask(), {"content": True, "skin": False})
            build.assert_called_once()

    def test_the_inputs_survive_the_session_file(self):
        import pickle
        import plainpickle
        p = os.path.join(self.out, "x.pkl")
        Path(p).write_bytes(pickle.dumps(self.BRIDGES, protocol=4))
        with open(p, "rb") as f:
            back = plainpickle.load(f)
        self.assertEqual(blockworker._bridge_inputs_hash(back), blockworker._bridge_inputs_hash(self.BRIDGES))

    def test_the_bridges_roads_come_with_the_cells_their_approaches_reach(self):
        import buildings
        import mapcells
        import revisit
        import threedmr
        frame, ends = self.tile.frame, {7654: [(3.0, 4.0, 8.0)]}
        own = [mapcells.cells_for_frame_box(frame, (2.0, 3.0, 4.0, 5.0))[0]]
        for kernel, error, faults in ((object(), None, 0), (None, None, 1), (object(), ValueError("no roads"), 1)):
            loaded = []
            with mock.patch.object(blockworker, "_s", SimpleNamespace(widths=None)), \
                    mock.patch.object(threedmr, "BRIDGE_APPROACH_MAX_M", 5000.0), \
                    mock.patch.object(threedmr, "bridge_approach_kernel", return_value=kernel), \
                    mock.patch.object(buildings, "bridge_approach_roads", side_effect=error,
                                      return_value=({7654: "road"}, {7654: "paint"})) as roads, \
                    mock.patch.object(revisit, "fault") as fault:
                got = blockworker._model_bridge_roads(frame, ["own"], own, lambda key: loaded.append(key) or key, ends,
                                                      None, False, None)
            self.assertEqual(got, ({}, {}) if faults else ({7654: "road"}, {7654: "paint"}))
            self.assertEqual(fault.call_count, faults)
            if kernel is not None:
                self.assertGreater(len(loaded), 0)
                self.assertNotIn(own[0], loaded)
                self.assertEqual(roads.call_args.args[1], ["own", *loaded])

    def test_an_approach_that_does_not_fit_keeps_the_standard_collider(self):
        import revisit
        import threedmr
        plate = {"verts": np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]]), "tris": np.array([[0, 1, 2]])}
        names = blockworker.geo_names(self.tile.key, 1)
        bridges = [(1, np.zeros(3), {}, None, [], [])]
        for answers, shown, faults in (([None, plate], True, 0), ([None, None], False, 1)):
            data = {}
            with mock.patch.object(threedmr, "write_bridge_deck", side_effect=answers), \
                    mock.patch.object(revisit, "fault") as fault:
                blockworker._write_bridge_skin(data, names, self.out, "/v", self.tile, self.tile.frame, bridges,
                                               np.zeros(3), None, .1)
            self.assertEqual(("modelRampCol" in data, fault.call_count), (shown, faults))


class SkinInputsTest(unittest.TestCase):
    """A geotile's skin inputs kept in memory hold only while its session file is the one they came from: a content
    restored from the revisit cache (the German junction signs switched back), by this road process or another,
    replaces the file, and the skin reads the restored inputs, not the other setting's."""

    def test_a_replaced_session_file_is_read_again(self):
        import pickle
        out = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(out, ignore_errors=True))
        key = "test_skin_inputs"
        p = os.path.join(out, blockworker.geo_names(key)["inputs"])
        self.addCleanup(lambda: blockworker._geo_inputs.pop(key, None))
        built = []
        blockworker._write_bytes(p, pickle.dumps({"h": "us"}))
        self.assertEqual(blockworker._skin_inputs(key, out, lambda: built.append(1))["h"], "us")
        self.assertEqual(blockworker._skin_inputs(key, out, lambda: built.append(1))["h"], "us", "kept")
        blockworker._write_bytes(p, pickle.dumps({"h": "de"}))    # (restored: the other setting's, as large)
        self.assertEqual(blockworker._skin_inputs(key, out, lambda: built.append(1))["h"], "de")
        os.remove(p)
        self.assertIsNone(blockworker._skin_inputs(key, out, lambda: built.append(1)), "gone: built again")
        self.assertEqual(built, [1])

    def test_used_inputs_survive_capacity_and_can_be_shed(self):
        import pickle

        rebuild = mock.Mock(side_effect=AssertionError("skin file already present"))
        with tempfile.TemporaryDirectory() as out, mock.patch.object(blockworker, "_geo_inputs", {}), \
                mock.patch.object(blockworker, "_geo_graders", {"frame": object()}), \
                mock.patch.object(blockworker, "GEO_INPUTS_KEPT", 2):
            for key in ("a", "b", "c"):
                p = os.path.join(out, blockworker.geo_names(key)["inputs"])
                blockworker._write_bytes(p, pickle.dumps({"h": key}))
            used = blockworker._skin_inputs("a", out, rebuild)
            blockworker._skin_inputs("b", out, rebuild)
            self.assertIs(blockworker._skin_inputs("a", out, rebuild), used)
            blockworker._skin_inputs("c", out, rebuild)
            self.assertEqual(list(blockworker._geo_inputs), ["a", "c"])
            im = mock.Mock()
            blockworker._State._clear_scene_memory(SimpleNamespace(image_sources={"chain": im}))
            im.clear_memory.assert_called_once_with()
            self.assertFalse(blockworker._geo_inputs or blockworker._geo_graders)
            self.assertEqual(blockworker._skin_inputs("a", out, rebuild), used)
            rebuild.assert_not_called()


class GermanCacheKeyTest(unittest.TestCase):
    """The revisit keys of a road tile and of a geotile's content with the German junction signs: off, or on away
    from germany.BOX, the key's parts exactly as before (the setting's bool last; the border data not asked);
    on near Germany, also germany.signature(), so a tile built without the border data is built again with it."""
    MUNICH, BALTIMORE = (48.137, 11.575), (39.2834, -76.5934)

    def setUp(self):
        blockworker._s = SimpleNamespace(md=None, cache_dir=tmp_cache(self))

    def parts(self, kind, at, on):
        """The parts revisit.key is given for the road tile (0, 0) of an anchor at at, or the geotile under at."""
        import revisit
        from unittest import mock
        got = []
        with mock.patch.object(revisit, "key", lambda *p: got.append(p) or "k"), \
                mock.patch.object(blockworker, "_revisit_tile", lambda *a, **k: None), \
                tempfile.TemporaryDirectory() as out:
            if kind == "tile":
                blockworker._roads_tile_cached(1, at[0], at[1], 15, 0, 0, out, "/temp/x", True, 0.05, False, False,
                                               True, None, False, 0.0, None, "DE", None, de_junctions=on)
            else:
                import geotiles
                blockworker._geo_content_key(geotiles.key(*geotiles.tile_of(*at)), 15, True, False, True, False, 0.0,
                                             None, "DE", models_dir=out, de_junctions=on)
        self.assertEqual(len(got), 1)
        return got[0]

    def test_off_and_away_as_before(self):
        import countrybounds
        import regionaldata
        import roadsurf
        from unittest import mock

        def refused(*a, **k):
            raise AssertionError("the border data asked")
        for kind in ("tile", "geo"):
            with mock.patch.object(countrybounds, "bundled", refused), \
                    mock.patch.object(countrybounds, "signature", refused), \
                    mock.patch.object(regionaldata, "manifest", refused), \
                    mock.patch.object(roadsurf, "ON", False):    # (photo verdicts: the machine's own cache)
                off = self.parts(kind, self.MUNICH, False)
                away = self.parts(kind, self.BALTIMORE, True)
                away_off = self.parts(kind, self.BALTIMORE, False)
            self.assertIs(off[-1], False, kind)
            self.assertIs(away[-1], True, kind)
            self.assertEqual(away[:-1], away_off[:-1], kind)
            self.assertEqual(len(away), len(off), kind)

    def test_near_germany_names_the_border_data(self):
        import countrybounds
        import germany
        from unittest import mock
        for kind in ("tile", "geo"):
            off, on = self.parts(kind, self.MUNICH, False), self.parts(kind, self.MUNICH, True)
            self.assertEqual(on[:-2], off[:-1], kind)
            self.assertEqual(on[-2:], (True, germany.signature()), kind)
            self.assertFalse(on[-1].endswith(germany.ABSENT), kind)
            with mock.patch.object(countrybounds, "bundled", return_value=countrybounds.Absent()):
                absent = self.parts(kind, self.MUNICH, True)
            self.assertEqual(absent[-1], on[-1] + germany.ABSENT, kind)


class NoiseFetcher:
    """Every imagery source tile a seeded noise JPEG."""

    def register_chain(self, *a):
        pass

    def miss_alive(self, miss, url):
        return False

    def get(self, url, kind="demand"):
        import io
        import zlib
        from PIL import Image
        rng = np.random.default_rng(zlib.crc32(url.encode()))
        buf = io.BytesIO()
        Image.fromarray(rng.integers(20, 220, (256, 256, 3), dtype=np.uint8)).save(buf, "JPEG")
        return SimpleNamespace(body=buf.getvalue(), elapsed=0.01)


class FarTileTest(unittest.TestCase):
    """blockworker.far_tile: the texture from the imagery on disk is the one the server renders, byte for byte; with
    a tile not on disk, none (the server renders it)."""

    def test_texture_from_disk(self):
        import farfield
        import imagery
        import rockface

        Fetcher = NoiseFetcher
        layout = farfield.Layout(cells=64)
        tile = farfield.Tile(3, 1, -2)
        px = 128
        with tempfile.TemporaryDirectory() as cache, tempfile.TemporaryDirectory() as out:
            blockworker._s = SimpleNamespace(dem=FakeDem(), md=None, widths=None, surface=None, airports=None, sea=None,
                                             cache_dir=cache, image_sources={},
                                             anchor=lambda aid, lat, lon: (None, None))
            tex = {"path": os.path.join(out, "worker.dds"), "px": px, "chain": ["usgs"], "tone": 1.0,
                   "leaf_on": True, "season_mode": "off"}
            built, got = blockworker.far_tile(1, LAT, LON, tile, 12, None, 11, True, layout, tex)
            self.assertIsNone(got, "nothing on disk: the server renders it")
            im = imagery.Imagery(os.path.join(cache, "imagery"), ("usgs",), fetcher=Fetcher())
            x0, y0, _, _ = tile.bbox
            sq = imagery.gutter_square(x0, y0, tile.size, px)
            rgb, used = im.render(FRAME, *sq, px)
            g = np.asarray(built.grid)
            rgb = rockface.rock(rgb, FRAME, *sq, g, x0, y0, tile.size / (g.shape[1] - 1))
            n = imagery.write_dds(os.path.join(out, "server.dds"), rgb, imagery.FAR_SRGB)
            built2, got = blockworker.far_tile(1, LAT, LON, tile, 12, None, 11, True, layout, tex)
            self.assertIsNotNone(got, "the tiles on disk now")
            self.assertEqual(got[0], n)
            self.assertEqual(set(got[1]), set(used))
            self.assertEqual(Path(out, "worker.dds").read_bytes(), Path(out, "server.dds").read_bytes())


class BasePhotoTest(unittest.TestCase):
    """blockworker.base_photo: the block's base photo from the imagery on disk is the one earthd.write_base renders
    (render, rock faces, PNG), and its packed copy is in the game's cache; with a tile not on disk, none."""

    def test_photo_from_disk(self):
        import heightmap
        import imagery
        import rockface
        import terraincache
        x0, y0, size, px = -512.0, -512.0, 1024.0, 256
        with tempfile.TemporaryDirectory() as cache, tempfile.TemporaryDirectory() as out, \
                tempfile.TemporaryDirectory() as user:
            blockworker._s = SimpleNamespace(dem=FakeDem(), md=None, cache_dir=cache, image_sources={})
            tex = {"chain": ["usgs"], "tone": 1.0, "leaf_on": True, "season_mode": "off"}
            args = (LAT, LON, x0, y0, size, px, tex, True, 15, os.path.join(out, "worker.png"),
                    (user, "/temp/x/worker.png", "/levels/x/ao.png", 251))
            self.assertIsNone(blockworker.base_photo(*args), "nothing on disk: the server renders it")
            im = imagery.Imagery(os.path.join(cache, "imagery"), ("usgs",), fetcher=NoiseFetcher())
            rgb, used = im.render(FRAME, x0, y0, size, px, set())
            n = 65
            xs = x0 + np.arange(n) * (size / (n - 1))
            ys = y0 + np.arange(n) * (size / (n - 1))
            _, U = heightmap.surface(FRAME, lambda la, lo: FakeDem().sample(la, lo, 15), xs, ys)
            rgb = rockface.rock(np.asarray(rgb, np.uint8), FRAME, x0, y0, size, U, x0, y0, size / (n - 1))
            Path(out, "server.png").write_bytes(terraincache.stored_photo(rgb))   # (as earthd.write_base)
            got = blockworker.base_photo(*args)
            self.assertIsNotNone(got, "the tiles on disk now")
            np.testing.assert_array_equal(got[0], rgb)
            self.assertEqual(set(got[1]), set(used))
            self.assertEqual(got[2], set())
            self.assertEqual(Path(out, "worker.png").read_bytes(), Path(out, "server.png").read_bytes())
            self.assertTrue(os.path.exists(os.path.join(terraincache.cache_dir(user), terraincache.base_key(
                "/temp/x/worker.png", "/levels/x/ao.png") + ".dds")))


import genground  # noqa: E402


@mock.patch.object(genground, "ON", False)      # (the 1 m photos' path, BNE_GEN_GROUND=off)
class BaseRoutingTest(unittest.TestCase):
    """earthd: the base photo goes to the other lane's block process when the server has no imagery analyses, or the
    player waits for its block (URGENT_ELSEWHERE); else (or a tile missing on disk) it is rendered in the server."""

    def test_routing_and_fallback(self):
        import earthd
        S = earthd.Server
        s = SimpleNamespace(block_pools=[("request", None), ("prefetch", None)], imagery=object(), deshadow=None,
                            colormatch=None)
        self.assertEqual(S._base_process(s, earthd.LANE_REQUEST), "prefetch")
        self.assertEqual(S._base_process(s, earthd.LANE_PREFETCH), "request")
        for k in ("deshadow", "colormatch"):
            # (with the analyses on: there too, from this process's finished tiles; _base_elsewhere)
            self.assertEqual(S._base_process(SimpleNamespace(**{**vars(s), k: object()}), earthd.LANE_PREFETCH),
                             "request", k)
            self.assertEqual(S._base_process(SimpleNamespace(**{**vars(s), k: object()}), earthd.LANE_REQUEST),
                             "prefetch", k)
        self.assertIsNone(S._base_process(SimpleNamespace(**{**vars(s), "block_pools": []}), earthd.LANE_REQUEST))
        # the photo process (PHOTO_PROCESS_MIN_CPUS): a requested block's photo there below FAST_BASE_V; faster, it
        # makes the stand-in first and the photo goes to the other lane as before
        # (a prefetched block's photo there too, at any speed: in the request lane's process it held the next block the
        # game asked for)
        p = SimpleNamespace(**{**vars(s), "photo_pool": "photo", "fast": False})
        self.assertEqual((S._base_process(p, earthd.LANE_REQUEST), S._base_process(p, earthd.LANE_PREFETCH)),
                         ("photo", "photo"))
        p.fast = True
        self.assertEqual((S._base_process(p, earthd.LANE_REQUEST), S._base_process(p, earthd.LANE_PREFETCH)),
                         ("prefetch", "photo"))
        calls = []
        s.base_revisit_key = lambda anchor, cx, cy, snow=None: None     # (revisit off here: no kept base photo)

        def write_base(anchor, cx, cy, photo=None, quick=False, snow=None):
            calls.append((cx, cy))
            photo.append("here")
            return "here.png"
        s.write_base = write_base
        s._base_elsewhere = lambda anchor, cx, cy, pool, photo, plain=False, snow=None: None         # a tile not on disk
        name, photo, _, _ = S._base_photo(s, None, 1, 2, "pool")
        self.assertEqual((name, photo, calls), ("here.png", ["here"], [(1, 2)]))
        s._base_elsewhere = lambda anchor, cx, cy, pool, photo, plain=False, snow=None: photo.append("there") or "there.png"
        name, photo, _, _ = S._base_photo(s, None, 3, 4, "pool")
        self.assertEqual((name, photo, calls), ("there.png", ["there"], [(1, 2)]))

    def test_analyses_on_finished_first(self):
        """With the analyses on: the photo from the finished tiles there (tex fin, not stale); not all finished: a
        block the player waits for (plain) without them there (refreshed later), any other here (None)."""
        import earthd
        S = earthd.Server
        im = SimpleNamespace(chain=[SimpleNamespace(name="eox")], _fin_sigs={}, _fin_sig=lambda src: "sig1")
        tries = []

        def base_in(anchor, cx, cy, pool, photo, fin, rev=0, snow=None):
            tries.append(fin)
            return None if fin and fail[0] else "p.png"
        s = SimpleNamespace(imagery=im, deshadow=object(), colormatch=None, _base_in=base_in)
        fail = [False]
        self.assertEqual(S._base_elsewhere(s, None, 1, 2, "pool", []), "p.png")
        self.assertEqual(tries, [{"eox": "sig1"}])
        fail[0] = True
        tries.clear()
        self.assertIsNone(S._base_elsewhere(s, None, 1, 2, "pool", []))
        self.assertEqual(tries, [{"eox": "sig1"}])
        tries.clear()
        self.assertEqual(S._base_elsewhere(s, None, 1, 2, "pool", [], True), "p.png")
        self.assertEqual(tries, [{"eox": "sig1"}, None])


class AnchorCacheTest(unittest.TestCase):
    """_State.anchor keeps the last ANCHORS_KEPT anchors, never evicting the one just asked for (a late job of an
    older anchor after two newer ones raised KeyError: a BeamMP player's log, 2026-11-10)."""

    def state(self):
        st = blockworker._State.__new__(blockworker._State)
        st.lock = threading.Lock()
        st.chunks, st.graders, st.grading = {}, {}, False
        return st

    def test_newest_kept(self):
        st = self.state()
        for aid in (1, 2, 3):
            st.anchor(aid, 0.0, 0.0)
        self.assertEqual(sorted(st.chunks), [2, 3])

    def test_late_older_anchor(self):
        st = self.state()
        st.anchor(2, 0.0, 0.0)
        st.anchor(3, 0.0, 0.0)
        grader, chunks = st.anchor(1, 0.0, 0.0)      # (raised KeyError: 1)
        self.assertIsNone(grader)
        self.assertIs(chunks, st.chunks[1])
        st.anchor(4, 0.0, 0.0)
        self.assertEqual(sorted(st.chunks), [3, 4])


class FirstCellsTest(unittest.TestCase):
    """A teleport's first block's map cells planned from the request on, a worker process each (earthd.Server
    .plan_first, blockworker.first_cells / plan_first)."""

    def setUp(self):
        import plancache
        import shutil
        self.dir = tempfile.mkdtemp()       # (removed without complaint: the revisit cache's pack may still be open)
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.environ[plancache.RUN_ENV] = "test"
        self.addCleanup(os.environ.pop, plancache.RUN_ENV, None)

    def grader(self, md):
        import grading
        import plancache
        g = grading.Grader(FRAME, md, lambda la, lo: 10.0 + 0.0 * np.asarray(la))
        g.shared = plancache.for_grader(self.dir, g, None, None)
        return g

    def test_the_cells_the_block_plans(self):
        """first_cells names the cells Grader.prepare plans for the block's points (plan_ahead's)."""
        import grading
        import heightmap
        half = 1024 * heightmap.SQUARE / 2
        keys = blockworker.first_cells(LAT, LON, 0.0, 0.0, half)
        xs = np.linspace(-half, half, 5)
        X, Y = np.meshgrid(xs, xs)
        la, lo, _ = FRAME.enu_to_geodetic(X.ravel(), Y.ravel(), 0.0)
        g = grading.Grader(FRAME, None, None)
        want = [k for pl, idx in g.store.planners_of(np.asarray(la), np.asarray(lo))
                for k in pl._keys(np.asarray(la)[idx] if idx is not None else np.asarray(la),
                                  np.asarray(lo)[idx] if idx is not None else np.asarray(lo))]
        self.assertEqual(list(keys), list(dict.fromkeys(want)))
        self.assertGreaterEqual(len(keys), 1)

    def test_planned_once_and_read_by_the_block(self):
        from test_grading import FakeMD
        import xproc
        f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        worker = self.grader(FakeMD(f))                 # (a road tile's process)
        key = [k for pl, idx in worker.store.planners_of(np.asarray(la), np.asarray(lo))
               for k in pl._keys(np.asarray(la), np.asarray(lo))][0]
        st = SimpleNamespace(anchor=lambda aid, lat, lon: (worker, None))
        ranks = []
        real = worker.shared.claim
        worker.shared.claim = lambda k: (ranks.append(xproc._rank("demand")), real(k))[1]
        old, blockworker._s, pri = getattr(blockworker, "_s", None), st, xproc.PRIORITY
        xproc.PRIORITY = 3
        try:
            self.assertIs(blockworker.plan_first(7, LAT, LON, tuple(key), self.dir), True)
            self.assertIs(blockworker.plan_first(7, LAT, LON, tuple(key), self.dir), False, "planned already")
            self.assertEqual(blockworker._FIRST[0], 0)
        finally:
            blockworker._s, xproc.PRIORITY = old, pri
        self.assertEqual(ranks, [(1, 0)], "its claim held at the terrain blocks' priority")
        self.assertEqual(xproc._rank("demand"), (1, int(pri)))
        self.assertTrue(worker.shared.has(key))
        md = FakeMD(f)
        block = self.grader(md)                         # (the block's process reads them)
        block.store.planner_of_cell(key)._cell_plans(key)
        self.assertEqual(md.calls, 0)

    def test_a_cell_being_planned_is_left_to_its_planner(self):
        from test_grading import FakeMD
        f = features([[(-300, 20), (300, 20)]], ["residential"])
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        md = FakeMD(f)
        worker = self.grader(md)
        key = [k for pl, idx in worker.store.planners_of(np.asarray(la), np.asarray(lo))
               for k in pl._keys(np.asarray(la), np.asarray(lo))][0]
        self.assertEqual(worker.shared.claim(key), (None, True))       # (another process plans it now)
        old, blockworker._s = getattr(blockworker, "_s", None), SimpleNamespace(anchor=lambda *a: (worker, None))
        try:
            self.assertIs(blockworker.plan_first(7, LAT, LON, tuple(key), self.dir), False)
        finally:
            blockworker._s = old
            worker.shared.release(key)
        self.assertEqual(md.calls, 0)

    def test_the_warm_loop_stands_by(self):
        """No cell is planned ahead beside a first block's cell in the same process (one interpreter lock)."""
        g = SimpleNamespace(planned=lambda k: False, shared=None)
        self.assertEqual(blockworker._warm_next([(g, "k")], False), (g, "k"))
        src = Path(blockworker.__file__).read_text()
        self.assertIn("job = None if _FIRST[0] > 0 else", src)

    def server(self, pools, road=None, cpus=16):
        import earthd
        s = SimpleNamespace(grading=True, block_pools=pools, road_pool=road, out_dir=self.dir,
                            layout=SimpleNamespace(block=1024))
        return earthd, s

    def test_server_hands_each_cell_to_a_process(self):
        from unittest import mock
        import earthd
        env = mock.patch.dict(os.environ, {"BNE_FIRST_FANOUT": "on"})   # (sharing is off by default, 2026-11-13)
        env.start()
        self.addCleanup(env.stop)

        class Pool:
            def __init__(self, workers):
                self.workers, self.jobs = workers, []

            def submit(self, fn, *args):
                self.jobs.append((fn, args))
                return mock.Mock()
        anchor = SimpleNamespace(id=5, lat=LAT, lon=LON)
        keys = [(14, 1, 1), (14, 2, 1), (14, 1, 2), (14, 2, 2)]
        req, pre, road = Pool(1), Pool(2), Pool(4)
        with mock.patch.object(blockworker, "first_cells", return_value=keys), \
                mock.patch.object(earthd, "sharing_machine", return_value=True), \
                mock.patch.object(earthd, "server_threads", return_value=16):
            _, s = self.server([(req, None), (pre, None)], road)
            self.assertEqual(earthd.Server.plan_first(s, anchor, 0.0, 0.0), 4)
            self.assertEqual(req.jobs, [], "the block's own process is left to the provisional block")
            self.assertEqual([j[1][3] for j in pre.jobs], keys[:2], "the prefetch lane's processes first")
            self.assertEqual([j[1][3] for j in road.jobs], keys[2:], "then the road tiles'")
            self.assertTrue(all(j[0] is blockworker.plan_first and j[1][:3] == (5, LAT, LON) and j[1][4] == self.dir
                                for j in pre.jobs + road.jobs))
            # (a lean layout: one block process for both lanes, two road processes; the rest stays the block's)
            one, road2 = Pool(1), Pool(2)
            _, s = self.server([(one, None), (one, None)], road2)
            self.assertEqual(earthd.Server.plan_first(s, anchor, 0.0, 0.0), 2)
            self.assertEqual((one.jobs, len(road2.jobs)), ([], 2))
            # (off, no worker processes, no grading: none)
            _, s = self.server([], None)
            self.assertEqual(earthd.Server.plan_first(s, anchor, 0.0, 0.0), 0)
            _, s = self.server([(req, None), (pre, None)], road)
            s.grading = False
            self.assertEqual(earthd.Server.plan_first(s, anchor, 0.0, 0.0), 0)
            s.grading = True
            with mock.patch.object(earthd, "FIRST_FANOUT", False):
                self.assertEqual(earthd.Server.plan_first(s, anchor, 0.0, 0.0), 0)
        with mock.patch.object(blockworker, "first_cells", return_value=keys), \
                mock.patch.object(earthd, "sharing_machine", return_value=True), \
                mock.patch.object(earthd, "server_threads", return_value=8):    # (half of its threads at most)
            pre, road = Pool(2), Pool(4)
            _, s = self.server([(req, None), (pre, None)], road)
            self.assertEqual(earthd.Server.plan_first(s, anchor, 0.0, 0.0), 4)
            with mock.patch.object(earthd, "server_threads", return_value=6):
                pre, road = Pool(2), Pool(4)
                _, s = self.server([(req, None), (pre, None)], road)
                self.assertEqual(earthd.Server.plan_first(s, anchor, 0.0, 0.0), 0, "a server on few threads: none")
                self.assertEqual(pre.jobs + road.jobs, [])
        self.assertGreaterEqual(earthd.server_threads(), 1)
        import budget
        with mock.patch.object(blockworker, "first_cells", return_value=keys), \
                mock.patch.object(earthd, "server_threads", return_value=16), \
                mock.patch.dict(os.environ):
            os.environ.pop("BNE_STAGE_SHARE", None)
            os.environ.pop("BNE_FIRST_FANOUT", None)
            with mock.patch.object(os, "cpu_count", return_value=8), mock.patch.object(budget, "small", return_value=True):
                pre, road = Pool(2), Pool(4)        # (a Steam Deck: as before)
                _, s = self.server([(req, None), (pre, None)], road)
                self.assertFalse(earthd.sharing_machine())
                self.assertEqual(earthd.Server.plan_first(s, anchor, 0.0, 0.0), 0)
                os.environ["BNE_FIRST_FANOUT"] = "on"
                self.assertTrue(earthd.sharing_machine(), "asked for")
                os.environ.pop("BNE_FIRST_FANOUT")
            with mock.patch.object(os, "cpu_count", return_value=16), mock.patch.object(budget, "small", return_value=False):
                self.assertFalse(earthd.sharing_machine(), "off by default (2026-11-13) until the share fixes are in")
            with mock.patch.object(os, "cpu_count", return_value=16), mock.patch.object(budget, "small", return_value=True):
                self.assertFalse(earthd.sharing_machine())


class SlopeDem:
    """A tilted DEM (the profile squares' solve sees a grade), any zoom."""

    def sample(self, lat, lon, zoom, progress=None):
        e, n, _ = FRAME.geodetic_to_enu(np.asarray(lat, np.float64), np.asarray(lon, np.float64), 0.0)
        return 40.0 + 0.03 * np.asarray(e) - 0.02 * np.asarray(n)


class MainProcessPinsTest(unittest.TestCase):
    """BNE_ROADSYS=heights and up (the player's surface): the server's own process grades a block itself (an anchor's
    first block while driving: earthd.Server._make_heightmap_here) through the hooks blockworker installs at import in
    every process (grading.PROFILE_PINS = _profile_pins, roadsys.GROUND = plan_elev, roadsys.DISK_FN), which read the
    worker state only the pools' initializer sets (blockworker._s, None there). A player's log, 2026-11-26: from
    Whitehorse on every anchor request failed "during terrain" (_roads_cell: 'NoneType' object has no attribute 'md'),
    asked again every 6 s, and the world stopped loading. The server's process reads its own state (attach_main), and
    grades the points exactly as a worker does."""

    def setUp(self):
        import shutil
        from unittest import mock
        import grading
        import roadshape
        import roadsys
        for obj, name, val in ((roadsys, "HEIGHTS", True), (roadshape, "PROFILE_BUILT", False),
                               (grading, "PROFILE_PINS", blockworker._profile_pins),
                               (roadsys, "GROUND", blockworker.plan_elev), (roadsys, "DISK_FN", blockworker._square_disk),
                               (roadsys, "DISK", None), (blockworker, "_s", None), (blockworker, "_main", None)):
            # (as blockworker's import sets them under BNE_ROADSYS=heights; the server's own state none yet)
            p = mock.patch.object(obj, name, val, create=name == "_main")
            p.start()
            self.addCleanup(p.stop)
        for clear in (roadsys.clear_memory, blockworker._geo_graders.clear, getattr(grading, "_PIN_FAILED", set()).clear):
            clear()
            self.addCleanup(clear)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        # (a street under a motorway bridge, and a second street: every map cell holds them, as test_grading's FakeMD)
        # (690, tq252 R1: a 400 m deck, its street 200 m from either end: dug; the 160 m one's street was at its landing)
        from test_grading import FakeMD
        self.md = FakeMD(features(
            [[(-500, 0), (500, 0)], [(0, -500), (0, 500)], [(-400, 250), (400, 250)]],
            ["residential", "motorway", "secondary"], levels=[(1, 1.0, 0.3, 0.7)], flags=[(1, "is_bridge", 0.3, 0.7)]))
        xs = np.linspace(-180.0, 180.0, 37)
        X, Y = np.meshgrid(xs, xs)
        la, lo, _ = FRAME.enu_to_geodetic(X.ravel(), Y.ravel(), 0.0)
        self.la, self.lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        self.base = SlopeDem().sample(self.la, self.lo, 15)

    def main_heights(self):
        """The heights the server's own process grades (Server.grader_for's grader, as _make_heightmap_here's elev)."""
        import earthd
        import grading
        s = earthd.Server(self.dir, os.path.join(self.dir, "main"), imagery=None, mapdata=self.md, grading=True)
        s.dem = SlopeDem()
        g = s.grader_for(SimpleNamespace(id=1, lat=LAT, lon=LON, frame=FRAME, grader=None))
        return s, g.apply(self.la, self.lo, self.base, grading.ROAD_LIFT)

    @unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 626,
                         "earthfast 626 (roadsys squares, M2) required")
    def test_server_process_grades_as_a_worker(self):
        import grading
        import roadsys
        before = dict(roadsys.STATS)
        calls = grading.PIN_STATS["calls"]
        with self.assertNoLogs("earthd.grading", "WARNING"):
            s, main = self.main_heights()       # (AttributeError: 'NoneType' object has no attribute 'md' before)
        self.assertGreater(grading.PIN_STATS["calls"], calls, "the plans' second stage asked for its pins")
        self.assertGreater(roadsys.STATS["squares"], before["squares"], "the profile squares solved from its map data")
        g = s.grader_for(SimpleNamespace(id=2, lat=LAT, lon=LON, frame=FRAME, grader=None))
        first = g.apply(self.la, self.lo, self.base, grading.ROAD_LIFT, pinned=False)
        self.assertGreater(float(np.abs(main - first).max()), 1.0, "the street under the bridge pinned (dug under it)")
        # (a worker: its own state, plans, squares and stage-1 grader, nothing shared with the server's above)
        roadsys.clear_memory()
        blockworker._geo_graders.clear()
        blockworker._main = None
        blockworker._s = SimpleNamespace(md=self.md, dem=SlopeDem(), grading=True, widths=None, surface=None,
                                         airports=None, sea=None, lids=None, cache_dir=os.path.join(self.dir, "worker"),
                                         lock=threading.Lock())
        worker = blockworker._frame_grader(FRAME).apply(self.la, self.lo, self.base, grading.ROAD_LIFT)
        self.assertEqual(main.tobytes(), worker.tobytes(), "the same heights whichever process grades the block")
        self.assertGreater(float(np.abs(main - self.base).max()), 0.1, "graded under the roads")
        del s

    def test_server_process_profile_mode(self):
        """BNE_ROADSHAPE=profile (P3b): the same hook's bridge chain stores and parts (_chain_store, _cell_bridge_parts,
        _bridge_setup) in the server's own process too."""
        from unittest import mock
        import roadshape
        import roadsys
        with mock.patch.object(roadsys, "HEIGHTS", False), mock.patch.object(roadshape, "PROFILE_BUILT", True), \
                self.assertNoLogs("earthd.grading", "WARNING"):
            _s, got = self.main_heights()       # (AttributeError: 'NoneType' object has no attribute 'lock' before)
        self.assertTrue(np.isfinite(got).all())

    def test_server_state_never_kept_alive(self):
        """The server's state is read while the server lives: after it, none (as before attach_main), and this module's
        memos hold nothing of its grading (the first stage's frame views are kept on its own store)."""
        import gc
        s, _ = self.main_heights()
        self.assertIs(blockworker._st()._server(), s)
        self.assertFalse([g for g in blockworker._geo_graders.values() if g.store is s.plan_store])
        self.assertTrue(s.plan_store.__dict__.get("_frame_views"), "the views on the store")

        class Gone:
            mapdata = object()
        g = Gone()
        blockworker.attach_main(g)
        self.assertIs(blockworker._st().md, Gone.mapdata)
        del g
        gc.collect()
        self.assertIsNone(blockworker._st(), "its server gone: none, as before attach_main")
        self.assertIsNone(blockworker._md_versions())
        blockworker.detach_main()
        self.assertIsNone(blockworker._main)

    def test_pins_failing_grade_on_the_first_stage_not_kept(self):
        """A PROFILE_PINS that throws (any bug in it) no longer fails the block, nor an anchor's first block for
        ever: the points graded on the plans' first stage, the build faulted (not kept), logged once."""
        from unittest import mock
        import grading
        import revisit

        def boom(*a):
            raise AttributeError("'NoneType' object has no attribute 'md'")
        with mock.patch.object(grading, "PROFILE_PINS", boom):
            with self.assertLogs("earthd.grading", "WARNING") as logs, revisit.scope() as b:
                s, got = self.main_heights()
            self.assertFalse(b.complete, "graded without its pins: never kept")
            self.assertEqual(len([r for r in logs.records if "profile pins failed" in r.getMessage()]), 1, "once")
            g = s.grader_for(SimpleNamespace(id=1, lat=LAT, lon=LON, frame=FRAME, grader=None))
            want = g.apply(self.la, self.lo, self.base, grading.ROAD_LIFT, pinned=False)
            self.assertEqual(got.tobytes(), want.tobytes(), "the first stage's heights")
            with mock.patch.object(grading, "PROFILE_PINS", mock.Mock(side_effect=revisit.StaleMiss("block"))):
                with self.assertRaises(revisit.StaleMiss):      # (a build's own control flow passes through)
                    g.apply(self.la, self.lo, self.base, grading.ROAD_LIFT)


class SquareDiskKeyTest(unittest.TestCase):
    """(689, tq240 Codex r240c) The profile squares' disk key (kind "rssq") holds plan_elev's optional inputs: with
    BNE_TUNNEL_LIDS=on only a grading server makes lids (state.lids) and lays them on the squares' ground, so a server
    grading and one not shared a key over different ground; the embankments (embankfield.of) likewise. Neither: the
    key as before."""

    def test_lids_and_embankments_are_in_the_key(self):
        import revisit
        keys = []

        def fake_key(kind, *parts):
            keys.append((kind,) + parts)
            return "k%d" % len(keys)
        md = SimpleNamespace(versions=lambda: {"osm": 1})
        with mock.patch.object(revisit, "ON", True), mock.patch.object(revisit, "key", fake_key), \
                mock.patch.object(revisit, "load", lambda *a: None), \
                mock.patch.object(blockworker, "_main", None):
            for lids, emb in ((None, None), (object(), None), (None, object())):
                with mock.patch.object(blockworker, "_s", SimpleNamespace(cache_dir="/nonexistent", md=md, lids=lids, widths=None)), \
                        mock.patch.object(blockworker.embankfield, "of", lambda st, _e=emb: _e):
                    load, _save = blockworker._square_disk()
                    self.assertIsNone(load("sq"))
        self.assertEqual(keys[0], ("rssq", "sq", {"osm": 1}))
        self.assertEqual(keys[1], ("rssq", "sq", {"osm": 1}, "lids"))
        self.assertEqual(keys[2], ("rssq", "sq", {"osm": 1}, "embank", ""))


class SquareMemoGroundTest(unittest.TestCase):
    """(tq255, Codex r238a #4) A worker made again at the same place with the plan ground's optional inputs changed
    (tunnel lids made only where grading is on) gives the same map stamps and the same plan_elev name: the road
    system's in-process memos (_squares, _pins) took the last state's squares before the disk key (SquareDiskKeyTest)
    was ever read. init hands the new state's ground to roadsys, which lets its memos go and keys them by it."""

    def test_a_new_state_with_lids_never_reads_the_last_ones_squares(self):
        import logging
        from unittest import mock
        roadsys = blockworker._roadsys
        old = getattr(roadsys, "GROUND_STATE", None)
        try:
            for lids, want in ((None, ()), (object(), ("lids",))):
                with roadsys._memo_lock:
                    roadsys._squares[("f", (0, 0), (), "plan_elev")] = "the last state's square"
                    roadsys._pins[("f", (0, 0), "plan_elev")] = ((), ["the last state's pins"])
                with mock.patch.object(blockworker, "_State", lambda *a, _l=lids, **k: SimpleNamespace(grading=_l is not None, lids=_l, widths=None)), \
                        mock.patch.object(blockworker, "_s", None), \
                        mock.patch.object(blockworker.embankfield, "of", lambda st: None):
                    blockworker.init(tempfile.gettempdir(), True, True, True, True, False, None, logging.WARNING)
                self.assertEqual(roadsys.GROUND_STATE, want)
                self.assertEqual(roadsys._squares, {})
                self.assertEqual(roadsys._pins, {})
        finally:
            if old is not None:
                roadsys.set_ground_state(old)

    def test_every_entry_point_hands_the_effective_state(self):
        """(694, tq257, Codex r238b #6) init, attach_main and detach_main each hand roadsys the EFFECTIVE state's ground
        (_st: a worker's state wins over the server's own) through _ground_changed, every memo let go each time
        (attach_main never did: the server's process kept its memos keyed () whatever its lids)."""
        import logging
        from unittest import mock
        roadsys = blockworker._roadsys
        old = roadsys.GROUND_STATE

        def fill():
            for k in ("_squares", "_pins", "_kept_memo", "_views", "_ceil_memo", "_run_memo"):
                getattr(roadsys, k)[("sentinel",)] = "the last state's"

        def empty():
            return not any(getattr(roadsys, k) for k in ("_squares", "_pins", "_kept_memo", "_views", "_ceil_memo", "_run_memo"))

        class Server:
            lids = object()
            mapdata = None
        srv = Server()
        try:
            with mock.patch.object(blockworker, "_s", None), mock.patch.object(blockworker, "_main", None), \
                    mock.patch.object(blockworker.embankfield, "of", lambda st: None):
                fill()
                blockworker.attach_main(srv)
                self.assertEqual(roadsys.GROUND_STATE, ("lids",))
                self.assertTrue(empty())
                fill()
                blockworker.detach_main()
                self.assertEqual(roadsys.GROUND_STATE, ())
                self.assertTrue(empty())
                # (a worker's state in the process: it is the effective one, whoever attaches after it)
                with mock.patch.object(blockworker, "_State", lambda *a, **k: SimpleNamespace(grading=False, lids=None, widths=None)):
                    blockworker.init(tempfile.gettempdir(), True, True, True, True, False, None, logging.WARNING)
                self.assertEqual(roadsys.GROUND_STATE, ())
                fill()
                blockworker.attach_main(srv)
                self.assertEqual(roadsys.GROUND_STATE, (), "the worker's state, not the server's")
                self.assertTrue(empty())
                blockworker.detach_main()
        finally:
            roadsys.set_ground_state(old)


class TestStateAgain(unittest.TestCase):
    def test_a_new_state_never_grades_through_the_last_ones_frames(self):
        """init made again in a process (tools/widecorpus build.py: one per place) starts its geotile frames' graders
        anew: a frame's grader kept from the last state graded with that state's plan store, so a tile's rails came
        out by which frames the places before it had touched (the deck seat's road-tile reads, Birmingham 2026-11-29)."""
        import logging
        from unittest import mock
        kept = SimpleNamespace(store="the last state's plan store")
        blockworker._geo_graders[(52.5, -1.86)] = kept
        try:
            with mock.patch.object(blockworker, "_State", lambda *a, **k: SimpleNamespace(grading=False)), \
                    mock.patch.object(blockworker, "_s", None):
                blockworker.init(tempfile.gettempdir(), True, True, True, True, False, None, logging.WARNING)
                self.assertNotIn((52.5, -1.86), blockworker._geo_graders)
        finally:
            blockworker._geo_graders.pop((52.5, -1.86), None)


class ParentPidTest(unittest.TestCase):
    """GitHub #1389: on Windows the worker must not call os.getppid() (Wine has no PssCaptureSnapshot under it)."""
    def test_windows_reads_multiprocessings_record(self):
        from unittest import mock
        with mock.patch.object(blockworker.os, "name", "nt"), \
                mock.patch.object(blockworker.os, "getppid", side_effect=AssertionError("os.getppid called")), \
                mock.patch.object(blockworker.multiprocessing, "parent_process", return_value=SimpleNamespace(pid=4242)):
            self.assertEqual(blockworker._parent_pid(), 4242)

    def test_windows_outside_multiprocessing_asks_getppid(self):
        # test_process_lifecycle starts init() with subprocess.Popen: its parent guard must still run there.
        from unittest import mock
        with mock.patch.object(blockworker.os, "name", "nt"), \
                mock.patch.object(blockworker.os, "getppid", return_value=777), \
                mock.patch.object(blockworker.multiprocessing, "parent_process", return_value=None):
            self.assertEqual(blockworker._parent_pid(), 777)

    def test_elsewhere_the_parent_is_getppids(self):
        if os.name == "nt":
            self.skipTest("POSIX path")
        self.assertEqual(blockworker._parent_pid(), os.getppid())

    def test_a_spawned_worker_knows_its_parent(self):
        import multiprocessing
        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool(1) as pool:
            self.assertEqual(pool.apply(_spawned_parent), os.getpid())


def _spawned_parent():
    import multiprocessing
    return multiprocessing.parent_process().pid


class MappedRangeBlocks(unittest.TestCase):
    def test_only_a_worker_process_maps_its_range_blocks(self):
        """rangeread.map_blocks: in the server's own process a mapped block's page faults would stall the event loop."""
        import logging
        import rangeread
        for parent in (None, object()):
            with mock.patch.object(blockworker, "_State", lambda *a, **k: SimpleNamespace(grading=False, lids=None, widths=None)), \
                    mock.patch.object(blockworker, "_s", None), \
                    mock.patch.object(blockworker.multiprocessing, "parent_process", lambda _p=parent: _p), \
                    mock.patch.object(blockworker, "_parent_pid", lambda: None), \
                    mock.patch.object(rangeread, "map_blocks") as on:
                blockworker.init(tempfile.gettempdir(), True, True, True, True, False, None, logging.WARNING)
            self.assertEqual(on.called, parent is not None)


if __name__ == "__main__":
    unittest.main()


class SkinFollowTest(unittest.TestCase):
    """(t1k) The road drawn over a deck follows the deck's hand-over (blockworker._skin_follow): a vertex riding the
    old top moves onto the rebuilt one at its own height over it; nothing else moves (where the slab was cleared it
    stays); cdae.patch_verts changes the vertices alone."""

    @staticmethod
    def square(x0, x1, z):
        return np.array([[[x0, -5.0, z], [x1, -5.0, z], [x1, 5.0, z]], [[x0, -5.0, z], [x1, 5.0, z], [x0, 5.0, z]]])

    def test_the_drawn_road_follows_the_rebuilt_slab(self):
        import cdae
        xs = np.arange(0.0, 20.1, 1.0)
        pos = np.c_[np.repeat(xs, 2), np.tile([-2.0, 2.0], len(xs)), np.full(2 * len(xs), 10.01)]
        tris = np.array([[2 * i, 2 * i + 1, 2 * i + 3] for i in range(len(xs) - 1)] +
                        [[2 * i, 2 * i + 3, 2 * i + 2] for i in range(len(xs) - 1)], np.int64)
        blob = cdae.encode(pos, tris, uvs=np.zeros((len(pos), 2)), material="m")
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        path = os.path.join(d, "road.cdae")
        with open(path, "wb") as f:
            f.write(blob)
        old = np.concatenate([self.square(0.0, 20.0, 10.0)])
        # (rebuilt: 0..10 as it was, 10..15 three cm lower, 15..20 cleared)
        new = np.concatenate([self.square(0.0, 10.0, 10.0), self.square(10.0, 15.0, 9.97)])
        ground = (0, -6, 1.0, np.full((13, 22), 9.95))
        self.assertTrue(blockworker._skin_follow(path, (0.0, 0.0, 0.0), [(old, new, [ground])]))
        v = cdae.mesh_arrays([m for m in cdae.decode(open(path, "rb").read())["meshes"] if m["type"] == 0][0])["verts"]
        z = {round(float(x), 3): float(zz) for x, zz in zip(v[:, 0], v[:, 2])}
        self.assertAlmostEqual(z[5.0], 10.01, places=5)                 # (as it was)
        self.assertAlmostEqual(z[12.0], 9.98, places=5)                 # (on the rebuilt slab, its 1 cm over it)
        self.assertAlmostEqual(z[18.0], 10.01, places=5)                # (where the slab was cleared: as it was)
        again = open(path, "rb").read()
        blockworker._skin_follow(path, (0.0, 0.0, 0.0), [(old, new, [ground])])
        self.assertEqual(open(path, "rb").read(), again, "applied to the file it wrote: the same")


class MouthGroundTest(unittest.TestCase):
    def test_no_hole_over_the_ground_a_mouth_hands_over_to(self):
        """(t1k) roads._spare_mouth_ground: tunnel_hole_mask leaves the squares before an underwater box's mouth's
        drop (handover.rs D0_SQUARES) to the ground, as the hand-over does."""
        xy = np.array([[0.0, 0.0], [50.0, 0.0]])
        part = ("t#0", roads.Spec(7.0, "paved", False, "primary", False), xy, np.zeros(2), None)
        mask = np.ones((41, 81), bool)
        x0, y0 = -20.0, -20.0
        roads._spare_mouth_ground(mask, [part], 1, x0, y0, 1.0, {"t#0": 3.0}, {"t#0": (True, False)}, {"t"})
        gx = x0 + np.arange(81)
        gy = y0 + np.arange(41)
        X, Y = np.meshgrid(gx, gy)
        hw = 3.5 + roadmesh.TUNNEL_SHOULDER + roads.TUNNEL_HOLE_MARGIN
        spared = (X < roads.MOUTH_GROUND_SQUARES) & (X > -3.0) & (np.abs(Y) <= hw)
        self.assertFalse(mask[spared].any())
        self.assertTrue(mask[(X >= 2.0)].all(), "inside the box and past its own far end (no mouth): as it was")


class ThreeDmrFirstTest(unittest.TestCase):
    """tq529 D1: a road tile with buildings runs its two 3dmr.eu scans (buildings.tile_models, bridge_footprints)
    right after the NYC tanks' fetch starts, before worldprops.tile_props (whose ground waits on the road plans), and
    road_tile_items gets tile_models' list as custom=. Same 3dmr.eu calls in the same order per job: only the
    wall-clock moves."""

    def build(self):
        import buildings
        import threedmr
        import worldprops
        ev = []
        got = {}
        blockworker._s = SimpleNamespace(md=FakeMapData(None, None), dem=FakeDem(), widths=None, surface=None,
                                         airports=None, sea=None, lock=threading.Lock(), cache_dir=tmp_cache(self),
                                         bridges={}, anchor=lambda aid, lat, lon: (None, None))
        # (model 24: outside tile (0, 0) but within bridge reach: each scan asks its position, neither bakes it)
        mlat, mlon, _ = FRAME.enu_to_geodetic(roads.TILE + 300.0, 100.0, 0.0)

        def props(frame, tx, ty, md, elev, lamps=None, **kw):
            ev.append(("tile_props",))
            elev(np.array([LAT]), np.array([LON]))
            ev.append(("elev",))
            return [], set()

        real_items, real_fps = buildings.road_tile_items, buildings.bridge_footprints
        real_tm = getattr(buildings, "tile_models", None)

        def items(*a, **k):
            ev.append(("road_tile_items",))
            got["custom_given"] = k.get("custom", "absent")
            out = real_items(*a, **k)
            got["custom_out"] = out[1]
            return out

        def fps(*a, **k):
            ev.append(("bridge_footprints",))
            return real_fps(*a, **k)

        def tm(*a, **k):
            ev.append(("tile_models",))
            got["tile_models"] = real_tm(*a, **k)
            return got["tile_models"]

        def under(rows, solids, x0, y0):
            got["solids"] = [(centre, mid) for _plan, centre, mid in solids]
            return rows

        def model_position(mid, cache_dir, iface=None, timeout=30.0, near=None):
            ev.append(("model_position", int(mid)))
            return (float(mlat), float(mlon), False, "api")

        def region_ids(lat, lon, cache_dir, iface=None, timeout=30.0):
            ev.append(("region_ids",))
            return [24]

        def local_models(cache_dir):
            ev.append(("local_models",))
            return []

        def bridge_footprint(mid, cache_dir, mesh):
            ev.append(("bridge_footprint", int(mid)))
            return {"bridge": False}

        patches = [mock.patch.object(worldprops, "tile_props", props),
                   mock.patch.object(buildings, "road_tile_items", items),
                   mock.patch.object(buildings, "bridge_footprints", fps),
                   mock.patch.object(threedmr, "region_ids", region_ids),
                   mock.patch.object(threedmr, "model_position", model_position),
                   mock.patch.object(threedmr, "local_models", local_models),
                   mock.patch.object(threedmr, "bridge_footprint", bridge_footprint),
                   mock.patch.object(threedmr, "model_plan", return_value={"at": [mlat, mlon], "plan": (-400.0, -50.0, 100.0, [[0, 8]])}),
                   mock.patch.object(buildings, "leave_out_under", under),
                   mock.patch.object(threedmr, "_urllib_fetch_raw", side_effect=AssertionError("no network"))]
        if real_tm is not None:
            patches.append(mock.patch.object(buildings, "tile_models", tm))
        import contextlib
        with contextlib.ExitStack() as st:
            for p in patches:
                st.enter_context(p)
            out = st.enter_context(tempfile.TemporaryDirectory())
            blockworker.roads_tile(1, LAT, LON, 15, 0, 0, out, "/temp/x", False, 0.0, buildings=True)
        return ev, got, blockworker.last_tile_stages()

    def test_the_scans_run_before_tile_props(self):
        ev, got, _ = self.build()
        self.assertIn(("tile_models",), ev, "buildings.tile_models is the job's discovery")
        first_props = ev.index(("tile_props",))
        asked = [i for i, e in enumerate(ev) if e[0] == "model_position"]
        self.assertEqual(len(asked), 2, "one position read per model per scan (tile_models, bridge_footprints)")
        self.assertTrue(all(i < first_props for i in asked), ev)
        self.assertLess(ev.index(("bridge_footprints",)), first_props, ev)
        self.assertLess(ev.index(("bridge_footprint", 24)), ev.index(("elev",)), ev)
        self.assertEqual(ev.count(("road_tile_items",)), 1)
        self.assertIs(got["custom_given"], got["tile_models"], "road_tile_items gets tile_models' own list")
        self.assertIs(got["custom_out"], got["tile_models"], "... and hands back that very object")
        self.assertEqual(ev.count(("region_ids",)), 2, "one region read per scan, none in road_tile_items")

    def test_a_model_next_door_reaching_in_is_known(self):
        _, got, _ = self.build()
        ((centre, mid),) = got["solids"]
        self.assertEqual(mid, 24)
        np.testing.assert_allclose(centre, (roads.TILE + 300.0, 100.0), atol=0.01)

    def test_same_3dmr_calls_in_the_same_order(self):
        # (dev: road_tile_items' tail scan, then bridge_footprints: the same calls, the same order, per job; the first
        # local_models is the revisit key's, threedmr.local_signature)
        ev, _, _ = self.build()
        calls = [e for e in ev if e[0] in ("region_ids", "model_position", "local_models", "bridge_footprint")]
        self.assertEqual(calls, [("local_models",), ("region_ids",), ("model_position", 24), ("local_models",),
                                 ("region_ids",), ("model_position", 24), ("bridge_footprint", 24)])

    def test_the_3dmr_stage_comes_before_items(self):
        _, _, stages = self.build()
        names = list(stages)
        self.assertIn("3dmr", names)
        self.assertLess(names.index("3dmr"), names.index("items"), names)
        self.assertLess(names.index("fuel"), names.index("3dmr"), names)
