"""Assemble source-coincident underwater bore chains for the shared native constrained profile solver.

Dry tunnel rules remain in roads.py. This module packs the geometry/height-source inputs; all numerical
optimization runs in the exact Rust QP core also proposed for carriageways in PR #814.
"""
import logging
import math

import numpy as np

import carriageways
import fast
import dnp

log = logging.getLogger("earthd.roads")
import os

GRADE = .08                # maximum modeled grade; an engineering bound, not a survey
# BNE_SUBSEA_RELAX=on: a network whose bounds cannot be met is solved again with the dry ground within a pinned
# portal's grade reach not bounding its floor (_profiles). Off by default until it is seen in game: it builds bores
# left out today (the Fort McHenry Tunnel's four, bore 2's west end climbing to a portal point on a cut's wall).
RELAX = os.environ.get("BNE_SUBSEA_RELAX", "off").strip().lower() in ("on", "1", "yes", "true")
K = 20.                     # model vertical-curve parameter, metres per percent change in grade
STEP = 4.
COVER = 8.
# (BNE_ROADSYS=surface, roads.UNDERWATER_BOX) On dry land inside the mapped tunnel the floor goes under the ground by a
# box's height and its soil (roads.MAJOR_LOW_H + roads.ARCH_SOIL_MIN) as soon as a pinned portal's grade reach lets
# it: the box (never open, tunnelchain.rs underwater_kinds) then lies under the ground, not in a mound over it. Was:
# only under the ground: Fort McHenry's floor 1 m under the lots for 100 m at its east portal, the box's vault 4 m
# over them (2026-11-26). Off: as before.
BOX_NEED_M = 5.6
# (BNE_ROADSYS=surface, roads.UNDERWATER_BOX) Bores side by side held at one floor (earthfast tunnel_twin_hold): near
# parallel (25 deg), their lines apart by at most their half widths + TWIN_GAP_M (the mesher's twin reach, roads.
# twin_tunnels: two shoulders and a metre), their solved floors within TWIN_DZ_FULL_M (fully) to TWIN_DZ_OFF_M (not at
# all: two levels, roads.TWIN_DZ_M), the change eased in over TWIN_EASE_M from each bore's ends (its pinned portals).
TWIN_GAP_M = 3.4
TWIN_COS = 0.9063077870366499
TWIN_DZ_FULL_M = 1.0
TWIN_DZ_OFF_M = 2.0
TWIN_EASE_M = 40.0
# (t1g) ... the ease as long as the full hold's changes near a bore's end ask over TWIN_EASE_GRADE (each less
# TWIN_EASE_GROW per metre from the end), at most TWIN_EASE_M: an end whose neighbours stand at its height there
# (portals pinned to one line) is held right up to it (tunnel_twin_hold ease_grade, grow)
TWIN_EASE_GRADE = .01
TWIN_EASE_GROW = .04
# (t1g, BNE_ROADSYS=surface) Side-by-side portals pinned to one line before the solve (earthfast tunnel_portal_rows):
# free ends heading the same way (TWIN_COS), within their half widths + TWIN_GAP_M across and PIN_ALONG_M along, heights
# within TWIN_DZ_OFF_M, fitted one line along the row (least squares, its slope at most PIN_GRADE). Each portal took
# the ground at its own point: Fort McHenry's four west portals, staggered 4.5 m along a skewed face, 1.6 m apart in the
# DEM's cut, their floors decimetres apart where they meet (2026-11-26). Off: as before.
PIN_ALONG_M = 25.0
PIN_GRADE = .04
PIN_LOOK = 2                # samples (STEP m each) in from the portal its direction is read
# (t1h) a free portal beside another bore's floor more than this off it: pinned to that floor, solved again
# (earthfast tunnel_stagger_pins: mapped portals staggered along the road)
STAGGER_MIN_M = 0.1
# (t1h) a floor leaves a pinned portal at this grade at most for PORTAL_FLAT_M on dry ground (when the network can)
PORTAL_GRADE = .04
PORTAL_FLAT_M = 30.
# (t1j, BNE_ROADSYS=surface: the tunnel plan's 4.5) One profile through the portal: each bore's chain is carried on
# outward along its mapped approach road for APPROACH_M (earthfast tunnel_approach_lines: the ground line passing within
# APPROACH_JOIN_M of the portal, then the lines going on from its ends within APPROACH_NODE_M and APPROACH_COS of
# straight on), the road's own surface there (the roads' plans alone: owner.ends) its upper bound, that less
# APPROACH_CUT_M its lower, its target at APPROACH_W, at APPROACH_W_END over the outermost APPROACH_END_M (where the
# grading hands the plan back to its own height, grading.APPROACH_BLEND_M). The portal of such an end is no pin: its
# height is the solve's, the grade continuous through the mouth (the solver's own curve limit, K). The solved approach
# goes to the grading in place of the ramp kernel; the portal sink and its guard are gone. An end with no approach of
# APPROACH_MIN_M to carry it on stays pinned (and its road ramped, as before); a network that cannot be solved so is
# solved as before.
ONE_PROFILE = True
APPROACH_M = 120.0
APPROACH_MIN_M = 12.0
APPROACH_JOIN_M = 2.0
APPROACH_NODE_M = 1.0
APPROACH_COS = 0.866
APPROACH_CUT_M = 4.0
APPROACH_W = 1.0
APPROACH_W_END = 20.0
APPROACH_END_M = 24.0
# ... on a chain with an approach the dry floor's target is BOX_NEED_M under its ground at APPROACH_W_BOX (no bound from
# the approach's portal: tunnel_profile_bounds); side-by-side bores' approaches are held at one floor with them at the
# portal, less and less over APPROACH_HOLD_M out of it (carriageways fan out to their own heights: the Elbtunnel's)
APPROACH_W_BOX = 1.0
APPROACH_SLOPE_M = 12.0     # m along an approach its road's surface may not be steeper than GRADE over (else: no approach)
APPROACH_K = (10., 5.)      # m per %: the curve limits tried after K where the network cannot be solved on it
APPROACH_HOLD_M = 60.0
PIN_MAX_M = 0.0            # m a portal moves to the line at most (0: all the way; 0.3 m: mouth steps 0.40 -> 0.16 m at Fort
                            # McHenry W but its lips 34 -> 63, envelope 5 -> 30 m2: the approaches follow a moved portal only half)


def node(p):
    return round(float(p[0]), 6), round(float(p[1]), 6)


# What a network that cannot be solved for good answers: no floors, the parts' marks as they are (left out whole, as
# an unsolved one's), and NO revisit.fault: a stub ending in the water, a loop, fewer than two portals, or bounds the
# solver proves cannot be met. None (the caller faults: nothing built on it is kept) is for a network that may still
# change: an input missing or short, map cells its resolve did not read, the solver out of time.
LEFT_OUT = ({}, {})

# An unsolved network is final only on bounds that cross before the solver runs ("InconsistentBounds") or on Clarabel's
# strict "PrimalInfeasible" with the bounds' own proof (_proven). Not its "Almost" statuses (reduced tolerances: a
# numerically troubled solve) nor the dual ones (they prove nothing about the bounds): those stay awaiting (a fault).
PROOF_M = .01               # m: how far out of a portal's grade reach a bound must be to prove the network infeasible


def _proven(lowers, uppers, svals):
    """Do the bounds prove the network infeasible without the solver: some chain's bound out of reach, by more than
    PROOF_M, of a portal pinned on that chain at the grade (z_i >= p - GRADE |s_i - s_p| and z_i <= p + GRADE |s_i -
    s_p| hold for every floor). A plain sum and comparison of the inputs: the same verdict on every platform, whatever
    the solver's arithmetic. Only a check: a network infeasible for its curves alone is not proven (awaiting)."""
    for lo, up, s in zip(lowers, uppers, svals):
        for i in np.flatnonzero(np.isfinite(lo)):
            reach = GRADE * np.abs(s - s[i])
            if (lo[i] - reach - up).max() > PROOF_M or (lo - (lo[i] + reach)).max() > PROOF_M:
                return True
    return False


def _final(owner, points, why):
    """Is the network's shape final: its resolve (roads.TunnelProfiles._resolve) read the map cell at every loose end
    without reaching its limit of cells, and the cells at these chain ends (points, owner's frame) among them? Then
    the map holds no continuation, and waiting for one made the cell's plans short on EVERY visit: a 26 m covered
    ramp onto a Hudson pier (one end over the water, nothing mapped beyond) kept Times Square's map cell from ever
    being kept, and with it every terrain block and road geotile round it (a warm revisit's graded block 38 s,
    2026-11-13). Never while anything the solve read so far was short (revisit.scope_short: a map cell whose read
    failed is in the resolve's cells all the same; a ground or water source that fell back). Logged once a network."""
    import mapcells
    import revisit
    import roads
    if revisit.scope_short():
        return False
    tls = getattr(owner, "_tls", None)
    read = getattr(tls, "read", None)
    if not read or len(read) >= roads.CHAIN_CELLS:
        return False
    pts = np.asarray(points, np.float64).reshape(-1, 2)
    la, lo, _ = owner.frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.)
    cells = {str(mapcells.cell_of(float(a), float(b))) for a, b in zip(np.asarray(la), np.asarray(lo))}
    if not cells <= set(read):
        return False
    said = owner.__dict__.setdefault("_subsea_final", set())
    key = (why, tuple(sorted(cells)), round(float(la[0]), 4), round(float(lo[0]), 4))
    if key not in said:
        said.add(key)
        log.info("underwater tunnel at %.5f, %.5f left out for good: %s (its map cells are all read: the map has "
                 "no more of it)", float(la[0]), float(lo[0]), why)
    return True


def profiles(owner, comp, pool, ground=None):
    """(floors, membership) or (floors, membership, approaches) (t1j: _one_profile), LEFT_OUT, or None (awaiting).
    ground: the network's ground roads ({(fid, "g"): [lines]}, roads.TunnelProfiles._resolve), for the approaches."""
    try:
        return _profiles(owner, comp, pool, ground)
    except (ValueError, RuntimeError, OSError) as e:
        log.warning("subsea inputs/solver unavailable: %s", e)
        return None


def _survey(owner, c, s, wet, t, w, upper):
    """(target, weight, upper) of a chain's samples with a road survey's heights over them (roadz.PROVIDER), else as
    they are. Surveyed road heights take precedence over an inferred bathymetric bed. Do not infer a survey from OSM."""
    import roadz
    provider = roadz.PROVIDER
    if provider is None or not provider.enabled:
        return t, w, upper
    try:
        observed = provider.observed(owner.frame, c["xy"], c["width"] / 2, -1, c["name"])
    except Exception as e:
        log.debug("subsea survey unavailable: %s: %s", type(e).__name__, e)
        observed = None
    if observed is None:
        return t, w, upper
    observed = np.asarray(observed, np.float64)
    ok = np.isfinite(observed)
    if ok.mean() < .9:
        return t, w, upper
    observed = dnp.interp(s, s[ok], observed[ok])
    la, lo, _ = owner.frame.enu_to_geodetic(c["xy"][:, 0], c["xy"][:, 1], 0.)
    observed = np.asarray(owner.frame.geodetic_to_enu(la, lo, observed)[2])
    upper = np.where(wet, np.minimum(c["level"] - COVER, np.maximum(c["ground"] - COVER, observed + .05)), upper)
    return observed, np.full(len(s), 100.), upper


def _one_profile(owner, chains, active, ends, ground):
    """(t1j, ONE_PROFILE) The network's floors solved with each free portal's approach road in the profile: (the
    tunnels' floors, one array over the active chains' samples as the solves below give them; {(chain, end): (xy (n, 2)
    from the portal outward, the solved heights there)}), or None: no free portal has an approach to carry it on, a
    free end lies under water, or the network cannot be solved so (the caller solves it as before)."""
    import roads
    lines = []
    for gk in sorted(ground or {}, key=str):
        if gk[1] != "g":
            continue
        for ln in ground[gk]:
            ln = np.asarray(ln, np.float64).reshape(-1, 2)
            if len(ln) >= 2 and np.isfinite(ln).all():
                lines.append(ln)
    if not lines:
        return None
    free = []
    for i in active:
        c = chains[i]
        for e, (at, nb) in enumerate(((0, 1), (-1, -2))):
            if len(ends[node(c["xy"][at])]) != 1:
                continue
            if c["depth"][at] > .5:
                return None             # (a chain ending under water: the caller's verdict)
            o = c["xy"][at] - c["xy"][nb]
            free.append((i, e, [float(c["xy"][at][0]), float(c["xy"][at][1]), float(o[0]), float(o[1]),
                                float(c["s"][1] - c["s"][0])]))
    if not free:
        return None
    fast.require(659, "tunnel_approach_lines")
    flat, offs = fast._ef.tunnel_approach_lines(
        np.ascontiguousarray(np.asarray([f[2] for f in free], np.float64).reshape(-1)),
        np.ascontiguousarray(np.concatenate(lines).reshape(-1)),
        np.r_[0, np.cumsum([len(ln) for ln in lines])].astype(np.int64), float(APPROACH_M), float(APPROACH_JOIN_M),
        float(APPROACH_NODE_M), float(APPROACH_COS))
    flat, offs = np.asarray(flat, np.float64).reshape(-1, 2), np.asarray(offs, np.int64)
    ext = {}                # (chain, end) -> (its approach's samples outward, the road's surface at the portal and them)
    for n, (i, e, row) in enumerate(free):
        pts = flat[offs[n]:offs[n + 1]]
        if len(pts) * row[4] < APPROACH_MIN_M:
            continue
        q = np.concatenate([np.asarray([row[:2]], np.float64), pts])
        g = np.asarray(owner._ends_ground(q), np.float64)
        if not np.isfinite(g).all():
            continue
        # (a road surface steeper than the model's grade over APPROACH_SLOPE_M is no profile to carry a floor on: the
        # plans' ground of something else across the approach, a railway's bed at grade over the Harbor Tunnel's north
        # mouths, 12-17 % along the road for 40 m: that end stays pinned)
        k = max(1, int(round(APPROACH_SLOPE_M / row[4])))
        if len(g) > k and float(np.abs(g[k:] - g[:-k]).max()) > GRADE * k * row[4]:
            continue
        ext[(i, e)] = (pts, g)
    if not ext:
        return None
    local = {i: j for j, i in enumerate(active)}
    if len(active) >= 2:
        # (the ends left pinned: side-by-side ones on one line, as before, earthfast tunnel_portal_rows)
        pinned = np.asarray([len(ends[node(chains[i]["xy"][at])]) == 1 and (i, e) not in ext
                             for i in active for e, at in enumerate((0, -1))], bool)
        if pinned.any():
            fast.require(659, "tunnel_portal_rows")
            pk = lambda a: np.ascontiguousarray(np.concatenate(a), np.float64)      # noqa: E731
            pins = np.asarray(fast._ef.tunnel_portal_rows(
                pk([chains[i]["xy"].reshape(-1) for i in active]),
                np.r_[0, np.cumsum([len(chains[i]["s"]) for i in active])].astype(np.int64),
                np.asarray([chains[i]["width"] / 2 for i in active], np.float64),
                pk([chains[i]["portal"] for i in active]), pinned, float(TWIN_GAP_M), float(TWIN_COS),
                float(PIN_ALONG_M), float(TWIN_DZ_OFF_M), float(PIN_GRADE), int(PIN_LOOK), float(PIN_MAX_M)), np.float64)
            for j, i in enumerate(active):
                got = pins[2 * j:2 * j + 2]
                if np.isfinite(got).any():
                    chains[i]["portal"] = np.where(np.isfinite(got), got, chains[i]["portal"])
    fast.require(659, "tunnel_profile_bounds")
    prm = np.asarray([COVER, BOX_NEED_M, GRADE, APPROACH_CUT_M, .2, APPROACH_W, APPROACH_W_END, APPROACH_END_M, 1.,
                      APPROACH_W_BOX], np.float64)
    targets, weights, lowers, uppers, params, xys, ss, spans, holds = [], [], [], [], [], [], [], [], []
    for i in active:
        c = chains[i]; s = c["s"]; m = len(s)
        h = float(s[1] - s[0])
        a0, a1 = ext.get((i, 0)), ext.get((i, 1))
        n0, n1 = (len(a0[0]) if a0 else 0), (len(a1[0]) if a1 else 0)
        g = np.asarray(c["ground"], np.float64).copy()
        pin = [np.nan, np.nan]
        for e, (at, a) in enumerate(((0, a0), (-1, a1))):
            if a is not None:
                g[at] = a[1][0]         # (the portal on its road's own surface, as its approach's samples)
            elif len(ends[node(c["xy"][at])]) == 1:
                pin[e] = float(c["portal"][e])
        gx = np.concatenate([a0[1][:0:-1] if a0 else g[:0], g, a1[1][1:] if a1 else g[:0]])
        xy = np.concatenate([a0[0][::-1] if a0 else c["xy"][:0], c["xy"], a1[0] if a1 else c["xy"][:0]])
        sx = (np.arange(n0 + m + n1) - n0) * h          # (the tunnel's own arcs from 0, as c["s"]: linspace's step)
        wet = np.concatenate([np.zeros(n0, bool), np.asarray(c["wet"], bool), np.zeros(n1, bool)])
        t, w, lo, up = (np.asarray(v, np.float64).copy() for v in fast._ef.tunnel_profile_bounds(
            np.ascontiguousarray(sx), np.ascontiguousarray(gx), np.ascontiguousarray(wet), int(n0), int(n1),
            float(pin[0]), float(pin[1]), prm))
        sl = slice(n0, n0 + m)
        t[sl], w[sl], up[sl] = _survey(owner, c, s, np.asarray(c["wet"], bool), t[sl], w[sl], up[sl])
        targets.append(t); weights.append(w); lowers.append(lo); uppers.append(up)
        params.append([GRADE, K, 2.e4, h, 200.])
        xys.append(xy); ss.append(sx); spans.append((n0, m))
        out = np.maximum(np.maximum(-sx, sx - sx[n0 + m - 1]), 0.) / APPROACH_HOLD_M        # (m out of a portal / the reach)
        out = np.clip(out, 0., 1.)
        holds.append(1. - out * out * (3. - 2. * out))
    offsets = np.r_[0, np.cumsum([len(t) for t in targets])].astype(np.int64)
    pack = lambda a: np.ascontiguousarray(np.concatenate(a), np.float64)
    rows = []
    for adjacent in ends.values():
        selected = [(local[i], spans[local[i]][0] + (0 if at == 0 else spans[local[i]][1] - 1))
                    for i, at in adjacent if i in local]
        for a in selected[1:]:
            rows.append([a[0], a[1], selected[0][0], selected[0][1], 0])
    if any(bool((lo > up + 1e-9).any()) for lo, up in zip(lowers, uppers)):
        return None
    fast.require(156, "subsea profiles")
    # (the model's curve first; a network that cannot run through its portals on it (water close behind a portal with a
    # short approach: the floor has to be under the bed's cover there, the Harbor Tunnel's north end) on a tighter one,
    # APPROACH_K: still one curve through the mouth, 0.1 / 0.2 g at 70 mph for 10 / 5 m per %)
    for k in (K,) + tuple(APPROACH_K):
        prm_k = np.asarray(params, np.float64).copy()
        prm_k[:, 1] = k
        z, info = fast._ef.carriageway_profiles(
            pack(targets), pack(weights), pack(lowers), pack(uppers), offsets, prm_k,
            np.asarray(rows, np.int64).reshape(-1, 5), np.zeros(len(rows)), 150, 30.)
        if info["converged"] and info["feasible"]:
            break
        if info["timed_out"] or not info["infeasible"]:
            break
    if not (info["converged"] and info["feasible"]):
        log.info("subsea: one profile through the portals unsolved (%s) at %s: its portals pinned as before",
                 info["status"], chains[active[0]]["name"] or "an unnamed tunnel")
        return None
    z = np.asarray(z, np.float64)
    if len(active) >= 2:
        # (side-by-side bores at one floor, their approaches with them: eased back to each one's own from its outer end)
        fast.require(659, "tunnel_twin_hold")
        z = np.asarray(fast._ef.tunnel_twin_hold(
            pack([v.reshape(-1) for v in xys]), np.ascontiguousarray(z, np.float64), pack(ss), offsets,
            np.asarray([chains[i]["width"] / 2 for i in active], np.float64),
            float(TWIN_GAP_M), float(TWIN_COS), float(TWIN_DZ_FULL_M), float(TWIN_DZ_OFF_M), float(TWIN_EASE_M),
            float(TWIN_EASE_GRADE), float(TWIN_EASE_GROW), pack(holds)), np.float64)
    floors, approaches = [], {}
    for j, i in enumerate(active):
        n0, m = spans[j]
        zc = z[offsets[j]:offsets[j + 1]]
        floors.append(zc[n0:n0 + m])
        c = chains[i]
        if (i, 0) in ext:
            approaches[(i, 0)] = (np.concatenate([c["xy"][:1], ext[(i, 0)][0]]), zc[n0::-1].copy())
        if (i, 1) in ext:
            approaches[(i, 1)] = (np.concatenate([c["xy"][-1:], ext[(i, 1)][0]]), zc[n0 + m - 1:].copy())
    return np.concatenate(floors), approaches


def _profiles(owner, comp, pool, roads_ground=None):
    """{part key: floor array} and actual wet-chain membership; None on an unsolved/missing-input bore."""
    if owner.water is None:
        return None
    keys = sorted(comp)
    parts = [(k, np.asarray(pool[k][1], np.float64)) for k in keys]
    sequences = carriageways.chains(parts, tol=1e-6)
    chains, locations, ends = [], {}, {}
    for seq in sequences:
        pieces, offset = [], 0.
        for index, reverse in seq:
            key, xy = parts[index]
            ss = np.r_[0., np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            if len(xy) < 2 or ss[-1] <= 0:
                return None
            locations[key] = (len(chains), offset + (ss[-1] - ss if reverse else ss))
            q = xy[::-1] if reverse else xy
            pieces.append(q if not pieces else q[1:])
            offset += ss[-1]
        xy = np.concatenate(pieces)
        arc = np.r_[0., np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
        if arc[-1] <= 0 or node(xy[0]) == node(xy[-1]):
            if _final(owner, xy[[0, -1]], "a chain without portals (a loop)"):
                return LEFT_OUT
            log.warning("subsea chain has no identifiable portals")
            return None
        s = np.linspace(0., arc[-1], max(2, math.ceil(arc[-1] / STEP) + 1))
        q = np.column_stack([dnp.interp(s, arc, xy[:, i]) for i in range(2)])
        for at in (0, -1):
            ends.setdefault(node(q[at]), []).append((len(chains), at))
        ground = np.asarray((owner._raw_ground if owner.raw is not None else owner._ground)(q), np.float64)
        lat, lon, _ = owner.frame.enu_to_geodetic(q[:, 0], q[:, 1], 0.)
        depth, level = owner.water(lat, lon)[:2]
        depth, level = np.asarray(depth, np.float64), np.asarray(level, np.float64)
        if ((depth > .5) & ~np.isfinite(level)).any():
            log.warning("subsea profile has no water surface datum")
            return None
        level = np.asarray(owner.frame.geodetic_to_enu(lat, lon, np.where(np.isfinite(level), level, 0.))[2])
        # Pin to the common raw ground datum. Asking the grader for the endpoints here would recurse into
        # its own tunnel plans. Open approaches are graded to this very same solved floor afterwards.
        portal = ground[[0, -1]]
        if not np.isfinite(ground).all() or not np.isfinite(depth).all():
            log.warning("subsea profile has incomplete ground/water inputs")
            return None
        chains.append(dict(xy=q, s=s, ground=ground, depth=depth, level=level, portal=portal,
                           keys=((parts[seq[0][0]][0], seq[0][1]), (parts[seq[-1][0]][0], seq[-1][1])),
                           name=next((pool[parts[i][0]][5] for i, _ in seq if len(pool[parts[i][0]]) > 5 and pool[parts[i][0]][5]), ""),
                           width=max(pool[parts[i][0]][0].width for i, _ in seq)))
    # The resolver can gather nearby parallel/crossing bores. Only coincident source ends are topology here.
    groups = list(range(len(chains)))
    def root(i):
        while groups[i] != i:
            groups[i] = groups[groups[i]]; i = groups[i]
        return i
    for adjacent in ends.values():
        for a, _ in adjacent[1:]: groups[root(a)] = root(adjacent[0][0])
    free = {root(i): [] for i in range(len(chains))}
    for adjacent in ends.values():
        if len(adjacent) == 1:
            i, at = adjacent[0]; free[root(i)].append((i, at))
    eligible = set()
    for group in free:
        portals = free[group]
        if len(portals) < 2:
            if any((c["depth"] > .5).any() for i, c in enumerate(chains) if root(i) == group):
                if _final(owner, [c["xy"][at] for i, c in enumerate(chains) if root(i) == group for at in (0, -1)],
                          "fewer than two mapped portals"):
                    return LEFT_OUT
                log.warning("subsea component has fewer than two mapped portals")
                return None
            continue
        low = min(chains[i]["portal"][0 if at == 0 else 1] for i, at in portals)
        for i, c in enumerate(chains):
            if root(i) != group: continue
            c["wet"] = (c["depth"] > .5) & (c["ground"] - low <= 60.)
            if c["wet"].any(): eligible.add(group)
    active = [i for i in range(len(chains)) if root(i) in eligible]
    membership = {k: root(i) in eligible for k, (i, _) in locations.items()}
    if not active:
        return {}, membership
    local = {i: j for j, i in enumerate(active)}
    offsets = np.r_[0, np.cumsum([len(chains[i]["s"]) for i in active])].astype(np.int64)
    pack = lambda a: np.ascontiguousarray(np.concatenate(a), np.float64)
    import roads
    if roads.UNDERWATER_BOX and ONE_PROFILE and roads_ground is not None:
        got = _one_profile(owner, chains, active, ends, roads_ground)
        if got is not None:
            z, appr = got
            result = {}
            for k, (i, s) in locations.items():
                if i in local:
                    j = local[i]
                    result[k] = dnp.interp(s, chains[i]["s"], z[offsets[j]:offsets[j + 1]])
            # (each approach under the part its portal is an end of: (is it the part's last point, xy, z))
            approaches = {}
            for (i, e), (xy, za) in sorted(appr.items()):
                key, rev = chains[i]["keys"][e]
                approaches.setdefault(key, []).append((bool((e == 1) != rev), xy, za))
            return result, membership, approaches
    if roads.UNDERWATER_BOX and len(active) >= 2:
        # (BNE_ROADSYS=surface, t1g) side-by-side portals on one line before the solve (earthfast tunnel_portal_rows)
        free = np.asarray([len(ends[node(chains[i]["xy"][at])]) == 1 for i in active for at in (0, -1)], bool)
        fast.require(659, "tunnel_portal_rows")
        pins = np.asarray(fast._ef.tunnel_portal_rows(
            pack([chains[i]["xy"].reshape(-1) for i in active]), offsets,
            np.asarray([chains[i]["width"] / 2 for i in active], np.float64),
            pack([chains[i]["portal"] for i in active]), free, float(TWIN_GAP_M), float(TWIN_COS),
            float(PIN_ALONG_M), float(TWIN_DZ_OFF_M), float(PIN_GRADE), int(PIN_LOOK), float(PIN_MAX_M)), np.float64)
        for j, i in enumerate(active):
            got = pins[2 * j:2 * j + 2]
            if np.isfinite(got).any():
                chains[i]["portal"] = np.where(np.isfinite(got), got, chains[i]["portal"])
    first = None            # (t1h: the first pass's held floors, when a staggered portal asks for a second solve)
    for _pass in (0, 1):
        targets, weights, lowers, uppers, reaches, svals, params = [], [], [], [], [], [], []
        for i in active:
            c = chains[i]; s = c["s"]; wet = c["wet"]
            t = dnp.interp(s, [0., s[-1]], c["portal"])
            t = np.where(wet, c["ground"] - COVER, t)
            w = np.where(wet, 1., .2)
            upper = np.where(wet, c["ground"] - COVER, c["ground"])
            t, w, upper = _survey(owner, c, s, wet, t, w, upper)
            lower = np.full(len(s), -np.inf)
            for at, p in [(0, c["portal"][0]), (-1, c["portal"][1])]:
                if len(ends[node(c["xy"][at])]) == 1:
                    if c["depth"][at] > .5:
                        if _final(owner, [ch["xy"][e] for ch in chains for e in (0, -1)],
                                  "a chain ends under water with nothing mapped beyond"):
                            return LEFT_OUT
                        log.warning("subsea chain ends under water; awaiting its missing source continuation")
                        return None
                    lower[at] = upper[at] = p
            import roads
            if roads.UNDERWATER_BOX:
                pins = [(at, lower[at]) for at in (0, -1) if np.isfinite(lower[at])]
                if pins:
                    rp = np.max(np.stack([pv - GRADE * np.abs(s - s[at]) for at, pv in pins]), axis=0)
                    upper = np.where(wet, upper, np.minimum(upper, np.maximum(c["ground"] - BOX_NEED_M, rp)))
            # (a floor leaves its portal at the grade at most: a dry ground under that reach cannot bound it there. Used
            # only when the bounds as they are cannot be met: the second solve below, BNE_SUBSEA_RELAX)
            reach = upper.copy()
            for at in (0, -1):
                if np.isfinite(lower[at]):
                    reach = np.where(wet, reach, np.maximum(reach, lower[at] - GRADE * np.abs(s - s[at])))
            targets.append(t); weights.append(w); lowers.append(lower); uppers.append(upper); reaches.append(reach)
            svals.append(s)
            params.append([GRADE, K, 2.e4, s[-1] / (len(s) - 1), 200.])
        rows = []
        for adjacent in ends.values():
            selected = [(local[i], at) for i, at in adjacent if i in local]
            for a in selected[1:]: rows.append([a[0], a[1], selected[0][0], selected[0][1], 0])
        fast.require(156, "subsea profiles")
        solve = lambda up: fast._ef.carriageway_profiles(pack(targets), pack(weights), pack(lowers), up, offsets,
            np.asarray(params, np.float64), np.asarray(rows, np.int64).reshape(-1, 5), np.zeros(len(rows)), 150, 30.)
        ok = lambda info: info["converged"] and info["feasible"]
        info = None
        if roads.UNDERWATER_BOX and PORTAL_GRADE > 0:
            # (t1h) a floor leaves a pinned portal at PORTAL_GRADE at most for PORTAL_FLAT_M on dry ground: the solve
            # took the model's 8 % right from the portal (out under the water fast), so the floor's own grade read as a
            # 10 cm step 1 m out of the mouth (the open approach follows the floor's line out of it). The bounds as
            # before when the network cannot meet these (the solve below).
            lo_e, up_e = [], []
            for j, i in enumerate(active):
                c = chains[i]; s = c["s"]; wet = c["wet"]
                lo, up = lowers[j].copy(), uppers[j].copy()
                for at in (0, -1):
                    if np.isfinite(lowers[j][at]):
                        p = lowers[j][at]
                        d = np.abs(s - s[at])
                        near = (d <= PORTAL_FLAT_M) & ~wet
                        lo = np.where(near, np.maximum(lo, p - PORTAL_GRADE * d), lo)
                        # (the box's dig under the ground (BOX_NEED_M) reached from the portal at this grade for
                        # PORTAL_FLAT_M, at GRADE after it, not at GRADE from the portal)
                        reach_e = p - PORTAL_GRADE * np.minimum(d, PORTAL_FLAT_M) - GRADE * np.maximum(d - PORTAL_FLAT_M,
                                                                                                         0.)
                        up = np.where(wet, up, np.maximum(up, np.minimum(c["ground"], reach_e)))
                        up = np.where(near, np.minimum(up, p + PORTAL_GRADE * d), up)
                lo_e.append(lo)
                up_e.append(up)
            if all(bool((a <= b + 1e-9).all()) for a, b in zip(lo_e, up_e)):
                z_e, info_e = fast._ef.carriageway_profiles(
                    pack(targets), pack(weights), pack(lo_e), pack(up_e), offsets, np.asarray(params, np.float64),
                    np.asarray(rows, np.int64).reshape(-1, 5), np.zeros(len(rows)), 150, 30.)
                if ok(info_e):
                    z, info = z_e, info_e
        if info is None:
            z, info = solve(pack(uppers))
        bounds = uppers                 # (the upper bounds of the solve whose verdict stands)
        if RELAX and not ok(info) and info["infeasible"] and not info["timed_out"]:
            # A dry ground falling inward from a portal faster than the grade (the Fort McHenry Tunnel's bore 2: its west
            # portal's point on the DEM's wall of the approach cut, 4.8 m, the street over the bore 28 m in 2.5 m: 8.2 %
            # asked, 8 % allowed; 2026-11-13): no floor leaves its portal steeply enough to stay under it, so there the
            # floor is held under the portal's reach instead (wet ground keeps its cover). Only after the bounds as they
            # are failed: every network solved before is solved by the same call on the same bounds. (RELAX: off by
            # default; such a network is then infeasible, and final below.)
            up = pack(reaches)
            if not np.array_equal(up, pack(uppers)):
                z, info = solve(up)
                bounds = reaches
                if ok(info):
                    log.info("subsea profile at %s solved with its dry ground under its portals' reach",
                             chains[active[0]]["name"] or "an unnamed tunnel")
        if not ok(info) and first is not None:
            z = first           # (the second pass unsolved: the first pass's floors stand)
            break
        if not ok(info):
            log.warning("subsea profile unsolved: %s; grade %.6g, curve %.6g, bounds %.3g/%.3g m", info["status"],
                        info["grade_excess"], info["curve_excess"], info["lower_shortfall_m"],
                        info["upper_excess_m"])
            # Infeasible is the same answer on every build of the same inputs: once the map holds no more of the network
            # (_final), it is left out for good, as an unsolved one, and its cells kept. Infeasible here: bounds that
            # cross, or the solver's strict primal infeasibility AND the bounds' own proof (_proven). Anything else (an
            # "Almost" or dual status, a time or iteration limit, a numerical failure), or a cell or input still short:
            # awaiting (None, a fault): a numerically troubled solve must never become an omission kept for good.
            final = info["status"] == "InconsistentBounds" or (
                info["status"] == "PrimalInfeasible" and _proven(lowers, bounds, svals))
            if final and not info["timed_out"] and _final(
                    owner, [c["xy"][e] for c in chains for e in (0, -1)], f"its bores cannot be solved ({info['status']})"):
                return LEFT_OUT
            return None
        import roads
        if roads.UNDERWATER_BOX and len(active) >= 2:
            # (BNE_ROADSYS=surface) side-by-side bores at one floor, the lower, eased back to each bore's own near its ends
            # (earthfast tunnel_twin_hold): each bore's floor solved under its own ground line left 12-14 cm lips between
            # Fort McHenry's bore floors 260-330 ft in from its west portal (2026-11-26). Off: as before.
            fast.require(659, "tunnel_twin_hold")
            z = np.asarray(fast._ef.tunnel_twin_hold(
                pack([chains[i]["xy"].reshape(-1) for i in active]), np.ascontiguousarray(z, np.float64),
                pack([chains[i]["s"] for i in active]), offsets,
                np.asarray([chains[i]["width"] / 2 for i in active], np.float64),
                float(TWIN_GAP_M), float(TWIN_COS), float(TWIN_DZ_FULL_M), float(TWIN_DZ_OFF_M), float(TWIN_EASE_M),
                float(TWIN_EASE_GRADE), float(TWIN_EASE_GROW)))
        if first is not None or not roads.UNDERWATER_BOX:
            break
        # (t1h) a free portal standing beside another bore's floor (its mapped portal further in than its
        # neighbour's: the Harbor Tunnel's north portals 29 m apart along the road, each floor falling 8 % from
        # its own, 2.1-2.6 m apart abreast) pinned to that floor there, solved once more (earthfast
        # tunnel_stagger_pins); its open approach ramps to it (grading._portal_ramps)
        first = z
        free = np.asarray([len(ends[node(chains[i]["xy"][at])]) == 1 for i in active for at in (0, -1)], bool)
        pins = np.full(2 * len(active), np.nan)
        if len(active) >= 2:
            fast.require(659, "tunnel_stagger_pins")
            pins = np.asarray(fast._ef.tunnel_stagger_pins(
                pack([chains[i]["xy"].reshape(-1) for i in active]), np.ascontiguousarray(z, np.float64), offsets,
                np.asarray([chains[i]["width"] / 2 for i in active], np.float64), free, float(TWIN_GAP_M),
                float(TWIN_COS)), np.float64)
        moved = False
        for j, i in enumerate(active):
            got = pins[2 * j:2 * j + 2]
            diff = np.where(np.isfinite(got), np.abs(got - chains[i]["portal"]), 0.0)
            if (diff > STAGGER_MIN_M).any():
                chains[i]["portal"] = np.where(diff > STAGGER_MIN_M, got, chains[i]["portal"])
                moved = True
        if not moved:
            break
    result = {}
    for k, (i, s) in locations.items():
        if i in local:
            j = local[i]
            result[k] = dnp.interp(s, chains[i]["s"], z[offsets[j]:offsets[j + 1]])
    return result, membership
