"""The world map's tile endpoint (server/maptiles.py) with a fake imagery object: source order,
coverage fall-through, overzoom, errors, and the HTTP server on 127.0.0.1. Also runs the map's
tile math test (test_mapmath.mjs) when node is installed."""
import asyncio
import hashlib
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace as dc_replace
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import imagery  # noqa: E402
import maptiles  # noqa: E402

S = imagery.SOURCES
# The default chain with the CDN's Sentinel-2 packs on (cdn.chain): bngs2 before USGS, its second place after it
CHAIN = tuple(n for d in imagery.DEFAULT_CHAIN for n in (("bngs2", "usgs", "bngs2fine") if d == "usgs" else (d,)))
RED = {"usgs": 60, "bngs2": 140, "eox2016": 200}


class FakeImagery:
    """Imagery's .chain / .tiles / .attribution: each source's tiles are one flat colour (red channel
    = the source) with a gradient so they are not uniform; `missing` / `blank` / `fail` per source."""

    def __init__(self, chain=CHAIN, missing=(), blank=(), fail=(), black=()):
        self.chain = tuple(S[n] for n in chain)
        self.missing, self.blank, self.fail, self.black = set(missing), set(blank), set(fail), set(black)
        self.calls = []

    def tiles(self, keys, kind="demand"):
        out = {}
        for k in keys:
            src, z, x, y = k
            name = imagery.store_of(src)            # (bngs2fine: bngs2's tiles)
            self.calls.append((src.name, z, x, y, kind))
            if name in self.fail:
                raise imagery.ImageryError("down")
            if name in self.missing or name not in RED:
                out[k] = None               # (the regional sources: no tile here)
                continue
            a = np.zeros((256, 256, 3), np.uint8)
            a[..., 0] = RED[name]
            if name not in self.blank:
                a[..., 1] = np.arange(256, dtype=np.uint8)[:, None]      # rows 0..255: a gradient north to south
            if name in self.black:
                a[128:] = 0                 # (the packs' open sea: "no data")
            out[k] = imagery.as_tile(a)
        return out

    def raw(self, src, z, x, y, kind="demand"):
        """The map layers' source tiles (Imagery.raw): terrain-light a JPEG with a north-south gradient, the overlay
        a PNG with alpha (transparent but for an opaque top-left quarter)."""
        self.calls.append((src.name, z, x, y, kind))
        if src.name in self.fail:
            raise imagery.ImageryError("down")
        if src.name in self.missing:
            return None
        buf = io.BytesIO()
        if src.name == "eoxlabels":
            a = np.zeros((256, 256, 4), np.uint8)
            a[:128, :128] = (250, 250, 250, 255)
            Image.fromarray(a, "RGBA").save(buf, "PNG")
        else:
            a = np.zeros((256, 256, 3), np.uint8)
            a[..., 1] = np.arange(256, dtype=np.uint8)[:, None]
            Image.fromarray(a).save(buf, "JPEG")
        return buf.getvalue()

    def attribution(self):
        return "Imagery: fake"


def decode(jpeg):
    return np.asarray(Image.open(io.BytesIO(jpeg)).convert("RGB")).astype(int)


class MapTilesTest(unittest.TestCase):
    def test_paths(self):
        self.assertEqual(maptiles.parse_path("/tiles/3/2/1.jpg"), (3, 2, 1))
        self.assertEqual(maptiles.parse_path("/tiles/3/2/1?t=5"), (3, 2, 1))
        for bad in ("/tiles/3/8/1.jpg", "/tiles/-1/0/0.jpg", "/tiles/19/0/0.jpg", "/tiles/a/b/c.jpg",
                    "/x/1/0/0.jpg", "/tiles/1/0"):
            with self.assertRaises(maptiles.BadTile, msg=bad):
                maptiles.parse_path(bad)

    def test_global_layer_first_at_low_zoom_usgs_above(self):
        img = FakeImagery()
        t = maptiles.MapTiles(img)
        _, src, _, _ = t.tile(11, 584, 783)
        self.assertEqual(src, "bngs2")
        _, src, _, _ = t.tile(14, 4683, 6266)
        self.assertEqual(src, "usgs", "the packs only to their own zoom ahead of USGS")
        self.assertFalse([c for c in img.calls if c[0].startswith("eox")], "EOX only where the rest has nothing")
        self.assertTrue(all(c[4] == maptiles.FETCH_KIND for c in img.calls))
        _, src, _, _ = maptiles.MapTiles(FakeImagery(chain=imagery.DEFAULT_CHAIN)).tile(11, 584, 783)
        self.assertEqual(src, "eox2016", "without the packs: EOX 2016")
        self.assertFalse([n for n in imagery.SOURCES if n == "eox2023"])

    def test_packs_enlarged_past_usgs_and_sea_filled(self):
        """Outside USGS the packs' second place draws the finer views (enlarged); a pack tile's black "no data" (its
        open sea) is filled from the next source."""
        img = FakeImagery(missing=("usgs",))
        _, src, _, _ = maptiles.MapTiles(img).tile(15, 9412, 12490)
        self.assertEqual(src, "bngs2")
        self.assertIn("bngs2fine", {c[0] for c in img.calls})
        self.assertNotIn(("bngs2", 15), {c[:2] for c in img.calls}, "the first place: not finer than its zoom")
        jpeg, src, _, _ = maptiles.MapTiles(FakeImagery(black=("bngs2",))).tile(11, 584, 783)
        a = decode(jpeg)
        self.assertEqual(src, "bngs2")
        self.assertLess(abs(a[:100, :, 0].mean() - 140), 6, "the packs' land")
        self.assertLess(abs(a[160:, :, 0].mean() - 200), 6, "EOX 2016 at sea")

    def test_usgs_not_below_its_min_zoom(self):
        img = FakeImagery(chain=("usgs",))
        self.assertIsNone(maptiles.MapTiles(img).tile(5, 9, 12))
        self.assertEqual(img.calls, [])

    def test_fall_through_missing_and_blank(self):
        self.assertEqual(maptiles.MapTiles(FakeImagery(missing=("usgs",))).tile(15, 9412, 12490)[1], "bngs2")
        self.assertEqual(maptiles.MapTiles(FakeImagery(blank=("usgs", "bngs2"))).tile(15, 9412, 12490)[1],
                         "eox2016")
        self.assertIsNone(maptiles.MapTiles(FakeImagery(missing=("usgs", "bngs2", "eox2016"))).tile(15, 1, 1))

    def test_failure_raises_only_when_nothing_else_has_it(self):
        _, src, final, _ = maptiles.MapTiles(FakeImagery(fail=("usgs",))).tile(15, 9412, 12490)
        self.assertEqual(src, "bngs2")
        self.assertFalse(final, "a later source standing in for one that failed: a stand-in")
        self.assertTrue(maptiles.MapTiles(FakeImagery(missing=("usgs",))).tile(15, 9412, 12490)[2],
                        "one that has nothing there: the tile")
        with self.assertRaises(imagery.ImageryError):
            maptiles.MapTiles(FakeImagery(fail=("usgs", "bngs2", "eox2016"))).tile(15, 9412, 12490)

    def test_overzoom_crops_the_ancestor(self):
        img = FakeImagery(chain=("eox2016",))
        t = maptiles.MapTiles(img)
        # z16 from the z14 ancestor: 4 x 4 children; the bottom row of children holds the
        # ancestor's rows 192..255 of the gradient
        x, y = (100 << 2) + 1, (200 << 2) + 3
        jpeg, src, final, _ = t.tile(16, x, y)
        self.assertTrue(final)
        self.assertEqual(img.calls[-1][:4], ("eox2016", 14, 100, 200))
        a = decode(jpeg)
        self.assertEqual(a.shape, (256, 256, 3))
        self.assertTrue(185 <= a[:, :, 1].mean() <= 230, a[:, :, 1].mean())
        top = decode(t.tile(16, 100 << 2, 200 << 2)[0])
        self.assertLess(top[:, :, 1].mean(), 40)
        self.assertEqual(maptiles.crop_up(np.zeros((256, 256, 3), np.uint8), 0, 0, 0).shape, (256, 256, 3))

    def test_respond(self):
        t = maptiles.MapTiles(FakeImagery())
        st, ctype, body = t.respond("GET", "/tiles/12/1170/1566.jpg")
        self.assertEqual((st, ctype, body[:2]), (200, "image/jpeg", b"\xff\xd8"))
        self.assertEqual(t.respond("GET", "/tiles/40/0/0.jpg")[0], 404)
        self.assertEqual(t.respond("POST", "/tiles/1/0/0.jpg")[0], 405)
        self.assertIn(b"fake", t.respond("GET", "/attribution")[2])
        self.assertEqual(t.respond("GET", "/health")[2], b"ok")
        dead = maptiles.MapTiles(FakeImagery(fail=("usgs", "bngs2", "eox2016")))
        self.assertEqual(dead.respond("GET", "/tiles/12/1170/1566.jpg")[0], 503)
        self.assertEqual(maptiles.MapTiles(FakeImagery(missing=("usgs", "bngs2", "eox2016"))).respond(
            "GET", "/tiles/12/1170/1566.jpg")[0], 404)

    def test_http_on_localhost(self):
        async def run():
            t = maptiles.MapTiles(FakeImagery())
            srv, port = await t.start(0)
            self.assertEqual(srv.sockets[0].getsockname()[0], "127.0.0.1")

            async def get(path):
                r, w = await asyncio.open_connection("127.0.0.1", port)
                w.write(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
                await w.drain()
                data = await r.read()
                w.close()
                return data
            try:
                ok = await get("/tiles/3/2/3.jpg")
                bad = await get("/tiles/3/9/3.jpg")
                junk = await get("")
            finally:
                srv.close()
                await srv.wait_closed()
            return ok, bad, junk
        ok, bad, junk = asyncio.run(run())
        head, body = ok.split(b"\r\n\r\n", 1)
        self.assertTrue(head.startswith(b"HTTP/1.1 200"))
        self.assertIn(b"Access-Control-Allow-Origin: *", head)
        self.assertIn(f"Content-Length: {len(body)}".encode(), head)
        self.assertEqual(body[:2], b"\xff\xd8")
        self.assertTrue(bad.startswith(b"HTTP/1.1 404"))
        self.assertTrue(junk.startswith(b"HTTP/1.1 400"))


class HoleImagery(FakeImagery):
    """The packs with land and holes of one picture, `land` (H, W, 3) at the packs' zoom 13 from tile `at` on (black
    past it; their coarser zooms made from it, black where any of it is, unless far is "none" or "fail"), over an EOX
    that has nothing ("none"), fails ("fail") or answers with the colour given."""
    X0, Y0 = 7972, 5195

    def __init__(self, land, eox="none", fail_beyond=False, far="packs", at=(X0, Y0)):
        super().__init__(chain=("bngs2", "bngs2fine", "eox2016"))
        self.chain = tuple(dc_replace(s_, max_zoom=13, zoom_max_lat=()) if s_.name == "bngs2fine" else
                           dc_replace(s_, max_zoom=13, max_view_zoom=13, zoom_max_lat=()) if s_.name == "bngs2" else s_
                           for s_ in self.chain)
        self.land, self.eox, self.fail_beyond, self.far, self.at = land, eox, fail_beyond, far, at

    def tiles(self, keys, kind="demand"):
        out = {}
        for k in keys:
            src, z, x, y = k
            self.calls.append((src.name, z, x, y, kind))
            if src.name == "eox2016":
                if self.eox == "fail":
                    raise imagery.ImageryError("down")
                a = np.zeros((256, 256, 3), np.uint8)
                a[:] = (0, 0, 0) if self.eox == "none" else self.eox
                a[::2, :, 2] += 0 if self.eox == "none" else 8              # (not one colour)
                out[k] = imagery.as_tile(a) if self.eox != "none" else None
                continue
            if z < 13 and self.far != "packs":
                if self.far == "fail":
                    raise imagery.ImageryError("coarser pack down")
                out[k] = None
                continue
            f = 1 << (13 - z)
            i, j = y * f - self.at[1], x * f - self.at[0]
            if (i < 0 or j < 0) and self.fail_beyond:
                raise imagery.ImageryError("neighbour pack down")
            a = np.zeros((256 * f, 256 * f, 3), np.uint8)
            i0, j0 = max(0, -i) * 256, max(0, -j) * 256
            b = self.land[max(0, i) * 256:max(0, i + f) * 256, max(0, j) * 256:max(0, j + f) * 256]
            a[i0:i0 + b.shape[0], j0:j0 + b.shape[1]] = b
            if f > 1:
                a = a.reshape(256, f, 256, f, 3)
                a = np.where((a.max(axis=4) <= 4).any(axis=(1, 3))[..., None], 0, a.mean(axis=(1, 3))).astype(np.uint8)
            out[k] = imagery.as_tile(a)
        return out


def land_with(rgb, *boxes, noise=0, size=768):
    """3 x 3 tiles (size: texels) of one colour (a little grain) with black boxes (y0, y1, x0, x1), `noise` a JPEG's
    speckle in them."""
    rng = np.random.default_rng(7)
    a = np.clip(np.array(rgb) + rng.integers(-4, 5, (size, size, 1)), 0, 255).astype(np.uint8)
    for y0, y1, x0, x1 in boxes:
        a[y0:y1, x0:x1] = rng.choice([0, 0, 0, 2, 5, noise], (y1 - y0, x1 - x0, 1)) if noise else 0
    return a


FAR_NORTH = (656, 2228)         # (zoom 13, 63 degrees north: 8.6 m a texel)
SNOW, SEA, ROOFS, MUD, DEEP = (250, 252, 254), (52, 76, 88), (90, 100, 88), (184, 167, 140), (8, 30, 60)


class BlackHolesTest(unittest.TestCase):
    """GitHub #1224: the packs' black no-data holes in snow, desert and cities, in the map's satellite tiles."""
    Z, X, Y = 13, HoleImagery.X0 + 1, HoleImagery.Y0 + 1        # the middle tile: texels 256..511 of land

    def tile(self, land, eox="none", at=None, **kw):
        jpeg, src, final, _ = maptiles.MapTiles(HoleImagery(land, eox, **kw)).tile(*(at or (self.Z, self.X, self.Y)))
        return decode(jpeg), src, final

    def test_a_hole_in_snow_no_source_fills_takes_the_snow_round_it(self):
        land = land_with(SNOW, (300, 380, 290, 400), (420, 433, 420, 433))
        a, src, final = self.tile(land)
        self.assertGreater(a.min(), 225, "no black left")
        self.assertEqual((src, final), ("bngs2", True), "every source heard: nothing better to come, kept")
        self.assertGreater(self.tile(land, "fail")[0].min(), 225)
        self.assertFalse(self.tile(land, "fail")[2], "a failed source: a stand-in, built again")

    def test_real_imagery_of_a_later_source_first(self):
        a, _, final = self.tile(land_with(SNOW, (300, 380, 290, 400)), (120, 140, 160))
        self.assertLess(abs(a[60:110, 50:130, 0] - 120).max(), 12)
        self.assertGreater(a[200:, :, 0].min(), 235)
        self.assertTrue(final)

    def test_a_later_source_s_own_black(self):
        a, _, _ = self.tile(land_with(SNOW, (300, 380, 290, 400)), (0, 0, 0))
        self.assertGreater(a.min(), 225)

    def test_narrow_and_noisy_black_is_a_hole_too(self):
        # (5 texels wide; and the z12 JPEG packs' black, speckled to ~14, which nodata_mask's pure 8 x 8 squares missed)
        land = land_with(SNOW, (300, 305, 280, 480), (350, 363, 350, 363), noise=14)
        self.assertIsNone(imagery.nodata_mask(land))
        self.assertGreater(self.tile(land)[0].min(), 225)
        a = self.tile(land, (120, 140, 160))[0]
        self.assertGreater(a[..., 0].min(), 105, "and filled from the later source")

    def test_a_line_three_texels_wide_is_a_hole_too(self):
        land = land_with(SNOW, (300, 303, 280, 480), (320, 440, 350, 353))
        self.assertGreater(self.tile(land)[0].min(), 225)
        self.assertGreater(self.tile(land, (120, 140, 160))[0][..., 0].min(), 105, "and filled from the later source")
        dark = np.zeros((64, 64, 3), np.uint8) + 30         # (a dark place with single black texels has none)
        dark[::3, ::2] = 0
        self.assertIsNone(maptiles.black_holes(dark))

    def test_black_lines_at_a_hole_s_edge_do_not_grey_the_fill(self):
        land = land_with(SNOW, (300, 400, 290, 400), *((280, 300, x, x + 1) for x in range(292, 400, 6)))
        self.assertGreater(self.tile(land)[0][50:140, 40:140].min(), 225)

    def test_a_wide_hole_in_snow_far_north(self):
        """GitHub #1224: at zoom 13 and 63 degrees 300 texels are only 2.6 km (real snow has them, up to 5 km); at 240
        they were taken for the sea and left black. 8 x 8 tiles of snow; a hole wider than the 3 x 3 tiles too."""
        for y0, y1 in ((1100, 1400), (750, 1545)):
            im = HoleImagery(land_with(SNOW, (y0, y1, y0, y1), size=2048), at=FAR_NORTH)
            mt, got = maptiles.MapTiles(im), {}
            for i in range(3, 6):
                for j in range(3, 6):
                    jpeg, src, final, _ = mt.tile(13, FAR_NORTH[0] + j, FAR_NORTH[1] + i)
                    self.assertEqual((src, final), ("bngs2", True))
                    got[i, j] = decode(jpeg)
                    self.assertGreater(got[i, j].min(), 225, (y0, i, j))
            for i in range(3, 6):
                for j in range(3, 5):
                    self.assertLess(abs(got[i, j][:, -1] - got[i, j + 1][:, 0]).max(), 14, "no edge between tiles")
            z16 = mt.tile(16, (FAR_NORTH[0] + 4) * 8 + 3, (FAR_NORTH[1] + 4) * 8 + 3)
            self.assertGreater(decode(z16[0]).min(), 225)

    def test_a_cell_of_the_sea_in_ice_far_north_stays_black(self):
        im = HoleImagery(land_with(SNOW, (500, 1650, 500, 1650), size=2048), at=FAR_NORTH)      # (10 km)
        mt = maptiles.MapTiles(im)
        self.assertIsNone(mt.tile(13, FAR_NORTH[0] + 4, FAR_NORTH[1] + 4), "all sea: no tile, as before")
        for i, j, sea in ((1, 1, np.s_[250:, 250:]), (1, 4, np.s_[250:, :]), (6, 6, np.s_[:100, :100])):
            a = decode(mt.tile(13, FAR_NORTH[0] + j, FAR_NORTH[1] + i)[0])
            self.assertLess(a[sea].max(), 12, (i, j))
        self.assertGreater(a[130:].min(), 225, "its ice stays")

    def test_a_hole_of_8_km_in_snow_and_a_cell_of_the_sea_as_wide(self):
        """GitHub #1224: real salt and ice have holes of 8 km (Lop Nur, Guliya), as wide as the narrowest cells of the
        sea (Athens): the border tells them apart, at zoom 13 and in its coarser zooms. 8 x 8 tiles, 8.2 km."""
        for land, filled in ((SNOW, True), (SEA, False)):
            mt = maptiles.MapTiles(HoleImagery(land_with(land, (550, 1500, 550, 1500), size=2048), at=FAR_NORTH))
            for z, f in ((13, 1), (12, 2), (11, 4)):
                got = {}
                for i in range(1, 5, f):
                    for j in range(1, 5, f):
                        r = mt.tile(z, (FAR_NORTH[0] + j) // f, (FAR_NORTH[1] + i) // f)
                        got[i, j] = decode(r[0]) if r is not None else np.zeros((256, 256, 3), np.uint8)
                if filled:
                    self.assertGreater(min(a.min() for a in got.values()), 225, z)
                    for (i, j), a in got.items():
                        if (i, j + f) in got:
                            self.assertLess(abs(a[:, -1] - got[i, j + f][:, 0]).max(), 14, "no edge between tiles")
                else:
                    self.assertGreater(sum((a.max(axis=2) < 12).sum() for a in got.values()), (450 / f) ** 2, z)

    def test_the_coarser_zoom_s_colour_makes_no_square(self):
        """Its picture is another grey (more rock at its border): blended to the hole's border, no straight edges."""
        rgb = np.full((768, 768, 3), 252, np.uint8)
        rgb[300:480, 290:500] = 0
        hole = maptiles.black_holes(rgb)
        far = np.full_like(rgb, 160), np.where(hole, maptiles.FILLED, 0).astype(np.uint8)
        got = maptiles.fill_bright(rgb, hole, 9.0, far)[0].astype(int)
        self.assertLess(got[380:400, 380:400].max(), 175, "the coarser colour inside")
        self.assertLess(max(np.abs(np.diff(got, axis=k)).max() for k in (0, 1)), 30)

    def test_a_hole_wider_than_a_cell_of_the_sea_in_a_desert(self):
        """The Bodele in Chad: 23 km of white sand. Where no ice can be on the sea the border says it is land."""
        for land, filled in ((SNOW, True), (SEA, False)):
            im = HoleImagery(land_with(land, (300, 1500, 300, 1500), size=2048))    # (42 degrees north, 17 km)
            mt = maptiles.MapTiles(im)
            for z, f in ((13, 1), (11, 4)):
                r = mt.tile(z, (im.X0 + 3) // f, (im.Y0 + 3) // f)
                if filled:
                    self.assertGreater(decode(r[0]).min(), 225)
                elif r is not None:
                    self.assertGreater((decode(r[0]).max(axis=2) < 12).mean(), 0.3)

    def test_the_coarser_zoom_says_what_a_hole_is_whatever_border_shows(self):
        # (dark ground at the part of its border that these 3 x 3 tiles show: they left it black beside a filled tile)
        rgb = np.full((768, 768, 3), 252, np.uint8)
        rgb[:, 300:] = (20, 60, 70)
        rgb[200:, 320:] = 0
        hole = maptiles.black_holes(rgb)
        self.assertEqual(maptiles.fill_bright(rgb, hole, 9.0)[1][600, 600], maptiles.SEA)
        far = np.full_like(rgb, 240), np.where(hole, maptiles.FILLED, 0).astype(np.uint8)
        got, state = maptiles.fill_bright(rgb, hole, 9.0, far)
        self.assertEqual(state[600, 600], maptiles.FILLED)
        self.assertGreater(got[600, 600].min(), 225)

    def test_a_shadow_in_a_1_m_aerial_photo_is_no_hole(self):
        """The aerial packs (bngaer): a narrow black shadow is the picture, and no other source is asked; black past
        the photo's edge still takes the next source's, the packs' own hole there the fill."""
        a = np.full((256, 256, 3), 110, np.uint8)
        a[::2, :, 1] += 6
        a[:, 60:65] = 3
        edge = a.copy()
        edge[:, 128:] = 0
        for pic, asked in ((a, ["bngaer"]), (edge, None)):
            im = HoleImagery(land_with(SNOW, (300, 330, 290, 480)))
            aer = dc_replace(imagery.SOURCES["bngaer"], bounds=None)
            im.chain, s2 = (aer,) + im.chain, im.tiles
            im.tiles = lambda keys, kind="demand": {k: v for q in keys for k, v in (
                {q: imagery.as_tile(pic)} if q[0].name == "bngaer" else s2([q], kind)).items()}
            names = []
            tiles = im.tiles
            im.tiles = lambda keys, kind="demand": names.extend(k[0].name for k in keys) or tiles(keys, kind)
            got, src, final, _ = maptiles.MapTiles(im).tile(17, (self.X << 4) + 5, (self.Y << 4) + 5)
            got = decode(got)
            self.assertEqual((src, final), ("bngaer", True))
            self.assertLess(got[:, 61:64].max(), 40, "the shadow as it is")
            if asked:
                self.assertEqual(names, asked)
            else:
                self.assertGreater(got[:, 140:].min(), 215)

    def test_a_hole_that_fills_all_it_sees_is_the_sea(self):
        # (no border at all to judge by)
        rgb = np.zeros((768, 768, 3), np.uint8)
        self.assertTrue((maptiles.fill_bright(rgb, np.ones((768, 768), bool), 60.0)[1] == maptiles.SEA).all())

    def test_the_coarser_zoom_missing_or_not_read(self):
        land = land_with(SNOW, (1100, 1400, 1100, 1400), (1040, 1060, 1040, 1060), size=2048)
        for far, final in (("none", True), ("fail", False)):
            mt = maptiles.MapTiles(HoleImagery(land, far=far, at=FAR_NORTH))
            a, src, fin, _ = mt.tile(13, FAR_NORTH[0] + 4, FAR_NORTH[1] + 4)
            a = decode(a)
            self.assertEqual(fin, final, "unreadable: a stand-in, built again; none there: nothing better to come")
            self.assertGreater(a[:50, :50].min(), 225, "a small hole by the 3 x 3 tiles alone")
            self.assertLess(a[100:, 100:].max(), 12, "a wide one could be the sea")
            self.assertEqual(len(mt._fills), int(final))

    def test_one_colour_tiles(self):
        # (whole white snow is a "blank" tile: the map stretched a coarser one there; EOX's own picture still first)
        land = np.full((768, 768, 3), 255, np.uint8)
        a, src, final = self.tile(land)
        self.assertEqual((a.min(), src, final), (255, "bngs2", True))
        self.assertEqual(self.tile(land, (120, 140, 160))[1], "eox2016")
        self.assertFalse(self.tile(land, "fail")[2])
        self.assertIsNone(maptiles.MapTiles(HoleImagery(land * 0)).tile(self.Z, self.X, self.Y), "the open sea: none")

    def test_the_fill_is_kept_for_the_tiles_enlarged_from_it(self):
        im = HoleImagery(land_with(SNOW, (300, 480, 290, 480)))
        mt, n, fill = maptiles.MapTiles(im), [], maptiles.fill_bright
        with mock.patch.object(maptiles, "fill_bright", lambda *a: n.append(1) or fill(*a)), \
                mock.patch.object(maptiles, "FILLS_KEPT", 3):
            keys = [(16, self.X * 8 + i, self.Y * 8 + j) for i in (1, 3, 6) for j in (1, 3, 6)]
            mt.tile(*keys[0])
            first = len(n)              # (the tile's and the coarser zoom's)
            with ThreadPoolExecutor(8) as ex:
                got = list(ex.map(lambda k: mt.tile(*k)[0], keys))
            self.assertEqual(len(n), first, "filled once")
            self.assertEqual(got, [mt.tile(*k)[0] for k in keys])
            self.assertEqual(got[4], maptiles.MapTiles(im).tile(*keys[4])[0], "the same picture")
            for y in range(3):
                mt.tile(self.Z, im.X0 + 1, im.Y0 + y)
                self.assertLessEqual(len(mt._fills), 3)
            # another max zoom (or address) of the packs is another Source: not the old one's picture
            n.clear()
            im.chain = tuple(dc_replace(s_, max_zoom=12) if s_.pack else s_ for s_ in im.chain)
            mt.tile(*keys[0])
            self.assertTrue(n)
        # a stand-in is not kept: its neighbour may be read next time
        im = HoleImagery(land_with(SNOW, (40, 80, 40, 80)), fail_beyond=True)
        mt = maptiles.MapTiles(im)
        self.assertFalse(mt.tile(13, im.X0, im.Y0)[2])
        im.fail_beyond = False
        self.assertTrue(mt.tile(13, im.X0, im.Y0)[2])

    def test_enlarged_tiles(self):
        """z16 from the z13 pack: a crop inside the hole, all black, is filled; so is one over its edge, and a later
        source's fill leaves no dark outline of the enlarging's blend."""
        land = land_with(SNOW, (288, 384, 288, 384))
        for eox, low in (("none", 225), ((240, 240, 240), 225)):
            for dx, dy in ((2, 2), (1, 1), (4, 2)):
                a, src, _ = self.tile(land, eox, (16, (self.X << 3) + dx, (self.Y << 3) + dy))
                self.assertEqual(src, "bngs2")
                self.assertGreater(a.min(), low, (eox, dx, dy))

    def test_the_sea_past_a_coast_stays_black(self):
        for name, water in (("dark", SEA), ("muddy", MUD)):          # (in sea ice: the far north's test above)
            a, _, _ = self.tile(land_with(water, (330, 768, 0, 768)))
            self.assertLess(a[85:].max(), 12, name)
            self.assertGreater(a[:60, :, 1].min(), 60, name)
        # white sand by the water, touching the cell for a tenth of its border (real warm coasts: 0.04 at most, there is
        # water between): not smeared into the sea
        land = land_with(SEA, (330, 768, 220, 768))
        land[40:728, 40:200] = land[600:680, 200:220] = SNOW
        self.assertLess(self.tile(land)[0][85:].max(), 12)

    def test_a_white_roof_s_hole_in_a_city_and_dark_water(self):
        self.assertGreater(self.tile(land_with(ROOFS, (300, 314, 300, 314)))[0].min(), 70)
        self.assertLess(self.tile(land_with(DEEP, (300, 314, 300, 314)))[0][48:54, 48:54].max(), 12,
                        "a small black patch in deep water: as it is")

    def test_a_wide_hole_in_salt_and_a_mountain_s_shadow(self):
        # (open on one side of the 3 x 3 tiles, so the border's colours tell: tan salt is bright in red; the picture's own
        # black, round it dark forest with some snow, is left)
        salt = land_with((232, 196, 160), (300, 420, 290, 900), size=1280)
        self.assertGreater(self.tile(salt)[0].min(), 140)
        shadow = land_with((34, 52, 30), (300, 420, 290, 900), size=1280)
        shadow[:300, 290:320] = SNOW
        self.assertLess(self.tile(shadow)[0][60:150, 60:].max(), 12)

    def test_neighbouring_tiles_agree_across_their_edge(self):
        # (a hole over the middle tile's east edge, snow west of it, rock east: each alone saw another border)
        land = land_with(SNOW, (300, 400, 440, 600))
        land[:, 540:][land[:, 540:].max(axis=2) > 6] = (120, 110, 100)
        im = HoleImagery(land)
        a, b = (decode(maptiles.MapTiles(im).tile(self.Z, self.X + d, self.Y)[0]) for d in (0, 1))
        self.assertGreater(min(a.min(), b.min()), 60)
        self.assertLess(abs(a[50:140, -1] - b[50:140, 0]).mean(), 8)

    def test_a_neighbour_that_cannot_be_read(self):
        land = land_with(SNOW, (40, 80, 40, 80))
        a, _, final = self.tile(land, at=(13, HoleImagery.X0, HoleImagery.Y0), fail_beyond=True)
        self.assertGreater(a.min(), 225)
        self.assertFalse(final, "judged alone: a stand-in")

    def test_no_hole_costs_nothing_more(self):
        im = HoleImagery(land_with(SNOW))
        maptiles.MapTiles(im).tile(self.Z, self.X, self.Y)
        self.assertEqual(im.calls, [("bngs2", self.Z, self.X, self.Y, maptiles.FETCH_KIND)])
        self.assertIsNone(maptiles.black_holes(land_with(SNOW)))


class LayersTest(unittest.TestCase):
    def test_paths(self):
        root = os.path.join("r", "maptiles")
        self.assertEqual(maptiles.tile_path(root, "sat", 3, 2, 1), os.path.join(root, "3", "2", "1.jpg"))
        self.assertEqual(maptiles.tile_path(root, "map", 3, 2, 1), os.path.join(root, "map", "3", "2", "1.jpg"))
        self.assertEqual(maptiles.tile_path(root, "labels", 3, 2, 1), os.path.join(root, "labels", "3", "2", "1.png"))
        with self.assertRaises(KeyError):
            maptiles.tile_path(root, "osm", 3, 2, 1)

    def test_eox_layers_not_imagery_choices(self):
        for src in maptiles.LAYER_SOURCES.values():
            self.assertNotIn(src.name, imagery.SOURCES)
            self.assertTrue(src.url.startswith("https://tiles.maps.eox.at/"))
            self.assertIn("OpenStreetMap", src.attribution)

    def test_map_layer_native_and_overzoomed(self):
        img = FakeImagery()
        t = maptiles.MapTiles(img)
        jpeg, final, _ = t.layer_tile("map", 12, 1176, 1561)
        self.assertTrue(final)
        self.assertEqual(img.calls[-1], ("eoxmap", 12, 1176, 1561, maptiles.FETCH_KIND))
        self.assertEqual(jpeg[:2], b"\xff\xd8")
        # z16 from the z14 tile: the bottom row of its 4 x 4 children has rows 192..255 of the gradient
        a = decode(t.layer_tile("map", 16, (100 << 2) + 1, (200 << 2) + 3)[0])
        self.assertEqual(img.calls[-1][:4], ("eoxmap", 14, 100, 200))
        self.assertEqual(a.shape, (256, 256, 3))
        self.assertTrue(185 <= a[:, :, 1].mean() <= 230, a[:, :, 1].mean())

    def test_labels_keep_transparency(self):
        img = FakeImagery()
        t = maptiles.MapTiles(img)
        png = t.layer_tile("labels", 10, 5, 7)[0]
        self.assertEqual(png[:4], b"\x89PNG")
        a = np.asarray(Image.open(io.BytesIO(png)).convert("RGBA"))
        self.assertEqual(a[10, 10, 3], 255)
        self.assertEqual(a[200, 200, 3], 0)
        # overzoomed: the top-left child of the opaque quarter is all opaque, the bottom-right one all clear
        tl = np.asarray(Image.open(io.BytesIO(t.layer_tile("labels", 15, 100 << 1, 200 << 1)[0])).convert("RGBA"))
        self.assertEqual(img.calls[-1][:4], ("eoxlabels", 14, 100, 200))
        self.assertTrue((tl[8:-8, 8:-8, 3] == 255).all())
        br = np.asarray(Image.open(io.BytesIO(t.layer_tile("labels", 15, (100 << 1) + 1, (200 << 1) + 1)[0])).convert("RGBA"))
        self.assertTrue((br[..., 3] == 0).all())

    def test_missing_and_failing_layers(self):
        self.assertIsNone(maptiles.MapTiles(FakeImagery(missing=("eoxmap",))).layer_tile("map", 5, 1, 1))
        with self.assertRaises(imagery.ImageryError):
            maptiles.MapTiles(FakeImagery(fail=("eoxlabels",))).layer_tile("labels", 5, 1, 1)
        self.assertEqual(maptiles.MapTiles(FakeImagery()).layer_tile("sat", 12, 1170, 1566)[0][:2], b"\xff\xd8")


class LazyImagery(FakeImagery):
    """FakeImagery with a lazy regional source (md6in): its tile is undecided until fetch_lazy_tile, which `fetch`
    says how to answer: "data", "none", "fail" or "nothing" (still undecided after)."""

    def __init__(self, fetch="data", state="todo", until=None):
        super().__init__(chain=("md6in", "usgs", "eox2016"))
        self.fetch, self.state, self.until, self.fetched = fetch, state, until, []

    def lazy_tile_state(self, key):
        return self.state, (self.until if self.state == "none" else None)

    def fetch_lazy_tile(self, key):
        self.fetched.append(key[1:])
        if self.fetch == "fail":
            raise imagery.ImageryError("md down")
        if self.fetch in ("data", "none"):
            self.state = self.fetch
        return True

    def tiles(self, keys, kind="demand"):
        out = super().tiles(keys, kind)
        for k in keys:
            if k[0].name == "md6in" and self.state == "data":
                a = np.zeros((256, 256, 3), np.uint8)
                a[..., 0] = 20
                a[..., 1] = np.arange(256, dtype=np.uint8)[:, None]
                out[k] = imagery.as_tile(a)
        return out


class StandInTest(unittest.TestCase):
    """A tile from a later source standing in for a better one that could not be read now is not final (Fells Point,
    2026-11-13: an 8x enlarged Sentinel-2 tile kept for good beside sharp MD iMAP tiles on the car screen)."""
    Z, X, Y = 17, 37649, 49959          # Fells Point, Baltimore: inside md6in

    def test_lazy_tile_fetched_on_demand(self):
        img = LazyImagery("data")
        _, src, final, _ = maptiles.MapTiles(img).tile(self.Z, self.X, self.Y)
        self.assertEqual((src, final), ("md6in", True))
        self.assertEqual(img.fetched, [(self.Z, self.X, self.Y)])

    def test_known_missing_lazy_tile_is_final(self):
        img = LazyImagery(state="none")
        _, src, final, until = maptiles.MapTiles(img).tile(self.Z, self.X, self.Y)
        self.assertEqual((src, final, until), ("usgs", True, None), "nothing there for good: the next source is the tile")
        self.assertEqual(img.fetched, [], "decided already: not fetched")

    def test_failed_or_undecided_lazy_tile_is_a_stand_in(self):
        for fetch in ("fail", "nothing"):
            _, src, final, until = maptiles.MapTiles(LazyImagery(fetch)).tile(self.Z, self.X, self.Y)
            self.assertEqual((src, final, until), ("usgs", False, None), fetch)
        _, src, final, _ = maptiles.MapTiles(LazyImagery("none")).tile(self.Z, self.X, self.Y)
        self.assertEqual((src, final), ("usgs", True), "nothing there for good after the fetch: the next source is the tile")

    def test_an_expiring_nothing_there_keeps_the_next_source_a_stand_in(self):
        # (review of a9a978a9: a miss with a TTL, an expired one reused while its host is down: the better source may
        # come back, so the later source's tile is kept only until then)
        t = time.time() + 3600
        _, src, final, until = maptiles.MapTiles(LazyImagery(state="none", until=t)).tile(self.Z, self.X, self.Y)
        self.assertEqual((src, final, until), ("usgs", False, t))
        _, src, final, until = maptiles.MapTiles(LazyImagery("none", until=t)).tile(self.Z, self.X, self.Y)
        self.assertEqual((src, final, until), ("usgs", False, t), "decided by the fetch, with its expiry")


class FakeLayers:
    """MapTiles.layer_tile with a delay per tile, a gate the first build waits on, and tiles with nothing."""

    def __init__(self, delay=0.0, gate=None, missing=(), fail=(), stand_in=()):
        self.delay, self.gate = delay, gate
        self.missing, self.fail, self.stand_in = set(missing), set(fail), set(stand_in)
        self.stand_in_until = None
        self.calls = []
        self.lock = threading.Lock()

    def layer_tile(self, layer, z, x, y):
        with self.lock:
            self.calls.append((layer, z, x, y))
        if self.gate is not None:
            self.gate.wait(5)
        time.sleep(self.delay)
        if (layer, z, x, y) in self.fail:
            raise imagery.ImageryError("down")
        if (layer, z, x, y) in self.missing:
            return None
        if (layer, z, x, y) in self.stand_in:
            return b"blur", False, self.stand_in_until
        return b"tile", True, None


class ChainLayers(FakeLayers):
    """FakeLayers whose chain has a digest (MapTiles.chain_digest)."""

    def __init__(self, digest, **kw):
        super().__init__(**kw)
        self.digest = digest

    def chain_digest(self):
        return self.digest


class HeldLayers:
    """MapTiles.layer_tile that holds each build until release(key) / release_all(); counts builds running at once."""

    def __init__(self):
        self.cv = threading.Condition()
        self.building = []          # keys in layer_tile, in the order they started
        self.released = set()
        self.all = False
        self.peak = 0

    def layer_tile(self, layer, z, x, y):
        key = (layer, z, x, y)
        with self.cv:
            self.building.append(key)
            self.peak = max(self.peak, len(self.building))
            self.cv.notify_all()
            self.cv.wait_for(lambda: self.all or key in self.released, 60)
            self.building.remove(key)
            self.cv.notify_all()
        return b"tile", True, None

    def building_keys(self):
        with self.cv:
            return list(self.building)

    def wait_building(self, n, timeout=30):
        with self.cv:
            return self.cv.wait_for(lambda: len(self.building) >= n, timeout)

    def release(self, key):
        with self.cv:
            self.released.add(key)
            self.cv.notify_all()

    def release_all(self):
        with self.cv:
            self.all = True
            self.cv.notify_all()


class TileFilesTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.done = []
        self.cv = threading.Condition()

    def ready(self, key, ok):
        with self.cv:
            self.done.append((key, ok, time.monotonic()))
            self.cv.notify_all()

    def wait_for(self, n, timeout=5):
        with self.cv:
            self.assertTrue(self.cv.wait_for(lambda: len(self.done) >= n, timeout), self.done)

    def test_concurrent_and_each_said_at_once(self):
        # 12 tiles: one by one (the old map_tiles) the first was said after all 12 were built. Measured by order, not by
        # the clock (gate 293: "first tile after 4.17 s" of 0.2 s sleeps, the test process starved under SCHED_IDLE):
        # every build is held until the test lets it go, so a tile said only at the end, or built one at a time, waits
        # here for good.
        fake = HeldLayers()
        tf = maptiles.TileFiles(fake, self.root, self.ready, workers=6)
        self.addCleanup(tf.close)
        self.addCleanup(fake.release_all)
        keys = [("sat", 12, x, 1561) for x in range(1170, 1182)]
        tf.request(keys)
        self.assertTrue(fake.wait_building(6), f"6 workers, building at once: {fake.peak}")
        self.assertEqual(fake.peak, 6, "never more builds at once than workers")
        self.assertEqual(tf.pending(), (6, 6))
        first = fake.building_keys()[0]
        fake.release(first)
        self.wait_for(1, timeout=30)
        self.assertEqual(self.done[0][:2], (first, True), "the first tile done is said at once")
        self.assertEqual(len(self.done), 1, "the others are still being built (held)")
        self.assertTrue(fake.wait_building(6), "a freed worker takes the next queued tile")
        self.assertEqual(fake.peak, 6)
        fake.release_all()
        self.wait_for(12, timeout=30)
        self.assertEqual(sorted(k for k, _, _ in self.done), sorted(keys))
        self.assertTrue(all(ok for _, ok, _ in self.done))
        for k in keys:
            with open(maptiles.tile_path(self.root, *k), "rb") as f:
                self.assertEqual(f.read(), b"tile")
        self.assertEqual(tf.pending(), (0, 0))

    def test_newest_request_first_older_dropped(self):
        gate = threading.Event()
        fake = FakeLayers(gate=gate)
        tf = maptiles.TileFiles(fake, self.root, self.ready, workers=1)
        self.addCleanup(tf.close)
        old = [("sat", 10, x, 5) for x in range(5)]
        tf.request(old)
        for _ in range(100):                    # the first one is being built (waiting on the gate)
            if fake.calls:
                break
            time.sleep(0.01)
        new = [("map", 11, 3, 3), ("labels", 11, 3, 3), ("sat", 10, 3, 5)]
        tf.request(new)
        gate.set()
        self.wait_for(4)
        self.assertEqual([k for k, _, _ in self.done], [old[0]] + new)
        self.assertEqual(fake.calls, [old[0]] + new)     # old 1, 2, 4 never started
        self.assertEqual(tf.stats["dropped"], 3)
        self.assertTrue(os.path.exists(maptiles.tile_path(self.root, "labels", 11, 3, 3)))
        # an empty request cancels what is queued
        fake.gate = threading.Event()
        tf.request([("sat", 9, 1, 1), ("sat", 9, 2, 1)])
        for _ in range(100):                    # 9/1/1 is being built
            if len(fake.calls) == 5:
                break
            time.sleep(0.01)
        tf.request([])
        fake.gate.set()
        self.wait_for(5)
        time.sleep(0.05)
        self.assertEqual(len(self.done), 5)

    def test_files_there_are_not_built_again(self):
        fake = FakeLayers()
        k = ("map", 8, 1, 2)
        p = maptiles.tile_path(self.root, *k)
        os.makedirs(os.path.dirname(p))
        with open(p, "wb") as f:
            f.write(b"old")
        tf = maptiles.TileFiles(fake, self.root, self.ready, workers=2)
        self.addCleanup(tf.close)
        tf.request([k])
        self.wait_for(1)
        self.assertEqual(self.done[0][:2], (k, True))
        self.assertEqual(fake.calls, [])

    def test_failed_and_missing_wait_before_asked_again(self):
        now = [100.0]
        bad, none = ("sat", 12, 1, 1), ("map", 12, 2, 2)
        fake = FakeLayers(missing=(none,), fail=(bad,))
        tf = maptiles.TileFiles(fake, self.root, self.ready, workers=2, retry_s=4.0, clock=lambda: now[0])
        self.addCleanup(tf.close)
        tf.request([bad, none])
        self.wait_for(2)
        self.assertEqual({(k, ok) for k, ok, _ in self.done}, {(bad, False), (none, False)})
        tf.request([bad, none])                 # within retry_s: not asked
        time.sleep(0.1)
        self.assertEqual(len(fake.calls), 2)
        now[0] += 5
        tf.request([bad, none])
        self.wait_for(4)
        self.assertEqual(len(fake.calls), 4)
        self.assertFalse(os.path.exists(maptiles.tile_path(self.root, *bad)))

    def test_stand_in_kept_apart_and_built_again(self):
        now = [100.0]
        k = ("sat", 17, 5, 6)
        fake = FakeLayers(stand_in=(k,))
        tf = maptiles.TileFiles(fake, self.root, self.ready, workers=1, clock=lambda: now[0])
        self.addCleanup(tf.close)
        tf.request([k])
        self.wait_for(1)
        real, prov = maptiles.tile_path(self.root, *k), maptiles.prov_path(self.root, 17, 5, 6)
        self.assertEqual(self.done[0][:2], (k, True))
        self.assertFalse(os.path.exists(real), "a stand-in never takes the tile's own path")
        with open(prov, "rb") as f:
            self.assertEqual(f.read(), b"blur")
        tf.request([k])                         # (the mod asks again while it shows the stand-in)
        time.sleep(0.1)
        self.assertEqual(len(fake.calls), 1, "not built again before PROV_RETRY_S")
        now[0] += maptiles.PROV_RETRY_S[0] + 0.1
        tf.request([k])
        self.wait_for(2)
        self.assertEqual(len(fake.calls), 2)
        self.assertFalse(os.path.exists(real))
        now[0] += maptiles.PROV_RETRY_S[0] + 0.1
        tf.request([k])
        time.sleep(0.1)
        self.assertEqual(len(fake.calls), 2, "the second wait is longer")
        fake.stand_in.clear()                   # the better source answers now
        now[0] += maptiles.PROV_RETRY_S[1]
        tf.request([k])
        self.wait_for(3)
        with open(real, "rb") as f:
            self.assertEqual(f.read(), b"tile")
        self.assertFalse(os.path.exists(prov), "the stand-in's file goes once the tile is there")
        self.assertEqual(tf.stats["stand_in"], 2)

    def test_stand_in_built_again_once_the_better_source_s_absence_ends(self):
        now, wall = [100.0], [1000.0]
        k = ("sat", 17, 7, 8)
        fake = FakeLayers(stand_in=(k,))
        fake.stand_in_until = wall[0] + 3.0         # (the better source's miss ends in 3 s, before PROV_RETRY_S[0])
        tf = maptiles.TileFiles(fake, self.root, self.ready, workers=1, clock=lambda: now[0], wall=lambda: wall[0])
        self.addCleanup(tf.close)
        tf.request([k])
        self.wait_for(1)
        now[0] += 2.0
        tf.request([k])
        time.sleep(0.1)
        self.assertEqual(len(fake.calls), 1, "not before the absence ends")
        now[0] += 1.5
        fake.stand_in.clear()
        tf.request([k])
        self.wait_for(2)
        self.assertTrue(os.path.exists(maptiles.tile_path(self.root, *k)), "the better source's tile, as the tile")

    def test_old_sat_files_swept_once(self):
        def put(p, mtime=None):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(b"x")
            if mtime is not None:
                os.utime(p, (mtime, mtime))
        t0 = time.time()
        old_sat = maptiles.tile_path(self.root, "sat", 17, 1, 2)
        new_sat = maptiles.tile_path(self.root, "sat", 17, 1, 3)
        old_map = maptiles.tile_path(self.root, "map", 12, 1, 2)
        old_prov = maptiles.prov_path(self.root, 17, 1, 4)
        put(old_sat, t0 - 100)
        put(new_sat, t0 + 5)
        put(old_map, t0 - 100)
        put(old_prov, t0 - 100)
        self.assertEqual(maptiles.sweep_sat(self.root, t0, gap_s=0), 1)
        self.assertFalse(os.path.exists(old_sat))
        self.assertTrue(all(os.path.exists(p) for p in (new_sat, old_map, old_prov)))
        put(old_sat, t0 - 100)
        self.assertEqual(maptiles.sweep_sat(self.root, t0, gap_s=0), 0, "once: the format file says it is done")
        self.assertTrue(os.path.exists(old_sat))
        self.assertEqual(maptiles.prune(self.root, keep=0, gap_s=0), 4, "prune never removes the format file")

    def test_sat_files_swept_when_the_chain_changes(self):
        # (Codex r1 finding 5 on #1613: a final "sat" tile built before a new source joined the chain was kept for good;
        # the mod asks only for missing files and the server returns a file that is there, so the new source never
        # showed. The format file names the chain's digest; another one sweeps the old files once.)
        def put(p, mtime):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(b"x")
            os.utime(p, (mtime, mtime))
        marker = os.path.join(self.root, maptiles.FORMAT_FILE)
        da = maptiles.chain_digest(["bngs2", "eox2016"])
        db = maptiles.chain_digest(["flanders", "bngs2", "eox2016"])
        self.assertNotEqual(da, db)
        self.assertEqual(len(da), 12)
        self.assertNotEqual(da, maptiles.chain_digest(["eox2016", "bngs2"]), "the chain's order counts")
        t0 = time.time()
        sat = maptiles.tile_path(self.root, "sat", 17, 1, 2)
        others = [maptiles.tile_path(self.root, "map", 12, 1, 2), maptiles.tile_path(self.root, "labels", 12, 1, 2),
                  maptiles.prov_path(self.root, 17, 1, 4)]
        put(sat, t0 - 100)
        for p in others:
            put(p, t0 - 100)
        with open(marker, "w") as f:
            f.write(f"{maptiles.SAT_FORMAT} {da}")
        self.assertEqual(maptiles.sweep_sat(self.root, t0, gap_s=0, digest=da), 0, "the same chain: kept")
        self.assertTrue(os.path.exists(sat))
        self.assertEqual(maptiles.sweep_sat(self.root, t0, gap_s=0, digest=db), 1, "another chain: swept")
        self.assertFalse(os.path.exists(sat))
        self.assertTrue(all(os.path.exists(p) for p in others), "stand-ins and the other layers never touched")
        with open(marker) as f:
            self.assertEqual(f.read(), f"{maptiles.SAT_FORMAT} {db}", "the marker names the new chain")
        put(sat, t0 - 100)
        self.assertEqual(maptiles.sweep_sat(self.root, t0, gap_s=0, digest=db), 0, "once")
        self.assertTrue(os.path.exists(sat))
        # an older marker without a digest (a bare number, written before) reads as another chain: swept once
        with open(marker, "w") as f:
            f.write(str(maptiles.SAT_FORMAT))
        self.assertEqual(maptiles.sweep_sat(self.root, t0, gap_s=0, digest=db), 1, "a bare format number: swept")
        put(sat, t0 - 100)
        self.assertEqual(maptiles.sweep_sat(self.root, t0, gap_s=0, digest=db), 0, "a bare one: swept once")
        # a marker that cannot be read (garbage, a folder): swept, never kept as if it matched
        for bad in (b"\xff\xfe junk", b"%d " % maptiles.SAT_FORMAT + db.encode() + b" extra", b""):
            with open(marker, "wb") as f:
                f.write(bad)
            put(sat, t0 - 100)
            self.assertEqual(maptiles.sweep_sat(self.root, t0, gap_s=0, digest=db), 1, bad)
        os.remove(marker)
        os.mkdir(marker)
        self.addCleanup(lambda: os.path.isdir(marker) and os.rmdir(marker))
        put(sat, t0 - 100)
        self.assertEqual(maptiles.sweep_sat(self.root, t0, gap_s=0, digest=db), 1, "a folder as the marker: swept")
        self.assertTrue(all(os.path.exists(p) for p in others))

    def test_files_of_the_format_with_black_holes_are_swept(self):
        # (GitHub #1224: a tile saved with the packs' black holes, "3 <this chain>", was shown for good)
        digest = maptiles.chain_digest(["bngs2", "eox2016"])
        sat = maptiles.tile_path(self.root, "sat", 13, 7973, 5196)
        os.makedirs(os.path.dirname(sat))
        with open(sat, "wb") as f:
            f.write(b"black")
        with open(os.path.join(self.root, maptiles.FORMAT_FILE), "w") as f:
            f.write(f"3 {digest}")
        self.assertEqual(maptiles.sweep_sat(self.root, time.time() + 5, gap_s=0, digest=digest), 1)
        self.assertFalse(os.path.exists(sat))
        with open(os.path.join(self.root, maptiles.FORMAT_FILE)) as f:
            self.assertEqual(f.read(), f"4 {digest}")

    def test_tile_files_sweep_with_the_map_chain_s_digest(self):
        # TileFiles' sweep (the first request) uses the map's own chain (MapTiles.chain_digest), not the ground's
        mt = maptiles.MapTiles(FakeImagery(chain=("bngs2", "eox2016")))
        self.assertEqual(mt.chain_digest(), maptiles.chain_digest(["bngs2", "eox2016"]))
        old = time.time() - 100
        sat = maptiles.tile_path(self.root, "sat", 17, 1, 2)
        os.makedirs(os.path.dirname(sat))
        with open(sat, "wb") as f:
            f.write(b"x")
        os.utime(sat, (old, old))
        marker = os.path.join(self.root, maptiles.FORMAT_FILE)
        with open(marker, "w") as f:
            f.write(f"{maptiles.SAT_FORMAT} {maptiles.chain_digest(['eox2016'])}")
        tf = maptiles.TileFiles(mt, self.root, self.ready, workers=1)
        self.addCleanup(tf.close)
        tf.request([("map", 3, 1, 1)])
        want = f"{maptiles.SAT_FORMAT} {mt.chain_digest()}"
        deadline = time.monotonic() + 5
        got = None
        while time.monotonic() < deadline:
            with open(marker) as f:
                got = f.read()
            if got == want and not os.path.exists(sat):
                break
            time.sleep(0.02)
        self.assertFalse(os.path.exists(sat), "the old chain's tile swept")
        self.assertEqual(got, want)

    def _old_sat(self, z=17, x=1, y=2, age=100):
        p = maptiles.tile_path(self.root, "sat", z, x, y)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"x")
        t = time.time() - age
        os.utime(p, (t, t))
        return p

    def test_start_sweep_before_any_request(self):
        # (Codex r1 P2-1 on slice M: a view whose tiles were all cached never asked for one, so the sweep never ran.)
        # start_sweep (the server's start): the old chain's marker is withdrawn before it returns, the files go on a
        # thread, with no tile asked for.
        from unittest import mock
        mt = maptiles.MapTiles(FakeImagery(chain=("bngs2", "eox2016")))
        sat = self._old_sat()
        marker = os.path.join(self.root, maptiles.FORMAT_FILE)
        old = maptiles.chain_digest(["eox2016"])
        with open(marker, "w") as f:
            f.write(f"{maptiles.SAT_FORMAT} {old}")
        gate, real = threading.Event(), maptiles.sweep_sat

        def held(*a, **k):
            gate.wait(5)
            return real(*a, **k)
        with mock.patch.object(maptiles, "sweep_sat", held):
            tf = maptiles.TileFiles(mt, self.root, self.ready, workers=1)
            self.addCleanup(tf.close)
            tf.start_sweep()
            self.assertEqual(maptiles._read_marker(marker), (0, None), "withdrawn at once: never valid for chain A")
            self.assertTrue(os.path.exists(sat))
            gate.set()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and (os.path.exists(sat) or
                                                   maptiles._read_marker(marker) != (3, mt.chain_digest())):
                time.sleep(0.02)
        self.assertFalse(os.path.exists(sat), "swept without any request")
        self.assertEqual(maptiles._read_marker(marker), (maptiles.SAT_FORMAT, mt.chain_digest()))
        self.assertEqual(tf.stats["built"] + tf.stats["had"], 0)

    def test_a_failed_delete_leaves_the_migration_pending(self):
        # (Codex r1 P2-3 on slice M: a tile another process held open was kept and the new marker written anyway, so
        # the old tile stayed for good.)
        from unittest import mock
        db = maptiles.chain_digest(["flanders", "eox2016"])
        marker = os.path.join(self.root, maptiles.FORMAT_FILE)
        for fd in (True, False):
            if fd and not maptiles._DIR_FD:
                continue
            with open(marker, "w") as f:
                f.write(f"{maptiles.SAT_FORMAT} {maptiles.chain_digest(['eox2016'])}")
            held, free = self._old_sat(17, 1, 2), self._old_sat(17, 1, 3)
            real_unlink, real_remove = os.unlink, os.remove

            def busy(path, *a, real=None, **k):
                if str(path).endswith("2.jpg"):
                    raise PermissionError(13, "in use")
                return real(path, *a, **k)
            with mock.patch.object(maptiles, "_DIR_FD", fd), \
                    mock.patch("os.unlink", lambda p, *a, **k: busy(p, *a, real=real_unlink, **k)), \
                    mock.patch("os.remove", lambda p, *a, **k: busy(p, *a, real=real_remove, **k)):
                self.assertEqual(maptiles.sweep_sat(self.root, time.time(), gap_s=0, digest=db), 1)
            self.assertTrue(os.path.exists(held))
            self.assertFalse(os.path.exists(free))
            self.assertEqual(maptiles._read_marker(marker), (0, None), "not published: retried")
            with mock.patch.object(maptiles, "_DIR_FD", fd):
                self.assertEqual(maptiles.sweep_sat(self.root, time.time(), gap_s=0, digest=db), 1, "the retry")
            self.assertFalse(os.path.exists(held))
            self.assertEqual(maptiles._read_marker(marker), (maptiles.SAT_FORMAT, db))

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() != 0, "a folder root can still read")
    def test_an_unreadable_folder_leaves_the_migration_pending(self):
        from unittest import mock
        db = maptiles.chain_digest(["flanders", "eox2016"])
        marker = os.path.join(self.root, maptiles.FORMAT_FILE)
        self._old_sat(17, 1, 2)
        locked = os.path.dirname(self._old_sat(16, 5, 6))
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o755)
        for fd in (True, False):
            if fd and not maptiles._DIR_FD:
                continue
            with mock.patch.object(maptiles, "_DIR_FD", fd):
                maptiles.sweep_sat(self.root, time.time(), gap_s=0, digest=db)
            self.assertEqual(maptiles._read_marker(marker), (0, None), f"a column not read: not published (fd={fd})")

    def test_an_interrupted_migration_is_swept_again(self):
        # (Codex r1 P2-4 on slice M: marker A, chain B's sweep stopped half way while a B tile was written; a restart
        # with chain A found marker A valid and kept the B tile.) The marker is withdrawn before the first delete, so
        # any later start sweeps again: every file written before it, whichever chain wrote it.
        da = maptiles.chain_digest(["eox2016"])
        db = maptiles.chain_digest(["flanders", "eox2016"])
        marker = os.path.join(self.root, maptiles.FORMAT_FILE)
        with open(marker, "w") as f:
            f.write(f"{maptiles.SAT_FORMAT} {da}")
        for i in range(3):
            self._old_sat(17, 1, i)

        def killed(_s):
            raise SystemExit("server stopped")
        with self.assertRaises(SystemExit):
            maptiles.sweep_sat(self.root, time.time(), gap_s=1, sleep=killed, digest=db)
        b_tile = self._old_sat(17, 2, 9, age=-1)       # chain B's tile, written during its sweep
        self.assertEqual(maptiles._read_marker(marker), (0, None), "never valid for A (or B) half way")
        self.assertEqual(maptiles.sweep_sat(self.root, time.time() + 5, gap_s=0, digest=da), 3, "restarted with A")
        self.assertFalse(os.path.exists(b_tile), "B's tile does not survive under A")
        self.assertEqual(maptiles._read_marker(marker), (maptiles.SAT_FORMAT, da))

    # New Zealand's photos (imagery.PLACE_KEYED) joining, moving in or leaving the chain: only the tiles they can have
    # drawn are swept, not every player's worldwide
    PLAIN, PHOTOS, MOVED = (("bngs2", "usgs", "eox2016"), ("bngs2", "nzortho", "usgs", "eox2016"),
                            ("nzortho", "bngs2", "usgs", "eox2016"))
    NZ_TILES = ((0, 0, 0), (5, 31, 20), (12, 4036, 2564), (17, 129171, 82069), (18, 258342, 164139))     # (Wellington)
    FAR_TILES = ((5, 16, 10), (12, 2100, 1300), (17, 67000, 44000), (17, 1, 2), (18, 0, 0))

    def _marker(self, text=None):
        p = os.path.join(self.root, maptiles.FORMAT_FILE)
        if text is not None:
            with open(p, "w") as f:
                f.write(text)
        with open(p) as f:
            return f.read()

    def _put_places(self):
        return [self._old_sat(*t) for t in self.NZ_TILES], [self._old_sat(*t) for t in self.FAR_TILES]

    def _sweep(self, chain, **kw):
        return maptiles.sweep_sat(self.root, time.time(), **{"gap_s": 0, "digest": maptiles.chain_digest(chain), **kw})

    def _left(self, paths):
        return [os.path.relpath(p, self.root) for p in paths if os.path.exists(p)]

    def test_a_place_source_sweeps_only_its_place(self):
        base = hashlib.sha1("\n".join(self.PLAIN).encode()).hexdigest()[:12]      # (what released versions wrote)
        self.assertEqual(maptiles.chain_digest(self.PLAIN), base)
        for fd in (True, False):
            if fd and not maptiles._DIR_FD:
                continue
            with mock.patch.object(maptiles, "_DIR_FD", fd):
                self._marker(f"4 {base}")
                for chain, want in ((self.PHOTOS, f"4 {base} nzortho@1"), (self.MOVED, f"4 {base} nzortho@0"),
                                    (self.PLAIN, f"4 {base}")):
                    with self.subTest(fd=fd, chain=chain):
                        near, far = self._put_places()
                        self.assertEqual(self._sweep(chain), len(near))
                        self.assertEqual((self._left(near), len(self._left(far))), ([], len(far)))
                        self.assertEqual(self._marker(), want)
                        near, far = self._put_places()
                        self.assertEqual(self._sweep(chain), 0, "once")

    def test_any_other_change_sweeps_everything(self):
        base = maptiles.chain_digest(self.PLAIN)
        old_full = hashlib.sha1("\n".join(self.PHOTOS).encode()).hexdigest()[:12]     # (DEV builds with the photos)
        other = maptiles.chain_digest(("flanders", *self.PLAIN))
        for have in (f"4 {other}", f"4 {other} nzortho@1", f"3 {base}", f"3 {base} nzortho@1", f"4 {old_full}", "4",
                     f"migrating {base}", f"4 {base} nzortho", f"4 {base} elsewhere@1", f"4 {base} nzortho@1 junk"):
            with self.subTest(have=have):
                near, far = self._put_places()
                self._marker(have)
                self.assertEqual(self._sweep(self.PHOTOS), len(near) + len(far))
                self.assertEqual(self._marker(), f"4 {base} nzortho@1")

    def test_a_stopped_place_sweep_goes_on(self):
        # stopped after its first file: the next start, whatever its chain, sweeps the place again and nothing else
        base = maptiles.chain_digest(self.PLAIN)

        def killed(_s):
            raise SystemExit("server stopped")
        for first, then in ((self.PHOTOS, self.PHOTOS), (self.PHOTOS, self.PLAIN), (self.PLAIN, self.PHOTOS),
                            (self.PHOTOS, self.MOVED)):
            with self.subTest(first=first, then=then):
                near, far = self._put_places()
                self._marker(f"4 {base}" if first is self.PHOTOS else f"4 {base} nzortho@1")
                with self.assertRaises(SystemExit):
                    self._sweep(first, gap_s=1, sleep=killed)
                self.assertEqual(self._marker(), f"4 {base} nzortho@-")
                self.assertEqual(len(self._left(near)), len(near) - 1)
                near, _ = self._put_places()                    # (one of them built meanwhile, by either chain)
                self.assertEqual(maptiles.begin_sweep(self.root, maptiles.chain_digest(then)), "pending")
                self.assertEqual(self._sweep(then), len(near))
                self.assertEqual((self._left(near), len(self._left(far))), ([], len(far)))
                self.assertEqual(self._marker(), "4 " + maptiles.chain_digest(then))
        self._marker(f"4 {base} nzortho@-")
        self.assertEqual(maptiles.begin_sweep(self.root), "pending", "certified for no chain")

    def test_a_downgrade_and_the_upgrade_after_it(self):
        # A released version reads one or two words: more is garbled to it, so it sweeps everything and marks its own
        def released(text):
            parts = text.split()
            return int(parts[0]) if len(parts) in (1, 2) and parts[0].isdigit() else 0
        base = maptiles.chain_digest(self.PLAIN)
        for text in (f"4 {base} nzortho@1", f"4 {base} nzortho@-"):
            self.assertEqual(released(text), 0)
        near, far = self._put_places()
        self._marker(f"4 {base}")                               # (its sweep done: tiles without the photos)
        self._sweep(self.PHOTOS)
        self.assertEqual((self._left(near), len(self._left(far))), ([], len(far)))
        near, far = self._put_places()
        self._marker(f"migrating {base}")                       # (its sweep stopped: any tile may be there)
        self.assertEqual(self._sweep(self.PHOTOS), len(near) + len(far))

    def test_the_place_s_edge(self):
        # Tiles that only touch the bounds are in, the tiles beside those not; and z18 tiles outside them that are a
        # quarter of a z17 photo inside
        src = S["nzortho"]
        with mock.patch.dict(S, nzortho=dc_replace(src, bounds=(0.0, 0.0, imagery.tile_lat(3, 2), 45.0))):
            def drawn(z, x, y):
                return maptiles._drawn_by({"nzortho"}, z, x, y)
            self.assertTrue(all(drawn(3, x, y) for x in (3, 4, 5) for y in (1, 2, 3, 4)))
            self.assertFalse(any(drawn(3, *t) for t in ((2, 2), (6, 2), (4, 0), (4, 5))))
            self.assertTrue(drawn(0, 0, 0) and drawn(1, 0, 1))
        k, x = 2 ** 18, 258342                                  # (even: its z17 tile's west half)
        with mock.patch.dict(S, nzortho=dc_replace(src, bounds=(-47.4, (x + 1.5) / k * 360 - 180, -34.3, 178.7))):
            self.assertFalse(imagery.in_bounds(S["nzortho"], 18, x, 164139))
            self.assertTrue(maptiles._drawn_by({"nzortho"}, 18, x, 164139))
            self.assertFalse(maptiles._drawn_by({"nzortho"}, 18, x - 1, 164139))
        self.assertTrue(maptiles._drawn_by({"nzortho"}, "99", "1", "2"), "no tile of the map: swept as before")

    def test_marker_parsing_edges(self):
        db = maptiles.chain_digest(["flanders", "eox2016"])
        marker = os.path.join(self.root, maptiles.FORMAT_FILE)
        # (Codex r1 P3: a matching prefix padded past the 64 bytes read, then garbage, was accepted)
        with open(marker, "w") as f:
            f.write(f"{maptiles.SAT_FORMAT} {db}" + " " * 70 + "junk")
        self.assertEqual(maptiles._read_marker(marker), (0, None))
        # (Codex r1 P3: a root that is not there yet: made and marked, so the tiles written next are not swept later)
        missing = os.path.join(self.root, "not-yet")
        self.assertEqual(maptiles.sweep_sat(missing, time.time(), gap_s=0, digest=db), 0)
        self.assertEqual(maptiles._read_marker(os.path.join(missing, maptiles.FORMAT_FILE)), (maptiles.SAT_FORMAT, db))

    def _join_prune(self):
        for t in threading.enumerate():
            if t.name == "map-prune":
                t.join(30)

    @unittest.skipUnless(hasattr(os, "symlink"), "no symlinks")
    def test_a_linked_root_is_left_alone_at_start(self):
        # (Codex r2 P1 on slice M: start_sweep refused a linked root's sweep, then pruned it anyway: prune deleted the
        # oldest files of the folder it points to, whatever they were.) Nothing under a refused root is deleted.
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside, True)
        old = time.time() - 1000
        n = maptiles.MAX_FILES + 10
        for i in range(n):
            d = os.path.join(outside, str(i // 100))
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, f"{i}.jpg")
            with open(p, "wb") as f:
                f.write(b"x")
            os.utime(p, (old + i, old + i))
        parent = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, parent, True)
        linked = os.path.join(parent, maptiles.MAP_DIR)
        os.symlink(outside, linked, target_is_directory=True)
        tf = maptiles.TileFiles(ChainLayers(maptiles.chain_digest(["eox2016"])), linked, self.ready, workers=1)
        self.addCleanup(tf.close)
        tf.start_sweep()
        self._join_prune()
        tf.request([("map", 3, 1, 1)])          # (a request's prune too)
        self.wait_for(1)
        self._join_prune()
        left = sum(len(fs) for _, _, fs in os.walk(outside))
        self.assertGreaterEqual(left, n, "nothing deleted through the link")
        self.assertFalse(os.path.exists(os.path.join(outside, maptiles.FORMAT_FILE)), "no marker written there")
        self.assertEqual(maptiles.prune(linked, keep=0, gap_s=0), 0, "prune refuses a linked root too")

    def test_a_marker_that_cannot_be_withdrawn_stops_final_sat_tiles(self):
        # (Codex r2 P2 on slice M: the PENDING marker could not replace marker A (Windows: held open), the writers went
        # on, and chain B's tiles stayed under A's still-valid marker after a restart with A.) Then this run's "sat"
        # tiles are stand-ins (PROV_DIR), never the tile's own file; the other layers are as before.
        from unittest import mock
        da, db = maptiles.chain_digest(["eox2016"]), maptiles.chain_digest(["flanders", "eox2016"])
        marker = os.path.join(self.root, maptiles.FORMAT_FILE)
        with open(marker, "w") as f:
            f.write(f"{maptiles.SAT_FORMAT} {da}")
        with mock.patch.object(maptiles, "_write_marker", lambda m, t: False):
            tf = maptiles.TileFiles(ChainLayers(db), self.root, self.ready, workers=1)
            self.addCleanup(tf.close)
            tf.start_sweep()
            tf.request([("sat", 3, 1, 1), ("map", 3, 1, 1)])
            self.wait_for(2)
            self._join_prune()
        self.assertFalse(os.path.exists(maptiles.tile_path(self.root, "sat", 3, 1, 1)), "no final B tile under A")
        self.assertTrue(os.path.exists(maptiles.prov_path(self.root, 3, 1, 1)), "shown as a stand-in")
        self.assertTrue(os.path.exists(maptiles.tile_path(self.root, "map", 3, 1, 1)))
        self.assertEqual(maptiles._read_marker(marker), (maptiles.SAT_FORMAT, da))

    def test_the_first_sat_tile_waits_for_the_marker(self):
        # the invariant without start_sweep (a TileFiles made by the first request): no final "sat" tile of chain B is
        # written while the folder's marker still names chain A
        da, db = maptiles.chain_digest(["eox2016"]), maptiles.chain_digest(["flanders", "eox2016"])
        marker = os.path.join(self.root, maptiles.FORMAT_FILE)
        with open(marker, "w") as f:
            f.write(f"{maptiles.SAT_FORMAT} {da}")
        seen = []
        real = maptiles.TileFiles._write

        def spy(tf, key, path, data):
            seen.append((path, maptiles._read_marker(marker)))
            return real(tf, key, path, data)
        from unittest import mock
        with mock.patch.object(maptiles.TileFiles, "_write", spy):
            tf = maptiles.TileFiles(ChainLayers(db), self.root, self.ready, workers=1)
            self.addCleanup(tf.close)
            tf.request([("sat", 3, 1, 1)])
            self.wait_for(1)
            self._join_prune()
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0][1], (maptiles.SAT_FORMAT, da), "written only once A's marker was withdrawn")
        self.assertTrue(os.path.exists(maptiles.tile_path(self.root, "sat", 3, 1, 1)))

    def test_a_folder_whose_metadata_fails_leaves_the_migration_pending(self):
        # (Codex r2 P2 on slice M: on the path walker (Windows) an lstat that failed on a plain column folder counted
        # as a link: skipped without fail(), and the final marker published over the old tiles left in it.)
        from unittest import mock
        db = maptiles.chain_digest(["flanders", "eox2016"])
        marker = os.path.join(self.root, maptiles.FORMAT_FILE)
        kept = self._old_sat(16, 5, 6)
        gone = self._old_sat(17, 1, 2)
        column = os.path.dirname(kept)
        real_lstat = os.lstat

        def lstat(path, *a, **k):
            if os.path.abspath(path) == os.path.abspath(column):
                raise PermissionError(13, "denied")
            return real_lstat(path, *a, **k)
        with mock.patch.object(maptiles, "_DIR_FD", False), mock.patch("os.lstat", lstat):
            self.assertEqual(maptiles.sweep_sat(self.root, time.time(), gap_s=0, digest=db), 1)
        self.assertFalse(os.path.exists(gone))
        self.assertTrue(os.path.exists(kept))
        self.assertEqual(maptiles._read_marker(marker), (0, None), "a column not read: not published")
        self.assertTrue(maptiles._is_link(column) is False and maptiles._link_state(column) is False)
        with mock.patch("os.lstat", lstat):
            self.assertIsNone(maptiles._link_state(column), "unknown, not a link")
            self.assertTrue(maptiles._is_link(column), "still refused as a root")
        with mock.patch.object(maptiles, "_DIR_FD", False):
            self.assertEqual(maptiles.sweep_sat(self.root, time.time(), gap_s=0, digest=db), 1, "the retry")
        self.assertEqual(maptiles._read_marker(marker), (maptiles.SAT_FORMAT, db))

    @unittest.skipUnless(hasattr(os, "symlink"), "no symlinks")
    def test_sweep_never_leaves_the_folder(self):
        # (review of a9a978a9: a numeric entry linked elsewhere was walked and every older file there deleted)
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside, True)
        old = time.time() - 100

        def put(p):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(b"x")
            os.utime(p, (old, old))
            return p
        victims = [put(os.path.join(outside, "3", "4.jpg")), put(os.path.join(outside, "notes.txt")),
                   put(os.path.join(outside, "9", "9", "9.jpg"))]
        os.makedirs(self.root, exist_ok=True)
        os.symlink(outside, os.path.join(self.root, "17"))                     # a zoom folder linked outside
        os.makedirs(os.path.join(self.root, "16"))
        os.symlink(os.path.join(outside, "3"), os.path.join(self.root, "16", "5"))     # a column linked outside
        os.makedirs(os.path.join(self.root, "15", "2"))
        os.symlink(victims[0], os.path.join(self.root, "15", "2", "1.jpg"))    # a tile linked outside
        own = [put(maptiles.tile_path(self.root, "sat", 14, 1, 2)), put(os.path.join(self.root, "14", "1", "x.txt"))]
        self.assertEqual(maptiles.sweep_sat(self.root, time.time(), gap_s=0), 1)
        self.assertFalse(os.path.exists(own[0]), "its own old tile goes")
        self.assertTrue(os.path.exists(own[1]), "not a tile file: kept")
        self.assertTrue(all(os.path.exists(p) for p in victims), "nothing outside the folder is touched")
        # the same without directory descriptors (Windows): paths checked to stay inside
        from unittest import mock
        os.remove(os.path.join(self.root, maptiles.FORMAT_FILE))
        put(own[0])
        with mock.patch.object(maptiles, "_DIR_FD", False):
            self.assertEqual(maptiles.sweep_sat(self.root, time.time(), gap_s=0), 1)
        self.assertFalse(os.path.exists(own[0]))
        self.assertTrue(all(os.path.exists(p) for p in victims), "nothing outside the folder is touched (paths)")
        linked = tempfile.mkdtemp()
        os.rmdir(linked)
        os.symlink(self.root, linked, target_is_directory=True)                 # the folder itself a link
        self.addCleanup(os.unlink if os.name != "nt" else os.rmdir, linked)     # (the link, not its target)
        self.assertEqual(maptiles.sweep_sat(linked, time.time(), gap_s=0), 0)
        self.assertTrue(os.path.exists(os.path.join(self.root, maptiles.FORMAT_FILE)))

    def test_sweep_refuses_a_reparse_point_root(self):
        # (review of 3a43adcc: a Windows junction is not a symlink; its target was trusted as the root.) Here a root whose
        # lstat says reparse point (FILE_ATTRIBUTE_REPARSE_POINT); test_sweep_junctions_on_windows makes real ones.
        import types
        from unittest import mock
        old = time.time() - 100
        p = maptiles.tile_path(self.root, "sat", 14, 1, 2)
        os.makedirs(os.path.dirname(p))
        with open(p, "wb") as f:
            f.write(b"x")
        os.utime(p, (old, old))
        real_lstat = os.lstat

        def lstat(path, *a, **k):
            if os.path.abspath(path) == os.path.abspath(self.root):
                return types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_file_attributes=0x400)
            return real_lstat(path, *a, **k)
        for fd in (True, False):
            with mock.patch.object(maptiles, "_DIR_FD", fd), mock.patch("os.lstat", lstat):
                self.assertEqual(maptiles.sweep_sat(self.root, time.time(), gap_s=0), 0)
            self.assertTrue(os.path.exists(p))
            self.assertFalse(os.path.exists(os.path.join(self.root, maptiles.FORMAT_FILE)), "no format file written")

    def test_a_refused_root_opens_nothing_under_it(self):
        # (re-review of 37893241: the format marker was read before the root was refused; a FIFO there would block)
        import types
        from unittest import mock
        with open(os.path.join(self.root, maptiles.FORMAT_FILE), "w") as f:
            f.write("0")
        real_lstat, real_open, opened = os.lstat, open, []

        def lstat(path, *a, **k):
            if os.path.abspath(path) == os.path.abspath(self.root):
                return types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_file_attributes=0x400)
            return real_lstat(path, *a, **k)

        def spy_open(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)
        real_os_open = os.open

        def spy_os_open(path, *a, **k):
            opened.append(str(path))
            return real_os_open(path, *a, **k)
        with mock.patch("os.lstat", lstat), mock.patch("builtins.open", spy_open), mock.patch("os.open", spy_os_open):
            self.assertEqual(maptiles.sweep_sat(self.root, time.time(), gap_s=0), 0)
        self.assertEqual([p for p in opened if os.path.abspath(p).startswith(os.path.abspath(self.root))], [])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFOs")
    def test_a_fifo_marker_never_blocks(self):
        os.mkfifo(os.path.join(self.root, maptiles.FORMAT_FILE))
        maptiles.sweep_sat(self.root, time.time(), gap_s=0)    # (would block forever reading the FIFO)

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks")
    def test_a_linked_marker_is_not_followed(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside, True)
        target = os.path.join(outside, "fmt")
        with open(target, "w") as f:
            f.write(str(maptiles.SAT_FORMAT))
        os.symlink(target, os.path.join(self.root, maptiles.FORMAT_FILE))
        self.assertEqual(maptiles._marker_format(os.path.join(self.root, maptiles.FORMAT_FILE)), 0)

    @unittest.skipUnless(os.name == "nt", "Windows junctions")
    def test_sweep_junctions_on_windows(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside, True)
        old = time.time() - 100

        def put(p):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(b"x")
            os.utime(p, (old, old))
            return p

        def junction(link, target):
            subprocess.run(["cmd", "/c", "mklink", "/J", link, target], check=True, capture_output=True)
            self.addCleanup(lambda: os.path.isdir(link) and os.rmdir(link))     # (removes the junction, not its target)
        victims = [put(os.path.join(outside, "17", "1", "2.jpg")), put(os.path.join(outside, "3", "4.jpg"))]
        parent = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, parent, True)
        linked_root = os.path.join(parent, "maptiles")
        junction(linked_root, outside)                       # the root itself a junction to a folder outside
        self.assertEqual(maptiles.sweep_sat(linked_root, time.time(), gap_s=0), 0)
        self.assertTrue(all(os.path.exists(v) for v in victims), "nothing under the junction's target touched")
        self.assertFalse(os.path.exists(os.path.join(outside, maptiles.FORMAT_FILE)), "no format file written there")
        os.makedirs(os.path.join(self.root, "16"), exist_ok=True)
        junction(os.path.join(self.root, "17"), outside)     # a zoom folder a junction
        junction(os.path.join(self.root, "16", "3"), os.path.join(outside, "3"))   # a column a junction
        own = put(maptiles.tile_path(self.root, "sat", 15, 1, 2))
        self.assertEqual(maptiles.sweep_sat(self.root, time.time(), gap_s=0), 1)
        self.assertFalse(os.path.exists(own))
        self.assertTrue(all(os.path.exists(v) for v in victims), "nothing through a junction inside touched")

    def test_callback_errors_do_not_stop_workers(self):
        def boom(key, ok):
            raise RuntimeError("Event loop is closed")
        tf = maptiles.TileFiles(FakeLayers(), self.root, boom, workers=1)
        self.addCleanup(tf.close)
        tf.request([("sat", 3, 1, 1), ("sat", 3, 2, 1)])
        tf.on_ready = self.ready
        tf.request([("sat", 3, 3, 1)])
        with self.cv:
            self.assertTrue(self.cv.wait_for(lambda: any(k == ("sat", 3, 3, 1) for k, _, _ in self.done), 5))
        self.assertTrue(os.path.exists(maptiles.tile_path(self.root, "sat", 3, 3, 1)))


class MapTilesMessageTest(unittest.TestCase):
    """earthd's map_tiles message: parsed (layers, bad entries), built as files, each said on the event loop."""

    def test_message(self):
        import types
        import earthd
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        s = types.SimpleNamespace(map_tiles=maptiles.MapTiles(FakeImagery()), map_files=None, root=root)

        async def run():
            got = []
            done = asyncio.Event()

            def send(m):
                got.append(m)
                if len(got) == 3:
                    done.set()
            conn = types.SimpleNamespace(s=s, loop=asyncio.get_running_loop(), send=send)
            await earthd.Connection.map_tiles(conn, {"tiles": [
                [12, 1170, 1566], [12, 1170, 1566, "map"], [12, 1170, 1566, "labels"], [12, 1170, 1566, "osm"],
                [12, 1170, 1566, ["x"]], [40, 0, 0], "junk", [1, 2]]})
            await asyncio.wait_for(done.wait(), 5)
            await earthd.Connection.map_tiles(conn, {"tiles": {}})     # an empty Lua table: cancels, no error
            return got
        got = asyncio.run(run())
        s.map_files.close()
        self.assertTrue(all(m["type"] == "map_tiles_ready" and len(m["tiles"]) == 1 for m in got))
        self.assertEqual(sorted(m["tiles"][0][4] for m in got), ["labels", "map", "sat"])
        self.assertTrue(all(m["tiles"][0][3] is True for m in got))
        for layer in ("sat", "map", "labels"):
            self.assertTrue(os.path.exists(maptiles.tile_path(os.path.join(root, maptiles.MAP_DIR), layer, 12, 1170, 1566)))


@unittest.skipUnless(shutil.which("node"), "node not installed")
class MapMathTest(unittest.TestCase):
    def test_mapmath(self):
        r = subprocess.run(["node", str(Path(__file__).with_name("test_mapmath.mjs"))], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)



class PruneTest(unittest.TestCase):
    def test_oldest_go_down_to_keep_and_empty_folders(self):
        import time as _t
        with tempfile.TemporaryDirectory() as root:
            paths = []
            for k in range(10):
                p = os.path.join(root, "labels" if k % 2 else "", str(k), "1", "2.jpg")
                os.makedirs(os.path.dirname(p), exist_ok=True)
                open(p, "wb").write(b"x")
                os.utime(p, (1000 + k, 1000 + k))
                paths.append(p)
            n = maptiles.prune(root, keep=4, gap_s=0)
            self.assertEqual(n, 6)
            self.assertEqual([os.path.exists(p) for p in paths], [False] * 6 + [True] * 4)
            self.assertFalse(os.path.exists(os.path.join(root, "0")))        # emptied folders gone
            self.assertEqual(maptiles.prune(root, keep=4, gap_s=0), 0)

class MapImageryTest(unittest.TestCase):
    """Report 4 of 2026-11-28 ("map never or takes a very long time to render high quality photos"): with the generated
    ground on the server's imagery chain is Sentinel-2 alone; the map's own keeps the whole chain."""

    def server(self, tmp, names):
        import netfetch
        net = netfetch.Fetcher(offline=True)
        im = imagery.Imagery(os.path.join(tmp, "imagery"), list(names), fetcher=net)
        net.register_chain("imagery", [s_.url for s_ in im.chain])
        return type("S", (), {"imagery": im, "cache_dir": tmp, "tone": 0, "net": net})(), net

    def test_the_map_keeps_the_whole_chain(self):
        import earthd
        full = ("md6in", "usgs", "bngs2", "eox2016")
        with tempfile.TemporaryDirectory() as tmp:
            server, net = self.server(tmp, ("bngs2", "eox2016"))
            args = type("A", (), {"map_chain": full})()
            im = earthd.map_imagery(server, args)
            self.assertIsNot(im, server.imagery)
            self.assertEqual([s_.name for s_ in im.chain], list(full))
            self.assertEqual([s_.name for s_ in server.imagery.chain], ["bngs2", "eox2016"], "the ground's is unchanged")
            same = type("A", (), {"map_chain": ("bngs2", "eox2016")})()
            self.assertIs(earthd.map_imagery(server, same), server.imagery, "no generated ground: one imagery")
            self.assertIs(earthd.map_imagery(server, type("A", (), {})()), server.imagery, "no chain: the server's")

    def test_upgrade_does_not_reuse_sentinel_only_finals(self):
        """A "sat" tile made with the Sentinel-only chain was written as final in the old folder; the tiles now go to
        MAP_DIR (the mod's settings.MAP_TILES_DIR, the map's TILE_DIR), so it is never shown as ready or kept, and
        the old folder is removed."""
        with tempfile.TemporaryDirectory() as base:
            old = maptiles.tile_path(os.path.join(base, "maptiles"), "sat", 17, 5, 6)
            os.makedirs(os.path.dirname(old))
            with open(old, "wb") as f:
                f.write(b"sentinel-only blur")
            new_root = os.path.join(base, maptiles.MAP_DIR)
            self.assertNotEqual(os.path.basename(new_root), "maptiles")
            self.assertFalse(os.path.exists(maptiles.tile_path(new_root, "sat", 17, 5, 6)), "not ready in the new folder")
            self.assertEqual(maptiles.remove_old_dirs(base, gap_s=0), 1)
            self.assertFalse(os.path.exists(old))
            self.assertFalse(os.path.exists(os.path.join(base, "maptiles")))
            self.assertEqual(maptiles.remove_old_dirs(base, gap_s=0), 0, "nothing left: quiet")
        for path in (os.path.join(os.path.dirname(__file__), "..", "..", "mod", "beamng_earth", "lua", "ge", "extensions",
                                  "beamngEarth", "settings.lua"),
                     os.path.join(os.path.dirname(__file__), "..", "..", "mod", "beamng_earth", "ui", "ui-vue", "mods",
                                  "beamngEarth", "EarthMap.vue")):
            with open(path, encoding="utf-8") as f:
                self.assertIn("/temp/beamngEarth/%s/" % maptiles.MAP_DIR, f.read(), "the mod looks where the server writes")


if __name__ == "__main__":
    unittest.main()
