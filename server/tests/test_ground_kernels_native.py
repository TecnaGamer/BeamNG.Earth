"""The ground layers', photos' and terrain packs' kernels (PR #2132) beside what the server's Python gained since that port
was made: each case of the first class fails with the port's own side of the merge. The second holds the kernels to the
Python they replaced (kept here as the reference)."""
import inspect
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bc7  # noqa: E402
import bgsigns  # noqa: E402
import climate  # noqa: E402
import cliffcolors  # noqa: E402
import imagery  # noqa: E402
import maptiles  # noqa: E402
import pitches  # noqa: E402
import prewarm  # noqa: E402
import surface as sf  # noqa: E402
import terraincache  # noqa: E402
import terrainprefill  # noqa: E402
import terraintex  # noqa: E402


class Feats:
    """Polygons (one outer ring each, lon / lat) with their attribute columns."""

    def __init__(self, rings, **attrs):
        self.rings, self.kind = rings, np.full(len(rings), 3, np.uint8)
        self.attrs = {k: np.array(v, dtype=object) for k, v in attrs.items()}

    def __len__(self):
        return len(self.rings)

    def parts(self, i):
        return [[np.asarray(self.rings[i], np.float64)]]


def grid(lat0, lon0, n=64, step=1e-5):
    return np.meshgrid(lat0 + np.arange(n) * step, lon0 + np.arange(n) * step, indexing="ij")


def square(lat0, lon0, a, b, step=1e-5):
    """The ring round the samples a..b of grid(lat0, lon0) on both axes."""
    lo, hi = a * step, b * step
    return [(lon0 + x, lat0 + y) for x, y in ((lo, lo), (hi, lo), (hi, hi), (lo, hi), (lo, lo))]


class KeptBesideThePort(unittest.TestCase):
    def test_a_block_photo_is_written(self):
        """terraincache.write_photo packs its JPEG and PNG headers with struct."""
        rgb = np.random.default_rng(1).integers(0, 256, (1024, 1024, 3), np.uint8)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "photo.png")
            with open(path, "wb") as f:
                terraincache.write_photo(f, rgb)
            with Image.open(path) as im:
                self.assertEqual(im.size, (1024, 1024))
                im.load()

    def test_new_zealands_scrub_is_bush(self):
        n = 12
        x = np.tile(np.arange(n) * 2.0, (n, 1))
        scrub = np.full((n, n), sf.SHRUB_CLASS, np.uint8)
        nz = (np.full((n, n), -43.0), np.full((n, n), 171.0))
        for deg, want in ((0.0, sf.BUSH), (40.0, sf.BUSH), (49.0, sf.BUSH), (52.0, sf.ROCK)):
            self.assertTrue((sf.classify(scrub, x * np.tan(np.radians(deg)), 2.0, *nz) == want).all(), deg)
        self.assertTrue((scrub == sf.SHRUB_CLASS).all(), "the caller's classes stay")
        flat = np.zeros((n, n))
        dusty = sf.classify(scrub, flat, 2.0)
        self.assertNotIn(sf.BUSH, dusty)
        self.assertTrue((sf.classify(scrub, flat, 2.0, nz[0], np.full((n, n), 151.0)) == dusty).all(), "elsewhere")
        lon = nz[1].copy()                      # a block over the box's edge: each sample by its own position
        lon[:, :5] = sf.NZ_BOX[1] - 0.001
        out = sf.classify(scrub, flat, 2.0, nz[0], lon)
        self.assertTrue((out[:, :5] == dusty[0, 0]).all() and (out[:, 5:] == sf.BUSH).all())

    def test_the_masks_helpers_have_their_other_callers(self):
        """maptiles' black holes and cliffcolors' white margins use imagery._box_any and _dilate."""
        a = np.zeros((40, 50), bool)
        a[5:21, 10:26] = True
        a[30:33, 2:40] = True
        got = imagery._box_any(a, 16)
        self.assertTrue(got[5:21, 10:26].all() and got.sum() == 256)
        self.assertEqual(int(imagery._dilate(got, 2).sum()), 400)
        for mod in (maptiles, cliffcolors):
            for name in ("_box_any", "_dilate"):
                self.assertIn(f"._{name[1:]}(", inspect.getsource(mod), "still a caller: else drop the helper")

    def test_pitches_after_golf(self):
        """A turf pitch is a fairway and a paved court asphalt, over the golf course they lie on."""
        lat0, lon0 = 49.29, -122.78
        lat, lon = grid(lat0, lon0)
        f = Feats([square(lat0, lon0, 2, 60), square(lat0, lon0, 10, 24), square(lat0, lon0, 34, 48)],
                  **{"class": [sf.GOLF_ROUGH_CLASSES[0], "pitch", "pitch"], "subtype": ["golf", "", ""],
                     "tags": [None, '{"sport": "soccer"}', '{"sport": "tennis"}'], "surface": [None, "grass", None]})
        idx = np.full(lat.shape, sf.LOOSE, np.uint8)
        with mock.patch.object(pitches, "ON", True):        # (BNE_PITCHES, off by default)
            out = sf.paint_golf(idx, lat, lon, [None, f])
        self.assertEqual([int(out[k, k]) for k in (6, 16, 40, 62)],
                         [sf.GOLF_ROUGH, sf.GOLF_FAIRWAY, sf.ASPHALT, sf.LOOSE])
        self.assertTrue((idx == sf.LOOSE).all(), "the caller's layer stays")

    def test_bulgarian_signs_are_prewarmed(self):
        asked = []

        class Kernel:
            @staticmethod
            def prewarm_materials(common, roadmesh, shared, extra, plain, plazas):
                asked.append(plain)
                return [], []
        with mock.patch.object(prewarm, "_native", lambda: Kernel):
            prewarm.materials()
            prewarm.road_materials()
        self.assertTrue(any(t is bgsigns.MATERIALS for t in asked[0][0]))
        self.assertIsNone(asked[1], "not in the roads' other vertex format")

    def test_no_wait_under_the_encoder(self):
        """The prefill's pace and hold run between kernel calls, never inside one (test_exit_network.py's rule)."""
        img = np.zeros((4096, 64, 4), np.uint8)
        depth, seen = [0], []

        def encode(band):
            depth[0] += 1
            try:
                return bytes(band.shape[0] // 4 * band.shape[1] // 4 * 16)
            finally:
                depth[0] -= 1
        with mock.patch.object(terrainprefill.bc7, "encode", encode), \
                mock.patch.object(terrainprefill.pacer, "hold", lambda *a: seen.append(depth[0])):
            self.assertEqual(len(terrainprefill.encode_paced(img)), 4096 * 64)
        self.assertGreater(len(seen), 1)
        self.assertEqual(set(seen), {0})


def ref_paint(idx, lat, lon, rings, material):
    h, w = idx.shape
    to_px, im = sf.grid_affine(lat, lon), Image.new("L", (idx.shape[1], idx.shape[0]), 0)
    for ring in rings:
        ring = np.asarray(ring, np.float64)
        c, r = to_px(ring[:, 0], ring[:, 1])
        if not (c.max() < 0 or c.min() > w or r.max() < 0 or r.min() > h):
            ImageDraw.Draw(im).polygon(list(zip(c.tolist(), r.tolist())), fill=255)
    return np.where(np.asarray(im) > 0, np.uint8(material), idx)


def ref_nodata(rgb):
    m = imagery._box_any(rgb.max(axis=2) <= imagery.NODATA_MAX, imagery.NODATA_BLOCK)
    return imagery._dilate(m, imagery.NODATA_EDGE) if m.any() else None


def ref_layer(rgb, kind):
    a = np.asarray(rgb, np.float64) / 255.0
    if kind == "luma_ao":
        y = a[..., 0] * 0.2126 + a[..., 1] * 0.7152 + a[..., 2] * 0.0722
        t0 = np.clip(y / max(float(np.percentile(y, 95)), 1e-6), 0.0, 1.0)
    else:
        t0 = 1.0 - a[..., 0] / 2.0 if kind == "spec_rough" else a[..., 0]
    base = 251 / 255 if kind in ("ao", "luma_ao") else 240 / 255
    v = np.clip(0.5 + (t0 - base) / 2.0, 0.0, 1.0).astype(np.float32)
    v = np.asarray(Image.fromarray(v, "F").resize((terraintex.SIZE,) * 2, Image.BILINEAR), np.float32)
    return np.clip(np.floor(v.astype(np.float64) * 255.0 + 0.5), 0, 255).astype(np.uint8)


class SameAsThePython(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(2132)

    def test_polygons(self):
        lat, lon = grid(-43.5, 172.6, 96)
        idx = self.rng.integers(0, 20, lat.shape, np.uint8)
        for _ in range(40):
            rings = [np.column_stack([172.6 + self.rng.uniform(-3e-4, 1.3e-3, k), -43.5 + self.rng.uniform(-3e-4, 1.3e-3, k)])
                     for k in self.rng.integers(3, 12, 3)]
            got = sf._paint(idx, lat, lon, [Feats(rings)], lambda f: np.ones(len(f), bool), 7)
            np.testing.assert_array_equal(got, ref_paint(idx, lat, lon, rings, 7))
        self.assertIs(sf._paint(idx, lat, lon, [Feats([square(10.0, 10.0, 0, 5)])], lambda f: np.ones(1, bool), 7), idx)

    def test_nodata_mask(self):
        for k in range(60):
            a = self.rng.integers(0, 200, (96, 128, 3), np.uint8)
            for y, x, h, w in self.rng.integers(0, 80, (4, 4)):
                a[y:y + h, x:x + w] = self.rng.integers(0, imagery.NODATA_MAX + 1)
            got, want = imagery.nodata_mask(a), ref_nodata(a)
            self.assertEqual(got is None, want is None, k)
            if want is not None:
                np.testing.assert_array_equal(got, want)

    def test_detail_maps(self):
        rgb = self.rng.integers(0, 256, (37, 41, 3), np.uint8)
        for kind in ("rough", "ao", "spec_rough", "luma_ao"):
            np.testing.assert_array_equal(terraintex.layer_data(rgb, kind), ref_layer(rgb, kind), kind)

    def test_cliff_cells(self):
        lat, lon = self.rng.uniform(-60, 75, 400), self.rng.uniform(-180, 180, 400)
        kr, kc = np.floor((90 - lat) / climate.RES).astype(int), np.floor((lon + 180) / climate.RES).astype(int)
        want = [climate.koppen_at(90 - (k // 3600 + .5) * climate.RES, (k % 3600 + .5) * climate.RES - 180)
                for k in (kr * 3600 + kc).tolist()]
        self.assertEqual(climate.cliff_cells(lat, lon).tolist(), want)

    def test_terrain_keys(self):
        """XXH64's published values; the pack's and the photo's names from it."""
        self.assertEqual(terraincache.xxh64(b""), 0xEF46DB3751D8E999)
        self.assertEqual(terraincache.xxh64(b"abc"), 0x44BC2CF5AD770999)
        self.assertEqual(terraincache.base_key("/a/b.png", "/c.png"),
                         f"{terraincache.xxh64(b'/a/b.png' * 3 + b'/c.png'):016x}")
        self.assertEqual(terrainprefill.key(["/a", "/b", "/c", "/d"]), f"{terraincache.xxh64(b'/a/b/c/d'):016x}")

    def test_a_dds_is_its_header_and_its_levels(self):
        img = self.rng.integers(0, 256, (64, 64, 4), np.uint8)
        with mock.patch.object(bc7, "_encode_gpu", lambda chain: None):
            got = bc7.dds(img)
        chain = bc7.mips(img)
        self.assertEqual(got, bc7.header(64, 64, len(chain)) + b"".join(bc7.encode(m) for m in chain))


if __name__ == "__main__":
    unittest.main()
