"""What there is to drive on in two captures of one place, one against the other: where floor, drawn road or headroom was lost or
gained, and where a floor or the drawn road is higher or lower, in m2 and m.

Both worlds are looked at straight down in squares of CELL_M, but only where something differs: where a triangle of a solid
shape or of the drawn road is in one capture and not in the other, or the terrain block's height or holes are not the same.
In each such square the two worlds' floors are paired by height, so a deck and the street under it stay two floors, and it does
not matter how the shapes are cut up or named. A floor is what drive.py takes for solid and what looks up, has room over it or
carries the drawn road, and is no building, rail or barrier; those, and all else that is solid, can hang or stand over it."""
import collections
import math

import numpy as np

import checks
import drive
import scene as scenemod

CELL_M = 0.5                # the side of a square
WINDOW = 256                # squares a side looked at in one go
MOVED_M = 0.05              # a height that differs by less is the same
ROOM_M = 0.1                # and so is a room
HIGH_M = 5.0                # room over a floor is counted up to here (a truck is 4.1 m high)
CLEAR_M = 1.0               # a floor has this much room over it,
ROAD_CLEAR_M = 0.2          # or this much where it carries the drawn road
CARRIES_M = 0.5             # the drawn road is this near the floor that carries it
LAYER_M = 0.3               # surfaces of the drawn road nearer together than this are one (asphalt and its markings)
PAIR_M = 3.0                # a floor further up or down than this is another floor, unless both are the ground
BURIED_M = 0.3              # a floor that is still there at this height, but with something on it, lost its room and not itself
LARGE_M = 0.3               # what moved by more than this, with what is round it, makes places of its own, not lost in a wide small change
JOIN_M = 2.0                # squares this near each other are one place
LEAST_M2 = 0.5              # a smaller place is only counted
EYES_M = (14.0, 9.0, 22.0)  # a camera stands so far from its place
EYE_M = 2.0                 # and so high over the floor
MOST = 4                    # places of each change in the text
CHANGES = {                 # {change: what the text calls it}, the graver first
    "floor_lost": "floor lost", "headroom_lost": "headroom lost", "road_lost": "drawn road lost", "floor_lowered": "floor lowered",
    "floor_raised": "floor raised", "road_lowered": "drawn road lowered (not its floor)", "road_raised": "drawn road raised (not its floor)",
    "floor_gained": "floor gained", "headroom_gained": "headroom gained", "road_gained": "drawn road gained"}
KINDS = list(CHANGES)
FULL = ("floor_lost", "headroom_lost")      # on the road these are told however narrow they are
NO_FLOOR = ("building", "rail", "barrier")
NONE = -1


def _floors(o):
    """Can one drive on this solid object?"""
    return o.kind not in NO_FLOOR and o.what not in ("bldcol", "buscol") and not o.what.startswith("railcol")


class Side:
    """One capture's triangles. first: the scene in whose world they are given."""

    def __init__(self, sc, first):
        self.sc, self.first, self.names = sc, first, ["terrain"]
        self.move = None if sc.origin == first.origin else scenemod.placement(sc.origin, first.origin)
        self.objs = [(o, _floors(o), False) for o in drive.solids(sc)]
        self.objs += [(o, False, True) for o in sc.objs if o.what == "road" and o.id.startswith(("roads:", "skin:"))]
        self.come = {k for k, r in sc.road.items() if r["skin"]}
        self.loading = not sc.cap.meta.get("settled") or checks._still_loading(sc.cap, sc) is not None

    def load(self, other):
        """The triangles of all objects, and which of them the other capture may not have (those of an object it has just
        so are left out of the search)."""
        def sign(o):
            return o.id, o.blob, tuple(o.pos), o.pivot, o.src, o.dz, self.first.origin
        has = {sign(o) for o, _, _ in other.objs} if self.move is None and other.move is None else set()
        p, up, of, new, flag = [], [], [], [], []
        for o, floor, drawn in self.objs:
            s = self.sc.cap.shape(o.blob)
            if isinstance(s, str) or not len(s.tris):
                continue
            pos = o.world(self.sc)
            if self.move:
                pos = pos @ self.move[0].T + self.move[1]
            q = pos[s.tris]
            q = q[np.isfinite(q).all((1, 2))]
            n = np.cross(q[:, 1] - q[:, 0], q[:, 2] - q[:, 0])
            p.append(q)
            up.append(n[:, 2] > 0.2 * np.maximum(np.linalg.norm(n, axis=1), 1e-12))
            of.append(np.full(len(q), len(self.names)))
            new.append(np.full(len(q), sign(o) not in has))
            flag.append(np.full(len(q), drawn * 2 + floor))
            self.names.append(o.id)
        self.p = np.concatenate(p) if p else np.zeros((0, 3, 3))
        self.up, self.of, self.new, flag = (np.concatenate(v) if v else np.zeros(0, t)
                                            for v, t in ((up, bool), (of, int), (new, bool), (flag, int)))
        self.drawn, self.floor = flag >= 2, flag % 2 == 1
        lo, hi = self.p[:, :, :2].min(1), self.p[:, :, :2].max(1)
        self.box = lo[:, 0].copy(), lo[:, 1].copy(), hi[:, 0].copy(), hi[:, 1].copy()
        self.key = {n: i for i, n in enumerate(self.names)}
        self.tile = {o.id: o.key for o, _, _ in self.objs}

    def keys(self):
        """The searched triangles as bytes, to the millimetre, whichever corner is named first."""
        k = np.nonzero(self.new)[0]
        q = np.round(self.p[k] * 1000).astype(np.int64)
        first = np.lexsort((q[:, :, 2], q[:, :, 1], q[:, :, 0]))[:, 0] if len(q) else np.zeros(0, int)
        q = q[np.arange(len(q))[:, None], (first[:, None] + np.arange(3)) % 3].reshape(-1, 9)
        q = np.c_[q, self.drawn[k], self.floor[k], self.up[k]].astype(np.int64)
        return k, np.ascontiguousarray(q).view(np.dtype((np.void, q.shape[1] * 8))).ravel()

    def terrain(self, x, y):
        """The physics ground's height at points of the first one's world."""
        if self.move is None:
            return drive.terrain_height(self.sc.block, x, y)
        import geodesy
        own, its = geodesy.EnuFrame(*self.sc.origin), geodesy.EnuFrame(*self.first.origin)
        px, py, _ = own.geodetic_to_enu(*its.enu_to_geodetic(x, y, np.zeros(len(x))))
        z = drive.terrain_height(self.sc.block, px, py)
        known = np.isfinite(z)
        up = its.geodetic_to_enu(*own.enu_to_geodetic(px, py, np.where(known, z, 0.0)))[2]
        return np.where(known, up, np.nan)

    def levels(self, cell, x, y, cover):
        """The floors, everything solid and the drawn road over these points: cover is (point, triangle, height)."""
        pt, tri, z = cover
        ter = self.terrain(x, y)
        k = np.nonzero(np.isfinite(ter))[0]
        s = ~self.drawn[tri]
        pts, zs = np.r_[k, pt[s]], np.r_[ter[k], z[s]]
        floor, of = np.r_[np.ones(len(k), bool), (self.up & self.floor)[tri[s]]], np.r_[np.zeros(len(k), int), self.of[tri[s]]]
        o = np.lexsort((floor, zs, pts))
        pts, zs, floor, of = pts[o], zs[o], floor[o], of[o]
        # what is at one height is one level, a floor if any of it is
        cut = np.nonzero(np.r_[True, (pts[1:] != pts[:-1]) | (zs[1:] - zs[:-1] > 0.01)])[0] if len(pts) else np.zeros(0, int)
        n = np.add.reduceat(floor, cut, dtype=int) if len(cut) else cut
        last = np.maximum.reduceat(np.where(floor, np.arange(len(pts)), -1), cut) if len(cut) else cut
        end = np.r_[cut[1:], len(pts)] - 1
        rep = np.where(n > 0, last, end)
        lv = {"pt": pts[cut], "z": zs[rep], "of": of[rep], "floor": n > 0}
        over = np.r_[lv["pt"][1:] == lv["pt"][:-1], False] if len(cut) else np.zeros(0, bool)
        lv["room"] = np.where(over, np.r_[lv["z"][1:], np.inf][:len(cut)] - lv["z"], np.inf)
        lv["under"] = np.where(over, np.r_[lv["of"][1:], 0][:len(cut)], NONE)
        rp, rz, ro = pt[~s], z[~s], self.of[tri[~s]]
        o = np.lexsort((rz, rp))
        rp, rz, ro = rp[o], rz[o], ro[o]
        top = np.r_[(rp[1:] != rp[:-1]) | (rz[1:] - rz[:-1] > LAYER_M), True] if len(rp) else np.zeros(0, bool)
        road = {"pt": rp[top], "z": rz[top], "of": ro[top]}
        lv["road"] = np.zeros(len(cut), bool)
        can = np.nonzero(lv["floor"] & (lv["room"] >= ROAD_CLEAR_M))[0]
        i, d = _nearest(road["pt"], road["z"], lv["pt"][can], lv["z"][can])
        lv["road"][can[i[d <= CARRIES_M]]] = True
        lv["real"] = lv["floor"] & ((lv["room"] >= CLEAR_M) | lv["road"])
        return lv, road


def _line(pt, z):
    return np.asarray(pt, np.float64) * 1e5 + z


def _nearest(pt, z, pts, zs):
    """For each (point, height) the nearest one of the sorted others at the same point, and how far (inf: none)."""
    if not len(pts) or not len(pt):
        return np.zeros(len(pt), int), np.full(len(pt), np.inf)
    a, b = _line(pt, z), _line(pts, zs)
    r = np.clip(np.searchsorted(b, a), 0, len(b) - 1)
    left = np.maximum(r - 1, 0)
    i = np.where(np.abs(b[left] - a) <= np.abs(b[r] - a), left, r)
    return i, np.where(pts[i] == pt, np.abs(zs[i] - z), np.inf)


def pairs(pa, za, ta, pb, zb, tb, reach=PAIR_M):
    """The two worlds' surfaces that are one another's: at the same point, each the other's nearest, then again among what is
    left. The ground (ta, tb: which of them are; one at a point) is the same however far it moved. Returns two arrays of
    indices."""
    a, b, got = np.arange(len(pa)), np.arange(len(pb)), []
    while len(a) and len(b):
        i, d = _nearest(pa[a], za[a], pb[b], zb[b])
        j, _ = _nearest(pb[b], zb[b], pa[a], za[a])
        k = np.nonzero((d <= reach) & (j[i] == np.arange(len(a))))[0]
        if not len(k):
            break
        got.append((a[k], b[i[k]]))
        a, b = np.delete(a, k), np.delete(b, i[k])
    a, b = a[ta[a]], b[tb[b]]
    _, i, j = np.intersect1d(pa[a], pb[b], assume_unique=True, return_indices=True)
    got.append((a[i], b[j]))
    return tuple(np.concatenate(v) for v in zip(*got))


def cover(p, x0, y0, n, step=CELL_M):
    """Which squares' middles lie under or over which triangle: yields (square, triangle, height), square = row * n + column of
    the n x n squares from (x0, y0)."""
    if not len(p):
        return
    fx, fy = (p[:, :, 0] - x0) / step - 0.5, (p[:, :, 1] - y0) / step - 0.5
    i0, j0 = (np.clip(np.ceil(f.min(1) - 1e-6), 0, n).astype(int) for f in (fx, fy))
    i1, j1 = (np.clip(np.floor(f.max(1) + 1e-6), -1, n - 1).astype(int) for f in (fx, fy))
    w, h = i1 - i0 + 1, j1 - j0 + 1
    area = (fx[:, 1] - fx[:, 0]) * (fy[:, 2] - fy[:, 0]) - (fx[:, 2] - fx[:, 0]) * (fy[:, 1] - fy[:, 0])
    k = np.nonzero((w > 0) & (h > 0) & (np.abs(area) > 1e-9))[0]
    m = (w * h)[k]
    total, start = np.cumsum(m), 0
    while start < len(k):                       # (a bounded number of squares at a time)
        stop = max(start + 1, int(np.searchsorted(total, (total[start - 1] if start else 0) + 4_000_000)))
        c = m[start:stop]
        t = np.repeat(k[start:stop], c)
        at = np.arange(int(c.sum())) - np.repeat(np.r_[0, np.cumsum(c)[:-1]], c)
        i, j = i0[t] + at % w[t], j0[t] + at // w[t]
        ax, ay = fx[t, 0], fy[t, 0]
        v = ((i - ax) * (fy[t, 2] - ay) - (fx[t, 2] - ax) * (j - ay)) / area[t]
        u = ((fx[t, 1] - ax) * (j - ay) - (i - ax) * (fy[t, 1] - ay)) / area[t]
        ok = np.nonzero((u >= -1e-6) & (v >= -1e-6) & (u + v <= 1 + 1e-6))[0]
        t, u, v = t[ok], u[ok], v[ok]
        z = p[t, 0, 2]
        yield j[ok] * n + i[ok], t, z + v * (p[t, 1, 2] - z) + u * (p[t, 2, 2] - z)
        start = stop


def _covered(p, tris, x0, y0, mask):
    """cover() of these triangles, only in the squares of the mask (a flat n x n array)."""
    got = [(np.zeros(0, int), np.zeros(0, int), np.zeros(0))]
    for c, t, z in cover(p[tris], x0, y0, WINDOW):
        k = mask[c]
        got.append((c[k], tris[t[k]], z[k]))
    return [np.concatenate(v) for v in zip(*got)]


class Changes:
    """What differs, square by square."""
    FIELDS = (("kind", int), ("i", int), ("j", int), ("z", float), ("a", float), ("b", float), ("road", bool), ("on", int), ("side", int))

    def __init__(self):
        self.rows = []

    def add(self, kind, ij, z, a, b, road, on, side):
        """a, b: the sizes in each capture; on: a name's number on that side (0: a, 1: b)."""
        n = len(z)
        if n:
            self.rows.append([np.broadcast_to(np.asarray(v, t), n) for v, (_, t) in
                              zip((KINDS.index(kind), ij[0], ij[1], z, a, b, road, on, side), self.FIELDS)])

    def all(self):
        cols = [np.concatenate(c) for c in zip(*self.rows)] if self.rows else [np.zeros(0, t) for _, t in self.FIELDS]
        return dict(zip((n for n, _ in self.FIELDS), cols))


def _of(lv, k):
    return {n: v[k] for n, v in lv.items()}


def _window(a, b, x, y, ij, covers, out):
    """Compares the points of one window and puts what differs into out."""
    (la, ra), (lb, rb) = (s.levels(None, x, y, c) for s, c in zip((a, b), covers))
    fa, fb = _of(la, la["real"]), _of(lb, lb["real"])
    i, j = pairs(fa["pt"], fa["z"], fa["of"] == 0, fb["pt"], fb["z"], fb["of"] == 0)
    pa, pb = _of(fa, i), _of(fb, j)
    at, dz, road = (ij[0][pa["pt"]], ij[1][pa["pt"]]), pb["z"] - pa["z"], pa["road"] | pb["road"]
    for kind, k in (("floor_lowered", dz <= -MOVED_M), ("floor_raised", dz >= MOVED_M)):
        out.add(kind, (at[0][k], at[1][k]), pb["z"][k], 0.0, dz[k], road[k], pb["of"][k], 1)
    room = [np.minimum(p["room"], HIGH_M) for p in (pa, pb)]
    for kind, k, p, side in (("headroom_lost", room[1] <= room[0] - ROOM_M, pb, 1), ("headroom_gained", room[1] >= room[0] + ROOM_M, pa, 0)):
        out.add(kind, (at[0][k], at[1][k]), p["z"][k], room[0][k], room[1][k], road[k], p["under"][k], side)
    for mine, theirs, paired, side, words in ((fa, lb, i, 0, ("floor_lost", "headroom_lost")), (fb, la, j, 1, ("floor_gained", "headroom_gained"))):
        f = _of(mine, np.delete(np.arange(len(mine["pt"])), paired))
        at = ij[0][f["pt"]], ij[1][f["pt"]]
        raw = _of(theirs, theirs["floor"])
        n, d = _nearest(f["pt"], f["z"], raw["pt"], raw["z"])
        buried = d <= BURIED_M
        k, n = np.nonzero(buried)[0], n[buried]
        both = [np.minimum(f["room"][k], HIGH_M), np.minimum(raw["room"][n], HIGH_M)]
        keep = both[1] < both[0] - ROOM_M
        k, n, both = k[keep], n[keep], [v[keep] for v in both]
        out.add(words[1], (at[0][k], at[1][k]), f["z"][k], both[side], both[1 - side], f["road"][k], raw["under"][n], 1 - side)
        k = np.nonzero(~buried)[0]
        # how far down the next thing is on the other side (nan: nothing)
        below = np.full(len(k), np.nan)
        if len(k) and len(theirs["pt"]):
            n = np.searchsorted(_line(theirs["pt"], theirs["z"]), _line(f["pt"][k], f["z"][k])) - 1
            ok = (n >= 0) & (theirs["pt"][n] == f["pt"][k])
            below[ok] = (f["z"][k] - theirs["z"][n])[ok]
        out.add(words[0], (at[0][k], at[1][k]), f["z"][k], below, below, f["road"][k], f["of"][k], side)
    i, j = pairs(ra["pt"], ra["z"], ra["of"] == 0, rb["pt"], rb["z"], rb["of"] == 0)
    qa, qb = _of(ra, i), _of(rb, j)
    dr = qb["z"] - qa["z"]
    n, d = _nearest(qa["pt"], qa["z"], *(lambda o: (pa["pt"][o], pa["z"][o]))(np.lexsort((pa["z"], pa["pt"]))))
    with_floor = np.zeros(len(dr), bool)
    if len(pa["pt"]):
        with_floor = (d <= CARRIES_M) & (np.abs(dz[np.lexsort((pa["z"], pa["pt"]))][n] - dr) <= MOVED_M)
    for kind, k in (("road_lowered", dr <= -MOVED_M), ("road_raised", dr >= MOVED_M)):
        k = k & ~with_floor
        out.add(kind, (ij[0][qa["pt"][k]], ij[1][qa["pt"][k]]), qb["z"][k], 0.0, dr[k], True, qb["of"][k], 1)
    for r, paired, side, kind in ((ra, i, 0, "road_lost"), (rb, j, 1, "road_gained")):
        r = _of(r, np.delete(np.arange(len(r["pt"])), paired))
        out.add(kind, (ij[0][r["pt"]], ij[1][r["pt"]]), r["z"], np.nan, np.nan, True, r["of"], side)


def _wide(c):
    """Which squares are part of a whole 2 x 2 of the same change (a strip one square wide is mostly the edge of something
    that moved a little)."""
    key = (c["kind"] * 2 ** 48) + ((c["i"] + 2 ** 22) << 24) + c["j"] + 2 ** 22
    have = np.unique(key)
    corner = have[np.isin(have + 1, have) & np.isin(have + 2 ** 24, have) & np.isin(have + 2 ** 24 + 1, have)]
    return np.isin(key, np.concatenate([corner, corner + 1, corner + 2 ** 24, corner + 2 ** 24 + 1]))


def _places(c):
    """The number of its place for each square: the same change, near by, at about the same height."""
    n = max(1, round(JOIN_M / CELL_M))
    large = np.isin(c["kind"], [KINDS.index(k) for k in ("floor_lowered", "floor_raised", "road_lowered", "road_raised")]) \
        & (np.abs(c["b"]) > LARGE_M)
    bi, bj = c["i"] // n, c["j"] // n

    def block(di, dj, k):
        return (c["kind"][k] << 48) + ((bi[k] + di + 2 ** 22) << 24) + bj[k] + dj + 2 ** 22
    beside = np.unique(np.concatenate([block(di, dj, large) for di in (-1, 0, 1) for dj in (-1, 0, 1)]))
    group = c["kind"] * 2 + np.isin(block(0, 0, slice(None)), beside)          # (its own slopes are part of it)
    o = np.lexsort((c["z"], bj, bi, group))
    g, bi, bj, z = group[o], bi[o], bj[o], c["z"][o]
    if not len(o):
        return np.zeros(0, int)
    new = np.r_[True, (g[1:] != g[:-1]) | (bi[1:] != bi[:-1]) | (bj[1:] != bj[:-1]) | (z[1:] - z[:-1] > PAIR_M)]
    node, cut = np.cumsum(new) - 1, np.nonzero(new)[0]
    lo, hi = z[cut].tolist(), z[np.r_[cut[1:], len(z)] - 1].tolist()
    at = collections.defaultdict(list)
    for k, key in enumerate(zip(g[cut].tolist(), bi[cut].tolist(), bj[cut].tolist())):
        at[key].append(k)
    root = list(range(len(cut)))

    def find(k):
        while root[k] != k:
            root[k] = root[root[k]]
            k = root[k]
        return k
    for (kind, i, j), mine in at.items():
        for di, dj in ((1, 0), (0, 1), (1, 1), (1, -1)):
            for m in at.get((kind, i + di, j + dj), ()):
                for k in mine:
                    if lo[k] - hi[m] <= PAIR_M and lo[m] - hi[k] <= PAIR_M:
                        root[find(k)] = find(m)
    out = np.empty(len(o), int)
    out[o] = np.array([find(k) for k in range(len(cut))])[node]
    return out


def _worst(kind, c, k):
    """The square of a place its position and camera are of: where the most changed, on the road if any of it is; of a floor or
    a road that came or went the one nearest its middle."""
    on = k[c["road"][k]]
    k = on if len(on) else k
    if kind.endswith(("raised", "lowered")):
        return k[np.argmax(np.abs(c["b"][k]))]
    if kind.startswith("headroom"):
        return k[np.argmin(np.minimum(c["a"][k], c["b"][k]))]
    return k[np.argmin((c["i"][k] - c["i"][k].mean()) ** 2 + (c["j"][k] - c["j"][k].mean()) ** 2)]


class Eyes:
    """Finds a camera for a place: from over a floor that both captures have, with nothing between."""

    def __init__(self, a, b):
        self.sides, self.near = (a, b), {}

    def _near(self, n, x, y):
        """The side's triangles a view of this point can meet (some more, too: kept for the places beside it)."""
        i, j, m = int(x // 64), int(y // 64), max(EYES_M) + 2
        if (n, i, j) not in self.near:
            self.near[n, i, j] = np.nonzero(_touch(self.sides[n], slice(None), 64 * i - m, 64 * j - m, 64 + 2 * m))[0]
        k = self.near[n, i, j]
        return k[_touch(self.sides[n], k, x - m, y - m, 2 * m)]

    def _ground(self, s, x, y):
        """The drawn ground's height at a point of the first one's world, in that side's own (render's cameras go by it)."""
        if s.move:
            x, y = s.sc.world_of(*s.first.latlon_of(x, y))
        g = float(s.sc.ground(x, y)[0])
        return g if math.isfinite(g) else float(s.sc.ground_z or 0.0)

    def spec(self, points, along, length):
        """{"camera": a spec for both captures, or "camera_a" and "camera" (of b) where their ground differs}. points: the
        place's own one, then its two ends, for one that is too long to be seen across and has no sky over it."""
        lat, lon = self.sides[0].first.latlon_of(*points[0][:2])
        return self._eye(*points[0], along) or self._orbit(*points[0], lat, lon, min(max(1.5 * length, 40.0), 300.0)) \
            or self._eye(*points[1], along) or self._eye(*points[2], along) or {"camera": f"orbit:60,200,40@{lat:.6f},{lon:.6f}"}

    def _orbit(self, x, y, z, lat, lon, far):
        to = np.array([x, y, z + 0.3])
        for turn in (200, 20, 110, 290, 155, 335, 65, 245):
            clear = True
            for s in self.sides:
                eye = np.array([x, y, self._ground(s, x, y)]) + far * np.array([math.sin(math.radians(turn)) * math.cos(math.radians(40)), math.cos(
                    math.radians(turn)) * math.cos(math.radians(40)), math.sin(math.radians(40))])
                lo, hi = np.minimum(eye, to), np.maximum(eye, to)
                k = np.nonzero((s.box[0] <= hi[0]) & (s.box[2] >= lo[0]) & (s.box[1] <= hi[1]) & (s.box[3] >= lo[1]))[0]
                if self._crosses(s, eye, to) or _hit(s.p[k], eye, to, 1.0 - 0.3 / far):
                    clear = False
                    break
            if clear:
                return {"camera": f"orbit:{far:.0f},{turn},40@{lat:.6f},{lon:.6f}"}
        return None

    def _eye(self, x, y, z, along):
        turns = [(k * math.pi / 8 + along, d) for d in EYES_M for k in (0, 8, 1, 15, 7, 9, 2, 14, 6, 10, 3, 13, 5, 11, 4, 12)]
        ex, ey = (np.array([p + d * f(t) for t, d in turns]) for p, f in ((x, math.cos), (y, math.sin)))
        far = np.array([d for _, d in turns])
        tris = []
        ez, road, ok = np.full(len(ex), np.nan), np.zeros(len(ex), bool), np.ones(len(ex), bool)
        for n, s in enumerate(self.sides):
            k = self._near(n, x, y)
            tris.append(s.p[k])
            got = [(np.zeros(0, int), np.zeros(0, int), np.zeros(0))] + [
                (pt, k[t], h) for pt, t, h in scenemod.surfaces_over(s.p[k].reshape(-1, 3), np.arange(3 * len(k)).reshape(-1, 3), ex, ey)]
            lv, _ = s.levels(None, ex, ey, [np.concatenate(v) for v in zip(*got)])
            f = _of(lv, lv["real"] & (lv["room"] > EYE_M + 0.5))
            i, d = _nearest(np.arange(len(ex)), np.full(len(ex), z) if n == 0 else np.where(np.isfinite(ez), ez, z), f["pt"], f["z"])
            ok &= d <= (1.0 + 0.12 * far if n == 0 else 0.5)
            if len(f["pt"]):
                ez = np.where(ok, np.fmax(ez, f["z"][i]), np.nan)
                road |= ok & f["road"][i]
        to = np.array([x, y, z + 0.3])
        k = np.nonzero(ok)[0]
        k = k[np.argsort(~road[k], kind="stable")]
        for n in k:
            eye = np.array([ex[n], ey[n], ez[n] + EYE_M])
            if any(_hit(t, eye, to) for t in tris) or any(self._crosses(s, eye, to) for s in self.sides):
                continue
            la, lo = self.sides[0].first.latlon_of(ex[n], ey[n])
            heading = math.degrees(math.atan2(x - ex[n], y - ey[n])) % 360
            pitch = math.degrees(math.atan2(to[2] - eye[2], far[n]))
            specs = [f"eye:{la:.6f},{lo:.6f},{eye[2] - self._ground(s, ex[n], ey[n]):.1f},{heading:.0f},{pitch:.0f}" for s in self.sides]
            return {"camera": specs[1]} if specs[0] == specs[1] else {"camera_a": specs[0], "camera": specs[1]}
        return None

    @staticmethod
    def _crosses(s, eye, to):
        """Does the terrain come between?"""
        f = np.linspace(0.0, 0.97, 40)[:, None]
        p = eye + f * (to - eye)
        z = s.terrain(p[:, 0], p[:, 1])
        up = (p[:, 2] > z)[np.isfinite(z)]
        return len(up) > 0 and up.any() != up.all()


def _hit(p, eye, to, end=0.95):
    """Does any triangle stand between two points (up to just before the second)?"""
    d = to - eye
    e1, e2 = p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]
    h = np.cross(d, e2)
    det = (e1 * h).sum(1)
    with np.errstate(divide="ignore", invalid="ignore"):
        s = eye - p[:, 0]
        u = (s * h).sum(1) / det
        q = np.cross(s, e1)
        v, t = (q @ d) / det, (e2 * q).sum(1) / det
        return bool(((np.abs(det) > 1e-12) & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0) & (t < end)).any())


def compare(sa, sb, near=None):
    """{"judged": bool, "notes", "m2": {change: {"places", "m2", "road_m2"}}, "places": [place], ...} of two scenes. near: (lat, lon,
    metres) to stay within."""
    out = {"judged": False, "notes": [], "m2": {}, "places": [], "looked_at_m2": 0.0, "not_judged_m2": 0.0, "too_small_m2": 0.0}
    for n, sc in (("a", sa), ("b", sb)):
        if sc.origin is None or sc.block is None or sc.block.z is None or sc.block.src != sc.origin:
            out["notes"].append(f"{n} has no terrain block for its origin: NOTHING WAS JUDGED")
    if out["notes"]:
        return out
    a, b = Side(sa, sa), Side(sb, sa)
    if b.move:
        out["notes"].append("the two have different origins: their terrain blocks have other sample points, so small heights may differ everywhere")
    if sa.block.graded != sb.block.graded:
        out["notes"].append("the terrain block of " + ("b" if sa.block.graded else "a") + " is the first one, not yet shaped for the roads")
    a.load(b)
    b.load(a)
    # tiles still on their way in one of the two: what they carry is not judged
    late = {k for s, o in ((a, b), (b, a)) if s.loading for k in o.come - s.come}
    (ka, va), (kb, vb) = a.keys(), b.keys()
    ka, kb = ka[~np.isin(va, vb)], kb[~np.isin(vb, va)]
    unsure = []
    for s, k in ((a, ka), (b, kb)):
        is_late = np.array([n > 0 and s.tile[name] in late for n, name in enumerate(s.names)])
        unsure.append(k[is_late[s.of[k]]])
    blk, side = sa.block, WINDOW * CELL_M
    w = (blk.n - 1) * blk.s
    at = None if near is None else (*sa.world_of(near[0], near[1]), near[2])
    ch, looked, missed = Changes(), 0, 0
    for wy in range(math.floor(blk.y0 / side), math.ceil((blk.y0 + w) / side)):
        for wx in range(math.floor(blk.x0 / side), math.ceil((blk.x0 + w) / side)):
            x0, y0 = wx * side, wy * side
            if at and math.hypot(max(x0 - at[0], 0, at[0] - x0 - side), max(y0 - at[1], 0, at[1] - y0 - side)) > at[2]:
                continue
            jj, ii = np.divmod(np.arange(WINDOW * WINDOW), WINDOW)
            x, y = x0 + (ii + 0.5) * CELL_M, y0 + (jj + 0.5) * CELL_M
            inside = _in_block(a, x, y) & _in_block(b, x, y)
            if at:
                inside &= np.hypot(x - at[0], y - at[1]) <= at[2]
            ta, tb = (s.terrain(x, y) for s in (a, b))
            mask = (np.isfinite(ta) != np.isfinite(tb)) | (np.abs(np.nan_to_num(ta) - np.nan_to_num(tb)) > 1e-3)
            skip = np.zeros(len(x), bool)
            for s, k, late_k in ((a, ka, unsure[0]), (b, kb, unsure[1])):
                for tris, m in ((k, mask), (late_k, skip)):
                    tris = tris[_touch(s, tris, x0, y0, side)]
                    for c, _, _ in cover(s.p[tris], x0, y0, WINDOW):
                        m[c] = True
            missed += int((mask & skip & inside).sum())
            mask &= inside & ~skip
            looked += int(mask.sum())
            if not mask.any():
                continue
            new = np.full(len(x), -1)
            pts = np.nonzero(mask)[0]
            new[pts] = np.arange(len(pts))
            covers = []
            for s in (a, b):
                tris = np.nonzero(_touch(s, slice(None), x0, y0, side))[0]
                c, t, z = _covered(s.p, tris, x0, y0, mask)
                covers.append((new[c], t, z))
            _window(a, b, x[pts], y[pts], (wx * WINDOW + ii[pts], wy * WINDOW + jj[pts]), covers, ch)
    beyond = [int((~_touch(s, k, blk.x0, blk.y0, w)).sum()) for s, k in ((a, ka), (b, kb))]
    if any(beyond) and not at:
        out["notes"].append(f"{sum(beyond)} triangles of roads outside the terrain block differ too: not judged, a car cannot drive there yet")
    out.update(judged=True, looked_at_m2=_area(looked), not_judged_m2=_area(missed))
    if missed:
        out["notes"].append(f"{_area(missed):g} m2 not judged: road tiles that had not come yet in one of the two")
    c = ch.all()
    keep = _wide(c) | np.isin(c["kind"], [KINDS.index(k) for k in FULL]) & c["road"]
    small = int((~keep).sum())
    c = {k: v[keep] for k, v in c.items()}
    place = _places(c)
    order = np.argsort(place, kind="stable")
    groups = np.split(order, np.nonzero(np.diff(place[order]))[0] + 1) if len(order) else []
    eyes, places = Eyes(a, b), []
    for k in groups:
        if len(k) * CELL_M ** 2 < LEAST_M2:
            small += len(k)
            continue
        kind = KINDS[c["kind"][k[0]]]
        places.append((kind, k))
    out["too_small_m2"] = _area(small)
    for kind in KINDS:
        ks = [k for n, k in places if n == kind]
        if ks:
            k = np.concatenate(ks)
            out["m2"][kind] = {"places": len(ks), "m2": _area(len(k)), "road_m2": _area(int(c["road"][k].sum()))}
    places.sort(key=lambda p: (KINDS.index(p[0]), -int(c["road"][p[1]].sum()), -len(p[1])))
    out["places"] = [_told(kind, c, k, (a, b), eyes) for kind, k in places]
    return out


def _area(n):
    return round(n * CELL_M ** 2, 2)


def _touch(s, k, x0, y0, side):
    x, y, x1, y1 = (v[k] for v in s.box)
    return (x <= x0 + side) & (x1 >= x0) & (y <= y0 + side) & (y1 >= y0)


def _in_block(s, x, y):
    b = s.sc.block
    if s.move:
        import geodesy
        x, y, _ = geodesy.EnuFrame(*s.sc.origin).geodetic_to_enu(*geodesy.EnuFrame(*s.first.origin).enu_to_geodetic(x, y, np.zeros(len(x))))
    w = (b.n - 1) * b.s - drive.EDGE_M
    return (x > b.x0 + drive.EDGE_M) & (y > b.y0 + drive.EDGE_M) & (x < b.x0 + w) & (y < b.y0 + w)


def _told(kind, c, k, sides, eyes):
    w = _worst(kind, c, k)
    x, y = (float(c[n][w] + 0.5) * CELL_M for n in "ij")
    q = np.c_[c["i"][k], c["j"][k]].astype(float)
    q -= q.mean(0)
    _, axes = np.linalg.eigh(q.T @ q)
    along = q @ axes[:, 1]
    lat, lon = sides[0].first.latlon_of(x, y)
    e = {"change": kind, "m2": _area(len(k)), "road_m2": _area(int(c["road"][k].sum())),
         "length_m": round(float(np.ptp(along) + 1) * CELL_M, 1), "lat": round(lat, 6), "lon": round(lon, 6)}
    points = [(float(c["i"][m] + 0.5) * CELL_M, float(c["j"][m] + 0.5) * CELL_M, float(c["z"][m]))
              for m in (w, k[np.argmin(along)], k[np.argmax(along)])]
    e.update(eyes.spec(points, math.atan2(axes[1, 1], axes[0, 1]), e["length_m"]))
    on = collections.Counter(zip(c["side"][k].tolist(), c["on"][k].tolist())).most_common(1)[0][0]
    name = sides[on[0]].names[on[1]] if on[1] != NONE else None
    if kind.endswith(("raised", "lowered")):
        e.update(most_m=round(float(c["b"][w]), 2), mean_m=round(float(c["b"][k].mean()), 2), on=name)
    elif kind.startswith("headroom"):
        e.update(room_m_a=round(float(c["a"][w]), 2), room_m_b=round(float(c["b"][w]), 2), under=name)
    elif kind.startswith("floor"):
        d = c["a"][k]
        if np.isfinite(d).any():
            e["above_next_m"] = round(float(np.nanmedian(d)), 2)
        if (nothing := int((~np.isfinite(d)).sum())):
            e["nothing_below_m2"] = _area(nothing)
        e["on"] = name
    else:
        e["on"] = name
    return e


def text(d):
    L = [f"note: {n}" for n in d["notes"]]
    if not d["judged"]:
        return "\n".join(L)
    if not d["places"]:
        L.append("surfaces: no floor, drawn road or headroom lost, gained or moved")
    else:
        L.append(f"{'surfaces, a -> b':<36}{'places':>8}{'m2':>12}{'on the road':>13}")
        L += [f"{CHANGES[k]:<36}{v['places']:>8}{v['m2']:>12g}{v['road_m2']:>13g}" for k, v in d["m2"].items()]
    if d["too_small_m2"]:
        L.append(f"({d['too_small_m2']:g} m2 of strips under {2 * CELL_M:g} m wide and spots under {LEAST_M2:g} m2 left out)")
    for kind in d["m2"]:
        ps = [p for p in d["places"] if p["change"] == kind]
        for p in ps[:MOST]:
            L.append(f"  {CHANGES[kind]}: " + "  ".join(f"{k}={v}" for k, v in p.items() if k != "change" and v is not None))
        if len(ps) > MOST:
            L.append(f"  ... and {len(ps) - MOST} more (--json has all)")
    return "\n".join(L)
