"""Step 7 of the 3D solve: each path's height as a curve (curves.py), the least earthwork that holds every join, clearance
and law, one linear program on the curves' control heights.

    solve(problem) -> Solution        the area's problem, one linear program
    conflict(problem) -> [str]        the contradiction of a problem with no answer
    measure(problem, sol) -> dict     what the answer did, read off the curves every metre

The unknowns are the control heights c of every path's cubic B-spline (invariant 12: a few per path, the samples read
them as z = B c). Rows are written only where something happens:
- a join: the two paths' heights equal there; and where one road goes on into another (problem "grade") their grades
  related by the cosine of their angle;
- a clearance: the upper over the lower by its need, at the stations of its pairs CLEAR_STEP_M apart at most (the curves
  are cubic between: the measure reads them every metre);
- one pavement (problem "lean", samples.shared_ground): two roads on the ground that overlap or run side by side into a join
  stand at one height: |z_a - z_b at the foot of a on b's line| at most its lean;
- a grade law: every control coefficient of the grade (curves.grade_rows: the grade lies between them) at most the
  loosest segment limit of its span, and each segment stricter than that held once more at its midpoint at its own limit
  (a span of one law is that law; #867); a vertical curve law and a major road's drive law: |z''| at every breakpoint
  (z'' is linear between them) at most 1 / R, 1 / the drive radius;
- a sea floor: a sample by the sea never under it;
- a road on the ground under another's clearance (problem's "road"): never under its ground's curve tau by more than
  FIT_TOL_M there; the upper makes the room (AGENTS.md 3 and 5, #716).
The earthwork is linear in depth, per control height: w_k |c_k - tau_k|, tau the control heights of the curve that fits
the terrain, w_k the metres of path, times the carriageway's width, times (speed / REF)^2 that its basis function
carries (laws' weight per sample, spread by the basis: a deck and a tunnel cost nothing). A tunnel's entrance (invariant
1) holds unless a law cannot reach it, and then yields as little as the laws need: an order of solves, not a weight. A
block with entrances is solved first for the least sum of |z - the approach road's line| at them under every row; then
for the least cost with that sum held (to PORTAL_HOLD_M), from the first's basis (LP.first; the coordinator's ruling on
#728: invariant 1 is lexicographic). As a weight (1000 times the approach's earthwork per m) it stood 10x over the
earthwork's largest: lower, Popoli's portals moved 4.7 m; at it, HiGHS took 629 s to find no answer at Vienna's A23,
proved in 2.6 s at a tenth (#709). What the earthwork leaves free is smoothed: LAMBDA times
the earthwork's weight per m on |z''| at each breakpoint (a deck's or a tunnel's shape between its ends). A tunnel's
controls are held to its profile between its ends (_profile, TUBE_W). A free piece (_free: paths the map's joins hold
together, all decks and tunnels) sits nearest its ground's curve, by a millionth.

With no answer the problem contradicts itself and nothing is made of it (NotSolved, naming where it is: the block, its
region and its place, #210). What contradicts is searched on the test and eval side, never where a player waits for
the ground (conflict: an irreducible set of its joins, clearances and laws that cannot hold together, each by its place
and its paths; server/evals/block_conflict.py). The search solves the problem again and again."""
from concurrent.futures import Future
from dataclasses import dataclass, field
import os
import queue
import threading
import time

import numpy as np
import scipy.sparse as sp

from . import curves as _curves

LAMBDA = 1.0e-3             # of the median earthwork weight per m: the smoothness of what the earthwork leaves free
PORTAL_HOLD_M = 0.01        # m: the entrances' least total offset (the first solve's) is held to within this after it
PROFILE_EVERY = 3           # samples: the tunnel's profile is held at every this many of them
TUBE_W = 1.0e-3             # of the median earthwork weight per m: a tube's control height off its profile
TIE_FREE = 1.0e-6           # of the median earthwork weight per m: a free piece's height off its ground's curve
CLEAR_STEP_M = 1.0          # m: the stations of a clearance's pairs are this far apart at most (the measure's own reading step: at 4 m a cubic
                            # dipped 11 cm short between two stations at Popoli's A25)
HIGHS_THREADS = max(2, min(8, (os.cpu_count() or 2) // 2))     # threads the process's HiGHS solves run on

# HiGHS keeps a task executor per thread that calls it, with worker threads of its own, torn
# down when that thread ends. On Windows the thread then never ends: its join waits for ever (scipy 1.17.1, 2026-11-27: a
# thread that ran one linprog and returned hung its join in PyThread_join_thread; Popoli's plans waited on a pool's
# shutdown for 30 min, no road in the game). So every solve of the process runs on HIGHS_THREADS threads of its own that
# live as long as it does (daemon threads, never joined), whatever thread asks.
_HIGHS_Q = queue.Queue()
_HIGHS_LOCK = threading.Lock()
_HIGHS_RUNNING = []


@dataclass
class Result:
    """What HiGHS made of an LP: status ("Optimal", "Infeasible", or the model status it ended on), x, fun, row_dual (one
    per row), nit (simplex and IPM iterations), ray (an "Infeasible" end's certificate, one multiplier per row: the rows
    whose combination no x holds, Farkas'), queued_s, wall_s (s), cpu_s (its thread's); first_s: the first solve's wall
    time of an LP solved as an order of solves (LP.first; None for one solve)."""
    status: str
    x: np.ndarray
    fun: float
    row_dual: np.ndarray
    nit: int
    ray: np.ndarray = None
    queued_s: float = 0.0
    wall_s: float = 0.0
    cpu_s: float = 0.0
    first_s: float = None


def _run(lp, options):
    import highspy
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    for k, v in options.items():
        h.setOptionValue(k, v)
    inf = highspy.kHighsInf
    m = highspy.HighsLp()
    A = sp.csc_matrix(lp.A)
    m.num_col_, m.num_row_ = int(A.shape[1]), int(A.shape[0])
    m.col_cost_ = np.asarray(lp.cost, np.float64)
    m.col_lower_, m.col_upper_, m.row_lower_, m.row_upper_ = (np.clip(np.asarray(v, np.float64), -inf, inf)
                                                              for v in (lp.col_lo, lp.col_hi, lp.lo, lp.hi))
    m.a_matrix_.format_ = highspy.MatrixFormat.kColwise
    m.a_matrix_.start_ = A.indptr.astype(np.int32)
    m.a_matrix_.index_ = A.indices.astype(np.int32)
    m.a_matrix_.value_ = A.data.astype(np.float64)
    m.a_matrix_.num_col_, m.a_matrix_.num_row_ = m.num_col_, m.num_row_
    first_s, nit0 = None, 0
    if lp.first is not None:
        # (the first of an order of solves: its own costs; then the LP's, with what it reached held by one more row,
        # from its basis)
        m.col_cost_ = np.asarray(lp.first, np.float64)
    h.passModel(m)
    t0 = time.perf_counter()
    h.run()
    status = h.modelStatusToString(h.getModelStatus())
    if lp.first is not None and status == "Optimal":
        first_s = time.perf_counter() - t0
        info = h.getInfo()
        nit0 = int(info.simplex_iteration_count) + max(0, int(info.ipm_iteration_count))
        idx = np.flatnonzero(lp.first).astype(np.int32)
        h.addRow(-inf, float(info.objective_function_value) + lp.hold, len(idx), idx,
                 np.asarray(lp.first, np.float64)[idx])
        n = int(A.shape[1])
        h.changeColsCost(n, np.arange(n, dtype=np.int32), np.asarray(lp.cost, np.float64))
        h.run()
        status = h.modelStatusToString(h.getModelStatus())
    sol, info = h.getSolution(), h.getInfo()
    nit = nit0 + int(info.simplex_iteration_count) + max(0, int(info.ipm_iteration_count))
    ray = None
    if status == "Infeasible":
        _st, has, vals = h.getDualRay()
        ray = np.asarray(vals, np.float64)[:A.shape[0]] if has else None
    return Result(status, np.asarray(sol.col_value, np.float64), float(info.objective_function_value),
                  np.asarray(sol.row_dual, np.float64)[:A.shape[0]], nit, ray=ray, first_s=first_s)


def _highs_worker():
    while True:
        fut, lp, options, queued = _HIGHS_Q.get()
        if not fut.set_running_or_notify_cancel():
            continue
        try:
            t0, c0 = time.perf_counter(), time.thread_time()
            res = _run(lp, options)
            # (what the solve took: queued, its wall time, its own thread's CPU time; the log line says them)
            res.queued_s, res.wall_s, res.cpu_s = t0 - queued, time.perf_counter() - t0, time.thread_time() - c0
            fut.set_result(res)
        except BaseException as e:      # (the caller's to raise)
            fut.set_exception(e)


def highs(lp, options=None):
    """The Result of HiGHS on the LP, run on one of the process's HiGHS threads and waited for. Without HiGHS's presolve,
    for every program: its presolve failed on programs that solve as they are (Popoli's block (-3, -2), its least-cost
    program optimal in 2 s with presolve off and "Solve error", Status 4, with it on; Storrow's and Bowker's "Not Set"
    alike: found by agent de0f6896). One setting for every solve, no retry; options adds HiGHS options (the elastic
    program's IPM)."""
    options = dict(options or {}, presolve="off")
    with _HIGHS_LOCK:
        while len(_HIGHS_RUNNING) < HIGHS_THREADS:
            t = threading.Thread(target=_highs_worker, daemon=True, name="highs_%d" % len(_HIGHS_RUNNING))
            t.start()
            _HIGHS_RUNNING.append(t)
    fut = Future()
    _HIGHS_Q.put((fut, lp, options, time.perf_counter()))
    return fut.result()


@dataclass
class Solution:
    """z (N,): every sample's height, path after path (samples.off); c (M,): every path's control heights, path after
    path; seconds; diagnostics."""
    z: np.ndarray
    seconds: float
    diagnostics: dict = field(default_factory=dict)
    c: np.ndarray = None


class NotSolved(RuntimeError):
    """The problem has no answer (its laws and clearances contradict each other with its joins) or the solver ended
    without one: no heights are made of it (there is no fallback)."""


def _flat(chains, couplings):
    """(off (P + 1,), flat index of each coupling's two samples (C, 2))."""
    off = np.r_[0, np.cumsum([len(c["t"]) for c in chains])].astype(np.int64)
    ab = np.array([(off[c[0]] + c[1] % (off[c[0] + 1] - off[c[0]]), off[c[2]] + c[3] % (off[c[2] + 1] - off[c[2]]))
                   for c in couplings], np.int64).reshape(-1, 2)
    return off, ab


def _forest(ab, ks):
    """The joins of ks (coupling indices; ab their flat samples) that tie two samples the ones before them have not tied:
    a spanning forest of the map's joins, one height per joined set of samples. A node where k members meet is k - 1 rows,
    not a row per pair: the rest are the forest's rows summed, and an equality system with them is singular (Nanpu's block
    (-1, 1): 1033 of its 2634 joins, its simplex's bases singular, its first solve not done after 88 min, #803)."""
    parent = {}

    def root(x):
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x
    out = []
    for k in ks:
        a, b = root(int(ab[k, 0])), root(int(ab[k, 1]))
        if a != b:
            parent[a] = b
            out.append(k)
    return out


def _shift(M, col0, ncol):
    """csr M (k, m) as the columns col0 .. col0 + m of a matrix of ncol columns."""
    M = sp.csr_matrix(M)
    return sp.csr_matrix((M.data, M.indices + col0, M.indptr), shape=(M.shape[0], ncol))


@dataclass
class LP:
    """min cost x over lo <= A x <= hi, col_lo <= x <= col_hi: one row per law (a |.| <= lim is one ranged row, a join
    one equality, #709); groups one per row (a join, one crossing's clearances, a path's law; None for the rows that
    define the costs' parts, never relaxed); lay the layout (Z, off, coff, N, ...).

    first (costs, or None): an order of solves. The least of first x under the rows comes first; then the least of cost x
    with first x held at that least plus hold (one more row, from the first solve's basis)."""
    cost: np.ndarray
    A: sp.csr_matrix
    lo: np.ndarray
    hi: np.ndarray
    col_lo: np.ndarray
    col_hi: np.ndarray
    groups: list
    lay: dict = field(default_factory=dict)
    first: np.ndarray = None
    hold: float = 0.0


def lp_of(cost, A_ub=None, b_ub=None, A_eq=None, b_eq=None, bounds=None):
    """The LP of a program written as A_ub x <= b_ub, A_eq x = b_eq, bounds [(lo or None, hi or None)] per column (the
    plan's)."""
    n = len(cost)
    blocks, lo, hi = [], [], []
    if A_ub is not None and A_ub.shape[0]:
        blocks.append(sp.csr_matrix(A_ub))
        lo.append(np.full(A_ub.shape[0], -np.inf))
        hi.append(np.asarray(b_ub, np.float64))
    if A_eq is not None and A_eq.shape[0]:
        blocks.append(sp.csr_matrix(A_eq))
        lo.append(np.asarray(b_eq, np.float64))
        hi.append(np.asarray(b_eq, np.float64))
    A = sp.vstack(blocks, format="csr") if blocks else sp.csr_matrix((0, n))
    bounds = bounds if bounds is not None else [(0.0, None)] * n
    col_lo = np.array([-np.inf if a is None else float(a) for a, _b in bounds])
    col_hi = np.array([np.inf if b is None else float(b) for _a, b in bounds])
    return LP(np.asarray(cost, np.float64), A, np.concatenate(lo) if lo else np.zeros(0),
              np.concatenate(hi) if hi else np.zeros(0), col_lo, col_hi, [])


class _Rows:
    """The rows lo <= A x <= hi over ncol columns, by group."""

    def __init__(self, ncol):
        self.ncol, self.m, self.lo, self.hi, self.g = ncol, [], [], [], []

    def _put(self, M, lo, hi, group):
        k = M.shape[0]
        if not k:
            return
        self.m.append(sp.csr_matrix(M))
        self.lo.append(np.broadcast_to(np.asarray(lo, np.float64), (k,)))
        self.hi.append(np.broadcast_to(np.asarray(hi, np.float64), (k,)))
        self.g += group if isinstance(group, list) else [group] * k

    def add(self, M, b, group):
        """M x <= b (M csr (k, ncol); b scalar or (k,))."""
        self._put(M, -np.inf, b, group)

    def two(self, M, lim, group):
        """|M x| <= lim: one ranged row each."""
        lim = np.asarray(lim, np.float64)
        self._put(M, -lim, lim, group)

    def eq(self, M, v, group):
        """M x = v."""
        self._put(M, v, v, group)

    def lp(self, cost, col_lo, col_hi, lay):
        if not self.m:
            A, lo, hi = sp.csr_matrix((0, self.ncol)), np.zeros(0), np.zeros(0)
        else:
            A, lo, hi = sp.vstack(self.m, format="csr"), np.concatenate(self.lo), np.concatenate(self.hi)
        g = list(self.g)
        keep = ~_implied(A, lo, hi)
        if not keep.all():
            A, lo, hi, g = A[keep], lo[keep], hi[keep], [x for x, k in zip(g, keep) if k]
        return LP(np.asarray(cost, np.float64), A, lo, hi, np.asarray(col_lo, np.float64), np.asarray(col_hi, np.float64),
                  g, lay)


FORM_REL = 1.0e-9           # two rows whose entries, each divided by its row's largest, agree within this are one form


def _implied(A, lo, hi):
    """bool (rows,): the rows another row implies: the same linear form (equal up to a scale, FORM_REL), its range within
    theirs; of rows with one range the first is kept. Each form is posed once: a law posed twice on the same heights (a
    breakpoint's z'' under its vertical curve and its drive law, a join the map makes at both ends of a node, a pavement or
    a wall's room on a joined pair) is a pair of parallel rows, and the simplex's bases on them are singular or nearly so
    (Nanpu's block (-1, 1): 7.2k of its 88k rows, its first solve still not done after 88 min, #803)."""
    A = sp.csr_matrix(A)
    A.sort_indices()
    n = A.shape[0]
    cnt = np.diff(A.indptr)
    out = np.zeros(n, bool)
    if not n or not A.nnz:
        return out
    row = np.repeat(np.arange(n), cnt)
    pos = np.arange(A.nnz) - A.indptr[row]
    o = np.lexsort((-np.abs(A.data), row))
    full = cnt > 0
    sc = np.ones(n)
    sc[full] = A.data[o[A.indptr[:-1][full]]]          # (each row's largest entry, signed)
    k = int(cnt.max())
    key = np.zeros((n, 2 * k), np.int64)
    key[:, :k] = -1
    key[row, pos] = A.indices
    key[row, k + pos] = np.rint(A.data / sc[row] / FORM_REL).astype(np.int64)
    _u, cls, size = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    cls = cls.ravel()
    L, H = lo / sc, hi / sc
    neg = sc < 0
    L[neg], H[neg] = hi[neg] / sc[neg], lo[neg] / sc[neg]
    many = np.flatnonzero(full & (size[cls] > 1))
    for idx in np.split(many[np.argsort(cls[many], kind="stable")],
                        np.flatnonzero(np.diff(np.sort(cls[many], kind="stable"))) + 1):
        for i in idx:
            for j in idx:
                if i != j and not out[j] and L[j] >= L[i] and H[j] <= H[i] and (L[j] > L[i] or H[j] < H[i] or j < i):
                    out[i] = True
                    break
    return out


def _free(couplings, off, ab, n, w):
    """[flat sample indices of each free piece]: the samples the paths and the map's joins (couplings "eq") hold
    together, none of them costing earthwork (laws: a deck's, a tunnel's): nothing else puts the piece at a height."""
    from scipy.sparse.csgraph import connected_components
    if not n:
        return []
    along = np.setdiff1d(np.arange(n - 1), off[1:-1] - 1)          # (each sample and the next on its path)
    eq = np.array([k for k, c in enumerate(couplings) if c[4] == "eq"], np.int64)
    ea = np.r_[along, ab[eq, 0]] if len(eq) else along
    eb = np.r_[along + 1, ab[eq, 1]] if len(eq) else along + 1
    ncomp, comp = connected_components(sp.coo_matrix((np.ones(len(ea)), (ea, eb)), shape=(n, n)), directed=False)
    held = np.zeros(ncomp, bool)
    held[comp[w > 0]] = True
    return [np.flatnonzero(comp == g) for g in np.flatnonzero(~held)]


def _limit(c, u, key):
    """(k,) the least positive c[key] (per sample) within a sample step of each station u of the path: inf where none."""
    s, v = np.asarray(c["s"], np.float64), np.asarray(c[key], np.float64)
    h = float(c["step"]) + 1e-9
    lo = np.searchsorted(s, u - h, "left")
    hi = np.searchsorted(s, u + h, "right")
    out = np.full(len(u), np.inf)
    for j, (a, b) in enumerate(zip(lo.tolist(), hi.tolist())):
        seg = v[a:b]
        seg = seg[seg > 0]
        if len(seg):
            out[j] = seg.min()
    return out


def _bounds(c, u):
    """{"curve": (k,), "drive": (k,)}: the largest |z''| at each station u of path c, 1 / its law's radius (inf: none).
    The drive law's is held to what the built line reads: the profile is the curve's heights at the samples (every
    samples.STEP_M), straight between them, so its second difference over the measure's chord C can exceed the curve's by
    up to 4 (h^2 / 8) z'' (a chord's three points, each off the curve by at most h^2 / 8 z'' on a line chorded between
    samples): the bound is that much under the law, C^2 / (C^2 + h^2 / 2) of it. (To go when the build reads the curve.)"""
    from . import laws as _laws
    from . import samples as _samples
    C = _laws.DRIVE_CHORD_M
    read = C * C / (C * C + _samples.STEP_M ** 2 / 2.0)
    curve = 1.0 / _limit(c, u, "R")
    u = np.asarray(u, np.float64)
    land = _land(c, u)
    if land.any() and c["curve"].length > 0:
        # (a road on its land: no stricter than its terrain's own, tau's z'' there, where its class has a curve law)
        own = np.abs(_curves.basis(c["curve"], u, 2) @ np.asarray(c["tau"], np.float64))
        curve = np.where(land & (curve > 0), np.maximum(curve, own), curve)
    return {"curve": curve, "drive": read / _limit(c, u, "drive")}


def _land(c, u):
    """(k,) bool: whether every sample within a sample step of each station u of path c is on land (laws: on the ground,
    not stacked), where the road follows its terrain's own curve."""
    land = np.asarray(c.get("land", np.zeros(len(c["s"]), bool)), bool)
    s = np.asarray(c["s"], np.float64)
    h = float(c["step"]) + 1e-9
    a = np.searchsorted(s, u - h, "left")
    b = np.searchsorted(s, u + h, "right")
    run = np.r_[0, np.cumsum(~land)]
    return run[b] - run[a] == 0


def _grade_span(c):
    """(lim, mid, glm): the grade law as the program and the measure apply it.
    lim (n_control - 1,): the bound of each control coefficient of the grade (curves.grade_rows: d_k is the grade's
    coefficient on [u_{k+1}, u_{k+4}] of the full knot vector u): the loosest of the segment limits its span covers (a
    span of one law is that law). Where every sample of its span is on land (laws), no stricter than the coefficient of
    tau, the road's own terrain curve: tau always holds its limit, so a road on its ground never has to leave it.
    mid, glm (k,): one exact row per segment stricter than the loosest limit of a coefficient whose span mixes laws: its
    midpoint and its own limit there (on land, no stricter than tau's own grade there). A span's single minimum spread
    a short stricter stretch over the whole span: a car park ramp's 5 m landing at 5 % held the ramp's first 16 m to
    5 % (#867)."""
    curve = c["curve"]
    g = np.asarray(c["glim"], np.float64)
    nc = curve.n_control
    if nc < 2 or not len(g):
        return np.full(max(nc - 1, 0), np.inf), np.zeros(0), np.zeros(0)
    u = curve.full
    s = np.asarray(c["s"], np.float64)
    i0 = np.clip(np.searchsorted(s, u[1:nc], "right") - 1, 0, len(g) - 1)
    i1 = np.clip(np.searchsorted(s, u[4:nc + 3], "left") - 1, 0, len(g) - 1)
    gg = np.where(g > 0, g, np.inf)
    lo_sp = np.array([gg[a:max(a, b) + 1].min() for a, b in zip(i0.tolist(), i1.tolist())])
    hi_sp = np.array([gg[a:max(a, b) + 1].max() for a, b in zip(i0.tolist(), i1.tolist())])
    mixed = hi_sp > lo_sp
    out = np.where(mixed, hi_sp, lo_sp)
    segs = sorted({j for k in np.flatnonzero(mixed).tolist() for j in range(i0[k], max(i0[k], i1[k]) + 1)
                   if gg[j] < hi_sp[k]})
    mid = ((s[segs] + s[np.minimum(np.asarray(segs, np.int64) + 1, len(s) - 1)]) / 2.0) if segs else np.zeros(0)
    glm = gg[segs] if segs else np.zeros(0)
    land = np.asarray(c.get("land", np.zeros(len(s), bool)), bool)
    if land.any():
        D, _den = _curves.grade_rows(curve)
        own = np.abs(np.asarray(D @ np.asarray(c["tau"], np.float64)).ravel())
        run = np.r_[0, np.cumsum(~land)]
        whole = run[i1 + 2] - run[i0] == 0          # (segments i0 .. i1: samples i0 .. i1 + 1)
        out = np.where(whole & np.isfinite(out), np.maximum(out, own), out)
        if segs:
            ownm = np.abs(np.asarray(_curves.basis(curve, mid, 1) @ np.asarray(c["tau"], np.float64)).ravel())
            glm = np.where(_land(c, mid), np.maximum(glm, ownm), glm)
    return out, mid, glm


def _grade_limit(c):
    """(n_control - 1,) the bound of each control coefficient of the grade (_grade_span): the loosest segment limit of
    its span, no stricter than tau's own grade on land."""
    return _grade_span(c)[0]


def _clears(couplings, why, ab, s, pid):
    """The "ge" couplings that are rows: of each clearance's pairs (sorted along the two paths) the first and last, and
    each whose two stations are CLEAR_STEP_M past the last kept's in all, or whose need differs from it."""
    by = {}
    for k, c in enumerate(couplings):
        if c[4] == "ge":
            by.setdefault(why[k], []).append(k)
    keep = []
    for ks in by.values():
        ks.sort(key=lambda k: (pid[ab[k, 0]], pid[ab[k, 1]], s[ab[k, 0]], s[ab[k, 1]]))
        last = None
        for j, k in enumerate(ks):
            su, sl = s[ab[k, 0]], s[ab[k, 1]]
            if (last is None or j == len(ks) - 1 or couplings[k][5] != couplings[last][5]
                    or pid[ab[k, 0]] != pid[ab[last, 0]] or pid[ab[k, 1]] != pid[ab[last, 1]]
                    or abs(su - s[ab[last, 0]]) + abs(sl - s[ab[last, 1]]) >= CLEAR_STEP_M):
                keep.append(k)
                last = k
    return sorted(keep)


def _under(chains, couplings):
    """{chain: (k,) its samples}: the lower samples of every clearance's pairs ("ge") that are a road on the ground (the
    chain's "road", problem.pose): each held at its ground's curve (tau) less FIT_TOL_M at least, the clearance made by
    the upper (AGENTS.md 3 and 5, #716); and those of a crossing's window beside its structure (the chain's "beside",
    problem.over), which keep their ground as those under it do (AGENTS.md 3: not dug under it for another structure)."""
    out = {}
    for p, c in enumerate(chains):
        road, by = c.get("road"), c.get("beside")
        if road is not None and by is not None and (np.asarray(road, bool) & np.asarray(by, bool)).any():
            out.setdefault(p, set()).update(np.flatnonzero(np.asarray(road, bool) & np.asarray(by, bool)).tolist())
    for c in couplings:
        if c[4] != "ge":
            continue
        road = chains[c[2]].get("road")
        i = c[3] % len(chains[c[2]]["t"])
        if road is not None and bool(road[i]):
            out.setdefault(c[2], set()).add(i)
    return {p: np.array(sorted(v), np.int64) for p, v in out.items()}


def _portals(chains, wm):
    """[(chain p, station, the approach road's line there)]: each end of a tunnel (chain "tube") whose other side is a road
    on the ground whose earthwork costs something: the station of the member boundary between the two samples, the
    approach's terrain at its sample."""
    out = []
    for p, c in enumerate(chains):
        tube, on, s = np.asarray(c["tube"], bool), np.asarray(c["ground"], bool), np.asarray(c["s"], np.float64)
        for i in np.flatnonzero(tube[:-1] != tube[1:]).tolist():
            a, b = (i, i + 1) if not tube[i] else (i + 1, i)           # (the approach's sample, the tube's)
            if not on[a]:
                continue
            near = wm[p][max(0, a - 5):a + 6]
            if not (near > 0).any():
                continue
            st = np.asarray(c["starts"], np.float64)
            at = st[(st > min(s[a], s[b]) - 1e-9) & (st <= max(s[a], s[b]) + 1e-9)]
            # (the entrance's own sample: samples.grid puts one at each part start, or within EVENT_MERGE_M of it, and
            # a breakpoint on it; read off its row, not a hair beside it, #755)
            e = float(at[0]) if len(at) else float(s[b])
            out.append((p, float(s[a] if abs(s[a] - e) < abs(s[b] - e) else s[b]), float(c["t"][a])))
    return out


def _profile(chains, joined, off, coff, N, Z):
    """[(chain p, rows csr (m, N), cover (m,))]: each tunnel's profile the user's rule gives (#412: "a curve between the two
    ends having the same grade as the end at the junction point and then curved between the ends to meet these grades at
    the calculated junction points"; #451: past its last junction, where the map stops in the rock, it runs level from that
    junction). Rows z(s) - the cubic's height at s = 0, for stations s of the tube, the
    cubic written on its own two ends' heights and grades, as the build reads them: the first and last tube sample's
    height, the grade of the segment out of the tube there (linear in the controls); the curve's height off it at every
    PROFILE_EVERY-th sample of the tube, each costing the metres it stands for:
    - an end with a road outside it in its chain is a junction: its height and the grade there;
    - an end the map joins to another road (joined: flat sample indices of the couplings "eq") its height, the grade free:
      the cubic straightens into it (zero curvature);
    - an end with neither is free: with a junction at the other end the tube runs level from it; with none the profile
      is the free piece's (_free)."""
    out = []
    for p, c in enumerate(chains):
        tube = np.asarray(c["tube"], bool)
        if not tube.any() or c["curve"].length <= 0:
            continue
        curve, s = c["curve"], np.asarray(c["s"], np.float64)
        u, nc = curve.full, curve.n_control
        n = len(s)
        edges = np.flatnonzero(np.diff(np.r_[0, tube.astype(np.int8), 0]))
        for i0, i1 in zip(edges[::2].tolist(), (edges[1::2] - 1).tolist()):
            s0, s1 = float(s[i0]), float(s[i1])
            k0 = "A" if i0 > 0 else "B" if off[p] + i0 in joined else None
            k1 = "A" if i1 < n - 1 else "B" if off[p] + i1 in joined else None
            L = s1 - s0
            if L <= 0 or (k0 is None and k1 is None):
                continue
            row = lambda i: sp.csr_matrix(Z[int(off[p]) + i])
            z0, z1 = row(i0), row(i1)
            g0 = (row(i0) - row(i0 - 1)) * (L / (s[i0] - s[i0 - 1])) if i0 > 0 else None
            g1 = (row(i1 + 1) - row(i1)) * (L / (s[i1 + 1] - s[i1])) if i1 < n - 1 else None
            one = lambda u_: np.ones_like(u_)
            if (k0, k1) == ("A", "A"):
                terms = [(z0, lambda u_: 2 * u_ ** 3 - 3 * u_ ** 2 + 1), (g0, lambda u_: u_ ** 3 - 2 * u_ ** 2 + u_),
                         (z1, lambda u_: -2 * u_ ** 3 + 3 * u_ ** 2), (g1, lambda u_: u_ ** 3 - u_ ** 2)]
            elif (k0, k1) == ("A", "B"):
                terms = [(z0, lambda u_: 1 - 1.5 * u_ ** 2 + 0.5 * u_ ** 3), (z1, lambda u_: 1.5 * u_ ** 2 - 0.5 * u_ ** 3),
                         (g0, lambda u_: u_ - 1.5 * u_ ** 2 + 0.5 * u_ ** 3)]
            elif (k0, k1) == ("B", "A"):
                terms = [(z0, lambda u_: 1 - u_ + (u_ ** 3 - u_) / 2), (z1, lambda u_: u_ - (u_ ** 3 - u_) / 2),
                         (g1, lambda u_: (u_ ** 3 - u_) / 2)]
            elif (k0, k1) == ("B", "B"):
                terms = [(z0, lambda u_: 1 - u_), (z1, lambda u_: u_)]
            elif k0 is not None:
                terms = [(z0, one)]             # (level from the junction at its start)
            else:
                terms = [(z1, one)]             # (level into the junction at its end)
            idx = np.unique(np.r_[np.arange(i0, i1 + 1, PROFILE_EVERY), i1])
            q = (s[idx] - s0) / L
            R = Z[int(off[p]) + idx]
            for row_, poly in terms:
                R = R - sp.csr_matrix(poly(q)[:, None]) @ row_
            cover = np.gradient(s[idx]) if len(idx) > 1 else np.ones(1)
            out.append((p, sp.csr_matrix(R), cover))
    return out


def program(problem):
    """The LP of the problem, x = [c (N control heights), P, Q (z's controls that cost: c - tau = P - Q, the earthwork's
    P + Q), VP, VQ (z'' at each breakpoint VP - VQ, its |.| VP + VQ), PP, PQ (a tunnel entrance's height off its
    approach's), TP, TQ (a tube's control height off its profile, _profile)]."""
    chains, couplings, why = problem.chains, problem.couplings, problem.why
    off, ab = _flat(chains, couplings)
    n = int(off[-1])
    coff = np.r_[0, np.cumsum([c["curve"].n_control for c in chains])].astype(np.int64)
    N = int(coff[-1])
    Z = sp.block_diag([_curves.basis(c["curve"], c["s"]) for c in chains], format="csr")
    s_flat = np.concatenate([np.asarray(c["s"], np.float64) for c in chains])
    pid = np.repeat(np.arange(len(chains)), np.diff(off))
    t = np.concatenate([np.asarray(c["t"], np.float64) for c in chains])
    w = np.concatenate([np.asarray(c["w"], np.float64) for c in chains])
    sl = np.zeros(n)                    # (each sample's metres of path: half of each segment it ends)
    for p, c in enumerate(chains):
        ds = np.asarray(c["ds"], np.float64)
        sl[off[p]:off[p + 1] - 1] += ds / 2.0
        sl[off[p] + 1:off[p + 1]] += ds / 2.0
    cost = w > 0
    per_m = np.where(sl > 0, w / np.maximum(sl, 1e-9), 0.0)
    unit = float(np.median(per_m[cost])) if cost.any() else 1.0
    tie = np.zeros(n, bool)
    for idx in _free(couplings, off, ab, n, w):
        tie[idx] = True
    wc = np.asarray(Z.T @ w).ravel() + TIE_FREE * unit * np.asarray(Z.T @ (sl * tie)).ravel()
    tau = np.concatenate([np.asarray(c["tau"], np.float64) for c in chains])
    mw = np.flatnonzero(wc > 0)
    m = len(mw)
    # (the breakpoints: z'' at each, the curve and drive laws there)
    bp_at = [(p, c["curve"].knots) for p, c in enumerate(chains) if c["curve"].length > 0]
    Dd = sp.vstack([_shift(_curves.basis(chains[p]["curve"], u, 2), int(coff[p]), N) for p, u in bp_at], format="csr") \
        if bp_at else sp.csr_matrix((0, N))
    K = Dd.shape[0]
    span = np.concatenate([(np.r_[u[1:], u[-1]] - np.r_[u[0], u[:-1]]) / 2.0 for _p, u in bp_at]) if bp_at else np.zeros(0)
    wm = [per_m[off[p]:off[p + 1]] for p in range(len(chains))]
    portals = _portals(chains, wm)
    kp = len(portals)
    Zp = sp.vstack([_shift(_curves.basis(chains[p]["curve"], [s], 0), int(coff[p]), N) for p, s, _h in portals],
                   format="csr") if kp else sp.csr_matrix((0, N))
    joined = set(ab[[k for k, c in enumerate(couplings) if c[4] == "eq"]].ravel().tolist())
    tubes = _profile(chains, joined, off, coff, N, Z)
    Rt = _curves.exact(sp.vstack([r for _p, r, _w in tubes], format="csr")) if tubes else sp.csr_matrix((0, N))
    kt = Rt.shape[0]
    ncol = N + 2 * m + 2 * K + 2 * kp + 2 * kt
    rows = _Rows(ncol)
    Zc = _shift(Z, 0, ncol)

    def sample_rows(ia, ib):
        return Zc[ia] - Zc[ib]
    eq = _forest(ab, [k for k, c in enumerate(couplings) if c[4] == "eq"])
    if eq:
        e = np.asarray(eq)
        rows.eq(sample_rows(ab[e, 0], ab[e, 1]), 0.0, [why[k] for k in eq])
    # (grade of a at its station = factor x b's: the grades read off the curves' derivative rows)
    for k, c in enumerate(couplings):
        if c[4] == "grade":
            pa, ia, pb, ib = c[:4]
            sa = float(chains[pa]["s"][ia % len(chains[pa]["s"])])
            sb = float(chains[pb]["s"][ib % len(chains[pb]["s"])])
            Ga = _shift(_curves.basis(chains[pa]["curve"], [sa], 1), int(coff[pa]), ncol)
            Gb = _shift(_curves.basis(chains[pb]["curve"], [sb], 1), int(coff[pb]), ncol)
            rows.eq(Ga - float(c[5]) * Gb, 0.0, why[k])
    ge = _clears(couplings, why, ab, s_flat, pid)
    if ge:
        g = np.asarray(ge)
        rows.add(-sample_rows(ab[g, 0], ab[g, 1]), [-float(couplings[k][5]) for k in ge], [why[k] for k in ge])
    for p, idx in _under(chains, couplings).items():
        rows.add(-Zc[off[p] + idx], -(Z[off[p] + idx] @ tau - _curves.FIT_TOL_M), ("under", p))
    within = [k for k, c in enumerate(couplings) if c[4] == "within"]
    if within:      # (the room's law: two roads beside each other plan cannot give a wall's room, at one level, plan.laws)
        w_ = np.asarray(within)
        rows.two(sample_rows(ab[w_, 0], ab[w_, 1]), np.array([float(couplings[k][5]) for k in within]),
                 [why[k] for k in within])
    lean = {}                   # (one pavement: |z_a - z_b at the foot of a on b's line| <= its lean, rows by the path b)
    for k, c in enumerate(couplings):
        if c[4] == "lean":
            lean.setdefault(c[2], []).append(k)
    for pb, ks in lean.items():
        # (the foot is between b's samples j and j + 1 at t of the way, on the line between them: its height is theirs
        # interpolated, read off their rows, #755)
        nb = len(chains[pb]["s"])
        jb = np.array([couplings[k][3] % nb for k in ks])
        tb = sp.diags(np.array([float(couplings[k][6]) for k in ks]))
        Bb = (sp.identity(len(ks)) - tb) @ Zc[off[pb] + jb] + tb @ Zc[off[pb] + np.minimum(jb + 1, nb - 1)]
        rows.two(_curves.exact(Zc[ab[ks, 0]] - Bb), np.array([float(couplings[k][5]) for k in ks]), [why[k] for k in ks])
    for p, c in enumerate(chains):
        curve = c["curve"]
        D, _den = _curves.grade_rows(curve)
        if D.shape[0]:
            lim, mid, glm = _grade_span(c)
            on = np.isfinite(lim)
            rows.two(_shift(D[np.flatnonzero(on)], int(coff[p]), ncol), lim[on], ("grade", p))
            if len(mid):
                rows.two(_shift(_curves.basis(curve, mid, 1), int(coff[p]), ncol), glm, ("grade", p))
        lo = np.asarray(c["lo"], np.float64)
        fin = np.flatnonzero(np.isfinite(lo))
        if len(fin):
            rows.add(-Zc[off[p] + fin], -lo[fin], ("floor", p))
    at = 0
    for p, u in bp_at:
        c = chains[p]
        Dp = Dd[at:at + len(u)]
        at += len(u)
        for group, lim in _bounds(c, u).items():
            on = np.flatnonzero(lim > 0)
            if len(on):
                rows.two(_shift(Dp[on], 0, ncol), lim[on], (group, p))
    # (the costs' parts, never relaxed)
    if m:   # (c - P + Q = tau)
        rows.eq(sp.hstack([sp.csr_matrix((np.ones(m), (np.arange(m), mw)), shape=(m, N)), -sp.identity(m), sp.identity(m),
                           sp.csr_matrix((m, 2 * K + 2 * kp + 2 * kt))], format="csr"), tau[mw], None)
    if K:   # (z'' = VP - VQ)
        rows.eq(sp.hstack([Dd, sp.csr_matrix((K, 2 * m)), -sp.identity(K), sp.identity(K), sp.csr_matrix((K, 2 * kp + 2 * kt))],
                          format="csr"), 0.0, None)
    if kp:  # (z at the entrance - PP + PQ = the approach's line)
        rows.eq(sp.hstack([Zp, sp.csr_matrix((kp, 2 * m + 2 * K)), -sp.identity(kp), sp.identity(kp),
                           sp.csr_matrix((kp, 2 * kt))], format="csr"), np.array([h for _p, _s, h in portals]), None)
    if kt:  # (z at the tube's stations - its profile = TP - TQ)
        rows.eq(sp.hstack([Rt, sp.csr_matrix((kt, 2 * m + 2 * K + 2 * kp)), -sp.identity(kt), sp.identity(kt)],
                          format="csr"), 0.0, None)
    lam = LAMBDA * unit * span
    wt = TUBE_W * unit * (np.concatenate([w_ for _p, _r, w_ in tubes]) if tubes else np.zeros(0))
    cvec = np.r_[np.zeros(N), wc[mw], wc[mw], lam, lam, np.zeros(2 * kp), wt, wt]
    lay = dict(Z=Z, off=off, coff=coff, N=N, m=m, K=K, kp=kp, ncol=ncol, unit=unit)
    lp = rows.lp(cvec, np.r_[np.full(N, -np.inf), np.zeros(ncol - N)], np.full(ncol, np.inf), lay)
    if kp:  # (invariant 1, an order of solves: the entrances' least offset first, then the costs with it held)
        lp.first = np.r_[np.zeros(N + 2 * m + 2 * K), np.ones(2 * kp), np.zeros(2 * kt)]
        lp.hold = PORTAL_HOLD_M
    return lp


def _named(chains, couplings, why, names, core):
    """The contradiction's groups as text: each join and clearance by its place and its two paths; each law by its value
    and its path."""
    out = []
    for g in core:
        if g[0] in ("clear", "join", "ground", "room"):
            k = next(j for j, w in enumerate(why) if w == g)
            pa, ia, pb, ib = couplings[k][:4]
            q = np.asarray(chains[pa]["xy"])[ia % len(chains[pa]["t"])]
            r = np.asarray(chains[pb]["xy"])[ib % len(chains[pb]["t"])]
            if g[0] == "room":
                out.append("no room for a wall at (%.1f, %.1f): [%s] within %.2f m of [%s]" % (
                    q[0], q[1], names[pa], couplings[k][5], names[pb]))
            elif g[0] == "ground":
                out.append("one pavement at (%.1f, %.1f): [%s] with [%s]" % (q[0], q[1], names[pa], names[pb]))
            elif g[0] == "clear":
                # (the upper's place and the lower's, and whether a crossing of the map's lines or two volumes overlapping
                # in plan asks it)
                out.append("clearance %.2f m (%s) at (%.1f, %.1f) over (%.1f, %.1f): [%s] over [%s]" % (
                    couplings[k][5], "volume" if isinstance(g[1], tuple) else "crossing", q[0], q[1], r[0], r[1],
                    names[pa], names[pb]))
            else:
                out.append("join at (%.1f, %.1f): [%s] with [%s]" % (q[0], q[1], names[pa], names[pb]))
        else:
            c = chains[g[1]]
            xy = np.asarray(c["xy"])
            from . import laws as _laws
            law = ("grade %.3f" % float(np.min(c["glim"]))) if g[0] == "grade" else \
                ("vertical curve %.0f m" % float(np.max(c["R"]))) if g[0] == "curve" else \
                ("sea floor") if g[0] == "floor" else \
                ("its ground under another's clearance") if g[0] == "under" else \
                ("drive %.2f g over a %.0f m chord (%.0f m)" % (_laws.DRIVE_LIFT_G, 2 * _laws.DRIVE_CHORD_M,
                                                               float(np.max(c["drive"]))))
            out.append("%s of [%s], (%.1f, %.1f) to (%.1f, %.1f)" % (law, names[g[1]], xy[0, 0], xy[0, 1], xy[-1, 0],
                                                                       xy[-1, 1]))
    return out


VIOLATION_M = 1.0e-6        # m (or its law's units): an elastic slack over this is a row the program cannot hold


def _gid(lp):
    """{group: [rows]} of the LP's relaxable groups (not None)."""
    gid = {}
    for r, g in enumerate(lp.groups):
        if g is not None:
            gid.setdefault(g, []).append(r)
    return gid


def _elastic(lp, gid, todo):
    """The elastic program of the LP on the groups of todo: each group's rows given two slacks of their own (one under,
    one over its range), their sum the least it can be; it has an answer whenever the rows that define the costs' parts
    have one. (Result, {group: its slacks' sum})."""
    G = len(todo)
    rows = np.concatenate([np.asarray(gid[g], np.int64) for g in todo]) if G else np.zeros(0, np.int64)
    cols = np.repeat(np.arange(G), [len(gid[g]) for g in todo])
    S = sp.csr_matrix((np.ones(len(rows)), (rows, cols)), shape=(lp.A.shape[0], G))
    n = lp.A.shape[1]
    e = LP(np.r_[np.zeros(n), np.ones(2 * G)], sp.hstack([lp.A, -S, S], format="csr"), lp.lo, lp.hi,
           np.r_[lp.col_lo, np.zeros(2 * G)], np.r_[lp.col_hi, np.full(2 * G, np.inf)], [])
    res = highs(e)
    s = res.x[n:n + G] + res.x[n + G:] if len(res.x) == n + 2 * G else np.zeros(G)
    return res, {g: float(v) for g, v in zip(todo, s)}


NAMED_MOST = 12             # groups a NotSolved names at the most (the largest first)


def _certificate(lp, ray):
    """[group]: the groups of the rows an infeasibility certificate combines (|multiplier| over 1e-9 of its largest),
    the largest first; the rows that define the costs' parts are none."""
    y = np.abs(np.asarray(ray, np.float64))
    if not len(y) or y.max() <= 0:
        return []
    out = {}
    for r in np.flatnonzero(y > 1e-9 * y.max()):
        g = lp.groups[r]
        if g is not None:
            out[g] = max(out.get(g, 0.0), float(y[r]))
    return [g for g, _v in sorted(out.items(), key=lambda kv: -kv[1])]


def _where(lp, gid, todo):
    """The groups of todo the problem's conflict rests on: those with a row whose price in the elastic program (its dual)
    is not 0. Those prices are a certificate that the problem has no answer (Farkas'), read on those rows alone. [] when
    the elastic program ends without an answer."""
    res, _s = _elastic(lp, gid, todo)
    if res.status != "Optimal":
        return []
    price = np.abs(res.row_dual)
    return [g for g in todo if (price[gid[g]] > 1e-9).any()]


def _irreducible(lp):
    """An irreducible set of the groups (a join, a path's grade, a path's curve, one clearance) that has no answer with the
    rows that define the costs' parts: each taken out in turn, a half of those left first, and left out for good while
    what remains still has none. Read among the groups the conflict rests on (_where: the elastic program's prices, one
    program)."""
    gid = _gid(lp)
    zero = np.zeros(lp.A.shape[1])

    def feasible(mask):
        return highs(LP(zero, lp.A[mask], lp.lo[mask], lp.hi[mask], lp.col_lo, lp.col_hi, [])).status == "Optimal"
    base = np.array([g is None for g in lp.groups], bool)
    todo = _where(lp, gid, list(gid))
    alive = base.copy()
    for g in todo:
        alive[gid[g]] = True
    core = []
    chunk = len(todo)
    while todo:
        chunk = max(1, min(chunk, len(todo)) // 2) if len(todo) > 1 else 1
        part, rest = todo[:chunk], todo[chunk:]
        trial = alive.copy()
        for g in part:
            trial[gid[g]] = False
        if not feasible(trial):
            alive, todo, chunk = trial, rest, len(rest)
        elif chunk == 1:
            core.append(part[0])
            todo, chunk = rest, len(rest)
    return core


def _lp_time(res):
    """{queued_s, wall_s, cpu_s, nit (, first_s)} of a highs() result (its log's; first_s: the portals' solve of the
    order, program)."""
    out = dict(queued_s=round(res.queued_s, 2), wall_s=round(res.wall_s, 2), cpu_s=round(res.cpu_s, 2), nit=int(res.nit))
    if res.first_s is not None:
        out["first_s"] = round(res.first_s, 2)
    return out


def solve(problem, what="the area"):
    """The Solution of the problem: one linear program. Where it ends without an answer, its elastic program says why
    (NotSolved): the groups it cannot hold, each by its place and its paths, or that the program has an answer HiGHS
    did not reach. A diagnosis: no heights are made of it (#709)."""
    t0 = time.perf_counter()
    if not problem.chains or not sum(len(c["t"]) for c in problem.chains):
        return Solution(np.zeros(0), 0.0, dict(status="Solved", rows=0), np.zeros(0))
    lp = program(problem)
    lay = lp.lay
    rows = int(lp.A.shape[0])
    res = highs(lp)
    if res.status != "Optimal":
        head = "grade3d: %s has no answer: its laws and clearances cannot hold together with the map's joins (%d paths, " \
               "%d rows, HiGHS %s, LP %s" % (what, len(problem.chains), rows, res.status, _lp_time(res))
        gid = _gid(lp)
        if res.ray is not None:
            held = _certificate(lp, res.ray)
            if held:
                raise NotSolved("%s; its certificate's %d groups): %s" % (head, len(held), "; ".join(
                    _named(problem.chains, problem.couplings, problem.why, problem.names, held[:NAMED_MOST]))))
        el, slack = _elastic(lp, gid, list(gid))
        held = [g for g, v in sorted(slack.items(), key=lambda kv: -kv[1]) if v > VIOLATION_M]
        if el.status == "Optimal" and held:
            raise NotSolved("%s; elastic %.3f over %d groups in %.1f s): %s" % (
                head, sum(slack.values()), len(held), el.wall_s, "; ".join(
                    _named(problem.chains, problem.couplings, problem.why, problem.names, held[:NAMED_MOST]))))
        raise NotSolved("grade3d: %s not solved: HiGHS %s (LP %s); its elastic program %s, %.3g over its rows" % (
            what, res.status, _lp_time(res), el.status, sum(slack.values())))
    x = np.asarray(res.x[:lay["N"]], np.float64)
    z = np.asarray(lay["Z"] @ x).ravel()
    diag = dict(status="Solved", rows=rows, unknowns=int(lay["ncol"]), controls=int(lay["N"]),
                samples=int(lay["off"][-1]), objective=float(res.fun), lp=_lp_time(res))
    return Solution(z, time.perf_counter() - t0, diag, x)


def conflict(problem):
    """The contradiction of the problem when it has no answer: an irreducible set of its joins, clearances and laws that
    cannot hold together, each named by its place and its paths; [] when it has an answer. The test and eval side's
    search: it solves the problem many times."""
    if not problem.chains:
        return []
    lp = program(problem)
    if highs(lp).status == "Optimal":
        return []
    return _named(problem.chains, problem.couplings, problem.why, problem.names, _irreducible(lp))


def measure(problem, sol):
    """{earthwork (the cost), moved_mean, moved_p99, moved_max (m off the terrain where that costs), grade_excess_max (the
    curves read every metre), curve_excess_max, drive_excess_max (1 / m of z'' at the breakpoints past the laws),
    join_gap_max (m), grade_gap_max (a road going on into another), clear_short_max (m; every pair of every clearance, not
    the stations the rows hold), clear_short_count (more than 0.05 m), floor_short_max (m under a sample's floor),
    under_short_max (m a road on the ground under another's clearance is under its ground, past FIT_TOL_M: _under)}."""
    chains = problem.chains
    off = np.r_[0, np.cumsum([len(c["t"]) for c in chains])].astype(np.int64)
    coff = np.r_[0, np.cumsum([c["curve"].n_control for c in chains])].astype(np.int64)
    z = sol.z
    moved, gx, cx, dx, work, sunk = [], [0.0], [0.0], [0.0], 0.0, 0.0
    for p, c in enumerate(chains):
        zp = z[off[p]:off[p + 1]]
        w, t = np.asarray(c["w"]), np.asarray(c["t"])
        if (w > 0).any():
            moved.append(np.abs(zp - t)[w > 0])
            work += float((w * np.abs(zp - t)).sum())
        sunk = max(sunk, float(np.max(np.asarray(c["lo"]) - zp, initial=0.0)))
        curve = c["curve"]
        if curve.length <= 0:
            continue
        cp = sol.c[coff[p]:coff[p + 1]]
        s = np.unique(np.r_[np.arange(0.0, curve.length, 1.0), curve.knots])
        g = _curves.basis(curve, s, 1) @ cp
        lim_k, mid, glm = _grade_span(c)
        if len(lim_k):
            # (the grade at a station is between those of the 3 coefficients of its span: its limit the greatest of them)
            j = np.clip(np.searchsorted(curve.knots, s, "right") - 1, 0, curve.n - 1)
            pad = np.r_[lim_k, np.inf, np.inf]
            lim = np.maximum.reduce([pad[np.minimum(j + q, len(pad) - 1)] for q in range(3)])
            lim = np.where(np.isfinite(lim), lim, 0.0)
            gx.append(float(max(0.0, np.max(np.abs(g) - lim, where=lim > 0, initial=0.0))))
        if len(mid):
            gm = _curves.basis(curve, mid, 1) @ cp
            gx.append(float(max(0.0, np.max(np.abs(gm) - glm, initial=0.0))))
        zz = np.abs(_curves.basis(curve, curve.knots, 2) @ cp)
        for key, out in (("curve", cx), ("drive", dx)):
            lim = _bounds(c, curve.knots)[key]
            on = lim > 0
            out.append(float(max(0.0, np.max(zz[on] - lim[on], initial=0.0))))
    moved = np.concatenate(moved) if moved else np.zeros(1)
    gap, ggap, short, n_short, lean_x, room_x = 0.0, 0.0, 0.0, 0, 0.0, 0.0
    for c, (what, _k) in zip(problem.couplings, problem.why):
        pa, ia, pb, ib = c[:4]
        if c[4] == "lean":
            nb = off[pb + 1] - off[pb]
            j = ib % nb
            zb = (1.0 - float(c[6])) * float(z[off[pb] + j]) + float(c[6]) * float(z[off[pb] + min(j + 1, nb - 1)])
            lean_x = max(lean_x, abs(float(z[off[pa] + ia % (off[pa + 1] - off[pa])]) - zb) - float(c[5]))
            continue
        if c[4] == "grade":
            sa, sb = (float(chains[q]["s"][i % len(chains[q]["s"])]) for q, i in ((pa, ia), (pb, ib)))
            ga = float((_curves.basis(chains[pa]["curve"], [sa], 1) @ sol.c[coff[pa]:coff[pa + 1]])[0])
            gb = float((_curves.basis(chains[pb]["curve"], [sb], 1) @ sol.c[coff[pb]:coff[pb + 1]])[0])
            ggap = max(ggap, abs(ga - c[5] * gb))
            continue
        v = float(z[off[pa] + ia % (off[pa + 1] - off[pa])] - z[off[pb] + ib % (off[pb + 1] - off[pb])])
        if c[4] == "eq":
            gap = max(gap, abs(v - c[5]))
        elif c[4] == "within":
            room_x = max(room_x, abs(v) - float(c[5]))
        elif what == "clear":
            sh = max(0.0, c[5] - v)
            short = max(short, sh)
            n_short += sh > 0.05
    under = 0.0
    for p, idx in _under(chains, problem.couplings).items():
        c = chains[p]
        ground_at = _curves.basis(c["curve"], np.asarray(c["s"], np.float64)[idx]) @ np.asarray(c["tau"], np.float64)
        under = max(under, float(np.max(ground_at - _curves.FIT_TOL_M - z[off[p] + idx], initial=0.0)))
    return dict(earthwork=work, moved_mean=float(moved.mean()), moved_p99=float(np.percentile(moved, 99)),
                moved_max=float(moved.max()), grade_excess_max=max(gx), curve_excess_max=max(cx),
                drive_excess_max=max(dx), join_gap_max=gap, grade_gap_max=ggap, clear_short_max=short,
                clear_short_count=n_short, floor_short_max=sunk, lean_excess_max=max(0.0, lean_x),
                under_short_max=under, room_excess_max=max(0.0, room_x))
