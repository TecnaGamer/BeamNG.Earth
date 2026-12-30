"""Elevation tiles (Terrarium encoding, Web Mercator) with a disk cache.

Primary: Mapterhorn, 512 px WebP tiles. Measured 2026-10-09: z<=12 everywhere
on land, deeper only where national lidar exists (z16 around Lone Pine CA,
z17 in the Swiss Alps); everything else returns 404. Open ocean is 404 even at
z11, and in coastal tiles the sea reads exactly 0.
Fallback: AWS Terrain Tiles, 256 px PNG, z<=15, global, includes bathymetry.

All sampling happens on the Mapterhorn grid (512 px tiles). A fallback tile is
assembled from AWS tiles of the same footprint and resampled to 512 px.

The pinned class12 map identifies global surface-model tiles (G). At z12 those tiles have their buildings and
small tree stands taken out using eight neighbours as context. Tiles with possible national DTM coverage
receive hole filling. Class 0 and releases without a map use z13 probes to choose the treatment of a z12 tile.
At lower zooms, the z12 centre tile determines whether to fill holes. Beyond z12, the deepest available Mapterhorn
ancestor supplies any missing finer tiles.
Dem.ground_filter = False keeps the raw tiles and the usual AWS fallback (tests, comparisons).

Mapterhorn raw tiles and misses live in dem/mapterhorn/<release>/, and decoded tiles in
dem/decoded/v<version>m<generation>/<source fingerprint>/. Zooms 0-12 come from the release's CDN packs when enabled.
Deeper tiles come from checksum-bound regional archives listed in that release's download_urls.json.
The live tile endpoint supplies temporary heights on demand. Its release is unknown, so every use faults
the reading build and its bytes and misses stay in memory. A start whose archive binding is definitively absent, or
whose start place needs an archive with no readable copy (start_endpoint_session, tq205b), is an endpoint session
(revisit.ENDPOINT_ENV, tq187) for its whole run: its reads are complete, every item keyed apart, no mirror written.

Requests go through a netfetch.Fetcher (rate limit, retries, circuit breaker per host). When
Mapterhorn cannot be asked (circuit open, rate limited, failing) the same tile comes from AWS
(failover); if AWS fails too, DemUnavailable. 404s are remembered in the tile column's miss index (missindex.py)
and expire after the host's miss_ttl (Mapterhorn 90 days: it adds lidar areas; AWS never).
"""
from runtimeprofiler import step as profile_step
import contextlib
from functools import lru_cache
import hashlib
import io
import jobtrace
import json
import logging
import math
import missindex
import mtarchive
import os
import sys
import threading
import time
from collections import Counter, OrderedDict
from pathlib import Path
from runtimeprofiler import ThreadPoolExecutor

import numpy as np
from PIL import Image

import cache as cachemod
import demledger
import dsmground
import fast
import dmath
import dnp
import hkdtm as hkdtmmod
import hklidar
import hrdem as hrdemmod
import lidarbc as lidarbcmod
import mtrelease
from mtrelease import COVERAGE_URL, MT_RELEASE, mapterhorn_cache_prefix, pinned_release, release_dir
import netfetch
import o3iground
import polardem
import revisit
import staging
import xproc

log = logging.getLogger("earthd.dem")

TILE = 512                  # sampling grid tile size (Mapterhorn)
MEM_TILES = 512             # decoded tiles kept per process (Dem's default; budget.py: fewer on a small machine)
PROBE_WORKERS = 16          # Dem._ahead(): raw downloads started ahead of the walk down the zooms
URGENT_WORKERS = 16         # Dem.urgent(): its own fetch threads (with the 16 shared: Mapterhorn's 32 at once)
# Decoded tiles mirrored on disk (<cache>/dem/decoded/...: float32 .npy), memory-mapped read-only: every server process
# decoded the same tiles (WebP + Terrarium, ~3 ms a tile here, the z12 ground filter far more) and kept its own copy
# (up to MEM_TILES MB a process, outside Python's traced memory); a mirrored tile is decoded once per machine and its
# pages shared, dropped instead of swapped under memory pressure. At most MIRROR_MB on disk (the oldest go first);
# older than MIRROR_MAX_AGE_S it is made again (Mapterhorn adds lidar areas). DECODED_VERSION: raise it when what a
# tile holds changes (the decoding, the ground filter).
# (3 GB but on a small machine: one 30 km drive needs ~1.1 GB of decoded tiles, so at 1 GB the mirror cut back the
# tiles of the same drive and wrote them again, and none of a previous drive's was left: ~1.2 GB of SSD writes in a
# warm 8 min drive at 150 mph, 2026-11-04. BNGE_DEM_MIRROR_MB sets it.)
def _mirror_mb():
    v = os.environ.get("BNGE_DEM_MIRROR_MB")
    if v:
        return float(v)
    import budget
    return 1024 if budget.small() else 3072


MIRROR_MB = _mirror_mb()
# The mirror's tiles packed (earthfast f32z.rs: ~13 % of the .npy, 120-175 KB a tile; 1.7 ms to pack, 0.7 ms to unpack
# against ~4 ms to decode the WebP and fill its holes), each process's own array instead of shared mapped pages. On by
# default since 2026-11-13: the plain .npy were 1.1-3.1 GB of a cold visit's 4.8-7.9 GB of disk writes, from ~0.15 GB
# of WebP (expo baseline 2026-11-12). BNGE_DEM_MIRROR_ZSTD=0: the .npy (memory-mapped) as before.
MIRROR_ZSTD = os.environ.get("BNGE_DEM_MIRROR_ZSTD", "1") != "0"
# Decoded tiles kept per process with the packed mirror (budget.apply: a desktop's MEM_TILES at most this). Packed, a
# tile in memory is the process's own 1 MB, no longer pages every process shares, and one read back from the mirror
# costs ~0.5 ms (its 115 KB in the system's file cache, shared). A 24 GB machine's desktop size (429) filled in every
# road, block, late and far-tile process: 25 road tiles round the A7 or Berlin each touched 545+ tiles; at 256 the
# extra reads cost no measurable build time and every output stayed byte-identical (CT 115, 2026-11-16).
PACKED_MEM_TILES = 256
if MIRROR_ZSTD:
    fast.require(146, "the packed DEM mirror (f32_pack)")
CLAIM_WAIT_S, CLAIM_POLL_S, CLAIM_STALE_S = 0.5, 0.01, 30.0     # (Dem._load_tile: another process making a tile)
LEDGER_DECODED = 8             # Dem._bound's decoded unbound tiles waiting for _decode (~1 MB each)
MIRROR_PRUNE_S = 120.0  # the mirror pruned at most this often per process (each prune walks it all)
MIRROR_MAX_AGE_S = 30 * 86400
SHORT_RETRY_S = 30.0        # s a stand-in tile (made while a download failed) is kept in memory before it is made again
DECODED_VERSION = 5          # class12 decides which z12 tiles get dsmground
# The mirror's own generation (its folder: decoded/v<DECODED_VERSION>m<MIRROR_GEN>), apart from DECODED_VERSION, which is
# in the format-keyed caches' identity (mapdata.dem_identity: raising it plans every player's cells again). 2
# (2026-11-18): before, a tile upsampled from a stand-in ancestor kept in memory (a Mapterhorn tile that failed, AWS's
# in its place) could be written to the mirror as Mapterhorn's and read back as complete for 30 days; the older folder
# is not read and goes first when the mirror is cut back (oldest written first). The cost: each tile is decoded again
# once when next read (~10 ms CPU against ~0.7 ms to read it back; the 8-place corpus's 12,103 mirrored tiles ~120
# CPU-s, ~15 s a place; a full 3 GB mirror ~20,000 tiles, ~200 CPU-s spread over the visits that read them) and written
# again (~150 KB a tile).
# Generation 3 isolates releases and discards mirrors made with unversioned raw inputs.
MIRROR_GEN = 3
# Base identity of the elevation pipeline in plan and CIP keys. Raise for source or algorithm changes.
ELEVATION_ID = 2
CLASS12_RELEASE = "0.0.13"     # release represented by the bundled map
ENDPOINT_RELEASE = None     # tiles.mapterhorn.com publishes no verifiable release
STANDIN_BYTES = 64 * 1024 * 1024
STANDIN_TTL_S = 600.0
STANDIN_ENTRIES = 4096
_list_warned = set()      # pinned list URLs already warned about (once per process)
MAX_ZOOM = 15               # AWS stops at z15 (the far field's zooms: zoom_for's default cap)
# The near terrain and the road profiles read Mapterhorn's lidar one zoom deeper where it has it (the user, 2026-10-21:
# "the terrain data gets smoothed ... sharper terrain features get lost": z16 is ~0.8 m a pixel at 48 N, z15 ~1.6 m, the
# terrain's lattice 2 m); a z16 tile it lacks is its z15 parent upsampled (AWS has no z16). BNE_DEM_ZOOM=15: as before.
FINE_ZOOM = int(os.environ.get("BNE_DEM_ZOOM", "16"))
GLOBAL_ZOOM = 12            # Mapterhorn is complete on land up to here
HRDEM = os.environ.get("BNE_HRDEM", "1") != "0"
# British Columbia's own lidar (lidarbc.py): opt-in. Its 1 m files have no overviews and are read in full-width rows:
# ~15 MB a square km of near terrain, and a first visit on Vancouver Island took ~60 s longer to its roads (four
# fresh towns, 2026-10-28: all 36 road tiles at 85-88 s against 23-26 s). HRDEM (its overviews) stays on.
LIDARBC = HRDEM and os.environ.get("BNE_LIDARBC", "0") == "1"
# HRDEM read whole for the near terrain (z15 and deeper, 2 m): opt-in too (2026-10-28, four fresh Vancouver Island
# towns: all road tiles at 33-53 s against 20-22 s without, 61-72 MB a place). Its coarse overview still lines the
# far tiles up with the lidar ground (_hrdem_bias: a few MB).
HRDEM_NEAR = HRDEM and os.environ.get("BNE_HRDEM_NEAR", "0") == "1"
HRDEM_FEATHER_M = 60.0      # m over which HRDEM's edge blends into Mapterhorn's heights
HRDEM_FEATHER_MAX_PX = 48
# The distant terrain (z12 / z13: the far field's L2 / L3 rings, 1-4 km out): reading BC's 1 m lidar whole for it would
# cost ~40 MB a tile, but where Mapterhorn has no lidar its forests stand ~5-18 m above the ground (a quarter of the
# LidarBC areas sampled, 2026-10-23: Carmanah +15 m), a step against the lidar of the rings inside. So a sparse grid
# of lidar points (every BIAS_STEP_M along the files' own rows, read through small cache blocks), binned on a
# BIAS_GRID x BIAS_GRID grid
# measures Mapterhorn's offset there, smoothed over BIAS_SMOOTH grid cells, and the tile is shifted by it: Mapterhorn's
# shape at the lidar's level, fading out where the lidar ends.
BIAS_ZOOMS = (12, 13, 14)
# The lidar itself (HRDEM, LidarBC) only from this zoom on: the near terrain (z15: ~1.6 m pixels at 49 N, the
# terrain's 2 m lattice). Read whole, the far rings' z13 / z14 tiles cost ~10 MB each (2026-10-28, Port Alberni: 440 MB
# of lidar for one first visit, against Overture's 84 MB); there HRDEM's coarse overview shifts Mapterhorn instead.
FINE_MIN_ZOOM = 15
HRDEM_BIAS_PX = 64          # the far tile's grid the HRDEM overview is read on ...
HRDEM_BIAS_M = 32.0         # ... from the overview with pixels this size (a 16 km file tile serves a whole region)
BIAS_GRID = 32
BIAS_SMOOTH = 2.0           # grid cells (Gaussian sigma)
BIAS_BLOCK = 16 * 1024
BIAS_STEP_M = 64.0          # m between the lidar rows sampled (a point every half of it along them)
BIAS_COARSE_M = 4.0         # m: the older tiled flights' overviews are good enough for a level
GROUND_MARGIN = 96          # px of the neighbouring z12 tiles the ground filter sees around a tile
RAW12_KEPT = 16             # raw z12 tiles sample_raw12 keeps decoded (1 MB each)
MAX_LAT = 85.0511287798     # Web Mercator limit
MAX_TILES_PER_SAMPLE = 1024
SPARSE_MIN_TILES = 16       # a sample's box of more tiles than this with points in fewer than 1 / SPARSE_RATIO of them
SPARSE_RATIO = 4            # is sampled in groups of SPARSE_GROUP x SPARSE_GROUP tiles (only the tiles near points)
SPARSE_GROUP = 2

MAPTERHORN = dict(name="mapterhorn", ext="webp", size=512,
                  url="https://tiles.mapterhorn.com/{z}/{x}/{y}.webp")
# Mapterhorn's list of its files: the planet to z12, then one file per z6 tile with lidar under it, with the deepest
# zoom it has there. A deeper tile under a z6 tile it does not list (or deeper than that file goes) is a 404 without
# asking: a fresh place's first block asked ~240 such tiles (z16 -> z15 -> z14 -> z13 per tile), on its critical path
# (Belgrade, 2026-10-25).
COVERAGE_ZOOM = 6
COVERAGE_MAX_AGE_S = 7 * 86400.0    # the copy on disk read again from the net after this (it adds areas)
COVERAGE_RETRY_S = 600.0            # a failed read asked again after this (until then: every tile asked, as before)
COVERAGE_RETRY_MAX_S = 86400.0      # a stale list's failed refreshes: asked again after COVERAGE_RETRY_S, doubling to this
_coverage = {"index": None, "at": -1e18, "lock": threading.Lock()}


COVERAGE_DEPTH_MAX = mtarchive.DEPTH_MAX     # a listed depth past this (or under 0) is no zoom: a malformed list


def check_coverage_items(items):
    """ValueError when an item the native coverage parser (earthfast dem_coverage) keys has a zoom or a tile that is
    not a plain integer in range (Codex r205m P2-2): its int() of a max_zoom of 1e999 raised OverflowError past every
    ValueError handler (the CDN -> live fallback, the stale copy kept, the start's own), a float or a numeric string
    was truncated or parsed into the index, an out-of-range tile or depth reached u32 / u8 fields (covermap's
    set_dem_caps). So checked before any conversion: such a list is a malformed read, as any other. The items it keys
    are the parser's own choice, mirrored here: str(name) up to its first ".", split on "-", exactly "6", x, y, and a
    "max_zoom" key (an item without one is left out there, as before). max_zoom: a JSON integer (no bool, no float) in
    0..COVERAGE_DEPTH_MAX; x and y: mtarchive.z6_coord (ASCII digits, 8 at most, under 2 ** COVERAGE_ZOOM), the
    same rule as the archive names a binding may hold (mtarchive.bindings_of). Pure."""
    prefix = str(COVERAGE_ZOOM)
    for item in items:
        parts = str(item.get("name", "")).split(".")[0].split("-")
        if len(parts) != 3 or parts[0] != prefix or "max_zoom" not in item:
            continue
        depth = item["max_zoom"]
        if type(depth) is not int or not 0 <= depth <= COVERAGE_DEPTH_MAX:
            raise ValueError(f"Mapterhorn file list: {parts[0]}-{parts[1][:16]}-{parts[2][:16]}: max_zoom {depth!r:.32} "
                             f"is no zoom")
        for v in parts[1:]:
            if not mtarchive.z6_coord(v):
                raise ValueError(f"Mapterhorn file list: z{prefix} tile {v[:16]!r} out of range")


def coverage_index(doc):
    """{(x, y) of a z6 tile: the deepest zoom Mapterhorn has under it} from its download_urls.json. Raises ValueError
    for a list whose z6 entries the native parser would misread (check_coverage_items). Pure."""
    fast.require(565, "Mapterhorn coverage index")
    items = doc.get("items", ())
    check_coverage_items(items)
    return fast._ef.dem_coverage(items, COVERAGE_ZOOM)


def read_file_list(body, release):
    """(the document, coverage_index of it) of Mapterhorn's file list body for release. Raises ValueError."""
    doc = mtarchive._loads(body)
    if not isinstance(doc, dict) or doc.get("version") != release:
        raise ValueError(f"file list does not identify Mapterhorn release {release}")
    items = doc.get("items")
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError("invalid Mapterhorn archive list")
    idx = coverage_index(doc)
    if not idx:
        raise ValueError("no z6 files listed")
    return doc, idx


def check_release_list(body, release):
    """read_file_list's (document, index) of release's file list body when every client would accept it, for the
    tools that stage or bind a release (tools/mirror_mt_release.py --out, tools/build_mt_bindings.py; Codex r205n:
    staging had checked less than the client, so it could approve a list every client then rejected whole). The
    client's own checks, not a copy: its read cap (mtarchive.LIST_MAX_BYTES, which its reads apply before parsing)
    and read_file_list (the JSON, the version, the items, check_coverage_items on every z6 entry, a nonempty native
    coverage index). Raises ValueError (fast.NativeMissing, a RuntimeError, without the native module)."""
    if len(body) > mtarchive.LIST_MAX_BYTES:
        raise ValueError(f"list of {len(body)} bytes is past the client's cap of {mtarchive.LIST_MAX_BYTES} "
                         "(mtarchive.LIST_MAX_BYTES)")
    return read_file_list(body, release)


# The file list refused for its size (past mtarchive.LIST_MAX_BYTES, Codex r205l P2-1): the first such refusal, so a
# session that ends up with no list says why, once (warn_list_too_large), instead of falling silent
_list_too_large = {}
_list_too_large_lock = threading.Lock()


def _note_list_too_large(what):
    with _list_too_large_lock:
        _list_too_large.setdefault("why", what)


def warn_list_too_large():
    """One warning per process, when the file list was refused for its size (_note_list_too_large) and the caller is
    left without one: the start's choice (start_endpoint_session) and the unbound-place question (unreadable_at)."""
    with _list_too_large_lock:
        why = _list_too_large.get("why")
        if why is None or _list_too_large.get("warned"):
            return
        _list_too_large["warned"] = True
    log.warning("elevation: Mapterhorn's file list for release %s was rejected for its size (%s; the client's cap is "
                "%d bytes): no regional archive can be chosen or read this session, its zoom 13 and deeper heights "
                "come from the tile endpoint where it is asked and builds there stay provisional. A release whose "
                "list exceeds the cap must not be activated (docs/HOSTING.md)", pinned_release(), why,
                mtarchive.LIST_MAX_BYTES)


def fetch_file_list(fetcher, release, stale, read=None):
    """(body, document, index) of release's file list from the project's host, else Mapterhorn's live list (stale: an
    older list in hand, so a failure faults no build). read: read_file_list for the release (Dem._read_coverage). Each
    answer is read to mtarchive.LIST_MAX_BYTES at most: a larger one is a failed read (netfetch.TooLarge)."""
    import imagery
    if read is None:
        def read(body):
            return read_file_list(body, release)
    url = f"{imagery.CDN_BASE}/{mtrelease.LIST_PATH.format(release=release)}"
    try:
        with netfetch.stale_ok():  # A failed CDN read can still be satisfied by the live list.
            body = fetcher.get(url, kind="demand", max_bytes=mtarchive.LIST_MAX_BYTES).body
            doc, idx = read(body)
    except (OSError, ValueError) as e:
        if isinstance(e, netfetch.TooLarge):
            _note_list_too_large(f"{url}: {e}")
        if url not in _list_warned:
            _list_warned.add(url)
            log.warning("dem: pinned Mapterhorn list %s unusable (%s); using the live list", url, e)
        with netfetch.stale_ok(stale is not None):
            try:
                body = fetcher.get(COVERAGE_URL, kind="demand", max_bytes=mtarchive.LIST_MAX_BYTES).body
            except netfetch.TooLarge as e2:
                _note_list_too_large(f"{COVERAGE_URL}: {e2}")
                raise
            doc, idx = read(body)
    return body, doc, idx


def start_read_list(cache_dir, fetcher, offline=False):
    """(items, data, kept) of the pinned release's file list for the start's choice of its session
    (start_endpoint_session), before any Dem exists: items its regional archives (mtarchive.archives_of) or None (not
    to be had), data its exact bytes, kept: an older copy kept because its refresh failed. The copy on disk (bytes
    and age from one open file) while younger than COVERAGE_MAX_AGE_S, as Dem._coverage keeps it; otherwise read again
    (the read Dem's first build would make) and written there; a failed read keeps the older copy (stale-if-error, as
    Dem._coverage). Offline (the unbound-place warning's question): the run's snapshot (mtarchive.START_LIST_ENV),
    else the file on disk at any age; no network. It chooses a mode, it is in no key."""
    release = pinned_release()
    if offline:
        snap = mtarchive.run_snapshot(mtarchive.START_LIST_ENV)
        if snap is not None:
            try:
                return mtarchive.archives_of(read_file_list(snap, release)[0]), snap, False
            except ValueError:
                pass
    path = os.path.join(cache_dir, MAPTERHORN["name"], release_dir(release), mtrelease.LIST_NAME)
    stale = disk = None
    data, age = mtarchive._read_aged(path, mtarchive.LIST_MAX_BYTES)
    if data is None:
        try:
            if os.path.getsize(path) > mtarchive.LIST_MAX_BYTES:
                _note_list_too_large(f"{path} on disk")
        except OSError:
            pass
    if data is not None:
        try:
            doc = read_file_list(data, release)[0]
            if offline or 0.0 <= age < COVERAGE_MAX_AGE_S:
                return mtarchive.archives_of(doc), data, False
            stale, disk = doc, data
        except ValueError:
            pass
    if offline:
        return None, None, False
    try:
        body, doc, _idx = fetch_file_list(fetcher, release, stale)
    except (OSError, ValueError, netfetch.RequestCancelled) as e:
        # (the start's deadline, START_DEADLINE_S, past: one more failure, the older copy kept as for any other;
        # without one it is unknown, the start's own handler: Codex r205i P1-2)
        if stale is None and isinstance(e, netfetch.RequestCancelled):
            raise
        log.info("dem: Mapterhorn's file list not read at the start (%s: %s)%s", type(e).__name__, e,
                 "; the older copy kept" if stale is not None else "")
        return (mtarchive.archives_of(stale), disk, True) if stale is not None else (None, None, False)
    mtarchive._write(path, body)
    return mtarchive.archives_of(doc), body, False


def start_archive_items(cache_dir, fetcher, offline=False):
    """start_read_list's items alone."""
    return start_read_list(cache_dir, fetcher, offline)[0]


# s: one wall budget for the start's metadata reads (start_endpoint_session), well inside launcher.SERVER_START_S
# (120 s) with the rest of the start; a monotonic clock is fine here: it gates the start's mode only, never a plan
START_DEADLINE_S = 20.0


def start_tiles(lat, lon, reach_m=None):
    """The zoom-6 tiles (COVERAGE_ZOOM) under (lat, lon) and those whose square comes within reach_m
    (mtarchive.START_REACH_M) of it: the tile under the point and each of its 8 neighbours whose nearest point is no
    farther (geodesy.haversine_m to the point of the tile's latitude-longitude box nearest in latitude and longitude:
    a great-circle distance on the mean sphere, so the reach is approximate to ~0.5 %, tens of metres at 25 km, not
    the old rounded square's ~2 km). A 25 km reach never passes a neighbour: a zoom-6 tile is 55 km or more on a side
    to MAX_LAT. Deterministic maths (dmath); chooses a session's mode only, in no key and no plan."""
    import geodesy
    reach_m = mtarchive.START_REACH_M if reach_m is None else reach_m
    z = COVERAGE_ZOOM
    n = 1 << z
    x, y = _tile_xy(lat, lon, z)

    def lat_of(yy):
        return math.degrees(dmath.atan(dmath.sinh(math.pi * (1 - 2 * yy / n))))
    out = {(x, y)}
    for j in (-1, 0, 1):
        ty = y + j
        if not 0 <= ty < n:
            continue
        south, north = lat_of(ty + 1), lat_of(ty)
        near_lat = min(north, max(south, lat))
        for i in (-1, 0, 1):
            if i == 0 and j == 0:
                continue
            tx = (x + i) % n
            west = tx * 360.0 / n - 180.0
            # (the tile's longitude span nearest the point, the antimeridian wrapped: its edge or the point's own)
            off = (lon - west + 180.0) % 360.0 - 180.0     # (the point east of the west edge, in (-180, 180])
            near_lon = lon if 0.0 <= off <= 360.0 / n else (west if off < 0.0 else west + 360.0 / n)
            if geodesy.haversine_m(lat, lon, near_lat, near_lon) <= reach_m:
                out.add((tx, ty))
    return out


def start_endpoint_session(cache_dir, fetcher, offline=False, start=None, env=None):
    """(is this start an endpoint session, why (a log line's words) or None): revisit.ENDPOINT_ENV, asked once by
    earthd's start before any worker and any key. cache_dir: Dem's (<cache>/dem). Yes when the project's binding of
    the archives is absent or empty (mtarchive.endpoint_session, tq187: an empty binding binds no archive anywhere, on
    every launch alike), or (tq205b) when an archive the start place needs cannot be read: start (lat, lon),
    startplace.start_point's place, the file list's archives under start_tiles of it, mtarchive.readable by the
    binding and the disk's records. One mode for the whole run: the session's reader, keys and worker processes are
    all made after it and never change (a place reached later, a binding published meanwhile: the next start's).
    Anything unknown (no start place, no file list, no binding to be read now, offline) is no: a pinned session as
    before, so a blip never moves a start's keys. Its reads share one deadline, START_DEADLINE_S (CDN and
    Mapterhorn, binding and list; Codex r205g #3: the launcher waits launcher.SERVER_START_S for the server); a read
    it cuts short is a failed refresh (an older copy kept, on which the choice may rest, endpoint included), and with
    no older copy the answer is unknown, a pinned session, logged.

    One snapshot (Codex r205h P1-1): env (earthd: os.environ, before the workers start) gets
    mtarchive.START_BINDINGS_ENV / START_LIST_ENV, the paths of the exact bytes of the binding and the file list the
    choice read (mtarchive.write_snapshot), which every process of the run then reads for the whole run and never
    refreshes (Archives.bindings, Dem._coverage): no worker can see newer metadata than the choice. A refresh failing
    at the start (the older copy kept) makes that copy the run's, logged once. A snapshot that cannot be written:
    none for that file, and a place's choice that would have rested on it is unknown (a pinned session), the choice
    made without data, as the workers will read it. env None (tests): no snapshot written.

    Each snapshot is published as soon as it is saved (Codex r205i P1-2): the deadline passing while the list is read
    keeps the binding's snapshot in env (the workers read what the start read, the choice unknown: pinned), and a
    refresh the deadline cuts short keeps the older copy on disk as any failed refresh does (stale-if-error: it is the
    run's snapshot then). The snapshot files are this start's own (mtarchive.launch_token in their names; Codex r205j
    P1: never another launch's file, so another start's prune cannot take one it adopted) and the main process keeps
    them alive for the run (mtarchive.keep_snapshots: no start's prune removes them; the cache never evicts them,
    cache.RUN_KEEP)."""
    if env is not None:
        env.pop(mtarchive.START_BINDINGS_ENV, None)
        env.pop(mtarchive.START_LIST_ENV, None)
    snaps = {}
    try:
        with netfetch.request_window(time.monotonic() + START_DEADLINE_S, threading.Event()):
            got = _start_endpoint_session(cache_dir, fetcher, offline, start, env, snaps)
    except netfetch.RequestCancelled:
        log.warning("elevation: the start's metadata (Mapterhorn's archive binding and file list) not read within "
                    "%.0f s: a pinned session (unknown), as for a host down%s", START_DEADLINE_S,
                    "; the run keeps the binding the start read" if snaps else "")
        got = (False, None)
    if env is not None:
        env.update({var: path for var, (path, _data) in snaps.items()})
        mtarchive.keep_snapshots(dict(snaps.values()))
    return got


def _start_endpoint_session(cache_dir, fetcher, offline, start, env, snaps):
    if offline:
        return False, None
    if not mtarchive.ON:
        return True, "Mapterhorn's regional archives switched off"
    bindings, bdata, bkept = mtarchive.start_read_bindings(cache_dir, fetcher)
    if bindings == {}:
        return True, "no binding of Mapterhorn's regional archives"
    if bindings is None:
        return False, None
    kept = ["binding"] if bkept else []
    token = mtarchive.launch_token()    # (this start's own snapshot files, never another launch's: Codex r205j P1)

    def snapshot(var, kind, data):
        if env is None:
            return True
        path = mtarchive.write_snapshot(cache_dir, kind, data, token)
        if path is None:
            log.warning("elevation: the start's %s could not be kept for the run (%s): its workers read it as "
                        "before", kind, mtarchive.START_BINDINGS_ENV if kind == "binding" else mtarchive.START_LIST_ENV)
            return False
        snaps[var] = (path, data)       # (published even if the deadline ends the start next)
        return True
    bound = snapshot(mtarchive.START_BINDINGS_ENV, "binding", bdata)
    if start is None or not ARCHIVES:
        _log_kept(kept)
        return False, None
    items, ldata, lkept = start_read_list(cache_dir, fetcher)
    if items is None:
        _log_kept(kept)
        warn_list_too_large()
        return False, None
    if lkept:
        kept.append("file list")
    listed = snapshot(mtarchive.START_LIST_ENV, "list", ldata)
    _log_kept(kept)
    if not (bound and listed):      # (the choice may rest only on what the workers will read)
        return False, None
    names = mtarchive.unreadable(cache_dir, items, bindings, start_tiles(start[0], start[1]))
    if not names:
        return False, None
    return True, (f"the start place {start[0]:.5f}, {start[1]:.5f} needs Mapterhorn's regional "
                  f"archive{'s' if len(names) > 1 else ''} {', '.join(names)}, not bound to a readable copy")


def _log_kept(kept):
    if kept:
        log.info("elevation: the %s on disk (its refresh failed at the start) is this run's: not read again until the "
                 "next start", " and the ".join(kept))


def unreadable_at(reader, lat, lon):
    """The archives (names) the place (lat, lon) needs that Dem reader's pinned session cannot read: start_tiles of it,
    mtarchive.unreadable by the file list and the binding this process holds, else (not read in this process yet: the
    parent builds nothing itself, Codex tq205b r205c P1) the copies the start left on disk (start_archive_items and
    start_bindings offline: no network). [] while either is not to be had, and in an endpoint session, which has no
    archives. A log line's question only (earthd Server.unbound_place, on a worker thread): it moves no mode and no
    key."""
    arcs = reader.archives
    if arcs is None:
        return []
    items = _coverage.get("archives") if _coverage.get("release") == reader.release else None
    bindings = arcs._bind["doc"]
    if not items:
        items = start_archive_items(reader.cache_dir, None, offline=True)
        if not items:
            warn_list_too_large()
    if bindings is None:
        bindings = mtarchive.start_bindings(reader.cache_dir, None, offline=True)
    if not items or bindings is None:
        return []
    return mtarchive.unreadable(reader.cache_dir, items, bindings, start_tiles(lat, lon))


AWS = dict(name="aws-terrarium", ext="png", size=256,
           url="https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png")
# Raw tiles whose disk write failed (a full disk: OSError 28) kept in memory instead, up to this many bytes per process,
# and their 404s remembered here: the write's error failed the tile (and its far tile), whose next try downloaded the
# same bytes again, every few seconds while the disk stayed full (telemetry 2026-11-11: 862k far tiles failed with
# OSError 28 in 7 days, one line of earthd). MEM_MISSES: 404s kept so at most.
MEM_RAW_BYTES = 96 * 1024 * 1024
MEM_MISSES = 200000
# Mapterhorn's z0-12 from the project's own tile host (cdn.py; the data repo's dem workflow, tools/build_mt_packs.py):
# planet.pmtiles' tiles repacked as they are (the same bytes as tiles.mapterhorn.com: compared tile for tile, 2026-11-11)
# into packs of 8 x 8 (tilepack.py; zooms 0-2 one pack each), so one request is 64 tiles and the Mapterhorn endpoint
# (one maintainer, donations; players asked it 53 M times a day, 2026-11-11) is left the deeper zooms. index.bin: which
# packs exist (tilepack.index_*), the last file of a release written: a pack it does not list is open sea, its 64 tiles
# 404s without a request. Off unless the switch (cdn.json "dem" -> "bngmt") or BNGE_DEM_CDN (a release, or "off")
# names a release; a pack that cannot be had falls back to the endpoint.
MT_CDN_K = 3
MT_CDN_MAX_ZOOM = GLOBAL_ZOOM
MT_CDN_RETRY_S = 600.0              # the index not to be had: the endpoint alone, asked again after this
PACK_WAIT_S = 8.0                   # another process fetching a pack: its tile waited for at most this long
PACK_CLAIM_STALE_S = 30.0           # a pack claim older than this: its process ended mid-fetch
# One download of a raw tile on the machine at a time (_fetch_raw): the server's processes (main, terrain blocks, far
# tiles, road tiles) all start on a fresh place together and each met the same cold tiles, and the probes, the
# prefetch and the loads of one process did not share an in-flight registry either (telemetry 2026-11-15: ~60 M
# Mapterhorn requests a day). A process (or thread) that finds a tile being downloaded waits for it on disk (an
# xproc lock file, <dem>/locks/<src>-<z>-<x>-<y>.lock: dead holders' broken, Windows too) for up to DL_WAIT_S, on to
# DL_LIVE_S while its holder is alive and at it; then downloads it itself. The cache is looked at again once the lock
# is had.
SINGLE_FLIGHT = os.environ.get("BNGE_DEM_SINGLE_FLIGHT", "1") != "0"
# An endpoint with a verified release could also serve saved areas after the archive grace period.
# The live endpoint currently serves only demand reads when pinned sources cannot supply a tile.
ARCHIVES = mtarchive.ON
SPECULATIVE = ("prefetch", "background")
PREDOWNLOAD_ARCHIVE_GRACE_S = 45.0     # (under a saved area's tries of one step: areas.DEFER_TRIES x DEFER_WAIT_S)
PREDOWNLOAD_LANE = "predl"
DL_WAIT_S = 30.0
DL_LIVE_S = 120.0
DL_URGENT_WAIT_S = 10.0             # (the urgent lane's: no live wait)
_MISS = ("no tile",)                # (_fetch_raw's ready(): a 404 another process remembered)
# Callers of the raw reads (_note): the module that asked (frames of these skipped), for the telemetry's DEM detail.
_SKIP_MODULES = frozenset(("dem", "runtimeprofiler", "contextlib", "functools", "threading",
                           "concurrent.futures.thread", "concurrent.futures._base", "pools"))


def cached_coverage():
    """The active release's depth index if already loaded, without waiting for a refresh."""
    snapshot = _coverage.copy()
    return snapshot["index"] if snapshot.get("release") == pinned_release() else None


def __getattr__(name):
    # Startup resolves the CDN switch after importing dem. Read the same pin as new Dem readers.
    if name == "SOURCE_ID":
        return f"mt:{pinned_release()}"
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@lru_cache(maxsize=1)
def _class12_bytes():
    return Path(__file__).with_name("data").joinpath("class12.bin").read_bytes()


@lru_cache(maxsize=1)
def _class12_decoded():
    fast.require(678, "the Mapterhorn z12 source classes")
    return fast._ef.dem_class12(_class12_bytes())


@lru_cache(maxsize=1)
def _class12_sha():
    return hashlib.sha256(_class12_bytes()).hexdigest()


@lru_cache(maxsize=32)
def _source_cache_id(release, packs):
    inputs = (
        "mt-packs" if packs else "mt-endpoint",
        release,                     # immutable pack and checksum-bound archive namespace
        _class12_sha() if release == CLASS12_RELEASE else None,
        GROUND_MARGIN,
        dsmground.WINDOW_M, dsmground.THRESHOLD_M, dsmground.SLOPE_K, dsmground.MAX_CUT_M,
        dsmground.RELIEF_M, dsmground.RELIEF_OPEN_M, dsmground.RELIEF_HILLS_M, dsmground.RELIEF_FLAT_M,
        dsmground.TERRAIN_CUT_M,
    )
    return hashlib.sha256(json.dumps(inputs, separators=(",", ":")).encode()).hexdigest()[:16]


def source_cache_id():
    """Source inputs used by a new Dem, after startup resolves the pack switch."""
    cdn_release = mtrelease.MT_CDN_RELEASE
    return _source_cache_id(cdn_release or MT_RELEASE, cdn_release is not None)


def provenance_id():
    """The heights' provenance, for what is derived from them and kept outside the revisit keys (roadz's lidar datum
    fits, seacarve's lake levels): the elevation's id, its decoded version, the pinned source; in an endpoint session
    "-ep" and that start's token (revisit.endpoint_token: session-local, tq187 review #4)."""
    ep = ""
    if revisit.endpoint_session():
        tok = revisit.endpoint_token()
        ep = "-ep" + (f"-{tok}" if tok else "")
    files = o3iground.tag()         # (open3dEarth's terrain files, BNE_O3I_TERRAIN_DIR; "" without)
    return f"dem{ELEVATION_ID}-{DECODED_VERSION}-{source_cache_id()}{'-' + files if files else ''}{ep}"


def mt_cdn_base(release):
    import imagery as imagerymod
    return f"{imagerymod.CDN_BASE}/dem/mapterhorn/{release}"


def _xkind(kind):
    """A request kind as xproc ranks its lock holders."""
    return kind if kind in xproc.KIND_RANK else "demand"


class Unpinned(netfetch.Deferred):
    """Only an unversioned endpoint could supply a requested persistent tile. A Deferred, so it never faults a build
    (netfetch.FetchError: no revisit.fault for a Deferred); but asking again at once cannot change it (retry_soon:
    areas._step skips the step for this pass instead of waiting on it as on a busy host; GitHub #1627)."""
    retry_soon = False
    area_why = "unpinned (read during play only)"   # (areas.reason: the saved area's note)


class DemUnavailable(IOError):
    """Neither Mapterhorn nor AWS could deliver a tile (network, offline)."""


def zoom_for(lat, pixel_m, max_zoom=MAX_ZOOM):
    """Smallest zoom whose 512 px tile pixels are <= pixel_m at this latitude."""
    c = 40075016.686 * max(dmath.cos(math.radians(min(abs(lat), MAX_LAT))), 1e-6)
    return int(min(max_zoom, max(0, math.ceil(dmath.log2(c / (TILE * pixel_m))))))


def decode_terrarium(data, size):
    """Decode an AWS Terrarium or Mapterhorn tile into float32 elevations."""
    fast.require(565, "DEM tile decode")
    return fast._ef.dem_decode(bytes(data), size, _read_image)


def _measured_files(lat, lon):
    """Per point: measured heights of open3dEarth's terrain files (o3iground.py) there? Not to be had now: no, and
    the reading build is not kept."""
    if not o3iground.active():
        return np.zeros(np.shape(lat), bool)
    try:
        return o3iground.measured_at(lat, lon)
    except (o3iground.Refused, o3iground.Unread):
        revisit.fault(here=True)
        return np.zeros(np.shape(lat), bool)


class ProbeTiles(dict):
    """One build's raw decodes (Dem.sample's decoded). raw: a cached-only read since it was last cleared took a tile as
    the source sent it (Mapterhorn or AWS), without what the terrain's own copy gets (_make_tile: the Canadian and
    Hong Kong lidar, filled holes)."""
    raw = False


def _probe_height(raw, size):
    """Read-only elevation for cached probes. Only exact source bytes can hit."""
    tile = decode_terrarium(raw, size)
    tile.setflags(write=False)
    return tile


def _read_image(data, size):
    """Pillow codec for nonstandard image modes, malformed inputs and resampling."""
    im = Image.open(io.BytesIO(data))
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGB")
    if im.size != (size, size):
        log.warning("unexpected DEM tile size %s (expected %d), resampling", im.size, size)
        im = im.resize((size, size), Image.BILINEAR)
    return np.ascontiguousarray(np.asarray(im))


HOLE_FILL_M = 600.0          # lidar holes up to ~2x this wide filled (a coarse tile's are whole city blocks: a
HOLE_FILL_MAX_PX = 24        # Rotterdam district read 67 % zeros at z9-z11, ~1 % after 24 px; 2026-10-21); wider
                             # zero areas are the sea


def hole_px(z, y):
    """fill_holes' rounds for tile row y at zoom z: HOLE_FILL_M in its pixels, 2 .. HOLE_FILL_MAX_PX."""
    fast.require(565, "DEM hole radius")
    return fast._ef.dem_hole_px(z, y, TILE, HOLE_FILL_M, HOLE_FILL_MAX_PX)


def fill_holes(a, k=HOLE_FILL_MAX_PX):
    """Lidar tile a with its small exact-0 holes filled from their surroundings. National lidar terrain models have
    no ground under buildings, and Mapterhorn writes those cells as 0 (Rotterdam's AHN: 74 % of the zeros in
    Spangen on land, 2026-10-21): a polder at -1.5 m got 0 m pits, and seacarve read them as the sea. Zeros take
    the mean of their non-zero 4-neighbours, k rounds; zero areas wider than that (the sea, which reads exactly
    0) keep 0, the band filled into their edge too. Pure."""
    fast.require(65, "dem.fill_holes")     # (earthfast fill_holes, 2026-10-23: the same values as the numpy rounds)
    return fast._ef.fill_holes(np.ascontiguousarray(a, np.float32), int(k))


def _tile_xy(lat, lon, z):
    """Web-Mercator tile (x, y) holding (lat, lon) at zoom z."""
    fast.require(565, "DEM tile coordinates")
    return fast._ef.dem_xy(lat, lon, z, MAX_LAT)


def _stale(marks):
    """A kept stand-in tile's time to be made again (Dem._lru_short's marks, SHORT_RETRY_S)."""
    return marks is not None and time.monotonic() - marks[2] > SHORT_RETRY_S


def _replay(marks):
    """A kept tile's marks (Dem._load_marked) said again in the reading thread: its builds are short too."""
    if marks:
        if marks[0]:
            revisit.fault(here=True)
        if marks[1]:
            revisit.fault(lidar=True)


class Dem:
    disk = cachemod.NONE    # the server's cache.Cache (last use per file, the size cap); set by earthd
    ground_filter = True    # surface-model areas: buildings out, deeper zooms from that ground (see above)

    # mem_tiles: decoded float32 512² tiles kept in memory (1 MB each; 512 per docs/V1_2_DESIGN.md §4.3).
    # fetcher: the server's netfetch.Fetcher (shared rate limits); None = a Fetcher of its own.
    def __init__(self, cache_dir, fetch_workers=16, mem_tiles=None, fetcher=None):
        self.cache_dir = cache_dir
        self.fetcher = fetcher if fetcher is not None else netfetch.Fetcher()
        self.fetcher.register_chain("dem", (MAPTERHORN["url"], AWS["url"]))
        self.pool = ThreadPoolExecutor(fetch_workers, thread_name_prefix="dem-fetch")
        # The urgent lane (urgent()): the anchor's first block after a teleport needs ~10 tiles and waited ~33 s
        # behind hundreds queued by the far field, the road plans and the ground ahead (2026-10-16; alone 0.9 s).
        self.urgent_pool = ThreadPoolExecutor(URGENT_WORKERS, thread_name_prefix="dem-urgent")
        # raw Mapterhorn downloads started ahead of need (_ahead): a fresh place's tiles walked z16 -> z15 -> z14 ->
        # z13 -> z12 and its 8 neighbours one request at a time, ~1 s each before the CDN has them (2026-10-22)
        self.probe_pool = ThreadPoolExecutor(PROBE_WORKERS, thread_name_prefix="dem-probe")
        self._probing = {}              # (z, x, y) -> Future of its raw download
        self._local = threading.local()
        self.mem_tiles = MEM_TILES if mem_tiles is None else mem_tiles
        self._lru = OrderedDict()       # (z, x, y) -> float32 [TILE, TILE]
        self._plain = OrderedDict()     # (_without_files)
        # Adjacent cliff probes often need the same four Mapterhorn
        # images. Keep at most one footprint per store (4 MiB of floats).
        # Do not put ungraded raw heights into the ordinary terrain LRU.
        self._probe_height = lru_cache(maxsize=min(4, self.mem_tiles))(_probe_height)
        # (z, x, y) -> (faults, lidar rule faults, when made) of a tile in _lru made while something it read failed (a
        # stand-in for a download that failed): whoever reads the kept copy is short of it too (_replay; only its first
        # readers were told: a cell planned later from the kept stand-in counted as complete), and it is made again
        # after SHORT_RETRY_S (kept, it stood in for the session: no read of it was ever complete again)
        self._lru_short = {}
        self._inflight = {}             # (z, x, y) -> Future
        self._lock = threading.Lock()
        # (z, x, y) -> (raw body, decoded tile) of an unbound Mapterhorn read that _bound decoded before binding it (a
        # body that is no image binds nothing: its BadResponse's message instead); _decode takes it back for that same
        # body. At most LEDGER_DECODED.
        self._ledger_decoded = OrderedDict()
        self.stats = Counter()          # updated from fetch threads; read via stats_snapshot()
        # (z, x, y) -> the provider that served the tile ("mapterhorn" / "aws-terrarium"; None: no
        # data, zeros), for the data credits (credits.py). A few bytes per tile ever loaded.
        self.served = {}
        self.hrdem = hrdemmod.Hrdem(os.path.join(cache_dir, "hrdem"), self.fetcher) if HRDEM else None
        self.lidarbc = lidarbcmod.LidarBC(os.path.join(cache_dir, "lidarbc"), self.fetcher) if LIDARBC else None
        self.lidarbc_served = set()     # tile keys with LidarBC heights in them
        self.lidarbc_sparse = (lidarbcmod.LidarBC(os.path.join(cache_dir, "lidarbc-sparse"), self.fetcher,
                                                  block=BIAS_BLOCK) if LIDARBC else None)
        self.hrdem_served = set()       # tile keys with HRDEM heights in them (the data credits)
        # (the LiDAR sheets the road heights read too: <cache>/hklidar)
        self.hkdtm = (hkdtmmod.HkDtm(hklidar.at(os.path.dirname(cache_dir), self.fetcher)) if hkdtmmod.ON
                      else None)
        self.hkdtm_served = set()       # tile keys with Hong Kong's LiDAR heights in them
        self._mem_raw = OrderedDict()   # (src name, z, x, y) -> bytes not written to disk (MEM_RAW_BYTES)
        self._mem_raw_bytes = 0
        self._mem_miss = OrderedDict()  # (src name, z, x, y) -> 404s not written to disk (MEM_MISSES)
        self._standins = OrderedDict()  # memory-only endpoint answers, oldest fetched first
        self._standin_bytes = 0
        self._nowrite_logged = False
        self.cdn_release = mtrelease.MT_CDN_RELEASE   # the packs' release (MT_CDN_*), None: the endpoint alone
        self._cdn_idx = None            # (release, index bytes) once read
        self._cdn_failed_at = -1e18
        self._pack_locks = {}           # pack key -> lock: one fetch of a pack at a time in this process
        # zoom 13 and deeper from Mapterhorn's regional archives (mtarchive.py), the endpoint only when they cannot
        # be read
        self._arch_bad_since = None     # (monotonic: the first archive read since the last one that answered)
        # (none in an endpoint session, revisit.endpoint_session: no archive or mirror is asked for the whole start, so a
        # mirror's 412 never faults a build that the endpoint answered, and a binding published meanwhile never changes
        # a session's source halfway; tq187 review)
        self.archives = (mtarchive.Archives(cache_dir, self.fetcher, self._archive_items)
                         if ARCHIVES and fast.AVAILABLE and fast._ef is not None
                         and getattr(fast._ef, "VERSION", 0) >= mtarchive.NATIVE and not revisit.endpoint_session()
                         else None)
        import multiprocessing
        if SINGLE_FLIGHT and multiprocessing.current_process().name == "MainProcess":
            self._prune_locks()

    def _prune_locks(self):
        """Download locks (_fetch_raw) left by processes that ended mid-download, older than a day: removed (a lock
        is broken when its tile is asked again; one never asked again stayed)."""
        d = os.path.join(self.cache_dir, "locks")
        try:
            names = os.listdir(d)
        except OSError:
            return
        now = time.time()
        for n in names:
            p = os.path.join(d, n)
            try:
                if n.endswith(".lock") and now - os.path.getmtime(p) > 86400:
                    os.remove(p)
            except OSError:
                continue


    def clear_memory(self):
        """Drop the decoded tiles kept in memory (budget.maybe_shed)."""
        with self._lock:
            self._lru.clear()
            self._lru_short.clear()
            self._probe_height.cache_clear()

    def _canada(self, key, a):
        """Tile key's heights a with Canada's lidar terrain (hrdem.py) put in where it has data (z13 and deeper)."""
        z, x, y = key
        if a is None or z < GLOBAL_ZOOM:
            return a
        if z < FINE_MIN_ZOOM:
            return self._bc_bias(key, self._hrdem_bias(key, a))
        return self._canada_fine(key, a)

    def _hrdem_bias(self, key, a):
        """Distant tile key's heights a shifted to HRDEM's ground (read from a coarse overview) where Mapterhorn's sit
        off it: its forests and drawn-out coarse model, at the lidar's level, for a few hundred kB a region."""
        z, x, y = key
        if self.hrdem is None or z not in BIAS_ZOOMS or not hrdemmod.covers(z, x, y):
            return a
        try:
            got = self.hrdem.tile(z, x, y, size=HRDEM_BIAS_PX, min_px=HRDEM_BIAS_M)
        except (netfetch.FetchError, OSError, ValueError) as e:
            self._count("hrdem-bias:error")
            self._partial()
            log.debug("hrdem bias %s: %s", key, e)
            return a
        if got is None:
            return a
        h, ok = got
        lat, lon = hrdemmod.tile_lat_lon(z, x, y, HRDEM_BIAS_PX)
        out = self._shift_to(key, a, lat[ok], lon[ok], h[ok])
        if out is not a:
            self._count("hrdem-bias:tile")
            with self._lock:
                self.hrdem_served.add(key)
        return out

    def _bc_bias(self, key, a):
        """Distant tile key's heights a shifted to BC's lidar ground where Mapterhorn's sit off it (BIAS_* above)."""
        z, x, y = key
        lb = self.lidarbc_sparse
        if lb is None or z not in BIAS_ZOOMS:
            return a
        n = 2 ** z
        lat_of = lambda yy: math.degrees(dmath.atan(dmath.sinh(math.pi * (1 - 2 * yy / n))))     # noqa: E731
        box = (lat_of(y + 1), x / n * 360.0 - 180.0, lat_of(y), (x + 1) / n * 360.0 - 180.0)
        s_, w_, n_, e_ = lb._index()[4]
        if box[0] > n_ or box[2] < s_ or box[1] > e_ or box[3] < w_:
            return a
        try:
            plat, plon, ph = lb.sparse(box, BIAS_STEP_M, coarse_m=BIAS_COARSE_M)
        except (netfetch.FetchError, OSError, ValueError) as e:
            self._count("lidarbc-bias:error")
            self._partial()
            log.debug("lidarbc bias %s: %s", key, e)
            return a
        out = self._shift_to(key, a, plat, plon, ph)
        if out is not a:
            self._count("lidarbc-bias:tile")
        return out

    def _shift_to(self, key, a, plat, plon, ph):
        """Tile key's heights a shifted by the smoothed offset between them and ground points (plat, plon, ph): a
        new array, or a itself where there is too little to go on or the shift is under a quarter metre."""
        fast.require(565, "regional DEM bias field")
        out = fast._ef.dem_bias(key, a, plat, plon, np.asarray(ph, np.float64), BIAS_GRID, BIAS_SMOOTH)
        return a if out is None else out

    def _canada_fine(self, key, a):
        z, x, y = key
        h = ok = None
        used = []
        near_hrdem = self.hrdem if getattr(self, "hrdem_near", HRDEM_NEAR) else None
        for name, src in (("lidarbc", self.lidarbc), ("hrdem", near_hrdem)):
            if src is None or (ok is not None and ok.all()):
                continue
            if name == "lidarbc" and not src.covers(z, x, y):
                continue
            if name == "hrdem" and not hrdemmod.covers(z, x, y):
                continue
            try:
                got = src.tile(z, x, y)
            except (netfetch.FetchError, OSError, ValueError) as e:
                self._count(name + ":error")
                self._partial()                 # (not mirrored: asked again next time)
                log.debug("%s %s: %s", name, key, e)
                continue
            if got is None:
                continue
            gh, gok = got
            if h is None:
                h, ok = gh.copy(), gok.copy()
            else:
                fill = gok & ~ok
                h[fill] = gh[fill]
                ok |= fill
            used.append(name)
        out = a if h is None else self._blend(key, a, h, ok)
        if out is a:
            return a
        for name in used:
            self._count(name + ":tile")
        with self._lock:
            for name in used:
                (self.lidarbc_served if name == "lidarbc" else self.hrdem_served).add(key)
        return out

    def _hongkong(self, key, a):
        """Tile key's heights a with Hong Kong's lidar terrain (hkdtm.py) put in where this run reads its sheets (the
        near terrain). Where it goes without one it has, the tile is not mirrored and nothing built on it kept."""
        if a is None or self.hkdtm is None or not hkdtmmod.covers(*key):
            return a
        h, ok, short = self.hkdtm.tile(*key)
        if short:
            self._count("hkdtm:short")
            self._partial()
            revisit.fault()
        out = self._blend(key, a, h, ok)
        if out is not a:
            self._count("hkdtm:tile")
            with self._lock:
                self.hkdtm_served.add(key)
        return out

    def _instructions(self, key, a):
        """Tile key's heights a with open3dEarth's terrain files' (o3iground.py, BNE_O3I_TERRAIN_DIR) put in where they
        have some. Files not to be had now: a, not mirrored, and nothing built on it kept."""
        if a is None or not o3iground.active():
            return a
        try:
            out = o3iground.put_in(key, a)
        except o3iground.Unread as e:
            self._count("o3i:error")
            self._partial()
            revisit.fault()
            log.debug("terrain files %s: %s", key, e)
            return a
        except o3iground.Refused as e:          # (the same every time)
            self._count("o3i:refused")
            log.warning("terrain files: tile %s keeps the usual heights: %s", key, e)
            return a
        if out is not a:
            self._count("o3i:tile")
        return out

    def _blend(self, key, a, h, ok):
        """Tile key's heights a with lidar heights h put in where ok, their edges feathered into a over
        HRDEM_FEATHER_M (a new array; a itself where there are none off its sea)."""
        fast.require(565, "regional DEM blending")
        out = fast._ef.dem_blend(key, a, h, ok, HRDEM_FEATHER_M, HRDEM_FEATHER_MAX_PX)
        return a if out is None else out

    def polar(self):
        """The polar caps' DEM (made on first use)."""
        p = getattr(self, "_polar", None)
        if p is None:
            with self._lock:
                p = getattr(self, "_polar", None)
                if p is None:
                    p = self._polar = polardem.PolarDem(self.cache_dir, self.fetcher)
        return p

    def _count(self, what):
        with self._lock:
            self.stats[what] += 1

    def stats_snapshot(self):
        with self._lock:
            return dict(self.stats)

    # --- raw tiles -------------------------------------------------------
    @property
    def release(self):
        return self.cdn_release or MT_RELEASE

    @property
    def _class12(self):
        return _class12_decoded() if self.release == CLASS12_RELEASE else None

    def _src_dir(self, src):
        root = os.path.join(self.cache_dir, src["name"])
        return os.path.join(root, release_dir(self.release)) if src is MAPTERHORN else root

    def _path(self, src, z, x, y):
        return os.path.join(self._src_dir(src), str(z), str(x), f"{y}.{src['ext']}")

    def _miss(self, src, z, x, y):
        return os.path.join(self._src_dir(src), str(z), str(x), f"{y}.404")

    def _mkey(self, src, z, x, y):
        source = f"{src['name']}-{release_dir(self.release)}" if src is MAPTERHORN else src["name"]
        return source, z, x, y

    def _raw_lock(self, mk):
        return os.path.join(self.cache_dir, "locks", "-".join(map(str, mk)) + ".lock")

    def _read_coverage(self, body):
        return read_file_list(body, self.release)

    def _fetch_coverage(self, stale):
        return fetch_file_list(self.fetcher, self.release, stale, self._read_coverage)

    def _coverage(self, field="index"):
        """coverage_index of Mapterhorn's file list (the copy on disk, read again from the net when old), or None when
        it cannot be had: every tile is asked then. One per process. An old list's refresh failing keeps the old list
        (stale-if-error): that failure faults no build (netfetch.stale_ok), is logged once, and is asked again after
        COVERAGE_RETRY_S, doubling per failure in a row up to COVERAGE_RETRY_MAX_S (netfetch.Backoff)."""
        c = _coverage
        now = time.time()
        # Read the release and its fields together even if another reader switches pins.
        snapshot = c.copy()
        if (snapshot.get("release") == self.release and snapshot["index"] is not None
                and (snapshot.get("frozen") or now - snapshot["at"] < COVERAGE_MAX_AGE_S)):
            return snapshot.get(field)

        with c["lock"]:
            if c.get("release") != self.release:
                c.update(release=self.release, index=None, archives=None, doc=None, at=-1e18, failed=False, backoff=None,
                         frozen=False)
            if c["index"] is not None and (c.get("frozen") or now - c["at"] < COVERAGE_MAX_AGE_S):
                return c.get(field)
            # (the run's snapshot, mtarchive.START_LIST_ENV: the list the start's choice read, for the whole run, never
            # read again; Codex r205h P1-1. Another release's reader reads its own list as before)
            snap = mtarchive.run_snapshot(mtarchive.START_LIST_ENV)
            if snap is not None:
                try:
                    doc, idx = self._read_coverage(snap)
                    c.update(index=idx, at=now, failed=False, doc=doc, archives=mtarchive.archives_of(doc), frozen=True)
                    return c.get(field)
                except ValueError:
                    pass
            if c["index"] is None and now - c["at"] < COVERAGE_RETRY_S and c.get("failed"):
                return None
            path = os.path.join(self._src_dir(MAPTERHORN), mtrelease.LIST_NAME)
            stale = None        # (an older list on disk: kept when the refresh below fails, so plans don't change
            try:                # with whether one download worked: offline, a host down, a frozen test cache)
                age = now - os.path.getmtime(path)
                doc, idx = self._read_coverage(mtarchive._read_capped(path, mtarchive.LIST_MAX_BYTES))
                if age < COVERAGE_MAX_AGE_S:
                    c.update(index=idx, at=now - age, failed=False, doc=doc, archives=mtarchive.archives_of(doc))
                    return c.get(field)
                stale = doc
            except (OSError, ValueError):
                pass
            if stale is None and c["index"] is not None:
                stale = c.get("doc")      # (the list this process read before, its file gone meanwhile)
            backoff = c.get("backoff")
            if backoff is None:
                backoff = c["backoff"] = netfetch.Backoff(COVERAGE_RETRY_S, COVERAGE_RETRY_MAX_S)
            try:
                body, doc, idx = self._fetch_coverage(stale)
                archives = mtarchive.archives_of(doc)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
                with open(tmp, "wb") as f:
                    f.write(body)
                os.replace(tmp, path)
                c.update(index=idx, at=now, failed=False, doc=doc, archives=archives)
                backoff.ok()
            except Exception as e:      # (offline, a host down, another format): the older list if there is one,
                idx = coverage_index(stale) if stale is not None else None      # else ask every tile
                if idx:     # (retried after the backoff, not the full max age)
                    netfetch.refresh_failed(log, backoff, now, "dem: Mapterhorn's file list", e)
                    c.update(index=idx, at=backoff.until - COVERAGE_MAX_AGE_S, failed=False,
                             archives=mtarchive.archives_of(stale), doc=stale)
                else:
                    log.debug("dem: Mapterhorn coverage: %s: %s", type(e).__name__, e)
                    c.update(index=None, archives=None, doc=None, at=now, failed=True)
            return c.get(field)

    def coarse_at(self, lat, lon):
        """Is the elevation at (lat, lon) only the coarse global model (Mapterhorn's file list has nothing deeper than
        GLOBAL_ZOOM under its z6 tile: no lidar, ~30 m Copernicus and the like)? False when unknown (no list yet) or
        where the opt-in Canadian lidar reads. grading.ease_coarse (GitHub #414). True over Hong Kong's DTM (hkdtm.py)
        too: the grading's lidar-terrain underpass rules dug Sha Tin's roads 4-6 m under its unmeasured viaducts there
        (ground roads p90 4.8 m off the DTM, 0.2 m with the coarse rules)."""
        if _measured_files(lat, lon).any():
            return False
        idx = self._coverage()
        if idx is None:
            revisit.fault(here=True)   # grading used the unknown-depth default
            return False
        if idx.get(_tile_xy(lat, lon, COVERAGE_ZOOM), GLOBAL_ZOOM) > GLOBAL_ZOOM:
            return False
        if (self.lidarbc is not None or HRDEM_NEAR) and hrdemmod.in_bounds(GLOBAL_ZOOM, *_tile_xy(lat, lon, GLOBAL_ZOOM)):
            return False
        return True

    def _archive_items(self):
        """The file list's regional archives (mtarchive.archives_of), or None while there is no list."""
        return self._coverage("archives")

    def _listed(self, z, x, y):
        """False when Mapterhorn's file list says it has no tile (z, x, y) (z > GLOBAL_ZOOM); True otherwise."""
        fast.require(565, "Mapterhorn file depth")
        return fast._ef.dem_listed(self._coverage(), z, x, y, COVERAGE_ZOOM, GLOBAL_ZOOM)

    def _download(self, src, z, x, y, kind="demand"):
        """_download0, and in an endpoint session with a start's token a Mapterhorn answer checked against the
        session's answer ledger (_bound, tq334)."""
        data = self._download0(src, z, x, y, kind)
        if src is not MAPTERHORN:
            return data
        tok = revisit.endpoint_token()
        if tok is None:
            return data
        return self._bound(tok, (z, x, y), data)

    def _bound(self, tok, key, data):
        """data (a raw Mapterhorn body, None: no tile) as the session's answer for key: the first answer any of the
        start's processes bound is the session's. A read that differs from it, or that the ledger could not check
        (no answer in time, ledger full, ledger error), is faulted (_partial: nothing made from it is kept) and data is
        returned as read. An unbound body is decoded before it is bound; the decoded tile waits for _decode. One that
        is no image binds nothing and is faulted, and is returned as read: a probe that asks only whether the tile is
        there (dem_lidar's cached child, dem_deepest) answers as without the ledger, and a reader that decodes it
        meets its BadResponse in _decode, as without the ledger (Codex r1 P2-1)."""
        dg = demledger.digest(data)
        known = demledger.known(tok, key)
        if known is not None:
            if known != dg:
                self._count("dem:ledger_changed")
                self._partial()
            return data
        deadline = time.monotonic() + demledger.BIND_WAIT_S
        st, got, _ = demledger.ask(tok, b"Q", key, demledger.ABSENT, demledger.BIND_WAIT_S)
        if st == demledger.UNBOUND:
            if data is not None:
                try:
                    arr = self._decode(MAPTERHORN, *key, data)
                except netfetch.BadResponse as e:
                    # (its message alone: _decode raises it again for this body, uncounted; the exception's traceback
                    # would hold _decode's frame and the tile's previous entry, a chain of every earlier body: r2 P2-2)
                    arr = str(e)
                with self._lock:
                    self._ledger_decoded[key] = (data, arr)
                    self._ledger_decoded.move_to_end(key)
                    while len(self._ledger_decoded) > LEDGER_DECODED:
                        self._ledger_decoded.popitem(last=False)
                if isinstance(arr, str):
                    self._partial()
                    return data
            st, got, _ = demledger.ask(tok, b"B", key, dg, max(0.0, deadline - time.monotonic()))
        if st == demledger.BOUND:
            demledger.remember(tok, key, got)
            if got != dg:
                self._count("dem:ledger_changed")
                self._partial()
            return data
        self._count({demledger.FULL: "dem:ledger_full", demledger.TIMEOUT: "dem:bind_timeout"}.get(
            st, "dem:ledger_error"))
        self._partial()
        return data

    def _download0(self, src, z, x, y, kind="demand"):
        """Raw tile bytes from disk cache or network; None for a (cached) 404. Raises
        netfetch.FetchError when the host cannot deliver (netfetch.Deferred for a refused prefetch)."""
        if src is MAPTERHORN and z > GLOBAL_ZOOM and not self._listed(z, x, y):
            self._count(src["name"] + ":unlisted")
            self._note(src, z, "unlisted")
            return None
        path = self._path(src, z, x, y)
        miss = self._miss(src, z, x, y)
        data = self.disk.read(path)         # None: not cached (or evicted a moment ago)
        if data is not None:
            self._count(src["name"] + ":disk")
            self._note(src, z, "disk")
            return data
        mk = self._mkey(src, z, x, y)
        if self._mem_raw or self._mem_miss:
            with self._lock:
                data = self._mem_raw.get(mk)
                if data is not None:
                    self._mem_raw.move_to_end(mk)
                elif mk in self._mem_miss:
                    self._note(src, z, "miss")
                    return None
            if data is not None:
                self._count(src["name"] + ":memory")
                self._note(src, z, "memory")
                return data
        url = src["url"].format(z=z, x=x, y=y)
        if self.fetcher.miss_alive(miss, url):
            self._note(src, z, "miss")
            return None
        if src is MAPTERHORN and z <= MT_CDN_MAX_ZOOM and self.cdn_release:
            got = self._download_pack(z, x, y, kind)
            if got is not False:
                self._note(src, z, "cdn")
                return got
        return self._fetch_raw(src, z, x, y, url, path, miss, mk, kind)

    def _fetch_raw(self, src, z, x, y, url, path, miss, mk, kind):
        """Raw tile (z, x, y) from src's host (_download's network part): one download on the machine at a time
        (SINGLE_FLIGHT); bytes, or None for a 404 (remembered)."""
        if (src is MAPTERHORN and ENDPOINT_RELEASE != self.release and kind in SPECULATIVE + ("predownload",)
                and not (self.archives is not None and z >= mtarchive.MIN_ZOOM)):
            # (only the unversioned endpoint could serve it: no lock, no wait)
            raise Unpinned(f"no pinned Mapterhorn tile for {self.release}", url, netfetch.host_of(url))
        # (one folder of their own: not among the tiles, whose folders the map's cache view counts by name)
        lock = self._raw_lock(mk)
        mine = False
        if SINGLE_FLIGHT:
            def ready():
                if os.path.exists(path):
                    got = self.disk.read(path)
                    if got is not None:
                        return got
                return _MISS if self.fetcher.miss_alive(miss, url) else None
            # (the urgent lane's loads, the block under the car: waited for DL_URGENT_WAIT_S at most)
            urgent = self.is_urgent() or threading.current_thread().name.startswith("dem-urgent")
            got, mine = xproc.once(lock, ready, DL_URGENT_WAIT_S if urgent else DL_WAIT_S,
                                   kind=_xkind(kind),
                                   live_s=None if urgent else DL_LIVE_S, patient=True)
            if got is not None:             # (another process's, or another thread's, download)
                self._count(src["name"] + ":waited")
                self._note(src, z, "waited")
                return None if got is _MISS else got
        try:
            if self.archives is not None and src is MAPTERHORN and z >= mtarchive.MIN_ZOOM:
                got = self._from_archives([(z, x, y)], kind).get((z, x, y), False)
                if got is not False:
                    return got
                if ((kind in SPECULATIVE or (kind == "predownload" and ENDPOINT_RELEASE == self.release))
                        and self.archives.region(z, x, y) is not None):
                    # (an archive has it but cannot be read now: the endpoint is the demand's last resort, never a
                    # guess's, and a pre-download's once the archives are out; with no file list at all every tile
                    # is asked as before)
                    if kind != "predownload" or not self._archives_out():
                        self._note(src, z, "deferred")
                        raise netfetch.Deferred(f"mapterhorn {z}/{x}/{y}: the archives cannot be read now", url,
                                                netfetch.host_of(url))
            if src is MAPTERHORN and ENDPOINT_RELEASE != self.release:
                return self._endpoint_standin(mk, url, kind)
            try:
                data = (self.fetcher.get(url, kind=kind, lane=PREDOWNLOAD_LANE) if kind == "predownload"
                        else self.fetcher.get(url, kind=kind)).body
            except netfetch.NotFound:
                self._remember_miss([(mk, miss)])   # (again: its time starts the miss TTL)
                self._count(src["name"] + ":404")
                self._note(src, z, "404")
                return None
            except netfetch.Deferred:
                self._count(src["name"] + ":error")
                self._note(src, z, "deferred")
                raise
            except netfetch.FetchError:
                self._count(src["name"] + ":error")
                self._note(src, z, "error")
                raise
            self._keep(mk, path, data)
            try:
                missindex.clear(miss, self.disk)    # an expired miss: the host has data there now
            except OSError:
                pass
            self._count(src["name"] + ":net")
            self._note(src, z, "net")
            return data
        finally:
            if mine:
                xproc.release(lock)

    def _endpoint_standin(self, mk, url, kind):
        """An unversioned demand answer. Even a cached 404 can affect a ground filter or an ancestor choice."""
        if kind in SPECULATIVE + ("predownload",):
            raise Unpinned(f"no pinned Mapterhorn tile for {self.release}", url, netfetch.host_of(url))
        if revisit.endpoint_session():
            # (tq187: the archives' binding is absent for this whole start, so a retry would read the endpoint again
            # and fault again, forever: the endpoint is this session's complete source, every item keyed apart by the
            # switch (revisit.ENDPOINT_ENV); still never on disk, never mirrored)
            self._local.partial = True
        else:
            self._partial()
        with self._lock:
            entry = self._standins.get(mk)
        if entry is not None and time.monotonic() < entry[0]:
            data = entry[1]
        else:
            try:
                data = self.fetcher.get(url, kind=kind).body
            except netfetch.NotFound:
                data = None
            with self._lock:
                old = self._standins.pop(mk, None)
                if old is not None:
                    self._standin_bytes -= len(old[1] or b"")
                self._standins[mk] = (time.monotonic() + STANDIN_TTL_S, data)
                self._standin_bytes += len(data or b"")
                now = time.monotonic()
                while self._standins:       # (expired entries leave from the front: oldest fetched first)
                    first = next(iter(self._standins))
                    if self._standins[first][0] > now:
                        break
                    self._standin_bytes -= len(self._standins.pop(first)[1] or b"")
                while self._standin_bytes > STANDIN_BYTES or len(self._standins) > STANDIN_ENTRIES:
                    _, (_, evicted) = self._standins.popitem(last=False)
                    self._standin_bytes -= len(evicted or b"")
            self._note(MAPTERHORN, mk[1], "standin" if data is not None else "standin404")
        self._count("mapterhorn:standin")
        netfetch.note_detail("mapterhorn:standin")
        return data

    def _archives_out(self):
        """Are Mapterhorn's regional archives out for a pre-download (it may ask the endpoint): both mirrors' circuits
        open (netfetch), or no archive read has answered for PREDOWNLOAD_ARCHIVE_GRACE_S (since _from_archives last
        had one answer)?"""
        now = time.monotonic()
        with self._lock:
            if self._arch_bad_since is None:
                self._arch_bad_since = now
            since = self._arch_bad_since
        avail = getattr(self.fetcher, "available", None)
        if avail is not None and not any(avail(h) for h in mtarchive.HOSTS):
            return True
        return now - since >= PREDOWNLOAD_ARCHIVE_GRACE_S

    def _from_archives(self, keys, kind):
        """Mapterhorn tiles keys from the regional archives (mtarchive.py), written to the raw cache as the endpoint's
        would be (a tile an archive lacks: its 404 remembered): {key: bytes or None} for those an archive answered;
        the others left out (the endpoint's to ask). Raises netfetch.Deferred (a prefetch refused)."""
        name = MAPTERHORN["name"]
        got = self.archives.fetch(keys, kind)
        if got:
            with self._lock:
                self._arch_bad_since = None
        misses = []
        for (z, x, y), b in got.items():
            mk = self._mkey(MAPTERHORN, z, x, y)
            marker = self._miss(MAPTERHORN, z, x, y)
            if b is None:
                misses.append((mk, marker))
                self._count(name + ":archive404")
                self._note(MAPTERHORN, z, "archive404")
                continue
            self._keep(mk, self._path(MAPTERHORN, z, x, y), b)
            try:
                missindex.clear(marker, self.disk)
            except OSError:
                pass
            self._count(name + ":archive")
            self._note(MAPTERHORN, z, "archive")
        if misses:
            self._remember_miss(misses)
        for k in keys:
            if k not in got:
                self._note(MAPTERHORN, k[0], "archive_err")
        return got

    def _archive_batch(self, keys, kind):
        """Warm the raw cache for keys (Mapterhorn, zoom 13+) from the archives in as few range reads as they allow:
        the keys with neither a decoded nor a raw tile nor a remembered 404, each this process's to fetch (its download
        lock had at once; one another process holds is left to it), and where a z16 tile proves missing the tile its
        heights will come from (the deepest of its z15 / z14 / z13 ancestors there; no request to find it: the
        directories say). A cache warm only: what the loads then make is decided by them as before."""
        if self.archives is None:
            return
        todo = []
        for k in dict.fromkeys(keys):
            z, x, y = k
            if z < mtarchive.MIN_ZOOM or not self._listed(z, x, y):
                continue
            if os.path.exists(self._path(MAPTERHORN, z, x, y)) or os.path.exists(self._mirror_path(k)):
                continue
            if self._mkey(MAPTERHORN, *k) in self._mem_raw or self._known_miss(*k):
                continue
            todo.append(k)
        rounds = 0
        while todo and rounds < 4:
            rounds += 1
            held = []
            for k in todo:
                lock = self._raw_lock(self._mkey(MAPTERHORN, *k))
                if not SINGLE_FLIGHT or xproc.take(lock, _xkind(kind)):
                    held.append((k, lock))
            try:
                got = self._from_archives([k for k, _ in held], kind) if held else {}
            except netfetch.Deferred:
                got = {}
            finally:
                if SINGLE_FLIGHT:
                    for _, lock in held:
                        xproc.release(lock)
            # (a missing tile's heights come from its parent: z16 always, z15 / z14 with the ground filter)
            nxt = []
            for (z, x, y), b in got.items():
                if b is None and z > mtarchive.MIN_ZOOM and (z > MAX_ZOOM or self.ground_filter):
                    p = (z - 1, x >> 1, y >> 1)
                    if (self._listed(*p) and not os.path.exists(self._path(MAPTERHORN, *p))
                            and not os.path.exists(self._mirror_path(p)) and not self._known_miss(*p)):
                        nxt.append(p)
            todo = list(dict.fromkeys(nxt))

    def _caller(self):
        """The module that asked for the tiles this thread reads now (a pool task: the one that queued it)."""
        c = getattr(self._local, "caller", None)
        if c is not None:
            return c
        f = sys._getframe(1)
        while f is not None and f.f_globals.get("__name__") in _SKIP_MODULES:
            f = f.f_back
        name = f.f_globals.get("__name__") if f is not None else None
        return (name or "pool").rsplit(".", 1)[-1][:20]

    def _as(self, caller, fn, *args):
        """fn(*args) with this thread's reads counted as caller's (a pool task queued by caller)."""
        prev = getattr(self._local, "caller", None)
        self._local.caller = caller
        try:
            return fn(*args)
        finally:
            self._local.caller = prev

    def _note(self, src, z, outcome):
        """A raw tile read's telemetry detail (netfetch.note_detail): the source, the caller, the zoom, how it was
        answered. No position."""
        netfetch.note_detail(f"{src['name']}:{self._caller()}:{z}:{outcome}")

    def _keep(self, mk, path, data):
        """Downloaded tile bytes written to the disk cache; when that fails (a full disk, a folder that cannot be
        written) kept in this process's memory instead (MEM_RAW_BYTES, the oldest dropped), so the tile is not failed
        and downloaded again at its next try."""
        tmp = f"{path}.{threading.get_ident()}.tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "wb") as f:
                f.write(data)
            staging.replace_cached(tmp, path)
        except OSError as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            with self._lock:
                old = self._mem_raw.pop(mk, None)
                self._mem_raw_bytes -= len(old) if old is not None else 0
                self._mem_raw[mk] = data
                self._mem_raw_bytes += len(data)
                while self._mem_raw_bytes > MEM_RAW_BYTES and len(self._mem_raw) > 1:
                    self._mem_raw_bytes -= len(self._mem_raw.popitem(last=False)[1])
                first, self._nowrite_logged = not self._nowrite_logged, True
            self._count("dem:nowrite")
            if first:
                log.warning("dem: tiles cannot be written to the cache (%s: %s): kept in memory for this session",
                            type(e).__name__, e)
            return False
        self.disk.wrote(path, len(data))
        return True

    def _remember_miss(self, items):
        """404s [(memory key, marker path)] recorded in their columns' miss indexes (missindex.py); kept in memory
        when that cannot be written."""
        try:
            missindex.record([m for _, m in items], self.disk)
        except OSError:
            with self._lock:
                for mk, _ in items:
                    self._mem_miss[mk] = True
                while len(self._mem_miss) > MEM_MISSES:
                    self._mem_miss.popitem(last=False)
            self._count("dem:nowrite_miss")

    # --- Mapterhorn's z0-12 from the project's tile host (MT_CDN_*) --------------------------------
    def _cdn_index(self):
        """The release's index.bin (bytes: tilepack.index_has), from disk or the tile host once; None when it cannot
        be had (the endpoint alone for MT_CDN_RETRY_S)."""
        rel = self.cdn_release
        got = self._cdn_idx
        if got is not None and got[0] == rel:
            return got[1]
        if time.monotonic() - self._cdn_failed_at < MT_CDN_RETRY_S:
            return None
        import tilepack
        path = os.path.join(self.cache_dir, "bngmt", release_dir(rel), "index.bin")
        data = None
        try:
            with open(path, "rb") as f:
                data = f.read()
            tilepack.index_check(data)
        except (OSError, tilepack.PackError):
            data = None
        if data is None:
            try:
                data = self.fetcher.get(mt_cdn_base(rel) + "/index.bin", kind="demand").body
                tilepack.index_check(data)
            except (netfetch.FetchError, tilepack.PackError) as e:
                log.info("dem: the tile host's Mapterhorn packs (%s): no index (%s: %s): the endpoint meanwhile",
                         rel, type(e).__name__, e)
                self._cdn_failed_at = time.monotonic()
                return None
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, path)
            except OSError:
                pass
        self._cdn_idx = (rel, data)
        return data

    def _download_pack(self, z, x, y, kind):
        """Mapterhorn tile (z, x, y) (z <= MT_CDN_MAX_ZOOM) from its pack on the tile host: the pack fetched once and
        every tile of it written to the cache as Mapterhorn's own (a tile it lacks: a 404 remembered, as the endpoint
        would answer). The bytes, None (no tile there), or False: ask the endpoint (no index, the host failing, a
        damaged pack)."""
        import tilepack
        idx = self._cdn_index()
        if idx is None:
            return False
        k = min(MT_CDN_K, z)
        (pz, px, py), _ = tilepack.pack_of(z, x, y, k)
        name = MAPTERHORN["name"]

        def miss(tz, tx, ty):
            return self._mkey(MAPTERHORN, tz, tx, ty), self._miss(MAPTERHORN, tz, tx, ty)
        if not tilepack.index_has(idx, pz, px, py):     # open sea: none of its tiles exists
            self._remember_miss([miss(*tilepack.tile_at(pz, px, py, k, i)) for i in range(dnp.sq(1 << k))])
            self._count("bngmt:unlisted")
            return None
        with self._lock:
            lock = self._pack_locks.setdefault((pz, px, py), threading.Lock())
        with lock:
            path = self._path(MAPTERHORN, z, x, y)
            data = self.disk.read(path)             # (another tile of the pack fetched it meanwhile)
            if data is not None:
                self._count(name + ":disk")
                return data
            with self._lock:
                mk = self._mkey(MAPTERHORN, z, x, y)
                data = self._mem_raw.get(mk)
                if data is None and mk in self._mem_miss:
                    return None
            if data is not None:
                return data
            # (one process fetches a pack, the others wait for its tiles on disk: a cold place's 25 packs were asked
            # 48 times by the server's processes at once, 2026-11-12)
            claim = os.path.join(self.cache_dir, "bngmt", release_dir(self.cdn_release), "claims", f"{pz}_{px}_{py}")
            if not self._pack_claim(claim):
                got = self._pack_wait(path, miss(z, x, y)[1])
                if got is not False:
                    self._count("bngmt:waited")
                    return got
            try:
                return self._fetch_pack(pz, px, py, k, x, y, kind, miss)
            finally:
                try:
                    os.remove(claim)
                except OSError:
                    pass

    def _pack_claim(self, claim):
        """True: this process fetches the pack (its claim file made, or claims cannot be made here); False: another
        process has fetched it within PACK_CLAIM_STALE_S."""
        for _ in range(2):
            try:
                os.makedirs(os.path.dirname(claim), exist_ok=True)
                os.close(os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return True
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(claim) < PACK_CLAIM_STALE_S:
                        return False
                    os.remove(claim)        # (a process that ended mid-pack)
                except OSError:
                    pass
            except OSError:
                return True
        return True

    def _pack_wait(self, path, marker):
        """The tile another process's pack fetch writes at path: its bytes, None (the pack lacks it: its 404
        recorded), or False when it did not come within PACK_WAIT_S (fetched here then)."""
        end = time.monotonic() + PACK_WAIT_S
        while time.monotonic() < end:
            time.sleep(CLAIM_POLL_S * 2)
            data = self.disk.read(path)
            if data is not None:
                return data
            if missindex.known(marker):
                return None
        return False

    def _fetch_pack(self, pz, px, py, k, x, y, kind, miss):
        import tilepack
        url = f"{mt_cdn_base(self.cdn_release)}/{tilepack.path(pz, px, py)}"
        try:
            body = self.fetcher.get(url, kind=kind).body
            tz_, tpx, tpy, tk, tiles = tilepack.parse(body)
            if (tz_, tpx, tpy, tk) != (pz, px, py, k):
                raise tilepack.PackError(f"pack {tz_}/{tpx}/{tpy} k{tk} where {pz}/{px}/{py} k{k} was asked")
        except netfetch.Deferred:
            raise                                   # (a prefetch refused: the caller waits, as for the endpoint)
        except (netfetch.FetchError, tilepack.PackError) as e:
            self._count("bngmt:fallback")
            log.debug("dem: pack %s: %s: %s: the endpoint", url, type(e).__name__, e)
            return False
        out = None
        misses = []
        for i in range(dnp.sq(1 << k)):
            tz, tx, ty = tilepack.tile_at(pz, px, py, k, i)
            b = tiles.get(i)
            if b is None:
                misses.append(miss(tz, tx, ty))
                continue
            self._keep(self._mkey(MAPTERHORN, tz, tx, ty), self._path(MAPTERHORN, tz, tx, ty), b)
            if (tx, ty) == (x, y):
                out = b
        if misses:
            self._remember_miss(misses)
        self._count("bngmt:net")
        return out

    def _ahead(self, keys):
        """Start the raw Mapterhorn downloads of keys at once (on disk afterwards, or a remembered 404); one request
        per tile however many ask. Returns their futures (result: the bytes or None; errors are left for the caller's
        own _download to meet)."""
        futs = []
        caller = self._caller()
        with self._lock:
            for k in keys:
                f = self._probing.get(k)
                if f is None:
                    f = self._probing[k] = self.probe_pool.submit(self._as, caller, self._probe, k)
                futs.append(f)
        return futs

    def _probe(self, k):
        # (raw cache warming: _download0, no ledger check; the read that uses the tile, the selection loop's or a
        # decode's, goes through _download and is checked then. An ancestor the walk never reads faults nothing:
        # Codex r1 P2-2)
        try:
            return self._download0(MAPTERHORN, *k)
        except netfetch.FetchError:
            return None
        finally:
            with self._lock:
                self._probing.pop(k, None)

    @staticmethod
    def _wait(futs):
        for f in futs:
            try:
                jobtrace.fut_result("f_dem_probe", f) if jobtrace.ON else f.result()
            except Exception:
                pass

    def prefetch(self, keys):
        """Download the Mapterhorn tiles (z, x, y) that are not on disk yet into the disk cache, at netfetch
        "prefetch" priority (only spare tokens of the host: the blocks being built keep theirs), without
        decoding them. Returns (downloaded, deferred): deferred when the host refused one (no spare tokens
        now): the rest waits for the next call. Errors skip the tile (asked again on demand)."""
        got = 0
        keys = list(keys)
        if self.archives is not None:       # (the zoom 13+ tiles first, in as few archive reads as they allow)
            self._archive_batch(keys, "prefetch")
        for z, x, y in keys:
            if os.path.exists(self._path(MAPTERHORN, z, x, y)):
                continue
            try:
                if self._download(MAPTERHORN, z, x, y, kind="prefetch") is not None:
                    got += 1
            except Unpinned:
                continue
            except netfetch.Deferred:
                return got, True
            except netfetch.FetchError:
                continue
        return got, False

    def predownload(self, z, x, y):
        """A saved area's tile (areas.py) at netfetch "predownload" (hosts that allow it, within its share of the daily
        budget), unless has() says it needs nothing: True when fetched now (or a 404 remembered). Raises
        netfetch.FetchError (Deferred, BudgetExceeded, ...) for the caller to wait or skip."""
        if self.has(z, x, y):
            return False
        self._download(MAPTERHORN, z, x, y, kind="predownload")
        return True

    def has(self, z, x, y):
        """True when Mapterhorn tile (z, x, y) needs no download: on disk, a 404 remembered, or not in Mapterhorn's
        file list (_listed; those never land on disk, and routeahead's bar stopped short of its total). For
        routeahead's progress count: no tile fetch (the file list is read once per session)."""
        if os.path.exists(self._path(MAPTERHORN, z, x, y)):
            return True
        if missindex.known(self._miss(MAPTERHORN, z, x, y)):
            return True
        return z > GLOBAL_ZOOM and not self._listed(z, x, y)

    def keys_around(self, lat, lon, radius_m, zoom):
        """The tile keys (z, x, y) of zoom covering radius_m around lat/lon, nearest first; with the ground
        filter also their z12 parents (a z15 tile without lidar is made from z12 ground)."""
        import routeahead
        return routeahead.keys_around(lat, lon, radius_m, zoom, GLOBAL_ZOOM if self.ground_filter else None)

    def _decode(self, src, z, x, y, data):
        """decode_terrarium of a source tile; a body that is no image (empty, or cut short where the
        server sent no length) leaves the disk cache and raises netfetch.BadResponse, so the chain
        fails over now and the tile is asked again later instead of failing every session."""
        entry = None
        if src is MAPTERHORN and self._ledger_decoded:
            with self._lock:
                entry = self._ledger_decoded.get((z, x, y))
                if entry is not None and entry[0] is data:
                    del self._ledger_decoded[(z, x, y)]
                    if not isinstance(entry[1], str):
                        return entry[1]
            if entry is not None and entry[0] is data:      # (_bound's decode of this body failed: counted, cleaned)
                msg, entry = entry[1], None
                raise netfetch.BadResponse(msg) from None
        try:
            return decode_terrarium(data, src["size"])
        except (OSError, ValueError) as e:
            mk = self._mkey(src, z, x, y)
            with self._lock:
                cached = self._standins.get(mk)
                if cached is not None and cached[1] is data:
                    del self._standins[mk]
                    self._standin_bytes -= len(data)
            path = self._path(src, z, x, y)
            # A pinned source may have supplied this tile while a bad endpoint answer was being decoded.
            if self.disk.read(path) == data:
                try:
                    os.remove(path)
                except OSError:
                    pass
                self.disk.forget(path)
            self._count(src["name"] + ":undecodable")
            raise netfetch.BadResponse(f"undecodable {src['name']} tile {z}/{x}/{y}: {e}") from None

    def _aws_tile(self, z, x, y):
        """Fallback for Mapterhorn tile (z, x, y), built from AWS z+1 (max 15)."""
        fast.require(565, "AWS Terrarium mosaic")
        return fast._ef.dem_aws(self, AWS, (z, x, y), MAX_ZOOM, TILE)

    # --- the decoded mirror (MIRROR_MB) ----------------------------------------------------------
    def _mirror_path(self, key):
        z, x, y = key
        hk = "h" if self.hkdtm is not None and hkdtmmod.covers(z, x, y) else ""     # (made with Hong Kong's DTM)
        # (made with the opt-in Canadian lidar, the settings page's Experimental switch: BNE_LIDARBC's own files and
        # its bias, BNE_HRDEM_NEAR's whole HRDEM. Their tiles apart: off, the mirror's tiles as before)
        hk += ("b" if getattr(self, "lidarbc", None) is not None else "") + \
            ("n" if getattr(self, "hrdem_near", HRDEM_NEAR) else "") + \
            (o3iground.tag() if o3iground.meets(key) else "")       # (open3dEarth's terrain files at or near the tile)
        return os.path.join(self.cache_dir, "decoded", f"v{DECODED_VERSION}m{MIRROR_GEN}",
                            _source_cache_id(self.release, self.cdn_release is not None),
                            f"g{int(self.ground_filter)}{hk}", str(z), str(x),
                            f"{y}{'.f32z' if MIRROR_ZSTD else '.npy'}")

    def _mirror_get(self, key, readback=False):
        """A tile from the decoded mirror (a read-only view of its memory map), or None. readback: _mirror_put's
        own read (not counted as a hit: dem:mirror counts the tiles another decode was saved for)."""
        if MIRROR_MB <= 0:
            return None
        path = self._mirror_path(key)
        try:
            if time.time() - os.path.getmtime(path) > MIRROR_MAX_AGE_S:
                return None
            if MIRROR_ZSTD:             # (packed: this process's own array, not a shared mapping)
                with open(path, "rb") as fh:
                    a = fast._ef.f32_unpack(fh.read()).reshape(TILE, TILE)
            else:
                a = np.asarray(np.load(path, mmap_mode="r", allow_pickle=False))
        except (OSError, ValueError, EOFError):
            return None
        if a.shape != (TILE, TILE) or a.dtype != np.float32:
            return None
        if not readback:
            self._count("dem:mirror")
        return a

    def _mirror_put(self, key, a):
        """a written to the mirror and read back from it (shared by the processes), or None when it cannot be."""
        path = self._mirror_path(key)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "wb") as f:
                if MIRROR_ZSTD:
                    f.write(fast._ef.f32_pack(np.ascontiguousarray(a, np.float32).ravel()))
                else:
                    np.save(f, np.ascontiguousarray(a, np.float32), allow_pickle=False)
            staging.replace_cached(tmp, path)
        except OSError as e:
            log.debug("dem mirror %s: %s", path, e)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return None
        self._count("dem:mirror_put")
        with Dem._mirror_lock:
            Dem._mirror_written += TILE * TILE * 4
            # (and at most every MIRROR_PRUNE_S: each prune walks the whole mirror, ~28k folders; a fresh place's
            # DEM reads in a worker triggered it again and again, seconds of a far field's geometry, 2026-10-23)
            now = time.monotonic()
            prune = (Dem._mirror_written >= MIRROR_MB * 1e6 / 8
                     and now - Dem._mirror_pruned >= MIRROR_PRUNE_S)
            if prune:
                Dem._mirror_written, Dem._mirror_pruned = 0, now
        # (only in the server's own process: every worker walked the mirror at its first write, several at once on a
        # first visit, on the server's few CPUs while the world loaded, 2026-10-30; earthd prunes it at its start too)
        import multiprocessing
        if prune and multiprocessing.current_process().name == "MainProcess":
            threading.Thread(target=self._mirror_prune, daemon=True, name="dem-mirror-prune").start()
        if MIRROR_ZSTD:                 # (its own array either way: not read back)
            return np.ascontiguousarray(a, np.float32)
        return self._mirror_get(key, readback=True)

    # (a process's first write prunes: the count of a session's own writes alone never reached the threshold when
    # each run wrote less, and the mirror grew past MIRROR_MB across sessions: 6.3 GB on a Steam Deck, 2026-10-23)
    _mirror_written = MIRROR_MB * 1e6
    _mirror_pruned = -1e9
    _mirror_lock = threading.Lock()

    def _mirror_prune(self):
        """The mirror cut back to 80 % of MIRROR_MB, the least recently written first."""
        fast.require(739, "DEM mirror prune")
        fast.require_abi("DEM_MIRROR_ABI", 1, "DEM mirror prune")
        fast._ef.dem_mirror_prune(self.cache_dir, MIRROR_MB)

    def _partial(self):
        """This load used a stand-in (a failed fetch): its tile is not mirrored, and the builds reading it are short
        (revisit.fault: a source whose failure is no failed download, a lidar sheet that raised OSError, said nothing
        before, and the stand-in went into the LRU unmarked)."""
        self._local.partial = True
        revisit.fault(here=True)

    def _load_tile(self, key):
        """A decoded tile: from the mirror, else made (_make_tile) and, when it is all Mapterhorn's data as it will
        stay (no failover, no fetch failed on the way), written to the mirror. One process makes and writes a tile
        (its claim, _mirror_claim); another one asking meanwhile waits for it at most CLAIM_WAIT_S, then makes it
        without writing: the server's processes decoded and wrote the same tiles side by side, 3083 writes of 1 MB
        for ~1144 tiles in a warm 8 min drive (2026-11-04: the mirror's SSD writes)."""
        # (a tokened endpoint session reads no mirror: a mirrored tile was made from answers the ledger never saw, tq334)
        got = None if revisit.endpoint_token() else self._mirror_get(key)
        if got is not None:
            self.served.setdefault(key, MAPTERHORN["name"])
            return got
        # (an endpoint session writes no mirror: the mirror is keyed by the pinned release alone, and a tile made from
        # an ancestor read off the endpoint carries no mark that would keep it out, revisit.endpoint_session)
        claim = self._mirror_claim(key) if MIRROR_MB > 0 and not revisit.endpoint_session() else False
        if claim is None:               # another process is making it
            end = time.monotonic() + CLAIM_WAIT_S
            while time.monotonic() < end:
                time.sleep(CLAIM_POLL_S)
                got = self._mirror_get(key)
                if got is not None:
                    self._count("dem:mirror_waited")
                    self.served.setdefault(key, MAPTERHORN["name"])
                    return got
            claim = False
        prev = getattr(self._local, "partial", False)
        self._local.partial = False
        partial = True
        try:
            a = self._make_tile(key)
            partial = self._local.partial
            if claim and not partial and a is not None and self.served.get(key) == MAPTERHORN["name"]:
                got = self._mirror_put(key, a)
                if got is not None:
                    return got
            return a
        finally:
            self._local.partial = prev or partial
            if claim:
                try:
                    os.remove(xproc.where(self._mirror_path(key) + ".claim"))
                except OSError:
                    pass

    def _mirror_claim(self, key):
        """True: this process makes key's tile (its claim file made); None: another one is (a claim younger than
        CLAIM_STALE_S); False: no claims here (the folder cannot be written: made and not written, as before)."""
        path = xproc.where(self._mirror_path(key) + ".claim")     # (off a hard disk's cache with the locks)
        for _ in range(2):
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return True
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(path) < CLAIM_STALE_S:
                        return None
                    # (a process that ended mid-tile: its age looked at again and the claim removed under its guard,
                    # as xproc.prune_local removes one, so neither removes a claim the other just made)
                    with xproc._guard(path, 0.0) as g:
                        if (g.ok or g.missing) and time.time() - os.path.getmtime(path) >= CLAIM_STALE_S:
                            os.remove(path)
                except OSError:
                    pass
            except OSError:
                return False
        return None

    def _make_tile(self, key):
        return self._instructions(key, self._usual(key))

    def _usual(self, key):
        return self._hongkong(key, self._canada(key, self._make_tile0(key)))

    def _make_tile0(self, key):
        fast.require(678, "DEM source selection")
        return fast._ef.dem_source(self, sys.modules[__name__], key)

    # --- the ground under the surface model ------------------------------
    def _lidar(self, x, y):
        """Has Mapterhorn deeper tiles (national lidar: a terrain model already) under z12 tile (x, y)? Two of
        its z13 children (diagonal): yes when either is there (404s are remembered). A child already on disk answers
        without a request; otherwise they are asked one after the other, the second only when the first is missing
        (both were downloaded at once before, the second wasted wherever the first was there: the same answer)."""
        fast.require(565, "Mapterhorn lidar probes")
        return fast._ef.dem_lidar(self, sys.modules[__name__], x, y)

    def _archive_lidar(self, kids):
        # (the children the cache knows nothing of answered by the regional archive's directories, no tile read:
        # the endpoint's answer; a 404 remembered for a child it lacks, as the endpoint's would be)
        ask = [k for k in kids if self._listed(*k) and not self._known_miss(*k)]
        try:
            there = self.archives.exists(ask) if ask else {}
        except netfetch.Deferred:
            there = None
        if there is not None and len(there) == len(ask):
            gone = [(self._mkey(MAPTERHORN, *k), self._miss(MAPTERHORN, *k))
                    for k in ask if not there[k]]
            if gone:
                self._remember_miss(gone)
            for k in ask:
                self._note(MAPTERHORN, k[0], "index")
            return any(there.values())
        return None

    def _known_miss(self, z, x, y):
        """Is Mapterhorn tile (z, x, y) a 404 the cache remembers (as _download reads it)?"""
        if self._mkey(MAPTERHORN, z, x, y) in self._mem_miss:
            return True
        return self.fetcher.miss_alive(self._miss(MAPTERHORN, z, x, y),
                                       MAPTERHORN["url"].format(z=z, x=x, y=y))

    def _raw12(self, x, y):
        """A z12 Mapterhorn tile as it is (zeros where there is none: the open sea)."""
        n = 2 ** GLOBAL_ZOOM
        if not 0 <= y < n:
            return None
        x %= n
        try:
            data = self._download(MAPTERHORN, GLOBAL_ZOOM, x, y)
        except netfetch.FetchError:
            self._partial()
            return None
        if data is None:
            return np.zeros((TILE, TILE), np.float32)
        return self._decode(MAPTERHORN, GLOBAL_ZOOM, x, y, data)

    def _ground12(self, x, y, a):
        """z12 tile (x, y) (elevations a) with the surface objects taken out, its neighbours as context."""
        m = GROUND_MARGIN
        n12 = 2 ** GLOBAL_ZOOM
        self._wait(self._ahead([(GLOBAL_ZOOM, (x + dx) % n12, y + dy) for dy in (-1, 0, 1) for dx in (-1, 0, 1)
                                if (dx or dy) and 0 <= y + dy < n12]))
        big = np.empty((TILE + 2 * m, TILE + 2 * m), np.float32)
        big[m:m + TILE, m:m + TILE] = a
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dx == 0 and dy == 0:
                    continue
                nb = self._raw12(x + dx, y + dy)
                r0, r1 = (0, m) if dy < 0 else (m + TILE, 2 * m + TILE) if dy > 0 else (m, m + TILE)
                c0, c1 = (0, m) if dx < 0 else (m + TILE, 2 * m + TILE) if dx > 0 else (m, m + TILE)
                if nb is None:      # beyond the map's top / bottom, or not to be had: the edge repeated
                    rr = np.clip(np.arange(r0, r1) - m, 0, TILE - 1)
                    cc = np.clip(np.arange(c0, c1) - m, 0, TILE - 1)
                    big[r0:r1, c0:c1] = a[np.ix_(rr, cc)]
                else:
                    sr = slice(TILE - m, TILE) if dy < 0 else slice(0, m) if dy > 0 else slice(0, TILE)
                    sc = slice(TILE - m, TILE) if dx < 0 else slice(0, m) if dx > 0 else slice(0, TILE)
                    big[r0:r1, c0:c1] = nb[sr, sc]
        n = 2 ** GLOBAL_ZOOM
        lat = math.degrees(dmath.atan(dmath.sinh(math.pi * (1 - 2 * (y + 0.5) / n))))
        px = 40075016.686 * dmath.cos(math.radians(lat)) / n / TILE
        g = dsmground.ground(big, px)
        self._count("dem:ground12")
        return np.ascontiguousarray(g[m:m + TILE, m:m + TILE])

    def _deepest_lidar(self, z, x, y):
        """The deepest zoom between GLOBAL_ZOOM + 1 and z - 1 at which Mapterhorn has the ancestor of tile (z, x, y)
        (national lidar), else None (404s are remembered, so a miss is asked once per tile)."""
        fast.require(565, "Mapterhorn ancestor probes")
        return fast._ef.dem_deepest(self, MAPTERHORN, netfetch.FetchError, z, x, y, GLOBAL_ZOOM)

    def _from_ground12(self, z, x, y):
        """Tile (z, x, y), z > 12, bilinear from its z12 ancestor's ground (edges held at the ancestor's)."""
        return self._from_ancestor(z, x, y, GLOBAL_ZOOM)

    def _from_ancestor(self, z, x, y, z0):
        """Tile (z, x, y) bilinear from its ancestor at zoom z0 (as loaded: z12's ground; edges held at the ancestor's)."""
        d = z - z0
        ax, ay = x >> d, y >> d
        key = (z0, ax, ay)
        with self._lock:
            anc = self._lru.get(key)
            marks = self._lru_short.get(key)
            if anc is not None and _stale(marks):
                anc = None
        if anc is not None:
            _replay(marks)
            if marks:           # (an ancestor kept short: the tile made from it is a stand-in too, never mirrored)
                self._partial()
        else:
            # (in this thread: a pool worker waiting on the pool could deadlock). It owns no future of the key, so it
            # publishes a complete tile only: a stand-in stays this descendant's (its faults are this reader's, and the
            # descendant is partial: _load_tile), not put in the LRU, where tiles() would hand it out ahead of the
            # owner's healthy load still pending
            anc, marks = self._load_marked(key)
            if marks is None:
                with self._lock:
                    self._lru_put(key, anc, marks)
            else:
                self._partial()     # (the descendant made from it is a stand-in too: never mirrored)
        if o3iground.drawn(key):    # (their heights go into the descendant itself, _instructions: once, not twice at the border)
            anc = self._without_files(key)
        fast.require(565, "DEM ancestor resampling")
        return fast._ef.dem_ancestor(anc, d, x, y)

    def _without_files(self, key):
        """Tile key as it is without open3dEarth's terrain files, the last few kept."""
        with self._lock:
            got = self._plain.get(key)
        if got is None:
            before, self._local.partial = getattr(self._local, "partial", False), False
            try:
                got = self._usual(key)
                short = self._local.partial
            finally:
                self._local.partial = before or self._local.partial
            if not short:
                with self._lock:
                    self._plain[key] = got
                    while len(self._plain) > 4:
                        self._plain.popitem(last=False)
        return got

    @contextlib.contextmanager
    def urgent(self):
        """Tiles this thread asks for meanwhile skip the queue: their own small pool, and a tile already queued (not
        started) is loaded again there instead of waited for."""
        prev = getattr(self._local, "urgent", False)
        self._local.urgent = True
        try:
            yield
        finally:
            self._local.urgent = prev

    def is_urgent(self):
        """Whether this thread is in urgent() (a helper it starts carries the lane over: grading._plan_missing)."""
        return getattr(self._local, "urgent", False)

    def tiles(self, keys, progress=None):
        """Fetch many tiles concurrently (deduplicated across callers)."""
        keys = list(dict.fromkeys(keys))
        if self.archives is not None:
            # (the cold zoom 13+ tiles' raw bytes first, in as few archive range reads as they allow: each load then
            # finds its tile on disk)
            with self._lock:
                cold = [k for k in keys if k[0] >= mtarchive.MIN_ZOOM and k not in self._lru and k not in self._inflight]
            if cold:
                self._archive_batch(cold, "demand")
        out, futs, new, short = {}, {}, [], []
        urgent = getattr(self._local, "urgent", False)
        pool = self.urgent_pool if urgent else self.pool
        caller = self._caller()
        if urgent and len(keys) >= 16 and log.isEnabledFor(logging.DEBUG):
            zs = Counter(k[0] for k in keys)
            log.debug("dem urgent: %d tiles %s", len(keys), dict(zs))
        with self._lock:
            for k in keys:
                if k in self._lru and not _stale(self._lru_short.get(k)):
                    self._lru.move_to_end(k)
                    out[k] = self._lru[k]
                    short.append(self._lru_short.get(k))
                elif k in self._inflight and not (urgent and not self._inflight[k].running()
                                                  and not self._inflight[k].done()):
                    futs[k] = self._inflight[k]
                else:
                    futs[k] = self._inflight[k] = pool.submit(self._as, caller, self._load_marked, k)
                    new.append(k)
        for marks in short:     # (kept copies made short of something: this reader is too)
            _replay(marks)
        # Outside the lock: the callback runs at once if the future is already done.
        for k in new:
            futs[k].add_done_callback(lambda f, k=k: self._finish(k, f))
        done = len(out)
        if progress:
            progress(done, len(keys))
        for k, fut in futs.items():
            out[k] = (jobtrace.fut_result("f_dem", fut) if jobtrace.ON else fut.result())[0]  # (faults: revisit.bind)
            done += 1
            if progress:
                progress(done, len(keys))
        return out

    def _finish(self, key, fut):
        """Move a finished load from _inflight into the LRU (failures are dropped,
        so the next request retries instead of reusing a stale exception)."""
        with self._lock:
            # (the load that owns the key publishes whatever it made; one an urgent reload took the key over from
            # (superseded) publishes only a complete tile: its stand-in, finishing later, went over the newer answer,
            # while its complete tile still replaces a stand-in the urgent one put in, _lru_put never the reverse)
            owner = self._inflight.get(key) is fut
            if owner:
                del self._inflight[key]
            if not fut.cancelled() and fut.exception() is None:
                a, marks = fut.result()
                if owner or marks is None:
                    self._lru_put(key, a, marks)

    def _lru_put(self, key, a, marks):
        """With self._lock held: tile key's heights a into the LRU, with marks (_load_marked's) kept beside it. A
        stand-in (marks) never replaces a complete entry already there (a retry that failed again while another
        thread's load of the same tile succeeded, _from_ancestor's inline load): the complete one stays."""
        if marks is not None and key in self._lru and key not in self._lru_short:
            self._lru.move_to_end(key)
            return
        self._lru[key] = a
        self._lru.move_to_end(key)
        if marks is None:
            self._lru_short.pop(key, None)
        else:
            self._lru_short[key] = marks
        while len(self._lru) > self.mem_tiles:
            self._lru_short.pop(self._lru.popitem(last=False)[0], None)

    def _load_marked(self, key):
        """(_load_tile(key), its marks): (faults, lidar rule faults) when making it read something short (a stand-in
        for a failed download), else None. Its faults reach this thread's builds as they happen (its own scope is
        inside theirs)."""
        with revisit.scope() as made:
            a = self._load_tile(key)
        return a, ((made.n, made.lidar, time.monotonic()) if made.n or made.lidar else None)

    def block_max(self, z, x, y, block):
        """Highest elevation in every block x block pixel square of tile (z, x, y): a (TILE / block)²
        array, row 0 north (the horizon mode's coarse pass, farfield.horizon_grid)."""
        a = self.tiles([(z, x, y)])[(z, x, y)]
        n = TILE // block
        return a.reshape(n, block, n, block).max(axis=(1, 3))

    # --- sampling --------------------------------------------------------
    @profile_step('Elevation sampling')
    def sample(self, lat, lon, zoom, progress=None, *, cached_only=False, decoded=None):
        """Bilinear elevation (m) at arbitrary lat/lon arrays from zoom-level tiles. Points from polardem.FROM_LAT
        (84.9 deg) on (Mapterhorn's heights stop short of 85, Web Mercator at 85.05) come from the Copernicus DEM
        (polardem.py; 0 m on the Arctic Ocean). earthfast.dem_sample does the work (pixel coordinates, the box of
        tiles or its groups, the tiles the bilinear reads: only those are asked, the bilinear on them in place); this
        keeps the tile store and the polar DEM. For consecutive cached-only probes in one build, pass the same
        empty dict as decoded to reuse up to four raw decodes (a ProbeTiles also says when raw heights were read).
        Never share it between builds."""
        if zoom > max(MAX_ZOOM, FINE_ZOOM):
            raise ValueError(f"zoom {zoom} > {max(MAX_ZOOM, FINE_ZOOM)}")
        lat = np.asarray(lat, dtype=np.float64)
        lon = np.asarray(lon, dtype=np.float64)
        if lat.shape == lon.shape:
            shape = lat.shape
            lat, lon = lat.ravel(), lon.ravel()
        else:
            shape = np.broadcast(lat, lon).shape
            lat, lon = np.broadcast_to(lat, shape).ravel(), np.broadcast_to(lon, shape).ravel()
        fast.require(484, "dem_sample")
        if cached_only:
            tiles = lambda keys: self._cached_sample_tiles(keys, decoded)
        else:
            tiles = lambda keys: self._sample_tiles(keys, progress)
        polar = lambda la, lo: self._polar_heights(la, lo, zoom, cached_only=cached_only)
        max_tiles = 9 if cached_only else MAX_TILES_PER_SAMPLE
        return fast._ef.dem_sample(lat, lon, zoom, TILE, polardem.FROM_LAT, max_tiles, SPARSE_MIN_TILES,
                                   SPARSE_RATIO, SPARSE_GROUP, tiles, polar).reshape(shape)

    def _cached_raw(self, source, z, x, y):
        return self.disk.read(self._path(source, z, x, y))

    def _cached_sample_tiles(self, keys, decoded=None):
        """Read only resident, mirrored or raw local tiles. A miss never enters the terrain fetch pool."""
        with self._lock:
            resident = [(self._lru.get(k), self._lru_short.get(k)) for k in keys]
        missing = None
        out = []
        for k, (tile, marks) in zip(keys, resident):
            _replay(marks)
            if tile is None and not revisit.endpoint_token():
                tile = self._mirror_get(k)
            if tile is None:
                try:
                    raw = self._cached_raw(MAPTERHORN, *k)
                    if raw:
                        # Reuse only a successful decode of these exact bytes.
                        # Resident tiles, changes on disk, misses and short
                        # reads still follow the usual lookup on every probe.
                        if decoded is not None:
                            raw = bytes(raw)
                            tile = decoded.get(raw)
                            if tile is None:
                                tile = self._probe_height(raw, MAPTERHORN["size"])
                                if len(decoded) < 4:
                                    decoded[raw] = tile
                        else:
                            tile = decode_terrarium(raw, MAPTERHORN["size"])
                    elif k[0] <= MAX_ZOOM:
                        tile = fast._ef.dem_aws(self, AWS, k, MAX_ZOOM, TILE, True)
                except (OSError, ValueError):
                    pass
                if tile is not None and isinstance(decoded, ProbeTiles):
                    decoded.raw = True
            if tile is None and missing is None:
                missing = np.full((TILE, TILE), np.nan, np.float32)
            out.append(missing if tile is None else np.asarray(tile, np.float32))
        return out

    def _sample_tiles(self, keys, progress):
        """(dem_sample's fetch) the float32 heights of tiles keys (a list of (z, x, y)), in their order."""
        got = self.tiles(keys, progress)
        return [np.asarray(got[k], np.float32) for k in keys]

    def deep_at(self, lat, lon):
        """Per point: has the pinned Mapterhorn release a tile deeper than GLOBAL_ZOOM (national lidar) over it? (Its
        heights then are no ground filter's: grading's road embankments leave it alone.) Asked as the fine tiles are
        made (dem_source, dem_deepest): z16 down to z13 through _download (disk, memory, archive or network; None: not
        in the file list, or a 404), the first tile there answers; the fine sample that read them before leaves no
        request. Never which raw files this disk holds (tq534: the same map gave a 2 m road embankment on a cold cache
        and none on a warm one, under one plan key). A failed probe faults the reading build (its point read as no
        lidar) and is not kept; each clean answer kept per (release, tile) for the process. In an endpoint session
        (revisit.endpoint_session: the live endpoint, no pinned release) no answer is authoritative (a remembered miss
        about to expire says None, the endpoint a moment later bytes: Codex e1): never kept, and the reading build is
        faulted (a short read, as _partial's unpinned stand-in elsewhere), so no line or plan made on it is kept."""
        lat = np.asarray(lat, np.float64).ravel()
        lon = np.asarray(lon, np.float64).ravel()
        out = np.zeros(len(lat), bool)
        unpinned = revisit.endpoint_session()
        if unpinned and len(lat):
            revisit.fault(here=True)
        memo = {} if unpinned else self.__dict__.setdefault("_deep_memo", {})
        rel = self.release
        top = max(MAX_ZOOM, FINE_ZOOM)
        n = 2 ** top
        xs = np.floor((lon + 180.0) / 360.0 * n).astype(np.int64)
        ys = np.floor((1.0 - dnp.arcsinh(dnp.tan(np.radians(np.clip(lat, -MAX_LAT, MAX_LAT)))) / math.pi) / 2.0
                      * n).astype(np.int64)
        for k in sorted(set(zip(xs.tolist(), ys.tolist()))):
            x, y = k[0] % n, k[1]
            for z in range(top, GLOBAL_ZOOM, -1):
                key = (rel, z, x >> (top - z), y >> (top - z))
                got = memo.get(key)
                if got is None:
                    with revisit.scope(local=True) as rd:
                        try:
                            got = self._download(MAPTERHORN, *key[1:]) is not None
                        except netfetch.FetchError:
                            revisit.fault(here=True)        # (read short: the build is not kept)
                            got = False
                    if rd.inputs_complete and not unpinned:
                        if len(memo) > 65536:
                            memo.clear()
                        memo[key] = got
                if got:
                    out |= (xs == k[0]) & (ys == k[1])
                    break
        return out | _measured_files(lat, lon)

    def sample_raw12(self, lat, lon):
        """Bilinear heights (m) of the raw z12 surface model (Mapterhorn's z12 tiles as they are: no ground filter, no
        deeper data) at lat/lon arrays: grading's road embankments (the filter's cut along a road, grading._embank_obs).
        NaN where a tile can't be had. The decoded tiles kept per process (RAW12_KEPT)."""
        lat = np.asarray(lat, dtype=np.float64)
        lon = np.asarray(lon, dtype=np.float64)
        shape = lat.shape
        fast.require(484, "dem_sample")

        def fetch(keys):
            out = []
            for _z, x, y in keys:
                k = (int(x), int(y))
                with self._lock:
                    memo = self.__dict__.setdefault("_raw12_kept", OrderedDict())
                    a = memo.get(k)
                    if a is not None:
                        memo.move_to_end(k)
                if a is None:
                    prev = getattr(self._local, "partial", False)
                    self._local.partial = False
                    try:
                        a = self._raw12(x, y)
                        partial = self._local.partial
                    finally:
                        self._local.partial |= prev
                    a = np.full((TILE, TILE), np.nan, np.float32) if a is None else np.asarray(a, np.float32)
                    if not partial:
                        with self._lock:
                            memo[k] = a
                            while len(memo) > RAW12_KEPT:
                                memo.popitem(last=False)
                out.append(a)
            return out
        return fast._ef.dem_sample(lat.ravel(), lon.ravel(), GLOBAL_ZOOM, TILE, polardem.FROM_LAT, MAX_TILES_PER_SAMPLE,
                                   SPARSE_MIN_TILES, SPARSE_RATIO, SPARSE_GROUP, fetch, lambda la, lo: None).reshape(shape)

    def _polar_heights(self, lat, lon, zoom, *, cached_only=False):
        """(dem_sample's polar) heights at points past polardem.FROM_LAT, None when the polar DEM can't be had."""
        px = 40075016.686 * dmath.cos(math.radians(MAX_LAT)) / (TILE * 2 ** zoom)
        try:
            if cached_only:
                return self.polar().sample(lat, lon, px, cached_only=True)
            out = np.zeros(lat.shape, np.float64)
            out[np.ones(lat.shape, bool)] = self.polar().sample(lat, lon, px)     # (numpy's assignment rules, as before)
            return out
        except (netfetch.FetchError, OSError, ValueError) as e:
            log.warning("polar DEM unavailable (%s): sea level there", e)
            if not cached_only:         # (sea level standing in: not kept; cached-only asks again with fetches. tq440 P)
                revisit.fault(here=True)
            return None
