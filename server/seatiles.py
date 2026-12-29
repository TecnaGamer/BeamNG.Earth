"""The sea's water tiles near the player: square WaterBlocks that follow the Earth's curve (seacarve.py,
the mod's sea.lua; docs/research/2026-10-13-water-probe.md).

    tiles = plan(frame, x, y, sea_at)     # [Tile]: the anchor frame's sea tiles around (x, y)

A quadtree on a lattice of TILE_MAX squares in the anchor frame: a square is split while the player is
closer than SPLIT_K times its size (down to TILE_MIN), so the tiles are small near the player and large
far away (<= 34 over open sea; 83 tiles cost 3-9 % fps at Sandy Point, 2026-10-13). A leaf is kept when sea_at
says it holds sea. Each tile's surface is the sea level (seacarve.SEA_E) at its centre, its normal the
local vertical there, so its surface is at most (size/2)^2 / 2R off the true sea: 0.17 m at the corners
of 2048 m tiles, 1.3 m at the corners of 8192 m ones (which are >= 6 km away).
"""
import os
from dataclasses import dataclass

import numpy as np
import dnp
import fast

TILE_MIN = 2048.0           # the sea's tiles: 6 inches off the curve at the corners of the smallest
PLAN_SQUARE = 512.0         # the server plans again when the player enters another square of this size
TILE_MAX = 8192.0
SPLIT_K = 0.75              # a square closer to the player than SPLIT_K * its size is split (<= 34 tiles)
RADIUS_M = 8192.0           # tiles within this of the player; beyond, the far tiles' photo
SAMPLES = 64                # sea_at is asked on a SAMPLES x SAMPLES grid per tile (32-128 m apart)
# Land below the sea (the Netherlands' polders, GitHub #8 / #53: a quarter of the country lies under sea level, and a
# tile's WaterBlock floods all of its square): a tile more than SEA_FLOOD_SHARE of which is land more than SEA_FLOOD_M
# under the sea is split, on down to SEA_TILE_FLOOR, where it is kept only when it is mostly sea
SEA_FLOOD_M = 0.3
SEA_FLOOD_FAR_M = 2.0           # ... for the tiles placed by the DEM band (> POLY_TILE_MAX, far): the polders are 2-6 m
                                # under the sea, a coarse DEM's marshes and shores a metre (Manhattan's 28 tiles: 62)
POLY_TILE_MAX = 2048.0          # (seacarve.POLY_TILE_MAX)
SEA_TILE_FLOOR = 64.0
SEA_FLOOR_K = 0.0625            # ... farther away, down to this share of the distance (a 16 km straight shore split to
                                # 128 m all along was 146 tiles; the far shore's strip of sea goes without)
SEA_FLOOD_SHARE = 0.05
SEA_SPLIT_SAMPLES = (16, 64)    # samples per edge of a tile checked for low land: size / 32, within these
SEA_MAX_TILES = 200             # nearest first
# A road below the sea in a cutting (GitHub #1059, #1060: the Brooklyn-Battery Tunnel's Manhattan approach, -1.8 m in the
# DEM, and the Holland Tunnel's, under the 2048 m tile of the harbour beside them) is a strip too narrow for
# SEA_FLOOD_SHARE (0.1-3 % of those tiles' land), and the tile's WaterBlock filled its cutting: a tile with a point of a
# road on land more than LOW_ROAD_M under the sea (low_roads) is split as the polders' are, within LOW_ROAD_RADIUS_M of
# the player (the far tiles stay whole: SEA_MAX_TILES)
LOW_ROADS_ON = os.environ.get("BNE_SEA_LOW_ROADS", "on") != "off"     # (off: the tiles as before)
LOW_ROAD_M = 0.5
LOW_ROAD_STEP_M = 8.0           # m between a road's points looked at
LOW_ROAD_RADIUS_M = 2048.0
LOW_ROAD_SHORE_M = 32.0         # m: a point with sea this near is left out (its SEA_TILE_FLOOR tile is mostly sea and
                                # kept: splitting on to it only made tiles; Manhattan's waterfront, 129 of 283 points)
LOW_ROAD_RAW_M = 5.0            # m: only the points whose raw DEM (raw_at) is under the sea plus this are graded
# A tunnel's road lies further down: one that comes ashore runs under the sea's level for hundreds of metres beneath dry
# land (Fort McHenry's bores, their roofs over that level and their road 4 m under it). The mod cuts the water out of a
# tunnel once its road tile is there (waterguard.lua); on land none belongs there in the first place
LOW_TUNNEL_RAW_M = 12.0         # m: a tunnel under ground lower than this over the sea may lie under its level
LOW_ROAD_TILE_FLOOR = 16.0      # m: a tile is split on to this round such points, at any distance, and only the squares
                                # holding one go: at SEA_TILE_FLOOR the sea in the rest of the square went with them (Fort
                                # McHenry's shore and its ponds: bare seabed, up to 60 m of it)
LOW_TUNNEL_HALF_M = 10.0        # m each side of a tunnel's line that belong to its tube: a tile's edge along it is over it too
SEA_E = 0.0                     # m: the sea surface (seacarve.SEA_E)
EARTH_R = 6371000.0


@dataclass(frozen=True)
class Tile:
    key: str                # "<size>_<i>_<j>": the square's lattice index at its size
    x: float                # centre in the anchor frame (m)
    y: float
    z: float                # the sea level there
    size: float
    nx: float               # the local vertical's tilt (its x and y; z = sqrt(1 - nx^2 - ny^2))
    ny: float

    def to_msg(self):
        return [self.key, round(self.x, 2), round(self.y, 2), round(self.z, 3), self.size,
                round(self.nx, 6), round(self.ny, 6)]


def _dist(x, y, x0, y0, s):
    """Distance from (x, y) to the square [x0, x0 + s] x [y0, y0 + s]."""
    return _native().sea_square_distance((x, y), (x0, y0, s))


def square_of(x, y):
    """The PLAN_SQUARE the player is in: the plans are the same anywhere inside it."""
    return _native().sea_square_of((x, y), PLAN_SQUARE)


def _native():
    fast.require(716, "water tile planning")
    if getattr(fast._ef, "SEA_TILES_ABI", None) != 2:
        raise fast.NativeMissing(f"water tile planning needs SEA_TILES_ABI 2: {fast.REBUILD}")
    return fast._ef


def _sea_area(radius):
    return RADIUS_M if radius is None else radius, TILE_MIN, TILE_MAX, SPLIT_K


def _output(frame, limit):
    import geodesy
    return limit, EARTH_R, type(frame) is geodesy.EnuFrame


def squares(x, y, radius=None):
    """The quadtree leaves around (x, y): [(x0, y0, size)], every point within `radius` (default
    RADIUS_M) of the centre of (x, y)'s TILE_MIN square in exactly one of them."""
    return _native().sea_squares((x, y), _sea_area(radius))


def road_points(frame, lines, step=LOW_ROAD_STEP_M):
    """(n, 2) frame xy every step m along road lines (lon/lat polylines), each line from its start, all lines in one
    pass (a cell set's 15,000 lines in lower Manhattan: ~1 s one line at a time)."""
    ok = [np.asarray(ll, np.float64) for ll in lines]
    ok = [ll for ll in ok if ll.ndim == 2 and len(ll) >= 2]
    if not ok:
        return np.zeros((0, 2))
    n = np.array([len(ll) for ll in ok])
    ll = np.concatenate(ok)
    e, nn, _ = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], np.zeros(len(ll)))
    q = np.c_[np.asarray(e, np.float64).reshape(-1), np.asarray(nn, np.float64).reshape(-1)]
    first = np.r_[0, np.cumsum(n)[:-1]]
    seg = np.r_[0.0, dnp.hypot(*np.diff(q, axis=0).T)]
    seg[first] = 0.0                        # (a line starts afresh)
    arc = np.cumsum(seg)
    length = arc[first + n - 1] - arc[first]
    # the lines laid end to end on one arc with a gap of 2 * step between them: one interpolation for them all
    base = np.r_[0.0, np.cumsum(length + 2.0 * step)[:-1]]
    g = arc - np.repeat(arc[first] - base, n)
    k = np.floor(length / step).astype(np.int64) + 1          # (samples per line: 0, step, ... <= length)
    off = np.r_[0, np.cumsum(k)[:-1]]
    at = (np.arange(int(k.sum())) - np.repeat(off, k)) * step + np.repeat(base, k)
    return np.c_[dnp.interp(at, g, q[:, 0]), dnp.interp(at, g, q[:, 1])]


def low_points(frame, x, y, pts, ground_at, sea_at, raw=None, radius=LOW_ROAD_RADIUS_M, tunnel=None):
    """The road points pts ((n, 2) frame xy: road_points) within radius of (x, y) whose ground (ground_at(lat, lon): as
    graded, a cutting's road) lies more than LOW_ROAD_M under the sea and that have no sea within LOW_ROAD_SHORE_M
    (sea_at(lat, lon) -> bool; a road on a pier the DEM has as water is sea). raw ((n,): the raw DEM at pts, cheaper
    than ground_at; optional): only the points under SEA_E + LOW_ROAD_RAW_M there are graded. tunnel ((n,) bool, with
    raw): the points of a tunnel, taken where the ground over it is under SEA_E + LOW_TUNNEL_RAW_M (its road lies under
    that, not on it), with points LOW_TUNNEL_HALF_M beside them."""
    pts = np.asarray(pts, np.float64).reshape(-1, 2)
    keep = dnp.hypot(pts[:, 0] - x, pts[:, 1] - y) <= radius
    under = np.zeros(len(pts), bool)
    if raw is not None:
        raw = np.asarray(raw, np.float64).reshape(-1)
        if tunnel is not None:
            under = keep & np.asarray(tunnel, bool).reshape(-1) & (raw < SEA_E + LOW_TUNNEL_RAW_M)
        keep &= (raw < SEA_E + LOW_ROAD_RAW_M) | under
    q, under = pts[keep], under[keep]
    if not len(q):
        return q
    la, lo, _ = frame.enu_to_geodetic(q[:, 0], q[:, 1], np.zeros(len(q)))
    la, lo = np.asarray(la, np.float64).reshape(-1), np.asarray(lo, np.float64).reshape(-1)
    low = under.copy()
    if not under.all():
        low[~under] = np.asarray(ground_at(la[~under], lo[~under]), np.float64).reshape(-1) < SEA_E - LOW_ROAD_M
    q, under = q[low], under[low]
    d = LOW_ROAD_SHORE_M
    for dx, dy in ((0.0, 0.0), (d, 0.0), (-d, 0.0), (0.0, d), (0.0, -d), (.7 * d, .7 * d), (-.7 * d, .7 * d),
                   (.7 * d, -.7 * d), (-.7 * d, -.7 * d)):
        if not len(q):
            break
        a, b, _ = frame.enu_to_geodetic(q[:, 0] + dx, q[:, 1] + dy, np.zeros(len(q)))
        dry = ~np.asarray(sea_at(np.asarray(a, np.float64).reshape(-1), np.asarray(b, np.float64).reshape(-1)),
                          bool).reshape(-1)
        q, under = q[dry], under[dry]
    if under.any():
        h = LOW_TUNNEL_HALF_M
        q = np.concatenate([q] + [q[under] + np.array(o) for o in ((h, 0.0), (-h, 0.0), (0.0, h), (0.0, -h))])
    return q


def low_roads(frame, x, y, lines, ground_at, sea_at, raw_at=None, radius=LOW_ROAD_RADIUS_M, step=LOW_ROAD_STEP_M):
    """low_points of road lines (lon/lat polylines: their ground and tunnel parts) every step m (road_points); raw_at
    (lat, lon) -> the raw DEM there, optional."""
    pts = road_points(frame, lines, step)
    raw = None
    if raw_at is not None and len(pts):
        la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], np.zeros(len(pts)))
        raw = raw_at(np.asarray(la, np.float64).reshape(-1), np.asarray(lo, np.float64).reshape(-1))
    return low_points(frame, x, y, pts, ground_at, sea_at, raw, radius)


def plan(frame, x, y, sea_at, radius=None, ground_at=None, low_roads_xy=None, low_floor=LOW_ROAD_TILE_FLOOR):
    """The sea tiles around (x, y) in `frame` (a geodesy.EnuFrame). sea_at(lat, lon, size) -> bool array:
    which sample points of a tile of that size are sea. ground_at(lat, lon, size) -> the ground's heights there
    (None: not checked): a tile with land under the sea in it is split (SEA_FLOOD_M); so is one holding a point of
    low_roads_xy (low_points: roads under the sea, (n, 2) frame xy, or a callable giving them, asked once and only when
    a tile with sea in it would be kept: inland, never), when ground_at is given: down to low_floor, so that the sea round
    the points stays (to SEA_TILE_FLOOR where that made more than SEA_MAX_TILES: the far sea went without)."""
    config = (SAMPLES, SEA_SPLIT_SAMPLES, SEA_E - SEA_FLOOD_M, SEA_E - SEA_FLOOD_FAR_M, POLY_TILE_MAX,
              SEA_FLOOD_SHARE, SEA_TILE_FLOOR, SEA_FLOOR_K, low_floor)
    rows = _native().sea_plan(frame, (x, y), _sea_area(radius), config, _output(frame, SEA_MAX_TILES),
                              sea_at, ground_at, low_roads_xy)
    return [Tile(*row) for row in rows]


# --- lakes and rivers ----------------------------------------------------------------------------------------
LAKE_RADIUS_M = 2000.0      # lake tiles within this of the player (the far tiles carved: L <= 2)
LAKE_TILE_MAX = 512.0
LAKE_TILE_MIN = 64.0
LAKE_TILE_FLOOR = 16.0      # ... split on to this where land under the water's plane would flood (LAKE_FLOOD_SHARE)
LAKE_FLOOD_SHARE = 0.05     # a tile's share of samples that may be land under the water's plane
LAKE_SAMPLES = 24           # samples per tile edge when checking a lake tile
LAKE_FLOOD_M = 0.3          # land inside a lake tile lower than the lake by more than this splits it
                            # (a valley below a dam; the banks themselves are ~ at the lake's level). At 1 m the
                            # tiles of a flat Dutch town's canals flooded its streets 3x the canals' own area
                            # (Petten: 17 ha of land under 6 ha of water tiles, 1.5 ha at 0.3 m; GitHub #8 / #53)
LAKE_MAX_TILES = 120        # nearest first (lakes and wide rivers)
LAKE_DEM_ZOOM = 15
LEVEL_TOL_M = 0.4            # a tile's water is at most this far from its plane (else it is split)


def plan_lakes(frame, x, y, lake_at, ground_at, radius=None):
    """Water tiles for the lakes and rivers around (x, y): lake_at(lat, lon) -> the inland water's level at
    the points (NaN away from it, seacarve.SeaCarver.lake_at), ground_at(lat, lon) -> the DEM there. A square of the
    LAKE_TILE_MAX lattice holding lake water becomes one tile at that level when every other point in it
    is land no lower than the water's plane by more than LAKE_FLOOD_M and the water is within LEVEL_TOL_M
    of that plane (a least-squares fit: a river falls across a tile, which is tilted to match), else it
    is split, down to LAKE_TILE_MIN (kept there when at least half of
    it is water; at the median level). So a reservoir's tile never floods the valley below its dam. Tilted to
    the local vertical like the sea's tiles."""
    area = (LAKE_RADIUS_M if radius is None else radius, PLAN_SQUARE, LAKE_TILE_MAX, 0.0)
    config = (LAKE_SAMPLES, LAKE_TILE_MIN, LAKE_TILE_FLOOR, LAKE_FLOOD_M, LAKE_FLOOD_SHARE, LEVEL_TOL_M,
              dnp.LSTSQ_RANK_TOL)
    rows = _native().lake_plan(frame, (x, y), area, config, _output(frame, LAKE_MAX_TILES), lake_at, ground_at)
    return [Tile(*row) for row in rows]
