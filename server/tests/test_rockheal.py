"""Rock built before its photo came: built and sent again once when it is in, never in a loop."""
import concurrent.futures
import inspect
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'server'), str(ROOT)]
import cliffcolors
import earthd
import farfield
import geodesy
import geotiles
import imagery
import missindex
import netfetch
import rockheal
import roads

LAT, LON = 37.0, -112.0
RED = (180, 115, 80)


class Loop:
    """An event loop that runs what it is handed at once."""
    def call_soon_threadsafe(self, fn, *args):
        fn(*args)


class RockHealTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {cliffcolors.PHOTO_CHAIN_ENV: 'bngs2'})
        env.start()
        self.addCleanup(env.stop)
        self.im = imagery.Imagery(os.path.join(folder.name, 'imagery'), ('bngs2',),
                                  fetcher=netfetch.Fetcher(offline=True))
        self.addCleanup(self.im.close)
        self.source = cliffcolors.rock_source()
        p = patch.object(rockheal.RockHeal.__init__, '__defaults__',
                         (.02, 200., None, None, 0.))       # (poll_s, rate, wanted, clear, near_s)
        p.start()
        self.addCleanup(p.stop)

    def server(self):
        s = object.__new__(earthd.Server)
        s.imagery, s.rock_heal, s.loop, s.connections = self.im, None, Loop(), []
        s.rock_photo = self.source
        s.anchors, s.far_owner, s.tiles, s.retex_todo, s.retex_rate = {}, {}, {}, set(), 0
        s.asked = []
        s.retex_request = lambda ck, pump=True, event=False: s.asked.append(ck)
        self.addCleanup(lambda: s.rock_heal and s.rock_heal.close())
        return s

    def path(self, tile, ext='jpg'):
        return Path(self.im._paths(self.im.chain[0], self.source[1], *tile)[ext != 'jpg'])

    def photo(self, tiles, data=None):
        from PIL import Image
        for t in tiles:
            self.path(t).parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path(t).with_suffix('.tmp')
            if data is None:
                Image.fromarray(np.full((256, 256, 3), RED, np.uint8)).save(tmp, format='PNG')
            else:
                tmp.write_bytes(data)
            os.replace(tmp, self.path(t))

    def until(self, what):
        end = time.monotonic() + 5
        while not what() and time.monotonic() < end:
            time.sleep(.01)
        self.assertTrue(what())

    def near(self, s):
        gx, gy = geotiles.tile_of(LAT, LON)[:2]
        tracker = roads.GeoTracker()
        tracker.sent, tracker.skins = {(gx, gy)}, {(gx, gy)}
        s.anchors[1] = types.SimpleNamespace(id=1, frame=geodesy.EnuFrame(LAT, LON))
        s.connections.append(types.SimpleNamespace(roads=tracker, active=1, focus=(9000., 0.)))
        return (gx, gy), tracker

    def car_at(self, s, key, m):
        """The car m east of the geotile's nearest edge."""
        q = geotiles.quad(s.anchors[1].frame, *key)
        s.connections[0].focus = (float(q[:, 0].max()) + m, float(q[:, 1].mean()))

    def test_a_road_tile_near_the_car_is_held_and_sent_once_the_car_is_away(self):
        s = self.server()
        key, tracker = self.near(s)
        box = (LAT, LON, LAT, LON)
        self.photo(cliffcolors.rock_tiles(*box))
        asked, again = [], tracker.again
        tracker.again = lambda keys: (asked.append(set(keys)), again(keys))
        self.car_at(s, key, 100.)
        s.rock_wait(("near", *key), box)
        time.sleep(.2)
        self.assertEqual((asked, list(s.rock_heal.wait)), ([], [("near", *key)]))
        s.connections[0].active = None          # (no place yet: no position)
        time.sleep(.1)
        self.assertEqual(asked, [])
        s.connections[0].active = 1
        self.car_at(s, key, 500.)
        self.until(lambda: asked)
        tracker.sent.add(key)
        s.rock_wait(("near", *key), box)
        time.sleep(.1)
        self.assertEqual(asked, [{key}])

    def test_a_car_that_came_near_since_the_look_holds_the_tile_too(self):
        s = self.server()
        key, tracker = self.near(s)
        item = ("near", *key)
        self.car_at(s, key, 100.)
        s.rock_heal = rockheal.RockHeal(lambda t: True, None)
        s.rock_heal.wait[item] = ((1, 1),)
        self.assertEqual(s.rock_heal.look(), [item])
        s.rock_photo_in(item)
        self.assertIn(key, tracker.sent)
        self.assertEqual(dict(s.rock_heal.wait), {item: ((1, 1),)})

    def test_a_held_tile_the_game_dropped_is_forgotten(self):
        s = self.server()
        key, tracker = self.near(s)
        self.car_at(s, key, 100.)
        self.photo(cliffcolors.rock_tiles(LAT, LON, LAT, LON))
        s.rock_wait(("near", *key), (LAT, LON, LAT, LON))
        time.sleep(.1)
        self.assertTrue(s.rock_heal.wait)
        tracker.sent.clear()
        self.until(lambda: not s.rock_heal.wait)
        self.assertFalse(s.rock_heal.done)

    def test_road_tiles_go_one_every_two_seconds_and_far_ones_as_they_are(self):
        self.assertEqual((rockheal.NEAR_CLEAR_M, rockheal.NEAR_S), (400., 2.))
        heal = rockheal.RockHeal(lambda t: True, None, near_s=rockheal.NEAR_S)
        far, near = [("far", i) for i in range(3)], [("near", i, 0) for i in range(3)]
        for item in far + near:
            heal.wait[item] = ((1, 1),)
        now = [100.]
        with patch.object(rockheal.time, 'monotonic', lambda: now[0]):
            self.assertEqual(heal.look(), near[:1] + far)
            now[0] += 1.9
            self.assertEqual(heal.look(), [])
            now[0] += .1
            self.assertEqual(heal.look(), near[1:2])
            now[0] += 2.
            self.assertEqual(heal.look(), near[2:])
        self.assertFalse(heal.wait)

    def test_a_wall_is_asked_for_again_once_when_its_photo_is_in(self):
        s = self.server()
        key, tracker = self.near(s)
        box = (LAT, LON, LAT + .002, LON + .002)
        tiles = cliffcolors.rock_tiles(*box)
        s.rock_wait(("near", *key), box)
        self.photo(tiles[:-1])
        time.sleep(.1)
        self.assertIn(key, tracker.sent, "a tile of the photo still to come")
        self.photo(tiles[-1:])
        self.until(lambda: key not in tracker.sent)
        tracker.sent.add(key)               # (sent again; were it neutral once more it is not asked for again)
        s.rock_wait(("near", *key), box)
        time.sleep(.1)
        self.assertIn(key, tracker.sent)
        self.assertFalse(s.rock_heal.wait)

    def test_a_far_tile_is_rendered_again_once(self):
        s = self.server()
        s.anchors[7] = types.SimpleNamespace(id=7, frame=geodesy.EnuFrame(LAT, LON))
        tile = farfield.Tile(1, 0, 0)
        ck = (7, tile.key)
        info = types.SimpleNamespace(tile=tile, material="m", stale=False, retex_repeat=2)
        s.tiles[ck] = info
        s.tile_where = lambda anchor, t: (anchor.frame, 0., 0., 1024.)
        s.rock_wait_far(ck, info)
        time.sleep(.1)
        self.assertEqual((s.asked, info.stale), ([], False))
        (_, tiles), = s.rock_heal.wait.items()
        self.photo(tiles)
        self.until(lambda: s.asked)
        self.assertEqual((info.stale, info.retex_repeat), (True, 0))
        info.stale = False
        s.rock_wait_far(ck, info)
        time.sleep(.1)
        self.assertEqual(s.asked, [ck])

    def test_a_photo_that_never_comes_asks_for_nothing(self):
        s = self.server()
        key, tracker = self.near(s)
        with patch.object(self.im, '_download', side_effect=AssertionError("fetched")) as download:
            s.rock_wait(("near", *key), (LAT, LON, LAT, LON))
            time.sleep(.2)
            download.assert_not_called()
        self.assertIn(key, tracker.sent)
        self.assertEqual(len(s.rock_heal.wait), 1)

    def test_rock_off_waits_for_nothing(self):
        s = self.server()
        s.rock_photo = ()
        s.rock_wait(("near", 1, 2), (LAT, LON, LAT, LON))
        self.assertIsNone(s.rock_heal)

    def test_the_tiles_waited_for_are_all_the_field_reads(self):
        box = (LAT, LON, LAT + .002, LON + .002)
        self.photo(cliffcolors.rock_tiles(*box))
        lat, lon = (a.ravel() for a in np.meshgrid(np.linspace(box[0], box[2], 9), np.linspace(box[1], box[3], 9)))
        rgb, missing = cliffcolors.rock_field(os.path.dirname(self.im.cache_dir), lat, lon)
        self.assertEqual(missing, 0)
        self.assertGreater(float(np.ptp(rgb[0])), 40.)

    def test_a_damaged_photo_is_fetched_once_more_then_missing(self):
        key = (self.im.chain[0], self.source[1], 10, 20)
        self.photo([(10, 20)], b'not a picture')
        self.assertFalse(self.im.photo_settled(key))
        self.assertFalse(self.im.on_disk_or_missing(key), "dropped: fetched again")
        self.photo([(10, 20)], b'not a picture')
        self.assertTrue(self.im.photo_settled(key))
        self.assertTrue(missindex.known(str(self.path((10, 20), '404'))))
        self.photo([(11, 20)])
        self.assertTrue(self.im.photo_settled((*key[:2], 11, 20)))

    def missed(self, tile):
        return missindex.known(str(self.path(tile, '404')))

    def test_a_photo_that_cannot_be_read_now_is_kept(self):
        import builtins
        import errno
        key, path = (self.im.chain[0], self.source[1], 10, 20), self.path((10, 20))
        self.photo([(10, 20)])
        real = builtins.open
        for err in (PermissionError(errno.EACCES, "held"), OSError(errno.EMFILE, "too many open files")):
            def held(p, *a, **k):
                if str(p) == str(path):
                    raise err
                return real(p, *a, **k)
            with self.subTest(err=err), patch.object(builtins, 'open', held):
                for _ in range(3):
                    self.assertFalse(self.im.photo_settled(key))
            self.assertTrue(path.exists())
            self.assertFalse(self.missed((10, 20)))
            self.assertFalse(self.im._photo_bad)
        self.assertTrue(self.im.photo_settled(key))

    def test_a_good_photo_clears_the_damage_before_it(self):
        key = (self.im.chain[0], self.source[1], 10, 20)
        for data, want in ((b'bad', False), (None, True), (b'bad again', False)):
            self.photo([(10, 20)], data)
            self.assertEqual(self.im.photo_settled(key), want)
        self.assertFalse(self.missed((10, 20)), "not two in a row")

    def test_a_damaged_photo_that_cannot_be_dropped_now_is_not_counted(self):
        key = (self.im.chain[0], self.source[1], 10, 20)
        self.photo([(10, 20)], b'not a picture')
        with patch.object(imagery.os, 'remove', side_effect=PermissionError("held")):
            for _ in range(3):
                self.assertFalse(self.im.photo_settled(key))
        self.assertFalse(self.missed((10, 20)))
        self.assertFalse(self.im.photo_settled(key))
        self.assertFalse(self.path((10, 20)).exists())

    def test_two_threads_at_one_damaged_photo_drop_it_once(self):
        """The second thread read the damaged bytes too; before it acts the first dropped the file (and, the second
        time round, a good copy came)."""
        key, path = (self.im.chain[0], self.source[1], 10, 20), self.path((10, 20))
        act = self.im._photo_damaged
        for refetched in (False, True):
            with self.subTest(refetched=refetched):
                self.im._photo_bad.clear()
                self.photo([(10, 20)], b'not a picture')

                def second(*a):
                    self.assertFalse(act(*a))           # (the first thread's)
                    if refetched:
                        self.photo([(10, 20)])
                    return act(*a)
                with patch.object(self.im, '_photo_damaged', second):
                    self.assertFalse(self.im.photo_settled(key))
                self.assertFalse(self.missed((10, 20)))
                self.assertEqual(path.exists(), refetched)
        self.assertTrue(self.im.photo_settled(key))

    def test_a_tile_nobody_has_any_more_is_forgotten_and_the_thread_sleeps(self):
        s = self.server()
        key, tracker = self.near(s)
        ck = (7, "L1_0_0")
        s.tiles[ck] = types.SimpleNamespace(material="m", stale=False, retex_repeat=0)
        box = (LAT, LON, LAT, LON)
        s.rock_wait(("near", *key), box)
        s.rock_wait(("far", ck), box)
        time.sleep(.1)
        self.assertEqual(len(s.rock_heal.wait), 2)
        tracker.sent.clear()                    # (a drop; a teleport's prune takes the anchor's far tiles)
        self.until(lambda: list(s.rock_heal.wait) == [("far", ck)])
        s.tiles.clear()
        self.until(lambda: not s.rock_heal.wait)
        time.sleep(.05)
        with patch.object(s.rock_heal, 'look', side_effect=AssertionError("polled")) as look:
            time.sleep(.2)
            look.assert_not_called()
        self.photo(cliffcolors.rock_tiles(*box))
        time.sleep(.1)
        self.assertEqual(s.asked, [])
        tracker.sent.add(key)                   # (back, neutral again: waited for as a new one)
        s.rock_wait(("near", *key), box)
        self.until(lambda: key not in tracker.sent)

    def test_a_tile_between_its_build_and_its_record_is_not_forgotten(self):
        looks = iter([False, True, False, True, True])
        heal = rockheal.RockHeal(lambda t: False, None, wanted=lambda item: next(looks))
        heal.wait["a"] = ((1, 1),)
        for _ in range(5):
            heal.look()
        self.assertIn("a", heal.wait)

    def test_the_thread_ends_when_closed(self):
        s = self.server()
        key, _ = self.near(s)
        s.rock_wait(("near", *key), (LAT, LON, LAT, LON))
        thread = s.rock_heal.thread
        self.assertTrue(thread.is_alive())
        s.rock_heal.close()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        s.rock_wait(("near", 1, 2), (LAT, LON, LAT, LON))
        self.assertIs(s.rock_heal.thread, thread, "none started after the end")
        self.assertIn("server.rock_heal.close()", inspect.getsource(earthd))

    def road_server(self, info):
        """A server whose road process answers a content with this info."""
        s = self.server()
        fut = concurrent.futures.Future()
        fut.set_result({"content": ("path", 0, info, []), "skin": None})
        s.anchors[1] = types.SimpleNamespace(id=1, lat=LAT, lon=LON, zooms=(15,))
        s.mapdata, s.road_pool = object(), types.SimpleNamespace(submit=lambda *a: fut)
        s.out_dir = s.vfs_dir = s.near_visual = ""
        s.sidewalks = s.buildings = s.gas_stations = s.dej_on = False
        s.geo_rules = lambda gx, gy: (False, False, 0., None, "US", 15)
        s.anchor_q, s.keep_fuel_pads = (lambda anchor: 0.), (lambda pads: None)
        for name in ("is_abandoned", "stale_of", "geo_cancel_queued", "pole_profile", "towns_enabled", "wear_arg",
                     "keep_fuel_tried"):
            p = patch.object(earthd.Server, name, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)
        return s

    def test_the_road_build_notes_a_geotile_short_of_its_photo(self):
        gx, gy = geotiles.tile_of(LAT, LON)[:2]
        for rock, info, want in ((True, {"photo_pending": 1}, 1), (True, {}, 0), (False, {"photo_pending": 1}, 0)):
            with self.subTest(rock=rock, info=info):
                s = self.road_server(info)
                if not rock:
                    s.rock_photo = ()
                s.connections.append(types.SimpleNamespace(roads=roads.GeoTracker()))
                s.connections[0].roads.building.add((gx, gy))
                self.assertIsNotNone(earthd.Server.build_roads_geo.__wrapped__(s, 1, gx, gy))
                self.assertEqual(s.rock_heal is not None, bool(want))
                if want:
                    (item, tiles), = s.rock_heal.wait.items()
                    self.assertEqual(item, ("near", gx, gy))
                    self.assertEqual(list(tiles), cliffcolors.rock_tiles(*geotiles.info(gx, gy)[2:]))

    def test_a_place_asks_for_the_rocks_photo_only_with_the_rock_on(self):
        for rock in (self.source, ()):
            s = self.server()
            s.rock_photo, s.mapdata, s.layout = rock, None, farfield.Layout()
            with patch.object(self.im, 'warm') as warm:
                s.warm_place(types.SimpleNamespace(frame=geodesy.EnuFrame(LAT, LON)), 5., 6.)
            self.assertEqual(warm.call_count, int(bool(rock)))
            if rock:
                self.assertEqual((warm.call_args.args[1], warm.call_args.kwargs), ([(5., 6.)], {"rock": rock}))

    def hue(self, colours):
        rgb = np.asarray(colours, float)[:, :3]
        return rgb[:, 2] / rgb[:, 0]

    def test_the_wall_sent_again_has_the_hue(self):
        """The real content build twice in one road process, one cache: neutral and not kept, then coloured and kept."""
        import revisit
        import sheerrock
        import test_picnic_pending as harness
        case = harness.ConvergenceTest('order_b')
        case.setUp()
        self.addCleanup(case.doCleanups)
        cache = case.root / 'cache'
        _, _, south, west, north, east = geotiles.info(case.gx, case.gy)
        tiles = cliffcolors.rock_tiles(south, west, north, east)
        tints, parts = [], case.bw._tile_parts

        def with_wall(*a, **k):
            P = parts(*a, **k)
            waiting, until = [], []
            tint, missing = sheerrock._tint(str(cache), np.array([south, north]), np.array([west, east]))
            sheerrock._photo_wait(missing, waiting, until)
            tints.append(tint)
            P.photo_faults, P.photo_until = len(waiting), min(until, default=None)
            return P

        with patch.object(case.bw, '_tile_parts', with_wall):
            first, _ = case.build('one', 'cache', harness.source(lambda key, kind: []))
            self.assertEqual(first[2].get("photo_pending"), 1, first[2])
            self.assertFalse(case.kept('cache'))
            # (a saved area's build of it: short of the photo alone, no failure; areas.py)
            ahead = case.bw.prebuild_geo(case.gx, case.gy, 15, str(case.root / 'scratch'), True, False, False, False,
                                         0., None, 'FR', '/test', pole_profile=case.profile)
            self.assertEqual(ahead, case.bw.NO_PHOTO)
            import areas
            self.assertEqual(areas.NO_PHOTO, case.bw.NO_PHOTO)
            tints.pop()
            for x, y in tiles:
                path = cache / 'imagery' / self.source[0] / str(self.source[1]) / str(x) / f'{y}.jpg'
                path.parent.mkdir(parents=True, exist_ok=True)
                from PIL import Image
                Image.new('RGB', (256, 256), RED).save(path, format='PNG')
            second, _ = case.build('two', 'cache', harness.source(lambda key, kind: []))
        self.assertNotIn("photo_pending", second[2])
        self.assertTrue(case.kept('cache'))
        self.assertEqual(len(tints), 2, "the neutral one was served from no cache")
        np.testing.assert_allclose(self.hue(tints[0]), 1.)
        np.testing.assert_allclose(self.hue(tints[1]), RED[2] / RED[0], atol=.02)

    def test_the_far_tile_sent_again_has_the_hue(self):
        """The real retexture and _tile_done: the first shape is neutral and noted, the next, once the photo is in, is
        a new file with the hue."""
        import cdae
        import cliffsettings
        import test_farcliffs as harness
        from dataclasses import replace
        from PIL import Image
        cache = os.path.dirname(self.im.cache_dir)
        server = earthd.Server(os.path.join(cache, 'user'), cache, imagery=None)
        self.addCleanup(server.hm_pool.shutdown)
        self.addCleanup(server.tile_pool.shutdown)
        self.addCleanup(lambda: server.rock_heal and server.rock_heal.close())
        server.imagery, server.loop, server.surface = self.im, Loop(), harness.Cover(60)
        server.rock_photo = self.source
        tile = farfield.Tile(1, 0, 0)
        anchor = types.SimpleNamespace(id=1, frame=geodesy.EnuFrame(LAT, LON))
        server.anchors[1] = anchor
        ck = server.far_ck(1, tile.key)
        info = earthd.TileInfo([0, 0, 0], 1., None, 100., None, 10, 0., material=server.matslots.take(ck),
                               texture=server.texture_name(*ck), tile=tile, tex_px=32, cliff_colors=True)
        server.tiles[ck], hues, asked = info, [], []

        def shape_colours(path, **geometry):
            rock = np.unique(geometry['tris'][geometry['tri_materials'] == 1])
            solid = rock[geometry['uvs2'][rock, 0] == .5]
            hues.append(self.hue(geometry['colors'][solid]))
            return write(path, **geometry)

        def rendered(anchor, tile, prev):
            name = server.texture_name(*ck, prev.rev + 1)
            Image.new('RGB', (32, 32), (85, 99, 121)).save(Path(server.out_dir) / name, format='PNG')
            return replace(prev, rev=prev.rev + 1, texture=name, stale=False)

        def again():
            prev = server.tiles[ck]
            fut = concurrent.futures.Future()
            fut.set_result(server.retexture(anchor, tile, prev))
            lease = earthd.farowner.admit(server, ck, "retex")
            server._tile_done(ck, fut, lease)
            return server.tiles[ck]

        write = cdae.write
        with patch.object(cliffsettings, 'SETTINGS', cliffsettings.CliffSettings(projected=True)), \
                patch.object(server, '_retexture', rendered), patch.object(cdae, 'write', shape_colours), \
                patch.object(server, '_tile_geometry', lambda *a: harness.built(slope=4)), \
                patch.object(server, 'retex_request', lambda ck, pump=True, event=False: asked.append(ck)):
            grey = again()
            self.assertTrue(grey.rock_pending)
            self.assertIn(("far", ck), server.rock_heal.wait)
            self.photo(server.rock_heal.wait[("far", ck)])
            self.until(lambda: asked)
            self.assertTrue(server.tiles[ck].stale)
            red = again()
        self.assertFalse(red.rock_pending)
        self.assertNotEqual(red.shape, grey.shape)
        np.testing.assert_allclose(hues[0], 1., atol=.012)
        np.testing.assert_allclose(hues[1], RED[2] / RED[0], atol=.02)

    def test_a_far_process_says_its_shape_is_neutral_and_keeps_none(self):
        """The first build's way: the shape is encoded in a far-tile process, the server only stamps its name in."""
        import pickle
        import cliffsettings
        import farrestore
        import revisit
        import test_farcliffs as harness
        from PIL import Image
        cache = os.path.dirname(self.im.cache_dir)
        ground = os.path.join(cache, 'ground.png')
        Image.new('RGB', (32, 32), (85, 99, 121)).save(ground)
        built = harness.built(slope=4)
        with revisit.scope() as whole:
            pass
        with patch.object(cliffsettings, 'SETTINGS', cliffsettings.CliffSettings(projected=True)):
            kept = farrestore.keep(cache, 'k', built, 32, 20, cliff_frame=geodesy.EnuFrame(LAT, LON),
                                   cliff_surface=harness.Cover(60), cliff_texture=ground,
                                   texture_faults=revisit.record(whole))
        self.assertFalse(kept)
        back = pickle.loads(pickle.dumps(built))
        self.assertIsNotNone(back.shape_plain)
        self.assertTrue(back.rock_pending)


if __name__ == '__main__':
    unittest.main()
