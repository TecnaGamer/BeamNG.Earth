"""Render-only dynamic-LOD tiles: the far field, and in mesh mode the near ground too
(docs/V1_2_DESIGN.md §2, §3, §6; docs/V1_3_SPEC.md §A, §B; V1_1_SPEC 2).

A quadtree in the current anchor's ENU plane. Tile (L, i, j) is 256*2^L m wide and covers
[i*S, (i+1)*S) x [j*S, (j+1)*S); its key is "L_i_j" and depends on nothing else, so a terrain
commit never re-keys a tile (v1.1 had per-block apron variants). Levels: L0 (256 m) .. L9
(131 km), and in mesh near-visual mode (v1.3 §B) also L-1 (128 m, 4 m vertex spacing) and L-2
(64 m, 2 m spacing: exactly the terrain block's physics lattice).

Selection (select()):
  - a node of level L >= 1 is refined while the player is closer than K(L) * S; in mesh mode
    a node is also refined down to L-1 within 400 m and to L-2 within 150 m of the player
    (min-level radii NEAR_RADII[32]; with 64 cells: L0 within 400 m, L-1 within 150 m, and the
    K' table, so selection stays one level coarser at the same distance);
  - hysteresis: a node refined last time stays refined until the player is (1 + h) times its
    switch distance away (h = 0.25, so the band is 25 % of the switch distance);
  - terrain mode: nodes overlapping a forced box (the committed, pending and predicted
    terrain blocks) are refined down to L0, so the 8 x 8 L0 tiles under every such block are
    always present: the mod hides the ones under the committed block and sinks the edge ring
    (§2.3). In mesh mode the server forces exact tiles along a moving car's projected path
    so sibling groups can be built and swapped before the car enters them;
  - everything intersecting the square of half-size RADIUS (80 km) around the player is kept.
The selected tiles tile the radius square exactly once.

Horizon mode (docs/V1_4_SPEC.md §3.6 "Radius", milestone M1h; earthd --horizon, off by default):
roots at HORIZON_MAX_LEVEL (L10, 262 km), a disc instead of the square (radius from the line-of-sight
horizon, HorizonGrid.radius) and, beyond HORIZON_MIN (80 km), a per-node horizon cull (Horizon): a
node whose nearest point is farther than sqrt(2R'h_eye) + sqrt(2R'zmax_node) is dropped with its
subtree (a child is never nearer nor higher than its parent, so this is the per-tile test). The
selected tiles then tile the disc minus the culled nodes exactly once.

LOD changes are grouped into swap groups (swap_groups()): connected sets of added and removed
tiles with the same footprint (a parent and its descendants), which the mod exchanges with a
vertical crossover (§2.5 C2).

Each tile is C x C cells plus a skirt on all 4 edges: a vertical curtain facing outwards,
max(2 m, 0.02 S, 2.5 err + 1 m) deep, so neighbours at different levels and tiles moving during a
crossover never show cracks. C is the layout's cell count (Layout, docs/V1_4_SPEC.md §3.1 M1):
32 (v1.3.1, FORMAT 3, 2048 + 256 tris; the default) or 64 (FORMAT 4, 8192 + 512 tris, every level
keeps its size so its vertex spacing halves, and the exact level is L-1). Vertex x, y are plane
positions; z is the ENU z of the DEM surface point under it (curvature included). Tiles of level
<= 0 use the terrain block's DEM zoom and height quantum, so their vertices (every 4th / 2nd /
every lattice sample for L0 / L-1 / L-2 with 32 cells; every 2nd / every sample for L0 / L-1 with
64) equal the terrain's samples bit for bit, except at projected detail-mode joins. There
the drawn block retains the lattice and fine tile edges follow their coarser neighbours. Cells are split along the diagonal the Torque
TerrainBlock uses for the same square (torque_split45()), so an exact-level tile (L-2 with 32
cells, L-1 with 64) in mesh mode is the TerrainBlock's surface exactly at its vertices. Per tile the builder also measures `err` (max deviation
from a 2x finer reference surface) and, for L0 in terrain mode, `sink` (how far the tile must go
down to be under the terrain block everywhere).

Colour: with imagery (v1.3), every tile has its own texture of its footprint (imagery.py) and
UV0 = (x - x0, y - y0) / S across the footprint, plus UV1 = (x - x0, y - y0) / DETAIL_M, a
world-locked detail-map coordinate (tile origins are multiples of 64 m and DETAIL_M divides 64,
so UV1 is continuous across tiles). Without imagery (--imagery off) the colour comes from one
small palette texture shared by every tile (shipped with the mod, see write_mod_assets()): u
encodes height (with water at the far left), v encodes slope. The palette is mirrored around
v = 0.5, so the result does not depend on the engine's v-flip. Below 1500 m the land colour is
the terrain material's dirt colour, blending into the height palette by 2500 m.
"""
import json
import functools
import math
import os
from dataclasses import dataclass, replace

import numpy as np
from PIL import Image

import cdae
import dae
import dem as demmod
import fast
import dmath
import dnp
import heightmap
import imagery

BASE = 256.0            # L0 tile size
MAX_LEVEL = 9           # L9 = 131 072 m
RADIUS = 80000.0
# Tile layouts by cell count (docs/V1_4_SPEC.md §3.1 M1; Layout below). Nothing reads these at call
# time through a module setting: a Layout picks its row, and the server makes one Layout.
CELL_COUNTS = (32, 64)
# K(L) for refining a node of level L >= 1; the last entry repeats for coarser levels.
# 32 (v1.3.1, §3 recommendation): K(1) = K(2) = 3, K(>=3) = 2.5. 64: K'(L) = K(L-1) / 2, so a level
# splits at the distance where the 32-cell layout split the level below it (K'(1) = 0.75: 384 m,
# the 400 m radius of L0 wins).
K_TABLE = {32: {1: 3.0, 2: 3.0, 3: 2.5}, 64: {1: 0.75, 2: 1.5, 3: 1.5, 4: 1.25}}
# Mesh mode: everything within NEAR_RADII[cells][m] of the player is level m or finer (v1.3 §B).
NEAR_RADII = {32: {-2: 150.0, -1: 400.0}, 64: {-1: 150.0, 0: 400.0}}
# Mesh near-visual mode's finest level: the one whose vertices are the far field's 2 m lattice (heightmap.FAR_SQUARE,
# every second sample of the 1 m physics block; cells * 2 m = its size): L-2 = 64 m with 32 cells, L-1 = 128 m with 64.
MESH_MIN_LEVEL = {32: -2, 64: -1}
CONTENT_FORMAT = {32: 3, 64: 4}     # the protocol's FORMAT (hello.format) of each layout
# Texture edge (px) per level from the finest level of the mode, the last value repeating. 32: the
# v1.3.1 rule (two finest levels tex_near, the rest tex_far; both 256). 64 (§3.1; P8 may change it):
# 256 to L1, 512 from L2 (keeps today's texel density at distance).
TEX_DEFAULT = {32: (256, 256, 256), 64: (256, 256, 256, 512)}
BLOCK_SIZES = tuple(int(m / heightmap.SQUARE) for m in (1024, 2048))  # terrain block samples per edge (1 km, 2 km)
# Terrain mode's block: frozen at the v1.3.1 layout's 2 km on its 256 m grid, its L0 floor's tiles aligned with the
# block's edges (a 1 km block on the 128 m grid always straddles 256 m tiles: the uncover gate closed, 2026-11-01):
# 2048 samples at 1 m
TERRAIN_BLOCK = int(2048 / heightmap.SQUARE)
# Triangles per tile shape: 8192 + 512 at 64 cells. The old 8192 was the ProceduralMesh rule;
# .cdae has no such cliff (§3.1): its limit is the engine's 16-bit vertex indices (cdae.VERTS_MAX), which the fine near
# tiles (NEAR_FINE_M, up to ~2x the grid's triangles at a cutting) keep under.
TRIS_MAX = 9000
HYSTERESIS = 0.25           # a refined node stays refined while d < (1 + h) * its switch distance
HOLD_S = 2.0                # a node changes state at most once per HOLD_S seconds (§2.4)
DETAIL_M = 2.0              # UV1 (detail map) repeat in metres; must divide 64 (see module doc)
FAR_MAX_ZOOM = 14           # DEM zoom cap for L1+ (L0 uses the heightmap's zoom)
SINK_MARGIN = 0.3           # m below the terrain everywhere for a sunk L0 tile
# Adaptive far meshes (the user, 2026-10-22: "Only use the highest resolution available when needed ... Large flat
# areas can use lower resolutions ... and far away of course uses low res"): from ADAPT_MIN_LEVEL up a tile is the
# right-triangulated irregular network of its grid (earthfast.rtin_mesh) within ADAPT_EPS of its vertex spacing of
# every grid height: flat ground a few large triangles, cliffs the whole grid. 2026-10-22, 64 cells: 75-85 % fewer
# triangles on Baltimore's and Kansas's tiles, 50-70 % at Whitney Portal, 25-35 % in Yosemite, for ~0.06 spacings
# of error (under a pixel at a level's switch distance; the grid's own sampling error is 0.3-5 spacings). Levels <= 0
# stay the 2 m lattice the roads and the terrain block meet. BNGE_FAR_ADAPT=0 turns it off.
ADAPT_MIN_LEVEL = 1
ADAPT_EPS = 0.0 if os.environ.get("BNGE_FAR_ADAPT") == "0" else 0.04
# Fine near ground (prototype, BNGE_NEAR_FINE=1; the user, 2026-10-22: "up close sharp features (like walls) more
# detailed and sharper ... instead of the mesh being forced to a grid it can be more fluid"): in mesh mode (the tiles
# drawn, the terrain block physics only) the finest near level is sampled every NEAR_FINE_M of the graded ground and
# simplified like the far tiles (rtin_mesh within NEAR_FINE_EPS of the spacing, doubled until the mesh has at most NEAR_FINE_VERTS
# vertices: the engine's 16-bit indices): a cutting's wall is a 0.5 m step instead of a 2-4 m ramp of lattice teeth,
# flat ground a few triangles. The physics stays the 2 m lattice (the walls' own colliders hold the steps).
NEAR_FINE_M = 0.5 if os.environ.get("BNGE_NEAR_FINE") == "1" else 0.0
NEAR_FINE_NEXT_M = 1.0          # ... and the level after it (L0, to ~400 m) every this
# ... and their road masks (surface.road_mask: the mod's asphalt layer) this fine, by level past the exact one: 12.5 cm
# on the 128 m tiles, 50 cm on the 256 m ones
NEAR_MASK_PX = {0: 1024, 1: 512}
NEAR_FINE_EPS = 0.1             # of the sample spacing (5 cm at 0.5 m, 10 cm at 1 m)
NEAR_FINE_VERTS = 60000
LATTICE = int(BASE / heightmap.FAR_SQUARE) + 1  # 129 far-lattice samples per L0 tile edge
PALETTE_W, PALETTE_H = 256, 32
WATER_U = 0.02
MATERIAL = "bngEarthFar_v3"     # static material shipped with the mod (§6.2)
# Terrain material's macro colour (mean of levels/beamng_earth/art/terrains/bngEarth_base_b.png).
DIRT = (0.39, 0.35, 0.27)
DIRT_UNTIL, DIRT_BLEND_TO = 1500.0, 2500.0      # m of elevation
MOD_SHAPES = ("levels", "beamng_earth", "art", "shapes", "beamngEarth")   # in mod/beamng_earth
MOD_PALETTE = "far_palette.dds"     # (a DDS the game takes as it is, never a PNG it cooks: tools/mod_textures_dds.py)
FORMATS = ("cdae", "dae")

# --- horizon mode (M1h, docs/V1_4_SPEC.md §3.6 "Radius: the real line-of-sight horizon") ---------
# Heights are above sea level (the ellipsoid: the anchor frame's h0 is 0), never above the ground
# under the player: the bulge drops a point by d²/2R' whatever the local ground.
R_EARTH = 6371000.0             # m: the sphere the sky uses too (the mod sets ScatterSky.atmoPlanetRadius)
REFRACTION_K = 0.13             # standard terrestrial refraction; the cull's effective radius is R' below.
R_REFRACTED = R_EARTH / (1.0 - REFRACTION_K)    # 7323 km. The geometry (and the sky) have no refraction,
                                                # so using R' only makes the cull generous (~7 % farther).
HORIZON_MIN = RADIUS            # the disc is never smaller than today's radius, and nothing within it is culled
HORIZON_MAX = 2600000.0         # radius cap (spec: raised from 700 km so planes see far; 2026-11-06 from 1500 km: an eye
                                # at 400 km, the ISS's height, sees 2290 km: the ground ended in a blue band short of it)
HORIZON_GRID_MAX = 1500000.0    # ... the zmax grid stays this big (nodes past it are kept, never culled: zmax inf), so a
                                # camera in space does not read the DEM's block maxima of a 5000 km square
HORIZON_MAX_LEVEL = 10          # L10 = 262 km, 4 km vertex spacing with 64 cells: a silhouette at 300+ km
# Texture px of the coarse levels in horizon mode (a 256 px L9 is 512 m/px; at 300 km one screen
# pixel is ~100 m, so the texture is never the limit); imagery.render picks the low source zoom.
HORIZON_TEX = {8: 256, 9: 256, 10: 128}
HORIZON_GRID_LEVEL = 6          # the zmax pyramid's base cell: one L6 node (16 384 m)
HORIZON_DEM_ZOOM = 6            # the coarse DEM pass (z6: ~1 km pixels at 36° N) ...
HORIZON_DEM_TILES = 64          # ... or coarser while the grid would need more DEM tiles than this
HORIZON_BLOCK = 8               # DEM pixels per block maximum (a block is ~8 km at z6)
Z_TOP = 8900.0                  # m: no terrain is higher (Everest 8849 m); sizes the grid an eye needs
VISIBLE_MARGIN = 1.10           # the mod's LevelInfo.visibleDistance = radius * this (horizon.lua)


@dataclass(frozen=True)
class Layout:
    """The tile layout of a server (docs/V1_4_SPEC.md §3.1, M1): cells per tile edge (32: v1.3.1,
    FORMAT 3; 64: FORMAT 4), the terrain block's samples per edge, the near-visual mode (mesh: tiles
    down to the exact level with the near radii; terrain: L0 floor, frozen at 32 cells) and the
    texture edge per level (from the mode's finest level, the last value repeating; None: the
    cells' default). Made once by earthd.Server and passed to select (K, radii), build_tile,
    zoom_for_level and heightmap, so nothing depends on a module setting."""
    cells: int = 32
    block: int = None               # (None: heightmap.SIZE; terrain mode: TERRAIN_BLOCK)
    mesh: bool = True
    tex: tuple = None

    def __post_init__(self):
        if self.block is None:
            object.__setattr__(self, "block", heightmap.SIZE if self.mesh else TERRAIN_BLOCK)
        if self.cells not in CELL_COUNTS:
            raise ValueError(f"cells must be one of {CELL_COUNTS}, not {self.cells!r}")
        if self.block not in BLOCK_SIZES:
            raise ValueError(f"terrain block size {self.block!r} is not supported (one of {BLOCK_SIZES})")
        if not self.mesh and (self.cells != 32 or self.block != TERRAIN_BLOCK):
            raise ValueError(f"terrain near-visual mode is frozen at its layout (32 cells, {TERRAIN_BLOCK}² block)")
        tex = TEX_DEFAULT[self.cells] if self.tex is None else tuple(int(v) for v in self.tex)
        if not tex:
            raise ValueError("no texture size")
        object.__setattr__(self, "tex", tex)

    @property
    def k_table(self):
        return K_TABLE[self.cells]

    def k(self, level):
        """K(L) of a node of level L >= 1 (the last table entry repeats)."""
        t = self.k_table
        return t[min(max(level, 1), max(t))]

    @property
    def near_radii(self):
        """The min-level radii of the mode (none in terrain mode: its floor is L0)."""
        return dict(NEAR_RADII[self.cells]) if self.mesh else {}

    @property
    def min_level(self):
        return MESH_MIN_LEVEL[self.cells] if self.mesh else 0

    @property
    def exact_level(self):
        """The level whose vertices are the physics lattice (mesh mode's finest)."""
        return MESH_MIN_LEVEL[self.cells]

    @property
    def format(self):
        return CONTENT_FORMAT[self.cells]

    @property
    def tris(self):
        """Triangles per tile: the grid plus a skirt quad per edge cell."""
        return 2 * self.cells * self.cells + 8 * self.cells

    def spacing(self, level):
        return level_size(level) / self.cells

    def dem_zoom(self, lat, level):
        return zoom_for_level(self, lat, level)

    def tex_size(self, level):
        return self.tex[min(max(level - self.min_level, 0), len(self.tex) - 1)]

    @property
    def grid(self):
        """The terrain block's centre grid (M4: 128 m for 512², 256 m for 1024²)."""
        return heightmap.grid(self.block)

    def block_at(self, cx, cy):
        """The Block of this layout's size centred at (cx, cy)."""
        return Block(cx, cy, self.block)


V131 = Layout(32)           # the v1.3.1 mesh layout (the server's default; terrain mode: mesh=False)


def k_default(level):
    """K of the v1.3.1 layout (32 cells)."""
    return V131.k(level)


def level_size(level):
    """Tile edge (m) of a level: 256 * 2^L (64 m for L-2)."""
    return BASE * 2.0 ** level


def switch_distance(level, kfun=None, radii=None, min_level=0, layout=V131):
    """Distance below which a node of `level` is refined (0: never): K(L) * S for L >= 1, and
    at least radii[m] for every allowed finer minimum level m < L. kfun / radii default to the
    layout's K table and NEAR_RADII row."""
    if level <= min_level:
        return 0.0
    d = (kfun or layout.k)(level) * level_size(level) if level >= 1 else 0.0
    for m, r in (NEAR_RADII[layout.cells] if radii is None else radii).items():
        if min_level <= m < level:
            d = max(d, r)
    return d


def torque_split45(gx, gy):
    """True where the Torque/BeamNG TerrainBlock splits square (gx, gy) (block-local indices,
    gx east, gy north from the SW corner) along the SW-NE diagonal (x - y = 0); False: along
    the SE-NW diagonal (x + y = 1).

    Torque3D TerrainFile::_buildGridMap (Engine/source/terrain/terrFile.cpp, development
    4c44642, ~line 213) sets for every level-0 (single) square
        bool shouldSplit45 = ((squareX ^ squareY) & 1) == 0;  if (i == 0) split45 = shouldSplit45;
    TerrainBlock::getHeight / getNormal (terrData.cpp ~721/772) and the collision convexes
    (terrCollision.cpp ~440, ~842) evaluate the two triangles of a Split45 square as
    x > y: (BL, BR, TR) / else (BL, TR, TL), and of other squares as x + y < 1: (BL, BR, TL) /
    else (BR, TR, TL). The renderer's index buffer (terrCell.cpp ~649, `xTess == yTess`) uses
    the same parity. Our blocks start at an even lattice index (cx - 1024 with cx a multiple
    of 256 m is a multiple of 4 m; M4's 512² block: cx - 512 with cx a multiple of 128 m), and
    L-2 tiles at multiples of 64 m, so the block-local
    parity equals the parity of the world lattice index (x / 2 + y / 2) and of a tile's local
    cell index (i + j): build_tile() and surface_at() split cell (i, j) on (i + j) even."""
    return ((np.asarray(gx) ^ np.asarray(gy)) & 1) == 0


@dataclass(frozen=True)
class Block:
    """Footprint of a terrain block: the 2048 m square of its samples (the valid, collidable
    area is [cx-1024, cx+1022]; the 2 m N/E strip is covered by sunk L0 tiles). size: samples per
    edge (M4: 512, a 1024 m square, collidable [cx-512, cx+510]; mesh mode only)."""
    cx: float
    cy: float
    size: int = heightmap.SIZE

    @property
    def bbox(self):
        h = heightmap.half_extent(self.size)
        return (self.cx - h, self.cy - h, self.cx + h, self.cy + h)


@dataclass(frozen=True)
class Tile:
    level: int
    i: int
    j: int

    @property
    def size(self):
        return level_size(self.level)

    @property
    def bbox(self):
        s = self.size
        return (self.i * s, self.j * s, (self.i + 1) * s, (self.j + 1) * s)

    @functools.cached_property
    def key(self):          # (cached: swap_groups and the build order ask for it on every pose)
        return f"{self.level}_{self.i}_{self.j}"

    @property
    def node(self):
        return (self.level, self.i, self.j)

    def distance(self, x, y):
        """Horizontal distance from (x, y) to the tile's footprint."""
        x0, y0, x1, y1 = self.bbox
        return math.hypot(max(x0 - x, 0.0, x - x1), max(y0 - y, 0.0, y - y1))


@functools.lru_cache(maxsize=65536)
def tile_of(key):
    """The Tile of a key (cached: Tiles are immutable; the far field's bookkeeping parses the same keys on every pose)."""
    lvl, i, j = (int(v) for v in key.split("_"))
    return Tile(lvl, i, j)


def overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


class View:
    """The camera for screen-space LOD (select's `view`, 2026-10-16; merging 2026-11-11): position (cx, cy) in the
    anchor frame and height above the ground under the player (dz), pixels per radian of the screen (ppr = height px /
    (2 tan(vfov / 2))), the pop size allowed (tau px; 0: the distance rule alone), err(node) -> the built anchor
    tile's geometric error along the surface normal (m: Built.err_n, how far its surface moves when it splits into
    its children) or None when not known, and gerr {(z, x, y): the same of a built global tile} (select_global's
    Rust part)."""

    def __init__(self, cx, cy, dz, ppr, err, tau=None, reach=None, h=None, cells=64, cap=None, gerr=None):
        self.cx, self.cy, self.dz, self.ppr, self.err, self.cells = cx, cy, max(0.0, dz), ppr, err, cells
        self.cap = SSE_SPACING_CAP if cap is None else cap
        self.tau = SSE_TAU_PX if tau is None else tau
        self.reach = SSE_REACH if reach is None else reach
        self.h = SSE_HYSTERESIS if h is None else h
        self.gerr = {} if gerr is None else gerr


# Screen-space LOD (View, tau > 0): a node splits while its tile's split would pop more than tau px on screen, within
# SSE_REACH times its distance-rule switch distance (at most ~2 levels finer than the distance rule: a cliff 30 km
# away must not pull in thousands of tiles), and merges (does not split, even inside the distance rule) once the pop is
# under tau / (1 + SSE_HYSTERESIS), down to one level coarser than the distance rule at most (View.decide). The error
# is Built.err_n (along the normal), at most SSE_SPACING_CAP vertex spacings.
SSE_TAU_PX = 0.0       # off by default (the mod's lodPx setting, earthd --lod-px; 0: the distance rule alone)
SSE_REACH = 4.0
SSE_HYSTERESIS = 0.5
SSE_SPACING_CAP = 1.0
SSE_NEED = 207         # earthfast: far_normal_err, far_global_mesh's err_n, far_global_select's view


def out_of_view(cone, x0, y0, x1, y1, d):
    """The factor a node's distance counts with in the selection for the 3D map's view cone (9 values: view_cone's 8
    and the factor): 1 in the cone, the factor outside (earthfast farglobal.rs out_of_view, the same rule)."""
    if len(cone) < 9 or d <= 0.0:
        return 1.0
    cx, cy, cz = (x0 + x1) / 2 - cone[0], (y0 + y1) / 2 - cone[1], cone[7] - cone[2]
    r = math.sqrt(cx * cx + cy * cy + cz * cz)
    slack = dmath.asin(min(1.0, math.hypot(x1 - x0, y1 - y0) * 0.5 / max(r, 1.0)))
    a = dmath.acos(max(-1.0, min(1.0, (cx * cone[3] + cy * cone[4] + cz * cone[5]) / max(r, 1e-9))))
    return 1.0 if a - slack <= dmath.acos(max(-1.0, min(1.0, cone[6]))) else max(1.0, cone[8])


SELECT_NEED = 304      # earthfast farsel.rs (far_select_nodes with its slack, far_horizon_radius)


def _rust(name):
    """earthfast's function of that name (a stub that raises as fast.require does when the module is older)."""
    f = getattr(fast._ef, name, None)
    if f is not None:
        return f

    def missing(*a, **kw):
        fast.require(540, "the far field's selection")
    return missing


# The desired tiles for a player at (px, py): ({key: Tile / Piece}, the refined nodes), earthfast host/farselect.rs
# (far_select; the traversal is farsel.rs). Arguments: forced (boxes refined to forced_level), prev_refined (the
# hysteresis), kfun (K(L); default the layout's), h, radius, max_level, hold (nodes whose state must not change now),
# min_level, radii (the min-level radii; default the layout's NEAR_RADII row), layout, disc (keep the nodes nearer than
# radius), horizon (a Horizon: the line-of-sight cull), forced_level, view (a View: screen-space LOD when view.tau > 0),
# eye_h, cone (the 3D map's view cone, 9 values); with_slack=True adds the slack (the move under which the result
# stays the same).
select = _rust("far_select")
# select with the levels from GLOBAL_MIN_LEVEL up as global tiles (GTile) and the anchor's nodes (L <= 2, Tile / Piece)
# in the refined zoom-zf tiles: select_global(frame, px, py, zf, ...) with select's arguments and anchor_nodes (False:
# the finest global tiles are leaves, the 3D map high up); the refined nodes are (L, i, j) and ("m", z, x, y).
select_global = _rust("far_select_global")

# Load order (2026-10-16): tiles outside the camera's view cone count as VIEW_PENALTY times as far, so what is on
# screen fills first after a teleport; the cone is half the horizontal field of view plus VIEW_MARGIN_DEG (at most
# VIEW_MAX_DEG off the camera's heading).
VIEW_PENALTY = float(os.environ.get("BNGE_VIEW_PENALTY", "3.0"))     # (env: experiments)
VIEW_MARGIN_DEG = 15.0
VIEW_MAX_DEG = 80.0
ASPECT = 16 / 9


VIEW_MARGIN_3D_DEG = 5.0


def view_cone(cam):
    """(x, y, unit forward fx, fy, cos of the cone's half angle) from a pose.cam dict, or None (no usable heading).
    The 3D map (cam.tx: its target on the ground) gets the 3D cone (x, y, z, fx, fy, fz, cos, ground z) round the
    screen's diagonal: a tilted view's ground under the camera is off the screen (earthfast.view_distances)."""
    if cam.get("tx") is not None:
        try:
            x, y, z = float(cam["x"]), float(cam["y"]), float(cam["z"])
            fx, fy, fz = float(cam["fx"]), float(cam["fy"]), float(cam["fz"])
            fov, gz = float(cam.get("fovDeg") or 60), float(cam.get("tz") or 0.0)
        except (KeyError, TypeError, ValueError):
            return None
        n = math.sqrt(fx * fx + fy * fy + fz * fz)
        if not (n > 0.5 and all(map(math.isfinite, (x, y, z, fx, fy, fz, fov, gz)))):
            return None
        tv = dmath.tan(math.radians(fov) / 2)
        half = math.degrees(dmath.atan(math.hypot(tv, tv * ASPECT))) + VIEW_MARGIN_3D_DEG
        return x, y, z, fx / n, fy / n, fz / n, dmath.cos(math.radians(min(half, 89.0))), gz
    try:
        x, y, fx, fy = float(cam["x"]), float(cam["y"]), float(cam["fx"]), float(cam["fy"])
        fov = float(cam.get("fovDeg") or 60)
    except (KeyError, TypeError, ValueError):
        return None
    n = math.hypot(fx, fy)
    if not (n > 0.2 and all(map(math.isfinite, (x, y, fx, fy, fov)))):
        return None                     # looking straight down / up: every direction counts
    half = math.degrees(dmath.atan(dmath.tan(math.radians(fov) / 2) * ASPECT)) + VIEW_MARGIN_DEG
    return x, y, fx / n, fy / n, dmath.cos(math.radians(min(half, VIEW_MAX_DEG)))


def view_distance(t, cone, x, y):
    """Distance of tile t from (x, y) for the load order: VIEW_PENALTY times as far outside the view cone (around the
    camera always in view): view_distances of the one tile."""
    return view_distances([t], cone, x, y)[0]


def view_distances(tiles, cone, x, y):
    """view_distance of every tile (a list), in Rust (earthfast.view_distances)."""
    if cone is None:                    # no camera: exactly the distances (and tie order) of before
        return [t.distance(x, y) for t in tiles]
    if not tiles:
        return []
    fast.require(161 if len(cone) == 8 else 1, "view_distances")
    bb = np.array([t.bbox for t in tiles], np.float64)
    return fast._ef.view_distances(bb, float(x), float(y), list(cone) if cone else [], float(VIEW_PENALTY)).tolist()


def nearest_first(tiles, x, y):
    return sorted(tiles, key=lambda t: (t.distance(x, y), t.level, t.key))


def swap_groups(old, new, polys=None):
    """LOD changes from key set `old` to `new` as swap groups [(adds, removes)]: each a connected set of added and removed
    tiles that overlap (a parent and its descendants), so both sides have the same footprint; tiles entering or leaving
    the far radius form one-sided groups; global tiles and pieces join by their footprints, polys(key) -> the polygon
    (flat x, y) or None. Sorted lists, deterministic order (earthfast host/farstate.rs, the far state machine's own)."""
    return fast._ef.far_swap_groups(old, new, polys)


def transform_bbox(src, dst, bb):
    """Axis-aligned bbox (in dst's ENU plane) of a bbox given in src's ENU plane."""
    x0, y0, x1, y1 = bb
    xs = np.array([x0, x1, x0, x1, (x0 + x1) / 2])
    ys = np.array([y0, y0, y1, y1, (y0 + y1) / 2])
    e, n, _ = dst.ecef_to_enu(*src.enu_to_ecef(xs, ys, 0.0))
    return (float(e.min()), float(n.min()), float(e.max()), float(n.max()))


def zoom_for_level(layout, lat, level):
    """DEM zoom with pixels about half the layout's vertex spacing (L1+; L0 uses the heightmap zoom)."""
    return demmod.zoom_for(lat, layout.spacing(level) / 2, FAR_MAX_ZOOM)


def skirt_depth(size, err=0.0):
    fast.require(578, "far skirt depth")
    return fast._ef.far_skirt_depth(size, err)


# --- global far tiles (geotiles phase 3b: docs/V1_4_SPEC.md 3.7 M6 on the geotiles grid) ------------------------
# Far levels L >= GLOBAL_MIN_LEVEL are tiles of the Web-Mercator quadtree (key m<z>_<x>_<y>; earthfast farglobal.rs),
# their geometry in each tile's own frame (geotiles.frame: the ENU plane at its centre, the world convention), their
# texture the finished imagery over the tile's Mercator square: made once, the same for every anchor, placed into the
# anchor's world by the mod (geotile.lua placement at the tile's pivot: rigid, |h - pivot| x D / R off horizontally,
# under a pixel at the distances these tiles are drawn at), so a rebase builds and sends none of them again. A far level
# L is the zoom global_zoom(lat) - (L - 3) (the edge within 0.7-1.4x of 256 * 2^L at the anchor's latitude); the
# distance rule takes each tile's real size. The refined tiles of the finest global zoom (the Region) are filled by the
# anchor's own quadtree (L <= 2: it tiles the anchor's plane exactly and meets the block bit for bit), its nodes across
# the region's edge cut to each global tile they overlap (Piece: key <L>_<i>_<j>_c<z>_<x>_<y>, the node's mesh clipped
# to the tile's quad in the anchor's world, skirts along the cut). Beyond GLOBAL_MAX_LAT the far field is the anchor's
# quadtree as before (no Web Mercator there).
GLOBAL_MIN_LEVEL = 3
GLOBAL_MAX_LAT = 84.5          # deg: the selection's whole radius must stay within Web Mercator
GLOBAL_MIN_AREA = 1e-3          # m^2: an overlap below this is a shared edge, not an overlap
GLOBAL_OVERLAP_REL = 0.01      # ... and below this of the smaller footprint (the quads' straight edges off the curved parallels)
GLOBAL_NEED = 160               # earthfast farglobal.rs (160: far_global_select eye_h)
GLOBAL_CONE_NEED = 162          # (162: its view cone, the 3D map: farglobal.rs out_of_view)
GLOBAL_GEO_VERSION = 1          # bump: every global tile's cached geometry / texture is built again
GLOBAL_PROTO = 1                # hello.globalFar: the mod places global far tiles (farfield.lua GLOBAL_FAR)


def global_zoom(lat):
    """The Web-Mercator zoom of far level GLOBAL_MIN_LEVEL at a latitude: its tiles' edge within [0.7, 1.4) x 2048 m."""
    c = 40075016.686 * max(dmath.cos(math.radians(min(abs(float(lat)), demmod.MAX_LAT))), 1e-6)
    return int(math.floor(dmath.log2(c / (0.7 * level_size(GLOBAL_MIN_LEVEL)))))


def global_dem_zoom(z, cells):
    """DEM zoom of a global tile of zoom z (Web-Mercator aligned: pixels half its vertex spacing at any latitude, so
    neighbours of one zoom sample the same DEM along their shared edge)."""
    return max(0, min(FAR_MAX_ZOOM, int(z) - int(round(dmath.log2(demmod.TILE / (2 * cells))))))


def is_global_key(k):
    return isinstance(k, str) and k[:1] == "m"


def is_piece_key(k):
    return isinstance(k, str) and "_c" in k


def is_special_key(k):
    """A global tile's or a piece's key (not a plain anchor quadtree node)."""
    return is_global_key(k) or is_piece_key(k)


def global_key(z, x, y):
    return f"m{int(z)}_{int(x)}_{int(y)}"


def parse_global(k):
    """(z, x, y) of a global key, or None."""
    if not is_global_key(k):
        return None
    try:
        z, x, y = (int(v) for v in k[1:].split("_"))
    except ValueError:
        return None
    return z, x, y


def _poly_bbox(p):
    xs, ys = p[0::2], p[1::2]
    return (min(xs), min(ys), max(xs), max(ys))


@dataclass(frozen=True, eq=False)
class GTile:
    """A global far tile: zoom z, (x, y), its far level, its quad (SW, SE, NE, NW at h = 0; flat) in the selecting
    anchor's world and its real edge (m)."""
    z: int
    x: int
    y: int
    level: int
    quad: tuple
    size: float

    @functools.cached_property
    def key(self):
        return global_key(self.z, self.x, self.y)

    @property
    def node(self):
        return ("m", self.z, self.x, self.y)

    @functools.cached_property
    def bbox(self):
        return _poly_bbox(self.quad)

    @property
    def poly(self):
        return self.quad

    def distance(self, x, y):
        x0, y0, x1, y1 = self.bbox
        return math.hypot(max(x0 - x, 0.0, x - x1), max(y0 - y, 0.0, y - y1))


@dataclass(frozen=True, eq=False)
class Piece:
    """The part of anchor node (level, i, j) inside global tile (cz, cx, cy) (select's region mode): poly the
    overlap (flat, the anchor's world), quad the global tile's."""
    level: int
    i: int
    j: int
    cz: int
    cx: int
    cy: int
    poly: tuple
    quad: tuple

    @functools.cached_property
    def key(self):
        return f"{self.level}_{self.i}_{self.j}_c{self.cz}_{self.cx}_{self.cy}"

    @property
    def base(self):
        """The whole node (its geometry and texture are the node's, cut)."""
        return Tile(self.level, self.i, self.j)

    @property
    def node(self):
        return (self.level, self.i, self.j)

    @property
    def size(self):
        return level_size(self.level)

    @functools.cached_property
    def bbox(self):
        return _poly_bbox(self.poly)

    def distance(self, x, y):
        x0, y0, x1, y1 = self.bbox
        return math.hypot(max(x0 - x, 0.0, x - x1), max(y0 - y, 0.0, y - y1))


def global_frame_ll(z, x, y):
    """(lat, lon) of a global tile's frame (its centre)."""
    fast.require(GLOBAL_NEED, "global far tiles")
    cl, cn = fast._ef.geo_tile_info(int(z), int(x), int(y))[:2]
    return float(cl), float(cn)


def build_global(dem, z, x, y, zoom, ref_zoom, layout=V131):
    """A global tile's Built (pos (0, 0, pz) and positions in its own frame, the world convention; planar: its
    Mercator position, u east, v north; grid: its surface's world z on the Mercator vertex grid, [j north, i east]):
    the DEM at `zoom` on its (cells + 1)^2 Mercator grid, the 2x reference at ref_zoom, simplified like the anchor's far
    levels (rtin within ADAPT_EPS of the spacing)."""
    fast.require(578, "global far geometry")
    def sample(steps, dem_zoom):
        lat, lon = fast._ef.far_global_coordinates(z, x, y, steps)
        return np.ascontiguousarray(dem.sample(lat, lon, dem_zoom), np.float64)

    elev = sample(layout.cells, zoom)
    ref = sample(2 * layout.cells, ref_zoom)
    eps = ADAPT_EPS if layout.cells == 64 else 0.0
    P, nrm, uv, planar, tris, grid, pz, err, skirt, size, err_n = fast._ef.far_global_mesh(int(z), int(x), int(y),
                                                                                           elev, ref, float(eps))
    return Built([0.0, 0.0, float(pz)], P, nrm, uv, planar, tris, grid.astype(np.float32), float(err), None,
                 float(skirt), float(size), float(err_n))


def clip_built(built, poly):
    """The Built of a node cut to a convex polygon (flat x, y in the anchor's world): far_clip_mesh, the skirts along
    the cut as deep as the node's."""
    fast.require(GLOBAL_NEED, "global far tiles")
    q = np.asarray(poly, np.float64).reshape(-1, 2) - np.asarray(built.pos[:2], np.float64)
    P, nrm, uv, planar, tris = fast._ef.far_clip_mesh(
        np.ascontiguousarray(built.positions, np.float64), np.ascontiguousarray(built.normals, np.float64),
        np.ascontiguousarray(built.uvs, np.float64), np.ascontiguousarray(built.planar, np.float64),
        np.ascontiguousarray(built.tris, np.int64), np.ascontiguousarray(q), float(built.skirt))
    return replace(built, positions=P, normals=nrm, uvs=uv, planar=planar, tris=tris, clipped=True)


# --- horizon mode (M1h) ------------------------------------------------------------------
def horizon_distance(h, r=R_REFRACTED):
    """Distance (m) from a point h m above sea level to its sea-level horizon, sqrt(2 R' h) (0 at or
    below sea level). A point at height z is above the horizon of an eye at h within
    horizon_distance(h) + horizon_distance(z)."""
    return math.sqrt(2.0 * r * max(0.0, h))


def horizon_extent(h_eye, margin=0.0):
    """Half-size of the zmax grid an eye h_eye m above sea level needs: everything that can rise
    above its horizon (terrain up to Z_TOP) within the radius cap, plus `margin` (how far the player
    can be from the anchor), rounded up to whole L10 nodes (the pyramid's top level)."""
    e = min(HORIZON_GRID_MAX, horizon_distance(h_eye) + horizon_distance(Z_TOP)) + margin
    s = level_size(HORIZON_MAX_LEVEL)
    return max(1, math.ceil(e / s)) * s


class HorizonGrid:
    """The highest terrain (m above sea level) under every quadtree node of levels >= HORIZON_GRID_LEVEL
    over [-half, half]² of one anchor's plane (half: whole L10 nodes): base[j, i] for the L6 node
    (i - n/2, j - n/2), and its 2x2 maximum pyramid up to HORIZON_MAX_LEVEL. Built once per anchor by
    horizon_grid() (a coarse DEM pass), so a tile's zmax never depends on whether it was built."""

    def __init__(self, half, base, zoom=None, merc=None):
        self.half, self.zoom = float(half), zoom
        # (zb, bx0, by0, maxima [rows, cols]): the highest DEM block of every Web-Mercator tile of zoom zb from
        # (bx0, by0) (horizon_grid's mosaic: a block of `block` px of a 512 px DEM tile of zoom z is a tile of zoom
        # z + log2(512 / block)): the global far tiles' cull, the same for every anchor (select_global)
        self.merc = merc
        base = np.asarray(base, np.float64)
        n = base.shape[0]
        if base.shape != (n, n) or n * level_size(HORIZON_GRID_LEVEL) != 2 * half or n % (
                1 << (HORIZON_MAX_LEVEL - HORIZON_GRID_LEVEL)):
            raise ValueError("the grid must cover [-half, half]² in whole L10 nodes")
        self.levels = {HORIZON_GRID_LEVEL: base}
        a = base
        for lvl in range(HORIZON_GRID_LEVEL + 1, HORIZON_MAX_LEVEL + 1):
            m = a.shape[0] // 2
            a = a.reshape(m, 2, m, 2).max(axis=(1, 3))
            self.levels[lvl] = a
        self._edges = (np.arange(n) - n // 2) * level_size(HORIZON_GRID_LEVEL)     # west / south cell edges
        self._base_c = self._edge_list = None       # (radius: the base contiguous and the edges as floats, once)

    @property
    def base(self):
        return self.levels[HORIZON_GRID_LEVEL]

    def zmax(self, level, i, j):
        """Highest terrain under node (level, i, j): a finer node takes its L6 ancestor's value; a node
        outside the grid gets +inf (never culled: the disc ends inside the grid)."""
        if level < HORIZON_GRID_LEVEL:
            k = HORIZON_GRID_LEVEL - level
            level, i, j = HORIZON_GRID_LEVEL, i >> k, j >> k
        a = self.levels.get(level)
        if a is None:
            return math.inf
        m = a.shape[0]
        ii, jj = i + m // 2, j + m // 2
        if 0 <= ii < m and 0 <= jj < m:
            return float(a[jj, ii])
        return math.inf

    def radius(self, px, py, h_eye):
        """(RADIUS, zmax_region) for an eye h_eye m above sea level at (px, py): zmax_region is the
        highest L6 cell that rises above the eye's horizon (its nearest point within
        sqrt(2R'h_eye) + sqrt(2R'z)), and RADIUS = clamp(sqrt(2R'h_eye) + sqrt(2R'zmax_region),
        HORIZON_MIN, HORIZON_MAX) (spec §3.6: Whitney summit ~480-510 km, the per-tile cull trims the
        rest; the Central Valley floor with the Sierra in sight ~290 km). In Rust (earthfast far_horizon_radius: every
        pose asks it, over up to ~33,000 cells)."""
        fast.require(SELECT_NEED, "the horizon's radius")
        if self._base_c is None:
            self._base_c = np.ascontiguousarray(self.base, np.float64)
            self._edge_list = [float(v) for v in self._edges]
        r, zr = fast._ef.far_horizon_radius(self._base_c, self._edge_list, float(level_size(HORIZON_GRID_LEVEL)),
                                            float(px), float(py), float(horizon_distance(h_eye)), float(R_REFRACTED),
                                            float(HORIZON_MIN), float(HORIZON_MAX))
        return float(r), float(zr)


class Horizon:
    """The per-node line-of-sight cull of one selection (M1h): an eye h_eye m above sea level and the
    anchor's HorizonGrid. Within HORIZON_MIN everything is kept (today's far field near the player)."""

    def __init__(self, eye, grid):
        self.eye, self.grid = float(eye), grid
        self.reach = horizon_distance(self.eye)

    def keeps(self, level, i, j, d):
        """Node (level, i, j) whose nearest point is d m from the eye (horizontally): kept while
        d <= sqrt(2R'h_eye) + sqrt(2R'zmax_node). The bulge only: terrain in between can still hide
        a kept node (the depth buffer handles that). Plane distances are a little longer than the arc
        (2.8 km at 700 km), which R' more than makes up for."""
        if d <= HORIZON_MIN:
            return True
        return d <= self.reach + horizon_distance(self.grid.zmax(level, i, j))


def _merc(lat, lon, zoom):
    """Global DEM pixel coordinates (x east, y south; pixel k covers [k, k + 1)) of lat/lon at a zoom,
    as dem.sample maps them; latitudes beyond the Web Mercator limit are clamped to it."""
    w = 2 ** zoom * demmod.TILE
    lat = np.clip(lat, -demmod.MAX_LAT, demmod.MAX_LAT)
    fx = (np.asarray(lon, np.float64) / 360.0 + 0.5) * w
    fy = (0.5 - dnp.arcsinh(dnp.tan(np.radians(lat))) / (2 * np.pi)) * w
    return fx, fy


def dem_block_max(dem, zoom, x, y, block=HORIZON_BLOCK):
    """Highest elevation in every block x block pixel square of DEM tile (zoom, x, y): a
    (TILE / block)² array, row 0 north (dem.Dem.block_max). A DEM without block_max (the tests'
    synthetic ones) is sampled twice per block and axis instead."""
    if hasattr(dem, "block_max"):
        return dem.block_max(zoom, x, y, block)
    n = demmod.TILE // block
    w = 2 ** zoom * demmod.TILE
    f = (np.arange(2 * n) + 0.5) * (block / 2.0)
    fx, fy = np.meshgrid(x * demmod.TILE + f, y * demmod.TILE + f)
    lon = fx / w * 360.0 - 180.0
    lat = np.degrees(dnp.arctan(dnp.sinh(np.pi * (1.0 - 2.0 * fy / w))))
    a = np.asarray(dem.sample(lat, lon, zoom), np.float64)
    return a.reshape(n, 2, n, 2).max(axis=(1, 3))


def horizon_grid(frame, dem, half, zoom=HORIZON_DEM_ZOOM, block=HORIZON_BLOCK, cache=None):
    """The HorizonGrid of an anchor frame over [-half, half]² (spec §3.6: zmax_region "from a coarse
    DEM pass, cached per anchor"). Each L6 cell gets the highest DEM block maximum (block x block
    pixels at `zoom`) touching the lat/lon box of its corners and edge midpoints, padded by one
    block, so it is never below the DEM's highest pixel in the cell. The zoom drops below `zoom`
    while the grid would need more than HORIZON_DEM_TILES DEM tiles. cache: {(zoom, x, y, block):
    block maxima} shared between anchors (a rebase reuses it). Runs in a worker thread: DEM tiles
    may be fetched."""
    s = level_size(HORIZON_GRID_LEVEL)
    n = int(round(2 * half / s))
    e = (np.arange(2 * n + 1) - n) * (s / 2.0)
    X, Y = np.meshgrid(e, e)                    # [j north, i east]: cell corners and edge midpoints
    lat, lon, _ = frame.enu_to_geodetic(X, Y, 0.0)
    nb = demmod.TILE // block
    while True:
        w = 2 ** zoom * demmod.TILE
        fx, fy = _merc(lat, lon, zoom)
        fx = fx - w * np.round((fx - fx[n, n]) / w)        # unwrapped around the anchor (antimeridian)
        bx = np.floor(fx / block).astype(np.int64)
        by = np.clip(np.floor(fy / block).astype(np.int64), 0, 2 ** zoom * nb - 1)
        tx0, tx1 = int(bx.min() - 1) // nb, int(bx.max() + 1) // nb
        ty0, ty1 = max(0, int(by.min() - 1) // nb), min(2 ** zoom - 1, int(by.max() + 1) // nb)
        if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) <= HORIZON_DEM_TILES or zoom == 0:
            break
        zoom -= 1
    keys = [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]
    todo = [(zoom, tx % 2 ** zoom, ty) for tx, ty in keys
            if cache is None or (zoom, tx % 2 ** zoom, ty, block) not in cache]
    if todo and hasattr(dem, "tiles"):
        dem.tiles(todo)                         # fetched concurrently, then read from its memory cache
    m = np.empty(((ty1 - ty0 + 1) * nb, (tx1 - tx0 + 1) * nb))
    for tx, ty in keys:
        k = (zoom, tx % 2 ** zoom, ty, block)
        a = cache.get(k) if cache is not None else None
        if a is None:
            a = dem_block_max(dem, *k)
            if cache is not None:
                cache[k] = a
        m[(ty - ty0) * nb:(ty - ty0 + 1) * nb, (tx - tx0) * nb:(tx - tx0 + 1) * nb] = a
    # per cell: the block range of its 3 x 3 points, padded by one block
    bx, by = bx - tx0 * nb, by - ty0 * nb
    views = [(bx[dj:dj + 2 * n:2, di:di + 2 * n:2], by[dj:dj + 2 * n:2, di:di + 2 * n:2])
             for dj in range(3) for di in range(3)]
    x0 = np.clip(np.minimum.reduce([v[0] for v in views]) - 1, 0, m.shape[1] - 1)
    x1 = np.clip(np.maximum.reduce([v[0] for v in views]) + 1, 0, m.shape[1] - 1)
    y0 = np.clip(np.minimum.reduce([v[1] for v in views]) - 1, 0, m.shape[0] - 1)
    y1 = np.clip(np.maximum.reduce([v[1] for v in views]) + 1, 0, m.shape[0] - 1)
    base = np.empty((n, n))
    for cj in range(n):
        for ci in range(n):
            base[cj, ci] = m[y0[cj, ci]:y1[cj, ci] + 1, x0[cj, ci]:x1[cj, ci] + 1].max()
    merc = (zoom + int(round(dmath.log2(nb))), tx0 * nb, ty0 * nb, np.ascontiguousarray(m, np.float64))
    return HorizonGrid(half, base, zoom, merc)


# --- colour ----------------------------------------------------------------------------
def palette_image():
    land = [  # (elevation m, rgb): the height palette
        (0, (0.36, 0.43, 0.24)), (800, (0.42, 0.44, 0.27)), (1800, (0.50, 0.45, 0.33)),
        (2800, (0.53, 0.50, 0.45)), (3800, (0.63, 0.62, 0.61)), (4800, (0.86, 0.87, 0.89)),
    ]
    u = (np.arange(PALETTE_W) + 0.5) / PALETTE_W
    elev = elev_from_u(u)
    base = np.stack([dnp.interp(elev, [e for e, _ in land], [c[k] for _, c in land]) for k in range(3)], -1)
    # Low land takes the terrain block's dirt colour (§2.3 colour continuity), blending into the
    # height palette between DIRT_UNTIL and DIRT_BLEND_TO; the slope tint fades in with it.
    w = np.clip((elev - DIRT_UNTIL) / (DIRT_BLEND_TO - DIRT_UNTIL), 0.0, 1.0)[:, None]
    base = np.array(DIRT) * (1 - w) + base * w
    base[u < 0.04] = (0.15, 0.30, 0.42)                         # water
    base[(u >= 0.04) & (u < 0.08)] = (0.72, 0.67, 0.50)         # shore
    t = np.abs((np.arange(PALETTE_H) + 0.5) / PALETTE_H - 0.5) * 2  # 0 at v=0.5 (flat) .. 1 at edges (steep)
    rock = np.array([0.44, 0.42, 0.40])
    rw = np.clip(t, 0, 1)[:, None, None] * 0.8 * w[None, :, :]
    img = base[None, :, :] * (1 - rw) + rock * rw
    return Image.fromarray(np.uint8(np.clip(img, 0, 1) * 255 + 0.5), "RGB")


def u_from_elev(elev):
    return 0.1 + 0.88 * np.clip(elev / 5000.0, 0.0, 1.0)


def elev_from_u(u):
    return (u - 0.1) / 0.88 * 5000.0


def material_json(palette_vfs):
    """The static far-tile material (§6.2): a v1.5 Material whose mapTo is the material name
    the tiles carry, so it applies to .cdae and .dae tiles alike (probe P2)."""
    return {MATERIAL: {
        "name": MATERIAL, "mapTo": MATERIAL, "class": "Material", "version": 1.5,
        "persistentId": "6f1c2a3e-4b5d-4e6f-8a9b-0c1d2e3f4a5b",
        "Stages": [{"baseColorMap": palette_vfs, "metallicFactor": 0, "roughnessFactor": 1}, {}, {}, {}],
        "castShadows": False,       # (PR #41; the far tiles lie beyond the shadow distance: no change measured)
    }}


def palette_fallback_rgb(grid, px=64):
    """Render the palette colors (height tint, slope, water, shore) from an elevation grid into an RGB texture."""
    if grid is None:
        return np.full((px, px, 3), [99, 89, 69], dtype=np.uint8)
    im = Image.fromarray(np.asarray(grid, np.float32))
    elev = np.asarray(im.resize((px, px), Image.BILINEAR), np.float32)
    gy, gx = np.gradient(elev)
    slope_t = np.clip(dnp.hypot(gx, gy) / 1.0, 0.0, 1.0)
    water = (elev <= 0.5) & (slope_t < 0.02)
    uu = np.where(water, WATER_U, u_from_elev(elev))
    vv = np.clip(0.5 - 0.47 * slope_t, 0.0, 1.0)
    pal = np.asarray(palette_image(), np.uint8)
    iu = np.clip(np.int32(uu * (PALETTE_W - 1) + 0.5), 0, PALETTE_W - 1)
    iv = np.clip(np.int32(vv * (PALETTE_H - 1) + 0.5), 0, PALETTE_H - 1)
    return pal[iv, iu]


def write_mod_assets(mod_dir):
    """Write the palette and the material file into the mod (mod/beamng_earth). The level
    loader picks up every main.materials.json under the level folder."""
    d = os.path.join(mod_dir, *MOD_SHAPES)
    os.makedirs(d, exist_ok=True)
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
    import mod_textures_dds as mt         # (a dev tool's step: the DDS is made at install from its source)
    png = os.path.join(d, MOD_PALETTE[:-4] + ".png")
    palette_image().save(png)
    if os.path.abspath(mod_dir) == os.path.abspath(mt.MOD):
        mt.convert([png], quiet=True)     # (mod/texture_sources: the source and its manifest entry; the PNG removed)
    vfs = "/" + "/".join(MOD_SHAPES) + "/" + MOD_PALETTE
    with open(os.path.join(d, "main.materials.json"), "w") as f:
        json.dump(material_json(vfs), f, indent=2)
        f.write("\n")
    return d


# --- geometry --------------------------------------------------------------------------
def surface_at(grid, sp, fx, fy):
    """Height of a tile's triangulated surface at tile-local plane points (fx, fy in metres
    from the SW corner, inside the tile). grid: [j, i] vertex heights, spacing sp. Cells with
    i + j even are split along the SW-NE diagonal, the others along SE-NW, as build_tile
    triangulates them (the TerrainBlock's pattern, see torque_split45)."""
    fast.require(578, "far mesh surface sampling")
    gx, gy = np.broadcast_arrays(np.asarray(fx, np.float64) / sp, np.asarray(fy, np.float64) / sp)
    z = fast._ef.far_surface_points(grid, grid.shape[0], gx.ravel(), gy.ravel())
    return z.reshape(gx.shape)


def grid_triangles(n):
    """Triangles (counter-clockwise from +Z) of an (n+1) x (n+1) vertex grid indexed [j, i]:
    cell (i, j) is split SW-NE when i + j is even, SE-NW otherwise (torque_split45)."""
    fast.require(578, "far grid triangles")
    return fast._ef.far_grid_triangles(n)


@dataclass
class Built:
    pos: list               # [x, y, z] of the tile origin (SW corner, z = rounded mean height)
    positions: np.ndarray   # (n, 3) relative to pos
    normals: np.ndarray     # (n, 3)
    uvs: np.ndarray         # (n, 2) palette coordinates
    planar: np.ndarray      # (n, 2) tile-local xy / S: the footprint UV0 and the tangent frame
    tris: np.ndarray        # (m, 3) counter-clockwise from +Z
    grid: np.ndarray        # (cells + 1)² absolute vertex heights, float32 (for swap-group deltas)
    err: float              # max |reference - tile| (m): vertical (the skirts' depth)
    sink: float | None      # levels <= 0 with_sink (terrain / detail mode): drop that puts the tile under the terrain everywhere
    skirt: float            # skirt depth (m)
    size: float             # tile edge (m)
    # the same along the surface's normal (m; earthfast normal_err: vertical x cos(slope)): the screen-space LOD's
    # metric (View); None: not measured (an older cache entry; View then uses err)
    err_n: float | None = None
    clipped: bool = False   # cut skirts can be diagonal and share lower corners

    @property
    def lod_err(self):
        """The error the screen-space LOD goes by: err_n, or err without it."""
        return self.err if self.err_n is None else self.err_n

    @property
    def detail_uvs(self):
        """UV1: tile-local metres / DETAIL_M (world-locked: tile origins are multiples of DETAIL_M)."""
        return self.planar * (self.size / DETAIL_M)


def edge_key(tile, with_sink):
    """Only detail mode draws a block above fine tiles. In mesh mode the
    exact tiles themselves must still follow the physics samples."""
    if with_sink and tile.level < 0:
        from cliffsettings import SETTINGS
        if SETTINGS.projected:
            return ("detail-edges-v1",)
    return ()


def _match_edges(tile, samples):
    """Match every potential coarser neighbour through L0, independent of
    streaming order. A parent boundary can also face another fine tile,
    so both sides use the same coarsest aligned lattice. Preserve the
    original samples for the sink reference and the terrain block."""
    grid = samples.copy()
    for coord, edge in zip(tile.bbox, (grid[:, 0], grid[0], grid[:, -1], grid[-1])):
        for level in range(0, tile.level, -1):
            if coord % level_size(level) == 0:
                stride = 1 << (level - tile.level)
                anchors = edge[::stride]
                for i in range(1, stride):
                    edge[i::stride] = anchors[:-1] + (anchors[1:] - anchors[:-1]) * (i / stride)
                break
    return grid


def build_tile(frame, dem, tile, zoom, q=None, ref_zoom=None, with_sink=True, layout=V131):
    """Geometry of one tile with layout.cells cells per edge. zoom: DEM zoom of its vertices;
    ref_zoom: zoom of the 2x finer reference used for `err` (default zoom). For levels <= 0 pass q
    (the anchor's height quantum) and the heightmap zoom: vertices are then Q-rounded 2 m lattice
    samples (detail mode can interpolate boundary samples, see _match_edges). Sink is measured
    against the terrain's 2 m lattice."""
    fast.require(578, "far tile geometry")
    cells = layout.cells
    x0, y0, x1, y1 = tile.bbox
    S = tile.size
    sp = S / cells
    elev_fn = lambda la, lo: dem.sample(la, lo, zoom)       # noqa: E731
    terrain = None
    if tile.level <= 0:
        # One evaluation of the terrain lattice over the tile (129² for L0, 65² for L-1, 33²
        # for L-2) gives the vertices (32 cells: every 4th / 2nd / every sample; 64 cells: every
        # 2nd / every sample for L0 / L-1), the error reference at half the vertex spacing and the
        # sink reference (all samples).
        n = int(S / heightmap.FAR_SQUARE) + 1
        step = (n - 1) // cells
        if step < 1 or (n - 1) % cells:
            raise ValueError(f"level {tile.level} is finer than the {cells}-cell layout's lattice level")
        # (the far field's own 2 m lattice, FAR_SQUARE: every second sample of the 1 m block, the same values)
        k0x, k0y = int(x0 // heightmap.FAR_SQUARE), int(y0 // heightmap.FAR_SQUARE)
        lxs = (k0x + np.arange(n, dtype=np.int64)).astype(np.float64) * heightmap.FAR_SQUARE
        lys = (k0y + np.arange(n, dtype=np.int64)).astype(np.float64) * heightmap.FAR_SQUARE
        rxs = rys = None
        if step == 1:                   # the exact level: the vertices are the lattice; reference at 1 m
            rxs, rys = x0 + np.arange(2 * cells + 1) * (sp / 2), y0 + np.arange(2 * cells + 1) * (sp / 2)
        if step == 1 and np.array_equal(rxs[::2], lxs) and np.array_equal(rys[::2], lys):
            # (the lattice is every second point of the reference, a point's height the same whichever grid it is part
            # of, heightmap.surface_u: read once)
            relev, ref = heightmap.surface(frame, elev_fn, rxs, rys)
            lelev, lu = np.ascontiguousarray(relev[::2, ::2]), np.ascontiguousarray(ref[::2, ::2])
        else:
            lelev, lu = heightmap.surface(frame, elev_fn, lxs, lys)
            ref = None if step >= 2 else heightmap.surface_u(frame, elev_fn, rxs, rys)
        lq = lu if q is None else heightmap.quantise(lu, q) * q
        xs, ys = lxs[::step], lys[::step]
        elev, U = lelev[::step, ::step], lq[::step, ::step]
        if edge_key(tile, with_sink):
            U = _match_edges(tile, U)
        if step >= 2:
            ref = lu[::step // 2, ::step // 2]
        if with_sink:                   # L0 (terrain mode) or any near level (detail mode)
            # (on the far lattice, not the block's own 1 m samples: a dip at an odd metre can show a sliver of the tile
            # at the drawn block's edge ring; measuring at 1 m made every near tile ~4x the surface work and the
            # pending block's tiles slower than the rest, 2026-11-01)
            terrain = lq
    else:
        xs, ys = fast._ef.far_axes((x0, y0), cells, sp)
        elev, U = heightmap.surface(frame, elev_fn, xs, ys)
        rz = zoom if ref_zoom is None else ref_zoom
        rxs, rys = fast._ef.far_axes((x0, y0), 2 * cells, sp / 2)
        ref = heightmap.surface_u(frame, lambda la, lo: dem.sample(la, lo, rz), rxs, rys)
    step_f = (NEAR_FINE_M if tile.level == layout.exact_level else
              NEAR_FINE_NEXT_M if tile.level == layout.exact_level + 1 else 0.0) if NEAR_FINE_M > 0 else 0.0
    fine = (step_f > 0 and not with_sink and tile.level <= 0
            and (int(round(S / step_f)) & (int(round(S / step_f)) - 1)) == 0)
    if fine:                            # (the two finest near levels, mesh mode: NEAR_FINE_M, NEAR_FINE_NEXT_M)
        nf = int(round(S / step_f)) + 1
        xs = x0 + np.arange(nf) * step_f
        ys = y0 + np.arange(nf) * step_f
        elev, U = heightmap.surface(frame, elev_fn, xs, ys)
        sp, cells = step_f, nf - 1
    eps = (NEAR_FINE_EPS * step_f if fine else
           ADAPT_EPS * sp if tile.level >= ADAPT_MIN_LEVEL and layout.cells == 64 else 0.0)
    precision = elev.dtype.itemsize * 8 if elev.dtype.kind == "f" else 64
    P, nrm, uv, planar, tris, grid, pz, err, sink, depth, err_n = fast._ef.far_local_mesh(
        np.asarray(elev, np.float64), np.asarray(U, np.float64), np.asarray(ref, np.float64),
        (x0, y0), S, sp, eps, NEAR_FINE_VERTS if fine else None, precision,
        None if terrain is None else np.asarray(terrain, np.float64), heightmap.FAR_SQUARE, SINK_MARGIN,
        q if tile.level > 0 else None)
    return Built([float(x0), float(y0), pz], P, nrm, uv, planar, tris, grid, err, sink, depth, S, err_n)


def rim_segments(block, shown, tiles, aid):
    """Exterior edges of the live local tiles, in increasing x or y. Ignore
    old anchors, overlaps, global pieces and coarse stand-ins."""
    x, y, east, north = block.bbox
    for (owner, key), (x0, y0, x1, y1) in shown.items():
        if owner != aid:
            continue
        if y1 == y or y0 == north:
            side, offset = ("S" if y1 == y else "N"), x0 - x
        elif x1 == x or x0 == east:
            side, offset = ("W" if x1 == x else "E"), y0 - y
        else:
            continue
        info = tiles.get((aid, key))
        if info is None or info.grid is None or not isinstance(info.tile, Tile):
            continue
        tile = info.tile
        if (tile.level <= 0 and tile.bbox == (x0, y0, x1, y1)
                and 0 <= offset <= east - x - tile.size):
            yield side, int(offset), info


def rim_profile(block, segments, directory):
    """Pack the existing 2 m lattice and 1024 outer atlas pixels per side.
    Runs off the stream loop. No DEM, grading, remote fetch or new mesh.
    Missing spans retain the mod's estimate, including a missing DDS."""
    import dnp
    import farcliffs
    import imagery
    width = int(block.size * heightmap.SQUARE)
    lines = {}
    for side, offset, info in segments:
        size = int(info.tile.size)
        if side not in lines:
            lines[side] = (np.full(width//2+1, -32768., '<f4'), np.zeros((1024, 3), 'u1'))
        z, rgb = lines[side]
        ns = side in "NS"
        # A north neighbour starts on its south (row zero) edge.
        end = side in "SW"
        grid = info.grid if ns else info.grid.T
        edge = grid[-1 if end else 0]
        count = size//2 + 1
        if len(edge) != count:
            edge = dnp.interp(np.arange(count), np.linspace(0., count-1, len(edge)), edge)
        z[offset//2:offset//2+count] = edge
        px = info.tex_px
        if not info.texture or not px or px > 512:
            continue
        start, n = offset * 1024 // width, size * 1024 // width
        uv = np.column_stack(((np.arange(n)+.5)/n, np.full(n, float(end))))
        if not ns:
            uv = uv[:, ::-1]
        # terrain_colors already converts south-up UVs to DDS rows.
        color = farcliffs.terrain_colors(os.path.join(directory, info.texture),
                                         imagery.gutter_uv(uv, px), size, encoded=True)
        if color is not None:
            rgb[start:start+n] = np.rint(color).clip(0, 255)
    return {side: (z.tobytes() + rgb.tobytes()).hex() for side, (z, rgb) in lines.items()}


def _skirt_uvs(built, uv, detail):
    """Fold the edge photo down the stitching strip at its original metre scale.

    Each strip retains the top edge of the ground. Move only its lowered
    copies, towards the tile interior. A cut through a tile may create new
    edges in any direction, with several heights at the same horizontal point.
    """
    if built.skirt <= 0 or built.grid is None or built.size <= 0:
        return uv, detail
    # far_local_mesh emits the skirts last. Only a polygon cut can interleave
    # them with real surface triangles.
    t = built.tris if built.clipped else built.tris[-8*(len(built.grid)-1):]
    p = built.positions
    a, b, c = t.T
    x, y = p[:, 0], p[:, 1]
    area = (x[b]-x[a])*(y[c]-y[a]) - (x[c]-x[a])*(y[b]-y[a])
    sides = t[np.abs(area) < 1.e-10]
    if not len(sides):
        return uv, detail
    if built.clipped or len(sides) % 2:
        ids, delta = _cut_skirt_offsets(p, sides)
    else:
        # The regular mesh ends with quads (A a B, B a b). Lowercase
        # vertices belong to one run only. Adjacent quads agree exactly.
        a, low, b = sides[::2].T
        end = sides[1::2, 2]
        start = np.r_[True, low[1:] != end[:-1]]
        ids = np.concatenate((low[start], end))
        direction = np.sign(p[b, :2] - p[a, :2])
        inward = np.column_stack((-direction[:, 1], direction[:, 0]))
        delta = np.vstack((inward[start], inward)) * built.skirt
    # Derive the gutter scale from the existing affine UV transform.
    # Keep only the photo inside its bounds. The detail map repeats.
    xy = built.planar[ids]
    span = np.max(np.abs(2*xy-1), initial=0.)
    if span > 0:
        scale = np.max(np.abs(2*uv[ids]-1)) / span
        if np.shares_memory(uv, built.planar):
            uv = uv.copy()
        uv[ids] = .5 + scale * (np.clip(xy + delta / built.size, 0., 1.) - .5)
        detail[ids] += delta / DETAIL_M
    return uv, detail


def _cut_skirt_offsets(p, sides):
    # Include fragments along an original side as well as fresh cut edges.
    # Accumulate the inward normals at a shared corner instead of giving it
    # two incompatible UVs. Top vertices never move.
    a, b, c = p[sides].transpose(1, 0, 2)
    inward = np.cross(c-a, b-a)[:, :2]
    ids, inv = np.unique(sides.ravel(), return_inverse=True)
    dirs = np.column_stack([np.bincount(inv, np.repeat(v, 3)) for v in inward.T])
    x, y, z = p[ids].T
    order = np.lexsort((-z, y, x))
    first = np.r_[True, (np.diff(x[order]) != 0) | (np.diff(y[order]) != 0)]
    tops = np.empty_like(z)
    # The first height in each (x, y) group is its top, including cuts
    # where a vertex can lie halfway down the original strip.
    tops[order] = z[order[first]][np.cumsum(first) - 1]
    length = np.sqrt((dirs*dirs).sum(axis=1))
    move = (tops > z) & (length > 0)
    ids = ids[move]
    delta = dirs[move] * ((tops[move]-z[move]) / length[move])[:, None]
    return ids, delta


def _shape_geometry(built, material, uvs, uvs2, cliff_frame=None, cliff_surface=None, cliff_texture=None):
    """Shared geometry for direct writes and cached shape restoration."""
    from cliffsettings import SETTINGS
    built.cliff_colors = False
    if SETTINGS.projected and cliff_frame is not None and cliff_texture is not None and uvs2 is not None:
        import farcliffs
        uvs, uvs2 = _skirt_uvs(built, uvs, uvs2)
        cliff = farcliffs.projected(built, cliff_frame, uvs, uvs2, material, cliff_surface, cliff_texture)
        if cliff is not None:
            built.cliff_colors = True
            return cliff
    if SETTINGS.natural and cliff_frame is not None:
        import farcliffs
        cliff = farcliffs.geometry(built, cliff_frame, uvs, uvs2, material,
                                   surface=cliff_surface, terrain_texture=cliff_texture)
        if cliff is not None:
            built.cliff_colors = True
            # The shared writer bounds oversized meshes and preserves every vertex channel.
            return cliff
    return dict(positions=built.positions, tris=built.tris, normals=built.normals,
                uvs=uvs, uvs2=uvs2, material=material, tangent_uvs=built.planar)


def write_built(path, built, fmt="cdae", material=MATERIAL, textured=False, tex_px=None,
                *, cliff_frame=None, cliff_surface=None, cliff_texture=None):
    """Write a built tile as .cdae (default) or .dae; returns the file size. textured: the tile
    has its own imagery texture (UV0 = footprint, UV1 = world-locked detail); otherwise UV0 is
    the shared palette coordinate and there is no UV1. tex_px: the texture has a border of
    imagery.gutter(tex_px) texels around the footprint (UV0 is inset to match)."""
    uvs = built.uvs
    if textured:
        uvs = built.planar if tex_px is None else imagery.gutter_uv(built.planar, tex_px)
    uvs2 = built.detail_uvs if textured else None
    if fmt == "cdae":
        geometry = _shape_geometry(built, material, uvs, uvs2, cliff_frame, cliff_surface, cliff_texture)
        return cdae.write(path, **geometry, close=False)    # (terrain: a heightfield)
    dae.write_grid_dae(path, built.positions.ravel(), uvs.ravel(), built.tris.ravel(),
                       material=material, normals=built.normals.ravel(),
                       uvs2=None if uvs2 is None else uvs2.ravel())
    return os.path.getsize(path)


def built_shape(built, material, tex_px=None, packed=None,
                *, cliff_frame=None, cliff_surface=None, cliff_texture=None):
    """The .cdae bytes write_built writes for a textured tile (farrestore: a worker's kept shape, packed=False with a
    placeholder name, the session's name stamped in when it is put back)."""
    uvs = built.planar if tex_px is None else imagery.gutter_uv(built.planar, tex_px)
    geometry = _shape_geometry(built, material, uvs, built.detail_uvs, cliff_frame, cliff_surface, cliff_texture)
    return cdae.encode(**geometry, close=False, open_tris=None, packed=packed)


def write_tile(path, frame, dem, tile, zoom, q=None, ref_zoom=None, fmt="cdae", cancelled=None, layout=V131):
    """Build and write one tile; returns the Built record, or None if cancelled meanwhile."""
    if cancelled is not None and cancelled.is_set():
        return None
    built = build_tile(frame, dem, tile, zoom, q, ref_zoom, layout=layout)
    write_built(path, built, fmt)
    return built


COVER_MARGIN = 0.5          # m: a partial tile's top this far under the block's surface (cover_sink), for the engine's
# terrain triangles between the samples and its distant LOD


def cover_sink(grid, tbbox, heights, bx0, by0, square, margin=COVER_MARGIN):
    """How far (m, >= margin) a far tile must sink to lie under a terrain block everywhere they overlap: the exact cover
    sink of a tile across the block's edge (farfield.lua 'partial', the terrain message's `cover`; the user, 2026-11-21:
    "im driving through the old lod terrain sometimes with the solid ground being under it"), against the block's own
    samples, not the tile's lattice. grid: the tile's [j, i] absolute vertex heights; tbbox its footprint; heights: the
    block's [gy, gx] sample heights (gy = north, sample (gx, gy) at (bx0 + gx * square, by0 + gy * square)). The tile's
    surface at each sample in the overlap is bounded by its cell's bilinear height + |z00 - z10 - z01 + z11| / 4, above
    either diagonal's triangles (and an adaptive mesh's, whose diagonals run through the grid points). None: no
    overlap. Only +, *, abs and max: the same on every machine."""
    g = np.asarray(grid, np.float64)
    n = g.shape[0] - 1
    tx0, ty0, tx1, ty1 = tbbox
    sp = (tx1 - tx0) / n
    N = heights.shape[0]
    gx0 = max(0, int(math.ceil((tx0 - bx0) / square - 1e-9)))
    gx1 = min(N - 1, int(math.floor((tx1 - bx0) / square + 1e-9)))
    gy0 = max(0, int(math.ceil((ty0 - by0) / square - 1e-9)))
    gy1 = min(N - 1, int(math.floor((ty1 - by0) / square + 1e-9)))
    if gx0 > gx1 or gy0 > gy1:
        return None
    u = ((bx0 + np.arange(gx0, gx1 + 1) * square) - tx0) / sp
    i = np.clip(np.floor(u).astype(np.int64), 0, n - 1)
    fu = u - i
    worst = -math.inf
    for r0 in range(gy0, gy1 + 1, 128):          # (rows in chunks: a coarse tile over the whole 1 km block is 1M samples)
        r1 = min(gy1 + 1, r0 + 128)
        v = ((by0 + np.arange(r0, r1) * square) - ty0) / sp
        j = np.clip(np.floor(v).astype(np.int64), 0, n - 1)
        fv = (v - j)[:, None]
        z00, z10 = g[j[:, None], i[None, :]], g[j[:, None], i[None, :] + 1]
        z01, z11 = g[j[:, None] + 1, i[None, :]], g[j[:, None] + 1, i[None, :] + 1]
        bil = z00 * (1 - fu) * (1 - fv) + z10 * fu * (1 - fv) + z01 * (1 - fu) * fv + z11 * fu * fv
        top = bil + np.abs(z00 - z10 - z01 + z11) * 0.25
        worst = max(worst, float((top - heights[r0:r1, gx0:gx1 + 1]).max()))
    return max(0.0, worst) + margin


def group_deltas(group_tiles):
    """(dIn, dOut) of a swap group: how far the new surface rises above the old one at most,
    and how far the old one lies above the new one, evaluated on the finest vertex grid of the
    group (every vertex of both sides). group_tiles: (adds, removes), lists of (Tile, grid); a
    grid's shape gives its tile's cell count."""
    adds, removes = group_tiles
    if not adds or not removes:
        return 0.0, 0.0
    adds = [(t, np.asarray(g, np.float64)) for t, g in adds]
    removes = [(t, np.asarray(g, np.float64)) for t, g in removes]
    sp = min(t.size / (g.shape[0] - 1) for t, g in adds + removes)
    d_in = d_out = 0.0
    for ta, ga in adds:
        ab = ta.bbox
        for tr, gr in removes:
            rb = tr.bbox
            x0, y0, x1, y1 = max(ab[0], rb[0]), max(ab[1], rb[1]), min(ab[2], rb[2]), min(ab[3], rb[3])
            if x0 >= x1 or y0 >= y1:
                continue
            # The intersection of two quadtree tiles is the smaller one: aligned to sp.
            X, Y = np.meshgrid(x0 + np.arange(int(round((x1 - x0) / sp)) + 1) * sp,
                               y0 + np.arange(int(round((y1 - y0) / sp)) + 1) * sp)
            z_new = surface_at(ga, ta.size / (ga.shape[0] - 1), X - ab[0], Y - ab[1])
            z_old = surface_at(gr, tr.size / (gr.shape[0] - 1), X - rb[0], Y - rb[1])
            dz = z_new - z_old
            d_in = max(d_in, float(dz.max()))
            d_out = max(d_out, float(-dz.min()))
    return d_in, d_out


if __name__ == "__main__":
    import sys
    target = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "mod", "beamng_earth")
    print("wrote", write_mod_assets(target))
