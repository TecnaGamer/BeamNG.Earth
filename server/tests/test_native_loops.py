"""The native loops for frontage paving, line thinning, segment distances and ring areas against the Python they replaced
(kept here as the reference), bit for bit."""
import math
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import buildings
import dnp
import roadmesh
import roads
import sidewalks


def area2(p):
    x, y = p[:, 0], p[:, 1]
    return float(dnp.dot(x, np.concatenate((y[1:], y[:1]))) - dnp.dot(np.concatenate((x[1:], x[:1])), y))


def frontage_mesh(poly, fan, mask):
    """Insert an inner row only at a pavement boundary. Keep the broad interior light."""
    step = np.roll(poly, -1, axis=0) - poly
    distance = dnp.hypot(*step.T)
    good = distance > 1e-6
    if not good.all():
        return poly, fan
    samples = [np.arange(n) / n for n in np.maximum(1, np.ceil(distance / 1.4).astype(int))]
    full_edge = np.concatenate([a + t[:, None] * d for a, d, t in zip(poly, step, samples)])
    weight = roadmesh._frontage_weight(full_edge, mask)
    if np.all(weight >= .99):
        return poly, fan
    # Pull both ends of each edge inwards far enough to put a vertex behind the fade.
    centre = poly.mean(axis=0)
    normal = np.c_[-step[:, 1], step[:, 0]] * (1 if area2(poly) > 0 else -1) / distance[:, None]
    clearance = np.sum((centre - poly) * normal, axis=1)
    share = np.minimum(.8, .45 / np.maximum(clearance, .02))
    inner = poly + (centre - poly) * np.maximum(share, np.roll(share, 1))[:, None]
    ends = np.r_[0, np.cumsum([len(t) for t in samples])]
    outer, inset = [], []
    for i, t in enumerate(samples):
        j = (i + 1) % len(poly)
        if np.all(weight[ends[i]:ends[i + 1]] >= .99) and weight[ends[j]] >= .99:
            t = t[:1]
        outer.extend(poly[i] + t[:, None] * step[i])
        inset.extend(inner[i] + t[:, None] * (inner[j] - inner[i]))
    k = len(outer)
    i = np.arange(k)
    j = (i + 1) % k
    tri = np.concatenate((np.c_[i, j, j + k], np.c_[i, j + k, i + k], np.c_[i + k, j + k, np.full(k, 2 * k)]))
    return np.vstack((outer, inset, centre)), tri


def refine_frontage(P, T, UV, M, RI, material, mask, repeat):
    """Refine the fade only after draping, interpolating on the existing terrain triangles."""
    indexes = np.flatnonzero(M == material)
    xy = P[T[indexes], :2]
    side = np.roll(xy, -1, axis=1) - xy
    span = dnp.hypot(side[:, :, 0], side[:, :, 1]).max(axis=1)
    weights = roadmesh._frontage_weight(xy.reshape(-1, 2), mask).reshape(-1, 3)
    large = span > 1.6
    mids = xy[large] + .5 * side[large]
    on_edge = roadmesh._frontage_weight(mids.reshape(-1, 2), mask).reshape(-1, 3).min(axis=1) < .995
    large[large] = on_edge | (weights[large].min(axis=1) < .995)
    # Tiny triangles already follow the border. A broad flat polygon with
    # boundary-only vertices needs an inner row to keep its centre solid.
    thin = (span > .65) & (weights.max(axis=1) <= .02)
    candidates = indexes[large | thin]
    if not len(candidates):
        return P, T, UV, M, RI
    keep = np.ones(len(T), bool)
    xyz, tris, uvs = [P], [], [UV]
    n = len(P)
    fan = np.array([[0, 1, 2]])
    for j in candidates:
        pts = P[T[j]]
        edge = pts[1:] - pts[0]
        determinant = edge[0, 0] * edge[1, 1] - edge[0, 1] * edge[1, 0]
        if abs(determinant) < 1e-7:
            continue
        vertices, tri = frontage_mesh(pts[:, :2], fan, mask)
        if len(vertices) == 3:
            continue
        gradient = dnp.solve(edge[:, :2], edge[:, 2])
        xyz.append(np.c_[vertices, pts[0, 2] + dnp.matmul(vertices - pts[0, :2], gradient)])
        uvs.append(vertices / repeat)
        tris.append(tri + n)
        n += len(vertices)
        keep[j] = False
    if not tris:
        return P, T, UV, M, RI
    added = np.concatenate(tris)
    return (np.concatenate(xyz), np.concatenate((T[keep], added)), np.concatenate(uvs),
            np.r_[M[keep], np.full(len(added), material)], np.r_[RI[keep], np.full(len(added), -1)])


def seg_dist(p, a, b):
    """Distance from points p (N, 2) to segments a-b (M, 2): (N, M)."""
    ab = b - a
    L2 = np.maximum(np.sum(ab * ab, axis=1), 1e-12)
    ap = p[:, None, :] - a[None, :, :]
    t = np.clip(np.sum(ap * ab[None], axis=2) / L2[None], 0.0, 1.0)
    q = a[None] + t[..., None] * ab[None]
    return dnp.hypot(p[:, None, 0] - q[..., 0], p[:, None, 1] - q[..., 1])


def thin_xy(pts, tol, ztol=None):
    if len(pts) < 3:
        return pts
    keep = np.zeros(len(pts), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        a, b = pts[i, :2], pts[j, :2]
        ab = b - a
        L = math.hypot(ab[0], ab[1])
        seg = pts[i + 1:j, :2]
        if len(seg) == 0:
            continue
        if L < 1e-9:
            d = dnp.hypot(seg[:, 0] - a[0], seg[:, 1] - a[1])
        else:
            d = np.abs(ab[0] * (seg[:, 1] - a[1]) - ab[1] * (seg[:, 0] - a[0])) / L
        if ztol is not None and pts.shape[1] >= 3:
            t = (np.clip(((seg[:, 0] - a[0]) * ab[0] + (seg[:, 1] - a[1]) * ab[1]) / (L * L), 0.0, 1.0)
                 if L >= 1e-9 else np.zeros(len(seg)))
            dz = np.abs(pts[i + 1:j, 2] - (pts[i, 2] + t * (pts[j, 2] - pts[i, 2])))
            d = np.maximum(d, dz * (tol / ztol))
        k = int(np.argmax(d))
        if d[k] > tol:
            m = i + 1 + k
            keep[m] = True
            stack.append((i, m))
            stack.append((m, j))
    return pts[keep]


def thin(pts, tol):
    """Indices of the points (k, d) Douglas-Peucker keeps at tolerance tol (both ends always). Pure."""
    pts = np.asarray(pts, np.float64)
    k = len(pts)
    if k <= 2:
        return np.arange(k)
    keep = np.zeros(k, bool)
    keep[0] = keep[-1] = True
    stack = [(0, k - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        seg = pts[b] - pts[a]
        rel = pts[a + 1:b] - pts[a]
        L2 = float(dnp.matmul(seg, seg))
        if L2 > 0:
            t = np.clip(dnp.matmul(rel, seg) / L2, 0.0, 1.0)
            d = rel - t[:, None] * seg
        else:
            d = rel
        d2 = (d * d).sum(1)
        i = int(np.argmax(d2))
        if d2[i] > tol * tol:
            m = a + 1 + i
            keep[m] = True
            stack.append((a, m))
            stack.append((m, b))
    return np.nonzero(keep)[0]


class FrontageTest(unittest.TestCase):
    def test_the_same_refined_pavement(self):
        rng, grown = np.random.default_rng(4), 0
        for _ in range(40):
            val = np.kron(rng.uniform(0, 1.6, (8, 8)), np.ones((12, 12))).clip(0, 1).astype(np.float32)
            mask = np.array([-3.0, -3.0]), val
            n = 200
            P = np.c_[(rng.uniform(-2, 18, (n, 1, 2)) + rng.uniform(-3, 3, (n, 3, 2))).reshape(-1, 2),
                      rng.normal(40, 1, 3 * n)]
            T = np.arange(3 * n).reshape(-1, 3)
            P[T[3, 1]] = P[T[3, 0]]
            P[T[4, 2]] = 2 * P[T[4, 1]] - P[T[4, 0]]
            args = P, T, rng.uniform(0, 9, (3 * n, 2)), rng.integers(0, 2, n), np.arange(n), 1, mask, 3.7
            got = roadmesh._refine_frontage(*args)
            want = refine_frontage(*args)
            for a, b in zip(got, want):
                self.assertEqual((a.dtype, a.shape, a.tobytes()), (b.dtype, b.shape, b.tobytes()))
            grown += len(got[0]) - len(P)
        self.assertGreater(grown, 1000)


class ThinTest(unittest.TestCase):
    def test_the_same_points_stay(self):
        rng, dropped = np.random.default_rng(6), 0
        for n in range(4000):
            k, cols = int(rng.integers(2, 60)), int(rng.integers(2, 5))
            p = np.cumsum(rng.normal(0, rng.choice([.02, .3, 3.]), (k, cols)) + rng.normal(0, 1, cols), axis=0)
            if n % 5 == 0:
                p[-1] = p[0]
            if n % 7 == 0:
                p = np.round(p)
            tol, ztol = float(rng.choice([.02, .1, .5])), [None, .05, .3][n % 3]
            got = sidewalks.simplify(p, tol), roads.simplify(p, tol, ztol)
            want = thin(p, tol)
            np.testing.assert_array_equal(got[0], want)
            self.assertEqual(got[0].dtype, want.dtype)
            want = thin_xy(p, tol, ztol)
            self.assertEqual((got[1].shape, got[1].tobytes()), (want.shape, want.tobytes()))
            dropped += k - len(want)
        self.assertGreater(dropped, 1000)


class SegDistTest(unittest.TestCase):
    def test_lines_of_five_to_seven_columns(self):
        rng = np.random.default_rng(8)
        for k in range(400):
            pts = np.cumsum(rng.normal(0, 1.0, (30, 5 + k % 3)), axis=0)
            j = 20        # (a tolerance at a distance of the line itself: the last bit decides)
            t = float(np.dot(pts[j] - pts[0], pts[-1] - pts[0]) / np.dot(pts[-1] - pts[0], pts[-1] - pts[0]))
            tol = float(np.sqrt((((pts[j] - pts[0]) - np.clip(t, 0, 1) * (pts[-1] - pts[0])) ** 2).sum()))
            got = sidewalks.simplify(pts, tol)
            np.testing.assert_array_equal(got, thin(pts, tol))
        with self.assertRaises(ValueError):     # (np.sum adds 8 columns pairwise: refused, not thinned another way)
            sidewalks.simplify(np.zeros((5, 8)), .1)

    def test_the_same_distances(self):
        rng = np.random.default_rng(7)
        for _ in range(2000):
            cols = 2 + int(rng.integers(0, 2))
            p, a, b = (rng.normal(0, 40, (int(n), cols)) for n in (rng.integers(0, 6), *[rng.integers(0, 40)] * 2))
            if len(a) > 2:
                b[1] = a[1]
            got = roads._seg_dist(p, a, b)
            want = seg_dist(p, a, b)
            self.assertEqual((got.dtype, got.shape, got.tobytes()), (want.dtype, want.shape, want.tobytes()))


class AreaTest(unittest.TestCase):
    def test_the_same_area(self):
        rng = np.random.default_rng(3)
        for k in range(3000):
            p = rng.normal(0, 10.0 ** rng.integers(-3, 6), (int(rng.integers(1, 12 if k % 3 else 400)), 2 + k % 2))
            for q in (p, p[::-1], np.asfortranarray(p), p[::2], p.astype(np.float32)):
                self.assertEqual(np.float64(buildings._area2(q)).tobytes(), np.float64(area2(q)).tobytes())
        self.assertEqual(buildings._area2(np.array([[0, 0], [2, 0], [2, 2], [0, 2]])), 8.0)
        self.assertEqual(buildings._area2(np.empty((0, 2))), 0.0)


class OddInputTest(unittest.TestCase):
    def same(self, got, want):
        self.assertEqual((got.dtype, got.shape), (want.dtype, want.shape))
        np.testing.assert_array_equal(got, want)        # (a NaN equals a NaN)

    def test_nan_infinite_empty_and_zero_length(self):
        rng = np.random.default_rng(9)

        def spoil(x, v):
            x = x.copy()
            if x.size:
                x[tuple(int(rng.integers(0, n)) for n in x.shape)] = v
            return x
        with np.errstate(all="ignore"):
            for _ in range(300):
                n = int(rng.integers(0, 6))
                p, a, b = (rng.normal(0, 9, (k, 2)) for k in (int(rng.integers(0, 5)), n, n))
                self.same(roads._seg_dist(p, a[:0], b[:0]), seg_dist(p, a[:0], b[:0]))
                self.same(roads._seg_dist(p, a, a.copy()), seg_dist(p, a, a.copy()))
                line = np.cumsum(rng.normal(0, 1, (int(rng.integers(3, 14)), 3)), axis=0)
                lines = [np.ones_like(line), np.repeat(line, 2, axis=0)]
                for v in (np.nan, np.inf, -np.inf):
                    for q in ((spoil(p, v), a, b), (p, spoil(a, v), b), (p, a, spoil(b, v))):
                        self.same(roads._seg_dist(*q), seg_dist(*q))
                    lines.append(spoil(line, v))
                for pts in lines:
                    self.same(sidewalks.simplify(pts, .2), thin(pts, .2))
                    for ztol in (None, .1):
                        self.same(roads.simplify(pts, .2, ztol), thin_xy(pts, .2, ztol))


if __name__ == "__main__":
    unittest.main()
