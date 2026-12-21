"""prewarm.py: the shape the mod loads at hello lists every material the server's shapes use."""
import glob
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import buildings  # noqa: E402
import cdae  # noqa: E402
import prewarm  # noqa: E402
import roadmesh  # noqa: E402
import roads  # noqa: E402
import sidewalks  # noqa: E402
from test_blockworker import FakeDem, FakeMapData, tmp_cache  # noqa: E402
from test_roads import LAT, LON, FRAME, features  # noqa: E402


class PrewarmTest(unittest.TestCase):
    def test_nested_constants_respect_the_two_material_formats(self):
        import plazas
        import railways
        both = {"m": "both_1", "sub": [{"m": "both_2"}], ("bne_tuple_key", 4): {"bne_from_set", "bne_skip_"}}
        order = {"m": "both_3", "bne_not_a_name": "bne_not_a_material"}
        with patch.object(roadmesh, "TEST_BOTH", both, create=True), \
                patch.object(roadmesh, "V2_ORDER_TEST", order, create=True), \
                patch.object(railways, "TEST_TRACK", frozenset(["bne_track_test"]), create=True), \
                patch.object(plazas, "TEST_PLAZA", {"m": "extended_only"}, create=True), \
                patch.object(roads, "DIRT_STRIPS", True), patch.object(prewarm, "_shape") as shape:
            prewarm.write("unused", "/test")
            plain = shape.call_args_list[0].args[1]
            road = shape.call_args_list[1].args[1]
            self.assertEqual((plain, road), (prewarm.materials(), prewarm.road_materials()))
            self.assertLessEqual({"both_1", "both_2", "both_3"}, set(plain) & set(road))
            self.assertLessEqual({"bne_tuple_key", "bne_from_set", "bne_track_test"}, set(plain) - set(road))
            self.assertIn("extended_only", set(road) - set(plain))
            self.assertFalse({"bne_skip_", "bne_not_a_name", "bne_not_a_material"} & set(plain))
        self.assertNotIn("both_1", prewarm.materials())

    def test_corner_runs_reach_the_shape_encoder(self):
        with patch.object(cdae, "write") as writer:
            prewarm._shape("unused", ["a", "b"], extra=True)
        _, positions, tris = writer.call_args.args
        kw = writer.call_args.kwargs
        np.testing.assert_array_equal(tris, [[0, 2, 4], [1, 3, 5]])
        np.testing.assert_array_equal(positions[5], [0.1, 0.05, 0.])
        np.testing.assert_array_equal(kw["tri_materials"], [0, 1])
        np.testing.assert_array_equal(kw["uvs"], np.zeros((6, 2)))
        np.testing.assert_array_equal(kw["uvs2"], np.full((6, 2), 0.5))
        np.testing.assert_array_equal(kw["colors"], np.full((6, 4), 255, np.uint8))

    def test_old_binary_fails_before_writing(self):
        import fast
        with patch.object(fast._ef, "PREWARM_ABI", 0), patch.object(cdae, "write") as writer:
            with self.assertRaisesRegex(fast.NativeMissing, "PREWARM_ABI"):
                prewarm.write("unused", "/test")
            writer.assert_not_called()

    def test_lists_every_material(self):
        mats = prewarm.materials()
        self.assertEqual(mats, sorted(set(mats)))
        for m in (*buildings.MATERIALS, *sidewalks.MATERIALS, "line_yellow", "line_white", "crossing_white",
                  "road_asphalt_2lane", roadmesh.TUNNEL_STONE, roadmesh.DECK_SIDE, "bne_wire", "line_runway_white"):
            self.assertIn(m, mats)
        with tempfile.TemporaryDirectory() as d:
            vfs = prewarm.write(d, "/temp/x")
            self.assertEqual(vfs, "/temp/x/prewarm.cdae")
            shape = cdae.decode(Path(d, "prewarm.cdae").read_bytes())
            self.assertEqual([m["name"] for m in shape["materials"]], mats, "a triangle each: none left out")

    def test_no_prefix_literal_is_a_material(self):
        # roadmesh's V2_ORDER_PATCH "bne_wear_patch" is a draw-order prefix, not a material: prewarmed, it logged
        # "[NO-MATERIAL] ... bne_wear_patch" (orange NO TEXTURE in compat_check on 0.40.6; tq296)
        import json
        mats = prewarm.materials()
        self.assertNotIn("bne_wear_patch", mats)
        have = set()
        for f in (Path(__file__).resolve().parents[2] / "mod").rglob("*.materials.json"):
            for k, v in json.loads(f.read_text()).items():
                have.add(k)
                if isinstance(v, dict):
                    have.update((v.get("name", k), v.get("mapTo", k)))
        self.assertEqual([m for m in mats if m.startswith("bne_") and m not in have], [])

    def test_a_road_tiles_shapes_are_covered(self):
        import blockworker
        f = features([[(-300, 100), (300, 100)], [(120, -100), (120, 300)]], ["secondary", "residential"])
        keys = roads.cells_of_tile(FRAME, 0, 0)
        blockworker._s = SimpleNamespace(md=FakeMapData(f, keys[0]), dem=FakeDem(), widths=None, surface=None,
                                         airports=None, sea=None, lock=threading.Lock(), bridges={},
                                         anchor=lambda aid, lat, lon: (None, None), cache_dir=tmp_cache(self))
        mats = set(prewarm.materials())
        with tempfile.TemporaryDirectory() as d:
            blockworker.roads_tile(1, LAT, LON, 15, 0, 0, d, "/temp/x", True, 0.05)
            shapes = glob.glob(os.path.join(d, "*.cdae"))
            self.assertTrue(shapes)
            for p in shapes:
                used = {m["name"] for m in cdae.decode(Path(p).read_bytes())["materials"]}
                self.assertLessEqual(used, mats, os.path.basename(p))

    def test_the_strips_vertex_format_has_its_own_shape(self):
        """A road mesh with a dirt or gravel strip has the second uv (roadmesh.write): prewarm_x.cdae sets up its
        materials in that vertex format; with BNE_DIRT_STRIPS off it is not written."""
        for m in roads.DIRT_MATERIALS:
            self.assertIn(m, prewarm.materials())
        rm = prewarm.road_materials()
        for m in (*roads.DIRT_MATERIALS, "line_white", "line_yellow", "road_asphalt_2lane"):
            self.assertIn(m, rm)
        was = roads.DIRT_STRIPS
        try:
            with tempfile.TemporaryDirectory() as d:
                roads.DIRT_STRIPS = True
                prewarm.write(d, "/temp/x")
                shape = cdae.decode(Path(d, prewarm.NAME_X).read_bytes())
                self.assertEqual([m["name"] for m in shape["materials"]], rm)
                a = cdae.mesh_arrays(shape["meshes"][0])
                self.assertEqual(len(a["tverts2"]), len(a["verts"]))
                roads.DIRT_STRIPS = False
                prewarm.write(d, "/temp/x")
                self.assertFalse(Path(d, prewarm.NAME_X).exists())
        finally:
            roads.DIRT_STRIPS = was

    def test_a_dirt_road_tiles_materials_are_covered(self):
        import blockworker
        f = features([[(-300, 100), (300, 100)], [(120, -100), (120, 300)]], ["track", "residential"],
                     surfaces=[(1, "gravel")])
        keys = roads.cells_of_tile(FRAME, 0, 0)
        blockworker._s = SimpleNamespace(md=FakeMapData(f, keys[0]), dem=FakeDem(), widths=None, surface=None,
                                         airports=None, sea=None, lock=threading.Lock(), bridges={},
                                         anchor=lambda aid, lat, lon: (None, None), cache_dir=tmp_cache(self))
        rm = set(prewarm.road_materials())
        seen = False
        with tempfile.TemporaryDirectory() as d:
            blockworker.roads_tile(1, LAT, LON, 15, 0, 0, d, "/temp/x", True, 0.05)
            for p in glob.glob(os.path.join(d, "*.cdae")):
                shape = cdae.decode(Path(p).read_bytes())
                if not len(cdae.mesh_arrays(shape["meshes"][0])["tverts2"]):
                    continue
                seen = True
                self.assertLessEqual({m["name"] for m in shape["materials"]}, rm, os.path.basename(p))
        self.assertTrue(seen, "the road mesh has the strips' second uv")



class RailMaterialsTest(unittest.TestCase):
    """The 3D tracks' materials (railways.py names them as plain strings) are prewarmed: the first rail tile of a
    session instanced them mid-drive (a 104 ms import at 120 mph, 2026-11-04)."""

    def test_rail_materials_prewarmed(self):
        import prewarm
        import railways
        got = set(prewarm.materials())
        for m in railways.BALLAST_WORN + railways.STEEL_WORN + railways.SLEEPER_WORN + (railways.CONCRETE,):
            self.assertIn(m, got)

    def test_no_looks(self):
        import prewarm
        got = set(prewarm.materials())
        self.assertNotIn("bne_bld_fac_blue", got)       # (a look: FACADE with a tint, no material of its own)
        self.assertNotIn("bne_precast", got)


if __name__ == "__main__":
    unittest.main()
