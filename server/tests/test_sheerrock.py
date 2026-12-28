"""Sheer walls use height UVs. Gentle terrain and explicit off stay cheap."""
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'server'), str(ROOT)]
import cliffsettings
import geotiles
import modtextures
import sheerrock


class WallTest(unittest.TestCase):
    def setUp(self):
        self.tile = geotiles.geobox(68419, 46324)
        self.grade = 25
        self.sizes = []
        self.cover = 60
        self.urban = None

    def sample(self, lat, lon, zoom, *, cached_only):
        self.assertTrue(cached_only)
        self.sizes.append(lat.size)
        return 1000 + np.clip((lon - self.tile.frame.lon0) * 77000 * self.grade, -180, 180)

    def classes(self, lat, lon, *, fetch):
        self.assertFalse(fetch)
        return np.full_like(lat, self.cover), True

    def build(self):
        return sheerrock.build(self.tile, self, 15, self, [], None)

    def test_gentle_tile_stops_after_probe(self):
        self.grade = 1.5
        self.assertIsNone(self.build())
        self.assertEqual(self.sizes, [(sheerrock.PROBE + 1)**2])

    def test_cliff_uses_elevation(self):
        wall = self.build()
        self.assertEqual(wall['material'], 'bne_sheer_rock')
        self.assertFalse(wall['close'])
        self.assertLessEqual(len(wall['tris']), 2 * sheerrock.MAX_CELLS)
        self.assertTrue(np.isfinite(wall['uvs']).all())
        self.assertTrue(np.allclose(np.linalg.norm(wall['normals'], axis=1), 1))
        self.assertEqual(len(wall['colors']), len(wall['positions']))
        # Edges on a single profile climb hundreds of metres despite little plan area.
        a, b, c = wall['tris'].T
        dz = wall['positions'][b, 2] - wall['positions'][a, 2]
        dv = wall['uvs'][b, 1] - wall['uvs'][a, 1]
        ratio = dv[dz > 20] * sheerrock.REPEAT / dz[dz > 20]
        self.assertGreater(len(ratio), 0)
        self.assertTrue(((ratio > .55) & (ratio < 1.45)).all())

    def test_feather_includes_holes_and_survives_shared_edge(self):
        keep = np.ones((20, 20), bool)
        keep[8, 8] = False
        fade = sheerrock._edge_field(keep)
        self.assertEqual(fade.shape, (15, 15))
        np.testing.assert_equal(fade[5, 2:10], [3, 2, 1, 0, 0, 1, 2, 3])
        # An adjoining tile with continuous cliff must not introduce an outline.
        np.testing.assert_equal(fade[:, 0], sheerrock.FEATHER)
        self.assertFalse(keep[8, 8])

    def test_vertical_faces_and_concave_foot(self):
        # A narrow but tall face gets detail even on an edge. A concave
        # foot can be covered by the coarser LOD and should feather first.
        h = np.full((30, 30), 1000.)
        cells = np.array([2, 3, 4])
        z = np.array([1000., 1000., 940.])
        weight = sheerrock._coverage(np.array([0, 3, 3]), np.array([.02, .09, .09]),
                                    h, cells, cells, sheerrock.CELLS + 1, z)
        self.assertGreater(weight[0], .9)
        self.assertGreater(weight[1], .8)
        self.assertLess(weight[2], .01)

    def test_blend_and_colour_are_baked(self):
        wall = self.build()
        uv = wall['uvs2']
        self.assertTrue((uv[:, 1] == .5).all())
        self.assertEqual(uv[:, 0].min(), 0)
        self.assertEqual(uv[:, 0].max(), .5)
        self.assertTrue(((uv[:, 0] > 0) & (uv[:, 0] < .5)).any())
        self.assertGreater(np.ptp(wall['colors'][:, 0]), 25)
        self.assertTrue((wall['colors'][:, 3] == 255).all())
        self.assertTrue((uv[wall['tris'], 0] > 0.).any(axis=1).all())
        np.testing.assert_array_equal(wall['colors'], self.build()['colors'])

    def test_full_rock_tile_coarsens_within_budget(self):
        def plane(lat, lon, zoom, cached_only):
            return 1500 + (lon - self.tile.frame.lon0) * 800000
        with patch.object(self, 'sample', side_effect=plane):
            wall = self.build()
        self.assertEqual(len(wall['tris']), 2 * (sheerrock.CELLS // 2)**2)
        self.assertLessEqual(len(wall['tris']), 2 * sheerrock.MAX_CELLS)

    def test_chart_crosses_tile_boundary(self):
        south = self.build()
        self.tile = geotiles.geobox(self.tile.gx, self.tile.gy - 1)
        north = self.build()
        def edge(wall, limit):
            xyz = wall['positions']
            idx = np.flatnonzero(np.abs(xyz[:, 1] - limit(xyz[:, 1])) < .1)
            attrs = np.column_stack((wall['uvs'], wall['uvs2'], wall['colors']))
            return attrs[idx[np.argsort(xyz[idx, 0])]]
        delta = edge(south, max) - edge(north, min)
        self.assertGreater(len(delta), 2)
        self.assertTrue(np.allclose(delta[:, :2], np.rint(delta[:, :2]), atol=1.e-5))
        np.testing.assert_allclose(delta[:, 2:], 0, atol=1.e-5)

    def test_missing_dem_does_not_cache_a_hole(self):
        with patch.object(self, 'sample', side_effect=lambda lat, *a, **kw: np.full_like(lat, np.nan)), \
                patch('revisit.fault') as fault:
            self.assertIsNone(self.build())
            fault.assert_called_once_with(here=True)

    def test_exclusions(self):
        for self.cover in (0, 40, 50, 70, 80):
            self.assertIsNone(self.build())
        self.cover = 60
        line = np.array([[0., -200., 0.], [0., 200., 0.]])
        with patch('surface._roads_list_enu', return_value=[('road', SimpleNamespace(width=8), line, 0)]):
            self.assertIsNone(self.build())

    def test_startup_and_installed_maps_agree(self):
        for settings in ({}, {'quality': 'medium'}, {'quality': 'high', 'naturalCliffs': 'false'}):
            self.assertFalse(cliffsettings.projected({}, settings))
        for value in ('0', '1'):
            self.assertFalse(cliffsettings.projected({'BNE_CLIFFS': value}, {'quality': 'high'}))
        for preset in ('high', 'ultra', 'extreme'):
            env = cliffsettings.frozen_env({}, {'quality': preset})
            self.assertTrue(cliffsettings.CliffSettings.from_env(env).projected)
            self.assertFalse(cliffsettings.projected(cliffsettings.frozen_env(env, {'quality': 'low'})))
        cliffs = {k: v for k, v in modtextures.manifest().items() if '/cliff/' in k}
        with patch.object(modtextures, '_sha256_file', return_value='hash'):
            plan = modtextures.plan(entries=cliffs, env=env)
        self.assertEqual({Path(k).name for k in plan}, {'natural_near.normal.dds', 'natural_base.color.dds'})


if __name__ == '__main__':
    unittest.main()
