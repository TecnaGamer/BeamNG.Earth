"""The outside stairs and their cheek walls of 3-D models (3dmr.eu, local ones), kept off the roads.

A model stands where its building is mapped, stairs and all, and a road mapped over the foot of the stairs then ran into
them: the US Capitol's east stairs stood 0.2-2.7 m high across a 4 m service road (2026-12-27). clear_roads takes a
model's mesh and the carriageways near it (buildings.carriageway_segments) and cuts a flight of steps off at the
carriageway's edge, with a closed face down to the ground there. It cuts only what is surely such a flight:

- a stretch of the road (_runs) in which nothing of the model, at any height, reaches STAIR_H_M over the road: no wall,
  column, arch, gate or deck. One that only reaches into the EDGE_M beside the carriageway moves the cut to its foot;
- steps in it: STEPS_MIN rises of a stair's height one after another, level treads between them (_steps);
- nothing else in it but what hangs together with those steps, near them and not much higher: cheek walls, a landing;
- every surface it cuts through ends at the new face (_Mesh.cut), so no part is left open.

Where one stretch of a flight is none of that, all of it stays (_groups). Whatever else stands in a road stays as
modelled: better a stair left in a road than a damaged building. Only the mesh, its place and the roads decide, so the
tile that draws the model gives the same answer whatever was loaded before."""
import numpy as np

EDGE_M = 0.3            # m kept free beside the carriageway
TOL_M = 0.05            # m a model may stand over the road's ground in it (its plinth's plate, a flush apron)
STAIR_H_M = 3.0         # m over the road: what reaches it is no stair
SKIRT_M = 0.5           # m a cut's face reaches under the ground
GAP_M = 0.3             # m between two things in a road that are looked at as one
AHEAD_M = 5.0           # m past a road piece's ends looked at (its next piece crosses the same flight)
BESIDE_M = 4.0          # m beside the strip where the flight's further steps are looked for
RUN_MAX_M = 60.0        # m along the road: longer is no flight
CELL_M = 0.1            # m, the grid the steps are read on
RISE_M = (0.08, 0.25)   # a step's rise
TREAD_M = (0.2, 1.5)    # a step's depth (a flight crossed askew: more)
STEPS_MIN = 3           # rises one after another that make a flight
FLIGHT_M2 = 0.5         # m2 of steps at least
CHEEK_M = (1.2, 4.0)    # m from the steps: a cheek wall as high as the flight's top, a sloping one or a landing
CHEEK_UP_M = (1.2, 1.5) # m over the flight's top, over the steps beside it
SEAM_M = 0.02
EPS_M = 0.001


def _hyp(x, y):
    return np.sqrt(x * x + y * y)


def _clip(poly, ax, val, keep_below):
    """The part of a convex polygon (a list of rows) on one side of row[ax] == val."""
    out = []
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        da = (val - a[ax]) if keep_below else (a[ax] - val)
        db = (val - b[ax]) if keep_below else (b[ax] - val)
        if da >= 0.0:
            out.append(a)
        if (da > 0.0 and db < 0.0) or (da < 0.0 and db > 0.0):
            p = a + (b - a) * (da / (da - db))
            p[ax] = val
            out.append(p)
    return out if len(out) >= 3 else []


def _merge(iv, gap):
    out = []
    for a, b in sorted(iv):
        if out and a <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _boxes_near(P, tris, seg, reach):
    """Pairs of segments and the triangles whose boxes come near them: {segment: triangle indices}."""
    T = P[tris]
    lo, hi = T.min(1), T.max(1)
    out = {}
    for i in range(len(seg)):
        ax, ay, bx, by = (float(v) for v in seg[i])
        r = float(reach[i])
        m = np.flatnonzero((lo[:, 0] <= max(ax, bx) + r) & (hi[:, 0] >= min(ax, bx) - r)
                           & (lo[:, 1] <= max(ay, by) + r) & (hi[:, 1] >= min(ay, by) - r))
        if len(m):
            out[i] = m
    return out


def _strips(seg, half):
    """The carriageways' strips: (origin, direction, normal, length, half width with EDGE_M), a short piece reaching half
    a carriageway past a bend, so the wedge outside the bend is the road's too (its free ends stay where they are)."""
    ends = {}
    for i, s in enumerate(seg):
        for e in (0, 1):
            ends.setdefault((round(float(s[2 * e]), 2), round(float(s[2 * e + 1]), 2)), []).append((i, e))
    out = []
    for i, s in enumerate(seg):
        d = s[2:] - s[:2]
        ln = float(_hyp(d[0], d[1]))
        if ln < 1e-6:
            out.append(None)
            continue
        d = d / ln
        w = float(half[i]) + EDGE_M
        ext = [0.0, 0.0]
        for e in (0, 1):
            for j, e2 in ends[(round(float(s[2 * e]), 2), round(float(s[2 * e + 1]), 2))]:
                if j == i:
                    continue
                o = seg[j][2:] - seg[j][:2]
                lo = float(_hyp(o[0], o[1]))
                if lo < 1e-6:
                    continue
                sgn = 1.0 if e != e2 else -1.0          # (both directions along the road)
                c = sgn * float(d[0] * o[0] + d[1] * o[1]) / lo
                if c < 0.0:
                    continue                            # (a side street or a hairpin: its own strip covers it)
                sn = min(1.0, abs(float(d[0] * o[1] - d[1] * o[0]) / lo))
                ext[e] = max(ext[e], w * sn / (1.0 + c))        # (w tan(turn / 2): to the bend's outer corner)
        out.append((s[:2] - d * ext[0], d, np.array([-d[1], d[0]]), ln + ext[0] + ext[1], w))
    return out


def _local(P, st):
    """P's (along, across, z) in a strip's frame."""
    o, d, n = st[0], st[1], st[2]
    x, y = P[:, 0] - o[0], P[:, 1] - o[1]
    return np.stack([x * d[0] + y * d[1], x * n[0] + y * n[1], P[:, 2]], 1)


def _in_strip(L, tris, cand, st):
    """[(triangle, its polygon inside the strip)] in the strip's frame."""
    ln, w = st[3], st[4] - EPS_M                # (a cut's own face stands on the edge)
    T = L[tris[cand]]
    m = (T[:, :, 0].max(1) > 0.0) & (T[:, :, 0].min(1) < ln) & (T[:, :, 1].max(1) > -w) & (T[:, :, 1].min(1) < w)
    out = []
    for k in np.flatnonzero(m).tolist():
        poly = [T[k, 0], T[k, 1], T[k, 2]]
        for ax, val, below in ((0, 0.0, False), (0, ln, True), (1, -w, False), (1, w, True)):
            poly = _clip(poly, ax, val, below)
            if not poly:
                break
        if poly:
            out.append((int(cand[k]), np.array(poly)))
    return out


def _over_road(L, st, road_z):
    """Points' (strip's frame) heights over the road's ground."""
    o, d, n = st[0], st[1], st[2]
    return L[:, 2] - road_z(np.stack([o[0] + L[:, 0] * d[0] + L[:, 1] * n[0], o[1] + L[:, 0] * d[1] + L[:, 1] * n[1]], 1))


def _pieces(L, tris, cand, st, road_z):
    """What stands in a strip: (rows (from, to, across from, across to, lowest, highest over the road), the pieces)."""
    polys = [p for _t, p in _in_strip(L, tris, cand, st)]
    if not polys:
        return np.zeros((0, 6)), polys
    up = _over_road(np.concatenate(polys), st, road_z)
    rows, k = [], 0
    for p in polys:
        u = up[k:k + len(p)]
        k += len(p)
        rows.append((p[:, 0].min(), p[:, 0].max(), p[:, 1].min(), p[:, 1].max(), u.min(), u.max()))
    return np.array(rows), polys


def _tops(L, tris, cand, s0, v0, shape, G):
    """The grid's heights: the model's highest surface lower than STAIR_H_M over the ground G, the ground where none is."""
    H = G.copy()
    for t in tris[cand]:
        a, b, c = L[t]
        det = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(det) < 1e-6:
            continue
        i0 = max(0, int(np.ceil((min(a[0], b[0], c[0]) - s0) / CELL_M - 0.5)))
        i1 = min(shape[0], int(np.floor((max(a[0], b[0], c[0]) - s0) / CELL_M - 0.5)) + 1)
        j0 = max(0, int(np.ceil((min(a[1], b[1], c[1]) - v0) / CELL_M - 0.5)))
        j1 = min(shape[1], int(np.floor((max(a[1], b[1], c[1]) - v0) / CELL_M - 0.5)) + 1)
        if i0 >= i1 or j0 >= j1:
            continue
        x = (s0 + (np.arange(i0, i1) + 0.5) * CELL_M - c[0])[:, None]
        y = (v0 + (np.arange(j0, j1) + 0.5) * CELL_M - c[1])[None, :]
        wa = ((b[1] - c[1]) * x + (c[0] - b[0]) * y) / det
        wb = ((c[1] - a[1]) * x + (a[0] - c[0]) * y) / det
        z = wa * a[2] + wb * b[2] + (1.0 - wa - wb) * c[2]
        g = G[i0:i1, j0:j1]
        ok = (wa >= -1e-9) & (wb >= -1e-9) & (wa + wb <= 1.0 + 1e-9) & (z > H[i0:i1, j0:j1]) & (z - g < STAIR_H_M)
        H[i0:i1, j0:j1][ok] = z[ok]
    return H


def _steps(H):
    """The grid's cells that are treads of a flight along the second axis: STEPS_MIN rises or more one after another, all
    up or all down, each RISE_M, with level treads TREAD_M deep between them."""
    out = np.zeros(H.shape, bool)
    lo, hi = round(TREAD_M[0] / CELL_M), round(TREAD_M[1] / CELL_M)
    D = np.diff(H, axis=1)
    for i in np.flatnonzero((np.abs(D) >= RISE_M[0]).sum(1) >= STEPS_MIN).tolist():
        d = D[i]
        at = np.flatnonzero(np.abs(d) > SEAM_M).tolist()        # (a ramp has no level cells: no treads)
        k = 0
        while k < len(at):
            m, sg = k, d[at[k]] > 0.0
            while m < len(at) and RISE_M[0] <= abs(d[at[m]]) <= RISE_M[1] and (d[at[m]] > 0.0) == sg:
                if m > k:
                    q = H[i, at[m - 1] + 1:at[m] + 1]
                    if not lo <= len(q) <= hi or q.max() - q.min() > SEAM_M:
                        break
                m += 1
            if m - k >= STEPS_MIN:
                # (and what the first and the last rise lead to, a tread's depth of it, if level)
                a, b = at[k] + 1, at[m - 1] + 1
                out[i, a:b] = True
                for q in (range(b, min(b + hi, H.shape[1])), range(a - 1, max(a - 1 - hi, -1), -1)):
                    for j in q:
                        if abs(H[i, j] - H[i, q[0]]) > SEAM_M:
                            break
                        out[i, j] = True
            k = max(m, k + 1)
    return out


def _around(H):
    """Every cell's highest value of it and the eight round it."""
    W = np.full((H.shape[0] + 2, H.shape[1] + 2), -np.inf)
    W[1:-1, 1:-1] = H
    return np.max([W[i:i + H.shape[0], j:j + H.shape[1]] for i in range(3) for j in range(3)], axis=0)


def _is_flight(L, tris, cand, st, a, b, c0, c1, polys, road_z):
    """Whether all that stands in the strip from a to b, c0 to c1 across, is a flight of steps with its cheek walls."""
    s0, v0 = a - CELL_M, c0 - BESIDE_M
    shape = (int(np.ceil((b - a) / CELL_M)) + 2, int(np.ceil((c1 - c0 + 2.0 * BESIDE_M) / CELL_M)))
    s, v = s0 + (np.arange(shape[0]) + 0.5) * CELL_M, v0 + (np.arange(shape[1]) + 0.5) * CELL_M
    Q = np.stack([np.repeat(s, shape[1]), np.tile(v, shape[0]), np.zeros(shape[0] * shape[1])], 1)
    G = -_over_road(Q, st, road_z).reshape(shape)
    H = _tops(L, tris, cand, s0, v0, shape, G)
    up = H - G > TOL_M
    S = (_steps(H) | _steps(H.T).T) & up
    if S.sum() * CELL_M * CELL_M < FLIGHT_M2:
        return False
    inside = up & ((s > a) & (s < b))[:, None] & ((v > c0) & (v < c1))[None, :]
    if not inside.any():
        return False
    # from the steps outwards over what stands beside them; with it goes the height of the steps it was reached from
    top = float(H[S].max()) + CHEEK_UP_M[0]
    R = np.where(S, H, -np.inf)
    ok = S.copy()
    for k in range(round(CHEEK_M[1] / CELL_M)):
        W = _around(R)
        new = up & ~ok & (W > -np.inf) & ((H <= W + CHEEK_UP_M[1]) | ((H <= top) & (k < round(CHEEK_M[0] / CELL_M))))
        if not new.any():
            break
        R[new] = W[new]
        ok |= new
    if (inside & ~ok).any():
        return False
    # nothing higher than the surfaces seen from above: a sheet, a rail, a wall without a top is none of them
    W = _around(H)
    p = np.concatenate(polys)
    i = np.clip(np.floor((p[:, 0] - s0) / CELL_M).astype(np.int64), 0, shape[0] - 1)
    j = np.clip(np.floor((p[:, 1] - v0) / CELL_M).astype(np.int64), 0, shape[1] - 1)
    return bool((p[:, 2] <= W[i, j] + 0.1).all())


def _runs(P, tris, st, half, road_z):
    """The stretches of a strip where the model stands in it: [((from, to, across from, across to), whether that is a
    flight of steps to be cut)]."""
    o, d, n, ln, w = st
    wide = (o - d * AHEAD_M, d, n, ln + 2.0 * AHEAD_M, w)
    L = _local(P, wide)
    T = L[tris]
    cand = np.flatnonzero((T[:, :, 0].max(1) > -1.0) & (T[:, :, 0].min(1) < wide[3] + 1.0)
                          & (T[:, :, 1].max(1) > -w - BESIDE_M) & (T[:, :, 1].min(1) < w + BESIDE_M))
    B, polys = _pieces(L, tris, cand, wide, road_z)
    if not len(B):
        return []
    high = B[:, 5] >= STAIR_H_M
    beside = high & ((B[:, 2] >= half) | (B[:, 3] <= -half))         # (only in the edge beside the carriageway)
    stands = (B[:, 5] > TOL_M) & ~beside
    out = []
    for a, b in _merge(B[stands][:, :2].tolist(), GAP_M):
        if b <= AHEAD_M or a >= AHEAD_M + ln:
            continue
        # (a side wall stands right on the end)
        at = max(a - AHEAD_M, 0.0) - 5.0 * EPS_M, min(b - AHEAD_M, ln) + 5.0 * EPS_M
        here = (B[:, 1] >= a - GAP_M) & (B[:, 0] <= b + GAP_M)
        if not SEAM_M < b - a <= RUN_MAX_M or (here & high & ~beside).any():
            out.append(((*at, -w, w), False))
            continue
        e = B[here & beside]
        c0 = max([-w] + (e[e[:, 3] <= -half][:, 3] + 0.01).tolist())
        c1 = min([w] + (e[e[:, 2] >= half][:, 2] - 0.01).tolist())
        inn = here & (B[:, 3] > c0 + EPS_M) & (B[:, 2] < c1 - EPS_M)
        if not (inn & stands & (B[:, 1] > AHEAD_M) & (B[:, 0] < AHEAD_M + ln)).any():
            continue
        out.append(((*at, c0, c1), _is_flight(L, tris, cand, wide, a, b, c0, c1,
                                              [polys[k] for k in np.flatnonzero(inn).tolist()], road_z)))
    return out


def _groups(runs):
    """The runs [(strip, stretch, flight or not)] that touch, together: one flight in a road's next pieces."""
    box = []
    for st, (a, b, c0, c1), _ok in runs:
        c = np.array([st[0] + st[1] * s + st[2] * v for s in (a, b) for v in (c0, c1)])
        box.append((c.min(0) - GAP_M / 2.0, c.max(0) + GAP_M / 2.0))
    left, out = list(range(len(runs))), []
    while left:
        grp, k = [left.pop(0)], 0
        while k < len(grp):
            lo, hi = box[grp[k]]
            hit = [j for j in left if (box[j][0] <= hi).all() and (box[j][1] >= lo).all()]
            left = [j for j in left if j not in hit]
            grp += hit
            k += 1
        out.append([runs[j] for j in sorted(grp)])
    return out


def _skyline(segs):
    """The upper outline of the lines [(t0, z0, t1, z1, ...)], t0 < t1: [(t0, t1, index)]."""
    ts = {t for q in segs for t in (q[0], q[2])}
    A = np.array([q[:4] for q in segs])
    k = (A[:, 3] - A[:, 1]) / (A[:, 2] - A[:, 0])
    c = A[:, 1] - k * A[:, 0]
    for i in range(len(A)):
        dk = k - k[i]
        j = np.flatnonzero(np.abs(dk) > 1e-6)
        x = (c[i] - c[j]) / dk[j]
        ts.update(x[(x > np.maximum(A[i, 0], A[j, 0])) & (x < np.minimum(A[i, 2], A[j, 2]))].tolist())
    ts, out = sorted(ts), []
    for t0, t1 in zip(ts[:-1], ts[1:]):
        m = (t0 + t1) / 2.0
        on = np.flatnonzero((A[:, 0] <= m) & (A[:, 2] >= m))
        if t1 - t0 < 1e-6 or not len(on):
            continue
        i = int(on[np.argmax(k[on] * m + c[on])])
        if out and out[-1][2] == i and out[-1][1] == t0:
            out[-1] = (out[-1][0], t1, i)
        else:
            out.append((t0, t1, i))
    return out


class _Mesh:
    """A mesh's vertex rows (x y z, u v, nx ny nz) with its triangles, to be cut."""

    def __init__(self, P, tris, uv, N, mats):
        self.has_uv, self.has_n, self.has_m = uv is not None, N is not None, mats is not None
        self.V = np.concatenate([P, np.zeros((len(P), 2)) if uv is None else np.asarray(uv, np.float64)[:, :2],
                                 np.zeros((len(P), 3)) if N is None else np.asarray(N, np.float64)[:, :3]], 1)
        self.T = np.asarray(tris, np.int64)
        self.M = np.zeros(len(self.T), np.int64) if mats is None else np.asarray(mats)

    def cut(self, st, a, b, c0, c1, road_z):
        """Everything in the strip st from a to b, c0 to c1 across, out; where a surface was cut, a face from the upper
        outline of the cut down to SKIRT_M under the ground. The number of cuts, 1 or 0 (nothing there); None, and
        nothing done, where a cut part would stay open (it reaches over that outline) or something reaches STAIR_H_M
        over the road."""
        o, d, n = st[0], st[1], st[2]
        V = self.V
        L = _local(V, st)
        T = L[self.T]
        m = np.flatnonzero((T[:, :, 0].max(1) > a + EPS_M) & (T[:, :, 0].min(1) < b - EPS_M)
                           & (T[:, :, 1].max(1) > c0 + EPS_M) & (T[:, :, 1].min(1) < c1 - EPS_M))
        rows, tri, mat = [], [], []

        def put(poly, mt):
            k = len(rows)
            for p in poly:
                q = p.copy()
                q[0], q[1] = o[0] + p[0] * d[0] + p[1] * n[0], o[1] + p[0] * d[1] + p[1] * n[1]
                rows.append(q)
            for i in range(1, len(poly) - 1):
                e, f = poly[i][:3] - poly[0][:3], poly[i + 1][:3] - poly[0][:3]
                c = (e[1] * f[2] - e[2] * f[1], e[2] * f[0] - e[0] * f[2], e[0] * f[1] - e[1] * f[0])
                if c[0] * c[0] + c[1] * c[1] + c[2] * c[2] > 1e-14:         # (no slivers)
                    tri.append((k, k + i, k + i + 1))
                    mat.append(mt)
        # the four sides, the way round that has the carriageway on its left: (axis, at, direction, the face's normal)
        sides = ((0, a, -1.0, d), (0, b, 1.0, -d), (1, c0, 1.0, n), (1, c1, -1.0, -n))
        gone, ends, lines = [], ([], [], [], []), ([], [], [], [])
        for t in m.tolist():
            R = V[self.T[t]].copy()
            R[:, :2] = L[self.T[t], :2]
            poly, outside = [R[0], R[1], R[2]], []
            for ax, val, below in ((0, a, False), (0, b, True), (1, c0, False), (1, c1, True)):
                out = _clip(poly, ax, val, not below)
                poly = _clip(poly, ax, val, below)
                if out:
                    outside.append(out)
                if not poly:
                    break
            if not poly:
                continue
            gone.append(t)
            mt = self.M[t]
            for out in outside:
                put(out, mt)
            x1, y1, x2, y2 = R[1, 0] - R[0, 0], R[1, 1] - R[0, 1], R[2, 0] - R[0, 0], R[2, 1] - R[0, 1]
            level = abs(x1 * y2 - x2 * y1) > 1e-9           # (not upright)
            if _over_road(np.array(poly), st, road_z).max() >= STAIR_H_M:
                return None
            for e, (ax, val, _dir, _f) in enumerate(sides):
                on = sorted((p for p in poly if p[ax] == val), key=lambda p: float(p[1 - ax]))
                ends[e].extend(on)
                if level and len(on) >= 2 and on[-1][1 - ax] - on[0][1 - ax] > 1e-6:
                    lines[e].append((float(on[0][1 - ax]), float(on[0][2]), float(on[-1][1 - ax]), float(on[-1][2]),
                                     on[0], on[-1], mt))
        if not gone:
            return 0
        for e, (_ax, _val, sg, f) in enumerate(sides):
            if not ends[e]:
                continue
            E = np.array(ends[e])
            E = E[_over_road(E, st, road_z) > TOL_M]
            if not len(E):
                continue
            t, top = E[:, 1 - _ax], np.full(len(E), -np.inf)
            sky = _skyline(lines[e]) if lines[e] else []
            for t0, t1, i in sky:
                q = lines[e][i]
                near = (t >= t0 - SEAM_M) & (t <= t1 + SEAM_M)
                z = q[1] + (q[3] - q[1]) * (np.clip(t, t0, t1) - q[0]) / (q[2] - q[0])
                top[near] = np.maximum(top[near], z[near])
            if (E[:, 2] > top + SEAM_M).any():
                return None
            for t0, t1, i in sky:
                q = lines[e][i]
                p0, p1 = (q[4] + (q[5] - q[4]) * ((x - q[0]) / (q[2] - q[0])) for x in (t0, t1))
                p, r = (p0, p1) if sg > 0.0 else (p1, p0)
                gr = np.array([p[2], r[2]]) - _over_road(np.array([p, r]), st, road_z)
                if p[2] <= gr[0] and r[2] <= gr[1]:
                    continue
                p[5:], r[5:] = (f[0], f[1], 0.0), (f[0], f[1], 0.0)
                pb, rb = p.copy(), r.copy()
                pb[2], rb[2] = min(p[2], gr[0] - SKIRT_M), min(r[2], gr[1] - SKIRT_M)
                # texture down the face as along the cut: a metre is a metre
                s = float(_hyp(*(r[3:5] - p[3:5]))) / float(_hyp(*(r[:2] - p[:2])))
                pb[4], rb[4] = p[4] + s * (p[2] - pb[2]), r[4] + s * (r[2] - rb[2])
                put([p, r, rb, pb], q[6])
        keep = np.ones(len(self.T), bool)
        keep[gone] = False
        k = len(V)
        self.T, self.M = self.T[keep], self.M[keep]
        if tri:
            self.V = np.concatenate([V, np.array(rows)])
            self.T = np.concatenate([self.T, np.array(tri, np.int64) + k])
            self.M = np.concatenate([self.M, np.array(mat, self.M.dtype)])
        return 1

    def result(self):
        used = np.zeros(len(self.V), bool)
        used[self.T] = True
        idx = np.cumsum(used) - 1
        V = self.V[used]
        return (V[:, :3], idx[self.T], V[:, 3:5] if self.has_uv else None, V[:, 5:8] if self.has_n else None,
                self.M if self.has_m else None)


def clear_roads(P, tris, uv, N, mats, seg, half, road_z):
    """A model's mesh with its outside stairs off the roads: (P, tris, uv, N, mats, the number of cuts), or None where
    none was cut. P (n, 3), the triangles, the texture coordinates, the normals (either may be None), the triangles'
    materials (or None); seg (S, 4), half (S,): the carriageways, in P's frame; road_z(xy (k, 2)) -> the ground's heights
    there, in P's."""
    P = np.asarray(P, np.float64)
    tris = np.asarray(tris, np.int64).reshape(-1, 3)
    seg, half = np.asarray(seg, np.float64).reshape(-1, 4), np.asarray(half, np.float64)
    if not len(tris) or not len(seg):
        return None
    # (an order of the roads' own: the cells they came from may be read in any)
    order = np.lexsort((half, seg[:, 3], seg[:, 2], seg[:, 1], seg[:, 0]))
    seg, half = seg[order], half[order]
    strips = _strips(seg, half)
    # (what is a flight is asked of the model as it is, before any cut)
    runs = [(strips[i], at, ok) for i in _boxes_near(P, tris, seg, half * 2.0 + 2.0 * EDGE_M) if strips[i] is not None
            for at, ok in _runs(P, tris, strips[i], float(half[i]), road_z)]
    if not any(ok for _st, _at, ok in runs):
        return None
    mesh, cuts = _Mesh(P, tris, uv, N, mats), 0
    for grp in _groups(runs):
        if not all(ok for _st, _at, ok in grp):
            continue
        was = mesh.V, mesh.T, mesh.M
        got = [mesh.cut(st, *at, road_z) for st, at, _ok in grp]
        if None in got:
            mesh.V, mesh.T, mesh.M = was
        else:
            cuts += sum(got)
    return (*mesh.result(), cuts) if cuts else None
