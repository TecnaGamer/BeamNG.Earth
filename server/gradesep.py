"""The grade separations the map has no bridge for (2026-10-27, the user: "Sure start with the missing then steep decks,
then tunnels"; GitHub #387: a railway over a trunk road with no bridge on either was drawn as a hump the road climbed
over). Where two ground lines (drawn roads, drawn railways) cross with no junction, the ground on either side of the
crossing tells which is above: the upper one, higher by SEP_M (and by SIDE_M on each side of each line, so a road up
a hillside crossing one along it is no bridge), gets a bridge over the lower one's carriageway and CLEAR_M either side.
Two more without the heights: a line over a railway's short tunnel (railways.SHORT_TUNNEL_M: OSM tags the line under a
road bridge so; the road over it had none, 2026-10-25), and a short stretch between two decks crossing a ground line (a
flyover's middle left untagged). And a railway over a road's tunnel at its portal, its bed reaching out over the open cut
(_rails_over_portals). A span past a line's end goes on along the line joined there.

A cell's are found among its roads and its neighbours' (the crossings of its lines out of the cell), with the map's own
ranges (roads.tag_level_ranges), so every cell finds the same bridges for a line: roads.level_ranges adds them where
the map has no range (MapData.cell hooks a cell's roads layer: hook()). The kernels: earthfast gradesep_candidates /
gradesep_spans; the ground: the DEM at DEM_ZOOM, raw (not graded).
"""
import logging
import os
import threading
import weakref

import numpy as np

import fast
import dnp
import jobtrace
import staging
import mapcells
import racedig
import roads
import railways

log = logging.getLogger("earthd.gradesep")

# All of it off by default (2026-10-27 in-game A/B on fresh caches): every cell whose level ranges are asked reads its
# eight neighbours, and grading asks a ring of cells round a road tile, so a first visit read about twice the roads
# cells (PC: +7-12 s to the first road tile; Steam Deck, no warm-up threads: first road tile 141 s against 91 s off).
# BNE_GRADESEP=on turns it on. The default, "tunnels": only a line over another's short tunnel (an underpass OSM maps
# as the lower road's tunnel, a railway's short "tunnel" under a road bridge: GitHub #450, the A-7 at Malaga on two
# short decks over an open road, drawn as a tube in an embankment), and a cell's neighbours read only when the cell
# has such a tunnel itself (few do: no cost elsewhere). off: none.
MODE = os.environ.get("BNE_GRADESEP", "tunnels")
ON = MODE == "on"
TUNNELS = MODE in ("on", "tunnels")
VERSION = 7             # in MapData.versions(): every cell's ranges (cell_facts) and tiles made again on a change (3: a ring of
                        # tunnel pieces closed on itself is no underpass; 4: LID_GAP_M, _rails_over_portals, and the
                        # tunnels' ends of roads.level_ranges; 5: _rim_to_rim, and roads.deck_profile_once's
                        # envelope under an inferred deck: the plans are keyed by this too, PLANS_FORMAT as it was;
                        # 6: _rim_to_rim's ends: near the rim's height, the street's own next way, an open road in the
                        # strip of floor left; 7: ... the height taken where the carriageway the end stops short of
                        # runs, not under the end; a one-way pair's arms, a ring past a stub, a kept tunnel in
                        # the strip)
DEM_ZOOM = 15
SEP_M = 4.0             # m the upper line's ground stands above the lower one's (medians of four heights each)
SIDE_M = 2.0            # m ... at least, on each side of each line
END_M = 2.0             # m: a crossing this close to a line's end is a junction (or a level crossing's join)
SAMPLE_GAP_M = 8.0      # m past the other line's half width (over the sine) to the nearer height, then
SAMPLE_STEP_M = 12.0    # m on to the farther one
MIN_SIN = 0.3           # flatter crossings taken as this (the reach would run away)
CLEAR_M = 5.0           # m of span past the lower line's half width either side (shoulders, abutment slopes)
MIN_HALF_M = 8.0        # m of span at least either side of the crossing
GAP_MAX_M = 150.0       # m: a stretch between two decks this short crossing a ground line is a bridge whole, and
GAP_SHARE = 1.0         # one shorter than this times the longer deck it joins (an interchange ramp's untagged piece:
# Springfield's flyover 97 m between a 373 m and a 62 m deck stood 0 m over I-95 coming down to it; a freeway between
# its short street bridges runs on the ground). (One joining a deck that crosses a road close by, unable to come down
# there, was tried too: the DEM's ground under a short overpass is the lower road's dip smoothed, and urban freeways
# became viaducts.)
TOUCH_M = 1.0           # m: ends this close are joined
TURN_COS = 0.7          # a span goes on onto a joined line turning less than ~45 degrees
SHORT_ROAD_TUNNEL_M = 80.0  # m: a road's tunnel this short crossed by a ground line ...
LID_GAP_M = 40.0        # ... but one this near a longer tunnel of its road is a lid before that one's portal
UNDERPASS_COVER_M = 12.0    # ... with less ground over it than this (over its approaches PORTAL_OUT_M past its portals)
PORTAL_OUT_M = 10.0         # is an underpass: ground under the line over it, which gets the bridge (_underpasses)
CUT_SIDE_M = (15.0, 25.0, 35.0, 45.0)  # m along the line over a longer one's crossing where its ground is read either
                            # side: a cutting (SEP_M over the crossing's ground somewhere on both) makes it an underpass
                            # (a dual carriageway's cutting is 40 m wide and more: Highway 3 at Hameenlinna)
RIMS = os.environ.get("BNE_GRADESEP_RIMS", "on") != "off"   # a span over an underpass goes on over the kept carriageway
                        # by its end to the cut's rim (_rim_to_rim; off: keyed as every BNE_* build switch is, by
                        # revisit's code_key, switches_key and plans_switches_key: the plans, cell facts, archives, packs)
RIM_REACH_M = 45.0      # (_rim_to_rim) m past a span's end a rim is looked for (CUT_SIDE_M's reach)
RIM_STEP_M = 2.0        # m between the heights read along the line
RIM_FOOT_M = 20.0       # an end left on the floor is this near its rim at most: the floor between is narrower than a
                        # carriageway with its shoulders (I-395 under F Street: 15 m; Porte Maillot's street: 33 m)
RIM_GRADE = 0.15        # the ground past a rim climbs no steeper (a cut's wall is; a hillside going on is no rim)
RIM_CLEAR_M = 1.0       # a lengthened end stays this far from the carriageway of another ground line it would
                        # reach (a deck's 0.7 m overrun past its span: its end is no kerb across that line's lanes)
RIM_NEAR_M = 1.0        # ... a carriageway whose own ground (where the street comes nearest its line) is at most this
                        # far under the rim's: the end lies on that carriageway's flat shoulder (RIM_CLEAR_M is
                        # grading.SHOULDER_M), so its finished ground is the carriageway's level, whatever the raw
                        # ground under the end (a wall the DEM smears over 2-4 m under the carriageway: F Street's
                        # end is 3.2-3.9 m under its rim of 12.1-12.4 m there, its deck's end came out at 11.2-11.8).
                        # A carriageway lower than that, on a bench of the wall: the street would dive to it
JOINED_ENDS = os.environ.get("BNE_GRADESEP_JOINED", "on") != "off"   # a junction over a tunnel: its arms' crossings
                            # within END_M of the node count for the underpass test (_underpasses)
NEAR_M = 60.0           # m round the cell's own lines that neighbours' lines are taken from
RAIL_HALF_M = 2.5       # m: a track's half width (its ballast)


def hook(md, key):
    """The callable a cell's roads layer carries (roads.level_ranges): {feature row: [(from, to, "bridge" | "ground")
    fractions]} of the bridges found and of the underpasses under them, made once per decoded layer. A making short of
    something (n faults: a neighbour or DEM tile not there, the layer itself a stand-in) is kept with its count beside
    it, one tuple: every asker within roads.FACTS_SHORT_S takes its faults too (revisit.carry), a later one makes it
    again (tq440 A)."""
    import time
    import revisit
    lock = threading.Lock()
    memo = {}

    def run(feats):
        e = memo.get("spans")
        if e is not None:
            if not e[1]:
                return e[0]
            if time.monotonic() - e[2] < roads.FACTS_SHORT_S:
                revisit.carry(e[1])
                return e[0]
        with lock:
            e = memo.get("spans")
            if e is not None and e[1] and time.monotonic() - e[2] < roads.FACTS_SHORT_S:
                revisit.carry(e[1])
            elif e is None or e[1]:
                got, n = _spans_kept(md, key, feats) if TUNNELS else ({}, 0)
                e = memo["spans"] = (got, n, time.monotonic())
        return e[0]
    return run


def _spans_kept(md, key, feats):
    """(spans, n): _spans through this process's cell cache (roads._FACTS_MEM, by the layer's cell id): the map data
    reloads a city's layers again and again, and each copy made them again (33 makings of ~0.2 s for 3 Manhattan
    cells' plans, 2026-11-02). Kept only when made whole: n, the making's faults in a scope of its own round it (the
    pool threads' too: a neighbour's or a DEM tile's stand-in is said where it is taken), carried to this thread (its
    keep tests: roads._cell_ranges); 0 clean. A stand-in layer (_bnge_fallback: its rows are not the real layer's,
    though its cell id is) neither reads nor writes the shared entry and is a fault of its own (tq440 A)."""
    import revisit
    import roads
    standin = "_bnge_fallback" in feats.__dict__
    cid = None if standin else feats.__dict__.get("_bnge_cell")
    mk = (cid, "gradesep", MODE, VERSION, ON, TUNNELS, racedig.ON) if cid is not None else None
    if jobtrace.ON:                     # (tq411's trace only, admit.py: the shared entry's record kept beside it)
        import admit as adm
        adm.enter()
    else:
        adm = None
    if mk is not None:
        with roads._FACTS_LOCK:
            got = roads._FACTS_MEM.get(mk)
            if adm is not None:
                rec = adm.SIDE.get(mk)
        if got is not None:
            spans, why = got
            feats.__dict__["_gradesep_why"] = why
            if adm is not None:
                adm.reused(feats, rec)
            return spans, 0
    with revisit.scope(local=True) as rd:
        if standin:
            revisit.fault(here=True)
        spans = _spans(md, key, feats)
    n = rd.n or (1 if rd.until is not None else 0)
    if n:
        revisit.carry(n)
    elif mk is not None:
        with roads._FACTS_LOCK:
            roads._FACTS_MEM[mk] = (spans, feats.__dict__.get("_gradesep_why"))
            if adm is not None:         # (the put done: its record beside it, no event under the lock)
                rec = adm.kept(feats)
                if rec is None:
                    adm.SIDE.pop(mk, None)
                else:
                    adm.SIDE[mk] = rec
            while len(roads._FACTS_MEM) > roads.FACTS_MEM_KEPT:
                roads._FACTS_MEM.popitem(last=False)
        if adm is not None:
            adm.put_done(feats)
    return spans, n


_POOL = None
_POOL_LOCK = threading.Lock()


def _mixed(joins, lays):
    """Fault the reader (revisit.fault(here=True)) when a layer of lays is of another join generation than joins (the
    owner's _bnge_joins; None: not checked): two generations read together are not kept (tq456 D, tq503)."""
    if joins is not None and any(f is not None and f.__dict__.get("_bnge_joins", joins) != joins for f in lays):
        import revisit
        revisit.fault(here=True)


def neighbours_hook(md, key, joins=None):
    """The callable a cell's roads layer carries (roads.lane_flow): the roads layers of the eight cells round it
    (_neighbours), held weakly: handed back while the map data (or a caller) still has them, asked again once gone; a
    cell without one is not asked again. A plain list made every layer keep its neighbours alive, and those theirs, so
    no roads layer a server process decoded was ever freed by MapData's memory cap (GitHub #893: 270 cells driven three
    times at MEM_MB 192, 647 layers alive for the 175 it kept and 500 MB of private memory, still growing; now 180 for
    180 and 241 MB, flat, in the same time). joins: the owner's join generation (mapdata._joins): a cell asked for whose
    layer is of another (one held from before the run's builds changed) faults the reader."""
    lock = threading.Lock()
    keys = _neighbour_keys(key)
    names = [str(k) for k in keys]
    refs = [_UNREAD] * len(keys)    # per key: a weak reference to its roads layer, None (none there) or _UNREAD

    def run(want=None):
        """The eight layers (None where a cell has none); want: only the cells with these names are read (the others
        None unless at hand already): a caller that needs a few of them (a road's home cell, the cells a road
        crosses) does not have the rest decoded, and theirs (2026-11-11: most of a cold first block's halo)."""
        with lock:
            got = [r() if r is not None and r is not _UNREAD else None for r in refs]
            # (a held stand-in past its time, asked for, is read again: roads._gradesep_many refuses the spans of
            # one in reach, and the map data drops it only when its own key is asked. tq440 A, L8b)
            # (and one marked short since STAND_IN_S, mapdata._layer_stale: tq456 C1)
            todo = [i for i, r in enumerate(refs) if (r is _UNREAD or (r is not None and (got[i] is None or
                    _layer_stale(got[i]))))
                    and (want is None or names[i] in want)]
            if todo:
                for i, f in zip(todo, _neighbours(md, key, [keys[i] for i in todo])):
                    got[i] = f
                    refs[i] = weakref.ref(f) if f is not None else None
        # (a stand-in asked for, fresh or held, faults its reader on every read: its first taker's fault was the
        # pool task's, a held one had none; tq503 R1)
        asked = [f for i, f in enumerate(got) if want is None or names[i] in want]
        if any(f is not None and "_bnge_fallback" in f.__dict__ for f in asked):
            import revisit
            revisit.fault(here=True)
        _mixed(joins, asked)
        return got
    run.names = names
    return run


_UNREAD = object()


def _stand_in_stale(f):
    import mapdata
    return mapdata._stand_in_stale(f)


def _layer_stale(f):
    import mapdata
    return mapdata._layer_stale(f)


def _neighbour_keys(key):
    """The keys of the eight cells round key (fewer at the map's top and bottom rows)."""
    return [mapcells.CellKey(key.z, (key.x + dx) % key.n, key.y + dy)
            for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dx or dy) and 0 <= key.y + dy < key.n]


def _neighbours(md, key, keys=None):
    """The roads layers of the eight cells round key (or of keys), asked at once (one after another, cold, they held a
    fresh place's first road tile ~7 s: 2026-10-27 A/B)."""
    global _POOL
    keys = _neighbour_keys(key) if keys is None else keys
    if staging.GROUND and getattr(md, "cip", None) is not None and hasattr(md, "neighbour_roads"):
        return md.neighbour_roads(keys)
    with _POOL_LOCK:
        if _POOL is None:
            from runtimeprofiler import ThreadPoolExecutor
            _POOL = ThreadPoolExecutor(8, thread_name_prefix="gradesep-cells")
    futs = [_POOL.submit(lambda k: md.cell(k, layers=("roads",), kind="demand").layers.get("roads"), k) for k in keys]
    if jobtrace.ON:     # (BNGE_JOBTRACE, tq449: a plan window's wait for them named, not the bound future's f_lambda)
        return [jobtrace.fut_result("f_gradesep_cells", f) for f in futs]
    return [f.result() for f in futs]


def _kind_half(feats, i):
    """(kind, half width m) of feature i as a crossing line: 0 a drawn road, 1 a drawn railway; None neither
    (_layer_rows')."""
    kinds, halves = _layer_rows(feats)[:2]
    return None if kinds[i] < 0 else (int(kinds[i]), float(halves[i]))


def _layer_rows(f):
    """Every feature's crossing line of a layer as arrays, once per decoded layer: (kind (-1: no crossing line; 0 a
    drawn road: its class's style, built; 1 a drawn railway), half width, piece offsets, piece kinds (-1: a deck), from,
    to, the ids as str). The pieces by its map ranges (roads.tag_level_ranges): its ground pieces (kind), a railway's
    short tunnels (2), a road's tunnels (3: an underpass if a line crosses over it close above, _underpasses; none for a lid, LID_GAP_M) and its
    bridges (deck: their ends are deck ends); earthfast.gradesep_layer_rows (per feature in Python, 2026-11-02: 1.5 s
    of two cells' planning)."""
    got = f.__dict__.get("_gs_layer")
    if got is None:
        n = len(f)
        if "subtype" in f.attrs:
            fast.require(664, "gradesep_styles")
            kinds, halves = fast._ef.gradesep_styles(f, roads.STYLE, roads.unbuilt_mask, roads.cycle_streets,
                                                      railways.drawn, racedig.ON, RAIL_HALF_M)
            toff, trng, tkind = roads._tag_flat(f)
            poff, pk, pa, pb = fast._ef.gradesep_layer_rows(
                kinds, toff, trng, tkind, np.ascontiguousarray(f.lonlat, np.float64).reshape(-1, 2),
                np.ascontiguousarray(f.coord_off, np.int64), np.ascontiguousarray(f.ring_off, np.int64),
                np.ascontiguousarray(f.part_off, np.int64), roads.MIN_PART, railways.SHORT_TUNNEL_M,
                (SHORT_ROAD_TUNNEL_M, LID_GAP_M))
        else:
            kinds, halves = np.full(n, -1, np.int64), np.zeros(n)
            poff, pk, pa, pb = np.zeros(n + 1, np.int64), np.zeros(0, np.int64), np.zeros(0), np.zeros(0)
        ids = f.ids
        names = ids.tolist() if type(ids) is np.ndarray and ids.ndim == 1 and ids.dtype.kind == "U" else list(map(str, ids))
        got = f.__dict__["_gs_layer"] = (kinds, halves, poff, pk, pa, pb, names)
    return got


def _to_frame(f, frame, r):
    """Layer rows r (_layer_rows) with their pieces' fractions in the frame's metric, kept per frame
    (earthfast.gradesep_to_frame: the gradesep kernels measure along the frame's east/north; the ranges they read and
    give are sub_polyline's, lon scaled by the cosine of the ring's mean latitude: on a 15 km motorway the two put one
    point 8.7 m apart, its deck off the road under it, the A4 at Glaireuse, #1020)."""
    memo = f.__dict__.setdefault("_gs_frame_pab", {})
    key = (frame.lat0, frame.lon0)
    got = memo.get(key)
    if got is None:
        got = fast._ef.gradesep_to_frame(np.ascontiguousarray(f.lonlat, np.float64).reshape(-1, 2), f.xy_in(frame),
                                         np.ascontiguousarray(f.coord_off, np.int64),
                                         np.ascontiguousarray(f.ring_off, np.int64),
                                         np.ascontiguousarray(f.part_off, np.int64), r[2], r[4], r[5])
        if len(memo) >= 4:
            memo.clear()
        memo[key] = got
    return got


def _rows(frame, lays):
    """_spans' rows: the features of lays (the cell's own layer first) whose boxes in frame come within NEAR_M of the
    own layer's box, each id once (the first layer and row it is in), in the order of their ids (the same order
    whichever cell asks), with each one's row in the own layer (by its id; -1 none): (layer index, row, owner) arrays;
    None when the own layer has no box. earthfast.gradesep_rows."""
    return fast._ef.gradesep_rows([(f.xy_in(frame), np.ascontiguousarray(f.coord_off, np.int64),
                                    np.ascontiguousarray(f.ring_off, np.int64),
                                    np.ascontiguousarray(f.part_off, np.int64), roads._lane_flow_ids(f))
                                   for f in lays], NEAR_M)


def _spans(md, key, feats):
    if feats is None or not len(feats) or "subtype" not in feats.attrs:
        return {}
    if not ON and not np.isin(_layer_rows(feats)[3], (2, 3, 4)).any():
        return {}                   # (tunnels only, and the cell has none)
    import revisit
    try:
        others = _neighbours(md, key)
    except Exception as e:      # (left out, and not kept: revisit.fault)
        log.debug("gradesep %s neighbours: %s: %s", key, type(e).__name__, e)
        revisit.fault()
        return {}
    _mixed(feats.__dict__.get("_bnge_joins"), others)   # (its own neighbours too: not kept when mixed, tq503)
    lat_c, lon_c = key.center()
    import geodesy
    frame = geodesy.EnuFrame(lat_c, lon_c, 0.0)
    lays = [f for f in [feats] + others if f is not None and len(f) and "subtype" in f.attrs]
    got = _rows(frame, lays)
    if got is None:
        return {}
    row_layer, row, owner = got
    if jobtrace.ON:                     # (tq411's trace only: a stand-in's rows selected, admit.py)
        import admit
        admit.spans_note(feats, lays, row_layer)
    if not len(row):
        return {}
    # the lines: the rows' ground pieces in the frame (earthfast.gradesep_gather_rows, the layers as they are)
    fast.require(169, "gradesep_gather_rows")
    lr = [_layer_rows(f) for f in lays]
    fpab = [_to_frame(f, frame, r) for f, r in zip(lays, lr)]
    pts, starts, groups, kinds, oa, ob, halves, de = fast._ef.gradesep_gather_rows(
        [(f.xy_in(frame), np.ascontiguousarray(f.coord_off, np.int64), np.ascontiguousarray(f.ring_off, np.int64),
          np.ascontiguousarray(f.part_off, np.int64), r[2], r[3], ab[0], ab[1], r[1]) for f, r, ab in zip(lays, lr, fpab)],
        row_layer, row)
    oi = owner[groups]                  # (each line's row in the cell's own layer, -1: none)
    every, tubes = (pts, starts, kinds, halves, groups, oi, oa, ob), kinds == 4
    if tubes.any():                     # (a lid before a longer tunnel: no underpass)
        pts, starts, (kinds, halves, groups, oi, oa, ob) = _kept(~tubes, pts, starts, kinds, halves, groups, oi, oa, ob)
    if (kinds == 3).any():
        try:
            keep = _underpasses(md, frame, pts, starts, kinds, groups)
        except Exception as e:
            log.debug("gradesep %s underpasses: %s: %s", key, type(e).__name__, e)
            revisit.fault()
            return {}
        if racedig.ON:
            keep &= ~_under_raceways(frame, lays, pts, starts, kinds)
        tubes[np.flatnonzero(~tubes)[(kinds == 3) & ~keep]] = True
        if not keep.all():
            pts, starts, (kinds, halves, groups, oi, oa, ob) = _kept(keep, pts, starts, kinds, halves, groups, oi, oa, ob)
    over = _rails_over_portals(every, tubes)
    if not len(kinds):
        return {}
    fast.require(169, "gradesep_candidates")
    cand, smp = fast._ef.gradesep_candidates(pts, starts, kinds, halves, groups, de, np.array(
        [END_M, SAMPLE_GAP_M, SAMPLE_STEP_M, MIN_SIN, TOUCH_M, GAP_MAX_M, TURN_COS, GAP_SHARE, 0.0 if ON else 1.0],
        np.float64))
    if not ON and len(cand):        # (tunnels only: the lines over a short tunnel, how 1; only those were tried)
        one = cand[:, 5] == 1.0
        cand, smp = cand[one], smp.reshape(-1, 8, 2)[one].reshape(-1, 2)
    oi_l, oa_l, ob_l = oi.tolist(), oa.tolist(), ob.tolist()
    out, why = {}, []                   # (why: (row, from, to, how) for probes, feats._gradesep_why)

    def back(rows, xs):                 # (fractions in the frame's metric as the level ranges measure them)
        if not rows:
            return []
        return fast._ef.gradesep_back(np.ascontiguousarray(feats.lonlat, np.float64).reshape(-1, 2),
                                      feats.xy_in(frame), np.ascontiguousarray(feats.coord_off, np.int64),
                                      np.ascontiguousarray(feats.ring_off, np.int64),
                                      np.ascontiguousarray(feats.part_off, np.int64), np.asarray(rows, np.int64),
                                      np.asarray(xs, np.float64)).tolist()
    under = np.flatnonzero((kinds == 3) & (oi >= 0)).tolist()     # the underpasses: ground under the road bridging them
    ab = back([oi_l[ln] for ln in under for _ in (0, 1)], [x for ln in under for x in (oa_l[ln], ob_l[ln])])
    for k, ln in enumerate(under):
        i, a, b = oi_l[ln], ab[2 * k], ab[2 * k + 1]
        out.setdefault(i, []).append((round(a, 6), round(b, 6), "ground"))
        why.append((i, round(a, 6), round(b, 6), 3))
    if not len(cand) and not len(over):
        return _merged(feats, out, why)
    z = np.full(len(smp), np.nan)
    good = np.isfinite(smp).all(axis=1)
    if good.any():
        try:
            la, lo, _ = frame.enu_to_geodetic(smp[good, 0], smp[good, 1], 0.0)
            z[good] = np.asarray(_dem(md).sample(np.asarray(la), np.asarray(lo), DEM_ZOOM), np.float64)
        except Exception as e:
            log.debug("gradesep %s ground: %s: %s", key, type(e).__name__, e)
            revisit.fault()
            return {}
    sp = fast._ef.gradesep_spans(pts, starts, kinds, halves, cand, np.ascontiguousarray(z.reshape(-1, 8)), np.array(
        [SEP_M, SIDE_M, CLEAR_M, MIN_HALF_M, MIN_SIN, TOUCH_M, TURN_COS], np.float64)) if len(cand) else []
    if RIMS and len(sp):
        try:
            sp = _rim_to_rim(md, frame, pts, starts, sp, every, tubes, (kinds, halves, groups))
        except Exception as e:
            log.debug("gradesep %s rims: %s: %s", key, type(e).__name__, e)
            revisit.fault()
            return {}
    got = []
    own = (pts, starts, oi_l, oa_l, ob_l)
    full = every[:2] + tuple(v.tolist() for v in every[5:])
    for (ln, s0, s1, how), (p_, st_, oi_, oa_, ob_) in [(r, own) for r in sp] + [(r, full) for r in over]:
        ln = int(ln)
        i, a, b = oi_[ln], oa_[ln], ob_[ln]
        L = float(dnp.hypot(*np.diff(p_[st_[ln]:st_[ln + 1]], axis=0).T).sum())
        if i < 0 or L <= 0 or s1 - s0 <= 0:
            continue
        got.append((i, a + (b - a) * float(s0) / L, a + (b - a) * float(s1) / L, int(how)))
    ab = back([g[0] for g in got for _ in (0, 1)], [x for g in got for x in g[1:3]])
    for k, (i, _, _, how) in enumerate(got):
        fa, fbb = round(ab[2 * k], 6), round(ab[2 * k + 1], 6)
        out.setdefault(i, []).append((fa, fbb, "bridge"))
        why.append((i, fa, fbb, how))
    return _merged(feats, out, why)


def _kept(keep, pts, starts, *cols):
    """(pts, starts, the columns cols) of _spans' lines with keep."""
    return (pts[np.repeat(keep, np.diff(starts))], np.r_[0, np.cumsum(np.diff(starts)[keep])].astype(np.int64),
            tuple(v[keep] for v in cols))


def _rails_over_portals(every, tubes):
    """The bridge spans (gradesep_spans' rows) of the drawn railways over a road's tunnel at its portals (every: _spans'
    lines before any is dropped; tubes: those that are tunnels and no underpass)."""
    pts, starts, kinds, halves, groups = every[:5]
    if not tubes.any() or not (kinds == 1).any():
        return []
    fast.require(0, "gradesep_rails_over_portals")
    cand, along = fast._ef.gradesep_rails_over_portals(pts, starts, kinds, tubes, halves, np.ascontiguousarray(groups, np.int64),
                                                       CLEAR_M, MIN_SIN, TOUCH_M)
    if not len(cand):
        return []
    return [*along, *fast._ef.gradesep_spans(pts, starts, kinds, halves, cand, np.full((len(cand), 8), np.nan), np.array(
        [SEP_M, SIDE_M, CLEAR_M, MIN_HALF_M, MIN_SIN, TOUCH_M, TURN_COS], np.float64))]


def _merged(feats, out, why):
    """out with each row's ranges of one kind sorted and joined where they overlap; why kept for the probes."""
    for i, v in out.items():
        m = []
        for a, b, k in sorted(v, key=lambda r: (r[2], r[0], r[1])):
            if m and m[-1][2] == k and a <= m[-1][1]:
                m[-1][1] = max(m[-1][1], b)
            else:
                m.append([a, b, k])
        out[i] = [tuple(r) for r in m]
    feats.__dict__["_gradesep_why"] = why
    return out


def _underpasses(md, frame, pts, starts, kinds, groups):
    """keep per line (pts rows starts[n]..starts[n + 1]; kinds, groups arrays): False for a road's tunnel (kind 3)
    that is no underpass: none of the other ground lines crosses over it away from their ends, or the ground there
    stands UNDERPASS_COVER_M or more (roads.TUNNEL_OPEN_COVER for a tunnel of SHORT_ROAD_TUNNEL_M or longer: the whole
    tunnel, Overture splits one at every node, a 2.6 km motorway tunnel into 50 m pieces) over the ground PORTAL_OUT_M
    past its portals (a short tunnel through a hill with a road over it). OSM maps an underpass as the lower road's
    tunnel under a road on the ground; built as a tunnel, its vault and soil stood over the motorway on top (the A7 at
    Brackel and at Schuby, GitHub #228 / #243). A longer one is an underpass only in a cutting the DEM shows: the ground
    of the line over it SEP_M higher either side of a crossing (CUT_SIDE_M along it), Highway 3 at Hameenlinna (GitHub
    #1009); a covered tunnel on a flat or coarse DEM is no underpass, or every street over it got a humped bridge.
    earthfast.gradesep_underpasses (the DEM read here, once)."""
    def ground(x, y):
        la, lo, _ = frame.enu_to_geodetic(x, y, 0.0)
        return np.asarray(_dem(md).sample(np.asarray(la), np.asarray(lo), DEM_ZOOM), np.float64)
    fast.require(238 if JOINED_ENDS else 169, "gradesep_underpasses")
    return np.asarray(fast._ef.gradesep_underpasses(
        np.ascontiguousarray(pts, np.float64).reshape(-1, 2), np.ascontiguousarray(starts, np.int64),
        np.ascontiguousarray(kinds, np.int64), np.ascontiguousarray(groups, np.int64),
        [TOUCH_M, END_M, PORTAL_OUT_M, SHORT_ROAD_TUNNEL_M, UNDERPASS_COVER_M, roads.TUNNEL_OPEN_COVER, SEP_M]
        + ([1.0] if JOINED_ENDS else []), list(CUT_SIDE_M), ground), bool)


def _rim_to_rim(md, frame, pts, starts, sp, every, tubes, ground=None):
    """sp (rows (line, from m, to m, how)) with each span over an underpass (how 1) lengthened over a parallel
    carriageway of the road below that was kept as a tunnel (tubes: a mask of the lines of every, as _spans has them),
    to the rim of the cut they lie in: an end on the cut's floor (its ground under SIDE_M over the lowest ground under
    the span) with a kept tunnel crossing its line from CLEAR_M before it to MIN_HALF_M past it (the span that one
    would get itself) goes on along the line to the first ground SEP_M over the floor that has stopped climbing
    (RIM_GRADE on), within RIM_REACH_M and the line. _underpasses opens only the carriageways whose whole tunnel is an
    underpass (a 740 m tunnel going on under a city is kept), so the span ended on the floor by the other carriageway
    and the street dived 5 m into the cut (I-395 under F Street NW, Washington). No rim that side (an underpass under
    an embankment, a hillside still climbing, the line's end), an end on the cut's wall or no kept tunnel by it: the
    end stays (every how-1 span to its rims moved 7 of the 30 drivability sites, Paris's Porte Maillot for the worse).
    And only when the span then ends on the rims: with the other end left on the floor more than RIM_FOOT_M from a
    rim of its own (no kept tunnel that side to take it there; or the floor going on, a road IN the cut) nothing
    moves (Porte Maillot's street, 33 m of the trench's floor before its span, took a deck from the floor 7 m up
    the trench's wall: 1.7-1.9 m steps on the trunk roads by it). Nor when an open road crosses or meets the street on
    the floor left before that rim (_open_road_by: a slip road inside the RIM_FOOT_M: the street is at its level there).
    A lengthened end stops RIM_CLEAR_M short of the carriageway of another line drawn on the ground that it would
    reach (ground: the lines' kinds, half widths and groups; a drawn road or railway, kinds 0 and 1, of another
    feature that is not the street itself going on past its end (_goes_on), or a kept tunnel of another feature, drawn
    on the ground as a street is; one whose ground where the line comes nearest is
    off the floor: one on the floor the span goes over; not a line by the old end already), and moves only if the
    ground there is off the floor (SIDE_M) and that carriageway's own ground is near the rim's height (RIM_NEAR_M):
    a rim that lies in the carriageway the line crosses or joins there put
    the deck's end 0.7 m high across a lane of it (the kept tunnel's own, climbing out of the cut by the rim).
    The DEM read here, once for all spans, and only in a cell with a kept tunnel."""
    rows = [(int(ln), float(s0), float(s1), int(how)) for ln, s0, s1, how in sp]
    n = int(round(RIM_REACH_M / RIM_STEP_M))
    tube = [np.asarray(every[0][every[1][t]:every[1][t + 1]], np.float64).reshape(-1, 2)
            for t in np.flatnonzero(tubes).tolist()]
    halfs = [float(every[3][t]) for t in np.flatnonzero(tubes).tolist()] if len(every) > 3 else [0.0] * len(tube)
    feat = np.asarray(every[4])[np.flatnonzero(tubes)].tolist() if len(every) > 4 else [None] * len(tube)
    if not tube:
        return rows
    jobs, xs, ys = [], [], []
    for r, (ln, s0, s1, how) in enumerate(rows):
        p = np.asarray(pts[starts[ln]:starts[ln + 1]], np.float64).reshape(-1, 2)
        if how != 1 or len(p) < 2 or not s1 > s0:
            continue
        cum = np.concatenate([[0.0], np.cumsum(dnp.hypot(*np.diff(p, axis=0).T))])
        inner = np.append(np.arange(s0, s1, RIM_STEP_M), s1)
        before = s0 - RIM_STEP_M * np.arange(1, n + 1)
        after = s1 + RIM_STEP_M * np.arange(1, n + 1)
        before, after = before[before >= 0.0], after[after <= float(cum[-1])]
        arcs = np.concatenate([inner, before, after])
        jobs.append((r, len(xs), len(inner), before, after, cum, p))
        xs.extend(dnp.interp(arcs, cum, p[:, 0]).tolist())
        ys.extend(dnp.interp(arcs, cum, p[:, 1]).tolist())
    if not jobs:
        return rows
    la, lo, _ = frame.enu_to_geodetic(np.asarray(xs, np.float64), np.asarray(ys, np.float64), 0.0)
    z = np.asarray(_dem(md).sample(np.asarray(la), np.asarray(lo), DEM_ZOOM), np.float64)
    found, sides, outs = [], {}, {}     # (row, side, the end's new arc, the line from the old end's zone to it)
    for r, at, ni, before, after, cum, p in jobs:
        zi = z[at:at + ni]
        if not np.isfinite(zi).all():
            continue
        floor, (_ln, s0, s1, _how) = float(zi.min()), rows[r]
        nb = at + ni + len(before)
        rims = []                       # per side: (on the floor, the rim's arc or None, m from the end to it)
        for end, z_end, arcs, zo in ((s0, float(zi[0]), before, z[at + ni:nb]),
                                     (s1, float(zi[-1]), after, z[nb:nb + len(after)])):
            rim = None
            for k in range(len(arcs) - 1):
                if not (np.isfinite(zo[k]) and np.isfinite(zo[k + 1])):
                    break
                if zo[k] - floor >= SEP_M and zo[k + 1] - zo[k] <= RIM_GRADE * RIM_STEP_M:
                    rim = float(arcs[k])
                    break
            rims.append((z_end - floor < SIDE_M, rim, abs(rim - end) if rim is not None else None))
        sides[r] = rims
        outs[r] = ((before, z[at + ni:nb]), (after, z[nb:nb + len(after)]), floor, cum, p,
                   (float(zi[0]), float(zi[-1])))
        for side, (low, new, _far) in enumerate(rims):
            if not low or new is None:          # (not on the floor: on the cut's wall or past it; or no rim)
                continue
            a, b = ((max(new, s0 - MIN_HALF_M), min(s0 + CLEAR_M, s1)) if side == 0
                    else (max(s1 - CLEAR_M, s0), min(new, s1 + MIN_HALF_M)))
            on = np.append(np.arange(a, b, RIM_STEP_M), b)
            found.append((r, side, new, np.stack([dnp.interp(on, cum, p[:, 0]), dnp.interp(on, cum, p[:, 1])], axis=1)))
    if found:
        moves = {}

        def others(r):                  # (the kept tunnels of other features than row r's street: (line, half width))
            me = int(ground[2][rows[r][0]]) if ground is not None else -1
            return [(t, h) for t, h, g in zip(tube, halfs, feat) if g != me]
        for (r, side, new, _on), cr in zip(found, roads._crossings_by(tube, [f[3] for f in found])):
            if cr:
                new = _short_of(pts, starts, ground, others(r), rows[r], side, new, outs[r])
                if new is not None:
                    moves.setdefault(r, {})[side] = new
        for r in sorted(moves):
            # (a street OVER the cut ends on its rims: the end that stays is off the floor or at its rim's foot. One
            # left on the floor with the floor going on is a road IN the cut, or a deck that would climb from the
            # floor to the other rim: nothing moves)
            if any(low and side not in moves[r] and (not (far is not None and far <= RIM_FOOT_M)
                                                     or _open_road_by(pts, starts, ground, rows[r], side, rim, outs[r],
                                                                      others(r)))
                   for side, (low, rim, far) in enumerate(sides[r])):
                continue
            ln, s0, s1, how = rows[r]
            rows[r] = (ln, moves[r].get(0, s0), moves[r].get(1, s1), how)
    return rows


def _within(pts, starts, q, reach):
    """(n,) bool: the lines that may come within reach m (one, or one for each) of the points or the line q: those whose
    box does, a metre more than asked, so that rounding leaves none out. A map cell in the middle of Tokyo has thousands
    of lines and a few of them near one end of a span: measuring to every one took 12 s there. Pure."""
    st = np.asarray(starts, np.int64)
    xy = np.asarray(pts, np.float64).reshape(-1, 2)[:st[-1]]
    out, some = np.zeros(len(st) - 1, bool), np.flatnonzero(np.diff(st) > 0)
    if len(some):
        r = (np.broadcast_to(np.asarray(reach, np.float64), len(out))[some] + 1.0)[:, None]
        lo, hi = np.minimum.reduceat(xy, st[some], axis=0), np.maximum.reduceat(xy, st[some], axis=0)
        out[some] = ((lo - r <= q.max(axis=0)) & (hi + r >= q.min(axis=0))).all(axis=1)
    return out


def _open_road_by(pts, starts, ground, row, side, rim, out, tube=()):
    """Whether another line drawn on the ground (_short_of's: a road or railway of another feature, not the street's own
    next way; or a kept tunnel of another feature, tube's (line, half width): its open lanes are drawn on the ground
    as a street's are) crosses the street, or ends on it (within TOUCH_M: a slip road split at the joint, whichever
    way it is
    split), between a span's end that stays on the cut's floor (side 0 its start) and its rim (an arc), where the ground
    is on the floor (under SIDE_M over it). out: _short_of's. Pure."""
    if ground is None:
        return False
    kinds, halves, groups = ground
    ln, s0, s1, _how = row
    arcs, zo = out[side]
    floor, cum, p, z_end = out[2:]
    k = int(np.flatnonzero(arcs == rim)[0]) + 1
    a, b = (rim, s0) if side == 0 else (s1, rim)
    at = np.concatenate([[a], cum[(cum > a) & (cum < b)], [b]])
    strip = np.stack([dnp.interp(at, cum, p[:, 0]), dnp.interp(at, cum, p[:, 1])], axis=1)
    own = _goes_on(pts, starts, kinds, halves, ln, side == 1)
    by = _within(pts, starts, strip, TOUCH_M)
    lines = [np.asarray(pts[starts[j]:starts[j + 1]], np.float64).reshape(-1, 2)
             for j in np.flatnonzero(np.isin(kinds, (0, 1)) & (groups != groups[ln]) & by).tolist() if j not in own]
    lines = [g for g in lines + [np.asarray(t, np.float64).reshape(-1, 2) for t, _half in tube] if len(g) >= 2]
    if not lines:
        return False
    met = [a + float(c[1]) for cr in roads._crossings_by([strip], lines) for c in cr]
    ends = np.concatenate([g[[0, -1]] for g in lines])
    v, d = strip[:-1], np.diff(strip, axis=0)
    dd = (d * d).sum(axis=1)
    w = ends[:, None, :] - v[None]
    t = np.clip((w * d[None]).sum(axis=2) / np.where(dd > 0.0, dd, 1.0), 0.0, 1.0)
    e = w - t[:, :, None] * d[None]
    far = np.sqrt((e * e).sum(axis=2))
    for i in np.flatnonzero(far.min(axis=1) < TOUCH_M).tolist():
        j = int(far[i].argmin())
        met.append(float(at[j]) + float(t[i, j]) * float(at[j + 1] - at[j]))
    xs, zs = np.r_[s0 if side == 0 else s1, arcs[:k]], np.r_[z_end[side], zo[:k]]      # (from the end to its rim)
    if side == 0:
        xs, zs = xs[::-1], zs[::-1]
    return any(float(dnp.interp(m, xs, zs)) - floor < SIDE_M for m in met)


def _goes_on(pts, starts, kinds, halves, ln, last):
    """The lines line ln goes on along past its end (last) or its start, as gradesep.rs's Lines::next takes them: the
    straightest line of its kind (a road for a road, a railway for a railway, none in a tunnel) with an end within
    TOUCH_M turning less than TURN_COS, the lowest one of equals; then the one past that, while it begins near enough
    to the joint to reach ln's end at all (its half width and RIM_CLEAR_M: a next way a few metres long). With it
    every other line leaving the joint that straight (the street splitting into a one-way pair: both arms). A cross
    street split at the joint turns: not one. Nor a line that is straighter with another line at the joint than with
    the one come from: it goes on along that one (a roundabout's ring past a stub, a main road a slip joins). Pure."""
    st = np.asarray(starts, np.int64)
    xy = np.asarray(pts, np.float64).reshape(-1, 2)
    ok = np.flatnonzero((np.diff(st) >= 2) & np.isin(kinds, (0, 1)) & ((kinds == 1) == (kinds[ln] == 1)))
    # (each line's start, then its end, in the lines' order: the end's point, and the unit way into the line from it)
    a = np.stack([st[ok], st[ok + 1] - 1], axis=1).ravel()
    b = np.stack([st[ok] + 1, st[ok + 1] - 2], axis=1).ravel()
    of, into = np.repeat(ok, 2), xy[b] - xy[a]
    into = into / np.maximum(dnp.hypot(into[:, 0], into[:, 1]), 1e-12)[:, None]
    out, cur, gone = [], int(ln), 0.0
    while True:
        e, f = (st[cur + 1] - 1, st[cur + 1] - 2) if last else (st[cur], st[cur] + 1)
        way = xy[e] - xy[f]
        way = way / max(float(dnp.hypot(way[0], way[1])), 1e-12)
        turn = into[:, 0] * way[0] + into[:, 1] * way[1]
        d = xy[a] - xy[e]
        here = (dnp.hypot(d[:, 0], d[:, 1]) < TOUCH_M) & (of != cur)        # (the other lines' ends at this joint)
        # (a line straighter with another one at the joint than with the one come from goes on along that one: a
        # roundabout's ring past a stub, the main road a slip merges into; the street's own ways so far are no such)
        rest = here & ~np.isin(of, [int(ln)] + out)
        near = [int(k) for k in np.flatnonzero(here & (turn >= TURN_COS)).tolist()
                if not any(float(into[k, 0] * into[m, 0] + into[k, 1] * into[m, 1]) < -float(turn[k]) - 1e-9
                           for m in np.flatnonzero(rest & (of != of[k])).tolist())]
        if not near:
            return out
        k = near[int(turn[near].argmax())]
        nxt = int(of[k])
        if nxt == ln or nxt in out or gone >= float(halves[nxt]) + RIM_CLEAR_M:
            return out
        out.append(nxt)
        for j in near:                  # (the other arm of a one-way pair the street splits into)
            arm = int(of[j])
            if arm != ln and arm not in out and gone < float(halves[arm]) + RIM_CLEAR_M:
                out.append(arm)
        cur, last = nxt, k % 2 == 0     # (in at its start: on past its end)
        gone += float(dnp.hypot(*np.diff(xy[st[cur]:st[cur + 1]], axis=0).T).sum())


def _short_of(pts, starts, ground, tube, row, side, new, out):
    """new (the arc a span's end, side 0 its start, would be lengthened to: _rim_to_rim) or the arc before it that is
    RIM_CLEAR_M short of the first other carriageway on the ground the line reaches (tube: the kept tunnels' (line,
    half width); the distance taken as linear between two steps); None: that arc is within a step of the old end,
    its ground is still on the floor, or that carriageway's own ground (the street's at the step nearest its line,
    out to the reach) is more than RIM_NEAR_M under the rim's or not known. Not the raw ground under the end: the end
    lies on the carriageway's graded shoulder, and a wall is 2-4 m wide in the DEM (F Street NW's end over I-395 and
    the tests' wall are one layout: 3.3-3.7 m over the floor, 3.2-3.9 m under the rim, the carriageway at the rim's
    height). out: _rim_to_rim's ((arcs, heights) outwards from each end, the floor, the line's arcs, its points,
    the ends' own heights)."""
    if ground is None:
        return new
    kinds, halves, groups = ground
    ln, s0, s1, _how = row
    arcs, zo = out[side]
    floor, cum, p = out[2:5]
    k = int(np.flatnonzero(arcs == new)[0]) + 1
    at = np.concatenate([[s0 if side == 0 else s1], arcs])          # (the old end, the steps to the rim, to the reach)
    q = np.stack([dnp.interp(at, cum, p[:, 0]), dnp.interp(at, cum, p[:, 1])], axis=1)
    own = _goes_on(pts, starts, kinds, halves, ln, side == 1)       # (the street's next ways: no carriageway it crosses)
    by = _within(pts, starts, q[:k + 1], np.asarray(halves, np.float64) + RIM_CLEAR_M)
    lines = [(np.asarray(pts[starts[j]:starts[j + 1]], np.float64).reshape(-1, 2), float(halves[j]))
             for j in np.flatnonzero(np.isin(kinds, (0, 1)) & (groups != groups[ln]) & by).tolist() if j not in own]
    best = None                         # (the first step reached, how far before it the clear arc lies: 0..1)
    for g, half in lines + list(tube):
        if len(g) < 2:
            continue
        a, d = g[:-1], np.diff(g, axis=0)
        dd = (d * d).sum(axis=1)
        w = q[:, None, :] - a[None, :, :]
        t = np.clip((w * d[None]).sum(axis=2) / np.where(dd > 0.0, dd, 1.0), 0.0, 1.0)
        e = w - t[:, :, None] * d[None]
        reach = np.sqrt((e * e).sum(axis=2)).min(axis=1)
        far = reach[:k + 1]             # (the old end and the steps to the rim: where the end may come to lie)
        near = far <= half + RIM_CLEAR_M
        if near[0] or not near.any():   # (one by the old end already runs with the span: its own other carriageway)
            continue
        if not zo[max(int(far.argmin()), 1) - 1] - floor >= SIDE_M:
            continue                    # (a line on the cut's floor: the span goes over it)
        i = int(np.flatnonzero(near)[0])
        back = (half + RIM_CLEAR_M - float(far[i])) / (float(far[i - 1]) - float(far[i]))
        if best is None or (i, -back) < (best[0], -best[1]):
            # (... and the carriageway's own ground: the street's where it comes nearest the line, past the rim too)
            best = (i, back, float(zo[max(int(reach.argmin()), 1) - 1]))
    if best is None:
        return new
    i, back, level = best
    if i < 2:
        return None
    z = float(zo[i - 1]) + back * (float(zo[i - 2]) - float(zo[i - 1]))
    if not (z - floor >= SIDE_M and float(zo[k - 1]) - level <= RIM_NEAR_M):
        return None                     # (still on the floor; or short of a carriageway lower than the rim, or unknown)
    return float(at[i]) + back * (float(at[i - 1]) - float(at[i]))


def _under_raceways(frame, lays, pts, starts, kinds):
    """(n,) bool per line: a road's tunnel (kind 3) crossing under a raceway (racedig.ON: never an underpass, whatever
    else crosses over it: dug under the track, its surface kept; GitHub #1352, Daytona's infield tunnel opened to the
    ground across the oval). The raceways by the map's own bridge / tunnel tags (roads.quick_ground_parts: their level
    ranges are this module's own). Pure."""
    out = np.zeros(len(kinds), bool)
    tun = np.flatnonzero(np.asarray(kinds) == 3)
    if not len(tun):
        return out
    races, seen = [], set()
    for f in lays:
        if "class" not in f.attrs:
            continue
        cls = f.attrs["class"]
        for i in range(len(f)):
            fid = str(f.ids[i])
            if str(cls[i]) != "raceway" or fid in seen:
                continue
            seen.add(fid)
            for ring in roads.quick_ground_parts(f, i):
                e, n, _ = frame.geodetic_to_enu(np.asarray(ring)[:, 1], np.asarray(ring)[:, 0], 0.0)
                if len(ring) >= 2:
                    races.append(np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1))
    if not races:
        return out
    lines = [np.asarray(pts[starts[t]:starts[t + 1]], np.float64).reshape(-1, 2) for t in tun.tolist()]
    for t, cr in zip(tun.tolist(), roads._crossings_by(races, lines)):
        out[t] = bool(cr)
    return out


def _dem(md):
    d = getattr(md, "dem", None)
    if d is None:
        import dem as demmod
        d = md.dem = demmod.Dem(os.path.join(md.cache_dir, "dem"), fetcher=md.fetcher)
    return d


import smoothroads     # noqa: E402  (the setting smoothRoads: wraps functions of this module while it is on)
smoothroads.attach("gradesep")
