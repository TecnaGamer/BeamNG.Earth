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
# (t1i) a free portal whose floor leaves it at grade g is sunk g^2 PORTAL_CURVE_K / 2 under its ground (the drop of a
# vertical curve PORTAL_CURVE_K g long from a level approach to the floor's grade), from PORTAL_SINK_MIN_M on
PORTAL_CURVE_K = 340.0
PORTAL_SINK_MIN_M = 0.25
PORTAL_SINK_MAX_M = 1.5
PORTAL_SINK_KEEP = 0.5      # a sunk portal's floor still leaves it at this share of its first grade, or the sink is undone
PORTAL_LOOK_M = 30.0        # m out of a portal the approach's fall to it is read on the raw ground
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


def _out_grade(owner, xy, at):
    """The raw ground's rise out of a chain's end (at 0 or -1) over PORTAL_LOOK_M straight on from it (a least-squares
    line through its samples every STEP m; positive: the approach falls to the portal); 0 where it cannot be read."""
    p = np.asarray(xy[at], np.float64)
    d = p - np.asarray(xy[1 if at == 0 else -2], np.float64)
    dl = float(dnp.hypot(*d))
    if not dl > 0:
        return 0.0
    t = np.arange(0.0, PORTAL_LOOK_M + 1e-9, STEP)
    q = p[None, :] + t[:, None] * (d / dl)[None, :]
    try:
        g = np.asarray((owner._raw_ground if owner.raw is not None else owner._ground)(q), np.float64)
    except Exception:
        return 0.0
    if not np.isfinite(g).all():
        return 0.0
    tm = t - t.mean()
    return float((tm * (g - g.mean())).sum() / (tm * tm).sum())


def profiles(owner, comp, pool):
    try:
        return _profiles(owner, comp, pool)
    except (ValueError, RuntimeError, OSError) as e:
        log.warning("subsea inputs/solver unavailable: %s", e)
        return None


def _profiles(owner, comp, pool):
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
    sunk = []               # (t1i: (bore, end, the first pass's grade out of it) of the portals sunk for the second)
    for _pass in (0, 1):
        targets, weights, lowers, uppers, reaches, svals, params = [], [], [], [], [], [], []
        for i in active:
            c = chains[i]; s = c["s"]; wet = c["wet"]
            t = dnp.interp(s, [0., s[-1]], c["portal"])
            t = np.where(wet, c["ground"] - COVER, t)
            w = np.where(wet, 1., .2)
            upper = np.where(wet, c["ground"] - COVER, c["ground"])
            # Surveyed road heights take precedence over an inferred bathymetric bed. Do not infer a survey from OSM.
            import roadz
            provider = roadz.PROVIDER
            if provider is not None and provider.enabled:
                try:
                    observed = provider.observed(owner.frame, c["xy"], c["width"] / 2, -1, c["name"])
                except Exception as e:
                    log.debug("subsea survey unavailable: %s: %s", type(e).__name__, e)
                    observed = None
                if observed is not None:
                    observed = np.asarray(observed, np.float64)
                    ok = np.isfinite(observed)
                    if ok.mean() >= .9:
                        observed = dnp.interp(s, s[ok], observed[ok])
                        la, lo, _ = owner.frame.enu_to_geodetic(c["xy"][:, 0], c["xy"][:, 1], 0.)
                        observed = np.asarray(owner.frame.geodetic_to_enu(la, lo, observed)[2])
                        t, w = observed, np.full(len(s), 100.)
                        upper = np.where(wet, np.minimum(c["level"] - COVER,
                                                        np.maximum(c["ground"] - COVER, observed + .05)), upper)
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
        if first is not None and sunk:
            # (t1i) a sunk portal whose floor no longer leaves it steeply (the solve took the depth and went level:
            # the Holland Tunnel's New Jersey exit) was sunk for nothing, its approach left to climb out of the pit: the
            # first pass's floors stand
            for j, e, g in sunk:
                zc = z[offsets[j]:offsets[j + 1]]
                at, nb = (0, 1) if e == 0 else (-1, -2)
                sj = chains[active[j]]["s"]
                g2 = float(zc[at] - zc[nb]) / max(abs(float(sj[at] - sj[nb])), 1e-9)
                if g2 < PORTAL_SINK_KEEP * g:
                    z = first
                    break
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
        # (t1i) a free portal whose floor leaves it steeply is sunk under its ground by the crest's drop: the open
        # approach then falls to it on a vertical curve PORTAL_CURVE_K x the grade long (grading._portal_ramps'
        # parabola: 27 m and 1.09 m for 8 %, about 0.3 g at 70 mph) instead of turning from its own grade to the floor's
        # at the portal (the Harbor Tunnel's south mouths: a level approach onto a floor falling 8 %, a crest of
        # 1.0-1.26 g at 70 mph, 2026-11-27). Not under PORTAL_SINK_MIN_M (a floor leaving under 3.8 %: Fort McHenry's
        # west row keeps its line); a portal the stagger pin moved keeps that floor.
        if PORTAL_CURVE_K > 0:
            for j, i in enumerate(active):
                c = chains[i]
                zc = z[offsets[j]:offsets[j + 1]]
                sink = np.zeros(2)
                for e, (at, nb) in enumerate(((0, 1), (-1, -2))):
                    got = pins[2 * j + e]
                    if not free[2 * j + e] or (np.isfinite(got) and abs(got - c["portal"][e]) > STAGGER_MIN_M):
                        continue
                    g = min(max(float(zc[at] - zc[nb]) / max(abs(float(c["s"][at] - c["s"][nb])), 1e-9), 0.0), GRADE)
                    # (from a level approach, or one the raw ground PORTAL_LOOK_M on out of the portal shows climbing to
                    # it, a line fitted: the turn is then the larger. A raw ground falling to the portal takes nothing
                    # off: the road is planned on its own line, level over the Harbor Tunnel's south trench in the DEM)
                    a = g - min(_out_grade(owner, c["xy"], at), 0.0)
                    d = min(a * a * PORTAL_CURVE_K / 2, PORTAL_SINK_MAX_M) if a > 0 else 0.0
                    if g > 0 and d >= PORTAL_SINK_MIN_M:
                        sink[e] = d
                        sunk.append((j, e, g))
                if sink.any():
                    chains[i]["portal"] = np.asarray(chains[i]["portal"], np.float64) - sink
                    moved = True
        if not moved:
            break
    result = {}
    for k, (i, s) in locations.items():
        if i in local:
            j = local[i]
            result[k] = dnp.interp(s, chains[i]["s"], z[offsets[j]:offsets[j + 1]])
    return result, membership
