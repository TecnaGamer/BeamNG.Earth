"""The local road state L1 (roadstate.py, earthfast roadstate.rs): the tiles' keys and levels, the skins' level
materials and keys, the easing (one step, two tiles a tick, nearest first, an hourly change rolling), the snowline
field, the per-tile reskin, the wear argument, and that nothing changes with the switch off."""
import asyncio
import os
import tempfile
from concurrent.futures import Future
import sys
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import fast  # noqa: E402
import roadstate  # noqa: E402
import snowroad  # noqa: E402


def native():
    try:
        fast.require(roadstate.NATIVE, "test")
        return True
    except Exception:
        return False


class Off(unittest.TestCase):
    def test_off_by_default(self):
        # (no switch in the test environment: off, and the server's wear argument has no tile part)
        self.assertFalse(roadstate.SWITCH and os.environ.get("BNE_ROAD_STATE") is None)
        import earthd
        s = types.SimpleNamespace(road_wear=None, imagery=None, snow=None, roadstate=None)
        self.assertEqual(earthd.Server.wear_arg(s, (1, 2)), earthd.Server.wear_arg(s))
        svc = types.SimpleNamespace(road_snow={"q": 1, "banks": [1, 0, 0, 0, 0]})
        s.snow = svc
        self.assertEqual(earthd.Server.wear_arg(s, (1, 2))["snow"], {"q": 1, "banks": [1, 0, 0, 0, 0]},
                         "off: the server's one winter part, as before")

    def test_not_a_key(self):
        import revisit
        self.assertIn("BNE_ROAD_STATE", revisit.NOT_SWITCHES)
        self.assertIn("BNE_RS_FIELD", revisit.NOT_SWITCHES)

    def test_reskin_all_unchanged(self):
        import roads
        g = roads.GeoTracker()
        g.skins = {(1, 1), (2, 2)}
        g.reskin()
        self.assertEqual(g.skins, set())
        self.assertEqual(g.reskinning, {(1, 1), (2, 2)})
        self.assertEqual(g.skin_gen, 1)
        self.assertFalse(getattr(g, "tile_gen", None))


class Reskin(unittest.TestCase):
    def test_keys(self):
        import roads
        g = roads.GeoTracker()
        g.skins = {(1, 1), (2, 2), (3, 3)}
        g.reskin({(2, 2), (9, 9)})
        self.assertEqual(g.skins, {(1, 1), (3, 3)})
        self.assertEqual(g.reskinning, {(2, 2)})
        self.assertEqual(g.skin_gen, 0, "the other tiles' skins building now still count")
        self.assertEqual(g.tile_gen, {(2, 2): 1})


@unittest.skipUnless(native(), "earthfast 672")
class SkinsRs(unittest.TestCase):
    def setUp(self):
        from test_snowroad import lines_of
        self.lines = lines_of((((-100, 0), (0, 0), (100, 0)), 6.0, 1, 2, False, "w/1"),
                              (((0, -100), (0, 0), (0, 100)), 4.0, 3, 2, False, "w/2"))
        self.lay = roadstate.layout()

    def levels(self, paint=(0,) * 5, deck=(0,) * 5, walk=(0,) * 4, bank=(0,) * 5, dirt=(0,) * 5):
        return list(paint) + list(deck) + list(walk) + list(bank) + list(dirt)

    def test_key(self):
        with mock.patch.object(snowroad, "ON", True):
            rs = self.levels(paint=(0, 0, 1, 3, 3))
            k = snowroad.skin_key({"snow": {"q": 2, "rs": rs, "banks": [0] * 5}})
            self.assertEqual(k, (("snowroad-rs", snowroad.RS_VERSION, tuple(rs)),))
            rs2 = list(rs)
            rs2[self.lay[3] + 1] = 1
            self.assertNotEqual(k, snowroad.skin_key({"snow": {"q": 2, "rs": rs2, "banks": [0] * 5}}),
                                "every level in the key")

    def test_level_crossings_keep_bank_openings(self):
        stock = [{"m": "crossing_white", "w": 3.0, "n": [[-60, -6, 0], [-60, 6, 0]]}]
        cuts = snowroad.crossing_cuts(stock)
        self.assertGreater(len(cuts), 0)
        for level in range(1, 4):
            chunks = snowroad.remap_chunks(stock, self.lines, {"q": 2, "rs": self.levels(paint=(level,) * 5)})
            self.assertEqual(chunks[0]["m"], f"bne_rs_crossing_white_k{level}")
            np.testing.assert_array_equal(snowroad.crossing_cuts(chunks), cuts)

    def test_chunks_by_level(self):
        rs = self.levels(paint=(0, 2, 0, 3, 0), deck=(0, 1, 0, 0, 0))
        chunks = [{"m": "line_white", "n": [[-50, 0, 0], [-40, 0, 0]]},          # P1: level 2
                  {"m": "line_yellow", "n": [[1, 50, 0], [1, 60, 0]]},           # P3: level 3
                  {"m": "road_asphalt_2lane", "deck": True, "n": [[30, 1, 5], [40, 1, 5]]},   # P1 deck: 1
                  {"m": "line_white", "n": [[500, 500, 0], [510, 500, 0]]},       # none found: P2, level 0
                  {"m": "gutter1", "n": [[-50, 5, 0], [-40, 5, 0]]}]
        out = snowroad.remap_chunks(chunks, self.lines, {"q": 2, "rs": rs})
        self.assertEqual([c["m"] for c in out], ["bne_rs_line_white_k2", "bne_rs_line_yellow_k3", "bne_rs_deck_k1",
                                                 "line_white", "gutter1"])

    def test_walks_and_banks(self):
        P = np.array([[-50, 8, 0], [-48, 8, 0], [-49, 9, 0], [8, 50, 0], [9, 50, 0], [8.5, 52, 0]], np.float64)
        T = np.array([[0, 1, 2], [3, 4, 5]])
        mesh = (P, T, np.zeros((6, 2)), ["curbs", "sidewalk1"], np.array([1, 1]))
        bare = snowroad.remap_walks(mesh, self.lines, (0.0, 0.0, 0.0), {"q": 2, "rs": self.levels()})
        self.assertIs(bare, mesh)
        rs = self.levels(walk=(2, 3, 3, 0))
        _P, _T, _UV, mats, M = snowroad.remap_walks(mesh, self.lines, (0.0, 0.0, 0.0), {"q": 2, "rs": rs})
        self.assertEqual(mats[M[0]], "bne_rs_walk_k2")          # (beside the P1: S0)
        self.assertEqual(mats[M[1]], "bne_rs_walk_k3")          # (the P3's: S1, level 3 either way)
        rs = self.levels(bank=(0, 2, 0, 1, 0), dirt=(0, 1, 0, 2, 0))
        cuts = np.zeros((0, 3))
        got = snowroad.bank_mesh({"q": 2, "rs": rs, "banks": rs[self.lay[3]:self.lay[3] + 5]}, self.lines, cuts,
                                 (-100, -100, 100, 100), lambda xy: np.zeros(len(xy)), (0.0, 0.0, 0.0))
        self.assertIsNotNone(got)
        self.assertEqual(got[3][1], "bne_rs_bank_d1")
        self.assertEqual(got[3][3], "bne_rs_bank_d2")


class FakeFrame:
    """An anchor frame at (lat0, lon0) for the tick (geotiles.tiles_near only reads lat0 / lon0)."""

    def __init__(self, lat0, lon0):
        import geodesy
        self.f = geodesy.EnuFrame(lat0, lon0)
        self.lat0, self.lon0 = lat0, lon0

    def enu_to_geodetic(self, x, y, z):
        return self.f.enu_to_geodetic(x, y, z)

    def geodetic_to_enu(self, la, lo, h):
        return self.f.geodetic_to_enu(la, lo, h)


@unittest.skipUnless(native(), "earthfast 672")
class Tick(unittest.TestCase):
    LAT, LON = 46.5, 10.5
    UTC = 1800000000

    def make(self, field="snowline"):
        import geotiles
        frame = FakeFrame(self.LAT, self.LON)
        def sample(la, lo):
            x, _, _ = frame.geodetic_to_enu(la, lo, np.zeros(len(la)))
            return 2000 + 0.5 * np.asarray(x)
        svc = types.SimpleNamespace(clock=lambda: self.UTC)
        rs = roadstate.RoadState(svc, None, field=field, clock=lambda: 0, sample=sample)
        return rs, roadstate.Pose(frame, 0, 0, geotiles.tile_of(self.LAT, self.LON), (self.LAT, self.LON))

    @staticmethod
    def apply(rs, poses, cover, utc):
        changed, patches, rs.tiles = rs.tick(poses, cover, utc, {})
        return changed, patches

    def test_snowline_and_first_known_budget(self):
        import geotiles
        rs, pose = self.make()
        # Missing forcing paints provisional bare. Recovery while driving must roll.
        with mock.patch.object(rs, "_forcing", return_value=None):
            self.assertFalse(self.apply(rs, {1: pose}, set(), self.UTC)[0])
        self.assertFalse(rs.keys)
        changes, _ = self.apply(rs, {1: pose}, set(), self.UTC)
        self.assertEqual(len(changes), 2)
        self.assertTrue(all(max(t["shown"]) <= 1 for t in rs.tiles.values()))
        # Only explicit teleport cover may install the final skin immediately.
        self.apply(rs, {1: pose}, {1}, self.UTC)
        hi, lo = [], []
        for key, t in rs.tiles.items():
            x = pose.frame.geodetic_to_enu(*geotiles.centre(*key), 0)[0]
            if x > 400:
                hi.append(rs.wear_snow(*key))
            elif x < -500:
                lo.append(rs.wear_snow(*key))
            self.assertEqual(t["shown"], t["target"])
        self.assertTrue(any(hi))
        self.assertTrue(lo and not any(lo))

    def test_canonical_synthetic_reference(self):
        rs, pose = self.make()
        cell = (self.LAT, self.LON)
        self.assertEqual(rs.reference(cell), (2000, True))
        self.apply(rs, {1: pose}, {1}, self.UTC)
        first = {k: t["target"] for k, t in rs.tiles.items()}
        # Changing the fixture datum changes forcing even within the same hour.
        with mock.patch.object(rs, "reference", return_value=(3000, True)):
            self.apply(rs, {1: pose}, {1}, self.UTC)
            self.assertNotEqual(first, {k: t["target"] for k, t in rs.tiles.items()})
        self.apply(rs, {1: pose}, {1}, self.UTC)
        self.assertEqual(first, {k: t["target"] for k, t in rs.tiles.items()})

    def test_target_is_independent_of_previous_hour_and_visit(self):
        rs, pose = self.make()
        self.apply(rs, {1: pose}, set(), self.UTC)
        import geotiles
        other, _ = self.make()
        latlon = (self.LAT, self.LON + 1)
        remote = roadstate.Pose(FakeFrame(*latlon), 0, 0, geotiles.tile_of(*latlon), latlon)
        self.apply(other, {1: remote}, {1}, self.UTC - 3600)
        self.apply(other, {1: pose}, {1}, self.UTC)
        self.assertEqual({k: (v["target"], v["wet"]) for k, v in rs.tiles.items()},
                         {k: (v["target"], v["wet"]) for k, v in other.tiles.items()})
        self.assertGreater(sum(t["shown"] != t["target"] for t in rs.tiles.values()), 0)

    def test_static_input_recovery(self):
        import revisit
        import roads
        rs, pose = self.make()
        key = pose.tile
        def short(lat, lon):
            revisit.fault(here=True)
            return np.full(len(lat), 24.5)
        rs.sample = short
        self.assertEqual(rs._sites([key])[key][1], 0)
        self.assertNotIn(key, rs.sites)
        rs.sample = lambda la, lo: np.full(len(la), 26.0)
        rs.surface = mock.Mock()
        rs.surface.classes.return_value = (np.array([0]), False)
        self.assertEqual(rs._sites([key])[key][1:], (1, 0, 0))
        self.assertNotIn(key, rs.sites)
        rs.surface.classes.return_value = (np.array([roads.URBAN_CLASS]), True)
        self.assertEqual(rs._sites([key])[key][1:], (1, 0, 1000))
        self.assertIn(key, rs.sites)

    def test_fixed_halo_and_patch_bytes(self):
        import protocol
        from test_snow_place import Conn
        rs, p = self.make("edge")
        srv = types.SimpleNamespace(connections=[])
        client = Conn(srv, None)
        lonely = (p.tile[0]-100, p.tile[1])
        west = p.tile
        east = (west[0] + 1, west[1])
        def snapshot(footprint):
            with mock.patch("geotiles.tiles_near", return_value=[(*k, 0) for k in footprint]):
                _, patches = self.apply(rs, {client: p}, set(), self.UTC)
            rs.sent.pop(client, None)
            rs._send(client, patches[client])
            return protocol.encode(client.sent[-1])
        first = snapshot([west])
        from test_protocol_agreement import ServerMessagesTest
        ServerMessagesTest.check(self, client.sent[-1])
        west_state = dict(rs.tiles[west])
        self.assertEqual(west_state["wet"], 1, "dry neighbour outside the requested patch")
        snapshot([east, west, lonely])
        self.assertEqual(rs.tiles[west], west_state)
        self.assertEqual(snapshot([west]), first)
        rs.players[client] = p
        rs.drop_connection(client)
        self.assertFalse(rs.sent or rs.players)

    def test_hourly_change_rolls_from_utc(self):
        rs, pose = self.make("")
        import geotiles
        x, y = pose.tile
        tiles = [(x+i, y, 0) for i in range(15)]
        before = [0] * fast._ef.ROADSTATE_NL
        after = [1] * len(before)
        site = ((0, 0), 0, 0, 0)
        seconds = []
        with mock.patch("geotiles.tiles_near", return_value=tiles), \
             mock.patch.object(rs, "_sites", side_effect=lambda keys: dict.fromkeys(keys, site)), \
             mock.patch.object(rs, "_outputs", return_value={site: (before, after, 0)}):
            for second in range(0, 1351, 15):
                changed, _ = self.apply(rs, {1: pose}, set(), self.UTC + second)
                self.assertLessEqual(len(changed), 2)
                seconds.extend([second]*len(changed))
            self.assertEqual(len(seconds), len(tiles))
            self.assertGreaterEqual(max(seconds)-min(seconds), 300)

    def test_single_snapshot_survives_disconnect(self):
        from test_snow_place import Conn
        import geotiles
        import threading
        async def run():
            loop = asyncio.get_running_loop()
            rs, p = self.make()
            srv = types.SimpleNamespace(connections=[])
            a, b = Conn(srv, loop), Conn(srv, loop)
            import roads
            a.roads, b.roads = roads.GeoTracker(), roads.GeoTracker()
            b.roads.reskin = mock.Mock()
            a.road_patch = b.road_patch = True
            bframe = FakeFrame(self.LAT, self.LON + 1)
            started, release = threading.Event(), threading.Event()
            rs.svc.clock = mock.Mock(side_effect=[self.UTC + 3599, self.UTC + 3600])
            tick = rs.tick
            def work(poses, cover, utc, held):
                started.set()
                release.wait(5)
                return tick(poses, cover, utc, held)
            with mock.patch.object(rs, "tick", side_effect=work):
                rs.on_pose(a, p.frame, 0, 0, 0)
                rs.on_pose(b, bframe, 0, 0, 0)
                while not started.is_set():
                    await asyncio.sleep(.001)
                rs.drop_connection(a)
                srv.connections.remove(a)
                release.set()
                await rs.task
            rs.svc.clock.assert_called_once()
            self.assertGreater(len(b.sent[-1]["tiles"]), 1)
            self.assertIn(geotiles.key(*geotiles.tile_of(self.LAT, self.LON+1)), b.sent[-1]["tiles"])
            self.assertNotIn(geotiles.key(*p.tile), b.sent[-1]["tiles"])
            b.roads.reskin.assert_called_once()
            self.assertFalse(a.tasks or b.tasks)
        asyncio.run(run())


class Integration(unittest.TestCase):
    def test_preset_and_leave(self):
        import snow
        with mock.patch.object(roadstate, "SWITCH", True), mock.patch.object(snowroad, "ON", True), \
             mock.patch.object(snow, "WINTER", True), mock.patch.object(snow, "MODE", "heavy"):
            self.assertFalse(roadstate.enabled())
        svc = snow.Service(mode="real")
        svc.road_snow = {"banks": [1]*5}
        server = types.SimpleNamespace(roadstate=object(), snow_roads_changed=mock.Mock())
        self.assertTrue(svc.leave(types.SimpleNamespace(s=server), 4, 5))
        server.snow_roads_changed.assert_not_called()

    def test_forcing_hour_and_retry(self):
        import snow
        utc = 1800000000
        def data(t):
            return {"elevation": 2, "hourly": {"time": [t], "temperature_2m": [1], "precipitation": [0]}}
        svc = snow.Service(clock=mock.Mock(side_effect=AssertionError("read UTC twice")),
                           fetch=mock.Mock(side_effect=[data(utc-3600), data(utc), data(utc)]))
        svc.window = (0, 1)
        rs = roadstate.RoadState(svc, None, field="", clock=lambda: 0)
        self.assertIsNone(rs._forcing((0, 0), utc+3599))
        self.assertFalse(svc.cache)
        rs.clock = lambda: 31
        for cell in [(0, 0), (1, 1)]:
            self.assertIsNotNone(rs._forcing(cell, utc+3599))
        self.assertEqual({k[-1] for k in svc.cache}, {utc//3600})

    def test_fetch_straddling_boundary_replays_identical_window(self):
        import snow
        utc = 1800000000
        def data(start):
            times = list(range(start, start + 6 * 3600, 3600))
            return {"elevation": 0, "hourly": {"time": times, "temperature_2m": [t//3600 % 24 for t in times],
                                                "precipitation": [0]*6}}
        svc = snow.Service(fetch=mock.Mock(side_effect=[data(utc-3*3600), data(utc-2*3600)]))
        svc.local_roads, svc.window = True, (2, 2)
        left = svc.forcing(0, 0, now=utc+3599)
        right = svc.forcing(1, 1, now=utc+3599)
        self.assertEqual(left[1], right[1])
        np.testing.assert_array_equal(left[0], right[0])

    def test_inflight_skin_generations(self):
        import roads
        tr, key = roads.GeoTracker(), (2, 3)
        tr.aid = 1
        tr.building.add(key)
        conn = types.SimpleNamespace(send=mock.Mock())
        def finish(gen):
            f = Future()
            f.set_result({"skin": ("skin.json", {"h": str(gen)})})
            tr._built(conn, 1, key, f, False, True, None, gen)
        tr.reskin({key})
        finish(0)
        self.assertNotIn(key, tr.skins)
        tr.reskin({key})
        finish((0, 1))
        self.assertNotIn(key, tr.skins)
        conn.send.assert_not_called()
        finish((0, 2))
        self.assertIn(key, tr.skins)

    def test_capability_dispatch(self):
        import earthd
        import geotiles
        import roads
        from test_cli_default import _Writer
        async def run(tmp):
            s = earthd.Server(tmp, os.path.join(tmp, "cache"), imagery=None)
            s.geo_tiles = True
            s.roadstate = mock.Mock()
            try:
                with mock.patch.object(s, "roads_geo_ok", return_value=True):
                    for cap, expect in [({}, False), ({"roadPatch": True}, False), ({"roadPatch": 1}, True)]:
                        w = _Writer()
                        c = earthd.Connection(s, None, w)
                        c.dispatch({"type": "hello", "protocol": earthd.PROTOCOL, "format": 4,
                                    "geoTiles": geotiles.Z, "roadGeo": roads.ROAD_GEO, **cap})
                        hello = next(m for m in w.msgs if m["type"] == "hello")
                        self.assertEqual(isinstance(c.roads, roads.GeoTracker), expect)
                        self.assertEqual(hello.get("roadPatch"), 1 if expect else None)
            finally:
                s.hm_pool.shutdown()
                s.tile_pool.shutdown()
                if s.horizon_pool is not None:
                    s.horizon_pool.shutdown()
        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run(tmp))


if __name__ == "__main__":
    unittest.main()
