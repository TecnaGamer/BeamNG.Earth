"""Each path's height as a cubic B-spline in its arc length: a chain of cubic Bezier segments, C2 inside the path (invariant
12: the solve acts on a road's height as Bezier curves, its control points the parameters).

    Curve(knots)                          the breakpoints (0 to the path's length); a clamped cubic: n + 3 control heights
    knots_of(network, sm, p, ground_t)    path p's breakpoints
    basis(curve, s, d=0)                  rows of the value (d = 0), the grade (1) and the z'' (2) at stations s, on the control heights
    fit(curve, s, t)                      the control heights whose curve is nearest the heights t at stations s
    grade_rows(curve)                     the grade's control coefficients: the grade lies between the least and greatest of them

Height, grade and z'' at any station are linear in the control heights, on at most 4 of them. The grade is a quadratic
spline whose control coefficients are the differences of the heights', so a limit on every coefficient is a limit along the
whole curve with no dense samples; z'' is piecewise linear between the breakpoints, so a limit at every breakpoint is one
along the whole curve. Pure: nothing solves on it and nothing in the build reads it."""
from dataclasses import dataclass
from functools import cached_property

import numpy as np
from scipy import sparse
from scipy.interpolate import BSpline
from scipy.sparse.linalg import splu

REFINE_STEPS = 2        # fit: corrections of the solve from the residual of its system
SMOOTH_MIN = 1e-12      # fit: the least weight of the straightness term (squared m^-1 of height): it holds every control, and moves
                        # one a station holds by under a micrometre; a station that holds one by a sliver of its support is not chased
                        # (the unregularised fit puts such a control millions of metres off) and a lone station is a level road
KNOT_M = 100.0          # m: no breakpoints further apart than this
MIN_KNOT_M = 8.0        # m: nor nearer (two events nearer are one place)
FIT_TOL_M = 0.02        # m: a road on the ground is fitted to its ground within this where its breakpoints can be refined (the drivability
                        # measure's tolerance on a step, tests/drivability.METRICS: a smooth road bends a few mm per metre)
DEGREE = 3


@dataclass
class Curve:
    """knots (n + 1,) ascending from 0 to the path's length, the breakpoints of its n segments; n_control = n + 3 (a path of
    no length has one: its height)."""
    knots: np.ndarray

    def __post_init__(self):
        self.knots = np.asarray(self.knots, np.float64)
        if len(self.knots) < 2 or self.knots[0] != 0.0 or np.any(np.diff(self.knots) < 0):
            raise ValueError("a curve's knots ascend from 0: %s" % self.knots)
        if self.knots[-1] > 0 and np.any(np.diff(self.knots) <= 0):
            raise ValueError("a curve's knots are distinct: %s" % self.knots)

    @property
    def length(self):
        return float(self.knots[-1])

    @property
    def n(self):
        """Segments."""
        return len(self.knots) - 1

    @property
    def n_control(self):
        return 1 if self.length <= 0 else self.n + 3

    @cached_property
    def full(self):
        """The clamped knot vector: each end four times (read-only: it is made once per curve)."""
        u = np.r_[[self.knots[0]] * DEGREE, self.knots, [self.knots[-1]] * DEGREE]
        u.flags.writeable = False
        return u


def _design(x, t, k):
    """csr (len(x), len(t) - k - 1): the degree k B-splines of knot vector t at x (inside its base interval)."""
    return sparse.csr_matrix(BSpline.design_matrix(np.asarray(x, np.float64), t, k, extrapolate=False))


def grade_rows(curve):
    """(D, denominators): D csr (n + 2, n + 3), the control coefficients of the grade (the cubic's derivative, a quadratic
    spline on the knots u[1:-1] of the full knot vector u): d_k = 3 (c_{k+1} - c_k) / (u_{k+4} - u_{k+1}), linear in the
    control heights c; denominators (n + 2,) the u_{k+4} - u_{k+1}. The grade lies between the least and the greatest d_k of
    the span it is in, everywhere. A path of no length has none. Made once per curve: do not change what it returns."""
    got = curve.__dict__.get("_grade_rows")
    if got is None:
        got = curve.__dict__["_grade_rows"] = _grade_rows(curve)
    return got


def _grade_rows(curve):
    if curve.length <= 0:
        return sparse.csr_matrix((0, 1)), np.zeros(0)
    u = curve.full
    nc = curve.n_control
    den = u[4:nc + 3] - u[1:nc]                                  # (u_{k+4} - u_{k+1}), k = 0 .. n + 1
    k = np.arange(nc - 1)
    rows = np.r_[k, k]
    cols = np.r_[k, k + 1]
    vals = np.r_[-3.0 / den, 3.0 / den]
    return sparse.csr_matrix((vals, (rows, cols)), shape=(nc - 1, nc)), den


def _curvature_rows(curve):
    """csr (n + 1, n + 2): the control coefficients of z'' (the quadratic's derivative, on the knots u[2:-2]) from the
    grade's: e_k = 2 (d_{k+1} - d_k) / (u_{k+4} - u_{k+2})."""
    u = curve.full
    m = curve.n_control - 1                                       # (the grade's coefficients)
    den = u[4:m + 3] - u[2:m + 1]
    k = np.arange(m - 1)
    return sparse.csr_matrix((np.r_[-2.0 / den, 2.0 / den], (np.r_[k, k], np.r_[k, k + 1])), shape=(m - 1, m))


def basis(curve, s, d=0):
    """csr (len(s), n_control): row r is the value (d = 0), the grade (d = 1) or the second derivative (d = 2) of the
    curve at station s[r] as a linear form of the control heights: on at most 4 of them. The stations are clipped to the
    curve."""
    s = np.clip(np.atleast_1d(np.asarray(s, np.float64)), 0.0, curve.length)
    if curve.length <= 0:
        return sparse.csr_matrix(np.ones((len(s), 1)) if d == 0 else np.zeros((len(s), 1)))
    u = curve.full
    if d == 0:
        return exact(_design(s, u, 3))
    D, _den = grade_rows(curve)
    if d == 1:
        return exact(_design(s, u[1:-1], 2) @ D)
    if d == 2:
        second = curve.__dict__.get("_second_rows")                  # (the control coefficients of z'': once per curve)
        if second is None:
            second = curve.__dict__["_second_rows"] = _curvature_rows(curve) @ D
        return exact(_design(s, u[2:-2], 1) @ second)
    raise ValueError("d is 0, 1 or 2: %r" % (d,))


EXACT_REL = 1.0e-12         # of a row's largest entry: smaller ones are round-off of an exact 0


def exact(M):
    """csr M without its round-off: the entries under EXACT_REL of their row's largest (a B-spline is 0 outside its
    support; at a knot the design matrix gives those zeros as 1e-47 .. 1e-39, and a product of rows as their
    cancellations; the linear program reads them as coefficients, #709)."""
    M = sparse.csr_matrix(M)
    if not M.nnz:
        return M
    big = np.maximum.reduceat(np.abs(M.data), M.indptr[:-1][np.diff(M.indptr) > 0])
    top = np.zeros(M.shape[0])
    top[np.diff(M.indptr) > 0] = big
    keep = np.abs(M.data) >= EXACT_REL * np.repeat(top, np.diff(M.indptr))
    M.data = np.where(keep, M.data, 0.0)
    M.eliminate_zeros()
    return M


def _merge(ev, length):
    """The breakpoints of the sorted events ev (in 0..length) with the path's two ends: those nearer than MIN_KNOT_M are
    one: an end absorbs what is near it, two events that near are their mean."""
    pts = [float(x) for x in np.unique(np.r_[0.0, np.clip(ev, 0.0, length), length])]
    while True:                         # (the nearest two first: an end absorbs the other, two events become their mean)
        gaps = np.diff(pts)
        k = int(np.argmin(gaps)) if len(gaps) else 0
        if not len(gaps) or gaps[k] >= MIN_KNOT_M:
            return np.asarray(pts)
        if k == 0:
            del pts[1]
        elif k == len(pts) - 2:
            del pts[-2]
        else:
            pts[k:k + 2] = [(pts[k] + pts[k + 1]) / 2.0]


def _cubics(u, s, i):
    """(m, 4): the four cubic B-splines of the knot vector u not 0 at the stations s, which are in the knot span i (de Boor's
    recursion): the first is control i - 3's."""
    vals = np.zeros((len(s), 4))
    vals[:, 0] = 1.0
    left, right = np.zeros((4, len(s))), np.zeros((4, len(s)))
    for j in range(1, 4):
        left[j], right[j] = s - u[i + 1 - j], u[i + j] - s
        saved = 0.0
        for r in range(j):
            tmp = vals[:, r] / (right[r + 1] + left[j - r])
            vals[:, r] = saved + right[r + 1] * tmp
            saved = left[j - r] * tmp
        vals[:, j] = saved
    return vals


def _times(start, vals, c):
    """The rows' product with the control heights c."""
    return (vals * c[start[:, None] + np.arange(4)]).sum(axis=1)


def _fit_many(knots, s, t, smooth):
    """([control heights], [the curves' heights at their stations]) of the paths with breakpoints knots[p] (each 0 to its
    length, which is more than 0) fitted to the heights t[p] at the stations s[p] (see fit), all in one sparse system: the
    paths' systems are blocks of one matrix, so the setup and the solve are paid once however many paths."""
    P = len(knots)
    nseg = np.array([len(k) - 1 for k in knots])
    nc = nseg + DEGREE
    length = np.array([k[-1] for k in knots])
    place = np.r_[0.0, np.cumsum(length + 1.0)[:-1]]            # (the paths' knot vectors one after the other along a line)
    ubase = np.r_[0, np.cumsum(nseg + 2 * DEGREE + 1)[:-1]]
    cbase = np.r_[0, np.cumsum(nc)[:-1]]
    u = np.concatenate([np.r_[[k[0]] * DEGREE, k, [k[-1]] * DEGREE] for k in knots])
    cnt = np.array([len(x) for x in s])
    pid = np.repeat(np.arange(P), cnt)
    ss = np.clip(np.concatenate(s) if len(pid) else np.zeros(0), 0.0, length[pid])
    i = np.clip(np.searchsorted(u + np.repeat(place, nseg + 2 * DEGREE + 1), ss + place[pid], side="right") - 1,
                ubase[pid] + DEGREE, ubase[pid] + nseg[pid] + DEGREE - 1)
    vals = _cubics(u, ss, i)
    start = i - ubase[pid] - DEGREE + cbase[pid]
    y = np.concatenate(t) if len(pid) else np.zeros(0)
    n = int(nc.sum())
    m = len(pid)
    # (the least squares of A c = y, A the stations' rows over the straightness rows, as the saddle-point system
    # [I A; A' 0] (r, c) = (y, 0): the normal equations would square A's condition, which the stations that hold a control by
    # a sliver of its support make 1e8; corrected from the residual of the system itself)
    w, e = np.sqrt(max(float(smooth), SMOOTH_MIN)), np.sqrt(SMOOTH_MIN)
    k2 = np.concatenate([np.arange(c0, c0 + q - 2) for c0, q in zip(cbase, nc)])         # (the second differences' rows)
    k1 = np.concatenate([np.arange(c0, c0 + q - 1) for c0, q in zip(cbase, nc)])         # (the first differences': they hold the
    #                                                                                      slope of a lone station, nothing else)
    r2 = m + np.arange(len(k2))
    r1 = m + len(k2) + np.arange(len(k1))
    rows = np.r_[np.repeat(np.arange(m), 4), np.repeat(r2, 3), np.repeat(r1, 2)]
    cols = np.r_[(start[:, None] + np.arange(4)).ravel(), (k2[:, None] + np.arange(3)).ravel(), (k1[:, None] + np.arange(2)).ravel()]
    data = np.r_[vals.ravel(), np.tile([w, -2.0 * w, w], len(k2)), np.tile([-e, e], len(k1))]
    q = m + len(k2) + len(k1)
    A = sparse.csr_matrix((data, (rows, cols)), shape=(q, n))
    K = sparse.bmat([[sparse.identity(q), A], [A.T, None]], format="csc")
    lu = splu(K, permc_spec="NATURAL")                           # (the columns in their own order: banded, so the fill is small)
    rhs = np.r_[y, np.zeros(q - m + n)]
    z = lu.solve(rhs)
    for _ in range(REFINE_STEPS):
        z = z + lu.solve(rhs - K @ z)
    c = z[q:]
    return np.split(c, np.cumsum(nc)[:-1]), np.split(_times(start, vals, c), np.cumsum(cnt)[:-1])


def fit_all(curves, s, t, smooth=0.0):
    """[fit(curve, s, t, smooth) for each curve with its stations s and heights t], in one sparse solve."""
    out = [np.array([float(np.mean(x)) if len(x) else 0.0]) for x in t]    # (a path of no length: its one height)
    some = [p for p, c in enumerate(curves) if c.length > 0]
    if some:
        got, _at = _fit_many([curves[p].knots for p in some], [np.asarray(s[p], np.float64) for p in some],
                             [np.asarray(t[p], np.float64) for p in some], smooth)
        for p, c in zip(some, got):
            out[p] = c
    return out


def fit(curve, s, t, smooth=0.0):
    """The control heights (n_control,) of the curve nearest (least squares) the heights t at the stations s, the second
    differences of the control heights also asked to be 0: smooth (at least SMOOTH_MIN), squared m^-1 of height against each
    station's squared miss. A stretch no station reaches (a tunnel's, where the terrain is the hill's, not the road's) is
    the straight line between those either side, and a lone station a level road. So every control is held, and the system is
    banded (a control meets only the three either side): one sparse LU solve for all the paths of a call (fit_all)."""
    return fit_all([curve], [s], [t], smooth)[0]


def _by_path(sm):
    """({path: its samples at the joins and crossings}, {path: the volumes it is in}), made once for the samples: each
    path's events were found by running through every join, crossing and volume of the block."""
    lists = (sm.joins, sm.crossings, sm.volumes)
    got = sm.__dict__.get("_curves_by_path")
    if got is None or any(a is not b for a, b in zip(got[0], lists)) or got[1] != tuple(len(x) for x in lists):
        ends, vols = {}, {}
        for pa, ia, pb, ib, *_ in sm.joins + sm.crossings:
            ends.setdefault(pa, []).append(ia)
            ends.setdefault(pb, []).append(ib)
        for v in sm.volumes:
            vols.setdefault(v[0], []).append(v)
            if v[2] != v[0]:
                vols.setdefault(v[2], []).append(v)
        got = sm.__dict__["_curves_by_path"] = (lists, tuple(len(x) for x in lists), ends, vols)
    return got[2], got[3]


def _events(network, sm, p):
    """The stations of path p's events: each join and crossing, each part's start (a portal, a bridge end, a level change),
    each end of a stretch where its volume meets another path's (a pair of volumes: the first and last of its run of
    samples)."""
    sl = sm.of(p)
    s = sm.s[sl]
    ev = [float(x) for x in network.paths[p].start[1:]]
    ends, vols = _by_path(sm)
    ev += [float(s[k]) for k in ends.get(p, ())]
    runs = {}
    for pa, ia, pb, ib, _lay in vols.get(p, ()):
        # (a path's own pairs at two levels are its neighbours at a change of level, its part boundaries above, unless the
        # two places are a turn apart: a helix over itself)
        if pa == pb == p and abs(float(s[ia]) - float(s[ib])) < 2.0 * MIN_KNOT_M:
            continue
        for q, k, o in ((pa, ia, pb), (pb, ib, pa)):
            if q == p:
                runs.setdefault(o, set()).add(int(k))
    for ks in runs.values():
        ks = np.array(sorted(ks))
        cut = np.flatnonzero(np.diff(ks) > 1)
        first = np.r_[ks[0], ks[cut + 1]]
        last = np.r_[ks[cut], ks[-1]]
        ev += [float(s[k]) for k in np.r_[first, last]]
    return np.asarray(sorted(ev), np.float64)


def _fill(knots):
    """knots with more evenly between each two so that none are more than KNOT_M apart."""
    out = [float(knots[0])]
    for a, b in zip(knots[:-1].tolist(), knots[1:].tolist()):
        m = int(np.ceil((b - a) / KNOT_M - 1e-9))
        out += [a + (b - a) * j / m for j in range(1, m)] + [b]
    return np.asarray(out)


def _on(st, x):
    """The stations st (ascending) nearest each of x."""
    k = np.clip(np.searchsorted(st, x), 1, len(st) - 1)
    return np.where(x - st[k - 1] <= st[k] - x, st[k - 1], st[k])


def knots_all(network, sm, paths, ground_t):
    """[knots_of(network, sm, p, ground_t[k]) for k, p in enumerate(paths)]: the paths of a solve unit refined together, each
    round's fits of the paths still off their ground one banded solve."""
    out = [None] * len(paths)
    live = []                                                   # (index, knots, stations of the ground, their ground)
    stations = []
    for k, p in enumerate(paths):
        sl = sm.of(p)
        st = np.asarray(sm.s[sl], np.float64)
        stations.append(st)
        length = float(st[-1])
        if length < MIN_KNOT_M:
            out[k] = np.array([0.0, length])
            continue
        out[k] = np.unique(_on(st, _fill(_merge(_events(network, sm, p), length))))
        mem, inv = np.unique(sm.member[sl], return_inverse=True)
        kinds = np.array([network.members[int(i)].kind in ("ground", "rail") for i in mem])[inv.ravel()]
        if kinds.any():
            live.append((k, sm.s[sl][kinds], np.asarray(ground_t[k], np.float64)[kinds]))
    while live:
        _c, at = _fit_many([out[k] for k, _s, _t in live], [s for _k, s, _t in live], [t for _k, _s, t in live], 0.0)
        again = []
        for (k, s, t), fitted in zip(live, at):
            knots = out[k]
            off = np.abs(fitted - t) > FIT_TOL_M
            where = np.unique(np.clip(np.searchsorted(knots, s[off], side="right") - 1, 0, len(knots) - 2))
            where = where[(knots[where + 1] - knots[where]) >= 2.0 * MIN_KNOT_M]
            mid = _on(stations[k], (knots[where] + knots[where + 1]) / 2.0)        # (the station nearest the middle)
            mid = mid[(mid > knots[where]) & (mid < knots[where + 1])]
            if len(mid):
                out[k] = np.sort(np.r_[knots, mid])
                again.append((k, s, t))
        live = again
    return out


def knots_of(network, sm, p, ground_t):
    """Path p's breakpoints (an ascending array from 0 to its length): its ends and its events (_events), more between
    them evenly so that none are more than KNOT_M apart, then on a road on the ground (the part's kind ground or rail)
    refined: while the least-squares fit of its ground ground_t (the smoothed ground at the path's samples) is off by more
    than FIT_TOL_M at a sample of the ground, the interval holding that sample is split in two, down to MIN_KNOT_M. A
    road on hilly ground gets more breakpoints and a flat one fewer, by the one rule. A path shorter than MIN_KNOT_M is one
    segment.

    Every breakpoint is one of the path's sample stations (each placed where its rule puts it, then on the station nearest
    that): a station is on a breakpoint or a sample step or more off it, never a sliver. A station a hair past a knot
    reads its cubic B-splines as (d/h)^3/6, 1e-12 .. 1e-8 of its row, which the linear program cannot tell from round-off
    (#755: Perth 915's dual simplex ends with no status on them)."""
    return knots_all(network, sm, [p], [ground_t])[0]
