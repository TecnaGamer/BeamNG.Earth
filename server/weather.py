"""Real weather at the player: Open-Meteo current conditions turned into the 'weather' message
(docs/research/2026-10-10-real-weather.md §1, §4.1; measured facts in
docs/research/2026-10-10-weather-probe-results.md).

Open-Meteo (https://open-meteo.com/en/docs) is keyless and free for non-commercial use (< 600
calls/min, 10,000/day); its data are CC BY 4.0, so every place that shows them carries CREDIT
(Server.attribution). Each fetch uses one background GET through netfetch (one at a time, token
bucket at 0.25/s with burst 4, daily caps of 1,000 soft and 1,500 hard requests). Requests use the
project User-Agent without personal details. The `current` block is 15-minutely (`interval` 900 s):
precipitation, rain, showers and snowfall are sums over that interval, so a rate per hour is
value * 3600 / interval. `timezone=auto` adds the place's real UTC offset for the mod's clock.

Per connection (Tracker): fetch at the player's lat/lon when there is no weather yet, every
REFRESH_S, or once the player moved REFETCH_M from the last fetch point; one request in flight; a
failure keeps the last weather and retries after RETRY_S (or the host's Retry-After / circuit-open
time, if longer). Results are cached for every connection by (CELL_DEG cell, SLOT_S slot), the
resolution of the data; concurrent requests for the same cell and slot share one fetch.

derive() keeps the physical quantities (rates, visibility, cloud base, sea-level temperature);
the mapping onto the game's controls (coverage calibration, fog density, wind vectors, rain
fraction) is the mod's (beamngEarth/weather.lua).
"""
import functools
import json
import logging
import os
import threading
import time

import netfetch

log = logging.getLogger("earthd.weather")

API = "https://api.open-meteo.com/v1/forecast"
CURRENT = ("temperature_2m", "dew_point_2m", "relative_humidity_2m", "is_day", "precipitation", "rain",
           "showers", "snowfall", "weather_code", "cloud_cover", "cloud_cover_low", "cloud_cover_mid",
           "cloud_cover_high", "surface_pressure", "wind_speed_10m", "wind_direction_10m", "wind_gusts_10m",
           "visibility", "cape", "lightning_potential")
HOURLY = ("wind_speed_700hPa", "wind_direction_700hPa")      # winds aloft: where the clouds drift
# The puddles' rain history (the puddle plan R1, ~/bnge-tests/puddles/PLAN_FINAL.md 1.5; BNE_PUDDLES=v2): the past
# HIST_HOURS of hourly liquid rain and FAO reference evapotranspiration, asked for in the same request (three more
# hourly variables, past_hours), sent as integers (um) in the message's "hist"; the mod runs its one water store over
# them (wetstate.lua: no copy of that recurrence here). Each hourly value is the sum over the hour BEFORE its time.
PUDDLES_V2 = os.environ.get("BNE_PUDDLES", "").strip().lower() == "v2"
HIST_HOURLY = ("rain", "showers", "et0_fao_evapotranspiration")
HIST_HOURS = 24
CREDIT = "Weather data by Open-Meteo.com"
VERSION = 1                 # weather.v: the message layout

REFRESH_S = 600.0           # new data every 10 min (the models update hourly at best)
REFETCH_M = 25000.0         # ... or after this far from the last fetch point
RETRY_S = 120.0             # after a failed fetch
TIMEOUT_S = 10.0            # per request: the api.open-meteo.com policy (netfetch.POLICIES)
CELL_DEG = 0.1              # cache cell (~11 km); also the lat/lon the message reports
SLOT_S = 900                # cache slot = Open-Meteo's 15-minute `current` step
CACHE_MAX = 256

LAPSE = 0.0065              # K/m, the standard atmosphere (the game applies the same with height)
LCL_M_PER_K = 125.0         # cloud base above ground ~ 125 m per K of dew-point spread (Espy)
MID_BASE_M = 3000.0         # a mid-level deck (3-8 km in Open-Meteo's split) starts at least here
BASE_MIN_AGL, BASE_MAX_AGL = 200.0, 6000.0
FOG_CODES = (45, 48)
FOG_VIS_M = 800.0           # fog codes with a model visibility above this mean fog anyway
SNOW_CODES = tuple(range(71, 78)) + (85, 86)
# The model's weather code with a zero 15-min sum (the code is the hour's): a light floor so a
# code that says it rains shows some rain. (code range, rain mm/h, snow cm/h)
CODE_FLOORS = ((range(51, 58), 0.3, 0.0), (range(61, 68), 1.0, 0.0), (range(80, 83), 1.0, 0.0),
               (range(71, 78), 0.0, 0.5), ((85, 86), 0.0, 0.5), (range(95, 100), 4.0, 0.0))


def url(lat, lon, history=None):
    """history (default PUDDLES_V2): also the past HIST_HOURS of HIST_HOURLY."""
    return _model().url(lat, lon, PUDDLES_V2 if history is None else bool(history))


def history(hourly, now):
    """Completed hours of liquid rain and reference evapotranspiration in micrometres, oldest first."""
    return _model().history(hourly, now)


def fetch(lat, lon, net=None):
    """One Open-Meteo GET (blocking) through net (a netfetch.Fetcher; None = the process-wide one):
    the parsed JSON. Raises netfetch.FetchError (RateLimited / HostUnavailable carry retry_after)."""
    net = net if net is not None else netfetch.default_fetcher()
    # (the weather is no build's input: its failures fault no build, netfetch.stale_ok; it runs in the loop's default
    # executor, where a fault was every running build's, every RETRY_S while offline)
    with netfetch.stale_ok():
        return json.loads(net.get(url(lat, lon), kind="background").body.decode("utf-8"))


# The snow kernel's hourly forcing (winter W1, BNE_WINTER: server/snow.py; ~/bnge-tests/winterplan PROBES.md P9: every
# name valid; past_hours / forecast_hours set the window). snowfall in cm is left out: Open-Meteo makes it
# with a fixed 7:1 ratio; the kernel takes the water equivalent and its own density. 12 variables count ~1.2 calls.
SNOW_HOURLY = ("temperature_2m", "dew_point_2m", "wet_bulb_temperature_2m", "precipitation",
               "snowfall_water_equivalent", "wind_speed_10m", "shortwave_radiation", "soil_temperature_0cm",
               "freezing_level_height", "snow_depth", "relative_humidity_2m", "cloud_cover")

# The hours after the current one that the road crews look ahead (snow.rs SNOW_LOOKAHEAD, the pack's too)
SNOW_AHEAD_H = 6


def hourly_url(lat, lon, past_hours=240, ahead=SNOW_AHEAD_H):
    """The road-surface / snow kernel's request: past_hours before the current hour and ahead after it (snow.py:
    240 + 6 with winter, the pack's memory; 24 + 6 for wet roads alone). Open-Meteo's forecast_hours start with the
    current hour: one more."""
    return _model().hourly_url(lat, lon, int(past_hours), int(ahead) + 1)


def fetch_hourly(lat, lon, past_hours=240, ahead=SNOW_AHEAD_H, net=None):
    """The kernel's hourly forcing at (lat, lon): one Open-Meteo GET (blocking) through net, the parsed JSON, under the
    same "background" limits as fetch (10 s apart, the 500-a-day cap)."""
    net = net if net is not None else netfetch.default_fetcher()
    with netfetch.stale_ok():
        return json.loads(net.get(hourly_url(lat, lon, past_hours, ahead), kind="background").body
                          .decode("utf-8"))


@functools.cache
def _model():
    """Load on first use so a disabled weather service needs no native initialization."""
    import fast
    fast.require(703, "weather observations")
    if getattr(fast._ef, "WEATHER_DERIVE_ABI", None) != 1:
        raise fast.NativeMissing("weather needs WEATHER_DERIVE_ABI 1: " + fast.REBUILD)
    atmosphere = (LAPSE, LCL_M_PER_K, MID_BASE_M, BASE_MIN_AGL, BASE_MAX_AGL, FOG_VIS_M)
    return fast._ef.WeatherDerive(API, ",".join(CURRENT), ",".join(HOURLY), ",".join(HIST_HOURLY),
                                  ",".join(SNOW_HOURLY), HIST_HOURS, VERSION, CREDIT, CELL_DEG,
                                  atmosphere, FOG_CODES, CODE_FLOORS)


def cell(lat, lon):
    """The cache cell (CELL_DEG grid) of a point, as its centre's (lat, lon)."""
    return _model().cell(lat, lon)


def cloud_base(t, td, low, mid, elev):
    """Cloud base in metres above sea level and above model ground."""
    return _model().cloud_base(t, td, low, mid, elev)


def derive(om, lat=None, lon=None):
    """The weather message for one Open-Meteo response. The position defaults to the response's grid point."""
    return _model().derive(om, lat, lon)


def distance_m(lat1, lon1, lat2, lon2):
    """Great-circle distance (spherical Earth; plenty for a refetch rule)."""
    return _model().distance_m(lat1, lon1, lat2, lon2)


class Service:
    """The weather source shared by every connection: fetch (injectable: tests pass a fake, no
    network) + the (cell, slot) cache. get() blocks: run it in an executor."""

    def __init__(self, fetch=fetch, refresh_s=REFRESH_S, refetch_m=REFETCH_M, retry_s=RETRY_S,
                 clock=time.time):
        self.fetch, self.clock = fetch, clock
        self.refresh_s, self.refetch_m, self.retry_s = refresh_s, refetch_m, retry_s
        self.cache = {}
        self.inflight = {}          # key -> Event of the fetch in progress (one per cell and slot)
        self.lock = threading.Lock()
        self.fetches = 0

    def key(self, lat, lon, now):
        return cell(lat, lon) + (int(now // SLOT_S),)

    def get(self, lat, lon):
        """The weather message for (lat, lon) now: from the cache, or fetched and derived."""
        k = self.key(lat, lon, self.clock())
        with self.lock:
            hit = self.cache.get(k)
            ev = None if hit is not None else self.inflight.get(k)
            if hit is None and ev is None:
                self.inflight[k] = threading.Event()
        if hit is not None:
            return hit
        if ev is not None:              # another connection is fetching this cell: share its result
            ev.wait(2 * TIMEOUT_S)
            with self.lock:
                hit = self.cache.get(k)
            if hit is not None:
                return hit
            raise IOError("weather: the shared fetch for this cell failed")
        try:
            clat, clon = k[0], k[1]
            msg = derive(self.fetch(clat, clon), clat, clon)
            self.fetches += 1
            with self.lock:
                self.cache[k] = msg
                while len(self.cache) > CACHE_MAX:
                    self.cache.pop(next(iter(self.cache)))
        finally:
            with self.lock:
                self.inflight.pop(k).set()
        return msg


class Tracker:
    """Per connection: when to fetch, and the last weather sent (re-sent on hello)."""

    def __init__(self):
        self.last = None            # (lat, lon, time) of the last successful fetch
        self.inflight = False
        self.retry_at = 0.0
        self.msg = None

    def due(self, svc, lat, lon, now):
        return _model().due(self.inflight, self.retry_at, self.last, lat, lon, now, svc.refresh_s, svc.refetch_m)

    def done(self, svc, lat, lon, now, msg, retry_after=0.0):
        """retry_after: the host's own wait (netfetch RateLimited / HostUnavailable), if longer."""
        self.inflight = False
        if msg is None:
            self.retry_at = now + max(svc.retry_s, retry_after)
        else:
            self.last, self.msg = (lat, lon, now), msg

    def on_pose(self, conn, lat, lon):
        """earthd Connection.on_pose: start a fetch in the background when one is due; the
        message goes to the mod when it arrives."""
        svc = conn.s.weather
        if svc is None or not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            return
        now = svc.clock()
        if not self.due(svc, lat, lon, now):
            return
        self.inflight = True

        async def run():
            msg, wait = None, 0.0
            try:
                msg = await conn.loop.run_in_executor(None, svc.get, lat, lon)
            except Exception as e:      # network, HTTP, JSON, the rate limiter: keep the last weather
                wait = getattr(e, "retry_after", 0.0) or 0.0
                (log.info if isinstance(e, netfetch.Offline) else log.warning)(
                    "weather fetch at %.3f, %.3f failed: %s: %s", lat, lon, type(e).__name__, e)
            finally:
                self.done(svc, lat, lon, svc.clock(), msg, wait)
            if msg is not None:
                conn.send(msg)
        conn.spawn(run())
