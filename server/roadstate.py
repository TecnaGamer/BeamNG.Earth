"""Local road state, phase L1 (~/bnge-tests/localweather/LOCAL_ROAD_STATE_DESIGN.md sections 1-2, 6, 7, 9; the user,
2026-11-28: "I want road state and snow to be local. And it shouldn't be applied to the whole map at once"): the
road skins' snow and the mesh roads' wet look per 256 m road geotile instead of one state for the scene. Glue over
earthfast's roadstate.rs (the state keys, their levels, the smoothing, the easing, the synthetic test fields).

BNE_ROAD_STATE=local (the Experimental "Local road state", with winter's roads on: snow.WINTER and snowroad.ON).
Off: nothing here is imported by the build, no message, no key part: the server is as without it.

Per tile (gx, gy of the road geotiles, geotiles.Z):
  - its state key: the forcing cell (weather.cell of its centre), the 25 m elevation band and the aspect class of the
    DEM there (roadstate_site, our DEM at DEM_ZOOM), the built-up flag (0: the point state's own, snow.py);
  - the key's levels, once per key and UTC hour (roadstate_eval: the W1 kernel at the band's centre, W3's look,
    quantized with hysteresis per key) and its wetness in 1/16 steps;
  - the targets smoothed over the patch (roadstate_smooth: neighbours one step apart at most, never more than a tile's
    own), the tile's shown levels eased toward them (roadstate_ease: one step at a time, nearest the player first, at
    most SWAPS_PER_TICK tiles a TICK_S; an hourly change waits the tile's own delay, roadstate_delay_s, so it rolls);
  - its skin's winter part from the shown levels (wear_snow: the wear argument's "snow", snowroad.skin_key keys it
    with every level, a bare tile none at all); a tile whose shown levels change is skinned again on every connection
    that has it (roads.GeoTracker.reskin(keys)), nothing else;
  - the wetness to the mod (the 'roadpatch' message: per tile key its 1/16 step; the mod eases each tile's instance
    darkening, beamngEarth/roadstate.lua).

Dev-only synthetic fields (BNE_RS_FIELD, the design's test fields for repeatable shots): `snowline` (the place's
ground z_ref with the freezing level 100 m above it: snow above, rain below; the point state and W2's photos use the
same forcing, snow.Service) and `edge` (rain west of the anchor, dry east of an edge moving east at EDGE_SPEED_MS).

Never in plans, cell facts, tiles' content or the decision archives (revisit.NOT_SWITCHES has both switches).
"""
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
VERSION = 1                 # the skins' rs part (bump with any change of what a skin draws from its levels)
PATCH_M = 900.0             # tiles within this of the player (the skins go to roads.SEND_M 640 m; the ones next)
KEEP_M = 3000.0             # tiles farther than this from every player are forgotten
TICK_S = 1.0
SWAPS_PER_TICK = 2          # the design's cap: at most 2 skin swaps a second
DELAY_MAX_S = 1200          # an hourly change waits 0..20 min a tile
DEM_ZOOM = 12               # the key's heights (the same zoom on every machine)
ASPECT_STEP_M = 64.0
RETRY_S = 30.0              # a cell whose forcing failed: asked again after this
EDGE_SPEED_MS = 1.0         # the `edge` field's edge, m/s east from the anchor's first pose
EDGE_START_M = -64.0


def enabled():
    """Is the local road state on (the switch, winter's roads)?"""
    if not SWITCH:
        return False
    import snow
    import snowroad
    return bool(snow.WINTER and snowroad.ON)


def _ef():
    fast.require(NATIVE, "the local road state (BNE_ROAD_STATE=local)")
    return fast._ef


def layout():
    """(P_PAINT, P_DECK, P_WALK, P_BANK, P_DIRT) of the levels."""
    return tuple(int(v) for v in _ef().ROADSTATE_LAYOUT)


def synth_records(name, z_ref):
    """A synthetic field's forcing: (records [n, NF] int32, regime, cell elevation m) (roadstate_synth)."""
    got = _ef().roadstate_synth(str(name), int(z_ref))
    if got is None:
        raise ValueError(f"no synthetic field {name!r}")
    return got


class RoadState:
    """The tiles' road state for the server (one: a tile's skin is built for every connection alike). svc: snow.Service
    (the forcing, its cache and clock, the regime); dem: the server's dem.Dem. on_pose (the event loop, every pose)
    ticks every TICK_S in an executor; what changed is reskinned and sent when the tick is back."""

    def __init__(self, svc, dem, field=None, clock=None, sample=None):
        self.svc, self.dem = svc, dem
        self.field = FIELD if field is None else (field or None)
        self.clock = clock or time.monotonic
        self.sample = sample            # (tests: a function (lat array, lon array) -> heights)
        self.lock = threading.Lock()
        self.tiles = {}                 # (gx, gy) -> {"site", "out", "target", "shown", "ready_at", "wet"}
        self.keys = {}                  # (cell, band, aspect, built) -> {"hour", "out": levels + [wet, bin]}
        self.sites = {}                 # (gx, gy) -> (cell, band, aspect, built)
        self.fail_at = {}               # cell -> retry time
        self.players = {}               # id(conn) -> (gx, gy) of its last pose
        self.sent = {}                  # id(conn) -> {gkey: wet} last sent
        self.busy = False
        self.last = -math.inf
        self.edge_t0 = None             # (the `edge` field: the first pose's time and anchor)
        self.edge_frame = None
        self.stats = {"ticks": 0, "changes": 0, "first": 0, "reskins": 0, "evals": 0, "patches": 0}

    # ------------------------------------------------------------------------------------------------------------
    # what the builds read

    def wear_snow(self, gx, gy):
        """The wear argument's winter part of tile (gx, gy): {"q": 2, "rs": levels, "banks": the bank bins} from its
        shown levels, or None (bare, or not known yet: drawn as with winter off)."""
        with self.lock:
            t = self.tiles.get((int(gx), int(gy)))
            shown = None if t is None else t["shown"]
        if shown is None:
            return None
        lay = layout()
        if all(v == 0 for v in shown[:lay[4]]):
            return None
        return {"q": 2, "rs": [int(v) for v in shown], "banks": [int(v) for v in shown[lay[3]:lay[3] + 5]]}

    # ------------------------------------------------------------------------------------------------------------
    # the tick

    def on_pose(self, conn, frame, x, y, z, aid=None):
        """(event loop) A connection's player at (x, y, z) of its anchor's frame: the patch ticked when due (an
        executor job; its changes reskinned and sent when it is back). A connection's first pose gets the patch as it
        is at once (the mod loads the level materials before any skin that names them)."""
        import geotiles
        lat, lon, h = (float(v) for v in frame.enu_to_geodetic(x, y, z))
        if not (math.isfinite(lat) and math.isfinite(lon) and math.isfinite(h)):
            return
        me = id(conn)
        first = me not in self.sent
        me_tile = self.players[me] = geotiles.tile_of(lat, lon)
        if first:
            self.sent[me] = {}
            self._send(conn, force=True)
        now = self.clock()
        if self.busy or now - self.last < TICK_S:
            return
        self.busy, self.last = True, now
        loop = conn.loop

        async def run():
            try:
                changed = await loop.run_in_executor(None, self.tick, frame, x, y, h, me_tile)
            except Exception as e:      # (a bad tick keeps the last state; the next one tries again)
                log.warning("road state tick: %s: %s", type(e).__name__, e)
                changed = None
            finally:
                self.busy = False
            if changed is not None:
                self._publish(conn.s, changed)
        conn.spawn(run())

    def _publish(self, server, changed):
        """(event loop) The tiles whose shown levels changed skinned again on every connection; the wetness sent."""
        import geotiles
        keys = set(changed)
        for c in list(getattr(server, "connections", ()) or ()):
            self._send(c)
            reskin = getattr(getattr(c, "roads", None), "reskin", None)
            if keys and callable(reskin):
                reskin(keys)
        if keys:
            self.stats["reskins"] += len(keys)
            log.info("road state: %d tiles change (%s)", len(keys),
                     ", ".join(geotiles.key(*k) for k in sorted(keys)[:6]) + (" ..." if len(keys) > 6 else ""))

    def _send(self, conn, force=False):
        """The 'roadpatch' to a connection when its tiles' wetness changed since the last one it got (force: as it
        is, also empty)."""
        import geotiles
        with self.lock:
            cur = {geotiles.key(*k): int(t["wet"]) for k, t in sorted(self.tiles.items()) if t["wet"] is not None}
        me = id(conn)
        if not force and self.sent.get(me) == cur:
            return
        self.sent[me] = cur
        conn.send({"type": "roadpatch", "v": VERSION, "steps": int(_ef().ROADSTATE_WET_STEPS), "tiles": cur,
                   "field": self.field or ""})
        self.stats["patches"] += 1

    def _heights(self, lat, lon):
        import numpy as np
        if self.sample is not None:
            return np.asarray(self.sample(lat, lon), np.float64)
        return np.asarray(self.dem.sample(lat, lon, DEM_ZOOM), np.float64)

    def _site(self, gx, gy):
        """(cell, band, aspect, built) of a tile (its centre's DEM at DEM_ZOOM; kept)."""
        import numpy as np
        import geotiles
        import weather
        k = (gx, gy)
        got = self.sites.get(k)
        if got is not None:
            return got
        la, lo = geotiles.centre(gx, gy)
        dla = ASPECT_STEP_M / 111320.0
        dlo = dla / max(0.05, dmath.cos(math.radians(la)))      # (no platform maths: the same heights anywhere)
        lat = np.array([la, la + dla, la - dla, la, la])
        lon = np.array([lo, lo, lo, lo + dlo, lo - dlo])
        z = self._heights(lat, lon)
        band, aspect = _ef().roadstate_site(float(z[0]), float(z[1]), float(z[2]), float(z[3]), float(z[4]),
                                            ASPECT_STEP_M, la >= 0.0)
        got = self.sites[k] = (weather.cell(la, lo), int(band), int(aspect), 0)
        return got

    def _forcing(self, cell, z_here):
        """(records, upto, z_cell, lat_e2, regime, hour) of a forcing cell now, or None (not available)."""
        import snow
        now = self.svc.clock() if self.svc is not None else time.time()
        hour = int(now // 3600)
        if self.field is not None:
            z_ref = getattr(self.svc, "synth_ref", None)
            if z_ref is None:           # (the place's own ground first: snow.Service.get sets it)
                return None
            recs, regime, z_cell = synth_records("snowline" if self.field == "snowline" else "edge", z_ref)
            return recs, recs.shape[0] - 1, int(z_cell), int(round(cell[0] * 100)), int(regime), 0
        if self.clock() < self.fail_at.get(cell, -math.inf):
            return None
        try:
            recs, times, z_cell, clat, clon = self.svc.forcing(cell[0], cell[1])
        except Exception as e:          # (the network: this cell's tiles keep their state, asked again later)
            self.fail_at[cell] = self.clock() + RETRY_S
            log.info("road state: no forcing for the cell at %.2f, %.2f: %s: %s", cell[0], cell[1], type(e).__name__, e)
            return None
        return (recs, snow.hour_index(times, now), int(z_cell), int(round(clat * 100)), int(snow.regime_at(clat, clon)),
                hour)

    def tick(self, frame, x, y, z, player=None):
        """(worker thread) One tick round the player at (x, y, z) of frame: the patch's tiles, their keys' states
        (evaluated for a new key or a new hour), the smoothed targets, the easing. -> [(gx, gy)] whose shown levels
        changed."""
        import geotiles
        ef = _ef()
        lay = layout()
        nl = int(ef.ROADSTATE_NL)
        now = self.clock()
        near = [(int(t[0]), int(t[1])) for t in geotiles.tiles_near(frame, x, y, PATCH_M)]
        sites = {k: self._site(*k) for k in near}
        # the keys due, by cell (one kernel call a cell)
        by_cell = {}
        for k, s in sorted(sites.items()):
            by_cell.setdefault(s[0], set()).add(s[1:])
        outs = {}
        for cell in sorted(by_cell):
            f = None
            todo = []
            for band, aspect, built in sorted(by_cell[cell]):
                key = (cell, band, aspect, built)
                kept = self.keys.get(key)
                todo.append((key, kept))
            f = self._forcing(cell, z)
            if f is None:
                for key, kept in todo:
                    if kept is not None:
                        outs[key] = kept["out"]
                continue
            recs, upto, z_cell, lat_e2, regime, hour = f
            due = [(key, kept) for key, kept in todo if kept is None or kept["hour"] != hour]
            for key, kept in todo:
                if kept is not None and kept["hour"] == hour:
                    outs[key] = kept["out"]
            if due:
                res = ef.roadstate_eval(recs, int(upto), int(z_cell), int(lat_e2), int(regime),
                                        [k[0][1:] for k in due],
                                        [list(k[1]["out"][:nl]) + [k[1]["out"][-1]] if k[1] else [] for k in due])
                self.stats["evals"] += len(due)
                for (key, _kept), out in zip(due, res):
                    self.keys[key] = {"hour": hour, "out": [int(v) for v in out]}
                    outs[key] = self.keys[key]["out"]
        with self.lock:
            # this tick's tiles: their key's output; the edge field's wetness by position
            order = sorted(k for k in near if sites[k] in outs)
            if self.field == "edge" and order:
                if self.edge_t0 is None or self.edge_frame is not frame:
                    self.edge_t0, self.edge_frame = now, frame
                edge_x = int(EDGE_START_M + EDGE_SPEED_MS * (now - self.edge_t0))
            for k in order:
                t = self.tiles.setdefault(k, {"out": None, "target": None, "shown": None, "ready_at": now,
                                              "wet": None, "raw_wet": 0})
                out = outs[sites[k]]
                if t["out"] is not None and t["out"][:nl] != out[:nl] and t["shown"] is not None:
                    t["ready_at"] = now + int(ef.roadstate_delay_s(k[0], k[1], DELAY_MAX_S))   # (an hourly step)
                t["out"] = out
                wet = int(out[nl])
                if self.field == "edge":
                    cx, cy = geotiles.centre(*k)
                    ex = frame.geodetic_to_enu(cx, cy, 0.0)[0]
                    wet = int(ef.roadstate_edge_wet(int(round(float(ex))), edge_x))
                t["raw_wet"] = wet
            if not order:
                return []
            smoothed = ef.roadstate_smooth(order, [list(self.tiles[k]["out"][:nl]) + [self.tiles[k]["raw_wet"]]
                                                   for k in order])
            for k, sm in zip(order, smoothed):
                self.tiles[k]["target"] = [int(v) for v in sm[:nl]]
                self.tiles[k]["wet"] = int(sm[nl])
            urgent = [self.tiles[k]["shown"] is None for k in order]
            shown = [self.tiles[k]["shown"] if self.tiles[k]["shown"] is not None else [0] * nl for k in order]
            ready = [now >= self.tiles[k]["ready_at"] for k in order]
            player = tuple(player) if player is not None else order[len(order) // 2]
            new, ch = ef.roadstate_ease(order, shown, [self.tiles[k]["target"] for k in order], ready, urgent,
                                        player, SWAPS_PER_TICK)
            for i, k in enumerate(order):       # (first known and on its target already: shown as it is, no change)
                if urgent[i] and i not in ch:
                    self.tiles[k]["shown"] = list(self.tiles[k]["target"])
                    self.stats["first"] += 1
            changed = []
            for i in ch:
                k = order[i]
                was = self.tiles[k]["shown"]
                self.tiles[k]["shown"] = [int(v) for v in new[i]]
                if was is None:
                    self.stats["first"] += 1
                    if all(v == 0 for v in new[i][:lay[4]]):
                        continue        # (first known and bare: its skin is what it was)
                else:
                    self.stats["changes"] += 1
                changed.append(k)
            self._forget()
        self.stats["ticks"] += 1
        return changed

    def _forget(self):
        """(lock held) Tiles far from every player dropped (their sites and keys kept: small)."""
        import geotiles
        if not self.players or len(self.tiles) < 512:
            return
        r = KEEP_M / 256.0
        ps = list(self.players.values())
        for k in [k for k in self.tiles if all(max(abs(k[0] - p[0]), abs(k[1] - p[1])) > r for p in ps)]:
            del self.tiles[k]

    def drop_connection(self, conn):
        self.players.pop(id(conn), None)
        self.sent.pop(id(conn), None)
