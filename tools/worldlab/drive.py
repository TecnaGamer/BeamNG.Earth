"""A car and a truck driven along the AI's road graph of a captured world, on what is solid there: where a wheel finds
nothing under it, a step, something in the way, too little height or a crest that throws the car.

Solid is what the mod makes solid (roads.lua): the terrain block, its holes left open, and the road tiles' collision
shapes. The drawn road surface is not: a car drives on the ground under it. The vehicles are boxes on two axles which
follow each lane at any speed; there are no tyres, springs or steering, so a finding is a place to drive to in the game
and a clean run is no promise."""
import collections
import dataclasses
import math
import re

import numpy as np

import checks
import scene as scenemod


@dataclasses.dataclass(frozen=True)
class Vehicle:
    name: str
    width: float
    height: float
    wheelbase: float
    front: float            # m of body in front of the front axle, and behind the rear one
    rear: float
    track: float            # m between the wheels of an axle
    clearance: float
    step: float             # m: a wheel's height against the line half a metre before and behind it (a ledge, a kink)
    grade: float            # along the road, over the wheelbase
    lean: float             # across it, over the track
    drivability: float      # sent only down roads the graph gives at least this


CAR = Vehicle("car", 1.85, 1.5, 2.7, 0.9, 1.0, 1.55, 0.14, 0.08, 0.35, 0.25, 0.0)
TRUCK = Vehicle("truck", 2.55, 4.1, 6.0, 1.4, 2.6, 2.05, 0.25, 0.12, 0.20, 0.12, 0.6)      # (a rigid one; no tracks, alleys)
VEHICLES = {v.name: v for v in (CAR, TRUCK)}

DS = 0.25                   # m between the wheels' samples along a lane
BODY = 2                    # samples between two looks at the body's room (0.5 m)
REACH_M = 0.35              # a surface this far over or under the last one is still the one driven on
STEP_M = 0.5                # half the length a step is measured over
LOST_M = 3.0                # a surface further than this from the road's own height is not the road: a fall ends there,
                            # and the lane goes on where one is nearer again (a tunnel: its floor beyond a gap)
HOLE_M = 0.5                # a gap this long under a wheel is a hole (a wheel rolls over a shorter one)
SNAP_M = 3.0                # a tunnel stretch's end this near a road's node is joined to it
BORE_HALF_M = 1.9           # half width of a tunnel no road of the graph leads into: one lane down its middle
LEAD_M = 10.0               # each road is driven this far on through the junction at its end
EDGE_M = 4.0                # from the terrain block's edge, where the ground ends
OFF_GRAPH_M = 1.5           # the graph's height against the surface under it
AT_GRAPH_M = 0.5            # a surface this near the graph's height is the road
EDGE_GAP_M = 5.0            # a deck that begins after this much of the road was missing begins with a drop
DRAWN_M = 3.0               # a drawn road over the wheels for this far, with nothing solid at it, is a hole
FLOORS_M = 1.0              # two wheels further apart in height than this are on two floors
LIFT_M = 5.0                # half the chord the crest is measured over (tests/drivability.py's LIFT_HALF)
LIFT_G = 1.0                # upward: the car leaves the road
G = 9.81
TOUCH_M = 0.03              # into the body, before it counts (tyres and springs give more)
LOW_M = 0.35                # something solid lower than this over the wheels scrapes the body, higher it stops it
HUMP_M = 0.8                # ... but the road's own hump scrapes up to this
VIEW_M = 10.0               # a finding's camera stands this far before it on the lane
ROOM_M = 2.5                # a surface with another one nearer over it than this is not one to drive on
ROOF_M = 8.0                # a tunnel's roof is less than this over its floor
FLOOR_GAP_M = 2.0           # a tunnel's floor goes on beyond a gap of this
PORTAL_M = 30.0             # a tunnel's floor begins within this of its mouth
PORTAL_SLOPE = 0.12         # the graph's height near a mouth is believed where it is within this slope of the floor inside
BRIDGE_M = 100.0            # so far before a tile that has not come, a missing deck can be that tile's
APART_M = 15.0              # what is found nearer together than this is one place
TRACK = 0.3                 # under it a farm or forest track: twice the steps and the lean are to be expected
MAJOR = 0.7                 # the graph's drivability of a street and up; service roads, lanes and tracks are under it
ERRORS = ("hole", "drop", "blocked")        # on a major road; anything else is a warning
TITLES = {                  # the graver first: what a place has of the later ones is put with its first
    "hole": "nothing solid under a wheel: the {v} falls through",
    "drop": "the ground drops away under a wheel by over {reach} m",
    "blocked": "something solid stands in the lane",
    "low": "too little height for the {v}",
    "item": "a tree, post or barrier stands in the lane",
    "step": "a step or a sharp kink under a wheel",
    "scrape": "the {v}'s underbody or nose hits the ground or something low",
    "grade": "steeper than the {v} is likely to climb",
    "lean": "the road leans sideways more than the {v} likes",
    "crest": "a crest throws the {v} off the road at the AI's own speed",
    "graph": f"the AI's road graph runs over {OFF_GRAPH_M} m above or below what there is to drive on",
}
HINTS = {
    "hole": "a tunnel's or underpass's floor, or a deck's collision shape, that is missing or has a gap?",
    "blocked": "a building on a service road is often the map's: a covered passage or a garage drawn through its outline",
    "graph": "the AI's cars are put at the graph's height: traffic would appear in the air or in the ground",
    "item": "worldlab knows a placed item's place and height, not its shape or whether the game makes it solid",
}
TUNNEL = "tunnel"           # (in an edge of with_tunnels, where the graph's own have a number or null)
CLIFF_DRAWN = re.compile(r"cliff(Strip)?\d*")
NO_COLLIDE = frozenset((    # trees.lua: the placed items a car drives through (and its saplings, by their mesh's height)
    "mapped_hedge tuft fern nz_shrub_north nz_shrub_south fr_j1 fr_j3 fr_j6 shrub desert_shrub door lamplens high_mast_light "
    "fr_lantern_light lampglow wallsign_logistics wallsign_rentabox wallsign_lemon wallsign_turboburger rooftank").split())


# --- what is solid --------------------------------------------------------------------------------------------------------
def solid_part(what, parts):
    """Does the mod give this part of a road tile a collision, the tile having these parts? (roads.lua: a collision mesh of
    its own, where there is one, takes the drawn shape's place)"""
    if (what in scenemod.DRAWN_ROADS + ("puddle", "bank", "wire") or scenemod.part_kind(what) in ("sign", "hedge")
            or CLIFF_DRAWN.fullmatch(what)):
        return False
    if what == "deck":
        return "deckCol1" not in parts
    if what == "walk":
        return "walkcol" not in parts
    if re.fullmatch(r"bld\d*", what):
        return "bldcol" not in parts
    if re.fullmatch(r"rail\d*", what):
        return not any(p.startswith("railcol") for p in parts)
    return True


def solids(sc):
    """The objects a car can touch."""
    near = [o for o in sc.objs if o.id.startswith(("roads:", "skin:"))]
    parts = collections.defaultdict(set)
    for o in near:
        parts[o.key].add(o.what)
    def is_set(o):          # (a switch's rails: those of the route it stands at, railparts.lua)
        piece = sc.rail_piece(o.key, o.what)
        return piece is None or all(sc.rail_routes[o.key][0]["junctions"][j]["set"] == side for j, side in piece)
    return [o for o in near if (o.solid if o.what == "b3dmr" else solid_part(o.what, parts[o.key]) and is_set(o))]


def terrain_height(b, x, y):
    """The physics ground: two flat triangles a square, their diagonal turned from square to square (NaN: a hole)."""
    out = np.full(len(x), np.nan)
    fx, fy = (x - b.x0) / b.s, (y - b.y0) / b.s
    n = b.z.shape[0]
    ok = np.nonzero((fx >= 0) & (fy >= 0) & (fx < n - 1) & (fy < n - 1))[0]
    i, j = np.floor(fx[ok]).astype(int), np.floor(fy[ok]).astype(int)
    u, v = fx[ok] - i, fy[ok] - j
    p, q, r, s = b.z[j, i], b.z[j, i + 1], b.z[j + 1, i], b.z[j + 1, i + 1]
    even = np.where(v > u, p + v * (r - p) + u * (s - r), p + u * (q - p) + v * (s - q))
    odd = np.where(u + v <= 1, p + u * (q - p) + v * (r - p), s + (1 - u) * (r - s) + (1 - v) * (q - s))
    out[ok] = np.where((i + j) % 2 == 1, odd, even)
    if b.holes is not None:
        out[ok[b.holes[j, i]]] = np.nan
    return out


# --- the lanes ------------------------------------------------------------------------------------------------------------
def graph_of(sc):
    """The AI's road graph in force: the last one sent for the current origin (navgraph.py), or None."""
    for rec in reversed(sc.cap.records):
        m = rec["m"]
        if rec["t"] <= sc.t and m.get("type") == "navgraph" and m.get("anchorId") == sc.aid:
            return sc.cap.json_of(rec)
    return None


def with_tunnels(graph):
    """The graph with its tunnel stretches ("lines", which the AI does not drive) as edges of their own, joined to the
    roads at their portals. The lines have no height, lanes or width: the lanes and the width are those of the road that
    leads in, the height is None (follow() finds the floor)."""
    nodes, edges = dict(graph["nodes"]), [e for e in graph["edges"]]
    lines = [ln for ln in graph.get("lines") or [] if math.hypot(ln[2] - ln[0], ln[3] - ln[1]) > 0.05]
    if not lines:
        return {**graph, "nodes": nodes, "edges": edges}
    names, xy = list(nodes), np.array([n[:2] for n in nodes.values()], np.float64).reshape(-1, 2)
    own, count = {}, collections.Counter(p for ln in lines for p in {tuple(ln[:2]), tuple(ln[2:4])})

    def node(p):
        if p not in own:
            d = np.hypot(xy[:, 0] - p[0], xy[:, 1] - p[1]) if len(names) else np.zeros(0)
            k = int(d.argmin()) if len(d) else -1
            if k >= 0 and d[k] <= (SNAP_M if count[p] == 1 else 0.1):
                own[p] = names[k]
            else:
                own[p] = f"tunnel{len(own)}"
                nodes[own[p]] = [p[0], p[1], None, 0.0]
        return own[p]
    bores = [(node(tuple(ln[:2])), node(tuple(ln[2:4])), ln) for ln in lines]
    at = collections.defaultdict(list)
    for e in edges:
        at[e[0]].append(e)
        at[e[1]].append(e)
    joined, best = {}, {}                       # node -> its bore's root; root -> (how well it lines up, the road leading in)

    def root(n):
        while joined.setdefault(n, n) != n:
            n = joined[n]
        return n
    for a, b, _ in bores:
        joined[root(a)] = root(b)
    for a, b, ln in bores:
        d = np.array([ln[2] - ln[0], ln[3] - ln[1]])
        for n in (a, b):
            for e in at[n]:
                q = np.subtract(nodes[e[1]][:2], nodes[e[0]][:2])
                c = abs(float(q @ d)) / max(math.hypot(*q) * math.hypot(*d), 1e-9)
                if c > best.get(root(n), (0.8,))[0]:
                    best[root(n)] = c, e
    for a, b, ln in bores:
        e = best.get(root(a), (0, (None, None, 1, 1, 0, 0, 0, BORE_HALF_M)))[1]
        if a != b:
            edges.append([a, b, e[2], e[3], e[4], ln[5] if len(ln) > 5 else 15.0, ln[4], e[7], TUNNEL])
    return {**graph, "nodes": nodes, "edges": edges}


def chains(graph, leads=None):
    """The graph's edges joined into roads that run from junction to junction, each with a lead of LEAD_M or more at its ends:
    [([node, ...], [edge, ...])]. leads: a list that gets for each how long its first and its last lead are."""
    nodes, at = graph["nodes"], collections.defaultdict(list)
    edges = [e for e in graph["edges"] if e[0] in nodes and e[1] in nodes and e[0] != e[1]]
    for k, e in enumerate(edges):
        at[e[0]].append(k)
        at[e[1]].append(k)

    def other(k, n):
        return edges[k][1] if edges[k][0] == n else edges[k][0]

    def walk(n, k):
        names, ks = [n], []
        while k is not None and k not in used:
            used.add(k)
            ks.append(k)
            n = other(k, n)
            names.append(n)
            k = next((j for j in at[n] if j not in used), None) if len(at[n]) == 2 else None
        return names, ks
    used, out = set(), []
    for ends in (True, False):              # (rings, which have no junction, last)
        for n in sorted(at):
            for k in at[n] if (len(at[n]) != 2) == ends else ():
                if k not in used:
                    names, ks = walk(n, k)
                    out.append((names, [edges[j] for j in ks]))
    for names, es in out:                   # the lead through each end's junction, along the straightest road there
        length = []
        for front in (True, False):
            left, end, prev = LEAD_M, names[0 if front else -1], names[1 if front else -2]
            while left > 0:
                a = np.subtract(nodes[end][:2], nodes[prev][:2])
                best = None
                for k in at[end]:
                    n = other(k, end)
                    if n == prev:
                        continue
                    b = np.subtract(nodes[n][:2], nodes[end][:2])
                    c = float(a @ b) / max(math.hypot(*a) * math.hypot(*b), 1e-9)
                    if c > 0.8 and (best is None or c > best[0]):
                        best = c, k, n, math.hypot(*b)
                if best is None or best[2] in names:
                    break
                _, k, n, d = best
                names.insert(0, n) if front else names.append(n)
                es.insert(0, edges[k]) if front else es.append(edges[k])
                left, prev, end = left - d, end, n
            length.append(LEAD_M - left)
        if leads is not None:
            leads.append(length)
    return out


def _smooth(a, n):
    k = np.ones(2 * n + 1) / (2 * n + 1)
    return np.convolve(np.pad(a, n, mode="edge"), k, "valid")


def lanes(sc, graph, v, both=False):
    """The lanes vehicle v drives: [{x, y, tx, ty, graph_z, node (bool), speed, edge}], a sample every DS, and the metres
    of road it was not sent down. both: every road from its other end too (those lanes are "back"), with leads of LEAD_M and a
    sample at its junctions: so the same road, cut in other pieces in another graph, is looked at in the same places."""
    out, skipped, nodes, leads = [], 0.0, graph["nodes"], []
    roads = [(names, es, lead, False) for (names, es), lead in zip(chains(graph, leads), leads)]
    for names, es, lead, back in roads + [(n[::-1], e[::-1], m[::-1], True) for n, e, m, _ in roads if both]:
        p = np.array([nodes[n][:3] for n in names], np.float64)         # (a height of None: NaN)
        d = np.hypot(*np.diff(p[:, :2], axis=0).T)
        keep = np.r_[True, d > 0.01]
        p, es, d = p[keep], [e for e, k in zip(es, keep[1:]) if k], d[keep[1:]]
        if not es:
            continue
        run = np.r_[0.0, np.cumsum(d)]
        # (not in a tunnel, which is taken whole: it can be one that was not built)
        over = [max(m - LEAD_M, 0.0) if both and e[8:9] != [TUNNEL] else 0.0 for m, e in zip(lead, (es[0], es[-1]))]
        s = np.arange(over[0] + (lead[0] - over[0]) % DS if both else 0.0, run[-1] - over[1], DS)
        if len(s) < 8:
            continue
        which = np.clip(np.searchsorted(run, s, "right") - 1, 0, len(es) - 1)
        fits = np.array([e[6] >= v.drivability and 2 * e[7] >= v.width + 0.2 for e in es])
        skipped += 0.0 if back else float(d[~fits].sum())
        if not fits.any():
            continue
        cx, cy = (_smooth(np.interp(s, run, p[:, i]), int(1.0 / DS)) for i in (0, 1))
        tx, ty = np.gradient(cx), np.gradient(cy)
        n = np.maximum(np.hypot(tx, ty), 1e-9)
        tx, ty = tx / n, ty / n
        bore = np.array([e[8:9] == [TUNNEL] for e in es])[which]
        node = np.zeros(len(s), bool)
        at = np.round((run - s[0]) / DS).astype(int)
        node[at[(at >= 0) & (at <= len(s) + 1)].clip(max=len(s) - 1)] = True
        count = np.array([max(1, int(e[3] or 0) + int(e[4] or 0)) for e in es])
        half = np.array([e[7] for e in es], float)
        seen = []
        for lane in range(count.max()):
            at = np.minimum(lane, count - 1)
            room = np.maximum(half - v.width / 2 - 0.1, 0.0)
            off = np.clip(half - (2 * at + 1) * half / count, -room, room)
            off = _smooth(off[which], int(5.0 / DS))
            if any(np.abs(off - o).max() < 0.3 for o in seen):
                continue
            seen.append(off)
            out.append({"x": cx - ty * off, "y": cy + tx * off, "tx": tx, "ty": ty, "node": node, "ok": fits[which],
                        "fits": fits[which], "back": back,
                        "graph_z": np.where(bore, np.nan, np.interp(s, run, p[:, 2])), "bore": bore,
                        "speed": np.array([e[5] for e in es], float)[which],
                        "edge": es, "which": which})
    return out, skipped


def _judged(sc, x, y):
    """(where the world is there to be driven on: inside the terrain block, on squares whose road tile has come whole;
    where such a tile has not come)."""
    import geodesy
    import geotiles
    b = sc.block
    w = (b.n - 1) * b.s
    ok = (x > b.x0 + EDGE_M) & (y > b.y0 + EDGE_M) & (x < b.x0 + w - EDGE_M) & (y < b.y0 + w - EDGE_M)
    come = np.ones(len(x), bool)
    if len(x):
        lat, lon, _ = geodesy.EnuFrame(*sc.origin).enu_to_geodetic(x, y, np.zeros(len(x)))
        tiles, which = np.unique(np.stack(geotiles.tile_of(lat, lon), 1), axis=0, return_inverse=True)
        got = [sc.road.get(geotiles.key(*t)) for t in tiles]
        come = np.array([bool(r and r["skin"]) for r in got])[which.ravel()]
    return ok & come, ~come


# --- driving --------------------------------------------------------------------------------------------------------------
class Solid:
    """The solid world near the lanes (or these objects of it, and pick(shape)'s triangles of them): its surfaces over a point,
    and points on its walls."""

    def __init__(self, sc, x, y, objs=None, pick=None):
        self.sc, self.names, self.parts = sc, ["terrain"], []
        lo, hi = (x.min() - 4, y.min() - 4), (x.max() + 4, y.max() + 4)
        for o in solids(sc) if objs is None else objs:
            s, box = sc.cap.shape(o.blob), o.box(sc)
            if box is None or isinstance(s, str) or not len(s.tris) or box[1][0] < lo[0] or box[0][0] > hi[0] \
                    or box[1][1] < lo[1] or box[0][1] > hi[1]:
                continue
            pos, tris = o.world(sc), s.tris if pick is None else s.tris[pick(s)]
            if not len(tris):
                continue
            p = pos[tris]
            n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
            up = n[:, 2] / np.maximum(np.linalg.norm(n, axis=1), 1e-12)
            self.names.append(o.id)
            self.parts.append((pos, tris, up, box))

    def over(self, x, y):
        """(point, height, object, does it look up) of every solid surface over or under the points."""
        z = terrain_height(self.sc.block, x, y)
        k = np.nonzero(np.isfinite(z))[0]
        got = [(k, z[k], np.zeros(len(k), int), np.ones(len(k), bool))]
        for i, (pos, tris, up, box) in enumerate(self.parts, 1):
            q = np.nonzero((x >= box[0][0]) & (x <= box[1][0]) & (y >= box[0][1]) & (y <= box[1][1]))[0]
            for pt, tri, h in scenemod.surfaces_over(pos, tris, x[q], y[q]) if len(q) else ():
                got.append((q[pt], h, np.full(len(pt), i), up[tri] > 0.2))
        return [np.concatenate(c) for c in zip(*got)]

    def walls(self, near):
        """Yields (points, object) on the steep faces, every 0.25 m; near(x0, y0, x1, y1) says which boxes matter."""
        for i, (pos, tris, up, _) in enumerate(self.parts, 1):
            p = pos[tris[np.abs(up) < 0.35]]
            if len(p):
                p = p[near(p[:, :, 0].min(1), p[:, :, 1].min(1), p[:, :, 0].max(1), p[:, :, 1].max(1))]
            side = np.linalg.norm(p - np.roll(p, 1, axis=1), axis=2).max(1) if len(p) else np.zeros(0)
            n = np.clip(np.ceil(side / 0.25), 1, 400).astype(int)
            for m in np.unique(n):
                a, b = np.meshgrid(np.arange(m + 1), np.arange(m + 1))
                a, b = a[a + b <= m] / m, b[a + b <= m] / m
                w = np.stack([a, b, 1 - a - b], 1)
                q = np.einsum("kc,tcd->tkd", w, p[n == m]).reshape(-1, 3)
                yield q, i


def _chained(runs):
    """[[(sample, height)]] of pieces of surfaces -> the longest lines of them, each along one floor: from piece to piece
    over a gap no longer than PORTAL_M, no steeper than PORTAL_SLOPE."""
    out, runs = [], sorted(runs, key=lambda r: r[0][0])
    while runs:
        length, before = [len(r) for r in runs], [None] * len(runs)
        for n, r in enumerate(runs):
            for k in range(n):
                gap = (r[0][0] - runs[k][-1][0]) * DS
                if 0 < gap <= PORTAL_M and abs(r[0][1] - runs[k][-1][1]) <= max(REACH_M, PORTAL_SLOPE * gap) and length[k] + len(r) > length[n]:
                    length[n], before[n] = length[k] + len(r), k
        n, used = int(np.argmax(length)), []
        while n is not None:
            used.append(n)
            n = before[n]
        out.append([at for n in reversed(used) for at in runs[n]])
        runs = [r for n, r in enumerate(runs) if n not in used]
    return out


def bore_floor(bore, ok, faces, built, decks, graph_z):
    """The height of a tunnel's own floor along a lane (NaN: not known), told from its roof, from the hill over it and from
    a tunnel or bridge that crosses: a line of surfaces with a built roof over them, along half of the tunnel or from its
    mouth in, that goes on where its roof ends, as only the way in and out does. Of more than one, the one that goes on at
    both ends, then the one the road outside is at, then a deck (a lining can be the roof of a tunnel under this one), then
    the longest, then the lowest. bore: which samples are in a tunnel, ok: which are judged; faces: for each sample every
    (height, object, does it look up) under the lane's wheels, those just outside too; built: the objects tunnels are made
    of, decks: those of them that are decks."""
    out = np.full(len(bore), np.nan)
    for a, b in _runs(bore & ok):
        runs = {True: [], False: []}                    # of decks, of linings: [[(sample, height)]]
        for i in range(a, b):
            roofs = [h for h, o, _ in faces[i] if o in built]
            top = max((h for h, o, _ in faces[i] if o in built and o not in decks), default=-np.inf)       # (a bridge over it is no roof)
            for h, deck in sorted({(h, o in decks) for h, o, up in faces[i] if up and o in built and top - h > ROOM_M
                                   and any(ROOM_M < r - h < ROOF_M for r in roofs)}):
                run = next((r for r in reversed(runs[deck]) if 0 <= i - r[-1][0] <= FLOOR_GAP_M / DS and abs(h - r[-1][1]) <= REACH_M), None)
                if run is None:
                    runs[deck].append([(i, h)])
                elif run[-1][0] < i:
                    run.append((i, h))
        ends = [(i, graph_z[k]) for i, k in ((a, a - 1), (b - 1, b)) if 0 <= k < len(bore) and np.isfinite(graph_z[k])]

        def off(line, near=PORTAL_M):                   # how far from the road outside, if it is near it at all
            d = min((abs(p[1] - g) for i, g in ends for p in (line[0], line[-1]) if abs(p[0] - i) * DS < near), default=OFF_GRAPH_M)
            return min(d, OFF_GRAPH_M)

        def goes_on(line):                              # how many of its ends do (or are at the edge of what is judged)
            count = 0
            for (i, h), step in ((line[0], -1), (line[-1], 1)):
                for _ in range(int(FLOOR_GAP_M / DS)):
                    i += step
                    if not 0 <= i < len(bore) or not ok[i]:
                        break
                    beside = [q for q, _, up in faces[i] if up and abs(q - h) <= REACH_M]
                    if not beside:
                        h = None
                        break
                    h = min(beside, key=lambda q: abs(q - h))
                count += h is not None
            return count

        def own(line):                                  # (not only where another tunnel crosses)
            return 2 * len(line) >= b - a or min(line[0][0] - a, b - 1 - line[-1][0]) * DS < PORTAL_M and \
                (len(line) * DS >= PORTAL_M or off(line) < AT_GRAPH_M)
        lines = []                                      # [(how good it is, the least is the best; line)]
        for deck in (True, False):
            for line in _chained(runs[deck]):
                on = goes_on(line) if own(line) else 0
                if on:
                    mean = sum(h for _, h in line) / len(line)
                    lines.append(((-on, round(off(line), 1), round(off(line, np.inf), 1), not deck, -round(len(line) / (b - a), 1), mean), line))
        while lines:
            most = max(len(line) for _, line in lines)
            _, best = min((e for e in lines if 2 * len(e[1]) >= most or off(e[1]) < AT_GRAPH_M), key=lambda e: e[0])
            for i, h in best:
                out[i] = h
            lines = [e for e in lines if e[1][0][0] > best[-1][0] or e[1][-1][0] < best[0][0]]
    return out


def portal_heights(bore, floor, graph_z):
    """The graph's heights with those at a tunnel's mouth put right: the node there can have the height of the hill over
    it. From the floor inside out to where the graph can have come from it at a road's slope; if it never does, the road is
    at another height out there, and the graph is left as it is."""
    out = graph_z.copy()
    for a, b in _runs(bore):
        for k, step in ((a - 1, -1), (b, 1)):
            if not (0 <= k < len(bore)) or not np.isfinite(graph_z[k]):
                continue
            inside = np.arange(k - step, k - step * (int(PORTAL_M / DS) + 1), -step)
            inside = inside[(inside >= a) & (inside < b)]
            there = inside[np.isfinite(floor[inside])]
            if not len(there) or abs(graph_z[k] - floor[there[0]]) <= LOST_M:
                continue
            f, j = floor[there[0]], k
            while 0 <= j < len(bore) and np.isfinite(graph_z[j]) and abs(graph_z[j] - f) > PORTAL_SLOPE * abs(j - there[0]) * DS:
                j += step
            if 0 <= j < len(bore) and np.isfinite(graph_z[j]):
                at = np.arange(k, j, step)
                out[at] = f + (graph_z[j] - f) * np.abs(at - there[0]) / max(abs(j - there[0]), 1)
    return out


def follow(hits, graph_z, ok, floors=frozenset(), floor_z=None, told_z=None):
    """The surface under one wheel along a lane. hits: for each sample its [(height, object)], the highest first; graph_z:
    the graph's height (NaN in a tunnel, where the start is on one of `floors`, the tunnels' shapes). A wheel that got
    off the road (over a ledge, up a wall) is put back on it where a surface is at the graph's height again; in a tunnel at
    floor_z (bore_floor()). told_z: the graph's height as it was told, where graph_z is put right (portal_heights()).
    -> (height, NaN: none; object; events [(kind, sample, metres, object landed on)])."""
    n, need, need_edge = len(hits), int(round(HOLE_M / DS)), int(round(EDGE_GAP_M / DS))
    z, obj, events = np.full(n, np.nan), np.zeros(n, int), []
    last, gone, lost = None, 0, None            # lost: the height before the road was lost, for finding it again
    said = False                                # that nothing is at the road's height here
    since = 0                                   # samples in a row with nothing to start on
    told_z = graph_z if told_z is None else told_z
    road_z = graph_z if floor_z is None else np.where(np.isfinite(graph_z), graph_z, floor_z)

    def within(i, h):
        return next(((a, o) for a, o in hits[i] if h - REACH_M <= a <= h + REACH_M), None)

    def clear(i, h):                            # (a floor under another one, or in the ground, is none to drive on)
        return not any(h + REACH_M < a < h + ROOM_M for a, _ in hits[i])

    def start(i):
        if np.isfinite(graph_z[i]):
            for g in (graph_z[i], told_z[i]):
                found = [e for e in hits[i] if abs(e[0] - g) < LOST_M]
                if found:
                    return min(found, key=lambda e: (not clear(i, e[0]), abs(e[0] - g)))
            return None
        if np.isfinite(road_z[i]):              # (in a tunnel: its floor, not its roof nor the hill)
            found = [e for e in hits[i] if abs(e[0] - road_z[i]) < AT_GRAPH_M]
            if found:
                return min(found, key=lambda e: abs(e[0] - road_z[i]))
        if lost is not None:                    # (the far side of a gap: a floor not far up or down, not the hill over it)
            got = min((e for e in hits[i] if abs(e[0] - lost) < LOST_M), key=lambda e: (e[1] not in floors, abs(e[0] - lost)), default=None)
            if got is None or abs(got[0] - lost) <= REACH_M:
                return got
            return next((e for e in hits[i] if e[1] in floors and ROOM_M < got[0] - e[0] < ROOF_M), got)       # (else on its roof)
        return next((e for e in reversed(hits[i]) if e[1] in floors), None)

    def in_the_air(i, h, o):
        """Tell where the deck the wheel is put on at sample i begins, if that is high over the ground the wheel was on, or
        under it: no way leads onto it. (Not over another deck: the two of a bridge.)"""
        if o not in floors:
            return
        j, k = i, i - 1                         # (over slits, as where two tiles meet)
        while k >= 0 and ok[k] and j - k <= FLOOR_GAP_M / DS:
            got = within(k, h)
            if got:
                j, h = k, got[0]
            k -= 1
        q = next((q for q in range(j, -1, -1) if np.isfinite(z[q])), None)     # (where the wheel last was)
        if k < 0 or not ok[k] or q is None or q <= k and lost is None:
            return
        was, far = z[q] if q > k else lost, (j - q) * DS
        if abs(h - was) > max(LOST_M, PORTAL_SLOPE * far) and not (obj[q] in floors and (q == j or lost is None)):
            events.append(("drop", j, abs(h - was), int(obj[j])))

    for i in range(n):
        if not ok[i]:
            last, gone, lost, said, since = None, 0, None, False, 0
            continue
        if last is None:
            got = start(i)
            since += 1
            if got is not None:
                if said and lost is None and since > need_edge and hits[i - 1] and np.isfinite(graph_z[i]):
                    a, o = min(hits[i - 1], key=lambda e: abs(e[0] - got[0]))      # (the same edge, from its other side)
                    if got[0] - a > REACH_M:
                        events.append(("drop", i, got[0] - a, o))
                if lost is not None:
                    in_the_air(i, *got)
                z[i], obj[i] = got
                last, lost, gone, said, since = z[i], None, 0, False, 0
            elif np.isfinite(graph_z[i]) and hits[i]:
                if not said:                            # (only the ground far under the road, say: a deck not there)
                    events.append(("graph", i, min((a - graph_z[i] for a, _ in hits[i]), key=abs), None))
                said = True
            elif not said and np.isfinite(graph_z[i]) and i + need <= n and all(ok[j] and not hits[j] for j in range(i, i + need)):
                events.append(("hole", i, HOLE_M, None))
            elif not said and lost is None and since == need and not np.isfinite(graph_z[i]) \
                    and all(o == 0 for j in range(i - need + 1, i + 1) for _, o in hits[j]):    # (in a tunnel with only the hill)
                events.append(("hole", i - need + 1, HOLE_M, None))
                said = True
            continue
        off = abs(last - road_z[i])
        if off > REACH_M and not abs(last - told_z[i]) <= REACH_M and within(i, last):      # (not where its own surface ends: a fall)
            road, o = min(hits[i], key=lambda e: abs(e[0] - road_z[i]))
            if abs(road - road_z[i]) < min(AT_GRAPH_M, off - REACH_M) and clear(i, road):
                if road - last > REACH_M and ok[i - 1] and not within(i - 1, road):         # (it begins here, too high)
                    events.append(("blocked" if road - last < 2.5 else "drop", i, road - last, o))
                else:                                           # (the road was there all along: no step the car would feel)
                    in_the_air(i, road, o)
                    events.append(("seat", i, 0.0, None))
                last = road
        got = within(i, last)
        if got is None and any(within(j, last) for j in range(i + 1, min(i + need, n)) if ok[j]):
            continue                                    # (a slit: the wheel rolls over it)
        if got is None:
            below = next(((a, o) for a, o in hits[i] if a < last), None)
            face = min((a - last for a, _ in hits[i] if last < a < last + 2.5), default=None)       # (the body's to hit)
            if below is not None and (face is None or last - below[0] < face):
                was = events.pop()[2] if events and events[-1][:2] == ("drop", i - 1) else 0.0          # (one fall, over some samples)
                events.append(("drop", i, was + last - below[0], below[1]))
                if abs(below[0] - (road_z[i] if np.isfinite(road_z[i]) else last)) >= LOST_M:
                    lost, last, said = last, None, True     # (what it would meet down there is no fault of the road)
                    continue
                got = below
            elif face is None:
                gone += 1
                if gone == need:
                    events.append(("hole", i - need + 1, HOLE_M, None))
                if gone >= need:                        # (the road goes on where a surface is again)
                    lost, last = last, None
                continue
            else:                                       # (no floor, but one that begins higher up: its edge)
                events.append(("blocked", i, face, next(o for a, o in reversed(hits[i]) if a > last)))
                lost, last = last, None
                continue
        gone = 0
        z[i], obj[i] = got
        last = z[i]
    return z, obj, events


def _runs(there):
    """(first, one past the last) of each stretch of trues."""
    edge = np.diff(np.r_[False, there, False].astype(int))
    return zip(np.nonzero(edge == 1)[0], np.nonzero(edge == -1)[0])


def _filled(z, ok):
    """z with its gaps bridged; not past its ends, nor where the world is not judged: nobody knows the road there."""
    k = np.nonzero(np.isfinite(z))[0]
    return np.where(ok, np.interp(np.arange(len(z)), k, z[k], np.nan, np.nan), np.nan) if len(k) else z


def _room(z, v):
    """The lowest height the body's underside passes over each sample at, and the highest its roof does, z being the
    road under its axles (one no steeper than the vehicle climbs)."""
    n = len(z)
    low, high = np.full(n, np.inf), np.full(n, -np.inf)
    wb = int(round(v.wheelbase / DS))
    for u in range(-int(v.rear / DS), wb + int(v.front / DS) + 1, 2):
        rear = np.arange(n) - u
        ok = (rear >= 0) & (rear + wb < n)
        a, b = z[rear[ok]], z[rear[ok] + wb]
        at = np.where(np.abs(b - a) <= v.grade * v.wheelbase, a + (b - a) * u / wb, np.nan)     # (else: an axle up a wall)
        low[ok], high[ok] = np.fmin(low[ok], at), np.fmax(high[ok], at)         # (an axle on no known road: left out)
    none = ~np.isfinite(low)
    low[none], high[none] = z[none], z[none]
    return low + v.clearance, high + v.height


ZERO = {"driven_km": 0.0, "not_there_km": 0.0, "tunnel_km": 0.0, "tunnel_without_floor_km": 0.0}


class Run:
    """One vehicle down every lane."""

    def __init__(self, sc, graph, v, near=None, both=False):
        self.sc, self.v, self.events = sc, v, []
        self.every, self.not_sent = lanes(sc, graph, v, both)       # (those too that are not judged)
        self.lanes = self.every
        self.length = dict(ZERO)
        if self.lanes:
            x, y, ok = (np.concatenate([ln[k] for ln in self.lanes]) for k in ("x", "y", "ok"))
            known, away = (ok & k for k in _judged(sc, x, y))
            ok = ok & (np.hypot(x - near[0], y - near[1]) <= near[2] if near else True)
            there, away = known & ok, away & ok
            once = np.concatenate([np.full(len(ln["x"]), not ln["back"]) for ln in self.lanes])
            self.length = {**ZERO, "driven_km": (there & once).sum() * DS / 1000, "not_there_km": (ok & ~there & once).sum() * DS / 1000}
            at = np.r_[0, np.cumsum([len(ln["x"]) for ln in self.lanes])]
            for ln, a, b in zip(self.lanes, at[:-1], at[1:]):
                ln["ok"], ln["away"], ln["known"] = there[a:b], away[a:b], known[a:b]
            self.lanes = [ln for ln in self.lanes if ln["ok"].sum() * DS >= 2.0]
        if self.lanes:
            self._wheels()
            bore = [(ln["bore"] & ln["ok"], ln["floor"]) for ln in self.lanes if not ln["back"]]
            self.length["tunnel_km"] = float(sum((b & z).sum() for b, z in bore)) * DS / 1000
            self.length["tunnel_without_floor_km"] = float(sum((b & ~z).sum() for b, z in bore)) * DS / 1000
            self._motion()
            self._body()

    def add(self, kind, lane, i, value, **more):
        ln = self.lanes[lane]
        e = ln["edge"][ln["which"][i]]
        if kind != "hole" and ln["hill"][i]:
            return
        z, there = ln["graph_z"][i], np.nonzero(np.isfinite(ln["mid"]))[0]
        if not np.isfinite(z) and len(there):           # (in a tunnel: the floor's height, for _places)
            z = ln["mid"][there[np.argmin(np.abs(there - i))]]
        self.events.append({"kind": kind, "vehicle": self.v.name, "x": float(ln["x"][i]), "y": float(ln["y"][i]),
                            "z": z, "value": float(value), "heading": math.degrees(math.atan2(ln["tx"][i], ln["ty"][i])) % 360,
                            "road": f"{e[0]}-{e[1]}", "drivability": e[6], "lane": ln, "i": int(i), **more})

    def _wheels(self):
        half = self.v.track / 2
        x = np.concatenate([ln["x"] - s * ln["ty"] * half for ln in self.lanes for s in (1, -1)])
        y = np.concatenate([ln["y"] + s * ln["tx"] * half for ln in self.lanes for s in (1, -1)])
        self.solid = Solid(self.sc, x, y)
        pt, z, obj, up = self.solid.over(x, y)
        wide = np.ones(2 * int(FLOOR_GAP_M / DS) + 1, bool)
        bored = np.concatenate([np.convolve(ln["bore"], wide)[len(wide) // 2:][:len(ln["bore"])] > 0 for ln in self.lanes for _ in (0, 1)])
        faces = collections.defaultdict(list)           # in the tunnels: every face, those that look down too
        k = np.nonzero(bored[pt])[0]
        for p, *face in zip(pt[k].tolist(), z[k].tolist(), obj[k].tolist(), up[k].tolist()):
            faces[p].append(face)
        pt, z, obj = pt[up], z[up], obj[up]
        order = np.lexsort((-z, pt))
        pt, pairs = pt[order], list(zip(z[order].tolist(), obj[order].tolist()))
        at = np.searchsorted(pt, np.arange(len(x) + 1)).tolist()
        k = 0
        kinds = {o.id: o.kind for o in self.sc.objs}
        floors = frozenset(i for i, name in enumerate(self.solid.names) if kinds.get(name) == "tunnel")
        built = floors | {i for i, name in enumerate(self.solid.names) if name.rpartition(":")[2].startswith("deck")}
        for n, ln in enumerate(self.lanes):
            m = len(ln["x"])
            hits = [[pairs[at[k + s * m + i]:at[k + s * m + i + 1]] for i in range(m)] for s in (0, 1)]
            ln["told_z"], ln["floor_z"] = ln["graph_z"], np.full(m, np.nan)
            if ln["bore"].any():
                both = [faces.get(k + i, []) + faces.get(k + m + i, []) for i in range(m)]
                ln["floor_z"] = bore_floor(ln["bore"], ln["known"], both, built, built - floors, ln["graph_z"])
                ln["graph_z"] = portal_heights(ln["bore"], ln["floor_z"], ln["graph_z"])
            k += 2 * m
            judged = self._to_the_edge(ln, hits, built)
            short = 0.0 if ln["back"] else float((ln["ok"] & ~judged).sum()) * DS / 1000
            self.length["driven_km"], self.length["not_there_km"] = self.length["driven_km"] - short, self.length["not_there_km"] + short
            ln["ok"] = judged
            ln["z"], ln["obj"], found = zip(*(follow(h, ln["graph_z"], ln["ok"], built, ln["floor_z"], ln["told_z"]) for h in hits))
            a, b = ln["z"]
            moved = set()
            for i in np.nonzero(np.abs(a - b) > FLOORS_M)[0]:       # on two floors: both on the one that is under both
                both = [(z, w) for w in (0, 1) for z in (ln["z"][w][i],) if any(abs(z - q) <= REACH_M for q, _ in hits[1 - w][i])]
                if both:
                    g = ln["graph_z"][i]
                    z, w = min(both, key=lambda e: abs(e[0] - g)) if np.isfinite(g) else both[0]
                    ln["z"][1 - w][i], ln["obj"][1 - w][i] = min(hits[1 - w][i], key=lambda e: abs(e[0] - z))
                    moved.add((1 - w, i))
            ln["mid"] = np.where(np.isfinite(a) & np.isfinite(b), (a + b) / 2, np.fmax(a, b))       # (one wheel over an edge)
            # in a tunnel: on a shape of one, or under it. The ground for long, or a sidewalk on it, is the hill it is not built
            # in, and nothing but its beginning and its end is judged
            ln["floor"] = np.isfinite(ln["mid"])
            bare = np.array([b and not any(o in built for w in (0, 1) for q, o in hits[w][i] if not q < ln["z"][w][i])
                             for i, b in enumerate(ln["bore"] & ln["floor"])], bool)
            ln["hill"], ramps, edge = np.zeros(m, bool), np.zeros(m, bool), int(1.0 / DS)
            for i, j in _runs(bare):
                # (ground that runs level onto a floor is the tunnel's own open ramp)
                ramp = any(ln["bore"][q] and ln["floor"][q] and not bare[q] and abs(ln["mid"][q] - ln["mid"][e]) < REACH_M
                           for e, near in ((i, range(max(i - 4, 0), i)), (j - 1, range(j, min(j + 4, m)))) for q in near)
                ramps[i:j] = ramp
                if (j - i) * DS > LEAD_M and not ramp:
                    ln["floor"][i:j] = False
                    ln["hill"][i + edge:j - edge] = True
            for a, b in _runs(ln["bore"]):      # over the tunnel's own floor, however short: the hill
                known = a + np.nonzero(np.isfinite(ln["floor_z"][a:b]))[0]
                if len(known):                  # (before its roof begins, a bank can lie on the ramp)
                    i = np.arange(a, b)
                    high = np.where((i > known[0]) & (i < known[-1]), ROOM_M, np.where(ramps[a:b], np.inf, 2 * ROOM_M))
                    over = i[bare[a:b] & (ln["mid"][a:b] - np.interp(i, known, ln["floor_z"][known]) > high)]
                    ln["floor"][over], ln["hill"][over] = False, True
            ln["seat"] = np.zeros(m, bool)
            for w, events in enumerate(found):
                other = ln["z"][1 - w]
                for kind, i, value, onto in events:
                    if kind == "seat":
                        ln["seat"][i] = True
                        continue
                    if (w, i) in moved or (w, i - 1) in moved:          # (of the floor it is not on)
                        continue
                    more = {} if onto is None else {"on": self.solid.names[onto]}
                    if kind == "graph" and abs(other[i] - ln["graph_z"][i]) < LOST_M:       # (a deck under one wheel only)
                        value = other[i] - ln["graph_z"][i] - value
                        kind = "drop" if value > 0 else "blocked"       # (or a bank)
                    if kind == "graph":
                        more["surface_minus_graph_m"] = round(float(value), 2)
                    self.add(kind, n, i, abs(value), **more)
        self._drawn_only()

    def _to_the_edge(self, ln, hits, built):
        """Which samples to judge: not a stretch with no road at the graph's height that goes on to where the world is not
        there yet. What is over the edge of two tiles, a bridge say, belongs to the one that has not come."""
        ok = ln["ok"].copy()
        for a, b in _runs(ln["ok"]):
            for k, step, more in ((a, 1, a > 0 and ln["away"][a - 1]), (b - 1, -1, b < len(ok) and ln["away"][b])):
                j = cut = k                             # (cut: up to there no road is anywhere near)
                while more and a <= j < b and abs(j - k) * DS < BRIDGE_M and np.isfinite(ln["graph_z"][j]):
                    there = [(h - ln["graph_z"][j], o) for w in hits for h, o in w[j]]
                    if any(abs(h) < OFF_GRAPH_M or o == 0 and h > 0 for h, o in there):
                        if any(abs(h) < OFF_GRAPH_M and o in built for h, o in there):
                            cut = j                     # (the deck begins here: it was missing low over the ground too)
                        break
                    if cut == j and not any(abs(h) < LOST_M for h, _ in there):
                        cut += step
                    j += step
                ok[np.arange(k, cut, step)] = False
        return ok

    def _drawn_only(self):
        """The road as it is drawn, over the wheels and with nothing solid at it: a bridge one sees and falls through, where
        the way down is gentle enough for the wheels to follow."""
        there = {o.id for o in solids(self.sc)}
        drawn = [o for o in self.sc.objs if o.id.startswith(("roads:", "skin:")) and o.what in scenemod.DRAWN_ROADS + ("deck",) and o.id not in there]
        x, y, mid, g, told = (np.concatenate([ln[k] for ln in self.lanes]) for k in ("x", "y", "mid", "graph_z", "told_z"))
        some = np.nonzero((np.abs(mid - g) > FLOORS_M) | (np.abs(mid - told) > FLOORS_M))[0]
        if not drawn or not len(some):
            return
        pt, z, _, up = Solid(self.sc, x[some], y[some], drawn).over(x[some], y[some])
        i = some[pt]
        k = np.nonzero(up & (np.fmin(np.abs(z - g[i]), np.abs(z - told[i])) < OFF_GRAPH_M) & (z - mid[i] > FLOORS_M))[0]
        if not len(k):
            return
        seen = np.full(len(x), np.nan)
        seen[i[k]] = z[k]
        at = np.nonzero(np.isfinite(seen))[0]
        pt, z, _, _ = self.solid.over(x[at], y[at])
        seen[at[pt[np.abs(z - seen[at[pt]]) < AT_GRAPH_M]]] = np.nan
        a = 0
        for n, ln in enumerate(self.lanes):
            b = a + len(ln["x"])
            for i, j in _runs(np.isfinite(seen[a:b])):
                if (j - i) * DS >= DRAWN_M:
                    self.add("hole", n, i, HOLE_M, long=(j - i) * DS)
            a = b

    def _motion(self):
        v, wb, c = self.v, int(round(self.v.wheelbase / DS)), int(LIFT_M / DS)
        for n, ln in enumerate(self.lanes):
            rough = np.where(np.array([e[6] for e in ln["edge"]])[ln["which"]] < TRACK, 2.0, 1.0)
            seats = np.r_[0, np.cumsum(ln["seat"])]

            def seated(k):                      # for each sample: is a wheel put back on the road in the k after it
                return seats[k + 1:] > seats[1:-k]
            for z, o in zip(ln["z"], ln["obj"]):
                h = int(STEP_M / DS)
                jump = np.abs(z[:-2 * h] - 2 * z[h:-h] + z[2 * h:])
                for i in np.nonzero((jump > v.step * rough[h:-h]) & ~seated(2 * h))[0]:
                    on = sorted({self.solid.names[k] for k in o[i:i + 2 * h + 1]})
                    self.add("step", n, i + h, jump[i], on=" / ".join(on))
            mid = ln["mid"]
            if len(mid) > wb:
                g = np.abs(mid[wb:] - mid[:-wb]) / v.wheelbase
                for i in np.nonzero((g > v.grade) & ~seated(wb))[0]:
                    self.add("grade", n, i + wb // 2, g[i])
            lean = np.abs(ln["z"][0] - ln["z"][1]) / v.track
            for i in np.nonzero(lean > v.lean * rough)[0]:
                self.add("lean", n, i, lean[i])
            if len(mid) > 2 * c:
                g = ln["speed"][c:-c] ** 2 * -(mid[:-2 * c] - 2 * mid[c:-c] + mid[2 * c:]) / LIFT_M ** 2 / G
                for i in np.nonzero((g > LIFT_G) & ~seated(2 * c))[0]:
                    self.add("crest", n, i + c, g[i], speed_kmh=round(float(ln["speed"][i + c]) * 3.6))
            off = np.where(ln["node"], mid - ln["told_z"], 0.0)
            for i in np.nonzero(np.abs(off) > OFF_GRAPH_M)[0]:
                self.add("graph", n, i, abs(off[i]), surface_minus_graph_m=round(float(off[i]), 2))

    def _body(self):
        """What is solid where the body goes: the surfaces over the lane and the faces of what stands in it."""
        v, reach = self.v, self.v.width / 2
        rows = []
        for n, ln in enumerate(self.lanes):
            if not np.isfinite(ln["mid"]).any():
                continue
            mid = _filled(ln["mid"], ln["ok"])
            low, high = _room(mid, v)
            lean = np.nan_to_num((ln["z"][0] - ln["z"][1]) / v.track)
            k = np.nonzero(np.isfinite(ln["mid"]))[0]
            k = k[k % BODY == 0]
            rows.append(np.stack([np.full(len(k), n), k, ln["x"][k], ln["y"][k], ln["tx"][k], ln["ty"][k], low[k], high[k],
                                  mid[k], lean[k]], 1))
        if not sum(map(len, rows)):
            return
        r = np.concatenate(rows)
        side = np.linspace(-reach + 0.05, reach - 0.05, int(v.width / 0.4) + 1)
        x = (r[:, 2, None] - side * r[:, 5, None]).ravel()
        y = (r[:, 3, None] + side * r[:, 4, None]).ravel()
        pt, z, obj, _ = self.solid.over(x, y)
        self._hits(r, pt // len(side), side[pt % len(side)], z, obj)
        # the walls, and what was placed there: first only what lies on squares of half a metre some body goes over, then
        # each point against the lane samples of its 2 m square and that one's neighbours
        fine, cell = 0.5, 2.0
        x0, y0 = math.floor(x.min() / cell) * cell - 2 * cell, math.floor(y.min() / cell) * cell - 2 * cell
        fw, fh = int((x.max() - x0) / fine) + 10, int((y.max() - y0) / fine) + 10
        swept = np.zeros((fh, fw), bool)
        fx, fy = ((x - x0) / fine).astype(int), ((y - y0) / fine).astype(int)
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                swept[fy + j, fx + i] = True
        total = np.pad(np.cumsum(np.cumsum(swept, 0, dtype=np.int64), 1), ((1, 0), (1, 0)))

        def near(ax, ay, bx, by):
            i0, i1 = (np.clip(np.floor((q - x0) / fine), 0, fw - 1).astype(int) for q in (ax, bx))
            j0, j1 = (np.clip(np.floor((q - y0) / fine), 0, fh - 1).astype(int) for q in (ay, by))
            return total[j1 + 1, i1 + 1] - total[j0, i1 + 1] - total[j1 + 1, i0] + total[j0, i0] > 0
        w = int(fw * fine / cell) + 2
        ids = ((r[:, 3] - y0) / cell).astype(int) * w + ((r[:, 2] - x0) / cell).astype(int)
        order = np.argsort(ids, kind="stable")
        ids = ids[order]

        def meet(p):
            on = np.nonzero((p[:, 0] >= x0) & (p[:, 1] >= y0) & (p[:, 0] < x0 + fw * fine) & (p[:, 1] < y0 + fh * fine))[0]
            on = on[swept[((p[on, 1] - y0) / fine).astype(int), ((p[on, 0] - x0) / fine).astype(int)]]
            at = ((p[on, 1] - y0) / cell).astype(int) * w + ((p[on, 0] - x0) / cell).astype(int)
            for step in (dj * w + di for di in (-1, 0, 1) for dj in (-1, 0, 1)):
                a, b = np.searchsorted(ids, at + step, "left"), np.searchsorted(ids, at + step, "right")
                for lo in range(0, len(on), 100_000):
                    q, s, m = on[lo:lo + 100_000], a[lo:lo + 100_000], (b - a)[lo:lo + 100_000]
                    q = np.repeat(q, m)
                    k = order[np.repeat(s - np.r_[0, np.cumsum(m)[:-1]], m) + np.arange(int(m.sum()))]
                    dx, dy = p[q, 0] - r[k, 2], p[q, 1] - r[k, 3]
                    along, across = dx * r[k, 4] + dy * r[k, 5], dy * r[k, 4] - dx * r[k, 5]
                    in_it = (np.abs(along) <= DS * BODY / 2) & (np.abs(across) < reach)
                    yield q[in_it], k[in_it], across[in_it]
        for p, obj in self.solid.walls(near):
            for q, k, across in meet(p):
                self._hits(r, k, across, p[q, 2], np.full(len(q), obj))
        for rows_ in self.sc.rows:
            self._items(rows_, r, near, meet)

    def _hits(self, r, k, across, z, obj):
        """Points (k: their lane sample, `across` it, at height z) against the room the body needs there. Heights are
        over the line the wheels stand on as the body gets there (not over the point's own ground: a bank is as high as
        it looks from its foot)."""
        lean = r[k, 9] * across
        into = z - lean - r[k, 6]
        for j in np.nonzero((into > TOUCH_M) & (z - lean < r[k, 7]))[0]:
            over = into[j] + self.v.clearance
            own = abs(z[j] - lean[j] - r[k[j], 8]) < 0.05       # (the road it drives on: a hump, till it is a bank)
            kind = "scrape" if over < (HUMP_M if own else LOW_M) else "blocked" if over < 2.5 else "low"
            self.add(kind, int(r[k[j], 0]), int(r[k[j], 1]), into[j] if kind == "scrape" else over, on=self.solid.names[obj[j]])

    def _items(self, rows, r, near, meet):
        names = [rows.groups[g] if 0 <= g < len(rows.groups) else "?" for g in rows.group]
        keep = np.array([n not in NO_COLLIDE for n in names], bool)
        p, own = rows.world(self.sc), np.arange(len(names))
        if rows.kind == "barrier" and len(p):           # (they lie 3 m along an axis of theirs, as raster.draw_rows has them)
            axes = rows.axes(self.sc)
            along = np.where([[n.startswith("jersey")] for n in names], axes[:, :, 1], axes[:, :, 0])
            along[[n.startswith("se_") or n == "kantstolpe" for n in names]] = 0.0
            t = np.linspace(-1.5, 1.5, 7)
            p, own, keep = (p[:, None] + along[:, None] * t[:, None]).reshape(-1, 3), np.repeat(own, len(t)), np.repeat(keep, len(t))
        keep &= near(p[:, 0], p[:, 1], p[:, 0], p[:, 1]) if len(p) else keep
        keep = np.nonzero(keep)[0]
        if not len(keep):
            return
        for q, k, _ in meet(p[keep]):
            j = keep[q]
            foot, top = p[j, 2] - r[k, 8], p[j, 2] + rows.height[own[j]] - r[k, 8]
            for n in np.nonzero((foot < r[k, 7] - r[k, 8]) & (top > r[k, 6] - r[k, 8]))[0]:
                self.add("item", int(r[k[n], 0]), int(r[k[n], 1]), top[n], on=f"{rows.id} row {own[j[n]]} ({names[own[j[n]]]})")


# --- the findings ---------------------------------------------------------------------------------------------------------
VALUE = {"drop": "drop_m", "scrape": "into_m", "step": "step_m", "grade": "slope", "lean": "slope", "crest": "g"}     # (else: height_m)


def _places(events):
    """{kind: [event]}: events at one place made one, errors before warnings, then of its gravest kind (TITLES' order) and the
    worst of that, major roads first; it says which vehicles met it, how many samples of their lanes did, and what else was
    found there. A bridge and the road under it are two places."""
    out, taken = {}, collections.defaultdict(list)

    def near(e):
        i, j = int(e["x"] // APART_M), int(e["y"] // APART_M)
        return next((p for di in (-1, 0, 1) for dj in (-1, 0, 1) for p in taken.get((i + di, j + dj), ())
                     if math.hypot(p["x"] - e["x"], p["y"] - e["y"]) < APART_M and not abs(p["z"] - e["z"]) > LOST_M), None)
    for grave, kind in [(g, k) for g in (True, False) for k in TITLES]:
        worst = (lambda e: e["value"]) if kind == "low" else (lambda e: -e["value"])
        for e in sorted((e for e in events.get(kind, ()) if (kind in ERRORS and e["drivability"] >= MAJOR) == grave),
                        key=lambda e: (e["drivability"] < MAJOR, worst(e), e["x"], e["y"])):
            p = near(e)
            if p is None:
                p = {**e, "vehicles": set(), "samples": set(), "also": {}}
                out.setdefault(kind, []).append(p)
                taken[int(e["x"] // APART_M), int(e["y"] // APART_M)].append(p)
            if p["kind"] == kind:
                p["vehicles"].add(e["vehicle"])
                p["samples"].add((e["vehicle"], id(e["lane"]), e["i"]))
                if (e.get("on"), e["road"]) == (p.get("on"), p["road"]):
                    p["least"] = min(p.get("least", e["value"]), e["value"])
            else:                                       # (the worst value of each other kind)
                p["also"][kind] = (min if kind == "low" else max)(p["also"].get(kind, e["value"]), e["value"])
    return out


def _camera(sc, p):
    """A camera spec: the place as seen from the lane, VIEW_M before it and 2 m over the road (a bridge's deck or a tunnel's
    floor, where a view from over the ground there would show neither)."""
    ln, i = p["lane"], p["i"]
    road = np.nonzero(np.isfinite(ln["mid"]))[0]
    if not len(road):
        return checks._where(sc, p["x"], p["y"])["camera"]
    a = road[np.argmin(np.abs(road - (i - VIEW_M / DS)))]
    z = float(ln["mid"][road[np.argmin(np.abs(road - i))]])
    x, y, eye = float(ln["x"][a]), float(ln["y"][a]), float(ln["mid"][a]) + 2.0
    dx, dy = p["x"] - x, p["y"] - y
    d = math.hypot(dx, dy)
    heading = math.degrees(math.atan2(dx, dy)) % 360 if a < i and d > 1 else p["heading"]
    g = float(sc.ground(x, y)[0])
    lat, lon = sc.latlon_of(x, y)
    return (f"eye:{lat:.6f},{lon:.6f},{eye - (g if math.isfinite(g) else float(sc.ground_z or 0.0)):.1f},{heading:.0f},"
            f"{min(max(math.degrees(math.atan2(z + 0.5 - eye, max(d, 5.0))), -20), 10):.0f}")


def world(cap, t=None):
    """(the scene, the road graph with its tunnels) of a capture, if there is something to drive on."""
    sc = scenemod.Scene(cap, t)
    if sc.origin is None:
        raise SystemExit(f"no world yet at {sc.t:.1f} s of the capture: no anchor was committed")
    graph = graph_of(sc)
    if graph is not None:
        graph = with_tunnels(graph)
    if graph is None or not graph.get("edges"):
        raise SystemExit("no AI road graph for this origin in the capture" + (
            ": it had not come yet" if graph is None else ": it has no roads"))
    if sc.block is None or sc.block.z is None or sc.block.src != sc.origin:
        raise SystemExit("no terrain block to drive on")
    return sc, graph


def drives(sc, graph, vehicles=("car", "truck"), near=None, both=False):
    """([the Run of each vehicle], {vehicle: what it drove}, notes). near: (lat, lon, metres) to stay within; both: down every
    road from either end (counted once)."""
    if near:
        near = (*sc.world_of(near[0], near[1]), near[2])
    out, runs, notes = {}, [], []
    for name in vehicles:
        r = Run(sc, graph, VEHICLES[name], near, both)
        out[name] = {k: round(d, 2) for k, d in r.length.items()}
        out[name]["not_sent_km"] = round(r.not_sent / 1000, 2)
        r.solid = None                      # (large, and done with)
        runs.append(r)
    if not sc.block.graded:
        notes.append("the terrain block is the first one, not yet shaped for the roads: steps and grades are the raw ground's")
    if not sc.cap.meta.get("settled") or checks._still_loading(sc.cap, sc) is not None:
        notes.append("the world had not finished loading: a missing floor or deck may only have been on its way")
    if not judged(out):
        notes.append("NOTHING WAS JUDGED: no lane of the AI's roads here is on the terrain block, has its road tile and takes this vehicle")
    return runs, out, notes


def run(cap, t=None, vehicles=("car", "truck"), near=None):
    """{"vehicles": {name: what it drove}, "findings": [as checks.finding]}."""
    sc, graph = world(cap, t)
    runs, out, notes = drives(sc, graph, vehicles, near)
    events, found = collections.defaultdict(list), []
    for r in runs:
        for e in r.events:
            events[e["kind"]].append(e)
    for kind, places in _places(events).items():
        ex = []
        for p in places:
            e = {**checks._where(sc, p["x"], p["y"]), "camera": _camera(sc, p), "vehicle": ", ".join(sorted(p["vehicles"]))}
            if kind not in ("hole", "graph"):
                e[VALUE.get(kind, "height_m")] = round(p["value"], 2)
            if kind == "blocked":
                e["from_m"] = round(p["least"], 2)          # (over the wheels: a deck's or a roof's is the headroom)
            e.update({k: p[k] for k in ("on", "speed_kmh", "surface_minus_graph_m") if k in p})
            e.update(heading=round(p["heading"]), road=p["road"], drivability=p["drivability"], samples=len(p["samples"]))
            if p["also"]:
                e["also"] = ", ".join(p["also"])
            ex.append(e)
        who = " or ".join(sorted(set().union(*(p["vehicles"] for p in places))))
        grave = kind in ERRORS and places[0]["drivability"] >= MAJOR
        f = checks.finding(kind, "error" if grave else "warning", TITLES[kind].format(v=who, reach=REACH_M), len(places), ex,
                           HINTS.get(kind, ""))
        found.append({**f, "examples": ex})         # (all of them, for --json; the text shows the first few)
    return {"at_s": round(sc.t, 2), "vehicles": out, "notes": notes,
            "findings": sorted(found, key=lambda f: checks.ORDER[f["severity"]])}


def judged(out):
    """Did any vehicle drive anywhere?"""
    return any(v["driven_km"] for v in out.values())


def text(r):
    lines = [f"{name}: {v['driven_km']} km of lanes driven; {v['not_there_km']} km not judged (outside the terrain block, or no road "
             f"tile there yet)" + (f"; not sent down {v['not_sent_km']} km of road, too narrow or too minor" if v["not_sent_km"] else "")
             + (f"; {v['tunnel_km']} km in tunnels" if v["tunnel_km"] else "")
             + (f"; no floor found for {v['tunnel_without_floor_km']} km of tunnel" if v["tunnel_without_floor_km"] else "")
             for name, v in r["vehicles"].items()]
    return "\n".join(lines + [f"note: {n}" for n in r["notes"]] + [checks.text(r["findings"])])
