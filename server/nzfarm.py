"""New Zealand's farm fences and shelter belts (the user, 2026-12-21: "farmlands need fencing. NZ has 5 or 7 wire farm
fences"; "the gaps need to be filled ... shelterbelts").

Fences: a post and wire fence of 5 wires, or 7 with battens, along
- the LINZ Topo50 fence lines (linz.py: Land Information New Zealand, CC BY 4.0), the paddock fences, and
- both sides of the country's roads through farmland (none of the LINZ lines runs along a road: 2 % of them are
  within 40 m of one): the road reserve's boundary, FENCE_OFF_M beyond the road's edge, where the land cover on both
  sides is grass or crop; none within WorldCover's built-up land, and a gap where a track or a side road crosses.
Drawn as extra meshes of the road tile's buildings (buildings.road_tile): render only, no collision, posts every
SPAN_M with the wires as thin double-sided ribbons between them. Posts stand where the line's own length puts them
(from its start, not the tile's), so a fence crossing a tile's edge meets itself.

Shelter belts: rows of tall trees, BELT_STEP_M apart, along the LINZ shelter belt lines (belt_items, vegetation.py);
the canopy model sees only about a third of a real belt's trees, so a tree within BELT_NEAR_M of a canopy one is left
out.
"""
import math

import numpy as np

import dmath
import dnp
import linz


# the fence
SPAN_M = 5.0
WIRES_5 = (0.30, 0.50, 0.72, 0.92, 1.10)         # heights of the wires (m over the ground)
WIRES_7 = (0.15, 0.30, 0.47, 0.65, 0.83, 1.00, 1.15)
SEVEN_SHARE = 0.4                                # the share of the fences that are 7-wire (post and batten)
POST_H, POST_SINK, POST_R, STRAINER_R, STRAINER_H = 1.25, 0.25, 0.055, 0.09, 1.45
BATTEN_R, BATTENS = 0.016, 3
WIRE_HALF_H = 0.009                              # a wire ribbon's half height
STRAINER_DEG = 25.0                              # a bend this sharp gets a strainer post
POST_RGB = ((0.50, 0.40, 0.30), (0.44, 0.35, 0.27), (0.56, 0.47, 0.36))      # weathered treated pine, three ages
WIRE_RGB = (0.66, 0.68, 0.70)                    # galvanised
FENCE_OFF_M = 5.5                                # a road's fence stands this far past its drawn edge ...
FENCE_MIN_OFF_M = 9.0                            # ... and no nearer than this to its centreline
ROAD_CLASSES = ("trunk", "primary", "secondary", "tertiary", "unclassified")
ACCESS_GAP_M = 3.5                               # no fence within this of a track or a side road's line
ROAD_CLEAR_M = 3.0                               # a paddock fence stops this far from a road's edge
FARM_LAND = (30, 40)                             # WorldCover grass, crop
MAX_PARTS_VERTS = 60000

# the belts
BELT_STEP_M = 4.0
BELT_NEAR_M = 3.0
BELT_H = (11.0, 18.0)


def _len(d):
    """The lengths of the rows of d (n, 2)."""
    d = np.asarray(d, np.float64)
    return dnp.hypot(d[:, 0], d[:, 1])


def _hash(*vals):
    """A deterministic number in [0, 1) from integers and strings (no per-process hash)."""
    h = 1469598103934665603
    for v in vals:
        for b in str(v).encode():
            h = ((h ^ b) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    h ^= h >> 31
    h = (h * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
    return (h >> 11) / float(1 << 53)


def _stations(xy):
    """Distances along polyline xy (n, 2) of its posts: from its start every SPAN_M (a little less, the last span
    even), with a post at each vertex that bends by STRAINER_DEG or more. (stations, strainer flags)."""
    seg = _len(np.diff(xy, axis=0))
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(cum[-1])
    if total < 1.0:
        return np.zeros(0), np.zeros(0, bool)
    n = max(1, int(math.ceil(total / SPAN_M)))
    st = list(np.linspace(0.0, total, n + 1))
    strain = [True] + [False] * (n - 1) + [True]
    d = np.diff(xy, axis=0) / np.maximum(seg, 1e-9)[:, None]
    for i in range(1, len(xy) - 1):
        c = float(np.clip(dnp.dot(d[i - 1], d[i]), -1.0, 1.0))
        if dmath.degrees(dmath.acos(c)) >= STRAINER_DEG:
            j = int(np.argmin(np.abs(np.array(st) - cum[i])))
            if abs(st[j] - cum[i]) > 0.6:
                p = int(np.searchsorted(np.array(st), cum[i]))      # (in its place along the line: the wires follow it)
                st.insert(p, float(cum[i]))
                strain.insert(p, True)
            else:
                strain[j] = True
    return np.array(st), np.array(strain, bool)


def _along(xy, st):
    """The points of polyline xy at distances st along it."""
    seg = _len(np.diff(xy, axis=0))
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    st = np.clip(st, 0.0, cum[-1])
    k = np.clip(np.searchsorted(cum, st, side="right") - 1, 0, len(seg) - 1)
    t = (st - cum[k]) / np.maximum(seg[k], 1e-9)
    return xy[k] + (xy[k + 1] - xy[k]) * t[:, None]


def _near(points, a_, d_, l2, half=None):
    """Distance (n,) from each of points (n, 2) to the nearest of the segments (a_, d_, l2); half: the segments' half
    widths, (distance, the nearest one's half width)."""
    if not len(a_) or not len(points):
        far = np.full(len(points), np.inf)
        return far if half is None else (far, np.zeros(len(points)))
    import fast
    fast.require(240, "nearest_segments")
    k, dist, _q = fast._ef.nearest_segments(np.ascontiguousarray(points, np.float64), a_, d_, l2)
    return np.asarray(dist) if half is None else (np.asarray(dist), np.asarray(half)[np.asarray(k)])


def _segments(lines):
    """(a_, d_, l2) of a list of polylines [(n, 2)]."""
    pts = [np.asarray(p, np.float64) for p in lines if len(p) >= 2]
    if not pts:
        z = np.zeros((0, 2))
        return z, z, np.zeros(0)
    a_ = np.ascontiguousarray(np.concatenate([p[:-1] for p in pts]))
    d_ = np.ascontiguousarray(np.concatenate([p[1:] - p[:-1] for p in pts]))
    return a_, d_, np.ascontiguousarray(np.maximum((d_ * d_).sum(1), 1e-12))


def _offset(xy, off):
    """Polyline xy offset to its left by off (negative: right), vertex normals averaged."""
    d = np.diff(xy, axis=0)
    d = d / np.maximum(_len(d), 1e-9)[:, None]
    nrm = np.zeros_like(xy)
    nrm[:-1] += np.column_stack([-d[:, 1], d[:, 0]])
    nrm[1:] += np.column_stack([-d[:, 1], d[:, 0]])
    nrm /= np.maximum(_len(nrm), 1e-9)[:, None]
    return xy + nrm * off


class Fence:
    """One fence line to build: its points (n, 2) in the anchor frame, and its look."""

    def __init__(self, xy, ident, source):
        self.xy, self.source, self.ident = np.asarray(xy, np.float64), source, ident
        u = _hash(ident)
        self.wires = WIRES_7 if u < SEVEN_SHARE else WIRES_5
        self.post = POST_RGB[int(_hash(ident, "post") * len(POST_RGB))]


def linz_fences(cache_dir, frame, box, margin=20.0):
    """The LINZ fence lines near box (x0, y0, x1, y1) in the anchor frame, as Fences."""
    x0, y0, x1, y1 = box
    la, lo, _ = frame.enu_to_geodetic(np.array([x0 - margin, x1 + margin]), np.array([y0 - margin, y1 + margin]), 0.0)
    out = []
    for ln in linz.lines(cache_dir, "fences", float(min(la)), float(min(lo)), float(max(la)), float(max(lo))):
        e, n, _u = frame.geodetic_to_enu(ln[:, 1], ln[:, 0], np.zeros(len(ln)))
        xy = np.column_stack([e, n])
        if xy[:, 0].max() >= x0 - margin and xy[:, 0].min() <= x1 + margin and xy[:, 1].max() >= y0 - margin \
                and xy[:, 1].min() <= y1 + margin:
            out.append(Fence(xy, f"{ln[0][0]:.5f},{ln[0][1]:.5f},{len(ln)}", "linz"))
    return out


def roadside_fences(frame, roads, box, cover, margin=20.0):
    """Fences along both sides of the roads of RoadLines `roads` (anchor frame, tile origin offset undone by the caller:
    roads.lines are in the frame) that run through farmland (cover(lon, lat) -> WorldCover classes). A fence is named by
    its road's lon / lat, not its place in the frame: every tile has a frame of its own, and a fence that crosses an
    edge must look the same on both sides. A road that two map cells hold is taken once."""
    x0, y0, x1, y1 = box
    out, seen = [], set()
    for k, (xy, half, cls) in enumerate(roads):
        if cls not in ROAD_CLASSES or len(xy) < 2:
            continue
        if xy[:, 0].max() < x0 - margin or xy[:, 0].min() > x1 + margin or xy[:, 1].max() < y0 - margin \
                or xy[:, 1].min() > y1 + margin:
            continue
        la, lo, _u = frame.enu_to_geodetic(xy[[0, -1], 0], xy[[0, -1], 1], np.zeros(2))
        ident = f"road,{float(lo[0]):.7f},{float(la[0]):.7f}"
        whole = (ident, f"{float(lo[1]):.7f},{float(la[1]):.7f}", len(xy))
        if whole in seen:
            continue
        seen.add(whole)
        off = max(FENCE_MIN_OFF_M, (half if half else 3.5) + FENCE_OFF_M)
        for side in (1.0, -1.0):
            line = _offset(xy, side * off)
            out.append(Fence(line, f"{ident},{side}", "road"))
    return out


def _farm(frame, pts, cover):
    """Whether the land cover at points (n, 2) is farmland, per point."""
    la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], np.zeros(len(pts)))
    la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
    c = cover(lo, la)
    return np.isin(c, FARM_LAND)


def _rod(m, p0, p1, r, mat):
    """A straight rod of radius r from p0 to p1 with four faces (a post, a batten): buildings' _rod, whose own copy this
    is so that the fences do not rest on the verandahs' patch."""
    import buildings as B
    p0, p1 = np.asarray(p0, np.float64), np.asarray(p1, np.float64)
    ax, ay, az = (float(v) for v in p1 - p0)
    length = math.sqrt(ax * ax + ay * ay + az * az)
    if length < 1e-6:
        return
    ax, ay, az = ax / length, ay / length, az / length
    flat = math.sqrt(ax * ax + ay * ay)
    if flat < 1e-6:
        u, w = (1.0, 0.0, 0.0), (0.0, 1.0 if az > 0 else -1.0, 0.0)
    else:
        u = (-ay / flat, ax / flat, 0.0)                                # across the rod, level
        w = (ay * u[2] - az * u[1], az * u[0] - ax * u[2], ax * u[1] - ay * u[0])     # axis x u
    ring = [np.array([(u[k] * c + w[k] * s) * r for k in range(3)]) for c, s in ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))]
    for i in range(4):
        a, b = ring[i], ring[(i + 1) % 4]
        m.quad(tuple(p0 + a), tuple(p0 + b), tuple(p1 + b), tuple(p1 + a), *B.SOFFIT_UV, mat)


def tile_meshes(frame, box, fences, ground, roads, access, rings, cover, mats):
    """[mesh] (buildings.build()'s tuples) of the fences of fences (Fence list) whose spans have their middle in box
    (x0, y0, x1, y1), anchor frame, positions relative to the box's corner. ground(lat, lon): the ground's height;
    roads: (a_, d_, l2, half) of the roads a paddock fence must not cross; access: (a_, d_, l2) of the tracks and side
    roads it leaves a gap at; rings: [(x0, y0, x1, y1)] of the buildings; cover(lon, lat): WorldCover classes or None;
    mats: buildings' (post-look function, wire material)."""
    import buildings as B
    import geotiles
    x0, y0, x1, y1 = box
    halves = roads[3] if len(roads) > 3 else np.full(len(roads[0]), 3.5)
    parts, m = [], B.Mesh()
    post_mat, wire_mat = mats

    def flush():
        nonlocal m
        if m.n:
            P, UV, T, M, C = m.arrays()
            parts.append((P, UV, T, M, B.MATERIALS, C))
        m = B.Mesh()

    for fence in fences:
        xy = fence.xy
        st, strain = _stations(xy)
        if len(st) < 2:
            continue
        pts = _along(xy, st)
        mid = (pts[:-1] + pts[1:]) / 2
        keep = np.asarray(geotiles.box_owns(box, mid[:, 0], mid[:, 1]), bool)        # (each span in one tile)
        if not keep.any():
            continue
        # (where the fence does not stand: over a road, at a track's mouth, in a building, off farmland)
        d_road, half = _near(mid, roads[0], roads[1], roads[2], halves)
        if fence.source == "linz":
            keep &= d_road > ROAD_CLEAR_M + np.maximum(half, 3.5)
        else:
            keep &= d_road > np.maximum(half + ROAD_CLEAR_M, FENCE_MIN_OFF_M - 2.5)     # (a junction: another road close by)
            keep &= _near(mid, access[0], access[1], access[2]) > ACCESS_GAP_M
            keep &= _farm(frame, mid, cover) & _farm(frame, pts[:-1], cover) & _farm(frame, pts[1:], cover)
        for bx0, by0, bx1, by1 in rings:
            keep &= ~((mid[:, 0] > bx0 - 2.0) & (mid[:, 0] < bx1 + 2.0) & (mid[:, 1] > by0 - 2.0) & (mid[:, 1] < by1 + 2.0))
        # (a gate's gap every so often in a long road fence: a driveway the map does not have)
        if fence.source == "road":
            gap = np.floor(st[:-1] / 5.0 + _hash(fence.ident, "gate") * 50.0) % 60 == 0
            keep &= ~gap
        if not keep.any():
            continue
        la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], np.zeros(len(pts)))
        _a, _b, z = frame.geodetic_to_enu(la, lo, np.asarray(ground(la, lo), np.float64))
        z = np.asarray(z, np.float64)
        o = np.array([x0, y0])
        pm = post_mat(fence.post)
        post_used = set()
        for i in np.flatnonzero(keep):
            a, b = pts[i] - o, pts[i + 1] - o
            for j, p in ((i, a), (i + 1, b)):
                if j in post_used:
                    continue
                post_used.add(j)
                big = bool(strain[j])
                r, h = (STRAINER_R, STRAINER_H) if big else (POST_R, POST_H)
                _rod(m, (p[0], p[1], z[j] - POST_SINK), (p[0], p[1], z[j] + h), r, pm)
            for h in fence.wires:
                za, zb = z[i] + h, z[i + 1] + h
                w = (a[0], a[1], za - WIRE_HALF_H), (b[0], b[1], zb - WIRE_HALF_H), \
                    (b[0], b[1], zb + WIRE_HALF_H), (a[0], a[1], za + WIRE_HALF_H)
                m.quad(*w, *B.SOFFIT_UV, wire_mat)
                m.quad(*w[::-1], *B.SOFFIT_UV[::-1], wire_mat)
            if len(fence.wires) == len(WIRES_7):
                d = (b - a)
                for t in np.linspace(0.0, 1.0, BATTENS + 2)[1:-1]:
                    p = a + d * t
                    zz = z[i] + (z[i + 1] - z[i]) * t
                    _rod(m, (p[0], p[1], zz - 0.05), (p[0], p[1], zz + fence.wires[-1] + 0.04), BATTEN_R, pm)
            if m.n > MAX_PARTS_VERTS - 4000:        # (after each span: one long fence alone can pass the 16-bit limit)
                flush()
    flush()
    return parts


def tile_parts(frame, tx, ty, md, ground, items):
    """The meshes of road tile (tx, ty)'s farm fences (tile_meshes), [] where there are none: outside New Zealand, with
    no LINZ key (linz.ON) or beyond the tile's parts. items: the tile's buildings (their outlines keep the fences out)."""
    if not linz.ON and not linz._rejected_at[0]:         # (no key: nothing else is looked at)
        return []
    import buildings as B
    import roads
    box = roads.tile_bbox(tx, ty)
    x0, y0, x1, y1 = box
    la, lo, _ = frame.enu_to_geodetic((x0 + x1) / 2, (y0 + y1) / 2, 0.0)
    if not linz.in_nz(float(la), float(lo)) or not linz.active():
        return []
    cds = [md.cell(k, layers=("roads", "landcover"), kind="demand") for k in roads.cells_of_tile(frame, tx, ty, margin=40.0)]
    layers = [c.layers.get("roads") for c in cds]
    origin, size = np.array([x0, y0]), max(x1 - x0, y1 - y0)
    roads_list = []
    for cls in ROAD_CLASSES:
        rl = B.road_lines(frame, layers, x0, y0, margin=60.0, size=size, classes=(cls,))
        roads_list += [(np.asarray(xy) + origin, half, cls) for xy, half in zip(rl, rl.half)]
    other = B.road_lines(frame, layers, x0, y0, margin=60.0, size=size, classes=("residential", "living_street"))
    crossing = [xy for xy, _h, _c in roads_list] + [np.asarray(xy) + origin for xy in other]
    widths = [half for _xy, half, _c in roads_list] + list(other.half)
    halves = [np.full(len(xy) - 1, half or 3.5) for xy, half in zip(crossing, widths) if len(xy) >= 2]
    access = [np.asarray(xy) + origin for xy in B.road_lines(frame, layers, x0, y0, margin=60.0, size=size,
                                                              classes=("service", "track"))]
    rasters = [c.layers.get("landcover") for c in cds if c.layers.get("landcover") is not None]

    def cover(lon, lat):
        out = np.zeros(np.shape(lon), np.uint8)
        for r in rasters:
            v = r.sample(lon, lat)
            out = np.where(out == 0, v, out).astype(np.uint8)
        return out

    fences = linz_fences(getattr(md, "cache_dir", None), frame, box) + roadside_fences(frame, roads_list, box, cover)
    if not fences:
        return []
    rings = [(float(s.ring[:, 0].min() + x0), float(s.ring[:, 1].min() + y0), float(s.ring[:, 0].max() + x0),
              float(s.ring[:, 1].max() + y0)) for s, _a, _b in (items or [])]
    looks = B._Looks("nzfarm")
    wire = looks[B.custom_look(B.LOOKS[B.SOFFIT_MAT][0], WIRE_RGB)]
    return tile_meshes(frame, box, fences, ground,
                       _segments(crossing) + (np.concatenate(halves) if halves else np.zeros(0),), _segments(access), rings, cover,
                       (lambda rgb: looks[B.custom_look(B.LOOKS[B.SOFFIT_MAT][0], rgb)], wire))


def no_collision():
    """A collision mesh of nothing (one sliver far under the ground): the tile's drawn meshes then only render."""
    import buildings as B
    m = B.Mesh()
    mat = B._Looks("nzfarm")[B.custom_look(B.LOOKS[B.SOFFIT_MAT][0], WIRE_RGB)]
    m.tri((0.0, 0.0, -900.0), (0.01, 0.0, -900.0), (0.0, 0.01, -900.0), *B.SOFFIT_UV[:3], mat)
    P, UV, T, M, C = m.arrays()
    return P, UV, T, M, B.MATERIALS, C


def belt_items(cache_dir, bounds, canopy_xy=None):
    """The shelter belts' trees of the cell with lon / lat bounds (lon0, lat0, lon1, lat1): (lon, lat, height, radius,
    yaw, rank, scale, tall) arrays (numpy) along each LINZ belt line, BELT_STEP_M apart from the line's start (so a belt
    crossing a cell's edge meets itself), the ones inside the cell; None where there are none."""
    lon0, lat0, lon1, lat1 = bounds
    out = []
    for ln in linz.lines(cache_dir, "belts", lat0 - 0.001, lon0 - 0.001, lat1 + 0.001, lon1 + 0.001):
        m_lat = 111040.0
        c = float(dmath.cos(dmath.radians(float(ln[:, 1].mean()))))
        xy = np.column_stack([(ln[:, 0] - ln[0, 0]) * 111320.0 * c, (ln[:, 1] - ln[0, 1]) * m_lat])
        seg = _len(np.diff(xy, axis=0))
        total = float(seg.sum())
        if total < 6.0:
            continue
        ident = f"{ln[0][0]:.5f},{ln[0][1]:.5f}"
        n = int(total // BELT_STEP_M) + 1
        st = np.arange(n) * BELT_STEP_M + (np.arange(n) * 0.0)
        jit = np.array([_hash(ident, k, "s") - 0.5 for k in range(n)]) * 1.6
        st = np.clip(st + jit, 0.0, total)
        p = _along(xy, st)
        side = np.array([_hash(ident, k, "o") - 0.5 for k in range(n)]) * 2.4
        d = np.diff(xy, axis=0)
        k = np.clip(np.searchsorted(np.concatenate([[0.0], np.cumsum(seg)]), st, side="right") - 1, 0, len(seg) - 1)
        t = d[k] / np.maximum(seg[k], 1e-9)[:, None]
        p = p + np.column_stack([-t[:, 1], t[:, 0]]) * side[:, None]
        lon = ln[0, 0] + p[:, 0] / (111320.0 * c)
        lat = ln[0, 1] + p[:, 1] / m_lat
        h = BELT_H[0] + (BELT_H[1] - BELT_H[0]) * np.array([_hash(ident, k_, "h") for k_ in range(n)])
        u = np.array([_hash(ident, k_, "g") for k_ in range(n)])
        yaw = np.array([_hash(ident, k_, "y") for k_ in range(n)]) * 360.0
        rank = np.array([_hash(ident, k_, "r") for k_ in range(n)])
        sc = 0.9 + 0.2 * np.array([_hash(ident, k_, "c") for k_ in range(n)])
        out.append(np.column_stack([lon, lat, h, u, yaw, rank, sc]))
    if not out:
        return None
    a = np.concatenate(out)
    keep = (a[:, 0] >= lon0) & (a[:, 0] < lon1) & (a[:, 1] >= lat0) & (a[:, 1] < lat1)
    a = a[keep]
    return a if len(a) else None
