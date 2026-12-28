"""nzortho.py: LINZ's aerial photos as an imagery source. Offline: the grid is checked against the tile footprints LINZ
published (read from their STAC items on 2026-12-21), the pixels against synthetic WebP GeoTIFFs written here."""
import gzip
import io
import json
import math
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bcproj  # noqa: E402
import cog  # noqa: E402
import imagery  # noqa: E402
import nzortho  # noqa: E402
import rangeread  # noqa: E402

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
        path = os.path.join(tmp, "i.json.gz")
        _index(path, flights)

        class N(nzortho.NZOrtho):
            def _cog(s, flight, name, level):
                c = cog.Cog(rangeread.MemoryRange(files[(flight.path, name)]))
                return c
        return N(tmp, None, index_path=path)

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

    def test_a_missing_index_is_off(self):
        no = nzortho.NZOrtho(None, None, index_path="/nonexistent/index.json.gz")
        self.assertEqual(no.flights(), [])
        self.assertEqual(no.render(imagery.mercator_bbox(17, 1, 1), 64), (None, None))


class IndexTest(unittest.TestCase):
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

    def test_source_is_opt_in(self):
        on = os.environ.get("BNE_NZORTHO", "").strip().lower() in ("1", "on", "true", "yes")
        self.assertEqual("nzortho" in imagery.DEFAULT_CHAIN, on)
        s = imagery.SOURCES["nzortho"]
        self.assertTrue(s.lazy and s.export == 2 and s.bounds == nzortho.BOUNDS)


if __name__ == "__main__":
    unittest.main()
