"""Digest cold streamed storefront GLBs and their baked tile assets."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

if __package__:
    from .test_streamedstores import tile
else:
    from test_streamedstores import tile
import buildings
import geodesy


def digest_fixture(root):
    frame = geodesy.EnuFrame(40., -83.)
    md = tile(frame, "Walmart", [], "supermarket")
    session = root / "s1"
    session.mkdir()
    def flat_ground(lat, lon):
        return np.zeros(np.shape(lat), dtype=float)
    with (patch.dict(os.environ, BNE_STOREFRONTS="1", BNE_LOCAL_BUSINESS_SIGNS="1"),
          patch("threedmr.region_ids", return_value=[]),
          patch("threedmr.update_materials"),
          patch("buildings.road_lines", return_value=[np.array([[0., 15.], [256., 15.]])]),
          patch("roads.cells_of_tile", return_value=[None]),
          patch("streamedstores.pylons", return_value=[])):
        _, entries = buildings.road_tile(frame, 0, 0, md, flat_ground,
                                         out_dir=str(session), vfs_dir="/temp/beamngEarth/s1")
    glbs = sorted(root.rglob("*.glb"))
    meshes = sorted(session.rglob("*.cdae"))
    assert glbs and meshes and entries, (glbs, meshes, entries)
    return {
        file.relative_to(root).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
        for file in sorted((*glbs, *meshes))
    }


class StorefrontExportBytes(unittest.TestCase):
    def test_cold_glb_and_baked_tile_repeat_exactly(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            self.assertEqual(digest_fixture(Path(first)), digest_fixture(Path(second)))

    def test_store_files_do_not_depend_on_the_catalog_line_endings(self):
        """CI's Windows leg checked the catalog out with CRLF and built other store ids than Linux (run #1184)."""
        import storeidentity
        import streamedstores
        crlf = storeidentity.catalog.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        digest = storeidentity.catalog_digest(crlf, storeidentity.MAPPED_NAMES)
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            expected = digest_fixture(Path(first))
            with patch.object(storeidentity, "CATALOG_DIGEST", digest), \
                    patch.object(streamedstores, "CATALOG_DIGEST", digest):
                self.assertEqual(digest_fixture(Path(second)), expected)

    def test_store_id_ignores_float_noise_in_the_footprint(self):
        import streamedstores
        footprint = np.array([[-82.9994, 40.0004], [-82.9993, 40.0004], [-82.9993, 40.0005], [-82.9994, 40.0005]])
        seen = []

        def export(path, match, *args, **kwargs):
            seen.append(match[1])
            return {}

        def ident(coords):
            with tempfile.TemporaryDirectory() as tmp, patch.object(streamedstores, "export_store", export):
                streamedstores.cached_entry(Path(tmp), "Target", coords, 90, "")
            return seen[-1]

        base = ident(footprint)
        for noise in (1e-9, -1e-9, 3e-9, -3e-9):
            with self.subTest(noise=noise):
                self.assertEqual(ident(footprint + noise), base)
        self.assertNotEqual(ident(footprint + 1e-7), base)     # a real change of one step still is another store

    def test_catalog_coordinates_are_written_quantized(self):
        with tempfile.TemporaryDirectory() as tmp:
            digest_fixture(Path(tmp))
            entries = sorted(Path(tmp).rglob("store_*.json"))
            self.assertTrue(entries)
            for path in entries:
                entry = json.loads(path.read_text(encoding="utf8"))
                for key in ("lat", "lon"):
                    # nine decimals (0.1 mm): the last bits of a float must not reach the written file
                    self.assertEqual(entry[key], round(entry[key], 9), (path.name, key))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        manifest = json.dumps(digest_fixture(Path(tmp)), sort_keys=True)
    if args.manifest:
        args.manifest.parent.mkdir(parents=True, exist_ok=True)
        args.manifest.write_text(manifest + "\n", encoding="utf-8")
    else:
        print("STOREFRONT_SHA256=" + manifest)
