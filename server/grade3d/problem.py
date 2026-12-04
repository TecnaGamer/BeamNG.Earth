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
  into their node, are on one pavement while their travel lanes overlap, and one pavement holds one height at a
  place. A sample of one and the other's line beside it may differ by JUNCTION_GRADE times their distance (the
  pavement between them leaning that much); more is earth moved between the two, which costs as the earthwork does (
  "near": never a contradiction). So how far from the node each road is on the junction's ground depends on that grade
  and on how far the two move apart there. Not on a stretch where one passes over the other (a clearance of the two).
- A path shorter than MIN_STEP_M a step (a stub of a few cm between two members) has no vertical curve nor drive law:
  its samples are too close for one."""
from dataclasses import dataclass, field

import numpy as np

CLEAR_PAD_M = 1.5           # m past the upper's half width the lower is held under it (a shoulder, a parapet)
MIN_STEP_M = 0.5            # m: a path whose step is shorter has no vertical curve
MIN_SIN = 0.25              # the sine of the angle two paths cross at, at least (a crossing at 15 deg reaches 4x as far)
JUNCTION_GRADE = 0.04       # the lean of a junction's ground between two of its roads, at most without earthwork (a
                            # road eased onto its junction at this grade before: grading.JUNCTION_EASE_GRADE)


@dataclass
class Problem:
    """chains: [dict] one per path (laws.chain); couplings: [(chain a, sample i, chain b, sample j, kind, value)], kind
    "eq" (z_a = z_b) or "ge" (z_a - z_b >= value), or (chain a, sample i, chain b, sample j, "near", value, weight, t):
    |z_a - z_b's between its samples j and j + 1 at t of the way| is at most value for nothing, each metre more costing
    weight (the junctions' ground); why: [(what, index)] one per coupling: ("join", k) of samples.joins, ("clear", k) of
    samples.crossings, ("clear", ("volume", a, b)) of samples.volumes' members a and b, ("ground", k) of
    samples.shared; names: one per path, what it is made of (a contradiction is named by them)."""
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
    for k, (pa, ia, pb, ib, lay) in enumerate(samples.crossings):
        if lay.upper is None:
            continue
        (pu, iu, mu), (pl, il, ml) = ((pa, ia, lay.a), (pb, ib, lay.b)) if lay.upper == "a" else \
            ((pb, ib, lay.b), (pa, ia, lay.a))
        half_u = float(network.members[mu].half) + CLEAR_PAD_M
        half_l = float(network.members[ml].half) + CLEAR_PAD_M
        for ju, jl in sorted(over(network, samples, pu, iu, mu, pl, il, ml, half_u, half_l)):
            add((pu, ju, pl, jl, "ge", float(lay.need)), ("clear", k))
    for pa, ia, pb, ib, lay in samples.volumes:
        if lay.upper is None:
            continue
        (pu, iu), (pl, il) = ((pa, ia), (pb, ib)) if lay.upper == "a" else ((pb, ib), (pa, ia))
        add((pu, iu, pl, il, "ge", float(lay.need)), ("clear", ("volume",) + tuple(sorted((lay.a, lay.b)))))
    for k, (c, w) in enumerate(shared(network, samples, laws, pr.couplings)):
        add(c, ("ground", k))
    return pr


def shared(network, samples, laws, couplings):
    """The "near" couplings of the junctions' ground (the module doc) from samples.shared, with the weight of each: the
    earth between the two roads there, the metres of path the sample stands for times the width their travel lanes
    share (their lanes' half widths less the distance between their lines), at the faster's speed (laws.REF_KMH's
    scale, as a sample's own earthwork). A stretch one of whose samples a clearance of the two paths holds (couplings: "ge") is
    left out whole: one passes over the other there, and the clearance holds them. Roads on the ground only: a deck
    or a tunnel leaving the node is no ground (its part is made to leave it: held to the road beside it, DC's Capitol
    Crossing motorway stayed at the street's level past its portal, its trench across a street, a 9.6 m step, #230)."""
    from . import laws as _laws
    if not samples.shared:
        return []
    ground = np.array([m.kind == "ground" for m in network.members])
    held = set()
    for pa, ia, pb, ib, kind, *_r in couplings:
        if kind == "ge":
            held.add((pa, ia % (samples.of(pa).stop - samples.of(pa).start), pb))
            held.add((pb, ib % (samples.of(pb).stop - samples.of(pb).start), pa))
    stacked = {c for pa, ia, pb, jb, t, _d, c in samples.shared
               if (pa, ia, pb) in held or (pb, jb, pa) in held or (t > 0 and (pb, jb + 1, pa) in held)}
    lane = np.array([float(m.lane) for m in network.members])
    out = []
    for pa, ia, pb, jb, t, d, c in samples.shared:
        if c in stacked:
            continue
        sa, sb = samples.of(pa), samples.of(pb)
        if not (ground[samples.member[sa][ia]] and ground[samples.member[sb][jb]]
                and ground[samples.member[sb][min(sb.stop - sb.start - 1, jb + 1)]]):
            continue
        s = samples.s[sa]
        span = (s[min(len(s) - 1, ia + 1)] - s[max(0, ia - 1)]) / 2.0
        wide = max(0.0, float(lane[samples.member[sa][ia]] + lane[samples.member[sb][jb]]) - d)
        kmh = max(float(laws.kmh[sa][ia]), float(laws.kmh[sb][jb]))
        weight = span * wide * (kmh / _laws.REF_KMH) ** 2
        if weight > 0:
            out.append(((pa, ia, pb, jb, "near", JUNCTION_GRADE * d, float(weight), float(t)), c))
    return out
