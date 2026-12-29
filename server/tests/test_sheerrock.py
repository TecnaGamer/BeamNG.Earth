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
        # Dropping the dominant normal axis bounds the projected area loss.
        p, q, r = mesh['positions'][tris].transpose(1, 0, 2)
        a, b, c = mesh['uvs'][tris].transpose(1, 0, 2) * cutbanks.REPEAT_M
        u, v = b-a, c-a
        area = np.abs(u[:, 0]*v[:, 1] - u[:, 1]*v[:, 0])
        self.assertTrue(np.all(np.linalg.norm(np.cross(q-p, r-p), axis=1) < 1.74*area))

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

    def block(self, folder, idx=None):
        """A finished block's files as a build leaves them: its .ter, no bank mesh."""
        import surface
        self.idx[4, 4] = 255        # (a tunnel's hole)
        info = dict(heightmap='hm_1_0_0_1.png', cx=0, cy=0, maxHeight=256, zBase=-10.)
        info['ter'], info['mats'] = surface.write_ter(folder, 'hm_1_0_0_1.ter', self.q, self.idx)
        return info

    def test_a_finished_block_gets_the_same_banks_from_its_terrain_file(self):
        import cutbanks
        import surface
        import tempfile
        self.idx[:20] = surface.ROCK
        self.idx[40:44] = surface.ASPHALT
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as direct, \
                patch.object(cliffsettings, 'SETTINGS', cliffsettings.CliffSettings(projected=True)):
            info = self.block(tmp)
            want = {k: v for k, v in info.items() if k != 'ter'}
            cutbanks.write(want, direct, self.q, self.idx)
            cutbanks.add(info, tmp)
            self.assertEqual(info['cutBanks'], info['ter'][:-4] + '_banks.cdae', "the name the mod checks")
            self.assertEqual((Path(tmp)/info['cutBanks']).read_bytes(), (Path(direct)/want['cutBanks']).read_bytes())
            with patch.object(cutbanks, 'write', side_effect=AssertionError('made twice')):
                cutbanks.add(info, tmp)

    def test_two_adds_on_one_block_at_once_make_it_once(self):
        import cutbanks
        import tempfile
        import threading
        import time
        made, write = [], cutbanks.write

        def slow(*a):
            made.append(1)
            time.sleep(.2)
            write(*a)
        with tempfile.TemporaryDirectory() as tmp, patch.object(cutbanks, 'write', slow), \
                patch.object(cliffsettings, 'SETTINGS', cliffsettings.CliffSettings(projected=True)):
            info, seen = self.block(tmp), []
            threads = [threading.Thread(target=lambda: (cutbanks.add(info, tmp), seen.append(info.get('cutBanks'))))
                       for _ in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(made, [1])
        self.assertEqual(seen, ['hm_1_0_0_1_banks.cdae']*3, "each returns with the block's rock there")

    def test_a_block_without_banks_is_looked_at_once(self):
        import cutbanks
        import tempfile
        self.q[:] = 33000
        with tempfile.TemporaryDirectory() as tmp:
            info = self.block(tmp)
            cutbanks.add(info, tmp)
            self.assertNotIn('cutBanks', info, "below High: nothing read, nothing noted")
            with patch.object(cliffsettings, 'SETTINGS', cliffsettings.CliffSettings(projected=True)):
                first = dict(info, provisional=True)
                cutbanks.add(first, tmp)
                self.assertNotIn('cutBanks', first, "a first block without its roads: never")
                cutbanks.add(info, tmp)
                self.assertIsNone(info['cutBanks'])
                Path(tmp, info['ter']).unlink()
                cutbanks.add(info, tmp)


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

    def lifts(self, ground):
        """The wall on this ground (metres east and north of the first tile), with each vertex's grid address, opacity,
        lift and the lift its slope alone asks for."""
        lon0, lat0 = self.origin
        chart, offset, got = sheerrock.chart, sheerrock._offset, {}

        def sample(lat, lon, zoom, *, cached_only=False, decoded=None):
            return ground((lon - lon0) * 77000, (lat - lat0) * 111320)

        def full(*args):
            got['full'] = offset(*args)
            return got['full']

        def charted(*args):
            out = chart(*args)
            got.update(vtx=out[0], lift=args[-1])
            return out

        with (patch.object(self, 'sample', side_effect=sample), patch.object(sheerrock, '_offset', side_effect=full),
              patch.object(sheerrock, 'chart', side_effect=charted)):
            wall = self.build()
        uv, vtx = wall['uvs2'], got['vtx']
        return (wall, np.rint((.5 - uv[:, 1]) * 1048576).astype(int), 2 * uv[:, 0], got['lift'][vtx],
                got['full'][vtx])

    def test_the_skin_comes_down_to_the_ground_as_it_fades(self):
        # A rounded crest: held up at full height, the clear edge of the skin stood over it before the sky.
        self.origin = self.tile.frame.lon0, self.tile.frame.lat0

        def crest(x, y):
            return 1200 - 1.6 * np.sqrt((x + .4 * y)**2 + 225) + 5 * np.sin(y / 21)

        def steep(x, y):
            return 1000 + np.clip(8 * (x + 20 * np.sin(y / 35)), -160, 160)

        for ground in (crest, steep):
            wall, _, alpha, lift, full = self.lifts(ground)
            clear, solid = alpha == 0, alpha == 1
            self.assertGreater(np.count_nonzero(clear), 10)
            np.testing.assert_array_equal(lift[clear], 0.)
            x, y, z = wall['positions'][clear].T
            lat, lon, _ = self.tile.frame.enu_to_geodetic(x + self.tile.box[0], y + self.tile.box[1], z)
            on = ground((lon - self.origin[0]) * 77000, (lat - self.origin[1]) * 111320)
            np.testing.assert_allclose(z, on, atol=.01)
            height = np.linalg.norm(lift, axis=1)
            np.testing.assert_allclose(height, full * alpha, atol=1e-9)
            if ground is steep:
                self.assertGreater(full[clear].max(), 1.)
                self.assertGreater(np.count_nonzero(solid), 10)
                np.testing.assert_allclose(height[solid], full[solid], atol=1e-9)

    def test_neighbours_lift_their_shared_edge_alike(self):
        self.origin = self.tile.frame.lon0, self.tile.frame.lat0
        first, n = self.tile, sheerrock.CELLS

        def ground(x, y):
            return 1200 - 1.6 * np.sqrt((x + .4 * y)**2 + 225) - .9 * np.abs(y - 90) + 5 * np.sin(y / 21)

        def edge(tile, side):
            self.tile = tile
            _, at, alpha, lift, _ = self.lifts(ground)
            j, i = np.divmod(at, n + 1)
            on, along = side(j, i)
            return {k: (*v, a) for k, v, a in zip(along[on], lift[on], alpha[on])}

        for step, mine, theirs in (((1, 0), lambda j, i: (i == n, j), lambda j, i: (i == 0, j)),
                                   ((0, -1), lambda j, i: (j == n, i), lambda j, i: (j == 0, i))):
            a = edge(first, mine)
            b = edge(geotiles.geobox(first.gx + step[0], first.gy + step[1]), theirs)
            both = sorted(a.keys() & b.keys())
            self.assertGreater(len(both), 8, step)
            ours, others = (np.array([e[k] for k in both]) for e in (a, b))
            self.assertTrue(((ours[:, 3] > 0) & (ours[:, 3] < 1)).any(), step)
            # North and south neighbours space their rows a hair apart (Mercator), so not to the last bit.
            np.testing.assert_allclose(ours, others, atol=1e-3)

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

    def test_heights_as_the_source_sent_them_are_read_again_as_the_terrain_has_them(self):
        """The cached-only lookup fell back on a raw tile: the terrain's own heights stand in, no fault, no raw rock."""
        own, reads = self.sample, []

        def sample(lat, lon, zoom, *, cached_only=False, decoded=None):
            reads.append(cached_only)
            h = own(lat, lon, zoom, cached_only=True, decoded=decoded)
            if cached_only:
                decoded.raw = True
                return h - 30.
            return h

        want = self.build()
        with patch.object(self, 'sample', side_effect=sample), patch('revisit.fault') as fault:
            got = self.build()
        self.assertEqual(reads, [True, False, True, False])
        fault.assert_not_called()
        np.testing.assert_array_equal(got['positions'], want['positions'])

    def test_flat_ground_asks_for_no_elevation(self):
        """Raw heights far from a wall end the probe. Raw heights near one (a lidar hole's edge too) are not the
        answer: the terrain's own are."""
        own, reads = self.sample, []

        def sample(lat, lon, zoom, *, cached_only=False, decoded=None):
            reads.append(cached_only)
            self.grade = raw if cached_only else terrain
            if cached_only:
                decoded.raw = True
            return own(lat, lon, zoom, cached_only=True, decoded=decoded)

        for raw, terrain, want in ((.5, 25, [True]), (25, .5, [True, False]), (1.5, 25, [True, False, True, False])):
            with self.subTest(raw=raw, terrain=terrain), patch.object(self, 'sample', side_effect=sample):
                reads.clear()
                wall = self.build()
                self.assertEqual(reads, want)
                self.assertEqual(wall is not None, len(want) == 4)

    def photo_wall(self, cache, chain='bngs2,bngs2fine,eox2016'):
        """(the wall, its revisit Build, its waiting list) with this photo cache and these sources; self.until: the
        times it is kept until."""
        import os
        import cliffcolors
        import revisit
        waiting, self.until = [], []
        with patch.dict(os.environ, {cliffcolors.PHOTO_CHAIN_ENV: chain}), revisit.scope() as b:
            wall = sheerrock.build(self.tile, self, 15, self, [], None, cache, waiting, self.until)
        self.assertIsNotNone(wall)
        return wall, b, waiting

    def photos(self, cache, store, missing=False, zooms=range(14, 7, -1), colour=(150, 100, 60)):
        """The photo tiles over the wall's tile in the store's folder (z14 to z8), or their remembered misses."""
        import imagery
        import missindex
        from PIL import Image
        _, _, south, west, north, east = geotiles.info(self.tile.gx, self.tile.gy, self.tile.z)
        for z in zooms:
            x0, y0 = imagery.mercator_px(float(north), float(west), z)
            x1, y1 = imagery.mercator_px(float(south), float(east), z)
            for x in range(int(x0 // 256), int(x1 // 256) + 1):
                for y in range(int(y0 // 256), int(y1 // 256) + 1):
                    folder = Path(cache, 'imagery', store, str(z), str(x))
                    folder.mkdir(parents=True, exist_ok=True)
                    if missing:
                        missindex.record(str(folder / f'{y}.404'))
                    else:
                        Image.new('RGB', (8, 8), colour).save(folder / f'{y}.jpg')

    def test_a_wall_built_before_its_photo_is_not_kept(self):
        import tempfile
        with tempfile.TemporaryDirectory() as cache:
            grey, b, waiting = self.photo_wall(cache)
            self.assertFalse(b.kept_until()[0], "its photo is still to come")
            self.assertEqual((b.n, len(waiting)), (1, 1), "the wall's photo is all it lacks")
            self.photos(cache, 'bngs2')     # (the default ground's photos: Sentinel-2)
            wall, b, waiting = self.photo_wall(cache)
            self.assertEqual((b.kept_until(), waiting), ((True, None), []))
            self.assertGreater(np.ptp(wall['colors'][:, :3].mean(axis=0)), 5, "the local colour")
            self.assertLess(np.ptp(grey['colors'][:, :3].mean(axis=0)), 1)
            np.testing.assert_array_equal(wall['positions'], grey['positions'])

    def test_the_edge_of_a_regional_photo_waits_for_the_worldwide_one(self):
        """New Zealand's aerial photos (nzortho) come first in the chain and are black past a flight's edge: such a tile
        on disk is no photo of the wall. The worldwide photo fills it, and is waited for."""
        import tempfile
        import imagery
        from PIL import Image
        chain = 'nzortho,eox2016'
        _, _, south, west, north, east = geotiles.info(self.tile.gx, self.tile.gy, self.tile.z)

        def regional(cache, colour):
            x0, y0 = imagery.mercator_px(float(north), float(west), 17)
            x1, y1 = imagery.mercator_px(float(south), float(east), 17)
            for x in range(int(x0 // 256), int(x1 // 256) + 1):
                for y in range(int(y0 // 256), int(y1 // 256) + 1):
                    folder = Path(cache, 'imagery', 'nzortho', '17', str(x))
                    folder.mkdir(parents=True, exist_ok=True)
                    Image.new('RGB', (8, 8), colour).save(folder / f'{y}.jpg')

        everywhere = imagery.dc_replace(imagery.SOURCES['nzortho'], bounds=(-90.0, -180.0, 90.0, 180.0))
        with patch.dict(imagery.SOURCES, nzortho=everywhere):
            with tempfile.TemporaryDirectory() as cache:
                regional(cache, (0, 0, 0))
                _, b, waiting = self.photo_wall(cache, chain)
                self.assertFalse(b.kept_until()[0])
                self.assertEqual(len(waiting), 1)
                self.photos(cache, 'eox2016')
                wall, b, waiting = self.photo_wall(cache, chain)
                self.assertEqual((b.kept_until(), waiting), ((True, None), []))
                self.assertGreater(np.ptp(wall['colors'][:, :3].mean(axis=0)), 5, "the worldwide photo's colour")
            with tempfile.TemporaryDirectory() as cache:
                regional(cache, (150, 100, 60))     # (a flight over the whole wall: nothing to wait for)
                _, b, waiting = self.photo_wall(cache, chain)
                self.assertEqual((b.kept_until(), waiting), ((True, None), []))

    def test_only_the_photo_the_near_ground_shows_ends_the_wait(self):
        """A coarser zoom or a later source colours the wall meanwhile. Kept is one answer, whatever else came first."""
        import tempfile
        import imagery
        finest = imagery.SOURCES['bngs2fine'].max_zoom
        blue = (60, 100, 150)
        with tempfile.TemporaryDirectory() as cache:
            self.photos(cache, 'bngs2', zooms=[finest])
            want, b, waiting = self.photo_wall(cache)
            self.assertEqual((b.kept_until(), waiting), ((True, None), []))
        for early in (dict(store='bngs2', zooms=[finest - 1]), dict(store='eox2016')):
            with self.subTest(early=early), tempfile.TemporaryDirectory() as cache:
                self.photos(cache, colour=blue, **early)
                wall, b, waiting = self.photo_wall(cache)
                self.assertFalse(b.kept_until()[0], "its own photo is still to come")
                self.assertEqual(len(waiting), 1)
                self.assertGreater(np.ptp(wall['colors'][:, :3].mean(axis=0)), 5, "coloured meanwhile")
                self.photos(cache, 'bngs2', zooms=[finest])
                wall, b, waiting = self.photo_wall(cache)
                self.assertEqual((b.kept_until(), waiting), ((True, None), []))
                np.testing.assert_array_equal(wall['colors'], want['colors'])
        with tempfile.TemporaryDirectory() as cache:    # (the first has none there: the second's is the answer)
            self.photos(cache, 'bngs2', missing=True)
            self.photos(cache, 'eox2016')
            _, b, waiting = self.photo_wall(cache)
            self.assertEqual((b.kept_until(), waiting), ((True, None), []))

    def test_a_source_that_does_not_draw_the_near_ground_is_not_waited_for(self):
        """Without the generated ground, in the US: USGS stands before Sentinel-2's enlarged tiles (bngs2fine), and
        bngs2 before it draws only the far rings: its finest tile may never come."""
        import tempfile
        chain = 'bngs2,usgs,bngs2fine,eox2016'
        with tempfile.TemporaryDirectory() as cache:
            self.photos(cache, 'bngs2', zooms=[10], colour=(60, 100, 150))
            _, b, waiting = self.photo_wall(cache, chain)
            self.assertEqual(len(waiting), 1)
            self.photos(cache, 'usgs', zooms=[16])
            wall, b, waiting = self.photo_wall(cache, chain)
            self.assertEqual((b.kept_until(), waiting), ((True, None), []))
            mean = wall['colors'][:, :3].mean(axis=0)
            self.assertGreater(mean[0], mean[2], "USGS's colour, not the coarse tile's")

    def test_lone_dark_and_bright_pixels_are_the_photos_own(self):
        """A regional photo has black shadows and white rock: only a whole area of it is past the flight's edge."""
        import tempfile
        import cliffcolors
        import imagery
        from PIL import Image
        photo = np.full((64, 64, 3), (150, 100, 60), np.uint8)
        photo[20, 20] = 0
        photo[40, 40] = 255
        gone = photo.copy()
        gone[:32] = 0
        lit = photo.copy()
        lit[:32] = 255
        south, west, north, east = (float(v) for v in geotiles.info(self.tile.gx, self.tile.gy, self.tile.z)[2:])
        x, y = np.floor(np.array(imagery.mercator_px((south + north) / 2, (west + east) / 2, 17)) / 256)
        # (the texel centres of rows 20, 40 and 10 at columns 20, 40 and 10, as latitudes and longitudes)
        at = np.array([20.5, 40.5, 10.5]) / 64
        size = 2. ** 17
        lon = ((x + at) / size * 360. - 180.)[None]
        lat = np.degrees(np.arctan(np.sinh(np.pi * (1. - 2. * (y + at) / size))))[None]
        for nodata, image, want in (("black", photo, [1, 1, 1]), ("black", gone, [0, 1, 0]), ("black", lit, [1, 1, 1]),
                                    ("white", photo, [1, 1, 1]), ("white", lit, [0, 1, 0])):
            src = imagery.dc_replace(imagery.SOURCES['nzortho'], bounds=(-90.0, -180.0, 90.0, 180.0), nodata=nodata)
            with self.subTest(nodata=nodata, want=want), patch.dict(imagery.SOURCES, nzortho=src), \
                    tempfile.TemporaryDirectory() as cache:
                folder = Path(cache, 'imagery', 'nzortho', '17', str(int(x)))
                folder.mkdir(parents=True)
                Image.fromarray(image).save(folder / f'{int(y)}.png')
                (folder / f'{int(y)}.png').rename(folder / f'{int(y)}.jpg')     # (exact pixels: read by content)
                seen = np.zeros((1, 3), bool)
                rgb = cliffcolors._samples(cache, lat, lon, ('nzortho', 'eox2016'), seen)
                np.testing.assert_array_equal(seen, np.array([want], bool))
                self.assertFalse(rgb[0, :2].any(), "no colour from a black or a white pixel")
                self.assertEqual(cliffcolors.photo_expected(cache, lat, lon, seen, ('nzortho', 'eox2016')),
                                 not all(want), "past the edge the worldwide photo is waited for")

    def test_a_place_without_any_photo_is_kept_for_a_day(self):
        import tempfile
        import time
        with tempfile.TemporaryDirectory() as cache:
            self.photos(cache, 'bngs2', missing=True)
            _, b, waiting = self.photo_wall(cache)
            self.assertEqual(len(waiting), 1, "the other worldwide source was not asked yet")
            self.photos(cache, 'eox2016', missing=True)
            _, b, waiting = self.photo_wall(cache)
            self.assertEqual((b.kept_until(), waiting), ((True, None), []), "no open build is told: the road skin's")
            self.assertEqual(len(self.until), 1)
            self.assertAlmostEqual(self.until[0], time.time() + sheerrock.NO_PHOTO_KEEP_S, delta=60)

    def test_imagery_off_expects_no_photo(self):
        import tempfile
        with tempfile.TemporaryDirectory() as cache:
            _, b, waiting = self.photo_wall(cache, chain='')
            self.assertEqual((b.kept_until(), waiting), ((True, None), []))

    def test_the_photo_sources_are_in_the_content_key(self):
        import os
        import cliffcolors
        wall, keys = cliffsettings.CliffSettings(projected=True), set()
        for chain in ('', 'bngs2,bngs2fine,eox2016', 'usgs,eox2016'):
            with patch.dict(os.environ, {cliffcolors.PHOTO_CHAIN_ENV: chain}):
                keys.add(wall.content_parts)
        self.assertEqual(len(keys), 3)
        self.assertEqual(cliffsettings.CliffSettings().content_parts, ())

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
