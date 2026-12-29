"""nzortho.py: LINZ's aerial photos as an imagery source. Offline: the grid is checked against the tile footprints LINZ
published (read from their STAC items on 2026-12-21), the pixels against synthetic WebP GeoTIFFs written here."""
import contextlib
import gzip
import importlib.util
import io
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import types
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import areas  # noqa: E402
import bcproj  # noqa: E402
import blockworker  # noqa: E402
import cog  # noqa: E402
import earthd  # noqa: E402
import farfield  # noqa: E402
import imagery  # noqa: E402
import missindex  # noqa: E402
import netfetch  # noqa: E402
import nzortho  # noqa: E402
import rangeread  # noqa: E402
import revisit  # noqa: E402

# (sheet, scale, row, column, NZTM box) of tiles in 7 flights, boxes from the corners of LINZ's own item geometry
# (projected, rounded to the metre); sheets W, L, V, N come after the letters I and O the grid skips
TILES = (
    ("BW22", 1000, 28, 40, (1534720, 5205840, 1535200, 5206560)),
    ("BL34", 5000, 10, 3, (1808800, 5550000, 1811200, 5553600)),
    ("AZ34", 5000, 8, 8, (1820800, 5953200, 1823200, 5956800)),
    ("BV21", 10000, 5, 5, (1511200, 5226000, 1516000, 5233200)),
    ("AY30", 1000, 48, 43, (1728160, 5983440, 1728640, 5984160)),
    ("BN28", 2000, 21, 11, (1669600, 5483760, 1670560, 5485200)),
    ("AX33", 10000, 5, 2, (1784800, 6018000, 1789600, 6025200)),
    ("BC40", 2000, 24, 22, (1968160, 5839440, 1969120, 5840880)),
)


class GridTest(unittest.TestCase):
    def test_tile_boxes_are_lincs_footprints(self):
        for sheet, scale, row, col, box in TILES:
            self.assertEqual(tuple(int(v) for v in nzortho.tile_box(sheet, scale, row, col)), box, (sheet, scale))

    def test_names(self):
        self.assertEqual(nzortho.tile_name("BL38", 1000, 27, 8), "BL38_1000_2708")
        self.assertEqual(nzortho.tile_name("BC35", 5000, 7, 10), "BC35_5000_0710")
        self.assertEqual(nzortho.tile_name("AX33", 10000, 4, 2), "AX33_10000_0402")
        self.assertEqual(nzortho.tile_name("BW22", 500, 49, 84), "BW22_500_049084")

    def test_tile_at_finds_the_tile_a_point_is_in(self):
        for sheet, scale, row, col, box in TILES:
            e, n = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            self.assertEqual(nzortho.tile_at(scale, e, n), (sheet, row, col))
            self.assertEqual(nzortho.tile_at(scale, box[0] + 0.01, box[3] - 0.01), (sheet, row, col))
        self.assertIsNone(nzortho.tile_at(1000, 900000.0, 5500000.0))            # west of the grid

    def test_projection_puts_lincs_corners_on_the_tile_box(self):
        # BK37_1000_4939's corners as LINZ published them (lon, lat); NZTM2000, so within the datum's metre
        ring = [(176.437282, -39.8121246), (176.437605, -39.8186002), (176.4432033, -39.818434),
                (176.4428798, -39.8119585)]
        x0, y0, x1, y1 = nzortho.tile_box("BK37", 1000, 49, 39)
        corners = [(x0, y0), (x0, y1), (x1, y0), (x1, y1)]
        for lon, lat in ring:
            e, n = bcproj.forward(2193, lat, lon)
            self.assertLess(min(math.hypot(float(e) - cx, float(n) - cy) for cx, cy in corners), 1.0)


def _webp_tiff(rgba, tile=64, tile_box=None):
    """A tiled RGBA TIFF of WebP blocks (compression 50001, as LINZ's), georeferenced in NZTM with tile_box's corner
    and a 1 m pixel."""
    h, w = rgba.shape[:2]
    blobs = []
    for ty in range(-(-h // tile)):
        for tx in range(-(-w // tile)):
            t = np.zeros((tile, tile, 4), np.uint8)
            part = rgba[ty * tile:(ty + 1) * tile, tx * tile:(tx + 1) * tile]
            t[:part.shape[0], :part.shape[1]] = part
            buf = io.BytesIO()
            Image.fromarray(t, "RGBA").save(buf, "WEBP", lossless=True, exact=True)
            blobs.append(buf.getvalue())
    entries = [(256, 4, [w]), (257, 4, [h]), (258, 3, [8, 8, 8, 8]), (259, 3, [50001]), (262, 3, [2]), (277, 3, [4]),
               (284, 3, [1]), (322, 3, [tile]), (323, 3, [tile]), (324, 4, [0] * len(blobs)),
               (325, 4, [len(b) for b in blobs]), (338, 3, [2]), (339, 3, [1, 1, 1, 1]),
               (33550, 12, [1.0, 1.0, 0.0]), (33922, 12, [0.0, 0.0, 0.0, float(tile_box[0]), float(tile_box[3]), 0.0]),
               (34735, 3, [1, 1, 0, 3, 1024, 0, 1, 1, 1025, 0, 1, 1, 3072, 0, 1, 2193])]
    entries.sort(key=lambda e: e[0])
    fmt = {3: "H", 4: "I", 12: "d"}
    head_len = 8 + 2 + 12 * len(entries) + 4
    packed = lambda t, v: struct.pack("<" + fmt[t] * len(v), *v)           # noqa: E731
    extra_len = sum(len(packed(t, v)) for _, t, v in entries if len(packed(t, v)) > 4)
    pos, offs = head_len + extra_len, []
    for b in blobs:
        offs.append(pos)
        pos += len(b)
    body, extra, cur = struct.pack("<H", len(entries)), b"", head_len
    for tag, typ, vals in entries:
        vals = offs if tag == 324 else vals
        vb = packed(typ, vals)
        if len(vb) <= 4:
            body += struct.pack("<HHI", tag, typ, len(vals)) + vb.ljust(4, b"\0")
        else:
            body += struct.pack("<HHII", tag, typ, len(vals), cur)
            extra += vb
            cur += len(vb)
    return b"II" + struct.pack("<HI", 42, 8) + body + struct.pack("<I", 0) + extra + b"".join(blobs)


def _index(path, flights):
    with gzip.open(path, "wt") as f:
        json.dump({"version": nzortho.INDEX_VERSION, "flights": flights}, f)


def _bits(key, tiles):
    scale = int(key.split("_")[1])
    side = nzortho.SCALES[scale]
    bits = bytearray((side * side + 7) // 8)
    for row, col in tiles:
        k = (row - 1) * side + (col - 1)
        bits[k >> 3] |= 1 << (k & 7)
    return bits


def _flight(p, year, gsd, sheet="BL38", scale=1000, row=27, col=8):
    side = nzortho.SCALES[scale]
    bits = bytearray((side * side + 7) // 8)
    k = (row - 1) * side + (col - 1)
    bits[k >> 3] |= 1 << (k & 7)
    return {"p": p, "t": p, "y": year, "e": year, "r": gsd, "n": 1, "c": "webp", "b": 4, "o": 0,
            "s": {f"{sheet}_{scale}": bits.hex()}}


class Bucket:
    """LINZ's bucket as a netfetch transport: {file key: bytes}, range requests only. late(n): the s the n-th request
    takes; fail: an exception every request raises."""

    def __init__(self, files, late=None, fail=None):
        self.files, self.late, self.fail = dict(files), late, fail
        self.asked, self.timeouts = [], []          # (key, range), the timeout of each request
        self.now = self.most = 0                    # requests under way: now, at most
        self.lock = threading.Lock()

    def request(self, url, headers, timeout):
        key = url[len(nzortho.BASE_URL):]
        with self.lock:
            n = len(self.asked)
            self.asked.append((key, headers["Range"]))
            self.timeouts.append(timeout)
            self.now += 1
            self.most = max(self.most, self.now)
        try:
            if self.fail is not None:
                raise self.fail
            if self.late is not None:
                time.sleep(self.late(n))
            data = self.files.get(key)
            if data is None:
                return 404, {}, b""
            a, b = (int(v) for v in headers["Range"][len("bytes="):].split("-"))
            b = min(b, len(data) - 1)
            return 206, {"Content-Range": f"bytes {a}-{b}/{len(data)}"}, data[a:b + 1]
        finally:
            with self.lock:
                self.now -= 1


def _key(flight, name):
    return f"{flight}/rgb/2193/{name}.tiff"


def _photos(tmp, flights, files, folder="src", **kw):
    """(NZOrtho, Bucket) of made-up flights: files {(flight, tile name): bytes}; the host's own policy without its rate."""
    path = os.path.join(tmp, "i.json.gz")
    _index(path, flights)
    bucket = Bucket({_key(*k): v for k, v in files.items()}, **kw)
    pol = {nzortho.HOST: replace(netfetch.POLICIES[nzortho.HOST], rate=1e9, burst=1e9)}
    net = netfetch.Fetcher(transport=bucket, sleep=lambda s: None, policies=pol)
    return nzortho.NZOrtho(os.path.join(tmp, folder), net, index_path=path), bucket


LAT, LON = -39.996, 176.555                      # Waipukurau: tile BL38_1000_2708
BOX = nzortho.tile_box("BL38", 1000, 27, 8)


class WebPCogTest(unittest.TestCase):
    def test_blocks_decode_with_alpha(self):
        a = np.zeros((100, 130, 4), np.uint8)
        a[..., :3] = np.arange(130, dtype=np.uint8)[None, :, None] * np.array([1, 2, 0], np.uint8)
        a[..., 3] = 255
        a[:, 65:, 3] = 0                                    # the flight ends here
        c = cog.Cog(rangeread.MemoryRange(_webp_tiff(a, tile_box=BOX)))
        self.assertEqual((c.compression, c.bands, c.epsg), ("webp", 4, 2193))
        np.testing.assert_array_equal(c.read_window(10, 5, 40, 30, alpha=True), a[5:35, 10:50])
        self.assertEqual(c.read_window(10, 5, 40, 30).shape, (30, 40, 3))          # (RGB unless asked)
        out = c.read_window(120, 90, 30, 30, alpha=True)                            # past the image: not there
        self.assertEqual(int(out[20:, :, 3].max()), 0)

    def test_opaque_block_without_an_alpha_chunk(self):
        t = np.full((64, 64, 3), (9, 99, 199), np.uint8)
        buf = io.BytesIO()
        Image.fromarray(t, "RGB").save(buf, "WEBP", lossless=True)       # (GDAL writes RGB when nothing is transparent)
        rgba = np.zeros((64, 64, 4), np.uint8)
        c = cog.Cog(rangeread.MemoryRange(_webp_tiff(rgba, tile_box=BOX)))
        self.assertEqual(c._decode(buf.getvalue()).shape, (64, 64, 4))
        self.assertEqual(c._decode(buf.getvalue())[0, 0].tolist(), [9, 99, 199, 255])

    def test_only_a_webp_of_the_tile_size_is_decoded(self):
        c = cog.Cog(rangeread.MemoryRange(_webp_tiff(np.zeros((64, 64, 4), np.uint8), tile_box=BOX)))
        for size, form in (((64, 64), "PNG"), ((65, 64), "WEBP"), ((64, 32), "WEBP"), ((4096, 4096), "WEBP")):
            buf = io.BytesIO()
            Image.new("RGB", size).save(buf, form)
            with self.assertRaises(cog.CogError, msg=(size, form)):
                c._decode(buf.getvalue())


class RenderTest(unittest.TestCase):
    def make(self, tmp, flights, files):
        return _photos(tmp, flights, files)[0]

    def test_newest_flight_where_it_has_photo_the_older_where_it_has_none(self):
        h, w = 720, 480
        new = np.zeros((h, w, 4), np.uint8)
        new[..., :3] = (200, 30, 30)
        new[..., 3] = 255
        new[:, :240, 3] = 0                                 # the newer flight has nothing on the west half
        old = np.zeros((h, w, 4), np.uint8)
        old[..., :3] = (30, 30, 200)
        old[..., 3] = 255
        name = nzortho.tile_name("BL38", 1000, 27, 8)
        with tempfile.TemporaryDirectory() as tmp:
            no = self.make(tmp, [_flight("a/old_2015_0.5m", 2015, 0.5), _flight("a/new_2024_0.1m", 2024, 0.1)],
                           {("a/old_2015_0.5m", name): _webp_tiff(old, 256, BOX),
                            ("a/new_2024_0.1m", name): _webp_tiff(new, 256, BOX)})
            self.assertEqual([f.path for f in no.flights()], ["a/new_2024_0.1m", "a/old_2015_0.5m"])
            z = 19
            n = 2 ** z
            x0 = int((LON + 180) / 360 * n)
            y = int((1 - math.asinh(math.tan(math.radians(LAT))) / math.pi) / 2 * n)
            seen = {}
            for x in range(x0 - 40, x0 + 40):
                e = bcproj.forward(2193, LAT, -180 + np.array([x, x + 1]) / n * 360)[0]      # the tile's west and east
                if BOX[0] + 10 <= e[0] and e[1] <= BOX[0] + 230:
                    seen["west"] = x
                elif BOX[0] + 250 <= e[0] and e[1] <= BOX[2] - 10:
                    seen["east"] = x
            self.assertEqual(set(seen), {"west", "east"})
            for half, colour in (("west", (30, 30, 200)), ("east", (200, 30, 30))):
                rgb, ok = no.render(imagery.mercator_bbox(z, seen[half], y), 32)
                self.assertTrue(ok.all(), half)
                self.assertLess(float(np.abs(rgb.reshape(-1, 3).mean(axis=0) - np.array(colour)).max()), 3, half)

    def test_older_flight_fills_where_the_newer_is_transparent(self):
        h, w = 720, 480
        new = np.zeros((h, w, 4), np.uint8)                  # alpha 0 everywhere: no photo
        old = np.zeros((h, w, 4), np.uint8)
        old[..., :3] = (30, 30, 200)
        old[..., 3] = 255
        name = nzortho.tile_name("BL38", 1000, 27, 8)
        with tempfile.TemporaryDirectory() as tmp:
            no = self.make(tmp, [_flight("a/old_2015_0.5m", 2015, 0.5), _flight("a/new_2024_0.1m", 2024, 0.1)],
                           {("a/old_2015_0.5m", name): _webp_tiff(old, 256, BOX),
                            ("a/new_2024_0.1m", name): _webp_tiff(new, 256, BOX)})
            z, n = 17, 2 ** 17
            x = int((LON + 180) / 360 * n)
            y = int((1 - math.asinh(math.tan(math.radians(LAT))) / math.pi) / 2 * n)
            rgb, ok = no.render(imagery.mercator_bbox(z, x, y), 64)
            self.assertTrue(ok.any())
            self.assertLess(float(np.abs(rgb[ok].mean(axis=0) - np.array([30, 30, 200])).max()), 3)

    def test_no_gaps_along_the_edge_between_two_tiles(self):
        """Two tiles of one flight side by side: the texels along their common edge come from one of them (a strip of
        gaps ran along every tile edge when a texel needed all four of its boxes inside one image)."""
        a = np.zeros((720, 480, 4), np.uint8)
        a[..., :3] = (200, 30, 30)
        a[..., 3] = 255
        b = a.copy()
        b[..., :3] = (30, 200, 30)
        boxb = nzortho.tile_box("BL38", 1000, 27, 9)
        f = _flight("a/f_2024_0.1m", 2024, 0.1)
        f["s"]["BL38_1000"] = (lambda bits: bits.hex())(_bits("BL38_1000", [(27, 8), (27, 9)]))
        with tempfile.TemporaryDirectory() as tmp:
            no = self.make(tmp, [f], {("a/f_2024_0.1m", nzortho.tile_name("BL38", 1000, 27, 8)): _webp_tiff(a, 256, BOX),
                                      ("a/f_2024_0.1m", nzortho.tile_name("BL38", 1000, 27, 9)): _webp_tiff(b, 256, boxb)})
            z = 19
            n = 2 ** z
            x0 = int((LON + 180) / 360 * n)
            y = int((1 - math.asinh(math.tan(math.radians(LAT))) / math.pi) / 2 * n)
            both = 0
            for x in range(x0 - 60, x0 + 60):
                e = bcproj.forward(2193, LAT, -180 + np.array([x, x + 1]) / n * 360)[0]
                if e[0] < BOX[2] < e[1] and BOX[0] < e[0] and e[1] < boxb[2]:       # the tile the edge runs through
                    rgb, ok = no.render(imagery.mercator_bbox(z, x, y), 64)
                    self.assertTrue(ok.all(), "gap along the tile edge")
                    cols = {tuple(c) for c in rgb.reshape(-1, 3).tolist()}
                    self.assertTrue((200, 30, 30) in cols and (30, 200, 30) in cols)
                    both += 1
            self.assertEqual(both, 1)

    def test_nothing_outside_the_flights_or_the_country(self):
        name = nzortho.tile_name("BL38", 1000, 27, 8)
        a = np.zeros((720, 480, 4), np.uint8)
        a[..., 3] = 255
        with tempfile.TemporaryDirectory() as tmp:
            no = self.make(tmp, [_flight("a/f_2024_0.1m", 2024, 0.1)], {("a/f_2024_0.1m", name): _webp_tiff(a, 256, BOX)})
            self.assertEqual(no.render(imagery.mercator_bbox(17, 100, 100), 64), (None, None))       # (the Atlantic)
            n = 2 ** 17
            x = int((176.40 + 180) / 360 * n)                # a tile of the same country with no flight tile
            y = int((1 - math.asinh(math.tan(math.radians(-39.9))) / math.pi) / 2 * n)
            self.assertEqual(no.render(imagery.mercator_bbox(17, x, y), 64), (None, None))

    def test_a_damaged_file_hands_over_to_the_older_flight(self):
        name = nzortho.tile_name("BL38", 1000, 27, 8)
        a = np.zeros((720, 480, 4), np.uint8)
        a[...] = (50, 120, 200, 255)
        with tempfile.TemporaryDirectory() as tmp:
            no, bucket = _photos(tmp, [_flight("a/new_2024_0.1m", 2024, 0.1), _flight("a/old_2015_0.1m", 2015, 0.1)],
                                 {("a/new_2024_0.1m", name): b"not a TIFF" * 50,
                                  ("a/old_2015_0.1m", name): _webp_tiff(a, 256, BOX)})
            box = _inside(19)
            for _ in range(2):
                rgb, ok = no.render(box, 32)
                self.assertTrue(ok.all())
                self.assertLess(np.abs(rgb.astype(int) - (50, 120, 200)).max(), 12)
            self.assertEqual([k for k, _ in bucket.asked].count(_key("a/new_2024_0.1m", name)), 2)     # (once more)

    def test_a_missing_index_is_off(self):
        no = nzortho.NZOrtho(None, None, index_path="/nonexistent/index.json.gz")
        self.assertEqual(no.flights(), [])
        self.assertEqual(no.render(imagery.mercator_bbox(17, 1, 1), 64), (None, None))


def _tile_inside(z, box=BOX):
    """A tile (z, x, y) that lies wholly inside an NZTM box, near (LAT, LON)."""
    n = 2 ** z
    x0, y0 = int((LON + 180) / 360 * n), int((1 - math.asinh(math.tan(math.radians(LAT))) / math.pi) / 2 * n)
    for d in range(400):
        x, y = x0 + d % 20 // 2 * (-1) ** d, y0 + d // 20 // 2 * (-1) ** (d // 20)
        b = imagery.mercator_bbox(z, x, y)
        lat = [math.degrees(math.atan(math.sinh(v / nzortho.EARTH_R))) for v in (b[1], b[1], b[3], b[3])]
        lon = [math.degrees(v / nzortho.EARTH_R) for v in (b[0], b[2], b[0], b[2])]
        e, n_ = bcproj.forward(2193, np.array(lat), np.array(lon))
        if box[0] < e.min() and e.max() < box[2] and box[1] < n_.min() and n_.max() < box[3]:
            return z, x, y
    raise AssertionError("no such tile")


def _inside(z, box=BOX):
    return imagery.mercator_bbox(*_tile_inside(z, box))


PARENT = (15, *(int(v) for v in ((LON + 180) / 360 * 2 ** 15,
                                 (1 - math.asinh(math.tan(math.radians(LAT))) / math.pi) / 2 * 2 ** 15)))


class ReadsTest(unittest.TestCase):
    """An export parent over several tiles of noise (each ~1 MB: a header and blocks of their own)."""

    @classmethod
    def setUpClass(cls):
        b = imagery.mercator_bbox(*PARENT)
        lat = [math.degrees(math.atan(math.sinh(v / nzortho.EARTH_R))) for v in (b[1], b[1], b[3], b[3])]
        lon = [math.degrees(v / nzortho.EARTH_R) for v in (b[0], b[2], b[0], b[2])]
        e, n = bcproj.forward(2193, np.array(lat), np.array(lon))
        tiles = [t for t in nzortho.NZOrtho._tiles_under(e.min(), n.min(), e.max(), n.max()) if t[0] == 1000]
        rng = np.random.default_rng(3)
        cls.flights = [_flight("a/f_2024_0.1m", 2024, 0.1)]
        cls.flights[0]["s"] = {}
        cls.files = {}
        for _, sheet, row, col in tiles:
            a = rng.integers(20, 235, (720, 480, 4)).astype(np.uint8)
            a[..., 3] = 255
            box = nzortho.tile_box(sheet, 1000, row, col)
            cls.files[("a/f_2024_0.1m", nzortho.tile_name(sheet, 1000, row, col))] = _webp_tiff(a, 256, box)
            k = f"{sheet}_1000"
            cls.flights[0]["s"].setdefault(k, []).append((row, col))
        cls.flights[0]["s"] = {k: _bits(k, v).hex() for k, v in cls.flights[0]["s"].items()}

    def render(self, kind="demand", **kw):
        with tempfile.TemporaryDirectory() as tmp:
            no, bucket = _photos(tmp, self.flights, self.files, **kw)
            rgb, ok = no.render(imagery.mercator_bbox(*PARENT), 1024, kind=kind)
        return rgb, ok, bucket

    def test_reads_go_out_together_and_the_picture_is_the_same(self):
        """One read at a time, or several whose answers come back in any order: the same picture and the same reads."""
        self.assertGreaterEqual(len(self.files), 4)
        with mock.patch.object(nzortho, "PARALLEL", 1):
            ref, ref_ok, one = self.render(late=lambda n: 0.0)
        self.assertEqual(one.most, 1)
        self.assertTrue(ref_ok.all())
        self.assertGreater(len(one.asked), len(self.files) + 3)
        for late in (lambda n: 0.02, lambda n: 0.03 if n % 3 == 0 else 0.002, lambda n: 0.002 * (13 - n % 13)):
            rgb, ok, bucket = self.render(late=late)
            np.testing.assert_array_equal(rgb, ref)
            np.testing.assert_array_equal(ok, ref_ok)
            self.assertEqual(sorted(bucket.asked), sorted(one.asked))
            self.assertGreater(bucket.most, 1)
            self.assertLessEqual(bucket.most, netfetch.POLICIES[nzortho.HOST].max_conc)

    def test_downloads_ahead_leave_slots_and_keep_their_kind(self):
        limit = netfetch.POLICIES[nzortho.HOST].max_conc
        self.assertLess(nzortho.PARALLEL_BEHIND, limit)
        self.assertLess(nzortho.PARALLEL_SAVED * areas.LINZ_RENDERS, limit)     # (a saved area's pictures together)
        for kind in ("prefetch", "predownload", "demand", "urgent"):
            kinds, real = [], netfetch.Fetcher.get

            def get(net, url, **kw):
                kinds.append(kw.get("kind", "demand"))
                return real(net, url, **kw)
            with mock.patch.object(netfetch.Fetcher, "get", get):
                _, _, bucket = self.render(kind, late=lambda n: 0.01)
            self.assertEqual(set(kinds), {kind})
            self.assertEqual(len(kinds), len(bucket.asked))
            if kind in ("prefetch", "predownload"):
                most = nzortho.PARALLEL_SAVED if kind == "predownload" else nzortho.PARALLEL_BEHIND
                self.assertLessEqual(bucket.most, most, kind)

    def test_what_is_on_disk_is_not_asked_for_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            no, bucket = _photos(tmp, self.flights, self.files)
            ref, _ = no.render(imagery.mercator_bbox(*PARENT), 1024)
            rangeread.clear_memory()
            no, bucket = _photos(tmp, self.flights, self.files)
            rgb, _ = no.render(imagery.mercator_bbox(*PARENT), 1024)
            self.assertEqual(bucket.asked, [])
            np.testing.assert_array_equal(rgb, ref)

    def test_a_host_that_does_not_answer_is_left_alone(self):
        """Its breaker opens within the first picture, later ones ask nothing; no build is marked short for it."""
        with tempfile.TemporaryDirectory() as tmp:
            no, bucket = _photos(tmp, self.flights, self.files, fail=TimeoutError("timed out"))
            box = imagery.mercator_bbox(*PARENT)
            before = revisit.faults()
            with self.assertRaises(netfetch.FetchError):
                no.render(box, 1024)
            self.assertTrue(no.fetcher.host(nzortho.HOST).breaker.is_open())
            n = len(bucket.asked)
            self.assertLessEqual(n, nzortho.PARALLEL + 2)       # (two failures, and those under way with the third)
            for _ in range(24):
                with self.assertRaises(netfetch.HostUnavailable):
                    no.render(box, 1024)
            self.assertEqual(len(bucket.asked), n)
            self.assertEqual(revisit.faults(), before)
            self.assertTrue(all(isinstance(t, tuple) and t[0] <= 5.0 for t in bucket.timeouts), bucket.timeouts)

    def test_slow_failures_one_at_a_time_open_the_breaker_too(self):
        now = [1000.0]
        bucket = Bucket({}, fail=TimeoutError("timed out"))
        net = netfetch.Fetcher(transport=bucket, sleep=lambda s: None, clock=lambda: now[0], wall=lambda: now[0])
        for i in range(3):
            with self.assertRaises(netfetch.FetchFailed):
                net.get(nzortho.BASE_URL + "x", kind="prefetch", headers={"Range": "bytes=0-9"})
            now[0] += 30.0
        self.assertEqual(len(bucket.asked), 3)          # (one attempt each)
        with self.assertRaises(netfetch.HostUnavailable):
            net.get(nzortho.BASE_URL + "x", kind="prefetch", headers={"Range": "bytes=0-9"})

    def test_decoded_blocks_kept_are_few(self):
        self.assertLessEqual(nzortho.TILE_CACHE_BYTES, 64 * 1024 * 1024)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(nzortho, "TILE_CACHE_BYTES", 1 << 20):
            no, _ = _photos(tmp, self.flights, self.files)      # (far less than one picture needs: the same picture)
            rgb, _ = no.render(imagery.mercator_bbox(*PARENT), 1024)
            self.assertLessEqual(no._tiles.bytes, 1 << 20)
        np.testing.assert_array_equal(rgb, self.render()[0])

    def test_window_reads_are_the_ones_read_window_makes(self):
        data = next(iter(self.files.values()))

        class Seen(rangeread.MemoryRange):
            def read(s, start, end, kind="demand"):
                s.seen.append((start, end))
                return super().read(start, end, kind)
        r = Seen(data)
        r.seen = []
        c = cog.Cog(r, tiles=cog.TileCache(1 << 30))
        for win in ((10, 5, 40, 30), (200, 200, 200, 300), (-20, -20, 60, 60), (470, 700, 90, 90), (500, 0, 10, 10)):
            want = c.window_reads(*win)
            r.seen.clear()
            c.read_window(*win, alpha=True)
            self.assertEqual(r.seen, want, win)
            self.assertEqual(c.window_reads(*win), [])          # (decoded now)


class DamagedTest(unittest.TestCase):
    """A photo with noise in it, in a z15 parent whose only flight tile is BOX."""
    NAME = nzortho.tile_name("BL38", 1000, 27, 8)
    FLIGHT = "a/f_2024_0.1m"

    @classmethod
    def setUpClass(cls):
        a = np.random.default_rng(5).integers(40, 220, (720, 480, 4)).astype(np.uint8)
        a[..., 3] = 255
        cls.good = _webp_tiff(a, 256, BOX)
        i = cls.good.index(b"RIFF")
        cls.broken = cls.good[:i] + bytes(255 - v for v in cls.good[i:])            # (its header reads, its blocks do not)

    def photos(self, tmp, data, folder="src"):
        return _photos(tmp, [_flight(self.FLIGHT, 2024, 0.1)], {(self.FLIGHT, self.NAME): data}, folder)

    def test_blocks_damaged_on_disk_are_fetched_again(self):
        box = _inside(18, (BOX[0], BOX[1], BOX[2], BOX[3] - 260))       # (below the blocks that start in 0.blk)
        with tempfile.TemporaryDirectory() as tmp:
            no, bucket = self.photos(tmp, self.good)
            ref, ok = no.render(box, 256)
            self.assertTrue(ok.all())
            blocks = [p for p in Path(tmp, "src").rglob("*.blk")]
            self.assertGreater(len(blocks), 1)
            for which in (blocks, [p for p in blocks if p.name != "0.blk"]):        # (the header too, or not)
                for p in which:
                    p.write_bytes(b"\xff" * p.stat().st_size)
                rangeread.clear_memory()
                no, bucket = self.photos(tmp, self.good)
                rgb, ok = no.render(box, 256)
                self.assertTrue(ok.all() and bucket.asked)
                np.testing.assert_array_equal(rgb, ref)

    def test_a_file_damaged_at_its_source_is_said(self):
        for data in (self.broken, b"not a TIFF" * 50, self.good[:3000]):
            with tempfile.TemporaryDirectory() as tmp:
                no, bucket = self.photos(tmp, data)
                for _ in range(2):
                    with self.assertRaises(nzortho.Damaged) as got:
                        no.render(_inside(18), 256)
                    self.assertTrue(got.exception.bad.all() and not got.exception.ok.any())
                n = len(bucket.asked)
                with self.assertRaises(nzortho.Damaged):
                    no.render(_inside(18), 256)
                self.assertEqual(len(bucket.asked), n)          # (fetched once more, not at every picture)

    def test_a_damaged_photo_leaves_no_lasting_miss(self):
        """imagery.raw of a tile of it: an error, nothing remembered; with the file whole again the photo is there."""
        src = imagery.SOURCES["nzortho"]
        _, x, y = _tile_inside(17)
        x, y = x >> 2 << 2, y >> 2 << 2
        with tempfile.TemporaryDirectory() as tmp:
            def server(data):
                no, bucket = self.photos(tmp, data, os.path.join("imagery", "nzortho-src"))
                im = imagery.Imagery(os.path.join(tmp, "imagery"), ("nzortho", "eox2016"), fetcher=no.fetcher)
                self.addCleanup(im.close)
                im._nzortho = no
                return im

            im = server(self.broken)
            tiles = [(src, 17, x + i, y + j) for j in range(4) for i in range(4)]
            bad = []
            for k in tiles:
                if im.on_disk_or_missing(k):
                    continue
                try:
                    im.raw(*k)
                except imagery.ImageryError as e:
                    self.assertFalse(e.deferred or e.unavailable)
                    self.assertTrue(e.damaged)
                    bad.append(k)
            self.assertIn(tiles[-1], bad)                       # (its parent is asked for again: _warm_done)
            self.assertGreater(len(bad), 1)
            for k in bad:
                self.assertFalse(im.on_disk_or_missing(k), k[1:])
            self.assertFalse(im._warm_done(tiles[-1]))
            rangeread.clear_memory()
            im = server(self.good)
            got = [im.raw(*k) is not None for k in bad]
            self.assertTrue(any(got))
            for k, have in zip(bad, got):
                self.assertEqual(missindex.when(im._paths(*k)[1]) is None, have, k[1:])
            self.assertTrue(im._warm_done(tiles[-1]))

    def test_a_damaged_photo_is_not_rendered_at_every_ask(self):
        """Its parent, never done, is rendered again only after WARM_RETRY_S[-1]; until then every asker hears so."""
        src = imagery.SOURCES["nzortho"]
        _, x, y = _tile_inside(17)
        with tempfile.TemporaryDirectory() as tmp:
            no, _ = self.photos(tmp, self.broken, os.path.join("imagery", "nzortho-src"))
            im = imagery.Imagery(os.path.join(tmp, "imagery"), ("nzortho", "eox2016"), fetcher=no.fetcher)
            self.addCleanup(im.close)
            im._nzortho = no
            now = [1000.0]
            with mock.patch.object(no, "render", wraps=no.render) as render, \
                    mock.patch.object(imagery.time, "monotonic", lambda: now[0]):
                wait = imagery.WARM_RETRY_S[-1]
                for t, renders in ((0.0, 1), (1.0, 1), (wait - 1, 1), (wait, 2)):
                    now[0] = 1000.0 + t
                    with self.assertRaises(imagery.ImageryError) as got:
                        im.raw(src, 17, x | 3, y | 3)
                    self.assertTrue(got.exception.damaged)
                    self.assertEqual(render.call_count, renders, t)


class AreaTest(unittest.TestCase):
    """Saved areas (areas.py): an area from before the photos never downloads them by itself; a new one says their size."""
    HAMILTON = (-37.80, 175.26, -37.78, 175.29)
    SEA = (-39.60, 173.00, -39.58, 173.03)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def make(self, chain=("nzortho", "eox2016")):
        from tests.test_areas import StubServer
        s = StubServer(cap=500e9)
        s.imagery = imagery.Imagery(os.path.join(self.tmp.name, "imagery"), chain, fetcher=s.net)
        self.addCleanup(s.imagery.close)
        return areas.Areas(self.tmp.name, s), s

    def fetched(self, a, area):
        """The sources asked for the first imagery square of the area at its finest zoom."""
        box = tuple(area[k] for k in ("s", "w", "n", "e"))
        step = next(st for st in a.phase_steps("data", box) if st[0] == "img")
        asked = []

        def raw(im, src, z, x, y, kind="demand"):
            asked.append((src.name, kind))
            return b"tile"
        with mock.patch.object(imagery.Imagery, "raw", raw), mock.patch.object(a, "_alive", lambda *_: True), \
                mock.patch.object(a, "_gate", lambda *_: True), mock.patch.object(a, "_pace", lambda *_: None):
            a._fetch(area, step)
        return set(asked)

    def test_a_saved_area_takes_no_new_source_by_itself(self):
        s, w, n, e = self.HAMILTON
        os.makedirs(os.path.join(self.tmp.name, areas.SUBDIR))
        old = {"id": "a1", "name": "Hamilton", "s": s, "w": w, "n": n, "e": e, "created": 1.0, "complete": True,
               "total": 9, "diskBytes": 1, "mode": "data", "valid": "of 1.11.6"}
        with open(os.path.join(self.tmp.name, areas.SUBDIR, areas.STORE), "w") as f:
            json.dump({"v": areas.STORE_VERSION, "next": 2, "areas": [old]}, f)
        a, _ = self.make()
        self.assertTrue(a.recheck())                    # (an update: every done area is walked again)
        self.assertEqual(a.areas[0]["state"], "queued")
        self.assertEqual(self.fetched(a, a.areas[0]), {("eox2016", "predownload")})
        b, _ = self.make()                              # (still so after the next start: the store says it)
        self.assertEqual(self.fetched(b, b.areas[0]), {("eox2016", "predownload")})
        without, _ = self.make(("eox2016",))
        self.assertEqual(a.validity(a.areas[0]), without.validity(a.areas[0]))      # (its stamp has no new source)
        self.assertNotEqual(a.validity(dict(a.areas[0], photos=["nzortho"])), a.validity(a.areas[0]))

    def test_a_new_area_has_the_photos_and_keeps_them(self):
        a, _ = self.make()
        ok, aid = a.add(*self.HAMILTON, name="new")
        self.assertTrue(ok, aid)
        self.assertEqual(self.fetched(a, a.areas[0]), {("nzortho", "predownload")})
        b, _ = self.make()
        self.assertEqual(self.fetched(b, b.areas[0]), {("nzortho", "predownload")})

    def test_the_estimate_counts_the_photos_blocks(self):
        new, old = self.make()[0].plan(*self.HAMILTON), self.make(("eox2016",))[0].plan(*self.HAMILTON)
        self.assertTrue(new["ok"] and old["ok"])
        asks = {h: r for h, r, _ in new["hosts"]}[nzortho.HOST]
        parents, rest = divmod(asks, nzortho.PARENT_REQUESTS)
        self.assertEqual(rest, 0)
        self.assertGreaterEqual(parents, 6)             # (2.6 km x 2.2 km, 0.97 km a side)
        self.assertGreater(new["downloadBytes"] - old["downloadBytes"], parents * 1.9e6)
        self.assertGreater(new["diskBytes"] - old["diskBytes"], parents * 2.1e6)
        self.assertGreater(new["seconds"] - old["seconds"], parents * 6)

    def test_nothing_is_counted_where_no_flight_is(self):
        new, old = self.make()[0].plan(*self.SEA), self.make(("eox2016",))[0].plan(*self.SEA)
        self.assertEqual((new["downloadBytes"], new["hosts"]), (old["downloadBytes"], old["hosts"]))


class IndexTest(unittest.TestCase):
    def test_covers_is_what_the_flights_have(self):
        no = nzortho.NZOrtho(None, None)
        seen = set()
        for lat, lon in ((-37.79, 175.28), (-41.2865, 174.7762), (-39.0, 176.0), (-42.9, 170.2), (-39.59, 173.0),
                         (-36.85, 174.76), (39.28, -76.6)):
            n = 2 ** 15
            x, y = int((lon + 180) / 360 * n), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
            b = imagery.mercator_bbox(15, x, y)
            la = [math.degrees(math.atan(math.sinh(v / nzortho.EARTH_R))) for v in (b[1], b[1], b[3], b[3])]
            lo = [math.degrees(v / nzortho.EARTH_R) for v in (b[0], b[2], b[0], b[2])]
            want = False
            if lat < 0:
                e, n_ = bcproj.forward(2193, np.array(la), np.array(lo))
                want = bool(no.candidates(float(e.min()), float(n_.min()), float(e.max()), float(n_.max())))
            self.assertEqual(no.covers(b), want, (lat, lon))
            seen.add(want)
        self.assertEqual(seen, {True, False})

    def test_the_bundled_index_has_waipukurau_and_orders_fine_flights_first(self):
        no = nzortho.NZOrtho(None, None)
        fl = no.flights()
        self.assertGreater(len(fl), 200)
        e, n = bcproj.forward(2193, LAT, LON)
        c = no.candidates(float(e) - 50, float(n) - 50, float(e) + 50, float(n) + 50)
        self.assertGreater(len(c), 3)
        tiers = [f.gsd > nzortho.FINE_GSD for f, _, _ in c]
        self.assertEqual(tiers, sorted(tiers))
        for f, name, box in c:
            self.assertTrue(box[0] <= e < box[2] and box[1] < n <= box[3], (f.path, name))

    def test_a_damaged_index_is_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "i.json.gz")
            with open(nzortho.INDEX_PATH, "rb") as f, open(path, "wb") as out:
                out.write(f.read()[:5000])
            self.assertEqual(nzortho.NZOrtho(None, None, index_path=path).flights(), [])

    def test_source_is_on_by_default(self):
        """In the default chain, before the US and world sources, unless BNE_NZORTHO is off; every on spelling has the
        default's keys."""
        code = ("import imagery, revisit; c = imagery.DEFAULT_CHAIN; print('nzortho' in c and "
                "c.index('ontario') < c.index('nzortho') < c.index('naipusda'), 'nzortho' in c, len(c), "
                "revisit.switches_key())")
        got = {}
        for v in (None, "1", "", "0", "off", " False ", "no"):
            env = {k: x for k, x in os.environ.items() if k != "BNE_NZORTHO"}
            if v is not None:
                env["BNE_NZORTHO"] = v
            got[v] = subprocess.run([sys.executable, "-B", "-c", code], env=env, cwd=os.path.dirname(imagery.__file__),
                                    capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(got[None][:2], ["True", "True"])
        self.assertEqual(got["0"][:2], ["False", "False"])
        self.assertEqual(int(got["0"][2]), int(got[None][2]) - 1)
        self.assertNotEqual(got["0"][3], got[None][3])
        for on in ("1", ""):
            self.assertEqual(got[on], got[None], on)
        for off in ("off", " False ", "no"):
            self.assertEqual(got[off], got["0"], off)
        s = imagery.SOURCES["nzortho"]
        self.assertTrue(s.lazy and s.export == 2 and s.bounds == nzortho.BOUNDS)


class PlaceKeyTest(unittest.TestCase):
    """What was saved outside New Zealand keeps its key though the chain has a new source; inside it, a key of its own."""
    NEW = ["md6in", "ontario", "nzortho", "eox2016"]
    OLD = ["md6in", "ontario", "eox2016"]
    AWAY = {"Baltimore": (39.28, -76.6), "Sydney": (-33.87, 151.2), "Chatham Islands": (-43.95, -176.55),
            "Suva": (-18.14, 178.44), "Noumea": (-22.27, 166.45)}
    IN = {"Auckland": (-36.85, 174.76), "Bluff": (-46.6, 168.34), "East Cape": (-37.69, 178.55)}

    def test_place_chain(self):
        for name, (lat, lon) in self.AWAY.items():
            self.assertEqual(imagery.place_chain(self.NEW, lat, lon, 0.1), self.OLD, name)
        for name, (lat, lon) in self.IN.items():
            self.assertEqual(imagery.place_chain(self.NEW, lat, lon, 0.0), self.NEW, name)
        self.assertEqual(imagery.place_chain(self.NEW, -43.95, -176.55, 5.0), self.NEW)      # (a wide picture reaches it)
        self.assertEqual(imagery.place_chain(self.NEW, 0.0, 0.0, 180.0), self.NEW)           # (the whole world)

    def test_left_out_only_where_no_tile_of_it_can_be_asked_for(self):
        src = imagery.SOURCES["nzortho"]
        for z in (3, 5, 7, 9):
            for x in range(2 ** z):
                for y in range(2 ** z):
                    if z == 9 and not (480 <= x and 290 <= y <= 340):
                        continue
                    lon = (x + 0.5) / 2 ** z * 360 - 180
                    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 0.5) / 2 ** z))))
                    if imagery.in_bounds(src, z, x, y):
                        self.assertIn("nzortho", imagery.place_chain(self.NEW, lat, lon, 180.0 / 2 ** z), (z, x, y))

    def far_key(self, lat, lon, chain):
        t = farfield.Tile(3, 0, 0)
        tex = {"px": 256, "chain": chain, "tone": 1, "leaf_on": False, "season_mode": "summer",
               "fin": {n: "sig-" + n for n in chain}}
        st = types.SimpleNamespace(cache_dir=None, md=None, sea=None, airports=None, widths=None, surface=None)
        with mock.patch.object(blockworker, "_s", st):
            return blockworker._far_tile_key(lat, lon, t, 14, 1 / 64, 15, False, farfield.V131, tex)

    def test_far_tile_keys(self):
        for name, (lat, lon) in self.AWAY.items():
            self.assertEqual(self.far_key(lat, lon, self.NEW), self.far_key(lat, lon, self.OLD), name)
        for name, (lat, lon) in self.IN.items():
            self.assertNotEqual(self.far_key(lat, lon, self.NEW), self.far_key(lat, lon, self.OLD), name)

    def server(self, chain):
        """What the server's picture keys read of an earthd.Server (genground off, nothing else on)."""
        im = types.SimpleNamespace(chain=[imagery.SOURCES[n] for n in chain], leaf_on=False, season_mode="summer")
        return types.SimpleNamespace(
            imagery=im, tone=1, tex_modes=(False, False), layout=farfield.V131, road_masks=False, mapdata=None,
            road_widths=None, surface=None, base_px=1024, buildings=False, _far_tex_tag=lambda anchor, tile: ())

    def test_server_texture_keys(self):
        def key(chain, lat, lon, tile):
            return earthd.Server.tex_key(self.server(chain), types.SimpleNamespace(lat=lat, lon=lon, zooms=[14] * 12),
                                         tile, 256)
        for place, same in [(p, True) for p in self.AWAY.values()] + [(p, False) for p in self.IN.values()]:
            n = 2 ** 9
            x = int((place[1] + 180) / 360 * n)
            y = int((1 - math.asinh(math.tan(math.radians(place[0]))) / math.pi) / 2 * n)
            for tile in (farfield.Tile(3, 0, 0), farfield.GTile(9, x, y, 8, ((0, 0),) * 4, 1000.0)):
                self.assertEqual(key(self.NEW, *place, tile) == key(self.OLD, *place, tile), same, (place, tile))

    def test_base_photo_keys(self):
        def key(chain, lat, lon):
            with mock.patch.object(earthd.Server, "ground_rules", lambda s: ""), \
                    mock.patch.object(earthd.Server, "_base_pad_digest", lambda *a: ""), \
                    mock.patch.object(earthd.Server, "base_snow", lambda *a: None):
                k = earthd.Server.base_revisit_key(self.server(chain), types.SimpleNamespace(lat=lat, lon=lon, zooms=[14]),
                                                   0.0, 0.0)
            self.assertIsNotNone(k)
            return k
        for place in self.AWAY.values():
            self.assertEqual(key(self.NEW, *place), key(self.OLD, *place), place)
        for place in self.IN.values():
            self.assertNotEqual(key(self.NEW, *place), key(self.OLD, *place), place)

    def test_area_stamp_chain(self):
        def at(chain, box):
            return areas.Areas._chain_at(self.server(chain).imagery, box)
        for box, same in (((39.2, -76.7, 39.4, -76.5), True), ((-37.0, 174.6, -36.7, 174.9), False),
                          ((-20.0, 177.0, -16.0, -178.0), True)):       # (Fiji: across the antimeridian)
            self.assertEqual(at(self.NEW, box) == at(self.OLD, box), same, box)


class ChainTest(unittest.TestCase):
    """The source in an Imagery's chain, its photos and EOX's tiles made up: what stands in, and what is asked where."""
    PLACE = {"Auckland": (-36.85, 174.76), "Baltimore": (39.28, -76.6)}

    def render(self, place, chain, photo):
        import geodesy
        from tests.test_imagery import FakeNet

        def serve(name, z, x, y):
            a = np.random.default_rng(x * 7 + y).integers(90, 160, (256, 256, 3)).astype(np.uint8)
            b = io.BytesIO()
            Image.fromarray(a).save(b, "PNG")
            return 200, b.getvalue()
        asked = []

        def render(no, bbox, size, kind="demand"):
            asked.append(bbox)
            return photo(size)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(nzortho.NZOrtho, "render", render):
            im = FakeNet(os.path.join(tmp, "imagery"), serve, chain=chain, tone=0.0)
            try:
                box = (geodesy.EnuFrame(*self.PLACE[place]), 0.0, 0.0, 64.0, 128)
                self.error = None
                try:
                    im.fetch_lazy(*box)
                except imagery.ImageryError as e:       # (any other error would end the warm thread's or the tile's work)
                    self.error = e
                rgb, used = im.render(*box)
            finally:
                im.close(wait=True)
        return np.array(rgb), dict(used), len(asked)

    @staticmethod
    def green(size):
        a = np.zeros((size, size, 3), np.uint8)
        a[...] = (40, 150, 60)
        a[::2] = (60, 170, 80)
        return a, np.ones((size, size), bool)

    def test_photo_in_new_zealand(self):
        rgb, used, asked = self.render("Auckland", ("nzortho", "eox2016"), self.green)
        self.assertTrue(asked and "nzortho" in used, used)

    def test_elsewhere_nothing_is_asked_and_the_picture_is_the_same(self):
        rgb, used, asked = self.render("Baltimore", ("nzortho", "eox2016"), self.green)
        ref, ref_used, _ = self.render("Baltimore", ("eox2016",), self.green)
        self.assertEqual((asked, used), (0, ref_used))
        np.testing.assert_array_equal(rgb, ref)

    def test_the_next_source_stands_in(self):
        """No flight there, the bucket's breaker open, a failed fetch, a bad range answer."""
        ref, ref_used, _ = self.render("Auckland", ("eox2016",), self.green)

        seen = []

        def fails(e):
            def photo(size):
                raise e
            return photo
        for photo in (lambda size: (None, None), fails(netfetch.HostUnavailable("open")),
                      fails(netfetch.FetchError("timed out")), fails(rangeread.RangeError("short read"))):
            rgb, used, asked = self.render("Auckland", ("nzortho", "eox2016"), photo)
            self.assertTrue(asked)
            seen.append((self.error is not None, self.error is not None and self.error.unavailable))
            self.assertEqual(used, ref_used)
            np.testing.assert_array_equal(rgb, ref)
        self.assertEqual(seen, [(False, False), (True, True), (True, False), (True, False)])

    def test_host_policy(self):
        """The bucket's own limits; optional: its failures do not count as the world being offline."""
        p = netfetch.POLICIES[nzortho.HOST]
        self.assertTrue(p.optional and p.offline_ok and p.max_conc <= 8 and p.rate <= 20.0)
        self.assertTrue(p.connect_timeout <= 5.0 and p.max_attempts == 1 and p.breaker_threshold <= 3
                        and p.breaker_window >= 120.0)
        self.assertLessEqual(nzortho.PARALLEL, p.max_conc)


class BuildIndexTest(unittest.TestCase):
    """tools/build_nzortho_index.py on made-up collections: no network."""

    def setUp(self):
        path = Path(__file__).resolve().parents[2] / "tools" / "build_nzortho_index.py"
        spec = importlib.util.spec_from_file_location("build_nzortho_index", path)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.asked = []
        self.mod.probe = lambda prefix, name: ("webp", 4, 3)

    def flight(self, **over):
        j = {"license": "CC-BY-4.0", "linz:geospatial_category": "urban-aerial-photos", "linz:lifecycle": "completed",
             "gsd": 0.1, "title": "Made up", "extent": {"temporal": {"interval": [["2023-01-01T00:00:00Z", None]]}},
             "links": [{"rel": "item", "href": "./BL38_1000_2708.json"}],
             "providers": [{"name": "B Council ", "roles": ["licensor"]}, {"name": "A Council", "roles": ["licensor", "host"]},
                           {"name": "A Camera", "roles": ["producer"]}]}
        j.update(over)
        j = {k: v for k, v in j.items() if v is not None}

        def get(url, rng=None, quiet=False):
            self.asked.append(url)
            return json.dumps(j).encode()
        self.mod.get = get
        with contextlib.redirect_stderr(io.StringIO()):
            return self.mod.flight("made-up/up_2023_0.1m/")

    def test_only_cc_by_4_flights_are_taken(self):
        got = self.flight()
        self.assertEqual((got["p"], got["n"], got["licensors"]), ("made-up/up_2023_0.1m", 1, ["A Council", "B Council"]))
        self.assertTrue(self.asked[0].endswith("made-up/up_2023_0.1m/rgb/2193/collection.json"))
        for lic in (None, "", "CC-BY-NC-4.0", "CC-BY-SA-4.0", "CC-BY-3.0", "proprietary", "various", ["CC-BY-4.0"]):
            self.assertIsNone(self.flight(license=lic), lic)

    def build(self, licensors):
        """(what main() exits with, the index written or None) for one made-up flight with these licensors."""
        self.mod.listing = lambda prefix: ["r/"] if prefix == "" else ["r/f_2023_0.1m/"]
        self.mod.flight = lambda prefix: dict(_flight(prefix.rstrip("/"), 2023, 0.1), licensors=list(licensors))
        with tempfile.TemporaryDirectory() as tmp:
            out, code = os.path.join(tmp, "x.json.gz"), None
            with mock.patch.object(sys, "argv", ["build", "--out", out]), contextlib.redirect_stdout(io.StringIO()):
                try:
                    self.mod.main()
                except SystemExit as e:
                    code = e.code
            if not os.path.exists(out):
                return code, None
            with gzip.open(out, "rt") as f:
                return code, json.load(f)

    def test_no_index_without_every_licensors_credit(self):
        code, doc = self.build(["Auckland Council"])
        self.assertIsNone(code)
        self.assertEqual([sorted(f) for f in doc["flights"]], [sorted(_flight("r/f_2023_0.1m", 2023, 0.1))])
        code, doc = self.build(["Auckland Council", "Nobody's Council"])
        self.assertIsNone(doc)
        self.assertIn("Nobody's Council", code)         # (a text: exit code 1)
        self.assertNotIn("Auckland", code)
        code, doc = self.build([])
        self.assertIsNone(doc)
        self.assertIn("r/f_2023_0.1m", code)

    def test_credits_name_every_licensor_sorted(self):
        names = self.mod.credited()
        self.assertGreater(len(names), 50)
        self.assertEqual(names, sorted(set(names)))
        for n in ("Auckland Council", "Toit\u016b Te Whenua Land Information New Zealand", "Environment Canterbury"):
            self.assertIn(n, names)
        text = " ".join(Path(self.mod.CREDITS).read_text(encoding="utf-8").partition(self.mod.CREDITS_HEAD)[2].split())
        self.assertIn(f"The {len(nzortho.NZOrtho(None, None).flights())} photo flights", text)
        self.assertIn("The data was changed", text)


if __name__ == "__main__":
    unittest.main()
