"""Where the bridge decks are before their road tiles arrive, for the mod's deck guard (deckguard.lua; 2026-11-15).

A bridge deck is part of its road tile, and the terrain block, which arrives first, already has the gap under it (the
river, the valley, the road below). When the tile is late the car drives into the gap: the user, in a BeamMP session in
Baltimore, "I've fallen off the road many times because a small bridge didn't generate in time" (its road tiles waited
on road plans from other processes: median 6.8 s, p90 15.7 s, max 46 s, at 40-160 mph).

This lists the bridges near the car from the map cells already on disk (no download of its own, as reach.py) as a few
polylines in the anchor's world, sent as `deck_spans` {anchorId, cx, cy, r, spans, abut}: spans [[x0, y0, x1, y1, ...]],
each a chain of the map's tagged bridge pieces of drivable roads (reach.RANK's classes) joined at their shared ends;
abut its ends' flags (1: the first end, 2: the last, on the ground: no other bridge piece ends there). The mod knows
whether each place's road tile is in (roads.lua deckAt) and its block's ground under it, so it slows the car down
before a deck whose tile has not come, and only then.

Only the map's own bridge / level tags (roads.tag_level_ranges, as a stand-in block's road paint: no lidar decision
waited for); the decks the road tiles infer from the elevation (gradesep, lidar) are not listed. Nothing here changes
what a plan, block or tile builds. Deterministic: the pieces by feature id, the chains in that order, coordinates
rounded to 0.1 m.
"""
import logging
import math
import os
import time

import numpy as np

import dmath
import dnp

log = logging.getLogger("earthd.deckspans")

RADIUS_M = 1200.0       # m round the car the spans are listed for (the guard looks at most ~900 m ahead)
CELL_MARGIN_M = 400.0   # m beyond it the map cells are read (a long bridge's piece listed by a cell farther off)
MOVE_M = 150.0          # m the car moves before the list is made again ...
EVERY_S = 4.0           # ... or this long (cells read meanwhile)
RESEND_S = 20.0         # s after which the same list is sent again (the mod's level started again: it has none)
JOIN_Q = 0.05           # m: pieces' ends this near (rounded to it) are one point
MAX_PTS = 64            # points of a span at most (thinned evenly, its ends kept)
MAX_SPANS = 400         # spans in a message at most (the nearest)
MAX_CELLS = 24          # cells kept read at most
PROTO = 1               # hello.deckGuard: the mod's deck guard (deckguard.lua PROTO)
WAIT_KEYS = 8           # pose.deckWait: road geotile keys taken at most

# The bridge-ahead lane (tq304): a bridge's road tile on the car's path started before older queued tiles, so the guard
# above seldom has to wait. Scheduling only: it names the tile in pose.deckWait (the native scheduler's deck_first rank)
# when the guard waits on nothing, and moves its map cell up the plans-ahead list (warm_roads first=); no plan, tile,
# skin, block or key reads it.
# Its one rule (what the lane may start, Codex r304 P2): only a tile the native scheduler (host/trackers/roads.rs
# road_geo) starts anyway on this same pose's own rules, so naming it changes nothing but its rank: a member of THIS
# pose's car route (roads.geo_wanted on the frame, position, velocity and reach tree road_geo uses, so deck_first's
# eligibility union adds nothing), the ground not being built (eligible is then the whole wanted set), no generation
# swap or stale state at all (swap_busy: from the stale version shown through the swap's terrain staging to its commit
# or abort; deck_first's swap_required keep and a swap start's swap_required add never see a lane tile), not sent,
# building or cooling down (never the guard's immediate retry); and at most LANE_MAX of the tiles it named in flight,
# counted by the tracker's own building set until the tracker retires each job (LaneJobs), whatever the Spans snapshot
# (the cells read round the car) holds by then.
LANE_ON = os.environ.get("BNGE_BRIDGE_LANE", "1") != "0"   # kill switch: BNGE_BRIDGE_LANE=0 (read at import)
LANE_S = 30.0           # s ahead at most: the bridge step's own time to reach along the predicted path (roads.LEAD_S:
                        # the tracker's route reaches as far); 805 m at 60 mph, 1341 m at 100; at 200 mph (2682 m) only
                        # as far as the cells read (RADIUS_M + CELL_MARGIN_M, ~18 s)
LANE_MAX = 2            # of roads.BUILD_PER_POSE's 4 build slots, bridge tiles take at most this many by the lane
LANE_MIN_V = 8.0        # m/s: slower, nothing (the guard alone)
LANE_STEP_M = 16.0      # m: a bridge piece cut into steps this long, each step listed by the tile its middle is in
PATH_TOL_M = 20.0       # m: a bridge step this near the car's predicted path ...
PATH_ALIGN = 0.7        # ... and along it (|cos| >= this): the car drives ON it, not under it (an overpass)
LANE_TESTS = 12        # unsent bridge tiles path-tested a pose at most, nearest first (~0.12 ms each on the event loop;
                        # a city's overpass tiles otherwise cost ~7 ms a pose; a farther one is tested once nearer ones are sent)


def wait_keys(v):
    """The road geotiles (gx, gy) the mod's deck guard waits on (pose.deckWait: their keys 'g<z>_<x>_<y>', the
    geotiles' zoom only; anything else left out): built first (roads.GeoTracker deck_first)."""
    import geotiles
    if isinstance(v, dict):         # (an empty Lua table may encode as {})
        v = list(v.values())
    out = set()
    if not isinstance(v, list):
        return out
    for k in v[:WAIT_KEYS]:
        got = geotiles.parse(k) if isinstance(k, str) else None
        if got is not None and got[0] == geotiles.Z:
            out.add((got[1], got[2]))
    return out


def drivable(feats):
    """(n,) bool: the features a car drives on (reach.RANK's classes, subtype road)."""
    import reach
    n = len(feats)
    cls = feats.attrs.get("class")
    if cls is None:
        return np.zeros(n, bool)
    ok = np.fromiter((str(c) in reach.RANK for c in cls.tolist()), bool, n)
    sub = feats.attrs.get("subtype")
    if sub is not None:
        ok &= np.asarray(sub) == "road"
    return ok


def cell_pieces(feats, frame):
    """[(fid, (k, 2) xy in frame's world)] of the tagged bridge pieces of a cell's drivable roads, in feature order."""
    import geotiles
    import mapgeom
    import roads
    out = []
    if feats is None or len(feats) == 0:
        return out
    ok = drivable(feats)
    ranges = roads._tag_ranges_list(feats)
    for i in np.flatnonzero(ok).tolist():
        if feats.kind[i] != mapgeom.LINE:
            continue
        floor = roads.part_floor(feats, i, ranges[i])       # (a share of a long road is metres: its short bridge is a deck)
        pieces = [(a, b) for a, b, k in ranges[i] if k == "bridge" and b - a > floor]
        if not pieces:
            continue
        fid = str(feats.ids[i])
        rings = [ring for part in feats.parts(i) for ring in part if len(ring) >= 2]
        for r in roads.sub_polylines(rings, pieces):
            if len(r) < 2:
                continue
            r = np.asarray(r, np.float64)
            x, y, _ = geotiles.geodetic_to_world(frame, r[:, 1], r[:, 0])
            out.append((fid, np.stack([np.asarray(x, np.float64), np.asarray(y, np.float64)], 1)))
    return out


def _end(xy, i):
    p = xy[i]
    return (int(round(float(p[0]) / JOIN_Q)), int(round(float(p[1]) / JOIN_Q)))


def chains(pieces):
    """[(xy (k, 2), abut bits)] of pieces [(fid, xy)] joined end to end where exactly two pieces' ends meet (a long
    bridge mapped as several segments: one span from abutment to abutment). abut bit 1: the first end is no other
    piece's end (the ground), bit 2: the last. Pure; the same pieces in the same order give the same chains."""
    ends = {}
    for k, (_fid, xy) in enumerate(pieces):
        for side, i in ((0, 0), (1, len(xy) - 1)):
            ends.setdefault(_end(xy, i), []).append((k, side))
    used = [False] * len(pieces)

    def other(node, k):
        at = ends.get(node, ())
        if len(at) != 2:
            return None
        a, b = at
        nxt = b if a[0] == k else a
        return None if nxt[0] == k or used[nxt[0]] else nxt

    out = []
    for k0, (_fid, xy0) in enumerate(pieces):
        if used[k0]:
            continue
        used[k0] = True
        pts = [p for p in np.asarray(xy0, np.float64)]
        # forwards from the last end, then backwards from the first
        for forward in (True, False):
            k = k0
            while True:
                node = _end(np.asarray(pts), len(pts) - 1 if forward else 0)
                nxt = other(node, k)
                if nxt is None:
                    break
                k, side = nxt
                used[k] = True
                xy = np.asarray(pieces[k][1], np.float64)
                seq = list(xy) if side == 0 else list(xy[::-1])     # (from the shared end on)
                if forward:
                    pts.extend(seq[1:])
                else:
                    pts[:0] = seq[::-1][:-1]
        arr = np.asarray(pts, np.float64)
        bits = (1 if len(ends.get(_end(arr, 0), ())) == 1 else 0) | (2 if len(ends.get(_end(arr, len(arr) - 1), ()))
                                                                          == 1 else 0)
        out.append((arr, bits))
    return out


def thin(xy, n=MAX_PTS):
    """xy with at most n points: evenly picked, both ends kept."""
    if len(xy) <= n:
        return xy
    idx = np.unique(np.round(np.linspace(0, len(xy) - 1, n)).astype(np.int64))
    return xy[idx]


def line_dist(xy, x, y):
    """m from (x, y) to the polyline xy (k >= 2, 2)."""
    a, b = xy[:-1], xy[1:]
    ab = b - a
    L2 = np.maximum((ab * ab).sum(1), 1e-12)
    t = np.clip(((x - a[:, 0]) * ab[:, 0] + (y - a[:, 1]) * ab[:, 1]) / L2, 0.0, 1.0)
    return float(np.min(dnp.hypot(a[:, 0] + t * ab[:, 0] - x, a[:, 1] + t * ab[:, 1] - y)))


def message(aid, x, y, pieces, radius=RADIUS_M):
    """The deck_spans message for the car at (x, y) of anchor aid from the pieces [(fid, xy)] round it: the chains
    that come within radius, nearest first (MAX_SPANS of them), coordinates rounded to 0.1 m."""
    seen, uniq = set(), []
    for fid, xy in sorted(pieces, key=lambda p: (p[0], float(p[1][0][0]), float(p[1][0][1]))):
        key = (fid, tuple(np.round(xy[0], 2)), tuple(np.round(xy[-1], 2)), len(xy))
        if key in seen:                 # (a feature listed by several cells: once)
            continue
        seen.add(key)
        uniq.append((fid, xy))
    near = []
    for xy, bits in chains(uniq):
        d = line_dist(xy, x, y)
        if d <= radius:
            near.append((d, len(near), xy, bits))
    near.sort(key=lambda t: (t[0], t[1]))
    spans, abut = [], []
    for _d, _k, xy, bits in near[:MAX_SPANS]:
        xy = thin(xy)
        spans.append([round(float(v), 1) for v in xy.reshape(-1)])
        abut.append(int(bits))
    return {"type": "deck_spans", "anchorId": int(aid), "cx": round(float(x), 1), "cy": round(float(y), 1),
            "r": float(radius), "spans": spans, "abut": abut}


def bridge_tiles(frame, pieces):
    """{(gx, gy): (n, 4) steps x0, y0, x1, y1} of the pieces [(fid, xy)] (frame's world), cut into LANE_STEP_M steps,
    each listed by the road geotile (geotiles.Z) its middle is in. Pure."""
    import geotiles
    segs = []
    for _fid, xy in pieces:
        xy = np.asarray(xy, np.float64)
        for i in range(len(xy) - 1):
            a, b = xy[i], xy[i + 1]
            n = max(1, int(math.ceil(dmath.hypot(float(b[0] - a[0]), float(b[1] - a[1])) / LANE_STEP_M)))
            t = np.arange(n + 1, dtype=np.float64) / n
            p = a[None, :] + t[:, None] * (b - a)[None, :]
            segs.append(np.concatenate([p[:-1], p[1:]], 1))
    if not segs:
        return {}
    segs = np.concatenate(segs, 0)
    mid = np.zeros((len(segs), 3))
    mid[:, 0] = (segs[:, 0] + segs[:, 2]) * 0.5
    mid[:, 1] = (segs[:, 1] + segs[:, 3]) * 0.5
    lla = geotiles.world_to_geodetic(frame, mid)
    gx, gy = geotiles.tile_of(np.asarray(lla[0], np.float64), np.asarray(lla[1], np.float64))
    out = {}
    for k in sorted(set(zip(np.asarray(gx).tolist(), np.asarray(gy).tolist()))):
        m = (np.asarray(gx) == k[0]) & (np.asarray(gy) == k[1])
        out[(int(k[0]), int(k[1]))] = segs[m]
    return out


def _on_path(segs, path):
    """Whether a step of segs (n, 4) lies within PATH_TOL_M of the polyline path (k >= 2, 3: x, y, s to reach), runs
    along it (|cos| >= PATH_ALIGN against its nearest leg) and is reached within LANE_S (the time at its foot on that
    leg, linear between the leg's ends): the bridge's own time to reach, not its tile's (a long tile met early can hold
    a bridge farther on, Codex r304 P3)."""
    a, b = path[:-1, :2], path[1:, :2]
    ea, eb = path[:-1, 2], path[1:, 2]
    ab = b - a
    L = dnp.hypot(ab[:, 0], ab[:, 1])
    ok = L > 1e-6
    if not ok.any():
        return False
    a, ab, L, ea, eb = a[ok], ab[ok], L[ok], ea[ok], eb[ok]
    # (only the legs whose box comes within PATH_TOL_M of the steps' box: a few of the path's ~100-160)
    lo = np.minimum(segs[:, 0:2].min(0), segs[:, 2:4].min(0)) - PATH_TOL_M
    hi = np.maximum(segs[:, 0:2].max(0), segs[:, 2:4].max(0)) + PATH_TOL_M
    e = a + ab
    ok = (np.maximum(a[:, 0], e[:, 0]) >= lo[0]) & (np.minimum(a[:, 0], e[:, 0]) <= hi[0]) & \
        (np.maximum(a[:, 1], e[:, 1]) >= lo[1]) & (np.minimum(a[:, 1], e[:, 1]) <= hi[1])
    if not ok.any():
        return False
    a, ab, L, ea, eb = a[ok], ab[ok], L[ok], ea[ok], eb[ok]
    mx = (segs[:, 0] + segs[:, 2]) * 0.5
    my = (segs[:, 1] + segs[:, 3]) * 0.5
    t = np.clip(((mx[:, None] - a[None, :, 0]) * ab[None, :, 0] + (my[:, None] - a[None, :, 1]) * ab[None, :, 1])
                / (L * L)[None, :], 0.0, 1.0)
    d = dnp.hypot(a[None, :, 0] + t * ab[None, :, 0] - mx[:, None], a[None, :, 1] + t * ab[None, :, 1] - my[:, None])
    j = np.argmin(d, 1)                         # each step's nearest path leg
    n = np.arange(len(segs))
    near = d[n, j] <= PATH_TOL_M
    if not near.any():
        return False
    sx, sy = segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1]
    sl = np.maximum(dnp.hypot(sx, sy), 1e-9)
    cos = np.abs((sx * ab[j, 0] + sy * ab[j, 1]) / (sl * L[j]))
    eta = ea[j] + t[n, j] * (eb[j] - ea[j])
    return bool((near & (cos >= PATH_ALIGN) & (eta <= LANE_S)).any())


def lane_path(tree, x, y, vx, vy, reach_m):
    """The car's predicted path (k, 3: x, y, s to reach): the reach tree's most probable path (it prefers the GPS
    route; its own ETAs, from where the car was) when it has one, else straight on along the heading for reach_m (the
    ETA at the car's speed)."""
    v = dmath.hypot(vx, vy)
    if tree is not None:
        try:
            m = getattr(tree, "mpp", None)
            m = np.asarray(tree.mpp_xy() if m is None else m, np.float64)
            if m.ndim == 2 and len(m) >= 2 and m.shape[1] >= 2:
                if m.shape[1] >= 3:
                    return np.ascontiguousarray(m[:, :3])
                if v > 0.0:             # (a line without times: its length at the car's speed)
                    arc = np.concatenate([[0.0], np.cumsum(dnp.hypot(*(m[1:, :2] - m[:-1, :2]).T))])
                    return np.column_stack([m[:, :2], arc / v])
        except Exception:               # (an odd tree: the heading line)
            pass
    if v <= 0.0:
        return np.zeros((0, 3))
    return np.array([[x, y, 0.0], [x + vx / v * reach_m, y + vy / v * reach_m, reach_m / v]], np.float64)


def swap_busy(tr, anchor=None, conn=None):
    """Any generation swap / stale-version state on the road tracker tr, the anchor or the connection (earthd
    Connection.stale_run / stale_swap, roads.GeoTracker.swap_begin .. swap_end): the bridge lane is off while it is
    true. The one definition (Codex r304b P2: stale_swap sets anchor.swap_gate and awaits the replacement terrain
    builds before tr.swap is set, swap_required is filled or terrain_wait counts the block requests held at the gate;
    a lane start then took the last road slot and the swap waited on it). The union of:
      anchor.stale       an older version shown (Server.stale_probe), its swap pending or given up
      anchor.swap_gate   stale_swap running, from before its terrain builds to its commit or abort
      anchor.stale_fresh a block being built as this version's inside the gate
      anchor.stale_fut   the probe (Connection._prepare_anchor: a teleport's or a join's first block) still out, its
                         verdict not in (stale_closed false): the verdict may yet set anchor.stale (Codex r304c P3: a
                         provisional first block commits the anchor and clears teleport_pending before it); over once
                         stale_closed (the verdict, or stale_of gave up waiting) or the future is done (cancelled)
      conn.swap_token    stale_swap between its barrier ('swap_begin') and its end
      tr.swap / swap_required / swap_sealed / swap_error
                         the tracker's swap (swap_begin .. swap_end)
    Not in it, by review (tests/test_bridgelane304 SwapInventoryTest lists every write site): tr.redo (Codex r304c P2:
    GeoTracker._built adds a short content / exact build's tile to it in ordinary driving, so one unrelated short
    result turned the lane off; every swap-owned write of it, redo_all and the again() / start / _built writes guarded
    by tr.swap or swap_held, happens while tr.swap is set, and swap_end(False) clears it), anchor.stale_held /
    stale_why / stale_terminal / stale_missing (history, never reset after a commit: anchor.stale covers them while
    they matter), conn.swap_done (never reset: swap_token covers the same window), tr.swap_epoch (a counter) and the
    tracker's other swap_* tables (filled only while tr.swap is set)."""
    if anchor is not None:
        if getattr(anchor, "stale", None) or getattr(anchor, "swap_gate", None) is not None \
                or getattr(anchor, "stale_fresh", None):
            return True
        probe = getattr(anchor, "stale_fut", None)
        if probe is not None and not getattr(anchor, "stale_closed", False) and not probe.done():
            return True
    if conn is not None and getattr(conn, "swap_token", None) is not None:
        return True
    return tr is not None and bool(getattr(tr, "swap", None) is not None or getattr(tr, "swap_required", None)
                                   or getattr(tr, "swap_sealed", False) or getattr(tr, "swap_error", None) is not None)


class LaneJobs:
    """The lane's tiles in flight (event loop only, one per connection): the keys it named in a pose's deckWait, each
    held while the road tracker's building set has it, i.e. until the tracker retires that job (its build ended,
    failed or was dropped, or the anchor changed), whatever the Spans snapshot holds by then: a long build whose map
    cell left the cells read still counts (Codex r304 P2). A named key the tracker did not start that pose (its slots
    full) is not building at the next pose and leaves; one the scheduler starts later on its own rank is not the lane's.
    Only counted, never iterated for an order."""

    def __init__(self):
        self.aid, self.keys = None, set()

    def inflight(self, tr):
        """How many named keys still build (retiring the rest first)."""
        aid = getattr(tr, "aid", None)
        if aid != self.aid:
            self.aid, self.keys = aid, set()
        building = getattr(tr, "building", None) or ()
        self.keys = {k for k in self.keys if k in building}
        return len(self.keys)

    def named(self, key):
        self.keys.add(key)


def lane_pick(tr, aid, x, y, vx, vy, lane, path, car, guard, ground_busy, now, inflight=0, anchor=None, conn=None):
    """(the road geotile to start first or None, [the first LANE_MAX unsent bridge tiles on the path]). Pure: reads
    the road tracker tr (aid, sent, building, retry), swap_busy(tr, anchor, conn) (the anchor aid and the connection;
    every swap / stale state: nothing while it is true), the Spans snapshot lane (aid, x, y, {key: steps}),
    car: THIS pose's car route {key: m} as road_geo makes it (roads.geo_wanted; or a callable giving it, asked only
    past the cheap gates), and inflight: LaneJobs.inflight. A tile qualifies when this pose's route has it within
    LANE_S of driving and a bridge step of it lies on the predicted path (PATH_TOL_M, PATH_ALIGN), not behind the car,
    reached within LANE_S; nearest by route first (ties by key). Nothing while the guard waits on a tile, the ground is
    built, a generation swap runs, the switch is off, slower than LANE_MIN_V, or the snapshot / tracker is of another
    anchor or place. The tile to start: the first of them not sent, not building, not cooling down after a failure,
    while fewer than LANE_MAX of the lane's own starts are in flight (the module's rule above)."""
    if not LANE_ON or guard or ground_busy or lane is None:
        return None, []
    laid, lx, ly, bridges = lane
    if laid != aid or not bridges or getattr(tr, "aid", None) != aid:
        return None, []
    if swap_busy(tr, anchor, conn):
        return None, []             # (a swap waits for every start and for its terrain: swap_busy)
    v = dmath.hypot(vx, vy)
    if v < LANE_MIN_V or dmath.hypot(x - lx, y - ly) > RADIUS_M:
        return None, []
    path = np.asarray(path, np.float64)
    if path.ndim != 2 or len(path) < 2 or path.shape[1] < 3:
        return None, []
    if callable(car):
        car = car()
    if not car:
        return None, []
    reach_m = LANE_S * v
    sent, building = getattr(tr, "sent", ()), getattr(tr, "building", ())
    retry = getattr(tr, "retry", None) or {}
    capped = inflight >= LANE_MAX
    order = sorted((float(d), k) for k, d in ((k, car.get(k)) for k in bridges)
                   if d is not None and float(d) <= reach_m and k not in sent)
    plan, promote = [], None
    for _d, k in order[:LANE_TESTS]:    # (nearest first; the path test only until both answers are known)
        if len(plan) >= LANE_MAX and (promote is not None or capped):
            break
        segs = bridges[k]
        ahead = ((segs[:, 0] - x) * vx + (segs[:, 1] - y) * vy >= 0.0) | \
            ((segs[:, 2] - x) * vx + (segs[:, 3] - y) * vy >= 0.0)
        if not (ahead.any() and _on_path(segs[ahead], path)):
            continue
        if len(plan) < LANE_MAX:
            plan.append(k)
        # (cooling down after a failure: never the guard's one immediate retry, roads.GeoTracker.on_pose)
        if promote is None and not capped and k not in building and retry.get(k, 0.0) <= now:
            promote = k
    return promote, plan


class Spans:
    """Per connection: the bridge pieces of the map cells round the car (read once a cell, kept per anchor) and when
    the list was last made. due() on the event loop, make() in a worker thread (one at a time). lane: the bridge-ahead
    lane's snapshot (aid, x, y, {road geotile: bridge steps}) of the last make, replaced whole (never changed in place:
    the event loop reads it while the thread makes the next), or None."""

    def __init__(self, mapdata):
        self.md = mapdata
        self.aid = None
        self.cells = {}         # str(cell key) -> its pieces in the anchor's world
        self.tiles = {}         # str(cell key) -> bridge_tiles of its pieces (LANE_ON only)
        self.lane = None
        self.last = None        # (aid, x, y, monotonic) of the last list made
        self.sent = None        # (aid, cx, cy, spans, abut, monotonic) last sent
        self.busy = False
        self.stats = {"made": 0, "sent": 0, "cells": 0, "ms": 0.0}

    def due(self, aid, x, y, now=None):
        if self.busy or self.md is None:
            return False
        now = time.monotonic() if now is None else now
        last = self.last
        return last is None or last[0] != aid or math.hypot(x - last[1], y - last[2]) >= MOVE_M \
            or now - last[3] >= EVERY_S

    def keys_near(self, frame, x, y, r):
        import geotiles
        import mapcells
        lla = geotiles.world_to_geodetic(frame, np.array([[float(x), float(y), 0.0]]))
        la, lo = float(lla[0][0]), float(lla[1][0])
        dla = r / 111320.0
        dlo = r / (111320.0 * max(0.05, dmath.cos(math.radians(la))))
        return sorted(mapcells.cells_for_bbox(la - dla, lo - dlo, la + dla, lo + dlo), key=str)

    def make(self, aid, frame, x, y):
        """The message for the car at (x, y) of anchor aid (a worker thread), or None: nothing new to send (the same
        spans round the same place)."""
        t0 = time.perf_counter()
        self.last = (aid, x, y, time.monotonic())
        if aid != self.aid:
            self.aid, self.cells, self.tiles, self.lane = aid, {}, {}, None
        keys = self.keys_near(frame, x, y, RADIUS_M + CELL_MARGIN_M)
        want = {str(k) for k in keys}
        for sk in [sk for sk in self.cells if sk not in want]:
            del self.cells[sk]
            self.tiles.pop(sk, None)
        for k in keys:
            sk = str(k)
            if sk in self.cells or len(self.cells) >= MAX_CELLS:
                continue
            try:
                if not self.md.has(k, "roads"):
                    continue            # (not on disk yet: the next list reads it)
                feats = self.md.layer_unkept(k, "roads", kind="background")
                self.cells[sk] = cell_pieces(feats, frame)
                self.stats["cells"] += 1
            except Exception as e:      # (a cell that cannot be read: no spans from it)
                log.debug("deck spans: cell %s: %s: %s", sk, type(e).__name__, e)
        pieces = [p for sk in sorted(self.cells) for p in self.cells[sk]]
        if LANE_ON:
            self.lane = self._lane(aid, frame, x, y)
        msg = message(aid, x, y, pieces)
        self.stats["made"] += 1
        self.stats["ms"] += (time.perf_counter() - t0) * 1000.0
        s = self.sent
        now = time.monotonic()
        if s is not None and s[0] == aid and s[3] == msg["spans"] and s[4] == msg["abut"] \
                and math.hypot(s[1] - msg["cx"], s[2] - msg["cy"]) < MOVE_M and now - s[5] < RESEND_S:
            return None
        self.sent = (aid, msg["cx"], msg["cy"], msg["spans"], msg["abut"], now)
        self.stats["sent"] += 1
        return msg

    def _lane(self, aid, frame, x, y):
        """The lane's snapshot of the cells read (each cell's bridge tiles made once, as its pieces)."""
        merged = {}
        for sk in sorted(self.cells):
            got = self.tiles.get(sk)
            if got is None:
                try:
                    got = bridge_tiles(frame, self.cells[sk])
                except Exception as e:  # (no lane from that cell)
                    log.debug("bridge lane: cell %s: %s: %s", sk, type(e).__name__, e)
                    got = {}
                self.tiles[sk] = got
            for k, segs in got.items():
                merged.setdefault(k, []).append(segs)
        return (aid, float(x), float(y), {k: np.concatenate(v, 0) for k, v in merged.items()})
