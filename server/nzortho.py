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
then to the next imagery source (at most MAX_FLIGHTS are read for a patch); a file that is gone counts as a flight without
that tile, and so does a damaged one once fetched again (_damaged). Each output texel is the area mean of the photo pixels
under it, as bcortho.py does, read from the overview whose pixels are about a texel wide: a 10 cm flight is read at 80 cm (a
few MB a km2), not at 10 cm (~50 MB a km2). The flights' colours differ; imagery.render colour-matches lazy sources to
Sentinel-2.
"""
import gzip
import itertools
import json
import logging
import math
import os
import struct
import threading
import zlib
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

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
TILE_CACHE_BYTES = 32 * 1024 * 1024     # decoded blocks: about two export parents' (12-17 MB each), all that share any
PARALLEL = 6                    # range reads at once (the host's max_conc): a parent's 17-33 one after another took 6-30 s
#                                 from the US (2026-12-28)
RUN_BLOCKS = 8                  # blocks per request (rangeread.PAR_BLOCKS: it splits a longer one)
PARALLEL_BEHIND = 3             # ... for downloads ahead (prefetch): slots left for the photos round the car
PARALLEL_SAVED = 2              # ... for saved areas (predownload): areas.LINZ_RENDERS pictures at once leave slots too
ROUNDS = 64                     # rounds of missing reads a render may take (a header, its blocks, the next flight's: ~3-9)
BLOCK = 64 * 1024               # bytes per cached block: an overview's tiles are ~50 kB, scattered over a few rows
MIN_DEN = 0.05                  # a texel needs this much valid photo in its four boxes (of 1)
BLACK_MAX = 3                   # 3-band files: a pixel this dark in every channel is the fill
EARTH_R = 6378137.0
# Downloading a saved area (areas.py's estimate): one export parent at z17 (0.9 km square), measured 2026-12-28 at
# Wellington, Auckland, Hamilton and a rural place: 22, 33, 17, 19 requests (before neighbours were joined, _fetch); 2.0,
# 2.8, 1.7, 2.0 MB, kept beside its 16 finished tiles (0.49 MB)
PARENT_REQUESTS = 23
PARENT_BYTES = 2.1e6
TILE_BYTES = 31e3
# what a damaged file raises (cog.CogError is a ValueError)
DAMAGE = (ValueError, struct.error, KeyError, IndexError, ZeroDivisionError, OverflowError, zlib.error)


class Damaged(rangeread.RangeError):
    """A picture (rgb, ok) short of photo at its texels `bad` for a damaged file: not to be kept as "no photo here"."""

    def __init__(self, msg, rgb, ok, bad):
        super().__init__(msg)
        self.rgb, self.ok, self.bad = rgb, ok, bad


class _Need(Exception):
    """A patch needs these reads [(_Held, start, end)] first (none: made again as it is)."""

    def __init__(self, reads):
        super().__init__(f"{len(reads)} reads")
        self.reads = reads


class _Held:
    """A photo's file as cog.py reads it: only what is on hand (this render's reads, else the disk), the rest _Need."""

    def __init__(self, key, remote, here):
        self.key, self.remote, self._here = key, remote, here

    @property
    def size(self):
        return self.remote.size

    def read(self, start, end, kind=None):
        size = self.remote.size
        if size is not None:
            end = min(end, size)
        if end <= start:
            return b""
        got = getattr(self._here, "got", None) or {}
        if self in got:                 # (the file is not there)
            raise rangeread.Missing(str(got[self]))
        i0, i1 = start // BLOCK, (end - 1) // BLOCK + 1
        parts = {i: got[self, i] for i in range(i0, i1) if (self, i) in got}
        if len(parts) < i1 - i0:
            parts.update(self.remote.blocks(i0, i1, "cached_only"))
        if len(parts) < i1 - i0:
            raise _Need([(self, start, end)])
        out = b"".join([memoryview(parts[i])[max(start - i * BLOCK, 0):end - i * BLOCK] for i in range(i0, i1)])
        if size is not None and len(out) != end - start:
            raise rangeread.RangeError(f"{self.key}: {len(out)} bytes for range {start}-{end - 1}")
        return out

    def has(self, start, end):
        try:
            self.read(start, end)
        except _Need:
            return False
        except rangeread.Missing:       # (the read itself says so)
            pass
        return True


class NZOrtho:
    def __init__(self, cache_dir, fetcher, index_path=INDEX_PATH):
        self.cache_dir, self.fetcher = cache_dir, fetcher
        self._lock = threading.Lock()
        self._here = threading.local()  # .got: what this thread's render fetched, {(_Held, block): bytes}
        self._files = OrderedDict()     # a tile's key -> its _Held
        self._cogs = OrderedDict()      # (key, level) -> (its _Held, Cog or None)
        self._tiles = cogmod.TileCache(TILE_CACHE_BYTES)
        self._index_path = index_path
        self._flights = None
        self._any = None                # covers(): "<sheet>_<scale>" -> every flight's tiles in one bitmap
        self._again = {}                # a damaged file's key -> its _Held after its cached blocks were dropped
        self._bad = set()               # ... the keys still damaged then (logged once)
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

    def _file(self, flight, name):
        """The _Held of a flight's tile: one per file, for every overview and caller."""
        key = f"{flight.path}/rgb/2193/{name}.tiff"
        with self._lock:
            h = self._again.get(key) or self._files.get(key)
            if h is None:
                h = self._files[key] = self._open(key)
                while len(self._files) > COGS:
                    self._files.popitem(last=False)
            elif key in self._files:
                self._files.move_to_end(key)
            return h

    def _open(self, key):
        return _Held(key, rangeread.RemoteFile(BASE_URL + key, None, os.path.join(self.cache_dir, key.replace("/", "_")),
                                               self.fetcher, block=BLOCK), self._here)

    def _cog(self, held, level):
        k = (held.key, level)
        with self._lock:
            got = self._cogs.get(k)
            if got is not None and got[0] is held:
                self._cogs.move_to_end(k)
                return got[1]
        try:
            c = cogmod.Cog(held, level=level, tiles=self._tiles)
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
            self._cogs[k] = (held, c)
            while len(self._cogs) > COGS:
                self._cogs.popitem(last=False)
        return c

    def _overview(self, held, flight, ground):
        """The overview whose pixels are about a texel wide (LEVEL_BIAS: coarser), as many as the file has; or None."""
        level = max(0, int(math.floor(dmath.log2(max(ground / flight.gsd, 1.0)))) + LEVEL_BIAS)
        for lv in range(min(level, flight.levels), -1, -1):
            c = self._cog(held, lv)
            if c is not None:
                return c
        return None

    def _damaged(self, held, e):
        """A file that does not read. The first time its cached blocks are dropped and the patch is made again (_Need: a
        block damaged on this disk is fetched again); a file still damaged then counts as a flight without that tile."""
        with self._lock:
            if self._again.get(held.key) is held:
                if held.key not in self._bad:
                    self._bad.add(held.key)
                    log.warning("LINZ aerial photo %s not readable (%s): the next flight stands in", held.key, e)
                return
            if held.key not in self._again:
                self._files.pop(held.key, None)
                held.remote.forget()
                self._again[held.key] = self._open(held.key)
        raise _Need([])

    def _fetch(self, reads, got, kind):
        """The blocks of the reads [(held, start, end)] into got, neighbours in one request, several requests at once
        (PARALLEL; PARALLEL_BEHIND or PARALLEL_SAVED for what gives way to the photos round the car). A file that is
        not there: its error under got[held]; else the first failed request's error is raised once all are back. Quiet
        (netfetch): builds read these photos from disk only, so none is short for want of one."""
        want = {}
        for held, a, b in reads:
            b = b if held.remote.size is None else min(b, held.remote.size)
            want.setdefault(held, set()).update(range(a // BLOCK, (b - 1) // BLOCK + 1))
        runs = []
        for held, blocks in want.items():
            run = None
            for i in sorted(blocks):
                if (held, i) not in got:
                    got.update({(held, k): v for k, v in held.remote.blocks(i, i + 1, "cached_only").items()})
                if (held, i) in got:
                    continue
                if run is None or run[2] != i or i - run[1] >= RUN_BLOCKS:
                    run = [held, i, i]
                    runs.append(run)
                run[2] = i + 1

        def one(run):
            held, i0, i1 = run
            try:
                return {(held, i): b for i, b in rangeread.quiet_call(True, held.remote.blocks, i0, i1, kind).items()}
            except rangeread.Missing as e:
                return {held: e}
        width = min(len(runs), PARALLEL if kind in ("demand", "urgent") else
                    PARALLEL_SAVED if kind == "predownload" else PARALLEL_BEHIND)
        if width <= 1:
            for r in runs:
                got.update(one(r))
            return
        err = None
        with ThreadPoolExecutor(width, thread_name_prefix="nzortho") as ex:
            for f in [ex.submit(one, r) for r in runs]:
                try:
                    got.update(f.result())
                except Exception as e:
                    err = err or e
        if err is not None:
            raise err

    def render(self, bbox, size, kind="demand"):
        """bbox (EPSG:3857) as a size x size RGB image (row 0 north) and its validity; (None, None) where no flight has
        a tile there. kind: the requests' (netfetch). Network failures raise netfetch.FetchError; Damaged: a file is
        damaged and no other flight has photo there.

        The patches (CHUNK) are made one after another from what is on hand; what they miss is fetched together, then the
        ones that missed something are made again: the picture never depends on the order the answers come in."""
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
        bad = np.zeros((size, size), bool)
        px = (x1 - x0) / size                                   # the texel, in Mercator metres
        ground = px * dmath.cos(math.radians((lat_n + lat_s) / 2))
        work = []
        for r0 in range(0, size, CHUNK):
            for c0 in range(0, size, CHUNK):
                n_r, n_c = min(CHUNK, size - r0), min(CHUNK, size - c0)
                mx = x0 + (c0 + np.arange(n_c) + 0.5) * px
                my = y1 - (r0 + np.arange(n_r) + 0.5) * px
                lon = np.broadcast_to(np.degrees(mx / EARTH_R)[None, :], (n_r, n_c))
                lat = np.broadcast_to(np.degrees(dnp.arctan(dnp.sinh(my / EARTH_R)))[:, None], (n_r, n_c))
                e, n = bcproj.forward(2193, lat, lon)
                e, n = np.broadcast_to(e, lat.shape), np.broadcast_to(n, lat.shape)
                cands = self.candidates(float(e.min()), float(n.min()), float(e.max()), float(n.max()))
                if cands:
                    work.append((slice(r0, r0 + n_r), slice(c0, c0 + n_c), e, n, cands))
        any_tile = bool(work)
        got = self._here.got = {}
        try:
            for _ in range(ROUNDS):
                reads, left = [], []
                for w in work:
                    rows, cols, e, n, cands = w
                    try:
                        out[rows, cols], ok[rows, cols], bad[rows, cols] = self._patch(e, n, cands, ground)
                    except _Need as need:
                        reads += need.reads
                        left.append(w)
                work = left
                if not work:
                    break
                self._fetch(reads, got, kind)
            else:
                raise rangeread.RangeError("LINZ aerial photos: still short of data")
        finally:
            self._here.got = None
        with self._lock:
            self.stats["renders"] += 1
            if not ok.any():
                self.stats["empty"] += 1
        if not any_tile:
            return None, None
        if bad.any():
            raise Damaged("a LINZ aerial photo is damaged", out, ok, bad)
        return out, ok

    @staticmethod
    def _tiles_under(e0, n0, e1, n1):
        """[(scale, sheet, row, column)] of the grids' tiles under the NZTM box."""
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
        return list(tiles)

    def covers(self, bbox):
        """Has any flight a tile under bbox (EPSG:3857)? From the index alone (areas.py's estimate)."""
        if self._any is None:
            merged = {}
            for f in self.flights():
                for k, bits in f.sheets.items():
                    merged[k] = merged[k] | bits if k in merged else bits
            self._any = merged
        x0, y0, x1, y1 = bbox
        lat = [math.degrees(dmath.atan(dmath.sinh(y / EARTH_R))) for y in (y0, y0, y1, y1)]
        lon = [math.degrees(x / EARTH_R) for x in (x0, x1, x0, x1)]
        if lat[0] > BOUNDS[2] or lat[2] < BOUNDS[0] or lon[0] > BOUNDS[3] or lon[1] < BOUNDS[1]:
            return False
        e, n = bcproj.forward(2193, np.array(lat), np.array(lon))
        for scale, sheet, row, col in self._tiles_under(float(e.min()), float(n.min()), float(e.max()), float(n.max())):
            bits = self._any.get(f"{sheet}_{scale}")
            k = (row - 1) * SCALES[scale] + (col - 1)
            if bits is not None and bits[k >> 3] >> (k & 7) & 1:
                return True
        return False

    def candidates(self, e0, n0, e1, n1):
        """[(flight, name, box)] of the flights' tiles under the NZTM box, in the order they are tried."""
        tiles = self._tiles_under(e0, n0, e1, n1)
        out = []
        for f in self.flights():
            for (scale, sheet, row, col) in tiles:
                if f.has(sheet, scale, row, col):
                    out.append((f, tile_name(sheet, scale, row, col), tile_box(sheet, scale, row, col)))
        return out

    def _patch(self, e, n, cands, ground):
        """(rgb, ok, bad) of the texels at NZTM (e, n), from what is on hand (_Need: what a flight's tiles still miss, all
        of them at once). bad: no photo there, and a file that might have it is damaged."""
        rgb = np.zeros(e.shape + (3,), np.uint8)
        ok = np.zeros(e.shape, bool)
        bad = np.zeros(e.shape, bool)
        tried = 0

        def under(box):
            return ~ok & (e >= box[0]) & (e < box[2]) & (n > box[1]) & (n <= box[3])
        for _, tiles in itertools.groupby(cands, key=lambda c: c[0].path):
            if tried >= MAX_FLIGHTS or ok.all():
                break
            parts, reads = [], []
            for flight, name, box in tiles:
                m = under(box)
                if not m.any():
                    continue
                held = self._file(flight, name)
                try:
                    c = self._overview(held, flight, ground)
                    if c is None:
                        continue
                    parts.append((held, c, box))
                    reads += [(held, a, b) for a, b in c.window_reads(*self._window(c, e[m], n[m], ground)[3:])
                              if not held.has(a, b)]
                except _Need as need:
                    reads += need.reads
                except DAMAGE as err:
                    self._damaged(held, err)
                    bad |= m
            if reads:
                raise _Need(reads)
            tried += bool(parts)
            for held, c, box in parts:
                m = under(box)
                if not m.any():
                    continue
                try:
                    val, good = self._sample(c, e[m], n[m], ground)
                except rangeread.Missing:
                    continue
                except DAMAGE as err:
                    self._damaged(held, err)
                    bad |= m
                    continue
                if good is None or not good.any():
                    continue
                idx = np.nonzero(m)
                gi = (idx[0][good], idx[1][good])
                rgb[gi] = np.clip(np.rint(val[good]), 0, 255).astype(np.uint8)
                ok[gi] = True
        return rgb, ok, bad & ~ok

    @staticmethod
    def _window(c, e, n, ground):
        """(col, row, k, first column, first row, width, height) of the photo pixels under points (e, n): k photo pixels
        per texel (the box filter), whole boxes of k."""
        col, row = c.pixel_of(e, n)
        k = max(1, int(ground / c.sx))
        cmin, rmin = int(math.floor(col.min())) - k - 1, int(math.floor(row.min())) - k - 1
        cmax, rmax = int(math.ceil(col.max())) + k + 1, int(math.ceil(row.max())) + k + 1
        return col, row, k, cmin, rmin, -(-(cmax - cmin) // k) * k, -(-(rmax - rmin) // k) * k

    def _sample(self, c, e, n, ground):
        """(colours, good) of points (e, n) from the file's overview c; (None, None) where it has no photo."""
        col, row, k, cmin, rmin, w_, h_ = self._window(c, e, n, ground)
        win = c.read_window(cmin, rmin, w_, h_, alpha=True)
        if win.ndim != 3:
            return None, None
        if win.shape[2] == 4:
            valid = win[..., 3] >= 128                          # alpha 0: outside the flight
        else:
            valid = (win.max(axis=2) > BLACK_MAX) & (win.min(axis=2) < 255)
        if not valid.any():
            return None, None
        win = win[..., :3]
        hb, wb = h_ // k, w_ // k
        v = valid.reshape(hb, k, wb, k).sum(axis=(1, 3)).astype(np.float32)
        s = (win.astype(np.float32) * valid[..., None]).reshape(hb, k, wb, k, 3).sum(axis=(1, 3))
        mean = np.where(v[..., None] > 0, s / np.maximum(v, 1.0)[..., None], 0.0)
        frac = v / float(k * k)
        u = (col - cmin) / k - 0.5                              # bilinear in the box grid (box centres at integers)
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
        num = (wgt[0][:, None] * mean[t0, u0] + wgt[1][:, None] * mean[t0, u0 + 1]
               + wgt[2][:, None] * mean[t0 + 1, u0] + wgt[3][:, None] * mean[t0 + 1, u0 + 1])
        return num / np.maximum(den, 1e-6)[:, None], at & (den >= MIN_DEN)
