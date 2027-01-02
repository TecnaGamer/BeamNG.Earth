"""Recent game output reuse and sidewalk fitting across geotile visits."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blockcache
import blockworker
import heightmap
import roads
import staging
import surface
import terrainlinks


class TerrainLinksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = str(self.root / "cache")
        self.path = self.root / "BeamNG.drive/current/temp/beamngEarth/s1"
        self.path.mkdir(parents=True)
        for ctx in (patch.object(terrainlinks, "_root", None), patch.object(staging, "ADAPTIVE", True),
                    patch.object(staging, "REUSE", True), patch.dict(os.environ, BNGE_BLOCKCACHE="on",
                                                                    BNGE_BLOCKCACHE_MB="128")):
            ctx.start()
            self.addCleanup(ctx.stop)
        terrainlinks.configure(self.cache)

    def test_reuse_across_sessions_and_recover_from_edit(self):
        key = hashlib.sha256(b"input").hexdigest()
        def save(dst):
            terrainlinks.publish("height", str(dst), key, lambda p: Path(p).write_bytes(b"first"))
        a, b = self.path / "a", self.path / "b"
        save(a)
        terrainlinks.configure(self.cache)
        with patch.object(terrainlinks, "_digest", wraps=terrainlinks._digest) as check:
            terrainlinks.publish("height", str(b), key, lambda p: self.fail("encoded twice"))
            self.assertTrue(check.called)
        self.assertTrue(a.samefile(b))
        a.write_bytes(b"changed")
        save(b)
        self.assertEqual(b.read_bytes(), b"first")
        self.assertEqual(a.read_bytes(), b"changed")
        self.assertFalse(a.samefile(b))
        blockcache.prune(self.cache, max_bytes=1, keep_s=0)
        self.assertFalse(list(Path(self.cache).rglob("*.b")))
        self.assertEqual(b.read_bytes(), b"first")

    def test_fallback_and_opt_in(self):
        self.assertFalse(terrainlinks.enabled(str(self.root / "a")))
        with patch.object(staging, "REUSE", False):
            self.assertFalse(terrainlinks.enabled(str(self.path / "a")))
        key = hashlib.sha256(b"key").hexdigest()
        a = self.path / "a"
        with patch.object(os, "link", side_effect=OSError("cross-device")):
            terrainlinks.publish("terrain", str(a), key, lambda p: Path(p).write_bytes(b"ok"))
        self.assertEqual(a.read_bytes(), b"ok")
        with self.assertRaises(OSError):
            terrainlinks.publish("terrain", str(a), key, lambda p: open(p + "/missing", "wb"))
        self.assertEqual(a.read_bytes(), b"ok")

    def test_building_reuses_only_complete_equal_bytes(self):
        a, b = self.path / "one.cdae", self.path / "two.cdae"
        data = b"b" * 65536
        for path in (a, b):
            terrainlinks.building(str(path), data)
        self.assertTrue(a.samefile(b))
        terrainlinks.building(str(b), data[:-1] + b"x")
        self.assertFalse(a.samefile(b))
        self.assertEqual(a.read_bytes(), data)
        self.assertEqual(b.read_bytes()[-1:], b"x")

    def test_bucket_shares_bytes_and_evicts_oldest_without_touching_live_links(self):
        def save(i, size):
            key = f"{i:064x}"  # same bucket
            dst = self.path / f"mask-{i}"
            data = bytes([i]) * size
            terrainlinks.publish("mask", str(dst), key, lambda tmp: Path(tmp).write_bytes(data))
            self.assertEqual(dst.read_bytes(), data)
            return dst

        first = save(1, 65536)
        os.utime(first, (10, 10))
        second = save(2, 65536)
        save(3, 32768)
        self.assertEqual(first.stat().st_nlink, 1)
        self.assertEqual(first.read_bytes(), bytes([1]) * 65536)
        other = self.path / "repeat"
        terrainlinks.publish("mask", str(other), f"{2:064x}", lambda _: self.fail("evicted newer entry"))
        self.assertTrue(second.samefile(other))
        self.assertEqual(sum(p.stat().st_size for p in Path(self.cache).rglob("*.b")), 98304)
        for i in range(4, 17):
            save(i, 16)
        self.assertEqual(len(list(Path(self.cache).rglob("*.b"))), 8)

    def test_encoder_inputs(self):
        z = np.arange(64 * 64, dtype=float).reshape(64, 64)
        a, b = self.path / "a.png", self.path / "b.png"
        for path in (a, b):
            grid = heightmap.write_png_with_range(str(path), z, .125)[3]
        self.assertTrue(a.samefile(b))
        idx = np.zeros_like(grid, dtype=np.uint8)
        idx[1, 1] = 1
        def terrain(name, palette):
            heightmap.write_ter(str(self.path / name), grid, idx, palette)
            return self.path / name
        f = terrain("a.ter", ["sand", "rock"])
        self.assertTrue(f.samefile(terrain("b.ter", ["sand", "rock"])))
        self.assertNotEqual(f.read_bytes(), terrain("c.ter", ["rock", "sand"]).read_bytes())
        idx[4, 4] = 1
        self.assertNotEqual(f.read_bytes(), terrain("d.ter", ["sand", "rock"]).read_bytes())
        x, y = (surface.write_masks(idx, str(self.path), name) for name in ("x", "y"))
        self.assertTrue((self.path / x[0]).samefile(self.path / y[0]))

    def test_colliding_terrain_survives_restart_and_vacated_primary(self):
        # Each item fills its bucket. All four keys have the same probes.
        def put(i, name, hit=False):
            def write(tmp):
                self.assertFalse(hit, "re-encoded a retained file")
                Path(tmp).write_bytes(bytes([i]) * 32)
            dst = self.path / name
            terrainlinks.publish("terrain", str(dst), f"{i:064x}", write)
            self.assertEqual(dst.read_bytes(), bytes([i]) * 32)
            return dst

        with patch.dict(terrainlinks._LIMITS, terrain=(32, 32)):
            items = [put(i, str(i)) for i in range(1, 4)]
            self.assertEqual(len(list(Path(self.cache).rglob("*.b"))), 3)
            terrainlinks.configure(self.cache)
            for i, old in enumerate(items, 1):
                self.assertTrue(old.samefile(put(i, f"again{i}", hit=True)))
            put(4, "full")
            self.assertEqual(len(list(Path(self.cache).rglob("*.b"))), 3)
            self.assertEqual(items[0].read_bytes(), bytes([1]) * 32)
            next(Path(self.cache).rglob(f"{4:064x}-*.b")).unlink()
            self.assertTrue(items[1].samefile(put(2, "after", hit=True)))
            items[1].write_bytes(b"bad")
            self.assertFalse(items[1].samefile(put(2, "repaired")))
            self.assertTrue(put(2, "repeat", hit=True).samefile(self.path / "repaired"))

    def test_late_terrain_and_masks_reuse_only_exact_corrections(self):
        grid = np.zeros((32, 32), np.uint16)
        idx = np.full(grid.shape, surface.LAWN, np.uint8)
        rgb = np.full((64, 64, 3), 125, np.uint8)
        rgb[:32, :, 1] = 230

        def patch_photo(name):
            f = self.path / (name + ".ter")
            names = surface.write_masks(idx, str(self.path), name)
            surface.write_ter(str(self.path), f.name, grid, idx)
            self.assertGreater(surface.photo_lawns(str(self.path), f.name, names, rgb), 0)
            return f, self.path / names[surface.DIRT], self.path / names[surface.LAWN]

        with patch.object(staging, "REUSE", False):
            expected = [p.read_bytes() for p in patch_photo("plain")]
        first = patch_photo("first")
        terrainlinks.configure(self.cache)
        second = patch_photo("next")
        self.assertEqual([p.read_bytes() for p in second], expected)
        self.assertTrue(all(x.samefile(y) for x, y in zip(first, second)))
        grid[4, 4] = 42
        raised = patch_photo("higher")
        self.assertNotEqual(raised[0].read_bytes(), expected[0])
        self.assertTrue(first[1].samefile(raised[1]))
        rgb[:32, :, 1] = 125
        changed = patch_photo("brown")
        self.assertTrue(all(not x.samefile(y) for x, y in zip(raised, changed)))
        self.assertEqual([p.read_bytes() for p in first], expected)


class BanksTest(unittest.TestCase):
    def test_back_of_level_run_keeps_bank_break(self):
        def run(banks):
            w = dict(pts=np.array([[0., 0., 0.], [10., 0., 0.]]), side=1, w=2.)
            roads.drape_walks(None, None, [w], lambda x, y: np.where(y > 0, np.maximum(0., 1 - abs(x - 5)), 0.),
                              banks=banks)
            return w["pts"]
        self.assertEqual(len(run(False)), 2)
        self.assertIn(5., run(True)[:, 0])

    def test_visual_and_collision_use_world_coordinates(self):
        p = np.array([[3., 2., z] for z in (-4., -3.8, .12, 4., 4.1)])
        lean = p.copy()
        blockworker._fit_walk_banks(p, lean, (10., 30., 5.), lambda x, y: x + y - 40)
        np.testing.assert_equal(p, lean)
        self.assertTrue((np.diff(p[:, 2]) > 0).all())
        self.assertEqual(p[2, 2], .12)
        self.assertGreater(p[0, 2], -.06)
        self.assertLess(p[-1, 2], .26)

    def test_steep_slab_splits_in_both_meshes_with_uvs(self):
        from types import SimpleNamespace
        p = np.array([[0., 0., .12], [2., 0., 2.12], [0., 1., .12]])
        def mesh(material):
            return p.copy(), np.array([[0, 1, 2]]), p[:, :2].copy(), np.array([material])
        def ground(x, y):
            return x + (x == 1) * .7
        builder = SimpleNamespace(arrays=lambda: mesh(1), col=SimpleNamespace(arrays=lambda: mesh(0)))
        with patch.object(staging, "ADAPTIVE", True):
            visible, lean = blockworker._walk_meshes(builder, (0., 0., 0.), ground)
        np.testing.assert_array_equal(visible[0], lean[0])
        for material, (pts, tris, uv, mats) in enumerate((lean, visible)):
            self.assertGreater(len(tris), 1)
            self.assertTrue((mats == material).all())
            self.assertEqual(len(tris), len(mats))
            np.testing.assert_array_equal(uv, pts[:, :2])
            np.testing.assert_array_equal(pts[:len(p)], p)
            middle = pts[pts[:, 0] == 1.]
            self.assertTrue(len(middle))
            np.testing.assert_allclose(middle[:, 2], 1.82)
        with patch.object(staging, "ADAPTIVE", False):
            old, _ = blockworker._walk_meshes(builder, (0., 0., 0.), ground)
        np.testing.assert_array_equal(old[0], p)

    def test_walk_clears_a_bank_below_one_metre(self):
        # A 0.9 m rise over a slab can hide its middle even when all the
        # original vertices clear the ground. Check both meshes and the
        # actual face centres, as in WorldLab.
        from types import SimpleNamespace

        def mesh():
            p = np.array([[0., 0., .18], [2., 0., 1.08], [0., 1., .18]])
            return p, np.array([[0, 1, 2]]), p[:, :2].copy(), np.array([1])

        def ground(x, y):
            return np.minimum(.96 * x, .9)

        builder = SimpleNamespace(arrays=mesh, col=SimpleNamespace(arrays=mesh))
        with patch.object(staging, "ADAPTIVE", True):
            visual, lean = blockworker._walk_meshes(builder, (0., 0., 0.), ground)
        for points, faces, uv, _ in (visual, lean):
            self.assertGreater(len(faces), 1)
            np.testing.assert_array_equal(points[:3], mesh()[0])
            np.testing.assert_array_equal(points[:, :2], uv)
            x, y, z = points[faces].mean(axis=1).T
            self.assertTrue(np.all(z - ground(x, y) >= -.10))
        np.testing.assert_array_equal(visual[0], lean[0])

    def test_long_collision_face_crossing_a_bank(self):
        # The simplified slab can bridge a rise between level endpoints.
        # Keep the adjacent triangle conforming and preserve its material.
        from types import SimpleNamespace

        def mesh():
            p = np.array([[0., 0., .15], [4., 0., .15], [0., 1., .15], [4., 1., .15]])
            return p, np.array([[0, 1, 2], [1, 3, 2]]), p[:, :2].copy(), np.array([1, 3])

        builder = SimpleNamespace(arrays=mesh, col=SimpleNamespace(arrays=mesh))
        with patch.object(staging, "ADAPTIVE", True):
            _, flat = blockworker._walk_meshes(builder, (0., 0., 0.), lambda x, y: x * 0.)
            _, lean = blockworker._walk_meshes(builder, (0., 0., 0.),
                                                lambda x, y: np.minimum(x, 4 - x) * .3)
        np.testing.assert_array_equal(flat[1], mesh()[1])
        p, t, uv, m = lean
        self.assertEqual(set(m), {1, 3})
        self.assertGreater(len(t), 2)
        np.testing.assert_array_equal(uv, p[:, :2])
        np.testing.assert_allclose(p[p[:, 0] == 2., 2], .75)
        shared = set(t[m == 1].ravel()) & set(t[m == 3].ravel())
        self.assertTrue(any(p[i, 0] == 2. and p[i, 1] == .5 for i in shared))

    def test_steep_brick_next_to_concrete(self):
        # Distinct slab materials within a single tile. The middle of each
        # slab follows a break in the bank even when both endpoints fit.
        from types import SimpleNamespace
        def mesh():
            p = np.array([[x, y, x + .12] for y in (0., 1., 2.) for x in (0., 2.)])
            return (p, np.array([[0, 1, 2], [1, 3, 2], [2, 3, 4], [3, 5, 4]]), p[:, :2].copy(),
                    np.array([1, 1, 3, 3]))
        builder = SimpleNamespace(arrays=mesh, col=SimpleNamespace(arrays=mesh))
        with patch.object(staging, "ADAPTIVE", True):
            visual, _ = blockworker._walk_meshes(builder, (0., 0., 0.), lambda x, y: x + .5 * (x == 1))
        p, t, uv, m = visual
        for kind in (1, 3):
            self.assertGreater(np.count_nonzero(m == kind), 2)
            self.assertLessEqual(np.max(np.ptp(p[t[m == kind], 2], axis=1)), 1.51)
        np.testing.assert_allclose(p[p[:, 0] == 1., 2], 1.62)
        np.testing.assert_array_equal(p[:, :2], uv)

    def test_revisit_key(self):
        def key(adaptive, walks):
            with patch.object(staging, "ADAPTIVE", adaptive):
                return blockworker._skin_key("abc", 41., -74., 16, walks, .02, .125)
        self.assertEqual(key(False, False), key(True, False))
        self.assertNotEqual(key(False, True), key(True, True))


if __name__ == "__main__":
    unittest.main()
