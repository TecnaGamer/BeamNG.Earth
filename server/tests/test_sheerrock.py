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
        # Since the see-through rim: whole on every slope that lifts the skin over GROUNDED, at the border too
        # (the old rule faded from 36 degrees and by the distance to the border, with the skin held up).
        up = np.array([.02, .09, .15, .30, .45, .82, .96, .975, .98, .985, 1.])
        weight = sheerrock._coverage(np.array([0, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3]), up)
        np.testing.assert_array_equal(weight[:7], 1.)
        self.assertTrue((np.diff(weight[6:10]) < 0).all())
        np.testing.assert_array_equal(weight[-2:], 0.)
        self.assertEqual(sheerrock._coverage(0, .55), 1.)
        # Where it is see-through, the clearance of its slope is within GROUNDED.
        up = np.linspace(.9, 1., 201)
        faded = sheerrock._coverage(3, up) < 1.
        self.assertLessEqual(sheerrock._offset(up, 10.)[faded].max(), sheerrock.GROUNDED)

    def test_border_dives_opaque_on_a_crest_and_fades_at_a_foot(self):
        steps = np.array([2, 0, 0, 0, 0, 2, 0, 1, 0, 1])
        up = np.array([.6, .9, .9, .9, .05, .98, .5, .6, .9, .6])
        full = sheerrock._offset(up, 10.)
        sag = np.array([0., 3., 0., 3., 0., 0., 40., 0., 0., 0.])
        foot = np.array([1., 0., 0., 1., 1., 0., 0., 1., .5, 0.])
        weight, lift = sheerrock._skin(steps, up, up, full, sag, foot)
        # Face: opaque at its full clearance, beside a crest to its last vertex.
        np.testing.assert_array_equal(weight[[0, 9]], 1.)
        np.testing.assert_array_equal(lift[[0, 9]], full[[0, 9]])
        # Border on a crest and on an even slope: opaque, below the terrain, deeper where the ground bends.
        np.testing.assert_array_equal(weight[1:3], 1.)
        np.testing.assert_allclose(lift[1:3], [-sheerrock.DIVE - .375, -sheerrock.DIVE])
        # At a foot it is clear, on the ground, and the skin comes down towards it still opaque.
        self.assertEqual((weight[3], lift[3]), (0., 0.))
        self.assertEqual(weight[7], 1.)
        np.testing.assert_allclose(lift[7], sheerrock.FOOT_LIFT * full[7])
        # Half way between the kinds: the mean of both.
        np.testing.assert_allclose((weight[8], lift[8]), (.5, -.5 * sheerrock.DIVE))
        # A wall one cell wide has border vertices alone: it keeps its clearance.
        self.assertEqual((weight[4], lift[4]), (1., full[4]))
        # See-through on the face: within GROUNDED of the terrain.
        self.assertTrue(0. < weight[5] < 1.)
        self.assertLessEqual(lift[5], sheerrock.GROUNDED * up[5])
        # The dive for a bend is bounded.
        self.assertEqual(lift[6], -sheerrock.DIVE - sheerrock.DIVE_SAG)

    def test_a_foot_in_stairs_has_no_teeth(self):
        # A bank that crosses the grid askew: its border runs in stairs. Opaque and diving at the foot, as on the
        # crest, every stair was a pointed tooth of rock with bare ground beside it.
        self.origin = self.tile.frame.lon0, self.tile.frame.lat0

        def bank(x, y):
            return 1000 + np.clip(1.6 * (x + .4 * y), -45, 45)

        wall, at, alpha, lift, full = self.lifts(bank)
        height = (lift * wall['normals']).sum(axis=1)
        ends = np.bincount(np.sort(wall['tris'], axis=None), minlength=len(at)) > 0
        x, y, z = (wall['positions'] - lift).T
        border = ends & (height <= 0)
        # The skin's lower and upper border, away from the tile's edge.
        foot, crest = border & (z < 975), border & (z > 1025)
        self.assertGreater(len(set(at[foot])), 12)
        self.assertGreater(len(set(at[crest])), 12)
        np.testing.assert_allclose(alpha[foot], 0., atol=1e-6)
        np.testing.assert_allclose(height[foot], 0., atol=1e-6)
        np.testing.assert_allclose(alpha[crest], 1., atol=1e-6)
        self.assertLessEqual(height[crest].max(), -sheerrock.DIVE)

    def test_the_kind_of_border_is_the_terrains(self):
        # Rock on the cells east of a line askew to the grid. Ground level west of it: a foot. Falling on west: rock
        # cut out above a foot (a road), its border fades too. Level or falling to the east: a crest. Along the
        # slope: a side.
        j, i = np.mgrid[:33, :33]
        far = 10. * (i + .4 * j - 21.)
        rock = far[1:31, 1:31] > -5.
        near = sheerrock._edge_field(np.pad(rock, 1, mode='edge')) == 0
        near &= rock[3:28, 3:28]
        self.assertGreater(np.count_nonzero(near), 10)
        for ground, kind in ((1.2 * np.maximum(far, 0.), 1.), (1.2 * far, 1.),
                             (-1.2 * np.maximum(far, 0.), 0.), (12. * (j - .4 * i), 0.)):
            got = sheerrock._foot(rock, ground, np.full(29, 10.))
            self.assertTrue(((got >= 0.) & (got <= 1.)).all())
            np.testing.assert_allclose(got[near], kind, atol=.35)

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

    def test_nothing_see_through_stands_off_the_ground(self):
        # Replaces test_the_skin_comes_down_to_the_ground_as_it_fades (lift = full * opacity): that rule left a
        # see-through strip up to 6 m over a crest. Now the face is opaque at its full height, what fades lies
        # within GROUNDED of the terrain, and the border goes below it.
        self.origin = self.tile.frame.lon0, self.tile.frame.lat0

        def crest(x, y):
            return 1200 - 1.6 * np.sqrt((x + .4 * y)**2 + 225) + 5 * np.sin(y / 21)

        def steep(x, y):
            return 1000 + np.clip(8 * (x + 20 * np.sin(y / 35)), -160, 160)

        def waves(x, y):
            return 1000 + 80 * np.tanh((x + .4 * y - 60) / 25) + 80 * np.tanh((y + .4 * x - 60) / 25)

        for ground in (crest, steep, waves):
            wall, _, alpha, lift, full = self.lifts(ground)
            height = (lift * wall['normals']).sum(axis=1)
            np.testing.assert_allclose(np.abs(height), np.linalg.norm(lift, axis=1), atol=1e-9)
            faded = alpha < .96
            if ground is not crest:     # that one is a ridge from side to side: opaque all over
                self.assertGreater(np.count_nonzero(faded), 2)
            self.assertLessEqual(height[faded].max(initial=0.), sheerrock.GROUNDED)
            self.assertEqual(self.glass(wall, alpha, ground), 0)
            face = (height > 0) & (alpha == 1)
            self.assertGreater(np.count_nonzero(face), 100)
            # At its full clearance, but for the last cell before a foot.
            share = height[face] / full[face]
            self.assertGreaterEqual(share.min(), sheerrock.FOOT_LIFT - 1e-9)
            self.assertLessEqual(share.max(), 1. + 1e-9)
            self.assertGreater(np.count_nonzero(share > 1. - 1e-9), .6 * len(share))
            self.assertGreater(full[face].max(), 1.7)
            if ground is crest:
                continue        # steep all over: no border in the tile
            border = height < 0
            self.assertGreater(np.count_nonzero(border), 5)
            self.assertGreater(np.count_nonzero(border & (alpha == 1)), 3)
            x, y, z = wall['positions'][border].T
            lat, lon, _ = self.tile.frame.enu_to_geodetic(x + self.tile.box[0], y + self.tile.box[1], z)
            on = ground((lon - self.origin[0]) * 77000, (lat - self.origin[1]) * 111320)
            self.assertLess((z - on)[alpha[border] > .5].max(), -.1)
            # Every triangle shows some of itself over the ground.
            self.assertTrue(((height > 0) & (alpha > 0))[wall['tris']].any(axis=1).all())

    def glass(self, wall, alpha, ground):
        """How many points along the skin's edges are see-through, off the ground and before the sky: a level look at
        them, up to 50 degrees off the way they face, meets no ground before or behind them. Between two vertices,
        too: a clear one on the ground beside an opaque one at full height leaves a notch that no vertex shows."""
        a, b = wall['tris'].ravel(), np.roll(wall['tris'], -1, axis=1).ravel()
        share = np.arange(8)[:, None] / 8.
        clear = (1. - share) * alpha[a] + share * alpha[b]
        share, some = share[..., None], (clear > .04) & (clear < .9)
        (x, y, z), normal = (((1. - share) * v[a] + share * v[b])[some].T for v in (wall['positions'], wall['normals']))
        lat, lon, z = self.tile.frame.enu_to_geodetic(x + self.tile.box[0], y + self.tile.box[1], z)
        x, y = (lon - self.origin[0]) * 77000, (lat - self.origin[1]) * 111320
        seen = np.zeros(len(z), bool)
        for turn in np.arctan2(normal[1], normal[0]) + np.radians([-50, -25, 0, 25, 50])[:, None]:
            free = z - ground(x, y) > .3
            for far in (2., 5., 10., 20., 40., 80.):
                for way in (-far, far):
                    free &= ground(x + way * np.cos(turn), y + way * np.sin(turn)) < z
            seen |= free
        return np.count_nonzero(seen)

    def test_a_sharp_ridge_has_no_see_through_notch(self):
        # The slopes either side of a crest cancel out in the central difference: a crest vertex read as a level
        # shelf, clear and on the ground beside opaque ones up to 4.9 m over it.
        self.origin = self.tile.frame.lon0, self.tile.frame.lat0
        cell = (self.tile.box[2] - self.tile.box[0]) / sheerrock.CELLS

        def askew(x, y):
            return 1300 - 2 * np.abs(x + .5 * y) + 4 * np.sin(y / 21)

        def saddle(x, y):
            return 1300 - 1.8 * np.abs(x) + 30 * np.cos(y / 25)

        def level(x, y):        # a crest level for a cell on both sides
            return 1300 - 2 * np.maximum(np.abs(x) - cell, 0)

        for ground in (askew, saddle, level):
            with self.subTest(ground.__name__):
                wall, _, alpha, _, _ = self.lifts(ground)
                self.assertEqual(self.glass(wall, alpha, ground), 0)
                self.assertGreater(alpha.min(), .9)

    def test_a_level_shelf_in_a_face_stays_clear(self):
        self.origin = self.tile.frame.lon0, self.tile.frame.lat0
        cell = (self.tile.box[2] - self.tile.box[0]) / sheerrock.CELLS

        def shelf(x, y):        # level for a cell on both sides of its middle, the face goes on above and below
            return 1300 + 2 * np.sign(x) * np.maximum(np.abs(x) - cell, 0)

        wall, at, alpha, lift, _ = self.lifts(shelf)
        middle = at % (sheerrock.CELLS + 1) == sheerrock.CELLS // 2
        self.assertGreater(np.count_nonzero(middle), sheerrock.CELLS)
        self.assertLess(alpha[middle].max(), .1)
        self.assertLess(np.abs(lift[middle]).max(), sheerrock.GROUNDED)

    def test_neighbours_lift_their_shared_edge_alike(self):
        self.origin = self.tile.frame.lon0, self.tile.frame.lat0
        first, n = self.tile, sheerrock.CELLS

        # Two rounded banks, one across each edge: the skin's border (dived on the crests, fading at the feet)
        # crosses them. (The old ground was steep all over: its skin has no border, and the fade it checked on
        # the edge came from the cap on gentler slopes, which is gone.)
        def corner(x, y):
            return 1000 + 80 * np.tanh((x + .4 * y - 60) / 25) + 80 * np.tanh((y + .4 * x - 60) / 25)

        # One bank alone, whose foot crosses the edge as well.
        def east(x, y):
            return 1000 + 80 * np.tanh((y + .4 * x - 60) / 25)

        def north(x, y):
            return east(y, x)

        # And a sharp ridge across it, level for a cell on both sides of its crest.
        cell = (first.box[2] - first.box[0]) / n

        def ridge(x, y):
            return 1300 - 2 * np.maximum(np.abs(y) - cell, 0) + 6 * np.sin(x / 40)

        def edge(tile, side, ground):
            self.tile = tile
            _, at, alpha, lift, _ = self.lifts(ground)
            j, i = np.divmod(at, n + 1)
            on, along = side(j, i)
            return {k: (*v, a) for k, v, a in zip(along[on], lift[on], alpha[on])}

        sides = (((1, 0), lambda j, i: (i == n, j), lambda j, i: (i == 0, j)),
                 ((0, -1), lambda j, i: (j == n, i), lambda j, i: (j == 0, i)))
        for (step, mine, theirs), ground, foot in ((sides[0], corner, False), (sides[1], corner, False),
                                                   (sides[0], east, True), (sides[1], north, True),
                                                   (sides[0], ridge, False)):
            a = edge(first, mine, ground)
            b = edge(geotiles.geobox(first.gx + step[0], first.gy + step[1]), theirs, ground)
            both = sorted(a.keys() & b.keys())
            self.assertGreater(len(both), 8, step)
            ours, others = (np.array([e[k] for k in both]) for e in (a, b))
            if ground is ridge:
                self.assertGreater(ours[:, 3].min(), .99)                           # its crest is opaque on both
            else:
                self.assertTrue(((ours[:, 2] < 0) & (ours[:, 3] == 1)).any(), step)     # a dived, opaque border vertex
            self.assertTrue((ours[:, 2] > 1).any(), step)                           # the face
            if foot:
                self.assertTrue((ours[:, 3] < .05).any(), step)                     # and a clear one at the foot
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

    def test_blend_and_colour_are_baked(self):
        # A sharp wall ending in an apron that eases out to level ground. (It ended in a sharp bend before the
        # skin's border became opaque: there a border vertex stands on a slope, and nothing of the skin fades.)
        def shoulder(lat, lon, zoom, cached_only, decoded):
            x = (lon - self.tile.frame.lon0) * 77000
            return 1000 + np.clip(22 * x, -160, 160) + 70 * np.tanh(x / 35)

        with patch.object(self, 'sample', side_effect=shoulder):
            wall = self.build()
            np.testing.assert_array_equal(wall['colors'], self.build()['colors'])
        uv = wall['uvs2']
        # A grid address fits within the two identical central mask rows.
        self.assertTrue((np.abs(uv[:, 1] - .5) < 1 / 256).all())
        self.assertTrue(((uv[:, 0] >= 0.) & (uv[:, 0] <= .5)).all())
        # The fade at the foot lies between its clear border and the opaque face, across the last cells.
        self.assertEqual(uv[:, 0].min(), 0)
        self.assertEqual(uv[:, 0].max(), .5)
        corners = uv[:, 0][wall['tris']]
        self.assertTrue(((corners.min(axis=1) == 0) & (corners.max(axis=1) == .5)).any())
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
        """The photo tiles over the wall's tile and the ground its colour reads around it, in the store's folder (z14 to
        z8), or their remembered misses."""
        import imagery
        import missindex
        from PIL import Image
        _, _, south, west, north, east = geotiles.info(self.tile.gx, self.tile.gy, self.tile.z)
        south, west, north, east = south - .016, west - .016, north + .016, east + .016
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

    def test_a_wall_takes_its_colour_from_sentinel_2_behind_aerial_photos_too(self):
        import tempfile
        with tempfile.TemporaryDirectory() as cache:
            self.photos(cache, 'bngs2')
            want, _, _ = self.photo_wall(cache)
            self.photos(cache, 'usgs', colour=(60, 100, 150))
            wall, b, waiting = self.photo_wall(cache, 'naipusda,bngs2,usgs,bngs2fine,eox2016')
            self.assertEqual((b.kept_until(), waiting), ((True, None), []))
            np.testing.assert_array_equal(wall['colors'], want['colors'])
        with tempfile.TemporaryDirectory() as cache:    # (without the project's packs: EOX's mosaic)
            self.photos(cache, 'eox2016')
            wall, b, waiting = self.photo_wall(cache, 'usgs,eox2016')
            self.assertEqual((b.kept_until(), waiting), ((True, None), []))
            np.testing.assert_array_equal(wall['colors'], want['colors'])

    def test_a_place_without_any_photo_is_kept_for_a_day(self):
        import tempfile
        import time
        with tempfile.TemporaryDirectory() as cache:
            self.photos(cache, 'bngs2', missing=True)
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
