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


class ProjectionTest(unittest.TestCase):
    def test_island_needs_a_safe_common_projection(self):
        # All corners of the centre triangle also belong to two faces
        # using chart 1. An uphill slope can join. Its reverse cannot.
        tris = np.array([[0, 1, 2], [1, 0, 3], [2, 1, 4], [0, 2, 5]])
        pos = np.array([[0., 0., 0.], [1., 0., 1.], [0., 1., 0.],
                        [0., -1., 0.], [1., 1., 1.], [-1., 0., -1.]])
        charts = np.array([0, 1, 1, 1])
        self.assertEqual(sheerrock._join_charts(pos, tris, charts.copy()).tolist(), [1]*4)
        pos[1, 2] = -1.
        # The two west-facing triangles now need the opposite tilt.
        # The old chart 0 compressed the centre to a third of its area
        # and chart 1 folded the adjacent face back over itself.
        np.testing.assert_array_equal(sheerrock._join_charts(pos, tris, charts.copy()), [3, 3, 1, 1])

    def test_reversed_projection_on_a_saddle(self):
        pos = np.array([[0., 0., 0.], [2., 0., -.5], [2., 2., 1.2], [2., -2., 1.4]])
        tris = np.array([[0, 1, 2], [1, 0, 3]])
        # Identical averaged normals can hide a reversal in actual slope.
        charts = sheerrock._join_charts(pos, tris, np.array([2, 2]))
        np.testing.assert_array_equal(charts, [0, 2])


class BankTest(unittest.TestCase):
    def setUp(self):
        import surface
        self.q = np.full((64, 64), 33000, np.uint16)
        self.q[:, 32:] -= 1024
        self.idx = np.full_like(self.q, surface.GRASS, np.uint8)

    def mesh(self):
        import cutbanks
        return cutbanks.mesh(self.q, self.idx, 1., 1/256, (-32., -32., -10.))

    def test_sharp_step_feathers_with_bounded_stretch(self):
        import cutbanks
        before = self.q.copy()
        mesh = self.mesh()
        np.testing.assert_array_equal(before, self.q)
        tris = mesh['tris']
        self.assertLessEqual(len(tris), 2*cutbanks.MAX_CELLS)
        fade = mesh['uvs2'][:, 0]
        self.assertEqual(fade.max(), .5)
        self.assertEqual(fade.min(), 0.)
        self.assertTrue((fade[tris] > 0).any(axis=1).all())
        # An inclined chart must also bound the projected area loss.
        p, q, r = mesh['positions'][tris].transpose(1, 0, 2)
        a, b, c = mesh['uvs'][tris].transpose(1, 0, 2) * cutbanks.REPEAT_M
        u, v = b-a, c-a
        area = np.abs(u[:, 0]*v[:, 1] - u[:, 1]*v[:, 0])
        self.assertTrue(np.all(np.linalg.norm(np.cross(q-p, r-p), axis=1) < 1.74*area))

    def test_trail_shoulder_uses_terrain_diagonals_and_fades_into_dirt(self):
        import surface
        self.idx.fill(surface.DIRT)
        # A 1.8 m rise is too shallow for the natural cliff detector.
        self.q[:, 32:] = 33460
        self.q[::2, 32] += 30
        before = self.idx.copy()
        mesh = self.mesh()
        np.testing.assert_array_equal(self.idx, before)
        pos = mesh['positions']
        x, y = pos[:, :2].astype(int).T
        lift = pos[:, 2] - self.q[y, x]/256.
        self.assertTrue((lift >= 0).all() and lift.max() <= .055001)
        self.assertTrue((x >= 30).all() and (x <= 33).all())
        self.assertTrue((lift[(x == 30) | (x == 33)] == 0).all())
        # The two vertices a square's faces share define its diagonal.
        xy = pos[mesh['tris'], :2].astype(int)
        for row in (18, 19):
            pair = xy[(xy.min(axis=1) == [31, row]).all(axis=1)]
            self.assertEqual(len(pair), 2)
            diagonal = set(map(tuple, pair[0])) & set(map(tuple, pair[1]))
            self.assertEqual(diagonal, {(31, row+1), (32, row)} if row == 18 else {(31, row), (32, row+1)})
        self.q[:] = 33000 + np.arange(64)*20
        self.assertIsNone(self.mesh())

    def test_trail_bend_has_bounded_uv_area_and_no_paved_overlap(self):
        import cutbanks
        import surface
        self.idx.fill(surface.DIRT)
        self.idx[:, :26] = surface.ASPHALT
        y, x = np.indices(self.q.shape)
        self.q[:] = np.where(x < 24 + abs(y-32)//2, 33000, 32400)
        mesh = self.mesh()
        tri = mesh['tris']
        pos = mesh['positions'][tri]
        self.assertGreaterEqual(pos[:, :, 0].min(), 26)
        p, q, r = pos.transpose(1, 0, 2)
        a, b, c = mesh['uvs'][tri].transpose(1, 0, 2) * cutbanks.REPEAT_M
        u, v = b-a, c-a
        area = u[:, 0]*v[:, 1] - u[:, 1]*v[:, 0]
        self.assertTrue(np.all(np.linalg.norm(np.cross(q-p, r-p), axis=1) <= 1.733*area))

    def test_bank_reaches_last_cell_without_crossing_the_rim(self):
        self.q.fill(33000)
        self.q[:, -1] += 768
        mesh = self.mesh()
        x = mesh['positions'][:, 0]
        self.assertEqual(x.max(), 63)
        self.assertTrue((mesh['uvs2'][x == 63, 0] == 0).all())
        self.assertGreater(mesh['uvs2'][x == 62, 0].max(), 0.)

    def test_exclusions_and_cost_limits(self):
        import cutbanks
        import surface
        with patch.object(cutbanks, 'MAX_CELLS', 5):
            self.assertIsNone(self.mesh())
        for code in (surface.ASPHALT, surface.MUD, surface.SNOW, 255):
            self.idx[24:36] = code
            mesh = self.mesh()
            y = mesh['positions'][mesh['tris'], 1].mean(axis=1)
            self.assertFalse(((y >= 24) & (y < 36)).any())
        self.q[:] = 65534
        self.assertIsNone(self.mesh())
        self.q[:] = np.arange(64)*768
        self.assertIsNone(self.mesh())

    def test_publication_only_for_projected_quality(self):
        import cutbanks
        import tempfile
        info = dict(heightmap='hm_1_0_0_1.png', cx=0, cy=0, maxHeight=256, zBase=-10.)
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(cliffsettings, 'SETTINGS', cliffsettings.CliffSettings()):
                cutbanks.write(info, tmp, self.q, self.idx)
            self.assertNotIn('cutBanks', info)
            with patch.object(cliffsettings, 'SETTINGS', cliffsettings.CliffSettings(projected=True)):
                cutbanks.write(info, tmp, self.q, self.idx)
            self.assertEqual(info['cutBanks'], 'hm_1_0_0_1_banks.cdae')
            self.assertLessEqual((Path(tmp)/info['cutBanks']).stat().st_size, cutbanks.MAX_BYTES)


class WallTest(unittest.TestCase):
    def setUp(self):
        self.tile = geotiles.geobox(68419, 46324)
        self.grade = 25
        self.sizes = []
        self.cover = 60
        self.urban = None

    def sample(self, lat, lon, zoom, *, cached_only, decoded):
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

    def test_corner_slope_retains_saddles_and_is_rotation_invariant(self):
        # Opposing edges cancel in an averaged gradient. The slope of
        # a planar patch must still be the ordinary squared gradient.
        for heights, expected in (([[0., 2.], [2., 0.]], 8.),
                                  ([[0., 3.], [4., 7.]], 25.),
                                  ([[0., 0.], [0., 5.]], 50.)):
            for k in range(4):
                rise = sheerrock._rise_squared(np.rot90(heights, k))
                np.testing.assert_array_equal(rise, [[expected]])

    def test_short_ridge_between_probe_rows(self):
        # A short, oblique break above a grass slope. The coarse
        # probe used to average this into the hillside.
        def ridge(lat, lon, zoom, cached_only, decoded):
            x = (lon - self.tile.frame.lon0) * 77000
            y = (lat - self.tile.frame.lat0) * 111320
            return 1200 + .65*x + np.clip(1.75*(x + .5*y), 0., 11.)

        with patch.object(self, 'sample', side_effect=ridge):
            wall = self.build()
        self.assertIsNotNone(wall)
        self.assertGreater(wall['uvs2'][:, 0].max(), .38)
        self.assertLess(len(wall['tris']), 2 * sheerrock.MAX_CELLS)

    def test_narrow_upper_ledge_survives_the_probe(self):
        # About two full-resolution cells on a gentler mountainside.
        # The old coarse probe averaged this away with the shoulder.
        def ledge(lat, lon, zoom, *, cached_only, decoded):
            x = (lon - self.tile.frame.lon0) * 77000
            return 1200 + .63 * x + 1.64 * np.clip(x, 0., 19.)

        with patch.object(self, 'sample', side_effect=ledge):
            wall = self.build()
        self.assertIsNotNone(wall)
        self.assertGreater(wall['uvs2'][:, 0].max(), .46)
        self.assertLess(len(wall['tris']), 2 * sheerrock.MAX_CELLS)

    def test_probe_avoids_neighbour_reads_but_full_grid_crosses_edges(self):
        calls = []
        sample = self.sample

        def record(lat, lon, zoom, **kw):
            calls.append((lat, lon))
            return sample(lat, lon, zoom, **kw)

        with patch.object(self, 'sample', side_effect=record):
            self.build()
        self.assertEqual(len(calls), 2)
        for i, (lat, lon) in enumerate(calls):
            x, y = geotiles.tile_of(lat, lon, 16)
            self.assertEqual(len(np.unique(x)) == len(np.unique(y)) == 1, i == 0)

    def test_decode_reuse_ends_with_the_current_cliff(self):
        original, decodes = self.sample, []

        def record(*args, decoded, **kwargs):
            decodes.append(decoded)
            return original(*args, decoded=decoded, **kwargs)

        with patch.object(self, 'sample', side_effect=record):
            self.build()
            self.build()
        self.assertEqual(len(decodes), 4)
        self.assertIs(decodes[0], decodes[1])
        self.assertIs(decodes[2], decodes[3])
        self.assertIsNot(decodes[1], decodes[2])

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
        # Even the fifth percentile should resolve at least 20 source
        # texels per vertical metre on the 2048 px rock atlas.
        self.assertGreater(np.percentile(dv[dz > 20] * 2048 / dz[dz > 20], 5), 20.)
        self.assertTrue(((ratio > .55) & (ratio < 1.45)).all())

    def test_apron_keeps_surface_scale_in_all_four_directions(self):
        # Follow a 60% grade below a wall. Elevation alone advanced the
        # texture about half a metre per metre of surface at this slope.
        for axis in (0, 1):
            for sign in (-1, 1):
                def ramp(lat, lon, zoom, cached_only, decoded):
                    x = ((lon - self.tile.frame.lon0) * 77000 if axis == 0
                         else (lat - self.tile.frame.lat0) * 111320)
                    return 1000 + sign * (.6 * x + np.clip(30 * x, -100, 100))

                with patch.object(self, 'sample', side_effect=ramp):
                    mesh = self.build()
                a, b, c = mesh['tris'].T
                # Select grid edges running directly up the apron.
                start, end = np.r_[a, b, c], np.r_[b, c, a]
                delta = mesh['positions'][end] - mesh['positions'][start]
                edges = ((np.abs(delta[:, 1-axis]) < .1) & (delta[:, 2] > 4)
                         & (delta[:, 2] < 6) & (mesh['uvs2'][start, 0] > .1))
                dv = mesh['uvs'][end, 1] - mesh['uvs'][start, 1]
                scale = dv[edges] * sheerrock.REPEAT / np.linalg.norm(delta[edges], axis=1)
                self.assertGreater(len(scale), 30)
                self.assertTrue(((scale > .72) & (scale < 1.24)).all(), (axis, sign, scale.min(), scale.max()))

    def test_feather_includes_holes_and_survives_shared_edge(self):
        keep = np.ones((20, 20), bool)
        keep[8, 8] = False
        fade = sheerrock._edge_field(keep)
        self.assertEqual(fade.shape, (13, 13))
        np.testing.assert_equal(fade[4, :10], [4, 3, 2, 1, 0, 0, 1, 2, 3, 4])
        # An adjoining tile with continuous cliff must not introduce an outline.
        np.testing.assert_equal(fade[:, 0], sheerrock.FEATHER)
        self.assertFalse(keep[8, 8])

    def test_foot_keeps_detail_until_slope_levels_out(self):
        # A hollow at the bottom used to lose its height projection even
        # when the slope was still close to vertical. Fade by slope instead.
        up = np.array([.02, .09, .15, .30, .45, .82, .97, 1.])
        weight = sheerrock._coverage(np.array([0, 3, 3, 3, 3, 3, 3, 3]), up)
        self.assertTrue((weight[:3] > .9).all())
        self.assertTrue((np.diff(weight[2:]) < 0).all())
        self.assertGreater(weight[5], .6)
        self.assertLess(weight[6], .02)
        self.assertEqual(weight[-1], 0.)
        self.assertEqual(sheerrock._coverage(0, .55), 0.)

    def test_extra_clearance_is_limited_to_steep_faces(self):
        up = np.array([.01, .05, .2, .62, .85, 1.])
        offsets = sheerrock._offset(up, 10.)
        self.assertLessEqual(offsets.max(), sheerrock.MAX_OFFSET)
        self.assertEqual(sheerrock._offset(.1, 10.), 6.)
        self.assertLessEqual(sheerrock._offset(.2, 10.), 4.9)
        self.assertTrue((offsets[3:] <= 1.75).all())
        self.assertEqual(offsets[-1], 0.)
        self.assertTrue((np.diff(offsets) <= 0.).all())
        self.assertLess(sheerrock._offset(.01, 2.), offsets[0])

    def test_apron_closes_small_dents_but_preserves_open_ground_and_missing_data(self):
        n = 40
        grade = np.full((n, n), 4.)
        grade[13:15, 13:15] = 0.
        grade[22:26, 22:26] = 0.
        grade[24, 14] = np.nan
        mask = sheerrock._apron(grade > 1., grade)
        pad = sheerrock.APRON + 2 * sheerrock.GAP
        expected = (grade > 1.)[pad:-pad, pad:-pad].copy()
        expected[13-pad:15-pad, 13-pad:15-pad] = True
        np.testing.assert_array_equal(mask, expected)
        # The halo must make independently built neighbouring tiles agree.
        for start in (0, 6):
            part = grade[:, start:start+34]
            np.testing.assert_array_equal(sheerrock._apron(part > 1., part), mask[:, start:start+34-2*pad])

    def test_diagonal_fade_needs_a_connected_shoulder(self):
        grade = np.zeros((40, 40))
        grade[14, 14:18] = 4.
        grade[15, 18] = grade[16, 19] = grade[17, 20] = 1.
        grade[18, 21] = 1.  # beyond six steps
        core = np.zeros_like(grade, bool)
        core[14, 14] = True
        pad = sheerrock.APRON + 2 * sheerrock.GAP
        mask = sheerrock._apron(core, grade)
        self.assertTrue(mask[17-pad, 20-pad])
        self.assertFalse(mask[18-pad, 21-pad])
        grade[14, 15] = 0.
        self.assertEqual(sheerrock._apron(core, grade).sum(), 1)

    def test_apron_has_a_bounded_fade_on_connected_slopes(self):
        # A tall strip between two gentle slopes. Gently sloped ground
        # gets six rows on each side of the wall, level ground gets none.
        for grade, width in ((.7, 14), (.45, 2), (0., 2)):
            def wall(lat, lon, zoom, cached_only, decoded):
                x = (lon - self.tile.frame.lon0) * 77000
                return 1000 + grade * x + np.clip(30 * x, -100, 100)

            with patch.object(self, 'sample', side_effect=wall), patch.object(sheerrock, '_mesh') as mesh:
                self.build()
                keep = mesh.call_args.args[4]
                np.testing.assert_array_equal(keep.sum(axis=1), width)

    def test_apron_picks_up_local_colour_without_tinting_the_whole_wall(self):
        n = sheerrock.CELLS + 1
        grid = np.zeros((n, n))
        photo = np.tile([65., 98., 71.], (sheerrock.COLOUR_CELLS + 1, sheerrock.COLOUR_CELLS + 1, 1))
        with patch('cliffcolors._samples', return_value=photo):
            rgb = sheerrock._tint('cached', grid, grid, np.array([0, n-1]), np.array([.05, .8]))
        green = rgb[:, 1].astype(int) - rgb[:, 0]
        self.assertGreater(green[1], green[0])
        np.testing.assert_array_equal(rgb[:, 3], 255)

    def test_blend_and_colour_are_baked(self):
        # A sharp wall ending in a sloping apron, then level ground.
        def shoulder(lat, lon, zoom, cached_only, decoded):
            x = (lon - self.tile.frame.lon0) * 77000
            return 1000 + np.clip(22 * x, -160, 160) + np.clip(2 * x, -70, 70)

        with patch.object(self, 'sample', side_effect=shoulder):
            wall = self.build()
            np.testing.assert_array_equal(wall['colors'], self.build()['colors'])
        uv = wall['uvs2']
        # A grid address fits within the two identical central mask rows.
        self.assertTrue((np.abs(uv[:, 1] - .5) < 1 / 256).all())
        self.assertTrue(((uv[:, 0] >= 0.) & (uv[:, 0] <= .5)).all())
        self.assertEqual(uv[:, 0].min(), 0)
        self.assertEqual(uv[:, 0].max(), .5)
        self.assertTrue(((uv[:, 0] > 0) & (uv[:, 0] < .5)).any())
        self.assertGreater(np.ptp(wall['colors'][:, 0]), 25)
        self.assertTrue((wall['colors'][:, 3] == 255).all())
        self.assertTrue((uv[wall['tris'], 0] > 0.).any(axis=1).all())

    def test_stream_patch_addresses_survive_vertex_reordering(self):
        import cdae
        mesh = self.build()
        raw, (offset, count, cells, band, sides) = sheerrock.stream_shape(mesh)
        self.assertFalse(cdae.is_packed(raw))
        self.assertEqual((cells, band, sides), (24, 6, 12))  # south and north
        uv = np.frombuffer(raw, '<f4', count * 2, offset).reshape(count, 2)
        arrays = cdae.mesh_arrays(cdae.decode(raw)['meshes'][0])
        np.testing.assert_array_equal(uv, arrays['tverts2'])
        j, i = np.divmod((uv[:, 1] - .5) * 1048576, cells + 1)
        self.assertTrue(((i >= 0) & (i <= cells) & (j >= 0) & (j <= cells)).all())
        np.testing.assert_array_equal(i, np.floor(i))
        y = arrays['verts'][:, 1]
        np.testing.assert_array_equal(j == 0, y <= y.min() + .1)
        np.testing.assert_array_equal(j == cells, y >= y.max() - .1)
        # An interior patch has no neighbours to track.
        mesh['uvs2'][:, 1] = .5 - (12 * 25 + 12) / 1048576
        raw, spec = sheerrock.stream_shape(mesh)
        self.assertIsNone(spec)
        self.assertEqual(cdae.is_packed(raw), cdae.PACKED)

    def test_full_rock_tile_stays_within_budget(self):
        def plane(lat, lon, zoom, cached_only, decoded):
            return 1500 + (lon - self.tile.frame.lon0) * 800000
        with patch.object(self, 'sample', side_effect=plane):
            wall = self.build()
        self.assertEqual(len(wall['tris']), 2 * sheerrock.CELLS**2)
        self.assertLessEqual(len(wall['tris']), 1152)

    def test_chart_crosses_tile_boundary(self):
        south = self.build()
        self.tile = geotiles.geobox(self.tile.gx, self.tile.gy - 1)
        north = self.build()
        def edge(wall, limit):
            xyz = wall['positions']
            idx = np.flatnonzero(np.abs(xyz[:, 1] - limit(xyz[:, 1])) < .1)
            attrs = np.column_stack((wall['uvs'], wall['uvs2'][:, 0], wall['colors']))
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
