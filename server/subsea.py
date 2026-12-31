"""Assemble source-coincident underwater bore chains for the shared native constrained profile solver.

Dry tunnel rules remain in roads.py. This module packs the geometry/height-source inputs; all numerical
optimization runs in the exact Rust QP core also proposed for carriageways in PR #814.
"""
import logging
import math
import os
import threading
from collections import Counter

import numpy as np

import carriageways
import fast
import dnp

log = logging.getLogger("earthd.roads")

GRADE = .08                # maximum modeled grade; an engineering bound, not a survey
# A network whose bounds cannot be met is solved again with the dry ground within a pinned portal's grade reach not
# bounding its floor (_profiles): the Fort McHenry Tunnel's four bores (bore 2's west end climbs to a portal point on a
# cut's wall), one of the Blackwall Tunnel's and 6 km of Tokyo's Aqua-Line were left out without it. On since
# 2026-12-22: at 25 undersea places it builds these and changes no other. Where that is not enough the bed near the
# shores is taken the same way (Cork's Jack Lynch Tunnel, the Limerick Tunnel, Vancouver's George Massey Tunnel).
# BNE_SUBSEA_RELAX=off: left out as before.
RELAX = os.environ.get("BNE_SUBSEA_RELAX", "on").strip().lower() in ("on", "1", "yes", "true")
K = 20.                     # model vertical-curve parameter, metres per percent change in grade
STEP = 4.
COVER = 8.
# (BNE_ROADSYS=surface, roads.UNDERWATER_BOX, t1j's _one_profile) On dry land inside the mapped tunnel the floor's target
# is a box's height and its soil (roads.MAJOR_LOW_H + roads.ARCH_SOIL_MIN) under the ground: the box (never open,
# tunnelchain.rs underwater_kinds) then lies under the ground, not in a mound over it (Fort McHenry's floor 1 m under
# the lots for 100 m at its east portal, the box's vault 4 m over them, 2026-11-26).
BOX_NEED_M = 5.6
# (BNE_ROADSYS=surface, _one_profile) Bores side by side held at one floor (earthfast tunnel_twin_hold): near parallel
# (25 deg), their lines apart by at most their half widths + TWIN_GAP_M (the mesher's twin reach, roads.twin_tunnels:
# two shoulders and a metre), their solved floors within HOLD_DZ_FULL_M (fully) to HOLD_DZ_OFF_M (not at all: two
# levels, roads.TWIN_DZ_M), the change eased in over TWIN_EASE_M from each chain's ends, as long as the full hold's
# changes near that end ask over TWIN_EASE_GRADE (each less TWIN_EASE_GROW per metre from the end).
TWIN_GAP_M = 3.4
TWIN_COS = 0.9063077870366499
TWIN_EASE_M = 40.0
TWIN_EASE_GRADE = .01
TWIN_EASE_GROW = .04
# (t1j, BNE_ROADSYS=surface: the tunnel plan's 4.5) One profile through the portal: each bore's chain is carried on
# outward along its mapped approach road for APPROACH_M (earthfast tunnel_approach_lines: the ground line passing within
# APPROACH_JOIN_M of the portal, then the lines going on from its ends within APPROACH_NODE_M and APPROACH_COS of
# straight on), the road's own surface there (the roads' plans alone: owner.ends) its upper bound, that less
# APPROACH_CUT_M its lower, its target at APPROACH_W, at APPROACH_W_END over the outermost APPROACH_END_M (where the
# grading hands the plan back to its own height, grading.APPROACH_BLEND_M). The portal of such an end is no pin: its
# height is the solve's, the grade continuous through the mouth (the solver's own curve limit, K). The solved approach
# goes to the grading in place of the ramp kernel, the portal sink and its guard (t1h / t1i: gone, with the portal rows'
# and the staggered portals' pins). An end with no approach of APPROACH_MIN_M to carry it on stays pinned to its ground,
# and on its side of the chain nothing of the box is built (tunnel_profile_bounds' old: the floor's bounds and the
# sections as without roads.UNDERWATER_BOX); a network that cannot be solved so is solved as without it altogether.
# So a mouth is the one profile's or, exactly, what it was.
ONE_PROFILE = True
APPROACH_M = 120.0
APPROACH_MIN_M = 12.0
PORTAL_ROAD_M = 60.0        # m out of a portal the road before it is read (_road_portals)
LAND_NEED_M = 6.2           # m of ground its floor aims at having over it on land (roads.BURY_OPEN_M: a box fits)
UNDER_TUBE_M = 7.8          # m an underwater bore's floor lies under the floor of a dry tunnel it crosses: its tube
                            # (roadmesh.TUNNEL_H) and a metre for its vault and the other's slab (_under_dry)
APPROACH_JOIN_M = 2.0
APPROACH_NODE_M = 1.0
APPROACH_COS = 0.866
APPROACH_CUT_M = 4.0
APPROACH_W = 1.0
APPROACH_W_END = 20.0
APPROACH_END_M = 48.0
# ... on a chain with an approach the dry floor's target is BOX_NEED_M under its ground at APPROACH_W_BOX (no bound from
# the approach's portal: tunnel_profile_bounds); side-by-side bores are held at one floor inside the tunnel and each
# approach solved again to its portal as held (_approaches_again; APPROACH_HOLD_M: the ease where that cannot be)
APPROACH_W_BOX = 1.0
APPROACH_SLOPE_M = 12.0     # m along an approach its road's surface may not be steeper than GRADE over (else: no approach)
MID_JOIN_M = 0.5            # m past a bore's half width an end may lie to be a lane joining it inside the tunnel ...
MID_JOIN_SKIP = 3           # ... its nearest sample at least this many (STEP m each) from the bore's ends
APPROACH_K = (10., 5.)      # m per %: the curve limits tried after K where the network cannot be solved on it
APPROACH_HOLD_M = 90.0
# (one shorter than grading.APPROACH_BLEND_M: its road goes back to its own height over its last quarter alone where that
# climbs no more than this mean grade there and the road would go over a bank at the mouth otherwise, or where another
# tunnel begins at its end; else over its whole length)
APPROACH_BACK_GRADE = 0.10
HOLD_ROUNDS = 8             # the hold and the approaches' second solve at most this often, till nothing moves HOLD_DONE_M
# (the floors apart the hold still makes one, fully / not at all: bores side by side in one row are one level whatever
# each one's own ground asked (the Burnley Tunnel's west bores solved 1.9 m apart: held by halves, a 5 % ramp inside
# the mouth); two levels of a stacked tunnel stand a tube's height apart)
HOLD_DZ_FULL_M = 3.0
HOLD_DZ_OFF_M = 4.0
HOLD_DONE_M = 0.001
PIN_MAX_M = 0.0            # m a portal moves to the line at most (0: all the way; 0.3 m: mouth steps 0.40 -> 0.16 m at Fort
                            # McHenry W but its lips 34 -> 63, envelope 5 -> 30 m2: the approaches follow a moved portal only half)


def node(p):
    return round(float(p[0]), 6), round(float(p[1]), 6)


# A complete network with no usable profile is omitted as a whole. The caller faults on None
# while an input is short, a continuation may still exist, or a solver verdict warrants a retry.
LEFT_OUT = ({}, {})
_FINAL_SOLVE_STATUSES = {"InconsistentBounds", "PrimalInfeasible", "MaxIterations", "ConstraintViolation",
                         "NumericalError", "InsufficientProgress"}
_failure_counts = Counter()
_failure_lock = threading.Lock()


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
    if not read or len(read) >= (roads.TUNNEL_CANON_CELLS if roads.TUNNEL_CANON else roads.CHAIN_CELLS):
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


def networks(comp, pool):
    """[sorted part keys] of each network of comp's parts: those that share an end, or end inside another's carriageway
    (earthfast tunnel_mid_joins), not those that only cross or lie beside it. In key order. Pure."""
    keys = sorted(comp)
    group = list(range(len(keys)))

    def root(i):
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i
    lines = [np.asarray(pool[k][1], np.float64)[:, :2] for k in keys]
    at = {}
    for i, xy in enumerate(lines):
        for p in (xy[0], xy[-1]) if len(xy) else ():
            at.setdefault(node(p), []).append(i)
    for same in at.values():
        for i in same[1:]:
            group[root(i)] = root(same[0])
    if len({root(i) for i in range(len(keys))}) > 1 and min(len(xy) for xy in lines) >= 2:
        fast.require(667, "tunnel_mid_joins")
        got = np.asarray(fast._ef.tunnel_mid_joins(
            np.ascontiguousarray(np.concatenate(lines).reshape(-1)),
            np.r_[0, np.cumsum([len(xy) for xy in lines])].astype(np.int64),
            np.asarray([pool[k][0].width / 2 for k in keys], np.float64),
            np.asarray([len(at[node(xy[e])]) == 1 for xy in lines for e in (0, -1)], bool),
            float(MID_JOIN_M), int(MID_JOIN_SKIP)), np.int64).reshape(-1, 2)
        for n, (i, _k) in enumerate(got.tolist()):
            if i >= 0:
                group[root(n // 2)] = root(int(i))
    out = {}
    for i, k in enumerate(keys):
        out.setdefault(root(i), []).append(k)
    return sorted(out.values())


def profiles(owner, comp, pool, ground=None):
    """(floors, membership), or (floors, membership, approaches, joins, olds) (t1j: _one_profile solved it: the solved
    approaches per end part, the part ends joined to another bore inside the tunnel, per part its points on a pinned
    portal's side), LEFT_OUT, or None (awaiting).
    ground: the network's ground roads ({(fid, "g"): [lines]}, roads.TunnelProfiles._resolve), for the approaches.
    comp holds every tunnel that crosses or lies beside another too: where they cannot be solved together, each network
    under water is solved alone, and one that cannot be is left out alone, not the dry tunnels beside it."""
    got = _tried(owner, comp, pool, ground)
    if (got is not None and got is not LEFT_OUT) or owner.water is None:
        return got
    nets = networks(comp, pool)
    if len(nets) < 2:
        return got
    wet = [n for n in nets if owner._network_wet(n, pool)]
    dry = [k for n in nets if n not in wet for k in n]
    if not wet:
        return got
    solved = {}                         # (network -> its answer: _profiles' tuple)
    for i, net in enumerate(wet):
        one = got if len(wet) == 1 and dry else _tried(owner, net + dry, pool, ground)
        if (one is None or one is LEFT_OUT) and dry:
            one = _tried(owner, net, pool, ground)
        if one is None:
            import revisit
            revisit.fault()             # (awaiting: what is built without it is short)
        elif one is not LEFT_OUT:
            solved[i] = one
    if len(solved) > 1:                 # (those that can be, together again: tunnels side by side lie at one height)
        mates = [k for i in solved for k in wet[i]]
        both = _tried(owner, mates + dry, pool, ground)
        if (both is None or both is LEFT_OUT) and dry:      # (a dry one that ends at the shore)
            both = _tried(owner, mates, pool, ground)
        if both is not None and both is not LEFT_OUT:
            solved = dict.fromkeys(solved, both)
    if not solved and not dry:
        return got
    floors, member, approaches, joins, olds, plain = {}, {k: False for k in dry}, {}, set(), {}, []
    for i, net in enumerate(wet):
        one = solved.get(i)
        if one is None:
            member.update((k, True) for k in net)
            continue
        # (a dry branch that joins the bore's middle is none of the bore's own with standard roads: _profiles says so)
        member.update((k, bool(one[1].get(k, True))) for k in net)
        floors.update((k, v) for k, v in one[0].items() if k in net)
        if len(one) > 2:
            approaches.update((k, v) for k, v in one[2].items() if k in net)
            joins |= {j for j in one[3] if j[0] in net}
            olds.update((k, v) for k, v in one[4].items() if k in net)
        else:
            plain += [k for k in net if k in one[0]]
    if len(plain) == len(floors):
        return floors, member
    olds.update((k, np.ones(len(floors[k]), bool)) for k in plain)      # (not solved as one profile: no box)
    return floors, member, approaches, joins, olds


def _tried(owner, comp, pool, ground):
    """_profiles, None where its inputs or the solver were not there."""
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


def _road_portals(owner, chains, active, ends, ground):
    """(standard roads) The chains' "portal" heights where their road comes to them well under the ground of the portal
    itself: {(chain, end): height}, the first of _road_lines'."""
    return {k: float(line[0]) for k, line in _road_lines(owner, chains, active, ends, ground).items()}


def _road_lines(owner, chains, active, ends, ground):
    """{(chain, end): the heights of the road's own line every grading.MOUTH_STEP_M from the portal outward} where the
    road comes to a free portal well under the ground of the portal itself. The elevation has the top of the portal's
    wall there: Fort McHenry's east portals stood 8 m over their approach's last metres, so the road climbed the wall,
    the mouth was covered, and the 370 m behind it had too little ground over them for a roof. The dry tunnels' rule
    (grading.MOUTH_RULES, earthfast tunnel_mouth_ramps: the highest line under the approach's ground no steeper than its
    class of road) on the raw ground, its roads read from every cell in reach, so every process gets the same."""
    import grading
    import mapcells
    import roads
    if not grading.MOUTH_CUT or not hasattr(owner, "_load"):
        return {}
    free, cells = [], {}
    for i in active:
        c = chains[i]
        sp = c["spec"]
        grade = grading.MOUTH_LINK_GRADE if grading._is_link(sp) else grading.MOUTH_GRADES.get(getattr(sp, "cls", None))
        for e, (at, nb) in enumerate(((0, 1), (-1, -2))):
            if not grade or len(ends[node(c["xy"][at])]) != 1 or c["depth"][at] > .5:
                continue
            o = c["xy"][at] - c["xy"][nb]
            free.append((i, e, grade, [*map(float, c["xy"][at]), float(o[0]), float(o[1]), grading.MOUTH_STEP_M]))
            r = PORTAL_ROAD_M + 15.0
            q = c["xy"][at] + np.array([(0., 0.), (-r, -r), (-r, r), (r, -r), (r, r)])
            la, lo, _ = owner.frame.enu_to_geodetic(q[:, 0], q[:, 1], np.zeros(len(q)))
            for a, b in zip(np.asarray(la), np.asarray(lo)):
                ck = mapcells.cell_of(float(a), float(b))
                cells[str(ck)] = ck
    if not free:
        return {}
    ground = dict(ground or {})
    for k in sorted(cells):
        owner._load(cells[k], {}, ground)
    lines = [ln for gk in sorted(ground, key=str) if gk[1] == "g" for ln in
             (np.asarray(v, np.float64).reshape(-1, 2) for v in ground[gk]) if len(ln) >= 2 and np.isfinite(ln).all()]
    if not lines:
        return {}
    lxy = np.ascontiguousarray(np.concatenate(lines).reshape(-1))
    lst = np.r_[0, np.cumsum([len(ln) for ln in lines])].astype(np.int64)
    flat, offs = fast._ef.tunnel_approach_lines(
        np.asarray([f[3] for f in free], np.float64).reshape(-1), lxy, lst, float(PORTAL_ROAD_M), float(APPROACH_JOIN_M),
        float(APPROACH_NODE_M), float(APPROACH_COS))
    flat, offs = np.asarray(flat, np.float64).reshape(-1, 2), np.asarray(offs, np.int64)
    ways = [np.concatenate([[f[3][:2]], flat[offs[n]:offs[n + 1]]]) for n, f in enumerate(free)]
    xy = np.concatenate(ways)
    g = np.asarray((owner._raw_ground if owner.raw is not None else owner._ground)(xy), np.float64)
    at = np.r_[0, np.cumsum([len(w) for w in ways])]
    own = np.full(len(free), np.nan)
    # (a portal's point halfway up the wall: the wall. Its road starts no higher than that point all the same: with a
    # hill behind it and a road coming down to it the portal stood on the hill, 2 m or more over its road)
    for n, (i, e, _g, _r) in enumerate(free):
        c = chains[i]
        top = float(dnp.interp(grading.MOUTH_IN_M if e == 0 else c["s"][-1] - grading.MOUTH_IN_M, c["s"], c["ground"]))
        if top > g[at[n]] + grading.MOUTH_WALL_M:
            own[n], g[at[n]] = g[at[n]], top
    pair = {(i, e): n for n, (i, e, _g, _r) in enumerate(free)}
    z, zs, _apart = fast._ef.tunnel_mouth_ramps(
        np.ascontiguousarray(xy.reshape(-1)), np.concatenate([grading.MOUTH_STEP_M * np.arange(len(w)) for w in ways]), g,
        at.astype(np.int64),
        np.asarray([[f[2], f[2] + grading.MOUTH_STEEPER, 0.0] for f in free], np.float64).reshape(-1),
        np.asarray([pair.get((i, 1 - e), -1) for i, e, _g, _r in free], np.int64),
        np.asarray([chains[f[0]]["s"][-1] for f in free], np.float64), lxy, lst, [float(v) for v in grading.MOUTH_RULES], own)
    z, zs = np.asarray(z, np.float64), np.asarray(zs, np.int64)
    return {(i, e): z[zs[n]:zs[n + 1]] for n, (i, e, _g, _r) in enumerate(free) if zs[n + 1] > zs[n]}


def _one_profile(owner, chains, active, ends, ground, mid=None):
    """(t1j, ONE_PROFILE) The network's floors solved with each free portal's approach road in the profile: (the
    tunnels' floors, one array over the active chains' samples as the solves below give them; {(chain, end): (xy (n, 2)
    from the portal outward, the solved heights there, the road's own surface there)}; the tunnels' samples on a pinned portal's side), or None: no free portal has an approach to carry it on, a
    free end lies under water, or the network cannot be solved so (the caller solves it as before)."""
    import grading
    mid = mid or {}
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
            if len(ends[node(c["xy"][at])]) != 1 or (i, at) in mid:
                continue
            if c["depth"][at] > .5:
                return None             # (a chain ending under water: the caller's verdict)
            o = c["xy"][at] - c["xy"][nb]
            free.append((i, e, [float(c["xy"][at][0]), float(c["xy"][at][1]), float(o[0]), float(o[1]),
                                float(c["s"][1] - c["s"][0])]))
    if not free:
        return None
    fast.require(667, "tunnel_approach_lines")
    flat, offs = fast._ef.tunnel_approach_lines(
        np.ascontiguousarray(np.asarray([f[2] for f in free], np.float64).reshape(-1)),
        np.ascontiguousarray(np.concatenate(lines).reshape(-1)),
        np.r_[0, np.cumsum([len(ln) for ln in lines])].astype(np.int64), float(APPROACH_M), float(APPROACH_JOIN_M),
        float(APPROACH_NODE_M), float(APPROACH_COS))
    flat, offs = np.asarray(flat, np.float64).reshape(-1, 2), np.asarray(offs, np.int64)
    ext, steep = {}, set()  # (chain, end) -> (its approach's samples outward, the road's surface at the portal and them)
    for n, (i, e, row) in enumerate(free):
        pts = flat[offs[n]:offs[n + 1]]
        if len(pts) * row[4] < APPROACH_MIN_M:
            continue
        q = np.concatenate([np.asarray([row[:2]], np.float64), pts])
        g = np.asarray(owner._ends_ground(q), np.float64)
        if not np.isfinite(g).all():
            continue
        ext[(i, e)] = (pts, g)
        # (a road surface steeper than the model's grade over APPROACH_SLOPE_M: the plans' ground of something else
        # across the approach, a railway's bed at grade over the Harbor Tunnel's north mouths, 12-17 % along the road
        # for 40 m. Such an end is carried on all the same when the network can be solved so (Fort McHenry's east
        # approaches out of a pit in the elevation); when it cannot, these ends stay pinned and the rest is solved)
        k = max(1, int(round(APPROACH_SLOPE_M / row[4])))
        if len(g) > k and float(np.abs(g[k:] - g[:-k]).max()) > GRADE * k * row[4]:
            steep.add((i, e))
    if not ext:
        return None
    got = _one_solve(owner, chains, active, ends, ext, mid)
    if got is not None or not steep:
        return got
    # (a steep end's surface is the bank the elevation has over the mouth, a railway's or the hill's: its road runs under
    # it on the line it comes in on, _road_lines. Pinned on top of that bank the Harbor Tunnel's north mouths stood 6 m
    # over their road, which climbed the bank in 20 m, and no tunnel was built for the 190 m behind them)
    lines = _road_lines(owner, chains, active, ends, ground)
    under = {k: v for k, v in ext.items() if k not in steep}
    for k in sorted(steep & lines.keys()):
        pts, g = ext[k]
        at = float(chains[k[0]]["s"][1] - chains[k[0]]["s"][0]) * np.arange(len(g))
        line = dnp.interp(at, grading.MOUTH_STEP_M * np.arange(len(lines[k])), lines[k])
        under[k] = (pts, np.where(at <= grading.MOUTH_STEP_M * (len(lines[k]) - 1), np.minimum(g, line), g))
    for trial in ([under] if steep & lines.keys() else []) + [{k: v for k, v in ext.items() if k not in steep}]:
        got = _one_solve(owner, chains, active, ends, trial, mid) if trial else None
        if got is not None:
            # (the cut is the one under the road's own surface, bank and all)
            return got[0], {k: (xy, za, ext[k][1]) for k, (xy, za, _g) in got[1].items()}, got[2]
    return None


def _approach_blends(owner, approaches):
    """{(chain, end): the metres before its outer end over which the solved approach's road goes back to its own height}
    of approaches (_one_solve's; earthfast tunnel_approach_blends), said once here for the grading that lays them on the
    road plans and for the lane check that reads them there (grading._approach_plans, roads._lanes_in_box). The tunnels at
    a short one's end are read from the cells round that end, so every process gets the same."""
    import grading
    import mapcells
    keys = sorted(approaches)
    if not keys:
        return {}
    xys = [np.asarray(approaches[k][0], np.float64)[:, :2] for k in keys]
    cells, pool = {}, {}
    r = STEP + APPROACH_NODE_M
    for xy in xys:
        if hasattr(owner, "_load") and float(dnp.hypot(*np.diff(xy, axis=0).T).sum()) < grading.APPROACH_BLEND_M:
            q = xy[-1] + np.array([(-r, -r), (-r, r), (r, -r), (r, r)])
            la, lo, _ = owner.frame.enu_to_geodetic(q[:, 0], q[:, 1], np.zeros(len(q)))
            for a, b in zip(np.asarray(la), np.asarray(lo)):
                ck = mapcells.cell_of(float(a), float(b))
                cells[str(ck)] = ck
    for k in sorted(cells):
        owner._load(cells[k], pool, {})
    tunnels = [xy for xy in (np.asarray(pool[k][1], np.float64)[:, :2] for k in sorted(pool, key=str))
               if len(xy) >= 2 and np.isfinite(xy).all()]
    fast.require(710, "tunnel_approach_blends")
    got = np.asarray(fast._ef.tunnel_approach_blends(
        np.ascontiguousarray(np.concatenate(xys).reshape(-1)),
        np.ascontiguousarray(np.concatenate([np.asarray(approaches[k][1], np.float64) for k in keys])),
        np.ascontiguousarray(np.concatenate([np.minimum(np.asarray(approaches[k][1], np.float64)
                                                        - np.asarray(approaches[k][2], np.float64), 0.0) for k in keys])),
        np.r_[0, np.cumsum([len(xy) for xy in xys])].astype(np.int64),
        np.ascontiguousarray(np.concatenate(tunnels).reshape(-1)) if tunnels else np.zeros(0),
        np.r_[0, np.cumsum([len(xy) for xy in tunnels])].astype(np.int64), float(grading.APPROACH_BLEND_M),
        float(APPROACH_BACK_GRADE), float(STEP), float(APPROACH_NODE_M), float(APPROACH_COS)), np.float64)
    return {k: float(v) for k, v in zip(keys, got)}


def _approaches_again(z, held, k0, targets, weights, lowers, uppers, params, offsets, spans):
    """_one_solve's floors with side-by-side bores held at one (held: tunnel_twin_hold's, the tunnels' samples alone)
    and each approach solved once more to its portal as held: the approach's samples with the portal's and the next
    one's inside it held at their heights (the floor's height and grade there), the approach's bounds and targets as
    before, the curve limit from the one the network was solved on (k0) down APPROACH_K. An approach whose portal the
    hold lowered must fall further to it: on its own curve, not by the hold's own ease (a slip lane's approach
    turning away from the bore it joins stepped 0.4 m where the two stopped being side by side). Where that cannot be
    solved the approach keeps its profile, lowered by the portal's change eased out over APPROACH_HOLD_M."""
    out = held.copy()
    jobs = []               # (chain, the approach's samples, the outermost first, then the portal's and the next inside)
    for j, (n0, m) in enumerate(spans):
        a, b = int(offsets[j]), int(offsets[j + 1])
        for idx in ((np.arange(a, a + n0 + 2) if n0 > 0 and m >= 2 else None),
                    (np.arange(b - 1, a + n0 + m - 3, -1) if b - a - n0 - m > 0 and m >= 2 else None)):
            if idx is None:
                continue
            if len(idx) >= 3 and np.abs(held[idx] - z[idx]).max() > 1e-6:
                jobs.append((j, idx))
    if not jobs:
        return out
    cat = lambda v: np.concatenate([np.concatenate(v)[idx] for _j, idx in jobs])     # noqa: E731
    t, w, lo, up = cat(targets), cat(weights), cat(lowers), cat(uppers)
    offs = np.r_[0, np.cumsum([len(idx) for _j, idx in jobs])].astype(np.int64)
    for n, (_j, idx) in enumerate(jobs):
        a, e = offs[n], offs[n + 1]
        # (the approach's own samples beside another bore's tunnel (portals staggered along the road: the hold's answer
        # there is that bore's floor where it is the lower): under that floor, one surface across the row and the
        # row's roof clear over it; no pin: the approach is one curve all along)
        cap = held[idx[:-2]] < z[idx[:-2]] - 1e-6
        up[a:e - 2] = np.where(cap, np.minimum(up[a:e - 2], held[idx[:-2]]), up[a:e - 2])
        lo[a:e - 2] = np.minimum(lo[a:e - 2], up[a:e - 2])
        t[a:e - 2] = np.minimum(t[a:e - 2], up[a:e - 2])
        lo[e - 2:e] = up[e - 2:e] = t[e - 2:e] = held[idx[-2:]]
    for n, (j, idx) in enumerate(jobs):         # (each approach on its own: one that cannot be solved is eased alone)
        a, e = int(offs[n]), int(offs[n + 1])
        solved = None
        if bool((lo[a:e] <= up[a:e] + 1e-9).all()):
            for k in [v for v in (K,) + tuple(APPROACH_K) if v <= k0]:
                prm = np.asarray([params[j]], np.float64).copy()
                prm[:, 1] = k
                zz, info = fast._ef.carriageway_profiles(
                    np.ascontiguousarray(t[a:e]), np.ascontiguousarray(w[a:e]), np.ascontiguousarray(lo[a:e]),
                    np.ascontiguousarray(up[a:e]), np.asarray([0, e - a], np.int64), prm, np.zeros((0, 5), np.int64),
                    np.zeros(0), carriageways.ROUNDS, math.inf)
                if info["converged"] and info["feasible"]:
                    solved = np.asarray(zz, np.float64)
                    break
                if info["timed_out"] or not info["infeasible"]:
                    break
        if solved is not None:
            out[idx[:-2]] = solved[:-2]
        else:
            d = np.arange(len(idx) - 2, 0, -1) * params[j][3] / APPROACH_HOLD_M      # (m out of the portal / the reach)
            d = np.clip(d, 0., 1.)
            out[idx[:-2]] = z[idx[:-2]] + (held[idx[-2]] - z[idx[-2]]) * (1. - d * d * (3. - 2. * d))
    return out


def _one_solve(owner, chains, active, ends, ext, mid):
    """_one_profile's solve with the approaches ext ({(chain, end): (samples outward, the road's surface at the portal
    and them)}); a free end without one pinned. None: not solved so. chains' "portal" is not changed."""
    local = {i: j for j, i in enumerate(active)}
    portal = {i: np.asarray(chains[i]["portal"], np.float64).copy() for i in active}
    fast.require(667, "tunnel_profile_bounds")
    prm = np.asarray([COVER, BOX_NEED_M, GRADE, APPROACH_CUT_M, .2, APPROACH_W, APPROACH_W_END, APPROACH_END_M, 1.,
                      APPROACH_W_BOX], np.float64)
    targets, weights, lowers, uppers, params, xys, ss, spans, holds, olds = [], [], [], [], [], [], [], [], [], []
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
            elif len(ends[node(c["xy"][at])]) == 1 and (i, at) not in mid:
                pin[e] = float(portal[i][e])
        gx = np.concatenate([a0[1][:0:-1] if a0 else g[:0], g, a1[1][1:] if a1 else g[:0]])
        xy = np.concatenate([a0[0][::-1] if a0 else c["xy"][:0], c["xy"], a1[0] if a1 else c["xy"][:0]])
        sx = (np.arange(n0 + m + n1) - n0) * h          # (the tunnel's own arcs from 0, as c["s"]: linspace's step)
        wet = np.concatenate([np.zeros(n0, bool), np.asarray(c["wet"], bool), np.zeros(n1, bool)])
        got = fast._ef.tunnel_profile_bounds(
            np.ascontiguousarray(sx), np.ascontiguousarray(gx), np.ascontiguousarray(wet), int(n0), int(n1),
            float(pin[0]), float(pin[1]), prm)
        t, w, lo, up = (np.asarray(v, np.float64).copy() for v in got[:4])
        sl = slice(n0, n0 + m)
        olds.append(np.asarray(got[4], bool)[sl])
        t[sl], w[sl], up[sl] = _survey(owner, c, s, np.asarray(c["wet"], bool), t[sl], w[sl], up[sl])
        up[sl] = np.minimum(up[sl], c["under"])
        targets.append(t); weights.append(w); lowers.append(lo); uppers.append(up)
        params.append([GRADE, K, 2.e4, h, 200.])
        xys.append(xy); ss.append(sx); spans.append((n0, m))
        holds.append(np.concatenate([np.zeros(n0), np.ones(m), np.zeros(n1)]))
    offsets = np.r_[0, np.cumsum([len(t) for t in targets])].astype(np.int64)
    pack = lambda a: np.ascontiguousarray(np.concatenate(a), np.float64)
    rows = []
    for adjacent in ends.values():
        selected = [(local[i], spans[local[i]][0] + (0 if at == 0 else spans[local[i]][1] - 1))
                    for i, at in adjacent if i in local]
        for a in selected[1:]:
            rows.append([a[0], a[1], selected[0][0], selected[0][1], 0])
    for (i, at), (b, k) in sorted(mid.items()):
        if i in local and b in local:       # (a lane joining a bore inside the tunnel: at the bore's floor there)
            rows.append([local[i], spans[local[i]][0] + (0 if at == 0 else spans[local[i]][1] - 1),
                         local[b], spans[local[b]][0] + k, 0])
    if any(bool((lo > up + 1e-9).any()) for lo, up in zip(lowers, uppers)):
        return None
    fast.require(677, "subsea profiles")
    # (the model's curve first; a network that cannot run through its portals on it (water close behind a portal with a
    # short approach: the floor has to be under the bed's cover there, the Harbor Tunnel's north end) on a tighter one,
    # APPROACH_K: still one curve through the mouth, 0.1 / 0.2 g at 70 mph for 10 / 5 m per %)
    for k in (K,) + tuple(APPROACH_K):
        prm_k = np.asarray(params, np.float64).copy()
        prm_k[:, 1] = k
        z, info = fast._ef.carriageway_profiles(
            pack(targets), pack(weights), pack(lowers), pack(uppers), offsets, prm_k,
            np.asarray(rows, np.int64).reshape(-1, 5), np.zeros(len(rows)), carriageways.ROUNDS, math.inf)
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
        # (side-by-side bores at one floor inside the tunnel, the lower: holds is 0 on every approach's samples. The
        # held floors' approaches are then solved once more below, each to its own portal as held)
        fast.require(667, "tunnel_twin_hold")
        # (... and once more while that moves anything: a bore whose portal lies further out than its neighbour's runs
        # beside the neighbour's approach for its first metres, and takes that approach's fall to its held portal: the
        # Elbtunnel's west bores stepped 0.2 m in 8 m where their neighbours' tunnels began)
        for _round in range(HOLD_ROUNDS):
            held = np.asarray(fast._ef.tunnel_twin_hold(
                pack([v.reshape(-1) for v in xys]), np.ascontiguousarray(z, np.float64), pack(ss), offsets,
                np.asarray([chains[i]["width"] / 2 for i in active], np.float64),
                float(TWIN_GAP_M), float(TWIN_COS), float(HOLD_DZ_FULL_M), float(HOLD_DZ_OFF_M), float(TWIN_EASE_M),
                float(TWIN_EASE_GRADE), float(TWIN_EASE_GROW), pack(holds)), np.float64)
            again = _approaches_again(z, held, k, targets, weights, lowers, uppers, params, offsets, spans)
            done = float(np.abs(again - z).max()) <= HOLD_DONE_M
            z = again
            if done:
                break
    floors, approaches = [], {}
    for j, i in enumerate(active):
        n0, m = spans[j]
        zc = z[offsets[j]:offsets[j + 1]]
        floors.append(zc[n0:n0 + m])
        c = chains[i]
        # (each approach: its points from the portal outward, its solved heights, the road's own surface there)
        if (i, 0) in ext:
            approaches[(i, 0)] = (np.concatenate([c["xy"][:1], ext[(i, 0)][0]]), zc[n0::-1].copy(), ext[(i, 0)][1])
        if (i, 1) in ext:
            approaches[(i, 1)] = (np.concatenate([c["xy"][-1:], ext[(i, 1)][0]]), zc[n0 + m - 1:].copy(),
                                  ext[(i, 1)][1])
    return np.concatenate(floors), approaches, np.concatenate(olds)


def _opened(parts, sequences):
    """The chains, each ring of several parts (a chain back at its own start) as two that share both their ends. A ring
    has no portal of its own, but the network it hangs on has: a ring of service roads (179 m) under the Domain left the
    whole Sydney Harbour Tunnel out, a ring of bus lanes Boston's Ted Williams Tunnel. Pure."""
    out = []
    for seq in sequences:
        (i, rev), (j, back) = seq[0], seq[-1]
        ring = node(parts[i][1][-1 if rev else 0]) == node(parts[j][1][0 if back else -1])
        out += [seq[:1], seq[1:]] if ring and len(seq) > 1 else [seq]
    return out


def _under_dry(chains, active):
    """Sets each active chain's "under": the height its floor must keep under where it crosses a dry tunnel of the
    network's (inf elsewhere). The bore has to go deep all the same, so it passes below: the Hugh L. Carey Tunnel and the
    Battery Park Underpass in New York crossed 2-3 m apart in height, each tube's wall and roof in the other's lanes
    (GitHub #1059). The dry one's floor is taken where its own rule puts it, roads.BURY_NEED_M under the ground (it is
    solved on its own); only through roads (roads.BURY_CLASSES), not a garage. True: some chain has one."""
    import roadmesh
    import roads
    dry = [c for i, c in enumerate(chains) if i not in active and c["spec"].cls in roads.BURY_CLASSES]
    some = False
    for i in active:
        c = chains[i]
        c["under"] = np.full(len(c["s"]), np.inf)
        lo, hi = c["xy"].min(0), c["xy"].max(0)
        near = [d for d in dry if (d["xy"].min(0) <= hi).all() and (d["xy"].max(0) >= lo).all()]
        if not near:
            continue
        on = np.asarray(fast._ef.tunnel_street_marks(
            np.ascontiguousarray(c["xy"]), np.ascontiguousarray(c["s"]),
            np.ascontiguousarray(np.concatenate([d["xy"] for d in near])),
            np.r_[0, np.cumsum([len(d["xy"]) for d in near])].astype(np.int64),
            np.asarray([d["width"] / 2 + roadmesh.TUNNEL_SHOULDER for d in near], np.float64),
            float(c["width"] / 2 + roadmesh.TUNNEL_SHOULDER), float(roads.TUNNEL_ROAD_MIN_SIN),
            float(roads.TUNNEL_PORTAL_END_M))) > 0
        c["under"][on] = c["ground"][on] - roads.BURY_NEED_M - UNDER_TUBE_M
        some = some or bool(on.any())
    return some


def _profiles(owner, comp, pool, roads_ground=None):
    """{part key: floor array} and actual wet-chain membership; None on an unsolved/missing-input bore."""
    if owner.water is None:
        return None
    keys = sorted(comp)
    parts = [(k, np.asarray(pool[k][1], np.float64)) for k in keys]
    sequences = _opened(parts, carriageways.chains(parts, tol=1e-6))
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
                           width=max(pool[parts[i][0]][0].width for i, _ in seq), spec=pool[parts[seq[0][0]][0]][0]))
    # The resolver can gather nearby parallel/crossing bores. Only coincident source ends are topology here.
    groups = list(range(len(chains)))
    def root(i):
        while groups[i] != i:
            groups[i] = groups[groups[i]]; i = groups[i]
        return i
    for adjacent in ends.values():
        for a, _ in adjacent[1:]: groups[root(a)] = root(adjacent[0][0])
    # (t1j, BNE_ROADSYS=surface) a chain's end inside another chain's carriageway away from its ends: a lane joining a
    # bore inside the tunnel (earthfast tunnel_mid_joins), no portal: {(chain, at): (the other chain, its sample)}; the
    # two are one network
    mid = {}
    import roads
    if roads.UNDERWATER_BOX and ONE_PROFILE and len(chains) >= 2:
        fast.require(667, "tunnel_mid_joins")
        got = np.asarray(fast._ef.tunnel_mid_joins(
            np.ascontiguousarray(np.concatenate([c["xy"].reshape(-1) for c in chains]), np.float64),
            np.r_[0, np.cumsum([len(c["s"]) for c in chains])].astype(np.int64),
            np.asarray([c["width"] / 2 for c in chains], np.float64),
            np.asarray([len(ends[node(c["xy"][at])]) == 1 for c in chains for at in (0, -1)], bool),
            float(MID_JOIN_M), int(MID_JOIN_SKIP)), np.int64).reshape(-1, 2)
        for n, (b, k) in enumerate(got.tolist()):
            if b >= 0:
                mid[(n // 2, 0 if n % 2 == 0 else -1)] = (int(b), int(k))
                groups[root(n // 2)] = root(int(b))
    free = {root(i): [] for i in range(len(chains))}
    for adjacent in ends.values():
        if len(adjacent) == 1 and adjacent[0] not in mid:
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
    under = _under_dry(chains, set(active))
    if roads.UNDERWATER_BOX and ONE_PROFILE and roads_ground is not None:
        got = _one_profile(owner, chains, active, ends, roads_ground, mid)
        if got is None and under:       # (no room to pass below: as if nothing crossed)
            for i in active:
                chains[i]["under"][:] = np.inf
            under = False
            got = _one_profile(owner, chains, active, ends, roads_ground, mid)
        if got is not None:
            z, appr, old = got
            result, olds = {}, {}
            for k, (i, s) in locations.items():
                if i in local:
                    j = local[i]
                    result[k] = dnp.interp(s, chains[i]["s"], z[offsets[j]:offsets[j + 1]])
                    # (the part's points on a pinned portal's side: no box there, roads.TunnelProfiles._solve)
                    olds[k] = dnp.interp(s, chains[i]["s"], old[offsets[j]:offsets[j + 1]].astype(np.float64)) > .5
            # (each approach under the part its portal is an end of: (is it the part's last point, xy, z, the road's own
            # surface, the metres before its outer end over which the road goes back to it))
            approaches, blends = {}, _approach_blends(owner, appr)
            for (i, e), (xy, za, ga) in sorted(appr.items()):
                key, rev = chains[i]["keys"][e]
                approaches.setdefault(key, []).append((bool((e == 1) != rev), xy, za, ga, blends[(i, e)]))
            # (the ends joined to another bore inside the tunnel: no mouth there, roads.TunnelProfiles._solve)
            joins = set()
            for (i, at) in sorted(mid):
                if i in local:
                    key, rev = chains[i]["keys"][0 if at == 0 else 1]
                    joins.add((key, bool((at != 0) != rev)))
            return result, membership, approaches, joins, olds
    low = {} if roads.UNDERWATER_BOX else _road_portals(owner, chains, active, ends, roads_ground)
    for (i, e), p in low.items():
        chains[i]["portal"] = np.where(np.arange(2) == e, p, chains[i]["portal"])
    targets, weights, lowers, uppers, reaches, ramps, params = [], [], [], [], [], [], []
    for i in active:
        c = chains[i]; s = c["s"]; wet = c["wet"]
        t = dnp.interp(s, [0., s[-1]], c["portal"])
        t0 = t
        if any((i, e) in low for e in (0, 1)):      # (no deeper than its road: its approach goes no lower either)
            t = np.minimum(t, np.maximum(c["ground"] - LAND_NEED_M, min(c["portal"]) - 1.))
        w = np.where(wet, 1., .2 if t0 is t else 1.)
        t = np.where(wet, c["ground"] - COVER, t)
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
        # (a floor leaves its portal at the grade at most: a dry ground under that reach cannot bound it there. Used
        # only when the bounds as they are cannot be met: the second solve below, RELAX)
        ramp = np.full(len(s), -np.inf)
        for at in (0, -1):
            if np.isfinite(lower[at]):
                ramp = np.maximum(ramp, lower[at] - GRADE * np.abs(s - s[at]))
        reach = np.where(wet, upper, np.maximum(upper, ramp))
        ramps.append(ramp)
        targets.append(t); weights.append(w); lowers.append(lower); uppers.append(upper); reaches.append(reach)
        params.append([GRADE, K, 2.e4, s[-1] / (len(s) - 1), 200.])
    rows = []
    for adjacent in ends.values():
        selected = [(local[i], at) for i, at in adjacent if i in local]
        for a in selected[1:]: rows.append([a[0], a[1], selected[0][0], selected[0][1], 0])
    pack = lambda a: np.ascontiguousarray(np.concatenate(a), np.float64)
    fast.require(677, "subsea profiles")
    solve = lambda up, k=K: fast._ef.carriageway_profiles(pack(targets), pack(weights), pack(lowers), up, offsets,
        np.asarray([[g, k, *q] for g, _, *q in params], np.float64), np.asarray(rows, np.int64).reshape(-1, 5), np.zeros(len(rows)), carriageways.ROUNDS, math.inf)
    ok = lambda info: info["converged"] and info["feasible"]
    below = [np.minimum(u, chains[i]["under"]) for i, u in zip(active, uppers)] if under else []
    if below and not any((lo > up).any() for lo, up in zip(lowers, below)):
        for k in (K, *APPROACH_K):      # (below the dry tunnels it crosses, on a tighter curve if need be; else as ever)
            z, info = solve(pack(below), k)
            if ok(info) or info["timed_out"] or not info["infeasible"]:
                break
    if not below or any((lo > up).any() for lo, up in zip(lowers, below)) or not ok(info):
        z, info = solve(pack(uppers))
    if RELAX and not ok(info) and info["infeasible"] and not info["timed_out"]:
        # A dry ground falling inward from a portal faster than the grade (the Fort McHenry Tunnel's bore 2: its west
        # portal's point on the DEM's wall of the approach cut, 4.8 m, the street over the bore 28 m in 2.5 m: 8.2 %
        # asked, 8 % allowed; 2026-11-13): no floor leaves its portal steeply enough to stay under it, so there the
        # floor is held under the portal's reach instead (wet ground keeps its cover). Only after the bounds as they
        # are failed: every network solved before is solved by the same call on the same bounds. (RELAX off:
        # such a network is infeasible, and final below.)
        up = pack(reaches)
        # Then the bed near the shores the same way: the sea model's bed falls to its full depth at the bank, and COVER
        # under it there cannot be reached (Cork's Jack Lynch Tunnel 7 m short 108 m from its portal, GitHub #1204; the
        # George Massey Tunnel 9 m at 72 m): the tube lies as shallow as the ramp down needs, no shallower, with
        # COVER under the bed beyond. The dip of a short one needs a tighter curve (APPROACH_K) on top.
        shores = pack([np.maximum(u, r) for u, r in zip(uppers, ramps)])
        for bound, k, what in [(up, K, "dry ground")] + [(shores, k, "shores") for k in (K, *APPROACH_K)]:
            if not info["infeasible"] or info["timed_out"]:
                break
            if np.array_equal(bound, pack(uppers)) and k == K:
                continue
            z, info = solve(bound, k)
            if ok(info):
                log.info("subsea profile at %s solved with its %s under its portals' reach (curve %g)",
                         chains[active[0]]["name"] or "an unnamed tunnel", what, k)
                break
    if not ok(info):
        status = info["status"]
        with _failure_lock:
            _failure_counts[status] += 1
            count = _failure_counts[status]
        log.warning("subsea profile unsolved: %s (occurrence %d); grade %.6g, curve %.6g, bounds %.3g/%.3g m",
                    status, count, info["grade_excess"], info["curve_excess"], info["lower_shortfall_m"],
                    info["upper_excess_m"])
        if status in _FINAL_SOLVE_STATUSES and not info["timed_out"] and _final(
                owner, [c["xy"][e] for c in chains for e in (0, -1)], f"its bores cannot be solved ({status})"):
            return LEFT_OUT
        return None
    result = {}
    for k, (i, s) in locations.items():
        if i in local:
            j = local[i]
            result[k] = dnp.interp(s, chains[i]["s"], z[offsets[j]:offsets[j + 1]])
    return result, membership
