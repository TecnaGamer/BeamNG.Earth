"""The outside stairs, ramps and cheek walls of 3-D models (3dmr.eu, local ones), kept off the roads.

A model stands where its building is mapped, stairs and all, and a road mapped over the foot of the stairs then ran into
them: the US Capitol's east stairs stood 0.2-1.4 m high across a 4 m service road (2026-12-27). clear_roads takes a
model's mesh and the carriageways near it (buildings.carriageway_segments) and

- shortens the flight: its vertices are drawn together towards the building, its top where it was, until its foot is at
  the carriageway's edge, no steeper than the steepest outdoor step (MAX_SLOPE);
- cuts off whatever still stands in the carriageway (a flight that would get too steep, one hanging together with a
  terrace beside it, one the road crosses at its top), with a face down to the ground at the cut.

What reaches STAIR_H_M or more over the road is a wall, a tower, an arch: left as modelled. Only the mesh, its place and
the roads decide, so the tile that draws the model gives the same answer whatever was loaded before."""
import numpy as np

EDGE_M = 0.3            # m kept free beside the carriageway
TOL_M = 0.05            # m a model may stand over the road's ground in it (its plinth's plate, a flush apron)
STAIR_H_M = 3.0         # m over the road: lower is a stair, a ramp, a cheek wall, higher a wall of the building
BURY_M = 0.15           # m under the ground where a shortened flight meets the carriageway's edge
SKIRT_M = 0.5           # m a cut's face reaches under the ground
MAX_SLOPE = 0.23 / 0.3  # the steepest outdoor step (buildings.STOOP_RISE_MAX over STOOP_TREAD)
JOIN_M = 1.0            # m between two blocked stretches that are one flight's (two cheek walls and the steps between)
TURN_COS = 0.94         # roads within 20 degrees of each other pass one flight; else it is only cut
RUN_MAX_M = 40.0        # m the longest flight looked at
STEP_M = 0.25           # m between the samples of a flight's profile
LANDING_M = 1.5         # m without a rise: the flight's top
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


def _minus(iv, cut):
    """The intervals iv without the intervals cut."""
    for c0, c1 in cut:
        nxt = []
        for a, b in iv:
            if c1 <= a or c0 >= b:
                nxt.append([a, b])
                continue
            if c0 > a:
                nxt.append([a, c0])
            if c1 < b:
                nxt.append([c1, b])
        iv = nxt
    return iv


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


def _blocked(polys, st, road_z):
    """The stretches [[from, to]] along a strip where the model stands in it, lower than STAIR_H_M over the road."""
    if not polys:
        return []
    pts = np.concatenate([p for _, p in polys])
    o, d, n = st[0], st[1], st[2]
    g = road_z(np.stack([o[0] + pts[:, 0] * d[0] + pts[:, 1] * n[0], o[1] + pts[:, 0] * d[1] + pts[:, 1] * n[1]], 1))
    up = pts[:, 2] - g
    low, wall, k = [], [], 0
    for _, p in polys:
        u, s = up[k:k + len(p)], p[:, 0]
        k += len(p)
        a, b = float(s.min()), float(s.max())
        lo, hi = float(u.min()), float(u.max())
        if hi <= TOL_M or lo >= STAIR_H_M:
            continue
        (wall if hi >= STAIR_H_M else low).append([a, b])
    return [iv for iv in _minus(_merge(low, SEAM_M), _merge(wall, SEAM_M)) if iv[1] - iv[0] > SEAM_M]


def _profile(P, tris, o, u, n, u0, u1, d0, z0):
    """(distances, heights) of the model's surface from the carriageway's edge (d0 along n) towards the building,
    along the middle of the flight [u0, u1]: the median over five lines of the highest surface that starts
    under z0 and rises from step to step by no more than half STAIR_H_M; nan where there is none."""
    ds = d0 + STEP_M * (np.arange(int(RUN_MAX_M / STEP_M)) + 0.5)
    T = P[tris]
    x, y = T[:, :, 0] - o[0], T[:, :, 1] - o[1]
    a, b, z = x * u[0] + y * u[1], x * n[0] + y * n[1], T[:, :, 2]
    det = (b[:, 1] - b[:, 2]) * (a[:, 0] - a[:, 2]) + (a[:, 2] - a[:, 1]) * (b[:, 0] - b[:, 2])
    m = (np.abs(det) > 1e-9) & (a.min(1) <= u1) & (a.max(1) >= u0) & (b.max(1) >= d0) & (b.min(1) <= ds[-1])
    a, b, z, det = a[m], b[m], z[m], det[m]
    H = np.full((5, len(ds)), np.nan)
    for i in range(5):
        q = u0 + (u1 - u0) * (0.3 + 0.1 * i)
        near = (a.min(1) <= q) & (a.max(1) >= q)
        A, B, Z, D = a[near], b[near], z[near], det[near]
        prev = None
        for j, dd in enumerate(ds.tolist()):
            w0 = ((B[:, 1] - B[:, 2]) * (q - A[:, 2]) + (A[:, 2] - A[:, 1]) * (dd - B[:, 2])) / D
            w1 = ((B[:, 2] - B[:, 0]) * (q - A[:, 2]) + (A[:, 0] - A[:, 2]) * (dd - B[:, 2])) / D
            hit = (w0 >= 0.0) & (w1 >= 0.0) & (w0 + w1 <= 1.0)
            h = (w0 * Z[:, 0] + w1 * Z[:, 1] + (1.0 - w0 - w1) * Z[:, 2])[hit]
            h = h[h <= (z0 if prev is None else prev + STAIR_H_M / 2.0)]
            if not len(h):
                if prev is not None:
                    break
                continue
            H[i, j] = prev = float(h.max())
    out = np.full(len(ds), np.nan)
    for j in range(len(ds)):
        v = np.sort(H[:, j][~np.isnan(H[:, j])])
        if len(v) >= 3:
            out[j] = v[len(v) // 2]
    return ds, out


def _shorten(P, tris, N, runs, road_z):
    """The flight standing in the runs [(strip, from, to)] of one carriageway drawn together to the carriageway's edge:
    (P, N) or None where it cannot be."""
    d = runs[0][0][1]
    for st, _a, _b in runs:
        if abs(float(st[1][0] * d[0] + st[1][1] * d[1])) < TURN_COS:
            return None
    o = runs[0][0][0]
    u = d
    corners = []
    for st, a, b in runs:
        for s in (a, b):
            for w in (-st[4], st[4]):
                corners.append(st[0] + st[1] * s + st[2] * w)
    C = np.array(corners) - o
    along = C[:, 0] * u[0] + C[:, 1] * u[1]
    u0, u1 = float(along.min()) - SEAM_M, float(along.max()) + SEAM_M
    best = None
    for n in (np.array([-u[1], u[0]]), np.array([u[1], -u[0]])):
        edge = float((C[:, 0] * n[0] + C[:, 1] * n[1]).max())
        z0 = float(road_z((o + u * ((u0 + u1) / 2.0) + n * edge)[None])[0]) + STAIR_H_M
        ds, h = _profile(P, tris, o, u, n, u0, u1, edge, z0)
        if np.isnan(h[0]):
            continue
        if best is None or h[0] > best[3][0]:
            best = (n, edge, ds, h)
    if best is None:
        return None
    n, edge, ds, h = best
    top_j, top = 0, float(h[0])
    for j in range(1, len(ds)):
        if np.isnan(h[j]) or ds[j] - ds[top_j] > LANDING_M:
            break
        if h[j] > top + 0.01:
            top_j, top = j, float(h[j])
    d_top = float(ds[top_j]) + STEP_M / 2.0
    q = np.array([o + u * (u0 + (u1 - u0) * t) + n * edge for t in (0.0, 0.25, 0.5, 0.75, 1.0)])
    g = float(road_z(q).min()) - BURY_M
    if top - g < TOL_M:
        return None
    # the flight's own slope carries its foot this far out; that foot goes to the edge
    x, y = P[:, 0] - o[0], P[:, 1] - o[1]
    a, b = x * u[0] + y * u[1], x * n[0] + y * n[1]
    inside = (a >= u0) & (a <= u1) & (b < d_top) & (b > edge - RUN_MAX_M)
    if not inside.any():
        return None
    # ... of every surface of the block (a cheek wall is higher than its steps): the outermost point over the ground
    T = tris[inside[tris].any(1)]
    if (~inside[T] & (b[T] < d_top - SEAM_M)).any():
        return None                                     # (it hangs together with something beside it)
    za, foot = P[:, 2], d_top
    for i, j in ((0, 1), (1, 2), (2, 0)):
        p, r = T[:, i], T[:, j]
        for s, t in ((p, r), (r, p)):
            up = za[s] > g
            if up.any():
                foot = min(foot, float(b[s][up].min()))
            c = up & (za[t] <= g)
            if c.any():
                f = (za[s][c] - g) / (za[s][c] - za[t][c])
                foot = min(foot, float((b[s][c] + (b[t][c] - b[s][c]) * f).min()))
    if foot >= edge:
        return None
    if d_top - edge < SEAM_M:
        return None
    k = (d_top - edge) / (d_top - foot)
    if (top - g) / (d_top - edge) > MAX_SLOPE:
        return None
    P = P.copy()
    move = (d_top - b[inside]) * (1.0 - k)
    P[inside, 0] += n[0] * move
    P[inside, 1] += n[1] * move
    if N is not None:
        N = np.array(N, np.float64)
        v = N[inside]
        c = (v[:, 0] * n[0] + v[:, 1] * n[1]) * (1.0 / k - 1.0)
        v[:, 0] += c * n[0]
        v[:, 1] += c * n[1]
        v /= np.maximum(np.sqrt(v[:, 0] * v[:, 0] + v[:, 1] * v[:, 1] + v[:, 2] * v[:, 2]), 1e-12)[:, None]
        N[inside] = v
    return P, N


class _Mesh:
    """A mesh's vertex rows (x y z, u v, nx ny nz) with its triangles, to be cut."""

    def __init__(self, P, tris, uv, N, mats):
        self.has_uv, self.has_n, self.has_m = uv is not None, N is not None, mats is not None
        self.V = np.concatenate([P, np.zeros((len(P), 2)) if uv is None else np.asarray(uv, np.float64)[:, :2],
                                 np.zeros((len(P), 3)) if N is None else np.asarray(N, np.float64)[:, :3]], 1)
        self.T = np.asarray(tris, np.int64)
        self.M = np.zeros(len(self.T), np.int64) if mats is None else np.asarray(mats)

    def cut(self, st, a, b, road_z):
        """Everything lower than STAIR_H_M over the road in the strip st from a to b, out; a face down to SKIRT_M under
        the ground where a surface was cut."""
        o, d, n, _ln, w = st
        V = self.V
        L = _local(V, st)
        T = L[self.T]
        m = np.flatnonzero((T[:, :, 0].max(1) > a) & (T[:, :, 0].min(1) < b) & (T[:, :, 1].max(1) > -w)
                           & (T[:, :, 1].min(1) < w))
        if not len(m):
            return False
        g = road_z(V[self.T[m]].reshape(-1, 8)[:, :2]).reshape(-1, 3)
        m = m[(T[m, :, 2] - g).min(1) < STAIR_H_M]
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
        gone = []
        for t in m.tolist():
            R = V[self.T[t]].copy()
            R[:, :2] = L[self.T[t], :2]
            x1, y1, x2, y2 = R[1, 0] - R[0, 0], R[1, 1] - R[0, 1], R[2, 0] - R[0, 0], R[2, 1] - R[0, 1]
            up = x1 * y2 - x2 * y1 > 1e-9
            poly, outside = [R[0], R[1], R[2]], []
            for ax, val, below in ((0, a, False), (0, b, True), (1, -w, False), (1, w, True)):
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
            if not up:
                continue
            for ax, val, sg in ((0, a, 1.0), (0, b, -1.0), (1, -w, 1.0), (1, w, -1.0)):
                for i in range(len(poly)):
                    p, q = poly[i], poly[(i + 1) % len(poly)]
                    if p[ax] != val or q[ax] != val or abs(p[1 - ax] - q[1 - ax]) < 1e-6:
                        continue
                    xy = np.array([[o[0] + r[0] * d[0] + r[1] * n[0], o[1] + r[0] * d[1] + r[1] * n[1]] for r in (p, q)])
                    gr = road_z(xy)
                    if p[2] <= gr[0] and q[2] <= gr[1]:
                        continue
                    f = (d if ax == 0 else n) * sg      # (the face looks into the carriageway)
                    p, q = p.copy(), q.copy()
                    p[5:], q[5:] = (f[0], f[1], 0.0), (f[0], f[1], 0.0)
                    pb, qb = p.copy(), q.copy()
                    pb[2], qb[2] = min(p[2], gr[0] - SKIRT_M), min(q[2], gr[1] - SKIRT_M)
                    # texture down the face as along the cut: a metre is a metre
                    e = float(_hyp(*(q[:2] - p[:2])))
                    s = float(_hyp(*(q[3:5] - p[3:5]))) / e
                    pb[4], qb[4] = p[4] + s * (p[2] - pb[2]), q[4] + s * (q[2] - qb[2])
                    # (the piece runs counter-clockwise from above, the carriageway on its left: so does the face)
                    put([p, q, qb, pb], mt)
        if not gone:
            return False
        keep = np.ones(len(self.T), bool)
        keep[gone] = False
        k = len(V)
        if rows:
            self.V = np.concatenate([V, np.array(rows)])
            self.T = np.concatenate([self.T[keep], np.array(tri, np.int64) + k])
            self.M = np.concatenate([self.M[keep], np.array(mat, self.M.dtype)])
        else:
            self.T, self.M = self.T[keep], self.M[keep]
        return True

    def result(self):
        used = np.zeros(len(self.V), bool)
        used[self.T] = True
        idx = np.cumsum(used) - 1
        V = self.V[used]
        return (V[:, :3], idx[self.T], V[:, 3:5] if self.has_uv else None, V[:, 5:8] if self.has_n else None,
                self.M if self.has_m else None)


def _find(P, tris, near, strips, road_z):
    """The blocked runs [(strip, from, to)] of a mesh."""
    runs = []
    for i, cand in near.items():
        st = strips[i]
        if st is None:
            continue
        L = _local(P, st)
        for a, b in _merge(_blocked(_in_strip(L, tris, cand, st), st, road_z), JOIN_M):
            runs.append((st, a - 5.0 * EPS_M, b + 5.0 * EPS_M))      # (a side wall stands right on the end)
    return runs


def _groups(runs):
    """The runs one flight stands in: those whose ground touches (a road's next pieces)."""
    box = []
    for st, a, b in runs:
        c = np.array([st[0] + st[1] * s + st[2] * w for s in (a, b) for w in (-st[4], st[4])])
        box.append((c.min(0) - JOIN_M / 2.0, c.max(0) + JOIN_M / 2.0))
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


def clear_roads(P, tris, uv, N, mats, seg, half, road_z):
    """A model's mesh with its outside stairs off the roads: (P, tris, uv, N, mats, {"shortened": n, "cut": n}), or None
    where none stands in one. P (n, 3), the triangles, the texture coordinates, the normals (either may be None), the
    triangles' materials (or None); seg (S, 4), half (S,): the carriageways, in P's frame; road_z(xy (k, 2)) -> the
    ground's heights there, in P's."""
    P = np.asarray(P, np.float64)
    tris = np.asarray(tris, np.int64).reshape(-1, 3)
    seg, half = np.asarray(seg, np.float64).reshape(-1, 4), np.asarray(half, np.float64)
    if not len(tris) or not len(seg):
        return None
    # (an order of the roads' own: the cells they came from may be read in any)
    order = np.lexsort((half, seg[:, 3], seg[:, 2], seg[:, 1], seg[:, 0]))
    seg, half = seg[order], half[order]
    strips = _strips(seg, half)
    reach = half * 2.0 + 2.0 * EDGE_M
    runs = _find(P, tris, _boxes_near(P, tris, seg, reach), strips, road_z)
    if not runs:
        return None
    info = {"shortened": 0, "cut": 0}
    for grp in _groups(runs):
        got = _shorten(P, tris, N, grp, road_z)
        if got is not None:
            P, N = got
            info["shortened"] += 1
    mesh = _Mesh(P, tris, uv, N, mats)
    for st, a, b in _find(P, tris, _boxes_near(P, tris, seg, reach), strips, road_z):
        info["cut"] += bool(mesh.cut(st, a, b, road_z))
    return (*mesh.result(), info)
