"""Step 1 of the 3D solve: an area's roads and tracks as whole paths, with where they join and where they cross.

A member (gradeshapes.Member) is one OSM way's stretch of one kind: a road on the ground, a deck, a tunnel, a track, a
track's deck. A path is what a vehicle drives through: members chained end to end where exactly two ends of one family
(roads, or tracks) meet and nothing else touches there, so a road keeps one path across its bridge and into its tunnel,
and a path ends at a fork, a merge, a T, a dead end. Its members keep their kinds: a path's samples are a deck's where
its deck is.

    area(planner, lo, hi) -> [Member]       the members of the map cells over a box (frame metres), as the build reads them
    one_way(members) -> [Member]            each way once: its cells' overlapping copies fused, its deck's stretch cut out
                                            of the track or road it lies along
    build(members) -> Network               paths, joins and crossings (of one_way's members)

Joins and crossings are those of the line network (linenet, gradeshapes._relations): a join is an end meeting another
member (end to end, or on its middle: a T); a crossing is two members crossing in plan away from their ends. The joins
inside a path (its chain's own) are not listed: the path is continuous there by construction."""
from dataclasses import dataclass, field

import numpy as np

import gradeshapes as _gsh

ROAD_KINDS = ("ground", "deck", "tunnel")
RAIL_KINDS = ("rail", "rail_deck")


def family(kind):
    """"road" or "rail": what a member may be chained with."""
    return "rail" if kind in RAIL_KINDS else "road"


@dataclass
class Path:
    """A chain of members end to end. parts: [(member, forward)] in order (forward: the member's own direction along
    the path); start: the path's arc length where each part begins; length: the whole's (m); closed: the last part goes on
    into the first (a ring of roads with no other road on it: one road with no ends, its curve closing on itself)."""
    parts: list
    start: np.ndarray
    length: float
    closed: bool = False

    def members(self):
        return [i for i, _f in self.parts]


@dataclass
class Network:
    """members: [gradeshapes.Member]; net: their gradeshapes.Net (lines, arc lengths, the line network); paths: [Path]
    (in order of their first member's key); at: {member: (path, part index)}; joins: [(member a, s on a, member b, s on
    b)] each once, a < b, those inside a path left out; crossings: [(member a, s on a, member b, s on b, q (2,))] each
    once, a < b; open_ends: {path: (arc length, ...)}, open_ends' (where a road ends that the map joins to nothing
    driven); cities: laws.cities' answer (where its tracks are in a city), read once for the laws and layers' Reach."""
    members: list
    net: object
    paths: list
    at: dict
    joins: list = field(default_factory=list)
    crossings: list = field(default_factory=list)
    open_ends: dict = field(default_factory=dict)
    cities: dict = None

    def path_s(self, i, s):
        """(path, arc length along it) of member i's arc length s."""
        p, k = self.at[i]
        path = self.paths[p]
        _i, forward = path.parts[k]
        L = float(self.net.L[i])
        return p, float(path.start[k] + (s if forward else L - s))


def area(planner, lo, hi):
    """The members of the map cells over the box lo..hi (frame metres, (2,) each), as the interchange pipeline reads
    them (ix/s1_paths: each key's longest line, a road's lane sections in place of its unsplit copy)."""
    import roads
    from ix import s1_paths
    byk, loaded = {}, set()
    lo, hi = np.asarray(lo, np.float64), np.asarray(hi, np.float64)
    # (the map's own roads, as the solve reads them (region.solve_block): the planner's roads in their other mode are the
    # solve's own answer, and reading them ran the whole 3D solve to read a network, 44 minutes on Yokohama, #587)
    with roads.map_only():
        s1_paths.load(planner, lo, hi, byk, loaded)
    return s1_paths.members_of(byk, lo, hi)


FOOT = frozenset(_gsh.PATHS) - {"track"}      # classes of a way on foot: a footway, a path, a cycleway, steps ... (a track is driven)


def is_foot(cls):
    """Whether road class cls is a way on foot (FOOT: not a track)."""
    return (cls or "") in FOOT


def on_foot(m):
    """Whether member m is a way on foot."""
    return is_foot(m.cls)


def solved(members):
    """members without the ways on foot on the ground: they lie on the earth the solve leaves (invariant 2: the solve lays
    roads and railways), built on their terrain (invariant 3), the build never asking the solve for their height
    (grading._apply_shapes). Their structures (a footbridge, a pedestrian tunnel) stay, as decks and tunnels."""
    return [m for m in members if not (m.kind == "ground" and on_foot(m))]


OVERLAP_M = _gsh.JOIN_M     # m: a point this close to another copy of its way's line is on it
DENSE_M = 2.0               # m: a copy's line is read every this many metres (a long straight segment has no points inside)


way_of = _gsh.way_of


def _dense(line, step=DENSE_M):
    line = np.asarray(line, np.float64)[:, :2]
    if len(line) < 2:
        return line
    d = np.hypot(*np.diff(line, axis=0).T)
    k = np.maximum(1, np.ceil(d / step).astype(np.int64))
    if (k == 1).all():
        return line
    seg = np.repeat(np.arange(len(k)), k)
    u = (np.arange(len(seg)) - np.repeat(np.r_[0, np.cumsum(k)[:-1]], k) + 1) / np.repeat(k, k)
    return np.concatenate([line[:1], line[seg] + (line[seg + 1] - line[seg]) * u[:, None]])


def near_line(points, line, tol=OVERLAP_M):
    """bool (n,): the points within tol of the vertices of line, a line read every DENSE_M at most (_dense: then within
    tol of a vertex is within tol of the line, and within tol of the line within sqrt(tol^2 + (DENSE_M / 2)^2) of a
    vertex). A grid of tol over line's vertices, each point looking in the nine cells round its own."""
    points, line = np.asarray(points, np.float64)[:, :2], np.asarray(line, np.float64)[:, :2]
    out = np.zeros(len(points), bool)
    if not len(points) or not len(line):
        return out
    lo, hi = line.min(0) - tol, line.max(0) + tol
    inb = np.flatnonzero(((points >= lo) & (points <= hi)).all(1))
    if not len(inb):
        return out
    cell = float(tol)
    org = lo
    lk = np.floor((line - org) / cell).astype(np.int64)
    W = int(lk[:, 0].max()) + 3
    lkey = (lk[:, 0] + 1) * W + (lk[:, 1] + 1)
    order = np.argsort(lkey, kind="stable")
    skey, sv = lkey[order], line[order]
    pts = points[inb]
    pk = np.floor((pts - org) / cell).astype(np.int64)
    hit = np.zeros(len(pts), bool)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            key = (pk[:, 0] + 1 + dx) * W + (pk[:, 1] + 1 + dy)
            a, b = np.searchsorted(skey, key, "left"), np.searchsorted(skey, key, "right")
            cnt = b - a
            todo = np.flatnonzero((cnt > 0) & ~hit)
            if not len(todo):
                continue
            rep = np.repeat(todo, cnt[todo])
            first = np.repeat(a[todo] - np.r_[0, np.cumsum(cnt[todo])[:-1]], cnt[todo])
            idx = first + np.arange(len(rep))
            d = np.hypot(*(sv[idx] - pts[rep]).T)
            close = rep[d <= tol]
            hit[close] = True
    out[inb] = hit
    return out


def _runs(cov):
    """[(a, b)]: the index ranges (inclusive) of the uncovered points, each widened by the covered point next to it (so a
    piece cut off still touches what covers it)."""
    out, n, i = [], len(cov), 0
    while i < n:
        if cov[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and not cov[j + 1]:
            j += 1
        out.append((max(0, i - 1), min(n - 1, j + 1)))
        i = j + 1
    return out


def _fuse(ms):
    """One kind's copies of one way: the longest kept, each other copy's stretch along a kept one dropped, what goes on
    past a kept one's end added to it, what is left a piece of its own."""
    kept = []                   # ([line], template member)
    # (each piece of work with the kept lines it was cut from: a copy that leaves a kept line and comes back to it
    # mid-line leaves a stretch touching it at both ends, read against the others only. Read against its own again it
    # was the same stretch for ever: Popoli's blocks never built, no road in the game, 2026-11-27)
    work = [(_dense(m.line), m, frozenset()) for m in sorted(ms, key=lambda m: -float(np.hypot(*np.diff(
        np.asarray(m.line, np.float64)[:, :2], axis=0).T).sum()) if len(m.line) > 1 else 0.0)]
    # (a stretch put back holds a point no kept line it was read against covers, and is read against one more kept
    # line each time: no more steps than the copies' points times the lines they can be read against)
    steps, most = 0, (sum(len(w[0]) for w in work) + len(work)) * (len(work) + 1)
    while work:
        steps += 1
        if steps > most:
            # (each piece of work is a copy, or a stretch cut from a kept line it is no longer read against: past this
            # many the fusing goes round in circles, a fault to fix, named, not a road tile that never comes)
            raise RuntimeError("grade3d: way %s's %d copies not fused after %d steps (%d kept lines, %d pieces of "
                               "work left)" % (way_of(ms[0]), len(ms), steps - 1, len(kept), len(work)))
        line, m, cut_from = work.pop(0)
        placed = False
        for n_k, k in enumerate(kept):
            if n_k in cut_from:
                continue
            cov = near_line(line, k[0])
            if not cov.any():
                continue
            placed = True
            if cov.all():
                break
            for a, b in _runs(cov):
                run = line[a:b + 1]
                if len(run) < 2:
                    continue
                head_cov, tail_cov = bool(cov[a]), bool(cov[b])
                end, start = k[0][-1], k[0][0]
                if head_cov and np.hypot(*(run[0] - end)) <= OVERLAP_M:
                    k[0] = np.concatenate([k[0], run[1:]])
                elif tail_cov and np.hypot(*(run[-1] - end)) <= OVERLAP_M:
                    k[0] = np.concatenate([k[0], run[::-1][1:]])
                elif tail_cov and np.hypot(*(run[-1] - start)) <= OVERLAP_M:
                    k[0] = np.concatenate([run[:-1], k[0]])
                elif head_cov and np.hypot(*(run[0] - start)) <= OVERLAP_M:
                    k[0] = np.concatenate([run[::-1][:-1], k[0]])
                else:
                    work.append((run, m, cut_from | {n_k}))
            break
        if not placed:
            kept.append([line, m])
    out = []
    for n, (line, m) in enumerate(kept):
        key = m.key if n == 0 else (m.key if isinstance(m.key, tuple) else (m.key,)) + ("copy", n)
        out.append(m._replace(key=key, line=line) if len(kept) > 1 or len(line) != len(m.line) else m)
    return out


def _tangents(line):
    """Unit direction of a line at each of its points (its neighbours' difference)."""
    line = np.asarray(line, np.float64)[:, :2]
    if len(line) < 2:
        return np.zeros_like(line)
    d = np.empty_like(line)
    d[1:-1] = line[2:] - line[:-2]
    d[0], d[-1] = line[1] - line[0], line[-1] - line[-2]
    return d / np.maximum(np.hypot(*d.T), 1e-9)[:, None]


def _cut(base, structures):
    """base (a road on the ground, a track) without its stretches along its own way's structures: [pieces], each with
    the map nodes on its own stretch. Along a structure is along its middle and its way (within THROUGH_COS of its
    direction): a road that only meets the structure's end (its approach) keeps all of its line, its end where the
    structure's is (the structure's vertices within OVERLAP_M of its own ends are not read), and a road its own deck
    crosses over keeps its stretch under it (Pregerson's HOV connector, its level-2 deck over its own ground part: 4 m of
    the ground cut out under it, the deck no longer crossing what was left, #142)."""
    line = _dense(base.line)
    tb = _tangents(line)
    cov = np.zeros(len(line), bool)
    for s in structures:
        sl = _dense(s.line)
        ts = _tangents(sl)
        if len(sl) >= 2:
            far = (np.hypot(*(sl - sl[0]).T) > OVERLAP_M) & (np.hypot(*(sl - sl[-1]).T) > OVERLAP_M)
            sl, ts = sl[far], ts[far]
        if not len(sl):
            continue
        near = np.flatnonzero(near_line(line, sl))
        for k in near.tolist():
            n = int(np.argmin(np.hypot(*(sl - line[k]).T)))
            if abs(float(tb[k] @ ts[n])) >= THROUGH_COS:
                cov[k] = True
    # (a stretch along a structure has a length: one point alone by it, its neighbours either side clear of it, is
    # where the road passes it, and nothing is cut there. Issy's car park, #199: its 9 m entrance off Rue Aristide
    # Briand passes over its own exit tunnel at 24 deg, one point of it within reach; cut in two there, 2 m from the
    # street, with nothing taken out, its second piece held the street's node too and was joined to the street again,
    # the street held level between the two, and the block had no answer)
    alone = cov & ~np.r_[False, cov[:-1]] & ~np.r_[cov[1:], False]
    cov &= ~alone
    if not cov.any():
        return [base]
    if cov.all():
        return []
    key = base.key if isinstance(base.key, tuple) else (base.key,)
    out = []
    for n, (a, b) in enumerate(_runs(cov)):
        if b <= a:
            continue
        piece = line[a:b + 1]
        at = tuple((c, x, y) for c, x, y in (base.node_xy or ())
                   if _gsh.proj(piece, _gsh.arclen(piece), np.array([x, y], np.float64))[1] <= OVERLAP_M)
        out.append(base._replace(key=key + ("cut", n), line=piece, nodes=frozenset(c for c, _x, _y in at) or None,
                                 node_xy=at or None) if base.node_xy else base._replace(key=key + ("cut", n), line=piece))
    return out


def one_way(members):
    """members with each way once: the copies of a way of one kind and level (its clips from several cells, a road twice
    from its lane sections) fused into one line; a way's road or track without the stretch its own deck or tunnel lies
    along (the structure is the way there). Members of no other way's are untouched. Two parts of one way at different
    levels are not copies of each other: Gravelly Hill's link climbs on a level-1 deck onto a level-4 one, and fused by
    kind alone the level-1 deck went on as the longer level-4 one, over the level-3 M6 it passes under."""
    groups = {}
    for i, m in enumerate(members):
        groups.setdefault(way_of(m), []).append(i)
    out = []
    for _w, idx in groups.items():
        ms = [members[i] for i in idx]
        if len(ms) == 1:
            out.append(ms[0])
            continue
        by_kind = {}
        for m in ms:
            by_kind.setdefault((m.kind, float(m.level)), []).append(m)
        fused = {k: (_fuse(v) if len(v) > 1 else v) for k, v in by_kind.items()}
        structures = [m for (k, _lv), v in fused.items() if k in _gsh.STRUCTURES for m in v]
        for (k, _lv), v in fused.items():
            for m in v:
                out.extend(_cut(m, structures) if structures and k not in _gsh.STRUCTURES else [m])
    return out


def relations(net):
    """[(i, j, kind, s on i, s on j, q)] of every member with every other it joins or crosses, each pair's contact once
    (i < j), in member order."""
    out = []
    for i in range(len(net.m)):
        for j, kind, si, sj, q in _gsh._relations(net, i):
            if j > i:
                out.append((i, j, kind, float(si), float(sj), q))
    return out


def _end(net, i, s):
    """0 (its start), 1 (its end) or None: which end of member i arc length s is at (within JOIN_M)."""
    L = float(net.L[i])
    near0, near1 = s <= _gsh.JOIN_M, s >= L - _gsh.JOIN_M
    if near0 and near1:                 # (a member shorter than twice the reach: the end it is nearer to)
        return 0 if s <= L - s else 1
    return 0 if near0 else 1 if near1 else None


THROUGH_COS = np.cos(np.radians(30.0))     # two ends at a fork this near straight on are one road going on through
END_LOOK_M = 10.0           # m into a member its direction at an end is read over


def _out(net, e):
    """Unit direction from end e (2 i: member i's start, 2 i + 1 its end) into its member, over END_LOOK_M."""
    ln = np.asarray(net.lines[e // 2], np.float64)[:, :2]
    if e % 2:
        ln = ln[::-1]
    s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(ln, axis=0).T))]
    k = int(min(len(ln) - 1, max(1, np.searchsorted(s, END_LOOK_M))))
    d = ln[k] - ln[0]
    n = float(np.hypot(*d))
    return d / n if n > 0 else None


def through(net, ends):
    """(a, b): of the ends meeting at a fork or merge (three or more, of one family), the two of different members that
    go on most nearly straight (their directions into their members within 30 degrees of opposite), the fastest class's
    first; None when no two do. The motorway through a diverge is one path, its ramp leaving it: two paths ending there
    joined it at a height only, and its decks kinked there (S1 at Breitenleer and Rautenweg: crests of 20-40x the
    drivable lift on the solve's own line)."""
    rank = {c: k for k, c in enumerate(("motorway", "trunk", "primary", "secondary", "tertiary"))}
    best = None
    dirs = {e: _out(net, e) for e in ends}
    for x in range(len(ends)):
        for y in range(x + 1, len(ends)):
            a, b = ends[x], ends[y]
            if a // 2 == b // 2 or dirs[a] is None or dirs[b] is None:
                continue
            ma, mb = net.m[a // 2], net.m[b // 2]
            if family(ma.kind) != family(mb.kind):
                continue
            c = float(dirs[a] @ dirs[b])
            if c > -THROUGH_COS:
                continue
            cls = min(rank.get(str(ma.cls or "").replace("_link", ""), 9), rank.get(str(mb.cls or "").replace("_link", ""), 9))
            k = (cls, c)
            if best is None or k < best[0]:
                best = (k, (a, b))
    return None if best is None else best[1]


def chain(net, rel, no_chain=(), box=None):
    """[Path] of the members of net chained where exactly two ends of one family meet and nothing else touches, and
    through a fork or merge where two of its ends go on straight (through): rel is relations(net). A ring of such
    meetings is one closed path, walked from its member of the least key. no_chain: the member pairs (i, j) whose join is
    not chained (the two pieces of a cut at a cell's edge, cut_at_edges): each ends its path there. box (lo, hi): the
    area the members were read over; an end outside it is chained to nothing. What meets there was read only where it
    reaches into the box, so the ends seen there are not the node's in the map (invariant 12: ways chain only through
    nodes where no other road joins): Birmingham's A38(M) and the A5127 fork at a node 110 m past block (2, -6)'s read,
    the A5127 coming into it not read, and the two diverging ways were one path turning back on itself, its two
    carriageways asked 6.35 m over each other 30 m from the node (#724)."""
    n = len(net.m)
    par = list(range(2 * n))            # (an end: 2 i + 0 its start, 2 i + 1 its end)

    def root(a):
        while par[a] != a:
            par[a] = par[par[a]]
            a = par[a]
        return a
    busy = set()                        # (ends something touches on its middle, or another family meets, or past the box)
    if box is not None:
        lo, hi = np.asarray(box[0], np.float64), np.asarray(box[1], np.float64)
        for i in range(n):
            line = np.asarray(net.lines[i], np.float64)[:, :2]
            if len(line):
                for e, xy in ((0, line[0]), (1, line[-1])):
                    if not (np.all(xy >= lo) and np.all(xy <= hi)):
                        busy.add(2 * i + e)
    for i, j, kind, si, sj, _q in rel:
        if kind != "join":
            continue
        ei, ej = _end(net, i, si), _end(net, j, sj)
        if (i, j) in no_chain:
            continue
        if ei is not None and ej is not None:
            a, b = root(2 * i + ei), root(2 * j + ej)
            if a != b:
                par[max(a, b)] = min(a, b)
            if family(net.m[i].kind) != family(net.m[j].kind):
                busy |= {2 * i + ei, 2 * j + ej}
        else:                           # (a T: the end on the other's middle meets a road that goes on)
            for m_, e_ in ((i, ei), (j, ej)):
                if e_ is not None:
                    busy.add(2 * m_ + e_)
    groups = {}
    for e in range(2 * n):
        groups.setdefault(root(e), []).append(e)
    nxt = {}                            # (end -> the other member's end it continues into)
    for g in groups.values():
        # (the ends of ways on foot at a node are not ends of the road: a footbridge landing at a road's node does not split
        # the road, and the footbridge is not the road going straight on. Each kind's ends meet among themselves)
        for part in ([e for e in g if not on_foot(net.m[e // 2])], [e for e in g if on_foot(net.m[e // 2])]):
            if len(part) == 2 and part[0] // 2 != part[1] // 2 and not (set(part) & busy):
                nxt[part[0]], nxt[part[1]] = part[1], part[0]
            elif len(part) >= 3:        # (a fork or a merge: the road going straight on goes on through it)
                pair = through(net, [e for e in part if e not in busy])
                if pair is not None:
                    nxt[pair[0]], nxt[pair[1]] = pair[1], pair[0]
    key = [str(m.key) for m in net.m]
    seen = [False] * n
    paths = []
    order = sorted(range(n), key=lambda i: (key[i], i))

    def walk(i, forward):
        parts = []
        while True:
            seen[i] = True
            parts.append((i, forward))
            out_end = 2 * i + (1 if forward else 0)
            o = nxt.get(out_end)
            if o is None or seen[o // 2]:
                return parts
            i, forward = o // 2, o % 2 == 0     # (entered at its start: forward)
    for i in order:                     # (a path from each free end: a member whose start has no continuation)
        if seen[i] or len(net.lines[i]) < 2:
            continue
        if (2 * i) in nxt and (2 * i + 1) in nxt:
            continue                    # (inside a chain: reached from its free end, or a ring, below)
        forward = (2 * i) not in nxt
        paths.append(walk(i, forward))
    closed = set()
    for i in order:                     # (rings: walked from the least key, closed on itself)
        if not seen[i] and len(net.lines[i]) >= 2:
            parts = walk(i, True)
            j, f = parts[-1]
            if nxt.get(2 * j + (1 if f else 0)) == 2 * i:
                closed.add(len(paths))
            paths.append(parts)
    for i in order:                     # (a member of one point: a path of its own, of no length)
        if not seen[i]:
            seen[i] = True
            paths.append([(i, True)])
    out = []
    for n_, parts in sorted(enumerate(paths), key=lambda t: min((key[i], i) for i, _f in t[1])):
        lens = np.array([float(net.L[i]) if len(net.lines[i]) >= 2 else 0.0 for i, _f in parts])
        start = np.r_[0.0, np.cumsum(lens)[:-1]]
        out.append(Path(parts, start, float(lens.sum()), n_ in closed))
    return out


def open_ends(network, box=None):
    """{path: (arc length along it, ...)}: where on the network's paths a driven member (a road, not a footpath; a
    track) ends that the map joins to nothing of its family that is driven (a road's to no road but a footpath, a
    track's to no track), through its joins or its own path's chain: where the road ends in the map, a car park's ramp
    whose park is not mapped (La Defense's spiral, rising from a node only a footway touches, the two one path). box
    (lo, hi): the area the members were read over (every member touching it read): an end outside it may go on to what
    was not read, and is not one; None: every end is the map's."""
    m, lines, L = network.members, network.net.lines, network.net.L

    def driven(i, j):
        return family(m[j].kind) == family(m[i].kind) and (m[j].cls or "") not in _gsh.PATHS

    joined = set()                      # {(member, 0 its start or 1 its end)}
    for a, sa, b, sb in network.joins:
        for i, si, j in ((a, sa, b), (b, sb, a)):
            e = _end(network.net, i, si)
            if e is not None and driven(i, j):
                joined.add((i, e))
    for path in network.paths:
        pairs = list(zip(path.parts, path.parts[1:])) + ([(path.parts[-1], path.parts[0])] if path.closed else [])
        for (a, fa), (b, fb) in pairs:
            if driven(a, b):
                joined.add((a, 1 if fa else 0))
            if driven(b, a):
                joined.add((b, 0 if fb else 1))
    out = {}
    for i, mi in enumerate(m):
        if (mi.cls or "") in _gsh.PATHS:
            continue
        for e in (0, 1):
            xy = np.asarray(lines[i][-1 if e else 0][:2], np.float64)
            if (i, e) in joined or (box is not None and not (np.all(xy >= box[0]) and np.all(xy <= box[1]))):
                continue
            p, s = network.path_s(i, float(L[i]) if e else 0.0)
            out.setdefault(p, []).append(s)
    return {p: tuple(sorted(v)) for p, v in out.items()}


SHORT_M = 20.0              # m: a path shorter than this is counted (census)
ENDS = ("fork or merge", "T", "dead end", "block edge", "family change", "foot way's end")


def census(network, box=None):
    """The network counted, a dict: members and paths, each as {"all", "road", "rail", "class": {class: n}} (a path's class
    its longest member's); "ends": {why: n} of the paths' ends (ENDS: a fork or merge of 3 or more driven ends, a T (an
    end on another's line), a dead end, the block's edge (box: the area the members were read over, as open_ends reads it;
    None: no end is the edge's), a family change (road to track), the end of a way on foot (a footbridge's landing);
    "unexplained": two driven ends of one family meeting that were not chained (listed in "where"). A closed path (a ring)
    has no ends: "closed" counts them. "short": {"count", "metres"} of the paths under SHORT_M."""
    m, net = network.members, network.net

    def count(items):
        out = {"all": 0, "road": 0, "rail": 0, "class": {}}
        for fam, cls in items:
            out["all"] += 1
            out[fam] += 1
            out["class"][cls] = out["class"].get(cls, 0) + 1
        return out
    path_class = []
    for path in network.paths:
        longest = max(path.members(), key=lambda i: float(net.L[i]))
        path_class.append((family(m[longest].kind), "rail" if family(m[longest].kind) == "rail" else str(m[longest].cls or "none")))
    contacts = {}
    for a, sa, b, sb in network.joins:
        ea, eb = _end(net, a, sa), _end(net, b, sb)
        if ea is not None:
            contacts.setdefault((a, ea), []).append((b, eb))
        if eb is not None:
            contacts.setdefault((b, eb), []).append((a, ea))
    for a, sa, b, sb, _q in network.crossings:
        ea, eb = _end(net, a, sa), _end(net, b, sb)
        if ea is not None:
            contacts.setdefault((a, ea), []).append((b, eb))
        if eb is not None:
            contacts.setdefault((b, eb), []).append((a, ea))
    ends = {k: 0 for k in ENDS}
    ends["unexplained"] = 0
    where = []
    for p, path in enumerate(network.paths):
        if path.closed:
            continue
        (i0, f0), (i1, f1) = path.parts[0], path.parts[-1]
        for i, e in ((i0, 0 if f0 else 1), (i1, 1 if f1 else 0)):
            if len(net.lines[i]) < 2:
                continue
            me = m[i]
            cs = contacts.get((i, e), [])
            driven = [(j, ej) for j, ej in cs if family(m[j].kind) == family(me.kind) and not on_foot(m[j])]
            met = {(j, ej) for j, ej in driven if ej is not None}
            xy = np.asarray(net.lines[i][-1 if e else 0][:2], np.float64)
            if on_foot(me):
                why = "foot way's end"
            elif len(met) >= 2:
                why = "fork or merge"
            elif any(ej is None for _j, ej in driven):
                why = "T"
            elif any(family(m[j].kind) != family(me.kind) for j, _ej in cs):
                why = "family change"
            elif len(met) == 1:
                why = "unexplained"
            elif box is not None and not (np.all(xy >= box[0]) and np.all(xy <= box[1])):
                why = "block edge"
            else:
                why = "dead end"
            ends[why] += 1
            if why == "unexplained":
                where.append((round(float(xy[0]), 1), round(float(xy[1]), 1)))
    short = [float(path.length) for path in network.paths if float(path.length) < SHORT_M]
    return {"members": count((family(x.kind), "rail" if family(x.kind) == "rail" else str(x.cls or "none")) for x in m),
            "paths": count(path_class), "closed": sum(path.closed for path in network.paths), "ends": ends,
            "where": {"unexplained": where},
            "short": {"count": len(short), "metres": round(sum(short), 1)}}


def _level_changes(network, i, s, j):
    """Whether member i's end at arc length s (within JOIN_M of it) is where its path goes on into a piece on the other
    side of member j's level, or at it (_gsh._over against j not the same as i's)."""
    e = _end(network.net, i, s)
    if e is None or i not in network.at:
        return False
    p, k = network.at[i]
    parts = network.paths[p].parts
    _i, forward = parts[k]
    n = k + 1 if (e == 1) == bool(forward) else k - 1
    if not 0 <= n < len(parts):
        return False
    m = network.members
    return _gsh._over(m[parts[n][0]], m[j]) != _gsh._over(m[i], m[j])


def lead_m(m):
    """m: the distance over which a join, a crossing or a structure couples to a road of member m: the greatest clearance
    a crossing can ask (a track's headroom and its margin, gradeshapes) over the member's steepest grade (laws): what the
    road needs to part from the other in height, the lead of its clearance (layers.Reach.climb)."""
    from . import laws
    g = float(laws.law_of(m)[0])
    return (_gsh.RAIL_HEADROOM_M + _gsh.HEADROOM_MARGIN_M) / g if g > 0 else np.inf


def edge_cuts(net, rel, cell_of):
    """{member i: [arc length s]} where a member (a road, a track, a deck, a tunnel) crosses an edge of the map cells
    (cell_of(points (k, 2)) -> (k,) the id of each point's cell) with nothing near it: no join, crossing or touch of its
    own within lead_m of the crossing along it (rel: relations(net)), no end of its own within lead_m when it is a
    structure (a bridge's landing, a tunnel's portal), and not within two joins' reach of its own ends. One rule for all:
    with nothing within lead_m there is no coupling at the cut, so a cut holding height and grade is as sound on a span as
    on the ground. The crossing is where the member's line, read every DENSE_M, changes cell: a function of its geometry
    alone, so every cell that reads the member cuts it at the same place."""
    at = {}
    for i, j, _kind, si, sj, _q in rel:
        at.setdefault(i, []).append(float(si))
        at.setdefault(j, []).append(float(sj))
    out = {}
    for i, m in enumerate(net.m):
        if len(net.lines[i]) < 2:
            continue
        line = _dense(net.lines[i])
        ids = np.asarray(cell_of(line))
        flip = np.flatnonzero(ids[1:] != ids[:-1])
        if not len(flip):
            continue
        s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(line, axis=0).T))]
        L = float(s[-1])
        ends = [] if m.kind in ("ground", "rail") else [0.0, L]
        near = np.asarray(at.get(i, []) + ends, np.float64)
        lead = lead_m(m)
        cuts = []
        for k in flip.tolist():
            x = 0.5 * (s[k] + s[k + 1])
            if x < 2 * _gsh.JOIN_M or x > L - 2 * _gsh.JOIN_M:
                continue
            if len(near) and float(np.abs(near - x).min()) < lead:
                continue
            cuts.append(x)
        if cuts:
            out[i] = cuts
    return out


def _split(m, cuts):
    """[pieces] of member m cut at the arc lengths cuts (each piece the member's line between two cuts, the cut points
    on its line), keyed (key, "cell", n), with the map nodes of its own stretch (as _cut)."""
    line = np.asarray(m.line, np.float64)[:, :2]
    s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(line, axis=0).T))]
    key = m.key if isinstance(m.key, tuple) else (m.key,)
    marks = np.r_[0.0, np.asarray(cuts, np.float64), s[-1]]
    out = []
    for n, (a, b) in enumerate(zip(marks[:-1], marks[1:])):
        inner = (s > a) & (s < b)
        piece = np.concatenate([[[np.interp(a, s, line[:, 0]), np.interp(a, s, line[:, 1])]], line[inner],
                                [[np.interp(b, s, line[:, 0]), np.interp(b, s, line[:, 1])]]])
        if m.node_xy:
            at = tuple((c, x, y) for c, x, y in m.node_xy
                       if _gsh.proj(piece, _gsh.arclen(piece), np.array([x, y], np.float64))[1] <= OVERLAP_M)
            out.append(m._replace(key=key + ("cell", n), line=piece, nodes=frozenset(c for c, _x, _y in at) or None,
                                  node_xy=at or None))
        else:
            out.append(m._replace(key=key + ("cell", n), line=piece))
    return out


def cut_at_edges(members, cell_of):
    """(members, no_chain): members cut where edge_cuts says (a member crosses a map cell's edge with nothing near it); no_chain {(i, j)} the index pairs of the two pieces of a cut, which join (one
    height, one grade) but are not chained into one path: the path ends there, and each cell's solve owns the paths whose
    middles it holds. Members are one_way's."""
    import linenet
    pre = _gsh.Net(members, linenet.Network())          # (a line network of its own: the whole lines are not the build's)
    cuts = edge_cuts(pre, relations(pre), cell_of)
    if not cuts:
        return members, set()
    out, no_chain = [], set()
    for i, m in enumerate(members):
        if i not in cuts:
            out.append(m)
            continue
        pieces = _split(m, cuts[i])
        no_chain |= {(len(out) + k, len(out) + k + 1) for k in range(len(pieces) - 1)}
        out.extend(pieces)
    return out, no_chain


def build(members, network=None, box=None, cell_of=None):
    """The Network of members (one_way's of them): their Net (on the line network: the process's, or network), every
    member's joins and crossings, the members chained into paths, and its paths' open ends (box: the area the members
    were read over, open_ends; no path goes on through an end outside it, chain). cell_of (points (k, 2) -> the id of each one's map cell): the members are cut where
    they cross a cell's edge with nothing near (cut_at_edges)."""
    members = one_way(solved(members))
    no_chain = set()
    if cell_of is not None:
        members, no_chain = cut_at_edges(members, cell_of)
    net = _gsh.Net(members, network)
    rel = relations(net)
    paths = chain(net, rel, no_chain, box)
    at = {}
    for p, path in enumerate(paths):
        for k, (i, _f) in enumerate(path.parts):
            at[i] = (p, k)
    inside = set()
    for path in paths:
        for (a, fa), (b, _fb) in zip(path.parts, path.parts[1:]):
            inside.add((min(a, b), max(a, b)))
    joins, crossings = [], []
    out = Network(members, net, paths, at, joins, crossings)
    through = {}
    for i, j, kind, si, sj, _q in rel:
        if kind == "cross":
            (pi, a), (pj, b) = out.path_s(i, si), out.path_s(j, sj)
            through.setdefault((pi, pj), []).append((a, b))
            through.setdefault((pj, pi), []).append((b, a))
    for i, j, kind, si, sj, q in rel:
        if kind == "join":
            if (i, j) in inside and _end(net, i, si) is not None and _end(net, j, sj) is not None:
                continue
            joins.append((i, si, j, sj))
            continue
        if kind == "touch":
            # (an end on the other's line where its road, going on, crosses that line: the one contact, found from two
            # pieces of the road. Montfort Drive's ground part ending 1.4 m short of the ramp deck its bridge crosses:
            # the end held 6.35 m under the ramp and the bridge 6.35 m over it, at their one joint)
            (pi, a), (pj, b) = out.path_s(i, si), out.path_s(j, sj)
            if any(abs(a - x) <= _gsh.JOIN_M + _gsh.CROSS_END_M and abs(b - y) <= _gsh.JOIN_M + _gsh.CROSS_END_M
                   for x, y in through.get((pi, pj), ())):
                continue
            # (an end where its road changes level against the other: it goes on there into a piece of its path on the
            # other side of the other's level, or at it; the road has no one level at that point. Porte Maillot's
            # primary leaving its tunnel onto a deck at its portal, 2.2 m beside a service road's own portal: held
            # 6.35 m over the service road and 5.15 m under it at one point)
            if _level_changes(out, i, si, j) or _level_changes(out, j, sj, i):
                continue
        crossings.append((i, si, j, sj, np.asarray(q, np.float64)))
    out.open_ends = open_ends(out, box)
    return out
