"""The local road state L1 (roadstate.py, earthfast roadstate.rs): the tiles' keys and levels, the skins' level
materials and keys, the easing (one step, two tiles a tick, nearest first, an hourly change rolling), the snowline
field, the per-tile reskin, the wear argument, and that nothing changes with the switch off."""
import asyncio
import hashlib
import json
import threading
from pathlib import Path
import os
import tempfile
from concurrent.futures import Future, ThreadPoolExecutor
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
import symlinks  # noqa: E402  (#427: whether this machine lets a test make a link)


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

    @unittest.skipUnless(getattr(fast._ef, "VERSION", 0) >= 673, "earthfast 673")
    def test_legacy_swap_keeps_wire_serials_and_claims_content_at_send(self):
        import blockworker
        import geotiles
        import itertools
        import matslots
        import roads
        import staging
        key, aid = (2, 3), 1
        name = geotiles.key(*key)
        for commit in (False, True):
            with self.subTest(commit=commit), tempfile.TemporaryDirectory() as directory:
                server = types.SimpleNamespace(vfs_dir="/s", out_dir=directory, far_format="cdae",
                                               slot_serial=itertools.count(1), matslots=matslots.MatSlots("abcd"))
                conn = types.SimpleNamespace(s=server, send=mock.Mock(), slot_holds={})
                for filename in (blockworker.geo_names(name)["deck"], blockworker.geo_names(name, aid)["road"]):
                    Path(directory, filename).write_bytes(b"shape")
                res = {"content": ("tile", 1, {"h": "new", "parts": {"deck": {}}}, []),
                       "skin": ("skin", {"h": "new"})}
                pre = staging.prepare_shapes(server, "roads", True, aid, key, lambda: staging.Inlined(res, None))
                f = Future()
                f.set_result(pre)
                tr = roads.GeoTracker()
                tr.aid = aid
                tr.sent.add(key)
                tr.skins.add(key)
                tr.swap_begin(77)
                tr.redo_all()
                tr._built(conn, aid, key, f, True, True, "auto", 0)
                self.assertEqual(conn.send.call_args.args[0]["slots"]["road"][1], 4)
                self.assertEqual(list(conn.slot_holds.values()), [4])
                self.assertEqual(tr.swap_end(commit), int(commit))
                if commit:
                    content, skin = [c.args[0] for c in conn.send.call_args_list[1:]]
                    self.assertEqual(content["slots"]["deck"][1], 2)
                    self.assertEqual(skin["slots"]["road"][1], 6)
                else:
                    self.assertEqual(conn.send.call_count, 1)
                    self.assertEqual(list(conn.slot_holds.values()), [4])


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

    def test_bare_local_key_includes_zero_vector(self):
        with mock.patch.object(snowroad, "ON", True):
            zero = self.levels()
            self.assertEqual(snowroad.skin_key({"local_skin": True}),
                             (("snowroad-rs", snowroad.RS_VERSION, tuple(zero)),))
            self.assertEqual(snowroad.skin_key({}), ())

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

    def test_cold_warm_and_cover_revisit_keys(self):
        import blockworker
        import earthd
        def keys(rs):
            server = types.SimpleNamespace(roadstate=rs)
            return {k: blockworker._skin_key("content", self.LAT, self.LON, 15, True, 0, 1/32,
                                             earthd.Server.wear_arg(server, k)) for k in rs.tiles}
        with mock.patch.object(snowroad, "ON", True):
            cold, pose = self.make()
            self.apply(cold, {1: pose}, set(), self.UTC)
            expected = keys(cold)
            self.assertGreater(len(set(expected.values())), 1)
            warm, _ = self.make()
            self.apply(warm, {1: pose}, {1}, self.UTC - 3600)
            self.apply(warm, {1: pose}, set(), self.UTC)
            self.assertEqual(keys(warm), expected)
            teleported, _ = self.make()
            self.apply(teleported, {1: pose, 2: pose}, {1, 2}, self.UTC)
            self.assertEqual(keys(teleported), expected)
            self.assertNotEqual([t["shown"] for t in cold.tiles.values()], [t["shown"] for t in warm.tiles.values()])

    def test_missing_halo_holds_complete_snow_and_wet(self):
        rs, pose = self.make()
        x, y = pose.tile
        key = (x, y)
        snowy = [3] * fast._ef.ROADSTATE_NL
        a, b = ((0., 0.), 1, 0, 0), ((0., 1.), 1, 0, 0)
        def sites(halo):
            rs.sites = {k: b if k == (x+1, y) else a for k in halo}
            return rs.sites
        states = {a: (snowy, snowy, 16), b: (snowy, snowy, 16)}
        with mock.patch("geotiles.tiles_near", return_value=[(*key, 0)]), \
             mock.patch.object(rs, "_sites", side_effect=sites), mock.patch.object(rs, "_outputs", return_value=states):
            self.apply(rs, {1: pose}, {1}, self.UTC)
            prior = rs.tiles[key].copy()
            self.assertEqual(prior["wet"], 16)
            states.pop(b)
            self.assertEqual(self.apply(rs, {1: pose}, set(), self.UTC+3600)[0], [])
            self.assertEqual(rs.tiles[key], prior)
            states[b] = ([0]*len(snowy), [0]*len(snowy), 0)
            self.apply(rs, {1: pose}, set(), self.UTC+3601)
            self.assertEqual(rs.tiles[key]["wet"], 1)

    def test_grants_rotate_after_irregular_completion(self):
        rs, pose = self.make()
        x, y = pose.tile
        keys = [(x+i*100, y) for i in range(3)]
        poses = {i: pose._replace(x=i, tile=k) for i, k in enumerate(keys)}
        site = ((0., 0.), 0, 0, 0)
        target = [3] * fast._ef.ROADSTATE_NL
        def sites(halo):
            rs.sites = dict.fromkeys(halo, site)
            return rs.sites
        with mock.patch.object(rs, "_sites", side_effect=sites), \
             mock.patch.object(rs, "_outputs", return_value={site: (target, target, 16)}), \
             mock.patch("geotiles.tiles_near", side_effect=lambda f, i, y, r: [(*keys[i], 0)]):
            granted = []
            for interval in (0, 3, 9):
                granted.extend(self.apply(rs, poses, set(), self.UTC + interval)[0])
            self.assertEqual([granted.count(k) for k in keys], [2]*3)

    def test_camera_and_held_skin_receive_their_own_patch(self):
        import geotiles
        rs, pose = self.make()
        camera = (3000, 0)
        held = (pose.tile[0]+50, pose.tile[1])
        camtiles = {(gx, gy) for gx, gy, _ in geotiles.tiles_near(pose.frame, *camera, roadstate.PATCH_M)}
        pose = types.SimpleNamespace(**dict(pose._asdict(), camera=camera))
        _, patches, rs.tiles = rs.tick({1: pose}, set(), self.UTC, {1: {held}})
        self.assertTrue(camtiles <= patches[1])
        self.assertIn(held, patches[1])
        self.assertTrue(patches[1] <= rs.tiles.keys())

    def test_teleport_cover_next_to_a_held_skin(self):
        rs, pose = self.make()
        x, y = pose.tile
        keys = [(x+i, y) for i in range(5)]
        far = (x+100, y)
        site = ((0., 0.), 0, 0, 0)
        levels = [3]*fast._ef.ROADSTATE_NL
        def sites(halo):
            rs.sites = dict.fromkeys(halo, site)
            return rs.sites
        def near(frame, x, y, radius):
            return [(*k, 0) for k in (keys[1:] if x == 0 else [far])]
        with mock.patch.object(rs, "_sites", side_effect=sites), mock.patch("geotiles.tiles_near", side_effect=near), \
             mock.patch.object(rs, "_outputs", return_value={site: (levels, levels, 16)}):
            _, _, staged = rs.tick({1: pose, 2: pose._replace(x=1, tile=far)}, {1}, self.UTC, {2: {keys[0]}})
            self.assertLessEqual(staged[keys[1]]["shown"][0], 1)
            shown = [staged[k]["shown"][0] for k in keys]
            self.assertTrue(all(abs(a-b) <= 1 for a,b in zip(shown, shown[1:])))
            self.assertEqual(shown[-1], 3)

    def test_wrapped_halo_from_either_side_and_together(self):
        rs, pose = self.make()
        west, east = (0, 40), (2**17-1, 40)
        a, b = ((0., 0.), 0, 0, 0), ((0., 1.), 0, 0, 0)
        def sites(halo):
            rs.sites = {k: b if k == east else a for k in halo}
            return rs.sites
        dry = [0]*fast._ef.ROADSTATE_NL
        with mock.patch.object(rs, "_sites", side_effect=sites), \
             mock.patch.object(rs, "_outputs", return_value={a: (dry, dry, 16), b: (dry, dry, 0)}):
            for requested in ([west], [east], [east, west]):
                with mock.patch("geotiles.tiles_near", return_value=[(*k, 0) for k in requested]):
                    self.apply(rs, {1: pose}, set(), self.UTC)
                    self.assertEqual([rs.tiles[k]["wet"] for k in requested], [1 if k == west else 0 for k in requested])
        self.assertNotIn((0, 2**17-1), rs._halo(((0, 0),)))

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
        def static(keys):
            rs.sites = dict.fromkeys(keys, site)
            return rs.sites
        with mock.patch("geotiles.tiles_near", return_value=tiles), \
             mock.patch.object(rs, "_sites", side_effect=static), \
             mock.patch.object(rs, "_outputs", return_value={site: (before, after, 0)}):
            for second in range(0, 1351, 15):
                changed, _ = self.apply(rs, {1: pose}, set(), self.UTC + second)
                self.assertTrue(all(t["target"] == after for t in rs.tiles.values()))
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


class SkinWorkers(unittest.TestCase):
    """Use the production cache and file delivery path with a tiny mesh producer."""

    def setUp(self):
        import blockworker as bw
        import geotiles
        import revisit
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        self.saved = {}
        self.gx, self.gy = geotiles.tile_of(40., 10.)
        self.key = geotiles.key(self.gx, self.gy)
        for patch in (
            mock.patch.object(revisit, "ON", True),
            mock.patch.object(snowroad, "ON", True),
            mock.patch.object(bw, "_s", types.SimpleNamespace(cache_dir=self.tmp.name)),
            mock.patch.object(bw, "_geo_content_key", return_value="content"),
            mock.patch.object(revisit, "load", side_effect=lambda cache, kind, key: self.saved.get(key)),
            mock.patch.object(revisit, "store", side_effect=lambda cache, kind, key, blobs, extra, until=None:
                              self.saved.update({key: (blobs, extra)})),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def wear(level):
        levels = [level] * fast._ef.ROADSTATE_NL
        return {"local_skin": True, "snow": {"q": 2, "rs": levels, "banks": [level]*5}}

    def build(self, wear, **kwargs):
        import blockworker
        return blockworker.roads_geo(1, 40., 10., 15, self.gx, self.gy, 15, str(self.out), "/s", True, 0.,
                                     False, False, False, 1/32, False, content=False, wear=wear, **kwargs)

    def mesh(self, build_dir, vfs, blob):
        import blockworker
        names = blockworker.geo_names(self.key, 1)
        path = vfs + "/" + names["json"]
        data = {"anchorId": 1, "road": {"shape": vfs + "/" + names["road"], "pos": [0, 0, 0]}}
        (Path(build_dir) / names["road"]).write_bytes(blob)
        (Path(build_dir) / names["json"]).write_text(json.dumps(data), encoding="utf-8")
        return path, {"lift": 0}

    def read_skin(self, result):
        path, info = result["skin"]
        manifest = (self.out / Path(path).name).read_bytes()
        name = Path(json.loads(manifest)["road"]["shape"]).name
        return manifest, (self.out / name).read_bytes(), info

    def test_racing_workers_publish_only_their_hashed_variant(self):
        import blockworker
        import roads
        import staging
        barrier = threading.Barrier(2)
        def make(aid, lat, lon, zoom, gx, gy, where, vfs, sidewalks, lift, q, content, wear, **kw):
            skin = self.mesh(where, vfs, bytes(wear["snow"]["rs"]))
            barrier.wait(5)     # both distinct variants are on disk before either cache capture
            return skin

        with mock.patch.object(blockworker, "_geo_skin_build", side_effect=make), ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(self.build, self.wear(k)) for k in (1, 2)]
            results = [j.result() for j in jobs]
        for k, result in enumerate(results, 1):
            expected = bytes(self.wear(k)["snow"]["rs"])
            manifest, road, info = self.read_skin(result)
            self.assertEqual(road, expected)
            ck = blockworker._skin_key("content", 40., 10., 15, True, 0., 1/32, self.wear(k))
            blobs, _ = self.saved[ck]
            self.assertIn(expected, blobs.values())
            self.assertEqual(info["h"], hashlib.sha256(manifest).hexdigest())
            self.assertIn(hashlib.sha256(road).hexdigest(), info["names"]["road"])
            staged = staging.build_inline_paths(lambda: result, str(self.out), roads._geo_inline_paths)
            self.assertIn(info["names"]["road"], staged.files[result["skin"][0]].text)
        self.assertNotEqual(results[0]["skin"][0], results[1]["skin"][0])

    def test_transitional_display_never_writes_a_persistent_variant(self):
        import blockworker
        def make(aid, lat, lon, zoom, gx, gy, where, vfs, sidewalks, lift, q, content, wear, **kw):
            return self.mesh(where, vfs, bytes(wear["snow"]["rs"]))
        wear = self.wear(3)
        wear["display_snow"] = self.wear(1)["snow"]
        with mock.patch.object(blockworker, "_geo_skin_build", side_effect=make):
            self.assertEqual(self.read_skin(self.build(wear))[1], bytes([1]*fast._ef.ROADSTATE_NL))
            self.assertFalse(self.saved)
            del wear["display_snow"]
            self.assertEqual(self.read_skin(self.build(wear))[1], bytes([3]*fast._ef.ROADSTATE_NL))
            self.assertEqual(len(self.saved), 1)

    def test_off_exact_skips_deck_digest(self):
        import blockworker, geotiles
        names = blockworker.geo_names(self.key)
        (self.out / names["json"]).write_text(json.dumps({"deck": {"pos": [0, 0, 0]}}))
        (self.out / names["deck"]).write_bytes(b"fixture")
        with mock.patch.object(fast._ef, "cdae_shear", return_value=b"sheared"), \
             mock.patch("roadsys.STRUCTURES", False):
            result = self.build(None, exact={"deck": {"pivot": 0}}, skin=False)
        self.assertIn("deck", result["exact"])
        self.assertNotIn("exact_deck_hash", result)

    def test_stale_only_missing_seat_never_builds_live_skin(self):
        import blockworker
        import revisit
        seat = types.SimpleNamespace(key=None, cacheable=False)
        with mock.patch.object(blockworker, "_tile_seat", return_value=seat), \
             mock.patch.object(blockworker, "_geo_skin_build", return_value=None) as live, \
             revisit.stale(({"id": "older", "code": "old"},), only=True):
            with self.assertRaisesRegex(revisit.StaleMiss, "rskin"):
                self.build(self.wear(1))
            live.assert_not_called()

    def test_barrier_requires_local_snapshot_but_accepts_delayed_display(self):
        import blockworker
        import earthd
        import roads
        state = types.SimpleNamespace(skin_parts=mock.Mock())
        server = types.SimpleNamespace(roadstate=state)
        key = self.gx, self.gy
        tr = roads.GeoTracker()
        tr.aid = 1
        tr.sent.add(key)
        tr.swap_begin(8, local=True)
        conn = types.SimpleNamespace(road_patch=True, send=mock.Mock())
        def mesh(aid, lat, lon, zoom, gx, gy, where, vfs, *args, **kwargs):
            return self.mesh(where, vfs, b"shape")
        with mock.patch.object(blockworker, "_geo_skin_build", side_effect=mesh):
            for complete, target in [(False, None), (True, self.wear(3)["snow"])]:
                state.skin_parts.return_value = target, None, complete
                wear = earthd.Server.wear_arg(server, key, delivery=True)
                f = Future()
                f.set_result(self.build(wear))
                tr._built(conn, 1, key, f, False, True, None, 0)
                self.assertEqual(tr.swap_ready(), complete)
                self.assertEqual(conn.send.call_count, int(complete))
                self.assertFalse(self.saved)

    def test_deck_follow_on_snow_only_miss_and_hit(self):
        import blockworker
        import cdae
        import roadsys
        from test_blockworker import SkinFollowTest
        pos = np.array([[1., 0., 10.01], [2., 0., 10.01], [1., 1., 10.01]])
        def make(aid, lat, lon, zoom, gx, gy, where, vfs, sidewalks, lift, q, content, wear, **kw):
            blob = cdae.encode(pos, np.array([[0, 1, 2]]), uvs=np.zeros((3, 2)),
                               material="line" + str(wear["snow"]["rs"][0]))
            return self.mesh(where, vfs, blob)
        def exact(*args, **kwargs):
            args[-1].append((SkinFollowTest.square(0., 4., 10.), SkinFollowTest.square(0., 4., 9.97)))
            return {"deck": "/s/deck.cdae"}
        with mock.patch.object(roadsys, "STRUCTURES", True), mock.patch.object(blockworker, "_geo_exact", side_effect=exact), \
             mock.patch.object(blockworker, "_geo_skin_build", side_effect=make) as builds:
            first = self.build(self.wear(1), exact={"deck": {"pivot": 0}})
            follow = first.get("deck_follow")
            args = {"deck_follow": follow} if follow else {}
            miss = self.build(self.wear(2), **args)
            hit = self.build(self.wear(2), **args)
            self.assertEqual(builds.call_count, 2)
            for result in [first, miss, hit]:
                mesh = next(m for m in cdae.decode(self.read_skin(result)[1])["meshes"] if m["type"] == 0)
                np.testing.assert_allclose(cdae.mesh_arrays(mesh)["verts"][:, 2], 9.98, atol=1e-5)
            self.assertEqual(self.read_skin(hit), self.read_skin(miss))

class SwapDelivery(unittest.TestCase):
    key = (2, 3)

    def setUp(self):
        import roads
        self.tr = roads.GeoTracker()
        self.addCleanup(self.tr.close)
        self.tr.aid = 1
        self.conn = types.SimpleNamespace(road_patch=True, send=mock.Mock())

    def begin(self, local=True):
        self.tr.sent.add(self.key)
        self.tr.skins.add(self.key)
        self.tr.info[self.key] = {"h": "A"}
        self.tr.deck_follow[self.key] = "follow-A"
        self.conn.road_patch = local
        self.tr.swap_begin(77, local=local)
        self.tr.redo_all()

    def finish(self, base, version, short=False, deck_hash=None):
        f = Future()
        f.set_result({"content": ("tile-" + base, 1, {"h": base}, []),
                      "exact": {"deck": "exact-" + version}, "exact_short": short,
                      "deck_follow": "follow-" + version, "exact_deck_hash": deck_hash,
                      "skin": ("skin-" + version, {"h": version})})
        self.tr._built(self.conn, 1, self.key, f, True, True, "auto", 0)

    def messages(self):
        return [c.args[0] for c in self.conn.send.call_args_list]

    def boundary(self, abort):
        import geodesy
        from test_stale_revisit import _Loop
        pool = mock.Mock(return_value={})
        self.conn.s = types.SimpleNamespace(pool_shapes=pool)
        loop = mock.Mock()
        loop.now.return_value = 10
        loop.run_in_executor.side_effect = lambda *args: Future()
        frame = geodesy.EnuFrame(40., 10.)
        def build(aid, x, y, content, skin, exact):
            return {"content": ("tile", 1, {"h": "survivor"}, []), "skin": ("skin", {"h": "live"})}
        if abort:
            self.tr.swap_begin(77, local=True)
        self.tr.on_pose(self.conn, 1, 0, 0, loop, build, frame=frame)
        jobs = dict(self.tr.futs)
        self.assertTrue(jobs)
        if abort:
            self.tr.swap_end(False)
        else:
            self.tr.swap_begin(77, local=True)
            self.tr.redo_all()
        for f in jobs.values():
            f.set_result({"stale": not abort, "content": ("wrong", 1, {"h": "wrong"}, []),
                          "skin": ("wrong", {"h": "wrong"})})
        self.assertEqual(self.messages(), [])
        pool.assert_not_called()
        self.assertFalse(self.tr.sent or self.tr.skins or self.tr.building)
        if not abort:
            self.assertFalse(self.tr.swap_ready())
        self.tr.on_pose(self.conn, 1, 0, 0, _Loop(), build, frame=frame)
        self.assertTrue(jobs.keys() <= self.tr.sent)
        self.assertTrue(all(self.tr.info[k]["h"] == "survivor" for k in jobs))

    def test_job_dispatched_before_begin(self):
        self.boundary(False)

    def test_job_dispatched_before_abort(self):
        self.boundary(True)

    def test_same_base_rebuilt_deck(self):
        for commit in (False, True):
            with self.subTest(commit=commit):
                self.conn.send.reset_mock()
                self.begin()
                self.tr.info[self.key]["exact_deck_hash"] = "old-hash"
                self.tr.shown[self.key] = {"deck": 1}
                self.finish("A", "new", deck_hash="new-hash")
                self.assertEqual([m["type"] for m in self.messages()], ["roads_skin"])
                self.tr.seal_swap()
                self.assertEqual([(m["path"], m["swap"]) for m in self.messages() if m["type"] == "roads_stage_deck"],
                                 [("exact-new", 77)])
                self.tr.swap_end(commit)
                self.assertFalse(any(m["type"] == "roads_exact" for m in self.messages()))
                self.assertEqual(self.tr.deck_follow[self.key], "follow-new" if commit else "follow-A")

    def test_abort_drops_only_newly_delivered_tiles(self):
        import geodesy, geotiles, roads
        from test_stale_revisit import _Loop
        self.begin()
        old = self.key
        self.key = geotiles.tile_of(40., 10.)
        self.finish("B", "new")
        self.tr.again([self.key])
        self.finish("C", "newer")
        self.tr.swap_end(False)
        self.assertEqual([m["key"] for m in self.messages() if m["type"] == "roads_drop"],
                         [geotiles.key(*self.key)])
        self.assertIn(old, self.tr.info)
        for table in (self.tr.sent, self.tr.info, self.tr.shown, self.tr.skins, self.tr.deck_follow):
            self.assertNotIn(self.key, table)
        miss = mock.Mock(return_value=None)
        frame = geodesy.EnuFrame(40., 10.)
        with mock.patch.object(roads, "BUILD_PER_POSE", 1):
            self.tr.on_pose(self.conn, 1, 0, 0, _Loop(), miss, frame=frame)
        self.assertEqual(miss.call_args.args[1:5], (*self.key, True, True))
        self.assertNotIn(self.key, self.tr.info)

    def test_abort_restores_pending_content(self):
        self.tr.sent.add(self.key)
        self.tr.info[self.key] = {"h": "A"}
        self.tr.again([self.key])
        self.tr.swap_begin(77, local=True)
        self.tr.redo_all()
        self.finish("B", "new")
        self.tr.swap_end(False)
        self.assertEqual(self.tr.info[self.key]["h"], "A")
        self.assertTrue(self.key not in self.tr.sent or self.key in self.tr.redo)
        self.assertFalse(any(m["type"] == "roads_drop" for m in self.messages()))

    def test_retried_skin_uses_its_own_content(self):
        import blockworker, geodesy, geotiles, pickle, roads
        from test_stale_revisit import _Loop
        self.key = geotiles.tile_of(40., 10.)
        self.begin()
        frame = geodesy.EnuFrame(40., 10.)
        self.tr.frame = frame
        asks = []
        other = roads.GeoTracker()
        self.addCleanup(other.close)
        with tempfile.TemporaryDirectory() as folder:
            self.conn.s = types.SimpleNamespace(out_dir=folder)
            def build(version, aid, gx, gy, content, skin, exact):
                name = geotiles.key(gx, gy)
                path = Path(folder, blockworker.geo_names(name)["inputs"])
                if content:
                    tmp = path.with_suffix(".new")
                    tmp.write_bytes(pickle.dumps({"h": version}))
                    tmp.replace(path)
                inputs = blockworker._skin_inputs(name, folder, lambda: self.fail("missing inputs"))
                asks.append((version, content))
                return {"content": ("tile-" + version, 1, {"h": version}, []) if content else None,
                        "skin": ("skin-" + inputs["h"], {"h": inputs["h"], "complete": len(asks) > 1})}
            with mock.patch.object(roads, "BUILD_PER_POSE", 1):
                self.tr.on_pose(self.conn, 1, 0, 0, _Loop(), lambda *a: build("B", *a), frame=frame)
                self.assertFalse(self.tr.swap_ready())
                peer = types.SimpleNamespace(s=self.conn.s, send=mock.Mock())
                other.on_pose(peer, 1, 0, 0, _Loop(), lambda *a: build("C", *a), frame=frame)
                self.tr.retry.clear()
                self.tr.on_pose(self.conn, 1, 0, 0, _Loop(), lambda *a: build("B", *a), frame=frame)
            self.tr.swap_end(True)
        self.assertEqual(self.messages()[-1]["path"], "skin-B")
        self.assertEqual(asks, [("B", True), ("C", True), ("B", True)])

    def test_fuel_update_rejects_older_rebuild(self):
        import earthd
        self.tr.sent.add(self.key)
        self.tr.info[self.key] = {"h": "A"}
        self.tr.again([self.key])
        job = self.tr.futs[self.key] = Future()
        self.tr.building.add(self.key)
        server = types.SimpleNamespace(osm_fuel_wait={"cell": [(self.conn, 1)]}, osm_fuel_done=set(),
                            anchors={1: types.SimpleNamespace(frame=None)}, fuel_cells=lambda *args: ["cell"])
        self.conn.roads = self.tr
        f = Future()
        f.set_result(([1], True))
        earthd.Server._osm_fuel_got(server, "cell", "cell", f)
        job.set_result({"content": ("stale", 1, {"h": "stale"}, [])})
        self.tr._built(self.conn, 1, self.key, job, True, True, None)
        self.assertEqual(self.messages(), [])
        self.assertNotIn(self.key, self.tr.sent)

    def test_invalidated_tile_protects_session_files(self):
        import earthd
        self.conn.roads = self.tr
        self.tr.sent.add(self.key)
        self.tr.info[self.key] = {"h": "owned"}
        self.tr.again([self.key])
        self.assertTrue(earthd.Server.geo_held(types.SimpleNamespace(connections=[self.conn]), "roads", self.key))

    def test_queue_pressure_preserves_required_build(self):
        import earthd, geodesy
        self.conn.active, self.conn.roads = 1, self.tr
        anchor = types.SimpleNamespace(lat=40., lon=10., zooms=[15], frame=geodesy.EnuFrame(40., 10.))
        server = types.SimpleNamespace(connections=[self.conn], anchors={1: anchor}, mapdata=object(),
                    road_pool=mock.Mock(), geo_rules=lambda *_: (False, False, 0, None, None, 15),
                    out_dir="unused", vfs_dir="/s", sidewalks=False, near_visual="off", buildings=False,
                    gas_stations=False, dej_on=False, towns_on=False)
        def queued(fut, timeout, waited, *, abandon, **kwargs):
            if abandon():
                raise earthd.poolsmod.Abandoned()
            return {"stages": {}}
        self.tr.swap_required.add(self.key)
        with mock.patch.object(earthd.Server, "left_behind", return_value=True), \
             mock.patch.object(earthd.poolsmod, "result_running", queued):
            self.assertIsNotNone(earthd.Server.build_roads_geo(server, 1, *self.key, skin=False))
            self.tr.swap_required.clear()
            self.assertIsNone(earthd.Server.build_roads_geo(server, 1, *self.key, skin=False))

    def test_left_footprint_releases_unseen_requirement(self):
        import geodesy, geotiles, roads
        frame = geodesy.EnuFrame(40., 10.)
        self.key = geotiles.tile_of(40., 10.)
        self.tr.building.add(self.key)
        self.tr.swap_begin(77, local=True)
        self.tr.building.clear()  # obsolete callback retired
        owned = (self.key[0]+1, self.key[1])
        self.tr.info[owned] = {"h": "A"}
        self.tr.swap_required.add(owned)
        self.tr.pool = mock.Mock()
        with mock.patch.object(roads, "BUILD_PER_POSE", 0):
            self.tr.on_pose(self.conn, 1, 15000, 0, mock.Mock(now=lambda: 0), None, frame=frame)
        self.assertEqual(self.tr.swap_required, {owned})

    def test_verified_deck_bytes_keep_the_existing_collider(self):
        self.begin()
        self.tr.info[self.key]["exact_deck_hash"] = "deck"
        self.tr.shown[self.key] = {"deck": 1}
        f = Future()
        f.set_result({"content": ("tile", 1, {"h": "A"}, []), "exact": {"deck": "exact"},
                      "exact_deck_hash": "deck", "skin": ("skin", {"h": "skin"})})
        self.tr._built(self.conn, 1, self.key, f, True, True, "auto", 0)
        self.tr.swap_end(True)
        self.assertEqual([m["type"] for m in self.messages()], ["roads_skin"])
        self.assertEqual(self.tr.info[self.key]["exact_deck_hash"], "deck")

    def test_invalidation_replaces_candidate(self):
        for commit in (False, True):
            with self.subTest(commit=commit):
                self.conn.send.reset_mock()
                self.begin()
                self.finish("B", "B")
                self.tr.again([self.key])
                self.finish("C", "C")
                self.assertFalse([m for m in self.messages() if m["type"] == "roads_tile"])
                self.tr.swap_end(commit)
                tiles = [m["h"] for m in self.messages() if m["type"] == "roads_tile"]
                self.assertEqual(tiles, ["C"] if commit else [])
                self.assertEqual(self.tr.info[self.key]["h"], "C" if commit else "A")
                if commit:
                    self.assertEqual(self.messages()[-1]["path"], "skin-C")
                else:
                    self.assertTrue(self.key not in self.tr.sent or self.key in self.tr.redo)

    def test_sealed_invalidation_runs_after_ack(self):
        self.begin()
        self.finish("B", "B")
        self.tr.seal_swap()
        self.tr.again([self.key])
        self.assertTrue(self.tr.swap_ready())
        self.tr.swap_end(True)
        self.assertEqual([m["path"] for m in self.messages()], ["skin-B", "exact-B", "tile-B", "skin-B"])
        self.assertTrue(self.key not in self.tr.sent or self.key in self.tr.redo)

    def test_legacy_retry_replaces_short_deck_and_replay(self):
        self.begin(local=False)
        claims = []
        def pool(conn, files):
            claims.append(dict(files))
            return {}
        self.conn.s = types.SimpleNamespace(pool_shapes=pool, roadstate=object())
        self.finish("B", "short", short=True)
        self.finish("B", "clean")
        self.assertEqual([m["type"] for m in self.messages()], ["roads_skin", "roads_skin"])
        self.assertFalse(any("exact" in p for files in claims for p in files.values()))
        self.tr.seal_swap()
        self.assertEqual([(m["path"], m["swap"]) for m in self.messages() if m["type"] == "roads_stage_deck"],
                         [("exact-clean", 77)])
        self.tr.swap_end(True)
        tile, skin = self.messages()[3:]
        self.assertEqual(tile["exact"], {"deck": "exact-clean"})
        self.assertEqual(skin["path"], "skin-clean")
        self.assertFalse(any("x:deck" in f for f in claims))

    def test_held_files_survive_another_publication(self):
        import blockworker
        import geodesy
        import geotiles
        import staging
        from test_stale_revisit import _Loop
        frame = geodesy.EnuFrame(40., 10.)
        key = geotiles.tile_of(40., 10.)
        self.key = key
        self.begin()
        with tempfile.TemporaryDirectory() as folder:
            self.conn.s = types.SimpleNamespace(out_dir=folder, vfs_dir="/s")
            root = Path(folder)
            def build(aid, gx, gy, content, skin, exact):
                names = blockworker.geo_names(geotiles.key(gx, gy))
                info = {"h": "B", "parts": {"deck": {}}}
                exact = f"rx_{aid}_{geotiles.key(gx, gy)}_deck.cdae"
                manifest = {"deck": {"shape": "/s/" + names["deck"]}, "padding": "x"*staging.INLINE_MAX}
                (root / names["json"]).write_text(json.dumps(manifest), encoding="utf-8")
                (root / names["deck"]).write_bytes(b"base B")
                (root / exact).write_bytes(b"exact B")
                return {"content": ("/s/" + names["json"], 1, info, []), "exact": {"deck": "/s/" + exact},
                        "skin": ("skin", {"h": "skin"})}
            self.tr.on_pose(self.conn, 1, 0, 0, _Loop(), build, frame=frame)
            names = blockworker.geo_names(geotiles.key(*key))
            (root / names["json"]).write_text('{"replacement":true}', encoding="utf-8")
            (root / names["deck"]).write_bytes(b"base C")
            (root / f"rx_1_{geotiles.key(*key)}_deck.cdae").write_bytes(b"exact C")
            self.tr.swap_end(True)
            tile = next(m for m in self.messages() if m["type"] == "roads_tile" and m["key"] == geotiles.key(*key))
            self.assertNotIn("data", tile)
            manifest = json.loads((root / Path(tile["path"]).name).read_bytes())
            self.assertIn("deck", manifest)
            self.assertEqual((root / Path(manifest["deck"]["shape"]).name).read_bytes(), b"base B")
            self.assertEqual((root / Path(tile["exact"]["deck"]).name).read_bytes(), b"exact B")

    def test_inline_manifest_uses_fallback_only_if_slot_claim_fails(self):
        import blockworker
        import geodesy
        import geotiles
        import itertools
        import matslots
        import roads
        from test_stale_revisit import _Loop
        frame = geodesy.EnuFrame(40., 10.)
        self.key = geotiles.tile_of(40., 10.)
        names = blockworker.geo_names(geotiles.key(*self.key))
        path = "/s/" + names["json"]
        deck = "/s/" + names["deck"]
        for conflict in (False, True):
            with self.subTest(conflict=conflict), tempfile.TemporaryDirectory() as folder:
                self.begin(local=False)
                self.conn.send.reset_mock()
                occupied = set()
                self.conn.slot_holds = {}
                self.conn.s = types.SimpleNamespace(out_dir=folder, vfs_dir="/s", far_format="cdae", roadstate=object(),
                                                    slot_serial=itertools.count(1),
                                                    matslots=matslots.MatSlots("abcd", held=occupied.__contains__))
                root = Path(folder)
                def build(*args, **kwargs):
                    (root / names["json"]).write_text(json.dumps({"deck": {"shape": deck}}), encoding="utf-8")
                    (root / names["deck"]).write_bytes(b"held")
                    return {"content": (path, 1, {"h": "B", "parts": {"deck": {}}}, []),
                            "skin": ("skin", {"h": "skin"})}
                with mock.patch.object(roads, "BUILD_PER_POSE", 1):
                    self.tr.on_pose(self.conn, 1, 0, 0, _Loop(), build, frame=frame)
                if conflict:
                    occupied.update(int(p.stem.split("_")[1]) for p in root.glob("slot_*.cdae"))
                self.assertFalse(self.conn.slot_holds)
                # The real publisher replaces files atomically, including the base linked to a slot.
                (root / "next.cdae").write_bytes(b"replacement")
                (root / "next.cdae").replace(root / names["deck"])
                self.tr.swap_end(True)
                tile = next(m for m in self.messages() if m["type"] == "roads_tile")
                if conflict:
                    self.assertNotIn("slots", tile)
                    shape = tile["data"]["deck"]["shape"]
                else:
                    self.assertEqual((tile["path"], tile["data"]["deck"]["shape"]), (path, deck))
                    shape = tile["slots"]["deck"][0]
                self.assertEqual((root / Path(shape).name).read_bytes(), b"held")


class SwapFiles(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)

    def capture(self, name, manifest=False, prefix="rg_g17_2_3_ref"):
        import staging
        return fast._ef.road_swap_snapshot(self.root, "/s/" + name, prefix, manifest, False, staging.replace)[0]

    @symlinks.needed
    def test_worker_only_delivers_manifests_from_session_files(self):
        import geodesy, roads
        from test_stale_revisit import _Loop, _Conn
        source = self.root / "source.json"
        source.write_text('{"fixture":true}')
        (self.root / "alias.json").symlink_to(source)
        for path in ("/s/alias.json", "/other/source.json"):
            with self.subTest(path=path), mock.patch.object(roads, "BUILD_PER_POSE", 1):
                tr, conn = roads.GeoTracker(), _Conn()
                self.addCleanup(tr.close)
                conn.s = types.SimpleNamespace(out_dir=str(self.root), vfs_dir="/s")
                conn.road_patch = True
                tr.swap_begin(77, local=True)
                tr.on_pose(conn, 1, 0, 0, _Loop(),
                           lambda *args: {"content": (path, 1, {"h": "fixture"}, [])},
                           frame=geodesy.EnuFrame(40., 10.))
                self.assertEqual(conn.msgs, [])
                self.assertTrue(tr.fails)

    @symlinks.needed
    def test_regular_source_and_existing_snapshot(self):
        (self.root / "regular.cdae").write_bytes(b"original")
        (self.root / "alias.cdae").symlink_to(self.root / "regular.cdae")
        with self.subTest(source=True), self.assertRaises(OSError):
            self.capture("alias.cdae")
        dest = self.root / Path(self.capture("regular.cdae")).name
        for linked in (True, False):
            dest.unlink()
            if linked:
                dest.symlink_to(self.root / "regular.cdae")
            else:
                dest.write_bytes(b"different")
            with self.subTest(linked=linked), self.assertRaises(OSError):
                self.capture("regular.cdae")

    @symlinks.needed
    def test_manifest_source_and_destination_are_regular_files(self):
        path = self.root / "tile.json"
        path.write_text('{"deck":{}}')
        (self.root / "alias.json").symlink_to(path)
        with self.subTest(source=True), self.assertRaises(OSError):
            self.capture("alias.json", True)
        dest = self.root / Path(self.capture(path.name, True)).name
        dest.unlink()
        dest.symlink_to(path)
        with self.subTest(destination=True), self.assertRaises(OSError):
            self.capture(path.name, True)

    def test_manifest_structure_limit(self):
        path = self.root / "tile.json"
        path.write_bytes(b'{"data":[' + b"0," * 1_000_000 + b'0]}')
        with self.assertRaisesRegex(OverflowError, "manifest"):
            self.capture(path.name, True)

    def test_manifest_rejects_malformed_managed_reference(self):
        path = self.root / "tile.json"
        path.write_text(json.dumps({"deck": {"shape": "/s/nested/shape.cdae"}}))
        with self.assertRaises((ValueError, OSError)):
            self.capture(path.name, True)
        path.write_text(json.dumps({"deck": {"shape": "/art/shapes/stock.dae"}}))
        self.assertEqual((self.root / Path(self.capture(path.name, True)).name).read_bytes(), path.read_bytes())

    def test_shared_town_faces(self):
        path = self.root / "tile.json"
        (self.root / "town.dds").write_bytes(b"texture")
        (self.root / "town.dae").write_bytes(b"shape")
        path.write_text(json.dumps({"townsigns": {"face": {"shape": "/s/town.dae", "texture": "/s/town.dds"}}}))
        faces = []
        for tile in ("2_3", "2_4"):
            safe = self.capture(path.name, True, "rg_g17_" + tile + "_ref")
            faces.append(json.loads((self.root / Path(safe).name).read_bytes())["townsigns"])
        self.assertEqual(*faces)
        import earthd
        retired = earthd.Server.geo_files(types.SimpleNamespace(out_dir=self.root), "roads", "g17_2_3")
        for file in retired:
            Path(file).unlink()
        for ref in faces[0]["face"].values():
            self.assertTrue((self.root / Path(ref).name).is_file())

    def test_manifest_limit(self):
        path = self.root / "tile.json"
        with path.open("wb") as f:
            f.write(b"{}")
            for _ in range(63):
                f.write(b" " * (1 << 20))
            f.write(b" " * ((1 << 20) - 2))
        self.assertEqual((self.root / Path(self.capture(path.name, True)).name).stat().st_size, 64 << 20)
        with path.open("ab") as f:
            f.write(b" ")
        with self.assertRaisesRegex((OSError, OverflowError), "manifest") as error:
            self.capture(path.name, True)
        self.assertIsInstance(error.exception, OverflowError)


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
            return {"elevation": 2, "hourly": {"time": [t-3600, t], "temperature_2m": [1, 1], "precipitation": [0, 0]}}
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
        svc = snow.Service(fetch=mock.Mock(side_effect=[data(utc-4*3600), data(utc-3*3600)]))
        svc.local_roads, svc.window = True, (2, 2)
        left = svc.forcing(0, 0, now=utc+3599)
        right = svc.forcing(1, 1, now=utc+3599)
        self.assertEqual(left[1], right[1])
        np.testing.assert_array_equal(left[0], right[0])

    def test_landcover_lookup_completion_is_atomic(self):
        import surface
        md = mock.Mock()
        s = surface.Surface(md)
        self.addCleanup(s.close)
        fixture = Tick()
        rs, pose = fixture.make()
        rs.surface = s
        key = pose.tile
        def finish(key):
            md.has.return_value = True
        md.has.return_value = False
        md.cell.return_value.layers = {"landcover": types.SimpleNamespace(sample=lambda x, y: 50)}
        with mock.patch.object(s, "_queue", side_effect=finish) as queue:
            rs._sites([key])
            self.assertNotIn(key, rs.sites, "the prefetch completed after the miss")
            self.assertEqual(rs._sites([key])[key][-1], 1000)
            rs.sites.clear()
            md.cell.return_value.layers = {"landcover": None}
            self.assertEqual(rs._sites([key])[key][-1], 0)
            self.assertIn(key, rs.sites, "confirmed ocean")
            rs.sites.clear()
            md.cell.side_effect = OSError("unreadable raster")
            rs._sites([key])
            self.assertNotIn(key, rs.sites)
            md.has.return_value = False
            queue.reset_mock()
            _, complete = s.classes(np.array([40.]), np.array([10.]), fetch=False, snapshot=True)
            self.assertFalse(complete)
            queue.assert_not_called()

    def test_forcing_and_regime_revision_invalidate_every_band(self):
        import snow
        cell = (40., 10.)
        recs, _, z = roadstate.synth_records("snowline", 2000)
        now = Tick.UTC
        times = [now - (len(recs)-1-i)*3600 for i in range(len(recs))]
        svc = types.SimpleNamespace(forcing=mock.Mock(return_value=(recs, times, z, *cell)))
        rs = roadstate.RoadState(svc, None, field="")
        sites = {(1, 1): (cell, 80, 0, 0)}
        rs.sites = sites
        with mock.patch("climate.koppen_at", side_effect=OSError("map unavailable")):
            self.assertFalse(rs._outputs(sites, now))
            self.assertFalse(rs.keys)
        with mock.patch("climate.koppen_at", return_value=1):
            rs._outputs(sites, now)
            self.assertEqual(rs.stats["evals"], 1)
        sites[2, 2] = (cell, 90, 0, 0)
        with mock.patch("climate.koppen_at", return_value=30):
            rs._outputs(sites, now)
            self.assertEqual(rs.stats["evals"], 3)
            recs = recs.copy()
            recs[-1, snow.F["F_PRECIP"]] += 100
            svc.forcing.return_value = (recs, times, z, *cell)
            rs._outputs(sites, now)
            self.assertEqual(rs.stats["evals"], 5)
            rs._outputs(sites, now)
            self.assertEqual(rs.stats["evals"], 5)

    def test_rollover_banks_from_outgoing_oldest_row(self):
        import snow
        recs, _, z = roadstate.synth_records("snowline", 100)
        storm = np.repeat(recs[:1], 248, axis=0)
        for col in ("F_T2M", "F_TD", "F_TSURF"):
            storm[:, snow.F[col]] = -1200
        storm[:, snow.F["F_PRECIP"]] = 0
        storm[1, snow.F["F_PRECIP"]] = 10000
        cell = (45., 0.)
        start = Tick.UTC - 241*3600
        def forcing(lat, lon, now=None, paired=False):
            end = (now-start)//3600 + 6
            begin = end - 246 - int(paired)
            times = list(range(start+begin*3600, start+end*3600, 3600))
            return storm[begin:end], times, z, lat, lon
        rs = roadstate.RoadState(types.SimpleNamespace(forcing=forcing), None, field="")
        site = (cell, 4, 0, 0)
        rs.sites = {(0, 0): site}
        with mock.patch("climate.koppen_at", return_value=30):
            _, prior, _ = rs._outputs(rs.sites, Tick.UTC)[site]
            delayed, current, _ = rs._outputs(rs.sites, Tick.UTC+3600)[site]
        banks = slice(*roadstate.layout()[3:5])
        self.assertTrue(any(prior[banks]))
        self.assertEqual(delayed, prior)
        self.assertFalse(any(current[banks]))

    def test_staged_1_staged_2_replays_only_2(self):
        import roads
        tr, key = roads.GeoTracker(), (2, 3)
        tr.aid = 1
        tr.sent.add(key)
        tr.skins.add(key)
        tr.info[key] = {"h": "old"}
        conn = types.SimpleNamespace(send=mock.Mock(), road_patch=True)
        def finish(level, generation, content=False):
            f = Future()
            f.set_result({"skin": (f"skin{level}", {"h": level}),
                          "content": ("tile", 0, {"h": "new"}, []) if content else None})
            tr._built(conn, 1, key, f, content, True, None, generation)
        tr.swap_begin(77)
        tr.redo_all()
        finish(1, 0, True)
        tr.reskin({key})
        finish(2, (0, 1))
        self.assertEqual(tr.swap_end(True), 1)
        msgs = [call.args[0] for call in conn.send.call_args_list if call.args[0]["type"] == "roads_skin"]
        self.assertEqual([(m["path"], m.get("swap")) for m in msgs], [("skin1", 77), ("skin2", 77), ("skin2", None)])
        self.assertEqual(tr.skin_h[key], 2)
        tr.swap_begin(78, local=True)
        tr.redo_all()
        tr.reskin({key})
        finish(2, (0, 1), True)
        self.assertFalse(tr.redo or tr.building)
        self.assertFalse(tr.swap_ready(), "rejected skin is still due at the commit barrier")
        finish(3, (0, 2))
        self.assertTrue(tr.swap_ready())
        tr.swap_end(False)
        tr.swap_begin(79, local=True)
        tr.info[key] = {"h": "old"}
        tr.deck_follow[key] = "old-deck"
        tr.redo_all()
        finish(3, (0, 2), True)
        tr.swap_end(False)
        self.assertEqual(tr.info[key]["h"], "old")
        self.assertEqual(tr.deck_follow[key], "old-deck")

    def test_local_swap_retries_provisional_content_and_skin(self):
        import roads
        tr, key = roads.GeoTracker(), (2, 3)
        tr.aid = 1
        tr.sent.add(key)
        tr.skins.add(key)
        tr.info[key] = {"h": "old"}
        claims = []
        def pool(conn, files):
            claims.append(set(files))
            return {}
        conn = types.SimpleNamespace(send=mock.Mock(), road_patch=True, s=types.SimpleNamespace(pool_shapes=pool))
        tr.swap_begin(77, local=True)
        tr.redo_all()

        def finish(path, gen, content=None, skin_complete=True, exact_short=False):
            f = Future()
            f.set_result({"skin": (path, {"h": path, "complete": skin_complete, "names": {"road": path}}),
                          "content": content, "exact_short": exact_short})
            tr._built(conn, 1, key, f, content is not None, True, None, gen)

        info = {"h": "new", "parts": {"rail": {}}}
        finish("short content", 0, ("tile-short", 1, dict(info, complete=False), []))
        finish("short exact", 0, ("tile-short", 1, info, []), exact_short=True)
        self.assertIn(key, tr.redo)
        self.assertIn(key, tr.retry)
        self.assertNotIn(key, tr.swap_held)
        self.assertFalse(tr.swap_ready())
        self.assertEqual(tr.info[key]["h"], "old")
        finish("short skin", 0, ("tile-final", 1, info, []), skin_complete=False)
        self.assertFalse(tr.redo)
        self.assertIn(key, tr.swap_held)
        self.assertIn(key, tr.reskinning)
        self.assertNotIn(key, tr.swap_versions)
        self.assertFalse(tr.swap_ready())
        self.assertFalse(claims)
        conn.send.assert_not_called()

        tr.reskin({key})
        tr.retry.clear()  # the retry deadline elapsed
        finish("obsolete", 0, skin_complete=False)
        self.assertFalse(tr.retry)
        self.assertFalse(tr.swap_ready())
        finish("final skin", (0, 1))
        self.assertTrue(tr.swap_ready())
        self.assertEqual(claims, [{"road"}])
        tr.swap_end(True)
        self.assertEqual(claims, [{"road"}, {"rail"}, {"road"}])
        self.assertEqual([call.args[0]["path"] for call in conn.send.call_args_list],
                         ["final skin", "tile-final", "final skin"])

    def test_local_swap_same_content_recovers_exact_at_commit(self):
        import roads
        key = (2, 3)
        for commit in (False, True):
            with self.subTest(commit=commit):
                tr = roads.GeoTracker()
                tr.aid = 1
                tr.sent.add(key)
                tr.skins.add(key)
                tr.info[key] = {"h": "same"}
                tr.shown[key] = {"deck": 0}
                tr.deck_follow[key] = "old-follow"
                tr.swap_begin(77, local=True)
                tr.redo_all()
                conn = types.SimpleNamespace(send=mock.Mock(), road_patch=True)
                for short in (True, False):
                    f = Future()
                    f.set_result({"content": ("tile", 1, {"h": "same"}, []),
                                  "skin": ("skin", {"h": "skin"}), "exact": {"deck": "exact"},
                                  "exact_short": short, "deck_follow": "new-follow"})
                    tr._built(conn, 1, key, f, True, True, "auto", 0)
                    self.assertEqual(tr.swap_ready(), not short)
                self.assertEqual([c.args[0]["type"] for c in conn.send.call_args_list], ["roads_skin"])
                tr.seal_swap()
                staged = conn.send.call_args_list[-1].args[0]
                self.assertEqual((staged["type"], staged["path"], staged["swap"]),
                                 ("roads_stage_deck", "exact", 77))
                self.assertEqual(tr.swap_staged, 2)
                self.assertEqual(tr.swap_end(commit), 0)
                messages = [c.args[0]["type"] for c in conn.send.call_args_list]
                self.assertEqual(messages, ["roads_skin", "roads_stage_deck"])
                self.assertEqual(tr.info[key], {"h": "same"})
                self.assertEqual(tr.shown[key], {"deck": int(commit)})
                self.assertEqual(tr.deck_follow[key], "new-follow" if commit else "old-follow")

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

    def test_mixed_clients_choose_their_own_geotile_skin(self):
        import earthd
        import roads
        import geodesy
        from test_stale_revisit import _Loop, _Conn
        frame = geodesy.EnuFrame(40., 10.)
        level = [2]*fast._ef.ROADSTATE_NL
        part = {"q": 2, "banks": [2]*5, "rs": level}
        legacy = {"q": 1, "banks": [1]*5}
        state = mock.Mock()
        state.skin_parts.return_value = (part, part, True)
        state.wear_snow.return_value = part
        server = types.SimpleNamespace(snow=types.SimpleNamespace(road_snow=legacy), connections=[], roadstate=state)
        for capable in (True, False):
            conn = _Conn()
            conn.s, conn.road_patch, conn.road_geo = server, capable, True
            conn.roads = roads.GeoTracker()
            self.addCleanup(conn.roads.close)
            server.connections.append(conn)
            wears = []
            def build(aid, x, y, content, skin, exact, **kwargs):
                options = {"local_skin": kwargs["local_skin"]} if "local_skin" in kwargs else {}
                wears.append(earthd.Server.wear_arg(server, (x, y), **options))
                return {"content": ("tile", 0, {"h": "content"}, []), "skin": ("skin", {"h": "skin"})}
            conn.roads.on_pose(conn, 1, 0, 0, _Loop(), build, frame=frame)
            self.assertTrue(wears)
            self.assertTrue(all(w["snow"] == (part if capable else legacy) for w in wears))
        self.assertEqual(earthd.Server.snow_roads_changed(server), 1)
        self.assertTrue(server.connections[0].roads.skins)
        self.assertFalse(server.connections[1].roads.skins)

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
                import buildings
                import bldhz
                with mock.patch.object(s, "roads_geo_ok", return_value=True), mock.patch.object(s, "far_geo_ok", return_value=True), \
                     mock.patch.object(buildings, "PACK_ON", True), mock.patch.object(bldhz, "on", return_value=True):
                    for cap, expect in [({}, False), ({"roadPatch": True, "deckPieces": True}, False),
                                        ({"deckPieces": 1}, False), ({"roadPatch": 1}, True)]:
                        w = _Writer()
                        c = earthd.Connection(s, None, w)
                        c.dispatch({"type": "hello", "protocol": earthd.PROTOCOL, "format": 4,
                                    "geoTiles": geotiles.Z, "roadGeo": roads.ROAD_GEO, "farGeo": buildings.FAR_GEO,
                                    "farPack": buildings.FAR_PACK, "farHz": bldhz.PROTO, **cap})
                        hello = next(m for m in w.msgs if m["type"] == "hello")
                        self.assertIsInstance(c.roads, roads.GeoTracker)
                        self.assertTrue(c.road_geo and c.far_geo and c.far_pack and c.far_hz)
                        self.assertEqual(c.road_patch, expect)
                        self.assertEqual(c.deck_pieces, cap == {"deckPieces": 1})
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
