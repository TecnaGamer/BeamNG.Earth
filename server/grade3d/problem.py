"""Step 6 of the 3D solve: the problem, its chains (one per path: its law and its earthwork) and its couplings (the joins
and the clearances), every coupling a constraint.

    pose(network, samples, laws) -> Problem

- A join holds the two paths at one height: a road meeting another in the map is continuous.
- A clearance (step 2) holds the upper path over the lower by its need, wherever the lower runs under the upper's
  carriageway (the lower's samples within the upper's half width and CLEAR_PAD_M of the crossing, across the angle they
  cross at) and the upper over the lower's (over). A road crossing over itself (a car park's helix, #226) is held over
  its other pass where they stand over each other, never over a stretch of itself just before or after the crossing.
  A road on the ground under it (not a structure's approach: samples.approaches) keeps its ground there: its chain's
  "road" samples, held by solve's "under" rows (AGENTS.md 3: it is not dug under its ground to make room for another
  structure; the upper's approaches rise from their landings instead, AGENTS.md 5; the coordinator, #716).
- Where the volumes of two paths at two levels intersect (samples.volumes, #155): the upper over the lower by its need
  at every pair of the intersection ("clear", ("volume", a, b) of members a and b: one group, named as a clearance).
- Two roads on the ground that overlap, or that run side by side into a join with no room for a wall between their lanes,
  are one pavement (pavement, from samples.shared): their heights differ by the lean at most, kind "lean". A pair a
  clearance holds is none.
- A road going on into another at a join (an end of one meets the other's line within MERGE_DEG of straight on: a ramp
  leaving or entering a road) has one grade there too: the first's grade is the cosine of their angle times the
  other's (kind "grade").
- A path shorter than MIN_STEP_M a step (a stub of a few cm between two members) has no vertical curve nor drive law:
  its samples are too close for one.

Each chain carries its height's curve (curves.Curve, from curves.knots_of) and tau, the curve's control heights that
fit its terrain (curves.fit): what the solve is made of."""
from dataclasses import dataclass, field

import numpy as np

import grading as _grading

CLEAR_PAD_M = 1.5           # m past the upper's half width the lower is held under it (a shoulder, a parapet)
MIN_STEP_M = 0.5            # m: a path whose step is shorter has no vertical curve
MIN_SIN = 0.25              # the sine of the angle two paths cross at, at least (a crossing at 15 deg reaches 4x as far)
TAU_SMOOTH = 1.0e-3         # the terrain's curve's straightness across a stretch with no ground of the road's own (curves.fit)
SHARED_EPS_M = 0.05         # m: two carriageways' heights apart where they overlap, at most (one surface; #502)
JUNCTION_GRADE = 0.04       # the lean of a junction's ground between two of its roads, at most (a road eased onto its
                            # neighbour's ground across the strip between their lanes)
MERGE_DEG = 30.0          # a join whose end meets the other's line this near straight on is one road going on


@dataclass
class Problem:
    """chains: [dict] one per path (laws.chain, and curve, tau, ground, starts); couplings: [(chain a, sample i, chain b,
    sample j, kind, value)], kind "eq" (z_a = z_b), "ge" (z_a - z_b >= value) or "grade" (the grade of a at its sample is
    value times b's: a road going on into another); why: [(what, index)] one per coupling: ("join", k) of
    samples.joins, ("clear", k) of samples.crossings, ("clear", ("volume", a, b)) of samples.volumes' members a and b;
    names: one per path, what it is made of (a contradiction is named by them)."""
    chains: list
    couplings: list = field(default_factory=list)
    why: list = field(default_factory=list)
    names: list = field(default_factory=list)

    def summary(self):
        kinds = {}
        for w, _k in self.why:
            kinds[w] = kinds.get(w, 0) + 1
        return dict(chains=len(self.chains), samples=sum(len(c["t"]) for c in self.chains),
                    controls=sum(c["curve"].n_control for c in self.chains), **kinds)


def tangent(samples, p, i):
    """The unit direction of path p at its sample i ((0, 0) for a path of one point)."""
    xy = samples.xy[samples.of(p)]
    if len(xy) < 2:
        return np.zeros(2)
    a, b = xy[max(0, i - 1)], xy[min(len(xy) - 1, i + 1)]
    d = b - a
    n = float(np.hypot(*d))
    return d / n if n > 0 else np.zeros(2)


def _reach(samples, p, i, other, k_other, half):
    """The samples of path p within half (m, across the angle) of the other path's line at its sample k_other."""
    t1, t2 = tangent(samples, p, i), tangent(samples, other, k_other)
    sin = max(MIN_SIN, abs(float(t1[0] * t2[1] - t1[1] * t2[0])))
    h = float(samples.h[p])
    n = samples.of(p).stop - samples.of(p).start
    if h <= 0:
        return [i]
    k = int(np.ceil(half / sin / h))
    return list(range(max(0, i - k), min(n - 1, i + k) + 1))


def _off_line(pts, line):
    """Each point's plan distance (m) from a polyline (line: (k, 2), k >= 1)."""
    line = np.asarray(line, np.float64)[:, :2]
    pts = np.asarray(pts, np.float64).reshape(-1, 2)
    if len(line) < 2:
        return np.hypot(*(pts - line[0]).T)
    a, ab = line[:-1], np.diff(line, axis=0)
    t = np.clip(((pts[:, None, :] - a) * ab).sum(-1) / np.maximum((ab * ab).sum(-1), 1e-12), 0.0, 1.0)
    return np.hypot(*(a + ab * t[..., None] - pts[:, None, :]).transpose(2, 0, 1)).min(axis=1)


def _soil(network, samples, pu, iu, mu, pl, il, ml):
    """m of soil a crossing's clearance keeps on top of its need: decks.SOIL_M where a road on the ground crosses over a
    tube whose portals lie past decks.MOUTH_M of its carriageway, else 0. The tube is closed under the road's whole
    carriageway and the road is its cover: the line in the tube yields (invariant 1: as little as the laws need), the
    road on the ground keeps its ground (invariants 3 and 4). Held to the clearance alone, the solve made the road a
    deck over the tube wherever its soil came short (decks.find), the builder opened the tube under that deck as its
    roof, and the road stood on a deck the map does not have with a cut beside it: secondary 707 over the old
    Fujisaki road's 37 m tube near Fuji, its portals 16-20 m away, 4.4-4.8 m over its floor (#526). Near a portal the
    road still becomes a deck over the mouth (decks.find)."""
    from . import decks as _decks
    if network.members[mu].kind not in _decks.UPPER or not _decks._in_tube(network.members[ml]):
        return 0.0
    t1, t2 = tangent(samples, pu, iu), tangent(samples, pl, il)
    sin = max(MIN_SIN, abs(float(t1[0] * t2[1] - t1[1] * t2[0])))
    gap = min(_decks._to_portals(network, samples, pl, il)) - float(network.members[mu].half) / sin
    return _decks.SOIL_M if gap >= _decks.MOUTH_M else 0.0


def _in_footprint(d, half):
    """bool per sample of a window (consecutive samples of a path, d: each one's plan distance from the other road's
    line): within half of it, or next to one that is (the step between them crosses the footprint's edge, and the curve
    between two samples is held at both)."""
    on = np.asarray(d, np.float64) <= half
    return on | np.r_[on[1:], False] | np.r_[False, on[:-1]]


def over(network, samples, pu, iu, mu, pl, il, ml, half_u, half_l):
    """The clearance pairs {(upper sample, lower sample)} of a crossing of member mu (path pu, its sample iu) over
    member ml (path pl, sample il). The windows round it (_reach) extend the crossing across the angle as if both were
    straight there.

    Two roads (pu != pl): each window sample with the crossing's other sample (the lower's under the upper's crossing
    sample, the upper's over the lower's): each road continuous along its own window. A window sample is paired only
    where it stands in the other's footprint (within its half of the other path's line, _in_footprint): the window
    assumes both lines straight, and a road turning there leaves it beside the other, not over it. Beside, the two are
    side by side with a wall between, not stacked (the coordinator, #803 comment 7851526584): Compiegne's car park ramp
    turning onto the car park's ring 5 m beside the mouth of its aisle's tunnel, which the ring crosses 4 m in, was asked
    2.6 m over the tunnel there, and its block had no answer (#723). The window's samples beside the other (beside) are
    no pavement with it either: a wall stands between (pavement).

    (pairs, beside): sets of (upper sample, lower sample).

    A road crossing over itself (pu == pl: a car park's helix): the two windows run toward each other along the one
    road, so a window sample paired with the crossing's other sample was a stretch of that same road just before or
    after it, nearer along it than the crossing's two samples: a 5 m clearance between samples 20 m apart on it, which
    no grade holds, where the two passes stand a whole turn (36 m) apart (#226, Casagranda's helix: the blocks round it
    with no answer, every road tile there failed). Its two passes are paired where they stand over each other: each
    window keeps the samples nearer, along the road, to its own crossing sample than to the other's (its pass) and not
    on the member it crosses; each of them within the other road (half: its half width and CLEAR_PAD_M of the other
    member's line) with the other pass's sample nearest it in plan; and the crossing's own two samples."""
    if pu != pl:
        lw, uw = _reach(samples, pl, il, pu, iu, half_u), _reach(samples, pu, iu, pl, il, half_l)
        line_l, line_u = samples.xy[samples.of(pl)], samples.xy[samples.of(pu)]
        pairs, beside = {(iu, il)}, set()
        for j, on in zip(lw, _in_footprint(_off_line(line_l[lw], line_u), half_u)):
            (pairs if on else beside).add((iu, j))
        for j, on in zip(uw, _in_footprint(_off_line(line_u[uw], line_l), half_l)):
            (pairs if on else beside).add((j, il))
        return pairs, beside - pairs
    s = samples.s[samples.of(pu)]
    mem = samples.member[samples.of(pu)]
    su, sl = float(s[iu]), float(s[il])
    uw = [j for j in _reach(samples, pu, iu, pl, il, half_l) if mem[j] != ml and abs(s[j] - su) < abs(s[j] - sl)]
    lw = [j for j in _reach(samples, pl, il, pu, iu, half_u) if mem[j] != mu and abs(s[j] - sl) < abs(s[j] - su)]
    pairs = {(iu, il)}
    if not uw or not lw:
        return pairs, set()
    xu, xl = samples.xy[samples.of(pu)][uw], samples.xy[samples.of(pl)][lw]
    lines = network.net.lines
    d = np.hypot(*(xu[:, None, :] - xl[None, :, :]).transpose(2, 0, 1))      # (upper, lower) plan distances
    for a in np.flatnonzero(_off_line(xu, lines[ml]) <= half_l):
        pairs.add((uw[a], lw[int(np.argmin(d[a]))]))
    for b in np.flatnonzero(_off_line(xl, lines[mu]) <= half_u):
        pairs.add((uw[int(np.argmin(d[:, b]))], lw[b]))
    return pairs, set()


def name(network, path):
    """What a path is made of: its members' keys, kinds, classes and levels."""
    out = []
    for i in path.members():
        m = network.members[i]
        k = m.key if not isinstance(m.key, tuple) else m.key[2] if m.key[0] == "rail" else m.key[0]
        s = "%s %s %s level %g" % (k, m.kind, m.cls, m.level)
        if s not in out:
            out.append(s)
    return "; ".join(out)


def pose(network, samples, laws):
    """The Problem of the network (step 1) on its samples (step 3) at its laws (step 5)."""
    import re
    way = {}
    for m in network.members:           # (a member's OSM way: its key up to a section's or lane run's suffix)
        way.setdefault(re.split(r"[.#~]", str(m.key), maxsplit=1)[0], len(way))
    of_way = np.array([way[re.split(r"[.#~]", str(m.key), maxsplit=1)[0]] for m in network.members], np.int64)
    from . import curves
    chains = []
    ground = np.array([m.kind in ("ground", "rail") for m in network.members])
    road = np.array([m.kind == "ground" for m in network.members])
    from . import samples as _samples
    approach = _samples.approaches(network, samples)
    for p in range(len(network.paths)):
        ch = laws.chain(samples, p)
        ch["way"] = of_way[samples.member[samples.of(p)]]
        if samples.h[p] < MIN_STEP_M:
            ch["R"] = np.zeros(len(ch["t"]))
            ch["drive"] = np.zeros(len(ch["t"]))
        ch["ground"] = ground[samples.member[samples.of(p)]]
        # (a road on the ground, not on a structure's approach: under another's clearance it keeps its ground, solve's
        # "under" rows, #716)
        ch["road"] = road[samples.member[samples.of(p)]] & ~approach[samples.of(p)]
        ch["starts"] = np.asarray(network.paths[p].start[1:], np.float64)
        chains.append(ch)
    for ch, knots in zip(chains, curves.knots_all(network, samples, range(len(chains)), [ch["t"] for ch in chains])):
        ch["curve"] = curves.Curve(knots)
    # (the terrain's own curve: fitted to where the road costs earthwork, the ground it is on; a tunnel's or a deck's
    # stretch between is the line between, and a path with no such ground is fitted to its terrain whole)
    on = [np.asarray(ch["w"]) > 0 for ch in chains]
    on = [o if o.any() else np.ones(len(o), bool) for o in on]
    taus = curves.fit_all([ch["curve"] for ch in chains], [ch["s"][o] for ch, o in zip(chains, on)],
                          [ch["t"][o] for ch, o in zip(chains, on)], smooth=TAU_SMOOTH)
    for ch, tau in zip(chains, taus):
        ch["tau"] = tau
    pr = Problem(chains, names=[name(network, path) for path in network.paths])

    def add(c, why):
        pr.couplings.append(c)
        pr.why.append(why)
    for k, (pa, ia, pb, ib) in enumerate(samples.joins):
        add((pa, ia, pb, ib, "eq", 0.0), ("join", k))
        for (p, i, q, j) in ((pa, ia, pb, ib), (pb, ib, pa, ia)):
            n = samples.of(p).stop - samples.of(p).start
            if i % n in (0, n - 1) and n > 1:
                # (an end of p onto q: one road going on into the other where their lines run within MERGE_DEG of each
                # other's; the grade along p is then the cosine of the angle times the grade along q)
                cos = float(np.dot(tangent(samples, p, i % n), tangent(samples, q, j % (samples.of(q).stop - samples.of(q).start))))
                if abs(cos) >= np.cos(np.radians(MERGE_DEG)):
                    add((p, i, q, j, "grade", cos), ("join", k))
                    break               # (one row a join: two ends going on into each other say it once)
    clears = {}                 # ((upper path, sample, lower path, sample): (need, why)), in the order first asked
    beside = set()              # (upper path, sample, lower path, sample): a crossing's window samples beside the other

    def clear(pu, iu, pl, il, need, why):
        # (one clearance a pair of samples, the greatest any crossing or volume over them needs: asked by both, Popoli's
        # programs gave 252 of their rows twice, #558)
        got = clears.get((pu, iu, pl, il))
        if got is None or need > got[0]:
            clears[(pu, iu, pl, il)] = (need, why)
    for k, (pa, ia, pb, ib, lay) in enumerate(samples.crossings):
        if lay.upper is None:
            continue
        (pu, iu, mu), (pl, il, ml) = ((pa, ia, lay.a), (pb, ib, lay.b)) if lay.upper == "a" else \
            ((pb, ib, lay.b), (pa, ia, lay.a))
        half_u = float(network.members[mu].half) + CLEAR_PAD_M
        half_l = float(network.members[ml].half) + CLEAR_PAD_M
        need = float(lay.need) + _soil(network, samples, pu, iu, mu, pl, il, ml)
        pairs, by = over(network, samples, pu, iu, mu, pl, il, ml, half_u, half_l)
        for ju, jl in sorted(pairs):
            clear(pu, ju, pl, jl, need, ("clear", k))
        beside.update((pu, ju, pl, jl) for ju, jl in by)
    for _pu, _ju, pl, jl in beside:     # (the lower's samples beside the structure keep their ground: solve._under)
        chains[pl].setdefault("beside", np.zeros(len(chains[pl]["t"]), bool))[jl % len(chains[pl]["t"])] = True
    for pa, ia, pb, ib, lay in samples.volumes:
        if lay.upper is None:
            continue
        (pu, iu), (pl, il) = ((pa, ia), (pb, ib)) if lay.upper == "a" else ((pb, ib), (pa, ia))
        clear(pu, iu, pl, il, float(lay.need), ("clear", ("volume",) + tuple(sorted((lay.a, lay.b)))))
    for (pu, iu, pl, il), (need, why) in clears.items():
        add((pu, iu, pl, il, "ge", need), why)
    pavement(network, samples, set(clears) | beside, add, chains)
    gives_way(network, samples, pr)
    return pr


def _place(chains, p, i):
    """The arc length of sample i of path p (wrapped onto the path)."""
    s = np.asarray(chains[p]["s"], np.float64)
    return float(s[int(i) % len(s)])


def _foot_place(chains, p, j, t):
    """The arc length of the foot on path p between samples j and j + 1 at t of the way."""
    s = np.asarray(chains[p]["s"], np.float64)
    n = len(s)
    j = int(j) % n
    return float(s[j] + float(t) * (s[min(j + 1, n - 1)] - s[j]))


def _tie_ends(chains, c):
    """((path, its arc length), (path, its arc length)): the two places of a coupling (a sample each, or a lean's foot
    on the second path)."""
    pa, ia, pb, ib = c[:4]
    if c[4] == "lean":
        return (pa, _place(chains, pa, ia)), (pb, _foot_place(chains, pb, ib, c[6]))
    return (pa, _place(chains, pa, ia)), (pb, _place(chains, pb, ib))


def _climb_tables(chains):
    """[(s, climb from the path's start)] per chain: the solve's grade law (glim) integrated along it, the most the path
    can climb or fall between any two of its places under the laws."""
    out = []
    for c in chains:
        s = np.asarray(c["s"], np.float64)
        g = np.asarray(c["glim"], np.float64)
        C = np.zeros(len(s))
        if len(s) > 1 and len(g):
            C[1:] = np.cumsum(g[:len(s) - 1] * np.diff(s))
        out.append((s, C))
    return out


def gives_way(network, samples, problem):
    """The inferred rows that give way to the map's own clearances (the coordinator on #803: a tie the map does not
    make does not hold where a mapped clearance needs the room, judged on the laws' reach; the rule of #543 one
    step further):
    - an inferred tie (a one-pavement lean, the room's law) between two roads gives way where a clearance the map's
      tags make (a crossing's or a volume's) is within the laws' reach of the tie along either road: the road cannot
      climb or fall its need from the clearance to the tie under its grade law (_climb_tables), so the tie would hold
      the road to the other's height where the clearance needs it apart (Dallas' block (6, -5): the room's law held the
      motorway link within 2 m of the ground links 18 m from the 8.12 m clearance the link's crossing asks; Zurich
      Brunau's block (0, 0); Yan'an Puxi's block (-2, 1) at (-2052));
    - a stacking we infer (a volume clearance: two roads at two levels whose volumes overlap in plan, no crossing of the
      map's lines) gives way where the overlap runs into a tie between the two (a map join or an inferred tie): the
      structure leaves the tie level and cannot climb its need by the clearance under its laws (Reach.eased, eased onto
      grade on its vertical curves, summed over the structure sides as samples._merges; #725), so the stacking is no
      law there (Yan'an Puxi's block (-2, 1): the ramp leaves the link at their join and rises over it; further along
      the overlap, where it has climbed the need, the stacking holds; the elevated road's kilometres stay stacked).
    Returns the number of couplings dropped. Kept in sync: problem.why."""
    from . import layers as _layers
    chains = problem.chains
    if not chains:
        return 0
    tbl = _climb_tables(chains)

    def c_of(p, s):
        s_arr, C = tbl[p]
        return float(np.interp(s, s_arr, C))

    mapped = {}                 # path: [(C of its clearance, the clearance's need)]
    for c, w in zip(problem.couplings, problem.why):
        if c[4] == "ge" and w[0] == "clear":
            (pa, sa), (pb, sb) = _tie_ends(chains, c)
            mapped.setdefault(pa, []).append((c_of(pa, sa), float(c[5])))
            mapped.setdefault(pb, []).append((c_of(pb, sb), float(c[5])))
    # (the reach of each path's mapped clearances in its climb coordinate C: the tie places within need of any of them)
    reach_of = {}
    for p, lst in mapped.items():
        iv = sorted((cc - need, cc + need) for cc, need in lst)
        merged = []
        for lo, hi in iv:
            if merged and lo <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], hi)
            else:
                merged.append([lo, hi])
        reach_of[p] = (np.array([x[0] for x in merged]), np.array([x[1] for x in merged]))

    def within(p, s):
        got = reach_of.get(p)
        if got is None:
            return False
        starts, ends = got
        C = c_of(p, s)
        k = int(np.searchsorted(starts, C, "right")) - 1
        return k >= 0 and C < ends[k]

    drop = set()
    if reach_of:
        for k, c in enumerate(problem.couplings):
            if c[4] not in ("lean", "within"):
                continue
            if any(within(p, s) for p, s in _tie_ends(chains, c)):
                drop.add(k)
    vols = [k for k, (c, w) in enumerate(zip(problem.couplings, problem.why))
            if c[4] == "ge" and w[0] == "clear" and isinstance(w[1], tuple)]
    if vols:
        import gradeshapes as _gsh
        reach = _layers.Reach(network)
        eased = {}

        def rise(p, s0, s1):
            key = (p, round(s0, 3), round(s1, 3))
            got = eased.get(key)
            if got is None:
                got = eased[key] = reach.eased(p, s0, s1)
            return got

        def structure(p, i):
            sl = samples.of(p)
            k = sl.start + int(i) % (sl.stop - sl.start)
            return network.members[int(samples.member[k])].kind in _gsh.STRUCTURES

        ties = {}               # (path a, path b): [(s a, s b)] of the map's joins and inferred ties between them
        for k, c in enumerate(problem.couplings):
            if k in drop or c[4] not in ("eq", "lean", "within"):
                continue
            (pa, sa), (pb, sb) = _tie_ends(chains, c)
            if pa != pb:
                ties.setdefault((pa, pb), []).append((sa, sb))
                ties.setdefault((pb, pa), []).append((sb, sa))
        for k in vols:
            c = problem.couplings[k]
            (pu, su), (pl, sl) = _tie_ends(chains, c)
            need = float(c[5])
            up, lo = structure(pu, c[1]), structure(pl, c[3])
            if not (up or lo):
                continue
            ts = ties.get((pu, pl))
            if ts and any((rise(pu, tu, su) if up else 0.0) + (rise(pl, tl, sl) if lo else 0.0) < need
                          for tu, tl in ts):
                drop.add(k)
    if drop:
        keep = [k for k in range(len(problem.couplings)) if k not in drop]
        problem.couplings = [problem.couplings[k] for k in keep]
        problem.why = [problem.why[k] for k in keep]
    return len(drop)


def pavement(network, samples, clears, add, chains):
    """The roads on the ground that are one pavement (samples.shared, #230): each sample of one with the other's line where
    it is nearest (between that path's samples j and j + 1, at t of the way) a "lean" coupling (pa, ia, pb, j, "lean",
    value, t): |z_a - z_b there| <= value: where their carriageways overlap, one surface that may bank: SHARED_EPS_M plus
    grading.BANK_E_MAX (the camber limit of invariant 1) times the distance between their lines; side by side, their lanes
    apart, the larger of SHARED_EPS_M plus JUNCTION_GRADE times the ground between their lanes (how far a pavement between
    two roads leans) and the terrain's own difference between the two lines at the foot (the coordinator, #690, #707: the
    rule keeps roads that share asphalt from parting, it does not flatten a hillside). The two roads' heights
    are the pair's own alone: a pair a clearance holds (one passes over the other there: the clearance is its law), or
    a crossing's beside it (over: a wall between), is no pavement (clears: those pairs, (upper path, sample, lower path,
    sample))."""
    held = set()
    for pu, iu, pl, il in clears:
        held.add((pu, iu, pl))
        held.add((pl, il, pu))
    posed = set()
    for pa, ia, pb, jb, t, d, c in samples.shared:
        if (pa, ia, pb) in held or (pb, jb, pa) in held or (t > 0 and (pb, jb + 1, pa) in held):
            continue
        sa, sb = samples.of(pa), samples.of(pb)
        la = float(network.members[samples.member[sa][ia]].lane)
        lb = float(network.members[samples.member[sb][jb]].lane)
        # (a lean whose foot is the other path's sample is a law of two samples, the same from either: posed once)
        foot = jb if t == 0.0 else jb + 1 if t == 1.0 else None
        if foot is not None:
            key = frozenset(((pa, ia), (pb, foot)))
            if key in posed:
                continue
            posed.add(key)
        ta, tb = np.asarray(chains[pa]["t"], np.float64), np.asarray(chains[pb]["t"], np.float64)
        v = lean(d, la, lb)
        if d > la + lb:         # (side by side, their lanes apart: the strip between them lies as the terrain does)
            hill = abs(float(ta[ia % len(ta)]) - float(tb[jb % len(tb)] + t * (tb[min(jb + 1, len(tb) - 1)] - tb[jb % len(tb)])))
            v = max(v, hill)
        add((pa, ia, pb, jb, "lean", v, float(t)), ("ground", c))


def lean(d, la, lb):
    """m: how far apart in height two roads of one pavement (samples.shared) stand, their lines d m apart, their lanes'
    half widths la and lb, before their terrain: where their carriageways overlap one surface, banked within the grading
    limit (SHARED_EPS_M plus grading.BANK_E_MAX across the lines' distance); side by side, their lanes apart, the strip
    between them leaning JUNCTION_GRADE at most. The pavement's rows add the terrain's own difference to the second
    (pavement); layers.Reach reads it as the tie's climb (samples.ties)."""
    if d <= la + lb:
        return SHARED_EPS_M + _grading.BANK_E_MAX * d
    return SHARED_EPS_M + JUNCTION_GRADE * (d - la - lb)

