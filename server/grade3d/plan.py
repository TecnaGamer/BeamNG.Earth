"""Step 11 of the 3D solve: roads on the ground pushed aside in plan where the wall between two of them has no room
(#319).

    laws(network, samples, problem) -> int              the room's one program (before the heights): its moves kept
                                                        on the problem, its room laws added to problem's couplings
    moves(network, samples, problem, pieces) -> [(k, 2)]    per piece (outputs.pieces_on_paths'): each point's move in
                                                        plan (m), laws' moves

The user's rules (CLAUDE.local.md): "the solver takes control of road / rail solutions to make overpass / tunnel / roads
driveable; non overpass tunnel stay at ground level but can be pushed around to solve a junction; and earth conform to
where the solver decides road to go not the other way around".

Two roads on the ground at other levels (more than grading.WALL_CUT_M apart in height) meet at a wall, whose band (the
ground flat at the lower one's level, then its climb to the higher one's: shoulders.wall_band) stands between their
travel lanes (shoulders, #169). With less room than that between the lanes, the wall stood over their lanes alike:
at Popoli the SR17 drops into its cutting 6.2-6.4 m beside the residential road 0260f768, and the trucks on the
primary struck the cutting's face. Room for the wall is a law of the height program: two roads on the ground beside
each other either stand within grading.WALL_CUT_M of each other or have the wall's room in plan. The room plan can give
does not depend on the heights, so it is decided once, before them, by one linear program over the roads' moves square
to their lines (a variable per sample of every path within REACH_M of a shortfall; the coordinator's ruling on #764):

- a wall stands between two roads that run beside each other: the other's line within BESIDE_SIN of parallel there, and
  not where a clearance holds one over the other (problem's "ge": one crosses the other, the clearance's work);
- each such shortfall (the wall's band less the room between their travel edges, along the ray square to one's line:
  shoulders.contacts) is a row: the two moves apart along the ray make it up at least;
- each road moves as a lane's taper does (earthfast tapers::taper_limits, the two terms of its speed taper): its move's
  slope along it within MUTCD's taper rate at its speed, its bend within 0.5 m/s^2 at that speed;
- a map node moves as one point, every road joined there taking its move at its end (or where it passes) and easing it
  out along itself (the user: a road "can be pushed around to solve a junction"); held where they are: a bridge, a
  tunnel, a track, a node any of those meets or a path beyond REACH_M meets, and a road's end that meets nothing (the
  edge of the map as the block reads it). A deck over a tube the heights make (decks.find, a lid) is not held, before
  the heights or after them: it moves with its road, its ends found on the moved line within region.DECK_ON_LINE_M;
- the pairs are every two roads on the ground beside each other short of the wall's room, whatever their heights, and
  each pair of paths is asked alone (laws) how much room the moves can give it (the most room in all); the earth moved
  counts only between equal answers: each sample's metres of road times its half width times |move|, at its speed
  squared (laws.REF_KMH's scale, as the earthwork's): the narrower, slower road moves first, the faster least.

A pair no move gives its room even alone (short by more than TOL_M) gets the room's law in the height program: the two
within grading.WALL_CUT_M of each other there (couplings "within": no wall stands between them, the earth between is a
slope). A pair the moves can give its room may stand at any heights. Where the heights cannot keep a short pair within
WALL_CUT_M (their own laws: a link that cannot climb its grade inside its gore), the height solve has no answer and its
NotSolved names the room's law and what it contradicts. After the heights (moves, step 11) the same program over the
pairs the heights stand apart gives each its room at the least earth moved, under the same rows, held samples,
approaches and tolerance: it has no answer only where two such pairs compete for the same moves, and its NotSolved
names them (the coordinator's ruling on #764). Each sample keeps the height the solve gave it and moves with its road;
the earth follows the road (grading reads the moved line)."""
import itertools

import numpy as np
import scipy.sparse as sp
from scipy.spatial import cKDTree

import fast
import gradeshapes as _gsh
from . import laws as _laws, outputs, problem as _problem, shoulders

TOL_M = 0.01                # m of shortfall that is none
TIE = 1.0e-4                # (laws: the moves' cost against a metre of room, between equal answers)
REACH_M = 400.0             # m round a shortfall the roads that may move lie within (speed_taper_m's longest taper)
BESIDE_SIN = _problem.MIN_SIN   # the sine of the angle two roads beside each other run at, at most (a crossing beyond)
SLACK_COST = 1.0e6          # (no answer's diagnosis: a metre left short costs this many times the dearest metre moved)


def taper_limits(kmh):
    """(slope, bend (1/m)) a road at kmh moves aside with at most (earthfast tapers::taper_limits)."""
    fast.require(687, "taper_limits")
    return fast._ef.taper_limits(float(kmh))


def _stacked(problem, samples):
    """{(path a, its sample, path b)}: the samples a clearance holds over or under the other path (problem's "clear")."""
    out = set()
    for cp, (what, _k) in zip(problem.couplings, problem.why):
        if what == "clear":
            pa, ia, pb, ib = cp[:4]
            out.add((pa, ia % (samples.of(pa).stop - samples.of(pa).start), pb))
            out.add((pb, ib % (samples.of(pb).stop - samples.of(pb).start), pa))
    return out


def approaches(network, samples, problem, z=None):
    """[(upper path, lower path, s_a, s_b, crossing sample)]: each crossing's approach (decks' doc, #319): of two roads
    crossing at levels (problem's "clear" couplings, the upper the higher path, a road on the ground), the stretch of
    the upper's path the pair's shortfalls (shortfalls: both on the ground beside each other, the wall's room short
    between their lanes; at the heights z those at other levels, without z any) run on over unbroken from the samples
    the clearance holds, sample after sample on the upper's path; its ends the samples next past them, where the
    room's rule is met again. The lower road: its path and the paths it goes on in where it ends (the map's joins at
    its path's ends: Marseille by the Vieux-Port, the service road out of its tube under the trunk, ending at a node of
    the street the trunk then runs beside, a clearance over the one and a shortfall beside the other), and the paths on
    one pavement with it (#691, one surface there: Marseille's trunk_link 4b64606a over af944fc4's tube, beside the
    trunk_link 8628106f that shares af944fc4's pavement past its own portal). One entry per lower path the stretch is
    measured against. None where no shortfall of the pair touches the clearance."""
    kept = problem.__dict__.setdefault("plan_approaches", [])
    for k_net, k_sm, k_z, k_copy, got in kept:      # (decks.find, ceilings and moves ask the same crossings of one solve)
        if k_net is network and k_sm is samples and (k_z is z or (z is not None and k_z is not None and np.array_equal(
                k_copy, z, equal_nan=True))):
            return got
    got = _approaches(network, samples, problem, z)
    kept.append((network, samples, z, None if z is None else np.array(z, np.float64), got))
    return got


def _plain_contacts(network, samples, problem):
    """(pieces, contacts) of the paths at height 0 (no solve's heights), None where there are no pieces: kept on the
    problem for approaches (without z) and reach, which ask the same."""
    got = getattr(problem, "plan_plain", None)
    if got is None or got[0] is not network or got[1] is not samples:
        pcs = outputs.pieces_on_paths(network, samples, np.zeros(len(samples)))
        got = (network, samples, (pcs, shoulders.contacts(network, pcs, None)) if pcs else None)
        problem.plan_plain = got
    return got[2]


def _approaches(network, samples, problem, z):
    if z is None:
        plain = _plain_contacts(network, samples, problem)
        if plain is None:
            return []
        c = plain[1]
    else:
        pcs = outputs.pieces_on_paths(network, samples, z)
        if not pcs:
            return []
        c = shoulders.contacts(network, pcs, None)
    rows = shortfalls(samples, problem, c, np.zeros(len(c.P), bool), walled=z is not None)
    if not rows:
        return []
    clear = {}                      # (upper path, lower path) -> {upper sample: the crossing's sample there}
    for cp, (what, _k) in zip(problem.couplings, problem.why):
        if what == "clear" and cp[0] != cp[2]:
            pu, iu, pl = cp[0], cp[1] % (samples.of(cp[0]).stop - samples.of(cp[0]).start), cp[2]
            if network.members[int(samples.member[samples.of(pu).start + iu])].kind in UPPER_KINDS:
                clear.setdefault((pu, pl), set()).add(iu)
    def end(p, i):
        n = samples.of(p).stop - samples.of(p).start
        return i % n in (0, n - 1)
    tied = {}                       # path -> the paths it goes on in at its ends
    for pa, ia, pb, ib in samples.joins:
        if pa != pb:
            if end(pa, ia):
                tied.setdefault(pa, set()).add(pb)
            if end(pb, ib):
                tied.setdefault(pb, set()).add(pa)
    for cp, (what, _k) in zip(problem.couplings, problem.why):     # (one pavement, #691: the two one surface there)
        if cp[4] == "lean" and cp[0] != cp[2]:
            tied.setdefault(cp[0], set()).add(cp[2])
            tied.setdefault(cp[2], set()).add(cp[0])
    uppers = {pu for pu, _pl in clear}
    on = {}                         # (upper path, other path) -> {upper sample the pair is short at}
    for k, _side, a, b, t, _short in rows:
        pk, po = int(c.PA[k]), int(c.PA[a])
        for (pu, pl), s_at in (((pk, po), float(c.S[k])), ((po, pk), float(c.S[a] + (c.S[b] - c.S[a]) * t))):
            if pu in uppers:
                ss = samples.s[samples.of(pu)]
                i = int(np.clip(np.searchsorted(ss, s_at), 0, len(ss) - 1))
                on.setdefault((pu, pl), set()).update({max(i - 1, 0), i})
    out = []
    for (pu, pl), held in sorted(clear.items()):
        lower = sorted(({pl} | tied.get(pl, set())) - {pu})
        short = set().union(*(on.get((pu, p), set()) for p in lower))
        ss = samples.s[samples.of(pu)]
        idx = np.array(sorted(held))
        close = np.logical_or.reduce([_close(network, samples, pu, p, c.wall) for p in lower])
        for run in np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1):    # (each crossing of the two: its own)
            ends = []
            for step, edge in ((-1, int(run[0])), (1, int(run[-1]))):
                j, last = edge, edge
                while 0 <= j + step < len(ss) and (j + step in short or close[j + step]):
                    j += step
                    if j in short:
                        last = j
                ends.append(int(np.clip(last + step, 0, len(ss) - 1)) if last != edge or edge + step in short
                            else edge)
            if ends[0] < int(run[0]) or ends[1] > int(run[-1]):
                out.extend((pu, p, float(ss[ends[0]]), float(ss[ends[1]]), int(run[len(run) // 2])) for p in lower)
    return out


def _close(network, samples, pu, pl, band):
    """(n,) bool per sample of path pu: its travel lanes within band of path pl's (to pl's nearest point): the two
    still touching between a crossing's clearance and the shortfalls beside it (approaches)."""
    xu, xl = samples.xy[samples.of(pu)], samples.xy[samples.of(pl)]
    if len(xl) < 2:
        return np.zeros(len(xu), bool)
    lane = np.array([float(m.lane if m.lane is not None else m.half) for m in network.members])
    lu = lane[samples.member[samples.of(pu)]]
    ll = lane[samples.member[samples.of(pl)]]
    d = np.diff(xl, axis=0)
    L2 = np.maximum((d * d).sum(1), 1e-12)
    # (each sample's nearest segment of pl, the first of the least distance: asked only of the segments that can be
    # nearest, those whose middle is within the nearest point's distance and half the longest segment)
    ub = cKDTree(xl).query(xu)[0]
    hits = cKDTree((xl[:-1] + xl[1:]) / 2).query_ball_point(xu, ub + np.sqrt(L2.max()) / 2 + 1e-6)
    n = np.fromiter(map(len, hits), np.int64, len(hits))
    r = np.repeat(np.arange(len(xu)), n)
    j = np.fromiter(itertools.chain.from_iterable(hits), np.int64, int(n.sum()))
    t = np.clip(((xu[r] - xl[j]) * d[j]).sum(1) / L2[j], 0.0, 1.0)
    dist = np.hypot(*(xl[j] + t[:, None] * d[j] - xu[r]).T)
    start = np.r_[0, np.cumsum(n)[:-1]]
    least = np.minimum.reduceat(dist, start)
    first = np.flatnonzero(dist == least[r])
    first = first[np.r_[True, r[first][1:] != r[first][:-1]]]     # (r rises, j rises within it: argmin's first)
    k, t, dist = j[first], t[first], dist[first]
    return dist - lu - (ll[k] + (ll[k + 1] - ll[k]) * t) < band


UPPER_KINDS = ("ground",)       # (decks.UPPER: the upper road a crossing's approach makes a deck of)


def shortfalls(samples, problem, c, lids_p, walled=True, runs=()):
    """[(point k, side (+1 its piece's left, -1 its right), the other's segment's points a, b, t along it, shortfall
    (m))]: where two roads on the ground beside each other have less room than the wall's band between their travel
    lanes (contacts c): those at other levels (walled), or any (not walled: laws, before the heights). Not on a
    crossing's approach (runs: decks.approaches', the crossing's structure: the upper road a deck there)."""
    stacked = _stacked(problem, samples)
    on_run = {}
    for pu, pl, sa, sb, *_r in runs:
        on_run.setdefault((pu, pl), []).append((sa, sb))

    def approach(p, s, other):
        return any(a - 1e-6 <= s <= b + 1e-6 for a, b in on_run.get((p, other), ()))
    cos_beside = float(np.sqrt(1.0 - BESIDE_SIN ** 2))
    out = []
    for col, side in ((0, 1.0), (1, -1.0)):
        h = c.sides[col]
        short = c.wall - h.gap
        m = (h.walled if walled else h.ground) & (short > TOL_M) & ~lids_p[h.k] & ~(lids_p[h.a] | lids_p[h.b])
        m &= np.abs((c.N[h.k] * c.N[h.a]).sum(1)) >= cos_beside
        for n in np.flatnonzero(m):
            k = int(h.k[n])
            pa, pb = int(c.PA[k]), int(c.PA[h.a[n]])
            ss = samples.s[samples.of(pa)]
            ia = int(np.clip(np.searchsorted(ss, c.S[k]), 0, len(ss) - 1))
            if (pa, ia, pb) in stacked or (pa, max(ia - 1, 0), pb) in stacked:
                continue
            if approach(pa, float(c.S[k]), pb) or approach(pb, float(c.S[h.a[n]]), pa) or                     approach(pb, float(c.S[h.b[n]]), pa):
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
    """The moves of the paths within REACH_M of the points at (reach) as one linear program (the module's laws): columns
    p, q (n each: each sample's move d = p - q, + to its path's left), (vx, vy) per free node, then extra (the caller's);
    rows <= (taper, the shortfalls) and = (the nodes)."""

    def __init__(self, network, samples, c, at, extra=0):
        mem = network.members
        self.c, self.samples = c, samples
        self.sign = _sign_of(c)
        near = cKDTree(at).query_ball_point(samples.xy, REACH_M, return_length=True) > 0
        self.paths = sorted({int(p) for p in np.searchsorted(samples.off, np.flatnonzero(near), side="right") - 1})
        self.base, flat = {}, []
        for p in self.paths:
            sl = samples.of(p)
            self.base[p] = len(flat)
            flat.extend(range(sl.start, sl.stop))
        fj = np.asarray(flat, np.int64)
        n = self.n = len(fj)
        self.kind = np.array([mem[int(m)].kind for m in samples.member[fj]])
        kmh = np.array([float(_gsh.speed(mem[int(m)])) for m in samples.member[fj]])
        half = np.array([float(mem[int(m)].half) for m in samples.member[fj]])
        nrm = np.zeros((n, 2))          # (each path's own left at its samples, as problem.tangent)
        span = np.zeros(n)
        held = self.kind != "ground"
        for p in self.paths:
            sl = samples.of(p)
            xy, s, b0 = samples.xy[sl], samples.s[sl], self.base[p]
            if len(xy) >= 2:
                d = np.gradient(xy, axis=0)
                L = np.hypot(d[:, 0], d[:, 1])
                t = d / np.where(L > 0, L, 1.0)[:, None]
                nrm[b0:b0 + len(xy)] = np.stack([-t[:, 1], t[:, 0]], axis=1)
                ds = np.diff(s)
                span[b0:b0 + len(s)] = np.r_[ds, 0.0] / 2 + np.r_[0.0, ds] / 2
        # (the nodes: one move each where every path it ties may move and none is held there, else held; a path's end
        # that meets nothing held)
        tied, self.free = set(), []
        for g in nodes(samples):
            tied.update(g)
            if all(p in self.base for p, _i in g) and not any(held[self.base[p] + i] for p, i in g):
                self.free.append(g)
            else:
                for p, i in g:
                    if p in self.base:
                        held[self.base[p] + i] = True
        for p in self.paths:
            last = samples.of(p).stop - samples.of(p).start - 1
            for i in (0, last):
                if (p, i) not in tied:
                    held[self.base[p] + i] = True
        self.held = held
        self.X = 2 * n + 2 * len(self.free)         # (the first extra column)
        self.N = self.X + extra
        self.ub = ([], [], [], [])
        self.eq = ([], [], [], [])
        self.frozen = (0, 0, sp.csr_matrix((0, self.N)))     # (freeze's)
        self.cost = np.maximum(span, 1e-3) * half * (kmh / _laws.REF_KMH) ** 2
        lim = {}

        def limits(v):
            if v not in lim:
                lim[v] = taper_limits(v)
            return lim[v]
        for p in self.paths:                # the taper: each path's move's slope and bend
            s, b0 = samples.s[samples.of(p)], self.base[p]
            for i in range(len(s) - 1):
                h = float(s[i + 1] - s[i])
                if h > 0:
                    rate = limits(max(kmh[b0 + i], kmh[b0 + i + 1]))[0] * h
                    self.le([(b0 + i + 1, 1.0), (b0 + i, -1.0)], rate)
                    self.le([(b0 + i + 1, -1.0), (b0 + i, 1.0)], rate)
            for i in range(1, len(s) - 1):
                h0, h1 = float(s[i] - s[i - 1]), float(s[i + 1] - s[i])
                if h0 > 0 and h1 > 0:
                    bend = limits(max(kmh[b0 + i - 1:b0 + i + 2]))[1] * (h0 + h1) / 2
                    w = [(b0 + i + 1, 1.0 / h1), (b0 + i, -1.0 / h1 - 1.0 / h0), (b0 + i - 1, 1.0 / h0)]
                    self.le(w, bend)
                    self.le([(j, -v) for j, v in w], bend)
        for g, members in enumerate(self.free):    # a free node: each path's move there the node's along its left
            for p, i in members:
                j = self.base[p] + i
                r, cc, v, bb = self.eq
                row = len(bb)
                r.extend((row,) * 4)
                cc.extend((j, n + j, 2 * n + 2 * g, 2 * n + 2 * g + 1))
                v.extend((1.0, -1.0, -float(nrm[j, 0]), -float(nrm[j, 1])))
                bb.append(0.0)

    def le(self, terms, b, extra=()):
        """sum(w d_j) (+ sum(w x_col) over extra [(column, w)]) <= b, over terms [(j, w)]: a row's index."""
        r, cc, v, bb = self.ub
        row = len(bb)
        for j, w in terms:
            r.extend((row, row))
            cc.extend((j, self.n + j))
            v.extend((w, -w))
        for j, w in extra:
            r.append(row)
            cc.append(j)
            v.append(w)
        bb.append(b)
        return row

    def at_s(self, k):
        """[(column, weight)] of the move of path PA[k] at point k's arc length (its two samples round it)."""
        c, samples = self.c, self.samples
        p = int(c.PA[k])
        s = samples.s[samples.of(p)]
        if len(s) < 2:
            return [(self.base[p], 1.0)]
        x = float(c.S[k])
        i = int(np.clip(np.searchsorted(s, x) - 1, 0, len(s) - 2))
        t = float(np.clip((x - s[i]) / max(float(s[i + 1] - s[i]), 1e-9), 0.0, 1.0))
        return [(self.base[p] + i, 1.0 - t), (self.base[p] + i + 1, t)]

    def apart(self, row):
        """[(j, w)]: minus the two moves apart along a shortfall's ray (row: shortfalls'), so that apart <= -short
        makes it up."""
        k, side, a, b, t, _short = row
        c = self.c
        ray = side * c.N[k]
        wa = float(self.sign[k] * (c.N[k] @ ray))
        wb = float(self.sign[a] * (c.N[a] @ ray))
        return [(j, wa * w) for j, w in self.at_s(k)] + [(j, -wb * w) for j, w in self.at_s(a if t <= 0.5 else b)]

    def freeze(self):
        """Builds the <= rows so far once, for a program solved round after round with a few rows more each (laws'):
        solve builds only the rows added since. The rows past them are the ones a round may take back."""
        r, cc, v, bb = self.ub
        self.frozen = (len(r), len(bb), sp.csr_matrix((v, (r, cc)), shape=(len(bb), self.N)))

    def solve(self, cvec, bounds):
        from .solve import highs, lp_of
        r, cc, v, bb = self.ub
        n0, m0, A0 = self.frozen
        A1 = sp.csr_matrix((v[n0:], (np.asarray(r[n0:], np.int64) - m0, cc[n0:])), shape=(len(bb) - m0, self.N))
        A = sp.vstack([A0, A1], format="csr")
        r, cc, v, be = self.eq
        E = sp.csr_matrix((v, (r, cc)), shape=(len(be), self.N)) if be else None
        self.A, self.b_ub, self.E, self.b_eq = A, np.asarray(bb, np.float64), E, (np.asarray(be) if be else None)
        return highs(lp_of(cvec, A_ub=A, b_ub=self.b_ub, A_eq=E, b_eq=self.b_eq, bounds=bounds))

    def bounds(self):
        return [(0.0, 0.0) if h else (0.0, None) for h in self.held] * 2 + [(None, None)] * (self.X - 2 * self.n)


def _sign_of(c):
    """(P,) +1 where a contacts' point's piece runs along its path, -1 against it (its arc lengths fall)."""
    out = np.ones(len(c.S))
    for n in range(len(c.off) - 1):
        a, b = int(c.off[n]), int(c.off[n + 1])
        if b - a >= 2 and c.S[b - 1] < c.S[a]:
            out[a:b] = -1.0
    return out


def laws(network, samples, problem):
    """The room's law, before the heights (region step 6): of every two roads on the ground beside each other short of
    the wall's room, whatever their heights (shortfalls, walled=False), each pair of paths is asked alone whether a move
    aside in plan gives it that room: the module's one program over every shortfall's reach (moves' own), its room rows
    those of pairs that share no path, round after round (pairs that share no path do not compete: the coordinator's
    ruling on #764), the most room in all, the earth moved only between equal answers. Holds what the heights cannot change (_Program's held: a bridge, a tunnel,
    a track, the nodes those meet, a road's end that meets nothing). Where no move gives a pair its room even alone (short
    by more than TOL_M), the height program gets the room's law there: the two within grading.WALL_CUT_M of each other
    (couplings "within", why ("room", (path a, path b))): one level, the earth between them a slope, no wall. Asked
    alone, not with every other pair: a program over all of them gives the room to some at the cost of others, and gave
    Marseille's trunk_link climbing over a tube beside the road it merges into one level 6 m from its 5.05 m clearance,
    no answer (the coordinator's ruling on #764). The moves are not the build's (they move every close pair, at any
    heights): moves runs the program after the heights over the pairs they split. Kept on the problem for moves:
    plan_reach (the shortfalls' points) and plan_short ({(path, sample, other path)} of the pairs left short); and
    plan_cost (s, the pairs' programs' time). The number of "within" couplings added."""
    import time
    import grading
    from .solve import NotSolved
    problem.plan_reach, problem.plan_short, problem.plan_cost = np.zeros((0, 2)), set(), 0.0
    plain = _plain_contacts(network, samples, problem)
    if plain is None:
        return 0
    c = plain[1]
    rows = shortfalls(samples, problem, c, np.zeros(len(c.P), bool), walled=False,
                      runs=approaches(network, samples, problem))
    if not rows:
        return 0
    problem.plan_reach = np.array([c.P[k] for k, *_r in rows]).reshape(-1, 2)
    pairs = {}
    for row in rows:
        pa, pb = int(c.PA[row[0]]), int(c.PA[row[2]])
        pairs.setdefault((min(pa, pb), max(pa, pb)), []).append(row)
    t0 = time.perf_counter()
    order = sorted(pairs)
    flat = [row for pair in order for row in pairs[pair]]
    col = np.cumsum([0] + [len(pairs[pair]) for pair in order])      # (each pair's first room column, past pr.X)
    rounds = []                             # [(paths used, [pair index])]: pairs that share no path, asked together
    for i, pair in enumerate(order):
        for used, members in rounds:
            if not used & set(pair):
                used.update(pair)
                members.append(i)
                break
        else:
            rounds.append((set(pair), [i]))
    pr = _Program(network, samples, c, problem.plan_reach, extra=len(flat))
    unit = TIE / max(float(pr.cost.max()), 1e-9)
    cvec = np.r_[pr.cost * unit, pr.cost * unit, np.zeros(pr.X - 2 * pr.n), -np.ones(len(flat))]
    base, ub0 = pr.bounds(), [len(x) for x in pr.ub]
    pr.freeze()
    room = np.zeros(len(flat))
    for _used, members in rounds:
        bounds = base + [(0.0, 0.0)] * len(flat)
        for i in members:
            for j in range(col[i], col[i + 1]):     # (room_j <= the two moves apart: room_j + apart <= 0)
                pr.le(pr.apart(flat[j]), 0.0, [(pr.X + j, 1.0)])
                bounds[pr.X + j] = (0.0, flat[j][5])
        res = pr.solve(cvec, bounds)
        for x, n in zip(pr.ub, ub0):
            del x[n:]
        if res.status != "Optimal":
            raise NotSolved("grade3d: the room between roads beside each other not solved (#319): HiGHS %s" % res.status)
        for i in members:
            room[col[i]:col[i + 1]] = res.x[pr.X + col[i]:pr.X + col[i + 1]]
    seen, n0 = set(), len(problem.couplings)
    for i, pair in enumerate(order):
        prow = flat[col[i]:col[i + 1]]
        for (k, _side, a, b, _t, short), got in zip(prow, room[col[i]:col[i + 1]]):
            if short - got <= TOL_M:
                continue
            mine = [j for j, _w in pr.at_s(k)]
            theirs = {j for j, _w in pr.at_s(a)} | {j for j, _w in pr.at_s(b)}
            pa, pb = int(c.PA[k]), int(c.PA[a])
            problem.plan_short.update((pa, ja - pr.base[pa], pb) for ja in mine)
            problem.plan_short.update((pb, jb - pr.base[pb], pa) for jb in theirs)
            for ja in mine:
                for jb in sorted(theirs):
                    ia, ib = ja - pr.base[pa], jb - pr.base[pb]
                    key = (min((pa, ia), (pb, ib)), max((pa, ia), (pb, ib)))
                    if key in seen or key[0] == key[1]:
                        continue
                    seen.add(key)
                    problem.couplings.append((pa, ia, pb, ib, "within", float(grading.WALL_CUT_M)))
                    problem.why.append(("room", pair))
    problem.plan_cost = time.perf_counter() - t0
    _problem.gives_way(network, samples, problem)
    return len(problem.couplings) - n0


def moves(network, samples, problem, pieces, z, where=None):
    """[(k, 2) move (m, frame)] per piece of pieces [(member, xy (k, 2), z (k,), path, s (k,))] at the solve's heights z
    (per sample): laws' program again, its pairs those the heights stand more than grading.WALL_CUT_M apart, each given
    its room (less TOL_M), at the least earth moved. The same rows, held samples, approaches (before the heights),
    reach and tolerance as laws', and its pairs ones laws gave their room alone: it has no answer only where two of them
    compete for the same moves, and its NotSolved names them (the coordinator's ruling on #764). A pair laws left short
    is the height program's (at one level) and is not a row here."""
    from .solve import NotSolved
    out = [np.zeros((len(xy), 2)) for _i, xy, _z, _p, _s in pieces]
    if not pieces or not len(getattr(problem, "plan_reach", ())):
        return out
    c = shoulders.contacts(network, pieces, None)
    short_ = problem.plan_short
    rows = []
    for row in shortfalls(samples, problem, c, np.zeros(len(c.P), bool), runs=approaches(network, samples, problem)):
        k, a = row[0], row[2]
        pa, pb = int(c.PA[k]), int(c.PA[a])
        ss = samples.s[samples.of(pa)]
        ia = int(np.clip(np.searchsorted(ss, c.S[k]), 0, len(ss) - 1))
        if (pa, ia, pb) not in short_ and (pa, max(ia - 1, 0), pb) not in short_:
            rows.append(row)
    if not rows:
        return out
    pr = _Program(network, samples, c, problem.plan_reach)
    short_rows = [pr.le(pr.apart(row), -(row[5] - TOL_M)) for row in rows]
    cvec = np.r_[pr.cost, pr.cost, np.zeros(pr.X - 2 * pr.n)]
    bounds = pr.bounds()
    res = pr.solve(cvec, bounds)
    if res.status != "Optimal":
        raise NotSolved(_no_answer(network, pr, rows, short_rows, cvec, bounds, where, "HiGHS " + res.status))
    n = pr.n
    d = res.x[:n] - res.x[n:2 * n]
    node_move = {}
    for g, members in enumerate(pr.free):
        v = res.x[2 * n + 2 * g:2 * n + 2 * g + 2]
        for p, i in members:
            node_move[(p, float(samples.s[samples.of(p)][i]))] = v
    # each piece's points: its path's move at their arc lengths along the piece's own left, a free node's own move
    for m_, (_i, _xy, _z, p, s) in enumerate(pieces):
        if p not in pr.base:
            continue
        ss = samples.s[samples.of(p)]
        s = np.asarray(s, np.float64)
        a0, a1 = c.off[m_], c.off[m_ + 1]
        dd = np.interp(s, ss, d[pr.base[p]:pr.base[p] + len(ss)])
        mv = c.N[a0:a1] * (dd * pr.sign[a0:a1])[:, None]
        for q in (0, len(s) - 1):           # (a piece's ends: where a node is)
            v = node_move.get((p, float(s[q])))
            if v is not None:
                mv[q] = v
        mv[np.abs(mv) < 1e-9] = 0.0
        out[m_] = mv
    return out


def _no_answer(network, pr, rows, short_rows, cvec, bounds, where, why):
    """What NotSolved says where the moves cannot make up the shortfalls: the program solved again with each
    shortfall's row let go at SLACK_COST a metre, the pairs it still leaves short (the rows that bind), and what is
    held in its reach."""
    from .solve import highs, lp_of
    c = pr.c
    S = len(short_rows)
    A, E = pr.A, pr.E
    slack = sp.csr_matrix((-np.ones(S), (short_rows, np.arange(S))), shape=(A.shape[0], S))
    A2 = sp.hstack([A, slack]).tocsr()
    E2 = sp.hstack([E, sp.csr_matrix((E.shape[0], S))]).tocsr() if E is not None else None
    c2 = np.r_[cvec, np.full(S, SLACK_COST * max(float(cvec.max()), 1.0))]
    got = highs(lp_of(c2, A_ub=A2, b_ub=pr.b_ub, A_eq=E2, b_eq=pr.b_eq, bounds=list(bounds) + [(0.0, None)] * S))
    left = []
    if got.status == "Optimal":
        for r, (k, _side, a, _b, _t, short) in zip(got.x[len(cvec):], rows):
            if r > TOL_M:
                left.append((float(r), short, k, a))
    left.sort(key=lambda x: -x[0])
    said = ["%s and %s at (%.1f, %.1f): %.2f m of %.2f m left short" % (
        _road(network, int(c.M[k])), _road(network, int(c.M[a])), c.P[k][0], c.P[k][1], r, short)
        for r, short, k, a in left[:3]]
    kinds = sorted(set(pr.kind[pr.held].tolist()))
    held = ", ".join(kinds + ["the nodes they meet"]) if kinds else "nothing"
    return "%s: no move of its roads aside in plan gives the wall its room (#319, #764: two pairs the heights split compete for the same moves): %s; held in their reach: %s (%s)" % (
        where or "a 3D block", "; ".join(said) or "its taper limits alone", held, why)


def _road(network, i):
    """A member's road as a contradiction names it: its key's way, kind and class."""
    m = network.members[int(i)]
    return "%s %s %s" % (outputs.fid_of(m), m.kind, m.cls)
