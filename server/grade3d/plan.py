"""Step 11 of the 3D solve: roads on the ground pushed aside in plan where the wall between two of them has no room
(#319).

    moves(network, samples, problem, pieces, lids, where) -> [(k, 2)]   per piece (outputs.pieces_on_paths' with
                                                                        their heights): each point's move in plan (m)

The user's rules (CLAUDE.local.md): "the solver takes control of road / rail solutions to make overpass / tunnel / roads
driveable; non overpass tunnel stay at ground level but can be pushed around to solve a junction; and earth conform to
where the solver decides road to go not the other way around".

Two roads on the ground at other levels (more than grading.WALL_CUT_M apart in height) meet at a wall, whose band (the
ground flat at the lower one's level, then its climb to the higher one's: shoulders.wall_band) stands between their
travel lanes (shoulders, #169). With less room than that between the lanes, the wall stood over their lanes alike:
at Popoli the SR17 drops into its cutting 6.2-6.4 m beside the residential road 0260f768, and the trucks on the
primary struck the cutting's face. Here the roads are pushed apart instead, as little as it takes, by one linear
program over their moves square to their lines (a variable per sample of every path within REACH_M of a shortfall):

- a wall stands between two roads that run beside each other: the other's line within BESIDE_SIN of parallel there, and
  not where a clearance holds one over the other (problem's "ge": one crosses the other, the clearance's work);
- each such shortfall (the wall's band less the room between their travel edges, along the ray square to one's line:
  shoulders.contacts) is a row: the two moves apart along the ray make it up at least;
- each road moves as a lane's taper does (earthfast tapers::taper_limits, the two terms of its speed taper): its move's
  slope along it within MUTCD's taper rate at its speed, its bend within 0.5 m/s^2 at that speed;
- a map node moves as one point, every road joined there taking its move at its end (or where it passes) and easing it
  out along itself (the user: a road "can be pushed around to solve a junction"); held where they are: a bridge, a
  tunnel, a track, the stretch the build makes a deck of over a tube (decks.find: a lid), a node any of those meets or
  a path beyond REACH_M meets, and a road's end that meets nothing (the edge of the map as the block reads it);
- the cost is the earth moved: each sample's metres of road times its half width times |move|, at its speed squared
  (laws.REF_KMH's scale, as the earthwork's): the narrower, slower road moves first, the faster least.

No answer (the moves cannot make up a shortfall with what is held) raises solve.NotSolved naming the pairs left short
and what holds them. Heights are not solved again: each sample keeps the height the solve gave it and moves with its
road; the earth follows the road (grading reads the moved line)."""
import numpy as np
import scipy.sparse as sp
from scipy.spatial import cKDTree

import fast
import gradeshapes as _gsh
from . import laws as _laws, outputs, problem as _problem, shoulders

TOL_M = 0.01                # m of shortfall that is none
REACH_M = 400.0             # m round a shortfall the roads that may move lie within (speed_taper_m's longest taper)
BESIDE_SIN = _problem.MIN_SIN   # the sine of the angle two roads beside each other run at, at most (a crossing beyond)
SLACK_COST = 1.0e6          # (no answer's diagnosis: a metre left short costs this many times the dearest metre moved)


def taper_limits(kmh):
    """(slope, bend (1/m)) a road at kmh moves aside with at most (earthfast tapers::taper_limits)."""
    fast.require(685, "taper_limits")
    return fast._ef.taper_limits(float(kmh))


def _stacked(problem, samples):
    """{(path a, its sample, path b)}: the samples a clearance holds over or under the other path (problem's "ge")."""
    out = set()
    for pa, ia, pb, ib, kind, *_r in problem.couplings:
        if kind == "ge":
            out.add((pa, ia % (samples.of(pa).stop - samples.of(pa).start), pb))
            out.add((pb, ib % (samples.of(pb).stop - samples.of(pb).start), pa))
    return out


def _sign(pieces, off):
    """(P,) +1 where a piece runs along its path, -1 against it."""
    out = np.ones(int(off[-1]))
    for n, pc in enumerate(pieces):
        s = np.asarray(pc[4], np.float64)
        if len(s) >= 2 and s[-1] < s[0]:
            out[off[n]:off[n + 1]] = -1.0
    return out


def shortfalls(samples, problem, c, lids_p):
    """[(point k, side (+1 its piece's left, -1 its right), the other's segment's points a, b, t along it, shortfall
    (m))]: where two roads on the ground beside each other at other levels have less room than the wall's band
    between their travel lanes (contacts c)."""
    stacked = _stacked(problem, samples)
    cos_beside = float(np.sqrt(1.0 - BESIDE_SIN ** 2))
    out = []
    for col, side in ((0, 1.0), (1, -1.0)):
        h = c.sides[col]
        short = c.wall - h.gap
        m = h.walled & (short > TOL_M) & ~lids_p[h.k] & ~(lids_p[h.a] | lids_p[h.b])
        m &= np.abs((c.N[h.k] * c.N[h.a]).sum(1)) >= cos_beside
        for n in np.flatnonzero(m):
            k = int(h.k[n])
            pa, pb = int(c.PA[k]), int(c.PA[h.a[n]])
            ss = samples.s[samples.of(pa)]
            ia = int(np.clip(np.searchsorted(ss, c.S[k]), 0, len(ss) - 1))
            if (pa, ia, pb) in stacked or (pa, max(ia - 1, 0), pb) in stacked:
                continue
            out.append((k, side, int(h.a[n]), int(h.b[n]), float(h.t[n]), float(short[n])))
    return out


def nodes(samples):
    """[[(path, sample)]]: the map nodes of the paths, each the (path, sample) pairs the samples' joins tie together."""
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for pa, ia, pb, ib in samples.joins:
        a = (pa, ia % (samples.of(pa).stop - samples.of(pa).start))
        b = (pb, ib % (samples.of(pb).stop - samples.of(pb).start))
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    groups = {}
    for x in list(parent):
        groups.setdefault(find(x), []).append(x)
    return [sorted(g) for g in groups.values()]


class _Program:
    """The linear program's rows as they are added: ub (<=) and eq, over columns p (n), q (n) (the moves d = p - q)
    and the free nodes' (vx, vy)."""

    def __init__(self, n):
        self.n = n
        self.ub = ([], [], [], [])
        self.eq = ([], [], [], [])

    def le(self, terms, b):
        """sum(w d_j) <= b over [(j, w)]."""
        r, cc, v, bb = self.ub
        row = len(bb)
        for j, w in terms:
            r.extend((row, row))
            cc.extend((j, self.n + j))
            v.extend((w, -w))
        bb.append(b)
        return row

    def node(self, j, g, nrm):
        """d_j = the node g's move along nrm (its path's left there)."""
        r, cc, v, bb = self.eq
        row = len(bb)
        r.extend((row,) * 4)
        cc.extend((j, self.n + j, 2 * self.n + 2 * g, 2 * self.n + 2 * g + 1))
        v.extend((1.0, -1.0, -float(nrm[0]), -float(nrm[1])))
        bb.append(0.0)

    def matrices(self, N):
        r, cc, v, bb = self.ub
        A = sp.csr_matrix((v, (r, cc)), shape=(len(bb), N))
        r, cc, v, be = self.eq
        E = sp.csr_matrix((v, (r, cc)), shape=(len(be), N)) if be else None
        return A, np.asarray(bb, np.float64), E, (np.asarray(be, np.float64) if be else None)


def moves(network, samples, problem, pieces, lids=None, where=None):
    """[(k, 2) move (m, frame)] per piece of pieces [(member, xy (k, 2), z (k,), path, s (k,))] (the module's rule;
    lids as shoulders.edges'). Raises solve.NotSolved where it has no answer."""
    from .solve import NotSolved, highs
    out = [np.zeros((len(xy), 2)) for _i, xy, _z, _p, _s in pieces]
    if not pieces:
        return out
    lids_p = (np.concatenate([np.asarray(v, bool) for v in lids]) if lids is not None
              else np.zeros(sum(len(pc[1]) for pc in pieces), bool))
    c = shoulders.contacts(network, pieces, lids)
    rows = shortfalls(samples, problem, c, lids_p)
    if not rows:
        return out
    sign = _sign(pieces, c.off)
    mem = network.members

    # the paths that may move: those with a sample within REACH_M of a shortfall
    at = np.array([c.P[k] for k, *_r in rows])
    near = cKDTree(at).query_ball_point(samples.xy, REACH_M, return_length=True) > 0
    paths = sorted({int(p) for p in np.searchsorted(samples.off, np.flatnonzero(near), side="right") - 1})
    base, flat = {}, []
    for p in paths:
        sl = samples.of(p)
        base[p] = len(flat)
        flat.extend(range(sl.start, sl.stop))
    fj = np.asarray(flat, np.int64)
    n = len(fj)
    kind = np.array([mem[int(m)].kind for m in samples.member[fj]])
    kmh = np.array([float(_gsh.speed(mem[int(m)])) for m in samples.member[fj]])
    half = np.array([float(mem[int(m)].half) for m in samples.member[fj]])
    nrm = np.zeros((n, 2))          # (each path's own left at its samples, as problem.tangent)
    span = np.zeros(n)
    held = kind != "ground"
    for p in paths:
        sl = samples.of(p)
        xy, s, b0 = samples.xy[sl], samples.s[sl], base[p]
        if len(xy) >= 2:
            d = np.gradient(xy, axis=0)
            L = np.hypot(d[:, 0], d[:, 1])
            t = d / np.where(L > 0, L, 1.0)[:, None]
            nrm[b0:b0 + len(xy)] = np.stack([-t[:, 1], t[:, 0]], axis=1)
            ds = np.diff(s)
            span[b0:b0 + len(s)] = np.r_[ds, 0.0] / 2 + np.r_[0.0, ds] / 2
        on = np.flatnonzero(c.PA == p)
        if lids_p[on].any():            # (a lid: the samples it reaches, between and beside its points)
            o = on[np.argsort(c.S[on])]
            held[b0:b0 + len(s)] |= np.interp(s, c.S[o], lids_p[o].astype(float)) > 0.0
    # the nodes: one move each where every path it ties may move and none is held there, else held; a path's end that
    # meets nothing held
    tied = set()
    free = []
    for g in nodes(samples):
        tied.update(g)
        if all(p in base for p, _i in g) and not any(held[base[p] + i] for p, i in g):
            free.append(g)
        else:
            for p, i in g:
                if p in base:
                    held[base[p] + i] = True
    for p in paths:
        last = samples.of(p).stop - samples.of(p).start - 1
        for i in (0, last):
            if (p, i) not in tied:
                held[base[p] + i] = True

    N = 2 * n + 2 * len(free)
    prog = _Program(n)
    lim = {}

    def limits(v):
        if v not in lim:
            lim[v] = taper_limits(v)
        return lim[v]
    for p in paths:                     # the taper: each path's move's slope and bend
        s, b0 = samples.s[samples.of(p)], base[p]
        for i in range(len(s) - 1):
            h = float(s[i + 1] - s[i])
            if h > 0:
                rate = limits(max(kmh[b0 + i], kmh[b0 + i + 1]))[0] * h
                prog.le([(b0 + i + 1, 1.0), (b0 + i, -1.0)], rate)
                prog.le([(b0 + i + 1, -1.0), (b0 + i, 1.0)], rate)
        for i in range(1, len(s) - 1):
            h0, h1 = float(s[i] - s[i - 1]), float(s[i + 1] - s[i])
            if h0 > 0 and h1 > 0:
                bend = limits(max(kmh[b0 + i - 1:b0 + i + 2]))[1] * (h0 + h1) / 2
                w = [(b0 + i + 1, 1.0 / h1), (b0 + i, -1.0 / h1 - 1.0 / h0), (b0 + i - 1, 1.0 / h0)]
                prog.le(w, bend)
                prog.le([(j, -v) for j, v in w], bend)
    for g, members in enumerate(free):  # a free node: each path's move there its move along that path's left
        for p, i in members:
            prog.node(base[p] + i, g, nrm[base[p] + i])

    def at_s(k):
        """[(column, weight)] of the move of path PA[k] at point k's arc length (its two samples round it)."""
        p = int(c.PA[k])
        s = samples.s[samples.of(p)]
        if len(s) < 2:
            return [(base[p], 1.0)]
        x = float(c.S[k])
        i = int(np.clip(np.searchsorted(s, x) - 1, 0, len(s) - 2))
        t = float(np.clip((x - s[i]) / max(float(s[i + 1] - s[i]), 1e-9), 0.0, 1.0))
        return [(base[p] + i, 1.0 - t), (base[p] + i + 1, t)]
    short_rows = []
    for k, side, a, b, t, short in rows:   # each shortfall: the two moves apart along the ray make it up
        ray = side * c.N[k]
        wa = float(sign[k] * (c.N[k] @ ray))
        wb = float(sign[a] * (c.N[a] @ ray))
        terms = [(j, wa * w) for j, w in at_s(k)] + [(j, -wb * w) for j, w in at_s(a if t <= 0.5 else b)]
        short_rows.append(prog.le(terms, -short))
    A, b_ub, E, b_eq = prog.matrices(N)
    cost = np.maximum(span, 1e-3) * half * (kmh / _laws.REF_KMH) ** 2
    cvec = np.r_[cost, cost, np.zeros(N - 2 * n)]
    bounds = [(0.0, 0.0) if h else (0.0, None) for h in held] * 2 + [(None, None)] * (N - 2 * n)
    res = highs(cvec, A_ub=A, b_ub=b_ub, A_eq=E, b_eq=b_eq, bounds=bounds)
    if res.status != 0:
        raise NotSolved(_no_answer(network, c, rows, short_rows, A, b_ub, E, b_eq, cvec, bounds, kind[held], where,
                                   res.message))
    d = res.x[:n] - res.x[n:2 * n]
    node_move = {}
    for g, members in enumerate(free):
        v = res.x[2 * n + 2 * g:2 * n + 2 * g + 2]
        for p, i in members:
            node_move[(p, float(samples.s[samples.of(p)][i]))] = v

    # each piece's points: its path's move at their arc lengths along the piece's own left, a free node's own move
    for m_, (_i, _xy, _z, p, s) in enumerate(pieces):
        if p not in base:
            continue
        ss = samples.s[samples.of(p)]
        s = np.asarray(s, np.float64)
        a0, a1 = c.off[m_], c.off[m_ + 1]
        dd = np.interp(s, ss, d[base[p]:base[p] + len(ss)])
        mv = c.N[a0:a1] * (dd * sign[a0:a1])[:, None]
        for q in (0, len(s) - 1):           # (a piece's ends: where a node is)
            v = node_move.get((p, float(s[q])))
            if v is not None:
                mv[q] = v
        mv[np.abs(mv) < 1e-9] = 0.0
        out[m_] = mv
    return out


def _no_answer(network, c, rows, short_rows, A, b_ub, E, b_eq, cvec, bounds, held_kinds, where, why):
    """What NotSolved says where the moves cannot make up the shortfalls: the program solved again with each
    shortfall's row let go at SLACK_COST a metre, the pairs it still leaves short (the rows that bind), and what is
    held in its reach."""
    from .solve import highs
    S = len(short_rows)
    slack = sp.csr_matrix((-np.ones(S), (short_rows, np.arange(S))), shape=(A.shape[0], S))
    A2 = sp.hstack([A, slack]).tocsr()
    E2 = sp.hstack([E, sp.csr_matrix((E.shape[0], S))]).tocsr() if E is not None else None
    c2 = np.r_[cvec, np.full(S, SLACK_COST * max(float(cvec.max()), 1.0))]
    got = highs(c2, A_ub=A2, b_ub=b_ub, A_eq=E2, b_eq=b_eq, bounds=list(bounds) + [(0.0, None)] * S)
    left = []
    if got.status == 0:
        for r, (k, _side, a, _b, _t, short) in zip(got.x[len(cvec):], rows):
            if r > TOL_M:
                left.append((float(r), short, k, a))
    left.sort(key=lambda x: -x[0])
    said = ["%s and %s at (%.1f, %.1f): %.2f m of %.2f m left short" % (
        _road(network, int(c.M[k])), _road(network, int(c.M[a])), c.P[k][0], c.P[k][1], r, short)
        for r, short, k, a in left[:3]]
    held = ", ".join(sorted(set(held_kinds.tolist()) | {"the nodes they meet"})) if len(held_kinds) else "nothing"
    return "%s: no move of its roads aside in plan gives the wall its room (#319): %s; held in their reach: %s (%s)" % (
        where or "a 3D block", "; ".join(said) or "its taper limits alone", held, why)


def _road(network, i):
    """A member's road as a contradiction names it: its key's way, kind and class."""
    m = network.members[int(i)]
    return "%s %s %s" % (outputs.fid_of(m), m.kind, m.cls)
