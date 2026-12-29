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
        zoom = imagery.SOURCES['bngs2fine'].max_zoom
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

    def tint(self, texel=1.):
        rgb, missing = cliffcolors.rock_field(self.cache, self.lat, self.lon, texel)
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
        far = farcliffs._rock_tint(self.cache, self.lat, self.lon, 4.)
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

    def test_dark_rock_all_over_is_dark_and_neutral(self):
        self.photo((42, 41, 39))
        tint, _ = self.tint()
        self.assertTrue((tint.max(axis=1) < 125).all())
        self.assertTrue((np.ptp(tint, axis=1) < 1e-9).all())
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
                tint = farcliffs._rock_tint(self.cache, self.lat, self.lon, 4.)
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

    def test_the_photo_sources_key_a_kept_far_tile(self):
        import cliffsettings
        import farrestore
        keys = set()
        with patch.object(cliffsettings, 'SETTINGS', cliffsettings.CliffSettings(projected=True)):
            for chain in ('', 'bngs2,bngs2fine', 'usgs,bngs2'):
                with patch.dict(os.environ, {cliffcolors.PHOTO_CHAIN_ENV: chain}):
                    keys.add(farrestore.key('base', 256, 20))
        self.assertEqual(len(keys), 3)


if __name__ == '__main__':
    unittest.main()
