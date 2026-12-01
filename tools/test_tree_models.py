"""Structural checks on the actual exported BeamNG tree assets."""
import hashlib
import json
from collections import Counter
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

import numpy as np
from build_tree_models import OUT, ROOT, PROFILES, FOREST_HEIGHTS, model_specs, model_filename, architecture, stem_at, bark_maps

NS = {"c": "http://www.collada.org/2005/11/COLLADASchema"}


class TreeModelsTest(unittest.TestCase):
    def test_every_collision_node_uses_existing_trailing_number_convention(self):
        for path in OUT.glob('*.dae'):
            doc = ET.parse(path)
            nodes = doc.findall('.//c:node', NS)
            collisions = [n.attrib['name'] for n in nodes if n.attrib.get('name','').startswith('Colmesh_')]
            self.assertEqual(len(collisions), 1, path.name)
            self.assertRegex(collisions[0], r'^Colmesh_.+-1$')
            self.assertTrue(any(n.attrib.get('name') == 'collision-1' for n in nodes), path.name)
            self.assertTrue(any(n.attrib.get('name') == 'bb_autobillboard25' for n in nodes), path.name)
            config = json.loads(path.with_suffix('.dae.asset.json').read_text())['imposters'][0]
            self.assertEqual((config['size'],config['detailLevel']),(25,2))

    def test_bark_profiles_are_distinct_with_valid_normals(self):
        maps = bark_maps()
        self.assertEqual(set(maps), {'oak', 'maple', 'birch', 'beech'})
        self.assertEqual(len({hashlib.sha256(c.tobytes()).hexdigest() for c, n, r in maps.values()}), 4)
        self.assertGreater(np.asarray(maps['birch'][0], dtype=float).mean(), np.asarray(maps['oak'][0], dtype=float).mean())
        for color, normal, rough in maps.values():
            self.assertEqual(color.size, (512, 512))
            vectors = np.asarray(normal, dtype=float) / 127.5 - 1
            self.assertTrue((np.abs(np.linalg.norm(vectors, axis=-1) - 1) < .02).all())
            self.assertGreater(vectors[:, :, 2].min(), 0)
            self.assertGreater(np.asarray(rough).min(), 150)

    def test_exported_meshes_materials_lods_and_collision(self):
        reports = json.loads((ROOT / "tools/tree_assets/models.json").read_text())
        materials = json.loads((OUT / "main.materials.json").read_text())
        self.assertEqual(len(reports), len(list(model_specs())))
        for r in reports:
            with self.subTest(model=r["name"]):
                p = OUT / r['asset_file']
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
                        edges = Counter()
                        for t in geo.findall("./c:mesh/c:triangles", NS):
                            indices = np.fromstring(t.find("c:p", NS).text, sep=" ", dtype=int).reshape(-1, 3)
                            for tri in indices:
                                vertices = [tuple(pos[i]) for i in tri]
                                for a, b in ((0, 1), (1, 2), (2, 0)):
                                    edges[tuple(sorted((vertices[a], vertices[b])))] += 1
                        self.assertTrue(all(n == 2 for n in edges.values()), "open or non-manifold collision")
                counts = list(r["lod_triangles"].values())
                self.assertTrue(counts[0] > counts[1] > counts[2])
                self.assertLess(counts[0], 12000)
                self.assertLessEqual(r["collision_triangles"], 160)

    def test_tall_variants_are_tall_with_high_crowns(self):
        reports = json.loads((ROOT / "tools/tree_assets/models.json").read_text())
        tall = [r for r in reports if r["tall_forest"]]
        self.assertEqual(len(tall), 8)
        for r in tall:
            self.assertGreater(r["height"], 26.)
        for species in FOREST_HEIGHTS:
            _, cards, stem = architecture(species, 0, True)
            self.assertGreater(min(c[0][2] for c in cards), stem["height"] * .40)

    def test_bent_stems_have_attached_limbs_and_root_flare(self):
        for species, variant, tall, _ in model_specs():
            segments, _, stem = architecture(species, variant, tall)
            points, radii = stem["paths"][0]
            self.assertTrue(np.allclose(points[0], 0))
            self.assertGreater(np.linalg.norm(np.asarray(points)[:, :2], axis=1).max(), .15)
            self.assertGreater(radii[0] / radii[2], 1.4)
            # Primary branch segments come in ordered pairs, then their twig segments.
            branches = [s for s in segments if s[4] == 1]
            for a, _, _, _, _ in branches[::2]:
                self.assertTrue(np.allclose(a, stem_at(stem, a[2]), atol=1e-8))

    def test_variants_are_distinct(self):
        for species in PROFILES:
            self.assertNotEqual((OUT / model_filename(f"bne_tree_{species}_a")).read_bytes(),
                                (OUT / model_filename(f"bne_tree_{species}_b")).read_bytes())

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
