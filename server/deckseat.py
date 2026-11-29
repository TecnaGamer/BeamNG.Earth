"""(666) The abutment's seat: the deck ends' hand-over decides where the ground under a deck's first squares is raised
to its drawn top (native/roadsys handover.rs seat_plan, the zone's own classification on the unseated lattice), and
every reader of the physics ground applies that one plan.

One plan per hand-over end, made on the end's own canonical box (roadsys ends' boxes, snapped to the lattice) from the
drawn deck's tops of the road tiles (geotiles) under it, the very deck_faces call each road tile makes (same frame,
box, cells, bridges view, country: road_tile_inputs, every input explicit, so the workers and the server pass their
own state into the same function), and the unseated lattice there quantised as the terrain is. The terrain block
applies it in a final pass over its lattice after every call is in (Seat.apply_grid, in node order); the other readers
(the road tiles' and skins' ground) add its raise point by point on the terrain's own triangulation (Seat.raise_at);
the zone decides by the plan's own tops (roadsys_handover_zone tops=). A call that fails or does not finish in WAIT_S:
no seat for that end (logged, counted). The drawn tops' calls run on this module's own small pool (never the asyncio
loop), started as soon as a block's hand-over ends are known (Seat.prefetch), cached per process by the road tile's
inputs (roadsys.deck_faces cache_key), so a road tile built in the same process reuses its result."""
import concurrent.futures
import logging
import os
import threading
import time

import numpy as np

log = logging.getLogger("deckseat")

ON = os.environ.get("BNE_DECK_SEAT", "on") != "off"      # (the seat at all: off, none anywhere)
WAIT_S = float(os.environ.get("BNE_SEAT_WAIT_S", "30"))     # s a plan waits for its road tiles' drawn tops
THREADS = 2                 # the drawn tops' calls at once per process
PLANS_MAX = 256             # plans kept per process
STATS = {"tops": 0, "tops_cpu_s": 0.0, "tops_failed": 0, "plans": 0, "plans_failed": 0, "timeouts": 0, "nodes": 0}

_lock = threading.Lock()
_pool = None
_tops = {}                  # tops key -> Future of roadsys.deck_tops' result
_plans = {}                 # (frame key, box) -> {(i, j): (target u, unseated u)}, {(i, j): top} or None (no seat)


def tile_elev(frame, sample, zoom, g, ground):
    """A road tile's physics ground (lifted under roads: grading.ROAD_LIFT), as its build has it: ground(frame, la,
    lo, the DEM at zoom, g) graded by g. sample: the DEM's sample(la, lo, zoom); ground: blockworker.ground."""
    import grading

    def elev(la, lo):
        z = ground(frame, la, lo, sample(la, lo, zoom), g)
        return g.apply(la, lo, z, grading.ROAD_LIFT) if g is not None else z
    elev.tag = ("tile", int(zoom), id(g))
    return elev


def road_tile_inputs(gx, gy, mapdata, sample, grader_for, view_for, ground, cells_m=None):
    """(tile, bridges, cells, cell keys) of geotile (gx, gy)'s road build, as it hands deck_faces its decks: the tile's
    frame and box (geotiles.geobox), its grader (grader_for(frame)), its ground (tile_elev at the tile's DEM zoom),
    its bridges view (view_for(frame, elev): the process's bridge chains in the tile's frame), its map cells
    (roads.cells_of_tile, cells_m round it: roads.OVERLAP). Every input explicit: the worker and the server pass their
    own state."""
    import dem as demmod
    import geotiles
    import mapcells
    import roads
    tile = geotiles.geobox(gx, gy)
    zoom = demmod.zoom_for(geotiles.centre(gx, gy)[0], 1.25, demmod.FINE_ZOOM)
    g = grader_for(tile.frame)
    elev = tile_elev(tile.frame, sample, zoom, g, ground)
    bridges = view_for(tile.frame, elev)
    keys = roads.cells_of_tile(tile.frame, tile, None, roads.OVERLAP if cells_m is None else cells_m)
    cells = [cd.layers.get("roads") for cd in mapcells.load_cells(mapdata, keys, ("roads",))]
    return tile, bridges, cells, keys


def tops_key(gx, gy, country, cells_m=None):
    """The road tile's deck_faces cache key (roadsys.deck_faces cache_key): its geotile, country and cells' reach."""
    return ("deckseat", int(gx), int(gy), country, cells_m)


def _pool_get():
    global _pool
    with _lock:
        if _pool is None:
            _pool = concurrent.futures.ThreadPoolExecutor(max_workers=THREADS, thread_name_prefix="deckseat")
        return _pool


def tops_future(gx, gy, country, inputs):
    """The Future of geotile (gx, gy)'s drawn deck tops (roadsys.deck_tops: ("ok", xyz, tris) in the tile's frame,
    ("none",) no deck there, ("short",) a read short): its deck_faces call started once per process. inputs():
    road_tile_inputs' (tile, bridges, cells, keys)."""
    key = tops_key(gx, gy, country)
    with _lock:
        f = _tops.get(key)
        if f is not None:
            return f
    if os.environ.get("BNE_SEAT_NOTOPS"):          # (diagnosis only: no deck_faces call at all)
        f = concurrent.futures.Future()
        f.set_result(("short",))
        return f

    def run():
        import roadsys
        t0 = time.thread_time()
        try:
            tile, bridges, cells, _keys = inputs()
            got = roadsys.deck_tops(tile.frame, roads_box(tile), bridges, cells, country, key)
        except Exception as ex:
            log.warning("deck seat: tops of %s, %s: %s: %s", gx, gy, type(ex).__name__, ex)
            got = ("short",)
        with _lock:
            STATS["tops"] += 1
            STATS["tops_cpu_s"] += time.thread_time() - t0
            STATS["tops_failed"] += got[0] == "short"
        return got
    f = _pool_get().submit(run)
    with _lock:
        _tops.setdefault(key, f)
        while len(_tops) > 512:
            _tops.pop(next(iter(_tops)))
        return _tops[key]


def roads_box(tile):
    """The road tile's box as its build hands deck_faces it (roads.tile_bbox's x0, y0, x1, y1)."""
    import roads
    x0, y0, x1, y1 = roads.tile_bbox(tile, None)
    return (x0, y0, x1, y1)


def tiles_of_box(frame, box):
    """The geotiles (gx, gy) under the frame box, sorted."""
    import geotiles
    x0, y0, x1, y1 = box
    la, lo, _u = frame.enu_to_geodetic(np.array([x0, x1, x0, x1]), np.array([y0, y0, y1, y1]), np.zeros(4))
    ts = [geotiles.tile_of(float(a), float(b)) for a, b in zip(np.ravel(la), np.ravel(lo))]
    gxs, gys = [int(t[0]) for t in ts], [int(t[1]) for t in ts]
    return [(gx, gy) for gx in range(min(gxs), max(gxs) + 1) for gy in range(min(gys), max(gys) + 1)]


class Seat:
    """One frame's seat: frame, cell_fn (the map's roads layer), pre(la, lo) the ground before the road system's cut,
    unseated(la, lo) the drawn ground without the seat (drop and ceilings), q the terrain's height quantum, tops_for(gx,
    gy) the Future of a road tile's drawn tops (tops_future with the process's own inputs)."""

    def __init__(self, frame, cell_fn, pre, unseated, q, tops_for):
        import heightmap
        import roadsys
        self.frame, self.cell_fn, self.pre, self.unseated, self.q, self.tops_for = frame, cell_fn, pre, unseated, q, tops_for
        self.s = float(heightmap.SQUARE)
        self.fk = roadsys._frame_key(frame)

    def _end_boxes(self, box):
        """The canonical boxes of the hand-over ends round the frame box (their own, snapped out to the lattice)."""
        import roadsys
        ends = roadsys.ends_for_box(self.frame, self.cell_fn, box)
        if ends is None or not ends.count():
            return []
        s = self.s
        out = set()
        for b in ends.boxes(2.0 * s):
            if b[2] < box[0] or b[0] > box[2] or b[3] < box[1] or b[1] > box[3]:
                continue
            out.add((float(np.floor(b[0] / s) * s), float(np.floor(b[1] / s) * s),
                     float(np.ceil(b[2] / s) * s), float(np.ceil(b[3] / s) * s)))
        return sorted(out)

    def prefetch(self, box):
        """Start the drawn tops' calls of every road tile under the hand-over ends round the box (no wait)."""
        try:
            for b in self._end_boxes(box):
                for gx, gy in tiles_of_box(self.frame, b):
                    self.tops_for(gx, gy)
        except Exception as ex:
            log.warning("deck seat: prefetch: %s: %s", type(ex).__name__, ex)

    def _plan(self, b, deadline):
        key = (self.fk, b)
        with _lock:
            if key in _plans:
                return _plans[key]
        plan = None
        try:
            plan = self._make(b, deadline)
        except Exception as ex:
            log.warning("deck seat: plan %s: %s: %s", b, type(ex).__name__, ex)
        with _lock:
            STATS["plans"] += 1
            STATS["plans_failed"] += plan is None
            STATS["nodes"] += 0 if plan is None else len(plan[0])
            _plans[key] = plan
            while len(_plans) > PLANS_MAX:
                _plans.pop(next(iter(_plans)))
        return plan

    def _make(self, b, deadline):
        import fast
        import geotiles
        import heightmap
        import roadsys
        ends = roadsys.ends_for_box(self.frame, self.cell_fn, b)
        if ends is None or not ends.count():
            return {}, {}
        s, q = self.s, self.q
        i0, j0 = int(np.floor(b[0] / s)), int(np.floor(b[1] / s))
        nx, ny = int(np.floor(b[2] / s)) - i0 + 2, int(np.floor(b[3] / s)) - j0 + 2
        xs, ys = heightmap.lattice_coords(i0, nx), heightmap.lattice_coords(j0, ny)
        keep = {}
        el, u = heightmap.surface(self.frame, self.unseated, xs, ys, keep)
        u = np.asarray(u, np.float64)
        zq = np.rint(u * (1.0 / q)) * q
        dg = np.asarray(self.pre(np.asarray(keep["lat"], np.float64), np.asarray(keep["lon"], np.float64)),
                        np.float64).reshape(u.shape) - np.asarray(el, np.float64).reshape(u.shape)
        P, T = [], []
        nv = 0
        for gx, gy in tiles_of_box(self.frame, b):
            f = self.tops_for(gx, gy)
            try:
                got = f.result(timeout=max(0.0, deadline - time.monotonic()))
            except concurrent.futures.TimeoutError:
                with _lock:
                    STATS["timeouts"] += 1
                log.warning("deck seat: tops of %s, %s not in after %.0f s: no seat round %s", gx, gy, WAIT_S, b)
                return None
            if got[0] == "short":
                log.info("deck seat: tops of %s, %s short: no seat round %s", gx, gy, b)
                return None
            if got[0] != "ok":
                continue
            xyz, tris = np.asarray(got[1], np.float64), np.asarray(got[2], np.int64)
            if not len(tris):
                continue
            tf = geotiles.geobox(gx, gy).frame
            la, lo, h = tf.enu_to_geodetic(xyz[:, 0], xyz[:, 1], xyz[:, 2])
            x, y, z = self.frame.geodetic_to_enu(la, lo, h)
            P.append(np.column_stack((np.ravel(x), np.ravel(y), np.ravel(z))))
            T.append(tris + nv)
            nv += len(xyz)
        if not P:
            return {}, {}
        P, T = np.ascontiguousarray(np.vstack(P)), np.ascontiguousarray(np.vstack(T))
        M = np.zeros(len(T), np.int64)
        plan, tops = fast._ef.roadsys_seat_plan(ends, P, T, M, 0, i0, j0, s, np.ascontiguousarray(zq),
                                                 np.ascontiguousarray(dg))
        nodes = {(int(i), int(j)): (float(t), float(u[j - j0, i - i0])) for i, j, t in plan}
        return nodes, {(int(i), int(j)): float(t) for i, j, t in tops}

    def plans(self, box):
        """The plans of the hand-over ends round the box, in their boxes' order ([] none; a failed one left out)."""
        deadline = time.monotonic() + WAIT_S
        out = []
        for b in self._end_boxes(box):
            p = self._plan(b, deadline)
            if p is not None:
                out.append(p)
        return out

    def raises(self, box):
        """{(i, j): raise m} of the lattice nodes round the box the seat raises (the highest where plans meet)."""
        r = {}
        for nodes, _tops in self.plans(box):
            for k, (t, uu) in nodes.items():
                d = t - uu
                if d > 0.0 and d > r.get(k, 0.0):
                    r[k] = d
        return r

    def tops(self, box):
        """[(i, j, top or NaN)] of the plans round the box (the zone's tops=), in node order."""
        t = {}
        for _nodes, tops in self.plans(box):
            for k, v in tops.items():
                t.setdefault(k, v)
        return [(i, j, t[(i, j)]) for i, j in sorted(t)]

    def apply_grid(self, u, i0, j0, box):
        """The terrain's final pass: u ([j, i] from lattice node (i0, j0)) raised at every planned node in it."""
        r = self.raises(box)
        ny, nx = u.shape
        for (i, j) in sorted(r):
            a, b = i - i0, j - j0
            if 0 <= a < nx and 0 <= b < ny:
                u[b, a] += r[(i, j)]
        return u

    def raise_at(self, e, n):
        """The raise at the frame points (e, n), interpolated on the terrain's own triangles (its diagonal by the global
        lattice parity) from the planned nodes' raises (0 elsewhere)."""
        e, n = np.asarray(e, np.float64), np.asarray(n, np.float64)
        out = np.zeros(e.shape)
        ok = np.isfinite(e) & np.isfinite(n)
        if not ok.any():
            return out
        s = self.s
        box = (float(e[ok].min()) - s, float(n[ok].min()) - s, float(e[ok].max()) + s, float(n[ok].max()) + s)
        r = self.raises(box)
        if not r:
            return out
        ii = np.array([k[0] for k in r]); jj = np.array([k[1] for k in r])
        ia, ja = int(ii.min()), int(jj.min())
        R = np.zeros((int(jj.max()) - ja + 2, int(ii.max()) - ia + 2))
        for (i, j), d in r.items():
            R[j - ja, i - ia] = d
        fx, fy = e / s, n / s
        i = np.floor(fx).astype(np.int64); j = np.floor(fy).astype(np.int64)
        uu, vv = fx - i, fy - j
        a_, b_ = i - ia, j - ja
        inside = ok & (a_ >= 0) & (a_ < R.shape[1] - 1) & (b_ >= 0) & (b_ < R.shape[0] - 1)
        if not inside.any():
            return out
        a_, b_, uu, vv = a_[inside], b_[inside], uu[inside], vv[inside]
        A, B, C, D = R[b_, a_], R[b_, a_ + 1], R[b_ + 1, a_], R[b_ + 1, a_ + 1]
        even = np.where(vv > uu, A + vv * (C - A) + uu * (D - C), A + uu * (B - A) + vv * (D - B))
        odd = np.where(uu + vv <= 1.0, A + uu * (B - A) + vv * (C - A), D + (1.0 - uu) * (C - D) + (1.0 - vv) * (B - D))
        out[inside] = np.where(((i[inside] + j[inside]) % 2) == 1, odd, even)
        return out
