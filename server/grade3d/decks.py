"""Step 8 of the 3D solve: a road on the ground over a tube, a tunnel or a deck (#119, the user 2026-11-27).

    find(network, samples, problem, z, lo, hi) -> [(fid, xy_a (2,), xy_b (2,))]

Where a road the map has on the ground crosses over a road or track the map puts in a tunnel, the tube is a tunnel by
default: the ground over it is the upper road's lid, the tube's hole cut through it. Where the terrain has no room to
model that, the upper road is a deck over the tube instead, the ground under it cut to the tube's floor:
- the tube's opening within MOUTH_M of the upper road's edge (along the lower road, across the angle they cross at):
  the terrain cannot hold the opening between them. The A23's residential street crosses Erzherzog-Karl-Strasse 5.9 m
  inside its tunnel: the mouth graded the ground to the floor 4 m in from the portal, under the street's half, and the
  street stood 0.5-2 m over its own ground, a 3.7 m step.
- the cover over the tube's vault thinner than SOIL_M: the solve's upper less its lower less the clearance it needs.
One decision per crossing of an upper road over a tube, taken on the least cover over the clearance's reach. The deck
spans the lower road's half width and CLEAR_PAD_M either side, across the angle, and its ends are square: at a skewed
crossing an end whose acute corner lies beside the lower road where it is out of its tube is made longer, until the
whole of that end lies that far from the lower road's line (the upper's half width, or its core where that is wider,
times the angle's cotangent more: the user, #187, "real world deck can be slanted maybe beamng cant so just make the
bridge longer under the slanted decks"; reaching only the lower road's half and pad along its centre line, the SR17's
deck at Popoli, 39 degrees over Via Aldo Moro by its portal, had a corner of an end 2.4 m inside its open lanes and the
approach's ground a 5 m cliff there). An end whose corner lies over the tube stands on its roof as it is: made longer
too, the decks over the Vienna lids' tubes, 20 to 140 m from their openings, ran 20 to 40 m on into the streets and
junctions round them. A longer end goes on only as far as the upper road runs alone: it stops where another road's band
at its level begins (_alone; the user, #187, "Stop at other roads": the junction there sets the heights), never short
of the lower road's half and pad. Lengthened 12 m on, the S1's deck at Rautenweg ran into the 19 m wide road beside it
and stood 0.4-0.5 m under that road's surface, a 2.5 g crest at its end. One road's decks within
MOUTH_M of each other are one (a strip of ground that short between two decks is no more modelled than the opening). A
crossing belongs to the block whose core holds it (lo..hi), as its heights do.

A crossing's approach (#319): where a road on the ground crosses over another at a shallow angle, the two run beside
each other on the way in, the upper climbing to its clearance, with less room between their travel lanes than the
wall's band between two roads at other levels (shoulders.wall_band): no wall stands there but in their lanes, and no
move in plan opens it (the two meet at the crossing). That stretch is the crossing's structure: the upper road is a deck
there, the crossing's own extended back along it until the two have the wall's room again or stand within
grading.WALL_CUT_M of each other (approaches: the ends are where the room's rule is met again), the ground under it the
lower road's. Only where they run beside each other on the way in (within problem.MIN_SIN of parallel somewhere along
it): a crossing at an angle has no such stretch. The room's laws and the moves (plan) leave such a stretch to it."""
import numpy as np

from . import problem as _problem

MOUTH_M = 4.0               # m: grading.MOUTH_PLAN_M, the mouth's own grading into the tube
SOIL_M = 0.7                # m: roads.BORE_FIT_M, the soil kept between a tube's vault and a road over it
UPPER = ("ground",)         # the upper member's kinds: a road on the ground (a track's beds are the railways')


def _in_tube(m):
    return m.kind == "tunnel" or (m.kind == "rail" and float(m.level) < 0)


def _to_portals(net, sm, p, i):
    """(back, ahead): m along path p from its sample i to where the tube it is in opens (its member no longer in a
    tunnel), back along the path and ahead along it; inf a way the path ends inside the tube (it goes on in another
    path: no opening there)."""
    sl = sm.of(p)
    mem, s = sm.member[sl], sm.s[sl]
    out = []
    for step in (-1, 1):
        j = i
        while 0 <= j + step < len(mem) and _in_tube(net.members[int(mem[j + step])]):
            j += step
        out.append(abs(float(s[j + step] + s[j]) / 2 - float(s[i])) if 0 <= j + step < len(mem) else np.inf)
    return out[0], out[1]


ALONE_STEP_M = 0.25          # m between the points of a longer end a band is looked for at


def _bands(net, sm):
    """(a (n, 2), b (n, 2), half (n,), path (n,), level (n,)) of every path's line out of a tube, segment by segment
    between its samples: the band each road's carriageway covers."""
    tube = np.array([_in_tube(m) for m in net.members], bool)
    half = np.array([float(m.half) for m in net.members], np.float64)
    level = np.array([float(m.level) for m in net.members], np.float64)
    path = np.repeat(np.arange(len(sm.off) - 1), np.diff(sm.off))
    i = np.flatnonzero(path[:-1] == path[1:])
    i = i[~tube[np.asarray(sm.member, np.int64)[i]]]
    mem = np.asarray(sm.member, np.int64)[i]
    return sm.xy[i], sm.xy[i + 1], half[mem], path[i], level[mem]


def _alone(bands, sm, pu, pl, level, s0, side, upto, wide):
    """m along path pu from its arc s0, toward side (-1 back, +1 ahead), up to upto, that its carriageway (wide each side
    of its line) runs clear of every other road's band at its level (bands: _bands), the lower road's path pl left out:
    the first point within wide plus that road's half of its line, else upto."""
    a_, b_, half, path, lvl = bands
    sl = sm.of(pu)
    s, xy = sm.s[sl], sm.xy[sl]
    arcs = np.arange(0.0, upto + ALONE_STEP_M, ALONE_STEP_M)
    at = np.clip(s0 + side * arcs, s[0], s[-1])
    q = np.stack([np.interp(at, s, xy[:, 0]), np.interp(at, s, xy[:, 1])], axis=1)
    reach = upto + wide + half + np.hypot(*(b_ - a_).T)
    near = (path != pu) & (path != pl) & (lvl == level) & (np.minimum(np.hypot(*(a_ - q[0]).T),
                                                                       np.hypot(*(b_ - q[0]).T)) <= reach)
    if not near.any():
        return upto
    a_, b_, half = a_[near], b_[near], half[near]
    d = b_ - a_
    ll = np.maximum((d * d).sum(1), 1e-12)
    t = np.clip(((q[:, None, :] - a_[None]) * d[None]).sum(2) / ll[None], 0.0, 1.0)
    gap = np.hypot(*(q[:, None, :] - a_[None] - t[..., None] * d[None]).transpose(2, 0, 1)) - half[None]
    hit = np.flatnonzero((gap < wide).any(1))
    return float(arcs[hit[0]]) if len(hit) else upto


def _at(sm, p, s0):
    """The point of path p at arc s0 (clipped to the path)."""
    sl = sm.of(p)
    s, xy = sm.s[sl], sm.xy[sl]
    s0 = float(np.clip(s0, s[0], s[-1]))
    return np.array([np.interp(s0, s, xy[:, 0]), np.interp(s0, s, xy[:, 1])])


def _lane(m):
    return float(m.lane if m.lane is not None else m.half)


def approaches(net, sm, z=None):
    """[(upper path, lower path, s_a, s_b, upper member, crossing (path, sample))]: each crossing's approach (the module's
    doc): the stretch of the upper road (a road on the ground) along its path, from the crossing back and ahead to where
    it has the wall's room beside the lower path again (the room between their travel lanes, along the line to its
    nearest point, the wall's band at least) or, with heights z, stands within grading.WALL_CUT_M of it; only where
    the two run within problem.MIN_SIN of parallel somewhere along it. z None: by the room alone (the plan's room laws,
    before the heights)."""
    import grading
    from . import shoulders
    band = shoulders.wall_band()
    cut = float(grading.WALL_CUT_M)
    cos_beside = float(np.sqrt(1.0 - _problem.MIN_SIN ** 2))
    out = []
    for pa, ia, pb, ib, lay in sm.crossings:
        if lay.upper is None:
            continue
        (pu, iu, mu), (pl, il, ml) = ((pa, ia, lay.a), (pb, ib, lay.b)) if lay.upper == "a" else             ((pb, ib, lay.b), (pa, ia, lay.a))
        mU = net.members[mu]
        if mU.kind not in UPPER or pu == pl:
            continue
        su, sl = sm.of(pu), sm.of(pl)
        xu, xl = sm.xy[su], sm.xy[sl]
        if len(xl) < 2:
            continue
        mem_u, mem_l = sm.member[su], sm.member[sl]
        lane_l = np.array([_lane(net.members[int(m)]) for m in mem_l])
        dl = np.diff(xl, axis=0)
        ll = np.maximum((dl * dl).sum(1), 1e-12)
        iu = iu % len(xu)
        ends, beside = [], False
        for step in (-1, 1):
            j, met = iu, False
            while 0 <= j + step < len(xu) and net.members[int(mem_u[j + step])].kind in UPPER:
                q = xu[j + step]
                t = np.clip(((q - xl[:-1]) * dl).sum(1) / ll, 0.0, 1.0)
                d = np.hypot(*(xl[:-1] + t[:, None] * dl - q).T)
                k = int(np.argmin(d))
                gap = float(d[k]) - _lane(net.members[int(mem_u[j + step])]) -                     float(lane_l[k] + (lane_l[k + 1] - lane_l[k]) * t[k])
                met = gap >= band
                if z is not None and not met:
                    zl = float(z[sl.start + k] + (z[sl.start + k + 1] - z[sl.start + k]) * t[k])
                    met = abs(float(z[su.start + j + step]) - zl) <= cut
                if met:
                    break
                tu = _problem.tangent(sm, pu, j + step)
                beside |= abs(float(tu @ (dl[k] / np.sqrt(ll[k])))) >= cos_beside
                j += step
            ends.append(float(sm.s[su][j + step if met else j]))   # (the end: where the room's rule is met again)
        if beside and ends[1] > ends[0]:
            out.append((pu, pl, ends[0], ends[1], mu, (pu, iu)))
    return out


def find(net, sm, pr, z, lo=None, hi=None):
    """[(fid, xy_a, xy_b)] of the decks: the upper road's span over each tube it has no room to be a tunnel over."""
    from . import outputs
    spans = {}                  # (path, fid) -> [(s_a, s_b)]
    bands = None                # (_bands, made when an end is made longer)
    for pa, ia, pb, ib, lay in sm.crossings:
        if lay.upper is None:
            continue
        (pu, iu, mu), (pl, il, ml) = ((pa, ia, lay.a), (pb, ib, lay.b)) if lay.upper == "a" else \
            ((pb, ib, lay.b), (pa, ia, lay.a))
        mU, mL = net.members[mu], net.members[ml]
        if mU.kind not in UPPER or not _in_tube(mL):
            continue
        q = sm.xy[sm.of(pu)][iu]
        if lo is not None and (np.any(q < lo) or np.any(q >= hi)):
            continue
        t1, t2 = _problem.tangent(sm, pu, iu), _problem.tangent(sm, pl, il)
        sin = max(_problem.MIN_SIN, abs(float(t1[0] * t2[1] - t1[1] * t2[0])))
        ou, ol = sm.off[pu], sm.off[pl]
        # (the least cover over the clearance's reach, the pairs the solve held apart there)
        ru = _problem._reach(sm, pu, iu, pl, il, float(mL.half) + _problem.CLEAR_PAD_M)
        rl = _problem._reach(sm, pl, il, pu, iu, float(mU.half) + _problem.CLEAR_PAD_M)
        cover = min(float(z[ou + iu] - z[ol + j]) for j in rl)
        cover = min(cover, min(float(z[ou + j] - z[ol + il]) for j in ru)) - float(lay.need)
        portals = _to_portals(net, sm, pl, il)
        gap = min(portals) - float(mU.half) / sin
        if gap >= MOUTH_M and cover >= SOIL_M:
            continue
        # (square ends: each end's acute corner, at the upper's half width or its wider core, lies |cos| r + |sin| w
        # along the lower road from the crossing, its way along it the end's times the sign of the cosine; where the
        # lower road is out of its tube there (its opening that way no farther), its open lanes are cleared: that end
        # reaches the cotangent times w further, as far as the upper road runs alone (_alone). Over the tube the corner
        # stands on its roof)
        H = float(mL.half) + _problem.CLEAR_PAD_M
        wide = max(float(mU.half), float(mU.core) if mU.core is not None else 0.0)
        cos = np.sqrt(1.0 - sin * sin)
        sgn = 1.0 if float(t1[0] * t2[0] + t1[1] * t2[1]) >= 0.0 else -1.0
        corner = H / sin * cos + wide * sin
        r = [H / sin, H / sin]
        s0 = float(sm.s[ou + iu])
        for e, side in ((0, -1.0), (1, 1.0)):
            if corner >= portals[1 if side * sgn > 0 else 0]:
                if bands is None:
                    bands = _bands(net, sm)
                far = _alone(bands, sm, pu, pl, float(mU.level), s0, side, (H + wide * cos) / sin, wide)
                r[e] = max(r[e], far)
        spans.setdefault((pu, outputs.fid_of(mU)), []).append((s0 - r[0], s0 + r[1]))
    for pu, _pl, sa, sb, _mu, (_p, iu) in approaches(net, sm, z):   # (each crossing's approach: the module's doc)
        q = sm.xy[sm.of(pu)][iu]
        if lo is not None and (np.any(q < lo) or np.any(q >= hi)):
            continue
        path = net.paths[pu]
        for k, (i, _fw) in enumerate(path.parts):     # (each road of the path the stretch runs on: its own deck)
            a, b = max(sa, float(path.start[k])), min(sb, float(path.start[k] + net.net.L[i]))
            if b - a > 1e-6:
                spans.setdefault((pu, outputs.fid_of(net.members[i])), []).append((a, b))
    out = []
    for (p, fid), ss in sorted(spans.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        ss.sort()
        merged = [list(ss[0])]
        for a, b in ss[1:]:
            if a - merged[-1][1] < MOUTH_M:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        for a, b in merged:
            out.append((fid, _at(sm, p, a), _at(sm, p, b)))
    return out
