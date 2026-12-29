"""New Zealand's aerial photos (LINZ, 5-30 cm) as an imagery source (imagery.py "nzortho").

Why (the user, 2026-12-21: "LINZ aerial photos as the ground texture, in place of the 10 m satellite image"): New Zealand
had no photo source in imagery.DEFAULT_CHAIN, so the ground was Sentinel-2's 10 m. Land Information New Zealand publishes
the country's aerial photo flights as Cloud-Optimised GeoTIFFs in an open bucket (CC BY 4.0, no key):

    https://nz-imagery.s3-ap-southeast-2.amazonaws.com/<region>/<flight>/rgb/2193/<tile>.tiff

NZTM2000 (EPSG:2193), WebP-compressed 512 px blocks with overviews (cog.py reads them), one flight per survey: 274 colour
urban and rural flights since 2008, several overlapping most places, from 4 cm to 50 cm. On by default; BNE_NZORTHO=0: off.

    no = NZOrtho(cache_dir, fetcher)
    rgb, ok = no.render(bbox, size)      # an EPSG:3857 box (minx, miny, maxx, maxy) as size x size RGB, and validity

The tile a point is in is a formula, not a lookup: LINZ cuts New Zealand into map sheets of 24 km x 36 km (the Topo50 grid,
named BL38: two letters for the row of sheets, I and O left out, two digits for the column), and a flight is tiled in 1:500 .. 1:10000
tiles of 100 / 50 / 25 / 10 / 5 per side (<sheet>_<scale>_<row><column>, 480 x 720 m at scale 1000, as the scale says).
tile_box() is that grid; the index (nzortho_index.json.gz, tools/build_nzortho_index.py) holds, per flight, its year,
resolution and a bitmap of the tiles it has per sheet. Verified against 8 tiles of 7 flights (tests/test_nzortho.py).

Flights are tried finest-first in two tiers (<= FINE_GSD m, then coarser), newest first within a tier: a point takes the
newest fine flight that has photo there, black / transparent edges (alpha 0, the flights' nodata) fall to the next flight and
then to the next imagery source (at most MAX_FLIGHTS are read for a patch); a file that is gone or damaged counts as a
flight without that tile. Each output texel is the area mean of the photo pixels under it, as bcortho.py does, read
from the overview whose pixels are about a texel wide: a 10 cm flight is read at 80 cm (a few MB a km2), not at 10 cm
(~50 MB a km2). The flights' colours differ; imagery.render colour-matches lazy sources to Sentinel-2.
"""
import gzip
import json
import logging
import math
import os
import threading
import zlib
from collections import OrderedDict

import numpy as np
import dmath
import dnp

import bcproj
import cog as cogmod
import rangeread
from nzgrid import SCALES, SHEET_W, SHEET_H, ORIGIN_E, ORIGIN_N, LETTERS, Flight, tile_box, tile_at, tile_name  # noqa: F401

log = logging.getLogger("earthd.nzortho")

INDEX_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nzortho_index.json.gz")
INDEX_VERSION = 1
HOST = "nz-imagery.s3-ap-southeast-2.amazonaws.com"
BASE_URL = f"https://{HOST}/"
URL = BASE_URL + "#nzortho"           # imagery's Source.url: the bucket's host (netfetch's policy), never fetched as is
ATTRIBUTION = ("Aerial photos (c) Land Information New Zealand (LINZ) and the councils that commissioned them, "
               "CC BY 4.0, data changed")
BOUNDS = (-47.4, 166.3, -34.3, 178.7)          # (south, west, north, east): the main islands, not the Chathams

FINE_GSD = 0.3                  # flights at least this fine come first
LEVEL_BIAS = 0                  # overviews coarser than the texel by 2^this (1: a quarter of the bytes, softer)
MAX_FLIGHTS = 3                 # flights read per chunk: the harbour is transparent in every flight, and asking all of
#                                 Auckland's seven for it read 35 MB for a 0.9 km2 tile (2026-12-21); a flight's edge
#                                 is filled from the next two, what is left from the next imagery source
CHUNK = 256                     # output texels rendered per pass
COGS = 96
TILE_CACHE_BYTES = 384 * 1024 * 1024
BLOCK = 64 * 1024               # bytes per cached block: an overview's tiles are ~50 kB, scattered over a few rows
MIN_DEN = 0.05                  # a texel needs this much valid photo in its four boxes (of 1)
BLACK_MAX = 3                   # 3-band files: a pixel this dark in every channel is the fill
EARTH_R = 6378137.0


class NZOrtho:
    def __init__(self, cache_dir, fetcher, index_path=INDEX_PATH):
        self.cache_dir, self.fetcher = cache_dir, fetcher
        self._lock = threading.Lock()
        self._cogs = OrderedDict()
        self._tiles = cogmod.TileCache(TILE_CACHE_BYTES)
        self._index_path = index_path
        self._flights = None
        self._bad = set()               # (flight, tile) of the files found damaged: not opened again
        self.stats = {"renders": 0, "empty": 0}

    def flights(self):
        """The flights, in the order they are tried: the fine ones newest first (then the finest), then the coarse."""
        if self._flights is None:
            with self._lock:
                if self._flights is None:
                    try:
                        with gzip.open(self._index_path, "rt", encoding="utf-8") as f:
                            doc = json.load(f)
                        if doc.get("version") != INDEX_VERSION:
                            raise ValueError(f"index version {doc.get('version')}")
                        fl = [Flight(d) for d in doc["flights"]]
                    except (OSError, ValueError, KeyError, EOFError, zlib.error) as e:      # (a damaged file too)
                        log.warning("LINZ aerial photo index unavailable (%s): off", e)
                        fl = []
                    fl.sort(key=lambda f: (f.gsd > FINE_GSD, -f.year, f.gsd, f.path))
                    self._flights = fl
        return self._flights

    def _cog(self, flight, name, level):
        k = (flight.path, name, level)
        with self._lock:
            if k in self._cogs:
                self._cogs.move_to_end(k)
                return self._cogs[k]
        key = f"{flight.path}/rgb/2193/{name}.tiff"
        remote = rangeread.RemoteFile(BASE_URL + key, None, os.path.join(self.cache_dir, key.replace("/", "_")),
                                      self.fetcher, block=BLOCK)
        try:
            c = cogmod.Cog(remote, "demand", level=level, tiles=self._tiles)
            if c.sx is None or c.bands < 3:
                c = None
        except rangeread.Missing:
            c = None
        except cogmod.CogError as e:
            if level > 0 and "no overview" in str(e):
                c = None
            else:
                raise
        with self._lock:
            self._cogs[k] = c
            while len(self._cogs) > COGS:
                self._cogs.popitem(last=False)
        return c

    def _damaged(self, flight, name, e):
        with self._lock:
            self._bad.add((flight.path, name))
        log.warning("LINZ aerial photo %s/%s not readable (%s): the next flight stands in", flight.path, name, e)

    def render(self, bbox, size):
        """bbox (EPSG:3857) as a size x size RGB image (row 0 north) and its validity; (None, None) where no flight has
        a tile there. Network failures raise netfetch.FetchError."""
        if not self.flights():
            return None, None
        x0, y0, x1, y1 = bbox
        lat_n = math.degrees(dmath.atan(dmath.sinh(y1 / EARTH_R)))
        lat_s = math.degrees(dmath.atan(dmath.sinh(y0 / EARTH_R)))
        lon_w, lon_e = math.degrees(x0 / EARTH_R), math.degrees(x1 / EARTH_R)
        if lat_s > BOUNDS[2] or lat_n < BOUNDS[0] or lon_w > BOUNDS[3] or lon_e < BOUNDS[1]:
            return None, None
        out = np.zeros((size, size, 3), np.uint8)
        ok = np.zeros((size, size), bool)
        px = (x1 - x0) / size                                   # the texel, in Mercator metres
        ground = px * dmath.cos(math.radians((lat_n + lat_s) / 2))
        any_tile = False
        for r0 in range(0, size, CHUNK):
            for c0 in range(0, size, CHUNK):
                n_r, n_c = min(CHUNK, size - r0), min(CHUNK, size - c0)
                mx = x0 + (c0 + np.arange(n_c) + 0.5) * px
                my = y1 - (r0 + np.arange(n_r) + 0.5) * px
                lon = np.broadcast_to(np.degrees(mx / EARTH_R)[None, :], (n_r, n_c))
                lat = np.broadcast_to(np.degrees(dnp.arctan(dnp.sinh(my / EARTH_R)))[:, None], (n_r, n_c))
                rgb, good, used = self._chunk(lat, lon, ground)
                any_tile |= used
                out[r0:r0 + n_r, c0:c0 + n_c] = rgb
                ok[r0:r0 + n_r, c0:c0 + n_c] = good
        with self._lock:
            self.stats["renders"] += 1
            if not ok.any():
                self.stats["empty"] += 1
        if not any_tile:
            return None, None
        return out, ok

    def candidates(self, e0, n0, e1, n1):
        """[(flight, name, box)] of the flights' tiles under the NZTM box, in the order they are tried."""
        tiles = {}
        for scale in SCALES:
            side = SCALES[scale]
            tw, th = SHEET_W / side, SHEET_H / side
            gx0, gx1 = int(math.floor((e0 - ORIGIN_E) / tw)), int(math.floor((e1 - ORIGIN_E) / tw))
            gy0, gy1 = int(math.floor((ORIGIN_N - n1) / th)), int(math.floor((ORIGIN_N - n0) / th))
            for gy in range(gy0, gy1 + 1):
                for gx in range(gx0, gx1 + 1):
                    t = tile_at(scale, ORIGIN_E + (gx + 0.5) * tw, ORIGIN_N - (gy + 0.5) * th)
                    if t is not None:
                        tiles[(scale,) + t] = None
        out = []
        for f in self.flights():
            for (scale, sheet, row, col) in tiles:
                if f.has(sheet, scale, row, col):
                    out.append((f, tile_name(sheet, scale, row, col), tile_box(sheet, scale, row, col)))
        return out

    def _chunk(self, lat, lon, ground):
        shape = lat.shape
        rgb = np.zeros(shape + (3,), np.uint8)
        ok = np.zeros(shape, bool)
        e, n = bcproj.forward(2193, lat, lon)
        e, n = np.broadcast_to(e, shape), np.broadcast_to(n, shape)
        cands = self.candidates(float(e.min()), float(n.min()), float(e.max()), float(n.max()))
        if not cands:
            return rgb, ok, False
        tried = set()
        for flight, name, box in cands:
            if (len(tried) >= MAX_FLIGHTS and flight.path not in tried) or (flight.path, name) in self._bad:
                continue
            m = ~ok & (e >= box[0]) & (e < box[2]) & (n > box[1]) & (n <= box[3])
            if not m.any():
                continue
            # the overview whose pixels are about a texel wide (LEVEL_BIAS: coarser), as many as the file has
            level = max(0, int(math.floor(dmath.log2(max(ground / flight.gsd, 1.0)))) + LEVEL_BIAS)
            level = min(level, flight.levels)
            c = None
            try:
                while level >= 0:
                    c = self._cog(flight, name, level)
                    if c is not None or level == 0:
                        break
                    level -= 1
            except cogmod.CogError as err:
                self._damaged(flight, name, err)
                continue
            if c is None:
                continue
            tried.add(flight.path)
            col, row = c.pixel_of(e[m], n[m])
            k = max(1, int(ground / c.sx))                      # photo pixels per texel: the box filter
            cmin, rmin = int(math.floor(col.min())) - k - 1, int(math.floor(row.min())) - k - 1
            cmax, rmax = int(math.ceil(col.max())) + k + 1, int(math.ceil(row.max())) + k + 1
            w_, h_ = -(-(cmax - cmin) // k) * k, -(-(rmax - rmin) // k) * k      # whole boxes of k, aligned
            try:
                win = c.read_window(cmin, rmin, w_, h_, alpha=True)
            except (cogmod.CogError, rangeread.Missing) as err:
                self._damaged(flight, name, err)
                continue
            if win.ndim != 3:
                continue
            if win.shape[2] == 4:
                valid = win[..., 3] >= 128                      # alpha 0: outside the flight
            else:
                valid = (win.max(axis=2) > BLACK_MAX) & (win.min(axis=2) < 255)
            if not valid.any():
                continue
            win = win[..., :3]
            hb, wb = h_ // k, w_ // k
            v = valid.reshape(hb, k, wb, k).sum(axis=(1, 3)).astype(np.float32)
            s = (win.astype(np.float32) * valid[..., None]).reshape(hb, k, wb, k, 3).sum(axis=(1, 3))
            mean = np.where(v[..., None] > 0, s / np.maximum(v, 1.0)[..., None], 0.0)
            frac = v / float(k * k)
            u = (col - cmin) / k - 0.5                          # bilinear in the box grid (box centres at integers)
            t = (row - rmin) / k - 0.5
            u0 = np.clip(np.floor(u).astype(np.int64), 0, wb - 2)
            t0 = np.clip(np.floor(t).astype(np.int64), 0, hb - 2)
            fu = np.clip(u - u0, 0, 1).astype(np.float32)
            ft = np.clip(t - t0, 0, 1).astype(np.float32)
            # weighted by each box's valid share: a texel at the tile's edge takes the boxes inside the image (the
            # tile next to it holds the rest), instead of failing for the box outside it, which left a thin strip
            # of gaps along every tile edge (2026-12-21)
            wgt = np.stack([(1 - fu) * (1 - ft) * frac[t0, u0], fu * (1 - ft) * frac[t0, u0 + 1],
                            (1 - fu) * ft * frac[t0 + 1, u0], fu * ft * frac[t0 + 1, u0 + 1]])
            den = wgt.sum(axis=0)
            # (the colour is normalised by the weights, so invalid pixels (alpha 0) never darken it: a texel is good when
            # the photo has a pixel under its centre)
            at = valid[np.clip(np.floor(row - rmin).astype(np.int64), 0, h_ - 1),
                       np.clip(np.floor(col - cmin).astype(np.int64), 0, w_ - 1)]
            good = at & (den >= MIN_DEN)
            if not good.any():
                continue
            num = (wgt[0][:, None] * mean[t0, u0] + wgt[1][:, None] * mean[t0, u0 + 1]
                   + wgt[2][:, None] * mean[t0 + 1, u0] + wgt[3][:, None] * mean[t0 + 1, u0 + 1])
            val = num / np.maximum(den, 1e-6)[:, None]
            idx = np.nonzero(m)
            gi = (idx[0][good], idx[1][good])
            rgb[gi] = np.clip(np.rint(val[good]), 0, 255).astype(np.uint8)
            ok[gi] = True
            if ok.all():
                break
        return rgb, ok, True
