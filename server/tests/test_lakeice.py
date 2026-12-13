"""Frozen standing-lake ice meshes (server/lakeice.py): CDAE collision + visual sheets clipped to lakes."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cdae  # noqa: E402
import fast  # noqa: E402
import geodesy  # noqa: E402
import lakeice  # noqa: E402
import seatiles  # noqa: E402


@unittest.skipUnless(getattr(fast._ef, "VERSION", 0) >= 46, "needs earthfast 46 (grid_mesh)")
class LakeIceTest(unittest.TestCase):
    def setUp(self):
        self.frame = geodesy.EnuFrame(34.094, 75.491)
        self.tile = seatiles.Tile("L256_0_0_35905", 0.0, 0.0, 3590.5, 256.0, 0.0, 0.0)

    def _lake_at(self, la, lo):
        x, y, _ = self.frame.geodetic_to_enu(la, lo, 0.0)
        in_box = (np.abs(x) <= 100.0) & (np.abs(y) <= 100.0)
        island = (np.abs(x) <= 28.0) & (np.abs(y) <= 28.0)
        return np.where(in_box & ~island, 3590.5, np.nan)

    def _ground_at(self, la, lo):
        x, y, _ = self.frame.geodetic_to_enu(la, lo, 0.0)
        # Rising rocky shores + island (+6 m), except low spillway east of x = 104 (< level - 0.3 m)
        return np.where(x > 104.0, 3580.0, np.where((np.abs(x) <= 100.0) & (np.abs(y) <= 100.0)
                                                    & ~((np.abs(x) <= 28.0) & (np.abs(y) <= 28.0)),
                                                    3586.5, 3596.5))

    def test_mesh_clips_islands_and_low_spillways(self):
        built = lakeice.mesh_for_tile(self.frame, self.tile, self._lake_at, self._ground_at)
        self.assertIsNotNone(built)
        pos, tris, uvs, digest = built
        self.assertEqual(len(digest), 8)
        self.assertGreater(len(tris), 0)
        self.assertLess(len(tris), 2 * (256 // int(lakeice.STEP_M)) ** 2, "dry shores & island clipped out")
        self.assertEqual(pos.shape[0], uvs.shape[0])
        self.assertLessEqual(float(pos[:, 0].max()), 108.0 + 1e-3, "low spillway omitted past dam rim")
        # Quads wholly inside the island (|x| <= 16, |y| <= 16) have zero triangles covering the center
        cx = pos[tris, 0].mean(axis=1)
        cy = pos[tris, 1].mean(axis=1)
        self.assertFalse(bool(((np.abs(cx) <= 16.0) & (np.abs(cy) <= 16.0)).any()), "island center stays open")

    def test_build_writes_valid_cdae_and_ignores_sea_tiles(self):
        sea_tile = seatiles.Tile("2048_0_0", 0.0, 0.0, 0.0, 2048.0, 0.0, 0.0)
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(lakeice.build(self.frame, [sea_tile], self._lake_at, self._ground_at,
                                           d, "/levels/beamng_earth/art/session", 1), {})
            res = lakeice.build(self.frame, [sea_tile, self.tile], self._lake_at, self._ground_at,
                                d, "/levels/beamng_earth/art/session", 7)
            self.assertEqual(list(res.keys()), [self.tile.key])
            vfs = res[self.tile.key]
            self.assertTrue(vfs.startswith("/levels/beamng_earth/art/session/lakeice_7_L256_0_0_35905_"))
            fs_path = os.path.join(d, os.path.basename(vfs))
            self.assertTrue(os.path.exists(fs_path))
            with open(fs_path, "rb") as fh:
                raw = fh.read()
                data = cdae.plain(raw)
                dec = cdae.decode(raw)
            self.assertIn(lakeice.MATERIAL.encode("ascii"), data)
            self.assertEqual(len(dec["meshes"]), 1)
            self.assertEqual(dec["header"].get("objectNames"), ["tile"])
            self.assertGreater(cdae.read_version(fs_path), 0)
            # Reusing existing .cdae returns the same VFS path without error
            self.assertEqual(lakeice.build(self.frame, [self.tile], self._lake_at, self._ground_at,
                                           d, "/levels/beamng_earth/art/session", 7), res)


if __name__ == "__main__":
    unittest.main()
