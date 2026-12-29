"""shells.close: every written mesh a closed solid (the user, 2026-11-07)."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import shells  # noqa: E402
import dnp  # noqa: E402


# --- reference: loops/open_loops before PR #1693 (per-edge Python loop, every vertex welded), kept verbatim to
# check the vectorised version gives the same loops in the same order
def _old_weld(P):
    q = np.round(np.asarray(P, np.float64) / shells.WELD_M).astype(np.int64)
    _, first, inv = np.unique(q, axis=0, return_index=True, return_inverse=True)
    return first, inv.ravel()


def _old_loops(P, T):
    T = np.asarray(T, np.int64).reshape(-1, 3)
    if not len(T):
        return []
    first, inv = _old_weld(P)
    Tw = inv[T]
    ok = (Tw[:, 0] != Tw[:, 1]) & (Tw[:, 1] != Tw[:, 2]) & (Tw[:, 0] != Tw[:, 2])
    T, Tw = T[ok], Tw[ok]
    H = np.concatenate([Tw[:, [0, 1]], Tw[:, [1, 2]], Tw[:, [2, 0]]])
    Ho = np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    key = np.sort(H, 1)
    sgn = np.where(H[:, 0] < H[:, 1], 1, -1)
    _, inv_e = np.unique(key, axis=0, return_inverse=True)
    inv_e = inv_e.ravel()
    sur = np.bincount(inv_e, weights=sgn).astype(np.int64)
    s_e = sur[inv_e]
    pick = np.zeros(len(H), bool)
    order = np.argsort(inv_e, kind="stable")
    seen = {}
    for h in order.tolist():
        e = int(inv_e[h])
        if s_e[h] != 0 and np.sign(s_e[h]) == sgn[h] and seen.get(e, 0) < abs(int(s_e[h])):
            pick[h] = True
            seen[e] = seen.get(e, 0) + 1
    H, Ho = H[pick], Ho[pick]
    nxt = {}
    for (a, c), (oa, _oc) in zip(H.tolist(), Ho.tolist()):
        nxt.setdefault(a, []).append((c, oa))
    out = []
    while nxt:
        start = next(iter(nxt))
        loop, v = [], start
        while v in nxt:
            c, oa = nxt[v].pop()
            if not nxt[v]:
                del nxt[v]
            loop.append(oa)
            v = c
            if v == start:
                break
        if len(loop) >= 3:
            out.append(loop)
    return out


def _old_open_loops(P, T):
    P = np.asarray(P, np.float64).reshape(-1, 3)
    ls = _old_loops(P, T)
    if not ls:
        return []
    _first, inv = _old_weld(P)
    Tw = inv[np.asarray(T, np.int64).reshape(-1, 3)]
    key = np.sort(np.concatenate([Tw[:, [0, 1]], Tw[:, [1, 2]], Tw[:, [2, 0]]]), 1)
    u, cnt = np.unique(key, axis=0, return_counts=True)
    single = {tuple(x) for x in u[cnt == 1].tolist()}

    def has_single(loop):
        w = inv[np.asarray(loop)]
        return any((min(a, b), max(a, b)) in single for a, b in zip(w.tolist(), np.roll(w, -1).tolist()))
    ls = [l for l in ls if has_single(l)]
    if not ls:
        return []
    parent = list(range(len(ls)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    owner = {}
    for i, loop in enumerate(ls):
        for v in inv[np.asarray(loop)].tolist():
            j = owner.setdefault(v, i)
            if j != i:
                parent[root(i)] = root(j)
    area, per, own = {}, {}, []
    for i, loop in enumerate(ls):
        Q = P[loop]
        own.append(dnp.norm(np.cross(Q, np.roll(Q, -1, 0)).sum(0)) * 0.5 >= shells.SLIT_M2)
        area[root(i)] = area.get(root(i), 0.0) + np.cross(Q, np.roll(Q, -1, 0)).sum(0) * 0.5
        per[root(i)] = per.get(root(i), 0.0) + float(dnp.norm(np.roll(Q, -1, 0) - Q, axis=1).sum())
    return [loop for i, loop in enumerate(ls)
            if own[i] and dnp.norm(area[root(i)]) >= max(shells.SLIT_M2, shells.SLIT_W_M * 0.5 * per[root(i)])]


def _mesh_corpus(cases=300, seed=1693):
    """Fixed-seed grid meshes with holes, flipped faces, vertex copies within the weld distance, unused vertices,
    repeated faces (edges shared by three or more faces), degenerate and random faces, shuffled face order."""
    rng = np.random.default_rng(seed)
    for _ in range(cases):
        nx, ny = (int(v) for v in rng.integers(1, 7, size=2))
        xs, ys = np.meshgrid(np.arange(nx + 1.), np.arange(ny + 1.), indexing="ij")
        z = rng.integers(-300, 300, xs.size) * shells.WELD_M          # (whole weld cells: copies weld exactly)
        P = np.column_stack([xs.ravel(), ys.ravel(), z]) + float(rng.integers(-3, 4)) * 1000.
        idx = np.arange(len(P)).reshape(nx + 1, ny + 1)
        T = []
        for i in range(nx):
            for j in range(ny):
                a, b, c, d = idx[i, j], idx[i + 1, j], idx[i + 1, j + 1], idx[i, j + 1]
                T += [(a, b, c), (a, c, d)]
        T = np.array(T, np.int64)
        keep = rng.random(len(T)) >= rng.uniform(0., .45)
        keep[rng.integers(len(T))] = True
        T = T[keep]
        flip = rng.random(len(T)) < .1
        T[flip] = T[flip][:, ::-1]
        n0 = len(P)
        src = rng.integers(0, n0, int(rng.integers(0, n0 // 2 + 1)))
        P = np.concatenate([P, P[src] + rng.uniform(-.0004, .0004, (len(src), 3))])
        for c, s in enumerate(src.tolist(), n0):
            m = (T == s) & (rng.random(T.shape) < .5)
            T[m] = c
        P = np.concatenate([P, rng.uniform(-5., 5., (int(rng.integers(0, 4)), 3))])
        extra = [T[rng.integers(0, len(T), int(rng.integers(0, 3)))],
                 rng.integers(0, len(P), (int(rng.integers(0, 3)), 3))]
        T = np.concatenate([T, *extra])
        T = T[rng.permutation(len(T))]
        yield P, T


def shells_kernel():
    import fast
    return fast._ef


def box_without(skip):
    """A unit box's 8 corners and its faces but those in skip (outward facing)."""
    P = np.array([[x, y, z] for z in (0, 1) for y in (0, 1) for x in (0, 1)], float)
    faces = {"bottom": [[0, 2, 3], [0, 3, 1]], "top": [[4, 5, 7], [4, 7, 6]], "s": [[0, 1, 5], [0, 5, 4]],
             "n": [[2, 6, 7], [2, 7, 3]], "w": [[0, 4, 6], [0, 6, 2]], "e": [[1, 3, 7], [1, 7, 5]]}
    return P, np.array([t for k, v in faces.items() if k not in skip for t in v])


def outward_volume(P, T):
    a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)


class Close(unittest.TestCase):
    def test_closed_box_unchanged(self):
        P, T = box_without(())
        self.assertEqual(shells.loops(P, T), [])
        P2, T2, _, _ = shells.close(P, T)
        self.assertEqual(len(T2), len(T))

    def test_welded_shared_edge_keeps_first_surplus_occurrences(self):
        # Three triangles use the same edge forwards after welding, one uses it backwards.
        P = np.array([(0., 0., 0.), (1., 0., 0.), (.1, 1., 0.), (.4, 1., 0.), (.7, 1., 0.),
                      (.0001, 0., 0.), (1.0001, 0., 0.), (.3, -1., 0.), (-.0001, 0., 0.), (.9999, 0., 0.)])
        T = np.array([(0, 1, 2), (5, 6, 3), (8, 9, 4), (1, 0, 7)])
        expected = [[0, 7, 9, 4], [5, 6, 3], [0, 1, 2]]
        self.assertEqual(shells.loops(P, T), expected)
        self.assertEqual(shells.open_loops(P, T), expected)

    def test_loops_equal_the_old_implementation(self):
        # PR #1693 vectorised loops/open_loops: bit-for-bit the same loops, vertex order and loop order as before
        found = 0
        for case, (P, T) in enumerate(_mesh_corpus()):
            with self.subTest(case=case):
                new = shells.loops(P, T)
                self.assertEqual(new, _old_loops(P, T))
                self.assertEqual(shells.open_loops(P, T), _old_open_loops(P, T))
                found += bool(new)
        self.assertGreater(found, 100, "the corpus has open meshes")

    def test_open_bottom_gets_a_sunk_bottom(self):
        P, T = box_without(("bottom",))
        P2, T2, _, (uv,) = shells.close(P, T, per_vertex=(np.zeros((len(P), 2)),))
        self.assertEqual(shells.open_loops(P2, T2), [])
        self.assertAlmostEqual(P2[:, 2].min(), -shells.SINK_M)
        self.assertGreater(outward_volume(P2, T2), 1.0)      # outward facing, the sunk 0.1 m added
        self.assertEqual(len(uv), len(P2))

    def test_open_end_capped_in_its_plane(self):
        P, T = box_without(("e",))
        P2, T2, _, _ = shells.close(P, T)
        self.assertEqual(shells.open_loops(P2, T2), [])
        self.assertAlmostEqual(outward_volume(P2, T2), 1.0)

    def test_ribbon_becomes_a_slab(self):
        x = np.linspace(0, 20, 11)
        P = np.r_[np.c_[x, np.zeros(11), 0.02 * x], np.c_[x, np.full(11, 4.0), 0.02 * x]]
        T = np.array([t for i in range(10) for t in ([i, i + 11, i + 12], [i, i + 12, i + 1])])
        TM = np.zeros(len(T), int)
        P2, T2, TM2, _ = shells.close(P, T, TM)
        self.assertEqual(shells.open_loops(P2, T2), [])
        self.assertEqual(len(TM2), len(T2))
        self.assertGreater(outward_volume(P2, T2), 0)

    def test_long_ribbon_bottom_is_coarse(self):
        x = np.linspace(0, 100, 51)
        P = np.r_[np.c_[x, np.zeros(51), np.zeros(51)], np.c_[x, np.full(51, 4.0), np.zeros(51)]]
        T = np.array([t for i in range(50) for t in ([i, i + 51, i + 52], [i, i + 52, i + 1])])
        P2, T2, _, _ = shells.close(P, T)
        self.assertEqual(shells.open_loops(P2, T2), [])
        self.assertLess(len(T2) - len(T), 110)      # a skirt per edge (104) and a bottom of a few triangles

    @unittest.skipUnless(hasattr(shells_kernel(), "ShellSurface"), "a kernel from before the pieces' own bottoms")
    def test_a_bottom_never_comes_up_through_a_sag(self):
        # a sidewalk down a curved ramp to an underpass and up again (GitHub #1708)
        P, T, a, z = self.ramp()
        P2, T2, _, (uv,) = shells.close(P, T, per_vertex=(np.zeros((len(P), 2)),))
        self.assertEqual(shells.open_loops(P2, T2), [])
        self.assertEqual(len(uv), len(P2))
        self.assertGreater(outward_volume(P2, T2), 0)
        n = np.cross(P2[T2[:, 1]] - P2[T2[:, 0]], P2[T2[:, 2]] - P2[T2[:, 0]])
        down = P2[T2[n[:, 2] < -1e-6]]
        w = np.array([[i, j, 10 - i - j] for i in range(11) for j in range(11 - i)]) / 10.0
        q = np.einsum("wk,tkd->twd", w, down).reshape(-1, 3)
        ground = np.interp(np.arctan2(q[:, 1], q[:, 0]), a, z)
        self.assertLess(float((q[:, 2] - ground).max()), 0.0, "the bottom stays under the sidewalk")

    @unittest.skipUnless(hasattr(shells_kernel(), "ShellSurface"), "a kernel from before the pieces' own bottoms")
    def test_two_outlines_of_one_piece_make_one_bottom(self):
        P, T, _a, _z = self.ramp()
        n = len(P)
        turn = np.array([[-1.0, 0, 0], [0, -1.0, 0], [0, 0, 1.0]])      # the same ramp, its first corner on this one's
        P = np.r_[P, (P - P[0]) @ turn + P[0]]
        T = np.r_[T, T + n]
        P2, T2, _, _ = shells.close(P, T)
        self.assertEqual(shells.open_loops(P2, T2), [])
        down = np.cross(P2[T2[:, 1]] - P2[T2[:, 0]], P2[T2[:, 2]] - P2[T2[:, 0]])[:, 2] < -1e-6
        self.assertEqual(int(down.sum()), len(T), "each face lowered once")

    @staticmethod
    def ramp():
        a = np.linspace(0, 1.2, 61)
        z = 180.0 - 4.0 * np.sin(np.linspace(0, np.pi, 61))
        ring = lambda r: np.c_[r * np.cos(a), r * np.sin(a), z]
        P = np.r_[ring(102.0), ring(100.0)]
        T = np.array([t for i in range(60) for t in ([i, i + 1, i + 62], [i, i + 62, i + 61])])
        return P, T, a, z

    def test_overlay_left_single_faced(self):
        P, T = box_without(())
        Pm = np.array([[0.2, 0.2, 1.01], [0.8, 0.2, 1.01], [0.8, 0.8, 1.01]])     # a marking on the top
        P2 = np.r_[P, Pm]
        T2 = np.r_[T, [[8, 9, 10]]]
        mask = np.r_[np.zeros(len(T), bool), True]
        P3, T3, _, _ = shells.close(P2, T2, open_tris=mask)
        self.assertEqual(len(T3), len(T2))

    def test_tunnel_mouths_left_open(self):
        P, T = box_without(("e", "w"))
        P2, T2, _, _ = shells.close(P, T, mouths=False)
        self.assertEqual(len(shells.open_loops(P2, T2)), 2)


if __name__ == "__main__":
    unittest.main()
