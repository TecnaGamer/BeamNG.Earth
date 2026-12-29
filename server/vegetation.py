"""Trees, bushes and rocks per map-data cell (docs/ROADMAP.md v1.9 "Cities & nature"; the user, 2026-10-13:
"trees, rocks and other decoration").

    veg = Vegetation(md, cache_dir)
    items = veg.cell(key)          # Items: lon, lat, height, radius, kind, group, rank, yaw, scale

Deterministic (ROADMAP "Principle: deterministic generation"): every item is a pure function of the
cell's map data and VERSION; its random choices (species, yaw, size, thinning rank) hash its position.

- Trees: the tops of Meta/WRI's 1.2 m canopy height model (CHMv2), local maxima of the lightly
  smoothed heights, in a window that grows with the height (a crown about 0.12 h + 1 m across), taller
  than TREE_MIN_M. Not on buildings (the CHM counts roofs, solar panels: Kayenta), roads (a trunk in
  the lane, under canopy that overhangs it) or water.
- Bushes: canopy maxima from BUSH_MIN_M to TREE_MIN_M, and a hashed scatter over shrubland.
- Rocks: a hashed scatter over bare / sparse land (WorldCover 60), thinner over shrubs and grass.
- Groups: deciduous / conifer by a regional mix and height, shrub, rock (the mod maps groups to its
  stock shapes).
- Orchards (land_use class orchard): trees in lines along the long side, and the canopy's trees
  inside the orchard left out so the rows are not filled in at random.
- Farmland: shrubs in a line down the gap between the dirt crop rows.
"""
import functools
import hashlib
import json
import logging
import math
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np

import beaches
import fast
import leaftype
import natural
import dmath
import dnp

import mapcells
import pacer
import revisit
import staging

log = logging.getLogger("earthd.vegetation")

VERSION = 63          #(the cached cells hold their groups: 14 for the regional rules of GitHub #110; 16: the roads'
                      # drawn widths and sidewalks kept clear; 17: BC's lidar canopy heights, mapdata's canopy layer 2;
                      # 18: the rounded junction corners kept clear, roadcorners.py; 19: one tree per flat crown,
                      # thin_tops; 20: none on or beside a bridge deck, _mask_decks; 21: orchard rows, canopy trees
                      # inside an orchard left out; 22: shrub lines between the crop rows; 23: both of those, the
                      # orchard rows and the deck mask; 24: no rocks or bushes on a beach's sand, beaches.py; 25: the
                      # Mediterranean basin's own trees, G_MEDITERRANEAN; 26: the far clumps, CLUMP_OF, and the
                      # vineyards' rows, vineyard_items; the round bales after the harvest, bale_items; 27: no bushes in a bus station's yard, PR #1023;
                      # 28: lengths in ground metres at every latitude, _merc_k; ties among flat crowns by a hash;
                      # 29: the far clumps kept off the carriageways, CLUMP_ROAD_MARGIN_M; 30: the vineyards' rows
                      # down the slope, _row_axis, carried on to the field's edge and roads by single rows,
                      # _row_fill, a group's outer rows inside the field and off the roads too, the groups end to
                      # end on a slope, _row_cos; 31: the cells keyed by every input that changes them,
                      # Vegetation._folder, and not kept when built short of one, Vegetation._short; 32: the aerial's road
                      # surface verdicts of their roads' home cells held in the file and checked on read, rs_cells;
                      # 33: a bus station's drive lanes cleared at the map's width, not by which station tile this
                      # process built first, and the key holds germanroads.VERSION (its specs clear the trees), tq410;
                      # 34: New Zealand's own mix of trees and bushes, nz_groups; 35: NZ keeps a forest's leaf type,
                      # _leaf_typed; 36: NZ's mapped needle-leaved forests pines, and fewer untyped conifers in
                      # predominantly deciduous woods (dev), and on the lane branch no tree on the asphalt between a
                      # small island's kerb and its roads, _mask_corners; 62: both together, the road train (37 to
                      # 61 were used by other branches' caches in git history, so not reused); 63: France's measured
                      # buildings the map lacks kept clear, its mapped hedgerows, its declared vineyards and orchards)
TREE_MIN_M = 3.0
# The canopy raster, the scatter grids and the crown radii are in Web Mercator units (EPSG:3857: a metre there is
# cos(lat) metres on the ground) and were tuned by eye at mid latitudes. Past them the same pixel counts covered less
# ground: at 69 N tops were searched and thinned over radii 2.1x too small and the bushes' grids were 4.6x as dense
# (a player's Lapland forest, 2026-11-14: "way too many trees", a grid pattern far away). _merc_k scales those lengths
# to what they were at MERC_REF_LAT, so the tuned look holds everywhere (and the tropics are no longer a little sparse).
MERC_REF_LAT = 40.0
CROWN_SPACING = 0.5          # tops kept this many crown radii apart (0.8 looked sparse: the user, 2026-10-13)
BUSH_MIN_M = 1.0
KIND_TREE, KIND_BUSH, KIND_ROCK = 0, 1, 2
GROUPS = ("deciduous", "conifer", "shrub", "rock", "pine_west", "palm", "juniper", "desert_shrub", "desert_rock",
          "oak_west", "tropical", "mediterranean", "conifer_clump", "deciduous_clump", "oak_west_clump",
          "mediterranean_clump", "vine", "straw_n", "straw_s", "silage_n", "silage_s", "eucalyptus",
          "eucalyptus_clump", "poplar", "creosote", "vine_row", "nz_broadleaf", "nz_evergreen", "nz_pine", "nz_palm",
          "nz_shrub_north", "nz_shrub_south", "nz_broadleaf_clump")
# the mapped natural features' groups (natural.py, BNE_NATURAL_*: in the tiles' group lists only while a switch is on,
# groups_list): species of mapped trees, the rock faces along mapped cliffs, the bare winter broadleaves
BASE_GROUPS = GROUPS
NATURAL_GROUPS = ("oak", "beech", "birch", "pine", "fir", "redwood", "cypress", "olive", "holm_oak", "cliff",
                  "leafoff_n", "leafoff_s")
GROUPS = BASE_GROUPS + NATURAL_GROUPS
(G_OAK, G_BEECH, G_BIRCH, G_PINE, G_FIR, G_REDWOOD, G_CYPRESS, G_OLIVE, G_HOLM_OAK, G_CLIFF, G_LEAFOFF_N,
 G_LEAFOFF_S) = range(len(BASE_GROUPS), len(GROUPS))
(G_DECIDUOUS, G_CONIFER, G_SHRUB, G_ROCK, G_PINE_WEST, G_PALM, G_JUNIPER, G_DESERT_SHRUB, G_DESERT_ROCK,
 G_OAK_WEST, G_TROPICAL, G_MEDITERRANEAN, G_CONIFER_CLUMP, G_DECIDUOUS_CLUMP, G_OAK_WEST_CLUMP,
 G_MEDITERRANEAN_CLUMP, G_VINE, G_STRAW_N, G_STRAW_S, G_SILAGE_N, G_SILAGE_S, G_EUCALYPTUS, G_EUCALYPTUS_CLUMP,
 G_POPLAR, G_CREOSOTE, G_VINE_ROW, G_NZ_BROADLEAF, G_NZ_EVERGREEN, G_NZ_PINE, G_NZ_PALM, G_NZ_SHRUB_NORTH,
 G_NZ_SHRUB_SOUTH, G_NZ_BROADLEAF_CLUMP) = range(33)
# Far clumps (GitHub #1074, "trees cost too much"; the asset survey 2026-11-10): a forest's canopy trees gathered on a
# world-fixed grid of about CLUMP_CELL_M squares (a whole number of them a geotile: none straddles two); a square with
# CLUMP_MIN of them gets one item of a stock clump shape (trees.lua's *_clump groups: East Coast USA's
# tree_douglasfir_group_low / tree_oak_forest_group / tree_beech_forest_group, West Coast USA's oak_a_distant, Italy's
# holm_oak_filler_center, 4-8 trees each, the materials of the single trees they stand for). The mod shows the clump
# beyond its near ring (trees.lua CLUMP_M) and the square's trees, flagged by a negative scale, only within it: a far
# forest tile of ~900 single trees becomes ~150 clumps. Other groups (palms, junipers, tropical trees) stay single.
CLUMP_OF = {G_CONIFER: G_CONIFER_CLUMP, G_PINE_WEST: G_CONIFER_CLUMP, G_DECIDUOUS: G_DECIDUOUS_CLUMP,
            G_OAK_WEST: G_OAK_WEST_CLUMP, G_MEDITERRANEAN: G_MEDITERRANEAN_CLUMP, G_EUCALYPTUS: G_EUCALYPTUS_CLUMP,
            G_NZ_BROADLEAF: G_NZ_BROADLEAF_CLUMP, G_NZ_EVERGREEN: G_MEDITERRANEAN_CLUMP,   # (holm oaks' own filler)
            G_NZ_PINE: G_CONIFER_CLUMP}
CLUMP_GROUPS = tuple(sorted(set(CLUMP_OF.values())))
CLUMP_CELL_M = 18.0
CLUMP_MIN = 3
CLUMP_ROWS_MAX = 2000       # clump rows a tile sends at most (beside TILE_ROWS_MAX's single items)
CLUMP_R_K, CLUMP_R_C = 0.3, 2.0     # a clump's radius (ground m): CLUMP_R_K * height + CLUMP_R_C
# A far clump keeps its footprint off the carriageways (the user, 2026-11-16: "take into consideration if the road is
# blocked by other buildings or trees"): a forest road through a square had the square's one clump, 6-10 m across, on
# its lanes, seen from afar until the single trees took over near it. Stock East Coast USA keeps its group shapes 5-10 m
# off a drivable road's edge (centre to edge, p5: tree_douglasfir_group 5.7 m, tree_beech_forest_group 5.1 m,
# tree_douglasfir_group_low 10.4 m). Its reach: the road's half width (drawn or its class's, the wider) + a margin by
# class (CLUMP_ROAD_MARGIN_M, else CLUMP_ROAD_MARGIN_DEFAULT_M). A square whose clump reaches in is split along that
# road's line; each side's clump is moved straight off the roads by up to CLUMP_SHIFT_M, else its trees stay single
# (shown far as they were before the clumps). earthfast.veg_clumps
CLUMP_ROAD_MARGIN_M = {"motorway": 3.0, "motorway_link": 2.0, "trunk": 2.5, "trunk_link": 1.5, "primary": 2.0,
                       "primary_link": 1.0, "secondary": 1.5, "tertiary": 1.0}
CLUMP_ROAD_MARGIN_DEFAULT_M = 0.5
CLUMP_SHIFT_M = 4.0
# The Mediterranean basin's Cs climates (Beck et al.'s Koppen-Geiger classes 8-10: Csa, Csb, Csc) inside its box: holm
# and cork oaks, olives, maritime pines, cypresses (Italy's stock trees, trees.lua's "mediterranean"; the asset survey
# 2026-11-10 found them loaded with Italy's folder but unused). California's Cs keeps the West Coast's own groups.
MED_KOPPEN = (8, 9, 10)
MED_BOX = (28.0, -10.5, 46.5, 42.0)         # south, west, north, east
# More regional trees (the asset survey 2026-11-10, the stock shapes the flora supports; earthfast.regional_groups):
# - Australia: eucalypts most of its trees (West Coast USA's eucalyptus_double / _tall, eucalyptus_group far).
# - Temperate Europe's river banks: a share of the broadleaves within RIPARIAN_M of water are poplars (Automation Test
#   Track's s_poplar_large: the black and hybrid poplars along the Loire, the Po, the Danube; willows and alders have no
#   stock shape).
# - North America's hot deserts (Koppen BWh, Beck et al. class 4: the Mojave, Sonoran and Chihuahuan): most desert
#   shrubs are creosote bushes (Automation Test Track's shrub_a-c, the creosote of West Coast USA's desert).
ZONE_MED, ZONE_RIPARIAN, ZONE_HOT_DESERT = 1, 2, 3
RIPARIAN_BOX = (42.0, -10.0, 60.0, 30.0)
RIPARIAN_M = 30.0
HOT_DESERT_KOPPEN = (4,)
HOT_DESERT_BOX = (22.0, -120.0, 38.5, -98.0)
ROAD_CLEAR_M = 1.5          # trees kept this far off a road's edge (its width by class below)
TREE_PIT_M = 0.4            # m past a road's edge (+ the push's 0.6) where a top over the road lands: a sidewalk's
                            # tree pit by the curb (pushed out of the full corridor, Boston Street's trees landed on the
                            # row houses at the back of the sidewalk and all went; Mapillary: one every ~8 m, 2026-10-17)
PATH_CLASSES = {"footway", "path", "steps", "cycleway", "bridleway", "pedestrian"}   # no corridor: street trees
                            # stand in the sidewalk (mapped as a footway: Boston Street's row sat on its line)
ROAD_HALF_WIDTH_M = {"motorway": 7.0, "trunk": 6.0, "primary": 5.5, "secondary": 5.0, "tertiary": 4.5,
                     "residential": 4.0, "service": 3.0, "unclassified": 3.5, "living_street": 3.0}
ROAD_HALF_DEFAULT_M = 2.5
SCATTER_CELL_M = 6.0        # the hashed scatter's grid (one candidate per cell)
# class: (bush, rock). Tree cover (10) gets an understory (Columbia's photos: forest edges are thickets
# of shrubs and vines under the trees; ours were bare ground between trunks), also under the canopy.
SCATTER_P = {10: (0.30, 0.0), 20: (0.10, 0.04), 30: (0.01, 0.003), 60: (0.0, 0.08), 100: (0.02, 0.02)}
UNDERSTORY = 10
BUILT_NEAR_M = 60.0         # bare ground with built-up land this far around gets no scatter (squares, lots)
# Rocks on bare ground lie on slopes, outcrops and fans, not on flat playas, salt pans and dry lake beds (the
# Bonneville Salt Flats had a rock every ~75 m2, the user 2026-10-20; photos: a bare white crust for miles). A bare
# cell's rock is kept with the share of the ground's slope between these (the DEM ROCK_SLOPE_D m either side, at
# ROCK_SLOPE_ZOOM: coarse tiles, few downloads); without a DEM, as before.
ROCK_SLOPE = (0.02, 0.10)
BARREN_NEAR_M = 20.0        # m: a canopy top on bare ground or snow needs vegetated land this near (_build)
ROCK_SLOPE_D = 40.0
ROCK_SLOPE_ZOOM = 12
# Forest edges along roads in humid country (Columbia's photos: a wall of shrubs, saplings and vines from the
# ground up, where ours showed bare trunks over grass): a denser band of bigger bushes within EDGE_M of a road.
EDGE_M = 7.0
EDGE_CELL_M = 3.0
EDGE_P = 0.4
MEM_CELLS = 16
SHORT_RETRY_S = 60.0         # a cell built short of an input (Vegetation._short) is built again after this
BUILD_SOON_MAX = 64          # cells build_soon keeps queued (the generated ground's blocks outside the warm-up)
WARM_M = 1200.0              # cells within this of the player are built ahead (warm_around)
WC = {"tree": 10, "shrub": 20, "grass": 30, "crop": 40, "built": 50, "bare": 60, "snow": 70,
      "water": 80, "wetland": 90, "mangrove": 95, "moss": 100}


@dataclass
class Items:
    lon: np.ndarray
    lat: np.ndarray
    height: np.ndarray          # m (trees: the CHM top; bushes and rocks: their size)
    radius: np.ndarray          # m (crown / footprint)
    kind: np.ndarray            # uint8 KIND_*
    group: np.ndarray           # uint8 GROUPS index
    rank: np.ndarray            # float32 in [0, 1): thinning (a level shows those below its threshold)
    yaw: np.ndarray             # degrees
    scale: np.ndarray           # size variation (around 1)
    # where each item comes from (natural.py: the evidence model's source ranks, natural.S_*), only while a
    # BNE_NATURAL_* switch the cells see is on (None otherwise: the cells' files as before): its being and place,
    # its species / group, its height
    source: np.ndarray = None
    gsource: np.ndarray = None
    hsource: np.ndarray = None

    def __len__(self):
        return len(self.lon)

    def take(self, sel):
        out = Items(*(getattr(self, f)[sel] for f in ("lon", "lat", "height", "radius", "kind", "group",
                                                      "rank", "yaw", "scale")))
        if self.source is not None:
            out.source, out.gsource, out.hsource = self.source[sel], self.gsource[sel], self.hsource[sel]
        return out


def _hash01(a, b, salt):
    """Deterministic uniform [0, 1) from two integer arrays and a salt."""
    a = np.asarray(a, np.uint64)
    b = np.asarray(b, np.uint64)
    x = a * np.uint64(0x9E3779B97F4A7C15) ^ (b + np.uint64(salt)) * np.uint64(0xC2B2AE3D27D4EB4F)
    x ^= x >> np.uint64(31)
    x *= np.uint64(0xBF58476D1CE4E5B9)
    x ^= x >> np.uint64(29)
    return (x >> np.uint64(11)).astype(np.float64) / float(1 << 53)


def _merc_k(lat):
    """Web Mercator length per tuned length at latitude lat (1 at MERC_REF_LAT, 2.14 at 69 N, 0.77 at the equator)."""
    c = dmath.cos(dmath.radians(min(abs(float(lat)), 85.0)))
    return dmath.cos(dmath.radians(MERC_REF_LAT)) / max(c, 0.05)


def _shift_max(a, r):
    """The maximum over the disc of radius r around each pixel ((dj - r)^2 + (di - r)^2 <= r * r + r; outside the
    array -inf; float32). earthfast disc_max (2026-10-23: the numpy version's full-array pass per disc offset)."""
    fast.require(64, "disc_max")
    return fast._ef.disc_max(np.ascontiguousarray(a, np.float32), int(r))


def _dilate(m, r):
    """Bool mask grown by r pixels (a square window, separable)."""
    out = m.copy()
    for axis in (0, 1):
        acc = out.copy()
        for k in range(1, r + 1):
            acc[tuple(slice(k, None) if a == axis else slice(None) for a in range(2))] |= \
                out[tuple(slice(None, -k) if a == axis else slice(None) for a in range(2))]
            acc[tuple(slice(None, -k) if a == axis else slice(None) for a in range(2))] |= \
                out[tuple(slice(k, None) if a == axis else slice(None) for a in range(2))]
        out = acc
    return out


def _dry_west(lat, lon):
    lat, lon = np.asarray(lat), np.asarray(lon)
    return (lon < -102.0) & (lat > 25.0) & (lat < 46.0) & ~((lon < -121.0) & (lat > 37.0))


def regional(group, height, lat, lon, lcls, u, riparian=None):
    """The groups of a region (the stock maps' species: West Coast USA's pines, oaks and palms, Utah's junipers
    and desert bushes, Johnson Valley's rocks, Jungle Rock Island's palms and tropical trees) from the generic
    ones, by a coarse climate from the position and the land cover class at the item (until a species map): the Rust
    kernel earthfast.regional_groups (its rules there). u: a hashed [0, 1) per item; riparian: per item, within
    RIPARIAN_M of water (None: none). Pure."""
    fast.require(201, "regional_groups")
    f64 = np.float64
    n = np.size(group)
    bc = lambda a, t: np.ascontiguousarray(np.broadcast_to(np.asarray(a, t), (n,)))     # noqa: E731
    la, lo = bc(lat, f64), bc(lon, f64)
    return np.asarray(fast._ef.regional_groups(
        bc(group, np.uint8), bc(height, f64), la, lo, bc(lcls, np.uint8), bc(u, f64),
        [G_DECIDUOUS, G_CONIFER, G_SHRUB, G_ROCK, G_PINE_WEST, G_PALM, G_JUNIPER, G_DESERT_SHRUB, G_DESERT_ROCK,
         G_OAK_WEST, G_TROPICAL], [WC["shrub"], WC["bare"], WC["grass"], WC["built"]],
        zones(la, lo, None if riparian is None else bc(riparian, bool)),
        [G_MEDITERRANEAN, G_EUCALYPTUS, G_POPLAR, G_CREOSOTE]), np.uint8)


def _leaf_share(code, share):
    """The conifer share from the forests' leaf codes (natural_leaf_share: needleleaved 0.9, broadleaved 0.1, mixed
    1/2, else share)."""
    return np.asarray(natural.require().natural_leaf_share(np.ascontiguousarray(code, np.uint8),
                                                           np.ascontiguousarray(share, np.float64)))


def _leaf_typed(code):
    """Where the forests' leaf codes give a leaf type (needle-, broad- or mixed-leaved: natural_leaf_share's prior, not
    the region's share, chose conifer or broadleaf): nz_groups keeps that choice."""
    return (np.asarray(code, np.uint8) & 3) != 0


def _leaf_groups(group, code, lat):
    """The groups after the forests' leaf cycle (natural_leaf_groups): evergreen broadleaves holm oaks; with
    BNE_NATURAL_LEAF=season the deciduous broadleaves bare in their winter (leafoff_n / leafoff_s)."""
    n = len(group)
    return np.asarray(natural.require().natural_leaf_groups(
        np.ascontiguousarray(group, np.uint8), np.ascontiguousarray(code, np.uint8),
        np.ascontiguousarray(np.broadcast_to(np.asarray(lat, np.float64), (n,))), G_DECIDUOUS, G_HOLM_OAK,
        [G_DECIDUOUS, G_POPLAR, G_OAK_WEST], [G_LEAFOFF_N, G_LEAFOFF_S], bool(natural.SEASON),
        natural.TROPICS_LAT), np.uint8)


# New Zealand's trees (2026-11-27: the eastern US's oaks, aspens and firs are not native there, and Jungle Rock
# Island's plants suit its north but not its south): stock shapes, mixed by latitude (trees.lua's nz_* groups): tropical
# broadleaves (Jungle Rock) in the north giving way to dark evergreens (Italy's holm and cork oaks, standing in for the
# southern beeches), radiata pine (West Coast USA's) and, low down, a few palms (for the nikau, gone before the middle of
# the South Island). Towns keep some European trees, more in the south. A first mix, to be tuned by eye.
NZ_BOX = (-47.6, 166.0, -34.0, 179.0)       # south, west, north, east (buildings.region_style's)
NZ_TREES = (G_NZ_BROADLEAF, G_NZ_EVERGREEN, G_NZ_PINE, G_NZ_PALM)
NZ_MIX_LAT = (36.0, 39.5, 42.5, 43.5, 45.5)             # degrees south; between them in proportion
NZ_MIX = ((0.65, 0.12, 0.15, 0.08), (0.45, 0.35, 0.15, 0.05), (0.20, 0.60, 0.18, 0.02), (0.15, 0.67, 0.18, 0.00),
          (0.05, 0.75, 0.20, 0.00))                     # the shares of NZ_TREES at each
NZ_NORTH_SOUTH = (36.0, 45.5)
NZ_TOWN_DECIDUOUS = (0.10, 0.35)    # built-up land's European trees, north and south
NZ_PLANTATION_PINE = 0.9            # the share of a mapped needle-leaved forest's trees that are pines (radiata
                                    # plantations; a polygon is drawn coarser than its stands, as _leaf_share)
NZ_PALM_MAX_M = 300.0               # palms stand on ground under this


def nz_groups(group, lat, lon, lcls, u, town_u, leaf=None):
    """The groups of New Zealand's items (inside NZ_BOX; elsewhere unchanged) from regional()'s: its trees by NZ_MIX
    at their latitude, built-up land's partly left European; its bushes the north's or the south's (a share falling
    southward). Desert bushes and rocks, which regional() gives dry-looking land north of 42, are New Zealand's scrub
    and stone. u, town_u: two hashed [0, 1) per item. leaf (None: no item): True where the map says the tree's leaf
    type, which is then kept (a conifer a pine, a broadleaf one of the broad-leaved trees). Pure."""
    group = np.asarray(group, np.uint8)
    n = len(group)
    lat, lon = (np.broadcast_to(np.asarray(a, np.float64), (n,)) for a in (lat, lon))
    out = group.copy()
    nz = _in_box(lat, lon, NZ_BOX)
    if not nz.any():
        return out
    alat = np.abs(lat)
    mix = np.column_stack([dnp.interp(alat, NZ_MIX_LAT, [m[k] for m in NZ_MIX]) for k in range(len(NZ_TREES))])
    tree = nz & ((group == G_DECIDUOUS) | (group == G_CONIFER))
    town = tree & (np.asarray(lcls) == WC["built"]) \
        & (np.asarray(town_u) < dnp.interp(alat, NZ_NORTH_SOUTH, NZ_TOWN_DECIDUOUS))
    pick = np.minimum((np.asarray(u)[:, None] >= np.cumsum(mix, axis=1)).sum(1), len(NZ_TREES) - 1)
    out[tree] = np.asarray(NZ_TREES, np.uint8)[pick[tree]]
    out[town] = G_DECIDUOUS
    if leaf is not None:
        said = tree & np.asarray(leaf, bool)
        broad = said & (group == G_DECIDUOUS) & ~town
        share = mix[:, 0] / (mix[:, 0] + mix[:, 1])          # (of the two broad-leaved: NZ_TREES' first two)
        out[broad] = np.where(np.asarray(u)[broad] < share[broad], G_NZ_BROADLEAF, G_NZ_EVERGREEN)
        out[said & (group == G_CONIFER)] = G_NZ_PINE
    shrub = nz & ((group == G_SHRUB) | (group == G_DESERT_SHRUB))
    north = np.asarray(u) < dnp.interp(alat, NZ_NORTH_SOUTH, (1.0, 0.0))
    out[shrub & north] = G_NZ_SHRUB_NORTH
    out[shrub & ~north] = G_NZ_SHRUB_SOUTH
    out[nz & (group == G_DESERT_ROCK)] = G_ROCK
    return out


def _near_nz(lat, lon):
    """Whether any point is inside NZ_BOX: elsewhere nz_groups changes nothing, and its hashes are not made."""
    lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
    return lat.size > 0 and bool(_in_box(lat, lon, NZ_BOX).any())


def _in_box(lat, lon, box):
    return (lat >= box[0]) & (lat <= box[2]) & (lon >= box[1]) & (lon <= box[3])


def zones(lat, lon, riparian=None):
    """Per point: its regional zone for earthfast.regional_groups (ZONE_*; 0 none)."""
    lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
    z = np.where(mediterranean(lat, lon), ZONE_MED, 0).astype(np.uint8)
    if riparian is not None:
        z[(z == 0) & np.asarray(riparian, bool) & _in_box(lat, lon, RIPARIAN_BOX)] = ZONE_RIPARIAN
    box = _in_box(lat, lon, HOT_DESERT_BOX)
    if box.any():
        import climate
        hot = np.zeros(len(lat), bool)
        hot[box] = np.isin(climate.koppen_many(lat[box], lon[box]), HOT_DESERT_KOPPEN)
        z[hot & (z == 0)] = ZONE_HOT_DESERT
    return np.ascontiguousarray(z)


def mediterranean(lat, lon):
    """Per point: in the Mediterranean basin's Cs climates (MED_KOPPEN inside MED_BOX)."""
    lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
    box = (lat >= MED_BOX[0]) & (lat <= MED_BOX[2]) & (lon >= MED_BOX[1]) & (lon <= MED_BOX[3])
    out = np.zeros(lat.shape, bool)
    if box.any():
        import climate
        out[box] = np.isin(climate.koppen_many(lat[box], lon[box]), MED_KOPPEN)
    return np.ascontiguousarray(out)


def _north_america(lat, lon):
    lat, lon = np.asarray(lat), np.asarray(lon)
    return (lat > 24.0) & (lon > -170.0) & (lon < -50.0)


def _conifer_share(lat, lon):
    """Limit generic conifers in deciduous woods year-round, before height and explicit forest tags.
    Leave room for scattered or planted conifers (4%) and for local variation (up to 1.5 times the
    mapped evergreen fraction). Never increase the regional estimate. Where there is no map coverage,
    fmin takes just the regional estimate."""
    regional_share = _regional_conifer_share(lat, lon)
    evergreen = leaftype.evergreen_share(lat, lon)
    return np.fmin(regional_share, np.maximum(0.04, 1.5 * evergreen))


def _regional_conifer_share(lat, lon):
    """The regional share of conifers before local forest cover. Beyond North America
    (2026-10-15: Douglas firs stood in Punjab's fields): few in the tropics and subtropics, the pines of the
    Mediterranean, the boreal north."""
    lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
    west = lon < -100.0
    share = np.where(west, 0.7, 0.2)
    share = np.where(np.abs(lat) > 45.0, np.maximum(share, 0.6), share)
    alat = np.abs(lat)
    other = np.where(alat < 23.5, 0.02, np.where(alat < 35.0, 0.08, np.where(alat <= 45.0, 0.2, share)))
    mediterranean = (lat > 30.0) & (lat < 46.0) & (lon > -10.0) & (lon < 40.0)
    other = np.where(mediterranean, 0.3, other)
    return np.where(_north_america(lat, lon), share, other)


@dataclass
class _PathClearance:
    frame: object = None
    blockers: tuple = ()


def _plain(o):
    """json.dumps's default for the cell key (Vegetation._folder): a set as its sorted list; anything else not plain
    raises (no key rather than one that differs from run to run, such as an object's repr)."""
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    raise TypeError(f"not a plain value in the cell key: {type(o).__name__}")


def rs_cells(road_layers):
    """The home cells (roads._home_cells: a road's first point's cell, any distance away: a segment is kept whole in
    every cell it touches) of the roads of road_layers the aerial may judge (roadsurf.candidates), sorted: whose
    verdicts (roadsurf) can change their widths and sidewalks, so the masks (Codex r384-vegkey r2 P1)."""
    import roadsurf
    if not roadsurf.ON:
        return []
    import roads as roadsmod
    out = set()
    for f in road_layers:
        if f is None or not len(f.kind):
            continue
        cand = np.flatnonzero(roadsurf.candidates(f))
        if len(cand):
            homes = roadsmod._home_cells(f)
            out.update(str(homes[i]) for i in cand.tolist())
    return sorted(out)


def rs_tag(cells):
    """"" or the digest of the verdicts the cells hold now (roadsurf.cells_tags)."""
    import roadsurf
    if not cells or not roadsurf.ON:
        return ""
    t = roadsurf.cells_tags(cells)
    return t[0] if t else ""


class Vegetation:
    _AUTO = object()                    # (a folder argument not given: _folder's now)

    def __init__(self, md, cache_dir=None):
        self.md = md
        self.dem = None                 # (set by the server: rocks on bare ground by slope, ROCK_SLOPE)
        self.surface = self.widths = None   # (set by the server: the roads' drawn widths, roads.road_specs)
        self.dir = os.path.join(cache_dir, "vegetation", f"v{VERSION}") if cache_dir else None
        import standalonepaths
        self._standalone_paths = standalonepaths.enabled()
        self._mem = OrderedDict()       # (folder, x, y) -> Items (_folder: the inputs' key)
        self._short_at = {}             # the _mem keys built short (_short): (time.monotonic() when built, the least s it is kept: _load)
        self._lock = threading.Lock()
        self._cell_locks = {}
        self._tl = threading.local()    # per build thread: .short (a read the build made failed: _load keeps no cell)
        self._key_warned = False
        self._warm_at, self._warm_thread = None, None   # warm_around's latest (lat, lon, radius_m), for the warm thread
        self._warm_cv = threading.Condition()
        self._on_disk = set()           # the cell files ready() found (the warm thread's: each file checked once)
        self._soon = OrderedDict()      # build_soon's cells (x, y), oldest first, at most BUILD_SOON_MAX

    def cell(self, key):
        """The Items of map-data cell key ((z, x, y) or CellKey). A cell built short of an input (_short) serves this
        session, not kept, and whatever takes it is not kept either (revisit.fault); it is built again after
        SHORT_RETRY_S."""
        k = (int(key[1]), int(key[2]))
        folder = self._folder()
        mk = (folder,) + k
        with self._lock:
            got = self._mem_hit(mk)
            if got is not None:
                return got
            lock = self._cell_locks.setdefault(k, threading.Lock())
        with lock:
            with self._lock:
                got = self._mem_hit(mk)
                if got is not None:
                    return got
            self._tl.short = False
            self._tl.keep_s = 0.0
            items = self._load(*k, folder=folder)
            short = bool(getattr(self._tl, "short", False))
            with self._lock:
                self._mem[mk] = items
                self._mem.move_to_end(mk)
                if short:
                    self._short_at[mk] = (time.monotonic(), self._tl.keep_s)
                else:
                    self._short_at.pop(mk, None)
                while len(self._mem) > MEM_CELLS:
                    self._short_at.pop(self._mem.popitem(last=False)[0], None)
            return items

    def _mem_hit(self, mk):
        """(self._lock held) The cell kept in memory under mk, or None. A short one faults the taker's build (it is not
        kept either); past SHORT_RETRY_S it is dropped, to be built again."""
        if mk not in self._mem:
            return None
        if mk in self._short_at:
            if self._short_over(mk):
                del self._mem[mk]
                del self._short_at[mk]
                return None
            revisit.fault(here=True)
        self._mem.move_to_end(mk)
        return self._mem[mk]

    def _short_over(self, mk):
        """(self._lock held) Is the cell kept under mk one built short whose time to be built again has come:
        SHORT_RETRY_S, longer when all it was short of are measured layers that are not asked for again before
        (_load)?"""
        got = self._short_at.get(mk)
        return got is not None and time.monotonic() - got[0] > max(SHORT_RETRY_S, got[1])

    def warm_around(self, lat, lon, radius_m=WARM_M):
        """Build the cells within radius_m of (lat, lon) in the background (nearest first): the tiles
        near a teleport's destination then find them ready instead of waiting ~3.5 s each. The event loop's, at every
        pose: only the place is kept here, the warm thread picks the cells (their file checks, up to 64 a pose, held
        the loop on a busy hard drive: GitHub #1054)."""
        with self._warm_cv:
            self._warm_at = (lat, lon, radius_m)
            if self._warm_thread is None:
                self._warm_thread = threading.Thread(target=self._warm_loop, daemon=True, name="veg-warm")
                self._warm_thread.start()
            self._warm_cv.notify()

    def build_soon(self, key):
        """Build cell key in the background: the warm thread, after the cells round the player (warm_around), behind
        the pacer like them. The generated ground's (genground._ask_trees): a block's photo waits for its cells, which
        the pose's warm-up may never reach. Bounded: BUILD_SOON_MAX, the oldest dropped (asked again after its
        backoff). True when queued (False: built already)."""
        if self.ready(key):
            return False
        k = (int(key[1]), int(key[2]))
        with self._warm_cv:
            if k not in self._soon:
                self._soon[k] = None
                while len(self._soon) > BUILD_SOON_MAX:
                    self._soon.popitem(last=False)
            if self._warm_thread is None:
                self._warm_thread = threading.Thread(target=self._warm_loop, daemon=True, name="veg-warm")
                self._warm_thread.start()
            self._warm_cv.notify()
        return True

    def _warm_cells(self, lat, lon, radius_m):
        """The cells within radius_m of (lat, lon) not built yet, nearest first (the warm thread's: file checks)."""
        d = radius_m / 111320.0
        dl = d / max(dmath.cos(math.radians(lat)), 0.01)
        try:
            keys = mapcells.cells_for_bbox(lat - d, lon - dl, lat + d, lon + dl, max_cells=64)
        except ValueError:
            return []
        keys = sorted(keys, key=lambda k: dnp.sq(k.center()[0] - lat) + dnp.sq((k.center()[1] - lon) * dmath.cos(math.radians(lat))))
        folder = self._folder()         # (the inputs' key once for the place's cells)
        return [(int(k.x), int(k.y)) for k in keys if not self.ready(k, folder)]

    def _warm_loop(self):
        cells = []
        while True:
            pacer.hold()                # (a teleport's first block first)
            with self._warm_cv:
                while not cells and self._warm_at is None and not self._soon:
                    self._warm_cv.wait()
                at, self._warm_at = self._warm_at, None
            if at is not None:          # a newer place: its nearest cells first
                cells = self._warm_cells(*at)
            if cells:
                x, y = cells.pop(0)
            else:                       # (then build_soon's, oldest first)
                with self._warm_cv:
                    if not self._soon:
                        continue
                    (x, y), _ = self._soon.popitem(last=False)
            try:
                if self.ready((mapcells.ZOOM, x, y)):
                    continue            # (built before: on disk)
                self.cell((mapcells.ZOOM, x, y))
            except Exception as e:
                import netfetch
                if isinstance(e, netfetch.HostUnavailable):
                    # (a host's circuit breaker open, or offline: expected, and the cell is built when it is asked
                    # for; a traceback a cell was the first week's third most frequent error, ~5.5k)
                    log.debug("vegetation: warming cell %s skipped: %s", (x, y), e)
                else:
                    log.exception("vegetation: building cell %s", (x, y))

    def ready(self, key, folder=_AUTO):
        """Is cell key built (in memory, or its file for the inputs now: _folder)?"""
        k = (int(key[1]), int(key[2]))
        if folder is Vegetation._AUTO:
            folder = self._folder()
        with self._lock:
            mk = (folder,) + k
            if mk in self._mem:
                # (a cell built short is not ready past SHORT_RETRY_S: the warm thread and genground's build_soon then
                # build it again, which cell() alone did; Codex r384-vegkey P2)
                return not self._short_over(mk)
        p = self._path(*k, folder=folder)
        if p is None:
            return False
        if p in self._on_disk:
            return True
        if os.path.exists(p):
            self._on_disk.add(p)        # (the warm thread asks at every new place: each cell's file checked once)
            return True
        return False

    def _ident(self):
        """Every input a cell's items depend on beyond its map data's bytes and the code (VERSION), as plain values
        (the same on Linux and Windows, from run to run): the map data's identity (MapData.versions: the Overture
        release, the map source, the weekly OSM tag build the roads' lanes and widths come from, the land cover's and
        canopy's releases, the elevation, the road switches), the build switches (revisit.switches_key: every BNE_*, the
        natural features' and the raceway digs' too), the forest type maps' digests, the natural features' version
        (natural.veg_key), the roads'
        facts format (roads.road_specs' widths and sidewalks: the masks), and the server's settings: the measured
        widths (and their walls' version), the land cover's built-up rule, the DEM (slope rocks, cliffs, vineyard
        rows) and its provenance, the canopy's source (LidarBC's indexes). None: no key (no MapData.versions, or the
        aerial's verdicts live, BNE_ROADSURF_NOW): built, never kept."""
        versions = getattr(self.md, "versions", None)
        if versions is None:
            return None
        import roadsurf
        if roadsurf.ON and roadsurf.NOW:
            return None                 # (BNE_ROADSURF_NOW, a test switch: verdicts live, not fixed for the run)
        import germanroads
        import roads as roadsmod
        widths = None
        if self.widths is not None:
            import roadwidth
            widths = roadwidth.walls_folder()
        dem_id = None
        if self.dem is not None:
            import dem as demmod
            dem_id = demmod.provenance_id().split("-ep")[0]     # (the session's token: the folder's suffix, _folder)
        import mapdata
        # ("layers": the map data's own layer versions, MapData.path's roads file: not in MapData.versions; Codex
        # r384-vegkey P1)
        ident = {"md": versions(), "layers": dict(mapdata.LAYER_VERSIONS), "switches": revisit.switches_key(),
                 "forest": leaftype.forest_id(leaftype.PATHS),
                 "natural": natural.veg_key(),
                 "facts": [roadsmod.FACTS_FORMAT, roadsmod.MEASURED_SPECS, germanroads.VERSION],
                 "widths": widths,
                 "urban": self.surface is not None, "dem": dem_id,
                 "canopy": mapdata._source("canopy", "")[1]}       # (BNE_BC_CANOPY's indexes: Codex r384-vegkey r3 P1)
        # (the revisit namespace, the decision archive's state: a cell masked with an archive-on run's road answers
        # never read by an archive-off run, nor the other way; namespace (): the identity of before. tq557 iso-A,
        # Codex r4 P1-2)
        ns = revisit.namespace()
        if ns:
            ident["ns"] = list(ns)
        # (tq557 iso-F: a cell a release before masked with road answers it may have had from the decision archive:
        # never read again, whatever the namespace)
        ident["iso"] = revisit.ISO_EPOCH
        if self._standalone_paths:
            ident["standalone-paths-v7"] = getattr(self.surface, "urban", None) is not None
        return ident

    def _folder(self):
        """The cells' folder name for the inputs now (_ident: a hash of them; "-ep-<token>" in an elevation endpoint
        session, each start's own, cache.prune_endpoint_namespaces), or None: no disk cache, or no key."""
        try:
            ident = self._ident()
            if ident is None:
                return None
            text = json.dumps(ident, sort_keys=True, separators=(",", ":"), default=_plain)
        except Exception as e:          # (a cell then serves this session only)
            if not self._key_warned:
                self._key_warned = True
                log.warning("vegetation: no cell key (%s: %s): the cells are not kept", type(e).__name__, e)
            return None
        ep = ""
        if revisit.endpoint_session():
            tok = revisit.endpoint_token()
            ep = "-ep" + (f"-{tok}" if tok else "")
        return hashlib.sha256(text.encode()).hexdigest()[:24] + ep

    def _path(self, x, y, folder=_AUTO):
        """The cell's file under folder (_folder, now by default), or None (not kept)."""
        if folder is Vegetation._AUTO:
            folder = self._folder()
        if not self.dir or folder is None:
            return None
        return os.path.join(self.dir, folder, str(x), f"{y}.npz")

    def cell_ident(self):
        """The folder the cells are kept under now (the trees geotiles' key, blockworker.veg_geo), or None: not kept."""
        return self._folder()

    def peek(self, key):
        """The Items of cell key kept in memory under the inputs now, or None (nothing built, no fault)."""
        mk = (self._folder(), int(key[1]), int(key[2]))
        with self._lock:
            return self._mem.get(mk)

    def is_short(self, key):
        """Is cell key's in memory one built short of an input (_short: served, not kept, built again after
        SHORT_RETRY_S)?"""
        mk = (self._folder(), int(key[1]), int(key[2]))
        with self._lock:
            return mk in self._short_at

    @staticmethod
    def rs_of(items):
        """(home cells, verdicts' tag) items were built with (rs_cells, rs_tag): the trees geotiles keep them and check
        them as the cells do (blockworker.veg_geo)."""
        return getattr(items, "rs", None) or ([], "")

    def _short(self):
        """The cell being built read something short (a failed read, a layer not at hand, the DEM offline): it serves
        this session but is not kept (_load), nor is what is built from it (revisit.fault: the scopes this thread is
        in)."""
        self._tl.short = True
        revisit.fault(here=True)

    def _load(self, x, y, folder=_AUTO):
        if folder is Vegetation._AUTO:
            folder = self._folder()
        p = self._path(x, y, folder=folder)
        fields = ("lon", "lat", "height", "radius", "kind", "group", "rank", "yaw", "scale")
        if p and os.path.exists(p):
            # (a damaged file, empty or cut short after a crash: removed and built again, staging.read_npz)
            got = staging.read_npz(p, lambda f: _with_rs(_with_sources(Items(*(f[n] for n in fields)), f), f),
                                   "trees cell")
            # (the aerial's verdicts on its roads now, rs_tag of the home cells it was built with: another, a verdict
            # learned since, and it is built again)
            if got is not None and rs_tag(got.rs[0]) == got.rs[1]:
                return got
        self._tl.short = False
        self._tl.rs = []
        self._tl.late = []
        with revisit.scope() as b:
            items = self._build(x, y)
            if self._standalone_paths and self._folder() != folder:
                self._short()  # A first road read can pin a new revision during the build.
        cells = list(getattr(self._tl, "rs", []))
        items.rs = (cells, rs_tag(cells))
        # (a cell built short of an input: offline, a layer or the DEM not at hand, a failed read (_short, or any fault
        # of its scope) serves this session but is not kept, so the next one builds it whole (cristivasile's PR #295
        # for the DEM). No DEM at all, self.dem None, is a setting: in the key, _ident. Inputs that changed while it
        # was built: not kept under the old key)
        if not b.complete:
            self._tl.short = True
        # (measured layers that failed (_measured_late): short too, but where nothing else was missing a build before
        # they are asked for again finds the same: an outage at IGN had every French cell built again each minute)
        if self._tl.late:
            self._tl.keep_s = 0.0 if self._tl.short else max(self._tl.late)
            self._short()
        if p and not self._tl.short and self._folder() == folder:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "wb") as fh:
                extra = {n: getattr(items, n) for n in SOURCE_FIELDS} if items.source is not None else {}
                extra["rs_cells"] = np.array(items.rs[0], dtype=str)
                extra["rs_tag"] = np.array(items.rs[1])
                np.savez_compressed(fh, **{n: getattr(items, n) for n in fields}, **extra)
            staging.replace_cached(tmp, p)
        return items

    # --- the build ------------------------------------------------------------------------------
    def _specs(self, f):
        """roads.road_specs of features f as the roads are drawn (the server's land cover and measured widths)."""
        import roads as roadsmod
        try:
            # (a bus station's drive lanes as the map has them, as every road spec since tq410)
            return roadsmod.road_specs(f, getattr(self.surface, "urban", None), self.widths)
        except Exception as e:          # (the class widths alone; the cell not kept)
            log.debug("vegetation: road specs: %s: %s", type(e).__name__, e)
            self._short()
            return [None] * len(f.kind)

    # --- the measured layers that come per map cell (France: bdtopo.Source and its kin) ---
    MEASURED = ("bdtopo", "haie", "rpg")

    def _measured_start(self, key):
        """{name: source} of the MEASURED layers that cover cell key, their downloads started (the cell's own only)."""
        out = {}
        for name in self.MEASURED:
            src = getattr(self.md, name, None)
            if src is not None and src.wanted(key):
                src.prefetch([key])
                out[name] = src
        return out

    def _measured(self, sources, name, key):
        """The records of a layer _measured_start named, waited for a bounded time (bdtopo.Source.wait), or None: the
        cell is then served without them and not kept (_short; _measured_late when their download failed)."""
        src = sources[name]
        got = src.cached(key) if src.wait([key]) else None
        if got is None:
            self._measured_late(src.retry_in(key))
        return got

    def _measured_late(self, retry_s):
        """The cell being built is short of a measured layer that is not there for retry_s more seconds (0: it may
        come any moment, as any input a cell is short of)."""
        if retry_s > 0.0 and getattr(self._tl, "late", None) is not None:
            self._tl.late.append(retry_s)       # (_load says it short)
        else:
            self._short()

    def _measured_use(self, name, make, none):
        """make(), what a measured layer adds to the cell being built, or none when it fails (a native module without
        its function, a bad record): the cell has its other trees, and is not kept."""
        try:
            return make()
        except Exception as e:
            import bdtopo
            log.warning("vegetation: %s left out: %s: %s", name, type(e).__name__, e)
            self._measured_late(bdtopo.RETRY_S)
            return none

    def _build(self, x, y):
        paths = _PathClearance()
        items = self._build_items(x, y, paths)
        return items.take(_off_paths(items, paths.frame, paths.blockers)) if paths.blockers else items

    def _build_items(self, x, y, paths):
        key = (mapcells.ZOOM, x, y)
        cd = self.md.cell(key, layers=("canopy", "landcover", "buildings", "roads", "water"))
        chm = cd.layers.get("canopy")
        lc = cd.layers.get("landcover")
        if chm is None:
            return _empty()
        h = np.where(chm.data == (chm.nodata if chm.nodata is not None else 255), 0, chm.data).astype(np.float32)
        # pixel centres (EPSG:3857) of the CHM window, cut to the cell (the window may be larger)
        n_r, n_c = h.shape
        mx = chm.x0 + (np.arange(n_c) + 0.5) * chm.dx
        my = chm.y0 - (np.arange(n_r) + 0.5) * chm.dy
        lon0, lat0, lon1, lat1 = cd.bounds
        ex0, ey0 = _to3857(lon0, lat0)
        ex1, ey1 = _to3857(lon1, lat1)
        ci = (mx >= ex0) & (mx < ex1)
        rj = (my > ey0) & (my <= ey1)
        if not ci.any() or not rj.any():
            return _empty()
        # the blocked pixels: buildings, roads, water (on the CHM grid, with the neighbours' features)
        blocked = np.zeros(h.shape, bool)
        road = np.zeros(h.shape, bool)
        curb = np.zeros(h.shape, bool)      # the roads themselves (+ TREE_PIT_M): where a street tree may not land
        push = np.zeros((3,) + h.shape, np.float32)
        push[2] = np.inf
        deck = np.zeros(h.shape, bool)      # bridge decks (+ DECK_CLEAR_M): no tree on, beside or moved off one
        lon0_, lat0_, lon1_, lat1_ = cd.bounds
        near_water = np.zeros(h.shape, bool) if _in_box((lat0_ + lat1_) / 2, (lon0_ + lon1_) / 2, RIPARIAN_BOX) \
            else None                       # (within RIPARIAN_M of a river, lake or shore: riverside poplars)
        measured = self._measured_start(key)
        blds = []                           # (the 3 x 3 cells' buildings: the measured ones the map lacks, below)
        road_cells = []
        clump_roads = []                    # (the carriageways the far clumps keep off: clumps)
        lands = {}                          # (the natural features, natural.py: each cell's land layer; switches on)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                kk = (mapcells.ZOOM, x + dx, y + dy)
                try:
                    mapcells.check(kk)
                except ValueError:              # (off the grid: no neighbour there, every time)
                    continue
                try:
                    c2 = cd if (dx, dy) == (0, 0) else self.md.cell(kk, layers=("buildings", "roads", "water"))
                except Exception as e:          # a neighbour not at hand: its features unmasked (the cell not kept)
                    log.debug("vegetation: neighbour %s: %s", kk, e)
                    self._short()
                    continue
                _mask_polys(c2.layers.get("buildings"), blocked, chm, 1.0)
                blds.append(c2.layers.get("buildings"))
                _mask_polys(c2.layers.get("water"), blocked, chm, 0.0, kind=3)
                _mask_roads(c2.layers.get("roads"), road, chm, specs=self._specs, walks=True)
                _mask_roads(c2.layers.get("roads"), curb, chm, push, clear=TREE_PIT_M, specs=self._specs)
                _mask_decks(c2.layers.get("roads"), deck, chm, self._specs)
                got = _road_segs(c2.layers.get("roads"), h.shape, chm, CLUMP_ROAD_MARGIN_DEFAULT_M, self._specs,
                                 margins=CLUMP_ROAD_MARGIN_M)
                if got is not None:
                    clump_roads.append(got)
                if near_water is not None:
                    _mask_near(c2.layers.get("water"), near_water, chm, RIPARIAN_M)
                road_cells.append(c2.layers.get("roads"))
                if natural.VEG_ON and (natural.TREES or (dx, dy) == (0, 0)):
                    lands[(dx, dy)] = self._land(kk)
        if "bdtopo" in measured:            # (France's buildings the map lacks: bdtopo.extras draws them)
            import bdtopo
            recs = self._measured(measured, "bdtopo", key)
            _mask_polys(self._measured_use("bdtopo", lambda: bdtopo.tree_mask(recs, blds), None), blocked, chm, 1.0)
        try:                                # (the verdicts' home cells: the file's check, _load)
            self._tl.rs = rs_cells(road_cells)
        except Exception as e:              # (unknown: the cell not kept)
            log.debug("vegetation: road surface verdicts' cells: %s: %s", type(e).__name__, e)
            self._short()
        # the rounded corners of curbless junctions (roadcorners.py): no tree, bush or rock on their asphalt
        _mask_corners(road_cells, (road, curb), chm, cd.bounds, getattr(self.surface, "urban", None), self.widths)
        # smoothed heights (3 x 3 mean), then the local maxima by height band
        p = np.pad(h, 1, mode="edge")
        hs = sum(p[a:a + n_r, b:b + n_c] for a in range(3) for b in range(3)) / 9.0
        if self._standalone_paths:
            import pathlayout
            path_frame, path_box, path_parts = pathlayout.cell_parts(
                cd.bounds, road_cells, getattr(self.surface, "urban", None), self.widths)
            paths.frame = path_frame
            import pedestrianlighting
            sites = pedestrianlighting.path_sites(path_parts, road_cells, path_box, path_frame, self.md)
            paths.blockers = tuple(pathlayout.blockers(path_parts)) + tuple(
                (np.array([[x - .15, y], [x + .15, y]]), .35) for _, x, y, _, _ in sites)
        tops = np.zeros(h.shape, bool)
        k = _merc_k((lat0 + lat1) / 2)     # (the radii below in pixels at MERC_REF_LAT: scaled to the ground's)
        for lo_m, hi_m, r in ((BUSH_MIN_M, TREE_MIN_M, 1), (TREE_MIN_M, 8.0, 2), (8.0, 15.0, 3), (15.0, 1e9, 4)):
            band = (hs >= lo_m) & (hs < hi_m)
            if band.any():
                tops |= band & (hs >= _shift_max(hs, max(1, int(round(r * k)))))
        tops &= ~blocked
        tops[~rj, :] = False
        tops[:, ~ci] = False
        # street trees: a top over a road corridor (its crown overhangs the street) moves just out of it,
        # onto the verge / sidewalk by the curb, unless that lands on a building, water or another road
        tops &= ~deck                       # (over a deck: the crown of a tree below it, or none; not moved off it
        blocked |= deck                     # onto the river or the bank under the deck, East Pratt Street 2026-10-31)
        on_road = tops & road
        tops &= ~road
        rj_, ri_ = np.nonzero(on_road)
        if len(rj_):
            nc = np.rint(ri_ + push[0, rj_, ri_]).astype(np.int64)
            nr = np.rint(rj_ + push[1, rj_, ri_]).astype(np.int64)
            ok = (nc >= 0) & (nc < n_c) & (nr >= 0) & (nr < n_r)
            ok[ok] &= ~blocked[nr[ok], nc[ok]] & ~curb[nr[ok], nc[ok]]
            moved = np.zeros(h.shape, bool)
            moved[nr[ok], nc[ok]] = True
            moved[~rj, :] = False
            moved[:, ~ci] = False
            hs = hs.copy()
            hs[nr[ok], nc[ok]] = np.maximum(hs[nr[ok], nc[ok]], hs[rj_[ok], ri_[ok]])     # keep its height
            tops |= moved
        solid = blocked.copy()              # (buildings, water, decks: no mapped tree there, natural_trees)
        blocked |= road
        hedgerow = hedge_mask = None        # (France's mapped hedges, hedgerows.py: the canopy's tops on them are them)
        if "haie" in measured:
            import hedgerows
            haies = self._measured(measured, "haie", key)
            hedgerow, hedge_mask = self._measured_use(
                "haie", lambda: hedgerows.items(haies, chm, hs, blocked, cd.bounds), (None, None))
            if hedge_mask is not None:
                tops &= ~hedge_mask
        jj, ii = np.nonzero(tops)
        # one top per crown (flat crowns had several); a crown's radius in pixels as at MERC_REF_LAT (chm.dx / k), and
        # equal heights (a canopy raster upsampled into flat plateaus) ranked by a hash of the global pixel, not by
        # position: the position order left the tops of a plateau on a regular lattice, rows seen from afar
        gx0 = np.floor((mx[ii] + 20037508.342789244) / chm.dx).astype(np.int64)
        gy0 = np.floor((20037508.342789244 - my[jj]) / chm.dy).astype(np.int64)
        tie = (_hash01(gx0, gy0, 29) * 1e-3).astype(np.float32)
        jj, ii = _thin(jj, ii, hs[jj, ii] + tie, chm.dx, k)
        th = hs[jj, ii]
        tlon, tlat = _to4326(mx[ii], my[jj])
        is_tree = th >= TREE_MIN_M
        # the landcover class at each top (rocks / bushes scatter below)
        lcls = lc.sample(tlon, tlat) if lc is not None else np.zeros(len(tlon), np.uint8)
        is_tree &= lcls != WC["water"]
        # canopy heights on bare ground or permanent snow with no vegetated land around: the canopy map misreading
        # bright ground (the Bonneville Salt Flats had ~19k "trees" up to 21 m tall on bare salt, 2026-10-20). By
        # its definition bare land has under 10 % plant cover; an edge tree, or one by an oasis, has some within
        # BARREN_NEAR_M and stays
        barren = np.flatnonzero((lcls == WC["bare"]) | (lcls == WC["snow"])) if lc is not None else []
        if len(barren):
            k = max(0.05, float(dnp.cos(np.radians(tlat[barren[0]]))))
            dm = BARREN_NEAR_M / k
            near = np.zeros(len(barren), bool)
            for ox, oy in ((dm, 0.0), (-dm, 0.0), (0.0, dm), (0.0, -dm)):
                lo2, la2 = _to4326(mx[ii[barren]] + ox, my[jj[barren]] + oy)
                near |= ~np.isin(lc.sample(lo2, la2), (WC["bare"], WC["snow"], WC["water"]))
            keep = np.ones(len(jj), bool)
            keep[barren[~near]] = False
            jj, ii, th, tlon, tlat, lcls, is_tree = jj[keep], ii[keep], th[keep], tlon[keep], tlat[keep], lcls[keep], \
                is_tree[keep]
        own_land = lands.get((0, 0))
        mapped = None
        if natural.TREES:                   # the mapped trees (natural_trees): the canopy's tops that are them dropped
            mapped, keep = self._mapped_trees(lands, mx[ii], my[jj], hs, solid, road, curb, push, chm,
                                              (ex0, ey0, ex1, ey1), (lat0 + lat1) / 2)
            if not keep.all():
                jj, ii, th, tlon, tlat, lcls, is_tree = jj[keep], ii[keep], th[keep], tlon[keep], tlat[keep], \
                    lcls[keep], is_tree[keep]
        leaf = None
        if natural.LEAF:                    # the forests' leaf type / cycle on the canopy grid
            leaf = self._leaf_raster(x, y, own_land, chm, h.shape)
        # hashed choices keyed on the global pixel (z17 Web-Mercator index: the CHM grid)
        gx = np.floor((mx[ii] + 20037508.342789244) / chm.dx).astype(np.int64)
        gy = np.floor((20037508.342789244 - my[jj]) / chm.dy).astype(np.int64)
        u1, u2, u3, u4 = (_hash01(gx, gy, s) for s in (1, 2, 3, 4))
        share = _conifer_share(tlat, tlon) * np.clip(th / 12.0, 0.5, 1.2)
        code = leaf[jj, ii] if leaf is not None else None
        if code is not None:
            share = _leaf_share(code, share)
        conifer = u1 < share
        group = np.where(is_tree, np.where(conifer, G_CONIFER, G_DECIDUOUS), G_SHRUB).astype(np.uint8)
        group = regional(group, th, tlat, tlon, lcls, _hash01(gx, gy, 7),
                         riparian=None if near_water is None else near_water[jj, ii])
        if code is not None:
            group = _leaf_groups(group, code, tlat)
        if _near_nz(tlat, tlon):            # (a forest's leaf type kept: its prior chose conifer or broadleaf, _leaf_typed)
            group = self._nz(group, tlat, tlon, lcls, _hash01(gx, gy, 41), _hash01(gx, gy, 42),
                             None if code is None else _leaf_typed(code))
        if _in_box(tlat, tlon, NZ_BOX).any():
            # New Zealand's plantations: the forests the map calls needle-leaved are pines (the "land" layer's, read
            # here whether or not the natural-feature switches are on)
            codes = leaf if leaf is not None else self._leaf_raster(
                x, y, own_land if own_land is not None else self._land((mapcells.ZOOM, x, y)), chm, h.shape)
            if codes is not None:
                pine = is_tree & _in_box(tlat, tlon, NZ_BOX) & ((codes[jj, ii] & 3) == natural.LEAF_NEEDLE) \
                    & (_hash01(gx, gy, 43) < NZ_PLANTATION_PINE)
                group = np.where(pine, G_NZ_PINE, group).astype(np.uint8)
        kind = np.where(is_tree, KIND_TREE, KIND_BUSH).astype(np.uint8)
        jitter = chm.dx * 0.5
        tlon2, tlat2 = _to4326(mx[ii] + (u3 - 0.5) * jitter, my[jj] + (u4 - 0.5) * jitter)
        tree = Items(tlon2, tlat2, th.astype(np.float32), (0.12 * th + 1.0).astype(np.float32), kind, group,
                     _hash01(gx, gy, 5).astype(np.float32), (u2 * 360.0).astype(np.float32),
                     (0.85 + 0.3 * _hash01(gx, gy, 6)).astype(np.float32))
        # squares, pedestrian areas and parking lots: no scattered bushes or rocks (a real tree there stays).
        # An orchard keeps its planted rows and loses the canopy's trees inside it.
        paved = np.zeros(h.shape, bool)
        orchard = np.zeros(h.shape, bool)
        vines = np.zeros(h.shape, bool)
        lu = None
        try:
            cl = self.md.cell((mapcells.ZOOM, x, y), layers=("land_use", "infrastructure"))
            lu, inf = cl.layers.get("land_use"), cl.layers.get("infrastructure")
            if lu is not None and len(lu) and lu.attrs.get("subtype") is not None:
                _mask_polys(lu, paved, chm, 0.0, select=lu.attrs["subtype"].astype(str) == "pedestrian")
            if inf is not None and len(inf) and inf.attrs.get("class") is not None:
                _mask_polys(inf, paved, chm, 0.0,
                            select=np.isin(inf.attrs["class"].astype(str), ("parking", "bus_station")))   # (a bus station's yard: no bushes)
            if lu is not None and len(lu) and lu.attrs.get("class") is not None:
                lclass = lu.attrs["class"].astype(str)
                _mask_polys(lu, orchard, chm, 0.0, select=lclass == "orchard")
                _mask_polys(lu, vines, chm, 0.0, select=lclass == "vineyard")
        except Exception as e:                  # not at hand: scattered as before (the cell not kept)
            log.debug("vegetation: land use of %s: %s", (x, y), e)
            self._short()
        fields, planted_map = None, None    # (France's vineyards and orchards the map lacks: cropland.py)
        if "rpg" in measured:
            import cropland
            parcels = self._measured(measured, "rpg", key)
            fields = self._measured_use("rpg", lambda: cropland.layer(parcels, lu), None)
            if fields is not None:
                planted_map = orchard | vines       # (none of their rows on the map's own fields)
                fclass = fields.attrs["class"].astype(str)
                _mask_polys(fields, orchard, chm, 0.0, select=fclass == "orchard")
                _mask_polys(fields, vines, chm, 0.0, select=fclass == "vineyard")
        if paths.blockers:
            keep = _off_paths(tree, paths.frame, paths.blockers)
            tree, lcls = tree.take(keep), lcls[keep]
        if orchard.any():
            keep = _keep_off_mask(tree, orchard, chm)
            tree, lcls = tree.take(keep), lcls[keep]
        if vines.any():             # (the vines' own canopy read as bushes all over a vineyard: its rows stand there)
            keep = _keep_off_mask(tree, vines, chm) | (tree.height >= VINE_TREE_M)
            tree, lcls = tree.take(keep), lcls[keep]
        # (a clump moved off a road stays in this cell and off its buildings, water and decks: ClumpRoads)
        tree = clumps(tree, lcls, (lat0 + lat1) / 2,
                      roads=ClumpRoads(clump_roads, chm, blocked, (ex0, ey0, ex1, ey1)))
        nat_ground = None
        if natural.GROUND and own_land is not None:     # mapped sand / ice / bare rock for the scatter
            got = natural.ground_codes([own_land])
            if got:
                nat_ground = natural.code_raster(got, h.shape, (chm.x0, chm.y0, chm.dx, chm.dy))
        if hedge_mask is not None:          # (nothing scattered or planted in a mapped hedge)
            blocked = blocked | hedge_mask
        scatter = self._scatter(cd, lc, blocked | paved | orchard | vines, chm, hs, nat_ground)
        edge = self._edge(cd, lc, blocked | orchard | vines, road, chm, hs)
        bounds = (lon0, lat0, lon1, lat1)
        planted = orchard_items(lu, chm, blocked, bounds)
        hedges = farm_foliage(lu, chm, blocked, bounds)
        rows = vineyard_items(lu, chm, blocked, bounds, self._heights if self.dem is not None else None)
        if fields is not None:
            free = blocked | planted_map
            planted = _concat_all([planted, orchard_items(fields, chm, free, bounds)])
            rows = _concat_all([rows, vineyard_items(fields, chm, free, bounds,
                                                     self._heights if self.dem is not None else None)])
        bales = bale_items(lu, chm, blocked, bounds)
        extra = []
        if mapped is not None:
            extra.append(self._mapped_items(mapped, lc, leaf, chm, near_water, (lat0 + lat1) / 2))
        if hedge_mask is not None:
            if mapped is not None and len(extra[0]):    # (a tree OpenStreetMap maps in the hedge stands there itself)
                at = np.zeros(h.shape, bool)
                tx, ty = _to3857(extra[0].lon, extra[0].lat)
                at[np.clip(((chm.y0 - ty) / chm.dy).astype(np.int64), 0, n_r - 1),
                   np.clip(((tx - chm.x0) / chm.dx).astype(np.int64), 0, n_c - 1)] = True
                hedgerow = hedgerow.take(_keep_off_mask(hedgerow, _dilate(at, 1), chm))
            extra.append(hedgerow)
        if natural.CLIFFS and own_land is not None:
            extra.append(self._cliffs(own_land, solid, road, chm, (lat0 + lat1) / 2, (ex0, ey0, ex1, ey1)))
        if natural.VEG_ON:              # (the sources, natural.S_*: the mapped refine the measured and the inferred)
            S = natural
            gs = S.S_PRIOR
            if leaf is not None and len(tree):      # (a canopy tree's kind: its forest's mapped leaf type, else the region's)
                tx, ty = _to3857(tree.lon, tree.lat)
                c_ = np.clip(np.floor((tx - chm.x0) / chm.dx).astype(np.int64), 0, leaf.shape[1] - 1)
                r_ = np.clip(np.floor((chm.y0 - ty) / chm.dy).astype(np.int64), 0, leaf.shape[0] - 1)
                gs = np.where(leaf[r_, c_] != 0, S.S_MAPPED, S.S_PRIOR)
            _sourced(tree, S.S_MEASURED, gs, S.S_MEASURED)      # (the canopy model's tops)
            _sourced(scatter, S.S_PRIOR)                        # (hashed by the land cover's class)
            _sourced(edge, S.S_PRIOR)
            for part in (planted, hedges, rows):                # (rules on mapped land use: orchards, fields, vines)
                _sourced(part, S.S_DERIVED, S.S_DERIVED, S.S_DEFAULT)
            _sourced(bales, S.S_PRIOR)
            extra = [p if p.source is not None else _sourced(p, S.S_MAPPED) for p in extra]
        return _concat_all([tree, scatter, edge, planted, hedges, rows, bales] + extra)

    # --- the mapped natural features (natural.py) ---------------------------------------------------------------
    def _land(self, key):
        """The land layer (natural.py) of cell key, None when not at hand (its features left out, as a neighbour's)."""
        try:
            return self.md.cell(key, layers=("land",)).layers.get("land")
        except Exception as e:          # (the cell serves this session, not kept: built whole next time)
            log.debug("vegetation: land of %s: %s: %s", key, type(e).__name__, e)
            self._short()
            return None

    def _mapped_trees(self, lands, tx, ty, hs, solid, road, curb, push, chm, bounds, lat):
        """(the cell's mapped trees placed: natural_trees' arrays, the canopy tops (tx, ty) to keep)."""
        ef = natural.require()
        (pts, slot, hh, cr, circ, tleaf, rows, roff, rslot, rh, rcr, rleaf) = natural.tree_inputs(
            [lands[k] for k in sorted(lands)], _to3857)
        sec = 1.0 / max(0.05, dmath.cos(dmath.radians(min(abs(float(lat)), 85.0))))
        u8 = lambda a: np.ascontiguousarray(a, np.uint8)        # noqa: E731
        f32 = lambda a: np.ascontiguousarray(a, np.float32)     # noqa: E731
        got = ef.natural_trees(
            np.ascontiguousarray(pts, np.float64), u8(slot), f32(hh), f32(cr), f32(circ),
            np.ascontiguousarray(rows, np.float64), np.ascontiguousarray(roff, np.int64), u8(rslot), f32(rh), f32(rcr),
            f32(hs), solid.view(np.uint8), road.view(np.uint8), curb.view(np.uint8), f32(push),
            [float(chm.x0), float(chm.y0), float(chm.dx), float(chm.dy)], [float(b) for b in bounds],
            np.ascontiguousarray(np.stack([tx, ty], axis=1), np.float64), float(sec),
            [natural.ROW_SPACING_M, natural.DEDUPE_M, natural.CANOPY_SEARCH_M, natural.TREE_MIN_M,
             natural.WALL_CLEAR_M],
            [natural.DEFAULT_H[s] for s in natural.SPECIES])
        x, y, height, radius, sl, from_row, hsrc, keep = got
        return (x, y, height, radius, sl, from_row, hsrc), np.asarray(keep, bool)

    def _leaf_raster(self, x, y, own_land, chm, shape):
        """The cell's forests' leaf codes on the canopy grid (land: forest / wood; land_use: forest), 0 none."""
        feats = [own_land]
        try:
            feats.append(self.md.cell((mapcells.ZOOM, x, y), layers=("land_use",)).layers.get("land_use"))
        except Exception as e:          # (the cell not kept)
            log.debug("vegetation: land use of %s: %s", (x, y), e)
            self._short()
        got = natural.forest_codes(feats)
        if not got:
            return None
        return natural.code_raster(got, shape, (chm.x0, chm.y0, chm.dx, chm.dy))

    def _mapped_items(self, mapped, lc, leaf, chm, near_water, lat_c):
        """Items of the placed mapped trees: their species' groups (a generic one by the region's rules, its leaf type
        or the forest's around), hashed yaw / rank / size."""
        x, y, height, radius, sl, from_row, hsrc = mapped
        n = len(x)
        if not n:
            return _sourced(_empty(), natural.S_MAPPED)
        ef = natural.require()
        u = np.asarray(ef.natural_hash(np.ascontiguousarray(x, np.float64), np.ascontiguousarray(y, np.float64),
                                       [51, 52, 53, 54, 55]))
        lon, lat = _to4326(x, y)
        sl = np.asarray(sl, np.uint8)
        names = np.array(natural.SPECIES + ("",), object)
        known = sl < len(natural.SPECIES)
        name = names[np.where(known, sl, len(natural.SPECIES))]
        code = None
        if leaf is not None:
            c_ = np.floor((x - chm.x0) / chm.dx).astype(np.int64)
            r_ = np.floor((chm.y0 - y) / chm.dy).astype(np.int64)
            ok = (c_ >= 0) & (c_ < leaf.shape[1]) & (r_ >= 0) & (r_ < leaf.shape[0])
            code = np.zeros(n, np.uint8)
            code[ok] = leaf[r_[ok], c_[ok]]
        unknown = ~known
        if unknown.any():                   # no species, no leaf type: the forest's around, else the region's share
            share = _conifer_share(lat, lon) * np.clip(np.asarray(height, np.float64) / 12.0, 0.5, 1.2)
            if code is not None:
                share = _leaf_share(code, share)
            name = np.where(unknown, np.where(u[:, 0] < share, "conifer", "deciduous"), name)
        group = np.array([GROUPS.index(str(v)) for v in name], np.uint8)
        generic = np.isin(group, (G_DECIDUOUS, G_CONIFER))
        if generic.any():
            lcls = lc.sample(lon, lat) if lc is not None else np.zeros(n, np.uint8)
            rip = None
            if near_water is not None:
                c_ = np.clip(np.floor((x - chm.x0) / chm.dx).astype(np.int64), 0, near_water.shape[1] - 1)
                r_ = np.clip(np.floor((chm.y0 - y) / chm.dy).astype(np.int64), 0, near_water.shape[0] - 1)
                rip = near_water[r_, c_]
            reg = regional(group, np.asarray(height, np.float64), lat, lon, lcls, u[:, 1], riparian=rip)
            group = np.where(generic, reg, group).astype(np.uint8)
            if code is not None:
                group = np.where(generic, _leaf_groups(group, code, lat), group).astype(np.uint8)
            if _near_nz(lat, lon):          # (New Zealand's own trees, as the canopy's; the tree's or its forest's leaf
                said = known if code is None else known | _leaf_typed(code)        # type kept, as it chose)
                u_nz = np.asarray(ef.natural_hash(np.ascontiguousarray(x, np.float64),
                                                  np.ascontiguousarray(y, np.float64), [56, 57]))
                group = np.where(generic, self._nz(group, lat, lon, lcls, u_nz[:, 0], u_nz[:, 1], said), group) \
                    .astype(np.uint8)
        gsrc = np.where(known, natural.S_MAPPED, natural.S_PRIOR)
        if code is not None:
            gsrc = np.where(~known & (code != 0), natural.S_MAPPED, gsrc)
        return _sourced(Items(lon, lat, np.asarray(height, np.float32), np.asarray(radius, np.float32),
                              np.full(n, KIND_TREE, np.uint8), group, (0.5 * u[:, 2]).astype(np.float32),
                              (u[:, 3] * 360.0).astype(np.float32), (0.85 + 0.3 * u[:, 4]).astype(np.float32)),
                        natural.S_MAPPED, gsrc, hsrc)

    def _cliffs(self, own_land, solid, road, chm, lat_c, bounds):
        """Items of the rock-face pieces along the cell's mapped cliff lines (natural_cliff_*), in the cell's bounds."""
        if self.dem is None:
            return _empty()
        cls = natural.classes(own_land)
        sel = np.flatnonzero(np.isin(cls, natural.CLIFF_CLASSES) & (own_land.kind == 2))
        if not len(sel):
            return _empty()
        ef = natural.require()
        lines, off = natural._line_xy(own_land, sel, _to3857)
        if len(off) < 2:
            return _empty()
        sec = 1.0 / max(0.05, dmath.cos(dmath.radians(min(abs(float(lat_c)), 85.0))))
        st, ids = ef.natural_cliff_stations(np.ascontiguousarray(lines, np.float64), off, natural.CLIFF_STEP_M * sec)
        st = np.asarray(st)
        if not len(st):
            return _empty()
        d = natural.CLIFF_PROBE_M * sec
        px = np.concatenate([st[:, 0] - st[:, 2] * d, st[:, 0] + st[:, 2] * d])
        py = np.concatenate([st[:, 1] - st[:, 3] * d, st[:, 1] + st[:, 3] * d])
        lon, lat = _to4326(px, py)
        try:
            z = np.asarray(self.dem.sample(lat, lon, natural.CLIFF_DEM_ZOOM), np.float64).reshape(2, len(st))
        except Exception as e:          # (offline, no tile): no cliffs, the cell not kept
            log.debug("vegetation: cliffs' ground: %s", e)
            self._short()
            return _empty()
        import roads as roadsmod
        shapes = [float(v) for sh in roadsmod.CLIFF_SHAPES for v in sh]
        x, y, yaw, hh, jit = ef.natural_cliff_pieces(
            np.ascontiguousarray(st, np.float64), np.ascontiguousarray(ids, np.int64), z[0] - z[1], shapes,
            float(roadsmod.CLIFF_TALL_M), [natural.CLIFF_MIN_DROP_M, natural.CLIFF_SINK_M, natural.CLIFF_OVER_M,
                                           natural.CLIFF_SPACING, natural.CLIFF_MAX_M],
            solid.view(np.uint8), road.view(np.uint8), [float(chm.x0), float(chm.y0), float(chm.dx), float(chm.dy)],
            float(sec))
        x, y = np.asarray(x), np.asarray(y)
        ex0, ey0, ex1, ey1 = bounds
        own = (x >= ex0) & (x < ex1) & (y >= ey0) & (y < ey1)
        if not own.any():
            return _empty()
        x, y, yaw, hh, jit = x[own], y[own], np.asarray(yaw)[own], np.asarray(hh)[own], np.asarray(jit)[own]
        lon, lat = _to4326(x, y)
        n = len(x)
        return _sourced(Items(lon, lat, hh.astype(np.float32), (hh * 0.5).astype(np.float32),
                              np.full(n, KIND_ROCK, np.uint8), np.full(n, G_CLIFF, np.uint8),
                              (0.3 * jit).astype(np.float32), yaw.astype(np.float32), np.ones(n, np.float32)),
                        natural.S_MAPPED, natural.S_MAPPED, natural.S_MEASURED)     # (its height: the elevation's)

    def _edge(self, cd, lc, blocked, road, chm, hs):
        """The thicket along forest edges beside roads (EDGE_*), outside the dry West."""
        if lc is None or not road.any():
            return _empty()
        lon0, lat0, lon1, lat1 = cd.bounds
        if _dry_west(np.array([(lat0 + lat1) / 2]), np.array([(lon0 + lon1) / 2]))[0]:
            return _empty()
        band = _dilate(road, max(1, int(round(EDGE_M / chm.dx)))) & ~blocked
        if not band.any():
            return _empty()
        ex0, ey0 = _to3857(lon0, lat0)
        ex1, ey1 = _to3857(lon1, lat1)
        s = EDGE_CELL_M * _merc_k((lat0 + lat1) / 2)     # (in ground metres as at MERC_REF_LAT)
        GI, GJ = np.meshgrid(np.arange(math.floor(ex0 / s), math.ceil(ex1 / s)),
                             np.arange(math.floor(ey0 / s), math.ceil(ey1 / s)))
        GI, GJ = GI.ravel(), GJ.ravel()
        px = (GI + _hash01(GI, GJ, 21)) * s
        py = (GJ + _hash01(GI, GJ, 22)) * s
        c_ = np.floor((px - chm.x0) / chm.dx).astype(np.int64)
        r_ = np.floor((chm.y0 - py) / chm.dy).astype(np.int64)
        ok = (px >= ex0) & (px < ex1) & (py >= ey0) & (py < ey1) & (c_ >= 0) & (c_ < hs.shape[1]) \
            & (r_ >= 0) & (r_ < hs.shape[0])
        ok[ok] &= band[r_[ok], c_[ok]] & (hs[r_[ok], c_[ok]] >= TREE_MIN_M)     # under the forest's canopy
        ok &= _hash01(GI, GJ, 23) < EDGE_P
        if not ok.any():
            return _empty()
        GI, GJ, px, py = GI[ok], GJ[ok], px[ok], py[ok]
        lon, lat = _to4326(px, py)
        cls = lc.sample(lon, lat)
        forest = cls == WC["tree"]          # not under street trees in town
        if not forest.any():
            return _empty()
        GI, GJ, lon, lat, cls = GI[forest], GJ[forest], lon[forest], lat[forest], cls[forest]
        size = 1.2 + 1.8 * _hash01(GI, GJ, 24)
        n = len(lon)
        group = regional(np.full(n, G_SHRUB, np.uint8), size, lat, lon, cls, _hash01(GI, GJ, 25))
        if _near_nz(lat, lon):
            u_nz = _hash01(GI, GJ, 41)
            group = nz_groups(group, lat, lon, cls, u_nz, u_nz)
        return Items(lon, lat, size.astype(np.float32), (size * 0.6).astype(np.float32),
                     np.full(n, KIND_BUSH, np.uint8), group,
                     _hash01(GI, GJ, 26).astype(np.float32), (_hash01(GI, GJ, 27) * 360.0).astype(np.float32),
                     (0.8 + 0.4 * _hash01(GI, GJ, 28)).astype(np.float32))

    def _nz(self, group, lat, lon, lcls, u, town_u, leaf=None):
        """nz_groups, with its palms on high ground (NZ_PALM_MAX_M, from the DEM) made dark evergreens. A DEM that
        cannot answer: the cell is not kept (_short)."""
        out = nz_groups(group, lat, lon, lcls, u, town_u, leaf)
        palm = np.flatnonzero(out == G_NZ_PALM)
        if len(palm) and self.dem is not None:
            try:
                z = np.asarray(self.dem.sample(np.asarray(lat)[palm], np.asarray(lon)[palm], ROCK_SLOPE_ZOOM),
                               np.float64)
            except Exception as e:          # (offline, no tile)
                log.debug("vegetation: no height for palms: %s", e)
                self._short()
                return out
            out[palm[z > NZ_PALM_MAX_M]] = G_NZ_EVERGREEN
        return out

    def _slope(self, px, py):
        """The ground's slope (rise over run) at Web Mercator points (px, py), from the DEM ROCK_SLOPE_D m either side
        in x and y; None when the DEM cannot say."""
        k = dnp.cos(np.radians(_to4326(px[:1], py[:1])[1][0]))       # Web Mercator m per ground m (one cell)
        d = ROCK_SLOPE_D / max(k, 0.05)
        x = np.concatenate([px + d, px - d, px, px])
        y = np.concatenate([py, py, py + d, py - d])
        lon, lat = _to4326(x, y)
        try:
            z = np.asarray(self.dem.sample(lat, lon, ROCK_SLOPE_ZOOM), np.float64).reshape(4, len(px))
        except Exception as e:          # (offline, no tile): rocks as without a DEM
            log.debug("vegetation: no slope: %s", e)
            self._short()
            return None
        return dnp.hypot(z[0] - z[1], z[2] - z[3]) / (2 * ROCK_SLOPE_D)

    def _heights(self, lat, lon):
        """The DEM's heights at lat / lon (ROCK_SLOPE_ZOOM), or None when it cannot say (the cell is then not kept,
        as _slope's)."""
        try:
            return np.asarray(self.dem.sample(lat, lon, ROCK_SLOPE_ZOOM), np.float64)
        except Exception as e:          # (offline, no tile): the rows along the field's edge
            log.debug("vegetation: no heights: %s", e)
            self._short()
            return None

    def _scatter(self, cd, lc, blocked, chm, hs, nat=None):
        """Bushes and rocks on a hashed SCATTER_CELL_M grid over shrubland, grass and bare ground. nat: the mapped
        ground's codes on the CHM grid (natural.GROUND_*; None: none): no bush or rock on mapped sand or ice, mapped
        bare rock and scree as bare ground where the land cover is sparse (bare, shrubs, moss)."""
        if lc is None:
            return _empty()
        lon0, lat0, lon1, lat1 = cd.bounds
        ex0, ey0 = _to3857(lon0, lat0)
        ex1, ey1 = _to3857(lon1, lat1)
        s = SCATTER_CELL_M * _merc_k((lat0 + lat1) / 2)  # (in ground metres as at MERC_REF_LAT)
        gi = np.arange(math.floor(ex0 / s), math.ceil(ex1 / s))
        gj = np.arange(math.floor(ey0 / s), math.ceil(ey1 / s))
        GI, GJ = np.meshgrid(gi, gj)
        GI, GJ = GI.ravel(), GJ.ravel()
        px = (GI + _hash01(GI, GJ, 11)) * s
        py = (GJ + _hash01(GI, GJ, 12)) * s
        keep = (px >= ex0) & (px < ex1) & (py >= ey0) & (py < ey1)
        px, py, GI, GJ = px[keep], py[keep], GI[keep], GJ[keep]
        lon, lat = _to4326(px, py)
        cls = lc.sample(lon, lat)
        u = _hash01(GI, GJ, 13)
        pb = np.zeros(len(px))
        pr = np.zeros(len(px))
        for c, (b, r) in SCATTER_P.items():
            pb = np.where(cls == c, b, pb)
            pr = np.where(cls == c, r, pr)
        # on the CHM grid: not blocked, no canopy there already (the trees are the CHM's)
        c_ = np.floor((px - chm.x0) / chm.dx).astype(np.int64)
        r_ = np.floor((chm.y0 - py) / chm.dy).astype(np.int64)
        ok = (c_ >= 0) & (c_ < hs.shape[1]) & (r_ >= 0) & (r_ < hs.shape[0])
        if nat is not None:
            code = np.zeros(len(px), np.uint8)
            code[ok] = nat[r_[ok], c_[ok]]
            # (mapped bare rock / scree as bare ground where the land cover found it sparse: shrubs, moss; its
            # meadows and forests keep their own scatter, the mapped polygon refines the raster's)
            rocky = (code == natural.GROUND_ROCKY) & np.isin(cls, (WC["bare"], WC["shrub"], WC["moss"]))
            if rocky.any():
                cls = np.where(rocky, WC["bare"], cls).astype(cls.dtype)
                pb = np.where(rocky, SCATTER_P[WC["bare"]][0], pb)
                pr = np.where(rocky, SCATTER_P[WC["bare"]][1], pr)
            ok &= ~np.isin(code, (natural.GROUND_SANDY, natural.GROUND_ICE))
        free = np.zeros(len(px), bool)
        free[ok] = ~blocked[r_[ok], c_[ok]] & ((hs[r_[ok], c_[ok]] < BUSH_MIN_M) | (cls[ok] == UNDERSTORY))
        # bare land in a town is a square, a lot or a building site, not a rock field (desert rocks stood on
        # Mexico City's Zocalo, 2026-10-15): none where built-up land is around (2 of 4 points BUILT_NEAR_M away)
        bare = np.flatnonzero(free & (cls == WC["bare"]))
        if len(bare):
            near = np.zeros(len(bare), np.int64)
            for dx, dy in ((BUILT_NEAR_M, 0.0), (-BUILT_NEAR_M, 0.0), (0.0, BUILT_NEAR_M), (0.0, -BUILT_NEAR_M)):
                lo2, la2 = _to4326(px[bare] + dx, py[bare] + dy)
                near += lc.sample(lo2, la2) == WC["built"]
            free[bare[near >= 2]] = False
        # a beach's sand (beaches.py, GitHub #578): neither rocks nor bushes
        # (only the points that would get one: a few % of them, the test samples ~70 points round each)
        sandy = np.flatnonzero(free & (u < pr + pb) & ((cls == WC["bare"]) | (cls == WC["grass"])))
        if len(sandy):
            sec = 1.0 / dnp.cos(np.radians(lat[sandy]))      # (Web Mercator metres per ground metre)
            pxs, pys = px[sandy], py[sandy]

            def at(idx, dx, dy):
                return lc.sample(*_to4326(pxs[idx] + dx * sec[idx], pys[idx] + dy * sec[idx]))
            free[sandy[beaches.sand_points(cls[sandy], at)]] = False
        rock = free & (u < pr)
        bare_rock = np.flatnonzero(rock & (cls == WC["bare"]))
        if len(bare_rock) and self.dem is not None:
            slope = self._slope(px[bare_rock], py[bare_rock])
            if slope is not None:
                lo_s, hi_s = ROCK_SLOPE
                keep = _hash01(GI[bare_rock], GJ[bare_rock], 19) < np.clip((slope - lo_s) / (hi_s - lo_s), 0.0, 1.0)
                rock[bare_rock[~keep]] = False
                free[bare_rock[~keep]] = False     # (nor a bush there: bare ground stays bare)
        bush = free & ~rock & (u < pr + pb)
        sel = rock | bush
        n = int(sel.sum())
        size = 0.4 + 1.6 * dnp.sq(_hash01(GI[sel], GJ[sel], 14))
        group = regional(np.where(rock[sel], G_ROCK, G_SHRUB), size, lat[sel], lon[sel], cls[sel],
                         _hash01(GI[sel], GJ[sel], 18)) if n else None
        if n and _near_nz(lat[sel], lon[sel]):
            u_nz = _hash01(GI[sel], GJ[sel], 41)
            group = nz_groups(group, lat[sel], lon[sel], cls[sel], u_nz, u_nz)
        return Items(lon[sel], lat[sel], size.astype(np.float32), (size * 0.6).astype(np.float32),
                     np.where(rock[sel], KIND_ROCK, KIND_BUSH).astype(np.uint8), group,
                     _hash01(GI[sel], GJ[sel], 15).astype(np.float32),
                     (_hash01(GI[sel], GJ[sel], 16) * 360.0).astype(np.float32),
                     (0.8 + 0.4 * _hash01(GI[sel], GJ[sel], 17)).astype(np.float32)) if n else _empty()


def _thin(jj, ii, h, px, k=1.0):
    """Non-maximum suppression: the tallest tops first, each removing the others within its crown
    radius (0.12 h + 1 m, times CROWN_SPACING). Deterministic (ties broken by position). earthfast thin_tops
    (2026-10-23: the same tops as the Python loop it replaced). k (_merc_k): the pixels judged at the tuned scale, their
    indices divided by k (thin_tops' radius and its 1.5 px floor are in pixels: at 69 N a pixel is 0.47 of one at
    MERC_REF_LAT on the ground, and the floor let ~3x the trees stand)."""
    if len(jj) == 0:
        return jj, ii
    fast.require(64, "thin_tops")
    sj, si = (jj, ii) if k == 1.0 else (np.rint(jj / k), np.rint(ii / k))
    keep = fast._ef.thin_tops(np.ascontiguousarray(sj, np.int64), np.ascontiguousarray(si, np.int64),
                              np.ascontiguousarray(h, np.float32), float(CROWN_SPACING), float(px))
    return jj[keep], ii[keep]


SOURCE_FIELDS = ("source", "gsource", "hsource")


def _with_sources(items, f):
    """items with the sources a cell file holds (natural.py's switches on), else as it is."""
    if all(n in f for n in SOURCE_FIELDS):
        items.source, items.gsource, items.hsource = (np.asarray(f[n], np.uint8) for n in SOURCE_FIELDS)
    return items


def _with_rs(items, f):
    """items with the verdicts' home cells and tag its file holds (rs_cells, rs_tag)."""
    items.rs = ([str(c) for c in f["rs_cells"].tolist()] if "rs_cells" in f else [],
                str(f["rs_tag"]) if "rs_tag" in f else "")
    return items


def _sourced(items, source, gsource=None, hsource=None):
    """items with every item's sources (natural.S_*: a rank, or an array of them)."""
    n = len(items)
    as8 = lambda v: np.ascontiguousarray(np.broadcast_to(np.asarray(v, np.uint8), (n,)))   # noqa: E731
    items.source = as8(source)
    items.gsource = as8(source if gsource is None else gsource)
    items.hsource = as8(source if hsource is None else hsource)
    return items


def _empty():
    z = np.zeros(0)
    return Items(z, z, z.astype(np.float32), z.astype(np.float32), z.astype(np.uint8), z.astype(np.uint8),
                 z.astype(np.float32), z.astype(np.float32), z.astype(np.float32))


def _concat(a, b):
    out = Items(*(np.concatenate([getattr(a, f), getattr(b, f)]) for f in
                  ("lon", "lat", "height", "radius", "kind", "group", "rank", "yaw", "scale")))
    if a.source is not None and b.source is not None:
        out.source, out.gsource, out.hsource = (np.concatenate([getattr(a, f), getattr(b, f)]) for f in SOURCE_FIELDS)
    return out


R = 6378137.0


def _to3857(lon, lat):
    lon = np.asarray(lon, np.float64)
    lat = np.clip(np.asarray(lat, np.float64), -85.0511287798066, 85.0511287798066)
    return np.radians(lon) * R, dnp.log(dnp.tan(np.pi / 4 + np.radians(lat) / 2)) * R


def _to4326(x, y):
    x = np.asarray(x, np.float64)
    y = np.asarray(y, np.float64)
    return np.degrees(x / R), np.degrees(2 * dnp.arctan(dnp.exp(y / R)) - np.pi / 2)


# Planted rows (Overture land_use class orchard). Spacing grows, by whole steps, on a huge orchard so one
# cell does not emit a forest of its own; the lattice is fixed in the world so a row continues across a
# cell edge when both pieces share an axis.
ORCHARD_ALONG_M = 2.5       # along a row
ORCHARD_ACROSS_M = 3.0      # between rows
ORCHARD_MIN_M2 = 600.0
ORCHARD_POLY_MAX = 3500
ORCHARD_CELL_MAX = 4500
# Crop rows (surface.FARM_ROW_M): a line of shrubs down the middle of each gap between the dirt furrows.
# Spacing along the row grows when a field would emit too many.
FARM_BUSH_ALONG = 6.0
FARM_BUSH_POLY = 500
FARM_BUSH_CELL = 2000
FARM_MIN_M2 = 800.0


def _off_paths(items, frame, blockers):
    """Keep trunks and low vegetation off paths, allowing individual tree crowns to overhang."""
    import pathlayout
    e, n, _ = frame.geodetic_to_enu(items.lat, items.lon, 0.)
    # A far clump represents several trunks spread over its footprint, not one
    # trunk at its centre. Its individual near trees are tested separately.
    single_tree = (items.kind == KIND_TREE) & ~np.isin(items.group, CLUMP_GROUPS)
    radius = np.where(single_tree, 0.0, items.radius)
    import pathfootprints
    for group in np.unique(items.group[~single_tree]):
        sel = (~single_tree) & (items.group == group)
        radius[sel] = pathfootprints.radii(GROUPS[int(group)], items.height[sel], radius[sel])
    return pathlayout.keep_outside(np.column_stack((e, n)), blockers, radius)


def _keep_off_mask(items, mask, chm):
    """Per item: its position is not on a set pixel of mask (canopy trees inside an orchard go)."""
    if len(items) == 0 or mask is None or not np.any(mask):
        return np.ones(len(items), bool)
    x, y = _to3857(items.lon, items.lat)
    c = np.floor((x - chm.x0) / chm.dx).astype(np.int64)
    r = np.floor((chm.y0 - y) / chm.dy).astype(np.int64)
    n_r, n_c = mask.shape
    inside = (r >= 0) & (r < n_r) & (c >= 0) & (c < n_c)
    drop = np.zeros(len(items), bool)
    drop[inside] = mask[r[inside], c[inside]]
    return ~drop


def clump_cell(lat):
    """The clump grid's square (Web Mercator m) at latitude lat: a whole number of them a geotile (geotiles.Z), each
    about CLUMP_CELL_M on the ground."""
    import geotiles
    tile = 2.0 * math.pi * R / (1 << geotiles.Z)
    k = max(1, int(round(tile * max(dmath.cos(math.radians(lat)), 0.05) / CLUMP_CELL_M)))
    return tile / k


class ClumpRoads:
    """The carriageways the far clumps keep off (clumps): _road_segs' (segs, hws) on the CHM grid chm, any number; a
    clump moved off one stays in the cell's box own (x0, y0, x1, y1, Web Mercator m: x0 <= x < x1, y0 < y <= y1; its
    tiles show it) and off blocked (bool, on the CHM grid: buildings, water, decks), else its trees stay single (Codex
    review of cff64d91: a move across the cell's edge or into water hid its trees far away)."""

    def __init__(self, parts, chm, blocked=None, own=None):
        self.blocked = np.zeros((0, 0), bool) if blocked is None else np.asarray(blocked, bool)
        self.own = tuple(float(v) for v in own) if own is not None else (-np.inf, -np.inf, np.inf, np.inf)
        parts = [p for p in parts if p is not None and len(p[1])]
        self.segs = np.ascontiguousarray(np.concatenate([p[0] for p in parts]), np.float64) if parts \
            else np.zeros((0, 4), np.float64)
        self.hws = np.ascontiguousarray(np.concatenate([p[1] for p in parts]), np.float64) if parts \
            else np.zeros(0, np.float64)
        self.grid = (float(chm.x0), float(chm.y0), float(chm.dx), float(chm.dy)) if chm is not None \
            else (0.0, 0.0, 1.0, 1.0)


CLUMP_STATS = {"clear": 0, "split": 0, "moved": 0, "single": 0}     # (counts for the probes: clumps' road outcomes)
_clump_stats_lock = threading.Lock()


def clumps(tree, lcls, lat, roads=None):
    """tree (a cell's canopy Items) with the far clumps added (CLUMP_OF, earthfast.veg_clumps) and the trees they
    stand for flagged (a negative scale: trees.lua shows them only within its near ring). lcls: the land cover class
    of each; lat: the cell's (clump_cell). Street trees (built-up land) stay single. roads (ClumpRoads): the
    carriageways a clump's footprint (CLUMP_R_K * height + CLUMP_R_C) keeps off: split at the road, moved off it by up
    to CLUMP_SHIFT_M, else its trees stay single (veg_clumps)."""
    if len(tree) < CLUMP_MIN:
        return tree
    fast.require(321, "veg_clumps")
    x, y = _to3857(tree.lon, tree.lat)
    table = [255] * len(GROUPS)
    for g, c in CLUMP_OF.items():
        table[g] = c
    if roads is None:
        roads = ClumpRoads([], None)
    merc_per_m = 1.0 / max(dmath.cos(math.radians(min(abs(float(lat)), 85.0))), 0.05)
    member, cx, cy, ch, cr, cg, cu, st = fast._ef.veg_clumps(
        np.ascontiguousarray(x, np.float64), np.ascontiguousarray(y, np.float64),
        np.ascontiguousarray(tree.group, np.uint8), np.ascontiguousarray(tree.kind, np.uint8),
        np.ascontiguousarray(tree.height, np.float32), np.ascontiguousarray(tree.rank, np.float32),
        np.ascontiguousarray(lcls, np.uint8), table, KIND_TREE, WC["built"], clump_cell(lat), CLUMP_MIN,
        roads.segs, roads.hws, roads.grid, merc_per_m, (CLUMP_R_K, CLUMP_R_C), CLUMP_SHIFT_M, roads.own,
        roads.blocked)
    with _clump_stats_lock:
        for k_, v_ in zip(("clear", "split", "moved", "single"), st):
            CLUMP_STATS[k_] += int(v_)
    if not len(cx):
        return tree
    member = np.asarray(member, bool)
    scale = tree.scale.copy()
    scale[member] = -np.abs(scale[member])
    tree = Items(tree.lon, tree.lat, tree.height, tree.radius, tree.kind, tree.group, tree.rank, tree.yaw, scale)
    lon, la = _to4326(np.asarray(cx), np.asarray(cy))
    h = np.asarray(ch, np.float32)
    n = len(lon)
    return _concat(tree, Items(lon, la, h, (CLUMP_R_K * h + CLUMP_R_C).astype(np.float32), np.full(n, KIND_TREE, np.uint8),
                               np.asarray(cg, np.uint8), np.asarray(cr, np.float32),
                               (np.asarray(cu) * 360.0).astype(np.float32), np.ones(n, np.float32)))


def _fid_key(fid):
    x = 1469598103934665603
    for b in str(fid).encode():
        x ^= b
        x = (x * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return x


def _lattice(xy, holes, u, along, across, phase_a, phase_b, max_steps=300):
    """The points (i along + phase_a) u + (j across + phase_b) v (Web Mercator m, v = u turned left) inside ring xy
    and outside holes (lon / lat rings), i-major (earthfast.field_lattice); None when a side would take more than
    max_steps."""
    rings = [np.asarray(xy, np.float64)]
    for hole in holes:
        hole = np.asarray(hole, np.float64)
        if len(hole) >= 3:
            rings.append(np.column_stack(_to3857(hole[:, 0], hole[:, 1])))
    off = np.cumsum([0] + [len(r) for r in rings]).astype(np.int64)
    fast.require(201, "field_lattice")
    got = fast._ef.field_lattice(np.ascontiguousarray(np.concatenate(rings)), off, (float(u[0]), float(u[1])),
                                 float(along), float(across), float(phase_a), float(phase_b), int(max_steps))
    return None if got is None else np.asarray(got[0])


def orchard_items(feats, chm, blocked, bounds=None):
    """Trees in lines on land_use class orchard: along the long side, one line every ORCHARD_ACROSS_M.
    blocked is the canopy grid's buildings, roads and water. bounds (lon0, lat0, lon1, lat1) keeps a tree
    in this cell. None of the random canopy."""
    if feats is None or len(getattr(feats, "kind", ())) == 0 or feats.attrs.get("class") is None:
        return _empty()
    cls = np.asarray(feats.attrs["class"]).astype(str)
    ids = getattr(feats, "ids", None)
    olive = feats.attrs.get("olive")        # (cropland.layer's: an olive grove)
    xs, ys, hs, yaws, ranks, us, ol = [], [], [], [], [], [], []
    seen = set()
    for i in np.flatnonzero((np.asarray(feats.kind) == 3) & (cls == "orchard")):
        fid = ids[i] if ids is not None else i
        if str(fid) in seen:
            continue
        seen.add(str(fid))
        parts = feats.parts(int(i))
        if not parts or not parts[0] or len(parts[0][0]) < 3:
            continue
        ring = np.asarray(parts[0][0], np.float64)
        if len(ring) >= 2 and np.allclose(ring[0], ring[-1]):
            ring = ring[:-1]
        x, y = _to3857(ring[:, 0], ring[:, 1])
        xy = np.column_stack([x, y])
        area = abs(float(dnp.dot(x, np.roll(y, -1)) - dnp.dot(y, np.roll(x, -1)))) * 0.5
        if area < ORCHARD_MIN_M2:
            continue
        u = _orchard_axis(xy)
        v = np.array([-u[1], u[0]])
        span_a = float((dnp.matmul(xy, u)).max() - (dnp.matmul(xy, u)).min())
        span_b = float((dnp.matmul(xy, v)).max() - (dnp.matmul(xy, v)).min())
        along, across = ORCHARD_ALONG_M, ORCHARD_ACROSS_M
        factor = 1
        while factor < 16 and (area / (along * across) > ORCHARD_POLY_MAX or span_a / along > 300
                               or span_b / across > 300):
            factor += 1
            along, across = ORCHARD_ALONG_M * factor, ORCHARD_ACROSS_M * factor
        phase_a = float(_hash01(np.array([_fid_key(fid)], np.uint64), np.array([1], np.uint64), 11)[0]) * along
        phase_b = float(_hash01(np.array([_fid_key(fid)], np.uint64), np.array([2], np.uint64), 11)[0]) * across
        pts = _lattice(xy, parts[0][1:], u, along, across, phase_a, phase_b)
        if pts is None:
            continue
        if len(pts) == 0:
            continue
        key = np.uint64(_fid_key(fid))
        jit_a = (_hash01(np.full(len(pts), key), np.arange(len(pts), dtype=np.uint64), 3) - 0.5) * 0.6
        jit_b = (_hash01(np.full(len(pts), key), np.arange(len(pts), dtype=np.uint64), 4) - 0.5) * 0.3
        pts = pts + jit_a[:, None] * u + jit_b[:, None] * v
        if blocked is not None and np.any(blocked):
            c = np.floor((pts[:, 0] - chm.x0) / chm.dx).astype(np.int64)
            r = np.floor((chm.y0 - pts[:, 1]) / chm.dy).astype(np.int64)
            n_r, n_c = blocked.shape
            ok = (r >= 0) & (r < n_r) & (c >= 0) & (c < n_c)
            bad = np.zeros(len(pts), bool)
            bad[ok] = blocked[r[ok], c[ok]]
            pts = pts[~bad]
        if len(pts) == 0:
            continue
        if bounds is not None:
            lon0, lat0, lon1, lat1 = bounds
            ex0, ey0 = _to3857(lon0, lat0)
            ex1, ey1 = _to3857(lon1, lat1)
            pts = pts[(pts[:, 0] >= ex0) & (pts[:, 0] < ex1) & (pts[:, 1] > ey0) & (pts[:, 1] <= ey1)]
        if len(pts) == 0:
            continue
        lon, lat = _to4326(pts[:, 0], pts[:, 1])
        uh = _hash01(np.full(len(pts), key), np.arange(len(pts), dtype=np.uint64), 5)
        yaw0 = math.degrees(dmath.atan2(float(u[1]), float(u[0])))
        xs.append(lon)
        ys.append(lat)
        hs.append(4.2 + 2.3 * uh)
        yaws.append(yaw0 + (uh - 0.5) * 24.0)
        ranks.append(uh * 0.18)
        us.append(uh)
        ol.append(np.full(len(uh), olive is not None and bool(olive[i])))
    if not xs:
        return _empty()
    lon, lat = np.concatenate(xs), np.concatenate(ys)
    height = np.concatenate(hs).astype(np.float32)
    yaw = np.concatenate(yaws).astype(np.float32)
    rank = np.concatenate(ranks).astype(np.float32)
    u, ol = np.concatenate(us), np.concatenate(ol)
    if len(lon) > ORCHARD_CELL_MAX:
        keep = np.sort(np.argsort(rank, kind="stable")[:ORCHARD_CELL_MAX])
        lon, lat, height, yaw, rank, u = lon[keep], lat[keep], height[keep], yaw[keep], rank[keep], u[keep]
        ol = ol[keep]
    group = np.full(len(lon), G_DECIDUOUS, np.uint8)
    group = regional(group, height, lat, lon, np.full(len(lon), WC["crop"], np.uint8), u)
    group = np.where(ol, G_OLIVE, group).astype(np.uint8)
    return Items(lon, lat, height, (0.12 * height + 1.0).astype(np.float32),
                 np.full(len(lon), KIND_TREE, np.uint8), group, rank, yaw, np.ones(len(lon), np.float32))


# Vineyards (Overture land_use class vineyard; the asset survey's #11): Italy's grape_vine_group, three rows 2.45 m
# apart and 15.9 m long, end to end along the field's dominant edge (_edge_axis; aerials of Saint-Emilion and Napa,
# 2026-11-10: the rows run along the parcel's sides, 1.5-3 m apart), an item's ends inside the field and off its
# roads and buildings. The
# canopy's "bushes" inside a vineyard (the vines themselves, read from the canopy heights) are left out.
VINE_ALONG_M = 15.9
VINE_ACROSS_M = 7.35
VINE_H_M = 2.6              # the shape's height (trees.lua CATALOG.vine)
VINE_MIN_M2 = 300.0
VINE_CELL_MAX = 40000
VINE_TREE_M = 4.0           # a canopy top this tall in a vineyard is a tree, kept
VINE_ROW_M = 2.45           # the group's outer rows this far either side of its middle one (its roll, _vine_tilt)
# Rows down the slope (as World-to-BeamNG's vineyard generator lays them, by its author; vineyards on a hillside
# are planted along the fall line: Mosel, Douro, Lavaux): the field's fall line where its mean slope is
# VINE_FALL_MIN or more, its dominant edge where that edge is within VINE_SNAP_DEG of the fall line (the rows stay
# parallel to the parcel's sides) and on flat ground (_row_axis).
VINE_FALL_MIN = 0.02        # rise over run
VINE_SNAP_DEG = 15.0
VINE_FALL_STEP_M = 8.0      # the fall line's sample grid (ground m), coarser on a big field: VINE_FALL_POINTS at most
VINE_FALL_POINTS = 256
VINE_FALL_D_M = 20.0        # the gradient's central difference, ground m (the DEM at ROCK_SLOPE_ZOOM: ~38 m pixels)
VINE_TILT_MAX_DEG = 30.0    # a group's pitch and roll at most (a DEM spike under one end)
VINE_SEG_M = 5.5            # Italy's single row grape_vine along its x (its mesh: -2.68 to 2.86 m), _row_fill
VINE_JOIN_M = 0.1           # neighbouring groups overlap this much along their rows (vineyard_items)
VINE_RUN_PCT = 90           # the rows' slope for their spacing: this percentile of the field's (_row_axis)
VINE_FILL_STEP_M = 0.25     # the rows' free stretches sampled this often (ground m)
VINE_FILL_MIN = 0.95        # a stretch between edges / roads shorter than this many segments stays empty (_row_fill)
VINE_FILL_OVER = 0.05       # _row_fill: a stretch this many segments over a whole number keeps that number
VINE_FILL_MAX_SAMPLES = 2_000_000
EDGE_AXIS_DEG = 8.0         # _edge_axis: edges this near a direction count for it


def _blocked_at(pts, chm, blocked):
    """Per Web Mercator point (m, 2): on a set pixel of the canopy-grid mask blocked."""
    c = np.floor((pts[:, 0] - chm.x0) / chm.dx).astype(np.int64)
    r = np.floor((chm.y0 - pts[:, 1]) / chm.dy).astype(np.int64)
    n_r, n_c = blocked.shape
    ok = (r >= 0) & (r < n_r) & (c >= 0) & (c < n_c)
    bad = np.zeros(len(pts), bool)
    bad[ok] = blocked[r[ok], c[ok]]
    return bad


def _field_rings(feats, cls_name, min_m2):
    """(fid, ring (Web Mercator m, open), its holes (lon / lat rings), area m2 (Web Mercator)) of each land use
    polygon of class cls_name, once per id."""
    if feats is None or len(getattr(feats, "kind", ())) == 0 or feats.attrs.get("class") is None:
        return
    cls = np.asarray(feats.attrs["class"]).astype(str)
    ids = getattr(feats, "ids", None)
    seen = set()
    for i in np.flatnonzero((np.asarray(feats.kind) == 3) & (cls == cls_name)):
        fid = ids[i] if ids is not None else i
        if str(fid) in seen:
            continue
        seen.add(str(fid))
        parts = feats.parts(int(i))
        if not parts or not parts[0] or len(parts[0][0]) < 3:
            continue
        ring = np.asarray(parts[0][0], np.float64)
        if len(ring) >= 2 and np.allclose(ring[0], ring[-1]):
            ring = ring[:-1]
        x, y = _to3857(ring[:, 0], ring[:, 1])
        area = abs(float(dnp.dot(x, np.roll(y, -1)) - dnp.dot(y, np.roll(x, -1)))) * 0.5
        if area >= min_m2:
            yield fid, np.column_stack([x, y]), parts[0][1:], area


def _canonical_axis(u):
    """A unit axis pointing east, or north when it runs north-south (as _edge_axis gives it)."""
    u = np.asarray(u, np.float64)
    if u[0] < -1e-9 or (abs(float(u[0])) <= 1e-9 and u[1] < 0):
        u = -u
    return u


def _fall_axis(xy, holes, area, heights, sec):
    """(the fall line's axis as a unit vector pointing east or north, the mean slope as rise over run) of a field
    (ring xy and area in Web Mercator m, holes as lon / lat rings; sec: Web Mercator m per ground m), or None (too
    few points, the DEM cannot say). heights(lat, lon): the ground's heights, or None. The gradients' structure
    tensor rather than their mean: a field over a crest, its sides falling either way, has one axis (World-to-BeamNG's
    _fall_line)."""
    from polygon import Path
    x0, y0 = (float(v) for v in xy.min(axis=0))
    x1, y1 = (float(v) for v in xy.max(axis=0))
    step = max(VINE_FALL_STEP_M * sec, dmath.sqrt(area / VINE_FALL_POINTS))
    gx, gy = np.meshgrid(np.arange(x0 + step / 2, x1, step), np.arange(y0 + step / 2, y1, step))
    p = np.column_stack([gx.ravel(), gy.ravel()])
    if len(p) == 0:
        return None
    inside = np.asarray(Path(xy).contains_points(p), bool)
    for hole in holes:
        hole = np.asarray(hole, np.float64)
        if len(hole) >= 3:
            inside &= ~np.asarray(Path(np.column_stack(_to3857(hole[:, 0], hole[:, 1]))).contains_points(p), bool)
    p = p[inside]
    if len(p) < 3:
        return None
    d = VINE_FALL_D_M * sec
    px = np.concatenate([p[:, 0] + d, p[:, 0] - d, p[:, 0], p[:, 0]])
    py = np.concatenate([p[:, 1], p[:, 1], p[:, 1] + d, p[:, 1] - d])
    lon, lat = _to4326(px, py)
    z = heights(lat, lon)
    if z is None:
        return None
    z = np.asarray(z, np.float64).reshape(4, len(p))
    ge = (z[0] - z[1]) / (2 * VINE_FALL_D_M)
    gn = (z[2] - z[3]) / (2 * VINE_FALL_D_M)
    sxx, syy, sxy = float(np.mean(ge * ge)), float(np.mean(gn * gn)), float(np.mean(ge * gn))
    angle = 0.5 * dmath.atan2(2.0 * sxy, sxx - syy)        # (the tensor's major eigenvector)
    u = _canonical_axis([dmath.cos(angle), dmath.sin(angle)])
    return u, float(np.mean(np.sqrt(ge * ge + gn * gn))), ge, gn


def _row_axis(xy, holes, area, heights, sec):
    """(the way a vineyard's rows run, their slope along it) (VINE_FALL_MIN, VINE_SNAP_DEG): the fall line on a
    slope, the field's dominant edge (_edge_axis) where that is near it, on flat ground or without heights. The slope
    (rise over run) is a steep part of the field's along the rows (VINE_RUN_PCT): the groups and single rows lie
    pitched on it (_vine_tilt), so they are spaced by their length as it runs over the ground (_row_cos)."""
    edge = _edge_axis(xy)
    if heights is None:
        return edge, 0.0
    fall = _fall_axis(xy, holes, area, heights, sec)
    if fall is None:
        return edge, 0.0
    u = fall[0]
    if fall[1] < VINE_FALL_MIN or (abs(float(edge[0] * u[0] + edge[1] * u[1]))
                                   >= dmath.cos(math.radians(VINE_SNAP_DEG))):
        u = edge
    run = np.abs(fall[2] * float(u[0]) + fall[3] * float(u[1]))
    return u, float(np.percentile(run, VINE_RUN_PCT))


def _row_cos(slope):
    """An item's run over the ground per metre of its length, pitched on slope (rise over run)."""
    return 1.0 / dmath.sqrt(1.0 + slope * slope)


def vineyard_items(feats, chm, blocked, bounds=None, heights=None):
    """The rows of vines of land_use class vineyard (VINE_*): G_VINE items, yaw along the rows. blocked: the canopy
    grid's buildings, roads and water; bounds (lon0, lat0, lon1, lat1) keeps an item in this cell; heights(lat, lon):
    the ground's heights (or None: the DEM cannot say), for rows down the slope (_row_axis)."""
    from polygon import Path
    xs, ys, yaws, us, gs = [], [], [], [], []
    for fid, xy, holes, area in _field_rings(feats, "vineyard", VINE_MIN_M2):
        key = np.uint64(_fid_key(fid))
        sec = 1.0 / max(dmath.cos(math.radians(float(_to4326(xy[:1, 0], xy[:1, 1])[1][0]))), 0.05)   # (merc m / m)
        u, run = _row_axis(xy, holes, area, heights, sec)
        # end to end along the rows as the pitched groups run over the ground, a little overlapping (VINE_JOIN_M:
        # the mesh is 7.96 / 7.88 m either side of its origin, every other group is turned round); 15.9 m flat
        # apart left a gap of a few decimetres at every joint on a slope (the user's in-game check 2026-11-20)
        cos_run = _row_cos(run)
        along, across = (VINE_ALONG_M - VINE_JOIN_M) * cos_run * sec, VINE_ACROSS_M * sec
        phase_a = float(_hash01(np.array([key]), np.array([1], np.uint64), 31)[0]) * along
        phase_b = float(_hash01(np.array([key]), np.array([2], np.uint64), 31)[0]) * across
        pts = _lattice(xy, holes, u, along, across, phase_a, phase_b)
        if pts is None:                 # (a side of more than max_steps: none, as before)
            continue
        path = Path(xy)
        hole_paths = [Path(np.column_stack(_to3857(np.asarray(h, np.float64)[:, 0], np.asarray(h, np.float64)[:, 1])))
                      for h in holes if len(h) >= 3]
        pts = np.asarray(pts, np.float64).reshape(-1, 2)
        if len(pts):
            # each of its three rows inside the field and free at its middle and both ends (a quarter metre in from
            # them): only the middle row's were looked at, and an outer row stood up to a row's width past the field's
            # edge or on a road along the rows; what a group leaves, the single rows fill (_row_fill)
            k = (0.5 * VINE_ALONG_M - 0.25) * cos_run * sec
            vv = np.array([-u[1], u[0]]) * (VINE_ROW_M * sec)
            probes = [pts + a * k * u + b * vv for b in (-1, 0, 1) for a in (-1, 0, 1)]
            ok = np.ones(len(pts), bool)
            for p in probes:
                ok &= np.asarray(path.contains_points(p), bool)
            for hp in hole_paths:
                for p in probes:
                    ok &= ~np.asarray(hp.contains_points(p), bool)
            if blocked is not None and np.any(blocked):
                for p in probes:
                    ok &= ~_blocked_at(p, chm, blocked)
            pts = pts[ok]
        # the rows' rest up to the field's edge, its roads, paths and buildings: single rows (_row_fill)
        fill = _row_fill(xy, path, hole_paths, u, phase_b, pts, chm, blocked, sec, cos_run)
        group = np.concatenate([np.full(len(pts), G_VINE, np.uint8), np.full(len(fill), G_VINE_ROW, np.uint8)])
        pts = np.concatenate([pts, fill]) if len(fill) else pts
        if bounds is not None and len(pts):
            ex0, ey0 = _to3857(bounds[0], bounds[1])
            ex1, ey1 = _to3857(bounds[2], bounds[3])
            inb = (pts[:, 0] >= ex0) & (pts[:, 0] < ex1) & (pts[:, 1] > ey0) & (pts[:, 1] <= ey1)
            pts, group = pts[inb], group[inb]
        if len(pts) == 0:
            continue
        # (hashed by position, not by index: a row's fill and the groups keep their flips whatever else the cell has)
        qx = np.floor(pts[:, 0] * 10.0).astype(np.int64).astype(np.uint64)
        qy = np.floor(pts[:, 1] * 10.0).astype(np.int64).astype(np.uint64)
        uh = _hash01(qx ^ key, qy, 32)
        yaw0 = math.degrees(dmath.atan2(float(u[1]), float(u[0])))
        xs.append(pts[:, 0])
        ys.append(pts[:, 1])
        yaws.append(yaw0 + 180.0 * (uh < 0.5))
        us.append(uh)
        gs.append(group)
    if not xs:
        return _empty()
    x, y, yaw, u, g = (np.concatenate(a) for a in (xs, ys, yaws, us, gs))
    rank = (u * 0.15).astype(np.float32)
    if len(x) > VINE_CELL_MAX:
        keep = np.sort(np.argsort(rank, kind="stable")[:VINE_CELL_MAX])
        x, y, yaw, u, rank, g = x[keep], y[keep], yaw[keep], u[keep], rank[keep], g[keep]
    lon, lat = _to4326(x, y)
    n = len(lon)
    h = (VINE_H_M * (0.95 + 0.1 * _hash01(np.arange(n, dtype=np.uint64), np.full(n, 7, np.uint64), 33))).astype(
        np.float32)
    return Items(lon, lat, h, np.full(n, 1.2, np.float32), np.full(n, KIND_BUSH, np.uint8),
                 g, rank, yaw.astype(np.float32), np.ones(n, np.float32))


def _row_fill(xy, path, hole_paths, u, phase_b, groups, chm, blocked, sec, cos_run=1.0):
    """The single rows (Italy's grape_vine, VINE_SEG_M long) that carry each row of a vineyard on from its groups up to
    the field's edge, its holes and the canopy grid's blocked pixels (roads, paths, buildings, water): the groups'
    15.9 m steps left stairs and open triangles along a road or a slanted edge. As World-to-BeamNG lays its rows, a
    row's free stretch is filled end to end and never past its ends; here always closed (World-to-BeamNG's nearest
    count spread the segments apart when rounded down and left stretches under VINE_FILL_MIN empty: a gap beside
    each group and small triangles at a slanted edge, the user's in-game check 2026-11-20). groups: the groups'
    centres (Web Mercator m, before the cell's bounds) whose rows are taken; cos_run: the items' run over the ground
    per metre of length (_row_cos: pitched on the slope, a group and a segment cover that much less of the map).
    The centres of the segments, (k, 2) Web Mercator m."""
    v = np.array([-u[1], u[0]])
    row, seg, step = VINE_ROW_M * sec, VINE_SEG_M * cos_run * sec, VINE_FILL_STEP_M * sec
    t_ring, s_ring = dnp.matmul(xy, u), dnp.matmul(xy, v)
    m0 = int(np.ceil((float(s_ring.min()) - phase_b) / row))
    m1 = int(np.floor((float(s_ring.max()) - phase_b) / row))
    if m1 < m0:
        return np.zeros((0, 2))
    t0, t1 = float(t_ring.min()), float(t_ring.max())
    n_t = int(np.ceil((t1 - t0) / step))
    if (m1 - m0 + 1) * n_t > VINE_FILL_MAX_SAMPLES:       # (a huge field: coarser samples)
        step = (t1 - t0) * (m1 - m0 + 1) / VINE_FILL_MAX_SAMPLES
        n_t = int(np.ceil((t1 - t0) / step))
    ts = t0 + (np.arange(n_t) + 0.5) * step
    ss = phase_b + np.arange(m0, m1 + 1) * row
    tt, sv = np.meshgrid(ts, ss)
    p = tt.reshape(-1, 1) * u + sv.reshape(-1, 1) * v
    free = np.asarray(path.contains_points(p), bool)
    for hp in hole_paths:
        free &= ~np.asarray(hp.contains_points(p), bool)
    if blocked is not None and np.any(blocked):
        free &= ~_blocked_at(p, chm, blocked)
    free = free.reshape(len(ss), n_t)
    taken = None
    if len(groups):
        # a group's three rows are taken along its length (a difference array over the samples, then its sum)
        tg, sg = dnp.matmul(groups, u), dnp.matmul(groups, v)
        mid = np.rint((sg - phase_b) / row).astype(np.int64) - m0
        half = 0.5 * (VINE_ALONG_M - VINE_JOIN_M) * cos_run * sec
        a = np.clip(np.ceil((tg - half - t0) / step - 0.5).astype(np.int64), 0, n_t)
        b = np.clip(np.floor((tg + half - t0) / step - 0.5).astype(np.int64) + 1, 0, n_t)
        diff = np.zeros((len(ss), n_t + 1), np.int64)
        for dm in (-1, 0, 1):
            r = mid + dm
            ok = (r >= 0) & (r < len(ss)) & (b > a)
            np.add.at(diff, (r[ok], a[ok]), 1)
            np.add.at(diff, (r[ok], b[ok]), -1)
        taken = np.cumsum(diff, axis=1)[:, :n_t] > 0
        free &= ~taken
    # the free stretches of each row: runs of free samples
    pad = np.zeros((len(ss), 1), bool)
    edges = np.diff(np.hstack([pad, free, pad]).astype(np.int8), axis=1)
    out = []
    for r, c in zip(*np.nonzero(edges == 1)):
        stop = int(np.flatnonzero(edges[r, c:] == -1)[0]) + c
        lo, hi = t0 + c * step, t0 + stop * step          # (the stretch's ends: its outer samples' half steps)
        length = hi - lo
        # Closed end to end, as many segments as cover it (rounded up: overlapping a little rather than leaving a gap
        # beside a group or a triangle at a slanted edge), flush with both ends. A stretch beside a group may take a
        # segment longer than itself: it reaches into the group's rows, where the overlap does not show. Between the
        # field's edge, roads or buildings on both sides, one under VINE_FILL_MIN segments stays empty.
        by_lo = taken is not None and c > 0 and bool(taken[r, c - 1])
        by_hi = taken is not None and stop < n_t and bool(taken[r, stop])
        if length < seg:
            if by_lo and by_hi:
                t = np.array([(lo + hi) / 2.0])
            elif by_lo:
                t = np.array([hi - seg / 2.0])
            elif by_hi:
                t = np.array([lo + seg / 2.0])
            elif length >= seg * VINE_FILL_MIN:
                t = np.array([(lo + hi) / 2.0])
            else:
                continue
        else:
            # (a stretch up to VINE_FILL_OVER segments longer than a whole number of them: that many end to end in its
            # middle, a few decimetres short of each end, rather than one more on top of the others)
            count = max(1, int(np.ceil(length / seg - VINE_FILL_OVER)))
            if count * seg >= length:
                t = np.linspace(lo + seg / 2.0, hi - seg / 2.0, count) if count > 1 else np.array([(lo + hi) / 2.0])
            else:
                t = (lo + hi) / 2.0 + (np.arange(count) - (count - 1) / 2.0) * seg
        out.append(t.reshape(-1, 1) * u + ss[r] * v)
    return np.vstack(out) if out else np.zeros((0, 2))


# Round bales on fields after the harvest (the asset survey's #16): the stock race props s_haybaleround_large_01
# (straw, on land_use class farmland: the cereals' straw) and s_haybaleround_alt_01 (wrapped silage, on meadows),
# along windrows BALE_ACROSS_M apart down the field's dominant edge, one every ~BALE_ALONG_M, some left out. An OSM
# farmland polygon often spans many fields (the Beauce's, 2026-11-10 aerial: one polygon over dozens of fields, the
# bales' blocks crossed them): only a polygon up to BALE_FIELD_MAX_M2, a field, is baled, BALE_SHARE of them (a hash of
# its id), a headland BALE_EDGE_M wide left clear. The season is the mod's (trees.lua SEASON: its groups by hemisphere, the
# date's month): straw in July-September, silage May-September (the south: six months on); none in the tropics.
BALE_ALONG_M = 38.0
BALE_ACROSS_M = 14.0
BALE_FIELD_MAX_M2 = 40e4
BALE_EDGE_M = 8.0
BALE_SHARE = 0.2
BALE_KEEP = 0.75
BALE_JITTER_M = 9.0
BALE_H_M = 1.25             # the shapes' height (trees.lua CATALOG.straw_* / silage_*)
BALE_MIN_M2 = 3000.0
BALE_CELL_MAX = 6000
BALE_GROUPS = (G_STRAW_N, G_STRAW_S, G_SILAGE_N, G_SILAGE_S)
BALE_CLASSES = {"farmland": (G_STRAW_N, G_STRAW_S), "meadow": (G_SILAGE_N, G_SILAGE_S)}


def bale_items(feats, chm, blocked, bounds=None):
    """Round bales on a share of the fields (BALE_*): items of the BALE_GROUPS by the field's class and hemisphere.
    blocked: the canopy grid's buildings, roads and water; bounds (lon0, lat0, lon1, lat1) keeps a bale in this cell."""
    xs, ys, yaws, gs, us = [], [], [], [], []
    for cls_name, (g_north, g_south) in BALE_CLASSES.items():
        for fid, xy, holes, area in _field_rings(feats, cls_name, BALE_MIN_M2):
            lat = float(_to4326(xy[:1, 0], xy[:1, 1])[1][0])
            if abs(lat) < 23.5:
                continue
            sec = 1.0 / max(dmath.cos(math.radians(lat)), 0.05)
            if area > BALE_FIELD_MAX_M2 * sec * sec:
                continue                    # (many fields in one polygon: no field's edges to follow)
            key = np.uint64(_fid_key(fid))
            if float(_hash01(np.array([key]), np.array([0], np.uint64), 42)[0]) >= BALE_SHARE:
                continue
            u = _edge_axis(xy)
            along, across = BALE_ALONG_M * sec, BALE_ACROSS_M * sec
            phase_a = float(_hash01(np.array([key]), np.array([1], np.uint64), 41)[0]) * along
            phase_b = float(_hash01(np.array([key]), np.array([2], np.uint64), 41)[0]) * across
            pts = _lattice(xy, holes, u, along, across, phase_a, phase_b, max_steps=800)
            if pts is None or len(pts) == 0:
                continue
            idx = np.arange(len(pts), dtype=np.uint64)
            baled = _hash01(np.full(len(pts), key), idx, 43) < BALE_KEEP
            pts, idx = pts[baled], idx[baled]
            pts = pts + ((_hash01(np.full(len(pts), key), idx, 44) - 0.5) * 2 * BALE_JITTER_M * sec)[:, None] * u
            if len(pts):                    # (the headland: BALE_EDGE_M in from the field's edge, every way)
                from polygon import Path
                path, v = Path(xy), np.array([-u[1], u[0]])
                for d in (u, -u, v, -v):
                    pts = pts[np.asarray(path.contains_points(pts + d * BALE_EDGE_M * sec), bool)]
            if blocked is not None and np.any(blocked):
                pts = pts[~_blocked_at(pts, chm, blocked)]
            if bounds is not None and len(pts):
                ex0, ey0 = _to3857(bounds[0], bounds[1])
                ex1, ey1 = _to3857(bounds[2], bounds[3])
                pts = pts[(pts[:, 0] >= ex0) & (pts[:, 0] < ex1) & (pts[:, 1] > ey0) & (pts[:, 1] <= ey1)]
            if len(pts) == 0:
                continue
            uh = _hash01(np.full(len(pts), key), np.arange(len(pts), dtype=np.uint64), 45)
            yaw0 = math.degrees(dmath.atan2(float(u[1]), float(u[0])))
            xs.append(pts[:, 0])
            ys.append(pts[:, 1])
            yaws.append(yaw0 + 90.0 + (uh - 0.5) * 50.0)
            gs.append(np.full(len(pts), g_north if lat >= 0 else g_south, np.uint8))
            us.append(uh)
    if not xs:
        return _empty()
    x, y, yaw, g, u = (np.concatenate(a) for a in (xs, ys, yaws, gs, us))
    rank = (u * 0.3).astype(np.float32)
    if len(x) > BALE_CELL_MAX:
        keep = np.sort(np.argsort(rank, kind="stable")[:BALE_CELL_MAX])
        x, y, yaw, g, u, rank = x[keep], y[keep], yaw[keep], g[keep], u[keep], rank[keep]
    lon, lat = _to4326(x, y)
    n = len(lon)
    h = (BALE_H_M * (0.95 + 0.25 * u)).astype(np.float32)      # (1.2-1.5 m bales)
    return Items(lon, lat, h, np.full(n, 0.8, np.float32), np.full(n, KIND_BUSH, np.uint8), g, rank,
                 yaw.astype(np.float32), np.ones(n, np.float32))


def farm_foliage(feats, chm, blocked, bounds=None):
    """Shrubs in lines between the crop rows of land_use class farmland (surface.FARM_ROW_M): one line down
    the middle of each gap between the dirt furrows. Roads (blocked) are left bare, so a dirt track through a
    field is not planted. bounds (lon0, lat0, lon1, lat1) keeps a shrub in this cell."""
    if feats is None or len(getattr(feats, "kind", ())) == 0 or feats.attrs.get("class") is None:
        return _empty()
    import geodesy
    import surface as sf
    from polygon import Path
    cls = np.asarray(feats.attrs["class"]).astype(str)
    ids = getattr(feats, "ids", None)
    xs, ys, hs, yaws, ranks, us = [], [], [], [], [], []
    seen = set()
    row = sf.FARM_ROW_M
    for i in np.flatnonzero((np.asarray(feats.kind) == 3) & (cls == "farmland")):
        fid = ids[i] if ids is not None else i
        if str(fid) in seen:
            continue
        seen.add(str(fid))
        parts = feats.parts(int(i))
        if not parts or not parts[0] or len(parts[0][0]) < 3:
            continue
        ring = np.asarray(parts[0][0], np.float64)
        if len(ring) >= 2 and np.allclose(ring[0], ring[-1]):
            ring = ring[:-1]
        frame = geodesy.EnuFrame(float(np.mean(ring[:, 1])), float(np.mean(ring[:, 0])))
        e, n, _ = frame.geodetic_to_enu(ring[:, 1], ring[:, 0], np.zeros(len(ring)))
        xy = np.column_stack([np.asarray(e, np.float64), np.asarray(n, np.float64)])
        area = abs(float(dnp.dot(xy[:, 0], np.roll(xy[:, 1], -1)) - dnp.dot(xy[:, 1], np.roll(xy[:, 0], -1)))) * 0.5
        if area < FARM_MIN_M2:
            continue
        c = xy.mean(axis=0)
        u = _orchard_axis(xy)
        v = np.array([-float(u[1]), float(u[0])])
        rel = xy - c
        span_a = float((dnp.matmul(rel, u)).max() - (dnp.matmul(rel, u)).min())
        span_b = float((dnp.matmul(rel, v)).max() - (dnp.matmul(rel, v)).min())
        along = FARM_BUSH_ALONG
        est = max(span_a, 1.0) / along * max(span_b, 1.0) / row
        while est > FARM_BUSH_POLY and along < 24.0:
            along += 4.0
            est = max(span_a, 1.0) / along * max(span_b, 1.0) / row
        phase = sf._field_phase(fid, xy)
        target = (phase + 0.5 * (sf.FARM_FURROW_M + row)) % row
        amin, amax = float((dnp.matmul(rel, u)).min()), float((dnp.matmul(rel, u)).max())
        bmin, bmax = float((dnp.matmul(rel, v)).min()), float((dnp.matmul(rel, v)).max())
        i0, i1 = math.floor(amin / along), math.ceil(amax / along)
        j0, j1 = math.floor((bmin - target) / row), math.ceil((bmax - target) / row)
        if i1 < i0 or j1 < j0 or i1 - i0 > 400 or j1 - j0 > 200:
            continue
        ii, jj = np.meshgrid(np.arange(i0, i1 + 1), np.arange(j0, j1 + 1), indexing="ij")
        pts = c + (ii.ravel() * along)[:, None] * u + (target + jj.ravel() * row)[:, None] * v
        inside = np.asarray(Path(xy).contains_points(pts), bool)
        pts = pts[inside]
        if len(pts) == 0:
            continue
        key = np.uint64(_fid_key(fid))
        jit = (_hash01(np.full(len(pts), key), np.arange(len(pts), dtype=np.uint64), 21) - 0.5) * 0.8
        pts = pts + jit[:, None] * u
        la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], np.zeros(len(pts)))
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        if blocked is not None and np.any(blocked):
            x, y = _to3857(lo, la)
            cc = np.floor((x - chm.x0) / chm.dx).astype(np.int64)
            rr = np.floor((chm.y0 - y) / chm.dy).astype(np.int64)
            n_r, n_c = blocked.shape
            ok = (rr >= 0) & (rr < n_r) & (cc >= 0) & (cc < n_c)
            bad = np.zeros(len(pts), bool)
            bad[ok] = blocked[rr[ok], cc[ok]]
            la, lo = la[~bad], lo[~bad]
        if len(la) == 0:
            continue
        if bounds is not None:
            lon0, lat0, lon1, lat1 = bounds
            keep = (lo >= lon0) & (lo < lon1) & (la > lat0) & (la <= lat1)
            la, lo = la[keep], lo[keep]
        if len(la) == 0:
            continue
        uh = _hash01(np.full(len(la), key), np.arange(len(la), dtype=np.uint64), 22)
        yaw0 = math.degrees(dmath.atan2(float(u[1]), float(u[0])))
        xs.append(lo)
        ys.append(la)
        hs.append(1.3 + 0.7 * uh)
        yaws.append(yaw0 + (uh - 0.5) * 16.0)
        ranks.append(uh * 0.2)
        us.append(uh)
    if not xs:
        return _empty()
    lon, lat = np.concatenate(xs), np.concatenate(ys)
    height = np.concatenate(hs).astype(np.float32)
    yaw = np.concatenate(yaws).astype(np.float32)
    rank = np.concatenate(ranks).astype(np.float32)
    u = np.concatenate(us)
    if len(lon) > FARM_BUSH_CELL:
        keep = np.sort(np.argsort(rank, kind="stable")[:FARM_BUSH_CELL])
        lon, lat, height, yaw, rank, u = lon[keep], lat[keep], height[keep], yaw[keep], rank[keep], u[keep]
    group = np.full(len(lon), G_SHRUB, np.uint8)
    group = regional(group, height, lat, lon, np.full(len(lon), WC["crop"], np.uint8), u)
    if _near_nz(lat, lon):
        u_nz = (np.asarray(u, np.float64) * 7919.0) % 1.0
        group = nz_groups(group, lat, lon, np.full(len(lon), WC["crop"], np.uint8), u_nz, u_nz)
    return Items(lon, lat, height, (0.4 * height).astype(np.float32),
                 np.full(len(lon), KIND_BUSH, np.uint8), group, rank, yaw, np.ones(len(lon), np.float32))


def _edge_axis(xy):
    """The way a field's rows run (vineyards, hay windrows): its dominant edge direction, a unit vector pointing east
    (north when north-south); earthfast.edge_axis (the principal axis of an odd shape ran across its rows:
    Saint-Emilion's parcels, 2026-11-10 aerial)."""
    fast.require(201, "edge_axis")
    return np.array(fast._ef.edge_axis(np.ascontiguousarray(xy, np.float64), EDGE_AXIS_DEG))


def _orchard_axis(xy):
    """Unit long-side axis of a ring in metres, pointing east, or north when it runs north-south."""
    p = np.asarray(xy, np.float64)
    if len(p) >= 2 and np.allclose(p[0], p[-1]):
        p = p[:-1]
    d = p - p.mean(axis=0)
    if len(d) < 2:
        return np.array([1.0, 0.0])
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
    nrm = math.hypot(vx, vy) or 1.0
    u = np.array([vx / nrm, vy / nrm])
    if u[0] < -1e-9 or (abs(u[0]) <= 1e-9 and u[1] < 0):
        u = -u
    return u


def _mask_polys(f, mask, chm, grow_m, kind=3, select=None):
    """Mark the polygons of Features f (buildings, water) on the CHM-grid mask (bool, C order): every pixel whose
    centre lies inside a part (its rings XOR'd, matplotlib's point-in-path test), within the part's box grown by
    grow_m (select: a bool per feature, only those). The native module's (earthfast mask_polys, 2026-10-23: the same
    pixels as the per-polygon Python loop it replaced, 13x faster: half of a tree cell's build)."""
    if f is None:
        return
    fast.require(62, "vegetation mask_polys")
    feats = np.flatnonzero((f.kind == kind) & (True if select is None else select)).astype(np.int64)
    if not len(feats):
        return
    fast._ef.mask_polys(mask.view(np.uint8), np.ascontiguousarray(f.lonlat, np.float64),
                        np.ascontiguousarray(f.coord_off, np.int64), np.ascontiguousarray(f.ring_off, np.int64),
                        np.ascontiguousarray(f.part_off, np.int64), feats, float(chm.x0), float(chm.y0),
                        float(chm.dx), float(chm.dy), grow_m / chm.dx)


def _mask_corners(road_cells, masks, chm, bounds, urban=None, widths=None, grow=ROAD_CLEAR_M):
    """Mark the rounded corners of the junctions among road_cells (road Features; roadcorners.pads, their arcs grown by
    grow m) that may reach the cell's bounds (lon0, lat0, lon1, lat1) on each CHM-grid mask of masks: a tree whose top
    lands on one is not moved off it (no road corridor pushes it: _build drops it), nor is a bush or rock scattered."""
    import mapgeom
    import roadcorners
    cells = [f for f in road_cells if isinstance(f, mapgeom.Features) and len(f)]
    if not cells:
        return
    try:
        pads = roadcorners.pads(cells, urban, widths, lonlat_bounds=tuple(bounds), grow=grow)
        noses = roadcorners.island_noses(cells, urban, widths, lonlat_bounds=tuple(bounds))
    except Exception as e:      # (the roads' masks alone; the cell not kept: the build's scope, Vegetation._load)
        log.debug("vegetation: road corners: %s: %s", type(e).__name__, e)
        revisit.fault(here=True)
        return

    def polygons(rings):
        return mapgeom.build("roadcorners", np.array([str(i) for i in range(len(rings))]),
                             [(mapgeom.POLYGON, [[np.c_[lo, la]]]) for la, lo in rings])
    for m in masks if pads else ():
        _mask_polys(polygons(pads), m, chm, 0.0)
    if noses:       # (between a small island's kerb and the roads round it: a palm stood there, Irvine, GitHub #2141)
        loops, kerbs = np.zeros(masks[0].shape, bool), np.zeros(masks[0].shape, bool)
        _mask_polys(polygons([loop for loop, _ in noses]), loops, chm, 0.0)
        _mask_polys(polygons([kerb for _, kerb in noses]), kerbs, chm, 0.0)
        for m in masks:
            m |= loops & ~kerbs


DECK_CLEAR_M = 2.0          # m past a bridge deck's edge (its sidewalks and parapets) no tree stands


def _mask_decks(f, mask, chm, specs):
    """Mark the bridge decks of road Features f on the CHM-grid mask: each bridge piece (roads.bridge_parts) its deck
    wide (roads.bridge_specs, and the sidewalks it carries: roads.deck_walks with specs(f), the ground widths) +
    DECK_CLEAR_M either side. A street tree whose crown is over a road moves to its edge (_mask_roads' push): over a
    deck that edge is the river or the bank below it, where the trees stood in the air or up through the deck."""
    if f is None or not len(f.kind):
        return
    import roads as roadsmod
    try:
        bspecs = roadsmod.bridge_specs(f)
    except Exception as e:              # (no bridge to keep clear: as _specs, the cell not kept)
        log.debug("vegetation: bridge specs: %s: %s", type(e).__name__, e)
        revisit.fault(here=True)
        return
    if not any(b is not None for b in bspecs):
        return
    ground = specs(f) if specs is not None else roadsmod.road_specs(f)
    n_r, n_c = mask.shape
    segs, hws = [], []
    for i, b in enumerate(bspecs):
        if b is None:
            continue
        walk = roadsmod.deck_walks(f, i, ground)
        half_m = b.width / 2 + (walk[0] if walk else 0.0) + DECK_CLEAR_M      # (one side's: as wide either side)
        for ring in roadsmod.bridge_parts(f, i):
            ring = np.asarray(ring, np.float64)
            if len(ring) < 2:
                continue
            x, y = _to3857(ring[:, 0], ring[:, 1])
            c, r = (np.asarray(x) - chm.x0) / chm.dx, (chm.y0 - np.asarray(y)) / chm.dy
            hw = half_m / (chm.dx * max(0.05, dmath.cos(math.radians(float(ring[:, 1].mean())))))
            if c.max() < -hw or r.max() < -hw or c.min() > n_c + hw or r.min() > n_r + hw:
                continue
            segs.append(np.stack([c[:-1], r[:-1], c[1:], r[1:]], axis=1))
            hws.append(np.full(len(c) - 1, hw))
    if segs:
        fast._ef.road_corridors(mask, None, np.ascontiguousarray(np.concatenate(segs), np.float64),
                                np.ascontiguousarray(np.concatenate(hws), np.float64))


def _mask_near(f, mask, chm, dist_m):
    """Mark the CHM-grid pixels within dist_m (ground m) of Features f's lines and polygon outlines (water: its rivers'
    lines and its lakes' and the sea's shores; inside a polygon is water, masked as such)."""
    if f is None or not len(f.kind):
        return
    fast.require(63, "road_segments")
    sel = np.flatnonzero((f.kind == 2) | (f.kind == 3)).astype(np.int64)
    if not len(sel):
        return
    n_r, n_c = mask.shape
    segs, hws = fast._ef.road_segments(np.ascontiguousarray(f.lonlat, np.float64),
                                       np.ascontiguousarray(f.coord_off, np.int64),
                                       np.ascontiguousarray(f.ring_off, np.int64),
                                       np.ascontiguousarray(f.part_off, np.int64), sel,
                                       np.full(len(sel), float(dist_m)), float(chm.x0), float(chm.y0), float(chm.dx),
                                       float(chm.dy), n_r, n_c)
    if len(hws):
        fast._ef.road_corridors(mask, None, np.ascontiguousarray(segs), np.ascontiguousarray(hws))


def _mask_roads(f, mask, chm, push=None, clear=ROAD_CLEAR_M, specs=None, walks=False):
    """Mark road corridors (half width + clear) on the CHM-grid mask (footpaths left out): the half width the road is
    drawn with (specs(f): roads.road_specs; walks: with its sidewalks) or its class's, the wider. push (optional, (3, rows,
    cols) float32: dx, dy in px and the distance to the nearest road, inf where none) gets, per corridor
    pixel, the move that takes it just out of its nearest road's corridor (street trees: vegetation._build). With the
    class widths alone a city street's trees stood in its parking lanes: 136 of 536 trunks in Baltimore, 215 of 1358 in
    Seattle on a drawn carriageway (the user, 2026-10-28: "make sure no trees spawn on the road")."""
    got = _road_segs(f, mask.shape, chm, clear, specs, walks)
    if got is not None:
        fast._ef.road_corridors(mask, push, np.ascontiguousarray(got[0]), np.ascontiguousarray(got[1]))


def _road_segs(f, shape, chm, clear=ROAD_CLEAR_M, specs=None, walks=False, margins=None):
    """(segs (m, 4) c0 r0 c1 r1, hws (m,) px) of road Features f's carriageways (footpaths left out) on the CHM grid
    (shape: its rows, cols), each its half width (the drawn one, specs(f): roads.road_specs; walks: with its sidewalks;
    or its class's, the wider) + clear, or + margins[class] (margins: a dict, clear the default); None when it has
    none."""
    if f is None:
        return None
    n_r, n_c = shape
    cls = f.attrs.get("class", np.full(len(f.kind), "", object))
    fast.require(63, "road_segments")
    sel = [i for i in np.flatnonzero(f.kind == 2) if str(cls[i]) not in PATH_CLASSES]
    if not sel:
        return None
    sp = specs(f) if specs is not None else [None] * len(f.kind)
    import roads as roadsmod

    def drawn(s):       # the drawn half width, its sidewalks too (walks: the canopy's trees and the bushes keep off
        if s is None:   # them; the street trees, pushed to the curb, stand in pits at its edge: GitHub #424 / #425)
            return 0.0
        return s.width / 2 + (s.walk if walks and getattr(s, "walk", 0) and roadsmod.has_sidewalks(s) else 0.0)
    import racedig

    def margin(c):      # (BNE_RACEWAY_DIG: a racetrack's band kept clear, racedig.PROP_CLEAR_M)
        m = clear if margins is None else margins.get(c, clear)
        return max(m, racedig.PROP_CLEAR_M) if racedig.ON and c == "raceway" else m
    hw_m = np.array([max(ROAD_HALF_WIDTH_M.get(str(cls[i]), ROAD_HALF_DEFAULT_M), drawn(sp[i]))
                     + margin(str(cls[i])) for i in sel], np.float64)
    # every ring's segments on the CHM grid, its half width in grid pixels (a 3857 metre is 1 / cos(lat) of a ground
    # metre), rings off the grid left out (earthfast road_segments, 2026-10-23: the per-ring Python loop it
    # replaced gave the same segments); then the distances and the nearest road's push, without the GIL
    segs, hws = fast._ef.road_segments(np.ascontiguousarray(f.lonlat, np.float64),
                                       np.ascontiguousarray(f.coord_off, np.int64),
                                       np.ascontiguousarray(f.ring_off, np.int64),
                                       np.ascontiguousarray(f.part_off, np.int64), np.asarray(sel, np.int64), hw_m,
                                       float(chm.x0), float(chm.y0), float(chm.dx), float(chm.dy), n_r, n_c)
    return (segs, hws) if len(hws) else None


# --- tiles for the mod --------------------------------------------------------------------------------
TILE = 256.0                # m, as the road tiles (roads.tile_bbox)
TILE_ROWS_MAX = 6000        # items a tile sends at most, the lowest ranks: the most the mod shows of one (trees.lua
                            # TILE_CAP). Dense forest has 10-20k a tile: Bodø's 145 tiles held 1.66 M rows in the game's
                            # Lua (394 MB of heap, 1.25 s garbage collection pauses on a Steam Deck; GitHub #66)
SEND_M = 1280.0             # tiles this close to the player (Euclidean, to the square's nearest point) are sent
DROP_M = 1536.0             # ... and dropped beyond this
BUILD_PER_POSE = 8
TRACK_MOVE_M = 8.0          # a geotile tracker passes again once the car, camera or a focus moved this much ...
TRACK_MAX_S = 2.0           # ... or this long after its last pass, or something it sent, built or redoes changed


class JsonRows(str):
    """tile_items' rows already as their JSON text (as_json; write_tile writes it as is); n: how many; audio, biome:
    the tile's forest ambience (_ambience); stride: its rows' length (8, or 10 with vines: _tile_rows); nz: the NZ_IDS
    its items use (tile_groups; None: not known, every name listed)."""
    n = 0
    stride = 8
    nz = None
    audio = ()
    biome = (0, 0)


# The forest ambience (the mod's ambience.lua feeds the stock core_audioForest): the trees and bushes of a tile in
# squares of AUDIO_CELL_M (12 a tile; the stock nodes are ~20 m apart), sized by height as the stock classes (a third
# and two thirds of the 95th percentile's volume: 0.69 and 0.87 of its height, ~22 m)
AUDIO_CELL_M = 256.0 / 12
AUDIO_H_MID = 15.0
AUDIO_H_LARGE = 19.0
AUDIO_SOUND = [g for g in range(len(GROUPS)) if g not in (G_ROCK, G_DESERT_ROCK, G_VINE, G_CLIFF, G_VINE_ROW) + CLUMP_GROUPS
               + BALE_GROUPS]


def _ambience(group, e, n, z, height, lat, lon):
    """(audio, biome) of a tile's items: audio its sound nodes as one flat list of [x, y, z, depth, size, count] rows
    (earthfast.audio_nodes), biome its ambience set and variant (earthfast.audio_biome)."""
    fast.require(80, "audio_nodes")
    f64 = lambda a: np.ascontiguousarray(a, np.float64)     # noqa: E731
    g = np.ascontiguousarray(group, np.uint8)
    nodes = fast._ef.audio_nodes(g, f64(e), f64(n), f64(z), f64(height), AUDIO_SOUND, AUDIO_CELL_M, AUDIO_H_MID,
                                 AUDIO_H_LARGE)
    nodes[:, :4] = np.round(nodes[:, :4], 1)
    nodes[:, 4] = np.round(nodes[:, 4], 2)
    import climate
    biome = fast._ef.audio_biome(g, float(lat), float(lon), [G_DESERT_SHRUB, G_DESERT_ROCK, G_JUNIPER],
                                 climate.koppen_at(float(lat), float(lon)))
    return nodes.ravel().tolist(), list(biome)


def _no_items(as_json, lat, lon):
    if not as_json:
        return []
    out = JsonRows("[]")
    out.nz = ()
    out.audio, out.biome = _ambience([], [], [], [], [], lat, lon)
    return out


# no tree or bush where the roads' grading moved the ground this much (a cutting's or an embankment's face: cleared in
# life; drawn on the terrain's 2 m squares the face is steeper than the exact ground the items stand on, a tree on it
# 2-10 m over or under the drawn slope: Pittsburgh's Mount Washington, 2026-10-31, .claude/devtools/floattrees.py).
# Rocks stay (sunk into the ground: _sink_rocks)
GRADED_CLEAR_M = 1.5


def _off_graded(it, e, n, zg, raw):
    """(it, e, n, zg) without the trees and bushes standing where the graded ground zg is GRADED_CLEAR_M or more off
    the DEM's (raw(lat, lon); None: all kept)."""
    if raw is None or not len(it):
        return it, e, n, zg
    zr = np.asarray(raw(it.lat, it.lon), np.float64)
    keep = (np.abs(zg - zr) < GRADED_CLEAR_M) | np.isin(it.group, (G_ROCK, G_DESERT_ROCK))
    if keep.all():
        return it, e, n, zg
    return it.take(keep), e[keep], n[keep], zg[keep]


def _capped(it):
    """The rows a tile sends (sorted indices): the TILE_ROWS_MAX lowest ranks of its single items, and the
    CLUMP_ROWS_MAX lowest of its far clumps beside them (they never show where the single ones do)."""
    clump = np.isin(it.group, CLUMP_GROUPS)
    out = []
    for sel, cap in ((np.flatnonzero(~clump), TILE_ROWS_MAX), (np.flatnonzero(clump), CLUMP_ROWS_MAX)):
        if len(sel) > cap:
            sel = sel[np.sort(np.argsort(it.rank[sel], kind="stable")[:cap])]
        out.append(sel)
    return np.sort(np.concatenate(out))


def tile_items(frame, tx, ty, veg, cell_ready, elev, sea=None, as_json=False, raw=None):
    """The items of anchor tile (tx, ty), each [group, x, y, z, yaw, scale, height, rank] in the anchor
    frame, the ground z from elev(lat, lon) (the DEM shaped as the block's ground: runways, carved
    water). None when a cell under it is not at hand yet (veg cells are built in the background). raw(lat, lon): the
    ground before the roads' grading (_off_graded)."""
    import roads as roadsmod
    x0, y0, x1, y1 = roadsmod.tile_bbox(tx, ty)
    la, lo, _ = frame.enu_to_geodetic(np.array([x0, x1, x0, x1]), np.array([y0, y0, y1, y1]), np.zeros(4))
    keys = mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max()))
    clat, clon = float(la.mean()), float(lo.mean())
    parts = []
    for k in keys:
        if not cell_ready(k):
            return None
        parts.append(veg.cell(k))
    items = parts[0] if len(parts) == 1 else _concat_all(parts)
    if len(items) == 0:
        return _no_items(as_json, clat, clon)
    e, n, _ = frame.geodetic_to_enu(items.lat, items.lon, np.zeros(len(items)))
    e, n = np.asarray(e), np.asarray(n)
    sel = (e >= x0) & (e < x1) & (n >= y0) & (n < y1)
    if not sel.any():
        return _no_items(as_json, clat, clon)
    it = items.take(sel)
    e, n = e[sel], n[sel]
    if sea is not None:                 # nothing in the water (lakes, rivers, sea: their carved beds)
        dry = sea.water(it.lat, it.lon)[0] <= 0
        it, e, n = it.take(dry), e[dry], n[dry]
    if len(it) == 0:
        return _no_items(as_json, clat, clon)
    if len(it) > TILE_ROWS_MAX:         # dense forest: the lowest ranks only (the mod shows no more of a tile)
        keep = _capped(it)
        it, e, n = it.take(keep), e[keep], n[keep]
    zg = np.asarray(elev(it.lat, it.lon), np.float64)
    it, e, n, zg = _off_graded(it, e, n, zg, raw)
    if len(it) == 0:
        return _no_items(as_json, clat, clon)
    _, _, z = frame.geodetic_to_enu(it.lat, it.lon, zg)
    z = _seat_steep(frame, it, e, n, np.asarray(z, np.float64), elev)
    z = _sink_rocks(frame, it, e, n, z, elev)
    it, z = _fit_cliffs(frame, it, e, n, z, elev)
    return _tile_rows(it, e, n, z, _vine_tilt(frame, it, e, n, elev), as_json, clat, clon)


def geo_tile_items(gx, gy, veg, cell_ready, elev, sea=None, as_json=False, raw=None):
    """The items of geotile (gx, gy) (geotiles.Z: the global grid, no anchor) in the tile's own frame (geotiles.frame:
    x, y of each at h = 0, z at its ground), as tile_items' rows, and the tile's pivot (the median of the items'
    z, m in that frame: the mod places the tile there, geotile.lua). Each item is in the one tile its lat / lon falls
    in (the grid partitions the Earth: no item twice, none lost, whatever the anchor). (rows, pivot), or None when
    its map cell is not at hand yet. raw(lat, lon): the ground before the roads' grading (_off_graded)."""
    import geotiles
    frame = geotiles.frame(gx, gy)
    key = mapcells.CellKey(*geotiles.tile_cell(gx, gy))
    clat, clon = geotiles.centre(gx, gy)
    if not cell_ready(key):
        return None
    items = veg.cell(key)
    if len(items) == 0:
        return _no_items(as_json, clat, clon), 0.0
    tx, ty = geotiles.tile_of(items.lat, items.lon)
    sel = (tx == gx) & (ty == gy)
    if not sel.any():
        return _no_items(as_json, clat, clon), 0.0
    it = items.take(sel)
    e, n, _ = frame.geodetic_to_enu(it.lat, it.lon, np.zeros(len(it)))
    e, n = np.asarray(e), np.asarray(n)
    if sea is not None:
        dry = sea.water(it.lat, it.lon)[0] <= 0
        it, e, n = it.take(dry), e[dry], n[dry]
    if len(it) == 0:
        return _no_items(as_json, clat, clon), 0.0
    if len(it) > TILE_ROWS_MAX:
        keep = _capped(it)
        it, e, n = it.take(keep), e[keep], n[keep]
    zg = np.asarray(elev(it.lat, it.lon), np.float64)
    it, e, n, zg = _off_graded(it, e, n, zg, raw)
    if len(it) == 0:
        return _no_items(as_json, clat, clon), 0.0
    _, _, z = frame.geodetic_to_enu(it.lat, it.lon, zg)
    z = _seat_steep(frame, it, e, n, np.asarray(z, np.float64), elev)
    z = _sink_rocks(frame, it, e, n, z, elev)
    it, z = _fit_cliffs(frame, it, e, n, z, elev)
    pivot = round(float(np.median(z)), 2)
    return _tile_rows(it, e, n, z, _vine_tilt(frame, it, e, n, elev), as_json, clat, clon), pivot


TILT_STRIDE = 10            # a tile with vines: FLAT_STRIDE's numbers and the item's pitch and roll (_vine_tilt)


def _tile_rows(it, e, n, z, tilt, as_json, clat, clon):
    """tile_items' rows [group, x, y, z, yaw, scale, height, rank] (as_json: their JsonRows text), each with its
    [pitch, roll] after them when tilt (_vine_tilt: a tile with vines) is given; the stride is the row's length."""
    if as_json:
        # Rust: the same text json.dumps would write for the rows below, without a Python list per tree
        fast.require(0, "veg_rows_json")
        f64 = lambda a: np.ascontiguousarray(a, np.float64)     # noqa: E731
        text = fast._ef.veg_rows_json(np.ascontiguousarray(it.group, np.int64), f64(e), f64(n), f64(z),
                                      f64(it.yaw), f64(it.scale), f64(it.height), f64(it.rank))
        if tilt is not None:
            # (the native module's rows with the tilt spliced in: only a tile with vines, and no rebuild of earthfast)
            extra = [f",{round(float(p), 1)!r},{round(float(r), 1)!r}" for p, r in zip(tilt[0], tilt[1])]
            parts = text[2:-2].split("],[")
            text = "[[" + "],[".join(a + b for a, b in zip(parts, extra)) + "]]"
        out = JsonRows(text)
        out.n = len(it)
        out.nz = _nz_used(it.group)
        out.stride = FLAT_STRIDE if tilt is None else TILT_STRIDE
        out.audio, out.biome = _ambience(it.group, e, n, z, it.height, clat, clon)
        return out
    rows = [[int(g), round(float(a), 2), round(float(b), 2), round(float(c), 2), round(float(yw), 1),
             round(float(sc), 3), round(float(h), 1), round(float(r), 4)]
            for g, a, b, c, yw, sc, h, r in zip(it.group, e, n, np.asarray(z), it.yaw, it.scale, it.height, it.rank)]
    if tilt is not None:
        for row, p, r in zip(rows, tilt[0], tilt[1]):
            row += [round(float(p), 1), round(float(r), 1)]
    return rows


def _vine_tilt(frame, it, e, n, elev):
    """(pitch, roll) in degrees of each item, or None when the tile has no vines: a vine group (Italy's
    grape_vine_group, 15.9 m along its x, three rows across) lies on the slope as World-to-BeamNG's rows do, its x
    from the ground at its two ends, its y from the ground under its outer rows (VINE_ROW_M); laid flat its ends
    stood 0.8 m clear of a 10 % slope or sank into it. A single row (G_VINE_ROW, _row_fill) pitches from its own ends
    and does not roll (World-to-BeamNG's segments: upright across the row). Everything else 0 (upright)."""
    grp = np.asarray(it.group)
    vine = (grp == G_VINE) | (grp == G_VINE_ROW)
    if not vine.any():
        return None
    k = np.flatnonzero(vine)
    single = grp[k] == G_VINE_ROW
    yaw = np.radians(np.asarray(it.yaw, np.float64)[k])
    c, s = dnp.cos(yaw), dnp.sin(yaw)
    a = np.where(single, 0.5 * VINE_SEG_M - 0.3, 0.5 * VINE_ALONG_M - 1.0)
    w = VINE_ROW_M
    ex = np.concatenate([e[k] + a * c, e[k] - a * c, e[k] - w * s, e[k] + w * s])
    ny = np.concatenate([n[k] + a * s, n[k] - a * s, n[k] + w * c, n[k] - w * c])
    la, lo, _ = frame.enu_to_geodetic(ex, ny, np.zeros(len(ex)))
    _, _, zz = frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))
    zz = np.asarray(zz, np.float64).reshape(4, len(k))
    out = np.zeros((2, len(it)), np.float64)
    out[0, k] = np.degrees(dnp.arctan2(zz[0] - zz[1], 2 * a))
    out[1, k] = np.where(single, 0.0, np.degrees(dnp.arctan2(zz[2] - zz[3], np.full(len(k), 2 * w))))
    return np.clip(out, -VINE_TILT_MAX_DEG, VINE_TILT_MAX_DEG)


ROCK_SINK = 0.35            # a rock sinks this share of its height per unit of ground slope (1 = 45 degrees) ...
ROCK_SINK_MAX = 0.6         # ... up to this share: on a steep slope its downhill side stood clear of the ground and
                            # its flat underside showed (Stelvio pass, the user's report 2026-10-17)
SLOPE_STEP_M = 1.5


SEAT_HALF_M = 1.0           # m: half a square the terrain is drawn in (heightmap: 2 m) ...
SEAT_STEEP_M = 0.6          # ... whose corners differ by more than this (a slope over some 20 %): there a tree is seated
SEATED_NOT = (G_ROCK, G_DESERT_ROCK, G_VINE, G_VINE_ROW, G_CLIFF)       # (each fitted to the ground by its own rule)


def _seat_steep(frame, it, e, n, z, elev):
    """z with the trees and bushes on steep ground no higher than the terrain's drawn squares can be under them
    (earthfast vegseat.rs: at the top of a face they hung in the air). An older native module: z as it is."""
    _ef = fast._ef
    if not hasattr(_ef, "veg_seat"):
        return z
    k = np.flatnonzero(~np.isin(it.group, SEATED_NOT))
    if not len(k):
        return z

    def heights(pts):
        la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], np.zeros(len(pts)))
        return np.ascontiguousarray(frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))[2], np.float64)
    ek, nk = np.ascontiguousarray(e[k], np.float64), np.ascontiguousarray(n[k], np.float64)
    corners = heights(_ef.veg_seat_probes(ek, nk, SEAT_HALF_M, False))
    s = _ef.veg_seat_steep(corners, SEAT_STEEP_M)
    if not len(s):
        return z
    z = z.copy()
    z[k] = _ef.veg_seat(np.ascontiguousarray(z[k], np.float64), s, corners,
                        heights(_ef.veg_seat_probes(ek[s], nk[s], SEAT_HALF_M, True)))
    return z


def _sink_rocks(frame, it, e, n, z, elev):
    """z with the rocks lowered into sloping ground (ROCK_SINK)."""
    rock = (it.group == G_ROCK) | (it.group == G_DESERT_ROCK)
    if not rock.any():
        return z
    k = np.flatnonzero(rock)
    d = SLOPE_STEP_M
    ex = np.concatenate([e[k] + d, e[k] - d, e[k], e[k]])
    ny = np.concatenate([n[k], n[k], n[k] + d, n[k] - d])
    la, lo, _ = frame.enu_to_geodetic(ex, ny, np.zeros(len(ex)))
    _, _, zz = frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))
    zz = np.asarray(zz, np.float64).reshape(4, len(k))
    slope = dnp.hypot(zz[0] - zz[1], zz[2] - zz[3]) / (2 * d)
    z = z.copy()
    z[k] -= np.minimum(ROCK_SINK * slope, ROCK_SINK_MAX) * it.height[k]
    return z


def _fit_cliffs(frame, it, e, n, z, elev):
    """(it, z) with the mapped cliffs' rock-face pieces (G_CLIFF, natural.py) fitted to the drawn ground: their bottom
    under the face's foot, their top over the ground behind (natural_cliff_probes / natural_cliff_fit)."""
    k = np.flatnonzero(it.group == G_CLIFF)
    if not len(k):
        return it, z
    import roads as roadsmod
    ef = natural.require()
    shapes = [float(v) for sh in roadsmod.CLIFF_SHAPES for v in sh]
    f64 = lambda a: np.ascontiguousarray(a, np.float64)     # noqa: E731
    pr = np.asarray(ef.natural_cliff_probes(f64(e[k]), f64(n[k]), f64(it.yaw[k]), f64(it.height[k]), shapes,
                                            float(roadsmod.CLIFF_TALL_M), natural.CLIFF_PROBE_M))
    la, lo, _ = frame.enu_to_geodetic(pr[:, 0], pr[:, 1], np.zeros(len(pr)))
    _, _, zz = frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))
    zc, hc = ef.natural_cliff_fit(f64(it.height[k]), f64(zz), f64(it.rank[k] / 0.3), shapes,
                                  float(roadsmod.CLIFF_TALL_M), natural.CLIFF_SINK_M, natural.CLIFF_OVER_M,
                                  natural.CLIFF_MAX_M)
    z = z.copy()
    z[k] = zc
    height = it.height.copy()
    height[k] = np.asarray(hc, np.float32)
    it = Items(it.lon, it.lat, height, it.radius, it.kind, it.group, it.rank, it.yaw, it.scale)
    return it, z


def _concat_all(parts):
    out = parts[0]
    for p in parts[1:]:
        out = _concat(out, p)
    return out


FLAT_STRIDE = 8             # numbers an item in a flat tile: tile_items' row, in its order


def flat_json(rows):
    """tile_items' rows (a list, or its JsonRows text) as the JSON text of one flat array, FLAT_STRIDE numbers an item,
    the same numbers as json.dumps writes in the rows: no table per item in the game's Lua, which every garbage
    collection walks (trees.lua). The JsonRows text is flattened as text, without Python objects."""
    import json
    if isinstance(rows, JsonRows):
        return "[" + rows[2:-2].replace("],[", ",") + "]" if len(rows) > 2 else "[]"
    return json.dumps([v for r in rows for v in r], separators=(",", ":"))


def groups_list():
    """The tiles' group names: the natural ones only while a BNE_NATURAL_* switch the cells see is on (the files as
    before while off)."""
    return list(GROUPS if natural.VEG_ON else BASE_GROUPS)


NZ_IDS = tuple(range(G_NZ_BROADLEAF, G_NZ_BROADLEAF_CLUMP + 1))     # New Zealand's groups (nz_groups, CLUMP_OF)
NZ_SPARSE = 1       # a tile header's "nzp": its NZ group names only where it has an item of one (write_tile, trees.lua)


def _nz_used(group):
    """The NZ_IDS among a tile's item groups, ascending."""
    g = np.asarray(group)
    if not len(g) or int(g.max()) < NZ_IDS[0]:
        return ()
    return tuple(int(v) for v in np.unique(g) if NZ_IDS[0] <= v <= NZ_IDS[-1])


def tile_groups(used):
    """A tile file's group names (groups_list) with New Zealand's (NZ_IDS) named only when the tile has an item of
    one (used: its item groups, or those of NZ_IDS): "" in the others' places, the list cut after its last name. The
    numbers stay; a tile elsewhere names the groups as before S2 of #1574 (its file byte for byte), and the mod
    registers the NZ shrub caps from the header alone, no row read (trees.lua, Codex r1 P2-2)."""
    names = groups_list()
    have = {int(g) for g in used}
    for g in NZ_IDS:
        if g not in have:
            names[g] = ""
    while names and names[-1] == "":
        names.pop()
    return names


def write_tile(out_dir, vfs_dir, aid, tx, ty, rows, flat=False, geo=None):
    """The tile's file: {"groups", "items": rows}, or with flat (a mod that reads it: hello.vegFlat) {"groups",
    "stride": FLAT_STRIDE, "flat": [...]} (flat_json) under its own name. (vfs path, items). geo: a geotile's
    {"key", "frame", "pivot"} (geo_tile_items; aid unused): in the file too, its name the key's (no anchor)."""
    import json
    stem = geo["key"] if geo is not None else f"{aid}_{tx}_{ty}"
    name = f"veg_{stem}.flat.json" if flat else f"veg_{stem}.json"
    path = os.path.join(out_dir, name)
    tmp = staging.tmp_for(path)
    with open(tmp, "w") as f:
        # (the tile's sound: the forest cloud's nodes and biome, ambience.lua; tile_items as_json's rows carry them)
        sound = {"audio": rows.audio, "biome": rows.biome} if isinstance(rows, JsonRows) else {}
        known = not (isinstance(rows, JsonRows) and rows.nz is None)
        names = (tile_groups(rows.nz if isinstance(rows, JsonRows) else (r[0] for r in rows)) if known
                 else groups_list())
        # (nzp: this header names New Zealand's groups only where the tile has an item of one, tile_groups: the mod
        # registers the NZ caps by name only then. Only in a tile naming one: a tile elsewhere is the file as before)
        mark = {"nzp": NZ_SPARSE} if known and any(names[g] for g in NZ_IDS if g < len(names)) else {}
        if geo is not None:             # (the tile's frame and pivot: the mod places it, geotile.lua)
            sound = dict(sound, frame=list(geo["frame"]), pivot=geo["pivot"])
        if flat:
            # (a tile with vines: TILT_STRIDE, the rows' pitch and roll after FLAT_STRIDE's; an older mod skips them)
            stride = (getattr(rows, "stride", FLAT_STRIDE) if isinstance(rows, JsonRows)
                      else len(rows[0]) if rows else FLAT_STRIDE)
            head = dict({"groups": names}, **mark, **sound, stride=stride, flat=[])
            f.write(json.dumps(head, separators=(",", ":"))[:-3] + flat_json(rows) + "}")
        elif isinstance(rows, JsonRows):  # (tile_items as_json: the items' text, as json.dumps writes them)
            head = dict({"groups": names}, **mark, **sound, items=[])
            f.write(json.dumps(head, separators=(",", ":"))[:-3] + rows + "}")
        else:
            f.write(json.dumps(dict({"groups": names}, **mark, items=rows), separators=(",", ":")))  # the C encoder
    staging.replace(tmp, path)
    return f"{vfs_dir}/{name}", rows.n if isinstance(rows, JsonRows) else len(rows)


# A tile whose build raised FAIL_TRIES times (counted FAIL_EVERY_S apart) is left out for LEFT_OUT_S, twice as long each
# time after, at most LEFT_OUT_MAX_S (Tracker._failed)
FAIL_TRIES = 5
FAIL_EVERY_S = 2.0
LEFT_OUT_S = 60.0
LEFT_OUT_MAX_S = 480.0


class _Fail:
    """One tile's failed builds (Tracker.fails): counted, the last counted at, left out until (None: not), for how long
    the next time."""
    __slots__ = ("n", "at", "until", "hold")

    def __init__(self):
        self.n, self.at, self.until, self.hold = 0, -1e9, None, LEFT_OUT_S


class Tracker:
    """Per connection: which tiles of a kind the mod has (as roads.Tracker): vegetation tiles by default
    (messages veg_tile / veg_drop); the far buildings use one too (buildings.FAR_*)."""

    def __init__(self, send_m=SEND_M, drop_m=DROP_M, per_pose=BUILD_PER_POSE, kind="veg", skip_m=None, group=None,
                 unit=1, inner=None, geo=False, z=None, group_z=None, rebuild_history=True):
        # group G (the far buildings under the skyline tiles): every tile of a G x G group whose square comes within
        # send_m is wanted (a skyline tile shows only while none of its tiles do: no overlap, no hole). unit U (the
        # skyline tiles): keys are U x U squares of road tiles; inner (m, G): squares whose G-group comes within m are
        # not wanted (the far buildings' own groups)
        self.group, self.unit, self.inner = group, unit, inner
        self.aid = None
        self.sent = set()
        self.building = set()
        self.send_m, self.drop_m, self.per_pose, self.kind = send_m, drop_m, per_pose, kind
        # skip_m: tiles within this (as roads.tiles_near: a disc) are not built: the far buildings under the road
        # tiles, which carry the full buildings (the mod would hide them at once; ~36 of a teleport's ~196 tiles)
        self.skip_m = skip_m
        # its own threads (per_pose): in the loop's shared executor the tiles queued behind other trackers' builds
        # blocked on the road processes, which re-plan every road cell for a new anchor: after a rebase at 90 mph
        # not one tree tile came for minutes (2026-10-17, salt flats)
        self.pool = None
        self.futs = {}
        # geo: keys are geotiles (geotiles.Z, the global grid): what was sent stays sent across anchors (the mod
        # re-places it at a rebase, geotile.lua), the tiles near a point found by their quads in the anchor's world
        # (on_pose's frame); build(gx, gy) and the messages carry the tile's frame and pivot
        self.geo = bool(geo)
        # (geotiles of zoom z: geotiles.Z by default; group_z: whole groups, every tile under each zoom-group_z tile
        # that comes within send_m (the far buildings under the skyline's squares); inner (m, _): the tiles within m
        # not wanted (the skyline: where the far buildings' squares are, those being its own tiles))
        self.z, self.group_z = z, group_z
        self.frame = None
        self.rebuilt = 0            # tiles built again for a key sent before (diagnostics: 0 with geo)
        self.ever = set() if rebuild_history else None
        # (geotiles: redo_all, the tiles sent asked for again, sent again only where their file changed; digests: the
        # sent files' digests are kept for that, earthd's stale mode turns it on)
        self.redo, self.sent_h, self.digests = set(), {}, False
        self.epoch = 0              # (drop_all: a build started before it lands unwanted)
        self._gate = None           # last geotile pass's inputs, for the TRACK_MOVE_M gate
        self.fails = {}             # key -> _Fail

    def redo_all(self):
        """Every geotile sent is asked for again (earthd Connection.stale_run's swap: they may be an older version's);
        one whose file comes back the same is not sent."""
        if self.geo:
            self.redo = set(self.sent)
            self._gate = None

    def close(self):
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)

    def forget(self):
        """The mod has none of the tiles sent (its level loaded again, earthd Connection.forget_world): every one is
        wanted again (those building land as new ones)."""
        self.sent, self.fails = set(), {}
        self.aid = None
        self._gate = None

    def progress(self):
        """(done, wanted) of the tiles round the car at the last pose (done: sent to the mod); (0, 0) before one."""
        fast.require(551, "tracker_progress")
        return fast._ef.tracker_progress(getattr(self, "car", ()), self.sent, None, None, None, None, None)

    def on_pose(self, conn, aid, x, y, loop, build, view=None, foci=(), frame=None, tree=None):
        """As roads.Tracker.on_pose: the tiles within send_m of the car (x, y) and of the camera when it is away
        (view), the car's first; dropped beyond drop_m of both. foci: other vehicles' collision foci (x, y, r, ...)
        whose trees collide: the tiles within r + 128 m of each, after the car's and camera's, kept within r + 256 m.
        tree: the car's time-to-reach tree (reach.Tree; geotiles only): the car's tiles in its order
        (reach.order_geotiles: right round the car, then along the way it goes) instead of nearest first."""
        from runtimeprofiler import TileJobs
        import geotiles
        fast.require(551, "scenery tile tracker")
        if self.geo and frame is None:
            return
        if aid != self.aid:
            if self.geo:
                self.frame = frame
            else:
                for f in self.futs.values():
                    f.cancel()
                self.sent, self.building, self.futs, self.fails = set(), set(), {}, {}
            self.aid = aid
        if self.pool is None:
            self.pool = TileJobs(self.per_pose, f"{self.kind}-{'geo' if self.geo else 'tile'}")
        if self.fails:
            self._try_again()
        view = tuple(view) if view else None
        start = functools.partial(self._start, conn, loop, build)
        if self.geo:
            z = self.z or geotiles.Z
            fast._ef.scenery_geo(self, aid, frame, (x, y), view, foci, tree, z, time.monotonic(),
                                 TRACK_MAX_S, TRACK_MOVE_M, start,
                                 functools.partial(self._drop_geo, conn, z))
        else:
            fast._ef.anchor_tiles(self, conn, aid, (x, y), view, foci, None, False, 0., start, None)

    def _start(self, conn, loop, build, key):
        out_dir = getattr(getattr(conn, "s", None), "out_dir", None)
        digest = self.geo and (self.digests or key in self.redo)
        job = functools.partial(staging.build_inline, build, out_dir, digest)
        if hasattr(getattr(conn, "s", None), "matslots") and self.kind in ("bldfar", "bldsky", "brfar", "bldpack", "bldhz"):
            job = functools.partial(staging.prepare_shapes, conn.s, self.kind, self.geo, self.aid, key, job)
        args = key if self.geo else (self.aid, *key)
        self.building.add(key)
        fut = self.futs[key] = loop.run_in_executor(self.pool, job, *args)
        if self.geo:
            fut.add_done_callback(lambda f, e=self.epoch: self._built_geo(conn, key, f, e))
        else:
            fut.add_done_callback(lambda f, a=self.aid: self._built(conn, a, key, f))

    def _drop_geo(self, conn, z, key):
        import geotiles
        self.sent.discard(key)
        self.sent_h.pop(key, None)
        self.fails.pop(key, None)
        name = geotiles.key(*key, z)
        conn.send({"type": f"{self.kind}_drop", "anchorId": self.aid, "key": name})
        gone = getattr(getattr(conn, "s", None), "geo_dropped", None)
        if callable(gone):
            gone(self.kind, key, name)

    def drop_all(self, conn):
        """Every geotile sent dropped (a drop message each) and the builds in flight left unwanted (their results are
        not sent): the kind turned off while its tiles show (the horizon ring at the Near building distance, Codex
        review: with no more poses its tiles were never dropped)."""
        import geotiles
        z = self.z or geotiles.Z
        self.epoch += 1
        for f in list(self.futs.values()):
            f.cancel()
        self.futs, self.building = {}, set()
        gone = getattr(getattr(conn, "s", None), "geo_dropped", None)
        for k in sorted(self.sent):
            conn.send({"type": f"{self.kind}_drop", "anchorId": self.aid, "key": geotiles.key(*k, z)})
            if callable(gone):
                gone(self.kind, k, geotiles.key(*k, z))
        self.sent, self.sent_h, self.redo, self.car, self.fails = set(), {}, set(), set(), {}

    def _failed(self, key, e, what):
        """key's build raised e: it is asked for again, but after FAIL_TRIES failures it is left out for a while
        (LEFT_OUT_S): taken as sent, without a message. Before, it was asked for on the very next pose for good, and as
        the nearest go first, per_pose such tiles by the car held every place: two far bridge squares with a NaN deck
        height, and not one of the 44 round the car came (GitHub #2263). The network's errors never count (OSError:
        netfetch.FetchError is one), nor a job given up or cancelled, nor one its pool ended before it ran
        (pools.NeverRan). One whose process died or hung does count, though another's job may have broken the pool: a
        tile that breaks it each time would be asked for without end, and none of the others' would come (3 of 46 in a
        test); one left out for another's fault comes after LEFT_OUT_S.
        Taken as sent, to whoever reads it: progress() counts it done, so what waits for this kind goes on; the mod
        ignores the drop of a key it does not have, and keeps the square's coarser buildings (roads.lua squareFilled),
        as it did while the tile was asked for without end."""
        from concurrent.futures import CancelledError
        import netfetch
        import pools
        log.debug("%s %s %s: %s: %s", self.kind, what, key, type(e).__name__, e)
        if isinstance(e, (OSError, MemoryError, pools.Abandoned, netfetch.RequestCancelled, pools.NeverRan,
                          CancelledError)):
            return
        f = self.fails.setdefault(key, _Fail())
        now = time.monotonic()
        if now - f.at < FAIL_EVERY_S:
            return
        f.n, f.at = f.n + 1, now
        if f.n < FAIL_TRIES:
            return
        f.until, f.hold = now + f.hold, min(2 * f.hold, LEFT_OUT_MAX_S)
        self.redo.discard(key)
        self.sent.add(key)
        if f.n == FAIL_TRIES:
            log.warning("%s %s %s left out for now, its build failed %d times: %s: %s", self.kind, what, key, f.n,
                        type(e).__name__, e, exc_info=e)

    def _try_again(self):
        """The tiles left out long enough (_failed) asked for once more: a geotile as redo_all's (it stays counted as
        sent meanwhile), an anchor's tile as one not sent."""
        now = time.monotonic()
        for k in [k for k, f in self.fails.items() if f.until is not None and now >= f.until]:
            if k not in self.sent:          # (dropped since)
                del self.fails[k]
                continue
            self.fails[k].until = None
            if self.geo:
                self.redo.add(k)
                self._gate = None
            else:
                self.sent.discard(k)

    def _built_geo(self, conn, key, fut, epoch=None):
        import geotiles
        if epoch is not None and epoch != self.epoch:
            return                      # (started before drop_all: unwanted)
        self.building.discard(key)
        self.futs.pop(key, None)
        if fut.cancelled():
            return
        try:
            res = fut.result()
        except Exception as e:
            self._failed(key, e, "geotile")
            return
        pre = res if isinstance(res, staging.Inlined) else None
        if pre is not None:
            res = pre.res
        if res is None:
            return
        self.fails.pop(key, None)
        path, n, frame, pivot = res[:4]
        shapes = res[4] if len(res) > 4 else None       # (the far geotiles': {what: shape file}, pooled paths below)
        h = pre.digest if pre is not None else None
        if h is None and (self.digests or key in self.redo):
            try:
                import hashlib
                with open(os.path.join(conn.s.out_dir, os.path.basename(path)), "rb") as f:
                    h = hashlib.sha1(f.read()).digest()
            except (OSError, AttributeError):
                pass
        fast.require(551, "scenery_result")
        if not fast._ef.scenery_result(self, key, h):
            return
        m = {"type": f"{self.kind}_tile", "anchorId": self.aid, "key": geotiles.key(*key, self.z or geotiles.Z),
             "path": path, "n": n, "frame": [float(frame[0]), float(frame[1])], "pivot": float(pivot)}
        s = getattr(conn, "s", None)
        out_dir = getattr(s, "out_dir", None)
        data = pre.data if pre is not None else staging.inline_json(out_dir, path) if out_dir else None
        if data is not None:
            m["data"] = data
        pool = pre.pool if pre and pre.prepared is not None else getattr(s, "pool_shapes", None)
        if shapes and pool is not None:
            slots = pool(conn, shapes)
            if slots:
                m["slots"] = slots
        conn.send(m)

    def _near(self, x, y, m, unit=None, group=None):
        """Keys (tiles, or unit x unit squares of tiles) whose square, or whose group's square, comes within m."""
        import roads as roadsmod
        fast.require(551, "tracker_near")
        return fast._ef.tracker_near(x, y, m, roadsmod.TILE, self.unit if unit is None else unit,
                                     self.group if group is None else group)

    def _dist(self, k, x, y):
        import roads as roadsmod
        fast.require(551, "tracker_distance")
        return fast._ef.tracker_distance(k, x, y, roadsmod.TILE, self.unit, self.group)

    def _built(self, conn, aid, key, fut):
        if aid != self.aid:                 # (an old anchor's: the same key may be in flight for the new one)
            return
        self.building.discard(key)
        self.futs.pop(key, None)
        if fut.cancelled():
            return
        try:
            res = fut.result()
        except Exception as e:
            self._failed(key, e, "tile")
            return
        pre = res if isinstance(res, staging.Inlined) else None
        if pre is not None:
            res = pre.res
        if res is None:                 # its cells not at hand yet: asked again on a later pose
            return
        path, n = res
        self.fails.pop(key, None)
        self.sent.add(key)
        m = {"type": f"{self.kind}_tile", "anchorId": aid, "key": f"{key[0]}_{key[1]}", "path": path, "n": n}
        out_dir = getattr(getattr(conn, "s", None), "out_dir", None)
        data = pre.data if pre is not None else staging.inline_json(out_dir, path) if out_dir else None
        if data is not None:                # (the game need not open the file: staging.inline_json)
            m["data"] = data
        pool = pre.pool if pre and pre.prepared is not None else getattr(getattr(conn, "s", None), "pool_shapes", None)
        if self.kind in ("bldfar", "bldsky", "brfar", "bldpack") and pool is not None:     # its mesh at a pooled shape path (matslots.py)
            slots = pool(conn, {"shape": f"{self.kind}_{aid}_{key[0]}_{key[1]}.cdae"})
            if slots:
                m["slots"] = slots
        conn.send(m)
