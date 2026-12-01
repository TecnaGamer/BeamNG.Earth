"""The stands' lead-ins: lanes first, then each stand's lens off its lane (taxiwaymarks._lead_lines).

Plain data in, plain polylines out (the scene's plane, metres): a pure geometry step with no state, to port as it is.

Stage 1, the lanes. The painted centrelines of the mapped ways (taxilanes and taxiways), and a spine of our own behind each row
of stands whose reversed axes reach none of them: through the points SPINE_CLEAR_M plus the row's largest half span behind the
tails, in order along the row (round the point the stands face, for a fan round a satellite or a pier tip), ending at its end
stands, joined at the end nearer the mapped network by a connector (so the stand at that end can be reached from both sides and
the one at the far end from one).

Stage 2, the stands, each on its own. The stand's axis, run back from its nose, meets the first lane beyond its tail at X (the
lane need not run across the axis square: a satellite's stands meet theirs at a slant). For each way along that lane from which an
aircraft can arrive, a half of the lens: an arc that leaves the lane along it and turns onto the axis at T = X + u tl. A way is
open where the lane runs on far enough behind X for the arc to leave it (a spine's end stand: one half). From the furthest T a
straight run to the nose, at least the final straight (taxiwaymarks.lead_straight). The slit, the straight from X to T, only where
a lane runs head on into the stand (on behind X along the axis). The arc's tangent length: the stand's radius's (LENS_R_K of its
span: 25 m for a 36 m span, as painted at Brisbane), stretched to half the room between X and the final straight where the lane is
far back (a satellite's: 40 m to 55 m), but no more than half the way along the lane to the next stand's X on that side (the
lenses of a row side by side do not cross), and never under the smallest radius. A stand whose axis meets no lane is joined to
the nearest lane by one smooth curve (a single half lens).
"""
import numpy as np

import dmath
import dnp
import taxiwaymarks as tm

LENS_R_K = 0.7              # a lens's preferred radius: this of the wingspan (at least the kind's smallest: taxiwaymarks._rmin)
LENS_R_MAX_K = 2.2          # ... stretched where the lane is far back to at most this of the preferred
LENS_ROOM_K = 0.5           # ... its tangent length at least this of the room between X and the final straight
REACH_SPANS = 2.5           # a lane further behind the tail than this many wingspans is not the stand's (a spine of its own row is)
TURN_MAX_RAD = dmath.radians(165.0)     # a half turning more than this off the lane is none (the lane runs the other way)
SLIT_TURN_RAD = dmath.radians(12.0)     # a lane within this of the axis runs into the stand: the slit, no arc
MIN_SIN = 0.17              # a lane within 10 degrees of the axis is not met by it (it runs alongside)
SLIT_BACK_M = (6.0, 14.0, 22.0)         # the slit: a lane along the axis (SLIT_COS) within SLIT_NEAR_M of these points behind X
SLIT_NEAR_M = 2.5
SLIT_COS = 0.94
CHAIN_M = 1.0               # a lane's end this near another's end (or its line) runs on into it (a way split at a node)
CHAIN_COS = 0.87            # ... where the two run on within 30 degrees
WING_MARGIN_M = 1.0         # a half lens under another parked aircraft's envelope (and this) is none
LENS_TRIES = ((1.0, 1.0), (1.4, 1.0), (1.0, 1.4), (0.7, 1.0), (1.8, 1.0), (1.0, 1.8), (1.4, 1.4))   # (along the lane, along the axis) x tl
RADIUS_STEPS = (1.0, 0.85, 0.7, 0.55)   # a half that crosses a pad or an aircraft tried again at these of its radius
CONN_TRIES = 24             # a spine's (or a lone stand's) connector: the lane points nearest its end tried, this many
CONN_STEP_M = 8.0           # ... the lanes sampled this often for them
CONN_MAX_M = 300.0          # ... a connector longer than this is none
FAN_COS = 0.766             # a row whose headings stray more than 40 degrees from their mean is a fan (ordered round its centre)
SPINE_BACK_STEPS = (1.0, 0.8, 0.6, 0.45, 0.3)    # a spine's point behind a tail: this of the clearance, the first on the paving
PAVED_STEP_M = 2.0          # a line is on the paving where no more than OFF_PAVED of its points, this far apart, are off it
OFF_PAVED = 0.05
TRIM_TOL_M = 0.5
FREE_ON_M = 1.5             # a mapped lane's end this near another lane is joined to it ...
FREE_EDGE_M = 4.0           # ... or this near the paving's edge stops there as meant; any other is free: it must be joined up
FREE_PREFER_K = 1.5         # a spine starts off a free lane end where that joint is no longer than this of the nearest lane side's
FREE_PREFER_M = 30.0        # ... and this
FREE_REACH_M = 150.0        # (a free end left after the lead-ins: joined to a spine or lead-in by a curve at most this long)            # a lens leaves a spine where its first point is this near it
ROW_RING_MIN = 4            # (the rows for the service roads: a ring round a satellite, at least this many stands facing every way)
ROW_RING_MEAN = 0.5


def _through(path, blocks):
    """Does the polyline path (k, 2) cross or enter one of the buildings `blocks` [(ring (m, 2), (x0, y0, x1, y1))]?"""
    P = np.asarray(path, np.float64)
    lo, hi = P.min(axis=0), P.max(axis=0)
    for ring, (x0, y0, x1, y1) in blocks:
        if x1 < lo[0] or x0 > hi[0] or y1 < lo[1] or y0 > hi[1]:
            continue
        if tm.pa._pip(ring, P).any() or tm._crossing(P, np.vstack([ring, ring[:1]]), 0.0):
            return True
    return False


def _off_paving(path, paved):
    """Does more than OFF_PAVED of the polyline path (k, 2), sampled PAVED_STEP_M apart, lie outside every ring of `paved` (the aprons
    and the taxiways' pads)? False with no rings (nothing known)."""
    if not paved:
        return False
    P = np.asarray(path, np.float64)
    seg = np.diff(P, axis=0)
    cnt = np.maximum(1, np.ceil(dnp.hypot(seg[:, 0], seg[:, 1]) / PAVED_STEP_M).astype(np.int64))
    pts = np.concatenate([P[j] + seg[j] * (np.arange(c) / c)[:, None] for j, c in enumerate(cnt)] + [P[-1:]])
    inside = np.zeros(len(pts), bool)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    for r in paved:
        rlo, rhi = r.min(axis=0), r.max(axis=0)
        if (rhi < lo).any() or (rlo > hi).any():
            continue
        m = np.all((pts >= rlo) & (pts <= rhi), axis=1) & ~inside
        if m.any():
            inside[np.flatnonzero(m)[tm.polygon.contains_points(r, pts[m])]] = True
    return float((~inside).mean()) > OFF_PAVED


def _clear(pads, others, blocks, paved=()):
    """ok(path, own): clear of the runways' pads, of the parked aircraft `others` and of the buildings, and on the paving (a lens may
    cross a taxiway's or taxilane's pad, as painted; never a terminal, never the grass)."""
    rp = tm._runway_pads(pads)
    return lambda path, own: (not tm._crosses(rp, path, own) and not _through(path, blocks)
                              and not tm._under_aircraft(path, others, WING_MARGIN_M) and not _off_paving(path, paved))


def _connect(net, p, h, rmin, radius, ok, arrive=True):
    """The shortest smooth curve between a lane and the pose (p, h): arriving at p along h from a lane (arrive), or leaving p along h
    onto one; None where none is shorter than CONN_MAX_M and clear."""
    cand = []
    for q, t, wi in net.samples(CONN_STEP_M):
        d = float(dnp.hypot(*(q - p)))
        if d <= CONN_MAX_M:
            cand.append((d, q, t, wi))
    cand.sort(key=lambda c: (round(c[0], 6), c[3]))
    best = None
    for d, q, t, wi in cand[:CONN_TRIES]:
        for sgn in (1.0, -1.0):
            tt = t * sgn
            for r in (radius, rmin):
                plan = tm._dubins(q, tt, p, h, r) if arrive else tm._dubins(p, h, q, tt, r)
                if plan is None or plan[0] > CONN_MAX_M or (best is not None and plan[0] >= best[0]):
                    continue
                pts = tm._dubins_pts(plan)
                if ok(pts, wi):
                    best = (plan[0], pts)
                    break
    return None if best is None else best[1]


def _groups(items):
    """The rows: stands linked (noses within half their spans and SPINE_LINK_M, axes within 72 degrees: taxiwaymarks' rule)."""
    n = len(items)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(n):
        for j in range(i + 1, n):
            (ni, ui, _li, si), (nj, uj, _lj, sj) = items[i][:4], items[j][:4]
            if (float(dnp.hypot(*(ni - nj))) <= (si + sj) / 2.0 + tm.SPINE_LINK_M
                    and float(ui[0] * uj[0] + ui[1] * uj[1]) >= tm.SPINE_LINK_COS):
                ri, rj = find(i), find(j)
                parent[max(ri, rj)] = min(ri, rj)
    rows = {}
    for i in range(n):
        rows.setdefault(find(i), []).append(i)
    return [rows[k] for k in sorted(rows)]


def _closest(net, p):
    """(the nearest lane points (m, 2), their segments' unit tangents (m, 2)) to p: every segment's nearest point."""
    a, b = net.a, net.b
    if not len(a):
        return np.zeros((0, 2)), np.zeros((0, 2))
    e = b - a
    ln = np.maximum(dnp.hypot(e[:, 0], e[:, 1]), 1e-12)
    t = e / ln[:, None]
    q = a + t * np.clip(dnp.vecdot(p[None] - a, t), 0.0, ln)[:, None]
    return q, t


def _params():
    """The constants the native build takes (native/earthfast/src/standpaths.rs Params::from, in this order), and its tuples."""
    v = [LENS_R_K, LENS_R_MAX_K, LENS_ROOM_K, REACH_SPANS, TURN_MAX_RAD, SLIT_TURN_RAD, MIN_SIN, SLIT_NEAR_M, SLIT_COS,
         CHAIN_M, CHAIN_COS, WING_MARGIN_M, CONN_TRIES, CONN_STEP_M, CONN_MAX_M, FAN_COS, PAVED_STEP_M, OFF_PAVED,
         TRIM_TOL_M, FREE_ON_M, FREE_EDGE_M, FREE_PREFER_K, FREE_PREFER_M, FREE_REACH_M, ROW_RING_MIN, ROW_RING_MEAN,
         tm.SPINE_LINK_M, tm.SPINE_LINK_COS, tm.SPINE_CLEAR_M, tm.LEAD_STUB_M, tm.MIN_RADIUS_M, tm.ARC_STEP_RAD,
         tm.TURN_MAX_RAD, tm.PAD_EDGE_M, tm.SAMPLE_M]
    f = lambda x: np.ascontiguousarray(np.asarray(x, np.float64).ravel())
    return f(v), f(LENS_TRIES), f(RADIUS_STEPS), f(SLIT_BACK_M), f(SPINE_BACK_STEPS)


def _flat(rings):
    """(points (m, 2), starts (k + 1,)) of the rings [(n, 2)]."""
    rings = [np.asarray(r, np.float64).reshape(-1, 2) for r in rings]
    pts = np.ascontiguousarray(np.concatenate(rings) if rings else np.zeros((0, 2)))
    return pts, np.ascontiguousarray(np.r_[0, np.cumsum([len(r) for r in rings], dtype=np.int64)].astype(np.int64))


def build(items, kinds, lanes, pads, blocks=(), paved=(), aprons=()):
    """(paint [(polyline (k, 2), role "spine" | "lead", rmin)], found [the stand's final run (2, 2) or None], rows [(members,
    "row" | "ring")]) of the stands items [(nose (2,), unit direction (2,), length, span)] (kinds: their aircraft kinds) off the
    lanes [(polyline (k, 2), way index)] (the painted mapped centrelines), pads: taxiwaymarks._pads' (a lead-in crosses no runway's
    pad), blocks: the buildings [(ring (m, 2), (x0, y0, x1, y1))] no spine, connector or lens runs through,
    paved: the rings [(m, 2)] of the aprons and the taxiways' pads they stay on, aprons: the aprons' alone (a mapped lane's end at
    an apron's edge stops there; one inside is joined up).
    In the native module alone (earthfast 678's sp_build, standpaths.rs; the user, 2026-11-17: "directly port
    standpaths.build whole")."""
    import fast
    fast.require(678, "stand lead-ins (sp_build)")
    sp = fast._ef.sp_build
    n = len(items)
    f = lambda a, shape: np.ascontiguousarray(np.asarray(a, np.float64).reshape(shape))
    nose = f([it[0] for it in items], (n, 2))
    u = f([it[1] for it in items], (n, 2))
    length = f([it[2] for it in items], (n,))
    span = f([it[3] for it in items], (n,))
    straight = f([tm.lead_straight(it[2]) for it in items], (n,))
    rmin = f([tm._rmin(k) for k in kinds], (n,))
    lanes = [(xy, wi) for xy, wi in lanes if len(xy) >= 2]
    lp, ls = _flat([xy for xy, _wi in lanes])
    lw = np.ascontiguousarray(np.array([int(wi) for _xy, wi in lanes], np.int64))
    rp = tm._runway_pads(pads)
    pa, pb = f(rp[0], (-1, 2)), f(rp[1], (-1, 2))
    ph, pw = f(rp[2], (-1,)), np.ascontiguousarray(np.asarray(rp[3], np.int64).ravel())
    bp, bs = _flat([r for r, _bx in blocks])
    bb = f([bx for _r, bx in blocks], (len(blocks), 4))
    vp, vs = _flat(list(paved))
    ap, as_ = _flat(list(aprons))
    prm = _params()
    pts, starts, roles, rmins, fnd, fok, mem, rst, ring = sp(nose, u, length, span, straight, rmin, lp, ls, lw, pa, pb,
                                                             ph, pw, bp, bs, bb, vp, vs, ap, as_, *prm)
    pts = np.asarray(pts)
    paint = [(pts[starts[k]:starts[k + 1]].copy(), "lead" if roles[k] else "spine", float(rmins[k]))
             for k in range(len(roles))]
    fnd = np.asarray(fnd)
    found = [fnd[i].reshape(2, 2).copy() if fok[i] else None for i in range(n)]
    rows = [([int(x) for x in mem[rst[r]:rst[r + 1]]], "ring" if ring[r] else "row") for r in range(len(ring))]
    return paint, found, rows
