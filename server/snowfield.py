"""Local weather S1: snow by elevation and aspect, with observed snow cover (BNE_LOCAL_WEATHER=snowfield=om, on the
Experimental page; ~/bnge-tests/localweather/PLAN_FINAL.md S-1 to S-9). Stage A: the test harness that feeds the
S1 band tables from Open-Meteo per cell round the anchor; the shipped source is the planet pack (S1b).

The rule (the user, 2026-11-27): snow on the ground only where real data says it snowed or lies. Every table here
comes from a cell's own forcing (the snow kernel over the past 10 days, the model's snow depth as the seed) and the
satellites' observed cover of that cell (NOAA IMS 1 km); never from the season, the calendar or the climate.

Glue only: the kernels are native/earthfast/src/snowfield.rs (the tables) and snowobs.rs (the IMS reader, the ground
under its pixels, the band counts). This module fetches (netfetch), caches, schedules and hands snowcover a Field of
S1 tables by 0.25-degree cell (the pack's cells, so S1b slots in).

  cells        the 0.25-degree cells within NEAR_KM of the anchor, each with its own forcing; beyond, to FAR_KM, the
               cells of each 1-degree block share the block centre's forcing (the observations stay per cell)
  forcing      one Open-Meteo request per ring (many locations), the server's variables and window (weather.py
               SNOW_HOURLY, 240 + 6 h, and the hours its slot is reused for); near ring hourly, far ring every 3 h; at
               most WEIGHT_CAP weighted calls a day (Open-Meteo's weight: 1.2 a location for 12 variables)
  observations the newest two IMS 1 km days (about a day late), the box round the rings read in one pass
  ground       each cell's IMS pixels' mean height and aspect class from our DEM (zoom GROUND_ZOOM), and the cell's
               lowest / highest ground: static, kept on disk by cell and kernel version
  tables       snowfield_table per cell; the bins settle over two evaluations (S-7); a cell's table older than
               TABLE_TTL_S is dropped (S-6: yesterday's snow at the same place may show while today's loads, never
               another place's: a table is its own cell's)
  roads        a near cell's road shares by plow class and zone (_road_shares: the road kernel on the cell's own
               forcing at its own white land's height), so the photos' plowed roads agree with the grip, the markings
               and the snowbanks; they are kept as a few coarse levels (ROAD_LEVELS) and settle (settle_roads). A far
               cell has none (NO_ROAD: its texels are too coarse for a road mask). The pinned pack's near cells have
               theirs the same way from the pack's own replay, laid over its tables (PackField)
  lake ice     per row, the share of its small and of its wide lakes frozen (_lake_ice; snowice.rs): the cell's own
               frost at the row's height up to the last midnight UTC (it moves once a day), and on the wide lakes what
               the IMS days said last, open water or ice, before it. Table.ice: 1 where the maps have a lake in the
               cell (snowlook.rs wide_ice)

Real winter uses the pinned pack first. The live field is only selected when the Experimental part names it.
Never in plans, cell facts or the decision archives (revisit.NOT_SWITCHES): the snow photos are keyed by their tables.
"""
import datetime
import logging
import math
import os
import threading
import time
import urllib.parse
from collections import namedtuple
from functools import cache
from types import SimpleNamespace

import numpy as np

import dmath
import dnp
import fast

log = logging.getLogger("earthd.snowfield")

SWITCH = "BNE_LOCAL_WEATHER"
PARTS = frozenset(p.strip() for p in os.environ.get("BNE_LOCAL_WEATHER", "").lower().replace(";", ",").split(",")
                  if p.strip())
ON = bool(PARTS & {"snowfield=om", "snowfield"})
NATIVE = 655                    # (in the kept ground's paths too: not raised with the kernels below)
ICE_NATIVE = 790                # snowice.rs, and snowlook.rs's S1 tables of 8 columns

CELL_DEG = 0.25
BLOCK_DEG = 1.0
NEAR_KM = 90.0
FAR_KM = 450.0
REFRESH_NEAR_S = 3600.0
REFRESH_FAR_S = 6 * 3600.0
# The near ring's priority (Codex on a656188c: Tromso's 96 near cells hourly were 2,765 a day, the anchor's own cell held
# till midnight after ~17 h): its CORE_CELLS nearest (the anchor's own first) every hour, their weight for the rest of
# the UTC day reserved before anything else; the rest of the near ring every REFRESH_REST_S as the budget allows, then
# the far ring every REFRESH_FAR_S, each only with the core's reserve kept
CORE_CELLS = 16
REFRESH_REST_S = 3 * 3600.0
SLOT_S = {"near": REFRESH_NEAR_S, "core": REFRESH_NEAR_S, "rest": REFRESH_REST_S, "far": REFRESH_FAR_S}
WEIGHT_CAP = 2000.0             # Open-Meteo weighted calls a day (PLAN_FINAL D-3: Experimental parts)
LOCATIONS_MAX = 200             # locations a request (Open-Meteo allows 1,000; a near ring holds ~40)
TABLE_TTL_S = 24 * 3600.0
PAST_H = 240                    # hours before the current one in every evaluation: its first record seeds the snow
GROUND_ZOOM = 9
GROUND_RES = 0.002              # deg a DEM sample under the IMS pixels (~220 m: ~20 a 1 km pixel)
FAR_GROUND_ZOOM = 8             # ... the far ring's cells (~1,000 of them: a quarter of the tiles, ~5 samples a pixel)
FAR_GROUND_RES = 0.004
PACK_VISIBLE_MAX = 128
PACK_RETRY_S = 30.0
PACK_PREPARED_S = 600.0         # a place prepared for a teleport is given up after this without an answer to it
PACK_ROAD_CELLS = 256           # near cells of a place with road shares, nearest first (90 km hold ~160 at 78 deg N)
PACK_ROADS_MAX = 1024           # cells whose road shares are kept across teleports
PACK_ROAD_BATCH_S = 2.0         # a slow DEM's road shares are drawn this often
PACK_ROAD_RETRY_S = (30.0, 960.0)   # a cell's next try for its ground: from 30 s doubling to 16 min
RETRY_S = (15.0, 300.0)         # a failed ring's next try: from 15 s doubling to 5 min
GROUND_VERSION = 1
IMS_URL = "https://noaadata.apps.nsidc.org/NOAA/G02156/GIS/1km/{y}/ims{y}{doy:03d}_1km_GIS_v1.3.tif.gz"
IMS_DAYS_BACK = 4               # the newest file is looked for this many days back
IMS_KEEP = 3                    # day files kept on disk
# The clear-satellite rule (snowfield.rs Fusion.clear_gap): the near ring's cells also read the latest clear day of
# VIIRS NOAA-20 / MODIS Terra NDSI snow cover (NASA GIBS, EPSG:4326 500m level 7 tiles) of the CLEAR_DAYS before today
# (VIIRS first: its 375 m pixels), a day counting where it saw at least CLEAR_SEEN of the cell's land clear
GIBS_URL = "https://gibs.earthdata.nasa.gov/wmts/epsg4326/best/{layer}/default/{date}/500m/7/{row}/{col}.png"
GIBS_CMAP_URL = "https://gibs.earthdata.nasa.gov/colormaps/v1.3/MODIS_NDSI_Snow_Cover.xml"
CLEAR_LAYERS = ("VIIRS_NOAA20_NDSI_Snow_Cover", "MODIS_Terra_NDSI_Snow_Cover")
CLEAR_DAYS = 3
CLEAR_SEEN = 0.7
CLEAR_NDSI = 35                 # NDSI x 100 from which a clear pixel is snow (snowobs.rs NDSI_SNOW; P-A's sweep)
GIBS_DEG = 2.25
GIBS_PX = 512
GIBS_KEEP_DAYS = 5              # tile days kept on disk


@cache
def _grid():
    fast.require(728, "local snow grid")
    fast.require_abi("SNOW_GRID_ABI", 1, "local snow grid")
    return fast._ef


def cell_of(lat, lon):
    """The 0.25-degree cell (ci, cj) of a point (snowcover.Field's indices)."""
    return _grid().snow_cell(lat, lon, False)


def cell_box(ci, cj):
    """(south, west, north, east) of a cell."""
    return _grid().snow_bounds(ci, cj)


def pack_cell_of(lat, lon):
    """The finite planet grid, including the dateline and both poles."""
    return _grid().snow_cell(lat, lon, True)


def _km(lat0, lon0, lat1, lon1):
    return _grid().snow_km(lat0, lon0, lat1, lon1)


def rings(lat, lon, near_km=NEAR_KM, far_km=FAR_KM, whole_rows=False):
    """(near cells, far cells by their 1-degree block centre {block centre (lat, lon): [cells]}) round a point, each
    list nearest first (the anchor's own cell first: S-6's urgent table). whole_rows (the pack's): every longitude is
    looked at where the span is cut short, past 87.1 degrees; the live field's rings there are the cut ones."""
    return _grid().snow_rings(lat, lon, near_km, far_km, whole_rows)


def om_weight(n_locations, n_vars=12, hours=247):
    """Open-Meteo's weight of a request (its source: max(1, v/10, v/10 x days/14) a location, summed)."""
    v = float(n_vars)
    return n_locations * max(1.0, v / 10.0, v / 10.0 * (hours / 24.0) / 14.0)


def hourly_url_many(points, past_hours=PAST_H, ahead=None):
    """The snow kernel's request (weather.hourly_url's, its hours ahead) for many locations at once."""
    import weather
    ahead = weather.SNOW_AHEAD_H if ahead is None else ahead
    q = {"latitude": ",".join(f"{p[0]:.4f}" for p in points), "longitude": ",".join(f"{p[1]:.4f}" for p in points),
         "hourly": ",".join(weather.SNOW_HOURLY), "past_hours": int(past_hours), "forecast_hours": int(ahead) + 1,
         "wind_speed_unit": "ms", "timeformat": "unixtime", "timezone": "auto", "cell_selection": "land"}
    return weather.API + "?" + urllib.parse.urlencode(q, safe=",")


def retry_wait(fails):
    """Seconds before a failed ring's next try after `fails` failures in a row (the exponent is capped: days offline)."""
    return fast.snow_clock().snow_retry(fails, *RETRY_S, False)


def window(recs, times, now):
    """(records, times, now's row) of a forcing for an evaluation at now, from PAST_H hours before its hour by the clock (a
    missing hour in between moves nothing): a forcing reused for its slot's later hours starts where a fresh one would, its
    lying snow seeded by the same hour. No records when all of them are still ahead: nothing is known of now."""
    return fast.snow_clock().snow_window(recs, times, now, PAST_H)


def every_hour(recs, times, now):
    """(records, the current row, now's hour) of the PAST_H hours before now's hour and that one, one row an hour by the
    clock: an hour that is not in recs is a row without values. For a kernel that counts its hours in rows (snowice.rs
    day_window). The rows stand at the minute the records do (half past, where the local time does), the current one
    at or before now's hour; the day is the clock's all the same: as many rows as now's hour of the day UTC lie after the
    last one at or before midnight, whatever that minute, so the kernel's day ends there (by the current row's own hour
    the lakes of such a place moved at 01:00 UTC)."""
    import snow as snowmod
    hour = int(now // 3600) * 3600
    utc = hour - (hour - times[0]) % 3600
    k = PAST_H - (utc - np.array(times, np.int64)) // 3600
    had = (k >= 0) & (k <= PAST_H)
    out = np.full((PAST_H + 1, recs.shape[1]), snowmod.MISSING, np.int32)
    out[k[had]] = recs[had]
    return out, PAST_H, hour


def ims_url(day):
    return IMS_URL.format(y=day.year, doy=day.timetuple().tm_yday)


def __getattr__(name):
    # Keep the public constants available without requiring earthfast at import.
    if name in ("ROAD_LEVELS", "ROAD_SNAP", "ROAD_STEP"):
        return getattr(fast.snow_tables(), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def settle_roads(road, pending, raw, hour):
    """(the shares to draw, what waits) of a cell drawn with shares road (ROAD_LEVELS) whose forcing now gives raw
    (evaluated for the hour that starts at hour, s); pending: what waited, (levels, their hour) or None: a level only for
    the shares that were off, None for the rest. A share ROAD_STEP or more off is taken when it was off to the same
    level at the evaluation of the hour before, with all the other new ones (the photos are made again anyway); a second
    evaluation in the same hour (the anchor moved a cell) counts for nothing: what waits stays; hours missed between
    the two start the wait again."""
    return fast.snow_tables().snow_update_roads(road, pending, None, raw, hour, False)


def road_shares(raw):
    """The 15 road shares (snowcover.Table.road) of a state's raw parts (snow.message), as the single table has them
    (snow.w2_table)."""
    return fast.snow_tables().snow_road_shares(raw)


def next_roads(old, pending, look, raw, hour):
    """(road shares as ROAD_LEVELS, what waits) of a near cell's new table with rows look, whose forcing gives the
    shares raw for the hour that starts at hour (s). Its first table (old None, or a far one) and one whose snow changed
    take the new shares at once: the photos are made again for it anyway; else they settle (over a change of the lakes'
    ice alone too: few photos follow that; the pack's rows have none)."""
    import snowcover
    snow = lambda t: tuple(tuple(r[:snowcover.S1_SNOW_COLS]) for r in t)     # (the kernel compares whole rows)
    if old is not None:
        old = SimpleNamespace(road=old.road, rows=snow(old.rows))
    return fast.snow_tables().snow_update_roads(old, pending, snow(look), raw, hour, True)


def _same_ground(a, b):
    """Is a cell's ground (_Cell.pixels) the same as before?"""
    if a is b:
        return True
    return a is not None and b is not None and len(a) == len(b) and all(
        x is y or np.array_equal(x, y) for x, y in zip(a, b))


def _ice_by_height(table):
    """Has an S1 table lakes' ice that is not the same at all its rows? Only there do the heights a texture's lakes can
    stand at (snowcover.Field.lake_heights) change what the texture reads (_ice_read: rows outside them take the nearest
    one's ice)."""
    import snowcover
    n = snowcover.S1_SNOW_COLS
    return table is not None and any(r[n:] != table.rows[0][n:] for r in table.rows)


GROUND_GROUP = 5                # cells a side: 1.25 deg, what snow_changed's reach of a cell (0.5 deg a side) covers whole


def _ground_reach(cells, known):
    """The cells that name every texture whose lakes' heights can follow from the ground of these cells, for
    Server.snow_changed, which compares the textures within two cells of a named one: the middle cells of the
    GROUND_GROUP squares within reach of them. known: the cells whose ground was known before or is now.
    A texture asks for the ground of its box and snowcover.RENDER_REACH of its longer side round it, and has none where
    a cell of that is not known: so the longest row or column of cells known bounds how far it asks (0.6 deg for a global
    tile 5 deg wide: past what a cell alone names)."""
    import snowcover
    rows, cols, wrap = {}, {}, int(360 / CELL_DEG)
    for ci, cj in known:
        rows[cj] = rows.get(cj, 0) + 1
        cols[ci] = cols.get(ci, 0) + 1
    run = max([*rows.values(), *cols.values()], default=0)
    share = snowcover.RENDER_REACH / (1.0 + 2.0 * snowcover.RENDER_REACH)
    r = int(max(run * share, snowcover.LAKE_PAD_DEG / CELL_DEG)) + 1
    g, last = GROUND_GROUP, int(180 / CELL_DEG) - 1
    return {(i % (wrap // g) * g + g // 2, j * g + g // 2) for ci, cj in cells
            for i in range((ci - r) // g, (ci + r) // g + 1)
            for j in range(max(cj - r, 0) // g, min(cj + r, last) // g + 1)}


class _Deferred(Exception):
    """A ring held back by the day's Open-Meteo weight."""


class _Cell:
    __slots__ = ("key", "point", "ground", "table", "made", "states", "z_cell", "rows", "far", "gground",
                 "road_next", "ice", "lakes", "pixels")

    def __init__(self, key, point):
        self.key, self.point = key, point
        self.far = False            # (a far-ring cell: its ground from FAR_GROUND_ZOOM)
        self.gground = None         # the ground under its GIBS pixels (z, aspect, lat, lon, n, global row, column)
        self.ground = None          # (z, aspect, lat_e5, lon_e5, n, r, c, zmin, zmax) or False (no ground: the sea)
        self.table = None           # snowcover.Table of S1 rows (or None: no snow, and no lake on the maps)
        self.made = 0.0             # when the table was made (clock)
        self.states = []            # the bins' states (snowfield_table's, S-7)
        self.z_cell = None
        self.rows = None            # the last rows (logs)
        self.road_next = None       # road shares waiting for a second hour (settle_roads' pending)
        self.ice = []               # the lakes' last shares: [(row k, small, wide)] (snowice_rows' hysteresis)
        self.lakes = None           # what the maps said last of its wide lakes (snowice_rows': kept over missing days)
        self.pixels = None          # its ground for snowcover.Field.ground: (z, lat_e5, lon_e5), () the sea, None not known


class SnowField:
    """The S1 snow field round the anchor (stage A). update() blocks (network, DEM, kernels): run it in an executor.

    fetch_json(url) -> the parsed body (Open-Meteo); fetch_bytes(url) -> bytes or None (a 404: not there yet);
    dem: dem.Dem (sample()); cache_dir: where the IMS days and the cells' ground are kept; ims_reader(body, boxes): the
    IMS windows (earthfast snowobs_ims_windows). Tests pass fakes."""

    def __init__(self, dem, fetch_json, fetch_bytes, cache_dir, clock=time.time, ims_reader=None):
        fast.require(ICE_NATIVE, "the snow field (BNE_LOCAL_WEATHER=snowfield)")
        self.dem, self.fetch_json, self.fetch_bytes = dem, fetch_json, fetch_bytes
        self.dir = cache_dir
        self.clock = clock
        self.ims_reader = ims_reader if ims_reader is not None else fast._ef.snowobs_ims_windows
        self.lock = threading.Lock()
        self.cells = {}             # (ci, cj) -> _Cell
        self.refreshed = {}         # ring name -> (anchor cell, refresh slot) of its last forcing
        self.retry = {}             # ring name -> (clock of the next try, failures in a row, clock of the last)
        self.fcache = {}            # ((lat, lon), ring, refresh slot) -> (records, times, z_cell): forcing reused
        self.weight_day = (None, 0.0)
        self.ims = {}               # day -> (r0, c0, window uint8) round the last box
        self.changes = 0

    # -- the request budget
    def _spend(self, w):
        today = datetime.datetime.fromtimestamp(self.clock(), datetime.timezone.utc).date()
        day, used = self.weight_day
        if day != today:
            used = 0.0
        if used + w > WEIGHT_CAP:
            return False
        self.weight_day = (today, used + w)
        return True

    # -- observations
    def _ims_day(self, day, box):
        """The IMS window (r0, c0, classes, box, the file's own values) of a day round box (r0, r1, c0, c1), or None (no
        file)."""
        hit = self.ims.get(day)
        if hit is not None and hit[3] == box:
            return hit
        path = os.path.join(self.dir, "ims", os.path.basename(ims_url(day)))
        body = None
        if os.path.exists(path):
            with open(path, "rb") as f:
                body = f.read()
        else:
            body = self.fetch_bytes(ims_url(day))
            if body is None:
                return None
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = f"{path}.{os.getpid()}.part"
            with open(tmp, "wb") as f:
                f.write(body)
            os.replace(tmp, path)
            self._prune_ims()
        r0, r1, c0, c1 = box
        win = self.ims_reader(body, [box])[0]
        out = (r0, c0, fast._ef.snowobs_classes(win.ravel(), "ims").reshape(win.shape), box, win)
        self.ims[day] = out
        while len(self.ims) > IMS_KEEP:
            self.ims.pop(min(self.ims))
        return out

    def _prune_ims(self):
        d = os.path.join(self.dir, "ims")
        files = sorted(f for f in os.listdir(d) if f.endswith(".tif.gz"))
        for f in files[:-IMS_KEEP]:
            try:
                os.remove(os.path.join(d, f))
            except OSError:
                pass

    def _ims_newest(self, box):
        """The newest two IMS days had round box: [(day, window), ...] newest first (fewer when missing). They may be
        days apart (a day missing between them): the snow's 2-day rule takes the second only as the day before the
        first (_make); the lakes' ice takes them as they are."""
        today = datetime.datetime.fromtimestamp(self.clock(), datetime.timezone.utc).date()
        out = []
        for back in range(IMS_DAYS_BACK + 1):
            day = today - datetime.timedelta(days=back)
            try:
                w = self._ims_day(day, box)
            except Exception as e:      # (a network failure: the older days, or none)
                log.info("snow field: IMS %s: %s: %s", day, type(e).__name__, e)
                w = None
            if w is not None:
                out.append((day, w))
                if len(out) == 2:
                    break
        return out

    # -- ground
    def _ground(self, cell):
        """The cell's IMS pixels' ground and its relief, kept on disk (static: the DEM and the grid)."""
        if cell.ground is not None:
            return cell.ground
        ci, cj = cell.key
        zoom, res = (FAR_GROUND_ZOOM, FAR_GROUND_RES) if cell.far else (GROUND_ZOOM, GROUND_RES)
        path = os.path.join(self.dir, "ground", f"v{GROUND_VERSION}_{NATIVE}_z{zoom}", f"{ci}_{cj}.npz")
        if os.path.exists(path):
            with np.load(path) as g:
                cell.ground = tuple(g[k] for k in ("z", "aspect", "lat", "lon", "n", "r", "c")) + \
                    (int(g["zmin"]), int(g["zmax"]))
            return cell.ground
        s, w, n, e = cell_box(ci, cj)
        m = 2 * res
        rows, cols = int(round((n - s + 2 * m) / res)), int(round((e - w + 2 * m) / res))
        la = (n + m) - (np.arange(rows) + 0.5) * res
        lo = (w - m) + (np.arange(cols) + 0.5) * res
        z = np.asarray(self.dem.sample(la[:, None], lo[None, :], zoom), np.float32)
        inner = z[2:-2, 2:-2]
        land = inner[np.isfinite(inner) & (inner > 0.5)]
        if land.size == 0:
            cell.ground = False
            return False
        zmin, zmax = int(np.floor(land.min())), int(np.ceil(land.max()))
        ef = fast._ef
        pr, pc = ef.snowobs_ims_pixels(np.array([s, s, n, n, 0.5 * (s + n)]), np.array([w, e, w, e, 0.5 * (w + e)]))
        if (pr < 0).any():
            gz = tuple(np.zeros(0, t) for t in (np.int32, np.int8, np.int32, np.int32, np.uint32, np.int64, np.int64))
        else:
            r0, r1, c0, c1 = int(pr.min()) - 2, int(pr.max()) + 2, int(pc.min()) - 2, int(pc.max()) + 2
            gz_, ga, gla, glo, gn = ef.snowobs_ground_ims(z, n + m, w - m, res, r0, c0, r1 - r0 + 1, c1 - c0 + 1)
            ix = np.arange(gz_.size)
            box = (int(round(s * 1e5)), int(round(w * 1e5)), int(round(n * 1e5)), int(round(e * 1e5)))
            keep = (gn > 0) & (gla >= box[0]) & (gla < box[2]) & (glo >= box[1]) & (glo < box[3])
            ix = ix[keep]
            gz = (gz_[keep], ga[keep], gla[keep], glo[keep], gn[keep], r0 + ix // (c1 - c0 + 1),
                  c0 + ix % (c1 - c0 + 1))
        cell.ground = gz + (zmin, zmax)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp.npz"
        np.savez(tmp, z=gz[0], aspect=gz[1], lat=gz[2], lon=gz[3], n=gz[4], r=gz[5], c=gz[6], zmin=zmin, zmax=zmax)
        os.replace(tmp, path)
        return cell.ground

    # -- the clear-satellite rule's maps (the near ring)
    def _cmap(self):
        """(rgb, value) lists of the NDSI layers' GIBS colour map (kept on disk once fetched)."""
        cm = getattr(self, "_cmap_cache", None)
        if cm is not None:
            return cm
        import xml.etree.ElementTree as ET
        path = os.path.join(self.dir, "gibs", "MODIS_NDSI_Snow_Cover.xml")
        if os.path.exists(path):
            with open(path, "rb") as f:
                body = f.read()
        else:
            body = self.fetch_bytes(GIBS_CMAP_URL)
            if body is None:
                raise IOError("snow field: no GIBS colour map")
            self._keep(path, body)
        rgb, val = [], []
        for e in ET.fromstring(body).iter():
            if e.tag.endswith("ColorMapEntry"):
                sv = (e.get("sourceValue") or "").strip("[]")
                r, g, b = (int(x) for x in e.get("rgb").split(","))
                if sv.isdigit() and int(sv) <= 255:
                    rgb.append(r << 16 | g << 8 | b)
                    val.append(int(sv))
        self._cmap_cache = (rgb, val)
        return self._cmap_cache

    def _keep(self, path, body):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.part"
        with open(tmp, "wb") as f:
            f.write(body)
        os.replace(tmp, path)

    def _gibs_tile(self, layer, day, row, col):
        """A GIBS NDSI tile's data values (uint8 512 x 512), None when not published (kept on disk: a past day's
        tiles never change)."""
        cache = getattr(self, "_tiles", None)
        if cache is None:
            cache = self._tiles = {}
        k = (layer, day, row, col)
        if k in cache:
            return cache[k]
        path = os.path.join(self.dir, "gibs", layer, day.isoformat(), f"{row}_{col}.png")
        if os.path.exists(path):
            with open(path, "rb") as f:
                body = f.read()
        else:
            body = self.fetch_bytes(GIBS_URL.format(layer=layer, date=day.isoformat(), row=row, col=col))
            if body is None:
                cache[k] = None
                return None
            self._keep(path, body)
        rgb, val = self._cmap()
        v = fast._ef.snowobs_gibs_values(body, rgb, val)
        cache[k] = v
        while len(cache) > 64:
            cache.pop(next(iter(cache)))
        return v

    def _prune_gibs(self, today):
        d = os.path.join(self.dir, "gibs")
        if not os.path.isdir(d):
            return
        import shutil
        for layer in CLEAR_LAYERS:
            ld = os.path.join(d, layer)
            if not os.path.isdir(ld):
                continue
            for day in os.listdir(ld):
                try:
                    old = (today - datetime.date.fromisoformat(day)).days > GIBS_KEEP_DAYS
                except ValueError:
                    continue
                if old:
                    shutil.rmtree(os.path.join(ld, day), ignore_errors=True)

    def _gibs_ground(self, cell):
        """The ground under the GIBS pixels of a cell (their global row / column on the level-7 grid), kept on disk."""
        if cell.gground is not None:
            return cell.gground
        ci, cj = cell.key
        path = os.path.join(self.dir, "ground", f"v{GROUND_VERSION}_{NATIVE}_gibs_z{GROUND_ZOOM}", f"{ci}_{cj}.npz")
        if os.path.exists(path):
            with np.load(path) as g:
                cell.gground = tuple(g[k] for k in ("z", "aspect", "lat", "lon", "n", "r", "c"))
            return cell.gground
        s, w, n, e = cell_box(ci, cj)
        res, m = GROUND_RES, 2 * GROUND_RES
        rows, cols = int(round((n - s + 2 * m) / res)), int(round((e - w + 2 * m) / res))
        la = (n + m) - (np.arange(rows) + 0.5) * res
        lo = (w - m) + (np.arange(cols) + 0.5) * res
        z = np.asarray(self.dem.sample(la[:, None], lo[None, :], GROUND_ZOOM), np.float32)
        px = GIBS_DEG / GIBS_PX
        r0, r1 = int(math.floor((90.0 - (n + m)) / px)), int(math.floor((90.0 - (s - m)) / px))
        c0, c1 = int(math.floor((w - m + 180.0) / px)), int(math.floor((e + m + 180.0) / px))
        gz, ga, gla, glo, gn = fast._ef.snowobs_ground_grid(z, n + m, w - m, res, 90.0 - r0 * px, -180.0 + c0 * px, px,
                                                           r1 - r0 + 1, c1 - c0 + 1)
        box = (int(round(s * 1e5)), int(round(w * 1e5)), int(round(n * 1e5)), int(round(e * 1e5)))
        keep = (gn > 0) & (gla >= box[0]) & (gla < box[2]) & (glo >= box[1]) & (glo < box[3])
        ix = np.arange(gz.size)[keep]
        cell.gground = (gz[keep], ga[keep], gla[keep], glo[keep], gn[keep], r0 + ix // (c1 - c0 + 1),
                        c0 + ix % (c1 - c0 + 1))
        g = cell.gground
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp.npz"
        np.savez(tmp, z=g[0], aspect=g[1], lat=g[2], lon=g[3], n=g[4], r=g[5], c=g[6])
        os.replace(tmp, path)
        return cell.gground

    def _clear_counts(self, cell, k0, n):
        """The band counts of the latest clear VIIRS / MODIS day of a cell (the CLEAR_DAYS before today, VIIRS first),
        None when none saw CLEAR_SEEN of its land."""
        g = self._gibs_ground(cell)
        if g is None or g[0].size == 0:
            return None
        today = datetime.datetime.fromtimestamp(self.clock(), datetime.timezone.utc).date()
        rr, cc = g[5], g[6]
        trow, tcol = rr // GIBS_PX, cc // GIBS_PX
        tiles = sorted(set(zip(trow.tolist(), tcol.tolist())))
        s, w, nn, e = cell_box(*cell.key)
        box = (int(round(s * 1e5)), int(round(w * 1e5)), int(round(nn * 1e5)), int(round(e * 1e5)))
        for back in range(1, CLEAR_DAYS + 1):
            day = today - datetime.timedelta(days=back)
            for layer in CLEAR_LAYERS:
                vals = np.full(g[0].size, 255, np.uint8)
                ok = True
                for tr, tc in tiles:
                    v = self._gibs_tile(layer, day, tr, tc)
                    if v is None:
                        ok = False
                        break
                    m = (trow == tr) & (tcol == tc)
                    vals[m] = v[rr[m] - tr * GIBS_PX, cc[m] - tc * GIBS_PX]
                if not ok:
                    continue
                land = (vals != 237) & (vals != 239)
                if (vals <= 100).sum() < CLEAR_SEEN * max(1, int(land.sum())):
                    continue
                obs = fast._ef.snowobs_classes(vals, "ndsi", CLEAR_NDSI)
                return fast._ef.snowobs_cell_counts(g[0], g[1], g[2], g[3], g[4], obs, box, k0, n).astype(np.int64)
        return None

    def _counts(self, cell, day_win, k0, n):
        """The cell's band counts from one IMS day's window (None: no map there)."""
        g = cell.ground
        if not g or g[0].size == 0 or day_win is None:
            return None
        r0, c0, win = day_win[:3]
        rr, cc = g[5] - r0, g[6] - c0
        ok = (rr >= 0) & (cc >= 0) & (rr < win.shape[0]) & (cc < win.shape[1])
        obs = np.zeros(g[0].size, np.uint8)
        obs[ok] = win[rr[ok], cc[ok]]
        s, w, nn, e = cell_box(*cell.key)
        box = (int(round(s * 1e5)), int(round(w * 1e5)), int(round(nn * 1e5)), int(round(e * 1e5)))
        return fast._ef.snowobs_cell_counts(g[0], g[1], g[2], g[3], g[4], obs, box, k0, n).astype(np.int64)

    def _lake_ice(self, cell, obs_days, recs, upto, utc, z_cell, lat_e2, k_lo, rows):
        """The cell's lake ice [(row k, small lakes' share 0..8, wide lakes')] for its snow table's rows, and what the maps
        say of its wide lakes now: snowice.rs, with the newest two IMS days' water and ice pixels among the cell's.
        utc: the hour of the update's clock (s; every_hour's), whose hour of the day the kernel counts back to midnight by
        and whose day the maps' age is counted from: one reading of the clock for all the cells of an update (_make's)."""
        ef, g, ims = fast._ef, cell.ground, []
        if g[0].size:
            z, r, c = (np.ascontiguousarray(a, t) for a, t in ((g[0], np.int32), (g[5], np.int64), (g[6], np.int64)))
            for day, (r0, c0, _classes, _box, raw) in obs_days[:2]:
                ims.append((day.toordinal(),
                            *ef.snowice_ims(np.ascontiguousarray(raw, np.uint8), int(r0), int(c0), r, c, z)))
        today = datetime.datetime.fromtimestamp(utc, datetime.timezone.utc).date().toordinal()
        return ef.snowice_rows(recs, upto, int(utc // 3600 % 24), z_cell, lat_e2, k_lo, rows, ims, today, cell.lakes,
                               cell.ice)

    # -- forcing and tables
    def _slot(self, ring):
        return fast.snow_clock().snow_slot(self.clock(), SLOT_S[ring])

    @staticmethod
    def _pkey(point):
        return (round(float(point[0]), 4), round(float(point[1]), 4))

    def _missing(self, points, ring):
        """The points whose forcing for this refresh slot is not had yet (forcing is reused by location and slot: a
        ring that moved within its slot asks only for its new points)."""
        slot = self._slot(ring)
        return [q for q in points if (self._pkey(q), ring, slot) not in self.fcache]

    def _admit(self, group, n_new, n_core, extra=0.0):
        """May a group ("core": the anchor's nearest cells, "rest": the rest of the near ring, "far") ask Open-Meteo
        for n_new locations now? The core within the day's weight cap; the rest and the far ring only with the core's
        hourly weight (n_core locations) reserved for the hours left in the UTC day after this one. extra: weight this
        update spends first (the core's). Checked before any of the ring's work (the IMS days, the ground, the kernel)."""
        now = self.clock()
        today = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).date()
        day, used = self.weight_day
        if day != today:
            used = 0.0
        w = (om_weight(n_new) if n_new else 0.0) + extra
        if group != "core" and n_core:
            left_h = math.ceil((86400.0 - now % 86400.0) / REFRESH_NEAR_S) - 1
            w += om_weight(n_core) * max(0, left_h)
        return used + w <= WEIGHT_CAP

    def _defer(self, ring, why):
        """A ring held back until the day's weight refills (the next UTC midnight): no retry on every pose meanwhile."""
        now = self.clock()
        until = fast.snow_clock().snow_midnight(now)
        self.retry[ring] = (until, self.retry.get(ring, (0.0, 0))[1], now)
        log.info("snow field: the %s ring waits for the next day's Open-Meteo weight (%s, cap %d)", ring, why,
                 WEIGHT_CAP)

    def _forcing(self, points, ring, kind="background"):
        """[(records, times, z_cell)] of the points, those not had for this slot fetched (one request a
        LOCATIONS_MAX), the rest from the cache. A failed request raises (update: the ring's retry); the weight of
        one that was not answered is given back."""
        import snow as snowmod
        import weather
        slot = self._slot(ring)
        # (the road crews' look-ahead still whole in the slot's last hour; no more weight: om_weight, to 336 h)
        ahead = weather.SNOW_AHEAD_H + int(SLOT_S[ring] // 3600) - 1
        need = [q for q in points if (self._pkey(q), ring, slot) not in self.fcache]
        for i in range(0, len(need), LOCATIONS_MAX):
            part = need[i:i + LOCATIONS_MAX]
            if not self._spend(om_weight(len(part))):
                raise _Deferred("weight cap")
            try:
                body = self.fetch_json(hourly_url_many(part, ahead=ahead), kind)
            except Exception:
                self._spend(-om_weight(len(part)))      # (not asked after all: the day's weight given back)
                raise
            body = body if isinstance(body, list) else [body]
            if len(body) != len(part):
                raise IOError(f"snow field: {len(body)} answers for {len(part)} locations")
            for q, om in zip(part, body):
                recs, times, z_cell, _off = snowmod.records(om)
                self.fcache[(self._pkey(q), ring, slot)] = (recs, times, z_cell)
        for k in [k for k in self.fcache if k[2] < self._slot(k[1]) - 1]:
            del self.fcache[k]
        return [self.fcache[(self._pkey(q), ring, slot)] for q in points]

    def _road_height(self, cell, rows):
        """The height (m) a near cell's roads are evaluated at, the player's never: the median of its land that its
        table's rows (S1) call white, as the shares only show in snow and one set serves the whole cell (at the median
        of all its land, below the snow line, a pass road was drawn bare through full snow). White: 8/8 on both sides;
        with none, any cover (a thin cover the maps saw reaches down to land where the kernel has no snow at all); with
        none, all the land. From the IMS pixels' ground; past the IMS grid (the south) the GIBS pixels', a speck of land
        its relief's middle."""
        at = [r[0] for r in rows]
        both = [r[1] + r[3] for r in rows]
        for ground in (self._ground, self._gibs_ground):
            z = ground(cell)[0]
            z = np.sort(z[z > 0])
            if z.size:
                cover = dnp.interp(z, at, both)     # (linear between the rows, held past their ends: snowlook.rs)
                z = next(v for v in (z[cover >= 16], z[cover > 0], z) if v.size)
                return int(z[z.size // 2])
        return (cell.ground[7] + cell.ground[8]) // 2

    def _road_shares(self, cell, rows, recs, times, upto, z_cell):
        """A near cell's 15 road shares (snowcover.Table.road) from its own forcing, as the single table has them
        (snow.py message, w2_table): at its _road_height by its new rows, under its centre's plow regime."""
        import snow as snowmod
        raw = {}
        snowmod.message(recs, upto, times[upto], *cell.point, self._road_height(cell, rows), int(z_cell),
                        snowmod.regime_lookup(*cell.point)[0], raw=raw)
        return road_shares(raw)

    def _roads(self, cell, look, now, recs, times, upto, z_cell):
        """next_roads of a near cell's new table with rows look (an expired table counts for none)."""
        raw = self._road_shares(cell, look, recs, times, upto, z_cell)
        old = cell.table if abs(now - cell.made) <= TABLE_TTL_S else None
        return next_roads(old, cell.road_next, look, raw, times[upto])

    def _make(self, cells, forcing, obs_days, staged):
        """The tables of cells (each with its forcing (records, times, z_cell)); the region's seed from all of them.
        Staged (staged["tables"][key] = (table, states, z_cell, rows, made, road_next, (ice, lakes, pixels))): published
        on the event loop with the renders' invalidation (publish), never here."""
        import snow as snowmod
        import snowcover
        ef = fast._ef
        now = self.clock()
        forcing = [(*window(recs, times, now), z) for recs, times, z in forcing]
        seed = [(int(z), int(r[0, 9]) if r.shape[0] and r[0, 9] != snowmod.MISSING else snowmod.MISSING)
                for r, t, _i, z in forcing if t]
        out = staged["tables"]
        for cell, (recs, times, upto, z_cell) in zip(cells, forcing):
            if not times:
                continue
            g = self._ground(cell)
            if not g:
                out[cell.key] = (None, [], None, None, now, None, ([], None, ()))
                continue
            zmin, zmax = g[7], g[8]
            k0, n = ef.snowfield_rows(zmin, zmax)
            today = self._counts(cell, obs_days[0][1] if obs_days else None, k0, n)
            pair = len(obs_days) > 1 and (obs_days[0][0] - obs_days[1][0]).days == 1
            before = self._counts(cell, obs_days[1][1] if pair else None, k0, n)
            clear = None
            if not cell.far:            # (the clear-satellite rule: the near ring's cells)
                try:
                    clear = self._clear_counts(cell, k0, n)
                except Exception as e:      # (GIBS down: IMS alone this time)
                    log.info("snow field: no clear day for %s: %s: %s", cell.key, type(e).__name__, e)
            lat_e2 = int(round((cell_box(*cell.key)[0] + CELL_DEG / 2) * 100))
            k_lo, rows, states, _runs = ef.snowfield_table(recs, upto, int(z_cell), lat_e2, zmin, zmax, seed,
                                                           today, k0, before, k0, cell.states, clear=clear,
                                                           k0_clear=k0)
            # (the hours to the last midnight by the clock: a missing one moves no lake in the middle of a day)
            ice, lakes = self._lake_ice(cell, obs_days, *every_hour(recs, times, now), int(z_cell), lat_e2, k_lo, rows)
            look = tuple(tuple(int(v) for v in (r[0], r[1], r[2], r[3], r[4], r[6], *i[1:])) for r, i in zip(rows, ice))
            new = road_next = None
            if any(r[1] > 0 or r[3] > 0 for r in look):
                road = snowcover.NO_ROAD
                if not cell.far:
                    road, road_next = self._roads(cell, look, now, recs, times, upto, z_cell)
                new = snowcover.Table(look, road, int(lakes[0]))
            elif lakes[0]:          # (no snow, but a lake whose ice the maps know: its neighbours' photos ask)
                new = snowcover.lake_table(look)
            out[cell.key] = (new, states, int(z_cell), rows, now, road_next,
                             (ice, lakes, (g[0], g[2], g[3]) if g[0].size else None))

    def _ring_key(self, ring, lat, lon):
        return (cell_of(lat, lon), self._slot(ring))

    def due(self, lat, lon):
        """Is a ring's work due round (lat, lon) (a new anchor cell, a new refresh slot), and not held back (a failed
        ring's retry time, a ring waiting for the day's weight)?"""
        now = self.clock()
        return any(self.refreshed.get(r) != self._ring_key(r, lat, lon) and not self._held(r, now)
                   for r in ("near", "far"))

    def _held(self, ring, now):
        """Does a ring wait for its next try? Not on a clock set back to before its last one: it could for days."""
        until, _, since = self.retry.get(ring, (0.0, 0, 0.0))
        return fast.snow_clock().snow_held(now, since, until)

    def update(self, lat, lon, ring="near"):
        """(executor) The anchor at (lat, lon): one ring's due work ("near": hourly, its own forcing a cell, asked for
        as demand: the teleport's own place is never dropped; "far": every 6 h, a 1-degree block's forcing, background,
        only with the near ring's weight for the day reserved), the IMS days once a day. Returns a staged result (the
        cells' new tables, the cells gone) for publish on the event loop, or None (nothing due, held back, failed):
        nothing drawn changes here."""
        now = self.clock()
        near, far = rings(lat, lon, NEAR_KM, FAR_KM)
        far_cells = {c for v in far.values() for c in v}
        staged = {"ring": ring, "key": self._ring_key(ring, lat, lon), "tables": {}, "gone": []}
        with self.lock:
            # (S-6: a table older than a day, or out of the rings, goes (at publish): never another place's snow; one
            # made more than a day ahead was, before the clock was set back)
            keep = set(near) | far_cells
            staged["gone"] = [k for k, c in self.cells.items()
                              if k not in keep or (c.made and abs(now - c.made) > TABLE_TTL_S)]
            for k in keep:
                if k not in self.cells:
                    s_, w_, n_, e_ = cell_box(*k)
                    self.cells[k] = _Cell(k, (0.5 * (s_ + n_), 0.5 * (w_ + e_)))
                c = self.cells[k]
                tier = k in far_cells
                if c.far != tier:       # (both ways, every time: the ground from the tier's zoom, the clear day near)
                    c.far, c.ground = tier, None
        self._prune_gibs(datetime.datetime.fromtimestamp(now, datetime.timezone.utc).date())
        if self.refreshed.get(ring) == staged["key"] or self._held(ring, now):
            return staged if staged["gone"] else None
        core_pts = [self.cells[k].point for k in near[:CORE_CELLS]]
        rest_pts = [self.cells[k].point for k in near[CORE_CELLS:]]
        rest_ok = False
        if ring == "near":
            n_core = len(self._missing(core_pts, "core"))
            if not self._admit("core", n_core, len(core_pts)):
                self._defer(ring, f"{n_core} new locations")
                return staged if staged["gone"] else None
            n_rest = len(self._missing(rest_pts, "rest"))
            # (the rest of the near ring: when the budget allows with the core's reserve, else its last forcing)
            rest_ok = not n_rest or self._admit("rest", n_rest, len(core_pts),
                                                om_weight(n_core) if n_core else 0.0)
            pts = core_pts
        else:
            pts = list(far)
            if not self._admit("far", len(self._missing(pts, "far")), len(core_pts)):
                self._defer(ring, f"{len(self._missing(pts, 'far'))} new locations")
                return staged if staged["gone"] else None
        try:
            box = self._ims_box(lat, lon)
            obs = self._ims_newest(box) if box is not None else []
            if ring == "near":
                core = [self.cells[k] for k in near[:CORE_CELLS]]
                forcing = self._forcing(core_pts, "core", "demand")
                rest = [self.cells[k] for k in near[CORE_CELLS:]]
                rforcing = None
                if rest and rest_ok:
                    try:
                        rforcing = self._forcing(rest_pts, "rest", "demand")
                    except _Deferred:
                        rforcing = None
                if rforcing is None and rest:
                    # (not admitted: the rest's cells refreshed from forcing still had for this slot, the others kept)
                    had = [(c, self.fcache.get((self._pkey(c.point), "rest", self._slot("rest")))) for c in rest]
                    rest = [c for c, h in had if h is not None]
                    rforcing = [h for _c, h in had if h is not None]
                # (one seed region for the whole near ring: the core's and the rest's model cells together)
                self._make(core + rest, forcing + list(rforcing or []), obs, staged)
            elif pts:
                forcing = self._forcing(pts, "far", "background")
                for bc, f in zip(pts, forcing):
                    cells = [self.cells[k] for k in far[bc]]
                    self._make(cells, [f] * len(cells), obs, staged)
        except _Deferred as e:
            self._defer(ring, str(e))
            return staged if staged["gone"] else None
        except Exception as e:      # (network, a DEM tile: this ring again after the backoff)
            fails = self.retry.get(ring, (0.0, 0))[1] + 1
            wait = retry_wait(fails)
            self.retry[ring] = (now + wait, fails, now)
            log.info("snow field: the %s ring round %.2f, %.2f failed: %s: %s (again in %.0f s)", ring, lat, lon,
                     type(e).__name__, e, wait)
            return staged if staged["gone"] else None
        self.retry.pop(ring, None)
        staged["done"] = True
        return staged

    def publish(self, staged):
        """(event loop) A staged update in effect: the cells gone dropped, the new tables and bin states taken, the
        ring's refresh noted. Returns the cells whose drawn table changed (the caller invalidates their renders in the
        same step: Service._publish); a cell without a table that came in or went counts beside one with wide lakes' ice,
        the model's or the maps': how far that reaches into it depends on whether it is known (snowlook.rs wide_ice). A
        cell whose ground is another now, or came in or went, can change the heights the lakes of a texture stand at,
        and with them the ice it reads: _ground_reach's cells, where any ice differs by height."""
        import snowcover
        changed, blank, ground = [], [], []
        with self.lock:
            tables = staged.get("tables", {})
            iced = {k for k, c in self.cells.items() if self._wide_ice(c.table)}
            known = {k for k, c in self.cells.items() if c.pixels is not None}
            for k in staged.get("gone", ()):
                if k in tables:
                    continue            # (its fresh table replaces the expired one: Codex on a656188c)
                c = self.cells.pop(k, None)
                if c is not None and c.table is not None:
                    changed.append(k)
                elif c is not None and c.made:
                    blank.append(k)
                if c is not None and c.pixels is not None:
                    ground.append(k)
            for k, (table, states, z_cell, rows, made, road_next, ice) in staged.get("tables", {}).items():
                c = self.cells.get(k)
                if c is None:
                    continue
                if not c.made and table is None:
                    blank.append(k)
                c.states, c.z_cell, c.rows, c.made, c.road_next = states, z_cell, rows, made, road_next
                was = c.pixels
                c.ice, c.lakes, c.pixels = ice
                if not _same_ground(was, c.pixels):
                    ground.append(k)
                if table != c.table:
                    c.table = table
                    changed.append(k)
            if blank:
                iced |= {k for k, c in self.cells.items() if self._wide_ice(c.table)}
                wrap = int(360 / CELL_DEG)
                changed += [(ci, cj) for ci, cj in blank if any(
                    ((ci + i) % wrap, cj + j) in iced for i in (-1, 0, 1) for j in (-1, 0, 1))]
            # (a table that is another now, or went, is named itself, and its textures are within reach of it)
            if ground and any(_ice_by_height(c.table) for c in self.cells.values()):
                known |= {k for k, c in self.cells.items() if c.pixels is not None}
                changed += sorted(_ground_reach(ground, known) - set(changed))
            if staged.get("done"):
                self.refreshed[staged["ring"]] = staged["key"]
        if changed:
            self.changes += 1
            log.info("snow field: %s ring, %d cells changed (%d with snow)", staged.get("ring"), len(changed),
                     sum(1 for c in self.cells.values() if snowcover._has_cover(c.table)))
        return changed

    @staticmethod
    def _wide_ice(table):
        """Has a table any wide lakes' ice, the model's or seen on the maps?"""
        return table is not None and any(r[-1] > 0 for r in table.rows)

    def _ims_box(self, lat, lon):
        """The IMS window (r0, r1, c0, c1) round the rings, or None (the southern hemisphere); from the anchor cell's
        centre, so it stays one window (and the day's file is read once) while the anchor stays in its cell."""
        s_, w_, n_, e_ = cell_box(*cell_of(lat, lon))
        lat, lon = 0.5 * (s_ + n_), 0.5 * (w_ + e_)
        span = FAR_KM / 111.2 + CELL_DEG
        spl = span / max(0.05, dmath.cos(math.radians(min(abs(lat) + span, 89.0))))
        la = np.clip(np.array([lat - span, lat - span, lat + span, lat + span, lat]), -89.9, 89.9)
        lo = np.array([lon - spl, lon + spl, lon - spl, lon + spl, lon])
        r, c = fast._ef.snowobs_ims_pixels(la.astype(np.float64), lo.astype(np.float64))
        ok = r >= 0
        if not ok.any():
            return None
        return (max(0, int(r[ok].min()) - 4), min(24575, int(r[ok].max()) + 4),
                max(0, int(c[ok].min()) - 4), min(24575, int(c[ok].max()) + 4))

    def provider(self, south, west, north, east):
        """snowcover's provider: a Field of the cells' S1 tables (None: no snow known in the box)."""
        import snowcover
        with self.lock:
            cells = {k: c.table for k, c in self.cells.items() if c.table is not None}
            ground = {k: c.pixels for k, c in self.cells.items() if c.pixels is not None}
            loaded = frozenset(k for k, c in self.cells.items() if c.made)
        if not cells:
            return None
        return snowcover.Field(CELL_DEG, cells=cells, ground=ground, loaded=loaded)


def make(dem, net, cache_dir):
    """The server's SnowField (earthd, when the part is on): Open-Meteo and the IMS days through the server's
    netfetch.Fetcher (its policies: api.open-meteo.com, noaadata.apps.nsidc.org), its files under cache_dir/snowfield
    (the IMS days prune themselves to IMS_KEEP; a cell's ground is a few kB)."""
    import json
    import netfetch

    def fetch_json(url, kind="background"):
        with netfetch.stale_ok():
            return json.loads(net.get(url, kind=kind).body.decode("utf-8"))

    def fetch_bytes(url):
        try:
            # (demand: one file a day, waited for in the field's executor; background was dropped whenever the
            # host's bucket was low, and the field ran without the map)
            return net.get(url, kind="demand").body
        except netfetch.NotFound:        # (the day's file not published yet)
            return None

    return SnowField(dem, fetch_json, fetch_bytes, os.path.join(cache_dir, "snowfield"))


_Road = namedtuple("_Road", "hour rows z road pending tries retry_at")
_Road.__doc__ = """A near cell's road shares, one record a cell (PackField.roads).

hour, rows: the pack's hour they are settled through and the table rows they were made for; z: the height (m) the roads
are at (None: no land, no road); road, pending: the shares and what waits (next_roads); tries: 0, final: z is the cell's
own ground's; else how often in a row its ground could not be read, the pack's cell height standing in for it, asked for
again at retry_at (monotonic)."""

_Place = namedtuple("_Place", "cell aid until", defaults=(None, math.inf))
_Place.__doc__ = """A place the pack's snow is drawn round: a cell, whatever the spot in it; aid, until: of one being
prepared, its anchor's id and when (monotonic) it is given up."""


class _Absent(OSError):
    """No ground on disk, and no DEM to ask."""


class _Heights(SnowField):
    """The heights the pack's cells' roads are evaluated at: only the live field's ground and its files, never updated.
    Without a dem: from the files alone. It keeps no cell, takes no lock and remembers no failure."""

    def __init__(self, dem, cache_dir):
        super().__init__(SimpleNamespace(sample=self._sample), None, None, os.path.join(cache_dir, "snowfield"))
        self.source = dem

    def _sample(self, lat, lon, zoom):
        """The DEM's heights; ones that stand in for a failed download (it says so: revisit.fault) are a failure, so
        none reaches the disk or is taken for the sea."""
        import revisit
        if self.source is None:
            raise _Absent("no ground on disk")
        with revisit.scope() as read:
            z = self.source.sample(lat, lon, zoom)
        if read.n > 0:
            raise OSError("no heights but a stand-in's")
        return z

    def height(self, cell, rows):
        """_road_height of a cell with these table rows, or None without land in our DEM."""
        land = _Cell(cell, None)
        return self._road_height(land, rows) if self._ground(land) else None


def _tiles(cell):
    """The DEM tiles under a cell's ground samples (SnowField._ground)."""
    from dem import _tile_xy
    s, w, north, e = cell_box(*cell)
    m = 2 * GROUND_RES
    x0, y0 = _tile_xy(north + m, w - m, GROUND_ZOOM)
    x1, y1 = _tile_xy(s - m, e + m, GROUND_ZOOM)
    n = 2 ** GROUND_ZOOM            # (across the dateline x1 is the smaller)
    return {((x0 + i) % n, y) for i in range((x1 - x0) % n + 1) for y in range(y0, y1 + 1)}


class PackField:
    """Publish S1 tables from the pinned build as its shards arrive.

    There are up to two places (places): the player's, which follows the poses (pin_home), and the one an anchor is
    being prepared for (prepare), where the player is not yet: the game goes on at the old place meanwhile. The second
    ends (end) at a commit, where it is the player's, or when its request fails, at the next request, or after
    PACK_PREPARED_S. The rings and the road shares are those of both.

    The snow (anchor, update, publish) reads no DEM. The shards a place needs, and which ring brings each, follow from
    its cell (_round); those kept for the places from the two cells (_kept): all the player's, and of the one being
    prepared the nearest there is room for. A ring is due while the snapshot lacks one of them (_due): nothing says it
    is done, so a shard pushed out is asked for again by the place that needs it.

    The road shares of the cells near the places are a product of their own: one record a cell (roads: a function of
    the pack, the cell, its rows, the hour and its height alone), made by roads_pass and laid over the tables whenever
    the field is made (_show). What is missing is worked out from the records, the places and the snapshot (_missing);
    nothing else says what is done, so the jobs may end in any order.

    The state is written on the event loop only, the places and the records' dict replaced whole."""

    def __init__(self, pack, dem, cache_dir):
        import snowcover

        class Field(snowcover.Field):
            def table(self, ci, cj):
                return self.cells.get((ci % 1440, cj))

        self.pack = pack
        self.field_type = Field
        self.snapshot = (None, {}, None)
        self.late = {}              # shard -> (hour, when it is asked for again (monotonic)): it did not come
        self.round = {}             # cell -> its _round
        self.on_disk, self.heights = _Heights(None, cache_dir), _Heights(dem, cache_dir)
        self.roads = {}             # cell -> _Road
        self.places = (None, None)  # the player's _Place, the one being prepared
        self.shown = ()             # the cells (cells()) the snapshot's field was laid for
        self.near = ((), {})        # (cells, their _near)

    def _read(self, key, hour, kind):
        import snowcover
        from snowpack import NativePanic, native_call

        if key not in self.pack.refs:
            return {}
        shard = self.pack.shard(key, kind)
        if shard is None:
            return None if self.pack.retryable(key) else {}
        tables = {}
        try:
            for cell in native_call(shard.cells):
                rows = native_call(shard.look, *cell, hour)
                if rows is not None:
                    tables[cell] = snowcover.Table(tuple(map(tuple, rows)), snowcover.NO_ROAD)
        except NativePanic as e:
            self.pack.fail_shard(key, e)
            return {}
        except Exception as e:      # (a bug: this shard late, the others drawn)
            log.warning("snow pack: shard %s: %s: %s", key, type(e).__name__, e)
            return None
        return tables

    @property
    def place(self):
        """The player's cell (None: nowhere yet)."""
        return self.places[0] and self.places[0].cell

    def cells(self):
        """The cells of the places, the one being prepared first."""
        return tuple(dict.fromkeys(p.cell for p in reversed(self.places) if p is not None))

    def _move(self, player, prepared):
        before, self.places = self.cells(), (player, prepared)
        cells = self.cells()
        if cells and cells != before:
            self.pack.pin_home(self.pack.shard_of(*cells[0]))

    def pin_home(self, lat, lon):
        """(event loop) A pose: the player is at (lat, lon)."""
        prepared = self.places[1]
        if prepared is not None and time.monotonic() >= prepared.until:
            prepared = None
        self._move(_Place(pack_cell_of(lat, lon)), prepared)

    def prepare(self, lat, lon, aid):
        """(event loop) Anchor aid is asked for with the player to come to (lat, lon); the last one asked for ends."""
        self._move(self.places[0], _Place(pack_cell_of(lat, lon), aid, time.monotonic() + PACK_PREPARED_S))

    def end(self, aid, committed=False):
        """(event loop) Anchor aid's request is over: its place is given up, or, committed, the player's from now on
        (the poses under it follow). A commit ends any other's too: the game waits for one anchor at a time."""
        player, prepared = self.places
        if prepared is not None and (committed or prepared.aid == aid):
            self._move(prepared if committed and prepared.aid == aid else player, None)

    def anchor(self, lat, lon):
        """Stage the anchor's shard alone, ahead of its first terrain and texture keys."""
        hour = self.pack.hour()
        key = self.pack.shard_of(*pack_cell_of(lat, lon))
        _, known, _ = self.snapshot
        tables = {} if hour is None or (key in known and known[key][0] == hour) else {
            key: self._read(key, hour, "urgent")}
        return hour, tables, None

    @staticmethod
    def _middle(cell):
        s, w, n, e = cell_box(*cell)
        return 0.5 * (s + n), 0.5 * (w + e)

    def _round(self, cell):
        """{shard: its ring} of the PACK_VISIBLE_MAX nearest shards within FAR_KM of a cell's middle, nearest first: the
        snow of a place there, the same wherever in the cell the player is as either ring starts."""
        got = self.round.get(cell)
        if got is None:
            got = _grid().snow_shards(self._middle(cell), self.pack.refs, NEAR_KM, FAR_KM, PACK_VISIBLE_MAX)
            self.round = {**{c: v for c, v in self.round.items() if c in self.cells()}, cell: got}
        return got

    def _kept(self):
        """{a place's cell: {shard: its ring}}, the one being prepared first: the shards kept for each. The player's are
        all kept; the other gives way, its farthest first, where both are more than PACK_VISIBLE_MAX."""
        player, prepared = self.places
        own = self._round(player.cell) if player is not None else {}
        if prepared is None or player is not None and prepared.cell == player.cell:
            return {player.cell: own} if player is not None else {}
        theirs = self._round(prepared.cell)
        fit = set([key for key in theirs if key not in own][:PACK_VISIBLE_MAX - len(own)])
        kept = {prepared.cell: {key: ring for key, ring in theirs.items() if key in own or key in fit}}
        if player is not None:
            kept[player.cell] = own
        return kept

    def _due(self):
        """[(a place's cell, ring)] with a shard to ask for, those of the place being prepared first; any one when only
        a table of the last hour is to be dropped."""
        hour, now, known, kept = self.pack.hour(), time.monotonic(), self.snapshot[1], self._kept()
        out = []
        for cell, shards in kept.items():
            lacks = {ring for key, ring in shards.items() if self._lacks(key, hour, now)}
            out += [(cell, ring) for ring in ("near", "far") if ring in lacks]
        if kept and not out and any(of != hour and not any(key in shards for shards in kept.values())
                                    for key, (of, _) in known.items()):
            out = [(next(iter(kept)), "near")]
        return out

    def _lacks(self, key, hour, now):
        """Has the snapshot no table of this hour of a shard, that is not held back after a failure?"""
        if self.snapshot[1].get(key, (None,))[0] == hour:
            return False
        of, again = self.late.get(key, (None, 0.0))
        return of != hour or now >= again

    def due(self, lat, lon):
        """Is a ring due round one of the places (they are the field's own: pin_home, prepare)?"""
        return bool(self._due())

    def rings_due(self, lat, lon):
        """(event loop) (lat, lon, ring) for update, one after another as they are due by then, until none is: first
        those of the place at (lat, lon); a place's far ring after its near one, whatever is asked for meanwhile. It
        ends: a ring published leaves none of its shards due (they are there, or late), unless the hour or the places
        changed. So one comes again whose place was committed while it ran, for the shards it had no room for."""
        at = pack_cell_of(lat, lon)
        while todo := self._due():
            at, ring = min(todo, key=lambda k: k[0] != at)
            yield *self._middle(at), ring

    def update(self, lat, lon, ring):
        """(executor) A ring's tables round (lat, lon), staged for publish: its shards kept for the place there, those
        of this hour as they are; None when it has none to ask for and none to drop."""
        hour, now, cell = self.pack.hour(), time.monotonic(), pack_cell_of(lat, lon)
        known, kept = self.snapshot[1], self._kept().get(cell)
        shards = [key for key, of in (self._round(cell) if kept is None else kept).items() if of == ring]
        ask = {key for key in shards if self._lacks(key, hour, now)}
        if not ask and all(of == hour for of, _ in known.values()):
            return None
        home, tables = self.pack.shard_of(*cell), {}
        for key in shards if hour is not None else ():
            if key in ask:
                tables[key] = self._read(key, hour, "urgent" if key == home else "demand")
            elif known.get(key, (None,))[0] == hour:
                tables[key] = known[key][1]
        return hour, tables, cell

    def publish(self, staged):
        """The event loop publishes the new snapshot with its texture invalidations."""
        hour, tables, ring_of = staged
        if hour != self.pack.hour():
            return []
        kept = {key for shards in self._kept().values() for key in shards}
        again = time.monotonic() + PACK_RETRY_S
        self.late = {**{key: v for key, v in self.late.items() if v[0] == hour and key not in tables},
                     **{key: (hour, again) for key, value in tables.items() if value is None}}
        old_hour, old_tables, _ = self.snapshot
        # Hold stale tables only while their shard is still covered by the rings.
        visible = {key: value for key, value in old_tables.items()
                   if hour is not None and (value[0] == hour or not ring_of or key in kept)}
        if hour == old_hour and not tables and len(visible) == len(old_tables):
            return []
        for key, value in tables.items():
            if value is not None:
                visible.pop(key, None)
                visible[key] = hour, value
        # Keep a bounded number of visited shards in the visible snapshot, across teleports: only those no place needs
        # are pushed out, the longest there first.
        for key in [key for key in visible if key not in kept][:max(len(visible) - PACK_VISIBLE_MAX, 0)]:
            del visible[key]
        return self._show(hour, visible)

    def _show(self, hour, visible):
        """The snapshot of these shards' tables, the records of the places' near cells laid over them (a cell without
        one has NO_ROAD; one of the last hour is drawn until its next); returns the cells changed. Without a place
        there is no snow: none of an hour that no job would replace."""
        from snowcover import FIELD_PAD_CELLS

        field = self.snapshot[2]
        old = field.cells if field is not None else {}
        cells = {cell: t for key in sorted(visible) for cell, t in visible[key][1].items()}
        self.shown = self.cells()
        if not self.shown:
            visible, cells = {}, {}
        for cell in self._near(*self.shown):
            if cell in cells and cell in self.roads:
                cells[cell] = cells[cell]._replace(road=self.roads[cell].road)
        self.snapshot = (hour, visible, self.field_type(CELL_DEG, cells=cells) if cells else None)
        changed = [cell for cell in sorted(old.keys() | cells.keys()) if old.get(cell) != cells.get(cell)]
        # The server's invalidation prefilter uses unwrapped boxes.
        pad = FIELD_PAD_CELLS + 1
        changed += [(ci + 1440 if ci < pad else ci - 1440, cj)
                    for ci, cj in changed if ci < pad or ci >= 1440 - pad]
        return changed

    # -- the road shares of the near cells
    def _near(self, *places):
        """{cell: its shard} of the cells with road shares round the places' cells, one place after the other: the
        PACK_ROAD_CELLS nearest of each within NEAR_KM, nearest first."""
        of, near = self.near
        if of != places:
            near = {}
            for place in places:
                cells = _grid().snow_road_cells(*self._middle(place), NEAR_KM, PACK_ROAD_CELLS)
                near.update((cell, self.pack.shard_of(*cell)) for cell in cells)
            self.near = places, near
        return near

    def _missing(self, places, hour, visible, roads, now):
        """[(cell, shard, rows)] of the places' near cells with a table of this hour in visible (the snapshot's shards)
        and no record for it, or one whose ground is due again. First those that never failed and lie on no tile of one
        that did, the nearest first: a tile that never loads holds no other cell back."""
        out = []
        for cell, key in self._near(*places).items() if hour is not None else ():
            of, tables = visible.get(key, (None, ()))
            if of != hour or cell not in tables:    # (a table of the last hour: its new one is on its way)
                continue
            rows, r = tables[cell].rows, roads.get(cell)
            if r is None or r.hour != hour or r.rows != rows or r.tries and r.retry_at <= now:
                out.append((cell, key, rows))
        if len(out) > 1:
            tries = {cell: r.tries for cell, r in roads.items() if r.tries}
            bad = {tile for cell in tries for tile in _tiles(cell)}
            out.sort(key=lambda k: (tries.get(k[0], 0), bool(bad) and not bad.isdisjoint(_tiles(k[0]))))
        return out

    def roads_due(self):
        """Is there a road share to make, or to draw or take away, round the places?"""
        hour, places = self.pack.hour(), self.cells()
        return self.shown != places or bool(
            self._missing(places, hour, self.snapshot[1], self.roads, time.monotonic()))

    def _step(self, shard, cell, rows, hour, old, z):
        """(road shares as ROAD_LEVELS, what waits) of a near cell's table with these rows at the pack's hour, its roads
        at z: the pack's own replay, taken at once in the first hour of the window with these rows and settled over
        every hour since (next_roads), so they never depend on when the cell was first asked for. old: its last record,
        gone on from when it was made at this height for these rows."""
        import snow as snowmod
        import snowcover
        from snowpack import native_call

        if z is None:
            return snowcover.NO_ROAD, None
        if old is None or old.z != z or old.rows != rows:
            old = None
        elif old.hour == hour:
            return old.road, old.pending
        h = hour
        while h > 0 and (old is None or h != old.hour) and \
                tuple(map(tuple, native_call(shard.look, *cell, h - 1) or ())) == rows:
            h -= 1
        table = pending = None
        if old is not None and h == old.hour:
            table, pending, h = snowcover.Table(rows, old.road), old.pending, h + 1
        z_cell, regime = (native_call(shard.info, *cell)[i] for i in (0, 5))
        s, w, n, e = cell_box(*cell)
        for h in range(h, hour + 1):
            t, raw = (self.pack.h0 + h) * 3600, {}
            ground, roads = native_call(shard.point, *cell, h, z)
            # (no band rows of the cell's here, only its roads are read: bare ones)
            snowmod._message_parts(ground, roads, [[0] * 5] * 8, [], t, 0.5 * (s + n), 0.5 * (w + e), z, z_cell, regime,
                                   "pack", raw, True, None)
            road, pending = next_roads(table, pending, rows, road_shares(raw), t)
            table = snowcover.Table(rows, road)
        return table.road, pending

    def _road(self, cell, key, rows, hour, old, now, ground):
        """The record of a near cell for this hour's rows after old (its last one, or None), its height from ground
        (_Heights) where old has none for them; None: ground is on_disk, and the disk does not have it."""
        from snowcover import NO_ROAD
        from snowpack import NativePanic, native_call

        disk = ground is self.on_disk
        z, failed, tries, retry_at = None, False, 0, 0.0
        try:
            shard = self.pack.shard(key)
            if shard is None and self.pack.retryable(key):
                raise OSError("its shard is not there")
            if shard is None:
                pass                        # (a broken one: its snow goes too, at the next hour)
            elif old is not None and not old.tries and (old.z is None or old.rows == rows):
                z = old.z
            elif disk and old is not None and old.z is not None and old.tries:
                if (old.hour, old.rows) == (hour, rows):
                    return None
                z, tries, retry_at = old.z, old.tries, old.retry_at
            else:
                try:
                    z = ground.height(cell, rows)
                except Exception as e:      # (the network, a DEM tile, a file: the pack's cell height meanwhile)
                    if disk:
                        return None
                    failed = True
                    log.info("snow pack: no ground for the roads of cell %s: %s: %s", cell, type(e).__name__, e)
                    z = int(native_call(shard.info, *cell)[0])
            road, pending = self._step(shard, cell, rows, hour, old, z)
        except NativePanic as e:
            self.pack.fail_shard(key, e)
            z, failed, tries, road, pending = None, False, 0, NO_ROAD, None
        except Exception as e:
            if disk:
                return None
            log.info("snow pack: no road shares for cell %s: %s: %s", cell, type(e).__name__, e)
            z, failed, road, pending = None, True, NO_ROAD, None
        if failed:
            tries = 1 + (old.tries if old is not None else 0)
            first, most = PACK_ROAD_RETRY_S
            retry_at = time.monotonic() + min(first * 2.0 ** (tries - 1), most)
        return _Road(hour, rows, z, road, pending, tries, retry_at)

    def roads_pass(self, download=True):
        """(executor) The next batch of records round the places: (hour, {cell: _Road}) for publish_roads, None when
        none is due. First every cell whose height is known or on disk, at once; when there is none, the ground of the
        others is read for PACK_ROAD_BATCH_S after the first, or until a place changes. download False: only the first
        kind, of the cell being prepared and those its near textures read: of one across its edge the next cell's too,
        and FIELD_PAD_CELLS more."""
        from snowcover import FIELD_PAD_CELLS

        hour, places, roads, now = self.pack.hour(), self.cells(), self.roads, time.monotonic()
        todo = self._missing(places, hour, self.snapshot[1], roads, now)
        if todo and not download:
            (ci, cj), n = places[0], FIELD_PAD_CELLS + 1
            todo = [k for k in todo if (k[0][0] - ci + n) % 1440 <= 2 * n and abs(k[0][1] - cj) <= n]
        if not todo and self.shown == places:
            return None
        made = {}
        for cell, key, rows in todo:
            r = self._road(cell, key, rows, hour, roads.get(cell), now, self.on_disk)
            if r is not None:
                made[cell] = r
        if made or not download or self.shown != places:
            return hour, made
        until = math.inf
        while todo and self.cells() == places and time.monotonic() < until:
            cell, key, rows = todo[0]
            made[cell] = self._road(cell, key, rows, hour, roads.get(cell), now, self.heights)
            # (again after each: a ring just drawn may have nearer cells, a failure puts its tile's others last)
            todo = self._missing(places, hour, self.snapshot[1], {**roads, **made}, now)
            until = min(until, time.monotonic() + PACK_ROAD_BATCH_S)
        return hour, made

    def publish_roads(self, staged):
        """(event loop) A pass's records taken and the field drawn with them; returns the cells changed. One of the
        pack's hour now takes the place of any other hour's, a later one's too (the clock was set back). Those of an
        hour that is over meanwhile are taken where there is none of this: a failed read is not made again at once."""
        hour, made = staged
        roads, now = dict(self.roads), self.pack.hour()
        for cell, r in made.items():
            have = roads.get(cell)
            # (two passes may have made the same: the final one stays, or the one that failed last)
            if have is None or (have.hour == now, have.hour) < (hour == now, hour) or have.hour == hour and (
                    have.rows != r.rows or not r.tries or 0 < have.tries <= r.tries):
                roads[cell] = r
        if len(roads) > PACK_ROADS_MAX:
            roads = {cell: roads[cell] for cell in self._near(*self.cells()) if cell in roads}
        self.roads = roads
        return self._show(*self.snapshot[:2])

    def provider(self, south, west, north, east):
        return self.snapshot[2]
