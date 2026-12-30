"""Offline snowground/v2 comparisons. SNOWGROUND_KERNEL selects the offline binary.
BNE_REQUIRE_SNOWGROUND=1 makes a missing binary an error.
SNOWGROUND_PA points to the S1 probe directory. Supply SNOWGROUND_PA_DEM as well
to replay its cell inventory against a complete staged near-ring zoom-9 DEM.
"""
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import snowground_build as build

import fast
import numpy as np
import snowfield as s1


HEADER = struct.Struct("<4sBBBH32s")
TEST_ID = "0123456789abcdef" * 4


def pixel_counts(payload):
    # Single-cell witnesses. Walk the actual runs, including empty layers.
    offset = HEADER.size
    if len(payload) == offset:
        return 0, 0, 0
    offset += 8
    counts = [1]
    for _ in range(2):
        runs, = struct.unpack_from("<H", payload, offset)
        offset += 2
        pixels = 0
        for _ in range(runs):
            _, _, length = struct.unpack_from("<HIH", payload, offset)
            pixels += length
            offset += 8 + 2 * length
        counts.append(pixels)
    if offset != len(payload):
        raise ValueError("incomplete witness")
    return tuple(counts)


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


def s1_shard(cell, dem, directory, ground_id=TEST_ID):
    ci, cj = cell
    field = s1.SnowField(dem, None, None, directory)
    c = s1._Cell(cell, None)
    ims = field._ground(c)
    data = HEADER.pack(b"BSGR", 2, ci // 16, cj // 16, int(ims is not False), bytes.fromhex(ground_id))
    if ims is not False:
        data += struct.pack("<HHhh", ci, cj, *ims[7:])
        data += encode_s1_layer(ims) + encode_s1_layer(field._gibs_ground(c))
    return data


@contextmanager
def open_manifest(out, identity):
    with build.release_writer(out) as root:
        yield build.load_manifest(root, identity)


class ReleaseFilesTest(unittest.TestCase):
    def test_release_mismatch_and_missing_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            identity = {"ground_id": TEST_ID, "zstd": {"version": "1.5.7", "level": 6}}
            with open_manifest(out, identity) as (path, _):
                before = path.read_bytes()
                with self.assertRaisesRegex(RuntimeError, "another writer"):
                    with open_manifest(out, identity):
                        pass
            for field in identity:
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, "manifest differs"):
                    with open_manifest(out, {**identity, field: "changed"}):
                        pass
                self.assertEqual(path.read_bytes(), before)
            path.unlink()
            shard = path.parent / "0/0.bsg"
            shard.parent.mkdir()
            shard.write_bytes(b"unproven")
            with self.assertRaisesRegex(ValueError, "without"):
                with open_manifest(out, identity):
                    pass
            self.assertEqual(shard.read_bytes(), b"unproven")
            self.assertFalse(path.exists())

    def test_atomic_write_and_restart_cleanup(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            with open_manifest(out, {}) as (path, _):
                before = path.read_bytes()
                with mock.patch.object(os, "fsync", side_effect=OSError("fsync failed")):
                    with self.assertRaisesRegex(OSError, "fsync failed"):
                        build.atomic_write(path, b"replacement")
                self.assertEqual(path.read_bytes(), before)
                part = path.with_suffix(".json.part")
                self.assertFalse(part.exists())
                part.write_bytes(b"incomplete")
                shard_part = path.parent / "4/2.bsg.part"
                shard_part.parent.mkdir()
                shard_part.touch()
            with open_manifest(out, {}):
                self.assertFalse(part.exists())
                self.assertFalse(shard_part.exists())
                if os.name == "posix":
                    self.assertEqual(path.stat().st_mode & 0o777, 0o644)

    def test_snapshot_identity_and_permanent_misses(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            src = base / "source"
            src.mkdir()
            tile = src / "tile"
            tile.write_bytes(b"first")
            original = build.copy_snapshot(src, base / "one")
            os.utime(tile, (1, 1))
            self.assertEqual(original, build.copy_snapshot(src, base / "two"))
            tile.write_bytes(b"other")
            self.assertNotEqual(original, build.copy_snapshot(src, base / "three"))
            self.assertEqual((base / "one/tile").read_bytes(), b"first")
            marker = base / "one/mapterhorn/9/101/204.404"
            marker.parent.mkdir(parents=True)
            marker.touch()
            os.utime(marker, (1, 1))
            dem = build.staged_dem(base / "one")
            self.assertTrue(dem.fetcher.miss_alive(str(marker), "https://tiles.mapterhorn.com/staged"))
            self.assertFalse(dem.fetcher.miss_alive(str(marker.with_name("205.404")), ""))


class SnowgroundBuildTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kernel = Path(os.environ.get("SNOWGROUND_KERNEL", build.KERNEL)).resolve()
        if not cls.kernel.is_file():
            message = f"missing optional snowground_build binary at {cls.kernel}"
            if os.environ.get("BNE_REQUIRE_SNOWGROUND") == "1":
                raise AssertionError(message)
            raise unittest.SkipTest(message)

    def replay(self, key, heights, kernel_heights=None):
        reference = SampledDem(heights)
        dem = SampledDem(heights if kernel_heights is None else kernel_heights)
        result = self.replay_dems(key, reference, dem)
        self.assertEqual(len(dem.calls), 2)  # one sample per encoder invocation
        for la, lo, zoom in reference.calls:
            np.testing.assert_array_equal(la, dem.calls[0][0])
            np.testing.assert_array_equal(lo, dem.calls[0][1])
            self.assertEqual(zoom, dem.calls[0][2])
        return result

    def replay_dems(self, key, reference, dem):
        with tempfile.TemporaryDirectory() as d:
            expected = s1_shard(key, reference, d)
        x, y = key[0] // 16, key[1] // 16
        digest, frame = build.encode_shard(self.kernel, x, y, [key], dem, TEST_ID)
        actual = fast._ef.zstd_unpack(frame, len(expected))
        self.assertEqual(expected, actual, "inflated BSGR differs from production")
        self.assertEqual(digest, hashlib.sha256(actual).hexdigest())
        self.assertEqual((digest, frame), build.encode_shard(self.kernel, x, y, [key], dem, TEST_ID))
        return expected, actual

    def test_exact_replay_and_perturbed_height(self):
        # Two opposed slopes, a flat +75 m tie, a coast, and an interior hole.
        row, col = np.indices((129, 129))
        z = (74.5 + 35 * np.abs(row - 60) + col % 3).astype(np.float32)
        z[:24] = 75
        z[:, :13] = 0
        z[40:53, 65:79] = np.nan
        expected, actual = self.replay((299, 204), z)
        # The original clean-base oracle pinned the v1 header and the same cell body.
        v1 = struct.pack("<4sBBBH", b"BSGR", 1, 18, 12, 1) + expected[HEADER.size:]
        self.assertEqual(hashlib.sha256(v1).hexdigest(),
                         "9d9676c1b3b4213b2ea4a9dc13ad3b4b148bb5025a8bd0e6638c0eba23dd957e")
        land, ims, gibs = pixel_counts(actual)
        self.assertEqual(land, 1)
        self.assertGreater(ims, 100)
        self.assertGreater(gibs, 1000)
        # Change an interior sample only on the kernel side. The relief endpoints
        # stay the same, so a failure must come from retained IMS/GIBS records.
        perturbed = z.copy()
        perturbed[60, 45] += 1500
        with self.assertRaisesRegex(AssertionError, "inflated BSGR differs from production"):
            self.replay((299, 204), z, perturbed)

    def test_sampling_constants(self):
        metadata = build.kernel_metadata(self.kernel)
        constants = metadata["constants"]
        self.assertEqual((constants["RES"], constants["HALO"], constants["SIDE"]),
                         (s1.GROUND_RES, 2 * s1.GROUND_RES, 129))
        with mock.patch.object(build, "HALO", 0.006):
            with self.assertRaisesRegex(ValueError, "sample lattice"):
                build.kernel_metadata(self.kernel)

    def test_kernel_identity_covers_its_sources(self):
        digest = hashlib.sha256()
        for name in ("snowground.rs", "snowobs.rs", "snowobs/bands.rs", "dm.rs", "dm/ops.rs"):
            source = (build.ROOT / "native/earthfast/src" / name).read_bytes()
            digest.update(source.replace(b"\r\n", b"\n") + b"\0")
        self.assertEqual(build.kernel_metadata(self.kernel)["kernel_sha256"], digest.hexdigest())

    def test_land_at_west_edge_pole_and_high_north(self):
        land = np.full((129, 129), 225, np.float32)
        for key in [(0, 204), (720, 0), (600, 40)]:
            with self.subTest(key=key):
                _, actual = self.replay(key, land)
                cells, ims, gibs = pixel_counts(actual)
                self.assertEqual(cells, 1)
                self.assertGreater(gibs, 1000)
                if key[1] != 0:
                    self.assertGreater(ims, 0)

    def test_sea_and_southern_dateline(self):
        sea = np.full((129, 129), 0.5, dtype=np.float32)
        sea[:2] = 4000  # halo alone cannot make this a land cell
        expected, _ = self.replay((0, 719), sea)
        self.assertEqual(pixel_counts(expected), (0, 0, 0))
        expected, _ = self.replay((1439, 719), np.full_like(sea, 225))
        land, ims, gibs = pixel_counts(expected)
        self.assertEqual((land, ims), (1, 0))
        self.assertGreater(gibs, 0)

    @unittest.skipUnless(os.environ.get("SNOWGROUND_PA"), "set SNOWGROUND_PA to the local S1 probe directory")
    def test_pa_cells(self):
        """Replay the production near-ground methods on the frozen P-A terrain at S1 sample centres."""
        source = Path(os.environ["SNOWGROUND_PA"])
        release = None
        if os.getenv("SNOWGROUND_PA_DEM"):
            import dem as terrain
            import netfetch
            temp = tempfile.TemporaryDirectory()
            self.addCleanup(temp.cleanup)
            source_dem = Path(os.environ["SNOWGROUND_PA_DEM"])
            for name in ("builder", "production"):
                build.copy_snapshot(source_dem, Path(temp.name) / name)
            release = build.staged_dem(Path(temp.name) / "builder")
            reference = terrain.Dem(str(Path(temp.name) / "production"), fetcher=netfetch.Fetcher(offline=True))
        places = {}
        for record in json.loads((source / "lines.json").read_text()):
            places.setdefault(record["place"], set()).add(tuple(record["cell"]))
        self.assertEqual(len(places), 15)
        witnesses = {}
        for name, cells in sorted(places.items()):
            if release is None:
                dem = np.load(source / "data" / "dem" / f"{name}_10.npy", allow_pickle=False)
            west, north = min(ci for ci, _ in cells), min(cj for _, cj in cells)
            self.assertEqual(len(cells), 9)
            for ci, cj in sorted(cells):
                with self.subTest(place=name, cell=(ci, cj)):
                    if release is not None:
                        expected, _ = self.replay_dems((ci, cj), reference, release)
                        witnesses.setdefault((ci, cj), pixel_counts(expected))
                        continue
                    # Probe margin .020°, S1 margin .004°. Average the four .001°
                    # samples around each .002° centre before giving S1 and J3 the grid.
                    row, col = 16 + 250 * (cj - north), 16 + 250 * (ci - west)
                    square = dem[row:row + 258, col:col + 258].reshape(129, 2, 129, 2)
                    heights = square.mean((1, 3), dtype=np.float64).astype(np.float32)
                    expected, _ = self.replay((ci, cj), heights)
                    witnesses.setdefault((ci, cj), pixel_counts(expected))
        self.assertEqual(len(witnesses), 128)
        land, ims, gibs = map(sum, zip(*witnesses.values()))
        if release is None:
            self.assertEqual((land, ims, gibs), (128, 93982, 414335))
        else:
            self.assertGreater(land, 100)
            self.assertGreater(min(ims, gibs), 10000)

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
            out = Path(d)
            identity = build.release_identity(build.kernel_metadata(self.kernel), "ab" * 32)
            ground_id = identity["ground_id"]
            with build.release_writer(out) as root:
                build.build_shards(self.kernel, root, [(18, 12)], dem, identity)
                path = out / "snowground/v2/18/12.bsg"
                manifest = path.parents[1] / "manifest.json"
                if os.name == "posix":
                    self.assertEqual(path.stat().st_mode & 0o777, 0o644)
                frame = path.read_bytes()
                expected = HEADER.pack(b"BSGR", 2, 18, 12, 2, bytes.fromhex(ground_id))
                for key in keys:
                    expected += s1_shard(key, SampledDem(land), d)[HEADER.size:]
                self.assertEqual(expected, fast._ef.zstd_unpack(frame, len(expected)))
                recorded = json.loads(manifest.read_bytes())
                self.assertEqual(recorded.pop("inflated_sha256"), {"18/12.bsg": hashlib.sha256(expected).hexdigest()})
                self.assertEqual(recorded, identity)
                before = manifest.read_bytes()
                dem.fail = True
                with self.assertRaisesRegex(OSError, "missing DEM tile"):
                    build.build_shards(self.kernel, root, [(18, 12)], dem, identity)
                dem.fail = False
                land.fill(375)
                with self.assertRaisesRegex(ValueError, "rebuilt inflated payload differs"):
                    build.build_shards(self.kernel, root, [(18, 12)], dem, identity)
                self.assertEqual(frame, path.read_bytes())
                self.assertEqual(manifest.read_bytes(), before)

    def test_invalid_shard_input_has_no_output(self):
        cell = struct.pack("<HH", 299, 204) + bytes(129 * 129 * 4)
        for payload in (b"", b"\x02\0" + 2 * cell, b"\x01\0" + cell[:-1], b"\0\0extra",
                        b"\x01\0" + struct.pack("<HH", 0, 0)):
            with self.subTest(length=len(payload)):
                p = subprocess.run([self.kernel, "18", "12"], input=bytes.fromhex(TEST_ID) + payload, capture_output=True)
                self.assertNotEqual(p.returncode, 0)
                self.assertEqual(p.stdout, b"")


if __name__ == "__main__":
    unittest.main()
