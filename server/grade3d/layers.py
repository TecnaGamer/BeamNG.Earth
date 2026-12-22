"""Step 2 of the 3D solve: at each crossing, which path is over and the clearance it needs.

    order(network) -> [Layer]

The order is OSM's: the kinds first (a deck over what is on the ground, that over a tunnel), then the levels within a
kind (OSM's layer: stacked decks, a viaduct over a bridge, a track in a tunnel under a street), gradeshapes._over. A
member on the ground within NEAR_END_M past its own structure's end, where that structure crosses the other path, takes
the structure's place in the order (_ordered_as: one stretch, one order, #155, across the end). The
clearance is the headroom the lower needs (its sign's, a truck's 4 m, a train's 6 m) and the upper's structure (a deck's
depth by its span, a rail deck's, a tunnel's roof), gradeshapes.clearance_need.

A clearance is a constraint of the solve: the upper is over the lower by it at least. A crossing is no clearance where
the map does not put one path over the other there:
- at one level ("grade"): the map has no node of both there, so it says nothing of their heights;
- two tunnels at one level ("apart"): the one under the other, and the map does not say which;
- by OSM's layer alone ("layer": a way with a layer and no bridge or tunnel tag, gradeshapes.Member's layered, not a
  car park's road or ramp): it is never a structure, so no clearance is imposed against it at all, whether it shares a
  node with the other road or crosses it in plan (the coordinator on #803 and #878: Porte Maillot's westbound avenue,
  layer 1 with no bridge tag, was held 6.35 m over its eastbound carriageway 20 m from their node; A5's layer 1
  driveway 6.35 m over another 9 m from its own join and across it at grade); beside one, samples.volumes holds no
  clearance either;
- by the levels alone within NEAR_END_M of an end of a path ("merge"): a ramp merging into a deck, mapped crossing it
  one level apart, its end the merge; and by the kinds where each of two paths comes off its structure onto the other's
  level within NEAR_END_M of the crossing (a deck landing on the ground just past where the other, on the ground,
  leaves a deck of the deck's level; a path's own structure over its own approach is "joined"): the two meet at one
  level there, on one structure where their structures end.
  A light rail in a boulevard's median comes off the boulevard's bridge onto its ground at an intersection 8 m before
  the crossing road's own bridge, of the same level, lands 12 m past it: the road was asked 8.35 m over the tram where
  the two cross at grade under one set of signals (#318);
- by the kinds too within NEAR_END_M of an end of a path that the map joins to nothing driven ("open",
  network.open_ends): the road ends in the map there, its height unknown (La Defense's car park spiral rising from a
  node only a footway touches, 2 m from where the map has it pass over the Tour Legende's delivery tunnel, its car park
  not mapped; the user, #135);
- where the map joins the two places so near each other that no route between them through its joins can part them by
  the clearance ("joined", Reach): along a path a stretch climbs or falls at most its steepest member's grade, across
  a join not at all (one height). The map has them both meet and pass one over the other, and its joins (the nodes
  the roads share, which every router reads) outrank its layer (an order for drawing). A street ending where it
  meets the ramp off the deck it is mapped under; a raceway's deck crossing its own ground approach at 1.8 deg 14 m
  from where they meet (Vienna's Suedtiroler Platz); La Defense's service tunnel starting at a node of the road
  whose 1.2 m junction piece it passes 5.25 m under 9 m on, the two joined through that road alone. Was: within
  20 m of a path's end and joined to each other directly within 40 m along both: each of these left its block with
  no answer (#135). Two carriageways the solve holds as one pavement are one road for this too (samples.ties, the
  coordinator's ruling on #714): Marseille's trunk, its two carriageways 3 m apart one surface, was asked 5.85 m over a
  service tunnel leaving the other carriageway's node 10 m away, and its block had no answer. Samples re-lay each
  clearance with those ties once it has them (samples.sample)."""
import heapq
from dataclasses import dataclass

import numpy as np

import gradeshapes as _gsh

NEAR_END_M = 20.0       # m from a path's end within which an order by the levels alone is a merge
CLIMB_TOL_M = 0.01      # m: a member this near a stretch's end only touches it (Reach's places are to the mm)
GRADE_TOL = 0.001       # a Reach route's label this near another's grade at its node, and no less climb, adds nothing


@dataclass(frozen=True)
class Layer:
    """A crossing of members a and b (at sa, sb; at q): upper "a", "b" or None (no clearance); need (m) the upper's road
    over the lower's at least (0 without a clearance); why "kinds", "levels" (a clearance), "grade", "apart", "layer",
    "open", "merge", "joined" or "beside" (none; "beside": samples.volumes, one stretch asking each over the other)."""
    a: int
    sa: float
    b: int
    sb: float
    q: np.ndarray
    upper: object
    need: float
    why: str

    def over(self):
        """(upper member, its s, lower member, its s), or None without a clearance."""
        if self.upper is None:
            return None
        return (self.a, self.sa, self.b, self.sb) if self.upper == "a" else (self.b, self.sb, self.a, self.sa)


def _near_end(network, i, s):
    """Whether member i's arc length s is within NEAR_END_M of an end of its path."""
    p, sp = network.path_s(i, s)
    return min(sp, network.paths[p].length - sp) <= NEAR_END_M


def _key(m):
    """Member m's place in the order: (its kind's band, its level), as gradeshapes._over reads it."""
    return _gsh.LEVEL_BAND[m.kind], float(m.level)


def _run(network, i):
    """(path, its parts' keys (_key), lo, hi): the run of parts of member i's path next to its own of its key."""
    p = network.at[i][0]
    key = [_key(network.net.m[j]) for j, _f in network.paths[p].parts]
    lo = hi = network.at[i][1]
    while lo > 0 and key[lo - 1] == key[lo]:
        lo -= 1
    while hi < len(key) - 1 and key[hi + 1] == key[hi]:
        hi += 1
    return p, key, lo, hi


def _run_ends(network, p, lo, hi):
    """(arc length along path p where its parts lo..hi begin, where they end)."""
    path = network.paths[p]
    return float(path.start[lo]), float(path.start[hi]) + float(network.net.L[path.parts[hi][0]])


def _leaves_onto(network, i, s, onto):
    """Whether member i's structure (the parts of its path next to its own of its band and level) ends within
    NEAR_END_M of its arc length s with its path going on there onto a member of order onto (_key)."""
    p, sp = network.path_s(i, s)
    _p, key, lo, hi = _run(network, i)
    s0, s1 = _run_ends(network, p, lo, hi)
    return ((lo > 0 and key[lo - 1] == onto and sp - s0 <= NEAR_END_M)
            or (hi < len(key) - 1 and key[hi + 1] == onto and s1 - sp <= NEAR_END_M))


def _crossing_paths(network):
    """{member: the paths it crosses} of the network's crossings, made once."""
    got = getattr(network, "_layers_crossing_paths", None)
    if got is None:
        got = {}
        for i, _si, j, _sj, _q in network.crossings:
            got.setdefault(i, set()).add(network.at[j][0])
            got.setdefault(j, set()).add(network.at[i][0])
        network._layers_crossing_paths = got
    return got


def _ordered_as(network, i, s, other):
    """The member whose place in the order member i's at arc length s takes against path other: i's own, or, for a
    member on the ground within NEAR_END_M past the end of its own path's structure (a deck or tunnel next to its run)
    where that structure crosses other, the structure's. One stretch of two paths overlapping holds one order (#155),
    across a structure's end too: a street's first metres off its bridge, still under the carriageway of a link the
    bridge passes over, are over that link as the bridge is, not under it by the kinds (Dallas, Montfort Drive over
    the LBJ's exit to TX 289 in its depressed section: the link was asked 6.35 m over the southbound street's ground
    1 m past its bridge, and the northbound bridge 6.35 m over the link, the two carriageways meeting the frontage
    road at one level 18 m on, #318)."""
    if _gsh.LEVEL_BAND[network.net.m[i].kind] != 0:
        return i
    p, sp = network.path_s(i, s)
    _p, key, lo, hi = _run(network, i)
    s0, s1 = _run_ends(network, p, lo, hi)
    parts = network.paths[p].parts
    best = None
    for k, d in ((lo - 1, sp - s0), (hi + 1, s1 - sp)):
        if 0 <= k < len(parts) and key[k][0] != 0 and d <= NEAR_END_M and (best is None or d < best[1]):
            _q, _key2, slo, shi = _run(network, parts[k][0])
            cross = _crossing_paths(network)
            if any(other in cross.get(parts[j][0], ()) for j in range(slo, shi + 1)):
                best = (parts[k][0], d)
    return i if best is None else best[0]


def _near_open_end(network, i, s):
    """Whether member i's arc length s is within NEAR_END_M of an end of its path the map joins to nothing driven
    (network.open_ends)."""
    p, sp = network.path_s(i, s)
    return any(abs(sp - se) <= NEAR_END_M for se in network.open_ends.get(p, ()))


def _law(m):
    """(out of a city, in one): the law the laws hold member m to (laws.law_of: grade, vertical curve radius, km/h, drive
    radius; a track's by its city, laws.cities; a road's either way)."""
    from . import laws
    return laws.law_of(m, False), laws.law_of(m, True)


class Reach:
    """The network's paths and joins as a graph of how far apart in height two of its places can be, under the laws the
    solve poses: along a path each member's grade, reached from the grade the route carries in on its vertical curve
    (ramp: |z''| at most 1 / its radius); across a join nothing (one height), the grade carried on where the join ties
    the two (problem's "grade": a road going on into another) and free where it does not (#806: A5's link going on
    from a 17 % deck into the driveway under it, 18 m on 60 m curves, was read at its own grade from its first metre and
    held a clearance the laws could not reach). A track's grade is the one the laws hold it to where it runs (laws.cities): the steeper city grade of
    every track read here once held its clearances where the laws could not part them (#267, Shanghai: a street mapped
    under one track 8 m before crossing three it is joined to at grade, held 5.15 m under it where those joins allowed
    4.7 m at the tracks' 2.5 %; a rail deck branching off another, held 7.83 m under it from 112 m past their switch,
    where they part that far from 157 m). A path's joins with itself count (a loop coming back onto the path: Perth's
    Tonkin Highway, one path out over its deck carriageway and back 4.6 km later on its ground one, the two ending on
    one node, crossing 7 m before it).

    ties: [(path a, s a, path b, s b, climb)]: two places the solve holds within climb of each other besides the map's
    joins, the one-pavement ties (samples.ties: two carriageways held as one surface are one road for anything joined to
    either, #714)."""

    def __init__(self, network, ties=()):
        self.net = network
        self.laws = [[_law(network.members[i]) for i, _f in path.parts] for path in network.paths]
        self.at = {}            # path -> sorted [(s, node)] of its joins
        self.adj = {}           # node -> [(node, kind, value)]: ("join", the ratio of its grade to this one's, None: free),
                                # ("tie", climb), ("path", (path, s0, s1))
        ids = {}

        def node(p, s):
            k = (p, round(float(s), 3))
            if k not in ids:
                ids[k] = len(ids)
                self.at.setdefault(p, []).append((k[1], ids[k]))
            return ids[k]

        for i, si, j, sj in network.joins:
            (pa, sa), (pb, sb) = network.path_s(i, si), network.path_s(j, sj)
            a, b = node(pa, sa), node(pb, sb)
            ab, ba = self._goes_on(pa, sa, pb, sb)
            self.adj.setdefault(a, []).append((b, "join", ab))
            self.adj.setdefault(b, []).append((a, "join", ba))
        for pa, sa, pb, sb, c in ties:
            a, b = node(pa, sa), node(pb, sb)
            self.adj.setdefault(a, []).append((b, "tie", float(c)))
            self.adj.setdefault(b, []).append((a, "tie", float(c)))
        for p, lst in self.at.items():
            lst.sort()
            for (s0, a), (s1, b) in zip(lst, lst[1:]):
                self.adj.setdefault(a, []).append((b, "path", (p, s0, s1)))
                self.adj.setdefault(b, []).append((a, "path", (p, s1, s0)))

    def _dir(self, p, s):
        """Path p's unit direction at arc length s, read over the samples' step either side (problem.tangent's)."""
        from .samples import STEP_M, _along
        path = self.net.paths[p]
        s0, s1 = max(0.0, s - STEP_M), min(float(path.length), s + STEP_M)
        xy, _m = _along(self.net.net, path, np.array([s0, s1]))
        d = xy[1] - xy[0]
        n = float(np.hypot(*d))
        return d / n if n > 0 else np.zeros(2)

    def _goes_on(self, pa, sa, pb, sb):
        """(the ratio of pb's grade to pa's, of pa's to pb's) a join of path pa at sa and pb at sb holds (problem's
        "grade": an end of one, pa's first, going on into the other within MERGE_DEG of straight on, the grade along it
        the cosine of their angle times the other's), or (None, None): the join holds their heights alone, each grade
        free. Signed, as the solve's: each grade along its own path's arc length, the cosine that of their directions."""
        from .problem import MERGE_DEG
        end = [min(x, self.net.paths[y].length - x) <= CLIMB_TOL_M for y, x in ((pa, sa), (pb, sb))]
        if not any(end):
            return None, None   # (neither ends there: a crossing joined at a node, no road going on into the other)
        cos = float(np.dot(self._dir(pa, sa), self._dir(pb, sb)))
        if abs(cos) < np.cos(np.radians(MERGE_DEG)):
            return None, None
        return (1.0 / cos, cos) if end[0] else (cos, 1.0 / cos)

    def _runs(self, p, lo, hi):
        """[(length, law)] of the members path p runs along between arc lengths lo < hi, in its order, each its length
        there and its law (laws.law_of: grade, vertical curve radius, km/h, drive radius); not one only touching the
        stretch at an end (CLIMB_TOL_M). A track's member at its city law where any of its places there is in a city
        (laws.city_in), else at its law outside one."""
        from . import laws
        path = self.net.paths[p]
        ends = list(path.start[1:]) + [path.length]
        out = []
        for (lo_law, city_law), a, b in zip(self.laws[p], path.start, ends):
            if a < hi - CLIMB_TOL_M and b > lo + CLIMB_TOL_M:
                law = city_law if city_law != lo_law and laws.city_in(self.net, p, max(a, lo), min(b, hi)) else lo_law
                out.append((min(b, hi) - max(a, lo), law))
        return out

    def climb(self, p, s0, s1):
        """The most path p can climb or fall between arc lengths s0 and s1: each member it runs along there at its own
        grade along its own length, as the solve holds them; not one only touching it at an end (#155: Bologna's trench,
        read at the 11 % of the street before its node and not its own 9 %, seemed partable by 5.55 m 24 m from the node
        where the laws allow 5.02, and a 5.15 m clearance there had no answer), nor the steepest member's over the whole
        stretch: Birmingham's A38(M) carriageway (level 1) and the A5127 it forks from, read as one path round their node,
        were 60 m of the primary's grade apart, 6.7 m, where 30 m of each at its own part them by 5.8; asked 6.35 m
        apart there, the block had no answer (#724)."""
        lo, hi = min(s0, s1), max(s0, s1)
        if hi - lo <= 2 * CLIMB_TOL_M:
            return 0.0
        return float(sum(length * law[0] for length, law in self._runs(p, lo, hi)))

    def eased(self, p, s0, s1):
        """The most path p can climb or fall from arc length s0, where it leaves level with the road it goes on from, to
        s1 (ramp's, from a grade of none). A ramp leaving a street at the street's grade does not climb its grade from its
        first metre: Shanghai's trunk_link onto the Beiheng elevated, a deck 54 m from where it forks off Tianmu West
        Road along the road's own line, held 6.35 m over that road there, could climb 6.5 m at its 12 % but 3.6 m on its
        400 m drive curve, and its block had no answer (#725)."""
        return self.ramp(p, s0, s1, 0.0)[0]

    def ramp(self, p, s0, s1, q):
        """(the most path p can climb or fall from arc length s0 to s1, its grade there at most): entering at a grade of
        q at most (None: free, its member's law), its grade grows by its vertical curve, 1 / the larger of the member's
        curve radius and its drive radius (laws.law_of: the solve holds both, |z''| at most that) per metre, up to the
        member's grade; a path shorter than problem.MIN_STEP_M has no vertical curve, as the solve poses it."""
        from .problem import MIN_STEP_M
        lo, hi = min(s0, s1), max(s0, s1)
        if hi - lo <= 2 * CLIMB_TOL_M:
            # (a place: its grade at most the law of the members it is on, of both at a node between two: the grade is
            # continuous along a path, and each one's law holds there)
            g = min(law[0] for _length, law in self._runs(p, lo - 2 * CLIMB_TOL_M, hi + 2 * CLIMB_TOL_M))
            return 0.0, float(g) if q is None else min(float(q), float(g))
        runs = self._runs(p, lo, hi)
        if s1 < s0:
            runs = runs[::-1]
        bent =self.net.paths[p].length >= MIN_STEP_M
        z = 0.0
        q = np.inf if q is None else float(q)
        for length, (g, rad, _kmh, drive) in runs:
            r = max(float(rad), float(drive)) if bent else 0.0
            q = min(q, g)
            if r <= 0.0 or q >= g:
                z += length * g
                q = g
                continue
            x = min(length, (g - q) * r)            # (m over which the grade grows to g)
            z += q * x + x * x / (2.0 * r) + (length - x) * g
            q = q + x / r
        return float(z), (None if not np.isfinite(q) else float(q))

    def apart(self, p, s, r, t, need):
        """Whether place s of path p and place t of path r can be need (m) apart in height: no route between them
        through the network's joins climbs less. Along a route the grade is carried as the solve holds it (ramp): out of
        place s free, along a path on its vertical curve, across a join that ties two grades (_goes_on) times its ratio,
        across one that does not free again.

        A label is (climb, the most the route can go on falling per m leaving its node along its path's arc length,
        the same leaving against it): a bound holds only the way the route goes on. Where it turns back at a node, or
        goes on into a road that leads back the way it came (a tied join's ratio negative), the grade it carried leads
        it the other way, and the bound is free: carried on, it read the route as able to fall less than it can, and a
        pair the laws can part was held joined. (A5's link goes on into the driveway it joins northward, and the route
        back to the clearance runs south.)

        One label is dropped where another at its node has no more climb than it but CLIMB_TOL_M nor more grade either
        way than it but GRADE_TOL. The tolerances keep the labels finite: a loop of joins going on into each other, the
        product of their ratios under 1, shrinks the grade it carries at no climb, each turn a new label, and Reach on
        A5's block never returned."""
        if p == r and self.climb(p, s, t) < need:
            return False
        inf = np.inf
        labels, heap = {}, []

        def push(d, qp, qm, n):
            if d >= need:
                return
            got = labels.setdefault(n, [])
            if any(d0 <= d + CLIMB_TOL_M and p0 <= qp + GRADE_TOL and m0 <= qm + GRADE_TOL for d0, p0, m0 in got):
                return
            got[:] = [x for x in got if not (d <= x[0] and qp <= x[1] and qm <= x[2])] + [(d, qp, qm)]
            heapq.heappush(heap, (d, qp, qm, n))

        def leave(path, s0, s1, qp, qm):
            """(climb, label's two bounds) along path from s0 to s1, leaving s0 with bounds qp / qm."""
            e = np.sign(s1 - s0)
            q = qp if e > 0 else qm if e < 0 else min(qp, qm)
            c, q2 = self.ramp(path, s0, s1, None if not np.isfinite(q) else q)
            q2 = inf if q2 is None else q2
            return c, ((q2, inf) if e > 0 else (inf, q2) if e < 0 else (q2, q2))

        for sj, n in self.at.get(p, ()):
            c, (qp, qm) = leave(p, s, sj, inf, inf)
            push(c, qp, qm, n)
        on_r = {n: sj for sj, n in self.at.get(r, ())}
        while heap:
            d, qp, qm, n = heapq.heappop(heap)
            if (d, qp, qm) not in labels.get(n, ()):
                continue
            if n in on_r and d + leave(r, on_r[n], t, qp, qm)[0] < need:
                return False
            for m, kind, v in self.adj.get(n, ()):
                if kind == "join":
                    if v is None:
                        push(d, inf, inf, m)
                    elif v > 0:
                        push(d, qp * v, qm * v, m)
                    else:
                        push(d, -qm * v, -qp * v, m)
                elif kind == "tie":
                    push(d + v, inf, inf, m)
                else:
                    c, (p2, m2) = leave(v[0], v[1], v[2], qp, qm)
                    push(d + c, p2, m2, m)
        return True


def _layer_only(m):
    """Whether m is a way whose only structure evidence is OSM's layer alone, not classified as a car park's road or
    ramp: never a structure, so no clearance is imposed against it at all (#878)."""
    return bool(getattr(m, "layered", False)) and not getattr(m, "park", False) and getattr(m, "ramp", None) is None


def _share_node(ma, mb, oa, ob):
    """Whether the roads of two crossing members (ma, mb, each with the member it is ordered as, oa, ob: _ordered_as)
    share a map node."""
    na = set(ma.nodes or ()) | set(oa.nodes or ())
    nb = set(mb.nodes or ()) | set(ob.nodes or ())
    return bool(na & nb)


def on_layer(network, a, sa, b, sb):
    """Whether the order of members a and b crossing (at sa, sb) rests on a member of OSM's layer alone
    (gradeshapes.Member's layered): one of them, or the structure it is ordered as (_ordered_as)."""
    net = network.net
    return bool(net.m[_ordered_as(network, a, sa, network.at[b][0])].layered
                or net.m[_ordered_as(network, b, sb, network.at[a][0])].layered)


def layer(network, a, sa, b, sb, q, reach=None):
    """The Layer of members a and b of the network crossing at q (reach: Reach(network), made once)."""
    net = network.net
    ma, mb = net.m[a], net.m[b]
    oa, ob = net.m[_ordered_as(network, a, sa, network.at[b][0])], net.m[_ordered_as(network, b, sb, network.at[a][0])]
    up = _gsh._over(oa, ob)
    if up is None:
        return Layer(a, sa, b, sb, q, None, 0.0, "apart" if oa.kind == ob.kind == "tunnel" else "grade")
    if _layer_only(oa) or _layer_only(ob):
        return Layer(a, sa, b, sb, q, None, 0.0, "layer")
    if (oa.layered or ob.layered) and _share_node(ma, mb, oa, ob):
        return Layer(a, sa, b, sb, q, None, 0.0, "layer")
    by_kind = _gsh.LEVEL_BAND[ma.kind] != _gsh.LEVEL_BAND[mb.kind]
    if (not by_kind and (_near_end(network, a, sa) or _near_end(network, b, sb))) or \
            (by_kind and network.at[a][0] != network.at[b][0] and _leaves_onto(network, a, sa, _key(mb))
             and _leaves_onto(network, b, sb, _key(ma))):
        return Layer(a, sa, b, sb, q, None, 0.0, "merge")
    if _near_open_end(network, a, sa) or _near_open_end(network, b, sb):
        return Layer(a, sa, b, sb, q, None, 0.0, "open")
    u, d = (a, b) if up == "i" else (b, a)
    need = float(_gsh.clearance_need(net, u, d, q))
    if not (Reach(network) if reach is None else reach).apart(*network.path_s(a, sa), *network.path_s(b, sb), need):
        return Layer(a, sa, b, sb, q, None, 0.0, "joined")
    return Layer(a, sa, b, sb, q, "a" if up == "i" else "b", need,
                 "kinds" if _gsh.LEVEL_BAND[oa.kind] != _gsh.LEVEL_BAND[ob.kind] else "levels")


def order(network):
    """[Layer] of every crossing of the network (step 1's), in its order."""
    reach = Reach(network)
    return [layer(network, a, sa, b, sb, q, reach) for a, sa, b, sb, q in network.crossings]


def summary(layers):
    """{why: count}: what the layers rest on."""
    out = {}
    for x in layers:
        out[x.why] = out.get(x.why, 0) + 1
    return out
