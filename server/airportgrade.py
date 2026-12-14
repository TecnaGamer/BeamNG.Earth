"""Runways graded into the ground (docs/research/2026-10-11-airports.md §6; ROADMAP quick win 4).

    ag = AirportGrader(db, dem)                 # db: airports.AirportDB, dem: dem.Dem
    z = ag.apply(lat, lon, z_dem)               # the DEM with the runways near (lat, lon) graded in
    src = ag.wrap(dem)                          # a dem.Dem-like sampler: sample(lat, lon, zoom) graded

The groups of runways (AirportDB.groups_in_cell) touching the map-data cells of the points' box are
planned once (runwaygeom.plan_group) and cached by their runway ids and the data snapshot. A plan's
profile samples the DEM at PLAN_ZOOM_M pixels (dem.zoom_for at the group's first runway), whichever block,
tile or process asks first, so every process grades a runway the same way and the physics block and the
mesh tiles meet. Points away from every plan's box keep the DEM bit for bit (runwaygeom.apply).
Two groups' plans never overlap, but their smoothing zones can (groups PROTECT_M apart reach 950 m each): a point's
height is a fixed fold, in the groups' id order, of per-group pure functions (each group's Surface, made from the raw
DEM, then every plan), so it is the same whichever group, cell or point was asked first (review F8 on #1588 unit G).
"""
import dataclasses
import hashlib
import logging
import threading
import time

import numpy as np
import dnp

import airportsmooth
import dem as demmod
import geodesy
import geotiles
import mapcells
import revisit
import runwaygeom
import runwaymarks

log = logging.getLogger("earthd.airportgrade")

PLAN_ZOOM_M = 2.0           # m: the DEM pixels a runway's profile is fitted on (z15 almost everywhere)
MAX_CELLS = 64              # a box spanning more map-data cells (a far tile) asks the file (AirportDB.groups_in_box)
# ... for at most this many runway groups (#1588 review F3: <= 19 runways in any 0.35 degree box worldwide, 96 in 1.4
# degrees, 2026-12); past it the box gets no airport ground (a far level coarser than a city's airports)
MAX_BOX_GROUPS = 64
_clock = time.monotonic      # (short pairs' age; tests patch it)


def lon_arc(lon):
    """(west, east): the shortest longitude arc holding every lon (east < west when it crosses 180 degrees)."""
    lo0, lo1 = float(np.min(lon)), float(np.max(lon))
    if lo1 - lo0 <= 180.0:
        return lo0, lo1
    u = np.unique(np.asarray(lon, np.float64))
    gaps = np.diff(u)
    k = int(np.argmax(gaps))
    if float(gaps[k]) <= float(u[0]) + 360.0 - float(u[-1]):      # the widest gap is across 180: no wrap
        return lo0, lo1
    return float(u[k + 1]), float(u[k])


def _digest(groups):
    """sha1 (12 hex) of the runway rows (every field, in the groups' and their grading order), or None for none."""
    if not groups:
        return None
    rows = tuple(tuple(dataclasses.astuple(r) for r in g) for g in groups)
    return hashlib.sha1(repr(rows).encode()).hexdigest()[:12]


def area_tags(grader, lat, lon):
    """() or ("apa", GROUND_V, digest): the airport ground under the points' lat/lon box, for the keys of the items
    built on ground() that are kept apart from the blocks (blockworker: anchor road tiles, far buildings, bridges and
    far geometry; review F5 on #1588 unit G). The digest of every group whose ground can reach the box (AirportDB.
    groups_in_box: a superset of the groups any batch inside the box grades by, and of the count its MAX_BOX_GROUPS
    rule reads), so a snapshot that changes only other airports keeps the item. () with airports off (grader None)
    and where no group reaches: those keys stay as they were."""
    if grader is None:
        return ()
    if grader.db is None:           # (Unloaded: a key no loaded worker's item has; its builds are short anyway)
        return ("apa", GROUND_V, "unloaded")
    lat = np.asarray(lat, np.float64)
    lon = np.asarray(lon, np.float64)
    if lat.size == 0:
        return ()
    lo0, lo1 = lon_arc(lon)
    d = _digest(grader.db.groups_in_box(float(np.min(lat)), lo0, float(np.max(lat)), lo1))
    return () if d is None else ("apa", GROUND_V, d)
# Markings as road-tile chunks (roads.build_tile's format; the road mesh draws them like the lane lines)
MARK_PIECE_M = 50.0         # strokes cut into pieces this long, each in the tile of its midpoint
MARK_NODE_M = 10.0          # ... with a node this often (they follow the graded ground)
RUNWAY_PAD_SHOULDER_M = 1.5    # m of paved shoulder painted each side of a runway (runway_pads)
MARK_LOOK = {"white": {"m": "line_runway_white", "tl": 6.4, "p": 2},      # mod: levels/beamng_earth/art/runway
             "yellow": {"m": "line_runway_yellow", "tl": 6.4, "p": 2}}


# The airport ground in a cell's road plans' key (#1588 Codex r1 F2: the tunnel planner reads the graded and smoothed
# ground, blockworker's tunnel_raw). ACTIVE: this process's AirportGrader, None with airports off; set where it is made
# (blockworker.load_airports in the road and block processes, earthd's Server in the main one), so every process keys a
# cell alike. GROUND_V: raise it when the same runway rows grade or smooth other ground (runwaygeom, airportsmooth).
ACTIVE = None
GROUND_V = 1
TAGS_KEPT = 65536           # cells whose tag a grader remembers (then forgets them all)


def cell_tags(key):
    """The plans' tag of map cell key (plancache._revisit_key, beside roadz.hk_tags): () with airports off or where no
    runway group's ground reaches the cell (AirportDB.groups_in_cell: the graded strip and the smoothing's reach), so
    those cells keep the key they had; else ("apg", GROUND_V, digest of the reaching groups' runway rows): a snapshot
    that changes only other airports keeps the cell's plans."""
    ag = ACTIVE
    if ag is None:
        return ()
    d = ag.cell_digest(key)
    return () if d is None else ("apg", GROUND_V, d)


class AirportGrader:
    def __init__(self, db, dem):
        self.db, self.dem = db, dem
        self._plans = {}                # frozenset of runway ids -> ([Plan], Surface or None, short since or None)
        self._group_locks = {}          # frozenset of runway ids -> the lock its planning holds
        self._mark_cache = {}           # runway id -> its markings in lat/lon (_marks)
        self._pad_cache = {}            # runway id -> its rectangle in lat/lon (runway_pads)
        self._lock = threading.Lock()
        self._tags = {}                 # (z, x, y) -> cell_digest
        self.stats = {"plans": 0, "graded_calls": 0}

    def cell_digest(self, key):
        """sha1 (12 hex) of the runway rows (every field, in the groups' and their grading order) of the groups whose
        ground reaches cell key, or None when none does. Memoised: the plans' key asks it often."""
        k = (int(key[0]), int(key[1]), int(key[2]))
        if k in self._tags:
            return self._tags[k]
        d = _digest(self.db.groups_in_cell(k))
        if len(self._tags) >= TAGS_KEPT:
            self._tags.clear()
        self._tags[k] = d
        return d

    def _groups(self, lat, lon):
        """The groups whose ground can reach the points: their map cells' (AirportDB.groups_in_cell), or for a box over
        MAX_CELLS cells (a far tile) the file's every group that can reach it (groups_in_box: a superset, which changes
        no bit), at most MAX_BOX_GROUPS of them (past it no airport ground, logged). The box's longitudes are the
        points' shortest arc (a batch either side of 180 degrees is not the whole latitude band, review F3)."""
        la0, la1 = float(np.min(lat)), float(np.max(lat))
        lo0, lo1 = lon_arc(lon)
        try:
            keys = mapcells.cells_for_bbox(la0, lo0, la1, lo1, max_cells=MAX_CELLS)
        except ValueError:
            got = self.db.groups_in_box(la0, lo0, la1, lo1, cap=MAX_BOX_GROUPS)
            if got is None:
                log.warning("airports: over %d runway groups in the box %.4f,%.4f to %.4f,%.4f: no airport ground",
                            MAX_BOX_GROUPS, la0, lo0, la1, lo1)
                return []
            return got
        out = {}
        for k in keys:
            for g in self.db.groups_in_cell(k):
                out.setdefault(frozenset(r.id for r in g), g)
        return [out[k] for k in sorted(out, key=min)]

    def plans_for(self, group):
        return self._entry(group)[0]

    def _entry(self, group):
        """(plans, surface or None) of a group, planned once by one thread (the others wait for it). A pair planned on
        a DEM read that failed (not inputs_complete) is short: kept dem.SHORT_RETRY_S, every reader's build short too
        (revisit.fault(here=True), as dem._replay), then planned again (#1588 Codex r1 #8: never memoised as whole)."""
        key = frozenset(r.id for r in group)
        with self._lock:
            e = self._plans.get(key)
            lock = self._group_locks.setdefault(key, threading.Lock()) if e is None or e[2] is not None else None
        if lock is not None:
            with lock:
                with self._lock:
                    e = self._plans.get(key)
                if e is None or (e[2] is not None and _clock() - e[2] > demmod.SHORT_RETRY_S):
                    return self._plan(key, group)       # (its faults said in this thread's scopes already)
        if e[2] is not None:
            revisit.fault(here=True)
        return e[0], e[1]

    def _plan(self, key, group):
        rw0 = min(group, key=lambda r: r.id)
        zoom = demmod.zoom_for(rw0.center[0], PLAN_ZOOM_M)
        raw = lambda la, lo: self.dem.sample(la, lo, zoom)
        # a memo's own scope (review F4): its faults still reach the caller's build; in a thread none covers, the
        # process's (revisit._uncovered). Kept whole only when nothing it read was short.
        with revisit.scope(local=True) as b:
            try:
                surf = airportsmooth.Surface(group, raw)
            except airportsmooth.GridTooLarge as e:     # (a pure function of the rows: the same in every process)
                log.warning("airports: no smoothing for %s: %s", ", ".join(sorted({r.airport_ident for r in group})), e)
                surf = None
            ground = raw if surf is None else (lambda la, lo: surf.apply(la, lo, raw(la, lo)))
            p = runwaygeom.plan_group(group, ground)                    # (fitted on the smoothed ground)
        short = None if b.inputs_complete else _clock()
        with self._lock:
            self._plans[key] = (p, surf, short)
            self.stats["plans"] += 1
        log.info("airports: planned %s (%d runway(s))%s", ", ".join(sorted({r.airport_ident for r in group})),
                 len(group), "" if short is None else " short of the DEM: planned again later")
        return p, surf

    def apply(self, lat, lon, z):
        """z (the DEM at lat, lon) with the runways near graded in; z itself when there are none."""
        lat = np.asarray(lat, np.float64)
        lon = np.asarray(lon, np.float64)
        if lat.size == 0:
            return z
        groups = self._groups(lat, lon)
        if not groups:
            return z
        pairs = [self._entry(g) for g in groups]
        plans = [p for ps, _ in pairs for p in ps]
        self.stats["graded_calls"] += 1
        for _, surf in pairs:       # (the ground round each airport smoothed first: airportsmooth)
            if surf is not None:
                z = surf.apply(lat, lon, z)
        return runwaygeom.apply(plans, lat, lon, z)[0]

    def tile_chunks(self, frame, tx, ty, elev, tile_bbox):
        """The runway markings (runwaymarks) inside road tile (tx, ty) of `frame`, as road chunks
        ({"m", "w", "tl", "p", "n": [[x, y, z], ...]}): every stroke near a runway touching the tile's
        map-data cells, cut into MARK_PIECE_M pieces, each in the tile of its midpoint; z from elev (the
        graded ground) at nodes MARK_NODE_M apart. tile_bbox(tx, ty) -> (x0, y0, x1, y1)."""
        box = tile_bbox(tx, ty)
        x0, y0, x1, y1 = box
        la, lo, _ = frame.enu_to_geodetic(np.array([x0, x1, x0, x1]), np.array([y0, y0, y1, y1]), np.zeros(4))
        pieces = []
        for g in self._groups(la, lo):
            for rw in g:
                strokes = self._marks(rw)
                if not strokes:
                    continue
                pts = np.array([[a, b, c, d] for a, b, c, d, *_ in strokes])
                ex, ny, _ = frame.geodetic_to_enu(pts[:, [0, 2]].ravel(), pts[:, [1, 3]].ravel(), np.zeros(2 * len(pts)))
                ex, ny = np.asarray(ex).reshape(-1, 2), np.asarray(ny).reshape(-1, 2)
                for (sx0, sx1), (sy0, sy1), st in zip(ex, ny, strokes):
                    bands = getattr(elev, "content_bands", None)
                    if bands and bands.intersects([(sx0, sy0), (sx1, sy1)], float(st[4]) / 2):
                        continue
                    L = float(dnp.hypot(sx1 - sx0, sy1 - sy0))
                    n = max(1, int(np.ceil(L / MARK_PIECE_M)))
                    for i in range(n):
                        a, b = i / n, (i + 1) / n
                        mx, my = sx0 + (sx1 - sx0) * (a + b) / 2, sy0 + (sy1 - sy0) * (a + b) / 2
                        if not geotiles.box_owns(box, mx, my):
                            continue
                        k = max(1, int(np.ceil(L * (b - a) / MARK_NODE_M)))
                        f = np.linspace(a, b, k + 1)
                        pieces.append((sx0 + (sx1 - sx0) * f, sy0 + (sy1 - sy0) * f, st))
        if not pieces:
            return []
        # one elevation call for every node (the road grader's cost is per call, roads.build_tile)
        xs = np.concatenate([p[0] for p in pieces])
        ys = np.concatenate([p[1] for p in pieces])
        nla, nlo, _ = frame.enu_to_geodetic(xs, ys, np.zeros_like(xs))
        _, _, zs = frame.geodetic_to_enu(nla, nlo, np.asarray(elev(nla, nlo), np.float64))
        out, i = [], 0
        for px, py, st in pieces:
            m = len(px)
            look = MARK_LOOK.get(st[6], MARK_LOOK["white"])
            out.append({"m": look["m"], "w": round(float(st[4]), 2), "tl": look["tl"], "p": look["p"],
                        "n": [[round(float(x), 3), round(float(y), 3), round(float(z), 3)]
                              for x, y, z in zip(px, py, zs[i:i + m])]})
            i += m
        return out

    def runway_pads(self, lat, lon):
        """[(lat (4,), lon (4,))]: the paved, open runways near the points (their map-data cells) as rectangles end to
        end and RUNWAY_PAD_SHOULDER_M wider each side than the runway, painted in like the gas stations' forecourts
        (surface.Surface.extra_pads: the ground's asphalt layer and the photo). Only the markings were drawn: where
        the photo is soft or pale the runway looked unpaved (Tallinn, GitHub #337)."""
        out = []
        for g in self._groups(lat, lon):
            for rw in g:
                if not rw.paved or rw.closed or rw.surface == "water":
                    continue
                with self._lock:
                    pad = self._pad_cache.get(rw.id)
                if pad is None:
                    geo = runwaygeom.geometry(rw)
                    f = geodesy.EnuFrame(geo.lat_c, geo.lon_c, 0.0)
                    hl, hw = geo.length / 2, geo.width / 2 + RUNWAY_PAD_SHOULDER_M
                    ue, un = geo.ue, geo.un
                    e = np.array([-hl * ue - hw * -un, hl * ue - hw * -un, hl * ue + hw * -un, -hl * ue + hw * -un])
                    n = np.array([-hl * un - hw * ue, hl * un - hw * ue, hl * un + hw * ue, -hl * un + hw * ue])
                    la, lo, _ = f.enu_to_geodetic(e, n, np.zeros(4))
                    pad = (np.asarray(la, np.float64), np.asarray(lo, np.float64))
                    with self._lock:
                        self._pad_cache[rw.id] = pad
                out.append(pad)
        return out

    def _marks(self, rw):
        """runwaymarks.to_world of a runway, cached: [(lat0, lon0, lat1, lon1, width, kind, color)]."""
        with self._lock:
            m = self._mark_cache.get(rw.id)
        if m is None:
            m = runwaymarks.to_world(runwaygeom.geometry(rw), runwaymarks.markings(rw).strokes)
            with self._lock:
                self._mark_cache[rw.id] = m
        return m

    def wrap(self, dem):
        return GradedRunwayDem(dem, self)


class Unloaded:
    """The grader of a worker that could not load its run's airport snapshot (blockworker.load_airports; #1588 review
    F6): every read faults its build (short: not kept, built again later), never ground on the bare DEM kept beside
    its siblings' graded on the snapshot. The ground it returns is the DEM's."""
    db = None

    def __init__(self, why=""):
        self.why = why
        self.stats = {"plans": 0, "graded_calls": 0}

    def apply(self, lat, lon, z):
        revisit.fault(here=True)
        return z

    def tile_chunks(self, frame, tx, ty, elev, tile_bbox):
        revisit.fault(here=True)
        return []

    def runway_pads(self, lat, lon):
        revisit.fault(here=True)
        return []

    def wrap(self, dem):
        return GradedRunwayDem(dem, self)


class GradedRunwayDem:
    """A dem.Dem-like sampler with the runways graded in (for farfield.build_tile, grading.GradedDem)."""

    def __init__(self, dem, grader):
        self.dem, self.grader = dem, grader

    def sample(self, lat, lon, zoom, progress=None):
        z = self.dem.sample(lat, lon, zoom, progress) if progress is not None else self.dem.sample(lat, lon, zoom)
        return self.grader.apply(lat, lon, z)

    def __getattr__(self, name):        # everything else (zoom limits, stats...) is the DEM's
        return getattr(self.dem, name)
