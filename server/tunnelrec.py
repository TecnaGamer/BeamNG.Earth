"""BNE_ROADSYS_TUNNELS=on (with BNE_ROADSYS=surface, the "Revamped roads" toggle; tunnel plan T1, approved
2026-11-25): the tunnels from the road system's record (native/roadsys tunnel.rs), not from roads.TunnelProfiles' own
solve. Thin glue: every decision is the record's, made once per carriageway in the profile square that owns its
floor; TunnelProfiles hands it on to every consumer (the road tiles' tubes, the terrain blocks' holes, the grading's
mouths, the lane check), so none decides a tunnel of its own.

  solve(store, comp, pool)  per part of a dry tunnel network: the floor (the one profile through ground and tunnel,
                            blended from the squares as the decks' are), the sections (the record's kinds per vertex:
                            0 a daylight gap, 1 a lid, 2 a full tube; never "open" for want of cover), the portals and
                            each portal's hole reach (the record's mouths). None: the network stays on the legacy solve
                            (a square not at hand, a vertex on no stroke of its feature, under water: T3).
  holes(...)                the record's hole rule on a terrain block's lattice (earthfast tunnel_record_holes).

EXPERIMENTAL, DEFAULT OFF (tq259 round 13). The switch is read from the server's environment only (roadsys.TUNNELS,
revisit.switch_on): it is in no player setting (experimental.py), and no launcher, mod, build or packaging script sets
it. Off (the default, every player today) and Revamped without the switch: nothing here runs. It stays experimental
because the record builds only what can be shown whole here, and the rest of the plan's open decisions are not taken
(publication / reset, feature_legacy's seam lookup, the legacy mesh clip's 0.5 m portal test, as on the default path).

THE RECORD BUILDS ONLY A LONE BORE (round 13, Codex r259f-roadfix F1-F4, the further cut): one pool part that
  on the MAP ITSELF has no other tunnel part within twin reach of its line and does not come back onto itself
    (_alone: the cells round the part read here, not the resolver's component, which a cell cap can cut short and whose
    grouping radius is not the pins' nor the mesher's);
  is covered from end to end, each end owning the record's outer portal, or is daylight from end to end (_decide: no
    portal inside a part);
  and whose mesh chunks take a portal only where a chunk's end IS the section's own end (roads._tunnel_chunks, by
    provenance, for record sections).
Every other tunnel is the legacy solve, whole: twin bores, junctions inside a tunnel, a tunnel the map splits into
several segments, a tunnel crossing or passing close to another, a part with a daylight gap inside. Player cost with
the switch on: those keep today's tunnel (the hull floor, the old approach dip at the mouth, nearest-mouth holes);
only isolated single-segment bores get the record's floor, portals and holes."""
import logging
import threading

import numpy as np

import dnp
import roadsys

log = logging.getLogger("earthd.tunnelrec")

KERNEL = 695                # earthfast roadsys_square(tunnels=), roadsys_tunnel_kinds / _mouths, tunnel_record_holes (631: mouths dig the approach; 636: lids under a road over the tube kept; 637: tunnel_lines, roadsys_pins_legacy; 695: roadsys_tunnel_mouths' 10-tuple with each portal's owner end, the stub rule and the portal at the mapped end in the record)
JOIN_M = 2.0                # m: two parts' ends this close are one joint of the network (_covered_way's own test only)
OWN_M = 1.0                 # (695, tq259) m: a record portal's owner point (the mapped end) from a part's end point: the same map vertex in two frames (_ends)
MOUTH_NEAR_M = 6.0          # m: a record portal of the part's feature this near an end that owns none is counted (STATS unowned: a diagnostic)
ALONE_HALO_M = 40.0         # (round 13) m round the part's line whose map cells _alone reads
ALONE_STEP_M = 10.0         # m between the samples of the part's line whose squares of +-ALONE_HALO_M give those cells
ALONE_SLACK_M = 1.0         # m of the halo kept for the squares' edges (a lat / lon box round an ENU square)
ALONE_MARGIN_M = 1.0        # m over twin_tunnels' reach another part must keep (the cells' copies of a line differ <= 0.33 m)
ALONE_SELF_STEP_M = 2.0     # m between the samples of the part's line read against its own segments
ALONE_CHUNK = 256           # samples a block of the distance tables (memory; the answer does not depend on it)
HOLE_MARGIN_M = 0.5         # m round the tube's footprint the holes reach (tunnel plan 4.4)
HOLE_OVER_M = 1.0           # m: a square is kept where the vault top + this is under all its corners' ground
END_PAST_M = 0.5            # m past a portal end the approach's graded ground is read (the hand-over)
WAY_STEP_M = 2.0            # (r4) m between the ground samples of the covered-way test (_covered_way)
STATS = {"networks": 0, "parts": 0, "fallback": 0, "no_square": 0, "unmatched": 0, "wet": 0, "covered_way": 0, "unowned": 0, "unowned_free": 0,
         "bad_owned": 0, "cut_joint": 0, "cut_loop": 0, "cut_alone": 0, "cut_gap": 0}
# (networks per rule; round 12: cut_joint, a network of more than one part, cut_loop; round 13: cut_alone, another
# tunnel part of the map near the part or the part back on itself (_alone), cut_gap, daylight inside a covered part)
_lock = threading.Lock()


def _count(k, n=1):
    with _lock:
        STATS[k] = STATS.get(k, 0) + n


def portal_ground(plans, floor):
    """The height a portal end is brought onto (the hand-over, 4.5): the plans' first-stage approach ground there, never
    over the record's own floor. Where the plans lie over the profile's portal the profile owns the approach: its
    terrain targets dig it down to the floor (square.rs lows at the record's mouths, pins_near); a lift of the floor onto
    the plans took the cover the streets over the tube hold (Moscow's Garden Ring 2.4 m under Taganskaya Square,
    2026-11-25). NaN: no ground there (the end left as the record has it)."""
    if not np.isfinite(plans):
        return float("nan")
    return float(min(plans, floor)) if np.isfinite(floor) else float(plans)


def _runs(kinds):
    """[(i0, i1, kind)] of runs of one kind, neighbours sharing their end sample (as TunnelProfiles' sections)."""
    secs, i = [], 0
    while i < len(kinds):
        j = i
        while j + 1 < len(kinds) and kinds[j + 1] == kinds[i]:
            j += 1
        secs.append((i, j, int(kinds[i])))
        i = j + 1
    return [(a if n == 0 else a - 1, b, kd) for n, (a, b, kd) in enumerate(secs)]


def _ends(lines, feats, mouths):
    """(695, tq259, Codex r238c #1 / d259 A) [(start, end)] per part of a network (lines in the region frame, each part's
    map feature, the record's portals roadsys_tunnel_mouths gives as (x, y, out x, out y, reach, feature, owner feature,
    owner x, owner y, inner)): the reach of the record portal that end OWNS, or None where it owns none. A part end owns
    the portal whose owner is that end: not a gap mouth (inner), owner feature == the part's, owner point (the mapped end
    of the record's range; since 695 the portal's own point) within OWN_M of the end's point (the same map vertex read in
    two frames); the nearest, ties the first in the record's order (squares by key, strokes, runs). An end owning none
    has no portal, no hole and no hand-over; the record builds it only where it reads daylight (_decide: a covered end
    without its portal, and every network of more than one part, is the legacy solve)."""
    out = []
    for i, ln in enumerate(lines):
        pair = []
        for p in (ln[0], ln[-1]):
            best = None
            for _mx, _my, _dx, _dy, reach, _f, of, ox, oy, inner in mouths:
                if inner or of != feats[i]:
                    continue
                dd = float(dnp.hypot(float(ox) - float(p[0]), float(oy) - float(p[1])))
                if dd < OWN_M and (best is None or dd < best[0]):
                    best = (dd, float(reach))
            pair.append(None if best is None else best[1])
        out.append(tuple(pair))
    return out


def _near(p, line):
    """(d, t) per point of p (n, 2) and segment of line (m + 1, 2): the distance to the segment's nearest point and
    that point's arc along line. Elementwise products and dnp.hypot only (no BLAS): the same bits everywhere."""
    ax, ay = line[:-1, 0], line[:-1, 1]
    dx, dy = line[1:, 0] - ax, line[1:, 1] - ay
    l2 = dx * dx + dy * dy
    ln = dnp.hypot(dx, dy)
    arc = np.r_[0.0, np.cumsum(ln)][:-1]
    ok = l2 > 0.0
    px, py = p[:, 0][:, None], p[:, 1][:, None]
    t = np.where(ok, np.clip(((px - ax) * dx + (py - ay) * dy) / np.where(ok, l2, 1.0), 0.0, 1.0), 0.0)
    return dnp.hypot(ax + t * dx - px, ay + t * dy - py), arc + t * ln


def _blocks(p, line, r, over=0):
    """(i, points, [(j0, j1)]) blocks for the distance tables: ALONE_CHUNK points of p at a time (from index i) with
    the runs of segments j0 .. j1 - 1 of line whose box comes within r of the block's (a segment left out is over r
    from every point of the block: exact). over = 1: each block with the next block's first point too (the block as
    segments: none of p's is in no block)."""
    lo = np.minimum(line[:-1], line[1:])
    hi = np.maximum(line[:-1], line[1:])
    for i in range(0, len(p), ALONE_CHUNK):
        q = p[i:i + ALONE_CHUNK + over]
        q0, q1 = q.min(0) - r, q.max(0) + r
        idx = np.flatnonzero((hi[:, 0] >= q0[0]) & (lo[:, 0] <= q1[0]) & (hi[:, 1] >= q0[1]) & (lo[:, 1] <= q1[1]))
        if len(idx):
            cut = np.flatnonzero(np.diff(idx) != 1) + 1
            yield i, q, [(int(run[0]), int(run[-1]) + 1) for run in np.split(idx, cut)]


def _within(a, b, r):
    """Are the polylines a and b ((n, 2), a point is a line of one) nearer than r anywhere? Exact: a vertex of one
    against the other's segments, both ways (two segments that do not cross are nearest at an end of one), and a
    crossing (each segment's ends on both sides of the other: 0 m)."""
    if len(a) < 2 and len(b) < 2:
        return bool(float(dnp.hypot(float(a[0, 0]) - float(b[0, 0]), float(a[0, 1]) - float(b[0, 1]))) < r)
    for p, ln in ((a, b), (b, a)):
        if len(ln) < 2:
            continue
        for _i, q, runs in _blocks(p, ln, r):
            for j0, j1 in runs:
                if bool((_near(q, ln[j0:j1 + 1])[0] < r).any()):
                    return True
    if len(a) < 2 or len(b) < 2:
        return False
    for _i, q, runs in _blocks(a, b, 0.0, 1):
        if len(q) >= 2 and bool(_cross(q, b, np.concatenate([np.arange(j0, j1) for j0, j1 in runs])).any()):
            return True
    return False


def _cross(q, b, j):
    """[len(q) - 1, len(j)]: does the segment q[i] q[i + 1] properly cross b's segment j (each one's ends strictly on
    both sides of the other; a touch is a vertex at 0 m: _near's)? Products and differences only."""
    ax0, ay0, ax1, ay1 = q[:-1, 0][:, None], q[:-1, 1][:, None], q[1:, 0][:, None], q[1:, 1][:, None]
    bx0, by0, bx1, by1 = b[j, 0], b[j, 1], b[j + 1, 0], b[j + 1, 1]
    # (which side of b's segment each end of q's lies on, and of q's each end of b's)
    d1 = (bx1 - bx0) * (ay0 - by0) - (by1 - by0) * (ax0 - bx0)
    d2 = (bx1 - bx0) * (ay1 - by0) - (by1 - by0) * (ax1 - bx0)
    d3 = (ax1 - ax0) * (by0 - ay0) - (ay1 - ay0) * (bx0 - ax0)
    d4 = (ax1 - ax0) * (by1 - ay0) - (ay1 - ay0) * (bx1 - ax0)
    return ((d1 > 0) != (d2 > 0)) & ((d1 < 0) != (d2 < 0)) & ((d3 > 0) != (d4 > 0)) & ((d3 < 0) != (d4 < 0))


def _folds(line, r):
    """Does the line come back onto itself: a point of it (its vertices and samples every ALONE_SELF_STEP_M) nearer
    than r to another point of it (the nearest of each segment) that lies more than twice that distance along the line
    from it? A bend never does (two points of a straight line or of a corner up to ~127 degrees of turn are at least
    half their arc apart; a doubled vertex is its neighbour's point); a hairpin's legs inside each other's tube, a
    leg returning past the start, a line crossing itself (any two segments not neighbours: exact), a spiral over itself do. 1e-6 m: a point against its own
    segment reads 0 m at an arc of 0 up to rounding."""
    arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
    sa = np.unique(np.r_[np.arange(0.0, arc[-1], ALONE_SELF_STEP_M), arc])
    p = np.column_stack((dnp.interp(sa, arc, line[:, 0]), dnp.interp(sa, arc, line[:, 1])))
    for i, q, runs in _blocks(p, line, r):
        s_ = sa[i:i + len(q)][:, None]
        for j0, j1 in runs:
            d, t = _near(q, line[j0:j1 + 1])
            if bool(((d < r) & (d < 0.5 * np.abs(arc[j0] + t - s_) - 1e-6)).any()):
                return True
    # (a loop too small for the samples: two of its segments, not neighbours, crossing: a triangle of 1 m sides has
    # no point under half its arc from another; the design note's segment rule refused it, so this does too)
    for i, q, runs in _blocks(line, line, 0.0, 1):
        if len(q) >= 2:
            j = np.concatenate([np.arange(j0, j1) for j0, j1 in runs])
            if bool((_cross(q, line, j) & (np.abs((i + np.arange(len(q) - 1))[:, None] - j) > 1)).any()):
                return True
    return False


def _same(a, b, tol):
    """Is b a copy of the line a (a map cell's own copy of the piece): every point of each within tol of the other's
    line (roads.TUNNEL_COPY_TOL_M, the pool's copy rule's tolerance; a shorter, clipped copy is not one)."""
    if len(a) < 2 or len(b) < 2:
        return False
    return all(bool((_near(p, ln)[0].min(1) < tol).all()) for p, ln in ((a, b), (b, a)))


def _alone(store, key, pool):
    """(round 13, Codex r259f-roadfix F1 / F2 / F3) Is the pool part key a LONE BORE on the map itself: no other
    tunnel part within twin reach of its line, and its line not back on itself (_folds)? Read from the map's cells,
    not from the resolver's component or pool (roads._resolve_canon keeps the first 24 cells: the part's continuation
    past them is not in the pool, and the first part asked decided; the pool's grouping joins ends within 0.5 m, the
    legacy pins and the player see a joint at 1.5 m; the mesher pairs any two parts whose tubes overlap). So it is the
    same answer whichever part of the map asks, from whichever cell, in whichever order:
      cells: the part's line sampled every ALONE_STEP_M (and at its vertices); per sample the square +-ALONE_HALO_M
        round it (ENU), the lat / lon box of its corners, the cells of that box's corners (a box under a cell's size
        lies in the cells of its corners; a latitude past the cells' range: not alone);
      parts: every tunnel part copy those cells give (store._cell_entries: what the pool is made of; wet, open, of
        another network too), in the cells' and keys' order. A copy of the part itself (the same feature, _same) is
        skipped. Any other within r = twin_tunnels' reach ((w + w') / 2 + 2 shoulders + 1 m) + ALONE_MARGIN_M of the
        line (_within, exact): not alone. Not alone either: a width unknown (a spec None), a line not finite or under
        two points, r + ALONE_STEP_M / 2 + ALONE_SLACK_M over the halo (a part so wide could reach in from a cell
        not read), a cell read short (the read's own revisit scope: a short map is never "nothing there").
    r is over every later reader's radius (the pins' 1.5 m, JOIN_M 2 m, the mesh clip's 0.5 m, the twin pairing's
    reach itself, which needs 80 % of a part's samples under it: a least distance under it first), so none of them can
    find a neighbour the record did not see. Rests on: a road is whole in every cell it touches (the cells' roads are
    not clipped), and a cell's parts do not change during a store's life."""
    import mapcells
    import revisit
    import roadmesh
    import roads
    spec = pool[key][0]
    line = np.ascontiguousarray(np.asarray(pool[key][1], np.float64)[:, :2])
    if spec is None or len(line) < 2 or not np.isfinite(line).all():
        return False
    w = float(spec.width)
    base = 2.0 * roadmesh.TUNNEL_SHOULDER + 1.0 + ALONE_MARGIN_M
    if not (np.isfinite(w) and w > 0.0) or w + base + ALONE_STEP_M / 2 + ALONE_SLACK_M > ALONE_HALO_M:
        return False
    if _folds(line, w + base):
        return False
    arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
    sa = np.unique(np.r_[np.arange(0.0, arc[-1], ALONE_STEP_M), arc])
    px, py = dnp.interp(sa, arc, line[:, 0]), dnp.interp(sa, arc, line[:, 1])
    h = ALONE_HALO_M
    la, lo, _ = store.frame.enu_to_geodetic(np.concatenate((px - h, px + h, px - h, px + h)),
                                            np.concatenate((py - h, py - h, py + h, py + h)), 0.0)
    la, lo = np.asarray(la, np.float64).reshape(4, -1), np.asarray(lo, np.float64).reshape(4, -1)
    if not (np.isfinite(la).all() and np.isfinite(lo).all()):
        return False
    la0, la1, lo0, lo1 = la.min(0), la.max(0), lo.min(0), lo.max(0)
    try:
        cells = sorted(set(mapcells.cells_of(np.concatenate((la0, la0, la1, la1)), np.concatenate((lo0, lo1, lo0, lo1)))))
    except ValueError:              # (past the cells' latitudes)
        return False
    fid = str(key[0] if isinstance(key, tuple) else key)
    seen = set()
    with revisit.scope() as read:
        for ck in cells:
            for k, v in store._cell_entries(ck)[0]:
                other = np.ascontiguousarray(np.asarray(v[1], np.float64)[:, :2])
                mark = (str(k), other.tobytes())
                if mark in seen:
                    continue
                seen.add(mark)
                if not len(other):
                    continue
                if str(k[0] if isinstance(k, tuple) else k) == fid and _same(line, other, float(roads.TUNNEL_COPY_TOL_M)):
                    continue
                if v[0] is None or not np.isfinite(other).all():
                    return False
                w2 = float(v[0].width)
                r = (w + w2) / 2 + base
                if not (np.isfinite(w2) and w2 > 0.0) or r + ALONE_STEP_M / 2 + ALONE_SLACK_M > ALONE_HALO_M:
                    return False
                if _within(line, other, r):
                    return False
    return bool(read.complete)


def _covered_way(store, keys, pool):
    """(T1 r4) Is the network keys a covered way at the street's level: every part a service way (a building passage, a
    car park's lower deck, a lane under a block) that the ground nowhere covers (roads.tunnel_sections, the old solve's
    own rule, on each part: nothing TUNNEL_OPEN_COVER over the line between its ends), every end, joints too, within
    TUNNEL_OPEN_COVER of its lowest free end (no joint inside a hill)? The plan's covered roadways (4.2 rows 1-2: the
    building or the deck over it is the roof) are T4/T5's: the record's tube under a bare-earth ground dug them 6-8 m
    under their street (Baltimore's building passages, Hofheim's car park under its upper deck): left on the legacy
    solve, which draws them on the street, its digs with it (builds)."""
    import roads
    if any(pool[k][0] is None or getattr(pool[k][0], "cls", None) != "service" for k in keys):
        return False
    gfn = store._raw_ground if store.raw is not None else store._ground
    xys = [np.asarray(pool[k][1], np.float64)[:, :2] for k in keys]
    ends = [(xy[0], xy[-1]) for xy in xys]
    eg = [np.asarray(gfn(np.stack([xy[0], xy[-1]])), np.float64).reshape(-1) for xy in xys]
    if not all(np.isfinite(g).all() for g in eg):
        return False

    def joined(i, e):
        return any(j != i and float(dnp.hypot(*(q - ends[i][e]))) < JOIN_M for j, pr in enumerate(ends) for q in pr)
    free = [float(eg[i][e]) for i in range(len(keys)) for e in (0, 1) if not joined(i, e)]
    if not free:
        return False
    top = min(free) + roads.TUNNEL_OPEN_COVER
    for i, xy in enumerate(xys):
        if float(eg[i].max()) > top:
            return False
        arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
        if arc[-1] < 0.5:
            continue
        sa = np.unique(np.r_[np.arange(0.0, arc[-1], WAY_STEP_M), arc[-1]])
        p = np.stack([dnp.interp(sa, arc, xy[:, 0]), dnp.interp(sa, arc, xy[:, 1])], 1)
        g = np.asarray(gfn(p), np.float64)
        if not np.isfinite(g).all():
            return False
        if np.asarray(roads.tunnel_sections(sa, g)[1]).any():
            return False
    return True


def _prep(store, comp, pool, count=True):
    """solve's record reads for the network comp: (keys, lls, lines, sqs, [(feat, tangents, z, kinds, cmin)], mouths,
    own, fill), or None when the record does not build it (the legacy solve: a network of more than one part (round
    12, the cut: _decide's rule, answered here before any square is read), a covered way at the street's level
    (_covered_way), a square not at hand, a vertex on no stroke of its feature, a floor not finite, a loop, a covered
    end without its portal or an owned end reading daylight (_decide's free)). mouths: roadsys_tunnel_mouths; own:
    each part end's owned outer portal reach or None (_ends); fill: the kinds with 255 filled (_fill). One decision
    for the solve and for the grading's legacy targets (builds), so the two never differ. (round 13) A part that is no
    lone bore on the map (_alone: asked of the map's cells before any square is read, so it does not depend on the
    asking cell, the pool handed over or the order of the asks) or has daylight inside (_decide) is the legacy solve."""
    import fast
    fast.require(KERNEL, "roadsys_tunnel_kinds")
    keys = [k for k in sorted(comp, key=str) if len(pool[k][1]) >= 2]
    if not keys:
        return None
    if count:
        _count("networks")
    if len(keys) != 1 or sum(1 for _ in comp) != 1:
        # (round 12, THE CUT: _decide's first rule on the network as the pool has it, a part under two points
        # counted too; nothing of a multi-part network is read)
        if count:
            _count("cut_joint")
        return None
    if not _alone(store, keys[0], pool):
        if count:
            _count("cut_alone")
        return None
    if _covered_way(store, keys, pool):
        if count:
            _count("covered_way")
        return None
    sf = store.frame
    lls, regs = [], []
    for k in keys:
        xy = np.asarray(pool[k][1], np.float64)[:, :2]
        la, lo, _ = sf.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        lls.append((np.asarray(la, np.float64), np.asarray(lo, np.float64)))
    fid, frame = roadsys.region(float(lls[0][0][0]), float(lls[0][1][0]))
    lines = []
    for la, lo in lls:
        e, n, _u = frame.geodetic_to_enu(la, lo, 0.0)
        lines.append(np.ascontiguousarray(np.column_stack((e, n)), np.float64))
    allp = np.concatenate(lines)
    box = [float(allp[:, 0].min()), float(allp[:, 1].min()), float(allp[:, 0].max()), float(allp[:, 1].max())]
    sqs = roadsys._squares_for(fid, frame, box, store.cell_fn, None)
    if any(q is None for q in sqs):
        if count:
            _count("no_square")
        return None
    per = []
    for i, k in enumerate(keys):
        d = lines[i]
        feat = roadsys.feature(k[0] if isinstance(k, tuple) else k)
        tg = roadsys._tangents(d)
        z = np.asarray(fast._ef.roadsys_blend(sqs, d, tg, [feat] * len(d), False), np.float64)
        kinds, cmin = fast._ef.roadsys_tunnel_kinds(sqs, d, tg, [feat] * len(d))
        kinds = np.asarray(kinds, np.int64)
        cmin = np.asarray(cmin, np.float64)
        if not np.isfinite(z).all() or (kinds == 254).any():
            if count:
                _count("unmatched")
            return None
        per.append((feat, tg, z, kinds, cmin))
    mouths = fast._ef.roadsys_tunnel_mouths(sqs)
    own, fill, free = _decide(lines, [p[0] for p in per], [p[3] for p in per], mouths, count)
    if free:
        return None
    return keys, lls, lines, sqs, per, mouths, own, fill


def _decide(lines, feats, kinds_of, mouths, count=True):
    """(own, fill, free) of a network's parts (lines, their features, the record's kinds per vertex, its portals):
    THE one decision whether the record builds it (_prep: builds() and solve() alike). own: each part end's owned
    OUTER portal reach or None (_ends); fill: the kinds with 255 filled (_fill); free: the ends that keep the network
    on the legacy solve, whole. (695, tq259 round 12, Codex r259d-roadfix F1-F4: THE CUT) THE RECORD PATH HAS NO
    JOINTS. The record builds a network only when
      it is exactly ONE part (any other: every end free, STATS cut_joint): a joint of two parts was decided here and
        then read again, each by its own rule, by the joint floors, the lift's nodes (endmatch 0.75 m, roles from the
        tangent), roads._tie_beside after the solve (1 m, width / 2 + 1 m), the chain's grouping (1.5 m), the staged
        frames and the mesh's clip (0.5 m): four review rounds each found the next reader. Without a joint id carried
        from here to the mesh none of them can be shown to agree, so none is asked;
      its two ends are over JOIN_M apart (a loop is a joint with itself for every reader above: cut_loop);
      it is covered from end to end or daylight from end to end (round 13, cut_gap: a daylight vertex and a covered
        one in one part is a portal INSIDE the part, a frame and a hole the record's gap mouth was matched to by place
        within 6 m (_gap_reach, deleted: another range of the same way could answer); a lid going on as a tube is
        covered, a stub (636) is daylight throughout);
      every covered end owns its outer portal (unowned_free: a covered end with no portal has no frame, no hole, no
        hand-over and, with one part, no continuation either);
      no daylight end owns one (bad_owned).
    So past this point a part is solved, lifted, tied (roads._tie_beside: nothing to tie), staged and clipped alone;
    a frame is an owned end of the part and nothing else, its hole that end's own reach. (_prep asks _alone first:
    the part is a lone bore on the map too.)
    count: STATS, one of cut_joint / cut_loop / cut_gap, or bad_owned and / or unowned_free, per network sent back."""
    own = _ends(lines, feats, mouths)
    fill = _fill(kinds_of)
    free, why = [], set()
    if len(lines) != 1:
        free = [(i, e) for i in range(len(lines)) for e in (0, 1)]
        why.add("cut_joint")
    elif len(lines[0]) < 2 or float(dnp.hypot(float(lines[0][0][0]) - float(lines[0][-1][0]),
                                             float(lines[0][0][1]) - float(lines[0][-1][1]))) <= JOIN_M:
        free = [(0, 0), (0, 1)]
        why.add("cut_loop")
    elif bool((fill[0] == 0).any()) and bool((fill[0] != 0).any()):
        free = [(0, 0), (0, 1)]
        why.add("cut_gap")
    else:
        covered = bool(fill[0][0] != 0)     # (the whole part: no gap)
        for e in (0, 1):
            if own[0][e] is None:
                if covered:
                    free.append((0, e))
                    why.add("unowned_free")
            elif not covered:
                free.append((0, e))
                why.add("bad_owned")
    if count:
        for r in sorted(why):
            _count(r)
    return own, fill, free


def _fill(kinds_of):
    """Per part the kinds with every 255 (a vertex on no covered run: a part's end a hair past its run's) its previous
    vertex's kind, a leading run of them the first kind after it (2 when the part has no other: a part's start a
    hair before its run's is that run's; 2 there, before a lid or a gap, was a zero-length tube section holding the
    start's portal, since T1) (a vertex between two runs of one range reads the record's own answer, SqStroke::run_at:
    a gap's next to a gap). A first vertex covered by another kind than the second (both covered: the part starts on
    the station where a lid goes on as a tube) takes the second's: _runs gives a part's first run its first vertex
    alone, a covered section of no length that took the start's portal and hole from the tube behind it. Copies."""
    out = []
    for k in kinds_of:
        kinds = np.array(k, copy=True)
        first = next((int(v) for v in kinds if v != 255), 2)
        for j in range(len(kinds)):
            if kinds[j] == 255:
                kinds[j] = kinds[j - 1] if j > 0 else first
        if len(kinds) >= 2 and kinds[0] != 0 and kinds[1] != 0:
            kinds[0] = kinds[1]
        out.append(kinds)
    return out


def builds(store, comp, pool):
    """(T1 r4) Does the record build the network comp (solve not None for a dry one)? A fallback (a short or failed
    square, an unmatched vertex) stays on the legacy solve, so the grading round it takes the squares' targets as
    without the record, as round a wet one (TunnelProfiles.feature_legacy, roadsys.pins_near legacy)."""
    return _prep(store, comp, pool, count=False) is not None


def solve(store, comp, pool, ground=None):
    """{part key: (floor (k,) store frame, sections, subs, holes)} for the network comp (TunnelProfiles' pool), or
    None for the legacy solve. subs[n] = (kind, tube height, portal ups, mouths, caps) as TunnelProfiles stages them;
    holes[n] = (reach in from the start portal, from the end portal) (0: no portal there).
    (round 12, the cut; round 13, the further cut) The network is ONE part, a lone bore on the map (_alone), covered
    from end to end or daylight from end to end (_decide): there is no joint state and no portal inside the part. An
    owned outer end has its frame, its own reach's hole and the hand-over (the lift's target); a section's end where a
    lid goes on as a tube has none; a daylight part (a stub) nothing. Written over the list of parts; it holds one."""
    import fast
    import roads
    import roadmesh
    got = _prep(store, comp, pool)
    if got is None:
        return None
    # (695, tq259: the portals, each end's owned one, and the filled kinds are _prep's, the decision builds() reads)
    keys, lls, lines, sqs, per, mouths, own, fill = got
    sf = store.frame
    for i in range(len(keys)):
        for e in (0, 1):
            # (a diagnostic only: an end owning no portal although a portal of its feature lies near; were the two
            # frames' points ever more than OWN_M apart, the end would lose its portal: counted, never guessed)
            p = lines[i][-1 if e else 0]
            if own[i][e] is None and any(not m[9] and m[6] == per[i][0] and float(dnp.hypot(float(m[7]) - float(p[0]),
                                                                                          float(m[8]) - float(p[1]))) < MOUTH_NEAR_M
                                         for m in mouths):
                _count("unowned")

    out = {}
    pre = []
    for i, k in enumerate(keys):
        feat, _tg, z, _kinds, cmin = per[i]
        kinds = fill[i]
        # ((636) a stub, a lone mapped tunnel shorter than 5 m, is drawn open: since 695 the record's own rule
        # (tunnel.rs stroke_record: one kind-0 run, no portal), so its kinds arrive 0 and its ends own no portal)
        la, lo = lls[i]
        pre.append((feat, np.asarray(sf.geodetic_to_enu(la, lo, z)[2], np.float64), kinds, cmin))
    # the measured floors (roadz) before the lift, each covered section eased onto the record's floor at its portals
    # (roads.observed_blend: every end of a section here is the part's owned portal or goes on as a lid / tube inside it)
    xys = [np.asarray(pool[k][1], np.float64) for k in keys]
    arcs = [np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy[:, :2], axis=0).T))] for xy in xys]
    secs_of = [_runs(p[2]) for p in pre]
    for i, k in enumerate(keys):
        if not any(kd for _a, _b, kd in secs_of[i]):
            continue
        try:
            zg = store._observed_heights(k, pool, xys[i])
            if zg is not None:
                pre[i] = (pre[i][0], roads.observed_blend(arcs[i], pre[i][1], secs_of[i], zg), pre[i][2], pre[i][3])
        except Exception as ex:         # (the record's floor rather than no tunnel)
            log.debug("observed tunnel floor %s: %s: %s", k, type(ex).__name__, ex)
    # the portal hand-over (4.5): each portal end brought onto the ground the roads' plans grade just past it (the
    # approach the road tiles draw), lifted or dropped, the change spread along the part as the decks' are onto
    # their abutments (native/roadsys endmatch.rs): the floor meets the approach, no step at the mouth. One part,
    # its own points: the lift's graph has no node of two parts (round 12)
    plist, ends_g = [], []
    for i, k in enumerate(keys):
        xy = xys[i][:, :2]
        plist.append((np.ascontiguousarray(xy, np.float64), np.ascontiguousarray(pre[i][1], np.float64)))
        pair = []
        for at_end, (a, b) in ((False, (xy[0], xy[1])), (True, (xy[-1], xy[-2]))):
            if own[i][1 if at_end else 0] is None:      # (a daylight end: no hand-over)
                pair.append(float("nan"))
                continue
            dv = a - b
            nn = float(dnp.hypot(dv[0], dv[1]))
            q = a + (dv / nn if nn > 1e-9 else 0.0) * END_PAST_M
            gq = float(np.asarray(store._ends_ground(q[None, :]), np.float64).reshape(-1)[0])
            pair.append(portal_ground(gq, float(pre[i][1][-1 if at_end else 0])))
        ends_g.append(tuple(pair))
    lifts = fast._ef.roadsys_end_lifts(plist, ends_g, float("inf"), float("inf"))
    for i in range(len(keys)):
        pre[i] = (pre[i][0], pre[i][1] + np.round(np.asarray(lifts[i], np.float64), 4), pre[i][2], pre[i][3])
    for i, k in enumerate(keys):
        feat, floor, kinds, cmin = pre[i]
        secs = secs_of[i]
        xy = xys[i][:, :2]
        s = arcs[i]
        g = np.asarray(store._raw_ground(xy) if store.raw is not None else store._ground(xy), np.float64)
        cover = g - floor
        spec = pool[k][0]
        low_h = roads.MAJOR_LOW_H if spec is not None and spec.cls in roads.CONCRETE_WALL_CLASSES else roads.TUNNEL_LOW_H
        subs, holes = {}, {}
        for n, (a, b, kd) in enumerate(secs):
            if kd == 0:
                subs[n] = (0, None, None, None, None)
                continue
            th = roadmesh.TUNNEL_H
            if kd == 1:
                c = float(np.nanmin(cmin[a:b + 1])) if np.isfinite(cmin[a:b + 1]).any() else 0.0
                th = float(np.clip(c - roads.TUNNEL_SOIL_M, low_h, roadmesh.TUNNEL_H))
            # a portal: the part's end that owns a record portal, nothing else (a covered end always does, a section
            # boundary inside the part is a lid going on as a tube: _decide), its hole that portal's own reach
            m0, m1 = n == 0 and own[i][0] is not None, n == len(secs) - 1 and own[i][1] is not None
            hr = [float(own[i][0]) if m0 else 0.0, float(own[i][1]) if m1 else 0.0]
            ups = []
            for near in (s[a:b + 1] <= s[a] + roads.PORTAL_LOOK_M, s[a:b + 1] >= s[b] - roads.PORTAL_LOOK_M):
                cv = float(np.max(cover[a:b + 1][near])) if near.any() else th
                ups.append(float(np.clip(cv + roads.PORTAL_GROUND_M - th, roads.PORTAL_UP_MIN, roadmesh.PORTAL_FRAME)))
            caps = None
            if kd == 1:
                caps, ups = store._road_caps(xy[a:b + 1], floor[a:b + 1], th, ups, (m0, m1), spec.width, ground)
            subs[n] = (kd, th, ups, (m0, m1), caps)
            holes[n] = (hr[0], hr[1])
        out[k] = (floor, secs, subs, holes)
        _count("parts")
    return out


def holes(mask, u, x0, y0, square, parts, heights, holes_of):
    """mask with the record's holes of the parts ([(fid#n, spec, xy, z, lon)], those with holes_of entries) set: the
    plan's rule (4.4), earthfast tunnel_record_holes. Returns the parts left for the legacy rule (none from the record)."""
    import fast
    import roadmesh
    fast.require(KERNEL, "tunnel_record_holes")
    rest = []
    u = np.ascontiguousarray(u, np.float64)
    for p in parts:
        fid, spec, xy, z, _lon = p
        h = holes_of.get(fid)
        if h is None:
            rest.append(p)
            continue
        xy = np.asarray(xy, np.float64)
        z = np.asarray(z, np.float64)
        if len(xy) < 2 or not np.isfinite(z).all() or not (h[0] > 0 or h[1] > 0):
            continue
        hw = spec.width / 2 + roadmesh.TUNNEL_SHOULDER
        th = (heights or {}).get(fid, roadmesh.TUNNEL_H)
        fast._ef.tunnel_record_holes(mask, u, float(x0), float(y0), float(square), np.ascontiguousarray(xy[:, :2]),
                                     np.ascontiguousarray(z), float(hw), float(th), float(h[0]), float(h[1]),
                                     HOLE_MARGIN_M, HOLE_OVER_M)
    return rest
