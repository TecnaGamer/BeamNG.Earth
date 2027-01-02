"""The rock's own colour from the photo: one field for the near wall and the far one."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'server'), str(ROOT)]
import cliffcolors
import farcliffs
import imagery
import missindex
import revisit

LAT, LON = 37.0, -112.0
RED, CREAM, GREY = (180, 115, 80), (215, 195, 160), (150, 150, 150)


class RockHueTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = folder.name
        env = patch.dict(os.environ, {cliffcolors.PHOTO_CHAIN_ENV: 'bngs2,bngs2fine'})
        env.start()
        self.addCleanup(env.stop)
        self.lat, self.lon = (a.ravel() for a in np.meshgrid(
            LAT + np.linspace(0, .003, 25), LON + np.linspace(0, .003, 25), indexing='ij'))

    def photo(self, paint, missing=False):
        """Sentinel-2 round the place; paint(rows, columns) -> RGB of a tile's pixels, or one colour."""
        from PIL import Image
        cliffcolors._tile.cache_clear()
        zoom = cliffcolors.rock_source()[1]
        x0, y0 = imagery.mercator_px(LAT + .03, LON - .03, zoom)
        x1, y1 = imagery.mercator_px(LAT - .03, LON + .03, zoom)
        for x in range(int(x0 // 256), int(x1 // 256) + 1):
            for y in range(int(y0 // 256), int(y1 // 256) + 1):
                path = Path(self.cache, 'imagery', 'bngs2', str(zoom), str(x))
                path.mkdir(parents=True, exist_ok=True)
                if missing:
                    missindex.record(str(path / f'{y}.404'))
                    continue
                rgb = np.empty((256, 256, 3), np.uint8)
                rgb[:] = paint(*np.mgrid[:256, :256]) if callable(paint) else paint
                Image.fromarray(rgb).save(path / f'{y}.jpg', format='PNG')

    def tint(self):
        rgb, missing = cliffcolors.rock_field(self.cache, self.lat, self.lon)
        return cliffcolors.rock_tint(rgb), missing

    def assertHue(self, tint, colour, delta=.02):
        want = np.array(colour, float) / max(colour)
        np.testing.assert_allclose(tint / tint.max(axis=1, keepdims=True), np.tile(want, (len(tint), 1)), atol=delta)

    def test_red_stays_red_and_grey_stays_grey(self):
        for colour in (RED, CREAM, GREY):
            self.photo(colour)
            tint, missing = self.tint()
            self.assertEqual(missing, 0)
            self.assertHue(tint, colour, 1e-6)

    def test_near_and_far_show_the_same_colour(self):
        self.photo(lambda y, x: np.where((x // 16 + y // 16)[..., None] % 2, RED, CREAM))
        near, _ = self.tint()
        far = farcliffs._rock_tint(self.cache, self.lat, self.lon)
        np.testing.assert_allclose(far * farcliffs.ROCK_FACTOR, near, rtol=1e-12)
        self.assertGreater(np.ptp(near[:, 2] / near[:, 0]), .05, "the field follows the ground")

    def test_overexposed_green_and_shaded_pixels_do_not_colour_red_rock(self):
        others = np.array([(255, 253, 223), (252, 215, 170), (70, 110, 60), (120, 150, 190), (90, 88, 80), (20, 20, 22),
                           (225, 226, 228)])
        def paint(y, x):
            k = (x * 7 + y * 13) % 14
            return np.where((k < 7)[..., None], others[k % 7], RED)
        self.photo(paint)
        self.assertHue(self.tint()[0], RED)

    def test_a_few_dry_fields_in_a_green_valley_are_not_its_rock(self):
        self.photo(lambda y, x: np.where(((x % 32 < 4) & (y % 32 < 4))[..., None], (190, 160, 90), (60, 100, 50)))
        tint, _ = self.tint()
        self.assertLess(np.median(1. - tint.min(axis=1) / tint.max(axis=1)), .06)

    def test_dark_rock_all_over_is_dark(self):
        self.photo((42, 41, 39))
        tint, _ = self.tint()
        self.assertTrue((tint.max(axis=1) < 125).all())
        self.assertHue(tint, (42, 41, 39), 1e-6)
        self.photo((60, 100, 50))       # (trees hide the rock: neutral stone, not dark)
        np.testing.assert_allclose(self.tint()[0], 207.)

    def test_a_tint_is_never_clipped_per_channel(self):
        bright = np.array([[245., 170., 120.], [180., 115., 80.], [230., 215., 190.]])
        tint = cliffcolors.rock_tint(bright)
        self.assertLessEqual(tint.max(), cliffcolors.ROCK_TINT_MAX + 1e-9)
        held = cliffcolors.hold_hue(tint * 1.28)
        self.assertLessEqual(held.max(), 255. + 1e-9)
        for out in (tint, held):
            np.testing.assert_allclose(out / out[:, :1], bright / bright[:, :1])

    def test_two_tiles_agree_on_their_shared_edge(self):
        rng = np.random.default_rng(3)
        colours = np.array([RED, CREAM, GREY, (60, 100, 50), (30, 30, 30), (255, 253, 223)])
        blocks = rng.integers(0, len(colours), (64, 64))
        self.photo(lambda y, x: colours[blocks[y // 4, x // 4]])
        whole = self.tint()[0].reshape(25, 25, 3)
        for part in (np.s_[:, :13], np.s_[:, 12:]):
            lat, lon = (a.reshape(25, 25)[part] for a in (self.lat, self.lon))
            rgb, _ = cliffcolors.rock_field(self.cache, lat.ravel(), lon.ravel())
            np.testing.assert_array_equal(cliffcolors.rock_tint(rgb).reshape(*lat.shape, 3), whole[part])

    def test_a_far_tile_without_its_photo_is_neutral_and_not_kept(self):
        def far():
            with revisit.scope() as inputs:
                tint = farcliffs._rock_tint(self.cache, self.lat, self.lon)
            return tint * farcliffs.ROCK_FACTOR, inputs.kept_until()
        tint, kept = far()
        np.testing.assert_allclose(tint, 207.)
        self.assertFalse(kept[0], "its photo is still to come")
        self.photo(None, missing=True)
        tint, (whole, until) = far()
        np.testing.assert_allclose(tint, 207.)
        self.assertTrue(whole)
        self.assertIsNotNone(until, "no photo there: the answer of a day")
        self.photo(RED)
        tint, kept = far()
        self.assertHue(tint, RED, 1e-6)
        self.assertEqual(kept, (True, None))

    def test_imagery_off_is_neutral_and_final(self):
        with patch.dict(os.environ, {cliffcolors.PHOTO_CHAIN_ENV: ''}):
            tint, missing = self.tint()
        np.testing.assert_allclose(tint, 207.)
        self.assertEqual(missing, 0)

    def test_the_rocks_photo_keys_a_kept_far_tile_and_wall(self):
        import cliffsettings
        import farrestore
        settings = cliffsettings.CliffSettings(projected=True)

        def keys(chain):
            with patch.dict(os.environ, {cliffcolors.PHOTO_CHAIN_ENV: chain}):
                return farrestore.key('base', 256, 20), settings.content_parts
        with patch.object(cliffsettings, 'SETTINGS', settings):
            sentinel = keys('bngs2,bngs2fine,eox2016')
            self.assertEqual(len({keys('')[0], sentinel[0], keys('usgs,eox2016')[0]}), 3)
            self.assertEqual(keys('naipusda,naip,bngs2,usgs,bngs2fine,eox2016'), sentinel, "aerial photos: the same rock")
            with patch.dict(imagery.SOURCES, {n: imagery.dc_replace(imagery.SOURCES[n], max_zoom=13)
                                              for n in ('bngs2', 'bngs2fine')}):
                self.assertNotEqual(keys('bngs2,bngs2fine,eox2016'), sentinel, "another zoom")

    def test_one_zoom_whatever_the_packs_reach(self):
        for finest, limits, want in ((12, (), 12), (13, (), 13), (14, ((14, 50.),), 13), (13, ((13, 60.),), 12)):
            src = imagery.dc_replace(imagery.SOURCES['bngs2'], max_zoom=finest, zoom_max_lat=limits)
            with self.subTest(finest=finest, limits=limits), patch.dict(imagery.SOURCES, bngs2=src):
                self.assertEqual(cliffcolors.rock_source(), ('bngs2', want))

    def test_aerial_photos_on_disk_change_nothing(self):
        from PIL import Image
        self.photo(RED)
        want, _ = self.tint()
        for store, zoom in (('naipusda', 17), ('usgs', 16), ('usgs', 13)):
            x, y = (int(v // 256) for v in imagery.mercator_px(LAT, LON, zoom))
            for i in range(x - 8, x + 9):
                path = Path(self.cache, 'imagery', store, str(zoom), str(i))
                path.mkdir(parents=True)
                for j in range(y - 8, y + 9):
                    Image.new('RGB', (8, 8), (230, 209, 171)).save(path / f'{j}.jpg')
        with patch.dict(os.environ, {cliffcolors.PHOTO_CHAIN_ENV: 'naipusda,bngs2,usgs,bngs2fine,eox2016'}):
            tint, missing = self.tint()
        self.assertEqual(missing, 0)
        np.testing.assert_array_equal(tint, want)

    def test_a_shared_edge_is_equal_whatever_order_the_photos_arrive_in(self):
        """Two tiles on either side of a photo tile's edge, one photo coming before the other: a wall is neutral and not
        kept until all its colour reads is there, then both agree."""
        zoom = cliffcolors.rock_source()[1]
        x, y = imagery.mercator_px(LAT, LON, zoom)
        edge = np.ceil(x / 256) / 2 ** zoom * 360 - 180
        half = np.linspace(0, .003, 13)
        west, east = (np.meshgrid(LAT + np.linspace(0, .003, 25), lon, indexing='ij')
                      for lon in (edge - half[::-1], edge + half))

        def field(tile):
            return cliffcolors.rock_field(self.cache, tile[0].ravel(), tile[1].ravel())
        got = []
        for first in (0, 1):
            self.photo(lambda y, x: np.where((x // 16 + y // 16)[..., None] % 2, RED, CREAM))
            files = sorted(Path(self.cache).rglob('*.jpg'))
            later = [f for f in files if (int(f.parent.name) >= x // 256 + 1) == bool(first)]
            self.assertTrue(later and len(later) < len(files))
            held = {f: f.read_bytes() for f in later}
            for f in later:
                f.unlink()
            for tile in (west, east):
                rgb, missing = field(tile)
                self.assertEqual(missing, 2)
                np.testing.assert_array_equal(rgb, np.tile(cliffcolors.ROCK_NEUTRAL, (len(rgb), 1)))
            for f, data in held.items():
                f.write_bytes(data)
            (a, ma), (b, mb) = field(west), field(east)
            self.assertEqual((ma, mb), (0, 0))
            np.testing.assert_array_equal(a.reshape(25, 13, 3)[:, -1], b.reshape(25, 13, 3)[:, 0])
            got.append((a, b))
        np.testing.assert_array_equal(got[0], got[1])

    def test_dark_red_rock_keeps_its_hue(self):
        self.photo((80, 42, 30))
        tint, _ = self.tint()
        self.assertHue(tint, (80, 42, 30), 1e-6)
        self.assertLess(tint.max(), 207.)
        self.photo((14, 8, 6))      # (as good as black: the photo's noise, no hue)
        self.assertLess(np.ptp(self.tint()[0], axis=1).max(), 1.)

    def test_dry_grass_beside_grey_rock_hardly_tints_it(self):
        """Cream has dry grass's hue: only among grey rock, or in green land, is it grass."""
        grass, green = (200, 172, 130), (90, 120, 60)
        def spots(rest):
            return lambda y, x: np.where((x // 4 % 3 == 0)[..., None] & (y // 4 % 3 == 0)[..., None], grass, rest)
        for rest in (GREY, green):
            self.photo(spots(rest))
            tint = self.tint()[0]
            self.assertLess((1. - tint.min(axis=1) / tint.max(axis=1)).max(), .12)
        self.photo(spots(RED))
        tint = self.tint()[0]
        saturation = 1. - tint.min(axis=1) / tint.max(axis=1)
        self.assertGreater(saturation.min(), .3, "red rock with cream bands keeps both")
        self.assertGreater(np.ptp(saturation), .1)

    def test_the_photo_is_fetched_once_round_the_player_and_a_failure_is_not_hammered(self):
        import time
        import geodesy
        import netfetch
        zoom, asked, down = cliffcolors.rock_source()[1], [], [True]

        im = imagery.Imagery(self.cache, ('naipusda', 'bngs2', 'usgs', 'bngs2fine', 'eox2016'),
                             fetcher=netfetch.Fetcher(offline=True))
        self.addCleanup(im.close, wait=True)        # (the folder goes right after: no photo may still be written)

        def download(src, z, x, y):
            if imagery.store_of(src) != 'bngs2':
                return None
            asked.append((z, x, y))
            if down[0]:
                raise imagery.ImageryError('no answer')
            for i in range(x >> 3 << 3, (x >> 3 << 3) + 8):         # (a pack's tiles)
                for j in range(y >> 3 << 3, (y >> 3 << 3) + 8):
                    path = Path(im._paths(src, z, i, j)[0])
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b'x')
        frame, source = geodesy.EnuFrame(LAT, LON), cliffcolors.rock_source()
        with patch.object(im, '_download', download), patch.object(im, 'route_keys', return_value=[]):
            def settle(least=0):    # (`least` requests, however late a busy machine starts the thread, then quiet)
                end, n, still = time.monotonic() + 10., -1, 0
                while time.monotonic() < end and (len(asked) < least or still < 5):
                    still = still + 1 if len(asked) == n else 0
                    n = len(asked)
                    time.sleep(.03)
            keys = im.rock_keys(LAT, LON, source)
            im.warm(frame, [(0., 0.)], 300., 1., rock=source)
            settle(len(keys))
            self.assertEqual(sorted(asked), sorted(k[1:] for k in keys), "each tile once while the host is down")
            for step in range(20):              # (poses: the same list, then a new one)
                im.warm(frame, [(step * 400., 0.)], 300., 1., rock=source)
            settle()
            self.assertLess(len(asked), 2 * len(keys))
            down[0] = False
            asked.clear()
            im._warm_failed.clear()
            im._rock_again = 0.
            im._warm_want = []
            im.warm(frame, [(0., 0.)], 300., 1., rock=source)
            packs = len({(x >> 3, y >> 3) for _, _, x, y in keys})
            settle(packs)
            self.assertEqual(len(asked), packs, "a request a pack")
            self.assertEqual({k[1] for k in keys}, {zoom})


if __name__ == '__main__':
    unittest.main()
