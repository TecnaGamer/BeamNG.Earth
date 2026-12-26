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
    volumes [(path a, sample a, path b, sample b, Layer)]: where two paths' volumes at two levels intersect (volumes);
    shared [(path a, sample a, path b, sample j, t, d, stretch)]: where two roads on the ground are one pavement
    (shared_ground)."""
    xy: np.ndarray
    off: np.ndarray
    s: np.ndarray
    h: np.ndarray
    member: np.ndarray
    joins: list
    crossings: list
    volumes: list = field(default_factory=list)
    shared: list = field(default_factory=list)      # (shared_ground: the roads on the ground that are one pavement)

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
        elif len(local) <= 4 and len(cum) > 8:
            a = int(np.searchsorted(cum, local.min())) - 2
            b = int(np.searchsorted(cum, local.max())) + 2
            a, b = max(0, a), min(len(cum), b)
            if b - a < 2:
                a, b = 0, len(cum)
            xy[sel, 0] = np.interp(local, cum[a:b], line[a:b, 0])
            xy[sel, 1] = np.interp(local, cum[a:b], line[a:b, 1])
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
    crossings'), a sample exactly at each join and crossing, and at each part start (a portal, a bridge end, a level
    change: the first sample of the part that starts there; a breakpoint and a tunnel entrance's row are read there, #755)."""
    net = network.net
    events = [[float(x) for x in path.start[1:]] for path in network.paths]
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
    from dataclasses import replace
    from . import layers as _layers
    sm.shared = shared_ground(network, sm)
    # (a clearance between two places the map's joins and the one-pavement ties cannot part by its need is none: "joined",
    # the ties read as layers.Reach's; #714)
    reach = _layers.Reach(network, ties(network, sm))
    for k, (pa, ia, pb, ib, x) in enumerate(sm.crossings):
        if x.upper is not None:
            y = _layers.layer(network, x.a, x.sa, x.b, x.sb, x.q, reach)
            if y.upper is None:
                sm.crossings[k] = (pa, ia, pb, ib, replace(x, upper=None, need=0.0, why=y.why))
    sm.volumes = volumes(network, sm, reach)
    return sm


def ties(network, sm):
    """[(path a, s a, path b, s b, climb)]: the one-pavement pairs (shared_ground) of two members at one level, each sample
    with its foot on the other's line, climb the most the two may stand apart there before their terrain (problem.lean):
    the places layers.Reach holds together besides the map's joins. Two on the ground the map orders at two levels (a
    ground part past its own structure's end keeps the structure's level, layers._ordered_as) are no tie: their own
    clearance holds them apart."""
    from . import layers as _layers
    from . import problem as _problem
    out = []
    ms = network.members
    for pa, ia, pb, jb, t, d, _c in sm.shared:
        a = int(sm.off[pa]) + ia
        j = int(sm.off[pb]) + jb
        j1 = min(j + 1, int(sm.off[pb + 1]) - 1)
        ma, mb = ms[int(sm.member[a])], ms[int(sm.member[j1 if t > 0.5 else j])]
        if _layers._key(ma) != _layers._key(mb):
            continue
        out.append((pa, float(sm.s[a]), pb, float(sm.s[j] + t * (sm.s[j1] - sm.s[j])),
                    _problem.lean(d, float(ma.lane), float(mb.lane))))
    return out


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
    """[(path a, sample a, path b, sample j, t, d, stretch)]: where two roads (or two tracks) on the ground are one pavement
    (#230, #321, #410): each sample of one there (a), with the other's line where it is nearest: between that path's
    samples j and j + 1 at t of the way, d m from a.

    Two on the ground whose carriageways overlap (their lines nearer than their travel lanes' half widths together,
    Member.lane) stand on one ground, joined or not (Perth's Morley Drive roundabout and the slip lane passing it 7 m
    off, #321). Two the map joins leave their node side by side one pavement for as long as no wall fits between them
    (their lines nearer than their lanes' half widths and a wall's band, shoulders.wall_band: the stretch of their overlap
    that runs into a join of the two, _stretches and _merging: Kawazu's forks, #410). By their lanes, not by the width
    they are built to. A deck or a tunnel is no ground (the stacked pairs are the problem's, problem.pavement)."""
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
    ok = np.isin(stretch, np.fromiter(into, np.int64, len(into))) | (apart < lane[a] + lane[b])
    a, b, stretch = a[ok], b[ok], stretch[ok]
    if not len(a):
        return []
    j, t, d = _foot(sm, pid, a, b)
    # (a foot this near one of its two samples is at it, as an event is (EVENT_MERGE_M): a sample at a node the two roads
    # share falls a micrometre off the other's, and its row would read the next sample's by that sliver, #755)
    seg = sm.s[np.minimum(j + 1, sm.off[pid[b] + 1] - 1)] - sm.s[j]
    t = np.where(t * seg <= EVENT_MERGE_M, 0.0, np.where((1.0 - t) * seg <= EVENT_MERGE_M, 1.0, t))
    # (one row per sample and other path: its nearest place on that path's line)
    o = np.lexsort((np.hypot(*(sm.xy[a] - sm.xy[b]).T), d, pid[b], a))
    a, b, j, t, d, stretch = a[o], b[o], j[o], t[o], d[o], stretch[o]
    first = np.r_[True, (a[1:] != a[:-1]) | (pid[b][1:] != pid[b][:-1])]
    a, b, j, t, d, stretch = a[first], b[first], j[first], t[first], d[first], stretch[first]
    # (the foot's own sample, the nearer of the two it lies between; a pair whose foot is on a tunnel or a deck is none, and
    # one where exactly one of its two sides is on an approach (approaches: to its own structure's end, or to a structure
    # it is joined to mid-span). A ramp climbing out from under the street beside it cannot also be held to the street's
    # height: #691's rows held Vienna's ramp to within 0.1 m of a street it passes 3.95 m under, no answer, #708)
    foot = np.where(t > 0.5, np.minimum(j + 1, sm.off[pid[b] + 1] - 1), j)
    app = approaches(network, sm)
    ok = ground[foot] & (app[a] == app[foot])
    return [(int(pid[x]), int(x - sm.off[pid[x]]), int(pid[y]), int(jj - sm.off[pid[y]]), float(tt), float(dd), int(c))
            for x, y, jj, tt, dd, c in zip(a[ok].tolist(), b[ok].tolist(), j[ok].tolist(), t[ok].tolist(),
                                           d[ok].tolist(), stretch[ok].tolist())]


def approaches(network, sm):
    """(N,) bool: the samples on a path's approach to a structure (a deck, a tunnel): its ground run from one of its
    own structure's ends (a sample not on the ground next to one on it), or from where the map joins it to a
    structure's middle (a road leaving a bridge's span: it is at the deck's height there, not at its ground; #722,
    La Defense's car park storey roads (OSM level=1) entered from Rue Michel-Ange's bridge), back along the path to the
    nearest join of it (not that join's own sample), or to the path's end. The mid-span join's own sample is on it: it is
    on the span (one such, its join sample tied one pavement with the service road under the bridge, kept the block with
    no answer)."""
    kind = np.array([m.kind for m in network.members], dtype=object)[sm.member]
    ground = np.isin(kind, ("ground", "rail"))
    out = np.zeros(len(sm.s), bool)
    joined = {}
    for pa, ia, pb, ib in sm.joins:
        for p, i in ((pa, ia), (pb, ib)):
            joined.setdefault(p, set()).add(int(i) % int(sm.off[p + 1] - sm.off[p]))

    def run(p, k, step):
        lo, hi = int(sm.off[p]), int(sm.off[p + 1])
        js = joined.get(p, ())
        while 0 <= k < hi - lo and ground[lo + k] and k not in js:
            out[lo + k] = True
            k += step
    for p in range(len(sm.h)):
        lo, hi = int(sm.off[p]), int(sm.off[p + 1])
        g = ground[lo:hi]
        if g.all() or not g.any():
            continue
        for i in np.flatnonzero(g[:-1] != g[1:]).tolist():
            run(p, *((i, -1) if g[i] else (i + 1, 1)))      # (the ground sample at the structure's end, going away)
    net = network.net
    for (a, sa, b, sb), (pa, ia, pb, ib) in zip(network.joins, sm.joins):
        for (i, si, p, k), (j, sj) in (((a, sa, pa, ia), (b, sb)), ((b, sb, pb, ib), (a, sa))):
            mj = network.members[j]
            if network.members[i].kind not in ("ground", "rail") or mj.kind not in _gsh.STRUCTURES:
                continue
            if min(float(sj), float(net.L[j]) - float(sj)) <= _gsh.JOIN_M:
                continue                # (at the structure's end: its own path's approach, above, or a join of ends)
            n = int(sm.off[p + 1] - sm.off[p])
            k = int(k) % n
            out[int(sm.off[p]) + k] = True      # (the join's own sample too: it is at the deck's height, on its span)
            for step in (-1, 1):        # (from the join's own sample, each way along the path)
                if 0 <= k + step < n:
                    run(p, k + step, step)
    return out



def _to_line(sm, pid, a, b):
    """The distance from each sample a to the line of sample b's path by b (its segments either side of b)."""
    X, Y = np.ascontiguousarray(sm.xy[:, 0]), np.ascontiguousarray(sm.xy[:, 1])
    qx, qy, bx, by = X[a], Y[a], X[b], Y[b]
    best = np.hypot(qx - bx, qy - by)
    # (a segment past the path's end is the point b alone: a segment of no length, whose nearest point is b's own)
    lo, hi = sm.off[pid[b]], sm.off[pid[b] + 1]
    for j0, j1 in ((np.maximum(b - 1, lo), b), (b, np.minimum(b + 1, hi - 1))):
        ux, uy = X[j0], Y[j0]
        abx, aby = X[j1] - ux, Y[j1] - uy
        t = np.clip(((qx - ux) * abx + (qy - uy) * aby) / np.maximum(abx * abx + aby * aby, 1e-12), 0.0, 1.0)
        best = np.minimum(best, np.hypot(ux + t * abx - qx, uy + t * aby - qy))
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
    paths (a deck's, a tunnel's) climb less than the clearance to the pair, each leaving the join level with the road
    on the ground it joins, that road standing where it is: its grade grows on its vertical curve (reach.eased, #725).
    With no structure in the pair, never."""
    kind = [network.members[int(sm.member[k])].kind for k in (ka, kb)]
    sides = [k for k, kd in zip((ka, kb), kind) if kd in _gsh.STRUCTURES]
    if not sides:
        return False
    for ja, jb in joins:
        at = {int(pid[ja]): ja, int(pid[jb]): jb}
        if sum(reach.eased(int(pid[k]), float(sm.s[at[int(pid[k])]]), float(sm.s[k])) for k in sides) < lay.need:
            return True
    return False


CROSSED_TOL_M = 2.0     # m: a crossing this near a stretch's ends along both paths is in it (the samples' spacing)


def _crossed(network, sm, pid, pairs, stretch):
    """{stretch}: the stretches of the pairs (flat samples, their stretch) where their two paths cross (the network's
    crossings, step 1's): between its first and last sample along each path, give or take CROSSED_TOL_M. A stretch
    of one path with itself counts as crossed (a helix's turns)."""
    xs = {}
    for i, si, j, sj, _q in network.crossings:
        (p, sp), (r, sr) = network.path_s(i, si), network.path_s(j, sj)
        xs.setdefault((p, r), []).append((sp, sr))
        xs.setdefault((r, p), []).append((sr, sp))
    span = {}
    for (ka, kb), c in zip(pairs.tolist(), stretch.tolist()):
        pa, pb = int(pid[ka]), int(pid[kb])
        sa, sb = float(sm.s[ka]), float(sm.s[kb])
        lo_a, hi_a, lo_b, hi_b = span.get(c, (pa, pb, sa, sa, sb, sb))[2:]
        span[c] = (pa, pb, min(lo_a, sa), max(hi_a, sa), min(lo_b, sb), max(hi_b, sb))
    out = set()
    for c, (pa, pb, lo_a, hi_a, lo_b, hi_b) in span.items():
        t = CROSSED_TOL_M
        if pa == pb or any(lo_a - t <= sp <= hi_a + t and lo_b - t <= sr <= hi_b + t for sp, sr in xs.get((pa, pb), ())):
            out.add(c)
    return out


def volumes(network, sm, reach):
    """[(path a, sample a, path b, sample b, Layer)]: where two paths' volumes at two levels intersect in plan (the
    module doc), each sample with the other path's nearest, the Layer that of their members there (reach:
    layers.Reach(network)).

    A road does not pass under or over the carriageway it merges into ("merge"). To join a road its line runs into
    that road's width, at a shallow angle for tens of metres, and where the map has it a tunnel or a deck up to their
    node the pairs of that stretch asked it clear under or over the very road it meets there. On the stretch of two
    paths' overlap that runs into a join of the two (_merging), a pair holds its clearance only where the structure's
    own path climbs it from the join, eased onto its grade on its vertical curve (_merges): the road on the ground it
    joins is not bent to make the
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
    1 m apart along the road, each asked 5.15 m over the other there). A road stacked over another keeps one order.

    An order by OSM's layer alone (layers.on_layer: a way with a layer and no bridge or tunnel tag) holds only on a
    stretch where the two paths cross (_crossed): beside a road it runs along, the way is no deck over it ("layer"; the
    coordinator on #803: Porte Maillot's westbound avenue, layer 1, was held 6.35 m over its eastbound carriageway)."""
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
    crossed = _crossed(network, sm, pid, pairs, stretch)
    out, orders = [], {}
    for (ka, kb), c in zip(pairs.tolist(), stretch.tolist()):
        pa, pb, ma, mb = int(pid[ka]), int(pid[kb]), int(mem[ka]), int(mem[kb])
        lay = _layers.layer(network, ma, float(ms_s[ka]), mb, float(ms_s[kb]), (sm.xy[ka] + sm.xy[kb]) / 2.0, reach)
        if lay.upper is not None and c in merging and _merges(network, sm, pid, reach, lay, ka, kb, merging[c]):
            lay = replace(lay, upper=None, need=0.0, why="merge")
        if lay.upper is not None and c not in crossed and _layers.on_layer(network, ma, float(ms_s[ka]), mb,
                                                                           float(ms_s[kb])):
            lay = replace(lay, upper=None, need=0.0, why="layer")
        out.append((pa, ka - int(sm.off[pa]), pb, kb - int(sm.off[pb]), lay))
        if lay.upper is not None:
            # (the order: which path is over; a path over itself, whether its later place is over its earlier one)
            up, lo = (ka, kb) if lay.upper == "a" else (kb, ka)
            orders.setdefault(c, set()).add(int(pid[up]) if pa != pb else -1 - int(sm.s[up] > sm.s[lo]))
    return [(pa, ia, pb, ib, replace(lay, upper=None, need=0.0, why="beside")
             if lay.upper is not None and len(orders[c]) > 1 else lay)
            for (pa, ia, pb, ib, lay), c in zip(out, stretch.tolist())]
