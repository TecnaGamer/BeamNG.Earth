"""Snow on the ground photos (winter plan W2, ~/bnge-tests/winterplan/PLAN.md 3.1 / 3.2; the user, 2026-11-24: a "white
Christmas" build first). BNE_WINTER=on (the settings page's Experimental "Winter") turns it on; off, nothing here is
read, keyed or applied and every photo and key is today's.

The block's base photo and every far tile take the same snow term (earthfast.SnowLook, snowlook.rs), after their roads
and rock, so the two agree at their seam: white where the snow state says so at the texel's own height (our DEM, the
texture's height grid), lower on slopes facing the pole, none on steep rock, the forest's dark crowns mostly kept,
already-white texels left alone. Permanent snow above the climatic snowline in polar / alpine climates only with a
preset (the user, 2026-11-27: "snow should only be shown when its actually snowed"): the real state shows snow only
where the kernel's forcing put it; mapped glaciers and ice are the terrain's own layer (natural.py, surface.py).

The snow state: a FIELD of band tables per forcing cell (the interface with W1's kernel and W5's pack). A Table is up to
8 rows (band elevation m, cover 0..8, depth bin 0..6, age 0..3), lowest first, linear in elevation between rows and
held past the ends, and the road shares (eighths of the ground's cover a road keeps) per plow class P0..P4 and zone
(W3, snowroad.py: lanes, wheel tracks, edge; five values: the lanes' share for every zone), and the share of its still
water frozen (ice; an S1 table has it by height, in its rows). A Field is a resolution (deg) and the
tables by cell (ci, cj) = (floor((lon + 180) / res), floor((90 - lat) / res)), or one table everywhere. Where it comes
from (BNE_SNOW):
  none                  nothing (the keys are today's exactly);
  dusting light heavy deep alpine spring: a fixed debug preset (PRESETS), the same everywhere and on every machine;
  real (the default with BNE_WINTER on): the provider W1 registers (set_provider); none until it does.

Keys: a texture's snow is a pure function of its SPEC (spec_for_box: the tables of the cells round its square, a hash
of them, and whether permanent snow can occur there); the spec's key part (key_parts) joins the season's in the far
tiles' and base photos' revisit keys. No snow on a square (no table with cover there, no polar / alpine climate near
it) is no key part at all: those keys stay what they were. A builder never asks "the current state" twice: the server
makes the spec once and hands the same one to the key and to the render (tex["snow"], earthd's calls).

Never in plans, cell facts or the decision archives (revisit.PLAN_NEUTRAL; nothing the planning reaches imports this).
"""
import collections
import functools
import hashlib
import logging
import os
import threading
from collections import namedtuple

import numpy as np

import fast

# (W1's presets too: BNE_WINTER=light / heavy / ice is the whole winter at that fixed state, its photos from the
# preset's own band table through W1's provider)
ON = os.environ.get("BNE_WINTER", "off").strip().lower() in ("on", "1", "yes", "true", "light", "heavy", "ice")
MODE = (os.environ.get("BNE_SNOW", "") or ("real" if ON else "none")).strip().lower()
# The look's own version: in every spec's key part (bump it with any change of PARAMS, the kernel's snow term or how a
# spec is cut from a field)
LOOK_VERSION = 5          # (2: W3's road zones; 3: road classes on every texture with painted roads; 5: S1's lake ice by
                          # height, a lake whole or not at all, by the water that joins it, the same in every texture of a
                          # level; open lakes dark, whatever the photo's colour. 3 and 4 were the lake ice branch's own too)
GEO_N = 9               # nodes a side of the geodetic grid over a texture (lat, lon, curvature drop, snowline)
FIELD_PAD_CELLS = 1     # cells past the square a spec holds (the texels near its edge blend with them)

# rows: ((z m, cover 0..8, depth 0..6, age 0..3), ...); road: 15 x 0..8 (lanes P0..P4, tracks P0..P4, edges P0..P4;
# or 5: the lanes', every zone alike); ice: 0..8, the share of still water (lakes,
# ponds, reservoirs) frozen and snow-covered (W1: from freezing degree-days; W6 makes it drivable). Moving water (rivers,
# canals) and the sea stay open whatever it says.
Table = namedtuple("Table", "rows road ice", defaults=(0,))
NO_ROAD = (8, 8, 8, 8, 8)
# The photos' paved surfaces (surface.road_mask: carriageways, lots, pads) as one plow class until W3 tells them apart
# (W3: the road graph's classes P0..P4): P2's share of the cover. Main and residential streets are plowed within hours
# of a storm in most snowy places (Minneapolis in January, Mapillary 2026-01-21: bare wet streets, white yards).
PHOTO_ROAD_CLASS = 3            # 1..5 = P0..P4
ROAD_MASK_ON = 128              # of road_mask's 0..255 coverage
# preset road shares (eighths of the ground's cover; lanes, wheel tracks, edges, each P0..P4): plowed main roads with
# slush at their edges, packed side streets with grey tracks
PLOWED = (1, 1, 2, 5, 6) + (0, 0, 0, 2, 3) + (5, 5, 6, 8, 8)
BARE_ROADS = (0, 0, 0, 1, 3) + (0, 0, 0, 0, 1) + (1, 1, 2, 3, 5)    # a dusting does not lie on pavement

# Debug presets (the plan's 2.11: "a preset is a fixed synthetic forcing record"; here the band table it leads to)
PRESETS = {
    "dusting": Table(((0, 4, 1, 0),), BARE_ROADS, 0),
    "light": Table(((0, 7, 2, 0),), PLOWED, 4),
    "heavy": Table(((0, 8, 4, 0),), PLOWED, 8),      # (a long cold spell: lakes frozen and white)
    "deep": Table(((0, 8, 6, 0),), PLOWED, 8),
    # valleys bare, a line about 900 m, deep above 2,200 m
    "alpine": Table(((700, 0, 0, 1), (1100, 8, 3, 0), (2200, 8, 5, 0)), PLOWED, 6),
    # a late-spring line about 1,700 m, old snow
    "spring": Table(((1500, 0, 0, 2), (1900, 6, 2, 2), (2600, 8, 4, 1)), BARE_ROADS, 0),
}

# snowlook.rs SnowParams, in its order
PARAMS = np.array((
    300.0,                  # aspect_m: the line this much lower on a slope facing the pole (higher facing the sun)
    0.70, 1.19,             # steep_tan: snow slides off from 35 deg, none holds past 50 deg (surface.ROCK_SLOPE_DEG 35)
    150.0, 250.0,           # perm_band: permanent snow fades in from 150 m below the climatic snowline to 250 m above
    3.0, 20.0, 0.4,         # patch_m, patch_w: grass tips through a dusting, drifts and melt patches
    0.15, 1.4, 0.2,         # soft, gain, bias of the patch threshold
    0.20, 0.34, 0.92,       # canopy_v, canopy_keep: dark green crowns keep most of their colour (shadows do not):
                            # a dense conifer stand near black in winter Sentinel-2 (Breckenridge, 2025-03-01)
    0.97, 1.0, 0.12,        # white_v, white_sat: only blown-out white texels left as they are (snowy imagery takes
                            # the snow's colour and keeps its own shading: no yellow summer firn beside our white)
    0.80, 0.45, 1.04,       # shade: the snow's brightness follows the photo's own shading a little
    236.0, 240.0, 246.0,    # colour: fresh
    222.0, 225.0, 230.0,    # settled
    204.0, 207.0, 212.0,    # old
    186.0, 183.0, 178.0,    # dirty
    0.0, 0.6, 0.85, 1.0, 1.0, 1.0, 1.0,    # opacity by depth bin D0..D6
    4.0, 256.0,             # coarse_m, coarse_max: the cover's grid
    6.0, 1.0,               # perm_depth, perm_age
    0.70, 0.98,             # canopy_rel: a green texel this much darker than the ground round it is a crown
    -0.012, 0.012,          # canopy_green: green over red (G - R) from which a dark texel is vegetation (olive
                            # conifers in the USGS mosaic are barely green; dark soil, scree and rock are red)
    250.0,                  # canopy_r_m: the radius of "the ground round it"
    -0.06, 0.0,             # canopy_gb: green against blue: bluer is shade or water, not a crown
    0.7, 0.85,              # canopy_pct: the ground's reference at least 0.85 of the texture's 70th percentile value
    0.22, 0.38,             # water_v: a dark ...
    0.02, 0.06,             # water_slope: ... flat blue texel is open water: the photo's own (lake ice is W6's)
    0.08, 0.20, 0.65,       # canopy_sat, canopy_sat_floor: a grey (bare, the winter grade's) crown keeps 0.65 of it
                            # at a fine texel (at 10 m a bare stand is as dark as a conifer one)
    300.0,                  # treeline_band: m, crowns fade out about the climatic treeline
    0.55,                   # struct_keep: the darker part of a textured coarse texel (a town's streets, alleys, roofs'
                            # shaded sides) keeps 0.55 of its colour
    0.05, 0.11,             # struct_cv: the value's coefficient of variation in 5 x 5 texels: smooth (yards, parks,
                            # fields, ski runs: white) .. textured (streets, roofs, trees and shadows: kept)
    1.5, 4.0,               # struct_texel: m a texel over which the window rules fade in (block photos: none)
    0.3,                    # winter_dark: kept crowns and textured texels this much darker under full cover (low sun)
    0.75, 1.1,              # rock_rel: on steep ground, a texel darker than 0.75 of the ground round it is bare rock
    0.35, 0.55,             # lake_frac: water with this share of water within lake_r_m is still water (a lake)
    400.0,                  # lake_r_m
    2.0, 6.0,               # sea_h: m, water below is the sea (open)
    0.0001, 0.0004,         # flat: height steps per m between grid nodes of a hydro-flattened water surface (a lake
                            # is exactly flat in the DEMs; at 0.0008-0.0025 Furano's flat valley fields read as water)
    0.40, 0.55,             # flat_v: ... where the photo is no brighter than this
    0.05, 0.10,             # flat_cv: ... and smooth
    700.0, 1400.0, 0.85,    # montane: mid-latitude crowns evergreen (spruce, fir, pine) from 700 m to 1,400 m, at most 0.85
    138.0, 106.0, 76.0,     # bare: a leafless crown over snow at 10 m: warm brown (Sentinel-2's Spessart beech and
                            # oak under snow, 2021-02-13, Vermont's hardwoods 2022-02-06), its texture the photo's own
    0.9,                    # bare_k: its share of a deciduous crown's texel under full cover
    0.3,                    # ever_dark: an evergreen crown 0.3 darker under full cover (low winter sun)
    0.55,                   # open_dark: open water 0.55 darker under full cover (Sentinel-2's open Mississippi in
                            # February: near black between white banks)
), np.float64)


class Field:
    """A snow state over the world: tables by forcing cell at res degrees, or one table everywhere (uniform). ground: the
    ground of its cells, (ci, cj) -> (z m, latitudes, longitudes 1e-5 deg: int32 arrays of ~1 km pixels), () for a cell of
    the sea (lake_heights); a cell not in it is not known. loaded: the cells whose state is known, with a table or without
    (None: all of them); what lakes another cell has is not (UNKNOWN: snowlook.rs wide_ice)."""

    def __init__(self, res=0.25, cells=None, uniform=None, ground=None, loaded=None):
        self.res = float(res)
        self.cells = dict(cells or {})      # (ci, cj) -> Table
        self.uniform = uniform
        self.ground = ground
        self.loaded = loaded

    def known(self, ci, cj):
        return self.loaded is None or (ci % int(round(360.0 / self.res)), cj) in self.loaded

    def table(self, ci, cj):
        # (the columns go on past the date line)
        return self.uniform if self.uniform is not None else self.cells.get((ci % int(round(360.0 / self.res)), cj))

    def lake_heights(self, south, west, north, east):
        """(lowest, highest) height m at which a lake in a texture over the box can stand: its ground's (the pixels in and
        round the box) with LAKE_RELIEF_M to spare, or None (not known: any)."""
        if not self.ground:
            return None
        east = _past(west, east)
        pad = max(LAKE_PAD_DEG, RENDER_REACH * max(north - south, east - west))
        s, w, n, e = south - pad, west - pad, north + pad, east + pad
        box = tuple(int(round(v * 1e5)) for v in (s, w, n, e))
        at, wrap = [], int(round(360.0 / self.res))
        for cj in range(int(np.floor((90.0 - n) / self.res)), int(np.floor((90.0 - s) / self.res)) + 1):
            for ci in range(int(np.floor((w + 180.0) / self.res)), int(np.floor((e + 180.0) / self.res)) + 1):
                g = self.ground.get((ci % wrap, cj))
                if g is None:
                    return None
                turn = ci // wrap * 36000000        # (its pixels' longitudes are within -180..180)
                got = fast._ef.snowice_heights(*g, (box[0], box[1] - turn, box[2], box[3] - turn)) if g else None
                if got is not None:
                    at.append(got)
        return (min(a for a, _ in at) - LAKE_RELIEF_M, max(b for _, b in at) + LAKE_RELIEF_M) if at else None


# The local weather S1 tables (snowfield.py, BNE_LOCAL_WEATHER=snowfield): rows of S1_COLS (z m on the absolute 150 m
# grid, cover facing the pole 0..8, its depth bin, cover facing the equator, its depth bin, age 0..3, the share of the
# small and of the wide lakes there frozen 0..8: snowice.rs), at most S1_ROWS, only where the cell has ground;
# snowlook.rs reads them by the texel's aspect (S1_COLS of a spec's tables: an S1 field). Rows of the S1_SNOW_COLS alone
# (the snow pack's, which knows no lake ice yet) are open lakes; a table's own ice is 1 where the satellite maps have a
# lake in its cell (then its wide lakes' share holds past the cell's edge: snowlook.rs wide_ice). Such a cell has a table
# without snow too (lake_table), for a window that has snow in another cell; UNKNOWN in a window's raster is a cell not
# loaded, -1 one with neither
S1_SNOW_COLS = 6
S1_COLS = S1_SNOW_COLS + 2
S1_ROWS = 40
LOOK_NATIVE = 790               # snowlook.rs with S1 tables of 8 columns
UNKNOWN = -2


def _is_s1(t):
    return t is not None and bool(t.rows) and len(t.rows[0]) in (S1_SNOW_COLS, S1_COLS)


def _has_cover(t):
    if _is_s1(t):
        return any(int(r[1]) > 0 or int(r[3]) > 0 for r in t.rows)
    return t is not None and any(int(r[1]) > 0 for r in t.rows)


def lake_table(rows):
    """The table of a cell without snow whose lake the satellite maps know: S1 rows' heights and wide lakes' shares."""
    return Table(tuple((r[0], 0, 0, 0, 0, 0, 0, r[S1_COLS - 1]) for r in rows), NO_ROAD, 1)


_provider = None
_provider_climate = False       # the provider is a preset's (W1's BNE_WINTER=light / heavy / ice): climatic snow too


def set_provider(fn, climate=False):
    """W1's snow state: fn(south, west, north, east) -> Field (or None: no snow known there) for BNE_SNOW=real. The
    Field it gives for a box must not change while a spec made from it is in use (the server makes a spec once per
    texture); a change of state is a new spec, and the server re-renders what is shown (W1 / W5). climate: a preset's
    provider (permanent snow above the climatic snowline too, as BNE_SNOW's presets); the real state's is never."""
    global _provider, _provider_climate
    _provider, _provider_climate = fn, bool(climate) and fn is not None


def set_mode(mode):
    """Another snow mode live (the server's main process: the specs are made there and handed to the workers):
    True when it changed (the caller re-renders what is shown: earthd.Server.snow_changed). Winter must be on."""
    global MODE
    mode = str(mode or "").strip().lower()
    if not ON or mode == MODE or not (mode in PRESETS or mode in ("none", "real")):
        return False
    MODE = mode
    return True


def field_for(south, west, north, east):
    if not ON or MODE == "none":
        return None
    if MODE in PRESETS:
        return Field(1.0, uniform=PRESETS[MODE])
    if MODE == "real" and _provider is not None:
        return _provider(south, west, north, east)
    return None


# field: (res, ci0, cj0, idx int32 (nj, ni), tables, counts) or None; leaf, wsh: the winter packs' grids round the box
# (pack_grid: (values uint8, north, west, res, scale, nodata)) or None; credits: the data credits' ids of what it used
Spec = namedtuple("Spec", "sig field perm leaf wsh credits trees short head dry west woods lakes ground",
                  defaults=(None, None, frozenset(), None, False, b"", False, None, False, (True, True), None))
# (short: a pack read failed for it (_pack_grids), or the heights it needs were not there yet (with_ground); not in sig: its render records a fault in look(), not kept, rule K,
# and whoever shows it marks it and draws it again once the read is whole (earthd.Server.snow_short_probe);
# head: what sig hashes before the field, _sig; dry: without a water mask its lake ice is never read, snow_lakes_in;
# west: its box's west longitude, which the field's and the packs' windows start from (look: nodes past the date line);
# woods: it can have a lake of the pack's, without a water mask, and a snow table, so look() reads the ground its woods are
# told by; it follows from the packs and the field, in sig, and so is the elevation's identity then (spec_for_square);
# ground: those heights (lake_ground's), put in where the texture is made (with_ground);
# lakes: (small, wide): which of the field's lake ice it reads, _ice_read's; told from the packs, so not in sig: drawn)

# What a texture was drawn from, as whoever shows it keeps it with that texture (earthd.TileInfo.snow_drawn) and gives it
# back to look_changes: its spec's lakes, and whether a pack read failed for it (Spec.short)
Drawn = namedtuple("Drawn", "small wide short")

# The winter packs (winterpacks.py, the data repo's leaftype / watershare: ESA CCI's evergreen share, JRC's water share),
# set by the server's main process (set_packs); without them the climate's evergreen share and the photo's water.
_packs = None
PACK_SIDE_MAX = 272         # cells a side of a leaf pack window a spec carries (a far global tile's box: strided)
# ... of a water share pack's, north to south, as _water_level aims at (what lies past the box too; a frame's square turned
# across the parallels has 391 rows, a global tile of zoom 4 has 510), and east to west: more than any texture there is asks
# for, so none is without the lakes its neighbour has (a frame's square of 262 km just south of 82 north: 1968; the most
# cells, one of 65 km at 79 north: 390 x 1508. test_no_texture_is_without_its_window)
WATER_SIDE_MAX = 384
WATER_WIDE_MAX = 2560
WATER_LEVEL_MAX = 16        # the pack's cells a side of one of a window's, at most (a power of two that divides a parallel)
WATER_NORTH = 80            # deg: the pack has nothing past it (JRC's map ends there), as past the equator
WATER_PART = 2000           # the pack's columns read at once: a multiple of that
WATER_CELL_M = 445.28       # a cell of the pack, north to south
EQUATOR_M = 40075016.686    # a global tile of zoom z is this / 2^z a side at the equator (dem.zoom_for's too)


def set_packs(p):
    """The server's winterpacks.Packs (None: none)."""
    global _packs
    _packs = p


def _past(west, east):
    """A box's east longitude counted on from its west one: past 180 where the box crosses the date line (box_of)."""
    return east if east >= west else east + 360.0


def _pack_window(values, north, west, res, south, west_, north_, east, pad, world=False):
    """The cells of a (rows, cols) grid (row 0 at north, column 0 at west) round the box (east counted on from west,
    _past), strided to PACK_SIDE_MAX: (values, its north, west, res). world: the grid goes round the whole earth, its
    columns on past the date line."""
    rows, cols = values.shape
    j0 = max(int(np.floor((north - north_) / res)) - pad, 0)
    j1 = min(int(np.floor((north - south) / res)) + pad, rows - 1)
    i0 = int(np.floor((west_ - west) / res)) - pad
    i1 = int(np.floor((east - west) / res)) + pad
    if world:
        i1 = min(i1, i0 + cols - 1)
    else:
        i0, i1 = max(i0, 0), min(i1, cols - 1)
    if j1 < j0 or i1 < i0:
        return None
    k = max(1, int(np.ceil(max(j1 - j0 + 1, i1 - i0 + 1) / PACK_SIDE_MAX)))
    if i0 < 0 or i1 >= cols:
        v = np.ascontiguousarray(values[j0:j1 + 1:k][:, np.arange(i0, i1 + 1, k) % cols])
    else:
        v = np.ascontiguousarray(values[j0:j1 + 1:k, i0:i1 + 1:k])
    # (strided: each kept cell stands for k x k; its centre where the sampler expects it)
    return v, north - j0 * res + 0.5 * res * (k - 1), west + i0 * res - 0.5 * res * (k - 1), res * k


def _water_level(level_m):
    """How many of the water share pack's cells a side one of its window's stands for, in every texture of a level (level_m:
    the side of its square; a global tile's: its zoom's at the equator): the least power of two whose window is at most
    WATER_SIDE_MAX north to south, or the greatest there is, WATER_LEVEL_MAX."""
    k = 1
    while k < WATER_LEVEL_MAX and level_m * (1.0 + 2.0 * RENDER_REACH) / WATER_CELL_M / k + 2 * WATER_PAD > WATER_SIDE_MAX:
        k *= 2
    return k


def _water_blocks(v, k, nodata, scale):
    """The means of k x k cells of the pack each (rounded; no data as the sea it is, all water), no data where half of them
    or more have none."""
    if k == 1:
        return np.ascontiguousarray(v)
    nj, ni = v.shape[0] // k, v.shape[1] // k
    add = lambda a: a.reshape(nj, k, ni, k).sum(axis=1, dtype=np.uint32).sum(axis=2)
    none = v == nodata
    if not none.any():
        return ((2 * add(v) + k * k) // (2 * k * k)).astype(np.uint8)
    mean = (2 * add(np.where(none, np.uint8(scale), v)) + k * k) // (2 * k * k)
    return np.where(2 * add(none) >= k * k, nodata, mean).astype(np.uint8)


def _water_cells(south, west, north, east, k):
    """(first row, last row, first column, last column) of the blocks of k x k of the pack's cells a texture over the box (east
    counted on from west) has for its window: those it reads and WATER_PAD more, its rows cut to the pack's. None where it
    takes nothing from the pack, past its ends."""
    import winterpacks
    per = winterpacks.WATER_PER_DEG / k
    first, rows = int((90 - WATER_NORTH) * per), int(90 * per)      # (whole blocks)
    reads = lambda a, b: (a - RENDER_REACH * (b - a), b + RENDER_REACH * (b - a))
    span = lambda a, b: (int(np.floor(a)) - WATER_PAD, int(np.floor(b)) + WATER_PAD)
    top, bottom = reads((90.0 - north) * per, (90.0 - south) * per)
    # (a point up to half a cell past an end takes something from it, snowlook.rs blend; what is only padding draws nothing)
    if bottom < first - 0.5 or top > rows + 0.5:
        return None
    j0, j1 = span(top, bottom)
    return (max(j0, first), min(j1, rows - 1), *span(*reads((west + 180.0) * per, (east + 180.0) * per)))


def _water_window(south, west, north, east, level_m):
    """The water share pack's window of a texture over the box (all a render reads of it: past the window the photo's own
    water counts, and a lake's edge there is a seam): ((values, north, west, res, scale, nodata), west and what lies east of
    it counted on past the date line, where the pack is read from both sides; whether a part of it could not be read, no data
    there). A cell of a wide texture (level_m: its level's, _water_level) stands for k x k of the pack's, blocks from the
    world's first cell on: every texture of a level reads the same ones. (None, False) without the pack, and for a
    texture that takes nothing from it, past its ends (WATER_NORTH, the equator); nothing is read then."""
    import winterpacks
    east = _past(west, east)
    k = _water_level(level_m)
    cells = _water_cells(south, west, north, east, k)
    if cells is None:
        return None, False
    j0, j1, i0, i1 = cells
    per = winterpacks.WATER_PER_DEG / k
    cols = int(360 * per)
    if i1 - i0 + 1 > min(WATER_WIDE_MAX, cols):
        return None, False
    # (read a part at a time, each made blocks at once: a wide box never all in memory. A box's ends are the middles of its
    # first and last cells, both by one expression: of a single column they are one number, and never the west past the east)
    lat = lambda row: 90.0 - (row + 0.5) / winterpacks.WATER_PER_DEG
    lon = lambda col: (col + 0.5) / winterpacks.WATER_PER_DEG - 180.0
    parts, short, i = [], False, i0
    while i <= i1:
        turn = i // cols * cols
        last = min(i1, i + WATER_PART // k - 1, turn + cols - 1)
        g = _packs.water_grid(lat((j1 + 1) * k - 1), lon((i - turn) * k), lat(j0 * k), lon((last - turn + 1) * k - 1))
        if g is None:
            return None, False
        short |= bool(getattr(g, "short", False))
        parts.append(_water_blocks(g.values, k, g.nodata, g.scale))
        i = last + 1
    values = parts[0] if len(parts) == 1 else np.concatenate(parts, axis=1)
    return (values, 90.0 - j0 / per, i0 / per - 180.0, 1.0 / per, float(g.scale), int(g.nodata)), short


def _pack_grids(south, west, north, east, level_m):
    """(leaf, wsh, credits, versions, trees, short) of the winter packs round the box (each grid None when not had;
    short: a pack read failed; level_m: _water_window's)."""
    if _packs is None:
        return None, None, frozenset(), None, None, False
    leaf = wsh = trees = None
    short = False
    credits = set()
    try:
        g = _packs.leaf_grid()
        if g is not None:
            far = _past(west, east)
            w = _pack_window(g.evergreen, g.north, g.west, g.res, south, west, north, far, 2, world=True)
            if w is not None:
                leaf = (w[0], w[1], w[2], w[3], float(g.scale), -1)
                credits.add("land:esa-cci-lc")
            t = _pack_window(g.trees, g.north, g.west, g.res, south, west, north, far, 2, world=True)
            if t is not None:
                trees = (t[0], t[1], t[2], t[3], float(g.scale), -1)
    except Exception as e:
        import logging
        logging.getLogger("earthd.snowcover").debug("leaf type pack: %s: %s", type(e).__name__, e)
        short = True
    try:
        wsh, short_water = _water_window(south, west, north, east, level_m)
        short = short or short_water        # (no data where a shard could not be read: a lake there is drawn as the sea)
        if wsh is not None:
            credits.add("land:jrc-gsw")
    except Exception as e:
        import logging
        logging.getLogger("earthd.snowcover").debug("water share pack: %s: %s", type(e).__name__, e)
        short = True
    return leaf, wsh, frozenset(credits), _packs.versions(), trees, short


def credit_ids(spec):
    """The data credits' ids of what a texture's snow read (the winter packs), for its tile's sources."""
    return frozenset() if spec is None else frozenset(getattr(spec, "credits", ()) or ())


def _window(f, south, west, north, east):
    """(res, ci0, cj0, idx, tables (n, 8, 4) int32, counts (n, 17) int32: rows, road shares (15), ice) of the field's cells
    round the box, or None
    when none of them has any cover."""
    if f is None:
        return None
    east = _past(west, east)
    res = f.res
    if f.uniform is not None:
        if not _has_cover(f.uniform):
            return None
        ci0 = int(np.floor((0.5 * (west + east) + 180.0) / res))
        cj0 = int(np.floor((90.0 - 0.5 * (south + north)) / res))
        tabs, idx = [f.uniform], np.zeros((1, 1), np.int32)
    else:
        ci0 = int(np.floor((west + 180.0) / res)) - FIELD_PAD_CELLS
        ci1 = min(int(np.floor((east + 180.0) / res)) + FIELD_PAD_CELLS, ci0 + int(round(360.0 / res)) - 1)
        cj0 = int(np.floor((90.0 - north) / res)) - FIELD_PAD_CELLS
        cj1 = int(np.floor((90.0 - south) / res)) + FIELD_PAD_CELLS
        idx = np.full((cj1 - cj0 + 1, ci1 - ci0 + 1), -1, np.int32)
        tabs, seen, snow = [], {}, False
        for cj in range(cj0, cj1 + 1):
            for ci in range(ci0, ci1 + 1):
                t = f.table(ci, cj)
                if _has_cover(t):
                    snow = True
                elif not (_is_s1(t) and t.ice):     # (a lake's cell without snow: its lake ice alone)
                    if not f.known(ci, cj):
                        idx[cj - cj0, ci - ci0] = UNKNOWN
                    continue
                k = (tuple(map(tuple, t.rows)), tuple(t.road), int(t.ice))
                if k not in seen:
                    seen[k] = len(tabs)
                    tabs.append(t)
                idx[cj - cj0, ci - ci0] = seen[k]
        if not snow:
            return None
    if any(_is_s1(t) for t in tabs):
        return _window_s1(res, ci0, cj0, idx, tabs)
    tables = np.zeros((len(tabs), 8, 4), np.int32)
    counts = np.zeros((len(tabs), 17), np.int32)
    for n, t in enumerate(tabs):
        rows = sorted((int(z), int(c), int(d), int(a)) for z, c, d, a in t.rows)[:8]
        if not rows:
            raise ValueError("snow table without rows")
        for r, row in enumerate(rows):
            if not (0 <= row[1] <= 8 and 0 <= row[2] <= 6 and 0 <= row[3] <= 3):
                raise ValueError(f"snow table row out of range: {row}")
            tables[n, r] = row
        counts[n, 0] = len(rows)
        counts[n, 1:16] = road_slots(t.road)
        counts[n, 16] = min(max(int(t.ice), 0), 8)
    return (res, ci0, cj0, idx, tables, counts)


def _window_s1(res, ci0, cj0, idx, tabs):
    """_window's arrays of S1 tables: tables (n, rows, S1_COLS) int32 (rows: the longest table's), counts as _window's,
    their ice 1 or 0 (the maps have a lake in the cell; the shares are in the rows). A field mixes no table kinds (a W2 table among S1 ones is an error)."""
    if not all(_is_s1(t) for t in tabs):
        raise ValueError("snow field: S1 and W2 tables mixed")
    nr = max(len(t.rows) for t in tabs)
    if nr > S1_ROWS:
        raise ValueError(f"snow table (S1) with {nr} rows, at most {S1_ROWS}")
    tables = np.zeros((len(tabs), nr, S1_COLS), np.int32)
    counts = np.zeros((len(tabs), 17), np.int32)
    for n, t in enumerate(tabs):
        rows = sorted(tuple(int(v) for v in r) + ((0, 0) if len(r) == S1_SNOW_COLS else ()) for r in t.rows)
        for r, row in enumerate(rows):
            if len(row) != S1_COLS or not (
                    0 <= row[1] <= 8 and 0 <= row[2] <= 6 and 0 <= row[3] <= 8 and 0 <= row[4] <= 6
                    and 0 <= row[5] <= 3 and 0 <= row[6] <= 8 and 0 <= row[7] <= 8) \
                    or (r and row[0] <= rows[r - 1][0]):
                raise ValueError(f"snow table (S1) row out of range or out of order: {row}")
            tables[n, r] = row
        counts[n, 0] = len(rows)
        counts[n, 1:16] = road_slots(t.road)
        counts[n, 16] = int(bool(t.ice))
    return (res, ci0, cj0, idx, tables, counts)


def road_slots(road):
    """A table's road shares as the 15 (zone, class) slots: 15 values as given, 5 (the lanes') for every zone."""
    return fast.snow_tables().snow_road_slots(road)


def deep_possible():
    """Can a block get deep snow (its .ter then lists the snow layer: surface.write_ter / snow_layers)? While winter is
    on, whatever the mode: a preset's depth or W1's state may reach D3 any time (set_mode, the state's hours), and the
    block processes that write the .ter do not follow a live mode change."""
    return ON


def climate_snow():
    """Is permanent snow above the climatic snowline (snow_ela, polar / alpine Koppen classes) drawn? Only with a preset
    (BNE_SNOW's, or W1's preset provider): the real state draws snow only where its forcing put it (the user,
    2026-11-27: "snow should only be shown when its actually snowed"; a Koppen class is the climate, not the day)."""
    return ON and (MODE in PRESETS or (MODE == "real" and _provider is not None and _provider_climate))


def perm_possible(south, west, north, east):
    """Can permanent snow lie in the box (a polar / alpine Koppen class within a pixel of it)?"""
    import climate
    fast.require(625, "snow_perm_possible")
    return bool(fast._ef.snow_perm_possible(climate._load(), climate.RES, float(south), float(west), float(north),
                                            float(_past(west, east))))


def _without_roads(win):
    """A field window (_window) as a texture that draws no roads reads it: every road share a far cell's NO_ROAD, the
    tables that differed in their shares alone one, whichever cells have them (in the raster's order: the same snow, the
    same bytes; a window without road shares is itself)."""
    counts = win[5].copy()
    counts[:, 1:16] = road_slots(NO_ROAD)
    return _merged(*win[:4], win[4], counts)


def _ice_read(win, small, wide, heights=None):
    """A field window with an S1 field's lake ice as one texture reads it (snowlook.rs ice_as_read: small: it can have a
    lake; wide: a wide one; heights: where its lakes can stand, Field.lake_heights), its tables merged as
    _without_roads', a cell without snow in it only where it shows. A W2 field is itself."""
    if win is None or win[4].shape[2] != S1_COLS or not (
            win[4][:, :, S1_SNOW_COLS:].any() or win[5][:, 16].any() or (win[3] == UNKNOWN).any()):
        return win
    fast.require(LOOK_NATIVE, "snow_ice_as_read")
    idx, tables, counts = fast._ef.snow_ice_as_read(*(np.ascontiguousarray(a, np.int32) for a in win[3:]), bool(small),
                                                    bool(wide), heights)
    return _merged(*win[:3], idx, tables, counts)


def _merged(res, ci0, cj0, idx, tables, counts):
    """A field window with its equal tables one (in the raster's order) and those of no cell of it gone."""
    first, keep, at = {}, [], {}
    cells = idx.ravel().tolist()        # (few: plain Python is faster than numpy here)
    used = set(cells)
    for n, (c, t) in enumerate(zip(counts, tables)):
        if n not in used:
            continue
        k = (c.tobytes(), t.tobytes())
        if k not in first:
            first[k] = len(keep)
            keep.append(n)
        at[n] = first[k]
    counts = counts[keep]
    # (idx below 0: no table there; the longest table's rows, _window_s1)
    rows = max(counts[:, 0].tolist()) if tables.shape[2] == S1_COLS else tables.shape[1]
    idx = np.array([at.get(q, q) for q in cells], np.int32).reshape(idx.shape)
    return (res, ci0, cj0, idx, tables[keep][:, :rows], counts)


def _sig(head, win):
    """A spec's signature: head and its field window (_window), or None."""
    h = hashlib.sha1(head)
    if win is not None:
        res, ci0, cj0, idx, tables, counts = win
        # (an S1 field's tables carry their own shape: the kind is in the key, never one table read as the other)
        h.update(repr((res, ci0, cj0, idx.shape) + (("s1", tables.shape) if tables.shape[2] == S1_COLS else ()))
                 .encode())
        h.update(idx.tobytes())
        h.update(tables.tobytes())
        h.update(counts.tobytes())
    return "snow", h.hexdigest()[:20]


def without_roads(spec):
    """A spec (spec_for_box's, or None) for a texture of the same box that draws no roads: spec_for_box's with roads
    False."""
    if spec is None or spec.field is None:
        return spec
    win = _without_roads(spec.field)
    return spec._replace(sig=_sig(spec.head, win), field=win)


def without_ice(spec):
    """A spec (spec_for_box's, or None) for a texture of the same box whose render has no water mask: spec_for_box's with
    water False."""
    if spec is None or not spec.dry:
        return spec
    spec = spec._replace(lakes=(False, False))      # (also where there is no ice to take out: tomorrow's is not read either)
    win = _ice_read(spec.field, False, False)
    return spec if win is spec.field else spec._replace(sig=_sig(spec.head, win), field=win)


def drawn(spec, kept=False):
    """What a texture made with spec (None: without snow) was drawn from (Drawn), or None: not known, all ice counts.
    kept: taken from the revisit cache, where only what was read whole is kept: never short."""
    return None if spec is None else Drawn(*spec.lakes, bool(spec.short) and not kept)


# A render reads at most this share of its square past it (the gutter, 3 % a side, and snowlook.rs's coarse grid, a step
# of at most a sixteenth of the texture past its last texel)
RENDER_REACH = 0.12
# Cells of the water share pack's window past that a texel's lake is told from, snowlook.rs REACH: the next cell of the blend,
# the shore's, a whole lake's box of 64 and the cell that ends it. So every texture that looks at a lake sees the same one
WATER_PAD = 1 + 1 + 64
# Field.lake_heights: a lake is no more than this far below or above the mean ground of a map pixel (~1 km) in or near
# its texture (a tarn under its peaks, a fjord lake under its walls); a lake farther off takes the nearest row's ice
LAKE_RELIEF_M = 300
LAKE_PAD_DEG = 0.02


def spec_for_box(south, west, north, east, roads=True, water=True, level_m=None):
    """The snow a texture over the box (deg) is made with, or None (no snow can lie there: no key part). roads: whether
    its render gives the snow a road mask (masks: its texels fine enough, surface.far_snow_roads); without one nothing
    reads the road shares, and neither its key nor its field has them. water: whether it may give it a water mask
    (surface.far_photo_roads); without one, and with no lake in the water share pack there (snow_lakes_in), nothing
    reads the lakes' ice, and neither has it; nor the wide lakes' where the pack has none, nor the ice at heights where
    the box has no ground (_ice_read). level_m: the side of its level's squares (_water_level; None: the box's own)."""
    if not ON or MODE == "none":
        return None
    box = (south, west, north, east)
    if level_m is None:
        level_m = (north - south) * 111320.0
    field = field_for(*box)
    win = _window(field, *box)
    perm = climate_snow() and perm_possible(south, west, north, east)
    if win is None and not perm:
        return None
    leaf, wsh, credits, versions, trees, short = _pack_grids(south, west, north, east, level_m)
    # (the packs' versions, and whether each was had for this box: what the texture is made with)
    head = repr(("snow", LOOK_VERSION, PARAMS.tobytes(), GEO_N, perm, versions, leaf is not None,
                 wsh is not None)).encode()
    fast.require(LOOK_NATIVE, "snow_lakes_in")
    small, wide, narrow, broad = fast._ef.snow_lakes_in(wsh, (south, west, north, _past(west, east)), RENDER_REACH)
    if short:       # (what could not be read says nothing of the lakes there, and water beside it can count as wide by it: any
        # lake, for this texture, which is not kept; its owner marks it and draws it again once the part is had: Spec.short)
        small = wide = True
    if win is not None:
        win = _ice_read(win, True, wide, field.lake_heights(*box))
    # (a lake of the pack's in it, frozen or open: what stands out of it is land. Without a snow table, permanent snow
    # alone, the photo keeps the look it had: snowlook.rs asks the field too)
    woods = win is not None and (narrow or broad)
    spec = Spec(_sig(head, win), win, perm, leaf, wsh, credits, trees, short, head, not small, west, woods, (True, wide))
    if not roads:
        spec = without_roads(spec)
    return spec if water else without_ice(spec)


def _look_of(field, box, roads, small=True, wide=True):
    """What of a Field a texture over box reads for its snow look: its window (_window), without its road shares
    (roads False: texels too coarse for the roads' plow classes, no road mask), the ice of its lakes (small, wide:
    Spec.lakes) within reach of its ground (_ice_read). None: no cover there."""
    win = _window(field, *box)
    if win is None:
        return None
    # (without: else a share moving in one cell of the snow field changed every coarse texture round it)
    win = _ice_read(win if roads else _without_roads(win), small, wide, field.lake_heights(*box))
    res, ci0, cj0, idx, tables, counts = win
    return (res, ci0, cj0, idx.shape, idx.tobytes(), tables.shape, tables.tobytes(), counts.tobytes())


def look_changes(old, new, box, roads, lakes=None):
    """Can a texture over box (south, west, north, east deg) look different under Field new than under Field old
    (either None: no snow known)? Its spec's other parts (the permanent snow, the winter packs) are the same under both:
    only the tables round it count, the road shares only with roads (its texels fine enough for them). No cover before
    and after: no change (the server's snow_changed re-renders only where this is True).
    lakes: (small, wide), the ice that texture reads: its own record's (Drawn), never another's over the same box; None:
    not known, all the ice in the tables counts.
    INVARIANT: a shown texture is listed to be drawn again whenever the spec made for it now differs from the one it was
    drawn from. What it was drawn from is stored with it and goes where it goes (earthd.TileInfo.snow_drawn; of a block
    the photo the mod was last sent, earthd.Server.photo_shown): nothing is remembered here about a box, which was the last answer for the box and not what each
    texture shown over it was drawn from (a part of a pack not had for one, had for its sibling: three faults in a row,
    tq728). A texture drawn from a short read (Spec.short) reads any lake's ice, and its owner lists it once the part is had
    (earthd.Server.snow_short_probe). So a change of the ice alone, once a day at midnight UTC or with a day's new map,
    draws only textures that read it."""
    lakes = (True, True) if lakes is None else lakes
    return _look_of(old, box, roads, *lakes) != _look_of(new, box, roads, *lakes)


def uniform_changes(old, new):
    """(with roads, without) look_changes for two fields with one table everywhere (or None): the same for every
    texture. None when either has tables by cell, or a table of the S1 kind, whose lake ice only some textures read
    (_ice_read; snow.Service and the presets make none): then per texture."""
    if any(f is not None and (f.uniform is None or _is_s1(f.uniform)) for f in (old, new)):
        return None
    box = (0.0, 0.0, 0.0, 0.0)          # (a uniform window's cell is the box's: the same one under both)
    return look_changes(old, new, box, True), look_changes(old, new, box, False)


def key_parts(spec):
    """A spec's part of a revisit key: () for no snow (the key stays what it was), else (its signature,)."""
    return () if spec is None else (tuple(spec.sig),)


def box_of(frame, x0, y0, size):
    """(south, west, north, east) of the square [x0, x0 + size]^2 of frame (its corners and edge midpoints): its westmost
    and eastmost longitude, west > east where it crosses the date line (as mapcells.cells_for_bbox takes it)."""
    s = np.array((0.0, 0.5, 1.0))
    e, n = np.meshgrid(x0 + s * size, y0 + s * size)
    lat, lon, _ = frame.enu_to_geodetic(e.ravel(), n.ravel(), 0.0)
    lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
    west, east = float(lon.min()), float(lon.max())
    if east - west > 180.0:     # (longitudes on both sides of it; a square round a pole: a box round the parallel)
        west, east = float(lon[lon > 0.0].min()), float(lon[lon <= 0.0].max())
    return float(lat.min()), west, float(lat.max()), east


def spec_for_square(frame, x0, y0, size, roads=True, water=True, level_m=None):
    """spec_for_box of a frame's square (None at once while winter is off: no geodesy); level_m None: its size."""
    if not ON or MODE == "none":
        return None
    spec = spec_for_box(*box_of(frame, x0, y0, size), roads=roads, water=water, level_m=size if level_m is None else level_m)
    if spec is None or not spec.woods:
        return spec
    if wood_step(size) is None:         # (too wide: lake_ground reads nothing, and its key does not name the DEM)
        return spec._replace(woods=False)
    import mapdata
    head = spec.head + repr(("dem", mapdata.dem_identity())).encode()
    return spec._replace(sig=_sig(head, spec.field), head=head)


# The ground a lake's woods are told by (snowlook.rs Ground: what rises out of the lake and is green in the photo is
# no ice): heights at most this far apart (m), but no more than WOOD_NODES a side, so a wide texture's are farther (from
# WOOD_STEP_MAX on: none). Its nodes are those of the tile's own square, its side halved and halved again, whatever gutter
# the texture has: a tile and its neighbours read the same points, and see the same shore. Those of the four tiles a zoom
# finer can be others (they may be closer together) and of another DEM zoom. Read apart from the texture's own height grid,
# whose nodes are 4 to 350 m apart by its level and end at its edge
WOOD_STEP_M = 60.0
WOOD_STEP_MAX = 100.0
WOOD_NODES = 256
WOOD_LOW_M = 235.0          # snowlook.rs WOOD_LOW_M: how far round a texel the lowest ground is looked for
WOOD_ZOOM_MAX = 14


def sampler(state):
    """The heights look() and its callers take: the DEM's sampler of a Server or a worker's state (None: it has no DEM), of
    what is there at once: a miss is NaN. A texture never waits for the ground round a lake (with_ground)."""
    f = getattr(getattr(state, "dem", None), "sample", None)
    return None if f is None else functools.partial(f, cached_only=True)


# Grounds with_ground fetched for a texture to be drawn again, until it is: its tiles may have left the DEM's memory by then
# (a zoom the map has only as a coarser one's is on no disk), and it would be listed and drawn short for ever
_held = collections.OrderedDict()
_held_lock = threading.Lock()
HELD_GROUNDS = 64


def with_ground(spec, frame, foot, photo, dem, fetch=False):
    """spec with the ground its lakes' woods are told by (Spec.ground), for a texture over the square photo (x0, y0, size) of
    its tile's square foot: from the heights there at once. Where they are not, spec as a short one (Spec.short): drawn by
    the photo's rule now, not kept, and drawn again once they are there (earthd.Server.snow_short_probe, which asks with
    fetch: waits for them, and holds them for that render). Made in the server, whose record of the texture (drawn) then
    says what it was drawn from, wherever it is drawn. A spec that needs none: itself."""
    if spec is None or not spec.woods or spec.ground is not None or getattr(dem, "sample", None) is None:
        return spec
    import revisit
    key = (frame.lat0, frame.lon0, *foot, *photo, spec.head)
    heights = dem.sample if fetch else functools.partial(dem.sample, cached_only=True)
    ground = None
    try:
        with revisit.scope() as b:
            ground = lake_ground(frame, photo, foot, heights)
        if ground is None:
            return spec._replace(woods=False)
        if b.n or not np.isfinite(ground[0]).all():     # (a stand-in for a failed download is not the ground either)
            ground = None
    except Exception as e:
        logging.getLogger("earthd.snowcover").debug("the ground round a lake: %s: %s", type(e).__name__, e)
    with _held_lock:
        if ground is None:
            ground = _held.get(key)
        elif fetch:
            _held[key] = ground
            while len(_held) > HELD_GROUNDS:
                _held.popitem(last=False)
        else:
            _held.pop(key, None)
    return spec._replace(short=True) if ground is None else spec._replace(ground=ground)


def ground_pad(gutter, step):
    """How many heights `step` m apart a texture's ground needs past its tile's square: its gutter's (m), those its outermost
    texel looks for the lowest ground in, and one more, for the blend of two."""
    return int(np.ceil((gutter + WOOD_LOW_M) / step)) + 1


def wood_step(side):
    """How far apart (m) the heights of lake_ground are on a tile's square of that side, or None (too wide: none)."""
    n = 1
    while side / n > WOOD_STEP_M and n < WOOD_NODES:
        n *= 2
    return None if side / n >= WOOD_STEP_MAX else side / n


def lake_ground(frame, square, foot, heights):
    """(heights m [j north, i east], x0, y0, spacing) of the ground a texture over square (x0, y0, size) of frame looks at, on
    the nodes of its tile's own square foot (x0, y0, size: the one its height grid is over), or None (a tile too wide).
    heights: the DEM's sampler (lat, lon, zoom) -> m."""
    fx, fy, side = foot
    step = wood_step(side)
    if step is None:
        return None
    n = round(side / step)
    import dem
    import heightmap
    x0, y0, size = square
    pad = ground_pad(max(fx - x0, fy - y0, x0 + size - fx - side, y0 + size - fy - side, 0.0), step)
    k = (np.arange(n + 2 * pad + 1) - pad) * step
    # (the DEM zoom with pixels no farther apart than these heights, or than a 128th of the side for a small tile: the
    # 64-cell layout's mesh reads that one or a coarser; one for all of the frame. A global tile's side is that many pixels of
    # some zoom to the last digits: a quarter past it, or two neighbours read two zooms)
    zoom = dem.zoom_for(frame.lat0, 1.25 * min(step, side / 128), WOOD_ZOOM_MAX)
    h, _ = heightmap.surface(frame, lambda la, lo: heights(la, lo, zoom), fx + k, fy + k)
    return np.ascontiguousarray(h, np.float64), float(fx - pad * step), float(fy - pad * step), float(step)


def look(spec, frame, x0, y0, size, U, ux0, uy0, usp, road=None, water=None, heights=None):
    """The earthfast.SnowLook of a texture over [x0, x0 + size]^2 of frame with height grid U (frame z, [j north from
    uy0, i east from ux0], spacing usp: its tile's own square, without a gutter, or a terrain block's photo and some metres
    round it, rockface.block_axes), or None (no spec / no heights). road: its
    plow classes per texel (road_classes), or None. heights: the DEM's sampler for lake_ground, read only where the texture
    can have a lake to draw (Spec.woods), no map mask and no heights of its own (Spec.ground: with_ground). None, or a
    height that is not there (NaN): its woods are drawn as part of the lake."""
    if spec is None:
        return None
    if getattr(spec, "short", False):   # (made without a pack it should have had: not kept, rule K)
        import revisit
        revisit.fault(here=True)
    if U is None:
        return None
    U = np.ascontiguousarray(np.asarray(U, np.float64))
    if U.ndim != 2 or min(U.shape) < 2:
        return None
    fast.require(LOOK_NATIVE, "SnowLook")
    t = np.linspace(0.0, 1.0, GEO_N)
    e, n = np.meshgrid(x0 + t * size, y0 + size - t * size)       # row 0 north
    lat, lon, h = frame.enu_to_geodetic(e.ravel(), n.ravel(), 0.0)
    lat = np.asarray(lat, np.float64)
    lon = np.asarray(lon, np.float64)
    # the geodetic height of a point at frame up 0 there: the frame's curvature drop (a far tile's z is lower by it)
    zoff = np.asarray(h, np.float64)
    if spec.perm:
        import climate
        ela = np.asarray(fast._ef.snow_ela(lat, lon, climate._load(), climate.RES), np.float64)
    else:
        ela = np.full(lat.shape, 1.0e9)
    import climate
    # the evergreen share of the crowns by climate (snow_evergreen: Koppen; the mountains' conifers by height in the
    # kernel): a deciduous crown under snow is a light bare crown, an evergreen one near black. A climate fallback until a
    # leaf-type map is packed (MODIS MCD12C1 0.05 deg evergreen / deciduous shares, or ESA CCI land cover 300 m)
    ever = np.asarray(fast._ef.snow_evergreen(lat, lon, climate._load(), climate.RES), np.float64)
    shp = (GEO_N, GEO_N)
    west = getattr(spec, "west", None)
    if west is not None:        # (on from the windows' west across the date line, also where the gutter alone crosses)
        lon = np.where(lon - west > 180.0, lon - 360.0, np.where(lon - west < -180.0, lon + 360.0, lon))
    geo = tuple(np.ascontiguousarray(a.reshape(shp)) for a in (lat, lon, zoff, ela, ever))
    field = None
    if spec.field is not None:
        res, ci0, cj0, idx, tables, counts = spec.field
        field = (float(res), int(ci0), int(cj0), np.ascontiguousarray(idx, np.int32),
                 np.ascontiguousarray(tables, np.int32), np.ascontiguousarray(counts, np.int32))

    ground = None
    if water is None and getattr(spec, "woods", False) and getattr(spec, "ground", None) is not None:
        ground = spec.ground
    elif heights is not None and water is None and getattr(spec, "woods", False):
        try:
            # (the tile's own square: the grid's, or the photo's where the grid goes past it. A block's photo moves by whole
            # steps of its own square's nodes, and by none of its grid's, 8 m wider: the woods of a lake would move with it)
            side = usp * (U.shape[1] - 1)
            foot = (ux0, uy0, side) if side <= size else (x0, y0, size)
            ground = lake_ground(frame, (x0, y0, size), foot, heights)
            if ground is not None and not np.isfinite(ground[0]).all():
                ground = None
                raise LookupError("heights not there yet")
        except Exception as e:      # (the woods white with the lake, this once: not kept, rule K)
            import logging
            import revisit
            logging.getLogger("earthd.snowcover").debug("the ground round a lake: %s: %s", type(e).__name__, e)
            revisit.fault(here=True)
    return fast._ef.SnowLook((float(x0), float(y0), float(size)), (frame.lat0, frame.lon0), U,
                             (float(ux0), float(uy0), float(usp)), geo, field, PARAMS,
                             None if road is None else np.ascontiguousarray(road, np.uint8),
                             None if water is None else np.ascontiguousarray(water, np.uint8),
                             getattr(spec, "leaf", None), getattr(spec, "wsh", None), getattr(spec, "trees", None),
                             ground)


# Overture water (the map data's "water" layer): moving water stays open (a river, a canal, a stream: their current),
# still water freezes by the tables' ice share, the sea stays open. snowlook.rs WATER_* values.
WATER_MOVING, WATER_STILL, WATER_SEA = 1, 2, 3
MOVING_WATER = {"river", "stream", "canal", "drain", "ditch", "rapids", "waterfall", "riverbank", "tidal_channel"}
SEA_WATER = {"ocean", "sea", "bay", "strait", "sound", "fjord"}
NOT_WATER = {"swimming_pool", "reflecting_pool", "fountain", "pool"}
LINE_WIDTH_M = {"river": 20.0, "canal": 10.0, "stream": 4.0, "drain": 3.0, "ditch": 2.0}
WATER_MAX_TEXEL = 2.0       # m: the mask only where the photo's roads are painted in (their cells are on the disk)


def water_classes(frame, x0, y0, size, px, md):
    """The mapped water per texel (px x px uint8: 0 land, WATER_MOVING / WATER_STILL / WATER_SEA) of a photo over
    [x0, x0 + size]^2, from the map data's water layer (polygons and the moving water's lines), or None (no map data,
    texels coarser than WATER_MAX_TEXEL, no water there). A cell that cannot be read faults the build (revisit.fault:
    the texture is shown, not kept)."""
    if md is None or size / max(px, 1) > WATER_MAX_TEXEL:
        return None
    from PIL import Image, ImageDraw
    import areaprops
    import mapcells
    import mapgeom
    s_, w_, n_, e_ = box_of(frame, x0, y0, size)
    keys = mapcells.cells_for_bbox(s_, w_, n_, e_)
    im = Image.new("L", (px, px), 0)
    draw = ImageDraw.Draw(im)
    k = px / size

    def to_px(xy):
        return [((x - x0) * k, (y0 + size - y) * k) for x, y in np.asarray(xy, np.float64)]

    def kind_of(feats, i):
        vals = set()
        for name in ("subtype", "class"):
            a = feats.attrs.get(name)
            if a is not None and i < len(a):
                vals.add(str(a[i]).strip().lower())
        if vals & NOT_WATER:
            return None, vals
        if vals & SEA_WATER:
            return WATER_SEA, vals
        if vals & MOVING_WATER:
            return WATER_MOVING, vals
        return WATER_STILL, vals

    feats_list = []
    for key in keys:
        try:
            f = md.cell(key, layers=("water",), kind="demand").layers.get("water")
        except Exception:
            import revisit
            revisit.fault()
            continue
        if f is not None and len(getattr(f, "kind", ())):
            feats_list.append(f)
    drew = False
    box = (x0, y0, x0 + size, y0 + size)
    for order in (WATER_STILL, WATER_SEA, WATER_MOVING):       # (a river through a lake stays a river)
        for f in feats_list:
            for i in range(len(f.kind)):
                cls, vals = kind_of(f, i)
                if cls != order:
                    continue
                if int(f.kind[i]) == mapgeom.POLYGON:
                    r = areaprops._rings(f, frame, i)
                    if r is None:
                        continue
                    pts, off = r
                    outer = pts[off[0]:off[1]]
                    if not areaprops._meets(box, (outer[:, 0].min(), outer[:, 1].min(), outer[:, 0].max(),
                                                  outer[:, 1].max()), 50.0):
                        continue
                    draw.polygon(to_px(outer), fill=cls)
                    for a, b in zip(off[1:-1], off[2:]):        # (islands)
                        draw.polygon(to_px(pts[a:b]), fill=0)
                    drew = True
                elif cls == WATER_MOVING:
                    width = max(1, int(round(max(LINE_WIDTH_M.get(v, 0.0) for v in vals | {""}) * k))) \
                        if any(v in LINE_WIDTH_M for v in vals) else 0
                    if not width:
                        continue
                    for part in f.parts(int(i)):
                        line = np.asarray(part[0] if part and np.ndim(part[0]) == 2 else part, np.float64)
                        if len(line) < 2:
                            continue
                        ex, ny = mapgeom.enu_xy(f, frame, line)
                        draw.line(to_px(np.column_stack([ex, ny])), fill=cls, width=width)
                        drew = True
    if not drew:
        return None
    return np.asarray(im, np.uint8)


def masks(frame, x0, y0, size, px, surface=None, widths=None, md=None, pads=None):
    """(road_classes, water_classes) of a photo square: the snow's per-texel map knowledge (each None when unknown).
    pads: the gas station / bus yard / runway pads [(lat, lon)] drawn (a far tile's snapshot, earthd.Server.tile_pads:
    the one its photo and keys have, tq276); None: the surface's own (surface.road_mask)."""
    import revisit
    road = water = None
    try:
        road = road_classes(frame, x0, y0, size, px, surface, widths, pads)
    except Exception as e:      # (the snow unplowed there: not kept, rule K)
        import logging
        logging.getLogger("earthd.snowcover").debug("snow road mask: %s: %s", type(e).__name__, e)
        revisit.fault(here=True)
    try:
        water = water_classes(frame, x0, y0, size, px, md)
    except Exception as e:      # (snow on the water: not kept, rule K)
        import logging
        logging.getLogger("earthd.snowcover").debug("snow water mask: %s: %s", type(e).__name__, e)
        revisit.fault(here=True)
    return road, water


def road_classes(frame, x0, y0, size, px, surface, widths=None, pads=None):
    """The road slot per texel (px x px uint8: 0 none, 1 + zone * 5 + class) of a photo over [x0, x0 + size]^2: with
    W3 (snowroad.ON) the carriageways by plow class and zone (snowroad.photo_mask), else PHOTO_ROAD_CLASS's lanes on
    all paved ground (surface.road_mask's carriageways, lots and pads, without the curb corners); None (no surface,
    texels too coarse: surface.snow_texels, no roads). pads: as masks'."""
    if surface is None:
        return None
    import snowroad
    if snowroad.ON:
        return snowroad.photo_mask(frame, x0, y0, size, px, surface, widths, pads)
    import surface as surfacemod
    m = surfacemod.road_mask(frame, x0, y0, size, px, surface, widths, corners=False, pads=pads,
                             max_texel=surfacemod.PHOTO_ROADS_MAX_TEXEL)
    if m is None:
        return None
    return np.where(np.asarray(m) >= ROAD_MASK_ON, PHOTO_ROAD_CLASS, 0).astype(np.uint8)


def look_from_rock(spec, frame, rock, road=None, water=None, heights=None):
    """look() from a far texture's rock inputs (rockface.tile_inputs: (U, (x0, y0, size, ux0, uy0, usp, lat, lon))).
    A spec whose look cannot be made (no heights, an error): None, and the texture is not kept (revisit.fault: its
    key says snow)."""
    if spec is None:
        return None
    try:
        if rock is None:
            raise ValueError("no height grid")
        U, (x0, y0, size, ux0, uy0, usp, _lat, _lon) = rock
        sl = look(spec, frame, x0, y0, size, U, ux0, uy0, usp, road, water, heights)
        if sl is None:
            raise ValueError("no look")
        return sl
    except Exception as e:
        import logging
        import revisit
        logging.getLogger("earthd.snowcover").debug("snow look not made: %s: %s", type(e).__name__, e)
        revisit.fault()
        return None


def apply(spec, rgb, frame, x0, y0, size, U, ux0, uy0, usp, road=None, water=None, heights=None):
    """rgb (px, px, 3) over [x0, x0 + size]^2 of frame with its snow, or rgb itself (no snow on it). road: its plow
    classes (road_classes) or None; heights: as look's."""
    sl = look(spec, frame, x0, y0, size, U, ux0, uy0, usp, road, water, heights)
    if sl is None:
        return rgb
    out = sl.apply(np.ascontiguousarray(np.asarray(rgb, np.uint8)[..., :3]))
    return rgb if out is None else out


def apply_kept(spec, rgb, frame, x0, y0, size, U, ux0, uy0, usp, road=None, water=None, heights=None):
    """apply() for a texture that is kept under its spec's key: when its snow cannot be made (no heights, an error) it
    is shown without it and not kept (revisit.fault: its key says snow)."""
    if spec is None:
        return rgb
    try:
        if U is None:
            raise ValueError("no height grid")
        return apply(spec, rgb, frame, x0, y0, size, U, ux0, uy0, usp, road, water, heights)
    except Exception as e:          # (the photo without its snow, this once)
        import logging
        import revisit
        logging.getLogger("earthd.snowcover").debug("snow not applied: %s: %s", type(e).__name__, e)
        revisit.fault()
        return rgb


def hello(lat=None, lon=None):
    """The mod's part of the server's hello (winterlook.lua): None while off, else the mode and, for a preset, its
    cover and depth at the anchor's height band (the ground cover's density, the snow layer's look)."""
    if not ON:
        return None
    m = {"mode": MODE}
    t = PRESETS.get(MODE)
    if t is not None:
        top = max(t.rows, key=lambda r: (r[1], r[2]))
        m["cover"], m["depth"] = int(top[1]), int(top[2])
    return m
