"""server/roads.py's bridge deck profiles in Python (the tie of a branch to its deck, the vertical curve, the path and
branch solvers, the easing), unchanged from 55183a9a4, before the Rust ports (PR #2381): the reference of
test_bridgecurve_port.py. Never imported by the server. What stayed in Python or was a kernel already comes from
roads.py; _follow_held is one of these: its kernel (deck_follow_held) shares its body with the port of the tie."""
import math

import numpy as np

import dnp
from roads import (APPROACH_GRADE, AT_GRADE_M, AT_GRADE_REACH_M, CHORD_KINK, CHORD_SHELF_M, CHORD_TOL, DECK_CLEAR,
                   DECK_CLEAR_REACH_M, DECK_CREST_R, DECK_CURVE_K, DECK_CURVE_KMIN, DECK_CURVE_MIN, DECK_CURVE_STEP,
                   DECK_DESIGN_GRADE, DECK_EASE_M, DECK_GRADE, DECK_K_GRADE, DECK_K_OVER_M, DECK_K_RUNGS,
                   DECK_K_SPEED, DECK_MAX_GRADE, DECK_ROAD_CLEAR, DECK_ROAD_HALF, DECK_SIGMA, DECK_SIGMA_MAX,
                   DECK_SIGMA_SHARE, DECK_STEEP_GRADE, DECK_WELD_ON, END_STEP_RUN_M, LIFT_EASE_M, LIFT_END_GRADE,
                   LIFT_GRADE, PIN_M, TIE_EASE_GRADE, TIE_EASE_MIN_M, TIE_JOIN_M, TIE_MEASURED_M, TIE_MEET_M,
                   TIE_STEP_M, TIE_TOUCH_M, TURN_BACK_COS, TURN_LOOK_M, _EndJoin, _chain_graph, _curve_crossings,
                   _curve_deck, _road_crossing, _weld, bridge_profile_mode)
from roads import log


def _dijkstra(adj, seeds):
    """Shortest distances along the chain from seeds {node: start distance}."""
    import heapq
    d = np.full(len(adj), np.inf)
    q = []
    for n, d0 in seeds.items():
        if d0 < d[n]:
            d[n] = d0
            q.append((d0, n))
    heapq.heapify(q)
    while q:
        dd, u = heapq.heappop(q)
        if dd > d[u]:
            continue
        for v, w in adj[u]:
            if dd + w < d[v]:
                d[v] = dd + w
                heapq.heappush(q, (dd + w, v))
    return d


def _tie_beside(lines, zs, specs, measured=None, levelled=None):
    """zs with each branch (a ramp, else the narrower part) that leaves or joins another part (its end on that part's
    deck) held at
    that part's height while their slabs are joined (TIE_*), eased into its own profile after. lines: (k, >= 2) per
    part, zs: heights per point, specs: their Specs, levelled: whether a part has its height beside the others already
    (a tunnel's arms, _measured_joints: kept). Pure."""
    zs = [np.asarray(z, np.float64).copy() for z in zs]
    pts = [np.asarray(ln, np.float64)[:, :2] for ln in lines]
    n = len(pts)
    arcs = [np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(p, axis=0).T))] if len(p) >= 2 else np.zeros(len(p)) for p in pts]

    def project(j, q):
        """(distance, height) of q on part j's line."""
        P, ab = pts[j][:-1], np.diff(pts[j], axis=0)
        t = np.clip(((q - P) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-12), 0.0, 1.0)
        near = P + t[:, None] * ab
        d = dnp.hypot(*(q - near).T)
        k = int(np.argmin(d))
        return float(d[k]), float(zs[j][k] + t[k] * (zs[j][k + 1] - zs[j][k]))

    own = [z.copy() for z in zs]
    held = np.zeros(2 * n, bool)            # the ends held at another part's height (2 i, its last point 2 i + 1)

    def fixed(i, e, j):
        """Whether end e of part i keeps its own height when i is held at part j's: an abutment (the road going on
        on the ground from it) or a joint with another part (that part goes on at i's height there); only an end on
        j's own deck and on nothing else follows j."""
        p = pts[i][e]
        for k in range(n):
            if k in (i, j) or len(pts[k]) < 2:
                continue
            if min(dnp.hypot(*(pts[k][0] - p)), dnp.hypot(*(pts[k][-1] - p))) <= 1.0:
                return True
        return project(j, p[None])[0] > float(specs[j].width) / 2 + 1.0

    for i in range(n):
        if len(pts[i]) < 2 or (levelled is not None and levelled[i]):
            continue
        wi = float(specs[i].width)
        for e in (0, -1):
            p = pts[i][e]
            best = None
            for j in range(n):
                if j == i or len(pts[j]) < 2:
                    continue
                wj = float(specs[j].width)
                # (its end on the other's deck: at its end, or a few metres off it, where the map starts a ramp beside
                # its road rather than on its joint: I-95 northbound by the Middle Branch, 2.2 m off, their slabs
                # overlapping 0.2 m apart in height)
                if project(j, p[None])[0] > wj / 2 + 1.0:
                    continue
                branch = (getattr(specs[i], "link", False) and not getattr(specs[j], "link", False)) or \
                    (getattr(specs[i], "link", False) == getattr(specs[j], "link", False) and wi < wj - 0.5)
                if not branch:
                    continue
                # the part it runs beside from the fork (of the parts at it: the nearest ~15 m along)
                a = 15.0 if e == 0 else arcs[i][-1] - 15.0
                q = np.array([dnp.interp(a, arcs[i], pts[i][:, 0]), dnp.interp(a, arcs[i], pts[i][:, 1])])
                d, _ = project(j, q[None])
                if best is None or d < best[0]:
                    best = (d, j, wj)
            if best is None:
                continue
            _, j, wj = best
            # (its other end an abutment or a joint: held no nearer it than its ease back to its own profile takes,
            # its own height there kept. A ramp beside its road the whole way from the fork to its abutment had been
            # held at the road's height to its very start, 4.9 m over the ground road going on from it (MLK
            # Boulevard by I-395, Baltimore); another to its joint with the next part, a 6.9 m step there)
            far = fixed(i, -1 - e, j)
            order = range(len(pts[i])) if e == 0 else range(len(pts[i]) - 1, -1, -1)
            s0 = arcs[i][0 if e == 0 else -1]
            sep, delta = None, 0.0
            s_far = arcs[i][-1 if e == 0 else 0]
            for k in order:
                d, zj = project(j, pts[i][k][None])
                if d - (wi + wj) / 2 >= TIE_JOIN_M:
                    sep = k
                    break
                if abs(zj - zs[i][k]) > (TIE_MEASURED_M if measured is not None and measured[i]
                                         else 2.0 + abs(arcs[i][k] - s0) * 0.1):
                    sep = k                             # (another level: stacked, not side by side)
                    break
                if far and abs(s_far - arcs[i][k]) < max(TIE_EASE_MIN_M, abs(zj - own[i][k]) / TIE_EASE_GRADE):
                    sep = k
                    break
                delta = zj - zs[i][k]
                zs[i][k] = zj
                if k == order[0]:
                    held[2 * i + (e != 0)] = True
            if sep is None or abs(delta) < 1e-3:
                continue
            ss = arcs[i][sep]
            span = max(TIE_EASE_MIN_M, abs(delta) / TIE_EASE_GRADE)
            if far:
                span = min(span, max(abs(s_far - ss), 1e-3))
            for k in order:
                along = abs(arcs[i][k] - ss)
                if (e == 0 and k < sep) or (e == -1 and k > sep):
                    continue
                if along >= span:
                    break
                zs[i][k] += delta * (1.0 - along / span)
    return _follow_held(pts, zs, own, held, levelled)


def _follow_held(pts, zs, own, held, levelled=None):
    """zs with each deck that goes on from a held end (held (2 n,): _tie_beside's ends at another part's height; own:
    the heights before it) at that height there too, fading into its own profile (earthfast.deck_follow_held,
    decks.rs); one that has its height beside the others already (levelled, _tie_beside's) keeps it. Pure."""
    import fast
    if not held.any():
        return zs
    fast.require(708, "deck_follow_held")
    off = np.r_[0, np.cumsum([len(p) for p in pts])].astype(np.int64)
    z = fast._ef.deck_follow_held(np.ascontiguousarray(np.concatenate(pts)), off, np.concatenate(zs),
                                  np.concatenate(own), held,
                                  np.array([TIE_TOUCH_M, TIE_MEET_M, TIE_STEP_M, TIE_EASE_GRADE, TIE_EASE_MIN_M]))
    return [zs[k] if levelled is not None and levelled[k] else z[a:b] for k, (a, b) in enumerate(zip(off[:-1], off[1:]))]


def _curve_grade(lines, zs):
    """The steepest grade (rise / run) between consecutive points of any part of a deck profile. Pure."""
    g = 0.0
    for ln, z in zip(lines, zs):
        if len(ln) < 2:
            continue
        run = np.maximum(dnp.hypot(*np.diff(np.asarray(ln, np.float64)[:, :2], axis=0).T), 0.5)
        g = max(g, float(np.max(np.abs(np.diff(np.asarray(z, np.float64))) / run)))
    return g


def _end_step(lines, zs):
    """The steepest grade over a deck's first or last END_STEP_RUN_M at a free end (an abutment: no other part ends
    within 0.75 m), where a curve that cannot meet its end leaves a step. Over its first segment alone, 0.59 m long on
    one of the Shuto's 76 parts, 1 m of ground there chose between the curve and the ground envelope for the whole
    chain, 23 m apart over 4 km (2026-11-17). Pure."""
    ends = [np.asarray(ln, np.float64)[k, :2] for ln in lines for k in (0, -1)]
    g = 0.0
    for ln, z in zip(lines, zs):
        ln = np.asarray(ln, np.float64)
        if len(ln) < 2:
            continue
        z = np.asarray(z, np.float64)
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln[:, :2], axis=0).T))]
        run = max(min(END_STEP_RUN_M, float(s[-1])), 0.5)
        for a in (0, -1):
            if sum(dnp.hypot(*(e - ln[a, :2])) < 0.75 for e in ends) > 1:
                continue
            zr = float(dnp.interp(run, s, z)) if a == 0 else float(dnp.interp(s[-1] - run, s, z))
            g = max(g, abs(zr - float(z[a])) / run)
    return g


def deck_profile_once(lines, ground_fn, crossings=(), clear=None, grade=None, lift=None, n_road=None, levels=None,
                      pins=None, curve=True, crest=None, fast=False):
    """Deck heights (one array per part) of a bridge chain: deck_heights between the abutments, at
    least `lift` over the ground under it, and at least `clear` over each crossing road below
    ((part index, arc m, road height)), the requirement falling at `grade` along the chain; then
    smoothed per part with its end heights kept. A road crossing (the first n_road crossings, default all, without
    their own clearance) by an abutment the deck cannot get AT_GRADE_M over is a junction at grade: the deck
    meets the road's height there. Pure given ground_fn(xy (m, 2)) -> heights."""
    clear = DECK_ROAD_CLEAR if clear is None else clear
    grade = DECK_GRADE if grade is None else grade
    lift = DECK_CLEAR if lift is None else lift
    # (curve mode for a deck that clears something; one over nothing but the ground keeps the ground envelope's rounded
    # crest: Lombard Street, Baltimore's deck over its embankment, test_no_step_onto_a_steep_abutment)
    if curve and lines and bridge_profile_mode() == "curve" and len(crossings):
        got = deck_curve(lines, ground_fn, _curve_crossings(crossings, n_road, levels), (), clear, lift, pins=pins,
                         crest=crest, fast=fast)
        if got is not None:
            g = _curve_grade(lines, got)
            if g <= DECK_STEEP_GRADE or _end_step(lines, got) <= DECK_STEEP_GRADE:
                return got
            # (a curve steeper than that may not meet its ends: a "bridge" mapped along a hillside stepped 40 m at
            # its abutment, GitHub #382 near Tata. The ground envelope's profile when it is the gentler one)
            old = deck_profile_once(lines, ground_fn, crossings, clear, grade, lift, n_road, levels, pins, False, crest,
                                    fast)
            return got if not old or _end_step(lines, got) <= _end_step(lines, old) + 0.05 else old
    zs = deck_heights(lines, ground_fn, pins)
    if not zs:
        return zs
    nodes, edges, _ = _chain_graph(lines)
    allxy = np.concatenate([ln[:, :2] for ln in lines])
    gz = np.asarray(ground_fn(allxy), np.float64)
    deg = np.zeros(len(nodes), int)
    for a, b, _ in edges:
        deg[a] += 1
        deg[b] += 1
    deg = _pin(nodes, deg, pins)
    # no steeper than DECK_MAX_GRADE from an abutment: a short bridge over a road cannot reach full
    # headroom (2026-10-11: such decks became steep wedges, "walls" in the user's screenshot)
    import fast
    fast.require(574, "deck_constraints")
    abut = [(node, z) for k, (a, b, _) in enumerate(edges) for node, z in ((a, zs[k][0]), (b, zs[k][-1]))
            if deg[node] == 1 and np.isfinite(z)]
    rows = [(cr[0], cr[1], cr[2], cr[3] if len(cr) > 3 and cr[3] is not None else clear,
             _road_crossing(cr), cr[4] if len(cr) > 4 and levels is not None else None) for cr in crossings]
    bounds = fast._ef.deck_constraints(len(nodes), [(a, b) for a, b, _ in edges], [s for _, _, s in edges], abut,
                                       levels if levels is not None else [0.] * len(edges), rows,
                                       len(crossings) if n_road is None else n_road,
                                       (DECK_MAX_GRADE, DECK_STEEP_GRADE, grade, DECK_CLEAR_REACH_M,
                                        AT_GRADE_REACH_M, AT_GRADE_M))
    cap, steep, req = map(list, zip(*bounds))
    # the caps (from an abutment, from a junction at grade) never under the straight line between the abutments: two
    # abutments further apart in height than DECK_MAX_GRADE allows had the higher one pulled under its own road, a
    # step onto the deck (0.9 m up onto the I-20 bridge near Temple, GA, once its approaches were raised, 2026-10-20)
    cap = [np.where(np.isfinite(z), np.maximum(c, z), c) for c, z in zip(cap, zs)]
    out, k0 = [], 0
    for k, (z, (a, b, s)) in enumerate(zip(zs, edges)):
        # Meet the graded approach exactly. A constant skin allowance right up
        # to a pinned abutment otherwise restores a small lip after smoothing.
        blend = np.ones(len(z))
        for distance in ([s] if deg[a] == 1 else []) + ([s[-1] - s] if deg[b] == 1 else []):
            u = np.clip(distance / DECK_SIGMA, 0.0, 1.0)
            blend = np.minimum(blend, u * u * (3.0 - 2.0 * u))
        g = gz[k0:k0 + len(z)] + lift * blend
        k0 += len(z)
        if not np.isfinite(z).all():
            out.append(z)
            continue
        # ground standing over a cap raises it, falling at DECK_MAX_GRADE either way: capped from its abutment, a deck
        # met a steep embankment's ground in a step where the ground took over (0.86 m in 4 m onto Lombard Street's
        # east abutment in Baltimore, the bridge's map line ending down the embankment; cars stopped dead, 2026-10-20)
        # the floor: the ground rounded over its peaks (a vertical curve of DECK_CREST_R), so a deck smoothed under a
        # sharp peak and floored there has no spike
        g = np.maximum(g, _ground_envelope(s, g, 0.0, 1.0 / (2.0 * DECK_CREST_R)))
        cap[k] = np.maximum(cap[k], _ground_envelope(s, g, DECK_MAX_GRADE))
        # ... but never steeper than DECK_STEEP_GRADE off an abutment where the ground under it is lower (nor under
        # the straight line between the abutments): raised by the ground 90 m off at the far, 10 m higher abutment, a
        # water clearance stood the New York Thruway's deck over the Vloman Kill 5 m up in its first 3.6 m, a wall an
        # AI car hit at 65 mph (2026-10-27)
        cap[k] = np.minimum(cap[k], np.maximum(np.maximum(steep[k], g), np.where(np.isfinite(z), z, -np.inf)))
        zz = np.maximum(np.minimum(np.maximum(z, req[k]), cap[k]), g)
        if deg[a] == 1:                         # an abutment keeps the ground's height
            zz[0] = z[0]
        if deg[b] == 1:
            zz[-1] = z[-1]
        if len(zz) > 3:
            # no sag between two higher points (the Queensboro Bridge dipped 7 m over Roosevelt Island between its
            # channel spans: one arch in life, 2026-10-18), within the caps
            zz = np.maximum(np.minimum(_no_sag(s, zz), np.maximum(cap[k], zz)), zz)
            step = s[-1] / (len(s) - 1)
            sigma = float(np.clip(s[-1] / DECK_SIGMA_SHARE, DECK_SIGMA, DECK_SIGMA_MAX))   # a long deck: a long curve
            sm = np.minimum(_smooth_pinned(zz, step, sigma), cap[k])   # no hump over an at-grade junction
            # Smoothing is aesthetic: it must not remove feasible structural headroom.
            # Keep the abutment/grade cap, rather than turning a short bridge into a wall.
            floor = np.maximum(np.minimum(req[k], cap[k]), g)
            zz = np.maximum(sm, floor)
            zz[0], zz[-1] = sm[0], sm[-1]
            zz = _curve_deck(s, zz, floor, cap[k], None if crest is None else crest[k])
        out.append(zz)
    return _weld(edges, out) if DECK_WELD_ON else out


def _simple_path(lines, graph=None):
    """[(edge index, reversed)] in order along the chain if the parts form one open path, else None."""
    nodes, edges, adj = _chain_graph(lines) if graph is None else graph
    deg = np.zeros(len(nodes), int)
    for a, b, _ in edges:
        deg[a] += 1
        deg[b] += 1
    ends = np.flatnonzero(deg == 1)
    if len(ends) != 2 or deg.max() > 2 or len(edges) != len(nodes) - 1:
        return None
    at, used, order = int(ends[0]), set(), []
    while len(order) < len(edges):
        for k, (a, b, _) in enumerate(edges):
            if k in used or at not in (a, b):
                continue
            used.add(k)
            order.append((k, at == b and a != b))
            at = a if at == b else b
            break
        else:
            return None
    return order


def _chord(s, g, need, z0, zL, g0, gL, max_grade, cap=None):
    """curve_profile's straight line or single parabola between the abutments (see there), or None. Pure."""
    L = float(s[-1])
    if L <= 0:
        return None
    t = s / L
    line = z0 + (zL - z0) * t
    gl = (zL - z0) / L
    if abs(gl) > max_grade:
        return None
    p = 4.0 * t * (1.0 - t)
    # (where the ground stands within CHORD_SHELF_M of it, an abutment's shelf, nothing under it is to be cleared: the
    # crossing's +-DECK_CLEAR_REACH_M corridor reached over the abutments of a 24 m overpass)
    on = g >= line - CHORD_SHELF_M
    shelf = (np.cumsum(~on) == 0) | (np.cumsum((~on)[::-1])[::-1] == 0)     # (from each end, while on it)
    if shelf.all():
        shelf[:] = False
    short = np.maximum(np.where(shelf, -np.inf, need - CHORD_TOL - line), g - line)
    h = 0.0
    inner = p > 1e-6
    if (short[~inner] > 1e-6).any():
        return None
    if (short[inner] > 0).any():
        h = float(np.max(short[inner] / p[inner]))
    # its grade out of each abutment, against the approach's there
    if abs(gl + 4.0 * h / L - g0) > CHORD_KINK or abs(gl - 4.0 * h / L - gL) > CHORD_KINK             or 4.0 * h / L > CHORD_KINK or abs(gl) + 4.0 * h / L > max_grade:
        return None
    z = line + h * p
    if cap is not None and not bool(np.all(z <= np.asarray(cap) + 1e-6)):
        return None
    return z


def curve_profile(s, g, req, z0, zL, g0=0.0, gL=0.0, max_grade=None, lift=None, iters=20, cap=None, crest_r=None):
    """One deck line's heights on a uniform grid s (0..L): from z0 to zL (the abutments), meeting the
    approach grades g0 (dz/ds just before s=0) and gL (just after L); at least req (the clearances) where
    the grade cap lets it, reached and left at DECK_DESIGN_GRADE (no steeper than max_grade from either end), joined by parabolic
    vertical curves; never below g + lift nor the straight line between the abutments; under cap (m, per point: a
    junction at grade's) where given. crest_r: the crest radius (m) the deck's road's design speed asks (DECK_K_SPEED:
    tried before today's curves). Pure."""
    max_grade = DECK_MAX_GRADE if max_grade is None else max_grade
    lift = DECK_CLEAR if lift is None else lift
    s = np.asarray(s, np.float64)
    L = s[-1]
    floor = np.asarray(g, np.float64) + lift
    req = np.maximum(np.asarray(req, np.float64), floor)
    cap = np.minimum(np.minimum(z0 + max_grade * s, zL + max_grade * (L - s)),
                     np.inf if cap is None else cap)        # (and under a junction at grade's own cap)
    line = z0 + (zL - z0) * s / max(L, 1e-9)    # never under the straight line between the abutments
    # the straight line between the abutments, or one parabola over it rising at most CHORD_KINK more steeply out of
    # each abutment, when that clears everything (the requirements within CHORD_TOL: they carry 0.21 m of margin;
    # the ground itself, which it may rest on) and meets both approaches within CHORD_KINK. The curve's floor stood
    # DECK_CLEAR over the approach ground beside each abutment and its smoothing crowned a 24 m overpass by 0.2-0.3 m
    # (I-275 by the Sunshine Skyway, 2026-10-27: "it just has a HUMP in the middle that's not necessary")
    chord = _chord(s, np.asarray(g, np.float64), np.asarray(req, np.float64) - lift, z0, zL, g0, gL, max_grade, cap)
    if chord is not None:
        return chord
    want = np.minimum(np.maximum(req, line), cap)
    want[0], want[-1] = z0, zL
    step = L / max(len(s) - 1, 1)
    # every curve length from long to the shortest allowed: of those holding the clearance (within 5 cm)
    # the one that rises least above what is needed (a long curve over a short clearance stretch had to
    # be lifted 14 m over the Fremont Bridge's 58 m), else the one falling least short
    best = None
    # (0.12 is the last: from there on DECK_CURVE_KMIN sets the length, and a shorter try is the same curve again)
    for kf in (1.0, 0.5, 0.25, 0.12):
        z = _curve_try(s, want, cap, z0, zL, g0, gL, step, L, DECK_CURVE_K * kf, iters)
        short = float(np.max(want - z))
        over = float(np.max(z) - np.max(want))
        key = (0, over) if short <= 0.05 else (1, short)
        if best is None or key < best[0]:
            best = (key, z)
    if DECK_K_SPEED and crest_r is not None and np.isfinite(crest_r):
        # (the design speed's longer curves first: the first holding what today's best holds, no more than
        # DECK_K_OVER_M higher nor DECK_K_GRADE steeper; today's best when none does)
        top = float(np.max(best[1]))
        ds = np.maximum(np.diff(s), 1e-9)
        steep = float(np.max(np.abs(np.diff(best[1]) / ds))) if len(s) > 1 else 0.0
        for r in [crest_r * f for f in DECK_K_RUNGS if crest_r * f > DECK_CURVE_K]:
            z = _curve_try(s, want, cap, z0, zL, g0, gL, step, L, r, iters)
            short = float(np.max(want - z))
            if (short <= 0.05 or (best[0][0] == 1 and short <= best[0][1])) and float(np.max(z)) <= top + DECK_K_OVER_M \
                    and float(np.max(np.abs(np.diff(z) / ds))) <= steep + DECK_K_GRADE:
                log.debug("deck curve: R %.0f m (design speed's crest %.0f m)", r, crest_r)
                best = (None, z)
                break
    z = best[1].copy()
    return _lift_smooth(s, z, floor)                # the abutments stay on the approach road


def _tents(s, z, grade):
    """max over points i of z_i - grade * |s - s_i|: every requirement reached at `grade` and left at it
    (the deck rides low where nothing is under it, then climbs to what it must clear; earthfast.deck_tents). Pure."""
    import fast
    fast.require(141, "deck_tents")
    return fast._ef.deck_tents(np.ascontiguousarray(s, np.float64), np.ascontiguousarray(z, np.float64), float(grade))


def _curve_try(s, want, cap, z0, zL, g0, gL, step, L, K, iters):
    raise_ = np.zeros(len(s))
    z = want
    for _ in range(iters):
        pts = want + raise_
        pts[0], pts[-1] = z0, zL
        hull = np.minimum(_tents(s, pts, DECK_DESIGN_GRADE), cap)
        gr = np.diff(hull) / np.maximum(np.diff(s), 1e-9)
        # the whole crest's change (close hull corners act as one curve), or an end's
        A = max(float(np.max(gr) - np.min(gr)), abs(gr[0] - g0), abs(gr[-1] - gL))
        W = float(np.clip(K * A, max(DECK_CURVE_MIN, DECK_CURVE_KMIN * A), max(DECK_CURVE_MIN, 0.8 * L)))
        n = max(int(round(W / step)) | 1, 1)
        r = n // 2
        ext = np.r_[z0 - g0 * step * np.arange(r, 0, -1), hull, zL + gL * step * np.arange(1, r + 1)]
        sm = dnp.convolve(ext, np.ones(n) / n, mode="valid") if r else hull.copy()
        sm = sm + (z0 - sm[0]) + ((zL - sm[-1]) - (z0 - sm[0])) * (s / max(L, 1e-9))
        z = sm
        short = want - z
        short[0] = short[-1] = 0.0
        if short.max() <= 0.02:
            break
        # (not where the grade cap holds want down: no raise reaches it there, and raising it again and again
        # tented a 5 m hump past the cap onto the Vincent Thomas Bridge's span, 2026-10-28)
        raise_ += np.maximum(short, 0.0)
    return z


def _path_curve(lines, order, ground_fn, crossings, spans, clear, lift, max_grade, crest=None, ends=(None, None)):
    """curve_profile along one path of parts (order: [(part, reversed)]). ends: per end None (an abutment:
    the ground's height, the approach grade from the ground beyond it) or (z, grade dz/ds arriving) (a
    junction with a part already solved). Returns {part: heights}, the path's polyline (m, 2), its grid s,
    heights z. None if degenerate."""
    pts, off, info = [], 0.0, {}
    for k, rev in order:
        ln = np.asarray(lines[k], np.float64)[:, :2]
        a = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
        info[k] = (off, rev, a)
        seq = ln[::-1] if rev else ln
        pts.append(seq if not pts else seq[1:])
        off += a[-1]
    P = np.concatenate(pts)
    S = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(P, axis=0).T))]
    L = S[-1]
    if L < 1.0 or len(P) < 2:
        return None
    # A rotation can put an integral length a few ulps above its metre station.
    n = max(int(math.ceil(L / DECK_CURVE_STEP - 1e-9)), 2)
    s = np.linspace(0.0, L, n + 1)
    xy = np.c_[dnp.interp(s, S, P[:, 0]), dnp.interp(s, S, P[:, 1])]

    def to_s(k, arc):
        o, rev, a = info[k]
        return o + (a[-1] - arc if rev else arc)
    t0 = (P[0] - P[1]) / max(dnp.hypot(*(P[0] - P[1])), 1e-9)
    t1 = (P[-1] - P[-2]) / max(dnp.hypot(*(P[-1] - P[-2])), 1e-9)
    out_pts = np.array([P[0] + t0 * 12.0, P[-1] + t1 * 12.0])
    gz = np.asarray(ground_fn(np.r_[xy, out_pts]), np.float64)
    g, go = gz[:len(s)], gz[len(s):]
    if ends[0] is None:
        z0, g0 = float(g[0]), float(np.clip((g[0] - go[0]) / 12.0, -APPROACH_GRADE, APPROACH_GRADE))
    else:
        z0, g0 = ends[0]
    if ends[1] is None:
        zL, gL = float(g[-1]), float(np.clip((go[1] - g[-1]) / 12.0, -APPROACH_GRADE, APPROACH_GRADE))
    else:
        zL, gL = ends[1]
    req = g + lift
    junction = np.full(len(s), np.inf)
    for cr in crossings:
        k, arc, zc = cr[:3]
        own = not _road_crossing(cr)
        cl = cr[3] if len(cr) > 3 and cr[3] is not None else clear
        if k in info:
            sc = to_s(k, arc)
            # a road by an abutment the deck cannot get AT_GRADE_M over is a junction at grade (the intersection a
            # ramp climbs from: deck_profile_once's rule): no requirement, the deck leaves the road's height
            d_end = min(sc if ends[0] is None else np.inf, L - sc if ends[1] is None else np.inf)
            if not own and d_end <= AT_GRADE_REACH_M and                     min(z0, zL) + DECK_MAX_GRADE * d_end < zc + AT_GRADE_M:
                junction = np.minimum(junction, zc + DECK_MAX_GRADE * np.abs(s - sc))
                continue
            # (upstream's full-headroom corridor, DECK_CLEAR_REACH_M either side, and the curve's 5 cm acceptance
            # taken up front: the corridor came out 4 cm short, test_bridge_clearance)
            m = np.abs(s - sc) <= max(DECK_ROAD_HALF, DECK_CLEAR_REACH_M if not own else 0.0) + 1e-8
            req[m] = np.maximum(req[m], zc + cl + (0.06 if not own else 0.0))
    for k, a0, a1, zmin in spans:
        if k in info:
            x0, x1 = sorted((to_s(k, a0), to_s(k, a1)))
            m = (s >= x0 - 1e-8) & (s <= x1 + 1e-8)
            req[m] = np.maximum(req[m], zmin)
    z = curve_profile(s, g, req, z0, zL, g0, gL, max_grade, lift, cap=junction, crest_r=_path_crest(info, crest))
    out = {}
    for k, rev in order:
        o, r, a = info[k]
        out[k] = dnp.interp(o + (a[-1] - a if r else a), s, z)
    return out, xy, s, z


def _path_crest(info, crest):
    """The crest radius (m) of a path of parts (info: {part: (offset, reversed, arcs)}): its longest part's (the
    lowest index of equals), None without crest. Pure."""
    if crest is None or not info:
        return None
    k = min(info, key=lambda q: (-float(info[q][2][-1]), q))
    r = crest[k]
    return None if r is None else float(r)


def _dir_at(ln, start):
    """Unit direction (2,) out of polyline ln (k, 2+) at its start (start True: into it) or into its end, read over
    TURN_LOOK_M. Pure."""
    p = np.asarray(ln, np.float64)[:, :2]
    if not start:
        p = p[::-1]
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(p, axis=0).T))]
    t = min(TURN_LOOK_M, float(s[-1]))
    q = np.array([dnp.interp(t, s, p[:, 0]), dnp.interp(t, s, p[:, 1])])
    u = (q - p[0]) if start else (p[0] - q)
    n = float(dnp.hypot(*u))
    return u / n if n > 1e-9 else np.zeros(2)


def _deck_paths(lines, nodes, edges, need, fast_ends):
    """Rank all abutment pairs using one shortest-path tree per source abutment."""
    import fast
    fast.require(574, "deck_paths")
    tangents = [(_dir_at(ln, True), -_dir_at(ln, False)) for ln in lines] if fast_ends else None
    return fast._ef.deck_paths(len(nodes), [(a, b, s[-1], need.get(k, -np.inf))
                                            for k, (a, b, s) in enumerate(edges)], tangents, TURN_BACK_COS)


def deck_curve(lines, ground_fn, crossings=(), spans=(), clear=None, lift=None, max_grade=None, pins=None, crest=None,
               fast=False):
    """Deck heights (one array per part) of a bridge chain by curve_profile. A chain of parts in one line is
    solved as one profile; a branched chain (ramps leaving a viaduct) as its longest abutment-to-abutment
    line first, then each remaining branch from the solved deck it leaves (its height and grade there) to
    its own abutment or the deck it rejoins. None when the chain has no abutment (a closed loop). crossings:
    (part, arc m, height under it[, its own clearance]) roads and water under it (held `clear`, or their own
    clearance, over +-DECK_ROAD_HALF); spans: (part, arc from, arc to, min deck height). pins: joints at ground
    roads, split into independent abutments in the graph without moving the mapped geometry. fast: a motorway's or
    trunk's chain (FAST_DECK_ENDS): a trunk turning back at a joint comes after every other. Pure given
    ground_fn."""
    clear = DECK_ROAD_CLEAR if clear is None else clear
    lift = DECK_CLEAR if lift is None else lift
    if not lines:
        return None
    args = (ground_fn, crossings, spans, clear, lift, max_grade, crest)
    graph = _curve_graph(lines, pins)
    order = _simple_path(lines, graph)
    if order is not None:
        got = _path_curve(lines, order, *args)
        return None if got is None else [got[0][k] for k in range(len(lines))]
    nodes, edges, adj = graph
    # parts not joined at all (a chain also holds the decks crossing it, solved together for the deck-over-deck
    # rule): each joined group on its own (2026-10-19: one crossing deck sent a whole interchange to the legacy
    # profile)
    comp = list(range(len(nodes)))

    def find(a):
        while comp[a] != a:
            comp[a] = comp[comp[a]]
            a = comp[a]
        return a
    for a, b, _ in edges:
        comp[find(a)] = find(b)
    groups = {}
    for k, (a, _, _) in enumerate(edges):
        groups.setdefault(find(a), []).append(k)
    if len(groups) > 1:
        out = [None] * len(lines)
        for ks in groups.values():
            idx = {k: i for i, k in enumerate(ks)}
            sc = None if crest is None else [crest[k] for k in ks]
            sub = deck_curve([lines[k] for k in ks], ground_fn,
                             [(idx[cr[0]],) + tuple(cr[1:]) for cr in crossings if cr[0] in idx],
                             [(idx[k], a0, a1, z) for k, a0, a1, z in spans if k in idx], clear, lift, max_grade, pins,
                             sc, fast)
            if sub is None:
                sub = deck_profile_once([lines[k] for k in ks], ground_fn,
                                        [(idx[cr[0]],) + tuple(cr[1:]) for cr in crossings if cr[0] in idx], clear, None,
                                        lift, pins=pins, crest=sc, fast=fast)
                if bridge_profile_mode() == "curve" and sub is not None and any(
                        s is None for s in sub):
                    return None
            for k, z in zip(ks, sub):
                out[k] = z
        return out
    out = [None] * len(lines)
    solved = {}                                 # node -> (z, [(unit tangent arriving, grade along it)])

    def record(order, s, z, xy):
        """The solved path's nodes: their heights and the tangents / grades arriving there both ways."""
        node_s = 0.0
        seq = []
        for k, rev in order:
            a, b, es = edges[k]
            seq.append((a if not rev else b, node_s))
            node_s += es[-1]
        last_k, last_rev = order[-1]
        seq.append((edges[last_k][1] if not last_rev else edges[last_k][0], node_s))
        gr = np.gradient(z, s)
        tg = np.gradient(xy, s, axis=0)
        for nd, sn in seq:
            j = int(np.clip(np.searchsorted(s, sn), 0, len(s) - 1))
            t = tg[j] / max(dnp.hypot(*tg[j]), 1e-9)
            zz, lst = solved.get(nd, (float(dnp.interp(sn, s, z)), []))
            lst += [(t, float(gr[j])), (-t, -float(gr[j]))]
            solved[nd] = (zz, lst)

    def end_of(node, direction):
        """(z, grade arriving) for a path leaving / reaching a solved node in this unit direction."""
        z, lst = solved[node]
        t, gr = max(lst, key=lambda tg: float(dnp.dot(tg[0], direction)))
        return (z, gr)

    # the trunk: of the abutment-to-abutment paths, the one carrying the highest requirement (the span over the
    # river: solved first, so a branch never pins it low), then the longest. (2026-10-19: the Crescent City
    # Connection's river decks were branches of a longer, low line through the approaches and stayed 17 m up)
    need = {}
    for cr in crossings:
        k, zc = cr[0], cr[2]
        cl = cr[3] if len(cr) > 3 and cr[3] is not None else clear
        need[k] = max(need.get(k, -np.inf), zc + cl)
    for k, _, _, zmin in spans:
        need[k] = max(need.get(k, -np.inf), zmin)
    paths = _deck_paths(lines, nodes, edges, need, fast)
    if not paths:
        return None
    for i, order in enumerate(paths):
        k0, r0 = order[0]
        start = edges[k0][1] if r0 else edges[k0][0]
        kl, rl = order[-1]
        end = edges[kl][0] if rl else edges[kl][1]
        e0 = e1 = None
        if i:
            ln0 = np.asarray(lines[k0], np.float64)[:, :2]
            ln0 = ln0[::-1] if r0 else ln0
            d0 = (ln0[1] - ln0[0]) / max(dnp.hypot(*(ln0[1] - ln0[0])), 1e-9)
            e0 = end_of(start, d0)
            if end in solved:
                lnl = np.asarray(lines[kl], np.float64)[:, :2]
                lnl = lnl[::-1] if rl else lnl
                d1 = (lnl[-1] - lnl[-2]) / max(dnp.hypot(*(lnl[-1] - lnl[-2])), 1e-9)
                z1, g1 = end_of(end, d1)
                e1 = (z1, g1)
        got = _path_curve(lines, order, *args, ends=(e0, e1))
        if got is None:
            return None
        res, xy, s, z = got
        for k, v in res.items():
            out[k] = v
        record(order, s, z, xy)
    return out


def _ease(lines, zs, ground_fn, lift=None):
    """Each part's heights after _merge_overlaps / the deck-over-deck rounds, run through a DECK_EASE_M moving
    average on a 1 m grid with its end heights kept (a linear correction) and never under the ground + lift:
    blending a part with its neighbour where their surfaces overlap left 2.5-4.3 % grade changes between deck
    points (Steel, Broadway, 2026-10-19). Pure given ground_fn."""
    lift = DECK_CLEAR if lift is None else lift
    out = []
    for ln, z in zip(lines, zs):
        z = np.asarray(z, np.float64)
        if len(z) < 3 or not np.isfinite(z).all():
            out.append(z)
            continue
        xy = np.asarray(ln, np.float64)[:, :2]
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
        L = s[-1]
        n = int(round(DECK_EASE_M))
        if L < 2 * n:
            out.append(z)
            continue
        g = np.arange(0.0, L + 1e-9, 1.0)
        zg = dnp.interp(g, s, z)
        r = n // 2
        ext = np.r_[2 * zg[0] - zg[r:0:-1], zg, 2 * zg[-1] - zg[-2:-r - 2:-1]]
        sm = dnp.convolve(ext, np.ones(2 * r + 1) / (2 * r + 1), mode="valid")
        sm = sm + (zg[0] - sm[0]) + ((zg[-1] - sm[-1]) - (zg[0] - sm[0])) * g / L
        zz = dnp.interp(s, g, sm)
        gz = np.asarray(ground_fn(xy), np.float64) + lift
        zz[0], zz[-1] = z[0], z[-1]
        out.append(_lift_smooth(s, zz, gz))
    return out


def _lift_smooth(s, z, floor, iters=8):
    """z (heights at arcs s) raised to at least floor between its ends. The required *addition* to z runs out at
    LIFT_GRADE and is rounded over LIFT_EASE_M. Spreading absolute floor heights instead turned a legitimate 5 %
    uphill deck into a 3 % envelope held metres above its low abutment, then reset that end in one step.
    The ends keep their heights; whatever the rounding leaves short is clamped last. Pure."""
    s = np.asarray(s, np.float64)
    z = np.array(z, np.float64)
    floor = np.asarray(floor, np.float64)
    if len(z) < 3 or s[-1] <= 0:
        z[1:-1] = np.maximum(z[1:-1], floor[1:-1])
        return z
    # Uniform and end-inclusive: tiny rotation/length roundoff must not add an almost-zero final interval.
    g = np.linspace(0.0, s[-1], max(1, int(math.ceil(s[-1] - 1e-9))) + 1)
    zg = dnp.interp(g, s, z)
    # Within LIFT_EASE_M / 2 of an abutment, limit the lift to the landing grade,
    # but never put the deck under the ground itself.
    def bounded_floor(at, levels):
        d0, d1 = at, s[-1] - at
        cap = np.minimum(np.where(d0 < LIFT_EASE_M / 2 - 1e-8, z[0] + LIFT_END_GRADE * d0, np.inf),
                         np.where(d1 < LIFT_EASE_M / 2 - 1e-8, z[-1] + LIFT_END_GRADE * d1, np.inf))
        return np.maximum(np.minimum(levels, cap), levels - DECK_CLEAR)
    fg = bounded_floor(g, dnp.interp(g, s, floor))
    fs = bounded_floor(s, floor)
    r = int(LIFT_EASE_M // 2)
    inner = np.ones(len(g), bool)
    inner[0] = inner[-1] = False
    if not (fg[inner] > zg[inner] + 0.01).any() and not (fs[1:-1] > z[1:-1] + 0.01).any():
        out = np.array(z)
        out[1:-1] = np.maximum(out[1:-1], np.maximum(fs, dnp.interp(s, g, fg))[1:-1])
        return out
    # The metre grid can straddle a terrain peak sampled at a mapped vertex.
    # Feed each original requirement into both bracketing grid points before
    # smoothing, rather than losing it in the interpolation to and from g.
    source = s[1:-1]
    hi = np.minimum(np.searchsorted(g, source), len(g) - 1)
    left = np.maximum(hi - 1, 0)
    at_left = np.abs(g[left] - source) < 1e-9
    at_right = np.abs(g[hi] - source) < 1e-9
    lo = np.where(at_right, hi, left)
    hi = np.where(at_left, left, hi)
    want = np.maximum(fg - zg, 0.0)
    source_want = np.maximum(fs[1:-1] - z[1:-1], 0.0)
    np.maximum.at(want, lo, source_want)
    np.maximum.at(want, hi, source_want)
    addition = np.zeros_like(zg)
    for _ in range(iters):
        cone = _tents(g, np.where(inner, want, -np.inf), LIFT_GRADE)
        tgt = np.maximum(cone, 0.0)
        ext = np.r_[np.full(r, tgt[0]), tgt, np.full(r, tgt[-1])]
        addition = dnp.convolve(ext, np.ones(2 * r + 1) / (2 * r + 1), mode="valid")
        addition[0], addition[-1] = 0.0, 0.0
        zz = zg + addition
        short = np.where(inner, fg - zz, 0.0)
        source_short = np.maximum(fs[1:-1] - z[1:-1] - dnp.interp(source, g, addition), 0.0)
        if max(short.max(), source_short.max()) <= 0.01:
            break
        increase = np.maximum(short, 0.0)
        np.maximum.at(increase, lo, source_short)
        np.maximum.at(increase, hi, source_short)
        want += increase
    # Interpolate only the lift: resampling the solved profile itself could
    # lower an existing peak and lose its clearance at a mapped station.
    out = z + dnp.interp(s, g, addition)
    out[0], out[-1] = z[0], z[-1]
    ff = np.maximum(fs, dnp.interp(s, g, fg))
    out[1:-1] = np.maximum(out[1:-1], ff[1:-1])
    return out


def _no_sag(s, z):
    """The upper concave hull of the profile (s, z) at s: every dip between two higher points filled with the
    straight grade between them. Pure."""
    hull = []
    for p in zip(s, z):
        while len(hull) >= 2:
            (x1, y1), (x2, y2) = hull[-2], hull[-1]
            if (x2 - x1) * (p[1] - y1) - (y2 - y1) * (p[0] - x1) >= 0:      # hull[-1] under the chord: dropped
                hull.pop()
            else:
                break
        hull.append(p)
    hx, hy = zip(*hull)
    return dnp.interp(s, hx, hy)


def _ground_envelope(s, g, grade, curve=0.0):
    """The least profile over the ground heights g (at arcs s) that falls from each no faster than grade * d + curve *
    d^2 at d m from it: max_j g_j - grade |s - s_j| - curve (s - s_j)^2. Pure."""
    s, g = np.asarray(s, np.float64), np.asarray(g, np.float64)
    out = np.full(len(s), -np.inf)
    for i0 in range(0, len(s), 512):        # (in blocks: a long chain's (n, n) would be large)
        d = np.abs(s[None, :] - s[i0:i0 + 512, None])
        out = np.maximum(out, (g[i0:i0 + 512, None] - grade * d - curve * d * d).max(axis=0))
    return out


def _smooth_pinned(z, step, sigma):
    """Gaussian smoothing that keeps both end values and the trend at the ends (the profile is
    point-reflected about each end: plain mirroring pulled a hump's height into its pinned ends and
    made 15 % steps there). Pure."""
    z = np.asarray(z, np.float64)
    r = int(math.ceil(3 * sigma / step))
    r = min(r, len(z) - 1)
    if r < 1:
        return z.copy()
    k = dnp.exp(-0.5 * dnp.sq(np.arange(-r, r + 1) * step / sigma))
    k /= k.sum()
    pad = np.r_[2 * z[0] - z[r:0:-1], z, 2 * z[-1] - z[-2:-r - 2:-1]]
    out = dnp.convolve(pad, k, mode="valid")
    out[0], out[-1] = z[0], z[-1]
    return out


def _curve_graph(lines, pins):
    """The deck graph with each incident end at a ground pin its own abutment.

    Splitting by displacing endpoints east could join a different nearby deck instead, leaving the real
    junction elevated. It also changed arc lengths and approach tangents according to part order and bearing.
    Only connectivity changes here; clearance arcs and physical/rendered polylines keep their mapped positions.
    """
    nodes, edges, adj = _chain_graph(lines)
    if pins is None or not len(pins):
        return nodes, edges, adj
    deg = np.array([len(neighbours) for neighbours in adj])
    pinned = _pin(nodes, deg, pins)
    split = (deg > 1) & (pinned == 1)
    if not split.any():
        return nodes, edges, adj
    seen = set()
    out = []
    for a, b, s in edges:
        ends = []
        for nd in (a, b):
            if split[nd]:
                if nd in seen:
                    nodes.append(nodes[nd])
                    ends.append(len(nodes) - 1)
                    continue
                seen.add(nd)
            ends.append(nd)
        out.append((ends[0], ends[1], s))
    adj = [[] for _ in nodes]
    for a, b, s in out:
        adj[a].append((b, s[-1]))
        adj[b].append((a, s[-1]))
    return nodes, out, adj


def _pin(nodes, deg, pins):
    """deg with the joints at pins made ends (1): abutments, held at the ground. Two motorway decks met at a node the
    motorway went on from on the ground; taken for a joint of decks it stood 3.9 m over the road it ran on to, a wall
    (the Four Level Interchange, Los Angeles, 2026-10-27). Pure."""
    if pins is None or not len(pins):
        return deg
    P = np.asarray(pins, np.float64).reshape(-1, 2)
    deg = deg.copy()
    for i, nd in enumerate(nodes):
        if deg[i] > 1 and (dnp.hypot(P[:, 0] - nd[0], P[:, 1] - nd[1]) < PIN_M).any():
            deg[i] = 1
    return deg


def deck_heights(lines, end_z, pins=None):
    """Deck heights of chained bridge parts. lines: polylines (k, 2) in metres (one per bridge part);
    parts sharing an end point (within 0.5 m) are joined. end_z(xy (m, 2)) -> heights of the ground at
    the abutments (chain ends: points used by one part only). A joint's height is the abutments' heights weighted by
    1 / their distance along the chain, and each part runs straight between its two ends (between two abutments: a
    straight line). Weighting every point, a part from an abutment to a joint of three parts rose ~16 % off its
    abutment and flattened toward the joint, 38 % once smoothed: US-24's deck near Buena Vista CO, 1.1 m up in its
    first 3 m, 2026-10-27. Returns one height array per line. Pure given end_z."""
    if not lines:
        return []
    edges, ez, dist = _end_dists(lines, end_z, pins)
    out = []

    def weighted(dk):
        num, den = np.zeros(len(dk[0])), np.zeros(len(dk[0]))
        for k, d in enumerate(dk):
            ok = np.isfinite(d)
            w = np.where(ok, 1.0 / np.maximum(d, 1e-6), 0.0)
            num += w * np.where(ok, ez[k], 0.0)
            den += w
        return np.where(den > 0, num / np.maximum(den, 1e-12), np.nan)
    for a, b, s in edges:
        if not dist:                            # a closed loop: no abutment known
            out.append(np.full(len(s), np.nan))
            continue
        za, zb = weighted([np.array([d[a], d[b]], np.float64) for d in dist])
        if np.isfinite(za) and np.isfinite(zb) and s[-1] > 0:
            out.append(za + (zb - za) * (s / s[-1]))
        else:
            out.append(weighted([np.minimum(d[a] + s, d[b] + (s[-1] - s)) for d in dist]))
    return out


def _end_dists(lines, end_z, pins=None):
    """The chain of lines (joined at end points within 0.5 m): its edges (start node, end node, arc (k,)),
    the heights end_z gives at its ends (points of one line only) and per end the distance along the chain
    to every node. Pure given end_z."""
    join, nodes = _EndJoin(), []

    def node(p):
        k = join(p)                                                 # 0.5 m
        if k == len(nodes):
            nodes.append(np.asarray(p[:2], np.float64))
        return k
    edges = []
    for ln in lines:
        seg = dnp.hypot(*np.diff(ln[:, :2], axis=0).T)
        s = np.r_[0.0, np.cumsum(seg)]
        edges.append((node(ln[0]), node(ln[-1]), s))
    deg = np.zeros(len(nodes), int)
    adj = [[] for _ in nodes]
    for a, b, s in edges:
        deg[a] += 1
        deg[b] += 1
        adj[a].append((b, s[-1]))
        adj[b].append((a, s[-1]))
    deg = _pin(nodes, deg, pins)
    ends = [i for i in range(len(nodes)) if deg[i] == 1]
    ez = np.asarray(end_z(np.array([nodes[i] for i in ends]).reshape(-1, 2)), np.float64) if ends else np.zeros(0)
    import heapq
    dist = []                                   # per end: distance along the chain to every node
    for e in ends:
        d = np.full(len(nodes), np.inf)
        d[e] = 0.0
        q = [(0.0, e)]
        while q:
            dd, u = heapq.heappop(q)
            if dd > d[u]:
                continue
            for v, w in adj[u]:
                if dd + w < d[v]:
                    d[v] = dd + w
                    heapq.heappush(q, (dd + w, v))
        dist.append(d)
    return edges, ez, dist
