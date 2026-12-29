"""A wheelset pushed down railway tracks, over the triangles a car would touch and nothing else (no map data, no
knowledge of how the rails were made): does each wheel have a rail, does anything stand where the flanges run, does the
track turn or step more than a truck can follow. Pure numpy; tests/test_raildrive.py and worldlab's `rails` use it.
"""
import warnings

import numpy as np

STEP = 0.5                  # m a wheelset moves between two looks
FLANGE = 0.18               # m under the rail's top the flanges reach
IN_GAUGE = 0.0775           # m inside the rails' inner faces the space the flanges need ends (0.64 from the middle)
REACH, FINE = 1.0, 0.02     # m: the cross-section looked at either side of the middle, and its samples' spacing
TREAD = 0.12                # m outward from a rail's inner face its top has to go on for
WIDE = 1.4                  # m either side of the middle a truck's body takes ...
LOW, TALL = 0.35, 3.0       # ... from and up to this over the rail's top
FRONT = [(x, h) for x in (-1.2, -0.4, 0.4, 1.2) for h in (0.6, 1.5, 2.5)]      # where on it a wall is felt
BETWEEN = 5                 # the stretches a step is felt in: what is shorter than one can be missed
CELL = 1.0


class Solids:
    """The solid triangles: the up-facing ones for the heights over points, the steep ones for what is run into."""

    def __init__(self, P, T):
        a, b, c = (np.asarray(P, float)[np.asarray(T)[:, k]] for k in range(3))
        n = np.cross(b - a, c - a)
        up = np.abs(n[:, 2]) > 0.3 * np.linalg.norm(n, axis=1)
        self.a, self.b, self.c = a[up], b[up], c[up]
        self.steep = a[~up], b[~up], c[~up]
        self.cell, self.tri = self._index(self.a, self.b, self.c)
        self.steep_cell, self.steep_tri = self._index(*self.steep)

    @classmethod
    def _index(cls, a, b, c):
        lo = np.floor(np.minimum(np.minimum(a, b), c)[:, :2] / CELL).astype(np.int64)
        hi = np.floor(np.maximum(np.maximum(a, b), c)[:, :2] / CELL).astype(np.int64)
        w = hi - lo + 1
        k = np.repeat(np.arange(len(lo)), w[:, 0] * w[:, 1])
        at = np.arange(len(k)) - np.repeat(np.cumsum(w[:, 0] * w[:, 1]) - w[:, 0] * w[:, 1], w[:, 0] * w[:, 1])
        cell = cls._key(lo[k, 0] + at % w[k, 0], lo[k, 1] + at // w[k, 0])
        o = np.argsort(cell, kind="stable")
        return cell[o], k[o]

    @staticmethod
    def _near(cells, tris, key):
        """(which key, triangle) of every triangle in the cells of key."""
        i, j = np.searchsorted(cells, key), np.searchsorted(cells, key, side="right")
        n = j - i
        k = np.repeat(np.arange(len(key)), n)
        return k, tris[np.repeat(i, n) + np.arange(len(k)) - np.repeat(np.cumsum(n) - n, n)]

    @staticmethod
    def _key(x, y):
        return (np.asarray(x, np.int64) + (1 << 30)) * (1 << 31) + np.asarray(y, np.int64) + (1 << 30)

    def top(self, q, below):
        """The highest solid over each point q (n, 2) that is under `below` (n,); -inf: none."""
        key = self._key(np.floor(q[:, 0] / CELL), np.floor(q[:, 1] / CELL))
        k, t = self._near(self.cell, self.tri, key)
        a, b, c, p = self.a[t], self.b[t], self.c[t], q[k]
        d = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
        d = np.where(np.abs(d) < 1e-12, np.nan, d)
        u = ((p[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (p[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])) / d
        v = ((b[:, 0] - a[:, 0]) * (p[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (p[:, 0] - a[:, 0])) / d
        z = a[:, 2] + u * (b[:, 2] - a[:, 2]) + v * (c[:, 2] - a[:, 2])
        ok = (u >= -1e-6) & (v >= -1e-6) & (u + v <= 1 + 1e-6) & (z < below[k])
        out = np.full(len(q), -np.inf)
        np.maximum.at(out, k[ok], z[ok])
        return out


    def met(self, p, q):
        """Does each way p -> q ((n, 3), under a cell long) go through a steep triangle."""
        lo, hi = (np.floor(f(p, q)[:, :2] / CELL).astype(np.int64) for f in (np.minimum, np.maximum))
        out = np.zeros(len(p), bool)
        d = q - p
        for x, y in ((lo, lo), (lo, hi), (hi, lo), (hi, hi)):
            k, t = self._near(self.steep_cell, self.steep_tri, self._key(x[:, 0], y[:, 1]))
            a, b, c = (v[t] for v in self.steep)
            e, f, g = b - a, c - a, p[k] - a
            m = np.cross(d[k], f)
            det = (e * m).sum(1)
            det = np.where(np.abs(det) < 1e-12, np.nan, det)
            w = np.cross(g, e)
            with np.errstate(invalid="ignore"):
                u, v, s = (g * m).sum(1) / det, (d[k] * w).sum(1) / det, (f * w).sum(1) / det
                out[k[(u >= 0) & (v >= 0) & (u + v <= 1) & (s >= 0) & (s <= 1)]] = True
        return out


def _seated(solids, p, u, z, half):
    """The starts moved sideways, and up or down, onto the rails nearest them (the line they come from is the map's, not the
    rails'); was there a place with both rails."""
    d = np.arange(0, 0.8, 0.02)
    d = np.unique(np.r_[-d, d])
    d = d[np.argsort(np.abs(d), kind="stable")]
    side = np.c_[-u[:, 1], u[:, 0]]
    need = [(sg * (half + o), True) for sg in (1, -1) for o in (0.02, 0.08)] + [(sg * (half - o), False) for sg in (1, -1)
                                                                               for o in (0.04, 0.12)]
    p, z, found = p.copy(), z.copy(), np.zeros(len(p), bool)
    for dz in (0.0, -0.15, 0.15, -0.3, 0.3, -0.45, 0.45):
        ok = np.ones((len(p), len(d)), bool)
        for q, solid in need:
            at = (p[:, None] + side[:, None] * (d + q)[None, :, None]).reshape(-1, 2)
            h = solids.top(at, np.repeat(z + dz + 0.12, len(d))).reshape(ok.shape)
            ok &= (h > z[:, None] + dz - 0.12) == solid
        new = ok.any(1) & ~found
        p[new] += (side * d[ok.argmax(1)][:, None])[new]
        z[new] += dz
        found |= new
    return p, z, found


def _treads(h, z, q, half):
    """Per side the height of the rail under a wheel's tread ((2, n); nan: none), for cross-sections h (n, len(q)) whose
    middle is the rails': the highest thing there, another track's rail too."""
    out = []
    for sg in (1, -1):
        o = (sg * q > half + 0.02 - 1e-9) & (sg * q < half + TREAD - 1e-9)
        v = np.where(h[:, o] > z[:, None] - 0.12, h[:, o], -np.inf).max(1)
        out.append(np.where(np.isfinite(v), v, np.nan))
    return np.array(out)


def run(solids, starts, ways, tops, lengths, gauge=1.435):
    """Wheelsets from starts (n, 2) the way ways (n, 2) with the rails' tops at about tops (n,), for lengths (n,) m.
    {"p", "z": (steps, n, ..) the middle, "gone": is a run over (or never begun), "left", "right": has the wheel no
    rail there, "hit": does something stand where the flanges run, "wall": in the way of what rides on them, "turn":
    radians between the ways 1.5 m before and after, "aside": m the rails jump sideways, "edge": m a wheel goes up or
    down at once (0.1 m), "gauge": m between the rails, "tilt": m the left rail is over the right one}; "seated" (n,)."""
    q = np.arange(-REACH, REACH + FINE / 2, FINE)
    p, u, z = np.array(starts, float), np.array(ways, float), np.array(tops, float)
    n, half = len(p), gauge / 2
    p, z, seated = _seated(solids, p, u, z, half)
    body = np.arange(-WIDE, WIDE + 0.05, 0.1)
    out = {k: [] for k in ("p", "z", "gone", "left", "right", "hit", "wall", "edge", "gauge", "tilt")}
    tread = None

    def section(p, side, z):
        return solids.top((p[:, None] + side[:, None] * q[None, :, None]).reshape(-1, 2),
                          np.repeat(z + 0.35, len(q))).reshape(len(p), len(q))

    def flanges(h, z, mid=0.0):
        return ((np.abs(q[None] - np.reshape(mid, (-1, 1))) < half - IN_GAUGE) & (h > z[:, None] - FLANGE)).any(1)

    def blocked(p, side, z):
        at = (p[:, None] + side[:, None] * body[None, :, None]).reshape(-1, 2)
        return (solids.top(at, np.repeat(z + TALL, len(body))).reshape(len(p), len(body)) > z[:, None] + LOW).any(1)
    for k in range(int(np.max(lengths) / STEP) + 1):
        gone = k * STEP > np.asarray(lengths)
        side = np.c_[-u[:, 1], u[:, 0]]
        h = section(p, side, z)
        rail = h > z[:, None] - 0.12
        inner = []
        for sg in (1, -1):
            # the first rail from 0.22 m inside its place out: its inner face, and whether it carries a tread's width
            o = np.flatnonzero(sg * q > half - 0.2175)[::sg]
            r = rail[:, o]
            i = np.where(r.any(1), r.argmax(1), -1)
            x = np.where(i >= 0, sg * q[o][np.maximum(i, 0)] - FINE / 2, np.nan)
            w = int(TREAD / FINE)
            wide = np.array([i[j] >= 0 and r[j, i[j]:i[j] + w].all() for j in range(n)], bool) if n else np.zeros(0, bool)
            inner.append(np.where(wide & (np.abs(x - half) < 0.2), x, np.nan))
        left, right = np.isnan(inner[0]), np.isnan(inner[1])
        mid = np.where(~left & ~right, (inner[0] - inner[1]) / 2, np.where(~left, inner[0] - half,
                                                                          np.where(~right, half - inner[1], 0.0)))
        p = p + side * mid[:, None]
        hit = flanges(h, z, mid)
        on = np.where(rail & (np.abs(np.abs(q[None] - mid[:, None]) - half - 0.05) < 0.04), h, np.nan)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            new = np.nanmean(on, axis=1)
            tilt = np.nanmean(on[:, q > 0], axis=1) - np.nanmean(on[:, q < 0], axis=1)
        z = np.where(np.isfinite(new), new, z)
        wall, edge = blocked(p, side, z), np.zeros(n)
        if k:
            # what lies between the last look and this one
            p0, z0 = out["p"][-1], out["z"][-1]
            e = p - p0
            e = e / np.maximum(np.hypot(*e.T), 1e-9)[:, None]
            across = np.c_[-e[:, 1], e[:, 0]]
            t = np.arange(1, BETWEEN + 1) / BETWEEN
            at, zt = (p0 + (p - p0) * t[:, None, None]).reshape(-1, 2), (z0 + (z - z0) * t[:, None]).ravel()
            sides, last = np.tile(across, (BETWEEN, 1)), n * (BETWEEN - 1)
            h = section(at, sides, zt)
            now = _treads(h, zt, q, half).reshape(2, BETWEEN, n)
            left, right = (v | np.isnan(w[:-1]).any(0) for v, w in zip((left, right), now))
            hit |= flanges(h[:last], zt[:last]).reshape(-1, n).any(0)
            wall |= blocked(at[:last], sides[:last], zt[:last]).reshape(-1, n).any(0)
            was = now[:, :1] if tread is None else tread
            edge = np.nan_to_num(np.abs(np.diff(np.concatenate([was, now], 1), axis=1))).max((0, 1))
            tread = now[:, -1:]
            x, h = np.array(FRONT).T
            a, b = (np.concatenate([(m[:, None] + across[:, None] * x[None, :, None]), (v[:, None] + h[None])[..., None]], 2)
                    for m, v in ((p0, z0), (p, z)))
            wall |= solids.met(a.reshape(-1, 3), b.reshape(-1, 3)).reshape(n, len(FRONT)).any(1)
            # (over 2 m: a 2 cm sample's rounding is no turn)
            e = p - out["p"][max(len(out["p"]) - 4, 0)]
            e = e / np.maximum(np.hypot(*e.T), 1e-9)[:, None]
            u = np.where((left & right)[:, None], u, e)
        for name, v in (("p", p.copy()), ("z", z.copy()), ("gone", gone), ("left", left), ("right", right), ("hit", hit),
                        ("wall", wall), ("edge", edge), ("gauge", inner[0] + inner[1]), ("tilt", tilt)):
            out[name].append(v)
        p = p + u * STEP
    out = {k: np.array(v) for k, v in out.items()}
    return dict(out, seated=seated, **_bends(out["p"], out["gone"]))


def _bends(p, gone):
    """run's "turn" and "aside" from its middles p (steps, n, 2)."""
    turn, aside = np.zeros(gone.shape), np.zeros(gone.shape)

    def unit(d):
        return d / np.maximum(np.hypot(d[..., 0], d[..., 1]), 1e-9)[..., None]
    if len(p) > 6:
        a, b = unit(p[3:-3] - p[:-6]), unit(p[6:] - p[3:-3])
        turn[3:-3] = np.abs(np.arctan2(a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0], (a * b).sum(-1))) * ~gone[6:]
    if len(p) > 7:
        # (the step from k - 1 to k across the ways before and after it: none on a curve, however tight)
        a, b, d = unit(p[3:-4] - p[:-7]), unit(p[7:] - p[4:-3]), p[4:-3] - p[3:-4]
        m = unit(a + b)
        aside[4:-3] = np.abs(m[..., 0] * d[..., 1] - m[..., 1] * d[..., 0]) * ~gone[7:]
    return {"turn": turn, "aside": aside}


def on_route(routes, line, r=1.3):
    """The pieces solid for a train on `line` ((n, 2): its middle's way) of a tile's railRoutes, as the mod sets them
    (railparts.lua): [is piece k solid]."""
    line = np.asarray(line, float)[:, :2]
    state = []
    for j in routes["junctions"]:
        if "a" not in j:
            state.append(None)
            continue
        c = np.asarray(j["c"][:2])
        near = line[np.hypot(*(line - c).T) < 160.0]
        if not len(near):
            state.append(j["set"])
            continue
        off = [distance(near, np.reshape(j[k], (-1, 3))[:, :2]) for k in ("a", "b")]
        a, b = off[0] < 0.9, off[1] < 0.9
        only = [int((a & (off[1] > r)).sum()), int((b & (off[0] > r)).sum())]
        state.append(j["set"] if only[0] == only[1] else int(only[1] > only[0]))
    return [all(state[j] == side for j, side in piece) for piece in routes["pieces"]]


def distance(p, line):
    """m from points (n, 2) to a polyline (k, 2)."""
    a, d = line[:-1], np.diff(line, axis=0)
    t = np.clip(((p[:, None] - a[None]) * d[None]).sum(-1) / np.maximum((d * d).sum(1), 1e-12), 0, 1)
    return np.hypot(*(p[:, None] - a[None] - t[..., None] * d[None]).transpose(2, 0, 1)).min(1)
