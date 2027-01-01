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
LEVEL_M = 0.01              # solid surfaces nearer together than this are one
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
    "floor_raised": "floor raised", "road_lowered": "drawn road lowered against floor", "road_raised": "drawn road raised against floor",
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
        self.objs += [(o, False, True) for o in sc.objs if o.what in scenemod.DRAWN_ROADS and o.id.startswith(("roads:", "skin:"))]
        self.come = {k for k, r in sc.road.items() if r["skin"]}
        self.loading = not sc.cap.meta.get("settled") or checks._still_loading(sc.cap, sc) is not None

    def load(self, other):
        """The triangles of all objects, and which of them the other capture may not have (those of an object it has just
        so are left out of the search)."""
        def sign(o):
            return o.id, o.blob, tuple(o.pos), o.pivot, o.src, o.dz, self.first.origin
        has = {sign(o) for o, _, _ in other.objs} if self.move is None and other.move is None else set()
        p, up, down, of, new, flag = [], [], [], [], [], []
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
            down.append(n[:, 2] < 0)
            of.append(np.full(len(q), len(self.names)))
            new.append(np.full(len(q), sign(o) not in has))
            flag.append(np.full(len(q), drawn * 2 + floor))
            self.names.append(o.id)
        self.p = np.concatenate(p) if p else np.zeros((0, 3, 3))
        self.up, self.down, self.of, self.new, flag = (np.concatenate(v) if v else np.zeros(0, t)
                                                       for v, t in ((up, bool), (down, bool), (of, int), (new, bool), (flag, int)))
        self.drawn, self.floor = flag >= 2, flag % 2 == 1
        lo, hi = self.p[:, :, :2].min(1), self.p[:, :, :2].max(1)
        self.box = lo[:, 0].copy(), lo[:, 1].copy(), hi[:, 0].copy(), hi[:, 1].copy()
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

    def levels(self, x, y, cover):
        """(what is solid over these points, level by level; the drawn road's surfaces; the ground's height). cover is (point,
        triangle, height)."""
        pt, tri, z = cover
        ter = self.terrain(x, y)
        k = np.nonzero(np.isfinite(ter))[0]
        s = ~self.drawn[tri]
        t, none = tri[s], np.zeros(len(k), bool)
        pts, zs, of = np.r_[k, pt[s]], np.r_[ter[k], z[s]], np.r_[np.zeros(len(k), int), self.of[t]]
        floor, body = np.r_[~none, (self.up & self.floor)[t]], np.r_[none, ~self.floor[t]]
        base = body & np.r_[none, self.down[t]]                 # (the underside of a building, a rail, a barrier)
        o = np.lexsort((floor, zs, pts))
        pts, zs, floor, of, body, base = (v[o] for v in (pts, zs, floor, of, body, base))
        # what is at one height is one level, a floor if any of it is
        cut = np.nonzero(np.r_[True, (pts[1:] != pts[:-1]) | (zs[1:] - zs[:-1] > LEVEL_M)])[0] if len(pts) else np.zeros(0, int)

        def last(which):
            return np.maximum.reduceat(np.where(which, np.arange(len(pts)), -1), cut) if len(cut) else cut
        rep, foot = last(floor), last(base)
        lv = {"pt": pts[cut], "floor": rep >= 0}
        rep = np.where(rep >= 0, rep, np.r_[cut[1:], len(pts)] - 1 if len(cut) else cut)
        lv["z"], lv["of"] = zs[rep], of[rep]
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
        lv["raw"] = lv["room"].copy()
        # a building, a rail or a barrier stands on it: its underside is there, or it has none and the next thing up is its top
        if len(cut):
            lid = np.logical_and.reduceat(body & ~base, cut)
            lv["room"][over & np.r_[lid[1:], False]] = 0.0
            lv["room"][foot >= 0] = 0.0
            lv["under"] = np.where(foot >= 0, of[foot], lv["under"])
        return lv, road, ter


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


def pairs(a, b):
    """The two worlds' surfaces that are one another's: at the same point, each the other's nearest, then again among what is
    left. First what did not move, then the floors that carry the drawn road, then all; the ground is the same however far it
    moved. a, b: {"pt", "z", "road", "of"}. Returns two arrays of indices."""
    i, j, got = np.arange(len(a["pt"])), np.arange(len(b["pt"])), []
    every = [np.ones(len(v["pt"]), bool) for v in (a, b)]
    for reach, (which, other) in ((MOVED_M, every), (PAIR_M, (a["road"], b["road"])), (PAIR_M, every)):
        while True:
            p, q = i[which[i]], j[other[j]]
            if not len(p) or not len(q):
                break
            m, d = _nearest(a["pt"][p], a["z"][p], b["pt"][q], b["z"][q])
            n, _ = _nearest(b["pt"][q], b["z"][q], a["pt"][p], a["z"][p])
            k = np.nonzero((d <= reach) & (n[m] == np.arange(len(p))))[0]
            if not len(k):
                break
            got.append((p[k], q[m[k]]))
            i, j = i[~np.isin(i, p[k])], j[~np.isin(j, q[m[k]])]
    i, j = i[a["of"][i] == 0], j[b["of"][j] == 0]
    _, m, n = np.intersect1d(a["pt"][i], b["pt"][j], assume_unique=True, return_indices=True)
    got.append((i[m], j[n]))
    i, j = (np.concatenate(v) for v in zip(*got))
    # what was over another stays over it (both go by point and height), but for the ground, and for a road that did not move
    still = np.abs(a["z"][i] - b["z"][j]) <= MOVED_M
    k = np.nonzero(((a["of"][i] != 0) | (b["of"][j] != 0)) & ~(a["road"][i] & b["road"][j] & still))[0]
    i[k], j[k] = np.sort(i[k]), np.sort(j[k])
    return _stacks(a, b, i, j)


def _stacks(a, b, i, j):
    """The pairs again at the points where both worlds have a surface left over: a stack that moved by over half of its own
    spacing pairs crosswise by nearness. The ground and what did not move stay; of the rest, in order of height, as many pairs
    as can be within PAIR_M, and of those the nearest."""
    n = 1 + int(max(a["pt"].max(initial=-1), b["pt"].max(initial=-1)))

    def left(v, k):
        free = np.ones(len(v["pt"]), bool)
        free[k] = False
        return free
    todo = np.logical_and(*(np.bincount(v["pt"][left(v, k)], minlength=n) > 0 for v, k in ((a, i), (b, j))))
    if not todo.any():
        return i, j
    still = (np.abs(a["z"][i] - b["z"][j]) <= MOVED_M) & (a["road"][i] == b["road"][j])
    stay = ~todo[a["pt"][i]] | still | (a["of"][i] == 0) & (b["of"][j] == 0)
    i, j = i[stay], j[stay]
    got = [(i, j)]
    fa, fb = (np.nonzero(todo[v["pt"]] & left(v, k))[0] for v, k in ((a, i), (b, j)))
    ca, cb = (np.bincount(v["pt"][f], minlength=n) for v, f in ((a, fa), (b, fb)))
    sa, sb = (np.cumsum(c) - c for c in (ca, cb))
    for u, v in sorted({(u, v) for u, v in zip(ca.tolist(), cb.tolist()) if u and v}):
        p = np.nonzero((ca == u) & (cb == v))[0]                    # (all points with so many in each at once)
        ka, kb = fa[sa[p][:, None] + np.arange(u)], fb[sb[p][:, None] + np.arange(v)]
        d = np.abs(a["z"][ka][:, :, None] - b["z"][kb][:, None, :])
        worth = np.where(d <= PAIR_M, 1000.0 - d, -1e9)
        best = np.zeros((len(p), u + 1, v + 1))                     # what the surfaces from here up are worth
        for x in range(u - 1, -1, -1):
            for y in range(v - 1, -1, -1):
                best[:, x, y] = np.maximum(np.maximum(best[:, x + 1, y], best[:, x, y + 1]), best[:, x + 1, y + 1] + worth[:, x, y])
        x, y, m = np.zeros(len(p), int), np.zeros(len(p), int), np.arange(len(p))
        while len(m := m[(x[m] < u) & (y[m] < v)]):
            at, up, over = best[m, x[m], y[m]], x[m], y[m]
            both = at == best[m, up + 1, over + 1] + worth[m, up, over]
            got.append((ka[m[both], up[both]], kb[m[both], over[both]]))
            skip = ~both & (at == best[m, up + 1, over])
            x[m[both | skip]] += 1
            y[m[~skip]] += 1
    return tuple(np.concatenate(v) for v in zip(*got))


def _built_over(f, theirs, k, z):
    """Which of the floors k of the one world, paired with floors at z in the other, are still there too, with that other one
    built over what was over them."""
    raw, f = _of(theirs, theirs["floor"]), _of(f, k)
    d = _nearest(f["pt"], f["z"], raw["pt"], raw["z"])[1]
    return (d <= BURIED_M) & (z > f["z"] + f["raw"]) & (z > f["z"] + BURIED_M)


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
    FIELDS = (("kind", int), ("i", int), ("j", int), ("za", float), ("zb", float), ("a", float), ("b", float), ("road", bool), ("on", int), ("side", int))

    def __init__(self):
        self.rows = []

    def add(self, kind, ij, za, zb, a, b, road, on, side):
        """za, zb: the height in each capture; a, b: the size in each; on: a name's number on that side (0: a, 1: b)."""
        n = len(za)
        if n:
            self.rows.append([np.broadcast_to(np.asarray(v, t), n) for v, (_, t) in
                              zip((KINDS.index(kind), ij[0], ij[1], za, zb, a, b, road, on, side), self.FIELDS)])

    def all(self):
        cols = [np.concatenate(c) for c in zip(*self.rows)] if self.rows else [np.zeros(0, t) for _, t in self.FIELDS]
        return dict(zip((n for n, _ in self.FIELDS), cols))


def _of(lv, k):
    return {n: v[k] for n, v in lv.items()}


def _window(a, b, x, y, ij, covers, out):
    """Compares the points of one window and puts what differs into out."""
    (la, ra, ga), (lb, rb, gb) = (s.levels(x, y, c) for s, c in zip((a, b), covers))
    fa, fb = _of(la, la["real"]), _of(lb, lb["real"])

    def add(kind, k, pt, *what):
        out.add(kind, (ij[0][pt[k]], ij[1][pt[k]]), *(v[k] if isinstance(v, np.ndarray) else v for v in what))

    def moved(pt, za, zb, by, road, on, names=("floor_lowered", "floor_raised")):
        for kind, k in zip(names, (by <= -MOVED_M, by >= MOVED_M)):
            add(kind, k, pt, za, zb, 0.0, by, road, on, 1)

    def rooms(pt, za, zb, room_a, room_b, road, under_a, under_b):
        room_a, room_b = np.minimum(room_a, HIGH_M), np.minimum(room_b, HIGH_M)
        add("headroom_lost", room_b <= room_a - ROOM_M, pt, za, zb, room_a, room_b, road, under_b, 1)
        add("headroom_gained", room_b >= room_a + ROOM_M, pt, za, zb, room_a, room_b, road, under_a, 0)
    i, j = pairs(fa, fb)
    ok = ~(_built_over(fa, lb, i, fb["z"][j]) | _built_over(fb, la, j, fa["z"][i]))
    i, j = i[ok], j[ok]
    pa, pb = _of(fa, i), _of(fb, j)
    road = pa["road"] | pb["road"]
    moved(pa["pt"], pa["z"], pb["z"], pb["z"] - pa["z"], road, pb["of"])
    rooms(pa["pt"], pa["z"], pb["z"], pa["room"], pb["room"], road, pa["under"], pb["under"])
    for mine, theirs, paired, side, own, its, word in ((fa, lb, i, 0, ga, gb, "floor_lost"), (fb, la, j, 1, gb, ga, "floor_gained")):
        f = _of(mine, np.delete(np.arange(len(mine["pt"])), paired))
        raw = _of(theirs, theirs["floor"])
        # the ground is not lost where there is ground, but it is higher or lower, or something lies on it; and any floor that is
        # still there with something on it lost its room and not itself
        ground = (f["of"] == 0) & np.isfinite(its[f["pt"]])
        n, d = _nearest(f["pt"], np.where(ground, its[f["pt"]], f["z"]), raw["pt"], raw["z"])
        there = ground | (d <= BURIED_M)
        g, r = _of(f, there), _of(raw, n[there])
        one, two = (g, r) if side == 0 else (r, g)
        k = _of({"g": ground}, there)["g"]
        moved(g["pt"][k], one["z"][k], two["z"][k], (two["z"] - one["z"])[k], g["road"][k], 0)
        rooms(g["pt"], one["z"], two["z"], one["room"], two["room"], g["road"], one["under"], two["under"])
        # how far down the next thing is in the other one: nan: nothing; -1: it lies under the ground there, and did not here
        f = _of(f, ~there)
        below = np.full(len(f["pt"]), np.nan)
        if len(theirs["pt"]):
            n = np.searchsorted(_line(theirs["pt"], theirs["z"]), _line(f["pt"], f["z"] + LEVEL_M)) - 1
            ok = (n >= 0) & (theirs["pt"][n] == f["pt"])
            below[ok] = np.maximum(f["z"] - theirs["z"][n], 0.0)[ok]
        below[np.isnan(below) & (its[f["pt"]] > f["z"]) & (own[f["pt"]] <= f["z"] + BURIED_M)] = -1.0
        add(word, slice(None), f["pt"], f["z"], f["z"], below, below, f["road"], f["of"], side)
    for v in (ra, rb):
        v["road"] = np.zeros(len(v["pt"]), bool)
    # (a road's number is never the ground's)
    i, j = pairs(ra, rb)
    qa, qb = _of(ra, i), _of(rb, j)
    # by how much more than its floor, where it has one in both
    by, on, over = qb["z"] - qa["z"], np.ones(len(qa["pt"]), bool), []
    for q, lv in ((qa, la), (qb, lb)):
        f = _of(lv, lv["floor"])
        n, d = _nearest(q["pt"], q["z"], f["pt"], f["z"])
        on &= d <= CARRIES_M
        over.append(np.where(d <= CARRIES_M, d if not len(f["pt"]) else q["z"] - f["z"][n], 0.0))
    moved(qa["pt"], qa["z"], qb["z"], np.where(on, over[1] - over[0], by), True, qb["of"], ("road_lowered", "road_raised"))
    for v, paired, side, kind in ((ra, i, 0, "road_lost"), (rb, j, 1, "road_gained")):
        v = _of(v, np.delete(np.arange(len(v["pt"])), paired))
        add(kind, slice(None), v["pt"], v["z"], v["z"], np.nan, np.nan, True, v["of"], side)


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
    o = np.lexsort((c["zb"], bj, bi, group))
    g, bi, bj, z = group[o], bi[o], bj[o], c["zb"][o]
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
    """The square of a place its position is of: where the most changed or the least room is; of a floor or a road that came or
    went one on the road, if any of it is. Of several the one nearest their middle."""
    if kind.endswith(("raised", "lowered")):
        size = np.abs(c["b"][k])
        k = k[size > size.max() - 0.005]
    elif kind.startswith("headroom"):
        size = np.minimum(c["a"][k], c["b"][k])
        k = k[size < size.min() + 0.005]
    elif c["road"][k].any():
        k = k[c["road"][k]]
    return k[np.argmin((c["i"][k] - c["i"][k].mean()) ** 2 + (c["j"][k] - c["j"][k].mean()) ** 2)]


def _others(kind, c, k, w, along):
    """Other squares of the place that can stand for it in a picture: at its middle, quarters and ends, as much on the road as
    its own one, and changed by half as much or more."""
    ok = c["road"][k] == c["road"][w]
    if kind.endswith(("raised", "lowered")):
        ok &= np.abs(c["b"][k]) >= abs(c["b"][w]) / 2
    k, along = k[ok], along[ok]
    k = k[np.argsort(along, kind="stable")]
    return [k[n] for n in dict.fromkeys(int(f * (len(k) - 1)) for f in (0.5, 0.25, 0.75, 0.02, 0.98)) if k[n] != w]


class Eyes:
    """Finds a camera for a place: from over a floor beside it, or from above, with nothing solid or drawn as road between. A
    point is (x, y, its height in a, in b)."""

    def __init__(self, a, b):
        self.sides, self.near, self.houses = (a, b), {}, []
        for s in self.sides:                    # (as they are drawn: their collision shapes are plainer)
            got = [(o.world(s.sc) @ (s.move[0].T if s.move else np.eye(3)) + (s.move[1] if s.move else 0.0), s.sc.cap.shape(o.blob).tris)
                   for o in s.sc.objs if o.kind == "building" and o.what != "b3dmr" and o.id.startswith("roads:")
                   and not isinstance(s.sc.cap.shape(o.blob), str) and len(s.sc.cap.shape(o.blob).tris)]
            self.houses.append([(v[t], v.min(0), v.max(0)) for v, t in got])

    def _near(self, n, x, y):
        """The side's triangles a view of this point can meet (some more, too: kept for the places beside it)."""
        i, j, m = int(x // 64), int(y // 64), max(EYES_M) + 2
        if (n, i, j) not in self.near:
            self.near[n, i, j] = np.nonzero(_touch(self.sides[n], slice(None), 64 * i - m, 64 * j - m, 64 + 2 * m))[0]
        k = self.near[n, i, j]
        return k[_touch(self.sides[n], k, x - m, y - m, 2 * m)]

    def _ground(self, n, x, y):
        """The drawn ground's height in the capture itself (nan: a hole, or nothing)."""
        s = self.sides[n]
        if s.move:
            x, y = s.sc.world_of(*s.first.latlon_of(x, y))
        return float(s.sc.ground(x, y)[0])

    def _printed(self, x, y):
        """A camera's place as the spec will have it, to six decimals."""
        first = self.sides[0].first
        return first.world_of(*(round(v, 6) for v in first.latlon_of(x, y)))

    def _spec(self, n, eye, to):
        """render's camera there: heights go by the drawn ground of the capture itself."""
        g = self._ground(n, eye[0], eye[1])
        g = g if math.isfinite(g) else float(self.sides[n].sc.ground_z or 0.0)
        lat, lon = self.sides[n].first.latlon_of(eye[0], eye[1])
        d = to - eye
        return (f"eye:{lat:.6f},{lon:.6f},{eye[2] - g:.1f},{math.degrees(math.atan2(d[0], d[1])) % 360:.1f},"
                f"{math.degrees(math.atan2(d[2], math.hypot(d[0], d[1]))):.1f}")

    def find(self, point, others, along, length):
        """{"camera": for both captures, or "camera_a" and "camera" (of b) where they differ, "camera_of": the square it shows
        if that is not the place's own one, "no_clear_view": the captures it is hidden in}. point: the place's own; others:
        more of its squares; along: the place's direction."""
        far = min(max(1.5 * length, 40.0), 300.0)

        def view(p, sides):
            return self._beside(p, along, sides) or self._above(p, far, sides)
        if (one := view(point, (0, 1))):
            return one
        got = [view(point, (n,)) for n in (0, 1)]
        if not all(got):
            for p in others:
                if (one := view(p, (0, 1))):
                    lat, lon = self.sides[0].first.latlon_of(p[0], p[1])
                    return {**one, "camera_of": [round(lat, 6), round(lon, 6)]}
        blind = "".join(name for name, g in zip("ab", got) if not g)
        if blind == "ab":
            lat, lon = self.sides[0].first.latlon_of(point[0], point[1])
            return {"camera": f"top:20@{lat:.6f},{lon:.6f}", "no_clear_view": "ab"}
        a, b = (g or other for g, other in (got, got[::-1]))
        return self._both([a["camera"], b["camera"]], {"no_clear_view": blind} if blind else {})

    @staticmethod
    def _both(specs, more=()):
        return {**({"camera": specs[-1]} if specs[0] == specs[-1] else {"camera_a": specs[0], "camera": specs[-1]}), **dict(more)}

    def _some(self, n, k):
        """These triangles of a side and their boxes."""
        return k, [v[k] for v in self.sides[n].box]

    def _free(self, n, some, eye, to):
        s, (k, box) = self.sides[n], some
        if self._crosses(s, eye, to):
            return False
        lo, hi = np.minimum(eye, to), np.maximum(eye, to)
        k = k[(box[0] <= hi[0]) & (box[2] >= lo[0]) & (box[1] <= hi[1]) & (box[3] >= lo[1])]
        end = 1.0 - 0.25 / float(np.linalg.norm(to - eye))
        return not _hit(s.p[k], eye, to, end) and not any((lo <= top).all() and (hi >= low).all() and _hit(p, eye, to, end)
                                                          for p, low, top in self.houses[n])

    def _above(self, point, far, sides):
        """From the air, high first."""
        x, y, *zs = point
        zs = {n: zs[n] for n in sides}
        wide = {n: self._some(n, np.nonzero(_touch(self.sides[n], slice(None), x - far, y - far, 2 * far))[0]) for n in sides}
        for up in (40, 20):
            for turn in (200, 20, 110, 290, 155, 335, 65, 245):
                t, h = math.radians(turn), math.radians(up)
                eye = np.array([x, y, max(zs.values())]) + far * np.array([math.sin(t) * math.cos(h), math.cos(t) * math.cos(h), math.sin(h)])
                eye[:2] = self._printed(eye[0], eye[1])
                for n in sides:
                    if not self._free(n, wide[n], eye, np.array([x, y, zs[n] + 0.3])) or self._ground(n, eye[0], eye[1]) > eye[2] - 1.0:
                        break
                else:
                    return self._both([self._spec(n, eye, np.array([x, y, zs[n]])) for n in sides])
        return None

    def _beside(self, point, along, sides):
        """From a driver's height over a floor near by, one that all these captures have."""
        x, y, *zs = point
        turns = [(k * math.pi / 8 + along, d) for d in EYES_M for k in (0, 8, 1, 15, 7, 9, 2, 14, 6, 10, 3, 13, 5, 11, 4, 12)]
        ex, ey = (np.array([p + d * f(t) for t, d in turns]) for p, f in ((x, math.cos), (y, math.sin)))
        far = np.array([d for _, d in turns])
        ez, road, ok, tris = np.full(len(ex), np.nan), np.zeros(len(ex), bool), np.ones(len(ex), bool), {}
        for n in sides:
            s, k = self.sides[n], self._near(n, x, y)
            tris[n] = self._some(n, k)
            got = [(np.zeros(0, int), np.zeros(0, int), np.zeros(0))] + [
                (pt, k[t], h) for pt, t, h in scenemod.surfaces_over(s.p[k].reshape(-1, 3), np.arange(3 * len(k)).reshape(-1, 3), ex, ey)]
            lv = s.levels(ex, ey, [np.concatenate(v) for v in zip(*got)])[0]
            f = _of(lv, lv["real"] & (lv["room"] > EYE_M + 0.5))
            first = n == sides[0]
            i, d = _nearest(np.arange(len(ex)), np.full(len(ex), zs[n]) if first else np.where(np.isfinite(ez), ez, zs[n]), f["pt"], f["z"])
            ok &= d <= (1.0 + 0.12 * far if first else 0.5)
            if len(f["pt"]):
                ez = np.where(ok, np.fmax(ez, f["z"][i]), np.nan)
                road |= ok & f["road"][i]
        k = np.nonzero(ok)[0]
        for m in k[np.argsort(~road[k], kind="stable")]:
            eye = np.array([*self._printed(ex[m], ey[m]), ez[m] + EYE_M])
            to = [np.array([x, y, zs[n] + 0.3]) for n in sides]
            if all(self._free(n, tris[n], eye, t) for n, t in zip(sides, to)):
                return self._both([self._spec(n, eye, np.array([x, y, zs[n]])) for n in sides])
        return None

    @staticmethod
    def _crosses(s, eye, to):
        """Does the terrain come between?"""
        far = float(np.linalg.norm(to - eye))
        p = eye + np.linspace(0.0, 1.0 - 0.25 / far, int(max(40, 2 * far)))[:, None] * (to - eye)
        z = s.terrain(p[:, 0], p[:, 1])
        up = (p[:, 2] > z)[np.isfinite(z)]
        return len(up) > 0 and up.any() != up.all()


def _hit(p, eye, to, end):
    """Does any triangle stand between two points (up to this share of the way)?"""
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
    unsure, sure = [], []
    for s, k in ((a, ka), (b, kb)):
        is_late = np.array([n > 0 and s.tile[name] in late for n, name in enumerate(s.names)])
        unsure.append(k[is_late[s.of[k]]])
        sure.append(k[~is_late[s.of[k]]])
    blk, side = sa.block, WINDOW * CELL_M
    w = (blk.n - 1) * blk.s
    at = None if near is None else (*sa.world_of(near[0], near[1]), near[2])
    ch, looked, missed, common = Changes(), 0, 0, 0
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
            common += int(inside.sum())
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
    if not common:
        out["notes"].append(("no part of the terrain block that both have is that near the place" if at else "the two have no part of their "
                             "terrain blocks in common") + ": NOTHING WAS JUDGED")
        return out
    whole = (w - 2 * drive.EDGE_M) ** 2
    if at:
        whole = math.pi * at[2] ** 2
    if _area(common) < 0.97 * whole:
        out["notes"].append(f"only {_area(common):.0f} m2 " + ("of what is that near the place are" if at else "of a's terrain block are")
                            + " in the terrain blocks of both: the rest was not looked at")
    beyond = sum(int((~np.logical_and.reduce([_touch(s, k, *area) for area in (_judged(a), _judged(b))])).sum()) for s, k in zip((a, b), sure))
    if beyond and not at:
        out["notes"].append(f"{beyond} triangles of road tiles outside the terrain block differ too: not judged, a car cannot drive there yet")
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


def _judged(s):
    """(x, y, side) of the square of the terrain block that is looked at, in the first one's world."""
    b = s.sc.block
    x, y = b.x0 + drive.EDGE_M, b.y0 + drive.EDGE_M
    if s.move:
        x, y = s.first.world_of(*s.sc.latlon_of(x, y))
    return x, y, (b.n - 1) * b.s - 2 * drive.EDGE_M


def _in_block(s, x, y):
    b = s.sc.block
    if s.move:
        import geodesy
        x, y, _ = geodesy.EnuFrame(*s.sc.origin).geodetic_to_enu(*geodesy.EnuFrame(*s.first.origin).enu_to_geodetic(x, y, np.zeros(len(x))))
    w = (b.n - 1) * b.s - drive.EDGE_M
    return (x > b.x0 + drive.EDGE_M) & (y > b.y0 + drive.EDGE_M) & (x < b.x0 + w) & (y < b.y0 + w)


def _told(kind, c, k, sides, eyes):
    w = _worst(kind, c, k)
    q = np.c_[c["i"][k], c["j"][k]].astype(float)
    q -= q.mean(0)
    _, axes = np.linalg.eigh(q.T @ q)
    along = q @ axes[:, 1]
    moved = kind.endswith(("raised", "lowered"))

    def point(m):
        return float(c["i"][m] + 0.5) * CELL_M, float(c["j"][m] + 0.5) * CELL_M, float(c["za"][m]), float(c["zb"][m])
    x, y = point(w)[:2]
    lat, lon = sides[0].first.latlon_of(x, y)
    e = {"change": kind, "m2": _area(len(k)), "road_m2": _area(int(c["road"][k].sum())),
         "length_m": round(float(np.ptp(along) + 1) * CELL_M, 1), "lat": round(lat, 6), "lon": round(lon, 6)}
    e.update(eyes.find(point(w), [point(m) for m in _others(kind, c, k, w, along)], math.atan2(axes[1, 1], axes[0, 1]), e["length_m"]))
    on = collections.Counter(zip(c["side"][k].tolist(), c["on"][k].tolist())).most_common(1)[0][0]
    if kind.startswith("headroom"):         # (what is over the told spot, not over most of the place)
        on = c["side"][w], c["on"][w]
    name = sides[on[0]].names[on[1]] if on[1] != NONE else None
    road = k[c["road"][k]]
    if moved:
        e.update(most_m=round(float(c["b"][w]), 2), mean_m=round(float(c["b"][k].mean()), 2))
        if len(road) and (most := round(float(c["b"][_worst(kind, c, road)]), 2)) != e["most_m"]:
            e["most_on_road_m"] = most
        e["on"] = name
    elif kind.startswith("headroom"):
        e.update(room_m_a=round(float(c["a"][w]), 2), room_m_b=round(float(c["b"][w]), 2))
        if len(road) and not c["road"][w]:
            m = _worst(kind, c, road)
            e["on_road_m"] = [round(float(c[n][m]), 2) for n in "ab"]
        e["under"] = name
    else:
        if kind.startswith("floor"):
            d = c["a"][k]
            if (d >= 0).any():
                e["above_next_m"] = round(float(np.median(d[d >= 0])), 2)
            for word, n in (("nothing_below_m2", np.isnan(d).sum()), ("under_ground_m2", (d < 0).sum())):
                if n:
                    e[word] = _area(int(n))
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
