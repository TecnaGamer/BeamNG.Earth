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

KERNEL = 637                # earthfast roadsys_square(tunnels=), roadsys_tunnel_kinds / _mouths, tunnel_record_holes (631: mouths dig the approach; 636: lids under a road over the tube kept; 637: tunnel_lines, roadsys_pins_legacy)
JOIN_M = 2.0                # m: two parts' ends this close are one joint of the network (no portal there)
MOUTH_NEAR_M = 6.0          # m a record portal may lie from a section's end vertex to be that end's
PORTAL_FACE_COS = 0.5       # (694, tq257) a record portal faces out of a part's end when its outward way is within 60 deg of the part's (_joints)
HOLE_MARGIN_M = 0.5         # m round the tube's footprint the holes reach (tunnel plan 4.4)
HOLE_OVER_M = 1.0           # m: a square is kept where the vault top + this is under all its corners' ground
END_PAST_M = 0.5            # m past a portal end the approach's graded ground is read (the hand-over)
STUB_M = 5.0                # (636) m: a lone mapped tunnel shorter than this is drawn open (solve)
WAY_STEP_M = 2.0            # (r4) m between the ground samples of the covered-way test (_covered_way)
STATS = {"networks": 0, "parts": 0, "fallback": 0, "no_square": 0, "unmatched": 0, "wet": 0, "covered_way": 0}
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


def _out_way(line, at_end):
    """The unit way out of a part's line at one end (from its last vertex that is not at the end point), or None."""
    p = line[-1] if at_end else line[0]
    for q in (line[::-1] if at_end else line)[1:]:
        dv = p - q
        n = float(dnp.hypot(dv[0], dv[1]))
        if n > 1e-9:
            return dv / n
    return None


def _joints(lines, feats, mouths):
    """(694, tq257, Codex r238b #5) [(start joined, end joined)] per part of a network (lines in the region frame, each
    part's map feature, the record's portals roadsys_tunnel_mouths gives): an end is a joint (no portal, no hole, no
    hand-over: solve's stub rule, hand-over and portals read this one answer) when another part's end lies within JOIN_M
    of it AND the record puts no portal there. The record's portal at that end: one of the part's feature within
    MOUTH_NEAR_M (the radius solve's hole lookup reads it from) facing out of it (PORTAL_FACE_COS). The record's own
    continuity (square.rs tunnel_goes_on) decides: a perpendicular part sharing the end point is not the tunnel going
    on, and the portal and its hole the record emits there stay. An end no part meets is a portal, as before (the
    record's portal may lie off this square's strokes: solve's hole fallback)."""
    ends = [(np.asarray(ln[0], np.float64), np.asarray(ln[-1], np.float64)) for ln in lines]
    out = []
    for i, ln in enumerate(lines):
        pair = []
        for e, at_end in ((0, False), (1, True)):
            p = ends[i][e]
            met = any(j != i and float(dnp.hypot(*(q - p))) < JOIN_M for j, pr in enumerate(ends) for q in pr)
            if met:
                w = _out_way(np.asarray(ln, np.float64), at_end)
                for mx, my, dx, dy, _reach, f in mouths:
                    if (f == feats[i] and float(dnp.hypot(mx - p[0], my - p[1])) < MOUTH_NEAR_M and w is not None
                            and float(dx) * float(w[0]) + float(dy) * float(w[1]) > PORTAL_FACE_COS):
                        met = False
                        break
            pair.append(met)
        out.append(tuple(pair))
    return out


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
    """solve's record reads for the network comp: (keys, lls, lines, sqs, [(feat, tangents, z, kinds, cmin)]), or None
    when the record does not build it (the legacy solve: a covered way at the street's level (_covered_way), a square
    not at hand, a vertex on no stroke of its feature, a floor not finite). One test for the solve and for the grading's legacy targets (builds), so the two never differ."""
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
    return keys, lls, lines, sqs, per


def builds(store, comp, pool):
    """(T1 r4) Does the record build the network comp (solve not None for a dry one)? A fallback (a short or failed
    square, an unmatched vertex) stays on the legacy solve, so the grading round it takes the squares' targets as
    without the record, as round a wet one (TunnelProfiles.feature_legacy, roadsys.pins_near legacy)."""
    return _prep(store, comp, pool, count=False) is not None


def solve(store, comp, pool, ground=None):
    """{part key: (floor (k,) store frame, sections, subs, holes)} for the network comp (TunnelProfiles' pool), or None
    for the legacy solve. subs[n] = (kind, tube height, portal ups, mouths, caps) as TunnelProfiles stages them;
    holes[n] = (reach in from the start portal, from the end portal) (0: no portal there)."""
    import fast
    import roads
    import roadmesh
    got = _prep(store, comp, pool)
    if got is None:
        return None
    keys, lls, lines, sqs, per = got
    sf = store.frame
    mouths = fast._ef.roadsys_tunnel_mouths(sqs)
    # the network's joints (no portal, no hole there): part ends another part's end meets where the record puts no
    # portal (_joints, Codex r238b #5: one answer for the stub rule, the hand-over and the portals)
    jn = _joints(lines, [p[0] for p in per], mouths)

    def joined(i, at_end):
        return jn[i][1 if at_end else 0]
    out = {}
    pre = []
    for i, k in enumerate(keys):
        d = lines[i]
        feat, _tg, z, kinds, cmin = per[i]
        kinds = kinds.copy()
        # a vertex on no covered run (a part's end a hair past its run's): its neighbour's kind
        for j in range(len(kinds)):
            if kinds[j] == 255:
                kinds[j] = kinds[j - 1] if j > 0 and kinds[j - 1] != 255 else 2
        # (636) a stub (a mapped tunnel shorter than STUB_M that no other part of the network goes on from: a garage
        # ramp's mouth in a building's wall, Milchbuck's) is drawn open, as the old solve drew it: a lid's box stood
        # 3.3 m over the service roads round it (T5's building passages and access rule draw these)
        if not joined(i, False) and not joined(i, True) and float(dnp.hypot(*np.diff(d, axis=0).T).sum()) < STUB_M:
            kinds[:] = 0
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
            # a portal: next to a daylight gap, or the part's end that no other part of the network goes on from
            m0 = (n > 0 and secs[n - 1][2] == 0) or (n == 0 and not joined(i, False))
            m1 = (n + 1 < len(secs) and secs[n + 1][2] == 0) or (n == len(secs) - 1 and not joined(i, True))
            # each portal's hole reach, the record's (its nearest portal of this feature)
            hr = []
            for on, at in ((m0, a), (m1, b)):
                h = 0.0
                if on:
                    best = None
                    for mx, my, _dx, _dy, reach, f in mouths:
                        dd = float(dnp.hypot(mx - d[at][0], my - d[at][1]))
                        if f == feat and dd < MOUTH_NEAR_M and (best is None or dd < best[0]):
                            best = (dd, reach)
                    # (no record portal there: a part end the record joins to a ground road off this square's
                    # strokes; the tube's whole cover decides, as the record's rule would)
                    h = float(best[1]) if best is not None else float(min(s[b] - s[a], 60.0))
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
