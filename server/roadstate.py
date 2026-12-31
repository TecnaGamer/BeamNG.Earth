"""Local road state for geotile skins. Rust replays each site's forcing and
smooths its targets on the global grid. Only the rate-limited display state
is mutable. Workers share it across capable connections.
"""
from functools import cached_property, lru_cache
from typing import NamedTuple
import logging
import math
import os
import threading
import time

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

    @cached_property
    def _revision_native(self):
        ef = fast.snow_clock()
        fast.require_abi("ROAD_REVISION_ABI", 1, "road weather revisions")
        return ef

    def reference(self, cell):
        """Synthetic forcing datum shared with the point snow/photography service."""
        import numpy as np
        import revisit
        ef = self._revision_native
        with revisit.scope() as read:
            z = self._heights(np.array([cell[0]]), np.array([cell[1]]))[0]
        return ef.road_reference(z, read.complete)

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
            ef = _ef()
            fast.require_abi("ROAD_SITES_ABI", 1, "road site sampling")
            ys, xs = ef.road_site_samples(batch, geotiles.Z, ASPECT_STEP_M)
            lat, lon = ys[:len(batch)], xs[:len(batch)]
            with revisit.scope() as read:
                heights = self._heights(ys, xs).reshape(5, -1)
                if self.surface is not None:
                    classes, complete = self.surface.classes(lat, lon, snapshot=True)
                    classes = np.asarray(classes, np.float64)
                else:
                    classes, complete = None, True
            rows = ef.road_site_keys(lat, heights, roads.URBAN_CLASS, ASPECT_STEP_M,
                                     bool(complete and read.complete), classes)
            for k, la, lo, (band, aspect, urban, cacheable) in zip(batch, lat, lon, rows):
                sites[k] = (cell_of(la, lo), band, aspect, urban)
                if cacheable:
                    self.sites[k] = sites[k]
        return sites

    def _forcing(self, cell, utc):
        import snow
        ef = self._revision_native
        hour = ef.snow_slot(utc, 3600)
        if self.field:
            z, complete = self.reference(cell)
            recs, regime, z = synth_records(self.field, z)
            upto, lat, token = ef.road_synthetic_revision(self.field, len(recs), z, cell[0])
            return recs, upto, z, lat, regime, token, complete
        if not ef.road_retry_ready(self.clock(), self.fail_at.get((cell, hour))):
            return None
        try:
            recs, times, z, lat, lon = self.svc.forcing(*cell, now=utc, paired=True)
        except Exception as e:
            self.fail_at[cell, hour] = ef.road_retry_at(self.clock())
            log.info("road state forcing at %s: %s", cell, e)
            return None
        regime, complete = snow.regime_lookup(lat, lon)
        import numpy as np
        upto = ef.snow_hour_index(times, utc)
        token = ef.road_live_revision(np.ascontiguousarray(recs, dtype=np.int32), hour, upto, z, lat, regime)
        _, _, _, _, lat_e2, _ = token
        return recs, upto, z, lat_e2, regime, token, complete

    def _outputs(self, sites, utc):
        if self.pack is not None:
            return self._pack_outputs(sites, self.pack.hour(utc))
        return self._levels(sites, utc, None)

    def _pack_outputs(self, sites, hour):
        if hour is None:
            self.keys = {}
            return {}
        return self._levels(sites, None, hour)

    def _levels(self, sites, utc, hour):
        ef = _ef()
        fast.require_abi("ROAD_LEVELS_ABI", 1, "road weather requests")
        pack = self.pack
        if pack is not None:
            from snowpack import NativePanic, native_call
            zero = [0] * ef.ROADSTATE_NL
            token = (pack.identity, hour)

        unique = list(set(sites.values()))
        groups = ef.road_level_groups(unique)
        confirmed = None  # Worker-owned, only needed for newly evaluated sites.
        kept, outputs = {}, {}
        for indices in groups:
            rows = [unique[i] for i in indices]
            cell = rows[0][0]
            if pack is None:
                forcing = self._forcing(cell, utc)
                if forcing is None:
                    continue
                recs, upto, z, lat, regime, token, complete = forcing
                if not complete:
                    continue

            hits, pending = ef.road_level_batch([(site, token) in self.keys for site in rows])
            for i in hits:
                site = rows[i]
                outputs[site] = kept[site, token] = self.keys[site, token]
            if not pending:
                continue
            due = [rows[i][1:] for i in pending]
            if confirmed is None:
                confirmed = set(self.sites.values())
            known = [rows[i] in confirmed for i in pending]
            missing_reference = False
            if pack is None:
                results = ef.roadstate_eval(recs, upto, z, lat, regime, due, not self.field)
            else:
                shard_key = pack.shard_of(*cell)
                shard = pack.shard(shard_key)
                try:
                    results = native_call(shard.road_levels, *cell, hour, due) if shard is not None else None
                except NativePanic as e:
                    pack.fail_shard(shard_key, e)
                    shard, results = None, None
                missing_reference = shard is None and any(known) and shard_key in pack.refs

            count, retain = ef.road_level_finish(known, results is not None, missing_reference)
            self.stats["evals"] += count
            for j, i in enumerate(pending):
                if pack is None and j >= len(results):  # live evaluations use zip semantics
                    break
                site = rows[i]
                result = outputs[site] = results[j] if results is not None else (zero, zero, 0)
                if retain[j]:
                    kept[site, token] = result

        self.keys = kept
        if pack is None and self.fail_at:
            failed = list(self.fail_at)
            keep = ef.road_level_retries([unique[g[0]][0] for g in groups], int(utc // 3600), failed)
            self.fail_at = {failed[i]: self.fail_at[failed[i]] for i in keep}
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
        fast.require_abi("ROAD_DISPLAY_ABI", 1, "local road display")
        order, covered = ef.roadstate_coverage(
            [(c in cover, list(keys)) for c, keys in patches.items()],
            [(c in cover, list(keys)) for c, keys in held.items()])
        order = tuple(order)
        halo = self._halo(order)
        sec = int(utc) % 3600
        zero = [0] * ef.ROADSTATE_NL
        expired = self.pack is not None and self.pack.hour(utc) is None
        if self.pack is not None and int(utc // 3600) >= self.pack.h0 + self.pack.hours:
            sec = 3599       # the held hour has already finished its display transition
        if expired:
            self.keys = {}
            samples = None
        else:
            sites = self._sites(halo)
            outputs = self._outputs(sites, utc)
            index = {site: i for i, site in enumerate(outputs)}
            positions = {k: i for i, k in enumerate(halo)}
            offsets = [self._edge_offset(k, sites[k][0]) for k in halo] if self.field == "edge" else None
            samples = (halo, list(outputs.values()), [index.get(self.sites.get(k), len(index)) for k in halo],
                       [positions[k] for k in order], offsets)
        display = ef.RoadDisplay(order, covered, sec, bool(self.field), DELAY_MAX_S, samples)
        players = [p.tile for p in poses.values()]
        with self.lock:
            old = self.tiles.copy()
        shown = [old.get(k, {}).get("shown", zero) for k in order]
        rows, changed, self.cursor = display.advance(shown, players, SWAPS_PER_TICK, self.cursor)
        staged = {k: {"shown": row[0], "target": row[1], "wet": row[2]}
                  for k, row in zip(order, rows) if row is not None}
        for k, row in zip(order, rows):
            if row is None and k in old:
                staged[k] = old[k]
        self.stats["ticks"] += 1
        self.stats["changes"] += len(changed)
        for c, patch in patches.items():
            patch.update(held.get(c, ()))
        return changed, patches, staged

    def drop_connection(self, conn):
        self.players.pop(conn, None)
        self.sent.pop(conn, None)
        self.teleports.discard(conn)
        if not self.players:
            with self.lock:
                self.tiles = {}
