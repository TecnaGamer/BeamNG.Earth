"""Road revamp v2, "road shape first" (.claude/work/road-revamp-v2-road-shape-first-2026-11-19.md): the glue of the
Rust kernels in native/earthfast/src/roadshape. Switch BNE_ROADSHAPE (off / decks / sheet / profile; later full).

Phase P1b (earthfast 498, BNE_ROADSHAPE=decks; the user's go 2026-11-19 on banked decks and buried deck ends):
curved, skewed decks with buried ends for the SIMPLE structures. In a bridge chain's solve (roads.BridgeProfiles.
_chain_solve, shape_chain) each deck asks part_simple, the rule grading's bank_through asks too: its structure group
(structures.groups, S1's edge table, height free) read from the map round each of its ends (end_simple, bounded);
a group of road decks with no END_ON / OVERLAP edge whose JOIN edges form a path (earthfast.deck_simple: one deck or
twins, each perhaps in pieces end to end; plain overpasses, twins, mountain bridges) is simple. (The design said "one
or two members": roads._skew_decks carries a short bridge that is a segment of its own onto the roads at its ends, so
a plain overpass is three members joined end to end.) Each of its decks gets (earthfast.deck_shape):
- its line from the road's smooth line: each end with a road going on from it leaves along that road's direction (a
  cubic blend over up to BLEND_MAX_M), rows by the chord rule (CHORD_TOL_M, MAX_STEP_M). The cause it removes
  (KGBXY1DG, Baring Creek 48.67835 -113.59579): the map's bridge is one straight 21 m chord whose end vertex stays a
  9.6 degree corner (roadsmooth pins both vertices of a piece holding a connector, a side road 6 m before the deck),
  so the slab ran straight across a curving road;
- skewed end lines along the road or railway it crosses near each end (BNE_DECK_SKEW, on with the switch): the end
  rows of its slab, its road surface and its parapets (roadmesh.ribbons), and the approach's end row (roadmesh.build's
  deck-end weld); since earthfast 627 (the deck-end skew audit, 2026-11-25) only on a structure of SKEW_SPAN_MAX_M
  or less (a viaduct's ends are square), along the road, railway or mapped waterway (WATERWAYS) it crosses within
  SKEW_REACH_627_M, SKEW_MIN_DEG or more off square; where the US bridge inventory has a record of the structure
  (nbiskew.py, NBI item 34: nbi_record) its skew decides (BNE_DECK_SKEW=498: the old rule);
- buried ends: OVERLAP_M of its approach under a skirt that continues the slab and girders, its top SKIRT_TOP_M under
  the road at the abutment and SKIRT_DIP_M at the far end, its soffit up to a SKIRT_LIP_M lip (roadmesh.deck), in place
  of a step;
- its parapets follow the curved edges (they are the slab's edges).
Every other deck is drawn as before. The shape is published with the part (done, piers along the new line) and taken
over with it by every store (_adopt): every tile, the AI graph and the far bridges read one line per deck.

Off (the default): no code of this module runs; plans, facts and tiles are byte-identical. The switch is a BNE_*
build switch (revisit.keyed_env: in the plans', facts' and tiles' keys) with its version in revisit.SWITCH_VERSIONS."""
import math
import os

import numpy as np
import dmath
import dnp
import mapgeom

MODE = os.environ.get("BNE_ROADSHAPE", "off")
DECKS = MODE in ("decks", "sheet", "profile")     # (P2's sheet builds on P1b's decks)
SHEET = MODE in ("sheet", "profile")    # P2b: exits off bridges as one deck (deck_sheets)
PROFILE = MODE == "profile"             # P3a: sheet, and the joint profile through the abutments solved in SHADOW
                                        # (profile_published: nothing built reads it)
DEBUG = os.environ.get("BNE_ROADSHAPE_DEBUG", "") in ("1", "on", "true")   # P2a's fork records written beside the
                                        # build (shadow_forks, forkprobe's input): a developer's switch, never a player's
SKEW = DECKS and os.environ.get("BNE_DECK_SKEW", "on") not in ("off", "0", "false")

CHORD_TOL_M = 0.01          # m: a row piece's largest departure from the curve (the design's 2 cm chord rule, less the
                            # tiles' own thinning of the rows, ROWS_SIMPLIFY_M)
ROWS_SIMPLIFY_M = 0.005     # m: roads._deck_rows' RDP tolerance on a shaped deck's rows (its collinear rows only)
MAX_STEP_M = 4.0            # m between rows at most
BLEND_MAX_M = 30.0          # m of a deck re-shaped from an end at most
APPROACH_DEG = 25.0         # a road going on from a deck's end within this of the deck: its approach
JOIN_M = 0.75               # m: a line's end this near a deck's end goes on from it (roads.GAP_JOIN_M)
OVERLAP_M = 10.0            # m of its approach a buried end runs over (the design's 10-25 m, vanilla Italy's 25 m)
SKEW_REACH_M = 40.0         # m along the deck from its end to the crossing it is the end of (structprobe's)
SKEW_MIN_CROSS_DEG = 15.0   # a line meeting the deck flatter than this runs along it (structprobe's)
SKEW_MAX_DEG = 60.0         # an end line at most this off square (clamped)
SKEW_BEND_DEG = 30.0        # the deck turning more between the crossing and its end: square (the design: no skew on decks
                            # curving more than 30 degrees)
DEV_MIN_M = 0.5             # m a blend may leave the deck's mapped line in any case ...
DEV_SHARE = 0.1             # ... or this share of its length (more: the road going on is another's)
AMBIG_DEG = 10.0            # two roads going on within this of each other from a deck's end: a fork, no approach
DIR_M = 10.0                # m of a road its direction is read over
SKEW_NEAR_M = 1.0           # m: a crossing nearer the end than this joins it (structprobe's)
NEAR_M = 60.0               # m round a deck the lines are offered to the kernel from
SKIRT_TOP_M = 0.05          # m a buried end's top lies under the deck's top at the abutment ...
SKIRT_DIP_M = 0.45          # ... and at its far end (the design's 0.3-0.5 m)
SKIRT_LIP_M = 0.3           # m of slab at its far end (the soffit pulled up to a lip)
SKIRT_GRADE_MAX = 0.08      # the deck's end grade carried over the skirt at most

# (earthfast 627, the deck-end skew audit 2026-11-25: every mapped bridge end of the 66-place corpus against NBI item
# 34 (200 US ends) and the finest aerials: the 498 rule skewed every end with a crossing within SKEW_REACH_M, long
# viaducts' too, 64 % right. A short structure's ends follow the line it crosses even where the abutment stands well
# back from it (Maryland's 7.5 cm aerials: 15-21 m back, skewed), a viaduct's are square: the structure's length is
# the one threshold kept (fitted on four states and scored on the fifth, rotating: 72 % held out, 78 % in sample; the
# four-threshold fit with a set-back limit scored 77 % in sample but 67 % held out))
SKEW_SPAN_MAX_M = 100.0     # m: a structure (its decks end to end) longer than this ends square (a viaduct)
SKEW_SET_MAX_M = 1000.0     # m an end may stand off the crossed line's edge (no limit: see above)
SKEW_MIN_DEG = 5.0          # a crossing nearer square than this: a square end
SKEW_REACH_627_M = 80.0     # m along the structure from its end to the crossing it is the end of (627)
# the mapped waterways a deck end may be the abutment of (OSM waterway=; ditches and brooks under a road are culverts)
WATERWAYS = ("river", "stream", "canal", "drain")
SKEW_627 = SKEW and os.environ.get("BNE_DECK_SKEW", "on") not in ("498",)   # (498: the old rule, for comparisons)

PARAMS = np.array([CHORD_TOL_M, MAX_STEP_M, BLEND_MAX_M, dmath.cos(math.radians(APPROACH_DEG)), JOIN_M, OVERLAP_M,
                   SKEW_REACH_627_M if SKEW_627 else SKEW_REACH_M, dmath.sin(math.radians(SKEW_MIN_CROSS_DEG)), dmath.cos(math.radians(SKEW_MAX_DEG)),
                   dmath.cos(math.radians(SKEW_BEND_DEG)), DEV_MIN_M, DEV_SHARE, dmath.cos(math.radians(AMBIG_DEG)),
                   DIR_M, SKEW_NEAR_M]
                  + ([SKEW_SPAN_MAX_M, SKEW_SET_MAX_M, dmath.cos(math.radians(SKEW_MIN_DEG))] if SKEW_627 else []),
                  np.float64)
VERSION = 627 if SKEW_627 else 505  # the earthfast kernels (498 on its branch; merged into try598 as 505; 627: the
                                    # skew's abutment rule, waterways, the lines' half widths)
SKEW_DUMP = os.environ.get("ROADSHAPE_SKEW_DUMP") or None     # (tools only: each deck end's skew numbers, JSON lines)


def simple_members(members, got):
    """[bool] per member of structures.groups' members / output got: is its group simple (earthfast.deck_simple)."""
    import fast
    fast.require(VERSION, "deck_simple")
    if not members:
        return []
    return [bool(v) for v in fast._ef.deck_simple([int(r) for r in got["root"]], [int(d) for d in got["dup"]],
                                                  [(int(e[0]), int(e[1]), int(e[2])) for e in got["edges"]],
                                                  [int(m["kind"]) for m in members])]


# ---- which decks are simple: ONE rule for the deck and the plans (v2 P1b fix) --------------------------------------
# The deck's simplicity was decided from its whole bridge chain (shape_chain's groups) and grading's from the decks
# within 110 m of the road's end (Grader._deck_end_simple_at): where they disagreed a banked approach met a level deck
# (or the reverse), a cross-slope step at the abutment (Codex review of P1b). Grading plans before any chain is solved
# (the chain solves read the plans), so it cannot read the chain's record; both now take end_simple, a bounded local
# rule that is a function of the map alone (same function, same inputs: the cells' road decks from cell_decks, height
# free, grouped in a frame at the deck's own end), and a deck is simple when it is simple at BOTH its ends
# (part_simple; grading's bank_through asks the same pair for the deck the road ends on).
GROUP_MAX_M = 1000.0        # m: a simple structure's points' box diagonal at most (larger: not simple, its group not
                            # read whole round one end)
GROUP_MAX_N = 48            # members at most
END_CELLS_MAX = 32          # map cells end_simple may need (more: not simple)
COPY_PAD_M = 60.0           # m round a deck's ring its copies' cells are read in (grading.STRUCT_COPY_PAD_M)
END_CLEAR_M = 5.0           # m: no other structure's deck end this near a simple deck's end (2 x grading's
                            # APPROACH_TOUCH_M: a road end within its touch of both could lead onto either)
_M_PER_DEG_LAT = 110574.0   # m per degree of latitude at least (pads in degrees: always at least the metres asked)
_M_PER_DEG_LON = 111320.0   # m per degree of longitude at the equator


def cell_decks(feats):
    """One map cell's road decks as end_simple reads them: {(fid, part key): (ring lon / lat (k, 2), spec, level,
    box [lon0, lat0, lon1, lat1])} (the parts, keys, specs and levels the bridge chains load: roads.BridgeProfiles'
    keys_of / parts_of / specs_of / levels_of; a key twice in a feature: its longest ring). Kept on the features when
    made without a fault (a spec rule's fallback answers this call alone)."""
    if feats is None or not len(feats):
        return {}
    st = feats.__dict__
    got = st.get("_roadshape_decks")
    if got is not None:
        return got
    import revisit
    import roads as roadsmod
    out = {}
    with revisit.scope() as b:
        bp = roadsmod.BridgeProfiles
        bs = bp.specs_of(feats)
        for i in range(len(feats)):
            if bs[i] is None:
                continue
            fid = str(feats.ids[i])
            lvls = bp.levels_of(feats, i)
            for j, (pk, ring) in enumerate(roadsmod._keyed(bp.keys_of, bp.parts_of, feats, i)):
                ring = np.ascontiguousarray(np.asarray(ring, np.float64)[:, :2])
                k = (fid, pk)
                if len(ring) < 2 or not np.isfinite(ring).all() or (k in out and len(ring) <= len(out[k][0])):
                    continue
                box = np.r_[ring.min(0), ring.max(0)]
                out[k] = (ring, bs[i], float(lvls[j]) if j < len(lvls) else 1.0, box)
    if b.complete:
        st["_roadshape_decks"] = out
    return out


def _skey(k):
    return (str(k[0]), str(k[1]))


def _better(v, old):
    """Of two copies of one deck (cell_decks' values): the one with the most points, then the least by its bytes (the
    same copy whatever cells were read first)."""
    return old is None or len(v[0]) > len(old[0]) or (len(v[0]) == len(old[0]) and v[0].tobytes() < old[0].tobytes())


def _pads(box, m):
    """(pad lat, pad lon) degrees covering m metres round the box [lon0, lat0, lon1, lat1]."""
    pl = m / _M_PER_DEG_LAT
    lat = min(89.9, max(abs(float(box[1])), abs(float(box[3]))) + pl)
    return pl, m / (_M_PER_DEG_LON * max(0.05, dmath.cos(math.radians(lat))))


def _reach(half):
    """m: structures.halo's reach of a deck of half width half (the farthest a deck one structure with it can lie)."""
    import structures
    return 1.1 * (min(float(half), structures.HALF_MAX_M) + structures.HALF_MAX_M + structures.TOUCH_M)


def _cells(box, m):
    import mapcells
    pl, po = _pads(box, m)
    w, e = mapcells.lon_span([float(box[0]), float(box[2])])    # (tq259 r12: a box across +-180: east past 180)
    return {str(c): c for c in mapcells.cells_for_bbox(float(box[1]) - pl, w - po, float(box[3]) + pl, e + po)}


def end_simple(cell_fn, key, end, ll):
    """Is deck `key` (a (fid, part key) of cell_decks) simple as seen from its end `end` (0: its ring's first point,
    1: its last)? ll: (lon, lat) near that end (the caller's copy of it), where the reading starts. cell_fn(cell) -> the
    cell's roads features.

    Its group G: the structure group (structures.groups, height free: every deck at 0, levels as the chains load them)
    of the deck among the road decks near it, every deck read whole (every cell of its ring, COPY_PAD_M round it) and
    every cell within reach (structures.halo's) of each member read. Grown as a fixpoint: the group of the decks near
    the last group, until it holds still; each group so found is part of the true one (edges are pairwise and every
    deck is whole when grouped), so it only grows, and the fixpoint IS the true group whichever cells were read first
    (each member's partners all lie within its reach). True when G is simple (earthfast.deck_simple), at most
    GROUP_MAX_N members and GROUP_MAX_M across; False as soon as a part of it is over either, or when the cells its
    reading needs pass END_CELLS_MAX (the cells needed so far are always among the final set's: the same answer from
    any start). The grouping runs in a frame at the deck's own end (its whole ring's, from the map): one key and end,
    one answer, bit for bit, whoever asks. A pure function of the map round the structure."""
    import geodesy
    import mapcells
    import roads as roadsmod
    import roadsys
    import structures
    cells = {}                  # str(cell) -> cell_decks
    decks = {}                  # key -> its best copy over the cells read
    idx = [None]                # (keys sorted, their boxes (n, 4)) of decks

    def load(need):
        for s in sorted(need):
            if s in cells:
                continue
            got = cell_decks(roadsys.road_layer(cell_fn, need[s]))     # (r13 I2: one record)
            cells[s] = got
            for k, v in got.items():
                if _better(v, decks.get(k)):
                    decks[k] = v
                    idx[0] = None

    try:
        ll = (float(ll[0]), float(ll[1]))
        load(_cells(np.array([ll[0], ll[1], ll[0], ll[1]]), _reach(structures.HALF_MAX_M)))
        group = {key}
        for _ in range(END_CELLS_MAX + GROUP_MAX_N + 16):   # (never reached: each pass reads a cell or grows the group)
            if key not in decks:
                return False
            if idx[0] is None:
                ks = sorted(decks, key=_skey)
                idx[0] = (ks, np.array([decks[k][3] for k in ks], np.float64).reshape(-1, 4))
            ks, boxes = idx[0]
            # the decks within reach of a member (by their boxes in degrees: the same set from any frame; longitudes
            # by mapcells.lon_spans / lon_overlaps: a neighbour across +-180 is in reach, tq259 r12)
            bw, be = mapcells.lon_spans(boxes[:, 0], boxes[:, 2])
            need = {}
            hit = np.zeros(len(ks), bool)
            for k in sorted(group, key=_skey):
                v = decks.get(k)
                if v is None:
                    continue
                r = _reach(float(v[1].width) / 2)
                pl, po = _pads(v[3], r)
                vw, ve = mapcells.lon_span([float(v[3][0]), float(v[3][2])])
                hit |= (mapcells.lon_overlaps(bw, be, vw - po, ve + po)
                        & (boxes[:, 1] <= v[3][3] + pl) & (boxes[:, 3] >= v[3][1] - pl))
                need.update(_cells(v[3], r))
            near = [ks[i] for i in np.flatnonzero(hit)]
            for k in near:
                need.update(_cells(decks[k][3], COPY_PAD_M))
            if len(need) > END_CELLS_MAX:
                return False
            if any(s not in cells for s in need):
                load(need)
                continue
            ring = decks[key][0]
            p = ring[0] if end == 0 else ring[-1]
            fr = geodesy.EnuFrame(float(p[1]), float(p[0]))
            members = []
            for k in near:
                ring, spec, lv, _b = decks[k]
                e, n, _ = fr.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
                xy = roadsmod.densify(roadsmod._dedupe(np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)],
                                                                axis=1)), roadsmod.DECK_STEP)
                xy = np.asarray(xy, np.float64)[:, :2]
                members.append(structures._member(k, spec, xy, np.zeros(len(xy)), lv, None, False))
            got = structures.groups(members)
            t = near.index(key)
            root = [int(r) for r in got["root"]]
            now = {near[i] for i in range(len(near)) if root[i] == root[t]}
            allp = np.concatenate([members[i]["xy"] for i in range(len(near)) if root[i] == root[t]])
            span = allp.max(0) - allp.min(0)
            if len(now) > GROUP_MAX_N or float(dnp.hypot(span[0], span[1])) > GROUP_MAX_M:
                return False
            if now == group:
                # (another structure's deck ending within END_CLEAR_M of this end, a stacked level's or a ramp's: a
                # road end there could be taken onto either, grading by the nearest, deck_end_at; neither is simple,
                # so the plans and both decks agree whichever it takes. Codex review of the fix)
                # (the way's own other parts not: one way split at a level change goes on through its joint, where no
                # approach ends; Strasbourg's tertiary decks lost their shape to it)
                for i, k in enumerate(near):
                    if k in now or str(k[0]) == str(key[0]):
                        continue
                    r = decks[k][0][[0, -1]]
                    e, n, _ = fr.geodetic_to_enu(r[:, 1], r[:, 0], 0.0)
                    if float(np.min(dnp.hypot(np.asarray(e, np.float64), np.asarray(n, np.float64)))) <= END_CLEAR_M:
                        return False
                return bool(simple_members(members, got)[t])
            group = now
    except ValueError:          # (cells_for_bbox: a deck over its cell limit; it only grows: the final answer too)
        return False
    return False


def part_simple(cell_fn, key, ll0, ll1):
    """Is deck `key` simple (end_simple at both its ends: ll0 / ll1 (lon, lat) near its first / last point)? The deck
    is shaped and banked (shape_chain) exactly when this holds, and grading keeps a banked road's bank onto it exactly
    then (Grader._deck_end_simple)."""
    return end_simple(cell_fn, key, 0, ll0) and end_simple(cell_fn, key, 1, ll1)


def deck_end_at(cell_fn, frame, xy, touch):
    """((fid, part key), end) of the road deck end nearest frame point xy within touch m (every deck near it read whole:
    each cell of its ring, COPY_PAD_M round it), its ring's ends ((lon, lat) x 2), or None. Ties: the least key."""
    import mapcells
    import roadsys
    la, lo, _ = frame.enu_to_geodetic(float(xy[0]), float(xy[1]), 0.0)
    q = np.array([float(lo), float(la), float(lo), float(la)])
    pl, po = _pads(q, touch)
    zone = (q[0] - po, q[1] - pl, q[2] + po, q[3] + pl)
    cells, decks = {}, {}
    need = _cells(q, touch)
    for _ in range(END_CELLS_MAX + 1):
        for s in sorted(need):
            if s not in cells:
                cells[s] = cell_decks(roadsys.road_layer(cell_fn, need[s]))   # (r13 I2: one record)
                for k, v in cells[s].items():
                    if _better(v, decks.get(k)):
                        decks[k] = v
        # (tq259 r12: longitudes by lon_spans / lon_overlaps: a deck across +-180 from the point is near)
        ks = sorted(decks, key=_skey)
        bx = np.array([decks[k][3] for k in ks], np.float64).reshape(-1, 4)
        bw, be = mapcells.lon_spans(bx[:, 0], bx[:, 2])
        ok = mapcells.lon_overlaps(bw, be, zone[0], zone[2]) & (bx[:, 1] <= zone[3]) & (bx[:, 3] >= zone[1])
        near = [ks[i] for i in np.flatnonzero(ok)]
        more = dict(need)
        for k in near:
            more.update(_cells(decks[k][3], COPY_PAD_M))
        if len(more) > END_CELLS_MAX:
            return None
        if all(s in cells for s in more):
            break
        need = more
    else:
        return None
    best, bd = None, float(touch)
    for k in near:
        ring = decks[k][0]
        for e in (0, 1):
            p = ring[0] if e == 0 else ring[-1]
            pe, pn, _ = frame.geodetic_to_enu(float(p[1]), float(p[0]), 0.0)
            d = float(dnp.hypot(float(pe) - float(xy[0]), float(pn) - float(xy[1])))
            if d <= bd and (best is None or d < bd):
                best, bd = (k, e), d
    if best is None:
        return None
    ring = decks[best[0]][0]
    return best[0], best[1], (tuple(float(v) for v in ring[0]), tuple(float(v) for v in ring[-1])), decks[best[0]][1]


def shape_chain(comp, pool, zs, ground, simple_of=None, hw_of=None, water=(), frame=None):
    """{part key: shape} of the simple decks of a chain's solve: comp its parts' keys (its order), pool {key: (spec,
    xy, lon, level, ...)}, zs their heights (comp's order), ground the chain's ground {(fid, "g" | "r"): [lines]},
    simple_of(key) -> bool: is the deck simple (part_simple, the rule grading's bank_through reads too; None: none
    is). A shape: {"xy" (k, 2), "z" (k,), "skew": [unit end line (2,) or None] x 2, "ov": [overlap line (j, 2) or
    None] x 2, "tan": [the approach's kind or None] x 2, "bank"}. Pure given its inputs (sorted keys, one kernel call
    per deck)."""
    import fast
    import structures
    fast.require(VERSION, "deck_shape")
    if not comp:
        return {}
    members = []
    for k in comp:                              # (the duplicates below: one way kept twice under two part keys)
        v = pool[k]
        xy = np.asarray(v[1], np.float64)[:, :2]
        members.append(structures._member(k, v[0], xy, np.zeros(len(xy)), structures.level_of(v), None, False))
    got = structures.groups(members)
    simple = [simple_of is not None and bool(simple_of(k)) for k in comp]
    dup = [int(d) for d in got["dup"]]          # (one way kept twice under two part keys: never the other's joint)
    glines = []                                 # (xy (k, 2), kind, fid, half width) in the ground's keys' order
    for gk in sorted(ground, key=str):
        if len(gk) != 2 or gk[1] not in ("g", "r"):
            continue
        hw = float((hw_of or {}).get(gk, 0.0)) if gk[1] == "g" else 0.0
        for ln in ground[gk]:
            ln = np.asarray(ln, np.float64)
            if ln.ndim == 2 and len(ln) >= 2:
                glines.append((ln[:, :2], 0 if gk[1] == "g" else 1, str(gk[0]), hw))
    if SKEW_627:
        for gk, rings, hw in sorted(water or (), key=lambda w: str(w[0])):     # (627: kind 3, crossed only)
            for ln in rings:
                glines.append((np.asarray(ln, np.float64)[:, :2], 3, str(gk[0]), float(hw)))
    out = {}
    for n, k in enumerate(comp):
        if not simple[n]:
            continue
        xy = np.ascontiguousarray(np.asarray(pool[k][1], np.float64)[:, :2])
        z = np.ascontiguousarray(np.asarray(zs[n], np.float64).reshape(-1))
        if len(xy) < 2 or len(z) != len(xy) or not np.isfinite(z).all():
            continue
        lo, hi = xy.min(0) - NEAR_M, xy.max(0) + NEAR_M
        lines, kinds, owns, hws = [], [], [], []
        for ln, kind, fid, hw in glines:
            if (ln.max(0) < lo).any() or (ln.min(0) > hi).any():
                continue
            lines.append(ln)
            kinds.append(kind)
            owns.append(1 if fid == str(k[0]) else 0)
            hws.append(hw)
        for m, k2 in enumerate(comp):
            if m == n or dup[m] == n or dup[n] == m or dup[m] == dup[n]:
                continue
            ln = np.asarray(pool[k2][1], np.float64)[:, :2]
            # (627: every deck of the chain, near or not: a structure's length is walked end to end over them)
            if not SKEW_627 and ((ln.max(0) < lo).any() or (ln.min(0) > hi).any()):
                continue
            lines.append(ln)
            kinds.append(2)
            owns.append(0)
            hws.append(0.0)
        off = np.r_[0, np.cumsum([len(a) for a in lines])].astype(np.int64)
        pts = np.ascontiguousarray(np.concatenate(lines) if lines else np.zeros((0, 2)), np.float64)
        if SKEW_627:
            rec = nbi_record(xy, frame)
            sxy, sz, ends, ov, ooff = fast._ef.deck_shape(xy, z, pts, off, np.asarray(kinds, np.int64),
                                                          np.asarray(owns, np.int64), PARAMS,
                                                          np.asarray(hws, np.float64), rec,
                                                          float(getattr(pool[k][0], "width", 0.0) or 0.0) / 2)
        else:
            sxy, sz, ends, ov, ooff = fast._ef.deck_shape(xy, z, pts, off, np.asarray(kinds, np.int64),
                                                          np.asarray(owns, np.int64), PARAMS)
        sxy = np.asarray(sxy, np.float64).reshape(-1, 2)
        ends = np.asarray(ends, np.float64).reshape(2, -1)
        if SKEW_DUMP and frame is not None:
            _dump_ends(k, sxy, ends, frame, rec if SKEW_627 else None)
        ov = np.asarray(ov, np.float64).reshape(-1, 2)
        rec = {"xy": sxy, "z": np.asarray(sz, np.float64), "skew": [None, None], "ov": [None, None],
               "tan": [None, None], "bank": None}
        for e in (0, 1):
            if ends[e, 0] >= 0:
                rec["tan"][e] = int(ends[e, 0])
            if SKEW and ends[e, 3] > 0:
                rec["skew"][e] = ends[e, 4:6].copy()
            a, b = int(ooff[e]), int(ooff[e + 1])
            if b - a >= 2:
                rec["ov"][e] = ov[a:b].copy()
        rec["bank"] = deck_bank(pool[k][0], sxy, [lines[int(ends[e, 7])] if ends[e, 0] >= 0 else None for e in (0, 1)])
        out[k] = rec
    return out


NBI_MATCH_M = 30.0          # m an inventory record's point may lie off a deck's line and still be its structure's


def nbi_record(xy, frame):
    """The inventory's record of the structure deck xy (k, 2) in frame is part of (nbiskew.py: NBI item 34's skew,
    item 49's length), as deck_shape's nbi (skew deg or 99, length m, cos, sin) float64 (4,), or None (no table, none
    within NBI_MATCH_M of the line). The nearest record to the line wins, the lower index on a tie: one answer for one
    deck line whoever asks."""
    import nbiskew
    if frame is None:
        return None
    t = nbiskew.table()
    if t is None:
        return None
    xy = np.asarray(xy, np.float64)[:, :2]
    la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], np.zeros(len(xy)))
    idx = t.near(float(np.min(la)), float(np.min(lo)), float(np.max(la)), float(np.max(lo)), NBI_MATCH_M)
    if not len(idx):
        return None
    e, n, _ = frame.geodetic_to_enu(t.lat[idx].astype(np.float64), t.lon[idx].astype(np.float64), np.zeros(len(idx)))
    q = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
    a, b = xy[:-1], xy[1:]
    ab = b - a
    l2 = np.maximum((ab * ab).sum(1), 1e-12)
    best, bi = None, None
    for j in range(len(idx)):
        u = np.clip(((q[j] - a) * ab).sum(1) / l2, 0.0, 1.0)
        dv = a + ab * u[:, None] - q[j]
        d = float(np.min(np.sqrt((dv * dv).sum(1))))
        if d <= NBI_MATCH_M and (best is None or d < best):
            best, bi = d, int(idx[j])
    if bi is None:
        return None
    sk = int(t.skew[bi])
    r = math.radians(min(sk, 89))
    return np.array([float(sk), float(t.length[bi]) / 10.0, dmath.cos(r), dmath.sin(r)], np.float64)


def _dump_ends(k, sxy, ends, frame, rec):
    """(tools: ROADSHAPE_SKEW_DUMP) each end of a shaped deck with its skew numbers, a JSON line."""
    import json
    sxy = np.asarray(sxy, np.float64)
    lines = []
    for e in (0, 1):
        p = sxy[0] if e == 0 else sxy[-1]
        q = sxy[1] if e == 0 else sxy[-2]
        la, lo, _ = frame.enu_to_geodetic(np.array([p[0], q[0]]), np.array([p[1], q[1]]), np.zeros(2))
        lines.append(json.dumps({"part": [str(k[0]), str(k[1])], "end": e, "lat": float(la[0]), "lon": float(lo[0]),
                                 "lat_in": float(la[1]), "lon_in": float(lo[1]), "ends": [float(v) for v in ends[e]],
                                 "nbi": None if rec is None else [float(v) for v in rec]}))
    with open(SKEW_DUMP, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


BANK_CONTEXT_M = 150.0      # m of the road going on from each end of a deck its curve is read over (grading's stencil,
                            # runoff and smoothing reach)


def deck_bank(spec, xy, goes_on):
    """(k,) the cross slope (m per m toward the left: grading.bank's) of a simple deck's shaped line xy (k, 2) of a
    banked road (grading.BANK_DESIGN), read as grading reads its approaches when they bank on over the deck
    (plan_roads bank_through): grading.bank over the line joined with the roads going on from its ends (goes_on: per
    end a line (j, 2) with an end at the deck's, or None; BANK_CONTEXT_M of each) at grading.PROFILE_STEP, not faded at
    the deck's ends. None: level."""

    import grading
    if not grading.BANK_ON or getattr(spec, "cls", None) not in grading.BANK_DESIGN or len(xy) < 2:
        return None
    xy = np.asarray(xy, np.float64)[:, :2]
    parts = []
    for e, ln in ((0, goes_on[0]), (1, goes_on[1])):
        if ln is None or len(ln) < 2:
            parts.append(np.zeros((0, 2)))
            continue
        ln = np.asarray(ln, np.float64)[:, :2]
        p = xy[0] if e == 0 else xy[-1]
        if float(dnp.hypot(*(ln[-1] - p))) < float(dnp.hypot(*(ln[0] - p))):
            ln = ln[::-1]                       # (from the deck's end outward)
        a = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
        keep = a <= BANK_CONTEXT_M
        ln = ln[keep][1:]
        parts.append(ln[::-1] if e == 0 else ln)
    joined = np.concatenate([parts[0], xy, parts[1]])
    s_j = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(joined, axis=0).T))]
    if s_j[-1] <= 1.0:
        return None
    n = max(2, int(math.ceil(s_j[-1] / grading.PROFILE_STEP)) + 1)
    t = np.linspace(0.0, s_j[-1], n)
    rs = np.c_[dnp.interp(t, s_j, joined[:, 0]), dnp.interp(t, s_j, joined[:, 1])]
    b = grading.bank(rs, spec, (False, False), (1, 1))
    if b is None:
        return None
    a0 = float(s_j[len(parts[0])])
    s_d = a0 + np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    out = dnp.interp(s_d, t, np.asarray(b, np.float64))
    return out if np.any(out != 0.0) else None


def mapped(rec, mp):
    """A shape mapped into another frame (roads._Mapper mp: its pts on (k, 3)): its line's and overlap lines' points
    (its heights as they are: the part's own are mapped with the part), the skew directions through the deck's ends;
    its bank per point as it is."""
    if rec is None:
        return None
    xy = np.asarray(rec["xy"], np.float64)
    out = {"xy": mp.pts(np.c_[xy, np.zeros(len(xy))])[:, :2].copy(), "z": rec["z"], "tan": list(rec["tan"]),
           "skew": [None, None], "ov": [None, None], "bank": rec.get("bank")}
    for e in (0, 1):
        p = xy[0] if e == 0 else xy[-1]
        d = rec["skew"][e]
        if d is not None:
            q = mp.pts(np.array([[p[0], p[1], 0.0], [p[0] + 10.0 * d[0], p[1] + 10.0 * d[1], 0.0]]))
            v = q[1, :2] - q[0, :2]
            out["skew"][e] = v / max(float(dnp.hypot(v[0], v[1])), 1e-12)
        o = rec["ov"][e]
        if o is not None:
            out["ov"][e] = mp.pts(np.c_[np.asarray(o, np.float64), np.zeros(len(o))])[:, :2].copy()
    return out


# ---- the fork records: road revamp v2 phase P2a (earthfast 510, BNE_ROADSHAPE=sheet, SHADOW ONLY) -------------------
# Where one one-way carriageway divides (an exit, a ramp splitting) or two join (an entrance): the road surface model's
# Fork node (design §1.1, §1.2, §1.5): trunk / through / branch arms, the shared length where the branch is an extra
# lane of the main carriageway (taper start .. painted nose), the painted gore (painted .. physical nose), the branch's
# own line from the physical nose, and the widths along it as quintic pieces (earthfast.fork_records: the rules).
# A z14 cell's records are its own nodes' (a node's home: the cell of its exact map point), each a function of the map
# within FORK_REACH_M of the node: the cell and the rings of cells round it that reach needs (fork_rings), every segment
# taken from the copy of the cell of its first point (the same copy whichever cells were read first), in a frame at the
# cell's centre. Nothing built reads them: shadow_forks writes them as JSON beside the build; forkprobe.py checks them.
FORK_VERSION = 513          # earthfast.fork_records
FORKS_FORMAT = 3            # the records' JSON (shadow_forks' folder name; 3: whole_or_sections)
FORK_REACH_M = 400.0        # m along every arm from the node (the design's window: inputs within 400 m)
FORK_DIR_M = 20.0           # m of an arm its direction is read over
FORK_DEG = 40.0             # a fork's two arms turn at most this from the trunk (more: a junction)
PHYS_GAP_M = 1.2            # m between the two pavements at the physical nose (the design's 1.2 m)
NOSE_LANE_M = 3.65          # m per mapped lane, the noses' widths (P2a2)
NOSE_GAP_M = 7.0            # m between the painted nose's centreline offset and the physical nose's (a real gore's
                            # width there: shoulders and the island's end; fitted on 9 forks, 4 held out, forkprobe
                            # P2a2, 2026-11-19)
AT_GRADE_M = 60.0           # an arm stopping this near at a junction with crossing traffic: an at-grade slip lane
FORK_STEP_M = 1.0           # m between the branch's samples
FORK_OUT_M = 2.0            # m between the record's rows
TAPER_FAST_M = 90.0         # m of taper at TAPER_KMH and over (AASHTO 2018 10.9.6: 250-300 ft) ...
TAPER_SLOW_M = 60.0         # ... below
TAPER_KMH = 80.0
DECEL = (1.5, -40.0, 40.0, 150.0)       # a parallel deceleration lane's full length k V + c, clamped (m; AASHTO Exh.
ACCEL = (5.0, -250.0, 60.0, 300.0)      # 10-73 / 10-70 at a 50 km/h ramp, roughly): only without lane evidence
BLEND_MIN_M, BLEND_K = 30.0, 0.6        # the branch's offset line blended onto the mapped ramp over max(30 m, 0.6 V)
GORE_MIN_M = 10.0           # m of painted gore at least ...
GORE_RATE = 0.0             # ... and m of it per m it opens at least (G = hM + hB + PHYS_GAP_M). Off: a 1:8 floor moved
                            # the physical noses 5-10 m further from the aerial's (forkprobe, 3 of 4 places, 2026-11-19)
FORK_CLASSES = {"motorway": 1, "trunk": 2, "primary": 3, "secondary": 4, "tertiary": 5}
CLASS_KMH = {"motorway": 100.0, "trunk": 90.0, "primary": 70.0, "secondary": 60.0, "tertiary": 50.0}
FORK_PARAMS = np.array([FORK_REACH_M, FORK_DIR_M, dmath.cos(math.radians(FORK_DEG)), PHYS_GAP_M, FORK_STEP_M,
                        FORK_OUT_M, TAPER_FAST_M, TAPER_SLOW_M, TAPER_KMH, *DECEL, *ACCEL, BLEND_MIN_M, BLEND_K,
                        GORE_MIN_M, GORE_RATE, NOSE_LANE_M, NOSE_GAP_M, AT_GRADE_M], np.float64)


def fork_rings(key):
    """Rings of cells round key that FORK_REACH_M can reach from a node inside it (at least 1)."""
    w = key.size_m()[0]
    return max(1, int(math.ceil(1.25 * FORK_REACH_M / max(w, 1.0))))


def _segment_rows(feats, i, specs, roadsmod):
    """Feature i of a roads layer as fork_records reads it, or None (no road spec, no line). Every road counts for the
    connectors' degrees (a service road at a split makes it a junction, and a walk stops there); only a paved road of
    FORK_CLASSES can be a fork's arm (cls 0 otherwise)."""
    sp = specs[i]
    if sp is None:
        return None
    parts = feats.parts(i)
    if not parts or not parts[0] or len(parts[0][0]) < 2:
        return None
    ll = np.ascontiguousarray(parts[0][0], np.float64)
    import roadlanes
    lvl = roadlanes.rule(feats, "level", i)
    turn = feats.attrs.get("osm_turn_lanes")
    t = turn[i] if turn is not None else None
    con = feats.rules.get("connectors")
    cons = []
    if con is not None:
        import fast
        fast.require(550, "connector_vertices")
        rows = con.rows(i)
        vertices = fast._ef.connector_vertices(ll, con.start[rows])
        cons = [(str(con.value[r]), v) for r, v in zip(rows.tolist(), vertices)]
    arm = sp.cls in FORK_CLASSES and sp.kind == "paved"
    return {"ll": ll, "cls": FORK_CLASSES[sp.cls] if arm else 0, "link": bool(sp.link),
            "dir": int(sp.dir or 0) if sp.oneway else 0, "pave": float(sp.width),
            "drive": float(roadsmod.lane_layout(sp)[0]) if arm else float(sp.width),
            "lanes": int(sp.lanes) if sp.lanes else -1, "kmh": float(sp.kmh or CLASS_KMH.get(sp.cls, 50.0)),
            "level": int(lvl) if lvl is not None and lvl == lvl else 0,
            "turn": t if isinstance(t, str) else "", "cons": cons}


def _cell_segments(key, cell_fn, memo, reader=None):
    """{part id: _segment_rows} of cell key's roads (memo: per cell). A part id is the segment's id and its first point
    (a segment split at its lane tags' ways is several features of one id: lanesections). reader: another row reader
    of _segment_rows' signature (lanegraph's), memoised apart."""
    k = str(key) if reader is None else f"{key}|{reader.__module__}.{reader.__name__}"
    reader = _segment_rows if reader is None else reader
    got = memo.get(k)
    if got is None:
        import roads as roadsmod
        import roadsys
        feats = roadsys.road_layer(cell_fn, key)       # (r13 I2: None / a raise / a stand-in: one record, faulted)
        got = {}
        if feats is not None and len(feats):
            # (a bridge has no road spec, road_specs leaves it out: its deck's, as the bridge chains read it)
            specs = [a if a is not None else b for a, b in zip(roadsmod.road_specs(feats),
                                                               roadsmod.BridgeProfiles.specs_of(feats))]
            for i in range(len(feats)):
                r = reader(feats, i, specs, roadsmod)
                if r is not None:
                    got[f"{feats.ids[i]}|{r['ll'][0, 0]:.7f},{r['ll'][0, 1]:.7f}"] = r
        memo[k] = got
    return got


COPY_CELLS_MAX = 16         # cells a segment's copies are looked for in at most


def _segments_round(key, cell_fn, memo, rings, cell_segments, read_cells=None, indexed=False):
    """All parts of each segment from its longest copy, breaking ties by cell name.
    read_cells receives the full input window, including cells consulted for distant copies."""
    import fast
    import mapcells
    fast.require(550, "SegmentWindow")

    def read(k):
        ck = (k, cell_segments)
        if ck not in memo:
            if indexed:
                memo[ck] = cell_segments(k, cell_fn, memo)
            else:
                parts = cell_segments(k, cell_fn, memo)
                index = fast._ef.SegmentCell(k.z, list(parts), [r["ll"] for r in parts.values()], COPY_CELLS_MAX)
                memo[ck] = parts, index
        return memo[ck]

    ring = [mapcells.CellKey(key.z, (key.x + dx) % key.n, key.y + dy)
            for dy in range(-rings, rings + 1) for dx in range(-rings, rings + 1) if 0 <= key.y + dy < key.n]
    indices = {str(k): read(k)[1] for k in ring}
    window = fast._ef.SegmentWindow(indices, COPY_CELLS_MAX)
    keys = [mapcells.parse(c) for c in window.cells]
    if read_cells is not None:
        read_cells.extend(keys)
    copies = {str(k): read(k) for k in keys}
    chosen = whole_or_sections(window.choose({c: pair[1] for c, pair in copies.items()}))
    return {pid: copies[c][0][pid] for c, pid in chosen}


def whole_or_sections(chosen):
    """The window's (cell, part id) choices without a road read both whole and as its lane sections ("<road>~lanes
    <a>-<b>", lanesections.split): one cell's copy of a merged highway can be split where another cell's is not (their
    lane tags differ), and the choice is made per id, so both were kept and the road was there twice (found by the
    road rewrite's PT3, 2026-11-22: 2-8 roads in each of four dense boxes). Its sections where they cover all of it,
    else the whole road (lanesections.replaced_roads' rule). Every cell a section's copy lies in lies in the road's own
    copy's cells, which the window reads, so every window that holds the road decides the same."""
    sids = {pid.split("|", 1)[0] for _c, pid in chosen}
    sections = {}
    for sid in sids:
        road, sep, span = sid.partition("~lanes")
        if sep and road in sids:
            a, _d, b = span.partition("-")
            if a.isdigit() and b.isdigit():
                sections.setdefault(road, []).append((int(a), int(b), sid))
    if not sections:
        return chosen
    drop = set()
    for road, spans in sections.items():
        end = 0
        for a, b, _sid in sorted(spans):
            if a > end:
                break
            end = max(end, b)
        if end >= 1000000000:
            drop.add(road)
        else:
            drop.update(sid for _a, _b, sid in spans)
    return [(c, pid) for c, pid in chosen if pid.split("|", 1)[0] not in drop]


def cell_forks(key, cell_fn, memo=None):
    """The fork records of the nodes homed in map cell key (earthfast.fork_records' JSON, parsed): a list sorted by
    connector id, points in mm in the cell's frame ("frame": its centre lat / lon). cell_fn(key) -> the cell's roads
    features. memo: {cell: segments} shared across calls (optional)."""
    import json
    import fast
    import geodesy
    fast.require(FORK_VERSION, "fork_records")
    memo = {} if memo is None else memo
    segs = _segments_round(key, cell_fn, memo, fork_rings(key), _cell_segments)
    fids = sorted(segs)
    if not fids:
        return []
    lat0, lon0 = key.center()
    frame = geodesy.EnuFrame(lat0, lon0)
    lon_a, lat_a, lon_b, lat_b = key.bounds()
    xy, off = [], [0]
    con_id, con_seg, con_vtx, con_home = [], [], [], []
    for g, fid in enumerate(fids):
        ll = segs[fid]["ll"]
        e, n, _u = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.0)
        xy.append(np.c_[e, n])
        off.append(off[-1] + len(ll))
        for cid, v in segs[fid]["cons"]:
            lo, la = float(ll[v, 0]), float(ll[v, 1])
            con_id.append(cid)
            con_seg.append(g)
            con_vtx.append(v)
            con_home.append(bool(lon_a <= lo < lon_b and lat_b > la >= lat_a))
    col = lambda name: [segs[f][name] for f in fids]   # noqa: E731
    got = fast._ef.fork_records(
        np.ascontiguousarray(np.concatenate(xy), np.float64), off, fids, col("cls"), col("link"), col("dir"),
        col("pave"), col("drive"), col("lanes"), col("kmh"), col("level"), col("turn"), con_id, con_seg, con_vtx,
        con_home, FORK_PARAMS)
    out = json.loads(got)
    for rec in out:
        rec["frame"] = [lat0, lon0]
        rec["cell"] = str(key)
    return out


_SHADOW_DONE = set()


def shadow_forks(cell_keys, cell_fn, cache_dir):
    """BNE_ROADSHAPE=sheet: each map cell's fork records (cell_forks) as JSON in cache_dir/roadshape/forks-<format>/,
    written once per cell and process (again by the next process: never a file of older map data or code kept). Never
    raises: nothing built reads them."""
    import json
    import logging
    for key in cell_keys:
        k = str(key)
        if k in _SHADOW_DONE:
            continue
        d = os.path.join(cache_dir, "roadshape", f"forks-{FORKS_FORMAT}")
        path = os.path.join(d, f"{key.z}_{key.x}_{key.y}.json")
        try:
            import overture
            import revisit
            with revisit.scope() as rd:
                recs = cell_forks(key, cell_fn)
            if not rd.complete:
                continue            # (r13 I2: a short read never written: the next tile asks again)
            os.makedirs(d, exist_ok=True)
            tmp = f"{path}.{os.getpid()}.part"
            with open(tmp, "w") as fh:      # (who made it from what: a reader can tell an older file)
                json.dump({"format": FORKS_FORMAT, "kernel": FORK_VERSION, "release": overture.effective(),
                           "cell": k, "records": recs}, fh, sort_keys=True, separators=(",", ":"))
            os.replace(tmp, path)
            _SHADOW_DONE.add(k)     # (only once written: a failed cell is tried again by the next tile)
        except Exception as ex:      # noqa: BLE001 (shadow output: a fault never reaches the build)
            logging.getLogger("earthd.roadshape").warning("fork records of %s: %s: %s", k, type(ex).__name__, ex)


# ---- exits off bridges as one deck: road revamp v2 phase P2b (earthfast 514, BNE_ROADSHAPE=sheet) -------------------
# Where a ramp leaves (or joins) a carriageway on a bridge, each mapped way had its own deck: the two slabs overlapped
# in the gore (z-fighting), their parapets crossed the lanes and their heights disagreed (a lip across them); the
# user's top complaint (t4 Ottawa, r87 Springfield, Fort Pitt). Now (earthfast.deck_sheets, its rules) the pair is
# ONE slab up to where the two carriageways' facing edges part by more than SPLIT_GAP_M, found from the deck
# geometry itself (the map's nose is up to 23 m off, P2a2): the through deck's slab reaches over the branch to its far
# edge (roadmesh's "sx": the union's outline, one parapet on it), the branch's own slab starts on the split line
# (its skewed end row, "sk0" / "sk1"), its road surface there lies on the union ("noslab": drawn, no slab of its own)
# at the through road's heights (its profile pinned to them in the union, back to its own over the blend after it).
# From the split the two decks go on as before: the median fill to the gore nose (roadmesh._noses).
# A record is a function of the two parts alone (their whole lines): every tile that holds them builds the same one.
SHEET_VERSION = 515         # earthfast.deck_sheets (515: P2c, heights parting first)
SHEET_JOIN_M = 1.0          # m: a branch's end this near the through part's line meets it
SHEET_FORK_DEG = 40.0       # the branch leaves within this of the through road's going on (forks.rs's FORK_DEG)
SHEET_NODE_DZ = 0.5         # m: the two at the node within this in height (one level)
SPLIT_GAP_M = 1.2           # m between the facing edges where the union ends (the design's physical nose gap)
SHEET_STOP_GAP_M = 6.0      # m: the edges this far apart (roadmesh.MEDIAN_JOIN_M) ...
SHEET_HOLD_M = 20.0         # ... over this: clearly parted, the walk stops
SHEET_REACH_M = 300.0       # m along the branch the walk goes at most
SHEET_STEP_M = 0.5          # m between its samples
SHEET_DIR_M = 10.0          # m a direction is read over
SHEET_MIN_M = 2.0           # m of union at least (shorter: nothing to join)
PIN_BLEND_M = 120.0         # m after the split the branch's heights come back to its own profile over, at most ...
PIN_SHARE = 0.5             # ... or this share of the rest of the branch (its far end keeps its height)
SHEET_DZ_MAX = 3.0          # m: the two apart in height by more anywhere in the union: no union (a flyover over it)
PIN_GRADE = 0.03            # the blend back at most this steep on average (else no union: no room to blend)
SHEET_NODE_R_M = 20.0       # m: a fork node's records come from the deck parts passing this near it alone
SHEET_WINDOW_M = SHEET_REACH_M + PIN_BLEND_M + 40.0 + SHEET_NODE_R_M     # m round a tile the forks' parts are read
                            # from (roads._sheet_window_parts, apart from the parts drawn): a tile drawing any row of
                            # a union or of its branch's blend (at most REACH + BLEND from the node, 40 m beside it)
                            # holds every part within SHEET_NODE_R_M of that node: one record, whichever tile
SHEET_CHAIN = 0             # 1: each arm through its plain continuations (pieces end to end). Off: a tile's parts are
                            # those round it, a chain's far pieces missing in one tile and present in the next (one
                            # fork drawn two ways); the two parts alone are whole in every tile that holds either
SHEET_PARAMS = np.array([SHEET_JOIN_M, dmath.cos(math.radians(SHEET_FORK_DEG)), SHEET_NODE_DZ, SPLIT_GAP_M,
                         SHEET_STOP_GAP_M, SHEET_HOLD_M, SHEET_REACH_M, SHEET_STEP_M, SHEET_DIR_M, SHEET_MIN_M,
                         PIN_BLEND_M, PIN_SHARE, SHEET_DZ_MAX, PIN_GRADE, SHEET_CHAIN], np.float64)


def deck_sheets(parts, node=None):
    """The P2b records of deck parts [(fid, spec, pts (k, 3+) as drawn, half width per point (k,) or one)] (any order:
    sorted here by id and first point, so the answer never depends on the caller's order): ([record], dz) with dz per
    part (its points' height changes: the pins) and per record a dict: t, b (indices into parts: the through and the
    branch part holding the split line; each arm followed from the node through its plain continuations), side (+1:
    the branch on t's left, of its point order), s_b / s_t (the split line's own arcs on b / t), s_t0 (the node's arc on
    the first through part), at (the split line's point on the through line), nrm (t's left unit normal there), at_b
    (its point on the branch line), z (the union's height there), gap, dz (through - branch there before the pin),
    parted (bool), cover: [(part, reversed, role 0 through / 1 branch, side on that part, own arc lo, hi)] from the
    node to the split line, in chain order."""
    import fast
    import roads
    fast.require(SHEET_VERSION, "deck_sheets")
    order = sorted(range(len(parts)), key=lambda i: (str(parts[i][0]), round(float(parts[i][2][0][0]), 3),
                                                     round(float(parts[i][2][0][1]), 3), len(parts[i][2])))
    if not order:
        return [], []
    xy, z, hw, off, tdir, rank = [], [], [], [0], [], []
    for i in order:
        fid, spec, pts, h = parts[i]
        pts = np.asarray(pts, np.float64)
        xy.append(pts[:, :2])
        z.append(pts[:, 2])
        hw.append(np.broadcast_to(np.asarray(h, np.float64), (len(pts),)))
        off.append(off[-1] + len(pts))
        tdir.append(int(roads._travel(spec)))
        rank.append(1 if getattr(spec, "link", False) else 0)
    ri, rf, ci, cf, dz = fast._ef.deck_sheets(np.ascontiguousarray(np.concatenate(xy)),
                                              np.ascontiguousarray(np.concatenate(z)),
                                              np.ascontiguousarray(np.concatenate(hw)), off, tdir, rank, SHEET_PARAMS,
                                              [] if node is None else [float(node[0]), float(node[1])])
    ri = np.asarray(ri, np.int64).reshape(-1, 4)
    rf = np.asarray(rf, np.float64).reshape(len(ri), 13)
    ci = np.asarray(ci, np.int64).reshape(-1, 4)
    cf = np.asarray(cf, np.float64).reshape(-1, 2)
    dz = np.asarray(dz, np.float64)
    out = []
    at = 0
    for (t, b, side, nc), f in zip(ri.tolist(), rf):
        cover = [(order[int(p)], bool(rv), int(role), int(sd), float(u0), float(u1))
                 for (p, rv, role, sd), (u0, u1) in zip(ci[at:at + nc].tolist(), cf[at:at + nc].tolist())]
        at += nc
        out.append({"t": order[t], "b": order[b], "side": int(side), "s_b": float(f[0]), "s_t0": float(f[1]),
                    "s_t": float(f[2]), "at": f[3:5].copy(), "nrm": f[5:7].copy(), "at_b": f[7:9].copy(),
                    "z": float(f[9]), "gap": float(f[10]), "dz": float(f[11]), "parted": bool(f[12] > 0.5),
                    "cover": cover})
    dzs = [None] * len(parts)
    for n, i in enumerate(order):
        dzs[i] = dz[off[n]:off[n + 1]]
    return out, dzs


# ---- P3a: one profile through the abutments, SHADOW ONLY (earthfast 516, BNE_ROADSHAPE=profile) --------------------
# The design's section 1.4, Tier B, first step. A bridge chain's published solve (roads.BridgeProfiles._chain_solve: the
# whole chain's own owner, read complete) hands its decks AS BUILT (the published heights, a shaped deck's line) and
# the clearance requirements its solve asked (roads._solve's req_out) to profile_published. Off the build (one
# background thread per process; PROFILE_SYNC: inline, for the tools), profile_chain:
# - members from ground anchor to ground anchor (earthfast.profile_members): the decks, and per free deck end the
#   ground road going on from it walked out to the deck's anchor length (anchor_m: 2 x L_vc(V), at least ANCHOR_MIN_M,
#   at most ANCHOR_MAX_M). The ground lines are read from the map cells within ANCHOR_MAX_M + ANCHOR_PAD_M of the
#   decks (the store's own cell entries), never the tile window; each feature's longest copy, sorted by content;
# - the ground knots' local (Tier A) profile: today's plan heights, the graded physics ground along the road (the
#   store's elev); the ground under each deck knot the same;
# - the joint solve (earthfast.profile_solve): every knot weighted toward today's (a ground knot its local profile, a
#   deck knot its height as built) by none within PROF_D0_M of an abutment, full from PROF_D1_M: within that reach the
#   deck knots carry only curvature, clearance and grade terms, so the joint is solved, not the viaduct; C0 at joins,
#   C1 at through joints and at every abutment; the sheet (a deck end inside another deck's edge of its level held to
#   it to the split); anchors pinned in z and z'. Infeasible or over budget: today's heights, the status recorded.
# Nothing built reads the result. PROFILE_STATS counts statuses and seconds; with BNE_ROADSHAPE_DEBUG=1 each record is
# written as JSON under <cache>/debug/roadshape_profile/; PROFILE_SINKS (callables) get each record (rideprobe.py).
PROFILE_KERNEL = 536        # earthfast.profile_members / profile_solve (534: P3d's twins, nodes, approach clearance; 536: P3e)
PROFILE_FORMAT = 1          # the record's JSON
PROF_STEP_M = 2.0           # m between knots
PROF_JOIN_M = 1.0           # m: ends this near meet (a deck's and a ground line's, two decks')
PROF_DIR_M = 10.0           # m a direction is read over
PROF_ON_DEG = 40.0          # a road going on within this of the deck's (or the walk's) direction
PROF_MAX_PTS = 20000        # vertices an approach's walk takes at most
ANCHOR_MIN_M = 120.0        # m: an anchor's distance from the abutment at least (the design's) ...
ANCHOR_MAX_M = 400.0        # ... at most
ANCHOR_PAD_M = 60.0         # m round that reach the cells are read in
ANCHOR_GRADE_PCT = 4.0      # %: the grade change L_vc(V) is sized for (AASHTO's comfort curve, L = A V^2 / 395)
CLASS_KMH_P3 = {"motorway": 110.0, "trunk": 100.0, "primary": 80.0, "secondary": 70.0, "tertiary": 60.0}
OTHER_KMH = 50.0
LINK_KMH = 60.0
PROF_LAMBDA = 160000.0      # m^4 per unit weight: the ground bends over (LAMBDA / W_G)^(1/4) = 20 m
PROF_W_G = 1.0              # a knot's weight toward today's (full) ...
PROF_D0_M = 10.0            # ... none within this of the abutment ...
PROF_D1_M = 80.0            # ... full from this (quadratic between)
PROF_EPS_W = 1e-6           # the deck knots' weight toward today's (keeps the system definite)
PROF_MU = 1e8               # couplings, pins and held clearances
PROF_SPLIT_GAP_M = 1.2      # m between the facing edges where a sheet union ends (SPLIT_GAP_M)
PROF_SHEET_DZ_M = 3.0       # m: today's two heights further apart: a flyover, no union (SHEET_DZ_MAX)
PROF_SHEET_DEG = 40.0       # the two run within this of each other in a union
PROF_SHEET_REACH_M = 300.0  # m along the branch at most (SHEET_REACH_M)
PROF_AT_GRADE_M = 12.0      # m from an abutment no clearance holds (roads.AT_GRADE_REACH_M)
PROF_DECK_GROUND_M = 0.5    # m a deck keeps over the ground under it (or today's, if less)
PROF_MAX_GRADE = 0.06       # the grade check: max(this, the member's steepest today) + PROF_GRADE_ADD
PROF_GRADE_ADD = 0.0375
PROF_MARGIN = 0.02          # m: couplings and clearances re-checked to this
PROF_ROUNDS = 40            # active-set rounds per attempt
PROF_ACTIVE_TOL = 0.001     # m: a clearance short by more joins the active set ...
PROF_RELEASE_TOL = 0.001    # ... and one its penalty holds down by more is let go (hysteresis: no cycling)
# (P3e, earthfast 536) a deck over another along it (an overlap: one pavement) held as twins are; a twin's run of knots
# beside the other held whole once one of them is within the twin height today (a ramp parting uphill from its
# mainline within 2.5 m: I-95 Middle Branch, 0.56 m); solves at most; a failure lets go of every twin group holding
# its members at once (one a solve: the attempts ran out); from half the solves on P3d's couplings alone
PROF_TWIN_OVERLAP = 1.0
PROF_TWIN_FLOOD = 1.0
PROF_ATTEMPTS = 16
PROF_DROP_ALL = 1.0
PROFILE_SYNC = False        # (tools: solve inline, in the chain solve's thread)
PROFILE_SINKS = []          # (tools: callables given each record)
PROFILE_ACCEPT_SHORT = False    # (tools offline: a chain read short is solved too, its record marked "short")
PROFILE_STATS = {"solved": 0, "pinned": 0, "infeasible": 0, "clearance": 0, "grade": 0, "solver": 0, "budget": 0,
                 "error": 0, "empty": 0, "dropped": 0, "skipped": {}, "solve_s": 0.0, "members_s": 0.0,
                 "sample_s": 0.0, "total_s": 0.0, "alias_twins": 0}
_STATUS = ("solved", "pinned", "infeasible", "clearance", "grade", "solver", "budget")
_PQ = None
_PLOCK = __import__("threading").Lock()


def anchor_m(spec):
    """m from a deck's abutment to its ground anchor: 2 x L_vc(V) (L = A V^2 / 395, A = ANCHOR_GRADE_PCT), V the
    deck's class's design speed, clamped to [ANCHOR_MIN_M, ANCHOR_MAX_M]."""
    cls = str(getattr(spec, "cls", ""))
    v = LINK_KMH if getattr(spec, "link", False) else CLASS_KMH_P3.get(cls, OTHER_KMH)
    return min(ANCHOR_MAX_M, max(ANCHOR_MIN_M, 2.0 * ANCHOR_GRADE_PCT * v * v / 395.0))


# ---- P3b: the solved profile BUILT (BNE_ROADSHAPE=profile; earthfast 521: profile_pin_field) ----------------------
# A whole chain's solve (roads.BridgeProfiles._chain_solve, in its own scope: what the profile reads short marks the
# chain short) runs profile_chain inline. Solved: the decks are published at the solve's heights (each vertex of a
# deck's line as built from its 2 m knots, linear between them) in place of deck_profile + _tie_beside, and the solve's
# sheet couplings stand in for the tile-time pins (roads._sheet_plan leaves a profiled deck's heights as published).
# The approach ground the solve moved goes to the graded ground as PINS (its pinned second stage, grading.PROFILE_PINS,
# _Planner._pin_field): per approach member its knots (lat, lon), dz = solved - today's faded out from PIN_FULL_M to
# PIN_REACH_M from its abutment(s), its height today and its road's half width. Any other status: today's heights,
# nothing pinned. Window chains (CHAIN_CELLS capped: Manhattan, Tokyo)
# are not solved (P3's lattice cuts, later): today's. BNE_ROADSHAPE_SHADOW=1 keeps P3a's shadow (nothing built).
PROFILE_BUILT = PROFILE and os.environ.get("BNE_ROADSHAPE_SHADOW", "") not in ("1", "on", "true")
SURFACE_PROFILE = PROFILE_BUILT and os.environ.get("BNE_ROADSURF_V3") == "surface"
ROBUST_PROFILE = SURFACE_PROFILE and os.environ.get("BNE_PROFILE_ROBUST") != "0"
PIN_FULL_M = 150.0          # m from an abutment along its approach the solve's change is pinned in full ...
PIN_REACH_M = 200.0         # ... faded out to nothing here (the solve's weight toward today's is full from PROF_D1_M)
PIN_MIN_DZ_M = 0.001        # m: an approach moved less than this nowhere is not pinned
PIN_HALF_MAX_M = 15.0       # m: an approach's road half width (its deck's) at most
PIN_KERNEL = 523            # earthfast.profile_pin_field (523: shares by the distance from the line, P3c)


PIN_FINE_M = 20.0           # m from an abutment its approach's pins are read every PIN_FINE_STEP_M (P3c) ...
PIN_FINE_STEP_M = 0.25      # ... (the graded ground's shape there is no line between 2 m knots: it falls away at
PIN_SHARE_DROP = 0.9        # a pin's share (profile_pin_field's) 1 at its abutment, 1 - this from PIN_REACH_M on
PIN_END_IN_M = 0.05         # the deck end, ABUT_UNDER_GRADE) from this far inside (the deck end itself: under the deck)


def _pin_stations(xy, two):
    """(the knots' arcs, stations, their distance from the nearest abutment) along an approach's knots xy (P3c):
    PIN_FINE_STEP_M apart from PIN_END_IN_M to PIN_FINE_M off each abutment end (its start; its far end too when two),
    the knots past that."""
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    L = float(s[-1])
    fine = PIN_END_IN_M + PIN_FINE_STEP_M * np.arange(int(PIN_FINE_M / PIN_FINE_STEP_M) + 1, dtype=np.float64)
    fine = fine[fine < L - PIN_END_IN_M]
    d_of = (lambda t: np.minimum(t, L - t)) if two else (lambda t: t)
    st = [fine, s[d_of(s) > PIN_FINE_M + 1e-9]]
    if two:
        st.append(L - fine)
    t = np.unique(np.concatenate(st))
    t = t[(t >= PIN_END_IN_M - 1e-9) & (t <= (L - PIN_END_IN_M if two else L) + 1e-9)]
    return s, t, d_of(t)


def _station_ground(ground, allq, poff):
    """(tq259 r259c, Codex P2 1) The ground at the approaches' pin stations (allq, the approaches' runs at poff):
    roadsys.station_reads, the one rule for every read of pin stations' heights (r259d: the square lines' and kept
    ramps' today reads take it too): one call; a read not at hand takes out only the stations it fails at (per
    approach, then per station, a failing station NaN, the build faulted: the chain solved again later, never kept).
    Round 4's one call raised for one station and profile_built's caller dropped the whole built profile."""
    import roadsys
    return roadsys.station_reads(ground, (allq,), poff)


def pin_canon(group):
    """(tq259 r259d, Codex P2 2) Each solved deck's canonical source: group [[(part key, reversed against the kept
    copy)], ...] per deck (profile_chain: a deck kept once though published under several part keys, a copy per cell,
    the kept copy first) -> [(the least str(key) of its copies, whether that copy runs the other way)]: the same
    whichever copy comp listed first (the kept copy is comp's first; chain_heights keeps the least key already)."""
    return [min(((str(k), bool(r)) for k, r in g), key=lambda x: x[0]) for g in group]


def pin_source(canon, d, e):
    """(tq259 r259d) The canonical (part key, end) of solved deck d's end e: canon (pin_canon) maps d to its least
    copy's key, e flipped when that copy runs the other way; without canon (a caller with no decks) ("#d", e)."""
    if canon is None or not 0 <= int(d) < len(canon):
        return ("#%d" % int(d), int(e))
    k, r = canon[int(d)]
    return (k, int(e) ^ int(r))


def pin_id(canon, meta):
    """(tq259 r259d, Codex P2 2) An approach's SOURCE identity (bytes): the canonical (part key, end) of the deck end it
    hangs off (pin_source), a gap between two decks (reach 2, to >= 0) the sorted pair of both ends (found from either
    side: the same id). Never its geometry: two chains' approaches over one ground road (each from its own deck end)
    are two members (the share / w^8 mean of the field), and a hole changes nothing of it."""
    d, e, to, reach = (int(v) for v in meta)
    src = [pin_source(canon, d, e)]
    if reach == 2 and to >= 0:
        src.append(pin_source(canon, to // 2, to % 2))
    return repr(tuple(sorted(src))).encode()


def _built(comp, parts, keys, decks, koff, nd, ameta, allxy, zsol, halves, frame, ground, canon=None):
    """profile_chain's built outputs of a solved chain: {"deck_z": {part key: heights per vertex of its line as
    published}, "pins": [(lat (n,), lon (n,), dz (n,), height today (n,), half width, fade (n,), share (n,))] (tq259: a
    station without the solve's or the ground's height a missing knot, roadsys.MISSING_MARK in dz, height, fade, share),
    "pin_ids": parallel to "pins", each approach's source identity (bytes, pin_id: the canonical (part key, end) of
    its deck end, a gap's both; tq259 r259d: what roadshape.pins_near dedups and orders by, nothing a station's reads
    decide), "pin_owner": the chain's canonical part keys (pins_near's choice between two records of one identity),
    "pin_moves": parallel to "pins", each approach's |dz w| per station (unrounded; 0 where a station casts no vote:
    pins_near's movement gate on the merged member, tq259 r13), "digest": the pins' sha256 (hex, 16), "knots": each
    deck's built heights back on its knots}. halves: the decks' half widths (an
    approach's road's: its deck's). An approach's pins (P3c): at _pin_stations, today's height read there (ground(xy):
    the store's graded ground, ENU up; geodetic in the pins, as the graded ground reads them), the solve's linear
    between its knots. (P3b's pins were the knots, today's at the deck end read under the deck end, where the graded
    ground falls away: a dz metres too large there, linear to the next knot: Nordschleife's 1.3-1.9 g humps.)
    canon: pin_canon of the decks (None: "#d" sources, the tests' records without decks)."""
    import hashlib
    out = {}
    kept = {}
    back = []           # (each deck's built heights back on its knots: rideprobe's built ride)
    for n, k in enumerate(keys):
        a, b = koff[n], koff[n + 1]
        xy = decks[n]
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
        _kn, tk, _s = _knots(xy, PROF_STEP_M)
        out[k] = np.asarray(dnp.interp(s, tk, zsol[a:b]), np.float64)
        back.append(np.asarray(dnp.interp(tk, s, out[k]), np.float64))
        kept.setdefault(tuple(np.round(xy, 2).ravel().tolist()), (k, False))
        kept.setdefault(tuple(np.round(xy[::-1], 2).ravel().tolist()), (k, True))
    for k in comp:          # (a deck kept twice under two part keys: the first key's heights, its way round)
        v = parts.get(k)
        if k in out or v is None or len(v[1]) < 2:
            continue
        got = kept.get(tuple(np.round(np.asarray(v[1], np.float64)[:, :2], 2).ravel().tolist()))
        if got is not None:
            z = out[got[0]]
            out[k] = z[::-1].copy() if got[1] else z.copy()
    # (the approaches' pin stations, their ground read in one call)
    lines, pxy, poff = [], [], [0]
    for i in range(len(ameta)):
        a, b = koff[nd + i], koff[nd + i + 1]
        if b - a < 2:
            lines.append(None)
            continue
        two = int(ameta[i][3]) == 2 and int(ameta[i][2]) >= 0
        # (tq259 r259b, Codex P2: the boundary between the solve and the stations. An approach's knots are the SOLVE's
        # geometry (profile_solve read them; its ground at them too: a missing one there fails the whole solve,
        # S_SOLVER, and profile_chain builds nothing: upstream, unchanged), and the stations are a function of all of
        # them (a knot's position moves the arc, the length and every station's distance from the abutments after it):
        # a non-finite knot or arc is an approach without stations, said here, never a NaN length's empty filter.
        # From the stations on, each station's own reads decide it alone (the solve's height interpolated at it, the
        # ground, the conversion, the packing: a missing one a missing knot)
        if not (np.isfinite(allxy[a:b]).all()
                and math.isfinite(float(np.cumsum(dnp.hypot(*np.diff(allxy[a:b], axis=0).T))[-1]))):
            lines.append(None)
            continue
        s, t, d = _pin_stations(allxy[a:b], two)
        if len(t) < 2:
            lines.append(None)
            continue
        q = np.stack([dnp.interp(t, s, allxy[a:b, 0]), dnp.interp(t, s, allxy[a:b, 1])], axis=1)
        lines.append((d, np.asarray(dnp.interp(t, s, zsol[a:b]), np.float64), poff[-1]))
        pxy.append(q)
        poff.append(poff[-1] + len(q))
    import roadsys
    pins, pid, moves = [], [], []
    h = hashlib.sha256()
    if pxy:
        allq = np.ascontiguousarray(np.concatenate(pxy), np.float64)
        gz = _station_ground(ground, allq, poff)
        qla, qlo, qh = (np.asarray(v, np.float64) for v in frame.enu_to_geodetic(allq[:, 0], allq[:, 1], gz))
        # (tq259 r259c, Codex P2 2: the stations' geometry at height 0, one conversion: a missing station's coordinates
        # (r259d: no longer the identity, pin_id). Rounded as the pins are, a non-finite one canonical)
        zla, zlo = (np.asarray(v, np.float64) for v in frame.enu_to_geodetic(allq[:, 0], allq[:, 1], np.zeros(len(allq)))[:2])
        with np.errstate(invalid="ignore", over="ignore"):
            zla, zlo = (np.where(np.isfinite(v), np.round(v, 9), roadsys.MISSING_MARK) for v in (zla, zlo))
    for i in range(len(ameta)):
        if lines[i] is None:
            continue
        d, zs, a = lines[i]
        b = a + len(d)
        f = np.clip((PIN_REACH_M - d) / (PIN_REACH_M - PIN_FULL_M), 0.0, 1.0)
        w = f * f * (3.0 - 2.0 * f)
        with np.errstate(invalid="ignore", over="ignore"):
            dz = zs - gz[a:b]
        # (tq259, Codex r252r3 P2: a station without the solve's height or the ground's is a missing knot (roadsys
        # finite / MISSING_MARK: its two segments out, earthfast pins.rs present), the rest of the approach kept: round 3
        # dropped the whole approach for one missing ground sample. r259: the one packer (roadsys.knots: rounded first,
        # then the mask); a half width that places nothing is no line (roadsys.half_ok: NaN was 15 m, a negative one
        # aborted the native call); the approach is a member by its stations' votes (roadsys.could_dig's rule: a station
        # lacking a membership input adds no movement, whichever it lacks))
        half = halves[int(ameta[i][0])]
        if not roadsys.half_ok(half):
            continue
        ok, (pla_g, plo_g, pdz, ph, pw, psh) = roadsys.knots(
            roadsys.finite(dz, qla[a:b], qlo[a:b], qh[a:b]), (qla[a:b], 9), (qlo[a:b], 9), (dz, 4), (qh[a:b], 4), (w, 4),
            (1.0 - PIN_SHARE_DROP * np.minimum(d, PIN_REACH_M) / PIN_REACH_M, 4))
        # (tq259 adversarial pass: the vote reads the station's MEMBERSHIP inputs only (dz: the solve's and the ground's
        # heights; w: the fade): a station lacking one votes no; its value inputs (lat/lon, today's height qh) make it
        # missing but never touch its vote, as roadsys.could_dig for a square line's today. r259b, Codex P2: and as the
        # approach has them, BEFORE the packet's rounding (roadsys.knots), as its movement always read them: rounding a
        # finite 1e308 dz to 4 decimals overflows, which made the station missing AND vetoed its vote (the approach
        # gone, -4.630 vs -4.995 m). The packer decides presence only. Every input finite: the same bits (a finite
        # value under ~1e304 rounds finite: the vote mask was finite(dz, w) already))
        vote = roadsys.finite(dz, w)
        with np.errstate(invalid="ignore", over="ignore"):
            moved = np.abs(np.where(vote, dz * w, 0.0))
        # (tq259 r13, Codex r259f P2 I1: copy admission on canonical provenance BEFORE any hole filter. The presence and
        # movement gates (no present station; moved < PIN_MIN_DZ_M everywhere) read the stations' reads, so a hole at
        # the sole movement vote dropped this copy before pins_near chose and merged the owner's copies (-0.387 m became
        # 0.000 m). They run once, on the MERGED member, in pins_near (its "pin_moves", parallel to "pins": moved over
        # the slice, unrounded; moved is 0 where w is 0, so its max is the whole approach's). Only the solve's geometry
        # gates here (half_ok above, a fade that reaches no station, a slice under 2): owner-digest inputs alone)
        nz = np.flatnonzero(w > 0.0)
        if not len(nz):
            continue
        sl = slice(max(0, int(nz.min()) - 1), min(len(d), int(nz.max()) + 2))
        if sl.stop - sl.start < 2:
            continue
        # (r259: a station's lat/lon are its geometry's: a present one's at its ground (the same bits as before), a
        # missing one's at height 0 whichever input it lacks (the ground went into the conversion: a missing ground
        # made NaN coordinates, a missing solved height did not, and byte dedup (pins_near) kept both as two members))
        # (r259c: from the one height-0 conversion above, elementwise: the same bits as round 4's per-approach call)
        okk = ok[sl]
        pla, plo = pla_g[sl], plo_g[sl]
        za, zo = zla[a:b][sl], zlo[a:b][sl]
        if not okk.all():
            pla = np.where(okk, pla, za)
            plo = np.where(okk, plo, zo)
        pdz, ph, pw, psh = pdz[sl], ph[sl], pw[sl], psh[sl]
        hw = round(min(PIN_HALF_MAX_M, float(half)), 3)
        pins.append((pla, plo, pdz, ph, hw, pw, psh))
        moves.append(np.ascontiguousarray(moved[sl], np.float64))
        # (tq259 r259c/r259d, Codex P2 2: the member's SOURCE identity, what pins_near dedups and orders by: the deck
        # end it hangs off (pin_id: canonical part key and end; a gap, both ends), nothing a station's reads decide (the
        # solve's height, the ground, the conversion at the ground): a hole never changes it, so members merge, or
        # not, and keep their order, whichever inputs are missing (round 4 dedup by the packet bytes: -1 vs -2 m). r259c
        # took the approach's geometry: two chains' approaches over one ground road were one member and the least
        # packet chose its values (+0.227 vs +0.467 m 44.95 m away as one record's station went missing))
        pid.append(pin_id(canon, ameta[i]))
        for arr in (pla, plo, pdz, ph, pw, np.array([hw]), psh):
            h.update(np.ascontiguousarray(arr, np.float64).tobytes())
    # (tq259 r259d: the record's OWNER, what pins_near resolves two records' copies of one identity by: its chain's
    # canonical part keys, sorted (the least first), then a digest of its WHOLE solve (tq259 r12, Codex r259e P2 1, I1:
    # the approaches' geometry allxy, their offsets koff, their meta ameta, the decks' half widths, the solved heights
    # zsol; r259d's zsol alone left two solves alike in heights but not in approaches one owner): sources, never a
    # packet or a station's read (the ground), so a hole never changes which record's copies are the member, and copies
    # of one owner are one solve's, merged station by station (pins_near))
    oh = hashlib.sha256()
    for tag, arr in ((b"x", np.asarray(allxy, np.float64)), (b"k", np.asarray(koff, np.int64)),
                     (b"m", np.asarray(ameta, np.int64)), (b"h", np.asarray(halves, np.float64)),
                     (b"z", np.asarray(zsol, np.float64))):
        arr = np.ascontiguousarray(arr)
        oh.update(tag + repr(arr.shape).encode() + b":")
        oh.update(arr.tobytes())
    owner = (repr(tuple(sorted({c[0] for c in canon}))) if canon else "") + "|" + oh.hexdigest()[:16]
    return {"deck_z": out, "pins": pins, "pin_ids": pid, "pin_moves": moves, "pin_owner": owner,
            "digest": h.hexdigest()[:16], "knots": back}


def profile_built(store, comp, parts, ground, reqs):
    """A whole chain's profile, BUILT (see above), solved here in the chain solve's own thread and scope: (record,
    built), built None unless solved (profile_chain's "_built"). Counted in PROFILE_STATS; the record goes to
    PROFILE_SINKS and (BNE_ROADSHAPE_DEBUG=1) beside the build as the shadow's does."""
    import time
    t0 = time.perf_counter()
    rec = profile_chain(store, comp, parts, ground, reqs, False)
    with _PLOCK:
        PROFILE_STATS["total_s"] += time.perf_counter() - t0
        if rec is None:
            PROFILE_STATS["empty"] += 1
        else:
            PROFILE_STATS[rec["status"]] += 1
            for k in ("solve_s", "members_s", "sample_s"):
                PROFILE_STATS[k] += rec["timing"][k]
    if rec is None:
        return None, None
    rec["complete"] = True          # (the chain's own scope decides: a chain read short is never kept)
    rec["_frame"] = store.frame
    for f in list(PROFILE_SINKS):
        f(rec)
    if DEBUG:
        try:
            _profile_write(rec)
        except OSError:
            pass
    return rec, rec.get("_built")


def pins_near(recs, la0, lo0, la1, lo1, pad_m):
    """The pins [(lat, lon, dz)] of profile records' built outputs (an iterable of _built dicts) coming within pad_m of
    the box (degrees), each member once, in the order of the members' identities (the order every caller sees).
    (tq259 r259c/r259d, Codex P2 2) A member is its SOURCE: a dict's "pin_ids" (parallel to its "pins": _built's deck
    end, pin_id; roadsys._ramp_pins' kept end), never its packet, so a hole (a missing knot) never merges, splits or
    reorders members; two pins of one identity (one deck end in two records: two chains holding copies of it) are one
    member, the copies of the least OWNER ("pin_owner": its chain's canonical part keys, then its whole solve's digest;
    sources, so a hole never changes which record wins). (tq259 r12, Codex r259e P2 1, I1) Copies of one owner (one
    solve held twice: the same stations, values differing only where a read failed) are merged STATION BY STATION
    (_merge_copies): a station present in any copy is present, so a hole changes only a station missing in every
    copy, in every record order (r259d took one whole copy by its packet: -2.188 vs -2.203 m). A dict without ids (one
    of another producer): its packet bytes are its identity, as before.
    (tq259 r13, Codex r259f P2 I1) Admission on canonical provenance FIRST: the owner and the merged member are chosen
    from every copy, holes and all; THEN the member's gates: no present station (finite dz) -> none; with "pin_moves"
    (_built's records; merged by elementwise max: commutative, any record order) a member that moves less than
    PIN_MIN_DZ_M at every station -> none (a dict without them, roadsys._ramp_pins' kept ramps: no movement gate, it
    emits movers only); THEN the box test. A single finite copy: the same members, the same bits (the gates moved,
    not changed). PROFILE_STATS["alias_twins"] counts kept members whose packet bytes equal another kept member's
    under a different identity (the alias cut, not unified: design r13 (a)): the gate measures its frequency."""
    import roadsys
    dla = pad_m / _M_PER_DEG_LAT
    dlo = pad_m / (_M_PER_DEG_LON * max(0.05, dmath.cos(math.radians(max(abs(la0), abs(la1))))))
    out = {}
    for b in recs:
        pins = (b or {}).get("pins", ())
        ids = (b or {}).get("pin_ids")
        if ids is None or len(ids) != len(pins):
            ids = None
        owner = str((b or {}).get("pin_owner") or "")
        mvs = (b or {}).get("pin_moves")
        if mvs is None or ids is None or len(mvs) != len(pins):
            mvs = None
        for n, p in enumerate(pins):
            pla, plo = p[0], p[1]
            k = (pla.tobytes(), plo.tobytes(), p[2].tobytes(), p[3].tobytes(), p[4], p[5].tobytes(), p[6].tobytes(),
                 p[7].tobytes() if len(p) > 7 else b"")    # (690, tq252 R2: a dig's own taper)
            ident = (b"I", bytes(ids[n])) if ids is not None else (b"P",) + k
            own = owner if ids is not None else ""
            mv = None if mvs is None else np.asarray(mvs[n], np.float64)
            got = out.get(ident)
            if got is None or own < got[0]:
                out[ident] = (own, {k: p}, [mv])
            elif own == got[0]:
                got[1][k] = p
                got[2].append(mv)
    keep, twins = [], {}
    for i in sorted(out):
        c = out[i][1]
        p = _merge_copies([c[kk] for kk in sorted(c)])
        # (r13 I1: the presence and movement gates on the merged member, after its owner is chosen)
        if not np.isfinite(np.asarray(p[2], np.float64)).any():
            continue
        mv = _merge_moves(out[i][2], len(p[2]))
        if mv is not None and not (len(mv) and float(mv.max()) >= PIN_MIN_DZ_M):
            continue
        # (tq259: by the finite knots, roadsys._box_out: a missing knot's NaN lat made max() NaN, never outside.
        # r12 own pass: the box test on the MERGED member, after its owner is chosen: a copy whose holes put its
        # finite knots outside the box neither picks the owner nor drops its present stations from the member)
        if not roadsys._box_out(p[0], p[1], la0 - dla, la1 + dla, lo0 - dlo, lo1 + dlo):
            keep.append(p)
            if i[0] == b"I":
                pk = _packet_bytes(p)
                twins[pk] = twins.get(pk, 0) + 1
    n_tw = sum(v - 1 for v in twins.values())
    if n_tw:
        with _PLOCK:
            PROFILE_STATS["alias_twins"] += n_tw
    return keep


def _packet_bytes(p):
    """A pin packet's bytes (pins_near's copy key: every array's, the half width's repr)."""
    return b"|".join(np.ascontiguousarray(v, np.float64).tobytes() if not isinstance(v, (float, int)) else repr(v).encode()
                     for v in p)


def _merge_moves(moves, n):
    """(tq259 r13 I1) One member's movement per station from its copies' "pin_moves" (pins_near): the elementwise max
    over the copies of the member's n stations (commutative and exact: any record order, the same bits; a copy of
    another shape never comes from one solve, _merge_copies keeps the least packet then); None when any copy has none
    (another producer's dict: no movement gate) or no copy has n stations."""
    if not moves or any(m is None for m in moves):
        return None
    same = [m for m in moves if len(m) == n]
    if not same:
        return None
    out = same[0].copy()
    for m in same[1:]:
        out = np.maximum(out, m)
    return out


def _merge_copies(copies):
    """(tq259 r12, Codex r259e P2 1, I1) One member from its copies of one owner (pins_near; copies sorted by their
    packet bytes, distinct): station by station, a present station (finite dz, roadsys.finite's knots) beats a missing
    one; two present or two missing: the least by the station's tuple bytes (lat, lon, dz, height, fade, share[,
    taper]): a min under one total order, so the same member in every order of the copies, and a copy whose only
    difference is a hole changes nothing a present copy holds. Copies whose shape differs (lengths, half width, a taper
    in one only: never from one solve) fall back to the least packet, the first."""
    first = copies[0]
    if len(copies) == 1:
        return first
    cols = (0, 1, 2, 3, 5, 6) + ((7,) if len(first) > 7 else ())
    n = len(first[2])
    for c in copies[1:]:
        if len(c) != len(first) or c[4] != first[4] or any(len(c[j]) != n for j in cols):
            return first
    best = [np.array(first[j], np.float64, copy=True) for j in cols]
    for c in copies[1:]:
        for t in range(n):
            pb, pc = bool(np.isfinite(best[2][t])), bool(np.isfinite(c[2][t]))
            if pc == pb:
                sb = b"".join(np.float64(best[i][t]).tobytes() for i in range(len(cols)))
                sc = b"".join(np.float64(c[j][t]).tobytes() for j in cols)
                take = sc < sb
            else:
                take = pc
            if take:
                for i, j in enumerate(cols):
                    best[i][t] = c[j][t]
    out = list(first)
    for i, j in enumerate(cols):
        out[j] = best[i]
    return tuple(out)


def profile_skipped(why):
    with _PLOCK:
        sk = PROFILE_STATS["skipped"]
        sk[why] = sk.get(why, 0) + 1


def profile_published(store, comp, parts, ground, reqs, short=False):
    """A published chain's shadow profile (see above): queued for the background thread (a full queue drops it,
    counted), or solved here with PROFILE_SYNC. Never raises into the build."""
    job = (store, comp, parts, ground, reqs, short)
    if PROFILE_SYNC:
        _profile_job(job)       # (tools only: a fault here also marks the enclosing scope, the tool's)
        return
    global _PQ
    import queue
    import threading
    with _PLOCK:
        if _PQ is None:
            _PQ = queue.Queue(maxsize=256)
            threading.Thread(target=_profile_loop, name="roadshape-profile", daemon=True).start()
    try:
        _PQ.put_nowait(job)
    except queue.Full:
        with _PLOCK:
            PROFILE_STATS["dropped"] += 1


def _profile_loop():
    while True:
        job = _PQ.get()
        try:
            _profile_job(job)
        except Exception:               # (a shadow: never in the build's way)
            pass


def _profile_job(job):
    import logging
    import time
    import revisit
    t0 = time.perf_counter()
    try:
        # (its own scope: what the shadow read short marks its record incomplete; rideprobe leaves those out)
        with revisit.scope() as read:
            rec = profile_chain(*job)
        if rec is not None:
            rec["complete"] = bool(read.complete)      # (the chain's own build read short: rec["short"])
    except Exception as ex:
        logging.getLogger("earthd.roadshape").debug("profile: %s: %s", type(ex).__name__, ex)
        with _PLOCK:
            PROFILE_STATS["error"] += 1
        return
    with _PLOCK:
        PROFILE_STATS["total_s"] += time.perf_counter() - t0
        if rec is None:
            PROFILE_STATS["empty"] += 1
            return
        PROFILE_STATS[rec["status"]] += 1
        for k in ("solve_s", "members_s", "sample_s"):
            PROFILE_STATS[k] += rec["timing"][k]
    for f in list(PROFILE_SINKS):
        f(rec)
    if DEBUG:
        _profile_write(rec)


def _profile_write(rec):
    """BNE_ROADSHAPE_DEBUG=1: the record as JSON beside the build (named by its content's digest, the timing left out)."""
    import hashlib
    import json
    import revisit
    if not revisit.CACHE_DIR:
        return
    d = os.path.join(revisit.CACHE_DIR, "debug", "roadshape_profile", f"f{PROFILE_FORMAT}")
    os.makedirs(d, exist_ok=True)
    body = json.dumps({k: v for k, v in rec.items() if k != "timing" and not k.startswith("_")}, sort_keys=True,
                      separators=(",", ":"))
    name = hashlib.sha256(body.encode()).hexdigest()[:20] + ".json"
    tmp = os.path.join(d, name + f".{os.getpid()}.tmp")
    with open(tmp, "w") as f:
        f.write(body)
    os.replace(tmp, os.path.join(d, name))


def _knots(xy, step):
    """(knots (n + 1, 2), their arcs, the line's arcs): xy cut in n equal pieces of at most step m (profile.rs's
    resample)."""
    xy = np.asarray(xy, np.float64)[:, :2]
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    n = max(1, int(math.ceil(s[-1] / step)))
    t = s[-1] * np.arange(n + 1, dtype=np.float64) / n
    t[-1] = s[-1]
    return np.stack([dnp.interp(t, s, xy[:, 0]), dnp.interp(t, s, xy[:, 1])], axis=1), t, s


def _ground_lines(store, decks, with_ids=False):
    """The ground road lines within reach of the decks' ends (each feature's longest copy over the cells read; sorted
    by content: (first point, last point, vertices) to 1 mm)."""
    import mapcells
    reach = ANCHOR_MAX_M + ANCHOR_PAD_M
    ends = np.array([p for xy in decks for p in (xy[0], xy[-1])], np.float64)
    x0, y0 = ends.min(axis=0) - reach
    x1, y1 = ends.max(axis=0) + reach
    la, lo, _ = store.frame.enu_to_geodetic(np.array([x0, x1]), np.array([y0, y1]), 0.0)
    # (tq259 r259d, Codex P2 3: longitudes unwrapped round the frame's origin (cells_for_coords): a deck end 11 m
    # west of +180 asked min/max over +-180 and raised CellBudgetExceeded (16384 cells); off the seam the same call)
    keys = mapcells.cells_for_coords(np.asarray(la, np.float64), np.asarray(lo, np.float64))
    best = {}
    for key in sorted(keys, key=str):
        for k, lines in _cell_ground(store, key):
            for j, ln in enumerate(lines):
                ln = np.asarray(ln, np.float64)[:, :2]
                if len(ln) < 2:
                    continue
                d = dnp.hypot(*(ln[:, None, :] - ends[None, :, :]).transpose(2, 0, 1)).min()
                if d > reach:
                    continue
                L = float(np.sum(dnp.hypot(*np.diff(ln, axis=0).T)))
                kk = (k, j)
                old = best.get(kk)
                if old is None or (L, ln.tobytes()) > (old[0], old[1].tobytes()):
                    best[kk] = (L, ln)
    def sort_key(k):
        ln = best[k][1]
        return (round(float(ln[0, 0]), 3), round(float(ln[0, 1]), 3), round(float(ln[-1, 0]), 3),
                round(float(ln[-1, 1]), 3), len(ln))
    ordered = sorted(best, key=sort_key)
    out = [best[k][1] for k in ordered]
    return (out, [k[0] for k in ordered]) if with_ids else out


def _cell_ground(store, key):
    """[(fid, [ground lines ENU])] of map cell key's drivable ground roads, read for the shadow ALONE: never through
    the store's cell entries (their cache serves the builds; a shadow filling it evicted live entries, Codex review of
    P3a) nor anything kept on the store. The map's cell itself is the process's shared read (the same data whoever
    reads it). A lane section's line is the map's (lanesections.unplaced, memoised on the features as the store does)."""
    import lanesections
    import roads as roadsmod
    import roadsys
    # (r13 I2: built (P3b), road_layer's one record: None, a raise or a stand-in faults here, a profile without that
    # cell's roads never kept; P3a's shadow (nothing built) reads it as before)
    feats = roadsys.road_layer(store.cell_fn, key) if PROFILE_BUILT else store.cell_fn(key)
    if feats is None or not len(feats):
        return []
    rs = roadsmod.road_specs(feats)
    placed = feats.attrs.get(lanesections.PROFILE)
    out = []
    for i in range(len(feats)):
        if rs[i] is None:
            continue
        rings = roadsmod.ground_parts(feats, i)
        if placed is not None and placed[i]:
            # (on the map's line, as the decks are: roads.BridgeProfiles._cell_entries' rule and its memo on the
            # features, a pure function of them)
            memo = feats.__dict__.setdefault("_unplaced_ground", {})
            got = memo.get(i)
            if got is None:
                got = memo[i] = lanesections.unplaced(feats, i, rings)
            rings = got
        if rings:
            out.append((str(feats.ids[i]), mapgeom.enu_rings(feats, store.frame, rings)))
    return out


def _flat(lines):
    lines = [np.asarray(ln, np.float64)[:, :2] for ln in lines]
    off = np.r_[0, np.cumsum([len(ln) for ln in lines])].astype(np.int64)
    xy = np.concatenate(lines) if lines else np.zeros((0, 2))
    return np.ascontiguousarray(xy, np.float64), [int(v) for v in off]


def _surface_forks(store, keys, decks, dz, specs):
    """Lane-graph forks at deck bearings in this chain's canonical frame.
    Only members of one structural level can share the pavement up to a nose."""
    import fast
    import roadsurf3
    eligible = [sp.kind == "paved" and sp.cls in roadsurf3.V3_CLASSES for sp in specs]
    if sum(eligible) < 2:
        return []
    ends = np.concatenate([d[[0, -1]] for d, ok in zip(decks, eligible) if ok])
    box = [*ends.min(axis=0), *ends.max(axis=0)]
    groups = fast._ef.deck_surface_groups([np.c_[d, z] for d, z in zip(decks, dz)],
                                           [float(sp.width) for sp in specs], eligible, box)
    out, memo = [], {}
    for group in groups:
        if len(group) < 2:
            continue
        indices = {}
        homes = set()
        for i in group:
            indices.setdefault(roadsurf3._base(keys[i][0]), []).append(i)
            for x, y in decks[i][[0, -1]]:
                homes.update(roadsurf3._cells_of(store.frame, (x - JOIN_M, y - JOIN_M, x + JOIN_M, y + JOIN_M)))
        for home in sorted(homes):
            graph = roadsurf3._cell_lanes(home, store.cell_fn, memo)
            for ev, _rows, _bounds, _box, _reach in roadsurf3._projected_events(store.frame, graph):
                if ev["kind"] not in ("diverge", "merge"):
                    continue
                trunk, main, branch = [indices.get(roadsurf3._base(fid), []) for fid in ev["segs"]]
                if not main or not branch:
                    continue
                node, = roadsurf3._to_frame(store.frame, graph["frame"], [ev["node_xy"]])
                reach = ev["s"]["nose"] * (0.001 if ev["kind"] == "diverge" else -0.001)
                for a in main:
                    for b in branch:
                        for t in trunk or [-1]:
                            if a != b:
                                out.append((t, a, b, *node, max(0., reach)))
    return sorted(set(out))


def _profile_rail_heads(store, lines, crossings, indices, ids):
    """Rail-head elevations in the chain frame where the rail mesh has a lattice height."""
    import fast
    import railprofile
    import railways
    elev = getattr(store, "profile_bed_elev", None)
    if elev is None or not railprofile.ENABLED:
        return {}
    fast.require(562, "surface_rail_samples")
    samples = fast._ef.surface_rail_samples(lines, [(i, c[2]) for i, c in zip(indices, crossings)], railways.STEP_M)
    rails = [(ids[i], "rail", "ground", np.array([a, b])) for i, (a, b, _) in zip(indices, samples)]
    frame = store.frame
    key = ("beds", round(float(frame.lat0), 7), round(float(frame.lon0), 7))
    beds = railprofile.beds(frame, key, store.cell_fn, railways.point_ground(frame, elev), rails)
    return {j: float(z[0] + t * (z[1] - z[0]) + railways.RAIL_TOP_M)
            for j, ((_, _, t), z) in enumerate(zip(samples, beds)) if np.isfinite(z).all()}


def profile_chain(store, comp, parts, ground, reqs, short=False):
    """One chain's shadow profile record (a dict), or None (no deck). parts: {key: (spec, xy, z, lon, level)} as
    published (the level: the chain pool's)."""
    import time
    import fast
    import roads as roadsmod
    fast.require(562 if ROBUST_PROFILE else 560 if SURFACE_PROFILE else PROFILE_KERNEL, "profile_solve")
    ef = fast._ef
    keys, seen, group = [], {}, []
    for k in comp:          # (one deck kept twice under two part keys, a copy per cell: once, the first key's)
        v = parts.get(k)
        if v is None or len(v[1]) < 2:
            continue
        sig = tuple(np.round(np.asarray(v[1], np.float64)[:, :2], 2).ravel().tolist())
        rsig = tuple(np.round(np.asarray(v[1], np.float64)[::-1, :2], 2).ravel().tolist())
        got = seen.get(sig, seen.get(rsig))
        if got is not None:
            # (tq259 r259d: the copy's way round against the kept one: its sig is the kept one's, or the reverse)
            group[got].append((k, sig != keys[got][1]))
            continue
        seen[sig] = len(keys)
        group.append([(k, False)])
        keys.append((k, sig))
    keys = [k for k, _s in keys]
    if not keys:
        return None
    canon = pin_canon(group)
    t0 = time.perf_counter()
    specs = [parts[k][0] for k in keys]
    on_surface = False
    if SURFACE_PROFILE:
        import roadsurf3
        on_surface = any(sp.kind == "paved" and sp.cls in roadsurf3.V3_CLASSES for sp in specs)
    decks = [np.asarray(parts[k][1], np.float64)[:, :2] for k in keys]
    dz = [np.asarray(parts[k][2], np.float64) for k in keys]
    membership = []
    if on_surface and ROBUST_PROFILE:
        gl, ground_ids = _ground_lines(store, decks, with_ids=True)
        membership = [([k[0] for k in keys], ground_ids)]
    else:
        gl = _ground_lines(store, decks)
    dxy, doff = _flat(decks)
    gxy, goff = _flat(gl) if gl else (np.zeros((0, 2)), [0])
    half = [float(sp.width) / 2 for sp in specs]
    anc = [anchor_m(sp) for sp in specs]
    prm = [PROF_JOIN_M, PROF_DIR_M, dmath.cos(math.radians(PROF_ON_DEG)), PROF_STEP_M, float(PROF_MAX_PTS)]
    axy, aoff, ameta, joins, ends = ef.profile_members(dxy, doff, half, anc, gxy, goff, prm, *membership)
    t1 = time.perf_counter()
    nd = len(keys)
    axy = np.asarray(axy, np.float64).reshape(-1, 2)
    ameta = np.asarray(ameta, np.int64).reshape(-1, 4)
    ends = np.asarray(ends, np.int64).reshape(-1, 3)
    # members: the decks (knots, today's heights as built), then the approaches (the local profile)
    kxy, kz, koff = [], [], [0]
    for xy, z in zip(decks, dz):
        kn, t, s = _knots(xy, PROF_STEP_M)
        kxy.append(kn)
        kz.append(dnp.interp(t, s, z))
        koff.append(koff[-1] + len(kn))
    for i in range(len(ameta)):
        kn = axy[aoff[i]:aoff[i + 1]]
        kxy.append(kn)
        koff.append(koff[-1] + len(kn))
    allxy = np.ascontiguousarray(np.concatenate(kxy), np.float64)
    gz = np.asarray(store._ground(allxy), np.float64)      # (the graded physics ground: the plans' heights)
    nk_deck = koff[nd]
    kg_all = np.full(len(allxy), np.nan)
    kg_all[:nk_deck] = gz[:nk_deck]
    for i in range(len(ameta)):
        kz.append(gz[koff[nd + i]:koff[nd + i + 1]])
    kz_all = np.ascontiguousarray(np.concatenate(kz), np.float64)
    t2 = time.perf_counter()
    nm = nd + len(ameta)
    deck = [1] * nd + [0] * len(ameta)
    depth = reqs.get("depth") if reqs else None
    under = [float(roadsmod.crossing_clear(depth, getattr(sp, "cls", None))) for sp in specs]
    # (P3d: an approach under a deck needs its own deck's clearance: the road going on from it, the solve's crossing
    # test holds the pinned ground under the chain's decks)
    under += [under[int(ameta[i][0])] for i in range(len(ameta))]
    level = [float(parts[k][4]) if len(parts[k]) > 4 and parts[k][4] is not None else 1.0 for k in keys]
    level += [0.0] * len(ameta)
    # (abutment bits: a deck's ends with an approach or nothing on; an approach's start, and its end at a deck)
    abut = [0] * nm
    pins, jn = [], [int(v) for v in joins]
    for d, e, kind in ends:
        if kind in (0, 1):
            abut[d] |= 1 << int(e)
        if kind in (0, 4):          # (nothing on, or a joint with nothing going on from it: its height kept)
            pins += [int(d), int(e), 1]
    for i, (d, e, to, reach) in enumerate(ameta):
        m = nd + i
        abut[m] |= 1
        jn += [m, 0, int(d), int(e), 1]
        if reach == 2 and to >= 0:
            abut[m] |= 2
            jn += [m, 1, int(to) // 2, int(to) % 2, 1]
        else:
            pins += [m, 1, 2 if reach == 0 else 1]     # (an anchor: z and z'; a stop short (a junction): z)
    floors, fmeta, sources = [], [], []
    removed = []
    if reqs and reqs.get("req"):
        lines = reqs["lines"]
        clear = float(reqs["clear"])
        idx = {k: i for i, k in enumerate(keys)}
        mask = ()
        ground_ids = []
        rail_ids = []
        rail_heads = {}
        if (on_surface or ROBUST_PROFILE) and reqs.get("road_crossings"):
            gl, cr, road_z, gi = reqs["road_crossings"]
            if gi is None:
                gi = roadsmod.fast_crossing_ground(lines, gl)
            mask = ef.surface_road_floors(
                [np.c_[np.asarray(ln)[[0, -1], :2], np.asarray(parts[k][2])[[0, -1]]] for k, ln in zip(comp, lines)],
                [np.asarray(g)[:, :2] if ROBUST_PROFILE else np.asarray(g)[[0, -1], :2] for g in gl],
                [(c[0], g, *c[2], z) for c, g, z in zip(cr, gi, road_z)])
            if ROBUST_PROFILE:
                ground_ids = [reqs["floor_ids"][i] for i in gi] if "floor_ids" in reqs else []
        if ROBUST_PROFILE and reqs.get("rail_crossings"):
            _, rl, rcr, ri, ids = reqs["rail_crossings"]
            rail_ids = [ids[i] for i in ri]
            if on_surface:
                rail_heads = _profile_rail_heads(store, rl, rcr, ri, ids)
        for n, r in enumerate(reqs["req"]):
            if n < len(mask) and not mask[n]:
                if ROBUST_PROFILE and ground_ids:
                    removed.append((ground_ids[n], str(comp[int(r[0])]), float(r[1])))
                if on_surface:
                    continue
            k = comp[int(r[0])] if int(r[0]) < len(comp) else None
            if k not in idx:
                continue
            ln = np.asarray(lines[int(r[0])], np.float64)[:, :2]
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
            p = (float(dnp.interp(float(r[1]), s, ln[:, 0])), float(dnp.interp(float(r[1]), s, ln[:, 1])))
            c = float(r[3]) if len(r) > 3 and r[3] is not None else clear
            lower = float(r[2])
            if ROBUST_PROFILE:
                j = n - len(mask)
                if j < 0:
                    sources.append(("road", ground_ids[n] if ground_ids else None, lower))
                elif j < len(rail_ids):
                    sources.append(("rail", rail_ids[j], lower))
                    lower = rail_heads.get(j, lower)
                else:
                    sources.append(("water", None, lower))
            floors += [float(idx[k]), p[0], p[1], lower + c]
            fmeta.append((idx[k], p[0], p[1], lower, c))     # (the probes': the surface under, the clearance)
    sprm = [PROF_LAMBDA, PROF_W_G, PROF_D0_M, PROF_D1_M, PROF_EPS_W, PROF_MU, PROF_SPLIT_GAP_M, PROF_SHEET_DZ_M,
            dmath.cos(math.radians(PROF_SHEET_DEG)), PROF_SHEET_REACH_M, PROF_AT_GRADE_M, PROF_DECK_GROUND_M,
            PROF_MAX_GRADE, PROF_GRADE_ADD, PROF_MARGIN, float(PROF_ROUNDS), PROF_ACTIVE_TOL, PROF_RELEASE_TOL,
            PROF_TWIN_OVERLAP, PROF_TWIN_FLOOD, float(PROF_ATTEMPTS), PROF_DROP_ALL]
    surface = []
    if on_surface:
        surface = [_surface_forks(store, keys, decks, dz, specs)]
        if ROBUST_PROFILE:
            # A road represented by a ground member contributes a relative
            # floor: its own height can change in this QP.
            approach_ids = [keys[int(a[0])][0] for a in ameta]
            ground_floors = [((fid or "") if kind == "road" else "", row[4])
                             for (kind, fid, _), row in zip(sources, fmeta)]
            deck_depth = roadsmod.DECK_FULL_DEPTH if depth is None else float(depth)
            surface.extend((True, (approach_ids, ground_floors), deck_depth + 2.3))
    elif ROBUST_PROFILE:
        surface = [None, True]
    approach_half = [half[int(a[0])] for a in ameta] if on_surface and ROBUST_PROFILE else [0.0] * len(ameta)
    zsol, report, tried = ef.profile_solve(allxy, koff, kz_all, np.ascontiguousarray(kg_all), deck, half + approach_half,
                                    level, under, abut, jn, pins, floors, sprm, *surface)
    # S4c appends fixed-width observation records after the S4b summary.
    audit = {}
    if ROBUST_PROFILE and report[0] == 0:
        audit["deck_depth_m"] = roadsmod.DECK_FULL_DEPTH if depth is None else float(depth)
        audit["surface_floors"] = on_surface
        audit["floor_sources"] = sources
        audit["attachments"] = removed
        audit["relaxations"] = [report[i:i + 10] for i in range(17, len(report), 10)]
        report = report[:17]
    t3 = time.perf_counter()
    la, lo, _ = store.frame.enu_to_geodetic(allxy[:, 0], allxy[:, 1], 0.0)
    status = _STATUS[int(report[0])] if 0 <= int(report[0]) < len(_STATUS) else "solver"
    built = None
    if status == "solved":
        built = _built(comp, parts, keys, decks, koff, nd, ameta, allxy, np.asarray(zsol, np.float64), half,
                       store.frame, store._ground, canon)
    members = []
    for m in range(nm):
        a, b = koff[m], koff[m + 1]
        ap = m >= nd
        members.append({"kind": "approach" if ap else "deck",
                        "key": None if ap else str(keys[m]),
                        "cls": None if ap else str(getattr(specs[m], "cls", "")),
                        "link": None if ap else bool(getattr(specs[m], "link", False)),
                        "deck": int(ameta[m - nd][0]) if ap else None,
                        "end": int(ameta[m - nd][1]) if ap else None,
                        "reach": int(ameta[m - nd][3]) if ap else None,
                        "level": level[m], "half": round(float((half + [0.0] * len(ameta))[m]), 3),
                        "xy": [[round(float(x), 3), round(float(y), 3)] for x, y in allxy[a:b]],
                        "ll": [[round(float(la[i]), 7), round(float(lo[i]), 7)] for i in (a, b - 1)],
                        "z_today": [round(float(v), 3) for v in kz_all[a:b]],
                        "z_solved": [round(float(v), 3) for v in zsol[a:b]],
                        "z_try": [round(float(v), 3) for v in tried[a:b]] if len(tried) else None})
    return {"format": PROFILE_FORMAT, "chain": str(min(comp)), "status": status, "short": bool(short),
            "report": [round(float(v), 4) for v in report], "joins": [jn[i:i + 5] for i in range(0, len(jn), 5)],
            "pins": [pins[i:i + 3] for i in range(0, len(pins), 3)], "floors": len(floors) // 4,
            "members": members, "timing": {"members_s": t1 - t0, "sample_s": t2 - t1, "solve_s": t3 - t2},
            "_built": built, "_floors": fmeta, **audit}
