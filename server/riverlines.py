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


class RoadClearance:
    """Distance from points to the nearest road edge (anchor frame), from road segments (x0, y0, x1, y1, half)
    bucketed on a CLEAR_GRID_M grid."""

    def __init__(self, segs):
        self.segs = np.asarray(segs, np.float64).reshape(-1, 5)
        self.grid = {}
        g = CLEAR_GRID_M
        for k, (x0, y0, x1, y1, hw) in enumerate(self.segs):
            for gx in range(int(math.floor((min(x0, x1) - hw) / g)), int(math.floor((max(x0, x1) + hw) / g)) + 1):
                for gy in range(int(math.floor((min(y0, y1) - hw) / g)), int(math.floor((max(y0, y1) + hw) / g)) + 1):
                    self.grid.setdefault((gx, gy), []).append(k)

    @classmethod
    def from_features(cls, frame, feats_list):
        import roads as roadsmod
        segs = []
        for f in feats_list:
            if f is None or len(f) == 0 or f.attrs.get("class") is None:
                continue
            classes = f.attrs["class"]
            for i in range(len(f)):
                hw = ROAD_HALF_M.get(str(classes[i]))
                if hw is None:
                    continue
                for part in roadsmod.ground_parts(f, i):
                    ll = np.asarray(part, np.float64)
                    if len(ll) < 2:
                        continue
                    e, n, _ = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], np.zeros(len(ll)))
                    e, n = np.asarray(e), np.asarray(n)
                    for a in range(len(ll) - 1):
                        segs.append((e[a], n[a], e[a + 1], n[a + 1], hw))
        return cls(segs)

    def __call__(self, pts, search_m=60.0):
        """The distance (m) from each point (n, 2) to the nearest road edge within search_m (else inf)."""
        pts = np.asarray(pts, np.float64).reshape(-1, 2)
        out = np.full(len(pts), np.inf)
        g = CLEAR_GRID_M
        r = int(math.ceil(search_m / g))
        for k, (px, py) in enumerate(pts):
            gx, gy = int(math.floor(px / g)), int(math.floor(py / g))
            cand = set()
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    cand.update(self.grid.get((gx + dx, gy + dy), ()))
            if not cand:
                continue
            s_ = self.segs[sorted(cand)]
            ax, ay, bx, by, hw = s_.T
            vx, vy = bx - ax, by - ay
            L2 = np.maximum(vx * vx + vy * vy, 1e-9)
            t = np.clip(((px - ax) * vx + (py - ay) * vy) / L2, 0.0, 1.0)
            d = dnp.hypot(ax + t * vx - px, ay + t * vy - py) - hw
            out[k] = max(0.0, float(d.min()))
        return out


@dataclass(frozen=True)
class River:
    key: str
    kind: str               # river / stream / canal
    flow: float             # m/s along the node order
    nodes: tuple            # ((x, y, z, width, depth), ...) in the anchor frame, downstream order

    def to_msg(self):
        return [self.key, self.kind, self.flow,
                [[round(x, 2), round(y, 2), round(z, 2), round(w, 1), round(d, 1)] for x, y, z, w, d in self.nodes]]


def underground(f, i):
    """Whether water line i of Features f runs underground by its OSM tags (Overture's source tags): tunnel=yes /
    culvert / ... or location=underground. A river piped under a city (Novosibirsk's Kamenka, under the streets of its
    centre) was drawn as open water and its bed carved: a strip of water lay along the streets (2026-10-25); a culvert
    under a road, a strip across it."""
    tags = f.attrs.get("tags") if hasattr(f, "attrs") else None
    if tags is None:
        return False
    t = tags[i]
    if not isinstance(t, str) or ('"tunnel"' not in t and '"location"' not in t):
        return False
    try:
        d = json.loads(t)
    except ValueError:
        return False
    if not isinstance(d, dict):
        return False
    return (str(d.get("tunnel", "no")).strip().lower() not in ("no", "")
            or str(d.get("location", "")).strip().lower() == "underground")


def _kind(sub, cls):
    if cls in SKIP_CLASSES or sub not in SUBTYPES:
        return None
    if sub == "canal":
        return "canal" if cls == "canal" else None
    return "river" if sub == "river" else "stream"


def chains(ways):
    """Ways [(id, kind, lonlat (k, 2))] chained where one continues another (its last point is the
    next one's first and no other way starts or ends there), in flow order: [(ids, kind, lonlat)]."""
    def key(p):
        return (round(float(p[0]), 7), round(float(p[1]), 7))
    starts, ends = {}, {}
    for w in ways:
        starts.setdefault(key(w[2][0]), []).append(w)
        ends.setdefault(key(w[2][-1]), []).append(w)

    def next_of(w):
        k = key(w[2][-1])
        s = starts.get(k, [])
        if len(s) == 1 and len(ends.get(k, [])) == 1 and s[0][1] == w[1] and s[0] is not w:
            return s[0]
        return None
    has_prev = set()
    for w in ways:
        n = next_of(w)
        if n is not None:
            has_prev.add(n[0])
    out, used = [], set()
    for w in sorted(ways, key=lambda w: w[0]):
        if w[0] in has_prev or w[0] in used:
            continue
        ids, pts, cur = [], [], w
        while cur is not None and cur[0] not in used:
            used.add(cur[0])
            ids.append(cur[0])
            pts.append(cur[2] if not pts else cur[2][1:])
            cur = next_of(cur)
        out.append((tuple(ids), w[1], np.concatenate(pts)))
    for w in ways:                      # loops (every way has a predecessor): each way alone
        if w[0] not in used:
            out.append(((w[0],), w[1], w[2]))
    return out


def _native():
    fast.require(703, "river surfaces")
    if getattr(fast._ef, "RIVER_LINES_ABI", None) != 1:
        raise fast.NativeMissing(f"river surfaces need RIVER_LINES_ABI 1: {fast.REBUILD}")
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
    r = RADIUS_M if radius is None else radius
    la0, lo0, _ = frame.enu_to_geodetic(x - r, y - r, 0.0)
    la1, lo1, _ = frame.enu_to_geodetic(x + r, y + r, 0.0)
    try:
        keys = mapcells.cells_for_bbox(float(la0), float(lo0), float(la1), float(lo1), max_cells=256)
    except ValueError:
        return []
    ways, seen = [], set()
    for k in keys:
        f = cell_water(k)
        if f is None:
            continue
        for i in np.flatnonzero(f.kind == 2):
            kind = _kind(str(f.attrs["subtype"][i]), str(f.attrs.get("class", [""] * len(f.kind))[i]))
            if kind is None or bool(f.attrs.get("is_intermittent", np.zeros(len(f.kind), bool))[i]) \
                    or underground(f, i):
                continue
            gid = str(f.ids[i])
            if gid in seen:
                continue
            seen.add(gid)
            for part in f.parts(i):
                for ring in part:
                    if len(ring) >= 2:
                        ways.append((gid, kind, np.asarray(ring, np.float64)))
    rivers = []
    for ids, kind, ll in chains(ways):
        e, n, _ = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], np.zeros(len(ll)))
        xy = np.stack([np.asarray(e), np.asarray(n)], -1)
        if dnp.hypot(xy[:, 0] - x, xy[:, 1] - y).min() > r + PIECE_M:
            continue
        pts, _ = _resample(xy, SPACING_M[kind])
        rivers.append(_nodes(frame, ids, kind, pts, water_at, dem_at, outline_at, level_at, road_clear))
    _confluences(rivers)
    out = []
    for rv in rivers:
        out += _pieces(rv, x, y, r)
    return out


def _confluences(rivers):
    """Where a river runs into a wider one (or a stream into a river), its nodes inside the other's ribbon
    are left out (two
    Rivers over each other: their ripples flow two ways, 2026-10-13); the wider one carries the water."""
    channels = [(rv["kind"], rv["ids"], np.require(rv["centre"], np.float64, "CA"),
                 np.require(rv["width"], np.float64, "CA")) for rv in rivers]
    for rv, mask in zip(rivers, _native().river_confluences(channels)):
        rv["into"] |= mask


def _banks(kind):
    return WIDTH_M[kind], WIDTH_MAX_M, WIDTH_STEP_M, MEDIAN_N, SMOOTH_N


def _nodes(frame, ids, kind, pts, water_at, dem_at, outline_at, level_at=None, road_clear=None):
    """A chain's nodes: centre, surface z, width, depth, and where it is in tiled water already ("wet")."""
    bed = (WIDTH_OUTLIER, DEPTH_M, (WIDTH_PAD, WIDTH_PAD_M), (ROAD_MARGIN_M, RIVER_MIN_HALF_M), CARVED_ABOVE_M)
    centre, z, width, depth, wet = _native().river_nodes(
        frame, np.require(pts, np.float64, "CA"), water_at, dem_at, outline_at, level_at, road_clear,
        (CHANNEL_PROBE_M, SURFACE_ABOVE_M), _banks(kind), bed)
    return {"ids": ids, "kind": kind, "pts": pts, "centre": pts if centre is None else centre, "z": z,
            "width": width, "depth": depth, "wet": wet, "into": np.zeros(len(pts), bool)}


def _pieces(rv, x, y, r):
    ids, kind, pts, centre, z, width, depth = (rv[k] for k in ("ids", "kind", "pts", "centre", "z", "width",
                                                               "depth"))
    near = dnp.hypot(pts[:, 0] - x, pts[:, 1] - y) <= r + PIECE_M / 2
    gone = rv["wet"] | rv["into"]       # a lake, the sea or a wider river carries the water there
    keep = ~gone & near
    # one node on into the water it flows into (and out of), so they meet without a gap
    ext = keep.copy()
    ext[1:] |= keep[:-1] & gone[1:] & near[1:]
    ext[:-1] |= keep[1:] & gone[:-1] & near[:-1]
    keep = ext
    sq = np.floor(pts / PIECE_M).astype(np.int64)
    out = []
    base = hashlib.sha1("|".join(ids).encode()).hexdigest()[:10]
    i, n = 0, len(pts)
    while i < n:
        if not keep[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and keep[j + 1] and tuple(sq[j + 1]) == tuple(sq[i]):
            j += 1
        # the piece and the first node of the next: they share a node, never a segment (two Rivers over
        # the same stretch drew by turns as the camera moved, 2026-10-13)
        a, b = i, (j + 1 if (j + 1 < n and keep[j + 1]) else j)
        if b > a:
            nodes = tuple((float(centre[k, 0]), float(centre[k, 1]), float(z[k]), float(width[k]), float(depth[k]))
                          for k in range(a, b + 1))
            # the key names the piece and its nodes: a piece whose nodes changed is made again by the mod
            h = hashlib.sha1(repr([tuple(round(v, 1) for v in nd) for nd in nodes]).encode()).hexdigest()[:6]
            out.append(River(f"R{base}_{sq[i][0]}_{sq[i][1]}_{i}_{h}", kind, FLOW_MS[kind], nodes))
        i = j + 1
    return out


def _widths(frame, kind, pts, outline_at):
    """(width, centre) at every node: across the river's outline where the node is in one (its centre
    moved midway between the banks: a centreline need not be in the middle), else WIDTH_M by class."""
    w, centre = _native().river_widths(frame, np.require(pts, np.float64, "CA"), outline_at, _banks(kind))
    return w, pts if centre is None else centre


def _smooth(v):
    """A running median, then a running mean over SMOOTH_N nodes: a centre or a width that changes from
    node to node folds a River's surface over itself (stretched, streaky texture, 2026-10-13)."""
    return _native().river_smooth(np.require(v, np.float64, "CA"), MEDIAN_N, SMOOTH_N)
