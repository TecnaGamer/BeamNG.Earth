"""Ground surfaces under the physics block (docs/ROADMAP.md v1.5 "Per-cell surface physics"; earthd
--surface, on by default since 2026-10-11).

The TerrainBlock is physics-only in mesh mode, so its layer map decides nothing but the tyres'
ground model (and GroundCover, which binds to a layer). Every 2 m sample of the block gets one of
MATERIALS from the ESA WorldCover class under it (docs/research/2026-10-10-world-data-sources.md
§5.4, without the OSM overrides yet) and the slope (ROCK where steeper than ROCK_SLOPE_DEG); the
server writes one 0/255 mask per material next to the heightmap and the mod imports them with the
block (8 greyscale masks: +4-5 ms per 512² import, docs/research/2026-10-11-engine-probes.md).

Land cover comes from the map-data cache (mapdata.py "landcover" layer, per z14 cell). Building a
block never waits for the network: a cell that is not cached yet reads as "no data" (DIRT, the
material the block had before this module) and is fetched in the background (prefetch around the
player, kind "prefetch"); the blocks built after it arrives have the right surfaces. The masks are a
pure function of the cached land cover and the heights, so a block rebuilt from a complete cache is
the same every time.
"""
import hashlib
from runtimeprofiler import step as profile_step
import logging
import math
from collections import OrderedDict
import os
import struct
import threading
import time
import weakref
from runtimeprofiler import ThreadPoolExecutor

import numpy as np
from PIL import Image, ImageDraw

import aeroways
import beaches
import fast
import dmath
import dnp
import mapgeom
import polygon
import heightmap
import mapcells
import revisit
import roads as roadsmod
import staging

log = logging.getLogger("earthd.surface")

VERSION = 1
# (TerrainMaterial name, BeamNG ground model). Index 15 is the level's own dirt material: the default, and the one every
# block had before. An all-zero sample of an imported mask set falls to the later layer on ties
# (docs/research/2026-10-10-world-data-sources.md §4.4), so a block's listing ends with DIRT (used_materials).
# Indices are persisted (blockcache keeps a block's material index map, and a stale generation of it is shown after an
# update: blockcache.Build.stale_hit), so they never change meaning: new materials are appended (2026-11-16, Codex review:
# inserting them before dirt turned a cached block's dirt into forest floor).
# Names carry their own prefix: "bngEarthSnow" is the weather's Precipitation object (weather.lua), and
# a TerrainMaterial of that name was never made - its layer fell back to asphalt (in-game 2026-10-11).
MATERIALS = (
    ("bngEarthGroundAsphalt", "ASPHALT_OLD"),
    ("bngEarthGroundGrass", "GRASS"),
    ("bngEarthGroundDusty", "DIRT_DUSTY"),
    ("bngEarthGroundLoose", "DIRT_DUSTY_LOOSE"),
    ("bngEarthGroundRock", "ROCK"),
    ("bngEarthGroundSnow", "SNOW"),
    ("bngEarthGroundMud", "MUD"),
    ("bngEarthGroundCobble", "COBBLESTONE"),      # roads with paving stones / setts (roads.py "cobble")
    ("bngEarthGroundLawn", "GRASS"),              # mown yards in towns (short grass only, groundcover.lua)
    # Golf (Overture land_use, OSM golf=*). Not GroundCover layers, so the 3D grass stays off them.
    ("bngEarthGroundGolfRough", "GRASS"),
    ("bngEarthGroundGolfFairway", "GRASS"),
    ("bngEarthGroundGolfGreen", "GRASS"),
    ("bngEarthGroundGolfBunker", "SAND"),
    # Squares (paint_plazas): flat-topped pavers and red brick, the drawn block's detail texture over the photo (the
    # user, 2026-11-11: "instead could we paint the plaza and apply a texture to it like the roads")
    ("bngEarthGroundPavers", "ASPHALT_OLD"),
    ("bngEarthGroundBrick", "COBBLESTONE"),
    ("beamngEarthDirt", "DIRT"),
    # More of the stock maps' own ground (2026-11-16, the user: "see how the vanilla maps use color and texture for the
    # ground"): forest floor (East Coast USA's / Italy's forest_floor: litter, needles, roots; the tyres' grass), dry
    # grass (Utah's / West Coast USA's; arid grassland), crop soil (farmland and cropland: the dirt's ground model, no
    # 3D grass), sand (beaches: they had the gravel layer; the tyres' SAND as the golf bunkers')
    ("bngEarthGroundForest", "GRASS"),
    ("bngEarthGroundDryGrass", "GRASS"),
    ("bngEarthGroundCrop", "DIRT"),
    ("bngEarthGroundSand", "SAND"),
    # New Zealand's bush floor (2026-11-27): no grass under its trees; ferns and jungle plants grow on it
    # (groundcover.lua)
    ("bngEarthGroundBush", "DIRT"),
)
ASPHALT, GRASS, DUSTY, LOOSE, ROCK, SNOW, MUD, COBBLE, LAWN, \
    GOLF_ROUGH, GOLF_FAIRWAY, GOLF_GREEN, GOLF_BUNKER, PAVERS, BRICK, DIRT, \
    FOREST, DRYGRASS, CROP, SAND, BUSH = range(len(MATERIALS))
NZ_BOX = (-47.6, 166.0, -34.0, 179.0)      # south, west, north, east: where tree cover is BUSH (vegetation.NZ_BOX)
# New Zealand's bush grows on far steeper ground than ROCK_SLOPE_DEG: tree cover there stays bush up to this (2026-12-13:
# in a Northland bush, 79 % of the "rock" within 200 m stood at 35-50 deg, bare patches with no undergrowth)
NZ_BUSH_ROCK_DEG = 50.0
# WorldCover class -> material (§5.4 of the world-data research). Built-up land is the plain dirt layer
# (2026-10-14): its yards, lawns and lots took the asphalt layer's grey detail and macro textures, which
# washed whole towns pale grey in the street photos (Moab, Frederick); the roads are painted asphalt anyway
# (paint_roads), and the photo's own colours now show through. Tree cover is the forest floor, cropland crop soil
# (2026-11-16: both had the grass and the dirt layers); grassland in an arid climate dry grass (classify).
CLASS_MATERIAL = {0: DIRT, 10: FOREST, 20: DUSTY, 30: GRASS, 40: CROP, 50: DIRT, 60: LOOSE, 70: SNOW,
                  80: MUD, 90: MUD, 95: MUD, 100: GRASS}
DRY_KOPPEN = (4, 5, 6, 7)   # Koppen B (arid: BWh BWk BSh BSk; climate.py): grassland there is dry grass
# Lawns (2026-10-14, street photos of Ocean City, Lancaster, Frederick, Moab): built-up land between the
# buildings is mostly mown grass, which the dirt layer drew pale and bare. A share of it is LAWN, in patches
# of smooth noise on a fixed world grid: most of it where the climate is humid, less in the dry West (yards
# of gravel and dirt there). The rest stays dirt (lots, gravel, bare yards); roads and lots paint over both.
LAWN_SHARE_HUMID = 0.9
LAWN_SHARE_DRY = 0.75
LAWN_PATCH_M = 30.0
# Past Web Mercator's limit (+-85.05 deg) there are no map cells: all of it is ice, Antarctica's ice sheet and the
# Arctic Ocean's year-round sea ice (the user, 2026-10-22: "add polar support"), WorldCover's "snow and ice".
POLAR_CLASS = 70
TREE_CLASS = 10             # WorldCover's tree cover
ROCK_SLOPE_DEG = 35.0       # steeper ground is rock (cliffs, scree), except snow
# Organic borders (user 2026-10-11: rectangular grass in Monument Valley). WorldCover's 10 m square
# pixels give stair-stepped, ruler-straight class borders, which the grass makes visible. Every
# sample reads the land cover a few metres off, by smooth value noise on a fixed world grid (no
# state, the same for every block): (feature size m, amplitude m) per octave.
WARP_OCTAVES = ((40.0, 8.0), (12.0, 3.0))
M_PER_DEG = 111320.0
PREFETCH_M = 3000.0         # land cover is fetched this far around the player
PREFETCH_MOVE_M = 500.0     # ... again after the player moved this far

_LUT = np.full(256, DIRT, np.uint8)
for _c, _m in CLASS_MATERIAL.items():
    _LUT[_c] = _m


def dry_west(lat, lon):
    """The arid West (a coarse climate stand-in, vegetation.regional's): its towns have fewer lawns."""
    fast.require(564, "arid west")
    lat, lon = np.broadcast_arrays(np.asarray(lat, np.float64), np.asarray(lon, np.float64))
    out = fast._ef.landcover_dry_west(lat.ravel(), lon.ravel())
    return out.reshape(lat.shape) if lat.ndim else out[0]


def lawns(lat, lon):
    """True where built-up land is a lawn (LAWN_* above). A pure function of the world position."""
    fast.require(564, "land-cover lawns")
    lat, lon = np.broadcast_arrays(np.asarray(lat, np.float64), np.asarray(lon, np.float64))
    out = fast._ef.landcover_lawns(lat.ravel(), lon.ravel(), (LAWN_PATCH_M, LAWN_SHARE_DRY, LAWN_SHARE_HUMID))
    return out.reshape(lat.shape) if lat.ndim else out[0]


def classify(classes, u, square, lat=None, lon=None):
    """WorldCover materials, including lawns, dry grass, sandy shores and steep rock."""
    import climate
    fast.require(564, "terrain surface classification")
    classes = np.asarray(classes, np.uint8)
    grid = None
    if lat is not None and lon is not None:
        lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
        if (classes == 30).any():
            grid = climate._load()
    else:
        lat = lon = None
    u = np.asarray(u, np.float64)

    def materials(rock_deg):
        return fast._ef.landcover_classify(classes, u, square, lat, lon, grid, climate.RES, _LUT,
                                           (LAWN, DRYGRASS, SAND, ROCK, SNOW), DRY_KOPPEN,
                                           dmath.tan(math.radians(rock_deg)),
                                           (LAWN_PATCH_M, LAWN_SHARE_DRY, LAWN_SHARE_HUMID), beaches.grid_distances())
    out = materials(ROCK_SLOPE_DEG)
    # (New Zealand's forest floor: its bush, without grass. A block whose latitudes all lie north or south of the box
    # skips the per-sample test: most of the world, at two reductions; NaN takes the per-sample path)
    if lat is not None and lat.size and not (np.min(lat) > NZ_BOX[2] or np.max(lat) < NZ_BOX[0]):
        nz = _in_nz(lat, lon)
        steep = nz & (classes == TREE_CLASS) & (out == ROCK)
        if steep.any():             # (its bush holds on up to NZ_BUSH_ROCK_DEG)
            out = np.where(steep, materials(NZ_BUSH_ROCK_DEG), out)
        bush = (out == FOREST) & nz
        if bush.any():
            out = np.where(bush, np.uint8(BUSH), out)
    return out


def _in_nz(lat, lon):
    """Per point: inside NZ_BOX."""
    return (lat >= NZ_BOX[0]) & (lat <= NZ_BOX[2]) & (lon >= NZ_BOX[1]) & (lon <= NZ_BOX[3])


def warp(lat, lon):
    """Shift land-cover sample positions with smooth world-locked noise."""
    fast.require(564, "land-cover warp")
    lat, lon = np.broadcast_arrays(np.asarray(lat, np.float64), np.asarray(lon, np.float64))
    la, lo = fast._ef.landcover_warp(lat.ravel(), lon.ravel(), WARP_OCTAVES)
    return (la.reshape(lat.shape), lo.reshape(lat.shape)) if lat.ndim else (la[0], lo[0])


# road surface kind (roads.py) -> material; drawn in this order (paved last: it wins at junctions)
ROAD_MATERIAL = {"dirt": DIRT, "gravel": LOOSE, "cobble": COBBLE, "paved": ASPHALT,
                 "rock": ROCK, "grass": GRASS}     # rock and grass roads: the ground's own materials (roads.terrain_surface)
ROAD_ORDER = ("dirt", "gravel", "rock", "grass", "cobble", "paved")


def grid_affine(lat, lon):
    """Least-squares affine map (lon, lat) -> (col, row) of a sample grid given by its lat / lon arrays
    (a 1 km block is affine to well under a centimetre). Returns a function (lon, lat) -> (col, row)."""
    coef, lo0, la0 = grid_affine_coef(lat, lon)

    def f(lon_, lat_):
        B = np.stack([np.asarray(lon_, np.float64) - lo0, np.asarray(lat_, np.float64) - la0,
                      np.ones(np.shape(lon_))], axis=-1)
        cr = dnp.matmul(B, coef)
        return cr[..., 0], cr[..., 1]
    return f


def grid_affine_coef(lat, lon):
    """grid_affine's least squares: (coef (3, 2), lo0, la0), (col, row) = (lon - lo0, lat - la0, 1) @ coef."""
    lat = np.asarray(lat, np.float64)
    lon = np.asarray(lon, np.float64)
    h, w = lat.shape
    step = max(1, min(h, w) // 16)
    rr, cc = np.mgrid[0:h:step, 0:w:step]
    la, lo = lat[rr, cc].ravel(), lon[rr, cc].ravel()
    lo0, la0 = float(lo.mean()), float(la.mean())
    A = np.stack([lo - lo0, la - la0, np.ones_like(lo)], axis=1)
    coef, *_ = dnp.lstsq(A, np.stack([cc.ravel(), rr.ravel()], axis=1).astype(np.float64), rcond=None)
    return coef, lo0, la0


def _lonlat_boxes(feats):
    """(n, 4) lon min / max, lat min / max of each feature's coordinates (+-inf for none), kept with the feats."""
    got = feats.__dict__.get("_lonlat_boxes")
    if got is not None:
        return got
    n = len(feats)
    got = np.empty((n, 4))
    got[:, 0::2], got[:, 1::2] = np.inf, -np.inf
    a = feats.coord_off[feats.ring_off[feats.part_off[:-1]]]
    b = feats.coord_off[feats.ring_off[feats.part_off[1:]]]
    rows = np.flatnonzero(b > a)
    if len(rows):
        ll = feats.lonlat
        for col, (u, f) in enumerate([(0, np.minimum), (0, np.maximum), (1, np.minimum), (1, np.maximum)]):
            got[rows, col] = mapgeom._reduce(f, ll[:, u], a[rows], b[rows])
    feats.__dict__["_lonlat_boxes"] = got
    return got


ROAD_EDGE_M = 0.5 * heightmap.SQUARE  # m past a carriageway's edge its material reaches: a square whose centre is at most this far out
                     # is road (a 1 m square reaches back up to 0.7 m; at 2 m squares this was 1.0: at 0.5 a wheel 0.2 m
                     # inside a 9 m road's edge was on dirt; the grain beyond lies under the edge decal, roads.EDGE_DECAL)


@profile_step('Surface road paint')
def paint_roads(idx, lat, lon, feats_list, square, urban_fn=None, widths=None, extra=(), quick=False, v3=None):
    """idx (material per sample, [row, col], as classify gives it) with the roads of feats_list (the
    "roads" Features of the cells around) drawn in at their width: ROAD_MATERIAL by surface kind.
    lat / lon: the samples' positions; square: m between samples; urban_fn: as roads.road_specs (the
    same widths as the drawn roads); extra: [(lat (k,), lon (k,), roads.Spec)] more roads (a tunnel's open
    sections, grading.Grader.open_tunnels). Each sample is a road's when it lies within the road's half width
    (+ ROAD_EDGE_M) of its line (earthfast.mask_segments): PIL's thick lines put the material half a sample off the line
    and an odd number of samples wide (an 11 m road painted 14 m, 1.4 m to one side: the asphalt's grain beyond the
    edge line, GitHub #402). The engine gives each square the material of its south-west sample (the ground model under
    a wheel and the detail texture both: a car 1.4 m inside a 9 m road's edge was on dirt, and the dirt's grain lay over
    the asphalt along one edge; wheels swept across the edges in game, 2026-10-28): a sample is tested at the centre of
    the square north-east of it. quick: a stand-in block's paint (the map's own bridge / tunnel tags, no rounded
    corners, no width tapers: nothing that waits on the session's lidar decisions, roads.quick_ground_parts; the
    tapers' bridge specs held a cold Bozeman stand-in 16.5 s). Pure (a new array)."""
    import europewalks

    european = europewalks.enabled()
    h, w = idx.shape
    grid = grid_affine(lat, lon)
    la_c, lo_c = float(np.mean(lat)), float(np.mean(lon))
    m_lat = 1.0 / 111320.0
    m_lon = m_lat / max(dmath.cos(math.radians(la_c)), 1e-6)
    c0_, r0_ = grid(lo_c, la_c)
    c1_, r1_ = grid(lo_c + m_lon * square / 2, la_c + m_lat * square / 2)
    dc, dr = float(c1_ - c0_), float(r1_ - r0_)        # half a square east and north, in samples

    def to_px(x, y):
        c, r = grid(x, y)
        return c - dc, r - dr
    import roadsurf3
    pavement = None
    if roadsurf3.ON and v3 is not None and not quick:
        frame, surface = v3
        corners = ([0, 0, -1, -1], [0, -1, 0, -1])
        e, n, _ = frame.geodetic_to_enu(lat[corners], lon[corners], 0.0)
        bounds = (float(e.min()) - square, float(n.min()) - square,
                  float(e.max()) + square, float(n.max()) + square)
        geom = roadsurf3.paint_geometry(surface, frame, bounds, widths)
        if geom is not None:
            la, lo, _ = frame.enu_to_geodetic(geom[0][:, 0], geom[0][:, 1], 0.0)
            c, r = to_px(lo, la)
            pavement = roadsurf3.paint_coverage(geom, np.c_[c + 0.5, r + 0.5], w, h, False).any(axis=0)
    segs = {k: ([], []) for k in ROAD_ORDER}    # kind -> (segments (m, 4) in samples, half widths in samples)
    lawn, verge, grass_verge = ([], []), ([], []), ([], [])
    footpaths = ([], [])
    seen = set()
    # The rural grass treatment is local to Romania and Hungary.
    eastern = european and 43. < la_c < 50. and 15. < lo_c < 31.

    def add(dst, c, r, half):
        if len(c) >= 2:
            dst[0].append(np.stack([c[:-1], r[:-1], c[1:], r[1:]], axis=1))
            half = np.asarray(half, np.float64)         # (per point where the road tapers: each segment's mean)
            dst[1].append(np.full(len(c) - 1, half / square) if half.ndim == 0 else (half[:-1] + half[1:]) / 2 / square)

    def line(x, y, spec, aisle, tapers=()):
        width, kind = spec.width, roadsmod.surface_material_kind(spec)
        ws = roadsmod.taper_widths(spec.width, tapers, x, y)     # (its width along it where it tapers: road_tapers)
        if ws is not None:
            width = ws
        if aisle:
            width += 2 * AISLE_STALLS_M         # the stalls either side (parking.aisle_spots): no grass under cars
        walks = roadsmod.has_sidewalks(spec)
        street = getattr(spec, "street", None)
        band = 0.0
        if walks and street is None:
            band = 2 * (spec.walk + square)     # the sidewalks (+ a sample: tufts at the outer edge): grass grew up
                                                # through them (ground cover is the terrain's: Lauterbrunnen, Baltimore
                                                # 2026-10-15); paved (footpaths), not the road's own material: a
                                                # cobbled road's setts lay a metre past its sidewalks on the lawn (the
                                                # user, 2026-11-11 at Washington Place: "the textures dont seem to
                                                # match the border of the paint collor")
        c, r = to_px(x, y)
        c, r = np.asarray(c, np.float64), np.asarray(r, np.float64)
        edge_reach = max((walk.setback + walk.width for _, walk in street.walks()), default=0.) if street else 0.
        reach = (float(np.max(width)) / 2 + band / 2 + ROAD_EDGE_M + max(edge_reach, 0 if walks else VERGE_M)) \
            / square + 2
        if c.max() < -reach or c.min() > w + reach or r.max() < -reach or r.min() > h + reach:
            return
        add(segs[kind], c, r, width / 2 + ROAD_EDGE_M)
        if band:
            add(footpaths, c, r, (width + band) / 2 + ROAD_EDGE_M)
        if street is not None:
            for side, walk in street.walks():
                # Independent strips leave the setback to the original ground.
                ll = np.c_[x, y]
                scale = np.array([111320. * dmath.cos(math.radians(float(np.mean(y)))), 110540.])
                offset = side * (width / 2 + walk.setback + walk.width / 2)
                xy = roadsmod.offset_polyline(np.c_[(ll - ll[0]) * scale, np.zeros(len(ll))], offset)
                wc, wr = to_px(*(xy[:, :2] / scale + ll[0]).T)
                add(footpaths, wc, wr, walk.width / 2 + .15)
            if not street.walks():
                add(verge, c, r, width / 2 + ROAD_EDGE_M + .45)
        elif not walks:
            add(verge, c, r, width / 2 + ROAD_EDGE_M + VERGE_M)    # (VERGE_M past the road's material)
        if eastern and kind == "paved" and spec.cls in europewalks.STREETS and not spec.link and not spec.median:
            mid = len(x) // 2
            country = europewalks.country_for(float(x[mid]), float(y[mid]))
            if europewalks.grassy_verges(country, float(x[mid]), float(y[mid])):
                add(grass_verge, c, r, width / 2 + ROAD_EDGE_M + 2.6)

    copies = roadsmod.copies_of(feats_list)     # (each joint's taper from its own cell: roads.joint_desc)
    import geodesy
    placement = roadsmod.placement_context(feats_list, urban_fn, widths)   # (where the road tiles draw them)
    pfr = geodesy.EnuFrame(la_c, lo_c) if placement.on else None

    def taper_of(f):
        return roadsmod.road_tapers(f, urban_fn, widths)
    for feats in feats_list:
        if feats is None or len(feats) == 0:
            continue
        specs = roadsmod.road_specs(feats, urban_fn, widths)
        box = _lonlat_boxes(feats)
        bc, br = to_px(box[:, [0, 1, 0, 1]], box[:, [2, 2, 3, 3]])     # the boxes' corners on the grid
        c_lo, c_hi, r_lo, r_hi = bc.min(1), bc.max(1), br.min(1), br.max(1)
        ids = feats.ids.tolist()
        for i in range(len(feats)):
            fid = str(ids[i])
            if fid in seen:
                continue
            if specs[i] is None:
                m = 4. / square + 2.
                if (european and c_hi[i] >= -m and c_lo[i] <= w + m
                        and r_hi[i] >= -m and r_lo[i] <= h + m):
                    walk = europewalks.mapped_walk(feats, i)
                    if walk is not None:
                        seen.add(fid)
                        for ring in roadsmod.ground_parts(feats, i):
                            c, r = to_px(ring[:, 0], ring[:, 1])
                            add(footpaths, c, r, walk.width / 2 + .15)
                continue
            seen.add(fid)
            if pavement is not None and roadsurf3.replaces_ground_paint(specs[i]):
                continue
            # (all of it off the grid, with room for everything drawn beside it: no sample of it is painted)
            m = (specs[i].width + 2 * AISLE_STALLS_M + 2 * (specs[i].walk + square) + 2 * VERGE_M
                 + 3 * roadsmod.median_width(specs[i])) / square + 4
            if not (c_hi[i] >= -m and c_lo[i] <= w + m and r_hi[i] >= -m and r_lo[i] <= h + m):
                continue
            aisle = specs[i].kind == "paved" and \
                roadsmod._rule_value(feats.rules.get("subclass"), i) == "parking_aisle"
            mw = roadsmod.median_width(specs[i])
            ms = roadsmod.median_side(specs[i])
            for ring in (roadsmod.quick_ground_parts if quick else roadsmod.ground_parts)(feats, i):   # not bridges / tunnels
                if pfr is not None:
                    ring = placement.ring(pfr, feats, i, ring, specs[i], fid)
                line(ring[:, 0], ring[:, 1], specs[i], aisle,
                     () if quick else roadsmod.joint_desc(copies.get(fid, [(feats, i)]), taper_of))
                if ms is not None and mw > roadsmod.MEDIAN_SLAB_M and len(ring) >= 2:
                    # the median's ground: lawn (report #48, Boston Street, 2026-10-17)
                    sc = np.array([111320.0 * dmath.cos(math.radians(float(ring[0, 1]))), 110540.0])
                    xy = (ring[:, :2] - ring[0, :2]) * sc
                    off = roadsmod.offset_polyline(np.c_[xy, np.zeros(len(xy))],
                                                   ms * (specs[i].width / 2 + mw / 2))[:, :2] / sc + ring[0, :2]
                    c, r = to_px(off[:, 0], off[:, 1])
                    add(lawn, np.asarray(c, np.float64), np.asarray(r, np.float64), mw / 2)
    for la, lo, spec in extra:
        line(np.asarray(lo), np.asarray(la), spec, False)
    # ramp gores, paved (gore_fills, in a frame at the grid's middle)
    import geodesy
    gfr = geodesy.EnuFrame(la_c, lo_c)
    gb = gfr.geodetic_to_enu(np.array([float(np.min(lat)), float(np.max(lat))]),
                             np.array([float(np.min(lon)), float(np.max(lon))]), np.zeros(2))
    for hw_, mid in gore_fills(gfr, feats_list, (float(np.min(gb[0])) - 300, float(np.min(gb[1])) - 300,
                                                 float(np.max(gb[0])) + 300, float(np.max(gb[1])) + 300), urban_fn, widths,
                               quick=quick, omit_v3=pavement is not None):
        gla, glo, _ = gfr.enu_to_geodetic(mid[:, 0], mid[:, 1], np.zeros(len(mid)))
        c, r = to_px(np.asarray(glo), np.asarray(gla))
        c, r = np.asarray(c, np.float64), np.asarray(r, np.float64)
        sk = segs.setdefault("paved", ([], [])) if "paved" in segs else None
        if sk is not None:
            sk[0].append(np.stack([c[:-1], r[:-1], c[1:], r[1:]], axis=1))
            sk[1].append(np.maximum(hw_[:-1], hw_[1:]) / square)
    fast.require(91, "mask_segments")

    def mask(dst):
        m = np.zeros((h, w), bool)
        if dst[0]:
            fast._ef.mask_segments(m, np.ascontiguousarray(np.concatenate(dst[0])), np.concatenate(dst[1]))
        return m

    out = idx.copy()
    out[mask(lawn)] = LAWN
    # roundabout footprints: lawn under the grass photo fill (photo_roads), so tyres feel grass not asphalt scar
    for lonlat in _island_lonlat_rings(feats_list, urban_fn, widths, lat0=la_c, lon0=lo_c, lat=lat, lon=lon,
                                       quick=quick):
        c, r = to_px(lonlat[:, 0], lonlat[:, 1])
        c, r = np.asarray(c, np.float64), np.asarray(r, np.float64)
        if c.max() < 0 or c.min() > w or r.max() < 0 or r.min() > h:
            continue
        im = Image.new("L", (w, h), 0)
        ImageDraw.Draw(im).polygon(list(zip(c.tolist(), r.tolist())), fill=255)
        out[np.asarray(im) > 0] = LAWN
    v = mask(verge)
    # the rounded corners of curbless junctions (roadcorners.py): asphalt as their roads (ROAD_EDGE_M past the arc), a
    # verge round them
    lonlat_bounds = (float(np.min(lon)), float(np.min(lat)), float(np.max(lon)), float(np.max(lat)))
    # (quick: a stand-in block's paint, no corners: their rows wait on the lidar decisions, quick_ground_parts)
    corner, corner_verge = (None, None) if quick else (
        _corner_mask(feats_list, urban_fn, widths, lonlat_bounds, to_px, (h, w), grow)
        for grow in (ROAD_EDGE_M, ROAD_EDGE_M + VERGE_M))
    if corner_verge is not None:
        v |= corner_verge
    out[v & np.isin(out, VERGE_FROM)] = VERGE
    if grass_verge[0]:
        # Material layers drive BeamNG's stock GroundCover. Keep the strip green
        # even on WorldCover's built-up village pixels, while roads and footways
        # still win below.
        out[mask(grass_verge) & np.isin(out, (GRASS, LAWN, DIRT, FOREST, DRYGRASS, CROP, BUSH))] = GRASS
    if footpaths[0]:
        out[mask(footpaths)] = ROAD_MATERIAL["paved"]
    for k in ROAD_ORDER:
        out[mask(segs[k])] = ROAD_MATERIAL[k]
    if pavement is not None:
        out[pavement] = ROAD_MATERIAL["paved"]
    if corner is not None:
        out[corner] = ROAD_MATERIAL["paved"]
    return out


def _corner_mask(feats_list, urban_fn, widths, lonlat_bounds, to_px, shape, grow):
    """The samples (bool (h, w), to_px: (lon, lat) -> (col, row)) inside the rounded corners of feats_list's junctions
    (roadcorners.pads, their arcs grown by grow m), or None (none on the grid)."""
    import roadcorners
    pads = roadcorners.pads(feats_list, urban_fn, widths, lonlat_bounds=lonlat_bounds, grow=grow)
    if not pads:
        return None
    h, w = shape
    im = None
    for la, lo in pads:
        c, r = to_px(np.asarray(lo), np.asarray(la))
        c, r = np.asarray(c, np.float64), np.asarray(r, np.float64)
        if c.max() < 0 or c.min() > w or r.max() < 0 or r.min() > h:
            continue
        if im is None:
            im = Image.new("L", (w, h), 0)
            draw = ImageDraw.Draw(im)
        draw.polygon(list(zip(c.tolist(), r.tolist())), fill=255)
    return None if im is None else np.asarray(im) > 0


# Roads in the ground (the user, 2026-10-22: "I dont love that we are applying a floating road texture over the normal
# terrain"): by default (BNGE_ROADS_IN_GROUND=0 turns it off) the road tiles carry no carriageway mesh (roads.ROADS_IN_GROUND) and the
# ground's photos have the carriageways painted in at their width (photo_roads): the drawn block's base photo and the
# far tiles' textures down to PHOTO_ROADS_MAX_TEXEL (the near ring the block does not cover, where the meshes were);
# the asphalt / cobble terrain layer (paint_roads) gives them their grain up close. Markings, curbs and sidewalks stay
# meshes, and dirt and gravel roads keep a mesh of BeamNG's rutted road strip over this tint, fading into it at its
# edges (roads.DIRT_LOOK, PR #455; BNE_DIRT_STRIPS=off: the tint alone).
# colour and opacity by surface, blended in this order (paved last: it wins at junctions); a trace of the photo is kept
# (stains, patches), and most of it on unpaved tracks, which the photo shows well and a flat colour drew as stripes
# paved alpha 1.0 (was 0.92): an old through-road scar in the photo stayed visible as a dark E–W band across
# roundabout approaches even after island grass fill (Chavagnes-en-Paillers 2026-10-28)
# dirt 0.70 (was 0.45) and a darker earth brown: a farm track on pale fields (Suchy Dul, 2026-11-03) was barely
# visible; the rest of the photo's own grain still shows through, so it does not read as a flat stripe
# gravel: the light grey-beige gravel roads are from above (Iowa's NAIP ~200/200/195, Estonia's near white; the old
# 128/118/102 at 0.6 drew them mid brown, 2026-11-03), less of it: the photo shows a gravel road well
# (cobble: the setts' own mean colour, bne_cobble_b 135 132 127, a touch darker for the joints at a distance: the
# drawn block's detail texture lies over this paint, and a darker brown showed the texture's 1 m-stepped edge as a tone
# change, the user 2026-11-11: "the textures dont seem to match the border of the paint collor")
# concrete (a paved road the map says is concrete: surface=concrete / concrete:plates / concrete:lanes): the pale grey
# of a concrete motorway in the aerials (NAIP, 2026-11-12: I-405 at Sepulveda Pass luma 170-179, I-35E Dallas 162-184,
# Houston's Katy Freeway 183-200, against Santa Monica Boulevard's asphalt 130-146)
PHOTO_ROAD_RGBA = {"dirt": (112, 92, 68, 0.70), "gravel": (188, 182, 168, 0.5), "cobble": (128, 125, 120, 0.9),
                   "concrete": (172, 170, 164, 1.0), "paved": (95, 95, 94, 1.0)}
# The painted roads in the photo's own tone (earthfast.paint_lines_toned; the user, 2026-11-11: "look into other ways to
# get the ground collor, and material to be right" -> "start with 1"): a kind's colour at a pixel is the mean of the
# photo's pavement under it within PHOTO_TONE_RADIUS_M (markings over the sample luma, shadow under it, greenery and
# saturated pixels, cars, left out), pulled to the kind's (luma min, luma max, saturation max), then `share` of it over
# the flat PHOTO_ROAD_RGBA colour (fewer than `least` samples in the box: the flat colour). Old asphalt, patches and
# concrete keep their shade; one road's tone is the same either side of a tile edge (the same photo pixels).
PHOTO_TONE_RADIUS_M = 6.0
PHOTO_TONE_SAMPLE_LUMA = (40.0, 185.0)
PHOTO_TONE_SAMPLE_SAT = 0.30
PHOTO_TONE_GREEN = 10.0
# Concrete keeps its light tone (the user, 2026-11-12: "Concrete highways look too dark"): the paved cap (135) pulled a
# concrete motorway's pale grey (luma 165-200 in NAIP, saturation 0.07-0.11) to asphalt's, and the sample cap (185)
# left half its pixels out. A kind's tone row may carry (earthfast 231, roadtone.rs) its own sample cap and a light
# pavement band: a tone from `light from` up, no more saturated than its saturation cap, keeps its luma up to the band's
# cap (faded in over 20 luma below `light from` and out over half the saturation cap above it: no step along a road).
# Paved: photo-detected concrete (and pale old asphalt) keeps its shade; a beige tone (sand, dry dirt under a road
# drawn off its line: saturated) is held at the paved cap as before. Concrete (the map's tag): the photo's own tone
# whatever it is (Phoenix's Papago Freeway, tagged concrete, wears a dark rubberised asphalt overlay: luma 86-134),
# its light flat colour where the photo has none. The markings stay out at the higher sample cap: the second pass
# keeps samples within 22 luma of the first pass's tone.
# The tenth column (earthfast 699, roadtone.rs green_cast; tq340): a kind's green-cast margin (0: none). Paved and
# concrete tones in a green-cast aerial (NAIP: G over R by 4-5 even on gravel) kept that cast through the saturation
# cap (pulled toward the tone's own hue): roads read olive, e.g. (110, 112, 101), and the wet look's darkening
# multiplied the cast up. A paved or concrete tone's green-yellow excess, G - min(R, B) less twice what R is over G, is
# held to this many 8-bit units (pulled toward its own grey, luma kept): greys, warm and reddish asphalt, bluish
# concrete keep their tone. Dirt, gravel and cobble keep their own hues.
PHOTO_ROAD_TONE = {"dirt": (70.0, 150.0, 0.45, 0.6, 12.0, 0.0, 0.0, 0.0, 0.0, 0.0),
                   "gravel": (110.0, 190.0, 0.30, 0.6, 12.0, 0.0, 0.0, 0.0, 0.0, 0.0),
                   "cobble": (80.0, 150.0, 0.22, 0.75, 12.0, 0.0, 0.0, 0.0, 0.0, 0.0),
                   "concrete": (70.0, 205.0, 0.12, 0.8, 12.0, 215.0, 0.0, 0.0, 0.0, 4.0),
                   "paved": (55.0, 135.0, 0.14, 0.75, 12.0, 215.0, 150.0, 205.0, 0.11, 4.0)}
PHOTO_ROADS_MAX_TEXEL = 2.0     # m per texel: coarser far tiles keep the photo's own roads (far, under a pixel wide)
PHOTO_ROAD_EDGE_M = 0.2         # m the photo's asphalt reaches past the drawn edge, under the edge decal's inner sliver (its
                                # antialiased rim left a pale hair between the edge line and the decal)


def _road_segments(frame, x0, y0, size, w, h, feats_list, urban_fn=None, widths=None, roads_of=None, omit_v3=False):
    """(segs (m, 4), half widths (m,), kind index into PHOTO_ROAD_RGBA (m,)) of the carriageways of feats_list in pixel
    coordinates of a w x h photo over [x0, x0 + size] x [y0, y0 + size] (row 0 north), or None when none is in it:
    each feature once (its first copy in the cells' order), its ground parts where the road tiles draw them
    (roads.placement_context), tapered at its joints (roads.taper_widths, each joint's taper from its own cell:
    roads.joint_desc), PHOTO_ROAD_EDGE_M wider each side, and the ramp gores' paved wedges (gore_fills), from the
    cells' paint list (paintlist.py: made once per set of cells, cut to the square natively).
    roads_of: a list that gets (each segment's road number, its road has no curb: roads.has_sidewalks)."""
    import paintlist
    got = paintlist.road_segments(frame, x0, y0, size, w, h, feats_list, urban_fn, widths, omit_v3)
    if got is None:
        return None
    segs, hws, kind, road, curbless = got
    if roads_of is not None:
        roads_of.append((road, curbless))
    return segs, hws, kind


_GORE_MEMO = OrderedDict()


def gore_fills(frame, feats_list, box, urban_fn=None, widths=None, quick=False, omit_v3=False):
    """[(half widths (k,), middle line (k, 3) in frame)] of the paved wedges between ramps and their motorways
    (markings.gores) whose roads come near box (x0, y0, x1, y1) of frame. Kept for a few calls with the same features
    and square (a block photo asks twice: unghost_square, paint_square)."""
    key = (tuple(getattr(f, "__dict__", {}).get("_bnge_cell") or id(f) for f in feats_list), frame.lat0, frame.lon0,
           tuple(round(float(v), 1) for v in box), quick, omit_v3)
    got = _GORE_MEMO.get(key)
    if got is None:
        got = _gore_fills(frame, feats_list, box, urban_fn, widths, quick, omit_v3)
        _GORE_MEMO[key] = got
        while len(_GORE_MEMO) > 8:
            _GORE_MEMO.popitem(last=False)
    return got


def _gore_fills(frame, feats_list, box, urban_fn=None, widths=None, quick=False, omit_v3=False):
    import roadsurf3
    import markings
    near, seen = [], set()
    placement = roadsmod.placement_context(feats_list, urban_fn, widths)   # (where the road tiles draw them)
    for feats in feats_list:
        if feats is None or len(feats) == 0:
            continue
        specs = roadsmod.road_specs(feats, urban_fn, widths)
        for i in range(len(feats)):
            sp = specs[i]
            fid = str(feats.ids[i])
            if omit_v3 and sp is not None and roadsurf3.replaces_ground_paint(sp):
                continue
            if sp is None or fid in seen or not sp.oneway or sp.kind != "paved" or \
                    (sp.cls not in markings.GORE_MAJOR and not sp.link):
                continue
            seen.add(fid)
            for k, ring in enumerate(_ground_parts(quick)(feats, i)):
                ring = placement.ring(frame, feats, i, ring, sp, fid)
                e, n = mapgeom.enu_xy(feats, frame, ring)
                if e.max() < box[0] or e.min() > box[2] or n.max() < box[1] or n.min() > box[3]:
                    continue
                near.append((f"{fid}:{k}", sp, np.c_[e, n, np.zeros(len(e))], 0.0))
    return [(hw_, mid) for kind_, hw_, mid in (markings.gores(near) if near else ()) if kind_ == "fill" and len(mid) >= 2]


def _feature_boxes(feats, frame):
    """(n, 4) east min / max, north min / max of each feature's coordinates in frame (+-inf for none); kept with the
    feats per frame, as their converted coordinates (mapgeom.Features.xy_in)."""
    key = (frame.lat0, frame.lon0, frame.h0)
    memo = feats.__dict__.setdefault("_boxes_in", {})
    got = memo.get(key)
    if got is not None:
        return got
    n = len(feats)
    got = np.empty((n, 4))
    got[:, 0::2], got[:, 1::2] = np.inf, -np.inf
    a = feats.coord_off[feats.ring_off[feats.part_off[:-1]]]
    b = feats.coord_off[feats.ring_off[feats.part_off[1:]]]
    rows = np.flatnonzero(b > a)
    if len(rows):
        xy = feats.xy_in(frame)
        for col, (u, f) in enumerate([(0, np.minimum), (0, np.maximum), (1, np.minimum), (1, np.maximum)]):
            got[rows, col] = mapgeom._reduce(f, xy[:, u], a[rows], b[rows])
    if len(memo) >= 2:
        memo.pop(next(iter(memo)))
    memo[key] = got
    return got


PHOTO_GHOST_M = 6.0     # m beside a curbless paved road where the photo's own pavement takes the ground beyond
PHOTO_GHOST_TOL = 36.0  # RGB distance from the road's mean photo colour that counts as its pavement


def photo_ghosts(rgb, frame, x0, y0, size, feats_list, urban_fn=None, widths=None):
    """The photo rgb with its own pavement beside the drawn curbless paved roads (within PHOTO_GHOST_M of their edge,
    coloured like the photo on the road) replaced by the ground beyond it, mirrored (earthfast.photo_ghosts), before
    photo_roads paints the roads in: the map's carriageway is narrower than the photo's (its paved shoulders)
    or a metre or two off it, and the photo's strip showed as a pale band beside one edge (Woodland Park, US-24: the
    photo's pavement 17 m wide, the drawn road 11 m; the user, 2026-10-28). Pure (a new array)."""
    h, w = rgb.shape[:2]
    of = []
    got = _road_segments(frame, x0, y0, size, w, h, feats_list, urban_fn, widths, roads_of=of)
    if got is None:
        return rgb
    segs, hws, _ = got
    road = np.concatenate([a for a, _ in of])
    ghost = np.where(np.concatenate([b for _, b in of]), PHOTO_GHOST_M * w / size, 0.0)
    if not ghost.any():
        return rgb
    fast.require(92, "photo_ghosts")
    out, _ = fast._ef.photo_ghosts(np.ascontiguousarray(rgb, np.uint8), np.ascontiguousarray(segs, np.float64),
                                   np.ascontiguousarray(hws, np.float64), np.ascontiguousarray(ghost, np.float64),
                                   np.ascontiguousarray(road, np.int64), int(road.max()) + 1, PHOTO_GHOST_TOL)
    return out


# Roundabout island fill (Chavagnes-en-Paillers 2026-10-28): the photo often still shows the old through-road
# across the grass and as a dark E–W band on the approaches; carriageway paint leaves gaps so the scar stays visible.
ISLAND_GRASS = (76, 98, 58)     # muted grass when the photo's own greens are too few to sample
ISLAND_LAWN = (86, 116, 54)     # a mown lawn's green: an island's photo fill is pulled this far (plan 038: the pale grey-green
ISLAND_LAWN_SHARE = 0.55        # of Nachod's, stones and shrubs in the picture, read as sand under the engine's grass)
# Outset past the ring centreline so the fill covers the whole roundabout footprint (island + carriageways); paint_lines
# then redraws the asphalt on top and only the island centre stays grass.
ISLAND_OUTSET_M = 8.0
# ... only where the photo shows the island green: a footprint with less of its pixels green than this is a paved
# circle (Baltimore's Washington Monument, a stone plaza round the column: 0.1 % green, drawn as a lawn; a grass
# island's share of its footprint, the ring road included, is about 20-25 %)
ISLAND_MIN_GREEN = 0.05


def _outset_poly(xy, metres):
    """xy (k, 2) scaled out from its centroid by metres along each radius (a roundabout footprint)."""
    c = xy.mean(0)
    d = xy - c
    r = np.maximum(dnp.hypot(d[:, 0], d[:, 1]), 1e-3)
    return c + d * ((r + metres) / r)[:, None]


def _roundabout_footprints(roads_list):
    """Metre polygons (k, 2) of each roundabout's full footprint (centreline loop outset by ISLAND_OUTSET_M)."""
    import islands as islandsmod
    out = []
    for f in islandsmod.find(roads_list):
        if not f.get("round"):
            continue
        # centreline loop (covers island + half the ring); outset reaches the outer verge so the ortho scar under
        # the ring and the splitter noses is covered before carriageways paint back on top
        xy = np.asarray(f["poly"], np.float64)[:, :2]
        out.append(_outset_poly(xy, ISLAND_OUTSET_M))
    return out


# m round the painted area a road may lie and still be part of a roundabout reaching it (islands.MAX_AREA_M2: ~120 m
# across, + ISLAND_OUTSET_M). Only those go to islands.find: all the roads of the cells round a photo square or a block
# took ~125 ms a call in Fells Point, its painting of the roads themselves 3 ms (merge of PR #468, 2026-10-29)
ISLAND_REACH_M = 150.0


def _ground_parts(quick):
    """roads.ground_parts, or for a stand-in block's paint roads.quick_ground_parts (no waits on the lidar)."""
    return roadsmod.quick_ground_parts if quick else roadsmod.ground_parts


def _roads_list_enu(frame, feats_list, urban_fn=None, widths=None, bounds=None, quick=False):
    """islands.find roads_list from feats_list in frame ENU metres; bounds (x0, y0, x1, y1): only the roads with a
    point within ISLAND_REACH_M of it."""
    roads_list = []
    for feats in feats_list:
        if feats is None or len(feats) == 0:
            continue
        specs = roadsmod.road_specs(feats, urban_fn, widths)
        fb = None
        if bounds is not None:
            r = ISLAND_REACH_M
            b = feats.boxes(frame)
            fb = ((b[:, 2] >= bounds[0] - r) & (b[:, 0] <= bounds[2] + r)
                  & (b[:, 3] >= bounds[1] - r) & (b[:, 1] <= bounds[3] + r))
        for i in range(len(feats)):
            sp = specs[i]
            if sp is None or (fb is not None and not fb[i]):
                continue
            for ring in _ground_parts(quick)(feats, i):
                e, n = mapgeom.enu_xy(feats, frame, ring)
                if len(e) < 2:
                    continue
                roads_list.append((str(feats.ids[i]), sp,
                                   np.column_stack([e, n, np.zeros(len(e))]), float(ring[0, 0])))
    return roads_list


def _island_lonlat_rings(feats_list, urban_fn=None, widths=None, lat0=None, lon0=None, lat=None, lon=None,
                         quick=False):
    """Lon/lat polygons of roundabout footprints among feats_list (for paint_roads lawn); lat / lon (the painted
    samples): only the roundabouts that can reach them (_roads_list_enu bounds)."""
    import geodesy
    if lat0 is None or lon0 is None:
        for feats in feats_list:
            if feats is None or len(feats) == 0:
                continue
            specs = roadsmod.road_specs(feats, urban_fn, widths)
            for i in range(len(feats)):
                if specs[i] is None:
                    continue
                for ring in _ground_parts(quick)(feats, i):
                    if len(ring) >= 2:
                        lon0, lat0 = float(ring[0, 0]), float(ring[0, 1])
                        break
                if lat0 is not None:
                    break
            if lat0 is not None:
                break
    if lat0 is None:
        return []
    frame = geodesy.EnuFrame(float(lat0), float(lon0), 0.0)
    bounds = None
    if lat is not None and lon is not None and np.size(lat):
        la_, lo_ = np.asarray(lat, np.float64).ravel(), np.asarray(lon, np.float64).ravel()
        cla = np.array([la_.min(), la_.min(), la_.max(), la_.max()])
        clo = np.array([lo_.min(), lo_.max(), lo_.min(), lo_.max()])
        e, n, _ = frame.geodetic_to_enu(cla, clo, np.zeros(4))
        bounds = (float(np.min(e)), float(np.min(n)), float(np.max(e)), float(np.max(n)))
    out = []
    for xy in _roundabout_footprints(_roads_list_enu(frame, feats_list, urban_fn, widths, bounds, quick)):
        la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], np.zeros(len(xy)))
        out.append(np.column_stack([np.asarray(lo, np.float64), np.asarray(la, np.float64)]))
    return out


def _fill_island_photos(rgb, polys):
    """rgb with each roundabout footprint (pixel polygons, row 0 north) filled: the median of its greener photo pixels
    (LAWN_GREEN) pulled ISLAND_LAWN_SHARE toward ISLAND_LAWN, else ISLAND_GRASS. Covers the old through-road scar;
    carriageways paint over the ring afterwards. A footprint the photo shows paved (under ISLAND_MIN_GREEN of it green)
    is left as it is. (photo_roads' island step, earthfast paint_photo's, on pixel polygons: a square of the photo's
    width.)"""
    if not polys:
        return rgb
    import paintlist
    rgb = np.ascontiguousarray(rgb, np.uint8)
    w = rgb.shape[1]
    rings = [np.c_[np.asarray(p, np.float64)[:, 0], w - np.asarray(p, np.float64)[:, 1]] for p in polys if len(p)]
    return fast._ef.paint_photo(rgb, 0.0, 0.0, float(w), paintlist.style(), islands=paintlist._polys(rings),
                                has_roads=True)


def photo_roads(rgb, frame, x0, y0, size, feats_list, urban_fn=None, widths=None, simple=False):
    """The photo rgb (H x W x 3, row 0 = north, covering [x0, x0 + size] x [y0, y0 + size] of frame) with the
    carriageways of feats_list (road Features: roads.road_specs widths, ground parts only) painted in, antialiased, in
    the photo's own tone (PHOTO_ROAD_RGBA, PHOTO_ROAD_TONE). Roundabout footprints are filled with grass first so the
    photo's old through-road scar does not show (_fill_island_photos); carriageways paint over the ring, then the
    rounded corners (roadcorners.py: curbless junctions and the curb returns' fills) in the tone of the painted road
    around each (the paint's corner follows the curb's arc). simple: the carriageways alone (a stand-in photo, shown a
    second or two at speed: the junctions' corners were 1.3 s of its 2 s). Pure (a new array): paintlist.py, one
    native call (earthfast paint_photo) from the cells' paint lists."""
    import paintlist
    return paintlist.paint(rgb, frame, x0, y0, size, feats_list, (), urban_fn, widths, simple=simple, steps={"roads"})


def corner_pads(frame, x0, y0, size, feats_list, urban_fn=None, widths=None):
    """The rounded corners (roadcorners.pads: curbless; roadcorners.curb_pads: the curb returns' fills) that may reach a
    photo square [x0, x0 + size]² of frame, their arcs grown by PHOTO_ROAD_EDGE_M as the roads' paint (a few metres of
    margin: the bounds are rounded out anyway)."""
    import roadcorners
    if not feats_list:
        return []
    bounds = (x0 - 4.0, y0 - 4.0, x0 + size + 4.0, y0 + size + 4.0)
    return (roadcorners.pads(feats_list, urban_fn, widths, frame, bounds=bounds, grow=PHOTO_ROAD_EDGE_M)
            + roadcorners.curb_pads(feats_list, urban_fn, widths, frame, bounds=bounds, grow=PHOTO_ROAD_EDGE_M))


PHOTO_ROADS_PENDING = ("surface_roads",)


def _square_roads(frame, x0, y0, size, surface, pending=None):
    """The road Features of surface's cached cells around [x0, x0 + size]² of frame (never waits)."""
    la, lo = _square_pts(frame, x0, y0, size)
    feats, complete = surface.roads(la, lo)
    if not complete and pending is not None:
        # (PR #505: a photo painted before its roads' cells were cached is rendered again once they are,
        # earthd.Server.base_ready. Everywhere, not only with the European road details on: without it a block's
        # photo made on a fast first visit kept the raw aerial over its roads for good, the forest canopy over a
        # mountain road read as grass and gravel once the stand-in's painted asphalt was swapped out (Discord
        # 2026-10-26 .. 11-12: "90% of mountain roads in japan are just 100% gravel/grass", Myanmar, China, the
        # Pacific Northwest; "it changes the entire road, even the parts that were asphalt"))
        pending.add(PHOTO_ROADS_PENDING)
    return feats


def enlarge(rgb, px):
    """The photo rgb (h x w x 3 uint8) at px x px (a plain bilinear resize; as it was at that size already), so what
    is painted into it after (roads, pads, rock) is drawn at the finer texel."""
    rgb = np.asarray(rgb, np.uint8)
    if rgb.shape[0] == px and rgb.shape[1] == px:
        return rgb
    if rgb.shape[0] != rgb.shape[1]:
        # Pillow 13 can do the vertical pass first on rectangular inputs; older Pillow rounded horizontally first.
        return np.asarray(Image.fromarray(rgb, "RGB").resize((px, px), Image.BILINEAR), np.uint8)
    fast.require(559, "photo_resize")
    return fast._ef.photo_resize(rgb, px)


def _square_pts(frame, x0, y0, size):
    gx = x0 + np.array([0.0, size, 0.0, size, size / 2])
    gy = y0 + np.array([0.0, 0.0, size, size, size / 2])
    la, lo, _ = frame.enu_to_geodetic(gx, gy, np.zeros(5))
    return np.asarray(la), np.asarray(lo)


def _square_lots(frame, x0, y0, size, surface):
    """The infrastructure and land-use Features around a photo square (Surface.lots; never waits)."""
    if surface is None or not hasattr(surface, "lots"):
        return []
    la, lo = _square_pts(frame, x0, y0, size)
    return surface.lots(la, lo)


# Golf playing surfaces (Overture land_use class, subtype golf: OSM golf=*). Painted under the roads and the
# lots, so a cart path and a car park keep their own surface. Tees and a driving range use the fairway texture.
# A class that is not a golf subtype (a military bunker) is left alone. These materials are absent from
# groundcover.lua, so no 3D grass grows on them.
GOLF_ROUGH_CLASSES = ("rough",)
GOLF_FAIRWAY_CLASSES = ("fairway", "tee", "driving_range")
GOLF_GREEN_CLASSES = ("green",)
GOLF_BUNKER_CLASSES = ("bunker",)
GOLF_SUBTYPES = ("", "golf")
GOLF_LAYERS = (
    (GOLF_ROUGH_CLASSES, GOLF_ROUGH),
    (GOLF_FAIRWAY_CLASSES, GOLF_FAIRWAY),
    (GOLF_GREEN_CLASSES, GOLF_GREEN),
    (GOLF_BUNKER_CLASSES, GOLF_BUNKER),
)
# (r, g, b, opacity) painted into the ground photo, mesh mode's visible ground. Later rows cover earlier ones.
GOLF_PHOTO = (
    (GOLF_ROUGH_CLASSES, (70, 104, 48, 0.70)),
    (GOLF_FAIRWAY_CLASSES, (78, 102, 64, 0.42)),
    (GOLF_GREEN_CLASSES, (68, 112, 70, 0.48)),
    (GOLF_BUNKER_CLASSES, (214, 196, 148, 0.94)),
)


def _text_col(feats, name):
    """Attribute `name` as lower-case strings, or None when the column is absent."""
    a = feats.attrs.get(name)
    if a is None:
        return None
    return np.array([str(v or "").strip().lower() for v in a], dtype=object)


def _golf_mask(feats, classes):
    """True for polygons of these land-use classes whose subtype is golf (or unset)."""
    cls = _text_col(feats, "class")
    if cls is None:
        return None
    sub = _text_col(feats, "subtype")
    if sub is None:
        sub = np.full(len(cls), "", dtype=object)
    return np.isin(cls, classes) & np.isin(sub, GOLF_SUBTYPES)


def _golf_rings(feats_list, classes):
    """Outer rings (lon, lat) of the golf polygons of these classes."""
    rings = []
    for feats in feats_list or ():
        if feats is None or len(feats) == 0:
            continue
        sel = _golf_mask(feats, classes)
        if sel is None:
            continue
        for i in np.flatnonzero(sel & (np.asarray(feats.kind) == 3)):
            for part in feats.parts(int(i)):
                if not part or len(part[0]) < 3:
                    continue
                rings.append(np.asarray(part[0], np.float64))
    return rings


def paint_golf(idx, lat, lon, feats_list):
    """idx with rough, then fairway (tees and the driving range too), then greens, then bunkers.
    A later layer covers an earlier one. Pure."""
    cols = {}                           # (each Features' class / subtype read once, not per layer: every block)

    def mask(feats, classes):
        k = id(feats)
        if k not in cols:
            cls = _text_col(feats, "class")
            sub = _text_col(feats, "subtype") if cls is not None else None
            golf = None if cls is None else np.isin(cls, sum((c for c, _ in GOLF_LAYERS), ())) & (
                np.isin(sub, GOLF_SUBTYPES) if sub is not None else True)
            cols[k] = (cls, golf)
        cls, golf = cols[k]
        if cls is None or not golf.any():
            return None
        return golf & np.isin(cls, classes)

    for classes, material in GOLF_LAYERS:
        idx = _paint(idx, lat, lon, feats_list, lambda feats, c=classes: mask(feats, c), material)
    return idx


def photo_golf(rgb, frame, x0, y0, size, feats_list):
    """The photo with golf surfaces tinted (GOLF_PHOTO: each layer's polygons drawn as PIL's, blended at its opacity),
    under the lots and the carriageways. Pure: rgb is not changed (paintlist.py: earthfast paint_photo's golf)."""
    if rgb is None or size <= 0 or not feats_list:
        return rgb
    h, w = rgb.shape[:2]
    if h == 0 or w == 0:
        return rgb
    import paintlist
    return paintlist.paint(rgb, frame, x0, y0, size, (), feats_list, steps={"golf"})


@profile_step('Photo road paint')
def _photo_pavement(surface, frame, x0, y0, size, widths, w, h, pending=None):
    import roadsurf3
    if not roadsurf3.ON or not hasattr(surface, "md"):
        return None
    geom = roadsurf3.paint_geometry(surface, frame, (x0, y0, x0 + size, y0 + size), widths, pending)
    if geom is None:
        return None
    xy = geom[0]
    px = np.c_[(xy[:, 0] - x0) * (w / size), (y0 + size - xy[:, 1]) * (h / size)]
    return roadsurf3.paint_coverage(geom, px, w, h, True)


def far_photo_roads(size, px):
    """Whether the road paint can change this far tile's guttered texture."""
    import imagery
    return roadsmod.ROADS_IN_GROUND and imagery.gutter_square(0, 0, size, px)[2] / px <= PHOTO_ROADS_MAX_TEXEL


def paint_square(rgb, frame, x0, y0, size, surface, widths=None, simple=False, pending=None, pads=None):
    """photo_roads for a ground photo over [x0, x0 + size]² of frame with the roads of surface's cached cells (a
    Surface; never waits); as it was when its texels are coarser than PHOTO_ROADS_MAX_TEXEL or no cell is cached.
    Crop rows are painted first (photo_fields: dirt furrows, the photo left between them; a dirt road is left bare,
    since its paint is translucent), golf surfaces (photo_golf), then parking lots, gas-station pads, then the
    carriageways over them: in one native call from the cells' paint lists (paintlist.py, earthfast 295), made once
    per set of cells, not again for every square.
    simple: the carriageways alone (a stand-in photo). pads: the gas station pads [(lat, lon)] (the server's, handed
    to a far-tile process with the square); None: the surface's own (_square_pads)."""
    h, w = rgb.shape[:2]
    lots = None
    if not simple and surface is not None and size / max(w, 1) <= PHOTO_ROADS_MAX_TEXEL:
        lots = _square_lots(frame, x0, y0, size, surface)
        # an airport's aprons, taxiways and runways, flat (photo_airfield), first: the native layers paint the lots and
        # the carriageways after it (upstream's 1.10 call painted the car parks only, so the airfield was left the bare
        # photo, shadows and all: the user, 2026-11-17)
        rgb = photo_airfield(rgb, frame, x0, y0, size, lots)
    layers = square_paint_layers(frame, x0, y0, size, w, h, surface, widths, simple, pending, pads, lots=lots)
    return rgb if layers is None else layers.paint(np.asarray(rgb, np.uint8))


def square_paint_layers(frame, x0, y0, size, w, h, surface, widths=None, simple=False, pending=None, pads=None,
                        lots=None):
    """Native paint inputs for the square, or None when there is nothing to paint. lots: _square_lots' when the caller
    has them (paint_square). The airfield (photo_airfield) is the caller's: paint_square paints it into the photo first;
    a far tile's photo finished natively (imagery.FarPhoto) goes without it."""
    if surface is None or size / max(w, 1) > PHOTO_ROADS_MAX_TEXEL:
        return None
    import paintlist
    roads = _square_roads(frame, x0, y0, size, surface, pending)
    if not simple:          # (simple, a stand-in's: the carriageways alone, photo_roads)
        if lots is None:
            lots = _square_lots(frame, x0, y0, size, surface)
        if pads is None:
            pads = _square_pads(frame, x0, y0, size, surface)
    if simple and not roads:
        return None
    pavement = _photo_pavement(surface, frame, x0, y0, size, widths, w, h, pending) if roads else None
    return paintlist.prepare(frame, x0, y0, size, roads, lots, getattr(surface, "urban", None), widths,
                           pads or (), simple=simple, pavement=pavement)


def unghost_square(rgb, frame, x0, y0, size, surface, widths=None):
    """photo_ghosts for a ground photo over [x0, x0 + size]² of frame with the roads of surface's cached cells (never
    waits; as paint_square), at the photo's own resolution, before it is enlarged and the roads painted in."""
    if surface is None or size / max(rgb.shape[1], 1) > PHOTO_ROADS_MAX_TEXEL:
        return rgb
    feats = _square_roads(frame, x0, y0, size, surface)
    if not feats:
        return rgb
    return photo_ghosts(rgb, frame, x0, y0, size, feats, surface.urban, widths)


class PadsShort(Exception):
    """Surface.fuel_pads(strict=True): extra_pads (the runways) failed; rings: the pads collected before it (gas
    stations, bus yards), painted by the far-tile process with the render not kept (earthd.Server.tile_pads)."""

    def __init__(self, rings):
        super().__init__("extra pads failed")
        self.rings = rings


def pads_key(pads):
    """The far texture keys' part for a far tile's pad snapshot (earthd.Server.tile_pads: [(lat, lon)] rings, None,
    or blockworker's PADS_SHORT forms): a hash of the set of rings, canonical: each ring's little-endian float64
    bytes, sorted (the painters union the rings, so their order changes no texel, and the order the pads come in is
    the dict's: a station published again moves to the end; Codex r276a P2c), the same on every platform. None and
    [] are one constant: nothing painted either way (and the bulk restore's spec, farrestore, carries no pads: its
    batch leaves out the tiles with pads now, earthd.Server.restore_far). blockworker._far_tile_key,
    earthd.Server.tex_key (tq276)."""
    import hashlib
    h = hashlib.sha256(b"pads2")
    rings = pads or ()
    if isinstance(pads, str):           # (PADS_SHORT: painted without them, not kept)
        h.update(b"|short:" + pads.encode())
        rings = ()
    elif isinstance(pads, tuple) and pads and isinstance(pads[0], str):     # ((PADS_SHORT, rings): the runways short)
        h.update(b"|short:" + pads[0].encode())
        rings = pads[1] or ()
    parts = sorted(np.ascontiguousarray(la, "<f8").tobytes() + b";" + np.ascontiguousarray(lo, "<f8").tobytes()
                   for la, lo in rings)
    for b in parts:
        h.update(b"|%d|" % len(b) + b)
    return h.hexdigest()


def _square_pads(frame, x0, y0, size, surface, strict=False):
    """The gas station pads (Surface.fuel_pads) of the cells around [x0, x0 + size]² of frame (never waits; strict:
    the runways failing raises PadsShort with the others)."""
    if not (getattr(surface, "gas_pads", False) or getattr(surface, "bus_pads", False)) \
            and getattr(surface, "extra_pads", None) is None:
        return []
    gx = x0 + np.array([0.0, size, 0.0, size, size / 2])
    gy = y0 + np.array([0.0, 0.0, size, size, size / 2])
    la, lo, _ = frame.enu_to_geodetic(gx, gy, np.zeros(5))
    return surface.fuel_pads(np.asarray(la), np.asarray(lo), strict=True) if strict else \
        surface.fuel_pads(np.asarray(la), np.asarray(lo))


# The near tiles' asphalt (mesh near-visual mode, where the tiles are the ground seen): a mask of the built
# carriageways (paved, cobble) beside the tile's texture, far_<a>_<key>_road.dds (road_mask_name), finer than the photo
# (farfield.NEAR_MASK_PX; the GPU has room, the CPU less, the user 2026-10-22); the mod's material gives the masked
# part a second layer of the stock asphalt (its colour, grain and bumps, world-locked; satmat.lua), the rest the photo.
ROAD_MASK_MAX_TEXEL = 1.0       # m per texel of the mask
ROAD_MASK_KINDS = ("paved", "cobble", "concrete")


def road_mask_name(texture):
    """The road mask file beside a far tile's texture, one per texture revision (far_<a>_<key>[_r<n>].dds ->
    far_<a>_<key>[_r<n>]_road.dds; the mod's satmat.maskOf). Each revision's own: a texture rendered again
    (Server._retexture) has its own pad snapshot and road mask, and the engine caches textures by path, so a mask
    shared by the revisions showed the earlier one's (Codex r276a P1)."""
    return texture[:-4] + "_road.dds" if texture.endswith(".dds") else texture + "_road.dds"


def put_road_mask(texture_path, mask):
    """The one writer of a far texture's road mask file (road_mask_name(texture_path)), called by every render or
    revisit-cache placement of that texture before the texture itself: the file is then always this texture's mask
    or absent, never an earlier render's (the mod and the revisit keeps go by the file: satmat.maskOf; Codex r276a
    P1). mask: a (px, px) uint8 coverage array (written, atomically), a kept file (revisit.Side: placed,
    hard-linked) or None (no mask: an earlier one removed). The mask path when one is there now, else None: what
    the caller's keep records (never a check of the file afterwards). earthd.Server.write_road_mask / make_tile /
    the piece memo, blockworker.far_tile / _far_tile_ (tq276)."""
    path = road_mask_name(texture_path)
    if mask is None:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return None
    import revisit
    if isinstance(mask, (revisit.Side, bytes)):    # (a kept file; the piece memo's copy of a sibling's bytes)
        revisit.place(mask, path)
    else:
        import imagery as imagerymod
        imagerymod.write_dds(path, np.repeat(np.asarray(mask)[..., None], 3, axis=2))
    return path


def road_mask(frame, x0, y0, size, px, surface, widths=None, corners=True, pads=None):
    """The built carriageways' coverage (px x px uint8, 255 on the road, antialiased) of a tile photo's square
    [x0, x0 + size]² (its gutter included: the mask lines up with it on UV0), or None (texels coarser than
    ROAD_MASK_MAX_TEXEL, no roads, no cell cached). corners: with the junctions' curb corners (corner_pads: 60 % of
    a city block's mask time; the generated ground's regions go without them, genground.py). pads: the gas station
    pads [(lat, lon)] drawn (a far tile's snapshot, earthd.Server.tile_pads, the one its texture and keys have);
    None: the surface's own (_square_pads)."""
    if surface is None or size / max(px, 1) > ROAD_MASK_MAX_TEXEL:
        return None
    pads = pads_mask(frame, x0, y0, size, px, _square_pads(frame, x0, y0, size, surface) if pads is None else pads)
    lots = lots_mask(frame, x0, y0, size, px, _square_lots(frame, x0, y0, size, surface))
    feats = _square_roads(frame, x0, y0, size, surface)
    pavement = _photo_pavement(surface, frame, x0, y0, size, widths, px, px) if feats else None
    got = _road_segments(frame, x0, y0, size, px, px, feats, surface.urban, widths, omit_v3=pavement is not None) if feats else None
    corners = corners_mask(frame, x0, y0, size, px, corner_pads(frame, x0, y0, size, feats, surface.urban, widths)) \
        if feats and corners else None
    out = None
    if got is not None:
        colors = np.array([(255.0, 255.0, 255.0, 1.0 if k in ROAD_MASK_KINDS else 0.0) for k in PHOTO_ROAD_RGBA],
                          np.float32)
        out = fast._ef.paint_lines(np.zeros((px, px, 3), np.uint8), *got, colors)[..., 0]
    pavement_mask = None if pavement is None else np.minimum(pavement.sum(axis=0, dtype=np.uint16), 255).astype(np.uint8)
    for extra in (pads, lots, corners, pavement_mask):
        if extra is not None:
            out = extra if out is None else np.maximum(out, extra)
    return None if out is None or not out.any() else out


# A road without sidewalks gets a verge of VERGE_M a side painted bare where the ground would carry grass or shrubs:
# the ground cover goes by the layer samples (2 m then, 1 m since 2026-11-01), and tufts stood on the asphalt along its
# edges in many places (the user, 2026-10-20: "grass on the road")
VERGE_M = 1.0 + 0.5 * heightmap.SQUARE     # (1.5 m at 1 m squares, 2 m at 2 m)
VERGE_FROM = (GRASS, LAWN, DUSTY, FOREST, DRYGRASS, BUSH)
VERGE = DIRT
AISLE_STALLS_M = 5.5        # a parking aisle's stall rows (parking.LOT_SPOT_D_M), painted with it
PARKING_CLASSES = {"parking"}     # Overture infrastructure (transit) polygons drawn as asphalt: no grass on a lot
# Squares and pedestrian areas (Overture land_use subtype "pedestrian": Mexico City's Zocalo read as bare dirt,
# 2026-10-15): paving, under the parking lots and the roads drawn over them
PLAZA_CLASSES = {"pedestrian", "plaza"}
# Substations' yards (Overture infrastructure class substation; powerlines.py fills them with switchgear): crushed
# stone, as West Coast USA's yard (the gravel layer), 2026-10-26
YARD_CLASSES = {"substation"}
# Crop rows (Overture land_use class farmland). The physics is one dirt polygon — a striped 2 m grid would rumble —
# and the photo draws the furrows (photo_fields), under the lots and the carriageways.
FARM_CLASSES = {"farmland"}
FARM_ROW_M = 4.0            # metres from one furrow to the next, across the field's long axis
FARM_FURROW_M = 2.3
FARM_SOIL = (92.0, 68.0, 42.0)
FARM_MIX = 0.62             # how far a furrow pixel moves from the photo toward bare soil
FARM_ROAD_CLEAR_M = 4.0     # furrows stop this far short of a dirt road's edge


def paint_fields(idx, lat, lon, feats_list):
    """idx with farmland polygons drawn as crop soil (the whole field: the furrows are only in the photo). Pure."""
    return _paint(idx, lat, lon, feats_list, _farmland, CROP)


def paint_grass(idx, lat, lon, feats_list):
    """Mapped lawns and grassy areas before roads, paved lots and footways."""
    import europewalks

    if not europewalks.enabled() or europewalks.country_for(float(lon[lon.shape[0] // 2, lon.shape[1] // 2]),
                                                          float(lat[lat.shape[0] // 2, lat.shape[1] // 2])) is None:
        return idx

    def select(feats):
        cls = feats.attrs.get("class")
        mat = feats.attrs.get("surface")
        grass = np.isin(cls, ("grass", "grassland", "meadow", "village_green", "lawn")) if cls is not None else False
        return grass | np.isin(mat, ("grass", "grass_paver")) if mat is not None else grass

    grass = _paint(idx, lat, lon, feats_list, select, GRASS)
    if grass is not idx:
        keep = np.isin(idx, (MUD, ROCK, SNOW))
        grass[keep] = idx[keep]
    return grass


def paint_lots(idx, lat, lon, feats_list, us_looks=None):
    """idx with the squares and pedestrian areas (land_use polygons of subtype "pedestrian") of feats_list painted
    (paint_plazas), then the parking lots (polygons of class "parking") as asphalt (Lancaster County's photos: the
    grass layer's ground cover grew on lots), the substations' yards as gravel, and the airports' aprons and taxiways
    as asphalt (aeroways.pads, paint_pads; GitHub #607). Pure given us_looks."""
    idx = paint_plazas(idx, lat, lon, feats_list, us_looks)
    idx = _paint(idx, lat, lon, feats_list, _yards, LOOSE)
    idx = _paint(idx, lat, lon, feats_list, _parking, ASPHALT)
    idx = paint_airfield_fill(idx, lat, lon, feats_list)
    return paint_pads(idx, lat, lon, aeroways.pads(feats_list))


class _LocalFrame:
    """A flat east / north frame (m) about (lat0, lon0): geodetic_to_enu for _pads_px on a block's lat / lon grid."""

    def __init__(self, lat0, lon0):
        self.lat0, self.lon0 = float(lat0), float(lon0)
        self.kx = M_PER_DEG * dmath.cos(math.radians(self.lat0))

    def geodetic_to_enu(self, lat, lon, h=None):
        return ((np.asarray(lon, np.float64) - self.lon0) * self.kx, (np.asarray(lat, np.float64) - self.lat0) * M_PER_DEG,
                None)


def paint_airfield_fill(idx, lat, lon, feats_list):
    """idx with the paving the map leaves out round an airport's aprons and taxiways (_airfield_fill: the photo's fill)
    drawn in as asphalt, the photo's apron paint's own layer: its ground layer's detail read as gravel beside the drawn
    concrete (the user, 2026-11-29: "it has like a gravel kind of texture that is clearly different from the other drawn
    concrete"). The taxiways' shoulders everywhere; the closed gaps not over grass or a lawn (the land cover's own: the
    photo's green, which its paint leaves out, has no say here). Pure."""
    if not feats_list or min(np.shape(idx)) < 1:
        return idx
    aprons = aeroways.aprons(feats_list)
    if not aprons and not aeroways.shoulders(feats_list):
        return idx
    lat = np.asarray(lat, np.float64)
    lon = np.asarray(lon, np.float64)
    frame = _LocalFrame(float(lat.mean()), float(lon.mean()))
    e, n, _ = frame.geodetic_to_enu(lat, lon)
    res = FILL_RES_M / 2.0
    x0, y0 = float(e.min()) - res, float(n.min()) - res
    size = max(float(e.max()) - x0, float(n.max()) - y0) + res
    px = int(math.ceil(size / res))
    c = np.clip(((e - x0) * (px / size)).astype(np.int64), 0, px - 1)
    r = np.clip(((y0 + size - n) * (px / size)).astype(np.int64), 0, px - 1)
    fill = _airfield_fill(frame, x0, y0, size, px, px, feats_list, aprons, aeroways.ways(feats_list))
    if fill is None:
        return idx
    hit = fill[r, c] >= 0.5
    sh = aeroways.shoulders(feats_list)
    cov_s = _pads_px(frame, x0, y0, size, px, px, sh) if sh else None
    shoulder = np.zeros_like(hit) if cov_s is None else cov_s[r, c] >= 0.5
    hit &= shoulder | ~np.isin(idx, (GRASS, LAWN))
    if not hit.any():
        return idx
    out = np.array(idx, copy=True)
    out[hit] = ASPHALT
    return out


# The squares' layers by their look (plazas.paving's material): asphalt and concrete the asphalt layer, flat-topped
# pavers and red brick their own (in detail mode the block draws them: the squares' mesh is the mesh mode's), setts and
# cobbles the cobble layer
PLAZA_LAYER = {"road_asphalt_2lane": ASPHALT, "italy_cobblestone": COBBLE, "italy_sidewalk_tiles": PAVERS,
               "bne_sidewalk_brick": BRICK}


def paint_plazas(idx, lat, lon, feats_list, us_looks=None):
    """idx with the squares and pedestrian areas of feats_list painted by their mapped surface (plazas.paving,
    PLAZA_LAYER; a square's own paving material / colour tags first: plazas.tag_look), their holes (a fountain, a
    lawn) left as they were, a smaller square over a larger one; unpaved
    ones (sand, gravel, grass) left to the land cover. A US square mapped paving_stones or nothing: us_looks(outer
    rings lon/lat) -> looks (plazas.us_looks: red brick where the photo shows it), None: plazas.US_UNREAD_BRICK's.
    Pure given us_looks."""
    import plazas
    import streetfront
    h, w = idx.shape
    to_px = grid_affine(lat, lon)
    items = []                          # (area px, outer ring lon/lat, holes, look)
    for feats in feats_list:
        if feats is None or len(feats) == 0:
            continue
        sel = _plazas(feats)
        if sel is None:
            continue
        sf = feats.attrs.get("surface")
        for i in np.flatnonzero(sel & (feats.kind == 3)):
            sv = str(sf[i]).strip().lower() if sf is not None and sf[i] is not None else ""
            for part in feats.parts(i):
                if not part or len(part[0]) < 3:
                    continue
                ring = np.asarray(part[0], np.float64)
                c, r = to_px(ring[:, 0], ring[:, 1])
                if c.max() < 0 or c.min() > w or r.max() < 0 or r.min() > h:
                    continue
                look = plazas.paving(sv or None, float(ring[:, 1].mean()), float(ring[:, 0].mean()))
                if look is None:
                    continue
                if look == plazas.US_AMBIGUOUS or sv in ("paving_stones", ""):    # (its own tags first: tag_look)
                    look = plazas.tag_look(streetfront.tags_of(feats, i)) or look
                area = 0.5 * abs(float(dnp.dot(c, np.roll(r, 1)) - dnp.dot(r, np.roll(c, 1))))
                items.append((area, ring, part[1:], look))
    if not items:
        return idx
    amb = [k for k, it in enumerate(items) if it[3] == plazas.US_AMBIGUOUS]
    if amb:
        looks = us_looks([items[k][1] for k in amb]) if us_looks is not None else None
        for j, k in enumerate(amb):
            look = looks[j] if looks is not None and j < len(looks) else plazas.us_looks([None], None)[0]
            items[k] = items[k][:3] + (look,)
    im = Image.new("L", (w, h), 255)    # (255: not a square)
    draw = ImageDraw.Draw(im)
    for _, ring, holes, look in sorted(items, key=lambda it: -it[0]):     # (the larger first: a smaller one over it)
        c, r = to_px(ring[:, 0], ring[:, 1])
        draw.polygon(list(zip(c.tolist(), r.tolist())), fill=int(PLAZA_LAYER.get(look[0], ASPHALT)))
        for hole in holes:
            hole = np.asarray(hole, np.float64)
            if len(hole) >= 3:
                hc, hr = to_px(hole[:, 0], hole[:, 1])
                draw.polygon(list(zip(hc.tolist(), hr.tolist())), fill=255)
    lay = np.asarray(im)
    if (lay == 255).all():
        return idx
    out = idx.copy()
    m = lay != 255
    out[m] = lay[m]
    return out


# Gas station forecourts (gasstations.forecourt_pad: Surface.fuel_pads, from the road tiles), asphalt in the ground
# models, the photo (the paved roads' colour, under the roads) and the near tiles' asphalt mask
FUEL_PAD_STATIONS = 4096        # stations' pads kept (a few small rings each)
FRONTAGE_PAD_TILES = 512
FRONTAGE_PAD_PREFIX = "frontage:"
FRONTAGE_GRASS_PREFIX = FRONTAGE_PAD_PREFIX + "grass:"


def paint_pads(idx, lat, lon, pads):
    """idx with the pads [(lat (k,), lon (k,))] drawn in as asphalt. Pure."""
    if not pads:
        return idx
    h, w = idx.shape
    to_px = grid_affine(lat, lon)
    im = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(im)
    for la, lo in pads:
        c, r = to_px(np.asarray(lo), np.asarray(la))
        if c.max() < 0 or c.min() > w or r.max() < 0 or r.min() > h:
            continue
        draw.polygon(list(zip(c.tolist(), r.tolist())), fill=255)
    out = idx.copy()
    out[np.asarray(im) > 0] = ASPHALT
    return out


def paint_frontage_pads(idx, lat, lon, pads, material=ASPHALT):
    """Select the terrain squares whose centres are inside an apron or a photographed lawn."""
    import polygon

    if not pads:
        return idx
    h, w = idx.shape
    to_px = grid_affine(lat, lon)
    out = idx.copy()
    for la, lo in pads:
        xy = np.column_stack(to_px(lo, la)) - .5
        x0, y0 = np.maximum(np.ceil(xy.min(axis=0)).astype(int), [0, 0])
        x1, y1 = np.minimum(np.floor(xy.max(axis=0)).astype(int), [w - 1, h - 1])
        if x0 > x1 or y0 > y1:
            continue
        y, x = np.mgrid[y0:y1 + 1, x0:x1 + 1]
        hit = polygon.contains_points(xy, np.c_[x.ravel(), y.ravel()])
        y, x = y.ravel()[hit], x.ravel()[hit]
        if material == GRASS:
            keep = np.isin(out[y, x], (DIRT, LAWN, DUSTY, FOREST, DRYGRASS, CROP, BUSH))
            y, x = y[keep], x[keep]
        out[y, x] = material
    return out


def _pads_photo_px(frame, x0, y0, size, w, h, pads):
    """The pads as (cols, rows) rings in a w x h photo over [x0, x0 + size]² of frame (row 0 north): those that reach
    into it."""
    out = []
    for la, lo in pads:
        e, n, _ = frame.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(len(la)))
        c = (np.asarray(e, np.float64) - x0) * (w / size)
        r = (y0 + size - np.asarray(n, np.float64)) * (h / size)
        if c.max() < 0 or c.min() > w or r.max() < 0 or r.min() > h:
            continue
        out.append((np.ascontiguousarray(c), np.ascontiguousarray(r)))
    return out


def _pads_px(frame, x0, y0, size, w, h, pads):
    """A w x h coverage (float 0..1: the share of each pixel's 2 x 2 sub-pixel centres inside a pad) of the pads in a
    photo over [x0, x0 + size]² of frame (row 0 north), or None when none is in it (earthfast.pad_cover: PIL drew
    the whole 2x image over the lots' common box, most of a 4096 px block photo, 1.1 s of its 1.5 s of roads,
    2026-11-01)."""
    polys = _pads_photo_px(frame, x0, y0, size, w, h, pads) if pads else []
    if not polys:
        return None
    fast.require(140, "pad coverage")
    cov = fast._ef.pad_cover(int(h), int(w), polys)
    return None if cov is None else cov.astype(np.float32) / 4.0


def _windows_px(frame, x0, y0, size, w, h, pads):
    """Each pad's coverage in a w x h photo over [x0, x0 + size]² of frame (row 0 north) in its own small window: [(r0,
    c0, coverage (float 0..1, 2x supersampled edges))]. (The rounded corners lie all over a photo: one image over their
    common box was the whole photo, 0.15 s a 2048 px square.)"""
    k = 2
    px_m = w * k / size
    out = []
    for la, lo in pads:
        e, n, _ = frame.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(len(la)))
        c = (np.asarray(e) - x0) * px_m
        r = (y0 + size - np.asarray(n)) * px_m
        c0 = max(0, int(c.min()) // k * k)
        r0 = max(0, int(r.min()) // k * k)
        c1 = min(w * k, -(-int(c.max() + 1) // k) * k)
        r1 = min(h * k, -(-int(r.max() + 1) // k) * k)
        if c1 <= c0 or r1 <= r0:
            continue
        im = Image.new("L", (c1 - c0, r1 - r0), 0)
        ImageDraw.Draw(im).polygon(list(zip((c - c0).tolist(), (r - r0).tolist())), fill=255)
        sub = np.asarray(im, np.float32).reshape((r1 - r0) // k, k, (c1 - c0) // k, k).mean(axis=(1, 3)) / 255.0
        out.append((r0 // k, c0 // k, sub))
    return out


def corners_mask(frame, x0, y0, size, px, pads):
    """pads_mask for the rounded junction corners (each in its own window): px x px uint8, or None."""
    out = None
    for r0, c0, a in _windows_px(frame, x0, y0, size, px, px, pads):
        if out is None:
            out = np.zeros((px, px), np.uint8)
        r1, c1 = r0 + a.shape[0], c0 + a.shape[1]
        out[r0:r1, c0:c1] = np.maximum(out[r0:r1, c0:c1], np.round(a * 255.0).astype(np.uint8))
    return out


def photo_pads(rgb, frame, x0, y0, size, pads, off_green=False):
    """The photo rgb (H x W x 3, row 0 north, over [x0, x0 + size]² of frame) with the pads painted as the paved roads
    (PHOTO_ROAD_RGBA, their 2 x 2 sub-pixel coverage, in the photo's own pavement tone under them: earthfast's
    paint_cover_toned toning, PHOTO_ROAD_TONE; the user, 2026-11-11: "utiluze and revfine this method of texturing the
    ground more"). off_green: not over the grass the photo shows (_off_green: an airport's pads, its own coverage and
    earthfast.paint_cover_toned). Pure (paintlist.py: earthfast paint_photo's pads)."""
    if not pads:
        return rgb
    if not off_green:
        import paintlist
        return paintlist.paint(rgb, frame, x0, y0, size, (), (), pads=pads, steps={"pads"})
    h, w = rgb.shape[:2]
    cov = _pads_px(frame, x0, y0, size, w, h, pads)
    if cov is None:
        return rgb
    cov = _off_green(rgb, cov)
    fast.require(231, "pads in the photo's own tone (its 9-value tone row)")
    radius = max(1, int(round(PHOTO_TONE_RADIUS_M * w / size)))
    return fast._ef.paint_cover_toned(np.ascontiguousarray(rgb, np.uint8), np.ascontiguousarray(cov, np.float32),
                                      np.array(PHOTO_ROAD_RGBA["paved"], np.float32),
                                      np.array(PHOTO_ROAD_TONE["paved"], np.float32), radius,
                                      PHOTO_TONE_SAMPLE_LUMA, PHOTO_TONE_SAMPLE_SAT, PHOTO_TONE_GREEN)


def pads_mask(frame, x0, y0, size, px, pads):
    """The pads' coverage (px x px uint8, 255 inside) of a tile photo's square, or None (none in it)."""
    a = _pads_px(frame, x0, y0, size, px, px, pads)
    return None if a is None else np.round(a * 255.0).astype(np.uint8)


def parking_pads(feats_list):
    """The parking lots' outer rings alone as (lat, lon) pads (paintlist's lots: the airports' pads are painted after them,
    off the grass: photo_lots)."""
    return _parking_pads(feats_list)


def lot_pads(feats_list):
    """Parking-lot outer rings as (lat, lon) pads for the photo painters (class parking, not grass or gravel), and the
    airports' aprons and taxiways (aeroways.pads: a taxiway read as dirt, GitHub #607)."""
    return _parking_pads(feats_list) + aeroways.pads(feats_list)


def _parking_pads(feats_list):
    pads = []
    for feats in feats_list:
        if feats is None or len(feats) == 0:
            continue
        sel = _parking(feats)
        if sel is None:
            continue
        for i in np.flatnonzero(sel & (feats.kind == 3)):
            for part in feats.parts(i):
                if not part or len(part[0]) < 3:
                    continue
                ring = np.asarray(part[0], np.float64)
                pads.append((ring[:, 1], ring[:, 0]))
    return pads


# An airfield's paving in the photo (Brisbane's international apron, 2026-11-14: a taxiway across it a darker band with
# ragged edges, a pale haze past the paving onto the grass): a taxiway across an apron takes the apron's own colour
# (photo_airfield: one surface), and an apron or taxiway outline that overshoots the paving is not painted over the grass the
# photo shows (_off_green).
APRON_EVEN_MIN_PX = 40      # px: an apron needs this much of its own pavement outside its ways to give its colour
GREEN_EDGE = (0.25, 0.75)   # the share of green pixels round one (3 x 3) below which a pad pixel is painted whole, above which not at all


def _off_green(rgb, cov):
    """cov (h, w float 0..1) with the pixels where the photo is grass (green over red and blue by PHOTO_TONE_GREEN: the
    toner's own test of a green sample) taken out, softened over 3 x 3 pixels so the edge is not a pixel stair. Pure."""
    rows, cols = np.flatnonzero(cov.any(axis=1)), np.flatnonzero(cov.any(axis=0))
    if not len(rows) or not len(cols):
        return cov
    r0, r1, c0, c1 = max(rows[0] - 1, 0), rows[-1] + 2, max(cols[0] - 1, 0), cols[-1] + 2
    win = rgb[r0:r1, c0:c1].astype(np.int16)
    green = ((win[..., 1] > win[..., 0] + PHOTO_TONE_GREEN) & (win[..., 1] > win[..., 2] + PHOTO_TONE_GREEN)).astype(np.float32)
    p = np.pad(green, 1, mode="edge")
    near = sum(p[i:i + green.shape[0], j:j + green.shape[1]] for i in range(3) for j in range(3)) / 9.0
    keep = np.clip((GREEN_EDGE[1] - near) / (GREEN_EDGE[1] - GREEN_EDGE[0]), 0.0, 1.0)
    out = cov.copy()
    out[r0:r1, c0:c1] *= keep
    return out


# Stand stains on an airport's aprons: the photo's flat apron tone gets the dark soft strip of tyre and oil stains along each gate's
# stand centreline. Subtle (up to 9 % darker). (The slab joints' grid it also drew, a darker line every 7.5 m, is gone: the user,
# 2026-11-29, "can we veto the concrete expansion lines, they just look tacky".)
APRON_STAIN_DARKEN = 0.09   # the stand's stain, at its darkest
APRON_STAIN_W_M = 3.4       # m: the stain strip's width (soft edges)
APRON_STAIN_LEN_M = 42.0    # m: from the apron's edge along the stand's centreline
APRON_STAIN_START_M = 4.0
APRON_STAIN_NOISE_M = 3.0   # m: the stain's mottling (value noise) scale
APRON_DARKEN_MAX = 0.11     # the stains, overlapping
APRON_GATE_NEAR_M = 40.0    # a gate this near an apron's edge (or inside it) stains it
APRON_BAND_ROWS = 256


def _smooth(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def _gate_strips(rings, gates_en):
    """The stand centrelines [(ring index, p0 (2,), p1 (2,))] in metres: each gate within APRON_GATE_NEAR_M of an apron's
    edge (rings: [(e (k,), n (k,))]) stains that apron along the normal of the edge nearest it (the facade it parks nose-in
    to, parkedaircraft's way), from the edge on into the apron; a gate inside an apron, along the normal centred on it."""
    out = []
    for ge, gn in gates_en:
        best = None
        for ri, (e, n) in enumerate(rings):
            be, bn = np.roll(e, -1), np.roll(n, -1)
            de, dn = be - e, bn - n
            ll = np.maximum(de * de + dn * dn, 1e-9)
            t = np.clip(((ge - e) * de + (gn - n) * dn) / ll, 0.0, 1.0)
            qe, qn = e + t * de, n + t * dn
            d = dnp.hypot(qe - ge, qn - gn)
            d[ll < 1.0] = np.inf                                        # (a sliver of an edge has no normal)
            k = int(np.argmin(d))
            if not np.isfinite(d[k]) or (best is not None and d[k] >= best[0]):
                continue
            area = float(np.sum(e * bn - be * n))
            inward = np.array([-dn[k], de[k]]) / float(np.sqrt(ll[k])) * (1.0 if area > 0 else -1.0)
            best = (float(d[k]), ri, np.array([qe[k], qn[k]]), inward)
        if best is None or best[0] > APRON_GATE_NEAR_M:
            continue
        _d, ri, q, inward = best
        if float((ge - q[0]) * inward[0] + (gn - q[1]) * inward[1]) > 0.0:    # (a stand in the apron: through the gate)
            g = np.array([ge, gn])
            out.append((ri, g - inward * APRON_STAIN_LEN_M * 0.4, g + inward * APRON_STAIN_LEN_M * 0.6))
        else:
            out.append((ri, q + inward * APRON_STAIN_START_M, q + inward * (APRON_STAIN_START_M + APRON_STAIN_LEN_M)))
    return out


def _value_noise(x, y, seed):
    """Smooth value noise in [-1, 1] at points (x, y) in lattice units (earthfast.value_noises: each lattice corner's hash,
    smoothstep weights, bilinear): the apron stains' mottle (upstream's land-cover warp that shared it is gone)."""
    fast.require(139, "value noise")
    x = np.asarray(x, np.float64)
    y = np.asarray(y, np.float64)
    out = fast._ef.value_noises(np.ascontiguousarray(x.ravel()), np.ascontiguousarray(y.ravel()), [int(seed)])
    return out[0].reshape(x.shape)


def _stain_band(dark, p0, p1, e, n):
    """dark (a band's darkening, rows x cols) with one stand's stain added: a soft strip along p0 -> p1 (metres), fading in
    and out along it, mottled by value noise in world coordinates (every block draws the same). e, n: the band's columns'
    east and rows' north (m)."""
    d = p1 - p0
    length = float(dnp.hypot(d[0], d[1]))
    if length < 1.0:
        return dark
    d = d / length
    half = APRON_STAIN_W_M / 2.0
    ci = np.flatnonzero((e >= min(p0[0], p1[0]) - half) & (e <= max(p0[0], p1[0]) + half))
    ri = np.flatnonzero((n >= min(p0[1], p1[1]) - half) & (n <= max(p0[1], p1[1]) + half))
    if not len(ci) or not len(ri):
        return dark
    sl = np.ix_(ri, ci)
    ee, nn = np.broadcast_arrays(e[ci][None, :], n[ri][:, None])
    de, dn = ee - p0[0], nn - p0[1]
    along = de * d[0] + dn * d[1]
    across = np.abs(dn * d[0] - de * d[1])
    fall = (1.0 - _smooth(across / half)) * _smooth(along / 6.0) * _smooth((length - along) / 10.0)
    if not fall.any():
        return dark
    mottle = 0.75 + 0.25 * _value_noise(ee / APRON_STAIN_NOISE_M, nn / APRON_STAIN_NOISE_M, 7919)
    dark[sl] = np.maximum(dark[sl], (APRON_STAIN_DARKEN * fall * mottle).astype(np.float32))
    return dark


def _apron_slabs(rgb, frame, x0, y0, size, feats_list):
    """The photo with the stands' stains drawn on each apron (APRON_STAIN_*); rgb itself (the very object) when there is none
    to draw. Not over the grass the photo shows. Pure given the photo and the Features."""
    aprons = aeroways.aprons(feats_list)
    if not aprons:
        return rgb
    h, w = rgb.shape[:2]
    tx, ty = size / w, size / h
    rings = []
    for la, lo in aprons:
        e, n, _ = frame.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(len(la)))
        rings.append((np.asarray(e, np.float64), np.asarray(n, np.float64)))
    gates = aeroways.gates(feats_list)
    if not gates:
        return rgb
    ge, gn, _ = frame.geodetic_to_enu(np.array([g[0] for g in gates]), np.array([g[1] for g in gates]), np.zeros(len(gates)))
    strips = _gate_strips(rings, list(zip(np.asarray(ge, np.float64).tolist(), np.asarray(gn, np.float64).tolist())))
    out = None
    for ri, (e, n) in enumerate(rings):
        mine = [(p0, p1) for i, p0, p1 in strips if i == ri]
        if not mine:
            continue
        c, r = (e - x0) / tx, (y0 + size - n) / ty
        c0, c1 = max(0, int(math.floor(c.min()))), min(w, int(math.ceil(c.max())) + 1)
        r0, r1 = max(0, int(math.floor(r.min()))), min(h, int(math.ceil(r.max())) + 1)
        if c1 <= c0 or r1 <= r0:
            continue
        fast.require(140, "apron coverage")
        cov = fast._ef.pad_cover(int(r1 - r0), int(c1 - c0), [(np.ascontiguousarray(c - c0), np.ascontiguousarray(r - r0))])
        if cov is None or not cov.any():
            continue
        cov = cov.astype(np.float32) / 4.0
        east = x0 + (np.arange(c0, c1) + 0.5) * tx
        for b0 in range(r0, r1, APRON_BAND_ROWS):
            b1 = min(b0 + APRON_BAND_ROWS, r1)
            a = cov[b0 - r0:b1 - r0]
            if not a.any():
                continue
            north = y0 + size - (np.arange(b0, b1) + 0.5) * ty
            dark = np.zeros(a.shape, np.float32)
            for p0, p1 in mine:
                dark = _stain_band(dark, p0, p1, east, north)
            win = rgb[b0:b1, c0:c1]
            g = win.astype(np.int16)
            grass = (g[..., 1] > g[..., 0] + PHOTO_TONE_GREEN) & (g[..., 1] > g[..., 2] + PHOTO_TONE_GREEN)
            k = np.minimum(dark, APRON_DARKEN_MAX) * a * ~grass
            if not k.any():
                continue
            if out is None:
                out = rgb.copy()
            out[b0:b1, c0:c1] = np.round(win.astype(np.float32) * (1.0 - k)[..., None]).astype(np.uint8)
    return rgb if out is None else out


# Mown grass inside an airport's boundary (aeroways.boundaries): the ground there that is not paved and already reads as vegetation
# (green over red and blue) or dry grass (yellow-tan: red and green over blue, level with each other) keeps the photo's detail but is
# pulled INFIELD_SHARE toward one even mown green, whatever the season and the aerial's date made of it. Never where the paving is (the
# pads' coverage), nor on the blue of water, the grey of a roof or the red of bare soil (those read as neither).
INFIELD_GRASS = (96, 126, 66)   # the mown green the infield tends to
INFIELD_SHARE = 0.5
INFIELD_GREEN = 4               # green over red and over blue by at least this much: vegetation
INFIELD_DRY = (16, 10, 22)      # dry grass: red over blue by this, green over blue by this, red and green within this
INFIELD_LUMA = (40.0, 215.0)    # darker is shade or water, brighter sand or a roof
INFIELD_BAND_ROWS = 512


def _box3(a):
    p = np.pad(a, 1, mode="edge")
    return sum(p[i:i + a.shape[0], j:j + a.shape[1]] for i in range(3) for j in range(3)) / 9.0


def _infield_target(rgb):
    """The colour the infield tends to: the median of the tile's vegetation (every 8th pixel), INFIELD_GRASS where the
    tile has too little of it to say."""
    s = rgb[::8, ::8].astype(np.int16).reshape(-1, 3)
    sR, sG, sB = s[:, 0], s[:, 1], s[:, 2]
    sl = 0.299 * sR + 0.587 * sG + 0.114 * sB
    sv = (((sG >= sR + INFIELD_GREEN) & (sG >= sB + INFIELD_GREEN))
          | ((sR >= sB + INFIELD_DRY[0]) & (sG >= sB + INFIELD_DRY[1]) & (np.abs(sR - sG) <= INFIELD_DRY[2]))) \
        & (sl >= INFIELD_LUMA[0]) & (sl <= INFIELD_LUMA[1])
    return np.median(s[sv], axis=0).astype(np.float32) if sv.sum() >= 64 else np.array(INFIELD_GRASS, np.float32)


def _infield_grass(rgb, frame, x0, y0, size, feats_list, before=None):
    """The photo with the unpaved vegetation inside an airport's boundary pulled toward INFIELD_GRASS (see above). before:
    the photo before its paving was painted (photo_pads, the stand stains): no pixel that differs from it is touched (a
    pad's overshoot the photo's grass kept is not paving). rgb itself is not changed. Pure."""
    rings = aeroways.boundaries(feats_list)
    if not rings:
        return rgb
    h, w = rgb.shape[:2]
    inside = _pads_px(frame, x0, y0, size, w, h, rings)
    if inside is None:
        return rgb
    rows = np.flatnonzero(inside.any(axis=1))
    cols = np.flatnonzero(inside.any(axis=0))
    if not len(rows) or not len(cols):
        return rgb
    c0, c1 = int(cols[0]), int(cols[-1]) + 1
    # (the tile's own vegetation, its median, not one green: a fixed lawn green stood out against Los Angeles' dry
    # soil; INFIELD_GRASS only where the tile has too little of it to say)
    green = _infield_target(rgb)
    out = None
    for b0 in range(int(rows[0]), int(rows[-1]) + 1, INFIELD_BAND_ROWS):
        b1 = min(b0 + INFIELD_BAND_ROWS, int(rows[-1]) + 1)
        a0, a1 = max(b0 - 1, 0), min(b1 + 1, h)                        # (a row more each side for the 3 x 3 softening)
        win = rgb[a0:a1, c0:c1].astype(np.int16)
        R, G, B = win[..., 0], win[..., 1], win[..., 2]
        luma = 0.299 * R + 0.587 * G + 0.114 * B
        veg = (G >= R + INFIELD_GREEN) & (G >= B + INFIELD_GREEN)
        dry = (R >= B + INFIELD_DRY[0]) & (G >= B + INFIELD_DRY[1]) & (np.abs(R - G) <= INFIELD_DRY[2])
        m = ((veg | dry) & (luma >= INFIELD_LUMA[0]) & (luma <= INFIELD_LUMA[1])).astype(np.float32)
        soft = np.clip((_box3(m) - 0.3) / 0.4, 0.0, 1.0)               # (a lone pixel's class does not speckle the lawn)
        k = INFIELD_SHARE * soft[b0 - a0:b1 - a0] * inside[b0:b1, c0:c1]
        if before is not None:
            k = k * ~(rgb[b0:b1, c0:c1] != before[b0:b1, c0:c1]).any(axis=2)
        if not k.any():
            continue
        if out is None:
            out = rgb.copy()
        src = rgb[b0:b1, c0:c1].astype(np.float32)
        out[b0:b1, c0:c1] = np.clip(np.round(src + (green - src) * k[..., None]), 0, 255).astype(np.uint8)
    return rgb if out is None else out


# An airfield's paving in the ground photo is flat, one solid colour a surface (the user, 2026-11-17: "i can see shadows from
# the satellite on the pavement render, why are it and the runway no longer their solid colours"): the photo's aircraft and
# building shadows, stains and rubber must not show through (the paving here is not toned from the photo, unlike a road or a
# car park: paintlist's). Each apron, taxiway and runway is concrete (pale) or asphalt (a little darker than a road's, so the
# paving stands out from dry ground at dusk): by the map's surface tag where it has one, else by the median luma of its own
# pavement in the photo (outside the grass, and an apron's outside the ways, a way's outside the aprons), so Atlanta's pale
# concrete taxiways are not a dark band in their pale shoulders; a pad the photo has too little of to say takes the colour of
# the one it overlaps most (an apron: concrete, the usual). A taxiway across an apron takes the apron's colour (one
# surface). Not over the grass the photo shows (_off_green).
AIRFIELD_ASPHALT = (78, 78, 78)
AIRFIELD_CONCRETE = (172, 170, 164)     # = PHOTO_ROAD_RGBA["concrete"]
APRON_CONCRETE_LUMA = 125.0             # a pad whose photo pavement's median luma is at least this is concrete, else asphalt
AIRFIELD_CONCRETE_SURFACES = ("concrete", "concrete:plates", "concrete:lanes", "cement", "paving_stones")
AIRFIELD_ASPHALT_SURFACES = ("asphalt", "tarmac", "bitumen")
AIRFIELD_PAVED_CLASSES = (aeroways.APRON, aeroways.RUNWAY, aeroways.STOPWAY) + aeroways.WAYS


def _blend_solid(rgb, out, cov, colour, r0=0, c0=0):
    """out (a copy of rgb, made here when None) with colour laid over the window cov (float 0..1, its corner at row r0,
    column c0) at each pixel's coverage. Deterministic float32 arithmetic."""
    ys, xs = np.flatnonzero(cov.any(axis=1)), np.flatnonzero(cov.any(axis=0))
    if not len(ys) or not len(xs):
        return out
    if out is None:
        out = rgb.copy()
    ra, rb, ca, cb = r0 + int(ys[0]), r0 + int(ys[-1]) + 1, c0 + int(xs[0]), c0 + int(xs[-1]) + 1
    a = cov[ra - r0:rb - r0, ca - c0:cb - c0][..., None]
    sub = out[ra:rb, ca:cb].astype(np.float32)
    out[ra:rb, ca:cb] = np.clip(np.round(sub + (np.array(colour, np.float32) - sub) * a), 0, 255).astype(np.uint8)
    return out


def _tagged_surfaces(feats_list):
    """[(is_area, pts (k, 2) lon / lat, concrete, (lon min, lat min, lon max, lat max), runway)] of the airport's apron, taxiway
    and runway features that carry a surface tag of a concrete or an asphalt kind (the column's, else the tags'); runway: a
    runway or stopway's (only a runway's tag decides a runway pad's colour, and only the others' a taxiway's or an apron's)."""
    out = []
    for feats in feats_list:
        if feats is None or len(feats) == 0:
            continue
        sub, cls = feats.attrs.get("subtype"), feats.attrs.get("class")
        if sub is None or cls is None:
            continue
        sel = (np.asarray(sub).astype(str) == aeroways.SUBTYPE) & np.isin(np.asarray(cls).astype(str), AIRFIELD_PAVED_CLASSES)
        col = feats.attrs.get("surface")
        cls_s = np.asarray(cls).astype(str)
        for i in np.flatnonzero(sel):
            value = col[i] if col is not None else None
            if value is None or not str(value).strip():
                value = aeroways._tags(feats, i).get("surface")
            value = str(value or "").strip().lower()
            if value not in AIRFIELD_CONCRETE_SURFACES and value not in AIRFIELD_ASPHALT_SURFACES:
                continue
            for part in feats.parts(int(i)):
                for ring in part:
                    pts = np.asarray(ring, np.float64)
                    if len(pts) >= 2:
                        out.append((int(feats.kind[i]) == 3, pts, value in AIRFIELD_CONCRETE_SURFACES,
                                    (pts[:, 0].min(), pts[:, 1].min(), pts[:, 0].max(), pts[:, 1].max()),
                                    cls_s[i] in (aeroways.RUNWAY, aeroways.STOPWAY)))
    return out


def _tagged_concrete(pad, tagged):
    """Is the pad ((lat, lon) ring) of a tagged feature concrete (True), asphalt (False), or not of one (None): an apron
    ring is its feature's own ring, a way's or runway's contains the vertices of its line (by the larger share of its
    tagged lines; a fillet holds none)."""
    la, lo = np.asarray(pad[0], np.float64), np.asarray(pad[1], np.float64)
    ring = np.stack([lo, la], 1)
    box = (lo.min(), la.min(), lo.max(), la.max())
    votes = []
    for is_area, pts, concrete, bb, _runway in tagged:
        if bb[0] > box[2] or bb[2] < box[0] or bb[1] > box[3] or bb[3] < box[1]:
            continue
        if is_area:
            if len(pts) == len(ring) and np.array_equal(pts, ring):
                votes.append(concrete)
        elif len(ring) >= 3 and polygon.contains_points(ring, pts).mean() >= 0.5:
            votes.append(concrete)
    if not votes:
        return None
    return sum(votes) * 2 > len(votes)


def _photo_concrete(win, sel):
    """Is the photo's pavement in win (its pixels sel, the grass left out) concrete (its median luma at least
    APRON_CONCRETE_LUMA), or None when sel holds fewer than APRON_EVEN_MIN_PX of it to say."""
    c = win.astype(np.int16)
    sel = sel & ~((c[..., 1] > c[..., 0] + PHOTO_TONE_GREEN) & (c[..., 1] > c[..., 2] + PHOTO_TONE_GREEN))
    if int(sel.sum()) < APRON_EVEN_MIN_PX:
        return None
    med = np.median(win[sel].astype(np.float32), axis=0)
    return 0.299 * float(med[0]) + 0.587 * float(med[1]) + 0.114 * float(med[2]) >= APRON_CONCRETE_LUMA


def _pad_windows(rgb, frame, x0, y0, size, pads, tagged, avoid):
    """[(pad, r0, c0, coverage window, concrete: True / False / None)] of the pads that lie in the photo: concrete by the
    tag (_tagged_concrete), else by the photo's pavement under the pad's whole pixels outside avoid (bool h x w or None)."""
    h, w = rgb.shape[:2]
    out = []
    for pad in pads:
        for r0, c0, a in _windows_px(frame, x0, y0, size, w, h, [pad]):
            concrete = _tagged_concrete(pad, tagged) if tagged else None
            if concrete is None:
                r1, c1 = r0 + a.shape[0], c0 + a.shape[1]
                sel = a >= 1.0
                if avoid is not None:
                    sel = sel & ~avoid[r0:r1, c0:c1]
                concrete = _photo_concrete(rgb[r0:r1, c0:c1], sel)
            out.append((pad, r0, c0, a, concrete))
    return out


def _settle(items, default):
    """items [(pad, r0, c0, window, concrete)] with each undecided (None) one taking the verdict of the decided one its
    window overlaps most, else default (a fillet, a sliver the photo has too little of)."""
    out = []
    for pad, r0, c0, a, concrete in items:
        if concrete is None:
            best = 0
            for _p, q0, d0, b, other in items:
                if other is None:
                    continue
                ov = (min(r0 + a.shape[0], q0 + b.shape[0]) - max(r0, q0)) * (min(c0 + a.shape[1], d0 + b.shape[1]) - max(c0, d0))
                if ov > best:
                    best, concrete = ov, other
            if concrete is None:
                concrete = default
        out.append((pad, r0, c0, a, concrete))
    return out


# The paving the map leaves out round an airport's aprons and taxiways (aeroways.shoulders, aeroways.fill_radius): the shoulders
# past each way's mapped width, and the gaps between the aprons and the ways near them closed (dilated, then eroded, by the
# radius) on a grid of FILL_RES_M (or the photo's texel, if coarser) over the photo and three radii round it, so the
# fill a photo square gets does not depend on where its edges fall. Painted flat in the aprons' own colour, first (the aprons,
# ways and runways over it), and never over the grass the photo shows (_off_green).
FILL_RES_M = 2.0


def _grow(m, n):
    """m (h, w) bool dilated by n cells: a square and a cross step in turn (an octagon, near a disc of radius n)."""
    for i in range(n):
        p = np.pad(m, 1)
        g = p[1:-1, 1:-1] | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
        if i % 2 == 0:
            g = g | p[:-2, :-2] | p[:-2, 2:] | p[2:, :-2] | p[2:, 2:]
        m = g
    return m


def _airfield_fill(frame, x0, y0, size, w, h, feats_list, aprons, taxi):
    """The coverage (h, w float 0..1) of the paving the map leaves out (see FILL_RES_M) in a w x h photo over [x0, x0 + size]²
    of frame (row 0 north), or None where there is none. aprons, taxi: aeroways.aprons and aeroways.ways of feats_list."""
    out = None
    shoulders = aeroways.shoulders(feats_list)
    if shoulders:
        out = _pads_px(frame, x0, y0, size, w, h, shoulders)
    r = aeroways.fill_radius(feats_list)
    res = max(FILL_RES_M, size / max(w, h, 1))
    n = int(round(r / res))
    if aprons and n >= 1:
        margin = 3.0 * r + 4.0 * res          # (a way near an apron: r; the closing: 2 r)
        gx0 = math.floor((x0 - margin) / res) * res
        gy0 = math.floor((y0 - margin) / res) * res
        cells = int(math.ceil((max(x0 + size + margin - gx0, y0 + size + margin - gy0)) / res))
        span = cells * res
        cov_a = _pads_px(frame, gx0, gy0, span, cells, cells, aprons)
        if cov_a is not None:
            a = cov_a >= 0.5
            cov_t = _pads_px(frame, gx0, gy0, span, cells, cells, taxi) if taxi else None
            base = a if cov_t is None else a | (_grow(a, n) & (cov_t >= 0.5))
            closed = ~_grow(~_grow(base, n), n)      # (the aprons too: the fill runs on under their edges, no seam)
            if (closed & ~a).any():
                c0 = (x0 - gx0) / res
                r0 = (gy0 + span - (y0 + size)) / res
                img = Image.fromarray(closed.astype(np.uint8) * 255).transform(
                    (int(w), int(h)), Image.EXTENT, (c0, r0, c0 + size / res, r0 + size / res), Image.BILINEAR)
                up = np.asarray(img, np.float32) / 255.0
                if up.any():
                    out = up if out is None else np.maximum(out, up)
    return out if out is not None and out.any() else None


def photo_airfield(rgb, frame, x0, y0, size, feats_list):
    """The photo with an airport's aprons, taxiways and runways (aeroways) painted flat (AIRFIELD_ASPHALT, AIRFIELD_CONCRETE:
    each by its surface tag or the photo's own pavement), at their 2 x 2 sub-pixel coverage, not over the grass the photo
    shows (_off_green), the stands' stains on the aprons (_apron_slabs) and the infield inside the
    airport's boundary pulled toward a mown green (_infield_grass). rgb itself is not changed (rgb when there is no airport
    in feats_list). Pure."""
    if rgb is None or size <= 0 or not feats_list:
        return rgb
    aprons = aeroways.aprons(feats_list)
    taxi, runways = aeroways.ways(feats_list), aeroways.runway_pads(feats_list)
    ways = taxi + runways
    if not aprons and not ways:
        return rgb
    h, w = rgb.shape[:2]
    tagged = _tagged_surfaces(feats_list)
    cov_a = _pads_px(frame, x0, y0, size, w, h, aprons) if aprons else None
    cov_w = _pads_px(frame, x0, y0, size, w, h, ways) if ways else None
    out = None
    settled = []
    if cov_a is not None:
        lane = None if cov_w is None else cov_w > 0.0
        settled = list(_settle(_pad_windows(rgb, frame, x0, y0, size, aprons, [t for t in tagged if not t[4]], lane), True))
    fill = _airfield_fill(frame, x0, y0, size, w, h, feats_list, aprons, taxi)
    if fill is not None:                    # (the paving the map leaves out: in the aprons' colour, under them)
        conc = sum(float(a.sum()) for _p, _r, _c, a, c in settled if c)
        asph = sum(float(a.sum()) for _p, _r, _c, a, c in settled if not c)
        out = _blend_solid(rgb, out, _off_green(rgb, fill), AIRFIELD_ASPHALT if asph > conc else AIRFIELD_CONCRETE)
    if cov_a is not None:
        for pad, r0, c0, a, concrete in settled:
            colour = AIRFIELD_CONCRETE if concrete else AIRFIELD_ASPHALT
            out = _blend_solid(rgb, out, _off_green(rgb[r0:r0 + a.shape[0], c0:c0 + a.shape[1]], a), colour, r0, c0)
    if cov_w is not None:
        # the taxiways first, then the runways over them: a taxiway's end out on the runway (its octagon, its fillets, its
        # shoulders) is the runway's colour, and the runway's pixels are no part of a taxiway's tone (the user, 2026-11-29:
        # "where the taxiways extend out on to the runway tarmac, they do not influence the local colour")
        apron = None if cov_a is None else cov_a > 0.0
        cov_r = _pads_px(frame, x0, y0, size, w, h, runways) if runways else None
        runway = None if cov_r is None else cov_r > 0.0
        free = None if cov_a is None else 1.0 - np.minimum(cov_a, 1.0)      # (across an apron: the apron's own colour)
        for group, avoid, under, tags in ((taxi, apron if runway is None else runway if apron is None else apron | runway, cov_r,
                                           [t for t in tagged if not t[4]]),
                                          (runways, apron, None, [t for t in tagged if t[4]])):
            if not group:
                continue
            mine = _settle(_pad_windows(rgb, frame, x0, y0, size, group, tags, avoid), False)
            groups = {True: [p for p, _r, _c, _a, c in mine if c], False: [p for p, _r, _c, _a, c in mine if not c]}
            covs = {k: (_pads_px(frame, x0, y0, size, w, h, v) if v else None) for k, v in groups.items()}
            taken = None
            for concrete, colour in ((True, AIRFIELD_CONCRETE), (False, AIRFIELD_ASPHALT)):
                raw = covs[concrete]
                if raw is None:
                    continue
                cov = _off_green(rgb, raw)
                if free is not None:
                    cov = cov * free
                if under is not None:
                    cov = cov * (1.0 - np.minimum(under, 1.0))              # (out on the runway: the runway's, painted next)
                if taken is not None:
                    cov = cov * (1.0 - np.minimum(taken, 1.0))              # (a concrete way's pixels are not asphalt's too)
                out = _blend_solid(rgb, out, cov, colour)
                taken = raw
    paved = rgb if out is None else out
    return _infield_grass(_apron_slabs(paved, frame, x0, y0, size, feats_list), frame, x0, y0, size, feats_list, before=rgb)


def photo_lots(rgb, frame, x0, y0, size, feats_list):
    """The photo with parking-lot polygons painted in the paved roads' colour (under the carriageways), then an
    airport's paving (photo_airfield: flat, not photo-toned). Pure. (paint_square paints the airfield first, then the lots
    and the carriageways in its one native call.)"""
    if not feats_list:
        return rgb
    import paintlist
    return photo_airfield(paintlist.paint(rgb, frame, x0, y0, size, (), feats_list, steps={"lots"}),
                          frame, x0, y0, size, feats_list)


def photo_fields(rgb, frame, x0, y0, size, feats_list, roads=None, urban_fn=None, widths=None):
    """The photo with dirt furrows parallel to each field's long side (FARM_*, in the field's outline drawn as PIL's
    polygon). The photo stays between the furrows. A dirt road (and FARM_ROAD_CLEAR_M either side) is left as the
    photo (its paint is translucent, so a stripe under it would show through). The phase is hashed from the feature
    id, so a field split across photo tiles lines up with the shrubs vegetation.farm_foliage plants between the
    furrows. Pure: rgb is not changed (paintlist.py: earthfast paint_photo's fields)."""
    if rgb is None or size <= 0 or not feats_list:
        return rgb
    h, w = rgb.shape[:2]
    if h == 0 or w == 0:
        return rgb
    import paintlist
    return paintlist.paint(rgb, frame, x0, y0, size, roads or [], feats_list, urban_fn, widths, steps={"fields"})


def _long_axis(xy):
    """A unit axis along the ring's long side, pointing east, or north when it runs north-south."""
    p = np.asarray(xy, np.float64)
    if len(p) >= 2 and abs(p[0, 0] - p[-1, 0]) < 1e-6 and abs(p[0, 1] - p[-1, 1]) < 1e-6:
        p = p[:-1]
    if len(p) < 2:
        return np.array([1.0, 0.0])
    d = p - p.mean(axis=0)
    cov = dnp.matmul(d.T, d)
    tr = float(cov[0, 0] + cov[1, 1])
    det = float(cov[0, 0] * cov[1, 1] - cov[0, 1] * cov[0, 1])
    lam = tr / 2.0 + math.sqrt(max(tr * tr / 4.0 - det, 0.0))
    if abs(float(cov[0, 1])) > 1e-8:
        vx, vy = lam - float(cov[1, 1]), float(cov[0, 1])
    elif float(cov[0, 0]) >= float(cov[1, 1]):
        vx, vy = 1.0, 0.0
    else:
        vx, vy = 0.0, 1.0
    n = math.hypot(vx, vy) or 1.0
    u = np.array([vx / n, vy / n])
    if u[0] < -1e-9 or (abs(u[0]) <= 1e-9 and u[1] < 0):
        u = -u
    return u


def _field_phase(fid, xy):
    """Metres of furrow shift, stable for one field across the tiles it crosses."""
    if fid is not None and str(fid):
        key = ("field", str(fid))
    else:
        c = np.asarray(xy, np.float64).mean(axis=0)
        key = ("field", round(float(c[0]), 1), round(float(c[1]), 1))
    h = hashlib.blake2b(repr(key).encode(), digest_size=8).digest()
    return int.from_bytes(h, "little") / 2.0 ** 64 * FARM_ROW_M


def _farmland(feats):
    cls = feats.attrs.get("class")
    return None if cls is None else np.isin(np.asarray(cls).astype(str), list(FARM_CLASSES))


def lots_mask(frame, x0, y0, size, px, feats_list):
    """The parking lots' coverage (px x px uint8, 255 inside) of a tile photo's square, or None."""
    return pads_mask(frame, x0, y0, size, px, lot_pads(feats_list))


def _parking(feats):
    cls = feats.attrs.get("class")
    if cls is None:
        return None
    sel = np.isin(cls.astype(str), list(PARKING_CLASSES))
    surf = feats.attrs.get("surface")
    if surf is not None:
        import parking
        bare = np.array([str(v or "").strip().lower() in parking.LOT_UNPAVED for v in surf], bool)
        sel = sel & ~bare
    return sel


def _yards(feats):
    cls = feats.attrs.get("class")
    return None if cls is None else np.isin(cls.astype(str), list(YARD_CLASSES))


def _plazas(feats):
    cls, sub = feats.attrs.get("class"), feats.attrs.get("subtype")
    if cls is None or sub is None:
        return None
    return (sub.astype(str) == "pedestrian") & np.isin(cls.astype(str), list(PLAZA_CLASSES))


def paint_natural(idx, lat, lon, land):
    """The mapped natural ground (natural.py, BNE_NATURAL_GROUND: rock, scree, sand, beach, dune, glacier, wetland) and
    the cliffs' rock bands (BNE_NATURAL_CLIFFS) on a block's material map; land: the land Features of its cells."""
    import natural
    mats = {"rock": ROCK, "loose": LOOSE, "sand": SAND, "snow": SNOW, "mud": MUD, "grass": GRASS, "forest": FOREST,
            "bare": (DIRT, DUSTY, LOOSE, ROCK, SAND)}     # (the land cover's open ground: no vegetation, snow or water)
    # (a glacier's ice over neither tree-cover floor: classify gives each sample its own, so a block over NZ_BOX's line
    # holds both, whichever side its middle lies; no other cell holds BUSH, so elsewhere nothing changes)
    mats["forest_all"] = (FOREST, BUSH)
    return natural.paint_ground(idx, lat, lon, land, mats, grid_affine_coef(lat, lon))


def _paint(idx, lat, lon, feats_list, select, material):
    h, w = idx.shape
    to_px = grid_affine(lat, lon)
    im = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(im)
    n = 0
    for feats in feats_list:
        if feats is None or len(feats) == 0:
            continue
        sel = select(feats)
        if sel is None:
            continue
        for i in np.flatnonzero(sel & (feats.kind == 3)):
            for part in feats.parts(i):
                if not part:
                    continue
                ring = np.asarray(part[0], np.float64)
                c, r = to_px(ring[:, 0], ring[:, 1])
                if c.max() < 0 or c.min() > w or r.max() < 0 or r.min() > h:
                    continue
                draw.polygon(list(zip(c.tolist(), r.tolist())), fill=255)
                n += 1
    if n == 0:
        return idx
    out = idx.copy()
    out[np.asarray(im) > 0] = material
    return out


def mask_names(stem):
    return [f"{stem}_m{i}.png" for i in range(len(MATERIALS))]


def message_materials(layers):
    """MATERIALS as far as a block's masks go (write_masks: no bush mask without bush), for the terrain message: its
    fallback without the .ter's own list names every material given (earthd.Connection.terrain_msg)."""
    return MATERIALS[:len(layers)] if layers else MATERIALS


def write_masks(idx, out_dir, stem, south_first=False):
    """One 0/255 greyscale PNG per material (rows as the heightmap's: row 0 = north), written
    atomically. Returns the file names (in out_dir), in MATERIALS order: without the bush layer's (the last) where no
    sample is bush (every block outside New Zealand: the 20 masks it had before, no empty one to encode and write; the
    rewriters, photo_lawns and snow_layers, never make bush, and the message lists only these: message_materials)."""
    fast.require(564, "terrain layer masks")
    idx = np.asarray(idx, np.uint8)
    if south_first:
        idx = idx[::-1]
    names = mask_names(stem)
    if not (idx == BUSH).any():
        names = names[:BUSH]
    for i, name in enumerate(names):
        path = os.path.join(out_dir, name)
        with staging.staged_write(path) as tmp:
            Image.fromarray(fast._ef.block_mask(idx, i), "L").save(tmp, format="PNG", compress_level=1)
    return names


SNOW_BRIGHT = 165           # mean of r, g, b of the ground photo (0-255) from which a snow candidate stays snow, ...
SNOW_GREY = 40              # ... with at most this spread between its channels (white, not pale scree)
LAWN_GREEN = 10             # 2g - r - b of the ground photo above which a lawn candidate stays a lawn


def photo_lawns(out_dir, ter_name, mask_names_, rgb):
    """Detail mode: the block's LAWN samples where the ground photo (rgb (px, px, 3), row 0 = north, the
    block's footprint) is not green turn DIRT (paved yards, lots and driveways: the grass layer's blades
    over a pale photo looked like snow, Lancaster 2026-10-14). Patches the .ter's layer map and the two
    masks in place, atomically. Returns the number of samples changed. Likewise SNOW (WorldCover "snow and ice")
    where the photo is not snow-white turns LOOSE scree (the Stelvio Pass's summit in late summer: the snow layer's
    white blur where the orthophoto has grey-brown gravel, the user's reports #40 / #44, 2026-10-17)."""
    path = os.path.join(out_dir, ter_name)
    with open(path, "rb") as f:
        data = bytearray(f.read())
    n = struct.unpack_from("<I", data, 1)[0]
    off = 5 + 2 * n * n
    lay = np.frombuffer(bytes(data[off:off + n * n]), np.uint8).reshape(n, n)       # row 0 = south
    # the .ter's layer indices are into its own material list (write_ter: only the used ones): back to MATERIALS
    o = off + n * n + 4
    names = []
    for _ in range(struct.unpack_from("<I", data, off + n * n)[0]):
        names.append(bytes(data[o + 1:o + 1 + data[o]]).decode())
        o += 1 + data[o]
    order = [m for m, _ in MATERIALS]
    glob = [order.index(m) if m in order else DIRT for m in names]
    to_glob = np.full(256, heightmap.TER_HOLE, np.uint8)
    to_glob[:len(glob)] = glob
    to_local = np.full(256, heightmap.TER_HOLE, np.uint8)
    for li, gi in enumerate(glob):
        to_local[gi] = li
    lay = to_glob[lay]
    lawn = lay == LAWN
    snow = lay == SNOW
    if not lawn.any() and not snow.any():
        return 0
    px = rgb.shape[0]
    rows = np.clip(((n - 1 - np.arange(n)) + 0.5) * px / n, 0, px - 1).astype(np.int64)
    cols = np.clip((np.arange(n) + 0.5) * px / n, 0, px - 1).astype(np.int64)
    c = rgb.astype(np.int32)[rows[:, None], cols[None, :]]
    exg = 2 * c[:, :, 1] - c[:, :, 0] - c[:, :, 2]
    green = exg > LAWN_GREEN
    white = (c.mean(2) >= SNOW_BRIGHT) & (c.max(2) - c.min(2) <= SNOW_GREY)
    bare = lawn & ~green
    scree = snow & ~white
    if to_local[DIRT] == heightmap.TER_HOLE:
        bare[:] = False
    if to_local[LOOSE] == heightmap.TER_HOLE:
        scree[:] = False
    k = int(bare.sum() + scree.sum())
    if not k:
        return 0
    lay = lay.copy()
    lay[bare] = DIRT
    lay[scree] = LOOSE
    data[off:off + n * n] = to_local[lay].tobytes()
    tmp = staging.tmp_for(path)
    with open(tmp, "wb") as f:
        f.write(data)
    staging.replace(tmp, path)
    north = lay[::-1]
    for i in (LAWN, DIRT, SNOW, LOOSE):
        p = os.path.join(out_dir, mask_names_[i])
        tmp = staging.tmp_for(p)
        Image.fromarray(np.where(north == i, 255, 0).astype(np.uint8), "L").save(tmp, format="PNG", compress_level=1)
        staging.replace(tmp, p)
    return k


# Winter (snowcover.py, BNE_WINTER): a block's samples under deep snow (depth bin D3, 5 cm, and up; full cover) take
# the snow layer (the plan's 3.1 "better" half): its detail texture and ground model, no 3D grass. Land layers only:
# roads, paving and squares stay theirs (plowed or not is W3's), as do the wetlands' mud and the snow itself.
SNOW_FROM = (GRASS, DUSTY, LOOSE, ROCK, LAWN, GOLF_ROUGH, GOLF_FAIRWAY, GOLF_GREEN, GOLF_BUNKER, DIRT, FOREST, DRYGRASS,
             CROP, SAND, BUSH)
SNOW_DEPTH_BIN = 3
SNOW_COVER = 230            # of 255
SNOW_STEP = 4               # samples between the cover's evaluations (nearest in between: 4 m at 1 m squares)


def _read_ter(path):
    """(the file's bytes, n, offset of its layer map, its layer map in MATERIALS indices (row 0 = south), to_local)."""
    with open(path, "rb") as f:
        data = bytearray(f.read())
    n = struct.unpack_from("<I", data, 1)[0]
    off = 5 + 2 * n * n
    lay = np.frombuffer(bytes(data[off:off + n * n]), np.uint8).reshape(n, n)
    o = off + n * n + 4
    names = []
    for _ in range(struct.unpack_from("<I", data, off + n * n)[0]):
        names.append(bytes(data[o + 1:o + 1 + data[o]]).decode())
        o += 1 + data[o]
    order = [m for m, _ in MATERIALS]
    glob = [order.index(m) if m in order else DIRT for m in names]
    to_glob = np.full(256, heightmap.TER_HOLE, np.uint8)
    to_glob[:len(glob)] = glob
    to_local = np.full(256, heightmap.TER_HOLE, np.uint8)
    for li, gi in enumerate(glob):
        to_local[gi] = li
    return data, n, off, to_glob[lay], to_local


def ter_heights(out_dir, ter_name, z_base, max_height, step=16):
    """The block's heights (frame z) from its .ter, every step-th sample from the south-west one: (U [j north, i east],
    n, the sample indices)."""
    with open(os.path.join(out_dir, ter_name), "rb") as f:
        data = f.read()
    n = struct.unpack_from("<I", data, 1)[0]
    q = np.frombuffer(data[5:5 + 2 * n * n], "<u2").reshape(n, n)
    idx = np.arange(0, n, step)
    return heightmap.heights(q[np.ix_(idx, idx)], z_base, max_height), n, idx


def snow_layers(out_dir, ter_name, mask_names_, look, x0, y0, square):
    """Winter: the block's land samples under deep snow (look: its earthfast.SnowLook, the photo's; sample (r from the
    south, c) at (x0 + (c + 0.5) square, y0 + (r + 0.5) square) of the frame) moved to the snow layer when the .ter lists
    it (write_ter's winter listing). Patches the .ter and the masks in place, atomically, as photo_lawns. Returns the
    number of samples changed."""
    path = os.path.join(out_dir, ter_name)
    data, n, off, lay, to_local = _read_ter(path)
    if to_local[SNOW] == heightmap.TER_HOLE:
        return 0
    land = np.isin(lay, SNOW_FROM)
    if not land.any():
        return 0
    k = np.arange(0, n, SNOW_STEP)
    cx, cy = np.meshgrid(x0 + (k + 0.5) * square, y0 + (k + 0.5) * square)
    cov, dep = look.sample(np.ascontiguousarray(cx.ravel()), np.ascontiguousarray(cy.ravel()))
    deep = ((np.asarray(dep) >= SNOW_DEPTH_BIN) & (np.asarray(cov) >= SNOW_COVER)).reshape(len(k), len(k))
    if not deep.any():
        return 0
    deep = np.repeat(np.repeat(deep, SNOW_STEP, 0), SNOW_STEP, 1)[:n, :n]
    change = deep & land
    m = int(change.sum())
    if not m:
        return 0
    before = set(np.unique(lay[change]).tolist())
    lay = lay.copy()
    lay[change] = SNOW
    data[off:off + n * n] = to_local[lay].tobytes()
    tmp = staging.tmp_for(path)
    with open(tmp, "wb") as f:
        f.write(data)
    staging.replace(tmp, path)
    north = lay[::-1]
    for i in sorted(before | {SNOW}):
        p = os.path.join(out_dir, mask_names_[i])
        tmp = staging.tmp_for(p)
        Image.fromarray(np.where(north == i, 255, 0).astype(np.uint8), "L").save(tmp, format="PNG", compress_level=1)
        staging.replace(tmp, p)
    return m


def used_materials(idx):
    """The MATERIALS indices a block's .ter lists: those its samples use (holes aside), plus what photo_lawns may
    turn them into (LAWN -> DIRT, SNOW -> LOOSE), in MATERIALS order, DIRT last. Each distinct material a .ter lists costs
    the engine's first draw after the swap ~20 ms (in-game probes 2026-10-18 at Tower Bridge: one material
    55-80 ms, three 80-180, all ten 250-560 ms in RenderShadows, whether a sample uses them or not)."""
    fast.require(564, "terrain material listing")
    return list(fast._ef.block_materials(np.asarray(idx, np.uint8).ravel()))



# Fewer ground layers per block (the user, 2026-11-11: "combine the ground layers and reduce them without reducing
# quality"). Every material a .ter lists costs the engine's texture-array rebuild at the swap (used_materials), and most
# blocks list one or two that only specks and thin lines use: rock along a city's piers, banks and kerbs (Fells Point,
# Lower Manhattan: 100-170 bits, 0.2-0.6 % of the block, 1-4 m wide), a gravel speck in a suburb, a lawn or two in the
# mountains (offline survey 2026-11-11). Such a land-cover layer is folded into the layers around it (each of its
# samples takes its nearest kept neighbour's material, the land cover's before a painted one: earthfast.layer_fold),
# when it is
#   - a land-cover layer that a few samples may give up (FOLD_FROM: no road, paving, plaza, golf or water bed layer,
#     and none of its samples painted over the land cover: roads, lots, fields, mapped lawns, pads),
#   - at most FOLD_SHARE of the block's samples, with at most FOLD_CORE_M2 of it farther than FOLD_CORE_R_M from any
#     other material (its "core": the part seen as an area of its own; specks and lines up to ~4 m wide have none). Over
#     the aerial photo the only difference is the detail texture's grain there, under a wheel its ground model.
# A block listing more than LAYER_CAP materials after that (golf courses, squares and sea in one block; none of the
# surveyed ones) then merges its look-alike layers (LOOKALIKE: the same grass at another grain or stone paving, each
# pair one ground model), then folds its least used land-cover layers whatever their size: a visible but rare loss,
# against a 250-560 ms swap with ten materials (in-game probes 2026-10-18). BNE_LAYER_FOLD=off: every layer kept.
FOLD_ON = os.environ.get("BNE_LAYER_FOLD", "on").lower() not in ("off", "0", "false", "no")
FOLD_FROM = (GRASS, LAWN, DUSTY, ROCK, SNOW, FOREST, DRYGRASS, CROP, SAND, BUSH)
FOLD_SHARE = 0.01
FOLD_CORE_R_M = 2.0
FOLD_CORE_M2 = 256.0
LAYER_CAP = 9
# (dropped, kept): golf greens and fairways are the same grass at another grain, fairways mown lawns, a rough long
# grass; brick and setts both stone paving; pavers the asphalt's ground model
LOOKALIKE = ((GOLF_GREEN, GOLF_FAIRWAY), (BRICK, COBBLE), (GOLF_FAIRWAY, LAWN), (GOLF_ROUGH, GRASS), (PAVERS, ASPHALT),
             (DRYGRASS, GRASS), (CROP, DIRT), (FOREST, GRASS))


def core_radius(square):
    """FOLD_CORE_R_M in samples `square` m apart (at least 1)."""
    return max(1, int(round(FOLD_CORE_R_M / square)))


def fold_policy(counts, painted, core, n, square, cap=LAYER_CAP):
    """Which MATERIALS indices a block gives up (fold_layers' rules) from its layer statistics (earthfast.layer_stats:
    samples, painted samples and core samples per index, n² samples `square` m apart). Returns (folded: indices whose
    samples take their neighbours' materials, merged: [(dropped, kept)] whose samples become `kept`)."""
    fast.require(564, "terrain layer policy")
    folded, merged = fast._ef.block_fold_policy(np.asarray(counts, np.uint64), np.asarray(painted, np.uint64),
                                                np.asarray(core, np.uint64), n, square, _fold_rules(cap))
    return list(folded), merged


def _fold_rules(cap):
    return len(MATERIALS), FOLD_FROM, LOOKALIKE, FOLD_SHARE, FOLD_CORE_M2, cap


def fold_layers(idx, land, square, stages=None):
    """Fold rare land-cover layers and record changes to the block's material list."""
    if not FOLD_ON or idx is None:
        return idx
    fast.require(564, "terrain layer fold")
    t0 = time.perf_counter()
    idx = np.ascontiguousarray(idx, np.uint8)
    result = fast._ef.block_fold(idx, np.asarray(land, np.uint8), square, core_radius(square), _fold_rules(LAYER_CAP))
    if result is None:
        return idx
    out, gone = result
    if stages is not None:
        stages["layersFolded"] = gone
        stages["layerFold"] = time.perf_counter() - t0
    return out


def write_ter(out_dir, name, qgrid, idx):
    """The block's .ter (heightmap.write_ter) with the materials its samples use (idx: MATERIALS indices, row
    0 = south; used_materials) or, idx None, the level's single dirt layer (the mod's terrain.MATERIAL).
    Returns (name, the MATERIALS indices listed in order, None for the single dirt layer)."""
    if idx is None:
        heightmap.write_ter(os.path.join(out_dir, name), qgrid, None, [MATERIALS[DIRT][0]])
        return name, None
    used = used_materials(idx)
    import snowcover
    if snowcover.deep_possible() and SNOW not in used and np.isin(np.asarray(idx), SNOW_FROM).any():
        # (winter: the snow layer listed for snow_layers, which patches the samples once the photo's snow is known;
        # the message's slots are this list, so the snow samples take the block's photo too)
        used = sorted(set(used) | {SNOW}, key=lambda m: (m == DIRT, m))
    heightmap.write_ter(os.path.join(out_dir, name), qgrid, idx, [MATERIALS[i][0] for i in used], used)
    return name, used


class Surface:
    """Land cover for the blocks, from the map-data cache, never waiting for the network."""

    def __init__(self, mapdata):
        self.md = mapdata
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="surface-prefetch")
        self._lock = threading.Lock()
        self._pending = set()
        self._pending_layers = set()    # (key, layers) queued
        self._last = None           # (lat, lon) of the last prefetch
        self.bus_pads = False       # bus station yards painted (busyard.tile_pads: the road tiles' pads, kept as the gas stations')
        self.gas_pads = False       # gas station forecourts painted asphalt (earthd --gas-stations on: fuel_pads)
        self.extra_pads = None      # (lat, lon) -> more pads painted the same (airportgrade's runway_pads)
        self._fuel_pads = {}        # station id -> (rings [(lat (k,), lon (k,))], bbox), the last FUEL_PAD_STATIONS
        self._frontage_pads = {}    # tile id and material -> (rings, bbox), for material layers only

    def close(self):
        self.pool.shutdown(wait=False)

    def _cached(self, key, *, fetch=True):
        """The cell's land-cover Raster from the cache, None if absent (queued only with fetch=True) or no
        coverage (open ocean: the layer is stored as missing)."""
        return self._landcover(key, fetch=fetch)[0]

    def _landcover(self, key, *, fetch=True):
        """The raster and the completeness of this read, even if a queued fetch finishes immediately."""
        if not self.md.has(key, "landcover"):
            if fetch:
                self._queue(key)
            return None, False
        try:        # (mapdata's memory LRU: a far tile's road paint and every block read the same cells again)
            layers = self.md.cell(key, layers=("landcover",), kind="background").layers
            return layers.get("landcover"), "landcover" in layers
        except Exception as e:      # an unreadable cache file: like a missing one
            log.debug("surface: land cover of %s: %s: %s", key, type(e).__name__, e)
            return None, False

    def _queue(self, key, layers=("landcover",)):
        with self._lock:
            if (key, layers) in self._pending_layers:
                return
            self._pending_layers.add((key, layers))
            self._pending.add(key)

        def run():
            try:
                self.md.prefetch(key, layers)
            except Exception as e:      # network trouble: asked again by the next block / prefetch
                log.debug("surface: land cover of %s: %s: %s", key, type(e).__name__, e)
            finally:
                with self._lock:
                    self._pending_layers.discard((key, layers))
                    if not any(k == key for k, _ in self._pending_layers):
                        self._pending.discard(key)
        self.pool.submit(run)

    def prefetch(self, lat, lon, radius_m=PREFETCH_M):
        """Queue the land cover of the cells within radius_m (at most every PREFETCH_MOVE_M)."""
        if self._last is not None:
            dlat = (lat - self._last[0]) * 111320.0
            dlon = (lon - self._last[1]) * 111320.0 * dmath.cos(math.radians(lat))
            if dlat * dlat + dlon * dlon < PREFETCH_MOVE_M * PREFETCH_MOVE_M:
                return
        self._last = (lat, lon)
        dlat = radius_m / 111320.0
        dlon = radius_m / (111320.0 * max(0.05, dmath.cos(math.radians(lat))))
        # a file test, not a load: this runs on the server's event loop at every pose, and reading each
        # cell's arrays there stalled it for seconds while driving (2026-10-12); an unreadable file is
        # rebuilt when a block reads it
        for key in mapcells.cells_for_bbox(lat - dlat, lon - dlon, lat + dlat, lon + dlon):
            if not self.md.has(key, "landcover"):
                self._queue(key)
            if not self.md.has(key, "roads"):
                self._queue(key, ("roads",))

    def ready(self, lat, lon, radius_m=1000.0, timeout_s=3.0):
        """Fetch the land cover within radius_m now, and the squares and lots (land_use, infrastructure:
        paint_lots) too, and wait for them, at most timeout_s (a teleport's first block: built once and kept
        while the player stands still; Cluj's Piata Unirii stayed bare ground, its square not cached yet).
        Returns True if it all arrived. Worker threads only (it blocks)."""
        dlat = radius_m / 111320.0
        dlon = radius_m / (111320.0 * max(0.05, dmath.cos(math.radians(lat))))
        cells = mapcells.cells_for_bbox(lat - dlat, lon - dlon, lat + dlat, lon + dlon)
        keys = []
        for layer in ("landcover", "land_use", "infrastructure"):
            for k in cells:
                if not self.md.has(k, layer):
                    self._queue(k, (layer,))
                    keys.append(k)
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if not any(self._is_queued(k) for k in keys):
                return True
            time.sleep(0.05)
        return False

    @profile_step('Surface road data')
    def roads(self, lat, lon):
        """(the "roads" Features of the cells around the points that are cached, complete). Never waits:
        missing cells are fetched in the background."""
        lat = np.asarray(lat, np.float64)
        lon = np.asarray(lon, np.float64)
        out, complete = [], True
        for key in mapcells.cells_for_points(lat, lon):
            if not self.md.has(key, "roads"):
                self._queue(key, ("roads",))
                complete = False
                revisit.fault()             # (left out: nothing built now is kept)
                continue
            try:
                out.append(self.md.cell(key, layers=("roads",), kind="background").layers.get("roads"))
            except Exception as e:      # an unreadable cache file: like a missing one
                log.debug("surface: roads of %s: %s: %s", key, type(e).__name__, e)
                complete = False
        return out, complete

    def road_routes(self, lat, lon):
        """{segment id: routes_txt} of the road_routes layers (Overture's route numbers, overture "road_routes":
        "network|ref|from|to;...") of the cached cells around the point, for the status bar's road (an Interstate has
        a number, often no name). Never waits: missing cells are fetched in the background."""
        out = {}
        for key in mapcells.cells_for_points(np.asarray([lat], np.float64), np.asarray([lon], np.float64)):
            if not self.md.has(key, "road_routes"):
                self._queue(key, ("road_routes",))
                continue
            try:
                layer = self.md.cell(key, layers=("road_routes",), kind="background").layers.get("road_routes")
            except Exception as e:      # an unreadable cache file: no numbers this time
                log.debug("surface: road routes of %s: %s: %s", key, type(e).__name__, e)
                continue
            if layer is None or not len(layer) or layer.attrs.get("routes_txt") is None:
                continue
            txt = layer.attrs["routes_txt"]
            for i, fid in enumerate(layer.ids):
                out.setdefault(str(fid), str(txt[i]))
        return out

    def add_fuel_pads(self, items):
        """Keep the road tile's fuel and frontage pads. Return the changed footprints for refresh."""
        new = []
        with self._lock:
            for sid, rings in items:
                frontage = sid.startswith(FRONTAGE_PAD_PREFIX)
                store = self._frontage_pads if frontage else self._fuel_pads
                previous = store.pop(sid, None)
                rings = [(np.asarray(la, np.float64), np.asarray(lo, np.float64)) for la, lo in rings]
                box = None
                if rings:
                    box = (min(float(la.min()) for la, _ in rings), min(float(lo.min()) for _, lo in rings),
                           max(float(la.max()) for la, _ in rings), max(float(lo.max()) for _, lo in rings))
                    store[sid] = rings, box
                    cap = FRONTAGE_PAD_TILES if frontage else FUEL_PAD_STATIONS
                    if len(store) > cap:
                        store.pop(next(iter(store)))
                if not frontage and rings and previous is None:
                    new.append((sid, rings))
                if frontage and (box is not None or previous is not None):
                    old, old_box = previous if previous is not None else ([], box)
                    if len(rings) == len(old) and all(np.array_equal(a, b) and np.array_equal(c, d)
                                                      for (a, c), (b, d) in zip(rings, old)):
                        continue
                    # One affected envelope per tile, even when it contains hundreds of small polygons.
                    s, w, n, e = box if box is not None else old_box
                    os_, ow, on, oe = old_box
                    new.append((sid, [(np.array([min(s, os_), max(n, on)]),
                                       np.array([min(w, ow), max(e, oe)]))]))
        return new

    def clear_fuel_pads(self, *, all_road_pads=False):
        """A gas toggle keeps frontage pads. A terrain worker starts each job with the server's pads."""
        with self._lock:
            for sid in [k for k in self._fuel_pads if not str(k).startswith("bus:")]:     # (the bus yards stay)
                del self._fuel_pads[sid]
            if all_road_pads:
                self._frontage_pads.clear()

    def _pad_items(self, store, lat, lon):
        if not store:
            return []
        lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
        la0, la1, lo0, lo1 = float(lat.min()), float(lat.max()), float(lon.min()), float(lon.max())
        with self._lock:
            return [(sid, rings) for sid, (rings, (a0, b0, a1, b1)) in store.items()
                    if a1 >= la0 and a0 <= la1 and b1 >= lo0 and b0 <= lo1]

    def fuel_pad_items(self, lat, lon):
        """[(station id, rings)] of the kept pads within the points' bounding box (gas stations', bus station yards',
        walkways' loose pads); [] when neither gas_pads nor bus_pads is on."""
        return self._pad_items(self._fuel_pads, lat, lon) if (self.gas_pads or self.bus_pads) else []

    def bus_pad_items(self, lat, lon):
        """[(station id, rings)] of the kept bus station yards ("bus:" ids) within the points' bounding box (busyard.YardGrader
        levels the ground there); [] when bus_pads is off."""
        if not self.bus_pads:
            return []
        return [(sid, rings) for sid, rings in self._pad_items(self._fuel_pads, lat, lon) if str(sid).startswith("bus:")]

    def frontage_pad_items(self, lat, lon):
        return self._pad_items(self._frontage_pads, lat, lon)

    def pad_digest(self, la0, la1, lo0, lo1, bus_only=False):
        """A hash of the kept pads whose boxes reach the box (degrees): the bus station yards (the ground's levelling,
        busyard.YardGrader) and, unless bus_only, the fuel and frontage pads (paint_ground_pads), each in the order
        kept (the painters draw them so), with the switches that select them. The disk block cache's keys
        (blockcache.py): a block or chunk built before a road tile handed in a pad near it is another one."""
        import hashlib
        lat, lon = np.array([la0, la1], np.float64), np.array([lo0, lo1], np.float64)
        h = hashlib.sha256(repr((bool(self.gas_pads), bool(self.bus_pads), bool(bus_only))).encode())
        stores = [self._fuel_pads] if bus_only else [self._fuel_pads, self._frontage_pads]
        for store in stores:
            for sid, rings in self._pad_items(store, lat, lon):
                if bus_only and not (self.bus_pads and str(sid).startswith("bus:")):
                    continue
                h.update(repr(sid).encode() + b"\0")
                for la, lo in rings:
                    h.update(np.ascontiguousarray(la, np.float64).tobytes() + b"|"
                             + np.ascontiguousarray(lo, np.float64).tobytes() + b";")
            h.update(b"#")
        return h.digest()

    def paint_ground_pads(self, idx, lat, lon):
        idx = paint_pads(idx, lat, lon, self.fuel_pads(lat, lon))
        hard, grass = [], []
        for sid, rings in self.frontage_pad_items(lat, lon):
            (grass if sid.startswith(FRONTAGE_GRASS_PREFIX) else hard).extend(rings)
        idx = paint_frontage_pads(idx, lat, lon, grass, GRASS)
        return paint_frontage_pads(idx, lat, lon, hard)

    def fuel_pads(self, lat, lon, strict=False):
        """[(lat (k,), lon (k,))] of the kept pads within the points' bounding box (the painters'; never waits), and
        extra_pads' (the runways). strict: extra_pads failing raises PadsShort with the others (a far-tile process
        told: PADS_SHORT)."""
        out = [r for _, rings in self.fuel_pad_items(lat, lon) for r in rings]
        if self.extra_pads is not None:
            try:
                out += self.extra_pads(np.asarray(lat, np.float64), np.asarray(lon, np.float64))
            except Exception as e:      # (no runways rather than no ground; not kept, rule K)
                log.debug("surface: extra pads: %s: %s", type(e).__name__, e)
                revisit.fault(here=True)
                if strict:
                    raise PadsShort(out) from e
        return out

    def lots(self, lat, lon):
        """The "infrastructure" and "land_use" Features of the cells around the points that are cached
        (parking lots, squares: paint_lots); never waits (missing cells are fetched in the background)."""
        lat = np.asarray(lat, np.float64)
        lon = np.asarray(lon, np.float64)
        out = []
        for key in mapcells.cells_for_points(lat, lon):
            for layer in ("infrastructure", "land_use"):
                if not self.md.has(key, layer):
                    self._queue(key, (layer,))
                    revisit.fault()         # (left out: nothing built now is kept)
                    continue
                try:
                    out.append(self.md.cell(key, layers=(layer,), kind="background").layers.get(layer))
                except Exception as e:      # an unreadable cache file: like a missing one
                    log.debug("surface: %s of %s: %s: %s", layer, key, type(e).__name__, e)
        return out

    def natural_land(self, lat, lon):
        """The "land" Features (natural.py) of the cells around the points that are cached; never waits (a missing
        cell is fetched in the background and nothing built now is kept: revisit.fault)."""
        lat = np.asarray(lat, np.float64)
        lon = np.asarray(lon, np.float64)
        out = []
        for key in mapcells.cells_for_points(lat, lon):
            if not self.md.has(key, "land"):
                self._queue(key, ("land",))
                revisit.fault()
                continue
            try:
                out.append(self.md.cell(key, layers=("land",), kind="background").layers.get("land"))
            except Exception as e:      # an unreadable cache file: like a missing one
                log.debug("surface: land of %s: %s: %s", key, type(e).__name__, e)
        return out

    def urban(self, lat, lon):
        """Built-up land cover (WorldCover 50) at the points: roads.road_specs's urban_fn. Uncached cells
        read as not built-up."""
        return self.classes(lat, lon)[0] == roadsmod.URBAN_CLASS

    @profile_step('Land cover')
    def classes(self, lat, lon, *, fetch=True, snapshot=False):
        """(WorldCover class per point, complete): 0 (no data) where the cell is not cached yet. The
        land cover is read at the warped points (warp: organic borders). Distant cliffs
        use fetch=False to read available cover without expanding the download area."""
        lat, lon = warp(lat, lon)
        fast.require(564, "land-cover raster samples")
        if snapshot:
            source = self._landcover if fetch else lambda key: self._landcover(key, fetch=False)
            out, complete = fast._ef.landcover_samples(lat.ravel(), lon.ravel(), mapcells.cells_for_points(lat, lon),
                                                       source, None, revisit.fault, mapcells.MAX_LAT, POLAR_CLASS)
            return out.reshape(lat.shape), complete
        source = self._cached if fetch else lambda key: self._cached(key, fetch=False)
        missing = self._is_queued if fetch else lambda key: not self.md.has(key, "landcover")
        out, complete = fast._ef.landcover_samples(lat.ravel(), lon.ravel(), mapcells.cells_for_points(lat, lon),
                                                   source, missing, revisit.fault,
                                                   mapcells.MAX_LAT, POLAR_CLASS)
        return out.reshape(lat.shape), complete

    def block_classes(self, frame, cx, cy, lat, lon):
        """Raw classes on a physics block's exact lattice, with bounded native reuse of overlapping chunks.

        MapData's decoded layers are immutable. Weak identity tokens invalidate cached classes when a layer is
        replaced or reloaded, without pinning its data. Incomplete inputs are never retained; overrides stay live.
        Arbitrary-point consumers still use classes(). This is cache marshalling, not a second sampler/cache.
        """
        fast.require(171, "physics-block land-cover reuse")
        lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
        bounds = fast._ef.class_grid_bounds(lat, lon, WARP_OCTAVES)
        if bounds is None:
            return self.classes(lat, lon)
        sources, snapshots = [], []
        for key in mapcells.cells_for_bbox(*bounds):
            # Check only; an unused halo cell must not trigger a download or an incomplete-input fault.
            if not self.md.has(key, "landcover"):
                return self.classes(lat, lon)
            raster = self._cached(key)
            snapshots.append(raster)  # pin only during this call, never for the cache's lifetime
            sources.append((str(key), None if raster is None else weakref.ref(raster)))
        cache = getattr(self, "_class_grid", None)
        if cache is None:
            cache = self._class_grid = fast._ef.ClassGridCache(8 * 1024 * 1024)
        n = lat.shape[0]
        if lat.shape != (n, n) or lon.shape != lat.shape:
            raise ValueError("block_classes needs matching square grids")
        plan, missing = cache.lookup((frame.lat0, frame.lon0, frame.h0, heightmap.SQUARE), WARP_OCTAVES,
                                     heightmap.lattice_index(cx, n), heightmap.lattice_index(cy, n), n, sources)
        values, complete = (self.classes(lat.ravel()[missing], lon.ravel()[missing]) if len(missing)
                            else (np.empty(0, np.uint8), True))
        return cache.finish(plan, np.ascontiguousarray(values, np.uint8), complete), complete

    def _is_queued(self, key):
        with self._lock:
            return key in self._pending
