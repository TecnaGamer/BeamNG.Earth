"""Roads near the player (docs/ROADMAP.md v1.6 "Roads"; first cut 2026-10-11): Overture road segments
from the map-data cache (mapdata.py "roads"), drawn by the mod as DecalRoads on the physics ground, and
painted into the surface masks (surface.py) so the tyres feel asphalt or dirt.

Tiles: TILE x TILE m squares of the anchor's ENU frame, keyed (anchor, tx, ty). The Tracker of a
connection keeps the tiles within SEND_M of the player sent (built in a worker, written to
`roads_<a>_<tx>_<ty>.json` in the session folder, announced with a `roads_tile` message) and drops
those beyond DROP_M (`roads_drop`). An anchor change re-sends everything in the new frame; the mod
drops the old anchor's roads then.

A tile's file is a list of chunks, each one DecalRoad:
    {"m": material, "w": width m, "tl": texture length m, "p": render priority, "n": [[x, y, z], ...],
     "h": curb height m (sidewalks only: the mod raises a slab this far above the road near the player)}
with x, y, z in the anchor frame (z on the DEM, the DecalRoad snaps its nodes to the ground anyway)
and at most MAX_NODES nodes. Roads are clipped to the tile (OVERLAP m past its edge), simplified
(RDP, SIMPLIFY_M) and split. Deterministic: a pure function of the cells' road data, the frame and
the DEM.

Not yet: grading the ground under roads, markings, junction shapes, bridges and tunnels (segments
flagged as bridge / tunnel or off ground level are left out), the navgraph.
"""
import json
import functools
import logging
import math
import collections
import hashlib
import os
import threading
import time
from collections import OrderedDict, namedtuple

import numpy as np
import dmath
import dnp
import fast

import junctions
import mapcells
import mapgeom
import racedig
import roadmesh
import roadsurf
import roadsmooth
import roadshape
import roadsys
import staging
import structures

log = logging.getLogger("earthd.roads")

VERSION = 1
TILE = 256.0            # m, tile side in the anchor frame
SEND_M = float(os.environ.get("BNE_ROADS_SEND_M", "640"))     # tiles whose square comes this close to the player
                                                                # (Euclidean, tiles_near: a disc) are sent
DROP_M = float(os.environ.get("BNE_ROADS_DROP_M", str(SEND_M + 320)))   # ... and dropped beyond this
OVERLAP = 2.0           # m a road reaches past its tile's edge (no gap at tile seams)
SIMPLIFY_M = 0.25       # RDP tolerance (Road Spline's layerMgr)
SIMPLIFY_Z_M = 0.05     # ... and the vertical one of lines drawn at their own heights (decks, tunnels: simplify ztol)
MAX_NODES = 100         # nodes per DecalRoad (Road Spline's chunk size)
MAX_SPACING = 12.0      # m between nodes at most (official maps: median 11-12 m)
BUILD_PER_POSE = 4      # tiles started per pose at most
# At speed the tiles reach along the car's path (the user, 2026-10-19: "Going high speeds the road texture can struggle
# to keep up ... even if we have to sacrifice some things further away from the car"): above FAST_MS the tiles within
# CORRIDOR_M of the path ahead are wanted too, up to LEAD_S of driving (LEAD_MAX_M at most), and every wanted tile is
# built in the order the car reaches it (path_key): the corridor first, the ones beside and behind the car last.
FAST_MS = 25.0          # m/s (56 mph)
# (14 s / 2 km until 2026-11-03: the measured lead sat at that cap, ~800 m at 120 mph. 30 s on the Windows test PC
# (Ryzen 3600, I-10 120 mph): road lead p10 352 -> 832 m, median 800 -> 1632 m, no poll with the car past its roads
# (10 before), block times and holds the same; the user: "the world should generate far ahead")
LEAD_S = float(os.environ.get("BNE_ROADS_LEAD_S", "30"))         # s of driving ahead
LEAD_MAX_M = float(os.environ.get("BNE_ROADS_LEAD_M", "5000"))
CORRIDOR_M = 160.0      # m either side of the path
SIDE_PENALTY = 4.0      # a tile off the path counts this many times its sideways distance (path_key)
# Below FAST_MS with the car's time-to-reach tree (reach.MIN_V up: GeoTracker.on_pose) the tiles within SEND_M are built
# in the tree's order, but the ones within INSURE_M of the car first, by their distance (a wrong guess at a junction,
# a U-turn: the ground right round the car is never left to the tree's chances)
INSURE_M = TILE / 2

# class -> (width m, paved by default). Classes not here (footway, path, steps, cycleway, ...) are
# left out for now.
STYLE = {
    "motorway": (11.0, True), "trunk": (9.0, True), "primary": (8.0, True), "secondary": (7.5, True),
    "tertiary": (6.5, True), "residential": (6.0, True), "living_street": (5.0, True),
    "unclassified": (5.5, True), "service": (4.0, True), "track": (3.5, False), "unknown": (5.0, True),
    # racetracks (OpenStreetMap highway=raceway, osmtags.raceways: GitHub #143): a circuit's typical 12 m unless its
    # width is mapped; no markings, sidewalks, furniture or traffic (not in those classes' sets nor navgraph.DRIVE),
    # and graded by the terrain alone (grading.UNGRADED: an oval's banking stays)
    "raceway": (12.0, True),
    # OSM highway=busway (osmtags.busway_features): its own carriageway. Overture's transportation
    # segments omit it (the Dutch Zuidtangent is absent), so the class stays idle until that append.
    "busway": (7.0, True),
    # a street closed to cars (OSM highway=cycleway with sidewalk=both / left / right: a filtered street, its
    # pavements beside it; _spec_inputs leaves every other cycleway out): a carriageway with its sidewalks, no markings,
    # not in the AI's graph (navgraph.DRIVE). Warren Street's filtered block in London was bare ground between the
    # houses (the user's report 2026-11-12)
    "cycleway": (5.0, True),
}
PAVED = {"paved", "asphalt", "concrete", "metal", "wood", "tar", "bitumen"}
COBBLE = {"paving_stones", "sett", "cobblestone", "unhewn_cobblestone", "bricks",   # Overture: "paving_stones"
          "interlocking", "paver", "paver_blocks"}      # (South Asia's names, PR #146)
# interlocking concrete pavers under the names the map gives them (surface_kind: a street paved with them is a
# cobble street, not a gravel track)
COBBLE_ALIASES = {"interlocking_pavers", "interlocking_stones", "pavers", "block_pavers", "paving_stone",
                  # OSM's surface=stone is mostly stone paving (flagstones, slabs), not a rock track (merge review of
                  # PR #119, 2026-10-22)
                  "stone", "stones",
                  # flagstone paving and tiles (from PR #971 by teddante): paved, not the class's own surface
                  "flagstone", "flagstones", "tiles"}
GRAVEL = {"gravel", "fine_gravel", "compacted", "pebblestone", "wbm", "laterite"}   # (water-bound macadam: PR #146)
# ... and the values that do mean "no hard surface": an unrecognised one is not one of these (the class decides)
UNPAVED = {"unpaved", "ground", "dirt", "earth", "mud", "grass", "grass_paver", "sand", "soil",
           # the rock family: a rough, unpaved surface, never a marked asphalt street (gridmap v2's Rock is a
           # TerrainMaterial — a heightfield shader, not a surface a decal can carry: 2026-10-22)
           "rock", "rocky", "bedrock",
           # more of OSM's recognised unpaved values, which an unrecognised value must not outrank
           "clay", "shells", "woodchips"}
# kinds with a hard, built surface: carriageway extras (parking, strips, sidewalks) apply
BUILT = {"paved", "cobble"}
# surface kind -> DecalRoad look (stock materials, loaded by the mod from the official levels)
LOOK = {
    "paved": {"m": "road_asphalt_2lane", "tl": 11.0, "p": 20},
    # Italy's cobblestone (a mesh material with groundType COBBLESTONE): a DecalRoad stretches its
    # texture across the whole width, so cobbled roads are drawn as parallel strips of about
    # "strip" m with a square texture repeat, which keeps the stones their size
    "cobble": {"m": "italy_cobblestone", "tl": 2.5, "p": 20, "strip": 2.5},
    "gravel": {"m": "m_dirt_road", "tl": 88.0, "p": 21},
    "dirt": {"m": "m_dirt_road", "tl": 88.0, "p": 21},
}
# a `surface=concrete` street is still a paved one (markings, widths, the tyres' asphalt feel) but is drawn with
# gridmap v2's plain concrete instead of asphalt (the user, 2026-10-22: "for concrete road surfaces")
CONCRETE = {"m": "m_gm_concrete_plain", "tl": 11.0, "p": 20}
# Dirt and gravel strips (from PR #455 by AnthonyGraceffa): with the carriageways in the ground (ROADS_IN_GROUND) a dirt
# or gravel road still gets a mesh of BeamNG's continuous rutted road strip over the ground photo's tint and its
# terrain layer (surface.PHOTO_ROAD_RGBA, paint_roads), fading into the ground at its sides and open ends (roadmesh
# EDGE_FADE_M, END_FADE_M). The strips of /assets/materials/decalroad/dirt, which Johnson Valley paints its dirt roads
# with, as our copies (dirtroad.materials.json: the stock opacity maps are patchy, ours is dirt_fade_o on the second
# uv; opacityFactor 0.85 lets the photo through). A variation's albedo is 16 times as long as wide (256 x 4096): its
# texture length is "aspect" times the road's width, so a repeat stays square; the gravel strip (1024 x 2048) twice
# the width. "vary": one road keeps one variation its whole length (look_of). Gravel light grey-beige, dirt brown.
# BNE_DIRT_STRIPS=off: no strip (the tint and the terrain layer alone), the old m_dirt_road look where one is drawn.
DIRT_STRIPS = os.environ.get("BNE_DIRT_STRIPS", "on") not in ("off", "0")
DIRT_VARIATIONS = ("bne_dirt_variation_01", "bne_dirt_variation_02", "bne_dirt_variation_03", "bne_dirt_variation_04")
DIRT_MATERIALS = DIRT_VARIATIONS + ("bne_dirt_gravel",)    # (prewarm.py)
DIRT_LOOK = {
    "gravel": {"m": "bne_dirt_gravel", "tl": 8.0, "p": 21, "aspect": 2.0},
    "dirt": {"m": DIRT_VARIATIONS[0], "tl": 56.0, "p": 21, "aspect": 16.0, "vary": DIRT_VARIATIONS},
}
DIRT_SPLIT = 4000       # nodes per strip chunk (no DecalRoad node cap: the chunks are meshed, roadmesh.build)
STRIP_JOIN_M = 1.0      # m: a strip's end this near another strip road's line joins it (no end fade there)


def terrain_surface(spec):
    """'rock', 'grass' or None: a spec whose surface belongs to the ground layer (surface.py) and must not be drawn
    as a road decal. A decal is a smooth ribbon; these surfaces are not, and the terrain materials that describe them
    (gridmap v2's Rock / Grass) cannot be carried by one."""
    if spec.surf in ROCKISH:
        return "rock"
    if spec.surf in GRASSY:
        return "grass"
    return None


def surface_material_kind(spec):
    """The material the ground under a spec is painted with (surface.py): 'rock' / 'grass' for those surfaces, else
    the spec's kind (paved, cobble, gravel, dirt)."""
    return terrain_surface(spec) or spec.kind


def look_of(spec, fid=None):
    """A spec's road look: gridmap v2's concrete for a `surface=concrete` street, a dirt or gravel strip (DIRT_LOOK:
    texture length its aspect times the width, one variation per road id fid), else its kind's (LOOK)."""
    if spec.kind == "paved" and spec.surf == "concrete":
        return CONCRETE
    look = DIRT_LOOK.get(spec.kind) if DIRT_STRIPS else None
    if look is None:
        return LOOK[spec.kind]
    vary = look.get("vary")
    if vary:
        n = 0 if fid is None else int.from_bytes(hashlib.blake2s(str(fid).encode(), digest_size=2).digest(), "little")
        look = {**look, "m": vary[n % len(vary)]}
    return {**look, "tl": round(float(look["aspect"]) * float(spec.width), 2)}
Spec = namedtuple("Spec", "width kind urban cls oneway walk dir kmh gap median lanes surf link sides parking mountain france state "
                  "street", defaults=(False, 2.5, 0, None, None, None, None, None, False, None, True, False, False, None,
                                      None))   # median: m to the other carriageway's centre line
# (state: the US state / region whose marking profile the road takes, roadmarkings.profile; PR #843)
# (parking: whether a town street's carriageway holds parking lanes: _swedish_specs; mountain: a mountain pass road,
# _mountain_roads; france: PR #505's French road scenery, BNE_FR_ROADS)
# (street: PR #505's European street-edge profile, europewalks.Street, with BNE_EU_ROAD_DETAILS on only; None
# elsewhere, and then left out of the spec's JSON: _spec_json)
# (sides: the sidewalk sides OpenStreetMap's sidewalk tag gives (_osm_sidewalks; walk_sides' +1 left / -1 right of the
# geometry, () none), None where it has none: the class and land-cover rule, has_sidewalks; from mpsteppe's PR #292)
# (lanes: resolved count, both directions on a two-way road, including highway/ramp defaults; None unknown elsewhere.
# osmtags.py / roadlanes.py retain the mapped evidence separately; surf: the surface
# rule value's base token, e.g. "concrete": the look's concrete, roads.py look_of; link: a ramp / slip road, Overture's
# subclass "link", its class the road's it leads to)
# road_specs' result per feature (walk: the sidewalk width, measured from the buildings where known: roadwidth.py;
# dir: a one-way road's direction along its geometry, +1 / -1, 0 two-way; kmh: its speed limit, None unknown;
# gap: m of road per junction along it (its connectors), None unknown)
# (width = carriageway). One-way driving widths (Overture's divided roads are two one-way segments, each
# drawn before as a full two-way street: 2026-10-11 orthophoto of Broadway, 14-15 m drawn for 8-9 m)
ONEWAY_STYLE = {"primary": 6.5, "secondary": 6.5, "tertiary": 4.0, "residential": 3.5, "living_street": 3.5,
                "unclassified": 3.5, "service": 3.5, "unknown": 3.5}

# Sidewalks and markings (user 2026-10-11, after the first street-view comparison of Fells Point:
# real streets have concrete sidewalks behind a curb and a double yellow centre line). Stock West
# Coast USA materials. renderPriority: lower draws on top (WCUSA: lines 2-6, the asphalt strip 20).
SIDEWALK = {"m": "sidewalk_concrete", "tl": 6.0, "p": 16, "w": 2.5}      # beyond the carriageway, city streets
# Storm drain inlets: a metal grate in the gutter (Driver Training's m_metal_grid_drain), DRAIN_IN m
# before the real end of each sidewalk run (one per corner, where real inlets sit) and every
# DRAIN_EVERY m along long runs (each is a DecalRoad: kept to ~40 per city tile)
DRAIN = {"m": "m_metal_grid_drain", "tl": 2.0, "p": 12, "w": 0.45, "len": 1.0}
DRAIN_IN, DRAIN_EVERY = 2.5, 90.0
GUTTER = {"m": "gutter1", "tl": 8.0, "p": 14, "w": 0.5}                  # at the curb line
LOW_GUTTER = {"m": "bne_eu_walk_concrete", "tl": 2.0, "p": 14, "w": .24, "layer": "gutter"}
CENTRE = {"tl": 12.0, "p": 6, "w": 0.12, "gap": 0.12}                    # a double line: two lines this far from the centre
EDGE_LINE = {"m": "line_white", "tl": 6.4, "p": 2, "w": 0.15, "inset": 0.3}
# The asphalt's edge where no curb ends it: East Coast USA's decal (a ragged opaque edge of gravel and dirt fading
# into the ground; its texture's u = 1 side lies on the asphalt, the opaque edge EDGE_DECAL_AT across it). The
# ground photo is ~2 m a pixel and the terrain's materials change on its 2 m grid: the edge was blurred and stepped
# (the user, 2026-10-28: "the edge of the road is blurry and slightly jagged").
EDGE_DECAL = {"m": "ECA_road_edge_dirt", "tl": 6.4, "p": 1, "w": 1.6, "layer": "edge"}
EDGE_DECAL_AT = 0.95
# The road revamp v2 (BNE_SURFACE_V2, roadmesh.SURFACE_V2): the stock maps' edge blends, 2 m wide over the asphalt's
# edge and centred (EDGE_DECAL_AT - 0.5) x 2 = 0.9 m outside it (vanilla 0.8-1.0 m), texture length 8 m; beside a rural
# highway's asphalt (GRAVEL_EDGE_ROADS: their gravel shoulders) a gravel one (bne_edge_gravel, Utah's stock texture)
SURFACE_V2 = os.environ.get("BNE_SURFACE_V2", "off").strip().lower() in ("on", "1", "yes", "true")
if SURFACE_V2:
    EDGE_DECAL = {**EDGE_DECAL, "tl": 8.0, "w": 2.0}
GRAVEL_EDGE_DECAL = {**EDGE_DECAL, "m": "bne_edge_gravel"} if SURFACE_V2 else None     # (prewarm: v2's only)
GRAVEL_EDGE_ROADS = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link"}
# ... and where grass grows to the asphalt (roadwear.verges: a curbless rural road through grass, crops or woods),
# the stock grassy edge (art/shapes/common/decalroads: global; East Coast USA's look, its u = 1 side on the asphalt too)
GRASS_EDGE_DECAL = {**EDGE_DECAL, "m": "m_road_edge_dirt_grass"}
LADDER_LINE_W = 0.30            # a ladder crosswalk's side lines (MUTCD 3C.04: 6-24 in)
EDGE_DECAL_GAP_M = 1.5          # ... none where another carriageway's edge is this near past the decal (gores, medians)
MEASURE_SKIP = {"service"}      # classes not measured between buildings (lots, alleys: far walls)
MEASURE_MAX = 3.0               # a measured carriageway at most this times the class default
SIDEWALK_CLASSES = {"residential", "tertiary", "secondary", "primary", "unclassified", "living_street"}
# busway (osmtags.busway_features): edge lines in every country (paints_edge_line), a centre line only when
# two-way, dashes only from a mapped count (lane_layout). A painted bus lane on a normal road is markings.lane_plan.
CENTRE_CLASSES = {"primary", "secondary", "tertiary", "trunk", "busway"}
EDGE_LINE_CLASSES = {"primary", "secondary", "tertiary", "trunk", "motorway", "busway"}
LANE_CLASSES = {"primary", "secondary", "tertiary", "trunk", "motorway", "busway"}


def paints_edge_line(cls, style):
    """Whether a carriageway of this class gets edge lines in this country style. A busway does in every country:
    a style that lists its own classes (the US) would otherwise leave it out of the corners as well as the straights."""
    return cls == "busway" or cls in (style.edge_classes or EDGE_LINE_CLASSES)


# urban arterials not lined by buildings (roadwidth.py measures those): 4 lanes (Moab's Main Street, US-191,
# 4 lanes + a turn lane in the photos, was drawn 9 m)
# Ramps and slip roads (Overture subclass "link", any class): one lane and its shoulders, whatever the class
# (Columbia's US-29 ramps were drawn 13 m wide, a whole motorway, 2026-10-14 photos): m paved by lanes a way.
LINK_SHOULDER_M = 1.75
LINK_M = {1: 8.3, 2: 13.1}
LINK_LANE_M = 4.8       # a one-lane ramp's lane between its shoulders
URBAN_ARTERIAL = {"trunk": 13.2}     # primaries in towns are often 2 lanes (Lancaster County's PA-340)
LANE_M = 3.3            # m per lane when counting the lanes a carriageway holds
# carriageways painted into the drawn ground instead of meshes (surface.photo_roads; the user, 2026-10-22: "I dont love
# that we are applying a floating road texture over the normal terrain"; it also ended the white diamonds on the
# Stelvio's hairpins, GitHub #135). BNGE_ROADS_IN_GROUND=0: the carriageway meshes as before
ROADS_IN_GROUND = os.environ.get("BNGE_ROADS_IN_GROUND", "1") != "0"
# m per driving lane by class when OpenStreetMap gives the lane count (osmtags.py; typical design widths)
LANE_W = {"motorway": 4.0, "trunk": 3.8, "primary": 3.3, "secondary": 3.3, "tertiary": 3.1}
LANE_W_DEFAULT = 3.0
OSM_LANES = (1, 12)     # validated lane counts (also used by regional surface classification)
OSM_WIDTH_M = (2.0, 40.0)


def _osm(feats, name, i, lo=None, hi=None):
    """OpenStreetMap's value `name` of feature i (osmtags.join's attrs column osm_<name>), or None (absent, not a number,
    outside lo..hi)."""
    col = feats.attrs.get("osm_" + name)
    if col is None:
        return None
    try:
        v = float(col[i])
    except (TypeError, ValueError):
        return None
    if not np.isfinite(v) or (lo is not None and v < lo) or (hi is not None and v > hi):
        return None
    return v
LANE_LINE = {"m": "line_dashed_long", "tl": 12.0, "p": 6, "w": 0.12}     # West Coast USA's 3 m dash, 9 m gap
CUT_MARGIN = 0.5                # m: a sidewalk / line stops this far outside a crossing road's carriageway
MIN_PIECE_M = 3.0               # shorter sidewalk / line pieces are dropped
DASH_MIN_M = 0.3                # ... but a broken line's dash is kept down to this
WALK_STEP_M = 1.0               # m the ground under a sidewalk may lie off the road's level: further, a cutting's wall or
                                # a drop is there and the sidewalk stops (it was draped up a wall, Munich's McGraw-Graben)
NEAR_M = 40.0                   # roads this far outside the tile still cut its sidewalks / lines
# Carriageway = driving width + parking lanes on city streets or paved edge strips on rural roads
# (docs/research/2026-10-11-official-road-study.md §2: rural paved surface = AI width + 2-2.5 m;
# West Coast USA's plain streets 12.5 m for 8 m of driving: ~2.3 m of parking each side). A width
# rule, where Overture has one, is the carriageway already.
PARKING_M = 2.3
# Rural motorways: two lanes a direction (most rural Interstates and European motorways; every US Interstate was drawn
# with three, GitHub #43) between paved shoulders, the edge line along each. Untagged urban highways also get two.
# Overture has no lane counts.
MOTORWAY_RURAL_M = 7.4
SHOULDER_M = 3.0
SHOULDER_WIDE_M = 3.0     # m: a motorway carriageway of SHOULDER_WIDE_LANES lanes or more (US interstates: 10 ft both
SHOULDER_WIDE_LANES = 3   # sides from three lanes; I-95 by the Middle Branch, the aerial vs ours, the user 2026-10-31)
PARKING_CLASSES = {"residential", "tertiary", "secondary", "unclassified", "living_street"}
EDGE_STRIP_M = 1.0
# ... by class where measured narrower: rural minor roads' paved width on the official aerials (PEMA 6-inch, Lancaster
# County PA, 20 tertiary 6.4 m and 20 secondary 6.7 m against 8.5 and 9.5 drawn; NAIP, El Paso County CO, tertiary 7.2;
# 2026-10-28, the user: "compare against high res satellite photos"): no strips on tertiary and unclassified roads,
# narrow ones on secondaries
EDGE_STRIP_CLASS_M = {"tertiary": 0.0, "unclassified": 0.0, "secondary": 0.25}
URBAN_CLASS = 50                # ESA WorldCover "built-up"
URBAN_SAMPLE_M = 20.0          # uniform arc-length samples; OSM vertex density must not decide road treatment
URBAN_SHARE = 0.5               # a road is urban when this share of its distance samples is built-up ...
URBAN_BESIDE_M = 30.0           # ... and at least URBAN_BESIDE_SHARE of them have built-up land this far to one side:
URBAN_BESIDE_SHARE = float(os.environ.get("BNE_URBAN_BESIDE_SHARE", "0.35"))
                                # sustained development beside at least 35% of length samples, rather than a few
                                # school/pavement endpoints; the land cover counts wide pavement as built-up, and the Eyre Highway
                                # through Eucla (centre 94 %, beside it 3 %) got a town's footpaths, bins and hydrants
                                # across the Nullarbor (GitHub #267). Baltimore and Chicago keep every urban road.
URBAN_HIGHWAY_BESIDE_M = 90.0   # m: the same for a motorway or trunk road, beyond its own pavement's built-up fringe in
                                # WorldCover (rural I-25 at the Colorado / Wyoming line was lit as a town: wyo-backroads'
                                # PR #1117)
URBAN_BOTH_SHARE = 0.1          # a motorway or trunk needs built-up land on both
                                # sides of this share of its samples: a roadhouse beside the Eyre Highway (Eucla: one
                                # side 33 %, the other 0 %) is no town




def _rule_value(table, i):
    """The value of the rule of feature i covering the largest share of it, or None."""
    if table is None or len(table.feature) == 0:
        return None
    j = table.major(i)
    return None if j < 0 else table.value[j]


HOME_RANGES_ON = os.environ.get("BNE_HOME_RANGES", "on") != "off"


def _home_cell(feats, i):
    """str of feature i's home cell (the cell of its first point), kept per layer (level_ranges asks for it at every
    call: 95k cell_of in two Midtown cells' planning, 2026-11-02)."""
    every = feats.__dict__.get("_home_cells_all")
    if every is not None:
        return every[i]
    memo = feats.__dict__.get("_home_cells")
    if memo is None:
        memo = feats.__dict__.setdefault("_home_cells", {})
    got = memo.get(i)
    if got is None:
        import mapcells
        a = feats.coord_off[feats.ring_off[feats.part_off[i]]]
        got = memo[i] = str(mapcells.cell_of(float(feats.lonlat[a, 1]), float(feats.lonlat[a, 0])))
    return got


def _home_cells(feats):
    """[_home_cell(feats, i) for every feature], made at once (mapcells.cells_of: the same cells) and kept per layer
    (lane_flow asked every feature's one by one: 175k calls, 1.3 CPU-s of a Midtown road tile, 2026-11-08)."""
    every = feats.__dict__.get("_home_cells_all")
    if every is not None:
        return every
    n = len(feats)
    try:
        import mapcells
        a = np.asarray(feats.coord_off)[np.asarray(feats.ring_off)[np.asarray(feats.part_off)[:n]]]
        ll = np.asarray(feats.lonlat, np.float64)[a] if n else np.zeros((0, 2))
        every = [str(k) for k in mapcells.cells_of(ll[:, 1], ll[:, 0])]
    except (IndexError, ValueError):
        every = [_home_cell(feats, i) for i in range(n)]    # (one by one: the error, if any, of the feature asked)
    feats.__dict__["_home_cells_all"] = every
    return every


def home_copy(feats, i):
    """(feats', j) of feature i's copy in its home cell (the cell of its first point, among the eight round feats'
    cell: mapdata's _bnge_neighbours), None where that is this cell or not at hand. A road's copies in the cells it
    crosses each see other roads round them: what depends on those (its lanes, its bridge ranges) is taken from one."""
    me = feats.__dict__.get("_bnge_cell")
    hook = feats.__dict__.get("_bnge_neighbours")
    if me is None or hook is None:
        return None
    home = _home_cells(feats)[i]        # (every feature's at once: _home_cell one by one was 0.5 CPU-s of a cold tile)
    if home == me[0]:
        return None
    try:
        near = {f.__dict__["_bnge_cell"][0]: f for f in _near_layers(hook, {home})
                if f is not None and f.__dict__.get("_bnge_cell")}
    except Exception as e:              # (this cell's own)
        log.debug("home copy: neighbours: %s: %s", type(e).__name__, e)
        return None
    other = near.get(home)
    if other is None:
        return None
    pos = other.__dict__.get("_id_pos")
    if pos is None:
        pos = other.__dict__["_id_pos"] = {fid: j for j, fid in enumerate(other.ids.tolist())}
    j = pos.get(feats.ids[i])
    return None if j is None else (other, j)


HOME_MAP_ON = os.environ.get("BNE_HOME_RANGES_MAP", "on") != "off"
HOME_MAP_TOL_M = 1.0        # m: a copy's end this near its home copy's line lies on it (the copies are one segment's)


def _single_ring(feats, i):
    """Feature i's one lon/lat ring (k, 2), or None for a feature of several parts or rings."""
    parts = feats.parts(i)
    if len(parts) != 1 or len(parts[0]) != 1:
        return None
    r = np.asarray(parts[0][0], np.float64)
    return r[:, :2] if r.ndim == 2 and len(r) >= 2 else None


def _ring_metric(ring):
    """(c, x (k,), y (k,), dx, dy, arc (k,)) of a lon/lat ring in sub_polyline's metric (m: lon scaled by c, the cos of
    its mean lat)."""
    c = dmath.cos(math.radians(float(np.mean(ring[:, 1]))))
    x, y = ring[:, 0] * (c * 111320.0), ring[:, 1] * 111320.0
    dx, dy = np.diff(x), np.diff(y)
    return c, x, y, dx, dy, np.r_[0.0, np.cumsum(dnp.hypot(dx, dy))]


def _metric_point(ring, m, f):
    """The lon/lat point at fraction f of ring's length (m: its _ring_metric)."""
    s = m[5]
    return np.array([dnp.interp(f * s[-1], s, ring[:, 0]), dnp.interp(f * s[-1], s, ring[:, 1])])


def _metric_project(m, pt):
    """(m off, fraction along) of the point of the ring (m: its _ring_metric) nearest lon/lat pt."""
    c, x, y, dx, dy, s = m
    px, py = float(pt[0]) * c * 111320.0, float(pt[1]) * 111320.0
    L2 = np.maximum(dx * dx + dy * dy, 1e-12)
    t = np.clip(((px - x[:-1]) * dx + (py - y[:-1]) * dy) / L2, 0.0, 1.0)
    ex, ey = x[:-1] + t * dx - px, y[:-1] + t * dy - py
    d2 = ex * ex + ey * ey
    k = int(np.argmin(d2))
    return math.sqrt(float(d2[k])), float((s[k] + t[k] * (s[k + 1] - s[k])) / max(s[-1], 1e-9))


def _ring_point(ring, f):
    """The lon/lat point at fraction f of ring's length (sub_polyline's metric)."""
    return _metric_point(ring, _ring_metric(ring), f)


def _ring_project(ring, pt):
    """(m off, fraction along) of the point of ring nearest lon/lat pt, in ring's own metric."""
    return _metric_project(_ring_metric(ring), pt)


def map_ranges(home, mine, rngs, tol=HOME_MAP_TOL_M):
    """Level ranges rngs ((a, b, kind) fractions of lon/lat ring home's length) as fractions of ring mine's, a copy of
    the same segment cut to another extent (mapdata stitches a long line's copy per cell from the map's tiles: one
    copy ran on 13.8 km, its home cell's 10.9 km): each end of a range is the same point on the ground in both. Ranges
    past mine's extent are cut at its ends or dropped. rngs itself where the rings are the same, or where the two do
    not lie along each other (reversed, another route, a range's end off mine). Pure."""
    if not rngs or home is None or mine is None:
        return rngs
    if home.shape == mine.shape and np.array_equal(home, mine):
        return rngs
    mh, mm = _ring_metric(home), _ring_metric(mine)
    d0, h0 = _metric_project(mh, mine[0])       # (mine's ends on home: where mine starts and stops along it)
    d1, h1 = _metric_project(mh, mine[-1])
    on0, on1 = d0 <= tol, d1 <= tol
    if not on0 and _metric_project(mm, home[0])[0] > tol:
        return rngs                             # (neither starts on the other: no common line)
    if not on1 and _metric_project(mm, home[-1])[0] > tol:
        return rngs
    h0 = h0 if on0 else 0.0
    h1 = h1 if on1 else 1.0
    if h1 <= h0:
        return rngs
    out = []
    for a, b, kind in rngs:
        if b <= h0 or a >= h1:
            continue                            # (off this copy)
        if on0 and a <= h0:
            a2 = 0.0
        else:
            da, a2 = _metric_project(mm, _metric_point(home, mh, a))
            if da > tol:
                return rngs
        if on1 and b >= h1:
            b2 = 1.0
        else:
            db, b2 = _metric_project(mm, _metric_point(home, mh, b))
            if db > tol:
                return rngs
        if b2 > a2:
            out.append((a2, b2, kind))
    return out


def home_ranges(feats, i, other, j, rngs):
    """rngs (feature j of layer other: feature i's home copy, home_copy) as fractions of feature i's own copy
    (map_ranges), kept per layer. The home copy's fractions taken as they were laid a copy of other extent's bridges
    out of place: the Main-Weser-Bahn's bridge over Friedrich-Ebert-Strasse in Treysa (50.9183 N 9.1963 E) 100 m up
    the line in the cell whose copy ran 2.9 km further, its ballast across the road under the deck, a wall cars ran
    into (2026-11-16). BNE_HOME_RANGES_MAP=off: as they were."""
    if not HOME_MAP_ON or not rngs:
        return rngs
    memo = feats.__dict__.setdefault("_home_mapped", {})
    got = memo.get(i)
    if got is not None and got[0] is rngs and got[1] == (id(other), j):
        return got[2]
    out = map_ranges(_single_ring(other, j), _single_ring(feats, i), rngs)
    memo[i] = (rngs, (id(other), j), out)
    return out


def level_ranges(feats, i, _home=True):
    """The off-ground ranges of feature i as sorted (start, end, "bridge" | "tunnel") fractions of its
    length, from its flags (is_bridge / is_tunnel) and level (> 0 bridge, < 0 tunnel) rules. Overture
    puts most bridges on a range of a longer segment (2026-10-11: a street with a few metres of bridge
    was taken whole as a bridge and dropped). Pure. A cell's are made all at once and shared (cell_facts).
    Its home cell's copy's (home_copy): lengthened over the roads crossing under it and joined over the lidar's
    elevated stretches, the copy in each cell saw other roads (a ramp by I-395 in Baltimore: one deck from 9.5 % in
    one cell, two with a ground gap at 14-16 % in the next, both drawn, one 8 m under the other)."""
    if MAPPED_RANGES():
        return tag_level_ranges(feats, i)
    if _home and HOME_RANGES_ON:
        h = home_copy(feats, i)
        if h is not None:
            return list(home_ranges(feats, i, h[0], h[1], level_ranges(h[0], h[1], _home=False)))
    memo = feats.__dict__.setdefault("_level_ranges", {})
    got = memo.get(i)
    if got is None:
        _cell_ranges(feats)
        got = memo.get(i)
        if got is None:
            if RANGE_OWNERS:
                got = _level_many_owned(feats, [i])[i]
            else:
                _level_many(feats, [i])
                got = memo[i]
    if feats.__dict__.get("_lidar_rule"):
        import revisit                      # (the rule for want of the lidar: nothing built on it is kept)
        revisit.fault(lidar=True)
    return list(got)


def MAPPED_RANGES():
    """BNE_ROADSYS=surface (the road system's M5, the user 2026-11-25: "the map's tag strictly"): every off-ground range
    is the map's own (tag_level_ranges): no range lengthened over the roads under it, joined over lidar stretches or
    inferred from a grade separation, for the deck builder, its bents and caps, the ground roads and the grading alike,
    so a bridge stops at its mapped end and the road goes on onto its graded approach. The facts made from them are
    keyed apart (_facts_key) and the plans too (plancache.plans_format)."""
    return roadsys.SURFACE


def _level_lists(feats, idx):
    """{i: level_ranges(feats, i)} of features idx (the memos' lists themselves: callers must not change them): the
    home copies' (home_copy) and this layer's each made at once, the neighbours asked once."""
    if MAPPED_RANGES():
        return {i: tag_level_ranges(feats, i) for i in idx}
    out, own, by = {}, [], {}
    me = feats.__dict__.get("_bnge_cell")
    hook = feats.__dict__.get("_bnge_neighbours")
    if HOME_RANGES_ON and me is not None and hook is not None and len(idx):
        homes = _home_cells(feats)
        near = {}
        away = {homes[i] for i in idx if homes[i] != me[0]}
        if away:
            try:
                near = {f.__dict__["_bnge_cell"][0]: f for f in _near_layers(hook, away)
                        if f is not None and f.__dict__.get("_bnge_cell")}
            except Exception as e:          # (this cell's own)
                log.debug("home copy: neighbours: %s: %s", type(e).__name__, e)
        for i in idx:
            other = near.get(homes[i]) if homes[i] != me[0] else None
            j = None
            if other is not None:
                pos = other.__dict__.get("_id_pos")
                if pos is None:
                    pos = other.__dict__["_id_pos"] = {fid: k for k, fid in enumerate(other.ids.tolist())}
                j = pos.get(feats.ids[i])
            if j is None:
                own.append(i)
            else:
                by.setdefault(id(other), (other, []))[1].append((i, j))
    else:
        own = list(idx)
    for other, pairs in by.values():
        got = _level_memo(other, [j for _, j in pairs])
        for i, j in pairs:
            out[i] = home_ranges(feats, i, other, j, got[j])
    out.update(_level_memo(feats, own))
    return out


def _level_memo(feats, idx):
    """{i: level_ranges(feats, i, _home=False)} of features idx (the memo's lists), the missing ones made at once."""
    if not idx:
        return {}
    memo = feats.__dict__.setdefault("_level_ranges", {})
    made = {}
    if any(i not in memo for i in idx):
        _cell_ranges(feats)
        miss = [i for i in idx if i not in memo]
        if miss:
            if RANGE_OWNERS:
                made = _level_many_owned(feats, miss)
            else:
                _level_many(feats, miss)
    if feats.__dict__.get("_lidar_rule"):
        import revisit                      # (the rule for want of the lidar: nothing built on it is kept)
        revisit.fault(lidar=True)
    if RANGE_OWNERS:
        return {i: made[i] if i in made else memo[i] for i in idx}
    return {i: memo[i] for i in idx}


def _level_many(feats, idx):
    """level_ranges of features idx into feats' memo where not there yet: their rule ranges with the lidar's elevated
    stretches (_lidar_answers) made bridge and gap-filled again (one ending 12 m short of the map's deck left a ground
    piece between them mid-ramp, by I-395 in Baltimore); earthfast.LevelLayer.rules, all at once."""
    memo = feats.__dict__.setdefault("_level_ranges", {})
    idx = [i for i in idx if i not in memo]
    if not idx:
        return
    rule = _rule_many(feats, idx)
    answers = _lidar_answers(feats) if LIDAR_GAPS_ON else {}
    lid = [answers.get(str(feats.ids[i])) or () for i in idx] if answers else None
    for i, r in zip(idx, _level_steps(feats, idx, rule, _STEP_LIDAR | _STEP_GAPS, lid)):
        memo.setdefault(i, r)


# FAST_GAP's range bookkeeping (BNE_FAST_GAP=on; off, the code above as it always was): a layer's ranges are kept in its
# memo only by the thread making them (_cell_ranges' owner, recorded when it claims the layer), and a layer made short
# says so on itself (_ranges_short_until) before it is said done, so grading._raw_lines reads only clean, published rows
RANGE_OWNERS = os.environ.get("BNE_FAST_GAP", "off") == "on"


def _level_many_owned(feats, idx):
    """_level_many with RANGE_OWNERS: {i: its ranges} of every one of idx. A row goes into the memo only from the thread
    building the layer's ranges (busy, its owner); every other reader's row is its own alone (made short of something,
    its fault is that reader's: the build would have kept it and said the layer done). A row published meanwhile is
    the one handed back. The memo's look, the owner's test and the insertion are one step under the facts lock."""
    st = feats.__dict__
    memo = st.setdefault("_level_ranges", {})
    with _FACTS_LOCK:
        out = {i: memo[i] for i in idx if i in memo}
    todo = [i for i in idx if i not in out]
    if not todo:
        return out
    rule = _rule_many(feats, todo)
    answers = _lidar_answers(feats) if LIDAR_GAPS_ON else {}
    lid = [answers.get(str(feats.ids[i])) or () for i in todo] if answers else None
    rows = _level_steps(feats, todo, rule, _STEP_LIDAR | _STEP_GAPS, lid)
    with _FACTS_LOCK:
        memo = st.setdefault("_level_ranges", {})
        mine = st.get("_ranges_state") == "busy" and st.get("_ranges_owner") == threading.get_ident()
        for i, r in zip(todo, rows):
            if i in memo:
                out[i] = memo[i]        # (published meanwhile)
            elif mine:
                memo[i] = out[i] = r
            else:
                out[i] = r
    return out


def rule_level_ranges(feats, i):
    """level_ranges before the lidar's elevated stretches (_lidar_gaps): the map's ranges lengthened (_skew_decks) and
    their short ground gaps between decks filled (_deck_gaps). roadz.py measures the lidar along these (its answer is
    what level_ranges adds). Remembered on feats."""
    return list(_rule_many(feats, [i])[0])


def _rule_many(feats, idx):
    """[rule_level_ranges] of features idx (the memo's lists: callers must not change them), the missing ones made at
    once (earthfast.LevelLayer.rules)."""
    memo = feats.__dict__.setdefault("_rule_level_ranges", {})
    miss = [i for i in idx if i not in memo]
    if miss:
        raw = _raw_memo(feats)
        for i, r in zip(miss, _level_steps(feats, miss, [raw[i] for i in miss], _STEP_SKEW | _STEP_GAPS)):
            memo.setdefault(i, r)
    return [memo[i] for i in idx]


def raw_level_ranges(feats, i):
    """level_ranges as the map has them, before _skew_decks (road_specs reads these: _skew_decks needs the specs)."""
    memo = feats.__dict__.setdefault("_raw_level_ranges", {})
    got = memo.get(i)
    if got is None:
        _cell_ranges(feats, load_only=True)
        got = memo.get(i)
        if got is None:
            got = memo[i] = _level_ranges(feats, i)
    return list(got)


def _raw_memo(feats):
    """{i: raw_level_ranges} of every feature (the memo itself: callers must not change it), the missing ones made at
    once (_level_ranges_many). The rules after them (earthfast.LevelLayer.rules) read every feature's."""
    memo = feats.__dict__.setdefault("_raw_level_ranges", {})
    n = len(feats)
    if len(memo) < n:
        _cell_ranges(feats, load_only=True)
        miss = [i for i in range(n) if i not in memo]
        if miss:
            for i, r in zip(miss, _level_ranges_many(feats, miss)):
                memo.setdefault(i, r)
    return memo


def _raw_all(feats):
    """[raw_level_ranges] of every feature (the memo's lists: callers must not change them)."""
    memo = _raw_memo(feats)
    return [memo[i] for i in range(len(feats))]


# Per-cell facts shared by the server's processes and kept for the next run (the revisit cache: one file per cell and
# kind, keyed by the cell, its map data versions and the code): a cell's road specs and level ranges, which every
# process that draws or grades its roads made for itself (~0.2 s a city cell each; the terrain blocks', the road
# tiles' and the AI graph's processes, 2026-10-25). Kept only when complete (no fault of this thread's: thread_faults).
_FACTS_LOCK = threading.Lock()
# A cell's facts made in this process, by its id (_bnge_cell: the cell, the layer, the map data's versions), beyond the
# layer object they were made for: the map data's memory cache drops and reloads a city's big layers all the time,
# and each reload made them again. On a first visit down Manhattan 89 cells' facts were made 787 times, 685 of 1081
# CPU-s again (BNGE_FACTS_LOG, 2026-11-02): kept on disk only when complete, and almost nothing was, any fault of any
# thread counting against them (revisit.thread_faults now).
_FACTS_MEM = collections.OrderedDict()


def clear_facts_memory():
    """Drop the cell facts kept in memory (budget.maybe_shed)."""
    with _FACTS_LOCK:
        _FACTS_MEM.clear()
FACTS_MEM_KEPT = 640         # entries (~8 a cell: ranges, specs, bridges ...; a city cell ~0.6 MB in all; budget: fewer when small)
FACTS_SHORT_S = 10.0        # s a cell's facts made short of something (a fault) are used before they are made again
FACTS_LOG = bool(os.environ.get("BNGE_FACTS_LOG"))


def _facts_key(feats, kind, extra):
    cid = feats.__dict__.get("_bnge_cell")
    import revisit
    if cid is None or not revisit.ON or revisit.CACHE_DIR is None:
        return None
    # (by FACTS_FORMAT, not the code: kept across updates, the user, 2026-11-02; cid carries the map data's versions)
    # (MAPPED_RANGES: the facts of the mapped ranges, apart from everyone else's)
    if MAPPED_RANGES():
        kind = f"{kind}.mapped2"        # (2, t1j: the tunnels' specs by the mapped ranges, _bridge_specs)
    return revisit.format_key("cellfacts", FACTS_FORMAT, kind, cid, extra)


def _facts_load(feats, kind, extra):
    k = _facts_key(feats, kind, extra)
    if k is None:
        return None
    import revisit
    got = revisit.load(revisit.CACHE_DIR, "cellfacts", k)
    data = got[0].get("facts.json") if got is not None else None
    if data is None:
        data = _facts_baked(feats, kind, extra)
    if data is None:
        return None
    try:
        return json.loads(data)
    except ValueError:
        return None


# The facts' output format: their key in the revisit cache (kept across updates: _facts_key) and in baked packs
# (bakepack.py), in place of the code hash; the plans' key holds it too (plancache.plans_format). Bump it whenever a
# change makes other facts (level ranges, specs, lane flow, grade separations or their inputs' rules), or players keep
# the old ones; tests/test_bake_formats.py fails until it is bumped.
FACTS_FORMAT = 32     # 32: a segment Overture merged from several OSM ways takes the surface most of it has (merged_surface; Sulzburg's Herrenweg, GitHub #1506), 2026-11-24; 31: small machine-learned outlines (sheds, garages) kept where OSM maps a house within 20 m (osmml.py, 2026-11-19); 30: the street walls without the machine-learned building outlines OSM's buildings make stale (osmml.py: an ML outline where OSM maps a cell's buildings, or overlapping an OSM one, left out of the buildings layer; Fells Point's demolished rowhouses on vacant lots, the user 2026-11-18): the widths of town streets between buildings (_wall_capped, _laned_walled), 2026-11-18; 29: a mapped width (Overture's width rule, OpenStreetMap's width) wider than WIDTH_PLATFORM_X x the road's lanes and a shoulder each side is a right-of-way, not the carriageway: left out by every reader of a mapped width (width_rejected, its lanes the most any lane data gives the road, read from its home copy; MA Route 2's 100 ft on a two-lane trunk, GitHub #901), 2026-11-17; 28: a long feature's level ranges from its home copy laid on this copy's own extent (home_ranges: the copies of a segment are cut to other lengths per cell; the Main-Weser-Bahn's bridge in Treysa lay 100 m off in one; PR #1399), 2026-11-16; 27: a motorway link mapped with 3 or more lanes, with no width or turn:lanes, that its diverge gives 2 or more fewer lanes takes what it gives (_lane_overrides, tapers::ramp_lane_rule; rampoverrides' I-65 Exit 76 correction by way id deleted: the road revamp's R1, 2026-11-16); 26: a cycleway with sidewalk=both / left / right is a street closed to cars, a road with its sidewalks (STYLE "cycleway", the user's London report 2026-11-12), 2026-11-12; 25: a town street of a mapped lane count between buildings takes its sidewalks out to them and, a two-lane primary, its parking lanes (roads._laned_walled; Eastern Avenue at Fells Point, the user's reports 18 and 19), 2026-11-12; 23: deterministic maths (GitHub #1169: the same facts on Windows, Linux and every glibc / CPU), 2026-11-12; 22: the roads layer's max_height_m rule (vehicle height limits) and the rail parts of a long segment where the map puts them (pmtiles anchors, railways MIN_PART_M: short rail bridges kept), Robitnik's PR #1193; 21: a motorway's or trunk road's built-up land read 90 m out (URBAN_HIGHWAY_BESIDE_M, PR #1117: its urban flag, widths); 20: a road's measured width and wall clearance from its own copy of the road in each cell, not whichever cell's copy the process measured first (roadwidth._memo_key), 2026-11-12; 19: a road joined at a bridge's end node is not a crossing under it on any system (earthfast levelrules END_EPS_M: the bridge's reach hung on the last bit of the C library's hypot, other level ranges on Ubuntu 22.04 / Windows than on a newer glibc at Vienna's S1 Rautenweg), 2026-11-12; 18: a town street's carriageway kept clear of the walls along it where the map gives no width (roads._wall_capped, roadwidth.clearance_row: Campulung, Setagaya, Trastevere; GitHub #1184, #543), 2026-11-12; 17: a junction standing over a tunnel the DEM shows open is an underpass: its arms' crossings by the node count (gradesep.JOINED_ENDS, Vienna's S1 under Rautenweg, GitHub #1083), 2026-11-12; 16: a merged highway's ways of other lane counts as lane sections of their own (lanesections.py, PR #880 by DerEifrige-f), the default widths of roads without a mapped width measured on aerials (WIDTH_TABLE: regions, town one-way streets, no parking on top of a mapped lane count), narrow winding rural roads (WINDING_*), 2026-11-12; 15: the road centrelines rounded and curvature continuous by default (roadsmooth.py), 2026-11-12; 14: the regional gravel rule needs REGIONAL_MIN_ROADS mapped roads, not one road's segments (GitHub #834), and a residential / unclassified street with built-up land beside it stays paved (REGIONAL_BESIDE_SHARE, GitHub #824); flagstone / tiles paving cobble (PR #971); 13: a grade separation's bridge spans a skew crossing (the bridged road's half width over the tangent added: a track at 45 deg under the A4 at Glaireuse cut a trench through its carriageway past a square deck, GitHub #1020), its fractions and every bridge/tunnel reach's in sub_polyline's metric (gradesep._metric, _ring_kx: on a 15 km road the deck stood 8.7 m off its crossing); 12: a long road's copy far from its home takes the grade separations its neighbour cells found too (_home_far: the A4 at Glaireuse, GitHub #1020); 11: an underpass in a cutting the DEM shows (gradesep._underpasses: a longer road tunnel with the ground over it under TUNNEL_OPEN_COVER, SEP_M under the line over it either side: Highway 3 at Hameenlinna, GitHub #1009) bridged by the roads over it; 10: a short ground gap between a tunnel's portal and a bridge of the same road made bridge (_portal_decks: CA-1's northbound Tom Lantos bore, a 22 % drop onto its bridge); 9: underpasses: a tunnel's portal kept where its own approach road joins it (_tunnel_reach, the I-280 underpass at Millbrae), a road's home cell takes the grade separations every cell it crosses found for it (_gradesep_elsewhere: CA-1's bridge over Wilder Tunnel); 8: bridge parts retain mapped local level transitions (PR #873), a segment's tunnel ranges joined only over a gap inside one source way (PR #927, was: any gap under 30 m); 7: PR #843 (restored highway shoulders, regional merge marking profiles: Spec.state); 6: busways (PR #836) and walkway spans (PR #842) in the cells; 5: PR #505's Spec.france (French road scenery flag); 4: pass roads with a mapped or default two-lane count stay mountain roads (the Stelvio); 3: PR #471 lane counts (validated highway counts, two-lane highway default) and #686 (Swedish dual carriageways, 2.75 m lanes); 2: OSM's own surface first, "unpaved" on car roads gravel, regional gravel for untagged minor roads


def _facts_baked(feats, kind, extra):
    """A baked pack's facts of this layer's cell (bakepack.py), as JSON bytes, or None."""
    import revisit
    if MAPPED_RANGES():             # (the shared and baked facts are the lengthened ranges': none here)
        return None
    cid = feats.__dict__.get("_bnge_cell")
    if cid is None or revisit.CACHE_DIR is None:
        return None
    import bakepack
    try:
        versions = json.loads(cid[2])
    except (ValueError, IndexError, TypeError):
        return None
    got = bakepack.find(revisit.CACHE_DIR, bakepack.facts_key(kind, extra, cid[0]),
                        {"bake_format": bakepack.BAKE_FORMAT, "facts_format": FACTS_FORMAT, "versions": versions,
                         "switches": bakepack.switches()})
    if got is None:
        import decisions        # (the shared decision archives: built by the project's builder, signed, checked)
        if decisions.enabled():
            import roadz
            if roadz.hk_cell(decisions._cell_tuple(cid[0])):
                return None     # (Hong Kong's measured heights: never shared, roadz.hk_cell)
            got = decisions.facts(revisit.CACHE_DIR, cid, kind, extra)
            if got is not None:
                k = _facts_key(feats, kind, extra)      # (kept under this server's own key: read from disk next time)
                if k is not None:
                    revisit.store(revisit.CACHE_DIR, "cellfacts", k, {"facts.json": got})
    return got


def _facts_store(feats, kind, extra, data):
    k = _facts_key(feats, kind, extra)
    if k is None:
        return
    import revisit
    revisit.store(revisit.CACHE_DIR, "cellfacts", k, {"facts.json": json.dumps(data).encode("utf-8")})


FACTS_WAIT_S = 3.0          # s a process waits for another making a cell's facts this run before it makes them too
# (a 30 s wait on a cell's road specs made a Steam Deck's first road tile ~30 s later, 2026-10-26: holders busy)


def _run_facts_path(st):
    """This server run's file of a layer's level ranges (beside its road plans: plancache.RUN_ENV), shared by its
    processes, the lidar rule's too (a session's answer for the cell: roadz decides it once, on disk), or None."""
    import revisit
    cid = st.get("_bnge_cell")
    run = os.environ.get("BNGE_PLAN_RUN")
    if cid is None or not run or revisit.CACHE_DIR is None or not revisit.ON:
        return None
    import hashlib
    h = hashlib.sha1(repr((cid, bool(LIDAR_GAPS_ON), revisit.code_key())).encode()).hexdigest()[:20]
    return os.path.join(revisit.CACHE_DIR, "plans", run, "facts", h + ".json")


def _run_facts_load(path, n):
    try:
        with open(path, encoding="utf-8") as f:
            got = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(got, dict) or len(got.get("raw", ())) != n or len(got.get("lvl", ())) != n:
        return None
    return got


def _run_facts_store(path, data):
    import staging
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = staging.tmp_for(path)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        staging.replace(tmp, path)
    except OSError as e:
        log.debug("cell facts %s not kept for the run: %s", path, e)


def _ranges_mem_key(st):
    """_FACTS_MEM's key of a layer's level ranges: its cell id and the lidar's switch and provider (the same all along
    in a server; tests change them)."""
    cid = st.get("_bnge_cell")
    if cid is None:
        return None
    import roadz
    return (cid, "ranges", bool(LIDAR_GAPS_ON), id(getattr(roadz, "PROVIDER", None)))


def _cell_ranges(feats, load_only=False):
    """Every feature's raw and lengthened level ranges into feats' memos: from the shared facts, or (not load_only)
    made here and kept there."""
    st = feats.__dict__
    with _FACTS_LOCK:
        if st.get("_ranges_state") is not None:
            if load_only or st["_ranges_state"] != "loadable":
                return
        tried = st.get("_ranges_state")
        st["_ranges_state"] = "busy"
        if RANGE_OWNERS:
            st["_ranges_owner"] = threading.get_ident()     # (only its rows go into the memo while busy)
    if tried is None:
        mk = _ranges_mem_key(st)
        with _FACTS_LOCK:
            mem = _FACTS_MEM.get(mk) if mk is not None else None
            if mem is not None:
                _FACTS_MEM.move_to_end(mk)
        if mem is not None and mem.get("until") is not None and time.monotonic() > mem["until"]:
            mem = None                  # (made short of something: made again once FACTS_SHORT_S is past)
        if mem is not None and len(mem["raw"]) == len(feats):
            if mem.get("until") is not None:
                import revisit
                revisit.fault()         # (made short of something: what is built on it now is not kept either)
                if RANGE_OWNERS:        # (and said on the layer: grading._raw_lines keeps nothing built on them)
                    st["_ranges_short_until"] = mem["until"]
            raw, lvl = st.setdefault("_raw_level_ranges", {}), st.setdefault("_level_ranges", {})
            mraw, mlvl = mem["raw"], mem["lvl"]     # (shared: level_ranges and the rest hand out copies)
            for i in range(len(feats)):
                raw.setdefault(i, mraw[i])
                lvl.setdefault(i, mlvl[i])
            if mem["rule"]:
                st["_lidar_rule"] = True    # (built on the rule: level_ranges says so, nothing on it kept)
            st["_ranges_state"] = "done"
            return
        got = _facts_load(feats, "ranges", None)
        if got is not None and len(got.get("raw", ())) == len(feats) and len(got.get("lvl", ())) == len(feats):
            raw, lvl = st.setdefault("_raw_level_ranges", {}), st.setdefault("_level_ranges", {})
            for i in range(len(feats)):
                raw.setdefault(i, [tuple(r) for r in got["raw"][i]])
                lvl.setdefault(i, [tuple(r) for r in got["lvl"][i]])
            st["_ranges_state"] = "done"
            return
    if load_only:
        st["_ranges_state"] = "loadable"        # (the eager build waits for level_ranges: road_specs reads the raw)
        return
    import revisit
    run_path = _run_facts_path(st)
    mine = False
    if run_path is not None:            # (this run's: another process's, or theirs being made, waited for briefly)
        import xproc
        got, mine = xproc.once(run_path + ".lock", lambda: _run_facts_load(run_path, len(feats)), FACTS_WAIT_S)
        if got is not None:
            raw_m, lvl_m = st.setdefault("_raw_level_ranges", {}), st.setdefault("_level_ranges", {})
            for i in range(len(feats)):
                raw_m.setdefault(i, [tuple(r) for r in got["raw"][i]])
                lvl_m.setdefault(i, [tuple(r) for r in got["lvl"][i]])
            if got.get("rule"):
                st["_lidar_rule"] = True
            st["_ranges_state"] = "done"
            mk = _ranges_mem_key(st)
            if mk is not None:
                with _FACTS_LOCK:
                    _FACTS_MEM[mk] = {"raw": [raw_m[i] for i in range(len(feats))],
                                      "lvl": [lvl_m[i] for i in range(len(feats))], "rule": bool(got.get("rule")),
                                      "until": None}
            return
    f0 = revisit.thread_faults()
    t0 = time.perf_counter()
    try:
        fast.require(664, "range_snapshot / range_todo")
        raw = fast._ef.range_snapshot(_raw_all(feats), len(feats))
        near = _near_bridge_ends(feats)
        answers = _lidar_answers(feats) if LIDAR_GAPS_ON else {}
        lvl_memo = st.setdefault("_level_ranges", {})
        todo, ruled = fast._ef.range_todo(raw, near, feats.ids if answers else None, answers, lvl_memo)
        _level_many(feats, todo)
        if ruled and st.get("_lidar_rule"):
            revisit.fault(lidar=True)       # (as level_ranges: built on the rule for want of the lidar)
        lvl = fast._ef.range_snapshot(lvl_memo, len(feats))
    except BaseException:
        if mine:
            import xproc
            xproc.release(run_path + ".lock")
        raise
    if RANGE_OWNERS and revisit.thread_faults() != f0:     # (the layer's ranges made short: said on it before they
        st["_ranges_short_until"] = time.monotonic() + FACTS_SHORT_S    # are said done: a reader seeing done sees it)
    st["_ranges_state"] = "done"
    if FACTS_LOG:                       # (BNGE_FACTS_LOG: which process made which cell's facts, how long)
        log.info("cell facts %s made in %.2f s (pid %d)%s", st.get("_bnge_cell"), time.perf_counter() - t0, os.getpid(),
                 "" if revisit.thread_faults() == f0 else " short")
    clean = revisit.thread_faults() == f0
    mk = _ranges_mem_key(st)
    if mk is not None:                  # (the lidar rule's too: a cell's answer stays the same for the session)
        with _FACTS_LOCK:
            # (made short of something (a neighbour not downloaded yet: a first visit): kept FACTS_SHORT_S, not made
            # again for every reload meanwhile, one cell 14 times in a process down Manhattan, 2026-11-02)
            _FACTS_MEM[mk] = {"raw": raw, "lvl": lvl, "rule": bool(st.get("_lidar_rule")),
                              "until": None if clean else time.monotonic() + FACTS_SHORT_S}
            while len(_FACTS_MEM) > FACTS_MEM_KEPT:
                _FACTS_MEM.popitem(last=False)
    # (the stored form only where something keeps it: every feature's lists again, ~1 % of a cold build's samples
    # with nothing kept)
    keep_run = clean and run_path is not None
    keep_facts = clean and not st.get("_lidar_rule") and _facts_key(feats, "ranges", None) is not None
    data = None
    if keep_run or keep_facts:
        data = {"raw": [[[float(a), float(b), k] for a, b, k in r] for r in raw],
                "lvl": [[[float(a), float(b), k] for a, b, k in r] for r in lvl]}
    if keep_run:
        _run_facts_store(run_path, dict(data, rule=bool(st.get("_lidar_rule"))))
    if mine:
        import xproc
        xproc.release(run_path + ".lock")
    if keep_facts:
        _facts_store(feats, "ranges", None, data)


# A bridge over a road spans more than its carriageway: the road's shoulders and the abutments' slopes stand under it.
# The map's bridge range often ends close to the lower road's edge (an 18 m deck of the Baltimore-Washington Parkway
# over an 11 m local road, 2026-10-25: the ground climbed 10 m from the road's edge to the Parkway within 3 m, wedges
# into its lanes), or, crossing at an angle, short of its edge under the upper road's outer lanes. A bridge range is
# lengthened until it covers, across the upper road's whole width, the lower road's carriageway, SKEW_MARGIN_M and an
# abutment slope of SKEW_SLOPE_M either side: (lower half width + margin + slope) / sin + upper half width / tan of
# the angle between them, at most SKEW_MAX_M more per end (onto the road joined there: _skew_decks).
SKEW_ON = os.environ.get("BNE_SKEW_DECKS", "on") != "off"
SKEW_MARGIN_M = 1.5         # m past the lower road's carriageway edge kept level (its shoulder)
SKEW_SLOPE_M = 6.0          # m for the abutment's slope up to the upper road, under the deck
SKEW_MAX_M = 30.0           # m a bridge range grows at most at each end
SKEW_MIN_SIN = dmath.sin(math.radians(20.0))    # flatter crossings are taken as this (the reach would run away)


def _feature_boxes(feats):
    """(n, 4) lon/lat boxes (lon0, lat0, lon1, lat1) of the features, remembered on feats (as "_feature_boxes":
    surface._lonlat_boxes keeps its own (lon0, lon1, lat0, lat1) as "_lonlat_boxes"; under one key, whichever ran first
    on a layer gave the other its columns crossed, and paint_roads then took every road for off the block: no road paint
    in the ground and no carriageway in its photo, the Discord "mountain roads 100% gravel/grass since 1.6.3")."""
    got = feats.__dict__.get("_feature_boxes")
    if got is None:
        n = len(feats)
        got = np.full((n, 4), np.nan)
        po = np.asarray(feats.part_off, np.int64)
        co, ro = np.asarray(feats.coord_off, np.int64), np.asarray(feats.ring_off, np.int64)
        a, b = co[ro[po[:-1]]], co[ro[po[1:]]]
        ok = b > a
        ll = np.asarray(feats.lonlat, np.float64)
        if ok.any() and np.all(a[ok][1:] == b[ok][:-1]) and b[ok][-1] == len(ll):   # (contiguous: one reduce each)
            st = a[ok]
            got[ok, 0], got[ok, 1] = np.minimum.reduceat(ll[:, 0], st), np.minimum.reduceat(ll[:, 1], st)
            got[ok, 2], got[ok, 3] = np.maximum.reduceat(ll[:, 0], st), np.maximum.reduceat(ll[:, 1], st)
        else:
            for i in np.flatnonzero(ok):
                seg = ll[a[i]:b[i]]
                got[i] = (seg[:, 0].min(), seg[:, 1].min(), seg[:, 0].max(), seg[:, 1].max())
        feats.__dict__["_feature_boxes"] = got
    return got


_KIND_CODES = {"bridge": 1, "tunnel": 2, "ground": 3}
_STEP_SKEW, _STEP_LIDAR, _STEP_GAPS, _STEP_PORTAL = 1, 2, 4, 8      # (earthfast.LevelLayer.rules' steps, in that order)


def _ranges_flat(lists):
    """(off (n + 1,), ranges (m, 2), kinds (m,) int8: _KIND_CODES) of n range lists, the kernels' form."""
    off = np.zeros(len(lists) + 1, np.int64)
    flat, kinds = [], []
    for k, rr in enumerate(lists):
        for r in rr:
            flat.append((r[0], r[1]))
            kinds.append(_KIND_CODES.get(r[2], 0))
        off[k + 1] = len(kinds)
    return off, np.asarray(flat, np.float64).reshape(-1, 2), np.asarray(kinds, np.int8)


def _ranges_lists(off, rng, kinds):
    """The range lists of the kernels' (off, ranges, kinds)."""
    rl, kl, ol = rng.tolist(), kinds.tolist(), off.tolist()
    return [[(rl[r][0], rl[r][1], _KIND_NAMES[kl[r]]) for r in range(ol[k], ol[k + 1])] for k in range(len(ol) - 1)]


def _level_layer(feats):
    """earthfast.LevelLayer of feats: its geometry and every feature's raw_level_ranges as the rules read them, made
    once (kept on feats: one feature's rules cost that feature's work); and the bridge features among them."""
    got = feats.__dict__.get("_level_layer")
    if got is None:
        import fast
        fast.require(185, "LevelLayer")
        raw = _raw_all(feats)
        off, rng = _raw_flat(feats)
        kinds = feats.__dict__["_raw_flat_kinds"]
        ll = np.ascontiguousarray(feats.lonlat, np.float64)
        got = feats.__dict__["_level_layer"] = (fast._ef.LevelLayer(
            ll if ll.ndim == 2 else ll.reshape(-1, 2), np.ascontiguousarray(feats.coord_off, np.int64),
            np.ascontiguousarray(feats.ring_off, np.int64), np.ascontiguousarray(feats.part_off, np.int64),
            off, rng, kinds), [i for i, rr in enumerate(raw) if any(r[2] == "bridge" for r in rr)])
    return got


def _level_prm():
    """The rules' constants as earthfast.LevelLayer.rules takes them (read at each call: tests switch them)."""
    return np.array([float(SKEW_ON), SKEW_MARGIN_M, SKEW_SLOPE_M, SKEW_MAX_M, SKEW_MIN_SIN, GAP_JOIN_M,
                     float(GAP_DECK_ON), GAP_DECK_M, GAP_JUNCTION_M, GAP_JOIN_M, PORTAL_DECK_M, MIN_PART,
                     TUNNEL_PORTAL_CLEAR_M, TUNNEL_ROAD_MIN_SIN, TUNNEL_PORTAL_REACH_M, TUNNEL_PORTAL_GROW_M,
                     TUNNEL_PORTAL_END_M, TUNNEL_PORTAL_SHRINK_M, TUNNEL_PORTAL_MIN_M, float(LIDAR_GAPS_ON)], np.float64)


def _spec_widths(feats, specs):
    """(n,) widths of specs (_road_specs_kept(feats); NaN where none), kept on feats for that list."""
    got = feats.__dict__.get("_level_spec_w")
    if got is None or got[0] is not specs:
        got = feats.__dict__["_level_spec_w"] = (specs, np.fromiter(
            (np.nan if s is None else float(s.width) for s in specs), np.float64, len(specs)))
    return got[1]


def _structure_widths(feats, idx):
    """(sk (n,) uint8, sw (n,)): _structure_width of features idx as the kernels take it (0 not made, 1 None, 2 its
    width), each made once per layer (kept on feats): the missing ones at once (earthfast.RoadRules.structure_widths)."""
    got = feats.__dict__.get("_structure_w")
    if got is None:
        got = feats.__dict__["_structure_w"] = (np.zeros(len(feats), np.uint8), np.full(len(feats), np.nan))
    sk, sw = got
    ix = np.asarray(idx, np.int64).reshape(-1)
    miss = np.unique(ix[sk[ix] == 0]) if len(ix) else ix
    if len(miss):
        inp = _spec_inputs(feats)
        w = _road_rules().structure_widths(inp["geo"], inp["cols"], inp["built"], miss, _flow_fn(feats, inp))
        none = np.isnan(w)
        sw[miss[~none]] = w[~none]
        sk[miss] = np.where(none, 1, 2)
    return sk, sw


def _level_steps(feats, idx, inputs, steps, lidar=None):
    """Features idx's ranges after the rules steps (_STEP_*: _skew_decks, _lidar_gaps (lidar: each one's elevated
    stretches, _lidar_answers), _deck_gaps, _portal_decks, in that order) from inputs (their range lists), all at once
    (earthfast.LevelLayer.rules: the Python's calls per feature, ~100k a dense cell, were ~30 % of a cold Baltimore
    tile's planning, 2026-11-10). Pure given feats, road_specs and the lidar's answer."""
    if not idx:
        return []
    layer, bridges = _level_layer(feats)
    specs = _road_specs_kept(feats)
    if steps & _STEP_SKEW and not feats.__dict__.get("_structure_w_bridges"):
        _structure_widths(feats, bridges)           # (_bridge_reach's of the bridges joined at an end)
        feats.__dict__["_structure_w_bridges"] = True
    sk, sw = _structure_widths(feats, idx)
    if lidar is None:
        lid_off, lid_pts = np.zeros(0, np.int64), np.zeros((0, 4))
    else:
        lid_off = np.r_[0, np.cumsum([len(g) for g in lidar])].astype(np.int64)
        lid_pts = np.asarray([(a[0], a[1], b[0], b[1]) for g in lidar for a, b in g], np.float64).reshape(-1, 4)
    return _ranges_lists(*layer.rules(_spec_mask(feats, specs), _spec_widths(feats, specs), sk, sw,
                                      np.asarray(idx, np.int64), *_ranges_flat(inputs), lid_off, lid_pts, steps,
                                      _level_prm()))


def _structure_width(feats, i):
    """m: the carriageway of road feature i as _bridge_specs makes it, without its level ranges (a road bridged along
    its whole length has no road_specs entry: its ranges were never lengthened over the roads under it; from cody196's
    PR #368), or None (not a drawn road)."""
    sk, sw = _structure_widths(feats, [i])
    return None if sk[i] == 1 else float(sw[i])


# A tunnel's portal moved out past a ground road crossing over the tunnel's road at it (earthfast.tunnel_reach): its
# carriageway and TUNNEL_PORTAL_CLEAR_M past it (along the road: / the sine of the crossing, at least TUNNEL_ROAD_MIN_SIN),
# a crossing up to TUNNEL_PORTAL_REACH_M outside the portal, TUNNEL_PORTAL_GROW_M at most. OSM often ends an underpass's
# tunnel inside the carriageway over it: the portal's approach cut ran through the A-7's lanes near Malaga (GitHub #450).
TUNNEL_PORTAL_CLEAR_M = 3.0
TUNNEL_PORTAL_REACH_M = 10.0
TUNNEL_PORTAL_GROW_M = 30.0
TUNNEL_PORTAL_END_M = 2.0   # m: a crossing this close to the other road's end is a junction
# A portal inside the carriageway of a road running along the tunnel (the map's ground stretch of a service tunnel laid
# in a motorway's lanes: the Gotthard road tunnel's service gallery at Goeschenen, an arch and a mound in the A2's
# lanes, 2026-10-28) moves into the tunnel until clear, TUNNEL_PORTAL_SHRINK_M at most; a tunnel shorter than
# TUNNEL_PORTAL_MIN_M left that way is none.
TUNNEL_PORTAL_SHRINK_M = 60.0
TUNNEL_PORTAL_MIN_M = 8.0


_NO_NEAR = object()


def _near_bridge_ends(feats):
    """Per feature: may an end of its first ring lie within _skew_decks' 0.75 m of a bridge feature's end? A box test
    in lon / lat, wider than that everywhere (earthfast.LevelLayer.near; most features are nowhere near a bridge, and
    their exact test was most of _skew_decks' time, 2026-10-25). None: no pre-check (ends past 89 deg). Kept on feats."""
    got = feats.__dict__.get("_near_bridge_ends", _NO_NEAR)
    if got is _NO_NEAR:
        got = feats.__dict__["_near_bridge_ends"] = _level_layer(feats)[0].near()
    return got


def _skew_decks(feats, i, rngs):
    """rngs (feature i's raw_level_ranges) with its tunnel ranges' portals moved past the ground roads over them
    (TUNNEL_PORTAL_*), its bridge ranges lengthened over the roads crossing under them (SKEW_*), and a bridge range at
    an end of i where a bridge feature joined there reaches past its own end onto i (Overture makes most short bridges a
    segment of their own). Pure given feats (earthfast.LevelLayer.rules)."""
    return _level_steps(feats, [i], [rngs], _STEP_SKEW)[0]


# A ground piece of a road shorter than GAP_DECK_M with a deck on both sides (a bridge range of its own, or another
# road's bridge going on from its end with nothing else meeting there) and no road joining it is deck too: a viaduct's
# stretch the map leaves untagged between two bridges was drawn on the ground, each deck eased down to it and up again
# (with the measured decks, 10-15 m: the Springfield Interchange, 2026-10-28). A junction on it keeps it on the ground.
GAP_DECK_ON = os.environ.get("BNE_DECK_GAPS", "on") != "off"
GAP_DECK_M = 60.0
GAP_JUNCTION_M = 1.5
GAP_JOIN_M = 0.75           # m: a road's end this near another's is joined to it (_skew_decks: a bridge's reach past
                            # its end goes on onto it; _deck_gaps: its deck goes on from there)


def _spec_mask(feats, specs):
    """(n,) uint8: 1 where specs (_road_specs_kept(feats)) has a spec, kept on feats for that list."""
    got = feats.__dict__.get("_deck_gap_specs")
    if got is None or got[0] is not specs:
        got = feats.__dict__["_deck_gap_specs"] = (specs, np.fromiter((s is not None for s in specs), np.uint8,
                                                                       len(specs)))
    return got[1]


# A ground piece shorter than PORTAL_DECK_M between a tunnel's portal and a bridge of the same road, with no other road
# meeting it, is the bridge going on to the portal: graded on its own it joined a portal floor taken from a steep
# hillside to an abutment taken lower down it, a 3.7 m drop in 16 m (22 %) out of CA-1's northbound Tom Lantos bore
# onto its bridge (37.5825, -122.5096, 2026-11-09; the southbound bore's bridge starts at its portal and was level).
PORTAL_DECK_M = 30.0


def _portal_decks(feats, i, rngs):
    """rngs (feature i's level ranges, sorted) with each short ground gap between a tunnel and a bridge (PORTAL_DECK_M,
    no road meeting it) made bridge. Pure given feats (earthfast.LevelLayer.rules)."""
    return _level_steps(feats, [i], [rngs], _STEP_PORTAL)[0]


def _deck_gaps(feats, i, rngs):
    """rngs (feature i's level ranges) with its short ground gaps between decks made bridge (GAP_DECK_*); a road with a
    tunnel range keeps its own, but for the gap between a portal and a bridge (_portal_decks). Pure given feats
    (earthfast.LevelLayer.rules)."""
    return _level_steps(feats, [i], [rngs], _STEP_GAPS)[0]


# Ground stretches the lidar shows on a structure (roadz.py, US 3DEP; the user, 2026-10-29: "Sure add the check"): a
# drawn road's ground piece that touches a deck's end (rule_level_ranges) is measured along its first LIDAR_GAP_REACH_M
# with the decks' own lidar read, and is deck where its surface goes on from the deck's end well over the DTM (an
# untagged viaduct stretch: Springfield's, a measured deck eased 10-15 m down to it). roadz answers per map cell (the
# cell holding the deck's end), the same in every process (kept on disk; a cell whose lidar is not there in time keeps
# the rule for the session). BNE_LIDAR_GAPS=off: none.
LIDAR_GAPS_ON = os.environ.get("BNE_LIDAR_GAPS", "on") != "off"
LIDAR_GAP_TOUCH_M = 1.0     # m: a ground piece's end this near a deck piece's end goes on from it
LIDAR_GAP_REACH_M = 150.0   # m of a ground piece measured from that end at most


def rule_level_ranges_near(feats):
    """{i: rule_level_ranges} of the features that can have a bridge range by the rule: one of their own (raw) or a
    bridge ending near them (_skew_decks / _deck_gaps add none elsewhere). Kept on feats."""
    got = feats.__dict__.get("_rule_near")
    if got is not None:
        return got
    near = _near_bridge_ends(feats)
    raw = _raw_all(feats)
    idx = [i for i in range(len(feats)) if any(r[2] == "bridge" for r in raw[i]) or near is None or near[i]]
    got = {i: list(r) for i, r in zip(idx, _rule_many(feats, idx))}
    feats.__dict__["_rule_near"] = got
    return got


def _level_rows(feats):
    """The "level" rule table as LevelLayer.lidar_lines takes it: (feature, start, end, [str(value)]), kept on feats."""
    got = feats.__dict__.get("_level_rows")
    if got is None:
        t = feats.rules.get("level")
        if t is None or len(t.feature) == 0:
            got = (np.zeros(0, np.int64), np.zeros(0), np.zeros(0), [])
        else:
            got = (np.ascontiguousarray(t.feature, np.int64), np.ascontiguousarray(t.start, np.float64),
                   np.ascontiguousarray(t.end, np.float64), [str(v) for v in t.value])
        feats.__dict__["_level_rows"] = got
    return got


def lidar_gap_candidates(feats):
    """[(fid, line lon/lat (k, 2) from the deck's end outward, LIDAR_GAP_REACH_M at most, half width m)] of the drawn
    roads' ground pieces (rule_level_ranges) with an end within LIDAR_GAP_TOUCH_M of a bridge piece's end (any road's).
    Pure given feats (earthfast.LevelLayer.lidar_lines); kept on it."""
    got = feats.__dict__.get("_lidar_gap_candidates")
    if got is not None:
        return got
    n = len(feats)
    rules = rule_level_ranges_near(feats)       # (the others: no bridge of their own, none ending at them)
    have = np.zeros(n, np.uint8)
    have[list(rules)] = 1
    off, rng, kinds = _ranges_flat([rules.get(i, ()) for i in range(n)])
    sk, sw = _structure_widths(feats, list(rules))
    cf, co, pts, half = _level_layer(feats)[0].lidar_lines(off, rng, kinds, have, sk, sw, *_level_rows(feats),
                                                           np.array([MIN_PART, LIDAR_GAP_TOUCH_M, LIDAR_GAP_REACH_M]))
    co = co.tolist()
    got = [(str(feats.ids[f]), pts[co[c]:co[c + 1]], float(half[c])) for c, f in enumerate(cf.tolist())]
    feats.__dict__["_lidar_gap_candidates"] = got
    return got


def _lidar_cell(cid):
    """May the lidar know cell cid ("z/x/y", or a test's name: yes)? (No candidates looked for elsewhere.)"""
    try:
        z, x, y = (int(v) for v in str(cid).split("/"))
    except ValueError:
        return True
    import mapcells
    import roadz
    la, lo = mapcells.CellKey(z, x, y).center()
    return "lidar" in roadz.sources_at(la, lo, True)


def _lidar_answers(feats):
    """{fid: [(lon/lat from, lon/lat to)]} of the elevated stretches roadz found on feats' candidates (lidar_gap_
    candidates), from the answers of the cells holding their deck ends; {} without lidar. Kept on feats."""
    st = feats.__dict__
    got = st.get("_lidar_answers")
    if got is not None:
        return got
    lock = st.setdefault("_lidar_answers_lock", threading.Lock())
    with lock:
        got = st.get("_lidar_answers")
        if got is not None:
            return got
        got = {}
        try:
            import roadz
            prov = roadz.PROVIDER
            cid = st.get("_bnge_cell")
            if (LIDAR_GAPS_ON and prov is not None and prov.enabled and prov.lidar and cid is not None
                    and hasattr(prov, "gap_answers") and _lidar_cell(cid[0])):
                cands = lidar_gap_candidates(feats)
                if cands:
                    import mapcells
                    owners = sorted({mapcells.cell_of(float(c[1][0, 1]), float(c[1][0, 0])) for c in cands}, key=str)
                    fids = {c[0] for c in cands}
                    for _key, gaps in prov.gap_answers(owners).items():
                        if gaps is None:
                            st["_lidar_rule"] = True
                        for fid, a, b in gaps or ():
                            if fid in fids:
                                got.setdefault(fid, []).append((tuple(a), tuple(b)))
        except Exception as ex:             # (the rule rather than no ranges)
            log.debug("lidar gaps: %s: %s", type(ex).__name__, ex)
            got = {}
        st["_lidar_answers"] = got
    return got


def _level_ranges(feats, i):
    """tag_level_ranges with the grade separations the map has no bridge for (gradesep.py: the cell's own, from its
    roads and its neighbours'), where no range of the map's is, and its underpasses' tunnel ranges made ground."""
    return _level_ranges_many(feats, [i])[0]


def _level_ranges_many(feats, idx):
    """[_level_ranges] of features idx: the grade separations' spans gathered here (the cell's hook, _gradesep_many),
    merged into the map's ranges at once (earthfast.level_extras)."""
    tags = _tag_ranges_list(feats)
    hook = feats.__dict__.get("_bnge_gradesep")
    own = hook(feats) if hook is not None and idx else None
    far = _gradesep_many(feats, idx)
    out, rows = [], []
    for k, i in enumerate(idx):
        extra = list(own.get(i) or ()) if own is not None else []
        extra += far.get(i, ())
        out.append(list(tags[i]))
        if extra:
            rows.append((k, i, extra))
    if rows:
        import fast
        fast.require(185, "level_extras")
        got = _ranges_lists(*fast._ef.level_extras(*_ranges_flat([tags[i] for _, i, _ in rows]),
                                                   *_ranges_flat([e for _, _, e in rows])))
        for (k, _, _), r in zip(rows, got):
            out[k] = r
    return out


def _cell_bounds(feats):
    """(lon0, lat0, lon1, lat1) of the cell feats belong to (its _bnge_cell), kept on it; None without one."""
    got = feats.__dict__.get("_bnge_cell_bounds")
    if got is None:
        me = feats.__dict__.get("_bnge_cell")
        if me is None:
            return None
        import mapcells
        try:
            got = mapcells.CellKey(*(int(v) for v in str(me[0]).split("/"))).bounds()
        except (TypeError, ValueError):     # (not a z/x/y cell: a test's or a caller's own name)
            return None
        feats.__dict__["_bnge_cell_bounds"] = got
    return got


def _home_far(feats, near_hook, home):
    """Is feature home cell `home` none of feats' cell's neighbours (its home copy not at hand, home_copy None)? A
    long road's copies far from its home (the first point of a 15 km motorway) each took only the spans their own cell
    found: the A4 at Glaireuse (GitHub #1020), one copy had the bridge over a track's underpass and the next cell's did
    not, a trench across the motorway; such copies take their neighbours' spans too (adjacent copies then agree near a
    crossing). Remembered per layer."""
    memo = feats.__dict__.setdefault("_home_far", {})
    got = memo.get(home)
    if got is None:
        names = getattr(near_hook, "names", None)
        if names is not None:
            # (told by the eight cells' names, none read for it: a neighbour's roads layer always comes back; the cells
            # were all read for this before, each a cold first visit's decode, 2026-11-11)
            got = memo[home] = home not in names
            return got
        try:
            cells = {f.__dict__["_bnge_cell"][0] for f in near_hook()
                     if f is not None and f.__dict__.get("_bnge_cell")}
        except Exception:
            return False
        got = memo[home] = home not in cells
    return got


def _cells_reached(hook, boxes):
    """The names of hook's cells (mapdata's _bnge_neighbours) whose bounds lon/lat boxes (m, 4) reach, as
    _gradesep_many tests them (the others it skips for every feature); None: every one (a hook without names)."""
    names = getattr(hook, "names", None)
    if names is None:
        return None
    import mapcells
    out = set()
    for nm in names:
        try:
            ob = mapcells.CellKey(*(int(v) for v in nm.split("/"))).bounds()
        except (TypeError, ValueError):
            return None
        if np.any(~((boxes[:, 2] < ob[0]) | (boxes[:, 0] > ob[2]) | (boxes[:, 3] < ob[1]) | (boxes[:, 1] > ob[3]))):
            out.add(nm)
    return out


def _near_layers(hook, want=None):
    """hook(want) (mapdata's _bnge_neighbours: only the cells named in want read), or hook() for one that reads all
    eight (a test's)."""
    if want is not None and getattr(hook, "names", None) is not None:
        return hook(want)
    return hook()


def _gradesep_elsewhere(feats, i):
    """The grade separations (gradesep) the other cells feature i crosses found for it, when this cell is its home
    (home_copy: every copy of it takes its ranges from here). A cell finds those of the crossings in it, and in the
    default mode (gradesep.TUNNELS) one with no short tunnel of its own looks for none: CA-1's 952 m segment by Wilder
    Tunnel (36.9621, -122.0845) is at home in the cell east of the tunnel's, which never found the bridge over it,
    while the tunnel's cell made the tunnel ground; the path under the highway was graded through its embankment, a
    trench 2 m deep (2026-11-09). [] where this cell is not its home or it stays in this cell. (The cells it crosses are
    the neighbours whose bounds its box overlaps, and every feature's home cell is made at once: mapcells.cells_for_bbox
    and _home_cell per feature were 2.4 of its 3.2 own CPU-s in a cold Queens tile, 2026-11-09.)"""
    return _gradesep_many(feats, [i]).get(i, [])


def _gradesep_many(feats, idx):
    """{i: _gradesep_elsewhere(feats, i)} of features idx with any: the box tests of all at once (numpy; one feature
    at a time they were 0.5 of 2.2 CPU-s of 9 Baltimore cells' level ranges, 2026-11-10), the neighbours asked once."""
    me = feats.__dict__.get("_bnge_cell")
    near_hook = feats.__dict__.get("_bnge_neighbours")
    if me is None or near_hook is None or not len(idx):
        return {}
    homes = _home_cells(feats)
    boxes = _feature_boxes(feats)
    ix = np.asarray(idx, np.int64)
    b = boxes[ix]
    keep = np.isfinite(b).all(axis=1)
    cb = _cell_bounds(feats)
    if cb is not None:                  # (it stays in this cell)
        keep &= ~((cb[0] <= b[:, 0]) & (b[:, 2] <= cb[2]) & (cb[1] <= b[:, 1]) & (b[:, 3] <= cb[3]))
    # (its home copy at hand: level_ranges takes that one's)
    cand = [i for i in ix[keep].tolist() if homes[i] == me[0] or _home_far(feats, near_hook, homes[i])]
    if not cand:
        return {}
    import revisit
    want = _cells_reached(near_hook, boxes[np.asarray(cand, np.int64)])
    try:
        near = [f for f in _near_layers(near_hook, want) if f is not None and f.__dict__.get("_bnge_cell")]
    except Exception as e:              # (not kept: made again with them)
        log.debug("gradesep elsewhere: neighbours: %s: %s", type(e).__name__, e)
        revisit.fault()
        return {}
    out = {}
    for i in cand:
        lon0, lat0, lon1, lat1 = (float(v) for v in boxes[i])
        fid = feats.ids[i]
        got = []
        for other in near:
            if other.__dict__["_bnge_cell"][0] == me[0]:
                continue
            ob = _cell_bounds(other)
            if ob is not None and (lon1 < ob[0] or lon0 > ob[2] or lat1 < ob[1] or lat0 > ob[3]):
                continue                # (it does not reach that cell)
            hook = other.__dict__.get("_bnge_gradesep")
            if hook is None:
                continue
            pos = other.__dict__.get("_id_pos")
            if pos is None:
                pos = other.__dict__["_id_pos"] = {f: j for j, f in enumerate(other.ids.tolist())}
            j = pos.get(fid)
            if j is not None:
                got.extend(hook(other).get(j) or ())
        if got:
            out[i] = got
    return out


def tag_level_ranges(feats, i):
    """Feature i's off-ground ranges as the map's flags and level rules have them (level_ranges, before gradesep):
    the flags first, a level range only where no flag says otherwise (Tower Bridge: level 1 over 0.03-0.88 of its
    segment, flags bridge / tunnel (through a tower) / bridge / tunnel / bridge: merged, tunnel winning, the whole
    bridge was a tunnel, under water for most of it, and left out, 2026-10-18); overlapping ranges merged (a tunnel
    wins over a bridge), touching ones of the same kind joined; a tunnel shorter than PASSAGE_M between two bridge
    ranges is a passage through a bridge's tower (the bridge goes on); a segment's tunnel ranges with one source way
    (the "src_ways" rule) running over the gap between them are one tunnel (OpenStreetMap tags a whole way: the gap is
    Overture's, which splits a tunnel's range: 0.08-0.09, 0.10-0.13, 0.14-0.69 of the Fort McHenry Tunnel's segment);
    a gap that is a way of its own is open ground (152 of 152 gaps round Brussels, 2026-11-08: the track between its
    underpasses under the R0 and its ramps at Strombeek-Bever, joined by gap length alone (under 30 m), was graded as
    an open cut through the R0's lanes). Every feature of the layer at once (earthfast.tag_level_ranges), kept on feats."""
    got = feats.__dict__.get("_tag_ranges")
    if got is None:
        got = feats.__dict__["_tag_ranges"] = _tag_ranges_all(feats)
    return list(got[i])


def _tag_rule_rows(t, name):
    """(feature, start, end, kind) arrays of a flags / level rule table (kind 1 bridge, 2 tunnel, 0 neither)."""
    if t is None or len(t.feature) == 0:
        return (np.zeros(0, np.int64), np.zeros(0), np.zeros(0), np.zeros(0, np.int8))
    kind = np.zeros(len(t.feature), np.int8)
    for j, v in enumerate(t.value.tolist() if hasattr(t.value, "tolist") else t.value):
        if name == "flags":
            v = str(v)
            kind[j] = 2 if "is_tunnel" in v else 1 if "is_bridge" in v else 0
        else:
            try:
                lv = float(v)
            except (TypeError, ValueError):
                lv = 0.0
            kind[j] = 1 if lv > 0 else 2 if lv < 0 else 0
    return (np.ascontiguousarray(t.feature, np.int64), np.ascontiguousarray(t.start, np.float64),
            np.ascontiguousarray(t.end, np.float64), kind)


_KIND_NAMES = {1: "bridge", 2: "tunnel"}


def _tag_ranges_list(feats):
    """Every feature's tag_level_ranges (the lists themselves: callers must not change them), kept on feats."""
    got = feats.__dict__.get("_tag_ranges")
    if got is None:
        got = feats.__dict__["_tag_ranges"] = _tag_ranges_all(feats)
    return got


def _src_way_rows(t):
    """(feature, start, end) arrays of the "src_ways" rule table: one row per source way of a segment of several."""
    if t is None or len(t.feature) == 0:
        return (np.zeros(0, np.int64), np.zeros(0), np.zeros(0))
    return (np.ascontiguousarray(t.feature, np.int64), np.ascontiguousarray(t.start, np.float64),
            np.ascontiguousarray(t.end, np.float64))


def _tag_flat(feats):
    """(off (n + 1,), ranges (m, 2), kinds (m,): 1 bridge, 2 tunnel) of every feature's tag_level_ranges
    (earthfast.tag_level_ranges), kept on feats."""
    got = feats.__dict__.get("_tag_flat")
    if got is None:
        import fast
        fast.require(169, "tag_level_ranges")
        ll = np.asarray(feats.lonlat, np.float64)
        got = feats.__dict__["_tag_flat"] = fast._ef.tag_level_ranges(
            len(feats), *_tag_rule_rows(feats.rules.get("flags"), "flags"),
            *_tag_rule_rows(feats.rules.get("level"), "level"), *_src_way_rows(feats.rules.get("src_ways")),
            np.ascontiguousarray(ll),
            np.ascontiguousarray(feats.coord_off, np.int64), np.ascontiguousarray(feats.ring_off, np.int64),
            np.ascontiguousarray(feats.part_off, np.int64), PASSAGE_M)
    return got


def _tag_ranges_all(feats):
    off, rng, kinds = _tag_flat(feats)
    rl, kl, ol = rng.tolist(), kinds.tolist(), off.tolist()
    return [[(rl[r][0], rl[r][1], _KIND_NAMES[kl[r]]) for r in range(ol[i], ol[i + 1])] for i in range(len(feats))]


PASSAGE_M = 40.0        # m: a tunnel range this short between two bridge ranges is a passage through a tower


def _feature_length_m(feats, i):
    """Length of feature i in metres (its rings, lon scaled by cos lat). Pure; kept per layer (railways.parts asks for
    every rail of a city's cells in every bed node's window)."""
    memo = feats.__dict__.get("_flen") if hasattr(feats, "__dict__") else None
    if memo is None:
        if not hasattr(feats, "__dict__"):
            return _feature_length_new(feats, i)
        memo = feats.__dict__.setdefault("_flen", {})
    got = memo.get(i)
    if got is None:
        got = memo[i] = _feature_length_new(feats, i)
    return got


def _feature_length_new(feats, i):
    total = 0.0
    for part in feats.parts(i):
        for ring in part:
            r = np.asarray(ring, np.float64)
            if len(r) >= 2:
                c = dmath.cos(math.radians(float(np.mean(r[:, 1]))))
                total += float(dnp.hypot(np.diff(r[:, 0]) * c, np.diff(r[:, 1])).sum()) * 111320.0
    return total


_F64D = np.dtype(np.float64)
_EF_SUB = fast.native(504, "roads.sub_polyline / sub_polylines")
_WHOLE = [(0.0, 1.0)]


def _f64_rings(rings):
    """rings as float64 2-D arrays (the kernels' input; np.asarray only where one is not)."""
    return [r if type(r) is np.ndarray and r.dtype == _F64D and r.ndim == 2 else np.asarray(r, np.float64)
            for r in rings]


def sub_polyline(ring, a, b):
    """The part of a lon/lat polyline (k, >=2) between fractions a < b of its length (metres along it, lon scaled by
    the cos of its mean lat): (rows, d) float64, the point at a, the vertices strictly between, the point at b; a ring
    of no length (or under two points) ring[:1], a view. Pure (earthfast.sub_polyline: the old NumPy code's bits;
    only a NaN made from two NaNs, an infinity's difference meeting a NaN coordinate, may carry another payload)."""
    return _EF_SUB.sub_polyline(_f64_rings((ring,))[0], a, b)


def sub_polylines(rings, pieces, whole=True, rows_only=False):
    """[sub_polyline(ring, a, b) for ring in rings for a, b in pieces] in one native call (earthfast.sub_polylines: a
    feature's level parts, ~13k calls a three-place cold road tile set, each a dozen NumPy calls). whole: a range
    (0.0, 1.0) gives the ring itself, uncut (the callers' shortcut). rows_only: each entry its number of rows instead."""
    rings = rings if type(rings) is list else list(rings)
    pieces = pieces if type(pieces) is list else list(pieces)
    if not rings or not pieces:
        return []
    if whole and pieces == _WHOLE:
        # (the most common case, a feature with no level ranges: its rings uncut, no call made)
        return [len(r) for r in rings] if rows_only else list(rings)
    conv = _f64_rings(rings)
    out = _EF_SUB.sub_polylines(conv, pieces, whole, rows_only)
    if whole and not rows_only and any(c is not r for c, r in zip(conv, rings)):
        # (the shortcut gives the ring as the caller had it, not its float64 copy)
        n = len(pieces)
        for k, (a, b) in enumerate(pieces):
            if (a, b) == (0.0, 1.0):
                for j, r in enumerate(rings):
                    out[j * n + k] = r
    return out


MIN_PART = 1e-3     # parts shorter than this share of a segment are dropped


def height_limit_lines(feats, on_bridges=True):
    """[(ring (k, 2) lon/lat, limit m)]: where a height limit (the "max_height_m" rule: a maxheight sign, Overture's
    access restriction for vehicles over a height) holds, each range of each road as its polyline. A road under a low
    bridge has one over the bridge's short stretch. on_bridges=False: without the ranges lying mostly on the road's own
    bridge (tag_level_ranges): a truss or covered bridge's own limit is not the clearance of a road under it (PR #1267
    review). Kept on the layer."""
    memo = "_height_limit_lines" if on_bridges else "_height_limit_lines_ground"
    got = feats.__dict__.get(memo)
    if got is not None:
        return got
    t = feats.rules.get("max_height_m") if feats is not None else None
    out = []
    if t is not None and len(t):
        for i in sorted({int(x) for x in np.asarray(t.feature).tolist()}):
            rows = t.for_feature(i)
            if not on_bridges:
                decks = [(ra, rb) for ra, rb, kind in tag_level_ranges(feats, i) if kind == "bridge"]
                rows = [(h, a, b) for h, a, b in rows
                        if sum(max(0.0, min(b, rb) - max(a, ra)) for ra, rb in decks) <= 0.5 * (b - a)]
            rows = [(h, a, b) for h, a, b in rows if b - a > 1e-4 and np.isfinite(h)]
            rings = [ring for part in feats.parts(i) for ring in part if len(ring) >= 2]
            hs = [float(h) for h, _a, _b in rows] * len(rings)
            out.extend(zip(sub_polylines(rings, [(a, b) for _h, a, b in rows], whole=False), hs))
    feats.__dict__[memo] = out
    return out


def _parts_by_level(feats, i, want):
    memo = feats.__dict__.setdefault("_parts_by_level", {})      # remembered: cells stay decoded (mapdata)
    got = memo.get((i, want))
    if got is None:
        got = memo[(i, want)] = _parts_by_level_new(feats, i, want)
    return list(got)


def ground_ranges(rngs):
    """The on-ground (start, end) fractions of a feature with level_ranges rngs."""
    pieces, at = [], 0.0
    for a, b, _ in rngs:
        if a - at > MIN_PART:
            pieces.append((at, a))
        at = max(at, b)
    if 1.0 - at > MIN_PART:
        pieces.append((at, 1.0))
    return pieces


def _parts_by_level_new(feats, i, want, rngs=None):
    rngs = level_ranges(feats, i) if rngs is None else rngs
    if want == "ground":
        pieces = ground_ranges(rngs)
    elif want == "bridge":
        pieces = [(a, b) for a, b, _ in _bridge_level_spans(feats, i, rngs)]
    else:
        pieces = [(a, b) for a, b, k in rngs if k == want and b - a > MIN_PART]
    rings = [ring for part in feats.parts(i) for ring in part if len(ring) >= 2]
    return [r for r in sub_polylines(rings, pieces) if len(r) >= 2]


def _part_keys_new(feats, i, want, rngs=None):
    """A key per _parts_by_level_new(feats, i, want) piece, in its order, the same in every map cell's copy of the
    feature: its ring's number, the start of the range as the map has it (raw_level_ranges, its pieces of that kind)
    that it overlaps most, and its number among the pieces on that one. A long road's copies have different range
    lists (gradesep spans found by the cells around each), so a piece's number among them is not: the deck stores took
    one copy's part 5 for another's (the A4's deck over a track at Glaireuse never built, one 4.4 km away twice,
    #1020); nor are its final ends (_skew_decks lengthens a deck over the roads each copy's cell has crossing under it:
    one A11 deck 15-44 m in eight copies, PR #1013), so a copy's longer deck and a shorter one share the key and the
    stores keep one. A piece over no such range (the lidar's elevated stretch) keys by its own start. rngs: the level
    ranges to take (level_ranges' by default), as _parts_by_level_new's."""
    rngs = level_ranges(feats, i) if rngs is None else rngs
    raw = raw_level_ranges(feats, i)
    if want == "ground":
        pieces, rawp = ground_ranges(rngs), ground_ranges(raw)
    elif want == "bridge":
        pieces = [(a, b) for a, b, _ in _bridge_level_spans(feats, i, rngs)]
        rawp = [(a, b) for a, b, k in raw if k == want]
    else:
        pieces = [(a, b) for a, b, k in rngs if k == want and b - a > MIN_PART]
        rawp = [(a, b) for a, b, k in raw if k == want]
    bases = []
    for a, b in pieces:
        best, at = 0.0, None
        for ra, rb in rawp:
            o = min(b, rb) - max(a, ra)
            if o > best:
                best, at = o, ra
        bases.append(int(round(at * 1e6)) if at is not None else PART_KEY_OWN + int(round(a * 1e6)))
    keys, seen = [], {}
    for base in bases:
        n = seen.get(base, 0)
        seen[base] = n + 1
        keys.append(base * PART_KEY_SUB + min(n, PART_KEY_SUB - 1))
    rings = [ring for part in feats.parts(i) for ring in part if len(ring) >= 2]
    rows = sub_polylines(rings, pieces, rows_only=True)
    n = len(pieces)
    return [r * PART_KEY_RING + k for r in range(len(rings)) for j, k in enumerate(keys) if rows[r * n + j] >= 2]


PART_KEY_OWN = 2_000_000        # (a part key: base over this, the piece's own start; under it, its raw range's start ...
PART_KEY_SUB = 16               # ... times this, plus its number on that range ...
PART_KEY_RING = 100_000_000     # ... and its ring's number times this)


def keyed(keys, parts):
    """[(key, ring)] of a feature's parts and their part_keys, or their numbers if those do not line up."""
    parts = list(parts)
    if keys is None or len(keys) != len(parts) or len(set(keys)) != len(keys):
        keys = list(range(len(parts)))
    return list(zip(keys, parts))


def _keyed(keys_of, parts_of, feats, i):
    """keyed() of feature i's parts as a store has them (keys_of None: their numbers)."""
    return keyed(keys_of(feats, i) if keys_of is not None else None, parts_of(feats, i))


def part_keys(feats, i, want):
    """_part_keys_new remembered on feats (bridge_parts' and tunnel_parts' keys: want "bridge" or "tunnel")."""
    memo = feats.__dict__.setdefault("_part_keys", {})
    got = memo.get((i, want))
    if got is None:
        got = memo[(i, want)] = _part_keys_new(feats, i, want)
    return list(got)


def _bridge_level_spans(feats, i, rngs=None):
    """(start, end, level) of each bridge part, split at mapped local level transitions in Rust."""
    import fast
    rngs = level_ranges(feats, i) if rngs is None else rngs
    if not any(k == "bridge" for _a, _b, k in rngs):
        return []           # (no bridge range: no span, whatever the level rule; most roads, asked per piece)
    memo = feats.__dict__.setdefault("_bridge_level_spans", {})
    key = (i, tuple(map(tuple, rngs)))
    if key in memo:
        return memo[key]
    t = feats.rules.get("level")
    rows = list(t.rows(i)) if t is not None and len(t.feature) else []
    fast.require(171, "local bridge levels")
    spans, lv = fast._ef.bridge_level_spans(
        np.asarray([(a, b) for a, b, k in rngs if k == "bridge"], np.float64).reshape(-1, 2),
        np.asarray([t.start[j] for j in rows], np.float64), np.asarray([t.end[j] for j in rows], np.float64),
        [str(t.value[j]) for j in rows], MIN_PART)
    got = [(float(a), float(b), float(v)) for (a, b), v in zip(spans, lv)]
    memo[key] = got
    return got


def bridge_levels(feats, i):
    """The local level of each bridge_parts(feats, i), in the same ring/part order."""
    lv = [v for _, _, v in _bridge_level_spans(feats, i)]
    rings = sum(1 for part in feats.parts(i) for ring in part if len(ring) >= 2)
    return lv * rings


def ground_parts(feats, i):
    """The on-ground pieces of feature i (lon/lat polylines): its rings minus the bridge / tunnel ranges."""
    return _parts_by_level(feats, i, "ground")


def quick_ground_parts(feats, i):
    """ground_parts by the map's own bridge / tunnel tags alone (tag_level_ranges: no grade separation inferred, no
    lidar asked; kept on feats apart from ground_parts'): a stand-in block's road paint (blockworker.build provisional;
    ground_parts there waited on the session's lidar decisions, LIDAR_GAPS_WAIT_S per batch of cells: a cold Bozeman
    stand-in block 20 s, 2026-11-11)."""
    memo = feats.__dict__.setdefault("_parts_by_level", {})
    got = memo.get((i, "quick_ground"))
    if got is None:
        got = memo[(i, "quick_ground")] = _parts_by_level_new(feats, i, "ground", rngs=tag_level_ranges(feats, i))
    return list(got)


def bridge_parts(feats, i):
    """The bridge pieces of feature i (lon/lat polylines)."""
    return _parts_by_level(feats, i, "bridge")


def tunnel_parts(feats, i):
    """The tunnel pieces of feature i (lon/lat polylines), each end made longer where its portal would stand on a road
    it passes under (_clear_portals); under MAPPED_RANGES the map's own ranges, as every other level's (an underpass's
    portals were carried 11 m on past their mapped ends over the road beside them, Mysen's E18, t1k)."""
    memo = feats.__dict__.setdefault("_parts_by_level", {})
    got = memo.get((i, "tunnel+"))
    if got is None:
        parts = _parts_by_level(feats, i, "tunnel")
        got = memo[(i, "tunnel+")] = list(parts) if MAPPED_RANGES() else _clear_portals(feats, i, parts)
    return list(got)


PORTAL_CLEAR_M = 1.0        # m a tunnel's portal face keeps from the edge of a carriageway it passes under, its tube
PORTAL_EXTEND_MAX_M = 25.0  # going on straight up to this far past the mapped end for it (an underpass mapped short: its
                            # portal face stood across the E6's lanes in Norway, GitHub #2)
PORTAL_JOIN_M = 1.5         # a road this near a tunnel's end meets it there (a garage ramp ending in a street), not over it
UNDERPASS_MAX_M = 80.0      # only tunnel parts this short (an underpass) under roads of PORTAL_CLASSES are carried on
PORTAL_CLASSES = {"motorway", "trunk", "primary", "secondary"}


def _clear_portals(feats, i, parts):
    """parts (lon/lat polylines of feature i's tunnel ranges) with each end near a road the tube passes under (a road
    on the ground the part crosses, not joined at that end) carried on straight until the portal face (roadmesh: the
    tube's half width and its frame either side) is PORTAL_CLEAR_M clear of its carriageway and the mouth past the
    ground graded with it (grading.T_MAX beyond its edge: the floor at a mouth is that ground's height, and a mouth on
    the road's level put the tube's end over the road); an end that does not clear within PORTAL_EXTEND_MAX_M stays.
    Pure."""
    if not parts:
        return parts
    ts = tunnel_specs(feats)
    if ts[i] is None:
        return parts
    import roadmesh
    half = ts[i].width / 2 + roadmesh.TUNNEL_SHOULDER + roadmesh.PORTAL_FRAME
    out = []
    for ring in parts:
        ring = np.asarray(ring, np.float64)
        kx = 111320.0 * dmath.cos(math.radians(float(ring[0, 1])))
        L = float(dnp.hypot(*(np.diff(ring, axis=0) * [kx, 111320.0]).T).sum())
        if L <= UNDERPASS_MAX_M:
            for at_start in (True, False):
                ring = _clear_end(feats, i, ring, at_start, half)
        elif racedig.ON and L <= racedig.MAX_PART_M:
            # (a longer tube under a racetrack: its portals off the track's band, racedig; the other roads as before)
            for at_start in (True, False):
                ring = _clear_end(feats, i, ring, at_start, half, race_only=True)
        out.append(ring)
    return out


def _crosses(a, b):
    """Do the polylines a and b (k, 2) cross? (Every segment pair at once.)"""
    if len(a) < 2 or len(b) < 2:
        return False
    p, r = a[:-1, None, :], (a[1:] - a[:-1])[:, None, :]
    c, s_ = b[None, :-1, :], (b[1:] - b[:-1])[None, :, :]
    den = r[..., 0] * s_[..., 1] - r[..., 1] * s_[..., 0]
    ok = np.abs(den) > 1e-12
    w = c - p
    dn = np.where(ok, den, 1.0)
    t = np.where(ok, (w[..., 0] * s_[..., 1] - w[..., 1] * s_[..., 0]) / dn, -1.0)
    u = np.where(ok, (w[..., 0] * r[..., 1] - w[..., 1] * r[..., 0]) / dn, -1.0)
    return bool(np.any(ok & (t >= 0) & (t <= 1) & (u >= 0) & (u <= 1)))


def _portal_roads(feats):
    """The ground parts of feats' PORTAL_CLASSES roads (road_specs(feats)) as float arrays with their bounds, in feature
    order, and their half widths: made once per layer for _clear_end (each tunnel end looked over every feature: 0.85 s
    of 8 Midtown tiles)."""
    got = feats.__dict__.get("_portal_roads")
    if got is not None:
        return got
    rs = road_specs(feats)
    js, parts, hws, race = [], [], [], []
    for j in range(len(feats)):
        if rs[j] is None:
            continue
        is_race = racedig.ON and rs[j].cls == "raceway"       # (a portal off a racetrack's band: racedig)
        if rs[j].cls not in PORTAL_CLASSES and not is_race:
            continue
        for g in ground_parts(feats, j):
            js.append(j)
            parts.append(np.asarray(g, np.float64))
            hws.append(rs[j].width / 2 + (racedig.BAND_MARGIN_M if is_race else 0.0))
            race.append(is_race)
    bb = np.array([(g[:, 0].min(), g[:, 0].max(), g[:, 1].min(), g[:, 1].max()) for g in parts]).reshape(-1, 4)
    idx = {"j": np.asarray(js, np.int64), "parts": parts, "minx": bb[:, 0], "maxx": bb[:, 1], "miny": bb[:, 2],
           "maxy": bb[:, 3], "hw": hws, "race": race}
    feats.__dict__["_portal_roads"] = idx
    return idx


def _clear_end(feats, i, ring, at_start, half, race_only=False):
    import grading
    p0 = ring[0] if at_start else ring[-1]
    kx, ky = 111320.0 * dmath.cos(math.radians(p0[1])), 111320.0      # m per degree there
    m = (ring - p0) * [kx, ky]
    tail = m if at_start else m[::-1]                                  # from the end inwards
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(tail, axis=0).T))]
    if s[-1] < 1.0:
        return ring
    q = tail[min(np.searchsorted(s, 3.0), len(tail) - 1)]
    d = -q / max(float(dnp.hypot(*q)), 1e-9)                            # out of the tunnel
    nrm = np.array([-d[1], d[0]])
    reach = (half + PORTAL_EXTEND_MAX_M + 40.0) / ky                   # roads that could matter, in degrees
    roads_m = []
    idx = _portal_roads(feats)
    near = np.flatnonzero((idx["miny"] <= p0[1] + reach) & (idx["maxy"] >= p0[1] - reach) &
                          ((idx["minx"] - p0[0]) * kx / ky <= reach) & ((p0[0] - idx["maxx"]) * kx / ky <= reach) &
                          (idx["j"] != i)) if len(idx["j"]) else ()
    for n_ in near:
        if race_only and not idx["race"][n_]:
            continue
        g = idx["parts"][n_]
        gm = (g - p0) * [kx, ky]
        a_, d_ = gm[:-1], np.diff(gm, axis=0)
        t_ = np.clip(-(a_ * d_).sum(1) / np.maximum((d_ * d_).sum(1), 1e-9), 0.0, 1.0)
        if float(dnp.hypot(*(a_ + t_[:, None] * d_).T).min()) < PORTAL_JOIN_M or not _crosses(m, gm):
            continue                        # joined here (an end at it or a T junction) / not over the tunnel
        hw = idx["hw"][n_]
        roads_m.append((gm, ((0, hw + grading.T_MAX), (1, hw + PORTAL_CLEAR_M), (2, hw + PORTAL_CLEAR_M))))

    def clear(c):
        pts = np.array([c, c + nrm * half, c - nrm * half])
        for gm, needs in roads_m:
            a, b = gm[:-1], gm[1:]
            dd = b - a
            L2 = np.maximum((dd * dd).sum(1), 1e-9)
            for k, need in needs:
                t = np.clip(((pts[k] - a) * dd).sum(1) / L2, 0.0, 1.0)
                if dnp.hypot(*(a + t[:, None] * dd - pts[k]).T).min() < need:
                    return False
        return True
    if not roads_m or clear(np.zeros(2)):
        return ring
    for ext in np.arange(1.0, PORTAL_EXTEND_MAX_M + 1e-6, 1.0):
        if clear(d * ext):
            k = max(1, int(math.ceil(ext / 4.0)))
            add = np.array([d * ext * (t / k) for t in range(1, k + 1)]) / [kx, ky] + p0
            return np.vstack([add[::-1], ring]) if at_start else np.vstack([ring, add])
    return ring


# surfaces that belong to the ground layer, not to a road decal: rock and grass are rough, mask-driven terrain
# materials (gridmap v2 draws them exactly that way), so the mod paints their ground (surface.py) instead of laying
# a smooth ribbon over it (2026-10-22)
ROCKISH = frozenset({"rock", "rocky", "bedrock"})
GRASSY = frozenset({"grass", "grass_paver"})


def surface_token(surface):
    """A surface rule value's base token: the detail after a colon and a second value after a semicolon dropped
    (`sett:pattern` -> `sett`, `sett;asphalt` -> `sett`); None for no value. surface_kind and look_of read it.
    (earthfast roadnet::surfaces::SurfaceRules.token)"""
    return _surface_rules().token(surface)


def surface_kind(cls, surface):
    """'paved', 'cobble', 'gravel' or 'dirt' from the class and the surface rule value (None if unknown).

    The value's base token decides: OSM writes the detail after a colon (`cobblestone:flattened`,
    `paving_stones:30`, `sett:pattern`) and more than one value after a semicolon, and matched whole they all fell
    through to "dirt", which is drawn with gravel's own material (LOOK) and painted DIRT: İzmir's sett streets read
    as gravel tracks (2026-10-22). Interlocking pavers have their own names in the map. A value not understood at
    all is the class's own surface, not dirt: an unknown tag must not turn a residential street into a track.
    Generic "unpaved" on a road cars use is a gravel road far more often than a dirt track (the mapped unpaved roads
    of Ontario, Finland and Estonia, 2026-11-03); a track stays dirt. (earthfast roadnet::surfaces::SurfaceRules.kind)"""
    return _surface_rules().kind(cls, surface)


_SURFACE_RULES = None


def _surface_rules():
    """earthfast.SurfaceRules of this module's surface sets and STYLE's paved flags, made once per process."""
    global _SURFACE_RULES
    got = _SURFACE_RULES
    if got is None:
        import fast
        fast.require(380, "SurfaceRules")
        got = _SURFACE_RULES = fast._ef.SurfaceRules(
            sorted(PAVED), sorted(COBBLE | COBBLE_ALIASES), sorted(GRAVEL), sorted(UNPAVED),
            {c: bool(v[1]) for c, v in STYLE.items()}, bool(STYLE["unknown"][1]))
    return got


def _surface_value(feats, i):
    """Feature i's surface value: the map's (_map_surface_value). (The regional photo's colour once filled in a road the
    map says nothing about, BNE_PHOTO_SURFACE, retired 2026-11-26: roadsurf.py's aerial verdict does that.)"""
    return _map_surface_value(feats, i)


def _map_surface_value(feats, i):
    """Feature i's surface value: OpenStreetMap's own (osm_surface, joined by way id: osmtags.py), else Overture's
    rule. Overture keeps a short list and folds OSM's compacted / fine_gravel into "unpaved" (drawn as dirt): Finland's
    compacted-gravel forest roads came out as dirt tracks (the user 2026-11-03: players asking for gravel roads)."""
    import busstations
    if busstations.PASSAGE_IDS and str(feats.ids[i]) in busstations.PASSAGE_IDS:
        return "asphalt"            # a bus station's drive lane (Hradec: the map says paving_stones for the whole yard)
    osm = osm_surface_column(feats)
    if osm is not None and i < len(osm):
        v = str(osm[i]).strip()
        if v and v.lower() not in ("nan", "none"):
            return v
    return _rule_value(feats.rules.get("surface"), i)


def merged_surface(cls, osm, own, rules):
    """Surface of a merged segment, weighted by rule lengths outside the joined way."""
    fast.require(664, "merged_surface")
    return _surface_rules().merged_surface(cls, osm, own, rules, ROCKISH, GRASSY)


def osm_surface_column(feats):
    """Joined OSM surfaces corrected for merged ways. Keep the original column when every value agrees."""
    st = getattr(feats, "__dict__", None)
    st = st if isinstance(st, dict) else {}
    if "_osm_surface_col" not in st:
        fast.require(664, "osm_surface_column")
        st["_osm_surface_col"] = _surface_rules().osm_surface_column(
            feats.attrs.get("osm_surface"), feats.attrs.get("src_record"), feats.attrs.get("class"),
            feats.rules.get("src_ways"), feats.rules.get("surface"), ROCKISH, GRASSY)
    return st["_osm_surface_col"]


# Untagged minor roads in country where the mapped ones are gravel (2026-11-03: Estonia's unclassified roads and
# tracks 100 % without a surface, Finland's unclassified 71 %, Iowa's driveways all; drawn as asphalt): a road of
# REGIONAL_CLASSES without a surface value is gravel when, in its cell and the eight around it, the roads of its class
# that have one are REGIONAL_SHARE unpaved or more by length, over REGIONAL_MIN_M of them; never in town (the
# land-cover test), never with a mapped lane count or a good smoothness (a mapper who added those looked at a paved
# road: Ontario's untagged roads are often asphalt), never tertiary and up. BNE_REGIONAL_SURFACE=off: as before.
REGIONAL_CLASSES = {"unclassified", "service", "residential", "unknown"}
REGIONAL_SHARE = 0.75
REGIONAL_MIN_M = 3000.0
# a class with less of its own: the minor classes' surfaced roads together decide, over REGIONAL_POOL_MIN_M of them
# (Estonia's unclassified roads have no surface at all, its service roads are mapped gravel; Iowa's driveways none,
# its county roads gravel)
REGIONAL_POOL_MIN_M = 1500.0
# ... and from REGIONAL_MIN_ROADS different roads or more (by name; an unnamed way on its own): the length alone let one
# mapped road decide a whole 7 km window (GitHub #834: County Road 1089's five unpaved segments made every untagged
# residential and service road round Hunt County, Texas gravel, the paved County Road 1103 too; mappers there tag the
# gravel roads and leave the paved ones untagged, so one gravel road is no sample of the rest)
REGIONAL_MIN_ROADS = 3
# a residential / unclassified / unknown road with built-up land (WorldCover) beside it at URBAN_BESIDE_M on either side
# for this share of its samples is a street of a village or subdivision, paved, whatever the gravel roads around
# (GitHub #824, Discord 2026-11-07/08 "neighborhoods turn into dirt roads"): of the mapped residential / unclassified roads
# of seven US, Canadian and Finnish places (2026-11-12 sample, ~145 km), 3 % of the unpaved and 69 % of the paved
# ones by length reach it. Service roads keep the rule (farm driveways stand in their farmyard's built-up land).
REGIONAL_BESIDE_SHARE = 0.2
REGIONAL_ON = os.environ.get("BNE_REGIONAL_SURFACE", "on") != "off"
GOOD_SMOOTHNESS = {"excellent", "good", "intermediate"}


def _regional_rows(feats):
    """(ids, classes, lengths m, unpaved, road keys) of feats' REGIONAL_CLASSES roads that have a surface value; a
    road's key is its name ("n:" + name) or, unnamed, its id. Kept on feats."""
    got = feats.__dict__.get("_regional_rows")
    if got is not None:
        return got
    fast.require(664, "regional_rows")
    classes = feats.attrs.get("class")
    vals = _map_surface_values(feats) if classes is not None else None
    ids, cl, idx, un, keys = _surface_rules().regional_rows(
        feats.ids, classes, feats.attrs.get("name"), vals, REGIONAL_CLASSES)
    lens = _lengths_all(feats)[idx] if len(idx) else np.zeros(0)
    got = feats.__dict__["_regional_rows"] = (ids, cl, np.nan_to_num(np.asarray(lens, np.float64)), un, keys)
    return got


def regional_unpaved(feats):
    """The REGIONAL_CLASSES whose surfaced roads in feats' cell and the eight around it (mapdata's _bnge_neighbours)
    are mostly unpaved (REGIONAL_*): a class by its own roads when it has REGIONAL_MIN_M of them on REGIONAL_MIN_ROADS
    roads, else (or when its unpaved ones are fewer roads than that) by the minor classes' together; the unpaved ones
    REGIONAL_MIN_ROADS roads or more either way. Each feature once. Kept on feats."""
    got = feats.__dict__.get("_regional_unpaved")
    if got is not None:
        return got
    layers = [feats]
    hook = feats.__dict__.get("_bnge_neighbours")
    if hook is not None:
        try:
            layers += [f for f in hook() if f is not None and len(f)]
        except Exception as e:          # (this cell alone)
            log.debug("regional surface: neighbours: %s: %s", type(e).__name__, e)
    fast.require(664, "regional_unpaved")
    got = frozenset(fast._ef.regional_unpaved([_regional_rows(f) for f in layers], list(REGIONAL_CLASSES),
                                              REGIONAL_SHARE, REGIONAL_MIN_M, REGIONAL_POOL_MIN_M, REGIONAL_MIN_ROADS))
    feats.__dict__["_regional_unpaved"] = got
    return got




def carriageway(cls, kind, urban, rule_width=None, oneway=False, lanes=None, link=False):
    """Paved / dirt width (m) of a road: the width rule if any, else the driving width (OpenStreetMap's lanes x the
    class's LANE_W when known, two lanes for untagged highways, else the class's) plus parking lanes (urban paved
    streets; one side on a one-way street)
    or edge strips (rural paved roads). One-way: ONEWAY_STYLE's driving width (motorways and trunks are per carriageway
    already). Highway carriageways and their ramps keep their travel lanes and shoulders in towns and on bridges too:
    a narrow mapped width does not take them. Pure (earthfast.RoadRules.carriageway; rule_width itself where it
    stands, an np.float32 kept one)."""
    w, own = _road_rules().carriageway(str(cls), kind in BUILT, bool(urban), rule_width, bool(oneway), lanes,
                                       bool(link))
    return rule_width if own else w






RAMP_JOIN_DEG = 1e-5        # (~1 m) a ramp's end this close to a road's end: they meet (_ramp_junction)


def _ramp_junction(feats):
    """Per feature: a motorway / trunk (not a ramp) one of whose ends meets both a ramp's end and another through
    motorway / trunk's (a merge or a split), in this cell. Pure; once per Features (earthfast.RoadRules.ramp_junction:
    road_specs' lane counts make it there)."""
    got = feats.__dict__.get("_ramp_junction")
    if got is not None and len(got) == len(feats):
        return got
    inp = _spec_inputs(feats)
    got = feats.__dict__["_ramp_junction"] = np.asarray(_road_rules().ramp_junction(inp["geo"], inp["cols"],
                                                                                    inp["built"]), bool)
    return got


# A motorway link mapped with more lanes than its diverge gives takes what it gives (earthfast lane_flow_cells,
# tapers::ramp_lane_rule; the road revamp's R1, 2026-11-16: the general rule in place of PR #471's I-65 Exit 76
# correction by way id and box, rampoverrides.py). On by default (it replaced a correction that was always on);
# BNE_RAMP_LANE_RULE=off: the map's count everywhere.
RAMP_LANE_RULE = os.environ.get("BNE_RAMP_LANE_RULE", "on") != "off"


def _lane_overrides(feats):
    """{feature: lanes} of the ramp lane rule (RAMP_LANE_RULE): its home cell's copy's (as lane_flow), once per
    Features; {} where no road of the layer is one the rule checks (no neighbour read)."""
    d = feats.__dict__.get("_lane_overrides")
    if d is None:
        d = {}
        if RAMP_LANE_RULE:          # (earthfast roadnet::flowhome::lane_overrides)
            import fast
            fast.require(400, "lane_overrides")
            d = fast._ef.lane_overrides(_lane_flow_rows(feats)[2],
                                        lambda: _cell_memo(feats, "_ramp_rule_home", lambda: _lane_flow_home(feats, 1)))
        feats.__dict__["_lane_overrides"] = d
    return d


def rural_motorway(spec):
    """One carriageway of a rural motorway: two lanes between shoulders (carriageway)."""
    return spec.cls == "motorway" and spec.oneway and not spec.urban and spec.kind in BUILT


def highway_shoulders(spec):
    return not spec.mountain and spec.kind in BUILT and (spec.cls == "motorway" and spec.oneway
                                  or spec.link and spec.cls in ("motorway", "trunk"))


def assumed_parking(spec):
    """Width the carriageway estimate adds for curbside parking (PR #505's European street edges take it off a
    street that has none): a town street's parking lanes, as lane_layout leaves them out."""
    parked = (spec.urban and getattr(spec, "parking", True) and spec.cls in PARKING_CLASSES
              and not (not spec.oneway and spec.cls in URBAN_ARTERIAL))
    if not parked:
        return laned_parking(spec) if WIDTH_MODEL_ON else 0.
    if not WIDTH_MODEL_ON:
        return PARKING_M if spec.oneway else 2 * PARKING_M
    # (WIDTH_TABLE: the street's width less its driving lanes, two parking lanes at most: a mapped lane count's
    # lanes first, else the class's driving width; a one-way street parks on both sides where it is wide enough)
    if spec.lanes:
        drive = spec.lanes * LANE_W.get(spec.cls, LANE_W_DEFAULT)
    else:
        drive = ONEWAY_STYLE.get(spec.cls, STYLE[spec.cls][0]) if spec.oneway else STYLE[spec.cls][0]
    return float(np.clip(float(spec.width) - drive, 0.0, 2 * PARKING_M))


def cycle_streets(feats):
    """Bool per feature: a cycleway that is a street closed to cars (STYLE's "cycleway"): its pavements mapped on it
    (OSM sidewalk both / left / right). Every other cycleway is no road (the grading's grade separations included:
    gradesep.layer_rows, where a cycle path's crossings of a motorway lifted the motorway, the drivability ratchet).
    (earthfast roadnet::columns::cycle_streets)"""
    import fast
    fast.require(379, "cycle_streets")
    return fast._ef.cycle_streets(len(feats), feats.attrs.get("class"), feats.attrs.get("osm_sidewalk"))


def _single_lane_fn(country, lon):
    """single_lane(spec) for junctions.find: a two-way road of one lane, mapped so (lanes=1) or, its lanes not mapped,
    narrower between its parking than the country's centre line takes (markings.Style.min_centre_m: as extras paints
    none): its stop lines across the whole of it."""
    import markings
    st = markings.style(country, lon)

    def single(spec):
        if spec.oneway:
            return False
        if spec.lanes:
            return int(spec.lanes) == 1
        return spec.width - parking_width(spec) < st.min_centre_m
    return single


def parking_width(spec):
    """Total width occupied by parking within the carriageway (a European street-edge profile's own, else
    assumed_parking)."""
    street = getattr(spec, "street", None)
    return assumed_parking(spec) if street is None else 2. * street.parking


def edge_margin(spec, side=None):
    """Shoulder/edge-strip metres. side is +1 left or -1 right of the geometry.

    One-way highways retain the earlier 1.5 m left / 4.5 m right shoulders;
    ramps use .875 / 2.625 m. No side requests their mean for lane_layout.
    """
    if highway_shoulders(spec):
        base = motorway_shoulder(spec)
        factor = 1. if side is None or not spec.oneway else .5 if side == (spec.dir or 1) else 1.5
        return base * factor
    if (spec.urban or spec.kind not in BUILT or spec.cls == "service" or spec.mountain
            or getattr(spec, "street", None) is not None):
        return 0.0
    return EDGE_STRIP_CLASS_M.get(spec.cls, EDGE_STRIP_M)


def driving_offset(spec):
    """Signed offset of the travel lanes from the pavement's geometric centre."""
    return (edge_margin(spec, -1) - edge_margin(spec, 1)) / 2


def motorway_shoulder(spec):
    """Mean shoulder outside the mapped travel lanes, bounded by the configured width."""
    lane = LINK_LANE_M if spec.link else LANE_W.get(spec.cls, LANE_W_DEFAULT)
    count = spec.lanes or (1 if spec.link and spec.oneway else 2)
    cap = LINK_SHOULDER_M if spec.link else SHOULDER_WIDE_M if count >= SHOULDER_WIDE_LANES else SHOULDER_M
    return float(np.clip((spec.width - count * lane) / 2, 0., cap))




def _lengths(feats):
    """Length (m, lon scaled by the cos of each feature's first latitude) of every feature's geometry, NaN for
    fewer than two points (earthfast roadnet::columns::layer_lengths)."""
    import fast
    fast.require(379, "layer_lengths")
    return fast._ef.layer_lengths(np.ascontiguousarray(feats.part_off, np.int64),
                                  np.ascontiguousarray(feats.ring_off, np.int64),
                                  np.ascontiguousarray(feats.coord_off, np.int64),
                                  np.ascontiguousarray(feats.lonlat, np.float64).reshape(-1, 2))


DUAL_CLASSES = {"motorway", "trunk", "primary", "secondary", "tertiary"}
DUAL_GAP_M = (4.0, 45.0)    # centreline to centreline of a divided road's two carriageways
DUAL_SHARE = 0.6            # this share of the shorter one runs beside the other ...
DUAL_ANGLE_DEG = 25.0       # ... parallel within this




def dual_carriageways(feats, specs, left_hand=False):
    """specs with the two carriageways of a divided road made one-way when the map says neither is (Boston St,
    Baltimore: two "primary" roads either side of a wide median, each with its own double yellow centre line, the
    user's report 2026-10-14). Two roads of one name and class running side by side DUAL_GAP_M apart over most of
    the shorter one; each runs so that the other is on its left (driving on the right) or right. Nameless one-way
    pieces (Sweden's 2+1 roads) are only kept from overlapping. Pure (earthfast.RoadRules.dual_carriageways; road_specs
    pairs its own in the same kernel)."""
    import europewalks
    if feats.attrs.get("name") is None:
        return specs
    inp = _spec_inputs(feats)
    pos = inp["pos"]
    import fast
    fast.require(381, "dual_cols")
    cols = fast._ef.dual_cols(list(specs), pos)
    d = _road_rules().dual_carriageways(inp["geo"], inp["cols"], inp["built"], cols, _spec_prm(),
                                        europewalks.enabled(), bool(left_hand))
    return fast._ef.dual_apply(list(specs), d)


URBAN_MEDIAN_M = 1.5    # m: a city's divided road (centre lines within URBAN_MEDIAN_GAP_M): a narrow concrete median,
URBAN_MEDIAN_GAP_M = 24.0   # its carriageways out to it (Boston Street, Mapillary 2026-10-17: two lanes and parking
URBAN_DUAL_MAX_W = 12.0     # each way either side of a ~1.5 m curb; we drew 6.5 m carriageways and a 4.5 m strip)


DUAL_MIN_MEDIAN_M = 0.6    # m between a divided road's carriageways at the least (a concrete barrier): the class's width
                            # overlapped them (Munich's McGraw-Graben: two 11 m carriageways 9.6 m apart, wider than its
                            # trench, their edges up its walls)
DUAL_MIN_W = 3.5            # ... but a carriageway keeps one lane


def dual_cap(gap, w, lanes=None, other=None):
    """w capped so carriageways gap m apart (centre to centre) do not overlap (DUAL_MIN_MEDIAN_M between them), the room
    shared by their lanes where both counts are known: a 2+1 road's two-lane side next to its one-lane side, not two of
    one width (the user's report 2026-11-02: two lanes' markings on a road far too narrow for them). (earthfast)"""
    return _road_rules().dual_cap(float(gap), float(w), lanes, other)






def road_specs(feats, urban_fn=None, widths=None, left_hand=False):
    """Per feature: None (left out) or (width m, surface kind). urban_fn(lat, lon) -> bool array (built-up
    land cover), None = rural everywhere; called once for every candidate's points (its cost is per
    call: 2026-10-11, one call per road made 4.4 of a physics block's 6 s). Pure given urban_fn.
    Remembered on feats (mapdata keeps decoded cells in memory: every tile of a cell asked again)."""
    return list(_road_specs_kept(feats, urban_fn, widths, left_hand))


def _road_specs_kept(feats, urban_fn=None, widths=None, left_hand=False):
    """road_specs' list itself, the one remembered on feats when it was (callers must not change it)."""
    memo = feats.__dict__.setdefault("_road_specs", {})
    import europewalks
    import franceroads
    k = _street_spec_key(urban_fn, widths, left_hand)     # (franceroads / europewalks on: their own; off: as before)
    got = memo.get(k)
    if got is None:             # (the measured widths on the specs without them: those are asked for too, _bridge_reach)
        keep = True             # (specs made while a download failed are not remembered: asked again, PR #634)
        import germanroads
        extra = (widths is not None, bool(left_hand)) + ((franceroads.VERSION,) if franceroads.ON else ()) + (
            ()) + ((europewalks.VERSION,) if europewalks.enabled() else ()) + (
            (germanroads.VERSION,) if germanroads.ON else ()) + roadsurf.layer_tags(feats)
        cid = feats.__dict__.get("_bnge_cell")
        # (the land cover's too, by this process's urban_fn: its own Surface, the same all along; a city layer's
        # specs with its parking widths were ~0.37 s of each of its road tiles after every reload, 2026-11-02)
        mk = None if cid is None else (cid, "specs", extra) if urban_fn is None else \
            (cid, "specs_urban", extra, id(getattr(urban_fn, "__self__", urban_fn)), getattr(urban_fn, "__name__", ""))
        towns = None            # (road_towns': the land cover's town per feature, made with the specs, kept with them)
        tk = ("towns", urban_fn, bool(left_hand))
        if mk is not None:      # (_FACTS_MEM: made in this process before, for another copy of the layer; the specs
            with _FACTS_LOCK:   # and their towns one entry (specs, towns), so they are kept and trimmed together)
                mem = _FACTS_MEM.get(mk)
            if mem is not None and len(mem[0]) == len(feats):
                got, towns = mem
        if got is None and urban_fn is None:    # (the land cover's are the server's own: not shared, cell_facts)
            got = _specs_from(_facts_load(feats, "specs", extra), len(feats))
        if got is None:
            import revisit
            f0 = revisit.thread_faults()
            towns = [] if widths is None and urban_fn is not None else None
            got = (_road_specs(feats, urban_fn, left_hand, towns) if widths is None else
                   _measured_widths(feats, road_specs(feats, urban_fn, None, left_hand), widths))
            clean = revisit.thread_faults() == f0
            if urban_fn is None and clean and _facts_key(feats, "specs", extra) is not None:
                # (their stored form only where it is kept)
                _facts_store(feats, "specs", extra, _specs_json(got))
            keep = clean
            if clean:
                if mk is not None:
                    with _FACTS_LOCK:
                        _FACTS_MEM[mk] = (list(got), towns)
                        while len(_FACTS_MEM) > FACTS_MEM_KEPT:
                            _FACTS_MEM.popitem(last=False)
        if keep:
            got = memo.setdefault(k, got)
            if towns is not None and len(towns) == len(feats):
                memo.setdefault(tk, towns)
    return _passage_widths(feats, list(got))


def _passage_widths(feats, specs):
    """specs with a bus station's drive lanes (busstations.PASSAGE_IDS) wide enough for a 12 m bus to turn and pass. Done
    on the way out, not inside the remembered specs: those are kept (in memory and on disk) from before the station was
    found, and a lane made 4 m once stayed 4 m (the user 2026-11-09: Vinnytsia's and Nachod's lanes too narrow)."""
    import busstations
    if not busstations.PASSAGE_IDS:
        return specs
    # (the lanes found by id, the layer's ids indexed once: every spec of the layer tested at each call, a call per
    # road_specs ask, was ~1 % of a city's road tiles, 2026-11-12)
    at = feats.__dict__.get("_ids_at")
    if at is None or at[0] != len(feats.ids):
        index = {}
        for j, f in enumerate(feats.ids):
            index.setdefault(str(f), []).append(j)
        at = feats.__dict__["_ids_at"] = (len(feats.ids), index)
    for j in sorted(j for fid in list(busstations.PASSAGE_IDS) for j in at[1].get(fid, ()) if j < len(specs)):
        sp = specs[j]
        if sp is not None and sp.cls == "service":
            kw = {}
            if sp.kind == "cobble":             # (the map's paving_stones for the whole yard: asphalt, _map_surface_value)
                kw = {"kind": "paved", "surf": "asphalt"}
            specs[j] = sp._replace(width=max(sp.width, busstations.PASSAGE_W_ONEWAY_M if sp.oneway
                                             else busstations.PASSAGE_W_TWOWAY_M), **kw)
    return specs


def road_towns(feats, urban_fn=None, left_hand=False):
    """Per feature: whether the land cover puts the road in town, road_specs' urban as its town test made it before
    the drawing's overrides (a mapped ring's way, a divided primary built up on one side only, a rural connector; and
    build_tile's rings and short ring approaches): the German junction signs' town test (designs.context). urban_fn
    None: none in town (rural everywhere, as road_specs). Made, remembered and trimmed with the specs (road_specs, one
    _FACTS_MEM entry), so known wherever they are; None only where the specs could not be kept (made while a download
    failed: designs.in_town then reads spec.urban, and revisit.fault keeps no build made then)."""
    if urban_fn is None:
        return [False] * len(feats)
    tk = ("towns", urban_fn, bool(left_hand))
    got = feats.__dict__.get("_road_specs", {}).get(tk)
    if got is None:
        road_specs(feats, urban_fn, None, left_hand)
        got = feats.__dict__.get("_road_specs", {}).get(tk)
    return None if got is None else list(got)


def _street_spec_key(urban_fn, widths, left_hand):
    import europewalks
    import franceroads

    k = (urban_fn, widths, bool(left_hand))
    if franceroads.ON:
        k += (franceroads.VERSION,)
    if europewalks.enabled():
        k += (europewalks.VERSION,)
    return k


# Lane tapers (the user, 2026-10-31: "the bridge geometry as lanes merge and split is rough"; bridgewidth.py: 54 of
# central Baltimore's 163 bridges met a road of another width): where a road goes on as one of another width (the map
# splits its ways where the lane count changes) or onto its own deck (a city street's parking lanes end at its bridge),
# what is drawn of it (markings, curbs and sidewalks, the ground's paint) runs to the width at the joint over
# TAPER_M_PER_M per metre of change instead of stepping there: half way between two ground roads, the deck's own
# width at a deck (a deck keeps its width: its parapets and collision). Only where two roads alone meet: across a
# junction the width changes as real streets' do (its curbs and crosswalks are at each road's width), and a deck that
# splits into a divided road's carriageways widened each to its own width over the other. MUTCD 3B.09's lane-shift taper is about 50 m a
# 3.6 m lane at 45 mph (L = WS).
TAPER_M_PER_M = 12.0
TAPER_M = (15.0, 90.0)          # m: a taper's length at the least and most ...
TAPER_SHARE = 0.45              # ... and at most this share of the road's length (a taper at each end)
TAPER_MIN_DW = 0.4              # m of width change that tapers
TAPER_MAX_TURN = 35.0           # degrees between two roads' directions at a joint: one going on as the other
# Speed tapers (the road revamp's R1, 2026-11-16; plan §2.3): a taper as long as the standards ask at the road's design
# speed (earthfast tapers::speed_taper_m: MUTCD's W·V·min(V/155, 0.62), at least the length that keeps the quintic
# shape's lateral acceleration at 0.5 m/s², 20-400 m; a 3.6 m lane 54 m at 30 km/h, 125 m at 70, 268 m at 120 km/h,
# against 43 m at any speed before), its width change on its own side (half at a joint of two roads, all of it at a
# deck's end), TAPER_SHARE of the road at most; the distance measured along the road, not in a straight line from the
# joint, and the width eased by the quintic smootherstep (curvature continuous at both ends); the graded core widened
# with it on every road, not only on lane sections. Off by default until reviewed in game (then on with a PLANS_FORMAT
# bump); BNE_SPEED_TAPERS=on.
SPEED_TAPERS = os.environ.get("BNE_SPEED_TAPERS", "off") == "on"
# class -> its rank for tapers::design_speed_kmh (0 motorway ... 6 service / track; any other: 5)
_SPEED_RANK = {"motorway": 0, "trunk": 1, "primary": 2, "secondary": 3, "tertiary": 4, "unclassified": 5,
               "residential": 5, "living_street": 5, "service": 6, "track": 6, "unknown": 5}


def road_tapers(feats, urban_fn=None, widths=None, left_hand=False):
    """Per feature: its tapers ((lon, lat, width at the joint m, length m), ...) (TAPER_*), with the widths of
    road_specs(feats, urban_fn, widths, left_hand); () none. Pure; remembered on feats."""
    memo = feats.__dict__.setdefault("_road_tapers", {})
    k = _street_spec_key(urban_fn, widths, left_hand)
    got = memo.get(k)
    if got is None:
        specs = road_specs(feats, urban_fn, widths, left_hand)
        got = _tapers(feats, specs)
        for i, sp in enumerate(specs):          # (a pass road's hairpins: hairpin_tapers)
            if sp is not None and sp.mountain:
                a = feats.coord_off[feats.ring_off[feats.part_off[i]]]
                b = feats.coord_off[feats.ring_off[feats.part_off[i] + 1]]
                hp = hairpin_tapers(feats.lonlat[a:b], sp.width)
                if hp:
                    got[i] = tuple(got[i] or ()) + hp
        if flares_enabled():                    # (a service way's entrance into a bigger road: entrance_flares)
            for i, fl in enumerate(entrance_flares(feats, specs, got)):
                if fl:
                    got[i] = tuple(got[i] or ()) + fl
        memo[k] = got
    return got


def _tapers(feats, specs, decks=False):
    """road_tapers' kernel (earthfast.road_tapers): the per-road rows marshalled, the joints found in Rust."""
    import fast
    fast.require(341, "road_tapers (speed tapers)")
    n = len(feats)
    out = [()] * n
    bridge = bridge_specs(feats)
    if not n:
        return out
    starts = feats.coord_off[feats.ring_off[feats.part_off[:-1]]]
    stops = feats.coord_off[feats.ring_off[feats.part_off[1:]]]
    off = np.zeros(n + 1, np.int64)
    off[1:] = np.cumsum(stops - starts)
    lonlat = np.concatenate([feats.lonlat[a:b] for a, b in zip(starts, stops)]) if off[-1] else np.zeros((0, 2))
    attrs = np.full((n, 9 if SPEED_TAPERS else 5), np.nan)
    codes, own = {}, []
    for i, sp in enumerate(specs):
        bs = bridge[i]
        if sp is None and bs is None:
            attrs[i, 1] = -1.0
            continue
        cls = (sp or bs).cls
        attrs[i, 1] = codes.setdefault(cls, len(codes))
        if SPEED_TAPERS:                        # (tapers::design_speed_kmh's inputs)
            ref = sp or bs
            attrs[i, 5] = np.nan if ref.kmh is None else float(ref.kmh)
            attrs[i, 6] = float(_SPEED_RANK.get(cls, 5))
            attrs[i, 7] = 1.0 if ref.urban else 0.0
            attrs[i, 8] = 1.0 if ref.link else 0.0
        attrs[i, 2:4] = 0.0
        if sp is not None:
            attrs[i, 0] = sp.width
        if bs is not None:
            attrs[i, 4] = bs.width
            for a0, b0, kind in level_ranges(feats, i):
                if kind != "bridge":
                    continue
                if a0 <= 1e-3:
                    attrs[i, 2] = 1.0
                if b0 >= 1 - 1e-3:
                    attrs[i, 3] = 1.0
                own.extend((i, f) for f in (a0, b0) if 1e-3 < f < 1 - 1e-3)
    rows, line_off, line_ll, s_joint = fast._ef.road_tapers(
        np.ascontiguousarray(lonlat, np.float64), off, attrs, np.asarray(own, np.float64).reshape(-1, 2),
        np.array([TAPER_M_PER_M, TAPER_M[0], TAPER_M[1], TAPER_SHARE, TAPER_MIN_DW, TAPER_MAX_TURN]
                 + ([1.0 if decks else 0.0, 1.0] if SPEED_TAPERS else [1.0] if decks else []), np.float64))
    got = {}
    for k, r in enumerate(np.asarray(rows)):
        t = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
        if SPEED_TAPERS:                        # (its stretch of the road's line: taper_widths along the road)
            # (as tuples: taper rows compare and hash like the plain ones)
            t += ((tuple(map(tuple, np.asarray(line_ll[line_off[k]:line_off[k + 1]], np.float64).tolist())),
                   float(s_joint[k])),)
        got.setdefault(int(r[0]), []).append(t)
    for i, t in got.items():
        out[i] = tuple(t)
    return _section_tapers(feats, specs, bridge, out)


def _section_tapers(feats, specs, bridge, out):
    """A lane section's (lanesections.split) one-sided auxiliary-lane tapers replace the symmetric joint widening
    (from PR #880)."""
    import lanesections
    if lanesections.PROFILE not in feats.attrs:
        return out
    joints = set()
    manual = {}
    for i in range(len(feats)):
        prof = lanesections.profile(feats, i)
        sp = specs[i] or bridge[i]
        if not prof or not prof["extra"] or sp is None:
            continue
        rows = []
        for end, span in enumerate(prof["reach"]):
            if span > 0:
                lo, la = prof["line"][0 if end == 0 else -1]
                joints.add((round(lo, 6), round(la, 6)))
                rows.append((lo, la, sp.width - prof["extra"] * (1. - prof["ends"][end]), span))
        manual[i] = tuple(rows)
    if not manual:
        return out
    return [manual.get(i, tuple(r for r in rows if (round(r[0], 6), round(r[1], 6)) not in joints))
            for i, rows in enumerate(out)]


def joint_desc(copies, fn):
    """The tapers / shifts (fn(feats)[i]: ((lon, lat, ...), ...)) of a road from its copies [(feats, i)] in the cells at
    hand, each joint's from the copy in the cell the joint lies in: that cell holds every road meeting there, a copy
    elsewhere may not and found another (a Springfield Interchange ramp's deck tapered in one cell and not in the
    next, a 0.9 m step; deckedges.py 2026-10-31). A joint whose cell is not at hand: any copy's. Pure
    (earthfast roadnet::copies::joint_desc)."""
    import fast
    fast.require(378, "joint_desc")
    cells, rows = [], []
    for f, i in copies:
        cid = f.__dict__.get("_bnge_cell")
        cells.append(cid[0] if cid else None)
        rows.append(fn(f)[i] or ())
    return fast._ef.joint_desc(cells, rows)


def _id_rows(f):
    """{road id: [rows]} of a layer, made once (kept on it)."""
    got = f.__dict__.get("_id_rows")
    if got is None:
        got = {}
        for i, fid in enumerate(f.ids.tolist()):
            got.setdefault(str(fid), []).append(i)
        f.__dict__["_id_rows"] = got
    return got


class _Copies:
    """copies_of's answer: get(road id, default) -> [(feats, i)] of every copy, in the cells' order, from each layer's
    own index (_id_rows: a dict of every road of the cells made at each call was ~0.4 s of a Manhattan tile set)."""

    def __init__(self, cells):
        self.cells = [f for f in (cells or ()) if f is not None]

    def get(self, fid, default=None):
        fid = str(fid)
        out = [(f, i) for f in self.cells for i in _id_rows(f).get(fid, ())]
        return out if out else default


def copies_of(cells):
    """{road id: [(feats, i)]} (a _Copies, read with .get): every copy of each road in cells (joint_desc)."""
    return _Copies(cells)


def deck_tapers(feats):
    """Per feature: the tapers of its deck where it meets another deck end to end at another width (both run to half
    way: _tapers' deck mode), as road_tapers. A deck kept its width at such a joint: the I-95 viaduct by the Middle
    Branch stepped 1.8 m where a 24.0 m deck went on as a 20.4 m one (deckedges.py, the user 2026-10-31). Pure;
    remembered on feats."""
    got = feats.__dict__.get("_deck_tapers")
    if got is None:
        got = feats.__dict__["_deck_tapers"] = _tapers(feats, road_specs(feats), decks=True)
    return got


def deck_width_fn(frame, cells):
    """ws_of(fid, pts (k, 2+)) -> per point the width of deck part fid (its bridge spec's, tapered where it meets
    another deck: deck_tapers of its feature in cells), or None where no taper reaches it."""
    where = copies_of(cells)

    def ws_of(fid, pts):
        got = where.get(str(fid))
        if not got:
            return None
        tp = joint_desc(got, deck_tapers)
        bs = bridge_specs(got[0][0])[got[0][1]]
        if not tp or bs is None:
            return None
        pts = np.asarray(pts, np.float64)
        la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
        return taper_widths(bs.width, tp, lo, la)
    return ws_of


def taper_widths(width, tapers, lon, lat):
    """Per point (lon, lat arrays) the drawn width of a road width m wide with these tapers (road_tapers), smoothstepped
    from the width at each joint to its own over the taper's length; None where no taper reaches any point (width
    all along). Deterministic from absolute positions: every tile draws a road alike."""
    if not tapers:
        return None
    lon, lat = np.asarray(lon, np.float64), np.asarray(lat, np.float64)
    out, hit = np.full(lon.shape, float(width)), False
    along = [t for t in tapers if len(t) > 4]   # (speed tapers: SPEED_TAPERS, along the road, quintic: in Rust)
    if along:
        import fast
        fast.require(341, "taper_widths_along")
        rows = np.array([[t[2], t[3], t[4][1], t[1]] for t in along], np.float64)
        lines = [np.asarray(t[4][0], np.float64).reshape(-1, 2) for t in along]
        off = np.zeros(len(lines) + 1, np.int64)
        off[1:] = np.cumsum([len(x) for x in lines])
        flat = np.ascontiguousarray(lon.ravel()), np.ascontiguousarray(lat.ravel())
        w, any_hit = fast._ef.taper_widths_along(float(width), rows, off, np.ascontiguousarray(np.concatenate(lines)),
                                                 *flat)
        if any_hit:
            hit = True
            out = out + (np.asarray(w).reshape(lon.shape) - float(width))
    for t in tapers:
        if len(t) > 4:
            continue
        tlon, tlat, target, span = t
        d = dnp.hypot((lon - tlon) * 111320.0 * dmath.cos(math.radians(tlat)), (lat - tlat) * 110540.0)
        near = d < span
        if span > 0 and near.any():
            hit = True
            t = np.clip(d / span, 0.0, 1.0)
            out += np.where(near, (target - width) * (1.0 - t * t * (3.0 - 2.0 * t)), 0.0)
    return out if hit else None


# Lane counts through merges and splits (the user, 2026-10-31, I-95's viaduct by the Middle Branch: "the generator
# gets very confused on what the width the bridges should be as they merge and split"): OpenStreetMap counts some
# pieces of a one-way road and not others, and a piece without a count took its class's width: a 4-lane deck (18.8 m)
# took a 1-lane ramp and went on 11.8 m wide. Where the map gives none, a one-way piece takes what flows into it at a
# merge or a road going on, or out of it at a split, or its branch's share (earthfast.lane_flow); ramps count as one,
# and where the map gives no count near it a road counts as its class's default lanes (a merge with a ramp still adds
# one: the northbound deck there, no counts at all, stepped where its ramp joined).
LANE_FLOW_CLASSES = {"motorway", "trunk", "primary", "secondary"}
LANE_FLOW_MAX = 8


def lane_flow(feats):
    """Per feature: its lane count found from the one-way roads joined to it (LANE_FLOW_*), None where none was (or the
    map gives one): its home cell's (the cell of its first point, among this cell and the eight around it), solved
    over that cell and the eight around it (_lane_flow_local). A road crossing a cell's edge had another count in each
    cell (I-95 by the Middle Branch: 4 lanes, 20.4 m, in one and the default 11.8 m in the other, a 4.3 m step where
    their tiles met; then 24.0 m against 20.4 m where the 3 x 3 round each saw another stretch of the chain). Pure
    given the cells; remembered on feats."""
    return _cell_memo(feats, "_lane_flow_home", lambda: _lane_flow_home(feats, 0))


def _lane_flow_counted(f):
    """(n,) bool: layer f's roads lane_flow's solve counts (earthfast.lane_flow_cells: a one-way sign and two points
    or more); only those can get a count, in this cell or in any other copy of them (the sign is the road's own: its
    class, subtype and one-way rule)."""
    pts, npts, attrs = _lane_flow_rows(f)
    return (attrs[:, 0] != 0.0) & (npts >= 2)


def _flow_fn(feats, inp):
    """The lane flow callable earthfast.RoadRules takes (asked when a road needs it: one with no lane count of its
    own, generated or mapped, specs.rs lane_counts): lane_flow(feats), or every road's None at once when no road that
    could be asked is counted (_lane_flow_counted: the others' flow is None whatever the cells round it hold; asking
    it read the eight cells round this one, and those round its roads' home cells, for nothing, 2026-11-11)."""
    def run():
        cols = inp["cols"]
        maybe = (_lane_flow_counted(feats) & (np.asarray(cols["over"]) < 0)
                 & ~np.isfinite(np.asarray(cols["osm_lanes"], np.float64)) & (np.asarray(cols["gen"]) < 0))
        if not maybe.any():
            return [None] * len(feats)
        return lane_flow(feats)
    return run


def _lane_flow_home(feats, which=0):
    """lane_flow (which 0) or the ramp lane rule's counts (1) per feature, each road's from its home cell's solve
    (earthfast roadnet::flowhome::lane_flow_home: only the counted roads at home elsewhere take their home cell's
    count, the others have none in any copy, the sign being the road's own; only those home cells read, 2026-11-11)."""
    import fast
    local = _lane_flow_local(feats)[which]
    me = feats.__dict__.get("_bnge_cell")
    hook = feats.__dict__.get("_bnge_neighbours")
    counted = _lane_flow_counted(feats).tolist()

    def near(away):
        try:
            return {f.__dict__["_bnge_cell"][0]: f for f in _near_layers(hook, away)
                    if f is not None and f.__dict__.get("_bnge_cell")}
        except Exception as e:          # (this cell's own)
            log.debug("lane flow: neighbours: %s: %s", type(e).__name__, e)
            return {}
    fast.require(400, "lane_flow_home")
    return fast._ef.lane_flow_home(local, counted, (lambda: _home_cells(feats)) if me is not None and hook is not None
                                   else None, me, near, feats.ids, lambda f: _lane_flow_local(f)[which])


_LANE_FLOW_DFLT = {}            # road class -> its one-way carriageway's lanes when the map gives none (_lane_flow_rows)


def _lane_flow_ids(f):
    """Layer f's road ids as UCS-4 rows (roadlanes.ucs4: lane_flow's dedup), kept on it."""
    got = f.__dict__.get("_lane_flow_ids")
    if got is None:
        import roadlanes
        got = f.__dict__["_lane_flow_ids"] = roadlanes.ucs4(f.ids)
    return got


def _lane_flow_rows(f):
    """Layer f's rows for lane_flow, made once per layer (kept on it): (first and last coordinate (n, 4: lon, lat, lon,
    lat; 0 without any), coordinate count, attrs (n, 4): one-way sign or 0, the map's lanes or nan, link, the class's
    default lanes or nan, 1 for a road the ramp lane rule checks: a motorway link with RAMP_RULE_MIN_LANES (3) or more
    mapped lanes and nothing else saying it is that wide: no mapped width (OpenStreetMap's, Overture's width rule) and
    no turn:lanes (its own, or a way's along it); tapers::ramp_lane_rule). Each cell's solve covers the 3 x 3 around
    it, so every layer's rows were made again for each of its neighbours' solves: 6 of lane_flow's 7 CPU-s in
    Manhattan's first visit, the solve itself 0.3 (2026-11-02). (earthfast roadnet::laneflow::lane_flow_rows)"""
    got = f.__dict__.get("_lane_flow_rows")
    if got is not None:
        return got
    import fast
    import railtags
    import roadlanes
    fast.require(382, "lane_flow_rows")
    a = f.attrs
    got = f.__dict__["_lane_flow_rows"] = fast._ef.lane_flow_rows(
        np.ascontiguousarray(f.part_off, np.int64), np.ascontiguousarray(f.ring_off, np.int64),
        np.ascontiguousarray(f.coord_off, np.int64), np.ascontiguousarray(f.lonlat, np.float64).reshape(-1, 2),
        a.get("class"), a.get("subtype"), list(roadlanes.generated_counts(f)), f.rules.get("oneway"),
        np.ascontiguousarray(roadlanes.links(f), bool), {c: _lane_flow_default(c) for c in LANE_FLOW_CLASSES},
        bool(RAMP_LANE_RULE), lambda: (width_table(f), _osm_widths(f, None, None)),
        [a.get("osm_" + k) for k in _TURN_LANES],
        a.get(railtags.LANE_PARTS))
    return got


def _lane_flow_default(c):
    """Class c's one-way carriageway's lanes when the map gives none (lane_layout of its default spec), remembered."""
    got = _LANE_FLOW_DFLT.get(c)
    if got is None:
        got = _LANE_FLOW_DFLT[c] = float(lane_layout(Spec(carriageway(c, "paved", False, None, True, None), "paved",
                                                          False, c, True))[1])
    return got


_TURN_LANES = ("turn_lanes", "turn_lanes_forward", "turn_lanes_backward", "turn_lanes_both_ways")


def _lane_flow_local(feats):
    """lane_flow solved over this cell and the eight around it (mapdata's _bnge_neighbours), per feature of this
    cell: earthfast.lane_flow_cells (each road id once, this cell's first). Remembered on feats."""
    got = feats.__dict__.get("_lane_flow")
    if got is not None:
        return got
    import fast
    fast.require(340, "lane_flow_cells (the ramp lane rule)")
    if not _lane_flow_counted(feats).any():
        # (the solve gives a count only to this layer's counted roads: none here, none found, whatever the cells round
        # it hold; their roads layers were read for it anyway, most of a cold first block's halo: every cell asked
        # for its decks or road specs read the eight round it, and their home cells the eight round those, 2026-11-11)
        got = feats.__dict__["_lane_flow"] = ([None] * len(feats), [None] * len(feats))
        return got
    layers = [feats]
    hook = feats.__dict__.get("_bnge_neighbours")
    if hook is not None:
        try:
            layers += [f for f in hook() if f is not None and len(f)]
        except Exception as e:          # (this cell alone)
            log.debug("lane flow: neighbours: %s: %s", type(e).__name__, e)
    rows = [_lane_flow_rows(f) for f in layers]
    ids = [_lane_flow_ids(f) for f in layers]
    got, ramp = fast._ef.lane_flow_cells(ids, [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows],
                                         float(LANE_FLOW_MAX))
    fast.require(382, "lane_flow_lists")
    got = feats.__dict__["_lane_flow"] = fast._ef.lane_flow_lists(np.ascontiguousarray(got, np.float64),
                                                                  np.ascontiguousarray(ramp, np.float64), rows[0][2])
    return got


# Lane lines through merges and splits (the user, 2026-10-31, I-95 by the Middle Branch): each piece painted its lines
# centred on its own line, so where a 4-lane road took a ramp and went on with 5 every line jumped half a lane at the
# joint. The wider piece's markings start shifted toward the ramp (earthfast.lane_shifts): its lines go on from the
# narrower one's and the added lane opens on the ramp's side, easing back to centred over SHIFT_M_PER_M per metre.
SHIFT_M_PER_M = 40.0
SHIFT_M = (40.0, 160.0)         # m of easing at the least and most ...
SHIFT_SHARE = 0.6               # ... and at most this share of the road's length
SHIFT_MIN_M = 0.5


def lane_shifts(feats, urban_fn=None, widths=None, left_hand=False):
    """Per feature: its lane-line shifts ((lon, lat, shift m + left of its geometry, length m), ...) at merges and
    splits (SHIFT_*), with the widths of road_specs(feats, urban_fn, widths, left_hand) (its deck's where it has no
    ground spec); () none. Pure; remembered on feats."""
    memo = feats.__dict__.setdefault("_lane_shifts", {})
    k = _street_spec_key(urban_fn, widths, left_hand)
    got = memo.get(k)
    if got is not None:
        return got
    import fast
    fast.require(119, "lane_shifts")
    specs = road_specs(feats, urban_fn, widths, left_hand)
    bridge = bridge_specs(feats)
    n = len(feats)
    out = [()] * n
    if n:
        starts = feats.coord_off[feats.ring_off[feats.part_off[:-1]]]
        stops = feats.coord_off[feats.ring_off[feats.part_off[1:]]]
        off = np.zeros(n + 1, np.int64)
        off[1:] = np.cumsum(stops - starts)
        if off[-1]:
            lonlat = np.concatenate([feats.lonlat[a:b] for a, b in zip(starts, stops)])
            attrs = np.zeros((n, 4))
            codes = {}
            rules = feats.rules
            for i in range(n):
                sp = specs[i] or bridge[i]
                if sp is None or not sp.oneway:
                    continue
                v = _rule_value(rules.get("oneway"), i)
                attrs[i, 0] = -1.0 if v is not None and float(v) < 0 else 1.0
                attrs[i, 1] = sp.width
                attrs[i, 2] = 1.0 if _rule_value(rules.get("subclass"), i) == "link" else 0.0
                attrs[i, 3] = codes.setdefault(sp.cls, len(codes))
            rows = np.asarray(fast._ef.lane_shifts(
                np.ascontiguousarray(lonlat, np.float64), off, attrs,
                np.array([SHIFT_M_PER_M, SHIFT_M[0], SHIFT_M[1], SHIFT_SHARE, SHIFT_MIN_M], np.float64)))
            got = {}
            for r in rows:
                got.setdefault(int(r[0]), []).append((float(r[1]), float(r[2]), float(r[3]), float(r[4])))
            for i, t in got.items():
                out[i] = tuple(t)
            for i in got:                       # (a placed end: its placement says where its lanes are there)
                sp = specs[i] or bridge[i]
                if is_placed(feats, i, sp):
                    out[i] = tuple(r for r in out[i] if not _end_shift(feats, i, sp, _nearest_end(feats, i, r[0], r[1])))
    import lanesections
    if lanesections.PROFILE in feats.attrs:
        for i in range(n):
            if lanesections.profile(feats, i):
                out[i] = ()                 # (a lane section's placement is in its line already: lanesections.split)
    memo[k] = out
    return out


def shift_at(shifts, lon, lat):
    """Per point (lon, lat arrays) the lane-line shift (m, + left) of a road with these shifts (lane_shifts), eased
    from each joint's over its length; None where none reaches any point."""
    if not shifts:
        return None
    lon, lat = np.asarray(lon, np.float64), np.asarray(lat, np.float64)
    out, hit = np.zeros(lon.shape), False
    for slon, slat, shift, span in shifts:
        d = dnp.hypot((lon - slon) * 111320.0 * dmath.cos(math.radians(slat)), (lat - slat) * 110540.0)
        near = d < span
        if span > 0 and near.any():
            hit = True
            t = np.clip(d / span, 0.0, 1.0)
            out += np.where(near, shift * (1.0 - t * t * (3.0 - 2.0 * t)), 0.0)
    return out if hit else None


# OpenStreetMap's placement=* on one-way carriageways (docs/research/2026-11-09-osm-placement-design.md): where the
# way's line runs across its lanes, "the lanes ... numbered from left to right with the leftmost lane equal to lane
# number 1", "viewed in the direction of the OSM-way" (Proposed_features/placement). Mapped where a lane is added beside
# the through lanes (an exit lane: lanes=3, placement=right_of:1); drawn centred, such a piece stood half a lane or more
# to the line's side (the A93 before Kreuz Regensburg: 2 m into the median, over the other carriageway, no barrier).
PLACEMENT_EASE_M_PER_M = 40.0       # m of easing per m the shift changes between two parts of a road (as SHIFT_M_PER_M)
PLACEMENT_EASE_M = (40.0, 160.0)    # m at the least and most ...
PLACEMENT_EASE_SHARE = 0.45         # ... and at most this share of each part's length on its side
PLACEMENT_RULES = {"right_of": 0.0, "middle_of": 0.5, "left_of": 1.0}    # lanes past k the line stands at


def _placement_lanes(v):
    try:
        n = int(float(str(v).split(";")[0]))
    except (TypeError, ValueError):
        return None
    return n if n >= 1 else None


def placement_full(tags, spec):
    """The full shift (m, to the right of the OpenStreetMap way's direction) placement=* in tags gives a one-way
    carriageway with spec: relative to the line the game draws centred, (n/2 - k + c) lanes of LANE_W, n the way's lanes
    (its own tag, else the spec's), k the tag's lane (clamped to 1..n), c 0 / 0.5 / 1 for right_of / middle_of /
    left_of; at most (width - one lane) / 2, so the line stays on the asphalt. 0.0 without one: links, two-way roads
    (their placement:forward / :backward are not read), transition, a value that does not parse."""
    if not tags or spec is None or spec.link or not spec.oneway:
        return 0.0
    value = str(tags.get("placement") or "").strip()
    rule, _, num = value.partition(":")
    if rule not in PLACEMENT_RULES:
        return 0.0
    k = _placement_lanes(num)
    n = _placement_lanes(tags.get("lanes")) or _placement_lanes(spec.lanes)
    if k is None or n is None:
        return 0.0
    k = min(k, n)
    w = LANE_W.get(spec.cls, LANE_W_DEFAULT)
    d = (n / 2.0 - k + PLACEMENT_RULES[rule]) * w
    cap = max(0.0, (float(spec.width) - w) / 2.0)
    return float(np.clip(d, -cap, cap))


PLACEMENT_SAMPLE_M = 5.0            # m at most between the points a moved line is sampled at (a sparse line's transitions)


def _against(feats, i, t):
    """Whether feature i's way (a lane-tag part's tags t) is oneway=-1: its own tag, else the way's osm_oneway (the
    single-way fallback, lane_tags, carries no oneway)."""
    v = (t or {}).get("oneway")
    if v is None:
        col = feats.attrs.get("osm_oneway")
        v = col[i] if col is not None else ""
    return str(v).strip() == "-1"


def _part_shift(feats, i, t, spec):
    """placement_full of a lane-tag part's tags t, to the right of the feature's geometry (m): the spec's one-way
    direction, against it where the way says oneway=-1 (_against)."""
    d = placement_full(t, spec)
    if d:
        d *= (spec.dir or 1) * (-1.0 if _against(feats, i, t) else 1.0)
    return d


def _end_shift(feats, i, spec, e):
    """Feature i's placement shift at its end e (0: its start, 1: its end; its first / last lane-tag part's), m left of
    its geometry (offset_polyline's sign); 0.0 unplaced or in a tunnel there (a tunnel stays on its line)."""
    if spec is None or _tunnel_end(feats, i, e):
        return 0.0
    import lanesections
    got = lanesections.end_shift(feats, i, e)
    if got is not None:
        return got                  # (a lane section's: in its line already, lanesections.split)
    parts = sorted(lane_tag_parts(feats, i), key=lambda p: (float(p[0]), float(p[1])))
    if not parts:
        return 0.0
    return -_part_shift(feats, i, (parts[-1] if e else parts[0])[3], spec)


def _nearest_end(feats, i, lon, lat):
    """0 or 1: which end of feature i's line (lon, lat) is nearer."""
    line = np.asarray(feats.parts(i)[0][0], np.float64)
    mx = 111320.0 * dmath.cos(math.radians(float(lat)))
    d = [math.hypot((p[0] - lon) * mx, (p[1] - lat) * 110540.0) for p in (line[0], line[-1])]
    return 0 if d[0] <= d[1] else 1


def _tunnel_end(feats, i, e):
    """Whether feature i's end e is in a tunnel (a tunnel range reaching it)."""
    return any(kind == "tunnel" and (a0 <= 1e-3 if e == 0 else b0 >= 1 - 1e-3) for a0, b0, kind in level_ranges(feats, i))


def _densify(xy, step=PLACEMENT_SAMPLE_M):
    """xy (k, d) with points put in so no segment is over step m in its first two columns (a straight line stays one)."""
    xy = np.asarray(xy, np.float64)
    if len(xy) < 2:
        return xy
    seg = dnp.hypot(*np.diff(xy[:, :2], axis=0).T)
    k = np.maximum(1, np.ceil(seg / step).astype(int))
    if (k == 1).all():
        return xy
    out = [xy[:1]]
    for a, b, n in zip(xy[:-1], xy[1:], k):
        t = (np.arange(1, n + 1) / n)[:, None]
        out.append(a + (b - a) * t)
    return np.concatenate(out)


def _with_tunnels(full, tunnels):
    """full [(a, b, shift)] with each tunnel range (a, b) cut out and put in at no shift, fixed: [(a, b, d, fixed)]."""
    out = []
    for a, b, d in full:
        pieces = [(a, b)]
        for t0, t1 in tunnels:
            pieces = [q for p0, p1 in pieces for q in ((p0, min(p1, t0)), (max(p0, t1), p1)) if q[1] - q[0] > 1e-9]
        out += [(p0, p1, d, False) for p0, p1 in pieces]
    out += [(t0, t1, 0.0, True) for t0, t1 in tunnels]
    return sorted(out)


def placement_shift(feats, i, lon, lat, spec, joints=()):
    """Per point (lon, lat arrays on feature i) the lateral shift (m, + left of its geometry: offset_polyline's) that
    puts its lanes where placement=* says (_part_shift per lane-tag part, lane_tag_parts), eased between parts of
    different shifts (smoothstep, PLACEMENT_EASE_*), plus its joints' ((lon, lat, span m, delta m), ...: Placement.joints)
    deltas, each smoothstepped from its whole at the joint to none span m from it as taper_widths runs a width; None
    where nothing moves it. Pure."""
    parts = lane_tag_parts(feats, i)
    if spec is None:
        return None
    full = sorted((float(a), float(b), _part_shift(feats, i, t, spec)) for a, b, _wid, t in parts or ())
    placed = any(d for _, _, d in full)
    # (a tunnel stays on its line: no shift in it, the ground eased to it on its own side)
    tunnels = [(float(a0), float(b0)) for a0, b0, kind in level_ranges(feats, i) if kind == "tunnel"] if placed else []
    full = _with_tunnels(full, tunnels) if tunnels else [(a, b, d, False) for a, b, d in full]
    joints = [j for j in joints or () if j[2] > 0 and abs(j[3]) > 1e-9]
    if not placed and not joints:
        return None
    lon, lat = np.asarray(lon, np.float64).ravel(), np.asarray(lat, np.float64).ravel()
    out = np.zeros(lon.shape)
    if placed:
        line = np.asarray(feats.parts(i)[0][0], np.float64)
        lat0 = float(np.mean(line[:, 1]))
        mx, my = 111320.0 * dmath.cos(math.radians(lat0)), 110540.0
        q = np.c_[(line[:, 0] - line[0, 0]) * mx, (line[:, 1] - line[0, 1]) * my]
        p = np.c_[(lon - line[0, 0]) * mx, (lat - line[0, 1]) * my]
        seg = np.diff(q, axis=0)
        seg_len = dnp.hypot(seg[:, 0], seg[:, 1])
        cum = np.concatenate([[0.0], np.cumsum(seg_len)])
        total = float(cum[-1])
        if total > 0.0 and len(seg):
            # each point's arc length: its nearest point on the line
            rel = p[:, None, :] - q[None, :-1, :]
            t = np.clip((rel * seg[None]).sum(2) / np.maximum(seg_len * seg_len, 1e-12)[None], 0.0, 1.0)
            dist = dnp.hypot(*(rel - t[:, :, None] * seg[None]).transpose(2, 0, 1))
            k = dist.argmin(axis=1)
            s = cum[k] + t[np.arange(len(p)), k] * seg_len[k]
            frac = s / total
            # (a point outside every part: the nearest part's; parts need not cover the whole feature)
            shift = np.array([min(full, key=lambda r: (max(r[0] - f, f - r[1], 0.0), not r[3]))[2] for f in frac])
            for (a0, b0, d0, f0), (a1, b1, d1, f1) in zip(full[:-1], full[1:]):
                if abs(d1 - d0) < 1e-9:
                    continue
                ease = float(np.clip(PLACEMENT_EASE_M_PER_M * abs(d1 - d0), *PLACEMENT_EASE_M))
                # (each side half the easing; beside a tunnel the ground side all of it)
                left = 0.0 if f0 else min(ease if f1 else ease / 2, PLACEMENT_EASE_SHARE * (b0 - a0) * total)
                right = 0.0 if f1 else min(ease if f0 else ease / 2, PLACEMENT_EASE_SHARE * (b1 - a1) * total)
                at = b0 * total
                zone = (s > at - left) & (s < at + right)
                if zone.any() and left + right > 0:
                    u = (s[zone] - (at - left)) / (left + right)
                    shift[zone] = d0 + (d1 - d0) * u * u * (3.0 - 2.0 * u)
            out -= shift
    for jlon, jlat, span, delta in joints:
        d = dnp.hypot((lon - jlon) * 111320.0 * dmath.cos(math.radians(jlat)), (lat - jlat) * 110540.0)
        t = np.clip(d / span, 0.0, 1.0)
        out += np.where(d < span, delta * (1.0 - t * t * (3.0 - 2.0 * t)), 0.0)
    return out


def is_placed(feats, i, spec):
    """Whether a part of feature i has a placement=* that moves it (placement_full). Only the rows _placement_rows
    finds a placement in are read (each road's lane tags made into dicts was ~4 % of a fresh cell's planning)."""
    return spec is not None and i in _placement_rows(feats) \
        and any(placement_full(t, spec) for _a, _b, _w, t in lane_tag_parts(feats, i))


def _placement_rows(feats):
    """The rows whose lane tags carry a placement (a filter, before placement_full; its LANE_PARTS or lane column).
    Remembered on feats."""
    got = feats.__dict__.get("_placement_rows")
    if got is None:
        import railtags
        rows = set()
        parts = feats.attrs.get(railtags.LANE_PARTS)
        for i, ps in enumerate(parts if parts is not None else ()):
            if isinstance(ps, (list, tuple)) and any(isinstance(p, (list, tuple)) and len(p) == 4 and p[3]
                                                     and p[3].get("placement") for p in ps):
                # (a list of (a, b, w, tags) parts; text where a saved copy turned the column into strings: the
                # interchange replays' fixtures)
                rows.add(i)
        col = feats.attrs.get(railtags.lane_attr("placement"))
        if col is not None:
            rows.update(i for i, v in enumerate(col) if v not in (None, ""))
        import lanesections
        col = feats.attrs.get(lanesections.PROFILE)      # (a lane section moved to its placement: its ends meet others)
        if col is not None:
            rows.update(i for i, v in enumerate(col) if v and any(abs(x) > 1e-9 for x in v.get("end_off", ())))
        got = feats.__dict__["_placement_rows"] = frozenset(rows)
    return got


def _end_key(lon, lat):
    return (int(round(float(lon) * 1e6)), int(round(float(lat) * 1e6)))


def _end_index(feats):
    """({end key: [(row, end 0 / 1)]}, [(start key, end key)] per row; None for a row of under 2 points) of the roads'
    lines as _tapers hands them to the taper kernel (keys as its: lon / lat in 1e-6 degrees). Remembered on feats."""
    got = feats.__dict__.get("_end_index")
    if got is None:
        n = len(feats)
        index, keys = {}, [None] * n
        if n:
            starts = np.asarray(feats.coord_off[feats.ring_off[feats.part_off[:-1]]], np.int64)
            stops = np.asarray(feats.coord_off[feats.ring_off[feats.part_off[1:]]], np.int64)
            rows = np.flatnonzero(stops - starts >= 2)
            # (_end_key's numbers for every row at once: round(float(v) * 1e6) is numpy's rint of the float64 product)
            ll = np.asarray(feats.lonlat, np.float64)
            a = np.rint(ll[starts[rows]] * 1e6).astype(np.int64).tolist()
            b = np.rint(ll[stops[rows] - 1] * 1e6).astype(np.int64).tolist()
            for i, ka, kb in zip(rows.tolist(), a, b):
                k = ((ka[0], ka[1]), (kb[0], kb[1]))
                keys[i] = k
                index.setdefault(k[0], []).append((i, 0))
                index.setdefault(k[1], []).append((i, 1))
        got = feats.__dict__["_end_index"] = (index, keys)
    return got


def _deck_end(feats, i, e):
    """Whether feature i's end e is on its deck (a bridge range reaching it, with a bridge spec)."""
    if bridge_specs(feats)[i] is None:
        return False
    return any(kind == "bridge" and (a0 <= 1e-3 if e == 0 else b0 >= 1 - 1e-3) for a0, b0, kind in level_ranges(feats, i))


class Placement:
    """Where placement=* moves the roads of a set of cells (placement_context): a placed carriageway's lanes where its
    tags put them (placement_shift), and at a joint where it meets one other road end to end, both roads' centres run
    to the mean of their two there (a deck's end stands: the ground runs to it) over the joint's taper (road_tapers:
    their widths run to the mean the same way, so both edges stay continuous; an unplaced exit-lane neighbour moves half
    its widening toward the added lane, its median edge where it was) or, at one width, eased about it (PLACEMENT_EASE_*).
    A junction of more roads: none (the taper kernel's rule: the width changes across it; an exit lane's end where the
    ramp leaves keeps its median edge as it is). Without a placement in the cells: nothing moves, at no cost."""

    def __init__(self, cells, urban_fn=None, widths=None, left_hand=False):
        self.cells = [f for f in (cells or ()) if f is not None and len(f)]
        self.args = (urban_fn, widths, bool(left_hand))
        self.on = any(_placement_rows(f) for f in self.cells)
        self.copies = copies_of(self.cells) if self.on else None
        self._index = None
        self._jmemo = {}            # (id(feats), row, fid) -> joints (ring asks moves and shift: each asked them again)

    def _ends(self):
        """{end key: [(feats, row, end, id)]}: every road with an end where a placed one's lies, from the joint's own
        cell where it is at hand (it holds every road meeting there: joint_desc), else from any copy (one per id)."""
        if self._index is None:
            import mapcells
            keys = set()
            for f in self.cells:
                ek = _end_index(f)[1]
                for i in _placement_rows(f):
                    if ek[i] is not None:
                        keys.update(ek[i])
            out = {}
            for k in keys:
                own, other = [], {}
                cell = str(mapcells.cell_of(k[1] / 1e6, k[0] / 1e6))
                for f in self.cells:
                    rows = _end_index(f)[0].get(k)
                    if not rows:
                        continue
                    # (whether a road: the specs without the measured widths, None where those are None: the
                    # widths only change a spec's numbers, and neighbour cells' decks asked their walls for nothing)
                    specs = _road_specs_kept(f, self.args[0], None, self.args[2])
                    bspecs, tspecs = bridge_specs(f), tunnel_specs(f)
                    cid = f.__dict__.get("_bnge_cell")
                    for j, e in rows:
                        if specs[j] is None and bspecs[j] is None and tspecs[j] is None:
                            continue            # (not a road: a tunnel's end counts, it stands)
                        r = (f, j, e, str(f.ids[j]))
                        if cid is not None and str(cid[0]) == cell:
                            own.append(r)
                        else:
                            other.setdefault(r[3], r)
                out[k] = own if own else list(other.values())
            self._index = out
        return self._index

    def _target(self, f, i, fid, spec, e, k, deck=False):
        """(delta m, ours alone) feature i's centre takes at its end e (key k; deck: its deck's end, with its bridge
        spec): the mean of its shift and the one other road's there (_end_shift), less its own; a ground end meeting a
        deck's end runs to the deck's (ours alone moves), a deck's end meeting the ground stands (None). None without
        exactly one other road."""
        others = [r for r in self._ends().get(k, ()) if r[3] != fid]
        if len(others) != 1:
            return None
        g, j, ej, _ = others[0]
        other_deck = _deck_end(g, j, ej)
        other_tunnel = _tunnel_end(g, j, ej)
        if deck and not other_deck and not other_tunnel:
            return None
        other_spec = bridge_specs(g)[j] if other_deck else road_specs(g, *self.args)[j]
        dx = _end_shift(f, i, spec, e)
        # (end to end: its left is ours; a tunnel's end shifts by none, it stands, and ours runs to it)
        dy = _end_shift(g, j, other_spec, ej) * (1.0 if e != ej else -1.0)
        alone = (other_deck and not deck) or other_tunnel
        return ((dy if alone else 0.5 * (dx + dy)) - dx, alone)

    def joints(self, f, i, fid):
        """Feature i's joint deltas ((lon, lat, span m, delta m), ...) for placement_shift, for every ring of it: its
        ground ends' (road_tapers, its road spec) and its deck's ends' (deck_tapers, its bridge spec), so its own deck's
        abutment inside a ground joint's taper eases with the ground (and the ground beside a deck joint); () none."""
        if not self.on:
            return ()
        key = (id(f), i, fid)
        got = self._jmemo.get(key)
        if got is not None:
            return got
        out = ()
        if self._may_join(f, i):        # (its specs only then: the widths measured between the walls cost)
            for deck, spec in ((False, road_specs(f, *self.args)[i]), (True, bridge_specs(f)[i])):
                if spec is not None:
                    out += self._joints(f, i, fid, spec, deck)
        self._jmemo[key] = out
        return out

    def _may_join(self, f, i):
        """_joints' first test, the same for both kinds of end: an end of feature i where a placed road's lies."""
        ends = _end_index(f)[1][i]
        if ends is None or ends[0] == ends[1]:
            return False
        index = self._ends()
        return any(k in index for k in ends)

    def _joints(self, f, i, fid, spec, deck):
        """joints' of one kind of end (deck: its deck's ends, spec its bridge spec; else its ground ends)."""
        ends = _end_index(f)[1][i]
        index = self._ends()
        if ends is None or not any(k in index for k in ends) or ends[0] == ends[1]:
            return ()
        mine = [e for e in (0, 1) if ends[e] in index and _deck_end(f, i, e) == deck and not _tunnel_end(f, i, e)]
        if not mine:
            return ()
        out, done = [], set()
        tapers = joint_desc(self.copies.get(fid, [(f, i)]),
                            deck_tapers if deck else (lambda g: road_tapers(g, *self.args)))
        for t in tapers or ():
            tlon, tlat, _w, span = t[:4]
            k = _end_key(tlon, tlat)
            e = next((e for e in mine if ends[e] == k), None)
            if e is None:
                continue                        # (its own deck's or a hairpin's taper, or no placed road there)
            done.add(k)
            got = self._target(f, i, fid, spec, e, k, deck)
            if got is not None:
                out.append((float(tlon), float(tlat), float(span), got[0]))
        a, b = f.coord_off[f.ring_off[f.part_off[i]]], f.coord_off[f.ring_off[f.part_off[i + 1]]]
        for e in mine:
            if ends[e] in done:
                continue
            got = self._target(f, i, fid, spec, e, ends[e], deck)
            if got is None or abs(got[0]) < 1e-9:
                continue
            delta, alone = got
            # one width: no taper; eased about the joint (each side half; at a deck's end ours all of it)
            ease = float(np.clip(PLACEMENT_EASE_M_PER_M * abs(delta) * (1.0 if alone else 2.0), *PLACEMENT_EASE_M))
            line = f.lonlat[a:b]
            length = float(dnp.hypot(np.diff(line[:, 0]) * 111320.0 * dmath.cos(math.radians(float(line[0, 1]))),
                                    np.diff(line[:, 1]) * 110540.0).sum())
            span = min(ease if alone else ease / 2, PLACEMENT_EASE_SHARE * length)
            p = line[-1 if e else 0]
            out.append((float(p[0]), float(p[1]), span, delta))
        return tuple(out)

    def shift(self, f, i, lon, lat, spec, fid=None):
        """placement_shift of feature i with its joints (spec: the ring's, its bridge spec on its deck); None where
        nothing moves it."""
        if not self.on or spec is None:
            return None
        fid = str(f.ids[i]) if fid is None else str(fid)
        return placement_shift(f, i, lon, lat, spec, self.joints(f, i, fid))

    def moves(self, f, i, spec, fid=None):
        """Whether anything moves feature i (a placed part or a joint's delta): its lines are then sampled densely."""
        if not self.on or spec is None:
            return False
        fid = str(f.ids[i]) if fid is None else str(fid)
        return bool(self.joints(f, i, fid)) or is_placed(f, i, spec)

    def dense(self, f, i, xy, spec, fid=None):
        """xy (k, d: metres) with points every PLACEMENT_SAMPLE_M where something moves feature i (its shift changes
        between a sparse line's vertices: a joint's taper, a part's easing), else xy itself."""
        return _densify(xy) if self.moves(f, i, spec, fid) else np.asarray(xy, np.float64)

    def ring(self, frame, f, i, ring, spec, fid=None):
        """ring (lon / lat (k, 2), a piece of feature i; spec: the piece's, its bridge spec on its deck) moved by its
        shift, in frame's metres, sampled every PLACEMENT_SAMPLE_M (dense); ring itself where nothing moves it."""
        ring = np.asarray(ring, np.float64)
        if not self.on or len(ring) < 2 or not self.moves(f, i, spec, fid):
            return ring
        e, n, _ = frame.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
        xy = _densify(np.c_[np.asarray(e, np.float64), np.asarray(n, np.float64)])
        la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        sh = self.shift(f, i, np.asarray(lo, np.float64), np.asarray(la, np.float64), spec, fid)
        if sh is None or not np.any(np.abs(sh) > 1e-9):
            return ring
        moved = offset_polyline(np.c_[xy, np.zeros(len(xy))], sh)
        la, lo, _ = frame.enu_to_geodetic(moved[:, 0], moved[:, 1], 0.0)
        return np.c_[np.asarray(lo, np.float64), np.asarray(la, np.float64)]


_PLACEMENT_LRU = []             # [(key, Placement)], newest last (placement_context)
_PLACEMENT_LRU_N = 16
_PLACEMENT_LOCK = threading.Lock()


def _callable_key(fn):
    """A key for urban_fn: a bound method by its object and function (a new bound method object at every access)."""
    if fn is None:
        return None
    return (id(getattr(fn, "__self__", None)), getattr(fn, "__func__", fn))


def clear_placements():
    """The kept Placements let go (budget.register_shed): each holds its cells' map features, so a shed that dropped
    the map data's cells kept them alive here (16 Placements, ~190 MB of a Baltimore road process after 80 geotiles,
    2026-11-26)."""
    with _PLACEMENT_LOCK:
        _PLACEMENT_LRU.clear()


def placement_context(cells, urban_fn=None, widths=None, left_hand=False):
    """The Placement of cells' roads with road_specs(feats, urban_fn, widths, left_hand)'s widths: one per tile (each
    caller moving the roads' lines by it: road tiles, grading, the traffic AI's lanes, the signs' rows, decks). The
    same cells and arguments get the same one back (the last _PLACEMENT_LRU_N kept: about 12 callers a tile each built
    its own, its end index and every road's joints again, 2026-11-09); a Placement holds its cells, so their ids stay
    theirs while it is kept."""
    cells = list(cells or ())
    key = (tuple((id(f), getattr(f, "_road_revision", 0)) for f in cells), _callable_key(urban_fn), id(widths),
           bool(left_hand))         # (_road_revision: roadlanes.invalidate, lane tags joined after a first read)
    with _PLACEMENT_LOCK:
        for k, pl in _PLACEMENT_LRU:
            if k == key:
                return pl
    pl = Placement(cells, urban_fn, widths, left_hand)
    with _PLACEMENT_LOCK:
        _PLACEMENT_LRU.append((key, pl))
        del _PLACEMENT_LRU[:-_PLACEMENT_LRU_N]
    return pl


def _spec_json(sp):
    """sp as the shared facts keep it: numpy scalars as numbers, tuples as lists, no street when it has none
    (_specs_json of the one)."""
    return _specs_json([sp])[0]


def _specs_json(specs):
    """[_spec_json(sp), or None for None] of specs (earthfast roadnet::specjson::specs_json: ~45k specs a first visit's
    four cells). Input contract (R2a): specs a list of None and roads.Spec tuples whose fields are None, exact bool /
    int / float / str, numpy scalars, tuples or europewalks.Street; anything else raises TypeError."""
    import europewalks
    import fast
    fast.require(450, "specs_json")
    return fast._ef.specs_json(specs if type(specs) is list else list(specs), Spec, europewalks.Street)


def spec_from_json(data):
    """The Spec of one stored spec (_spec_json's form); TypeError / ValueError / KeyError for a damaged one."""
    if type(data) is not dict:
        raise TypeError(f"spec_from_json: a {type(data).__name__}, not a stored spec (the road spec contract)")
    return _specs_load([data])[0]


def _specs_load(data):
    """[spec_from_json(d), or None for None] of a list of stored specs (earthfast roadnet::specjson::specs_from_json).
    Input contract (R2a): what json.loads gives (a list of None and dicts of str keys, values None, bool, int, float,
    str or lists / dicts of such); anything else raises TypeError."""
    import europewalks
    import fast
    fast.require(450, "specs_from_json")
    return fast._ef.specs_from_json(data, Spec, europewalks.Street, europewalks.Walk)


def _specs_from(data, n):
    """road_specs' list from the shared facts (_spec_json), or None."""
    if not isinstance(data, list) or len(data) != n:
        return None
    try:
        return _specs_load(data)
    except (TypeError, KeyError, ValueError):
        return None


# OpenStreetMap's sidewalk tag (osmtags.py) -> walk_sides' sides; "separate" (a footway mapped on its own beside the
# road) and "no" give none. Other values (or none) leave the class and land-cover rule.
SIDEWALK_TAG = {"both": (1, -1), "left": (1,), "right": (-1,), "no": (), "none": (), "separate": ()}




UNBUILT_SHARE = 0.5     # a feature Overture flags is_under_construction over this share of its length is not built


def unbuilt(feats, i):
    """Is feature i a road not built yet (OpenStreetMap's highway=construction / proposed: osmtags osm_highway, or
    Overture's is_under_construction flag over most of it)? Not drawn, as on the stock map views (GitHub #184). (The
    Gotthard road tunnel's second bore, highway=construction until ~2029, was built beside the real one, its portal in
    the A2's lanes: Layercake leaves construction ways out, and the join took the open tunnel's tags, 2026-10-28.)"""
    return bool(unbuilt_mask(feats)[i])


def unbuilt_mask(feats):
    """unbuilt of every feature of a layer (n,) bool, kept on it."""
    got = feats.__dict__.get("_unbuilt")
    if got is None:
        got = feats.__dict__["_unbuilt"] = _unbuilt_all(feats)
    return got


def _unbuilt_all(feats):
    """unbuilt for every feature of a layer at once (105k calls in two cells' planning, 2026-11-02): each feature's
    construction share summed over its flag rows in their order, as one at a time did."""
    n = len(feats)
    out = np.zeros(n, bool)
    col = feats.attrs.get("osm_highway")
    if col is not None:
        out |= np.isin(np.asarray([str(v) for v in col.tolist()] if hasattr(col, "tolist") else
                                  [str(v) for v in col], dtype=object), ["construction", "proposed"])
    t = feats.rules.get("flags")
    if t is not None and len(t.feature):
        vals = t.value.tolist() if hasattr(t.value, "tolist") else list(t.value)
        uc = np.fromiter(("is_under_construction" in str(v) for v in vals), bool, len(vals))
        if uc.any():
            share = np.zeros(n)
            st = np.asarray(t.start, np.float64)
            en = np.asarray(t.end, np.float64)
            for j in np.flatnonzero(uc).tolist():       # (rows in order: the same sums as before)
                i = int(t.feature[j])
                if 0 <= i < n:
                    a, b = float(st[j]), float(en[j])
                    share[i] += (b - a) if b > a else 1.0      # (no range: the whole feature)
            out |= share >= UNBUILT_SHARE
    return out




def _road_specs(feats, urban_fn, left_hand, towns=None):
    """road_specs' making (earthfast.RoadRules.road_specs: the class / rule / tag widths, the land cover's town test,
    Sweden's reading, roundabout rings, divided carriageways, rural connectors, OpenStreetMap's sidewalks and the pass
    roads, a layer at once); towns: a list that gets each feature's town by the land cover before the overrides
    (road_towns). The opt-in French and European passes here after it."""
    import europewalks
    import franceroads

    european = europewalks.enabled()
    inp = _spec_inputs(feats)
    off, rng = _raw_flat(feats)
    uf = None if urban_fn is None else (lambda la, lo: np.asarray(urban_fn(la, lo), bool))   # (one call: per-call cost)
    d = _road_rules().road_specs(inp["geo"], inp["cols"], inp["built"], off, rng, _flow_fn(feats, inp),
                                 lambda: sorted(regional_unpaved(feats)), uf, _spec_prm(), european, bool(left_hand),
                                 _width_table() if WIDTH_MODEL_ON else None)
    out = _specs_of(d, inp, _marking_states(feats))
    if towns is not None:
        towns[:] = d["towns"].tolist()
    import germanroads          # (Germany's surveyed widths, lanes and surfaces where the map has none)
    de = germanroads.adjust_specs(feats, out)
    surveyed = {i for i, (x, y) in enumerate(zip(out, de)) if x is not None and y is not None and x.width != y.width}
    out = franceroads.adjust_specs(feats, de)
    if european:
        out = _eu_street_pass(feats, out, d["frontage"], surveyed, urban_fn)
    return out


def _eu_street_pass(feats, out, fr, surveyed, urban_fn):
    """_road_specs' European pass over its specs (out: a list, changed in place and returned; earthfast
    roadnet::eustreets): each built street (europewalks.STREETS, not a link, divided, pass road or ring) with points
    whose middle point europewalks.country_for places in a supported country takes europewalks.plan's layout, with its
    mapped width (the width rule's in 1-40 m, else OpenStreetMap's in OSM_WIDTH_M unless width_rejected took it out,
    else the road's own where Germany surveyed it (surveyed) or France's rural experiment has it) and its frontage (fr:
    the spec kernel's, NaN where not asked)."""
    import europewalks
    import fast
    import franceroads
    fast.require(401, "eu_street_pass")
    return fast._ef.eu_street_pass(
        out, np.ascontiguousarray(feats.part_off, np.int64), np.ascontiguousarray(feats.ring_off, np.int64),
        np.ascontiguousarray(feats.coord_off, np.int64), np.ascontiguousarray(feats.lonlat, np.float64).reshape(-1, 2),
        feats.attrs.get("osm_junction"), sorted(RING_JUNCTIONS), sorted(BUILT), sorted(europewalks.STREETS),
        feats.attrs.get("name"), feats.attrs.get("osm_sidewalk"), np.asarray(fr, np.float64), surveyed,
        bool(franceroads.ON), feats.attrs.get("osm_width"), float(OSM_WIDTH_M[0]), float(OSM_WIDTH_M[1]),
        lambda: width_table(feats), lambda: width_rejected(feats)[1], europewalks.country_for, europewalks.plan,
        urban_fn is not None)


# The default widths of roads the map gives no width or lane count, by region, measured on the aerials
# (tools/roadscore.py: each road's visible paved width, the median over its detected stretches; ~/bnge-tests/lanes,
# 2026-11-12: 57 places, US towns and suburbs, European cities, Japan, mountain roads). Town streets: their parking
# lanes are in the width (the curbs' asphalt); one-way town streets are as wide as two-way ones (the same street, one
# lane painted, parking both sides: 5.8 m drawn, 8.2-8.6 m measured in US and European cities alike). Per class
# (town two-way, town one-way, rural two-way, rural one-way, winding rural road at most); None: the class formula
# (carriageway). A mapped lane count's width gets no parking lanes on top: lanes x LANE_W, the street's default the
# least (a 4-lane secondary in Muenster drew 17.8 m against ~14 m real). BNE_WIDTH_MODEL=off: the old formula.
WIDTH_MODEL_ON = os.environ.get("BNE_WIDTH_MODEL", "on").lower() not in ("off", "0", "false")
WIDTH_REGIONS = ("other", "US", "JP")
_N = None
# (measured, the window-weighted median visible width of the class's untagged roads, roads / places; "other" is
# Europe's: Amsterdam, Delft, Muenster, Vienna, Zurich, Paris, Munich, Cologne, Hannover, Berlin, Lyon, Bern, Graz, Brno,
# Krakow, Milan, Madrid, Ghent, Utrecht, a Bavarian village, rural NL / EE / ES; the winding widths from Klausenpass's
# primary 6.4 m (31 windows), Irohazaka's one-way trunk 6.6 m (66), Grossglockner's pass road 6.2 m (30) and the
# Happogahara primary's open stretches, ~6.5 m). Service ways measured a little wider (Europe 4.9 m, the US 4.5 m) but
# stay STYLE's: wider driveways and alleys stepped against their neighbours in the drivability ratchet (tests/drivability:
# the A5 underpass's service tunnel 1.3 -> 2.8 m, Riva del Garda's).
WIDTH_TABLE = {
    "other": {
        "residential": (_N, 7.7, 7.0, _N, _N),          # one-way 7.7 (136 / 16), rural 6.8-7.5 (11 / 8)
        "living_street": (8.4, 6.5, _N, _N, _N),        # 8.4 (18 / 6), one-way 6.4-6.8 (37 / 3)
        "tertiary": (_N, 8.3, _N, _N, 6.0),             # one-way 8.3-9.0 (11 / 6); two-way 9.6-10.2 (11 / 4: too few)
        "unclassified": (_N, _N, _N, _N, 4.5),
        "secondary": (_N, _N, _N, _N, 6.0),
        "primary": (_N, _N, _N, _N, 6.5),
        "trunk": (_N, _N, _N, _N, 6.5),
    },
    "US": {
        "residential": (9.5, 7.7, 7.2, _N, _N),         # 9.5 (244 / 17), one-way 7.7 (30 / 8), rural 7.2 (114 / 15)
        "tertiary": (10.2, 8.6, 7.0, _N, 6.0),          # 10.2 (22 / 7), one-way 8.6-8.8 (11 / 2), rural 6.9-7.1 (14 / 4)
        "unclassified": (_N, _N, _N, _N, 4.5),
        "secondary": (_N, _N, _N, _N, 6.5),
        "primary": (_N, _N, _N, _N, 7.0),
        "trunk": (_N, _N, _N, _N, 7.0),
    },
    "JP": {
        "residential": (7.0, _N, _N, _N, _N),           # (8.2-8.4, Suginami 25: the detector's least, 0.55 x ours)
        "unclassified": (7.4, _N, _N, _N, 4.5),         # 7.4 (9 / 1)
        "tertiary": (_N, _N, _N, _N, 5.5),
        "secondary": (_N, _N, _N, _N, 6.0),
        "primary": (_N, _N, _N, _N, 6.5),
        "trunk": (_N, _N, _N, _N, 6.5),
    },
}
# Winding rural roads (touge, alpine and hill roads without the hairpins of a pass road, roads.MOUNTAIN_*): a two-way
# paved rural road of at most two mapped lanes and no mapped width whose line turns WINDING_DEG_PER_KM or more a km
# (its heading read along WINDING_STEP_M chords), over WINDING_MIN_M or more, is at most its class's winding width
# (WIDTH_TABLE's fifth column; Happogahara's primary was drawn 10 m wide)
WINDING_ON = os.environ.get("BNE_WINDING_ROADS", "on").lower() not in ("off", "0", "false")
WINDING_DEG_PER_KM = 500.0
WINDING_MIN_M = 800.0
WINDING_STEP_M = 20.0
_WIDTH_TAB = None
JAPAN_BOX = (24.0, 122.9, 45.6, 146.0)      # (lat0, lon0, lat1, lon1)


def _width_table():
    """WIDTH_TABLE as the spec kernel reads it: (regions, classes, 5), NaN where the class formula stands."""
    global _WIDTH_TAB
    if _WIDTH_TAB is None:
        names = list(STYLE)
        tab = np.full((len(WIDTH_REGIONS), len(names), 5), np.nan)
        for r, reg in enumerate(WIDTH_REGIONS):
            for c, cls in enumerate(names):
                row = WIDTH_TABLE.get(reg, {}).get(cls)
                if row:
                    tab[r, c] = [np.nan if v is None else float(v) for v in row]
        _WIDTH_TAB = tab
    return _WIDTH_TAB


def default_width(cls, kind, urban, oneway=False, region="other"):
    """The width of a road with no mapped width or lane count (carriageway's class formula, or WIDTH_TABLE's measured
    default in region; not for highways and ramps, which keep carriageway's)."""
    w = carriageway(cls, kind, urban, None, oneway)
    row = WIDTH_TABLE.get(region, {}).get(cls) if WIDTH_MODEL_ON and kind in BUILT else None
    k = (1 if oneway else 0) if urban else (3 if oneway else 2)
    return float(row[k]) if row and row[k] is not None else w


def _width_regions(feats):
    """Per feature its WIDTH_REGIONS index (int64): "US" in one of the 50 states / DC (signstates, at its middle
    point: _marking_states), "JP" in Japan's box, else "other" (earthfast roadnet::regions::width_regions)."""
    n = len(feats)
    if not n:
        return np.zeros(n, np.int64)
    import fast
    fast.require(387, "width_regions")
    return fast._ef.width_regions(np.ascontiguousarray(np.asarray(_marking_states(feats)) != ''),
                                  np.ascontiguousarray(feats.part_off, np.int64),
                                  np.ascontiguousarray(feats.ring_off, np.int64),
                                  np.ascontiguousarray(feats.coord_off, np.int64),
                                  np.ascontiguousarray(feats.lonlat, np.float64).reshape(-1, 2),
                                  tuple(float(v) for v in JAPAN_BOX), WIDTH_REGIONS.index("US"),
                                  WIDTH_REGIONS.index("JP"))


_ROAD_RULES = None
_KINDS = ("paved", "cobble", "gravel", "dirt")      # (the spec kernels' kind codes)
_KIND_CODE = {k: c for c, k in enumerate(_KINDS)}
_SIDES_OF = ((1, -1), (1,), (-1,), ())               # (SIDEWALK_TAG's sides, by the kernels' code)


def _road_rules():
    """earthfast.RoadRules of this module's width constants (classes, carriageway, rings, divided roads), made once
    per process; the town / pairing / pass-road thresholds go with each call (_spec_prm)."""
    global _ROAD_RULES
    got = _ROAD_RULES
    if got is None:
        import fast
        import roadlanes
        fast.require(260, "RoadRules")      # (260: URBAN_HIGHWAY_BESIDE_M; 228: the regional gravel rule's built-up-beside test)
        names = list(STYLE)
        nan = float("nan")
        tab = np.array([[STYLE[c][0], ONEWAY_STYLE.get(c, nan), LANE_W.get(c, nan), URBAN_ARTERIAL.get(c, nan),
                         EDGE_STRIP_CLASS_M.get(c, nan), c in roadlanes.HIGHWAYS, c in PARKING_CLASSES,
                         c in DUAL_CLASSES, c in MOUNTAIN_CLASSES, c in REGIONAL_CLASSES, c in SE_GRAVEL_CLASSES,
                         c in SE_NO_STRIPS] for c in names], np.float64)
        prm = {"LANE_W_DEFAULT": LANE_W_DEFAULT, "LINK_SHOULDER_M": LINK_SHOULDER_M, "LINK_LANE_M": LINK_LANE_M,
               "SHOULDER_M": SHOULDER_M, "SHOULDER_WIDE_M": SHOULDER_WIDE_M,
               "SHOULDER_WIDE_LANES": float(SHOULDER_WIDE_LANES), "PARKING_M": PARKING_M,
               "MOTORWAY_RURAL_M": MOTORWAY_RURAL_M, "EDGE_STRIP_M": EDGE_STRIP_M, "RING_LANE_M": RING_LANE_M,
               "RING_EXTRA_LANE_M": RING_EXTRA_LANE_M, "RING_SMALL_R_M": RING_SMALL_R_M,
               "RING_SMALL_PER_M": RING_SMALL_PER_M, "RING_SMALL_MAX_M": RING_SMALL_MAX_M,
               "DUAL_MIN_MEDIAN_M": DUAL_MIN_MEDIAN_M, "DUAL_MIN_W": DUAL_MIN_W, "URBAN_MEDIAN_M": URBAN_MEDIAN_M,
               "URBAN_MEDIAN_GAP_M": URBAN_MEDIAN_GAP_M, "URBAN_DUAL_MAX_W": URBAN_DUAL_MAX_W,
               "RAMP_JOIN_DEG": RAMP_JOIN_DEG}
        got = _ROAD_RULES = fast._ef.RoadRules(names, tab, STYLE["unknown"][0], prm,
                                               [(int(k), float(v)) for k, v in sorted(LINK_M.items())])
    return got


WIDTH_REPAIR_ON = os.environ.get("BNE_WIDTH_REPAIR", "on") != "off"     # (off: every mapped width stands, as before)
WIDTH_PLATFORM_X = 1.6      # the road revamp plan's WIDTH repair (section 2.2): a mapped width wider than this times
                            # the lanes' width (a two-way road two lanes at least) and a SHOULDER_M each side is a
                            # right-of-way / platform, not the carriageway: MA Route 2, a two-lane rural trunk mapped
                            # 30.5 m and 18.3 m (100 ft / 60 ft rights-of-way) where the asphalt is about 10 m (GitHub
                            # #901). (The lower side of the plan's rule is left out: a mapped width under 0.7 x the
                            # lanes is as often a lane count too high, Avenue de Verdun at Porte d'Italie mapped 2 lanes
                            # and 3.6 m is one lane on the aerial.)


def _lane_evidence(feats):
    """(n,) int64: the most lanes the map's lane data gives each feature anywhere along it (-1: none): OSM's lanes of its
    way, the lane tags' total and count (lane_count, generated_counts), lanes:forward + backward + both_ways, and each of
    its lane parts' (LANE_PARTS: a merged highway's sections, 2 here and 4 there, give 4); a lane section split off its
    road (lanesections.split) the road's own before the split (lanesections.LANE_MAX: the split sets each section's
    count and clears its parts). Remembered on feats (earthfast roadnet::widthlanes::lane_evidence).

    Input contract (R2a): the columns are None, exact lists / tuples or 1-D numpy arrays of a number / text dtype or
    of objects that are None, bool, int, float, str or numpy scalars; generated_counts a list of such; the lane parts
    None, scalars, exact dicts or exact lists / tuples of parts, a part a list / tuple of scalars and exact dicts of
    str keys and scalar values. Anything else (subclasses, proxies, other objects) raises TypeError."""
    got = feats.__dict__.get("_lane_evidence")
    if got is not None:
        return got
    import fast
    import lanesections
    import railtags
    import roadlanes
    a = feats.attrs
    cols = [a.get(k) for k in ("osm_lanes", railtags.lane_attr("lanes"), "lane_count", lanesections.LANE_MAX)]
    dirs = [a.get(railtags.lane_attr(k)) for k in ("lanes:forward", "lanes:backward", "lanes:both_ways")]
    gen = roadlanes.generated_counts(feats)
    fast.require(404, "lane_evidence")
    # (the input contract, roadnet::pyobj::Contract: the columns None, exact lists / tuples or 1-D numpy arrays of
    # numbers, text or objects of None / bool / int / float / str / numpy scalars; the lane parts lists / tuples of
    # such and of exact dicts of str keys; anything else TypeError before a row is read)
    ev = fast._ef.lane_evidence(len(feats), cols, gen, dirs, a.get(railtags.LANE_PARTS))
    feats.__dict__["_lane_evidence"] = ev
    return ev


def width_rejected(feats):
    """(rule rows (len(rules["width"].feature),) bool, OSM (n,) bool): the mapped widths of the layer that are no
    carriageway but a right-of-way / platform (earthfast RoadRules.width_rejects: wider than WIDTH_PLATFORM_X x the
    lanes' width, two lanes at least on a two-way road, and a SHOULDER_M each side). The lanes: the most any of the
    map's lane data gives the road anywhere along it (_lane_evidence: a merged highway's widest section keeps its
    width), read from its home cell's copy where that is at hand (home_copy: every copy of a segment round its home
    decides alike, whichever lane tags its own cell joined), else its own; with none anywhere only a trunk (not a link)
    is tested, as two lanes: a motorway, a link or any other road without lane data keeps its width (one carriageway of
    a big motorway carries 5-6 lanes; a wide street has no lanes tag). A one-way carriageway keeps its width (a divided
    road's is mapped as wide as its roadway, and the pairing caps it, dual_cap). Only a width wider than the fewest
    lanes allow asks for the home copy. Never in place: the readers of a mapped width ask width_table / mapped_osm_width.
    Remembered on feats. MA Route 2's 30.5 m and 18.3 m (100 ft / 60 ft rights-of-way) on a two-lane trunk, GitHub
    #901 (earthfast roadnet::widthlanes::width_rejected).

    Input contract (R2a): feats.attrs an exact dict; its class, subtype and osm_width columns and the width rule's
    feature / value columns None, exact lists / tuples or 1-D numpy arrays of a number / text dtype or of objects
    that are None, bool, int, float, str or numpy scalars; the width rule a mapgeom.RuleTable. Anything else raises
    TypeError."""
    got = feats.__dict__.get("_width_rejected")
    if got is not None:
        return got
    n = len(feats)
    wt = feats.rules.get("width")
    nw = len(wt.feature) if wt is not None else 0
    out = (np.zeros(nw, bool), np.zeros(n, bool))
    ow = feats.attrs.get("osm_width")
    if not n or (not nw and ow is None) or not WIDTH_REPAIR_ON:
        feats.__dict__["_width_rejected"] = out
        return out
    import fast
    import mapgeom
    import roadlanes
    fast.require(404, "width_rejected")
    # (the input contract, roadnet::pyobj::Contract: the attrs an exact dict, class / subtype / osm_width and the width
    # rule's columns None, exact lists / tuples or 1-D numpy arrays of numbers, text or objects of None / bool / int /
    # float / str / numpy scalars, the width rule a mapgeom.RuleTable; anything else TypeError)
    if nw and type(wt) is not mapgeom.RuleTable:
        raise TypeError(f"width_rejected: a {type(wt).__name__} width rule (the road layer contract: RuleTable)")
    out = fast._ef.width_rejected(
        feats, n, list(STYLE), feats.attrs, lambda: _rule_cols(feats.rules.get("oneway"), n)[0],
        lambda: roadlanes.links(feats), _road_rules, wt if nw else None, nw, ow,
        lambda: _osm_values(feats, "width", None, None), float(WIDTH_PLATFORM_X), _lane_evidence, home_copy)
    feats.__dict__["_width_rejected"] = out
    return out


def width_table(feats):
    """The layer's width rule table without the rows width_rejected takes out (the table itself where none).
    Remembered on feats."""
    got = feats.__dict__.get("_width_table")
    if got is not None:
        return got
    wt = feats.rules.get("width")
    if wt is not None and len(wt.feature):
        bad = width_rejected(feats)[0]
        if bad.any():
            import mapgeom
            keep = ~bad
            wt = mapgeom.RuleTable(np.asarray(wt.feature)[keep], np.asarray(wt.value)[keep],
                                   np.asarray(wt.start)[keep], np.asarray(wt.end)[keep])
    feats.__dict__["_width_table"] = wt
    return wt


def mapped_rule_width(feats, i):
    """_rule_value of the width rule of feature i, width_rejected's rows left out."""
    return _rule_value(width_table(feats), i)


def mapped_osm_width(feats, i, lo=None, hi=None):
    """_osm(feats, "width", i, lo, hi), None where width_rejected took it out."""
    if feats.attrs.get("osm_width") is not None and bool(width_rejected(feats)[1][i]):
        return None
    return _osm(feats, "width", i, lo, hi)


def _osm_widths(feats, lo, hi):
    """_osm_values(feats, "width", lo, hi) with width_rejected's taken out (NaN)."""
    v = _osm_values(feats, "width", lo, hi)
    if feats.attrs.get("osm_width") is not None and len(v):
        v = v.copy()
        v[width_rejected(feats)[1][:len(v)]] = np.nan
    return v


def _spec_prm():
    """The spec kernels' thresholds, read at each call (tests change them)."""
    import lanegraph
    return {"MIN_PART": MIN_PART, "URBAN_SAMPLE_M": URBAN_SAMPLE_M, "URBAN_SHARE": URBAN_SHARE,
            "URBAN_BESIDE_M": URBAN_BESIDE_M, "URBAN_HIGHWAY_BESIDE_M": URBAN_HIGHWAY_BESIDE_M,
            "URBAN_BESIDE_SHARE": URBAN_BESIDE_SHARE,
            "URBAN_BOTH_SHARE": URBAN_BOTH_SHARE, "DUAL_GAP_M0": DUAL_GAP_M[0], "DUAL_GAP_M1": DUAL_GAP_M[1],
            "STREET_DUAL_OVERLAP": float(lanegraph.MODE == "surface"),
            "DUAL_SHARE": DUAL_SHARE, "DUAL_COS": dmath.cos(math.radians(DUAL_ANGLE_DEG)),
            "MOUNTAIN_ON": float(MOUNTAIN_ON), "MOUNTAIN_SWITCHBACKS": float(MOUNTAIN_SWITCHBACKS),
            "MOUNTAIN_SPAN_M": MOUNTAIN_SPAN_M, "MOUNTAIN_TURN_DEG": MOUNTAIN_TURN_DEG,
            "MOUNTAIN_ROAD_M": MOUNTAIN_ROAD_M, "MOUNTAIN_MAX_LANES": float(MOUNTAIN_MAX_LANES),
            "SE_TOWN_MAX_KMH": SE_TOWN_MAX_KMH, "EDGE_M": SPEC_EDGE_M, "REGIONAL_BESIDE_SHARE": REGIONAL_BESIDE_SHARE,
            "WINDING_ON": float(WINDING_ON), "WINDING_DEG_PER_KM": WINDING_DEG_PER_KM, "WINDING_MIN_M": WINDING_MIN_M,
            "WINDING_STEP_M": WINDING_STEP_M}


SPEC_EDGE_M = 9.0       # m beside a European street where its frontage is read (europewalks.plan's frontage)


def _rule_cols(table, n):
    """(has (n,) bool, value (n,) float64: NaN without) of a rule table's value covering the most of each feature
    (_rule_value, float() of it; earthfast roadnet::columns::rule_cols)."""
    import fast
    fast.require(379, "rule_cols")
    return fast._ef.rule_cols(table, int(n))


def _osm_values(feats, name, lo, hi):
    """_osm of every feature (NaN for None; earthfast roadnet::columns::osm_values)."""
    import fast
    fast.require(379, "osm_values")
    return fast._ef.osm_values(feats.attrs.get("osm_" + name), len(feats), None if lo is None else float(lo),
                               None if hi is None else float(hi))


def _map_surface_values(feats):
    """_map_surface_value of every feature (None, a str or the rule's np.str_), kept on feats
    (earthfast roadnet::surfaces::map_surface_values)."""
    got = feats.__dict__.get("_map_surface_values")
    if got is not None:
        return got
    import fast
    fast.require(380, "map_surface_values")
    out = fast._ef.map_surface_values(len(feats), osm_surface_column(feats), feats.rules.get("surface"))
    feats.__dict__["_map_surface_values"] = out
    return out


def _lengths_all(feats):
    """_lengths of every feature, kept on feats."""
    got = feats.__dict__.get("_lengths_all")
    if got is None:
        got = feats.__dict__["_lengths_all"] = _lengths(feats)
    return got


def _raw_flat(feats):
    """(off (n + 1,), ranges (m, 2)) of every feature's raw_level_ranges, and their kinds (m,): _ranges_flat of
    _raw_all, kept on feats."""
    got = feats.__dict__.get("_raw_flat")
    if got is None:
        off, rng, kinds = _ranges_flat(_raw_all(feats))
        got = feats.__dict__["_raw_flat"] = (off, rng)
        feats.__dict__["_raw_flat_kinds"] = kinds
    return got


def _spec_inputs(feats):
    """A layer's columns as the spec kernels read them (earthfast.RoadRules): geometry, class codes, the rules' and
    OpenStreetMap's values, lane evidence, surface kinds (surface_kind of each class and surface value), the sidewalk
    tag, Sweden's and the European tests; kept on feats."""
    st = feats.__dict__
    got = st.get("_spec_inputs")
    if got is not None:
        return got
    import europewalks
    import roadlanes
    import sweden
    n = len(feats)
    a, rules = feats.attrs, feats.rules
    names = list(STYLE)
    pos = {c: k for k, c in enumerate(names)}
    cls_s = [str(v) for v in a["class"].tolist()] if "class" in a else ["unknown"] * n
    cr = rules.get("connectors")
    import fast
    fast.require(379, "spec_columns")
    sc = fast._ef.spec_columns(n, names, np.ascontiguousarray(unbuilt_mask(feats), bool), a.get("class"),
                               a.get("subtype"), a.get("osm_junction"), a.get("osm_smoothness"), a.get("name"),
                               a.get("osm_sidewalk"), None if cr is None or not len(cr.feature) else
                               np.ascontiguousarray(cr.feature, np.int64))
    cls, elig, ring = sc["cls"], sc["elig_pre"], sc["ring"]
    has_w, wv = _rule_cols(width_table(feats), n)
    has_ow, owv = _rule_cols(rules.get("oneway"), n)
    has_k, kv = _rule_cols(rules.get("max_speed_kmh"), n)
    osm_lanes = _osm_values(feats, "lanes", *OSM_LANES)
    ncon = sc["ncon"]
    over = np.full(n, -1, np.int64)
    for i, v in _lane_overrides(feats).items():
        over[i] = int(v)
    gen = np.fromiter((-1 if c is None else int(c) for c in roadlanes.generated_counts(feats)), np.int64, n)
    radius = np.full(n, np.nan)
    for i in np.flatnonzero(ring & elig).tolist():
        r = ring_radius(feats, i)
        if r is not None:
            radius[i] = r
    # surfaces: the map's value, its kind by
    # surface_kind and its token by surface_token, each pair worked out once
    vals = list(_map_surface_values(feats))
    good = sc["good"]
    name = sc["name"]
    # the aerial's verdict on an untagged minor road (roadsurf.py; this run's, made by an earlier one): unpaved -> gravel
    # (a track stays dirt), paved -> its class's paved (a track asphalt), the regional rule not asked for either; the
    # kinds (surface_kind) and tokens (surface_token) of the values, the regional rule's candidates (earthfast
    # roadnet::surfaces)
    sf = _surface_rules().spec_surfaces(cls_s, vals, sorted(roadsurf.layer_verdicts(feats).items()),
                                        int(roadsurf.UNPAVED), osm_lanes, good, REGIONAL_ON, sorted(REGIONAL_CLASSES))
    skind, stok, reg_pre = sf["skind"], sf["stok"], sf["reg_pre"]
    po, ro, co = (np.ascontiguousarray(x, np.int64) for x in (feats.part_off, feats.ring_off, feats.coord_off))
    ll = np.ascontiguousarray(feats.lonlat, np.float64).reshape(-1, 2)
    eu = np.zeros(n, bool)
    if europewalks.enabled():       # (a tertiary road in a supported European territory at its middle point)
        eu = np.fromiter((c is not None for c in europewalks.road_countries(feats, cls == pos.get("tertiary", -2))),
                         bool, n)
    sides = sc["sides"]
    elig = sc["elig"]               # (a cycleway is a street only with its pavements mapped on it: STYLE's "cycleway")
    se = np.zeros(n, bool)
    if n:
        first = ll[co[ro[po[:-1]]]]
        se = np.asarray(sweden.contains(first[:, 0], first[:, 1]), bool)
    se_tag, se_kind, se_tok, tokens = _surface_rules().sweden_surfaces(cls_s, se, osm_surface_column(feats), sf["tokens"])
    aisle = fast._ef.aisles(se, rules.get("subclass"))
    cols = {"cls": cls, "elig": elig, "has_w": has_w, "wv": wv, "osm_w": _osm_widths(feats, *OSM_WIDTH_M),
            "osm_lanes": osm_lanes, "osm_ms": _osm_values(feats, "maxspeed", 5.0, 200.0), "has_ow": has_ow,
            "owv": owv, "has_k": has_k, "kv": kv, "ncon": ncon, "lens": np.asarray(_lengths_all(feats), np.float64),
            "over": over, "gen": gen, "ring": ring, "radius": radius, "link": np.asarray(roadlanes.links(feats), bool),
            "skind": skind, "stok": stok, "reg_pre": reg_pre, "name": name, "eu_country": eu, "sides": sides,
            "sweden": se, "se_tag": se_tag, "se_kind": se_kind, "se_tok": se_tok, "aisle": aisle,
            "region": _width_regions(feats)}
    got = {"geo": (ll, co, ro, po), "cols": cols, "built": [k in BUILT for k in _KINDS], "names": names, "pos": pos,
           "tokens": tokens}
    st["_spec_inputs"] = got
    return got


def _specs_of(d, inp, states):
    """The Spec of each feature from the kernels' columns (d) and the layer's states (_marking_states)
    (earthfast roadnet::assembly::specs_of)."""
    import fast
    fast.require(381, "specs_of")
    return fast._ef.specs_of(d, inp["names"], inp["tokens"], states, Spec)


# Mountain pass roads (the user, 2026-10-31: the Stelvio Pass; its aerial: 6.1 m of asphalt between edge lines, no
# centre line, a dry-stone retaining wall right at the uphill edge and a stone parapet along the valley's; drawn 8 m
# wide with a centre line on a 20-24 m graded bench, the walls and the parapets set back off the road or missing). A
# rural road whose line has MOUNTAIN_SWITCHBACKS switchbacks or more (MOUNTAIN_TURN_DEG of turn within 2 x
# MOUNTAIN_SPAN_M: earthfast.tight_bends), no mapped width and no more than MOUNTAIN_MAX_LANES mapped lanes is
# MOUNTAIN_ROAD_M wide, without edge strips
# or a centre line, and the grading keeps no verge beside it (grading.shoulder). Its whole line counts: the map's road
# is one feature over the pass, the same in every cell.
MOUNTAIN_CLASSES = {"secondary", "tertiary", "unclassified"}
MOUNTAIN_SWITCHBACKS = 3
MOUNTAIN_SPAN_M = 20.0
MOUNTAIN_TURN_DEG = 150.0
MOUNTAIN_ROAD_M = 6.0
MOUNTAIN_MAX_LANES = 2     # a mapped lanes=2 is any two-way road's count, not a width: the Stelvio's own way got it
                           # with the per-way lane tags (2026-11-04), and the pass was 7.1 m again with a centre line,
                           # a 20 m bench and walls standing between its hairpin legs (the user, 2026-11-05)
MOUNTAIN_ON = os.environ.get("BNE_MOUNTAIN_ROADS", "on") != "off"


def switchbacks(lonlat):
    """How many switchbacks a lon/lat polyline (k, 2) has (MOUNTAIN_*; earthfast)."""
    ll = np.ascontiguousarray(np.asarray(lonlat, np.float64)[:, :2])
    return int(_road_rules().switchbacks(ll, MOUNTAIN_SPAN_M, MOUNTAIN_TURN_DEG))


# A pass road's hairpins are widened (the Stelvio's aerial: ~6 m legs, 10-12 m round each hairpin, the turning cars'
# swept path; the AI cut the inside of a 6 m hairpin onto the island's parapet, 2026-11-01): HAIRPIN_WIDEN_M more at
# each hairpin's apex (the middle of its run of MOUNTAIN_TURN_DEG turns), fading out over HAIRPIN_SPAN_M from it, as a
# taper of the road (road_tapers: its paint, markings, the grading's pads and parapets follow).
HAIRPIN_WIDEN_M = 4.0
HAIRPIN_SPAN_M = 22.0


def hairpin_apexes(lonlat):
    """The (lon, lat) of each hairpin's apex on a lon/lat polyline (k, 2): the middle point of each run of points in a
    MOUNTAIN_TURN_DEG turn within 2 x MOUNTAIN_SPAN_M (earthfast.tight_bends)."""
    ll = np.asarray(lonlat, np.float64)
    if len(ll) < 3:
        return []
    kx = 111320.0 * dmath.cos(math.radians(float(ll[:, 1].mean())))
    xy = np.c_[(ll[:, 0] - ll[0, 0]) * kx, (ll[:, 1] - ll[0, 1]) * 111320.0]
    return [(float(ll[k, 0]), float(ll[k, 1])) for k in hairpin_apex_rows(xy)]


def hairpin_apex_rows(xy):
    """hairpin_apexes on a polyline xy (k, 2) in metres: the index of each apex's point."""
    import fast
    fast.require(42, "tight_bends")
    xy = np.ascontiguousarray(np.asarray(xy, np.float64)[:, :2])
    if len(xy) < 3:
        return []
    m = np.asarray(fast._ef.tight_bends(xy, MOUNTAIN_SPAN_M, MOUNTAIN_TURN_DEG), bool)
    out, i = [], 0
    while i < len(m):
        if not m[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(m) and m[j + 1]:
            j += 1
        out.append((i + j) // 2)
        i = j + 1
    return out


def hairpin_tapers(lonlat, width):
    """The tapers (as road_tapers': (lon, lat, width there, length)) of a pass road's hairpins (HAIRPIN_*)."""
    return tuple((lo, la, float(width) + HAIRPIN_WIDEN_M, HAIRPIN_SPAN_M) for lo, la in hairpin_apexes(lonlat))


# Entrance flares (the user's screenshot, 2026-11-10: the gas station on CA-76 at Pala CA, ~33.3643, -117.0870, sits
# behind a ribbon the width of one car): a lot's or a station's entrance is mapped as highway=service (often
# service=driveway / parking_aisle) and drawn at STYLE's flat 4 m (3.5 one-way), while a real entrance opens into its
# junction (driveway design guides: ~7-9 m throats where trucks or two-way traffic turn in). Where an asphalt service
# way's end lies on a road of a bigger class (FLARE_CLASSES; a vertex of that road counts: a through road is not
# always split at the joint), the service way runs to FLARE_THROAT_M at the joint over FLARE_SPAN_M, as a taper of
# the road (road_tapers, like a pass road's hairpins: its paint, markings, curbs and edge decals follow,
# taper_widths); FLARE_LOT_THROAT_M where it serves a mapped lot (its subclass parking_aisle, or an aisle way on one
# of its ends: these serve two-way entry). A mapped width stands (no flare: an explicit mapped width always wins); none between two
# service ways, none on a way with a bridge part, none into a curbed street (a joined road with sidewalks: its curb
# returns and crosswalks own the mouth, junctions.py), and the throat never exceeds the joined road's own
# carriageway (the mouth stays within the junction's footprint, off the joined road's lanes) nor flares a way
# already that wide (TAPER_MIN_DW). An end the taper kernel already tapers (one road going on as another) keeps
# that taper. BNE_ENTRANCE_FLARES=on turns them on (off by default until they are checked in game); a build switch
# (revisit.code_key / switches_key): every tile, skin and plan built without them keeps its key.
FLARE_THROAT_M = 6.5
FLARE_LOT_THROAT_M = 7.5
FLARE_SPAN_M = 15.0
# motorways left out: a service way on a motorway's own line is a mapping error, not an entrance
FLARE_CLASSES = {"trunk", "primary", "secondary", "tertiary", "residential", "living_street", "unclassified",
                 "unknown"}


def flares_enabled():
    return os.environ.get("BNE_ENTRANCE_FLARES", "off").lower() in {"1", "on", "true"}


def _flare_joins(feats, specs):
    """{vertex key (1e-6 degrees, _end_key's) of a road of FLARE_CLASSES: (the widest such carriageway there m,
    whether any has sidewalks there)}: every vertex, not only ends (junctions.py reads nodes the same way; a
    through road is not always split at a driveway's joint). One numpy pass over the qualifying roads' vertices."""
    co, ro, po = feats.coord_off, feats.ring_off, feats.part_off
    spans, w, walks = [], [], []
    for j, sp in enumerate(specs):
        if sp is None or sp.cls not in FLARE_CLASSES:
            continue
        a, b = int(co[ro[po[j]]]), int(co[ro[po[j + 1]]])
        if b > a:
            spans.append((a, b))
            w.append(float(sp.width))
            walks.append(has_sidewalks(sp))
    if not spans:
        return {}
    counts = np.array([b - a for a, b in spans])
    keys = np.round(np.concatenate([feats.lonlat[a:b] for a, b in spans]) * 1e6).astype(np.int64)
    uniq, first, inv = np.unique(keys[:, 0] * 4294967296 + keys[:, 1],                  # (lon, lat < 2^28: one int)
                                 return_index=True, return_inverse=True)
    wmax = np.zeros(len(uniq))
    np.maximum.at(wmax, inv, np.repeat(np.asarray(w), counts))
    wk = np.zeros(len(uniq), bool)
    np.logical_or.at(wk, inv, np.repeat(np.asarray(walks, bool), counts))
    return {(int(k[0]), int(k[1])): (float(wmax[i]), bool(wk[i]))
            for i, k in enumerate(keys[first].tolist())}


def entrance_flares(feats, specs, tapers=None):
    """Per feature: the entrance-flare tapers of its service ways ((lon, lat, width there m, length m), as
    road_tapers'; () none), by FLARE_*. specs: road_specs'; tapers: the features' tapers so far (the kernel's and
    the hairpins': an end among them keeps its taper). Pure."""
    out = [()] * len(feats)
    if not any(sp is not None and sp.cls == "service" for sp in specs):
        return out
    rules = feats.rules
    sub = rules.get("subclass")
    bridges = bridge_specs(feats)
    _, keys = _end_index(feats)
    joins = aisle_keys = lens = None
    for i, sp in enumerate(specs):
        if sp is None or sp.cls != "service" or sp.kind != "paved" or keys[i] is None or bridges[i] is not None:
            continue                            # (asphalt only: a cobble way is drawn as fixed-width strips)
        if joins is None:
            joins = _flare_joins(feats, specs)
            if not joins:
                return out
        ends = [k for k in dict.fromkeys(keys[i]) if k in joins]    # (a loop's two ends are one joint)
        if not ends:
            continue
        if mapped_rule_width(feats, i) is not None or mapped_osm_width(feats, i, *OSM_WIDTH_M) is not None:
            continue                            # (a mapped width stands)
        if aisle_keys is None:
            aisle_keys = set()
            for j, s2 in enumerate(specs):
                if (s2 is not None and s2.cls == "service" and keys[j] is not None
                        and _rule_value(sub, j) == "parking_aisle"):
                    aisle_keys.update(keys[j])
        lot = _rule_value(sub, i) == "parking_aisle" or any(k in aisle_keys for k in keys[i])
        done = {_end_key(t[0], t[1]) for t in (tapers[i] if tapers is not None else ()) or ()}
        got = []
        for k in ends:
            if k in done:
                continue                        # (one road going on as another: the kernel's taper stands)
            w2, walks = joins[k]
            if walks:
                continue                        # (a curbed street: its curb returns and crosswalks own the mouth)
            throat = min(FLARE_LOT_THROAT_M if lot else FLARE_THROAT_M, w2)
            if throat - sp.width < TAPER_MIN_DW:
                continue
            if lens is None:
                lens = _lengths(feats)
            length = float(lens[i])
            if not math.isfinite(length):
                continue
            span = min(FLARE_SPAN_M, TAPER_SHARE * length)      # (both ends flared never overlap: TAPER_SHARE < 0.5)
            if span < 1.0:
                continue
            got.append((k[0] / 1e6, k[1] / 1e6, float(throat), float(span)))
        if got:
            out[i] = tuple(got)
    return out


SE_TOWN_MAX_KMH = 70.0      # Trafikförordningen 3 kap. 17 §: 50 km/h in a built-up area, 70 outside; so a road of 70 or
                            # more is no town street, whatever stands beside it (a 100 km/h primary read as town)
# Rural roads with no surface in the map: gravel where the tagged ones mostly are. km paved / unpaved of the tagged ones
# in seven samples of 8 km round, Boras to Norrbotten, OpenStreetMap through Overture, 2026-11-02: unclassified 97 / 748,
# service 40 / 121; tertiary (264 / 81) and residential stay paved. "unknown" is TomTom's through Overture, in no
# OpenStreetMap at all: 100 km within 25 km of Boras, forest roads drawn as 7 m of asphalt
SE_GRAVEL_CLASSES = {"unclassified", "service", "unknown"}
SE_NO_STRIPS = {"residential", "living_street", "unclassified", "service", "unknown"}   # no paved edge strips






# Roundabouts (OpenStreetMap junction=roundabout / circular: osmtags osm_junction): the circulatory roadway as wide as
# the design guides make it, not a one-way street's lane (3.5-4 m: cars clipped the central island's curb). FHWA /
# NCHRP Report 672 (Roundabouts: An Informational Guide, 2nd ed., 6.4.5 / 6.5.5): single-lane 16-20 ft (4.9-6.1 m),
# two-lane 29-32 ft (8.8-9.8 m). No parking lanes or inferred sidewalks on the ring (urban False; mapped sidewalks
# stay). (cody196's PR #363 took 9 m a lane: twice the guides.)
RING_LANE_M = 5.5               # m: a single-lane ring
RING_EXTRA_LANE_M = 4.3         # m per further circulating lane
RING_JUNCTIONS = ("roundabout", "circular")


RING_SMALL_R_M = 20.0           # m: a centreline radius under this widens the ring (plan 038) ...
RING_SMALL_PER_M = 0.1          # ... by this much per m under it (a lorry's swept path needs the room on a small circle:
RING_SMALL_MAX_M = 1.0          # NCHRP 672 6.4.5 gives 4.9-6.1 m for a 30-50 m circle, wider below; Nachod's 23 m ring
                                # is 6.3 m on the photo, 5.5 m before), at most this much


def ring_width(lanes, radius=None):
    """The circulatory roadway's width for its lane count (None: one) and, where known, its centreline radius (m)."""
    return _road_rules().ring_width(lanes, radius)


def ring_radius(feats, i):
    """The radius (m) of the circle roundabout ring feature i's points lie on (a least-squares fit; None where it is no circle: a
    short arc, a fit off by more than 15 % of its radius, a radius outside 3-80 m; earthfast roadnet::rings)."""
    import roundabouts
    parts = feats.parts(i) if roundabouts.enabled() else None
    if not parts or not len(parts[0]):
        return None
    import fast
    fast.require(386, "ring_radius")
    return fast._ef.ring_radius(np.ascontiguousarray(np.asarray(parts[0][0], np.float64)[:, :2]))


def is_ring(feats, i):
    """Is feature i a mapped roundabout ring (osmtags osm_junction)?"""
    col = feats.attrs.get("osm_junction")
    return col is not None and str(col[i]) in RING_JUNCTIONS




def _measure_many(feats, widths, asks):
    """The roads asks [(feature, want)] of feats measured ahead in one pass (roadwidth.RoadWidths.measure_many: want 1
    the width, 2 the wall clearance, 3 both) where widths is a RoadWidths' get; nothing otherwise (each road's own
    call measures it)."""
    many = getattr(getattr(widths, "__self__", None), "measure_many", None)
    if many is None or len(asks) < 2:
        return
    part_off, ring_off, coord_off, ids, ll = feats.part_off, feats.ring_off, feats.coord_off, feats.ids, feats.lonlat
    todo = []
    for j, want in asks:
        a, b = coord_off[ring_off[part_off[j]]], coord_off[ring_off[part_off[j + 1]]]
        if b > a:
            todo.append((str(ids[j]), ll[a:b], want))
    many(todo)


def _measured_widths(feats, specs, widths):
    """specs with the widths measured between the buildings (roadwidth.py: widths(id, lonlat) -> (carriageway m,
    sidewalk m) or None) where the map gives none. Pure given widths."""
    import europewalks

    rules = feats.rules
    tags = feats.attrs.get("osm_sidewalk")
    frontage = getattr(getattr(widths, "__self__", None), "frontage", None)
    out = list(specs)
    measured = []           # (feature, a laned street: _laned_walled's) of the roads measured between their walls
    for j, sp in enumerate(out):
        if sp is not None and sp.street is not None and sp.street.village:
            sidewalk = str(tags[j]).strip().lower() if tags is not None else ""
            if frontage is not None and SIDEWALK_TAG.get(sidewalk) != ():
                a = feats.coord_off[feats.ring_off[feats.part_off[j]]]
                b = feats.coord_off[feats.ring_off[feats.part_off[j + 1]]]
                ll = feats.lonlat[a:b]
                if len(ll) >= 2:
                    country = europewalks.country_for(*ll[len(ll) // 2])
                    if country in {"FR", "RO"}:
                        houses = frontage(ll, sp.width)
                        if houses is not None:
                            left, right = europewalks.village_walks(sp, country, sidewalk, buildings=houses)
                            edge = sp.street._replace(left=left, right=right)
                            out[j] = europewalks.finish_width(sp._replace(street=edge), sp.width)
            continue
        if sp is None or sp.kind not in BUILT or sp.cls not in SIDEWALK_CLASSES or sp.cls in MEASURE_SKIP:
            continue
        if mapped_rule_width(feats, j) is not None or not sp.parking:
            continue
        if sp.median:       # one carriageway of a divided road: the width between the buildings is both of them
            continue        # and the median (each took all of it, one wide road over Boston Street's median)
        if is_ring(feats, j):
            continue        # (a roundabout: _rings' circulatory width; the buildings stand round the whole circle)
        import germanroads
        if mapped_osm_width(feats, j, *OSM_WIDTH_M) is not None:
            continue        # (OpenStreetMap's own width)
        if sp.lanes and not germanroads.gave_lanes(feats, j, sp):
            if sp.street is None and _laned_measured(sp):
                measured.append((j, True))
            continue        # (its lane count's width; Germany's surveyed lanes are no width)
        if sp.street is not None and (not sp.urban or not has_sidewalks(sp)
                                      or any(w.setback for _, w in sp.street.walks())):
            continue        # (the walls beyond verges are not the carriageway's limits)
        measured.append((j, False))
    # the measured roads' widths (and a laned street's clearance) in one pass over the cell (RoadWidths.measure_many:
    # the same numbers as one widths() / cap() call a road, which the loop below then reads from its memos)
    _measure_many(feats, widths, [(j, 3 if laned else 1) for j, laned in measured])
    for j, laned in measured:
        sp = out[j]
        a = feats.coord_off[feats.ring_off[feats.part_off[j]]]
        b = feats.coord_off[feats.ring_off[feats.part_off[j + 1]]]
        if laned:
            got = _laned_walled(feats, j, sp, widths)
            if got is not None:
                out[j] = got
            continue
        m = widths(str(feats.ids[j]), feats.lonlat[a:b]) if b > a else None
        import germanroads
        floor = germanroads.surveyed_width(feats, j, sp)
        if m is not None and floor is not None and m[0] < floor:
            m = (floor, m[1])       # (Germany's survey: the width driven between parked cars, a lower bound in towns)
        dflt = carriageway(sp.cls, sp.kind, True, None, sp.oneway, sp.lanes, link=sp.link)
        # Historic streets can be one shared lane between close building fronts. Rejecting these measurements
        # kept a default carriageway wider than the street itself.
        minimum = 3.0 if sp.cls in {"residential", "living_street", "unclassified", "tertiary"} else 0.6 * dflt
        if m is not None and minimum <= m[0] <= MEASURE_MAX * dflt:
            if sp.street is None:
                out[j] = sp._replace(width=m[0], walk=m[1])
            elif m[0] <= sp.width + 5.:
                out[j] = europewalks.finish_width(sp, m[0], measured_walk=m[1])
    return _wall_capped(feats, out, widths)


# A town street of a mapped lane count lined by buildings (roadwidth's measured right of way): its lanes keep their
# count, the room between its walls beyond them is its parking lanes (up to two, PARKING_M each) and its sidewalks out
# to the walls. Eastern Avenue at Fells Point (a two-lane primary, parking both sides, 21 m between the house fronts)
# was drawn 6.6 m wide, its lanes alone, with 2.5 m sidewalks 3 m short of the houses: the user's reports 18 and 19,
# 2026-11-12, "Sidewalks dont extend to buildings", "There should be space for parking on both sides of road".
# LANED_PARKING_CLASSES: the classes whose lane-count width has no parking lanes in it (carriageway's).
LANED_PARKING_CLASSES = {"primary"}
LANED_MAX_LANES = 2         # lanes a direction at most (a wider arterial keeps no parking: Muenster's 4-lane secondary)


def _laned_measured(sp):
    """A street of a mapped lane count (sp) is one _laned_walled measures between its walls."""
    if not sp.urban or not sp.parking or sp.median or sp.link or not has_sidewalks(sp):
        return False
    per_dir = float(sp.lanes) if sp.oneway else float(sp.lanes) / 2.0
    return per_dir <= LANED_MAX_LANES


def _laned_walled(feats, j, sp, widths):
    """The spec of feature j (a mapped lane count, sp) with its parking lanes and sidewalks from the walls' measured
    right of way (widths: roadwidth's (carriageway, sidewalk) or None), or None where they do not change it. Pure given
    widths."""
    if not _laned_measured(sp):
        return None
    a = feats.coord_off[feats.ring_off[feats.part_off[j]]]
    b = feats.coord_off[feats.ring_off[feats.part_off[j + 1]]]
    m = widths(str(feats.ids[j]), feats.lonlat[a:b]) if b > a else None
    if m is None:
        return None
    import roadwidth
    row = float(m[0]) + 2.0 * float(m[1])           # (the right of way: wall to wall)
    cap = getattr(getattr(widths, "__self__", None), "cap", None)
    near = (cap(str(feats.ids[j]), feats.lonlat[a:b]) or (None, None))[0] if cap is not None else None
    if near is not None:                            # (its narrower stretches: _wall_capped's room)
        row = min(row, float(near) - 2.0 * roadwidth.CLEAR_SLACK_M)
    width = float(sp.width)
    if sp.cls in LANED_PARKING_CLASSES:
        drive = float(sp.lanes) * LANE_W.get(sp.cls, LANE_W_DEFAULT)
        if float(m[0]) >= drive + PARKING_M and width < drive + PARKING_M:
            width = min(float(m[0]), drive + (1 if sp.oneway else 2) * PARKING_M)
    walk = min((row - width) / 2.0, roadwidth.WALK_MAX)
    if walk < roadwidth.WALK_MIN:
        return None                                 # (no room for it)
    if abs(width - sp.width) < 0.1 and abs(walk - float(sp.walk)) < 0.1:
        return None
    return sp._replace(width=width, walk=walk)


def laned_parking(spec):
    """m of parking lanes in the carriageway of a LANED_PARKING_CLASSES street of a mapped lane count that
    _laned_walled widened past its lanes, else 0."""
    if not (spec.urban and spec.lanes and spec.cls in LANED_PARKING_CLASSES and getattr(spec, "parking", True)):
        return 0.0
    drive = float(spec.lanes) * LANE_W.get(spec.cls, LANE_W_DEFAULT)
    extra = float(spec.width) - drive
    return float(min(extra, 2 * PARKING_M)) if extra >= PARKING_M - 1e-6 else 0.0


CAP_CLASSES = SIDEWALK_CLASSES          # (and alleys: service ways of subclass alley)
CAP_LANE_M = 2.75                       # m a mapped lane keeps at least under a cap
CAP_MIN_DW = 0.3                        # m: a cap narrowing a carriageway less than this leaves it
CAP_TWO_WAY_M = 5.0                     # m a two-way street keeps unless its walls both sides are closer (one lane)


def _wall_capped(feats, specs, widths):
    """specs with each town street's carriageway kept clear of the buildings along it where the map gives no width
    (roadwidth.clearance_row through widths' cap: the street's walls' room CLEAR_Q quantile, less CLEAR_SLACK_M each
    side, less its sidewalks and verges where they fit; at least 3 m, its mapped lanes at CAP_LANE_M, 0.6 x its class's
    default for a primary / secondary). A road's narrowest stretches beyond the quantile are buildings.road_clearance's.
    Pure given widths."""
    cap = getattr(getattr(widths, "__self__", None), "cap", None)
    if cap is None:
        return specs
    import roadwidth
    import europewalks
    rules = feats.rules
    out = list(specs)
    capped = []             # the features whose clearance is read
    for j, sp in enumerate(out):
        if sp is None or sp.link or sp.mountain:     # (a divided road's carriageway too: its nearer wall is its own side's)
            continue
        if sp.cls not in CAP_CLASSES and not (sp.cls == "service" and _rule_value(rules.get("subclass"), j) == "alley"):
            continue
        if mapped_rule_width(feats, j) is not None or mapped_osm_width(feats, j, *OSM_WIDTH_M) is not None:
            continue            # (a mapped width stands)
        if is_ring(feats, j):
            continue            # (a roundabout's ring: the houses stand round the whole circle)
        a = feats.coord_off[feats.ring_off[feats.part_off[j]]]
        b = feats.coord_off[feats.ring_off[feats.part_off[j + 1]]]
        if b - a < 2:
            continue
        capped.append(j)
    _measure_many(feats, widths, [(j, 2) for j in capped])      # (their clearances in one pass: cap reads its memo)
    for j in capped:
        sp = out[j]
        a = feats.coord_off[feats.ring_off[feats.part_off[j]]]
        b = feats.coord_off[feats.ring_off[feats.part_off[j + 1]]]
        near, row = cap(str(feats.ids[j]), feats.lonlat[a:b]) or (None, None)
        if near is None:
            continue
        room = near - 2.0 * roadwidth.CLEAR_SLACK_M
        if sp.street is not None:
            outer = max([w.setback + w.width for _, w in sp.street.walks()] + [0.0])
        else:
            outer = sp.walk if has_sidewalks(sp) else 0.0
        if sp.width + 2.0 * outer <= room + CAP_MIN_DW:
            continue
        dflt = carriageway(sp.cls, sp.kind, True, None, sp.oneway, sp.lanes, link=sp.link)
        floor = 3.0 if sp.cls not in {"primary", "secondary"} else 0.6 * dflt
        if not sp.oneway and (row is None or row - 2.0 * roadwidth.CLEAR_SLACK_M >= CAP_TWO_WAY_M):
            # (the walls near its line on one side only, the street itself wider: its line off the houses' street, a
            # two-way road keeps two lanes, the houses over it cut)
            floor = max(floor, CAP_TWO_WAY_M)
        if sp.lanes:
            floor = max(floor, CAP_LANE_M * float(sp.lanes))
        cw = room - 2.0 * outer
        if cw < floor:
            cw = max(floor, min(room, sp.width))    # (its sidewalks past the walls: the carriageway first)
        if cw >= sp.width - CAP_MIN_DW:
            continue
        out[j] = (sp._replace(width=cw) if sp.street is None else
                  europewalks.finish_width(sp, cw))
    return out


def _cell_memo(feats, name, make):
    """make() of a layer, remembered on it and in _FACTS_MEM by its cell (another copy of the layer, after the map
    data's memory cache reloaded it, takes it: 2026-11-02) when made with no fault of this thread."""
    st = feats.__dict__
    got = st.get(name)
    if got is not None:
        if st.get(name + "@rule"):
            import revisit              # (made on the lidar rule: whatever reads it is not kept either)
            revisit.fault(lidar=True)
        return got
    mk = _ranges_mem_key(st)
    mk = None if mk is None else mk[:1] + (name,) + mk[2:]
    if mk is not None:
        with _FACTS_LOCK:
            got = _FACTS_MEM.get(mk)
        if got is not None and len(got) == len(feats):
            st[name] = got
            return got
    import revisit
    f0, l0 = revisit.thread_faults(), revisit.thread_lidar_faults()
    got = st[name] = make()
    if revisit.thread_lidar_faults() != l0:
        st[name + "@rule"] = True       # (on the lidar rule: not shared with another copy, read as short: above)
    elif mk is not None and revisit.thread_faults() == f0:
        with _FACTS_LOCK:
            _FACTS_MEM[mk] = got
            while len(_FACTS_MEM) > FACTS_MEM_KEPT:
                _FACTS_MEM.popitem(last=False)
    return got


def bridge_specs(feats):
    """Per feature: the Spec of a road bridge (flag is_bridge, or level above ground; not a tunnel), else
    None. No parking widths on bridges (urban False). Pure."""
    return list(_cell_memo(feats, "_bridge_specs", lambda: _bridge_specs(feats)))  # (cells stay decoded: mapdata)


def tunnel_specs(feats):
    """Per feature: the Spec of a road with a tunnel range, else None (as bridge_specs). Pure."""
    return list(_cell_memo(feats, "_tunnel_specs", lambda: _bridge_specs(feats, "tunnel")))


def _bridge_specs(feats, want="bridge", ground_fallback=None):
    """bridge_specs' / tunnel_specs' making (earthfast.RoadRules.bridge_specs): the roads with a range of that kind
    (bridges: the lengthened level_ranges, a bridge's range carried onto the road joined at its end (_skew_decks) is a
    deck too: with the raw ranges that stretch was neither deck nor ground, the deck's end lost its approach ramp and
    sat ~4.5 m low over BR-343 at Teresina, GitHub #306; tunnels: the raw ones), rural (no parking on a deck), with
    OpenStreetMap's width and lane count as _road_specs (a 4-lane bridge was drawn at its class's 8 m, one lane each
    way, Kommunalny Bridge in Perm, GitHub #378 by RiDexSS), Sweden's widths, and one carriageway of a divided road
    (dual_carriageways on its ground specs) one carriageway wide, as its approaches (Baltimore's motorways: 18.8 m
    decks on 12 m roads, the user 2026-10-31: "bridge widths dont always match the road widths")."""
    ground = road_specs(feats) if ground_fallback is None else ground_fallback
    inp = _spec_inputs(feats)
    n = len(feats)
    elig = np.flatnonzero(inp["cols"]["elig"]).tolist()
    if ground_fallback is not None:
        # The lane graph uses the ground spec wherever one exists. Only the
        # remaining eligible features can need the structural level lookup.
        elig = [i for i in elig if ground[i] is None]
        if not elig:
            return [None] * n
    # (MAPPED_RANGES, t1j: the tunnels' specs by the ranges the parts are cut by, the map's tags: by the raw ones a way
    # whose tunnel range a grade separation's rule had made ground had no tunnel spec and yet a tunnel range: neither a
    # ground road nor a tunnel part, built by no solve (a service slip in the Burnley Tunnel's west portal))
    lv = _level_lists(feats, elig) if want == "bridge" or MAPPED_RANGES() else _raw_all(feats)
    has = _has_kind(lv, elig, want, n)
    import fast
    fast.require(381, "ground_med_dir")
    gmed, gdir = fast._ef.ground_med_dir(list(ground))
    d = _road_rules().bridge_specs(inp["geo"], inp["cols"], inp["built"], has, gmed, gdir, _flow_fn(feats, inp),
                                   _spec_prm())
    out = _specs_of(d, inp, _marking_states(feats))
    import germanroads          # (Germany's surveyed widths on decks and in tunnels too: a 6.5 m Kreisstraße's
    return germanroads.adjust_specs(feats, out)     # bridge stayed at its class's 8 m, stepping at both ends)


def _has_kind(lv, elig, want, n):
    """(n,) bool: the roads of elig (in order) with a range of kind want among their level ranges lv[i] ((a, b, kind):
    _level_lists' dict or _raw_all's list), the others False (earthfast roadnet::levelkinds)."""
    import fast
    fast.require(402, "level_kind_mask")
    return fast._ef.level_kind_mask(lv, elig, want, n)


class _EndJoin:
    """Line end points joined into nodes when within tol m of a point already in one (the first point seen names the
    node; a later one joins the node of its nearest point within tol, and is one of its points after). Rounding to a
    0.5 m grid split ends a few cm apart either side of a grid line and joined ends 0.68 m apart on a diagonal (from
    cody196's PR #368). Against the node's first point alone, four ramps' ends within 0.5 m of their neighbours at a
    Springfield junction made two nodes: one ramp's end an abutment at the ground, 9 m under the others (2026-10-31,
    rampcheck.py). A grid of tol cells, the 3 x 3 around a point looked up. Deterministic for a given order; nodes
    numbered in the order they are made."""

    def __init__(self, tol=0.5):
        self.tol, self.grid, self.pts, self.node, self.n = tol, {}, [], [], 0

    def __call__(self, p):
        x, y = float(p[0]), float(p[1])
        gx, gy = math.floor(x / self.tol), math.floor(y / self.tol)
        best, bd = None, self.tol * self.tol
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in self.grid.get((gx + dx, gy + dy), ()):
                    q = self.pts[i]
                    d = dnp.sq(q[0] - x) + dnp.sq(q[1] - y)
                    if d < bd or (d == bd and best is not None and i < best):
                        best, bd = i, d
        if best is not None:
            nd = self.node[best]
            if bd > 1e-12:                  # (a point of its node now: the next end within tol of it joins too)
                self.pts.append((x, y))
                self.node.append(nd)
                self.grid.setdefault((gx, gy), []).append(len(self.pts) - 1)
            return nd
        self.pts.append((x, y))
        self.node.append(self.n)
        self.grid.setdefault((gx, gy), []).append(len(self.pts) - 1)
        self.n += 1
        return self.n - 1


def _chain_graph(lines):
    """Nodes (end points within 0.5 m joined, as _EndJoin) and edges (start node, end node, arc lengths) of parts
    (earthfast.chain_graph)."""
    import fast
    fast.require(242, "chain_graph")
    pts, a, b, s, off = fast._ef.chain_graph([np.ascontiguousarray(ln, np.float64) for ln in lines], 0.5)
    nodes = list(pts)
    off = off.tolist()
    edges = [(i, j, s[off[k]:off[k + 1]].copy()) for k, (i, j) in enumerate(zip(a.tolist(), b.tolist()))]
    adj = [[] for _ in nodes]
    for i, j, sk in edges:
        adj[i].append((j, sk[-1]))
        adj[j].append((i, sk[-1]))
    return nodes, edges, adj


def _dijkstra(adj, seeds):
    """Shortest distances along the chain from seeds {node: start distance}."""
    import heapq
    d = np.full(len(adj), np.inf)
    q = []
    for n, d0 in seeds.items():
        if d0 < d[n]:
            d[n] = d0
            q.append((d0, n))
    heapq.heapify(q)
    while q:
        dd, u = heapq.heappop(q)
        if dd > d[u]:
            continue
        for v, w in adj[u]:
            if dd + w < d[v]:
                d[v] = dd + w
                heapq.heappush(q, (dd + w, v))
    return d


MERGE_TOUCH_M = 1.5     # m: decks side by side this close (edge to edge) are pulled together too (the Queensboro
                        # Bridge's upper roadway's two directions met at a 0.5-2 m step, a wall and stubs on it)


# A deck part's end that no other part's end meets (within _EndJoin's 0.5 m) and no ground road goes on from (within
# END_JOIN_GROUND_M) is no abutment when it lies on another deck part's end, along it: a carriageway's split or merge
# drawn a few metres off the joint. Held at the ground as an abutment, the branch's deck rose from the street under the
# viaduct beside the main deck, a cliff of 7-14 m across a motorway's lanes the AI drove off (I-83 in Baltimore, 3.3 m
# off the joint, the Springfield Interchange; 2026-10-29). Such an end is solved as joined there (earthfast.
# deck_end_joins): within min(END_JOIN_M, the wider part's half width), directions within acos(END_JOIN_COS).
END_JOIN_ON = os.environ.get("BNE_DECK_END_JOINS", "on") != "off"
END_JOIN_M = 6.0
END_JOIN_COS = 0.8
END_JOIN_GROUND_M = 2.5     # (grading's APPROACH_TOUCH_M: a road ending this near leads onto the deck)
END_JOIN_MIN_M = 10.0       # m: shorter parts keep their ends


def _end_joins(lines, halves, ground_lines):
    """[(part, 0 | -1, (x, y))]: the free ends of deck lines (k, 2+) that join another line's end there (END_JOIN_*;
    earthfast.deck_end_joins), halves their half widths, ground_lines the ground roads near them. Pure."""
    if not END_JOIN_ON or len(lines) < 2:
        return []
    import fast
    fast.require(105, "deck_end_joins")
    pts = [np.asarray(ln, np.float64)[:, :2] for ln in lines]
    off = np.r_[0, np.cumsum([len(p) for p in pts])].astype(np.int64)
    gl = [np.asarray(g, np.float64)[:, :2] for g in ground_lines if len(g) >= 2]
    gends = np.array([p for g in gl for p in (g[0], g[-1])], np.float64).reshape(-1, 2)
    got = np.asarray(fast._ef.deck_end_joins(
        np.ascontiguousarray(np.concatenate(pts)), off, np.asarray(halves, np.float64), np.ascontiguousarray(gends),
        np.array([0.5, END_JOIN_M, END_JOIN_COS, END_JOIN_GROUND_M, END_JOIN_MIN_M], np.float64)), np.float64)
    return [(e // 2, 0 if e % 2 == 0 else -1, (float(got[e, 0]), float(got[e, 1])))
            for e in range(len(got)) if np.isfinite(got[e, 0])]


# ... and a free end standing on another deck part's carriageway of its level (within its half width and END_ON_MARGIN_M;
# no road going on on the ground there): a ramp's end on the cross street's bridge. Held at the ground, the ramp's
# short deck rose 8 m in 6 m to its measured joint, a wall (the Springfield Interchange, 2026-10-29). Solved again with
# that end at the other deck's height where they differ by more than END_ON_STEP_M (earthfast.deck_end_on).
END_ON_MARGIN_M = 0.5
END_ON_STEP_M = 0.3
# a bridge's loose end over water with no road going on (a ferry's linkspan, a pier: BridgeProfiles._landing_ground)
LANDING_ON = os.environ.get("BNE_LANDING", "on") != "off"
LANDING_FREEBOARD_M = 2.0   # m over the sea such an end is held at (a ferry's car deck, a pier's top: about level with its quay)
LANDING_ROAD_M = 3.0        # m: a ground road's point this near a loose end makes it an abutment


def _end_ons(lines, halves, levels, ground_lines):
    """[(part, 0 | -1, the part it stands on, arc m along that one)]: the free ends of deck lines standing on another
    deck of their level (END_ON_*; earthfast.deck_end_on). Pure."""
    if not END_JOIN_ON or len(lines) < 2:
        return []
    import fast
    fast.require(107, "deck_end_on")
    pts = [np.asarray(ln, np.float64)[:, :2] for ln in lines]
    off = np.r_[0, np.cumsum([len(q) for q in pts])].astype(np.int64)
    gl = [np.asarray(g, np.float64)[:, :2] for g in ground_lines if len(g) >= 2]
    gends = np.array([q for g in gl for q in (g[0], g[-1])], np.float64).reshape(-1, 2)
    got = np.asarray(fast._ef.deck_end_on(
        np.ascontiguousarray(np.concatenate(pts)), off, np.asarray(halves, np.float64),
        np.asarray([float(v) for v in levels], np.float64), np.ascontiguousarray(gends),
        np.array([0.5, END_JOIN_GROUND_M, END_ON_MARGIN_M], np.float64)), np.float64)
    return [(e // 2, 0 if e % 2 == 0 else -1, int(got[e, 0]), float(got[e, 1]))
            for e in range(len(got)) if got[e, 0] >= 0]


# A ramp's deck beside its road's at one height while their slabs are joined (roadmesh MEDIAN_JOIN_M: one slab, no
# parapet between): solved apart, a ramp leaving at its own grade stood lower beside the main deck within metres of the
# fork, a lip down the middle of the joined slab a car hung on (the user, 2026-10-31, an I-95 exit by the Middle
# Branch: "see how the real bridge splits": one deck until the gore). Past the gore it eases into its own profile.
TIE_JOIN_M = 6.0                # m of edge gap the slabs are joined within (roadmesh.MEDIAN_JOIN_M)
TIE_EASE_GRADE = 0.025          # rise over run of the easing from the tied height into its own profile (with its own grade
                                # on top: 7.5 % at most past a 5 % solve) ...
TIE_EASE_MIN_M = 20.0           # ... over this at the least


TIE_MEASURED_M = 0.5        # m: a part whose heights a source measured (roadz: the lidar) is held at its road's
                            # only this near it (the two measured apart at a fork), never a level apart: the tie had
                            # pulled measured ramps by I-395 1.6 and 4.9 m off the lidar's


def _tie_beside(lines, zs, specs, measured=None):
    """zs with each branch (a ramp, else the narrower part) that leaves or joins another part (its end on that part's
    deck) held at
    that part's height while their slabs are joined (TIE_*), eased into its own profile after. lines: (k, >= 2) per
    part, zs: heights per point, specs: their Specs. Pure."""
    zs = [np.asarray(z, np.float64).copy() for z in zs]
    pts = [np.asarray(ln, np.float64)[:, :2] for ln in lines]
    n = len(pts)
    arcs = [np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(p, axis=0).T))] if len(p) >= 2 else np.zeros(len(p)) for p in pts]

    def project(j, q):
        """(distance, height) of q on part j's line."""
        P, ab = pts[j][:-1], np.diff(pts[j], axis=0)
        t = np.clip(((q - P) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-12), 0.0, 1.0)
        near = P + t[:, None] * ab
        d = dnp.hypot(*(q - near).T)
        k = int(np.argmin(d))
        return float(d[k]), float(zs[j][k] + t[k] * (zs[j][k + 1] - zs[j][k]))

    own = [z.copy() for z in zs]

    def fixed(i, e, j):
        """Whether end e of part i keeps its own height when i is held at part j's: an abutment (the road going on
        on the ground from it) or a joint with another part (that part goes on at i's height there); only an end on
        j's own deck and on nothing else follows j."""
        p = pts[i][e]
        for k in range(n):
            if k in (i, j) or len(pts[k]) < 2:
                continue
            if min(dnp.hypot(*(pts[k][0] - p)), dnp.hypot(*(pts[k][-1] - p))) <= 1.0:
                return True
        return project(j, p[None])[0] > float(specs[j].width) / 2 + 1.0

    for i in range(n):
        if len(pts[i]) < 2:
            continue
        wi = float(specs[i].width)
        for e in (0, -1):
            p = pts[i][e]
            best = None
            for j in range(n):
                if j == i or len(pts[j]) < 2:
                    continue
                wj = float(specs[j].width)
                # (its end on the other's deck: at its end, or a few metres off it, where the map starts a ramp beside
                # its road rather than on its joint: I-95 northbound by the Middle Branch, 2.2 m off, their slabs
                # overlapping 0.2 m apart in height)
                if project(j, p[None])[0] > wj / 2 + 1.0:
                    continue
                branch = (getattr(specs[i], "link", False) and not getattr(specs[j], "link", False)) or \
                    (getattr(specs[i], "link", False) == getattr(specs[j], "link", False) and wi < wj - 0.5)
                if not branch:
                    continue
                # the part it runs beside from the fork (of the parts at it: the nearest ~15 m along)
                a = 15.0 if e == 0 else arcs[i][-1] - 15.0
                q = np.array([dnp.interp(a, arcs[i], pts[i][:, 0]), dnp.interp(a, arcs[i], pts[i][:, 1])])
                d, _ = project(j, q[None])
                if best is None or d < best[0]:
                    best = (d, j, wj)
            if best is None:
                continue
            _, j, wj = best
            # (its other end an abutment or a joint: held no nearer it than its ease back to its own profile takes,
            # its own height there kept. A ramp beside its road the whole way from the fork to its abutment had been
            # held at the road's height to its very start, 4.9 m over the ground road going on from it (MLK
            # Boulevard by I-395, Baltimore); another to its joint with the next part, a 6.9 m step there)
            far = fixed(i, -1 - e, j)
            order = range(len(pts[i])) if e == 0 else range(len(pts[i]) - 1, -1, -1)
            s0 = arcs[i][0 if e == 0 else -1]
            sep, delta = None, 0.0
            s_far = arcs[i][-1 if e == 0 else 0]
            for k in order:
                d, zj = project(j, pts[i][k][None])
                if d - (wi + wj) / 2 >= TIE_JOIN_M:
                    sep = k
                    break
                if abs(zj - zs[i][k]) > (TIE_MEASURED_M if measured is not None and measured[i]
                                         else 2.0 + abs(arcs[i][k] - s0) * 0.1):
                    sep = k                             # (another level: stacked, not side by side)
                    break
                if far and abs(s_far - arcs[i][k]) < max(TIE_EASE_MIN_M, abs(zj - own[i][k]) / TIE_EASE_GRADE):
                    sep = k
                    break
                delta = zj - zs[i][k]
                zs[i][k] = zj
            if sep is None or abs(delta) < 1e-3:
                continue
            ss = arcs[i][sep]
            span = max(TIE_EASE_MIN_M, abs(delta) / TIE_EASE_GRADE)
            if far:
                span = min(span, max(abs(s_far - ss), 1e-3))
            for k in order:
                along = abs(arcs[i][k] - ss)
                if (e == 0 and k < sep) or (e == -1 and k > sep):
                    continue
                if along >= span:
                    break
                zs[i][k] += delta * (1.0 - along / span)
    return zs


def _joined_lines(lines, joins):
    """lines with each end of joins moved onto its joint (copies; the others as they are)."""
    out = list(lines)
    for k, at, p in joins:
        ln = np.array(out[k], np.float64, copy=True)
        ln[at, 0], ln[at, 1] = p
        out[k] = ln
    return out


def _ground_pins(lines, ground_lines):
    """The joints of decks (lines' ends shared by two or more) a ground road of PIN_ROAD_M or more goes on from (an
    end of it within PIN_M): _pin's points (earthfast.deck_ground_pins: every end against every end, then each road's
    two ends against the joints, was ~30 ms a Manhattan chain solve in numpy). Pure."""
    ends = np.array([p[:2] for ln in lines for p in (ln[0], ln[-1])], np.float64).reshape(-1, 2)
    if not len(ends) or not ground_lines:
        return []
    import fast
    return list(fast.deck_ground_pins(ends, ground_lines, PIN_ROAD_M, PIN_M))


def _merge_overlaps(lines, zs, widths, levels, rounds=3, pins=None):
    """Heights of decks lying over each other (a ramp leaving the mainline, parallel carriageways of
    one level) pulled to their mean where their surfaces overlap, so a split is one surface until the
    decks part (2026-10-11 the user: exits and splits not clean). Parts are related when they share an
    end node or a level and run within ~30 degrees of each other. Abutment ends stay (pins: deck_profile's). Pure."""
    nodes, edges, adj = _chain_graph(lines)
    deg = np.zeros(len(nodes), int)
    for a, b, _ in edges:
        deg[a] += 1
        deg[b] += 1
    deg = _pin(nodes, deg, pins)
    n = len(lines)
    pairs = []
    # the related pairs (i, j), i then j ascending, as a double loop testing each would find them, one line against
    # all others at a time (that loop was ~4 s of a Fells Point teleport, on the event loop)
    if n:
        ea = np.array([e[0] for e in edges[:n]])
        eb = np.array([e[1] for e in edges[:n]])
        lo = np.array([np.asarray(ln)[:, :2].min(0) for ln in lines])
        hi = np.array([np.asarray(ln)[:, :2].max(0) for ln in lines])
        lv = None if levels is None else np.empty(n, object)
        if lv is not None:
            lv[:] = list(levels)[:n]
        idx = np.arange(n)
        for i in range(n):
            ok = (ea[i] == ea) | (ea[i] == eb) | (eb[i] == ea) | (eb[i] == eb)
            if lv is not None:
                ok |= ~(lv != lv[i]).astype(bool)          # elementwise, the same != as levels[i] != levels[j]
            ok &= ~(hi[i] < lo - 30).any(1) & ~(hi < lo[i] - 30).any(1)
            ok &= idx != i
            pairs.extend((i, int(j)) for j in np.flatnonzero(ok))
    if not pairs:
        return zs
    floors = [np.array(z, np.float64) for z in zs]
    zs = [z.copy() for z in floors]
    # never raised faster than DECK_MAX_GRADE from any abutment of the chain, along it (a lift at a joint reached the
    # parts beyond it: Spaghetti Junction's ramps, lifted to a higher deck of their level beside them, stood 21 m up at
    # the joint of a 48 m part ending on the ground, 40 %)
    reach = [np.full(len(z), np.inf) for z in zs]
    for k0, (a0, b0, _s) in enumerate(edges[:n]):
        for node, zend in ((a0, floors[k0][0]), (b0, floors[k0][-1])):
            if deg[node] != 1 or not np.isfinite(zend):
                continue
            d = _dijkstra(adj, {node: 0.0})
            for k, (ea, eb, es) in enumerate(edges[:n]):
                reach[k] = np.minimum(reach[k], zend + DECK_MAX_GRADE * np.minimum(d[ea] + es, d[eb] + (es[-1] - es)))
    import fast
    merge = fast.DeckMerge(lines, widths, pairs, [levels is not None and levels[i] == levels[j] for i, j in pairs],
                           MERGE_TOUCH_M, DUAL_DECK_M)
    for _ in range(rounds):
        new = [z.copy() for z in zs]
        # (every pair's points projected onto the other's line, weighted by overlap and parallelism, in Rust:
        # earthfast.deck_merge_round, 0.75 s of a cold Manhattan road tile in numpy, 2026-11-08)
        acc, cnt, up = merge.round(zs)
        for i in range(n):
            m = cnt[i] > 0
            new[i][m] = (zs[i][m] + acc[i][m]) / (1 + cnt[i][m])
            new[i] = np.maximum(new[i], zs[i] + up[i])
            a, b, es = edges[i]
            # a lift fades along the deck no faster than DECK_MAX_GRADE: it ended where the parts drew apart, over a
            # few metres of their spacing (a High Five ramp lifted 11 m to its twin fell back over ~60 m, 35 %)
            lifted = new[i] > zs[i] + 1e-6
            if lifted.any():
                new[i] = np.maximum(new[i], _ground_envelope(es, np.where(lifted, new[i], -np.inf), DECK_MAX_GRADE))
            # never raised faster than DECK_MAX_GRADE from an abutment (a road's bridge forking off uphill near one,
            # taken for a carriageway beside it, pulled US-24's deck 1.1 m up in the first 3 m off its abutment near
            # Buena Vista CO, 2026-10-27)
            # (fading out toward a joint with other parts, where the parts must meet: capped right up to it, an 8 m
            # ramp part of a Calgary diverging diamond stood 0.7 m under the joint it leaves, #369)
            rise = np.full(len(es), np.inf)
            to_joint = np.full(len(es), np.inf)
            for end, d, at in ((a, es, 0), (b, es[-1] - es, -1)):
                if deg[end] == 1:
                    rise = np.minimum(rise, floors[i][at] + DECK_MAX_GRADE * d)
                else:
                    to_joint = np.minimum(to_joint, d)
            capped = np.minimum(new[i], np.maximum(floors[i], rise))     # (from the unmerged heights: no creep per round)
            if np.isfinite(to_joint).any() and np.isfinite(rise).any():
                w = np.clip(to_joint / max(float(es[-1]), 1e-6), 0.0, 1.0)
                capped = w * capped + (1.0 - w) * new[i]
            new[i] = np.minimum(capped, np.maximum(reach[i], floors[i]))
            if deg[a] == 1:
                new[i][0] = zs[i][0]
            if deg[b] == 1:
                new[i][-1] = zs[i][-1]
        zs = new
    out = []
    for i, z in enumerate(zs):                  # re-smoothed, ends kept
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(lines[i][:, :2], axis=0).T))]
        sm = _smooth_pinned(z, s[-1] / max(len(s) - 1, 1), DECK_SIGMA) if len(z) > 3 else z
        out.append(np.maximum(sm, floors[i]))
    return out


DUAL_DECK_M = 30.0      # m: parts of one level parallel within this are one deck's carriageways (_merge_overlaps)
# BNE_DECK_STRUCT=shadow (RS S2b): set in a thread solving a chain's profile WITHOUT the pairwise mechanisms
# (_merge_overlaps here, _tie_beside after), the input of the joint height solve (BridgeProfiles._raw_solve). Never set
# off the switch path.
_NO_MERGE = threading.local()


def _profile_ground_cache(sample):
    """Share complete, identical terrain queries between the fits of one deck chain.
    Keep batch boundaries: grading a collection of points reads its own plan set.
    Short or expiring reads still run on every request."""
    import revisit
    cache = {}
    remaining = 16 * 1024 * 1024

    def ground(xy):
        nonlocal remaining
        key = np.asarray(xy, np.float64).tobytes()
        hit = cache.get(key)
        if hit is not None:
            return hit.copy()
        with revisit.scope() as read:
            z = np.asarray(sample(xy), np.float64)
        size = len(key) + z.nbytes + 128
        if read.complete and size <= remaining:
            cache[key] = z.copy()
            remaining -= size
        return z
    return ground


def deck_profile(lines, ground_fn, crossings=(), clear=None, grade=None, lift=None, levels=None, widths=None, pins=None,
                 crest=None, fast=False, level_clear=None):
    """deck_profile_once, then repeated with the deck-over-deck requirements: where two parts of
    different levels cross, the higher one clears the lower one's deck by `clear` (2026-10-11: crossing
    decks clipped into each other). pins: points where a ground road goes on from a joint of decks (abutments too: _pin).
    crest: per part the crest radius (m) its road's design speed asks (DECK_K_SPEED: deck_crest_radii), or None:
    the chain with them kept only where no part stands more than DECK_K_OVER_M higher at any of its points nor climbs
    more than DECK_K_GRADE more steeply on any of its segments than the chain without them (_no_worse; a branch leaving
    a trunk with a longer crest took a steeper start: an M5 deck at Almondsbury 4.2 -> 4.9 %), else the chain without.
    fast: a motorway's or trunk's chain (deck_curve's FAST_DECK_ENDS rule). level_clear: per part the clearance a
    higher part asks over it (LEVEL_SPACING: its own road's class, a RoadClear), or None: `clear`. Pure given
    ground_fn."""
    if DECK_K_SPEED and crest is not None:
        base = _deck_profile(lines, ground_fn, crossings, clear, grade, lift, levels, widths, pins, None, fast,
                             level_clear)
        new = _deck_profile(lines, ground_fn, crossings, clear, grade, lift, levels, widths, pins, crest, fast,
                            level_clear)
        return new if _no_worse(lines, base, new) else base
    return _deck_profile(lines, ground_fn, crossings, clear, grade, lift, levels, widths, pins, None, fast, level_clear)


def _no_worse(lines, base, new):
    """Does every part of new stand at most DECK_K_OVER_M over base at each of its points and climb at most
    DECK_K_GRADE more steeply than base on each of its segments (deck_profile's DECK_K_SPEED guard; point by point,
    not maxima against maxima: a rise moved to where base was level is a regression even at an equal peak)? Pure."""
    if base is None or new is None or len(base) != len(new):
        return False
    for ln, a, b in zip(lines, base, new):
        a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
        if len(a) != len(b) or not np.array_equal(np.isfinite(a), np.isfinite(b)):
            return False
        ok = np.isfinite(a)
        if (b[ok] > a[ok] + DECK_K_OVER_M + 1e-9).any():
            return False
        if len(a) < 2:
            continue
        ds = np.maximum(dnp.hypot(*np.diff(np.asarray(ln, np.float64)[:, :2], axis=0).T), 1e-6)
        seg = ok[:-1] & ok[1:]
        ga, gb = np.abs(np.diff(a)) / ds, np.abs(np.diff(b)) / ds
        if (gb[seg] > ga[seg] + DECK_K_GRADE + 1e-9).any():
            return False
    return True


def _deck_profile(lines, ground_fn, crossings, clear, grade, lift, levels, widths, pins, crest, fast=False,
                  level_clear=None):
    """deck_profile's solve (crest as there, used as given)."""
    zs = deck_profile_once(lines, ground_fn, crossings, clear, grade, lift, pins=pins, crest=crest, fast=fast)
    n_road = len(crossings)
    if levels is None or len(lines) < 2:
        return zs
    over = _deck_crossings(lines)
    stacks = _deck_stacks(lines, levels, widths) if widths is not None else []
    if not over and not stacks:
        zs = _merge_overlaps(lines, zs, widths, levels, pins=pins) if widths is not None and not _no_merge() else zs
        return _ease(lines, zs, ground_fn, lift) if bridge_profile_mode() == "curve" else zs
    arcs = [np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln[:, :2], axis=0).T))] for ln in lines]
    # curve mode: one round. Its grades carry a requirement along the line to the parts joined to it whatever their
    # level, so a ramp under the upper deck rose with it and lifted it again each round (the Morrison Bridge 21 ->
    # 41 m over the Willamette, 2026-10-19)
    for _ in range(1 if bridge_profile_mode() == "curve" else 4):
        extra = []
        # (LEVEL_SPACING: the clearance of the lower part's own road, level_clear; else `clear`)
        for i, j, si, sj in over:
            if levels[i] == levels[j]:
                continue
            hi, lo, sh, sl = (i, j, si, sj) if levels[i] > levels[j] else (j, i, sj, si)
            extra.append((hi, sh, float(dnp.interp(sl, arcs[lo], zs[lo])),
                          None if level_clear is None else level_clear[lo], levels[hi]))
        for hi, sh, lo, sl in stacks:               # a deck over another along it (an upper roadway)
            extra.append((hi, sh, float(dnp.interp(sl, arcs[lo], zs[lo])),
                          None if level_clear is None else level_clear[lo], levels[hi]))
        if not extra:
            break
        new = deck_profile_once(lines, ground_fn, list(crossings) + extra, clear, grade, lift, n_road=n_road,
                                levels=levels, pins=pins, crest=crest, fast=fast)
        if all(np.allclose(a, b, atol=0.02, equal_nan=True) for a, b in zip(new, zs)):
            zs = new
            break
        zs = new
    zs = _merge_overlaps(lines, zs, widths, levels, pins=pins) if widths is not None and not _no_merge() else zs
    return _ease(lines, zs, ground_fn, lift) if bridge_profile_mode() == "curve" else zs


def _no_merge():
    return getattr(_NO_MERGE, "on", False)


STACK_STEP_M = 16.0     # m between the points where an upper deck must clear the one under it (_deck_stacks)


def _deck_stacks(lines, levels, widths, step=STACK_STEP_M):
    """(upper part, arc on it, lower part, arc on that) every `step` m where a part of a higher level runs over one
    of a lower level, their surfaces overlapping in plan: the Queensboro Bridge's upper and lower roadways lay at
    one height, one road through the other (the user's report, 2026-10-17); _deck_crossings only finds crossings.
    Pure."""
    out = []
    n = len(lines)
    if levels is None or n < 2:
        return out
    pts = [np.asarray(ln, np.float64)[:, :2] for ln in lines]
    arcs = [np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(p, axis=0).T))] for p in pts]
    lo_b = [p.min(0) for p in pts]
    hi_b = [p.max(0) for p in pts]
    for i in range(n):
        for j in range(n):
            if levels[i] <= levels[j] or len(pts[i]) < 2 or len(pts[j]) < 2:
                continue
            reach = (float(widths[i]) + float(widths[j])) / 2
            if (hi_b[i] + reach < lo_b[j]).any() or (hi_b[j] + reach < lo_b[i]).any():
                continue
            # over it means over at least half the narrower deck: two carriageways side by side that the map gives
            # different layers touch edge to edge (the Vincent Thomas Bridge's, 8.5 m apart, 11.8 m wide: the upper
            # was lifted 10 m over its twin, 2026-10-27)
            reach -= 0.5 * min(float(widths[i]), float(widths[j]))
            s = np.arange(0.0, arcs[i][-1], step)
            q = np.c_[dnp.interp(s, arcs[i], pts[i][:, 0]), dnp.interp(s, arcs[i], pts[i][:, 1])]
            P, ab = pts[j][:-1], np.diff(pts[j], axis=0)
            L2 = np.maximum((ab * ab).sum(1), 1e-12)
            t = np.clip(((q[:, None, :] - P[None]) * ab[None]).sum(2) / L2[None], 0.0, 1.0)
            near = P[None] + t[..., None] * ab[None]
            d = dnp.hypot(*(q[:, None, :] - near).transpose(2, 0, 1))
            m = np.argmin(d, axis=1)
            dd = d[np.arange(len(q)), m]
            # (two parts joined at an end: a ramp leaving the mainline overlaps it from the fork on. A requirement there
            # falls back to the shared end at DECK_GRADE and lifted the upper part's end alone: a ramp of a higher
            # level started 2.2 m over the fork, a ledge across the lanes, I-83 in Baltimore 2026-10-21. None within
            # the distance it takes to fall away.)
            shared = [ei for ei in (0, -1) for ej in (0, -1) if dnp.hypot(*(pts[i][ei] - pts[j][ej])) < 0.5]
            for a in np.flatnonzero(dd < reach):
                k = m[a]
                sl = arcs[j][k] + t[a, k] * (arcs[j][k + 1] - arcs[j][k])
                if any((s[a] if ei == 0 else arcs[i][-1] - s[a]) * DECK_GRADE < DECK_ROAD_CLEAR for ei in shared):
                    continue
                out.append((i, float(s[a]), j, float(sl)))
    return out


def _deck_beside(lines, widths, step=STACK_STEP_M):
    """(i, j), i < j: deck parts whose surfaces come within MERGE_TOUCH_M of each other in plan (side by side or one
    over the other: solved together): 2 or more of part i's points every `step` m along it within half their widths
    + MERGE_TOUCH_M of part j's line. earthfast.deck_beside (Rust) on the samples. Pure."""
    import fast
    fast.require(89, "deck_beside")
    pts = [np.asarray(ln, np.float64)[:, :2] for ln in lines]
    qs = []
    for p in pts:
        if len(p) < 2:
            qs.append(np.zeros((0, 2)))
            continue
        si = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(p, axis=0).T))]
        t = np.arange(0.0, si[-1] + 1e-9, step)
        qs.append(np.c_[dnp.interp(t, si, p[:, 0]), dnp.interp(t, si, p[:, 1])])
    off = lambda arrs: np.r_[0, np.cumsum([len(a) for a in arrs])].astype(np.int64)      # noqa: E731
    pairs = fast._ef.deck_beside(np.ascontiguousarray(np.concatenate(qs) if qs else np.zeros((0, 2))), off(qs),
                                 np.ascontiguousarray(np.concatenate(pts) if pts else np.zeros((0, 2))), off(pts),
                                 np.asarray(widths, np.float64), float(MERGE_TOUCH_M))
    return [(int(a), int(b)) for a, b in pairs]


def water_clear(w):
    """m a deck clears the water under it for a wet run w m long: a share of the span (a river's channel wants a
    ship's room: the Queensboro Bridge's ~40 m over 250 m channels), at least WATER_CLEAR_MIN; a run longer than
    WATER_CAUSEWAY_M is a causeway, low over the water. Pure."""
    if w > WATER_CAUSEWAY_M:
        return WATER_CAUSEWAY_CLEAR
    full = float(np.clip(WATER_CLEAR_SHARE * w, WATER_CLEAR_MIN, WATER_CLEAR_MAX))
    if SEAMS_WATER_ON and w < WATER_SMALL_M:
        # a stream or a small river is crossed at the road's own level, a metre over the water at most: the full rule
        # stood a 17 m bridge 2 m over the banks, its approach raised to meet it (Zdrina, road 303, 2026-11-09: "in
        # reality it is not that high, or the climb is smoother"). From WATER_SMALL_LOW_M of run to WATER_SMALL_M the
        # clearance grows with the square of the run's length from WATER_SMALL_MIN to the full rule's.
        u = max(w - WATER_SMALL_LOW_M, 0.0) / (WATER_SMALL_M - WATER_SMALL_LOW_M)
        full_at = float(np.clip(WATER_CLEAR_SHARE * WATER_SMALL_M, WATER_CLEAR_MIN, WATER_CLEAR_MAX))
        return float(min(full, WATER_SMALL_MIN + (full_at - WATER_SMALL_MIN) * u * u))
    return full


WATER_CLEAR_SHARE = 0.15
SEAMS_WATER_ON = os.environ.get("BNE_SEAMS", "on") != "off"
WATER_SMALL_M = 40.0        # a wet run shorter than this is a stream or a small river (water_clear)
WATER_SMALL_LOW_M = 25.0    # ... one up to this is crossed at WATER_SMALL_MIN
WATER_SMALL_MIN = 0.0       # m of clearance over the ground (the bed) under a stream's bridge
WATER_CLEAR_MIN = 2.5
WATER_CLEAR_MAX = 40.0
WATER_CAUSEWAY_M = 1500.0
WATER_CAUSEWAY_CLEAR = 5.0
WATER_STEP_M = 16.0         # m between a wet run's clearance points
NAV_RUN_M = 100.0           # a wet run this long takes the bridge's navigation clearance (NBI item 39)
GAP_DIP_M = 2.0             # BridgeProfiles._gap: the chain's lowest ground this far under its highest end, ...
GAP_LOW_M = 1.5             # ... the stretch within this of it is the water
GAP_SEA_M = 1.0             # ... and at most this high (a river at sea level)


def _curve_grade(lines, zs):
    """The steepest grade (rise / run) between consecutive points of any part of a deck profile. Pure."""
    g = 0.0
    for ln, z in zip(lines, zs):
        if len(ln) < 2:
            continue
        run = np.maximum(dnp.hypot(*np.diff(np.asarray(ln, np.float64)[:, :2], axis=0).T), 0.5)
        g = max(g, float(np.max(np.abs(np.diff(np.asarray(z, np.float64))) / run)))
    return g


def _end_step(lines, zs):
    """The steepest grade of a deck's first or last segment at a free end (an abutment: no other part ends within
    0.75 m), where a curve that cannot meet its end leaves a step. Pure."""
    ends = [np.asarray(ln, np.float64)[k, :2] for ln in lines for k in (0, -1)]
    g = 0.0
    for ln, z in zip(lines, zs):
        ln = np.asarray(ln, np.float64)
        if len(ln) < 2:
            continue
        for a, b in ((0, 1), (-1, -2)):
            if sum(dnp.hypot(*(e - ln[a, :2])) < 0.75 for e in ends) > 1:
                continue
            run = max(float(dnp.hypot(*(ln[b, :2] - ln[a, :2]))), 0.5)
            g = max(g, abs(float(z[b]) - float(z[a])) / run)
    return g


def _curve_crossings(crossings, n_road=None, levels=None):
    """deck_profile_once's crossings for deck_curve: (part, arc, height under it, its clearance or None). A
    deck-over-deck requirement holds on the upper part itself (deck_curve applies a requirement where it is, not
    falling along the chain, so it never reaches the lower deck). Pure."""
    return [(cr[0], cr[1], cr[2], cr[3] if len(cr) > 3 else None) for cr in crossings]


def deck_profile_once(lines, ground_fn, crossings=(), clear=None, grade=None, lift=None, n_road=None, levels=None,
                      pins=None, curve=True, crest=None, fast=False):
    """Deck heights (one array per part) of a bridge chain: deck_heights between the abutments, at
    least `lift` over the ground under it, and at least `clear` over each crossing road below
    ((part index, arc m, road height)), the requirement falling at `grade` along the chain; then
    smoothed per part with its end heights kept. A road crossing (the first n_road crossings, default all, without
    their own clearance) by an abutment the deck cannot get AT_GRADE_M over is a junction at grade: the deck
    meets the road's height there. Pure given ground_fn(xy (m, 2)) -> heights."""
    clear = DECK_ROAD_CLEAR if clear is None else clear
    grade = DECK_GRADE if grade is None else grade
    lift = DECK_CLEAR if lift is None else lift
    # (curve mode for a deck that clears something; one over nothing but the ground keeps the ground envelope's rounded
    # crest: Lombard Street, Baltimore's deck over its embankment, test_no_step_onto_a_steep_abutment)
    if curve and lines and bridge_profile_mode() == "curve" and len(crossings):
        got = deck_curve(lines, ground_fn, _curve_crossings(crossings, n_road, levels), (), clear, lift, pins=pins,
                         crest=crest, fast=fast)
        if got is not None:
            g = _curve_grade(lines, got)
            if g <= DECK_STEEP_GRADE or _end_step(lines, got) <= DECK_STEEP_GRADE:
                return got
            # (a curve steeper than that may not meet its ends: a "bridge" mapped along a hillside stepped 40 m at
            # its abutment, GitHub #382 near Tata. The ground envelope's profile when it is the gentler one)
            old = deck_profile_once(lines, ground_fn, crossings, clear, grade, lift, n_road, levels, pins, False, crest,
                                    fast)
            return got if not old or _end_step(lines, got) <= _end_step(lines, old) + 0.05 else old
    zs = deck_heights(lines, ground_fn, pins)
    if not zs:
        return zs
    nodes, edges, _ = _chain_graph(lines)
    allxy = np.concatenate([ln[:, :2] for ln in lines])
    gz = np.asarray(ground_fn(allxy), np.float64)
    deg = np.zeros(len(nodes), int)
    for a, b, _ in edges:
        deg[a] += 1
        deg[b] += 1
    deg = _pin(nodes, deg, pins)
    # no steeper than DECK_MAX_GRADE from an abutment: a short bridge over a road cannot reach full
    # headroom (2026-10-11: such decks became steep wedges, "walls" in the user's screenshot)
    import fast
    fast.require(574, "deck_constraints")
    abut = [(node, z) for k, (a, b, _) in enumerate(edges) for node, z in ((a, zs[k][0]), (b, zs[k][-1]))
            if deg[node] == 1 and np.isfinite(z)]
    rows = [(cr[0], cr[1], cr[2], cr[3] if len(cr) > 3 and cr[3] is not None else clear,
             _road_crossing(cr), cr[4] if len(cr) > 4 and levels is not None else None) for cr in crossings]
    bounds = fast._ef.deck_constraints(len(nodes), [(a, b) for a, b, _ in edges], [s for _, _, s in edges], abut,
                                       levels if levels is not None else [0.] * len(edges), rows,
                                       len(crossings) if n_road is None else n_road,
                                       (DECK_MAX_GRADE, DECK_STEEP_GRADE, grade, DECK_CLEAR_REACH_M,
                                        AT_GRADE_REACH_M, AT_GRADE_M))
    cap, steep, req = map(list, zip(*bounds))
    # the caps (from an abutment, from a junction at grade) never under the straight line between the abutments: two
    # abutments further apart in height than DECK_MAX_GRADE allows had the higher one pulled under its own road, a
    # step onto the deck (0.9 m up onto the I-20 bridge near Temple, GA, once its approaches were raised, 2026-10-20)
    cap = [np.where(np.isfinite(z), np.maximum(c, z), c) for c, z in zip(cap, zs)]
    out, k0 = [], 0
    for k, (z, (a, b, s)) in enumerate(zip(zs, edges)):
        # Meet the graded approach exactly. A constant skin allowance right up
        # to a pinned abutment otherwise restores a small lip after smoothing.
        blend = np.ones(len(z))
        for distance in ([s] if deg[a] == 1 else []) + ([s[-1] - s] if deg[b] == 1 else []):
            u = np.clip(distance / DECK_SIGMA, 0.0, 1.0)
            blend = np.minimum(blend, u * u * (3.0 - 2.0 * u))
        g = gz[k0:k0 + len(z)] + lift * blend
        k0 += len(z)
        if not np.isfinite(z).all():
            out.append(z)
            continue
        # ground standing over a cap raises it, falling at DECK_MAX_GRADE either way: capped from its abutment, a deck
        # met a steep embankment's ground in a step where the ground took over (0.86 m in 4 m onto Lombard Street's
        # east abutment in Baltimore, the bridge's map line ending down the embankment; cars stopped dead, 2026-10-20)
        # the floor: the ground rounded over its peaks (a vertical curve of DECK_CREST_R), so a deck smoothed under a
        # sharp peak and floored there has no spike
        g = np.maximum(g, _ground_envelope(s, g, 0.0, 1.0 / (2.0 * DECK_CREST_R)))
        cap[k] = np.maximum(cap[k], _ground_envelope(s, g, DECK_MAX_GRADE))
        # ... but never steeper than DECK_STEEP_GRADE off an abutment where the ground under it is lower (nor under
        # the straight line between the abutments): raised by the ground 90 m off at the far, 10 m higher abutment, a
        # water clearance stood the New York Thruway's deck over the Vloman Kill 5 m up in its first 3.6 m, a wall an
        # AI car hit at 65 mph (2026-10-27)
        cap[k] = np.minimum(cap[k], np.maximum(np.maximum(steep[k], g), np.where(np.isfinite(z), z, -np.inf)))
        zz = np.maximum(np.minimum(np.maximum(z, req[k]), cap[k]), g)
        if deg[a] == 1:                         # an abutment keeps the ground's height
            zz[0] = z[0]
        if deg[b] == 1:
            zz[-1] = z[-1]
        if len(zz) > 3:
            # no sag between two higher points (the Queensboro Bridge dipped 7 m over Roosevelt Island between its
            # channel spans: one arch in life, 2026-10-18), within the caps
            zz = np.maximum(np.minimum(_no_sag(s, zz), np.maximum(cap[k], zz)), zz)
            step = s[-1] / (len(s) - 1)
            sigma = float(np.clip(s[-1] / DECK_SIGMA_SHARE, DECK_SIGMA, DECK_SIGMA_MAX))   # a long deck: a long curve
            sm = np.minimum(_smooth_pinned(zz, step, sigma), cap[k])   # no hump over an at-grade junction
            # Smoothing is aesthetic: it must not remove feasible structural headroom.
            # Keep the abutment/grade cap, rather than turning a short bridge into a wall.
            floor = np.maximum(np.minimum(req[k], cap[k]), g)
            zz = np.maximum(sm, floor)
            zz[0], zz[-1] = sm[0], sm[-1]
            zz = _curve_deck(s, zz, floor, cap[k], None if crest is None else crest[k])
        out.append(zz)
    return _weld(edges, out) if DECK_WELD_ON else out


# each part above is solved on its own ground envelope and caps, so the parts meeting at a joint could leave it at
# different heights: a branched chain the curve profile could not take (a junction's decks over a lid's trench, its
# arms' short pieces ending in the cut) stepped 1-5 m at its joints (Vienna's Suedtiroler Platz and S1 Rautenweg,
# GitHub #1083). Each joint at its parts' highest end, each part eased to it (earthfast.deck_weld)
DECK_WELD_ON = os.environ.get("BNE_DECK_WELD", "on") != "off"
DECK_WELD_FADE_M = 40.0     # m along a part its raise at a joint fades over (its length when shorter)


def _weld(edges, zs):
    """deck_weld of a chain's per-part heights zs (edges: _chain_graph's (start node, end node, arcs) per part)."""
    if len(zs) < 2:
        return zs
    import fast
    fast.require(238, "deck_weld")
    zf = [np.asarray(z, np.float64) for z in zs]
    off = np.r_[0, np.cumsum([len(z) for z in zf])].astype(np.int64)
    got = fast._ef.deck_weld(np.ascontiguousarray(np.concatenate(zf)), np.ascontiguousarray(np.concatenate(
        [np.asarray(s, np.float64) for _a, _b, s in edges])), off, np.array([a for a, _b, _s in edges], np.int64),
        np.array([b for _a, b, _s in edges], np.int64), float(DECK_WELD_FADE_M))
    return [got[off[k]:off[k + 1]] for k in range(len(zf))]


DECK_CREST_R = 60.0    # m: the ground under a deck is its floor rounded to vertical curves this wide (deck_profile_once)
# ---- clearance-aware deck profile ----------------------------------------------------------------------
# 2026-10-18 (a user in Portland, OR): decks came out as "two flat pieces of road joined in the middle with slight
# up, then down slopes": deck_heights' straight line between abutments, a 5 % tent where a road crosses
# under, smoothed. deck_curve plans the deck as a road designer would: grades of DECK_DESIGN_GRADE up to
# whatever must be cleared beneath (never steeper than DECK_MAX_GRADE from an abutment), joined by parabolic vertical
# curves (one moving average of a piecewise-linear profile), the whole simple chain solved as one line.
# BNE_BRIDGE_PROFILE=legacy (earthd --bridge-profile legacy) brings the old profile back for comparison.
DECK_CURVE_K = 1500.0   # m of vertical curve per unit of grade change (15 m per %)
DECK_CURVE_MIN = 16.0   # m, shortest vertical curve
DECK_CURVE_KMIN = 260.0 # m per unit grade change at least: under 2 % of grade change between 4 m deck points
DECK_ROAD_HALF = 8.0    # m either side of a crossing road's centreline the clearance is held
DECK_CURVE_STEP = 1.0   # m, the profile's working grid
DECK_DESIGN_GRADE = 0.05  # a deck climbs to (and leaves) what it must clear at this grade (DECK_MAX_GRADE at most)
# Deck vertical limits by speed (the road revamp's R1e, 2026-11-17; plan §2.6): a deck's crest curve as long as its
# road's design speed asks (AASHTO's crest K: R = 100 K, 1,050 m at 60 km/h, 2,530 m at 80, 9,390 m at 120: earthfast
# deck_crest_radii, the design speed as the speed tapers take it), then half that, before today's DECK_CURVE_K
# ladder (1,500 m down to 100 m): the first of the longer curves that holds the clearance as today's best does (within
# 5 cm) without standing more than DECK_K_OVER_M higher or climbing more than DECK_K_GRADE more steeply anywhere (a
# longer crest leaves its tangents less room: an M5 deck at Almondsbury went 4.2 -> 4.9 % without this) wins, else
# today's result as it was. The ground envelope's
# curve_deck (300 m) the same: R, R/2, then 300 m, the first its bounds allow. A motorway flyover's hump rounded over
# its whole length instead of 150 m (a 65 km/h crest). Off by default until reviewed in game; BNE_DECK_K_SPEED=on.
DECK_K_SPEED = os.environ.get("BNE_DECK_K_SPEED", "off") == "on"
DECK_K_RUNGS = (1.0, 0.5)   # shares of the design speed's crest radius tried, in order
DECK_K_OVER_M = 0.25        # m a longer curve may stand over today's best at its highest ...
DECK_K_GRADE = 0.0025       # ... and steeper than its steepest grade
APPROACH_GRADE = 0.08  # m/m: the approach road's grade read from the ground 12 m past an abutment, at most


def bridge_profile_mode():
    """'curve' (default) or 'legacy', from BNE_BRIDGE_PROFILE (set by earthd --bridge-profile)."""
    return "legacy" if os.environ.get("BNE_BRIDGE_PROFILE", "curve").lower() == "legacy" else "curve"


def _simple_path(lines, graph=None):
    """[(edge index, reversed)] in order along the chain if the parts form one open path, else None."""
    nodes, edges, adj = _chain_graph(lines) if graph is None else graph
    deg = np.zeros(len(nodes), int)
    for a, b, _ in edges:
        deg[a] += 1
        deg[b] += 1
    ends = np.flatnonzero(deg == 1)
    if len(ends) != 2 or deg.max() > 2 or len(edges) != len(nodes) - 1:
        return None
    at, used, order = int(ends[0]), set(), []
    while len(order) < len(edges):
        for k, (a, b, _) in enumerate(edges):
            if k in used or at not in (a, b):
                continue
            used.add(k)
            order.append((k, at == b and a != b))
            at = a if at == b else b
            break
        else:
            return None
    return order


CHORD_KINK = 0.02       # curve_profile keeps the straight line between abutments meeting the approaches within this grade
CHORD_SHELF_M = 1.0     # m
CHORD_TOL = 0.35        # m a requirement may go short: 0.21 m of it margins, 6 m headroom to 5.86 m at worst


def _chord(s, g, need, z0, zL, g0, gL, max_grade, cap=None):
    """curve_profile's straight line or single parabola between the abutments (see there), or None. Pure."""
    L = float(s[-1])
    if L <= 0:
        return None
    t = s / L
    line = z0 + (zL - z0) * t
    gl = (zL - z0) / L
    if abs(gl) > max_grade:
        return None
    p = 4.0 * t * (1.0 - t)
    # (where the ground stands within CHORD_SHELF_M of it, an abutment's shelf, nothing under it is to be cleared: the
    # crossing's +-DECK_CLEAR_REACH_M corridor reached over the abutments of a 24 m overpass)
    on = g >= line - CHORD_SHELF_M
    shelf = (np.cumsum(~on) == 0) | (np.cumsum((~on)[::-1])[::-1] == 0)     # (from each end, while on it)
    if shelf.all():
        shelf[:] = False
    short = np.maximum(np.where(shelf, -np.inf, need - CHORD_TOL - line), g - line)
    h = 0.0
    inner = p > 1e-6
    if (short[~inner] > 1e-6).any():
        return None
    if (short[inner] > 0).any():
        h = float(np.max(short[inner] / p[inner]))
    # its grade out of each abutment, against the approach's there
    if abs(gl + 4.0 * h / L - g0) > CHORD_KINK or abs(gl - 4.0 * h / L - gL) > CHORD_KINK             or 4.0 * h / L > CHORD_KINK or abs(gl) + 4.0 * h / L > max_grade:
        return None
    z = line + h * p
    if cap is not None and not bool(np.all(z <= np.asarray(cap) + 1e-6)):
        return None
    return z


def curve_profile(s, g, req, z0, zL, g0=0.0, gL=0.0, max_grade=None, lift=None, iters=20, cap=None, crest_r=None):
    """One deck line's heights on a uniform grid s (0..L): from z0 to zL (the abutments), meeting the
    approach grades g0 (dz/ds just before s=0) and gL (just after L); at least req (the clearances) where
    the grade cap lets it, reached and left at DECK_DESIGN_GRADE (no steeper than max_grade from either end), joined by parabolic
    vertical curves; never below g + lift nor the straight line between the abutments; under cap (m, per point: a
    junction at grade's) where given. crest_r: the crest radius (m) the deck's road's design speed asks (DECK_K_SPEED:
    tried before today's curves). Pure."""
    max_grade = DECK_MAX_GRADE if max_grade is None else max_grade
    lift = DECK_CLEAR if lift is None else lift
    s = np.asarray(s, np.float64)
    L = s[-1]
    floor = np.asarray(g, np.float64) + lift
    req = np.maximum(np.asarray(req, np.float64), floor)
    cap = np.minimum(np.minimum(z0 + max_grade * s, zL + max_grade * (L - s)),
                     np.inf if cap is None else cap)        # (and under a junction at grade's own cap)
    line = z0 + (zL - z0) * s / max(L, 1e-9)    # never under the straight line between the abutments
    # the straight line between the abutments, or one parabola over it rising at most CHORD_KINK more steeply out of
    # each abutment, when that clears everything (the requirements within CHORD_TOL: they carry 0.21 m of margin;
    # the ground itself, which it may rest on) and meets both approaches within CHORD_KINK. The curve's floor stood
    # DECK_CLEAR over the approach ground beside each abutment and its smoothing crowned a 24 m overpass by 0.2-0.3 m
    # (I-275 by the Sunshine Skyway, 2026-10-27: "it just has a HUMP in the middle that's not necessary")
    chord = _chord(s, np.asarray(g, np.float64), np.asarray(req, np.float64) - lift, z0, zL, g0, gL, max_grade, cap)
    if chord is not None:
        return chord
    want = np.minimum(np.maximum(req, line), cap)
    want[0], want[-1] = z0, zL
    step = L / max(len(s) - 1, 1)
    # every curve length from long to the shortest allowed: of those holding the clearance (within 5 cm)
    # the one that rises least above what is needed (a long curve over a short clearance stretch had to
    # be lifted 14 m over the Fremont Bridge's 58 m), else the one falling least short
    best = None
    for kf in (1.0, 0.5, 0.25, 0.12, 0.067):
        z = _curve_try(s, want, cap, z0, zL, g0, gL, step, L, DECK_CURVE_K * kf, iters)
        short = float(np.max(want - z))
        over = float(np.max(z) - np.max(want))
        key = (0, over) if short <= 0.05 else (1, short)
        if best is None or key < best[0]:
            best = (key, z)
    if DECK_K_SPEED and crest_r is not None and np.isfinite(crest_r):
        # (the design speed's longer curves first: the first holding what today's best holds, no more than
        # DECK_K_OVER_M higher nor DECK_K_GRADE steeper; today's best when none does)
        top = float(np.max(best[1]))
        ds = np.maximum(np.diff(s), 1e-9)
        steep = float(np.max(np.abs(np.diff(best[1]) / ds))) if len(s) > 1 else 0.0
        for r in [crest_r * f for f in DECK_K_RUNGS if crest_r * f > DECK_CURVE_K]:
            z = _curve_try(s, want, cap, z0, zL, g0, gL, step, L, r, iters)
            short = float(np.max(want - z))
            if (short <= 0.05 or (best[0][0] == 1 and short <= best[0][1])) and float(np.max(z)) <= top + DECK_K_OVER_M \
                    and float(np.max(np.abs(np.diff(z) / ds))) <= steep + DECK_K_GRADE:
                log.debug("deck curve: R %.0f m (design speed's crest %.0f m)", r, crest_r)
                best = (None, z)
                break
    z = best[1].copy()
    return _lift_smooth(s, z, floor)                # the abutments stay on the approach road


def _tents(s, z, grade):
    """max over points i of z_i - grade * |s - s_i|: every requirement reached at `grade` and left at it
    (the deck rides low where nothing is under it, then climbs to what it must clear; earthfast.deck_tents). Pure."""
    import fast
    fast.require(141, "deck_tents")
    return fast._ef.deck_tents(np.ascontiguousarray(s, np.float64), np.ascontiguousarray(z, np.float64), float(grade))


def _curve_try(s, want, cap, z0, zL, g0, gL, step, L, K, iters):
    raise_ = np.zeros(len(s))
    z = want
    for _ in range(iters):
        pts = want + raise_
        pts[0], pts[-1] = z0, zL
        hull = np.minimum(_tents(s, pts, DECK_DESIGN_GRADE), cap)
        gr = np.diff(hull) / np.maximum(np.diff(s), 1e-9)
        # the whole crest's change (close hull corners act as one curve), or an end's
        A = max(float(np.max(gr) - np.min(gr)), abs(gr[0] - g0), abs(gr[-1] - gL))
        W = float(np.clip(K * A, max(DECK_CURVE_MIN, DECK_CURVE_KMIN * A), max(DECK_CURVE_MIN, 0.8 * L)))
        n = max(int(round(W / step)) | 1, 1)
        r = n // 2
        ext = np.r_[z0 - g0 * step * np.arange(r, 0, -1), hull, zL + gL * step * np.arange(1, r + 1)]
        sm = dnp.convolve(ext, np.ones(n) / n, mode="valid") if r else hull.copy()
        sm = sm + (z0 - sm[0]) + ((zL - sm[-1]) - (z0 - sm[0])) * (s / max(L, 1e-9))
        z = sm
        short = want - z
        short[0] = short[-1] = 0.0
        if short.max() <= 0.02:
            break
        # (not where the grade cap holds want down: no raise reaches it there, and raising it again and again
        # tented a 5 m hump past the cap onto the Vincent Thomas Bridge's span, 2026-10-28)
        raise_ += np.maximum(short, 0.0)
    return z



def _path_curve(lines, order, ground_fn, crossings, spans, clear, lift, max_grade, crest=None, ends=(None, None)):
    """curve_profile along one path of parts (order: [(part, reversed)]). ends: per end None (an abutment:
    the ground's height, the approach grade from the ground beyond it) or (z, grade dz/ds arriving) (a
    junction with a part already solved). Returns {part: heights}, the path's polyline (m, 2), its grid s,
    heights z. None if degenerate."""
    pts, off, info = [], 0.0, {}
    for k, rev in order:
        ln = np.asarray(lines[k], np.float64)[:, :2]
        a = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
        info[k] = (off, rev, a)
        seq = ln[::-1] if rev else ln
        pts.append(seq if not pts else seq[1:])
        off += a[-1]
    P = np.concatenate(pts)
    S = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(P, axis=0).T))]
    L = S[-1]
    if L < 1.0 or len(P) < 2:
        return None
    # A rotation can put an integral length a few ulps above its metre station.
    n = max(int(math.ceil(L / DECK_CURVE_STEP - 1e-9)), 2)
    s = np.linspace(0.0, L, n + 1)
    xy = np.c_[dnp.interp(s, S, P[:, 0]), dnp.interp(s, S, P[:, 1])]

    def to_s(k, arc):
        o, rev, a = info[k]
        return o + (a[-1] - arc if rev else arc)
    t0 = (P[0] - P[1]) / max(dnp.hypot(*(P[0] - P[1])), 1e-9)
    t1 = (P[-1] - P[-2]) / max(dnp.hypot(*(P[-1] - P[-2])), 1e-9)
    out_pts = np.array([P[0] + t0 * 12.0, P[-1] + t1 * 12.0])
    gz = np.asarray(ground_fn(np.r_[xy, out_pts]), np.float64)
    g, go = gz[:len(s)], gz[len(s):]
    if ends[0] is None:
        z0, g0 = float(g[0]), float(np.clip((g[0] - go[0]) / 12.0, -APPROACH_GRADE, APPROACH_GRADE))
    else:
        z0, g0 = ends[0]
    if ends[1] is None:
        zL, gL = float(g[-1]), float(np.clip((go[1] - g[-1]) / 12.0, -APPROACH_GRADE, APPROACH_GRADE))
    else:
        zL, gL = ends[1]
    req = g + lift
    junction = np.full(len(s), np.inf)
    for cr in crossings:
        k, arc, zc = cr[:3]
        own = not _road_crossing(cr)
        cl = cr[3] if len(cr) > 3 and cr[3] is not None else clear
        if k in info:
            sc = to_s(k, arc)
            # a road by an abutment the deck cannot get AT_GRADE_M over is a junction at grade (the intersection a
            # ramp climbs from: deck_profile_once's rule): no requirement, the deck leaves the road's height
            d_end = min(sc if ends[0] is None else np.inf, L - sc if ends[1] is None else np.inf)
            if not own and d_end <= AT_GRADE_REACH_M and                     min(z0, zL) + DECK_MAX_GRADE * d_end < zc + AT_GRADE_M:
                junction = np.minimum(junction, zc + DECK_MAX_GRADE * np.abs(s - sc))
                continue
            # (upstream's full-headroom corridor, DECK_CLEAR_REACH_M either side, and the curve's 5 cm acceptance
            # taken up front: the corridor came out 4 cm short, test_bridge_clearance)
            m = np.abs(s - sc) <= max(DECK_ROAD_HALF, DECK_CLEAR_REACH_M if not own else 0.0) + 1e-8
            req[m] = np.maximum(req[m], zc + cl + (0.06 if not own else 0.0))
    for k, a0, a1, zmin in spans:
        if k in info:
            x0, x1 = sorted((to_s(k, a0), to_s(k, a1)))
            m = (s >= x0 - 1e-8) & (s <= x1 + 1e-8)
            req[m] = np.maximum(req[m], zmin)
    z = curve_profile(s, g, req, z0, zL, g0, gL, max_grade, lift, cap=junction, crest_r=_path_crest(info, crest))
    out = {}
    for k, rev in order:
        o, r, a = info[k]
        out[k] = dnp.interp(o + (a[-1] - a if r else a), s, z)
    return out, xy, s, z


def _path_crest(info, crest):
    """The crest radius (m) of a path of parts (info: {part: (offset, reversed, arcs)}): its longest part's (the
    lowest index of equals), None without crest. Pure."""
    if crest is None or not info:
        return None
    k = min(info, key=lambda q: (-float(info[q][2][-1]), q))
    r = crest[k]
    return None if r is None else float(r)


# Fast-road bridge ends (ski ramps, 2026-11-17): a motorway's or trunk's branched chain has as its trunk a line a car
# drives through it, never a path that turns back at a joint (up one carriageway's deck, back down its twin's). The
# trunk was the path carrying the highest requirement, then the longest: the A6 / A81 viaduct at Kreuz Weinsberg
# (49.1549 N 9.2993 E, GitHub #1176) became a U through its two carriageways (the road continuing from an abutment at
# grade counts as one), held at its south abutment's height, and its north spans fell 3.7 m in their 45 m (11 %, 1.4 g
# at 130 km/h) as branches. BNE_FAST_DECK_ENDS=on.
FAST_DECK_ENDS = os.environ.get("BNE_FAST_DECK_ENDS", "off") == "on"
FAST_DECK_CLASSES = ("motorway", "trunk")
TURN_BACK_COS = 0.0         # a path turning more than 90 degrees at a joint turns back
TURN_LOOK_M = 10.0          # m along each part its direction at the joint is read over


def _dir_at(ln, start):
    """Unit direction (2,) out of polyline ln (k, 2+) at its start (start True: into it) or into its end, read over
    TURN_LOOK_M. Pure."""
    p = np.asarray(ln, np.float64)[:, :2]
    if not start:
        p = p[::-1]
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(p, axis=0).T))]
    t = min(TURN_LOOK_M, float(s[-1]))
    q = np.array([dnp.interp(t, s, p[:, 0]), dnp.interp(t, s, p[:, 1])])
    u = (q - p[0]) if start else (p[0] - q)
    n = float(dnp.hypot(*u))
    return u / n if n > 1e-9 else np.zeros(2)


def _deck_paths(lines, nodes, edges, need, fast_ends):
    """Rank all abutment pairs using one shortest-path tree per source abutment."""
    import fast
    fast.require(574, "deck_paths")
    tangents = [(_dir_at(ln, True), -_dir_at(ln, False)) for ln in lines] if fast_ends else None
    return fast._ef.deck_paths(len(nodes), [(a, b, s[-1], need.get(k, -np.inf))
                                            for k, (a, b, s) in enumerate(edges)], tangents, TURN_BACK_COS)


def deck_curve(lines, ground_fn, crossings=(), spans=(), clear=None, lift=None, max_grade=None, pins=None, crest=None,
               fast=False):
    """Deck heights (one array per part) of a bridge chain by curve_profile. A chain of parts in one line is
    solved as one profile; a branched chain (ramps leaving a viaduct) as its longest abutment-to-abutment
    line first, then each remaining branch from the solved deck it leaves (its height and grade there) to
    its own abutment or the deck it rejoins. None when the chain has no abutment (a closed loop). crossings:
    (part, arc m, height under it[, its own clearance]) roads and water under it (held `clear`, or their own
    clearance, over +-DECK_ROAD_HALF); spans: (part, arc from, arc to, min deck height). pins: joints at ground
    roads, split into independent abutments in the graph without moving the mapped geometry. fast: a motorway's or
    trunk's chain (FAST_DECK_ENDS): a trunk turning back at a joint comes after every other. Pure given
    ground_fn."""
    clear = DECK_ROAD_CLEAR if clear is None else clear
    lift = DECK_CLEAR if lift is None else lift
    if not lines:
        return None
    args = (ground_fn, crossings, spans, clear, lift, max_grade, crest)
    graph = _curve_graph(lines, pins)
    order = _simple_path(lines, graph)
    if order is not None:
        got = _path_curve(lines, order, *args)
        return None if got is None else [got[0][k] for k in range(len(lines))]
    nodes, edges, adj = graph
    # parts not joined at all (a chain also holds the decks crossing it, solved together for the deck-over-deck
    # rule): each joined group on its own (2026-10-19: one crossing deck sent a whole interchange to the legacy
    # profile)
    comp = list(range(len(nodes)))

    def find(a):
        while comp[a] != a:
            comp[a] = comp[comp[a]]
            a = comp[a]
        return a
    for a, b, _ in edges:
        comp[find(a)] = find(b)
    groups = {}
    for k, (a, _, _) in enumerate(edges):
        groups.setdefault(find(a), []).append(k)
    if len(groups) > 1:
        out = [None] * len(lines)
        for ks in groups.values():
            idx = {k: i for i, k in enumerate(ks)}
            sc = None if crest is None else [crest[k] for k in ks]
            sub = deck_curve([lines[k] for k in ks], ground_fn,
                             [(idx[cr[0]],) + tuple(cr[1:]) for cr in crossings if cr[0] in idx],
                             [(idx[k], a0, a1, z) for k, a0, a1, z in spans if k in idx], clear, lift, max_grade, pins,
                             sc, fast)
            if sub is None:
                sub = deck_profile_once([lines[k] for k in ks], ground_fn,
                                        [(idx[cr[0]],) + tuple(cr[1:]) for cr in crossings if cr[0] in idx], clear, None,
                                        lift, pins=pins, crest=sc, fast=fast)
                if bridge_profile_mode() == "curve" and sub is not None and any(
                        s is None for s in sub):
                    return None
            for k, z in zip(ks, sub):
                out[k] = z
        return out
    out = [None] * len(lines)
    solved = {}                                 # node -> (z, [(unit tangent arriving, grade along it)])

    def record(order, s, z, xy):
        """The solved path's nodes: their heights and the tangents / grades arriving there both ways."""
        node_s = 0.0
        seq = []
        for k, rev in order:
            a, b, es = edges[k]
            seq.append((a if not rev else b, node_s))
            node_s += es[-1]
        last_k, last_rev = order[-1]
        seq.append((edges[last_k][1] if not last_rev else edges[last_k][0], node_s))
        gr = np.gradient(z, s)
        tg = np.gradient(xy, s, axis=0)
        for nd, sn in seq:
            j = int(np.clip(np.searchsorted(s, sn), 0, len(s) - 1))
            t = tg[j] / max(dnp.hypot(*tg[j]), 1e-9)
            zz, lst = solved.get(nd, (float(dnp.interp(sn, s, z)), []))
            lst += [(t, float(gr[j])), (-t, -float(gr[j]))]
            solved[nd] = (zz, lst)

    def end_of(node, direction):
        """(z, grade arriving) for a path leaving / reaching a solved node in this unit direction."""
        z, lst = solved[node]
        t, gr = max(lst, key=lambda tg: float(dnp.dot(tg[0], direction)))
        return (z, gr)

    # the trunk: of the abutment-to-abutment paths, the one carrying the highest requirement (the span over the
    # river: solved first, so a branch never pins it low), then the longest. (2026-10-19: the Crescent City
    # Connection's river decks were branches of a longer, low line through the approaches and stayed 17 m up)
    need = {}
    for cr in crossings:
        k, zc = cr[0], cr[2]
        cl = cr[3] if len(cr) > 3 and cr[3] is not None else clear
        need[k] = max(need.get(k, -np.inf), zc + cl)
    for k, _, _, zmin in spans:
        need[k] = max(need.get(k, -np.inf), zmin)
    paths = _deck_paths(lines, nodes, edges, need, fast)
    if not paths:
        return None
    for i, order in enumerate(paths):
        k0, r0 = order[0]
        start = edges[k0][1] if r0 else edges[k0][0]
        kl, rl = order[-1]
        end = edges[kl][0] if rl else edges[kl][1]
        e0 = e1 = None
        if i:
            ln0 = np.asarray(lines[k0], np.float64)[:, :2]
            ln0 = ln0[::-1] if r0 else ln0
            d0 = (ln0[1] - ln0[0]) / max(dnp.hypot(*(ln0[1] - ln0[0])), 1e-9)
            e0 = end_of(start, d0)
            if end in solved:
                lnl = np.asarray(lines[kl], np.float64)[:, :2]
                lnl = lnl[::-1] if rl else lnl
                d1 = (lnl[-1] - lnl[-2]) / max(dnp.hypot(*(lnl[-1] - lnl[-2])), 1e-9)
                z1, g1 = end_of(end, d1)
                e1 = (z1, g1)
        got = _path_curve(lines, order, *args, ends=(e0, e1))
        if got is None:
            return None
        res, xy, s, z = got
        for k, v in res.items():
            out[k] = v
        record(order, s, z, xy)
    return out


DECK_EASE_M = 24.0      # m, the moving average run over each part after the merges (deck_profile, curve mode)


def _ease(lines, zs, ground_fn, lift=None):
    """Each part's heights after _merge_overlaps / the deck-over-deck rounds, run through a DECK_EASE_M moving
    average on a 1 m grid with its end heights kept (a linear correction) and never under the ground + lift:
    blending a part with its neighbour where their surfaces overlap left 2.5-4.3 % grade changes between deck
    points (Steel, Broadway, 2026-10-19). Pure given ground_fn."""
    lift = DECK_CLEAR if lift is None else lift
    out = []
    for ln, z in zip(lines, zs):
        z = np.asarray(z, np.float64)
        if len(z) < 3 or not np.isfinite(z).all():
            out.append(z)
            continue
        xy = np.asarray(ln, np.float64)[:, :2]
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
        L = s[-1]
        n = int(round(DECK_EASE_M))
        if L < 2 * n:
            out.append(z)
            continue
        g = np.arange(0.0, L + 1e-9, 1.0)
        zg = dnp.interp(g, s, z)
        r = n // 2
        ext = np.r_[2 * zg[0] - zg[r:0:-1], zg, 2 * zg[-1] - zg[-2:-r - 2:-1]]
        sm = dnp.convolve(ext, np.ones(2 * r + 1) / (2 * r + 1), mode="valid")
        sm = sm + (zg[0] - sm[0]) + ((zg[-1] - sm[-1]) - (zg[0] - sm[0])) * g / L
        zz = dnp.interp(s, g, sm)
        gz = np.asarray(ground_fn(xy), np.float64) + lift
        zz[0], zz[-1] = z[0], z[-1]
        out.append(_lift_smooth(s, zz, gz))
    return out


LIFT_GRADE = 0.03       # _lift_smooth: a lift over the ground is run out along the deck at this grade ...
LIFT_EASE_M = 40.0      # ... and rounded over this many m
LIFT_END_GRADE = 0.01   # by an abutment the floor rises from the abutment no faster than this


def _lift_smooth(s, z, floor, iters=8):
    """z (heights at arcs s) raised to at least floor between its ends. The required *addition* to z runs out at
    LIFT_GRADE and is rounded over LIFT_EASE_M. Spreading absolute floor heights instead turned a legitimate 5 %
    uphill deck into a 3 % envelope held metres above its low abutment, then reset that end in one step.
    The ends keep their heights; whatever the rounding leaves short is clamped last. Pure."""
    s = np.asarray(s, np.float64)
    z = np.array(z, np.float64)
    floor = np.asarray(floor, np.float64)
    if len(z) < 3 or s[-1] <= 0:
        z[1:-1] = np.maximum(z[1:-1], floor[1:-1])
        return z
    # Uniform and end-inclusive: tiny rotation/length roundoff must not add an almost-zero final interval.
    g = np.linspace(0.0, s[-1], max(1, int(math.ceil(s[-1] - 1e-9))) + 1)
    zg = dnp.interp(g, s, z)
    # Within LIFT_EASE_M / 2 of an abutment, limit the lift to the landing grade,
    # but never put the deck under the ground itself.
    def bounded_floor(at, levels):
        d0, d1 = at, s[-1] - at
        cap = np.minimum(np.where(d0 < LIFT_EASE_M / 2 - 1e-8, z[0] + LIFT_END_GRADE * d0, np.inf),
                         np.where(d1 < LIFT_EASE_M / 2 - 1e-8, z[-1] + LIFT_END_GRADE * d1, np.inf))
        return np.maximum(np.minimum(levels, cap), levels - DECK_CLEAR)
    fg = bounded_floor(g, dnp.interp(g, s, floor))
    fs = bounded_floor(s, floor)
    r = int(LIFT_EASE_M // 2)
    inner = np.ones(len(g), bool)
    inner[0] = inner[-1] = False
    if not (fg[inner] > zg[inner] + 0.01).any() and not (fs[1:-1] > z[1:-1] + 0.01).any():
        out = np.array(z)
        out[1:-1] = np.maximum(out[1:-1], np.maximum(fs, dnp.interp(s, g, fg))[1:-1])
        return out
    # The metre grid can straddle a terrain peak sampled at a mapped vertex.
    # Feed each original requirement into both bracketing grid points before
    # smoothing, rather than losing it in the interpolation to and from g.
    source = s[1:-1]
    hi = np.minimum(np.searchsorted(g, source), len(g) - 1)
    left = np.maximum(hi - 1, 0)
    at_left = np.abs(g[left] - source) < 1e-9
    at_right = np.abs(g[hi] - source) < 1e-9
    lo = np.where(at_right, hi, left)
    hi = np.where(at_left, left, hi)
    want = np.maximum(fg - zg, 0.0)
    source_want = np.maximum(fs[1:-1] - z[1:-1], 0.0)
    np.maximum.at(want, lo, source_want)
    np.maximum.at(want, hi, source_want)
    addition = np.zeros_like(zg)
    for _ in range(iters):
        cone = _tents(g, np.where(inner, want, -np.inf), LIFT_GRADE)
        tgt = np.maximum(cone, 0.0)
        ext = np.r_[np.full(r, tgt[0]), tgt, np.full(r, tgt[-1])]
        addition = dnp.convolve(ext, np.ones(2 * r + 1) / (2 * r + 1), mode="valid")
        addition[0], addition[-1] = 0.0, 0.0
        zz = zg + addition
        short = np.where(inner, fg - zz, 0.0)
        source_short = np.maximum(fs[1:-1] - z[1:-1] - dnp.interp(source, g, addition), 0.0)
        if max(short.max(), source_short.max()) <= 0.01:
            break
        increase = np.maximum(short, 0.0)
        np.maximum.at(increase, lo, source_short)
        np.maximum.at(increase, hi, source_short)
        want += increase
    # Interpolate only the lift: resampling the solved profile itself could
    # lower an existing peak and lose its clearance at a mapped station.
    out = z + dnp.interp(s, g, addition)
    out[0], out[-1] = z[0], z[-1]
    ff = np.maximum(fs, dnp.interp(s, g, fg))
    out[1:-1] = np.maximum(out[1:-1], ff[1:-1])
    return out




DECK_SIGMA = 12.0       # m, deck profile smoothing (at least) ...
DECK_SIGMA_SHARE = 25.0  # ... a 25th of the part's length ...
DECK_SIGMA_MAX = 40.0   # ... at most


DECK_CURVE_R = 300.0    # m: _curve_deck's vertical radius


def _curve_deck(s, z, floor, cap, crest_r=None):
    """The deck profile z (at arcs s) projected onto its bounds [min(floor, cap), cap] and a change of grade of at most
    1/300 per metre (a 300 m vertical radius), its ends pinned; z itself when the map's constraints cannot all hold.
    Only bridge decks use this (wyo-backroads, PR #374: I-80 over Otto Road's 6 % crests). DECK_K_SPEED with crest_r
    (m, the road's design speed's crest radius): that radius, then DECK_K_RUNGS' shares of it, the first its bounds
    allow before 300 m. Pure."""
    import fast
    f64 = np.float64
    if DECK_K_SPEED and crest_r is not None and np.isfinite(crest_r) and crest_r > DECK_CURVE_R:
        fast.require(390, "curve_deck_radii")
        radii = [float(crest_r) * f for f in DECK_K_RUNGS if float(crest_r) * f > DECK_CURVE_R] + [DECK_CURVE_R]
        got, _k = fast._ef.curve_deck_radii(np.ascontiguousarray(s, f64), np.ascontiguousarray(z, f64),
                                            np.ascontiguousarray(floor, f64), np.ascontiguousarray(cap, f64),
                                            np.asarray(radii, f64))
        return got
    fast.require(83, "curve_deck")      # (Dykstra's projections, up to 2000 rounds: ~170 ms a deck in Python)
    return fast._ef.curve_deck(np.ascontiguousarray(s, f64), np.ascontiguousarray(z, f64),
                               np.ascontiguousarray(floor, f64), np.ascontiguousarray(cap, f64))


def _no_sag(s, z):
    """The upper concave hull of the profile (s, z) at s: every dip between two higher points filled with the
    straight grade between them. Pure."""
    hull = []
    for p in zip(s, z):
        while len(hull) >= 2:
            (x1, y1), (x2, y2) = hull[-2], hull[-1]
            if (x2 - x1) * (p[1] - y1) - (y2 - y1) * (p[0] - x1) >= 0:      # hull[-1] under the chord: dropped
                hull.pop()
            else:
                break
        hull.append(p)
    hx, hy = zip(*hull)
    return dnp.interp(s, hx, hy)


def _dedupe(xy, tol=0.5):
    """A polyline without points closer than tol m to the previous one (ends kept). Pure."""
    import fast
    fast.require(66, "dedupe_polyline")     # (the Rust loop: 14-21 CPU-s a Deck teleport in each road process)
    xy = np.asarray(xy, np.float64)
    return xy[fast._ef.dedupe_polyline(xy, float(tol))]


def _ground_envelope(s, g, grade, curve=0.0):
    """The least profile over the ground heights g (at arcs s) that falls from each no faster than grade * d + curve *
    d^2 at d m from it: max_j g_j - grade |s - s_j| - curve (s - s_j)^2. Pure."""
    s, g = np.asarray(s, np.float64), np.asarray(g, np.float64)
    out = np.full(len(s), -np.inf)
    for i0 in range(0, len(s), 512):        # (in blocks: a long chain's (n, n) would be large)
        d = np.abs(s[None, :] - s[i0:i0 + 512, None])
        out = np.maximum(out, (g[i0:i0 + 512, None] - grade * d - curve * d * d).max(axis=0))
    return out


def _smooth_pinned(z, step, sigma):
    """Gaussian smoothing that keeps both end values and the trend at the ends (the profile is
    point-reflected about each end: plain mirroring pulled a hump's height into its pinned ends and
    made 15 % steps there). Pure."""
    z = np.asarray(z, np.float64)
    r = int(math.ceil(3 * sigma / step))
    r = min(r, len(z) - 1)
    if r < 1:
        return z.copy()
    k = dnp.exp(-0.5 * dnp.sq(np.arange(-r, r + 1) * step / sigma))
    k /= k.sum()
    pad = np.r_[2 * z[0] - z[r:0:-1], z, 2 * z[-1] - z[-2:-r - 2:-1]]
    out = dnp.convolve(pad, k, mode="valid")
    out[0], out[-1] = z[0], z[-1]
    return out


PIN_M = 1.0             # m: a ground road's end this near a joint of decks makes the joint an abutment (_pin) ...
PIN_ROAD_M = 20.0       # ... a road at least this long (a shorter piece between decks is a gap in the map's bridge tags)


def _curve_graph(lines, pins):
    """The deck graph with each incident end at a ground pin its own abutment.

    Splitting by displacing endpoints east could join a different nearby deck instead, leaving the real
    junction elevated. It also changed arc lengths and approach tangents according to part order and bearing.
    Only connectivity changes here; clearance arcs and physical/rendered polylines keep their mapped positions.
    """
    nodes, edges, adj = _chain_graph(lines)
    if pins is None or not len(pins):
        return nodes, edges, adj
    deg = np.array([len(neighbours) for neighbours in adj])
    pinned = _pin(nodes, deg, pins)
    split = (deg > 1) & (pinned == 1)
    if not split.any():
        return nodes, edges, adj
    seen = set()
    out = []
    for a, b, s in edges:
        ends = []
        for nd in (a, b):
            if split[nd]:
                if nd in seen:
                    nodes.append(nodes[nd])
                    ends.append(len(nodes) - 1)
                    continue
                seen.add(nd)
            ends.append(nd)
        out.append((ends[0], ends[1], s))
    adj = [[] for _ in nodes]
    for a, b, s in out:
        adj[a].append((b, s[-1]))
        adj[b].append((a, s[-1]))
    return nodes, out, adj


def _pin(nodes, deg, pins):
    """deg with the joints at pins made ends (1): abutments, held at the ground. Two motorway decks met at a node the
    motorway went on from on the ground; taken for a joint of decks it stood 3.9 m over the road it ran on to, a wall
    (the Four Level Interchange, Los Angeles, 2026-10-27). Pure."""
    if pins is None or not len(pins):
        return deg
    P = np.asarray(pins, np.float64).reshape(-1, 2)
    deg = deg.copy()
    for i, nd in enumerate(nodes):
        if deg[i] > 1 and (dnp.hypot(P[:, 0] - nd[0], P[:, 1] - nd[1]) < PIN_M).any():
            deg[i] = 1
    return deg


def deck_heights(lines, end_z, pins=None):
    """Deck heights of chained bridge parts. lines: polylines (k, 2) in metres (one per bridge part);
    parts sharing an end point (within 0.5 m) are joined. end_z(xy (m, 2)) -> heights of the ground at
    the abutments (chain ends: points used by one part only). A joint's height is the abutments' heights weighted by
    1 / their distance along the chain, and each part runs straight between its two ends (between two abutments: a
    straight line). Weighting every point, a part from an abutment to a joint of three parts rose ~16 % off its
    abutment and flattened toward the joint, 38 % once smoothed: US-24's deck near Buena Vista CO, 1.1 m up in its
    first 3 m, 2026-10-27. Returns one height array per line. Pure given end_z."""
    if not lines:
        return []
    edges, ez, dist = _end_dists(lines, end_z, pins)
    out = []

    def weighted(dk):
        num, den = np.zeros(len(dk[0])), np.zeros(len(dk[0]))
        for k, d in enumerate(dk):
            ok = np.isfinite(d)
            w = np.where(ok, 1.0 / np.maximum(d, 1e-6), 0.0)
            num += w * np.where(ok, ez[k], 0.0)
            den += w
        return np.where(den > 0, num / np.maximum(den, 1e-12), np.nan)
    for a, b, s in edges:
        if not dist:                            # a closed loop: no abutment known
            out.append(np.full(len(s), np.nan))
            continue
        za, zb = weighted([np.array([d[a], d[b]], np.float64) for d in dist])
        if np.isfinite(za) and np.isfinite(zb) and s[-1] > 0:
            out.append(za + (zb - za) * (s / s[-1]))
        else:
            out.append(weighted([np.minimum(d[a] + s, d[b] + (s[-1] - s)) for d in dist]))
    return out


def _end_dists(lines, end_z, pins=None):
    """The chain of lines (joined at end points within 0.5 m): its edges (start node, end node, arc (k,)),
    the heights end_z gives at its ends (points of one line only) and per end the distance along the chain
    to every node. Pure given end_z."""
    join, nodes = _EndJoin(), []

    def node(p):
        k = join(p)                                                 # 0.5 m
        if k == len(nodes):
            nodes.append(np.asarray(p[:2], np.float64))
        return k
    edges = []
    for ln in lines:
        seg = dnp.hypot(*np.diff(ln[:, :2], axis=0).T)
        s = np.r_[0.0, np.cumsum(seg)]
        edges.append((node(ln[0]), node(ln[-1]), s))
    deg = np.zeros(len(nodes), int)
    adj = [[] for _ in nodes]
    for a, b, s in edges:
        deg[a] += 1
        deg[b] += 1
        adj[a].append((b, s[-1]))
        adj[b].append((a, s[-1]))
    deg = _pin(nodes, deg, pins)
    ends = [i for i in range(len(nodes)) if deg[i] == 1]
    ez = np.asarray(end_z(np.array([nodes[i] for i in ends]).reshape(-1, 2)), np.float64) if ends else np.zeros(0)
    import heapq
    dist = []                                   # per end: distance along the chain to every node
    for e in ends:
        d = np.full(len(nodes), np.inf)
        d[e] = 0.0
        q = [(0.0, e)]
        while q:
            dd, u = heapq.heappop(q)
            if dd > d[u]:
                continue
            for v, w in adj[u]:
                if dd + w < d[v]:
                    d[v] = dd + w
                    heapq.heappush(q, (dd + w, v))
        dist.append(d)
    return edges, ez, dist


TUNNEL_COVER = 8.0      # m from the floor up to the ground over it wanted inside a tunnel (the tube's 6.5 m and rock)
TUNNEL_GRADE = 0.05     # a tunnel floor falls no steeper than this from a portal
TUNNEL_STEP = 4.0       # m between tunnel profile points
TUNNEL_WET_SHARE = 0.25 # a tunnel part with more of its points under water is left out (TunnelProfiles.wet)
TUNNEL_WET_COVER_M = 60.0   # m: water this far over the chain's lower portal is no underwater tunnel's (_mark_drowned)
TUNNEL_WET_RUN_M = 20.0 # ... and a tunnel chain passing under water this far away from its ends (_mark_drowned)
# (BNE_ROADSYS=surface, earthfast 654) An underwater tunnel's part is never open for want of cover inside its mapped
# extent (earthfast tunnel_underwater_kinds): a full tube where TUNNEL_COVER is over it, a low box elsewhere, a full run
# shorter than UNDERWATER_FULL_MIN_M a box too. Off (the default mode): open below TUNNEL_COVER as before (Fort
# McHenry's 1,100-1,250 ft open trenches from both portals, 2026-11-26)
UNDERWATER_BOX = roadsys.SURFACE
UNDERWATER_FULL_MIN_M = 30.0
# (BNE_ROADSYS=surface, earthfast 654) A tunnel network read as a fixpoint of its own cells, every piece once
# (TunnelProfiles._resolve_canon): the same network, parts and keys from whichever part and cell. Off: as before.
TUNNEL_CANON = roadsys.SURFACE
TUNNEL_COPY_TOL_M = 1.0     # m: a copy's points this near another copy's line lie on it (copies differ by <= 0.33 m)
TUNNEL_COPY_SHARE = 0.5     # ... for this share of the shorter one's points: one piece
TUNNEL_HALO_M = 20.0        # m round a network's parts whose cells are read too (a part beside or crossing them)
TUNNEL_CANON_PASSES = 8
TUNNEL_CANON_CELLS = 24
_ALIAS_LOCK = threading.Lock()  # (TunnelProfiles' merged-copy tables: a leaf lock, taken with others held)
TUNNEL_OPEN_COVER = 4.0 # m: a 'tunnel' whose ground nowhere rises this far over the straight line between its portals
                        # is an underpass in the open (under a bridge the map does not draw as a deck over it): a road
                        # on the ground, no tube, portals or holes (Central Park's 86th Street Transverse under its
                        # park bridges got portal frames standing in the open, the user's report 2026-10-17). Between it
                        # and TUNNEL_COVER: a low arch (a park's stone bridge over a sunken road, Central Park's West
                        # Drive over the 86th Street Transverse: 3.4 m clearance under ~1.5 m of arch and soil):
                        # straight between its portals, its tube as high as the ground over it allows (TUNNEL_SOIL_M
                        # under it, at least TUNNEL_LOW_H), of stone (roadmesh.tunnel)
PORTAL_LOOK_M = 12.0    # m inside a portal where the ground over it is read for its face's height ...
PORTAL_GROUND_M = 0.5   # ... which reaches this far over that ground ...
PORTAL_UP_MIN = 1.0     # ... and at least this far over the vault
SECTION_MIN_M = 8.0     # m: a tunnel's covered sections and the open gaps between them at least this long
FULL_MIN_M = 60.0       # a covered section reaching TUNNEL_COVER is a full tunnel (a rock tube) if it is this long or
FULL_DEEP_M = 16.0      # has this much ground over it somewhere; shorter and shallower, an underpass under an embankment:
                        # a low arch, the ground built up over it (a 31 m underpass under the E6 in Norway with 8.6 m of
                        # embankment over it stood as a bare 6.8 m concrete tube on the ground beside the road, GitHub #2)
TUNNEL_SOIL_M = 1.0     # m of arch and soil kept over a low tunnel's vault
ARCH_SIZE_SKIP_M = 5.0  # m at a low arch's mouths left out when its height is sized from the cover over it
ROAD_CAP_JOIN_M = 20.0  # a road with an end this near a low arch's mouth joins it (its own road going on), not one over it
ROAD_CAP_GAP_M = 0.5    # m a low arch's stone top stops short of a carriageway over its mouth ...
ROAD_CAP_OVER_M = 1.0   # ... and its portal face reaches at most this far over that road
CHAIN_PINS = os.environ.get("BNE_TUNNEL_CHAINS", "on") != "off"   # a tunnel's joints from its whole network
PORTAL_RUN_ON = os.environ.get("BNE_TUNNEL_PORTAL_RUN", "off") == "on"   # portal_cover from the inside out (off:
# the ramps of the drivability replays at Casagranda and Riva steepened; a buried tunnel skips portal_cover anyway)
BURY_ON = os.environ.get("BNE_TUNNEL_BURY", "on") != "off"   # a tunnel under flat ground buried (tunnel_side_ground)
BURY_SIDE_M = 8.0       # m past a tunnel's carriageway edge where the ground beside it is read (a cutting / flat) ...
BURY_SIDE_STEP_M = 8.0  # ... and every this far on, BURY_SIDE_N times in all (64 m past the first): a trench wider than
BURY_SIDE_N = 9         # the first read is found by its walls (earthfast.tunnel_side_ground: I-395's cut through
BURY_WALL_M = 2.5       # Washington is 45-75 m across; the ground stepping up this much from one read to the next)
BURY_TRENCH_JOIN_M = 60.0   # m: a stretch this short between two trench stretches is in the trench (a lid, a bridge)
BURY_FLAT_M = 2.0       # m: the ground beside within this of the ground over the line: flat (not a cutting or a slope)
BURY_GRADE = 0.06       # the ramps down to a buried tunnel's floor and back
BURY_NEED_M = 6.5       # m a buried tunnel's floor lies under the ground over it: a concrete box (MAJOR_LOW_H) and its
                        # roof and soil (8.5 m for a full tube dug the replays' lid junctions 2-3 m under their trenches)
BURY_RUN_M = 150.0      # m of flat ground the hull leaves open, at least, to bury a tunnel under it (shorter: a box
                        # under a shallow mound, Goeschenen's, portal_cover)
BURY_OPEN_M = 6.0       # m: a buried tunnel is covered where its box (MAJOR_LOW_H) fits under the ground with soil over
                        # it; up to there the ramp is an open trench (a 5 m box under 4 m of street stood through it)
GAP_CLOSE_M = 40.0      # m: an open gap this short between two covered sections of a tunnel is covered ...
GAP_TRENCH_M = 3.0      # ... unless the ground beside it stands this far over the line (a cutting: daylight)
BURY_CLASSES = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary",
                "secondary_link", "tertiary", "tertiary_link"}
ROAD_OVER_ON = os.environ.get("BNE_TUNNEL_ROAD_OVER", "on") != "off"  # cover_roads: only roads over the tunnel's level
BORE_FIT = os.environ.get("BNE_TUNNEL_BORE_FIT", "on") != "off"   # a tube no taller than the room under a road over it
BORE_FIT_M = 0.7        # m kept between a tube's vault and a road over it (arch_raise's soil + 0.1)
BORE_FIT_MAX_M = 250.0  # m: covered sections up to this long are fitted under the roads over them
TUNNEL_FULL_H = 6.8     # m: roadmesh.TUNNEL_H (a full tube's height: the shorter ones are kept in heights)
CHAIN_PORTAL_M = 3.0    # m: a tunnel part's end this near its own road's ground part is a portal (_chain_pins) ...
CHAIN_END_M = 1.0       # ... or this near another ground road's end, or on one running on in line with it
CHAIN_JOIN_M = 1.5      # m: tunnel parts' ends this near one another are one joint of the network
PORTAL_TAIL_N = 9       # a part's last points (DECK_STEP apart: ~32 m) where a road it was carried past ends
CHAIN_INLINE_COS = 0.87 # (within 30 degrees)
TUNNEL_LOW_H = 3.6      # m: the lowest tube (floor to vault)
MAJOR_LOW_H = 5.0       # m: ... on a major road (CONCRETE_WALL_CLASSES: road tunnels clear ~4.5 m, a truck ~4 m)
# A covered section (a low arch or a tube) goes on along the tunnel until every ground road crossing over it within
# TUNNEL_ROAD_REACH_M of its ends is covered, its carriageway and TUNNEL_ROAD_CLEAR_M past it (along the tunnel: / the
# sine of the crossing angle, at least TUNNEL_ROAD_MIN_SIN). On lidar each carriageway of a divided motorway over an
# underpass is its own embankment: the arch under one was 8 m long under 13 m of lanes, its mouths and terrain holes
# in them (GitHub #450, the A-7 near Málaga).
TUNNEL_ROAD_CLEAR_M = 2.0
TUNNEL_ROAD_MIN_SIN = 0.35
TUNNEL_ROAD_REACH_M = 15.0


PORTAL_SHALLOW_COVER_M = 1.5    # m: a major road's open end run with at least this much ground over its floor is covered


def portal_cover(kinds, cover, spec, s=None):
    """kinds with a major road's (CONCRETE_WALL_CLASSES) open run at either end of its tunnel covered (a low arch, in
    concrete: roadmesh) where the median ground over its floor is PORTAL_SHALLOW_COVER_M or more: the map's portal is a
    cut-and-cover box under shallow ground there (the Gotthard road tunnel's north portal under the meadow at
    Goeschenen stood 90 m further in, an open cut before it, 2026-10-28). BNE_TUNNEL_PORTAL_RUN=on: covered only from
    the section it leads into outwards while that ground lasts (I-395's ramp out of a Washington street stood as a 5 m
    box across the street it leaves; off by default: it steepened the ramps of the Casagranda and Riva replays, and a
    buried city tunnel skips portal_cover anyway). Park roads keep their open cuts (Central Park's transverses). A run
    shorter than SECTION_MIN_M (s: the samples' arc) is the section it leads into instead: a 4 m low arch before
    CA-1's northbound Tom Lantos tube had a 5 m tube's portal face, the 6.8 m tube's terrain hole right behind it open
    above that face, a notch of sky in the hill over the mouth (2026-11-09).
    The meshes (TunnelProfiles) and the grading both: earthfast.tunnel_portal_cover."""
    kinds = np.array(kinds, np.int64)
    if spec is None or spec.cls not in CONCRETE_WALL_CLASSES or not (kinds > 0).any():
        return kinds
    cover = np.ascontiguousarray(cover, np.float64)
    # (no arcs: every run counts as long)
    s = np.arange(len(kinds)) * SECTION_MIN_M if s is None else np.ascontiguousarray(s, np.float64)
    import fast
    fast.require(248, "tunnel_portal_cover")
    return np.asarray(fast._ef.tunnel_portal_cover(np.ascontiguousarray(kinds), cover, s, PORTAL_SHALLOW_COVER_M,
                                                   SECTION_MIN_M, PORTAL_RUN_ON), np.int64)


def cover_roads(xy, s, kinds, lines, halves, cover=None):
    """kinds (tunnel_sections') with each covered section carried on until the ground roads crossing over it (lines
    (k, 2) in xy's frame, carriageway half widths) are covered, TUNNEL_ROAD_*: earthfast.tunnel_cover_roads. The
    road meshes (TunnelProfiles) and the grading (grading._tunnel_sections) both: an open section the grading did
    not know of cut its trench through the A-7's lanes near Malaga (GitHub #450). cover (the ground over the floor per
    sample): a road crossing where it is under TUNNEL_LOW_H is at the tunnel road's level, not over a tube, and carries
    nothing on (ROAD_OVER_ON; BNE_TUNNEL_ROAD_OVER=off: every road crossing)."""
    kinds = np.asarray(kinds, np.int64)
    if not lines or not (kinds > 0).any() or len(xy) < 2:
        return kinds
    import fast
    pts = np.ascontiguousarray(np.concatenate(lines))
    starts = np.concatenate([[0], np.cumsum([len(ln) for ln in lines])]).astype(np.int64)
    if cover is not None and ROAD_OVER_ON:
        fast.require(248, "tunnel_cover_roads_over")
        return np.asarray(fast._ef.tunnel_cover_roads_over(
            np.ascontiguousarray(np.asarray(xy, np.float64)[:, :2]), np.ascontiguousarray(s, np.float64),
            np.ascontiguousarray(kinds), np.ascontiguousarray(cover, np.float64), TUNNEL_LOW_H, pts, starts,
            np.asarray(halves, np.float64), TUNNEL_ROAD_CLEAR_M, TUNNEL_ROAD_MIN_SIN, TUNNEL_ROAD_REACH_M,
            SECTION_MIN_M), np.int64)
    fast.require(95, "tunnel_cover_roads")
    return np.asarray(fast._ef.tunnel_cover_roads(
        np.ascontiguousarray(np.asarray(xy, np.float64)[:, :2]), np.ascontiguousarray(s, np.float64),
        np.ascontiguousarray(kinds), pts, starts, np.asarray(halves, np.float64), TUNNEL_ROAD_CLEAR_M,
        TUNNEL_ROAD_MIN_SIN, TUNNEL_ROAD_REACH_M, SECTION_MIN_M), np.int64)


def tunnel_profile(lines, ground_fn):
    """Floor heights of chained tunnel parts (as deck_heights: polylines (k, 2), joined at their ends; the chain's
    ends are the portals, at the ground's height there). Straight between the portals, but at least TUNNEL_COVER
    under the ground over it (an underwater tunnel dips under the bed: Fort McHenry's portals are on land), falling
    no steeper than TUNNEL_GRADE from a portal; smoothed. One array per line (NaN for a closed loop). Pure given
    ground_fn(xy (m, 2)) -> heights."""
    if not lines:
        return []
    straight = deck_heights(lines, ground_fn)
    edges, ez, dist = _end_dists(lines, ground_fn)
    allxy = np.concatenate([np.asarray(ln[:, :2], np.float64) for ln in lines])
    gz = np.asarray(ground_fn(allxy), np.float64)
    out, k = [], 0
    import grading
    for (a, b, s), z0 in zip(edges, straight):
        g = gz[k:k + len(s)]
        k += len(s)
        if not dist or not np.isfinite(z0).all():
            out.append(np.full(len(s), np.nan))
            continue
        # under TUNNEL_COVER of ground where the straight line has less (a hollow, a low hill), reached at no more than
        # TUNNEL_GRADE from the portals (a mountain's steep portal face gives the cover within metres)
        z = np.minimum(z0, g - TUNNEL_COVER)
        low = np.full(len(s), -np.inf)
        for e, d in enumerate(dist):
            dk = np.minimum(d[a] + s, d[b] + (s[-1] - s))
            low = np.maximum(low, np.where(np.isfinite(dk), ez[e] - TUNNEL_GRADE * dk, -np.inf))
        z = np.maximum(z, low)
        if len(z) > 3:          # (the ends' trend kept: smoothed then pinned, a floor bent up beside a portal)
            z = _smooth_pinned(z, TUNNEL_STEP, grading.SIGMA_M)
        out.append(z)
    return out


def centre_colour(lon):
    """Centre line colour: yellow in the Americas, white elsewhere (the country rule comes later)."""
    return "line_yellow" if -170.0 <= float(lon) <= -30.0 else "line_white"


def offset_polyline(pts, d):
    """The polyline moved d m (or d[k] m at each point) to its left (xy; z kept), with mitred joints (miter at most
    2x): earthfast.offset_polyline (numpy's arithmetic). Pure."""
    pts = np.asarray(pts, np.float64)
    if len(pts) < 2:
        return pts.copy()
    import fast
    fast.require(240, "offset_polyline")
    d = np.asarray(d, np.float64)
    return fast._ef.offset_polyline(np.ascontiguousarray(pts), np.ascontiguousarray(d.reshape(-1) if d.ndim else d[None]))


def _seg_dist(p, a, b):
    """Distance from points p (N, 2) to segments a-b (M, 2): (N, M)."""
    ab = b - a
    L2 = np.maximum(np.sum(ab * ab, axis=1), 1e-12)
    ap = p[:, None, :] - a[None, :, :]
    t = np.clip(np.sum(ap * ab[None], axis=2) / L2[None], 0.0, 1.0)
    q = a[None] + t[..., None] * ab[None]
    return dnp.hypot(p[:, None, 0] - q[..., 0], p[:, None, 1] - q[..., 1])


def _length(pts):
    """m along a polyline (k, >= 2). Pure."""
    return float(np.sum(dnp.hypot(*np.diff(np.asarray(pts)[:, :2], axis=0).T)))


def _within_any(c, cuts, boxes):
    """Whether point c (2,) lies within half of any (centreline (m, 2), half) of cuts: their boxes first (boxes: a
    dict kept per cut list), the exact distance only for the few boxes holding c (PR #505's paint polygons asked
    every road of the tile: ~90k distances per 16 tiles)."""
    bb = boxes.get(id(cuts))
    if bb is None:
        if not cuts:
            return False
        items = list(cuts)          # (a _RoadCuts as its list)
        lo = np.array([np.asarray(p)[:, :2].min(0) - h for p, h in items])
        hi = np.array([np.asarray(p)[:, :2].max(0) + h for p, h in items])
        bb = boxes[id(cuts)] = (lo, hi, items, cuts)
    lo, hi, items, _ = bb
    import furniture
    for i in np.flatnonzero((lo[:, 0] <= c[0]) & (hi[:, 0] >= c[0]) & (lo[:, 1] <= c[1]) & (hi[:, 1] >= c[1])):
        if furniture._seg_dist_min(c, items[i][0]) < items[i][1]:
            return True
    return False


def cut_outside(pts, blockers, spacing=2.0, min_piece=None):
    """The pieces of a polyline (k, 3) outside every blocker (centreline xy (m, 2), half width): densified
    to `spacing`, points inside a blocker removed, runs of at least min_piece (default MIN_PIECE_M) kept. Pure."""
    if not blockers:
        return [pts]
    d = densify(np.asarray(pts, np.float64), spacing)
    import fast
    fast.require(0, "inside_blockers")      # the Rust test (712 calls a tile set, ~1 s of numpy)
    if isinstance(blockers, _RoadCuts):
        inside = blockers.inside(np.ascontiguousarray(d[:, :2]))
    else:
        segs, starts, hws = _blocker_segments(blockers)
        inside = np.asarray(fast._ef.inside_blockers(np.ascontiguousarray(d[:, :2]), segs, starts, hws))
    return _runs_outside(d, inside, MIN_PIECE_M if min_piece is None else min_piece)


class _TileRoads:
    """A tile's roads [(fid, spec, pts, lon)] packed once as blockers (their centre lines xy, in order): segs (m, 4),
    starts (R + 1,) (a line of < 2 points: none), boxes (R, 4) (earthfast.road_cut_boxes), and the per-road arrays
    build_tile's cut lists are made of (masks of them: _RoadCuts)."""

    def __init__(self, roads):
        import fast
        fast.require(240, "road_cut_boxes")
        self.lines = [p2[:, :2] for _f2, _s2, p2, _l2 in roads]
        self.fids = np.empty(len(roads), object)
        self.fids[:] = [f2 for f2, _s2, _p2, _l2 in roads]
        self.half = np.array([s2.width / 2 for _f2, s2, _p2, _l2 in roads], np.float64)
        self.index = {}
        for j, f2 in enumerate(self.fids.tolist()):
            self.index.setdefault(f2, []).append(j)
        n = np.array([len(ln) - 1 if len(ln) >= 2 else 0 for ln in self.lines], np.int64)
        self.starts = np.r_[0, np.cumsum(n)].astype(np.int64)
        keep = [np.asarray(ln, np.float64) for ln in self.lines if len(ln) >= 2]
        if keep:
            self.segs = np.ascontiguousarray(np.concatenate([np.concatenate([ln[:-1], ln[1:]], axis=1) for ln in keep]))
        else:
            self.segs = np.zeros((0, 4))
        self.boxes = fast._ef.road_cut_boxes(self.segs, self.starts)

    def mask(self, pairs_of, fid, base):
        """base (R,) bool with the roads f2 of pairs_of.get(fid) ({fid: {f2}}) off (a copy when any is)."""
        got = pairs_of.get(fid)
        if not got:
            return base
        out = base.copy()
        for f2 in got:
            for j in self.index.get(f2, ()):
                out[j] = False
        return out


def _pairs_of(pairs):
    """{a: {b}} of a set of (a, b) pairs."""
    out = {}
    for a, b in pairs:
        out.setdefault(a, set()).add(b)
    return out


class _RoadCuts:
    """One road's cut list [(centre line xy, half width)] (cut_outside's blockers) as the tile's roads (_TileRoads) with
    keep (R,) bool and their half widths hw (R,), then the extra (line, half) of a list: the same list, in the same order,
    as the Python list of tuples it stands for (iteration, len, truth, +), and cut_outside tests it in one kernel call
    over the packed roads (earthfast.inside_road_cuts) plus the extra's (inside_blockers): a pure any, the same
    answer."""
    __slots__ = ("roads", "keep", "hw", "extra")

    def __init__(self, roads, keep, hw, extra=()):
        self.roads, self.keep, self.hw, self.extra = roads, keep, hw, extra

    def __bool__(self):
        return bool(self.keep.any()) or bool(self.extra)

    def __len__(self):
        return int(self.keep.sum()) + len(self.extra)

    def __iter__(self):
        lines, hw = self.roads.lines, self.hw.tolist()
        for j in np.flatnonzero(self.keep).tolist():
            yield (lines[j], hw[j])
        yield from self.extra

    def __getitem__(self, k):
        return list(self)[k]

    def __add__(self, other):
        return _RoadCuts(self.roads, self.keep, self.hw, list(self.extra) + list(other))

    def inside(self, pts):
        """(n,) bool: the points (n, 2) within a cut's half width of its line."""
        import fast
        r = self.roads
        out = np.asarray(fast._ef.inside_road_cuts(pts, r.segs, r.starts, r.boxes, self.keep, self.hw))
        if self.extra:
            segs, starts, hws = _blocker_segments(self.extra)
            out = out | np.asarray(fast._ef.inside_blockers(pts, segs, starts, hws))
        return out


_BLOCKERS = ()                  # ((blockers list, its segment arrays), ...): the last few lists (a tile alternates
                                # between its sidewalk and road blockers over many calls)


def _blocker_segments(blockers):
    """(segs (m, 4), starts (B + 1,), half widths (B,)) of [(centreline (k, 2), half width)] (lines of < 2
    points left out)."""
    global _BLOCKERS
    for last, arr in _BLOCKERS:         # one read of the tuple: another thread may replace it meanwhile
        if last is blockers and arr[3] == len(blockers):
            return arr[:3]
    # every line's segments in one go (an hstack per line: a road's blockers are all the other roads near the tile,
    # ~30k hstacks a 9-tile set, 2026-10-25)
    lines = [np.asarray(line, np.float64) for line, _ in blockers]
    keep = [k for k, line in enumerate(lines) if len(line) >= 2]
    if keep:
        n = np.array([len(lines[k]) for k in keep], np.int64)
        pts = np.concatenate([lines[k][:, :2] for k in keep])
        first = np.ones(len(pts), bool)
        first[np.cumsum(n) - 1] = False         # a line's last point starts no segment
        a = np.flatnonzero(first)
        segs = np.empty((len(a), 4))
        segs[:, :2] = pts[a]
        segs[:, 2:] = pts[a + 1]
        starts = np.concatenate((np.zeros(1, np.int64), np.cumsum(n - 1)))
        hws = np.array([float(blockers[k][1]) for k in keep], np.float64)
    else:
        segs, starts, hws = np.zeros((0, 4)), np.zeros(1, np.int64), np.zeros(0, np.float64)
    arr = (segs, starts, hws, len(blockers))
    _BLOCKERS = ((blockers, arr),) + _BLOCKERS[:3]
    return arr[:3]


def _on_level(frame, elev, run):
    """The pieces of a sidewalk run (k, 3) whose ground (elev(lat, lon), the graded ground) lies within WALK_STEP_M of
    the run's own level (MIN_PIECE_M long at least)."""
    if len(run) < 2:
        return [run]
    la, lo, _ = frame.enu_to_geodetic(run[:, 0], run[:, 1], np.zeros(len(run)))
    g = np.asarray(frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))[2], np.float64)
    off = ~(np.abs(g - run[:, 2]) <= WALK_STEP_M)
    return [run] if not off.any() else _runs_outside(run, off)


def _runs_outside(d, inside, min_piece=MIN_PIECE_M):
    out, start = [], None
    for k in range(len(d) + 1):
        if k < len(d) and not inside[k]:
            if start is None:
                start = k
        elif start is not None:
            run = d[start:k]
            if len(run) >= 2 and float(np.sum(dnp.hypot(*np.diff(run[:, :2], axis=0).T))) >= min_piece:
                out.append(run)
            start = None
    return out


NO_WALK_KMH = 80.0              # a one-way carriageway this fast has no sidewalks, whatever stands near it (Swedish 2+1
                                # roads past houses read as town, and got a raised sidewalk for a median: 2026-11-02)
ARTERIAL_KMH = 73.0             # a divided urban trunk this slow (45 mph) is a town arterial, not an expressway ...
ARTERIAL_GAP_M = 150.0          # ... or, with no limit, one with a junction this often (Coastal Highway ~50 m)


def has_sidewalks(spec):
    # a two-way urban trunk is a town's main street on a state highway (Bishop's US-395, Moab's US-191);
    # divided trunks are one-way per carriageway: expressways get none, slow ones (Ocean City's Coastal
    # Highway, 35 mph, 2026-10-14 street photos) one on their outer side (walk_sides)
    street = getattr(spec, "street", None)
    if street is not None:
        return any(walk.setback == 0. for _, walk in street.walks())
    if getattr(spec, "sides", None) is not None:      # the map says (_osm_sidewalks)
        return spec.kind in BUILT and bool(spec.sides)
    if spec.oneway and spec.kmh is not None and spec.kmh >= NO_WALK_KMH:
        return False
    return spec.kind in BUILT and spec.urban and not limited_access(spec) and (
        spec.cls in SIDEWALK_CLASSES or (spec.cls == "trunk" and (not spec.oneway or _arterial(spec))))


# Sidewalks v2 (sidewalks.V2): rolled kerbs on suburban streets (vanilla's WCUSA suburbs: 8-10 cm at 45-63 deg, the
# driveways crossing anywhere), vertical ones downtown and on every bigger road. A North American (KERB_ROLL_COUNTRIES)
# two-way residential street of at most two lanes and ROLL_MAX_KMH that its buildings do not wall (roadwidth's
# measurement: walled within DOWNTOWN_ROW_M face to face is a town street, rowhouses at the back of the walk). One
# answer per road (its own facts and its home copy's measurement: every tile the same).
KERB_ROLL_COUNTRIES = {"US", "CA"}
KERB_ROLL_CLASSES = {"residential", "living_street"}
ROLL_MAX_KMH = 56.5             # 35 mph
ROLL_SURFACES = {"", "asphalt", "concrete", "paved"}   # (spec.surf; a sett / cobbled / brick street: granite kerbs)
DOWNTOWN_ROW_M = 22.5          # m between the building faces a walled street has at most to count as downtown


# ... nor a street with building fronts within TOWN_FACADE_M of its carriageway's edge along TOWN_FRONT_SHARE of either
# side (rowhouses at the back of the walk, open on the other side: Fells Point's harbour blocks, which roadwidth does
# not call walled; a suburb's houses stand 6-10 m back behind their front yards and driveways)
TOWN_FACADE_M = 4.5
TOWN_FRONT_SHARE = 0.4


def kerb_roll(spec, country, walled_row=None, town_front=0.0):
    """1.0 for a rolled kerb along road spec (sidewalks v2), 0.0 a vertical one. country: the tile's ISO code;
    walled_row: the street's measured face-to-face width between its buildings (roadwidth), None where not walled;
    town_front: town_frontage's share. Pure."""
    if str(country or "").upper() not in KERB_ROLL_COUNTRIES or spec.cls not in KERB_ROLL_CLASSES:
        return 0.0
    if spec.oneway or spec.median or spec.link or (spec.lanes or 2) > 2 or (spec.kmh or 0) > ROLL_MAX_KMH:
        return 0.0
    if (spec.surf or "") not in ROLL_SURFACES:      # (sett, cobbles, bricks: an old street's granite kerbs)
        return 0.0
    if walled_row is not None and walled_row <= DOWNTOWN_ROW_M:
        return 0.0
    if town_front >= TOWN_FRONT_SHARE:
        return 0.0
    return 1.0


def town_frontage(widths, lonlat, width):
    """The larger share of a road's two sides (lon/lat (k, 2), carriageway width m) with a building front within
    TOWN_FACADE_M of its carriageway's edge: roadwidth's walls near it, a ray each way every ~5 m (as
    roadwidth.verge_frontage's). 0.0 without walls (widths not a RoadWidths method)."""
    rw = getattr(widths, "__self__", None)
    if rw is None or not hasattr(rw, "_near_walls") or len(lonlat) < 2:
        return 0.0
    import furniture
    import revisit
    lonlat = np.asarray(lonlat, np.float64)
    frame, walls = rw._near_walls(lonlat)
    if walls.stand_in:
        revisit.fault(here=True)
    if not len(walls.keys):
        return 0.0
    xy = np.column_stack(frame.geodetic_to_enu(lonlat[:, 1], lonlat[:, 0], 0.0)[:2])
    length = furniture._arclen(xy)[-1]
    if length <= 1.0:
        return 0.0
    n = min(31, max(3, int(length / 5.0) + 1))
    edge = min(4.0, 0.12 * length)
    points, tangent = furniture._at(xy, np.linspace(edge, length - edge, n))
    normal = np.column_stack((-tangent[:, 1], tangent[:, 0]))
    half = width / 2.0
    gaps = walls.rays(np.tile(points, (2, 1)), np.concatenate([normal, -normal]), half + TOWN_FACADE_M) - half
    return float(np.max(np.mean(((gaps >= 0.2) & (gaps <= TOWN_FACADE_M)).reshape(2, n), axis=1)))


def is_driveway(feats, i, spec):
    """Whether feature i (road spec) is a driveway: highway=service + service=driveway (Overture's subclass, OSM's
    service tag or the subclass rule), paved, without sidewalks of its own. Pure."""
    if spec is None or spec.cls != "service" or spec.kind not in BUILT or has_sidewalks(spec):
        return False
    subclass = feats.attrs.get("subclass")
    service = feats.attrs.get("osm_service")
    return bool(subclass is not None and subclass[i] == "driveway" or
                service is not None and service[i] == "driveway" or
                _rule_value(feats.rules.get("subclass"), i) == "driveway")


def limited_access(spec):
    """A road no pedestrian walks beside whatever the land cover says: a motorway's or trunk's ramp (a ramp has few
    junctions, so _arterial's spacing rule read it as a town street: a cloverleaf's ramps had a sidewalk each), or a
    one-way carriageway of a primary / trunk with a mapped limit over ARTERIAL_KMH. An unmapped limit leaves the
    class rule. Pure."""
    if spec.link and spec.cls in ("motorway", "trunk"):
        return True
    return bool(spec.oneway and spec.cls in ("primary", "trunk") and spec.kmh is not None and spec.kmh > ARTERIAL_KMH)


def _arterial(spec):
    if not spec.oneway or limited_access(spec):
        return False
    if spec.kmh is not None:
        return spec.kmh <= ARTERIAL_KMH
    return spec.gap is not None and spec.gap <= ARTERIAL_GAP_M


def walk_sides(spec, left_hand=False):
    """The sides (+1 left of the geometry, -1 right) of a road with sidewalks that get one: both, or a
    divided trunk carriageway's outer side only (the curb on the driver's right, left where they drive on
    the left; the other side is the median). Where OpenStreetMap's sidewalk tag says which: those (_osm_sidewalks)."""
    street = getattr(spec, "street", None)
    if street is not None:
        return tuple(side for side, walk in street.walks() if walk.setback == 0.)
    if getattr(spec, "sides", None):
        return tuple(spec.sides)
    if (spec.cls == "trunk" or has_median(spec)) and spec.oneway:     # (a divided road's median: its curbed band)
        right = -1 if spec.dir >= 0 else 1
        return (-right,) if left_hand else (right,)
    return (1, -1)


MEDIAN_SLAB_M = 6.0     # m: a divided road's median up to this wide is one raised island, curb to curb (each
                        # carriageway's half of it); wider, ...
MEDIAN_CURB_W = 0.6     # ... a curbed band this wide along each carriageway, ...
MEDIAN_MIN_M = 0.8      # ... where its ground between them is this wide or more (Boston Street's is ~1.5 m of concrete
                        # curb, Mapillary 2026-10-17), lawn on one wider than MEDIAN_SLAB_M (surface.paint_roads), ...
MEDIAN_MAX_M = 16.0     # ... and no wider (two one-way streets a block apart are not one road with a median)


def has_median(spec):
    """A divided road's carriageway with a median of MEDIAN_MIN_M..MEDIAN_MAX_M of ground beside it."""
    return bool(spec.median) and spec.oneway and MEDIAN_MIN_M <= median_width(spec) <= MEDIAN_MAX_M


def median_side(spec, left_hand=False):
    """The side (+1 left / -1 right of the geometry) of a divided road's carriageway that faces its median, or None."""
    if not has_median(spec):
        return None
    return -walk_sides(spec, left_hand)[0]


def median_width(spec):
    """m of ground between a divided road's two carriageways (its centre lines' distance less both halves; the
    other's width taken as this one's), or 0."""
    return max(0.0, float(spec.median or 0.0) - spec.width) if spec.median else 0.0


# A median's end at a junction is an island's nose, never a street corner: the junctions kernel joined each median
# band's curb to the next branch's with a curb return, and the two returns of a divided road's median crossed into a
# bow tie of slab in front of the crosswalk where the median is narrower than their radii (South Broadway at Bank
# Street, Fells Point: the user's report 20, 2026-11-12, "Median end needs work"); where it is wide enough the two make
# the nose's round end. Two corners whose curbs start or end within MEDIAN_RETURN_M of median bands' ends and cross
# each other are one nose; where a return's radius (a quarter circle's: 2 / pi of its curb's length) is more than
# MEDIAN_RETURN_OVER_M past half the nose's span (between the curbs' ends at the bands) they are left out (the bands
# end square at the crosswalk).
MEDIAN_RETURN_M = 1.5
MEDIAN_RETURN_OVER_M = 1.5


def _without_median_returns(walks):
    """walks without the corner pieces (curb returns) of a median's nose that reach out past it (a bow tie). Pure."""
    ends = [np.asarray(wk["pts"], np.float64)[k, :2] for wk in walks if wk.get("median") and "pts" in wk
            and len(wk["pts"]) for k in (0, -1)]
    if not ends:
        return walks
    E = np.asarray(ends)

    def at_median(wk):
        """The curb's end at a median band's end, or None."""
        arc = np.asarray(wk["corner"]["arc"], np.float64)
        if len(arc) < 2:
            return None
        d = [float(dnp.hypot(*(E - q[:2]).T).min()) for q in (arc[0], arc[-1])]
        k = int(np.argmin(d))
        return arc[0 if k == 0 else -1, :2] if d[k] < MEDIAN_RETURN_M else None
    nose = [(n, at_median(wk)) for n, wk in enumerate(walks) if "corner" in wk]
    nose = [(n, p) for n, p in nose if p is not None]
    drop = set()
    for i, (a, pa) in enumerate(nose):
        for b, pb in nose[i + 1:]:
            arc_a = np.asarray(walks[a]["corner"]["arc"], np.float64)[:, :2]
            arc_b = np.asarray(walks[b]["corner"]["arc"], np.float64)[:, :2]
            if not _crossings([arc_a], [arc_b]):
                continue
            r = max(2.0 / math.pi * float(dnp.hypot(*np.diff(c, axis=0).T).sum()) for c in (arc_a, arc_b))
            if r > float(dnp.hypot(*(pa - pb))) / 2 + MEDIAN_RETURN_OVER_M:
                drop.update((a, b))
    return [wk for n, wk in enumerate(walks) if n not in drop] if drop else walks


def sidewalk_stop(spec, fid, other, ofid):
    """How far from the centreline of a crossing road (other) the sidewalks of road spec stop. The corner
    square is one sidewalk's: when both roads have sidewalks the wider road's (then the smaller id) runs on
    to the other's curb and the other's stops against its outer edge; with none on the other road, they
    run on to its curb. No gap and no overlap (two slabs at one height would z-fight). Pure."""
    if has_sidewalks(other) and (-other.width, ofid) < (-spec.width, fid):
        return other.width / 2 + other.walk
    return other.width / 2


def _motesfri_section(spec, osm):
    import motesfri
    return motesfri.is_section(spec, osm)


def way_lines(ex, feats, i, spec, pts, lon, left_hand, country, ws=None, shift=None):
    """extras' lines ex of feature i, its centre and lane lines drawn way by way: a 2+1 road's lanes alternate along one
    segment (lane_tag_parts). pts is the whole feature on the ground, so not where a bridge cuts it (they stay as ex);
    ws, shift: extras', per point of pts (each way's piece takes its own stretch of them)."""
    parts = lane_tag_parts(feats, i)
    if len(parts) < 2 or level_ranges(feats, i):
        return ex
    import markings
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(pts[:, :2], axis=0).T))]
    t = s / max(s[-1], 1e-9)
    at = lambda f: np.array([[dnp.interp(f, t, pts[:, c]) for c in range(3)]])       # noqa: E731
    out = [e for e in ex if e[0].get("kind") not in ("centre", "lane")]
    cut = lambda v, a, b: None if v is None else np.r_[dnp.interp(a, t, v), np.asarray(v, np.float64)[(t > a) & (t < b)],
                                                       dnp.interp(b, t, v)]                               # noqa: E731
    for a, b, _, tags in parts:
        piece = np.vstack([at(a), pts[(t > a) & (t < b)], at(b)])
        way_spec = spec._replace(lanes=markings._count((tags or {}).get("lanes")) or spec.lanes)
        out += [e for e in extras(way_spec, piece, lon, left_hand, country, tags, cut(ws, a, b),
                                 cut(shift, a, b))
                if e[0].get("kind") in ("centre", "lane")]
    return out


def _marking_states(feats):
    """The paint geography of each feature (signstates: the US state / region at its middle point, '' elsewhere): every
    spec's state (road_specs, bridge_specs, tunnel_specs), kept on feats."""
    states = feats.__dict__.get('_marking_states')
    if states is None:
        import signstates
        starts = feats.coord_off[feats.ring_off[feats.part_off[:-1]]]
        ends = feats.coord_off[feats.ring_off[feats.part_off[1:]]]
        states = np.full(len(feats), '', dtype='U2')
        valid = ends > starts
        mids = ((starts[valid] + ends[valid] - 1) // 2).astype(int)
        ll = feats.lonlat[mids] if len(mids) else np.empty((0, 2))
        states[valid] = signstates.states(ll[:, 1], ll[:, 0])
        feats._marking_states = states
    return states


def edge_inset(spec, side=None):
    """Distance to paint from the asphalt edge, shared by ordinary and merge lines."""
    return max(EDGE_LINE['inset'], edge_margin(spec, side)) if highway_shoulders(spec) else EDGE_LINE['inset']


def edge_colour(spec, side):
    return 'line_yellow' if spec.oneway and side == (spec.dir or 1) else 'line_white'



def _lane_runs(line, room):
    """The pieces of a lane separator line (k, c) inside the growing carriageway (room (k,) >= 0: m between the line
    and the carriageway's edge), each with the metres along line before it (its dashes' phase): [(piece, before)]
    (earthfast.lane_runs; from PR #880 by DerEifrige-f)."""
    import fast
    fast.require(233, "lane_runs")
    pts, starts, before = fast._ef.lane_runs(np.ascontiguousarray(line, np.float64),
                                             np.ascontiguousarray(room, np.float64))
    return [(pts[a:b], float(d)) for a, b, d in zip(starts[:-1], starts[1:], before)]


def section_lines(ex, feats, i, spec, pts, frame, lon, left_hand, country, ws):
    """Keep through-lane spacing while the outside auxiliary lane opens/closes.

    Edge lines and pavement already follow the physical centre/width profile.
    Lane separators follow the full-width lane grid, including at a taper's tip.
    """
    import lanesections
    prof = lanesections.profile(feats, i)
    if not prof or not prof["extra"]:
        return ex
    la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.)
    # The physical line is centred on the current width. The full lane grid's
    # centre remains on its mapped placement: never shrink all four lanes.
    g = lanesections.growth(prof, lo, la)
    centre = offset_polyline(pts, prof["shift"] * (1. - g))
    lines = extras(spec, centre, lon, left_hand, country, lane_tags(feats, i) or {"lanes": spec.lanes},
                   defer_dashes=True, phase=lanesections.phase(feats, i),
                   lane_growth=(np.sign(prof["shift"]), prof["turning"], prof["extra"] * (1. - g)))
    return [e for e in ex if e[0].get("kind") != "lane"] + [
        e for e in lines if e[0].get("kind") == "lane"]


def extras(spec, pts, lon, left_hand=False, country=None, osm=None, ws=None, shift=None, defer_dashes=False, phase=0.,
           lane_growth=None):
    """The sidewalk / gutter / marking polylines of one road: [(look dict with m / tl / p, width, pts)].
    pts: its centreline (k, 3) in the anchor frame (a whole ground part: its broken lines' dashes start their cycle at
    its start, so they meet across tiles); lon: its longitude; country: ISO code (markings.style: the country's line
    colours, widths and dash patterns; by longitude when unknown); osm: OpenStreetMap's lane tags of the road
    (railtags.LANE_COLUMNS: the lines lane by lane, markings.lane_plan); ws: its width at each point of pts where
    it tapers (taper_widths: its edges, curbs and lane lines follow); shift: its lines' shift (m, + left) at
    each point at a merge or split (shift_at: its markings only). Pure."""
    import markings
    from europewalks import LOW_EDGE_HEIGHT
    out = []
    st = markings.style(country, lon)
    import roadmarkings
    profile = roadmarkings.for_road(spec, country, lon)
    w, kind, urban, cls = spec[:4]
    wv = w if ws is None else np.asarray(ws, np.float64)     # (offsets: tapered; decisions: its width)
    if kind not in BUILT:
        return out
    street = getattr(spec, "street", None)
    if street is not None or has_sidewalks(spec):
        layouts = street.walks() if street is not None else ((side, None) for side in walk_sides(spec, left_hand))
        for side, footway in layouts:
            width = footway.width if footway is not None else spec.walk
            setback = footway.setback if footway is not None else 0.
            look = {**SIDEWALK, "side": side}
            if footway is not None:
                look["footway"] = footway
            out.append((look, width, offset_polyline(pts, side * (wv / 2 + setback + width / 2))))
            if not setback:
                gutter = LOW_GUTTER if footway is not None and footway.height <= LOW_EDGE_HEIGHT else GUTTER
                out.append(({**gutter, "side": side}, gutter["w"],
                            offset_polyline(pts, side * (wv / 2 - gutter["w"] / 2))))
        ms = median_side(spec, left_hand)
        if ms is not None:
            # the median: a curbed band, lawn beyond it (two sidewalks back to back made a concrete strip, the user's
            # report #48 on Boston Street, 2026-10-17: "Improve how medians are made")
            mw = median_width(spec)
            # (each carriageway's half, a hair short of the middle: touching the other's carriageway where the gap
            # narrows, the band was cut away)
            band = max(0.3, mw / 2 - 0.15) if mw <= MEDIAN_SLAB_M else MEDIAN_CURB_W
            out.append(({**SIDEWALK, "side": ms, "median": True}, band, offset_polyline(pts, ms * (wv / 2 + band / 2))))
            if kind == "paved":     # a double yellow line along it (Boston Street, Mapillary 2026-10-17) ...
                look = {"m": st.centre, "tl": CENTRE["tl"], "p": CENTRE["p"]}
                # ... where centre lines are white one solid white edge line along the median's curb (PR #146)
                for k in ((0,) if st.centre == "line_white" else (0, 1)):
                    out.append((look, st.w, offset_polyline(
                        pts, ms * (wv / 2 - EDGE_LINE["inset"] - k * (st.w + st.double_gap)))))
            out.append(({**GUTTER, "side": ms}, GUTTER["w"], offset_polyline(pts, ms * (wv / 2 - GUTTER["w"] / 2))))
    base = pts                              # (the asphalt's own line: its edge decal)
    if shift is not None:                   # (the markings from here on: shifted at a merge / split)
        pts = offset_polyline(pts, shift)
    motorway = cls == "motorway"
    lw_ = st.w_motorway if motorway else (st.w_urban or st.w) if urban else st.w           # a line's width
    sweden = st is markings.STYLES["SE"]
    barrier = sweden and kind == "paved" and _motesfri_section(spec, osm)   # (a 2+1 road's: motesfri.py)

    def mark(kind_, mat, width, along, pattern=None, side=None, dash_phase=phase):
        """A solid line, or a broken one's dashes (pattern: dash, gap); kind_: "centre", "lane" or "edge"; side: an edge
        line's (+1 left / -1 right of the geometry: build_tile cuts it at a rounded corner, roadcorners.tile)."""
        if profile is not None:
            if pattern is None:
                width = profile.solid
            else:
                dimensions = profile.ramp if spec.link else profile.travel
                if dimensions is None:
                    return
                pattern, width = dimensions[:2], dimensions[2]
        if pattern is None:
            look = {"m": mat, "tl": EDGE_LINE["tl"], "p": CENTRE["p"], "kind": kind_}
            if side is not None:
                look["side"] = side
            out.append((look, width, along))
            return
        if defer_dashes and profile is not None:
            out.append((dict(m=mat, tl=max(1., pattern[0]), p=CENTRE["p"], kind=kind_,
                             dash=pattern, _source=along, _phase0=float(dash_phase)), width, along))
            return
        for piece in markings.dashes(along, pattern, phase=dash_phase):
            look = {"m": mat, "tl": max(1.0, pattern[0]), "p": CENTRE["p"], "kind": kind_, "dash": True}
            if side is not None:
                look["side"] = side
            out.append((look, width, piece))
    import franceroads
    if franceroads.enabled(spec):
        out = [({**look, "m": franceroads.PAINT_MATERIAL}, width, line)
               if look["m"] == "line_white" else (look, width, line) for look, width, line in out]
        out.extend(franceroads.paint(spec, pts, osm))
        if kind == "paved" and not has_sidewalks(spec):
            dw = EDGE_DECAL["w"]
            for side in (1, -1):
                line = offset_polyline(pts, side * (w / 2 + (EDGE_DECAL_AT - .5) * dw))
                out.append(({**EDGE_DECAL, "side": side}, dw, line if side > 0 else line[::-1].copy()))
        return out
    # the driving width (a town street's parking lanes and a rural road's edge strips left out: three lanes on every
    # rural Interstate, GitHub #43) and its lanes (OpenStreetMap's count where known)
    drive, lanes = lane_layout(spec)
    # (tapered: the lanes' lines spread with the driving width)
    scale = 1.0 if ws is None else np.maximum(drive + (wv - w), 0.5) / max(drive, 0.5)
    if not spec.oneway and spec.lanes and lanes >= 3 and lanes % 2:
        osm = {**(osm or {}), "lanes": lanes}    # keep odd mapped totals in the paint as well as the AI
    plan = markings.lane_plan(osm, not spec.oneway, drive, lanes, left_hand) \
        if kind == "paved" and (cls in CENTRE_CLASSES or cls in LANE_CLASSES) else None
    if plan is not None and not spec.oneway and w - parking_width(spec) < st.min_centre_m:
        plan = None                     # (the map's lanes do not widen it: as the count's, too narrow a road has none)
    if plan is not None:
        # the map's lanes: each line where its lanes meet (OpenStreetMap lanes:forward / backward / both_ways,
        # overtaking, change:lanes; research §5)
        pat = st.lane_motorway if motorway else (st.lane_urban if urban else st.lane_rural)
        cpat = st.centre_urban if urban else st.centre_rural
        d = (st.double_gap + lw_) / 2

        def at(off):
            return offset_polyline(pts, driving_offset(spec) + off * scale)
        for off, role, how in plan:
            if role == "centre" and barrier:
                for sd in (1, -1):
                    mark("centre", st.centre, markings.BARRIER_LINE_W, at(off + sd * markings.BARRIER_LINE_M))
            elif role == "lane":
                along = at(off)
                if sweden and how == "bus":      # (M6: broken, wider than the lane lines)
                    mark("lane", "line_white", max(lw_, markings.M6_W), along, markings.M6_PATTERN)
                    continue
                if lane_growth is None:
                    mark("lane", "line_white", lw_, along, None if how else pat)
                    continue
                side, turning, missing = lane_growth
                from_edge = drive / 2 - side * off
                auxiliary = from_edge <= turning * drive / lanes + 1e-5
                pattern = None if how else ((min(3., pat[0]), min(3., pat[1])) if auxiliary else pat)
                for piece, before in _lane_runs(along, from_edge - missing):
                    mark("lane", "line_white", lw_ * (2 if auxiliary else 1), piece, pattern,
                         dash_phase=phase + before)
            elif role == "twltl":           # solid on the through side, broken on the turn lane's (MUTCD 3B.05)
                mark("centre", st.centre, lw_, at(off + how * d))
                mark("centre", st.centre, lw_, at(off - how * d), cpat)
            elif how == "double" or (sweden and lanes >= 4 and how is None):     # (TSFS 2010:171 2 kap. 17 §)
                if st.warning and w < markings.WARNING_BELOW_M:
                    mark("centre", st.centre, lw_, at(off), st.warning)
                elif st.centre == "line_yellow" or sweden or st is markings.STYLES.get("GB"):
                    for sd in (1, -1):
                        mark("centre", st.centre, lw_, at(off + sd * d))
                else:
                    mark("centre", st.centre, lw_, at(off))
            elif how in ("solid_right", "solid_left"):
                sd = -1 if how == "solid_right" else 1
                mark("centre", st.centre, lw_, at(off + sd * d))
                mark("centre", st.centre, lw_, at(off - sd * d), cpat)
            else:
                mark("centre", st.centre, lw_, at(off), cpat)
    if plan is None and kind == "paved" and cls in CENTRE_CLASSES \
            and w - parking_width(spec) >= st.min_centre_m \
            and not spec.oneway and not getattr(spec, "mountain", False):     # (a pass road: none, _mountain_roads)   # no paint on cobbles (the width between the parking lanes, edge strips included)
        # the centre line (MUTCD 3B.01-02, TSRGD / RMS / IISR centre lines): too narrow a road has none; four lanes or
        # more get a solid line (the Americas: double solid yellow), and in the US a town's street a double solid one;
        # otherwise one broken line in the country's colour and town / country pattern
        solid = lanes >= 4 or (st.double_centre_urban and urban)
        if solid and (st.centre == "line_yellow" or sweden):
            for side in (1, -1):
                mark("centre", st.centre, lw_, offset_polyline(pts, side * (st.double_gap + lw_) / 2))
        elif solid:
            mark("centre", st.centre, lw_, pts.copy())
        else:
            mark("centre", st.centre, lw_, pts.copy(), st.centre_urban if urban else st.centre_rural)
    if plan is None and kind == "paved" and cls in LANE_CLASSES:
        # lane lines between the lanes of one direction, broken in the country's pattern
        pat = st.lane_motorway if motorway else (st.lane_urban if urban else st.lane_rural)
        if spec.oneway and lanes >= 2:
            lw = drive / lanes
            for k in range(1, lanes):
                mark("lane", "line_white", lw_, offset_polyline(pts, driving_offset(spec) + (-drive / 2 + k * lw) * scale), pat)
        elif not spec.oneway and lanes >= 4:
            n = lanes // 2
            lw = drive / 2 / n
            for side in (1, -1):
                for k in range(1, n):
                    mark("lane", "line_white", lw_, offset_polyline(pts, side * k * lw * scale), pat)
    if kind == "paved" and not has_sidewalks(spec):          # no curb: the asphalt's edge
        dw = EDGE_DECAL["w"]
        for side in (1, -1):
            line = offset_polyline(base, side * (wv / 2 + (EDGE_DECAL_AT - 0.5) * dw))
            # (u runs from the ribbon's left to its right: the road is on the right of the left side's, so the right
            # side's runs backwards)
            out.append(({**EDGE_DECAL, "side": side}, dw, line if side > 0 else line[::-1].copy()))
    if kind == "paved" and (not urban or not has_sidewalks(spec)) and paints_edge_line(cls, st):
        # no curb: edge lines
        # the right edge white; a one-way carriageway's left edge yellow where the country says so (MUTCD 3B.09:
        # divided roads, ramps); wider on motorways (TSRGD 1012, RMS: 0.20-0.30 m)
        # Sweden: broken except on motorways, a dual carriageway and a 2+1 road
        wide = motorway or (st.edge_pattern is not None and spec.oneway and not urban)
        ew = markings.MOTESFRI_EDGE_W if barrier else st.edge_motorway if wide else (st.w_urban or st.edge) if urban \
            else st.edge
        epat = None if wide or barrier else st.edge_pattern
        travel_left = 1 if getattr(spec, "dir", 0) >= 0 else -1      # (dir < 0: one way against the line)
        # (VGU 2024 table 12.5, mötesfri väg: left 0.30 m, right 0.20 m: a 2+1 road's carriageway, by its one or two lanes)
        pair = sweden and spec.oneway and not motorway and not urban and (spec.lanes or 3) <= 2
        for side in (1, -1):
            inset = max(EDGE_LINE["inset"], edge_margin(spec, side)) if highway_shoulders(spec) else EDGE_LINE["inset"]
            mat = st.left_edge if (st.left_edge and spec.oneway and side == travel_left) else "line_white"
            mark("edge", mat, markings.MOTESFRI_EDGE_W if pair and side != travel_left else ew,
                 offset_polyline(pts, side * (wv / 2 - inset)), epat, side=side)
    return out
    if has_sidewalks(spec):
        for side in walk_sides(spec, left_hand):
            out.append(({**SIDEWALK, "side": side}, spec.walk,
                        offset_polyline(pts, side * (w / 2 + spec.walk / 2))))
            out.append(({**GUTTER, "side": side}, GUTTER["w"], offset_polyline(pts, side * (w / 2 - GUTTER["w"] / 2))))
        ms = median_side(spec, left_hand)
        if ms is not None:
            # the median: a curbed band, lawn beyond it (two sidewalks back to back made a concrete strip, the user's
            # report #48 on Boston Street, 2026-10-17: "Improve how medians are made")
            mw = median_width(spec)
            # (each carriageway's half, a hair short of the middle: touching the other's carriageway where the gap
            # narrows, the band was cut away)
            band = max(0.3, mw / 2 - 0.15) if mw <= MEDIAN_SLAB_M else MEDIAN_CURB_W
            out.append(({**SIDEWALK, "side": ms, "median": True}, band, offset_polyline(pts, ms * (w / 2 + band / 2))))
            if kind == "paved":     # a double yellow line along it (Boston Street, Mapillary 2026-10-17) ...
                look = {"m": centre_colour(lon), "tl": CENTRE["tl"], "p": CENTRE["p"]}
                # ... outside the Americas one solid white edge line along the median's curb (PR #146)
                for k in ((0,) if centre_colour(lon) == "line_white" else (0, 1)):
                    out.append((look, CENTRE["w"], offset_polyline(
                        pts, ms * (w / 2 - EDGE_LINE["inset"] - 2 * k * CENTRE["gap"]))))
            out.append(({**GUTTER, "side": ms}, GUTTER["w"], offset_polyline(pts, ms * (w / 2 - GUTTER["w"] / 2))))
    if kind == "paved" and cls in CENTRE_CLASSES and w >= 6.0 and not spec.oneway:   # no paint on cobbles
        if centre_colour(lon) == "line_white":
            # outside the Americas one broken white line (the Gotthard road on Mapillary, 2026-10-18: ours had the
            # Americas' double line in white)
            out.append((LANE_LINE, LANE_LINE["w"], pts.copy()))
        else:
            look = {"m": centre_colour(lon), "tl": CENTRE["tl"], "p": CENTRE["p"]}
            for side in (1, -1):
                out.append((look, CENTRE["w"], offset_polyline(pts, side * CENTRE["gap"])))
    if kind == "paved" and cls in LANE_CLASSES:
        # lane lines (white dashes) where the driving width holds two or more lanes a direction
        parked = urban and cls in PARKING_CLASSES and not (not spec.oneway and cls in URBAN_ARTERIAL)
        # (a rural road's edge strips counted as lanes: three on every rural Interstate, GitHub #43)
        drive = w - ((PARKING_M if spec.oneway else 2 * PARKING_M) if parked else 2 * edge_margin(spec))
        lanes = spec.lanes if spec.lanes else int(drive // LANE_M)      # (OpenStreetMap's count where known)
        if spec.oneway and lanes >= 2:
            lw = drive / lanes
            for k in range(1, lanes):
                out.append((LANE_LINE, LANE_LINE["w"], offset_polyline(pts, driving_offset(spec) - drive / 2 + k * lw)))
        elif not spec.oneway and lanes >= 4:
            n = lanes // 2
            lw = drive / 2 / n
            for side in (1, -1):
                for k in range(1, n):
                    out.append((LANE_LINE, LANE_LINE["w"], offset_polyline(pts, side * k * lw)))
    if kind == "paved" and not has_sidewalks(spec):          # no curb: the asphalt's edge
        dw = EDGE_DECAL["w"]
        for side in (1, -1):
            line = offset_polyline(pts, side * (w / 2 + (EDGE_DECAL_AT - 0.5) * dw))
            # (u runs from the ribbon's left to its right: the road is on the right of the left side's, so the right
            # side's runs backwards)
            out.append(({**EDGE_DECAL, "side": side}, dw, line if side > 0 else line[::-1].copy()))
    if kind == "paved" and (not urban or not has_sidewalks(spec)) and cls in EDGE_LINE_CLASSES:   # no curb: edge lines
        for side in (1, -1):
            inset = max(EDGE_LINE["inset"], edge_margin(spec, side)) if highway_shoulders(spec) else EDGE_LINE["inset"]
            out.append((EDGE_LINE, EDGE_LINE["w"], offset_polyline(pts, side * (w / 2 - inset))))
    return out


JOIN_GAP_M = 14.0       # sidewalk ends this close (and facing each other) are joined: a sharp corner / road merge
JOIN_TURN_DEG = 70.0    # ... when the run turns by at most this to reach the other end


def _end_dir(pts, at_end):
    """Unit direction a run leaves by at its start (at_end False: pointing out of the run backwards) or end."""
    if at_end:
        d = pts[-1, :2] - pts[-2, :2]
    else:
        d = pts[0, :2] - pts[1, :2]
    n = math.hypot(*d)
    return d / n if n > 1e-9 else d


def join_walk_ends(runs, carriageways):
    """Sidewalk runs whose open ends face each other across a short gap merged into one run (the user,
    2026-10-14: sidewalks at sharp corners do not join; junctions.py makes no curb return under 35 degrees or with a
    long tangent, so each street's sidewalk stopped at the other's carriageway with bare ground between). runs: the
    runs near the tile before clipping ({pts, side, w, fid, j, open, ramp_fids}); two are merged when the straight
    gap between their ends stays off every carriageway and they are on the same side (one continuous polyline: the
    mesh mitres it, no seam). Pairs found greedily, nearest first. Returns the new list of runs."""
    ends = []                                   # (run index, at_end, point, leaving direction)
    for k, rn in enumerate(runs):
        p = rn["pts"]
        if len(p) < 2:
            continue
        for at_end in (False, True):
            if not rn["open"][1 if at_end else 0] or rn["j"][1 if at_end else 0]:
                continue                        # cut by the near box, or at a curb return: not a loose end
            ends.append((k, at_end, (p[-1] if at_end else p[0]), _end_dir(p, at_end)))
    pairs = []
    cos_t = dmath.cos(math.radians(JOIN_TURN_DEG))
    for a in range(len(ends)):
        for b in range(a + 1, len(ends)):
            ki, ei, qi, di = ends[a]
            kj, ej, qj, dj = ends[b]
            if ki == kj:
                continue
            gap = qj[:2] - qi[:2]
            L = math.hypot(*gap)
            if L < 0.3 or L > JOIN_GAP_M:
                continue
            u = gap / L
            if float(dnp.matmul(u, di)) < cos_t or float(dnp.matmul(-u, dj)) < cos_t:
                continue                        # each end must leave toward the other
            pairs.append((L, a, b))
    runs = [dict(r) for r in runs]
    alias = list(range(len(runs)))              # a merged run's index (runs consumed by merges point to it)
    used = set()
    for L, a, b in sorted(pairs):
        if a in used or b in used:
            continue
        ki, ei, qi, di = ends[a]
        kj, ej, qj, dj = ends[b]
        while alias[ki] != ki:
            ki = alias[ki]
        while alias[kj] != kj:
            kj = alias[kj]
        if ki == kj:
            continue
        ri, rj = runs[ki], runs[kj]
        if ri.get("footway") != rj.get("footway") or bool(ri.get("median")) != bool(rj.get("median")):
            continue                            # a change of kerb, width or surface ends the run
        # the pieces in travel order: ri toward its joined end, then rj away from its joined end
        pi_ = ri["pts"] if ei else ri["pts"][::-1]
        pj_ = rj["pts"] if not ej else rj["pts"][::-1]
        si = ri["side"] if ei else -ri["side"]
        sj = rj["side"] if not ej else -rj["side"]
        if si != sj:
            continue                            # opposite sides of the streets: not one sidewalk
        gap_pts = np.linspace(pi_[-1], pj_[0], max(2, int(L / 2.0) + 2))[1:-1]
        hw = 0.25 * (ri["w"] + rj["w"])
        if any(_seg_dist_min(cl, q[:2]) < h + hw * 0.5 for cl, h in carriageways for q in gap_pts):
            continue                            # the gap would cross a road
        used.update((a, b))
        pts = np.vstack([pi_, gap_pts, pj_]) if len(gap_pts) else np.vstack([pi_, pj_])
        j0 = ri["j"][0] if ei else ri["j"][1]
        j1 = rj["j"][1] if not ej else rj["j"][0]
        o0 = ri["open"][0] if ei else ri["open"][1]
        o1 = rj["open"][1] if not ej else rj["open"][0]
        runs[ki] = {"pts": densify(simplify(pts)), "side": si, "w": ri["w"], "fid": ri["fid"], "j": (j0, j1),
                    "open": (o0, o1), "median": bool(ri.get("median")),
                    "ramp_keys": sorted(set(ri.get("ramp_keys", [(ri["fid"], ri["side"])])
                                                               + rj.get("ramp_keys", [(rj["fid"], rj["side"])])))}
        if "footway" in ri:
            runs[ki]["footway"] = ri["footway"]
        runs[kj] = None
        alias[kj] = ki
    return [r for r in runs if r is not None]


def _seg_dist_min(line, p):
    import fast
    fast.require(0, "seg_dist_min")
    return fast._ef.seg_dist_min(np.asarray(line, np.float64), float(p[0]), float(p[1]))


def clip_polyline(pts, x0, y0, x1, y1):
    """The pieces of a polyline (k, D >= 2, xy first) inside the box, as a list of arrays (Liang-Barsky
    per segment, consecutive pieces joined; earthfast.clip_polyline). Pure."""
    import fast
    fast.require(74, "clip_polyline")
    P = np.ascontiguousarray(np.asarray(pts, np.float64))
    if P.ndim != 2 or len(P) < 2:
        return []
    out, starts = fast._ef.clip_polyline(P, float(x0), float(y0), float(x1), float(y1))
    out, starts = np.asarray(out), np.asarray(starts)
    return [out[starts[i]:starts[i + 1]].copy() for i in range(len(starts) - 1)]


def simplify(pts, tol=None, ztol=None):
    """Ramer-Douglas-Peucker on the xy of a polyline (k, D). ztol (D >= 3): a point is also kept where its height is
    more than this off the line between the kept ones (a deck drawn at its own heights: on xy alone a straight bridge
    kept its two ends in a tile and lost its rise between, 2.5 m below the abutment it met; a car drove into the
    ground, Baltimore's Lombard Street 2026-10-20). tol: SIMPLIFY_M, or roadsmooth's while the bends are rounded
    (0.25 m made its arcs corners again). Pure."""
    if tol is None:
        tol = roadsmooth.SIMPLIFY_M if roadsmooth.ON else SIMPLIFY_M
    if len(pts) < 3:
        return pts
    _native = getattr(fast._ef, "simplify_polyline", None)
    if _native is not None:
        dense = np.ascontiguousarray(pts, np.float64)
        if dense.ndim == 2:
            out = _native(dense, float(tol), None if ztol is None else float(ztol))
            return out.astype(pts.dtype, copy=False) if out.dtype != pts.dtype else out
    keep = np.zeros(len(pts), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        a, b = pts[i, :2], pts[j, :2]
        ab = b - a
        L = math.hypot(ab[0], ab[1])
        seg = pts[i + 1:j, :2]
        if len(seg) == 0:
            continue
        if L < 1e-9:
            d = dnp.hypot(seg[:, 0] - a[0], seg[:, 1] - a[1])
        else:
            d = np.abs(ab[0] * (seg[:, 1] - a[1]) - ab[1] * (seg[:, 0] - a[0])) / L
        if ztol is not None and pts.shape[1] >= 3:
            t = (np.clip(((seg[:, 0] - a[0]) * ab[0] + (seg[:, 1] - a[1]) * ab[1]) / (L * L), 0.0, 1.0)
                 if L >= 1e-9 else np.zeros(len(seg)))
            dz = np.abs(pts[i + 1:j, 2] - (pts[i, 2] + t * (pts[j, 2] - pts[i, 2])))
            d = np.maximum(d, dz * (tol / ztol))
        k = int(np.argmax(d))
        if d[k] > tol:
            m = i + 1 + k
            keep[m] = True
            stack.append((i, m))
            stack.append((m, j))
    return pts[keep]


def densify(pts, spacing=MAX_SPACING):
    """Nodes added so no two are more than `spacing` m apart (xy). Pure."""
    import fast
    pts = np.asarray(pts, np.float64)
    if not len(pts):
        return pts
    fast.require(0, "densify")
    return fast._ef.densify(pts, float(spacing))     # the Rust loop


WALK_DRAPE_M = 2.0      # m between the ground samples under a sidewalk (roadmesh.DRAPE_STEP: the road mesh's edges)
WALK_GROUND_M = 0.5     # ... on the drawn ground (ground): its squares' kinks then cost the run under 0.5 cm over
                        # WALK_DRAPE_TOL_M (a 3 m dip on a hill, 1/32 m quantum: 1.9-2.0 cm; every 1 m: 2.7-2.8)
WALK_DRAPE_TOL_M = 0.02     # m a sidewalk point dropped again may lie off the line through its kept neighbours
# sidewalks v2: a walk's point kept where its (x, y, z, reveal, a quarter of its back's drop) leave the line through its kept
# neighbours by more than this (the guide's granularity: the mesh and the draped road agree along the curb)
WALK_V2_TOL_M = 0.025
WALK_V2_TOE_M = 0.4         # m past the slab's outer edge where its back's toe meets the ground (BACK_RUN x ~0.2 m)
DRIVE_KEEP_M = 1.5          # m past a run's ends a driveway's lowered kerb still counts (its flare reaches in)
# the streets whose walks take the tile's inferred house drives (buildings.doors: a door's drive straight to the nearest
# road, which along a collector is mostly the back fence of a subdivision's houses, no driveway in the aerials)
DRIVE_CLASSES = {"residential", "living_street", "unclassified", "service"}


def _sw_v2():
    import sidewalks
    return sidewalks.V2


def road_rolls(seen, country, widths):
    """fid -> kerb_roll of a tile's road (sidewalks v2), memoised: its spec's rule, then (a rolled candidate only)
    whether its buildings wall it (widths(id, lonlat) -> (carriageway, sidewalk) or None: roadwidth's measurement,
    memoised per road)."""
    rolls = {}

    def roll_of(fid):
        if fid not in rolls:
            r = 0.0
            if fid in seen:
                f, i, spec = seen[fid]
                r = kerb_roll(spec, country)
                if r and widths is not None:
                    a = f.coord_off[f.ring_off[f.part_off[i]]]
                    b = f.coord_off[f.ring_off[f.part_off[i + 1]]]
                    m = widths(str(f.ids[i]), f.lonlat[a:b]) if b > a else None
                    r = kerb_roll(spec, country, None if m is None else float(m[0]) + 2.0 * float(m[1]))
                    if r:
                        r = kerb_roll(spec, country, None, town_frontage(widths, f.lonlat[a:b], spec.width))
            rolls[fid] = r
        return rolls[fid]
    return roll_of


def curb_rows(roads):
    """[(fid, half width, centreline xy, (x0, y0, x1, y1))] of the roads with sidewalks (corner_rolls)."""
    out = []
    for fid, spec, pts, _ in roads:
        if has_sidewalks(spec) and len(pts) >= 2:
            xy = np.asarray(pts, np.float64)[:, :2]
            out.append((fid, spec.width / 2, xy, (*xy.min(0).tolist(), *xy.max(0).tolist())))
    return out


def corner_rolls(arc, rows, roll_of):
    """(rolled share at the curb return's start, at its end) (sidewalks v2): the kerb of the road whose curb line each
    end of arc lies on (|distance to its centreline - its half width| least, under 1 m; else vertical). rows:
    curb_rows'; roll_of: road_rolls'."""
    arc = np.asarray(arc, np.float64)
    out = []
    for q in (arc[0], arc[-1]):
        best = None
        for fid, half, xy, (x0, y0, x1, y1) in rows:
            if q[0] < x0 - half - 2 or q[0] > x1 + half + 2 or q[1] < y0 - half - 2 or q[1] > y1 + half + 2:
                continue
            d = abs(float(_seg_dist_min(xy, q[:2])) - half)
            if best is None or (d, str(fid)) < best:
                best = (d, str(fid), fid)
        out.append(float(roll_of(best[2])) if best is not None and best[0] < 1.0 else 0.0)
    return tuple(out)


def walk_drives(run0, lines, curb0=None):
    """[(s0, s1)] where driveways cross a walk's centreline run0 (k, >= 2): stations along its curb line curb0 (k, >= 2,
    row for row: the stations the mesh's ramps take; None: along run0) (sidewalks v2: its lowered kerb and apron
    there; earthfast walk_crossings). lines: [(centreline (m, 2), half width)]."""
    run0 = np.asarray(run0, np.float64)
    if not lines or len(run0) < 2:
        return []
    xy = np.ascontiguousarray(run0[:, :2])
    lo, hi = xy.min(0) - 10.0, xy.max(0) + 10.0
    near = [(np.asarray(ln, np.float64)[:, :2], h) for ln, h in lines
            if len(ln) >= 2 and bool((np.max(ln, 0)[:2] >= lo).all()) and bool((np.min(ln, 0)[:2] <= hi).all())]
    if not near:
        return []
    import fast
    import sidewalks
    fast.require(sidewalks.V2_NATIVE, "walk crossings")
    pts = np.ascontiguousarray(np.concatenate([ln for ln, _ in near]), np.float64)
    off = np.r_[0, np.cumsum([len(ln) for ln, _ in near])].astype(np.int64)
    got = list(fast._ef.walk_crossings(xy, pts, off, np.array([h for _, h in near], np.float64)))
    if curb0 is None or not got:
        return _merge_drives(got)
    sc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    sk = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(np.asarray(curb0, np.float64)[:, :2], axis=0).T))]
    # (beyond the ends: the end's own scale; a range's middle mapped, its half width kept)
    out = []
    for a, b in got:
        m, h = 0.5 * (a + b), 0.5 * (b - a)
        mk = float(dnp.interp(m, sc, sk)) + (m - sc[-1] if m > sc[-1] else min(m, 0.0))
        out.append((mk - h, mk + h))
    return _merge_drives(out)


def _merge_drives(ranges):
    """Sorted ranges, those closer than sidewalks.DRIVE_MERGE_M merged (two drives' flares meeting: one lowering), on
    a whole run before any tile takes its piece of them (one answer either side of a seam)."""
    import sidewalks
    out = []
    for a, b in sorted(ranges):
        if out and a - out[-1][1] < sidewalks.DRIVE_MERGE_M:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def walk_drive_ranges(walks, drives):
    """Sidewalks v2: the drives of build_tile's walks (in place) gain where the road tile's house and garage driveways
    (buildings.doors / garage_drives chunks: centreline n, width w) cross them, merged with the mapped ones."""
    lines = [(np.asarray(ch["n"], np.float64)[:, :2], float(ch["w"]) / 2) for ch in drives
             if ch.get("n") is not None and len(ch["n"]) >= 2 and ch.get("w")]
    if not lines:
        return
    for wk in walks:
        if "corner" in wk or "disc" in wk or "roll" not in wk or wk.get("median") or not wk.get("minor"):
            continue
        import sidewalks
        curb, _ = sidewalks.run_geometry(wk["pts"], wk["side"], wk.get("w", SIDEWALK["w"]), wk.get("end_n"))
        got = walk_drives(wk["pts"], lines, curb)
        if got:
            wk["drives"] = _merge_drives(list(wk.get("drives", ())) + got)


def drives_on(run, run0, drives0):
    """drives0 (along the curb line run0) along run, a piece's curb line (its start on run0), those within
    DRIVE_KEEP_M of it."""
    if not drives0:
        return []
    run, run0 = np.asarray(run, np.float64), np.asarray(run0, np.float64)
    a, b = run0[:-1, :2], run0[1:, :2]
    d = b - a
    L = dnp.hypot(d[:, 0], d[:, 1])
    t = np.clip(((run[0, :2] - a) * d).sum(1) / np.where(L > 0, L * L, 1.0), 0.0, 1.0)
    p = a + d * t[:, None]
    j = int(np.argmin(dnp.hypot(*(p - run[0, :2]).T)))
    s0 = float(np.r_[0.0, np.cumsum(L)][j] + t[j] * L[j])
    length = float(np.sum(dnp.hypot(*np.diff(run[:, :2], axis=0).T)))
    return [(float(x) - s0, float(y) - s0) for x, y in drives0
            if float(y) - s0 > -DRIVE_KEEP_M and float(x) - s0 < length + DRIVE_KEEP_M]


def _drape_walks_v2(frame, elev, walks, ground):
    """drape_walks under sidewalks v2: every run sampled every WALK_GROUND_M m (WALK_DRAPE_M on elev), its curb line on
    the ground, its reveal (the walk's own smoothed profile: earthfast sidewalk_probes / sidewalk_reveal) and its back's
    drop to the ground WALK_V2_TOE_M past its outer edge at every sample, kept where their shape needs (WALK_V2_TOL_M);
    a corner's arc on the ground with its reveal and rolled share (from the runs ending at its ends, else roll_ends:
    one kerb where they meet), its outer points at the slab's top the runs reach there and the ground under them. The
    walks' records get pts (centreline, z the curb line's ground), hv, drop (runs), roll; corners hv, roll, otoe, abs.
    One ground call."""
    import fast
    import sidewalks
    fast.require(sidewalks.V2_NATIVE, "sidewalks v2 profile")
    step = WALK_DRAPE_M if ground is None else WALK_GROUND_M

    def nominal(wk, roll):
        roll = np.clip(np.asarray(roll, np.float64), 0.0, 1.0)
        h = float(wk.get("height", wk.get("h", sidewalks.CURB_H)))
        if h < sidewalks.REVEAL_MIN:        # (a low edge keeps its own height)
            f = np.full(len(roll), h)
            return f, f, f
        return (h + roll * (sidewalks.ROLLED_H - h), np.full(len(roll), sidewalks.REVEAL_MIN),
                sidewalks.REVEAL_MAX + roll * (sidewalks.ROLLED_MAX - sidewalks.REVEAL_MAX))

    items, ends = [], []
    for wk in walks:
        if "disc" in wk:
            d = np.asarray(wk["disc"]["ring"], np.float64)
            items.append(("disc", wk, np.vstack([d, np.asarray(wk["disc"]["apex"], np.float64).reshape(1, 3)])))
        elif "corner" in wk:
            c = wk["corner"]
            items.append(("corner", wk, np.asarray(c["arc"], np.float64)))
        else:
            w = float(wk.get("w", SIDEWALK["w"]))
            pts = densify(np.asarray(wk["pts"], np.float64)[:, :3], step)
            curb, out = sidewalks.run_geometry(pts, wk["side"], w, wk.get("end_n"))
            roll = float(wk.get("roll", 0.0))
            items.append(("run", wk, (pts, curb, out, w, roll)))
            ends.extend(((curb[0, :2], roll), (curb[-1, :2], roll)))
    if not items:
        return
    probe_xy, probe_n, probe_toe, h0s, los, his, wv, extra = [], [], [], [], [], [], [], []
    for kind, wk, data in items:
        if kind == "disc":
            extra.append(data[:, :2])
            continue
        if kind == "corner":
            c = wk["corner"]
            arc = data
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(arc[:, :2], axis=0).T))]
            fallback = c.get("roll_ends", (0.0, 0.0))
            r_ends = []
            for q, fb in ((arc[0, :2], fallback[0]), (arc[-1, :2], fallback[1])):
                got = [r for p, r in ends if float(dnp.hypot(*(p - q))) < 0.05]
                r_ends.append(got[0] if got else float(fb))
            t = s / s[-1] if s[-1] > 0 else np.zeros(len(s))
            roll = r_ends[0] + (r_ends[1] - r_ends[0]) * (t * t * (3.0 - 2.0 * t))
            wk["_v2"] = roll
            probe_xy.append(arc[:, :2])
            probe_n.append(np.asarray(c["inward"], np.float64)[:, :2])
            probe_toe.append(np.full(len(arc), 2.5 + WALK_V2_TOE_M))
            h0, lo, hi = nominal(wk, roll)
            wv.append(np.full(len(arc), np.nan))
            extra.append(arc[:, :2])
            toe = np.asarray([q[:2] for q in c["outer"]], np.float64).reshape(-1, 2)
            if len(toe) >= 2:
                toe[[0, -1]] += WALK_V2_TOE_M * np.asarray(c["inward"])[[-1, 0], :2]
            extra.append(toe)
        else:
            pts, curb, out, w, roll = data
            probe_xy.append(curb[:, :2])
            probe_n.append(out)
            probe_toe.append(np.full(len(curb), w + WALK_V2_TOE_M))
            h0, lo, hi = nominal(wk, np.full(len(curb), roll))
            wv.append(np.full(len(curb), w))
            extra.append(curb[:, :2])
        h0s.append(h0)
        los.append(lo)
        his.append(hi)
    cat = (lambda a, shape: np.ascontiguousarray(np.concatenate(a), np.float64) if a else np.zeros(shape))  # noqa: E731
    probes = fast._ef.sidewalk_probes(cat(probe_xy, (0, 2)), cat(probe_n, (0, 2)), cat(probe_toe, (0,))) \
        if probe_xy else np.zeros((0, 2))
    xy = np.concatenate([probes] + extra)
    if ground is not None:
        u = np.asarray(ground(xy[:, 0], xy[:, 1]), np.float64)
    else:
        la, lo_, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        _, _, u = frame.geodetic_to_enu(la, lo_, np.asarray(elev(la, lo_), np.float64))
        u = np.asarray(u, np.float64)
    hv_all, drop_all = fast._ef.sidewalk_reveal(np.ascontiguousarray(u[:len(probes)]), cat(h0s, (0,)), cat(los, (0,)),
                                                cat(his, (0,)), cat(wv, (0,))) if probe_xy else (np.zeros(0),) * 2
    k, e = 0, len(probes)
    for kind, wk, data in items:
        if kind == "disc":
            z = u[e:e + len(data)]
            e += len(data)
            ring, apex = data[:-1].copy(), data[-1].copy()
            ring[:, 2], apex[2] = z[:-1], z[-1]
            wk["disc"] = {**wk["disc"], "ring": ring, "apex": apex}
            continue
        if kind == "corner":
            c = wk["corner"]
            arc = data.copy()
            n = len(arc)
            hv = np.asarray(hv_all[k:k + n], np.float64)
            k += n
            arc[:, 2] = u[e:e + n]
            e += n
            outer = np.asarray([q[:3] if len(q) >= 3 else (*q[:2], 0.0) for q in c["outer"]], np.float64).reshape(-1, 3)
            otoe = u[e:e + len(outer)]
            e += len(outer)
            cs = sidewalks.CROSS_SLOPE
            top_end = arc[-1, 2] + hv[-1] + float(dnp.hypot(*(outer[0, :2] - arc[-1, :2]))) * cs
            top_start = arc[0, 2] + hv[0] + float(dnp.hypot(*(outer[-1, :2] - arc[0, :2]))) * cs
            tops = np.full(len(outer), 0.5 * (top_end + top_start))
            tops[0], tops[-1] = top_end, top_start
            roll = wk.pop("_v2")
            wk["corner"] = {**c, "arc": arc, "outer": [(float(q[0]), float(q[1]), float(t)) for q, t in zip(outer, tops)],
                            "hv": hv, "roll": roll, "otoe": np.asarray(otoe, np.float64), "abs": True}
            continue
        pts, curb, out, w, roll = data
        n = len(pts)
        hv = np.asarray(hv_all[k:k + n], np.float64)
        drop = np.asarray(drop_all[k:k + n], np.float64)
        k += n
        z = u[e:e + n]
        e += n
        drop = np.where(np.isfinite(drop), drop, hv + w * sidewalks.CROSS_SLOPE + sidewalks.SINK)
        cols = np.column_stack([pts[:, 0], pts[:, 1], z, hv, drop])
        weighted = cols.copy()
        weighted[:, 4] *= 0.25
        cols = densify(cols[sidewalks.simplify(weighted, WALK_V2_TOL_M)])
        wk["pts"] = np.ascontiguousarray(cols[:, :3])
        wk["hv"] = np.ascontiguousarray(cols[:, 3])
        wk["drop"] = np.ascontiguousarray(cols[:, 4])


def drape_walks(frame, elev, walks, ground=None):
    """The sidewalk runs and corner pieces of build_tile's walks put on the ground, in place: z = elev at the curb line,
    as the road mesh's draped edges there. The runs carried the road's centreline z, sampled at its vertices only and
    interpolated along straight stretches (simplify keeps the xy bends), so a sidewalk crossing a dip ran as a chord
    up to the dip's depth in the air beside the draped road. Each run is sampled every WALK_DRAPE_M m, thinned to the
    points the ground's shape needs (WALK_DRAPE_TOL_M) and densified again: a flat street keeps exactly its points.
    One elev call (its cost is per call). ground(x (n,), y (n,)) -> z (n,): the terrain block's drawn ground in the
    frame (roadmesh.drawn_ground), which the road surfaces lie on (roadmesh.build follow) and elev is off by its
    height quantum and more between its samples; the curbs take it instead, sampled every WALK_GROUND_M m (the user,
    2026-10-21: sidewalks on the drawn ground with upstream's road surfaces). One ground call. (Sidewalks v2:
    _drape_walks_v2.)"""
    import sidewalks
    if sidewalks.V2:
        for wk in walks:
            if "town" in wk:
                p = wk["town"]["pts"]
                if ground is None:
                    la, lo, _ = frame.enu_to_geodetic(p[:, 0], p[:, 1], 0.)
                    p[:, 2] = frame.geodetic_to_enu(la, lo, elev(la, lo))[2]
                else:
                    p[:, 2] = ground(p[:, 0], p[:, 1])
        return _drape_walks_v2(frame, elev, [w for w in walks if "town" not in w], ground)
    items, xy = [], []
    for wk in walks:
        if "disc" in wk:                    # (an island's planting: its ring and its middle on the ground)
            d = np.asarray(wk["disc"]["ring"], np.float64)
            pts = np.vstack([d, np.asarray(wk["disc"]["apex"], np.float64).reshape(1, 3)])
            items.append((wk, pts))
            xy.append(pts[:, :2])
            continue
        if "corner" in wk:
            arc = np.asarray(wk["corner"]["arc"], np.float64)
            items.append((wk, arc))
            xy.append(arc[:, :2])
            continue
        pts = densify(np.asarray(wk["pts"], np.float64), WALK_DRAPE_M if ground is None else WALK_GROUND_M)
        curb, _ = sidewalks.run_geometry(pts, wk["side"], wk.get("w", SIDEWALK["w"]))
        items.append((wk, pts))
        xy.append(curb[:, :2])
    if not items:
        return
    xy = np.concatenate(xy)
    if ground is not None:
        u = np.asarray(ground(xy[:, 0], xy[:, 1]), np.float64)
    else:
        la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        _, _, u = frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))
    k = 0
    for wk, pts in items:
        z = u[k:k + len(pts)]
        k += len(pts)
        if "disc" in wk:
            ring, apex = pts[:-1].copy(), pts[-1].copy()
            ring[:, 2], apex[2] = z[:-1], z[-1]
            wk["disc"] = {**wk["disc"], "ring": ring, "apex": apex}
            continue
        if "corner" in wk:
            c = wk["corner"]
            arc = pts.copy()
            arc[:, 2] = z
            # the outer corners: the ends at the ends of the arc (where the runs' slabs end), the rest between
            zo = 0.5 * (z[0] + z[-1])
            outer = [tuple(q) for q in c["outer"]]
            outer = [(*outer[0][:2], z[-1])] + [(*q[:2], zo) for q in outer[1:-1]] + [(*outer[-1][:2], z[0])]
            wk["corner"] = {**c, "arc": arc, "outer": outer}
            continue
        pts = pts.copy()
        pts[:, 2] = z
        wk["pts"] = densify(pts[sidewalks.simplify(pts, WALK_DRAPE_TOL_M)])


def split(pts, n=MAX_NODES):
    """Chunks of at most n nodes sharing their end nodes. Pure."""
    if len(pts) <= n:
        return [pts]
    out, i = [], 0
    while i < len(pts) - 1:
        out.append(pts[i:i + n])
        i += n - 1
    return out


def tile_bbox(tx, ty):
    """A tile's box (x0, y0, x1, y1) in its frame: an anchor tile's square; a geotile's (tx a geotiles.GeoBox, ty
    None) its quad's bounding box in its own frame, an OwnedBox (box_owns: its own points exactly)."""
    b = getattr(tx, "box", None)
    if b is not None:
        return b
    return tx * TILE, ty * TILE, (tx + 1) * TILE, (ty + 1) * TILE


def box_owns(box, x, y):
    """geotiles.box_owns: the tile's own points (a geotile's exactly, an anchor tile's half-open box)."""
    import geotiles
    return geotiles.box_owns(box, x, y)


def tile_side(tx, ty):
    """m: the side of a square of the tile's area (TILE for an anchor tile)."""
    side = getattr(tx, "side", None)
    return side() if side is not None else TILE


def box_gap(x0, y0, x1, y1, x, y):
    """m from (x, y) to the nearest point of the box [x0, x1] x [y0, y1] (Euclidean; 0 inside)."""
    return math.hypot(max(x0 - x, x - x1, 0.0), max(y0 - y, y - y1, 0.0))


def tiles_near(x, y, radius):
    """Tile keys whose square comes within `radius` of (x, y): the Euclidean distance to its nearest point, a disc (the
    user, 2026-10-28: "change the quality/view distance radius from a square to a circle"). Before it was the square
    (Chebyshev): its corners reached 41 % farther than its sides, ~27 % more tiles than the disc for no reach ahead
    (the anchor frame's axes are not the way the car drives). Order: tx, then ty (as before)."""
    fast.require(551, "tracker_near")
    return fast._ef.tracker_near(x, y, radius, TILE, 1, None)


def tile_distance(tx, ty, x, y):
    """m from (x, y) to tile (tx, ty)'s square (Euclidean, as tiles_near; 0 inside)."""
    return box_gap(*tile_bbox(tx, ty), x, y)


def wanted_tiles(x, y, vx=0.0, vy=0.0):
    """The tile keys the mod should have around (x, y): those within SEND_M, and moving at FAST_MS or more also those
    within CORRIDOR_M of the path ahead, up to LEAD_S of driving (LEAD_MAX_M at most)."""
    fast.require(551, "anchor_wanted")
    return fast._ef.anchor_wanted((x, y), (vx, vy))


def path_key(x, y, vx, vy):
    """The build order at speed: by how far along the path ahead the tile is, its sideways distance from the path
    counting SIDE_PENALTY times, a tile behind the car by its distance times SIDE_PENALTY (after those ahead)."""
    fast.require(551, "road_path_rank")
    speed = math.hypot(vx, vy)
    return functools.partial(fast._ef.road_path_rank, p=(x, y), unit=(vx / speed, vy / speed), tile=TILE,
                             penalty=SIDE_PENALTY, lead=LEAD_MAX_M)


def _tracker_cone(conn, aid):
    import farfield
    cam = getattr(conn, "cam", None)
    if isinstance(cam, dict) and getattr(conn, "cam_aid", None) == aid:
        return farfield.view_cone(cam) or ()
    return ()


def view_key(conn, aid, x, y):
    import farfield
    fast.require(551, "road_view_rank")
    return functools.partial(fast._ef.road_view_rank, p=(x, y), tile=TILE, cone=_tracker_cone(conn, aid),
                             penalty=farfield.VIEW_PENALTY)


def cells_of_tile(frame, tx, ty, margin=OVERLAP):
    x0, y0, x1, y1 = tile_bbox(tx, ty)
    lat, lon, _ = frame.enu_to_geodetic(np.array([x0 - margin, x1 + margin, x0 - margin, x1 + margin]),
                                        np.array([y0 - margin, y0 - margin, y1 + margin, y1 + margin]), 0.0)
    return mapcells.cells_for_bbox(float(np.min(lat)), float(np.min(lon)), float(np.max(lat)), float(np.max(lon)))


TILE_BUILDING_LAYERS = ("buildings", "building_parts", "water")   # a road tile's own cells, with its buildings


def tile_needs(frame, tx, ty, buildings=True, widths=True, water_ring=0):
    """The (cell, layer)s a road tile asks the map data for, nearest first (MapData.warm, before building it): the
    roads, infrastructure (bridges) and land use of the cells under it and their buildings (buildings on), the roads of the ring
    around (grading's neighbours), the buildings of two rings around (widths on: roadwidth's walls) and the water of
    water_ring cells around (seacarve's rasters and river lines), and the roads of the second ring (gradesep's
    neighbours of the first)."""
    keys = cells_of_tile(frame, tx, ty)
    if not keys:
        return []
    z = keys[0].z
    n = 1 << z
    x0, x1 = min(k.x for k in keys), max(k.x for k in keys)
    y0, y1 = min(k.y for k in keys), max(k.y for k in keys)
    cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)

    def ring(r):
        out = [mapcells.CellKey(z, x % n, y) for x in range(x0 - r, x1 + r + 1) for y in range(y0 - r, y1 + r + 1)
               if 0 <= y < n]
        return sorted(out, key=lambda k: (abs((k.x - cx + n / 2) % n - n / 2) + abs(k.y - cy), k))
    own = set(keys)
    # land use with every tile: parks, yards and billboards (worldprops), and industry._named_plants. Asked for
    # alone after the rest it was ~5 s of a first visit's Manhattan road tile, 2026-11-02.
    tile = ("roads", "infrastructure", "land_use") + (TILE_BUILDING_LAYERS if buildings else ())
    needs = [(k, ly) for k in sorted(keys) for ly in tile]
    needs += [(k, "roads") for k in ring(1) if k not in own]
    # (and the ring past that: gradesep reads the neighbours of every cell whose level ranges are asked, the ring's too)
    import gradesep
    if gradesep.ON:
        r1 = set(ring(1))
        needs += [(k, "roads") for k in ring(2) if k not in r1]
    if widths:      # the walls of the cells the ring's roads cross, each with its neighbours' buildings
        needs += [(k, "buildings") for k in ring(2) if k not in own]
    if water_ring:
        done = {k for k, ly in needs if ly == "water"}
        needs += [(k, "water") for k in ring(water_ring) if k not in done]
    return needs


COVER_MARGIN_M = 30.0   # m past the tile: the ground carriageways a deck's parapet is tested against (build_tile cover_out)


def lane_layout(spec):
    """(driving width m, lanes) of a road as its lane lines are painted (extras) and the AI drives it (navgraph): the
    carriageway less a town street's parking lanes or a rural road's edge strips (counted as lanes, every rural
    Interstate had three, GitHub #43), its lanes OpenStreetMap's count or as many LANE_M as fit (at least 1). Pure."""
    w, cls = spec.width, spec.cls
    import franceroads
    if franceroads.enabled(spec) and not spec.urban:
        drive = max(2.5, w - 2 * min(.15, edge_margin(spec)))
        lanes = int(spec.lanes) if spec.lanes else max(1 if spec.oneway else 2, int(drive // LANE_M))
        return drive, lanes
    parking = parking_width(spec)
    drive = w - (parking or 2 * edge_margin(spec))
    # a busway with no mapped count is one lane: the class's 7 m is the carriageway, not two stripes
    lanes = int(spec.lanes) if spec.lanes else (1 if spec.cls == "busway" else int(drive // LANE_M))
    import markings
    if lanes > 1 and w / lanes < markings.MIN_LANE_M:   # (a count the road has no room for: a tag, or a way of a stretch)
        lanes = int(w // markings.MIN_LANE_M)
    return drive, max(1, lanes)


def lane_tags(feats, i):
    """OpenStreetMap's lane tags of feature i ({key: value}, railtags.LANE_COLUMNS joined by MapData), or None."""
    import railtags
    out = {}
    for k in railtags.LANE_COLUMNS:
        if k in ("junction", "lanes"):
            continue                            # (read by roads._rings / roadlanes.generated_counts)
        col = feats.attrs.get(railtags.lane_attr(k))
        if col is not None and col[i] not in (None, ""):
            out[k] = col[i]
    import franceroads
    return franceroads.observed_lane_tags(feats, i, out)


def lane_tag_parts(feats, i):
    """Feature i's stretches of OpenStreetMap's lane tags: [(start, end, way id or None, tags or None)] fractions along
    it, one stretch whole unless it was made from several ways (Overture merges the ways between two junctions; each has
    its own lane tags, a 2+1 road's alternate along one segment). Tags hold the way's own "lanes" where the way has lane
    tags; lane_tags(feats, i) is the way covering most of the feature."""
    import fast
    import railtags
    parts = feats.attrs.get(railtags.LANE_PARTS)
    if parts is not None:
        fast.require(383, "lane_tag_parts")
        got = fast._ef.lane_tag_parts(parts[i])
        if got is not None:
            return got
    rec = feats.attrs.get("src_record")
    return [(0.0, 1.0, railtags.way_id(str(rec[i])) if rec is not None else None, lane_tags(feats, i))]


def mark_poly(pts):
    """A white painted shape's road chunk: pts (k, 2 or 3), a convex polygon (draped by roadmesh: its z doesn't count)."""
    return {"m": "line_white", "w": 0.0, "tl": EDGE_LINE["tl"], "p": CENTRE["p"], "layer": "mark",
            "poly": [[round(float(v), 3) for v in q] for q in pts], "uvq": [[0.5, 0.5]] * len(pts), "n": []}


def _chunk(look, w, c):
    out = {"m": look["m"], "w": round(float(w), 2), "tl": look["tl"], "p": look["p"],
           "n": [[round(float(v), 3) for v in p] for p in c]}
    if look.get("layer"):
        out["layer"] = look["layer"]
    if isinstance(look.get("dash"), tuple):
        import roadmarkings
        out.update(dash=look["dash"], phase=roadmarkings.phase(look.get("_source", c), c[0]) + look.get("_phase0", 0.0))
    if "ramp_merge" in look:
        out["ramp_merge"] = look["ramp_merge"]
    return out


def _surface_pieces(look, width, line, box, ends=(True, True), s_off=0.0, s_len=None):
    """The carriageway chunks of `line` (k, 3) cut to box. A dirt or gravel strip (look "aspect", DIRT_LOOK) is rounded
    at its sharp bends first, the whole line (roadmesh.round_dirt_centerline, before the 12 m densify; every tile rounds
    the same arcs), and each chunk carries s0 / s1 (m along the line to its ends: the ruts run on across a tile's edge),
    slen (the line's length) and fends (ends: which of the line's ends are open, its strip fading out there:
    _strip_open_ends). From PR #455; the distance rides through the cut as a fourth column. s_off, s_len: a piece of a
    longer strip (strip_runs): its start's distance along the whole line and that line's length, so the ruts run on
    across tiles whether or not a tile sees the cut. Pure."""
    line = np.asarray(line, np.float64)
    if not look.get("aspect") or len(line) < 2:
        return [_chunk(look, width, c) for piece in clip_polyline(line, *box)
                for c in split(densify(simplify(piece))) if len(c) >= 2]
    rl = densify(roadmesh.round_dirt_centerline(simplify(line[:, :3]), float(width) / 2.0))
    d = np.diff(rl[:, :2], axis=0)
    s = float(s_off) + np.r_[0.0, np.cumsum(dnp.hypot(d[:, 0], d[:, 1]))]
    slen = round(float(s[-1] if s_len is None else max(float(s_len), s[-1])), 2)
    fends = [int(bool(ends[0])), int(bool(ends[1]))]
    out = []
    for piece in clip_polyline(np.c_[rl, s], *box):
        for c in split(piece, DIRT_SPLIT):
            if len(c) >= 2:
                ch = _chunk(look, width, c[:, :3])
                ch.update(s0=round(float(c[0, 3]), 3), s1=round(float(c[-1, 3]), 3), slen=slen, fends=fends)
                out.append(ch)
    return out


STRIP_PAVED_STEP_M = 1.0    # m between the strip's points tested against the paved carriageways (strip_runs)
STRIP_PAVED_MARGIN_M = 0.3  # m past a paved road's half width its asphalt reaches (surface.PHOTO_ROAD_EDGE_M and some)


def _built_segments(roads):
    """(a (m, 2), b (m, 2), half widths (m,)) of the paved and cobbled carriageways among roads ((fid, spec, centreline,
    lon)), or None when there are none (strip_runs). Pure."""
    a, b, hw = [], [], []
    for _fid, spec, pts, _lon in roads:
        if spec is None or spec.kind not in BUILT:
            continue
        xy = np.asarray(pts, np.float64)[:, :2]
        if len(xy) < 2:
            continue
        a.append(xy[:-1])
        b.append(xy[1:])
        hw.append(np.full(len(xy) - 1, spec.width / 2 + STRIP_PAVED_MARGIN_M))
    if not a:
        return None
    return np.ascontiguousarray(np.vstack(a)), np.ascontiguousarray(np.vstack(b)), np.ascontiguousarray(np.concatenate(hw))


def strip_runs(pts, paved):
    """[(run (k, 3), (cut at its start, cut at its end), its start's distance along pts, pts' length)] of a dirt or gravel
    strip's centreline pts (k, 3) without the
    stretches inside a paved carriageway (paved: _built_segments' or None): a track crossing an asphalt road was drawn
    over it, its ruts across the lanes (GitHub #771, the user's three examples). The whole line, uncut, where it meets
    none. earthfast.points_near_segments on the line every STRIP_PAVED_STEP_M."""
    pts = np.asarray(pts, np.float64)
    if paved is None or len(pts) < 2:
        return [(pts, (False, False), 0.0, None)]
    a, b, hw = paved
    lo, hi = pts[:, :2].min(0) - float(hw.max()), pts[:, :2].max(0) + float(hw.max())
    near = (np.maximum(a[:, 0], b[:, 0]) >= lo[0]) & (np.minimum(a[:, 0], b[:, 0]) <= hi[0]) & \
        (np.maximum(a[:, 1], b[:, 1]) >= lo[1]) & (np.minimum(a[:, 1], b[:, 1]) <= hi[1])
    if not near.any():
        return [(pts, (False, False), 0.0, None)]
    import fast
    fast.require(0, "points_near_segments")
    line = densify(pts, spacing=STRIP_PAVED_STEP_M)
    inside = np.asarray(fast._ef.points_near_segments(np.ascontiguousarray(line[:, :2]), a[near], b[near], hw[near]),
                        bool)
    if not inside.any():
        return [(pts, (False, False), 0.0, None)]
    sl = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line[:, :2], axis=0).T))]
    out, i, n = [], 0, len(line)
    while i < n:
        if inside[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and not inside[j + 1]:
            j += 1
        if j > i:
            out.append((line[i:j + 1], (i > 0, j < n - 1), float(sl[i]), float(sl[-1])))
        i = j + 1
    return out


def _strip_open_ends(roads, rings, seen, near, skip=lambda spec: False):
    """{index in roads: (start open, end open)} of the dirt and gravel strips among roads ((fid, spec, centreline, lon),
    build_tile's, rings its lon/lat parts in the same order, seen fid -> (feats, i, spec)). An end is open (its strip
    fades out, roadmesh END_FADE_M) unless another strip road's line passes within STRIP_JOIN_M of it (a junction, the
    next segment of the road: a fade there left a gap in the road), the road comes back to it (a loop), or it is not an
    end of its feature's own line (the road goes on over a bridge or through a tunnel). Only the ends in the box near
    (x0, y0, x1, y1: NEAR_M round the tile) are tested, against the lines there: every road at such an end passes
    through it, so the tiles agree. skip(spec): roads without a strip (rough ground). Pure."""
    idx = [k for k, r in enumerate(roads) if r[1].kind in DIRT_LOOK and not skip(r[1])]
    if not idx:
        return {}
    cell = STRIP_JOIN_M
    nx0, ny0, nx1, ny1 = near
    V = np.concatenate([roads[k][2][:, :2] for k in idx])
    R = np.repeat(np.arange(len(idx)), [len(roads[k][2]) for k in idx])
    same = R[:-1] == R[1:]
    A, B, SR = V[:-1][same], V[1:][same], R[:-1][same]
    lo, hi = np.minimum(A, B), np.maximum(A, B)
    keep = (hi[:, 0] >= nx0 - cell) & (lo[:, 0] <= nx1 + cell) & (hi[:, 1] >= ny0 - cell) & (lo[:, 1] <= ny1 + cell)
    A, B, SR = A[keep], B[keep], SR[keep]
    AB = B - A
    L2 = np.maximum((AB * AB).sum(1), 1e-12)
    tips = np.array([[roads[k][2][0, :2], roads[k][2][-1, :2]] for k in idx])      # (n, 2 ends, 2)
    loop = dnp.hypot(*(tips[:, 0] - tips[:, 1]).T) < cell
    joined = np.zeros((len(idx), 2), bool)
    for e in (0, 1):
        E = tips[:, e]
        inn = np.nonzero((E[:, 0] >= nx0) & (E[:, 0] <= nx1) & (E[:, 1] >= ny0) & (E[:, 1] <= ny1))[0]
        for blk in range(0, len(inn), 256):
            q = inn[blk:blk + 256]
            D = E[q][:, None, :] - A[None]                               # (ends, segments, 2)
            t = np.clip((D * AB[None]).sum(2) / L2[None], 0.0, 1.0)
            dist = dnp.hypot(*(D - t[..., None] * AB[None]).transpose(2, 0, 1))
            other = SR[None, :] != q[:, None]
            joined[q, e] = ((dist <= cell) & other).any(1)
    out = {}
    for n, k in enumerate(idx):
        own = (True, True)
        got = seen.get(roads[k][0])
        if k < len(rings) and got is not None:          # (a ground part's end inside its feature's line: it goes on)
            ring = rings[k][2]
            feats, i, _ = got
            ft = [r_[t] for part in feats.parts(i) for r_ in part if len(r_) >= 2 for t in (0, -1)]
            own = tuple(any(abs(float(q[0]) - float(p[0])) < 1e-9 and abs(float(q[1]) - float(p[1])) < 1e-9
                            for q in ft) for p in (ring[0], ring[-1]))
        out[k] = (own[0] and not joined[n, 0] and not loop[n], own[1] and not joined[n, 1] and not loop[n])
    return out


DECK = {"m": "road_asphalt_2lane", "tl": 11.0, "p": 20}      # bridge decks (roadmesh.deck)
DECK_STEP = 4.0         # m between deck profile points
DECK_CLEAR = 0.05       # m a deck stays above the ground under it (no z-fighting where it rests on it)
# Usable space below the lowest structural girder, not merely to the road surface.
# Six metres accommodates tall road vehicles such as semi-trucks; unlimited-height
# modded vehicles and raised equipment cannot have a finite universal guarantee.
MIN_BRIDGE_HEADROOM_M = 6.0
BRIDGE_HEADROOM_MARGIN_M = 0.15   # mesh simplification/float and vehicle clearance tolerance
DECK_ROAD_CLEAR = MIN_BRIDGE_HEADROOM_M + BRIDGE_HEADROOM_MARGIN_M + roadmesh.DECK_DEPTH + roadmesh.GIRDER_D
DECK_FULL_DEPTH = roadmesh.DECK_DEPTH + roadmesh.GIRDER_D    # m of slab and girders under a long span's road
DECK_MIN_DEPTH = 0.9    # m: the thinnest deck (a short slab bridge)
DECK_SPAN_RATIO = 22.0  # a deck is its main span / this deep (girder bridges run span/20-25), DECK_MIN..FULL_DEPTH


# Level spacing from real clearance and deck depth (the road revamp's R1, 2026-11-16, decision D10 "real-world
# spacing"; plan §2.6): a deck's road over the road under it by that road's clearance C (motorway / trunk 5.0 m, other
# roads 4.7, service / track 4.0, foot and cycle ways 2.7, a railway 6.5: electrified or unknown) + the deck's depth
# D (0.045 of its main span, 0.7-4.0 m: a precast girder's ratio; the mesh draws the same depth) + LEVEL_MARGIN_M, not
# 6.0 m of headroom + 0.15 m + a depth of 0.9-2.2 m (8.35 m a level with the full depth): a stack's levels ~1-2 m
# lower each, its ramps gentler. Each crossing takes the clearance of the road crossing there (crossing_clear: a deck
# over a footway asks a footway's, whatever else its chain crosses; LOWER_CLEAR_UNKNOWN_M when unknown). Off by default
# until reviewed in game; BNE_LEVEL_SPACING=on.
LEVEL_SPACING = os.environ.get("BNE_LEVEL_SPACING", "off") == "on"
# (clearance study 2026-11-17: the unsigned clearances the main road standards keep: US interstates 16 ft (4.9 m),
# UK 16 ft 6 in (5.03 m) on every unsigned road, Germany 4.50 m + 0.20 m, the Netherlands 4.50 m, France 4.75 m on main
# roads and 4.30 m on others; farm and service underpasses 4.0 m; foot and cycle ways 2.5 m; an electrified railway
# ~6.0 m from rail top to soffit. A lower real bridge carries a maxheight sign, which road_sign_at reads first)
LOWER_CLEAR_M = {"motorway": 4.9, "trunk": 4.9, "primary": 4.9, "motorway_link": 4.9, "trunk_link": 4.9,
                 "primary_link": 4.9, "service": 4.0, "track": 4.0, "footway": 2.5, "path": 2.5,
                 "cycleway": 2.5, "pedestrian": 2.5, "bridleway": 2.5, "steps": 2.5, "rail": 6.0}
LOWER_CLEAR_ROAD_M = 4.5        # m over any other road ...
LOWER_CLEAR_UNKNOWN_M = 4.9     # ... and where the road under is not known (the most demanding road's)
LEVEL_MARGIN_M = 0.1
LEVEL_DEPTH_RATIO = 0.045       # m of deck depth per m of main span (precast girders, AASHTO's 0.045 L) ...
LEVEL_DEPTH_RANGE = (0.7, 4.0)  # ... within these


def deck_crest_radii(specs):
    """Per spec (a deck part's road: kmh, cls, urban, link) the crest radius (m) its design speed asks (DECK_K_SPEED;
    earthfast deck_crest_radii: tapers' design speed, AASHTO's crest K x 100). Pure."""
    import fast
    fast.require(390, "deck_crest_radii")

    def num(v):             # (a speed limit; NaN none)
        return float(v) if isinstance(v, (int, float, np.integer, np.floating)) else np.nan

    def flag(v):
        return 1.0 if isinstance(v, (bool, np.bool_, int, np.integer)) and v else 0.0
    rows = np.array([[num(getattr(sp, "kmh", None)), float(_SPEED_RANK.get(str(getattr(sp, "cls", "")), 5)),
                      flag(getattr(sp, "urban", False)), flag(getattr(sp, "link", False))] for sp in specs],
                    np.float64).reshape(-1, 4)
    return [float(r) for r in fast._ef.deck_crest_radii(rows)]


def lower_clear(classes):
    """m of clearance the roads of classes need under a deck (LOWER_CLEAR_*): the most demanding's. Pure."""
    got = [LOWER_CLEAR_M.get(str(c), LOWER_CLEAR_ROAD_M) for c in classes if c is not None]
    return max(got) if got else LOWER_CLEAR_UNKNOWN_M


def deck_depth(span):
    """m of structure (slab + girders) under a deck's road for a main span of span m. A short overpass or channel
    span drew 2.2 m of slab and girders whatever its span, and had to climb that much more to clear what is under it
    (a crown on 24 m overpasses and 2.7 m humps on the Sunshine Skyway causeway's channel bridges, 2026-10-27).
    LEVEL_SPACING: LEVEL_DEPTH_RATIO of it within LEVEL_DEPTH_RANGE. Pure."""
    if LEVEL_SPACING:
        return float(np.clip(LEVEL_DEPTH_RATIO * float(span), *LEVEL_DEPTH_RANGE))
    return float(np.clip(float(span) / DECK_SPAN_RATIO, DECK_MIN_DEPTH, DECK_FULL_DEPTH))


def deck_split(depth):
    """(slab m, girders m) of a deck depth m: the full deck's 1.2 : 1.0 kept. Pure."""
    slab = roadmesh.DECK_DEPTH * float(depth) / DECK_FULL_DEPTH
    return slab, float(depth) - slab


def deck_road_clear(depth=None, classes=None):
    """m a deck's road stands over a road under it: the headroom, its margin and the deck's depth; LEVEL_SPACING: the
    clearance of the roads under it (classes: lower_clear), the depth and LEVEL_MARGIN_M. Pure."""
    d = DECK_FULL_DEPTH if depth is None else float(depth)
    if LEVEL_SPACING:
        return lower_clear(classes or ()) + d + LEVEL_MARGIN_M
    return MIN_BRIDGE_HEADROOM_M + BRIDGE_HEADROOM_MARGIN_M + d


# A road with a height limit under a road bridge (a maxheight sign: the roads layer's "max_height_m" rule) needs the
# limit itself under the deck's girders, SIGN_MARGIN_M over it, not MIN_BRIDGE_HEADROOM_M's guess: a 4.2 m sign under a
# town overpass no longer digs the street or lifts the deck for 6 m, and a 7 m one gets its 7 m (the rail decks' rule,
# grading.RAIL_SIGNED_ON, for road decks; after yahms's PR #922). Limits outside [SIGN_MIN_M, SIGN_MAX_M] are taken
# for mapping errors and left out. BNE_ROAD_SIGNED_UNDER=off: the limit is not read under road decks.
ROAD_SIGNED_ON = os.environ.get("BNE_ROAD_SIGNED_UNDER", "on") != "off"
SIGN_MARGIN_M = 0.25
SIGN_MIN_M = 2.0
SIGN_MAX_M = 8.0
LIMIT_NEAR_M = 4.0      # m: a limit's range holds where a road crosses under a deck when it passes this near


def limit_at(limits, pt, near=LIMIT_NEAR_M):
    """m: the lowest height limit [(xy (k, 2) ENU, m)] holding at pt (a limit's polyline passing within near m), or
    None. Pure."""
    best = None
    x, y = float(pt[0]), float(pt[1])
    for xy, h in limits:
        if len(xy) >= 2 and (best is None or h < best) and _seg_dist_min(xy[:, :2], (x, y)) <= near:
            best = h
    return best


def road_sign_at(limits, pt):
    """m: the height limit a road deck honours at pt (limit_at within [SIGN_MIN_M, SIGN_MAX_M]), or None. Pure."""
    if not ROAD_SIGNED_ON or not limits:
        return None
    h = limit_at(limits, pt)
    return h if h is not None and SIGN_MIN_M <= h <= SIGN_MAX_M else None


class RoadClear(float):
    """A road crossing's own clearance (deck_profile's 4th crossing element) that is still a road's: the junction at
    grade by an abutment and the DECK_CLEAR_REACH_M corridor hold for it as for a plain (part, arc, z) road. Other
    own clearances (railways, water) have neither."""
    __slots__ = ()


def _road_crossing(cr):
    """Is deck crossing cr a road's (no own clearance, or a RoadClear)?"""
    return len(cr) == 3 or cr[3] is None or isinstance(cr[3], RoadClear)


def signed_road_clear(sign, depth=None):
    """RoadClear: m a deck's road stands over a road under it with a height limit of sign m: the limit, SIGN_MARGIN_M
    and the deck's depth (deck_road_clear with the sign for MIN_BRIDGE_HEADROOM_M + its margin). Pure."""
    return RoadClear(float(sign) + SIGN_MARGIN_M + (DECK_FULL_DEPTH if depth is None else float(depth)))


def geom_span(lines):
    """m: a bridge chain's main span from its geometry alone: its longest part, or (one longer than 1.5 PIER_SPAN_M)
    that part's pier spacing (pier_sites' PIER_SPAN_M grid). Pure."""
    L = max((float(dnp.hypot(*np.diff(np.asarray(ln, np.float64)[:, :2], axis=0).T).sum())
             for ln in lines if len(ln) >= 2), default=0.0)
    if L <= 1.5 * PIER_SPAN_M:
        return L
    return L / max(1, int(round(L / PIER_SPAN_M)))
DECK_CLEAR_REACH_M = 20.0   # full headroom either side of a road crossing (matches approach fills' flat reach)
DECK_GRADE = 0.05       # that requirement falls 5 % along the deck from the crossing
DECK_MAX_GRADE = 0.06   # a deck climbs no steeper than this from an abutment
DECK_STEEP_GRADE = 0.15  # ... nor, whatever ground the caps were raised to, than this over lower ground (no walls)
CORNER_CONCRETE_M = 4.0  # m: a concrete street this close to a curb return fills its corner in concrete too
AT_GRADE_M = 3.0        # m: a road crossing a deck within AT_GRADE_REACH_M of an abutment that cannot get this
AT_GRADE_REACH_M = 12.0     # high over it is a junction at grade (the intersection a ramp starts from)
CHAIN_CELLS = 12        # map cells read at most to close one bridge chain
LEGACY_PIECE_M = 2.0    # (T1 r5) m past the nearest a feature's tunnel parts still count as the tunnel asked about (TunnelProfiles.feature_legacy: its copies)
PROFILE_RETRY_S = 10.0  # s after a chain published while its joint profile read short it is solved again (P3c, _retry_due)
# BNE_DECK_STRUCT=shadow (RS S2a fix): the cells the closure reads only for its halo (structures.halo: within reach of
# the chain, holding none of its parts) have this budget of their own, apart from CHAIN_CELLS (the cells that hold the
# chain's parts): a chain of 7 cells beside a cell row touched 7 empty ones and went to window solves (Codex review).
# Discovery stays bounded: the halo's reach (under 73 m) is far below a map cell's side at any latitude the cells
# cover (zoom 14, past 85 degrees: over 200 m), so a halo cell is one of the 8 round a chain cell: at most 8 x 12.
CHAIN_HALO_CELLS = 8 * CHAIN_CELLS
CLOSURE_PASSES = 64     # passes of BridgeProfiles._closure's fixpoint at most (each reads what the last one reached)
# A chain longer than CHAIN_CELLS cells (a long viaduct, a causeway) is solved in windows that do not depend on who
# asks (BridgeProfiles.CANON_LOAD): the map cells are grouped in CHAIN_BLOCK x CHAIN_BLOCK blocks on the cells' own
# grid; a piece is solved with the chain's parts in its block's cells and CHAIN_MARGIN cells round them, and only the
# pieces whose middle lies in the block are kept from that solve. Read from whichever cell, a piece gets the solve of
# its own block (the cut capped by CHAIN_CELLS read the cells nearest the asking part: two askers, two decks)
CHAIN_BLOCK = 2
CHAIN_MARGIN = 1


def _rail_drawn(feats, i):
    """Is feature i a railway line drawn on the map (railways.drawn: worn ones too)?"""
    import railways
    return railways.drawn(feats, i) is not None


def _clearance_deficits(lines, zs, crossings, depth=None):
    """(part, usable m) below the road target in a modelled crossing corridor.

    Road heights are the graded lower road's height at the crossing. Keep true
    abutment junctions at grade; data/grade constraints cannot promise global clearance.
    """
    out = []
    for pi, sc, zc in crossings:
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(lines[pi][:, :2], axis=0).T))]
        if min(sc, s[-1] - sc) <= AT_GRADE_REACH_M:
            continue
        lo, hi = max(0.0, sc - DECK_CLEAR_REACH_M), min(s[-1], sc + DECK_CLEAR_REACH_M)
        at = np.r_[lo, s[(s > lo) & (s < hi)], hi]
        headroom = float(np.min(dnp.interp(at, s, zs[pi]))) - zc - (DECK_FULL_DEPTH if depth is None else depth)
        if not np.isfinite(headroom) or headroom < MIN_BRIDGE_HEADROOM_M - 1e-6:
            out.append((pi, headroom))
    return out


def _lines64(lines):
    """lines as float64 arrays (the crossing kernel's argument: it reads their first two columns)."""
    f64 = np.float64
    return [ln if type(ln) is np.ndarray and ln.dtype == f64 else np.asarray(ln, f64) for ln in lines]


def _crossings(lines, ground_lines):
    """(part index, arc m, point xy) where a ground road (polylines in metres) crosses under a deck
    part (earthfast.segment_crossings_lists). Pure."""
    import fast
    lines, ground_lines = list(lines), list(ground_lines)
    if not lines or not ground_lines:
        return []
    fast.require(240, "segment_crossings_lists")
    got = fast._ef.segment_crossings_lists(_lines64(lines), _lines64(ground_lines))
    return [(pi, arc, np.array([x, y])) for pi, _g, arc, x, y in got]


def crossing_clear(depth, cls):
    """LEVEL_SPACING: RoadClear, m a deck's road stands over one road crossing under it of class cls (None: unknown):
    deck_road_clear of that road's class alone. Each crossing asks its own (one chain, many targets): the deck solve
    (BridgeProfiles._solve, and over a stack's lower part), the approach fills (grading.bridge_lifts) and the dip of the
    road under it (grading's underpasses) all take it from the crossing road's class, so a deck over a footway no
    longer climbs for a motorway under another of its parts. Pure."""
    return RoadClear(deck_road_clear(depth, None if cls is None else [str(cls)]))


def fast_crossing_ground(lines, ground_lines):
    """[ground line index] of each crossing of ground_lines under lines (as _crossings, in its order). Pure."""
    import fast
    lines, ground_lines = list(lines), list(ground_lines)
    if not lines or not ground_lines:
        return []
    fast.require(240, "segment_crossings_lists")
    return [int(g) for _pi, g, _arc, _x, _y in fast._ef.segment_crossings_lists(_lines64(lines), _lines64(ground_lines))]


def _crossings_by(lines, ground_lines):
    """_crossings for each of ground_lines apart, in one kernel call: [[(part index, arc m, point xy)] per ground line],
    each list as _crossings(lines, [that line]) gives it. Pure."""
    import fast
    lines, ground_lines = list(lines), list(ground_lines)
    out = [[] for _ in ground_lines]
    if not lines or not out:
        return out
    fast.require(240, "segment_crossings_lists")
    for pi, g, arc, x, y in fast._ef.segment_crossings_lists(_lines64(lines), _lines64(ground_lines)):
        out[g].append((pi, arc, np.array([x, y])))
    return out


def _deck_crossings(lines):
    """(i, j, arc on i, arc on j) where deck parts i < j cross (not at their end points). Pure."""
    import fast
    if not lines:
        return []
    fast.require(0, "deck_crossings")
    pts = [np.asarray(ln, np.float64)[:, :2] for ln in lines]
    starts = np.r_[0, np.cumsum([len(p) for p in pts])].astype(np.int64)
    return fast._ef.deck_crossings(np.ascontiguousarray(np.vstack(pts)), starts)


PIER_SPAN_M = 32.0      # m between a bridge's piers (a span), longer under a high deck: + PIER_SPAN_PER_M per m of height
PIER_SPAN_PER_M = 0.6
PIER_SPAN_MAX = 60.0
PIER_MIN_CLEAR = 1.5    # m from the ground up to a pier's top (under the girders): lower, the deck rests on the ground
PIER_ROAD_M = 7.0       # m a pier keeps from the centre line of a road under the deck (its half width + room)
PIER_CHANNEL_CLEAR = 15.0   # no pier in water whose run wants this much clearance (water_clear): a ship channel
PIER_IN_WATER_M = 8.0   # m a pier in water reaches under its surface


def pier_sites(xy, z, width, ground_fn, road_lines=(), wet_fn=None, depth=None):
    """The piers under a bridge deck (xy (k, 2), deck top z (k,), width m): [(x, y, ux, uy, z_top, z_bottom, width)],
    (ux, uy) along the deck, z_top under its girders (roadmesh.DECK_DEPTH + GIRDER_D), z_bottom in the ground (or
    PIER_IN_WATER_M under water); evenly spaced inside the part (its ends are abutments or joints) at PIER_SPAN_M,
    longer under a higher deck; none where the deck is within PIER_MIN_CLEAR of the ground, moved along up to 40 % of
    a span off a road under it (PIER_ROAD_M) or left out; none in a ship channel. The official maps' bridges stand
    on piers (Italy's tapered walls, East Coast's) where ours floated (the user, 2026-10-17: "Bridges need a lot of
    work in general"). Pure given ground_fn(xy) -> heights, wet_fn(xy) -> bool."""
    import fast
    import roadmesh
    xy = np.asarray(xy, np.float64)
    if len(xy) < 2 or not np.isfinite(z).all():
        return []
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    L = float(s[-1])
    g_all = np.asarray(ground_fn(xy), np.float64)
    h = float(np.median(z - g_all))
    span = float(np.clip(PIER_SPAN_M + PIER_SPAN_PER_M * max(h, 0.0), PIER_SPAN_M, PIER_SPAN_MAX))
    n = int(round(L / span))
    if n < 2:
        return []
    under = DECK_FULL_DEPTH if depth is None else float(depth)
    segs = [np.asarray(ln, np.float64) for ln in road_lines if len(ln) >= 2]
    A = np.concatenate([ln[:-1] for ln in segs]) if segs else np.zeros((0, 2))
    B = np.concatenate([ln[1:] for ln in segs]) if segs else np.zeros((0, 2))
    wet_runs = None
    if wet_fn is not None:
        w = np.asarray(wet_fn(xy), bool)
        wet_runs = (w, s)
    out = []
    pw = float(np.clip(0.7 * width, 2.5, 14.0))
    for i in range(1, n):
        placed = None
        for off in (0.0, 0.25, -0.25, 0.4, -0.4):
            sc = L * i / n + off * span
            if sc < 0.5 * span or sc > L - 0.5 * span:
                continue
            p = np.array([dnp.interp(sc, s, xy[:, 0]), dnp.interp(sc, s, xy[:, 1])])
            j = min(int(np.searchsorted(s, sc)), len(s) - 1)
            t = xy[j] - xy[max(j - 1, 0)]
            t = t / max(float(dnp.hypot(*t)), 1e-9)
            nrm = np.array([-t[1], t[0]])
            foot = np.array([p + nrm * pw / 2, p - nrm * pw / 2, p])
            if len(A):
                fast.require(0, "points_near_segments")
                hit = fast._ef.points_near_segments(foot, A, B, np.full(len(A), PIER_ROAD_M))
                if np.asarray(hit).any():
                    continue
            zt = float(dnp.interp(sc, s, z)) - under
            g = float(ground_fn(p[None])[0])
            if zt - g < PIER_MIN_CLEAR:
                continue
            zb = g - roadmesh.FOOTING_M
            if wet_runs is not None:
                w, ss = wet_runs
                k = int(np.argmin(np.abs(ss - sc)))
                if w[k]:
                    a = k
                    while a > 0 and w[a - 1]:
                        a -= 1
                    b = k
                    while b + 1 < len(w) and w[b + 1]:
                        b += 1
                    if water_clear(ss[b] - ss[a]) >= PIER_CHANNEL_CLEAR and a < k < b:
                        continue
                    zb = g - PIER_IN_WATER_M
            placed = (float(p[0]), float(p[1]), float(t[0]), float(t[1]), zt, zb, float(width))
            break
        if placed is not None:
            out.append(placed)
    return out


OBS_BLEND_DG = 0.04     # a measured deck eased onto its joints' heights changes its grade by at most this (BridgeProfiles)
OBS_BLEND_MIN_M = 10.0  # m, the shortest easing
OBS_NO_DECK_M = 2.0     # m: a measured deck at most this far over the ground under it ...
OBS_STALE_M = 3.5       # ... where the solve stands this much higher is a measurement from before the bridge (kept out)
OBS_MAX_GRADE = 0.14    # a measured deck steeper than this after the easing (2 m steps) keeps the inference
OBS_END_MAX_M = float(os.environ.get("BNE_OBS_END_MAX", "inf"))  # m a measured deck's end may lie off the graded road at
                        # its abutment, else the inference (inf: always eased onto it; 4 m made Springfield worse)


DECK_Z_HOOK = None      # grading sets it (BNE_INTERCHANGE + carriageways): hook(frame, lines) -> [z (k,) or None] per
                        # deck line, in the frame's up metres


OBS_UNDER_ON = os.environ.get("BNE_OBS_UNDER", "on") != "off"
OBS_UNDER_SHARE = 0.7       # a sample this share of the two half widths from a higher deck's line is under it


def _covered_by_higher(xy, half, level, key, pool):
    """(k,) bool: the samples of deck line xy (half width half, level) under another part of pool (BridgeProfiles' {key:
    (spec, line, lon, level, ...)}) of a higher level: within OBS_UNDER_SHARE of the two half widths of its line."""
    xy = np.asarray(xy, np.float64)[:, :2]
    out = np.zeros(len(xy), bool)
    if not len(xy):
        return out
    lo, hi = xy.min(0), xy.max(0)
    for k2, v in pool.items():
        if k2 == key or len(v) < 4 or v[3] is None or not float(v[3]) > float(level):
            continue
        ln = np.asarray(v[1], np.float64)[:, :2]
        if len(ln) < 2:
            continue
        reach = (half + float(v[0].width) / 2) * OBS_UNDER_SHARE
        if (ln[:, 0].max() < lo[0] - reach or ln[:, 0].min() > hi[0] + reach or ln[:, 1].max() < lo[1] - reach
                or ln[:, 1].min() > hi[1] + reach):
            continue
        a, d = ln[:-1], np.diff(ln, axis=0)
        l2 = np.maximum((d * d).sum(1), 1e-12)
        q = xy[:, None, :] - a[None, :, :]
        t = np.clip((q * d[None]).sum(2) / l2[None], 0.0, 1.0)
        dist = dnp.hypot(*(q - t[..., None] * d[None]).transpose(2, 0, 1)).min(1)
        out |= dist <= reach
    return out


class _Capped(Exception):
    """BridgeProfiles._resolve: the chain needs more than CHAIN_CELLS cells (CANON_LOAD: solved in windows).
    certified (BNE_DECK_STRUCT=shadow's _closure): the budget of the chain's own settled parts was exceeded (the
    chain's answer whoever asks); else a traversal limit (the read ceiling, the passes), this closure's alone."""
    certified = False


class BridgeProfiles:
    """Deck heights per bridge part for one anchor frame, each chain resolved once from all of it, so
    every tile gets the same deck (2026-10-11: computed per tile from the tile's cells, a chain's
    two halves disagreed at a tile seam). cell_fn(key) -> the roads Features of a map cell; elev:
    the physics elevation. Worker threads."""

    wet = None      # wet(lat, lon) -> water depth (m) or None: decks clear the water (water_clear)
    infra_fn = None     # infra_fn(cell key) -> the infrastructure Features (bridge:structure tags: bridgetypes)
    water_fn = None     # water_fn(cell key) -> the water Features (BNE_DECK_SKEW: the waterways a deck end crosses)

    def __init__(self, frame, cell_fn, elev):
        self.frame, self.cell_fn, self.elev = frame, cell_fn, elev
        self.done = {}                          # (fid, j) -> (spec, xy (k, 2), z (k,), lon)
        self.piers = {}                         # (fid, j) -> pier_sites of its deck
        self.trusses = {}                       # a chain's first part key -> its truss beams (bridgetypes)
        self.depth = {}                         # (fid, j) -> m of slab and girders under its road (deck_depth)
        self.lock = threading.Lock()

    def _water(self, lines, nav=0.0, depth=None, channel=0.0):
        """Clearance requirements over water (deck_profile_once crossings with their own clearance): every
        WATER_STEP_M along each wet run of each line, water_clear of the run's length over the ground there; over a
        run of NAV_RUN_M or more at least nav (m: the bridge's navigation clearance, bridgetypes.nav_clearance) plus
        the slab and girders under the road."""
        out = []
        if self.wet is None:
            return out
        under = DECK_FULL_DEPTH if depth is None else float(depth)
        for k, ln in enumerate(lines):
            xy = np.asarray(ln, np.float64)[:, :2]
            if len(xy) < 2:
                continue
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            w = np.asarray(self.wet(la, lo), np.float64) > 0.5
            if not w.any():
                continue
            g = self._ground(xy)
            sea = self.frame.geodetic_to_enu(la, lo, np.zeros(len(la)))[2]
            i = 0
            while i < len(w):
                if not w[i]:
                    i += 1
                    continue
                j = i
                while j + 1 < len(w) and w[j + 1]:
                    j += 1
                c = water_clear(s[j] - s[i] + (s[1] - s[0]))
                base = g
                if nav > 0:
                    # the inventory's clearance decides over the share-of-span rule, from the water's surface (sea
                    # level) not the carved bed: a causeway's 100 m channel bridge with 3.8 m of clearance was asked
                    # for 15 m over a 3 m deep bed and humped to its grade cap (the Sunshine Skyway causeway, 2026-10-27)
                    c = nav + under if s[j] - s[i] >= NAV_RUN_M else min(c, nav + under)
                    base = np.maximum(g, sea)
                run = s[j] - s[i]
                # the nav clearance holds over the channel only: the main span (channel m: NBI item 48) over the
                # run's deepest water, else the middle half of the run; outside it the clearance asked eases off at the
                # design grade to the run's own (water_clear: a causeway's low). Held flat across the whole run the
                # Sunshine Skyway stood 58 m up for 3.5 km of its causeway, and where the grade cap only just reached
                # the run's start the solver humped the Vincent Thomas Bridge 5 m over its span (2026-10-28)
                c_low = min(c, water_clear(run + (s[1] - s[0])))
                if nav > 0 and channel > 0 and 3 * channel < run:      # (a river crossing: its whole run)
                    seg = np.arange(i, j + 1)
                    mid = float(s[seg[int(np.argmin(g[seg]))]])
                    mid = float(np.clip(mid, s[i] + channel / 2, s[j] - channel / 2))
                    c0, c1 = mid - channel / 2, mid + channel / 2
                else:
                    c0, c1 = s[i] + run / 4, s[j] - run / 4
                for sc in np.arange(s[i], s[j] + 1e-6, WATER_STEP_M):
                    out_by = max(0.0, c0 - sc, sc - c1)
                    cc = max(c_low, c - DECK_DESIGN_GRADE * out_by) if nav > 0 else c
                    out.append((k, float(sc), float(dnp.interp(sc, s, base)), cc))
                i = j + 1
        return out

    def _landing_ground(self, lines, gl):
        """self._ground with each loose end of the chain (lines) that stands over water and has no ground road (gl)
        going on from it held at LANDING_FREEBOARD_M over the sea, never under its ground: a ferry's linkspan or a
        pier, mapped as a bridge out to where the ferry route starts. Held at its abutment's ground, the sea bed, the
        Lodingen quay's two linkspans fell 7 m in their 20 m (60 %) into the fjord (GitHub #1067, 68.420 N 15.994 E).
        self._ground itself when there is no such end."""
        if self.wet is None or not LANDING_ON or not lines:
            return self._ground
        ends = [np.asarray(ln, np.float64)[i, :2] for ln in lines if len(ln) >= 2 for i in (0, -1)]
        q = np.round(np.asarray(ends) / 0.5).astype(np.int64)
        _, inv, cnt = np.unique(q, axis=0, return_inverse=True, return_counts=True)
        loose = [p for p, c in zip(ends, cnt[inv.ravel()]) if c == 1]
        if not loose:
            return self._ground
        road_pts = [np.asarray(g, np.float64)[:, :2] for g in gl if len(g)]
        road_pts = np.concatenate(road_pts) if road_pts else np.zeros((0, 2))
        keep = []
        for p in loose:
            if len(road_pts) and float(dnp.hypot(*(road_pts - p).T).min()) <= LANDING_ROAD_M:
                continue                    # (a road goes on from it: an abutment)
            la, lo, _ = self.frame.enu_to_geodetic(np.array([p[0]]), np.array([p[1]]), 0.0)
            depth = self.wet(la, lo)
            if depth is None or not float(np.asarray(depth, np.float64).ravel()[0]) > 0.5:
                continue
            sea = float(self.frame.geodetic_to_enu(la, lo, np.zeros(1))[2][0])
            g = float(np.asarray(self._ground(np.asarray([p], np.float64)), np.float64)[0])
            if sea + LANDING_FREEBOARD_M > g + 0.05:
                keep.append((float(p[0]), float(p[1]), sea + LANDING_FREEBOARD_M))
        if not keep:
            return self._ground
        ks = np.asarray(keep, np.float64)

        def ground(xy):
            z = np.asarray(self._ground(xy), np.float64)
            xy = np.asarray(xy, np.float64).reshape(-1, 2)
            for px, py, zt in ks:
                z = np.where((np.abs(xy[:, 0] - px) < 1e-6) & (np.abs(xy[:, 1] - py) < 1e-6), np.maximum(z, zt), z)
            return z
        return ground

    def _ground(self, xy):
        la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        return self.frame.geodetic_to_enu(la, lo, np.asarray(self.elev(la, lo), np.float64))[2]

    specs_of = staticmethod(lambda feats: bridge_specs(feats))
    parts_of = staticmethod(lambda feats, i: bridge_parts(feats, i))
    keys_of = staticmethod(lambda feats, i: part_keys(feats, i, "bridge"))
    levels_of = staticmethod(lambda feats, i: bridge_levels(feats, i))

    def _load(self, key, pool, ground):
        """Cell key's bridge parts into pool and its ground roads into ground (as the chain solves gather them)."""
        parts, roads_ = self._cell_entries(key)
        for k, v in parts:
            # a part in several cells can come clipped differently: the longest (the same part whichever
            # cell a process loads first: the terrain and the road tiles took different ones, 2026-10-17)
            old = pool.get(k)
            if old is None or v[4] > old[4]:
                pool[k] = v
        for k, lines in roads_:
            if k not in ground:
                ground[k] = lines
        if ROAD_SIGNED_ON and self.READS_LIMITS:
            # (with the cell's ground roads, so a chain reads the limits of exactly the cells it loaded, whichever
            # other cells this process's threads had loaded before: _limits_near)
            ground[("lim", str(key))] = self._cell_limits(key)

    def _cell_limits(self, key):
        """[(xy (k, 2) ENU, m)]: the height limits (height_limit_lines) of cell key's roads, made once per cell. Kept
        only when read complete, as _cell_entries: a read that fell back (a revisit fault) answers this call alone, so
        the next one reads the cell again and faults again instead of taking the short limits as final (Codex review
        of PR #1267)."""
        import revisit
        memo = self.__dict__.setdefault("_limits_memo", {})
        with self.lock:
            got = memo.get(str(key))
        if got is not None:
            return got
        with revisit.scope() as read:
            out = self._read_limits(key)
        if not read.complete:
            return out
        with self.lock:
            return memo.setdefault(str(key), out)

    def _read_limits(self, key):
        feats = self.cell_fn(key)
        out = []
        if feats is None or not len(feats) or getattr(feats, "rules", None) is None:
            return out
        for ring, h in height_limit_lines(feats, on_bridges=False):
            e, n = mapgeom.enu_xy(feats, self.frame, ring)
            out.append((np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1), h))
        return out

    @staticmethod
    def _limits_near(lines, ground):
        """The height limits of the cells loaded into ground (_load) whose box comes within LIMIT_NEAR_M of lines'."""
        lims = [x for k in sorted(k for k in ground if k[0] == "lim") for x in ground[k]]
        if not lims or not lines:
            return []
        allp = np.concatenate([np.asarray(ln, np.float64)[:, :2] for ln in lines])
        lo, hi = allp.min(0) - LIMIT_NEAR_M, allp.max(0) + LIMIT_NEAR_M
        return [(xy, h) for xy, h in lims if (xy.max(0) >= lo).all() and (xy.min(0) <= hi).all()]

    def _cell_entries(self, key):
        """([((fid, j), (spec, deck line, lon, level, ring points))], [((fid, "g"), [ground lines])]) of cell key, made
        once (every chain solved gathered its cells again: each a loop over all their roads, 2026-10-25). Not to be
        changed by the caller. Kept only when made complete: the read and the entries made from it run in a revisit
        scope of their own, and any fault there (this thread's, the pool workers' it took, the process's, a spec rule's
        fallback) answers this call alone, so the next chain solve reads the cell again and faults again, rather than
        taking a short copy without the fault and calling its network final (subsea._final, review 2026-11-13)."""
        import revisit
        cache = self.__dict__.setdefault("cell_entries", {})
        with self.lock:
            got = cache.get(str(key))
        if got is not None:
            return got
        import lanesections
        parts, roads_ = [], []
        # (the read AND everything made from it in a revisit scope of its own: the pool workers' faults it took,
        # a spec rule's lookup that fell back (germanroads.adjust_specs in specs_of / road_specs) count too)
        with revisit.scope() as read:
            feats = self.cell_fn(key)
            if feats is not None and len(feats):
                bs = self.specs_of(feats)
                rs = road_specs(feats)
                names = feats.attrs.get("name")
                placed = feats.attrs.get(lanesections.PROFILE)      # (the lane sections: lanesections.unplaced)
                hrule = feats.rules.get("max_height_m") if MAPPED_RANGES() else None
                for i in range(len(feats)):
                    fid = str(feats.ids[i])
                    if bs[i] is not None and hrule is not None:
                        # (t1k: the way's mapped height limit, the clear height its tube gives at least: tube_clearance)
                        hs = [float(h) for h, _a, _b in hrule.for_feature(i) if np.isfinite(h) and h > 0]
                        if hs:
                            with self.lock:
                                self.__dict__.setdefault("_maxh", {})[fid] = min(hs)
                    if bs[i] is not None:
                        lvls = self.levels_of(feats, i)
                        # (BNE_DECK_STRUCT=shadow, RS S2a: each part's grouping level and its source as a 7th field,
                        # structures.part_levels: the OSM layer where no Overture level rule covers it)
                        glv = None
                        if self.STRUCTURES and structures.SHADOW:
                            spans = _bridge_level_spans(feats, i)
                            glv = structures.part_levels(feats, i, spans, len(lvls) // max(1, len(spans)))
                        best = {}
                        kd = _keyed(self.keys_of, self.parts_of, feats, i)
                        xys = mapgeom.enu_rings(feats, self.frame, [ring for _pk, ring in kd])    # (one call)
                        for j, (pk, ring) in enumerate(kd):
                            if (fid, pk) in best and len(ring) <= best[(fid, pk)][4]:
                                continue
                            best[(fid, pk)] = (bs[i], densify(_dedupe(xys[j]), DECK_STEP),
                                              float(np.mean(ring[:, 0])), lvls[j] if j < len(lvls) else 1.0, len(ring),
                                              str(names[i]) if names is not None else "")     # (roadz: name matching)
                            if glv is not None:
                                best[(fid, pk)] += (glv[j] if j < len(glv) else (best[(fid, pk)][3], 2),)
                        parts.extend(best.items())
                    if rs[i] is not None:
                        lines = []
                        # (a lane section's on the map's line, as the decks are: off its placement, its end missed the
                        # joint it goes on from, lanesections.unplaced)
                        rings = ground_parts(feats, i)
                        if placed is not None and placed[i]:    # (once per layer: every chain store reads the cell)
                            memo = feats.__dict__.setdefault("_unplaced_ground", {})
                            got = memo.get(i)
                            if got is None:
                                got = memo[i] = lanesections.unplaced(feats, i, rings)
                            rings = got
                        lines += mapgeom.enu_rings(feats, self.frame, rings)
                        roads_.append(((fid, "g"), lines))
                        self.__dict__.setdefault("_gcls", {})[(fid, "g")] = rs[i].cls     # (LEVEL_SPACING)
                        self.__dict__.setdefault("_ghw", {})[(fid, "g")] = rs[i].width / 2  # (roadshape's skew)
                    elif _rail_drawn(feats, i):
                        # a railway on the ground: the decks over it keep their headroom too (GitHub #324: a road bridge
                        # lay on the tracks; only roads under a deck were counted)
                        import railways
                        lines = []
                        for kind, rings in railways._pieces(feats, i):
                            if kind == "ground":
                                lines += mapgeom.enu_rings(feats, self.frame, rings)
                        if lines:
                            roads_.append(((fid, "r"), lines))
            got = (parts, roads_)
        if not read.complete:
            return got
        with self.lock:
            if len(cache) > 64:
                cache.clear()
            cache.setdefault(str(key), got)
            return cache[str(key)]

    END_JOINS = True        # (TunnelProfiles: none)
    STRUCTURES = True       # the chain's structure groups (structures.py; TunnelProfiles: none)
    READS_LIMITS = True     # the height limits of the roads under (road_sign_at; TunnelProfiles: none)

    def _end_joins_of(self, lines, halves, ground):
        """_end_joins of deck lines with the ground roads of ground ({(fid, "g"): lines}); [] for tunnels."""
        if not self.END_JOINS:
            return []
        return _end_joins(lines, halves, [g for k, v in ground.items() if k[1] == "g" for g in v])

    def _end_ons_of(self, lines, halves, levels, ground):
        """_end_ons of deck lines with the ground roads of ground; [] for tunnels."""
        if not self.END_JOINS:
            return []
        return _end_ons(lines, halves, levels, [g for k, v in ground.items() if k[1] == "g" for g in v])

    def _end_join_pairs(self, lines, halves, ground, levels=None):
        """(i, j): line i's free end joins line j's end (_end_joins) or stands on line j (_end_ons)."""
        joins = self._end_joins_of(lines, halves, ground)
        out = set()
        if levels is not None:
            for k, _at, j, _arc in self._end_ons_of(lines, halves, levels, ground):
                out.add((min(k, j), max(k, j)))
        if not joins:
            return sorted(out)
        moved = {(k, at): p for k, at, p in joins}
        for k, at, p in joins:
            for j, ln in enumerate(lines):
                if j != k and any(dnp.hypot(*(np.asarray(moved.get((j, a2), np.asarray(ln)[a2, :2]), np.float64) -
                                             np.asarray(p))) < 1e-6 for a2 in (0, -1)):
                    out.add((min(k, j), max(k, j)))
        return sorted(out)

    # A chain's pool and ground made from its cells in their own order (CANON_LOAD): the same whichever of its parts is
    # asked for first. _load keeps the first of two equally long copies of a part clipped by two cells and the first
    # copy of a ground road, so loaded in the order the asking part's ends reached them, the far bridge tiles of one
    # chain differed with which tile asked first: 5 of Fells Point's 108 far-bridge geotiles between two runs of the
    # same code and inputs, decks up to 3.9 m apart (tools/portcheck, 2026-11-16). TunnelProfiles keeps its own
    # canonical ground (its _resolve) and, for now, its order of parts: its solves are the plans' (PLANS_FORMAT)
    CANON_LOAD = True

    def _canon_load(self, pool, ground, loaded, keep=True):
        """pool and ground again from the cells in loaded, in their keys' order (CANON_LOAD). keep: a part or ground
        road the pool had that no loaded cell gives now (a cell read short this time: _cell_entries keeps only complete
        reads, so the next read can differ) is kept as it was, never lost from a chain being followed (a KeyError
        for the chain's own start part otherwise). The window solves (keep False) take their cells' alone."""
        old_pool, old_ground = (dict(pool), dict(ground)) if keep else ({}, {})
        pool.clear()
        ground.clear()
        for c in sorted(loaded):
            z, x, y = (int(v) for v in c.split("/"))
            self._load(mapcells.CellKey(z, x, y), pool, ground)
        for k in sorted(set(old_pool) - set(pool), key=str):
            pool[k] = old_pool[k]
        for k in sorted(set(old_ground) - set(ground), key=str):
            ground[k] = old_ground[k]

    def _resolve(self, start, pool, ground, loaded, grow=True):
        """The chain of part `start` (keys), loading the cell at each loose end until closed (grow False: of the
        cells loaded alone). CANON_LOAD: _Capped when it needs more than CHAIN_CELLS cells (_chain_solve's windows).
        BNE_DECK_STRUCT=shadow: _closure (a fixpoint: every decision made from the complete local set)."""
        if grow and self.CANON_LOAD and self.STRUCTURES and structures.SHADOW:
            return self._closure(start, pool, ground, loaded)
        while True:
            if self.CANON_LOAD:
                self._canon_load(pool, ground, loaded)
            nk, by_node, crossing = self._chain_edges(pool, ground)
            comp, stack = {start}, [start]
            while stack:                        # joined at nodes, or crossing (solved together)
                k = stack.pop()
                xy = pool[k][1]
                nxt = [k2 for p in (xy[0], xy[-1]) for k2 in by_node.get(nk(p), ())]
                for k2 in nxt + sorted(crossing.get(k, ())):
                    if k2 not in comp:
                        comp.add(k2)
                        stack.append(k2)
            deg = {}
            for k in comp:
                xy = pool[k][1]
                for p in (xy[0], xy[-1]):
                    deg[nk(p)] = deg.get(nk(p), 0) + 1
            # the loose ends first, in key order: a cell loaded can put a longer copy of a part in the pool (_load), whose
            # ends deg never saw (KeyError: a Chicago road tile on a Windows test PC, 2026-10-24), and the set's order
            # changes with each process's string hashing (which cells CHAIN_CELLS let in)
            ends = [p for k in sorted(comp) for p in (pool[k][1][0], pool[k][1][-1]) if deg[nk(p)] == 1]
            if not grow:
                return sorted(comp)
            grew = False
            for p in ends:
                la, lo, _ = self.frame.enu_to_geodetic(np.array([p[0]]), np.array([p[1]]), 0.0)
                key = mapcells.cell_of(float(la[0]), float(lo[0]))
                if str(key) not in loaded and len(loaded) >= CHAIN_CELLS and self.CANON_LOAD:
                    raise _Capped()
                if str(key) not in loaded and len(loaded) < CHAIN_CELLS:
                    loaded.add(str(key))
                    self._load(key, pool, ground)
                    grew = True
            if self.CANON_LOAD:
                # (and every cell the chain's parts lie in: the cells read are then the chain's own, the same from
                # whichever of its parts the solve started; their keys' order)
                xy = np.concatenate([np.asarray(pool[k][1], np.float64)[:, :2] for k in sorted(comp)])
                la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
                cells = {str(c): c for c in mapcells.cells_of(np.asarray(la), np.asarray(lo))}
                for c in sorted(cells):
                    if c not in loaded:
                        if len(loaded) >= CHAIN_CELLS:
                            raise _Capped()
                        loaded.add(c)
                        self._load(cells[c], pool, ground)
                        grew = True
            if not grew:
                return sorted(comp)

    def _chain_edges(self, pool, ground):
        """(nk, by_node, crossing) of the pool's parts: their end nodes (_EndJoin) and the parts at each, and per part
        the parts solved with it (crossing, beside, end joins; on the switch path every pair that could be one
        structure). Every test is local: a pair's answer depends only on what lies within reach of either part (the
        switch path's halo), which _closure's fixpoint relies on."""
        nk = _EndJoin()
        by_node = {}
        for k, (_, xy, *_) in pool.items():
            by_node.setdefault(nk(xy[0]), []).append(k)
            by_node.setdefault(nk(xy[-1]), []).append(k)
        keys = sorted(pool)
        over = _deck_crossings([pool[k][1] for k in keys])
        crossing = {}
        for a, b, _, _ in over:
            crossing.setdefault(keys[a], set()).add(keys[b])
            crossing.setdefault(keys[b], set()).add(keys[a])
        # (BNE_DECK_STRUCT=shadow, RS S2a fix: every test of the closure below by half widths capped at
        # structures.HALF_MAX_M, the widest its cell halo allows for: a 100 m deck's raw width paired it, beside
        # or by an end on it, with a deck whose halo never reached its cell, so the deck asked first decided the
        # chain (Codex review). Off: the raw widths, as before)
        if self.STRUCTURES and structures.SHADOW:
            halves = [structures.half_of(pool[k][0].width) for k in keys]
            widths = [2.0 * h for h in halves]
        else:
            widths = [pool[k][0].width for k in keys]
            halves = [pool[k][0].width / 2 for k in keys]
        # and side by side / one over the other (solved apart, the Queensboro Bridge's two upper roadways met at
        # a 0.5 m step and its tiles' decks at different heights stood as blocks in the lanes, 2026-10-17)
        for a, b in _deck_beside([pool[k][1] for k in keys], widths):
            crossing.setdefault(keys[a], set()).add(keys[b])
            crossing.setdefault(keys[b], set()).add(keys[a])
        # (BNE_DECK_STRUCT=shadow, RS S2a "one owner": and every pair that could be one structure, within the
        # design's 6 m edge to edge by the grouping's own rules (structures.touch): every structure edge inside one
        # chain. At 1.5 m alone, 33 pairs of the structures corpus lay in two chains, 2026-11-18)
        if self.STRUCTURES and structures.SHADOW:
            for a, b in structures.touch([pool[k] for k in keys], keys):
                crossing.setdefault(keys[a], set()).add(keys[b])
                crossing.setdefault(keys[b], set()).add(keys[a])
        # and a free end joining another part's end (_end_joins): solved as one
        for a, b in self._end_join_pairs([pool[k][1] for k in keys], halves, ground, [pool[k][3] for k in keys]):
            crossing.setdefault(keys[a], set()).add(keys[b])
            crossing.setdefault(keys[b], set()).add(keys[a])
        return nk, by_node, crossing

    def _closure(self, start, pool, ground, loaded):
        """BNE_DECK_STRUCT=shadow (RS S2b): the chain of part `start` as a FIXPOINT of its own cells. A part's pairs are
        taken only once the part is SETTLED: every cell its line lies in and every cell of its halo (structures.halo:
        within reach of any deck that could pair with it) is loaded, so no pair is ever judged on a partial local set
        (a provisional legacy end-on edge capped a chain before the ground road that suppresses it was read; Codex's
        third order dependence of incremental discovery). A part reached from a settled one has its cells read and is
        followed at the next pass; nothing is capped or windowed until the closure is complete, then every decision
        is a function of the complete set: the chain C with loaded == its own cells + halo, C the component of start
        in the graph of that set. Two seeds of one chain reach the same C (each pair's answer is local: C n C' is
        closed in both graphs, so it holds both components). The budgets: CHAIN_CELLS chain cells, CHAIN_HALO_CELLS
        halo cells (checked on the settled parts as it grows: a subset of C's, so exceeding them mid-way is C's
        answer too) and a hard ceiling on the cells read (only ever C's own). _Capped as _resolve's."""
        memo = {}

        def reach(k):
            """(own cells, halo cells) {str: CellKey} of part k's current copy."""
            xy = np.asarray(pool[k][1], np.float64)[:, :2]
            hit = memo.get(k)
            if hit is not None and hit[0] is pool[k][1]:
                return hit[1], hit[2]
            la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            own = {str(c): c for c in mapcells.cells_of(np.asarray(la), np.asarray(lo))}
            hxy = structures.halo(xy, float(pool[k][0].width) / 2)
            la, lo, _ = self.frame.enu_to_geodetic(hxy[:, 0], hxy[:, 1], 0.0)
            hal = {str(c): c for c in mapcells.cells_of(np.asarray(la), np.asarray(lo)) if str(c) not in own}
            memo[k] = (pool[k][1], own, hal)
            return own, hal
        return self._fixpoint(start, pool, ground, loaded, reach, [{start}])

    def _fixpoint(self, start, pool, ground, loaded, reach, reached):
        """_closure's passes (reached[0]: the parts the last pass reached)."""
        exact = False
        for _ in range(CLOSURE_PASSES):
            old = pool.get(start)
            self._canon_load(pool, ground, loaded, keep=not exact)
            if start not in pool and old is not None:
                pool[start] = old           # (a cell of it read short this time: kept, as _canon_load's keep)
            nk, by_node, crossing = self._chain_edges(pool, ground)

            def settled(k):
                """(own, halo, the cells of them not read): a part is settled when none is left (its copy is then
                final: a longer copy lies in a cell its halo reaches)."""
                own, kh = reach(k)
                return own, kh, [c for c in sorted(own) + sorted(kh) if c not in loaded]
            comp, stack, need, cells, hal = {start}, [start], {}, {}, {}
            own, kh, miss = settled(start)
            if miss:
                for c in miss:
                    need[c] = own[c] if c in own else kh[c]
                stack = []
            else:
                cells.update(own)
                hal.update(kh)
            while stack:
                k = stack.pop()
                xy = pool[k][1]
                nxt = [k2 for p in (xy[0], xy[-1]) for k2 in by_node.get(nk(p), ())]
                for k2 in nxt + sorted(crossing.get(k, ())):
                    if k2 in comp:
                        continue
                    # (a pair is judged only between two SETTLED parts: a part not settled yet may be a clipped copy
                    # whose cut end makes a pair the whole part has not; its cells are read, the pair judged again
                    # at the next pass. Codex review)
                    own, kh, miss = settled(k2)
                    if miss:
                        for c in miss:
                            need[c] = own[c] if c in own else kh[c]
                        continue
                    comp.add(k2)
                    stack.append(k2)
                    cells.update(own)
                    hal.update(kh)
            reached[0] = comp
            hal = {c: v for c, v in hal.items() if c not in cells}
            if len(cells) > CHAIN_CELLS or len(hal) > CHAIN_HALO_CELLS:
                # (the settled parts alone, each of the chain: its own budget answer, kept for its parts)
                reached.append("budget")
                e = _Capped()
                e.certified = True
                raise e
            if need:
                if len(loaded | set(need)) > CHAIN_CELLS + CHAIN_HALO_CELLS:
                    raise _Capped()         # (the read ceiling: this closure's answer alone, never kept)
                loaded.update(need)
                exact = False
                continue
            want = set(cells) | set(hal)
            if want != loaded:
                # (a read beyond the closure's own cells: a part's copy changed between passes. Read again from
                # exactly C's cells, so nothing outside them is in the answer)
                loaded.clear()
                loaded.update(want)
                exact = True
                continue
            return sorted(comp)
        raise _Capped()

    def _solve(self, comp, pool, ground, cons_out=None, depth_out=None, req_out=None):
        """Deck heights of the chain comp (keys of pool). cons_out (a list; BNE_DECK_STRUCT=shadow's _raw_solve): the
        crossings under the chain are added to it as (part index, x, y, floor m, class name); depth_out (a dict, the
        same): the parts' deck depths go there instead of the store's (the writer never changes the live store).
        req_out (a dict; BNE_ROADSHAPE=profile, v2 P3a's shadow): the solve's clearance requirements as asked (lines,
        req, clear, depth), read only."""
        lines = [pool[k][1] for k in comp]
        # (solved with its free ends that join another part's moved onto those joints: _end_joins; the heights are
        # per point, so the parts keep their own lines)
        lines = _joined_lines(lines, self._end_joins_of(lines, [pool[k][0].width / 2 for k in comp], ground))
        gl = [g for k, v in ground.items() if k[1] == "g" for g in v]
        rl = [g for k, v in ground.items() if k[1] == "r" for g in v]
        cr = _crossings(lines, gl)
        road_z = self._ground(np.array([c[2] for c in cr])) if cr else []
        # (the railways under the chain: the same headroom, given as their own clearance, so never a junction at
        # grade by an abutment as a road can be)
        rcr = _crossings(lines, rl) if rl else []
        rail_z = self._ground(np.array([c[2] for c in rcr])) if rcr else []
        import bridgetypes
        try:
            nav = bridgetypes.nav_clearance(self.frame, lines)
        except Exception as ex:             # the share-of-span rule alone
            log.debug("nav clearance: %s: %s", type(ex).__name__, ex)
            nav = 0.0
        depth = self._depth(lines) if bridge_profile_mode() == "curve" else None
        # (a road under with a height limit: that limit under the girders, its own clearance: road_sign_at)
        lims = self._limits_near(lines, ground) if ROAD_SIGNED_ON and cr else []
        signs = [road_sign_at(lims, c[2]) for c in cr] if lims else [None] * len(cr)
        if LEVEL_SPACING:
            # (each road crossing under the chain its own class's clearance, the one grading's dip under it and its
            # approach fills ask: crossing_clear; a height limit first as before)
            gcls = self.__dict__.get("_gcls", {})
            gk = [gcls.get(k) for k, v in ground.items() if k[1] == "g" for _g in v]
            gi = fast_crossing_ground(lines, gl) if cr else []
            required = [(c[0], c[1], z, crossing_clear(depth, gk[g] if g < len(gk) else None) if h is None
                         else signed_road_clear(h, depth)) for c, z, h, g in zip(cr, road_z, signs, gi)]
        else:
            required = [(c[0], c[1], z) if h is None else (c[0], c[1], z, signed_road_clear(h, depth))
                        for c, z, h in zip(cr, road_z, signs)]
        dd = self.__dict__.setdefault("depth", {}) if depth_out is None else depth_out
        for k in comp:
            dd[k] = DECK_FULL_DEPTH if depth is None else depth
        try:
            channel = bridgetypes.nav_span(self.frame, lines) if nav > 0 else 0.0
        except Exception:
            channel = 0.0
        water = self._water(lines, nav, depth, channel)
        if not water and nav > 0 and bridge_profile_mode() == "curve":
            water = self._gap(lines, nav, depth)
        levels = [pool[k][3] for k in comp]
        # (LEVEL_SPACING: a part of a stack under a higher one asks its own road's clearance, as a road under it would)
        level_clear = [crossing_clear(depth, pool[k][0].cls) for k in comp] if LEVEL_SPACING else None
        rails = [(c[0], c[1], z, deck_road_clear(depth, ["rail"] if LEVEL_SPACING else None))
                 for c, z in zip(rcr, rail_z)]
        pins = _ground_pins(lines, gl)          # (once: pure in lines and gl, which stay)
        if cons_out is not None:
            # (RS S2b: each road / railway crossing's floor, its own clearance or the chain's, with its road's class)
            gcls = self.__dict__.get("_gcls", {})
            gk = [gcls.get(k) for k, v in ground.items() if k[1] == "g" for _g in v]
            gi = fast_crossing_ground(lines, gl) if cr else []
            base_clear = deck_road_clear(depth)
            for c, r, g in zip(cr, required, gi):
                clr = r[3] if len(r) > 3 and r[3] is not None else base_clear
                cls = gk[g] if g < len(gk) and gk[g] is not None else "road"
                cons_out.append((int(c[0]), float(c[2][0]), float(c[2][1]), float(r[2]) + float(clr), str(cls)))
            for c, r in zip(rcr, rails):
                cons_out.append((int(c[0]), float(c[2][0]), float(c[2][1]), float(r[2]) + float(r[3]), "rail"))

        if req_out is not None:
            req_out.update(lines=lines, req=list(required + rails + water), clear=deck_road_clear(depth), depth=depth)
        crest = deck_crest_radii([pool[k][0] for k in comp]) if DECK_K_SPEED else None

        # (FAST_DECK_ENDS: a chain carrying a motorway or a trunk, not only their links)
        fast = FAST_DECK_ENDS and any(str(getattr(pool[k][0], "cls", "")) in FAST_DECK_CLASSES
                                      and not getattr(pool[k][0], "link", False) for k in comp)

        def solve(ground_fn):
            return deck_profile(lines, ground_fn, required + rails + water, clear=deck_road_clear(depth),
                                levels=levels, widths=[pool[k][0].width for k in comp], pins=pins, crest=crest,
                                fast=fast, level_clear=level_clear)
        base = self._landing_ground(lines, gl)
        if crest is not None:
            base = _profile_ground_cache(base)
        zs = solve(base)
        # a free end standing on another deck: solved again with it at that deck's height as drawn (measured too:
        # _observed) (_end_ons)
        over = {}
        ons = self._end_ons_of(lines, [pool[c][0].width / 2 for c in comp], levels, ground)
        final = self._observed(comp, pool, lines, zs, pins=pins) if ons else zs
        for k, at, j, arc in ons:
            lj = np.asarray(lines[j], np.float64)[:, :2]
            sj = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(lj, axis=0).T))]
            zt = float(dnp.interp(arc, sj, np.asarray(final[j], np.float64)))
            if np.isfinite(zt) and abs(zt - float(final[k][at])) > END_ON_STEP_M:
                q = np.asarray(lines[k], np.float64)[at, :2]
                over[(float(q[0]), float(q[1]))] = zt
        if over:
            keys_ = np.array(list(over), np.float64)
            vals = np.array(list(over.values()), np.float64)

            def ground_on(xy):
                z = np.asarray(base(xy), np.float64)
                xy = np.asarray(xy, np.float64).reshape(-1, 2)
                for (px, py), zt in zip(keys_, vals):
                    z = np.where((np.abs(xy[:, 0] - px) < 1e-6) & (np.abs(xy[:, 1] - py) < 1e-6), zt, z)
                return z
            zs = solve(ground_on)
        deficits = _clearance_deficits(lines, zs, [r[:3] for r in required + rails], depth)
        if deficits:
            # (debug: a city has hundreds of such bridges, each solved again in every process and tile; as a warning it
            # filled players' consoles, GitHub #391, TGForever Discord 2026-10-28)
            log.debug("bridge clearance below %.1f m target: %s; abutment/grade or map constraints prevent full headroom",
                      MIN_BRIDGE_HEADROOM_M, [(comp[i], round(h, 2)) for i, h in deficits[:3]])
        out = final if (ons and not over) else self._observed(comp, pool, lines, zs, pins=pins)
        hook = DECK_Z_HOOK
        if hook is not None:
            # (a carriageway's deck: the height its roads and decks were solved for together, grading's
            # carriageways.py, so the road meets it at its ends whatever the ground there)
            try:
                got = hook(self.frame, lines, [k[0] for k in comp])
            except Exception as ex:
                log.debug("deck heights from the carriageways: %s: %s", type(ex).__name__, ex)
                got = None
            if got is not None:
                out = [g if g is not None else z for g, z in zip(got, out)]
        if req_out is not None and roadshape.SURFACE_PROFILE and cr:
            # Evaluate the topology with the profile inside its per-chain fallback scope.
            req_out["road_crossings"] = (gl, cr, road_z, gi if LEVEL_SPACING else None)
        if req_out is not None and roadshape.ROBUST_PROFILE:
            req_out["floor_ids"] = [k[0] for k, lines_ in ground.items() if k[1] == "g" for _ in lines_]
            if rcr:
                req_out["rail_crossings"] = (len(cr), rl, rcr, fast_crossing_ground(lines, rl),
                                             [k[0] for k, lines_ in ground.items() if k[1] == "r" for _ in lines_])
        return out

    def _raw_solve(self, comp, pool, ground):
        """BNE_DECK_STRUCT=shadow (RS S2b, in structures' background writer): the chain's profile WITHOUT the pairwise
        mechanisms (_merge_overlaps, _tie_beside: what the joint height solve replaces), its crossings' floors and per
        part the clearance a deck over it needs, class rank and link flag. A dict (structures.heights' raw)."""
        cons, dd = [], {}
        self.__dict__.setdefault("_obs_tl", threading.local()).measured = set()
        _NO_MERGE.on = True
        try:
            z = self._solve(comp, pool, ground, cons_out=cons, depth_out=dd)
        finally:
            _NO_MERGE.on = False
        specs = [pool[k][0] for k in comp]
        return {"z": [np.asarray(v, np.float64).copy() for v in z], "floors": cons,
                "under": [float(crossing_clear(dd.get(k), getattr(sp, "cls", None))) for k, sp in zip(comp, specs)],
                "rank": [int(_SPEED_RANK.get(str(getattr(sp, "cls", "")), 5)) for sp in specs],
                "link": [bool(getattr(sp, "link", False)) for sp in specs]}

    def _observed(self, comp, pool, lines, zs, level=1, pins=None):
        """The chain's deck heights where a source measured them (roadz.py: IGN BD TOPO, NVDB, US lidar), the solved
        ones (the inference) elsewhere. Each joint ends up at one height: an abutment (a joint no other part of the
        chain shares) at the solved one (the graded road it meets), a joint between parts at the mean of their measured
        ends; each part's profile is eased onto its joints' heights (earthfast.deck_blend: the grade changes by
        OBS_BLEND_DG at most). A part whose measured profile still steps or climbs past OBS_MAX_GRADE keeps the
        solve. Pure given the provider's cached data."""
        import roadz
        prov = roadz.PROVIDER
        if prov is None or not prov.enabled or not lines:
            return zs
        obs = []
        for k, ln in zip(comp, lines):
            xy = np.asarray(ln, np.float64)[:, :2]
            got = None
            try:
                spec = pool[k][0]
                nm = pool[k][5] if len(pool[k]) > 5 else ""
                z = prov.observed(self.frame, xy, spec.width / 2, level, "" if nm in ("None", "nan") else nm)
                if z is not None and OBS_UNDER_ON:
                    # (not under a deck of a higher level: the lidar saw that one's top. The Bay Bridge's lower deck took
                    # its upper deck's measured height and lay inside it, 61.9 m both, solved 52.3 / 60.7, Discord
                    # 2026-11-10)
                    cov = _covered_by_higher(xy, spec.width / 2, pool[k][3] if len(pool[k]) > 3 else 1.0, k, pool)
                    if cov.any():
                        z = np.where(cov, np.nan, np.asarray(z, np.float64))
                        if not np.isfinite(z).any():
                            z = None
                if z is not None:
                    la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
                    ok = np.isfinite(z)
                    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
                    zf = dnp.interp(s, s[ok], np.asarray(z)[ok])         # (the ends past the last measurement: flat)
                    got = np.asarray(self.frame.geodetic_to_enu(la, lo, zf)[2], np.float64)
            except Exception as ex:             # the inference rather than no bridge
                log.debug("observed deck %s: %s: %s", k, type(ex).__name__, ex)
            obs.append(got)
        if all(o is None for o in obs):
            return zs
        nk = _EndJoin()
        ends = [(nk(np.asarray(ln)[0]), nk(np.asarray(ln)[-1])) for ln in lines]
        deg = {}
        for a, b in ends:
            deg[a] = deg.get(a, 0) + 1
            deg[b] = deg.get(b, 0) + 1
        # a joint a ground road goes on from (pins: the solve's abutment there) keeps the solve's height, the graded
        # road's, as an abutment does: eased to the decks' measured mean, the street went on 2.5 m over them (Charles
        # Street over I-83 in Baltimore, 2026-10-29)
        if pins is not None and len(pins):
            P = np.asarray(pins, np.float64).reshape(-1, 2)
            for i_, (a, b) in enumerate(ends):
                for nd, at in ((a, 0), (b, -1)):
                    q = np.asarray(lines[i_], np.float64)[at, :2]
                    if deg[nd] > 1 and (dnp.hypot(P[:, 0] - q[0], P[:, 1] - q[1]) < PIN_M).any():
                        deg[nd] = 1
        # a measured deck whose end is far off the graded road it meets there is a map gap (a flyover's untagged
        # stretch drawn on the ground: Springfield's 15 m): the inference keeps that part rather than a long ramp
        for i, (o, z, (a, b)) in enumerate(zip(obs, zs, ends)):
            z = np.asarray(z, np.float64)
            if o is not None and len(z) and OBS_END_MAX_M is not None and (
                    (deg[a] == 1 and abs(o[0] - z[0]) > OBS_END_MAX_M)
                    or (deg[b] == 1 and abs(o[-1] - z[-1]) > OBS_END_MAX_M)):
                log.debug("observed deck %s: its end %.1f m off the road it meets, the solve kept", comp[i],
                          max(abs(o[0] - z[0]), abs(o[-1] - z[-1])))
                obs[i] = None
        # a measured "deck" lying on the ground where the solve stands well over it (the clearance over a road under
        # it) is a measurement from before the bridge: a diverging diamond's new second deck over I-75 in Ohio, the
        # lidar flown before it was built, sat 0.7 m over the interstate (GitHub #1045; grading's approach lift
        # likewise: OBS_STALE_LIFT_M)
        if level > 0:
            for i, (o, z, ln) in enumerate(zip(obs, zs, lines)):
                z = np.asarray(z, np.float64)
                if o is None or len(z) != len(o) or not np.isfinite(z).all():
                    continue
                try:
                    g = np.asarray(self._ground(np.asarray(ln, np.float64)[:, :2]), np.float64)
                except Exception:
                    continue
                if not np.isfinite(g).any():
                    continue
                over_o, over_z = float(np.nanmax(o - g)), float(np.nanmax(z - g))
                if over_o < OBS_NO_DECK_M and over_z - over_o > OBS_STALE_M:
                    log.debug("observed deck %s: %.1f m over the ground, the solve %.1f m: from before the bridge, "
                              "the solve kept", comp[i], over_o, over_z)
                    obs[i] = None
        if all(o is None for o in obs):
            return zs
        measured = self.__dict__.setdefault("_obs_tl", threading.local()).__dict__.setdefault("measured", set())
        target = {}
        for node in deg:
            if deg[node] == 1:
                continue
            got = [(o[0] if a == node else o[-1]) for o, (a, b) in zip(obs, ends) if o is not None and node in (a, b)]
            if got:
                target[node] = float(np.mean(got))
        import fast
        out = []
        for k, (ln, z, o, (a, b)) in enumerate(zip(lines, zs, obs, ends)):
            z = np.asarray(z, np.float64)
            if not np.isfinite(z).all():
                out.append(z)
                continue
            base = o if o is not None else z
            t0 = z[0] if deg[a] == 1 else target.get(a, z[0])
            t1 = z[-1] if deg[b] == 1 else target.get(b, z[-1])
            if o is None and t0 == z[0] and t1 == z[-1]:
                out.append(z)
                continue
            xy = np.asarray(ln, np.float64)[:, :2]
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            zz = np.asarray(fast._ef.deck_blend(s, np.ascontiguousarray(base), float(t0), float(t1), OBS_BLEND_DG,
                                                OBS_BLEND_MIN_M, 0.5), np.float64)
            # (every part, however short: a 4 m deck of three points skipped this, and a measurement 5 m over its ends
            # stood its middle up as a tent across the road, GitHub #1066 at Fauskevag, 68.6619 N 16.5691 E)
            if o is not None and len(s) >= 2 and s[-1] > 0:
                t = np.r_[np.arange(0.0, s[-1], 2.0), s[-1]]
                t = t[np.r_[True, np.diff(t) > 0.25]]
                step = dnp.interp(t, s, zz)
                g = np.abs(np.diff(step)) / np.maximum(np.diff(t), 0.5) if len(step) > 1 else np.zeros(1)
                if len(g) and float(g.max()) > OBS_MAX_GRADE:
                    log.debug("observed deck %s: %.0f %% after the blend, the solve kept", comp[k], 100 * g.max())
                    zz = np.asarray(fast._ef.deck_blend(s, np.ascontiguousarray(z), float(t0), float(t1), OBS_BLEND_DG,
                                                        OBS_BLEND_MIN_M, 0.5), np.float64)
                else:
                    # never under both the solve (its clearances) and the measurement: an easing toward a joint
                    # pulled a deck through the road under it (-1.8 m over I-95 at Springfield)
                    # (the ends as eased: the parts at a joint keep meeting at one height)
                    zz = np.r_[zz[0], np.maximum(zz, np.minimum(z, o))[1:-1], zz[-1]]
                    measured.add(comp[k])
            out.append(zz)
        return out

    def _depth_of_chain(self, comp):
        """m of slab and girders the chain comp was solved with (DECK_FULL_DEPTH when not recorded)."""
        dd = self.__dict__.get("depth", {})
        return max([dd[k] for k in comp if k in dd] or [DECK_FULL_DEPTH])

    def _depth(self, lines):
        """m of slab and girders of a chain: deck_depth of the inventory's main span where a record matches, else of
        geom_span. Never raises."""
        span = 0.0
        try:
            import bridgetypes
            got = bridgetypes.matches(self.frame, lines)
            if got:
                span = bridgetypes.record(got[0][1])["span"]
        except Exception as ex:
            log.debug("deck span: %s: %s", type(ex).__name__, ex)
        return deck_depth(span if span > 0 else geom_span(lines))

    def depth_of(self, fid):
        """m of slab and girders under part fid's road (DECK_FULL_DEPTH when not solved here)."""
        ds = [d for k, d in list(self.__dict__.get("depth", {}).items()) if self._part_id(k) == fid]
        return max(ds) if ds else DECK_FULL_DEPTH

    def _gap(self, lines, nav, depth=None):
        """Clearance requirements where the sea's depth knows no water but the inventory gives the bridge a
        navigation clearance (a river: the Calcasieu, the Mississippi at New Orleans, 2026-10-19 stayed 10-14 m up
        under a 41-46 m clearance): every WATER_STEP_M along the chain's low stretch (ground within GAP_LOW_M of its
        lowest point, which lies at sea level, GAP_SEA_M at most, and GAP_DIP_M or more under the chain's highest
        end), nav plus the slab and girders over it. Only at sea level: up a river the inventory's clearances are
        often the span raised or measured from another datum (Portland's lift and bascule bridges came out 7-29 m
        high with it). Pure given the ground."""
        under = DECK_FULL_DEPTH if depth is None else float(depth)
        gs = [np.asarray(self._ground(np.asarray(ln, np.float64)[:, :2]), np.float64) for ln in lines]
        if not gs or not all(len(g) for g in gs):
            return []
        lo = float(min(g.min() for g in gs))
        top = float(max(max(g[0], g[-1]) for g in gs))
        if lo > GAP_SEA_M or lo > top - GAP_DIP_M:
            return []
        out = []
        for k, (ln, g) in enumerate(zip(lines, gs)):
            xy = np.asarray(ln, np.float64)[:, :2]
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            low = g <= lo + GAP_LOW_M
            for at in np.arange(0.0, s[-1] + 1e-9, WATER_STEP_M):
                if low[min(int(np.searchsorted(s, at)), len(s) - 1)]:
                    out.append((k, float(at), lo, nav + under))
        return out

    def parts(self, cells_feats, box):
        """[(fid, spec, xy, z, lon)] of the bridge parts in these cells that come near box."""
        x0, y0, x1, y1 = box
        out, todo, queued = [], [], set()
        for feats in cells_feats:
            if feats is None or len(feats) == 0:
                continue
            bs = self.specs_of(feats)
            for i in range(len(feats)):
                if bs[i] is None:
                    continue
                fid = str(feats.ids[i])
                for j, ring in _keyed(self.keys_of, self.parts_of, feats, i):
                    if (fid, j) in queued:          # a feature in several of the cells: once (2026-10-17: every
                        continue                    # part came once per cell it is in, decks made 2-3 times over)
                    e, n = mapgeom.enu_xy(feats, self.frame, ring)
                    if e.max() < x0 - NEAR_M or e.min() > x1 + NEAR_M or n.max() < y0 - NEAR_M or n.min() > y1 + NEAR_M:
                        continue
                    queued.add((fid, j))
                    todo.append(((fid, j), feats, i))
        return BridgeProfiles.parts_todo(self, todo)      # (the whole parts: TunnelProfiles splits them)

    def parts_shaped(self, cells_feats, box):
        """parts() with each part's shape (roadshape, BNE_ROADSHAPE=decks; None without one) as a sixth field."""
        x0, y0, x1, y1 = box
        todo, queued = [], set()
        for feats in cells_feats:
            if feats is None or len(feats) == 0:
                continue
            bs = self.specs_of(feats)
            for i in range(len(feats)):
                if bs[i] is None:
                    continue
                fid = str(feats.ids[i])
                for j, ring in _keyed(self.keys_of, self.parts_of, feats, i):
                    if (fid, j) in queued:
                        continue
                    e, n = mapgeom.enu_xy(feats, self.frame, ring)
                    if e.max() < x0 - NEAR_M or e.min() > x1 + NEAR_M or n.max() < y0 - NEAR_M or n.min() > y1 + NEAR_M:
                        continue
                    queued.add((fid, j))
                    todo.append(((fid, j), feats, i))
        return [(self._part_id(k), spec, xy, z, lon, getattr(xy, "shape_rec", None))
                for k, spec, xy, z, lon in BridgeProfiles.parts_todo(self, todo, part_ids=True)]

    owner_of = None     # owner_of(self, comp, pool) -> the profiles that solve chain comp (ChainStore: the one of its
                        # first part's region), or None: this one
    region_of = None    # region_of(self, comp, pool) -> owner_of's region, with no side effect (ChainStore._region_of)

    def parts_todo(self, todo, solved_only=False, part_ids=False, retry=True):
        """[(fid, spec, xy, z, lon)] of the parts todo [((fid, j), feats, i)], each solved with its chain (once);
        solved_only: only those solved already; part_ids: return (fid, j) rather than fid; retry=False: a part published
        short is taken as it is (its note: the reader is short too), never solved again for this reader (_retry_due)."""
        out, seen = [], set()
        for key, feats, i in todo:
            ring = None
            if self.CANON_LOAD and feats is not None:
                # A piece is drawn only when a copy of its road in a cell it lies in has it under this key. A road's
                # copies have their own level ranges, so a piece that a neighbour cell's copy (the one a tile asked
                # through) keys otherwise is in no solve that starts from its own cells; it was drawn only once some
                # other tile's solve had read that neighbour, so whether a far-bridge tile counted it was the asking
                # order's (tools/portcheck, Fells Point, 2026-11-16).
                ring = dict(_keyed(self.keys_of, self.parts_of, feats, i))[key[1]]
                if not self._held_in(key, ring):
                    continue
            if not solved_only and retry and self.__dict__.get("profile_retry"):
                self._retry_due(key)    # (P3c: a short profile's chain asked again when due; Codex review of P3c)
            got = self._take(self._canon_key(key))  # (with its note: whoever builds on a solve made short is short too)
            if got is None and not solved_only:
                if ring is None:
                    ring = dict(_keyed(self.keys_of, self.parts_of, feats, i))[key[1]]
                # (CANON_LOAD: from every cell the piece lies in, not its ends' alone)
                pts = ring if self.CANON_LOAD else (ring[0], ring[-1])
                got = self._chain_of(key, [(float(p[1]), float(p[0])) for p in pts])
            if got is not None:
                spec, xy, z, lon = got
                ck = self._canon_key(key)       # (TunnelProfiles' merged copies: one piece once, by its network's key)
                if ck != key:
                    if ck in seen:
                        continue
                    key = ck
                seen.add(key)
                out.append((key if part_ids else self._part_id(key), spec, xy, z, lon))
        return out

    def _canon_key(self, key):
        """The key a part's network published it under (TunnelProfiles: a copy merged into another copy's key)."""
        return key

    @staticmethod
    def _block_of_cell(c):
        return (int(c.x) // CHAIN_BLOCK, int(c.y) // CHAIN_BLOCK)

    def _block_of_ll(self, ll):
        """The block (CHAIN_BLOCK cells on the cells' grid) of a (lat, lon)."""
        return self._block_of_cell(mapcells.cell_of(float(ll[0]), float(ll[1])))

    def _block_of_xy(self, xy):
        """The block of a part's middle vertex (this frame's world)."""
        xy = np.asarray(xy, np.float64)
        m = xy[len(xy) // 2]
        la, lo, _ = self.frame.enu_to_geodetic(np.array([m[0]]), np.array([m[1]]), 0.0)
        return self._block_of_ll((float(la[0]), float(lo[0])))

    @staticmethod
    def _window(block):
        """The cells (as str) of a block and CHAIN_MARGIN cells round it, in their keys' order."""
        bx, by = block
        z = mapcells.ZOOM
        n = 1 << z
        out = []
        for x in range(bx * CHAIN_BLOCK - CHAIN_MARGIN, (bx + 1) * CHAIN_BLOCK + CHAIN_MARGIN):
            for y in range(by * CHAIN_BLOCK - CHAIN_MARGIN, (by + 1) * CHAIN_BLOCK + CHAIN_MARGIN):
                if 0 <= y < n:
                    out.append(str(mapcells.CellKey(z, x % n, y)))
        return sorted(set(out))

    def _held_in(self, key, ring):
        """Does a cell the piece's ring (lon, lat) lies in hold piece key (its copy of the road keys it so)?"""
        cells = {str(c): c for c in mapcells.cells_of(np.asarray(ring, np.float64)[:, 1],
                                                       np.asarray(ring, np.float64)[:, 0])}
        memo = self.__dict__.setdefault("_held_keys", {})     # id(a cell's entries) -> (entries, their keys)
        for name in sorted(cells):
            parts = self._cell_entries(cells[name])[0]
            hit = memo.get(id(parts))
            if hit is None or hit[0] is not parts:
                if len(memo) > 256:
                    memo.clear()
                hit = memo[id(parts)] = (parts, {k for k, _v in parts})
            if key in hit[1]:
                return True
        return False

    def _chain_of(self, key, ends, adopt=True, needed=()):
        """Solve the chain of part key (its ring's ends (lat, lon) say where to start loading): its parts into done.
        Returns done[key] or None. A chain another store owns (owner_of) is solved there and its result taken in, its
        geometry mapped into this frame (one deck profile per chain, whichever store a tile asks)."""
        if self.__dict__.get("profile_retry"):
            self._retry_due(key)
        got = self._take(self._canon_key(key))
        if got is not None:
            return got
        # (the solve in a revisit scope of its own: what it read short is noted with its parts, _note_short, and said
        # again to every later build that takes them from `done`, _take. The solves are kept for the session; one
        # made short (an underwater bore unsolved, a cell that could not be read, the lidar rule) faulted only the
        # build that made it, and a later one built on the same fallback was kept as complete: review, 2026-11-13.
        # A chain is published only when everything it depends on is read, its parts, piers and structure TOGETHER
        # with their final notes, under one hold of the lock (_chain_solve, _adopt): a reader or an adopter in
        # another thread never finds a part in `done` whose note is still to come)
        import revisit
        comp = []
        with revisit.scope() as short:
            return self._chain_solve(key, ends, adopt, comp, short, needed)

    def _retry_due(self, key):
        """BNE_ROADSHAPE=profile (P3c, Codex review of P3b): a chain published while its joint profile read short (a
        cell, a ground line not at hand: today's heights, noted short) is solved again once PROFILE_RETRY_S has passed
        since: its parts leave `done` together (their notes, piers and profile marks with them, and the chain's pins,
        truss and truss piers: kept first-come, they would outlive the retry; Codex review of P3c) and the next ask
        (_chain_of, parts_todo) solves the chain again, as a fresh store would (an adopted copy carries the owner's due
        time: its re-solve adopts the owner's). The builds that took the short parts were short (not kept)."""
        with self.lock:
            pr = self.__dict__.get("profile_retry", {})
            got = pr.get(key)
            if got is None or time.monotonic() < got[1]:
                return False
            ck = got[0]
            self.__dict__.get("profiles", {}).pop(ck, None)
            self.trusses.pop(ck, None)
            self.piers.pop(("truss", ck), None)
            for k in [k for k, v in pr.items() if v[0] == ck]:
                pr.pop(k, None)
                self.done.pop(k, None)
                self.__dict__.get("short", {}).pop(k, None)
                self.piers.pop(k, None)
                self.__dict__.get("profiled", set()).discard(k)
                self.__dict__.get("profile_of", {}).pop(k, None)
            return True

    def _note_short(self, k, n, lidar):
        """Under self.lock: part k's solve read n things short (lidar: built on the lidar rule)."""
        table = self.__dict__.setdefault("short", {})
        old = table.get(k, (0, 0))
        table[k] = (max(old[0], int(n)), max(old[1], int(lidar)))

    def _take(self, key):
        """Part key from `done` (or None) WITH its note: when its solve was made short, the calling thread's builds
        are short too (revisit.carry: its scopes, its thread's counts). The ONE way a part leaves `done` for use: a
        direct read, parts_todo, a solve that keeps or loses to a published part, an adoption that takes the owner's
        part or loses to a local one. Every path that read `done` itself was a path that could forget the note (four
        were found one after the other, 2026-11-13)."""
        with self.lock:
            return self._take_locked(key)

    def _take_locked(self, key):
        """_take under self.lock (held by the caller)."""
        got = self.done.get(key)
        if got is not None:
            note = self.__dict__.get("short", {}).get(key)
            if note is not None:
                import revisit
                revisit.carry(note[0], note[1])
        return got

    def _raw_len(self, k, v):
        """The number of points part k's published value v (or None) was solved on: its mapped line's own, not its
        shape's (roadshape: a shaped deck has its rows; which solve of a part is kept compares the solves' lines)."""
        if v is None:
            return -1
        n = getattr(v[1], "raw_n", None)
        return len(v[1]) if n is None else n

    def shape_of(self, k):
        """Part k's shape (roadshape.shape_chain's record, riding on its published line) or None. Read through _take,
        so a part published from a short solve makes the caller's build short too (test_chain_short)."""
        v = self._take(k)
        return getattr(v[1], "shape_rec", None) if v is not None else None

    def _deck_simple(self, k, pool):
        """BNE_ROADSHAPE=decks: is deck part k simple (roadshape.part_simple: the map's answer at both its ends, the
        one grading's Grader._deck_end_simple gives its approaches)? Kept per part when read complete (a short read
        answers this call alone and is noted in the solve's scope)."""
        import revisit
        memo = self.__dict__.setdefault("_simple_memo", {})
        with self.lock:
            got = memo.get(k)
        if got is not None:
            return got
        xy = np.asarray(pool[k][1], np.float64)[:, :2]
        la, lo, _ = self.frame.enu_to_geodetic(xy[[0, -1], 0], xy[[0, -1], 1], 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        with revisit.scope() as b:
            try:
                got = bool(roadshape.part_simple(self.cell_fn, k, (float(lo[0]), float(la[0])),
                                                 (float(lo[1]), float(la[1]))))
            except Exception as e:      # (drawn as before rather than no solve; grading's answer on a failure too)
                log.debug("roadshape: %s simple: %s: %s", k, type(e).__name__, e)
                return False
        if b.complete:
            with self.lock:
                got = memo.setdefault(k, got)
        return got

    def _has(self, key):
        """Is part key published (nothing taken: no use of it)?"""
        with self.lock:
            return key in self.done

    def _chain_solve(self, key, ends, adopt, comp_out, short, needed=()):
        """_chain_of's work (comp_out: the chain's parts, for its caller; short: the solve's revisit scope, whose
        faults so far are noted with the parts in the same hold of the lock that publishes them)."""
        pool, ground, loaded = {}, {}, set()
        for la_, lo_ in ends:
            ck = mapcells.cell_of(la_, lo_)
            if str(ck) not in loaded:
                loaded.add(str(ck))
                self._load(ck, pool, ground)
        if key not in pool:
            return None
        block = None
        try:
            comp = self._resolve(key, pool, ground, loaded)
            if key not in comp:         # (TunnelProfiles: the asked copy merged into another copy's key)
                key = self._canon_key(key)
        except _Capped:                 # (CANON_LOAD: a chain over CHAIN_CELLS cells: the asked piece's block's window)
            # (the block of the piece's middle as its window's copy has it: from the asker's copy first, then its
            # window's, until they agree; the same block whichever cell's copy asked)
            block = self._block_of_ll(ends[len(ends) // 2])
            for _ in range(3):
                loaded = set(self._window(block))
                self._canon_load(pool, ground, loaded, keep=False)
                if key not in pool:
                    return None
                b = self._block_of_xy(pool[key][1])
                if b == block:
                    break
                if _ < 2:
                    block = b       # (else this window's block: the piece itself solved, not kept)
            comp = self._resolve(key, pool, ground, loaded, grow=False)
        comp_out.extend(comp)
        owner = self.owner_of(self, comp, pool) if (adopt and self.owner_of is not None) else None
        if owner is not None and owner is not self:
            try:
                # (the owner's solve runs, or is replayed, in this thread: its faults are this scope's too, and are
                # noted with the parts adopted here)
                if self._adopt(owner, comp, pool, short):
                    got = self._take(key)
                    if got is not None:
                        return got
            except Exception as ex:         # (solved here rather than not at all)
                log.debug("chain %s from its owner: %s: %s", key, type(ex).__name__, ex)
        mine = {k for k in comp if block is None or self._block_of_xy(pool[k][1]) == block}
        if needed and block is not None:
            # An adopter can only take the complete chain. This window will
            # publish its own block; other requested parts must already exist.
            if any(k not in mine and not self._has(k) for k in needed):
                return None
        tl = self.__dict__.setdefault("_obs_tl", threading.local())
        tl.measured = set()
        reqs = {} if (roadshape.PROFILE and self.STRUCTURES) else None     # (v2 P3a's shadow: what the solve asked)
        zs = self._solve(comp, pool, ground) if reqs is None else self._solve(comp, pool, ground, req_out=reqs)
        zs = _tie_beside([pool[k][1] for k in comp], zs, [pool[k][0] for k in comp],     # (ramps beside their road)
                         [k in tl.measured for k in comp])
        # STAGED until every read the chain depends on is done: the parts' piers (_precommit: the ground under them)
        # and the chain's structure (_structure: the cells round it) can still read something short, and a part
        # published before them was taken by a reader or an adopter in another thread as complete (review,
        # 2026-11-13). Nothing of the chain is in `done`, `piers` or `trusses` until then; then all of it with its
        # final notes, in one hold of the lock.
        # (BNE_DECK_STRUCT=shadow, RS S2b: a window solve's live output, its decks and its structure, is the legacy
        # path's exactly. 1ced286a published only the pieces whose own closure was capped and built the structure from
        # them under min(wcap): live geometry the switch changed (two overlapping windows sharing their lowest piece
        # built different trusses under one key; an uncapped neighbour left out of the structure), and the cap probes
        # read cells inside this solve's revisit scope. Codex reviews of 1ced286a and 6a7bcd2a. The switch only
        # writes diagnostics in a window solve)
        with self.lock:
            before = {k: self._take_locked(k) for k in comp}    # (the structure is made from them: taken)
            before_n = {k: self._raw_len(k, v) for k, v in before.items()}
            ck = min(comp) if comp else None
            fresh = ck is not None and ck not in self.trusses
        # the first solve of a part is kept, and what goes with it, unless this one saw more of it (a window's solve:
        # only its block's pieces, each piece's from its own block's window)
        keep = {k: (pool[k][0], pool[k][1], z, pool[k][2]) for k, z in zip(comp, zs)
                if k in mine and (before[k] is None or len(pool[k][1]) > before_n[k])}
        own = None if key in mine else (pool[key][0], pool[key][1], zs[comp.index(key)], pool[key][2])
        # (BNE_ROADSHAPE=decks, road revamp v2 P1b: a whole chain's simple decks take their shape, roadshape.shape_chain:
        # the line from the road's smooth line, skewed and buried ends; published as the part, its piers along it)
        # (every solve, a window's too: which decks are simple is the map's answer, roadshape.part_simple, the one
        # grading's bank_through reads, so no approach banks onto a level deck; v2 P1b fix)
        # (only the parts this solve publishes or returns: the rest's shapes would go unused; Codex review of the fix:
        # a window solve's asked part out of its block, returned as `own`, takes its shape too)
        shapes = {}
        if roadshape.DECKS and self.STRUCTURES:
            shapes = roadshape.shape_chain(comp, pool, zs, ground,
                                           lambda k: (k in keep or (own is not None and k == key))
                                           and self._deck_simple(k, pool),
                                           hw_of=self.__dict__.get("_ghw"),
                                           water=self._waterways(comp, pool) if roadshape.SKEW_627 else (),
                                           frame=self.frame)
        shaped = {k: ((v[0], _shaped_line(shapes[k]["xy"], shapes[k], len(v[1])), shapes[k]["z"], v[3]) if k in shapes
                      else v) for k, v in keep.items()}
        if own is not None and key in shapes:
            own = (own[0], _shaped_line(shapes[key]["xy"], shapes[key], len(own[1])), shapes[key]["z"], own[3])
        # (BNE_ROADSHAPE=profile, road revamp v2 P3b: a whole chain's decks at the joint profile's heights from ground
        # anchor to ground anchor, solved here from the decks as shaped (roadshape.profile_built), in place of
        # deck_profile + _tie_beside; its approach pins go to the plans' second stage (grading.PROFILE_PINS). Every
        # part of the chain this solve's (a whole chain: one answer whoever solves it); anything but "solved": today's)
        prof = None
        prof_short = False      # (P3c: the profile read short or raised: the chain solved again later, _retry_due)
        if (reqs is not None and roadshape.PROFILE_BUILT and block is None and comp and len(keep) == len(comp)
                and not getattr(self, "PROFILE_OFF", False)):
            n0 = short.n
            try:
                _rec, prof = roadshape.profile_built(self, list(comp), {k: shaped[k] + (pool[k][3],) for k in comp},
                                                     dict(ground), reqs)
                prof_short = short.n > n0
            except Exception as ex:
                prof_short = True
                if roadshape.SURFACE_PROFILE:
                    roadshape.profile_skipped("error")
                # (today's heights; the chain marked short, never kept: a cell the profile reads not at hand made
                # today's here and the profile's elsewhere)
                log.debug("chain %s: profile: %s: %s", key, type(ex).__name__, ex)
                import revisit
                revisit.fault(here=True)
                prof = None
            if prof is not None and roadshape.SURFACE_PROFILE and any(
                    k not in prof["deck_z"] or len(prof["deck_z"][k]) != len(shaped[k][1])
                    or not np.isfinite(prof["deck_z"][k]).all() for k in comp):
                roadshape.profile_skipped("incomplete heights")
                prof = None
            if prof is not None:
                for k in comp:
                    z = prof["deck_z"].get(k)
                    v = shaped[k]
                    if z is None or len(z) != len(v[1]) or not np.isfinite(z).all():
                        continue
                    xy = v[1]
                    srec = getattr(xy, "shape_rec", None)
                    if srec is not None:
                        srec = dict(srec, z=z)
                        xy = _shaped_line(srec["xy"], srec, xy.raw_n)
                    shaped[k] = (v[0], xy, z.view(_SurfaceHeights) if roadshape.SURFACE_PROFILE else z, v[3])
        elif roadshape.SURFACE_PROFILE and reqs is not None and keep and not getattr(self, "PROFILE_OFF", False):
            roadshape.profile_skipped("window" if block is not None else "partial chain")
        # (BNE_ROADSYS=heights, the road rewrite's M2: a whole chain's decks at the one profile per carriageway, solved
        # here from its read list (roadsys.chain_heights: the vertical components holding its decks), in place of
        # deck_profile + _tie_beside; its components' ground runs go to the plans' second stage as terrain targets
        # (grading.PROFILE_PINS), as P3b's pins do. A deck on no structure stroke: today's heights, the chain's every part)
        if (roadsys.HEIGHTS and prof is None and self.STRUCTURES and block is None and comp and len(keep) == len(comp)
                and not getattr(self, "PROFILE_OFF", False)):
            n0 = short.n
            try:
                prof = roadsys.chain_heights(self, list(comp), {k: shaped[k] for k in comp})
                prof_short = short.n > n0
            except Exception as ex:
                prof_short = True
                with roadsys._memo_lock:
                    roadsys.STATS["error"] += 1
                log.debug("chain %s: roadsys heights: %s: %s", key, type(ex).__name__, ex)
                import revisit
                revisit.fault(here=True)        # (today's heights here, the profile's elsewhere: not kept)
                prof = None
            if prof is not None and any(k not in prof["deck_z"] or len(prof["deck_z"][k]) != len(shaped[k][1])
                                        or not np.isfinite(prof["deck_z"][k]).all() for k in comp):
                prof = None
            if prof is not None:
                dd = self.__dict__.setdefault("depth", {})
                kk = self.__dict__.setdefault("kept", {})
                for k in comp:
                    v = shaped[k]
                    shaped[k] = (v[0], v[1], np.asarray(prof["deck_z"][k], np.float64), v[3])
                    # (M3: drawn with the depth its floors were solved with: its structure's, roadsys._deck_depth)
                    if prof.get("depth", {}).get(k) is not None:
                        dd[k] = float(prof["depth"][k])
                    # (M5 round 8: the ends the chain kept at its profile's heights, their approaches' ramps:
                    # roadsys._keep_ends, read by roadsys.pins_near through ChainView.kept_of_part)
                    kk[k] = tuple(prof.get("kept", {}).get(k, ()))
        pre = {k: self._precommit(k, shaped[k], ground) for k in keep}
        beams = tpiers = None
        # (BNE_DECK_STRUCT=shadow, road revamp RS: the chain's structure groups as a JSON, from what this solve read
        # alone: its pool, its heights, the bridge outlines its structure reads (infra); nothing published changes.
        # Handed to structures' background writer only AFTER the publish below, and only when this solve is the one
        # published: S1 wrote it here, staged, from solves that then lost, were short or were a fallback, with the
        # grouping and the file inside the build's fault window (Codex review of S1). A window solve's chain
        # (CHAIN_CELLS capped) is the legacy path in v1: a marker per window)
        shadow = self.STRUCTURES and structures.SHADOW
        infra = [] if (shadow and fresh and block is None) else None
        if fresh:
            chain = [(v[1], v[2], v[0].width) for v in (shaped.get(k) or before[k] for k in comp) if v is not None]
            beams, tpiers = self._structure(chain) if infra is None else self._structure(chain, infra)
        won = False
        with self.lock:
            publish = []
            for k in comp:
                v = keep.get(k)
                # (taken: a part this solve does not publish but its build uses, one kept from before or one another
                # thread published while this solve was staged, the winner's, perhaps made short, brings its note
                # into this build before the final counts: a clean solve that lost to a short publisher returned
                # the fallback and stayed complete, review 2026-11-13)
                old = self._take_locked(k)
                if v is not None and (old is None or len(v[1]) > self._raw_len(k, old)):
                    publish.append(k)
            n_short, n_lidar = short.n, short.lidar     # (final: nothing of this chain is read after this)
            for k in publish:
                if n_short or n_lidar:                  # (before the part itself: never a part without its note)
                    self._note_short(k, n_short, n_lidar)
                self.done[k] = shaped[k]                # (a shape rides on its line: _shaped_line)
                self._commit(k, ground, pre.get(k))
                if prof is not None:                    # (P3b: its heights are the profile's; the sheet's pins held)
                    self.__dict__.setdefault("profiled", set()).add(k)
                    self.__dict__.setdefault("profile_of", {})[k] = ck
                if prof_short:                          # (P3c: solved again after PROFILE_RETRY_S, _retry_due)
                    self.__dict__.setdefault("profile_retry", {})[k] = (ck, time.monotonic() + PROFILE_RETRY_S)
            if prof is not None and publish:
                self.__dict__.setdefault("profiles", {}).setdefault(ck, prof)
            if fresh and ck not in self.trusses:
                self.trusses[ck] = beams
                self.piers[("truss", ck)] = tpiers
                won = True
            # (the asked piece's middle in another block than its asker's: not kept)
            got = own if own is not None else self._take_locked(key)
        if shadow:
            # the published solve: the chain's own owner (not a fallback after its owner's solve failed: `owner`),
            # read complete, every part of it and (a whole chain's) its structure published by this solve
            # (an owner's own solve, asked by another store's adoption with adopt False, checks its ownership of the
            # chain it resolved itself: a snapshot whose chain starts in another store's region is not this one's.
            # By region, looked up with no side effect: a store evicted and made again for the same region is the
            # same owner, and the check touches no store (Codex review, rounds 1 and 2))
            mine = owner is None or owner is self
            try:
                if mine and self.region_of is not None:
                    mine = self.region_of(self, comp, pool) == getattr(self, "region", None)
            except Exception as ex:         # (a shadow: never in the solve's way)
                log.debug("chain %s: owner: %s: %s", key, type(ex).__name__, ex)
                mine = False
            # (a short solve: none, unless a developer's probe asked for those too, marked: structures.ACCEPT_SHORT)
            short_ = bool(n_short or n_lidar)
            canon = mine and (not short_ or structures.ACCEPT_SHORT)
            whole = block is None and won and len(publish) == len(comp)
            window = block is not None and bool(publish)
            if canon and (whole or window):
                import revisit
                # (and, in the writer, the chain's profile without the pairwise mechanisms: the joint solve's input,
                # S2b. Copies of the pool and ground dicts; their arrays are the cells' cached ones, never changed)
                raw = None
                if block is None:
                    pc, gc, cc = dict(pool), dict(ground), list(comp)
                    raw = lambda: self._raw_solve(cc, pc, gc)       # noqa: E731
                structures.published(self, comp, pool, zs, infra, block, revisit.CACHE_DIR, short_, raw=raw)
            else:
                structures.skipped("owner" if not mine else "short" if not canon else "lost")
        if reqs is not None and not roadshape.PROFILE_BUILT:
            # (BNE_ROADSHAPE=profile, road revamp v2 P3a, SHADOW ONLY: the joint profile from ground anchor to ground
            # anchor through this chain's decks, solved off the build (roadshape.profile_published) from the solve
            # that is published: a whole chain's own owner, read complete, every part published by it; nothing built
            # changes)
            mine = owner is None or owner is self
            try:
                if mine and self.region_of is not None:
                    mine = self.region_of(self, comp, pool) == getattr(self, "region", None)
            except Exception as ex:
                log.debug("chain %s: owner: %s: %s", key, type(ex).__name__, ex)
                mine = False
            if mine and block is None and won and len(publish) == len(comp) and (
                    not (n_short or n_lidar) or roadshape.PROFILE_ACCEPT_SHORT):
                roadshape.profile_published(self, list(comp), {k: shaped[k] + (pool[k][3],) for k in comp},
                                            dict(ground), reqs, bool(n_short or n_lidar))
            else:
                roadshape.profile_skipped("window" if block is not None else "owner" if not mine else
                                          "short" if (n_short or n_lidar) else "lost")
        return got

    def _ends_ll(self, xy):
        """(lat, lon) of a deck line's two ends (this frame's world)."""
        la, lo, _ = self.frame.enu_to_geodetic(np.array([xy[0][0], xy[-1][0]]), np.array([xy[0][1], xy[-1][1]]), 0.0)
        return [(float(la[0]), float(lo[0])), (float(la[1]), float(lo[1]))]

    def _adopt(self, owner, comp, pool, short=None):
        """Chain comp solved by owner (from its first part), its parts, piers, trusses and depths taken into this
        frame. False when owner's solve did not cover comp's parts. short: the adopting solve's revisit scope: what
        it and the owner's solve read short is noted with each part as it is taken in (the same hold of the lock)."""
        first = min(comp)
        needed = comp if self.STRUCTURES and DECK_K_SPEED else ()
        if owner._chain_of(first, self._ends_ll(pool[first][1]), adopt=False, needed=needed) is None:
            return False
        import geotiles
        with owner.lock:
            done = {k: owner._take_locked(k) for k in comp}     # (the owner's parts, with their notes)
            mine = [k for k in comp if done[k] is not None]
            if len(mine) != len(comp):
                return False
            piers = {k: owner.piers.get(k, []) for k in mine}
            ck = min(comp)
            beams = owner.trusses.get(ck)
            tpiers = owner.piers.get(("truss", ck))
            depth = {k: owner.__dict__.get("depth", {}).get(k) for k in mine}
            theirs = {k: owner.__dict__.get("short", {}).get(k) for k in mine}
            retry = {k: owner.__dict__.get("profile_retry", {}).get(k) for k in mine}
            extra = owner._adopt_extra(comp)
        mp = ChainView.mapper(owner.frame, self.frame)
        with self.lock:
            mine_n, mine_l = (short.n, short.lidar) if short is not None else (0, 0)
            local = []
            for k, (spec, xy, z, lon) in done.items():
                # (a part another thread published here meanwhile is kept, and TAKEN: its note, perhaps a short local
                # solve's, is the adopting build's: a clean adoption that lost to a short local publisher returned
                # the local fallback and stayed complete, review 2026-11-13)
                if self._take_locked(k) is not None:
                    local.append(k)
                    continue
                xyz = mp.pts(np.c_[np.asarray(xy, np.float64)[:, :2], np.asarray(z, np.float64)])
                n_s, n_l = max(mine_n, (theirs[k] or (0, 0))[0]), max(mine_l, (theirs[k] or (0, 0))[1])
                if n_s or n_l:                          # (before the part itself: never a part without its note)
                    self._note_short(k, n_s, n_l)
                if retry[k] is not None:                # (P3c: the owner's short profile: asked again when due)
                    self.__dict__.setdefault("profile_retry", {})[k] = retry[k]
                xy2 = xyz[:, :2].copy()
                rec = getattr(xy, "shape_rec", None)
                if rec is not None:                     # (roadshape: its shape mapped with it, on the line itself)
                    xy2 = _shaped_line(xy2, roadshape.mapped(rec, mp), xy.raw_n)
                z2 = xyz[:, 2].copy()
                self.done[k] = (spec, xy2, z2.view(_SurfaceHeights) if isinstance(z, _SurfaceHeights) else z2, lon)
                self.piers[k] = [mp.pier(q) for q in piers[k]]
                if depth.get(k) is not None:
                    self.__dict__.setdefault("depth", {})[k] = depth[k]
            if beams is not None and ck not in self.trusses:
                self.trusses[ck] = [mp.beam(b) for b in beams]
                self.piers[("truss", ck)] = [mp.pier(q) for q in (tpiers or [])]
            if (isinstance(extra, tuple) and extra[:1] == ("profile",)
                    and any(k not in self.__dict__.get("profiled", ()) for k in local)):
                # (P3b: a part kept from a local publish that is not at the profile (a fallback): the owner's profile
                # is not taken, its pins nor its marks: one chain, one answer; Codex review of P3b)
                extra = None
            self._adopt_take(extra)
        return True

    def _adopt_extra(self, comp):
        """Under self.lock: what else goes with comp's solve (TunnelProfiles: its sections; BNE_ROADSHAPE=profile: its
        joint profile's built outputs and the parts at it, P3b)."""
        pf = self.__dict__.get("profiled")
        if not pf:
            return None
        ck = min(comp)
        prof = self.__dict__.get("profiles", {}).get(ck)
        mine = [k for k in comp if k in pf]
        return ("profile", ck, prof, mine) if prof is not None and mine else None

    def _adopt_take(self, extra):
        """Under self.lock: _adopt_extra's from another store."""
        if isinstance(extra, tuple) and extra[:1] == ("profile",):
            _tag, ck, prof, mine = extra
            self.__dict__.setdefault("profiles", {}).setdefault(ck, prof)
            self.__dict__.setdefault("profiled", set()).update(mine)
            of = self.__dict__.setdefault("profile_of", {})
            for k in mine:
                of[k] = ck

    def _precommit(self, k, part, ground=None):
        """Before part k (spec, xy, z, lon) is published, outside the lock: what its commit reads (its piers:
        pier_sites samples the ground under them; TunnelProfiles: nothing). Handed to _commit."""
        spec, xy, z, _lon = part
        # (its ground roads and railways: the chain's ground also holds its cells' height limits, ("lim", cell), which
        # are no lines: pier_sites raised on them and the bridge lost every pier, the Bowker Overpass 2026-11-14)
        lines = [ln for gk, v in (ground or {}).items() if gk[1] in ("g", "r") for ln in v]
        try:
            return pier_sites(np.asarray(xy, np.float64), np.asarray(z, np.float64), spec.width,
                              self._ground, lines, self._wet_at, self.__dict__.get("depth", {}).get(k))
        except Exception as ex:             # no piers rather than no bridge
            log.debug("piers of %s: %s: %s", k, type(ex).__name__, ex)
            return []

    def _commit(self, k, ground=None, pre=None):
        """Under self.lock: part k's solve was kept: its piers (pre: _precommit's; TunnelProfiles keeps its
        sections). Nothing is read here: the part's note is final when it is published."""
        self.piers[k] = pre if pre is not None else []

    def _wet_at(self, xy):
        if self.wet is None:
            return np.zeros(len(xy), bool)
        la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        return np.asarray(self.wet(la, lo), np.float64) > 0.5

    def _roads_near(self, xy):
        """The ground road lines (k, 2) of the map cells around the points xy (n, 2) (an anchor pier's site)."""
        la, lo, _ = self.frame.enu_to_geodetic(np.asarray(xy)[:, 0], np.asarray(xy)[:, 1], 0.0)
        out = []
        for key in {mapcells.cell_of(float(a), float(b)) for a, b in zip(la, lo)}:
            feats = self.cell_fn(key)
            if feats is None or len(feats) == 0:
                continue
            rs = road_specs(feats)
            for i in range(len(feats)):
                if rs[i] is not None:
                    for ring in ground_parts(feats, i):
                        e, n = mapgeom.enu_xy(feats, self.frame, ring)
                        out.append(np.stack([e, n], axis=1))
        return out

    def _waterways(self, comp, pool):
        """[((fid, "w"), [xy (k, 2)], half width m)] of the mapped waterways (OSM waterway=river / stream / canal /
        drain, not in a tunnel or culvert: roadshape.WATERWAYS) in the cells within roadshape.NEAR_M of the chain's
        decks, this frame (roadshape's skew: the line a deck end may be the abutment of). Each cell's read once; a cell
        that cannot be read: none from it, the build not kept (revisit.fault)."""
        if self.water_fn is None or not comp:
            return []
        import genground
        import revisit
        pts = np.concatenate([np.asarray(pool[k][1], np.float64)[:, :2] for k in comp])
        lo, hi = pts.min(0) - roadshape.NEAR_M, pts.max(0) + roadshape.NEAR_M
        la, lon, _ = self.frame.enu_to_geodetic(np.array([lo[0], hi[0]]), np.array([lo[1], hi[1]]), np.zeros(2))
        keys = mapcells.cells_for_bbox(float(la.min()), float(lon.min()), float(la.max()), float(lon.max()))
        memo = self.__dict__.setdefault("_wlines", {})
        out = []
        for key in sorted(keys, key=str):
            with self.lock:
                got = memo.get(str(key))
            if got is None:
                got = []
                try:
                    with revisit.scope() as read:
                        f = self.water_fn(key)
                        if f is not None and len(f):
                            xy = None
                            for i in np.flatnonzero(np.asarray(f.kind) == 2):
                                tags = genground._tags(f, i)
                                if tags.get("tunnel") or str(tags.get("location") or "") == "underground":
                                    continue
                                way = str(tags.get("waterway") or genground._attr(f, "class", i) or "")
                                if way not in roadshape.WATERWAYS:
                                    continue
                                w = genground._width(tags.get("width"))
                                hw = w / 2 if w else genground.WATERWAY_HALF.get(way, 1.5)
                                if xy is None:
                                    xy = f.xy_in(self.frame)
                                rings = [np.asarray(r, np.float64)[:, :2] for part in f.parts(i, xy) for r in part
                                         if len(r) >= 2]
                                if rings:
                                    got.append(((str(f.ids[i]), "w"), rings, float(hw)))
                    if read.complete:
                        with self.lock:
                            memo[str(key)] = got
                except Exception as ex:     # (no waterways from it rather than no deck: not kept)
                    log.debug("waterways: %s: %s", type(ex).__name__, ex)
                    revisit.fault()
                    got = []
            for k, rings, hw in got:
                keep = [r for r in rings if not ((r.max(0) < lo).any() or (r.min(0) > hi).any())]
                if keep:
                    out.append((k, keep, hw))
        return out

    def _structure(self, chain, infra_out=None):
        """The truss beams of a solved chain [(xy, z, width)] and the piers under its ends (bridgetypes); ([], []) for a
        plain deck. infra_out (a list): the infrastructure Features read are added to it (structures.shadow's bridge
        outlines: no read of its own)."""
        import bridgetypes
        try:
            infra = []
            if self.infra_fn is not None:
                pts = np.concatenate([np.asarray(xy, np.float64) for xy, _, _ in chain])
                la, lo, _ = self.frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
                infra = [self.infra_fn(k) for k in mapcells.cells_for_points(la, lo)]
                if infra_out is not None:
                    infra_out.extend(infra)
            wet = self._wet_at if self.wet is not None else None
            beams, piers = [], []
            pylons = None
            for info in bridgetypes.chain_structures(self.frame, chain, wet, infra):
                if pylons is None and info.get("type") in (bridgetypes.NBI_SUSPENSION, bridgetypes.NBI_STAYED):
                    pylons = bridgetypes.pylon_sites(self.frame, infra, self._ground) if infra else []
                b, p = bridgetypes.structure_members(chain, info, self._ground, wet, road_lines=self._roads_near,
                                                     pylons=pylons or ())
                beams += b
                piers += p
            return beams, piers
        except Exception as ex:             # a plain deck rather than no bridge
            log.debug("bridge structure: %s: %s", type(ex).__name__, ex)
            return [], []

    def beams_in(self, box):
        """The truss beams (p, q, w, h) of the chains solved so far whose middle lies in box (each in one tile)."""
        x0, y0, x1, y1 = box
        with self.lock:
            allb = [b for v in self.trusses.values() for b in v]
        return [b for b in allb if box_owns(box, (b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2)]

    def piers_in(self, box):
        """The piers (pier_sites) of the parts solved so far standing in box (x0, y0, x1, y1): x0 <= x < x1, y0 <= y
        < y1 (each in one tile)."""
        x0, y0, x1, y1 = box
        with self.lock:
            allp = [p for v in self.piers.values() for p in v]
        return [p for p in allp if box_owns(box, p[0], p[1])]

    @staticmethod
    def _part_id(key):
        return key[0]


def tunnel_sections(s, g, open_cover=None, full_cover=None, min_m=SECTION_MIN_M, cover_g=None, sides=None,
                    flags=None, portals=(True, True), net_buried=False):
    """A tunnel's road level and its sections from the ground over it (g at arc lengths s): (floor, kinds). floor: the
    lower convex hull of (s, g), the road's level under the covered parts and the ground where it lies open; kinds per
    sample: 0 open road, 1 a low arch, 2 a full tunnel (a run with TUNNEL_OPEN_COVER over the floor, full where it
    reaches TUNNEL_COVER; runs and gaps shorter than min_m merged away). One long 'tunnel' in the map can be a sunken
    road with arches and a rock tunnel along it (Central Park's 79th Street Transverse, 683 m: one tube, 2026-10-17).
    cover_g: the ground the cover is read on where it is not g (g's ends pinned to a joint's floor: _chain_pins).
    sides: (left, right) ground beside it (tunnel_side_ground): the floor buried under flat ground (BURY_*,
    earthfast.tunnel_sections_buried); flags (a dict): flags["buried"] set when it was (its portals then stand where
    the ramps reach BURY_OPEN_M: portal_cover is not for it); portals: (start, end) is a portal the ramps climb to (not a
    joint or a cell's clip inside the tunnel); net_buried: the part's network was buried (_chain_pins): a part of it
    joined inside is buried too (the ramp up from the buried floor). The Rust kernel (fast). Pure."""
    s = np.ascontiguousarray(s, np.float64)
    g = np.ascontiguousarray(g, np.float64)
    oc = TUNNEL_OPEN_COVER if open_cover is None else open_cover
    fc = TUNNEL_COVER if full_cover is None else full_cover
    step = float(np.median(np.diff(s))) if len(s) > 1 else 1.0
    min_n = max(1, int(math.ceil(min_m / max(step, 1e-6))))
    import fast
    if sides is not None and BURY_ON:
        fast.require(248, "tunnel_sections_buried")
        gc = g if cover_g is None else np.ascontiguousarray(cover_g, np.float64)
        f, k, buried = fast._ef.tunnel_sections_buried(
            s, g, gc, np.ascontiguousarray(sides[0], np.float64), np.ascontiguousarray(sides[1], np.float64),
            np.asarray([oc, fc, BURY_NEED_M, BURY_GRADE, BURY_FLAT_M, BURY_RUN_M, GAP_CLOSE_M,
                        GAP_TRENCH_M, BURY_OPEN_M, float(portals[0]), float(portals[1]),
                        float(bool(net_buried) and not all(portals))], np.float64), int(min_n))
        if flags is not None:
            flags["buried"] = bool(buried)
        return _short_piece(s, gc, np.asarray(f), np.array(k, np.int64), oc, fc, cover_g is not None)
    if cover_g is None:
        fast.require(28, "tunnel_sections")
        f, k = fast._ef.tunnel_sections(s, g, float(oc), float(fc), int(min_n))
        return _shallow_full_low(s, g, np.asarray(f), np.asarray(k))
    fast.require(248, "tunnel_sections_cover")
    cover_g = np.ascontiguousarray(cover_g, np.float64)
    f, k = fast._ef.tunnel_sections_cover(s, g, cover_g, float(oc), float(fc), int(min_n))
    return _short_piece(s, cover_g, np.asarray(f), np.array(k, np.int64), oc, fc, True)


def _short_piece(s, gc, f, k, oc, fc, pinned):
    """_shallow_full_low, a pinned piece (a part of a tunnel network: pinned) shorter than the shortest section with
    all of it under the hill covered: a stretch of the tube, not an open road on the hill's top (Tromsø's roundabouts
    inside the mountain come as 2-30 m pieces). Pure."""
    cv = gc - f
    if pinned and len(k) and not k.any() and (cv >= oc).all():
        k[:] = 2 if (cv >= fc).any() else 1
    return _shallow_full_low(s, gc, f, k)


def _ground_lines_near(xy, ground):
    """The ground roads' lines of ground ({(fid, "g"): [lines]}) with an end within CHAIN_END_M of the line xy's box,
    in the keys' order. Their ends are tested all at once: line by line, six small numpy calls each, a chain's 4,690
    lines made this 17 % of a road tile in central Sydney (171 calls, 2026-11-15). Pure."""
    lines = [np.asarray(ln, np.float64).reshape(-1, 2) for gk, lns in sorted((ground or {}).items()) if gk[1] == "g"
             for ln in lns if len(ln) >= 2]
    if not lines:
        return lines
    lo, hi = xy.min(axis=0) - CHAIN_END_M, xy.max(axis=0) + CHAIN_END_M
    ends = np.empty((len(lines), 2, 2), np.float64)
    for k, ln in enumerate(lines):
        ends[k, 0], ends[k, 1] = ln[0], ln[-1]
    near = ((ends >= lo) & (ends <= hi)).all(axis=2).any(axis=1)
    return [ln for ln, keep in zip(lines, near.tolist()) if keep]


def tunnel_side_ground(xy, s, g, spec, gfn, ground=None):
    """(left, right): the ground beside a tunnel line xy (k, 2; arc s, the ground over it g) as the burial reads it
    (tunnel_sections' sides), or None: not a road buried under flat ground (BURY_CLASSES, BURY_ON). Read with gfn(points
    (m, 2)) BURY_SIDE_M past the carriageway's edges and BURY_SIDE_N times every BURY_SIDE_STEP_M on: the nearest
    read's, or where both sides show a wall the trench's top (earthfast.tunnel_side_ground: a tunnel in a trench the
    ground shows is not under flat ground, however wide the trench). ground ({(fid, "g"): [lines]}, the chain's): where
    a road on the ground ends on the line, and while it runs beside it (BURY_SIDE_M past the carriageway's edge: a
    slip road joining, or forking off at the portal), the tunnel's road is at the ground (marked on both sides: no
    burial there, the ramps start past it). Pure given gfn."""
    if not BURY_ON or spec is None or spec.cls not in BURY_CLASSES or len(xy) < 2:
        return None
    import fast
    fast.require(256, "tunnel_side_ground")
    xy = np.asarray(xy, np.float64)[:, :2]
    d = np.gradient(xy, axis=0)
    d /= np.maximum(dnp.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None]
    nrm = np.c_[-d[:, 1], d[:, 0]]
    off = spec.width / 2 + BURY_SIDE_M + BURY_SIDE_STEP_M * np.arange(BURY_SIDE_N)
    step = nrm[:, None, :] * off[None, :, None]
    gl = np.asarray(gfn((xy[:, None, :] + step).reshape(-1, 2)), np.float64)
    gr = np.asarray(gfn((xy[:, None, :] - step).reshape(-1, 2)), np.float64)
    lines = _ground_lines_near(xy, ground)
    pts = np.concatenate(lines) if lines else np.zeros((0, 2))
    starts = np.r_[0, np.cumsum([len(ln) for ln in lines])].astype(np.int64)
    sl, sr = fast._ef.tunnel_side_ground(
        np.ascontiguousarray(g, np.float64), np.ascontiguousarray(gl), np.ascontiguousarray(gr), int(BURY_SIDE_N),
        np.ascontiguousarray(s, np.float64), float(BURY_WALL_M), float(GAP_TRENCH_M), float(BURY_TRENCH_JOIN_M),
        np.ascontiguousarray(xy.reshape(-1)), np.ascontiguousarray(pts.reshape(-1)), starts, float(CHAIN_END_M),
        float(spec.width / 2 + BURY_SIDE_M))
    return np.asarray(sl, np.float64), np.asarray(sr, np.float64)


def _shallow_full_low(s, g, floor, kinds):
    """kinds with each full-tunnel run (2) shorter than FULL_MIN_M and nowhere FULL_DEEP_M under the ground a low arch
    (1). Pure."""
    kinds = np.array(kinds, np.int64)
    i, n = 0, len(kinds)
    while i < n:
        if kinds[i] != 2:
            i += 1
            continue
        j = i
        while j + 1 < n and kinds[j + 1] == 2:
            j += 1
        if s[j] - s[i] < FULL_MIN_M and float(np.max(g[i:j + 1] - floor[i:j + 1])) < FULL_DEEP_M:
            kinds[i:j + 1] = 1
        i = j + 1
    return floor, kinds


class TunnelProfiles(BridgeProfiles):
    """Floor heights per tunnel part for one anchor frame, each chain (joined parts: a tunnel split over several
    segments) resolved once, as BridgeProfiles; each part cut into its sections (tunnel_sections): open roads
    (open_parts), low arches (heights) and full tunnels, each a part of its own (fid#k) with its own portals. Worker
    threads."""
    specs_of = staticmethod(lambda feats: tunnel_specs(feats))
    parts_of = staticmethod(lambda feats, i: tunnel_parts(feats, i))
    keys_of = staticmethod(lambda feats, i: part_keys(feats, i, "tunnel"))
    levels_of = staticmethod(lambda feats, i: [-1.0] * len(tunnel_parts(feats, i)))
    END_JOINS = False
    STRUCTURES = False
    READS_LIMITS = False                        # (no clearance over a road to hold)
    CANON_LOAD = False                          # (its ground made canonical in _resolve; its parts' order as before)

    def _structure(self, chain):                # (no truss over a tunnel)
        return [], []

    wet = None      # wet(lat, lon) -> water depth (m): identify chains needing a constrained wet profile and finite
                    # client water columns. Unsupported wet chains stay excluded; earthd/blockworker set the sources.
    open = None
    water = None    # water(lat, lon) -> (depth, surface level): required for supported underwater profiles
    raw = None      # raw(lat, lon) -> the ground without the roads' grading (the cover over a tunnel is read on it)
    stage = None    # (t1k) stage(lat, lon) -> the road stage's ground point by point (grading.roads_ground_points)
    ends = None     # ends(lat, lon) -> the graded ground (its portals' floor), else the profiles' elev. Both at one DEM
                    # zoom (grading.PROFILE_ZOOM) in every process: the terrain blocks and the road tiles are built in
                    # different processes at different zooms, and cut 97th Street's arch 15 m apart: its west mouth
                    # filled with ground behind the portal face (2026-10-17)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.open = set()           # sub-part fids that are open roads
        self.heights = {}           # sub-part fid -> a low arch's tube height
        self.ups = {}               # sub-part fid -> its portal faces' reach over the vault at its start and end
        self.sections = {}          # part fid -> [(i0, i1, kind)] (inclusive sample ranges, sharing their ends)
        self.caps = {}              # sub-part fid -> a low arch's stone top's depth at its start and end (None: the
                                    # full roadmesh.LOW_CAP_M), stopping short of a road over its mouth (_road_caps)
        self._hw = {}               # (fid, "g") -> half the carriageway of a ground road in `ground` (_load)
        self._gcls = {}             # ... and its class (_lanes_in_box: a public road's lane)
        self.mouths = {}            # sub-part fid -> (its start is a portal, its end is one): not where a low arch
                                    # meets a full tunnel inside the hill (no hole, no portal face there)
        self._tls = threading.local()   # a thread's solved sections, kept with its parts (_commit) or dropped
        self._drowned = {}          # part id (fid.j) -> its chain has a part under water (drowned)
        self._pins = {}             # part id -> (start, end) geodetic floor heights of its ends inside the hill
                                    # (_chain_pins; NaN at a portal)
        self._subsea = set()        # part ids whose underwater profile was solved successfully
        self._boxed = set()         # (t1j) ... those of them solved as one profile through their portals (subsea.
                                    # _one_profile) with a point off a pinned portal's side: the box's parts (subsea)
        self.approaches = {}        # (t1j, subsea.ONE_PROFILE) part id -> [(at the part's last point, lat, lon,
                                    # geodetic height, the road's own surface's: (n,) each, from the portal outward
                                    # along its approach road)]: the approach profiles solved with the floor
                                    # (grading._approach_profiles)
        self.holes = {}             # (T1, BNE_ROADSYS_TUNNELS) sub-part fid -> its holes' reach in from its start / end
                                    # portal (the road system's record, tunnelrec.py; 0: no portal there)

    @property
    def subsea(self):
        """The part ids of the underwater boxes (roads.UNDERWATER_BOX: their mouths' hand-over, their rows' tubes, their
        floors held at one): the underwater parts solved as one profile through their portals (t1j, _boxed). A part
        solved as before is none of them: it is built as before."""
        with self.lock:
            return frozenset(self._boxed)

    def _raw_ground(self, xy):
        la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        return self.frame.geodetic_to_enu(la, lo, np.asarray(self.raw(la, lo), np.float64))[2]

    def _resolve(self, start, pool, ground, loaded):
        """BridgeProfiles._resolve, and the same network whichever of its parts, from whichever cell, it was asked for:
        the map cell at every end of its parts read (a longer copy of a part clipped by the cell it was found in, a
        part only another cell holds, the roads mapped on from a portal), until none is new; `ground` then holds the
        ground roads of exactly those cells, the first copy of each in the cells' order. The road tiles, the terrain
        blocks and the grading each ask for a network from their own cell, and solved it with whatever cells that had
        brought: I-395's ramps under Washington pinned to different joints by the tunnel store and the grading, a 1.4 m
        step in the ground between them (2026-11-12)."""
        def end_cells(comp):
            cells = {}
            for k in comp:
                xy = np.asarray(pool[k][1], np.float64)
                la, lo, _ = self.frame.enu_to_geodetic(xy[[0, -1], 0], xy[[0, -1], 1], 0.0)
                for la_, lo_ in zip(np.asarray(la), np.asarray(lo)):
                    ck = mapcells.cell_of(float(la_), float(lo_))
                    cells.setdefault(str(ck), ck)
            return cells

        if TUNNEL_CANON:
            return self._resolve_canon(start, pool, ground, loaded)
        while True:
            comp = super()._resolve(start, pool, ground, loaded)
            # the parts as the network's own cells give them (each part's home copy, _canon_pool), whichever cell the
            # asker loaded first: copies of one part from different cells differ (each cell's tile quantises them, up
            # to 0.33 m on I-395), and Wacker Drive's network, asked from two cells by two threads, was solved from
            # different copies and published by whichever finished first (two builds' tunnel meshes 1.5e-5 m apart,
            # 2026-11-25). Until its cells settle (a copy's ends can lie in other cells).
            cells = end_cells(comp)
            for _ in range(4):
                if not self._canon_pool(pool, [c for c in cells if c in loaded]):
                    break
                comp = BridgeProfiles._resolve(self, start, pool, ground, loaded, grow=False)
                cells = end_cells(comp)
            new = [cells[c] for c in sorted(cells) if c not in loaded]
            if not new or len(loaded) >= CHAIN_CELLS:
                break
            for ck in new:
                if len(loaded) < CHAIN_CELLS:
                    loaded.add(str(ck))
                    self._load(ck, pool, ground)
        canon = {}
        for c in sorted(cells):
            if c in loaded:
                for gk, lines in self._cell_entries(cells[c])[1]:
                    canon.setdefault(gk, lines)
        ground.clear()
        ground.update(canon)
        # (the cells this network was read from, for its solve in this thread: subsea._final tells a bore whose
        # continuation is in a cell not read from one the map simply ends)
        self._tls.read = frozenset(loaded)
        return comp

    def _canon_key(self, key):
        # (its own lock, never held while another is taken: callers hold self.lock, grading's _tunnel_sections)
        with _ALIAS_LOCK:
            return self.__dict__.get("_alias", {}).get(key, key)

    def _alias_of(self, comp):
        with _ALIAS_LOCK:
            return {k: v for k, v in self.__dict__.get("_alias", {}).items() if v in comp}

    def _cell_cands(self, cells):
        """[(key, value, rank)] of every tunnel part copy the cells (keys, in their order) give: rank (home copy, length
        in mm, map vertices) as _canon_pool's."""
        out = []
        for c in cells:
            z, x, y = (int(v) for v in c.split("/"))
            for k, v in self._cell_entries(mapcells.CellKey(z, x, y))[0]:
                xy = np.asarray(v[1], np.float64)
                la, lo, _ = self.frame.enu_to_geodetic(xy[:1, 0], xy[:1, 1], 0.0)
                home = str(mapcells.cell_of(float(np.asarray(la)[0]), float(np.asarray(lo)[0]))) == c
                ln = int(round(math.fsum(dnp.hypot(*np.diff(xy[:, :2], axis=0).T).tolist()) * 1000.0)) \
                    if len(xy) > 1 else 0
                out.append((k, v, (int(home), ln, int(v[4]))))
        return out

    def _merged_pool(self, cells, extra=None):
        """(pool, alias) from the cells (keys, sorted): every piece once under its representative copy's key (a cell's
        copy, the home copy, the longest, the most map vertices, the least key, the first cell's: earthfast
        tunnel_copy_groups over every copy of every cell, a piece's copies under different keys one group), alias
        {each copy's key: its piece's key}. extra: (key, value) of a copy no cell may give (the asked part's own),
        placed among them but never a representative over a cell's copy."""
        import fast
        fast.require(667, "tunnel_copy_groups")
        cands = [(k, v, (1,) + r) for k, v, r in self._cell_cands(cells)]
        if extra is not None:
            cands.append((extra[0], extra[1], (0, 0, 0, 0)))
        # (best first; then the key; then the cells' order: sorted is stable)
        order = sorted(range(len(cands)), key=lambda i: (tuple(-x for x in cands[i][2]), str(cands[i][0])))
        cands = [cands[i] for i in order]
        if not cands:
            return {}, {}
        fids = {}
        fid = np.asarray([fids.setdefault(str(c[0][0]), len(fids)) for c in cands], np.int64)
        lines = [np.ascontiguousarray(np.asarray(c[1][1], np.float64)[:, :2]) for c in cands]
        starts = np.r_[0, np.cumsum([len(ln) for ln in lines])].astype(np.int64)
        xy = np.ascontiguousarray(np.concatenate(lines).reshape(-1))
        rep = np.asarray(fast._ef.tunnel_copy_groups(fid, starts, xy, float(TUNNEL_COPY_TOL_M),
                                                     float(TUNNEL_COPY_SHARE)), np.int64)
        pool, alias = {}, {}
        for i, c in enumerate(cands):
            r = cands[int(rep[i])]
            pool.setdefault(r[0], r[1])
            alias.setdefault(c[0], r[0])
        return {k: pool[k] for k in sorted(pool, key=str)}, alias

    def _need_cells(self, comp, pool):
        """The cells (str: CellKey) a network's parts lie in and those within TUNNEL_HALO_M of them (a part beside or
        crossing one of them is read whichever cell asked)."""
        pts = []
        for k in sorted(comp, key=str):
            xy = np.asarray(pool[k][1], np.float64)[:, :2]
            pts.append(xy)
            for dx, dy in ((TUNNEL_HALO_M, 0.0), (-TUNNEL_HALO_M, 0.0), (0.0, TUNNEL_HALO_M), (0.0, -TUNNEL_HALO_M)):
                pts.append(xy + np.array([dx, dy]))
        if not pts:
            return {}
        if UNDERWATER_BOX and self.wet is not None and self._chain_wet(comp, pool):
            # (t1j, subsea.ONE_PROFILE: an underwater network's approaches are in its profile: the cells its parts'
            # ends' approach roads can run into, whichever cell asked)
            import subsea
            r = subsea.APPROACH_M + TUNNEL_HALO_M
            d = r * 0.7071067811865476
            for k in sorted(comp, key=str):
                xy = np.asarray(pool[k][1], np.float64)[:, :2]
                if len(xy) < 2:
                    continue
                e = xy[[0, -1]]
                for dx, dy in ((r, 0.0), (-r, 0.0), (0.0, r), (0.0, -r), (d, d), (d, -d), (-d, d), (-d, -d)):
                    pts.append(e + np.array([dx, dy]))
        allp = np.concatenate(pts)
        la, lo, _ = self.frame.enu_to_geodetic(allp[:, 0], allp[:, 1], 0.0)
        return {str(c): c for c in mapcells.cells_of(np.asarray(la), np.asarray(lo))}

    def _resolve_canon(self, start, pool, ground, loaded):
        """(BNE_ROADSYS=surface, TUNNEL_CANON) _resolve as a fixpoint of the network's own cells: the pool read from
        exactly the cells its parts lie in and their halo (TUNNEL_HALO_M), in their keys' order, every piece once
        (_merged_pool: its copies from several cells, keyed apart by their extents, one part), the network the
        component of the asked piece in it; then its cells again, until they are the network's own. Whichever part,
        from whichever cell's copy, asks: the same cells, parts, keys and ground (I-395's 81bf71fa: 2, 6 or 16 parts
        by the asking cell, one piece twice under two keys, round 5, 2026-11-26). The asked copy's key goes to its
        piece's (alias, _canon_key). Over TUNNEL_CANON_CELLS cells: the first of them in their keys' order."""
        orig = (start, pool[start])
        want = {str(c) for c in loaded}
        comp, alias, s = [], {}, start
        for _ in range(TUNNEL_CANON_PASSES):
            cells = sorted(want)
            pool_, alias = self._merged_pool(cells, extra=orig)
            s = alias.get(start, start)
            pool.clear()
            pool.update(pool_)
            ground.clear()
            for c in cells:
                z, x, y = (int(v) for v in c.split("/"))
                self._load(mapcells.CellKey(z, x, y), {}, ground)
            comp = BridgeProfiles._resolve(self, s, pool, ground, set(cells), grow=False)
            got = set(self._need_cells(comp, pool))
            if len(got) > TUNNEL_CANON_CELLS:
                got = set(sorted(got)[:TUNNEL_CANON_CELLS])
            if got == want:
                break
            want = got
        with _ALIAS_LOCK:
            table = self.__dict__.setdefault("_alias", {})
            for k, v in sorted(alias.items(), key=lambda kv: str(kv[0])):
                if v in comp and k != v:
                    table.setdefault(k, v)
        loaded.clear()
        loaded.update(want)
        self._tls.read = frozenset(want)
        return comp

    def _canon_pool(self, pool, cells):
        """pool again from these cells (keys): each part's home copy (the copy of the cell its start lies in), else
        the longest line, then the most map vertices, then the first cell's in key order; a part none of them gives
        is kept as it was. True when a part changed."""
        old = dict(pool)
        pool.clear()
        best = {}
        for c in sorted(cells):
            z, x, y = (int(v) for v in c.split("/"))
            for k, v in self._cell_entries(mapcells.CellKey(z, x, y))[0]:
                xy = np.asarray(v[1], np.float64)
                # (the home copy: the cell's own copy of a part that starts in it, as roads.home_copy takes a feature's;
                # then the longest line, in mm; then the most map vertices; then the first cell's)
                la, lo, _ = self.frame.enu_to_geodetic(xy[:1, 0], xy[:1, 1], 0.0)
                home = str(mapcells.cell_of(float(np.asarray(la)[0]), float(np.asarray(lo)[0]))) == c
                rank = (home, int(round(math.fsum(dnp.hypot(*np.diff(xy[:, :2], axis=0).T).tolist()) * 1000.0))
                        if len(xy) > 1 else 0, v[4])
                got = best.get(k)
                if got is None or rank > got[0]:
                    best[k] = (rank, v)
        for k in sorted(best, key=str):
            pool[k] = best[k][1]
        for k in sorted(set(old) - set(pool), key=str):
            pool[k] = old[k]
        def same(a, b):
            return a is b or (a is not None and a[4] == b[4] and a[0] == b[0] and np.array_equal(a[1], b[1]))
        return not all(same(old.get(k), v) for k, v in pool.items())

    @staticmethod
    def _part_id(key):
        # one feature can come as several parts (clipped differently in the map cells around: 97th Street's arch as
        # 45 m and 30 m pieces, the shorter one's sections cut the longer one's terrain 15 m short, 2026-10-17)
        return f"{key[0]}.{key[1]}"

    def _precommit(self, k, part, ground=None):
        return None                 # (a tunnel part has no piers: its sections were staged by its solve)

    def _commit(self, k, ground=None, pre=None):
        staged = getattr(self._tls, "staged", {}).pop(k, None)
        if staged is None:
            return
        pid = self._part_id(k)
        secs, subs, underwater = staged[:3]
        for n, h in (staged[3] if len(staged) > 3 else {}).items():
            self.holes[f"{pid}#{n}"] = h
        if underwater:
            self._subsea.add(pid)
        if len(staged) > 4 and staged[4]:
            self.approaches[pid] = staged[4]
        if len(staged) > 5 and staged[5]:
            self._boxed.add(pid)
        self.sections[pid] = secs
        for n, (kind, th, ups, mouths, caps) in subs.items():
            sub = f"{pid}#{n}"
            if kind == 0:
                self.open.add(sub)
                continue
            if kind == 1 or th < TUNNEL_FULL_H - 0.05:
                self.heights[sub] = th
            self.ups[sub] = ups
            self.mouths[sub] = mouths
            if caps is not None:
                self.caps[sub] = caps

    def _mark_drowned(self, comp, pool):
        """Mark every part of the chain comp drowned when one of its parts is under water for more than
        TUNNEL_WET_SHARE of its points: unsupported underwater tunnels must be left out whole. Overture splits one into pieces (the
        Burnley Tunnel, Melbourne: the piece under the Yarra was left out, the dry piece from Batman Avenue to the
        bank was built, an open trench across the avenue with its mouth at the river; GitHub #128)."""
        if self.wet is None:
            return
        wet = self._chain_wet(comp, pool)
        with self.lock:
            for k in comp:
                self._drowned[self._part_id(k)] = wet

    def _chain_wet(self, comp, pool):
        """_mark_drowned's test (pure, nothing marked): is a part of the chain comp under water?"""
        wet = False
        gfn = self._raw_ground if self.raw is not None else self._ground
        low = None                      # (the lowest ground at the parts' ends: the lower portal's)
        for k in comp:
            xy = np.asarray(pool[k][1], np.float64)
            if len(xy) >= 2:
                ge = np.asarray(gfn(xy[[0, -1]]), np.float64)
                if np.isfinite(ge).any():
                    low = float(np.nanmin(ge)) if low is None else min(low, float(np.nanmin(ge)))
        for k in comp:
            xy = np.asarray(pool[k][1], np.float64)
            if len(xy) < 2:
                continue
            la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            w = np.asarray(self.wet(la, lo), np.float64) > 0.5
            if w.any() and low is not None:
                # (water far above the portals is a mountain lake over a deep tunnel, not a river over a shallow one:
                # one pond 900 m over the Gotthard road tunnel left all 17 km of it out, 2026-10-28)
                g = np.asarray(gfn(xy), np.float64)
                w &= ~(g - low > TUNNEL_WET_COVER_M)
            if w.mean() > TUNNEL_WET_SHARE or wet_run_inside(xy, w) >= TUNNEL_WET_RUN_M:
                wet = True
                break
        return wet

    def drowned(self, key, ring):
        """Is tunnel part key (fid, j) (ring: its lon/lat points) in a chain with a part under water
        (_mark_drowned)? The grader asks the same (grading.Grader._tunnel_sections), so the ground under a left-out
        tunnel is not cut for it either."""
        pid = self._part_id(self._canon_key(key))
        with self.lock:
            got = self._drowned.get(pid)
        if got is not None or self.wet is None:
            return bool(got)
        pool, ground, loaded = {}, {}, set()
        for p in (ring[0], ring[-1]):
            ck = mapcells.cell_of(float(p[1]), float(p[0]))
            if str(ck) not in loaded:
                loaded.add(str(ck))
                self._load(ck, pool, ground)
        if key not in pool:
            return False
        self._mark_drowned(self._resolve(key, pool, ground, loaded), pool)
        pid = self._part_id(self._canon_key(key))     # (a copy merged into another key: that key's mark)
        with self.lock:
            return bool(self._drowned.get(pid))

    def feature_legacy(self, feat, lat, lon):
        """(T1, BNE_ROADSYS_TUNNELS) Is a tunnel part of the road system's map feature feat (roadsys.feature) in the
        cell of (lat, lon) in a chain the record does not build: under water (drowned: left on this store's solve until
        T3) or a record fallback (a short or failed square, an unmatched vertex: tunnelrec.builds, the solve's own
        test)? The grading takes the profile squares' terrain targets round such a tunnel as they were without the
        record (roadsys.pins_near legacy): the record's portal digs are for the floors it builds.
        (T1 r5) Only the tunnel at (lat, lon) (the range's end nearest the asking line, roadsys tunnel_lines): the
        feature's tunnel parts within LEGACY_PIECE_M of the nearest one to it. A feature can be several tunnels: I-395's
        motorway (81bf71fa) is three covers in its trench, the southern one part of the 3rd Street Tunnel's network (a
        fallback: its whole-tunnel parts are not in the road system), the northern one a record-built network whose
        mouth then lost its dig (round 4: CS 20 -> 42)."""
        import revisit
        import roadsys
        import tunnelrec
        ck = mapcells.cell_of(float(lat), float(lon))
        mk = (feat, round(float(lat), 9), round(float(lon), 9))
        with self.lock:
            got = self.__dict__.setdefault("_feat_legacy", {}).get(mk)
        if got is not None:
            return got
        with revisit.scope() as b:
            pool, ground = {}, {}
            self._load(ck, pool, ground)
            legacy = False
            e, n, _u = self.frame.geodetic_to_enu(np.array([float(lat)]), np.array([float(lon)]), 0.0)
            q = np.array([float(np.asarray(e)[0]), float(np.asarray(n)[0])])
            cand = [(_seg_dist_min(np.ascontiguousarray(np.asarray(pool[k][1], np.float64)[:, :2]), q), k) for k in sorted(pool, key=str)
                    if roadsys.feature(k[0]) == feat and len(pool[k][1]) >= 2]
            dmin = min((d for d, _k in cand), default=float("inf"))
            for d, key in cand:
                if d > dmin + LEGACY_PIECE_M:
                    continue
                pool, ground = {}, {}           # (each piece's network from the asking cell alone, as a solve reads it)
                self._load(ck, pool, ground)
                comp = self._resolve(key, pool, ground, {str(ck)})
                # (the chain's own wet test, pure: never the parts' marks, which a solve's underwater membership
                # rewrites; then the record's own fallback test)
                if (self.wet is not None and self._chain_wet(comp, pool)) or not tunnelrec.builds(self, comp, pool):
                    legacy = True
                    break
        if b.complete:
            with self.lock:
                self._feat_legacy[mk] = legacy
        else:
            revisit.fault(here=True)    # (a short read: the answer is this query's alone, never kept)
        return legacy

    def _chain_pins(self, comp, pool, ground):
        """{key: (start, end)}: the floor height (this frame's z, NaN at a portal) at each end of the chain comp's parts
        where the tunnel goes on inside the hill: a joint with another part of it, or a closed end
        (earthfast.tunnel_chain_nodes over the whole network, on the raw ground alone, so every process gets the
        same). A part's ends at the ground were joints too: a tunnel split anywhere climbed out of the hill to the
        split (GitHub #1160 #1161; Tromsø's roundabouts inside the mountain drawn on its top, GitHub #490 too). Also
        kept as geodetic heights per part (part_pins: the grading's). Nothing for a part alone (CHAIN_PINS off: none)."""
        keys = [k for k in sorted(comp) if len(pool[k][1]) >= 2]
        out = {}
        if not CHAIN_PINS:
            return out
        if len(keys) < 2:
            return out
        import fast
        fast.require(248, "tunnel_chain_nodes")
        gfn = self._raw_ground if self.raw is not None else self._ground
        nk = _EndJoin(CHAIN_JOIN_M)     # (wider than the chain's own 0.5 m: Tromsø's roundabout pieces end ~1 m apart)
        ea, eb, starts, ss, gs, ends_xy = [], [], [0], [], [], {}
        sls, srs = [], []
        for k in keys:
            xy = np.asarray(pool[k][1], np.float64)[:, :2]
            a, b = nk(xy[0]), nk(xy[-1])
            ends_xy.setdefault(a, xy[0])
            ends_xy.setdefault(b, xy[-1])
            ea.append(a)
            eb.append(b)
            ss.append(np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))])
            gs.append(np.asarray(gfn(xy), np.float64))
            sd = tunnel_side_ground(xy, ss[-1], gs[-1], pool[k][0], gfn, ground)
            sls.append(sd[0] if sd is not None else np.full(len(xy), np.nan))
            srs.append(sd[1] if sd is not None else np.full(len(xy), np.nan))
            starts.append(starts[-1] + len(xy))
        n = nk.n
        deg = np.zeros(n, np.int64)
        for a, b in zip(ea, eb):
            deg[a] += 1
            deg[b] += 1
        # a portal: a ground road (or the tunnel's own road) goes on from the node; the other single ends are free. A
        # road's end at the node (CHAIN_PORTAL_M: one mapped on from it), or a road running on in line through it (a
        # tunnel carried past its mapped end, _clear_portals); not a street over the hill that only passes near it
        # (Porte Maillot's streets over its underground junctions held them at the surface)
        own = {k[0] for k in keys}
        # (the map cells of every node read for the roads mapped on from it: the chain was gathered from whichever
        # cells the asking tile or cell loaded first, and a grading cell missing a portal's approach pinned that portal
        # inside the hill where the road tiles' store had it a portal: I-395's ramps under Washington)
        ground = dict(ground or {})
        nla, nlo, _ = self.frame.enu_to_geodetic(np.asarray([ends_xy[q][0] for q in range(n)], np.float64),
                                                 np.asarray([ends_xy[q][1] for q in range(n)], np.float64), 0.0)
        done = set()
        for la_, lo_ in zip(np.asarray(nla), np.asarray(nlo)):
            ck = mapcells.cell_of(float(la_), float(lo_))
            if str(ck) not in done:
                done.add(str(ck))
                try:
                    self._load(ck, {}, ground)
                except Exception as e:      # (a cell not at hand: the roads already read)
                    log.debug("tunnel chain approach cell %s: %s: %s", ck, type(e).__name__, e)
        tang, last = {}, {}
        for k, a_, b_ in zip(keys, ea, eb):
            xy = np.asarray(pool[k][1], np.float64)[:, :2]
            for nd, p0, p1, tail in ((a_, xy[0], xy[min(1, len(xy) - 1)], xy[:PORTAL_TAIL_N]),
                                     (b_, xy[-1], xy[max(len(xy) - 2, 0)], xy[-PORTAL_TAIL_N:])):
                d = p0 - p1
                tang.setdefault(nd, d / max(float(dnp.hypot(*d)), 1e-9))
                last.setdefault(nd, tail)
        nodes_xy = np.asarray([ends_xy[q] for q in range(n)], np.float64)
        approach = np.zeros(n, bool)
        for gk, lns in (ground or {}).items():
            for ln in lns:
                ln = np.asarray(ln, np.float64).reshape(-1, 2)
                if len(ln) < 2:
                    continue
                de = np.minimum(dnp.hypot(*(nodes_xy - ln[0]).T), dnp.hypot(*(nodes_xy - ln[-1]).T))
                approach |= de < (CHAIN_PORTAL_M if gk[0] in own else CHAIN_END_M)
                near = _seg_dist(nodes_xy, ln[:-1], ln[1:])
                seg = near.argmin(axis=1)
                hit = near[np.arange(n), seg] < CHAIN_END_M
                for q in np.flatnonzero(hit & ~approach):
                    v = ln[seg[q] + 1] - ln[seg[q]]
                    v = v / max(float(dnp.hypot(*v)), 1e-9)
                    tail = last.get(q)
                    if q not in tang or abs(float(dnp.dot(v, tang[q]))) <= CHAIN_INLINE_COS or tail is None or \
                            len(tail) < 2:
                        continue
                    # (and the road's own end on the tunnel's last metres: the map's portal it was carried past)
                    if _seg_dist(np.asarray([ln[0], ln[-1]]), tail[:-1], tail[1:]).min() < CHAIN_END_M:
                        approach[q] = True
        # every single end a portal too, as before: a portal onto a bridge has no ground road at it (Stuttgart's B14 at
        # the Heslacher tunnel was closed 43 m down in the hill as a dead end); a junction at a portal needs the road
        approach |= deg == 1
        # (a connected network with no road mapped on from any of its ends: every single end of it a portal, as before;
        # a chain also holds parts crossing it, not joined)
        root = list(range(n))

        def find(q):
            while root[q] != q:
                root[q] = root[root[q]]
                q = root[q]
            return q
        for a, b in zip(ea, eb):
            root[find(a)] = find(b)
        comps = np.asarray([find(q) for q in range(n)], np.int64)
        for c in np.unique(comps):
            m = comps == c
            if not approach[m].any():
                approach[m] = deg[m] == 1
        node_g = np.asarray(gfn(nodes_xy), np.float64)
        fixed = np.where(approach, node_g, np.nan)
        z = np.asarray(fast._ef.tunnel_chain_nodes(
            int(n), np.asarray(ea, np.int64), np.asarray(eb, np.int64), np.asarray(starts, np.int64),
            np.ascontiguousarray(np.concatenate(ss)), np.ascontiguousarray(np.concatenate(gs)),
            np.ascontiguousarray(np.concatenate(sls)), np.ascontiguousarray(np.concatenate(srs)),
            np.ascontiguousarray(fixed), float(TUNNEL_COVER),
            np.asarray([TUNNEL_OPEN_COVER, BURY_NEED_M, BURY_GRADE, BURY_FLAT_M, BURY_RUN_M]
                       if BURY_ON else [], np.float64)), np.float64)
        if BURY_ON:     # (the network was buried: the burial moved a joint off the hull's)
            z0 = np.asarray(fast._ef.tunnel_chain_nodes(
                int(n), np.asarray(ea, np.int64), np.asarray(eb, np.int64), np.asarray(starts, np.int64),
                np.ascontiguousarray(np.concatenate(ss)), np.ascontiguousarray(np.concatenate(gs)),
                np.ascontiguousarray(np.concatenate(sls)), np.ascontiguousarray(np.concatenate(srs)),
                np.ascontiguousarray(fixed), float(TUNNEL_COVER), np.zeros(0)), np.float64)
            both = np.isfinite(z) & np.isfinite(z0)
            if (np.abs(z - z0)[both] > 0.05).any():
                with self.lock:
                    self.__dict__.setdefault("_net_buried", set()).update(self._part_id(k) for k in keys)
        # pinned: a node inside (not a portal) the network solved; a free single end the kernel made a portal at its
        # ground keeps the part's own end (its graded ground)
        pin = np.isfinite(z) & ~approach & ~((deg == 1) & (np.abs(z - node_g) < 1e-6))
        _la, _lo, h = self.frame.enu_to_geodetic(nodes_xy[:, 0], nodes_xy[:, 1], np.where(pin, z, 0.0))
        h = np.where(pin, np.asarray(h, np.float64), np.nan)
        zz = np.where(pin, z, np.nan)
        geo = {}
        for k, a, b in zip(keys, ea, eb):
            out[k] = (float(zz[a]), float(zz[b]))
            geo[self._part_id(k)] = (float(h[a]), float(h[b]))
        with self.lock:
            self._pins.update(geo)
        return out

    def part_pins(self, key, ring):
        """(start, end) geodetic floor heights of tunnel part key's (fid, j) ends inside the hill (_chain_pins; NaN at a
        portal), ring its lon/lat points: the grading's (grading.Grader._tunnel_sections), which solves the same
        chains on the same raw ground."""
        pid = self._part_id(self._canon_key(key))
        with self.lock:
            got = self._pins.get(pid)
        if got is not None or not CHAIN_PINS:
            return got
        pool, ground, loaded = {}, {}, set()
        for p in (ring[0], ring[-1]):
            ck = mapcells.cell_of(float(p[1]), float(p[0]))
            if str(ck) not in loaded:
                loaded.add(str(ck))
                self._load(ck, pool, ground)
        if key not in pool:
            return None
        comp = self._resolve(key, pool, ground, loaded)
        self._chain_pins(comp, pool, ground)
        pid = self._part_id(self._canon_key(key))     # (a copy merged into another key: that key's pins)
        with self.lock:
            got = self._pins.get(pid)
            if got is None:
                got = self._pins[pid] = (float("nan"), float("nan"))
            return got

    def _ends_ground(self, xy):
        if self.ends is None:
            return self._ground(xy)
        la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        return self.frame.geodetic_to_enu(la, lo, np.asarray(self.ends(la, lo), np.float64))[2]

    def _solve(self, comp, pool, ground):
        """Per part: the floor (the hull of the ungraded ground, its ends at the roads' graded height at its portals,
        where the approaches arrive) and its sections; a low arch's tube under the thin part of the cover over its
        middle (a 20th percentile of the middle 60 %, less TUNNEL_SOIL_M; sized from the most, the ground came down
        into it and was cut away, a bare stone vault), a full tunnel's roadmesh.TUNNEL_H."""
        import roadmesh
        self._mark_drowned(comp, pool)
        gfn = self._raw_ground if self.raw is not None else self._ground
        out = []
        self._tls.staged = {}           # (committed by parts() right after, the rest dropped with the next solve)
        if roadsys.TUNNELS:
            # (T1, BNE_ROADSYS_TUNNELS: the road system's record decides the floor, sections, portals and holes of a dry
            # network; one under water stays on this solve until T3)
            import tunnelrec
            if any(self._drowned.get(self._part_id(k)) for k in comp):
                tunnelrec._count("wet")
            else:
                rec = tunnelrec.solve(self, comp, pool, ground)
                if rec is not None:
                    for k in comp:
                        got = rec.get(k)
                        if got is None:
                            out.append(np.full(len(pool[k][1]), np.nan))
                            continue
                        floor, secs, subs, holes = got
                        xy = np.asarray(pool[k][1], np.float64)
                        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy[:, :2], axis=0).T))]
                        floor = self._observed_floor(k, pool, xy, s, floor, secs, (False, False))
                        self._tls.staged[k] = (secs, subs, False, holes)
                        out.append(floor)
                    return out
                tunnelrec._count("fallback")
        underwater_floors, approaches, mid_joins, olds = {}, {}, set(), None
        appr_rows = []          # (t1k: the solved approaches in this frame, portal outward: _lanes_in_box)
        if any(self._drowned.get(self._part_id(k)) for k in comp):
            import subsea
            answer = subsea.profiles(self, comp, pool, ground)
            if answer is not None:
                underwater_floors, membership = answer[:2]
                appr_rows = [(np.asarray(xy_, np.float64)[:, :2], np.asarray(z_, np.float64), np.asarray(g_, np.float64))
                             for k_ in sorted((answer[2] if len(answer) > 2 else {}), key=str)
                             for _last, xy_, z_, g_ in answer[2][k_]]
                mid_joins = answer[3] if len(answer) > 3 else set()
                # (t1j: per part its points on a pinned portal's side; a network not solved as one profile: all of it)
                olds = answer[4] if len(answer) > 4 else None
                # (t1j: the solved approaches, per end part; as geodetic points: a store of another region's frame
                # takes them with the parts, _adopt_take)
                import geotiles
                for k_, rows in (answer[2] if len(answer) > 2 else {}).items():
                    approaches[k_] = [
                        (last,) + tuple(np.asarray(v, np.float64) for v in geotiles.world_to_geodetic(
                            self.frame, np.c_[np.asarray(xy_, np.float64)[:, :2], np.asarray(z_, np.float64)]))
                        + (np.asarray(geotiles.world_to_geodetic(
                            self.frame, np.c_[np.asarray(xy_, np.float64)[:, :2], np.asarray(g_, np.float64)])[2],
                            np.float64),)
                        for last, xy_, z_, g_ in rows]
                with self.lock:
                    for k, wet in membership.items():
                        self._drowned[self._part_id(k)] = wet
            elif self.water is not None:
                import revisit
                revisit.fault()     # incomplete/unsolved wet geometry must not enter persistent road/plan caches
        nk = _EndJoin()                 # (the parts' ends another part of the chain goes on from: no portal there)
        join = lambda k, p: subsea.node(p) if k in underwater_floors else nk(p)
        jends = {k: (join(k, np.asarray(pool[k][1])[0]), join(k, np.asarray(pool[k][1])[-1])) for k in comp
                 if len(pool[k][1]) >= 2}
        jdeg = {}
        for a, b in jends.values():
            jdeg[a] = jdeg.get(a, 0) + 1
            jdeg[b] = jdeg.get(b, 0) + 1
        dry = [k for k in comp if k not in underwater_floors]
        pins = self._chain_pins(dry, pool, ground) if len(dry) == len(comp) else {}
        # (UNDERWATER_BOX: the box only where the network was solved as one profile, subsea._one_profile)
        uw_box = UNDERWATER_BOX and olds is not None and not getattr(self._tls, "no_box", False)
        uw_pre = self._underwater_kinds(comp, pool, gfn, underwater_floors) if uw_box else {}
        for k in comp:
            xy = np.asarray(pool[k][1], np.float64)
            if len(xy) < 2:
                out.append(np.full(len(xy), np.nan))
                continue
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            g = uw_pre[k][0] if k in uw_pre else np.asarray(gfn(xy), np.float64)
            g_raw = g
            underwater = k in underwater_floors
            # (the graded ground only at the ends that are portals: a joint inside the hill takes the network's floor,
            # and asking for its ground planned the roads of its cell for nothing)
            at = [e for e in (0, 1) if underwater or not np.isfinite(pins.get(k, (np.nan, np.nan))[e])]
            ge = g[[0, -1]].copy()
            if at and not underwater:
                ge[at] = np.asarray(self._ends_ground(xy[[0, -1]][at]), np.float64)
            g = g.copy()
            g[0], g[-1] = ge[0], ge[-1]
            pinned = [False, False]
            race_cap = None             # (racedig: the height the vault's soil keeps under a racetrack over it)
            gc = None                   # (the ground the cover is read on, where g's ends are pinned)
            for e, pz in enumerate(pins.get(k, ())):
                if np.isfinite(pz):     # (a joint inside the hill: the network's floor there, no portal)
                    if gc is None:
                        gc = g.copy()
                    g[0 if e == 0 else -1] = pz
                    pinned[e] = True
            if underwater:
                floor = underwater_floors[k]
                la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.)
                d, level = self.water(la, lo)[:2]
                level = np.asarray(level, np.float64)
                lz = self.frame.geodetic_to_enu(la, lo, np.where(np.isfinite(level), level, 0.))[2]
                cover_ground = np.where(np.asarray(d) > .5, np.maximum(g, lz), g)
                if k in uw_pre:
                    kinds = uw_pre[k][1]        # (t1g: side-by-side bores' sections as one, _underwater_kinds)
                elif uw_box:
                    # (Revamped: never open for want of cover inside the mapped tunnel, the record's rule: the dry
                    # stretches to the water a box under the ground, earthfast tunnel_underwater_kinds)
                    import fast
                    fast.require(667, "tunnel_underwater_kinds")
                    kinds = np.asarray(fast._ef.tunnel_underwater_kinds(
                        np.ascontiguousarray(s, np.float64), np.ascontiguousarray(cover_ground - floor, np.float64),
                        float(TUNNEL_COVER - .02), float(UNDERWATER_FULL_MIN_M)), np.int64)
                else:
                    kinds = np.where(cover_ground - floor >= TUNNEL_COVER - .02, 2, 0)
                if uw_box and olds.get(k) is not None and np.asarray(olds[k], bool).any():
                    # (t1j: on a pinned portal's side the sections as without the box: open for want of cover)
                    kinds = np.where(np.asarray(olds[k], bool),
                                     np.where(cover_ground - floor >= TUNNEL_COVER - .02, 2, 0), np.asarray(kinds))
            else:
                sides = tunnel_side_ground(xy, s, g_raw, pool[k][0], gfn, ground)
                fl = {}
                floor, kinds = tunnel_sections(s, g, cover_g=gc, sides=sides, flags=fl,
                                               portals=(not pinned[0], not pinned[1]),
                                               net_buried=self._part_id(k) in self.__dict__.get("_net_buried", ()))
                if not fl.get("buried"):
                    kinds = portal_cover(kinds, (g if gc is None else gc) - floor, pool[k][0], s)
                kinds = self._cover_roads(xy, s, kinds, ground, (g if gc is None else gc) - floor)
                if racedig.ON:          # (under a racetrack: dug under its band, the track's surface kept)
                    dug = self._race_dig(pool[k][0], xy, s, floor, kinds, ground)
                    if dug is not None:
                        floor, kinds, race_cap = dug
            secs, i = [], 0
            while i < len(kinds):
                j = i
                while j + 1 < len(kinds) and kinds[j + 1] == kinds[i]:
                    j += 1
                secs.append((i, j, int(kinds[i])))
                i = j + 1
            # neighbouring sections share their end sample (no gap between a portal and the open road)
            secs = [(a if n == 0 else a - 1, b, kd) for n, (a, b, kd) in enumerate(secs)]
            if not underwater:
                floor = self._observed_floor(k, pool, xy, s, floor, secs,
                                             tuple(jdeg.get(e, 0) > 1 for e in jends.get(k, (None, None))))
            cover = (g if gc is None else gc) - floor
            log.debug("tunnel %s: sections %s over %.0f m", k, secs, s[-1])
            subs = {}
            for n, (a, b, kd) in enumerate(secs):
                if kd == 0:
                    subs[n] = (0, None, None, None, None)
                    continue
                th = roadmesh.TUNNEL_H
                low_h = MAJOR_LOW_H if pool[k][0] is not None and pool[k][0].cls in CONCRETE_WALL_CLASSES \
                    else TUNNEL_LOW_H         # (a motorway's box clears a truck, its top in a mound if need be)
                if underwater and uw_box:
                    # (t1j: every bore of an underwater box at the motorway's height: a link's or a service lane's
                    # bore beside the main bores is a member of their row, not a 3.4 m arch in it (the Burnley
                    # Tunnel's west portal: 1,600 lane cells short of clearance under its ramps' boxes))
                    low_h = MAJOR_LOW_H
                room = math.inf             # (t1k: the tallest tube the ground and the roads over it leave room for)
                if kd == 1:
                    c_ = cover[a:b + 1]
                    k0, k1 = int(len(c_) * 0.2), max(int(len(c_) * 0.8), int(len(c_) * 0.2) + 1)
                    base = float(np.percentile(c_[k0:k1], 20))
                    # nor over the thinnest cover along it (ARCH_SIZE_SKIP_M at its mouths aside, where the ground
                    # rises over it): the vault follows a sloping floor, and sized from the middle it rose out of the
                    # ground near a mouth, its stone top 2 m over the E6 beside it (an underpass in Norway, GitHub #2)
                    s_ = s[a:b + 1]
                    inner = (s_ >= s_[0] + ARCH_SIZE_SKIP_M) & (s_ <= s_[-1] - ARCH_SIZE_SKIP_M)
                    if inner.any():
                        base = min(base, float(c_[inner].min()))
                    th = float(np.clip(base - TUNNEL_SOIL_M, low_h, roadmesh.TUNNEL_H))
                    room = base - TUNNEL_SOIL_M
                room_cover = room
                if underwater and uw_box and kd == 1 and k in uw_pre:
                    # (t1k: the bores of an underwater row one clear height, their boxes' roofs flush: each sized from
                    # its own cover, the Burnley Tunnel's 5.94 m service-lane box stood 0.87 m over the motorway's
                    # 5.07 m beside it, its roof's edge a seam along the row, 8 of the west portal's 13 floor cracks)
                    th = low_h
                if BORE_FIT and s[b] - s[a] <= BORE_FIT_MAX_M:
                    # (the tube under a road or a railway crossing over it: no taller than the room under it allows; a
                    # section is one height, so only a short one: one road near the Gotthard tunnel's portal made all
                    # 17 km of it a low arch)
                    fit = self._bore_fit(xy[a:b + 1], s[a:b + 1], floor[a:b + 1], ground)
                    if fit is not None:
                        room = min(room, fit)
                    if fit is not None and fit < th:
                        th = float(max(fit, low_h))
                if race_cap is not None:    # (no vault through a racetrack's surface: racedig.MIN_TUBE_H at least)
                    th = racedig.tube_height(th, race_cap, floor, a, b)
                if MAPPED_RANGES() and not underwater and th < roadmesh.TUNNEL_H - 0.05:
                    # (t1k: a low tube clears its way as the way needs, tube_clearance: the floor goes down for it
                    # (dip_floor), never the vault up into what is over it; where the floor cannot go down within the
                    # grade and curvature limits, the section is open road, as the default mode builds it)
                    need = tube_height_for(pool[k][0], th, self.__dict__.get("_maxh", {}).get(str(k[0])))
                    if need > th + 1e-6:
                        dipped = self._dip_for(s, floor, cover, a, b, kd, need, room_cover, pinned, xy, ground)
                        if dipped is None:
                            secs[n] = (a, b, 0)
                            subs[n] = (0, None, None, None, None)
                            continue
                        floor = dipped
                        th = need
                ups = []
                for near in (s[a:b + 1] <= s[a] + PORTAL_LOOK_M, s[a:b + 1] >= s[b] - PORTAL_LOOK_M):
                    cv = float(np.max(cover[a:b + 1][near])) if near.any() else th
                    ups.append(float(np.clip(cv + PORTAL_GROUND_M - th, PORTAL_UP_MIN, roadmesh.PORTAL_FRAME)))
                mouths = (n == 0 or secs[n - 1][2] == 0, n == len(secs) - 1 or secs[n + 1][2] == 0)
                mouths = (mouths[0] and not (a == 0 and pinned[0]), mouths[1] and not (b == len(xy) - 1 and pinned[1]))
                if underwater:
                    # (t1j: an end joining another bore inside the tunnel, subsea's mid joins, is no mouth either)
                    joined = tuple(jdeg.get(e, 0) > 1 or (k, bool(n_)) in mid_joins
                                   for n_, e in enumerate(jends.get(k, (None, None))))
                    mouths = (mouths[0] and not (a == 0 and joined[0]),
                              mouths[1] and not (b == len(xy) - 1 and joined[1]))
                caps = None
                if kd == 1:
                    caps, ups = self._road_caps(xy[a:b + 1], floor[a:b + 1], th, ups, mouths, pool[k][0].width, ground)
                subs[n] = (kd, th, ups, mouths, caps)
            self._tls.staged[k] = (secs, subs, underwater, {}, approaches.get(k),
                                   bool(underwater and uw_box and not (olds.get(k) is not None
                                                                       and np.asarray(olds[k], bool).all())))
            out.append(floor)
        if uw_box and self._lanes_in_box(comp, pool, underwater_floors, out, ground, appr_rows):
            # (t1k: a public road's lane inside the box's clear space, under its roof: the network as without the box)
            self._tls.no_box = True
            try:
                return self._solve(comp, pool, ground)
            finally:
                self._tls.no_box = False
        return out

    LANE_FLOOR_CLEAR_M = 0.5    # m over a box's floor a lane rides above it (on its floor it is in the box)
    LANE_ROOF_TOL_M = 0.01      # m under the roof's underside a lane counts as under it (float noise only)
    LANE_STEP_M = 0.5           # m between the samples along and across a lane's carriageway
    LANE_BOX_WALL_M = 0.3       # m the roof spans past a box's shoulders (its walls)

    LANE_READ_STEP_M = 2.0      # m between a ground road's first reads on the road stage ...
    LANE_GRADE_SLACK = 0.05     # ... its heights between them known to (its steepest read grade + this) x half the gap

    def _lanes_in_box(self, comp, pool, underwater_floors, zs, ground, appr_rows=()):
        """(t1k, UNDERWATER_BOX) After the solve, the safety net that no public road's lane ends up under our own tube
        without its clearance (earthfast tunnel_lanes_in_box): does any sample of a public road's carriageway (along it
        and across it to its edges, LANE_STEP_M apart) lie under one of the network's roofs over LANE_FLOOR_CLEAR_M above
        its floor and less than the road's clearance (tube_clearance) under it? The roofs as the meshes build them: each
        closed section of a solved underwater part (its half width, shoulder and LANE_BOX_WALL_M, between its ends; a
        box's flat, a full tube's vault over upright walls), and the one tube round a row of bores or a twin pair
        (tube_groups: the same rows and pairs as _tunnel_chunks, so a lane in the gap between two bores' own spans is
        under that tube's roof). The lanes at their built heights: the network's parts on their solved floors (a part on its own
        floor must also clear a shared tube's outer wall); the ground roads of its cells
        (TunnelProfiles' ground, the roads in no tunnel part) on the road stage (stage: the grading's roads alone, read
        point by point as every store reads it, _stage_ground) with the solved approaches (appr_rows) laid on them as
        the grading lays them (earthfast tunnel_approach_apply), and over a low box the ground the blocks build there
        (arch_raise, in the kernel). A ground road is read first every LANE_READ_STEP_M, its heights between the reads
        known to its read grade's bound (LANE_GRADE_SLACK); a road whose bound comes within the test is read again every
        LANE_STEP_M and tested exactly. A lane whose height cannot be read is not verified: a failure where it comes
        under a roof that no raise decides (a revisit fault: the answer is not kept). Logged once per network and lane.
        The parts in the network's order, the ground roads by key: the same answer in every process."""
        import types
        import fast
        import grading
        import roadmesh
        # (per closed section of each solved underwater part, and per tube round a row or a pair: its line, floor,
        # clear height, the roof's span, the blocks' arch_raise span over a low section (0: none), its mouths, a full
        # tube's vault span and the parts it covers)
        lines, half, bz, top, raise_, mouth, vault, mem = [], [], [], [], [], [], [], []
        subparts, sub_of = [], []            # (tube_groups' input: every closed section of the network's parts)
        for pi, (k, z) in enumerate(zip(comp, zs)):
            if len(pool[k][1]) < 2 or pool[k][0] is None:
                continue
            st = self._tls.staged.get(k)
            if st is None:
                continue
            xy_k = np.asarray(pool[k][1], np.float64)[:, :2]
            z = np.asarray(z, np.float64)
            w2 = float(pool[k][0].width) / 2 + roadmesh.TUNNEL_SHOULDER
            pid = self._part_id(k)
            for n, (a, b, kd) in enumerate(st[0]):
                sub = st[1].get(n)
                if not kd or sub is None or sub[1] is None or b - a < 1 or not np.isfinite(z[a:b + 1]).all():
                    continue
                th = float(sub[1])
                subparts.append((f"{pid}#{n}", pool[k][0], xy_k[a:b + 1], z[a:b + 1], None))
                ms = sub[3] if sub[3] is not None else (False, False)
                low = th < roadmesh.TUNNEL_H - 0.05
                handover = MOUTH_HANDOVER and len(st) > 5 and st[5]
                transition = LOW_HOLE_M if low and handover and k in underwater_floors else 0.
                sub_of.append((pi, th, [transition * on for on in ms]))
                if k not in underwater_floors:
                    continue
                lines.append(xy_k[a:b + 1])
                bz.append(z[a:b + 1])
                top.append(np.full(b - a + 1, th))
                half.append(w2 + self.LANE_BOX_WALL_M)
                raise_.append(w2 + ARCH_SIDE_M if low else 0.0)
                mouth.append(int(ms[0]) | (int(ms[1]) << 1) | (4 if handover else 0))
                vault.append(0.0 if low else w2)        # (a full tube's vault: its walls at w2, roadmesh)
                mem.append([pi])
        if not lines:
            return False
        subsea = {self._part_id(k) for k in comp if k in underwater_floors}
        rows, twins = tube_groups(subparts, subsea, set())
        shell_lanes = (_shell_lanes([(k, pool[k][0], pool[k][1], z, None) for k, z in zip(comp, zs)])
                       if rows or twins else None)
        grouped = set()
        roofs = []
        cut = False
        for members, line, width, ref in [(m_, l_, w_, max(m_, key=lambda q: (float(dnp.hypot(*np.diff(
                np.asarray(subparts[q][2])[:, :2], axis=0).T).sum()), -q))) for m_, l_, w_ in rows] + \
                [((i, j), m_, w_, i) for i, j, m_, w_ in twins]:
            grouped.update(members)
            if len(line) < 2:
                cut = True  # the grouped floors suppress their tubes even if the shared axis is empty
                continue
            line = np.asarray(line, np.float64)
            if not any(str(subparts[q][0]).split("#")[0] in subsea for q in members):
                roofs.append((line, width, sub_of[ref][1]))
                continue
            wet = str(subparts[ref][0]).split("#")[0] in subsea
            runs = list(_shell_lines(subparts, members, line, width, ref, shell_lanes if wet else None,
                                     lambda q: sub_of[q][1], lambda q: sub_of[q][2]))
            cut |= not (len(runs) == 1 and runs[0][1] and runs[0][2] == width and np.array_equal(runs[0][4], line))
            for owner, shared, w, _, run in runs:
                roofs.append((run, w, sub_of[owner][1]))
                if not shared:
                    continue  # each bore's own roof and terrain raise are already in the check
                th = sub_of[owner][1]
                w2 = w / 2 + roadmesh.TUNNEL_SHOULDER
                lines.append(np.ascontiguousarray(run[:, :2]))
                bz.append(np.ascontiguousarray(run[:, 2]))
                top.append(np.full(len(run), th))
                half.append(w2 + self.LANE_BOX_WALL_M)
                raise_.append(0.0)  # terrain is raised over the individual bores
                mouth.append(0)
                vault.append(0.0 if th < roadmesh.TUNNEL_H - 0.05 else w2)
                mem.append(sorted({sub_of[q][0] for q in members}))
        if cut:
            # Ungrouped sections still emit their own complete tube. Grouped floors have no
            # such roof: use only the runs the mesh builder actually emits for them.
            roofs.extend((np.c_[xy, z], spec.width, sub_of[q][1])
                         for q, (_, spec, xy, z, _) in enumerate(subparts) if q not in grouped)
            roof_arrays = _roof_arrays(roofs)
            for q, (fid, _, xy, z, _) in enumerate(subparts):
                pi, _, mouths = sub_of[q]
                if not fast._ef.tunnel_roofs_cover(np.c_[xy, z], *roof_arrays, mouths, TWIN_DZ_M):
                    log.warning("tunnel network %s: incomplete roof coverage on %s: built as without the box",
                                comp[pi][0], fid)
                    return True
        allxy = np.concatenate(lines)
        maxh = self.__dict__.get("_maxh", {})
        lanes = []      # (name, xy, z, half width, clearance, ground road, its part (-1: none), its heights' margin)
        for pi, (k, z) in enumerate(zip(comp, zs)):
            sp = pool[k][0]
            if len(pool[k][1]) < 2 or sp is None or sp.cls in NON_PUBLIC_UNDER:
                continue
            hw = float(sp.width) / 2
            lo, hi = allxy.min(0) - max(half) - hw, allxy.max(0) + max(half) + hw
            xy = np.asarray(pool[k][1], np.float64)[:, :2]
            z = np.asarray(z, np.float64)
            if not np.isfinite(z).all():
                continue            # (a part the solve left without a floor is not built: no lane of ours)
            if (xy.max(0) >= lo).all() and (xy.min(0) <= hi).all():
                lanes.append((str(k[0]), xy, z, hw, tube_clearance(sp, maxh.get(str(k[0]))), 0, pi, 0.0))
        # (the ground roads: each line's stretch whose segments' bounds meet the full tubes' (a long segment passes
        # over a tube with no vertex in it; over a low box the blocks' raise decides whatever the road's height), read
        # on the road stage, never the full grading (self.elev: it plans the cells it is read in, and the tunnels in
        # them: 0.2-3.7 million revisit faults a tile at Holland, 2026-11-28))
        full = [q for q in range(len(lines)) if raise_[q] <= 0]
        ground_bounds = [lines[q] for q in full]
        for q, bits in enumerate(mouth):
            if bits & 4:
                ground_bounds.extend(lines[q][[at]] for bit, at in ((1, 0), (2, -1)) if bits & bit)
        fxy = np.concatenate(ground_bounds) if ground_bounds else None
        fhalf = max(half) + 2 * LOW_HOLE_M if ground_bounds else 0.0
        glines = []
        for gk in sorted((g for g in (ground or {}) if len(g) == 2 and g[1] == "g"), key=str):
            cls = self._gcls.get(gk)
            if fxy is None or cls is None or cls in NON_PUBLIC_UNDER:
                continue
            hw = float(self._hw.get(gk, 0.0))
            lo, hi = fxy.min(0) - fhalf - hw, fxy.max(0) + fhalf + hw
            for ln in ground[gk]:
                xy = np.asarray(ln, np.float64).reshape(-1, 2)
                if len(xy) < 2:
                    continue
                inb = np.flatnonzero((np.minimum(xy[:-1], xy[1:]) <= hi).all(1)
                                     & (np.maximum(xy[:-1], xy[1:]) >= lo).all(1))
                if not len(inb):
                    continue
                glines.append((str(gk[0]), xy[int(inb[0]):int(inb[-1]) + 2], hw,
                               tube_clearance(types.SimpleNamespace(cls=cls))))
        fast.require(669, "tunnel_lanes_in_box")
        cat = lambda arrs: np.ascontiguousarray(np.concatenate(arrs), np.float64)      # noqa: E731
        offs = lambda arrs: np.concatenate([[0], np.cumsum([len(a) for a in arrs])]).astype(np.int64)    # noqa: E731

        def check(ls):
            return np.asarray(fast._ef.tunnel_lanes_in_box(
                cat([ln[1].ravel() for ln in ls]), cat([ln[2] for ln in ls]), offs([ln[2] for ln in ls]),
                np.ascontiguousarray([ln[3] for ln in ls], np.float64),
                np.ascontiguousarray([ln[4] for ln in ls], np.float64),
                np.ascontiguousarray([ln[5] for ln in ls], np.int64),
                np.ascontiguousarray([ln[6] for ln in ls], np.int64),
                np.ascontiguousarray([ln[7] for ln in ls], np.float64),
                cat([xy.ravel() for xy in lines]), cat(bz), cat(top), offs(bz), np.ascontiguousarray(half, np.float64),
                np.ascontiguousarray(raise_, np.float64), np.ascontiguousarray(mouth, np.int64),
                np.ascontiguousarray(vault, np.float64), np.ascontiguousarray([q for m_ in mem for q in m_], np.int64),
                offs(mem), float(roadmesh.TUNNEL_WALL_H), float(self.LANE_STEP_M), float(self.LANE_FLOOR_CLEAR_M),
                float(self.LANE_ROOF_TOL_M), float(ARCH_SOIL_MIN), float(LOW_HOLE_M), self.LANE_BOX_WALL_M), np.int64)

        def heights(gl, step):
            """The ground roads gl densified every step m and their built heights there (NaN: not read)."""
            gl = [(nm, densify(xy, float(step)), hw, need) for nm, xy, hw, need in gl]
            pts = np.concatenate([xy for _, xy, _, _ in gl])
            try:
                gz = self._stage_ground(pts)
            except Exception as ex:     # (not read: not verified; the answer not kept)
                log.debug("tunnel lanes: the road stage's ground: %s: %s", type(ex).__name__, ex)
                import revisit
                revisit.fault()
                gz = np.full(len(pts), np.nan)
            starts = np.r_[0, np.cumsum([len(xy) for _, xy, _, _ in gl])].astype(np.int64)
            if appr_rows and np.isfinite(gz).all():
                # (the approaches as the grading lays them on the road plans (_Planner._approach_plans), in the plans'
                # datum: the road's surface less ROAD_LIFT)
                fast.require(667, "tunnel_approach_apply")
                ax = [a for a, _h, _g in appr_rows]
                gz = np.asarray(fast._ef.tunnel_approach_apply(
                    np.ascontiguousarray(pts.reshape(-1), np.float64),
                    np.ascontiguousarray(gz - grading.ROAD_LIFT, np.float64), starts,
                    np.ascontiguousarray(np.concatenate(ax).reshape(-1), np.float64),
                    np.ascontiguousarray(np.concatenate([h - grading.ROAD_LIFT for _a, h, _g in appr_rows]), np.float64),
                    np.ascontiguousarray(np.concatenate([np.minimum(h - g_, 0.0) for _a, h, g_ in appr_rows]),
                                         np.float64),
                    np.r_[0, np.cumsum([len(a) for a in ax])].astype(np.int64), float(grading.APPROACH_JOIN_M),
                    float(grading.APPROACH_COS), float(grading.APPROACH_BLEND_M), float(grading.APPROACH_WIDE_M))[0],
                    np.float64) + grading.ROAD_LIFT
            return [(nm, xy, gz[starts[q]:starts[q + 1]], hw, need) for q, (nm, xy, hw, need) in enumerate(gl)]

        def margin(xy, z):
            """m the heights between reads may lie off the line between them: the steepest read grade and
            LANE_GRADE_SLACK over half the longest gap (inf: a height not read)."""
            if len(xy) < 2 or not np.isfinite(z).all():
                return math.inf
            d = dnp.hypot(*np.diff(xy, axis=0).T)
            g = np.abs(np.diff(z)) / np.maximum(d, 1e-9)
            return float(0.5 * float(d.max()) * (float(g.max()) + self.LANE_GRADE_SLACK))
        if glines:
            # (first with no heights: only a ground road with a sample under a roof no raise decides is read)
            pre = check([(nm, xy, np.full(len(xy), np.nan), hw, need, 1, -1, 0.0) for nm, xy, hw, need in glines])
            glines = [g_ for g_, c in zip(glines, pre) if c > 0]
        if glines:
            coarse = heights(glines, self.LANE_READ_STEP_M)
            near = check([(nm, xy, z, hw, need, 1, -1, margin(xy, z)) for nm, xy, z, hw, need in coarse])
            # (clear by its bound: as read; within it: read every LANE_STEP_M and tested exactly)
            exact = heights([g_ for g_, c in zip(glines, near) if c > 0], self.LANE_STEP_M) \
                if (near > 0).any() else []
            for nm, xy, z, hw, need in exact:
                lanes.append((nm, xy, z, hw, need, 1, -1, 0.0))
        if not lanes:
            return False
        n = check(lanes)
        bad = [q for q in range(len(lanes)) if n[q] > 0]
        if not bad:
            return False
        log.warning("tunnel network %s: the road %s intersects its tube or runs short of roof clearance (%d samples):"
                    " built as without the box", next(k for k in comp if k in underwater_floors)[0],
                    lanes[bad[0]][0], int(n[bad[0]]))
        return True

    def _stage_ground(self, xy):
        """m: the road stage's ground at the anchor-frame points xy (k, 2) (stage: grading.roads_ground_points, the
        grading's roads alone, each point read on its own, as the grading, the blocks' and the tiles' stores all read
        it: the same heights in every store); no grading in this process (stage unset): the raw ground (no road stage
        either), else the profiles' own."""
        xy = np.asarray(xy, np.float64)
        if self.stage is None:
            return np.asarray(self._raw_ground(xy) if self.raw is not None else self._ground(xy), np.float64)
        la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        return np.asarray(self.frame.geodetic_to_enu(la, lo, np.asarray(self.stage(la, lo), np.float64))[2], np.float64)

    def _underwater_kinds(self, comp, pool, gfn, underwater_floors):
        """(BNE_ROADSYS=surface, UNDERWATER_BOX, t1g) {part key: (its ground, its sections' kinds)} of a network's
        solved underwater parts, side-by-side bores' kinds made one (earthfast tunnel_row_kinds: a box beside a box, a
        full run under UNDERWATER_FULL_MIN_M a box): each part's kinds from its own cover gave the Harbor Tunnel's two
        bores north boxes of 95 m and 9 m, Fort McHenry's west boxes 67-360 m, a box and a full tube side by side, their
        walls in each other's lanes (2026-11-26). Empty for fewer than two such parts (_solve as before)."""
        keys = [k for k in comp if k in underwater_floors and len(pool[k][1]) >= 2]
        if len(keys) < 2:
            return {}
        import fast
        fast.require(667, "tunnel_row_kinds")
        xys, ss, gs, ks = [], [], [], []
        for k in keys:
            xy = np.asarray(pool[k][1], np.float64)
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            g = np.asarray(gfn(xy), np.float64)
            floor = underwater_floors[k]
            la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.)
            d, level = self.water(la, lo)[:2]
            level = np.asarray(level, np.float64)
            lz = self.frame.geodetic_to_enu(la, lo, np.where(np.isfinite(level), level, 0.))[2]
            cover_ground = np.where(np.asarray(d) > .5, np.maximum(g, lz), g)
            fast.require(667, "tunnel_underwater_kinds")
            kinds = np.asarray(fast._ef.tunnel_underwater_kinds(
                np.ascontiguousarray(s, np.float64), np.ascontiguousarray(cover_ground - floor, np.float64),
                float(TUNNEL_COVER - .02), float(UNDERWATER_FULL_MIN_M)), np.int64)
            xys.append(xy[:, :2])
            ss.append(s)
            gs.append(g)
            ks.append(kinds)
        import subsea
        starts = np.r_[0, np.cumsum([len(v) for v in ks])].astype(np.int64)
        out = np.asarray(fast._ef.tunnel_row_kinds(
            np.ascontiguousarray(np.concatenate(xys).reshape(-1), np.float64),
            np.ascontiguousarray(np.concatenate(ss), np.float64), np.ascontiguousarray(np.concatenate(ks), np.int64),
            starts, np.asarray([pool[k][0].width / 2 for k in keys], np.float64), float(subsea.TWIN_GAP_M),
            float(subsea.TWIN_COS), float(UNDERWATER_FULL_MIN_M)), np.int64)
        return {k: (gs[n], out[starts[n]:starts[n + 1]]) for n, k in enumerate(keys)}

    def _race_dig(self, spec, xy, s, floor, kinds, ground):
        """racedig.dig_part for a tunnel part (spec, its line xy, arc s, floor and sections as solved) under the
        raceways among the ground roads `ground` (their ids osm-raceway-*, half widths as _load read them): (floor,
        kinds, cap) or None."""
        races = []
        for gk, lns in sorted((ground or {}).items()):
            if gk[1] != "g" or not racedig.is_raceway(gk[0]):
                continue
            hw = self._hw.get(gk, STYLE["raceway"][0] / 2)
            races.extend((np.asarray(ln, np.float64).reshape(-1, 2), hw) for ln in lns if len(ln) >= 2)
        if not races or spec is None:
            return None
        low_h = MAJOR_LOW_H if spec.cls in CONCRETE_WALL_CLASSES else TUNNEL_LOW_H
        elev = self.raw if self.raw is not None else self.elev
        return racedig.dig_part(self.frame, elev, xy, s, floor, kinds, races,
                                spec.width / 2 + roadmesh.TUNNEL_SHOULDER, low_h, roadmesh.TUNNEL_H)

    def _observed_floor(self, k, pool, xy, s, floor, secs, joints=(False, False)):
        """floor with each covered section (kind 1 / 2) at the measured height where a source has one (roadz.py,
        level < 0: BD TOPO, NVDB) and it is deeper: never over the ground's lower hull (the cover stays); at a portal
        (next to an open section, or the part's end where no other part of the chain goes on: joints (start, end))
        at the hull's (the portals, the open sections and the grader's mouth plans keep theirs), eased in as the decks
        are (earthfast.deck_blend); at a joint inside the hill as measured (the next part reads the same source).
        Pure given the provider's cached data."""
        import roadz
        prov = roadz.PROVIDER
        if prov is None or not prov.enabled or not any(kd for _a, _b, kd in secs):
            return floor
        try:
            spec = pool[k][0]
            nm = pool[k][5] if len(pool[k]) > 5 else ""
            z = prov.observed(self.frame, xy, spec.width / 2, -1, "" if nm in ("None", "nan") else nm)
            if z is None:
                return floor
            import fast
            la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            z = np.asarray(z, np.float64)
            zf = np.where(np.isfinite(z), z, 0.0)
            zg = np.where(np.isfinite(z), np.asarray(self.frame.geodetic_to_enu(la, lo, zf)[2], np.float64), np.nan)
            out = np.array(floor, np.float64)
            last = len(s) - 1
            for n, (a, b, kd) in enumerate(secs):
                seg = zg[a:b + 1]
                if not kd or b - a < 2 or np.isfinite(seg).mean() < roadz.MIN_COVER:
                    continue
                ok = np.isfinite(seg)
                ss = s[a:b + 1]
                filled = dnp.interp(ss, ss[ok], seg[ok])
                inside0 = a == 0 and joints[0]
                inside1 = b == last and joints[1]
                if n > 0 and secs[n - 1][2]:            # (another covered section before it: no portal between)
                    inside0 = True
                if n + 1 < len(secs) and secs[n + 1][2]:
                    inside1 = True
                eased = np.asarray(fast._ef.deck_blend(ss - ss[0], np.ascontiguousarray(filled),
                                                       float("nan") if inside0 else float(out[a]),
                                                       float("nan") if inside1 else float(out[b]),
                                                       OBS_BLEND_DG, OBS_BLEND_MIN_M, 0.5), np.float64)
                out[a:b + 1] = np.minimum(eased, out[a:b + 1])
            return out
        except Exception as ex:             # the hull rather than no tunnel
            log.debug("observed tunnel floor %s: %s: %s", k, type(ex).__name__, ex)
            return floor

    def _load(self, key, pool, ground):
        super()._load(key, pool, ground)
        done = self.__dict__.setdefault("hw_done", set())
        if str(key) in done:            # (the same half widths each time: once per cell)
            return
        import revisit
        hw, cls = {}, {}
        with revisit.scope() as read:   # (the read and its specs: a spec rule's lookup that fell back counts too)
            feats = self.cell_fn(key)
            if feats is not None and len(feats):
                rs = road_specs(feats)
                for i in range(len(feats)):
                    if rs[i] is not None:
                        hw[(str(feats.ids[i]), "g")] = rs[i].width / 2
                        cls[(str(feats.ids[i]), "g")] = rs[i].cls
        self._hw.update(hw)             # (this solve uses them either way)
        self._gcls.update(cls)
        if read.complete:
            done.add(str(key))          # (only once made complete: a short one is made again by the next solve)

    def _cover_roads(self, xy, s, kinds, ground, cover=None):
        """kinds with each covered section carried on until the ground roads crossing over it are covered (their
        carriageway and TUNNEL_ROAD_CLEAR_M past it): earthfast.tunnel_cover_roads (GitHub #450)."""
        lines, halves = [], []
        for gk, lns in (ground or {}).items():
            hw = self._hw.get(gk)
            if hw is None:
                continue
            for ln in lns:
                ln = np.asarray(ln, np.float64).reshape(-1, 2)
                if len(ln) >= 2:
                    lines.append(ln)
                    halves.append(hw)
        return cover_roads(xy, s, kinds, lines, halves, cover)

    def _bore_crossings(self, xy, s, ground):
        """(t1k) (arcs along s, the graded heights there) of every ground road and railway crossing over the section
        (xy, arc s: its arcs from s[0] on), or None: none crosses it. (_bore_fit reads a crossing's arc from the
        section's start against s from the part's: the floor at another point for a section not at the part's start.)"""
        lines = [np.asarray(ln, np.float64).reshape(-1, 2) for gk, lns in (ground or {}).items()
                 if len(gk) == 2 and gk[1] == "g" for ln in lns]
        lines = [ln for ln in lines if len(ln) >= 2]
        if not lines or len(xy) < 2 or s[-1] - s[0] <= 2.0:
            return None
        pts, arcs = [], []
        for cr in _crossings_by([np.asarray(xy, np.float64)[:, :2]], lines):
            for _pi, arc, pt in cr:
                at = float(s[0]) + float(arc)
                if s[0] + 0.5 < at < s[-1] - 0.5:
                    pts.append(pt)
                    arcs.append(at)
        if not pts:
            return None
        return np.asarray(arcs, np.float64), np.asarray(self._ground(np.asarray(pts, np.float64)), np.float64)

    def _dip_for(self, s, floor, cover, a, b, kd, need, room_cover, pinned, xy, ground):
        """(t1k, MAPPED_RANGES) The part's floor (along arc s) with covered section a..b's tube need tall: lowered
        (dip_floor) by the most any constraint lacks (the cover's room over a low arch, room_cover, its thin stretch
        ARCH_SIZE_SKIP_M in from the mouths; BORE_FIT_M under each road crossing over the section, _bore_crossings,
        sections up to BORE_FIT_MAX_M as _bore_fit), wholly over that stretch and every crossing (the dip eases only
        outside them); then every constraint checked on the floor it gives. None where the floor cannot go down so
        (dip_floor) or a constraint still fails: the section is open road."""
        cross = (self._bore_crossings(xy[a:b + 1], s[a:b + 1], ground)
                 if BORE_FIT and s[b] - s[a] <= BORE_FIT_MAX_M else None)
        s_ = s[a:b + 1]
        inner = np.flatnonzero((s_ >= s_[0] + ARCH_SIZE_SKIP_M) & (s_ <= s_[-1] - ARCH_SIZE_SKIP_M))
        ia, ib = (a + int(inner[0]), a + int(inner[-1])) if len(inner) else (a, b)
        depth = need - room_cover if kd == 1 and math.isfinite(room_cover) else 0.0
        if cross is not None:
            fz = dnp.interp(cross[0], s, floor)
            depth = max(depth, float((fz + need + BORE_FIT_M - cross[1]).max()))
            # (wholly lowered under every crossing: the samples round each)
            ja = int(np.clip(np.searchsorted(s, float(cross[0].min()), side="right") - 1, a, b))
            jb = int(np.clip(np.searchsorted(s, float(cross[0].max()), side="left"), a, b))
            ia, ib = min(ia, ja), max(ib, jb)
        out = np.asarray(floor, np.float64)
        if depth > 1e-6:
            out = dip_floor(s, floor, ia, ib, depth, pinned)
            if out is None:
                return None
            out = np.asarray(out, np.float64)
        if cross is not None and (dnp.interp(cross[0], s, out) + need + BORE_FIT_M > cross[1] + 1e-6).any():
            return None
        if kd == 1 and len(inner) and math.isfinite(room_cover):
            c_new = (np.asarray(cover, np.float64) + np.asarray(floor, np.float64) - out)[a:b + 1][inner]
            if float(c_new.min()) - TUNNEL_SOIL_M < need - 1e-6:
                return None
        return out

    def _bore_fit(self, xy, s, floor, ground):
        """m: the tallest tube (floor to vault) that stays BORE_FIT_M under every ground road and railway crossing over
        the section (xy, arc s, floor) as graded (TunnelProfiles' ground), or None: none crosses it. A 6.8 m tube under
        a road 4-5 m over the floor stood through that road's lanes (Paris's A6b at Porte d'Italie, GitHub #1172; I-395
        under Capitol Crossing; Discord 2026-11-10: "the tunnel piece is taller than the clearance between the lower
        roadway and the upper roadway")."""
        lines = [np.asarray(ln, np.float64).reshape(-1, 2) for lns in (ground or {}).values() for ln in lns]
        lines = [ln for ln in lines if len(ln) >= 2]
        if not lines or len(xy) < 2 or s[-1] <= 2.0:
            return None
        pts, arcs = [], []
        for cr in _crossings_by([np.asarray(xy, np.float64)[:, :2]], lines):
            for _pi, arc, pt in cr:
                if 0.5 < arc < s[-1] - 0.5:
                    pts.append(pt)
                    arcs.append(arc)
        if not pts:
            return None
        zr = np.asarray(self._ground(np.asarray(pts, np.float64)), np.float64)
        room = zr - dnp.interp(np.asarray(arcs), s, floor) - BORE_FIT_M
        room = room[np.isfinite(room)]
        return float(room.min()) if len(room) else None

    def _road_caps(self, xy, floor, th, ups, mouths, width, ground):
        """A low arch's stone tops (roadmesh.LOW_CAP_M back from each portal face over its mouth) and face reaches where
        a road on the ground runs over a mouth (not one joined there: ends of it within ROAD_CAP_JOIN_M): the top stops
        ROAD_CAP_GAP_M short of the carriageway, the face ROAD_CAP_OVER_M over the road at most (an underpass under
        the E6 in Norway: its stone top 1.7 m over the lanes, 4 m into them, GitHub #2). ((start, end) depths or None
        where nothing changes, ups)."""
        import fast
        import roadmesh
        fast.require(45, "first_probe_near_lines")
        side = width / 2 + roadmesh.TUNNEL_SHOULDER + roadmesh.LOW_PORTAL_SIDE
        caps, ups, any_ = [None, None], list(ups), False
        lines, radius = [], []
        for gk, lns in ground.items():
            hw = self._hw.get(gk)
            if hw is None:
                continue
            for ln in lns:
                lines.append(np.asarray(ln, np.float64).reshape(-1, 2))
                radius.append(hw)
        if not lines or len(xy) < 2:
            return None, ups
        pts = np.concatenate(lines)
        starts = np.concatenate([[0], np.cumsum([len(ln) for ln in lines])]).astype(np.int64)
        radius = np.asarray(radius, np.float64)
        ds = np.arange(0.0, roadmesh.LOW_CAP_M + 0.25, 0.5)
        for e, (at, nb) in enumerate(((0, 1), (-1, -2))):
            if not mouths[e]:
                continue
            p = xy[at]
            tin = xy[nb] - p
            tin = tin / max(float(dnp.hypot(*tin)), 1e-9)
            nrm = np.array([-tin[1], tin[0]])
            mid = p + tin * ds[:, None]
            probes = np.stack([mid, mid + nrm * side, mid - nrm * side], 1).reshape(-1, 2)
            got = fast._ef.first_probe_near_lines(pts, starts, radius, ROAD_CAP_GAP_M, (float(p[0]), float(p[1])),
                                                  ROAD_CAP_JOIN_M, probes)
            depth = None
            if got is not None:
                i, hx, hy = got
                depth = max(0.0, float(ds[i // 3]) - ROAD_CAP_GAP_M)
                road_z = float(self._ground(np.array([[hx, hy]]))[0])
                top = road_z + ROAD_CAP_OVER_M - float(floor[at]) - th
                ups[e] = float(max(roadmesh.LOW_PORTAL_UP, min(ups[e], top)))
            if depth is not None:
                caps[e], any_ = depth, True
        return (tuple(caps) if any_ else None), ups

    def cap_m(self, fid):
        """(start, end): a low arch's stone top depth over each mouth, None for roadmesh.LOW_CAP_M."""
        with self.lock:
            return self.caps.get(fid, (None, None))

    def portal_ups(self, fid):
        """(at the part's start, at its end): the portal faces' reach over the vault, PORTAL_GROUND_M over the ground
        just inside (within PORTAL_LOOK_M), PORTAL_UP_MIN..roadmesh.PORTAL_FRAME (a 6 m frame stood ~10 m over the
        flat park at the 79th Street Transverse, 2026-10-17); the full frame when not known."""
        import roadmesh
        with self.lock:
            return self.ups.get(fid, [roadmesh.PORTAL_FRAME, roadmesh.PORTAL_FRAME])

    def height(self, fid):
        """The tube's height (floor to vault) of a sub-part: a low arch's, else roadmesh.TUNNEL_H."""
        import roadmesh
        with self.lock:
            return self.heights.get(fid, roadmesh.TUNNEL_H)

    def mouth(self, fid):
        """(start, end) of a sub-part: True where it is a portal."""
        with self.lock:
            return self.mouths.get(fid, (True, True))

    def _split(self, parts):
        """parts (whole map parts) as their sections' sub-parts (fid#n, spec, xy, z, lon)."""
        out = []
        for fid, spec, xy, z, lon in parts:
            with self.lock:
                secs = self.sections.get(fid)
            if not secs:
                out.append((f"{fid}#0", spec, xy, z, lon))
                continue
            for n, (a, b, kd) in enumerate(secs):
                if b > a:
                    out.append((f"{fid}#{n}", spec, np.asarray(xy)[a:b + 1], np.asarray(z)[a:b + 1], lon))
        return out

    def open_parts(self, cells_feats, box):
        """[(fid, spec, xy, z, lon)] of the open sections near box: roads at the floor (the ground graded to it,
        grading.Grader._open_tunnels; _tunnel_chunks)."""
        return self._open_of(super().parts(cells_feats, box))

    def _open_of(self, whole):
        with self.lock:
            opened = set(self.open)
        # (an open section under water is an underwater tunnel with no ground over it: the Sydney Harbour Tunnel
        # was drawn as a road across the harbour, 2026-10-18)
        return self._dry([p for p in self._split(whole) if p[0] in opened])

    def parts(self, cells_feats, box):
        return self._closed_of(super().parts(cells_feats, box))

    def _closed_of(self, whole):
        out = self._split(whole)
        with self.lock:
            opened = set(self.open)
        return self._dry([p for p in out if p[0] not in opened])

    def parts_todo(self, todo, solved_only=False, open_=False):
        """BridgeProfiles.parts_todo split into sections: the closed ones (parts), or the open ones (open_)."""
        whole = super().parts_todo(todo, solved_only)
        return self._open_of(whole) if open_ else self._closed_of(whole)

    def _adopt_extra(self, comp):
        pids = {self._part_id(k) for k in comp}

        def mine(d):
            return {k: v for k, v in d.items() if str(k).split("#")[0] in pids}
        return {"sections": mine(self.sections), "heights": mine(self.heights), "ups": mine(self.ups),
                "holes": mine(self.holes),
                "caps": mine(self.caps), "mouths": mine(self.mouths), "open": {o for o in self.open
                                                                               if o.split("#")[0] in pids},
                "drowned": {k: v for k, v in self._drowned.items() if k in pids},
                "subsea": self._subsea & pids,
                "boxed": self._boxed & pids,
                "approaches": {k: v for k, v in self.approaches.items() if k in pids},
                "alias": self._alias_of(comp)}

    def _adopt_take(self, extra):
        if not extra:
            return
        for name in ("sections", "heights", "ups", "caps", "mouths", "holes"):
            for k, v in extra.get(name, {}).items():
                getattr(self, name).setdefault(k, v)
        self.open.update(extra["open"])
        self._subsea.update(extra.get("subsea", ()))
        self._boxed.update(extra.get("boxed", ()))
        for k, v in extra.get("approaches", {}).items():
            self.approaches.setdefault(k, v)
        for k, v in extra["drowned"].items():
            self._drowned.setdefault(k, v)
        if extra.get("alias"):          # (TUNNEL_CANON: the owner's merged copies, so this store's askers find them)
            with _ALIAS_LOCK:
                table = self.__dict__.setdefault("_alias", {})
                for k, v in sorted(extra["alias"].items(), key=lambda kv: str(kv[0])):
                    table.setdefault(k, v)

    def _dry(self, out):
        """Dry parts and successfully solved wet profiles; incomplete/unsupported wet chains remain excluded."""
        if self.wet is None or not out:
            return out
        keep = []
        for p in out:
            with self.lock:
                if str(p[0]).split("#")[0] in self._subsea:
                    keep.append(p)
                    continue
                if self._drowned.get(str(p[0]).split("#")[0]):      # (its chain is under water: _mark_drowned)
                    continue
            xy = np.asarray(p[2], np.float64)
            la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            # under water for a good part of it (a portal on a river bank, Fort Pitt's east end 0.6 m "in" the
            # Monongahela, is not: that dropped one of its two tubes, 2026-10-17)
            if (np.asarray(self.wet(la, lo)) > 0.5).mean() <= TUNNEL_WET_SHARE:
                keep.append(p)
        return keep


class ChainStore:
    """Bridge (or tunnel) chain profiles shared by every anchor of a process (geotiles, 2026-10-29): one
    BridgeProfiles / TunnelProfiles per geotiles.CHAIN_Z region in that region's frame (a WorldFrame: nearly level
    over a chain), a part asked for in the store of its first point's region, a chain solved in the store of its first
    part's (owner_of): one deck profile per chain, whatever the anchor or the store a tile asks. cell_fn, elev (the
    physics ground: anchor-free, as grading's heights are) as BridgeProfiles'; setup(profiles) sets wet, infra_fn,
    raw, ends on each store made. Anchors see it through a ChainView."""

    KEPT = 12           # stores kept (the farthest regions behind go first)

    def __init__(self, cls, cell_fn, elev, setup=None):
        self.cls, self.cell_fn, self.elev, self.setup = cls, cell_fn, elev, setup
        self.stores = OrderedDict()     # region -> profiles
        self.lock = threading.Lock()

    def store(self, region):
        region = (int(region[0]), int(region[1]))
        with self.lock:
            got = self.stores.get(region)
            if got is not None:
                self.stores.move_to_end(region)
                return got
            import geotiles
            got = self.cls(geotiles.frame(region[0], region[1], geotiles.CHAIN_Z), self.cell_fn, self.elev)
            got.owner_of = self._owner
            got.region_of = self._region_of
            got.region = region
            if self.setup is not None:
                self.setup(got)
            self.stores[region] = got
            while len(self.stores) > self.KEPT:
                self.stores.popitem(last=False)
            return got

    def store_at(self, lat, lon):
        import geotiles
        return self.store(geotiles.tile_of(float(lat), float(lon), geotiles.CHAIN_Z))

    def _owner(self, prof, comp, pool):
        """The store whose region holds chain comp's first part's start."""
        first = min(comp)
        (la, lo), _ = prof._ends_ll(pool[first][1])
        return self.store_at(la, lo)

    @staticmethod
    def _region_of(prof, comp, pool):
        """The region of the store that owns chain comp (_owner's), looked up without making or touching a store
        (BNE_DECK_STRUCT=shadow's ownership check)."""
        import geotiles
        (la, lo), _ = prof._ends_ll(pool[min(comp)][1])
        t = geotiles.tile_of(float(la), float(lo), geotiles.CHAIN_Z)
        return (int(t[0]), int(t[1]))


class _Mapper:
    """Points of one frame's world in another's (geotiles.world_map), rigid parts by the rotation between them."""

    def __init__(self, src, dst):
        import geotiles
        self.src, self.dst, self.same = src, dst, src.lat0 == dst.lat0 and src.lon0 == dst.lon0
        self._gt = geotiles
        if not self.same:
            r, _t, _c = geotiles.placement(src, dst, (0.0, 0.0, 0.0))
            self.r = r

    def pts(self, p):
        p = np.asarray(p, np.float64)
        if self.same or not len(p):
            return p.copy()
        return self._gt.world_map(self.src, self.dst, p)

    def dir2(self, ux, uy):
        if self.same:
            return ux, uy
        v = dnp.matmul(self.r[:2, :2], np.array([ux, uy]))
        n = max(float(dnp.hypot(*v)), 1e-12)
        return float(v[0] / n), float(v[1] / n)

    def pier(self, q):
        if self.same:
            return q
        x, y, ux, uy, zt, zb = q[:6]
        a = self.pts(np.array([[x, y, zt], [x, y, zb]], np.float64))
        ux, uy = self.dir2(ux, uy)
        return (float(a[0, 0]), float(a[0, 1]), ux, uy, float(a[0, 2]), float(a[1, 2])) + tuple(q[6:])

    def beam(self, b):
        if self.same:
            return b
        a = self.pts(np.array([np.asarray(b[0], np.float64)[:3], np.asarray(b[1], np.float64)[:3]]))
        return (a[0].copy(), a[1].copy()) + tuple(b[2:])


class ChainView:
    """An anchor's view of a ChainStore, with BridgeProfiles' / TunnelProfiles' read side (parts, open_parts,
    piers_in, beams_in, depth_of, _ground, heights, mouths, height, portal_ups, cap_m, mouth): the parts asked for in
    their regions' stores, their geometry mapped exactly into this frame's world (kept per part). prefer: another
    ChainStore whose chains, where solved already, are taken first (the AI graph and the far bridges take the road
    tiles' decks: one profile per chain)."""

    def __init__(self, cs, frame, prefer=None):
        self.cs, self.frame, self.prefer = cs, frame, prefer
        self.cell_fn = cs.cell_fn
        self.elev = cs.elev
        self.lock = threading.Lock()
        self._mapped = {}           # (store region, pid, id(xy)) -> (xy ref, mapped part, S4 source heights)
        self._piers = {}            # store region -> (version, mapped piers, mapped beams)
        self.specs_of, self.parts_of = cs.cls.specs_of, cs.cls.parts_of
        self.keys_of = getattr(cs.cls, "keys_of", None)

    mapper = staticmethod(lambda src, dst: _Mapper(src, dst))

    def __getattr__(self, name):        # wet, infra_fn, water_fn, raw, ends: the stores' settings (setup)
        if name in ("wet", "infra_fn", "water_fn", "raw", "ends"):
            st = list(self.cs.stores.values())
            return getattr(st[0], name, None) if st else None
        raise AttributeError(name)

    def _todo(self, cells_feats, box):
        """{store: [((fid, j), feats, i)]} of the parts in these cells that come near box (this frame)."""
        x0, y0, x1, y1 = box
        by, queued = {}, set()
        for feats in cells_feats:
            if feats is None or len(feats) == 0:
                continue
            bs = self.specs_of(feats)
            cand = []           # (fid, j, ring, i) in order; their bounds in this frame in one native call
            for i in range(len(feats)):
                if bs[i] is None:
                    continue
                fid = str(feats.ids[i])
                for j, ring in _keyed(self.keys_of, self.parts_of, feats, i):
                    cand.append((fid, j, ring, i))
            if not cand:
                continue
            bb = mapgeom.enu_bounds(feats, self.frame, [c[2] for c in cand]).tolist()
            for (fid, j, ring, i), (emin, emax, nmin, nmax) in zip(cand, bb):
                if (fid, j) in queued:
                    continue
                if emax < x0 - NEAR_M or emin > x1 + NEAR_M or nmax < y0 - NEAR_M or nmin > y1 + NEAR_M:
                    continue
                queued.add((fid, j))
                st = self.cs.store_at(float(ring[0][1]), float(ring[0][0]))
                by.setdefault(st.region, (st, []))[1].append(((fid, j), feats, i))
        return by

    def _map(self, st, got):
        out = []
        mp = None
        for pid, spec, xy, z, lon in got:
            k = (st.region, pid, id(xy))
            with self.lock:
                hit = self._mapped.get(k)
            source_z = z if roadshape.SURFACE_PROFILE else None
            if hit is None or hit[0] is not xy or hit[2] is not source_z:
                mp = mp or _Mapper(st.frame, self.frame)
                xyz = mp.pts(np.c_[np.asarray(xy, np.float64)[:, :2], np.asarray(z, np.float64)])
                z2 = xyz[:, 2].copy()
                if isinstance(z, _SurfaceHeights):
                    z2 = z2.view(_SurfaceHeights)
                hit = (xy, (pid, spec, xyz[:, :2].copy(), z2, lon), source_z)
                with self.lock:
                    if len(self._mapped) > 20000:
                        self._mapped.clear()
                    self._mapped[k] = hit
            out.append(hit[1])
        return out

    def _parts(self, cells_feats, box, **kw):
        out = []
        for _r, (st, todo) in sorted(self._todo(cells_feats, box).items()):
            if self.prefer is not None:
                pst = self.prefer.store(st.region)
                solved = [t for t in todo if pst._has(t[0])]    # (_has takes pst.lock itself: a Lock, not reentrant)
                out += self._map(pst, pst.parts_todo(solved, solved_only=True, **kw))
                todo = [t for t in todo if t not in solved]
            out += self._map(st, st.parts_todo(todo, **kw))
        return out

    def parts(self, cells_feats, box):
        return self._parts(cells_feats, box)

    def parts_with_ids(self, cells_feats, box):
        """Bridge parts with their stable (fid, part index), including when tiles ask for different spans."""
        return self._parts(cells_feats, box, part_ids=True)

    def parts_published(self, cells_feats, box):
        """parts_with_ids, a part published short taken as it is (BridgeProfiles.parts_todo retry=False: its reader is
        short, never kept; the chain solved again only for the readers that keep what they build: the under-deck
        ceiling's boxes asked a short chain again every PROFILE_RETRY_S, M5 r5)."""
        return self._parts(cells_feats, box, part_ids=True, retry=False)

    def parts_published_short(self, cells_feats, box, max_m):
        """parts_published of the parts of max_m or less alone (their mapped line's length): only their chains solved
        (roadsys._kept_near: a deck end kept at its profile is one of a short chain's, so the ramps never ask the long
        viaducts' chains solved; asking every chain near each grading query cost the wide corpus +15 % CPU, railramp
        +51 %)."""
        x0, y0, x1, y1 = box
        by = {}
        for feats in cells_feats:
            if feats is None or len(feats) == 0:
                continue
            bs = self.specs_of(feats)
            cand = []
            for i in range(len(feats)):
                if bs[i] is None:
                    continue
                fid = str(feats.ids[i])
                for j, ring in _keyed(self.keys_of, self.parts_of, feats, i):
                    ll = np.asarray(ring, np.float64)
                    if len(ll) < 2:
                        continue
                    c = dmath.cos(math.radians(float(ll[0, 1])))
                    seg = dnp.hypot(np.diff(ll[:, 0]) * c, np.diff(ll[:, 1])) * 111320.0
                    if float(np.sum(seg)) <= max_m:
                        cand.append((fid, j, ring, i))
            if not cand:
                continue
            bb = mapgeom.enu_bounds(feats, self.frame, [c[2] for c in cand]).tolist()
            for (fid, j, ring, i), (emin, emax, nmin, nmax) in zip(cand, bb):
                if emax < x0 - NEAR_M or emin > x1 + NEAR_M or nmax < y0 - NEAR_M or nmin > y1 + NEAR_M:
                    continue
                st = self.cs.store_at(float(ring[0][1]), float(ring[0][0]))
                todo = by.setdefault(st.region, (st, []))[1]
                if all(t[0] != (fid, j) for t in todo):
                    todo.append(((fid, j), feats, i))
        out = []
        for _r, (st, todo) in sorted(by.items()):
            if self.prefer is not None:
                pst = self.prefer.store(st.region)
                solved = [t for t in todo if pst._has(t[0])]
                out += self._map(pst, pst.parts_todo(solved, solved_only=True, part_ids=True, retry=False))
                todo = [t for t in todo if t not in solved]
            out += self._map(st, st.parts_todo(todo, part_ids=True, retry=False))
        return out

    def parts_shaped(self, cells_feats, box):
        """parts() with each part's shape (roadshape, BNE_ROADSHAPE=decks; None without one) as a sixth field, from
        the store its line comes from and mapped as that line is."""
        out = []
        for _r, (st, todo) in sorted(self._todo(cells_feats, box).items()):
            if self.prefer is not None:
                pst = self.prefer.store(st.region)
                solved = [t for t in todo if pst._has(t[0])]
                out += self._map_shaped(pst, pst.parts_todo(solved, solved_only=True, part_ids=True))
                todo = [t for t in todo if t not in solved]
            out += self._map_shaped(st, st.parts_todo(todo, part_ids=True))
        return out

    def _map_shaped(self, st, got):
        # (each part's shape from the very line the store published, the two read as one: _shaped_line)
        mp = None
        out = []
        recs = [getattr(g[2], "shape_rec", None) for g in got]
        for (pid, spec, xy, z, lon), rec in zip(self._map(st, got), recs):
            if rec is not None:
                mp = mp or _Mapper(st.frame, self.frame)
                rec = roadshape.mapped(rec, mp)
            out.append((st._part_id(pid), spec, xy, z, lon, rec))
        return out

    def open_parts(self, cells_feats, box):
        return self._parts(cells_feats, box, open_=True)

    def _stores(self):
        out = list(self.cs.stores.values())
        if self.prefer is not None:
            out += list(self.prefer.stores.values())
        return out

    def _mapped_piers(self, st):
        with st.lock:
            ver = (len(st.piers), sum(len(v) for v in st.piers.values()), len(st.trusses),
                   sum(len(v) for v in st.trusses.values()))
            piers = [q for v in st.piers.values() for q in v]
            beams = [b for v in st.trusses.values() for b in v]
        key = (id(st), st.region)
        with self.lock:
            hit = self._piers.get(key)
        if hit is None or hit[0] != ver:
            mp = _Mapper(st.frame, self.frame)
            hit = (ver, [mp.pier(q) for q in piers], [mp.beam(b) for b in beams])
            with self.lock:
                self._piers[key] = hit
        return hit[1], hit[2]

    def piers_in(self, box):
        x0, y0, x1, y1 = box
        out, seen = [], set()
        for st in self._stores():
            for q in self._mapped_piers(st)[0]:
                k = (round(q[0], 3), round(q[1], 3))
                if box_owns(box, q[0], q[1]) and k not in seen:
                    seen.add(k)
                    out.append(q)
        return out

    def beams_in(self, box):
        x0, y0, x1, y1 = box
        out, seen = [], set()
        for st in self._stores():
            for b in self._mapped_piers(st)[1]:
                mx, my = (b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2
                k = (round(float(mx), 3), round(float(my), 3), round(float(b[0][2]), 3))
                if box_owns(box, mx, my) and k not in seen:
                    seen.add(k)
                    out.append(b)
        return out

    def profiled_ids(self):
        """The part ids whose published heights are their chain's joint profile (BNE_ROADSHAPE=profile, P3b: the sheet's
        couplings held by the solve; roads._sheet_plan pins them no more)."""
        out = set()
        for st in self._stores():
            with st.lock:
                out.update(st._part_id(k) for k in st.__dict__.get("profiled", ()))
        return out

    def profile_records(self):
        """The built outputs (roadshape._built) of the chains this view's stores solved by the joint profile."""
        out = []
        for st in self._stores():
            with st.lock:
                out.extend(st.__dict__.get("profiles", {}).values())
        return out

    def depth_of_part(self, key):
        """(M5) m of structure under part key's road as its chain's solve gave it (None: not solved here)."""
        for st in self._stores():
            with st.lock:
                d = st.__dict__.get("depth", {}).get(key)
            if d is not None:
                return float(d)
        return None

    def kept_of_part(self, key):
        """(M5 round 8) The ends part key's chain solve kept at its profile's heights: ((end, ramp line [(lat, lon)], its
        arc m, dz at its read point, ramp m, half width), ...) (roadsys._keep_ends); () when none or not solved here."""
        for st in self._stores():
            with st.lock:
                got = st.__dict__.get("kept", {}).get(key)
            if got is not None:
                return got
        return ()

    def depth_of(self, fid):
        ds = []
        for st in self._stores():
            with st.lock:
                ds += [d for k, d in st.__dict__.get("depth", {}).items() if st._part_id(k) == fid and d is not None]
        return max(ds) if ds else DECK_FULL_DEPTH

    def _ground(self, xy):
        xy = np.asarray(xy, np.float64)
        la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        return self.frame.geodetic_to_enu(la, lo, np.asarray(self.elev(la, lo), np.float64))[2]

    def _merged(self, name):
        out = {}
        for st in self._stores():
            with st.lock:
                for k, v in getattr(st, name, {}).items():
                    out.setdefault(k, v)
        return out

    heights = property(lambda self: self._merged("heights"))
    mouths = property(lambda self: self._merged("mouths"))
    holes = property(lambda self: self._merged("holes"))

    @property
    def subsea(self):
        """The part ids of every store's solved underwater profiles (TunnelProfiles.subsea)."""
        out = set()
        for st in self._stores():
            with st.lock:
                out |= set(getattr(st, "_boxed", ()) or ())
        return frozenset(out)

    def _sub(self, method, fid, default):
        for st in self._stores():
            with st.lock:
                if any(fid in getattr(st, d, {}) for d in ("heights", "ups", "caps", "mouths")):
                    break
        else:
            st = None
        if st is None:
            return default
        return getattr(st, method)(fid)

    def height(self, fid):
        return self._sub("height", fid, roadmesh.TUNNEL_H)

    def portal_ups(self, fid):
        return self._sub("portal_ups", fid, [roadmesh.PORTAL_FRAME, roadmesh.PORTAL_FRAME])

    def cap_m(self, fid):
        return self._sub("cap_m", fid, (None, None))

    def mouth(self, fid):
        return self._sub("mouth", fid, (True, True))


def wet_run_inside(xy, wet):
    """The longest run (m) of wet points along the line xy that touches neither end: a tunnel under a river (the
    Burnley Tunnel's 70 m under the Yarra, 2 % of its 3.2 km, GitHub #128), not one whose portal is on a bank (Fort
    Pitt's east end 0.6 m "in" the Monongahela). earthfast.wet_run_inside (Rust)."""
    import fast
    fast.require(48, "wet_run_inside")
    return float(fast._ef.wet_run_inside(np.ascontiguousarray(xy, np.float64), np.ascontiguousarray(wet, bool)))


TUNNEL = {"m": "road_asphalt_2lane", "tl": 11.0, "p": 20}     # the road surface in a tunnel (a deck: collides)
LOW_HOLE_M = 3.0            # m from a low arch's ends: its mouths, flat at its floor (arch_raise) and cut away ...
LOW_HOLE_STEP = roadmesh.GRID_M + 0.5  # ... the cut a terrain grid step further (the squares from the floor up to the soil)
TUNNEL_HOLE_MARGIN = 0.5    # m around the tube a portal's terrain hole reaches (above, below and sideways)


def tunnel_hole_mask(parts, u, cx, cy, square, heights=None, mouths=None, subsea=None):
    """Where the terrain block (heights u [iy, ix]: sample (ix, iy) at (cx - half + ix * square, cy - half +
    iy * square), half = n * square / 2) must be a hole for the tunnels `parts` ([(fid, spec, xy, z, lon)]: a
    TunnelProfiles' parts): the samples over a tube's footprint whose ground lies between its floor and its
    vault (+- TUNNEL_HOLE_MARGIN): the portals' openings into the hillside (the ground over the vault stays, as
    does ground under a tube crossing a hollow). subsea: the part ids of solved underwater profiles
    (TunnelProfiles.subsea; their boxes' mouth bands cut too, UNDERWATER_BOX). Pure."""
    import fast
    import roadmesh
    n = u.shape[0]
    half = n * square / 2
    x0, y0 = cx - half, cy - half
    mask = np.zeros(u.shape, bool)
    # twin tunnels (twin_tunnels): their one tube round both reaches over the strip between them too, and its mouths are
    # cut whatever the height (the ground left between the carriageways sloped into the shared opening, its portal face
    # covering what is above)
    parts = list(parts)
    n_own = len(parts)
    parts += [(parts[i][0], parts[i][1]._replace(width=w), mid[:, :2], mid[:, 2], parts[i][4])
              for i, j, mid, w in twin_tunnels([p for p in parts if np.isfinite(np.asarray(p[3])).all()]) if len(mid) >= 2]
    fast.require(88, "tunnel_holes")
    u = np.ascontiguousarray(u, np.float64)
    for k_, (_fid, spec, xy, z, _lon) in enumerate(parts):
        xy = np.asarray(xy, np.float64)
        z = np.asarray(z, np.float64)
        if len(xy) < 2 or not np.isfinite(z).all():
            continue
        hw = spec.width / 2 + roadmesh.TUNNEL_SHOULDER + TUNNEL_HOLE_MARGIN
        th = (heights or {}).get(_fid, roadmesh.TUNNEL_H)       # heights: a low arch's tube (TunnelProfiles.heights)
        low = th < roadmesh.TUNNEL_H - 0.05
        if k_ >= n_own and not low:     # a twin tube's mouths, whatever the height (the low arches' cut, no side reach)
            m0, m1 = (mouths or {}).get(_fid, (True, True))
            mouth_mask = np.zeros(u.shape, bool)
            fast._ef.tunnel_holes(mouth_mask, u, float(x0), float(y0), float(square), np.ascontiguousarray(xy),
                                  np.ascontiguousarray(z), float(hw), float(th), True, bool(m0), bool(m1),
                                  float(TUNNEL_HOLE_MARGIN), float(LOW_HOLE_M + LOW_HOLE_STEP), 0.0, True)
            mask |= mouth_mask
        # the Rust kernel: the samples over the part between its floor and vault (a low arch: its mouths only)
        m0, m1 = (mouths or {}).get(_fid, (True, True))
        # (a low arch: the squares from its flat mouth band, LOW_HOLE_M, up to the soil over its vault)
        # (BNE_ROADSYS=surface, UNDERWATER_BOX: an underwater tunnel's box (subsea: the parts whose underwater profile
        # was solved) has its band cut too, earthfast 654: the band, level with the floor, was terrain under the box's
        # floor, two surfaces at one height at Fort McHenry's mouths (2026-11-26). A part's own floor only: never the
        # strip between twin floors)
        # (t1i, MOUTH_HANDOVER: no band cut: the band's terrain is lowered under the slab from 1.5 squares in and the
        # slab handed over on the lattice before them, mouth_ends)
        band = bool(low and UNDERWATER_BOX and not MOUTH_HANDOVER and subsea and k_ < n_own
                    and str(_fid).split("#")[0] in subsea)
        if band:
            fast.require(667, "tunnel_holes band")
        fast._ef.tunnel_holes(mask, u, float(x0), float(y0), float(square), np.ascontiguousarray(xy),
                              np.ascontiguousarray(z), float(hw), float(th), bool(low), bool(m0), bool(m1),
                              float(TUNNEL_HOLE_MARGIN), float(LOW_HOLE_M if low else LOW_HOLE_M + LOW_HOLE_STEP),
                              float(ARCH_SIDE_M + 1.0), not low, *((True,) if band else ()))
    if MOUTH_HANDOVER and subsea:
        _spare_mouth_ground(mask, parts, n_own, x0, y0, square, heights, mouths, subsea)
    return mask


MOUTH_GROUND_SQUARES = 1.5      # lattice squares in from a box's mouth the ground is the road's (handover.rs D0_SQUARES)


def _spare_mouth_ground(mask, parts, n_own, x0, y0, square, heights, mouths, subsea):
    """(t1k, MOUTH_HANDOVER) mask (tunnel_hole_mask's, in place) with no hole over the ground an underwater box's mouth
    hands over to: from its end line (and out of it) to MOUTH_GROUND_SQUARES lattice squares in, across the tube's
    footprint. The hand-over drops the ground under the slab only from there and clears the slab before it (handover.rs
    zone: the ground is the road there), so a hole there was nothing at all: a crack along the Elbtunnel's north mouths,
    the slab's end 5-20 cm short of the hole's edge. The parts as tunnel_hole_mask reads them (n_own its own, the rest
    twin tubes' midlines)."""
    import roadmesh
    ny, nx = mask.shape
    for k_, (fid, spec, xy, z, _lon) in enumerate(parts):
        pid = str(fid).split("#")[0]
        th = (heights or {}).get(fid, roadmesh.TUNNEL_H)
        if pid not in subsea or th >= roadmesh.TUNNEL_H - 0.05:
            continue
        xy = np.asarray(xy, np.float64)[:, :2]
        if len(xy) < 2 or not np.isfinite(xy).all():
            continue
        hw = spec.width / 2 + roadmesh.TUNNEL_SHOULDER + TUNNEL_HOLE_MARGIN
        m0, m1 = (mouths or {}).get(fid, (True, True))
        for on, line in ((m0, xy), (m1, xy[::-1])):
            if not on:
                continue
            d = line[1:] - line[0]
            far = np.flatnonzero(dnp.hypot(d[:, 0], d[:, 1]) > 0.5)
            if not len(far):
                continue
            tin = d[far[0]] / float(dnp.hypot(*d[far[0]]))      # (into the box)
            p = line[0]
            reach = hw + MOUTH_GROUND_SQUARES * square + 2.0
            i0 = max(int(np.floor((p[0] - reach - x0) / square)), 0)
            i1 = min(int(np.ceil((p[0] + reach - x0) / square)), nx - 1)
            j0 = max(int(np.floor((p[1] - reach - y0) / square)), 0)
            j1 = min(int(np.ceil((p[1] + reach - y0) / square)), ny - 1)
            if i1 < i0 or j1 < j0:
                continue
            gx = x0 + np.arange(i0, i1 + 1) * square
            gy = y0 + np.arange(j0, j1 + 1) * square
            qx, qy = np.meshgrid(gx - p[0], gy - p[1])
            along = qx * tin[0] + qy * tin[1]
            lat = np.abs(qx * tin[1] - qy * tin[0])
            spare = (along < MOUTH_GROUND_SQUARES * square) & (along > -reach) & (lat <= hw)
            mask[j0:j1 + 1, i0:i1 + 1] &= ~spare


ARCH_SIDE_M = 1.0           # m beside a low arch's tube its soil is raised too
ARCH_SOIL_MIN = 0.6         # m of ground kept over a low arch's vault (arch_raise)


def arch_raise(parts, heights, px, py, z, mouths=None, handover_parts=None):
    """z (ground heights at the anchor-frame points px, py) raised over the low arches among parts (TunnelProfiles
    parts; heights: their tubes, TunnelProfiles.heights) to ARCH_SOIL_MIN over the vault, beside it too, but for
    their mouths (LOW_HOLE_M, cut there by tunnel_hole_mask): the ground dipping into a low tube near its mouths
    made one-sided terrain triangles from the road's level up to the soil, seen as dark wedges in the opening from
    outside (Central Park, 2026-10-17). Pure."""
    import fast
    import roadmesh
    base = np.ascontiguousarray(z, np.float64)
    z = base.copy()
    aprons = []
    fast.require(0, "arch_raise_part")
    px = np.ascontiguousarray(px, np.float64)
    py = np.ascontiguousarray(py, np.float64)
    for fid, spec, xy, zf, _lon in parts:
        th = (heights or {}).get(fid)
        if th is None or th >= roadmesh.TUNNEL_H - 0.05:
            continue
        xy = np.asarray(xy, np.float64)
        zf = np.asarray(zf, np.float64)
        if len(xy) < 2 or not np.isfinite(zf).all():
            continue
        hw = spec.width / 2 + roadmesh.TUNNEL_SHOULDER + ARCH_SIDE_M
        # the Rust kernel (per part) on the points in its box
        m0, m1 = (mouths or {}).get(fid, (True, True))
        handover = handover_parts and str(fid).split("#")[0] in handover_parts
        if handover:
            for on, end, nb in ((m0, 0, 1), (m1, -1, -2)):
                if on:
                    aprons.append((*xy[end], zf[end], *xy[nb], zf[nb], hw))
        lo, hi = xy.min(0) - hw, xy.max(0) + hw
        k = np.flatnonzero((px >= lo[0]) & (px <= hi[0]) & (py >= lo[1]) & (py <= hi[1]))
        if len(k):
            zk = np.ascontiguousarray(z[k])
            fast._ef.arch_raise_part(zk, np.ascontiguousarray(px[k]), np.ascontiguousarray(py[k]),
                                     np.ascontiguousarray(xy), np.ascontiguousarray(zf), float(hw), float(th),
                                     float(ARCH_SOIL_MIN), float(LOW_HOLE_M), bool(m0), bool(m1),
                                     *((0.0,) if handover else ()))
            z[k] = zk
    if aprons:
        fast.require(669, "tunnel_mouth_aprons")
        fast._ef.tunnel_mouth_aprons(z, base, px, py, np.asarray(aprons, np.float64), float(LOW_HOLE_M))
    return z


def tunnel_floor_at(parts, x, y):
    """The floor height of the tunnel tubes among parts ([(fid, spec, xy, z, lon)]) over the point (x, y), the lowest
    one, or None outside them (within the road's half width + roadmesh.TUNNEL_SHOULDER). Pure."""
    import roadmesh
    best = None
    p = np.array([x, y], np.float64)
    for _fid, spec, xy, z, _lon in parts:
        xy = np.asarray(xy, np.float64)
        z = np.asarray(z, np.float64)
        if len(xy) < 2 or not np.isfinite(z).all():
            continue
        hw = spec.width / 2 + roadmesh.TUNNEL_SHOULDER
        a, b = xy[:-1], xy[1:]
        ab = b - a
        L2 = np.maximum((ab * ab).sum(1), 1e-12)
        t = np.clip(((p - a) * ab).sum(1) / L2, 0.0, 1.0)
        d = dnp.hypot(*(a + t[:, None] * ab - p).T)
        j = int(np.argmin(d))
        if d[j] <= hw:
            f = float(z[j] + t[j] * (z[j + 1] - z[j]))
            best = f if best is None else min(best, f)
    return best


# (BNE_ROADSYS=surface, t1i) An underwater box's mouth hands its floor slab over to the ground as a deck end does
# (native/roadsys handover.rs, the bridges' kernels): the mouth is a ground end of the slab (mouth_ends), the ground
# under its first metres lowered (mouth_drop: handover's drop, from 1.5 lattice squares in; every evaluator of the
# physics ground, block_arch_raise) and the slab rebuilt round the mouth on the anchor's lattice (blockworker.
# _deck_handover's second pass: cleared over the squares before the drop, lattice polygons from the terrain's own
# nodes to the slab, the end's mismatch faded out over handover.BLEND_M). The mouth band keeps its terrain (no band
# cut, tunnel_hole_mask): the slab's straight end crossed the terrain's 1 m squares, a saw of floor over ground and
# of ground showing beside it at every box mouth (70-290 lips over 5 mm and 6-18 m2 of two surfaces at one height at
# the Baltimore mouths), and the floor met its approach as each was planned, up to 0.23 m apart (2026-11-27).
MOUTH_HANDOVER = UNDERWATER_BOX and roadsys.STRUCTURES
MOUTH_REACH_M = 30.0        # m round a box its mouths' ends and the ground roads beside them are read (handover.REACH_M
                            # + a half width + its JOIN_M, well inside)
MOUTH_STUB_M = 12.0         # m: the way out of a mouth as a ground part of its own (handover.STUB_M and more: an end
                            # at every mouth, whatever the map's cells hold of its approach)
_MOUTH_LOCK = threading.Lock()
_MOUTH_MEMO = OrderedDict()


def mouth_ends(tunnels, cell_fn, frame, box):
    """(MOUTH_HANDOVER) earthfast.RoadsysEnds of the underwater boxes' mouths near the frame box (x0, y0, x1, y1), or
    None (none there): each low sub-part of a solved underwater part a deck part (its half width the road's), a mouth
    (tunnels.mouths) its ground end by a MOUTH_STUB_M stub straight out of it; the ground roads and the tunnels' open
    sections of the cells within MOUTH_REACH_M ground parts (a neighbour's approach beside a mouth keeps its ground:
    staggered portals). A point's drop is the same whichever box asks: an end reaches handover.REACH_M and its half
    width, and every caller reads MOUTH_REACH_M round its own points. Raises as the cells' and the profiles' reads do
    (the caller faults)."""
    if not MOUTH_HANDOVER or tunnels is None or not _subsea_of(tunnels):
        return None
    import heightmap
    x0, y0, x1, y1 = box
    reg = (x0 - MOUTH_REACH_M, y0 - MOUTH_REACH_M, x1 + MOUTH_REACH_M, y1 + MOUTH_REACH_M)
    la, lo, _ = frame.enu_to_geodetic(np.array([reg[0], reg[2], reg[2], reg[0]]), np.array([reg[1], reg[1], reg[3], reg[3]]),
                                      np.zeros(4))
    keys = sorted(mapcells.cells_for_bbox(float(np.min(la)), float(np.min(lo)), float(np.max(la)), float(np.max(lo))),
                  key=str)
    cells = [cell_fn(k) for k in keys]
    parts = tunnels.parts(cells, reg)
    subsea = _subsea_of(tunnels)
    if not parts or not subsea:
        return None
    mouths = getattr(tunnels, "mouths", None) or {}
    heights = getattr(tunnels, "heights", None) or {}
    rec = getattr(tunnels, "holes", None) or {}     # (T1: a record's section keeps its own holes, from the portal's plane)
    br, gr = [], []
    for fid, spec, xy, z, _lon in sorted(parts, key=lambda q: str(q[0])):
        th = heights.get(fid)
        if str(fid).split("#")[0] not in subsea or th is None or th >= roadmesh.TUNNEL_H - 0.05 or fid in rec:
            continue
        xy = np.ascontiguousarray(np.asarray(xy, np.float64)[:, :2])
        if len(xy) < 2 or not np.isfinite(np.asarray(z, np.float64)).all() or not np.isfinite(xy).all():
            continue
        hw = float(spec.width) / 2
        br.append((xy, hw))
        m = mouths.get(fid, (True, True))
        for at, on in ((0, m[0]), (-1, m[1])):
            if not on:
                continue
            line = xy if at == 0 else xy[::-1]
            d = line[1:] - line[0]
            far = np.flatnonzero(dnp.hypot(d[:, 0], d[:, 1]) > 0.5)
            if not len(far):
                continue
            t = d[far[0]] / float(dnp.hypot(*d[far[0]]))
            gr.append((np.ascontiguousarray(np.stack([line[0], line[0] - t * MOUTH_STUB_M])), hw))
    if not br:
        return None
    key = (roadsys._frame_key(frame), tuple(map(id, cells)), tuple(round(float(v), 3) for v in reg),
           hashlib.sha1(b"".join(a.tobytes() for a, _h in br + gr)).hexdigest(), float(heightmap.SQUARE))
    with _MOUTH_LOCK:
        got = _MOUTH_MEMO.get(key)
        if got is not None:
            _MOUTH_MEMO.move_to_end(key)
            return got[0]
    rows, seen = [], set()
    for feats in cells:
        if feats is None or not len(feats):
            continue
        for kind, fid, j, ll, hw in roadsys._end_rows(feats):
            if kind in ("g", "G") and (fid, j) not in seen and len(ll) >= 2:
                seen.add((fid, j))
                rows.append((ll, hw))
    for xy, (_ll, hw) in zip(roadsys._to_frame_many(frame, [r[0] for r in rows]), rows):
        if not (xy[:, 0].max() < reg[0] or xy[:, 0].min() > reg[2] or xy[:, 1].max() < reg[1] or xy[:, 1].min() > reg[3]):
            gr.append((xy, float(hw)))
    if hasattr(tunnels, "open_parts"):
        for _fid, spec, xy, _z, _lon in tunnels.open_parts(cells, reg):
            xy = np.ascontiguousarray(np.asarray(xy, np.float64)[:, :2])
            if len(xy) >= 2 and np.isfinite(xy).all():
                gr.append((xy, float(spec.width) / 2))
    fast.require(roadsys.STRUCTURES_KERNEL, "the box mouths' hand-over")
    ends = fast._ef.RoadsysEnds(br, gr, [], float(heightmap.SQUARE))
    with _MOUTH_LOCK:
        _MOUTH_MEMO[key] = (ends, cells)        # (the cells kept: their ids stay theirs)
        while len(_MOUTH_MEMO) > 32:
            _MOUTH_MEMO.popitem(last=False)
    return ends


MOUTH_TOPS_M = 24.0         # m of a box's floor from each mouth given as the hand-over's reference top (handover.REACH_M
                            # and its blend, and more)


def mouth_tops(tunnels, cell_fn, frame, box):
    """(MOUTH_HANDOVER) (k, 9) the floors of mouth_ends' boxes near box as faces (three points each, the frame's x / y
    and the floor's height), MOUTH_TOPS_M in from each mouth across the road's width: the whole slab's top for the
    hand-over of one tile's piece of it (handover.rs ZoneRef: the floor slab is the tube's floor line). None: none."""
    if not MOUTH_HANDOVER or tunnels is None or not _subsea_of(tunnels):
        return None
    x0, y0, x1, y1 = box
    reg = (x0 - MOUTH_REACH_M, y0 - MOUTH_REACH_M, x1 + MOUTH_REACH_M, y1 + MOUTH_REACH_M)
    la, lo, _ = frame.enu_to_geodetic(np.array([reg[0], reg[2], reg[2], reg[0]]), np.array([reg[1], reg[1], reg[3], reg[3]]),
                                      np.zeros(4))
    keys = sorted(mapcells.cells_for_bbox(float(np.min(la)), float(np.min(lo)), float(np.max(la)), float(np.max(lo))),
                  key=str)
    parts = tunnels.parts([cell_fn(k) for k in keys], reg)
    subsea = _subsea_of(tunnels)
    mouths = getattr(tunnels, "mouths", None) or {}
    heights = getattr(tunnels, "heights", None) or {}
    rec = getattr(tunnels, "holes", None) or {}
    out = []
    for fid, spec, xy, z, _lon in sorted(parts or (), key=lambda q: str(q[0])):
        th = heights.get(fid)
        if str(fid).split("#")[0] not in (subsea or ()) or th is None or th >= roadmesh.TUNNEL_H - 0.05 or fid in rec:
            continue
        xy = np.asarray(xy, np.float64)[:, :2]
        z = np.asarray(z, np.float64)
        if len(xy) < 2 or not np.isfinite(z).all() or not np.isfinite(xy).all():
            continue
        hw = float(spec.width) / 2 + BOX_FLOOR_PAD_M        # (the slab's own width: _tunnel_chunks)
        m = mouths.get(fid, (True, True))
        for at, on in ((0, m[0]), (-1, m[1])):
            if not on:
                continue
            pl, zl = (xy, z) if at == 0 else (xy[::-1], z[::-1])
            sl = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(pl, axis=0).T))]
            n = int(np.searchsorted(sl, MOUTH_TOPS_M)) + 1
            pl, zl = pl[:max(n, 2)], zl[:max(n, 2)]
            d = np.diff(pl, axis=0)
            dl = np.maximum(dnp.hypot(d[:, 0], d[:, 1]), 1e-9)
            t = np.vstack([d / dl[:, None], (d / dl[:, None])[-1:]])
            nr = np.column_stack([-t[:, 1], t[:, 0]]) * hw
            L, R = np.column_stack([pl + nr, zl]), np.column_stack([pl - nr, zl])
            for i in range(len(pl) - 1):        # (counter-clockwise seen from above: up faces)
                out.append(np.concatenate([R[i], R[i + 1], L[i + 1]]))
                out.append(np.concatenate([R[i], L[i + 1], L[i]]))
    return np.ascontiguousarray(np.asarray(out, np.float64).reshape(-1, 9)) if out else None


def mouth_drop(tunnels, cell_fn, frame, la, lo, box):
    """(MOUTH_HANDOVER) m the physics ground at the points (la, lo) is lowered by under the first metres of the
    underwater boxes' floors (mouth_ends' drops), shaped as la; None where there is none."""
    ends = mouth_ends(tunnels, cell_fn, frame, box)
    if ends is None or not ends.count():
        return None
    la = np.asarray(la, np.float64)
    e, n, _u = frame.geodetic_to_enu(la.ravel(), np.asarray(lo, np.float64).ravel(), 0.0)
    d = np.asarray(ends.drops(np.ascontiguousarray(np.asarray(e, np.float64).ravel()),
                              np.ascontiguousarray(np.asarray(n, np.float64).ravel())), np.float64)
    return d.reshape(la.shape) if d.any() else None


def block_arch_raise(tunnels, cell_fn, frame, la, lo, z, box):
    """arch_raise for ground heights at the points (la, lo) of a block in the anchor-frame box (x0, y0, x1, y1),
    the tunnels from the map cells under it. z as it was when the cells are not at hand. BNE_ROADSYS=structures: then
    the ground under the decks' ground ends lowered (roadsys.handover_drop: every evaluator of the physics ground is
    one of this function's callers, so the blocks, the skins and the decks' hand-over agree node for node);
    BNE_ROADSYS=surface: and nowhere over a deck's soffit less 0.3 m (roadsys.ground_cut)."""
    z = _block_arch_raise(tunnels, cell_fn, frame, la, lo, z, box)
    if roadsys.STRUCTURES:
        try:
            z = roadsys.ground_cut(frame, cell_fn, la, lo, z, box)
        except Exception as ex:     # no drop rather than no ground (nothing built with it kept)
            (log.debug if isinstance(ex, OSError) else log.warning)("deck ends' hand-over: %s: %s", type(ex).__name__, ex)
            import revisit
            revisit.fault()
    if MOUTH_HANDOVER:
        try:
            d = mouth_drop(tunnels, cell_fn, frame, la, lo, box)
            if d is not None:
                z = np.asarray(z, np.float64) - d.reshape(np.shape(z))
        except Exception as ex:     # no drop rather than no ground (nothing built with it kept)
            (log.debug if isinstance(ex, OSError) else log.warning)("box mouths' hand-over: %s: %s", type(ex).__name__, ex)
            import revisit
            revisit.fault()
    return z


def _block_arch_raise(tunnels, cell_fn, frame, la, lo, z, box):
    try:
        x0, y0, x1, y1 = box
        cla, clo, _ = frame.enu_to_geodetic(np.array([x0, x1]), np.array([y0, y1]), np.zeros(2))
        keys = mapcells.cells_for_bbox(float(cla.min()), float(clo.min()), float(cla.max()), float(clo.max()))
        cells = []
        for key in keys:
            try:
                cells.append(cell_fn(key))
            except Exception:
                cells.append(None)
        parts = tunnels.parts(cells, box)
        if not parts or not tunnels.heights:
            return z
        e, n, _ = frame.geodetic_to_enu(np.asarray(la, np.float64).ravel(), np.asarray(lo, np.float64).ravel(), 0.0)
        return arch_raise(parts, tunnels.heights, np.asarray(e), np.asarray(n),
                          np.asarray(z, np.float64).ravel(), getattr(tunnels, "mouths", None),
                          _subsea_of(tunnels) if MOUTH_HANDOVER else None).reshape(np.shape(z))
    except Exception as ex:         # no raise rather than no block (a network error quietly; a bug where it shows)
        (log.debug if isinstance(ex, OSError) else log.warning)("arch raise: %s: %s", type(ex).__name__, ex)
        import revisit
        revisit.fault()             # (ground built without its arches is not kept: blockcache.py)
        return z


def _subsea_of(tunnels):
    """The part ids of a TunnelProfiles' (or a ChainView's stores') solved underwater profiles, for tunnel_hole_mask's
    box mouth bands (UNDERWATER_BOX only: None otherwise, as before)."""
    if not UNDERWATER_BOX:
        return None
    return getattr(tunnels, "subsea", None)


def block_tunnel_holes(tunnels, cell_fn, frame, keep, cx, cy, square, rail_parts=None):
    """tunnel_hole_mask for a terrain block being built (heightmap.generate's keep: lat, lon, u), its tunnels from
    the map cells under it (cell_fn(key) -> roads Features) through the anchor's TunnelProfiles. rail_parts: box ->
    railways.tunnel_hole_parts, the railway tunnels' portals cut as well (BNE_RAIL_TUNNELS)."""
    lat, lon, u = keep["lat"], keep["lon"], keep["u"]
    keys = mapcells.cells_for_points(lat, lon)
    cells = []
    for k in keys:
        try:
            cells.append(cell_fn(k))
        except Exception as e:      # a cell not at hand (offline, a network error): no tunnels from it this time
            log.debug("tunnel holes: cell %s: %s: %s", k, type(e).__name__, e)
            cells.append(None)
    half = u.shape[0] * square / 2
    box = (cx - half, cy - half, cx + half, cy + half)
    rail = []
    if rail_parts is not None:
        try:
            rail = rail_parts(box)
        except Exception as e:      # no railway tunnels' holes rather than no block
            log.warning("rail tunnel holes: %s: %s", type(e).__name__, e)
    try:
        parts = tunnels.parts(cells, box)
    except Exception as e:          # a chain's other cells not at hand (offline): no holes this time
        (log.debug if isinstance(e, OSError) else log.warning)("tunnel holes: %s: %s", type(e).__name__, e)
        parts = []
        if not rail:
            return None
    if not parts and not rail:
        return None
    mask = None
    if parts and roadsys.TUNNELS:
        # (T1: the record's sections cut by its hole rule, only where a tube enters a hill; the legacy rule for the rest)
        import tunnelrec
        half_ = u.shape[0] * square / 2
        mask = np.zeros(u.shape, bool)
        rest = tunnelrec.holes(mask, u, cx - half_, cy - half_, square, parts, getattr(tunnels, "heights", None),
                               getattr(tunnels, "holes", {}) or {})
        if rest:
            mask |= tunnel_hole_mask(rest, u, cx, cy, square, getattr(tunnels, "heights", None),
                                     getattr(tunnels, "mouths", None), _subsea_of(tunnels))
        if mask.any():
            mask = spare_carriageways(mask, parts, cells, frame, cx, cy, square)
    elif parts:
        mask = tunnel_hole_mask(parts, u, cx, cy, square, getattr(tunnels, "heights", None),
                                getattr(tunnels, "mouths", None), _subsea_of(tunnels))
        if mask is not None and mask.any():
            mask = spare_carriageways(mask, parts, cells, frame, cx, cy, square)
    if rail:
        import railways
        rm = railways.tunnel_hole_mask(rail, u, cx, cy, square)
        mask = rm if mask is None else (mask | rm)
    return mask


HOLE_ROAD_MARGIN = 0.3      # m past another road's carriageway no tunnel hole is cut (spare_carriageways)
HOLE_JOIN_M = 3.0           # m: a road with an end this near a tunnel part's end is its approach (its mouth cut)


def spare_carriageways(mask, parts, cells, frame, cx, cy, square):
    """mask with the hole samples inside the carriageway of a ground road that is not the tunnel's (another feature, not
    an approach joined at a mouth) filled again: a portal's opening reaching into a road beside or over it left a hole in
    its lanes (GitHub #450, the A-7 near Málaga, a 2 m drop at the edge of a carriageway beside an underpass's mouth)."""
    import fast
    own = {str(p[0]).split("#")[0] for p in parts}
    ends = np.array([np.asarray(p[2], np.float64)[k, :2] for p in parts for k in (0, -1) if len(p[2])], np.float64)
    others = []
    for feats in cells:
        if feats is None or len(feats) == 0:
            continue
        rs = road_specs(feats)
        for i, sp in enumerate(rs):
            fid = str(feats.ids[i])
            if sp is None or sp.kind not in BUILT or fid in own:
                continue
            for ring in ground_parts(feats, i):
                e, n = mapgeom.enu_xy(feats, frame, ring)
                xy = np.c_[e, n]
                if len(xy) < 2:
                    continue
                if len(ends) and min(float(np.min(dnp.hypot(*(ends - xy[0]).T))),
                                     float(np.min(dnp.hypot(*(ends - xy[-1]).T)))) < HOLE_JOIN_M:
                    continue            # (its approach: the mouth is cut into it)
                others.append((fid, sp.width / 2, xy))
    if not others:
        return mask
    oth = fast.Others(others)
    n = mask.shape[0]
    x0, y0 = cx - n * square / 2, cy - n * square / 2
    out = mask.copy()
    for iy, ix in zip(*np.nonzero(mask)):
        if not oth.clear((x0 + ix * square, y0 + iy * square), None, HOLE_ROAD_MARGIN):
            out[iy, ix] = False
    return out


WALL_STEP = 2.0         # m between a retaining wall's points
BACK_TOP_OVER_M = 3.0   # m a wall's top may rise over its capped height (grading.wall_max_h) at its back edge
WALL_PROBE_M = 1.0      # m beyond the cut's foot (grading.WALL_T_M) where the natural ground's height is read
WALL_TOP_M = 0.15       # m the wall stands over the ground behind it
WALL_FOOT_M = 0.3       # m it reaches under the road
WALL_FULL = 0.9         # the graded ground this share of the way up to the natural ground behind a wall: its top ends
                        # there ...
WALL_THICK_MIN_M = 1.0  # ... at least this deep and at most WALL_THICK_MAX_M
WALL_THICK_MAX_M = 3.5
WALL_OTHER_GAP_M = 0.3  # m a wall's top keeps from another road's carriageway
WALL_TAPER_M = 8.0      # m at each end of a wall over which it comes down ...
WALL_TAPER_LOW_M = 0.6  # ... to this over the road
WALL_SLAB_DZ = 0.8      # m the ground behind a wall may fall under its top before the top ends there ...
WALL_COPING_MIN_M = 0.5  # ... at least its coping
WALL_DIAG_M = 1.45 * roadmesh.GRID_M  # the terrain lattice's diagonal (heightmap.SQUARE)
# a major road's cutting is walled in concrete (Munich's McGraw-Graben, Mapillary 2026-10-21), a smaller road's in stone
# (Central Park's transverses)
CONCRETE_WALL_CLASSES = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link"}
NON_PUBLIC_UNDER = {"footway", "path", "steps", "corridor", "bridleway", "cycleway", "pedestrian"}   # (_lanes_in_box)


DIP_GRADE_MAX = 0.05        # m/m: a dipped tube floor falls from its portal no steeper than this (TUNNEL_GRADE) ...
DIP_CURV_MAX = 0.004        # 1/m: ... nor bends sharper than this (a smoothstep's end: 0.4 g at 70 mph)
CLEAR_MAJOR_M = 4.5         # m a motor road's tube clears over its carriageway (tube_clearance) ...
CLEAR_MINOR_M = 4.25        # ... a minor road's ...
CLEAR_CYCLE_M = 2.5         # ... a cycleway's ...
CLEAR_FOOT_M = 2.3          # ... a footway's (the way's mapped maxheight in place of all of these)
MAJOR_CLEAR_CLASSES = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary",
                       "secondary_link"}
FOOT_CLASSES = {"footway", "path", "pedestrian", "steps", "bridleway", "corridor"}


def tube_clearance(spec, maxheight=None):
    """(t1k) m a tube must clear over the carriageway of road spec: the way's mapped height limit (maxheight) when it has
    one, else CLEAR_MAJOR_M for a major road, CLEAR_CYCLE_M / CLEAR_FOOT_M for a cycleway / a footway, CLEAR_MINOR_M
    for the rest."""
    if maxheight is not None and np.isfinite(maxheight) and maxheight > 0:
        return float(maxheight)
    cls = getattr(spec, "cls", None)
    if cls in MAJOR_CLEAR_CLASSES:
        return CLEAR_MAJOR_M
    if cls == "cycleway":
        return CLEAR_CYCLE_M
    if cls in FOOT_CLASSES:
        return CLEAR_FOOT_M
    return CLEAR_MINOR_M


def arch_edge_clear(th, width):
    """m a low arch th tall (roadmesh._tunnel_section low: a segmental vault rising LOW_RISE of th from its walls, the
    walls roadmesh.TUNNEL_SHOULDER past the carriageway) clears over the edges of a carriageway width wide."""
    import roadmesh
    hw = width / 2 + roadmesh.TUNNEL_SHOULDER
    rise = roadmesh.LOW_RISE * th
    if rise <= 0:
        return th
    r = (hw * hw + rise * rise) / (2 * rise)
    x = width / 2
    return th - r + math.sqrt(max(r * r - x * x, 0.0))


def tube_height_for(spec, th, maxheight=None):
    """(t1k, MAPPED_RANGES) The tube height (floor to vault, under roadmesh.TUNNEL_H) that clears spec's carriageway by
    tube_clearance over its edges: a major road's low tube is a flat-roofed box (roadmesh.tunnel: concrete), its height
    the clearance; anyone else's a segmental arch, as tall as clears the edges (arch_edge_clear rises with th: bisection,
    40 halvings). th itself where it clears already."""
    import roadmesh
    import portals
    if spec is None:
        return th
    c = tube_clearance(spec, maxheight)
    w = float(spec.width)
    if spec.cls in CONCRETE_WALL_CLASSES and portals.ON:
        return float(min(max(th, c), roadmesh.TUNNEL_H))
    if arch_edge_clear(th, w) >= c:
        return th
    lo, hi = float(th), float(roadmesh.TUNNEL_H)
    if arch_edge_clear(hi, w) < c:
        return hi
    for _ in range(40):
        mid = (lo + hi) / 2
        if arch_edge_clear(mid, w) >= c:
            hi = mid
        else:
            lo = mid
    return float(hi)


def dip_floor(s, floor, a, b, depth, pinned):
    """(t1k) floor (along arc s) with samples a..b (a covered section) depth lower, the floor easing down to it from the
    part's ends by smoothsteps within DIP_GRADE_MAX and DIP_CURV_MAX, or None: it cannot (an end a joint inside the
    tunnel, pinned; a section too near its portals for that depth). The portals keep their heights."""
    s = np.asarray(s, np.float64)
    if depth <= 0:
        return floor
    if pinned[0] or pinned[1] or len(s) < 3:
        return None
    r0, r1 = float(s[a] - s[0]), float(s[-1] - s[b])
    need = max(1.5 * depth / DIP_GRADE_MAX, math.sqrt(6.0 * depth / DIP_CURV_MAX))
    if r0 < need or r1 < need:
        return None
    u0 = np.clip((s - s[0]) / r0, 0.0, 1.0)
    u1 = np.clip((s[-1] - s) / r1, 0.0, 1.0)
    f = np.minimum(u0 * u0 * (3.0 - 2.0 * u0), u1 * u1 * (3.0 - 2.0 * u1))
    return np.asarray(floor, np.float64) - depth * f
WALL_EVEN_N = 2         # a wall's top as deep as its deepest within this many WALL_STEPs either side
WALL_STEP_UP_M = 0.5     # m the graded ground climbs over the road where a wall's face goes (short of the core's edge)


WALL_KEEP_M = 1.2       # m: a wall goes on while the cut stays this deep (it starts at grading.WALL_CUT_M) ...
WALL_GAP_N = 3          # ... over gaps of up to this many WALL_STEPs, and none shorter than WALL_MIN_N (the cut's depth
WALL_MIN_N = 3          # wavered round 2 m: stubs of wall with gaps, the 97th Street Transverse, 2026-10-17)
# A wall stands only where the graded ground behind its face climbs at least this steeply (m per m, its median over
# the wall; across WALL_STEEP_SPAN from 1 m in front of the face): the step the grading cut. A natural bank the
# terrain already draws as a slope is no cutting: a 1.5 m concrete wall stood in front of a low eroded bank beside
# US-163 in Utah (its ground rose 0.4-1.2 m per m; Munich's McGraw-Graben's cut walls 5-9, measured 2026-10-29)
WALL_STEEP = 2.0
WALL_STEEP_SPAN = (-1.0, 6.0)


def _wall_runs(cut):
    """Which samples along one side of a road get a wall, from the cut's depth there (m). Pure."""
    import grading
    cut = np.asarray(cut, np.float64)
    keep = cut > WALL_KEEP_M
    out = np.zeros(len(cut), bool)
    i = 0
    while i < len(cut):                     # runs over WALL_KEEP_M that reach WALL_CUT_M somewhere
        if not keep[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(cut) and keep[j + 1]:
            j += 1
        if (cut[i:j + 1] > grading.WALL_CUT_M).any():
            out[i:j + 1] = True
        i = j + 1
    i = 0
    while i < len(out):                     # runs shorter than WALL_MIN_N dropped ...
        if not out[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(out) and out[j + 1]:
            j += 1
        if j - i + 1 < WALL_MIN_N:
            out[i:j + 1] = False
        i = j + 1
    idx = np.flatnonzero(out)               # ... then gaps of up to WALL_GAP_N filled
    for a, b in zip(idx[:-1], idx[1:]):
        if 1 < b - a <= WALL_GAP_N + 1:
            out[a:b] = True
    return out


WALL_DECK_MARGIN_M = 3.0    # m beyond a bridge deck's edge where a road under it gets no retaining wall ...
WALL_DECK_OVER_M = 2.0      # ... a deck this far over the road (an overpass, not the road's own approach)
WALL_UNDER_DECK_ON = os.environ.get("BNE_WALL_UNDER_DECK", "on") != "off"   # walls under a deck, up to its underside
WALL_DECK_UNDER_M = 2.2     # m a deck's girders and slab reach under its surface (roadmesh.DECK_DEPTH + GIRDER_D)
WALL_DECK_REACH_M = 1.0     # m beyond a deck's edge its underside caps a wall (the face line, not the road's centre)
WALL_UNDER_MIN_H_M = 2.0    # m: a wall under a deck stands at least this over the road, else none (a low deck)


def _deck_floor(xy, z, decks):
    """Per point xy (k, 2) at road heights z (k,): the underside (m) of the lowest bridge deck over it (deck chunks:
    "n" points [x, y, z], "w" m; within half its width + WALL_DECK_REACH_M of its nearest segment, WALL_DECK_OVER_M
    or more over z), +inf where none (earthfast.deck_floor: a numpy round per chunk was ~1.5 % of a road tile set's
    CPU, I-83 Baltimore 2026-11-12). Pure."""
    import fast
    xy = np.asarray(xy, np.float64).reshape(-1, 2)
    z = np.asarray(z, np.float64)
    pack = _deck_floor_pack(decks)
    if pack is None or not len(xy):
        return np.full(len(xy), np.inf)
    fast.require(240, "deck_floor")
    return np.asarray(fast._ef.deck_floor(np.ascontiguousarray(xy), np.ascontiguousarray(z), *pack,
                                          float(WALL_DECK_OVER_M), float(WALL_DECK_UNDER_M)), np.float64)


_DECK_FLOOR_PACK = [(None, None)]   # [(the decks list, its packed arrays)]: one tile's walls ask with the same list


def _deck_floor_pack(decks):
    """(points (n, 3), starts (C + 1,), reach (C,): half the width + WALL_DECK_REACH_M) of the deck chunks, or None."""
    if not decks:
        return None
    last = _DECK_FLOOR_PACK[0]
    if last[0] is decks:
        return last[1]
    ns = [np.asarray(ch["n"], np.float64)[:, :3] for ch in decks]
    pts = np.ascontiguousarray(np.concatenate(ns)) if ns else np.zeros((0, 3))
    starts = np.r_[0, np.cumsum([len(n) for n in ns])].astype(np.int64)
    reach = np.array([float(ch.get("w") or 0) / 2 + WALL_DECK_REACH_M for ch in decks], np.float64)
    pack = (pts, starts, reach)
    _DECK_FLOOR_PACK[0] = (decks, pack)
    return pack


def _under_decks(xy, z, decks):
    """Which points xy (k, 2) at road heights z lie under a bridge deck (deck chunks: "n" points [x, y, z], "w" m):
    within its half width + WALL_DECK_MARGIN_M of its nearest segment and the deck WALL_DECK_OVER_M or more over them
    (earthfast.under_decks). Pure."""
    import fast
    xy = np.asarray(xy, np.float64).reshape(-1, 2)
    pack = _deck_pack(decks)
    if pack is None or not len(xy):
        return np.zeros(len(xy), bool)
    fast.require(74, "under_decks")
    return np.asarray(fast._ef.under_decks(np.ascontiguousarray(xy), np.ascontiguousarray(np.asarray(z, np.float64)),
                                           *pack, float(WALL_DECK_OVER_M)), bool)


_DECK_PACK = [(None, None)]     # [(the decks list, its packed arrays)]: one tile's walls ask with the same list


def _deck_pack(decks):
    """(points (n, 3), starts (C + 1,), reach (C,)) of the deck chunks with 2 points or more, or None."""
    if not decks:
        return None
    last = _DECK_PACK[0]
    if last[0] is decks:
        return last[1]
    ns = [np.asarray(ch["n"], np.float64)[:, :3] for ch in decks]
    keep = [k for k, n in enumerate(ns) if len(n) >= 2]
    pack = None
    if keep:
        pts = np.ascontiguousarray(np.concatenate([ns[k] for k in keep]))
        starts = np.r_[0, np.cumsum([len(ns[k]) for k in keep])].astype(np.int64)
        reach = np.array([float(decks[k].get("w") or 0) / 2 + WALL_DECK_MARGIN_M for k in keep], np.float64)
        pack = (pts, starts, reach)
    _DECK_PACK[0] = (decks, pack)
    return pack


def _off_wall_tops(chunks, walls):
    """chunks with the ground roads' surfaces and lines cut away over the retaining walls' tops (a path on the bank
    above a cutting lay on the lattice's low strip under the top, in patches through it, Munich's McGraw-Graben).
    Decks, tunnels, filled polygons and the other bridge surfaces (a deck's sidewalks and lines: "fixed" at its heights,
    with its "fid") are left as they are: a plan-only test cut the Juri overpass's sidewalks and edge lines where the
    walls of the cutting under it pass, dark gaps in the strips (BNE_WALL_FIXED=off: as before)."""
    if not walls:
        return chunks
    blockers = []
    for w in walls:
        th = np.asarray(w["thick"], np.float64)
        mid = np.asarray(w["base"], np.float64) - np.asarray(w["toward"], np.float64) * (th[:, None] / 2)
        blockers.append((mid, max(float(th.max()) / 2 - WALL_TOP_EDGE_M, 0.1)))
    lo = np.min([b[0].min(0) - b[1] for b in blockers], axis=0)
    hi = np.max([b[0].max(0) + b[1] for b in blockers], axis=0)
    out = []
    for c in chunks:
        n = c.get("n")
        if (c.get("deck") or c.get("tunnel") or c.get("poly") is not None or not n or len(n) < 2
                or (WALL_TOP_FIXED and c.get("fixed") and c.get("fid") is not None)):
            out.append(c)
            continue
        pts = np.asarray(n, np.float64)
        if (pts[:, 0].max() < lo[0] or pts[:, 0].min() > hi[0] or pts[:, 1].max() < lo[1]
                or pts[:, 1].min() > hi[1]):
            out.append(c)
            continue
        pieces = cut_outside(pts, blockers, 1.0)
        if len(pieces) == 1 and len(pieces[0]) >= len(pts) and np.allclose(pieces[0][[0, -1]], pts[[0, -1]]):
            out.append(c)
            continue
        for piece in pieces:
            out.append(dict(c, n=[[round(float(v), 3) for v in q] for q in simplify(piece)]))
    return out


WALL_TOP_EDGE_M = 0.3   # a road surface goes this far onto a wall's top at most (_off_wall_tops)
WALL_TOP_FIXED = os.environ.get("BNE_WALL_FIXED", "on") != "off"


def _taper(xy, run):
    """Per point of a road's wall sample line xy (k, 2): its wall's height factor, 0 at the ends of each run of run (k,)
    rising (smoothstep) to 1 over WALL_TAPER_M (no full-height wall ending in a cliff, the user 2026-10-21). Pure."""
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(np.asarray(xy, np.float64)[:, :2], axis=0).T))]
    f = np.zeros(len(xy))
    i = 0
    while i < len(run):
        if not run[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(run) and run[j + 1]:
            j += 1
        d = np.minimum(s[i:j + 1] - s[i], s[j] - s[i:j + 1]) / WALL_TAPER_M
        d = np.clip(d, 0.0, 1.0)
        f[i:j + 1] = d * d * (3 - 2 * d)
        i = j + 1
    return f


class _Segs:
    """others {fid: (centreline (m, 2), half width)} as one table of segments (a, b, half width, its road's fid), with
    each segment's box: the carriageway tests below in one Rust call each (one per road cost retaining_walls ~2 s of
    a Canton tile set, 2026-10-25)."""

    def __init__(self, others):
        rows = [(f, np.asarray(ln, np.float64), h) for f, (ln, h) in others.items() if len(ln) >= 2]
        f64 = np.float64
        self.a = np.concatenate([ln[:-1, :2] for _f, ln, _h in rows]) if rows else np.zeros((0, 2), f64)
        self.b = np.concatenate([ln[1:, :2] for _f, ln, _h in rows]) if rows else np.zeros((0, 2), f64)
        self.h = np.concatenate([np.full(len(ln) - 1, h, f64) for _f, ln, h in rows]) if rows else np.zeros(0, f64)
        self.road = np.concatenate([np.full(len(ln) - 1, n) for n, (_f, ln, _h) in enumerate(rows)]) if rows else \
            np.zeros(0, np.int64)
        self.fids = [f for f, _ln, _h in rows]
        self.lo = np.minimum(self.a, self.b)
        self.hi = np.maximum(self.a, self.b)

    def near(self, pts, gap, skip=None, bounds=None):
        """Which points (k, 2) lie within a segment's half width + gap (its road's fid not skip). bounds: the points'
        (min, max) per axis when the caller has them (the same values pts.min(0), pts.max(0) give). Pure."""
        import fast
        pts = np.ascontiguousarray(np.asarray(pts, np.float64))
        if not len(pts) or not len(self.h):
            return np.zeros(len(pts), bool)
        lo, hi = (pts.min(0), pts.max(0)) if bounds is None else bounds
        r = self.h + gap
        keep = (self.hi[:, 0] + r >= lo[0]) & (self.hi[:, 1] + r >= lo[1]) & (self.lo[:, 0] - r <= hi[0]) & \
            (self.lo[:, 1] - r <= hi[1])
        if skip is not None and skip in self.fids:
            keep &= self.road != self.fids.index(skip)
        if not keep.any():
            return np.zeros(len(pts), bool)
        fast.require(0, "points_near_segments")
        return np.asarray(fast._ef.points_near_segments(pts, np.ascontiguousarray(self.a[keep]),
                                                        np.ascontiguousarray(self.b[keep]),
                                                        np.ascontiguousarray(r[keep])), bool)


def _on_carriageways(pts, others, gap, bounds=None):
    """Which points (k, 2) lie on a carriageway of others {fid: (centreline (m, 2), half width)} or a _Segs of them
    (+ gap). bounds: the points' (min, max) when the caller has them (_Segs.near). Pure."""
    segs = others if isinstance(others, _Segs) else _Segs(others)
    return segs.near(pts, gap, bounds=bounds)


def _clear_depth(base, out, depth, others, own):
    """Per point of a wall's face line base (k, 2): how far (up to depth (k,)) out from it along out (k, 2) stays off
    every other road's carriageway in others {fid: (centreline (m, 2), half width)} or a _Segs of them (less
    WALL_OTHER_GAP_M). Pure."""
    segs = others if isinstance(others, _Segs) else _Segs(others)
    steps = np.arange(0.5, float(np.max(depth)) + 0.51, 0.5)
    q = (base[:, None, :] + out[:, None, :] * steps[None, :, None]).reshape(-1, 2)
    # (its own road too: a hairpin's other leg; the face stands past its own carriageway, so the stretch beside it
    # never hits)
    hit = segs.near(q, WALL_OTHER_GAP_M).reshape(len(base), len(steps))
    first = np.where(hit.any(axis=1), steps[np.argmax(hit, axis=1)] - 0.5, np.inf)
    return np.minimum(np.asarray(depth, np.float64), np.maximum(first, 0.0))


# Rock cliffs (the user, 2026-10-21, after the official maps: Italy's and West Coast USA's rural cuts are rock-face meshes
# sunk into the slope, overlapping): a rural road's retaining wall is drawn as Italy's rock-face pieces (trees.lua group
# "cliff") along its face instead of stone. (shape height m, its bottom under the pivot as a share of it, its depth in
# front of the pivot m per unit scale, its width m, its depth m)
CLIFF_SHAPES = ((2.9, 0.52, 1.5, 10.5, 2.9), (13.2, 0.17, 1.9, 12.9, 5.2))
CLIFF_TALL_M = 6.2      # a piece this tall or taller: the tall shape (trees.lua M.pick: nearer to it than the short one by log)
CLIFF_SINK_M = 1.0      # m the pieces reach under the road's level ...
CLIFF_OVER_M = 0.3      # ... and over the ground behind
CLIFF_SPACING = 0.55    # pieces along the face a share of their width apart (overlapping)
CLIFF_REACH_M = 8.0     # m behind the face a piece may reach at most (less where another road is)
CLIFF_EDGE_M = 0.5      # m off the carriageway's edge the pieces' fronts stand
CLIFF_ROAD_GAP_M = 0.3  # m a piece's footprint keeps from any carriageway


# Parapets (the Stelvio Pass, Mapillary 2026-10-21: a low dry-stone wall along the outside of every bend and drop): a
# rural road (not a motorway / trunk: guardrails there) whose ground falls PARAPET_DROP_M or more within PARAPET_PROBE_M of
# its edge gets a stone parapet just off its carriageway, not across a road joining it.
PARAPET_DROP_M = 2.0
# ... a mountain pass road's from a smaller drop: the Stelvio's parapet runs the whole valley side (_mountain_roads)
PARAPET_DROP_MOUNTAIN_M = 1.0
PARAPET_PROBE_MOUNTAIN_M = 5.0  # ... within this (the elevation data smooths its wall-held drop into a slope)
PARAPET_PROBE_M = 3.0
PARAPET_H = 0.6
PARAPET_W = 0.45
PARAPET_OFF_M = 0.2
PARAPET_ROAD_GAP_M = 2.0
NO_PARAPET_CLASSES = {"motorway", "motorway_link", "trunk", "trunk_link", "service", "track"}
CLIFF_MIN_CUT_M = 6.0   # a rural cut this deep: rock faces (cliff_rows), when CLIFF_WALLS_ON; else a dry-stone wall
CLIFF_WALLS_ON = os.environ.get("BNE_CLIFF_WALLS", "off") == "on"


def _parapets(xy, z, out_n, rh, inside, steps, gs, others, own, decks, drop_m=None, probe_m=None):
    """The stone parapets along one side of a road (see PARAPET_*): wall dicts as retaining_walls' (roadmesh draws them
    with a back face). gs: the graded ground at steps (m off the centre line) per point. Pure but for decks."""
    near = np.flatnonzero((steps >= rh + 0.5) & (steps <= rh + (PARAPET_PROBE_M if probe_m is None else probe_m)))
    if not len(near):
        return []
    drop = (z[:, None] - gs[:, near]).max(axis=1) > (PARAPET_DROP_M if drop_m is None else drop_m)
    base = xy + out_n * (rh + PARAPET_OFF_M)
    ok = drop & inside & ~_under_decks(base, z, decks) & ~_on_carriageways(base, others, 0.0)
    # not across a road joining it (its junctions), nor where another road runs beside
    if ok.any():
        segs = others if isinstance(others, _Segs) else _Segs(others)
        ok &= ~segs.near(base, PARAPET_ROAD_GAP_M, skip=own)
    out, i = [], 0
    while i < len(ok):
        if not ok[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(ok) and ok[j + 1]:
            j += 1
        if j - i + 1 >= WALL_MIN_N:
            sl = slice(i, j + 1)
            # (its foot down to the ground behind it, which falls away: it stood in the air seen from below)
            back = np.flatnonzero((steps >= rh) & (steps <= rh + 2.5))
            g_back = gs[sl][:, back].min(axis=1) if len(back) else z[sl] - 1.0
            out.append({"base": base[sl], "top": z[sl] + PARAPET_H, "foot": np.minimum(z[sl] - 1.0, g_back - 0.3),
                        "toward": -out_n[sl],
                        "thick": np.full(j - i + 1, PARAPET_W), "concrete": False, "rock": False, "parapet": True,
                        "at": (i, j + 1),
                        "road_z": z[sl]})
        i = j + 1
    return out


def cliff_rows(walls, roads=()):
    """trees.lua rows [group, x, y, z, yaw, scale, height, rank] of rock-face pieces along the rural walls' faces
    (retaining_walls' "rock" walls). roads: build_tile's roads: no piece's footprint on a carriageway (shrunk until
    clear, else left out). Deterministic (hashed by position)."""
    import fast
    lines = [(np.asarray(pts, np.float64)[:, :2], spec.width / 2 + CLIFF_ROAD_GAP_M) for _, spec, pts, _ in roads
             if len(pts) >= 2]
    A = np.concatenate([ln[:-1] for ln, _ in lines]) if lines else np.zeros((0, 2))
    B = np.concatenate([ln[1:] for ln, _ in lines]) if lines else np.zeros((0, 2))
    H = np.concatenate([np.full(len(ln) - 1, h) for ln, h in lines]) if lines else np.zeros(0)

    def on_road(px, py, yaw, sc, width, front, depth):
        """Does the piece's footprint (its corners and edge midpoints) touch a carriageway?"""
        if not len(A):
            return False
        c, s_ = dmath.cos(math.radians(yaw)), dmath.sin(math.radians(yaw))
        ux, uy = np.array([c, s_]), np.array([-s_, c])          # its local x (along) and y (back from the road)
        pts = [np.array([px, py]) + ux * a * width * sc / 2 + uy * b * sc
               for a in (-1.0, -0.5, 0.0, 0.5, 1.0) for b in (-front * 0.6, depth - front)]
        fast.require(0, "points_near_segments")
        return bool(np.asarray(fast._ef.points_near_segments(np.ascontiguousarray(np.array(pts)), np.ascontiguousarray(A),
                                                             np.ascontiguousarray(B), np.ascontiguousarray(H))).any())
    rows = []
    for w in walls:
        # (their fronts just off the carriageway, not at the wall's face: the ground climbing in front of the face
        # showed as a mound under the rocks)
        b = np.asarray(w.get("edge", w["base"]), np.float64)
        if len(b) < 2:
            continue
        tw = np.asarray(w["toward"], np.float64)
        road_z, top = np.asarray(w["road_z"], np.float64), np.asarray(w["top"], np.float64)
        clear = np.asarray(w["clear"], np.float64)
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(b, axis=0).T))]
        at = 0.0
        while at <= s[-1]:
            i = min(int(np.searchsorted(s, at)), len(b) - 1)
            hh = float(dnp.interp(at, s, top) - dnp.interp(at, s, road_z)) + CLIFF_SINK_M + CLIFF_OVER_M
            jit = _hash01(round(float(b[i, 0]), 1), round(float(b[i, 1]), 1))
            hh *= 0.9 + 0.2 * jit
            sh, frac, front, width, depth = CLIFF_SHAPES[1 if hh >= CLIFF_TALL_M else 0]
            sc = hh / sh
            sc = min(sc, float(clear[i]) / depth)          # (not over another road)
            if sc < 0.2:
                at += 3.0
                continue
            t = tw[i]
            x, y = float(dnp.interp(at, s, b[:, 0])), float(dnp.interp(at, s, b[:, 1]))
            jit2 = _hash01(round(float(b[i, 0]), 1), round(float(b[i, 1]), 1), "z")
            yaw = math.degrees(dmath.atan2(t[0], -t[1])) + (jit - 0.5) * 30.0
            while sc >= 0.2:            # (shrunk until its footprint is off every carriageway, this road's included)
                px, py = x - t[0] * front * sc, y - t[1] * front * sc   # its front (-y, toward the road) on the face
                if not on_road(px, py, yaw, sc, width, front, depth):
                    break
                sc *= 0.8
            if sc < 0.2:
                at += 3.0
                continue
            hh = sc * sh
            zb = float(dnp.interp(at, s, road_z)) - CLIFF_SINK_M - jit2 * 0.8 * sc
            rows.append(["cliff", round(px, 2), round(py, 2), round(zb + frac * hh, 2), round(yaw % 360.0, 1), 1.0,
                         round(hh, 2), round(jit, 3)])
            at += max(CLIFF_SPACING * width * sc, 1.5)
    return rows


def _hash01(*key):
    import hashlib
    h = hashlib.blake2b(repr(key).encode(), digest_size=8).digest()
    return int.from_bytes(h, "little") / 2.0 ** 64


# Rocks on steep graded slopes and soil skirts at retaining-wall feet (road revamp v2 P1a, with the vanilla slopes only:
# BNE_BATTER=vanilla, off by default; vanilla-terrain-fusion-study-2026-11-19 gaps 2 and 4). Italy has a rock or cliff
# item within 12 m of 93 % of its road sides steeper than 2:1, and its walls' feet and portal rims are covered by
# ground meshes in the terrain's textures. Here a rural road's side whose graded ground is steeper than ROCK_SLOPE gets
# Italy's rock-face boulders (trees.lua group "slope_rock") sunk into it, and a retaining wall gets a strip of the wall
# tops' soil along its foot. The rocks come from stations every ROCK_STEP_M along each road part, picked by a hash of
# the road's id, its side and the station alone (at most ROCK_PER_BLOCK of every ROCK_BLOCK_N stations a side: the
# cap), so every tile and request order makes the same ones; a rock belongs to the tile its centre is in.
SLOPE_ROCKS_ON = os.environ.get("BNE_BATTER", "off") == "vanilla"
ROCK_SLOPE = 1.0 / 1.2      # graded ground steeper than this (over 1 m across the road) gets rocks
ROCK_STEP_M = 2.5           # m between a side's stations
ROCK_BLOCK_N = 40           # stations a block (100 m) ...
ROCK_PER_BLOCK = 6          # ... of which this many may hold a rock, a side (the cap: 120 a km of road, both sides)
ROCK_GAP_M = 1.0            # m a rock's footprint keeps from every road's near-level strip (core + BATTER_L0_M) ...
ROCK_WALL_GAP_M = 0.5       # ... and this from where a retaining wall can stand (its face at most 0.5 m past the core,
                            # WALL_THICK_MAX_M deep): a wall's whole body lies within that of its road (no walls asked)
ROCK_REACH_M = 24.0         # m past that a rock's centre may stand at most
ROCK_MIN_RISE_M = 1.2       # m the steep part rises at least (no rocks on a lattice step)
ROCK_H_M = (0.9, 3.0)       # m: a rock's height, hashed between these (no taller than its steep part rises) ...
ROCK_R = 0.55               # ... its footprint's radius this share of it (the boulders: 2.0-3.3 m across, 1.0-3.1 m tall)
ROCK_SINK = (0.3, 0.6)      # the share of its height under the ground at its centre, hashed ...
ROCK_SINK_MAX = 0.85        # ... more where its downhill edge would float (as much as that needs, up to this)
ROCK_PIVOT = 0.42           # its pivot over its bottom, a share of its height (the boulders' 0.34-0.47)
SKIRT_W_M = 2.5             # m a wall's skirt reaches from its face toward the road ...
SKIRT_ROAD_GAP_M = 0.3      # ... stopping this short of the carriageway ...
SKIRT_MIN_W_M = 0.6         # ... none narrower than this
SKIRT_ROWS = ((0.02, 0.0, 0.30), (0.0, 0.4, 0.12), (0.0, 1.0, 0.05))   # (m off the face + share of its width, m over
                                                                        # the drawn ground): up the face, out flat


def wall_skirts(walls, ground, roads=()):
    """With the vanilla slopes (SLOPE_ROCKS_ON): a skirt of soil along each retaining wall's foot, from its face toward
    the road (stopping SKIRT_ROAD_GAP_M short of the carriageway; none where its outer edge would lie within
    SKIRT_ROAD_GAP_M of another road's core: roads, build_tile's), draped SKIRT_ROWS over ground(x, y) -> z (the drawn
    ground), hiding the seam where the terrain's lattice meets the face. Sets w["skirt"]: [(k, rows, 3) runs] (roadmesh
    draws them in the wall tops' soil). Only on a rural road's wall whose shoulder is no sidewalk (retaining_walls'
    "verge"); none on a parapet or a rock wall (cliff_rows). Pure given ground."""
    import grading
    todo = []                   # (wall, its runs' rows): the ground read once for them all
    cores = None
    for w in walls:
        if w.get("parapet") or w.get("rock") or not w.get("verge") or "edge" not in w:
            continue
        b = np.asarray(w["base"], np.float64)
        tw = np.asarray(w["toward"], np.float64)
        # (its face and the carriageway's edge + CLIFF_EDGE_M lie on one normal, away from the road = -toward: the face's
        # signed distance past the carriageway's edge)
        e = b - np.asarray(w["edge"], np.float64)
        room = -(e[:, 0] * tw[:, 0] + e[:, 1] * tw[:, 1]) + CLIFF_EDGE_M
        W = np.clip(room - SKIRT_ROAD_GAP_M, 0.0, SKIRT_W_M)
        ok = W >= SKIRT_MIN_W_M
        if ok.any() and roads:          # (its outer edge off every other road's core: carriageway, shoulder, sidewalk)
            if cores is None:
                cores = _Segs({fid: (np.asarray(pts, np.float64)[:, :2], spec.width / 2 + grading.shoulder(spec))
                               for fid, spec, pts, _ in roads if len(pts) >= 2})
            ok &= ~cores.near(b + tw * W[:, None], SKIRT_ROAD_GAP_M, skip=w.get("fid"))
        runs, i = [], 0
        while i < len(ok):
            if not ok[i]:
                i += 1
                continue
            j = i
            while j + 1 < len(ok) and ok[j + 1]:
                j += 1
            if j > i:
                sl = slice(i, j + 1)
                runs.append(np.stack([b[sl] + tw[sl] * (a + f * W[sl])[:, None] for a, f, _ in SKIRT_ROWS], axis=1))
            i = j + 1
        if runs:
            todo.append((w, runs))
    if not todo:
        return walls
    P = np.concatenate([r.reshape(-1, 2) for _w, runs in todo for r in runs])
    gz = np.asarray(ground(P[:, 0], P[:, 1]), np.float64)
    lift = np.array([r[2] for r in SKIRT_ROWS], np.float64)
    k = 0
    for w, runs in todo:
        out = []
        for r in runs:
            n = r.shape[0] * r.shape[1]
            out.append(np.concatenate([r, (gz[k:k + n].reshape(r.shape[:2]) + lift[None, :])[:, :, None]], axis=2))
            k += n
        w["skirt"] = out
    return walls


def _verge(spec):
    """Is a road's shoulder a verge (a rural road with no sidewalk along its edge: grading.shoulder's attached walks),
    where a wall's skirt may lie? Pure."""
    if spec.urban:
        return False
    street = getattr(spec, "street", None)
    return street is None or not any(w.setback == 0. for _, w in street.walks())


def _rock_slots(fid, n, side, m):
    """The stations (of m) of road part (fid, n points) on side that may hold a rock: in every block of ROCK_BLOCK_N the
    ROCK_PER_BLOCK of the lowest hashes. Pure."""
    keep = np.zeros(m, bool)
    for b0 in range(0, m, ROCK_BLOCK_N):
        js = range(b0, min(b0 + ROCK_BLOCK_N, m))
        h = [(_hash01("rock", fid, n, side, j), j) for j in js]
        h.sort()
        for _, j in h[:ROCK_PER_BLOCK]:
            keep[j] = True
    return keep


def slope_rocks(frame, roads, elev, exact, decks=(), owner=None):
    """With the vanilla slopes (SLOPE_ROCKS_ON): trees.lua rows [group, x, y, z, yaw, scale, height, rank] of the
    boulders on the steep graded ground (elev(lat, lon) -> m: the graded) beside the rural roads, whose centres lie in
    the tile box exact (owner: the tile's own box for box_owns, a geotile's; None: exact) (see ROCK_*). None on any
    road's near-level strip or within ROCK_GAP_M of it, where a retaining wall can stand (ROCK_WALL_GAP_M), nor under a
    deck (decks: the deck chunks near the tile). Pure given elev."""
    import grading
    x0, y0, x1, y1 = exact

    def ground(P):
        la, lo, _ = frame.enu_to_geodetic(P[:, 0], P[:, 1], np.zeros(len(P)))
        return np.asarray(frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))[2], np.float64)
    strips, slots = {}, []
    for fid, spec, pts, _ in roads:
        if spec.kind not in BUILT or len(pts) < 2:
            continue
        width = spec.width if spec.mountain else max(spec.width, carriageway(spec.cls, spec.kind, True, None, spec.oneway))
        core = width / 2 + grading.shoulder(spec)
        keep = max(core + grading.BATTER_L0_M + ROCK_GAP_M, core + 0.5 + WALL_THICK_MAX_M + ROCK_WALL_GAP_M)
        line = np.asarray(pts[:, :2], np.float64)
        strips[(fid, len(strips))] = (line, keep)        # (a road's parts each)
        if spec.urban:                  # (the suburban maps dress their slopes with walls and barriers, not rock)
            continue
        xy, s = grading.resample(line, ROCK_STEP_M)
        if len(xy) < 2:
            continue
        m_ = keep + ROCK_REACH_M + 1.0
        near = (xy[:, 0] >= x0 - m_) & (xy[:, 0] < x1 + m_) & (xy[:, 1] >= y0 - m_) & (xy[:, 1] < y1 + m_)
        if not near.any():
            continue
        z = dnp.interp(s, np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))], np.asarray(pts[:, 2], np.float64))
        d = np.gradient(xy, axis=0)
        d /= np.maximum(dnp.hypot(*d.T), 1e-9)[:, None]
        nl = np.stack([-d[:, 1], d[:, 0]], axis=1)
        o = keep
        for side in (1.0, -1.0):
            # (only the stations whose rock's centre, from o to o + ROCK_REACH_M out, can lie in the box)
            A, B = xy + nl * (side * o), xy + nl * (side * (o + ROCK_REACH_M))
            reach = near & (np.minimum(A[:, 0], B[:, 0]) < x1) & (np.maximum(A[:, 0], B[:, 0]) >= x0) & \
                (np.minimum(A[:, 1], B[:, 1]) < y1) & (np.maximum(A[:, 1], B[:, 1]) >= y0)
            if not reach.any():
                continue
            for j in np.flatnonzero(reach & _rock_slots(fid, len(pts), side, len(xy))):
                slots.append((fid, len(pts), side, int(j), xy[j], nl[j] * side, d[j], float(z[j]), o))
    if not slots:
        return []
    # (the ground across every slot in one read: the grader's cost is mostly per call)
    fo = np.arange(0.0, ROCK_REACH_M + 0.01, 1.0)
    P = np.concatenate([c + nrm * (o + fo)[:, None] for _f, _n, _s, _j, c, nrm, _d, _z, o in slots])
    gf = ground(P).reshape(len(slots), len(fo))
    cand = []
    for row, (fid, n, side, j, c, nrm, d, zr, o) in enumerate(slots):
        g = gf[row]
        st = np.flatnonzero(np.abs(np.diff(g)) > ROCK_SLOPE)
        if not len(st):
            continue
        rise = float(np.max(g[st[0]:st[-1] + 2]) - np.min(g[st[0]:st[-1] + 2]))
        if rise < ROCK_MIN_RISE_M:
            continue
        hs = [_hash01("rock", fid, n, side, j, t) for t in range(6)]
        h = min(ROCK_H_M[0] + hs[0] * (ROCK_H_M[1] - ROCK_H_M[0]), max(rise, ROCK_H_M[0]))
        r = ROCK_R * h
        at = float(st[min(int(hs[1] * len(st)), len(st) - 1)]) + 0.5 + (hs[2] - 0.5) * 0.8
        at = min(max(at, r), ROCK_REACH_M)          # (its footprint off the strip and its gap)
        gc_ = float(dnp.interp(at, fo, g))
        g_lo = min(float(dnp.interp(at - r, fo, g)), float(dnp.interp(at + r, fo, g)))
        sink = min(max(ROCK_SINK[0] + hs[3] * (ROCK_SINK[1] - ROCK_SINK[0]), (gc_ - g_lo + 0.1) / h), ROCK_SINK_MAX)
        p = c + nrm * (o + at)
        if not box_owns(exact if owner is None else owner, float(p[0]), float(p[1])):
            continue
        cand.append((p, nrm, d, zr, h, r, gc_ - sink * h + ROCK_PIVOT * h, hs[4] * 360.0, hs[5]))
    if not cand:
        return []
    # the footprints (centre and 8 points round it at its radius) off every road's strip and walls, and decks
    ring = [(1.0, 0.0), (0.7071067811865476, 0.7071067811865476), (0.0, 1.0), (-0.7071067811865476, 0.7071067811865476),
            (-1.0, 0.0), (-0.7071067811865476, -0.7071067811865476), (0.0, -1.0), (0.7071067811865476, -0.7071067811865476)]
    F = np.concatenate([np.array([p] + [p + (nrm * a + d * b) * r for a, b in ring]) for p, nrm, d, _z, _h, r, *_ in cand])
    nf = len(ring) + 1
    off = ~_Segs(strips).near(F, 0.0).reshape(len(cand), nf).any(axis=1)
    off &= ~_under_decks(F, np.repeat(np.array([c[3] for c in cand]), nf), decks).reshape(len(cand), nf).any(axis=1)
    rows = []
    for (p, _n, _d, _z, h, _r, pz, yaw, rank), ok in zip(cand, off):
        if ok:
            rows.append(["slope_rock", round(float(p[0]), 2), round(float(p[1]), 2), round(pz, 2), round(yaw, 1), 1.0,
                         round(h, 2), round(rank, 3)])
    return rows


def _cut_behind(base, out_n, z, ground):
    """Whether the graded ground behind a wall's face line base (k, 2) (out_n: unit vectors away from the road; z: the
    road's heights) climbs as steeply as a cutting does (WALL_STEEP over 1 m, its median along the wall)."""
    offs = np.arange(WALL_STEEP_SPAN[0], WALL_STEEP_SPAN[1] + 0.01, 0.5)
    P = (base[:, None, :] + out_n[:, None, :] * offs[None, :, None]).reshape(-1, 2)
    g = np.asarray(ground(P), np.float64).reshape(len(base), len(offs))
    rise = (g[:, 2:] - g[:, :-2]).max(axis=1)           # (over 1 m: two 0.5 m steps)
    return bool(np.median(rise) >= WALL_STEEP)


def hairpin_extra(frame, spec, xy):
    """Per point of a road's line xy (k, 2) in the frame: how much wider than its width / 2 a pass road is there round
    its widened hairpins (hairpin_tapers on the line itself), or None (not a pass road, no hairpin)."""
    if not getattr(spec, "mountain", False) or len(xy) < 3:
        return None
    la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], np.zeros(len(xy)))
    lo, la = np.asarray(lo, np.float64), np.asarray(la, np.float64)
    ws = taper_widths(spec.width, hairpin_tapers(np.c_[lo, la], spec.width), lo, la)
    return None if ws is None else (ws - spec.width) / 2


def retaining_walls(frame, roads, elev, exact, decks=()):
    """Stone retaining walls along the ground roads cut deeper than grading.WALL_CUT_M into the ground (the grading
    leaves the ground at its natural height right behind them): [dict(base (k, 2) the wall's face line, top (k,),
    foot (k,), toward (k, 2) unit vectors to the road)] of the walls in the tile box `exact`. The edge of the road's
    flat core (as grading plans it), from the road level up to the ground behind; none where another road comes in
    (its ground is graded to the road), nor under a bridge deck (decks: the deck chunks near the tile; the ground beside
    a motorway under an overpass is its abutment's fill, and the wall rose through the deck, the user's report on the
    Bruce Highway, 2026-10-21). Central Park's 86th Street Transverse between its stone walls (the user's photos,
    2026-10-17). Pure given elev."""
    import grading
    import roadmesh
    x0, y0, x1, y1 = exact
    pts_all, info = [], []
    centres = []                # (the road's own ground along it, read with the probes below)
    for fid, spec, pts, _ in roads:
        if spec.kind not in BUILT or len(pts) < 2:
            continue
        xy, s = grading.resample(np.asarray(pts[:, :2], np.float64), WALL_STEP)
        if len(xy) < 2:
            continue
        seg = dnp.hypot(*np.diff(pts[:, :2], axis=0).T)
        z = dnp.interp(s, np.r_[0.0, np.cumsum(seg)], pts[:, 2])
        inside = (xy[:, 0] >= x0 - 2) & (xy[:, 0] < x1 + 2) & (xy[:, 1] >= y0 - 2) & (xy[:, 1] < y1 + 2)
        if not inside.any():
            continue
        centres.append(xy)
        d = np.gradient(xy, axis=0)
        d /= np.maximum(dnp.hypot(*d.T), 1e-9)[:, None]
        nl = np.stack([-d[:, 1], d[:, 0]], axis=1)
        width = spec.width if spec.mountain else max(spec.width, carriageway(spec.cls, spec.kind, True, None, spec.oneway))
        core = width / 2 + grading.shoulder(spec)
        # (the grading's sharp cuttings end the core sooner; its flat strip behind a wall reaches past the core)
        steps = np.arange(width / 2 + 0.5, core + grading.WALL_FLAT_M + 1.51, 1.0)
        for side in (1.0, -1.0):
            probe = xy + nl * side * (core + grading.WALL_FLAT_M + grading.WALL_T_M + WALL_PROBE_M)
            pts_all.append(probe)
            info.append((xy, z, nl * side, core, inside, width / 2, steps, spec.cls in CONCRETE_WALL_CLASSES,
                         fid, not spec.urban,
                         # (parapets: (the drop that gets one, within m of the edge), None none)
                         ((PARAPET_DROP_MOUNTAIN_M, PARAPET_PROBE_MOUNTAIN_M) if spec.mountain
                          else (PARAPET_DROP_M, PARAPET_PROBE_M))
                         if not spec.urban and spec.cls not in NO_PARAPET_CLASSES and not spec.median else None,
                         grading.wall_max_h(spec), spec.mountain, hairpin_extra(frame, spec, xy),
                         _verge(spec)))
    if not pts_all:
        return []

    def ground(P):
        la, lo, _ = frame.enu_to_geodetic(P[:, 0], P[:, 1], np.zeros(len(P)))
        return np.asarray(frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))[2], np.float64)
    nprobe = sum(len(P) for P in pts_all)
    g_all = ground(np.concatenate(pts_all + centres))
    g = g_all[:nprobe]
    # the road's height along it from the ground it is painted into, not a straight line between its map points: those
    # can be 100 m apart, and across a creek whose bridge has no deck the line ran 3 m over the drawn road, which read as
    # a raised road and got parapets down to the ground (GitHub #782, Western Australia: 3.5 m stone walls both sides of
    # Port Gregory Road at its creek crossings)
    k = nprobe
    for n, item in enumerate(info):
        if n % 2 == 0:                  # (two sides a road: one centre line)
            zc = g_all[k:k + len(item[0])]
            k += len(item[0])
        info[n] = (item[0], zc) + tuple(item[2:])
    # the graded ground at the steps out from the road only where a wall or a parapet can stand: a side whose probe
    # finds no cutting (_wall_runs) and that gets no parapets has no use for them (most of a town's streets: 8 of 9 of
    # the ground lookups, 2026-10-25)
    probes, k = [], 0
    for xy, z, out_n, core, inside, rh, steps, concrete, fid, rural, parapets, max_h, _mtn, _hx, _vg in info:
        gg = g[k:k + len(xy)]
        k += len(xy)
        need = len(steps) and (parapets is not None or _wall_runs(gg - z).any())
        probes.append((gg, need))
    sp = []
    for (xy, z, out_n, core, inside, rh, steps, *_r), (gg, need) in zip(info, probes):
        if need:
            sp.extend(xy + out_n * o for o in steps)
    gsteps = ground(np.concatenate(sp)) if sp else np.zeros(0)
    out, k = [], 0
    others = {fid: (np.asarray(pts, np.float64)[:, :2], spec.width / 2) for fid, spec, pts, _ in roads if len(pts) >= 2}
    others = _Segs(others)          # (one table for all the carriageway tests below)
    bend_of = {}
    for (xy, z, out_n, core, inside, rh, steps, concrete, fid, rural, parapets, max_h, mountain, hx, verge), (gg, need) in \
            zip(info, probes):
        key = (id(xy), len(xy))
        if key not in bend_of:          # (a tight bend: no wall into it, grading.bend_zone)
            bend_of[key] = grading.bend_zone(xy)
        bends = bend_of[key]
        face = np.full(len(xy), core + 0.1)
        thick = np.full(len(xy), roadmesh.WALL_THICK_M)
        ground_at = None
        top_g = gg
        if need:                    # the wall where the graded ground starts to climb (a sharp cutting: before the core's edge)
            gs = gsteps[k:k + len(xy) * len(steps)].reshape(len(steps), len(xy)).T
            k += len(xy) * len(steps)
            up = gs - z[:, None] > WALL_STEP_UP_M
            first = np.argmax(up, axis=1)
            # (the grading's flat strip in front of the climb: the terrain's 2 m lattice draws a step at an angle to it
            # as teeth reaching up to a grid diagonal out, under the wall's top; its face in front of them)
            face = np.where(up.any(axis=1), np.maximum(steps[first] - 1.0 - grading.WALL_FLAT_M, rh + 0.1), face)
            # its top back to where the graded ground is up again (no trough behind it: a street above drove into one)
            full = gs >= (z + WALL_FULL * (gg - z))[:, None]
            back = np.argmax(full, axis=1)
            # (and a grid diagonal more: the terrain's lattice reaches the top that much later between its points)
            thick = np.where(full.any(axis=1), np.clip(steps[back] - face + WALL_DIAG_M, WALL_THICK_MIN_M,
                                                       WALL_THICK_MAX_M), thick)
            # (its top over the highest graded ground under it, not the one probe's: the bank poked through it in
            # patches where that probe sat in a dip)
            under = steps[None, :] >= face[:, None]
            top_g = np.maximum(gg, np.where(under, gs, -np.inf).max(axis=1))
            # (and never past where the ground behind falls away again: between a hairpin's legs the bank tops out
            # and drops to the other leg, and the top hung out over that slope, its underside seen from the road
            # above, the Stelvio Pass 2026-10-21)
            # (only past the grading's own flat strip and its climb behind the face, grading.WALL_FLAT_M / WALL_T_M:
            # that strip at the road's level read as the ground falling away and cut the top to its coping, a trench
            # between the wall and the slope behind it, "they float in front of the terrain", the user 2026-10-31)
            low = (gs < (top_g - WALL_SLAB_DZ)[:, None]) & (steps[None, :] > np.maximum(
                face + 1.0, core + grading.WALL_FLAT_M + grading.WALL_T_M)[:, None])
            reach = np.where(low.any(axis=1), steps[np.argmax(low, axis=1)] - face, np.inf)
            thick = np.minimum(thick, np.maximum(reach - 0.5, WALL_COPING_MIN_M))
            # the graded ground at the top's back edge (the steps', then the probe's: back_top)
            pd = core + grading.WALL_FLAT_M + grading.WALL_T_M + WALL_PROBE_M
            ground_at = lambda d, idx: np.array([dnp.interp(d[n], np.r_[steps, pd], np.r_[gs[m], gg[m]])  # noqa: E731
                                                 for n, m in enumerate(idx)])
        if parapets is not None and need:
            par = _parapets(xy, z, out_n, rh, inside, steps, gs, others, fid, decks, *parapets)
            if hx is not None:          # (round a widened hairpin: at its edge there, hairpin_extra)
                for w_ in par:
                    a_, b_ = w_["at"]
                    w_["base"] = w_["base"] + out_n[a_:b_] * hx[a_:b_, None]
            out.extend(par)
        # (under a bridge deck: up to its underside, the wall of the cutting the deck spans, the real abutment's; it
        # stood nowhere there, the ground beside the road bare under the deck, Assaku. None under a low deck.)
        if WALL_UNDER_DECK_ON:
            floor = _deck_floor(xy + out_n * face[:, None], z, decks)
            deck_ok = ~np.isfinite(floor) | (floor - z >= WALL_UNDER_MIN_H_M)
        else:
            floor = np.full(len(xy), np.inf)
            deck_ok = ~_under_decks(xy + out_n * core, z, decks)
        full = _wall_runs(gg - z) & deck_ok & ~bends
        # (no face standing on a carriageway: a hairpin's other leg, the same road, the Stelvio Pass 2026-10-21)
        full &= ~_on_carriageways(xy + out_n * face[:, None], others, 0.0)
        # (its ends lowered over WALL_TAPER_M toward the road, the whole wall's ends, not a tile edge's)
        taper = _taper(xy, full)
        cut = full & inside
        i = 0
        while i < len(cut):
            if not cut[i]:
                i += 1
                continue
            j = i
            while j + 1 < len(cut) and cut[j + 1]:
                j += 1
            if j > i:
                sl = slice(i, j + 1)
                # (its top's depth evened out along it: the 1 m probe steps drew a jagged back edge)
                th = thick[sl]
                th = np.maximum.reduce([np.r_[th[:1].repeat(m), th[:len(th) - m]] for m in range(WALL_EVEN_N + 1)]
                                       + [np.r_[th[m:], th[-1:].repeat(m)] for m in range(1, WALL_EVEN_N + 1)])
                base = xy[sl] + out_n[sl] * face[sl][:, None]
                if not _cut_behind(base, out_n[sl], z[sl], ground):        # (a natural slope: no wall, WALL_STEEP)
                    i = j + 1
                    continue
                # (never over another road: a hairpin's wall top covered the road above, the Stelvio Pass, the user's
                # report 2026-10-21)
                th = np.minimum(th, _clear_depth(base, out_n[sl], th, others, fid))
                # (no taller than that; under a deck up to its underside: no slope above the wall there to grade)
                tp = np.minimum(top_g[sl], z[sl] + np.where(np.isfinite(floor[sl]), floor[sl] - z[sl], max_h)) + WALL_TOP_M
                tp = z[sl] + WALL_TAPER_LOW_M + (tp - z[sl] - WALL_TAPER_LOW_M).clip(0) * taper[sl]
                tp = np.minimum(tp, floor[sl])              # (under a deck: not through it)
                # (rock faces only as an experiment, BNE_CLIFF_WALLS=on, for tall rural cuts: the Stelvio's hairpins are
                # walled in dry stone, tall cuts too, Mapillary 2026-10-21; the user chose stone walls for passes)
                tall = CLIFF_WALLS_ON and float(np.max(top_g[sl] - z[sl])) > CLIFF_MIN_CUT_M
                top = np.maximum(tp, z[sl] + WALL_TAPER_LOW_M)
                # (its top behind the coping rises to the graded ground at its back edge, never under the coping: the
                # slope above goes on from the wall's top, held up by it; flat at the top's height, a band of grass
                # standing out in front of the slope read as a thick freestanding wall, the user 2026-10-31)
                back_top = top if ground_at is None else np.maximum(top, np.minimum(np.minimum(
                    ground_at(face[sl] + th, range(i, j + 1)), z[sl] + max_h + BACK_TOP_OVER_M), floor[sl]))
                out.append({"base": base, "top": top, "back_top": back_top, "foot": z[sl] - WALL_FOOT_M,
                            "mountain": bool(mountain),
                            "toward": -out_n[sl], "thick": th,
                            # (a wall that runs under a deck is the abutment's concrete along its whole length, whatever
                            # the road: a minor road's cutting is stone, a piece has one look)
                            "concrete": concrete or bool(WALL_UNDER_DECK_ON and np.isfinite(floor[sl]).any()),
                            "rock": rural and tall,
                            "road_z": z[sl], "clear": _clear_depth(base, out_n[sl], np.full(len(base), CLIFF_REACH_M),
                                                                   others, fid),
                            "edge": xy[sl] + out_n[sl] * (rh + CLIFF_EDGE_M)})
                if SLOPE_ROCKS_ON:          # (a skirt only over a verge, never over a sidewalk: wall_skirts)
                    out[-1]["verge"], out[-1]["fid"] = verge, fid
            i = j + 1
    return out


TWIN_SHARE = 0.8        # a tunnel part beside another for this share of its length (their tubes overlapping) ...
TWIN_DZ_M = 2.0         # ... with its floor within this of the other's: twin tubes, one tube round both (GitHub #84:
                        # the Route des Tamarins' two carriageways 9.5 m apart on Réunion, each an 11 m road in its own
                        # tube, the tubes through each other's walls and portals)
TWIN_STEP_M = 10.0
TWIN_JOIN_M = 1.0       # m: parts with ends this near, heading away from there opposite ways, are one tube going on
# (BNE_ROADSYS=surface, UNDERWATER_BOX, t1g) side-by-side underwater floors held at one floor ("twin_floor") and their
# row's tube simplified to this vertically (_tunnel_chunks), not SIMPLIFY_Z_M: each floor simplified on its own came
# 1-6 cm apart from the others and from the tube's shoulders (Fort McHenry's west mouth, 2026-11-26)
TWIN_FLOOR_ZTOL_M = 0.002
ROW_LINE_STEP_M = 4.0   # m between a row's tube line points (bore_rows; its floors are solved every 4 m)


def _tunnel_road(fid):
    """The map feature of a tunnel part's id (TunnelProfiles' "fid.j#n" sub-parts: one feature's sections). Pure."""
    s = str(fid).split("#", 1)[0]
    return s.rsplit(".", 1)[0] if "." in s else s


def _goes_on(xa, xb):
    """Does one polyline carry on from the other's end (an end of each within TWIN_JOIN_M, leaving it opposite ways)?
    Pure."""
    for ea in (0, -1):
        for eb in (0, -1):
            if dnp.hypot(*(xa[ea] - xb[eb])) > TWIN_JOIN_M:
                continue
            ta = xa[1 if ea == 0 else -2] - xa[ea]
            tb = xb[1 if eb == 0 else -2] - xb[eb]
            if float(dnp.matmul(ta, tb)) < 0.0:
                return True
    return False


def _line_near(xy, other):
    """Per point of xy (k, 2): (distance to the polyline other (m, 2), the nearest point on it, its index t along it
    as a float segment index). Pure."""
    a, b = other[:-1], other[1:]
    d = b - a
    L2 = np.maximum((d * d).sum(1), 1e-12)
    out_d, out_q = np.empty(len(xy)), np.empty((len(xy), 2))
    for i, p in enumerate(xy):
        t = np.clip(((p - a) * d).sum(1) / L2, 0.0, 1.0)
        q = a + t[:, None] * d
        dd = dnp.hypot(*(q - p).T)
        j = int(np.argmin(dd))
        out_d[i], out_q[i] = dd[j], q[j]
    return out_d, out_q


def twin_tunnels(parts, rec=None):
    """Pairs of tunnel parts ([(fid, spec, xy, z, lon)]) side by side: [(i, j, midline (k, 3), width)] with i < j their
    indices, the midline along part i (each point halfway to j's line, the floors' mean) and the width of a road
    surface covering both carriageways (the tube round both: roadmesh.tunnel). Each part in one pair at most. rec (T1):
    the fids of the road system's record (TunnelProfiles.holes); a pair of two of them is paired by the record's rule.
    Pure."""
    import roadmesh
    taken, out = set(), []
    for i, (fa, sa, xa, za, _) in enumerate(parts):
        if i in taken or len(xa) < 2:
            continue
        xa = np.asarray(xa, np.float64)
        sj = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xa, axis=0).T))]
        if sj[-1] < 1.0:
            continue
        ss = np.linspace(0.0, sj[-1], max(2, int(sj[-1] / TWIN_STEP_M) + 1))
        P = np.c_[dnp.interp(ss, sj, xa[:, 0]), dnp.interp(ss, sj, xa[:, 1])]
        Z = dnp.interp(ss, sj, np.asarray(za, np.float64))
        for j in range(i + 1, len(parts)):
            fb, sb, xb, zb, _ = parts[j]
            if j in taken or len(xb) < 2:
                continue
            xb = np.asarray(xb, np.float64)
            # a tunnel's own sections (a low arch at its portal, then the full tube) and a part going on from another's
            # end lie "beside" each other only where they meet: CA-1's northbound Tom Lantos bore (37.5775, -122.5115)
            # was paired with its own 4 m portal section, its 1.3 km tube marked no_tube and only the 4 m built round
            # it: its floor in the open inside the mountain (2026-11-09)
            if _tunnel_road(fa) == _tunnel_road(fb) or _goes_on(xa, xb):
                continue
            reach = (sa.width + sb.width) / 2 + 2 * roadmesh.TUNNEL_SHOULDER + 1.0      # their tubes would overlap
            d, q = _line_near(P, xb)
            near = d < reach
            if near.mean() < TWIN_SHARE:
                continue
            tb = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xb, axis=0).T))]
            if roadsys.TUNNELS and rec is not None and fa in rec and fb in rec:
                # (T1: and b beside a for that share of b's length too (two parts of the record; a network left on the
                # old solve, under water, paired as before: Tromsoysund's twin bores lost their floor at the mouth): the tube round both runs along a only, and a
                # short section of one carriageway paired with the other's long one left the long one without a tube
                # (Moscow's Garden Ring, its twin floors held together by the record))
                sb_ = np.linspace(0.0, tb[-1], max(2, int(tb[-1] / TWIN_STEP_M) + 1))
                Pb = np.c_[dnp.interp(sb_, tb, xb[:, 0]), dnp.interp(sb_, tb, xb[:, 1])]
                if (_line_near(Pb, xa)[0] < reach).mean() < TWIN_SHARE:
                    continue
            _, qb = _line_near(q, xb)           # (q on xb: its floor by the arc to it)
            sb_at = np.array([tb[k] + dnp.hypot(*(qb[n] - xb[k])) for n, k in enumerate(
                [int(np.argmin(dnp.hypot(*(xb[:-1] - p).T) + dnp.hypot(*(xb[1:] - p).T))) for p in qb])])
            zq = dnp.interp(sb_at, tb, np.asarray(zb, np.float64))
            if np.abs(Z[near] - zq[near]).max() > TWIN_DZ_M:
                continue
            mid = np.c_[(P + q) / 2, (Z + zq) / 2]
            k0, k1 = int(np.flatnonzero(near)[0]), int(np.flatnonzero(near)[-1])     # (where they run side by side)
            width = float(np.median(d[near])) + (sa.width + sb.width) / 2
            out.append((i, j, mid[k0:k1 + 1], width))
            taken.update((i, j))
            break
    return out


def bore_rows(parts, subsea):
    """(BNE_ROADSYS=surface, UNDERWATER_BOX, t1g) Rows of three or more side-by-side bores among the solved underwater
    parts of `parts` ([(fid, spec, xy, z, lon)]; subsea: their part ids, TunnelProfiles.subsea): [(members (their
    indices, ascending), the tube's line (k, 3), the width of a road surface covering them all)], one tube round each
    row (earthfast tunnel_bore_rows, by twin_tunnels' rule both ways; twin_tunnels pairs only two: Fort McHenry's four
    14 m bores 11-15 m apart were two twin tubes, their inner walls in the neighbouring bores' lanes, 2026-11-26).
    Pure."""
    import fast
    import roadmesh
    idx = [n for n, p in enumerate(parts) if str(p[0]).split("#")[0] in subsea and len(p[2]) >= 2]
    if len(idx) < 3:
        return []
    fast.require(667, "tunnel_bore_rows")
    roads_ = {}
    road = np.asarray([roads_.setdefault(_tunnel_road(parts[n][0]), len(roads_)) for n in idx], np.int64)
    xy = [np.asarray(parts[n][2], np.float64)[:, :2] for n in idx]
    starts = np.r_[0, np.cumsum([len(v) for v in xy])].astype(np.int64)
    _label, rows = fast._ef.tunnel_bore_rows(
        np.ascontiguousarray(np.concatenate(xy).reshape(-1), np.float64),
        np.ascontiguousarray(np.concatenate([np.asarray(parts[n][3], np.float64) for n in idx]), np.float64),
        starts, np.asarray([parts[n][1].width / 2 for n in idx], np.float64), road,
        float(2 * roadmesh.TUNNEL_SHOULDER + 1.0), float(TWIN_SHARE), float(TWIN_DZ_M), float(TWIN_STEP_M),
        float(ROW_LINE_STEP_M), float(TWIN_JOIN_M))
    return [([idx[int(m)] for m in members], np.asarray(line, np.float64).reshape(-1, 3), float(width))
            for members, line, width in rows]


def tube_groups(parts, subsea, rec):
    """(rows, twins) of the tunnel parts ([(fid, spec, xy, z, lon)]) that one tube is built round: rows of three or more
    side-by-side solved underwater bores (bore_rows: [(members, line (k, 3), width)]) and of the rest the pairs side by
    side (twin_tunnels: [(i, j, midline (k, 3), width)], indices into parts). The meshes' (_tunnel_chunks) and the
    clearance safety net's (TunnelProfiles._lanes_in_box) one rule. Pure."""
    rows = bore_rows(parts, subsea) if subsea else []
    in_row = {n for members, _l, _w in rows for n in members}
    if in_row:
        rest = [n for n in range(len(parts)) if n not in in_row]
        twins = [(rest[i], rest[j], mid, w) for i, j, mid, w in twin_tunnels([parts[n] for n in rest], rec)]
    else:
        twins = twin_tunnels(parts, rec)
    return rows, twins


def _shell_lanes(parts):
    """Pack the public carriageways around shared tubes, including open sections and joining lanes."""
    lanes = [(sp, np.c_[xy, z]) for _, sp, xy, z, _ in parts
             if sp is not None and sp.cls not in NON_PUBLIC_UNDER and len(xy) >= 2 and np.isfinite(z).all() and np.isfinite(xy).all()]
    return (np.concatenate([xyz for _, xyz in lanes]) if lanes else np.empty((0, 3), np.float64),
            np.r_[0, np.cumsum([len(xyz) for _, xyz in lanes], dtype=np.int64)],
            np.array([sp.width / 2 for sp, _ in lanes]), np.array([tube_clearance(sp) for sp, _ in lanes]))


def _shell_lines(parts, members, line, width, ref, lanes, height, transitions):
    """Yield (section, is shared, width, original axis, safe run). Only the structure is split."""
    if lanes is None:
        yield ref, True, width, line, line
        return
    fast.require(669, "tunnel_shell_plan")
    branches = [(np.c_[parts[q][2], parts[q][3]], parts[q][1].width, height(q)) for q in members]
    for i, w, run in fast._ef.tunnel_shell_plan(line, width, height(ref), branches, *lanes,
                                                roadmesh.TUNNEL_SHOULDER, TunnelProfiles.LANE_BOX_WALL_M):
        run = np.asarray(run, np.float64)
        if i is None:
            yield ref, True, w, line, run
            continue
        q, branch = members[i], branches[i][0]
        # A branch entirely on its original graded mouth band already has a
        # transition. A second portal on that short piece cuts the same slab twice.
        bands = transitions(q)
        if any(band > 0 and np.array_equal(run[end], branch[end]) and _length(run) <= band
               for end, band in zip((0, -1), bands)):
            continue
        yield q, False, w, branch, run


def _roof_arrays(roofs):
    """Pack emitted roof axes, inner half spans and minimum roof heights for the coverage check."""
    return (np.concatenate([r for r, _, _ in roofs]) if roofs else np.empty((0, 3), np.float64),
            np.r_[0, np.cumsum([len(r) for r, _, _ in roofs], dtype=np.int64)],
            np.array([w / 2 + roadmesh.TUNNEL_SHOULDER for _, w, _ in roofs], np.float64),
            np.array([h * roadmesh.TUNNEL_WALL_H / roadmesh.TUNNEL_H for _, _, h in roofs], np.float64))


def _tunnel_chunks(tunnels, cells, exact, terrain_paint=True):
    """The chunks of the tunnels crossing the tile box `exact`: the road surface ("deck", "tunnel": the tube is
    built around it, roadmesh.tunnel) and its lines, every one "fixed" at the floor's heights; a surface chunk
    ending at its part's end carries "portal": [start is one, end is one]. Twin tunnels (twin_tunnels): their surfaces
    are floors without a tube ("no_tube"), and one "tube_only" chunk along their midline (not drawn as a road) carries
    the tube round both, with the first's portals."""
    import rampmerges, roadmarkings
    out = []
    opened = tunnels.open_parts(cells, exact) if getattr(tunnels, "open_parts", None) is not None else []
    if opened:
        for fid, spec, xy, z, lon in opened:
            if not np.isfinite(z).all():
                continue
            pts = np.c_[xy, z]
            for look, w, line in [(look_of(spec), spec.width, pts)] + [
                    (lk, w2, ln) for lk, w2, ln in extras(spec, pts, lon, defer_dashes=True)
                    if lk["m"] not in (SIDEWALK["m"], GUTTER["m"], EDGE_DECAL["m"])]:
                for piece in clip_polyline(line, *exact):
                    for c in split(densify(simplify(piece))):
                        if len(c) >= 2:
                            # on the ground as any road (the grading lays the ground at its floor, Grader._open_tunnels:
                            # at the floor's own heights the ground graded from the grader's profile covered it
                            # outside 97th Street's arch, 2026-10-17)
                            out.append(_chunk(look, w, c))
    parts = [p for p in tunnels.parts(cells, exact) if np.isfinite(p[3]).all()]
    layouts = rampmerges.plans([(fid, sp, np.c_[xy, z], lon) for fid, sp, xy, z, lon in parts])
    # (T1: the sub-parts the road system's record built (its holes): their cover meets the ground, portals.cover; a
    # network on the legacy solve keeps its cover as before)
    rec = set(getattr(tunnels, "holes", None) or ()) if roadsys.TUNNELS else set()
    # (UNDERWATER_BOX: the solved underwater parts, whose side-by-side bores subsea holds at one floor: their floors
    # trimmed where they overlap as one surface, roadmesh.trim_overlaps' coplanar cut, as a record's are)
    subsea = _subsea_of(tunnels) or ()
    # (UNDERWATER_BOX, t1g: rows of three or more side-by-side solved underwater bores, one tube round each row; the
    # rest paired as before)
    rows, twins = tube_groups(parts, subsea, rec)
    in_row = {n for members, _l, _w in rows for n in members}
    twinned = {k for i, j, _, _ in twins for k in (i, j)} | in_row
    jobs = []                                   # (fid, its ends, [(look, width, line)])
    shell_lanes = _shell_lanes([*parts, *opened]) if subsea and (rows or twins) else None
    twin_floors = {}

    def shared_job(members, ref, line, width, row):
        wet = str(parts[ref][0]).split("#")[0] in subsea
        def height(q):
            return tunnels.height(parts[q][0]) if getattr(tunnels, "height", None) else roadmesh.TUNNEL_H
        def transitions(q):
            fid = parts[q][0]
            mouth = getattr(tunnels, "mouth", None)
            if MOUTH_HANDOVER and mouth and fid.split("#")[0] in subsea and height(q) < roadmesh.TUNNEL_H - 0.05:
                return [LOW_HOLE_M * on for on in mouth(fid)]
            return (0., 0.)
        for q, shared, w, original, run in _shell_lines(parts, members, line, width, ref,
                                                        shell_lanes if wet else None, height, transitions):
            fid, spec = parts[q][:2]
            look = {**TUNNEL, "tunnel": True, "tube_only": True, "rec": fid in rec}
            if shared and row:
                look["row"] = True
            if wet:
                look["uw_cover"] = True
                look["_fit_shoulders"] = shared and fid in twin_floors
                look["_cut_ends"] = (not np.array_equal(run[0], original[0]),
                                     not np.array_equal(run[-1], original[-1]))
            ends = (original[0, :2], original[-1, :2])
            jobs.append((fid, ends, [(look, w, run)], spec))

    for members, line, width in rows:
        if len(line) >= 2:
            ref = max(members, key=lambda n: (float(dnp.hypot(*np.diff(np.asarray(parts[n][2])[:, :2], axis=0).T).sum()), -n))
            shared_job(members, ref, line, width, True)
    for i, j, mid, width in twins:
        if len(mid) >= 2:
            if str(parts[i][0]).split("#")[0] in subsea and str(parts[j][0]).split("#")[0] in subsea:
                twin_floors[parts[i][0]] = tuple(np.ascontiguousarray(np.c_[parts[q][2], parts[q][3]]) for q in (i, j))
            shared_job((i, j), i, mid, width, False)
    for n, (fid, spec, xy, z, lon) in enumerate(parts):
        pts = np.c_[xy, z]
        # A covered road needs its own colliding floor even when its mapped surface normally belongs to the
        # terrain paint (rock/grass). That paint lies on the hill/seabed above the bore, never inside it.
        look = _deck_look(spec)
        lines = [] if look is None else [({**look, "deck": True, "tunnel": True, "no_tube": n in twinned, "rec": fid in rec,
                                           **({"twin_floor": True, "uw_cover": True} if str(fid).split("#")[0] in subsea
                                              else {})},
                                          spec.width, pts)]
        for look, w, line in rampmerges.trim(fid, extras(spec, pts, lon, defer_dashes=True), layouts):
            if look["m"] not in (SIDEWALK["m"], GUTTER["m"], EDGE_DECAL["m"]):     # (no ground beside a deck)
                lines.append((look, w, line))
        jobs.append((fid, (pts[0, :2], pts[-1, :2]), lines, spec))
    joints = _floor_joints(parts) if UNDERWATER_BOX else {}
    for fid, ends, lines, spec in jobs:
        length = max((float(dnp.hypot(*np.diff(np.asarray(ln)[:, :2], axis=0).T).sum()) for _, _, ln in lines
                      if len(ln) >= 2), default=0.0)
        for look, w, line in lines:
            guard = None
            if look.get("tunnel") and getattr(tunnels, "frame", None) is not None:
                # Whole sections, in a global datum: neighbouring tiles deduplicate them; anchor rebases and
                # geotile pivots cannot put the water exclusion at a different height from its mesh.
                q = simplify(np.asarray(line, np.float64), ztol=.1)
                import geotiles
                la, lo, h = geotiles.world_to_geodetic(tunnels.frame, q)
                nodes = np.c_[np.round(la, 8), np.round(lo, 8), np.round(h, 3)].tolist()
                height = tunnels.height(fid) + .2     # enclose both polylines' simplification/rounding and end overlap
                identity = hashlib.sha1(json.dumps([nodes, w, height], separators=(",", ":")).encode()).hexdigest()[:16]
                guard = {"id": f"{fid}:{identity}", "r": w / 2 + roadmesh.TUNNEL_SHOULDER + 1.,
                         "h": height, "nodes": nodes}
            fit_shoulders = look.get("_fit_shoulders")
            for piece in clip_polyline(line, *exact):
                # (UNDERWATER_BOX, t1g: side-by-side floors held at one floor and their row's tube kept to TWIN_FLOOR_ZTOL_M:
                # each simplified to SIMPLIFY_Z_M on its own came 1-6 cm apart, lips between them and the tube's shoulders)
                ztol = TWIN_FLOOR_ZTOL_M if fit_shoulders or look.get("twin_floor") or look.get("row") else SIMPLIFY_Z_M
                # The shared axis can be straight through a change of grade in one bore.
                # Sample its shoulders at ribbon spacing to keep that bore's grade.
                spacing = roadmesh.DRAPE_STEP if fit_shoulders else MAX_SPACING
                for c in split(densify(simplify(piece, ztol=ztol), spacing)):
                    if len(c) >= 2:
                        ch = _chunk(look, w, c)
                        ch["fixed"] = True
                        if any(look.get("_cut_ends", ())):
                            ch["shell_stop"] = [bool(cut and dnp.hypot(*(c[at, :2] - line[at, :2])) < 1e-3)
                                                for cut, at in zip(look["_cut_ends"], (0, -1))]
                        if fit_shoulders:
                            fast.require(669, "tunnel_twin_shoulders")
                            ch["shoulder_dz"] = fast._ef.tunnel_twin_shoulders(
                                np.asarray(ch["n"], np.float64), *twin_floors[fid], ch["w"] / 2)
                        if look.get("tunnel") and look.get("deck") and look.get("twin_floor") and BOX_FLOOR_PAD_M:
                            # (t1k: an underwater floor's slab BOX_FLOOR_PAD_M wider each side than its carriageway: its
                            # edge stood 12 cm off the row tube's shoulders at Drogden, 40 crack points along the lanes.
                            # Every tunnel's floor so (a merge's floor at Bergen's Lovstakk junctions 0.25-0.5 m short
                            # of the next section's: 66 -> 30 crack points there) put the dry tunnels' wider slabs into
                            # their walls' and openings' room: 12 more of them worse on the drivability keys)
                            ch["slab_pad"] = BOX_FLOOR_PAD_M
                        if look.get("tunnel") and look.get("deck") and UNDERWATER_BOX and not look.get("no_tube"):
                            # (t1k: a floor in its own tube keeps its whole width under another deck over it: its tube
                            # does, roadmesh.trim_overlaps; pulled in, its edge stood 0.25-0.5 m off its own tube's
                            # shoulder under a floor 3.3 m over it at Bergen's Lovstakk junctions, a crack along the lanes)
                            ch["keep_edges"] = True
                        if look.get("tunnel") and look.get("deck") and joints:
                            # (t1j: a floor's end at a joint with the next section's or part's floor ends on the
                            # joint's own line, as a cut on a tile's edge does: roadmesh.skew_ends' ct0 / ct1)
                            for e, at in ((0, 0), (1, -1)):
                                jd = joints.get((fid, e))
                                if jd is not None and float(dnp.hypot(*(c[at, :2] - ends[e]))) <= 1e-3:
                                    ch[f"ct{e}"] = jd
                        if look.get("tunnel"):
                            if guard is not None:
                                ch["waterguard"] = guard
                            ch["tunnel"] = True
                            ch["deck"] = not look.get("tube_only")      # (a twin's tube: no floor, no road surface)
                            ch["tunnel_len"] = round(length, 1)             # (the whole sub-part's: sound_boxes)
                            if spec.cls in CONCRETE_WALL_CLASSES:
                                ch["concrete"] = True   # (a major road's low arch: concrete, as its cutting's walls)
                            # (uw_cover: a solved underwater part's tube, its cover's top COVER_OVER_BOX over the
                            # crown, roadmesh.tunnel -> portals.cover)
                            for flag in ("no_tube", "tube_only", "rec", "twin_floor", "row", "uw_cover"):
                                if look.get(flag):
                                    ch[flag] = True
                            if getattr(tunnels, "height", None) is not None:
                                ch["tunnel_h"] = tunnels.height(fid)
                            if getattr(tunnels, "portal_ups", None) is not None:
                                u0, u1 = tunnels.portal_ups(fid)
                                at = lambda p: u0 if dnp.hypot(*(p - ends[0])) < 0.5 else u1    # noqa: E731
                                ch["portal_up"] = [at(c[0, :2]), at(c[-1, :2])]
                            if getattr(tunnels, "cap_m", None) is not None:
                                c0, c1 = tunnels.cap_m(fid)
                                if c0 is not None or c1 is not None:
                                    atc = lambda p: c0 if dnp.hypot(*(p - ends[0])) < 0.5 else c1    # noqa: E731
                                    ch["cap_m"] = [atc(c[0, :2]), atc(c[-1, :2])]
                            m0, m1 = tunnels.mouth(fid) if getattr(tunnels, "mouth", None) is not None else (True, True)
                            isp = lambda p: bool((dnp.hypot(*(p - ends[0])) < 0.5 and m0) or      # noqa: E731
                                                 (dnp.hypot(*(p - ends[1])) < 0.5 and m1))
                            ch["portal"] = [isp(c[at, :2]) and not stopped for at, stopped
                                            in zip((0, -1), ch.get("shell_stop", (False, False)))]
                        out.append(ch)
    out.extend(rampmerges.chunks(layouts, exact, fixed=True))
    import portals                  # (the ground round each mouth: its headwall, wing walls and the tube's cover)
    import sys
    out = portals.fit(sys.modules[__name__], tunnels, cells, out, parts)
    return roadmarkings.paint(out)


FLOOR_JOINT_M = 1e-3        # m: two tunnel floors' ends this near are one joint (_floor_joints)
FLOOR_JOINT_COS = 0.9848    # ... the two going on within 10 degrees of straight


def _floor_joints(parts):
    """(BNE_ROADSYS=surface, t1j) {(fid, 0 | 1): the joint's line there (unit (x, y), toward the part's left)} of the
    tunnel sub-parts `parts` ([(fid, spec, xy, z, lon)]) whose start / end meets another sub-part's end (the next
    section of its part, the part going on): the mean of the two floors' normals at the joint, the same line from
    either side. Each floor's ribbon ended square to its own last segment: two sections of one bore meeting at a bend
    of half a degree left a wedge up to 4.5 cm wide between their slabs, open to the terrain's hole under it (the
    Elbtunnel's north mouths, 5 m in, where a low box goes on as a full tube; 2026-11-28). Pure."""
    ends = []
    for n, (_fid, _spec, xy, _z, _lon) in enumerate(parts):
        xy = np.asarray(xy, np.float64)[:, :2]
        if len(xy) >= 2 and np.isfinite(xy).all():
            ends.append((n, 0, xy[0], xy[1] - xy[0]))            # (its way into the part from its start)
            ends.append((n, 1, xy[-1], xy[-1] - xy[-2]))         # (its way out of the part at its end)
    out = {}
    for n, e, p, t in ends:
        # (two floors and no third: a junction inside a tunnel is the junction's own business; going on within
        # FLOOR_JOINT_COS of straight: a floor turning into another at a joint is no one slab either. Every joint so
        # joined put the floors' ends askew at Paris's and Bergen's underground junctions: 280 and 156 more lips)
        met = [(m, f, u) for m, f, q, u in ends if m != n and float(dnp.hypot(*(p - q))) <= FLOOR_JOINT_M]
        if len(met) != 1:
            continue
        m, f, u = met[0]
        # (the other floor's way through the joint in this part's own direction of travel)
        u = u if f != e else -u
        lt, lu = float(dnp.hypot(*t)), float(dnp.hypot(*u))
        if lt <= 1e-9 or lu <= 1e-9 or float(t[0] * u[0] + t[1] * u[1]) < FLOOR_JOINT_COS * lt * lu:
            continue
        if abs(float(parts[n][1].width) - float(parts[m][1].width)) > 1e-6:
            continue                    # (two widths: no one edge to share)
        d = np.array([-t[1], t[0]]) / lt + np.array([-u[1], u[0]]) / lu
        ld = float(dnp.hypot(*d))
        if ld > 1e-6:
            out[(parts[n][0], e)] = [float(d[0] / ld), float(d[1] / ld)]
    return out


BOX_FLOOR_PAD_M = 0.3       # m an underwater floor's slab reaches past its carriageway each side (_tunnel_chunks: under
                            # its tube's shoulders; the mouth hand-over's drop band, handover.PAST_EDGE_M 0.15 m past the
                            # carriageway, lies on it, and mouth_tops gives the slab's own width). 0.6 m (on every
                            # tunnel's floor): Paris's slabs reached into other floors' gaps, 4 -> 61 crack points


def _bridge_chunks(frame, bseen, elev, exact, bridges=None, cells=None, walks=None, shift_of=None, width_of=None,
                   context_of=None, context_m=None, left_hand=False, country=None, sheet_marks=None, surface=None):
    """The chunks of the bridges crossing the tile box `exact` (deck surfaces flagged "deck", their
    centre / edge lines; every bridge chunk "fixed": its z is the deck's, not the ground's). Deck
    heights: from `bridges` (BridgeProfiles: whole chains, shared by every tile), else from the
    chains found among the given cells (deck_heights; tests). context_m: surrounding decks to retain (default
    DECK_CONTEXT_M); furniture needs enough context to decide the next support of an owned wire span.
    sheet_marks: a list that gets deck_pads' skip (BNE_ROADSHAPE=sheet: _sheet_marks)."""
    def marks_of(fid, spec, pts, lon, ws):
        got = copies_of(cells).get(fid)
        if not got and fid in bseen:
            got = [bseen[fid][:2]]
        import lanesections
        tags = lane_tags(*got[0]) if got else None
        ex = extras(spec, pts, lon, left_hand, country, tags, ws, defer_dashes=True,
                    phase=lanesections.phase(*got[0]) if got else 0.)
        return section_lines(ex, *got[0], spec, pts, frame, lon, left_hand, country, ws) if got else ex

    if bridges is not None:
        margin = DECK_CONTEXT_M if context_m is None else float(context_m)
        near = (exact[0] - margin, exact[1] - margin, exact[2] + margin, exact[3] + margin)
        shaped = roadshape.DECKS and hasattr(bridges, "parts_shaped")
        shapes = None

        def take(box_):
            # (BNE_ROADSHAPE=decks: each part with its shape, from the store its line comes from)
            rows = [(fid, spec, np.c_[xy, z], lon, rec) for fid, spec, xy, z, lon, rec in
                    bridges.parts_shaped(cells, box_) if np.isfinite(z).all()]
            return [r[:4] for r in rows], [r[4] for r in rows]
        if shaped:
            got, shapes = take(near)
        else:
            got = [(fid, spec, np.c_[xy, z], lon) for fid, spec, xy, z, lon in bridges.parts(cells, near)
                   if np.isfinite(z).all()]
        if any(dnp.norm(np.diff(p[:, :2], axis=0), axis=1).sum() <= roadmesh.JUNCTION_MAX_PART_M
               for _fid, _sp, p, _lon in got):
            # A short branch can meet its fork outside the usual parapet context. Both tiles need all incident
            # complete profiles, even the tile holding only that branch's far abutment. parts() adds NEAR_M.
            # (BNE_ROADSHAPE=sheet: not widened for the forks, whose input is read apart: _sheet_window_parts)
            reach = 3 * roadmesh.JUNCTION_MAX_PART_M + DECK_CONTEXT_M
            margin = max(0.0, reach - NEAR_M)
            x0, y0, x1, y1 = exact
            cell_fn = getattr(bridges, 'cell_fn', None)
            if cell_fn is not None:
                # Enlarging only the geometric filter is insufficient: parts() enumerates the supplied cells,
                # so a fork just across a source-cell boundary would still be missing from one tile's surface.
                la, lo, _ = frame.enu_to_geodetic(np.array([x0-reach, x1+reach, x0-reach, x1+reach]),
                                                  np.array([y0-reach, y0-reach, y1+reach, y1+reach]), 0.0)
                keys = mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max()))
                cells = list(cells or ())
                known = {str(meta[0]) for f in cells if f is not None
                         for meta in [getattr(f, '_bnge_cell', None)] if meta}
                for key in keys:
                    if str(key) not in known:
                        features = cell_fn(key)
                        if features is None:
                            # (a neighbour cell not at hand, a slow first visit or offline: the tile is built without
                            # its fork and not cached as complete, built again next visit; raising failed the whole
                            # road tile, PR #720's first version)
                            import revisit
                            revisit.fault()
                            continue
                        cells.append(features)
            if context_of is not None:
                walks, shift_of, width_of = context_of(cells)
            if shaped:
                got, shapes = take((x0 - margin, y0 - margin, x1 + margin, y1 + margin))
            else:
                got = [(fid, spec, np.c_[xy, z], lon) for fid, spec, xy, z, lon in
                       bridges.parts(cells, (x0 - margin, y0 - margin, x1 + margin, y1 + margin))
                       if np.isfinite(z).all()]
        dd = getattr(bridges, "depth_of", None)
        # (BNE_ROADSHAPE=sheet: the forks from their own wider input, never drawn: _sheet_window_parts)
        # (no cost where no fork can touch the tile: every tile a fork reaches draws its one-way branch)
        wide = (_sheet_window_parts(bridges, frame, cells, exact)
                if roadshape.SHEET and any(_travel(sp) != 0 for _f, sp, _p, _l in got) else None)
        pf = getattr(bridges, "profiled_ids", None) if roadshape.PROFILE_BUILT and wide is not None else None
        pf = pf() if pf is not None else None
        covered, face_chunks = {}, []
        if surface is not None and any(sp.cls in ("motorway", "trunk") for _, sp, _, _ in got):
            import roadsurf3_decks
            import revisit
            def surface_parts(full_cells, bbox):
                shapes_in_window = solved = None
                if shaped:
                    records = [(fid, sp, np.c_[xy, z], lon, shape, isinstance(z, _SurfaceHeights)) for fid, sp, xy, z, lon, shape in
                               bridges.parts_shaped(full_cells, bbox) if np.isfinite(z).all()]
                    parts = [r[:4] for r in records]
                    shapes_in_window = [r[4] for r in records]
                    solved = [r[5] for r in records]
                else:
                    parts = [(fid, sp, np.c_[xy, z], lon) for fid, sp, xy, z, lon in
                             bridges.parts(full_cells, bbox) if np.isfinite(z).all()]
                context = context_of(full_cells) if context_of else (walks or {}, shift_of, width_of)
                return roadsurf3_decks.prepare(parts, shapes_in_window, exact, context, dd, frame, country,
                                               surface["cell_fn"], surface.get("lane_memo"), solved)

            with revisit.scope() as deck_scope:
                try:
                    covered, face_chunks, skip = _sheet_window_parts(bridges, frame, cells, exact, surface_parts)
                    if sheet_marks is not None:
                        sheet_marks.extend(skip)
                except Exception as ex:
                    import logging
                    revisit.fault()
                    logging.getLogger("earthd.roadsurf3").warning("deck surface: %s", ex)
            surface["deck_short"] = not deck_scope.kept_until()[0]
        depth = {d[0]: dd(d[0]) for d in got} if dd else None
        if not covered:
            return _deck_chunks(got, exact, bridges._ground, depth, walks, shift_of, width_of, context_m,
                                marks_of=marks_of, shapes=shapes, sheet_wide=wide, sheet_marks=sheet_marks,
                                profiled=pf)
        if wide is not None:
            wide = [d for d in wide if _sheet_key(d[0], d[2]) not in covered]
        ordinary, by_group = [], {}
        for i, (fid, _, p, _) in enumerate(got):
            key = _sheet_key(fid, p)
            if key in covered:
                group, cut, wide_cut, dz = covered[key]
                if any(dz):
                    p = p.copy()
                    p[:, 2] += dz
                    got[i] = (fid, got[i][1], p, got[i][3])
                by_group.setdefault(group, ([], (cut, wide_cut)))[0].append(i)
            else:
                ordinary.append(i)

        def chunks_for(indices, cuts=None):
            return _deck_chunks([got[i] for i in indices], exact, bridges._ground, depth, walks, shift_of,
                                width_of, context_m, marks_of=marks_of, shapes=[shapes[i] for i in indices]
                                if shapes is not None else None, sheet_wide=wide, sheet_marks=sheet_marks,
                                profiled=pf, surface_cuts=cuts)
        for indices, cuts in by_group.values():
            face_chunks.extend(chunks_for(indices, cuts))
        return chunks_for(ordinary) + face_chunks
    if not bseen:
        return []
    parts = []                                  # (fid, spec, xy (k, 2), lon)
    for fid in sorted(bseen):
        feats, i, spec = bseen[fid]
        for ring in bridge_parts(feats, i):
            if len(ring) >= 2:
                e, n = mapgeom.enu_xy(feats, frame, ring)
                parts.append((fid, spec, densify(np.stack([e, n], axis=1), DECK_STEP),
                              float(np.mean(ring[:, 0]))))
    if not parts:
        return []

    def ground(xy):
        la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        h = np.asarray(elev(la, lo), np.float64)
        return frame.geodetic_to_enu(la, lo, h)[2]
    zs = deck_heights([p[2] for p in parts], ground)
    allxy = np.concatenate([p[2] for p in parts])
    gz = ground(allxy)                          # one call: the ground under every deck point
    decks, k = [], 0
    for (fid, spec, xy, lon), z in zip(parts, zs):
        g = gz[k:k + len(xy)]
        k += len(xy)
        if not np.isfinite(z).all():
            continue
        # never below the ground under it (2026-10-11: abutments on low spots buried decks), then
        # smoothed along it like a road profile (the ends keep their heights: the abutments)
        g = g + DECK_CLEAR
        z = np.maximum(z, g)
        if len(z) > 3:          # (the ends' trend kept: smoothed then pinned, the deck bent up beside an abutment)
            import grading
            z = np.maximum(_smooth_pinned(z, DECK_STEP, grading.SIGMA_M), g)
        decks.append((fid, spec, np.c_[xy, z], lon))
    return _deck_chunks(decks, exact, ground, walks=walks, shift_of=shift_of, width_of=width_of,
                        context_m=context_m, marks_of=marks_of, sheet_marks=sheet_marks)


DECK_CONTEXT_M = 24.0   # m around a tile its bridges' decks are passed as context (roadmesh.deck: whether an edge has
                        # another deck beside it; a parapet stood across the lanes at a tile seam, the deck beside it
                        # in the next tile, Queensboro Bridge 2026-10-17)


def _deck_look(spec):
    """A bridge deck's look: the concrete of a `surface=concrete` street (it stays concrete over the bridge) or of a
    motorway's or trunk road's (DECK_CONCRETE_CLASSES), else asphalt — and asphalt for rock/grass surfaces, whose ground mask cannot be painted on a deck at all."""
    if not terrain_surface(spec) and spec.kind == "paved" and spec.surf == "concrete":
        return DECK_CONCRETE_STREET
    if DECK_CONCRETE_ON and spec.kind == "paved" and spec.cls in DECK_CONCRETE_CLASSES:
        return DECK_CONCRETE
    return DECK


def _corner_look(point, roads):
    """A junction's corner-fill polygon look: the asphalt of the paved streets meeting there, or the concrete of
    them when a concrete street is within CORNER_CONCRETE_M of the corner (its wedges would otherwise be asphalt
    wedges in a concrete junction)."""
    px, py = float(point[0]), float(point[1])
    for _fid, spec, pts, _lon in roads:
        if spec.kind == "paved" and spec.surf == "concrete":
            if dnp.hypot(pts[:, 0] - px, pts[:, 1] - py).min() <= CORNER_CONCRETE_M:
                return CONCRETE
    return LOOK["paved"]


DECK_JOIN_M = 1.0       # m: deck parts' ends this close go on one from the other (no parapet end there)
ABUT_GROUND_M = 1.0     # a deck part's end within this of the ground under it is an abutment (roadmesh.deck: its
                        # parapets ramp down there to the approach)


def _abutments(pts, ground_fn):
    """[(x, y)] of the ends of a deck part (pts (k, 3)) that land on the ground (within ABUT_GROUND_M); [] without
    ground_fn. Never raises."""
    if ground_fn is None or len(pts) < 2:
        return []
    try:
        ends = np.asarray(pts, np.float64)[[0, -1]]
        g = np.asarray(ground_fn(ends[:, :2]), np.float64)
        return [(float(e[0]), float(e[1])) for e, gz in zip(ends, g) if e[2] - gz <= ABUT_GROUND_M]
    except Exception:
        return []


# Junction pads on bridges: where deck parts meet (with each other, or with a ground road going on from the joint), the
# convex hull of their carriageways within PAD_REACH_M of the joint is paved at their heights (roadmesh.deck draws it,
# colliding): the corner of a turn, the wedge where a ramp leaves, a wider deck's edge past a narrower street's. The map
# leaves those open, over whatever lies under the bridge: at North Charles Street over I-83 in Baltimore the AI cut the
# corner onto the station's road and fell 6 m into the motorway's cut, 2 of 2 runs (2026-10-29). None where a deck simply
# goes on straight from another part (BNE_DECK_PADS=off: none at all).
PADS_ON = os.environ.get("BNE_DECK_PADS", "on") != "off"
PAD_REACH_M = 12.0
PAD_STEP_M = 2.0
PAD_JOIN_M = 0.75           # m: ends this near are one joint (_skew_decks' tolerance)
PAD_JOIN_Z_M = 0.75         # m: the full endpoint height spread of a physical joint, never a stacked crossing
PAD_GROUND_M = 1.0          # m: a ground road's end this near a joint goes on from it
PAD_STRAIGHT_COS = -0.97    # two parts leaving a joint this straight need none
# The pad reaches PAD_MARGIN_M past the carriageways (a turn cut across the corner stays that far from its rim); the
# decks' parapets stand nowhere inside it, and its rim has a railing where the ground under it lies PAD_WALL_DROP_M or
# more lower, except where a carriageway leaves it (within its half width + PAD_OPEN_M): the station road's parapet
# began at the joint, in the turn's path, and the AI clipped its end (Charles Street over I-83, 2026-10-29).
PAD_MARGIN_M = 2.5
PAD_OPEN_M = 0.75
PAD_WALL_DROP_M = 1.0
PAD_RIM_STEP_M = 1.0


# A bridge's abutment (its only deck at the joint, ending on the ground: ABUT_GROUND_M) has solid ground under the joint:
# the pad squares up the approach roads' meeting with it and takes just the deck's end of it (PAD_ABUT_REACH_M). Reaching
# PAD_REACH_M along the deck it took the parapets off 14 m of it at each end, a gap with a sloped end section either side
# of it (the Juri overpass over Tallinna ringtee: 29 m of the 57 m deck had parapets; BNE_PAD_ABUT=off: as before).
PAD_ABUT_ON = os.environ.get("BNE_PAD_ABUT", "on") != "off"
PAD_ABUT_REACH_M = 0.5

PAD_FORK_MARGIN_M = 0.45    # m: a fork's pad past its carriageways (roadmesh.PARAPET_W: the decks' own slab edges)
PAD_FORK_OPEN_M = 0.1       # ... its rim open only where a carriageway crosses it (PAD_OPEN_M is past its sides)
PAD_FORK_COS = 0.85         # two parts leaving a joint this close in direction run on side by side (a fork) ...
PAD_FORK_STRAIGHT_COS = -0.9    # ... or this straight on from each other


def _fork(parts):
    """Whether the parts at a joint ([(line from the joint (k, 2), z, half width)]) make a fork or merge: every pair
    goes straight on from each other or runs on side by side (PAD_FORK_*), none at an angle. A ramp parting from its
    motorway on a viaduct had a junction pad: a box wider than both decks, its railings standing out past their
    parapets (the user, 2026-10-31, I-95 by the Middle Branch: "right at the start of a split the shoulder lane and
    barrier can bug out"): its pad reaches only the decks' own edges (PAD_FORK_MARGIN_M). Pure."""
    d = []
    for line, _z, _h in parts:
        ln = np.asarray(line, np.float64)[:, :2]
        s_ = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
        v = ln[min(int(np.searchsorted(s_, 10.0)), len(ln) - 1)] - ln[0]
        n = float(dnp.hypot(*v))
        if n < 1e-6:
            return False
        d.append(v / n)
    for a in range(len(d)):
        for b in range(a + 1, len(d)):
            c = float(dnp.dot(d[a], d[b]))
            if PAD_FORK_STRAIGHT_COS < c < PAD_FORK_COS:
                return False
    return True


def deck_shift_fn(frame, cells, urban_fn=None, widths=None, left_hand=False):
    """shift_of(fid, pts (k, 2+)) -> per point the lateral shift (m, + left) of deck part fid at a merge / split
    (lane_shifts of its feature in cells, the tile's road specs) and where placement=* puts its lanes (Placement, its
    bridge spec), or None: one rule for the deck chunks (build_tile) and the junction pads round a tile (deck_pads'
    callers), so a fork's pad meets its decks."""
    where = copies_of(cells)
    placement = placement_context(cells, urban_fn, widths, left_hand)

    def shift_of(fid, pts):
        got = where.get(str(fid))
        if not got:
            return None
        ls = joint_desc(got, lambda f: lane_shifts(f, urban_fn, widths, left_hand))
        if not ls and not placement.on:
            return None
        pts = np.asarray(pts, np.float64)
        la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
        out = shift_at(ls, lo, la) if ls else None
        if placement.on:
            f, i = got[0]
            pl = placement.shift(f, i, lo, la, bridge_specs(f)[i], fid)
            if pl is not None:
                out = pl if out is None else np.asarray(out, np.float64) + pl
        return out
    return shift_of


def shifted_parts(parts, shift_of):
    """bridges.parts' (fid, spec, xy, z, lon) with each xy shifted by shift_of (deck_shift_fn)."""
    out = []
    for fid, spec, xy, z, lon in parts:
        sh = shift_of(fid, xy) if shift_of else None
        if sh is not None:
            xy = offset_polyline(np.c_[np.asarray(xy, np.float64)[:, :2], np.zeros(len(xy))], sh)[:, :2]
        out.append((fid, spec, xy, z, lon))
    return out


def _pad_height_groups(parts):
    """Split XY-coincident incident roads by endpoint height, with no transitive joins between levels.

    Height ordering makes membership independent of deck input order. Keep the original order within each
    group so an ordinary connected junction retains the native hull's existing input and tie behavior.
    """
    groups = []
    for i in sorted(range(len(parts)), key=lambda k: float(parts[k][1][0])):
        z = float(parts[i][1][0])
        if not groups or z - float(parts[groups[-1][0]][1][0]) > PAD_JOIN_Z_M:
            groups.append([])
        groups[-1].append(i)
    return [[parts[i] for i in sorted(group)] for group in groups]


def _abutment_end(part, ground_fn):
    """part (line from the joint (k, 2), z, half width) of the only deck at a joint, cut to PAD_ABUT_REACH_M when its end
    lies on the ground (within ABUT_GROUND_M of ground_fn there): its abutment, else unchanged. Pure given ground_fn."""
    line, z, half = part
    try:
        gz = float(np.asarray(ground_fn(line[:1]), np.float64)[0])
    except Exception:
        return part
    if not np.isfinite(gz) or z[0] - gz > ABUT_GROUND_M:
        return part
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
    if s[-1] <= PAD_ABUT_REACH_M:
        return part
    keep = s < PAD_ABUT_REACH_M
    cut = np.array([dnp.interp(PAD_ABUT_REACH_M, s, line[:, 0]), dnp.interp(PAD_ABUT_REACH_M, s, line[:, 1])])
    return (np.vstack([line[keep], cut]), np.r_[z[keep], dnp.interp(PAD_ABUT_REACH_M, s, z)], half)


# The pads of joints a deck part no longer than PAD_MERGE_M links are one pad, the hull of all their parts (GitHub #1083:
# a junction over a lid, Rautenweg over the S1, is four joints 6-13 m apart: their pads overlapped at their own heights,
# each one's railing standing in the others'; roadmesh puts the merged pad on the junction's one field).
# BNE_PAD_MERGE_M=0: per joint, as before.
PAD_MERGE_M = float(os.environ.get("BNE_PAD_MERGE_M", "24"))


def _padded(parts):
    """Whether a joint's parts [(line from the joint, z, half)] get a pad: two or more, two not going on straight."""
    if len(parts) < 2:
        return False
    if len(parts) == 2:
        d = []
        for line, _z, _h in parts:
            v = line[min(len(line) - 1, 1)] - line[0]
            d.append(v / max(dnp.hypot(*v), 1e-9))
        return float(dnp.dot(d[0], d[1])) >= PAD_STRAIGHT_COS
    return True


def _merge_pad_joints(joints, owner):
    """joints [(q, parts)] with those whose pads a deck part no longer than PAD_MERGE_M links made one: (q the joints'
    mean, its .joints the joints, every part of them). earthfast.pad_links."""
    if PAD_MERGE_M <= 0 or len(joints) < 2:
        return joints
    import fast
    fast.require(241, "pad_links")
    jp, dk, dl = [], [], []
    for k, (_q, parts) in enumerate(joints):
        for part in parts:
            o = owner.get(id(part))
            ok = o is not None and o[2] is part
            jp.append(k)
            dk.append(o[0] if ok else -1)
            dl.append(o[1] if ok else 0.0)
    padded = np.array([1 if _padded(parts) else 0 for _q, parts in joints], np.int64)
    comp = np.asarray(fast._ef.pad_links(np.array(jp, np.int64), np.array(dk, np.int64), np.array(dl, np.float64),
                                         padded, PAD_MERGE_M))
    out = []
    for k, (q, parts) in enumerate(joints):
        r = int(comp[k])
        if r < 0:
            out.append((q, parts))
        elif r == k:
            ks = np.flatnonzero(comp == r)
            m = np.mean([joints[i][0] for i in ks], axis=0).view(_Merged)
            m.joints = np.array([joints[i][0] for i in ks])
            out.append((m, [p for i in ks for p in joints[i][1]]))
    return out


class _SurfaceHeights(np.ndarray):
    """Solved S4 heights attached to this exact part, including across frame mappings."""


class _ShapedLine(np.ndarray):
    """A published deck line carrying its roadshape shape and the number of points its solve had (BNE_ROADSHAPE=decks):
    one value in `done`, so no reader pairs one solve's line with another's shape (Codex review)."""


def _shaped_line(xy, rec, raw_n):
    out = np.asarray(xy, np.float64).view(_ShapedLine)
    out.shape_rec = rec
    out.raw_n = int(raw_n)
    return out


class _Merged(np.ndarray):
    """A merged pad's centre (the joints' mean) carrying its joints."""


def deck_pads(decks, ground_roads, box, ground_fn, own=True, skip=()):
    """[(ring (k, 3), centre (3,), walls [(pts (m, 3), out (m, 2))])] of the junction pads of the joints of decks
    [(fid, spec, xy (k, 2), z (k,))] (the bridge parts round tile box, as bridges.parts gives them) whose joint the box
    owns (own False: every joint, the parapets' test round the tile); ground_roads [(fid, spec, pts (k, 2+), _)] the
    ground carriageways near it (build_tile roads_out), the ground's heights ground_fn(xy) (the decks' abutments').
    Only endpoints at matching elevations share a pad; XY-coincident stacked roads stay separate.
    walls: the rim's railings (PAD_*). earthfast.deck_pad, deck_pad_rim. Pure given ground_fn."""
    if not PADS_ON or not decks:
        return []
    import fast
    fast.require(113, "deck_pad_rim")
    join = _EndJoin(PAD_JOIN_M)
    nodes, inc = [], {}
    owner = {}                  # id(part tuple) -> (deck index, its length)
    for di, (fid, spec, xy, z) in enumerate(decks):
        xy = np.asarray(xy, np.float64)[:, :2]
        z = np.asarray(z, np.float64)
        if len(xy) < 2 or not np.isfinite(z).all():
            continue
        length = float(dnp.hypot(*np.diff(xy, axis=0).T).sum())
        for at in (0, -1):
            nd = join(xy[at])
            if nd == len(nodes):
                nodes.append(xy[at].copy())
            line, zz = (xy, z) if at == 0 else (xy[::-1], z[::-1])
            part = (line, zz, spec.width / 2)
            owner[id(part)] = (di, length, part)
            inc.setdefault(nd, []).append(part)
    if PAD_ABUT_ON:
        for incident in inc.values():
            if len(incident) == 1:
                incident[0] = _abutment_end(incident[0], ground_fn)
    out = []
    gl = [(np.asarray(pts, np.float64)[:, :2], spec.width / 2) for _fid, spec, pts, _ in ground_roads
          if spec is not None and len(pts) >= 2]
    # the ground roads' ends, each road's first then last ((2 len(gl), 2)): a joint's distances to all of them in one
    # dnp.hypot (the same bits as one call per end: elementwise; 21k scalar calls a cold Manhattan visit)
    ends = np.array([line[at] for line, _half in gl for at in (0, -1)], np.float64).reshape(-1, 2)
    joints = []
    # (road revamp v2 P2b: a fork whose decks are one slab has no pad; skip: the forks' nodes [x, y, z, the branch's
    # id] from their records alone (build_tile's sheet_marks, _sheet_marks): every tile near a fork the same list)
    sheet_nodes = [(np.asarray(q[:3], np.float64), str(q[3]) if len(q) >= 4 else None) for q in skip if len(q) >= 3]
    omitted = []                # (the union branches' arms left out of their pads: they still open its rim)
    for nd, incident in sorted(inc.items()):
        q = nodes[nd]
        if own and not box_owns(box, float(q[0]), float(q[1])):
            continue
        groups = _pad_height_groups(incident)
        # (only the height group of the fork's own decks: a junction on another level at the same point keeps its pad)
        at = [(p, f) for p, f in sheet_nodes if float(dnp.hypot(*(q - p[:2]))) <= PAD_JOIN_M + roadshape.SHEET_JOIN_M]
        rests = set()
        if at:
            kept = []
            for g in groups:
                hit = [f for p, f in at if abs(float(np.mean([float(x[1][0]) for x in g])) - float(p[2])) <= PAD_JOIN_Z_M]
                if not hit:
                    kept.append(g)
                    continue
                # P2c: only the union's branches leave the pad (their road is on the union's slab); an arm meeting
                # there that is in no union (a third deck at the node) keeps the pad of the rest: the corner it uses
                # (if it is still a pad with its ground approaches: below). A fork alone (the through deck and its
                # straight going on) has none, as before. A marker whose branch is not in this group (another
                # junction near it) takes nothing from it (Codex P2c r1).
                if None in hit:
                    continue                    # (a marker without its branch: P2b's whole group)
                drop = [x for x in g if id(x) in owner and str(decks[owner[id(x)][0]][0]) in hit]
                if not drop:
                    kept.append(g)
                    continue
                rest = [x for x in g if not any(x is y for y in drop)]
                omitted.extend(drop)
                if rest:                    # (none left: no pad, nothing for the ground approaches to join: r2)
                    rests.add(id(rest))
                    kept.append(rest)
            groups = kept
            if not groups:
                continue
        near = np.flatnonzero(dnp.hypot(ends[:, 0] - q[0], ends[:, 1] - q[1]) < PAD_GROUND_M).tolist()
        for e in near:
            line, half = gl[e >> 1]
            ln = line if e & 1 == 0 else line[::-1]
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
            keep = s <= PAD_REACH_M + 2 * PAD_STEP_M
            ln = ln[keep] if keep.sum() >= 2 else ln[:2]
            zz = np.asarray(ground_fn(ln), np.float64)
            if not np.isfinite(zz).all():
                continue
            # A street underneath an elevated endpoint is not its approach. If a street could match
            # two nearby groups, attach it only to the nearest one; it must not join them transitively.
            matches = []
            for k, group in enumerate(groups):
                heights = [float(p[1][0]) for p in group]
                if max(max(heights), zz[0]) - min(min(heights), zz[0]) <= PAD_JOIN_Z_M:
                    matches.append((abs(float(zz[0]) - float(np.mean(heights))), k))
            if matches:
                groups[min(matches)[1]].append((ln, zz, half))
        joints.extend((q, parts) for parts in groups if id(parts) not in rests or _padded(parts))
    joints = _merge_pad_joints(joints, owner)
    for q, parts in joints:
        if len(parts) < 2:
            continue
        if not isinstance(q, _Merged) and not _padded(parts):
            continue                            # (a deck going on straight: its own end, an abutment, no corner)
        # a ramp parting from or joining its road (no corner to cut): its joint paved just to the decks' edges (their
        # slabs' PARAPET_W), the rim's railing the outer one where the parts' own stop, overlapping each other there
        margin = PAD_FORK_MARGIN_M if _fork(parts) else PAD_MARGIN_M
        pts = np.ascontiguousarray(np.concatenate([p[0] for p in parts]), np.float64)
        zz = np.ascontiguousarray(np.concatenate([p[1] for p in parts]), np.float64)
        off = np.r_[0, np.cumsum([len(p[0]) for p in parts])].astype(np.int64)
        halves = np.array([p[2] for p in parts], np.float64)
        hull = np.asarray(fast._ef.deck_pad(pts, zz, off, halves + margin, PAD_REACH_M, PAD_STEP_M), np.float64)
        if len(hull) < 3:
            continue
        zc = float(np.mean([p[1][0] for p in parts]))
        r_pts, r_off, r_halves = pts, off, halves
        # (its own level's only: a ramp left out of a pad below or above opens nothing here, Codex P2c r2)
        extra = [o for o in omitted if abs(float(o[1][0]) - zc) <= PAD_JOIN_Z_M
                 and any(float(dnp.hypot(*(o[0][0] - p[0][0]))) <= PAD_JOIN_M + roadshape.SHEET_JOIN_M for p in parts)]
        if extra:                   # (P2c: no railing across a union branch leaving the pad, Codex r1)
            r_pts = np.ascontiguousarray(np.concatenate([pts] + [np.asarray(o[0], np.float64) for o in extra]))
            r_off = np.r_[off, off[-1] + np.cumsum([len(o[0]) for o in extra])].astype(np.int64)
            r_halves = np.r_[halves, [o[2] for o in extra]].astype(np.float64)
        rim = np.asarray(fast._ef.deck_pad_rim(np.ascontiguousarray(hull), r_pts, r_off, r_halves, PAD_RIM_STEP_M,
                                               PAD_FORK_OPEN_M if margin == PAD_FORK_MARGIN_M else PAD_OPEN_M),
                         np.float64)
        walls = []
        if len(rim):
            drop = rim[:, 2] - np.asarray(ground_fn(rim[:, :2]), np.float64)
            wall = (rim[:, 5] < 0.5) & (drop >= PAD_WALL_DROP_M)
            # runs round the ring (one closing over its start joined)
            k = len(rim)
            if wall.all():
                walls.append((np.r_[rim[:, :3], rim[:1, :3]], np.r_[rim[:, 3:5], rim[:1, 3:5]]))
            elif wall.any():
                start = int(np.flatnonzero(~wall)[0])
                order = [(start + i) % k for i in range(1, k + 1)]
                run = []
                for i in order:
                    if wall[i]:
                        run.append(i)
                    elif run:
                        if len(run) >= 2:
                            walls.append((rim[run, :3], rim[run, 3:5]))
                        run = []
                if len(run) >= 2:
                    walls.append((rim[run, :3], rim[run, 3:5]))
        js = getattr(q, "joints", None)
        js = np.c_[js, np.full(len(js), zc)] if js is not None else np.array([[q[0], q[1], zc]])
        out.append((hull, np.array([q[0], q[1], zc]), walls, js))
    return out


def pad_inside(pads, xy, shrink=0.3, z=None):
    """Inside a junction pad by shrink m; with z, only at its local surface height.

    The optional height check uses the same centre fan as the pad mesh. A pad on a lower street must not
    remove an overpass's parapets, even if the pad's height range reaches the overpass elsewhere. Pure.
    """
    xy = np.asarray(xy, np.float64).reshape(-1, 2)
    heights = None if z is None else np.broadcast_to(np.asarray(z, np.float64), (len(xy),))
    out = np.zeros(len(xy), bool)
    for pad in pads:
        r = np.asarray(pad[0], np.float64)[:, :2]
        a, b = r, np.roll(r, -1, axis=0)
        e = b - a
        ln = np.maximum(dnp.hypot(*e.T), 1e-9)
        # signed distance inside every edge (counter-clockwise: left of each edge is inside)
        d = ((e[None, :, 0] * (xy[:, None, 1] - a[None, :, 1]) - e[None, :, 1] * (xy[:, None, 0] - a[None, :, 0]))
             / ln[None, :])
        inside = (d >= shrink).all(1)
        if heights is not None and inside.any():
            ring, centre = np.asarray(pad[0], np.float64), np.asarray(pad[1], np.float64)
            aa, bb = ring[:, :2] - centre[:2], np.roll(ring[:, :2], -1, axis=0) - centre[:2]
            det = aa[:, 0] * bb[:, 1] - aa[:, 1] * bb[:, 0]
            valid = np.abs(det) > 1e-10
            aa, bb, det = aa[valid], bb[valid], det[valid]
            delta = xy[:, None] - centre[:2]
            wa = (delta[:, :, 0] * bb[:, 1] - delta[:, :, 1] * bb[:, 0]) / det
            wb = (aa[:, 0] * delta[:, :, 1] - aa[:, 1] * delta[:, :, 0]) / det
            wc = 1.0 - wa - wb
            triangle = (wa >= -1e-8) & (wb >= -1e-8) & (wc >= -1e-8)
            local_z = wa * ring[valid, 2] + wb * np.roll(ring[:, 2], -1)[valid] + wc * centre[2]
            inside &= (triangle & (np.abs(local_z - heights[:, None]) <= PAD_JOIN_Z_M)).any(1)
        out |= inside
    return out


# Sidewalks on bridges (the user, 2026-10-31, East Pratt Street over the Jones Falls: "check if this bridge has
# sidewalks"; its real deck has one each side, ours stopped the street's at both ends): a deck whose road has sidewalks
# on the ground (its own ground part, else a road going on from its end: deck_walks) carries them, the deck slab,
# parapets and collision that much wider, a concrete strip flush on the deck (a raised one would need its own collider
# across the car's path) beside the carriageway.
DECK_WALK = {"m": "sidewalk_concrete", "tl": 6.0, "p": 16}
DECK_WALK_CHAIN = 6              # roads all bridge a deck's sidewalks are looked for along (deck_walks)
DECK_WALK_LIFT_M = 0.03         # m the strip is drawn over the deck (no z fighting with its asphalt)
# A motorway's or trunk road's deck: concrete all across (the I-95 viaduct by the Middle Branch in the aerial: the whole
# deck pale concrete; the user, 2026-10-31: "the entire real bridge is concrete ... concrete shoulders [alone] don't
# look good or realistic")
DECK_CONCRETE_CLASSES = {"motorway", "trunk"}
# the stock highway concrete (West Coast USA's road_concrete: tined, jointed; its square tile two lanes wide), the
# texture once per DECK_CONCRETE_TILE_M across ("tu") and as long along; the plain slab concrete looked like paving slabs
DECK_CONCRETE_TILE_M = 7.3
DECK_CONCRETE_ON = False        # (off: the user, 2026-10-31, "the concrete texture does not look very good ... imperfections
                                # show up a lot more; switch back to asphalt for now")
DECK_CONCRETE = {"m": "bne_highway_concrete", "tl": DECK_CONCRETE_TILE_M, "p": 20}
# A deck of a `surface=concrete` street: the gridmap's plain concrete (CONCRETE's) as a road deck's own material
# (tunnel.materials.json bne_deck_concrete): its colour brought down to a road's weathered concrete, its second layer
# (a breakup over the mesh's second uv, which decks have none of) and vertex colours left out. As CONCRETE (white,
# 0.78 mean, dark specks) the deck faces read as snow with footprints under a low sun: Russell Street's viaduct in
# Baltimore, OSM surface=concrete (the user's report, 2026-11-28: "this bridge texture is ugly and ive never seen a
# road look like this").
DECK_CONCRETE_STREET = {"m": "bne_deck_concrete", "tl": 11.0, "p": 20}


def _travel(spec):
    """+1 / -1: a one-way deck's traffic along / against its line, 0 two-way (roadmesh._median_gaps)."""
    if not spec.oneway:
        return 0
    return -1 if getattr(spec, "dir", 0) and spec.dir < 0 else 1


def _deck_frame(spec, walk):
    """(deck width m, its centreline's offset m to the left) of a deck with walk ((m, sides) or None): the carriageway
    and the sidewalks either side (one side: the deck off-centre that way)."""
    if not walk:
        return float(spec.width), 0.0
    wm, sides = walk
    return float(spec.width) + wm * len(sides), wm / 2 * float(sum(sides))


def _end_nodes(feats):
    """(rounded end point -> [(feature, 0 | 1)], (feature, 0 | 1) -> its end point) of a layer's features' first-to-last
    coordinates, made once (kept on it): deck_walks made them for the whole layer at each deck, ~0.5 s of a Manhattan
    tile set (2026-11-02). Pure given feats."""
    got = feats.__dict__.get("_end_nodes")
    if got is not None:
        return got
    nodes = {}                                  # rounded end point -> [(feature, 0 | 1)]
    for j in range(len(feats)):
        a = feats.coord_off[feats.ring_off[feats.part_off[j]]]
        b = feats.coord_off[feats.ring_off[feats.part_off[j + 1]]]
        if b - a < 2:
            continue
        for e, k in ((0, a), (1, b - 1)):
            nodes.setdefault((round(float(feats.lonlat[k, 0]), 6), round(float(feats.lonlat[k, 1]), 6)), []).append((j, e))
    ends = {}
    for key, lst in nodes.items():
        for j, e in lst:
            ends[(j, e)] = key
    got = feats.__dict__["_end_nodes"] = (nodes, ends)
    return got


def deck_walks(feats, i, ground_specs, left_hand=False):
    """(sidewalk width m, sides) a deck of feature i carries, or None: its own ground part's (ground_specs[i]: the
    tile's road_specs, land cover and all) where that has sidewalks, else those of the nearest road of its class with
    a ground part going on from it, along a chain of roads all bridge (DECK_WALK_CHAIN at most), on the side of the
    deck they are on: a deck between two others had none, its neighbours theirs, a 2.5 m step in the bridge's width
    (Baltimore by the Jones Falls Expressway, deckedges.py 2026-10-31). Pure."""
    gs = ground_specs[i]
    if gs is not None:
        return (float(gs.walk), tuple(walk_sides(gs, left_hand))) if has_sidewalks(gs) else None
    bridge = bridge_specs(feats)
    if bridge[i] is None:
        return None
    cls = bridge[i].cls
    nodes, ends = _end_nodes(feats)
    seen, frontier = {i}, [(i, False)]          # (feature, whether its direction runs against i's)
    for _ in range(DECK_WALK_CHAIN):
        nxt, best = [], None
        for k, flip in frontier:
            for e in (0, 1):
                key = ends.get((k, e))
                for j, ej in nodes.get(key, ()) if key is not None else ():
                    if j in seen:
                        continue
                    sp = ground_specs[j]
                    same_class = (sp or bridge[j]) is not None and (sp or bridge[j]).cls == cls
                    if not same_class:
                        continue
                    jflip = flip ^ (e == ej)    # (end to end or start to start: they run opposite ways)
                    if sp is not None:
                        if has_sidewalks(sp):
                            sides = tuple(walk_sides(sp, left_hand))
                            if jflip:
                                sides = tuple(-x for x in sides)
                            if best is None or sp.walk < best[0]:
                                best = (float(sp.walk), sides)
                    elif bridge[j] is not None:
                        seen.add(j)
                        nxt.append((j, jflip))
        if best is not None:
            return best
        frontier = nxt
        if not frontier:
            break
    return None


def _bank_on(line, bank, q):
    """(bank (m,), signed offset to the left (m,)) at points q (m, 2+) of a deck line (k, 2+) with its cross slope
    bank (k,) per point: each point's nearest place on the line (the first of equals), the slope interpolated there.
    Pure."""
    L = np.asarray(line, np.float64)[:, :2]
    Q = np.asarray(q, np.float64).reshape(-1, np.shape(q)[-1])[:, :2]
    if len(L) < 2:
        return np.full(len(Q), float(bank[0]) if len(bank) else 0.0), np.zeros(len(Q))
    a, d = L[:-1], np.diff(L, axis=0)
    l2 = np.maximum((d * d).sum(1), 1e-18)
    s0 = np.r_[0.0, np.cumsum(np.sqrt(l2))]
    rel = Q[:, None, :] - a[None, :, :]
    t = np.clip((rel * d[None]).sum(2) / l2[None], 0.0, 1.0)
    foot = a[None] + t[..., None] * d[None]
    df = Q[:, None, :] - foot
    dist = (df * df).sum(2)
    j = np.argmin(dist, axis=1)
    r = np.arange(len(Q))
    arc = s0[j] + t[r, j] * np.sqrt(l2[j])
    off = (d[j, 0] * rel[r, j, 1] - d[j, 1] * rel[r, j, 0]) / np.sqrt(l2[j])
    return dnp.interp(arc, s0, np.asarray(bank, np.float64)), off


def _deck_rows(piece, shp):
    """A deck piece's nodes: simplified to SIMPLIFY_M / SIMPLIFY_Z_M and densified to MAX_SPACING; a shaped deck's
    (roadshape, shp not None) to the chord rule, its rows at most roadshape.MAX_STEP_M apart (roadmesh.ribbons takes
    them as its rows, "kr")."""
    if shp is None:
        return densify(simplify(piece, ztol=SIMPLIFY_Z_M))
    return densify(simplify(piece, tol=roadshape.ROWS_SIMPLIFY_M, ztol=SIMPLIFY_Z_M), roadshape.MAX_STEP_M)


def _deck_shape_ends(ch, line, rec, drawn):
    """BNE_ROADSHAPE=decks: a deck chunk ch whose first / last node is its part's end (line: the part's line in the
    chunk's frame) takes that end's skew (roadmesh.ribbons' "sk0" / "sk1") and, drawn (not context), its buried end's
    overlap line (roadmesh.deck's skirt, "ov0" / "ov1"). In place."""
    c = np.asarray(ch["n"], np.float64)
    line = np.asarray(line, np.float64)
    for e, at in ((0, 0), (1, -1)):
        if float(dnp.hypot(*(c[at, :2] - line[at, :2]))) > 0.05:
            continue
        d = rec["skew"][e]
        if d is not None:
            ch[f"sk{e}"] = [round(float(d[0]), 6), round(float(d[1]), 6)]
        o = rec["ov"][e]
        if drawn and o is not None:
            ch[f"ov{e}"] = np.round(np.asarray(o, np.float64)[:, :2], 3).tolist()


def _arc(p):
    p = np.asarray(p, np.float64)
    return np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(p[:, :2], axis=0).T))]


def _insert_at(pts, s, xy, z=None):
    """pts (k, 3+) with a vertex at arc s put at xy (z: its height, else interpolated); an existing vertex within 1 mm
    of s is moved there instead. Pure."""
    pts = np.asarray(pts, np.float64)
    a = _arc(pts)
    near = np.flatnonzero(np.abs(a - s) <= 1e-3)
    if len(near):
        out = pts.copy()
        k = int(near[0])
        out[k, :2] = xy
        if z is not None:
            out[k, 2] = z
        return out
    k = min(max(int(np.searchsorted(a, s)), 1), len(pts) - 1)
    f = (s - a[k - 1]) / max(a[k] - a[k - 1], 1e-12)
    row = pts[k - 1] + (pts[k] - pts[k - 1]) * f
    row[:2] = xy
    if z is not None:
        row[2] = z
    return np.insert(pts, k, row, axis=0)


def _vertex_of(pts, xy):
    """The index of the vertex of pts lying exactly at xy (the one _insert_at put there)."""
    pts = np.asarray(pts, np.float64)
    hit = np.flatnonzero((pts[:, 0] == xy[0]) & (pts[:, 1] == xy[1]))
    return int(hit[0]) if len(hit) else None


def _station(line, q):
    """The arc length of the nearest point of polyline line (k, 2+) to q. Pure."""
    p = np.asarray(line, np.float64)[:, :2]
    a = _arc(p)
    ab = np.diff(p, axis=0)
    l2 = np.maximum((ab * ab).sum(1), 1e-18)
    u = np.clip(((q - p[:-1]) * ab).sum(1) / l2, 0.0, 1.0)
    m = p[:-1] + ab * u[:, None]
    dd = dnp.hypot(m[:, 0] - q[0], m[:, 1] - q[1])
    j = int(np.argmin(dd))
    return float(a[j] + (a[j + 1] - a[j]) * u[j])


def _sheet_key(fid, pts):
    """A deck part's identity across tiles' part lists: (id, first point, its points)."""
    p = np.asarray(pts, np.float64)
    return (str(fid), round(float(p[0, 0]), 2), round(float(p[0, 1]), 2), len(p))


def _sheet_window_parts(bridges, frame, cells, exact, reader=None):
    """BNE_ROADSHAPE=sheet: the deck parts within roadshape.SHEET_WINDOW_M of the tile box exact (the cells round it
    read through bridges.cell_fn as the short-branch forks' are), one per _sheet_key: the forks' input only, never
    drawn (a wider drawn set changed other decks: SD Fwy's I-605 connector drawn twice)."""
    reach = roadshape.SHEET_WINDOW_M
    x0, y0, x1, y1 = exact
    cells = list(cells or ())
    cell_fn = getattr(bridges, 'cell_fn', None)
    if cell_fn is not None:
        la, lo, _ = frame.enu_to_geodetic(np.array([x0 - reach, x1 + reach, x0 - reach, x1 + reach]),
                                          np.array([y0 - reach, y0 - reach, y1 + reach, y1 + reach]), 0.0)
        keys = mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max()))
        known = {str(meta[0]) for f in cells if f is not None for meta in [getattr(f, '_bnge_cell', None)] if meta}
        for key in keys:
            if str(key) not in known:
                features = cell_fn(key)
                if features is None:
                    import revisit
                    revisit.fault()         # (built without it and not kept as complete, as the forks above)
                    continue
                cells.append(features)
    m = max(0.0, reach - NEAR_M)            # (parts() adds NEAR_M)
    box = (x0 - m, y0 - m, x1 + m, y1 + m)
    if reader is not None:
        return reader(cells, box)
    return [(fid, spec, np.c_[xy, z], lon) for fid, spec, xy, z, lon in
            bridges.parts(cells, box) if np.isfinite(z).all()]


def _sheet_records(src):
    """roadshape.deck_sheets' (records, dz per part) of the deck parts src [(fid, spec, pts (k, 3+), ...)], made per
    fork node apart: for each end point of a one-way part, the kernel on the parts passing within
    roadshape.SHEET_NODE_R_M of it alone (whole), its branch ending there. A record is so a function of those parts,
    the same in every tile whose list holds them (roadshape.SHEET_WINDOW_M); duplicates (one part from two cells'
    copies) count once. Records' part indices are src's."""
    import roadshape
    uniq, first = [], {}
    for i, d in enumerate(src):
        if len(d[2]) >= 2:
            k = _sheet_key(d[0], d[2])
            if k not in first:
                first[k] = i
                uniq.append(i)
    xy = [np.asarray(src[i][2], np.float64)[:, :2] for i in uniq]
    lo = np.array([p.min(0) for p in xy]).reshape(-1, 2)
    hi = np.array([p.max(0) for p in xy]).reshape(-1, 2)
    # (each one-way part's end exactly as it is: the kernel takes the branches ending exactly there, so every branch
    # end is one call's alone, its pins added once; Codex: rounded buckets could take one end twice)
    nodes = sorted({(float(p[e, 0]), float(p[e, 1])) for n, p in enumerate(xy)
                    if _travel(src[uniq[n]][1]) != 0 for e in (0, -1)})
    r_ = roadshape.SHEET_NODE_R_M
    recs, dzs = [], [None] * len(src)
    for q in nodes:
        qa = np.array(q)
        near = np.flatnonzero((lo[:, 0] <= qa[0] + r_) & (lo[:, 1] <= qa[1] + r_) & (hi[:, 0] >= qa[0] - r_)
                              & (hi[:, 1] >= qa[1] - r_))
        local = []
        for n in near.tolist():
            p = xy[n]
            if float(_seg_dist(qa[None, :], p[:-1], p[1:]).min()) <= r_:
                local.append(uniq[n])
        if sum(1 for i in local if _travel(src[i][1]) != 0) < 2:
            continue                # (a fork needs a one-way branch and a one-way through deck)
        got, dz = roadshape.deck_sheets([(src[i][0], src[i][1], src[i][2], float(src[i][1].width) / 2) for i in local],
                                        node=q)
        for r in got:
            r = dict(r)
            r["t"], r["b"] = local[r["t"]], local[r["b"]]
            r["cover"] = [(local[p], rv, role, sd, u0, u1) for p, rv, role, sd, u0, u1 in r["cover"]]
            recs.append(r)
        for n, i in enumerate(local):
            if dz[n] is not None and np.any(dz[n] != 0.0):
                dzs[i] = dz[n] if dzs[i] is None else dzs[i] + dz[n]
    return recs, dzs


def _sheet_marks(src, recs):
    """deck_pads' skip list of the fork records recs (_sheet_records of the parts src): per record its node [x, y, z,
    the branch's id], the start of its branch chain (cover role 1) on the parts as read (3 decimals), sorted, once
    each. From the records alone, never from what a tile draws: every tile whose window holds a fork leaves out the
    same pad (seamprobe: a tile not drawing the union kept the pad its neighbour left out). Pure."""
    out = set()
    for r in recs:
        first = next((c for c in r["cover"] if c[2] == 1), None)
        if first is None:
            continue
        p, rv, _role, _sd, u0, u1 = first
        pts = np.asarray(src[p][2], np.float64)
        q = _sub_line(pts, pts, u0, u1, rv)[0]
        out.add((round(float(q[0]), 3), round(float(q[1]), 3), round(float(q[2]), 3), str(src[r["b"]][0])))
    return [list(m) for m in sorted(out)]


def _sheet_plan(decks, walks, shapes, wide=None, marks=None, profiled=None):
    """BNE_ROADSHAPE=sheet (road revamp v2 P2b) on the deck parts before anything is drawn from them: the forks
    (_sheet_records) found among wide (the parts round the tile, roads._sheet_window_parts; None: decks), each mapped
    onto the tile's own copies of its parts; the branch pinned to its through deck's heights in their union (and
    blended back after it), a vertex on the split line in both. ([(t, b, side, through's split xy, branch's split xy,
    the through part's left unit normal there (the split line's direction), cover)], decks), indices into decks. Records with a part with sidewalks or a shape (P1b's simple decks), and the
    tags of records whose through deck or a covered part is not drawn here, are left out (its pins and cut kept: its
    union's rows lie beside the through deck, so a tile drawing them draws it). marks: a list that gets every fork's
    node (_sheet_marks: deck_pads' skip list, from the records alone). Pure given its inputs."""
    if not any(_travel(d[1]) != 0 for d in decks):
        return [], decks        # (no one-way deck drawn here: no fork reaches this tile, nothing to do)
    drawn = {}
    for i, (fid, spec, pts, _lon) in enumerate(decks):
        if len(pts) >= 2:
            drawn.setdefault(_sheet_key(fid, pts), i)
    src = list(wide) if wide is not None else list(decks)
    if not drawn or not src:
        return [], decks
    recs, dzs = _sheet_records(src)
    bad = {_sheet_key(d[0], d[2]) for i, d in enumerate(decks) if len(d[2]) >= 2 and (
        (walks or {}).get(d[0]) or (shapes is not None and shapes[i] is not None))}
    if marks is not None:
        # (not a fork with a part known to draw no union, sidewalks or a shape: its pad stays, Codex; a tile near the
        # pad holds its through deck and branch among decks, so knows them as the tiles drawing them do)
        marks.extend(_sheet_marks(src, [r for r in recs if not any(
            _sheet_key(src[j][0], src[j][2]) in bad for j in [r["t"], r["b"]] + [c[0] for c in r["cover"]])]))

    def own(j):
        k = _sheet_key(src[j][0], src[j][2])
        return None if k in bad else drawn.get(k)
    recs = [r for r in recs if own(r["b"]) is not None]
    if not recs:
        return [], decks
    decks = list(decks)
    for j, dz in enumerate(dzs):
        i = own(j)
        # (P3b: a deck at its chain's joint profile keeps its heights: the solve held the union, profile_built)
        if i is not None and dz is not None and not (profiled and decks[i][0] in profiled):
            fid, spec, pts, lon = decks[i]
            pts = np.array(pts, np.float64, copy=True)
            pts[:, 2] += dz
            decks[i] = (fid, spec, pts, lon)
    cuts = []
    for r in recs:
        if own(r["t"]) is not None:
            cuts.append((own(r["t"]), r["s_t"], tuple(r["at"]), None))
        cuts.append((own(r["b"]), r["s_b"], tuple(r["at_b"]), r["z"]))
    cuts.sort(key=lambda c: (c[0], -c[1]))      # (the points lie on the lines: no arc moves with an insertion)
    for i, s, xy, z in cuts:
        fid, spec, pts, lon = decks[i]
        decks[i] = (fid, spec, _insert_at(pts, s, xy, z), lon)
    return [(own(r["t"]), own(r["b"]), r["side"], tuple(r["at"]), tuple(r["at_b"]), tuple(r["nrm"]),
             [(own(p), rv, role, sd, u0, u1) for p, rv, role, sd, u0, u1 in r["cover"]]) for r in recs
            if own(r["t"]) is not None and all(own(c[0]) is not None for c in r["cover"])], decks


def _arc_map(orig, drawn, u):
    """The drawn line's arc of the original line's arc u (the two lines' vertices one to one: linear between)."""
    return float(dnp.interp(u, _arc(orig), _arc(drawn)))


def _sub_line(orig, drawn, u0, u1, rev):
    """The drawn line (k, 3+) between the original line's arcs u0 and u1 (vertices one to one), reversed if rev."""
    a = _arc(orig)
    keep = np.flatnonzero((a > u0 + 1e-9) & (a < u1 - 1e-9))
    rows = []
    for u in (u0,):
        k = min(max(int(np.searchsorted(a, u)), 1), len(a) - 1)
        f = (u - a[k - 1]) / max(a[k] - a[k - 1], 1e-12)
        rows.append(drawn[k - 1] + (drawn[k] - drawn[k - 1]) * f)
    rows.extend(drawn[keep])
    k = min(max(int(np.searchsorted(a, u1)), 1), len(a) - 1)
    f = (u1 - a[k - 1]) / max(a[k] - a[k - 1], 1e-12)
    rows.append(drawn[k - 1] + (drawn[k] - drawn[k - 1]) * f)
    out = np.asarray(rows, np.float64)
    return out[::-1] if rev else out


def _sheet_finish(recs, decks, shifted, width_of):
    """The P2b records on the drawn lines (shifted: each part's line as drawn, the decks' lines moved at merges and
    splits, its vertices the parts'): per part {"cuts": {vertex: the split line's unit direction}, "t": [(s0, s1,
    side, the union's outer edge (m, 2))], "b": [(s0, s1)]} (arcs along
    the drawn line). The split line is the record's own (its point on the through line and that line's normal there:
    from the fork's 20 m input alone, never the tile's drawn lines): the through part's split vertex stays on it under
    its lane shift (a vertex inside a straight piece moves along the piece's normal; one on a bend is put back on it,
    moved along it only), the branch's too (by its own lane shift's share across the through line: none for a ramp,
    which never shifts).
    (P2c: P2b moved the branch's vertex along its drawn line onto the drawn through line's normal and dropped the
    record past 2 m, both from the tile's lane shifts: one fork drawn two ways across a tile seam, Codex.) In place
    on shifted."""
    import roadmesh
    info = {}

    def put(i):
        return info.setdefault(i, {"cuts": {}, "t": [], "b": [], "bt": []})
    for t, b, side, at, at_b, nrm_r, cover in recs:
        kt, kb = _vertex_of(decks[t][2], at), _vertex_of(decks[b][2], at_b)
        if kt is None or kb is None:
            continue
        T, B = shifted[t], shifted[b]
        nrm = np.asarray(nrm_r, np.float64)
        o = np.asarray(at, np.float64)
        ab = np.asarray(at_b, np.float64)
        # (each moved along the line only: a vertex inside a straight piece is on it already; one on a bend of the
        # map's line moves by its mitre, which a tile's lane shift changes: Codex P2c r1)
        T[kt, :2] = o + nrm * float(nrm[0] * (T[kt, 0] - o[0]) + nrm[1] * (T[kt, 1] - o[1]))
        B[kb, :2] = ab + nrm * float(nrm[0] * (B[kb, 0] - ab[0]) + nrm[1] * (B[kb, 1] - ab[1]))
        # the union's outer edge: the branch chain's far slab edge from the node to the split line
        pieces, hws = [], []
        for p, rv, role, _sd, u0, u1 in cover:
            if role != 1:
                continue
            sub = _sub_line(decks[p][2], shifted[p], u0, u1, rv)
            if p == b:              # (its split end exactly the moved vertex)
                sub[-1, :2] = B[kb, :2]
            ws = width_of(decks[p][0], sub) if width_of else None
            hw = (np.asarray(ws, np.float64) if ws is not None else np.full(len(sub), float(decks[p][1].width))) / 2
            if pieces and len(sub) and float(dnp.hypot(*(sub[0, :2] - pieces[-1][-1, :2]))) < 1e-6:
                sub, hw = sub[1:], hw[1:]
            pieces.append(sub)
            hws.append(hw)
        if not pieces:
            continue
        line = np.concatenate(pieces)
        hw = np.concatenate(hws)
        if len(line) < 2:
            continue
        edges = [offset_polyline(line, hw + roadmesh.PARAPET_W), offset_polyline(line, -(hw + roadmesh.PARAPET_W))]
        far = np.array(max(edges, key=lambda e: float(dnp.hypot(*(e[-1, :2] - o))))[:, :2], np.float64)
        d = far[-1] - far[-2]               # (its last point on the split line: the through deck's last row ends there)
        den = nrm[0] * d[1] - nrm[1] * d[0]
        if abs(den) > 1e-12:
            w = far[-2] - o
            far[-1] = far[-2] - d * ((nrm[0] * w[1] - nrm[1] * w[0]) / den)
        far = np.round(far, 3)
        for p, rv, role, sd, u0, u1 in cover:
            a0, a1 = _arc_map(decks[p][2], shifted[p], u0), _arc_map(decks[p][2], shifted[p], u1)
            if role == 0:
                if p == t:          # (its split end exactly at the split vertex)
                    at_ = float(_arc(shifted[p])[kt])
                    a0, a1 = (a0, at_) if abs(a1 - at_) <= abs(a0 - at_) else (at_, a1)
                put(p)["t"].append((min(a0, a1), max(a0, a1), int(sd), far))
            else:
                if p == b:
                    ab_ = float(_arc(shifted[p])[kb])
                    a0, a1 = (a0, ab_) if abs(a1 - ab_) <= abs(a0 - ab_) else (ab_, a1)
                put(p)["b"].append((min(a0, a1), max(a0, a1)))
                # (P3e: the union's through parts, whose surface the branch's lies on: _noslab_on_through)
                put(p)["bt"].append(sorted({q for q, _rv, rl, _sd, _u0, _u1 in cover if rl == 0}))
        put(t)["cuts"][kt] = nrm
        put(b)["cuts"][kb] = nrm
    return info


def _sheet_pieces(piece, line, info):
    """A deck line piece (k, 3+) of a part (its drawn line `line`, P2b info or None) split at each interior vertex on
    one of its split vertices: [pieces] sharing those vertices."""
    if not info or not info["cuts"]:
        return [piece]
    qs = [line[k, :2] for k in info["cuts"]]
    piece = np.asarray(piece, np.float64)
    at = [k for k in range(1, len(piece) - 1)
          if any(abs(piece[k, 0] - q[0]) <= 1e-6 and abs(piece[k, 1] - q[1]) <= 1e-6 for q in qs)]
    out, a = [], 0
    for k in at:
        out.append(piece[a:k + 1])
        a = k
    out.append(piece[a:])
    return [p for p in out if len(p) >= 2]


def _sheet_tag(ch, line, info):
    """A deck chunk ch of a part (its drawn line `line`, P2b info): on a through part, a chunk inside a union gets
    "sx": [[side (+1 its left), the union's outer edge (m, 2)]] (roadmesh.deck: its slab reaches out to it, its
    parapet on it); on a branch, a chunk inside the union "noslab" (its road surface drawn on the union, no slab or
    parapet of its own); every chunk end on a split vertex that line as its skewed end ("sk0" / "sk1", unit, toward
    its left). In place."""
    if not info:
        return
    c = np.asarray(ch["n"], np.float64)
    lo, hi = sorted((_station(line, c[0, :2]), _station(line, c[-1, :2])))
    # (a chunk sharing more than a point with the union: its ends are split vertices or lie past the union's ends, the
    # through deck's rows past the node never meeting the outer edge, those from the split line on cut off it)
    sx = [[side, far.tolist()] for s0, s1, side, far in info["t"] if min(hi, s1) - max(lo, s0) > 1e-3]
    if sx:
        ch["sx"] = sx
    for s0, s1 in info["b"]:
        if min(hi, s1) - max(lo, s0) > 1e-3:
            ch["noslab"] = True
    for e, at in ((0, 0), (1, -1)):
        for k, nrm in info["cuts"].items():
            if float(dnp.hypot(*(c[at, :2] - line[k, :2]))) > 1e-3:
                continue
            j = 1 if e == 0 else len(c) - 1
            t = c[j, :2] - c[j - 1, :2]
            if float(nrm[1] * t[0] - nrm[0] * t[1]) < 0:
                nrm = -nrm
            ch[f"sk{e}"] = [round(float(nrm[0]), 6), round(float(nrm[1]), 6)]


def _part_ends(ch, line):
    """BNE_ROADSHAPE=profile (road revamp v2 P3e): a deck chunk's "pe": [its first node is its part's own end, its last
    node is], from the part's line alone (a chunk end on a tile's box or a split inside the part goes on in the next
    chunk: roadmesh.trim_overlaps' coplanar cut reads past it as the whole line gives it, the same in every tile; Codex
    P3d). In place."""
    c = np.asarray(ch["n"], np.float64)[:, :2]
    ln = np.asarray(line, np.float64)[:, :2]
    if len(c) < 2 or len(ln) < 2:
        return

    def end(p):
        return bool(min(float(dnp.hypot(*(p - ln[0]))), float(dnp.hypot(*(p - ln[-1])))) <= 2e-3)
    ch["pe"] = [end(c[0]), end(c[-1])]


def _noslab_on_through(ch, info, line, throughs):
    """BNE_ROADSHAPE=profile (road revamp v2 P3e): a branch's chunk inside its exit union ("noslab") laid on the union's
    through surface: rows every roadmesh.DRAPE_STEP (its own: "kr"), each row's centre at the through deck's height
    under it and its cross slope ("bk") the through surface's slope across the branch there (the through line's grade
    along its way x the share of it across the branch's row), so its two edges meet the through surface too (flat
    across and square to its own line it crossed that surface by -38..+49 mm on the grade: concrete and asphalt within
    1 mm, I-95 Middle Branch). The through surface is its parts' drawn lines (throughs: (k, 3) each, whole, canonical:
    the same in every tile), linear between their vertices, as the tiles draw them (unsimplified: _deck_chunks). In
    place."""
    import roadmesh
    c = np.asarray(ch["n"], np.float64)
    if len(c) < 2 or not throughs:
        return
    lo, hi = sorted((_station(line, c[0, :2]), _station(line, c[-1, :2])))
    tl = []
    for (s0, s1), ts in zip(info["b"], info.get("bt", ())):
        if min(hi, s1) - max(lo, s0) > 1e-3:
            tl.extend(t for t in ts if t in throughs)
    lines = [np.asarray(throughs[t], np.float64) for t in sorted(set(tl))]
    lines = [ln for ln in lines if len(ln) >= 2 and ln.shape[1] >= 3]
    if not lines:
        return
    corner = float(np.max(ch.get("ws", ch["w"]))) / 2 + roadmesh.PARAPET_W
    xy, _s, _z = roadmesh._resample(c, roadmesh.DRAPE_STEP, keep_vertices=True, corner_half=corner)
    if len(xy) < 2:
        return
    best = np.full(len(xy), np.inf)
    zc, slope, tan = np.zeros(len(xy)), np.zeros(len(xy)), np.zeros((len(xy), 2))
    for ln in lines:
        a, d = ln[:-1, :2], np.diff(ln[:, :2], axis=0)
        L = np.maximum(dnp.hypot(d[:, 0], d[:, 1]), 1e-9)
        rel = xy[:, None, :] - a[None]
        t = np.clip((rel * d[None]).sum(2) / (L * L)[None], 0.0, 1.0)
        f = a[None] + t[..., None] * d[None]
        dist = dnp.hypot((xy[:, None, 0] - f[..., 0]).ravel(), (xy[:, None, 1] - f[..., 1]).ravel()).reshape(t.shape)
        j = np.argmin(dist, axis=1)
        r = np.arange(len(xy))
        dj = dist[r, j]
        win = dj < best         # (the first line of equals: lines in their part order)
        best = np.where(win, dj, best)
        za, zb = ln[j, 2], ln[j + 1, 2]
        zc = np.where(win, za + t[r, j] * (zb - za), zc)
        slope = np.where(win, (zb - za) / L[j], slope)
        tan = np.where(win[:, None], d[j] / L[j][:, None], tan)
    # the branch's left normal per row (roadmesh._normals' way: the mean of the segments either side)
    seg = np.diff(xy, axis=0)
    seg = seg / np.maximum(dnp.hypot(seg[:, 0], seg[:, 1]), 1e-9)[:, None]
    dirs = np.empty_like(xy)
    dirs[0], dirs[-1] = seg[0], seg[-1]
    if len(xy) > 2:
        m = seg[:-1] + seg[1:]
        dirs[1:-1] = m / np.maximum(dnp.hypot(m[:, 0], m[:, 1]), 1e-9)[:, None]
    nrm = np.stack([-dirs[:, 1], dirs[:, 0]], axis=1)
    # (each row's own line: square, or its end's skew / tile cut line (roadmesh.skew_ends); roadmesh.tilted reads a
    # point's offset square to the branch: the slope that puts the row's edges on the through surface along its line)
    rowl = nrm.copy()
    for e, k in ((0, 0), (1, len(xy) - 1)):
        v = ch.get(f"sk{e}") if ch.get(f"sk{e}") is not None else ch.get(f"ct{e}")
        if v is not None:
            rowl[k] = np.asarray(v, np.float64)[:2]
    cr = dirs[:, 0] * rowl[:, 1] - dirs[:, 1] * rowl[:, 0]
    bk = np.where(np.abs(cr) > 0.2, slope * (tan * rowl).sum(1) / np.where(np.abs(cr) > 0.2, cr, 1.0),
                  slope * (tan * nrm).sum(1))
    if ch.get("ws") is not None and len(ch["ws"]) == len(c):     # (a taper: its widths on the new rows)
        ch["ws"] = [round(float(v), 3) for v in dnp.interp(_s, _arc(c[:, :2]), np.asarray(ch["ws"], np.float64))]
    ch["n"] = np.round(np.c_[xy, zc], 3).tolist()
    ch["kr"] = True
    ch["bk"] = [round(float(v), 5) for v in bk]


def _cut_ends(ch, line, box):
    """A drawn deck chunk ch of the line `line` (k, 2+: the line it was clipped from) whose first / last node is a cut
    on the tile box's edge (not the line's own end, nor a skewed end already) gets that end's line ("ct0" / "ct1",
    unit, toward its left): square to `line` there (its segment's normal; at one of its vertices the two segments'
    mean), so the two tiles' pieces end on one line. Square to each piece's own end segment, the pieces simplified
    apart, they ended up to 2.7 degrees apart, 2 mm to 14 cm gaps or overlaps at the slab's corners (seamprobe).
    roadmesh.ribbons (skew_ends). In place."""
    c = np.asarray(ch["n"], np.float64)
    ln = np.asarray(line, np.float64)[:, :2]
    if len(c) < 2 or len(ln) < 2:
        return
    a, b = ln[:-1], ln[1:]
    for e, at in ((0, 0), (1, -1)):
        p = c[at, :2]
        if ch.get(f"sk{e}") is not None or not _on_box(p, box, 1e-3):  # (rounded: a geotile's box is fractional)
            continue
        if min(float(dnp.hypot(*(p - ln[0]))), float(dnp.hypot(*(p - ln[-1])))) <= 1e-3:
            continue                        # (the part's own end on the edge: no cut)
        on = np.flatnonzero(_seg_dist(p[None, :], a, b) <= 1e-3)     # (the chunk's nodes rounded to the mm: _chunk)
        nrm = np.zeros(2)
        for k in on.tolist():
            t = b[k] - a[k]
            L = float(dnp.hypot(*t))
            if L > 1e-9:
                nrm += np.array([-t[1], t[0]]) / L
        L = float(dnp.hypot(*nrm))
        if L <= 1e-9:
            continue
        nrm = nrm / L
        j = 1 if e == 0 else len(c) - 1
        t = c[j, :2] - c[j - 1, :2]
        if float(nrm[1] * t[0] - nrm[0] * t[1]) < 0:
            nrm = -nrm
        ch[f"ct{e}"] = [round(float(nrm[0]), 6), round(float(nrm[1]), 6)]


def _deck_chunks(decks, exact, ground_fn=None, depths=None, walks=None, shift_of=None, width_of=None, context_m=None,
                 marks_of=None, shapes=None, sheet_wide=None, sheet_marks=None, profiled=None, surface_cuts=None):
    """Deck + line chunks of bridge parts [(fid, spec, pts (k, 3), lon)] clipped to the box `exact`, and their decks
    within context_m (default DECK_CONTEXT_M) as "ctx" chunks (not drawn: build_tile's caller hands them to roadmesh.deck).
    ground_fn(xy) -> heights: a part's ends on the ground are its abutments (each deck chunk's "abut" points: the
    parapets ramp down there). walks: {fid: (sidewalk m, sides)} of the decks that carry sidewalks (deck_walks).
    shift_of(fid, pts): its lane lines' shift at each point (lane_shifts) or None. width_of(fid, pts): its carriageway's
    width at each point where it tapers into another deck (deck_width_fn) or None. shapes (BNE_ROADSHAPE=decks): per
    deck its roadshape shape or None: a shaped deck's rows kept to the chord rule, its ends skewed and buried
    (_deck_shape_ends), no junction surface. sheet_marks (BNE_ROADSHAPE=sheet): a list that gets the forks' nodes round
    the tile, deck_pads' skip (_sheet_marks). profiled (BNE_ROADSHAPE=profile, P3b): the part ids at their chain's
    joint profile (its sheet couplings held there: no tile-time pins)."""
    import rampmerges, roadmarkings
    def geometry(fid, spec, pts):
        sh = shift_of(fid, pts) if shift_of else None
        pts = offset_polyline(pts, sh) if sh is not None else pts
        ws = width_of(fid, pts) if width_of else None
        return pts, spec.width if ws is None else ws
    sheet_recs = []
    if roadshape.SHEET and surface_cuts is None:     # (road revamp v2 P2b: an exit off a bridge one deck with its road; its heights pinned first)
        sheet_recs, decks = _sheet_plan(decks, walks, shapes, sheet_wide, sheet_marks, profiled)
    layouts = [] if surface_cuts is not None else rampmerges.plans(decks, geometry=geometry, pavement=geometry)
    walks = walks or {}
    out = []
    abut = {}
    ends = [(i, e, np.asarray(pts, np.float64)[e, :2]) for i, (_, _, pts, _) in enumerate(decks) if len(pts) >= 2
            for e in (0, -1)]
    for i, (fid, spec, pts, lon) in enumerate(decks):
        abut.setdefault(fid, []).extend(_abutments(pts, ground_fn))
        # an end no other deck part goes on from is an end of its parapets too (it stood there full height, square, on
        # the slab's edge: a short channel bridge's ends on the Sunshine Skyway causeway, 2026-10-27)
        for i2, e, q in ends:
            if i2 != i:
                continue
            if not any(j != i and dnp.hypot(*(q - q2)) < DECK_JOIN_M for j, _, q2 in ends):
                abut[fid].append((float(q[0]), float(q[1])))
    x0, y0, x1, y1 = exact
    margin = DECK_CONTEXT_M if context_m is None else float(context_m)
    wide = (x0 - margin, y0 - margin, x1 + margin, y1 + margin)
    shifted = {}                                # (the deck itself shifted at a merge / split: lane_shifts)
    for i, (fid, spec, pts, lon) in enumerate(decks):
        sh = shift_of(fid, pts) if shift_of else None
        shifted[i] = offset_polyline(pts, sh) if sh is not None else pts
    sheet = _sheet_finish(sheet_recs, decks, shifted, width_of) if sheet_recs else {}
    # (BNE_ROADSHAPE=profile, P3e: the parts of an exit union, through or branch, drawn on their lines' own vertices,
    # never simplified: SIMPLIFY_Z_M let a through deck's rows leave its line by up to 5 cm, which the branch's surface
    # laid on that line (_noslab_on_through) could not follow; from the fork records alone, the same in every tile)
    unioned = (set(sheet) | {t for inf in sheet.values() for ts in inf.get("bt", ()) for t in ts}
               if roadshape.PROFILE_BUILT else set())
    # Complete profiles survive tile clipping. The bounded common field currently covers constant-width,
    # unshifted carriageways; keep existing sidewalk/taper/lane-shift geometry on its current surface.
    counts = {}
    for fid, _sp, _pts, _lon in decks:
        counts[fid] = counts.get(fid, 0) + 1
    joint_profiles, joint_excluded = {}, set()
    for i, (fid, spec, pts, _lon) in enumerate(decks):
        pts = np.asarray(pts, np.float64)
        if shapes is not None and shapes[i] is not None:
            continue                            # (a shaped deck: its own rows, no junction surface)
        if (counts[fid] != 1 or
                dnp.norm(np.diff(pts[:, :2], axis=0), axis=1).sum() > roadmesh.JUNCTION_MAX_PART_M):
            continue
        joint_profiles[fid] = np.round(pts[:, :3], 3).tolist()
        ws = width_of(fid, pts) if width_of else None
        if (walks.get(fid) or not np.allclose(shifted[i], pts, rtol=0, atol=1e-6) or
                (ws is not None and not np.allclose(ws, spec.width, rtol=0, atol=1e-6))):
            # Retain the original endpoints for exclusion too: one unsupported arm must exclude the whole fork,
            # not leave three eligible arms sharing a surface beside the fourth arm's independent surface.
            joint_excluded.add(fid)
    for i in sheet:                             # (P2b: a union's decks keep no junction surface)
        joint_excluded.add(decks[i][0])
    # Keep only unsupported endpoints, not entire long profiles. A shared field must not
    # omit an incident long or ambiguous multipart arm, even when three short arms qualify.
    blocked_ends = []
    for fid, _spec, pts, _lon in decks:
        if fid not in joint_profiles:
            pts = np.asarray(pts, np.float64)
            if len(pts) >= 2:
                blocked_ends.extend(np.round(pts[[0, -1], :3], 3))
    for fid, profile in joint_profiles.items():
        ends = np.asarray(profile, np.float64)[[0, -1]]
        if any(dnp.norm(p[:2] - q[:2]) <= roadmesh.JUNCTION_JOIN_M and
               abs(p[2] - q[2]) <= roadmesh.JUNCTION_JOIN_Z_M for p in ends for q in blocked_ends):
            joint_excluded.add(fid)
    junction_margin = 3 * roadmesh.JUNCTION_MAX_PART_M + DECK_CONTEXT_M
    junction_box = (x0 - junction_margin, y0 - junction_margin, x1 + junction_margin, y1 + junction_margin)
    for i, (fid, spec, pts, lon) in enumerate(decks):
        pts = shifted[i]
        dw, dc = _deck_frame(spec, walks.get(fid))
        shp = shapes[i] if shapes is not None else None
        frame_line = offset_polyline(pts, dc) if dc else pts
        for piece0 in clip_polyline(frame_line, *(junction_box if fid in joint_profiles else wide)):
          for piece in _sheet_pieces(piece0, frame_line, sheet.get(i)):
            for c in split(densify(piece) if i in unioned else _deck_rows(piece, shp)):
                if len(c) >= 2:
                    ch = _chunk({**_deck_look(spec), "deck": True}, dw, c)
                    ch.update(fixed=True, deck=True, fid=fid, ctx=True, tdir=_travel(spec))
                    _sheet_tag(ch, frame_line, sheet.get(i))
                    if shp is not None:
                        ch["kr"] = True
                        _deck_shape_ends(ch, frame_line, shp, False)
                    if roadshape.PROFILE_BUILT:
                        _part_ends(ch, frame_line)
                    if fid in joint_profiles:
                        ch['jn'] = joint_profiles[fid]
                        ch['jskip'] = fid in joint_excluded
                    ws = width_of(fid, c) if width_of else None
                    if ws is not None:          # (tapering into another deck: roadmesh.ribbons' "ws")
                        ch["ws"] = [round(float(x + dw - spec.width), 3) for x in ws]
                    if ch["m"] == DECK_CONCRETE["m"]:
                        ch["tu"] = round(max(1.0, dw / DECK_CONCRETE_TILE_M), 3)
                    if depths and fid in depths:
                        ch["dd"] = round(float(depths[fid]), 3)
                    out.append(ch)
    reach = {} if surface_cuts is not None else _deck_reach(decks, shifted, walks, width_of, sheet, exact,
                        {fid for fid in joint_profiles if fid not in joint_excluded})
    for i, (fid, spec, pts, lon) in enumerate(decks):
        # at a merge / split the whole deck shifted toward the ramp (its lines with it): the far edge goes straight on
        # from the narrower part's and the added lane widens it on the ramp's side alone; centred on its line it
        # stepped out both sides (the I-95 viaduct by the Middle Branch against the aerial, the user 2026-10-31)
        pts = shifted[i]
        dw, dc = _deck_frame(spec, walks.get(fid))
        lines = [({**_deck_look(spec), "deck": True}, dw, offset_polyline(pts, dc) if dc else pts)]
        ws = width_of(fid, pts) if width_of else None
        ex = marks_of(fid, spec, pts, lon, ws) if marks_of else extras(spec, pts, lon, ws=ws, defer_dashes=True)
        for look, w, line in rampmerges.trim(fid, ex, layouts):
            if look["m"] not in (SIDEWALK["m"], GUTTER["m"], EDGE_DECAL["m"]):     # (no ground beside a deck)
                lines.append((look, w, line))
        if walks.get(fid):                      # its sidewalks, flush on the deck beside the carriageway
            wm, sides = walks[fid]
            for side in sides:
                line = offset_polyline(pts, side * (spec.width / 2 + wm / 2))
                line[:, 2] += DECK_WALK_LIFT_M
                lines.append((DECK_WALK, wm, line))
        shp = shapes[i] if shapes is not None else None
        bank = None
        if shp is not None and shp.get("bank") is not None and len(shp["bank"]) == len(pts):
            bank = np.asarray(shp["bank"], np.float64)
            # (a banked shaped deck: its markings and sidewalks tilted with it, z + bank x their offset left)
            tilted = []
            for look, w, line in lines:
                if not look.get("deck"):
                    b_, off = _bank_on(pts, bank, line)
                    line = np.array(line, np.float64, copy=True)
                    line[:, 2] += b_ * off
                tilted.append((look, w, line))
            lines = tilted
        for look, w, line in lines:
            for piece in [q for p0 in clip_polyline(line, *exact)
                          for q in (_sheet_pieces(p0, line, sheet.get(i)) if look.get("deck") else (p0,))]:
                for c in split((densify(piece) if i in unioned else _deck_rows(piece, shp))
                               if look.get("deck") else densify(simplify(piece, ztol=SIMPLIFY_Z_M))):
                    if len(c) >= 2:
                        ch = _chunk(look, w, c)
                        ch["fixed"] = True
                        ch['fid'] = fid
                        if shp is not None and look.get("deck"):
                            ch["kr"] = True
                            _deck_shape_ends(ch, line, shp, True)
                            if bank is not None:    # (roadmesh: its slab, surface, girders and parapets tilted)
                                ch["bk"] = [round(float(v), 5) for v in _bank_on(pts, bank, ch["n"])[0]]
                        if ch["m"] == DECK_CONCRETE["m"]:    # (its tile two lanes wide: DECK_CONCRETE_TILE_M)
                            ch["tu"] = round(max(1.0, w / DECK_CONCRETE_TILE_M), 3)
                        if look.get("deck"):
                            ch["deck"] = True
                            if fid in joint_profiles:
                                ch['jn'] = joint_profiles[fid]
                                ch['jskip'] = fid in joint_excluded
                            ch["fid"] = fid             # (roadmesh.deck: no parapet between parts side by side)
                            ws = width_of(fid, c) if width_of else None
                            if ws is not None:          # (tapering into another deck: roadmesh.ribbons' "ws")
                                ch["ws"] = [round(float(x + w - spec.width), 3) for x in ws]
                            ch["tdir"] = _travel(spec)  # (roadmesh: opposite traffic beside it, a median)
                            _sheet_tag(ch, line, sheet.get(i))
                            _cut_ends(ch, line, exact)
                            if roadshape.PROFILE_BUILT:
                                _part_ends(ch, line)
                                if ch.get("noslab") and fid in (profiled or ()):
                                    _noslab_on_through(ch, sheet.get(i), line, {
                                        t: shifted[t] for t in range(len(decks)) if decks[t][0] in profiled})
                            _reach_tag(ch, line, reach.get(i))
                            if depths and fid in depths:
                                ch["dd"] = round(float(depths[fid]), 3)     # (roadmesh.deck: its slab and girders)
                            if abut.get(fid):
                                ch["abut"] = abut[fid]
                        out.append(ch)
    if surface_cuts is not None:
        import roadsurf3
        for c in out:
            if c.get("deck"):
                c["surface_ref"] = True
                c.pop("jn", None)
        # A member retains its old markings outside the lane-event footprint.
        # The clipper accepts draped chunks; restore the surveyed height flag.
        marks = [dict(c, fixed=False) for c in out if not c.get("deck")]
        cuts, wide_cuts = surface_cuts
        out = [c for c in out if c.get("deck")] + [
            dict(c, fixed=True) for c in roadsurf3.cut_chunks(marks, cuts, wide_cuts, roadsurf3._is_edge)]
    out.extend(rampmerges.chunks(layouts, exact, fixed=True))
    return roadmarkings.paint(out)


# m round a tile the slab's reach is worked out along its decks' lines (_deck_reach): every part coming within
# roadmesh.MEDIAN_JOIN_M of a station in it is in the tile's list (bridges.parts within DECK_CONTEXT_M + NEAR_M), and a
# station's reach depends on those within earthfast deckreach's radius only (the gaps' fill, a nose's walk, the
# smoothing: about 54 m), so a tile's rows read the same reach in every tile
REACH_WINDOW_M = DECK_CONTEXT_M + NEAR_M - 6.0 - 0.5


def _deck_reach(decks, shifted, walks, width_of, sheet, exact, joints=()):
    """{part index: stations (S, 4)}: each deck part's slab reach past its road along its whole drawn line, at fixed
    stations (earthfast deck_reach: s, reach left / right, flags), from the parts alone (in a canonical order), never
    from the tile's chunks: the two tiles either side of a seam agree on the cut row (seamprobe; per chunk, the median
    gaps' runs and the smoothing saw only their own side, 2 mm to 1.1 m steps). roadmesh.deck reads them (_reach_tag).
    The gaps are measured from the edges as drawn: roadmesh.trim_overlaps' cuts on the stations (joints: the parts on a
    junction surface, roadmesh._junction_surfaces, not cut against each other: one group here); a branch's stations
    inside an exit's union (P2b, its "b" intervals: no slab of its own) face no median.
    """
    import fast
    walks = walks or {}
    order = sorted((i for i, d in enumerate(decks) if len(d[2]) >= 2),
                   key=lambda i: (_sheet_key(decks[i][0], decks[i][2]),
                                  np.ascontiguousarray(np.asarray(shifted[i], np.float64)).tobytes()))
    if not order:
        return {}
    pts, hw, owner, tdir, owners, far, far_off, far_part, far_side = [], [], [], [], {}, [], [0], [], []
    for q, i in enumerate(order):
        fid, spec, _p, _lon = decks[i]
        dw, dc = _deck_frame(spec, walks.get(fid))
        line = np.asarray(offset_polyline(shifted[i], dc) if dc else shifted[i], np.float64)[:, :3]
        ws = width_of(fid, line) if width_of else None
        h = (np.full(len(line), round(float(dw), 2)) if ws is None else
             np.asarray([round(float(x + dw - spec.width), 3) for x in ws], np.float64)) / 2
        pts.append(line)
        hw.append(h)
        owner.append(owners.setdefault(fid, len(owners)))
        tdir.append(float(_travel(spec)))
        for _s0, _s1, side, f in (sheet.get(i) or {}).get("t", ()):
            f = np.asarray(f, np.float64)[:, :2]
            far.append(f)
            far_off.append(far_off[-1] + len(f))
            far_part.append(q)
            far_side.append(float(side))
    x0, y0, x1, y1 = exact
    w = REACH_WINDOW_M
    prm = np.array([roadmesh.REACH_STEP_M, roadmesh.PARAPET_W, roadmesh.MEDIAN_JOIN_M, roadmesh.MEDIAN_ALONG,
                    roadmesh.MEDIAN_ALONG_M, roadmesh.MEDIAN_INSIDE_M, roadmesh.PARAPET_COVER_DZ,
                    roadmesh.MEDIAN_BARRIER_M, roadmesh.MEDIAN_NOSE_M, roadmesh.NOSE_LOOK_PTS, roadmesh.NOSE_WIDEN_M,
                    roadmesh.MEDIAN_FILL_PTS, roadmesh.REACH_SLOPE, roadmesh.NOSE_WALK_PTS, roadmesh.SHEET_REACH_MAX_M,
                    roadmesh.SHEET_TOL_M], np.float64)
    fast.require(518, "deck_reach")
    st, soff = fast._ef.deck_stations(
        np.ascontiguousarray(np.concatenate(pts)), np.r_[0, np.cumsum([len(p) for p in pts])].astype(np.int64),
        np.ascontiguousarray(np.concatenate(hw)), float(roadmesh.REACH_STEP_M))
    st = np.array(st, np.float64)
    hide = np.zeros(len(st), bool)
    tw = w + roadmesh.MEDIAN_JOIN_M + 4.0       # (the cuts near the window: every edge a window station can meet)
    pieces = []
    for q, i in enumerate(order):
        a, b = int(soff[q]), int(soff[q + 1])
        if b - a < 2:
            continue
        sub = st[a:b]
        for s0, s1 in (sheet.get(i) or {}).get("b", ()):
            hide[a:b] |= (sub[:, 0] >= s0) & (sub[:, 0] <= s1)
        inw = (sub[:, 1] >= x0 - tw) & (sub[:, 1] <= x1 + tw) & (sub[:, 2] >= y0 - tw) & (sub[:, 2] <= y1 + tw)
        j = 0
        while j < len(inw):
            if not inw[j]:
                j += 1
                continue
            e = j
            while e < len(inw) and inw[e]:
                e += 1
            if e - j >= 2:
                pieces.append((a + j, a + e, decks[i][0]))
            j = e
    if pieces:
        tok = object()
        cut = roadmesh.trim_overlaps([((st[a:b, 4:6].copy(), st[a:b, 6:8].copy(), None, None, None, st[a:b, 3].copy()),
                                       {"fid": f}) for a, b, f in pieces], (), {f: tok for f in joints} or None)
        for (a, b, _f), ((left, right, *_r), _c) in zip(pieces, cut):
            st[a:b, 4:6], st[a:b, 6:8] = left, right
    st, soff = fast._ef.deck_reach(
        np.ascontiguousarray(st), np.asarray(soff, np.int64), hide, np.array(owner, np.int64),
        np.array(tdir, np.float64), np.array([x0 - w, y0 - w, x1 + w, y1 + w], np.float64),
        np.ascontiguousarray(np.concatenate(far) if far else np.zeros((0, 2))), np.array(far_off, np.int64),
        np.array(far_part, np.int64), np.array(far_side, np.float64), prm)
    return {i: st[int(soff[q]):int(soff[q + 1])] for q, i in enumerate(order) if soff[q + 1] - soff[q] >= 2}


REACH_STATION_DZ = 2.0     # m: a deck chunk's node is on its line's pass this near its own height (_station_at_height)


def _station_at_height(line, q):
    """_station of q (x, y, z) on line (k, 3) among the line's points within REACH_STATION_DZ of q's height (all where
    none): a loop ramp passing over itself (a grade-separated self-crossing) never takes the other pass's station.
    Pure."""
    p = np.asarray(line, np.float64)
    a = _arc(p[:, :2])
    ab = p[1:, :2] - p[:-1, :2]
    l2 = np.maximum((ab * ab).sum(1), 1e-18)
    u = np.clip(((q[:2] - p[:-1, :2]) * ab).sum(1) / l2, 0.0, 1.0)
    m = p[:-1, :2] + ab * u[:, None]
    dd = dnp.hypot(m[:, 0] - q[0], m[:, 1] - q[1])
    zm = p[:-1, 2] + (p[1:, 2] - p[:-1, 2]) * u
    near = np.abs(zm - q[2]) <= REACH_STATION_DZ
    if near.any():
        dd = np.where(near, dd, np.inf)
    j = int(np.argmin(dd))
    return float(a[j] + (a[j + 1] - a[j]) * u[j])


def _reach_tag(ch, line, st):
    """A drawn deck chunk ch of the line `line` gets its slab's reach (_deck_reach's stations st of its part) as "rch":
    its nodes' stations along the line ("st") and the stations round them (s, reach left / right, flags);
    roadmesh.deck samples them at its rows (_line_reach). In place; none where a node's station is unclear."""
    if st is None:
        return
    c = np.asarray(ch["n"], np.float64)
    sn = np.array([_station_at_height(line, q) for q in c[:, :3]])
    if len(sn) < 2 or (np.diff(sn) < 0).any():
        return                      # (a line passing near itself: the old per-chunk reach)
    s = st[:, 0]
    a = max(int(np.searchsorted(s, sn[0], "right")) - 2, 0)
    b = min(int(np.searchsorted(s, sn[-1], "left")) + 2, len(s))
    sub = st[a:b]
    if b - a < 2 or not np.isfinite(sub[:, 1:3]).all():
        return
    ch["rch"] = {"st": sn.tolist(), "s": sub[:, 0].tolist(), "l": sub[:, 1].tolist(), "r": sub[:, 2].tolist(),
                 "f": sub[:, 3].astype(np.int64).tolist()}


RS_SKEW_MATCH_M = 1.5     # m a ground road chunk's end may lie off a skewed deck end (roadsys deck.rs SKEW_MATCH_M)


def _rs_skew_ground_ends(chunks, skews):
    """(BNE_ROADSYS=surface, 627) Each ground road chunk whose end lies at a skewed deck end (roadsys.tile_skews) takes
    its end line ("rs_sk0" / "rs_sk1": unit, to the chunk's left there; roadmesh.ribbon_pairs cuts the ribbon along
    it), so the asphalt meets the deck's skewed end row. In place."""
    pts = np.asarray([s[:2] for s in skews], np.float64)
    dirs = np.asarray([s[2:] for s in skews], np.float64)
    for c in chunks:
        if c.get("deck") or c.get("tunnel") or c.get("rs_face") or c.get("rs_mark") or c.get("fixed"):
            continue
        n = np.asarray(c.get("n"), np.float64)
        if n.ndim != 2 or len(n) < 2:
            continue
        for e, at, nxt in ((0, 0, 1), (1, -1, -2)):
            d2 = dnp.hypot(pts[:, 0] - n[at, 0], pts[:, 1] - n[at, 1])
            j = int(np.argmin(d2))
            if float(d2[j]) > RS_SKEW_MATCH_M:
                continue
            t = n[at, :2] - n[nxt, :2] if e == 1 else n[nxt, :2] - n[at, :2]
            left = np.array([-t[1], t[0]])
            d = dirs[j] if float(dirs[j][0]) * float(left[0]) + float(dirs[j][1]) * float(left[1]) >= 0.0 else -dirs[j]
            c[f"rs_sk{e}"] = [round(float(d[0]), 6), round(float(d[1]), 6)]


def _deck_clearance(ch):
    """A generated deck chunk's (points, half-width per segment, slab-plus-girder depth) for RoadClearance."""
    half = np.asarray(ch.get("ws", ch["w"]), np.float64) / 2
    if half.ndim:
        half = np.maximum(half[:-1], half[1:])
    return np.asarray(ch["n"], np.float64), half, float(ch.get("dd") or DECK_FULL_DEPTH)


def _box_meets(pts, box):
    """Do the points' box and box (x0, y0, x1, y1) meet?"""
    p = np.asarray(pts, np.float64)
    return bool(p[:, 0].max() >= box[0] and p[:, 0].min() <= box[2] and p[:, 1].max() >= box[1] and p[:, 1].min() <= box[3])


def _on_box(p, box, eps=1e-6):
    x0, y0, x1, y1 = box
    return abs(p[0] - x0) < eps or abs(p[0] - x1) < eps or abs(p[1] - y0) < eps or abs(p[1] - y1) < eps


def drains(run, side, caps, walk_w=None):
    """The storm drain chunks along a sidewalk run (k, 3) on `side` of its road: DRAIN_IN m before its
    end if that is a real end (caps: (start, end) real) and every DRAIN_EVERY m along it. Pure."""
    import sidewalks
    curb, out = sidewalks.run_geometry(run, side, walk_w or SIDEWALK["w"])
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(curb[:, :2], axis=0).T))]
    L = s[-1]
    if L < 2 * DRAIN_IN:
        return []
    at = []
    if caps[1]:
        at.append(L - DRAIN_IN)
    if L > DRAIN_EVERY * 1.5:
        at += list(np.arange(DRAIN_EVERY, L - DRAIN_EVERY / 2, DRAIN_EVERY))
    res = []
    for a in sorted(at):
        pts = []
        for d in (a - DRAIN["len"] / 2, a + DRAIN["len"] / 2):
            x = dnp.interp(d, s, curb[:, 0])
            y = dnp.interp(d, s, curb[:, 1])
            z = dnp.interp(d, s, curb[:, 2])
            k = min(int(np.searchsorted(s, d)), len(s) - 1)
            o = out[k] / max(dnp.hypot(*out[k]), 1e-9)
            pts.append([x - o[0] * (GUTTER["w"] / 2), y - o[1] * (GUTTER["w"] / 2), z])
        res.append(_chunk(DRAIN, DRAIN["w"], np.array(pts)))
    return res


GOING_ON_DEG = 20.0     # a road whose end meets another's end turning by under this (the straightest there) goes on in it


def _going_on(roads):
    """{(fid, fid2)} (both ways) of the roads [(fid, spec, pts (k, 3), lon)] whose gravel edge decals need not keep
    EDGE_DECAL_GAP_M off each other's carriageway (meant for a ramp's gore, it left a ~10 m gap on the far side of every
    T junction, the user 2026-10-28, Carroll County MD): roads at one junction node, not both one-way (a merge's or a
    diverge's gore keeps it) and the second without sidewalks (its slab's end), and a road going on in another at a
    shared end (the map splits a road at every junction:
    the straightest of each other's there). Pure."""
    import junctions
    at_node = {}                                # node key -> {fid: one-way}
    for fid, sp, pts, _ in roads:
        if len(pts) < 2 or sp.kind not in BUILT:
            continue
        keys = np.round(np.asarray(pts[:, :2], np.float64) / junctions.NODE_TOL).astype(np.int64)
        for key in {(int(a), int(b)) for a, b in keys}:
            at_node.setdefault(key, {})[fid] = (bool(sp.oneway), has_sidewalks(sp))
    out = set()
    for key in sorted(at_node):
        fids = at_node[key]
        if len(fids) >= 2:
            for f1 in fids:
                for f2 in fids:
                    if f1 != f2 and not (fids[f1][0] and fids[f2][0]) and not fids[f2][1]:
                        out.add((f1, f2))       # (f1's decal by f2: up to f2's curb when it has one)
    return out | _straight_on(_road_ends(roads))


def _road_ends(roads):
    """{node key: [(fid, outward unit direction)]} of the road ends [(fid, spec, pts (k, 3), lon)]. Pure."""
    import junctions
    ends = {}
    for fid, sp, pts, _ in roads:
        if len(pts) < 2 or sp.kind not in BUILT:
            continue
        for a, b in ((0, 1), (-1, -2)):
            d = pts[a, :2] - pts[b, :2]
            n = math.hypot(d[0], d[1])
            if n > 1e-6:
                key = np.round(np.asarray(pts[a, :2], np.float64) / junctions.NODE_TOL).astype(np.int64)
                ends.setdefault((int(key[0]), int(key[1])), []).append((fid, d / n))
    return ends


def _straight_on(ends):
    """{(fid, fid2)} (both ways) of the roads going on in each other at a node of ends (_road_ends): each the straightest
    of the other's there (a ramp leaving a motorway is not its going on). Pure."""
    out = set()
    lim = -dmath.cos(math.radians(GOING_ON_DEG))
    for key in sorted(ends):
        at = ends[key]
        best = {}
        for fid, u in at:
            # the straightest other road ending here: going on is turning least (outward directions opposite)
            got = min(((float(dnp.matmul(u, v)), f2) for f2, v in at if f2 != fid), default=None)
            if got is not None and got[0] <= lim:
                best[fid] = got[1]
        for fid, f2 in best.items():
            if best.get(f2) == fid:
                out.add((fid, f2))
                out.add((f2, fid))
    return out


def _off_line(q, pts):
    """m from point q (2,) to the polyline pts (k, 2+). Pure."""
    a, d = pts[:-1, :2], np.diff(pts[:, :2], axis=0)
    t = np.clip(((q - a) * d).sum(1) / np.maximum((d * d).sum(1), 1e-9), 0.0, 1.0)
    return float(dnp.hypot(*(a + d * t[:, None] - q).T).min())


def section_continuations(rows, seen):
    """Through pairs at mapped nodes whose physical centres differ by placement.

    Coordinate coincidence is insufficient at an auxiliary lane: its centre is
    half a lane outside the through-road reference, while the inner lane grid
    remains continuous. Use shared endpoint connectors and compatible tangents.
    """
    import lanesections
    at_node = {}
    for fid, sp, pts, _lon in rows:
        if fid not in seen or len(pts) < 2:
            continue
        f, i = seen[fid][:2]
        table = f.rules.get("connectors")
        if table is None:
            continue
        section = lanesections.profile(f, i) is not None
        for r in table.rows(i):
            u = float(table.start[r])
            if u > 1e-6 and u < 1 - 1e-6:
                continue
            k, nb = (0, 1) if u <= 1e-6 else (-1, -2)
            d = pts[nb, :2] - pts[k, :2]
            d /= max(float(dnp.norm(d)), 1e-9)
            at_node.setdefault(str(table.value[r]), []).append((fid, sp, pts[k, :2], d, section))
    pairs, stems, ends = set(), set(), {}
    for node, arms in at_node.items():
        through = set()
        for a, sa, pa, ua, ca in arms:
            if not sa.oneway or sa.link:
                continue
            for b, sb, pb, ub, cb in arms:
                if (a == b or not sb.oneway or sb.link or sa.cls != sb.cls or not (ca or cb)
                        or float(dnp.matmul(ua, ub)) > -dmath.cos(math.radians(GOING_ON_DEG))
                        or dnp.norm(pa - pb) > abs(sa.width - sb.width) / 2 + .8):
                    continue
                pairs.add((a, b))
                through.update((a, b))
        for a in through:
            ends.setdefault(a, set()).add(node)
            stems.update((a, b) for b, *_ in arms if b not in through)
    return pairs, stems, {a for a, nodes in ends.items() if len(nodes) >= 2}


LINE_RANK = {"motorway": 7, "trunk": 6, "primary": 5, "secondary": 4, "tertiary": 3, "unclassified": 2, "residential": 2}


def line_through(roads):
    """Which roads a road's lines run past (the user's report 2026-11-02: short stretches with no markings between
    marked ones; every road cut every other's lines, 5.4% of the centre lines around Boras in bites of 5-10 m at every
    side road, drive and way split): (straight, stems, whole). straight: {(fid, f2)} of a road going on in f2 at a node
    (no line stops there, edge lines included); stems: {(fid, f2)} of f2 joining fid's road from the side, a lesser road
    or the stem of a T (its centre and lane lines run across the mouth, its edge lines stop); whole: the fids going on
    at both ends (a piece of a through road between two junctions, not a road inside one). Pure."""
    import junctions
    ends = _road_ends(roads)
    spec = {fid: sp for fid, sp, _, _ in roads}
    pairs = {p for p in _straight_on(ends) if spec[p[0]].oneway == spec[p[1]].oneway}
    stems = set()
    count = {}
    goes_on = set()                             # (fid, node key) of a road going on past that end
    for key, at in ends.items():
        here = {f for f, _ in at}
        through = {f for f in here for g in here if (f, g) in pairs}
        for f in through:
            count[f] = count.get(f, 0) + 1
            goes_on.add((f, key))
            stems.update((f, g) for g in here - through)
    # a lesser road ending on it (a drive, a side road the map does not split it at); one going on across it still cuts
    tol = junctions.NODE_TOL
    for fid, sp, pts, _ in roads:
        rank = LINE_RANK.get(sp.cls)
        if rank is None or len(pts) < 2:
            continue
        lo, hi = pts[:, :2].min(0) - sp.width, pts[:, :2].max(0) + sp.width
        for f2, s2, p2, _ in roads:
            if f2 == fid or LINE_RANK.get(s2.cls, 1) >= rank or len(p2) < 2:
                continue
            on = [p2[e, :2] for e in (0, -1) if (lo <= p2[e, :2]).all() and (p2[e, :2] <= hi).all()
                  and _off_line(p2[e, :2], pts) <= sp.width / 2 + tol]
            if on and not any((f2, tuple(int(v) for v in np.round(q / tol))) in goes_on for q in on):
                stems.add((fid, f2))
    return pairs, stems, {f for f, n in count.items() if n >= 2}


_BOX_ABS = 1e15                 # (_cornered: coordinates whose differences are exact enough and never overflow)


def _cornered(jcuts, roads):
    """The road pairs (fid, f2) whose sidewalks meet at a curb return: a junction cut of fid's (jcuts {(fid, side):
    [(node xy, u, t)]}) within 1 m of a point of another road f2's centre line (roads [(fid, spec, pts, lon)]), added
    cut by cut and road by road in that order. Every road's points in one array: only the points in a 2 m box round
    the node can be under 1 m (a hypot is never below its larger leg by more than an ulp), their distances in one call
    (a call per cut and road was 73k hypot calls in a cold Manhattan visit, 2026-11-19). A line or cut node that is
    empty, not float64 or not finite within _BOX_ABS (where a difference could overflow): a call per road, as before."""
    out = set()
    if not jcuts or not roads:
        return out
    pts = [p2[:, :2] for _f2, _s2, p2, _ in roads]
    fids = [r[0] for r in roads]
    lens = [len(p) for p in pts]
    P = np.concatenate(pts)
    owner = np.repeat(np.arange(len(pts)), lens)
    boxed = all(lens) and all(p.dtype == np.float64 for p in pts) and bool((np.abs(P) <= _BOX_ABS).all())
    for (fid, _side), cl in jcuts.items():
        for X, _u, _t in cl:
            Xa = np.asarray(X) if boxed else None
            if Xa is not None and Xa.dtype == np.float64 and Xa.shape == (2,) and bool((np.abs(Xa) <= _BOX_ABS).all()):
                D = P - Xa
                near = np.flatnonzero((np.abs(D[:, 0]) < 2.0) & (np.abs(D[:, 1]) < 2.0))
                hits = np.unique(owner[near[dnp.hypot(D[near, 0], D[near, 1]) < 1.0]]).tolist() if len(near) else ()
                for i in hits:
                    if fids[i] != fid:
                        out.add((fid, fids[i]))
                continue
            for f2, p2 in zip(fids, pts):
                if f2 != fid and dnp.hypot(*(p2 - X).T).min() < 1.0:
                    out.add((fid, f2))
    return out


def build_tile(frame, tx, ty, cells, elev, urban_fn=None, walks=None, bridges=None, widths=None, props=None,
               lines=None, wires=None, town=None, park=None, left_hand=False, structures=(), mph=True, tunnels=None,
               buried=0.0, lamp_region=None, country=None,
               walls=None, deck_context=None, ground=None, terrain_paint=True, cover_out=None, walk_cuts=(),
               signals=None, marks=None, roads_out=None, skin_margin=0.0, walks_raw=None, nodes=None,
               clearance_out=None, development=None, pole_profile=None, signs=None,
               sign_obstacles=None, roadside_jobs=None, towns=None, mapped_poles=None, de_on=False, de_routes=(),
               driveways_out=None, mapped_lamps=None, wear=None, cover_fn=None, sheet_marks=None, v3=None,
               drive=None):
    """The chunks of one tile. cells: the mapgeom.Features of the "roads" layer of every cell touching
    the tile; elev(lat, lon) -> metres (the DEM); urban_fn: as road_specs. Features in several cells are
    taken once (by id). The carriageways, then each road's sidewalks / gutters / markings (extras), cut
    where another road's carriageway crosses them. walks: a list that gets the sidewalk runs (dicts
    pts / side / caps, clipped exactly to the tile, caps: whether each end is a real end) for the
    sidewalk mesh (sidewalks.py) and storm drains among the chunks; None: sidewalks as decals.
    bridges: a BridgeProfiles (deck heights of whole chains, shared by every tile); None: from the
    chains among these cells. ground(x, y) -> z: the terrain block's drawn ground in the frame, the sidewalks' heights
    (drape_walks); None: elev's. walk_cuts: [(centreline (k, 2), half width)] where no sidewalk runs (a gas station's
    made-up driveway: gasstations.tile_sites cuts). roads_out: a list that gets the ground carriageways near the tile
    ((fid, spec, centreline (k, 3), lon): the median barriers', medians.tile_rows). skin_margin (m, a geotile's content:
    blockworker.roads_geo): the draped surfaces' pieces (sidewalk runs and corners, markings, crosswalks, corner fills)
    taken this far past the tile's box, its own, the skin clipping them exactly at the tile's quad in the anchor's
    world (a seam-straddling crosswalk drawn by both tiles, each its half); walks_raw: a list that gets the sidewalk
    pieces before they are put on the ground (the skin drapes them on its anchor's). clearance_out: a list that gets
    the shared furniture.RoadClearance for this tile's tapered ground roads and generated bridge decks (not tunnel
    vaults), also used by powerlines.tile_lines. sheet_marks: a list that gets deck_pads' skip (BNE_ROADSHAPE=sheet:
    the forks' nodes round the tile, _sheet_marks). development: a local context (development.py) sampled only by
    furniture.place for the street trees, hydrants, benches and bins on these sidewalks. towns(roads, box,
    left_hand, rings) -> prop rows: the town entry and exit signs among props (townentry.Towns.maker; BNE_TOWNSIGNS;
    rings: the roundabout rings' ids, which have none). mapped_poles: furniture.place's (the mapped utility poles'
    points: no guessed ones along them); mapped_lamps its too (the mapped street lamps' rows). de_on: Germany's junction signs (designs.context of these
    cells, de_routes their road_routes layers for the ref ranks, road_towns' town, the map's stop and give-way signs:
    nodes' priority and the cells' lane shard sign nodes, railtags.sign_nodes) and their paint (designs.junction_paint
    in place of the US crosswalks and stop lines, one designs.decide per junction for both), and the line style by
    Germany's border (markings.style of germany.effective_country at the tile's middle). wear: the road wear's
    argument (roadwear.py: tyre polish, concrete joints, cracks, patches, manholes, oil spots, fallen leaves as chunks
    of the road mesh; a tier or {"tier", "season"}; None or 0: none); cover_fn(lat, lon) -> (WorldCover classes, complete): with wear, a rural road's asphalt edge
    is the grassy one where grass grows to it, and its fallen leaves (roadwear.verges). v3: {"cell_fn": cell -> its
    roads features} with BNE_ROADSURF_V3=surface (roadsurf3.py): the motorway / trunk ground surface as one mesh, read
    from the cells round the tile (not their carriageway chunks: its mesh instead).
    Pure given its inputs (sorted by feature id)."""
    own_box = tile_bbox(tx, ty)                 # (a geotile's knows its own points: box_owns)
    x0, y0, x1, y1 = own_box
    import furniture
    traffic_context = clearance_out is not None or (props is not None and walks is not None)
    context_m = max(NEAR_M, furniture.POLE_SPACING + 32.0) if traffic_context else NEAR_M
    box = (x0 - OVERLAP, y0 - OVERLAP, x1 + OVERLAP, y1 + OVERLAP)
    near = (x0 - context_m, y0 - context_m, x1 + context_m, y1 + context_m)
    import europewalks
    import lanesections

    cells = list(cells)
    seen, bseen = {}, {}
    # a road one cell has whole and its neighbours have as lane sections (lanesections.split: a cell whose lane data
    # holds none of its parts is not split) taken once, as its sections, as the traffic graph does (navgraph.build): as
    # both, each copy's lines were cut wherever the other copy ran, all of them, and the road's markings, edges and wear
    # were never drawn (I-576 Southern Beltway, 2026-11-17)
    replaced = lanesections.replaced_roads(cells) if lanesections.ON else set()
    for feats in cells:
        if feats is None or len(feats) == 0:
            continue
        specs = road_specs(feats, urban_fn, widths, left_hand)
        bspecs = bridge_specs(feats)
        for i in range(len(feats)):
            # (a replaced road's deck too: its sections, "<id>~lanesN-M", carry the road's bridge tags and decks of
            # their own, so the whole copy's deck would be a second one over them, PR #1451 triage)
            if bspecs[i] is not None and str(feats.ids[i]) not in bseen and str(feats.ids[i]) not in replaced:
                bseen[str(feats.ids[i])] = (feats, i, bspecs[i])
            if specs[i] is None or str(feats.ids[i]) in seen or str(feats.ids[i]) in replaced:
                continue
            seen[str(feats.ids[i])] = (feats, i, specs[i])
    placement = placement_context(cells, urban_fn, widths, left_hand)
    rings = []                                  # (fid, spec, lon/lat ring) near the tile (xy at h = 0)
    for fid in sorted(seen):
        feats, i, spec = seen[fid]
        fb = feats.boxes(frame)[i]          # (the whole feature far from the tile: none of its parts is near)
        if fb[2] < near[0] or fb[0] > near[2] or fb[3] < near[1] or fb[1] > near[3]:
            continue
        for ring in ground_parts(feats, i):
            e, n = mapgeom.enu_xy(feats, frame, ring)
            if (e.max() < near[0] or e.min() > near[2] or n.max() < near[1] or n.min() > near[3]):
                continue
            ring = placement.ring(frame, feats, i, ring, spec, fid)     # (where placement=* puts its lanes)
            rings.append((fid, spec, ring))
    roads = []                                  # (fid, spec, centreline (k, 3), lon) near the tile
    if rings:                                   # one elevation call for every ring (the grader's cost
        lon = np.concatenate([r[:, 0] for _, _, r in rings])     # is per call: 2026-10-11 profile,
        lat = np.concatenate([r[:, 1] for _, _, r in rings])     # 1,240 calls took 7 of a tile's 8 s)
        h = np.asarray(elev(lat, lon), np.float64)
        # east / north of the point at h = 0, as the ground's (heightmap.surface: its samples' lat / lon at plane
        # z 0) and every outline's (mapgeom.enu_xy); up of the point at its height. At its height the point lands
        # h x distance / earth radius farther out: US-163 in Utah at 1650 m, 13 km out, the lines lay 2.8 m east and
        # 2.0 m north of the asphalt and grip painted into the ground (the user's screenshot, 2026-10-29)
        e, n, _ = frame.geodetic_to_enu(lat, lon, 0.0)
        u = frame.geodetic_to_enu(lat, lon, h)[2]
        k = 0
        for fid, spec, ring in rings:
            m = len(ring)
            roads.append((fid, spec, np.stack([e[k:k + m], n[k:k + m], u[k:k + m]], axis=1),
                          float(np.mean(ring[:, 0]))))
            k += m
    # Geometric roundabout rings (islands.ring_directions): Overture often leaves junction=roundabout and oneway
    # off the ring ways (Chavagnes-en-Paillers 2026-10-28). No parking / inferred sidewalks on the ring, one-way so
    # centre lines are not painted through the circle. Short approaches that meet the ring lose sidewalks too:
    # their stubs against the circle were rectangular concrete blocks.
    ring_dir = {}
    if roads:
        import islands
        ring_dir = islands.ring_directions(roads, left_hand)
        if ring_dir:
            apps = islands.ring_approaches(roads, ring_dir)
            short_apps = {fid for fid, sp, pts, _ in roads if fid in apps
                          and float(np.sum(dnp.hypot(*np.diff(pts[:, :2], axis=0).T))) < islands.APPROACH_NO_WALK_M}
            roads = [(fid,
                      (sp._replace(urban=False, median=None, oneway=True, dir=ring_dir[fid], street=None) if fid in ring_dir
                       else sp._replace(urban=False, median=None, street=None) if fid in short_apps
                       else sp),
                      pts, lon) for fid, sp, pts, lon in roads]
    mapped_walks = []
    european_walks = walks is not None and europewalks.enabled()
    if european_walks:
        # Use only the drawable parts to replace inferred paths.
        for fid, line, style in europewalks.mapped_walks(frame, cells, near):
            clear = [(p[:, :2], sp.width / 2 + style.width / 2) for _, sp, p, _ in roads]
            for run in cut_outside(line, clear + list(walk_cuts), .5, min_piece=1.):
                mapped_walks.append((fid, run, style))
    chunks = []
    if roads_out is not None:
        roads_out.extend(roads)
    if driveways_out is not None and europewalks.enabled():
        for fid, spec, pts, _ in roads:
            if spec.cls != "service" or spec.kind not in BUILT:
                continue
            f, i, _ = seen[fid]
            subclass = f.attrs.get("subclass")
            service = f.attrs.get("osm_service")
            if (subclass is not None and subclass[i] == "driveway" or
                    service is not None and service[i] == "driveway" or
                    _rule_value(f.rules.get("subclass"), i) == "driveway"):
                driveways_out.append((fid, spec, pts))
    if cover_out is not None:
        # the ground carriageways for the decks' parapet test (roadmesh.deck ground=): drawn or painted into the ground,
        # a deck at grade across one has no parapet over its lanes (GitHub #96). With the roads in the ground there
        # were none, and a small bridge's wall stood across the road at its end (GitHub #258)
        for fid, spec, pts, _ in roads:
            for piece in clip_polyline(pts, x0 - COVER_MARGIN_M, y0 - COVER_MARGIN_M, x1 + COVER_MARGIN_M,
                                       y1 + COVER_MARGIN_M):
                for c in split(densify(simplify(piece))):
                    if len(c) >= 2:
                        cover_out.append(_chunk(look_of(spec), spec.width, c))
    # no smooth ribbon over rough ground — but only where the ground layer will paint it (--surface on); with the
    # surface pass off there is no ROCK/GRASS mask, and the road would otherwise vanish entirely
    rough = (lambda sp: terrain_paint and terrain_surface(sp) is not None)     # noqa: E731
    strip_ends = _strip_open_ends(roads, rings, seen, near, rough) if DIRT_STRIPS else {}
    paved_segs = _built_segments(roads) if DIRT_STRIPS else None
    import roadsurf3
    v3_on = v3 is not None and roadsurf3.ON
    if v3_on:
        v3["lane_memo"] = {}
    for k_road, (fid, spec, pts, _) in enumerate(roads):
        # the carriageway painted into the ground (surface.photo_roads); a dirt or gravel road's strip over it
        # (DIRT_LOOK)
        if ROADS_IN_GROUND and not (DIRT_STRIPS and spec.kind in DIRT_LOOK):
            continue
        if rough(spec):
            continue
        look = look_of(spec, fid)
        if look.get("aspect"):                  # (a strip: whole, its distance along the road, its open ends)
            ends = strip_ends.get(k_road, (True, True))
            for run, (cut0, cut1), s_off, s_len in strip_runs(pts, paved_segs):
                # (cut at a paved carriageway: the strip ends there, not fading over the asphalt)
                chunks.extend(_surface_pieces(look, spec.width, run, box,
                                              (ends[0] and not cut0, ends[1] and not cut1), s_off, s_len))
            continue
        lanes = [(0.0, spec.width)]
        if look.get("strip"):                   # parallel strips across the width (see LOOK)
            n = max(1, int(round(spec.width / look["strip"])))
            sw = spec.width / n
            lanes = [((k + 0.5) * sw - spec.width / 2, sw) for k in range(n)]
        for off, lw in lanes:
            line = pts if off == 0.0 else offset_polyline(pts, off)
            for piece in clip_polyline(line, *box):
                for c in split(densify(simplify(piece))):
                    if len(c) >= 2:
                        ch = _chunk(look, lw, c)
                        if v3_on and spec.cls in roadsurf3.V3_CLASSES and spec.kind == "paved":
                            # Retain the strip in its original order until its replacement succeeds.
                            ch["_v3_fallback"] = True
                        chunks.append(ch)
    decks_near = []                             # (retaining_walls: none under a bridge)
    traffic_decks = []                          # genuine bridge geometry only, never the tunnel vaults below
    deck_walk = {}                              # the bridges that carry sidewalks (deck_walks)
    for fid in bseen:
        bf, bi, _ = bseen[fid]
        dwk = deck_walks(bf, bi, road_specs(bf, urban_fn, widths, left_hand), left_hand)
        if dwk:
            deck_walk[fid] = dwk
    deck_shift = deck_shift_fn(frame, cells, urban_fn, widths, left_hand)   # (a deck at a merge / split)
    road_copies = copies_of(cells)              # (a joint's taper / shift from its own cell: joint_desc)
    deck_width = deck_width_fn(frame, cells)    # (a deck tapering into another deck)
    def bridge_context(source_cells):
        # Eligibility must use the same complete source cells as the incident profiles.
        expanded_walk = {}
        for bf in source_cells:
            if bf is None or len(bf) == 0:
                continue
            specs = road_specs(bf, urban_fn, widths, left_hand)
            for bi, bs in enumerate(bridge_specs(bf)):
                fid = str(bf.ids[bi])
                if bs is not None and fid not in expanded_walk:
                    dwk = deck_walks(bf, bi, specs, left_hand)
                    if dwk:
                        expanded_walk[fid] = dwk
        return (expanded_walk, deck_shift_fn(frame, source_cells, urban_fn, widths, left_hand),
                deck_width_fn(frame, source_cells))

    bridge_out = []                             # (BNE_ROADSYS=surface: today's deck chunks its faces stand in for)
    for ch in _bridge_chunks(frame, bseen, elev, (x0, y0, x1, y1), bridges, cells, deck_walk, deck_shift, deck_width,
                             bridge_context, context_m=context_m if traffic_context else None,
                             left_hand=left_hand, country=country, sheet_marks=sheet_marks, surface=v3 if v3_on else None):
        bridge_out.append(ch)
        if ch.get("deck"):
            decks_near.append(ch)
            traffic_decks.append(_deck_clearance(ch))
        if not ch.get("ctx"):
            chunks.append(ch)
        elif deck_context is not None:          # the decks around the tile (roadmesh.deck's parapet test)
            deck_context.append(ch)
    if roadsys.SURFACE and bridges is not None and bridge_out:
        # (M4: the decks drawn from the road system's own faces; today's deck chunks of those features stay for the
        # tile's other users, drawn by neither the road mesh nor the deck mesh)
        got = roadsys.deck_faces(frame, (x0, y0, x1, y1), bridges, cells, country)
        if got is not None:
            face_chunks, covered = got
            for ch in bridge_out:
                f = ch.get("fid")
                if (f is not None and roadsys.feature(f) in covered) or (f is None and not ch.get("tunnel")):
                    ch["rs_hide"] = True
            skews = face_chunks[0].get("rs_skews") if face_chunks else None
            if skews:
                _rs_skew_ground_ends(chunks, skews)
            chunks.extend(face_chunks)
    if tunnels is not None:                     # TunnelProfiles: road surfaces and lines through tunnels
        tch = _tunnel_chunks(tunnels, cells, (x0, y0, x1, y1), terrain_paint)
        chunks.extend(tch)
        import roadmesh
        # (retaining walls: none in a tube either, its vault over them; between twin tunnels' carriageways one stood in
        # their shared mouth, GitHub #84)
        for c in tch:
            if c.get("tunnel") and not c.get("no_tube"):
                n = np.array(c["n"], np.float64)
                n[:, 2] += float(c.get("tunnel_h") or roadmesh.TUNNEL_H)
                decks_near.append({"n": n, "w": float(c["w"]) + 2 * roadmesh.TUNNEL_SHOULDER})
    exact = (x0, y0, x1, y1)
    sm = float(skin_margin or 0.0)
    wexact = (x0 - sm, y0 - sm, x1 + sm, y1 + sm) if sm else exact    # (the skin's pieces: skin_margin)

    # The skin clips to the exact geotile later. A frontage can reach 8 m
    # past a kerb whose centreline belongs to the neighbouring tile.
    walk_box = (x0 - 12., y0 - 12., x1 + 12., y1 + 12.) if sm and _sw_v2() else wexact

    def skin_own(px, py):                       # a draped piece's owner test (skin_margin: the margin box)
        if sm:
            return wexact[0] <= px < wexact[2] and wexact[1] <= py < wexact[3]
        return box_owns(own_box, px, py)
    if walls is not None:                       # retaining walls where a road is cut into the ground (roadmesh.tunnel)
        tile_walls = retaining_walls(frame, roads, elev, exact, decks=decks_near)
        if props is None:                       # (no props here: stone)
            for w in tile_walls:
                w["rock"] = False
        walls.extend(w for w in tile_walls if not w["rock"])
        if props is not None:                   # a rural cut: rock-face pieces instead (cliff_rows)
            props.extend(cliff_rows([w for w in tile_walls if w["rock"]], roads))
        chunks = _off_wall_tops(chunks, [w for w in tile_walls if not w["rock"]])
        if SLOPE_ROCKS_ON:                      # (the vanilla slopes: soil along the walls' feet, wall_skirts)
            def _elev_xy(x, y):
                la, lo, _ = frame.enu_to_geodetic(x, y, np.zeros(len(x)))
                return frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))[2]
            wall_skirts(tile_walls, ground if ground is not None else _elev_xy, roads)
    if SLOPE_ROCKS_ON and props is not None:    # (the vanilla slopes: rocks on the steep graded ground, slope_rocks)
        props.extend(slope_rocks(frame, roads, elev, exact, decks_near, own_box))
    de_ctx = de_ctl = None                      # Germany's junctions (de_on): the tile's roads read once
    line_country = country                      # (designs.context), the line style by its border (markings.style)
    priority = None if nodes is None else nodes["priority"]     # (the map's stop and give-way points)
    if de_on:
        import designs
        if designs.near(frame, own_box):
            import germany
            line_country = germany.effective_country(
                country, bool(germany.de_at(frame, (x0 + x1) / 2, (y0 + y1) / 2)[0]))
            if walks is not None:
                de_towns, by_cell = {}, {}      # (not towns: build_tile's town entry signs, PR #597)
                for fid, (f, i, _sp) in seen.items():
                    if id(f) not in by_cell:
                        by_cell[id(f)] = road_towns(f, urban_fn, left_hand)
                    if by_cell[id(f)] is not None:
                        de_towns[fid] = by_cell[id(f)][i]
                import railtags                 # (the map's own 205 / 206: the lane shards' sign nodes, the cells';
                                                # de_signs: build_tile's signs are PR #505's sign meshes)
                de_signs = [s for f in cells if f is not None for s in railtags.sign_nodes(f)]
                de_ctx = designs.context(frame, cells, de_routes, priority, de_signs, towns=de_towns)
    corners, jcuts, crosswalks, jramps, jlines, jinternal = ({}, {}, [], {}, {}, set()) if walks is None else \
        junctions.find(roads, has_sidewalks, None, left_hand=left_hand,
                       single_lane=_single_lane_fn(line_country, roads[0][3] if roads else None))
    teeth = []                                  # Sweden's give-way lines (markings.give_way_lines), M16's squares;
                                                # Germany's Wartelinie (markings.wait_lines)
    zebras = []                                 # ... and its crossings, which a road's lines stop at (secrossings.place)
    crosswalk_look = junctions.CROSSWALK
    trams = []                                  # ... and what no raised sidewalk or median runs over (rails.tram_lines)
    rail_cuts = []                              # ... nor over a railway crossing the road at grade (GitHub #579)
    if walks is not None:
        import railways
        rail_cuts = railways.walk_cut_lines(frame, cells, own_box)
    if str(country or "").upper() == "SE":
        import furniture
        import markings as _gw
        import rails
        trams = rails.tram_lines(frame, tx, ty, cells)
        stops = []
        if nodes is not None and walks is not None:
            import secrossings as _cx
            crosswalk_look = _cx.M15_LOOK
            crosswalks, teeth, jramps = _cx.place(roads, nodes)
            zebras = [(np.array([cw["a"], cw["b"]])[:, :2], cw["w"] / 2) for cw in crosswalks]
            stops, jlines = _gw.stop_lines(furniture.give_way_arms(roads, signals, country, priority, stops=True),
                                           crosswalks, nodes["stop_lines"], left_hand)
        m14, gone = _gw.give_way_lines(furniture.give_way_arms(roads, signals, country, priority), crosswalks, left_hand)
        teeth = teeth + m14
        crosswalks = [cw for j, cw in enumerate(crosswalks) if j not in gone] + stops
    elif de_ctx is not None:
        # Germany: each junction's paint as its signs (one decision, designs.decide, shared with furniture.place): the
        # Wartelinie at 205, the Haltlinie at 206, the map's zebras only, the kerb ramps kept, signals as today
        reach = (max(near[0], wexact[0] - NEAR_M), max(near[1], wexact[1] - NEAR_M), min(near[2], wexact[2] + NEAR_M),
                 min(near[3], wexact[3] + NEAR_M))  # (the junctions whose paint can be in the tile)
        de_ctl = designs.decide(roads, de_ctx, reach, signals, country, priority)
        crosswalks, jlines, jramps, teeth, zebras = designs.junction_paint(
            de_ctl, roads, de_ctx, crosswalks, jlines, jramps, nodes, signals, left_hand)
    elif walks is not None and str(country or "").upper() != "SE":
        if drive is not None and drive.get("marks") is not None:
            # BNE_NODE_MARKINGS: the map's zebras, stop and give-way nodes painted (drivefeat.mapped_marks)
            import drivefeat as _df
            crosswalks, mteeth, jlines, mz = _df.mapped_marks(roads, drive["marks"], crosswalks, jlines, signals,
                                                              country, left_hand)
            teeth = teeth + mteeth
            zebras = zebras + [(np.array([cw["a"], cw["b"]])[:, :2], cw["w"] / 2) for cw in mz]
        # every other country: a give-way line across each roundabout entry (roundabouts.entry_marks)
        import roundabouts as _rb
        rb_marks, rb_cuts = _rb.entry_marks(roads, signals, country, priority, crosswalks, left_hand)
        teeth = teeth + rb_marks
        for fid_, cut_ in rb_cuts.items():
            jlines.setdefault(fid_, []).extend(cut_)
    # (no curb extensions: they were on every town street with parking, after Fells Point's, and most streets have none:
    # the corners stuck out into the road in Tustin's suburbs, GitHub #208)
    # small road loops (roundabouts, turnaround loops): no sidewalks facing their inside, a curbed island instead
    import islands
    import roundabouts
    isl = islands.find(roads, structures=structures) if walks is not None else []
    inner = islands.inner_sides(isl)
    if walks is not None:
        for f in isl:
            # the ring's outside curb between its entries (towns: roundabouts.outer_curbs)
            for run0 in roundabouts.outer_curbs(f, roads, offset_polyline, densify):
                run0 = simplify(run0, tol=0.08)
                for piece in clip_polyline(run0, *wexact):
                    run = densify(piece, spacing=3.0)
                    if len(run) >= 2:
                        walks.append({"pts": run, "side": -1, "caps": (True, True), "ramps": [],
                                      "w": roundabouts.OUTER_W, "fid": "ringcurb", "h": roundabouts.OUTER_H})
            if f["ring"] is None:
                continue
            # (from its south-west-most point: each tile finds the loop from its own roads, starting anywhere)
            ring = np.roll(f["ring"], -int(np.lexsort((f["ring"][:, 1], f["ring"][:, 0]))[0]), axis=0)
            # (closed: offset with a vertex either side of its start, so its ends meet mitred, not 5 cm apart)
            # a roundabout's island in layers (roundabouts.island_layers: the paved apron, the planter's curb), else the
            # one band
            _la, _lo, _ = frame.enu_to_geodetic(*np.asarray(f["poly"], np.float64).mean(0), 0.0)
            for d_in, w_in, h_in, mat_in in roundabouts.island_layers(
                    f, (islands.ISLAND_BAND_M / 2, islands.ISLAND_BAND_M), (float(_la), float(_lo))):
                band = offset_polyline(np.vstack([ring[-1:], ring, ring[:2]]), d_in)[1:-1]
                # tight simplify + denser nodes: the default 0.25 m / 12 m spacing faceted the curb into a hexagon (PR
                # #468). The whole ring simplified before it is clipped, so neighbouring tiles' pieces (each to its box and
                # the skin margin, the skin cutting them exactly at the tile's quad) share its vertices and meet
                band = simplify(band, tol=0.08)
                for piece in clip_polyline(band, *wexact):
                    run = densify(piece, spacing=3.0)
                    if len(run) >= 2:
                        walks.append({"pts": run, "side": 1, "caps": (False, False), "ramps": [],
                                      "w": w_in, "fid": "island", "h": h_in, "brick": bool(mat_in), "mat": mat_in})
            # the planting inside the curb band: a fan to the island's middle (roundabouts.planting_fill)
            fill = roundabouts.planting_fill(f, (islands.ISLAND_BAND_M / 2, islands.ISLAND_BAND_M), (float(_la), float(_lo)),
                                             offset_polyline)
            if fill is not None and _box_meets(fill[0], wexact):
                walks.append({"disc": {"ring": fill[0], "apex": fill[1], "mat": fill[2], "h": fill[3], "dome": fill[4]},
                              "fid": "island"})
    if walks is not None and drive is not None and drive.get("nodes"):
        # BNE_CALMING: the mapped islands, chokers and chicanes as kerbed islands (drivefeat.tile_kerbs)
        import drivefeat as _df
        for out_ in _df.tile_kerbs(roads, drive["nodes"]):
            mid_ = offset_polyline(np.vstack([out_[-1:], out_, out_[:2]]), roundabouts.SPLIT_CURB_W / 2)[1:-1]
            band_ = simplify(np.vstack([mid_, mid_[:1]]), tol=0.05)
            for piece in clip_polyline(band_, *wexact):
                run = densify(piece, spacing=2.0)
                if len(run) >= 2:
                    walks.append({"pts": run, "side": 1, "caps": (False, False), "ramps": [],
                                  "w": roundabouts.SPLIT_CURB_W, "fid": "splitter", "h": roundabouts.SPLIT_CURB_H,
                                  "brick": True, "mat": 7})
    if walks is not None and nodes is not None and isl:        # splitter islands where the map has a refuge (roundabouts.splitters)
        for sp_ in roundabouts.splitters(roads, nodes.get("islands")):
            out_ = sp_["outline"]
            mid_ = offset_polyline(np.vstack([out_[-1:], out_, out_[:2]]), roundabouts.SPLIT_CURB_W / 2)[1:-1]
            band_ = simplify(np.vstack([mid_, mid_[:1]]), tol=0.05)
            for piece in clip_polyline(band_, *wexact):
                run = densify(piece, spacing=2.0)
                if len(run) >= 2:
                    walks.append({"pts": run, "side": 1, "caps": (False, False), "ramps": [], "w": roundabouts.SPLIT_CURB_W,
                                  "fid": "splitter", "h": roundabouts.SPLIT_CURB_H, "brick": True, "mat": 7})
            inner_ = offset_polyline(np.vstack([out_[-1:], out_, out_[:2]]), roundabouts.SPLIT_CURB_W)[1:-1]
            if _box_meets(inner_, wexact):
                walks.append({"disc": {"ring": inner_, "apex": inner_.mean(0), "mat": 7,
                                       "h": roundabouts.SPLIT_CURB_H + roundabouts.SPLIT_CURB_W * 0.015, "dome": 0.0},
                              "fid": "splitter"})
    cornered = set()                            # road pairs whose sidewalks meet at a curb return
    if walks is not None:
        cornered = _cornered(jcuts, roads)
        corner_ctx = None
        return_corners = corners
        for c in corners:                       # each corner / crosswalk made by the tile it is in
            p = c["arc"][len(c["arc"]) // 2]
            if isl and islands.in_island(isl, p[:2]):
                continue                        # a curb return inside a loop: its island has its own curb
            # a curb return on the circulatory roadway or at a ring entry (approach sidewalks meeting there): the
            # ring has no sidewalk, so the corner was a rectangular block on the asphalt (PR #468)
            if any(float(dnp.hypot(*(p[:2] - f["poly"].mean(0))))
                   < float(np.max(dnp.hypot(*(f["poly"] - f["poly"].mean(0)).T))) + islands.ENTRY_CLEAR_M
                   for f in isl if f.get("round")):
                continue
            if (skin_own(p[0], p[1]) or
                    (sm and _sw_v2() and _box_meets(np.vstack((c["arc"], c["outer"])), wexact))):
                style = c.pop("footway", None)
                if style is None and _sw_v2():         # (sidewalks v2: the kerbs of the roads it joins)
                    if corner_ctx is None:
                        corner_ctx = (curb_rows(roads), road_rolls(seen, country, widths))
                    c["roll_ends"] = corner_rolls(c["arc"], *corner_ctx)
                walks.append({"corner": c, **({"surface": style.surface, "height": style.height, "europe": True}
                                               if style is not None else {})})
                fill_look = _corner_look(p, roads)
                for fill in ([] if ROADS_IN_GROUND else ([c["fill"]] if c["fill"] is not None else []) + c.get("fills", [])):
                    chunks.append({"m": fill_look["m"], "w": 0.0, "tl": fill_look["tl"], "p": fill_look["p"],
                                   "poly": [[round(float(v), 3) for v in q] for q in fill], "n": []})
        import markings as _mk
        ladder = _mk.style(line_country, float(np.mean([r[3] for r in roads])) if roads else None).ladder
        for cw in crosswalks:                   # crosswalks and stop lines
            mid = 0.5 * (cw["a"] + cw["b"])
            if skin_own(mid[0], mid[1]) and cw.get("paint", True):
                look = junctions.STOP_LINE if cw.get("stop") else cw.get("look", crosswalk_look)
                ab = np.array([cw["a"], cw["b"]])
                chunks.append(_chunk(look, cw["w"], ab))
                if ladder and not cw.get("stop"):
                    # a ladder crosswalk (MUTCD 3C.07, Baltimore's on the MD iMAP 3-inch aerial): a solid line along
                    # each side of the bars
                    for sd in (1, -1):
                        chunks.append(_chunk(EDGE_LINE, LADDER_LINE_W, offset_polyline(ab, sd * cw["w"] / 2)))
    import markings
    for fid, spec, pts, lon in roads:               # turn arrows (OpenStreetMap turn:lanes; MUTCD 3B.20)
        tags = lane_tags(*seen[fid][:2]) if fid in seen else None
        if not tags or spec.kind != "paved" or fid in jinternal:
            continue
        drv, nl = lane_layout(spec)
        lane_pts = offset_polyline(pts, driving_offset(spec)) if highway_shoulders(spec) else pts
        for centre, t, kind_ in markings.arrows(tags, lane_pts, not spec.oneway, drv, nl, left_hand):
            corners, uv = markings.arrow_quad(centre, t, kind_)
            if (corners[:, 0].max() >= wexact[0] and corners[:, 0].min() < wexact[2]
                    and corners[:, 1].max() >= wexact[1] and corners[:, 1].min() < wexact[3]):
                chunks.append({"m": markings.ARROW_MATERIAL, "w": 0.0, "tl": 4.0, "p": CENTRE["p"], "layer": "mark",
                               "poly": [[round(float(v), 3) for v in q] for q in corners],
                               "uvq": uv.tolist(), "n": []})
    if drive is not None and drive.get("nodes"):    # (the mapped humps' triangles, mini roundabouts: drivefeat)
        import drivefeat as _df
        teeth = teeth + _df.tile_teeth(roads, drive["nodes"], country, left_hand)
    if drive is not None and drive.get("infra"):    # (the mapped cattle grids across their roads: drivefeat)
        import drivefeat as _df
        for ch in _df.cattle_grid_chunks(drive["infra"], roads, wexact):
            if skin_own(*np.asarray(ch["poly"], np.float64)[:, :2].mean(0)):
                chunks.append(ch)
    for tri in teeth:
        if skin_own(*tri[:2].mean(0)[:2]):
            chunks.append(mark_poly(tri))
    gore_look = {"m": "line_white", "tl": EDGE_LINE["tl"], "p": CENTRE["p"]}
    for kind_, gw, gl in markings.gores(roads):     # ramp gores: channelizing lines and stripes (MUTCD 3B.08 / 3B.25)
        if kind_ == "fill":
            continue                                # (painted into the ground: surface.photo_roads)
        if kind_ == "stripe":
            mid = 0.5 * (gl[0] + gl[-1])
            if skin_own(mid[0], mid[1]):
                chunks.append(_chunk(gore_look, gw, gl))
            continue
        for piece in clip_polyline(gl, x0, y0, x1, y1):
            for c in split(densify(simplify(piece))):
                if len(c) >= 2:
                    chunks.append(_chunk(gore_look, gw, c))
    runs_near = []                              # sidewalk runs near the tile, before clipping (walks: below)
    # a parking aisle lies in a paved lot (painted asphalt: surface.photo_lots): no gravel edge along it (a dirt strip
    # stood across the asphalt between the stall rows, Canton, 2026-10-28)
    lot_aisles = {fid for fid, (f, i, sp) in seen.items()
                  if sp.kind == "paved" and _rule_value(f.rules.get("subclass"), i) == "parking_aisle"}
    # rounded corners where curbless paved roads meet (roadcorners.py, from PR #363): their fills when the roads are
    # meshes (else painted into the ground: surface.py), the gravel edge decal along each arc and a curved edge line
    # where both roads have them; corner_cuts end those road sides' straight edge lines and decals at the tangents
    import roadcorners
    corner_chunks, corner_cuts = roadcorners.tile(
        roads, box, not ROADS_IN_GROUND, line_country, left_hand,
        rings={fid for fid, (f, i, sp) in seen.items() if is_ring(f, i)}, no_decal=lot_aisles, exact=wexact)
    chunks.extend(corner_chunks)
    import rampmerges, roadmarkings
    merge_layouts = rampmerges.ground(frame, cells, urban_fn, widths, left_hand)
    ramp_connections = rampmerges.connections(roads)
    going_on = _going_on(roads)
    straight, stems, whole = line_through(roads)
    sec_straight, sec_stems, sec_whole = section_continuations(roads, seen)
    straight |= sec_straight
    stems |= sec_stems
    whole |= sec_whole
    going_on |= sec_straight
    traffic_lines = []
    import franceroads
    paint_continuations = franceroads.continuations(roads) if franceroads.ON else set()
    paint_joins = rampmerges.through_joins(roads, going_on)
    # (the cut lists below as masks of the tile's roads packed once, _RoadCuts: a list of every other road per cut kind
    # and road was O(roads^2) a tile, each packed again for the kernel)
    if roads:
        tr = _TileRoads(roads)
        fids_l = tr.fids.tolist()
        straight_of, stems_of, going_of = _pairs_of(straight), _pairs_of(stems), _pairs_of(going_on)
        paintc_of, cornered_of = _pairs_of(paint_continuations), _pairs_of(cornered)
        hw_cut = tr.half + CUT_MARGIN
        built_m = np.array([s2.kind in BUILT for _f2, s2, _p2, _l2 in roads], bool)
        ring_m = np.array([f2 in ring_dir for f2 in fids_l], bool)
        width_a = np.array([s2.width for _f2, s2, _p2, _l2 in roads], np.float64)
        # (sidewalks v2: the driveways cut no walk, it runs on across them with a lowered kerb: drives below)
        v2_on = walks is not None and _sw_v2()
        drive_m = np.array([v2_on and f2 in seen and is_driveway(seen[f2][0], seen[f2][1], s2)
                            for f2, s2, _p2, _l2 in roads], bool)
        sw_m = np.array([bool(has_sidewalks(s2)) for _f2, s2, _p2, _l2 in roads], bool)
        walk_a = np.array([s2.walk if sw else 0.0 for (_f2, s2, _p2, _l2), sw in zip(roads, sw_m.tolist())],
                          np.float64)
        ring_hw = tr.half + np.where(ring_m, islands.ENTRY_CLEAR_M, 0.0)
        decal_far = tr.half + (EDGE_DECAL["w"] + EDGE_DECAL_GAP_M)
        all_m = np.ones(len(roads), bool)
    grassy, leaves = set(), {}                  # ((fid, side) of a rural road whose edge is grass, the fallen leaves
    if wear and cover_fn is not None and roads:  # along its edges: roadwear.verges)
        import roadwear
        if roadwear.tier_of(wear) > 0:
            grassy, leaves = roadwear.verges(frame, roads, cover_fn, has_sidewalks,
                                             roadwear.fall_of(wear, frame.lat0) if roadwear.tier_of(wear) >= 2 else 0.0)
    for fid, spec, pts, lon in roads:
        ws = None                               # (tapered where it meets a road of another width: road_tapers)
        if fid in seen:
            tp = joint_desc(road_copies.get(fid, [seen[fid][:2]]), lambda f: road_tapers(f, urban_fn, widths, left_hand))
            if tp:
                tla, tlo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
                ws = taper_widths(spec.width, tp, tlo, tla)
        half = spec.width / 2 if ws is None else (ws[:-1] + ws[1:]) / 4  # surface paints each segment at its mean
        traffic_lines.append((half, pts))
        sh = None                               # (its lines shifted at a merge / split: lane_shifts)
        if fid in seen and fid not in jinternal:
            ls = joint_desc(road_copies.get(fid, [seen[fid][:2]]), lambda f: lane_shifts(f, urban_fn, widths, left_hand))
            if ls:
                sla, slo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
                sh = shift_at(ls, slo, sla)
        import lanesections
        phase = lanesections.phase(*seen[fid][:2]) if fid in seen else 0.
        ex = extras(spec, pts, lon, left_hand, line_country, lane_tags(*seen[fid][:2]) if fid in seen else None, ws,
                    sh, defer_dashes=True, phase=phase) if fid not in jinternal or fid in whole else []    # inside a junction: none
        if fid in jinternal:                    # (a through road's piece between two close junctions: its lines only)
            ex = [e for e in ex if e[0].get("kind")]
        if not ex:
            continue
        if fid in seen:
            ex = section_lines(ex, *seen[fid][:2], spec, pts, frame, lon, left_hand, line_country, ws)
            if str(country or "").upper() == "SE":
                ex = way_lines(ex, *seen[fid][:2], spec, pts, lon, left_hand, country, ws, sh)
        ex = rampmerges.trim(fid, ex, merge_layouts)
        # (every other road (ne) at its half width + CUT_MARGIN; edge lines not at a road it goes straight on in,
        # centre lines nor at its stems; French paint not at its continuations)
        ne = np.fromiter((f2 != fid for f2 in fids_l), bool, len(fids_l))
        nst = tr.mask(straight_of, fid, ne)
        blockers = _RoadCuts(tr, ne, hw_cut)
        edge_blockers = _RoadCuts(tr, nst, hw_cut, zebras)
        centre_blockers = _RoadCuts(tr, tr.mask(stems_of, fid, nst), hw_cut, zebras)
        paint_blockers = _RoadCuts(tr, tr.mask(paintc_of, fid, ne), hw_cut)
        # (the gravel edge decal: built carriageways, CUT_MARGIN from one it goes on in, else the decal's width + gap)
        decal_blockers = _RoadCuts(tr, ne & built_m,
                                   np.where(~tr.mask(going_of, fid, all_m), hw_cut, decal_far))
        # ring roads: sidewalks stop ENTRY_CLEAR_M outside the carriageway (no stub into the circle); elsewhere
        # sidewalk_stop's rule for every other road at once (the wider road's, then the smaller id's, runs on)
        nw = -width_a
        runs_on = nw < -spec.width
        for j in np.flatnonzero(nw == -spec.width).tolist():
            runs_on[j] = fids_l[j] < fid
        stop = np.where(sw_m & runs_on, tr.half + walk_a, tr.half)
        walk_blockers = _RoadCuts(tr, ne & ~drive_m, np.where(~tr.mask(cornered_of, fid, all_m) | ring_m, ring_hw, stop),
                                  list(walk_cuts) + trams)
        crossing_rails = [c for c in rail_cuts if railways.crosses(pts[:, :2], c[0])]
        walk_blockers += crossing_rails
        # a median's band stops at the other carriageways' curbs only (their sidewalk is on their far side: it cut
        # one carriageway's half of Boston Street's median away)
        curb_blockers = _RoadCuts(tr, ne, tr.half, trams + crossing_rails)
        cut_boxes = {}                          # (_within_any's boxes of this road's cut lists)
        lb_memo = {}                            # (line_blockers by look kind and side, below)
        line_ok = nst.copy()                    # (nor a ramp's related road or its continuation)
        for j in np.flatnonzero(nst).tolist():
            if rampmerges.related(fid, fids_l[j], merge_layouts) or \
                    rampmerges.continuation(fid, spec, fids_l[j], roads[j][1], paint_joins):
                line_ok[j] = False
        for look, w, line in ex:
            french_paint = franceroads.enabled(spec) and look["m"] == franceroads.PAINT_MATERIAL
            paint_cuts = paint_blockers if french_paint else blockers
            if look.get("polygon"):
                # MRE and recall arrows are actual paint polygons. Clip all three
                # coordinates together, before the retained skin is generated.
                centre = np.asarray(line).mean(axis=0)
                if _within_any(centre[:2], paint_cuts, cut_boxes):
                    continue
                poly = mapgeom.clip_ring(np.asarray(line), box)
                if poly is not None:
                    chunks.append({"m": look["m"], "w": 0., "tl": look["tl"], "p": look["p"],
                                   "poly": np.round(poly[:-1], 4).tolist(), "n": []})
                continue
            walk = look["m"] == SIDEWALK["m"]
            gutter = look["m"] == GUTTER["m"] or look.get("layer") == "gutter"
            side = look.get("side")
            # If an unusually short ramp cannot fit a full taper, its opening
            # still cannot remove the highway's through lines or median edge.
            # (one list per look kind and side of this road: built per line, it was roads^2 x lines in a city tile)
            lb_key = (look.get("kind"), side)
            line_blockers = lb_memo.get(lb_key)
            if line_blockers is None:
                protected = {other for (main, other), ramp_side in ramp_connections.items()
                             if main == fid and (look.get('kind') == 'lane'
                                                 or (look.get('kind') == 'edge' and side != ramp_side))}
                centre_kind = look.get("kind") in ("centre", "lane")
                keep = tr.mask({fid: protected}, fid, line_ok)
                line_blockers = lb_memo[lb_key] = _RoadCuts(
                    tr, tr.mask(stems_of, fid, keep) if centre_kind else keep, hw_cut, zebras)
            wb = curb_blockers if look.get("median") else walk_blockers
            if (walk or gutter) and (fid, side) in inner:
                continue                        # facing a traffic island: no sidewalk there
            if walk and walks is not None:
                footway = look.get("footway")
                detached = footway is not None and footway.setback > 0.
                path_cuts = ([(mapped[:, :2], max(2.9, .5 * (w + style.width)))
                              for _, mapped, style in mapped_walks] if footway is not None else [])
                if detached:
                    wb = _RoadCuts(tr, ne & ~drive_m, tr.half + .45 * w, list(walk_cuts))
                wb = wb + path_cuts
                # whole runs near the tile first (joined across tile borders below), clipped to the tile after
                for piece in clip_polyline(line, *near):
                    for cpiece, (j0, j1) in junctions.apply_cuts(piece, [] if detached else jcuts.get((fid, side), [])):
                        pieces = (densify(simplify(r0)) for r0 in cut_outside(cpiece, wb, 0.5))
                        for run in (pieces if detached else (r for p in pieces for r in _on_level(frame, elev, p))):
                            if len(run) < 2:
                                continue
                            at_j0 = j0 and dnp.hypot(*(run[0, :2] - cpiece[0, :2])) < 0.6
                            at_j1 = j1 and dnp.hypot(*(run[-1, :2] - cpiece[-1, :2])) < 0.6
                            runs_near.append({"pts": run, "side": side, "w": w, "fid": fid, "j": (at_j0, at_j1),
                                              "median": bool(look.get("median")),
                                              "open": (not _on_box(run[0], near), not _on_box(run[-1], near)),
                                              **({"footway": footway} if footway is not None else {})})
                continue
            if walks is not None and gutter:     # gutters end where their curb turns
                gcuts = jcuts.get((fid, side), [])
                pieces = [cp for p in clip_polyline(line, *box) for cp, _ in junctions.apply_cuts(p, gcuts)]
            elif walks is not None and jlines.get(fid):             # markings stop at the crosswalks
                pieces = [cp for p in clip_polyline(line, *box) for cp, _ in junctions.apply_cuts(p, jlines[fid])]
            else:
                pieces = clip_polyline(line, *box)
            if (look.get("kind") == "edge" or look["m"] == EDGE_DECAL["m"]) and (fid, side) in corner_cuts:
                pieces = [cp for p in pieces for cp, _ in junctions.apply_cuts(p, corner_cuts[(fid, side)])]
            if look["m"] == EDGE_DECAL["m"]:
                if fid in lot_aisles:
                    continue
                # no gravel edge where another carriageway is near: a ramp's gore and a narrow median are paved
                pieces = [r for pc in pieces for r in cut_outside(pc, decal_blockers, 0.5)]
            if look["m"] == EDGE_DECAL["m"] and (fid, side) in grassy:
                look = {**look, "m": GRASS_EDGE_DECAL["m"]}
            elif SURFACE_V2 and look["m"] == EDGE_DECAL["m"] and spec.cls in GRAVEL_EDGE_ROADS and not spec.urban:
                look = {**look, "m": GRAVEL_EDGE_DECAL["m"]}
            lines_by = centre_blockers if look.get("kind") in ("centre", "lane") else \
                edge_blockers if look.get("kind") == "edge" else blockers
            if look.get("kind") in ("centre", "lane", "edge"):
                lines_by = line_blockers
            for piece in pieces:
                # (a dash, or a line's end in this tile, is short by nature: dropped as a stub, the 1 m dashes of a
                # Swedish edge line went from every tile with a second road, and a dash from every tile border)
                keep_m = None if walk or not look.get("kind") else \
                    DASH_MIN_M if look.get("dash") else min(MIN_PIECE_M, _length(piece) * 0.9)
                if french_paint:              # (PR #505: French paint keeps its short blocks, cut at its own continuations)
                    keep_m, lines_by = .02, paint_blockers
                for run in cut_outside(piece, wb if walk else lines_by, 0.5 if walk or look.get("dash") else 2.0, keep_m):
                    for c in split(densify(simplify(run))):
                        if len(c) >= 2:
                            chunks.append(_chunk(look, w, c))
    if wear and roads:                          # road wear (roadwear.py): pieces of the road mesh, cut at the other
        import roadwear                         # carriageways but a road's straight continuation and a ramp's merge
        spec_of = {f: sp for f, sp, _, _ in roads}
        chunks.extend(roadwear.tile_chunks(
            roads, seen, (min(box[0], wexact[0]), min(box[1], wexact[1]), max(box[2], wexact[2]), max(box[3], wexact[3])),
            roadwear.tier_of(wear), aisles=lot_aisles, skip=jinternal, leaves=leaves,
            exclude=lambda a, b: ((a, b) in straight or rampmerges.related(a, b, merge_layouts)
                                  or rampmerges.continuation(a, spec_of[a], b, spec_of[b], paint_joins))))
    if roads:                                   # puddles (roadwear.puddle_chunks): a mesh of the skin's own, drawn wet
        import roadwear
        spec_of = {f: sp for f, sp, _, _ in roads}
        chunks.extend(roadwear.puddle_chunks(
            roads, seen, (min(box[0], wexact[0]), min(box[1], wexact[1]), max(box[2], wexact[2]), max(box[3], wexact[3])),
            has_sidewalks, skip=jinternal,
            exclude=lambda a, b: ((a, b) in straight or rampmerges.related(a, b, merge_layouts)
                                  or rampmerges.continuation(a, spec_of[a], b, spec_of[b], paint_joins))))
    if walks is not None:
        runs_near = join_walk_ends(runs_near, [(p2[:, :2], s2.width / 2) for _, s2, p2, _ in roads]
                                   + list(walk_cuts) + rail_cuts    # (a cut's gap stays open: a driveway, a railway)
                                   + [(mapped[:, :2], 2.9) for _, mapped, _ in mapped_walks])
        for fid, run, style in mapped_walks:
            runs_near.append({"fid": fid, "pts": run, "w": style.width, "side": 1,
                              "j": (False, False), "footway": style, "mapped": True})
        legacy_surfaces = {}
        import sidewalks as _sw
        v2_walks = _sw_v2() and bool(roads)
        if v2_walks:
            import fast
            import townwalk
            returns = townwalk.junction_sections(return_corners, runs_near)
            import buildings as _bld
            import streetfront
            brick_region = _bld.brick_share(frame.lat0, frame.lon0) >= .7
            side_materials = {}
            for fid, (feats, index, spec) in seen.items():
                if spec is None or not has_sidewalks(spec):
                    continue
                tags = streetfront.tags_of(feats, index)
                for sd, name in ((1, "left"), (-1, "right")):
                    raw = tags.get(f"sidewalk:{name}:surface") or tags.get("sidewalk:both:surface") or tags.get("sidewalk:surface")
                    material = fast._ef.town_slab(str(raw or ""), str(spec.surf or spec.kind), brick_region)
                    # An unmapped ordinary slab is a fallback. Leave room for the
                    # building pass to recognise a brick frontage on this street.
                    if raw or material != 1 or not brick_region:
                        side_materials[fid, sd] = material
            for wk in walks:
                if "corner" in wk and not wk.get("surface"):
                    mats = [side_materials.get(key, 1) for key in wk["corner"].get("road_sides", ())]
                    if mats and mats[0] == mats[-1]:
                        wk["town_mat"] = mats[0]
            wear_lines = {fid: line for fid, _sp, line, _lon in roads}
        if v2_walks:                            # (sidewalks v2: the driveways a walk crosses, each road's kerb)
            drive_lines = [(p2[:, :2], s2.width / 2) for (_f2, s2, p2, _l2), d in zip(roads, drive_m.tolist()) if d]
            kerb_of = road_rolls(seen, country, widths)
        for rn in runs_near:
            fid, side, w, run0 = rn["fid"], rn["side"], rn["w"], rn["pts"]
            footway = rn.get("footway")
            detached = footway is not None and footway.setback > 0.
            v2_extra = {}
            if v2_walks and not detached and not rn.get("mapped"):
                if not rn.get("median") and (fid, side) in side_materials:
                    v2_extra["town_mat"] = side_materials[fid, side]
                v2_extra["roll"] = 0.0 if rn.get("median") else kerb_of(fid)
                v2_extra["minor"] = fid in seen and seen[fid][2] is not None and seen[fid][2].cls in DRIVE_CLASSES
                # (the curb line of the whole run: the drives' stations along it, a piece's bent ends' mitres)
                tangents = (None, None)
                if any(rn["j"]):
                    run0, tangents = fast._ef.sidewalk_join_run(
                        np.asarray(run0, np.float64), w, side, rn["j"], returns.get((fid, side), []))
                n0 = _sw.normals_2d(np.asarray(run0, np.float64)[:, :2])
                curb0, _ = _sw.run_geometry(run0, side, w)
                drives0 = [] if rn.get("median") else walk_drives(run0, drive_lines, curb0)
            if footway is not None:
                style = {"surface": footway.surface, "height": footway.height, "europe": True, "detached": detached}
                if rn.get("mapped"):
                    style["mapped"] = True
            else:
                style = {}
                if european_walks and not rn.get("median") and fid in seen:
                    if fid not in legacy_surfaces:
                        f, i, spec = seen[fid]
                        names = f.attrs.get("name")
                        a = f.coord_off[f.ring_off[f.part_off[i]]]
                        b = f.coord_off[f.ring_off[f.part_off[i + 1]]]
                        lon, lat = map(float, f.lonlat[(a + b) // 2])
                        region = europewalks.country_for(lon, lat)
                        legacy_surfaces[fid] = europewalks.street_surface(
                            region, str(names[i]) if names is not None else "", spec.cls, lon, lat) if region else None
                    if legacy_surfaces[fid] is not None:
                        style = {"surface": legacy_surfaces[fid], "europe": True}
            for run in clip_polyline(run0, *walk_box):
                if len(run) < 2:
                    continue
                first = dnp.hypot(*(run[0, :2] - run0[0, :2])) < 1e-6
                last = dnp.hypot(*(run[-1, :2] - run0[-1, :2])) < 1e-6
                at_j0 = first and rn["j"][0]
                at_j1 = last and rn["j"][1]
                caps = (first and not at_j0 and not _on_box(run[0], walk_box),
                        last and not at_j1 and not _on_box(run[-1], walk_box))
                rl = [r for key in rn.get("ramp_keys", [(fid, side)]) for r in jramps.get(key, [])]
                ramps = [] if detached else junctions.ramp_ranges(run, rl)
                walks.append({"pts": run, "side": side, "caps": caps, "ramps": ramps, "w": w, "fid": fid,
                              "median": rn.get("median", False), **style, **v2_extra})
                if v2_extra:
                    ends = []
                    for q in (run[0, :2], run[-1, :2]):
                        k = np.flatnonzero(dnp.hypot(*(run0[1:-1, :2] - q).T) < 1e-9)
                        ends.append((q.copy(), n0[1 + int(k[0])].copy()) if len(k) else None)
                    for e, (index, whole) in enumerate(((0, first), (-1, last))):
                        if whole and tangents[e] is not None:
                            ends[e] = (run[index, :2].copy(), tangents[e])
                    walks[-1]["end_n"] = tuple(ends)
                    walks[-1]["junction"] = (at_j0, at_j1)
                    curb, _ = _sw.run_geometry(run, side, w, walks[-1]["end_n"])
                    walks[-1]["drives"] = drives_on(curb, curb0, drives0)
                    if not rn.get("median") and fid in wear_lines:
                        walks[-1]["marks"] = fast._ef.town_marks(wear_lines[fid], curb, str(fid), side)
                if not rn.get("median") and not detached:
                    walks[-1]["drain_ends"] = (caps[0] or at_j0, caps[1] or at_j1)
        if walks is not None and pole_profile is not None:
            import poleprofiles
            european = poleprofiles.europe_selector(pole_profile, frame)
            for wk in walks:
                points = np.asarray(wk['disc']['ring'] if 'disc' in wk else wk['corner']['arc'] if 'corner' in wk else wk['pts'])
                if len(points):
                    wk['europe'] = wk.get('europe', False) or bool(european(*points[len(points)//2]))
        walks[:] = _without_median_returns(walks)
        import sidewalks
        walks[:] = sidewalks.clear_overlaps(walks)
        drain_runs = [(wk, wk.pop("drain_ends")) for wk in walks if "drain_ends" in wk]
        if walks_raw is not None:               # (the skin's: put on its anchor's ground there)
            import copy
            walks_raw.extend(copy.deepcopy(walks))
        drape_walks(frame, elev, walks, ground)
        for wk, ends in drain_runs:
            chunks.extend(drains(wk["pts"], wk["side"], ends, wk["w"]))
    if lines is not None:                           # the centrelines near the tile (buildings' front doors)
        lines.extend((pts[:, :2], spec.width / 2, spec.cls, spec.urban) for _, spec, pts, _ in roads)
    clearance = None
    if clearance_out is not None or (props is not None and walks is not None):
        import furniture
        clearance = furniture.RoadClearance(traffic_lines, traffic_decks, bounds=own_box)
        if clearance_out is not None:
            clearance_out.append(clearance)
    sign_decks = [(np.asarray(ch["n"], np.float64), ch["w"] / 2) for ch in chunks if ch.get("deck")] if props is not None else ()
    detailed_signs = False
    if props is not None and (walks is not None or signs is not None):
        import euguardrails
        import poleprofiles
        detailed_signs = euguardrails.enabled() and poleprofiles.kit_enabled(pole_profile)
    rail_beds = ()                  # (the tracks' beds round the tile: nothing guessed stands on them, furniture.place)
    if props is not None and walks is not None:     # street lights and utility poles (furniture.py)
        # (the speed-limit signs are the sign tiles' since 2026-10-28: speedsigns.py)
        import railxing
        rail_beds = railxing.rail_obstacles(frame, cells, own_box)
        if sign_obstacles is not None:
            sign_obstacles.ground = ground
        props.extend(furniture.place(roads, walks, own_box, wires=wires, town=bool(town), left_hand=left_hand,
                                     decks=[(p, h) for p, h, _depth in traffic_decks], clearance=clearance,
                                     signals=signals, buried=buried, region=lamp_region, country=country,
                                     priority=priority, ground=ground, development=development,
                                     pole_profile=pole_profile, pole_frame=frame, sign_obstacles=sign_obstacles,
                                     defer_gore=detailed_signs, mapped_poles=mapped_poles, mapped_lamps=mapped_lamps,
                                     obstacles=rail_beds,
                                     de_on=de_on, de_ctx=de_ctx, de_ctl=de_ctl,
                                     lighting={fid: str(f.attrs["osm_lit"][i]).strip().lower()
                                               for fid, (f, i, _sp) in seen.items() if "osm_lit" in f.attrs}))
    if props is not None and walks is not None and isl and roundabouts.enabled():     # what grows on an island's planting
        def _island_ground(xy):
            xy = np.asarray(xy, np.float64)
            if ground is not None:
                return np.asarray(ground(xy[:, 0], xy[:, 1]), np.float64)
            la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            return np.asarray(frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))[2], np.float64)
        for f in isl:
            if f["ring"] is None:
                continue
            _la, _lo, _ = frame.enu_to_geodetic(*np.asarray(f["poly"], np.float64).mean(0), 0.0)
            fill = roundabouts.planting_fill(f, (islands.ISLAND_BAND_M / 2, islands.ISLAND_BAND_M), (float(_la), float(_lo)),
                                             offset_polyline)
            if fill is not None:
                props.extend(roundabouts.plant_rows(fill, _island_ground, lambda x, y: furniture._owns(own_box, x, y)))
    sign_mesh, sign_records = None, []
    import poleprofiles
    # (signs is a list in France with PR #505's European street details on even without the regional kit, for the
    # island markers below: the kit's own town and direction signs only with the kit)
    if signs is not None and props is not None and poleprofiles.kit_enabled(pole_profile):
        import townsigns
        import osmtags
        way_ids = {fid: osmtags.way_id(str(f.attrs.get("src_record", [""] * len(f))[i]))
                   for fid, (f, i, sp) in seen.items()}
        local_plans = []
        advance_context = []
        direction_margin = 0.0
        if detailed_signs and roads:
            import frlocaldirections
            reach = frlocaldirections.ADVANCE_REACH_M
            local_plans = frlocaldirections.nearby(frame, own_box, reach)
            if local_plans:
                ring_data = ring_dir or any("exit" in p for plan in local_plans for p in plan["panels"])
                direction_margin = 200.0 if ring_data else 48.0
        # Short features need their neighbours to test a sustained town approach.
        # Context only: these lines never add carriageways, poles or junctions.
        sign_context = list(roads)
        own_fids = {r[0] for r in roads}
        for fid, (f, i, sp) in sorted(seen.items()):
            town_approach = sp.cls in townsigns.CLASSES and not sp.link
            advance_road = direction_margin > 0 and sp.cls in frlocaldirections.LOCAL and sp.kind == 'paved'
            if fid in own_fids or not (town_approach or advance_road):
                continue
            fb = f.boxes(frame)[i]
            if fb[2] < x0-200 or fb[0] > x1+200 or fb[3] < y0-200 or fb[1] > y1+200:
                continue
            if advance_road:
                m = direction_margin
                advance_road = fb[2] >= x0-m and fb[0] <= x1+m and fb[3] >= y0-m and fb[1] <= y1+m
            if not (town_approach or advance_road):
                continue
            for ring in ground_parts(f, i):
                ex, ny = mapgeom.enu_xy(f, frame, ring)
                if len(ex) <= 1:
                    continue
                lon = float(np.mean(ring[:, 0]))
                if town_approach:
                    sign_context.append((fid, sp, np.c_[ex, ny, np.zeros(len(ex))], lon))
                if advance_road:
                    advance_context.append((fid, sp, np.c_[ex, ny], ring, lon))
        if advance_context:
            lon, lat = np.concatenate([row[3] for row in advance_context]).T
            heights = frame.geodetic_to_enu(lat, lon, np.asarray(elev(lat, lon), np.float64))[2]
            start = 0
            extra = []
            for fid, sp, xy, _, lon in advance_context:
                end = start + len(xy)
                extra.append((fid, sp, np.c_[xy, heights[start:end]], lon))
                start = end
            roundabouts = {**ring_dir, **islands.ring_directions([*roads, *extra], left_hand)}
            advance_context = [(fid, sp._replace(oneway=True, dir=roundabouts[fid]) if fid in roundabouts else sp,
                                line, lon) for fid, sp, line, lon in extra]
        else:
            roundabouts = ring_dir
        # (PR #597's town signs on, BNE_TOWNSIGNS: theirs, everywhere, instead of these boards)
        sign_mesh, sign_posts, sign_records = (None, [], []) if towns is not None else townsigns.place(frame, roads, own_box, pole_profile,
                                                           ground=ground, urban=urban_fn, way_ids=way_ids,
                                                           context_roads=sign_context,
                                                           sign_obstacles=sign_obstacles, decks=sign_decks,
                                                           local_directions=detailed_signs,
                                                           street_names={fid:str(f.attrs.get('name',['']*len(f))[i]or'')
                                                                         for fid,(f,i,sp)in seen.items()})
        if sign_mesh is not None:
            signs.append((sign_mesh, sign_records))
        props.extend(sign_posts)
    if signs is not None and european_walks and (isl or any(w.get("median") for w in runs_near)):
        lat, lon, _ = frame.enu_to_geodetic((x0 + x1) / 2, (y0 + y1) / 2, 0.)
        if europewalks.country_for(float(lon), float(lat)) == "FR":
            import signmesh

            for point, into in islands.splitter_heads(isl, runs_near, roads, own_box):
                la, lo, _ = frame.enu_to_geodetic(*point, 0.)
                if europewalks.country_for(float(lo), float(la)) != "FR":
                    continue
                z = (np.asarray(ground(*point)).item() if ground is not None
                     else frame.geodetic_to_enu(la, lo, elev(la, lo))[2])
                if sign_mesh is None:
                    sign_mesh = signmesh.Mesh((x0, y0, 0.))
                    signs.append((sign_mesh, sign_records))
                sign_mesh.island_marker((*point, z), into)
                sign_records.append({"kind": "island_keep_right", "xy": point.tolist(), "into": into.tolist()})
    if detailed_signs:
        def finish_roadside(guardrail_rows, extra_pavement=()):
            import frgore
            import furniture
            import frlocaldirections
            import signmesh

            country_at = poleprofiles.country_selector(pole_profile, frame)
            if walks is not None:
                import delineators

                # (deferred: off the tracks' beds as furniture.place's own rows; Codex's review)
                props.extend(furniture.off_rail_beds(frgore.place(frame, roads, own_box, country_at, ground, sign_decks,
                                                                  guardrails=guardrail_rows, obstacles=sign_obstacles),
                                                     rail_beds))
                props.extend(furniture.off_rail_beds(delineators.motorway_verges(
                    roads, own_box, country_at, guardrail_rows, [*sign_decks, *extra_pavement]), rail_beds))
            if signs is not None:
                mesh = sign_mesh if sign_mesh is not None else signmesh.Mesh((x0, y0, 0.))
                added = frlocaldirections.add(
                    frame, roads, own_box, poleprofiles.kit_selector(pole_profile, frame), mesh,
                    way_ids=way_ids, ground=ground, obstacles=sign_obstacles, decks=[*sign_decks, *extra_pavement],
                    guardrails=guardrail_rows, roundabouts=roundabouts, props=props, records=sign_records,
                    urban_fn=urban_fn, data=local_plans, context_roads=advance_context,
                    pavement_rings=[np.asarray(ch['poly'])[:, :2] for ch in chunks if len(ch.get('poly', ())) >= 3])
                if sum(sp.cls == "motorway" and sp.oneway and not sp.link for _, sp, _, _ in roads) >= 2:
                    import frmotorwaymarkers
                    import signplacement

                    markers = frmotorwaymarkers.nearby(frame, own_box)
                    if markers:
                        pavement = signplacement.pavement([(sp.width / 2, line) for _, sp, line, _ in roads]
                                                         + [(half, line) for line, half in [*sign_decks, *extra_pavement]])
                        obstacles = sign_obstacles if sign_obstacles is not None else signplacement.Context(ground=ground)
                        added.extend(frmotorwaymarkers.add(
                            frame, roads, own_box, poleprofiles.kit_selector(pole_profile, frame), mesh,
                            pavement, obstacles, frlocaldirections.barrier_context(guardrail_rows),
                            guardrails_rows=guardrail_rows, decks=[*sign_decks, *extra_pavement], data=markers))
                sign_records.extend(added)
                if sign_mesh is None and added:
                    signs.append((mesh, sign_records))

        if roadside_jobs is None:
            finish_roadside(())
        else:
            roadside_jobs.append(finish_roadside)
    if towns is not None and props is not None and walks is not None:     # town entry and exit signs (townentry.py)
        import townentry
        c = townentry.CLEAR_M                   # (the signs of the next tiles clear this one's edge too)
        rings_ = {fid for fid, (f, i, sp) in seen.items() if is_ring(f, i)}
        # (PR #505's regional kit on: its own French boards at these places, kit_town_boards)
        meshed = [] if signs is not None and poleprofiles.kit_enabled(pole_profile) else None
        town_rows = (towns(roads, (x0 - c, y0 - c, x1 + c, y1 + c), left_hand, rings_) if meshed is None else
                     towns(roads, (x0 - c, y0 - c, x1 + c, y1 + c), left_hand, rings_, meshed))
        props[:] = townentry.clear_around(props, town_rows + [r[:8] for r in meshed or ()])
        props.extend(s for s in town_rows if x0 <= s[1] < x1 and y0 <= s[2] < y1)
        if meshed:
            kit_town_boards(meshed, roads, own_box, signs, props, ground, left_hand, sign_records)
            if sign_mesh is None and signs:     # (the deferred roadside signs, finish_roadside, add to the same mesh)
                sign_mesh, sign_records = signs[0]
    aisles = {fid for fid, (f, i, sp) in seen.items()
              if sp.kind == "paved" and _rule_value(f.rules.get("subclass"), i) == "parking_aisle"}
    if (park is not None and walks is not None) or (marks is not None and aisles):
        import parking
        if park is not None and walks is not None:      # curbside parking spots (parking.py)
            dirs = {}
            for fid, (f, i, sp) in seen.items():
                if sp.oneway:
                    v = _rule_value(f.rules.get("oneway"), i)
                    dirs[fid] = (-1 if float(v) < 0 else 1) if v is not None else (sp.dir or 1)
            park.extend(parking.curb_spots(roads, walks, own_box, left_hand, dirs))
            if aisles:
                park.extend(parking.aisle_spots(roads, aisles, own_box))
        if marks is not None and aisles:            # stall lines along the aisles (parking.aisle_markings)
            marks.extend(parking.aisle_markings(roads, aisles, wexact))
    chunks.extend(rampmerges.chunks(merge_layouts, box))
    if v3_on:                                   # (road surface v3, S2: the ground surface of motorways and trunks)
        import logging
        import revisit
        with revisit.scope() as surface_build:
            chunks = roadsurf3.apply(frame, own_box, chunks, v3["cell_fn"], urban_fn, widths, left_hand, line_country,
                                     float(frame.lon0), SURFACE_V2, log=logging.getLogger("earthd.roadsurf3"),
                                     build_memo=v3.pop("lane_memo"), terrain_pavement=ROADS_IN_GROUND and terrain_paint,
                                     signal_fn=v3.get("signal_fn"))
        v3["short"] = v3.get("deck_short", False) or not surface_build.kept_until()[0]
    return roadmarkings.paint(chunks)


def kit_town_boards(rows, roads, box, signs, props, ground=None, left_hand=False, records=None):
    """Town signs townentry placed (its town_signs rows, KIT_BOARDS countries) drawn as PR #505's regional kit draws
    its own (exencendre, Discord 2026-11-09: "combine that placement with my sign model and lettering"): one board a
    sign (signmesh.Mesh.town, the measured EB10 face toward the traffic entering, the EB20 on its back; townlayout's
    proportions, the Typoroute L1 lettering), pushed out from the road to clear it whole as townsigns.place does, on
    the kit's posts (fr_signpost rows). Into the tile's regional sign mesh (signs: build_tile's, the kit's; [mesh,
    records] made when it has none, records that list). Each sign once: its entry row, in box."""
    import furniture
    import signmesh
    import townentry
    lines = [(r[1].width / 2, np.asarray(r[2])[:, :2]) for r in roads if len(r[2]) >= 2]
    for r in rows:
        if r[0] != townentry.G_ENTRY or not box_owns(box, r[1], r[2]):
            continue
        out = math.radians(r[11])               # (the heading of the traffic leaving the town there)
        into = np.array([-dmath.cos(out), -dmath.sin(out)])
        right = np.array([into[1], -into[0]])
        side = -right if left_hand else right
        name = r[8]
        plan = signmesh.town_layout(name)
        p = np.array([r[1], r[2], r[3]], np.float64)
        # (townentry's spot: SIGN_OFF_M past the edge, the face's middle; the board's near edge 0.7 m past it)
        p[:2] += side * max(0.0, 0.7 + plan.width / 2 - townentry.SIGN_OFF_M)
        if any(furniture._seg_dist_min(p[:2], ln) < hw + .55 + plan.width / 2 for hw, ln in lines):
            continue                            # (another carriageway beside it: no board over its lanes)
        if ground is not None:
            z = np.asarray(ground(np.array([p[0]]), np.array([p[1]]))).ravel()
            if len(z) and np.isfinite(z[0]):
                p[2] = float(z[0])
        if not signs:
            signs.append((signmesh.Mesh((box[0], box[1], 0.0)), [] if records is None else records))
        mesh, records = signs[0]
        w = mesh.town(p, into, name, "", "both")
        for k in ((-1, 1) if w > 2.4 else (0,)):
            q = p.copy()
            q[:2] += right * k * w * .30
            props.append(["fr_signpost", round(float(q[0]), 3), round(float(q[1]), 3), round(float(q[2]), 3),
                          round(math.degrees(dmath.atan2(right[1], right[0])), 2), 1., plan.top - .03, 0.])
        records.append({"id": f"townentry/{r[1]:.1f}/{r[2]:.1f}", "name": name, "source": "townentry",
                        "pos": [round(float(v), 3) for v in p], "country": r[10], "board_type": "built-up",
                        "size_m": [plan.width, plan.height], "lettering": plan.profile.font,
                        "layout": plan.profile.family})


class Tracker:
    """Per connection: which road tiles the mod has, building and announcing the ones it needs."""

    def __init__(self):
        self.aid = None
        self.sent = set()       # (tx, ty) announced for self.aid
        self.building = set()
        self.pool = None        # its own BUILD_PER_POSE threads (vegetation.Tracker)
        self.futs = {}
        # (from KyzoFox's 1.5.4, PR #64) a tile that came back with no roads was built again at every pose: kept here
        # while it is within reach; a failed one is asked again after TILE_RETRY_S, not at the next pose
        self.empty = set()
        self.retry = {}         # tile -> monotonic time it may be built again
        self.fails = {}         # tile -> builds failed in a row (TILE_FAILS_WARN)
        self.started = {}       # tile -> monotonic time its build started (TILE_STUCK_S)
        self.stuck_said = set()
        self.closed = False

    def close(self):
        """No more tiles from this tracker: a build still running (the pool's shutdown cancels only the queued ones)
        is not sent when it ends (_built), as signstream.Tracker's. Its replacement (earthd: the gas stations' and the
        town signs' switches, roads_reset) sends the tile built anew; this one's, built before the switch, had come
        after it and stayed (Codex on PR #892)."""
        self.closed = True
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)

    def again(self, keys):
        """The sent tiles among keys built again at the next pose and sent again (no roads_drop: the mod replaces a
        tile it has; the OSM test: a cell's OpenStreetMap fuel stations came after them, earthd Server.osm_fuel_want)."""
        self.sent -= set(keys)

    def progress(self, near_m=None):
        """(done, wanted) of the road tiles round the car at the last pose: done = sent to the mod, empty, or failed
        and waiting for its retry (nothing more comes for it now). (0, 0) before a pose. (near_m: as GeoTracker's;
        these tiles carry no distances, all count.)"""
        fast.require(551, "tracker_progress")
        return fast._ef.tracker_progress(getattr(self, "car", ()), self.sent, self.empty, self.retry, None, None, None)

    def on_pose(self, conn, aid, x, y, loop, build, vel=(0.0, 0.0), ground_busy=False, view=None, foci=()):
        """Called with the player's position (and velocity, m/s) in the active anchor's frame. build(aid, tx, ty) runs
        in a worker and returns the tile's (path, n) or None; its result is announced with conn.send. ground_busy: a
        terrain block the mod asked for is being built: no tile beyond SEND_M starts meanwhile (the ground first; at
        180 mph the block ahead waited 7.5 s among them, 2026-10-19). view: the camera's (x, y) when it is away from
        the car (earthd camera_away): the tiles round it are wanted too, after the car's (which carry what it drives
        on and hits). foci: other vehicles' collision foci (x, y, r, trees) (the mod's collisionfoci.lua): the tiles
        within r + TILE / 2 of each are wanted too, after the car's and the camera's, and kept within r + TILE."""
        if aid != self.aid:
            for f in self.futs.values():
                f.cancel()
            self.aid, self.sent, self.building, self.futs = aid, set(), set(), {}
            self.empty, self.retry, self.fails = set(), {}, {}
            self.started, self.stuck_said = {}, set()
        if self.pool is None:
            from runtimeprofiler import TileJobs
            self.pool = TileJobs(BUILD_PER_POSE, "roads-tile")
        fast.require(551, "anchor_tiles")
        now = time.monotonic()
        def start(key):
            tx, ty = key
            self.building.add((tx, ty))
            self.started[(tx, ty)] = now
            # (the tile's file read in the worker, not on the event loop: staging.build_inline; the build's own
            # arguments as before)
            job = functools.partial(staging.build_inline, build, getattr(getattr(conn, "s", None), "out_dir", None),
                                    False)
            if hasattr(getattr(conn, "s", None), "matslots"):
                job = functools.partial(staging.prepare_shapes, conn.s, "roads", False, aid, key, job)
            fut = self.futs[(tx, ty)] = loop.run_in_executor(self.pool, job, aid, tx, ty)
            fut.add_done_callback(lambda f, k=(tx, ty), a=aid: self._built(conn, a, k, f))

        def stuck():
            # a build that never ends leaves the loading line at "roads & buildings 0/36" with nothing in the log (GitHub
            # #241, a Discord report): said once per tile, with how many are in flight
            for k in list(self.building):    # (a snapshot: a tile's done callback or a start can change it meanwhile)
                t0 = self.started.get(k)
                if t0 is not None and now - t0 > TILE_STUCK_S and k not in self.stuck_said:
                    self.stuck_said.add(k)
                    # (not "may be stuck": players read it as broken and cleared their caches, which only made the next
                    # try slower; the time counts the wait for a free road process too)
                    log.warning("roads tile %s of anchor %d: not ready after %.0f s (%d tiles in flight, %d sent): "
                                "a first visit on a slow or busy machine can take this long; a road process that hangs is restarted by itself after a few minutes (clearing the cache does not help)", k, aid, now - t0, len(self.building), len(self.sent))

        velocity = (float(vel[0]), float(vel[1])) if vel else (0., 0.)
        fast._ef.anchor_tiles(self, conn, aid, (x, y), tuple(view) if view else None, foci, velocity,
                              ground_busy, now, start, stuck)

    def _built(self, conn, aid, key, fut):
        if self.closed or aid != self.aid:  # (an old anchor's: the same key may be in flight for the new one)
            return
        self.building.discard(key)
        self.futs.pop(key, None)
        self.started.pop(key, None)
        if fut.cancelled():
            return
        try:
            res = fut.result()
        except Exception as e:      # network trouble: the next pose asks again
            # (a bug failed every tile on a Steam Deck with nothing in the log, 2026-10-20: each kind once, in full)
            kind = f"{type(e).__name__}: {e}"[:200]
            fails = self.fails[key] = self.fails.get(key, 0) + 1
            if kind not in _FAILS_SEEN and not isinstance(e, (OSError, TimeoutError)):
                _FAILS_SEEN.add(kind)
                log.warning("roads tile %s failed: %s", key, kind, exc_info=e)
            elif fails == TILE_FAILS_WARN:      # network trouble that does not pass (GitHub #91: no roads, no log)
                log.warning("roads tile %s of anchor %d: %d builds failed in a row, the last: %s", key, aid, fails, kind)
            else:
                log.debug("roads tile %s: %s: %s", key, type(e).__name__, e)
            self.retry[key] = time.monotonic() + TILE_RETRY_S
            return
        self.fails.pop(key, None)
        pre = res if isinstance(res, staging.Inlined) else None
        if pre is not None:
            res = pre.res
        if res is None:                     # no roads there: not built again while it stays within reach
            self.empty.add(key)
            return
        path, n = res
        self.sent.add(key)
        m = {"type": "roads_tile", "anchorId": aid, "key": f"{key[0]}_{key[1]}", "path": path, "n": n}
        out_dir = getattr(getattr(conn, "s", None), "out_dir", None)
        data = staging.inline_from(pre, out_dir, path)
        if data is not None:                # (the game need not open the file: staging.inline_json)
            m["data"] = data
        pool = pre.pool if pre and pre.prepared is not None else getattr(getattr(conn, "s", None), "pool_shapes", None)
        if pool is not None:                # its meshes at pooled shape paths (matslots.py)
            slots = pool(conn, shape_files(aid, *key))
            if slots:
                m["slots"] = slots
        conn.send(m)


TILE_RETRY_S = 3.0              # s before a road tile whose build failed is built again (Tracker._built)
TILE_STUCK_S = 90.0             # s a road tile's build may take before the log says it may be stuck
TILE_FAILS_WARN = 5             # a tile's builds failed in a row before an expected kind of failure is logged as a warning
_FAILS_SEEN = set()             # the kinds of road tile failures logged in full (Tracker._built)
RAIL_PARTS_MAX = 3              # track meshes per road tile ("rail", "rail2", "rail3", and "railcol".."railcol3": the mod's list)
BLD_PARTS_MAX = 4               # building meshes per road tile ("bld", "bld2".."bld4": the mod's list)


# --- road geotiles (phase 1c, .claude/work/geotiles_plan.md) -------------------------------------------------------
# A road tile is a geotile (geotiles.Z: the global grid, key "g17_x_y"): its content (buildings, decks, tunnels,
# walls, wires, rails, props and guard rails, parking, stations, wells, sound) built once in its own frame and kept by
# the mod across rebases (placed into each anchor's world: geotile.lua), its skin (the draped road mesh, plazas,
# sidewalks) built per anchor on that anchor's lattice. After a rebase the server sends skins only (and the exact
# variants of the tall parts the rigid placement leaves off: GeoTracker.exact_need).

ROAD_GEO = 1                # the road geotiles' protocol (hello.roadGeo, the mod's roads.lua M.ROAD_GEO)
EXACT_TOL_COL_M = 0.03      # m a colliding part placed rigidly may be off (relief x the shear) before its exact variant
EXACT_TOL_M = 0.10          # ... a render-only one


def reach_build_est():
    import reach
    return reach.BUILD_EST_S


def geo_wanted(frame, x, y, vx=0.0, vy=0.0, tree=None):
    """wanted_tiles for geotiles (their quads in frame's world): those within SEND_M, and at FAST_MS or more those
    within CORRIDOR_M of the path ahead (LEAD_S of driving, LEAD_MAX_M at most). {(gx, gy): m from (x, y)}. tree: the
    car's time-to-reach tree (reach.Tree): the path ahead is the roads it is likely to take (reach.P_WANT), not a
    straight line (m: its ETA at the car's speed)."""
    fast.require(551, "road_geo_wanted")
    return fast._ef.road_geo_wanted(frame, (x, y), (vx, vy), tree)


STUCK_DUMP_S = 600.0        # s between two stack dumps of this process for stuck road tiles (_stuck_dump)
_stuck_dumped = [-1e9]


def _stuck_dump(what):
    """The server process's stacks once in a while when a road tile is stuck (GitHub #1058: the hang may be here,
    before any job reaches a road process, where the road pool's watchdog and its workers' dumps see nothing); on a
    thread of its own (the dump writes a temporary file: never the event loop's wait on a slow disk)."""
    import time as _t
    now = _t.monotonic()
    if now - _stuck_dumped[0] < STUCK_DUMP_S:
        return
    _stuck_dumped[0] = now
    import stackdump
    import threading as _th
    _th.Thread(target=stackdump.dump, args=(what,), name="stuck dump", daemon=True).start()


class GeoTracker:
    """Per connection: the road geotiles the mod has. Content is sent once for the connection (kept by the mod across
    anchors, sent: its keys), skins per anchor (skins), exact variants per anchor (shown: the variant's anchor per
    part the mod shows; none: its base shape). build(aid, gx, gy, content, skin, exact) runs in a worker and returns
    blockworker.roads_geo's result."""

    geo = True

    def __init__(self):
        self.aid = None
        self.frame = None
        self.frames = {}        # anchor id -> its frame, for the error of a visible exact variant
        self.sent = set()       # (gx, gy) whose content the mod has
        self.info = {}          # (gx, gy) -> its content's {"h", "parts": {what: {pivot, relief, col}}}
        self.skins = set()      # (gx, gy) with self.aid's skin sent
        self.shown = {}         # (gx, gy) -> {what: anchor id of the exact variant the mod shows}
        self.need = {}          # ((gx, gy), aid) -> {what: pivot} its exact variants due (exact_need, cached)
        self.building = set()
        self.pool = None
        self.futs = {}
        self.retry = {}
        self.fails = {}
        self.started = {}
        self.stuck_said = set()
        self.car = set()
        self.empty = set()      # (anchor tiles' interface: progress)
        self.stats = {"content": 0, "skins": 0, "exact": 0, "exact_base": 0, "anchors": 0,
                      "content_cpu": 0.0, "skin_cpu": 0.0, "redo": 0, "redo_same": 0}
        self.closed = False
        self.redo = set()       # (gx, gy) sent, to be asked for again (redo_all): sent again only where they changed
        self.swap, self.swap_held, self.swap_staged = None, {}, 0      # (swap_begin)
        self.swap_versions = {}
        self.swap_prior = {}
        self.swap_legacy = []
        self.swap_required = set()
        self.swap_sealed = False
        self.deck_follow = {}
        self.skin_h = {}        # (gx, gy) -> the digest of the skin sent (blockworker._geo_skin's "h")
        self.skin_gen = 0       # (reskin) bumped when every skin is due again: a skin started before is not counted
        self.reskinning = set()     # (gx, gy) whose skin reskin asked for again: done for progress() meanwhile

    def reskin(self, keys=None):
        """The skins' inputs changed, not the content (earthd Server.snow_roads_changed: the road skins' winter part):
        every skin sent is built and sent again, nearest first as any tile; the content (buildings, bridges, props,
        season-free) stays as the mod has it, and the mod swaps a skin in place, its old parts kept until the new ones
        are made (roads.lua onSkin). Before (2026-11-28, Baltimore) a new tracker sent every tile's content again and
        dropped the builds running. A skin building now (made with the old inputs) is sent but stays due.
        keys: only those tiles (the local road state, roadstate.py: the tiles whose own state changed; a skin of
        another tile building now is counted as ever)."""
        if self.swap_sealed:
            if keys is None:
                self.swap_deferred = None
            elif self.swap_deferred is not None:
                self.swap_deferred.update(keys)
            return
        if keys is None:
            self.reskinning |= self.skins
            self.skins = set()
            self.skin_gen += 1
            return
        due = (self.skins | self.building | self.reskinning) & set(keys)
        if not due:
            return
        self.reskinning |= self.skins & due
        self.skins -= due
        gens = self.__dict__.setdefault("tile_gen", {})
        for k in due:
            gens[k] = gens.get(k, 0) + 1

    def redo_all(self):
        """Every geotile sent is asked for again, content and skin (earthd Connection.stale_swap: they were an
        older version's): nearest first as any tile; the content or skin that comes back the same is not sent."""
        self.redo = set(self.sent)
        self.retry = {}

    def swap_begin(self, token, local=False):
        """A generation swap runs (earthd Connection.stale_swap): until swap_end every skin sent carries "swap": token
        (the mod stages it hidden and commits them all with the terrain: roads.lua swapCommit), and the content of
        a tile the mod already has is held back (sent after the commit: a tile's content is replaced as one)."""
        self.swap, self.swap_held, self.swap_staged = token, {}, 0
        self.swap_required = set(self.sent) if local else set()
        self.swap_versions.clear()
        self.swap_prior.clear()
        self.swap_legacy.clear()

    def skin_version(self, key):
        return (self.skin_gen, getattr(self, "tile_gen", {}).get(key, 0))

    def swap_ready(self):
        return not (self.redo or self.building) and all(
            key in self.skins and self.swap_versions.get(key, (None,))[0] == self.skin_version(key)
            for key in self.swap_required)

    def seal_swap(self):
        # No starts between the final count and the client acknowledgement.
        self.swap_sealed = True
        self.swap_deferred = set()

    def swap_end(self, ok):
        """The swap is over: committed (ok: the held content sent now) or given up (dropped; the tiles are asked for
        again by the next redo). -> the content messages sent."""
        held, self.swap, self.swap_held = self.swap_held, None, {}
        versions, self.swap_versions = self.swap_versions, {}
        prior, self.swap_prior = self.swap_prior, {}
        legacy, self.swap_legacy = self.swap_legacy, []
        self.swap_required.clear()
        deferred = self.swap_deferred if self.swap_sealed else set()
        self.swap_sealed = False
        if not ok:
            # The client discarded the held content. Compare the next redo against
            # the content and exact deck it actually retained.
            for key, (aid, info, shown, need, follow) in prior.items():
                for table, item, old in ((self.info, key, info), (self.shown, key, shown),
                                         (self.need, (key, aid), need), (self.deck_follow, key, follow)):
                    if old is None:
                        table.pop(item, None)
                    else:
                        table[item] = old
            self.skins.difference_update(versions)
            self.reskin(deferred)
            return 0
        for conn, message in legacy:
            conn.send(message() if callable(message) else message)
        for key, (conn, content, pool, files) in held.items():
            if pool is not None:
                slots = pool(conn, files)
                if slots:
                    content["slots"] = slots
            conn.send(content)
            version, message = versions.get(key, (None, None))
            if key in self.skins and version == self.skin_version(key):
                conn.send(message())
        self.reskin(deferred)
        return len(held) + sum(1 for _, message in legacy if not callable(message))

    def close(self):
        """No more tiles from this tracker (Tracker.close: a running build's result is not sent)."""
        self.closed = True
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)

    def progress(self, near_m=None):
        """(done, wanted) of the tiles round the car: done = content and this anchor's skin sent, or waiting for a
        retry. near_m: only those within it of the car (the catch-up boost: the ground under the car, not SEND_M's
        far edge, where a tile is always on its way while driving)."""
        fast.require(551, "tracker_progress")
        # (a skin reskin asked for again counts as there: the mod shows the old one until it comes; no catch-up boost
        # or loading line for a winter look change)
        skins = self.skins | self.reskinning if self.reskinning else self.skins
        return fast._ef.tracker_progress(self.car, self.sent, None, self.retry, skins,
                                         getattr(self, "car_m", None), near_m)

    def ready_tiles(self, frame, x, y, r):
        """The anchor road tiles (tx, ty) within r of (x, y) (tiles_near) whose road geotiles are all with the mod
        (content and this anchor's skin, or waiting for a retry): their highway and speed signs may come (signstream).
        Before (2026-10-29) the signs waited until every road geotile round the car was in, which while driving it
        seldom was: signs came only once the car slowed down or stopped, one tile at a time, right next to it."""
        fast.require(551, "road_ready")
        held = self.reskinning
        if not held:
            return fast._ef.road_ready(self, frame, (x, y), r, TILE)
        skins = self.skins                  # (a skin reskin asked for again: the mod has its old one, still ready)
        self.skins = skins | held
        try:
            return fast._ef.road_ready(self, frame, (x, y), r, TILE)
        finally:
            self.skins = skins

    def again(self, keys):
        """The sent geotiles among keys built again (content and this anchor's skin) at the next pose and sent again
        (no roads_drop: the mod replaces a geotile whose content hash changed, roads.lua onGeoTile; earthd
        Server.osm_fuel_want: a cell's OpenStreetMap fuel stations came after them)."""
        for k in set(keys) & self.sent:
            self.sent.discard(k)
            self.skins.discard(k)
            self.need = {nk: v for nk, v in self.need.items() if nk[0] != k}

    def exact_need(self, key, aid=None, frame=None):
        """({what: {pivot}} of tile key's parts whose exact variant for the anchor must be made, [what] of those
        whose base shape is exact enough again while the mod shows a variant)."""
        aid = self.aid if aid is None else aid
        frame = self.frame if frame is None else frame
        import geotiles
        fast.require(551, "road_exact")
        return fast._ef.road_exact(self, key, aid, frame, geotiles.Z, EXACT_TOL_COL_M, EXACT_TOL_M)

    def unwanted(self, key, now=None):
        """May queued job key be dropped (Server.geo_unwanted)? While the car's time-to-reach tree leads the order
        (the last pose's), a tile no pose has wanted for reach.UNWANTED_GRACE_S (an exit passed, a turn not taken:
        off the tree and out of SEND_M round the car, the camera and other cars) that is not right by the car."""
        import geotiles
        import reach
        fast.require(551, "road_unwanted")
        return fast._ef.road_unwanted(self, key, time.monotonic() if now is None else now,
                                      reach.UNWANTED_GRACE_S, SEND_M + TILE, geotiles.Z)

    def on_pose(self, conn, aid, x, y, loop, build, vel=(0.0, 0.0), ground_busy=False, view=None, foci=(),
                frame=None, tree=None):
        """tree: the car's time-to-reach tree (reach.Tree; None: the straight corridor and distance order): the tiles
        along the roads it is likely to take wanted ahead, all of them built in the order of their time to reach."""
        import geotiles
        if frame is None or self.swap_sealed:
            return
        if aid != self.aid:
            for f in self.futs.values():
                f.cancel()
            self.aid, self.frame, self.building, self.futs = aid, frame, set(), {}
            self.frames[aid] = frame
            while len(self.frames) > 4:
                old = min(a for a in self.frames if a != aid)
                del self.frames[old]
            self.skins, self.retry, self.fails, self.started, self.stuck_said = set(), {}, {}, {}, set()
            self.need = {}
            self.__dict__.pop("tile_gen", None)
            self.reskinning = set()
            self.deck_follow.clear()
            self.stats["anchors"] += 1
        if self.pool is None:
            from runtimeprofiler import TileJobs
            self.pool = TileJobs(BUILD_PER_POSE, "roads-geo")
        self.clock = getattr(loop, "now", None) or time.monotonic
        now = self.clock()

        def start(k, content, skin, make):
            tile_build = build
            if getattr(getattr(conn, "s", None), "roadstate", None) is not None:
                tile_build = functools.partial(build, local_skin=getattr(conn, "road_patch", False),
                                               deck_follow=self.deck_follow.get(k))
            self.building.add(k)
            self.started[k] = now
            # (the content's and the skin's files read in the worker, not on the event loop)
            job = functools.partial(staging.build_inline_paths, tile_build,
                                    getattr(getattr(conn, "s", None), "out_dir", None), _geo_inline_paths)
            if hasattr(getattr(conn, "s", None), "matslots"):
                job = functools.partial(staging.prepare_shapes, conn.s, "roads", True, aid, k, job)
            fut = self.futs[k] = loop.run_in_executor(self.pool, job, aid, k[0], k[1], content, skin, make)
            g0 = self.skin_gen if not getattr(self, "tile_gen", None) else (self.skin_gen, self.tile_gen.get(k, 0))
            fut.add_done_callback(lambda f, kk=k, a=aid, c=content, sk=skin, m=make, g=g0:
                                  self._built(conn, a, kk, f, c, sk, m, g))

        def stuck():
            for k in list(self.building):    # (a snapshot: a tile's done callback or a start can change it meanwhile)
                t0 = self.started.get(k)
                if t0 is not None and now - t0 > TILE_STUCK_S and k not in self.stuck_said:
                    self.stuck_said.add(k)
                    log.warning("road geotile %s of anchor %d: not ready after %.0f s (%d in flight, %d sent): "
                                "a first visit on a slow or busy machine can take this long; a road process that hangs is restarted by itself after a few minutes (clearing the cache does not help)", k, aid, now - t0, len(self.building), len(self.sent))
                    _stuck_dump(f"road geotile {k} of anchor {aid} not ready after {now - t0:.0f} s")

        def drop_tile(k):
            self.swap_required.discard(k)
            self.swap_versions.pop(k, None)
            self.swap_prior.pop(k, None)
            if self.swap is not None:
                self.swap_held.pop(k, None)
            self.sent.discard(k)
            self.skins.discard(k)
            if hasattr(self, "tile_gen"):
                self.tile_gen.pop(k, None)
            self.skin_h.pop(k, None)
            self.deck_follow.pop(k, None)
            self.reskinning.discard(k)
            self.redo.discard(k)
            self.info.pop(k, None)
            self.shown.pop(k, None)
            self.need = {nk: v for nk, v in self.need.items() if nk[0] != k}
            conn.send({"type": "roads_drop", "anchorId": aid, "key": geotiles.key(*k)})
            gone = getattr(getattr(conn, "s", None), "geo_dropped", None)
            if callable(gone):              # (its session files: deleted once no game has it, GitHub #599)
                gone("roads", k, geotiles.key(*k))

        fast.require(588, "road_geo")
        velocity = (float(vel[0]), float(vel[1])) if vel else (0., 0.)
        fast._ef.road_geo(self, conn, aid, frame, (x, y), velocity, tuple(view) if view else None, foci, tree,
                          ground_busy, now, start, stuck, drop_tile)

    def _built(self, conn, aid, key, fut, content, skin, make, gen=None):
        import geotiles
        if self.futs.get(key) is fut:
            self.building.discard(key)
            self.futs.pop(key, None)
            t0 = self.started.pop(key, None)
            if t0 is not None and fut.done() and not fut.cancelled() and fut.exception() is None \
                    and _unwrap(fut.result()) is not None:
                # (the order's build time, queue included: reach.order_key)
                took = getattr(self, "clock", time.monotonic)() - t0
                old = getattr(self, "build_s", None)
                self.build_s = took if old is None else 0.8 * old + 0.2 * took
        if self.closed or fut.cancelled():
            return
        try:
            res = fut.result()
        except Exception as e:
            kind = f"{type(e).__name__}: {e}"[:200]
            fails = self.fails[key] = self.fails.get(key, 0) + 1
            if kind not in _FAILS_SEEN and not isinstance(e, (OSError, TimeoutError)):
                _FAILS_SEEN.add(kind)
                log.warning("road geotile %s failed: %s", key, kind, exc_info=e)
            elif fails == TILE_FAILS_WARN:
                log.warning("road geotile %s: %d builds failed in a row, the last: %s", key, fails, kind)
            else:
                log.debug("road geotile %s: %s: %s", key, type(e).__name__, e)
            if aid == self.aid:
                self.retry[key] = time.monotonic() + TILE_RETRY_S
            return
        pre = res if isinstance(res, staging.Inlined) else None
        if pre is not None:
            res = pre.res
        if res is None:
            self.retry[key] = time.monotonic() + TILE_RETRY_S
            return
        self.fails.pop(key, None)
        gkey = geotiles.key(*key)
        s = getattr(conn, "s", None)
        out_dir = getattr(s, "out_dir", None)
        pool = pre.pool if pre and pre.prepared is not None else getattr(s, "pool_shapes", None)
        tm = res.get("time") or {}
        self.stats["content_cpu"] += float(tm.get("content_cpu", 0.0))
        self.stats["skin_cpu"] += float(tm.get("skin_cpu", 0.0))
        c = res.get("content")
        ex = (res.get("exact") or {}) if aid == self.aid else {}
        again = key in self.redo and not res.get("stale")
        if again and c is not None:
            self.redo.discard(key)
            self.stats["redo"] += 1
            h0 = (self.info.get(key) or {}).get("h")
            if h0 is not None and h0 == (c[2] or {}).get("h") and key in self.sent:
                # (the same content as the one the mod has: nothing sent, its exact variants stand)
                self.stats["redo_same"] += 1
                c, ex = None, {}
        local_swap = self.swap is not None and getattr(conn, "road_patch", False)
        held_content = self.swap is not None and again and c is not None
        if c is not None:
            path, n, info = c[0], c[1], c[2]
            if held_content and local_swap and key not in self.swap_prior:
                self.swap_prior[key] = (aid, self.info.get(key), self.shown.get(key),
                                        self.need.get((key, aid)), self.deck_follow.get(key))
            self.sent.add(key)
            self.info[key] = info
            self.shown.pop(key, None)
            self.stats["content"] += 1
            m = {"type": "roads_tile", "anchorId": aid, "key": gkey, "path": path, "n": n,
                 "frame": list(geotiles.centre(*key)), "h": info.get("h")}
            data = staging.inline_from(pre, out_dir, path)
            if data is not None:
                m["data"] = data
            if ex:                      # (the parts this anchor needs exact: the mod loads those, not the base)
                m["exact"] = dict(ex)
            files = {}
            if pool is not None:
                import blockworker
                names = blockworker.geo_names(gkey)
                files = {w: n_ for w, n_ in names.items() if w not in ("json", "inputs") and w not in ex}
                files.update({f"x:{w}": os.path.basename(p) for w, p in ex.items()})
            if held_content and local_swap:
                # A staged result owns the reservations until the content is sent.
                self.swap_held[key] = (conn, m, pool, files)
            else:
                if pool is not None:
                    slots = pool(conn, files)
                    if slots:
                        m["slots"] = slots
                if held_content:
                    self.swap_legacy.append((conn, m))
                else:
                    conn.send(m)
        if aid != self.aid:             # (an old anchor's skin and variants: the new anchor's come on their own)
            return
        if "deck_follow" in res or (c is not None and "deck" not in ex):
            if res.get("deck_follow"):
                self.deck_follow[key] = res["deck_follow"]
            else:
                self.deck_follow.pop(key, None)
        sk = sk0 = res.get("skin")
        # Drop only the obsolete local skin. The same job's content and exact
        # variants remain valid. A held swap must not replay the obsolete skin.
        tile_gen = getattr(self, "tile_gen", {}).get(key, 0)
        if local_swap and skin:
            self.swap_required.add(key)
        global_gen = gen[0] if isinstance(gen, tuple) else gen
        if gen is not None and (tile_gen != (gen[1] if isinstance(gen, tuple) else 0)
                                or (getattr(s, "roadstate", None) is not None and global_gen != self.skin_gen)):
            sk = sk0 = None
        if local_swap and skin and sk is None:
            self.skins.discard(key)
            self.swap_versions.pop(key, None)
        if skin and sk is not None:
            h1 = (sk[1] or {}).get("h") if len(sk) > 1 else None
            if again and not local_swap and h1 is not None and self.skin_h.get(key) == h1 and key in self.skins:
                sk = None               # (the same skin as the one the mod has)
            else:
                self.skin_h[key] = h1

        def skin_msg(path, token=None):
            m = {"type": "roads_skin", "anchorId": aid, "key": gkey, "path": path}
            if token is not None:       # (staged by the mod, committed with the swap's terrain)
                m["swap"] = token
            data = staging.inline_from(pre, out_dir, path)
            if data is not None:
                m["data"] = data
            if pool is not None:
                import blockworker
                names = (sk0[1] or {}).get("names") or blockworker.geo_names(gkey, aid)
                slots = pool(conn, {w: n_ for w, n_ in names.items() if w != "json"})
                if slots:
                    m["slots"] = slots
            return m
        if skin and sk is not None:
            if gen is None or (gen[0] if isinstance(gen, tuple) else gen) == getattr(self, "skin_gen", 0):
                self.skins.add(key)         # (else started before a reskin: made with the old inputs, still due)
                getattr(self, "reskinning", set()).discard(key)
            self.stats["skins"] += 1
            if self.swap is not None:
                self.swap_staged += 1
            conn.send(skin_msg(sk[0], self.swap))
        if held_content and not local_swap and skin and sk0 is not None:
            self.swap_legacy.append((conn, lambda path=sk0[0]: skin_msg(path)))
        if local_swap and skin and sk0 is not None:
            # (the mod makes a tile anew for new content, its skin gone with the old one, roads.lua onGeoTile: this
            # version's skin again right after the held content; the same skin the swap committed, or the one the mod
            # had)
            self.swap_versions[key] = (self.skin_version(key), lambda path=sk0[0]: skin_msg(path))
        for w in ex:
            self.shown.setdefault(key, {})[w] = aid
        self.stats["exact"] += len(ex)
        if c is not None:               # (what is left due: none, with "auto")
            mk, _base = self.exact_need(key)
            self.need[(key, aid)] = mk
        elif ex:
            m = {"type": "roads_exact", "anchorId": aid, "key": gkey, "parts": dict(ex)}
            if pool is not None:
                slots = pool(conn, {w: os.path.basename(p) for w, p in ex.items()})
                if slots:
                    m["slots"] = slots
            conn.send(m)
        if make and c is None:
            self.need[(key, aid)] = {w: v for w, v in (self.need.get((key, aid)) or {}).items() if w not in ex}


def _geo_inline_paths(res):
    """The session files a road geotile build made that go inside their messages: its content's and its skin's."""
    if not isinstance(res, dict):
        return []
    c, sk = res.get("content"), res.get("skin")
    return [c[0] if c else None, sk[0] if sk else None]


def _unwrap(res):
    return res.res if isinstance(res, staging.Inlined) else res


def geo_exact_auto(tile_frame, frame, parts):
    """{what: {pivot}} of a fresh content's parts (parts: {what: {pivot, relief, col}}) whose base shape placed rigidly
    in frame's world would be off by more than their tolerance (EXACT_TOL_COL_M colliding, EXACT_TOL_M else), and
    every part marked "ho" (BNE_ROADSYS=structures: the deck, rebuilt round its ends on the anchor's lattice)."""
    import geotiles
    out = {}
    for what, part in (parts or {}).items():
        piv = float(part.get("pivot", 0.0))
        if part.get("ho"):          # (BNE_ROADSYS=structures: a deck handing over to the anchor's own lattice, always)
            out[what] = {"pivot": piv}
            continue
        _r, _t, c = geotiles.placement(tile_frame, frame, (0.0, 0.0, piv))
        tol = EXACT_TOL_COL_M if part.get("col") else EXACT_TOL_M
        if float(part.get("relief", 0.0)) * float(dnp.hypot(c[0], c[1])) > tol:
            out[what] = {"pivot": piv}
    return out


def shape_files(aid, tx, ty):
    """The shape files write_tile may write for a tile, by the field naming them in the tile ({what: file name})."""
    out = {"road": f"road_{aid}_{tx}_{ty}.cdae", "deck": f"deck_{aid}_{tx}_{ty}.cdae",
           "walk": f"walks_{aid}_{tx}_{ty}.cdae", "walkcol": f"walkcol_{aid}_{tx}_{ty}.cdae",
           "bldcol": f"bldcol_{aid}_{tx}_{ty}.cdae", "wire": f"wire_{aid}_{tx}_{ty}.cdae",
           "bld": f"bld_{aid}_{tx}_{ty}.cdae", "tunnel": f"tunnel_{aid}_{tx}_{ty}.cdae",
           "rail": f"rail_{aid}_{tx}_{ty}.cdae", "signs": f"signs_{aid}_{tx}_{ty}.cdae", "railcol": f"railcol_{aid}_{tx}_{ty}.cdae",
           "barrier": f"barrier_{aid}_{tx}_{ty}.cdae", "buscol": f"buscol_{aid}_{tx}_{ty}.cdae"}
    for k in range(2, BLD_PARTS_MAX + 1):
        out[f"bld{k}"] = f"bld_{aid}_{tx}_{ty}_{k}.cdae"
    for k in range(2, RAIL_PARTS_MAX + 1):
        out[f"rail{k}"] = f"rail_{aid}_{tx}_{ty}_{k}.cdae"
        out[f"railcol{k}"] = f"railcol_{aid}_{tx}_{ty}_{k}.cdae"
    import cliffsettings
    if cliffsettings.SETTINGS.enabled:      # (PR #1412's cliffs, BNE_CLIFFS: no extra names, no staging stat, when off)
        import cliffscene
        out.update(cliffscene.shape_files(aid, tx, ty))
    return out


# Sound spaces (the mod's ambience.lua makes them SFXSpaces: the stock maps' tunnel reverb in a tube, the one under a
# bridge below its deck): kinds, and how far a bridge's space reaches under the deck's surface
SOUND_TUNNEL, SOUND_BRIDGE, SOUND_TUNNEL_OPEN, SOUND_GARAGE, SOUND_PORTAL = 0, 1, 2, 3, 4
SOUND_REFINERY = (5, 6, 7)      # points: West Coast USA's refinery tower engines, large, small (industry.py)
SOUND_POWER_PLANT = 8           # points: West Coast USA's power plant sound (industry.py), played quieter by the mod
SOUND_UNDER_M = 25.0
# a closed tunnel's mouths: the stock portal snapshot event this far inside each (recorded 2026-10-26: the outside cut
# off within ~10 m of it, 7 dB down at 20 m, untouched from 40 m: a ~25 m fade outside the portal, both ways), its
# position SOUND_PORTAL_UP over the floor (a row [kind, x, y, z, 0, 0, 0, yaw (into the tube)])
SOUND_PORTAL_IN_M = 10.0
SOUND_PORTAL_UP = 2.0
# a low arch, or a tube shorter than this, has the open tunnel's (the outside heard, muffled ~5 dB) instead of the
# closed one's (the outside cut off): recorded 2026-10-26
SOUND_SHORT_TUNNEL_M = 120.0
SOUND_BOX_M, SOUND_TURN, SOUND_DZ_M, SOUND_EXTEND_M = 60.0, math.radians(10.0), 1.0, 1.0


def _along(line, dist):
    """The point dist along polyline line (k, 3) from its start (its end if shorter)."""
    seg = dnp.hypot(*np.diff(line[:, :2], axis=0).T)
    for i, L in enumerate(seg):
        if dist <= L and L > 0:
            return line[i] + (line[i + 1] - line[i]) * (dist / L)
        dist -= L
    return line[-1]


def sound_boxes(chunks):
    """The sound spaces of a tile's chunks: along every tunnel tube (its floor to its vault) and under every bridge
    deck (from its slab down SOUND_UNDER_M), as earthfast.sound_boxes rows [kind, x, y, z, length, width, height, yaw]
    rounded, one flat list; first a closed tunnel's portal points (SOUND_PORTAL) at its mouths."""
    import fast
    import roadmesh
    lines, out = [], []
    for c in chunks:
        if c.get("tunnel") and not c.get("no_tube"):
            h = float(c.get("tunnel_h") or roadmesh.TUNNEL_H)
            short = h < roadmesh.TUNNEL_H - 0.01 or float(c.get("tunnel_len") or 1e9) < SOUND_SHORT_TUNNEL_M
            lines.append((SOUND_TUNNEL_OPEN if short else SOUND_TUNNEL, c["n"],
                          float(c["w"]) + 2 * roadmesh.TUNNEL_SHOULDER, 0.5, h + 0.5))
            n = np.asarray(c["n"], np.float64)[:, :3]
            for end, line in ((0, n), (1, n[::-1])):
                if not short and (c.get("portal") or (False, False))[end] and len(line) >= 2:
                    p = _along(line, SOUND_PORTAL_IN_M)
                    d = line[1, :2] - line[0, :2]
                    out += [float(SOUND_PORTAL), round(float(p[0]), 2), round(float(p[1]), 2),
                            round(float(p[2]) + SOUND_PORTAL_UP, 2), 0.0, 0.0, 0.0,
                            round(dmath.atan2(float(d[1]), float(d[0])), 4)]
        elif c.get("deck") and not c.get("tunnel"):
            lines.append((SOUND_BRIDGE, c["n"], float(c["w"]), SOUND_UNDER_M, -roadmesh.DECK_DEPTH))
    if not lines:
        return out
    fast.require(78, "sound_boxes")
    pts = np.ascontiguousarray(np.concatenate([np.asarray(n, np.float64)[:, :3] for _, n, _, _, _ in lines]))
    off = np.cumsum([0] + [len(n) for _, n, _, _, _ in lines]).astype(np.int64)
    col = lambda k: np.ascontiguousarray([ln[k] for ln in lines], np.float64)     # noqa: E731
    rows = fast._ef.sound_boxes(pts, off, col(0), col(2), col(3), col(4), SOUND_BOX_M, SOUND_TURN, SOUND_DZ_M,
                                SOUND_EXTEND_M)
    rows[:, 1:7] = np.round(rows[:, 1:7], 2)
    rows[:, 7] = np.round(rows[:, 7], 4)
    return out + rows.ravel().tolist()


def write_tile(out_dir, vfs_dir, aid, tx, ty, chunks, walks=None, road_mesh=None, deck_mesh=None, bld=None,
               props=None, wires=None, park=None, tunnel_mesh=None, fuel=None,
               rail_mesh=None, garage_sound=(), wells=(), guardrail_rows=None, custom_entries=None, decals=True,
               bld_none=False, barrier_mesh=None, barrier_chunks=(), turbines=(), signs=None, towns=None,
               walk_ground=None, speed_traps=(), bus_col=None, cliff_mesh=None):
    """Write a tile's chunks (atomically), its sidewalk mesh (walks: build_tile's runs, if any:
    `walks_<a>_<tx>_<ty>.cdae`, announced in the tile as "walk": {shape, pos}) and its road mesh
    (road_mesh: roadmesh.build's result: `road_<a>_<tx>_<ty>.cdae`, "road": {shape, pos}; the mod then
    shows it instead of a DecalRoad per chunk) and its bridge decks (deck_mesh: roadmesh.deck's result:
    `deck_<a>_<tx>_<ty>.cdae`, "deck": {shape, pos}, colliding); returns (vfs path, number of chunks). bld_none: the
    buildings are on and the tile has none ("bldNone": the mod hides its far building tile, which has every outline;
    a gas station's canopy outlines are left out of the tile's buildings only, the user, 2026-10-29: "the third
    canopy is a building"; an anchor tile's: a geotile's far tile hides on its parts, roads.lua nearShowsBuildings).
    towns: the town signs' faces its props use ({group: {shape, texture, material}}: townsigns.write_face's, "townsigns"; the mod makes their
    materials before the props)."""
    import roadmesh
    import sidewalks
    name = f"roads_{aid}_{tx}_{ty}.json"
    path = os.path.join(out_dir, name)
    # (from PR #41, Madderose) with a road mesh the mod makes no DecalRoads: their chunks were ~36 % of the file it
    # parses on its main thread
    data = {"v": VERSION, "chunks": [] if road_mesh is not None or not decals else
            [{k: v for k, v in c.items() if k != "waterguard"} for c in chunks
             if not c.get("tube_only") and not c.get("wear")]}     # (road wear: a mesh's only, roadwear.py)
    if cliff_mesh is not None:
        import cliffscene
        x0, y0, _, _ = tile_bbox(tx, ty)
        cliffscene.write(data, out_dir, vfs_dir, aid, tx, ty, (x0, y0, 0.0), cliff_mesh)
    guards = {c["waterguard"]["id"]: c["waterguard"] for c in chunks if c.get("waterguard")}
    if guards:
        data["waterguard"] = [guards[k] for k in sorted(guards)]
    sound = sound_boxes(chunks) + list(garage_sound)      # (garage_sound: buildings.garage_sound_boxes)
    if sound:
        data["sound"] = sound
    if wells:                                               # oil wells' pump jacks (oilwells.tile_wells)
        data["wells"] = list(wells)
    if turbines:                                            # mapped OSM wind turbines (near collision owners)
        data["turbines"] = list(turbines)
    if speed_traps:
        data["speedTraps"] = speed_traps
    if road_mesh is not None:
        x0, y0, _, _ = tile_bbox(tx, ty)
        shape = f"road_{aid}_{tx}_{ty}.cdae"
        roadmesh.write(os.path.join(out_dir, shape), road_mesh)
        data["road"] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
    if deck_mesh is not None:
        x0, y0, _, _ = tile_bbox(tx, ty)
        shape = f"deck_{aid}_{tx}_{ty}.cdae"
        roadmesh.write(os.path.join(out_dir, shape), deck_mesh, collider=True)
        data["deck"] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
    if tunnel_mesh is not None:     # roadmesh.tunnel: the tubes and portals (colliding)
        x0, y0, _, _ = tile_bbox(tx, ty)
        shape = f"tunnel_{aid}_{tx}_{ty}.cdae"
        roadmesh.write(os.path.join(out_dir, shape), tunnel_mesh, close="under", collider=True)
        data["tunnel"] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
    if guardrail_rows:              # mapped guard rails and the median barriers (guardrails / medians): Forest rows
        import guardrails
        data["guardrails"] = {"items": guardrail_rows, "groups": list(guardrails.groups_for(guardrail_rows))}
    if rail_mesh is not None:       # railways.tile_mesh: ballast, sleepers and rails
        import cdae
        import railways
        x0, y0, _, _ = tile_bbox(tx, ty)
        for k, part in enumerate(railways.split_mesh(railways.render_mesh(rail_mesh), parts_max=RAIL_PARTS_MAX)):
            what = "rail" if k == 0 else f"rail{k + 1}"
            shape = shape_files(aid, tx, ty)[what]
            roadmesh.write(os.path.join(out_dir, shape), part)
            data[what] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
        col = railways.collision_mesh(rail_mesh)
        for k, part in enumerate(railways.split_mesh(col, parts_max=RAIL_PARTS_MAX)):
            # the lean physics-only meshes (the mod then only draws "rail"): the bed and decks
            what = "railcol" if k == 0 else f"railcol{k + 1}"
            shape = shape_files(aid, tx, ty)[what]
            cdae.write(os.path.join(out_dir, shape), part[0], part[1], uvs=part[2], material=part[3],
                       tri_materials=part[4], collision_only=True)
            data[what] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
    if signs:
        x0, y0, _, _ = tile_bbox(tx, ty)
        shape = f"signs_{aid}_{tx}_{ty}.cdae"
        signs[0][0].write(os.path.join(out_dir, shape))
        data["signs"] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
        data["regionalSigns"] = signs[0][1]
    if walks:
        x0, y0, _, _ = tile_bbox(tx, ty)
        b = sidewalks.Builder((x0, y0, 0.0), collision=True, ground=walk_ground)
        for wk in walks:
            b.add_walk(wk, SIDEWALK["w"])
        if not b.empty():
            shape = f"walks_{aid}_{tx}_{ty}.cdae"
            b.write(os.path.join(out_dir, shape))
            data["walk"] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
            if sidewalks.V2 and np.any(b.arrays()[3] == sidewalks.BRICK):
                data["walk"]["townBrick"] = True
            shape = f"walkcol_{aid}_{tx}_{ty}.cdae"     # the lean physics-only mesh (the drawn one then only renders)
            b.write_collision(os.path.join(out_dir, shape))
            data["walkcol"] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
    boxes = collider_boxes(walks if data.get("walk") else None, chunks if data.get("deck") else None)
    if barrier_mesh is not None:
        import medianbarriers
        x0, y0, _, _ = tile_bbox(tx, ty)
        shape = shape_files(aid, tx, ty)["barrier"]
        roadmesh.write(os.path.join(out_dir, shape), barrier_mesh, collider=True)
        data["barrier"] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
        boxes["barrier"] = medianbarriers.collider_boxes(barrier_chunks)
    if bus_col is not None and bus_col[0] is not None:     # the bus stations' lean collision (busstationmesh.collision)
        import cdae
        x0, y0, _, _ = tile_bbox(tx, ty)
        V, T, UV, mats, idx = bus_col[0][:5]
        shape = shape_files(aid, tx, ty)["buscol"]
        cdae.write(os.path.join(out_dir, shape), np.asarray(V, np.float64), np.asarray(T, np.int64),
                   uvs=np.asarray(UV, np.float64), material=list(mats), tri_materials=np.asarray(idx, np.int64),
                   collision_only=True)
        data["buscol"] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
        boxes["buscol"] = bus_col[1]
    if "walk" in boxes and data.get("walkcol"):
        boxes["walkcol"] = boxes["walk"]
    if bld is None and bld_none:
        data["bldNone"] = True
    if bld is not None:             # buildings.road_tile: the tile's buildings, colliding ("bld")
        import buildings
        x0, y0, _, _ = tile_bbox(tx, ty)
        meshes = bld[0] if isinstance(bld[0], list) else [bld[0]]
        for k, mesh in enumerate(meshes[:BLD_PARTS_MAX]):   # under the engine's 16-bit index limit each
            what = "bld" if k == 0 else f"bld{k + 1}"
            shape = f"bld_{aid}_{tx}_{ty}.cdae" if k == 0 else f"bld_{aid}_{tx}_{ty}_{k + 1}.cdae"
            buildings.write(os.path.join(out_dir, shape), mesh)
            data[what] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
            boxes[what] = bld[1]
        if len(bld) > 2 and bld[2] is not None:     # the lean physics-only mesh (the drawn ones then only render)
            shape = f"bldcol_{aid}_{tx}_{ty}.cdae"
            buildings.write(os.path.join(out_dir, shape), bld[2], collision_only=True)
            data["bldcol"] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
            boxes["bldcol"] = bld[1]
    if boxes:
        data["colliders"] = boxes
    if wires:                       # utility pole wires (furniture.wire_mesh), render-only
        import cdae
        import furniture
        x0, y0, _, _ = tile_bbox(tx, ty)
        import catenary
        wm = furniture.wire_mesh(wires, (x0, y0, 0.0), catenary.wire_material, catenary.wire_solid)    # (copper / bronze / steel / dark by class)
        if wm is not None:
            shape = f"wire_{aid}_{tx}_{ty}.cdae"
            cdae.write(os.path.join(out_dir, shape), wm[0], wm[1], uvs=wm[2], material=wm[3], tri_materials=wm[4],
                       object_name="wires")
            data["wire"] = {"shape": f"{vfs_dir}/{shape}", "pos": [x0, y0, 0.0]}
    if props:                       # furniture.place's rows: Forest items (trees.lua), groups by index
        groups = sorted({r[0] for r in props})
        data["props"] = {"groups": groups, "items": [[groups.index(r[0])] + r[1:] for r in props]}
        if towns:
            data["townsigns"] = {g: towns[g] for g in groups if g in towns}
    if park:                        # parking.py's spots [x, y, z, heading] for the stock parked cars (parking.lua)
        data["park"] = park
    if fuel:                        # gasstations.tile_sites' stations: pumps and refuel areas (gasstations.lua)
        data["fuel"] = fuel
    if custom_entries:              # buildings.road_tile's 3dmr.eu models (ours), [{shape, pos}]
        data["b3dmr"] = custom_entries

    tmp = staging.tmp_for(path)
    with open(tmp, "w") as f:
        f.write(json.dumps(data, separators=(",", ":")))    # json.dump to a file streams through the pure-Python encoder
    staging.replace(tmp, path)
    return f"{vfs_dir}/{name}", len(chunks)


COLLIDER_PIECE_M = 20.0     # collider_boxes: a run / deck cut into boxes this long
COLLIDER_MARGIN_M = 0.5


def collider_boxes(walks, chunks):
    """Bounds [x0, y0, z0, x1, y1, z1] (anchor frame, m) around sidewalks and decks, plus a
    horizontal outline as the seventh field for European sidewalk pieces. The mod
    does not make a colliding mesh solid while the player's vehicle is inside one of its boxes (a late
    curb or deck turning solid around a car; the intermittent NaN drives, 2026-10-13). Pure."""
    import roadmesh
    import sidewalks
    out = {}

    def add(what, pts, half_w, z_lo, z_hi):
        pts = np.asarray(pts, np.float64)
        seg = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(pts[:, :2], axis=0).T))] if len(pts) > 1 else np.zeros(1)
        cut = np.floor(seg / COLLIDER_PIECE_M).astype(int)
        for k in np.unique(cut):
            idx = np.flatnonzero(cut == k)
            sel = pts[max(idx[0] - 1, 0):idx[-1] + 1]     # the piece and the point before it
            m = half_w + COLLIDER_MARGIN_M
            out.setdefault(what, []).append([round(float(sel[:, 0].min() - m), 1), round(float(sel[:, 1].min() - m), 1),
                                             round(float(sel[:, 2].min() + z_lo), 1), round(float(sel[:, 0].max() + m), 1),
                                             round(float(sel[:, 1].max() + m), 1), round(float(sel[:, 2].max() + z_hi), 1)])

    def precise(poly, z, height):
        lo, hi = poly.min(axis=0) - .2, poly.max(axis=0) + .2
        out.setdefault("walk", []).append([*np.round([lo[0], lo[1], float(np.min(z)) - .2,
                                                      hi[0], hi[1], float(np.max(z)) + height], 3),
                                           np.round(poly, 3).ravel().tolist()])

    for wk in walks or ():
        if "town" in wk:
            pts = wk["town"]["pts"]
            add("walk", pts, .2, -.2, .25)
            continue
        if "disc" in wk:
            ring = np.asarray(wk["disc"]["ring"], np.float64)
            add("walk", ring[np.argsort(dnp.arctan2(ring[:, 1] - ring[:, 1].mean(), ring[:, 0] - ring[:, 0].mean()), kind="stable")],
                0.5, -1.0, 1.0)
            continue
        if "corner" in wk:
            c = wk["corner"]             # the curb arc and the outer corner points: one box over both
            pts = np.concatenate([np.asarray(c["arc"], np.float64), np.asarray(c["outer"], np.float64).reshape(-1, 3)])
            if wk.get("europe"):
                precise(pts[:, :2], pts[:, 2], wk.get("height", sidewalks.CURB_H) + .05)
            else:
                add("walk", pts[np.argsort(dnp.arctan2(pts[:, 1] - pts[:, 1].mean(), pts[:, 0] - pts[:, 0].mean()), kind="stable")],
                    0.5, -1.0, 1.0)
            continue
        ww = wk.get("w", SIDEWALK["w"])
        if wk.get("front_widths"):
            curb, back = sidewalks.fitted_edges(wk)
            keep = sidewalks.simplify(np.c_[curb, back], .045)
            for i, quad in enumerate(sidewalks._slab_quads(curb[keep, :2], back[keep, :2])):
                precise(quad, curb[keep[i]:keep[i + 1] + 1, 2], .4)
            continue
        curb, outv = sidewalks.run_geometry(wk["pts"], wk["side"], ww)
        if wk.get("europe"):
            top = wk.get("height", sidewalks.CURB_H) + ww * sidewalks.CROSS_SLOPE
            back = curb[:, :2] + outv * (ww + sidewalks.BACK_RUN * top)
            keep = sidewalks.simplify(np.c_[curb, back], .045)
            for k, quad in enumerate(sidewalks._slab_quads(curb[keep, :2], back[keep])):
                precise(quad, curb[keep[k]:keep[k + 1] + 1, 2], top)
            continue
        mid = curb.copy()
        mid[:, :2] = curb[:, :2] + outv * (ww / 2)
        add("walk", mid, ww / 2 + 0.5, -1.0, 1.0)
    for c in chunks or ():
        if c.get("deck") and len(c["n"]) > 1:
            add("deck", c["n"], float(c["w"]) / 2 + 1.0, -roadmesh.DECK_DEPTH - 1.0, 2.0)
    return out
