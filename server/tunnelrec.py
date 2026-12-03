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

Off (the default) and Revamped without the switch: nothing here runs."""
import logging
import threading

import numpy as np

import dnp
import roadsys

log = logging.getLogger("earthd.tunnelrec")

KERNEL = 695                # earthfast roadsys_square(tunnels=), roadsys_tunnel_kinds / _mouths, tunnel_record_holes (631: mouths dig the approach; 636: lids under a road over the tube kept; 637: tunnel_lines, roadsys_pins_legacy; 695: roadsys_tunnel_mouths' 10-tuple with each portal's owner end, the stub rule and the portal at the mapped end in the record)
JOIN_M = 2.0                # m: two parts' ends this close are one joint of the network (_covered_way's own test only)
OWN_M = 1.0                 # (695, tq259) m: a record portal's owner point (the mapped end) from a part's end point: the same map vertex in two frames (_ends)
MOUTH_NEAR_M = 6.0          # m a record gap mouth may lie from a section's end vertex to be that end's
HOLE_MARGIN_M = 0.5         # m round the tube's footprint the holes reach (tunnel plan 4.4)
HOLE_OVER_M = 1.0           # m: a square is kept where the vault top + this is under all its corners' ground
END_PAST_M = 0.5            # m past a portal end the approach's graded ground is read (the hand-over)
WAY_STEP_M = 2.0            # (r4) m between the ground samples of the covered-way test (_covered_way)
STATS = {"networks": 0, "parts": 0, "fallback": 0, "no_square": 0, "unmatched": 0, "wet": 0, "covered_way": 0, "unowned": 0, "unowned_free": 0}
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
    two frames); the nearest, ties the first in the record's order (squares by key, strokes, runs). Every other end is a
    joint: no portal, no hole, no hand-over (a NaN lift target: endmatch's zero correction), whether or not another part
    meets it. Nothing here infers a joint from distance or facing: the record decided (tunnel.rs stroke_record: a range
    end another stroke's tunnel goes on from, or a stub, has no portal)."""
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


def _seams(lines, feats, kinds, mouths, own, count=True):
    """(695, tq259, Codex r259-roadfix #2) A record gap mouth (inner: a covered run's end next to a daylight gap) whose
    point is a part's end, at a feature seam the pool cut there: (own, kinds) with each such end settled from the
    record. The end whose next vertex is covered (kinds after the 255 fill) and lies inward of the mouth (against its
    outward direction, the record's) owns that portal: its reach, as an outer one's (_ends); an end whose next vertex
    is the gap's (kind 0) IS the mouth seen from the gap: its own vertex reads 0 (no covered sliver on the gap's side,
    no portal, no hole). Matched on the point (OWN_M) and on the mouth's feature being one of the parts meeting there
    (the record names the feature at the seam's station, either side's); a mouth two ends would both own is owned by
    neither (counted "unowned" when count). own: _ends' list (tuples), kinds: per part arrays; both copied, never changed."""
    own = [list(o) for o in own]
    kinds = [np.array(k, copy=True) for k in kinds]
    for mx, my, dx, dy, reach, f, _of, _ox, _oy, inner in mouths:
        if not inner:
            continue
        at = []
        for i, ln in enumerate(lines):
            if len(ln) < 2:
                continue
            for e, (j, nb) in enumerate(((0, 1), (len(ln) - 1, len(ln) - 2))):
                if float(dnp.hypot(float(ln[j][0]) - float(mx), float(ln[j][1]) - float(my))) < OWN_M:
                    at.append((i, e, j, nb))
        if not at or f not in {feats[i] for i, _e, _j, _nb in at}:
            continue
        claim = []
        for i, e, j, nb in at:
            if int(kinds[i][nb]) == 0:
                kinds[i][j] = 0
            elif (float(lines[i][nb][0]) - float(lines[i][j][0])) * float(dx) + \
                    (float(lines[i][nb][1]) - float(lines[i][j][1])) * float(dy) < 0.0:
                claim.append((i, e))
        if len(claim) == 1:
            own[claim[0][0]][claim[0][1]] = float(reach)
        elif claim and count:
            _count("unowned")
    return [tuple(o) for o in own], kinds


def _gap_reach(mouths, feat, q):
    """The hole reach of the record's gap mouth (inner: a portal next to a daylight gap inside a range) of map feature
    feat nearest q within MOUTH_NEAR_M (ties the first), or None. Matched on the mouth's own feature (an inner mouth's
    owner feature names its range's end, which may be another way of the same range)."""
    best = None
    for mx, my, _dx, _dy, reach, f, _of, _ox, _oy, inner in mouths:
        if not inner or f != feat:
            continue
        dd = float(dnp.hypot(float(mx) - float(q[0]), float(my) - float(q[1])))
        if dd < MOUTH_NEAR_M and (best is None or dd < best[0]):
            best = (dd, float(reach))
    return None if best is None else best[1]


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
    own, fill), or None when the record does not build it (the legacy solve: a covered way at the street's level
    (_covered_way), a square not at hand, a vertex on no stroke of its feature, a floor not finite, a free covered end
    (_free_ends)). mouths: roadsys_tunnel_mouths; own: each part end's owned portal reach or None (_ends, then _seams);
    fill: per part the kinds with 255 filled (_fill) and _seams' gap-side ends. One decision for the solve and for the
    grading's legacy targets (builds), so the two never differ."""
    import fast
    fast.require(KERNEL, "roadsys_tunnel_kinds")
    keys = [k for k in sorted(comp, key=str) if len(pool[k][1]) >= 2]
    if not keys:
        return None
    if count:
        _count("networks")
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
        if count:
            _count("unowned_free")
        return None
    return keys, lls, lines, sqs, per, mouths, own, fill


def _decide(lines, feats, kinds_of, mouths, count=True):
    """(own, fill, free) of a network's parts (lines, their features, the record's kinds per vertex, its portals):
    each part end's owned portal reach or None (_ends: the one answer for the hand-over, the portals and their holes;
    an end owning none is a joint, 695: no distance or facing inference, no stub rule here: the record's), then the
    gap mouths at feature seams settled (_seams, Codex r259-roadfix #2: the covered side's end owns it); the filled
    kinds (_fill, _seams'); the free covered ends (_free_ends: any, and the network stays on the legacy solve)."""
    own = _ends(lines, feats, mouths)
    own, fill = _seams(lines, feats, _fill(kinds_of), mouths, own, count)
    return own, fill, _free_ends(lines, own, fill)


def _fill(kinds_of):
    """Per part the kinds with every 255 (a vertex on no covered run: a part's end a hair past its run's) its previous
    vertex's kind, a leading run of them 2 (a vertex between two runs of one range reads the record's own answer,
    SqStroke::run_at: a gap's next to a gap). Copies."""
    out = []
    for k in kinds_of:
        kinds = np.array(k, copy=True)
        for j in range(len(kinds)):
            if kinds[j] == 255:
                kinds[j] = kinds[j - 1] if j > 0 and kinds[j - 1] != 255 else 2
        out.append(kinds)
    return out


def _free_ends(lines, own, fill):
    """(695, tq259, Codex r259-roadfix #1: no silent covered end) [(part, end)] of the ends whose section is covered
    (fill there not 0) that own no record portal (own None) and that no other end of the network meets within OWN_M
    (another part's, or the same part's other end: a loop): no portal, no hole, no hand-over and no verified
    continuation (the record's portal not exported, or its point more than OWN_M off: frames, a square off the box).
    Any: the network stays on the legacy solve (builds and solve alike, _prep). A part end inside a tunnel is a
    segment joint (Overture's roads come whole in every cell, never clipped at one, and the canonical resolve reads the
    cells of every part's ends), so its continuation is in the network; past TUNNEL_CANON_CELLS a part may be missing:
    the fallback is right there."""
    ends = [(i, e, np.asarray(ln[-1 if e else 0], np.float64)) for i, ln in enumerate(lines) if len(ln) >= 2
            for e in (0, 1)]
    out = []
    for i, e, p in ends:
        if own[i][e] is not None or int(fill[i][-1 if e else 0]) == 0:
            continue
        if not any((j, f) != (i, e) and float(dnp.hypot(float(q[0]) - float(p[0]), float(q[1]) - float(p[1]))) < OWN_M
                   for j, f, q in ends):
            out.append((i, e))
    return out


def builds(store, comp, pool):
    """(T1 r4) Does the record build the network comp (solve not None for a dry one)? A fallback (a short or failed
    square, an unmatched vertex) stays on the legacy solve, so the grading round it takes the squares' targets as
    without the record, as round a wet one (TunnelProfiles.feature_legacy, roadsys.pins_near legacy)."""
    return _prep(store, comp, pool, count=False) is not None


def solve(store, comp, pool, ground=None):
    """{part key: (floor (k,) store frame, sections, subs, holes, joints)} for the network comp (TunnelProfiles' pool),
    or None for the legacy solve. subs[n] = (kind, tube height, portal ups, mouths, caps) as TunnelProfiles stages them;
    holes[n] = (reach in from the start portal, from the end portal) (0: no portal there); joints = (start, end): the
    part's ends that own no record portal (_ends), the one boundary state the hand-over, the portals, the holes and
    roads._observed_floor read."""
    import fast
    import roads
    import roadmesh
    got = _prep(store, comp, pool)
    if got is None:
        return None
    # (695, tq259: the portals, each end's owned one and the filled kinds are _prep's, the decision builds() reads too)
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

    def joined(i, at_end):
        return own[i][1 if at_end else 0] is None
    out = {}
    pre = []
    for i, k in enumerate(keys):
        feat, _tg, z, _kinds, cmin = per[i]
        kinds = fill[i]
        # ((636) a stub, a lone mapped tunnel shorter than 5 m, is drawn open: since 695 the record's own rule
        # (tunnel.rs stroke_record: one kind-0 run, no portal), so its kinds arrive 0 and its ends own no portal)
        la, lo = lls[i]
        pre.append((feat, np.asarray(sf.geodetic_to_enu(la, lo, z)[2], np.float64), kinds, cmin))
    # the portal hand-over (4.5): each portal end brought onto the ground the roads' plans grade just past it (the
    # approach the road tiles draw), lifted or dropped, the change spread along the network as the decks' are onto
    # their abutments (native/roadsys endmatch.rs): the floor meets the approach, no step at the mouth
    plist, ends_g = [], []
    for i, k in enumerate(keys):
        xy = np.asarray(pool[k][1], np.float64)[:, :2]
        plist.append((np.ascontiguousarray(xy), np.ascontiguousarray(pre[i][1], np.float64)))
        pair = []
        for at_end, (a, b) in ((False, (xy[0], xy[1])), (True, (xy[-1], xy[-2]))):
            if joined(i, at_end):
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
        d = lines[i]
        feat, floor, kinds, cmin = pre[i]
        secs = _runs(kinds)
        xy = np.asarray(pool[k][1], np.float64)[:, :2]
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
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
            # a portal: next to a daylight gap, or the part's end that owns a record portal (_ends)
            gap0, gap1 = n > 0 and secs[n - 1][2] == 0, n + 1 < len(secs) and secs[n + 1][2] == 0
            end0, end1 = n == 0 and not joined(i, False), n == len(secs) - 1 and not joined(i, True)
            m0, m1 = gap0 or end0, gap1 or end1
            # each portal's hole reach, the record's: a part end's its owned portal's; a gap's its nearest gap mouth of
            # this feature (none there, e.g. the gap's mouth in a square off this network's box: the tube's whole
            # cover decides, as the record's rule would)
            hr = []
            for on, gap, at, e in ((m0, gap0, a, 0), (m1, gap1, b, 1)):
                h = 0.0
                if on and not gap:
                    h = float(own[i][e])
                elif on:
                    g_ = _gap_reach(mouths, feat, d[at])
                    h = float(g_) if g_ is not None else float(min(s[b] - s[a], 60.0))
                hr.append(h)
            ups = []
            for near in (s[a:b + 1] <= s[a] + roads.PORTAL_LOOK_M, s[a:b + 1] >= s[b] - roads.PORTAL_LOOK_M):
                cv = float(np.max(cover[a:b + 1][near])) if near.any() else th
                ups.append(float(np.clip(cv + roads.PORTAL_GROUND_M - th, roads.PORTAL_UP_MIN, roadmesh.PORTAL_FRAME)))
            caps = None
            if kd == 1:
                caps, ups = store._road_caps(xy[a:b + 1], floor[a:b + 1], th, ups, (m0, m1), spec.width, ground)
            subs[n] = (kd, th, ups, (m0, m1), caps)
            holes[n] = (hr[0], hr[1])
        out[k] = (floor, secs, subs, holes, (joined(i, False), joined(i, True)))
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
