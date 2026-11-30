"""Offline snowground/v1 comparisons. SNOWGROUND_KERNEL overrides the release binary.
SNOWGROUND_PA points to the S1 probe directory. Supply SNOWGROUND_PA_DEM as well
to replay its cell inventory against a complete staged near-ring zoom-9 DEM.
"""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import snowground_build as build

import fast
import numpy as np
import snowfield as s1


class SampledDem:
    def __init__(self, heights):
        self.heights = heights
        self.calls = []

    def sample(self, lat, lon, zoom):
        self.calls.append((lat.copy(), lon.copy(), zoom))
        return self.heights


def encode_s1_layer(ground):
    """Independent wire oracle from S1's ordered (height, aspect, ..., row, col)."""
    z, aspect, _, _, _, rows, cols = ground[:7]
    runs = []
    for r, c, height, a in zip(rows, cols, z, aspect):
        if not runs or r != runs[-1][0] or c != runs[-1][1] + len(runs[-1][2]):
            runs.append((r, c, []))
        runs[-1][2].append(((int(height) + 75) // 150, a))
    encoded = bytearray(struct.pack("<H", len(runs)))
    for r, c, pairs in runs:
        encoded.extend(struct.pack("<HIH", r, c, len(pairs)))
        for band, a in pairs:
            encoded.extend(struct.pack("<bb", band, a))
    return encoded


def s1_shard(cell, dem, directory):
    ci, cj = cell
    field = s1.SnowField(dem, None, None, directory)
    c = s1._Cell(cell, None)
    ims = field._ground(c)
    data = struct.pack("<4sBBBH", b"BSGR", 1, ci // 16, cj // 16, int(ims is not False))
    if ims is not False:
        data += struct.pack("<HHhh", ci, cj, *ims[7:])
        data += encode_s1_layer(ims) + encode_s1_layer(field._gibs_ground(c))
    return data


class SnowgroundBuildTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kernel = Path(os.environ.get("SNOWGROUND_KERNEL", build.KERNEL)).resolve()
        if not cls.kernel.is_file():
            raise unittest.SkipTest("build the optional snowground_build Rust binary for these PC builder tests")

    def replay(self, key, heights):
        reference = SampledDem(heights)
        with tempfile.TemporaryDirectory() as d:
            expected = s1_shard(key, reference, d)
        dem = SampledDem(heights)
        x, y = key[0] // 16, key[1] // 16
        frame = build.encode_shard(self.kernel, x, y, [key], dem)
        self.assertEqual(len(dem.calls), 1)
        for la, lo, zoom in reference.calls:
            np.testing.assert_array_equal(la, dem.calls[0][0])
            np.testing.assert_array_equal(lo, dem.calls[0][1])
            self.assertEqual(zoom, dem.calls[0][2])
        actual = fast._ef.zstd_unpack(frame, len(expected))
        self.assertEqual(expected, actual)
        self.assertEqual(frame, build.encode_shard(self.kernel, x, y, [key], dem))
        return expected, actual

    def test_exact_replay_and_one_wrong_band(self):
        # Two opposed slopes, a flat +75 m tie, a coast, and an interior hole.
        row, col = np.indices((129, 129))
        z = (74.5 + 35 * np.abs(row - 60) + col % 3).astype(np.float32)
        z[:24] = 75
        z[:, :13] = 0
        z[40:53, 65:79] = np.nan
        expected, actual = self.replay((299, 204), z)
        # Clean-base _ground / _gibs_ground witness (8eceb785).
        self.assertEqual(hashlib.sha256(expected).hexdigest(),
                         "9d9676c1b3b4213b2ea4a9dc13ad3b4b148bb5025a8bd0e6638c0eba23dd957e")
        ims_runs, = struct.unpack_from("<H", actual, 17)
        self.assertGreater(ims_runs, 0)
        self.assertGreater(len(actual), 6000)
        # Header (9), cell (8), run count (2), first run (8), then the first IMS band.
        wrong = bytearray(actual)
        wrong[27] += 1
        with self.assertRaises(AssertionError):
            self.assertEqual(expected, bytes(wrong))

    def test_sea_and_southern_dateline(self):
        sea = np.full((129, 129), 0.5, dtype=np.float32)
        sea[:2] = 4000  # halo alone cannot make this a land cell
        expected, _ = self.replay((0, 719), sea)
        self.assertEqual(len(expected), 9)
        expected, _ = self.replay((1439, 719), np.full_like(sea, 225))
        self.assertEqual(struct.unpack_from("<H", expected, 17)[0], 0)  # no IMS
        self.assertGreater(struct.unpack_from("<H", expected, 19)[0], 0)

    @unittest.skipUnless(os.environ.get("SNOWGROUND_PA"), "set SNOWGROUND_PA to the local S1 probe directory")
    def test_pa_cells(self):
        """Replay the production near-ground methods on the frozen P-A terrain at S1 sample centres."""
        source = Path(os.environ["SNOWGROUND_PA"])
        release = build.staged_dem(os.environ["SNOWGROUND_PA_DEM"]) if os.getenv("SNOWGROUND_PA_DEM") else None
        places = {}
        for record in json.loads((source / "lines.json").read_text()):
            places.setdefault(record["place"], set()).add(tuple(record["cell"]))
        self.assertGreaterEqual(len(places), 14)
        land = 0
        for name, cells in sorted(places.items()):
            if release is None:
                dem = np.load(source / "data" / "dem" / f"{name}_10.npy", allow_pickle=False)
            west, north = min(ci for ci, _ in cells), min(cj for _, cj in cells)
            self.assertEqual(len(cells), 9)
            for ci, cj in sorted(cells):
                if release is not None:
                    heights = build.sample_cell(release, ci, cj)
                else:
                    # Probe margin .020°, S1 margin .004°. Average the four .001°
                    # samples around each .002° centre before giving S1 and J3 the grid.
                    row, col = 16 + 250 * (cj - north), 16 + 250 * (ci - west)
                    square = dem[row:row + 258, col:col + 258].reshape(129, 2, 129, 2)
                    heights = square.mean((1, 3), dtype=np.float64).astype(np.float32)
                with self.subTest(place=name, cell=(ci, cj)):
                    expected, _ = self.replay((ci, cj), heights)
                    land += len(expected) > 9
        self.assertGreater(land, 0)

    def test_complete_shard_and_failed_rebuild(self):
        keys = [(299, 204), (288, 205)]  # sorted by row, opposite order by column
        land = np.full((129, 129), 225, np.float32)
        sea = np.zeros_like(land)

        class Dem:
            fail = False

            def sample(self, lat, lon, zoom):
                key = s1.cell_of(lat[64, 0], lon[0, 64])
                if self.fail and key == keys[-1]:
                    raise OSError("missing DEM tile")
                return land if key in keys else sea

        dem = Dem()
        with tempfile.TemporaryDirectory() as d:
            path = build.build_shard(self.kernel, Path(d), 18, 12, dem)
            self.assertEqual(path.relative_to(d).as_posix(), "snowground/v1/18/12.bsg")
            frame = path.read_bytes()
            expected = struct.pack("<4sBBBH", b"BSGR", 1, 18, 12, 2)
            for key in keys:
                expected += s1_shard(key, SampledDem(land), d)[9:]
            self.assertEqual(expected, fast._ef.zstd_unpack(frame, len(expected)))
            dem.fail = True
            with self.assertRaisesRegex(OSError, "missing DEM tile"):
                build.build_shard(self.kernel, Path(d), 18, 12, dem)
            self.assertEqual(frame, path.read_bytes())

    def test_invalid_shard_input_has_no_output(self):
        cell = struct.pack("<HH", 299, 204) + bytes(129 * 129 * 4)
        for payload in (b"", b"\x02\0" + 2 * cell, b"\x01\0" + cell[:-1], b"\0\0extra",
                        b"\x01\0" + struct.pack("<HH", 0, 0)):
            with self.subTest(length=len(payload)):
                p = subprocess.run([self.kernel, "18", "12"], input=payload, capture_output=True)
                self.assertNotEqual(p.returncode, 0)
                self.assertEqual(p.stdout, b"")


if __name__ == "__main__":
    unittest.main()
