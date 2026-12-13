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
