"""junctions.apply_cuts / ramp_ranges against a test-local copy of the per-cut loops they replaced (PR #1635, before
22be07b72): the results must be bit for bit the loops' (array bytes equal, -0.0 and all), on fixed-seed random cases
(empty cuts, one cut, adjacent cuts, endpoint cuts, -0.0 samples; no NaN)."""
import hashlib
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import dnp  # noqa: E402
import junctions  # noqa: E402

_left = junctions._left




def old_apply_cuts(line, cuts, near=40.0):
    """A sidewalk centreline (k, 3) with the parts before its junction cuts removed: points within
    `near` m of a node X along branch u with (p - X) . u < t go, and the line is closed at exactly t
    (a cross-section square to the road). Returns the remaining pieces [(pts, (start_cut, end_cut))]
    (whether each end is a junction cut). Pure."""
    pts = np.asarray(line, np.float64)
    if not cuts or len(pts) < 2:
        return [(pts, (False, False))]
    # densify to 0.5 m so a cut lands within the resolution, then exact ends
    seg = dnp.hypot(*np.diff(pts[:, :2], axis=0).T)
    s = np.concatenate(([0.0], np.cumsum(seg)))
    if s[-1] <= 0:
        return []
    t = np.linspace(0.0, s[-1], max(2, int(s[-1] / 0.5) + 1))
    d = np.stack([dnp.interp(t, s, pts[:, c]) for c in range(pts.shape[1])], axis=1)
    keep = np.ones(len(d), bool)
    alongs = []
    for X, u, tc in cuts:
        rel = d[:, :2] - X
        along = dnp.matmul(rel, u)
        lateral = np.abs(dnp.matmul(rel, _left(u)))
        inside = (along < tc) & (along > -1.0) & (lateral < near)
        keep &= ~inside
        alongs.append((along - tc, inside))

    def exact(k_out, k_in):
        """The point between a removed sample and a kept one where its cut's cross-section lies."""
        for f, inside in alongs:
            if inside[k_out] and not inside[k_in] and f[k_in] != f[k_out]:
                # (between the two samples: where the line leaves the cut by its side or behind the node rather than
                # across t, both f are of one sign, and the line ran on 3 km past its tile, 2026-10-28)
                w = min(1.0, max(0.0, f[k_in] / (f[k_in] - f[k_out])))
                return d[k_in] + w * (d[k_out] - d[k_in])
        return d[k_in]
    out, start = [], None
    for k in range(len(d) + 1):
        if k < len(d) and keep[k]:
            if start is None:
                start = k
        elif start is not None:
            run = d[start:k].copy()
            cut0 = start > 0
            cut1 = k < len(d)
            if cut0:
                run[0] = exact(start - 1, start)
            if cut1:
                run[-1] = exact(k, k - 1)
            if len(run) >= 2:
                out.append((run, (cut0, cut1)))
            start = None
    return out


def old_ramp_ranges(run, ramps):
    """Arc-length ranges [(s0, s1)] along a sidewalk run (k, >=2) of its curb ramps. Pure."""
    if not ramps:
        return []
    seg = dnp.hypot(*np.diff(run[:, :2], axis=0).T)
    s = np.concatenate(([0.0], np.cumsum(seg)))
    out = []
    for X, u, t0, t1 in ramps:
        along = dnp.matmul(run[:, :2] - X, u)
        lateral = np.abs(dnp.matmul(run[:, :2] - X, _left(u)))
        m = (lateral < 40.0)
        if not m.any():
            continue
        a = dnp.interp(t0, along[m], s[m]) if np.all(np.diff(along[m]) > 0) else None
        b = dnp.interp(t1, along[m], s[m]) if np.all(np.diff(along[m]) > 0) else None
        if a is None and np.all(np.diff(along[m]) < 0):
            a = dnp.interp(t0, along[m][::-1], s[m][::-1])
            b = dnp.interp(t1, along[m][::-1], s[m][::-1])
        if a is None or b is None:
            continue
        lo, hi = min(a, b), max(a, b)
        if hi > 0 and lo < s[-1] and hi - lo > 0.5:
            out.append((max(lo, 0.0), min(hi, s[-1])))
    return out


def _bits(pieces):
    return [(np.ascontiguousarray(p).view(np.uint64).tobytes(), p.shape, tuple(f)) for p, f in pieces]


def _rand_line(rng, neg_zero):
    n = int(rng.integers(2, 12))
    step = rng.choice([1.0, 3.0, 10.0, 25.0])
    x = np.cumsum(rng.uniform(0.2, 1.0, n) * step) - rng.uniform(0, 60)
    y = rng.uniform(-6, 6, n) * rng.choice([0.0, 1.0, 5.0])
    if rng.random() < 0.3:
        x, y = y * 0 + 1.0 * np.round(rng.uniform(-3, 3)), x      # a vertical line (leaves a cut sideways)
    if rng.random() < 0.3:
        x = x[::-1]
    line = np.c_[x, y, rng.uniform(-2, 2, n)]
    if neg_zero:
        line[rng.random(line.shape) < 0.4] = -0.0
        line[0, 0] = -0.0
        line[-1, 1] = -0.0
    return line


def _rand_cuts(rng, line, how):
    if how == 0:
        return []
    m = 1 if how == 1 else int(rng.integers(2, 9))
    cuts = []
    for i in range(m):
        if how == 3 and cuts:                                  # adjacent: the same node, a step further along
            X, u, tc = cuts[-1]
            cuts.append((X.copy(), u.copy(), float(tc) + 0.5))
            continue
        if how == 4:                                           # at the line's own ends
            X = np.array(line[0 if i % 2 == 0 else -1, :2], np.float64)
        else:
            X = line[int(rng.integers(len(line))), :2] + rng.uniform(-8, 8, 2)
        a = rng.choice([0.0, 0.0, 1.0, 0.5, rng.uniform(0, 6.283)])
        u = np.array([np.cos(a), np.sin(a)])
        cuts.append((X, u, float(rng.choice([0.0, 2.0, 5.0, rng.uniform(-1, 12)]))))
    return cuts


def _cases(seed, count):
    rng = np.random.default_rng(seed)
    for i in range(count):
        line = _rand_line(rng, neg_zero=bool(i % 2))
        yield line, _rand_cuts(rng, line, i % 5)


def _digest(fn_pairs):
    h = hashlib.sha256()
    for pieces in fn_pairs:
        for b, shape, f in _bits(pieces):
            h.update(b), h.update(repr((shape, f)).encode())
    return h.hexdigest()


class ApplyCutsBitsTest(unittest.TestCase):
    def test_random_cases_bit_identical(self):
        used = 0
        for seed in (1, 2, 3):
            for line, cuts in _cases(seed, 700):
                a, b = old_apply_cuts(line, cuts), junctions.apply_cuts(line, cuts)
                self.assertEqual(_bits(a), _bits(b))
                used += len(a)
        self.assertGreater(used, 500)

    def test_hash_seed_independent_digest(self):
        # (printed so two runs under different PYTHONHASHSEEDs can be compared)
        new = _digest(junctions.apply_cuts(l, c) for l, c in _cases(7, 300))
        old = _digest(old_apply_cuts(l, c) for l, c in _cases(7, 300))
        self.assertEqual(new, old)
        print("apply_cuts digest", new)

    def test_sideways_exit_keeps_negative_zero(self):
        # a line running square to the cut's branch leaves it by its side: along does not change across the boundary,
        # so no cut gives an exact point and the end is the kept sample itself (the loop's fallback). The kept sample
        # is a knot of the line whose x is -0.0: the end must stay -0.0 (the PR's w = 0 blend made it +0.0)
        line = np.c_[np.full(4, -0.0), [-100.0, -40.0, 40.0, 100.0], np.zeros(4)]
        cuts = [(np.array([0.0, 0.0]), np.array([1.0, 0.0]), 5.0)]
        got = junctions.apply_cuts(line, cuts)
        self.assertEqual(len(got), 2)
        self.assertEqual(_bits(old_apply_cuts(line, cuts)), _bits(got))
        self.assertTrue(np.signbit(got[0][0][-1, 0]) and np.signbit(got[1][0][0, 0]))

    def test_selected_cut_weight_minus_zero_codex(self):
        # Codex r1 P1: the selected cut's weight is -0.0; the loop's min(1.0, max(0.0, w)) makes it +0.0
        line = np.c_[[-1.0, -0.5, -0.0, 0.5, 1.0], np.full(5, -1.0), [0.0, 0.0, -0.0, 0.0, 0.0]]
        cuts = [(np.array([0.0, 0.0]), np.array([1.0, 0.0]), 0.0)]
        self.assertEqual(_bits(old_apply_cuts(line, cuts)), _bits(junctions.apply_cuts(line, cuts)))

    def test_clamp_edge_weights_fuzz(self):
        # knots on the 0.5 m grid (the densified samples are the knots), cut positions at / next to knots, signed
        # zeros in x, y and z, reversed lines, rotated and flipped branches: weights of -0.0, 0.0, 1.0, just outside
        # [0, 1] and -tiny
        rng = np.random.default_rng(99)
        tiny = [0.0, -0.0, 1e-300, -1e-300, 1e-16, -1e-16]
        n = 0
        for i in range(4000):
            k = int(rng.integers(3, 9))
            x = -2.0 + 0.5 * np.arange(k)
            if i % 3 == 0:
                x = x[::-1].copy()
            zero = rng.random(k) < 0.4
            x = np.where(zero & (np.abs(x) == 0.0), -0.0, x)
            y = np.where(rng.random(k) < 0.5, -0.0, rng.choice([0.0, -1.0, 2.0], k))
            z = np.where(rng.random(k) < 0.5, -0.0, 0.0)
            line = np.c_[x, y, z]
            cuts = []
            for _ in range(int(rng.integers(1, 4))):
                u = np.array(rng.choice([[1.0, 0.0], [-1.0, 0.0], [0.0, 1.0], [-0.0, 1.0], [0.6, 0.8]]))
                X = np.array([rng.choice([0.0, -0.0, 0.5, -0.5, 1.0]) + rng.choice(tiny), rng.choice([0.0, -0.0, 1.0])])
                tc = float(rng.choice([0.0, -0.0, 0.5, 1.0, -0.5, 1.0 + 1e-15, 0.5 - 1e-15, 1e-300, -1e-300]))
                cuts.append((X, u, tc))
            a, b = old_apply_cuts(line, cuts), junctions.apply_cuts(line, cuts)
            self.assertEqual(_bits(a), _bits(b))
            n += len(a)
        self.assertGreater(n, 1000)


class RampRangesBitsTest(unittest.TestCase):
    def test_random_cases_bit_identical(self):
        rng = np.random.default_rng(11)
        n = 0
        for i in range(1500):
            k = int(rng.integers(2, 30))
            x = np.cumsum(rng.uniform(0.3, 6.0, k))
            if i % 4 == 0:
                x = x[::-1]
            run = np.c_[x, rng.uniform(-3, 3, k) * (i % 3 > 0), np.zeros(k)]
            if i % 2:
                run[rng.random(run.shape) < 0.3] = -0.0
            r = int(rng.integers(0, 6)) if i % 7 else 0
            ramps = []
            for _ in range(r):
                X = run[int(rng.integers(k)), :2] + rng.uniform(-5, 5, 2)
                a = rng.choice([0.0, 1.0, rng.uniform(0, 6.283)])
                u = np.array([np.cos(a), np.sin(a)])
                t0 = float(rng.uniform(-5, 10))
                ramps.append((X, u, t0, t0 + float(rng.choice([0.2, 1.0, 4.0, 8.0]))))
            a, b = old_ramp_ranges(run, ramps), junctions.ramp_ranges(run, ramps)
            self.assertEqual(len(a), len(b))
            for p, q in zip(a, b):
                self.assertEqual(np.float64(p[0]).tobytes(), np.float64(q[0]).tobytes())
                self.assertEqual(np.float64(p[1]).tobytes(), np.float64(q[1]).tobytes())
            n += len(a)
        self.assertGreater(n, 200)


if __name__ == "__main__":
    unittest.main()
