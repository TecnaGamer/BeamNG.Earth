"""Step 3 of the 3D solve: every path sampled at an even step, and its joins and crossings located on the samples.

    sample(network, layers) -> Samples

A path of length L has n = max(1, round(L / STEP_M)) intervals of h = L / n, its samples at s = 0, h, ..., L, each on
the member the path is on there (its kind: a deck's samples are the deck's), with a sample exactly at each join and
crossing (grid: the nearest moved there, or one put in; the spacing then uneven, the kernel's ds). A join or a crossing
is that sample of each path; a crossing's samples carry its Layer. The samples of every path are also one flat array (off[p]: path p's first), as the ground is read for
them in one call.

A road is a volume, not a line (#155, the user: "a volume width as the road tall 4 mt and check on intersection where
the volume is violated that the intersection clear the given max height + deck height"): as wide as what drives on it
(Member.lane: a road's travel lanes, a track's train) and as tall as its headroom. Where the volumes of two paths at
different levels intersect in plan (volumes), each sample there is paired with the other path's sample nearest it, the
pair carrying its two members' Layer at that place (layers.layer, as a crossing's: the upper clears the lower by its
headroom and the upper's structure, unless the map joins the two places too near: "joined", "merge", "open"). Two at
one level are no pair: the map orders only what is at two levels."""
from dataclasses import dataclass, field

import numpy as np

import gradeshapes as _gsh

STEP_M = _gsh.STEP_M        # m: the target step along a path (a deck's and a dip's, as the interchange solve)
EVENT_MERGE_M = 0.05        # m: a join or crossing this near a sample (or another) is at it
MIN_GAP = 0.25              # of the step: a sample moved to an event keeps this far from its neighbours


@dataclass
class Samples:
    """xy (N, 2) of every path's samples, path after path; off (P + 1,): path p's are off[p]:off[p + 1]; s (N,) each one's
    arc length on its path; h (P,) each path's step; member (N,) the member each is on; joins [(path a, sample a, path b,
    sample b)] (the sample indices within their paths); crossings [(path a, sample a, path b, sample b, Layer)];
    volumes [(path a, sample a, path b, sample b, Layer)]: where two paths' volumes at two levels intersect (volumes)."""
    xy: np.ndarray
    off: np.ndarray
    s: np.ndarray
    h: np.ndarray
    member: np.ndarray
    joins: list
    crossings: list
    volumes: list = field(default_factory=list)
    shared: list = field(default_factory=list)      # (shared_ground: the junctions' ground)

    def of(self, p):
        """slice of path p's samples in the flat arrays."""
        return slice(int(self.off[p]), int(self.off[p + 1]))

    def __len__(self):
        return len(self.s)


def intervals(length, step=STEP_M):
    """(n intervals, h) of a path of length m at the target step."""
    n = max(1, int(round(float(length) / step)))
    return n, float(length) / n


def _along(net, path, s):
    """(xy (k, 2), member (k,)) of the path at its arc lengths s (sorted)."""
    xy = np.empty((len(s), 2))
    mem = np.empty(len(s), np.int64)
    k = np.clip(np.searchsorted(path.start, s, side="right") - 1, 0, len(path.parts) - 1)
    for part in np.unique(k):
        sel = k == part
        i, forward = path.parts[part]
        line, cum = net.lines[i], np.asarray(net.s[i], np.float64)
        local = s[sel] - path.start[part]
        if not forward:
            local = float(net.L[i]) - local
        local = np.clip(local, 0.0, float(net.L[i]))
        if len(line) < 2:
            xy[sel] = line[0]
        else:
            xy[sel, 0] = np.interp(local, cum, line[:, 0])
            xy[sel, 1] = np.interp(local, cum, line[:, 1])
        mem[sel] = i
    return xy, mem


def locate(network, path_s, i, s):
    """(path, sample index) nearest member i's arc length s (path_s: each path's samples' arc lengths)."""
    p, sp = network.path_s(i, s)
    sv = path_s[p]
    k = int(np.clip(np.searchsorted(sv, sp), 1, max(1, len(sv) - 1))) if len(sv) > 1 else 0
    if len(sv) > 1 and abs(sv[k - 1] - sp) <= abs(sv[k] - sp):
        k -= 1
    return p, k


def grid(length, events, step=STEP_M):
    """The arc lengths of a path's samples: an even step (intervals), with a sample exactly at each event (a join's or
    a crossing's place on it): the nearest even sample moved there where that keeps it more than MIN_GAP of the step
    from its neighbours, else one put in (events within EVENT_MERGE_M of each other are one)."""
    n, h = intervals(length, step)
    s = np.linspace(0.0, length, n + 1) if length > 0 else np.zeros(1)
    if length <= 0 or not len(events):
        return s
    ev = np.unique(np.clip(np.asarray(events, np.float64), 0.0, length))
    ev = ev[np.r_[True, np.diff(ev) > EVENT_MERGE_M]]
    moved = np.zeros(len(s), bool)
    extra = []
    for e in ev.tolist():
        k = int(round(e / h))
        if abs(s[k] - e) <= EVENT_MERGE_M:
            moved[k] = True
            continue
        lo = s[k - 1] if k > 0 else -np.inf
        hi = s[k + 1] if k < n else np.inf
        if 0 < k < n and not moved[k] and e - lo > MIN_GAP * h and hi - e > MIN_GAP * h:
            s[k] = e
            moved[k] = True
        else:
            extra.append(e)
    if extra:
        s = np.unique(np.r_[s, extra])
    return s


def sample(network, layers=()):
    """The Samples of the network's paths (step 1) and its crossings' Layers (step 2; their order is the network's
    crossings'), a sample exactly at each join and crossing."""
    net = network.net
    events = [[] for _ in network.paths]
    for a, sa, b, sb in network.joins:
        for i, si in ((a, sa), (b, sb)):
            p, sp = network.path_s(i, si)
            events[p].append(sp)
    for x in layers:
        for i, si in ((x.a, x.sa), (x.b, x.sb)):
            p, sp = network.path_s(i, si)
            events[p].append(sp)
    xys, ss, mems, hs, off = [], [], [], [], [0]
    for path, ev in zip(network.paths, events):
        n, h = intervals(path.length)
        s = grid(path.length, ev)
        xy, mem = _along(net, path, s)
        xys.append(xy)
        ss.append(s)
        mems.append(mem)
        hs.append(h if path.length > 0 else 0.0)
        off.append(off[-1] + len(s))
    h = np.asarray(hs, np.float64)
    joins = []
    for a, sa, b, sb in network.joins:
        joins.append(locate(network, ss, a, sa) + locate(network, ss, b, sb))
    crossings = []
    for x in layers:
        crossings.append(locate(network, ss, x.a, x.sa) + locate(network, ss, x.b, x.sb) + (x,))
    cat = (lambda v, w: np.concatenate(v) if v else np.zeros(w))
    sm = Samples(cat(xys, (0, 2)).reshape(-1, 2), np.asarray(off, np.int64), cat(ss, 0), h,
                 cat(mems, 0).astype(np.int64), joins, crossings)
    from . import layers as _layers
    sm.volumes = volumes(network, sm, _layers.Reach(network))
    sm.shared = shared_ground(network, sm)
    return sm


def _foot(sm, pid, a, b):
    """(j, t, d) of each sample a on the line of sample b's path by b: the foot of a on it lies between that path's
    samples j and j + 1 (flat indices) at t of the way (0..1), d m from a."""
    q = sm.xy[a]
    j = b.astype(np.int64).copy()
    t = np.zeros(len(a))
    d = np.hypot(*(q - sm.xy[b]).T)
    for j0, j1 in ((b - 1, b), (b, b + 1)):
        ok = (j0 >= sm.off[pid[b]]) & (j1 < sm.off[pid[b] + 1])
        u = sm.xy[np.where(ok, j0, b)]
        ab = sm.xy[np.where(ok, j1, b)] - u
        tt = np.clip(np.einsum("ij,ij->i", q - u, ab) / np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-12), 0.0, 1.0)
        dd = np.hypot(*(u + tt[:, None] * ab - q).T)
        better = ok & (dd < d - 1e-9)
        j, t, d = np.where(better, j0, j), np.where(better, tt, t), np.where(better, dd, d)
    return j, t, d


def shared_ground(network, sm):
    """[(path a, sample a, path b, sample j, t, d, stretch)]: the junctions' ground (#230, the user: "road leading to
    junctions should not be fixed separatedly we should expand junction ground road grading, up to a distance variable
    depending on grade and movement on the ground connection node").

    Two roads the map joins leave their node side by side: for as long as no wall fits between them (their lines
    nearer than their travel lanes' half widths, Member.lane, and a wall's band, shoulders.wall_band: the grading's
    ground flat at the lower's level, then its climb), the two are on one pavement, which holds one height at a place
    (#410: Kawazu's two roads forking and joining again 6.4 to 7.3 m apart and 2 to 3.3 m apart in height, a wall's faces
    inside both carriageways, 0.77 m ledges on their wheel tracks). Farther apart their room and wall take it
    (grade3d.plan's room law, #319: it begins where this band ends). Each sample of one there (a), with the other's
    line where it is nearest: between that path's samples j and j + 1 at t of the way, d m from a. By their lanes and
    not by the widths they are built to (Member.half, core): a slip road's graded core is 16 m wide at Boston's Storrow
    Drive for 2.4 m of lanes, and the trunk at the foot of its 3.8 m bank, 12 to 16 m from its line for 200 m, was held
    to it, the bridges it climbs to 0.6 g steeper.
    That band only on the stretch of the two paths' overlap that runs into a join of the two (_stretches, _merging:
    its number is the row's last): two roads merely passing near each other are not one junction. And on the ground
    all the way into that join, the node on the ground too: the ground past a deck or a tunnel is not its node's (two
    decks meeting at one node at Prague, their ground approaches side by side 35 m before it, were held to each other
    at their abutments). Where the carriageways of two roads on the ground overlap (their lines nearer than their
    travel lanes' half widths together), joined or not, they stand on one ground: one pavement, one height at a place
    (AGENTS.md 3: a road on the ground stays at its ground). Perth's Morley Drive roundabout and the slip lane passing
    it 7 m off, at grade on flat ground and joined only 90 m on, were solved 1.4 m apart, the slip lane's carriageway
    over the roundabout's wheel track: a 1.6 m step there (#321). Which of them hold (not where one passes over the
    other) is the problem's (problem.pose). Two tracks on the ground alike, by their gauges (Member.lane): the two
    the map joins at a switch lie on one bed into it (Silistra's, 0.7 to 1.4 m apart, left 0.25 to 0.3 m apart in
    height there, #512); a road and a track never (a level crossing is the map's join, not a pavement)."""
    from scipy.spatial import cKDTree
    if len(sm.s) < 2:
        return []
    pid = np.repeat(np.arange(len(sm.h)), np.diff(sm.off))
    from . import shoulders
    band = shoulders.wall_band()
    lane = np.array([float(m.lane) for m in network.members])[sm.member]
    ground = np.array([m.kind in ("ground", "rail") for m in network.members])[sm.member]
    rail = np.array([m.kind == "rail" for m in network.members])[sm.member]
    pr = cKDTree(sm.xy).query_pairs(2.0 * float(lane.max()) + band + float(sm.h.max()), output_type="ndarray")
    if not len(pr):
        return []
    pr = np.r_[pr, pr[:, ::-1]]
    a, b = pr[:, 0], pr[:, 1]
    ok = (pid[a] != pid[b]) & ground[a] & ground[b] & (rail[a] == rail[b])     # (two roads, or two tracks)
    a, b = a[ok], b[ok]
    apart = _to_line(sm, pid, a, b)
    ok = apart < lane[a] + lane[b] + band
    a, b, apart = a[ok], b[ok], apart[ok]
    if not len(a):
        return []
    stretch = _stretches(sm, pid, a, b)
    into = _merging(sm, a, b, stretch)
    # (into a join: the band; joined or not: where the carriageways overlap)
    ok = np.isin(stretch, np.fromiter(into, np.int64, len(into))) | (apart < lane[a] + lane[b])
    a, b, stretch = a[ok], b[ok], stretch[ok]
    if not len(a):
        return []
    j, t, d = _foot(sm, pid, a, b)
    # (one row per sample and other path: its nearest place on that path's line)
    o = np.lexsort((np.hypot(*(sm.xy[a] - sm.xy[b]).T), d, pid[b], a))
    a, b, j, t, d, stretch = a[o], b[o], j[o], t[o], d[o], stretch[o]
    first = np.r_[True, (a[1:] != a[:-1]) | (pid[b][1:] != pid[b][:-1])]
    a, b, j, t, d, stretch = a[first], b[first], j[first], t[first], d[first], stretch[first]
    # (a foot at the end of its segment is the next sample's place: (j + 1, 0))
    end = t >= 1.0
    j, t = np.where(end, j + 1, j), np.where(end, 0.0, t)
    # (two samples each the other's foot, on each other's sample: one place pair, one law, said by the lower; posed from
    # both, Popoli's programs gave 3,344 of their rows twice, #558)
    at = t == 0.0
    both = set(zip(a[at].tolist(), j[at].tolist()))
    keep = ~(at & np.fromiter(((y, x) in both and x > y for x, y in zip(a.tolist(), j.tolist())), bool, len(a)))
    return [(int(pid[x]), int(x - sm.off[pid[x]]), int(pid[jj]), int(jj - sm.off[pid[jj]]), float(tt), float(dd), int(c))
            for x, jj, tt, dd, c in zip(a[keep].tolist(), j[keep].tolist(), t[keep].tolist(), d[keep].tolist(),
                                        stretch[keep].tolist())]


def _to_line(sm, pid, a, b):
    """The distance from each sample a to the line of sample b's path by b (its segments either side of b)."""
    q = sm.xy[a]
    best = np.hypot(*(q - sm.xy[b]).T)
    for j0, j1 in ((b - 1, b), (b, b + 1)):
        ok = (j0 >= sm.off[pid[b]]) & (j1 < sm.off[pid[b] + 1])
        u = sm.xy[np.where(ok, j0, b)]
        ab = sm.xy[np.where(ok, j1, b)] - u
        t = np.clip(np.einsum("ij,ij->i", q - u, ab) / np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-12), 0.0, 1.0)
        best = np.where(ok, np.minimum(best, np.hypot(*(u + t[:, None] * ab - q).T)), best)
    return best


def _stretches(sm, pid, a, b):
    """(stretch of each pair (a[k], b[k]): an int), for pairs of samples a sample's line inside the other's volume: one
    stretch where such pairs of two paths touch one another along those paths (a sample and the next on its path both
    in pairs with the other path), whatever their levels."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    n, npath = len(sm.s), len(sm.h)
    pid, a, b = pid.astype(np.int64), a.astype(np.int64), b.astype(np.int64)
    pk = np.minimum(pid[a], pid[b]) * npath + np.maximum(pid[a], pid[b])     # (the two paths)
    key, inv = np.unique(np.r_[pk * n + a, pk * n + b], return_inverse=True)
    m = len(a)
    ea, eb = [inv[:m]], [inv[m:]]
    nxt = np.flatnonzero((key[1:] == key[:-1] + 1) & (pid[key[1:] % n] == pid[key[:-1] % n]))
    ea.append(nxt)
    eb.append(nxt + 1)
    ea, eb = np.concatenate(ea), np.concatenate(eb)
    _k, comp = connected_components(coo_matrix((np.ones(len(ea)), (ea, eb)), shape=(len(key), len(key))),
                                    directed=False)
    return comp[inv[:m]]


def _merging(sm, a, b, stretch):
    """{stretch: [(sample, sample)]}: the stretches (_stretches' of the pairs a, b) that run into a join of their two
    paths, with those joins (flat samples): a join's two samples are one place, so they are a pair of the stretch they
    end."""
    n = len(sm.s)
    key = a.astype(np.int64) * n + b
    o = np.argsort(key, kind="stable")
    ks = key[o]
    out = {}
    for pa, ia, pb, ib in sm.joins:
        if pa == pb:
            continue
        ja = int(sm.off[pa]) + int(ia) % int(sm.off[pa + 1] - sm.off[pa])
        jb = int(sm.off[pb]) + int(ib) % int(sm.off[pb + 1] - sm.off[pb])
        for x, y in ((ja, jb), (jb, ja)):
            k = int(np.searchsorted(ks, x * n + y))
            if k < len(ks) and int(ks[k]) == x * n + y:
                got = out.setdefault(int(stretch[o[k]]), [])
                if (ja, jb) not in got:
                    got.append((ja, jb))
                break
    return out


def _merges(network, sm, pid, reach, lay, ka, kb, joins):
    """Whether the pair of samples ka and kb (Layer lay, a clearance), on a stretch that runs into the joins [(sample,
    sample)] of its two paths, is the one merging into the other there: from one of those joins its structures' own
    paths (a deck's, a tunnel's) climb less than the clearance to the pair, each at its grade (reach.climb), the road on
    the ground it joins standing where it is. With no structure in the pair, never."""
    kind = [network.members[int(sm.member[k])].kind for k in (ka, kb)]
    sides = [k for k, kd in zip((ka, kb), kind) if kd in _gsh.STRUCTURES]
    if not sides:
        return False
    for ja, jb in joins:
        at = {int(pid[ja]): ja, int(pid[jb]): jb}
        if sum(reach.climb(int(pid[k]), float(sm.s[k]), float(sm.s[at[int(pid[k])]])) for k in sides) < lay.need:
            return True
    return False


def volumes(network, sm, reach):
    """[(path a, sample a, path b, sample b, Layer)]: where two paths' volumes at two levels intersect in plan (the
    module doc), each sample with the other path's nearest, the Layer that of their members there (reach:
    layers.Reach(network)).

    A road does not pass under or over the carriageway it merges into ("merge"). To join a road its line runs into
    that road's width, at a shallow angle for tens of metres, and where the map has it a tunnel or a deck up to their
    node the pairs of that stretch asked it clear under or over the very road it meets there. On the stretch of two
    paths' overlap that runs into a join of the two (_merging), a pair holds its clearance only where the structure's
    own path climbs it from the join at its grade (_merges): the road on the ground it joins is not bent to make the
    room. layers' "joined" counts both roads' climb, the street's own 14 % too: Issy's car park exit, a tunnel to its
    node on Rue Aristide Briand, was held 5.15 m under the street 20 m from there, 0.33 m more than the two can part
    and the block had no answer; where they could, the street rose 1.05 m and fell 1.18 m on flat ground for it (#199).
    Yokohama's link deck beside the motorway it joins 28 m on was held 6.35 m over it.

    A sample's pair is the other path's nearest sample, whatever its level; at one level they are no pair. (Perth: a
    ramp and a primary road leave one node and part, each onto a bridge of its own over the freeway. A sample of the
    primary still on its ground, 4.6 m from the ramp's line, lay by the ramp's last ground sample and its first deck
    sample alike; with the pairs at one level dropped first, it was paired with the deck sample and the ramp asked
    5.05 m over it 2 m from its own abutment, #155.) A path's nearest samples of itself are its neighbours: its own
    pairs are at two levels only (a helix's turns).

    One stretch of two paths overlapping (_stretches: at any level) holds one order. Where the map's levels ask each
    over the other on it, the two are side by side, their structures' ends a few metres apart along them, and no pair
    of it holds a clearance ("beside"; the user agreed, #155: Porte Maillot's two tubes, their portals 3.4 m apart and
    1 m apart along the road, each asked 5.15 m over the other there). A road stacked over another keeps one order."""
    from dataclasses import replace
    from scipy.spatial import cKDTree
    from . import layers as _layers
    if len(sm.s) < 2:
        return []
    ms = network.members
    pid = np.repeat(np.arange(len(sm.h)), np.diff(sm.off))
    lane = np.array([float(m.lane) for m in ms])[sm.member]
    pr = cKDTree(sm.xy).query_pairs(2.0 * float(lane.max()) + float(sm.h.max()), output_type="ndarray")
    if not len(pr):
        return []
    pr = np.r_[pr, pr[:, ::-1]]
    a, b = pr[:, 0], pr[:, 1]
    d = _to_line(sm, pid, a, b)
    ok = d <= lane[b]
    a, b, d = a[ok], b[ok], d[ok]
    stretch = _stretches(sm, pid, a, b) if len(a) else np.zeros(0, np.int64)
    # (two levels: _over's order, (the kind's band, the level), differs)
    band = np.array([float(_gsh.LEVEL_BAND[m.kind]) for m in ms])[sm.member]
    level = np.array([float(m.level) for m in ms])[sm.member]
    two = (band[a] != band[b]) | (level[a] != level[b])
    ok = two | (pid[a] != pid[b])
    a, b, d, stretch, two = a[ok], b[ok], d[ok], stretch[ok], two[ok]
    merging = _merging(sm, a, b, stretch) if len(a) else {}
    # (one pair per sample and other path: its nearest sample, by its line, then by the samples' own distance)
    o = np.lexsort((np.hypot(*(sm.xy[a] - sm.xy[b]).T), d, pid[b], a))
    a, b, stretch, two = a[o], b[o], stretch[o], two[o]
    first = np.r_[True, (a[1:] != a[:-1]) | (pid[b][1:] != pid[b][:-1])] if len(a) else np.zeros(0, bool)
    first &= two
    pairs, at = np.unique(np.sort(np.c_[a[first], b[first]], axis=1), axis=0, return_index=True)
    stretch = stretch[first][at]
    # (each sample's arc length on its own member, as layers.layer reads a place)
    start = np.zeros(len(ms))
    fwd = np.ones(len(ms), bool)
    for path in network.paths:
        for (i, f), s0 in zip(path.parts, path.start):
            start[i], fwd[i] = s0, f
    mem = sm.member
    ms_s = np.where(fwd[mem], sm.s - start[mem], np.asarray(network.net.L, np.float64)[mem] - (sm.s - start[mem]))
    out, orders = [], {}
    for (ka, kb), c in zip(pairs.tolist(), stretch.tolist()):
        pa, pb, ma, mb = int(pid[ka]), int(pid[kb]), int(mem[ka]), int(mem[kb])
        lay = _layers.layer(network, ma, float(ms_s[ka]), mb, float(ms_s[kb]), (sm.xy[ka] + sm.xy[kb]) / 2.0, reach)
        if lay.upper is not None and c in merging and _merges(network, sm, pid, reach, lay, ka, kb, merging[c]):
            lay = replace(lay, upper=None, need=0.0, why="merge")
        out.append((pa, ka - int(sm.off[pa]), pb, kb - int(sm.off[pb]), lay))
        if lay.upper is not None:
            # (the order: which path is over; a path over itself, whether its later place is over its earlier one)
            up, lo = (ka, kb) if lay.upper == "a" else (kb, ka)
            orders.setdefault(c, set()).add(int(pid[up]) if pa != pb else -1 - int(sm.s[up] > sm.s[lo]))
    return [(pa, ia, pb, ib, replace(lay, upper=None, need=0.0, why="beside")
             if lay.upper is not None and len(orders[c]) > 1 else lay)
            for (pa, ia, pb, ib, lay), c in zip(out, stretch.tolist())]
