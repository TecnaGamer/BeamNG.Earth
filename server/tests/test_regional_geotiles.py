"""Regional furniture through the 1.7.2 retained-content, prebuild and native sidewalk paths."""
import os
os.environ.setdefault("BNE_REGIONAL_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "regional"))  # (PR #505's data: the tests' slice)
import json
import pickle
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import blockworker as bw
import cdae
import directionsigns
import geotiles
import poleprofiles
import revisit
import roads
import sidewalks
import townsigns
import threedmr
from test_blockworker import FakeDem, FakeMapData
from test_roads import features


class RegionalGeoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.gx, self.gy = geotiles.tile_of(49.026, 7.816)
        self.tile = geotiles.geobox(self.gx, self.gy)
        xy = np.array([[-350., 0.], [350., 0.]])
        f = features([xy], ['residential'])
        la, lo, _ = self.tile.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.)
        f.lonlat[:] = np.c_[lo, la]
        md = FakeMapData(f, roads.cells_of_tile(self.tile.frame, self.tile, None, 200)[0])
        surface = SimpleNamespace(urban=lambda lat, lon: np.ones(np.shape(lat), dtype=bool),
                                  lots=lambda lat, lon: [])
        state = SimpleNamespace(md=md, dem=FakeDem(), widths=None, surface=surface, airports=None,
                                sea=None, lock=threading.Lock(), bridges={}, grading=False,
                                cache_dir=str(self.root / 'cache'), anchor=lambda *args: (None, None))
        la, lo, _ = self.tile.frame.enu_to_geodetic(0., 0., 0.)
        cla, clo, _ = self.tile.frame.enu_to_geodetic(200., 0., 0.)
        signs = townsigns.SignData({'signs': [{'id': 1, 'lat': float(la), 'lon': float(lo),
                                              'name': 'Village-test', 'kind': 'both',
                                              'centre': [float(clo), float(cla)]}], 'places': []})
        for mocker in (patch.object(bw, '_s', state), patch.object(revisit, 'ON', True),
                       patch.object(bw, '_geo_inputs', {}),
                       patch.object(threedmr, 'region_ids', return_value=[]),
                       patch.object(townsigns, 'bundled_europe', return_value=signs),
                       patch.object(directionsigns, 'bundled', return_value=SimpleNamespace(nearby=lambda box: []))):
            mocker.start()
            self.addCleanup(mocker.stop)
        self.profile = poleprofiles.geographic_profile('europe')

    def content(self, folder, profile):
        folder.mkdir(exist_ok=True)
        return bw._geo_content(self.gx, self.gy, 15, str(folder), '/test', True,
                               False, False, False, 0., None, 'FR', profile)

    def test_compact_skin_inputs_are_bounded_plain_data(self):
        import io
        obj = {"chunks": [b"road" * 10000], "h": "old"}
        raw = pickle.dumps(obj, protocol=4)
        packed = bw._pack_skin_inputs(raw)
        self.assertLess(len(packed), len(raw))
        self.assertEqual(bw._pack_skin_inputs(b"small"), b"small")
        for data in (raw, packed):
            self.assertEqual(bw._read_skin_inputs(io.BytesIO(data)), obj)
        for data in (packed[:-1], packed[:4] + bytes([255]) * 4 + packed[8:],
                     packed[:8] + bytes(4) + packed[12:],
                     bw._pack_skin_inputs(pickle.dumps([b"x" * 20000, os.system]))):
            with self.assertRaises(pickle.UnpicklingError):
                bw._read_skin_inputs(io.BytesIO(data))

    def test_compact_skin_can_be_read_by_another_worker_and_rebuilt(self):
        out = self.root / "compact"
        out.mkdir()
        key = self.tile.key
        target = out / bw.geo_names(key)["inputs"]
        obj = {"chunks": [b"strip" * 8000], "h": "first"}
        packed = bw._pack_skin_inputs(pickle.dumps(obj, protocol=4))
        target.write_bytes(packed)
        with patch.object(bw.staging, "REUSE", False):
            self.assertEqual(bw._skin_inputs(key, out, None), obj)
        target.write_bytes(packed[:-1])
        def rebuild(fresh=False):
            target.write_bytes(pickle.dumps({"h": "second"}))
        self.assertEqual(bw._skin_inputs(key, out, rebuild), {"h": "second"})

    def test_buffered_content_matches_files_and_repeated_build_skips_writes(self):
        # Force two live builds. A revisit hit would bypass the private writer.
        out = self.root / 'live'
        pos = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]])
        mesh = (pos, pos[:, :2].copy(), np.array([[0, 1, 2]]), np.array([0]), ['wall'], None)
        parts = SimpleNamespace(chunks=[], dmesh=None, tmesh=None, rmesh=None, bld=([mesh, mesh], [], mesh),
                                props=None, wires=None, park=None, fuel=None, guardrail_rows=None,
                                garage_sound=[], wells=[], ctx=[], walks_raw=[], fuel_pads=[])
        with patch.object(bw, '_tile_parts', return_value=parts), patch.object(revisit, 'ON', False):
            with patch.object(bw.staging, 'REUSE', False):
                first = self.content(out, self.profile)
            files = {f.name: f.read_bytes() for f in out.iterdir()}
            names = bw.geo_names(self.tile.key)
            self.assertEqual(set(files), {names[k] for k in ('bld', 'bld2', 'bldcol', 'inputs', 'json')})
            with patch.object(bw.staging, 'REUSE', True):
                fresh = self.root / 'fresh'
                self.assertEqual(first, self.content(fresh, self.profile))
                self.assertEqual(files, {f.name: f.read_bytes() for f in fresh.iterdir()})
                with patch.object(bw.staging, 'replace', side_effect=AssertionError('unexpected publication')):
                    self.assertEqual(first, self.content(fresh, self.profile))
                (fresh / names['bld']).write_bytes(b'x' * len(files[names['bld']]))
                self.content(fresh, self.profile)
                self.assertEqual(files, {f.name: f.read_bytes() for f in fresh.iterdir()})

    def test_live_content_keeps_signs_and_palette_across_rebase(self):
        out = self.root / 'live'
        _, n, info, _ = self.content(out, self.profile)
        self.assertGreater(n, 0)
        self.assertIn('signs', info['parts'])
        self.assertFalse(info['parts']['signs']['col'])
        names = bw.geo_names(self.tile.key)
        data = json.loads((out / names['json']).read_text())
        self.assertTrue((out / Path(data['signs']['shape']).name).is_file())
        inputs = pickle.loads((out / names['inputs']).read_bytes())
        self.assertTrue(inputs['walks'])
        self.assertTrue(all(w.get('europe') for w in inputs['walks']))
        sign_bytes = (out / names['signs']).read_bytes()
        for aid, lon in [(1, 7.816), (2, 8.02)]:
            bw._geo_skin(aid, 49.026, lon, 15, self.gx, self.gy, str(out), '/test',
                         True, 0., 1 / 32, lambda: self.fail('content was already built'))
            skin = json.loads((out / bw.geo_names(self.tile.key, aid)['json']).read_text())
            self.assertIn('walkcol', skin)
            shape = cdae.read(out / Path(skin['walk']['shape']).name)
            self.assertTrue({'bne_eu_curb', 'bne_eu_asphalt_walk'} <=
                            {m['name'] for m in shape['materials']})
        self.assertEqual((out / names['signs']).read_bytes(), sign_bytes)

    def test_inputs_not_read_are_built_anew_with_the_content(self):
        """roads_geo with content and skin together, the content restored from the revisit cache with inputs that
        plainpickle does not take: built anew once, and the cached one replaced."""
        name = bw.geo_names(self.tile.key)['inputs']
        real, kept = revisit.store, []

        def store(cache_dir, kind, k, blobs, *args, **kw):
            if kind == 'roadsg':
                kept.append(k)
                blobs = dict(blobs, **{name: pickle.dumps({'h': len})})
            return real(cache_dir, kind, k, blobs, *args, **kw)
        with patch.object(revisit, 'store', store):
            self.content(self.root / 'first', self.profile)
        self.assertEqual(len(kept), 1)
        for folder, anew in (('second', 1), ('third', 0)):
            with self.subTest(folder):
                out = self.root / folder
                out.mkdir()
                bw._geo_inputs.clear()
                before = bw._geo_stats['content_built']
                got = bw.roads_geo(1 if anew else 2, 49.026, 7.816, 15, self.gx, self.gy, 15, str(out), '/test', True, 0.,
                                   True, False, False, 1 / 32, False, 0., None, 'FR', pole_profile=self.profile)
                self.assertIsNotNone(got['skin'], 'the tile has its road skin')
                self.assertEqual(bw._geo_stats['content_built'] - before, anew)
                self.assertIn('signs', got['content'][2]['parts'])
                self.assertTrue(pickle.loads((out / name).read_bytes())['walks'])

    def test_skin_renders_the_actual_material_and_height_from_walk_records(self):
        out = self.root / 'retained'
        out.mkdir()
        paths = [
            {"pts": np.array([[-25., -10., 0.], [25., -10., 0.]]), "w": 1.1, "height": .045,
             "side": -1, "caps": (True, True), "europe": True, "surface": "pavers"},
            {"pts": np.array([[-25., 10., 0.], [25., 10., 0.]]), "w": 1.4, "height": .13,
             "side": 1, "caps": (True, True), "europe": True, "surface": "slabs"},
        ]
        lat, lon = self.tile.frame.lat0, self.tile.frame.lon0
        import pickle
        inputs = {"walks": paths, "chunks": [], "ctx": []}
        path = out / bw.geo_names(self.tile.key)["inputs"]       # (the session file the skin reads, as dev keeps it)
        path.write_bytes(pickle.dumps(inputs))
        bw._geo_inputs[self.tile.key] = (bw._file_sig(str(path)), inputs)
        self.addCleanup(bw._geo_inputs.pop, self.tile.key, None)
        bw._geo_skin(1, lat, lon, 15, self.gx, self.gy, str(out), '/test',
                     True, 0., 1 / 32, lambda: self.fail('already retained'))
        names = bw.geo_names(self.tile.key, 1)
        shape = cdae.read(out / names["walk"])
        mesh = cdae.mesh_arrays(shape["meshes"][0])
        z = {}
        for start, count, flags in mesh["primitives"]:
            mat = shape["materials"][int(flags) & 0x0fffffff]["name"]
            vertices = mesh["verts"][mesh["indices"][start:start + count]]
            z[mat] = float(vertices[:, 2].max())
        self.assertIn("bne_eu_walk_pavers", z)
        self.assertIn("bne_eu_walk_slabs", z)
        self.assertNotIn("bne_eu_asphalt_walk", z)
        self.assertAlmostEqual(z["bne_eu_walk_slabs"] - z["bne_eu_walk_pavers"], .085, delta=.015)

    def test_prebuilt_content_is_reused_and_off_has_separate_cache(self):
        scratch = self.root / 'prebuild'
        key = bw.prebuild_geo(self.gx, self.gy, 15, str(scratch), True, False, False,
                             False, 0., None, 'FR', pole_profile=self.profile)
        self.assertIsNotNone(key)
        self.assertFalse([p.name for p in self.root.iterdir() if p == scratch or p.name.startswith(('.late-', '.roadsg-'))],
                         'prebuilding cleans session artifacts')
        with patch.object(bw, '_tile_parts', side_effect=AssertionError('must hit prebuilt content')):
            _, _, info, _ = self.content(self.root / 'live', self.profile)
        self.assertIn('signs', info['parts'])
        self.assertNotEqual(key, bw._geo_content_key(self.tile.key, 15, True, False, False,
                                                    False, 0., None, 'FR', pole_profile=None))
        _, _, off, _ = self.content(self.root / 'off', None)
        self.assertNotIn('signs', off['parts'])
        inputs = pickle.loads((self.root / 'off' / bw.geo_names(self.tile.key)['inputs']).read_bytes())
        self.assertFalse(any(w.get('europe') for w in inputs['walks']))

    def test_server_prebuild_live_and_map_cache_use_the_same_profile(self):
        from earthd import Server
        out = self.root / 'session'
        out.mkdir()
        with ThreadPoolExecutor(max_workers=1) as pool:
            server = SimpleNamespace(
                anchors={1: SimpleNamespace(lat=49.026, lon=7.816, zooms=[15])},
                mapdata=bw._s.md, road_pool=pool, out_dir=str(out), vfs_dir='/test',
                cache_dir=bw._s.cache_dir, root=str(self.root), regional_poles='europe', sidewalks=True,
                buildings=True, gas_stations=False, near_visual='off',
                geo_rules=lambda gx, gy: (False, False, 0., None, 'FR', 15),
                keep_fuel_pads=lambda pads: None, imagery=None, layout=None, tone=1.,
                road_widths=getattr(bw._s, 'widths', None), sea=getattr(bw._s, 'sea', None), fast_pool=None,
                grading=getattr(bw._s, 'grading', False), surface=getattr(bw._s, 'surface', None),
                airports=getattr(bw._s, 'airports', None), lids=getattr(bw._s, 'lids', None),
                dej_on=True,        # (the German junction signs' setting, on)
                towns_on=False)     # (#505's own town boards: with the town signs on, #597's stand there instead)
            expected = Server.geo_content_key(server, self.gx, self.gy)
            self.assertEqual(Server.prebuild_geo(server, self.gx, self.gy), expected)
            with patch.object(bw, '_tile_parts', side_effect=AssertionError('must reuse prebuild')):
                result = Server.build_roads_geo(server, 1, self.gx, self.gy, skin=False)
            self.assertIn('signs', result['content'][2]['parts'])
            self.assertEqual(Server.world_signature(server)['pole_profile'], self.profile)
            server.regional_poles = 'off'
            self.assertNotEqual(Server.geo_content_key(server, self.gx, self.gy), expected)
            self.assertIsNone(Server.world_signature(server)['pole_profile'])


class NativePaletteTest(unittest.TestCase):
    def test_overlapping_acute_approach_yields_to_the_mapped_walk(self):
        from frontage_geometry import Coverage

        common = {"w": 1.8, "side": 1, "caps": (True, False), "europe": True}
        mapped = dict(common, mapped=True, pts=np.array([[0., 0., 0.], [24., 0., 0.]]))
        inferred = dict(common, pts=np.array([[0., -1.2, 0.], [9., .4, 0.], [24., 5., 0.]]))
        kept = sidewalks.clear_overlaps([inferred, mapped])
        a, b = kept
        self.assertIs(b, mapped)
        self.assertGreater(a["pts"][0, 0], 9.)
        self.assertEqual(a["caps"], (True, False))
        coverage = Coverage((-4., -5., 26., 8.))
        for quad in sidewalks._slab_quads(*sidewalks._slab_edges(b)):
            coverage.reserve(quad)
        self.assertFalse(any(list(coverage.overlaps(q)) for q in sidewalks._slab_quads(*sidewalks._slab_edges(a))))

    def test_concave_corner_top_stays_inside_its_outline(self):
        from polygon import contains_points

        arc = np.array([[0., 0., 0.], [2., 0., 0.], [2., 2., 0.],
                        [4., 2., 0.], [4., 0., 0.], [6., 0., 0.]])
        inward = np.tile([0., 1.], (len(arc), 1))
        outer = np.array([[6., 5., 0.], [3., 2.6, 0.], [0., 5., 0.]])
        outline = np.vstack((arc[:, :2] + sidewalks.CURB_W * inward, outer[:, :2]))
        b = sidewalks.Builder((0., 0., 0.), collision=True)
        b.add_corner(arc, inward, outer, europe=True, surface="slabs")
        for mesh, material in ((b.arrays(), sidewalks.EU_SLAB["slabs"]), (b.col.arrays(), 1)):
            P, T, _, M = mesh
            slab = P[T[M == material], :2]
            self.assertTrue(len(slab))
            self.assertTrue(contains_points(outline, slab.mean(axis=1)).all())

    def test_low_sidewalk_end_descends_in_the_visual_and_collision_mesh(self):
        def ground(x, y):
            return .015 * x + .01 * y

        points = np.array([[0., 3., ground(0., 2.4)], [12., 3., ground(12., 2.4)]])
        walk = {"pts": points, "w": 1.2, "side": 1, "caps": (True, False),
                "height": .045, "europe": True, "surface": "pavers"}
        b = sidewalks.Builder((0., 0., 0.), collision=True, ground=ground)
        b.add_walk(walk, 2.5)
        for P, T, *_ in (b.arrays(), b.col.arrays()):
            self.assertTrue(len(T))
            end = P[np.isclose(P[:, 0], 0.)]
            np.testing.assert_allclose(end[:, 2], ground(end[:, 0], end[:, 1]) - .005)
            flat = P[np.isclose(P[:, 0], 12.)]
            self.assertGreater(float((flat[:, 2] - ground(flat[:, 0], flat[:, 1])).max()), .04)

    def test_mixed_palettes_preserve_native_geometry_and_collision(self):
        plain, mixed = [sidewalks.Builder((0, 0, 0), collision=True) for _ in range(2)]
        for i, eu in enumerate([False, True, False, True]):
            curb = np.array([[0., i * 20., 0.], [60., i * 20., 1.]])
            dirs = np.array([[0., -1.], [0., -1.]])
            slab = sidewalks.BRICK if i == 3 else 1
            for builder, enabled in [(plain, False), (mixed, eu)]:
                builder.add_run(curb, dirs, 2.5, ramps=[(20, 23)], slab=slab, europe=enabled)
        a, b = plain.arrays(), mixed.arrays()
        np.testing.assert_array_equal(a[0], b[0])
        np.testing.assert_array_equal(a[1], b[1])
        self.assertEqual(set(b[3]), {0, 1, 2, 3, 4, 5, 6})
        for aa, bb in zip(plain.col.arrays(), mixed.col.arrays()):
            np.testing.assert_array_equal(aa, bb)
        # The native tactile pads and brick slabs keep their UVs, including shared vertices.
        keep = np.unique(a[1][np.isin(a[3], [2, 3])])
        np.testing.assert_array_equal(a[2][keep], b[2][keep])


if __name__ == '__main__':
    unittest.main()
