"""A global far tile's texture made alone, on the shape the server has (blockworker.far_global_tile's shape;
earthd.Server._retexture, coarse_texture): the same bytes as with the geometry made again beside it, no geometry work, and
only for a shape built whole."""
import os
import sys
import tempfile
import types
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import blockworker  # noqa: E402
import earthd  # noqa: E402
import farfield as ff  # noqa: E402
import geotiles  # noqa: E402
import imagery  # noqa: E402
import revisit  # noqa: E402
import revisitpack  # noqa: E402

LAY = ff.Layout(64, 1024, True)
LAT, LON = 35.46, -118.77
Z = 11
X = int((LON + 180) / 360 * 2 ** Z)
Y = int((1 - np.arcsinh(np.tan(np.radians(LAT))) / np.pi) / 2 * 2 ** Z)
PX = 128


class SteepDem:
    def sample(self, lat, lon, zoom, progress=None):
        lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
        return 900 + 700 * np.sin(lat * 900) * np.cos(lon * 700) + 40 * np.sin(lat * 9000)


def photo(*a, **k):
    rng = np.random.default_rng(5)
    n = PX + 2 * imagery.FAR_GUTTER if hasattr(imagery, "FAR_GUTTER") else PX
    return imagery.FarPhoto(rng.integers(0, 255, (n, n, 3), np.uint8), None), {"eox2016": 16}


class TextureOnlyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        revisitpack.reset()
        self.addCleanup(revisitpack.reset)
        state = types.SimpleNamespace(cache_dir=self.tmp.name, dem=SteepDem(), md=None, sea=None, airports=None)
        self.enterContext(mock.patch.object(blockworker, "_s", state))
        self.enterContext(mock.patch.object(blockworker, "_imagery", lambda tex: types.SimpleNamespace(render_merc=None)))
        self.enterContext(mock.patch.object(imagery, "render_far", photo))

    def run_job(self, name, *shape):
        path = os.path.join(self.tmp.name, name)
        built, got = blockworker.far_global_tile(Z, X, Y, ff.global_dem_zoom(Z, 64), ff.global_dem_zoom(Z + 1, 64), LAY,
                                                 {"path": path, "px": PX}, *shape)
        with open(path, "rb") as fh:
            return built, got, fh.read()

    def test_same_bytes_no_geometry(self):
        built, got, want = self.run_job("a.dds")
        self.assertEqual(built.revisit_faults, (0, 0, None))
        self.assertEqual(built.grid.dtype, np.float32)
        kept, got2, again = self.run_job("b.dds")                    # (the geometry read back: what a re-render was)
        self.assertEqual(again, want)
        self.assertEqual((kept.grid.tobytes(), kept.size), (built.grid.tobytes(), built.size))
        with mock.patch.object(blockworker, "far_global_geometry", side_effect=AssertionError("geometry")):
            none, got3, alone = self.run_job("c.dds", (built.grid, built.size))
        self.assertIsNone(none)
        self.assertEqual(alone, want)
        self.assertEqual(tuple(got3), tuple(got))
        self.assertTrue(revisit.received(got3).complete)
        flat = np.zeros_like(built.grid)
        self.assertNotEqual(self.run_job("d.dds", (flat, built.size))[2], want, "control: the grid is in the texture")

    def test_a_short_texture_is_still_marked(self):
        built = self.run_job("a.dds")[0]

        def short(*a, **k):
            revisit.fault(here=True)
            return photo()
        with mock.patch.object(imagery, "render_far", short):
            got = self.run_job("b.dds", (built.grid, built.size))[1]
        self.assertFalse(revisit.received(got).complete)


class ServerTest(unittest.TestCase):
    """What _retexture and coarse_texture ask the far-tile process for."""

    def server(self, answers):
        s = earthd.Server.__new__(earthd.Server)
        s.out_dir, s.layout, s.tone, s.far_pool = "out", LAY, 1.0, mock.Mock()
        s.imagery = types.SimpleNamespace(chain=[], leaf_on=True, season_mode="auto", fetch_needed=lambda *a, **k: True)
        s.tile_tex_px = lambda anchor, tile: 512
        s.far_snow = lambda anchor, tile, px=None: None
        s.worker_retex = lambda: False
        s.tex_rev = {}
        s.coarse_imagery = lambda: s.imagery
        s.far_pool.submit = mock.Mock(side_effect=lambda *a: types.SimpleNamespace(result=lambda: answers.pop(0)))
        return s

    def tile(self):
        frame = geotiles.frame(X, Y, Z)
        self.assertIsNotNone(frame)
        return ff.GTile(Z, X, Y, 3, (0, 0, 1, 0, 1, 1, 0, 1), 15000.0)

    def info(self, **k):
        grid = np.ones((65, 65), np.float32)
        return replace(earthd.TileInfo([0, 0, 0], 1.0, None, 10.0, grid, 1, 0.0, tex_px=128,
                                       grid_faults=(0, 0, None)), **{"grid_size": 15001.5, **k})

    def test_retexture_sends_the_shape_it_has(self):
        done = revisit.stamp((77, {}), revisit.Build())
        prev = self.info()
        s = self.server([(None, None), (None, done)])           # (the photos not on disk at first: asked twice)
        got = s._retexture(types.SimpleNamespace(id=1), self.tile(), prev)
        self.assertEqual((got.tex_bytes, got.tex_px, got.rev), (77, 512, prev.rev + 1))
        for call in s.far_pool.submit.call_args_list:
            self.assertIs(call.args[-1][0], prev.grid)
            self.assertEqual(call.args[-1][1], 15001.5)
        self.assertEqual(s.far_pool.submit.call_count, 2)

    def test_a_shape_not_known_whole_is_made_again(self):
        done = revisit.stamp((77, {}), revisit.Build())
        for k in ({"grid_faults": None}, {"grid_faults": (1, 0, None)}, {"grid_faults": (0, 1, None)},
                  {"grid_faults": (0, 0, 5.0)}, {"grid_size": None}, {"grid": None}):
            s = self.server([(object(), done)])
            got = s._retexture(types.SimpleNamespace(id=1), self.tile(), self.info(**k))
            self.assertEqual(got.tex_bytes, 77)
            self.assertIsInstance(s.far_pool.submit.call_args.args[-1], dict, k)

    def test_coarse_texture_asks_again_for_the_texture_alone(self):
        done = revisit.stamp((77, {}), revisit.Build())
        for faults, alone in (((0, 0, None), True), ((1, 0, None), False)):
            built = types.SimpleNamespace(grid=np.ones((65, 65), np.float32), size=9.0, revisit_faults=faults)
            s = self.server([(built, None), (None if alone else built, done)])
            b, d = s.coarse_texture(types.SimpleNamespace(id=1), self.tile(), (0, "m"), 9, 10, 256, None)
            self.assertIs(b, built)
            self.assertEqual(d[1], 77)
            self.assertEqual(isinstance(s.far_pool.submit.call_args.args[-1], tuple), alone)


if __name__ == "__main__":
    unittest.main()
