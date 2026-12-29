"""Rivers and streams as River objects along their centrelines (the mod's sea.lua; user 2026-10-13: like
the "Downhill Mayhem" map's rivers, whose River objects run down a valley with a node every ~35 m and
push cars along with flowMagnitudePhysics).

    rivers = plan(frame, x, y, cell_water, water_at, dem_at)     # [River] around (x, y)

Overture's water lines (subtype river / stream, class river / stream / canal; not drains, ditches or
intermittent ones) are drawn in the direction of flow, as OSM ways. Ways that continue one another
(one's last point is the next one's first, and only those two meet there) are chained. A chain is
resampled every SPACING_M, and cut into pieces on a PIECE_M lattice of the anchor frame (stable keys:
a piece is made again only when its chain changes). Where the sea, a lake or a river the DEM flattens is
already water as tiles (the sea, lakes; seacarve), the chain is left out. Every river is drawn this way,
wide ones too (flat tiles left holes and steps on sloping rivers, 2026-10-13); seacarve still carves the
beds of the rivers the DEM flattens, so those are deep.

The surface: the DEM in the channel (the lowest of the node and four points CHANNEL_PROBE_M around it),
a running median over MEDIAN_N nodes, never rising downstream (a running minimum along the flow), plus
SURFACE_ABOVE_M; where seacarve carved the bed (level_at), its level + CARVED_ABOVE_M, so the water fills
the cut channel. The width: measured
across the river's outline where Overture has one (seacarve's outline mask), the node moved midway between
the banks, else WIDTH_M by class.
"""
import hashlib
import json
import math
from dataclasses import dataclass

import numpy as np

import fast
import dnp

import mapcells

SUBTYPES = ("river", "stream", "canal")
SKIP_CLASSES = ("drain", "ditch", "fish_pass")
RADIUS_M = 2500.0           # rivers within this of the player
PIECE_M = 1024.0            # pieces on this lattice of the anchor frame
SPACING_M = {"river": 20.0, "stream": 10.0, "canal": 15.0}
WIDTH_M = {"river": 12.0, "stream": 4.0, "canal": 8.0}         # without an outline
WIDTH_MAX_M = 2000.0        # m: wide rivers (the Susquehanna at Harrisburg: ~1 km)
WIDTH_OUTLIER = 4.0         # a node at most this times its river's median width (_nodes)
WIDTH_STEP_M = 4.0          # the banks searched this finely
WIDTH_LOOK = (12, 60)       # samples looked at first, then next (then all the others): _widths
WIDTH_PAD, WIDTH_PAD_M = 1.1, 2.0   # a River this much wider than the bed: no carved edge left uncovered
CHANNEL_PROBE_M = 3.0
MEDIAN_N = 5
SMOOTH_N = 7                # the centre and width also averaged over this many nodes
SURFACE_ABOVE_M = 0.25      # m: the water's surface above the channel's DEM (where nothing is carved)
CARVED_ABOVE_M = 0.05       # m: ... above the carved level (seacarve cuts the bed below it)
DEPTH_M = (1.0, 8.0)        # the River's depth (its volume below the surface): width / 8, clamped
FLOW_MS = {"river": 2.0, "stream": 1.2, "canal": 0.5}          # flowMagnitudePhysics (m/s), downstream
                                                                # (stock rivers: 2-4, waterfalls 5-8)
DEM_ZOOM = 15
# The water keeps off the roads beside it (2026-10-15, Lauterbrunnen valley and Interlaken: a River as wide as the
# river's outline (or WIDTH_M) lay over the valley road beside the stream and the AI drove into it): a node's
# half-width is at most its distance to the nearest road's edge (on-ground pieces: a bridge passes over), less
# ROAD_MARGIN_M, but never under RIVER_MIN_HALF_M.
ROAD_HALF_M = {"motorway": 7.0, "trunk": 6.0, "primary": 5.5, "secondary": 5.0, "tertiary": 4.5,
               "residential": 4.0, "unclassified": 3.5, "service": 3.0, "living_street": 3.0}
ROAD_MARGIN_M = 1.0
RIVER_MIN_HALF_M = 1.5
CLEAR_GRID_M = 64.0


def _river_index():
    fast.require(716, "river road clearance and way chains")
    if getattr(fast._ef, "RIVER_INDEX_ABI", None) != 2:
        raise fast.NativeMissing(f"river index needs RIVER_INDEX_ABI 2: {fast.REBUILD}")
    return fast._ef


class RoadClearance:
    """Distance from points to the nearest road edge (anchor frame), from road segments (x0, y0, x1, y1, half)
    bucketed on a CLEAR_GRID_M grid."""

    def __init__(self, segs):
        self.segs = np.require(segs, np.float64, "CA").reshape(-1, 5)
        self._index = _river_index().RiverRoadGrid(self.segs, CLEAR_GRID_M)

    @property
    def grid(self):
        """The original bucket mapping, materialized only for inspection."""
        return self._index.snapshot()

    @classmethod
    def from_features(cls, frame, feats_list):
        import roads as roadsmod
        segs = _river_index().river_road_segments(frame, feats_list, roadsmod.ground_parts, ROAD_HALF_M)
        return cls(segs)

    def __call__(self, pts, search_m=60.0):
        """The minimum edge distance among road buckets within ceil(search_m / CLEAR_GRID_M), else inf."""
        pts = np.require(pts, np.float64, "CA").reshape(-1, 2)
        return self._index.distances(self.segs, pts, search_m)


@dataclass(frozen=True)
class River:
    key: str
    kind: str               # river / stream / canal
    flow: float             # m/s along the node order
    nodes: tuple            # ((x, y, z, width, depth), ...) in the anchor frame, downstream order

    def to_msg(self):
        return [self.key, self.kind, self.flow, _flow_native().river_node_message(self.nodes)]


def _flow_native():
    fast.require(703, "river selection and pieces")
    if getattr(fast._ef, "RIVER_FLOW_ABI", None) != 1:
        raise fast.NativeMissing(f"river pieces need RIVER_FLOW_ABI 1: {fast.REBUILD}")
    return fast._ef


def underground(f, i):
    """Whether water line i of Features f runs underground by its OSM tags (Overture's source tags): tunnel=yes /
    culvert / ... or location=underground. A river piped under a city (Novosibirsk's Kamenka, under the streets of its
    centre) was drawn as open water and its bed carved: a strip of water lay along the streets (2026-10-25); a culvert
    under a road, a strip across it."""
    tags = f.attrs.get("tags") if hasattr(f, "attrs") else None
    return tags is not None and _flow_native().river_hidden(tags[i], json.loads)


def _kind(sub, cls):
    return _flow_native().river_kind(sub, cls, SUBTYPES, SKIP_CLASSES)


def chains(ways):
    """Ways [(id, kind, lonlat (k, 2))] chained where one continues another (its last point is the
    next one's first and no other way starts or ends there), in flow order: [(ids, kind, lonlat)]."""
    return _river_index().river_chains(ways, np.concatenate)


def _native():
    fast.require(716, "river surfaces")
    if getattr(fast._ef, "RIVER_LINES_ABI", None) != 2:
        raise fast.NativeMissing(f"river surfaces need RIVER_LINES_ABI 2: {fast.REBUILD}")
    return fast._ef


def _resample(xy, step):
    return _native().river_resample(np.require(xy, np.float64, "CA"), step)


def _running_median(v, n):
    return _native().river_smooth(np.require(v, np.float64, "CA"), n, 1)


def plan(frame, x, y, cell_water, water_at, dem_at, outline_at=None, radius=None, level_at=None, road_clear=None):
    """The River pieces around (x, y) in `frame`. cell_water(key) -> the water Features of a map-data cell
    or None (not at hand); water_at(lat, lon) -> depth > 0 where seacarve's tiles already are water;
    dem_at(lat, lon) -> the DEM; outline_at(lat, lon) -> True inside a river outline (None: widths by
    class); level_at(lat, lon) -> the carved river level there (seacarve: the same the bed is cut to;
    NaN where none: the DEM rule); road_clear(points) -> the distance to the nearest road edge (RoadClearance;
    None: widths as measured)."""
    player = (x, y, RADIUS_M if radius is None else radius, PIECE_M)
    providers = (cell_water, water_at, dem_at, outline_at, level_at, road_clear)
    geometry = (chains, _resample, _nodes, _confluences, _pieces)
    return _flow_native().river_flow_plan(frame, player, providers, geometry, mapcells.cells_for_bbox, json.loads,
                                          (SUBTYPES, SKIP_CLASSES), SPACING_M)


def _confluences(rivers):
    """Where a river runs into a wider one (or a stream into a river), its nodes inside the other's ribbon
    are left out (two
    Rivers over each other: their ripples flow two ways, 2026-10-13); the wider one carries the water."""
    channels = [(rv["kind"], rv["ids"], np.require(rv["centre"], np.float64, "CA"),
                 np.require(rv["width"], np.float64, "CA")) for rv in rivers]
    for rv, mask in zip(rivers, _native().river_confluences(channels)):
        rv["into"] |= mask


def _banks(kind):
    return WIDTH_M[kind], WIDTH_MAX_M, WIDTH_STEP_M, MEDIAN_N, SMOOTH_N, WIDTH_LOOK


def _nodes(frame, ids, kind, pts, water_at, dem_at, outline_at, level_at=None, road_clear=None):
    """A chain's nodes: centre, surface z, width, depth, and where it is in tiled water already ("wet")."""
    bed = (WIDTH_OUTLIER, DEPTH_M, (WIDTH_PAD, WIDTH_PAD_M), (ROAD_MARGIN_M, RIVER_MIN_HALF_M), CARVED_ABOVE_M)
    centre, z, width, depth, wet = _native().river_nodes(
        frame, np.require(pts, np.float64, "CA"), water_at, dem_at, outline_at, level_at, road_clear,
        (CHANNEL_PROBE_M, SURFACE_ABOVE_M), _banks(kind), bed)
    return {"ids": ids, "kind": kind, "pts": pts, "centre": pts if centre is None else centre, "z": z,
            "width": width, "depth": depth, "wet": wet, "into": np.zeros(len(pts), bool)}


def _pieces(rv, x, y, r):
    kind = rv["kind"]
    rows = _flow_native().river_piece_rows(rv, (x, y, r, PIECE_M), hashlib.sha1)
    return [River(key, kind, FLOW_MS[kind], nodes) for key, nodes in rows]


def _lalo(frame, xy):
    la, lo = _native().river_lalo(frame, np.require(xy, np.float64, "CA"))
    return np.asarray(la), np.asarray(lo)


def _widths(frame, kind, pts, outline_at):
    """(width, centre) at every node: across the river's outline where the node is in one (its centre
    moved midway between the banks: a centreline need not be in the middle), else WIDTH_M by class."""
    w, centre = _native().river_widths(frame, np.require(pts, np.float64, "CA"), outline_at, _banks(kind))
    return w, pts if centre is None else centre


def _smooth(v):
    """A running median, then a running mean over SMOOTH_N nodes: a centre or a width that changes from
    node to node folds a River's surface over itself (stretched, streaky texture, 2026-10-13)."""
    return _native().river_smooth(np.require(v, np.float64, "CA"), MEDIAN_N, SMOOTH_N)
