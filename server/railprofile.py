"""The rail beds' heights as one surface over the anchor, the same for every tile and every grading cell (plan 035).

railways.profile lays a bed along the lines inside ONE window (a tile's, a grading cell's): a bridge deck or a road tunnel
just outside the window's edge changes the bed inside it (the deck's ramp climbs 2 % for hundreds of metres), so two
tiles drew one rail at two heights, a step of 0.85 m at a seam in Kyiv (railcheck.py), and the grader's plan, laid with
60 m of reach, differed from the mesh, laid with 200 m.

Here the beds are laid at the nodes of a lattice (a tile corner each), every node with a window much wider than the
reach of what shapes a bed: its own profile, a pure function of (anchor, node). A point's bed is the nodes' beds around
it (the four corners of its lattice cell) weighted bilinearly, so it is the same whichever tile or cell asks, and
continuous across every seam by construction (the weights are). The elevation is the grader's (plan_store.elev): the mesh reads it
in its own frame (the ENU heights, railways.point_ground), the grader as the DEM's heights, each with its own lattice (a
frame's), so the mesh's bed is the bed the ground is graded to to within the nodes' blending. Pure given its inputs; BNE_RAIL_PROFILE=off keeps the per-window beds."""
import hashlib
import math
import os
import struct
import threading
from collections import OrderedDict

import numpy as np

import dnp
import fast
import railways
import revisit
import roads

ENABLED = os.environ.get("BNE_RAIL_PROFILE", "on") not in ("off", "0", "false")
SMOOTH_ON = os.environ.get("BNE_RAIL_SMOOTH", "on") not in ("off", "0", "false")
NODE_M = roads.TILE                 # m between the nodes (a tile corner each)
MARGIN_M = 350.0                    # m of line taken round a node's support (+-NODE_M) for its profile
SMOOTH_STEPS = 25                   # steps (STEP_M each) either side the ground beds are averaged over, twice more
MAX_CUT_M = 3.0                     # m the long smoothing moves a bed at most (cuttings and embankments stay modest)
PIN_M = 30.0                        # m from a part's end the bed is left as railways.profile made it (a joint, a deck)
JOIN_ON = os.environ.get("BNE_RAIL_SWITCH_FIX", "on") not in ("off", "0", "false")
JOIN_M = 2.0                        # m: a ground part's end this near another part's line (not near its ends) is a switch
JOIN_INTERIOR_M = 3.0               # m: ... farther than this from the other part's own ends (that is a joint: profile's)
JOIN_REACH_M = 60.0                 # m along the part the bed is brought to the other's (to nothing, smoothly)
NODE_MEMO_POINTS = 3_000_000        # points kept in the nodes (~16 bytes a point: _node's arrays), least recently used
                                    # let go. A node is pure in (anchor, node) since its ground is the DEM's (the deck
                                    # ground order-free: grading._deck_ground), so the number kept no longer changes a
                                    # bed. 48 nodes were fewer than one tile asks (a whole viaduct's nodes): Berlin-Mitte,
                                    # 25 tiles: 290 nodes made 3579 times, ~3 of a tile's ~5 s. Only a node made on a
                                    # complete read is kept (_node: a short DEM's node would outlive its build's rebuild)
_NODES = OrderedDict()              # (anchor key, ix, iy) -> ({(fid, kind): group}, earthfast.RailNode | None)
_NODES_LOCK = threading.Lock()      # (road tiles are built on several threads)
_NODES_PTS = [0]
_EMPTY = ({}, None)                 # (a node with no lines)
# earthfast.rail_join_beds answers kept by the exact bytes of every argument (_join_flat): the kernel is pure (no state,
# thread, file or environment read: native/earthfast/src/railbeds.rs), so a kept answer is the bytes a call returns. A
# node that read short is never kept (_node) and is made again at every ask, with the same inputs each time until an
# input lands: 2069 of 2128 makes at Sunnyside Yard, the join 25.7 of a cell's 103 make CPU-s (tq265). The reads, the
# faults and the profile above the join are made as before; only the join's own CPU is saved. BNGE_RAIL_JOIN_MEMO=off:
# every join computed (the same bytes).
JOIN_MEMO_ON = os.environ.get("BNGE_RAIL_JOIN_MEMO", "on") not in ("off", "0", "false")
JOIN_MEMO_BYTES = 32 << 20          # bytes of kept answers (8 a point), least recently used let go
_JOINS = OrderedDict()              # blake2b-256 of the arguments -> the answer (read-only float64 array)
_JOINS_LOCK = threading.Lock()
_JOINS_BYTES = [0]


def _cm(xy):
    """(n, 2) int64: each point of xy in whole centimetres. The points lie every STEP_M from their part's start whatever
    the window (railways.parts), so the same point has the same key (fid, kind, x cm, y cm) in every node's window."""
    return np.round(np.asarray(xy, np.float64).reshape(-1, 2) * 100.0).astype(np.int64)


def smooth(xy, zb):
    """A ground part's bed (railways.profile's: ground heights averaged over 20 m) averaged again over SMOOTH_STEPS either
    side, twice: a railway rides no bump of the DEM (a main line's vertical curves are kilometres long). It moves the bed
    by MAX_CUT_M at most, and not at all at the part's ends (PIN_M: a joint with another part, a deck's ramp). A part of
    fewer than 8 points as it is. (earthfast.rail_bed_smooth)"""
    zb = np.asarray(zb, np.float64).ravel()
    xy = np.asarray(xy, np.float64).reshape(-1, 2)
    return _smooth_flat(xy, np.array([0, len(zb)], np.int64), zb, np.ones(1, bool))


def _flat(rails):
    """(xy (n, 2), off (parts + 1,)) of the parts of rails [(fid, class, kind, xy)] end to end, for the kernels."""
    xys = [np.asarray(r[3], np.float64).reshape(-1, 2) for r in rails]
    off = np.r_[0, np.cumsum([len(x) for x in xys], dtype=np.int64)].astype(np.int64)
    return (np.ascontiguousarray(np.vstack(xys)) if xys else np.zeros((0, 2))), off


def _smooth_flat(xy, off, z, which):
    fast.require(209, "rail_bed_smooth")
    return fast._ef.rail_bed_smooth(np.ascontiguousarray(xy, np.float64), np.ascontiguousarray(off, np.int64),
                                    np.ascontiguousarray(z, np.float64), np.ascontiguousarray(which, bool),
                                    SMOOTH_STEPS, MAX_CUT_M, PIN_M)


def _join_flat(rails, xy, off, z, inside):
    """join_beds of the beds z (end to end, as _flat's xy / off) of rails: the beds end to end (a new array each
    call)."""
    fast.require(209, "rail_join_beds")
    ids = {}
    group = np.array([ids.setdefault(r[0], len(ids)) for r in rails], np.int64)
    elig = np.array([k == "ground" and c != "tram" for _f, c, k, _xy in rails], bool)
    box = tuple(float(v) for v in inside) if inside is not None else (math.nan,) * 4
    z = np.ascontiguousarray(z, np.float64)
    args = (xy, off, z, group, elig, box, JOIN_M, JOIN_INTERIOR_M, JOIN_REACH_M)
    if not JOIN_MEMO_ON:
        return fast._ef.rail_join_beds(*args)
    mk = _join_key(*args)
    with _JOINS_LOCK:
        got = _JOINS.get(mk)
        if got is not None:
            _JOINS.move_to_end(mk)
    if got is not None:
        return got.copy()
    out = fast._ef.rail_join_beds(*args)
    kept = np.array(out, np.float64, copy=True)
    kept.flags.writeable = False
    with _JOINS_LOCK:
        if mk not in _JOINS and kept.nbytes <= JOIN_MEMO_BYTES:
            _JOINS[mk] = kept
            _JOINS_BYTES[0] += kept.nbytes
            while _JOINS_BYTES[0] > JOIN_MEMO_BYTES and _JOINS:
                _JOINS_BYTES[0] -= _JOINS.popitem(last=False)[1].nbytes
    return out


def _join_key(xy, off, z, group, elig, box, join_m, interior_m, reach_m):
    """_join_flat's memo key: every argument of rail_join_beds, each array as its dtype, shape and C-order bytes, the
    floats as their IEEE bytes (a NaN box, -0.0 kept apart from 0.0)."""
    h = hashlib.blake2b(digest_size=32)
    for a in (xy, off, z, group, elig):
        a = np.asarray(a)
        h.update(repr((a.dtype.str, a.shape)).encode())
        h.update(a.tobytes())
    h.update(struct.pack("<7d", *box, join_m, interior_m, reach_m))
    return h.digest()


def join_beds(rails, zbs, inside=None):
    """zbs (the ground parts' beds, one array per part of rails [(fid, class, kind, xy)]) with each part's end that lies on
    another part's line (a switch: a siding, a crossover's end; JOIN_M from it, JOIN_INTERIOR_M from its ends) brought
    to that part's bed there: the difference run out along the part over JOIN_REACH_M (a part tied at both ends over its
    whole length, a smooth blend of the two). railways.profile and smooth lay a short part's bed from its own ground, 0.45 m
    over and 0.58 m under the main lines a crossover joins at Kalynivka, a step across the rails (plan 040). inside:
    (x0, y0, x1, y1) the window; an end outside it is a clipped one, left alone. A crossover tied at both ends and no
    longer than twice JOIN_REACH_M is a straight grade between the two beds it joins (its own ground's bumps between them
    were 0.3 m over the lines). Pure (earthfast.rail_join_beds)."""
    if not JOIN_ON:
        return zbs
    zs = [np.asarray(z, np.float64).ravel() for z in zbs]
    if not zs:
        return []
    xy, off = _flat(rails)
    if len(zs) != len(rails) or any(len(z) != int(off[k + 1] - off[k]) for k, z in enumerate(zs)):
        raise ValueError("join_beds: one bed per part, a height per point")
    return np.split(_join_flat(rails, xy, off, np.concatenate(zs), inside), off[1:-1])


def _find(node, fid, kind, cm):
    """(k,): node's height at each centimetre key cm (k, 2) of (fid, kind), or at the first of the keys a centimetre off
    that it has (the key, then +-1 cm in x, in y, then the diagonals: two windows' float noise round a point lying on a
    centimetre's edge to neighbouring keys), or NaN (earthfast.RailNode.find)."""
    groups, packed = node
    g = groups.get((fid, kind))
    if g is None or not len(cm):
        return np.full(len(cm), np.nan)
    return packed.find(g, np.ascontiguousarray(cm, np.int64))


def clear_memory():
    """The kept nodes, tunnels and joins let go (budget.register_shed; up to NODE_MEMO_POINTS: ~44 MB of a Baltimore
    road process, JOIN_MEMO_BYTES more)."""
    with _NODES_LOCK:
        _NODES.clear()
        _NODES_PTS[0] = 0
    with _TUNNELS_LOCK:
        _TUNNELS.clear()
    with _JOINS_LOCK:
        _JOINS.clear()
        _JOINS_BYTES[0] = 0


def _points(node):
    return 0 if node[1] is None else len(node[1])


def _node(frame, akey, load, ground, ix, iy, short=None):
    """({(fid, kind): group}, earthfast.RailNode of the groups' beds by centimetre key, or None) of node (ix, iy): the
    lines of a window NODE_M + MARGIN_M round it, laid by railways.profile on ground's heights (the underpasses read in
    the same window). A point two parts of a feature share has the later part's height. short: a dict of the asking
    beds call, which gets the nodes read short: that call asks for a node once per line through it, and made it again
    each time with the same inputs (its faults are in the call's scopes from the first)."""
    ck = (akey, ix, iy)
    if short and ck in short:
        return short[ck]
    with _NODES_LOCK:
        got = _NODES.get(ck)
        if got is not None:
            _NODES.move_to_end(ck)
            return got
    with revisit.scope() as b:      # (its own reads' faults: this thread's, its pool tasks', the process's)
        out = _make_node(frame, load, ground, ix, iy)
    if not b.complete:              # read short (a lidar sheet not there yet, the lidar rule): not kept, so the build
        if short is not None:
            short[ck] = out
        return out                  # made again on the full DEM makes the node again too, and reads (and faults) anew
    with _NODES_LOCK:
        if ck in _NODES:            # (made meanwhile on another thread: the same node)
            return _NODES[ck]
        if not _NODES:              # (cleared from outside: the tests)
            _NODES_PTS[0] = 0
        _NODES[ck] = out
        _NODES_PTS[0] += _points(out)
        while _NODES_PTS[0] > NODE_MEMO_POINTS and len(_NODES) > 1:
            _NODES_PTS[0] -= _points(_NODES.popitem(last=False)[1])
    return out


def _make_node(frame, load, ground, ix, iy):
    """_node's node (ix, iy), made (not looked up)."""
    cx, cy = ix * NODE_M, iy * NODE_M
    box = (cx - NODE_M, cy - NODE_M, cx + NODE_M, cy + NODE_M)
    reach = MARGIN_M
    cells = [load(k) for k in railways.cells_near(frame, box, reach)]
    tunnels = railways.road_underpasses(frame, cells, box, reach)     # (parts' own: asked once)
    rails = [r for r in railways.parts(frame, cells, box, reach=reach, clip=True, underpasses=tunnels) if r[1] != "tram"]
    if rails:
        tunnels = tunnels + railways.coarse_underpasses(frame, cells, box, rails, reach)
        xy, off = _flat(rails)
        z = np.concatenate([np.asarray(zb, np.float64).ravel() for zb, _zg in railways.profile(rails, ground, tunnels)])
        z = railways.clear_roads(frame, cells, box, rails, ground, z, reach)
        if SMOOTH_ON:
            z = _smooth_flat(xy, off, z, np.array([kind == "ground" for _f, _c, kind, _xy in rails], bool))
        inner = (box[0] - reach + 3 * railways.STEP_M, box[1] - reach + 3 * railways.STEP_M,
                 box[2] + reach - 3 * railways.STEP_M, box[3] + reach - 3 * railways.STEP_M)
        if JOIN_ON:
            z = _join_flat(rails, xy, off, z, inner)
        fast.require(492, "rail_node_pack")
        groups = {}
        group = np.array([groups.setdefault((fid, kind), len(groups)) for fid, _c, kind, _pxy in rails], np.int64)
        return groups, fast._ef.rail_node_pack(_cm(xy), np.ascontiguousarray(z, np.float64), off, group, len(groups))
    return _EMPTY


def beds(frame, akey, load, ground, rails):
    """Per part of rails ([(fid, class, kind, xy)]): its bed heights (n,) from the nodes round each point, NaN where no node
    has the point (a part the node's window dropped, a tram: the caller lays those by railways.profile)."""
    out, short = [], {}
    for fid, cls, kind, xy in rails:
        xy = np.asarray(xy, np.float64)
        z = np.full(len(xy), np.nan)
        if cls != "tram" and len(xy):
            cm = _cm(xy)
            fx, fy = xy[:, 0] / NODE_M, xy[:, 1] / NODE_M
            ix, iy = np.floor(fx).astype(np.int64), np.floor(fy).astype(np.int64)
            tx, ty = fx - ix, fy - iy
            num, den = np.zeros(len(xy)), np.zeros(len(xy))
            for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):
                w = (tx if dx else 1.0 - tx) * (ty if dy else 1.0 - ty)
                for cell in set(zip((ix + dx).tolist(), (iy + dy).tolist())):
                    m = (ix + dx == cell[0]) & (iy + dy == cell[1]) & (w > 1e-9)
                    if not m.any():
                        continue
                    node = _node(frame, akey, load, ground, cell[0], cell[1], short)
                    idx = np.flatnonzero(m)
                    zz = _find(node, fid, kind, cm[idx])
                    ok = np.isfinite(zz)
                    num[idx[ok]] += w[idx[ok]] * zz[ok]
                    den[idx[ok]] += w[idx[ok]]
            have = den > 1e-9
            z[have] = num[have] / den[have]
        out.append(z)
    if any(kind == "tunnel" for _f, _c, kind, _xy in rails):
        for n, (z, t) in enumerate(zip(out, tunnel_beds(frame, akey, load, ground, rails))):
            if t is not None:
                out[n] = t
    return out


# --- rail tunnels: each laid once, whole (BNE_RAIL_TUNNELS) --------------------------------------------------------
# A window (a node, a tile) sees a tunnel part whole but not what lies past it: the ground or bridge part at a portal
# 700 m off, the next tunnel part of a tunnel the map split. Laid in each window (railways.profile's tunnel_bed), two
# neighbouring nodes gave one point beds 51 m apart (Codex's review of 61fc2e899: -8.3 m and -59.4 m, a 20 % grade in
# the blend on a 2 % line). Here each tunnel is walked from its part to its portals or loose ends through the map itself
# (railways.parts in a few metres round each end, whatever window asked), laid once (earthfast rail_tunnel_bed) and
# kept per anchor and ground (akey); every window takes its points from that one bed.
TUNNEL_PROBE_M = 2.0            # m round a tunnel's end the parts meeting it are looked for
TUNNEL_JOIN_M = 0.5             # m: a part's end this near the tunnel's end meets it (roads._chain_graph's EndJoin)
TUNNEL_CHAIN_MAX = 64           # tunnel parts walked at most (one tunnel split by the map; a loop stops at its start)
TUNNEL_MEMO = 256               # tunnels kept (least recently used let go)
_TUNNELS = OrderedDict()        # (akey, chain id) -> (cm keys (n, 2) int64, z (n,)), or None (not laid)
_TUNNELS_LOCK = threading.Lock()


def _parts_at(frame, load, xy):
    """The non-tram rail parts (whole: clip off) within TUNNEL_PROBE_M of point xy, from the map round it."""
    p = TUNNEL_PROBE_M
    box = (float(xy[0]) - p, float(xy[1]) - p, float(xy[0]) + p, float(xy[1]) + p)
    cells = [load(k) for k in railways.cells_near(frame, box, p)]
    return [r for r in railways.parts(frame, cells, box, reach=p, clip=False) if r[1] != "tram"]


def _near(a, b):
    return float(dnp.hypot(*(np.asarray(a, np.float64) - np.asarray(b, np.float64)))) <= TUNNEL_JOIN_M


def _same(r, q):
    """Is part q part r (the same feature and kind, the same ends)?"""
    return r[0] == q[0] and r[2] == q[2] and _near(r[3][0], q[3][0]) and _near(r[3][-1], q[3][-1])


def _walk(frame, load, start, at_end):
    """From part start's end (at_end: its last point, else its first) on: [(part, reversed)] of the tunnel parts that
    follow, in order, and the portal there ((part, its point at the join) of a ground or bridge part) or None."""
    out, cur, end = [], start, (start[3][-1] if at_end else start[3][0])
    seen = [start]
    while len(out) < TUNNEL_CHAIN_MAX:
        meet = [q for q in _parts_at(frame, load, end) if not _same(q, cur)
                and (_near(q[3][0], end) or _near(q[3][-1], end))]
        other = [q for q in meet if q[2] != "tunnel"]
        if other:
            q = min(other, key=lambda q: (q[2], str(q[0])))         # (a ground part before a bridge, then by id)
            return out, (q, q[3][-1] if _near(q[3][-1], end) else q[3][0])
        tun = [q for q in meet if q[2] == "tunnel"]
        if len(tun) != 1 or any(_same(tun[0], s) for s in seen):
            return out, None
        q = tun[0]
        rev = _near(q[3][-1], end) and not _near(q[3][0], end)
        out.append((q, rev))
        seen.append(q)
        cur, end = q, (q[3][0] if rev else q[3][-1])
    return out, None


def _cm(xy):
    return np.round(np.asarray(xy, np.float64).reshape(-1, 2) * 100.0).astype(np.int64)


def _tunnel(frame, akey, load, ground, part):
    """(cm keys (n, 2), z (n,)) of the whole tunnel holding part, laid once and kept; None if it cannot be. The map reads
    that find the chain and its portals are in the scope that decides the keeping: a portal missed on a short read (its
    ground part's cell not there yet) laid the tunnel without it and kept that bed, and the same chain read whole later
    took it from _TUNNELS, a complete build on a wrong bed (8 m off; Codex r263b 1). The key is the chain's ends and
    count alone, not its portals: the walks from two parts of one tunnel can read another cell's copy of a part (copies
    2 mm apart), one finding a portal 0.5 m off and the other not, and a key with the portals laid two beds 8.3 m apart
    for one tunnel in one run (Codex r265b P1). Which copy is laid first still decides the bed (as before 5b9f57727):
    one canonical copy per part is the full fix, not made here (tq265-roadnext-r2-design.md)."""
    with revisit.scope() as b:
        got = _tunnel_in(frame, akey, load, ground, part)
    if got is None:
        return None
    key, got, made = got
    if made and b.complete:     # (a short read: laid again by the build made again)
        with _TUNNELS_LOCK:
            # (another thread's bed laid meanwhile under this key is the one: two threads walking from two parts read
            # two copies, and each kept its own, two beds in one run; the first kept wins, as for a later caller)
            if key in _TUNNELS:
                _TUNNELS.move_to_end(key)
                return _TUNNELS[key]
            _TUNNELS[key] = got
            while len(_TUNNELS) > TUNNEL_MEMO:
                _TUNNELS.popitem(last=False)
    return got


def _tunnel_in(frame, akey, load, ground, part):
    """_tunnel's (key, (cm keys, z), made here?), or None, in the caller's scope."""
    # the part as the map round its middle has it (not the asking window's copy of it)
    mid = part[3][len(part[3]) // 2]
    here = [q for q in _parts_at(frame, load, mid) if q[0] == part[0] and q[2] == "tunnel"]
    if not here:
        return None
    d = [float(np.min(dnp.hypot(*(np.asarray(q[3], np.float64) - np.asarray(mid, np.float64)).T))) for q in here]
    start = here[int(np.argmin(d))]
    after, end_b = _walk(frame, load, start, True)
    before, end_a = _walk(frame, load, start, False)
    chain = [(q, not rev) for q, rev in reversed(before)] + [(start, False)] + after
    xy = np.concatenate([np.asarray(q[3], np.float64)[::-1] if rev else np.asarray(q[3], np.float64)
                         for q, rev in chain])
    # (one orientation whichever part asked: the lower end first, by its centimetres)
    a0, a1 = tuple(_cm(xy[0])[0]), tuple(_cm(xy[-1])[0])
    if a1 < a0:
        xy, end_a, end_b = xy[::-1], end_b, end_a
    key = (akey, tuple(_cm(xy[0])[0]), tuple(_cm(xy[-1])[0]), len(xy))
    with _TUNNELS_LOCK:
        if key in _TUNNELS:
            _TUNNELS.move_to_end(key)
            return key, _TUNNELS[key], False
    g = np.asarray(ground(xy), np.float64).reshape(len(xy))

    def portal(end):
        if end is None:
            return None
        q, pt = end
        z = beds(frame, akey, load, ground, [(q[0], q[1], q[2], np.asarray(pt, np.float64)[None])])[0][0]
        if not np.isfinite(z):
            z = float(np.asarray(ground(np.asarray(pt, np.float64)[None]), np.float64).ravel()[0])
        return float(z)
    za, zb = portal(end_a), portal(end_b)
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    cls = chain[0][0][1]
    fast.require(662, "rail_tunnel_bed")
    z = np.asarray(fast._ef.rail_tunnel_bed(np.ascontiguousarray(s), np.ascontiguousarray(g), za, zb,
                                            float(railways.LINE_GRADE.get(cls, railways.GRADE)),
                                            float(railways.TUNNEL_NEED_M)), np.float64)
    return key, (_cm(xy), z), True


def tunnel_beds(frame, akey, load, ground, rails):
    """Per part of rails: None, or for a tunnel part its bed (n,) from its whole tunnel laid once (_tunnel): each point's
    bed at its centimetre (or one off, as _find), else the tunnel's nearest point's."""
    out = []
    for r in rails:
        if r[2] != "tunnel" or not len(r[3]):
            out.append(None)
            continue
        t = _tunnel(frame, akey, load, ground, r)
        if t is None:
            out.append(None)
            continue
        cm, z = t
        idx = {(int(x), int(y)): k for k, (x, y) in enumerate(cm.tolist())}
        mine = _cm(r[3])
        zz = np.full(len(mine), np.nan)
        for n, (x, y) in enumerate(mine.tolist()):
            for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                k = idx.get((x + dx, y + dy))
                if k is not None:
                    zz[n] = z[k]
                    break
        miss = np.flatnonzero(np.isnan(zz))
        if len(miss):
            pts = cm.astype(np.float64)
            for n in miss.tolist():
                zz[n] = z[int(np.argmin(dnp.hypot(*(pts - mine[n].astype(np.float64)).T)))]
        out.append(zz)
    return out
