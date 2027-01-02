"""Saved areas (the user, 2026-10-28: "add the option to select an area and ... download all data"): a box picked on
the in-game map whose data (map data cells, elevation, imagery) is downloaded ahead of play, kept in the cache
(pinned: never evicted, and "Clear cache" keeps it) and resumed after a restart. Glue: the tile sets and the pin
test are Rust (native/earthfast areacover.rs); the downloads are the producers' own (mapdata, dem, imagery) at
netfetch's "predownload" kind (hosts that allow offline use only; at most PREDOWNLOAD_SHARE of a host's daily
budget, so live play keeps the rest).

Gates (nothing may slow live play): one request at a time, never while the player waits for a teleport's first
block (pacer.hold), only while the live worker pools are idle (Server.live_busy), and while driving at most DUTY_DRIVE
of the time. A refused request (Deferred: the host's spare tokens are gone) waits and tries again; a host's daily
share used up (BudgetExceeded) waits for the next UTC day ("waiting for tomorrow"); a failed one is skipped and the
area gets another pass later.

Fast mode (Tann2019, 2026-11-05: "instead of an hour for the route i want it to be done in minutes, use all my cores,
pause the game physics"): one area at a time may run fast (area_add's "fast", area_cmd "fast" / "slow"): the mod pauses
the game's physics while the 'areas' message names it, so live play needs nothing and every gate above goes: no wait
for idle pools or a duty cycle, a refused request asked again after FAST_DEFER_S, the steps of a phase FAST_THREADS at
a time (each host still at its own netfetch caps, the predownload share of its day included), the world phase on a
pool of road processes of its own over every core (Server.fast_precache: its processes and the full priority split).
It ends when the area is done, waits (a host's day used up, offline) or is paused, deleted or set slow.

Store: <cache>/areas/areas.json (the list; atomic writes) and <cache>/areas/<id>.done (the imagery squares done, one
line each; appended). The plan of an area is a pure function of its box and the server's settings: a resume walks it
again and skips what is on disk. A done area keeps the stamp of the cache formats and settings it was done with
(Areas.validity); a server with another stamp (an update) walks it again (GitHub #1573).

Routes (the user, 2026-10-29: "options on pre downloading/generating along a gps route"): an area can be a corridor
instead of a box: the GPS route's points and a half width ("route": {"lat", "lon", "half"}; s, w, n, e its bounds).
Its plan takes the corridor's tiles at each zoom (earthfast corridor_tiles: in order along the route, so the start is
ready first) where a box takes its rectangle's; its pins are the cache keys under the corridor's map data cells
(keys_in_cover).

Held areas ("held": the map's "Hold until I close the game", area_add's "hold", area_cmd "hold"): nothing of them is
downloaded or built while a game may be there; they stand in the list as paused. When the game has closed the launcher
makes them in a run without it (areasonly.py). They stay held: after an update what is missing waits for the next close
too. "Resume" or "Fast" ends it.

Modes and phases: an area's mode names the phases its job walks, in order (MODES); each phase is a plan of steps
(phase_steps) the thread fetches the same way. "data": the downloads. "world" (the user, 2026-10-29: "pre generate
along a route or area"): the downloads, then every road geotile's content (roads, sidewalks, bridges, buildings,
street furniture: built the same from any anchor since the geotiles) built into the revisit cache ahead of play
(earthd.Server.prebuild_geo), so arriving there loads it instead of building it, then its scenery (areascenery.py: the
trees, and the far buildings, skyline and far bridges seen from inside it). Their keys are listed in
<cache>/areas/<id>.world (rewritten each pass: the cache's code key changes with every update, the old ones fall
out) and kept out of the revisit cache's trim (pinned_world). The map cells and heights round the area that its far
buildings read are downloaded ahead like the area's own ("fardem"); where that ground and the area together are past
MAX_KM2 (a long narrow route) the area is made without its skyline, and its note says so.
"""
import json
import logging
import math
import os
import threading
import time

import fast
import dmath
import netfetch
import pacer
import roadz

log = logging.getLogger("earthd.areas")

SUBDIR = "areas"
STORE = "areas.json"
STORE_VERSION = 1
MAX_KM2 = 2500.0            # (965 square miles) an area at most
MIN_KM2 = 0.05
PIN_SHARE = 0.9             # saved areas may pin at most this share of the cache's cap
NAME_MAX = 60
CELL_Z = 14                 # map data cells (mapcells.ZOOM)
CELL_RING = 2               # cells round the box (roads, bridges and buildings reaching in)
# The measured buildings that come per map cell, a step each (the MapData attribute is the step's kind): the label of
# the area's note and the host (netfetch lane) their downloads count against.
MEASURED = {"bdtopo": ("France's measured buildings", "data.geopf.fr#ign_wfs"),
            "haie": ("France's mapped hedgerows", "data.geopf.fr#ign_wfs"),
            "rpg": ("France's vineyards and orchards", "data.geopf.fr#ign_wfs"),
            "hkbuildings": ("Hong Kong's measured buildings", "portal.csdi.gov.hk")}
DEM_ZOOMS_FAR = (12, 13, 14)    # the far rings' and the ground filter's zooms (dem.GLOBAL_ZOOM ..)
DEM_RING = 1                # z12 tiles round the box (the ground filter's neighbours)
IMG_PARENT_Z = 13           # the imagery is walked in squares of this zoom
IMG_TEXEL_M = 1.0           # the block's base photo (earthd BASE_RENDER_PX over a 1 km block)
IMG_STEPS = (0, 2, 4)       # that zoom, and 2 and 4 coarser (the far tiles inside the area)
DUTY_DRIVE = 0.4            # share of the time while the player drives
IDLE_WAIT_S = 1.0           # the gates are looked at again after this
DEFER_WAIT_S = 3.0          # a refused request (no spare tokens) is tried again after this ...
DEFER_TRIES = 20            # ... this often, then skipped
BUDGET_RETRY_S = 900.0      # a host's daily share used up: looked at again after this
OFFLINE_RETRY_S = 300.0
# A pass with failed (or short) items: another pass after PASS_RETRY_MIN_S, 3x as long after each such pass in a row, at
# most PASS_RETRY_S; the area's note says how many and why (the commonest error and its host) and when (GitHub #1573: a
# route whose every cell failed showed "queued" for half an hour, with no word of why) ...
PASS_RETRY_MIN_S = 120.0
PASS_RETRY_S = 1800.0
# ... at most this many passes in a row: then the items still failing count as unavailable and the area is done
# (GitHub #917: a tile no host has failed every pass, so the area stood at 99 % all night, retried every half hour)
MAX_FAILED_PASSES = 4
MAX_UNREACHED = 4                   # runs without the game in a row that reached no server, then the usual end
LATER_S = 1800.0                    # a run without the game that reached no server: tried again after this, if it still runs
PIN_TRIES, PIN_WAIT_S = 12, 0.05     # the pinned archive blocks' list, held open by somebody: written again so often
DEFER_NOTE_TRIES = 3        # a step refused this many times in a row: the area's note says which host it waits for
STATUS_S = 2.0              # the 'areas' message at most this often while one runs
PIN_EVERY_S = 600.0         # the pinned bytes counted again after this (and after an area is added or removed)
# the estimate's rough numbers
MAPDATA_DL_BYTES = 6e6      # downloaded per new cell, all its layers (Overture's row groups are ~9.5 MB; neighbours
                            # share them)
REQUEST_S = 0.35            # one request at a time
FAST_THREADS = 24           # fast mode: a data phase's steps at once (each host still at its netfetch max_conc)
LINZ_RENDERS = 2            # LINZ's aerial photos rendered at once (nzortho.py: many reads and some CPU a parent)
LINZ_WAIT_S = 0.5           # ... a step waiting for its turn looks this often whether the area still goes on
FAST_DEFER_S = 0.25         # ... a refused request (its host's slots or tokens taken) asked again after this
FAST_DEFER_TRIES = 240      # ... this often (a minute), then skipped
CELL_S = 3.0                # a cell's layers built from the downloads
RAW_PER_CELL = 1.2e6        # the sources' blocks kept on disk per new cell (mapdata/raw: range reads, ~30 cells
                            # measured 2026-10-28)
ROUTE_HALF_M = (200.0, 5000.0)  # a route's half width (m): at least, at most
ROUTE_MAX_POINTS = 20000
ROUTE_PREVIEW_POINTS = 400  # the route drawn on the map (the 'areas' message): at most this many of its points
WORLD_Z = 17                # the road geotiles' zoom (geotiles.Z)
WORLD_TILE_BYTES = 0.78e6   # a road geotile's content in the revisit cache (mean of 482, Baltimore 2026-10-29)
WORLD_TILE_S = 2.0          # ... and its build in a road process (rough)
MAX_WORLD_KM2 = 400.0       # (155 square miles, ~4,300 road geotiles, ~3.4 GB) a "world" area at most
SIZES = {"dem": 110e3, "img": 25e3, "cell": 120e3}      # bytes on disk (a cell: one layer's file) when the cache
                                                        # knows no better


PHASE_OF = {"geo": "world", "lidar": "world", "trees": "trees", "far": "far"}     # a step's kind -> what the list says

BUILT = ("geo", "trees", "far")     # the steps that build from what the others download
ASKS = ("cell", "dem", "fardem", "img")       # the steps that are done only with a server's answer

NO_SKYLINE = "without the skyline: with the ground round it the area would be too large"

NO_PHOTO = ""               # (prebuild_geo's answer for a tile short of its rock's photo alone: blockworker.NO_PHOTO)


PHOTO_WHY = "the cliffs' colour photo: "        # (Short's reasons: the photo's own step,
GREY_WHY = "a cliff without its colour photo"   # ... and each wall that waits for it)


def unavailable_msg(n, why=""):
    """The done area's note when n of its items could not be downloaded (MAX_FAILED_PASSES); why: the commonest
    reason (reason())."""
    return (f"{n} items unavailable ({why + '; ' if why else ''}no server had them in {MAX_FAILED_PASSES} tries): "
            "asked for again after an update, or with the app's --cache-areas")


class Short(Exception):
    """A step's data stored, but not all of it: its fallback's (a source down: the parquet files for Overture's tiles)
    or without an optional part (France's measured buildings). Counted done; the area asks for it again later (a
    pass after the backoff, as a failed item), and after MAX_FAILED_PASSES it is left as it is."""


def reason(err):
    """A short reason for an area's note: the error's host and what went wrong ("tiles.overturemaps.org not
    answering")."""
    host = getattr(err, "host", None) or ""
    if isinstance(err, Short):
        return str(err)
    if getattr(err, "area_why", None):      # (an error that says it itself: dem.Unpinned)
        what = err.area_why
    elif isinstance(err, netfetch.Offline):
        what = "offline"
    elif isinstance(err, netfetch.HostUnavailable):
        what = "not answering"
    elif isinstance(err, netfetch.PolicyDenied):
        what = "not allowed ahead of play"
    elif isinstance(err, netfetch.NotFound):
        what = "no data there"
    elif isinstance(err, (netfetch.Deferred, netfetch.RateLimited)):
        what = "busy"
    elif isinstance(err, netfetch.FetchError):
        what = "failed"
    else:
        return str(err)[:80] or type(err).__name__
    return f"{host} {what}" if host else what


def no_answer(err):
    """Did a download fail because its server was not reached (True: no connection, or its circuit breaker open after
    such failures), or did a server answer, if not with the data (False)? None: the error does not say. The request's
    error can be the cause or the context of the one raised."""
    for _ in range(6):
        if isinstance(err, netfetch.HostUnavailable) or type(err).__name__ == "Unpinned":      # (no list of files had)
            return True
        if isinstance(err, netfetch.FetchFailed):
            return err.status is None and not isinstance(err, netfetch.BadResponse)
        if isinstance(err, netfetch.FetchError):
            return False
        err = getattr(err, "__cause__", None) or getattr(err, "__context__", None)
        if err is None:
            return None
    return None


def pass_retry_s(n):
    """The wait before the next pass after n failed (or short) passes in a row (PASS_RETRY_MIN_S, x3 each, at most
    PASS_RETRY_S)."""
    k = min(max(0, int(n) - 1), 8)      # (x3 per pass: an integer power, exact; 3 ** 8 is past any cap)
    return min(PASS_RETRY_S, PASS_RETRY_MIN_S * (3 ** k))


def _mins(seconds):
    return f"{max(1, round(seconds / 60.0))} min"


def area_layers():
    import mapdata as mapdatamod
    return tuple(mapdatamod.LAYERS) + ("building_parts", "places")


def check_box(s, w, n, e):
    """(s, w, n, e) as floats, or ValueError: a box inside Web Mercator's latitudes, not crossing the antimeridian,
    MIN_KM2 .. MAX_KM2."""
    try:
        s, w, n, e = (float(v) for v in (s, w, n, e))
    except (TypeError, ValueError):
        raise ValueError("an area needs south, west, north and east in degrees") from None
    if not all(math.isfinite(v) for v in (s, w, n, e)) or not (-85.0 < s < n < 85.0) or not (-180.0 <= w < e <= 180.0):
        raise ValueError("that box is not on the map (or it crosses the 180th meridian)")
    km2 = fast._ef.area_km2(s, w, n, e)
    if km2 > MAX_KM2:
        raise ValueError(f"too large: {km2 / 2.59:,.0f} square miles; at most {MAX_KM2 / 2.59:,.0f}")
    if km2 < MIN_KM2:
        raise ValueError("too small")
    return s, w, n, e


def check_route(lats, lons, half):
    """(lats, lons, half) as lists and a float, or ValueError: 2 .. ROUTE_MAX_POINTS points on the map, a half width
    in ROUTE_HALF_M, a corridor of at most MAX_KM2."""
    try:
        lats = [float(v) for v in lats]
        lons = [float(v) for v in lons]
        half = float(half)
    except (TypeError, ValueError):
        raise ValueError("a route needs its points and a width") from None
    if len(lats) != len(lons) or len(lats) < 2:
        raise ValueError("no route: plan one with the GPS first")
    if len(lats) > ROUTE_MAX_POINTS:
        raise ValueError("that route has too many points")
    if not all(math.isfinite(v) and -85.0 < v < 85.0 for v in lats) or \
            not all(math.isfinite(v) and -180.0 <= v <= 180.0 for v in lons):
        raise ValueError("that route is not on the map")
    if not (math.isfinite(half) and ROUTE_HALF_M[0] <= half <= ROUTE_HALF_M[1]):
        raise ValueError(f"the width each side must be {ROUTE_HALF_M[0]:.0f} .. {ROUTE_HALF_M[1]:.0f} m")
    km2 = fast._ef.corridor_size(lats, lons, half)[1]
    if km2 > MAX_KM2:
        raise ValueError(f"too large: {km2 / 2.59:,.0f} square miles; at most {MAX_KM2 / 2.59:,.0f} (a narrower "
                         "width, or a shorter route)")
    return lats, lons, half


def route_bounds(route):
    """(s, w, n, e) round a route's corridor."""
    lats, lons, half = route["lat"], route["lon"], route["half"]
    dlat = half / 111_195.0
    dlon = half / (111_195.0 * max(0.01, dmath.cos(math.radians(max(abs(min(lats)), abs(max(lats)))))))
    return (max(-85.0, min(lats) - dlat), max(-180.0, min(lons) - dlon), min(85.0, max(lats) + dlat),
            min(180.0, max(lons) + dlon))


def preview(route):
    """At most ROUTE_PREVIEW_POINTS of a route's points (evenly by index, the ends kept): [[lat, lon], ...]."""
    n = len(route["lat"])
    step = max(1, math.ceil((n - 1) / (ROUTE_PREVIEW_POINTS - 1)))
    idx = list(range(0, n, step))
    if idx[-1] != n - 1:
        idx.append(n - 1)
    return [[round(route["lat"][i], 6), round(route["lon"][i], 6)] for i in idx]


def box_tiles(box):
    """tiles(z, ring) -> [(x, y)] of a box (area_tiles)."""
    s, w, n, e = box
    return lambda z, ring: fast._ef.area_tiles(s, w, n, e, z, ring)


def route_tiles(route):
    """tiles(z, ring) -> [(x, y)] of a route's corridor, in order along it (corridor_tiles)."""
    lats, lons, half = route["lat"], route["lon"], route["half"]
    return lambda z, ring: [(x, y) for x, y, _ in fast._ef.corridor_tiles(lats, lons, half, z, ring)]


MODES = {"data": ("data",), "world": ("data", "world", "scenery")}      # mode -> its phases, in order
DEFAULT_MODE = "data"


def check_mode(mode, server=None):
    """mode as given, or ValueError: one of MODES; "world" needs the revisit cache on and a server that pre-builds."""
    mode = str(mode or DEFAULT_MODE)
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    if "world" in MODES[mode]:
        import revisit
        if not revisit.ON or (server is not None and not hasattr(server, "prebuild_geo")):
            raise ValueError("building the world ahead needs the world cache (it is off)")
    return mode


def world_too_big(km2):
    return (f"too large to build the world ahead: {km2 / 2.59:,.0f} square miles; at most "
            f"{MAX_WORLD_KM2 / 2.59:,.0f} (or download its data only)")


def pinned_world(cache_dir, strict=False):
    """The revisit keys the saved areas' world phases built (their <id>.world lists): kept out of the revisit cache's
    trim (earthd.prune_own_caches). Never raises; strict: an OSError when a list cannot be read (a trim that would
    take a saved area's items for unpinned ones: revisitpack.live_prune), no areas folder still an empty set."""
    out = set()
    d = os.path.join(cache_dir, SUBDIR)
    try:
        names = os.listdir(d)
    except FileNotFoundError:
        return out
    except OSError:
        if strict:
            raise
        return out
    for n in names:
        if n.endswith(".world"):
            try:
                with open(os.path.join(d, n), encoding="utf-8") as f:
                    out.update(line.strip() for line in f if line.strip())
            except FileNotFoundError:       # (its area deleted since the listing)
                continue
            except OSError:
                if strict:
                    raise
                continue
    return out


def world_fuel_steps(geo_tiles):
    """The OpenStreetMap fuel cells the world phase's geotiles read (gasstations.station_cells, earthd.osm_fuel_cells'
    geo rule), in geotile order. A world build reads them from the cache only and is not kept while one is missing
    (gasstations.tile_sites faults), so the area fetches them before its geotiles (GitHub #917: the plan never
    fetched them, so every geotile with a station was thrown away)."""
    import gasstations
    import geotiles
    out = {}
    for gx, gy in geo_tiles:
        frame = geotiles.frame(gx, gy)
        for k in gasstations.station_cells(frame, geotiles.geobox(gx, gy), None):
            out[(int(k[0]), int(k[1]), int(k[2]))] = True
    return [("fuel", z, x, y) for z, x, y in out]


def plan_steps(tiles, hm_zooms, img_zoom, layers):
    """The download plan of an area (tiles(z, ring) -> its [(x, y)] at zoom z with ring more round them: box_tiles,
    route_tiles), in order: ("cell", z, x, y, layer) for the map data cells (with CELL_RING), ("dem", z, x, y) at the
    near terrain's zooms (hm_zooms(x6, y6) -> its zoom under that z6 tile) and DEM_ZOOMS_FAR, then ("img",
    IMG_PARENT_Z, x, y, zoom) squares at img_zoom and IMG_STEPS coarser. Deterministic."""
    if isinstance(tiles, tuple):        # (a box)
        tiles = box_tiles(tiles)
    out = []
    for x, y in tiles(CELL_Z, CELL_RING):
        for layer in layers:
            out.append(("cell", CELL_Z, x, y, layer))
    near = {}
    for x, y in tiles(6, 0):
        near.setdefault(hm_zooms(x, y), True)
    zooms = sorted(set(DEM_ZOOMS_FAR) | set(near), reverse=True)
    for z in zooms:
        for x, y in tiles(z, DEM_RING if z == min(DEM_ZOOMS_FAR) else 0):
            if z in DEM_ZOOMS_FAR or hm_zooms(x >> (z - 6), y >> (z - 6)) == z:
                out.append(("dem", z, x, y))
    for step in IMG_STEPS:
        zw = img_zoom - step
        for x, y in tiles(IMG_PARENT_Z, 0):
            out.append(("img", IMG_PARENT_Z, x, y, zw))
    return out


class Areas:
    """The saved areas of one server: the list, its store, the download thread. server: an earthd.Server (dem,
    mapdata, imagery, net, cache, live_busy, driving); notify(): something changed (the 'areas' message)."""

    def __init__(self, cache_dir, server, notify=None):
        fast.require(114, "areas")
        self.dir = os.path.join(cache_dir, SUBDIR)
        self.s = server
        self.notify = notify or (lambda: None)
        self.lock = threading.RLock()
        self.done_lock = threading.Lock()         # one line at a time in an area's .done list (_mark_done)
        self.world_lock = threading.RLock()     # (the .world lists' writes)
        self.areas = []                 # dicts (the store's fields + the runtime's)
        self.next_id = 1
        self.wake = threading.Event()
        self.far_scale = 1.0            # the building distance last heard from a game (set_far_scale)
        self.only = None                # areasonly.Runner: the areas made without a game (launcher.py --cache-areas)
        self.linz = threading.BoundedSemaphore(LINZ_RENDERS)
        self.closed = False
        self.current = None             # the area id the thread works on
        self.fast_id = None             # the area running fast (fast mode, above), or None
        self.pinned_bytes = None
        self.pin_at = -1e18
        self.sent_at = 0.0
        self._thread = None
        self._load()

    # --- the store ----------------------------------------------------------------------------------
    def _load(self):
        try:
            with open(os.path.join(self.dir, STORE), encoding="utf-8") as f:
                doc = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.warning("areas: %s unreadable (%s): no saved areas", STORE, e)
            return
        try:
            self.far_scale = min(4.0, max(0.1, float(doc.get("farScale", 1.0))))
        except (AttributeError, TypeError, ValueError):
            pass
        for a in doc.get("areas", []) if isinstance(doc, dict) else []:
            try:
                route = a.get("route")
                if route is not None:
                    lats, lons, half = check_route(route["lat"], route["lon"], route["half"])
                    route = {"lat": lats, "lon": lons, "half": half}
                    box = route_bounds(route)
                else:
                    box = check_box(a["s"], a["w"], a["n"], a["e"])
                self.areas.append({"id": str(a["id"])[:16], "name": str(a.get("name", ""))[:NAME_MAX], "route": route,
                                   "s": box[0], "w": box[1], "n": box[2], "e": box[3],
                                   "created": float(a.get("created", 0)), "paused": bool(a.get("paused")),
                                   "complete": bool(a.get("complete")), "total": int(a.get("total", 0)),
                                   "diskBytes": int(a.get("diskBytes", 0)), "done": 0, "state": "queued", "msg": "",
                                   "retry_at": 0.0, "mode": a.get("mode") if a.get("mode") in MODES else DEFAULT_MODE,
                                   "failedPasses": int(a.get("failedPasses", 0)),
                                   "unavailable": int(a.get("unavailable", 0)),
                                   "unreached": int(a.get("unreached", 0)),
                                   **{k: True for k in ("held", "scenery") if a.get(k) is True},
                                   "valid": str(a.get("valid", "")), "why": str(a.get("why", ""))[:120],
                                   "photos": [str(n) for n in a.get("photos") or ()]})
            except (KeyError, TypeError, ValueError):
                continue
        self.next_id = max([int(doc.get("next", 1))] + [int(a["id"][1:]) + 1 for a in self.areas
                                                         if a["id"][1:].isdigit()]) if isinstance(doc, dict) else 1
        for a in self.areas:
            a["state"] = "paused" if a["paused"] else "done" if a["complete"] else "queued"
            a["done"] = a["total"] if a["complete"] else 0
            if a["complete"] and a["unavailable"]:
                a["msg"] = unavailable_msg(a["unavailable"], a["why"])

    def _save(self):
        doc = {"v": STORE_VERSION, "next": self.next_id,
               **({"farScale": self.far_scale} if self.far_scale != 1.0 else {}),
               "areas": [{k: a[k] for k in ("id", "name", "s", "w", "n", "e", "created", "paused", "complete", "total",
                                            "diskBytes", "mode", "route", "failedPasses", "unavailable", "valid",
                                            "why", "photos", "held", "scenery", "unreached")
                          if k in a and (k != "route" or a[k] is not None)}
                         for a in self.areas]}
        try:
            os.makedirs(self.dir, exist_ok=True)
            p = os.path.join(self.dir, STORE)
            tmp = f"{p}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(doc, f, indent=1)
            os.replace(tmp, p)
        except OSError as e:
            log.warning("areas: not saved: %s", e)

    def _done_path(self, aid):
        return os.path.join(self.dir, f"{aid}.done")

    def _world_path(self, aid):
        return os.path.join(self.dir, f"{aid}.world")

    def _world_keys(self, aid):
        try:
            with open(self._world_path(aid), encoding="utf-8") as f:
                return [line.strip() for line in f if line.strip()]
        except OSError:
            return []

    def _write_world(self, aid, keys, before=()):
        """The area's pre-built tiles' revisit keys (pinned_world), the whole list at once (atomic). before: the keys of
        the list a running pass replaces, kept until it has seen every tile (stopped halfway, the tiles it had not come
        to would lose their pin)."""
        with self.lock:
            if not any(a["id"] == aid for a in self.areas):
                return                  # (deleted meanwhile)
        keys = list(dict.fromkeys([*list(keys), *before]))
        try:
            with self.world_lock:       # (fast mode: its geotiles' threads write it too)
                p = self._world_path(aid)
                tmp = f"{p}.{os.getpid()}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write("".join(k + "\n" for k in keys))
                os.replace(tmp, p)
        except OSError as e:
            log.warning("areas: %s world list not saved: %s", aid, e)

    def _done_set(self, aid):
        try:
            with open(self._done_path(aid), encoding="utf-8") as f:
                return {line.strip() for line in f if line.strip()}
        except OSError:
            return set()

    def _mark_done(self, aid, key):
        # (one at a time: on Windows two appends at once go to the same place, and one of the lines is lost)
        try:
            with self.done_lock:
                fd = os.open(self._done_path(aid), os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0),
                             0o644)
                try:
                    os.write(fd, (key + "\n").encode())
                finally:
                    os.close(fd)
        except OSError:
            pass

    # --- a done area's validity -----------------------------------------------------------------------
    @staticmethod
    def _chain_at(im, box, without=()):
        """The imagery chain's names that count for the box (imagery.place_chain), those of `without` left out."""
        import imagery as imagerymod
        s, w, n, e = box
        wide = (e - w) % 360.0
        return imagerymod.place_chain([src.name for src in im.chain if src.name not in without], (s + n) / 2,
                                      w + wide / 2, max(n - s, wide) / 2)

    @staticmethod
    def _unasked(a):
        """The photo sources that joined the chain after area a was saved ("photos": the ones its estimate had): never
        downloaded for it, so an update starts no large download the player was not shown (New Zealand's photos,
        2026-12-28). Saving the area anew takes them."""
        import imagery as imagerymod
        return tuple(n for n in imagerymod.PLACE_KEYED if n not in (a.get("photos") or ()))

    def validity(self, a):
        """The stamp of what decides whether area a's files, once done, are still the ones this server reads and
        fetches: the code's key (revisit.code_key: every update, the build switches), where the map data's cells live
        (each layer's folder: the pipeline and layer versions, the map source and its format, the release), the CIP
        build's release (its cells answer for the map data), the measured buildings' folder, and the area's own plan
        inputs: the imagery chain and its zoom there, and the DEM zoom under each of its z6 tiles (Mapterhorn's file
        list). A done area whose stamp is another is walked again (recheck): what is on disk is counted, the rest
        fetched (GitHub #1573: a route done before 1.10 stayed done after it, its road cells in a folder 1.10 no
        longer reads, so driving it downloaded and built everything).
        Only what is decided when the server starts: not the player's settings (they come with the mod's messages,
        after the start) nor the weekly data builds a run picks later (OSM tags, rails, lanes): a "world" area's
        geotiles are checked against their own keys, which hold those, at every pass (geo_prebuilt), and a stamp
        holding them would walk every done world area at every start. None while an input is not decided yet (the
        code key, Mapterhorn's file list not had yet): no re-check then. Deterministic (sorted JSON); never raises;
        takes no lock of this class (it reads the map data's and the DEM's)."""
        import hashlib
        import dem as demmod
        mode = a.get("mode", DEFAULT_MODE)
        parts = {"store": STORE_VERSION, "mode": mode}
        if a.get("scenery"):
            parts["scenery"] = [bool(v) for v in self._scenery()]
        try:
            import revisit
            parts["code"] = revisit.code_key()
        except Exception:
            return None
        md = self.s.mapdata
        if md is not None and hasattr(md, "path"):
            import mapcells
            root = getattr(md, "cache_dir", "") or ""
            parts["layout"] = [os.path.relpath(md.path(mapcells.CellKey(CELL_Z, 0, 0), ly), root).replace(os.sep, "/")
                               for ly in area_layers()]
            cip = getattr(md, "cip", None)
            parts["cip"] = getattr(cip, "release", None) if cip is not None else None
            for name in MEASURED:
                src = getattr(md, name, None)
                parts[name] = os.path.basename(src.dir) if src is not None and getattr(src, "dir", None) else None
            src = getattr(md, "hklamps", None)
            parts["hklamps"] = os.path.basename(src.dir) if src is not None and getattr(src, "dir", None) else None
        box = (a["s"], a["w"], a["n"], a["e"])
        tiles = route_tiles(a["route"]) if a.get("route") else box_tiles(box)
        try:
            hm = self._hm_zooms(box, strict=True)
            if hm is None:
                return None
            parts["dem_release"] = demmod.pinned_release()
            parts["dem"] = [hm(x, y) for x, y in tiles(6, 0)]
            im = self.s.imagery
            parts["img"] = ([self._chain_at(im, box, self._unasked(a)), self._img_zoom(box)] if im is not None
                            and hasattr(im, "chain") else None)
            rock = self._rock()
            if rock is not None:        # (only with the rock on: the other areas' stamps stay)
                parts["rock"] = [rock[0].name, rock[1]]
        except Exception as e:      # (an input that cannot be read now: not decided)
            log.debug("areas: %s stamp: %s: %s", a.get("id"), type(e).__name__, e)
            return None
        return hashlib.sha1(json.dumps(parts, sort_keys=True, default=repr).encode()).hexdigest()[:20]

    def recheck(self):
        """Done areas whose stamp (validity) is not this server's: queued again, to be walked, their imagery squares'
        list (<id>.done) dropped (a square is looked at again: its tiles on disk are counted, the rest fetched), their
        failed passes started again; the note says why. In a run the player asked for (--cache-areas) one
        done but for unavailable items gets one more pass. An area whose stamp is not decided yet is left for the next
        call. True when every done area has been looked at (the download thread calls it until then, lazily: before
        it picks an area, not at the server's start alone)."""
        with self.lock:
            todo = [a for a in self.areas if a["complete"] and not a.get("_checked")]
        stamps = [(a, self.validity(a)) for a in todo]      # (no lock held: validity reads the map data's)
        changed = False
        with self.lock:
            for a, v in stamps:
                if v is None or a not in self.areas:
                    continue
                a["_checked"] = True
                if not a["complete"]:
                    continue
                if a.get("valid") == v:
                    # (what no server had is asked for again when the player starts a run without the game: one more
                    # pass. Not at every start: a held area would never be done, and every close would start a run)
                    if a["unavailable"] and self.only is not None and self.only.asked:
                        a["complete"], a["retry_at"], a["unavailable"] = False, 0.0, 0
                        a["failedPasses"] = MAX_FAILED_PASSES - 1
                        if not a["paused"]:
                            a["state"], a["msg"] = "queued", ""
                        changed = True
                    continue
                log.info("areas: %s was done with other cache formats or plan inputs (an update): checked again",
                         a["id"])
                a["complete"], a["retry_at"], a["failedPasses"], a["unavailable"] = False, 0.0, 0, 0
                a["_again"] = True
                try:
                    os.remove(self._done_path(a["id"]))
                except OSError:
                    pass
                if not a["paused"]:
                    a["state"], a["msg"] = "queued", "checking again: the app or its data changed since it was done"
                changed = True
            if changed:
                self._save()
            left = any(a["complete"] and not a.get("_checked") for a in self.areas)
        if changed:
            self.pin_at = -1e18
            self._changed(force=True)
        return not left

    # --- the plan and its estimate ----------------------------------------------------------------------
    def _hm_zooms(self, box, strict=False):
        """x6, y6 -> the near terrain's DEM zoom there (earthd.new_anchor's, capped where Mapterhorn has less).
        strict: None when the DEM has a file list to read and it cannot be had now (validity: not decided)."""
        import dem as demmod
        lat = (box[0] + box[2]) / 2
        hm = demmod.zoom_for(lat, 1.25, demmod.FINE_ZOOM)
        own = hasattr(self.s.dem, "_coverage")
        try:        # (Mapterhorn's file list: on disk, read again weekly; None when it cannot be had)
            cov = self.s.dem._coverage() if own else demmod.cached_coverage()
        except Exception:
            cov = None
        if strict and own and cov is None:
            return None

        def zoom(x6, y6):
            cap = cov.get((x6, y6), demmod.GLOBAL_ZOOM) if cov is not None else demmod.GLOBAL_ZOOM
            return max(demmod.GLOBAL_ZOOM, min(hm, cap))
        return zoom

    def _rock(self):
        """(source, zoom) of the photo the cliffs' rock takes its hue from (earthd.Server.rock_photo), None with the
        rock off or no such source in the chain."""
        rock, im = getattr(self.s, "rock_photo", ()), self.s.imagery
        if not rock or im is None:
            return None
        import imagery as imagerymod
        src = next((src for src in im.chain if imagerymod.store_of(src) == rock[0]), None)
        return (src, rock[1]) if src is not None else None

    def _rock_steps(self, tiles):
        """("rock", z, x, y): the rock's photo tiles the walls in an area read, with the hue's margin round them
        (cliffcolors.rock_tiles). Steps of their own: the imagery squares stop at the first source with photos, so under
        aerial ground they never ask for this one."""
        rock = self._rock()
        if rock is None:
            return []
        import cliffcolors
        import geotiles
        n = 1 << rock[1]
        return [("rock", rock[1], x, y) for x, y in dict.fromkeys(
            (x % n, y) for cx, cy in tiles(CELL_Z, 0)
            for x, y in cliffcolors.rock_tiles(*geotiles.info(cx, cy, CELL_Z)[2:]))]

    def _fetch_rock(self, key):
        """One tile of the rock's photo (its whole pack: one request). There is none there (404): remembered, the rock
        stays neutral. It cannot be had: Short, the area goes on without it."""
        im = self.s.imagery
        try:
            for _ in range(2):              # (a damaged one is asked for once more, then remembered as missing)
                im.raw(*key, kind="predownload")
                if im.photo_settled(key):
                    return
        except Exception as e:
            err = e.__context__ if type(e).__name__ == "ImageryError" and e.__context__ is not None else e
            if not isinstance(err, netfetch.PolicyDenied) and (getattr(e, "deferred", False) or isinstance(
                    err, (netfetch.Deferred, netfetch.RateLimited, netfetch.Offline, netfetch.BudgetExceeded))):
                raise
            raise Short(f"{PHOTO_WHY}{reason(err)}") from e
        raise Short(PHOTO_WHY + "not readable")

    def _wall_waits(self, gx, gy):
        """Is a photo tile that geotile (gx, gy)'s rock reads still to come?"""
        rock = self._rock()
        if rock is None:
            return False
        import cliffcolors
        import geotiles
        src, z = rock
        return not all(self.s.imagery.on_disk_or_missing((src, z, x % (1 << z), y))
                       for x, y in cliffcolors.rock_tiles(*geotiles.info(gx, gy)[2:]))

    def _img_zoom(self, box):
        import imagery as imagerymod
        return imagerymod.zoom_for((box[0] + box[2]) / 2, IMG_TEXEL_M)

    def phase_steps(self, phase, box, route=None):
        """The steps of one phase of an area's job ("data": plan_steps) for a box, or a route's corridor (box: its
        bounds)."""
        tiles = route_tiles(route) if route is not None else box_tiles(box)
        if phase == "data":
            import decisions    # (the shared decision archives' blocks first: one request a ~60 km2 block)
            dec = ([("dec", decisions.BLOCK_Z, x, y) for x, y in tiles(decisions.BLOCK_Z, 0)]
                   if decisions.enabled() and self.s.mapdata is not None and getattr(self.s, "grading", False)
                   else [])
            return dec + plan_steps(tiles, self._hm_zooms(box), self._img_zoom(box),
                                    area_layers() if self.s.mapdata is not None else ()) \
                + self._optional_steps(tiles) + self._rock_steps(tiles)
        if phase == "world":
            # the road heights' lidar first: a road build waits only seconds for it (roadz.gap_answers) and a cell it
            # had to give up on keeps no geotile for the rest of the server's run
            prov = roadz.PROVIDER
            lidar = [("lidar", CELL_Z, x, y) for x, y in tiles(CELL_Z, CELL_RING)
                     if prov is not None and prov.lidar_wanted((CELL_Z, x, y))]
            geo = [("geo", WORLD_Z, x, y) for x, y in tiles(WORLD_Z, 0)]
            md = self.s.mapdata
            fuel = (world_fuel_steps((st[2], st[3]) for st in geo)
                    if md is not None and getattr(self.s, "gas_stations", False)
                    and hasattr(md, "osm_fuel_cached") else [])
            return lidar + fuel + geo
        if phase == "scenery":
            import areascenery
            trees, far = self._scenery()
            far = far and self._skyline_fits(box, route)
            cells, build = areascenery.steps(
                box, route, lambda b, r: route_tiles(r) if r is not None else box_tiles(b), self.far_scale, trees, far)
            if self.s.mapdata is None or not cells:
                return build
            have = set(tiles(CELL_Z, CELL_RING))        # (the data phase has them)
            hm = self._hm_zooms(box)
            dem = {st[1:] for st in plan_steps(tiles, hm, 0, ()) if st[0] == "dem"}
            return [st for st in cells if (st[2], st[3]) not in have] \
                + [st for st in areascenery.height_steps(build, hm) if st[1:] not in dem] + build
        raise ValueError(f"unknown area phase {phase!r}")

    def _scenery(self):
        """(trees, far buildings): what of an area's scenery this server can build ahead. An area has the phase when it
        was saved with it ("scenery"): one saved before gets no download and no disk use its estimate did not show, as
        with a new photo source (_unasked). Saving the area anew takes it."""
        s = self.s
        far_ok = getattr(s, "far_geo_ok", None)
        return (hasattr(s, "prebuild_trees") and getattr(s, "veg", None) is not None,
                hasattr(s, "prebuild_far") and far_ok is not None and bool(far_ok()))

    def _far_ground(self, box, route):
        """(box, route) with the ground round it whose map cells and heights its far buildings read (the horizon ring,
        a few coarse tiles, left out)."""
        import areascenery
        return areascenery.grown(box, route, max(
            [m for k, m in areascenery.reach(self.far_scale).items() if k != "bldhz"], default=0.0))

    def _skyline_fits(self, box, route):
        """Is an area with the ground its skyline reads (_far_ground) within the size an area may have (MAX_KM2)? A
        route of 400 km, 1 km wide, would download 4,240 km2."""
        box, route = self._far_ground(box, route)
        return (fast._ef.area_km2(*box) if route is None else
                fast._ef.corridor_size(route["lat"], route["lon"], route["half"])[1]) <= MAX_KM2

    def _far_cells(self, a):
        """Area a's _far_ground as map data cells (CELL_Z), [] when it is made without its skyline (kept per building
        distance)."""
        if not a.get("scenery"):
            return []
        if a.get("_far", (None,))[0] != self.far_scale:
            box = (a["s"], a["w"], a["n"], a["e"])
            b, r = self._far_ground(box, a["route"])
            tiles = route_tiles(r) if r is not None else box_tiles(b)
            a["_far"] = self.far_scale, ([(CELL_Z, x, y) for x, y in tiles(CELL_Z, 1)]
                                         if self._skyline_fits(box, a["route"]) else [])
        return a["_far"][1]

    def _note_of(self, a):
        """Area a's note, with the skyline it is made without."""
        no_sky = ((a["complete"] or a["state"] == "running") and a.get("scenery") and self._scenery()[1]
                  and not self._far_cells(a))
        return "; ".join(t for t in (a["msg"], NO_SKYLINE if no_sky else "") if t)

    def set_far_scale(self, scale):
        """The game's building distance (earthd.Connection.set_graphics): how far round an area its far buildings are
        built from now on."""
        scale = float(scale)
        if scale != self.far_scale:
            with self.lock:
                self.far_scale = scale
                if self.areas:
                    self._save()

    def _optional_steps(self, tiles):
        """The data phase's optional per-cell records (after the cells), each a step of its own so one that cannot be
        had is asked again later without holding the cell's map data: the OSM road tags joined into the roads at their
        decode ("osmtags", CELL_Z, x, y: the run's weekly tag shard tile; a tag host down left the roads cell done
        without them), the measured buildings for the buildings cells in France ("bdtopo") and Hong Kong ("hkbuildings";
        GitHub #1573: asked inside the buildings cell's step at a kind the WFS's policy refused, and that never told
        the area) and Hong Kong's street lamps for the infrastructure cells there ("hklamps": the world tiles' lamps,
        asked inside the infrastructure cell's step before GitHub #1573)."""
        md = self.s.mapdata
        if md is None:
            return []
        import mapcells
        out = []
        layers = area_layers()
        if "roads" in layers and hasattr(md, "osm_tags_predownload"):
            out += [("osmtags", CELL_Z, x, y) for x, y in tiles(CELL_Z, CELL_RING)]
        for name in MEASURED:
            src = getattr(md, name, None)
            if src is not None and "buildings" in layers:
                out += [(name, CELL_Z, x, y) for x, y in tiles(CELL_Z, CELL_RING)
                        if src.wanted(mapcells.CellKey(CELL_Z, x, y))]
        src = getattr(md, "hklamps", None)
        if src is not None and "infrastructure" in layers:
            out += [("hklamps", CELL_Z, x, y) for x, y in tiles(CELL_Z, CELL_RING)
                    if src.wanted(mapcells.CellKey(CELL_Z, x, y))]
        return out

    def steps(self, box, mode=DEFAULT_MODE, route=None, scenery=True):
        """Every step of an area's job: its mode's phases in order (scenery False: an area saved without that one)."""
        out = []
        for phase in MODES[mode]:
            if scenery or phase != "scenery":
                out += self.phase_steps(phase, box, route)
        return out

    def _present(self, step, done_imgs=None):
        """Is a step's data on disk already (no network; but a world tile near Germany, with its junction signs on,
        fetches Germany's border data once: geo_prebuilt's key names it, earthd.Server.geo_content_key)?"""
        kind = step[0]
        if kind == "dec":
            import decisions
            return decisions.region_block_present(self.s.cache_dir, self.s.mapdata.versions(), step[2], step[3])
        if kind == "cell":
            import mapcells
            return self.s.mapdata.has(mapcells.CellKey(step[1], step[2], step[3]), step[4])
        if kind == "dem":
            return self.s.dem.has(step[1], step[2], step[3])
        if kind == "fardem":
            import areascenery
            return next(areascenery.heights(self.s.dem, *step[1:4]), None) is None
        if kind == "geo":
            return self.s.geo_prebuilt(step[2], step[3]) is not None
        if kind in ("trees", "far"):
            return False                # (their keys are made in the road processes: a step there finds what is kept)
        if kind == "lidar":
            return roadz.PROVIDER is None or roadz.PROVIDER.lidar_on_disk(step[1:4])
        if kind in MEASURED:
            import mapcells
            return getattr(self.s.mapdata, kind).on_disk(mapcells.CellKey(step[1], step[2], step[3]))
        if kind == "hklamps":
            import mapcells
            return self.s.mapdata.hklamps.on_disk(mapcells.CellKey(step[1], step[2], step[3]))
        if kind == "osmtags":
            import mapcells
            return self.s.mapdata.osm_tags_on_disk(mapcells.CellKey(step[1], step[2], step[3]))
        if kind == "fuel":
            cached = getattr(self.s.mapdata, "osm_fuel_cached", None)
            if cached is None:
                return True
            import mapcells
            return cached(mapcells.CellKey(step[1], step[2], step[3])) is not None
        if kind == "rock":
            rock = self._rock()
            return rock is None or self.s.imagery.photo_settled((rock[0], *step[1:4]))
        return done_imgs is not None and img_key(step) in done_imgs

    def plan(self, s, w, n, e, mode=DEFAULT_MODE):
        """The confirm box's estimate of a new area: {ok, km2, items, missing, downloadBytes, diskBytes, seconds, days,
        hosts [[host, requests, days]], excluded [source names], worldTiles, worldMissing, error?}. No network, but a
        box near Germany, with its junction signs on, fetches Germany's border data once (_present's world tiles)."""
        try:
            box = check_box(s, w, n, e)
            mode = check_mode(mode, self.s)
        except ValueError as err:
            return {"ok": False, "error": str(err)}
        km2 = fast._ef.area_km2(*box)
        if "world" in MODES[mode] and km2 > MAX_WORLD_KM2:
            return {"ok": False, "error": world_too_big(km2)}
        return self._estimate(self.steps(box, mode), km2)

    def plan_route(self, lats, lons, half, mode=DEFAULT_MODE):
        """plan() for a route's corridor (half: its half width, m), with its length "km" too."""
        try:
            lats, lons, half = check_route(lats, lons, half)
            mode = check_mode(mode, self.s)
        except ValueError as err:
            return {"ok": False, "error": str(err)}
        route = {"lat": lats, "lon": lons, "half": half}
        length, km2 = fast._ef.corridor_size(lats, lons, half)
        if "world" in MODES[mode] and km2 > MAX_WORLD_KM2:
            return {"ok": False, "error": world_too_big(km2)}
        out = self._estimate(self.steps(route_bounds(route), mode, route), km2)
        out["km"] = round(length / 1000.0, 2)
        return out

    def _estimate(self, steps, km2):
        im = self.s.imagery
        sizes = self._sizes()
        req = {}
        missing = {"cell": set(), "layer": 0, "dem": 0, "img": 0, "fuel": 0, **{n: 0 for n in MEASURED},
                   "hklamps": 0, "osmtags": 0, "rock": 0}
        dl = disk = 0.0
        for st in steps:
            if st[0] == "cell":
                if not self._present(st):
                    missing["cell"].add(st[1:4])
                    missing["layer"] += 1
            elif st[0] in ("dem", "fardem"):
                if not self._present(st):
                    missing["dem"] += 1
                    req["tiles.mapterhorn.com"] = req.get("tiles.mapterhorn.com", 0) + 1
                    dl += sizes["dem"]
            elif st[0] == "fuel":       # (OpenStreetMap's fuel stations: a few range reads a cell, ~25 KB)
                if not self._present(st):
                    missing["fuel"] += 1
                    req["data.openstreetmap.us"] = req.get("data.openstreetmap.us", 0) + 3
                    dl += 25e3
            elif st[0] == "osmtags":    # (the OSM road tags: one shard tile for many cells, ~0.1 MB; counted per cell)
                if not self._present(st):
                    missing["osmtags"] += 1
                    dl += 2e4
            elif st[0] in MEASURED:     # (the measured buildings: a page or two a cell, ~0.3 MB)
                if not self._present(st):
                    missing[st[0]] += 1
                    host = MEASURED[st[0]][1]
                    req[host] = req.get(host, 0) + 1
                    dl += 3e5
            elif st[0] == "hklamps":    # (Hong Kong's street lamps: a page or two a cell, ~30 KB on the wire)
                if not self._present(st):
                    missing["hklamps"] += 1
                    req["portal.csdi.gov.hk"] = req.get("portal.csdi.gov.hk", 0) + 2
                    dl += 6e4
        cells = len(missing["cell"])
        if cells:
            req["overturemaps-us-west-2.s3.us-west-2.amazonaws.com"] = cells * 4     # (a few range reads a cell)
        n_layers = max(1, len(area_layers()))
        disk = dl + missing["layer"] * sizes["cell"] + cells * RAW_PER_CELL
        dl += missing["layer"] * MAPDATA_DL_BYTES / n_layers
        excluded = set()
        rock, packs = self._rock(), set()       # packs: the rock's photo packs the ground's squares fetch already

        def pack_of(src, z, x, y):
            return store_of(src), z, x >> src.pack, y >> src.pack
        if im is not None:
            from imagery import store_of
            for st in steps:
                if st[0] != "img":
                    continue
                for src, keys in im.predownload_sources(st[1], st[2], st[3], st[4], fetch_probes=False,
                                                        excluded=excluded):
                    host = netfetch.host_of(src.url)
                    todo = [k for k in keys if not im.on_disk_or_missing(k)]
                    cost = im.predownload_cost(src, todo) if todo else None
                    if cost is not None:
                        n, asks, fetched, kept = cost
                        if n:
                            req[host] = req.get(host, 0) + asks
                            missing["img"] += n
                            dl += fetched
                            disk += kept
                        elif not any(im.on_disk(k) for k in keys):
                            continue            # (none of its photos here: the next source's)
                    elif todo:
                        req[host] = req.get(host, 0) + math.ceil(len(todo) / 4 ** src.export)
                        missing["img"] += len(todo)
                        dl += len(todo) * sizes.get(src.name, sizes["img"])
                        disk += len(todo) * sizes.get(src.name, sizes["img"])
                        if rock is not None and store_of(src) == store_of(rock[0]):
                            packs.update(pack_of(*k) for k in todo)
                    break
            for st in steps:            # (the rock's photo: a request writes a whole pack)
                if st[0] != "rock" or self._present(st):
                    continue
                src, p = rock[0], pack_of(rock[0], *st[1:4])
                missing["rock"] += 1
                if p not in packs:
                    packs.add(p)
                    host = netfetch.host_of(src.url)
                    req[host] = req.get(host, 0) + 1
                    size = 4 ** src.pack * sizes.get(store_of(src), sizes["img"])
                    dl += size
                    disk += size
        geo = [st for st in steps if st[0] == "geo"]
        geo_missing = sum(1 for st in geo if not self._present(st))
        disk += geo_missing * WORLD_TILE_BYTES
        scenery = 0.0                   # (all of it: what is kept already is not known here, _present)
        if any(st[0] in ("trees", "far") for st in steps):
            import areascenery
            for st in steps:
                if st[0] in ("trees", "far"):
                    cost = areascenery.COST[st[4] if st[0] == "far" else "trees"]
                    scenery += cost[0]
                    disk += cost[1]
        n_req = sum(req.values())
        hosts = []
        days = 0.0
        for host, r in sorted(req.items(), key=lambda kv: -kv[1]):
            p = self.s.net.policy(host) if self.s.net is not None else netfetch.DEFAULT_POLICY
            cap = (p.daily_budget or p.daily_hard)
            d = r / (netfetch.PREDOWNLOAD_SHARE * cap) if cap else 0.0
            days = max(days, d)
            hosts.append([host, int(r), round(d, 2)])
        seconds = n_req * REQUEST_S + cells * CELL_S + geo_missing * WORLD_TILE_S + scenery
        return {"ok": True, "km2": round(km2, 2), "items": len(steps),
                "missing": missing["layer"] + missing["dem"] + missing["img"] + missing["fuel"]
                + sum(missing[n] for n in MEASURED) + missing["hklamps"] + missing["osmtags"] + missing["rock"],
                "downloadBytes": int(dl), "diskBytes": int(disk), "seconds": int(seconds), "days": round(days, 2),
                "hosts": hosts, "excluded": sorted(excluded), "worldTiles": len(geo), "worldMissing": geo_missing}

    def _sizes(self):
        """Average bytes a file of each kind takes in this cache (the estimate), else SIZES."""
        out = dict(SIZES)
        cache = self.s.cache
        if cache is None or not getattr(cache, "ready", False):
            return out
        sums = {}
        for k, b in cache.sizes():
            parts = k.split("/", 2)
            if len(parts) < 3 or not b:
                continue
            group = "dem" if parts[0] == "dem" else parts[1] if parts[0] == "imagery" else \
                "cell" if parts[0] == "mapdata" and parts[1].startswith("v") else None
            if group is None:
                continue
            t = sums.setdefault(group, [0, 0])
            t[0] += b
            t[1] += 1
        for g, (b, c) in sums.items():
            if c >= 20:
                out[g] = b / c
        return out

    # --- the list ---------------------------------------------------------------------------------
    def add(self, s, w, n, e, name="", mode=DEFAULT_MODE, fast=False, hold=False):
        """A new saved area (its download starts in the background; fast: in fast mode; hold: held). (True,
        area id) or (False, why)."""
        try:
            box = check_box(s, w, n, e)
            mode = check_mode(mode, self.s)
        except ValueError as err:
            return False, str(err)
        return self._fast_after(self._add(box, None, self.plan(*box, mode=mode), name, mode, hold),
                                fast and not hold)

    def add_route(self, lats, lons, half, name="", mode=DEFAULT_MODE, fast=False, hold=False):
        """A new saved route (its corridor: half m each side; fast: in fast mode; hold: held). (True, area id)
        or (False, why)."""
        try:
            lats, lons, half = check_route(lats, lons, half)
            mode = check_mode(mode, self.s)
        except ValueError as err:
            return False, str(err)
        route = {"lat": lats, "lon": lons, "half": half}
        return self._fast_after(self._add(route_bounds(route), route, self.plan_route(lats, lons, half, mode), name,
                                          mode, hold), fast and not hold)

    def _fast_after(self, res, fast):
        if fast and res[0]:
            self.command(res[1], "fast")
        return res

    def _add(self, box, route, est, name, mode=DEFAULT_MODE, hold=False):
        if not est.get("ok"):
            return False, est.get("error") or "no estimate"
        short = self._disk_room(est.get("diskBytes", 0))
        if short:
            return False, short
        with self.lock:
            cap = self.s.cache.cap if self.s.cache is not None else 0
            pinned = self.pinned_bytes or sum(a["diskBytes"] for a in self.areas)
            if cap and pinned + est.get("diskBytes", 0) > PIN_SHARE * cap:
                return False, (f"not enough room: the saved areas would hold {(pinned + est['diskBytes']) / 1e9:.1f} GB "
                               f"of the {cap / 1e9:.0f} GB cache (raise Download cache size in the settings)")
            aid = f"a{self.next_id}"
            self.next_id += 1
            label = str(name or "").strip()[:NAME_MAX] or f"{'Route' if route else 'Area'} {aid[1:]}"
            self.areas.append({"id": aid, "name": label, "route": route, "s": box[0], "w": box[1], "n": box[2],
                               "e": box[3],
                               "created": time.time(), "paused": False, "complete": False, "total": est.get("items", 0),
                               "diskBytes": est.get("diskBytes", 0), "done": 0, "state": "queued", "msg": "",
                               "retry_at": 0.0, "mode": mode, "photos": self._photos_asked(),
                               **({"held": True} if hold else {}),
                               **({"scenery": True} if "scenery" in MODES[mode] and any(self._scenery()) else {})})
            self._save()
        self.pin_at = -1e18
        self.wake.set()
        self._changed(force=True)
        return True, aid

    def _photos_asked(self):
        """What a new area's "photos" says (_unasked): the chain's sources of imagery.PLACE_KEYED."""
        import imagery as imagerymod
        chain = getattr(self.s.imagery, "chain", None) or ()
        return [src.name for src in chain if src.name in imagerymod.PLACE_KEYED]

    def _disk_room(self, need):
        """None, or why an area needing `need` bytes is refused for the disk: with no cache cap ("0: no limit") nothing
        else bounds the saved areas, whose files the cache never evicts, so the area must fit in the disk's free space
        less the cache's own free reserve (cache.DISK_RESERVE_*: players' disks filled up, ~19k ENOSPC errors in the
        first week's telemetry). Areas no longer have a count limit (PR #1264)."""
        c = self.s.cache
        if c is None or c.cap or not need:
            return None
        import cache as cachemod
        try:
            du = c.disk_usage(c.root)
        except (OSError, AttributeError):
            return None
        reserve = min(cachemod.DISK_RESERVE_MAX, max(cachemod.DISK_RESERVE_MIN, du.total * cachemod.DISK_RESERVE_SHARE))
        if need > du.free - reserve:
            return (f"not enough room: the area needs {need / 1e9:.1f} GB and the disk has "
                    f"{max(0.0, du.free - reserve) / 1e9:.1f} GB to spare (free some space or pick a smaller area)")
        return None

    def command(self, aid, op):
        """pause / resume / delete an area (delete: it stops, its data stays in the cache, unpinned). True if done."""
        with self.lock:
            a = next((x for x in self.areas if x["id"] == aid), None)
            if a is None or op not in ("pause", "resume", "delete", "fast", "slow", "hold"):
                return False
            if op == "fast":
                if a["complete"]:
                    return False
                self.fast_id = aid
                if self.only is None or not self.only.alone():      # (a game is there: held, it would only be paused)
                    a.pop("held", None)
                a["paused"], a["retry_at"], a["state"], a["msg"] = False, 0.0, "queued", ""
            elif op == "slow":
                if self.fast_id == aid:
                    self.fast_id = None
            elif op == "hold":
                if a["complete"]:
                    return False
                a["held"], a["paused"], a["state"], a["msg"] = True, False, "queued", ""
            elif op == "pause":
                a["paused"], a["state"], a["msg"] = True, "paused", ""
            elif op == "resume":
                a.pop("held", None)
                a["paused"], a["complete"], a["retry_at"], a["state"], a["msg"] = False, False, 0.0, "queued", ""
                a["failedPasses"], a["unavailable"] = 0, 0      # (asked again: the unavailable items get new tries)
            else:
                self.areas.remove(a)
                for p in (self._done_path(aid), self._world_path(aid)):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            if op in ("pause", "delete", "hold") and self.fast_id == aid:
                self.fast_id = None
            self._save()
        if op == "delete":
            self.pin_at = -1e18
        self._fast_server()
        self.wake.set()
        self._changed(force=True)
        return True

    def waits(self, a):
        """Is area a held, and the game there (or may be: not a run without it)?"""
        return bool(a.get("held")) and (self.only is None or not self.only.alone())

    def is_fast(self, a):
        return self.fast_id is not None and a is not None and a["id"] == self.fast_id

    def _fast_server(self):
        """The server's side of fast mode (its own road processes, every core) on while an area runs fast."""
        hook = getattr(self.s, "fast_precache", None)
        if hook is not None:
            try:
                hook(self.fast_id is not None)
            except Exception:
                log.exception("areas: fast mode's server side")

    def _fast_end(self, a, why):
        """An area that ran fast stopped (done, waiting, paused): fast mode ends."""
        with self.lock:
            if not self.is_fast(a):
                return
            self.fast_id = None
        log.info("areas: %s fast mode ends (%s)", a["id"], why)
        self._fast_server()
        self._changed(force=True)

    def message(self):
        """The 'areas' message's fields. A queued area with no note of its own, while another one runs, says so (one
        area downloads at a time)."""
        with self.lock:
            cur = next((x for x in self.areas if x["id"] == self.current), None)

            def shown(a):
                return dict({k: a[k] for k in ("id", "name", "s", "w", "n", "e", "state", "done", "total", "mode")},
                            msg=note(a), **({"state": "paused", "held": True} if not a["complete"] and self.waits(a)
                                            else {"phase": a["_phase"]} if a["state"] == "running" and a.get("_phase")
                                            else {}))

            def note(a):
                if self.waits(a) and not a["complete"]:
                    return ""
                if a["state"] == "queued" and not a["msg"] and cur is not None and cur is not a:
                    return f"waiting for {cur['name']} (one at a time)"
                return self._note_of(a)
            out = {"areas": [dict(shown(a),
                                  **({"route": self._preview(a), "half": a["route"]["half"]} if a["route"] else {}))
                             for a in self.areas]}
        if self.pinned_bytes is not None:
            out["pinnedBytes"] = int(self.pinned_bytes)
        out["fast"] = self.fast_id or ""
        return out

    def progress(self):
        """[{id, name, state, msg, done, total, paused, complete, checked}] of the areas (areasonly.Runner)."""
        with self.lock:
            return [dict({k: a[k] for k in ("id", "name", "state", "done", "total", "paused", "complete")},
                         msg=self._note_of(a), checked=bool(a.get("_checked")), phase=a.get("_phase"),
                         later=bool(a.get("_later")))
                    for a in self.areas]

    @staticmethod
    def _preview(a):
        """A route area's points for the map (computed once)."""
        if "_preview" not in a:
            a["_preview"] = preview(a["route"])
        return a["_preview"]

    def _changed(self, force=False):
        now = time.monotonic()
        if force or now - self.sent_at >= STATUS_S:
            self.sent_at = now
            try:
                self.notify()
            except Exception:
                pass

    # --- pins -------------------------------------------------------------------------------------
    def boxes(self):
        """The saved areas' boxes with their ring of map data cells (what the plan reads); routes not."""
        pad = CELL_RING * 360.0 / (1 << CELL_Z)
        with self.lock:
            return [(max(-85.0, a["s"] - pad), max(-180.0, a["w"] - pad), min(85.0, a["n"] + pad),
                     min(180.0, a["e"] + pad)) for a in self.areas if not a["route"]]

    def cover(self):
        """The saved routes' map data cells (CELL_Z, with CELL_RING: what the plan reads) as (z, x, y) tiles."""
        with self.lock:
            routes = [a for a in self.areas if a["route"]]
        out = set()
        for a in routes:
            if "_cover" not in a:
                a["_cover"] = [(CELL_Z, x, y) for x, y in route_tiles(a["route"])(CELL_Z, CELL_RING)]
            out.update(a["_cover"])
        return sorted(out)

    def pinned(self, keys):
        """cache.Cache.pinned: [bool] per cache key (its z/x/y tile in a saved area or under a saved route)."""
        boxes, cover = self.boxes(), self.cover()
        keys = list(keys)
        mask = fast._ef.keys_in_boxes(keys, boxes) if boxes else [False] * len(keys)
        if cover:
            mask = [a or b for a, b in zip(mask, fast._ef.keys_in_cover(keys, cover))]
        with self.lock:                 # (what the far buildings round an area read: no photos there)
            far = sorted({t for a in self.areas for t in self._far_cells(a)})
        if far:
            mask = [a or (b and k.startswith(("mapdata/", "dem/")))
                    for k, a, b in zip(keys, mask, fast._ef.keys_in_cover(keys, far))]
        # Saved areas use the active release. Superseded and unversioned raw tiles may age out.
        import dem as demmod
        prefix = demmod.mapterhorn_cache_prefix()
        return [p and (not k.startswith("dem/mapterhorn/") or k.startswith(prefix)) for k, p in zip(keys, mask)]

    def count_pinned(self):
        cache = self.s.cache
        if cache is None or not getattr(cache, "ready", False):
            return
        if not self.areas:
            self.pinned_bytes = None
            cache.pinned_bytes = None
            return
        items = cache.sizes()
        mask = self.pinned([k for k, _ in items])
        self.pinned_bytes = sum(b for (_, b), p in zip(items, mask) if p)
        cache.pinned_bytes = self.pinned_bytes
        self.pin_at = time.monotonic()

    # --- the download thread --------------------------------------------------------------------------
    def start(self):
        if self.s.cache is not None:
            self.s.cache.pinned = self.pinned
        self._thread = threading.Thread(target=self._run, name="areas", daemon=True)
        self._thread.start()
        return self

    def close(self):
        self.closed = True
        self.wake.set()

    def _next(self):
        now = time.monotonic()
        with self.lock:
            fast = [a for a in self.areas if self.is_fast(a)]
            for a in fast + self.areas:
                if not a["paused"] and not a["complete"] and a["retry_at"] <= now and not self.waits(a):
                    return a
        return None

    def _run(self):
        rechecked = False
        while not self.closed:
            try:
                if time.monotonic() - self.pin_at >= PIN_EVERY_S:
                    self.count_pinned()
                if not rechecked:       # (lazily, until every done area's stamp was decided: validity)
                    try:
                        rechecked = self.recheck()
                    except Exception:
                        log.exception("areas: recheck")
                        rechecked = True
                a = self._next() if self.only is None or self.only.may_start() else None
                if a is not None and self.only is not None:
                    self.only.take(a)
                if a is None:
                    self.wake.wait(30.0)
                    self.wake.clear()
                    continue
                self._pass(a)
            except Exception:
                log.exception("areas: download thread")
                self.wake.wait(60.0)
                self.wake.clear()

    def _alive(self, a):
        with self.lock:
            return not self.closed and a in self.areas and not a["paused"] and not self.waits(a)

    def _gate(self, a):
        """Wait until the download may go on (False: the area was paused / deleted, or the server closes)."""
        while self._alive(a):
            if self.is_fast(a):         # (the game is paused: no live play to wait for)
                return True
            pacer.hold()
            busy = getattr(self.s, "live_busy", None)
            if busy is not None and busy():
                if not a.get("_held"):
                    a["_held"] = True
                    self._note(a, "paused while the world round the car loads")
                self.wake.wait(IDLE_WAIT_S)
                self.wake.clear()
                continue
            if a.pop("_held", None):
                self._note(a, "")
            return True
        return False

    def _parked(self, a):
        """A scenery step holds a road process for up to half a minute: not started while the player drives (fast mode:
        the game is paused). False: the area was paused / deleted, or the server closes."""
        driving = getattr(self.s, "driving", None)
        held = False
        while driving is not None and not self.is_fast(a) and driving():
            if not self._alive(a):
                return False
            if not held:
                held = True
                self._note(a, "waiting until you stop")
            self.wake.wait(IDLE_WAIT_S)
            self.wake.clear()
        if held:
            self._note(a, "")
            return self._gate(a)
        return self._alive(a)

    def _note(self, a, msg):
        """A running area's note (what it waits for), sent at once when it changed."""
        with self.lock:
            if a.get("msg") == msg:
                return
            a["msg"] = msg
        self._changed(force=True)

    def _pace(self, t0, a=None):
        """After a step: sleep so that the downloads run at most DUTY_DRIVE of the time while the player drives (not in
        fast mode)."""
        if self.is_fast(a):
            return
        driving = getattr(self.s, "driving", None)
        if driving is not None and driving():
            spent = time.monotonic() - t0
            time.sleep(min(30.0, spent * (1.0 / DUTY_DRIVE - 1.0)))

    def _pass(self, a):
        """One walk over the area's plan: what is on disk is counted, the rest fetched. The stamp (validity) is taken
        before the plan: the one stored when the area is done is that of the inputs the walk was planned with."""
        box = (a["s"], a["w"], a["n"], a["e"])
        mode = a.get("mode", DEFAULT_MODE)
        stamp = self.validity(a)        # (no lock held: it reads the map data's and the DEM's)
        steps = self.steps(box, mode, a["route"], bool(a.get("scenery")))
        done_imgs = self._done_set(a["id"])
        with self.lock:
            # (one that was done keeps its bar while it is looked through: most of it is there)
            again = a.pop("_again", False)
            a["total"], a["state"], a["msg"], a["_phase"] = len(steps), "checking", "", None
            a["done"] = min(a["done"], a["total"]) if again else 0
            a["_why"] = {}
            a["_damaged"] = set()
            a["_net"], a["_later"] = {}, False
        found = 0
        self._changed(force=True)
        failed = short = 0
        todo = []
        world = []                      # the pre-built tiles' keys (the .world list)
        before = a["_world_before"] = self._world_keys(a["id"])
        for st in steps:
            if st[0] == "geo":
                k = self.s.geo_prebuilt(st[2], st[3])
                if k is not None:
                    world.append(k)
                    found += 1
                else:
                    todo.append(st)
            elif self._present(st, done_imgs):
                found += 1
            else:
                todo.append(st)
            if not again:
                a["done"] = found
        a["done"] = found
        if any(st[0] == "geo" for st in steps):
            self._write_world(a["id"], world, before)
        a["_world"] = world
        with self.lock:
            a["state"] = "running"
        self._changed(force=True)
        self.current = a["id"]
        self._pin_blocks([st[2:4] for st in todo if st[0] == "dec"])
        t_pass = time.monotonic()
        fast = self.is_fast(a)
        try:
            if fast:
                got = self._run_fast(a, todo)
                if got is None:
                    self._fast_end(a, "waiting" if self._alive(a) else "stopped")
                    return
                failed, short = got
            else:
                for st in todo:
                    if st[0] in BUILT and self._unreached(a):
                        break
                    if not self._gate(a):
                        return
                    ok = self._step(a, st)
                    if ok is None:          # waiting (budget / offline): this pass ends
                        return
                    if ok:
                        a["done"] += 1
                        short += ok == "short"
                    else:
                        failed += 1
                    self._changed()
        finally:
            self.current = None
            if a.get("_world") is not None and any(st[0] == "geo" for st in steps):
                self._write_world(a["id"], a["_world"], before)
        log.info("areas: %s pass: %d steps in %.0f s (%d failed, %d short%s)%s", a["id"], len(todo),
                 time.monotonic() - t_pass, failed, short, f": {self._why(a)}" if failed or short else "",
                 " fast" if fast else "")
        self._fast_end(a, "done" if not (failed or short) else f"{failed} failed, {short} short")
        with self.lock:
            why = self._why(a)
            a["failedPasses"] = a.get("failedPasses", 0) + 1 if failed or short else 0
            if failed and self._unreached(a):
                # (a run without the game and no internet: nothing came at all. Not "no server had them": it stays as
                # it is for the next run, and this one ends, areasonly.Runner.look)
                # (at most MAX_UNREACHED such runs in a row: one server that is gone for good must not keep an area open)
                a["_later"], a["failedPasses"], a["unreached"] = True, 0, a.get("unreached", 0) + 1
                a["state"], a["msg"] = "queued", f"{failed} items failed ({why})"
                a["retry_at"] = time.monotonic() + LATER_S
            elif (failed or short) and a["failedPasses"] < MAX_FAILED_PASSES:
                wait = pass_retry_s(a["failedPasses"])
                what = ", ".join(t for t in (f"{failed} items failed" if failed else "",
                                             f"{short} short" if short else "") if t)
                a["state"], a["msg"] = "queued", f"{what} ({why}): trying again in {_mins(wait)}"
                a["retry_at"] = time.monotonic() + wait
            else:
                if any(w.startswith(PHOTO_WHY) for w in a.get("_why") or {}):
                    short -= a["_why"].pop(GREY_WHY, 0)     # (the photo is counted: not each wall it left grey too)
                    why = self._why(a)
                a["unavailable"], a["why"] = failed + short, why if failed or short else ""
                a["complete"], a["state"], a["done"] = True, "done", a["total"]
                if any(st[0] == "geo" for st in steps):     # (every tile was seen: the older keys fall out)
                    self._write_world(a["id"], a["_world"])
                a["valid"], a["_checked"] = stamp or "", True
                a.pop("unreached", None)
                a["msg"] = unavailable_msg(failed + short, a["why"]) if failed or short else ""
                if failed or short:
                    log.info("areas: %s done with %d items unavailable after %d passes (%s)", a["id"],
                             failed + short, a["failedPasses"], why)
            self._save()
        self.pin_at = -1e18
        self._changed(force=True)

    @staticmethod
    def _why(a):
        """The pass's commonest reason a step failed or was short (reason()), with how many more there were."""
        why = a.get("_why") or {}
        if not why:
            return ""
        top = sorted(why.items(), key=lambda kv: (-kv[1], kv[0]))
        return top[0][0] + (f" and {len(top) - 1} more" if len(top) > 1 else "")

    def _net(self, a, st, err=None):
        """Counts a download step of the pass: its data came (err None), a server answered without it, or none did."""
        if st[0] in BUILT:
            return
        # (a step done says so only where it always asks a server: others can end without, e.g. no lidar there)
        silent = no_answer(err) if err is not None else False if st[0] in ASKS and (
            st[0] != "img" or self.s.imagery is not None) else None
        if silent is not None:
            with self.lock:
                n = a.setdefault("_net", {})
                n[silent] = n.get(silent, 0) + 1
                if not silent:
                    a.pop("unreached", None)

    def _unreached(self, a):
        """In a run without the game: was no server reached at all for the pass's downloads so far (and was one tried),
        and not for MAX_UNREACHED runs in a row already?"""
        n = a.get("_net") or {}
        return (self.only is not None and bool(n.get(True)) and not n.get(False)
                and a.get("unreached", 0) < MAX_UNREACHED)

    def _count_why(self, a, err):
        with self.lock:
            w = a.setdefault("_why", {})
            r = reason(err)
            w[r] = w.get(r, 0) + 1

    def _pin_blocks(self, blocks):
        """The z12 archive blocks a pass will ask for (decisions.region_block), pinned here one after the other. Each
        was pinned by its own step, a read and a rewrite of one small file: fast mode's threads did so at once, on
        Windows os.replace then failed for all but one ("[WinError 5] Access is denied": a failed item, and minutes until the
        next pass) and a pin could get lost. A step finds its block's pin there and writes nothing."""
        import decisions
        vv = decisions.vkey(self.s.mapdata.versions()) if blocks else None
        if vv is None:
            return
        for x, y in blocks:
            for n in range(PIN_TRIES):
                try:
                    decisions.pin(self.s.cache_dir, vv[0], (x, y, x, y))
                    break
                except PermissionError:         # (somebody reads it at that moment)
                    time.sleep(PIN_WAIT_S)
                except OSError as e:            # (the step says so)
                    log.debug("areas: pin: %s", type(e).__name__)
                    break

    def _run_fast(self, a, todo):
        """Fast mode's walk over the steps not on disk: each phase's steps (downloads, the road heights' lidar, then
        the world's geotiles: each needs the one before on disk) at once on threads (FAST_THREADS; the geotiles twice
        as many as the road processes building them). (failed, short), or None when the pass stops (waiting,
        paused, set slow)."""
        from concurrent.futures import ThreadPoolExecutor
        built = ("lidar", *BUILT)
        groups = [[st for st in todo if st[0] not in built]] + [[st for st in todo if st[0] == k] for k in built]
        failed = short = 0
        stop = threading.Event()

        def one(st):
            if stop.is_set() or not self._alive(a) or not self.is_fast(a):
                stop.set()
                return None
            ok = self._step(a, st)
            if ok is None:
                stop.set()
            elif ok:
                with self.lock:
                    a["done"] += 1
                self._changed()
            return ok

        for group in groups:
            if not group:
                continue
            if group[0][0] in BUILT and self._unreached(a):
                break                   # (nothing can be built from what did not come)
            width = FAST_THREADS
            if group[0][0] in ("geo", "trees", "far"):
                pool = getattr(self.s, "fast_pool", None) or getattr(self.s, "road_pool", None)
                width = max(2, 2 * int(getattr(pool, "workers", 2) or 2))
            with ThreadPoolExecutor(min(width, len(group)), thread_name_prefix="areas-fast") as ex:
                results = list(ex.map(one, group))
            if stop.is_set() or any(r is None for r in results):
                return None
            failed += sum(1 for r in results if r is False)
            short += sum(1 for r in results if r == "short")
        return failed, short

    def _wait(self, a, msg, seconds):
        with self.lock:
            a["state"], a["msg"], a["retry_at"] = "waiting", msg, time.monotonic() + seconds
        self._changed(force=True)

    def _step(self, a, st):
        """One plan step's downloads: True done, "short" done but short (Short: asked again later), False failed
        (skipped this pass), None the pass waits. Every failure's reason is counted for the area's note."""
        tries = FAST_DEFER_TRIES if self.is_fast(a) else DEFER_TRIES
        a["_phase"] = PHASE_OF.get(st[0])
        for n in range(tries):
            t0 = time.monotonic()
            try:
                self._fetch(a, st)
                self._pace(t0, a)
                if n >= DEFER_NOTE_TRIES:
                    self._note(a, "")
                self._net(a, st)
                return True
            except Short as e:
                self._count_why(a, e)
                self._net(a, st, e)
                self._pace(t0, a)
                if n >= DEFER_NOTE_TRIES:
                    self._note(a, "")
                return "short"
            except Exception as e:
                # (imagery wraps the request's error in an ImageryError: the netfetch one is its context)
                err = e.__context__ if type(e).__name__ == "ImageryError" and e.__context__ is not None else e
                if isinstance(err, netfetch.Offline):
                    self._wait(a, "offline: waiting", OFFLINE_RETRY_S)
                    return None
                if isinstance(err, netfetch.BudgetExceeded):
                    self._wait(a, f"waiting for tomorrow: {err.host or 'a host'}'s daily share for downloads ahead "
                                  "is used up", BUDGET_RETRY_S)
                    return None
                if getattr(err, "retry_soon", True) is False:
                    # (dem.Unpinned, a Deferred: only the unversioned endpoint has the tile and a download ahead never
                    # reads it; asking again at once cannot change that: skipped now, the next pass asks again.
                    # GitHub #1627: FAST_DEFER_TRIES tries a tile on every fast thread, a minute each, near 80 %)
                    self._count_why(a, err)
                    self._net(a, st, err)
                    self._pace(t0, a)
                    return False
                if isinstance(err, (netfetch.Deferred, netfetch.RateLimited)) or getattr(e, "deferred", False):
                    if n + 1 == DEFER_NOTE_TRIES and not self.is_fast(a):
                        self._note(a, f"waiting for {reason(err)}: asked again")
                    if n + 1 == tries:
                        self._count_why(a, err)
                        break
                    if self.is_fast(a):
                        time.sleep(FAST_DEFER_S)        # (the host's slots taken by this area's own other steps)
                    else:
                        self.wake.wait(DEFER_WAIT_S)    # (no spare tokens now: live play has them)
                        self.wake.clear()
                    if not self._gate(a):
                        return False
                    continue
                # a host down, a bad answer: skipped, the next pass tries again
                self._net(a, st, err)
                log.debug("areas: %s %s: %s: %s", a["id"], st, type(e).__name__, e)
                self._count_why(a, err)
                self._pace(t0, a)
                return False
        return False

    def _fetch(self, a, st):
        kind = st[0]
        if kind == "dec":
            import decisions
            decisions.region_block(self.s.cache_dir, self.s.mapdata.versions(), st[2], st[3])
            return
        if kind == "rock":
            rock = self._rock()
            if rock is not None:
                self._fetch_rock((rock[0], *st[1:4]))
            return
        if kind == "geo":
            # (a wall whose photo cannot come: grey in play, not kept; not built again before the photo is there)
            grey = a.setdefault("_grey", set())
            k = NO_PHOTO if st in grey and self._wall_waits(st[2], st[3]) else self.s.prebuild_geo(st[2], st[3])
            if k == NO_PHOTO:
                grey.add(st)
                raise Short(GREY_WHY)
            if k is None:
                raise RuntimeError("geotile content not complete")     # (a failed item: the next pass tries again)
            with self.world_lock:
                world = a.setdefault("_world", [])
                world.append(k)
                write = len(world) % 25 == 0
            if write:
                self._write_world(a["id"], world, a.get("_world_before", ()))
            return
        if kind in ("trees", "far"):
            if not self._parked(a):
                raise netfetch.Deferred("area paused")
            keys, err = (self.s.prebuild_trees(st[2], st[3]) if kind == "trees" else
                         self.s.prebuild_far(st[4], *st[1:4]))
            with self.world_lock:       # (the tiles that were built, whatever became of the others: pinned)
                a.setdefault("_world", []).extend(k for k in keys if k is not None)
            if isinstance(err, netfetch.FetchError):
                raise err
            if err is not None or None in keys:     # (a map cell or the heights not had: the next pass)
                raise RuntimeError("trees not complete" if kind == "trees" else "far buildings not complete") from err
            return
        if kind == "lidar":
            if roadz.PROVIDER is not None and any(roadz.PROVIDER.lines(src, st[1:4]) is None
                                                  for src in roadz.PROVIDER.lidar_sources(st[1:4])):
                raise RuntimeError("road height lidar not had")         # (the next pass tries again)
            return
        if kind == "fuel":
            fetch = getattr(self.s.mapdata, "osm_fuel_fetch", None)
            if fetch is not None:
                import mapcells
                fetch(mapcells.CellKey(st[1], st[2], st[3]), kind="predownload")
            return
        if kind in MEASURED or kind in ("hklamps", "osmtags"):
            # (optional: a refusal that passes is waited for as any; any other failure leaves the cell short, its map
            # data kept, asked again later: never a reason for the whole area to wait)
            import mapcells
            key = mapcells.CellKey(st[1], st[2], st[3])
            try:
                if kind in MEASURED:
                    getattr(self.s.mapdata, kind).load(key, "predownload", raise_errors=True)
                elif kind == "hklamps":
                    self.s.mapdata.hklamps.load(key, "predownload", raise_errors=True)
                else:
                    self.s.mapdata.osm_tags_predownload(key)
            except (netfetch.Deferred, netfetch.RateLimited, netfetch.Offline):
                raise
            except Exception as e:
                what = (MEASURED[kind][0] if kind in MEASURED else
                        "Hong Kong's street lamps" if kind == "hklamps" else "OpenStreetMap road tags")
                raise Short(f"{what}: {reason(e)}") from e
            return
        if kind == "cell":
            import mapcells
            key = mapcells.CellKey(st[1], st[2], st[3])
            got = self.s.mapdata.predownload(key, st[4])
            if got == "fallback":
                # (the source failed, its fallback's cell is stored: as live play reads it; the source's own later)
                raise Short(f"map data from the fallback ({st[4]}): {self._fallback_why()}")
            if got and self.s.cache is not None and hasattr(self.s.cache, "wrote"):
                self.s.cache.wrote(self.s.mapdata.path(key, st[4]))     # (counted against the cap from now on)
        elif kind == "dem":
            self.s.dem.predownload(st[1], st[2], st[3])
        elif kind == "fardem":
            import areascenery
            for t in areascenery.heights(self.s.dem, *st[1:4]):
                self.s.dem.predownload(*t)
        else:
            im = self.s.imagery
            if im is not None:
                import nzortho
                # (export parents with a damaged file: asked for once a pass, however often a step of it is tried)
                damaged = a.setdefault("_damaged", set())
                short = False
                for src, keys in im.predownload_sources(st[1], st[2], st[3], st[4], fetch_probes=True,
                                                        without=self._unasked(a)):
                    got = hole = False
                    for k in keys:
                        if not self._alive(a):
                            raise netfetch.Deferred("area paused")
                        if im.on_disk_or_missing(k):
                            got = got or im.on_disk(k)
                            continue
                        e = getattr(src, "export", 0) or 0
                        parent = (src.name, k[1] - e, k[2] >> e, k[3] >> e)
                        if parent in damaged:
                            hole = True         # (its good tiles are on disk)
                            continue
                        # (LINZ's: the turn is taken here, before imagery's lock of the parent: photos round the car
                        # never wait behind a step that waits)
                        turn = self.linz if getattr(src, "url", None) == nzortho.URL else None
                        while True:
                            if not self._gate(a):
                                raise netfetch.Deferred("area paused")
                            if turn is None or turn.acquire(timeout=LINZ_WAIT_S):
                                break
                        t0 = time.monotonic()
                        try:
                            got = im.raw(*k, kind="predownload") is not None or got
                        except Exception as err:
                            if not getattr(err, "damaged", False):
                                raise
                            damaged.add(parent)
                            hole = True
                        finally:
                            if turn is not None:
                                turn.release()
                        self._pace(t0, a)
                    short = short or hole
                    if got and not hole:        # (a hole: the next source's tiles stand in there)
                        break
                if short:
                    raise Short("a damaged aerial photo")       # (not marked done: the next pass asks again)
            self._mark_done(a["id"], img_key(st))

    def _fallback_why(self):
        """Which source failed for a cell from its fallback (Overture's tiles' hosts, as netfetch knows them)."""
        net = self.s.net
        try:
            import pmtiles
            down = [h for h in pmtiles.HOSTS if net is not None and not net.available(h)]
        except Exception:
            down = []
        return f"{down[0]} not answering" if down else "Overture's tiles failed"


def img_key(step):
    return "/".join(str(v) for v in step[1:])
