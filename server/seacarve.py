"""Sea water: the ground carved under the sea, and land kept above the mod's sea plane (user 2026-10-13:
sea and bays first, roughly real depths, cars sink; docs/research/2026-10-13-water-probe.md).

    sc = SeaCarver(md, cache_dir)                 # md: mapdata.MapData
    z = sc.carve(lat, lon, z_dem)                 # the DEM with the sea floor carved in
    src = SeaDem(dem, sc)                         # a dem.Dem-like sampler (carver None: sink only)
    sc.sea_at(dem, lat, lon, size)                # which points of a water tile are sea (seatiles.py)

The sea is Overture's `ocean` polygons (OSM's coastline: open sea, bays, tidal rivers). Per map-data
cell (mapcells z14) it is rasterised on the z16 Web-Mercator pixel grid (~1.9 m at 39 N) with a margin
from the neighbouring cells, and the floor depth grows from the shoreline at DEPTH_SLOPE to DEPTH_CAP
(no bathymetry yet: GEBCO / NOAA CUDEM later). A point's depth is the bilinear sample of that raster,
so the floor is continuous across the shoreline and across cells; a point's carved height depends
only on its position and the map data (deterministic, the same in every process).

The mod draws the sea as WaterBlock tiles that follow the Earth's curve (seatiles.py). Beyond the
carved levels the far tiles' DEM sea (SEA_LO..SEA_HI) is sunk SINK_M so it never shows through them.
"""
import io
import logging
import math
import os
import threading
from runtimeprofiler import ThreadPoolExecutor
import time
from collections import OrderedDict

import numpy as np
import dmath
import dnp
from polygon import Path

import mapcells
import natural
import pacer
import revisit
import cache as cachemod
import staging

log = logging.getLogger("earthd.seacarve")

VERSION = 23                # (21: rule K complete-raster retry; 22: alpine lakes with mountain-wall DEM bleed and
                            # river lines running through named lakes/reservoirs/ponds stay carved)
SEA_E = 0.0                 # m: the sea surface (the DEMs' heights are above mean sea level)
DEPTH_SLOPE = 0.15          # floor depth per metre from the shoreline (1 : 6.7)
DEPTH_CAP = 6.0             # m: the floor's depth away from the shore without bathymetry (Chesapeake mean
                            # ~6.4 m)
# Bathymetry: NOAA NCEI's DEM global mosaic (the best depths NOAA has: CUDEM ~3 m along the US coasts,
# coarser elsewhere; public domain). One export per cell, aligned with its raster at BATHY_DOWN x coarser.
BATHY_URL = ("https://gis.ngdc.noaa.gov/arcgis/rest/services/DEM_mosaics/DEM_global_mosaic/ImageServer/exportImage"
             "?bbox={x0},{y0},{x1},{y1}&bboxSR=3857&imageSR=3857&size={n},{n}&format=tiff&pixelType=F32"
             "&interpolation=RSP_BilinearInterpolation&f=image")
BATHY_DOWN = 4              # ~7.5 m pixels
BATHY_MIN, BATHY_MAX = 1.0, 80.0    # m: a sea floor this deep at least / at most
BATHY_RETRY_S = 120.0       # s: a cell built without bathymetry is built again after this (in memory)
# NOAA's answers kept on disk as they came (seacarve/bathy/, outside the version folders: the mosaic does not change
# with our code) and asked by one process at a time (xproc.once): the block, road and main processes each asked for the
# same cells, 43 % of a coastal first visit's NOAA requests twice or more at NOAA's 1/s (expo baseline, 2026-11-12)
BATHY_DIR = "bathy"
BATHY_WAIT_S = 70.0         # s a process waits for another's request of the same cell (NOAA's timeout 60 s + some)
SHORE_SLOPE = 0.3           # m/m: with bathymetry, the floor reaches its depth from the shore this steeply
RAW_MB = 1536               # the uncompressed rasters (memory-mapped; up to ~9.5 MB a cell) kept at most (earthd's start-up
                            # prune: they grew to 13.7 GB on a Steam Deck beside 0.15 GB of the compressed ones they repeat)
PX_ZOOM = 16                # raster pixels: Web-Mercator z16 (256 px tiles): 1024 px per z14 cell
CELL_PX = 256 << (PX_ZOOM - mapcells.ZOOM)      # raster pixels per cell edge (1024)
PAD_PX = 32                 # margin rasterised from the neighbouring cells (> the cap's distance)
SEA_SUBTYPES = ("ocean",)
SEA_WATER_TAGS = ('"water":"harbour"', '"water":"bay"', '"water":"lagoon"', '"water":"sound"', '"water":"strait"',
                  '"water":"fjord"', '"water":"cove"', '"tidal":"yes"')   # OSM water areas at sea level: the sea
                  # (Sydney Harbour, natural=water + water=harbour, not coastline: a lake 2-6 m up on the DEM, the
                  # Harbour Bridge's deck 35 m over "ground"; 2026-10-18)
TAG_SEA_MAX_M = 15.0        # m: a water area tagged as the sea's (SEA_WATER_TAGS) is the sea only this near sea level
SEA_LO, SEA_HI = -0.5, 0.3  # m: DEM heights in this band are the sea where no polygons are at hand (far
                            # tiles, the large water tiles): the DEMs' sea surfaces are flat at ~0
SINK_M = 6.0                # m: such ground sunk below the surface (no flicker through the water tiles), as
                            # deep as the carved floor away from the shore (DEPTH_CAP) and past the water's
                            # colour ramp (sea.lua depthGradientMax 5-6 m): at 1.5 m the water's colour followed
                            # the WaterBlock tiles' flat surfaces (up to 1.3 m off the curve at their corners),
                            # nested pale and dark squares over the open sea (Italy 40.190, 16.689; 2026-10-15)
POLY_TILE_MAX = 2048.0      # water tiles up to this size are placed from the polygons, larger ones by
                            # the DEM band (map data is fetched near the player only)
CARVE_MAX_LEVEL = 2         # far tiles up to this level are carved (their map data is near the player:
                            # L2 reaches ~3 km, past the lakes' water tiles, seatiles.LAKE_RADIUS_M);
                            # coarser ones have the DEM's sea sunk (sink)
LAKE_SUBTYPES = ("lake", "reservoir", "pond", "water")
LAKE_STANDING_SUBTYPES = ("lake", "reservoir", "pond")  # named standing bodies: a river running through stays a lake
RIVER_SUBTYPES = ("river", "stream")  # polygons whose level follows the DEM, pixel by pixel (canals with
                                      # locks break into many tiny tiles: later, as River objects)
RIVER_SKIP_CLASSES = ("drain", "ditch")
RIVER_DEPTH_CAP = 3.0       # m
RIVER_DEM_STEP = 4          # river levels: the DEM every 4th pixel (~7.5 m), the lowest of 3 x 3 such
                            # samples (the flattened surface, not a bank),
WIDE_RIVER_M = 120.0        # a flattened river this wide or more is tiles (area water), narrower Rivers
OUTLINE_PAD_PX = 2          # the river mask spread this far past the river's water
LINE_CELLS = 1              # stream / river lines from the 3 x 3 cells around: a line is in every cell it crosses
                            # (owned by one); the 5 x 5 around fetched 16 more cells of water per raster on a
                            # first visit (~50 for one road tile in a Pennsylvania town, 2026-10-27)
LINE_STEP_PX = 4            # a level every 4 px (~7.5 m) along them
LINE_PROBE_MAX_M = 15.0     # the level: the lowest DEM within half the width, at most this far
LINE_DEPTH_M = (0.6, 3.0)   # the bed's depth in the middle: width / 6, clamped
LINE_BANK_M = 4.0           # the bank beyond the half width ...
LINE_BANK_SLOPE = 1.0       # ... kept below level + its distance (1:1)
RIVER_SMOOTH = 3            # flattened river levels: the mean of the river's samples within 3 (~22 m)
RIVER_FLAT_M = 0.25         # a river whose samples stand more than this above its surface (p90) is not
                            # flattened by the DEM: left out (rough creeks; River objects later)
WATER_BANK_M = 1.0          # m: a lake / river pixel whose DEM is higher than its level by more is dry
                            # (outlines that include banks, islands, a floodplain)
LAKE_SKIP_CLASSES = ("fountain", "swimming_pool", "wastewater", "basin", "drain", "fish_pass")
LAKE_DEPTH_CAP = 4.0        # m: lakes and ponds (no bathymetry); the slope is DEPTH_SLOPE
LAKE_ISLAND_MIN_M2 = 400.0  # m^2: interior dry DEM noise specks smaller than this stay wet; real islands remain dry
LAKE_MOUTH_JOIN_M = 16.0    # m: snap radius from a standing lake polygon to a terminating waterway endpoint
LAKE_BRIDGE_MAX_M = 250.0   # m: max dry-rim channel bridged inside a lake polygon to its wet basin
SILL_SCAN_M = 450.0         # m: downstream scan distance for canyon-bleed sill clamping at a water outlet
SILL_MAX_M = 15.0           # m: max canyon-bleed ridge height clamped to lake level when flowing downstream below it
LAKE_MIN_PX = 100           # a lake smaller than this in the 3 x 3 cells' raster (~350 m^2) is left out
LAKE_FLAT_M = 1.5           # a "lake" whose DEM inside spans more (p10..p90) uses the tighter core check
LAKE_UNFLAT_M = 5.0         # max p10..p90 span for an unflattened global DEM alpine lake before rejecting
LAKE_CORE_SPAN_M = 2.5      # max p10..p75 core span when unflattened (rejects sloping rivers, keeps wall bleed)
LAKE_BANK_MAX_M = 3.0       # bank tolerance cap (m) when carving an unflattened alpine lake basin
LAKE_CORE_PX = 10           # deep inner core (~18-20 m from shore) sampled first to dodge mountain wall bleed
LAKE_CORE_MIN_PX = 40
LAKE_DEM_ZOOM = 15          # its level: the median DEM inside, at this zoom (US DEMs flatten lakes)
JOIN_SEA_PX = 8             # a lake at sea level (SEA_LO..SEA_HI) this close to the sea's pixels joins it
LAKE_NOT_SEA_M = 0.02       # ... else its level is kept this far off SEA_E (sea_at tells the sea by its level)
SHORE_RING_PX = (2, 6)      # ... at most the ground this far outside its shore (~4-11 m; its SHORE_PCT percentile)
SHORE_PCT = 25              #     less SHORE_DROP_M: a DEM that does not see a canal (a town's, 10-20 m wide) puts its
SHORE_DROP_M = 0.3          #     water at street level, and its tiles flooded the streets (Petten, Maarssen: GitHub
                            #     #8 / #53); a dam's low side is a small part of a reservoir's ring
LEVEL_Q = 0.1               # m: lake levels quantised (the same in every cell for a flattened lake)
LEVEL_SAMPLES = 4000
LEVEL_PAD_PX = 2            # the level raster spread this far onto the shore (lookups beside the water)
MEM_CELLS = 24              # rasters kept per process
PREFETCH_THREADS = 2        # a teleport's cells built whole at once (prefetch_full: NOAA's max_conc; a Deck's 4 cores)
LAND_CELLS = 24             # rasters without the sea's bathymetry kept per process (land_raster)
FULL_THREADS = 8                # (FETCH_THREADS) cells built with their bathymetry in the background at once (land_raster): as many as
                                # water() built side by side before (2 queued them: a far field waited, its non-waiting
                                # lookups by the sea are unknown till then); NOAA's own max_conc still limits the requests
EARTH_R = 6371000.0


# A cell's raster also as one uncompressed file, memory-mapped (depth, level and outline side by side per pixel): a
# lookup reads only the pages it touches, and the server's processes share them in the system's file cache. Read
# from the compressed npz instead, every lookup of a cell out of a process's MEM_CELLS decoded ~10 MB again (the
# far tiles near the player and the ground ahead take turns over more cells than that: ~30 s of a Baltimore
# teleport on a Steam Deck, 2026-10-20).
# Stored by RAW_BLOCK_PX blocks, only those with water (an index of the cell's blocks, slot 0 a land block they all
# share): a whole 1026 px raster was 9.4 MB a cell, 3 % of its pixels water in a landlocked first visit (Czech D1,
# 2026-11-05: 119 cells, 1.1 GB of SSD writes in 15 km; 10.7 % of the 32 px blocks hold any water).
RAW_DTYPE = np.dtype([("depth", "<f4"), ("level", "<f4"), ("outline", "?")])
RAW_BLOCK_PX = 32
RAW_MAGIC = 0x53424b31          # "1KBS": the file's first int32 (then block px, blocks a side, slots, raster px)
RAW_HEAD = 5                    # int32s before the index


def _raw_path(p):
    return p[:-4] + ".rawb.npy" if p else None


class _Blocks:
    """One plane of a block-stored raster (_open_raw) read as the 2-D array it was: a[j, i] for integer (arrays of)
    indices, .shape, np.asarray(a) for all of it (cell_shores); .raw, the slots' RAW_DTYPE records as bytes, one
    object for a raster's three planes (SeaCarver.water's lookup: earthfast.sea_cell_lookup)."""
    __slots__ = ("idx", "data", "shape", "dtype", "raw")

    def __init__(self, idx, data, shape, raw):
        self.idx, self.data, self.shape, self.dtype, self.raw = idx, data, shape, data.dtype, raw

    def __getitem__(self, key):
        j, i = key
        j, i = np.asarray(j), np.asarray(i)
        b = RAW_BLOCK_PX
        return self.data[self.idx[j // b, i // b], j % b, i % b]

    def __array__(self, dtype=None, copy=None):
        m, b = self.idx.shape[0], RAW_BLOCK_PX
        a = self.data[self.idx].transpose(0, 2, 1, 3).reshape(m * b, m * b)[:self.shape[0], :self.shape[1]]
        return a if dtype is None else a.astype(dtype)


_NAN_BITS = int(np.array(np.nan, np.float32).view(np.uint32))


def _pack(r):
    """(index, slots, raster px) of a raster (depth, level, outline) stored by RAW_BLOCK_PX blocks: the blocks holding
    anything but land (depth +0.0, level NaN, outline False: slot 0) each in a slot of their own. Bit for bit: a block
    with a -0.0 depth or another NaN is kept in a slot of its own, so the blocks read back exactly what r held."""
    n = r[0].shape[0]
    b = RAW_BLOCK_PX
    m = -(-n // b)
    full = np.zeros((m * b, m * b), RAW_DTYPE)
    full["level"] = np.nan
    full["depth"][:n, :n], full["level"][:n, :n], full["outline"][:n, :n] = r[0], r[1], r[2]
    blocks = full.reshape(m, b, m, b).transpose(0, 2, 1, 3)        # (m, m, b, b)
    used = ((blocks["depth"].view(np.uint32) != 0) | (blocks["level"].view(np.uint32) != _NAN_BITS)
            | blocks["outline"]).any(axis=(2, 3))
    idx = np.zeros((m, m), "<i4")
    idx[used] = np.arange(1, int(used.sum()) + 1)
    land = np.zeros((1, b, b), RAW_DTYPE)                          # (slot 0: land)
    land["level"] = np.nan
    return idx, np.ascontiguousarray(np.concatenate([land, blocks[used]])), n


def _planes(idx, data, n):
    """The (depth, level, outline) _Blocks of a raster's slots data ((slots, RAW_BLOCK_PX, RAW_BLOCK_PX) RAW_DTYPE)."""
    raw = data.reshape(-1).view(np.uint8)
    return tuple(_Blocks(idx, data[f], (n, n), raw) for f in ("depth", "level", "outline"))


def _in_blocks(r):
    """A raster kept in a process's memory (SeaCarver._mem) as its blocks (_Blocks, as the memory-mapped copy reads):
    a decoded cell was ~9.4 MB of full planes in every process that read it, ~3-10 % of its blocks holding any water
    (a road process round the A7 kept ~108 MB of them after 25 tiles, 2026-11-16). r as it is when it is not a
    square raster of plain arrays."""
    if (r is None or not all(isinstance(a, np.ndarray) and a.shape == r[0].shape for a in r) or r[0].ndim != 2
            or r[0].shape[0] != r[0].shape[1]):
        return r
    idx, data, n = _pack(r)
    return _planes(idx, data, n)


def _write_raw(raw, r):
    if not raw:
        return
    idx, data, n = _pack(r)
    b = RAW_BLOCK_PX
    m = idx.shape[0]
    head = np.array([RAW_MAGIC, b, m, len(data), n], "<i4")
    buf = np.concatenate([head.view(np.uint8), idx.view(np.uint8).ravel(),
                          data.view(np.uint8).ravel()])
    tmp = f"{raw}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        os.makedirs(os.path.dirname(raw), exist_ok=True)
        with open(tmp, "wb") as fh:
            np.save(fh, buf)
        staging.replace_cached(tmp, raw)
    except OSError as e:                # (the npz serves)
        log.debug("sea: %s: %s", raw, e)
        try:
            os.remove(tmp)
        except OSError:
            pass


def _npz_raster(f):
    """The raster of a cell file (None: no water); ValueError (damaged: built again) for planes under 2 x 2 px or unlike
    one another (water()'s lookup reads 2 x 2 pixels: _lookup)."""
    if not f["any"]:
        return None
    r = (f["depth"].astype(np.float32) / 100.0, f["level"].astype(np.float32), f["outline"].astype(bool))
    if r[0].ndim != 2 or min(r[0].shape) < 2 or any(a.shape != r[0].shape for a in r):
        raise ValueError(f"not a raster: {[a.shape for a in r]}")
    return r


def _open_raw(raw):
    buf = np.asarray(np.load(raw, mmap_mode="r", allow_pickle=False))   # (a plain view: np.memmap's per-slice hooks)
    if buf.dtype != np.uint8 or buf.ndim != 1 or len(buf) < 4 * RAW_HEAD:
        raise ValueError(f"not a raster: {buf.dtype} {buf.shape}")
    magic, b, m, k, n = (int(v) for v in buf[:4 * RAW_HEAD].view("<i4"))
    off = 4 * (RAW_HEAD + m * m)
    if magic != RAW_MAGIC or b != RAW_BLOCK_PX or len(buf) != off + k * b * b * RAW_DTYPE.itemsize or not 2 <= n <= m * b:
        raise ValueError(f"not a raster: {magic:#x} {b} {m} {k} {n}")
    idx = np.array(buf[4 * RAW_HEAD:off].view("<i4").reshape(m, m))     # (small: read in, not mapped)
    if idx.min() < 0 or idx.max() >= k:
        raise ValueError("raster index out of range")
    data = buf[off:].view(RAW_DTYPE).reshape(k, b, b)
    return _planes(idx, data, n)


class _Parts:
    """Several Features' polygons as one set of mapgeom arrays (natural_bathy_target's input) and their depths."""

    def __init__(self, lonlat, coord_off, ring_off, part_off, kind, depth):
        self.lonlat, self.coord_off, self.ring_off, self.part_off = lonlat, coord_off, ring_off, part_off
        self.kind, self.depth = kind, depth


def _concat_feats(feats):
    """The features of feats (mapgeom Features with a "depth" attribute) joined into one _Parts, in order."""
    ll, co, ro, po, kind, depth = [], [np.zeros(1, np.int64)], [np.zeros(1, np.int64)], [np.zeros(1, np.int64)], [], []
    nc = nr = npart = 0
    for f in feats:
        ll.append(np.asarray(f.lonlat, np.float64)[:, :2])
        co.append(np.asarray(f.coord_off[1:], np.int64) + nc)
        ro.append(np.asarray(f.ring_off[1:], np.int64) + nr)
        po.append(np.asarray(f.part_off[1:], np.int64) + npart)
        nc += len(f.lonlat)
        nr += len(f.coord_off) - 1
        npart += len(f.ring_off) - 1
        kind.append(np.asarray(f.kind, np.uint8))
        depth.append(np.asarray(f.attrs["depth"], np.float64))
    return _Parts(np.ascontiguousarray(np.concatenate(ll)), np.concatenate(co), np.concatenate(ro),
                  np.concatenate(po), np.concatenate(kind), np.concatenate(depth))


def dem_provenance():
    """dem.provenance_id (a function: dem is imported only where lakes are carved)."""
    import dem
    return dem.provenance_id()


def _merc(lat, lon, z=PX_ZOOM):
    """Fractional Web-Mercator pixel coordinates (256 px tiles) at zoom z."""
    lat = np.clip(np.asarray(lat, np.float64), -mapcells.MAX_LAT, mapcells.MAX_LAT)
    n = 256.0 * (1 << z)
    x = (np.asarray(lon, np.float64) + 180.0) / 360.0 * n
    s = dnp.sin(np.radians(lat))
    y = (0.5 - dnp.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


def _px_m(lat):
    return 2 * math.pi * 6378137.0 / (256 << PX_ZOOM) * dmath.cos(math.radians(lat))


def shore_steps(water, kmax):
    """For each True pixel, the number of erosion steps (alternating 4- and 8-neighbour, an octagonal
    approximation of the euclidean distance) until it is reached from a False pixel, capped at kmax;
    0 on False pixels (outside the raster counts as water: the padded margin). Rust (earthfast.shore_steps)."""
    import fast
    fast.require(67, "shore_steps")
    return fast._ef.shore_steps(np.ascontiguousarray(water, bool), int(kmax))


def _touches(m, other, k):
    """Are pixels of `other` within k pixels (shore_steps) of the mask m (its box only)?"""
    jm, im = np.nonzero(m)
    if len(jm) == 0:
        return False
    j0, j1 = max(0, int(jm.min()) - k - 1), min(m.shape[0], int(jm.max()) + k + 2)
    i0, i1 = max(0, int(im.min()) - k - 1), min(m.shape[1], int(im.max()) + k + 2)
    near = shore_steps(~m[j0:j1, i0:i1], k + 1) <= k
    return bool((near & other[j0:j1, i0:i1]).any())


def _box_mean(v, w, r):
    """The w-weighted mean of v over the (2r+1)^2 box around each cell (integral images); NaN where the
    box has no weight."""
    def box(a):
        c = np.pad(np.cumsum(np.cumsum(a, 0), 1), ((1, 0), (1, 0)))
        n, m = a.shape
        j, i = np.arange(n), np.arange(m)
        j0, j1 = np.clip(j - r, 0, n), np.clip(j + r + 1, 0, n)
        i0, i1 = np.clip(i - r, 0, m), np.clip(i + r + 1, 0, m)
        return c[j1][:, i1] - c[j0][:, i1] - c[j1][:, i0] + c[j0][:, i0]
    sw = box(w)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(sw > 0, box(v * w) / sw, np.nan)


def _components(mask):
    """The 8-connected components of a boolean grid: a list of (rows, cols) index arrays."""
    seen = np.zeros(mask.shape, bool)
    n, m = mask.shape
    out = []
    for j0, i0 in zip(*np.nonzero(mask)):
        if seen[j0, i0]:
            continue
        stack, rows, cols = [(j0, i0)], [], []
        seen[j0, i0] = True
        while stack:
            j, i = stack.pop()
            rows.append(j)
            cols.append(i)
            for dj in (-1, 0, 1):
                for di in (-1, 0, 1):
                    a, b = j + dj, i + di
                    if 0 <= a < n and 0 <= b < m and mask[a, b] and not seen[a, b]:
                        seen[a, b] = True
                        stack.append((a, b))
        out.append((np.array(rows), np.array(cols)))
    return out


def _lonlat(mx, my, z=PX_ZOOM):
    """The inverse of _merc."""
    n = 256.0 * (1 << z)
    lon = np.asarray(mx, np.float64) / n * 360.0 - 180.0
    lat = np.degrees(dnp.arctan(dnp.sinh(np.pi * (1 - 2 * np.asarray(my, np.float64) / n))))
    return lat, lon


def _cells_of(cx, cy):
    """The distinct (cx, cy) of the points, sorted by cx then cy (np.unique's order). A terrain block's ~260k
    points lie in a few cells: their range is walked (np.unique(axis=0) sorted every point: ~0.8 s a 9-tile
    profile, 2026-10-15)."""
    if cx.size == 0:
        return []
    x0, x1, y0, y1 = int(cx.min()), int(cx.max()), int(cy.min()), int(cy.max())
    if (x1 - x0 + 1) * (y1 - y0 + 1) > 64:      # spread-out points: one sort of a combined key
        k = np.unique((cx.ravel() - x0) * (y1 - y0 + 1) + (cy.ravel() - y0))
        return [(int(v // (y1 - y0 + 1)) + x0, int(v % (y1 - y0 + 1)) + y0) for v in k]
    out = []
    for kx in range(x0, x1 + 1):
        mx = cx == kx
        if not mx.any():
            continue
        cyk = cy[mx]
        for ky in range(y0, y1 + 1):
            if (cyk == ky).any():
                out.append((kx, ky))
    return out


FETCH_THREADS = 8       # water cells fetched at once (water(), _build)


def _lookup(r, pts, kx, ky, out, near):
    """SeaCarver.water's lookup in cell (kx, ky) of raster r for the points pts (flat mx, my, cx, cy) there: the floor
    depth bilinear, the level of the nearest pixel, written into out (flat d, lv); earthfast.sea_cell_lookup. near (r
    without the sea's bathymetry): False, nothing written, when any point's 2 x 2 pixels hold the sea's level, the only
    pixels the bathymetry changes (a lake at sea level keeps LAKE_NOT_SEA_M off it; the shore's spread level counts
    too, which only waits more)."""
    import fast
    fast.require(495, "sea_cell_lookup")
    depth, level = r[0], r[1]
    if isinstance(depth, _Blocks) and isinstance(level, _Blocks) and depth.raw is level.raw:
        idx, raw, bh, bw = depth.idx, depth.raw, RAW_BLOCK_PX, RAW_BLOCK_PX
    else:                               # (plain float32 planes: one block)
        recs = np.zeros((1,) + np.shape(depth), RAW_DTYPE)
        recs["depth"][0], recs["level"][0] = depth, level
        idx, raw, bh, bw = np.zeros((1, 1), "<i4"), recs.reshape(-1).view(np.uint8), *np.shape(depth)
    h, w = np.shape(depth)
    return fast._ef.sea_cell_lookup(*pts, kx, ky, float(kx * CELL_PX), float(ky * CELL_PX), idx, raw, bh, bw, h, w,
                                    near, SEA_E, LAKE_NOT_SEA_M / 2, *out)


def _short(hit):
    """A raster() entry's raster; one without its bathymetry (the generic floor, built again later) makes what reads it
    short (revisit.fault, the reader's builds alone: it may have been built by a prefetch thread)."""
    if not hit[1]:
        import revisit
        revisit.fault(here=True)
    return hit[0]


class SeaCarver:
    """The water of the map-data cells near the player: the sea (level SEA_E) and lakes (each at its own
    level, measured from the DEM), with their floors carved from the shore."""

    def __init__(self, md, cache_dir=None, dem=None):
        self.md = md
        self.dem = dem                  # dem.Dem for the lakes' levels (None: no lakes)
        self.dir = os.path.join(cache_dir, "seacarve", f"v{VERSION}") if cache_dir else None
        self.bathy_dir = os.path.join(cache_dir, "seacarve", BATHY_DIR) if cache_dir else None
        self._bathy_locks = {}
        self._mem = OrderedDict()       # (x, y) -> ((depth, level) or None, complete, built at)
        self._lock = threading.Lock()
        self._cell_locks = {}
        self._land = OrderedDict()      # (x, y) -> raster without the sea's bathymetry (land_raster)
        self._pre = OrderedDict()       # (x, y) -> such a cell's state before its sea floor (_build, _finish)
        self._band_short = set()        # (x, y) built without a neighbour's depth bands (natural.py): not kept
        self._heights_short = set()     # (x, y) whose _mem / _land entry read short heights: each lookup faults
        self._full_ex = None            # (land_raster's background builds with it)
        self._prefetch_ex = None        # (prefetch_full's)
        self._full_asked = set()
        self._warm, self._warm_thread = [], None    # cells to build in the background (warm)
        self.warm_asked = 0             # warm() calls with cells: a lookup met a cell not at hand (earthd's water plans)
        self._warm_cv = threading.Condition()

    # --- rasters --------------------------------------------------------------------------------
    def _water(self, key):
        z, _, y = key
        if not 0 <= y < (1 << z):       # past the Web-Mercator rows (the poles): no map cells, no water data
            return None
        try:
            return self.md.cell(key, layers=("water",)).layers.get("water")
        except Exception as e:          # offline / fetch refused: no water there for now (not kept, rule K)
            log.warning("sea: no water data for %s (%s)", key, e)
            revisit.fault(here=True)
            return None

    def _waters(self, keys):
        """[_water(k)] of keys side by side (FETCH_THREADS), each read's faults (in its pool thread) replayed in this
        thread, the cell build's (rule K: MapData's fallbacks fault the reader's thread only)."""
        def one(k):
            f0 = revisit.thread_faults()
            w = self._water(k)
            return w, revisit.thread_faults() - f0
        with ThreadPoolExecutor(FETCH_THREADS, thread_name_prefix="sea-water") as ex:
            got = list(ex.map(one, keys))
        for _, n in got:
            for _ in range(n):
                revisit.fault(here=True)
        return [w for w, _ in got]

    def raster(self, x, y):
        """(depth, level) of cell (x, y): (CELL_PX + 2)² float32 each, pixel [j, i] centred on z16 pixel
        (x * CELL_PX - 1 + i + 0.5, y * CELL_PX - 1 + j + 0.5); level NaN away from water (spread
        LEVEL_PAD_PX onto the shore, for the lookups next to it); None when the cell has no water."""
        if not 0 <= y < (1 << mapcells.ZOOM):     # past the Web-Mercator rows (the poles)
            return None
        k = (x, y)
        now = time.monotonic()
        with self._lock:
            hit = self._mem.get(k)
            if hit is not None and (hit[1] or now - hit[2] < BATHY_RETRY_S):
                self._mem.move_to_end(k)
                return _short(hit)
            lock = self._cell_locks.setdefault(k, threading.Lock())
        with lock:
            with self._lock:
                hit = self._mem.get(k)
                if hit is not None and (hit[1] or now - hit[2] < BATHY_RETRY_S):
                    return _short(hit)
            r, complete, short = self._load(x, y)
            if not complete:
                _short((r, False))
            with self._lock:
                self._mem[k] = (r, complete, time.monotonic())
                self._mem.move_to_end(k)
                while len(self._mem) > MEM_CELLS:
                    self._mem.popitem(last=False)
                self._land.pop(k, None)
                self._full_asked.discard(k)
                self._mark_short(k, short)
            return r

    def _mark_short(self, k, short):
        """(under self._lock) Cell k's entry now in _mem / _land read short heights or not. A short one (built in
        whatever thread: a land_raster background build, a prefetch) makes every reader short (_replay), not only its
        builder: tq187 review round 2 #2, a planning thread used a background build's short lake levels and kept its
        output as complete."""
        if short:
            self._heights_short.add(k)
        else:
            self._heights_short.discard(k)

    def _replay(self, k):
        """The fault of cell k's short heights, in the reader's thread (see _mark_short)."""
        if k in self._heights_short:
            import revisit
            revisit.fault(here=True)

    def land_raster(self, x, y):
        """(raster, full) of cell (x, y) without waiting for the sea's bathymetry (NOAA's server: 1-22 s a request, two
        at a time; a coastal first visit's road tiles waited minutes for it, Stavanger / Ryfylke 2026-11-06): the
        raster() answer when at hand (full True), else the cell built without it (full False: its sea floor the
        generic one, every other pixel as raster()'s) while raster() builds it with it in the background. A lookup
        whose pixels hold no sea (water() checks their level) gets the same answer from either."""
        k = (x, y)
        now = time.monotonic()
        with self._lock:
            hit = self._mem.get(k)
            if hit is not None and (hit[1] or now - hit[2] < BATHY_RETRY_S):
                self._mem.move_to_end(k)
                self._replay(k)
                return hit[0], bool(hit[1])     # (without its bathymetry: not full, water() asks raster() by the sea)
            got = self._land.get(k)
            if got is not None:
                self._land.move_to_end(k)
                self._replay(k)
                return got, False
            # (the cell's own lock, raster()'s: the warm loop's or a far tile's raster() and this never build one
            # cell at once, each the whole of it; the second takes the first's)
            lock = self._cell_locks.setdefault(k, threading.Lock())
        p = self._path(x, y)
        if p and (os.path.exists(p) or os.path.exists(_raw_path(p) or "")):
            return self.raster(x, y), True      # (on disk: whole)
        with lock:
            with self._lock:
                hit = self._mem.get(k)
                if hit is not None and (hit[1] or time.monotonic() - hit[2] < BATHY_RETRY_S):
                    self._replay(k)
                    return hit[0], bool(hit[1])
                got = self._land.get(k)
                if got is not None:
                    self._replay(k)
                    return got, False
            r, complete, short = self._load(x, y, with_bathy=False)
            with self._lock:
                self._mark_short(k, short)
                if complete:                    # (no sea in it: whole, and kept as raster() keeps it)
                    self._mem[k] = (r, True, time.monotonic())
                    self._mem.move_to_end(k)
                    while len(self._mem) > MEM_CELLS:
                        self._mem.popitem(last=False)
                    return r, True
                self._land[k] = r
                while len(self._land) > LAND_CELLS:
                    self._land.popitem(last=False)
                ask = k not in self._full_asked
                self._full_asked.add(k)
                if ask and self._full_ex is None:
                    self._full_ex = ThreadPoolExecutor(FULL_THREADS, thread_name_prefix="sea-full")
        if ask:
            self._full_ex.submit(self._full_bg, x, y)
        return r, False

    def prefetch_full(self, keys):
        """Cells (x, y) built whole (with the sea's bathymetry) in the background now, nearest first as given: a
        teleport's (earthd.warm_place), so NOAA's slow requests start at once and the road processes find the rasters on
        disk (a bridge over the sea waits for its floor). PREFETCH_THREADS at a time. Returns how many were queued."""
        with self._lock:
            new = [(int(x), int(y)) for x, y in keys if (int(x), int(y)) not in self._full_asked
                   and (int(x), int(y)) not in self._mem]
            if not new:
                return 0
            self._full_asked.update(new)
            if self._prefetch_ex is None:
                self._prefetch_ex = ThreadPoolExecutor(PREFETCH_THREADS, thread_name_prefix="sea-prefetch")
        for x, y in new:
            self._prefetch_ex.submit(self._full_bg, x, y)
        return len(new)

    def prefetch_points(self, lat, lon):
        """prefetch_full of the cells holding the points (a terrain block's grid, blockworker.sea_ahead): their sea
        floors (NOAA's bathymetry, 1-22 s a request) built while the block's roads are planned, not one cell after
        another as its grading reaches each (the coastal first block's "sea" stage came after its grading: 11-17 s,
        expo baseline 2026-11-12). Returns how many were queued."""
        mx, my = _merc(lat, lon)
        cx = np.floor(np.asarray(mx) / CELL_PX).astype(np.int64)
        cy = np.floor(np.asarray(my) / CELL_PX).astype(np.int64)
        keys = [(int(kx), int(ky)) for kx, ky in _cells_of(cx.ravel(), cy.ravel())]
        return self.prefetch_full([k for k in keys if not self.ready(*k)])

    def _full_bg(self, x, y):
        try:
            self.raster(x, y)
        except Exception:
            log.exception("sea: building cell %s", (x, y))
        finally:
            with self._lock:
                self._full_asked.discard((x, y))

    def _path(self, x, y):
        rel = getattr(self.md, "release", "x")
        # (a lake's and river's levels come from the heights: their cells keyed by the heights' provenance, an endpoint
        # session's per start, dem.provenance_id; the sea alone reads no heights. tq187 review #2: the endpoint's and
        # the pinned release's cells shared one folder)
        lakes = f"lakes-{dem_provenance()}" if self.dem is not None else "sea"
        lakes += natural.sea_key()      # (BNE_NATURAL_BATHY: the depth bands' cells their own folder)
        return os.path.join(self.dir, str(rel), lakes, str(x), f"{y}.npz") if self.dir else None

    def _load(self, x, y, with_bathy=True):
        p = self._path(x, y)
        raw = _raw_path(p)
        if raw and os.path.exists(raw):
            try:
                got = _open_raw(raw)
                cachemod.touch_once(raw)        # (recent for the start-up prune: cache.prune_dir, RAW_MB)
                return got, True, False
            except (OSError, ValueError) as e:      # (a damaged file: the npz, or a build, again)
                log.debug("sea: %s: %s", raw, e)
        if p and os.path.exists(p):
            # (a damaged file, empty or cut short after a crash: removed and built again, staging.read_npz)
            got = staging.read_npz(p, lambda f: (_npz_raster(f),), "sea cell")
            if got is not None:
                r = got[0]
                if r is not None:       # (outside the read: its raw copy failing to write is no damaged cell file)
                    self._second_use(x, y, raw, r)
                return _in_blocks(r), True, False
        r, short = self._build(x, y, with_bathy)
        complete = (r is None or r[3]) and not short     # (heights read short: used, not kept, tq187 review #2)
        if r is not None:
            r = (np.round(r[0] * 100.0).astype(np.float32) / 100.0, r[1], r[2])   # as the file gives back
        if p and complete:              # an incomplete raster (no bathymetry yet) is built again later
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "wb") as fh:
                if r is None:
                    np.savez_compressed(fh, any=False)
                else:
                    np.savez_compressed(fh, any=True, depth=np.round(r[0] * 100.0).astype(np.int16), level=r[1],
                                        outline=r[2])
            staging.replace_cached(tmp, p)
            if r is not None:
                self._second_use(x, y, raw, r)
        return _in_blocks(r), complete, short

    def _second_use(self, x, y, raw, r):
        """The uncompressed raster (memory-mapped, shared) written only once this process needs the cell a second time
        (out of its MEM_CELLS meanwhile): the copy is for the cells looked up again and again (a Steam Deck's teleport
        decoded them ~30 s, 2026-10-20). Written at every first load it was ~9.4 MB a lake cell, 1.3 GB of SSD writes
        in a 13 km first visit in Iceland, most cells never read again (2026-11-04)."""
        seen = self.__dict__.setdefault("_loaded_once", set())
        if (x, y) in seen:
            _write_raw(raw, r)
        else:
            seen.add((x, y))

    def _build(self, x, y, with_bathy=True):
        """((depth, level, outline, complete) or None, short): short when its heights read anything short (a stand-in
        for a failed elevation tile: its faults in this thread, dem._replay), then used, never kept (tq187 review #2)."""
        if with_bathy:
            with self._lock:
                pre = self._pre.pop((x, y), None)
            if pre is not None:
                return self._finish(*pre, with_bathy=True), False
        f0 = (revisit.thread_faults(), revisit.thread_lidar_faults())
        r, pre = self._build_cell(x, y, with_bathy)
        short = (revisit.thread_faults(), revisit.thread_lidar_faults()) != f0
        if pre is not None and not short:
            with self._lock:
                self._pre[(x, y)] = pre
                while len(self._pre) > LAND_CELLS:
                    self._pre.popitem(last=False)
        return r, short

    def _build_cell(self, x, y, with_bathy):
        """_build's work: (its answer, the bathymetry-less steps kept for the full build or None)."""
        own = self._water((mapcells.ZOOM, x, y))
        if own is None or not (self._sea_rows(own).size
                               or (self.dem is not None and (self._lake_rows(own).size
                                                             or self._river_rows(own).size))):
            return None, None           # no water in the cell itself: nothing to carve here
        n = CELL_PX + 2 * PAD_PX
        ox, oy = x * CELL_PX - PAD_PX, y * CELL_PX - PAD_PX      # z16 pixel of the raster's corner
        sea = np.zeros((n, n), bool)
        river = np.zeros((n, n), bool)
        lake = np.full((n, n), -1, np.int32)
        lake_ids = []
        lake_sub = []
        around = [(dx, dy) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dx, dy) != (0, 0)]
        got = dict(zip(around, self._waters([(mapcells.ZOOM, x + dx, y + dy) for dx, dy in around])))    # (side by side)
        got[(0, 0)] = own
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                f = got[(dx, dy)]
                if f is None:
                    continue
                for i in self._sea_rows(f):
                    if self.dem is not None and str(f.attrs["subtype"][i]) not in SEA_SUBTYPES:
                        m = np.zeros((n, n), bool)
                        self._rasterise(f, i, m, ox, oy)
                        if not self._near_sea_level(m, ox, oy):
                            continue    # a lake's harbour or bay (the lake rows take it)
                        sea |= m
                        continue
                    self._rasterise(f, i, sea, ox, oy)
                if self.dem is not None:
                    for i in self._river_rows(f):
                        self._rasterise(f, i, river, ox, oy)
                    sub_col = f.attrs["subtype"]
                    for i in self._lake_rows(f):
                        gid = str(f.ids[i])
                        if gid not in lake_ids:
                            lake_ids.append(gid)
                            lake_sub.append(str(sub_col[i]))
                        m = np.zeros((n, n), bool)
                        self._rasterise(f, i, m, ox, oy)
                        lake[m] = lake_ids.index(gid)
        lat_c = math.degrees(dmath.atan(dmath.sinh(math.pi * (1 - 2 * (y + 0.5) / (1 << mapcells.ZOOM)))))
        px = _px_m(lat_c)
        level = np.full((n, n), np.nan, np.float32)
        depth = np.zeros((n, n), np.float32)
        lake[sea] = -1                  # the sea wins where they overlap
        river &= ~sea & (lake < 0)
        outline = river.copy()          # every river outline (riverlines.py measures widths across it)
        through = self._river_line_px(x, y, ox, oy, n) if (self.dem is not None and lake_ids) else None
        lake_arms = []
        for k in range(len(lake_ids)):
            m = lake == k
            if through is not None and lake_sub[k] not in LAKE_STANDING_SUBTYPES and (m & through).any():
                river |= m              # a river runs through generic water (a pool behind a dam, water=river): it
                continue                # flows, as the river (River objects), not a still lake tile
            fit = self._lake_fit(m, ox, oy, px, wet=sea | river | (lake >= 0))
            if fit is None:
                continue
            lv, bank = fit
            if SEA_LO <= lv <= SEA_HI and _touches(m, sea, JOIN_SEA_PX):
                sea |= m                # a lagoon, a tidal pond: part of the sea
                continue
            if abs(lv - SEA_E) < 0.01:  # a lake at sea level away from the sea (the Netherlands'): not the sea's
                lv = SEA_E + LAKE_NOT_SEA_M     # tiles (sea_at), which flooded every town round it (GitHub #8)
            dry, coarse_c = self._lake_dry_with_coarse(m, lv, ox, oy, bank=bank, px=px)
            wet_m = m & ~dry
            if dry.any() and wet_m.any():
                lake_arms.append((m.copy(), wet_m, lv, coarse_c))
            m = wet_m
            kmax = int(math.ceil(LAKE_DEPTH_CAP / DEPTH_SLOPE / px)) + 2
            st = shore_steps(m, kmax).astype(np.float32)
            depth[m] = np.minimum(LAKE_DEPTH_CAP, DEPTH_SLOPE * (st[m] - 0.5) * px)
            if natural.BATHY:           # the depth bands' floor where deeper (natural.py)
                band = self._bands(x, y, ox, oy, n)
                deep = m & np.isfinite(band) & (band > LAKE_DEPTH_CAP) if band is not None else None
                if deep is not None and deep.any():
                    kb = int(math.ceil(BATHY_MAX / SHORE_SLOPE / px)) + 2
                    sb = shore_steps(m, kb).astype(np.float32)
                    floor = np.minimum(np.minimum(band[deep], BATHY_MAX), SHORE_SLOPE * (sb[deep] - 0.5) * px)
                    depth[deep] = np.maximum(depth[deep], floor)
            level[m] = lv
        if river.any():
            rl = self._river_levels(river, ox, oy)
            if rl is not None:
                # (a river at sea level with no sea near: an inland one, the Vecht at Maarssen 50 km from the coast)
                tidal = river & (rl >= SEA_LO) & (rl <= SEA_HI) & sea.any()
                sea |= tidal            # a tidal river: the sea
                outline &= ~tidal
                river &= ~tidal & np.isfinite(rl)
                kmax = int(math.ceil(RIVER_DEPTH_CAP / DEPTH_SLOPE / px)) + 2
                st = shore_steps(river, kmax).astype(np.float32)
                depth[river] = np.minimum(RIVER_DEPTH_CAP, DEPTH_SLOPE * (st[river] - 0.5) * px)
                level[river] = rl[river]
                # wide stretches (a half width of WIDE_RIVER_M / 2 or more somewhere: the Susquehanna) are
                # area water like a lake, tiles fitted to its fall; one River ribbon that wide folded over
                # itself at bends and islands (holes, 2026-10-13). Narrow ones stay Rivers (the outline).
                core_k = int(math.ceil(WIDE_RIVER_M / 2 / px))
                wide = shore_steps(river, core_k) >= core_k
                for _ in range(core_k):                 # the core grown back over its own river
                    q = np.pad(wide, 1)
                    wide = (q[1:-1, 1:-1] | q[:-2, 1:-1] | q[2:, 1:-1] | q[1:-1, :-2] | q[1:-1, 2:]) & river
                outline &= ~wide
        if self.dem is not None:        # streams and the rivers the DEM does not flatten: their lines
            self._carve_lines(x, y, ox, oy, n, px, depth, level, outline, lake_arms=lake_arms)
        pre = None
        if not with_bathy and sea.any():
            # (kept for the build with the bathymetry, land_raster's in the background: only the sea's floor is left to
            # do, not the whole cell twice; _build keeps it unless its heights read short)
            pre = (sea.copy(), depth.copy(), level.copy(), outline.copy(), ox, oy, n, px)
        return self._finish(sea, depth, level, outline, ox, oy, n, px, with_bathy), pre

    def _finish(self, sea, depth, level, outline, ox, oy, n, px, with_bathy):
        """_build's last steps: the sea's floor (with its bathymetry when with_bathy and it can be had), the outline
        and level pads, the cell cut out. (depth, level, outline, complete) or None."""
        complete = True
        if sea.any():
            bathy = self._bathy(ox, oy, n) if with_bathy else None
            if bathy is None:           # no bathymetry (offline, refused): the generic floor, not cached
                complete = False
                kmax = int(math.ceil(DEPTH_CAP / DEPTH_SLOPE / px)) + 2
                st = shore_steps(sea, kmax).astype(np.float32)
                depth[sea] = np.minimum(DEPTH_CAP, DEPTH_SLOPE * (st[sea] - 0.5) * px)
            else:
                kmax = int(math.ceil(BATHY_MAX / SHORE_SLOPE / px)) + 2
                st = shore_steps(sea, kmax).astype(np.float32)
                # where the mosaic has no sea floor (its land DEM over Sydney Harbour: 2-6 m up) the generic floor,
                # not BATHY_MIN: 1 m of clear water showed the aerial photo's bridge shadow on the bed, 2026-10-18
                generic = np.minimum(DEPTH_CAP, DEPTH_SLOPE * (st - 0.5) * px)
                if natural.BATHY:       # where the mosaic has no sea floor: the depth bands' (natural.py)
                    band = self._bands(ox // CELL_PX + 1, oy // CELL_PX + 1, ox, oy, n)
                    if band is not None:
                        generic = np.where(np.isfinite(band) & (band >= BATHY_MIN),
                                           np.clip(band, BATHY_MIN, BATHY_MAX), generic).astype(generic.dtype)
                target = np.where(np.isfinite(bathy) & (bathy < -BATHY_MIN), np.clip(-bathy, BATHY_MIN, BATHY_MAX),
                                  generic)
                depth[sea] = np.minimum(target[sea], SHORE_SLOPE * (st[sea] - 0.5) * px)
            level[sea] = SEA_E
        for _ in range(OUTLINE_PAD_PX):  # the river mask a little wider than the water: a lookup next to a
            q = np.pad(outline, 1)      # river (the depth is bilinear) is never taken for a lake
            outline = q[1:-1, 1:-1] | q[:-2, 1:-1] | q[2:, 1:-1] | q[1:-1, :-2] | q[1:-1, 2:]
        inner = (slice(PAD_PX, -PAD_PX), slice(PAD_PX, -PAD_PX))
        if not (np.isfinite(level[inner]).any() or outline[inner].any()):
            return None
        for _ in range(LEVEL_PAD_PX):   # spread the levels onto the shore (bilinear lookups beside it)
            p = np.pad(level, 1, constant_values=np.nan)
            nb = np.stack([p[:-2, 1:-1], p[2:, 1:-1], p[1:-1, :-2], p[1:-1, 2:]])
            with np.errstate(all="ignore"):
                fill = np.nanmax(np.where(np.isfinite(nb), nb, -np.inf), axis=0)
            level = np.where(np.isnan(level) & np.isfinite(fill), fill, level).astype(np.float32)
        c = slice(PAD_PX - 1, PAD_PX + CELL_PX + 1)
        if natural.BATHY:               # (a neighbour's depth bands not at hand: built short, not kept)
            xy = (ox // CELL_PX + 1, oy // CELL_PX + 1)
            with self._lock:
                if xy in self._band_short:
                    self._band_short.discard(xy)
                    complete = False
        return depth[c, c].copy(), level[c, c].copy(), outline[c, c].copy(), complete

    def _bands(self, x, y, ox, oy, n):
        """The depth bands' floor target (natural_bathy_target: m, NaN where no band) on cell (x, y)'s n x n raster at
        z16 pixel (ox, oy), from its and its neighbours' bathymetry layers (BNE_NATURAL_BATHY), kept per cell for the
        build; None when there are none. A neighbour not at hand: the cell is built short (incomplete: not kept)."""
        key = (x, y, ox, oy, n)
        memo = self.__dict__.setdefault("_band_memo", OrderedDict())
        with self._lock:
            if key in memo:
                return memo[key]
        feats, short = [], False
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                k = (mapcells.ZOOM, x + dx, y + dy)
                if not 0 <= k[2] < (1 << mapcells.ZOOM):
                    continue
                try:
                    f = self.md.cell(k, layers=("bathymetry",)).layers.get("bathymetry")
                except Exception as e:          # offline / refused: this build without them, not kept
                    log.debug("sea: no depth bands for %s (%s)", k, e)
                    short = True
                    continue
                if f is not None and len(f):
                    feats.append(f)
        out = None
        if feats:                       # (the cells' clipped pieces in one call: the ramp across their edges joined)
            allf = _concat_feats(feats)
            sel = np.flatnonzero(allf.kind == 3).astype(np.int64)
            if len(sel):
                out = np.asarray(natural.require().natural_bathy_target(
                    allf.lonlat, allf.coord_off, allf.ring_off, allf.part_off, sel,
                    np.ascontiguousarray(allf.depth[sel]), int(ox), int(oy), int(n), PX_ZOOM,
                    float(natural.BATHY_RAMP_PX)))
                if not np.isfinite(out).any():
                    out = None
        with self._lock:
            if not short:               # (a short answer is asked again by the next build)
                memo[key] = out
                while len(memo) > LAND_CELLS:
                    memo.popitem(last=False)
            else:
                self._band_short.add((x, y))
        return out

    def _bathy(self, ox, oy, n):
        """NOAA's elevations (m, negative below the sea) on the n x n raster at z16 pixel (ox, oy), or None
        when it can't be had now. Its answer kept on disk (BATHY_DIR), asked by one process at a time."""
        fetcher = getattr(self.md, "fetcher", None)
        res = 2 * math.pi * 6378137.0 / (256 << PX_ZOOM)
        half = math.pi * 6378137.0
        x0, x1 = ox * res - half, (ox + n) * res - half
        y1, y0 = half - oy * res, half - (oy + n) * res
        m = n // BATHY_DOWN
        url = BATHY_URL.format(x0=round(x0, 2), y0=round(y0, 2), x1=round(x1, 2), y1=round(y1, 2), n=m)
        p = os.path.join(self.bathy_dir, f"{ox}_{oy}_{m}.tif") if self.bathy_dir else None
        if p is None:
            return self._bathy_at(p, url, fetcher, m, n, ox, oy)
        with self._lock:                # (one request a cell in this process too: xproc's lock is the process's)
            lock = self._bathy_locks.setdefault(p, threading.Lock())
        with lock:
            return self._bathy_at(p, url, fetcher, m, n, ox, oy)

    def _bathy_at(self, p, url, fetcher, m, n, ox, oy):
        body, mine, fresh = None, False, False
        if p is not None:
            import xproc

            def kept():
                try:
                    with open(p, "rb") as fh:
                        got = fh.read()
                except OSError:
                    return None
                if got:
                    cachemod.touch_once(p)
                return got or None
            body, mine = xproc.once(p + ".lock", kept, BATHY_WAIT_S)
        try:
            if body is None:
                if fetcher is None:
                    return None
                body = fetcher.get(url).body
                fresh = True
            else:
                fresh = False
            from PIL import Image
            im = Image.open(io.BytesIO(body))
            if im.mode != "F" or im.size != (m, m):
                raise ValueError(f"unexpected bathymetry image {im.mode} {im.size}")
            a = np.array(im.resize((n, n), Image.BILINEAR), np.float32)
            if fresh and p is not None:     # (a good answer alone kept: a bad one is asked again later)
                try:
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    tmp = staging.tmp_for(p)
                    with open(tmp, "wb") as fh:
                        fh.write(body)
                    staging.replace_cached(tmp, p)
                except OSError as e:
                    log.debug("sea: bathymetry %s not kept: %s", p, e)
        except Exception as e:          # netfetch.FetchError, a bad image: later
            log.info("sea: no bathymetry for the cell at %d,%d (%s)", ox, oy, e)
            if body is not None and not fresh and p is not None:
                try:
                    os.remove(p)        # (a damaged kept answer: asked again next time)
                except OSError:
                    pass
            return None
        finally:
            if mine:
                import xproc
                xproc.release(p + ".lock")
        a[(a < -11000) | (a > 9000)] = np.nan     # nodata
        return a

    @staticmethod
    def _river_rows(f):
        sub = f.attrs["subtype"]
        cls = f.attrs.get("class", np.full(len(sub), "", object))
        inter = f.attrs.get("is_intermittent", np.zeros(len(sub), bool))
        ok = np.isin(sub, RIVER_SUBTYPES) & ~np.isin(cls, RIVER_SKIP_CLASSES) & (f.kind == 3)
        return np.flatnonzero(ok & ~np.asarray(inter, bool))

    def _water_lines(self, x, y, only_kind=None, skip_intermittent=True):
        """Non-underground waterway polylines in neighbouring cells (LINE_CELLS), sorted by feature id."""
        import riverlines
        seen, lines = set(), []
        for dy in range(-LINE_CELLS, LINE_CELLS + 1):
            for dx in range(-LINE_CELLS, LINE_CELLS + 1):
                f = self._water((mapcells.ZOOM, x + dx, y + dy))
                if f is None:
                    continue
                cls = f.attrs.get("class", np.full(len(f.kind), "", object))
                inter = f.attrs.get("is_intermittent", np.zeros(len(f.kind), bool))
                for i in np.flatnonzero(f.kind == 2):
                    kind = riverlines._kind(str(f.attrs["subtype"][i]), str(cls[i]))
                    gid = str(f.ids[i])
                    if kind is None or gid in seen or riverlines.underground(f, i):
                        continue
                    if only_kind is not None and kind != only_kind:
                        continue
                    if skip_intermittent and bool(inter[i]):
                        continue
                    seen.add(gid)
                    lines.append((gid, kind, [ring for part in f.parts(i) for ring in part]))
        lines.sort(key=lambda r: r[0])      # (in id order: the same whichever cell met a line first)
        return lines

    @staticmethod
    def _bridge_channel_path(full_m, wet_m, lv, coarse_c, sj, si, max_px):
        """Minimum elevation-weighted path inside `full_m` from dry rim pixel `(sj, si)` to any pixel of `wet_m`,
        or None if unreachable within `max_px`."""
        import heapq
        n_y, n_x = full_m.shape
        r = int(math.ceil(max_px)) + 4
        j_lo, j_hi = max(0, sj - r), min(n_y, sj + r + 1)
        i_lo, i_hi = max(0, si - r), min(n_x, si + r + 1)
        sub_m = full_m[j_lo:j_hi, i_lo:i_hi]
        sub_w = wet_m[j_lo:j_hi, i_lo:i_hi]
        if not sub_w.any():
            return None
        s_y, s_x = sj - j_lo, si - i_lo
        if coarse_c is not None:
            pj, pi = np.nonzero(sub_m)
            eb_flat = SeaCarver._coarse_eval(coarse_c, pj + j_lo, pi + i_lo)
            eb = np.zeros(sub_m.shape, np.float64)
            eb[pj, pi] = np.maximum(0.0, eb_flat - lv)
        else:
            eb = np.zeros(sub_m.shape, np.float64)
        h, w = sub_m.shape
        dist = np.full((h, w), np.inf, np.float64)
        step_d = np.full((h, w), np.inf, np.float64)
        prev = np.full((h, w, 2), -1, np.int32)
        dist[s_y, s_x] = 0.0
        step_d[s_y, s_x] = 0.0
        pq = [(0.0, s_y, s_x)]
        nbrs = ((-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0),
                (-1, -1, 1.41421356), (-1, 1, 1.41421356), (1, -1, 1.41421356), (1, 1, 1.41421356))
        goal = None
        while pq:
            cost, cy, cx = heapq.heappop(pq)
            if cost > dist[cy, cx]:
                continue
            if sub_w[cy, cx]:
                goal = (cy, cx)
                break
            cd = step_d[cy, cx]
            for dy, dx, ds in nbrs:
                ny_, nx_ = cy + dy, cx + dx
                if 0 <= ny_ < h and 0 <= nx_ < w and sub_m[ny_, nx_]:
                    nd_len = cd + ds
                    if nd_len > max_px:
                        continue
                    nc = cost + ds * (1.0 + 0.5 * eb[ny_, nx_])
                    if nc < dist[ny_, nx_]:
                        dist[ny_, nx_] = nc
                        step_d[ny_, nx_] = nd_len
                        prev[ny_, nx_, 0] = cy
                        prev[ny_, nx_, 1] = cx
                        heapq.heappush(pq, (nc, ny_, nx_))
        if goal is None:
            return None
        path = []
        cy, cx = goal
        while cy >= 0 and cx >= 0:
            path.append((float(cx + i_lo), float(cy + j_lo)))
            py_, px_ = int(prev[cy, cx, 0]), int(prev[cy, cx, 1])
            cy, cx = py_, px_
        path.reverse()
        # Step 1 LINE_STEP_PX deeper into wet_m along entry heading so _carve_run cleanly anchors onto held.
        if len(path) >= 2:
            vx = path[-1][0] - path[-2][0]
            vy = path[-1][1] - path[-2][1]
            norm = math.hypot(vx, vy)
            if norm > 1e-6:
                ex = int(round(path[-1][0] + vx / norm * LINE_STEP_PX))
                ey = int(round(path[-1][1] + vy / norm * LINE_STEP_PX))
                if 0 <= ey < n_y and 0 <= ex < n_x and full_m[ey, ex]:
                    path.append((float(ex), float(ey)))
        return path

    @staticmethod
    def _bridge_lake_arms(lines, lake_arms, ox, oy, n, px):
        """Extend waterway endpoints terminating in a standing lake's dry outer rim into its wet basin."""
        if not lake_arms:
            return lines
        r_join = max(2, int(round(LAKE_MOUTH_JOIN_M / px)))
        max_px = LAKE_BRIDGE_MAX_M / px
        bounds = []
        for full_m, wet_m, lv, coarse_c in lake_arms:
            jj, ii = np.nonzero(full_m)
            bounds.append((int(jj.min()), int(jj.max()), int(ii.min()), int(ii.max()), full_m, wet_m, lv, coarse_c))
        out = []
        for gid, kind, rings in lines:
            new_rings = []
            for ring in rings:
                r_arr = np.asarray(ring, np.float64)
                if len(r_arr) < 2:
                    new_rings.append(ring)
                    continue
                mx, my = _merc(r_arr[:, 1], r_arr[:, 0])
                qx, qy = mx - ox, my - oy
                pref, suff = None, None
                for end_idx in (0, -1):
                    px0, py0 = float(qx[end_idx]), float(qy[end_idx])
                    if not (-r_join <= px0 < n + r_join and -r_join <= py0 < n + r_join):
                        continue
                    ci0, cj0 = int(round(px0)), int(round(py0))
                    best_path = None
                    for jmin, jmax, imin, imax, full_m, wet_m, lv, coarse_c in bounds:
                        if cj0 < jmin - r_join or cj0 > jmax + r_join or ci0 < imin - r_join or ci0 > imax + r_join:
                            continue
                        j_a, j_b = max(0, cj0 - r_join), min(n, cj0 + r_join + 1)
                        i_a, i_b = max(0, ci0 - r_join), min(n, ci0 + r_join + 1)
                        sub = full_m[j_a:j_b, i_a:i_b]
                        if not sub.any():
                            continue
                        sj_s, si_s = np.nonzero(sub)
                        sj_s, si_s = sj_s + j_a, si_s + i_a
                        dy_s, dx_s = sj_s - py0, si_s - px0
                        d2 = dy_s * dy_s + dx_s * dx_s
                        k_best = int(np.argmin(d2))
                        if d2[k_best] > r_join * r_join:
                            continue
                        sj, si = int(sj_s[k_best]), int(si_s[k_best])
                        if wet_m[sj, si]:
                            continue
                        path = SeaCarver._bridge_channel_path(full_m, wet_m, lv, coarse_c, sj, si, max_px)
                        if path is not None and (best_path is None or len(path) < len(best_path)):
                            best_path = path
                    if best_path is not None and len(best_path) >= 2:
                        step = max(1, int(LINE_STEP_PX))
                        sub_p = best_path[::step]
                        if sub_p[-1] != best_path[-1]:
                            sub_p.append(best_path[-1])
                        parr = np.asarray(sub_p, np.float64)
                        bla, blo = _lonlat(ox + parr[:, 0] + 0.5, oy + parr[:, 1] + 0.5)
                        ext_ll = np.column_stack([blo, bla])
                        close_end = float(dnp.hypot(parr[0, 0] - px0, parr[0, 1] - py0)) < 1.5
                        if end_idx == 0:
                            pref = ext_ll[::-1][:-1] if close_end else ext_ll[::-1]
                        else:
                            suff = ext_ll[1:] if close_end else ext_ll
                parts = [p for p in (pref, r_arr, suff) if p is not None and len(p)]
                new_rings.append(np.concatenate(parts, axis=0) if len(parts) > 1 else ring)
            out.append((gid, kind, new_rings))
        return out

    @staticmethod
    def _clamp_sills(q, e_run, level, held, px):
        """Anchor probes touching existing lakes/seas and clamp downstream canyon-bleed sill humps."""
        qi = np.floor(q[:, 0]).astype(np.int64)
        qj = np.floor(q[:, 1]).astype(np.int64)
        n = level.shape[0]
        in_r = (qi >= 0) & (qi < n) & (qj >= 0) & (qj < n)
        on_h = np.zeros(len(q), bool)
        on_h[in_r] = held[qj[in_r], qi[in_r]]
        if not on_h.any():
            return e_run
        out = e_run.copy()
        h_idx = np.flatnonzero(on_h)
        hlv = level[qj[h_idx], qi[h_idx]].astype(np.float64)
        out[h_idx] = np.minimum(out[h_idx], hlv)
        max_steps = max(2, int(round(SILL_SCAN_M / (max(1, LINE_STEP_PX) * px))))
        # Outflow leaving held water forward along q cannot climb a DEM-smear sill above lake level before descending.
        seg_jumps = np.flatnonzero(np.diff(on_h.astype(np.int8)) == -1)
        for k0 in seg_jumps:
            h0 = float(level[qj[k0], qi[k0]])
            end_s = min(len(out), k0 + max_steps + 1)
            below = np.flatnonzero(out[k0 + 1:end_s] <= h0)
            if len(below):
                k_end = k0 + 1 + int(below[0])
                span = out[k0 + 1:k_end]
                if len(span) and float(span.max()) <= h0 + SILL_MAX_M:
                    out[k0 + 1:k_end] = np.minimum(span, h0)
        return out

    def _carve_lines(self, x, y, ox, oy, n, px, depth, level, outline, lake_arms=()):
        """Streams and rivers along their lines (riverlines.py draws them): every LINE_STEP_PX, the level is
        the lowest DEM within half the width (the channel), the width the river's outline's where it has
        one (twice the distance to its edge) else riverlines.WIDTH_M; the bed is carved to
        level - D (1 - (d / hw)^2) inside the half width hw (D = width / 6 in LINE_DEPTH_M), the bank
        above kept below level + (d - hw) * LINE_BANK_SLOPE (a negative depth). Pixels the sea, a lake or a
        flattened river already hold are left alone. The pixels drawn join the outline (no lake tiles
        there; riverlines reads their level)."""
        import riverlines
        held = np.isfinite(level)
        kmax = int(math.ceil(riverlines.WIDTH_MAX_M / 2 / px))
        o_dist = shore_steps(outline, min(kmax, 256)).astype(np.float32) * px if outline.any() else None
        drawn = np.zeros((n, n), bool)
        lines = self._bridge_lake_arms(self._water_lines(x, y), lake_arms, ox, oy, n, px)
        runs = []
        for _gid, kind, rings in lines:
            for ring in rings:
                mx, my = _merc(ring[:, 1], ring[:, 0])
                runs.extend((q, kind) for q in self._line_runs(np.stack([mx - ox, my - oy], -1), n, px))
        # every run's DEM probes in one sample (its tiles fetched at once): a run at a time was a network round trip
        # each, ~40 s of a fresh place's first block on a slow line (Ostrava, a Windows PC on Wi-Fi, 2026-10-28)
        probes = [self._run_probes(q, kind, n, px, o_dist, ox, oy) for q, kind in runs]
        if probes:
            la = np.concatenate([p[1] for p in probes])
            lo = np.concatenate([p[2] for p in probes])
            try:
                e_all = np.asarray(self.dem.sample(la, lo, LAKE_DEM_ZOOM), np.float64)
            except Exception as ex:
                log.debug("stream levels: %s", ex)
                e_all = None
            k = 0
            for (q, _kind), (w, pla, _plo) in zip(runs, probes):
                m = len(pla)
                if e_all is not None:
                    e_run = self._clamp_sills(q, e_all[k:k + m].reshape(9, -1).min(axis=0), level, held, px)
                    self._carve_run(q, w, e_run, n, px, depth, level, held, drawn)
                k += m
        outline |= drawn

    def _river_line_px(self, x, y, ox, oy, n):
        """The pixels the centrelines of class river (not streams) of the cells around (LINE_CELLS) cross."""
        out = np.zeros((n, n), bool)
        for _gid, _kind, rings in self._water_lines(x, y, only_kind="river", skip_intermittent=False):
            for ring in rings:
                mx, my = _merc(ring[:, 1], ring[:, 0])
                q = np.stack([mx - ox, my - oy], -1)
                seg = dnp.hypot(*np.diff(q, axis=0).T)
                t = np.r_[0.0, np.cumsum(seg)]
                if t[-1] <= 0:
                    continue
                u = np.arange(0.0, t[-1], 0.5)
                ii = np.floor(dnp.interp(u, t, q[:, 0])).astype(np.int64)
                jj = np.floor(dnp.interp(u, t, q[:, 1])).astype(np.int64)
                ok = (ii >= 0) & (ii < n) & (jj >= 0) & (jj < n)
                out[jj[ok], ii[ok]] = True
        return out

    def _line_runs(self, pts, n, px):
        """The sample runs (each (k, 2) pixel points) of a line pts that can reach the raster (_carve_run's)."""
        import riverlines
        wmax = riverlines.WIDTH_MAX_M / px
        if (len(pts) < 2 or pts[:, 0].max() < -wmax or pts[:, 1].max() < -wmax or pts[:, 0].min() > n + wmax
                or pts[:, 1].min() > n + wmax):
            return []
        seg = dnp.hypot(*np.diff(pts, axis=0).T)
        s = np.r_[0.0, np.cumsum(seg)]
        if s[-1] <= 0:
            return []
        t = np.linspace(0.0, s[-1], max(2, int(math.ceil(s[-1] / LINE_STEP_PX)) + 1))
        q = np.stack([dnp.interp(t, s, pts[:, 0]), dnp.interp(t, s, pts[:, 1])], -1)
        # only the samples whose channel and bank can reach the raster, and one either side (their segments): each
        # sample's level is its own; the whole river's were read for every raster, a long river's ~20,000 at a time
        # (~300 km2 of DEM for one road tile on a first visit to rural Pennsylvania, 2026-10-27)
        m = wmax + LINE_BANK_M / px + 2 * LINE_STEP_PX
        near = (q[:, 0] >= -m) & (q[:, 0] <= n + m) & (q[:, 1] >= -m) & (q[:, 1] <= n + m)
        if not near.any():
            return []
        if near.all():
            return [q]
        keep = near.copy()
        keep[:-1] |= near[1:]
        keep[1:] |= near[:-1]
        runs = np.flatnonzero(np.diff(np.r_[0, keep.astype(np.int8), 0]))
        return [q[a:b] for a, b in zip(runs[::2], runs[1::2]) if b - a >= 2]

    def _run_probes(self, q, kind, n, px, o_dist, ox, oy):
        """(w, la, lo): a run's widths (m) and its DEM probes (the point and 8 around it at half the width,
        <= LINE_PROBE_MAX_M), 9 blocks of len(q)."""
        import riverlines
        w = np.full(len(q), riverlines.WIDTH_M[kind])
        if o_dist is not None:          # in an outline: twice the distance to its edge
            qi = np.clip(np.round(q).astype(np.int64), 0, n - 1)
            inr = (q[:, 0] >= 0) & (q[:, 0] < n) & (q[:, 1] >= 0) & (q[:, 1] < n)
            od = np.where(inr, o_dist[qi[:, 1], qi[:, 0]], 0.0)
            w = np.where(od > 0, np.maximum(2 * od, w), w)
        w = np.minimum(w, riverlines.WIDTH_MAX_M)
        # the level: the lowest DEM at the point and 8 around it at half the width (<= LINE_PROBE_MAX_M)
        r = np.clip(w / 2, 2.0, LINE_PROBE_MAX_M) / px
        ang = np.arange(8) * (np.pi / 4)
        pxs = np.concatenate([q[:, 0]] + [q[:, 0] + r * dmath.cos(a) for a in ang])
        pys = np.concatenate([q[:, 1]] + [q[:, 1] + r * dmath.sin(a) for a in ang])
        la, lo = _lonlat(ox + pxs + 0.5, oy + pys + 0.5)
        return w, np.asarray(la, np.float64), np.asarray(lo, np.float64)

    def _carve_run(self, q, w, e, n, px, depth, level, held, drawn):
        """One run carved (Rust: earthfast.carve_segments): q its points, w their widths (m), e the lowest DEM of
        their probes (_run_probes)."""
        lv = np.round(e / LEVEL_Q) * LEVEL_Q
        hw = w / 2 / px
        D = np.clip(w / 6.0, *LINE_DEPTH_M)
        bank = LINE_BANK_M / px
        # each segment's box of pixels: the bed inside the half width, the bank beyond it; the deeper cut wins where
        # lines meet (a confluence), a pixel not cut yet takes this one (Rust: earthfast.carve_segments)
        import fast
        fast.require(67, "carve_segments")
        fast._ef.carve_segments(np.ascontiguousarray(q, np.float64), np.asarray(hw, np.float64),
                                np.asarray(lv, np.float64), np.asarray(D, np.float64), float(bank), float(px),
                                float(LINE_BANK_SLOPE), held, depth, level, drawn)

    def _coarse_dem(self, m, ox, oy):
        """The DEM every RIVER_DEM_STEP pixels over m's bounding box: (grid, j0, i0), None without one."""
        jj, ii = np.nonzero(m)
        k = RIVER_DEM_STEP
        j0, j1 = jj.min() // k, jj.max() // k + 1
        i0, i1 = ii.min() // k, ii.max() // k + 1
        gj, gi = np.meshgrid(np.arange(j0, j1 + 1), np.arange(i0, i1 + 1), indexing="ij")
        lat, lon = _lonlat(ox + gi * k + k / 2, oy + gj * k + k / 2)
        try:
            e = np.asarray(self.dem.sample(lat.ravel(), lon.ravel(), LAKE_DEM_ZOOM), np.float64).reshape(gj.shape)
        except Exception as ex:
            log.debug("water levels: %s", ex)
            return None
        return e, j0, i0

    def _river_levels(self, m, ox, oy):
        """The water level of every river pixel (m): from the DEM every RIVER_DEM_STEP pixels, the lowest of
        the 3 x 3 samples around (the surface rather than a bank), quantised to LEVEL_Q. Only rivers whose
        surface the DEM flattens (US DEMs do for rivers wider than ~30 m): a connected river whose inner
        samples (away from its edge) stand more than RIVER_FLAT_M above that surface at their 90th
        percentile (a creek in a wide outline, a rough channel), or that has none, gets none (NaN: no
        water, no carving; riverlines.py draws it as River objects). NaN too where the DEM
        is more than WATER_BANK_M above the level. None without a DEM."""
        c = self._coarse_dem(m, ox, oy)
        if c is None:
            return None
        e, j0, i0 = c
        k = RIVER_DEM_STEP
        jj, ii = np.nonzero(m)
        cj, ci = jj // k - j0, ii // k - i0
        cm = np.zeros(e.shape, bool)
        cm[cj, ci] = True
        p = np.pad(np.where(cm, e, np.inf), 1, constant_values=np.inf)
        lo = np.min(np.stack([p[a:a + e.shape[0], b:b + e.shape[1]] for a in range(3) for b in range(3)]), axis=0)
        q = np.pad(cm, 1)
        inner = np.all(np.stack([q[a:a + e.shape[0], b:b + e.shape[1]] for a in range(3) for b in range(3)]), axis=0)
        flat = np.zeros(e.shape, bool)
        for comp in _components(cm):
            core = inner[comp]          # judged away from its edge (the outline's cells there read the banks)
            if core.any() and np.percentile((e[comp] - lo[comp])[core], 90) <= RIVER_FLAT_M:
                flat[comp] = True
        # the surface smoothed over the river's own samples (a flattened DEM still steps by ~0.6 m within
        # 128 m below a dam: tiles fitted to it split into dozens of small ones, 2026-10-13)
        sm = _box_mean(np.where(cm & np.isfinite(lo), lo, 0.0), (cm & np.isfinite(lo)).astype(np.float64),
                       RIVER_SMOOTH)
        lvl = np.round(sm[cj, ci] / LEVEL_Q) * LEVEL_Q
        ok = flat[cj, ci] & (e[cj, ci] <= lvl + WATER_BANK_M) & np.isfinite(lvl)
        out = np.full(m.shape, np.nan, np.float32)
        out[jj, ii] = np.where(ok, lvl, np.nan)
        return out

    @staticmethod
    def _coarse_eval(c, jj, ii):
        """Bilinearly interpolate a coarse DEM grid (e, j0, i0) at pixel centers `(jj + 0.5, ii + 0.5)`."""
        e, j0, i0 = c
        k = RIVER_DEM_STEP
        fj = np.clip((jj + 0.5 - k / 2.0) / k - j0, 0.0, e.shape[0] - 1.0)
        fi = np.clip((ii + 0.5 - k / 2.0) / k - i0, 0.0, e.shape[1] - 1.0)
        ja = np.floor(fj).astype(np.intp)
        ia = np.floor(fi).astype(np.intp)
        jb = np.minimum(ja + 1, e.shape[0] - 1)
        ib = np.minimum(ia + 1, e.shape[1] - 1)
        wj = fj - ja
        wi = fi - ia
        return ((1.0 - wj) * ((1.0 - wi) * e[ja, ia] + wi * e[ja, ib])
                + wj * ((1.0 - wi) * e[jb, ia] + wi * e[jb, ib]))

    def _lake_dry_with_coarse(self, m, level, ox, oy, bank=WATER_BANK_M, px=None):
        """The dry mask of a lake polygon and its coarse DEM grid: bilinear over the coarse grid to avoid
        blocky 4x4 staircases, with sub-threshold isolated interior DEM specks ignored when px is given."""
        c = self._coarse_dem(m, ox, oy)
        dry = np.zeros(m.shape, bool)
        if c is None:
            return dry, None
        jj, ii = np.nonzero(m)
        dry[jj, ii] = self._coarse_eval(c, jj, ii) > level + bank
        if px is not None and dry.any():
            q = np.pad(m, 1)
            edge = m & ~(q[:-2, 1:-1] & q[2:, 1:-1] & q[1:-1, :-2] & q[1:-1, 2:])
            min_px = max(1, int(round(LAKE_ISLAND_MIN_M2 / (px * px))))
            for comp in _components(dry):
                if len(comp[0]) < min_px and not edge[comp].any():
                    dry[comp] = False
        return dry, c

    def _lake_dry(self, m, level, ox, oy, bank=WATER_BANK_M, px=None):
        """The pixels of a lake (m) whose DEM stands more than bank (default WATER_BANK_M) above its level: banks and
        islands its outline includes, left dry."""
        return self._lake_dry_with_coarse(m, level, ox, oy, bank=bank, px=px)[0]

    @staticmethod
    def _sea_rows(f):
        """The rows of the sea: ocean polygons and water areas tagged as tidal ones (SEA_WATER_TAGS)."""
        sub = f.attrs["subtype"]
        ok = np.isin(sub, SEA_SUBTYPES)
        tags = f.attrs.get("tags")
        if tags is not None:
            ok |= np.array([any(t in str(v).replace(" ", "") for t in SEA_WATER_TAGS) for v in tags], bool)
        return np.flatnonzero(ok & (f.kind == 3))

    def _near_sea_level(self, m, ox, oy):
        """Is the DEM inside the pixels m (a water area tagged as the sea's: SEA_WATER_TAGS) near sea level (median at
        most TAG_SEA_MAX_M)? Lake Michigan's harbours, tagged harbour at 176 m, were carved as the sea down to 0 m:
        holes 180 m deep along Chicago's lakeshore (GitHub #45); Sydney Harbour's DEM reads 2-6 m. Yes without a DEM."""
        jj, ii = np.nonzero(m)
        if len(jj) == 0:
            return True
        if len(jj) > LEVEL_SAMPLES:
            sel = np.linspace(0, len(jj) - 1, LEVEL_SAMPLES).astype(np.int64)
            jj, ii = jj[sel], ii[sel]
        lat, lon = _lonlat(ox + ii + 0.5, oy + jj + 0.5)
        try:
            e = np.asarray(self.dem.sample(lat, lon, LAKE_DEM_ZOOM), np.float64)
        except Exception as ex:         # no DEM there yet: as tagged
            log.debug("tagged sea level: %s", ex)
            return True
        e = e[np.isfinite(e)]
        return not len(e) or float(np.median(e)) <= TAG_SEA_MAX_M

    @staticmethod
    def _lake_rows(f):
        sub = f.attrs["subtype"]
        cls = f.attrs.get("class", np.full(len(sub), "", object))
        inter = f.attrs.get("is_intermittent", np.zeros(len(sub), bool))
        name = f.attrs.get("name", np.full(len(sub), "", object))
        fountain = np.array(["fountain" in str(v).lower() for v in name], bool)
        ok = np.isin(sub, LAKE_SUBTYPES) & ~np.isin(cls, LAKE_SKIP_CLASSES) & (f.kind == 3) & ~fountain
        return np.flatnonzero(ok & ~np.asarray(inter, bool))

    def _lake_fit(self, m, ox, oy, px, wet=None):
        """(level, bank) for a lake (its pixels m): uses the deep inner core when available so unflattened alpine
        lakes with mountain-wall DEM bleed still keep their basin level (p25 clamped by shore ground) and modest
        bank tolerance, while sloping rivers (> LAKE_UNFLAT_M or core span > LAKE_CORE_SPAN_M) stay rejected."""
        cnt = int(m.sum())
        if cnt < LAKE_MIN_PX:
            return None
        deep = shore_steps(m, LAKE_CORE_PX) >= LAKE_CORE_PX
        if deep.sum() >= LAKE_CORE_MIN_PX:
            samp = deep
        else:
            inner = shore_steps(m, 3) >= 3
            samp = inner if inner.sum() >= 20 else m
        jj, ii = np.nonzero(samp)
        if len(jj) > LEVEL_SAMPLES:
            sel = np.linspace(0, len(jj) - 1, LEVEL_SAMPLES).astype(np.int64)   # deterministic subsample
            jj, ii = jj[sel], ii[sel]
        lat, lon = _lonlat(ox + ii + 0.5, oy + jj + 0.5)
        try:
            e = np.asarray(self.dem.sample(lat, lon, LAKE_DEM_ZOOM), np.float64)
        except Exception as ex:         # no DEM there yet: no lake for now
            log.debug("lake level: %s", ex)
            return None
        e = e[np.isfinite(e)]
        if len(e) < 20:
            return None
        p10, p25, p50, p75, p90 = np.percentile(e, [10, 25, 50, 75, 90])
        span = float(p90 - p10)
        if span > LAKE_UNFLAT_M:
            return None
        if span > LAKE_FLAT_M and float(p75 - p10) > LAKE_CORE_SPAN_M:
            return None
        lv = float(p25) if span > LAKE_FLAT_M else float(p50)
        bank = WATER_BANK_M if span <= LAKE_FLAT_M else max(WATER_BANK_M, min(LAKE_BANK_MAX_M, span))
        shore = self._shore_ground(m, ox, oy, wet)
        if shore is not None:
            lv = min(lv, shore - SHORE_DROP_M)
        return float(round(lv / LEVEL_Q) * LEVEL_Q), float(bank)

    def _lake_level(self, m, ox, oy, px, wet=None):
        """The water level of a lake (its pixels m), quantised to LEVEL_Q, or None if rejected."""
        fit = self._lake_fit(m, ox, oy, px, wet=wet)
        return None if fit is None else fit[0]

    def _shore_ground(self, m, ox, oy, wet=None):
        """The SHORE_PCT percentile of the ground in a ring SHORE_RING_PX outside the lake's pixels m, but on the
        water wet (None: no ring in the raster or no DEM)."""
        jm, im = np.nonzero(m)
        if len(jm) == 0:
            return None
        r = SHORE_RING_PX[1] + 2                    # (the lake's box and the ring round it only)
        j0, j1 = max(0, int(jm.min()) - r), min(m.shape[0], int(jm.max()) + r + 1)
        i0, i1 = max(0, int(im.min()) - r), min(m.shape[1], int(im.max()) + r + 1)
        out = shore_steps(~m[j0:j1, i0:i1], SHORE_RING_PX[1] + 1)
        ring = (out >= SHORE_RING_PX[0]) & (out <= SHORE_RING_PX[1])
        if wet is not None:
            ring &= ~wet[j0:j1, i0:i1]
        jj, ii = np.nonzero(ring)
        jj, ii = jj + j0, ii + i0
        if len(jj) < 20:
            return None
        if len(jj) > LEVEL_SAMPLES:
            sel = np.linspace(0, len(jj) - 1, LEVEL_SAMPLES).astype(np.int64)
            jj, ii = jj[sel], ii[sel]
        lat, lon = _lonlat(ox + ii + 0.5, oy + jj + 0.5)
        try:
            e = np.asarray(self.dem.sample(lat, lon, LAKE_DEM_ZOOM), np.float64)
        except Exception as ex:
            log.debug("lake shore: %s", ex)
            return None
        e = e[np.isfinite(e)]
        return float(np.percentile(e, SHORE_PCT)) if len(e) >= 20 else None

    @staticmethod
    def _rasterise(f, i, water, ox, oy):
        n = water.shape[0]
        for part in f.parts(i):
            rings = []
            for ring in part:
                mx, my = _merc(ring[:, 1], ring[:, 0])
                rings.append(np.stack([mx - ox, my - oy], -1))
            allp = np.concatenate(rings)
            i0, j0 = max(0, int(np.floor(allp[:, 0].min()))), max(0, int(np.floor(allp[:, 1].min())))
            i1, j1 = min(n, int(np.ceil(allp[:, 0].max())) + 1), min(n, int(np.ceil(allp[:, 1].max())) + 1)
            if i1 <= i0 or j1 <= j0:
                continue
            gi, gj = np.meshgrid(np.arange(i0, i1) + 0.5, np.arange(j0, j1) + 0.5)
            pts = np.stack([gi.ravel(), gj.ravel()], -1)
            inside = np.zeros(len(pts), bool)
            for r in rings:             # even-odd: holes (islands) cut out
                inside ^= Path(r).contains_points(pts)
            water[j0:j1, i0:i1] |= inside.reshape(j1 - j0, i1 - i0)

    # --- queries --------------------------------------------------------------------------------
    def ready(self, x, y):
        """Cell (x, y)'s raster is at hand (in memory or on disk): a lookup will not wait for the network."""
        with self._lock:
            if (x, y) in self._mem:
                return True
        p = self._path(x, y)
        return bool(p and os.path.exists(p))

    def _warm_loop(self):
        while True:
            pacer.hold()                # (a teleport's first block first)
            with self._warm_cv:
                while not self._warm:
                    self._warm_cv.wait()
                k = self._warm.pop(0)
            try:
                self.raster(*k)
            except Exception:
                log.exception("sea: building cell %s", k)

    def warm(self, keys):
        """Build these cells' rasters in the background (one thread, in order)."""
        with self._warm_cv:
            if keys:
                self.warm_asked += 1
            for k in keys:
                if k not in self._warm:
                    self._warm.append(k)
            if self._warm_thread is None:
                self._warm_thread = threading.Thread(target=self._warm_loop, daemon=True, name="sea-warm")
                self._warm_thread.start()
            self._warm_cv.notify()

    def water(self, lat, lon, wait=True):
        """(floor depth below the surface, the surface's level) at the points: depth 0 and level NaN on
        land; the depth bilinear (continuous across the shore), the level of the nearest pixel.
        wait=False: cells not at hand are left out (and built in the background); a third array then
        says which points were known."""
        lat = np.asarray(lat, np.float64)
        lon = np.asarray(lon, np.float64)
        d = np.zeros(lat.shape, np.float32)
        lv = np.full(lat.shape, np.nan, np.float32)
        known = np.ones(lat.shape, bool)
        if lat.size == 0:
            return (d, lv) if wait else (d, lv, known)
        mx, my = _merc(lat, lon)
        cx = np.floor(mx / CELL_PX).astype(np.int64)
        cy = np.floor(my / CELL_PX).astype(np.int64)
        pts = tuple(np.ascontiguousarray(a.reshape(-1)) for a in (mx, my, cx, cy))
        out = (d.reshape(-1), lv.reshape(-1))      # (views: written in place)
        later = []
        if wait:
            # the cells not at hand built side by side, their water cells fetched side by side first (one after
            # another they were 4-20 s of a fresh place's first graded block: Norwich 2026-10-30)
            need = [(int(kx), int(ky)) for kx, ky in _cells_of(cx, cy) if not self.ready(int(kx), int(ky))]
            if len(need) > 1:
                with ThreadPoolExecutor(min(len(need), FETCH_THREADS), thread_name_prefix="sea-cells") as ex:
                    list(ex.map(lambda k: self._water((mapcells.ZOOM, k[0], k[1])), need))
                    list(ex.map(lambda k: self.land_raster(*k), need))
        for kx, ky in _cells_of(cx, cy):
            if wait:
                r, full = self.land_raster(int(kx), int(ky))
            elif self.ready(int(kx), int(ky)):
                r, full = self.raster(int(kx), int(ky)), True
            else:
                with self._lock:
                    r = self._land.get((int(kx), int(ky)))
                    if r is not None:
                        self._replay((int(kx), int(ky)))
                if r is None:
                    later.append((int(kx), int(ky)))
                    known[(cx == kx) & (cy == ky)] = False
                    continue
                full = False
            if r is None:
                continue
            if not _lookup(r, pts, int(kx), int(ky), out, not full):
                if not wait:                        # (by the sea: not at hand until its bathymetry is in)
                    later.append((int(kx), int(ky)))
                    known[(cx == kx) & (cy == ky)] = False
                    continue
                r = self.raster(int(kx), int(ky))   # (a point by the sea: its floor waits for the bathymetry)
                if r is None:
                    continue
                _lookup(r, pts, int(kx), int(ky), out, False)
        if later:
            import revisit
            revisit.fault()                 # (left out: nothing built now is kept)
            self.warm(later)
        return (d, lv) if wait else (d, lv, known)

    def depth(self, lat, lon):
        """Floor depth below the water surface at the points (0 on land and away from water)."""
        return self.water(lat, lon)[0]

    def carve(self, lat, lon, z):
        """z (DEM heights at the points) with the beds of the sea, the lakes and the rivers carved in (a
        negative depth: a stream's bank, kept no higher than its level plus that)."""
        d, lv = self.water(lat, lon)
        import fast
        fast.require(564, "terrain water beds")
        heights = np.broadcast_to(np.asarray(z, np.float64), d.shape)
        carved = fast._ef.block_carve(heights.ravel(), d.ravel(), lv.ravel())
        return z if carved is None else carved.reshape(d.shape)

    def lake_at(self, lat, lon, wait=True):
        """The level of the lakes (still water above sea level) at the points: NaN on land, at sea, away
        from water and in rivers (they slope: River objects, riverlines.py, not flat tiles; their beds are
        carved here all the same); wait=False: also in cells not at hand yet, built in the background."""
        d, lv = self.water(lat, lon, wait=wait)[:2]
        return np.where((d > 0) & (np.abs(lv - SEA_E) >= 0.01) & ~self.outline_at(lat, lon), lv, np.nan)

    def outline_at(self, lat, lon):
        """Inside a river outline above sea level (any, flattened or not) at the points; False in cells not
        at hand yet (built in the background)."""
        lat = np.asarray(lat, np.float64)
        lon = np.asarray(lon, np.float64)
        out = np.zeros(lat.shape, bool)
        if lat.size == 0:
            return out
        mx, my = _merc(lat, lon)
        cx = np.floor(mx / CELL_PX).astype(np.int64)
        cy = np.floor(my / CELL_PX).astype(np.int64)
        later = []
        for kx, ky in _cells_of(cx, cy):
            with self._lock:            # (the outlines are the same without the sea's bathymetry: land_raster)
                land = self._land.get((int(kx), int(ky)))
                if land is not None:
                    self._replay((int(kx), int(ky)))
            if land is None and not self.ready(kx, ky):
                later.append((kx, ky))
                continue
            r = land if land is not None else self.raster(kx, ky)
            if r is None:
                continue
            sel = (cx == kx) & (cy == ky)
            ni = np.clip(np.floor(mx[sel] - kx * CELL_PX + 1.0).astype(np.int64), 0, r[2].shape[1] - 1)
            nj = np.clip(np.floor(my[sel] - ky * CELL_PX + 1.0).astype(np.int64), 0, r[2].shape[0] - 1)
            out[sel] = r[2][nj, ni]
        if later:
            self.warm(later)
        return out

    def near(self, lat, lon, radius_m, step_m=250.0):
        """Any sea within radius_m of (lat, lon) (sampled on a step_m grid)."""
        k = int(radius_m // step_m)
        o = np.arange(-k, k + 1) * step_m
        E, N = np.meshgrid(o, o)
        inside = dnp.hypot(E, N) <= radius_m
        la = lat + N[inside] / 111320.0
        lo = lon + E[inside] / (111320.0 * dmath.cos(math.radians(lat)))
        d, lv = self.water(la, lo)
        return bool(((d > 0) & (np.abs(lv - SEA_E) < 0.01)).any())

    def sea_at(self, dem, lat, lon, size, wait=True):
        """Which points of a water tile of `size` m are sea (seatiles.plan): the polygons for the tiles near
        the player, the DEM band for larger tiles (wait=False: also for the cells not at hand yet, which
        are built in the background)."""
        import dem as demmod
        lat = np.asarray(lat, np.float64)
        known = np.zeros(lat.shape, bool)
        if size <= POLY_TILE_MAX:       # the polygons (wait=False: where the cells are at hand; the rest are
            d, lv, known = self.water(lat, lon, wait=False)   # built meanwhile)
            if wait and not known.all():
                d, lv = self.water(lat, lon)
                known[:] = True
            sea = (d > 0) & (np.abs(lv - SEA_E) < 0.01)
            if known.all():
                return sea
        else:
            sea = np.zeros(lat.shape, bool)
        z = demmod.zoom_for(float(np.mean(lat)), size / 16.0)
        z = min(max(z, getattr(demmod, "MIN_ZOOM", 0)), demmod.MAX_ZOOM)
        lon = np.asarray(lon, np.float64)
        e = np.asarray(dem.sample(lat[~known], lon[~known], z), np.float64)
        sea[~known] = (e >= SEA_LO) & (e <= SEA_HI)
        return sea


# Shorelines for the shore sound (the mod's ambience.lua lays the stock "Waves" ribbons along them): the sea's and the
# lakes' edges (not rivers', which have their own sound), lakes under SHORE_MIN_M2 left out (ponds), simplified to
# SHORE_EPS_PX, pieces under SHORE_MIN_LEN_PX dropped; within SHORE_RADIUS_M of the player
SHORE_MIN_M2 = 50000.0
SHORE_EPS_PX = 1.5
SHORE_MIN_LEN_PX = 8.0
SHORE_RADIUS_M = 1500.0
SHORE_KINDS = {1: "lake", 2: "sea"}


def cell_shores(carver, x, y):
    """The shorelines of cell (x, y): [(kind "lake" / "sea", level m, lat (k,), lon (k,))], from its raster
    (earthfast.shore_lines over its own pixels: a line on its edge is the neighbour's)."""
    import fast
    r = carver.raster(x, y)
    if r is None:
        return []
    depth, level, outline = (np.asarray(a) for a in r)     # (all of it: block-stored ones too, _Blocks)
    wet = (depth > 0) & np.isfinite(level) & ~outline
    sea = wet & (np.abs(level - SEA_E) < 0.01)
    kind = np.ascontiguousarray(np.where(sea, 2, np.where(wet, 1, 0)), np.uint8)
    if not kind.any():
        return []
    lat_c = float(_lonlat((x + 0.5) * CELL_PX, (y + 0.5) * CELL_PX)[0])
    min_px = int(SHORE_MIN_M2 / dnp.sq(_px_m(lat_c)))
    fast.require(79, "shore_lines")
    pts, off, wpx, kinds = fast._ef.shore_lines(kind, min_px, SHORE_EPS_PX, SHORE_MIN_LEN_PX, 1, CELL_PX + 1, 1,
                                                CELL_PX + 1)
    out = []
    for k in range(len(kinds)):
        p = pts[off[k]:off[k + 1]]
        la, lo = _lonlat(x * CELL_PX - 1 + p[:, 0], y * CELL_PX - 1 + p[:, 1])     # (corner i: px x*CELL_PX - 1 + i)
        out.append((SHORE_KINDS[int(kinds[k])], float(level[wpx[k, 0], wpx[k, 1]]), la, lo))
    return out


def shore_plan(frame, x, y, carver, radius=SHORE_RADIUS_M):
    """The shorelines within radius of (x, y) in `frame`, from the cells at hand (the others are built in the
    background and come with a later plan): [[key, kind, [[x, y, z], ...]], ...] (z: the water's level), keys naming
    their nodes."""
    import hashlib
    la0, lo0, _ = frame.enu_to_geodetic(x - radius, y - radius, 0.0)
    la1, lo1, _ = frame.enu_to_geodetic(x + radius, y + radius, 0.0)
    try:
        keys = mapcells.cells_for_bbox(float(la0), float(lo0), float(la1), float(lo1), max_cells=64)
    except ValueError:
        return []
    out, later = [], []
    for key in keys:
        cx, cy = int(key.x), int(key.y)
        if not carver.ready(cx, cy):
            later.append((cx, cy))
            continue
        for n, (kind, lv, la, lo) in enumerate(cell_shores(carver, cx, cy)):
            # (east / north at h = 0 as the carved ground's samples, up at the water's level: roads.build_tile)
            e, nn, _ = frame.geodetic_to_enu(la, lo, 0.0)
            z = frame.geodetic_to_enu(la, lo, np.full(len(la), lv))[2]
            nodes = [[round(float(a), 1), round(float(b), 1), round(float(c), 2)] for a, b, c in zip(e, nn, z)]
            h = hashlib.sha1(repr(nodes).encode()).hexdigest()[:8]
            out.append([f"S{cx}_{cy}_{n}_{h}", kind, nodes])
    if later:
        carver.warm(later)
    return out


def sink(e):
    """Far-tile elevations with the DEM's sea (SEA_LO..SEA_HI m) sunk SINK_M below the surface, so the
    far tiles never show through the mod's water tiles (levels without the carved polygons)."""
    e = np.asarray(e, np.float64)
    return np.where((e >= SEA_LO) & (e <= SEA_HI), np.minimum(e, SEA_E - SINK_M), e)


class SeaDem:
    """A dem.Dem-like sampler with the sea floor carved in (carver) or, for the far levels without map
    data (carver None), the DEM's sea sunk (sink)."""

    def __init__(self, dem, carver=None):
        self.dem, self.carver = dem, carver

    def sample(self, lat, lon, zoom, progress=None):
        z = self.dem.sample(lat, lon, zoom, progress) if progress is not None else self.dem.sample(lat, lon, zoom)
        return self.carver.carve(lat, lon, z) if self.carver is not None else sink(z)

    def __getattr__(self, name):
        return getattr(self.dem, name)
