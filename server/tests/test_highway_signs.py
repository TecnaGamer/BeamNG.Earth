"""Highway signs (from cody196's PR #363): the road worker and the in-process fallback build the same sign tiles
without changing road geometry or physics; the stream's bookkeeping; the sign shards' reader (railtags.SignTags)."""
import asyncio
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blockworker
import earthd
import geodesy
import geotiles
import highwaysigns
import milemarkers
import railtags
import signshards
import roads
import revisit
import signstream
from test_blockworker import FakeDem, FakeMapData
from test_roads import FRAME, LAT, LON, FakeConn, features, rules


class FakeTags:
    """railtags.SignTags' interface with fixed records."""

    def __init__(self, objects=(), built='test'):
        self.objects, self.built = list(objects), built

    def version(self):
        return self.built

    def known(self):
        return self.built

    def query(self, lon0, lat0, lon1, lat1, kinds=None):
        return [o for o in self.objects if lon0 <= o['lon'] <= lon1 and lat0 <= o['lat'] <= lat1]


def fixture(raw_dir):
    f = features([[(-1900., 100.), (700., 100.)], [(0., 100.), (100., -20.), (200., -100.)]],
                 ['motorway', 'motorway'], ids=['osm:w10:0', 'osm:w20:0'])
    f.rules['oneway'] = rules([(0, 1.), (1, 1.)], 'float')
    f.rules['subclass'] = rules([(1, 'link')])
    f.attrs['osm_lanes'] = np.array([2., 1.])
    md = FakeMapData(f, roads.cells_of_tile(FRAME, 0, 0)[0])
    md.cache_dir, md.fetcher = raw_dir, None
    main, ramp = f.parts(0)[0][0], f.parts(1)[0][0]
    exit_obj = dict(id=-20, lon=float(ramp[0][0]), lat=float(ramp[0][1]), tags={}, ways=[],
                    exit=dict(label=dict(ref='36', names=['Auburn'], routes=[]),
                              approach=[main[0].tolist(), ramp[0].tolist()], ramp=ramp.tolist(),
                              main_ids=[10], ramp_id=20, side=1))
    la, lo, _ = FRAME.enu_to_geodetic(150., 100., 0.)
    mile = milemarkers._object('MD', 95, 116, 'E', [float(lo), float(la)], [1., 0.], 'osm')
    md.highway_signs = highwaysigns.Source(md, tags=FakeTags([exit_obj, mile]))
    return md


def server(md, out):
    anchor = SimpleNamespace(id=1, lat=LAT, lon=LON, frame=FRAME, zooms=[15], bridges=None, tunnels=None)
    ns = SimpleNamespace(mapdata=md, anchors={1: anchor}, road_pool=None, far_bld_pool=None, sign_pool=None,
        gas_stations=False, surface=None,
        grader_for=lambda a: None, ground=lambda f, la, lo, z, g=None: z, dem=FakeDem(),
        grader_lock=threading.Lock(), sea=None, buildings=False, road_widths=None,
        left_hand=lambda a: False, mph=lambda a: True, anchor_q=lambda a: None, buried=lambda a: 0.0,
        country=lambda a: 'US', lamp_region=lambda a: None, keep_fuel_pads=lambda pads: None,
        airports=None, near_visual='detail', out_dir=out, vfs_dir='/temp/test', sidewalks=False,
        _tunnel_ground=lambda a, g: None, dej_on=True,    # (the German junction signs' setting, on)
        towns_on=False)                                    # (the town signs: their speed rule not here)
    ns.chain_view = lambda *a, **kw: earthd.Server.chain_view(ns, *a, **kw)
    ns.seat_for = earthd.Server.seat_for.__get__(ns)
    return ns


def init_sign_worker(raw_dir):
    """Spawn-safe fixture: exercise the actual worker entry point in another process."""
    blockworker._s = SimpleNamespace(md=fixture(raw_dir), dem=FakeDem(), widths=None, surface=None,
        airports=None, sea=None, anchor=lambda *a: (None, None))


class PipelineTest(unittest.TestCase):
    def test_spawned_sign_pool_matches_thread_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            md = fixture(root)
            self.addCleanup(md.highway_signs.close)
            direct, worker = Path(root, 'direct'), Path(root, 'worker')
            direct.mkdir()
            worker.mkdir()
            expected = earthd.Server.build_signs_tile(server(md, str(direct)), 1, 0, 0)
            with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context('spawn'),
                                     initializer=init_sign_worker, initargs=(root,)) as pool:
                srv = server(md, str(worker))
                srv.sign_pool = pool
                self.assertEqual(earthd.Server.build_signs_tile(srv, 1, 0, 0), expected)
            self.assertEqual({p.name: p.read_bytes() for p in direct.iterdir()},
                             {p.name: p.read_bytes() for p in worker.iterdir()})

    def test_revisited_roads_can_get_fresh_signs_without_rebuilding_roads(self):
        with tempfile.TemporaryDirectory() as root:
            md = fixture(root)
            self.addCleanup(md.highway_signs.close)
            first, revisit_dir = Path(root, 'first'), Path(root, 'revisited')
            first.mkdir()
            revisit_dir.mkdir()
            state = SimpleNamespace(md=md, dem=FakeDem(), widths=None, surface=None, airports=None, sea=None,
                                    lock=threading.Lock(), cache_dir=root, bridges={},
                                    anchor=lambda *a: (None, None))
            with mock.patch.object(blockworker, '_s', state), mock.patch.object(revisit, 'ON', True), \
                    mock.patch.object(revisit, 'SKIP', set()):
                blockworker.roads_tile(1, LAT, LON, 15, 0, 0, str(first), '/temp/first', False, .05)
                self.assertTrue(list(Path(root, 'revisit').rglob('*.rpk')))     # (kept in a pack)
                with mock.patch.object(blockworker, '_roads_tile', side_effect=AssertionError('cache missed')):
                    path, _, pads = blockworker.roads_tile(
                        2, LAT, LON, 15, 0, 0, str(revisit_dir), '/temp/revisited', False, .05)
                self.assertEqual(path, '/temp/revisited/roads_2_0_0.json')
                self.assertEqual(pads, [])
                signs = blockworker.signs_tile(2, LAT, LON, 15, 0, 0, str(revisit_dir), '/temp/revisited')
                data = json.loads((revisit_dir / Path(signs[0]).name).read_text())
                self.assertIn('exits', data)
                self.assertIn('mileposts', data)
                self.assertIn('/temp/revisited/', data['exits']['shape'])

    def test_the_town_signs_speed_rule_only_with_the_buildings(self):
        """The sign tiles leave Germany's general limits out (towns_on) only where the town signs stand: their road
        tiles' props, which come with the buildings; with --buildings off no Ortstafel stands, so the 50 does (Codex on
        PR #892)."""
        import concurrent.futures
        import townentry
        got = []

        class Pool:
            def submit(self, fn, *args):
                got.append(args[-1])
                fut = concurrent.futures.Future()
                fut.set_result(None)
                return fut
        with tempfile.TemporaryDirectory() as root, mock.patch.object(townentry, 'ENV', ''):
            md = fixture(root)
            for buildings in (False, True):
                srv = server(md, root)
                srv.sign_pool, srv.towns_on, srv.buildings = Pool(), True, buildings
                earthd.Server.build_signs_tile(srv, 1, 0, 0)
            md.highway_signs.close()
        self.assertEqual(got, [False, True])

    def test_sign_worker_and_fallback_match_without_touching_road_outputs(self):
        with tempfile.TemporaryDirectory() as root:
            md = fixture(root)
            dirs = [Path(root, name) for name in ('direct', 'worker', 'roads')]
            for path in dirs:
                path.mkdir()
            direct = server(md, str(dirs[0]))
            expected = earthd.Server.build_signs_tile(direct, 1, 0, 0)
            blockworker._s = SimpleNamespace(md=md, dem=FakeDem(), widths=None, surface=None,
                airports=None, sea=None, anchor=lambda *a: (None, None))
            result = blockworker.signs_tile(1, LAT, LON, 15, 0, 0, str(dirs[1]), '/temp/test')
            self.assertEqual(result, expected)
            for path in dirs[0].iterdir():
                self.assertEqual(path.read_bytes(), (dirs[1] / path.name).read_bytes(), path.name)
            data = json.loads((dirs[0] / 'signs_1_0_0.json').read_text())
            self.assertIn('exits', data)
            self.assertIn('mileposts', data)
            self.assertNotIn('colliders', data)
            self.assertEqual(data['chunks'], [])
            road_server = server(md, str(dirs[2]))
            with mock.patch.object(highwaysigns, 'build_tile', side_effect=AssertionError('road waited on signs')):
                earthd.Server.build_roads_tile(road_server, 1, 0, 0)
            before = {p.name: p.read_bytes() for p in dirs[2].iterdir()}
            earthd.Server.build_signs_tile(road_server, 1, 0, 0)
            for name, content in before.items():
                self.assertEqual(content, (dirs[2] / name).read_bytes(), name)
            md.highway_signs.close()

    def test_optional_source_failure_keeps_road_build_available(self):
        with tempfile.TemporaryDirectory() as root:
            md = fixture(root)
            with mock.patch.object(highwaysigns, 'tile_objects', side_effect=OSError('offline')):
                with self.assertLogs('earthd.highwaysigns', level='WARNING'):
                    result = earthd.Server.build_signs_tile(server(md, root), 1, 0, 0)
            self.assertIsNotNone(result)
            self.assertIsNotNone(earthd.Server.build_roads_tile(server(md, root), 1, 0, 0))
            md.highway_signs.close()

    def test_outside_the_us_no_sign_data_is_asked_for(self):
        with tempfile.TemporaryDirectory() as root:
            md = fixture(root)
            far = SimpleNamespace(**vars(server(md, root)))
            frame = earthd.geodesy.EnuFrame(48.85, 2.35, 0.0)      # (Paris)
            far.anchors = {1: SimpleNamespace(id=1, lat=48.85, lon=2.35, frame=frame, zooms=[15], bridges=None,
                                              tunnels=None)}
            with mock.patch.object(highwaysigns, 'tile_objects', side_effect=AssertionError('asked')):
                path, n = earthd.Server.build_signs_tile(far, 1, 0, 0)
            self.assertEqual(n, 0)


class StreamingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tracker = signstream.Tracker()
        self.addCleanup(self.tracker.close)
        self.conn = SimpleNamespace(s=SimpleNamespace(out_dir=self.temp.name), sent=[])
        self.conn.send = self.conn.sent.append
        self.pending = []
        self.queued = []
        def queue(*args):
            future = asyncio.get_running_loop().create_future()
            self.pending.append(future)
            self.queued.append(args[2:])
            return future
        self.loop = SimpleNamespace(run_in_executor=queue)
        self.build = mock.Mock()

    def pose(self, ready, aid=1, version='test', x=0., y=0.):
        self.tracker.on_pose(self.conn, aid, x, y, self.loop, self.build, ready, version=version)

    async def finish(self, index=0, aid=1, n=None):
        result = signstream.write_tile(self.temp.name, '/temp/test', aid, 0, 0, (None, None, None))
        if n is not None:
            result = (result[0], n)
        self.pending[index].set_result(result)
        await asyncio.sleep(0)

    async def test_waits_for_roads_and_empty_replacements_do_not_pool_stale_shapes(self):
        self.pose(set())
        self.assertFalse(self.pending)
        self.pose({(0, 0)})
        pool = self.conn.s.pool_shapes = mock.Mock(return_value={})
        await self.finish(n=1)
        self.assertEqual(self.conn.sent[0]['key'], 's0_0')
        self.assertEqual(pool.call_args.args[1], {})
        self.pose({(0, 0)})
        self.assertEqual(len(self.pending), 1)
        self.pose(set(), x=roads.DROP_M + 2 * roads.TILE)
        self.assertEqual(self.conn.sent[-1]['type'], 'roads_drop')
        self.assertEqual(self.conn.sent[-1]['key'], 's0_0')

    async def test_visible_signs_survive_road_retry_and_refresh(self):
        geo = roads.GeoTracker()
        self.addCleanup(geo.close)
        reach = roads.TILE / 2 * 2 ** .5
        under = {(a, b) for a, b, _ in geotiles.tiles_near(
            FRAME, .5 * roads.TILE, .5 * roads.TILE, reach, exact=True)}
        geo.retry = {key: 1. for key in under}
        self.assertIn((0, 0), geo.ready_tiles(FRAME, 0., 0., 0.))
        self.pose({(0, 0)})
        await self.finish(n=1)
        for _ in range(3):
            # GeoTracker removes expired cooldowns while the next build runs.
            geo.retry.clear()
            self.assertEqual(geo.ready_tiles(FRAME, 0., 0., 0.), set())
            self.pose(set())
            self.assertEqual([m['type'] for m in self.conn.sent], ['roads_tile'])
            geo.retry = {key: 1. for key in under}
            self.pose({(0, 0)})
            self.assertEqual(len(self.pending), 1, 'road retries must not rebuild visible signs')
        # A successful road refresh can temporarily clear readiness too.
        geo.retry.clear()
        geo.sent, geo.skins = set(under), set(under)
        geo.again(under)
        self.assertEqual(geo.ready_tiles(FRAME, 0., 0., 0.), set())
        self.pose(set())
        self.assertEqual(len(self.pending), 1)
        self.assertEqual([m['type'] for m in self.conn.sent], ['roads_tile'])
        self.pose(set(), x=roads.DROP_M + 2 * roads.TILE)
        self.assertEqual([m['type'] for m in self.conn.sent], ['roads_tile', 'roads_drop'])

    async def test_rebase_does_not_retain_previous_anchor_signs(self):
        self.pose({(0, 0)})
        await self.finish(n=1)
        self.pose(set(), aid=2)
        self.assertFalse(self.tracker.sent)
        self.assertFalse(self.tracker.wanted)
        self.pose({(0, 0)}, aid=2)
        await self.finish(1, aid=2, n=1)
        self.assertEqual([m['anchorId'] for m in self.conn.sent], [1, 2])

    async def test_refresh_in_flight_requeues_and_discards_old_index_result(self):
        self.pose({(0, 0)})
        self.tracker.refresh()
        await self.finish()
        self.assertFalse(self.conn.sent)
        self.pose({(0, 0)})
        await self.finish(1, n=1)
        self.assertEqual(len(self.conn.sent), 1)
        self.assertFalse(self.tracker.stale)

    async def test_in_flight_signs_follow_the_delivered_road_generation(self):
        frame = geodesy.EnuFrame(53.69, 17.56)
        lat, lon, _ = frame.enu_to_geodetic(3., 5., 0.)
        key = geotiles.tile_of(lat, lon)
        x, y, _ = geotiles.frame(*key).geodetic_to_enu(lat, lon, 0.)
        replacement = (("pl_b_33_50", float(x), float(y), 0., 0.),)

        for first in (False, True):
            with self.subTest(first_road_has_replacement=first):
                self.tracker.close()
                self.tracker = signstream.Tracker()
                self.addCleanup(self.tracker.close)
                self.pending.clear()
                self.queued.clear()
                self.conn.sent.clear()
                geo = self.conn.roads = roads.GeoTracker()
                geo.aid, geo.frame = 1, frame

                def deliver(mapped):
                    info = {"h": str(mapped), "parts": {}, "complete": mapped}
                    if mapped:
                        info["pl_signs"] = replacement
                    result = asyncio.get_running_loop().create_future()
                    result.set_result({"content": ("/temp/test/road.json", 0, info, [])})
                    geo._built(self.conn, 1, key, result, True, False, None)

                deliver(first)
                self.pose({(0, 0)})
                self.assertEqual(len(self.queued[0]), 4 if first else 3)
                if first:
                    geo.swap_begin("replacement")
                deliver(not first)
                if first:
                    self.assertEqual(geo.published_polish_signs(), {key: replacement})
                    geo.swap_end(True)
                await self.finish(n=1)
                self.assertFalse(any(m["key"] == "s0_0" for m in self.conn.sent))
                self.pose({(0, 0)})
                self.assertEqual(len(self.queued[1]), 3 if first else 4)
                if not first:
                    import plstock
                    self.assertTrue(plstock.Nearby(self.queued[1][3]).matched("B-33-50", 3., 3., 0.))
                await self.finish(1, n=1)
                self.assertEqual(self.conn.sent[-1]["key"], "s0_0")

    async def test_anchor_roads_publish_replacements_when_json_is_sent_by_path(self):
        from guardrails import polish_groups

        self.conn.roads = tracker = roads.Tracker()
        tracker.aid = 1
        group = "pl_b_33_50"
        row = [polish_groups().index(group), 3., 5., 0., 0.]
        name = "roads_1_0_0.json"
        path = Path(self.temp.name, name)
        path.write_text(json.dumps({"guardrails": {"groups": polish_groups(), "items": [row]}}), encoding="utf-8")
        with mock.patch.object(roads.staging, "inline_raw", return_value=None):
            built = roads._anchor_tile_inline(lambda: ("/temp/test/" + name, 0), self.temp.name)
        result = asyncio.get_running_loop().create_future()
        result.set_result(built)
        tracker._built(self.conn, 1, (0, 0), result)
        self.assertNotIn("data", self.conn.sent[-1])
        self.pose({(0, 0)})
        self.assertEqual(self.queued[0][3], ((group, *row[1:]),))

    async def test_rebases_bound_work_and_do_not_announce_old_anchor(self):
        self.pose({(0, 0), (1, 0), (2, 0)})
        self.assertEqual(len(self.pending), signstream.WORKERS)
        self.pose({(0, 0)}, aid=2)
        self.assertEqual(len(self.pending), signstream.WORKERS)
        await self.finish()
        self.assertFalse(self.conn.sent)
        self.pose({(0, 0)}, aid=2)
        self.assertEqual(len(self.pending), signstream.WORKERS + 1)

    async def test_departed_tile_and_closed_connection_reject_completed_work(self):
        self.pose({(0, 0)})
        self.pose(set())
        await self.finish()
        self.assertFalse(self.conn.sent)
        self.pose({(0, 0)})
        self.tracker.close()
        await asyncio.sleep(0)
        self.assertFalse(self.conn.sent)

    async def test_worker_failure_retries_later_without_dropping_roads(self):
        self.pose({(0, 0)})
        with self.assertLogs('earthd.signs', level='WARNING'):
            self.pending[0].set_exception(OSError('unavailable'))
            await asyncio.sleep(0)
        self.assertFalse(self.conn.sent)
        self.pose({(0, 0)})
        self.assertEqual(len(self.pending), 1)
        self.tracker.retry[(0, 0)] = 0.
        self.pose({(0, 0)})
        self.assertEqual(len(self.pending), 2)

    async def test_road_setting_reset_cancels_old_sign_jobs_and_resends_signs(self):
        self.pose({(0, 0)})
        old = self.tracker
        self.conn.roads, self.conn.signs = roads.Tracker(), old
        earthd.Connection.dispatch(self.conn, {'type': 'roads_reset'})
        self.addCleanup(self.conn.roads.close)
        self.addCleanup(self.conn.signs.close)
        await asyncio.sleep(0)
        self.assertTrue(old.closed)
        self.assertTrue(self.pending[0].cancelled())
        self.tracker = self.conn.signs
        self.pose({(0, 0)})
        await self.finish(1, n=1)
        self.assertEqual([m['key'] for m in self.conn.sent], ['s0_0'])

    async def test_an_empty_tile_is_not_announced_unless_it_replaces_signs(self):
        self.pose({(0, 0)})
        await self.finish()
        self.assertFalse(self.conn.sent)
        self.assertEqual(self.tracker.sent, {(0, 0)})
        self.pose({(0, 0)}, version='next week')     # (new sign data: the tile again, its empty result sent)
        self.assertEqual(self.tracker.stale, {(0, 0)})
        await self.finish(1)
        self.assertEqual([m['key'] for m in self.conn.sent], ['s0_0'])

    async def test_sign_data_arriving_rebuilds_the_tiles_sent_without_it(self):
        self.pose({(0, 0)}, version=None)
        await self.finish(n=1)
        self.pose({(0, 0)}, version='built')
        self.assertEqual(len(self.pending), 2)


if __name__ == '__main__':
    unittest.main()
