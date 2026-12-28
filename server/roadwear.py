"""Road surface wear (the user, 2026-11-10: "lets use as many assets as needed to give this world detail and
variety"): the stock maps' wear decals on our paved roads, as pieces of the tile's road mesh (no objects of their own).

Real roads first (Mapillary 2026-11-10, docs/research/streetview/wear_*): Iowa's concrete US-30 shows its transverse
slab joints every ~5 m, a joint between the lanes and darker slabs; Baltimore's streets new black asphalt with grey
utility patches, a manhole cover in a lane; Munich's streets darker wheel paths and patched rectangles. The stock maps
(game_assets/level_usage) draw this with 252 DecalRoad materials; a DecalRoad is an object each (a frame cost), so the
pieces here go into the tile's one road mesh instead, a handful of materials reused everywhere:

  bne_wear_tread    tyre polish along the lanes (tread_marks_worn), tertiary roads and up
  bne_wear_sealed   a tar-sealed crack network (AsphaltRoad_joint_01's), maintained roads of middling age
  bne_wear_cracks   alligator cracking in a wheel path (m_asphalt_cracks_02's), poor surfaces
  bne_crack_line    one crack / joint line (road_crack's): a concrete road's slab joints across and its lane joints,
                    the paving joint along an old two-way road, transverse cracks out of town
  bne_spot_patch    repair patches (the asphalt_patches atlas: 8 shapes)
  bne_spot_pothole  potholes (the m_asphalt_pothole_decal atlas: 4), the worst surfaces only
  bne_spot_manhole  manhole covers and small lids (Italy's ground parts atlas), town streets
  bne_spot_oil      oil spots (oilstains) in a parking lot's stalls and down service roads

Our materials (roadwear.materials.json) point at the stock textures under /assets. The strips fade in and out at
their ends through the fade uv the dirt strips use (roadmesh FADE_PREFIX, the opacity detail map on the second uv).

The layout is native (earthfast.wear_plan, roadwear.rs): deterministic per road (its id's seed, distances along its
whole centre line), cut at the other carriageways. The condition of a surface comes from OpenStreetMap's smoothness
where mapped, else a seeded value by class, varied per 250 m stretch.

A curbless rural road's asphalt edge is the stock grassy one (roads.GRASS_EDGE_DECAL, m_road_edge_dirt_grass) instead
of gravel and dirt where the land cover beside it is grass, crops or woods (verges; the Iowa and Maryland photos:
grass to the asphalt on the minor roads, gravel shoulders on the highways).

In the autumn (season.amounts_for: the server's --season, "auto" = today's date at the place, either hemisphere)
fallen leaves (bne_spot_leaves, m_fallen_leaves_decal) lie along the edges where trees stand beside the road (WorldCover
tree cover at the verge), as many as the season's fall amount (quantized to quarters: the revisit keys, wear_key).

Tiers (the settings' road detail, BNE_ROAD_WEAR overrides): 0 none, 1 tyre polish, concrete joints and grassy edges
(three materials at most: low-end machines), 2 everything. The road tiles' wear argument is {"tier", "season"}
(earthd.Server.wear_arg) or a tier alone.
"""
import hashlib  # noqa: F401  (used by wearplan.rs)
import os

import numpy as np  # noqa: F401  (used by wearplan.rs)

TIERS = {"off": 0, "basic": 1, "full": 2}
ENV_TIER = TIERS.get(os.environ.get("BNE_ROAD_WEAR", "").strip().lower())   # (None: the setting's)
DEFAULT_TIER = 2
CUT_MARGIN = 0.5            # m past another carriageway's edge a piece stops (roads.CUT_MARGIN)
NA = 15                     # roadwear.rs attrs columns

K_TREAD, K_SEALED, K_CRACKS, K_LINE, K_ACROSS, K_PATCH, K_POTHOLE, K_MANHOLE, K_OIL, K_LEAVES = range(10)
# kind -> look (layer: roadmesh.LIFT; "p": the DecalRoad priority, unused in a mesh); strips with "fade" carry
# s0 / s1 / slen / fends (roadmesh._fade_uv); "feather": 0 leaves out the strip's side rows (its texture is soft)
LOOKS = {
    K_TREAD: {"m": "bne_wear_tread", "p": 9, "layer": "wear", "fade": True, "feather": 0},
    K_SEALED: {"m": "bne_wear_sealed", "p": 9, "layer": "wear2", "fade": True},
    K_CRACKS: {"m": "bne_wear_cracks", "p": 9, "layer": "wear2", "fade": True},
    K_LINE: {"m": "bne_crack_line", "p": 8, "layer": "wline"},
    K_ACROSS: {"m": "bne_crack_line", "p": 8, "layer": "wline"},
    K_PATCH: {"m": "bne_spot_patch", "p": 8, "layer": "spot"},
    K_POTHOLE: {"m": "bne_spot_pothole", "p": 8, "layer": "spot"},
    K_MANHOLE: {"m": "bne_spot_manhole", "p": 8, "layer": "spot"},
    K_OIL: {"m": "bne_spot_oil", "p": 8, "layer": "spot"},
    K_LEAVES: {"m": "bne_spot_leaves", "p": 8, "layer": "spot"},
}
# The road revamp v2's surface overlays (P1c, BNE_SURFACE_V2: roadmesh.SURFACE_V2; the user, studying the stock maps:
# "they use that 2nd layer alot to both add more texture to the roads and to hide seems between the road and diffrent
# terrain"): earthfast.surface_plan's pieces (roadwear.rs) over 70-90 % of the asphalt as in the stock maps. The surface
# variation (the stock AsphaltRoad_variation textures: faint mottling and streaks, 5-24 % opaque) in 5-9 m strips about
# 50 m long, 10 m end fades, texture length about 100 m, running on through the junction mouths; tyre wear (the stock
# tread_marks_worn at its stock tint and opacity: ours at full brightness and opacity were the "very bright" bands of
# 2026-11-11) up to 4-5 m wide on the lane centres, capped at one lane on urban surface streets in 40-60 m runs with 5-20 m fades, in place of K_TREAD; repair patch strips
# (the stock road_patches1 strip) about 8 a km, 15-40 m long, half of them with a joint line across each end. Their
# materials (roadwear.materials.json) write no depth: roadmesh.v2_rank orders them.
SURFACE_V2 = os.environ.get("BNE_SURFACE_V2", "off").strip().lower() in ("on", "1", "yes", "true")
K_VAR1, K_VAR2, K_TREAD2, K_PATCH2 = 10, 11, 12, 13
LOOKS_V2 = {
    K_VAR1: {"m": "bne_wear_var_01", "p": 5, "layer": "var", "fade": True, "feather": 0},
    K_VAR2: {"m": "bne_wear_var_02", "p": 5, "layer": "var", "fade": True, "feather": 0},
    K_TREAD2: {"m": "bne_wear_tread2", "p": 9, "layer": "wear", "fade": True, "feather": 0},
    K_PATCH2: {"m": "bne_wear_patchstrip", "p": 7, "layer": "patch", "fade": True, "feather": 0},
}
MATERIALS = tuple(sorted({v["m"] for v in LOOKS.values()}
                         | ({v["m"] for v in LOOKS_V2.values()} if SURFACE_V2 else set())))     # (prewarm.py)
# The full-lane strips (tyre polish, sealed and alligator crack networks) are left out for now (the user, in game at
# Fells Point 2026-11-11: "the extra road decals look out of place and very bright"): in the road mesh their stock
# opacity maps did not shape them (whole bright bands across each lane; darkened, uniform brown bands like rails).
# BNE_WEAR_STRIPS=on draws them (for reworking the materials); the spots and crack lines stay.
STRIPS_ON = os.environ.get("BNE_WEAR_STRIPS", "off").strip().lower() == "on"
STRIP_KINDS = (K_TREAD, K_SEALED, K_CRACKS, K_MANHOLE)   # (the manhole covers too: bright white discs in game)
# With the v2 surface overlays (SURFACE_V2) the full-lane strips are left out even with BNE_WEAR_STRIPS=on: the v2
# lane-centre wear replaces the polish, its variation and repair patch strips the sealed and crack networks. Drawn
# too, the sealed / crack strips lay over the v2 pieces on the same lanes 0.2 mm apart (Revamped roads + Wear strips,
# 2026-11-19: +1,030 m2 of overlays within 1 mm of another's at Fells Point, 380 m2 at the Queensboro Bridge, 20 more
# samples under the ground at the Stelvio, markprobe): two wear layers on one lane. The manhole covers stay.
V2_REPLACES = (K_TREAD, K_SEALED, K_CRACKS)


_rw_api = None
_rw_ctx = None


def _rw_native():
    global _rw_api, _rw_ctx
    import sys
    import fast
    fast.require(714, "roadwear plans")
    if getattr(fast._ef, "ROAD_WEAR_ABI", None) != 2:
        raise fast.NativeMissing("Rebuild earthfast for roadwear plans. " + fast.REBUILD)
    _rw_ctx = sys.modules[__name__]
    _rw_api = fast._ef
    return _rw_api


def _grid(cols, rows):
    """Atlas cells (u0, v0, u1, v1), row 0 at the top (the shape's v runs up from the sheet's bottom:
    markings.arrow_quad)."""
    return (_rw_api or _rw_native()).rw_grid(_rw_ctx, cols, rows)


# the manhole sheet: square cover, round cover, plate (three quarters), and the bottom right quarter's four lids
_SMALL = _rw_native().rw_small(_grid(2, 2))
CELLS = {
    K_PATCH: _grid(4, 2),
    K_POTHOLE: _grid(2, 2),
    K_MANHOLE: ((0.0, 0.5, 0.5, 1.0), (0.5, 0.5, 1.0, 1.0), (0.0, 0.0, 0.5, 0.5)) + _SMALL,
    K_OIL: ((0.0, 0.0, 1.0, 1.0),),
    K_LEAVES: ((0.0, 0.0, 1.0, 1.0),),
}
CLASS_CODE = {"motorway": 0, "trunk": 1, "primary": 2, "secondary": 3, "tertiary": 4, "residential": 5,
              "unclassified": 5, "living_street": 5, "service": 6}
# OpenStreetMap smoothness -> condition (0 ruined .. 1 new)
SMOOTHNESS = {"excellent": 0.95, "good": 0.75, "intermediate": 0.45, "bad": 0.2, "very_bad": 0.1, "horrible": 0.04,
              "very_horrible": 0.02, "impassable": 0.0}


def tier_of(setting):
    """The tier for a setting value ('off' / 'basic' / 'full', a number, a wear argument {"tier", "season"}, None:
    DEFAULT_TIER); BNE_ROAD_WEAR wins."""
    return (_rw_api or _rw_native()).rw_tier_of(_rw_ctx, setting)


FALL_STEP = 0.25            # the fall amount's quantum (the revisit keys change at most four times a season)
WINTER_LEAVES = 0.5         # the fallen leaves in a bare winter, of a full fall's


def fall_of(wear, lat):
    """The season's fall amount (0..1, FALL_STEP steps) for a wear argument at latitude lat: its "season" mode
    (season.amounts_for; "off" without one)."""
    return (_rw_api or _rw_native()).rw_fall_of(_rw_ctx, wear, lat)


def wear_key(wear, lat):
    """The wear's part of a road tile's revisit key: (tier, fall amount at lat)."""
    return (_rw_api or _rw_native()).rw_wear_key(_rw_ctx, wear, lat)


def _seed(fid):
    return (_rw_api or _rw_native()).rw_seed(_rw_ctx, fid)


def _condition(feats, i):
    return (_rw_api or _rw_native()).rw_condition(_rw_ctx, feats, i)


# A curbless rural road's asphalt edge (roads.EDGE_DECAL, gravel and dirt) is the grassy one (roads.GRASS_EDGE_DECAL)
# where grass grows to it: the WorldCover class GRASS_SIDE_M beside the asphalt, every GRASS_STEP_M along it, is
# vegetation (trees, grassland, cropland, wetland, mangroves, moss) at GRASS_SHARE of the points at least. Shrubland
# (the dry West's scrub, bare between the bushes) and bare, built-up, snowy or watery land keep the dirt edge; so do
# the classes with gravel shoulders (motorways, trunk and primary roads).
GRASS_CLASSES = (10, 30, 40, 90, 95, 100)
GRASS_ROADS = {"secondary", "tertiary", "residential", "unclassified", "living_street", "service", "unknown"}
GRASS_SIDE_M = 2.0
GRASS_STEP_M = 12.0
GRASS_SHARE = 0.6


TREE_CLASS = 10


def verges(frame, roads, cover_fn, has_sidewalks, fall=0.0):
    """({(fid, side)} of build_tile's roads whose asphalt edge on that side (+1 left / -1 right of the geometry, as
    roads.extras' edge decals) is grass, {(fid, side): fallen leaves 0..1} (fall x the share of tree cover beside it)).
    cover_fn(lat, lon) -> (WorldCover classes, complete): one call for all."""
    native = _rw_api or _rw_native()
    asked = native.rw_verge_points(_rw_ctx, frame, roads, has_sidewalks, fall)
    if asked is None:
        return set(), {}
    spans, lat, lon = asked
    try:                        # (the land cover may wait for a download: not under a native call)
        cls = np.asarray(cover_fn(lat, lon)[0])
    except Exception:           # (no land cover: the dirt edge, no leaves)
        return set(), {}
    return native.rw_verges(_rw_ctx, spans, cls, fall)


def tile_chunks(roads, seen, box, tier, exclude=None, aisles=(), skip=(), leaves=None):
    """The wear chunks of a tile's roads (build_tile's roads: (fid, spec, centreline (k, 3), lon)); seen: fid ->
    (feats, i, spec) (OpenStreetMap's smoothness); box: x0 y0 x1 y1 the pieces are laid in (the mesh is cut at the
    tile); exclude(fid, other fid): the other road does not cut this one's pieces (a straight continuation, a ramp's
    merge); aisles: a parking lot's aisles (their stalls' oil); skip: roads without wear of their own (a piece inside a
    junction); leaves: {(fid, side): fallen leaves 0..1} (verges). Chunks carry "wear": 1 (no DecalRoad fallback
    draws them)."""
    return (_rw_api or _rw_native()).rw_tile_chunks(_rw_ctx, roads, seen, box, tier, exclude, aisles, skip, leaves)


# Puddles (the 2026-11-26 playtest: "theres no puddles either. remember this game has physicly based textures"): where
# rain water stands on a paved road, laid by the native earthfast.puddle_plan (roadwear.rs: the sags of the centre
# line's profile, a kerb's gutter, the wheel paths' ruts; from each road's seed and distance along it, as the wear),
# quads of the puddle atlas (PUDDLE_CELLS: 4 shapes a row, the rows ever shallower). The chunks carry "puddle": 1:
# roadmesh.build leaves them out of the road mesh, and a geotile's skin draws them as a mesh of their own (blockworker
# _geo_skin_build: the "puddle" part), which the mod shows only while the ground is wet (wetlook.lua: the material's
# alpha threshold falls as the rain fills them, rises as they dry: a smooth water film, roughness 0.06, its colour the
# overcast sky a puddle mirrors: broker r9, our static meshes got no sky reflection at Normal, a dark film vanished on
# the wet asphalt; an APPROXIMATION for the missing reflections until a real reflection source, a later job: see
# wetlook.lua). BNE_PUDDLES=off: none (keyed by the build switches).
PUDDLES = os.environ.get("BNE_PUDDLES", "on").strip().lower() not in ("off", "0", "no", "false")
PUDDLE_MATERIAL = "bne_puddle"
PUDDLE_CELLS = _grid(4, 4)
PUDDLE_KINDS = (20, 21, 22)      # roadwear.rs K_PUDDLE_SAG / GUTTER / RUT


def puddle_chunks(roads, seen, box, has_sidewalks, exclude=None, skip=()):
    """The puddle chunks of a tile's roads (tile_chunks's arguments; has_sidewalks(spec): kerbs along its edges, the
    gutters). One chunk of quads ("quads": 1, "puddle": 1, "wear": 1: no DecalRoad fallback draws it), or none."""
    return (_rw_api or _rw_native()).rw_puddle_chunks(_rw_ctx, roads, seen, box, has_sidewalks, exclude, skip)


def puddle_spots(chunks, mesh, origin):
    """A skin's puddles as spots for the mod's aquaplaning (the native earthfast.puddle_spots: per quad of the chunks
    marked "puddle" its centre, along axis, half sizes and atlas cell, its height the mean of the puddle mesh's
    vertices inside it; quads the tile's clip left without any are not there): one flat list, 8 numbers a spot
    (x, y, z relative to origin, ux, uy, a, b, cell), for the skin's "puddle" part (blockworker _geo_skin_build)."""
    return (_rw_api or _rw_native()).rw_puddle_spots(_rw_ctx, chunks, mesh, origin)


def surface_chunks(pts, off, rows, excl, box, tier):
    """The v2 surface pieces (SURFACE_V2: earthfast.surface_plan) as road mesh chunks; tile_chunks's arrays (the roads'
    centre lines, offsets, attrs rows, excluded pairs), box and tier. Each strip carries its end fade ("fend_m")."""
    return (_rw_api or _rw_native()).rw_surface_chunks(_rw_ctx, pts, off, rows, excl, box, tier)
