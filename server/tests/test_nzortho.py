"""nzortho.py: LINZ's aerial photos as an imagery source. Offline: the grid is checked against the tile footprints LINZ
published (read from their STAC items on 2026-12-21), the pixels against synthetic WebP GeoTIFFs written here."""
import contextlib
import gzip
import importlib.util
import inspect
import io
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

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

    def test_a_damaged_file_hands_over_to_the_older_flight(self):
        name = nzortho.tile_name("BL38", 1000, 27, 8)
        a = np.zeros((720, 480, 4), np.uint8)
        a[...] = (50, 120, 200, 255)
        with tempfile.TemporaryDirectory() as tmp:
            no = self.make(tmp, [_flight("a/new_2024_0.1m", 2024, 0.1), _flight("a/old_2015_0.1m", 2015, 0.1)],
                           {("a/old_2015_0.1m", name): _webp_tiff(a, 256, BOX)})
            opened, inner = [], no._cog

            def _cog(flight, name_, level):
                opened.append(flight.path)
                if "new" in flight.path:
                    raise cog.CogError("truncated")
                return inner(flight, name_, level)
            no._cog = _cog
            for _ in range(2):
                rgb, ok, used = no._chunk(np.array([[LAT]]), np.array([[LON]]), 1.0)
                self.assertTrue(ok.all() and used)
                self.assertLess(np.abs(rgb[0, 0].astype(int) - (50, 120, 200)).max(), 12)
            self.assertEqual(opened.count("a/new_2024_0.1m"), 1)        # (not opened again)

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

    def far_key(self, lat, lon, chain, i=0, level=0):
        t = farfield.Tile(level, i, 0)
        tex = {"px": 256, "chain": chain, "tone": 1, "leaf_on": False, "season_mode": "summer",
               "fin": {n: "sig-" + n for n in chain}}
        return blockworker._far_tile_key(lat, lon, t, 14, 1 / 64, 15, False, farfield.V131, tex)

    def test_far_tile_keys(self):
        for name, (lat, lon) in self.AWAY.items():
            self.assertEqual(self.far_key(lat, lon, self.NEW), self.far_key(lat, lon, self.OLD), name)
        for name, (lat, lon) in self.IN.items():
            self.assertNotEqual(self.far_key(lat, lon, self.NEW), self.far_key(lat, lon, self.OLD), name)

    def server(self, chain):
        im = types.SimpleNamespace(chain=[imagery.SOURCES[n] for n in chain], leaf_on=False, season_mode="summer")
        return types.SimpleNamespace(imagery=im)

    def test_area_stamp_chain(self):
        def at(chain, box):
            return areas.Areas._chain_at(self.server(chain).imagery, box)
        for box, same in (((39.2, -76.7, 39.4, -76.5), True), ((-37.0, 174.6, -36.7, 174.9), False),
                          ((-20.0, 177.0, -16.0, -178.0), True)):       # (Fiji: across the antimeridian)
            self.assertEqual(at(self.NEW, box) == at(self.OLD, box), same, box)

    def test_server_picture_keys_name_the_chain_by_place(self):
        """tex_key and base_revisit_key hand their chain through place_chain (their other parts need a whole server)."""
        for fn in (earthd.Server.tex_key, earthd.Server.base_revisit_key):
            text = inspect.getsource(fn)
            self.assertEqual(text.count("for s in im.chain]"), text.count("place_chain([s.name for s in im.chain]"), fn)
            self.assertIn("place_chain(", text)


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
