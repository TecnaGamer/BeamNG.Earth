"""Run with python -m unittest discover -s server/tests -p test_roadappearance.py."""

import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import experimental
import roadappearance as appearance
import revisit
import srvrestart


class RoadAppearanceTest(unittest.TestCase):
    def test_normalization(self):
        self.assertIsNone(appearance.cache_value({}))
        self.assertIsNone(appearance.cache_value({"roadAppearance": "darkGray", "roadStrength": 0}))
        for preset, color in appearance.PRESETS.items():
            value = appearance.cache_value({"roadAppearance": preset})
            self.assertEqual(value, color[1:] + ":100.0")
        value = appearance.cache_value({"roadAppearance": "custom", "roadColor": "1122aa", "roadStrength": 50})
        self.assertEqual(appearance.active({appearance.ENV: value}), (17, 34, 170, 0.5))
        self.assertEqual(appearance.settings({"roadColor": "wrong"})["roadColor"], "#555555")
        self.assertIsNone(appearance.active({appearance.ENV: "333333:nan"}))

    def test_supervised_restart_and_cache_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, *experimental.SETTINGS_FILE)
            path.parent.mkdir()
            old = {"roadAppearance": "almostBlack", "roadStrength": 70}
            path.write_text(json.dumps(old), encoding="utf-8")
            env = {}
            experimental.apply(env, folder)
            srvrestart.supervisor_env(env, old)
            self.assertEqual(env[appearance.ENV], "181818:70.0")
            path.write_text("{}", encoding="utf-8")
            applied, fixed = srvrestart.start_view(folder, env)
            self.assertEqual(applied["roadAppearance"], "almostBlack")
            self.assertEqual(applied["roadStrength"], 70)
            self.assertNotIn("roadAppearance", fixed)
            restarted = {}
            experimental.apply(restarted, folder)
            self.assertNotIn(appearance.ENV, restarted)

        def key(environ):
            with patch.dict(os.environ, environ, clear=True), patch.object(revisit, "_switches", []):
                return revisit.switches_key()

        self.assertEqual(key(env), key(restarted), "road color must not invalidate road plans")
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(appearance.photo_key(), (("road-appearance", 24, 24, 24, 0.7),))
            self.assertEqual(appearance.photo_key(False), ())

    def test_far_photo_keys_carry_the_tint(self):
        import blockworker
        import farfield
        import surface

        def key(environ, painted=True):
            with patch.dict(os.environ, environ), patch.object(surface, "far_photo_roads", lambda size, px: painted), \
                    patch.object(revisit, "key", lambda *a: a), \
                    patch.object(blockworker, "_s", SimpleNamespace(cache_dir="/nonexistent", md=None, sea=None,
                                                                    airports=None, widths=None, surface=None)):
                if not environ:
                    os.environ.pop(appearance.ENV, None)
                tex = {"px": 256, "mask": None, "chain": ["usgs"], "tone": 1.0, "leaf_on": True, "season_mode": "auto"}
                return blockworker._far_tile_key(40.0, -77.0, farfield.Tile(3, 1, 2), 14, None, 13, False,
                                                 farfield.V131, tex)

        stock, dark = key({}), key({appearance.ENV: "303030:100.0"})
        self.assertNotIn("road-appearance", str(stock), "off: the key as before")
        self.assertEqual(dark[:-1], stock)
        self.assertEqual(dark[-1], ("road-appearance", 48, 48, 48, 1.0))
        self.assertEqual(key({appearance.ENV: "303030:100.0"}, painted=False), stock, "no road paint: no key part")

    def test_a_fixed_tint_is_reported_fixed(self):
        with tempfile.TemporaryDirectory() as folder:
            env = {appearance.ENV: "303030:100.0"}
            experimental.apply(env, folder, d={"roadAppearance": "darkGray"})
            self.assertEqual(env[appearance.ENV], "303030:100.0", "set by hand: kept")
            srvrestart.supervisor_env(env, {"roadAppearance": "darkGray"})
            self.assertTrue(set(appearance.KEYS) <= set(srvrestart.start_view(folder, env)[1]))

    def test_native_paved_tint(self):
        import numpy as np
        import earthfast as native

        self.assertTrue(getattr(native.PaintStyle, "SUPPORTS_ROAD_TINT", False), "Rebuild earthfast first")
        # Five parallel centerlines in PaintRoads' order, spaced so their edges do not overlap.
        rows = np.arange(6, 56, 10, dtype=np.float64)
        vertices = np.array([(x, y) for y in rows for x in (4, 56)], dtype=np.float64)
        bounds = np.array([(4, 56, y, y) for y in rows], dtype=np.float64)
        road = native.PaintRoads(
            vertices, np.full(10, np.nan), np.arange(0, 11, 2, dtype=np.int64),
            np.arange(5, dtype=np.uint8), np.zeros(5, bool), np.zeros(5, bool),
            np.arange(6, dtype=np.int64), bounds, np.full(5, 2.0), np.full(5, 2.0),
            np.empty((0, 2)), np.empty(0), np.array([0], dtype=np.int64),
        )
        rgb = np.full((60, 60, 3), 110, np.uint8)
        colors = np.full((5, 4), 100, np.float32)
        colors[:, 3] = 1
        tone = np.zeros((5, 9), np.float32)
        pavement = np.zeros((60, 60), np.uint8)
        pavement[4:8, 10:50] = 255

        def render(tint=None):
            style = native.PaintStyle(colors, tone, [0.0] * 36, tint)
            return native.paint_photo(rgb, 0, 0, 60, style, roads=road, has_roads=True, simple=True,
                                      pavement=[(4, pavement)])

        original = render()
        np.testing.assert_array_equal(render((24, 40, 56, 0.0)), original)
        for strength, color in ((0.5, [62, 70, 78]), (1.0, [24, 40, 56])):
            tinted = render((24, 40, 56, strength))
            # North-up photo, so concrete and asphalt are above the other classes.
            np.testing.assert_array_equal(tinted[32:], original[32:])
            np.testing.assert_array_equal(tinted[14, 30], color)
            np.testing.assert_array_equal(tinted[24, 30], color)
            np.testing.assert_array_equal(tinted[6, 30], color)
            np.testing.assert_array_equal(tinted[0, 0], rgb[0, 0])


if __name__ == "__main__":
    unittest.main()
