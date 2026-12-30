"""The Python river lines (server/riverlines.py) as they were before Rust wave 5 took PR #2129 (8566ea14e): the
reference of test_shape_river_port.py. Never imported by the server."""
import hashlib
import math
from dataclasses import dataclass
import numpy as np
import fast
import dnp
PIECE_M = 1024.0            # pieces on this lattice of the anchor frame
MEDIAN_N = 5
SMOOTH_N = 7                # the centre and width also averaged over this many nodes
FLOW_MS = {"river": 2.0, "stream": 1.2, "canal": 0.5}          # flowMagnitudePhysics (m/s), downstream
ROAD_HALF_M = {"motorway": 7.0, "trunk": 6.0, "primary": 5.5, "secondary": 5.0, "tertiary": 4.5,
               "residential": 4.0, "unclassified": 3.5, "service": 3.0, "living_street": 3.0}
CLEAR_GRID_M = 64.0


class RoadClearance:
    """Distance from points to the nearest road edge (anchor frame), from road segments (x0, y0, x1, y1, half)
    bucketed on a CLEAR_GRID_M grid."""

    def __init__(self, segs):
        self.segs = np.asarray(segs, np.float64).reshape(-1, 5)
        self.grid = {}
        g = CLEAR_GRID_M
        if not np.isfinite(self.segs).all():
            raise ValueError("a road segment that is not finite")
        x0, y0, x1, y1, hw = self.segs.T
        # (every segment's squares at once: one by one they took half a second at each new map cell)
        lo_x, hi_x = np.floor((np.minimum(x0, x1) - hw) / g), np.floor((np.maximum(x0, x1) + hw) / g)
        lo_y, hi_y = np.floor((np.minimum(y0, y1) - hw) / g), np.floor((np.maximum(y0, y1) + hw) / g)
        for k, (ax, bx, ay, by) in enumerate(np.stack([lo_x, hi_x, lo_y, hi_y], -1).astype(np.int64).tolist()):
            for gx in range(ax, bx + 1):
                for gy in range(ay, by + 1):
                    self.grid.setdefault((gx, gy), []).append(k)

    @classmethod
    def from_features(cls, frame, feats_list):
        import roads as roadsmod
        lls, hws = [], []           # the parts' lines (lon, lat) and half-widths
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
                    if len(ll) >= 2:
                        lls.append(ll[:, :2])
                        hws.append(hw)
        if not lls:
            return cls([])
        size = np.array([len(ll) for ll in lls])
        ll = np.concatenate(lls)
        e, n, _ = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], np.zeros(len(ll)))
        e, n = np.asarray(e), np.asarray(n)
        a = np.ones(len(ll), bool)      # the points a segment starts at: all but each part's last
        a[np.cumsum(size) - 1] = False
        a = np.flatnonzero(a)
        return cls(np.stack([e[a], n[a], e[a + 1], n[a + 1], np.repeat(np.array(hws, np.float64), size - 1)], -1))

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


def _resample(xy, step):
    seg = dnp.hypot(*np.diff(xy, axis=0).T)
    s = np.r_[0.0, np.cumsum(seg)]
    if s[-1] <= 0:
        return xy[:1], s[:1]
    n = max(2, int(math.ceil(s[-1] / step)) + 1)
    t = np.linspace(0.0, s[-1], n)
    return np.stack([dnp.interp(t, s, xy[:, 0]), dnp.interp(t, s, xy[:, 1])], -1), t


def _running_median(v, n):
    if len(v) < 3:
        return v.copy()
    h = n // 2
    p = np.pad(v, h, mode="edge")
    return np.median(np.stack([p[i:i + len(v)] for i in range(n)]), axis=0)


def _confluences(rivers):
    """Where a river runs into a wider one (or a stream into a river), its nodes inside the other's ribbon
    are left out (two
    Rivers over each other: their ripples flow two ways, 2026-10-13); the wider one carries the water."""
    rank_of = {"river": 0, "canal": 1, "stream": 2}     # a stream inside a river's outline measures the
    # (by the median width: at its mouth the width probed across a tributary's outline runs on along the river it
    # joins, the Vitba's 780 m at Vitebsk, so by its widest node it outranked the Daugava, whose nodes there were
    # left out: no water under Castle Street's bridge, GitHub #323)
    order = sorted(range(len(rivers)), key=lambda k: (rank_of[rivers[k]["kind"]],   # river's width there
                                                     -float(np.median(rivers[k]["width"])), rivers[k]["ids"]))
    for rank, k in enumerate(order):
        rv = rivers[k]
        for w in order[:rank]:
            big = rivers[w]
            if len(big["centre"]) < 2:
                continue
            a, b = big["centre"][:-1], big["centre"][1:]
            hw = (big["width"][:-1] + big["width"][1:]) / 4.0
            if len(rv["centre"]):
                fast.require(1, "points_near_segments")
                f64 = lambda x: np.ascontiguousarray(x, np.float64)     # noqa: E731
                rv["into"] |= fast._ef.points_near_segments(f64(rv["centre"]), f64(a), f64(b), f64(hw))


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


def _smooth(v):
    """A running median, then a running mean over SMOOTH_N nodes: a centre or a width that changes from
    node to node folds a River's surface over itself (stretched, streaky texture, 2026-10-13)."""
    v = _running_median(v, MEDIAN_N)
    if len(v) < 3:
        return v
    h = SMOOTH_N // 2
    p = np.pad(v, h, mode="edge")
    return dnp.convolve(p, np.ones(SMOOTH_N) / SMOOTH_N, mode="valid")
