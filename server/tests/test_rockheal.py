"""Rock built before its photo came: built and sent again once when it is in, never in a loop."""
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
        p = patch.object(rockheal.RockHeal.__init__, '__defaults__', (.02, 200.))     # (poll_s, rate)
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
        s.connections.append(types.SimpleNamespace(roads=tracker))
        return (gx, gy), tracker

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


if __name__ == '__main__':
    unittest.main()
