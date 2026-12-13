"""Step 6 of the 3D solve: the problem, its chains (one per path: its law and its earthwork) and its couplings (the joins
and the clearances), every coupling a constraint.

    pose(network, samples, laws) -> Problem

- A join holds the two paths at one height: a road meeting another in the map is continuous.
- A clearance (step 2) holds the upper path over the lower by its need, wherever the lower runs under the upper's
  carriageway (the lower's samples within the upper's half width and CLEAR_PAD_M of the crossing, across the angle they
  cross at) and the upper over the lower's (over). A road crossing over itself (a car park's helix, #226) is held over
  its other pass where they stand over each other, never over a stretch of itself just before or after the crossing.
- Where the volumes of two paths at two levels intersect (samples.volumes, #155): the upper over the lower by its need
  at every pair of the intersection ("clear", ("volume", a, b) of members a and b: one group, named as a clearance).
- The junctions' ground (#230, samples.shared_ground): two roads on the ground the map joins, side by side on the way
  into their node, are on one pavement while their carriageways overlap, and one pavement holds one height at a
  place. Where their carriageways overlap (their lines nearer than their travel lanes' half widths together) a sample
  of one and the other's line beside it differ by SHARED_EPS_M at most: one surface (the build lays each carriageway
  on its own road's surface, grading.lane_surface, so two heights there stepped where the two met: 0.17 to 0.32 m at
  Prague, Tamar and the M1, 3.8 to 5 m apart, #502). Past the overlap, by JUNCTION_GRADE times how far ground lies
  between their lanes more (the pavement between them leaning that much): a law ("lean"), as a clearance is, named
  by the two roads' stretch when it cannot hold. The build lays one surface where carriageways overlap (grading.lane_surface), so the solve gives it
  one: held only by earthwork, the two were left 0.45 m apart on 1.3 m of shared pavement at Tamar and 0.75 m at
  Perth, a step or a 35 % lean across the wheel tracks (#321). So how far from the node each road is on the
  junction's ground depends on that grade and on how far the two move apart there. Not on a stretch where one passes
  over the other (a clearance of the two).
- A path shorter than MIN_STEP_M a step (a stub of a few cm between two members) has no vertical curve nor drive law:
  its samples are too close for one."""
from dataclasses import dataclass, field

import numpy as np

CLEAR_PAD_M = 1.5           # m past the upper's half width the lower is held under it (a shoulder, a parapet)
MIN_STEP_M = 0.5            # m: a path whose step is shorter has no vertical curve
MIN_SIN = 0.25              # the sine of the angle two paths cross at, at least (a crossing at 15 deg reaches 4x as far)
SHARED_EPS_M = 0.05         # m: two carriageways' heights apart where they overlap, at most (one surface; #502)
JUNCTION_GRADE = 0.04       # the lean of a junction's ground between two of its roads, at most (a road eased onto its
                            # junction at this grade before: grading.JUNCTION_EASE_GRADE)


@dataclass
class Problem:
    """chains: [dict] one per path (laws.chain); couplings: [(chain a, sample i, chain b, sample j, kind, value)], kind
    "eq" (z_a = z_b) or "ge" (z_a - z_b >= value), or (chain a, sample i, chain b, sample j, "lean", value, t):
    |z_a - z_b's between its samples j and j + 1 at t of the way| is at most value (the junctions' ground); why:
    [(what, index)] one per coupling: ("join", k) of samples.joins, ("clear", k) of samples.crossings, ("clear",
    ("volume", a, b)) of samples.volumes' members a and b, ("ground", stretch) of samples.shared (the two roads'
    stretch: one group); names: one per path, what it is made of (a contradiction is named by them)."""
    chains: list
    couplings: list = field(default_factory=list)
    why: list = field(default_factory=list)
    names: list = field(default_factory=list)

    def summary(self):
        kinds = {}
        for w, _k in self.why:
            kinds[w] = kinds.get(w, 0) + 1
        return dict(chains=len(self.chains), samples=sum(len(c["t"]) for c in self.chains), **kinds)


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


def over(network, samples, pu, iu, mu, pl, il, ml, half_u, half_l):
    """The clearance pairs {(upper sample, lower sample)} of a crossing of member mu (path pu, its sample iu) over
    member ml (path pl, sample il). The windows round it (_reach) extend the crossing across the angle as if both were
    straight there.

    Two roads (pu != pl): each window sample with the crossing's other sample (the lower's under the upper's crossing
    sample, the upper's over the lower's): each road continuous along its own window.

    A road crossing over itself (pu == pl: a car park's helix): the two windows run toward each other along the one
    road, so a window sample paired with the crossing's other sample was a stretch of that same road just before or
    after it, nearer along it than the crossing's two samples: a 5 m clearance between samples 20 m apart on it, which
    no grade holds, where the two passes stand a whole turn (36 m) apart (#226, Casagranda's helix: the blocks round it
    with no answer, every road tile there failed). Its two passes are paired where they stand over each other: each
    window keeps the samples nearer, along the road, to its own crossing sample than to the other's (its pass) and not
    on the member it crosses; each of them within the other road (half: its half width and CLEAR_PAD_M of the other
    member's line) with the other pass's sample nearest it in plan; and the crossing's own two samples."""
    if pu != pl:
        pairs = {(iu, j) for j in _reach(samples, pl, il, pu, iu, half_u)}
        return pairs | {(j, il) for j in _reach(samples, pu, iu, pl, il, half_l)}
    s = samples.s[samples.of(pu)]
    mem = samples.member[samples.of(pu)]
    su, sl = float(s[iu]), float(s[il])
    uw = [j for j in _reach(samples, pu, iu, pl, il, half_l) if mem[j] != ml and abs(s[j] - su) < abs(s[j] - sl)]
    lw = [j for j in _reach(samples, pl, il, pu, iu, half_u) if mem[j] != mu and abs(s[j] - sl) < abs(s[j] - su)]
    pairs = {(iu, il)}
    if not uw or not lw:
        return pairs
    xu, xl = samples.xy[samples.of(pu)][uw], samples.xy[samples.of(pl)][lw]
    lines = network.net.lines
    d = np.hypot(*(xu[:, None, :] - xl[None, :, :]).transpose(2, 0, 1))      # (upper, lower) plan distances
    for a in np.flatnonzero(_off_line(xu, lines[ml]) <= half_l):
        pairs.add((uw[a], lw[int(np.argmin(d[a]))]))
    for b in np.flatnonzero(_off_line(xl, lines[mu]) <= half_u):
        pairs.add((uw[int(np.argmin(d[:, b]))], lw[b]))
    return pairs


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
    chains = []
    for p in range(len(network.paths)):
        ch = laws.chain(samples, p)
        ch["way"] = of_way[samples.member[samples.of(p)]]
        if samples.h[p] < MIN_STEP_M:
            ch["R"] = np.zeros(len(ch["t"]))
            ch["drive"] = np.zeros(len(ch["t"]))
        chains.append(ch)
    pr = Problem(chains, names=[name(network, path) for path in network.paths])

    def add(c, why):
        pr.couplings.append(c)
        pr.why.append(why)
    for k, (pa, ia, pb, ib) in enumerate(samples.joins):
        add((pa, ia, pb, ib, "eq", 0.0), ("join", k))
    clears = {}                 # ((upper path, sample, lower path, sample): (need, why)), in the order first asked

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
        for ju, jl in sorted(over(network, samples, pu, iu, mu, pl, il, ml, half_u, half_l)):
            clear(pu, ju, pl, jl, need, ("clear", k))
    for pa, ia, pb, ib, lay in samples.volumes:
        if lay.upper is None:
            continue
        (pu, iu), (pl, il) = ((pa, ia), (pb, ib)) if lay.upper == "a" else ((pb, ib), (pa, ia))
        clear(pu, iu, pl, il, float(lay.need), ("clear", ("volume",) + tuple(sorted((lay.a, lay.b)))))
    for (pu, iu, pl, il), (need, why) in clears.items():
        add((pu, iu, pl, il, "ge", need), why)
    for c, stretch in shared(network, samples, pr.couplings, laws):
        add(c, ("ground", stretch))
    return pr


def shared(network, samples, couplings, laws):
    """The "lean" couplings of the junctions' ground (the module doc) from samples.shared, each with its stretch (the
    two roads' overlap into their join: its rows one group, named by the two). One pavement only where the map has the
    two at one level (#321):
    - a stretch one of whose samples a clearance of the two paths holds (couplings: "ge") is left out whole: one passes
      over the other there, and the clearance holds them;
    - so is a stretch where the map holds one of the two over or under a third line and not the other alike, and its
      laws must take it off the other's ground there by more than the junction's lean allows (JUNCTION_GRADE times
      their distance apart). Its height at the clearance is the clearance's need from the farthest the third line can
      yield: its ground where it is on the ground; as high as it needs where a deck of its own, or that deck's filled
      approach (AGENTS.md 5), is within its reach; else from its portals and abutments as far as its grade law goes.
      Its grade law gains back the rest along its path to the stretch (glim over the distance), against the other
      road's ground beside it, which a road on the ground keeps (AGENTS.md 3). There the two part in height, two roads
      beside each other, not one pavement (their room and wall, #319): Storrow Drive under the Mass Ave deck beside its
      ramp, the I-395 link going under a street beside a frontage street, Nanpu's trunk link rising to its deck 34 m
      from the primary's carriageway, Marseille's trunk on the quay over a service tunnel's mouth (no answer, the map's
      levels against one surface). Two roads under one bridge stay one pavement; so do a road with a bridge passing
      over it near its junction (the bridge rises) and one climbing to its own bridge over a line in a cutting (its
      ground dipping into the cutting beside the junction, Plymouth's Normandy Hill). Counted alike, Perth's Kwinana
      interchange lost its junctions' ground under the motorway's decks (1.5 m steps between its trunks), and
      Plymouth its streets' ground where they rise to their bridges over the A38;
    - so is a stretch one of whose roads leads into a deck or a tunnel (joined to it, or its own path going on into it)
      within the reach that structure's clearance over or under the other road needs (its need over its grade law): the
      stacked rule one join further (the coordinator, #527: Fujiyoshida's Route 139, a street into an underpass's
      portal 14 m from the trunk it leaves, held to one surface with the trunk at its mouth, left the underpass no room
      to pass 5.15 m under the trunk, no answer);
    - roads on the ground only: a deck or a tunnel leaving the node is no ground (its part is made to leave it: held to
      the road beside it, DC's Capitol Crossing motorway stayed at the street's level past its portal, its trench
      across a street, a 9.6 m step, #230)."""
    if not samples.shared:
        return []
    ground = np.array([m.kind == "ground" for m in network.members])
    bed = np.array([m.kind in ("ground", "rail") for m in network.members])     # (roads, or tracks, on the ground)
    held = set()
    marks = {}                  # (path: [(s, the line it is held over or under, "over"/"under", reach m, need m,
    #                                      glim, the farthest that line can yield)])

    decked = np.array([m.kind in ("deck", "rail_deck") for m in network.members])

    def reach_of(q, j, side, need):
        # (the lowest, side "over", or highest that line q's sample j can be: its ground where it is on the ground; a
        # deck, and its approaches within the reach its grade law needs to make the clearance (filled under it,
        # AGENTS.md 5), as high as it needs; else from its path's ground, its portals and abutments, as far as its grade
        # law goes)
        sl = samples.of(q)
        on = ground[samples.member[sl]]          # (a road on the ground keeps it, AGENTS.md 3; a railway's is the solve's)
        sq, tq = samples.s[sl], np.asarray(laws.t[sl])
        g = np.r_[laws.glim[sl.start:sl.stop - 1], laws.glim[max(sl.start, sl.stop - 2)]]
        if side == "under" and g[j] > 0:
            near = np.abs(sq - sq[j]) <= need / g[j]
            if decked[samples.member[sl][near]].any():
                return np.inf
        if not on.any():
            return -np.inf if side == "over" else np.inf
        dz = g[on] * np.abs(sq[on] - sq[j])
        return float(np.max(tq[on] - dz)) if side == "over" else float(np.min(tq[on] + dz))
    for pa, ia, pb, ib, kind, *r in couplings:
        if kind == "ge":
            ia, ib = ia % (samples.of(pa).stop - samples.of(pa).start), ib % (samples.of(pb).stop - samples.of(pb).start)
            held.add((pa, ia, pb))
            held.add((pb, ib, pa))
            for p, i, q, j, side in ((pa, ia, pb, ib, "over"), (pb, ib, pa, ia, "under")):
                sl = samples.of(p)
                g = laws.glim[sl.start + min(i, sl.stop - sl.start - 2)] if sl.stop - sl.start > 1 else 0.0
                marks.setdefault(p, []).append((float(samples.s[sl][i]), q, side,
                                                float(r[0]) / g if g > 0 else np.inf, float(r[0]), float(g),
                                                reach_of(q, j, side, float(r[0]))))
    stacked = {c for pa, ia, pb, jb, t, _d, c in samples.shared
               if (pa, ia, pb) in held or (pb, jb, pa) in held or (t > 0 and (pb, jb + 1, pa) in held)}
    # (one join further: a road joined to a deck or a tunnel within the reach its clearance over or under another road
    # needs (its need over its grade law) is no one pavement with that road: Fujiyoshida's Route 139, #527, a street
    # into an underpass's portal 14 m from the trunk, held to one surface with the trunk at its mouth, left the
    # underpass no room to pass 5.15 m under it)
    built = np.array([m.kind not in ("ground", "rail") for m in network.members])
    leads = {}                  # (structure's path: [(s of its clearance, reach m, the road it crosses)])
    for pa, ia, pb, ib, kind, *r in couplings:
        if kind != "ge":
            continue
        for p, i, q in ((pa, ia, pb), (pb, ib, pa)):
            sl = samples.of(p)
            i %= sl.stop - sl.start
            if built[samples.member[sl][i]] and sl.stop - sl.start > 1:
                g = float(laws.glim[sl.start + min(i, sl.stop - sl.start - 2)])
                leads.setdefault(p, []).append((float(samples.s[sl][i]), float(r[0]) / g if g > 0 else np.inf, q))
    into = set()
    for ja, ka, jb, kb in samples.joins:
        for s_, k, p in ((ja, ka, jb), (jb, kb, ja)):
            sk = float(samples.s[samples.of(s_)][k % (samples.of(s_).stop - samples.of(s_).start)])
            into.update(frozenset((p, q)) for s, reach, q in leads.get(s_, ()) if q != p and abs(sk - s) <= reach)
    stacked |= {c for pa, _ia, pb, _jb, _t, _d, c in samples.shared if frozenset((pa, pb)) in into}
    span = {}                   # (stretch: {path: [s from, s to]})
    for pa, ia, pb, jb, _t, _d, c in samples.shared:
        for p, i in ((pa, ia), (pb, jb)):
            s = float(samples.s[samples.of(p)][i])
            lo, hi = span.setdefault(c, {}).get(p, (s, s))
            span[c][p] = (min(lo, s), max(hi, s))
    for c, by in span.items():  # (the road's own path going on into the structure: no join between them)
        if any(q in by and q != p and lo - reach <= s <= hi + reach
               for p, (lo, hi) in by.items() for s, reach, q in leads.get(p, ())):
            stacked.add(c)

    def lines(p, lo, hi, pair):
        return {(q, side) for s, q, side, reach, *_m in marks.get(p, ())
                if q not in pair and lo - reach <= s <= hi + reach}
    alone = {}                  # (stretch: {path: its marks the other path is not held alike by})
    for c, by in span.items():
        if len(by) == 2:
            (pa, (la, ha)), (pb, (lb, hb)) = by.items()
            mine, theirs = lines(pa, la, ha, (pa, pb)), lines(pb, lb, hb, (pa, pb))
            alone[c] = {pa: [m for m in marks.get(pa, ()) if (m[1], m[2]) in mine - theirs],
                        pb: [m for m in marks.get(pb, ()) if (m[1], m[2]) in theirs - mine]}

    def lean_of(pa, ia, pb, jb, d):
        # (one surface where their carriageways overlap; past it, the junction's grade over the ground between them)
        la = float(network.members[samples.member[samples.of(pa)][ia]].lane)
        lb = float(network.members[samples.member[samples.of(pb)][jb]].lane)
        return SHARED_EPS_M + JUNCTION_GRADE * max(d - la - lb, 0.0)

    def off(p, i, other, marks_c):
        # (the most its laws must take path p's sample i off the other road's ground, other, for its own clearances)
        si = float(samples.s[samples.of(p)][i])
        return max([(tq + need - g * abs(si - s) - other) if side == "over" else (other - (tq - need + g * abs(si - s)))
                    for s, _q, side, _reach, need, g, tq in marks_c.get(p, ())] or [0.0])
    for pa, ia, pb, jb, t, d, c in samples.shared:
        marks_c = alone.get(c, {})
        if c in stacked or not marks_c:
            continue
        sa, sb = samples.of(pa), samples.of(pb)
        ta = float(laws.t[sa.start + ia])
        tb = float((1.0 - t) * laws.t[sb.start + jb] + t * laws.t[sb.start + min(sb.stop - sb.start - 1, jb + 1)])
        if max(off(pa, ia, tb, marks_c), off(pb, jb, ta, marks_c)) > lean_of(pa, ia, pb, jb, d):
            stacked.add(c)
    out, posed = [], set()
    for pa, ia, pb, jb, t, d, c in samples.shared:
        if c in stacked:
            continue
        sa, sb = samples.of(pa), samples.of(pb)
        if not (bed[samples.member[sa][ia]] and bed[samples.member[sb][jb]]
                and bed[samples.member[sb][min(sb.stop - sb.start - 1, jb + 1)]]):
            continue
        # (a lean whose foot is the other path's sample is a law of two samples, the same from either: posed once. Each
        # pair's two samples are each the other's foot, so samples.shared gives it from both; once its filters above
        # have kept it, Popoli's programs gave 3,344 of their rows twice, #558)
        foot = sb.start + jb if t == 0.0 else sb.start + jb + 1 if t == 1.0 else None
        if foot is not None:
            key = frozenset((sa.start + ia, foot))
            if key in posed:
                continue
            posed.add(key)
        out.append(((pa, ia, pb, jb, "lean", lean_of(pa, ia, pb, jb, d), float(t)), int(c)))
    return out
