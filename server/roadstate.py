"""Local road state for geotile skins. Rust replays each site's forcing and
smooths its targets on the global grid. Only the rate-limited display state
is mutable. Workers share it across capable connections.
"""
from functools import lru_cache
from typing import NamedTuple
import hashlib
import logging
import math
import os
import threading
import time

import dmath
import fast

log = logging.getLogger("earthd.roadstate")

NATIVE = 672
_YES = ("on", "local", "1", "yes", "true")
SWITCH = os.environ.get("BNE_ROAD_STATE", "").strip().lower() in _YES
_F = os.environ.get("BNE_RS_FIELD", "").strip().lower()
FIELD = _F if _F in ("snowline", "edge") else None
VERSION = 1                 # negotiated roadpatch wire format
PATCH_M = 900.0             # tiles within this of the player (the skins go to roads.SEND_M 640 m; the ones next)
TICK_S = 1.0
SWAPS_PER_TICK = 2          # the design's cap: at most 2 skin swaps a second
DELAY_MAX_S = 1200          # an hourly change waits 0..20 min a tile
DEM_ZOOM = 12               # the key's heights (the same zoom on every machine)
ASPECT_STEP_M = 64.0
RETRY_S = 30.0              # a cell whose forcing failed: asked again after this


def enabled():
    """Is the local road state on (the switch, winter's roads)?"""
    if not SWITCH:
        return False
    import snow
    import snowroad
    return bool(snow.WINTER and snow.MODE not in snow.PRESETS and snowroad.ON)


def _ef():
    fast.require(NATIVE, "the local road state (BNE_ROAD_STATE=local)")
    return fast._ef


def _delivery():
    ef = _ef()
    fast.require_abi("ROAD_DELIVERY_ABI", 1, "road patch delivery")
    return ef


def layout():
    """(P_PAINT, P_DECK, P_WALK, P_BANK, P_DIRT) of the levels."""
    return tuple(int(v) for v in _ef().ROADSTATE_LAYOUT)


def synth_records(name, z_ref):
    """A synthetic field's forcing: (records [n, NF] int32, regime, cell elevation m) (roadstate_synth)."""
    got = _ef().roadstate_synth(str(name), int(z_ref))
    if got is None:
        raise ValueError(f"no synthetic field {name!r}")
    return got


class Pose(NamedTuple):
    frame: object
    x: float
    y: float
    tile: tuple
    latlon: tuple
    camera: tuple = None


class RoadState:
    """The tiles' road state for the server (one: a tile's skin is built for every connection alike). svc: snow.Service
    (the forcing, its cache and clock, the regime); dem: the server's dem.Dem. on_pose (the event loop, every pose)
    ticks every TICK_S in an executor; what changed is reskinned and sent when the tick is back."""

    def __init__(self, svc, dem, field=None, clock=None, sample=None, surface=None):
        self.svc, self.dem, self.surface = svc, dem, surface
        self.pack = getattr(svc, "pack", None)
        self.field = None if self.pack is not None else (FIELD if field is None else (field or None))
        self.clock = clock or time.monotonic
        self.sample = sample
        self.lock = threading.Lock()
        self.tiles = {}                # published presentation state, read by skin builders
        self.keys, self.sites = {}, {} # worker-owned caches, scoped to the current halo
        self.fail_at = {}
        self.players, self.sent = {}, {}  # event loop only
        self.teleports = set()
        self.task = None
        self.cursor = 0              # next player in the delivery budget
        self.last = -math.inf
        self.stats = {"ticks": 0, "changes": 0, "reskins": 0, "evals": 0, "patches": 0}
        self.svc.local_roads = True
        self.svc.synth_reference = self.reference

    @staticmethod
    def _snow(levels):
        if not levels or not any(levels):
            return None
        lay = layout()
        return {"q": 2, "rs": list(levels), "banks": levels[lay[3]:lay[4]]}

    def skin_parts(self, gx, gy):
        """Snapshot the authoritative key and the version scheduled for display together."""
        with self.lock:
            tile = self.tiles.get((gx, gy), {})
        return self._snow(tile.get("target")), self._snow(tile.get("shown")), bool(tile)

    def wear_snow(self, gx, gy):
        return self.skin_parts(gx, gy)[0]

    @staticmethod
    def _held(client):
        tracker = getattr(client, "roads", None)
        if tracker is None:
            return set()
        # The camera, a staged swap or an in-flight job can keep a skin
        # outside its player's wet patch. Its levels must still advance.
        return tracker.skins | tracker.building | tracker.reskinning | tracker.swap_required

    def on_pose(self, conn, frame, x, y, z, aid=None):
        import geotiles
        import snow
        import weather
        lat, lon, h = (float(v) for v in frame.enu_to_geodetic(x, y, z))
        if not all(map(math.isfinite, (lat, lon, h))):
            return
        ef = _delivery()
        old = self.players.get(conn)
        jumped = aid is not None and aid == getattr(conn, "road_cover_aid", None)
        if jumped:
            conn.road_cover_aid = None
        distance = weather.distance_m(*old.latlon, lat, lon) if old and not jumped else 0.
        teleport, first, reload_frame = ef.road_pose(None if old is None else old.frame is frame,
                                                    jumped, distance, snow.NEW_PLACE_M)
        if teleport:
            self.teleports.add(conn)
        self.players[conn] = Pose(frame, x, y, geotiles.tile_of(lat, lon), (lat, lon), getattr(conn, "view_at", None))
        if first:
            self._send(conn, ())
        elif reload_frame:
            self.sent.pop(conn, None)  # a reloaded level may have discarded an identical patch
        now = self.clock()
        if not ef.road_tick_due(self.task is not None, now, self.last, TICK_S):
            return
        self.last = now
        loop, server = conn.loop, conn.s

        async def run():
            # Snapshot on the loop, after queued poses. No connection owns this job.
            snapshot = self.players.copy()
            cover = self.teleports.copy()
            self.teleports.difference_update(cover)
            try:
                utc = self.svc.clock()
                held = {c: self._held(c) for c in snapshot}
                changes, patches, staged = await loop.run_in_executor(None, self.tick, snapshot, cover, utc, held)
                # Publish all levels and invalidate the same generations in this
                # event-loop turn. Keep a newly held tile until the next tick.
                clients = [c for c in server.connections if getattr(c, "road_patch", False)]
                live = set().union(*(self._held(c) for c in clients))
                with self.lock:
                    for k in live - staged.keys():
                        if k in self.tiles:
                            staged[k] = self.tiles[k]
                    self.tiles = staged if clients else {}
                for client in clients:
                    if changes:
                        client.roads.reskin(changes)
                for client, patch in patches.items():
                    if client in self.players and client not in self.teleports:
                        self._send(client, patch)
                self.stats["reskins"] += len(changes)
            except Exception:
                log.exception("road state tick")
            finally:
                self.last = self.clock()
                self.task = None
        self.task = loop.create_task(run())

    def _send(self, conn, patch):
        import geotiles
        ef = _delivery()
        with self.lock:
            keys = [k for k in patch if k in self.tiles]
            wet = [self.tiles[k]["wet"] for k in keys]
        cur = ef.road_patch(keys, wet, geotiles.Z, self.sent.get(conn))
        if cur is not None:
            conn.send({"type": "roadpatch", "v": VERSION, "steps": int(ef.ROADSTATE_WET_STEPS),
                       "tiles": cur, "field": self.field or ""})
            self.sent[conn] = cur
            self.stats["patches"] += 1

    def _heights(self, lat, lon):
        import numpy as np
        heights = self.sample(lat, lon) if self.sample else self.dem.sample(lat, lon, DEM_ZOOM)
        return np.asarray(heights, np.float64)

    def reference(self, cell):
        """Synthetic forcing datum shared with the point snow/photography service."""
        import numpy as np
        import revisit
        with revisit.scope() as read:
            z = self._heights(np.array([cell[0]]), np.array([cell[1]]))[0]
        return (int(round(z)), read.complete) if math.isfinite(z) else (0, False)

    def _sites(self, halo):
        import geotiles
        import numpy as np
        import revisit
        import roads
        import weather
        cell_of = weather.cell
        if self.pack is not None:
            from snowfield import pack_cell_of
            cell_of = pack_cell_of
        sites = {k: self.sites[k] for k in halo if k in self.sites}
        self.sites = sites.copy()
        missing = [k for k in halo if k not in sites]
        for i in range(0, len(missing), 128):
            batch = missing[i:i + 128]
            lat, lon = np.array([geotiles.centre(*k) for k in batch]).T
            dla = ASPECT_STEP_M / 111320.0
            dlo = np.array([dla / max(0.05, dmath.cos(math.radians(la))) for la in lat])
            with revisit.scope() as read:
                heights = self._heights(np.concatenate((lat, lat + dla, lat - dla, lat, lat)),
                                        np.concatenate((lon, lon, lon, lon + dlo, lon - dlo))).reshape(5, -1).T
                if self.surface is not None:
                    classes, complete = self.surface.classes(lat, lon, snapshot=True)
                    built = (classes == roads.URBAN_CLASS) * 1000
                else:
                    built, complete = [0] * len(batch), True
            for k, la, lo, z, urban in zip(batch, lat, lon, heights, built):
                band, aspect = _ef().roadstate_site(*z, ASPECT_STEP_M, la >= 0)
                sites[k] = (cell_of(la, lo), band, aspect, int(urban))
                if complete and read.complete and np.isfinite(z).all():
                    self.sites[k] = sites[k]
        return sites

    def _forcing(self, cell, utc):
        import snow
        hour = int(utc // 3600)
        if self.field:
            z, complete = self.reference(cell)
            recs, regime, z = synth_records(self.field, z)
            return recs, len(recs) - 1, z, round(cell[0] * 100), regime, (self.field, z), complete
        if self.clock() < self.fail_at.get((cell, hour), -math.inf):
            return None
        try:
            recs, times, z, lat, lon = self.svc.forcing(*cell, now=utc, paired=True)
        except Exception as e:
            self.fail_at[cell, hour] = self.clock() + RETRY_S
            log.info("road state forcing at %s: %s", cell, e)
            return None
        regime, complete = snow.regime_lookup(lat, lon)
        digest = hashlib.sha256(recs.astype("<i4", copy=False).tobytes()).digest()
        upto = snow.hour_index(times, utc)
        return recs, upto, z, round(lat * 100), regime, (hour, upto, digest, z, round(lat * 100), regime), complete

    def _outputs(self, sites, utc):
        if self.pack is not None:
            return self._pack_outputs(sites, self.pack.hour(utc))
        by_cell = {}
        for cell, *key in set(sites.values()):
            by_cell.setdefault(cell, []).append(tuple(key))
        confirmed = set(self.sites.values())
        kept, outputs = {}, {}
        for cell in sorted(by_cell):
            forcing = self._forcing(cell, utc)
            if forcing is None:
                continue
            recs, upto, z, lat, regime, token, complete = forcing
            if not complete:
                continue
            due = []
            for key in sorted(by_cell[cell]):
                site = (cell, *key)
                cache_key = (site, token)
                if complete and cache_key in self.keys:
                    outputs[site] = kept[cache_key] = self.keys[cache_key]
                else:
                    due.append(key)
            if due:
                results = _ef().roadstate_eval(recs, upto, z, lat, regime, due, not self.field)
                self.stats["evals"] += len(due)
                for key, result in zip(due, results):
                    site = (cell, *key)
                    outputs[site] = result
                    if complete and site in confirmed:
                        kept[site, token] = result
        self.keys = kept
        self.fail_at = {k: v for k, v in self.fail_at.items() if k[0] in by_cell and k[1] == int(utc // 3600)}
        return outputs

    def _pack_outputs(self, sites, hour):
        from snowpack import NativePanic, native_call

        zero = [0] * _ef().ROADSTATE_NL
        if hour is None:
            self.keys = {}
            return {}
        by_cell = {}
        for cell, *key in sorted(set(sites.values())):
            by_cell.setdefault(cell, []).append(tuple(key))
        confirmed = set(self.sites.values())
        kept, outputs = {}, {}
        pack = self.pack
        token = (pack.identity, hour)
        for cell, keys in by_cell.items():
            due = []
            for key in keys:
                site = (cell, *key)
                if (site, token) in self.keys:
                    outputs[site] = kept[site, token] = self.keys[site, token]
                else:
                    due.append(key)
            if not due:
                continue
            shard_key = pack.shard_of(*cell)
            shard = pack.shard(shard_key)
            try:
                results = native_call(shard.road_levels, *cell, hour, due) if shard is not None else None
            except NativePanic as e:
                pack.fail_shard(shard_key, e)
                shard, results = None, None
            if results is not None:
                self.stats["evals"] += len(due)
            for i, key in enumerate(due):
                site = (cell, *key)
                result = outputs[site] = results[i] if results is not None else (zero, zero, 0)
                if site in confirmed and (shard is not None or shard_key not in pack.refs):
                    kept[site, token] = result
        self.keys = kept
        return outputs

    @staticmethod
    @lru_cache(maxsize=16)
    def _halo(order):
        import geotiles
        return _ef().roadstate_halo(order, geotiles.Z)

    @staticmethod
    @lru_cache(maxsize=8192)
    def _edge_offset(k, cell):
        import geodesy
        import geotiles
        lat, lon = geotiles.centre(*k)
        return int(round(geodesy.EnuFrame(*cell).geodetic_to_enu(lat, lon, 0)[0]))

    def tick(self, poses, cover, utc, held):
        """One snapshot for all players. Only actual teleport destinations outside
        every ordinary footprint can bypass the shared display budget."""
        import geotiles
        ef = _ef()
        patches = {c: {(gx, gy) for gx, gy, _ in geotiles.tiles_near(p.frame, p.x, p.y, PATCH_M)}
                   for c, p in poses.items()}
        for c, p in poses.items():
            if p.camera is not None:
                patches[c].update((gx, gy) for gx, gy, _ in geotiles.tiles_near(p.frame, *p.camera, PATCH_M))
        near = set().union(*held.values(), *patches.values())
        order = tuple(sorted(near))
        halo = self._halo(order)
        sec = int(utc) % 3600
        zero = [0] * ef.ROADSTATE_NL
        expired = self.pack is not None and self.pack.hour(utc) is None
        if self.pack is not None and int(utc // 3600) >= self.pack.h0 + self.pack.hours:
            sec = 3599       # the held hour has already finished its display transition
        if expired:
            self.keys = {}
            smooth = [zero + zero + [0, ef.ROADSTATE_WET_STEPS]] * len(order)
        else:
            sites = self._sites(halo)
            outputs = self._outputs(sites, utc)
            index = {site: i for i, site in enumerate(outputs)}
            positions = {k: i for i, k in enumerate(halo)}
            offsets = [self._edge_offset(k, sites[k][0]) for k in halo] if self.field == "edge" else None
            smooth = ef.roadstate_targets(
                halo, list(outputs.values()), [index.get(self.sites.get(k), len(index)) for k in halo],
                sec, [positions[k] for k in order], offsets)
        ordinary = set().union(*(p for c, p in patches.items() if c not in cover))
        players = sorted({p.tile for p in poses.values()})
        with self.lock:
            old = self.tiles.copy()
        shown = [old.get(k, {}).get("shown", zero) for k in order]
        ordinary.update(set().union(*(keys for c, keys in held.items() if c not in cover)))
        covered = set().union(*(patches[c] for c in cover if c in patches)) - ordinary
        n = len(zero)
        valid = [row[-1] == ef.ROADSTATE_WET_STEPS for row in smooth]
        urgent = [expired or (k in covered and ok) for k, ok in zip(order, valid)]
        # The hourly key always uses the current canonical vector. The clock,
        # cover and budget only select the presentation to deliver.
        delivery = [row[:n] if u or self.field or sec >= ef.roadstate_delay_s(*k, DELAY_MAX_S)
                    else row[n:2*n] for k, u, row in zip(order, urgent, smooth)]
        new, changed, self.cursor = ef.roadstate_ease(order, shown, delivery, valid, urgent, players,
                                                      SWAPS_PER_TICK, self.cursor)
        staged = {k: {"shown": levels, "target": row[:n], "wet": row[-2]}
                  for k, levels, row, ok in zip(order, new, smooth, valid) if ok}
        for k, ok in zip(order, valid):
            if not ok and k in old:
                staged[k] = old[k]
        self.stats["ticks"] += 1
        self.stats["changes"] += len(changed)
        for c, patch in patches.items():
            patch.update(held.get(c, ()))
        return [order[i] for i in changed], patches, staged

    def drop_connection(self, conn):
        self.players.pop(conn, None)
        self.sent.pop(conn, None)
        self.teleports.discard(conn)
        if not self.players:
            with self.lock:
                self.tiles = {}
