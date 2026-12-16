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

import numpy as np
from scipy import linalg, sparse
from scipy.interpolate import BSpline

REFINE_STEPS = 4        # fit: corrections of the banded solve from the residual of its equations
HELD_PIVOT = 1e-3       # fit: the least pivot of the Cholesky factor of the normal equations, of the greatest, that counts every control
                        # as held (below it the solve is the dense, least-norm one)
KNOT_M = 100.0         # m: no breakpoints further apart than this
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

    @property
    def full(self):
        """The clamped knot vector: each end four times."""
        return np.r_[[self.knots[0]] * DEGREE, self.knots, [self.knots[-1]] * DEGREE]


def _design(x, t, k):
    """csr (len(x), len(t) - k - 1): the degree k B-splines of knot vector t at x (inside its base interval)."""
    return sparse.csr_matrix(BSpline.design_matrix(np.asarray(x, np.float64), t, k, extrapolate=False))


def grade_rows(curve):
    """(D, denominators): D csr (n + 2, n + 3), the control coefficients of the grade (the cubic's derivative, a quadratic
    spline on the knots u[1:-1] of the full knot vector u): d_k = 3 (c_{k+1} - c_k) / (u_{k+4} - u_{k+1}), linear in the
    control heights c; denominators (n + 2,) the u_{k+4} - u_{k+1}. The grade lies between the least and the greatest d_k of
    the span it is in, everywhere. A path of no length has none."""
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
        return _design(s, u, 3)
    D, _den = grade_rows(curve)
    if d == 1:
        return (_design(s, u[1:-1], 2) @ D).tocsr()
    if d == 2:
        return (_design(s, u[2:-2], 1) @ (_curvature_rows(curve) @ D)).tocsr()
    raise ValueError("d is 0, 1 or 2: %r" % (d,))


def fit(curve, s, t, smooth=0.0, B=None):
    """The control heights (n_control,) of the curve nearest (least squares) the heights t at the stations s. With smooth
    > 0, the second differences of the control heights are also asked to be 0, smooth (squared m^-1 of height) against
    each station's squared miss: a stretch no station reaches (a tunnel's, where the terrain is the hill's, not the
    road's) is the straight line between those either side; without it, a control height no station reaches is the
    least-norm one (the dense least-squares solve). B: basis(curve, s) where the caller has it."""
    B = basis(curve, s, 0) if B is None else B
    t = np.asarray(t, np.float64)
    n = B.shape[1]
    A, y = B, t
    if smooth > 0 and n > 2:
        k = np.arange(n - 2)
        D = sparse.csr_matrix((np.r_[np.ones(n - 2), np.full(n - 2, -2.0), np.ones(n - 2)],
                               (np.r_[k, k, k], np.r_[k, k + 1, k + 2])), shape=(n - 2, n))
        A = sparse.vstack([B, np.sqrt(smooth) * D]).tocsr()
        y = np.r_[t, np.zeros(n - 2)]
    # (the normal equations are banded, a control meets only the three either side: a Cholesky solve of them, corrected
    # from the residual of the equations themselves (they square the condition), is the least squares as the dense solve
    # gives it wherever every control is held, by a station or by the smoothing; where some are not (a stretch no station
    # reaches, a single station) the least-norm solution is wanted, which the dense solve gives)
    N = (A.T @ A).tocsr()
    ab = np.zeros((4, n))
    for j in range(4):                                          # (the upper bands: ab[3 - j, i + j] = N[i, i + j])
        ab[3 - j, j:] = N.diagonal(j)
    try:
        ch = linalg.cholesky_banded(ab, lower=False)
    except linalg.LinAlgError:
        return np.linalg.lstsq(A.toarray(), y, rcond=None)[0]
    if ch[3].min() < HELD_PIVOT * ch[3].max():
        return np.linalg.lstsq(A.toarray(), y, rcond=None)[0]
    c = linalg.cho_solve_banded((ch, False), A.T @ y)
    for _ in range(REFINE_STEPS):
        c = c + linalg.cho_solve_banded((ch, False), A.T @ (y - A @ c))
    return c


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


def knots_of(network, sm, p, ground_t):
    """Path p's breakpoints (an ascending array from 0 to its length): its ends and its events (_events), more between
    them evenly so that none are more than KNOT_M apart, then on a road on the ground (the part's kind ground or rail)
    refined: while the least-squares fit of its ground ground_t (the smoothed ground at the path's samples) is off by more
    than FIT_TOL_M at a sample of the ground, the interval holding that sample is split in two, down to MIN_KNOT_M. A
    road on hilly ground gets more breakpoints and a flat one fewer, by the one rule. A path shorter than MIN_KNOT_M is one
    segment."""
    length = float(network.paths[p].length)
    if length < MIN_KNOT_M:
        return np.array([0.0, length])
    knots = _fill(_merge(_events(network, sm, p), length))
    sl = sm.of(p)
    s = sm.s[sl]
    kinds = np.array([network.members[int(i)].kind in ("ground", "rail") for i in sm.member[sl]])
    if not kinds.any():
        return knots
    s, t = s[kinds], np.asarray(ground_t, np.float64)[kinds]
    while True:
        curve = Curve(knots)
        B = basis(curve, s)
        off = np.abs(B @ fit(curve, s, t, B=B) - t) > FIT_TOL_M
        where = np.unique(np.clip(np.searchsorted(knots, s[off], side="right") - 1, 0, len(knots) - 2))
        where = where[(knots[where + 1] - knots[where]) >= 2.0 * MIN_KNOT_M]
        if not len(where):
            return knots
        knots = np.sort(np.r_[knots, (knots[where] + knots[where + 1]) / 2.0])
