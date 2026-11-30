"""Structural checks on the actual exported BeamNG tree assets."""
import hashlib
import json
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

import numpy as np
from build_tree_models import OUT, ROOT, PROFILES

NS = {"c": "http://www.collada.org/2005/11/COLLADASchema"}


class TreeModelsTest(unittest.TestCase):
    def test_exported_meshes_materials_lods_and_collision(self):
        reports = json.loads((ROOT / "tools/tree_assets/models.json").read_text())
        materials = json.loads((OUT / "main.materials.json").read_text())
        self.assertEqual(len(reports), 2 * len(PROFILES))
        for r in reports:
            with self.subTest(model=r["name"]):
                p = OUT / (r["name"] + ".dae")
                self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), r["sha256"])
                doc = ET.parse(p)
                self.assertEqual(len(doc.findall(".//c:geometry", NS)), 4)
                for geo in doc.findall(".//c:geometry", NS):
                    sources = geo.findall("./c:mesh/c:source/c:float_array", NS)
                    arrays = [np.fromstring(a.text, sep=" ") for a in sources]
                    for a, v in zip(sources, arrays):
                        self.assertEqual(len(v), int(a.attrib["count"]))
                        self.assertTrue(np.isfinite(v).all())
                    pos = arrays[0].reshape(-1, 3)
                    for triangles in geo.findall("./c:mesh/c:triangles", NS):
                        indices = np.fromstring(triangles.find("c:p", NS).text, sep=" ", dtype=int).reshape(-1, 3)
                        self.assertEqual(len(indices), int(triangles.attrib["count"]))
                        self.assertGreaterEqual(indices.min(), 0)
                        self.assertLess(indices.max(), len(pos))
                        pts = pos[indices]
                        area = np.linalg.norm(np.cross(pts[:, 1] - pts[:, 0], pts[:, 2] - pts[:, 0]), axis=1)
                        self.assertTrue((area > 1e-9).all(), "degenerate exported triangles")
                        self.assertIn(triangles.attrib["material"].removesuffix("-mat"), materials)
                    if "-col-g" in geo.attrib["id"]:
                        self.assertTrue(all("foliage" not in t.attrib["material"] for t in geo.findall("./c:mesh/c:triangles", NS)))
                counts = list(r["lod_triangles"].values())
                self.assertTrue(counts[0] > counts[1] > counts[2])
                self.assertLess(counts[0], 10000)
                self.assertLessEqual(r["collision_triangles"], 64)

    def test_variants_are_distinct(self):
        for species in PROFILES:
            self.assertNotEqual((OUT / f"bne_tree_{species}_a.dae").read_bytes(),
                                (OUT / f"bne_tree_{species}_b.dae").read_bytes())

    def test_material_maps_have_install_sources(self):
        manifest = json.loads((ROOT / "mod/texture_sources/textures.json").read_text())["textures"]
        materials = json.loads((OUT / "main.materials.json").read_text())
        for mat in materials.values():
            for stage in mat["Stages"]:
                for key, value in stage.items():
                    if key.endswith("Map"):
                        entry = manifest[value.lstrip("/")]
                        self.assertTrue((ROOT / "mod/texture_sources" / entry["source"]).is_file())


if __name__ == "__main__":
    unittest.main()
