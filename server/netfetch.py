"""The one door to the network: per-host rate limits, priorities, retries and circuit breakers
(docs/research/2026-10-10-rate-limits.md §5).

Every request the server makes goes through a Fetcher (earthd builds one and hands it to the DEM,
the imagery, the weather and the gravity download). Per host (POLICIES, by URL host name; unknown
hosts get DEFAULT_POLICY):

  * a token bucket (rate tokens/s, burst) and a concurrency cap (a semaphore independent of the
    worker pools, so a pool of 8 never puts 8 requests on a host whose cap is 4);
  * priorities: kind="demand" (a texture or heightmap being built) waits for a token (up to
    max_wait); "prefetch" and "background" (de-shadow regions, weather) only take a token while
    the bucket is above PREFETCH_RESERVE / BACKGROUND_RESERVE of its burst and a request slot is
    free, and are dropped (Deferred), not queued, when refused: what is still needed is fetched
    later on demand;
  * retries of 429/5xx/network errors with exponential backoff and full jitter
    (uniform(0, min(max_delay, base_delay * 2**attempt)));
  * Retry-After (delta-seconds or an HTTP date, clamped to [1 s, 15 min]) on a 429/503 pauses the
    whole host: the bucket is emptied, the breaker opens for that long and the request raises
    RateLimited at once, so no other worker keeps hitting a host that said stop (demand requests
    already waiting for a token give up too: their chains fail over);
  * a circuit breaker: open after breaker_threshold failed attempts within breaker_window (or one
    Retry-After), then requests raise HostUnavailable without touching the network; after the open
    time one probe goes through (half-open): its success closes it (open time back to breaker_open;
    a late success of a request sent before it opened does not), failure re-opens it for twice as
    long (up to breaker_max). Callers fail over along their own chains (imagery bngs2 -> usgs ->
    bngs2fine -> eox2016 -> palette; DEM Mapterhorn -> AWS);
  * daily budgets (soft: at 80 % prefetch / background stop with one warning, at 100 % demand runs
    at half rate with a warning per hour; hard: BudgetExceeded), counted per UTC day and persisted
    in <stats_dir>/<YYYY-MM-DD>.json (every STATS_FLUSH_S and at close), so a restart keeps them;
  * response classes: 404/410 -> NotFound (the caller remembers it: missindex.record; miss_alive() gives the
    marker its policy TTL), a 3xx from a tile host -> rate limited (EOX redirects throttled clients
    to its home page), a 200 with an HTML page from a tile host -> BadResponse (not cached, counted
    as a failure), other 4xx -> FetchFailed (no marker: some servers answer 400 when overloaded).

--offline (Fetcher(offline=True)): every request raises Offline at once; the callers' disk caches
still serve what they have. `Fetcher.offline` is also true when every host of the registered
chains has its breaker open, and earthd then says "Offline - using cached data" in its status.

One User-Agent for the whole project (USER_AGENT): the app, its version and the project URL; no
user name, e-mail, machine name, location or session id is ever sent.
"""
import calendar
import collections
import ioprofiler
import jobtrace
import netstate
import email.utils
import http.client
import json
import logging
import missindex
import os
import random
import re
import socket
import ssl
import threading
import weakref
import time
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import base64
import errno
import urllib.request
import zlib
from urllib.parse import urlsplit

log = logging.getLogger("earthd.net")

def _app_version():
    """This copy's VERSION (the folder above server/, or the packaged app's bundle: updates.local_version's place), for
    the User-Agent the data hosts see and the hello's serverVersion; it said "0.4.0" since October (Cloudflare's
    analytics, 2026-11-11)."""
    import sys
    root = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        with open(os.path.join(root, "VERSION"), encoding="utf-8") as f:
            v = f.read().strip()
    except OSError:
        v = ""
    return "".join(c for c in v if c.isalnum() or c in ".-+")[:40] or "unknown"


SERVER_VERSION = _app_version()
PROJECT_URL = "https://github.com/TecnaGamer/BeamNG.Earth"
USER_AGENT = f"BeamNG.Earth/{SERVER_VERSION} (+{PROJECT_URL})"
KINDS = ("demand", "prefetch", "background", "predownload", "urgent")
# "urgent": demand that goes first (the block the player waits on: its base photo). Demand takes a token only while
# URGENT_TOKENS more stay in the bucket and leaves URGENT_CONC request slots of its own to urgent, so with a host at
# its rate (a daily budget at half rate: GitHub #116, a teleport's first block waited 37 s behind the far field's
# hundreds of tile requests) the player's block still gets its tiles at once.
URGENT_TOKENS = 2.0
URGENT_CONC = 2
PREFETCH_RESERVE = 0.5          # prefetch takes a token only while the bucket holds more than this x burst
BACKGROUND_RESERVE = 0.75       # background (de-shadow, weather) only above this: it comes after prefetch
RETRY_AFTER_MIN, RETRY_AFTER_MAX = 1.0, 900.0
BUDGET_WARN = 0.8               # share of the soft daily budget where prefetch / background stop
PREDOWNLOAD_SHARE = 0.5         # saved areas' downloads ahead (areas.py) stop at this share of a host's daily budget
                                # (soft, else hard): live play keeps the rest of the day
BUDGET_REPEAT_S = 3600.0        # over budget: the warning repeats this often
STATS_FLUSH_S = 60.0
DAY = 86400.0
TOKEN_EPS = 1e-4                # a token short by rounding (clock resolution) counts as a token
OFFLINE_TEXT = "Offline - using cached data"

# testing a slow connection (a player's large downloads ran at ~1 MB/s each, 2026-11-04): every response takes at least
# its size at this many MB/s, plus BNGE_NET_LATENCY_MS, while it holds its connection slot. Off without the variable.
TEST_MBPS = float(os.environ.get("BNGE_NET_MBPS") or 0)
TEST_LATENCY_S = float(os.environ.get("BNGE_NET_LATENCY_MS") or 0) / 1000.0
NETLOG = os.environ.get("BNGE_NETLOG")      # debugging: every network request, one line each, from every process
NETLOG_STACK = os.environ.get("BNGE_NETLOG_STACK") == "1"   # ... with its caller (the server's own frames, innermost first)
_STACK_SKIP = ("netfetch", "ioprofiler", "threading", "concurrent", "thread", "queue")


_why = threading.local()             # .tag: the caller a pool thread fetches for (set by its submitter: imagery)


def _caller(depth=2):
    """"mod.func<mod.func<...@thread" of the server's frames that asked (BNGE_NETLOG_STACK; debugging only); a pool
    thread's own frames, then its submitter's (imagery._future's tag)."""
    import sys
    import multiprocessing
    out = []
    f = sys._getframe(depth)
    here = os.path.dirname(os.path.abspath(__file__))
    while f is not None and len(out) < 8:
        fn = f.f_code.co_filename
        mod = os.path.splitext(os.path.basename(fn))[0]
        if os.path.dirname(os.path.abspath(fn)) == here and mod not in _STACK_SKIP:
            out.append(f"{mod}.{f.f_code.co_name}")
        f = f.f_back
    me = ("<".join(out) or "-") + "@" + threading.current_thread().name.replace(" ", "_")
    ctx = getattr(_why, "ctx", None)
    if ctx:
        me += "#" + ctx
    tag = getattr(_why, "tag", None)
    return (me + "<<" + tag if tag else me + "@@" + multiprocessing.current_process().name.replace(" ", "_"))


def _netlog(url, headers, status, body):
    """Append "<unix time> <pid> <status> <bytes> <url> <range>[ <caller>]" to the BNGE_NETLOG file (one write per
    line: whole lines from every process)."""
    line = (f"{time.time():.3f} {os.getpid()} {status} {len(body or b'')} {url} "
            f"{(headers or {}).get('Range', '-')}{(' ' + _caller()) if NETLOG_STACK else ''}\n")
    try:
        fd = os.open(NETLOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)
    except OSError:
        pass


@dataclass(frozen=True)
class HostPolicy:
    rate: float = 2.0                       # tokens per second (sustained requests/s)
    burst: float = 4.0                      # bucket size
    max_conc: int = 2                       # requests in flight at once
    daily_budget: int | None = 5000         # soft: warn at 80 % (prefetch stops) and 100 % (half rate)
    daily_hard: int | None = None           # hard: BudgetExceeded beyond it
    allow_prefetch: bool = False            # may be asked ahead of need
    interactive_only: bool = False          # only what the player is looking at (OSM-type hosts)
    offline_ok: bool = False                # may be pre-downloaded for offline play
    denied: bool = False                    # never contacted at runtime (PolicyDenied)
    cache_ttl: float | None = None          # s the caller may keep a tile (None = forever)
    revalidate_after: float | None = None   # s after which a cached tile should be revalidated (not used yet)
    miss_ttl: float | None = 30 * DAY       # s a .404 marker stays valid (None = forever)
    honor_cache_headers: bool = False
    retry_statuses: frozenset = frozenset({429, 500, 502, 503, 504})
    max_attempts: int = 3
    base_delay: float = 0.5                 # s, backoff base (full jitter)
    max_delay: float = 60.0
    breaker_threshold: int = 5              # failed attempts ...
    breaker_window: float = 30.0            # ... within this many seconds open the breaker
    breaker_open: float = 30.0              # s open, doubled after a failed probe ...
    breaker_max: float = 900.0              # ... up to this
    slow_ms: float | None = None            # a slower response counts as a failure (WMS / export hosts)
    timeout: float = 20.0                   # s per HTTP request
    connect_timeout: float | None = None    # s to open a new connection (None: timeout): a source with a fallback
                                            # gives up on a host that does not answer at once
    max_wait: float = 30.0                  # s a demand request may wait for a token
    redirect_limited: bool = False          # a 3xx means "rate limited" (tile hosts never redirect)
    binary: bool = False                    # a 200 with an HTML page is an error page
    referer: bool = False                   # send PROJECT_URL as Referer (hosts that ask for one)
    optional: bool = False                  # the world builds without it (gravity, weather, search, routing,
                                            # updates): left out of the player's "Degraded" status (GitHub #23)
    gzip: bool = False                      # ask for gzip, decoded here (JSON / text hosts; never with a Range, nor
                                            # where the caller sets Accept-Encoding itself: airports, bdtopo)
    shared: bool = False                    # admitted across the server's processes (SharedGate: SHARED_DIR)
    max_bytes: int | None = None            # optional hard response cap (wire and decoded bytes)


TILE_HOST = dict(redirect_limited=True, binary=True)
# docs/research/2026-10-10-rate-limits.md §5.2, the hosts the server contacts today (rates per player).
POLICIES = {
    "wms.nibio.no": HostPolicy(optional=True, shared=True, binary=True, connect_timeout=2.0, timeout=6.0,
                               max_attempts=1),
    # (2026-10-16, the user: raise them, lower again on trouble; a first visit's far field waited ~100 s on 15/s)
    # (2026-10-23, the user: raise it again: 24 at once; a PC already got ~26/s with 12 and the same far field with 24,
    # all answered, so it helps players far from USGS, whose every request waits longer)
    # (2026-11-07, the user: "i think its safe to increase USGS": 100/s, 32 at once; behind CloudFront, telemetry over
    # ~500 players showed no 429 and 0.1 % errors at 50/s, and the 3D map's fresh views waited on ~1,350 deferred)
    "basemap.nationalmap.gov": HostPolicy(rate=100.0, burst=300.0, max_conc=32, daily_budget=150000,
                                          allow_prefetch=True, offline_ok=True, miss_ttl=90 * DAY, **TILE_HOST),
    # NAIP through USGS's ArcGIS exportImage (imagery.py "naip"): one 1024² image a request, 4-10 s each
    # and 5xx under parallel requests (docs/research/2026-10-10-us-state-imagery.md, in-game 2026-10-13):
    # one at a time, only imagery.warm()'s look-ahead (never on a render's critical path)
    "imagery.nationalmap.gov": HostPolicy(rate=0.5, burst=4.0, max_conc=1, daily_budget=3000, shared=True,
                                          allow_prefetch=True, offline_ok=True, miss_ttl=90 * DAY,
                                          binary=True, timeout=40.0, max_attempts=2, base_delay=2.0,
                                          breaker_threshold=6, breaker_window=120.0),
    # USDA FPAC's NAIP ImageServer (imagery.py "naipusda"): 1.6-4 s a 1024² image in-game 2026-10-13
    "apps.geo.fpac.usda.gov": HostPolicy(rate=1.0, burst=4.0, max_conc=1, daily_budget=4000, shared=True,
                                         allow_prefetch=True, offline_ok=True, miss_ttl=90 * DAY,
                                         binary=True, timeout=30.0, max_attempts=2, base_delay=2.0,
                                         breaker_threshold=6, breaker_window=120.0),
    # MD iMAP six-inch MapServer export (imagery.py "md6in"): ~1.3 s a 1024² image in-game 2026-10-13
    "mdgeodata.md.gov": HostPolicy(rate=1.0, burst=4.0, max_conc=1, daily_budget=4000, shared=True,
                                   allow_prefetch=True, offline_ok=True, miss_ttl=90 * DAY,
                                   binary=True, timeout=30.0, max_attempts=2, base_delay=2.0,
                                   breaker_threshold=6, breaker_window=120.0),
    # NOAA NCEI's DEM global mosaic (bathymetry for the sea floor, seacarve.py): one export per map-data cell
    "gis.ngdc.noaa.gov": HostPolicy(rate=1.0, burst=4.0, max_conc=2, daily_budget=4000,
                                    allow_prefetch=True, offline_ok=True, miss_ttl=30 * DAY,
                                    binary=True, timeout=60.0, max_attempts=2, base_delay=2.0,
                                    breaker_threshold=6, breaker_window=120.0),
    # (20/s, 12 at once: the user's OK 2026-10-30; at 10/s a first visit's far field outside the US took ~4 min, 761
    # tiles in 241 s at Canterbury; s2maps-tiles.eu, EOX's other domain, refuses us: no mirror)
    # (40/s, 24 at once, 80,000 a day: the user, 2026-11-07, "i think we could increase our own limit if needed": the 3D
    # map's first views waited on 4,648 deferred EOX requests and used 23,258 of the 30,000 by mid-morning)
    "tiles.maps.eox.at": HostPolicy(rate=40.0, burst=160.0, max_conc=24, daily_budget=80000,
                                    allow_prefetch=True, offline_ok=True, miss_ttl=90 * DAY, **TILE_HOST),
    # (a tile not in Cloudflare's edge cache takes ~1 s before its first byte: requests in flight set the rate)
    "tiles.mapterhorn.com": HostPolicy(rate=50.0, burst=200.0, max_conc=32, daily_budget=80000,
                                       allow_prefetch=True, offline_ok=True, revalidate_after=180 * DAY,
                                       miss_ttl=90 * DAY, **TILE_HOST),
    # Mapterhorn's regional PMTiles archives (dem.py / mtarchive.py: zoom 13+ by range reads, the maintainer's wish
    # instead of the tile endpoint): Source Cooperative's mirror first, then Mapterhorn's own download host (which also
    # serves its file list). One range read is a run of neighbouring tiles (up to 4 MB) or a ~10 KB directory: fewer,
    # larger requests than the endpoint's; admitted across the server's processes (shared), politely. gzip: the file
    # list (dem.py, ~160 KB of JSON, about once a week) comes compressed; range reads never ask for it.
    "data.source.coop": HostPolicy(rate=20.0, burst=60.0, max_conc=12, daily_budget=60000, shared=True,
                                   allow_prefetch=True, offline_ok=True, miss_ttl=None, timeout=30.0, optional=True,
                                   **TILE_HOST),
    "download.mapterhorn.com": HostPolicy(rate=10.0, burst=30.0, max_conc=6, daily_budget=30000, shared=True,
                                          allow_prefetch=True, offline_ok=True, miss_ttl=None, timeout=30.0,
                                          optional=True, gzip=True, **TILE_HOST),
    "s3.amazonaws.com": HostPolicy(rate=50.0, burst=100.0, max_conc=8, daily_budget=None,
                                   allow_prefetch=True, offline_ok=True, miss_ttl=None, **TILE_HOST),
    # BeamNG.Earth's own data on GitHub Pages (railtags.py: the weekly OSM rail shards, ~300 km each, kept on disk)
    "tecnagamer.github.io": HostPolicy(rate=4.0, burst=8.0, max_conc=2, daily_budget=2000, allow_prefetch=True,
                                       offline_ok=True, miss_ttl=7 * DAY, timeout=20.0, max_attempts=2,
                                       base_delay=2.0, breaker_threshold=6, breaker_window=120.0, optional=True,
                                       gzip=True),
    # the clouds seen from space (spaceclouds.py: NASA GIBS's latest VIIRS true-colour day, up to 144 small tiles when a
    # camera rises above the clouds; public domain, no key)
    "gibs.earthdata.nasa.gov": HostPolicy(rate=8.0, burst=40.0, max_conc=6, daily_budget=6000, cache_ttl=3 * 3600.0,
                                          miss_ttl=3600.0, timeout=20.0, max_attempts=2, optional=True, **TILE_HOST),
    # NOAA IMS 1 km snow cover (snowfield.py): one ~3 MB file a day (two after a gap), fetched on demand.
    # NSIDC lists no rate limit for G02156. We keep the rate and daily caps low to be polite.
    # A 404 means "not published yet" (the day's file comes ~14 UTC).
    "noaadata.apps.nsidc.org": HostPolicy(rate=0.2, burst=2.0, max_conc=1, daily_budget=24, daily_hard=48,
                                          miss_ttl=3 * 3600.0, timeout=60.0, max_attempts=2, optional=True,
                                          binary=True),
    # At 2 calls per forecast request, our daily caps are 2,000 soft and 3,000 hard calls.
    # Free tier: 10,000/day, 5,000/hour and 600/minute per IP and application (terms read 2026-11-30).
    "api.open-meteo.com": HostPolicy(rate=0.25, burst=4.0, max_conc=1, daily_budget=1000, daily_hard=1500,
                                     cache_ttl=900.0, miss_ttl=None, max_wait=15.0, timeout=10.0, optional=True,
                                     gzip=True),
    # live air traffic (airtraffic.py; off by default, the player's own switch): one ask per ~15 s while it is on and
    # the player is in the world, about a 28 km cell's point (never the exact position); 4-5 a minute for a whole day
    # is ~6,000, so the hard cap leaves a margin and stops a runaway. adsb.lol first; airplanes.live and adsb.fi
    # only while it is slow or refusing (the user, 2026-11-27), each with a smaller day. burst 1: a demand request
    # takes a token with none left over (admission floor), one every 12 s. Answers are not kept (cache_ttl 0)
    "api.adsb.lol": HostPolicy(rate=1 / 12, burst=1.0, max_conc=1, daily_budget=6000, daily_hard=8000, cache_ttl=0,
                               miss_ttl=None, max_wait=3.0, timeout=8.0, connect_timeout=4.0, max_attempts=1,
                               breaker_threshold=3, breaker_window=120.0, breaker_open=120.0, optional=True,
                               gzip=True),
    "api.airplanes.live": HostPolicy(rate=1 / 12, burst=1.0, max_conc=1, daily_budget=1500, daily_hard=2000,
                                     cache_ttl=0, miss_ttl=None, max_wait=3.0, timeout=8.0, connect_timeout=4.0,
                                     max_attempts=1, breaker_threshold=3, breaker_window=120.0, breaker_open=300.0,
                                     optional=True, gzip=True),
    "opendata.adsb.fi": HostPolicy(rate=1 / 12, burst=1.0, max_conc=1, daily_budget=1500, daily_hard=2000,
                                   cache_ttl=0, miss_ttl=None, max_wait=3.0, timeout=8.0, connect_timeout=4.0,
                                   max_attempts=1, breaker_threshold=3, breaker_window=120.0, breaker_open=300.0,
                                   optional=True, gzip=True),
    # ... and flight routes by airline callsign (its own switch, memory-only: adsbdb's terms forbid copying them into
    # another database); one lookup every 2 s at most
    "api.adsbdb.com": HostPolicy(rate=0.5, burst=1.0, max_conc=1, daily_budget=1500, daily_hard=2500, cache_ttl=0,
                                 miss_ttl=None, max_wait=3.0, timeout=10.0, max_attempts=1, optional=True, gzip=True),
    # the EGM2008 coefficients (74 MB once; gravity.py resumes and checks the SHA-256 itself)
    "downloads.sourceforge.net": HostPolicy(rate=1.0, burst=1.0, max_conc=1, daily_budget=None,
                                            offline_ok=True, miss_ttl=None, max_attempts=1, timeout=30.0, optional=True),
    # map data (mapdata.py; §3.3 / §5.2 "Overture / WorldCover / CHM S3, Azure": 20/s, 40, 4 at once):
    # range reads of immutable release files, kept forever; the STAC index is small JSON on CloudFront
    "stac.overturemaps.org": HostPolicy(rate=5.0, burst=10.0, max_conc=2, daily_budget=5000,
                                        allow_prefetch=True, offline_ok=True, timeout=20.0),
    # Overture's two copies of each release (AWS, Azure: rangeread spreads the reads over both): 8 at once each (the
    # user, 2026-10-30: a fresh place's road cells waited on our 4; one connection gave ~5-27 MB/s, 8 ~40-50)
    **{h: HostPolicy(rate=40.0, burst=80.0, max_conc=8, daily_budget=None, allow_prefetch=True,
                     offline_ok=True, miss_ttl=None, binary=True, timeout=30.0)
       for h in ("overturemaps-us-west-2.s3.us-west-2.amazonaws.com",
                 "overturemapswestus2.blob.core.windows.net")},
    # Overture's own vector tiles (pmtiles.py): its tile CDN and the bucket behind it under its two names, range reads
    # of a release's immutable archives (a cell's tile and its directories), each mirror with its own limits
    **{h: HostPolicy(rate=40.0, burst=80.0, max_conc=8, daily_budget=None, allow_prefetch=True,
                     offline_ok=True, miss_ttl=None, binary=True, timeout=30.0)
       for h in ("tiles.overturemaps.org", "overturemaps-extras-us-west-2.s3.us-west-2.amazonaws.com",
                 "overturemaps-extras-us-west-2.s3.amazonaws.com")},
    **{h: HostPolicy(rate=20.0, burst=40.0, max_conc=4, daily_budget=None, allow_prefetch=True,
                     offline_ok=True, miss_ttl=None, binary=True, timeout=30.0)
       for h in ("esa-worldcover.s3.eu-central-1.amazonaws.com",
                 "dataforgood-fb-data.s3.amazonaws.com",
                 "copernicus-dem-30m.s3.amazonaws.com")},      # the polar caps' DEM (polardem.py)
    # British Columbia's lidar DEMs (lidarbc.py): range reads of the Province's open bucket; optional
    "nrs.objectstore.gov.bc.ca": HostPolicy(rate=20.0, burst=40.0, max_conc=6, daily_budget=None, allow_prefetch=True,
                                            offline_ok=True, miss_ttl=None, binary=True, timeout=30.0, optional=True),
    # New Zealand's aerial photos (nzortho.py): range reads of LINZ's open bucket; optional (the next photo source stands
    # in), so a host that does not answer is given up at once and left alone after 3 failures in a row (2026-12-28: with
    # 30 s, 3 attempts and 5 failures in 30 s its breaker never opened)
    "nz-imagery.s3-ap-southeast-2.amazonaws.com": HostPolicy(rate=20.0, burst=40.0, max_conc=6, daily_budget=None,
                                                             allow_prefetch=True, offline_ok=True, miss_ttl=None,
                                                             binary=True, timeout=15.0, connect_timeout=4.0,
                                                             max_attempts=1, breaker_threshold=3, breaker_window=120.0,
                                                             breaker_open=120.0, optional=True),
    # Canada's lidar terrain model (hrdem.py): range reads of NRCan's COG mosaic; optional (Mapterhorn stands in)
    "canelevation-dem.s3.ca-central-1.amazonaws.com": HostPolicy(rate=20.0, burst=40.0, max_conc=6, daily_budget=None,
                                                                 allow_prefetch=True, offline_ok=True, miss_ttl=None,
                                                                 binary=True, timeout=30.0, optional=True),
    # OurAirports' nightly CSV dump on GitHub Pages (airports.py): two files (~3 MB gzipped) once a week,
    # one request at a time, a hard cap well above a week's need; the copy on disk serves offline
    "davidmegginson.github.io": HostPolicy(rate=0.2, burst=2.0, max_conc=1, daily_budget=20, daily_hard=40,
                                           offline_ok=True, miss_ttl=None, binary=True, timeout=120.0,
                                           max_attempts=2, base_delay=5.0),
    # Photon (komoot's OpenStreetMap geocoder, made for search-as-you-type; geocode.py): the map's search box,
    # debounced and cached; a modest rate, a daily cap (fair use of a free public service)
    "photon.komoot.io": HostPolicy(rate=2.0, burst=4.0, max_conc=1, daily_budget=2000, daily_hard=3000,
                                   cache_ttl=7 * DAY, miss_ttl=None, max_wait=5.0, timeout=12.0, max_attempts=1, optional=True,
                                   gzip=True),
    # Nominatim (OpenStreetMap's own geocoder; geocode.py): streets and house numbers when the player presses Enter.
    # Its usage policy: one request a second at most, no autocomplete, a User-Agent that names the app
    "nominatim.openstreetmap.org": HostPolicy(rate=1.0, burst=1.0, max_conc=1, daily_budget=300, daily_hard=500,
                                              cache_ttl=7 * DAY, miss_ttl=None, max_wait=2.5, timeout=8.0,
                                              max_attempts=1, optional=True, gzip=True),
    # Wikidata and Wikipedia (geocode.py): landmarks as you type, debounced by the map; a modest rate and a User-Agent
    # that names the app, as their API etiquette asks (the Wikipedias: WIKIPEDIA_LANGS below)
    "www.wikidata.org": HostPolicy(rate=4.0, burst=8.0, max_conc=2, daily_budget=3000, daily_hard=5000,
                                   cache_ttl=7 * DAY, miss_ttl=None, max_wait=3.0, timeout=6.0, max_attempts=1,
                                   optional=True, gzip=True),
    # OSRM on OpenStreetMap by FOSSGIS (routing.py): one request per GPS destination or re-route; their fair use:
    # ~1 request a second at most, no bulk (burst 1: two destinations set 2 s apart were the second answered 429,
    # GitHub #1027; the second now waits its turn, earthd.route asks again after a 429)
    "routing.openstreetmap.de": HostPolicy(rate=0.5, burst=1.0, max_conc=1, daily_budget=300, daily_hard=500,
                                           cache_ttl=DAY, miss_ttl=None, max_wait=10.0, timeout=20.0, max_attempts=1, optional=True,
                                           gzip=True),
    # the BeamNG.Earth server list (native/serverlist on the project's mini PC): the tab in BeamMP's server browser,
    # fetched when the player opens it or presses Refresh
    "earth.tgforever.net": HostPolicy(rate=0.2, burst=3.0, max_conc=1, daily_budget=3000, daily_hard=6000,
                                      cache_ttl=0, miss_ttl=None, max_wait=5.0, timeout=8.0, max_attempts=1,
                                      optional=True),
    # the update check (updates.py): the project's VERSION file on GitHub, a few times a day at most
    "raw.githubusercontent.com": HostPolicy(rate=0.1, burst=1.0, max_conc=1, daily_budget=24, daily_hard=48,
                                            cache_ttl=6 * 3600, miss_ttl=None, max_wait=5.0, timeout=8.0,
                                            max_attempts=1, optional=True, gzip=True),
    # the one-click update (selfupdate.py, the player's button): the latest release's details, then its file (a
    # redirect from github.com to GitHub's asset host, followed by urllib inside the session)
    "api.github.com": HostPolicy(rate=0.2, burst=2.0, max_conc=1, daily_budget=20, daily_hard=40, max_wait=10.0,
                                 timeout=30.0, max_attempts=1, optional=True, gzip=True),
    "github.com": HostPolicy(rate=0.2, burst=2.0, max_conc=1, daily_budget=10, daily_hard=20, max_wait=10.0,
                             timeout=60.0, max_attempts=1, optional=True),
    # OSM US Layercake (osmtags.py): the OSM highways GeoParquet on Cloudflare, read in ranges (the footer once, a few
    # MB per new area); optional: without it roads keep their width guesses
    # (4 at once: ~1-5 MB/s a connection, uncached at Cloudflare's edge; a fresh place's first graded block waited ~20 s
    # on 2, the user's OK 2026-10-30; no mirror of the file exists)
    "data.openstreetmap.us": HostPolicy(rate=8.0, burst=16.0, max_conc=4, daily_budget=5000, allow_prefetch=True,
                                        offline_ok=True, miss_ttl=None, binary=True, timeout=30.0, optional=True),
    # USGS 3DEP lidar point clouds (roadz.py: the US bridge decks, BNE_LIDAR_DECKS): EPT metadata (kept on disk) and
    # ~0.3 MB LAZ nodes along a cell's bridges once (the decks made from them are kept); optional (the inference)
    # (10 a second, 4 at once held a cold place's decks: Joplin's 158 nodes took 16 s at least; the user, 2026-11-11: "We
    # can raise the limit as high as we need to"; S3 serves thousands a second a prefix)
    "s3-us-west-2.amazonaws.com": HostPolicy(rate=100.0, burst=300.0, max_conc=16, daily_budget=100000, daily_hard=200000,
                                             allow_prefetch=True, offline_ok=True, miss_ttl=None, binary=True,
                                             timeout=30.0, optional=True),
    # Norway's road database (roadz.py: road, bridge and tunnel heights, NVDB API v4): a few pages per map-data cell
    # once, kept on disk; a modest rate for a public API that asks clients to name themselves (X-Client, no user data)
    "nvdbapiles.atlas.vegvesen.no": HostPolicy(rate=2.0, burst=4.0, max_conc=2, daily_budget=3000, daily_hard=6000,
                                               allow_prefetch=True, offline_ok=True, miss_ttl=None, timeout=30.0,
                                               max_attempts=3, base_delay=2.0, optional=True, gzip=True),
    # 3DBAG's WFS (threedbag.py: the Netherlands' measured roofs): one request per 250 m square of the Dutch grid as road
    # tiles there are built, kept on disk; a modest rate for a university's public service
    "api.3dbag.nl": HostPolicy(rate=2.0, burst=4.0, max_conc=2, daily_budget=3000, daily_hard=6000,
                                allow_prefetch=True, offline_ok=True, miss_ttl=None, timeout=30.0,
                                max_attempts=3, base_delay=2.0, optional=True, gzip=True),
    # Hong Kong's road heights (roadz.py "hk", BNE_ROADZ_HK): the CSDI Portal's ArcGIS services (the Transport
    # Department's road centrelines, the CEDD LiDAR sheet index) a few requests per map-data cell, and the LiDAR sheets
    # themselves (zips of 5-6 MB, kept in a size-capped folder; ~0.8 MB/s a connection, 2026-11-10); optional
    "portal.csdi.gov.hk": HostPolicy(rate=2.0, burst=4.0, max_conc=2, daily_budget=3000, daily_hard=6000,
                                     allow_prefetch=True, offline_ok=True, miss_ttl=None, timeout=30.0,
                                     max_attempts=3, base_delay=2.0, optional=True, gzip=True),
    "bulkdata.csdi.gov.hk": HostPolicy(rate=1.0, burst=4.0, max_conc=4, daily_budget=1000, daily_hard=2000,
                                       allow_prefetch=True, offline_ok=True, miss_ttl=None, binary=True, timeout=120.0,
                                       max_attempts=3, base_delay=2.0, optional=True),
    # Enter-only bounded category searches, never terrain/bulk downloads. No retries on shared query services.
    "overpass-api.de": HostPolicy(rate=0.1, burst=1.0, max_conc=1, daily_budget=50, daily_hard=100,
                                   cache_ttl=DAY, max_wait=1.0, timeout=4.0, max_attempts=1, optional=True,
                                   interactive_only=True, breaker_threshold=1, breaker_open=60.0),
    "query.wikidata.org": HostPolicy(rate=0.1, burst=1.0, max_conc=1, daily_budget=50, daily_hard=100,
                                     cache_ttl=DAY, max_wait=1.0, timeout=7.0, max_attempts=1, optional=True,
                                     interactive_only=True, breaker_threshold=1, breaker_open=60.0),
    # Never at runtime (OSMF vector tiles, Protomaps builds).
    "vector.openstreetmap.org": HostPolicy(denied=True, daily_hard=0),
    "build.protomaps.com": HostPolicy(denied=True, daily_hard=0),
}
# The Wikipedias the map's search asks (geocode.wiki_langs): by the player's country and the computer's language
WIKIPEDIA_LANGS = ("en", "de", "fr", "it", "es", "pt", "nl", "pl", "cs", "sk", "sv", "no", "da", "fi", "hu", "ro", "el",
                   "tr", "ru", "uk", "ja", "ko", "zh", "hr", "sl", "bg", "sr")
# Directory requests only. The synth opens every station stream, including a mount's redirect.
RB_HOST = re.compile(r"[a-z0-9]+\.api\.radio-browser\.info", re.ASCII)


def _radio_policy(rate, soft, hard, cap):
    return HostPolicy(rate=rate, burst=1, max_conc=1, daily_budget=soft, daily_hard=hard,
                      optional=True, interactive_only=True, gzip=True, max_attempts=1,
                      max_wait=1, timeout=5, connect_timeout=3, max_bytes=cap)


RADIO_BROWSER_POLICY = _radio_policy(1, 2000, 3000, 8 << 20)
POLICIES.update({
    "transition.fcc.gov": _radio_policy(0.2, 200, 400, 8 << 20),
    "www.fcc.gov": _radio_policy(0.2, 200, 400, 8 << 20),
    "dir.xiph.org": _radio_policy(1 / 60, 10, 20, 32 << 20),
    "www.weather.gov": _radio_policy(0.1, 20, 40, 4 << 20),
    "api.weather.gov": _radio_policy(0.2, 500, 800, 512 << 10),
    "radio.garden": _radio_policy(1, 150, 250, 8 << 20),
    "opml.radiotime.com": _radio_policy(0.5, 100, 150, 4 << 20),
    "us.api.iheart.com": _radio_policy(1 / 60, 10, 20, 8 << 20),
    "playerservices.streamtheworld.com": _radio_policy(0.5, 100, 150, 16 << 10),
})
# The radio's station lookups get their own lane and day's count ("query.wikidata.org#radio"): the map search's
# Enter-only category searches keep their own 50/100 a day.
POLICIES["query.wikidata.org#radio"] = replace(POLICIES["query.wikidata.org"], daily_budget=150, daily_hard=250,
                                               max_bytes=4 << 20)

# The Bus lines button (buslines.py): its own timeout (the query may run 25 s on the server), rate and day's count. The
# map search's stay as they are, and a slow bus lookup does not open the search's breaker.
POLICIES["overpass-api.de#bus"] = replace(POLICIES["overpass-api.de"], rate=1 / 30, daily_budget=20, daily_hard=30,
                                          connect_timeout=4.0, timeout=30.0, gzip=True, max_bytes=16 << 20,
                                          cache_ttl=30 * DAY)
POLICIES.update({f"{lang}.wikipedia.org": HostPolicy(rate=4.0, burst=8.0, max_conc=2, daily_budget=3000, daily_hard=5000,
                                                     cache_ttl=7 * DAY, miss_ttl=None, max_wait=3.0, timeout=6.0,
                                                     max_attempts=1, optional=True, gzip=True)
                 for lang in WIKIPEDIA_LANGS})
# Any other host: the conservative WMS-type row of §5.2 (2/s, 2 at once, no prefetch).
# Regional orthophoto services (imagery_regional.py): tile caches at a modest shared rate, exports one at a time.
# Optional: the global imagery stands in while one is down (Lower Saxony's WMS answered a maintenance page for hours,
# 2026-10-21, and the banner named it while Sentinel-2 drew every tile); tiles left without imagery still say so
def _regional_policies():
    import urllib.parse
    import imagery_regional
    out = {}
    for url, _attr, _bounds, kind, _leaf in imagery_regional.REGIONAL.values():
        host = urllib.parse.urlsplit(url).hostname
        if host in POLICIES or host in out:
            continue
        if kind == "xyz":
            out[host] = HostPolicy(rate=6.0, burst=20.0, max_conc=4, daily_budget=20000, allow_prefetch=True,
                                   miss_ttl=30 * DAY, timeout=20.0, optional=True, **TILE_HOST)
        else:
            out[host] = HostPolicy(rate=1.0, burst=4.0, max_conc=1, daily_budget=4000, allow_prefetch=True,
                                   shared=True, miss_ttl=30 * DAY, binary=True, timeout=30.0, max_attempts=2,
                                   base_delay=2.0, breaker_threshold=6, breaker_window=120.0, optional=True)
    return out


POLICIES.update(_regional_policies())

# (routing.py: "Avoid highways", #330; FOSSGIS's Valhalla, the user's OK 2026-11-17): the normal route waits for it, so
# it is asked once, briefly (a slow or stalled service: the normal route after a few s; Codex review of PR #1263)
POLICIES["valhalla1.openstreetmap.de"] = HostPolicy(rate=0.5, burst=1.0, max_conc=1, daily_budget=300, daily_hard=500,
                                                    cache_ttl=DAY, miss_ttl=None, max_wait=2.0, timeout=6.0,
                                                    connect_timeout=3.0, max_attempts=1, optional=True, gzip=True)

# swisstopo's WMTS (SWISSIMAGE, the "swiss" photos): the FSDI's General Terms of Use (geo.admin.ch/en/general-terms-of-use-
# fsdi, §2.3's table, read 2026-11-13) allow wmts.geo.admin.ch 1'200 requests / minute (20/s; 631 M a year in all;
# doubled on 2025-01-01, geo.admin.ch/en/change-limits-fair-use) as fair use, and desktop applications are fair use. The
# regional tile hosts' 6/s x4 held a cold Stelvio far field 168 s on its 1,175 tiles (expo baseline, 2026-11-12): 15/s
# (3/4 of the limit), 8 at once.
POLICIES["wmts.geo.admin.ch"] = replace(POLICIES["wmts.geo.admin.ch"], rate=15.0, burst=30.0, max_conc=8,
                                        daily_budget=40000)
# New York State's orthoimagery (orthos.its.ny.gov ArcGIS export, NYS ITS Geospatial Services): no request limit is
# published (the service's metadata and licence, gis.ny.gov/orthoimagery and its FAQs, read 2026-11-13: free, "Users
# can use web services"; the server's own caps: 4096 px images). One request at a time (~1.4 s each) kept a cold
# Manhattan's photos fetching for 177 s: 3 at once at 2/s, still a few times under what one map viewer asks for.
POLICIES["orthos.its.ny.gov"] = replace(POLICIES["orthos.its.ny.gov"], rate=2.0, burst=6.0, max_conc=3)

# The project's own tile host (cdn.py, imagery "bngs2": Cloudflare R2 behind its CDN; tile packs, ~64 tiles a request)
_CDN_HOST = os.environ.get("BNGE_CDN_BASE", "https://tiles.tgforever.net").split("://", 1)[-1].split("/", 1)[0]
POLICIES[_CDN_HOST] = HostPolicy(rate=50.0, burst=200.0, max_conc=16, daily_budget=60000, allow_prefetch=True,
                                 offline_ok=True, miss_ttl=30 * DAY, **TILE_HOST)
POLICIES[_CDN_HOST + "#snowpack"] = replace(POLICIES[_CDN_HOST], max_attempts=1, timeout=5.0, connect_timeout=3.0,
                                           miss_ttl=None, optional=True)
# The weekly SQLite archives (routerelations.py) have their own lane on each published host. Read the gzip file as
# binary without HTTP gzip decoding, and keep archive failures separate from manifest and tile requests.
ROUTE_MEMBERSHIP_HOSTS = frozenset(("tiles.tgforever.net", "tecnagamer.github.io"))
ROUTE_MEMBERSHIP_LANE = "route_memberships"
POLICIES.update({f"{host}#{ROUTE_MEMBERSHIP_LANE}": HostPolicy(rate=1.0, burst=2.0, max_conc=1, daily_budget=48,
                  offline_ok=True, timeout=30.0, connect_timeout=5.0, max_attempts=2, optional=True, **TILE_HOST)
                 for host in ROUTE_MEMBERSHIP_HOSTS})
# A self-hosted BeamMP collector gets the server list's limits too (keep existing policies for known hosts).
_SERVER_LIST_HOST = urlsplit(os.environ.get("BNGE_SERVER_LIST_URL", "https://earth.tgforever.net/servers")).hostname
if _SERVER_LIST_HOST:
    POLICIES.setdefault(_SERVER_LIST_HOST, POLICIES["earth.tgforever.net"])
# Our prebaked input tiles (bnwt.py, BNGE_BNWT_URL: off when unset): range reads of a few archives on a CDN, like the
# project's tile host (which they will likely share); a host of its own gets the same policy
_BNWT_URL = (os.environ.get("BNGE_BNWT_URL") or "").strip()
_BNWT_HOST = (urlsplit(_BNWT_URL).hostname or "") if _BNWT_URL.startswith(("http://", "https://")) else ""
if _BNWT_HOST:
    # (their own lane, "host#bnwt", whatever else the host serves: the server falls back to the sources themselves, so
    # a host that does not answer is given up quickly: 2 s to connect, 2 tries)
    POLICIES[_BNWT_HOST + "#bnwt"] = replace(POLICIES.get(_BNWT_HOST, POLICIES[_CDN_HOST]), connect_timeout=2.0,
                                             timeout=10.0, max_attempts=2, base_delay=0.25)
# Architecture v2's compact per-cell inputs (cip.py, BNE_V2_CIP=on: the CDN's cip<N>/, or BNE_V2_CIP_URL): a lane of
# their own like the BNWT archives' (the sources are the fallback), the CDN's rate (a cold place reads its ring at once)
_CIP_URL = (os.environ.get("BNE_V2_CIP_URL") or "").strip()
_CIP_HOST = (urlsplit(_CIP_URL).hostname or "") if _CIP_URL.startswith(("http://", "https://")) else _CDN_HOST
POLICIES[_CIP_HOST + "#cip"] = replace(POLICIES.get(_CIP_HOST, POLICIES[_CDN_HOST]), connect_timeout=2.0,
                                       timeout=15.0, max_attempts=2, base_delay=0.25)
# The shared decision archives (decisions.py: the CDN's dec/, or BNGE_DECISIONS_URL): a lane of their own, given up
# quickly like the BNWT archives' (the server plans the cell itself when they do not answer)
_DEC_URL = (os.environ.get("BNGE_DECISIONS_URL") or "").strip()
_DEC_HOST = (urlsplit(_DEC_URL).hostname or "") if _DEC_URL.startswith(("http://", "https://")) else _CDN_HOST
POLICIES[_DEC_HOST + "#dec"] = replace(POLICIES.get(_DEC_HOST, POLICIES[_CDN_HOST]), connect_timeout=2.0,
                                       timeout=15.0, max_attempts=2, base_delay=0.25)
# ... and the lidar road heights' (lidarz.py: the CDN's lz/, or BNGE_LIDARZ_URL; the lidar is read itself on a miss)
_LZ_URL = (os.environ.get("BNGE_LIDARZ_URL") or "").strip()
_LZ_HOST = (urlsplit(_LZ_URL).hostname or "") if _LZ_URL.startswith(("http://", "https://")) else _CDN_HOST
POLICIES[_LZ_HOST + "#lz"] = replace(POLICIES.get(_LZ_HOST, POLICIES[_CDN_HOST]), connect_timeout=2.0,
                                     timeout=15.0, max_attempts=2, base_delay=0.25)
# IGN's Géoplateforme (France's photos, WMTS; roadz's WFS on the same host): its tile service is outside the per-IP
# rate limits and the WFS allows 30 requests/s (cartes.gouv.fr "Limites d'usage", 2026-11-07). The 6/s of the regional
# tile hosts made a fresh French place load ~3 far tiles/s (Paris on the 3D map: 198 s, 2026-11-07)
# 2026-11-11: the photo tiles 50/s, 24 at once: a cold French teleport's ~2,300 tiles kept the 25/s full for its whole
# far field (the settled time was this host's, EOX finished ~30 s earlier). cartes.gouv.fr "Limites d'usage des API"
# (read again 2026-11-11): every API has a per-IP limit "à l'exception notable de l'API « Diffusion d'images tuilées
# WMTS »" (a limit exceeded: HTTP 429 for 5 s, retry-after; netfetch honours it and its breaker stays on). The WFS
# ("ign_wfs" lane: roadz, bdtopo; 30/s published) keeps its own 25/s. BNGE_IGN_RATE: the photo tiles' rate (25: before).
_IGN_RATE = float(os.environ.get("BNGE_IGN_RATE") or 50.0)
# The WFS's open data (BD TOPO, Etalab Licence Ouverte 2.0: reuse and copies allowed) may be pre-downloaded for offline
# play (offline_ok): a saved area in France asked its measured buildings at "predownload" and was refused (PolicyDenied)
# every time, so their records never came ahead of play and the world phase's French tiles were never kept (GitHub
# #1573). Within PREDOWNLOAD_SHARE of the lane's day like every other host; the photo tiles' policy is unchanged.
POLICIES["data.geopf.fr#ign_wfs"] = replace(POLICIES["data.geopf.fr"], rate=25.0, burst=50.0, max_conc=12,
                                            daily_budget=100000, gzip=True, offline_ok=True)
POLICIES["data.geopf.fr"] = replace(POLICIES["data.geopf.fr"], rate=_IGN_RATE, burst=2.0 * _IGN_RATE,
                                    max_conc=max(12, int(_IGN_RATE / 2)), daily_budget=100000)
# A saved area's pre-download of Mapterhorn's endpoint (dem.py: only once the regional archives are out): a lane of its
# own, its own day (PREDOWNLOAD_SHARE of it), so a long route never spends the endpoint's (GitHub #1573 review)
POLICIES["tiles.mapterhorn.com#predl"] = replace(POLICIES["tiles.mapterhorn.com"], max_conc=8, daily_budget=8000)
DEFAULT_POLICY = HostPolicy()

# What each source gives the world, and what the player gets while it does not answer (the user, 2026-10-27: "in case
# a certain source is not responding ... tell the player what that source effects"). Shown after the host in the
# status line (Server.net_note); SOURCES.md says more about each.
ROLES = {
    "basemap.nationalmap.gov": "US aerial photos; coarser satellite photos meanwhile",
    _CDN_HOST: "satellite photos of the distant land, road tags and the weekly railway, lane and sign data (the "
               "project's own tile host); the other photo sources, Pages' copy of the data meanwhile",
    "imagery.nationalmap.gov": "detailed US aerial photos (NAIP); coarser photos meanwhile",
    **({_BNWT_HOST: "map data prebaked (our own tiles: water, land use, roads, buildings, places); Overture's files "
                    "meanwhile"} if _BNWT_HOST and _BNWT_HOST != _CDN_HOST else {}),
    "apps.geo.fpac.usda.gov": "detailed US aerial photos (NAIP, second source); coarser photos meanwhile",
    "mdgeodata.md.gov": "Maryland's 6-inch aerial photos; coarser photos meanwhile",
    "tiles.maps.eox.at": "worldwide satellite photos; new ground outside the detailed-photo regions may stay plain",
    "tiles.mapterhorn.com": "terrain heights; new places use the coarser backup meanwhile",
    "download.mapterhorn.com": "detailed terrain heights (second source) and the list of where they exist; new places "
                               "may load slower",
    "data.source.coop": "detailed terrain heights (Mapterhorn's archives); Mapterhorn's own hosts meanwhile",
    "s3.amazonaws.com": "terrain heights (backup source); only matters while the main one is down too",
    "copernicus-dem-30m.s3.amazonaws.com": "terrain heights near the poles",
    "canelevation-dem.s3.ca-central-1.amazonaws.com": "Canada's lidar ground under the distant terrain; as before meanwhile",
    "nrs.objectstore.gov.bc.ca": "British Columbia's detailed aerial photos (and its lidar, if on); coarser photos meanwhile",
    "nz-imagery.s3-ap-southeast-2.amazonaws.com": "New Zealand's detailed aerial photos; the satellite picture meanwhile",
    "stac.overturemaps.org": "the map data's file list; the copy that comes with the app is used meanwhile",
    "overturemaps-us-west-2.s3.us-west-2.amazonaws.com":
        "roads, buildings, water and land use; places not visited before may come without them",
    "overturemapswestus2.blob.core.windows.net":
        "roads, buildings, water and land use (second source); only matters while the first is down too",
    "tiles.overturemaps.org": "roads, buildings, water and land use, fast; the other map sources stand in",
    "overturemaps-extras-us-west-2.s3.us-west-2.amazonaws.com":
        "roads, buildings, water and land use, fast (second source); the other map sources stand in",
    "overturemaps-extras-us-west-2.s3.amazonaws.com":
        "roads, buildings, water and land use, fast (third source); the other map sources stand in",
    "esa-worldcover.s3.eu-central-1.amazonaws.com":
        "land cover (ground materials, rocks, town streets); places not visited before get a plain ground meanwhile",
    "dataforgood-fb-data.s3.amazonaws.com": "the trees; places not visited before have none meanwhile",
    "gis.ngdc.noaa.gov": "sea depths; new coasts get a plain sloping sea floor meanwhile",
    "davidmegginson.github.io": "the airport list; the copy on disk is used meanwhile",
    "data.openstreetmap.us": "road details from OpenStreetMap (lanes, widths, sidewalks); estimated meanwhile",
    "s3-us-west-2.amazonaws.com": "US lidar for bridge deck heights; estimated meanwhile",
    "wms.nibio.no": "Norway's mapped spruce, pine and broadleaf woods; the usual tree mix meanwhile",
    "nvdbapiles.atlas.vegvesen.no": "Norway's measured road, bridge and tunnel heights (and, where switched on, its "
                                    "surveyed road widths, lines and signs); estimated meanwhile",
    "api.3dbag.nl": "the Netherlands' measured roof shapes and heights (3DBAG); predicted meanwhile",
    "portal.csdi.gov.hk": "Hong Kong's road lines and LiDAR index for measured road heights; estimated meanwhile",
    "bulkdata.csdi.gov.hk": "Hong Kong's LiDAR for measured road and bridge heights and the terrain; estimated "
                            "meanwhile",
    "tecnagamer.github.io": "railway details, US railroad crossing equipment, lane markings and New York's "
                            "building setbacks; estimated meanwhile",
    "gibs.earthdata.nasa.gov": "the clouds seen from space; a clear sky from orbit meanwhile",
    "noaadata.apps.nsidc.org": "the satellites' snow map (Local snow); the snow from the weather alone meanwhile",
    "api.open-meteo.com": "live weather; the weather stays as it is meanwhile",
    "transition.fcc.gov": "US radio transmitter records for the weekly FCC pack",
    "www.fcc.gov": "US radio transmitter records for the weekly FCC pack",
    "dir.xiph.org": "Icecast streams for radio stations",
    "www.weather.gov": "NOAA Weather Radio transmitters",
    "api.weather.gov": "National Weather Service forecasts and alerts",
    "radio.garden": "local radio stations and channels from Radio Garden",
    "opml.radiotime.com": "radio station matches from TuneIn",
    "us.api.iheart.com": "US radio stations from iHeart",
    "playerservices.streamtheworld.com": "stream addresses for identified radio stations",
    "api.adsb.lol": "live air traffic; the other aircraft sources stand in",
    "api.airplanes.live": "live air traffic (a stand-in source)",
    "opendata.adsb.fi": "live air traffic (a stand-in source)",
    "api.adsbdb.com": "flight routes of the live air traffic",
    "downloads.sourceforge.net": "the gravity model; standard gravity meanwhile",
    "photon.komoot.io": "the map's address search (the other search sources stand in)",
    "nominatim.openstreetmap.org": "street and address search on Enter",
    "www.wikidata.org": "landmarks in the map's search",
    "overpass-api.de": "nearby category search on Enter; the bus lines near you (Bus lines)",
    "query.wikidata.org": "notable category search on Enter",
    "routing.openstreetmap.de": "GPS routes",
    "valhalla1.openstreetmap.de": "GPS routes without highways and bus line routes (the normal route meanwhile)",
    "earth.tgforever.net": "the BeamNG.Earth server list in BeamMP",
    "raw.githubusercontent.com": "the update check",
    "api.github.com": "one-click updates",
    "github.com": "one-click updates",
}


ROLES.update({f"{lang}.wikipedia.org": "landmarks in the map's search" for lang in WIKIPEDIA_LANGS})
ROLES.setdefault("tiles.tgforever.net", "weekly US highway route memberships; saved data meanwhile")


def role_of(host):
    """What host gives the world and what is missing while it does not answer (ROLES; a regional photo source by its
    place), or None for a host not known here."""
    host = host.split("#", 1)[0]
    got = ROLES.get(host)
    if got is not None:
        return got
    import urllib.parse
    import imagery_regional
    for name, (url, *_rest) in imagery_regional.REGIONAL.items():
        if urllib.parse.urlsplit(url).hostname == host:
            return f"{imagery_regional.PLACE.get(name, name)}'s detailed aerial photos; coarser photos meanwhile"
    return None


# --- errors ------------------------------------------------------------------------------------
_quiet = threading.local()      # set while a "predownload" request runs: its errors are no build's (no revisit.fault)


class FetchError(IOError):
    """A request that did not give data. retry_after: s before asking this host again helps."""

    def __init__(self, msg, url=None, host=None, retry_after=0.0, status=None, fault=True):
        super().__init__(msg)
        self.url, self.host, self.retry_after, self.status = url, host, retry_after, status
        self.faulted = False            # (fault False: one attempt's error of a get(retry_fault="final"): _fault_final)
        # (no data there, a dropped prefetch: as it should be; a saved area's download ahead: no build waited on it)
        fault = fault and not isinstance(self, (NotFound, Deferred)) and not getattr(_quiet, "on", False)
        if fault:
            import revisit
            revisit.fault()             # (a build that goes on without it is not kept)
            self.faulted = True
        if jobtrace.ON:     # (BNGE_JOBTRACE, tq449: this error, a retried attempt's or the request's, and its fault)
            jobtrace.nf_error(self, fault)


def _fault_final(e):
    """The one fault of a failed get(retry_fault="final") (tq457): at the logical call's exit, for its last error e
    (None: it failed before any attempt failed, nothing to count), unless e already faulted (an admission error,
    HostUnavailable between attempts: built faulting) or is no build's failure (NotFound, Deferred, a quiet request)."""
    if (not isinstance(e, FetchError) or e.faulted or isinstance(e, (NotFound, Deferred))
            or getattr(_quiet, "on", False)):
        return
    import revisit
    revisit.fault()
    e.faulted = True


class NotFound(FetchError):
    """404 / 410: the host has no data there (the caller remembers it: missindex.record)."""


class RateLimited(FetchError):
    """429 / 3xx from a tile host / Retry-After, or a demand request that would wait > max_wait."""


class HostUnavailable(FetchError):
    """The host's circuit breaker is open: no network request was made."""


class Offline(HostUnavailable):
    """--offline: only the disk caches serve."""


class BudgetExceeded(FetchError):
    """The host's daily budget is used up (hard), or prefetch / background past 80 % of the soft one. retry_at: the Unix
    time the refusing day's budget resets (its end, UTC), whenever the caller gets to read this."""
    retry_at = None


class PolicyDenied(FetchError):
    """The host's policy forbids this request (never at runtime, interactive only, no prefetch)."""


class Deferred(FetchError):
    """A prefetch / background request refused for lack of tokens or a free slot (dropped, not queued)."""


class FetchFailed(FetchError):
    """Network errors or bad statuses after every attempt."""


class BadResponse(FetchFailed):
    """A 200 that is not the data (an HTML error page from a tile host)."""


class HtmlPage(BadResponse):
    """A 2xx answer that is an HTML page where a binary policy's host should send data (_classify): the host answered,
    with no file at that address (a CDN's fallback page; tq187: mtarchive.endpoint_session reads it as no binding)."""


class TooLarge(BadResponse):
    """A body past the caller's max_bytes (Fetcher.get), on the wire or decoded: not read further, not asked again."""


# --- stale-if-error refreshes ------------------------------------------------------------------
# A cached input past its time to live (a dataset's manifest, Mapterhorn's file list, the switch file...) is asked
# again while its older copy stays usable. That ask failing (offline, a host down, an HTTP error, a malformed answer)
# keeps the older copy: the build read a whole input, not a short one, so the refresh's error must not fault it
# (revisit.fault: FetchError does at its construction; a background thread's fault is every running build's). 2026-11-24:
# a frozen test cache, offline players and a GitHub Pages outage had every plan made "short" by the daily manifest
# refreshes of the rail and lane datasets, and by the weekly one of Mapterhorn's file list.

@contextmanager
def stale_ok(on=True):
    """with stale_ok(have_copy): the requests this thread makes inside fault no build when they fail (on: an older copy
    is in hand and is used then: stale-if-error). on False: as without it (no copy at all: a failure is a genuinely
    missing input, the build is short)."""
    if not on:
        yield
        return
    prev = getattr(_quiet, "on", False)
    _quiet.on = True
    try:
        yield
    finally:
        _quiet.on = prev


_htmlmiss = threading.local()   # set inside html_missing()


@contextmanager
def html_missing():
    """with html_missing(): an HTML page a binary policy's host answers this thread's requests with is that host's
    "no such file" (a CDN's fallback page: mtarchive's archives.json), raised as HtmlPage but, as a 404, no failure of
    the host's breaker (tq187 final review: a missing binding counted toward opening the CDN host's circuit)."""
    prev = getattr(_htmlmiss, "on", False)
    _htmlmiss.on = True
    try:
        yield
    finally:
        _htmlmiss.on = prev


class RequestCancelled(Exception):
    """The caller abandoned this work. Host health and retry budgets are unaffected."""


_window = ContextVar("fetch_window", default=None)


class RequestWindow:
    """An absolute monotonic deadline shared by all fetches in a refresh."""
    def __init__(self, deadline, cancel):
        self.deadline, self.cancel = deadline, cancel

    def remaining(self):
        left = self.deadline - time.monotonic()
        if left <= 0 or self.cancel.is_set():
            raise RequestCancelled
        return left

    def acquire(self, lock, timeout=None):
        end = time.monotonic() + timeout if timeout is not None else self.deadline
        while True:
            left = self.remaining()
            if lock.acquire(timeout=max(0, min(0.05, left, end - time.monotonic()))):
                return True
            self.remaining()
            if timeout is not None and time.monotonic() >= end:
                return False

    @contextmanager
    def watch_socket(self, sock):
        # getresponse and even read1 (chunk headers/trailers) may read repeatedly
        # inside http.client. Wake a blocked read, including a silent connection.
        done = threading.Event()

        def watch():
            while not done.wait(max(0, min(0.05, self.deadline - time.monotonic()))):
                if self.cancel.is_set() or time.monotonic() >= self.deadline:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    return

        worker = threading.Thread(target=watch, daemon=True, name="fetch-deadline")
        worker.start()
        try:
            yield
        finally:
            done.set()
            worker.join()


@contextmanager
def request_window(deadline, cancel):
    window = RequestWindow(deadline, cancel)
    token = _window.set(window)
    try:
        yield window
    finally:
        _window.reset(token)


@contextmanager
def request_lock(lock):
    window = _window.get()
    if window is None:
        lock.acquire()
    else:
        window.acquire(lock)
    try:
        yield
    finally:
        lock.release()


def _pause(sleep, seconds):
    window = _window.get()
    if window is None:
        sleep(seconds)
    else:
        window.cancel.wait(min(seconds, window.remaining()))
        window.remaining()


class Backoff:
    """When a cached input's failed refresh is tried again: base_s after the first failure, twice as long after each
    further one in a row, at most max_s; ok() (an answer) starts over. Not locked: under the owner's lock.
    failed() is True for the first failure in a row (log it at info, the others at debug: no log line per try)."""

    def __init__(self, base_s, max_s=None):
        self.base_s = float(base_s)
        self.max_s = float(max(base_s, max_s if max_s is not None else 8 * base_s))
        self.failures = 0
        self.at = None              # when the last failure was (the clock the caller passes)
        self.until = None           # no try before this (None: due)

    def due(self, now):
        return self.until is None or now >= self.until

    def failed(self, now):
        self.failures += 1
        self.at = now
        self.until = now + min(self.max_s, self.base_s * 2 ** min(self.failures - 1, 30))
        return self.failures == 1

    def ok(self):
        self.failures = 0
        self.at = self.until = None


def refresh_failed(logger, backoff, now, what, e):
    """Note a failed refresh of a cached input (what) whose older copy stays in use: backoff.failed(now), logged at
    info the first time in a row, then at debug."""
    first = backoff.failed(now)
    logger.log(logging.INFO if first else logging.DEBUG,
               "%s: refresh failed (%s: %s); the older copy stays in use, asked again in %.0f s",
               what, type(e).__name__, e, backoff.until - now)


@dataclass
class Response:
    status: int
    body: bytes
    headers: dict = field(default_factory=dict)     # lower-case names
    elapsed: float = 0.0                            # s, the successful attempt alone


def host_of(url):
    return urlsplit(url).hostname or ""


def parse_retry_after(value, now_wall=None):
    """Retry-After (delta-seconds or an HTTP date) -> seconds clamped to [1, 900], or None."""
    if value is None:
        return None
    value = str(value).strip()
    try:
        s = float(value)
    except ValueError:
        try:
            d = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
        if d is None:
            return None
        s = d.timestamp() - (time.time() if now_wall is None else now_wall)
    if s != s:      # NaN
        return None
    return min(RETRY_AFTER_MAX, max(RETRY_AFTER_MIN, s))


def miss_alive(path, ttl, now_wall=None):
    """Is the 404 remembered for marker path ("<dir>/<y>.404": missindex.py's column index, or an old marker file
    whose mtime is the time of the 404) still valid: younger than ttl (None: forever)?"""
    t = missindex.when(path)
    if t is None:
        return False
    if ttl is None:
        return True
    return (time.time() if now_wall is None else now_wall) - t < ttl


# --- token bucket ------------------------------------------------------------------------------
class TokenBucket:
    """rate tokens/s up to burst, refilled on read. take() waits (demand), try_take() does not."""

    def __init__(self, rate, burst, clock=time.monotonic, sleep=time.sleep):
        import fast
        fast.require(566, "netfetch admission")
        self.clock, self.sleep = clock, sleep
        self._bucket = fast._ef.NetBucket(rate, burst, clock())
        self.lock = threading.Lock()

    @property
    def rate(self):
        return self._bucket.rate

    def level(self):
        with self.lock:
            return self._bucket.level(self.clock())

    def take(self, timeout=None, floor=0.0):
        """Take one token, sleeping until there is one; False (nothing taken) if that would take
        longer than timeout seconds, or the bucket is paused (a Retry-After, also while waiting: the
        host's breaker is open for as long, so the caller fails over instead of sleeping it out). floor: tokens that
        must stay in the bucket (demand leaves URGENT_TOKENS to urgent requests)."""
        deadline = None if timeout is None else self.clock() + timeout
        while True:
            with self.lock:
                wait = self._bucket.take(self.clock(), deadline, floor)
            if wait is None or wait == 0.0:
                return wait is not None
            _pause(self.sleep, wait)

    def wait_time(self):
        with self.lock:
            return self._bucket.wait_time(self.clock(), 0.0)

    def try_take(self, reserve=0.0):
        """Take one token now if the bucket holds more than reserve x burst (and at least one)."""
        with self.lock:
            return self._bucket.try_take(self.clock(), reserve)

    def pause(self, until):
        """No tokens until `until` (clock time); the bucket is emptied."""
        with self.lock:
            self._bucket.pause(self.clock(), until)

    def set_rate(self, rate):
        with self.lock:
            self._bucket.set_rate(self.clock(), rate)


# --- circuit breaker ---------------------------------------------------------------------------
class CircuitBreaker:
    """closed -> open after `threshold` failures within `window` s (or trip()); open -> half-open
    after the open time: one probe; its success closes the breaker (open time reset), its failure
    re-opens it for twice as long (up to max_open)."""

    def __init__(self, threshold=5, window=30.0, open_s=30.0, max_open=900.0, clock=time.monotonic):
        import fast
        fast.require(566, "netfetch circuit breaker")
        self._breaker = fast._ef.NetBreaker(threshold, window, open_s, max_open)
        self.clock = clock
        self.lock = threading.Lock()

    @property
    def open_s(self):
        return self._breaker.open_s

    @property
    def open_until(self):
        return self._breaker.open_until

    @property
    def state(self):
        return self._breaker.state

    @property
    def trips(self):
        return self._breaker.trips

    def is_open(self):
        """Not closed: open, or half-open and not yet proven."""
        with self.lock:
            return self._breaker.is_open()

    def release_probe(self):
        """The probe ended without a verdict (dropped before the network): the next request probes."""
        with self.lock:
            self._breaker.release_probe()

    def success(self):
        """True if this closed the breaker. A success while open is a request that started before it
        opened (a late answer after a Retry-After): only the probe may close it."""
        with self.lock:
            return self._breaker.success()

    def allow(self):
        """(allowed, is_probe, seconds until it may be asked again)."""
        with self.lock:
            return self._breaker.allow(self.clock())

    def may_try(self):
        """Would a request be let through now (allow()): closed, or its open time over with no probe out. An open
        breaker closes only through a request's probe, so a caller waiting for is_open() to clear would wait for
        ever when nothing else asks the host."""
        with self.lock:
            return self._breaker.may_try(self.clock())

    def failure(self):
        """True if this opened the breaker."""
        with self.lock:
            return self._breaker.failure(self.clock())

    def trip(self, seconds):
        """Open now for `seconds` (a Retry-After)."""
        with self.lock:
            self._breaker.trip(self.clock(), seconds)


# --- transport ---------------------------------------------------------------------------------
def windows_ssl_context():
    """Use Windows' native certificate verification for HTTPS (not CERT_NONE).

    Windows curl/Schannel can build a valid certificate path while OpenSSL's
    chain selection rejects a stale or expired intermediate. truststore uses
    Windows CryptoAPI to validate the whole chain, including hostname.
    """
    if os.name != "nt":
        return None
    try:
        import truststore
    except ImportError:
        log.warning("Windows native TLS certificate verification unavailable: install truststore")
        return None
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def default_ssl_context():
    """The TLS context http.client makes for an HTTPS connection it is not handed one (certificates verified, ALPN
    http/1.1), made once: each connection made its own, the system's certificate store read again every time (~3 ms of
    CPU idle, far more on a loaded machine; ~1 CPU-s of a cold place's ~250 connections, py-spy 2026-11-11)."""
    make = getattr(http.client, "_create_https_context", None)
    try:
        return make(11) if make is not None else ssl.create_default_context()
    except (TypeError, ValueError, ssl.SSLError):
        return None


# System DNS and platform certificate verification can block without a usable
# socket. Bound the workers that may outlive their caller in those OS calls.
_DIAL_SLOTS = threading.BoundedSemaphore(4)


class _WindowDial:
    """Own a new connection until setup finishes or the requester abandons it."""
    def __init__(self, window, conn):
        self.window, self.conn = window, conn
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.interrupt = self.error = None
        self.abandoned = False

    def _tcp(self, address, timeout, source_address):
        self.window.remaining()
        addresses = socket.getaddrinfo(*address, 0, socket.SOCK_STREAM)
        error = OSError("getaddrinfo returned an empty list")
        for family, kind, proto, _, addr in addresses:
            try:
                with self.lock:
                    self.window.remaining()
                    if self.abandoned:
                        raise RequestCancelled
                    self.interrupt = sock = socket.socket(family, kind, proto)
                sock.settimeout(min(timeout, self.window.remaining()))
                if source_address:
                    sock.bind(source_address)
                sock.connect(addr)
                with self.lock:
                    sock.settimeout(min(timeout, self.window.remaining()))
                    # http.client now owns sock. TLS detaches it, so keep a
                    # duplicate for shutdown throughout proxy CONNECT and TLS.
                    self.interrupt = sock.dup()
                return sock
            except OSError as exc:
                error = exc
            with self.lock:
                self._disarm()
        self.window.remaining()
        raise error

    def _disarm(self):
        if self.interrupt is not None:
            try:
                self.interrupt.close()
            except OSError:
                pass
            self.interrupt = None

    def _run(self):
        original = self.conn._create_connection
        try:
            self.conn._create_connection = self._tcp
            self.conn.connect()  # http.client owns proxy headers, SNI and TLS verification
        except BaseException as exc:
            self.error = exc
        finally:
            self.conn._create_connection = original
            try:
                with self.lock:
                    self._disarm()
                    discard = self.abandoned or self.error is not None
                    self.done.set()
                if discard:
                    self.conn.close()
            finally:
                _DIAL_SLOTS.release()

    def connect(self):
        self.window.acquire(_DIAL_SLOTS)
        try:
            threading.Thread(target=self._run, daemon=True, name="fetch-connect").start()
        except BaseException:
            _DIAL_SLOTS.release()
            raise
        try:
            while not self.done.wait(min(0.05, self.window.remaining())):
                pass
            self.window.remaining()
        except BaseException:
            with self.lock:
                self.abandoned = True
                if self.done.is_set() and self.error is None:
                    self.conn.close()
                elif self.interrupt is not None:
                    try:
                        self.interrupt.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    self._disarm()
            raise
        if self.error is not None:
            raise self.error


class HttpsTransport:
    """GET over persistent HTTP(S) connections shared by the threads (a fresh TLS handshake per tile roughly doubled
    the latency): a request takes an idle connection to its host (and proxy) or opens one, and gives it back once its
    answer is read. Each thread had its own, so the short-lived pools' threads (a lidar cell's node reads, a cell's
    tile reads) opened ~250 connections for ~800 requests of a cold place, ~170 ms each (Salina KS, 2026-11-11). Idle
    ones are kept POOL_IDLE_MAX per host, POOL_IDLE_S at most. No redirects are followed. Honours HTTP_PROXY /
    HTTPS_PROXY / NO_PROXY (and urllib.request.getproxies() as a fallback) so users behind a corporate proxy can reach
    the data sources; SOCKS proxies are not supported (PySocks is not a dependency)."""

    POOL_IDLE_MAX = 16          # idle connections kept per host (and proxy)
    POOL_IDLE_S = 30.0          # s an idle connection is kept (hosts close theirs after ~20-60 s idle: a request on an
                                # older one would likely cost a failed send and a fresh connection anyway)

    def __init__(self):
        self._idle = {}             # (scheme, netloc, proxy...) -> [(connection, monotonic time it was given back)]
        self._idle_lock = threading.Lock()
        self._tls_context = windows_ssl_context() or default_ssl_context()

    def _take(self, key):
        """An idle connection to key's host (the most recently used), or None; older ones are closed."""
        now = time.monotonic()
        stale, got = [], None
        with self._idle_lock:
            idle = self._idle.get(key)
            while idle:
                conn, at = idle.pop()
                if now - at <= self.POOL_IDLE_S:
                    got = conn
                    break
                stale.append(conn)
        for conn in stale:
            conn.close()
        return got

    def _give(self, key, conn):
        """conn (its answer read) kept for the next request to its host, or closed when enough are kept."""
        with self._idle_lock:
            idle = self._idle.setdefault(key, [])
            if len(idle) < self.POOL_IDLE_MAX:
                idle.append((conn, time.monotonic()))
                return
        conn.close()

    # --- proxy helpers ---------------------------------------------------------------
    SYSTEM_PROXIES_S = 60.0     # the system's proxy settings (getproxies: the registry on Windows) read at most this often

    _system = {"fn": None, "at": float("-inf"), "val": {}}

    @classmethod
    def _system_proxies(cls):
        """urllib.request.getproxies(), kept SYSTEM_PROXIES_S: it was read up to three times per request (on Windows
        from the registry), every tile's download (2026-11-02). A different getproxies (a test's mock) is read anew."""
        fn, now, got = urllib.request.getproxies, time.monotonic(), cls._system
        if got["fn"] is not fn or now - got["at"] > cls.SYSTEM_PROXIES_S:
            try:
                val = fn() or {}
            except Exception:
                val = {}
            got.update(fn=fn, at=now, val=val)
        return got["val"]

    @classmethod
    def _resolve_proxy(cls, scheme, host):
        """Return (proxy_host, proxy_port, proxy_user, proxy_pass) or None when no proxy applies."""
        # NO_PROXY / no_proxy: comma-separated list of hosts (or suffixes) to bypass.
        no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
        if not no_proxy:
            no_proxy = cls._system_proxies().get("no", "") or ""
        for entry in (e.strip() for e in no_proxy.split(",") if e.strip()):
            if entry == "*" or host == entry or host.endswith("." + entry):
                return None
        # env first (higher priority), then urllib's view of the system proxy
        for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            val = os.environ.get(var)
            if val:
                break
        else:
            sysp = cls._system_proxies()
            val = sysp.get(scheme) or sysp.get("all")
        if not val:
            log.debug("net: no proxy for %s (no env var / system proxy)", host)
            return None
        val = val.strip()
        if "://" in val:
            val = val.split("://", 1)[1]
        user = passw = None
        if "@" in val:
            creds, val = val.rsplit("@", 1)
            if ":" in creds:
                user, passw = creds.split(":", 1)
            else:
                user = creds
        if ":" in val:
            phost, pport = val.rsplit(":", 1)
            try:
                pport = int(pport)
            except ValueError:
                phost, pport = val, (443 if scheme == "https" else 80)
        else:
            phost, pport = val, (443 if scheme == "https" else 80)
        if phost.lower().startswith("socks"):
            log.warning("net: SOCKS proxies are not supported; ignoring %s", val)
            return None
        log.debug("net: proxy resolved for %s: %s:%d (user=%s)", host, phost, pport, user or "-")
        return phost, pport, user, passw

    def request(self, url, headers, timeout):
        """(status, {lower-case header: value}, body). A public S3 source on an IPv6-only network (GitHub #763: its
        hosts have no AAAA record) goes to the bucket's dual-stack endpoint (PR #808), but only once an IPv4 connection
        to it found no route (_no_route), and from then on for this run: Python's http.client has no Happy Eyeballs, so
        on the many networks where IPv6 is set up but broken, dual-stack hosts first would wait out every new
        connection's IPv6 attempt. Source URLs stay the cache, quota and NO_PROXY identities; proxied requests are left
        to the proxy."""
        u = urlsplit(url)
        proxy = self._resolve_proxy(u.scheme, u.hostname or "")
        host = (u.hostname or "").lower()
        auth = any(k.lower() == "authorization" for k in headers)
        if proxy is None and host in _DUALSTACK_HOSTS:
            dual = _dualstack(url, auth)
            if dual != url:
                return self._request_once(dual, headers, timeout, proxy)
        try:
            return self._request_once(url, headers, timeout, proxy)
        except OSError as e:
            if proxy is not None or not _no_route(e):
                raise
            dual = _dualstack(url, auth)
            if dual == url:
                raise
            got = self._request_once(dual, headers, timeout, proxy)
            if host not in _DUALSTACK_HOSTS:
                _DUALSTACK_HOSTS.add(host)
                log.info("net: %s has no IPv4 route here: its dual-stack endpoint from now on (%s)", host,
                         urlsplit(dual).hostname)
            return got

    def _request_once(self, url, headers, timeout, proxy):
        """request's one connection: url as given (proxy: _resolve_proxy's for it, or None). timeout: s, or (s to
        connect, s for each read after)."""
        connect_timeout, timeout = timeout if isinstance(timeout, tuple) else (timeout, timeout)
        u = urlsplit(url)
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        if proxy is None:
            key = (u.scheme, u.netloc, None)
        else:
            log.debug("net: %s -> proxy %s:%d", url, proxy[0], proxy[1])
            key = (u.scheme, u.netloc, proxy[0], proxy[1])
        window = _window.get()
        fresh = False                   # (once a reused connection failed: a new one)
        while True:
            if window is not None:
                connect_timeout = min(connect_timeout, window.remaining())
                timeout = min(timeout, window.remaining())
            conn = None if fresh else self._take(key)
            reused = conn is not None
            if reused:                  # (this request's timeout, not the one the connection was opened with)
                conn.timeout = timeout
                sock = getattr(conn, "sock", None)
                if sock is not None:
                    try:
                        sock.settimeout(timeout)
                    except OSError:
                        pass
            else:
                if proxy is not None and u.scheme == "https":
                    phost, pport, puser, ppass = proxy
                    kwargs = {"timeout": connect_timeout}
                    if self._tls_context is not None:
                        kwargs["context"] = self._tls_context
                    conn = http.client.HTTPSConnection(phost, pport, **kwargs)
                    if puser is not None:
                        creds = base64.b64encode(f"{puser}:{ppass or ''}".encode()).decode()
                        conn.set_tunnel(u.hostname, u.port or 443,
                                       headers={"Proxy-Authorization": f"Basic {creds}"})
                    else:
                        conn.set_tunnel(u.hostname, u.port or 443)
                elif proxy is not None:
                    phost, pport, puser, ppass = proxy
                    conn = http.client.HTTPConnection(phost, pport, timeout=connect_timeout)
                    if puser is not None:
                        creds = base64.b64encode(f"{puser}:{ppass or ''}".encode()).decode()
                        conn._proxy_auth = f"Basic {creds}"
                else:
                    if u.scheme == "https":
                        kwargs = {"timeout": connect_timeout}
                        if self._tls_context is not None:
                            kwargs["context"] = self._tls_context
                        conn = http.client.HTTPSConnection(u.netloc, **kwargs)
                    else:
                        conn = http.client.HTTPConnection(u.netloc, timeout=connect_timeout)
            if window is not None and conn.sock is None:
                conn.timeout = connect_timeout
                try:
                    _WindowDial(window, conn).connect()
                except (http.client.HTTPException, OSError):
                    if not reused:
                        raise
                    fresh = True
                    continue
                conn.timeout = timeout
            cleanup = ExitStack()
            try:
                if window is None and not reused and connect_timeout != timeout:
                    conn.timeout = connect_timeout
                    conn.connect()
                    conn.timeout = timeout
                    conn.sock.settimeout(timeout)
                if window is not None:
                    conn.sock.settimeout(min(timeout, window.remaining()))
                    cleanup.enter_context(window.watch_socket(conn.sock))
                req_headers = dict(headers, Connection="keep-alive")
                if proxy is not None and u.scheme == "http":
                    phost, pport, puser, ppass = proxy
                    if getattr(conn, "_proxy_auth", None):
                        req_headers["Proxy-Authorization"] = conn._proxy_auth
                    # absolute URL for the proxy
                    full_url = url
                    conn.request(getattr(_body_cap, "method", "GET"), full_url, headers=req_headers)
                else:
                    conn.request(getattr(_body_cap, "method", "GET"), path, headers=req_headers)
                r = conn.getresponse()
                if window is not None:
                    cleanup.callback(r.close)
                    window.remaining()
                ioprofiler.headers_received()
                rh = {k.lower(): v for k, v in r.getheaders()}
                if r.status == 200 and (headers or {}).get("Range") and \
                        _range_ignored(headers, rh.get("content-length")):
                    # a range asked for and the whole file coming (the CDN's osmtags archive, 2,366 MB for a 9-80 KB
                    # range, twice on 2026-11-11, read into memory beside a teleport): not read, the connection
                    # dropped; the caller sees a 200 with no body (a range error to it, as before, without the file)
                    log.warning("net: %s: HTTP 200 with %s bytes for %s: not read", url, rh.get("content-length"),
                                headers.get("Range"))
                    conn.close()
                    return r.status, rh, b""
                cap = getattr(_body_cap, "n", None)
                if window is None:
                    body = r.read() if cap is None else r.read(cap + 1)
                else:
                    data = bytearray()
                    while cap is None or len(data) <= cap:
                        window.remaining()
                        chunk = r.read1(65536 if cap is None else min(65536, cap + 1 - len(data)))
                        if not chunk:
                            break
                        data.extend(chunk)
                    window.remaining()
                    body = bytes(data)
                if cap is not None and len(body) <= cap and r.length:
                    # (a bounded read ends short at EOF without IncompleteRead: the declared length not met)
                    raise http.client.IncompleteRead(body, r.length)
                out = r.status, rh, body
                if cap is not None and not r.isclosed():    # (the rest not read: the connection is not given back)
                    conn.close()
                    return out
            except (http.client.HTTPException, OSError):
                conn.close()
                if window is not None:
                    window.remaining()
                if not reused:          # a fresh connection failed: that is the attempt's result (the
                    raise               # Fetcher retries through the bucket, with backoff)
                fresh = True            # the server may have closed the idle keep-alive connection: reconnect once
                continue
            except BaseException:       # (not given back half read)
                conn.close()
                raise
            finally:
                cleanup.close()
            if window is not None:
                # The watcher has joined. Never pool a socket it shut down as the read finished.
                try:
                    window.remaining()
                except RequestCancelled:
                    conn.close()
                    raise
            self._give(key, conn)
            return out


GZIP_MAX_BYTES = 256 * 1024 * 1024    # a gzip answer decoded to more than this is a failed attempt (a gzip bomb)
_ENCODED = ("content-encoding", "content-length")     # (describe the bytes on the wire, not the decoded body)
_body_cap = threading.local()   # n: the bytes past which the transport stops reading a body (Fetcher.get max_bytes)


class _GzipTooLarge(OSError):
    """_gunzip: the body decodes past its limit."""


def _gunzip(rh, body, limit=GZIP_MAX_BYTES):
    """(headers, body) decoded when the answer says Content-Encoding: gzip (a request of ours that asked for it), else
    as they came. Every member of a multi-member stream (RFC 1952) is decoded. A broken or truncated stream raises
    OSError (a failed attempt, retried as one); one that decodes past limit bytes in all _GzipTooLarge (an OSError)."""
    rh = rh or {}
    if not body or rh.get("content-encoding", "").strip().lower() != "gzip":
        return rh, body
    out, rest = [], body
    room = limit
    while rest:
        if room <= 0:       # (max_length 0 would mean no limit)
            raise _GzipTooLarge(f"gzip body decodes past {limit} bytes")
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            part = d.decompress(rest, room)
        except zlib.error as e:
            raise OSError(f"bad gzip body: {e}") from None
        if d.unconsumed_tail:
            raise _GzipTooLarge(f"gzip body decodes past {limit} bytes")
        if not d.eof:
            raise OSError("bad gzip body: truncated")
        out.append(part)
        room -= len(part)
        rest = d.unused_data
    return {k: v for k, v in rh.items() if k.lower() not in _ENCODED}, b"".join(out)


RANGE_IGNORED_MIN = 16 * 1024 * 1024    # bytes: a 200 this big (and 8x the range) for a range request is not read


def _range_ignored(headers, content_length):
    """A request with a Range header answered 200 with a body far larger than the range (the server ignored it): True
    when Content-Length is over RANGE_IGNORED_MIN and 8x the range asked for (a small file sent whole is read)."""
    rng = (headers or {}).get("Range")
    if not rng or not content_length:
        return False
    try:
        n = int(content_length)
        a, b = rng.split("=", 1)[1].split(",", 1)[0].split("-", 1)
        want = int(b) - int(a) + 1 if a and b else 0
    except (ValueError, IndexError):
        return False
    return n > RANGE_IGNORED_MIN and n > 8 * max(want, 1)


# IPv6-only networks (GitHub #763): the public S3 hosts that answered "no route" over IPv4 this run, used through
# their dual-stack endpoints since (transport request)
_DUALSTACK_HOSTS = set()
# errno / WinError of a connection with no route to the address (an IPv6-only network, no NAT64): ENETUNREACH,
# EHOSTUNREACH, EADDRNOTAVAIL; WSAENETUNREACH 10051, WSAEHOSTUNREACH 10065, WSAEADDRNOTAVAIL 10049
_NO_ROUTE = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL, 10051, 10065, 10049}


def _no_route(e):
    """Is OSError e a connection that found no route to the host's (IPv4) address?"""
    return getattr(e, "winerror", None) in _NO_ROUTE or getattr(e, "errno", None) in _NO_ROUTE


def _dualstack(url, authorized):
    """The bucket's dual-stack endpoint URL for a known public S3 source (native earthfast s3_dualstack_url), else
    url."""
    import fast
    fast.require(153, "S3 dual-stack endpoints")
    return fast._ef.s3_dualstack_url(url, bool(authorized))


# --- download speed ---------------------------------------------------------------------------
RATE_MIN_BYTES = 512 * 1024     # a response this large or larger is a speed sample (smaller ones are mostly latency)
RATE_WINDOW_S = 120.0           # the samples of the last this many seconds count ...
RATE_MIN_SAMPLES = 3            # ... at least this many of them
SLOW_MBPS = 0.4                 # MB/s a large response comes in at or slower (the median): a slow connection. A Windows
                                # PC on Wi-Fi got 0.02-0.15 MB/s a request; a first visit's ~75 MB of map data took
                                # minutes and the roads looked stuck (GitHub #241); a wired PC gets 5-15 MB/s


# --- per-host state ----------------------------------------------------------------------------
COUNTERS = ("requests", "bytes", "s2xx", "s3xx", "s4xx", "s404", "s429", "s5xx", "errors", "retries",
            "trips", "deferred", "unavailable",
            # our own limits (telemetry: how often the world waits on them, the user 2026-11-11: "make sure your
            # checking our own set rate limits"): demand / urgent requests that waited WAIT_MS_MIN or more for a slot
            # or a token, the ms they waited, those refused after max_wait, and refusals by the daily budgets
            "waited", "wait_ms", "limit_fail", "budget")
WAIT_MS_MIN = 5


class Host:
    def __init__(self, name, policy, clock, sleep):
        self.name, self.policy = name, policy
        self.bucket = TokenBucket(policy.rate, policy.burst, clock, sleep)
        self.sem = threading.BoundedSemaphore(max(1, policy.max_conc))
        self.urgent_sem = threading.BoundedSemaphore(URGENT_CONC)  # (urgent requests' own slots, then the shared ones)
        self.breaker = CircuitBreaker(policy.breaker_threshold, policy.breaker_window, policy.breaker_open,
                                      policy.breaker_max, clock)
        self.day = dict.fromkeys(COUNTERS, 0)       # this UTC day (persisted)
        self.total = dict.fromkeys(COUNTERS, 0)     # this process's lifetime (telemetry.py sums every process's)
        self.minute = dict.fromkeys(COUNTERS, 0)    # since the last summary
        import fast
        self.budget = fast._ef.NetBudget(policy.daily_budget, policy.daily_hard,
                                        PREDOWNLOAD_SHARE, BUDGET_WARN, BUDGET_REPEAT_S)


# --- every process's totals, for telemetry.py -------------------------------------------------------------------------
# BNE_NETSTATS_PROC (earthd sets it before its worker processes start, so they inherit it): a folder where every process
# writes its fetchers' lifetime per-host counters (<pid>-<instance>.json, at most every PROC_WRITE_S, and at exit); the
# main process's telemetry sums what changed. The worker processes' fetchers keep no stats_dir of their own. The folder
# is the server run's own (earthd: netstats/proc/<run>, telemetry.run_proc_dir): a new run's telemetry never reads an
# older run's files, whose counts were sent already (a restart counted every file left from zero, 2026-11-15 review).
_PROC_DIR = os.environ.get("BNE_NETSTATS_PROC") or None
PROC_WRITE_S = 30.0
_ALL = weakref.WeakSet()            # this process's fetchers
_proc_state = {"at": 0.0, "lock": threading.Lock(), "exit": False}


def process_totals():
    """{host: {counter: n}} of every fetcher of this process, over its lifetime."""
    out = {}
    for f in list(_ALL):
        with f._lock:
            for name, h in f._hosts.items():
                d = out.setdefault(name, dict.fromkeys(COUNTERS, 0))
                for k, v in h.total.items():
                    d[k] += v
    return out


# Finer counts beside the per-host ones (dem.py: a raw elevation tile's source, caller, zoom and how it was answered:
# from the disk, a remembered 404, the tile host's packs, another process's download, the network), this process's
# lifetime, written with its totals and sent by telemetry.py ("dem"). At most DETAIL_MAX keys a process (the rest
# counted under "other"): bounded whatever the callers pass.
DETAIL_MAX = 512
_DETAIL = collections.Counter()
_DETAIL_LOCK = threading.Lock()


def note_detail(key, n=1):
    """One more of key in this process's detail counts (short keys, no positions)."""
    with _DETAIL_LOCK:
        if key not in _DETAIL and len(_DETAIL) >= DETAIL_MAX:
            key = "other"
        _DETAIL[key] += n
    if _PROC_DIR:
        _proc_writer()


def process_details():
    """{key: n} of this process's note_detail counts, over its lifetime."""
    with _DETAIL_LOCK:
        return dict(_DETAIL)


_INSTANCE = [None, None]            # [pid, token]: this process instance's random token (instance())


def instance():
    """A random token of this process instance: its totals file is <pid>-<token>.json, so a pid used again (a worker
    restarted) is never taken for the old process, and neither's counts are counted twice or lost."""
    if _INSTANCE[0] != os.getpid():
        import secrets
        _INSTANCE[0], _INSTANCE[1] = os.getpid(), secrets.token_hex(6)
    return _INSTANCE[1]


def write_process_totals():
    """This process's totals to <BNE_NETSTATS_PROC>/<pid>-<instance>.json (atomic)."""
    if not _PROC_DIR:
        return
    try:
        os.makedirs(_PROC_DIR, exist_ok=True)
        inst = instance()
        path = os.path.join(_PROC_DIR, f"{os.getpid()}-{inst}.json")
        tmp = path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump({"pid": os.getpid(), "inst": inst, "at": time.time(), "hosts": process_totals(),
                       "detail": process_details()}, fh)
        os.replace(tmp, path)
    except OSError as e:
        log.debug("net: process totals: %s", e)


def _proc_writer():
    st = _proc_state
    now = time.monotonic()
    if now - st["at"] < PROC_WRITE_S or not st["lock"].acquire(blocking=False):
        return
    try:
        st["at"] = now
        if not st["exit"]:
            import atexit
            atexit.register(write_process_totals)
            st["exit"] = True
        write_process_totals()
    finally:
        st["lock"].release()


# --- one host's admission shared by the server's processes ------------------------------------------------------------
# A host whose policy is shared (the one-at-a-time export services: Maryland's md6in, NAIP, the regional WMS / ArcGIS
# exports) is admitted across every process of the server, not each process alone: the road-tile processes fetch the
# roofs' photos from the same hosts as the main process's warm (buildings.roof_photo, imagery.fetch_lazy), and each
# process's own bucket, request slots and breaker let four of them ask md6in (1 request/s, one at a time) four times as
# fast, and none saw another's Retry-After or outage (2026-11-13 review). BNGE_NET_SHARED (earthd sets it before its
# worker processes start, so they inherit it): the folder of the gates; unset (tests, tools, a process alone), each
# process's limits as before. Not BNE_: those are part of the revisit cache's code key.
SHARED_ENV = "BNGE_NET_SHARED"
SHARED_DIR = os.environ.get(SHARED_ENV) or None
SHARED_POLL_S = 0.02                # s between tries for a request slot another process holds
GATE_LOG = os.environ.get("BNGE_GATE_LOG") or None      # (measuring: a line per gate admission that waited)


class SharedGate:
    """One host's admission for every process that opens the same folder: a token bucket (rate, burst) and a
    blocked-until time in <dir>/<host>.gate, read and written under its lock, and max_conc request slots, files
    <host>.<i>.slot each locked while a request runs. Times are time.monotonic (one clock for the machine's
    processes). A demand / urgent request waits for a slot and a token (up to max_wait: RateLimited); prefetch and
    background ones take them only when free (Deferred). blocked(): a Retry-After or an open breaker another process
    saw."""

    def __init__(self, d, host, policy, clock=time.monotonic, sleep=time.sleep):
        self.rate, self.burst = float(policy.rate), float(policy.burst)
        self.max_conc = max(1, int(policy.max_conc))
        self.clock, self.sleep = clock, sleep
        safe = "".join(c if c.isalnum() or c in "-." else "_" for c in host)
        os.makedirs(d, exist_ok=True)
        self.path = os.path.join(d, safe + ".gate")
        self.slots = [os.path.join(d, f"{safe}.{i}.slot") for i in range(self.max_conc)]
        import fast
        fast.require(566, "netfetch shared gate")
        self._gate = fast._ef.NetGate(self.path, self.slots, self.rate, self.burst)

    def _state(self, max_wait):
        return self._gate.take(self.clock, max_wait)

    def blocked(self):
        return self._gate.blocked(self.clock)

    def block(self, seconds):
        self._gate.block(self.clock, seconds)

    def _slot(self, wait_s):
        deadline = self.clock() + max(0.0, wait_s)
        while True:
            slot = self._gate.slot()
            if slot is not None or self.clock() >= deadline:
                return slot
            _pause(self.sleep, SHARED_POLL_S)

    def acquire(self, kind, max_wait, url=None, host=None):
        """A slot and a token for one request: (the slot: release() it after the request, the seconds waited for
        them). Raises HostUnavailable (blocked), RateLimited (a demand that would wait past max_wait), Deferred
        (prefetch / background: busy); OSError (the gate's files: a full disk) with nothing held."""
        t_start = self.clock()
        wait = kind in ("demand", "urgent")
        b = self.blocked()
        if b > 0:
            raise HostUnavailable(f"{host}: unavailable for {b:.0f} s (another process's answer)", url, host,
                                  retry_after=b)
        fd = self._slot(max_wait if wait else 0.0)
        if fd is None:
            if wait:
                raise RateLimited(f"{host}: no free request slot within {max_wait:.0f} s (shared)", url, host)
            raise Deferred(f"{host}: busy (shared), {kind} dropped", url, host)

        try:
            what, s = self._state(max_wait if wait else None)
            if what == "blocked":
                raise HostUnavailable(f"{host}: unavailable for {s:.0f} s (another process's answer)", url, host,
                                      retry_after=s)
            if what == "full":
                if wait:
                    raise RateLimited(f"{host}: rate limited for {s:.1f} s (shared)", url, host, retry_after=s)
                raise Deferred(f"{host}: bucket low (shared), {kind} dropped", url, host)
            if s > 0:
                _pause(self.sleep, s)
        except BaseException:
            self.release(fd)
            raise
        waited = self.clock() - t_start
        if GATE_LOG and waited >= WAIT_MS_MIN / 1000:
            try:
                with open(GATE_LOG, "a") as fh:
                    fh.write(f"{time.time():.3f} {os.getpid()} {host} {kind} {waited:.3f}\n")
            except OSError:
                pass
        return fd, waited

    @staticmethod
    def release(fd):
        if fd is not None:
            fd.release()


_GATES = {}
_GATES_LOCK = threading.Lock()


def shared_gate(host, policy, d=None):
    """The process's SharedGate of host (policy.shared, a folder set: SHARED_DIR), or None."""
    d = d or SHARED_DIR
    if not d or not getattr(policy, "shared", False):
        return None
    key = (d, host)
    with _GATES_LOCK:
        g = _GATES.get(key)
        if g is None:
            try:
                g = _GATES[key] = SharedGate(d, host, policy)
            except OSError as e:
                log.debug("net: %s's shared gate: %s", host, e)
                return None
        return g


class Fetcher:
    """See the module docstring. clock / sleep / rng / transport / wall are injectable (tests)."""

    def __init__(self, clock=time.monotonic, sleep=time.sleep, rng=None, transport=None, stats_dir=None,
                 policies=None, default_policy=DEFAULT_POLICY, offline=False, wall=time.time):
        self.clock, self.sleep, self.wall = clock, sleep, wall
        self.rng = rng if rng is not None else random.Random()
        self.transport = transport if transport is not None else HttpsTransport()
        self.stats_dir = stats_dir
        self.policies = dict(POLICIES if policies is None else policies)
        self.default_policy = default_policy
        self.offline_flag = bool(offline)
        self.on_circuit_closed = None
        self._hosts = {}
        self._chains = {}               # name -> hosts of a failover chain (imagery, dem)
        self._lock = threading.Lock()
        self._rng_lock = threading.Lock()
        self._date = self._today()
        self._flushed = clock()
        self._load_stats()
        self._rates = collections.deque(maxlen=64)     # (clock, MB/s) of the large responses (throughput)
        _ALL.add(self)

    def throughput(self):
        """The median speed (MB/s) the large responses of the last RATE_WINDOW_S came in at, or None (too few)."""
        now = self.clock()
        with self._lock:
            r = sorted(v for t, v in self._rates if now - t <= RATE_WINDOW_S)
        return r[len(r) // 2] if len(r) >= RATE_MIN_SAMPLES else None

    def slow(self):
        """The throughput when it is SLOW_MBPS or less (a slow connection), else None."""
        r = self.throughput()
        return r if r is not None and r <= SLOW_MBPS else None

    # --- hosts and policies ------------------------------------------------------------------
    def policy(self, host):
        # (a lane, "host#name": its own policy where there is one ("data.geopf.fr#ign_wfs"), else the host's; its own
        # bucket and breaker: get's lane)
        if "#" in host and host in self.policies:
            return self.policies[host]
        base = host.split("#", 1)[0]
        if RB_HOST.fullmatch(base):
            return self.policies.get(base, RADIO_BROWSER_POLICY)
        return self.policies.get(base, self.default_policy)

    def host(self, name):
        with self._lock:
            h = self._hosts.get(name)
            if h is None:
                h = self._hosts[name] = Host(name, self.policy(name), self.clock, self.sleep)
                if self._loaded.get(name):
                    h.day.update({k: v for k, v in self._loaded[name].items() if k in h.day})
            return h

    def register_chain(self, name, urls_or_hosts):
        """A failover chain (imagery sources, DEM sources): `offline` is true when all are open."""
        hosts = tuple(dict.fromkeys(host_of(u) if "/" in u else u for u in urls_or_hosts))
        with self._lock:
            self._chains[name] = hosts

    def chain_hosts(self, name):
        """The host names registered for failover chain `name`."""
        with self._lock:
            return self._chains.get(name, ())

    @property
    def offline(self):
        """--offline, or every host of the registered chains has its breaker open."""
        if self.offline_flag:
            return True
        with self._lock:
            hosts = {h for c in self._chains.values() for h in c}
        return bool(hosts) and all(self.host(h).breaker.is_open() for h in hosts)

    def unavailable_hosts(self, optional=True):
        """Hosts whose breaker is open (or half-open), sorted; optional=False leaves out the hosts the world
        builds without (HostPolicy.optional)."""
        with self._lock:
            hosts = list(self._hosts.values())
        return sorted(h.name for h in hosts if h.breaker.is_open() and (optional or not h.policy.optional))

    def available(self, host):
        return not self.offline_flag and not self.host(host).breaker.is_open()

    def may_try(self, host):
        """Could a request to host go out now (closed, or its breaker due a probe)? CircuitBreaker.may_try."""
        return not self.offline_flag and self.host(host).breaker.may_try()

    def miss_alive(self, path, url):
        """A 404 remembered for url at marker path (missindex.py) is valid: within the host's miss_ttl, or the host
        cannot be asked now (offline / breaker open), so an expired one still counts as "no data" instead of an
        error."""
        t = missindex.when(path)
        if t is None:
            return False
        host = host_of(url)
        ttl = self.policy(host).miss_ttl
        return ttl is None or self.wall() - t < ttl or not self.available(host)

    # --- admission ---------------------------------------------------------------------------
    def _check_policy(self, h, url, kind):
        p = h.policy
        if kind not in KINDS:
            raise ValueError(f"unknown request kind {kind!r}")
        if p.denied:
            raise PolicyDenied(f"{h.name}: not allowed at runtime", url, h.name)
        if kind == "prefetch" and (p.interactive_only or not p.allow_prefetch):
            raise PolicyDenied(f"{h.name}: no prefetch", url, h.name)
        if kind == "predownload" and (p.interactive_only or not p.offline_ok):
            raise PolicyDenied(f"{h.name}: no pre-download", url, h.name)

    def budget_share(self, url):
        """The share of url's host's soft daily budget used today (0 without one)."""
        h = self.host(host_of(url))
        if not h.policy.daily_budget:
            return 0.0
        with self._lock:
            return h.day["requests"] / h.policy.daily_budget

    def _check_budget(self, h, url, kind):
        now = self.wall() if h.policy.daily_budget is not None else 0.0
        with self._lock:
            used, date = h.day["requests"], self._date
            halve, warning, refusal = h.budget.check(used, kind, now)
            if halve:
                h.bucket.set_rate(h.policy.rate / 2)
        if warning == "over":
            log.warning("net: %s: %d requests today, over the daily budget of %d: half rate, demand only",
                        h.name, used, h.policy.daily_budget)
        elif warning == "near":
            log.warning("net: %s: %d requests today, %d %% of the daily budget of %d: no more prefetch",
                        h.name, used, round(100 * BUDGET_WARN), h.policy.daily_budget)
        if refusal is not None:
            message, count = refusal
            if count:
                self._bump(h, "budget")
            e = BudgetExceeded(f"{h.name}: {message}", url, h.name)
            e.retry_at = calendar.timegm(time.strptime(date, "%Y-%m-%d")) + int(DAY)
            raise e

    def allow(self, host, kind="prefetch"):
        """Would a request of this kind be admitted now (without taking anything)?"""
        h = self.host(host)
        try:
            self._check_policy(h, "", kind)
            self._check_budget(h, "", kind)
        except FetchError:
            return False
        if self.offline_flag or h.breaker.is_open():
            return False
        if kind in ("demand", "urgent"):
            return True
        reserve = PREFETCH_RESERVE if kind == "prefetch" else BACKGROUND_RESERVE
        lv = h.bucket.level()
        return lv >= 1.0 - TOKEN_EPS and lv > reserve * h.policy.burst

    def _acquire(self, h, url, kind):
        """A request slot and a token for one attempt (raises Deferred / RateLimited). Returns the semaphore taken
        (_release gives it back). A demand / urgent request's wait for them is counted (waited, wait_ms, limit_fail)."""
        if kind not in ("urgent", "demand"):
            return self._acquire_now(h, url, kind)
        t0 = self.clock()
        netstate.wait(h.name, True)
        try:
            sem = self._acquire_now(h, url, kind)
        except RateLimited:
            self._bump(h, "limit_fail")
            self._bump(h, "wait_ms", int((self.clock() - t0) * 1000))
            raise
        finally:
            netstate.wait(h.name, False)
        ms = int((self.clock() - t0) * 1000)
        if ms >= WAIT_MS_MIN:
            self._bump(h, "waited")
            self._bump(h, "wait_ms", ms)
        return sem

    def _acquire_now(self, h, url, kind):
        p = h.policy
        if kind in ("urgent", "demand"):
            window = _window.get()
            if kind == "urgent" and h.urgent_sem.acquire(blocking=False):
                sem = h.urgent_sem
            else:
                sem = h.sem
                acquired = sem.acquire(timeout=p.max_wait) if window is None else window.acquire(sem, p.max_wait)
                if not acquired:
                    raise RateLimited(f"{h.name}: no free request slot within {p.max_wait:.0f} s", url, h.name)
            try:
                if not h.bucket.take(p.max_wait, floor=0.0 if kind == "urgent" else URGENT_TOKENS):
                    wait = h.bucket.wait_time()
                    raise RateLimited(f"{h.name}: rate limited for {wait:.1f} s", url, h.name, retry_after=wait)
            except BaseException:
                sem.release()
                raise
            return sem
        if not h.sem.acquire(blocking=False):
            self._bump(h, "deferred")
            raise Deferred(f"{h.name}: busy, {kind} dropped", url, h.name)
        reserve = PREFETCH_RESERVE if kind == "prefetch" else BACKGROUND_RESERVE
        if not h.bucket.try_take(reserve):
            h.sem.release()
            self._bump(h, "deferred")
            raise Deferred(f"{h.name}: bucket low, {kind} dropped", url, h.name)
        return h.sem

    def _admit(self, url, kind, lane=None):
        """Everything before the network: (Host, is_probe). The caller then _acquire()s per attempt."""
        if self.offline_flag:
            raise Offline(f"offline: {url}", url, host_of(url))
        h = self.host(host_of(url) + ("#" + lane if lane else ""))
        self._check_policy(h, url, kind)
        self._check_budget(h, url, kind)
        ok, probe, wait = h.breaker.allow()
        if not ok:
            self._bump(h, "unavailable")
            raise HostUnavailable(f"{h.name} unavailable for {wait:.0f} s (circuit open)", url, h.name,
                                  retry_after=wait)
        return h, probe

    # --- requests ----------------------------------------------------------------------------
    def headers(self, host, extra=None):
        hd = {"User-Agent": USER_AGENT}
        if self.policy(host).referer:
            hd["Referer"] = PROJECT_URL
        if extra:
            hd.update(extra)
        return hd

    def _backoff(self, p, attempt):
        with self._rng_lock:
            return self.rng.uniform(0.0, min(p.max_delay, p.base_delay * 2 ** attempt))

    def get(self, url, *, kind="demand", headers=None, lane=None, max_bytes=None, retry_fault="attempt"):
        """GET url under its host's policy: a Response with status 2xx, or one of the errors above. lane: a name of
        its own (its own rate bucket, breaker and day's count under the host's policy): one kind of request whose
        failures must not shut another out (the status bar's town lookups and the map's search, GitHub #350).
        max_bytes: a body longer than this, on the wire or decoded, raises TooLarge (no more than one byte past it is
        read; a small document from a host we do not control: the switch file).
        retry_fault: when a failure marks the running builds incomplete (revisit.fault). "attempt" (the default):
        every failed attempt, a retry that then succeeds included. "final" (tq457; the IGN WFS lane, whose callers
        check the page they get, roadz.wfs_page): once, when the logical request fails (its last attempt, a cancel
        after a failed attempt); an attempt a later 2xx makes good faults nothing."""
        if retry_fault not in ("attempt", "final"):
            raise ValueError(f"retry_fault {retry_fault!r}: 'attempt' or 'final'")
        if jobtrace.ON:     # (BNGE_JOBTRACE: the same request, timed by host; no path, query or header written)
            return jobtrace.net(self._get_kind, url, kind, headers, lane, max_bytes, retry_fault)
        return self._get_kind(url, kind, headers, lane, max_bytes, retry_fault)

    def _get_kind(self, url, kind, headers, lane, max_bytes, retry_fault="attempt"):
        """get() under its kind: a predownload quiet (its failures mark no build incomplete)."""
        final = retry_fault == "final"
        if kind != "predownload":
            return self._get(url, kind, headers, lane, max_bytes, final=final)
        prev = getattr(_quiet, "on", False)
        _quiet.on = True        # (its failures mark no build incomplete: revisit.fault)
        try:
            return self._get(url, kind, headers, lane, max_bytes, final=final)
        finally:
            _quiet.on = prev

    def head(self, url):
        """Budgeted metadata probe. Return the redirect header to the caller without following it."""
        return self._get(url, "demand", None, None, 0, head=True)

    def _get(self, url, kind, headers, lane, max_bytes=None, head=False, final=False):
        window = _window.get()
        if window is not None:
            window.remaining()
        h, probe = self._admit(url, kind, lane)
        p = h.policy
        if p.max_bytes is not None:
            max_bytes = p.max_bytes if max_bytes is None else min(max_bytes, p.max_bytes)
        attempts = 1 if probe else max(1, p.max_attempts)
        hd = self.headers(h.name, headers)
        gz = p.gzip and not head and not any(k.lower() in ("range", "accept-encoding") for k in hd)
        if gz:
            hd["Accept-Encoding"] = "gzip"
        err = None
        # (BNGE_JOBTRACE, tq449: the FetchErrors of this request's attempts, retried or raised: jobtrace.nf_error)
        nf = jobtrace.nf_begin() if jobtrace.ON else None
        try:
            for attempt in range(attempts):
                if attempt:
                    self._bump(h, "retries")
                    _pause(self.sleep, self._backoff(p, attempt - 1))
                    ok, probe2, wait = h.breaker.allow()   # another worker may have opened it meanwhile
                    if not ok:
                        self._bump(h, "unavailable")
                        raise HostUnavailable(f"{h.name} unavailable for {wait:.0f} s (circuit open)", url,
                                              h.name, retry_after=wait)
                    probe = probe or probe2
                sem = self._acquire(h, url, kind)
                with ExitStack() as permits:
                    permits.callback(sem.release)
                    gate = shared_gate(h.name.split("#", 1)[0], p)
                    slot = self._gate_admit(h, gate, url, kind)
                    permits.callback(SharedGate.release, slot)
                    self._count(h, "requests")
                    t0 = self.clock()
                    netstate.begin(h.name)  # (the loading line's "downloading" part, across the server's processes)
                    body = wire = None        # (wire: as it came, before _gunzip; what the counters count)
                    permits.callback(lambda: netstate.end(len(wire) if wire else 0, h.name))
                    try:
                        _body_cap.n = max_bytes
                        _body_cap.method = "HEAD" if head else "GET"
                        try:
                            if window is not None:
                                window.remaining()
                            to = p.timeout if p.connect_timeout is None else (p.connect_timeout, p.timeout)
                            # (BNGE_JOBTRACE, tq449: this attempt's seconds and status in roadz's WFS record, wfs_get)
                            status, rh, body = (jobtrace.net_try(ioprofiler.request, self.transport, url, hd, to)
                                                if jobtrace.ON else ioprofiler.request(self.transport, url, hd, to))
                        finally:
                            _body_cap.n = None
                            _body_cap.method = "GET"
                        if window is not None:
                            window.remaining()
                        wire = body
                        if max_bytes is not None and len(wire or b"") > max_bytes:
                            raise TooLarge(f"{url}: body past {max_bytes} bytes", url, h.name, status=status)
                        if gz:
                            rh, body = _gunzip(rh, body, GZIP_MAX_BYTES if max_bytes is None else max_bytes)
                    except TooLarge:
                        self._count(h, "errors")
                        raise
                    except _GzipTooLarge as e:
                        self._count(h, "errors")
                        if max_bytes is None:       # (a gzip bomb: a failed attempt, as before)
                            self._failed(h, gate)
                            probe = False
                            err = FetchFailed(f"{url}: {type(e).__name__}: {e}", url, h.name, fault=not final)
                            continue
                        raise TooLarge(f"{url}: {e}", url, h.name, status=status) from None
                    except (http.client.HTTPException, OSError) as e:
                        self._count(h, "errors")
                        self._failed(h, gate)
                        probe = False
                        err = FetchFailed(f"{url}: {type(e).__name__}: {e}", url, h.name, fault=not final)
                        continue
                    elapsed = self.clock() - t0
                    if TEST_MBPS > 0 or TEST_LATENCY_S > 0:       # (testing: a slow connection)
                        want = TEST_LATENCY_S + (len(wire or b"") / (TEST_MBPS * 1e6) if TEST_MBPS > 0 else 0.0)
                        if want > elapsed:
                            _pause(time.sleep, want - elapsed)
                            elapsed = want
                    if wire and len(wire) >= RATE_MIN_BYTES and elapsed > 0:
                        with self._lock:
                            self._rates.append((t0 + elapsed, len(wire) / elapsed / 1e6))
                    if NETLOG:
                        _netlog(url, hd, status, wire)
                if head and status in (301, 302, 303, 307, 308):
                    self._count(h, "s3xx")
                    self._succeeded(h)
                    return Response(status, b"", rh, elapsed)
                res = self._classify(h, url, status, {k.lower(): v for k, v in (rh or {}).items()}, body, elapsed,
                                     len(wire or b""), fault=not final)
                probe = False               # the breaker has its verdict
                if gate is not None:        # (the others hold off too: its Retry-After, its breaker opened here)
                    if isinstance(res, RateLimited) and res.retry_after:
                        self._gate_block(gate, res.retry_after)
                    elif h.breaker.is_open() and h.breaker.open_until > self.clock():
                        self._gate_block(gate, h.breaker.open_until - self.clock())
                if isinstance(res, Response):
                    return res
                if isinstance(res, (NotFound, BadResponse)) or (isinstance(res, RateLimited) and res.retry_after):
                    raise res
                if isinstance(res, FetchFailed) and res.status not in p.retry_statuses:
                    raise res               # 400, 401, 403...: asking again will not help
                err = res
            raise err
        except BaseException as e:
            if nf is not None:              # (the request's own failure: its record's stage "logical", nf_end)
                nf["exc"] = e
            # (final: the logical request's one fault, here at its exit: its own error's, or for an exit that is no
            # FetchError (a cancelled request window) the last failed attempt's, if any; tq457)
            if final:
                _fault_final(e if isinstance(e, FetchError) else err)
            raise
        finally:
            if probe:                       # dropped before the network answered: let the next one probe
                h.breaker.release_probe()
            if jobtrace.ON and nf is not None:
                jobtrace.nf_end(nf)

    def _classify(self, h, url, status, rh, body, elapsed, nbytes=None, fault=True):
        """A Response (success) or the error for this attempt; updates counters and the breaker. nbytes: the bytes on
        the wire (a gzip answer's, before decoding; default len(body)). fault: the error built faulting (revisit.fault);
        False from a get(retry_fault="final") only, whose exit faults once (_fault_final); session() keeps True."""
        p = h.policy
        self._count(h, "bytes", len(body or b"") if nbytes is None else nbytes)
        cls = f"s{status // 100}xx" if 200 <= status < 600 else "errors"
        self._count(h, cls)
        if 200 <= status < 300:
            ctype = rh.get("content-type", "")
            head = (body or b"")[:64].lstrip().lower()
            if p.binary and ("text/html" in ctype or head.startswith((b"<!doctype html", b"<html"))):
                if getattr(_htmlmiss, "on", False):
                    self._count(h, "s404")
                    self._succeeded(h)      # (the host answered, with no file there: html_missing)
                else:
                    self._failed(h)
                return HtmlPage(f"{url}: an HTML page instead of data", url, h.name, status=status, fault=fault)
            if p.slow_ms is not None and elapsed * 1000 > p.slow_ms:
                self._failed(h)
            else:
                self._succeeded(h)
            return Response(status, body, rh, elapsed)
        if status == 304:                   # "not modified": the answer to a request with If-None-Match (addons.py's
            self._succeeded(h)              # GitHub pages); only such a request gets one
            return Response(status, body or b"", rh, elapsed)
        if status in (404, 410):
            self._count(h, "s404")
            self._succeeded(h)              # the host answered: it is healthy
            return NotFound(f"{url}: HTTP {status}", url, h.name, status=status, fault=fault)
        ra = parse_retry_after(rh.get("retry-after"), self.wall()) if status in (429, 503) else None
        if status == 429:
            self._count(h, "s429")
        if ra is not None:                  # the host said when: pause it, no retries
            h.bucket.pause(self.clock() + ra)
            h.breaker.trip(ra)
            self._count(h, "trips")
            log.warning("net: %s answered %d, Retry-After %.0f s: paused", h.name, status, ra)
            return RateLimited(f"{url}: HTTP {status}, retry after {ra:.0f} s", url, h.name, retry_after=ra,
                               status=status, fault=fault)
        if 300 <= status < 400 and p.redirect_limited:
            self._failed(h)
            return RateLimited(f"{url}: HTTP {status} redirect (rate limited)", url, h.name, status=status, fault=fault)
        if status == 429:
            self._failed(h)
            return RateLimited(f"{url}: HTTP 429", url, h.name, status=status, fault=fault)
        self._failed(h)
        return FetchFailed(f"{url}: HTTP {status}", url, h.name, status=status, fault=fault)

    def _gate_admit(self, h, gate, url, kind):
        """The shared gate's slot for one attempt (None: no gate, or its files failed: this process's own limits
        alone, the request not refused for a full disk); its wait counted with the others' (waited, wait_ms)."""
        if gate is None:
            return None
        try:
            fd, waited = gate.acquire(kind, h.policy.max_wait, url, h.name)
        except FetchError as e:
            self._bump(h, "deferred" if isinstance(e, Deferred) else "unavailable"
                       if isinstance(e, HostUnavailable) else "limit_fail")
            raise
        except OSError as e:
            log.debug("net: %s's shared gate: %s (this process's limits alone)", h.name, e)
            return None
        ms = int(waited * 1000)
        if kind in ("demand", "urgent") and ms >= WAIT_MS_MIN:
            self._bump(h, "waited")
            self._bump(h, "wait_ms", ms)
        return fd

    @staticmethod
    def _gate_block(gate, seconds):
        try:
            gate.block(seconds)
        except OSError as e:
            log.debug("net: shared gate: %s", e)

    def _failed(self, h, gate=None):
        if h.breaker.failure():
            self._count(h, "trips")
            log.warning("net: %s: circuit open for %.0f s", h.name, h.breaker.open_s)
            if gate is not None:
                self._gate_block(gate, h.breaker.open_s)

    def _succeeded(self, h):
        if h.breaker.success():
            log.info("net: %s: circuit closed", h.name)
            cb = getattr(self, "on_circuit_closed", None)
            if cb is not None:
                try:
                    cb(h.name)
                except Exception:
                    log.exception("on_circuit_closed callback failed")

    @ioprofiler.session_request
    @contextmanager
    def session(self, url, kind="demand", lane=None):
        """For a caller that does its own HTTP (gravity.py's resumable download through urllib, which
        follows SourceForge's mirror redirects): admission, a slot and a token for one request. Inside,
        set `s.status` and `s.nbytes`; an exception counts as a failure (an HTTPError's status and
        Retry-After are honoured) and is re-raised. lane: as get's."""
        h, probe = self._admit(url, kind, lane)
        try:
            sem = self._acquire(h, url, kind)
        except FetchError:
            if probe:
                h.breaker.release_probe()
            raise
        s = _Session(self.headers(h.name))
        self._count(h, "requests")
        t0 = self.clock()
        try:
            yield s
        except BaseException as e:
            code = getattr(e, "code", None)
            if isinstance(code, int):
                hdr = getattr(e, "headers", None) or {}
                self._classify(h, url, code, {k.lower(): v for k, v in dict(hdr).items()}, b"", 0.0)
            elif isinstance(e, (OSError, http.client.HTTPException)):
                self._count(h, "errors")
                self._failed(h)
            elif probe:
                h.breaker.release_probe()
            raise
        else:
            self._classify(h, url, s.status, {}, b"", self.clock() - t0)
            self._count(h, "bytes", max(0, s.nbytes))
        finally:
            sem.release()

    # --- counters, budgets, persistence ------------------------------------------------------
    def _today(self):
        return time.strftime("%Y-%m-%d", time.gmtime(self.wall()))

    def _bump(self, h, what, n=1):
        with self._lock:
            h.day[what] += n
            h.minute[what] += n
            h.total[what] += n
        if _PROC_DIR and what == "requests":
            _proc_writer()

    def _count(self, h, what, n=1):
        self._rollover()
        self._bump(h, what, n)
        if what == "requests" and self.stats_dir is not None and self.clock() - self._flushed >= STATS_FLUSH_S:
            self.flush()

    def _rollover(self):
        """A new UTC day: persist the old one and start the counters (and budgets) again."""
        d = self._today()
        if d == self._date:
            return
        self.flush()
        with self._lock:
            self._date, self._loaded = d, {}
            for h in self._hosts.values():
                h.day = dict.fromkeys(COUNTERS, 0)
                if h.budget.reset():
                    h.bucket.set_rate(h.policy.rate)

    def _stats_path(self, date):
        return os.path.join(self.stats_dir, f"{date}.json")

    def _load_stats(self):
        self._loaded = {}
        if self.stats_dir is None:
            return
        try:
            with open(self._stats_path(self._date)) as f:
                d = json.load(f)
        except (OSError, ValueError):
            return
        if isinstance(d, dict) and isinstance(d.get("hosts"), dict):
            self._loaded = {k: v for k, v in d["hosts"].items() if isinstance(v, dict)}

    def snapshot(self):
        """{host: today's counters, plus budget left and breaker state}."""
        with self._lock:
            hosts = dict(self._hosts)
            out = {name: dict(self._loaded.get(name, {})) for name in self._loaded if name not in hosts}
            for name, h in hosts.items():
                out[name] = dict(h.day)
        for name, h in hosts.items():
            b = h.policy.daily_budget
            out[name]["budget_left"] = None if b is None else max(0, b - out[name]["requests"])
            out[name]["breaker"] = h.breaker.state
        return out

    def flush(self):
        """Write today's counters to <stats_dir>/<date>.json (atomically)."""
        self._flushed = self.clock()
        if self.stats_dir is None:
            return
        try:
            os.makedirs(self.stats_dir, exist_ok=True)
            path = self._stats_path(self._date)
            tmp = f"{path}.{threading.get_ident()}.tmp"
            with open(tmp, "w") as f:
                json.dump({"date": self._date, "hosts": self.snapshot()}, f, indent=1, sort_keys=True)
            os.replace(tmp, path)
        except OSError as e:
            log.warning("net: could not write the request statistics: %s", e)

    def summary(self, reset=False):
        """One line: per host the requests since the last reset (status classes, retries, MB) and
        the open breakers; "" when nothing happened."""
        parts = []
        with self._lock:
            hosts = sorted(self._hosts.values(), key=lambda h: h.name)
            for h in hosts:
                m = h.minute
                if any(m.values()):
                    extra = ", ".join(f"{k} {m[k]}" for k in ("s404", "s429", "s3xx", "s5xx", "errors", "retries",
                                                               "deferred", "unavailable", "trips") if m[k])
                    parts.append(f"{h.name} {m['requests']} req {m['bytes'] / 1e6:.1f} MB"
                                 + (f" ({extra})" if extra else "") + f", today {h.day['requests']}")
                if reset:
                    h.minute = dict.fromkeys(COUNTERS, 0)
        down = self.unavailable_hosts()
        if down:
            parts.append("circuit open: " + ", ".join(down))
        if self.offline_flag:
            parts.append("offline")
        return "; ".join(parts)

    def tick(self):
        """Once a minute (earthd): persist the counters; the summary of the last minute, or ""."""
        self._rollover()
        self.flush()
        return self.summary(reset=True)

    def close(self):
        self.flush()


class _Session:
    def __init__(self, headers):
        self.headers = headers
        self.status = 200
        self.nbytes = 0


_default = None
_default_lock = threading.Lock()


def default_fetcher():
    """The process-wide Fetcher for code that was not handed one (library use, tools)."""
    global _default
    with _default_lock:
        if _default is None:
            _default = Fetcher()
        return _default


def with_policy(policies, host, **changes):
    """A copy of a policy table with one host's policy changed (tests, tools)."""
    out = dict(policies)
    out[host] = replace(out.get(host, DEFAULT_POLICY), **changes)
    return out
