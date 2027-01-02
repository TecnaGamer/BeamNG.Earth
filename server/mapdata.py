"""The shared map-data pipeline: roads, buildings, water, land use, infrastructure, land cover and
canopy height per global cell, for every content feature to read (docs/ARCHITECTURE.md "Map data";
design: docs/research/2026-10-10-world-data-sources.md).

    md = mapdata.MapData(cache_dir, fetcher)            # the server's netfetch.Fetcher
    cell = md.cell(mapcells.cell_of(lat, lon))          # or md.cell_at(lat, lon)
    roads = cell.layers["roads"]                        # mapgeom.Features
    roads.attrs["class"], roads.rules["surface"], roads.parts(i, roads.en)
    lc = cell.layers["landcover"]                       # maprasters.Raster (WorldCover classes)
    cell.provenance                                     # sources + licences, for the credits

Cells (mapcells.py): Web-Mercator z14 tiles, keyed (z, x, y) independently of the anchor, the
player and the load order. A cell's content is a pure function of (cell key, source release ids,
VERSION): features sorted by their Overture GERS id, rules in their list order, rasters on the
sources' own pixel grids, nothing from timing, threads or fetch order. CellData.digest() hashes
it (the golden-hash tests and the deterministic generators can rely on it). The roads layer as read
(cell()) also has OpenStreetMap's road tags joined, from the run's build of them (versions()
"osmtags"); its file is Overture's alone.

Layers (LAYERS):
  roads, connectors, buildings, water, land_use, infrastructure   Overture (overture.py)
  landcover                                                       ESA WorldCover 10 m (maprasters.py)
  canopy                                                          Meta/WRI CHMv2 1.2 m (maprasters.py)
Vector features carry lon/lat (float64) and `en`, metres in the cell's local ENU frame (the
tangent plane at the cell's centre, geodesy.EnuFrame(lat_c, lon_c, 0)), plus `clipped` (water
and land-use polygons are cut to the cell) and `own`: build it in this cell. A whole feature is
owned by the one cell that contains its bbox centre; a clipped polygon is this cell's piece of it,
owned here (every cell it touches owns its piece). So a generator that builds the owned features
of every cell builds each feature exactly once and every polygon whole.

Network: every request goes through the netfetch.Fetcher (host policies for stac.overturemaps.org,
the Overture S3 bucket and its Azure mirror, WorldCover and the canopy bucket), with the request
kind given to cell() ("demand", "prefetch", "background"). Nothing is fetched twice:

  <cache>/mapdata/v<VERSION>/<source>/<release>/<layer>/<z>/<x>/<y>.npz   one cell's layer
  <cache>/mapdata/raw/<source>/<release>/...                            range blocks of the source
                                                                         files, STAC JSON (immutable,
                                                                         shared by all VERSIONs)

A layer file is written once (atomically) and read back with allow_pickle=False. Writing a new
VERSION (or release) leaves the old directories for the cache cap's LRU to evict.

Not here (documented API for later): building meshes, road ribbons, ground layers, trees, sending
anything to the mod. Generators take CellData and key their choices on feature ids and global
positions (docs/ROADMAP.md "Principle: deterministic generation").

CLI (development):  python3 server/mapdata.py --cell 39.2834,-76.5934 --dump --png out.png
                    python3 server/mapdata.py --latest
"""
import argparse
import errno
import hashlib
import itertools
import jobtrace
import joinwit
import json
import logging
import os
import stat
import sys
import threading
import time
from collections import OrderedDict
from functools import cache
from runtimeprofiler import ThreadPoolExecutor
import contextlib
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import NamedTuple

import numpy as np
import dnp

import geodesy
import gradesep
import mapcells
import mapgeom
import maprasters
import bnwt
import cip
import netfetch
import linz
import osmml
import overture
import pmtiles
import rangeread
import revisit
import revisitpack
import levelways
import roadsmooth
import staging
import xproc

log = logging.getLogger("earthd.mapdata")

# Where the Overture layers that Overture's own vector tiles hold whole (pmtiles.LAYERS: roads, buildings, places...)
# come from: "pmtiles" (the default: a fresh cell is one ~0.1-1 MB range read, ~0.1-0.5 s, instead of DuckDB over its
# parquet row groups, 3-25 s) or "parquet" (as before; also every layer's fallback when the tiles fail). (Off for a
# few hours on 2026-11-11: with the tiles the game froze on cold teleports; the cause was the station boards' PNGs the
# engine cooked while the place loaded, which the tiles' early stations exposed: DDS now, imagery.write_picture_dds.)
MAP_SOURCE = (os.environ.get("BNGE_MAP_SOURCE") or "pmtiles").strip().lower()
LAYER_THREADS = 12             # layers built at once, every cell and caller of the process (mostly waiting on downloads: 4 were a fresh place's first graded block's ~25 s queue, Ipswich 2026-10-30)
OSM_THREADS = 8                 # cells whose OpenStreetMap tags are read at once (alongside their Overture roads)
OSM_FUEL = os.environ.get("BNGE_OSM_FUEL", "1") != "0"     # OpenStreetMap's fuel stations per cell (osmfuel.py; the
                                # user, 2026-10-28: "lets test OSM if it is too laggy we will revert")
OSM_POI_VERSION = 2             # the cells' rows: 2 = fuel and charging stations, with their amenity (EV chargers,
                                # 2026-10-29); a new version is a new folder, and part of versions()
# (cell, layer)s built ahead at once by warm() (a fresh place's first road tile asked for ~70 of them one after another:
# 56 s in Marseille, GitHub #241): half the CPUs, at most 8, and none on 8 or fewer: each is a DuckDB query and a
# decode of its own, and on a Steam Deck (4 cores, 8 threads) the work done ahead kept the CPUs from the road tiles
# (all 36 of a fresh place: 122 s -> 145-181 s over 8 places, 2026-10-25); on a 16-thread PC they came 2-10 s sooner.
_CPUS = os.cpu_count() or 4
WARM_THREADS = min(8, _CPUS // 2) if _CPUS > 8 else 0
BUILDING_MAX_M2 = 2.0e6     # m2: a building footprint larger than this is a mapping error (the largest real ones are
                            # ~1 km2; an OpenStreetMap one of 15.8 km2 roofed a city in Egypt, GitHub #413)
# The deflate level a cell's layer file is written at: np.savez_compressed's (zlib's default, 6) cost ~1.3 CPU-s of a
# cold place's ~300 files (Lawrence KS, 2026-11-11), level 3 half of it for files ~12 % larger (13.6 MB for 12.2). The
# same .npz (np.load reads any level), the same arrays.
STORE_LEVEL = 3
VERSION = 2                     # pipeline version: bump when what a cell's layers contain changes
# per layer, on top of VERSION (a layer's own change without re-fetching the others): roads 2 adds
# the "oneway" rule (Overture access_restrictions by heading)
# roads 3: OpenStreetMap's lanes, width, sidewalk, maxspeed... joined by way id (osmtags.py)
# roads 4: OpenStreetMap's raceways appended (osmtags.raceways, GitHub #143)
# roads 5: a segment from an OSM relation (no way id) takes the tags of the same-named way around it (osmtags.join)
# roads 6: rail segments' rail_flags (is_bridge / is_tunnel) in the "flags" rule (railways.py, mpsteppe's PR #287)
# (osmtags osm_highway, construction/proposed roads left out, GitHub #184: only cells fetched after it; the cached
# ones get it with the next Overture release bump, not a roads 7 here: every player's roads fetched again)
# roads 7: a way without lanes takes the same-named way's (osmtags.join); one-way ends at their own lane (oneway_joins)
# (roads 7 kept for GitHub #683, a segment's own way, not the route relation Overture lists before it,
# overture._SRC_OWN: only cells fetched after it; the cached ones get it with the next Overture release bump, as #184)
# roads 8: a segment's src_record is its OpenStreetMap way, the one covering most of it, also on numbered roads (the
# route's relation came first in its sources: no way id, so none of OpenStreetMap's lanes, width, maxspeed or lane tags);
# the "src_ways" rule holds each way's range on a segment of several (overture.way_sources)
# (and PR #471's validated highway lane counts, current-way geometry evidence; merged before roads 8 was released)
# roads 9: OpenStreetMap's busways appended (osmtags.busway_features). Overture emits none, as with raceways.
# (osmtags.is_outline, a raceway that is a circuit site's outline left out, GitHub #1010: as #184, only cells fetched
# after it; the cached ones with the next Overture release bump)
# roads 10: the layer file is Overture's alone (no OpenStreetMap tags, raceways or busways baked in): the OSM road tags
# are joined when the layer is decoded, from the run's build of the weekly tag shards (MapData._osm_join; R7 of
# ~/bnge-tests/manifestaudit: cells fetched in different weeks carried different lanes / widths / surfaces of one way,
# keyed by the Overture release alone). That build is in versions() ("osmtags"), so in every key made of the joined
# roads (plans, cell facts, road tiles, the decoded roads' cache); the old files, with their own week's tags, are
# fetched again once.
LAYER_VERSIONS = {"roads": 10}
# The decoded layers that carry the stamp of the file they were read from (MapData.layer_stamp_of): what genground's sun
# fits kept on disk are made from (the stamp of the layer read, not of the file now: a layer kept in memory may be older)
STAMPED_LAYERS = ("buildings", "canopy")


def dem_identity():
    """The elevation's identity in MapData.versions() (so in the road plans', cell facts', road tiles' and shared
    decisions' keys; the road revamp's R1, 2026-11-16: plans made on another elevation were found under the same key
    and kept). The identity includes the decoding, road heights and pinned elevation inputs."""
    import dem
    import roadz
    return [int(dem.ELEVATION_ID), int(dem.DECODED_VERSION), int(roadz.VERSION), dem.SOURCE_ID, dem.source_cache_id()]
LANE_CONTEXT_CELLS = 16       # neighbour cells' raw road layers kept for slip-road mouths (lanesections.split's context)
# (LidarBC's measured canopy heights, maprasters.bc_canopy, are opt-in: BNE_BC_CANOPY=1 fills cells built after it;
# no canopy version bump, which would fetch every player's canopy cells again)
                                # (2: clipped polygon pieces `own`ed by their cell, exact cell edges,
                                # the exact no-area test of clipped rings)
# OpenStreetMap's natural features and the depth polygons (natural.py): only built while a BNE_NATURAL_* switch asks
# for them (after the others in ALL_LAYERS: the cover map's layer rows of the others keep their numbers)
NATURAL_LAYERS = ("land", "bathymetry")
VECTOR_LAYERS = ("roads", "connectors", "buildings", "water", "land_use", "infrastructure", "building_parts", "places",
                 "road_routes", "town_areas", "town_points", "hoods") + NATURAL_LAYERS
RASTER_LAYERS = ("landcover", "canopy")
OPTIONAL_LAYERS = ("building_parts", "places", "road_routes", "town_areas", "town_points",
                   "hoods") + NATURAL_LAYERS   # built only when asked for by name (buildings.py,
                                                                    # gasstations.py, dirsigns.py, townentry.py)
LAYERS = tuple(x for x in VECTOR_LAYERS if x not in OPTIONAL_LAYERS) + RASTER_LAYERS
ALL_LAYERS = tuple(x for x in VECTOR_LAYERS if x not in NATURAL_LAYERS) + RASTER_LAYERS + NATURAL_LAYERS
DEFAULT_CACHE = os.path.expanduser("~/.cache/beamng-earth")
# A request that the limiter or a policy refused for a non-demand kind (prefetch() returns False)
DEFERRED = (netfetch.Deferred, netfetch.PolicyDenied, netfetch.BudgetExceeded, netfetch.HostUnavailable,
            netfetch.RateLimited)


# The refusals that pass (the limiter's spare tokens, a rate limit, a daily budget): a pre-download (areas.py) waits and
# asks the same source again; any other failure of a source that has a fallback (its host down or its circuit open, a
# policy that never allows it) goes on to the fallback as live play's loads do. GitHub #1573: a pre-download raised a
# circuit open on Overture's tiles instead of reading the parquet files, so a saved area failed every cell, pass after
# pass, while live play loaded the same cells from the fallback.
PASSING = (netfetch.Deferred, netfetch.RateLimited, netfetch.BudgetExceeded)


def refusal_raises(e, kind):
    """Does a source's failure e end a read of this kind (raised to its caller) instead of going on to the source's
    fallback? Live play (demand, urgent): never. A pre-download: a refusal that passes only (PASSING). A prefetch or a
    background read: any refusal (DEFERRED), the read is not made now."""
    if kind in ("demand", "urgent"):
        return False
    if kind == "predownload":
        return isinstance(e, PASSING)
    return isinstance(e, DEFERRED)


def executor_closed(e):
    """Did a thread pool refuse e's work because it was shut down? At a process's exit concurrent.futures stops every
    pool's workers while the builds still running finish: their next submit fails with this (gate 293, a builder
    process ending with layer builds on its threads). Not a source's failure: an optional source's "go on without it"
    would store the cell without it for good."""
    return isinstance(e, RuntimeError) and str(e).startswith("cannot schedule new futures")


# Provenance per source (sources + licences for the credits overlay; exact wordings in CREDITS.md).
WORLDCOVER = {
    "id": "esa-worldcover", "name": "ESA WorldCover 10 m 2021 v200", "release": maprasters.WORLDCOVER_RELEASE,
    "attribution": "© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) "
                   "processed by ESA WorldCover consortium",
    "licence": "CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)", "url": "https://esa-worldcover.org",
}
CANOPY = {
    "id": "meta-wri-chm", "name": "Meta and WRI High Resolution Canopy Height Maps v2",
    "release": maprasters.CHM_RELEASE,
    "attribution": "Canopy height: Meta and World Resources Institute (WRI), High Resolution Canopy Height Maps",
    "licence": "CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)",
    "url": "https://registry.opendata.aws/dataforgood-fb-forests/",
}
LIDAR_CANOPY = {
    "id": "lidarbc-chm", "name": "LidarBC surface and terrain models (canopy height = DSM - DEM), Meta / WRI elsewhere",
    "release": "lidarbc",
    "attribution": "Canopy height: contains information licensed under the Open Government Licence - British Columbia "
                   "(LidarBC); Meta and World Resources Institute (WRI)",
    "licence": "Open Government Licence - British Columbia; CC BY 4.0", "url": "https://lidar.gov.bc.ca",
}
# Short overlay wordings per provenance id (credits.py can take them when the map data is shown)
CREDIT_LINES = {
    "overture": overture.ATTRIBUTION,
    "esa-worldcover": "© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) "
                      "processed by ESA WorldCover consortium",
    "meta-wri-chm": "Canopy height: Meta & WRI",
    "lidarbc-chm": "Canopy height: LidarBC (OGL-BC), Meta & WRI",
}
THEME_OF = {name: spec["theme"] for name, spec in overture.LAYERS.items()}


def _source(layer, release):
    if layer in VECTOR_LAYERS:
        return "overture", release
    if layer == "landcover":
        return "worldcover", maprasters.WORLDCOVER_RELEASE
    # (LidarBC's canopy blended in, BNE_BC_CANOPY: a folder of its own, so a cell built in one mode is never read in
    # the other; nor is the canopy then taken from a CIP cell, _cip_layer. Codex r384-vegkey P1)
    # (its indexes' identity too, maprasters.bc_ident: Codex r384-vegkey r3 P1)
    return "chm", maprasters.CHM_RELEASE + (f"-bc{maprasters.bc_ident()}" if maprasters.BC_CANOPY else "")


def _mode_ok(layer, arrays):
    """False for a canopy cell with LidarBC's blended in read without BNE_BC_CANOPY: such cells were written to the
    plain folder before the "-bc" one (_source; Codex r384-vegkey r2 P1). It is built again (and written over)."""
    if layer != "canopy" or maprasters.BC_CANOPY:
        return True
    try:
        return json.loads(str(arrays["provenance"])).get("id") != LIDAR_CANOPY["id"]
    except (KeyError, ValueError, TypeError, AttributeError):
        return True


def _placed(key, layer, arrays):
    """False for a roads cell made before pmtiles.FOLLOW (a cell file, a CIP or prebaked cell) that holds a long road cut
    short with its bridges in the wrong place: read from Overture's tiles again. Few cells do (1 in 100 or so)."""
    if layer != "roads" or not pmtiles.follows():
        return True
    try:
        if (json.loads(str(arrays["provenance"])) or {}).get("follow") == pmtiles.FOLLOW:
            return True                 # (followed: a road longer than pmtiles.FAR stays as it is)
        return not pmtiles.unplaced(key, arrays)
    except (KeyError, ValueError, TypeError, AttributeError):
        return True


def _cip_layer(layer):
    """Is the layer taken from its CIP cell (cip.py) when it has one? Not the canopy with LidarBC's blended in: the
    CIP cells hold Meta / WRI's alone."""
    return not (layer == "canopy" and maprasters.BC_CANOPY)


def _key(key):
    """A checked CellKey from a CellKey, a (z, x, y) tuple or 'z/x/y' (no cell outside the grid gets
    built or cached: cells_for_bbox() and the CLI only make valid ones, a caller's arithmetic might not)."""
    return mapcells.parse(key) if isinstance(key, str) else mapcells.check(mapcells.CellKey(*key))


def digest_arrays(arrays):
    """sha256 of named arrays (names, dtypes, shapes and bytes, in sorted name order)."""
    h = hashlib.sha256()
    for k in sorted(arrays):
        a = np.ascontiguousarray(arrays[k])
        h.update(k.encode())
        h.update(a.dtype.str.encode())
        h.update(repr(a.shape).encode())
        h.update(a.tobytes())
    return h.hexdigest()


# The layer files' arrays uncompressed (<cache>/mapdata-mirror/...: one .npy each and a marker), memory-mapped read-only:
# every server process decompressed and kept its own copy of the cells it read (each one's largest allocation after
# the walls, ~90-160 MB, 2026-10-20); a mirrored layer is decompressed once per machine and its pages shared, dropped
# instead of swapped under memory pressure. At most MIRROR_MB on disk (the least recently read go first); the vector
# layers' `en` (the cell frame's metres, Features.localize) is kept with them.
STAND_IN_S = 30.0           # s a parquet cell standing in for the tiles' is served from memory (cell()), then the
                            # tiles asked again (a memory hit does not extend it)
# A layer whose tiles failed is not asked of them, nor of its parquet fallback, again for STAND_IN_S (layer_arrays):
# the fallback's outcome, the parquet cell's arrays (a StandIn) or a lasting error it raised (offline, not found:
# _keeps; never the limiter's or a host's passing refusals), is kept per cell layer and served from memory, still a
# stand-in (a revisit fault each time, as the fallback's own), until the tiles' file is there or STAND_IN_S has passed
# since (a kept error only to reads no more urgent than the one that had it). Every read of such a layer went to the tiles and the parquet files
# again: a road tile's walls ask each building cell hundreds of times (roadwidth keeps nothing made of a stand-in), and
# with the parquet cell missing too (offline) the fallback failed every time: 73,096 failed fallbacks at study-express,
# 59 s of CPU -> 133 s (BNE_ROADSYS=surface, whose _raw_lines measure the road widths there, M5 round 6). At most
# STAND_IN_MB of the kept arrays in memory (the mirror's mapped ones not counted: shared pages) and STAND_IN_N layers.
STAND_IN_MB = 64
STAND_IN_N = 256
_FALLBACK_KINDS = ("demand", "urgent")      # (the kinds _build falls back to the parquet files for: DEFERRED)
BUILD_WAIT_S = 180.0        # a cell layer another process is building is waited for this long (xproc.once)
MIRROR_MB = 2048
MIRROR_PRUNE_S = 120.0  # the mirror pruned at most this often per root process (each pass walks it all)
MIRROR_RETRY_S = 30.0   # a pass that could not finish (descriptors or memory ran out) is tried again this soon
POLL_S = 5.0            # the pruner thread looks at the workers' signal (mapdata-mirror/.grew) this often
SIGNAL_UNIT = 1 << 20   # a pool worker appends one byte to .grew per this many bytes it wrote to the mirror
# a root process's first mirror write starts its pruner (a fallback: every pool host calls start_pruner itself).
# Off in the test runner (tools/run_tests.py sets BNGE_MIRROR_AUTO_PRUNE=0): no background pass races a test's
# assertions on its temp mirror; tests start a pruner explicitly (design 2 review P3).
AUTO_PRUNE = os.environ.get("BNGE_MIRROR_AUTO_PRUNE", "1") != "0"
_ASK = object()         # (MapData._rails / _lanes: the tag data's version not asked for yet)
MIRROR_SMALL = 65536    # bytes: an array this small is read into memory (no mapping)
MEM_MB = 256        # (192 before 2026-11-10: with places slimmed, a Manhattan 3x3 build still reads ~97 roads layers,
                    # ~341 MB: 256 cut cold road tiles' instructions 3.7 / 2.5 / 1.7 % at Manhattan / Munich / Fells Point
                    # for +45-57 MB peak RSS; budget.py's small machines of 14 GB or more keep SMALL_MAPDATA_MB, the smaller ones SMALL_LOW_MAPDATA_MB / TINY / LEAN)
                    # decoded cell layers kept in memory per process (a road tile reads its ~4 cells, each read by
                    # its neighbours too: ~8 ms of decompression and a coordinate transform each time, 2026-10-15).
                    # A road tile's layers of Baltimore's 4 cells are ~124 MB by _nbytes (the infrastructure 65):
                    # at 64 every tile decoded them again, 446 loads for 36 tiles (7.5 s of 87 on a Steam Deck)

MEASURING_CELLS = 16 # roads layers MapData.measuring() keeps: a cell's nine and the next one's
SWEEP_IDLE_S = 20.0 # s without an asker before a memo of layers MEM_MB dropped goes (MapData.sweep_memos)


# The road tiles read a cell's places (gas stations, EV chargers, the development context's pedestrian places) through
# places_slim: only the rows they use, each at its first point, with their readers' findings made on the whole layer
# (slim_places). The whole layer (Overture's places with every name, category and source as fixed-width strings: ~64
# MB a Manhattan cell, ~110 MB by _nbytes) is decoded for it and not kept: kept, two of them filled the decoded
# layers' MEM_MB and pushed out the roads layers every cell's facts read round it, decoded again and again (330
# decodes of 97 cells for a Manhattan 3 x 3 road tile build, ~12 % of its instructions, 2026-11-10).
PLACES_SLIM_MB = 32     # the slim places kept per process (a Manhattan cell's ~3 MB)


def slim_places(f):
    """places layer f cut down to its fuel stations' candidates (gasstations._candidates), EV chargers'
    (evchargers._ev_candidates) and pedestrian places (development._pois), in their order, one point each (its first:
    where their readers take it), those findings kept on it in its rows (its attrs left out: nothing else reads them).
    f itself when one of those rows has no point of its own."""
    if f is None or not len(f):
        return f
    import development
    import evchargers
    import gasstations
    fuel, ev, pois = gasstations._candidates(f), evchargers._ev_candidates(f), development._pois(f)
    rows = np.unique(np.concatenate([np.asarray([r[0] for r in fuel], np.int64),
                                     np.asarray([r[0] for r in ev], np.int64), np.asarray(pois, np.int64)]))
    part_off, ring_off = np.asarray(f.part_off, np.int64), np.asarray(f.ring_off, np.int64)
    coord_off = np.asarray(f.coord_off, np.int64)
    p0 = part_off[rows]
    if len(rows) and ((part_off[rows + 1] <= p0).any() or (coord_off[ring_off[p0] + 1] <= coord_off[ring_off[p0]]).any()):
        return f            # (a row without a point of its own: its readers' index arithmetic is not a slice's)
    c = coord_off[ring_off[p0]]
    m = len(rows)
    step = np.arange(m + 1, dtype=np.int64)
    out = mapgeom.Features(
        f.layer, f.ids[rows], np.asarray(f.kind)[rows], step, step.copy(), step.copy(),
        np.ascontiguousarray(np.asarray(f.lonlat)[c]), None if f.en is None else np.ascontiguousarray(f.en[c]),
        None if f.own is None else np.asarray(f.own)[rows], None if f.clipped is None else np.asarray(f.clipped)[rows],
        {}, {})
    pos = np.full(len(f), -1, np.int64)
    pos[rows] = np.arange(m, dtype=np.int64)
    out.__dict__["_fuel_candidates"] = [(int(pos[r[0]]),) + tuple(r[1:]) for r in fuel]
    out.__dict__["_ev_candidates"] = [(int(pos[r[0]]),) + tuple(r[1:]) for r in ev]
    out.__dict__["_development_pois"] = pos[np.asarray(pois, np.int64)]
    cid = f.__dict__.get("_bnge_cell")
    if cid is not None:     # (its own facts' key: the whole layer's findings are by its rows)
        out.__dict__["_bnge_cell"] = (cid[0], "places_slim", cid[2])
    if "_bnge_fallback" in f.__dict__:     # (a stand-in's slim is one too, from the same time: _fact_cell, _stand_in_stale)
        out.__dict__["_bnge_fallback"] = f.__dict__["_bnge_fallback"]
    return out


def _slim_taken(slim):
    """places_slim's slim as its caller takes it: a stand-in's faults the taker, as cell()'s memory hit of one."""
    if getattr(slim, "__dict__", {}).get("_bnge_fallback") is not None:
        revisit.fault(here=True)
    return slim


def _slim_nbytes(f):
    if f is None:
        return 1024
    return int(sum(getattr(v, "nbytes", 0) for v in (f.ids, f.kind, f.lonlat, f.en, f.own, f.clipped,
                                                    f.__dict__.get("_development_pois")))
               + sum(getattr(v, "nbytes", 0) for v in f.attrs.values())       # (the whole layer when kept as it is)
               + 200 * (len(f.__dict__.get("_fuel_candidates", ())) + len(f.__dict__.get("_ev_candidates", ())))) + 1024


def places_of(md, key, kind="demand"):
    """Cell key's places as the road tiles read them: md.places_slim, or (a map data without it) its places layer."""
    slim = getattr(md, "places_slim", None)
    if slim is not None:
        return slim(key, kind)
    return md.cell(key, layers=("places",), kind=kind).layers.get("places")


def road_inputs(arrays):
    """Inputs that decide which versioned tag joins a raw road layer uses."""
    ids, sub = arrays.get("ids"), arrays.get("attr.subtype")
    n = len(ids) if ids is not None else 0
    return n, bool(n) and sub is not None and bool((np.asarray(sub).astype(str) == "rail").any())


def _nbytes(arrays):
    """Memory of a layer's arrays (its decoded form is about this, plus the local coordinates)."""
    n = 0
    for v in arrays.values():
        n += getattr(v, "nbytes", 0)
    return int(n * 1.5) + 1024


@dataclass
class CellData:
    key: mapcells.CellKey
    bounds: tuple                       # (lon0, lat0, lon1, lat1)
    center: tuple                       # (lat, lon): the local frame's origin
    frame: geodesy.EnuFrame
    versions: dict                      # {"pipeline": VERSION, "overture": release, ...}
    layers: dict = field(default_factory=dict)     # name -> Features | Raster | None (no data source)
    provenance: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)      # per layer: seconds, cache hit (not content)

    def digest(self):
        """A hash of the cell's content (every layer present, the versions): equal for equal content."""
        arrays = {"versions": np.array(json.dumps(self.versions, sort_keys=True))}
        for name in sorted(self.layers):
            arrays.update({f"{name}/{k}": v for k, v in _layer_arrays(self.layers[name]).items()})
        return digest_arrays(arrays)

    def credits(self):
        """The provenance ids of the cell's sources, in a fixed order (for credits.py)."""
        ids = []
        for p in self.provenance:
            i = "overture" if p["id"].startswith("overture:") else p["id"]
            if i not in ids:
                ids.append(i)
        return ids

    def credit_line(self):
        return " | ".join(CREDIT_LINES[i] for i in self.credits())


def _layer_arrays(obj):
    """The content arrays of a layer (what the cache stores, minus derived `en`)."""
    if obj is None:
        return {"missing": np.array(True)}
    if isinstance(obj, maprasters.Raster):
        meta = {"crs": obj.crs, "x0": obj.x0, "y0": obj.y0, "dx": obj.dx, "dy": obj.dy,
                "nodata": obj.nodata, "files": obj.files}
        return {"data": obj.data, "meta": np.array(json.dumps(meta, sort_keys=True))}
    a = obj.to_arrays("")
    a.pop("en", None)
    return a


def _raster_from(arrays):
    meta = json.loads(str(arrays["meta"]))
    return maprasters.Raster(arrays["data"], meta["crs"], meta["x0"], meta["y0"], meta["dx"], meta["dy"],
                             meta["nodata"], list(meta["files"]))



def _savez_deflated(path, arrays, level):
    """np.savez_compressed(path, **arrays) at deflate level `level` (numpy's own writer: each array an .npy member of a
    zip64 archive)."""
    import zipfile
    with zipfile.ZipFile(path, mode="w", compression=zipfile.ZIP_DEFLATED, allowZip64=True, compresslevel=level) as zf:
        for key, val in arrays.items():
            with zf.open(key + ".npy", "w", force_zip64=True) as fh:
                np.lib.format.write_array(fh, np.asanyarray(val), allow_pickle=True)


class _FromCIP(dict):
    """A successful _build retry already backed by a local CIP record."""


class StandIn(dict):
    """A layer's arrays from the parquet cell standing in for the tiles' (MapData.layer_arrays): a dict, marked.
    since: the monotonic time its fallback ended, when served from the kept ones (MapData._stand_in_get)."""
    since = None


def _json_plain(o):
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, np.generic):
        return o.item()
    raise TypeError(type(o).__name__)


def osm_join_digest(tags, ways, geom):
    """The digest (32 hex) of a cell's OSM join inputs (tq557 PLAN-v6 1.2; decisions' "osmtags" slice): tags
    ({way id: tag dict}) in their order (the join keeps the first of two equal same-name candidates, so the order is
    read), each tag dict's fields canonical; the extra ways in order; the geometry ({way id: coords}, read by key)
    sorted by way id. Taken from osmtags.from_tile's answer, before osmtags.join changes the dicts."""
    doc = {"tags": [[int(w), sorted(t.items())] for w, t in tags.items()],
           "ways": [{k: w[k] for k in sorted(w)} for w in ways],
           "geom": sorted([int(w), c] for w, c in geom.items())}
    b = json.dumps(doc, sort_keys=True, separators=(",", ":"), default=_json_plain, allow_nan=True).encode("utf-8")
    return hashlib.sha256(b).hexdigest()[:32]


class _OsmTagsSource:
    """The run's OSM road tags as decisions' weekly slices read them (MapData.osm_tags_source)."""

    def __init__(self, md):
        self.md = md

    def known(self):
        return self.md.osm_tags_build(network=False)

    def build(self, network=True):
        """The run's OSM road tags build (osm_tags_build: "layercake" / "none" / None are not an immutable build)."""
        return self.md.osm_tags_build(network=network)

    def cell_slice(self, key, fetch=True):
        return self.md.osm_tags_slice(key, fetch)


# tq557 D3 S10: this process's layer decodes (decode_stats): a layer made from its file, one restored (roadlayercache),
# and the decodes of a (cell, layer) decoded before in this process (the cost a design that re-decodes would add). The
# (cell, layer) seen are kept only with BNGE_DEC_STATS=1 (decisions.STATS_ON): else repeat_decodes stays 0.
_DECODES = {"decodes": 0, "restores": 0, "repeat_decodes": 0}
_DECODED = set()
_DECODES_LOCK = threading.Lock()


def _note_decode(key, layer, restored):
    import decisions
    with _DECODES_LOCK:
        if restored:
            _DECODES["restores"] += 1
            return
        _DECODES["decodes"] += 1
        if decisions.STATS_ON:
            k = (str(key), layer)
            if k in _DECODED:
                _DECODES["repeat_decodes"] += 1
            else:
                _DECODED.add(k)


def decode_stats():
    """{"decodes", "restores", "repeat_decodes"} of this process (S10)."""
    with _DECODES_LOCK:
        return dict(_DECODES)


def _joins(v):
    """Builds that can change during a run, shared by cached and in-flight road reads."""
    builds = v.get("rails"), v.get("lanes"), v.get("drive")
    # (the weekly OSM shards' build is fixed for the run; the Layercake file's version, named with standalone paths on
    # only, can be replaced during it)
    osm = v.get("osmtags")
    return builds + (osm,) if isinstance(osm, str) and osm.startswith("layercake:") else builds


def _stand_in_stale(f):
    """Is decoded layer f a stand-in (_bnge_fallback: when it was decoded) older than STAND_IN_S?"""
    t = getattr(f, "__dict__", {}).get("_bnge_fallback")
    return t is not None and time.monotonic() - t >= STAND_IN_S   # (>=: a coarse clock (Windows: 15.6 ms ticks) can read 0.0 since)


def _short_mark_stale(f):
    """Is decoded layer f marked short (roads._mark: _bnge_short, the time of its first short making) since STAND_IN_S
    or longer? (tq456 C1: nothing made on it is kept, so the map data decodes it again when it is next asked)"""
    h = getattr(f, "__dict__", {}).get("_bnge_short")
    return h is not None and h[0] is not None and time.monotonic() - h[0] >= STAND_IN_S


def _layer_stale(f):
    """_stand_in_stale(f), or f marked short since STAND_IN_S (_short_mark_stale)."""
    return _stand_in_stale(f) or _short_mark_stale(f)


def _lane_context_whole(f):
    """A neighbour's roads layer _lane_sections may keep in _lane_context (tq523): not marked a stand-in
    (_bnge_fallback), not marked short (roads._mark: _bnge_short), as buildings._whole_layer."""
    d = getattr(f, "__dict__", {})
    h = d.get("_bnge_short")
    return d.get("_bnge_fallback") is None and (h is None or h[0] is None)


_fell = threading.local()      # (.on: this thread's _build found the tiles failed and fell back to the parquet files)


def _resident(arrays):
    """Bytes of arrays held in this process's memory: not the mirror's read-only mapped views (shared pages)."""
    return sum(v.nbytes for v in arrays.values() if getattr(v, "flags", None) is not None and v.flags.writeable)


_SLOTS = ("filename", "filename2", "name", "obj", "path")   # (attributes some built-in exceptions keep outside __dict__)


def _bare_error(e):
    """A copy of exception e without its traceback, cause or context (its class, args, attributes and the built-in
    ones' own fields, OSError's filename / filename2 and the like; __init__ not run), or None when it cannot be made
    alike (its __new__ refused its args, or a field did not copy): a kept fallback's error, and each one raised from
    it. A raised exception's traceback holds its frames and, through them, its callers' frames and locals: the kept one
    never holds a reader's stack, and no two readers raise the same object (concurrent raises would rewrite one
    traceback)."""
    try:
        out = type(e).__new__(type(e), *e.args)
        out.args = e.args
        out.__dict__.update(getattr(e, "__dict__", {}))
        for a in _SLOTS:
            if a not in out.__dict__ and getattr(e, a, None) is not None:
                setattr(out, a, getattr(e, a))
        if type(out) is not type(e) or str(out) != str(e) or any(getattr(out, a, None) != getattr(e, a, None)
                                                                 for a in _SLOTS):
            return None
        return out
    except Exception:           # (any: the error is then not kept, and the read asks the sources again next time)
        return None


def _keeps(e):
    """Is the fallback's error e one to keep for STAND_IN_S: a lasting answer (--offline: only the disk caches serve;
    the host has no data there), not a refusal that passes (the limiter, a budget, a policy, a circuit open, a rate
    limit, a timeout or a server error: DEFERRED and the other fetch errors), nor anything else?"""
    return isinstance(e, (netfetch.Offline, netfetch.NotFound))


def _fresh(arrays, since):
    """A StandIn of kept arrays as a load gives them: the writable ones (in memory) copied, so no caller changes the
    kept ones; the mirror's read-only mapped views shared, as every load of the mirror maps the same pages."""
    out = StandIn({k: (v.copy() if getattr(v, "flags", None) is not None and v.flags.writeable else v)
                   for k, v in arrays.items()})
    out.since = since
    return out


class MapData:
    """See the module docstring. fetcher: the server's netfetch.Fetcher (None: one of its own);
    release: the Overture release (default: overture.effective(), the process's own)."""
    MEASURING = False           # (_Measuring: the roads by the measuring rules)

    def __init__(self, cache_dir=DEFAULT_CACHE, fetcher=None, release=None,
                 threads=overture.DUCKDB_THREADS, use_switch=False):
        # use_switch: the real server's (earthd, its block workers) only: cdn.json's "bnwt" / "cip" keys. Tests and tools
        # read the environment's switches alone, never the live switch file
        release = release or overture.effective()      # (the process's release, frozen: overture.effective)
        self.cache_dir = cache_dir
        self.fetcher = fetcher if fetcher is not None else netfetch.Fetcher()
        self.release = release
        self.raw_dir = os.path.join(cache_dir, "mapdata", "raw")
        self.overture = overture.Reader(self.raw_dir, self.fetcher, release, threads)
        # Overture's own vector tiles for the layers they hold whole (pmtiles.LAYERS), the parquet files the fallback
        self.pmtiles = pmtiles.Reader(self.raw_dir, self.fetcher, release) if MAP_SOURCE == "pmtiles" else None
        # our prebaked input tiles (bnwt.py, BNGE_BNWT_URL) for the layers they hold: the cell its source gives, bit for
        # bit (same file, same keys), one range read for a block of cells
        bnwt_base = bnwt.base_for(self.fetcher, cache_dir, release, use_switch)     # (BNGE_BNWT_URL, else cdn.json's "bnwt")
        self.bnwt = bnwt.Reader(self.raw_dir, self.fetcher, release, base=bnwt_base) if bnwt_base else None
        # architecture v2's compact per-cell inputs (cip.py, BNE_V2_CIP=on): a cell's layers as the sources give them
        # (the roads Overture's alone: their OSM tags joined at the decode, as every cell's), one range read a cell; the
        # sources below stay every section's fallback
        self.cip = cip.reader(cache_dir, self.fetcher, release, use_switch)
        import picnicsource            # (OSM picnic tables: Overture's picnic_table class is unpopulated)
        self.picnic_osm = picnicsource.Source(self.overture, self.fetcher)
        import billboardsource         # (OSM billboards: Overture does not keep advertising=billboard)
        self.billboard_osm = billboardsource.Source()
        # the per-cell sources a road tile's props read without waiting (cells(keys, wait=False)): side_prefetch starts
        # their reads at the tile's build start, so they are mostly there when the props ask at its end
        self.side_sources = [self.picnic_osm]
        self.rasters = maprasters.Rasters(self.raw_dir, self.fetcher, os.path.join(cache_dir, "dem", "lidarbc"))
        import lod2roofs                # (Germany's measured roofs: shape and height of each building)
        self.lod2_roofs = lod2roofs.Source(cache_dir, self.fetcher) if lod2roofs.ON else None
        import bdtopo                   # (France's measured buildings: IGN BD TOPO, joined in cell(), BNE_BDTOPO)
        self.bdtopo = bdtopo.Source(cache_dir, self.fetcher) if bdtopo.ON else None
        import hedgerows                # (France's mapped hedgerows, vegetation.py, BNE_BDTOPO_HAIE)
        self.haie = hedgerows.Source(cache_dir, self.fetcher) if hedgerows.ON else None
        import cropland                 # (France's declared vineyards and orchards, vegetation.py, BNE_RPG)
        self.rpg = cropland.Source(cache_dir, self.fetcher) if cropland.ON else None
        import hklamps                  # (Hong Kong's street lamps: the Highways Department's points, worldprops.tile_props)
        self.hklamps = hklamps.Source(cache_dir, self.fetcher) if hklamps.ON else None
        import hkbuildings              # (Hong Kong's: LandsD's Building layer, joined in cell(), BNE_HK_BUILDINGS)
        self.hkbuildings = hkbuildings.Source(cache_dir, self.fetcher) if hkbuildings.ON else None
        import railtags                 # (OSM's railway tags joined to the roads layer's rail segments)
        self.rail_tags = railtags.RailTags(cache_dir, self.fetcher) if railtags.ON else None
        # the weekly station shards (railtags.StationTags: fuel and charging stations, capacity, charge points)
        self.station_tags = railtags.StationTags(cache_dir, self.fetcher) if railtags.STATIONS_ON else None
        import drivefeat                # (the mapped driving features' weekly shards: only with a switch that reads them)
        if drivefeat.SHARDS:
            import drivetags
            self.drive_tags = drivetags.DriveTags(cache_dir, self.fetcher)
            drivetags.DEFAULT[:] = [self.drive_tags]
        import regionaldata
        regionaldata.configure(cache_dir, self.fetcher)     # (PR #505's regional scenery data, fetched on demand)
        import nbiskew                  # (the US bridge inventory's skews: roadshape's deck ends, BNE_DECK_SKEW)
        nbiskew.configure(cache_dir, self.fetcher)
        import powerplants              # (the power plants' weekly index on the tile host: the map layer, the plant
        powerplants.configure(cache_dir, self.fetcher)  # stream; the building tiles keep the bundled one)
        import roadsys                  # (the waterways a deck end crosses: the road system's deck-end skew)
        roadsys.set_water_fn(lambda key: self.cell(key, layers=("water",), kind="demand").layers.get("water"))
        import germanroads              # (Germany's surveyed road widths, lanes and surfaces, fetched on demand)
        germanroads.configure(cache_dir, self.fetcher)
        import nvdb_widths
        self.nvdb_widths = nvdb_widths.source(self)     # (Norway's surveyed widths, None while off: BNE_NVDB_WIDTHS)
        import roadz                    # (real road / deck / tunnel heights where a source has them: BNE_ROADZ)
        roadz.install(cache_dir, self.fetcher, self)
        self.lane_tags = railtags.LaneTags(cache_dir, self.fetcher) if railtags.LANES_ON else None   # (markings.py)
        import decisions                # (the shared decision archives' weekly slices are made from these shards)
        decisions.register_weekly(self)
        import highwaysigns             # (exit, overhead and mile-marker signs: railtags.SignTags, signstream.py)
        self.highway_signs = highwaysigns.Source(self) if railtags.SIGNS_ON else None
        self.dem = None                 # (gradesep's ground: the server's dem.Dem, set by its owner, else its own)
        self._locks = {}
        self._lock = threading.Lock()
        self.pool = ThreadPoolExecutor(LAYER_THREADS, thread_name_prefix="mapdata-layer")
        self._mem = OrderedDict()           # (cell, layer) -> (decoded layer, provenance, bytes): cell()'s LRU
        self._mem_bytes = 0
        self._mem_lock = threading.Lock()
        self._loading = {}                 # (cell, layer) -> shared Future, including decode; guarded by _mem_lock
        self._cell_stats = dict(memory_hits=0, loads=0, coalesced=0, wait_s=0.0, load_s=0.0, decode_s=0.0)
        if jobtrace.ON:                 # (BNGE_JOBTRACE, tq473: this instance's counters go into "mapstats")
            jobtrace.ms_add(self)
        self._slim = OrderedDict()          # cell -> (slim places, bytes): places_slim's LRU (PLACES_SLIM_MB)
        self._slim_bytes = 0
        self._slim_locks = [threading.Lock() for _ in range(16)]    # (one thread makes a cell's)
        # tiles' path -> (monotonic when the fallback ended, StandIn arrays or None, error or None, resident bytes,
        # the read's kind):
        # the fallback's outcomes (STAND_IN_S, STAND_IN_MB, STAND_IN_N), least recently used first; _mem_lock
        self._stand_ins = OrderedDict()
        self._stand_ins_bytes = 0
        self._warm_ex = None
        self._warming = set()               # (cell, layer)s queued or building in warm()

    def close(self):
        self.pool.shutdown(wait=False)
        if self._warm_ex is not None:
            self._warm_ex.shutdown(wait=False, cancel_futures=True)
        self.overture.close()
        if getattr(self, "pmtiles", None) is not None:
            self.pmtiles.close()
        if getattr(self, "bnwt", None) is not None:
            self.bnwt.close()

    def _rails(self, key, layer, feats, built=_ASK):
        """The roads layer's rail segments with OSM's railway tags (railtags.py), once per build of them."""
        rt = getattr(self, "rail_tags", None)
        if rt is None or layer != "roads" or feats is None:
            return
        import railtags
        # (tq557 D3 S3: the join's evidence on the layer, railtags._joinev: none / skipped / joined; read by the decision
        # archive's lookup only)
        if not len(feats):
            railtags._joinev(feats, "rails", ("none",))
            return
        sub = feats.attrs.get("subtype")
        if sub is None or not (np.asarray(sub).astype(str) == "rail").any():
            railtags._joinev(feats, "rails", ("none",))
            return                          # (no rails: nothing to ask for)
        if built is _ASK:
            built = rt.version()
        if built is None:
            railtags._joinev(feats, "rails", ("skipped", "nobuild"))
            return
        if feats.__dict__.get("_rails_built") == built:
            return
        try:
            if rt.join(feats, key) is not False:    # (False: its shard unreachable, joined again next time)
                feats.__dict__["_rails_built"] = built
            else:
                railtags._joinev(feats, "rails", ("skipped", "unreachable"))
        except Exception as e:      # (Overture's classes alone: its reader's stand-in, decoded again, tq503 r1)
            railtags._joinev(feats, "rails", ("skipped", "error"))
            revisit.fault(here=True)
            log.debug("railtags join %s: %s: %s", key, type(e).__name__, e)

    def _lanes(self, key, layer, feats, built=_ASK):
        """The roads layer's road segments with OSM's lane tags (railtags.LaneTags), once per build of them."""
        lt = getattr(self, "lane_tags", None)
        if lt is None or layer != "roads" or feats is None:
            return
        import railtags
        if not len(feats):
            railtags._joinev(feats, "lanes", ("none",))     # (tq557 D3 S3, as _rails)
            return
        if built is _ASK:
            built = lt.version()
        if built is None:
            railtags._joinev(feats, "lanes", ("skipped", "nobuild"))
            return
        if feats.__dict__.get("_lanes_built") == built:
            return
        try:
            if lt.join(feats, key) is not False:    # (False: its shard unreachable, joined again next time)
                feats.__dict__["_lanes_built"] = built
            else:
                railtags._joinev(feats, "lanes", ("skipped", "unreachable"))
        except Exception as e:      # (no lane data: the markings' guesses; its reader's stand-in, decoded again)
            railtags._joinev(feats, "lanes", ("skipped", "error"))
            revisit.fault(here=True)
            log.debug("lanetags join %s: %s: %s", key, type(e).__name__, e)

    def _drive(self, key, layer, feats):
        """The roads layer's road segments with the drive shards' way tags (drivetags.join: tracktype, ford, a way's
        traffic_calming), once per build of them; only with a switch that reads them (drivefeat.SHARDS). Joined after
        the decode is kept (roadlayercache holds the layer without them: no key of its own to keep)."""
        t = getattr(self, "drive_tags", None)
        if t is None or layer != "roads" or feats is None or not len(feats):
            return
        built = t.version()
        if built is None or feats.__dict__.get("_drive_built") == built:
            return
        import drivetags
        try:
            if drivetags.join(t, feats, key) is not False:
                feats.__dict__["_drive_built"] = built
        except Exception as e:      # (the roads as they are; its reader's stand-in, decoded again)
            revisit.fault(here=True)
            log.debug("drivetags join %s: %s: %s", key, type(e).__name__, e)

    # --- the roads layer as decoded, on disk (roadlayercache.py) ---------------------------------
    def _dec_dir(self, key, layer):
        return self._mirror_dir(self.path(key, layer)) + ".dec"

    def _dec_key(self, key, layer, arrays, *, source=None):
        """roadlayercache's key of cell key's roads (its file's arrays) now, or None (off, no mirror, the layer's file
        not there: its parquet stand-in). The tag data's versions are asked for only where the decode asks (_rails: a
        layer with rail segments; _lanes: one with features): a layer without rails must not fetch the rail tags'
        manifest for its key."""
        import roadlayercache
        # (the builder's witness: no decode without one; the measuring layer stays in memory)
        if not roadlayercache.ON or MIRROR_MB <= 0 or joinwit.ON or self.MEASURING:
            return None, {}
        stamp = self._dec_stamp(layer, str(key))
        if stamp is None:
            return None, {}
        import lanesections
        import railtags
        n, rail = road_inputs(arrays) if source is None else source
        # Small CIP road layers stay in the decoded memory cache. Keep the
        # cross-process decoded product for larger, costlier joins.
        if cip.DIRECT and n <= 32 and stamp.startswith("cip "):
            return None, {}
        asks = {"rail_tags": rail, "lane_tags": bool(n)}
        vers = {}
        for name in ("rail_tags", "lane_tags"):
            t = getattr(self, name, None)
            if t is not None and asks[name]:
                vers[name] = t.version()        # (raises as in _rails / _lanes: the decode's own error)
        # (the OSM road tags' build the decode joins: every roads layer, an empty file's too, gets the join's columns)
        vers["osm_tags"] = self.osm_tags_build()
        if vers["osm_tags"] is None:        # (the Layercake file's version not known before its first read)
            return None, vers
        switches = [levelways.ON, lanesections.ON, roadsmooth.ON, roadsmooth.G2_ON, roadsmooth.RAIL_ON,
                    roadsmooth.SWITCH_PIN_ON, railtags.LANES_ON]
        if railtags.XSEC_ON:
            switches.append(("xsec", railtags.xsec_identity()))
        try:
            return roadlayercache.key(revisit.code_key(), stamp, vers.get("rail_tags", "-"), vers.get("lane_tags", "-"),
                                      switches, vers["osm_tags"]), vers
        except (TypeError, ValueError):
            return None, vers

    def _dec_stamp(self, layer, cell):
        """The stamp now of cell's (its string) layer file, or None. A layer read from its CIP cell (no file: cip.py)
        has its build's: "cip <build> <cell>" (a build never changes)."""
        try:
            z, x, y = (int(v) for v in cell.split("/"))
            key = mapcells.CellKey(z, x, y)
        except ValueError:
            return None
        try:
            return self._stamp(self.path(key, layer))
        except OSError:
            pass
        r = getattr(self, "cip", None)
        if r is not None and _cip_layer(layer) and r.has_section(key, f"m:{self.layer_name(layer)}"):
            return f"cip {r.build} {key}"
        return None

    def _dec_load(self, key, layer, dec):
        import roadlayercache
        local = roadlayercache.load(self._dec_dir(key, layer), dec, lambda c: self._dec_stamp(layer, c))
        if local is None and getattr(self, "cip", None) is not None:
            import plancache
            if plancache.CIP_PLANS:
                import cipfacts
                return cipfacts.layer(self, key, dec)
        return local

    # --- what a product made from decoded roads layers (roadsurf3's lane graphs) keys and checks its reads by ----------
    def roads_product_dir(self, key, name):
        """The folder of a product of cell key's roads layer (beside its mirror, pruned with it: prune_mirror), or None
        without a mirror."""
        if MIRROR_MB <= 0:
            return None
        if name != "lanes":          # (the grammar's only product: '<y>.lanes', roadsurf3's; '.dec' is _dec_dir's)
            raise ValueError(f"roads product name {name!r} is not one the mirror's grammar accepts")
        return self._mirror_dir(self.path(_key(key), "roads")) + "." + name

    def layer_stamp(self, key, layer):
        """The stamp now of cell key's layer file (its size, time and inode: a file written again is a new inode,
        replace_cached; a CIP cell's build), or None (not there, unreadable): what a product made from the decoded layer
        is kept by (genground's sun fits on disk, FIT_KIND; the decoded layers of STAMPED_LAYERS carry the stamp they
        were read with, layer_stamp_of)."""
        key = _key(key)
        try:
            st = os.stat(self.path(key, layer))
            return f"{st.st_size} {st.st_mtime_ns} {st.st_ino}"
        except OSError:
            pass
        try:
            r = getattr(self, "cip", None)
            if r is not None and _cip_layer(layer) and r.has_section(key, f"m:{self.layer_name(layer)}"):
                return f"cip {r.build} {key}"
        except (OSError, ValueError):
            pass
        return None

    @staticmethod
    def layer_stamp_of(obj):
        """The stamp (layer_stamp) of the file a decoded layer of STAMPED_LAYERS was read from, or None (not one of
        them, a stand-in, its file changed while it was read)."""
        return getattr(obj, "__dict__", {}).get("_bnge_stamp") if obj is not None else None

    def layer_stamp_read(self, key, layer, obj):
        """layer_stamp_of(obj), or for obj None (a raster file's "missing" marker: no data there, decoded to None) the
        stamp of the marker file this process last decoded and kept for the cell (_none_stamps)."""
        if obj is not None:
            return MapData.layer_stamp_of(obj)
        return self.__dict__.get("_none_stamps", {}).get((str(_key(key)), layer))

    def roads_stamp(self, cell):
        """The stamp now of cell's (its string) roads layer file (its size and time), or None (not there)."""
        return self._dec_stamp("roads", cell)

    def roads_complete(self, key, feats):
        """Could cell key's decoded roads layer feats be kept as a product's input: its file there (not a parquet
        stand-in) and the tag data its decode asked for joined and read (as _dec_store asks before it keeps a
        decode)?"""
        key = _key(key)
        if feats is None or feats.__dict__.get("_bnge_fallback") or self._dec_stamp("roads", str(key)) is None:
            return False
        import lanesections
        if lanesections.PROFILE in feats.attrs:
            # (split: made from its neighbours' layers too, whose files a product's own read list does not name; the
            # decoded layer itself is kept with their stamps: _dec_store)
            return False
        n = len(feats)
        sub = feats.attrs.get("subtype") if n else None
        asked = {"rail_tags": bool(n) and sub is not None and bool((np.asarray(sub).astype(str) == "rail").any()),
                 "lane_tags": bool(n)}
        for name, mark in (("rail_tags", "_rails_built"), ("lane_tags", "_lanes_built")):
            t = getattr(self, name, None)
            if t is None or not asked[name]:
                continue
            v = t.version()
            if v is not None and (feats.__dict__.get(mark) != v or not self._tags_read(name, key)):
                return False
        return feats.__dict__.get("_osm_built") == self.osm_tags_build()     # (the run's OSM road tags joined)

    def _tags_read(self, name, key):
        """Is the tag data's (rail_tags / lane_tags) shard of cell key read (in its memory: a shard that could not be
        had is passed over without an error for SHARD_RETRY_S, and the layer joined meanwhile lacks its tags)?"""
        import railtags
        t = getattr(self, name, None)
        shards = getattr(t, "shards", None)
        if shards is None:
            return False
        if getattr(t, "cip_pin", None) is not None and t.cip_pin()[1] and t.cip_read(key):   # (its CIP slice)
            return True
        shift = key.z - railtags.SHARD_ZOOM
        return (key.x >> shift, key.y >> shift) in shards

    def _dec_store(self, key, layer, dec, f, ctx, vers, read=None):
        """Keep the decoded roads f of cell key (ctx: [(neighbour cell, read)] of its lane sections; vers: the tag
        data's versions its key was made with; read: {neighbour cell: its file's stamp when it was read}) when complete:
        the tags that are there joined, every neighbour read and its file there, the one that was read."""
        import roadlayercache
        for name, mark in (("rail_tags", "_rails_built"), ("lane_tags", "_lanes_built")):
            if vers.get(name) is not None and (f.__dict__.get(mark) != vers[name] or not self._tags_read(name, key)):
                return              # (its join failed or its shard could not be had: tried again at the next decode)
        if "osm_tags" in vers and f.__dict__.get("_osm_built") != vers["osm_tags"]:
            return                  # (its OSM road tags from elsewhere than the run's build: a stand-in)
        stamps = []
        for cell, ok in ctx:
            stamp = self._dec_stamp(layer, cell) if ok else None
            if stamp is None or (read is not None and read.get(cell) != stamp):
                return
            if vers.get("lane_tags") is not None:       # (the neighbour's lanes joined too: its mouths' sections)
                z, x, y = (int(v) for v in cell.split("/"))
                if not self._tags_read("lane_tags", mapcells.CellKey(z, x, y)):
                    return
            stamps.append((cell, stamp))
        d = self._dec_dir(key, layer)
        stamps = sorted(set(stamps))
        if roadlayercache.pending(d, dec) or (roadlayercache.has(d, dec) and roadlayercache.same_ctx(d, stamps)):
            return              # (another process kept it while this one made it: a first visit's processes read the
            #                     same cells at once; or this one's write of it is queued)
        # (written on roadlayercache's writer thread: the tiles waiting for this decode get it before the pack and the
        # files are written, 2026-11-21)
        roadlayercache.store_later(d, dec, f, stamps, self._mirror_note)

    def _lane_sections(self, key, layer, kind, frame, f, ctx=None, stand_in=None, read=None):
        """The roads layer with its merged highways' lane sections split out (lanesections.split, from PR #880 by
        DerEifrige-f; BNE_LANE_SECTIONS=off: as before). A slip road whose mouth lies in another cell reads that
        cell's own arrays (not cell(): two workers resolving the two ends of one link would wait on each other), so
        every copy of the link has one geometry. stand_in (a list): the neighbour cells whose OSM road tags were not
        the run's build's are appended to it (the layer is then a stand-in too). read (a dict): the stamps of the
        neighbour cells' files as they were read (_dec_store)."""
        import lanesections
        import railtags
        if not lanesections.ON or railtags.LANE_PARTS not in f.attrs:
            return f
        context = {}
        lt = getattr(self, "lane_tags", None)
        built = lt.version() if lt is not None else None
        osm = self.osm_tags_build()
        with self._lock:                # (the neighbour cells' raw layers, kept for the next cells' decodes)
            kept = self.__dict__.setdefault("_lane_context", OrderedDict())

        def lane_context(lat, lon):
            owner = mapcells.cell_of(lat, lon)
            if owner == key:
                return f
            if owner not in context:
                ck = (str(owner), layer, built, osm)
                stamp = self._dec_stamp(layer, str(owner))
                ok = True
                with self._lock:
                    other = kept.get(ck)
                    if other is not None and other.__dict__.get("_ctx_stamp") != stamp:
                        other = None    # (its file written again since: read again, else this decode, made from the
                        #                  old one, would be kept under the new one's stamp: _dec_store)
                    if other is not None:
                        kept.move_to_end(ck)
                if other is None:
                    ok = False
                    wc = joinwit.begin(owner, full=False) if joinwit.ON and not self.MEASURING else None   # (its own: never the decode's)
                    try:
                        # (tq523: the memo's own scope round the neighbour's reads and joins (revisit.scope(local=True),
                        # as tunnellids and buildings.bridge_align): an answer in them that holds only for a while
                        # (revisit.expires), a fault or a lidar-rule fault makes this decode's alone (its own scope has
                        # them too, as before: a local scope changes no fault's reach), never the memo's, else the
                        # next cells' decodes took it with no expiry and no fault and were stored as clean)
                        with revisit.scope(local=True) as rd:
                            ar, _hit = self.layer_arrays(owner, layer, kind)
                            if stamp is None:       # (no file before: the one this read made)
                                stamp = self._dec_stamp(layer, str(owner))
                            other = mapgeom.Features.from_arrays(layer, {k: v for k, v in ar.items()
                                                                         if k not in ("provenance", "en.local")}, "")
                            # (its OSM road tags, as its own decode joins them: the file is Overture's alone)
                            other, ok, _moved = self._osm_join(owner, other, kind, osm)
                            self._lanes(owner, layer, other, built)     # (the build ck names, read once)
                        # (a stand-in's arrays, or a nonempty layer's lane join not made (an empty one is never
                        # stamped): like tags of another build, used this once, not kept, not stored on)
                        ok = ok and not isinstance(ar, StandIn) and (
                            built is None or layer != "roads" or not len(other)
                            or other.__dict__.get("_lanes_built") == built)
                        # (kept only from whole reads: ok, the memo scope's own inputs complete (its reads' faults,
                        # lidar faults and untils, its pool tasks' taken too; not revisit.saveable: a fault of the
                        # process's from another thread meanwhile, an unrelated shard's, is no input of this layer and
                        # kept it out, so the next decode read it again in that source's cooldown, a stand-in: Codex
                        # r1, as dem's and deckseat's inputs_complete) and the layer not marked a stand-in or short;
                        # ok alone stays what ctx and stand_in say, so no decode's bytes change)
                        if wc is not None:
                            joinwit.end(wc, ok and rd.inputs_complete and _lane_context_whole(other))
                            wc = None
                        if ok and rd.inputs_complete and _lane_context_whole(other):
                            other.__dict__["_ctx_stamp"] = stamp
                            mapgeom.share_nones(other.attrs)
                            with self._lock:
                                kept[ck] = other
                                while len(kept) > LANE_CONTEXT_CELLS:
                                    kept.popitem(last=False)
                    except Exception as e:
                        ok = False          # (whatever raised, after the OSM join too: a stand-in reason)
                        log.debug("lane mouth context %s: %s", owner, e)
                    finally:
                        if wc is not None:
                            joinwit.end(wc, False)
                    if not ok and stand_in is not None:
                        stand_in.append(str(owner))
                context[owner] = other
                if read is not None:
                    read[str(owner)] = stamp
                if ctx is not None:         # (what this layer's lane sections read: roadlayercache's validity)
                    ctx.append((str(owner), other is not None and ok))
            return context[owner]
        return lanesections.split(f, frame, lane_context)

    def _bdtopo(self, key, layer, feats):
        """A French buildings layer with IGN BD TOPO's measured heights, storeys, materials and use (bdtopo.py), joined
        once its cell's records are here; never waits for them nor asks for them: the building tiles do, for their own
        cells (bdtopo_wait), not every reader of the outlines (the town coverage's 30-odd cells round a tile, the
        trees' masks). Returns the layer."""
        src = getattr(self, "bdtopo", None)
        if src is None or layer != "buildings" or feats is None or feats.__dict__.get("_bdtopo") is not None:
            return feats
        import bdtopo
        if not bdtopo.covers(_key(key).bounds()):
            feats.__dict__["_bdtopo"] = False
            return feats
        recs = src.cached(key)
        if recs is None:
            return feats
        try:
            got = bdtopo.join(feats, recs) if len(feats) else None
        except Exception as e:      # (the map's attributes alone)
            log.warning("bdtopo join %s: %s: %s", key, type(e).__name__, e)
            got = None
        if got is not None:
            feats.attrs = got       # (one swap: a reader holds either the old attrs or the new ones)
        feats.__dict__["_bdtopo"] = recs.n
        return feats

    def _hkbuildings(self, key, layer, feats):
        """A Hong Kong buildings layer with the Lands Department's heights and storeys (hkbuildings.py), joined as
        _bdtopo does France's: once its cell's records are here, never waiting for them nor asking for them. Without
        them, asked for or not, the layer is handed out as the map has it; a revisit fault when they were asked for."""
        src = getattr(self, "hkbuildings", None)
        if src is None or layer != "buildings" or feats is None or feats.__dict__.get("_hkbuildings") is not None:
            return feats
        import hkbuildings
        if not hkbuildings.covers(_key(key).bounds()):
            feats.__dict__["_hkbuildings"] = False
            return feats
        recs = src.cached(key)
        if recs is None:
            # (asked for and not here: a build that takes the layer as the map has it is not kept, as with the
            # fallback's cell. A cell no one asked for, the rings of outlines a road tile's walls read, is no fault)
            if src.asked(key):
                revisit.fault(here=True)
            return feats
        try:
            got = hkbuildings.join(feats, recs) if len(feats) else None
        except Exception as e:      # (the map's attributes alone)
            log.warning("hkbuildings join %s: %s: %s", key, type(e).__name__, e)
            got = None
        if got is not None:
            feats.attrs = got       # (one swap: a reader holds either the old attrs or the new ones)
        feats.__dict__["_hkbuildings"] = recs.n
        return feats

    def bdtopo_wait(self, keys, wait=True):
        """A building tile's wait for its French cells' measured buildings (bdtopo.Source.wait: together, bounded;
        wait=False: their downloads started, not waited for). True when they are all here (or none is French); else
        the tile is a revisit fault (built from the map's attributes alone: not kept, built again with them)."""
        src = getattr(self, "bdtopo", None)
        if src is None:
            return True
        ks = [_key(k) for k in keys]
        ok = src.wait(ks) if wait else (not src.prefetch(ks) and src.wait(ks))
        if not ok:
            revisit.fault()
        return ok

    def hkbuildings_wait(self, keys, wait=True):
        """bdtopo_wait for Hong Kong's cells (hkbuildings.Source.wait): a miss is a revisit fault."""
        src = getattr(self, "hkbuildings", None)
        if src is None:
            return True
        ks = [_key(k) for k in keys]
        ok = src.wait(ks) if wait else (not src.prefetch(ks) and src.wait(ks))
        if not ok:
            revisit.fault()
        return ok

    def versions(self, buildings=False):
        """The map data's identity for cache keys; buildings: for a tile that draws buildings, with the OSM building
        years' and colours' builds too ("osmyears": osmyears.identity, "osmcolours": osmcolours.identity, each frozen
        per process; "off" / "none" without one)."""
        if buildings:
            import lod2roofs
            import osmcolours
            import osmyears
            # ("lod2": the measured roofs' shard revisions and builds, lod2roofs.identity: tiles built with another
            # revision's or build's roofs are not served, the review of PR #1577, 2026-12-01)
            return dict(self.versions(), osmyears=osmyears.identity(self), osmcolours=osmcolours.identity(self),
                        lod2=lod2roofs.identity(self))
        import europewalks
        import railtags

        rails = getattr(self, "rail_tags", None)
        lanes = getattr(self, "lane_tags", None)
        v = {"pipeline": VERSION, "overture": self.release, "worldcover": maprasters.WORLDCOVER_RELEASE,
             "canopy": maprasters.CHM_RELEASE, "rails": rails.known() if rails is not None else None,
             "lanes": lanes.known() if lanes is not None else None,
             # (the OSM road tags joined into the roads at their decode: the run's build of the tag shards,
             # "layercake" without one (its version too with standalone paths on); roads 10, R7 of ~/bnge-tests/manifestaudit)
             "osmtags": self.osm_tags_build(network=False),
             "gradesep": (gradesep.VERSION, gradesep.MODE) if gradesep.TUNNELS else None,
             "osmfuel": OSM_POI_VERSION if OSM_FUEL else False}
        if railtags.XSEC_ON:
            v["lane_xsec"] = railtags.xsec_identity()
        st = getattr(self, "station_tags", None)
        if st is not None:                      # (the chargers' capacity and charge points: the weekly build in use)
            v["stations"] = st.known()
        import drivefeat
        dv = drivefeat.identity(self)
        if dv is not None:                      # (the drive shards' build and the border data: keyed only while a
                                                # switch reads them)
            v["drive"] = dv
        if getattr(self, "pmtiles", None) is not None:
            # (the cells from Overture's tiles: their own key, so plans, cell facts and tiles built from them never mix
            # with the parquet cells'; BNGE_MAP_SOURCE=parquet keeps the keys as before)
            v["mapsrc"] = pmtiles.source_key()
            if pmtiles.follows():               # (long roads followed until their bridges have a place: pmtiles.FAR)
                v["follow"] = pmtiles.FOLLOW
        if linz.ON:                             # (New Zealand's LINZ fences and shelter belts: keyed only while on)
            v["linz"] = linz.VERSION
        if roadsmooth.ON:                       # (a key only while on: what is built without it keeps its cache keys)
            v["roadsmooth"] = roadsmooth.VERSION
        import lanesections
        if lanesections.ON:                     # (likewise the merged highways' lane sections, PR #880)
            v["lanesections"] = lanesections.VERSION
        import roads
        v["sidewalk_sides"] = roads.SIDEWALK_SIDES_VERSION
        if not roads.WIDTH_MODEL_ON or not roads.WINDING_ON:    # (the measured default widths' switches: off keyed)
            v["widths"] = (roads.WIDTH_MODEL_ON, roads.WINDING_ON)
        if getattr(self, "nvdb_widths", None) is not None:
            import nvdb_widths
            v["nvdb_widths"] = nvdb_widths.identity()
        import portals
        rock = portals.rock_identity()          # (Norway's bare-rock mouths: keyed only while they are built)
        if rock is not None:
            v["norway_rock"] = rock
        if europewalks.enabled():               # (PR #505's European street edges: the same, keyed only while on)
            v["street_edges"] = europewalks.VERSION
        if levelways.ON:
            v["levelways"] = levelways.VERSION
        if not osmml.ON:                        # (every machine-learned outline kept: keyed only while off)
            v["osm_over_ml"] = False
        v["dem"] = dem_identity()               # (the elevation the plans, facts and tiles are made on: pinned per release)
        import roadz
        if roadz.ON and roadz.DE_ON:            # (Germany's measured decks: the build the lidar answers there are made
            import dedom                        # with, dedom.identity; None while not decided, as the weekly ones)
            v["dedecks"] = dedom.identity(network=False)
        import osmareas
        if osmareas.FIT:                        # (BNE_ROADSYS_AREAS=on: the mapped road areas' build, keyed only while on)
            v["osmareas"] = osmareas.identity(self)
        import roadshape
        import roadsys
        if roadshape.SKEW_627 or roadsys.SKEW:  # (the deck ends' skew reads the bridge inventory's table: its build, keyed
            import nbiskew                      # only while a rule reads it; None: no table this run)
            v["nbiskew"] = nbiskew.identity()
        return v

    def freeze_manifests(self, wait_s=None):
        """The server's main process, before its workers start: the run's build of every weekly dataset decided now
        (pagesdata.Manifest's session: rails, lanes, stations, signs, drive, FRA crossings, the OSM tag / year / colour /
        area archives, the measured roofs' revisions, the tall buildings, the regional scenery), each in a thread of
        its own: the pin on disk at once, a first run's fetched (pagesdata.FETCH_WAIT_S at most, else none for the run). Every process of the run reads
        those (the workers inherit the session's folder), so the tiles, plans and cell facts of one session are of one
        build each, and a first run's are keyed with the builds from its first tile on (versions). Returns a function
        that waits for them (wait_s at most; None: FETCH_WAIT_S and a little): called before the worker processes
        start. (The datasets first asked later, a roof folder or New York's shards, are decided by the first process
        that asks, the same way.)"""
        import pagesdata

        def srcs():
            out = [getattr(self, "rail_tags", None), getattr(self, "lane_tags", None),
                   getattr(self, "station_tags", None), getattr(self, "drive_tags", None)]
            hs = getattr(self, "highway_signs", None)
            out.append(getattr(hs, "tags", None))
            import railtags
            if railtags.ON and self.fetcher is not None:
                out.append(railtags.Shards(self.cache_dir, self.fetcher, "fra"))     # (blockworker's fra.Crossings)
            try:
                tg = self._osm_shards()
                out.append(tg.pages if tg is not None else None)
            except Exception:
                out.append(None)
            import osmareas
            import osmcolours
            import osmyears
            for mod in (osmyears, osmcolours, osmareas) if osmareas.ON else (osmyears, osmcolours):
                try:
                    out.append(mod.shards(self))
                except Exception:
                    out.append(None)
            import roadz
            if roadz.ON and roadz.DE_ON:        # (Germany's measured decks: their build is in versions() too)
                import dedom
                import types
                out.append(types.SimpleNamespace(name="dedecks", frozen=lambda: dedom.manifest().current()))
            roofs = getattr(self, "lod2_roofs", None)
            if roofs is not None and not roofs.local:   # (the measured roofs' revisions: their builds are in the
                import lod2roofs                        # building tiles' key, lod2roofs.identity; a country still on
                import types                            # its rev 1 folder has none there and is not asked)
                for ns in filter(lod2roofs.revised, map(lod2roofs.namespace, lod2roofs.SOURCES)):
                    out.append(types.SimpleNamespace(name=ns, frozen=lambda ns=ns: roofs.build(ns)))
            try:
                import bldhz            # (the horizon ring's tall buildings, the same way)
                tall = bldhz.source(self)
                out.append(tall if isinstance(tall, bldhz.PagesIndex) else None)
            except Exception:
                out.append(None)
            return [x for x in out if x is not None]

        def one(src):
            try:
                if hasattr(src, "frozen"):
                    src.frozen()
                else:
                    src.version()
            except Exception as e:
                log.debug("manifest of %s: %s: %s", getattr(src, "name", src), type(e).__name__, e)

        def regional():
            try:
                import regionaldata
                regionaldata.manifest()
            except Exception as e:
                log.debug("regional manifest: %s: %s", type(e).__name__, e)
        ts = [threading.Thread(target=one, args=(src,), daemon=True, name="manifests") for src in srcs()]
        ts.append(threading.Thread(target=regional, daemon=True, name="manifests"))
        for t in ts:
            t.start()
        t0 = time.monotonic()
        limit = (pagesdata.FETCH_WAIT_S + 5.0) if wait_s is None else wait_s

        def wait():
            for t in ts:
                t.join(max(0.0, limit - (time.monotonic() - t0)))
            late = sum(t.is_alive() for t in ts)
            if late:
                log.warning("weekly data: %d manifest(s) not decided before the workers start", late)
            log.info("weekly data: %s (%.2f s)", " ".join(f"{k}={v}" for k, v in self.weekly_builds().items()),
                     time.monotonic() - t0)
        return wait

    def weekly_builds(self):
        """{dataset: the run's build or None} of the weekly datasets this map data holds (the log line at start)."""
        out = {}
        for k in ("rail_tags", "lane_tags", "station_tags", "drive_tags"):
            t = getattr(self, k, None)
            if t is not None:
                out[t.name] = t.manifest.built
        try:
            out["osmtags"] = self.osm_tags_build(network=False)    # (the roads' OSM tags: joined at the decode)
        except Exception:
            pass
        return out

    def warm_manifests(self):
        """freeze_manifests without waiting (an owner that starts no worker processes)."""
        self.freeze_manifests()

    def _pmt(self, layer):
        """Does this layer come from Overture's tiles (pmtiles.py; BNGE_MAP_SOURCE)?"""
        return getattr(self, "pmtiles", None) is not None and layer in pmtiles.LAYERS

    def _if_good(self, key, layer, arrays):
        return arrays if self._good(key, layer, arrays) else None

    def _good(self, key, layer, arrays):
        """May a stored layer of this cell be used as it is (_mode_ok, _placed)?"""
        return arrays is not None and _mode_ok(layer, arrays) and (not MapData._pmt(self, layer) or _placed(key, layer, arrays))

    @staticmethod
    def layer_name(layer):
        """A layer's name with its own version (LAYER_VERSIONS: "roads.9"), as its cache folder and CIP section."""
        lv = LAYER_VERSIONS.get(layer)
        return layer if lv is None else f"{layer}.{lv}"

    def path(self, key, layer, parquet=False):
        """The cell layer's file. A layer from Overture's tiles has a folder of its own (overture-pmt<FORMAT>): the
        parquet cells (parquet=True: where the parquet path keeps them) are never read for it, nor written over."""
        source, release = _source(layer, self.release)
        if not parquet and MapData._pmt(self, layer):
            source = f"overture-pmt{pmtiles.FORMAT}"
        lv = LAYER_VERSIONS.get(layer)
        name = layer if lv is None else f"{layer}.{lv}"
        return os.path.join(self.cache_dir, "mapdata", f"v{VERSION}", source, release, name,
                            str(key.z), str(key.x), f"{key.y}.npz")

    @contextmanager
    def _key_lock(self, key, layer):
        """One builder per (cell, layer) at a time; the entry goes once nobody holds or waits for it
        (a long drive would otherwise keep a lock for every layer of every cell it passed)."""
        k = (key, layer)
        with self._lock:
            entry = self._locks.get(k)
            if entry is None:
                entry = self._locks[k] = [threading.Lock(), 0]
            entry[1] += 1
        try:
            with entry[0]:
                yield
        finally:
            with self._lock:
                entry[1] -= 1
                if entry[1] == 0:
                    del self._locks[k]

    # --- one layer -------------------------------------------------------------------------------
    def has(self, key, layer):
        """True when the layer's file exists, or its CIP cell is on disk with it (not read: cheap enough for the event
        loop)."""
        if os.path.exists(self.path(key, layer)):
            return True
        r = getattr(self, "cip", None)
        return r is not None and _cip_layer(layer) and r.has_section(_key(key), f"m:{self.layer_name(layer)}")

    def layer_provenance(self, key, layer, wait=False):
        """_layer_provenance, with LINZ among the roads' datasets where its fences and shelter belts are on disk (the
        credits line: CC BY 4.0 asks for the credit where the data is used)."""
        got = self._layer_provenance(key, layer, wait)
        if layer == "roads" and got and str(got.get("id", "")).startswith("overture:") \
                and linz.credited(self.cache_dir, _key(key).bounds()):
            got = dict(got, datasets=list(got.get("datasets") or ()) + [
                {"dataset": linz.CREDIT_DATASET, "license": "CC BY 4.0", "features": 1}])
        return got

    def _layer_provenance(self, key, layer, wait=False):
        """The provenance dict of a cached layer file, None when it is not cached (or has none, or, wait false, not
        read yet: read on a thread of its own, the next ask has it): only that entry of the file is read (np.load is
        lazy per array), and remembered per file (credits.feature_ids asks every second, from the event loop). Never
        fetches."""
        path = self.path(_key(key), layer)
        memo = self.__dict__.setdefault("_prov_memo", {})
        if path in memo:
            return memo[path]
        if getattr(self, "cip", None) is not None:      # (a cell file not built yet is read from its CIP cell)
            self.__dict__.setdefault("_prov_keys", {})[path] = (_key(key), layer)
        if not wait:
            # (a first read, or a file not built yet, off the event loop: on a busy hard disk opening the cell took
            # 5.2 s of the loop, GitHub #1054; the caller asks again a second later)
            self._prov_ask(path)
            return None
        return self._prov_read(path)

    PROV_MISS_S = 30.0      # s before a cell file that was not there is looked for again

    def _prov_read(self, path):
        memo = self.__dict__.setdefault("_prov_memo", {})
        p = None
        try:
            with np.load(path, allow_pickle=False) as z:
                if "provenance" in z.files:
                    p = json.loads(str(z["provenance"]))
        except FileNotFoundError:
            kl = self.__dict__.get("_prov_keys", {}).get(path)
            r = getattr(self, "cip", None)
            if kl is not None and r is not None and _cip_layer(kl[1]) and \
                    r.has_section(kl[0], f"m:{self.layer_name(kl[1])}"):
                got = cip.layer_arrays(r, kl[0], self.layer_name(kl[1]), "background")    # (on disk: no fetch)
                if got is not None and "provenance" in got:
                    p = json.loads(str(got["provenance"]))
                    memo[path] = p
                    return p
            self.__dict__.setdefault("_prov_miss", {})[path] = time.monotonic()
            return None                 # (not remembered: it may be built later)
        except Exception:
            p = None
        if len(memo) > 4096:
            memo.clear()
        memo[path] = p
        return p

    def _prov_ask(self, path):
        """Read path's provenance on the provenance thread (one at a time, newest asks first)."""
        miss = self.__dict__.setdefault("_prov_miss", {})
        if time.monotonic() - miss.get(path, -1e9) < self.PROV_MISS_S:
            return
        with self.__dict__.setdefault("_prov_lock", threading.Lock()):
            queue = self.__dict__.setdefault("_prov_queue", [])
            if path in queue:
                return
            queue.append(path)
            if self.__dict__.get("_prov_thread") is None:
                t = threading.Thread(target=self._prov_loop, name="mapdata provenance", daemon=True)
                self.__dict__["_prov_thread"] = t
                t.start()

    def _prov_loop(self):
        while True:
            with self.__dict__["_prov_lock"]:
                queue = self.__dict__["_prov_queue"]
                if not queue:
                    self.__dict__["_prov_thread"] = None
                    return
                path = queue.pop()
            try:
                self._prov_read(path)
            except Exception:
                pass

    def _load(self, path):
        """A layer file's arrays, or None when it is missing or unreadable (truncated, a damaged
        deflate stream, another layout): a miss, rebuilt and written again."""
        def read():
            with np.load(path, allow_pickle=False) as z:
                return {k: z[k] for k in z.files}
        try:
            arrays = staging.read_held(read)
        except FileNotFoundError:
            return None
        except Exception as e:      # zipfile.BadZipFile, zlib.error, ValueError, EOFError, OSError...
            log.warning("mapdata: unreadable %s (%s: %s): rebuilding it", path, type(e).__name__, e)
            return None
        if "provenance" not in arrays:
            log.warning("mapdata: %s has no provenance record: rebuilding it", path)
            return None
        return arrays

    def _store(self, path, arrays):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp.npz"
        _savez_deflated(tmp, arrays, STORE_LEVEL)
        staging.replace_cached(tmp, path)

    def _build(self, key, layer, kind):
        """(content arrays, provenance record or None) of one layer, from the sources (or their CIP cell: the same
        arrays)."""
        if getattr(self, "cip", None) is not None and _cip_layer(layer):
            got = cip.layer_arrays(self.cip, key, self.layer_name(layer), kind)
            if MapData._good(self, key, layer, got):
                if cip.DIRECT:
                    # An evicted record can still have decoded arrays in RAM.
                    # A saved area needs a durable copy in that case.
                    arch = self.cip.opened()
                    if arch is not None and arch.cached((key.z, key.x, key.y)):
                        return _FromCIP(got)
                return got
        if layer in VECTOR_LAYERS:
            # the roads' OpenStreetMap tag shard tile is fetched alongside Overture's (each half a fresh cell's wait),
            # not waited for: the file is Overture's alone, the tags are joined at its decode (_osm_join), which reads
            # the tile this started (or asks for it again)
            osm = self._osm_pool().submit(self._osm_warm, key, kind) if layer == "roads" else None
            feats = fell = None
            if self._pmt(layer) and getattr(self, "bnwt", None) is not None and layer in bnwt.LAYERS:
                feats, sources = self._bnwt_query(layer, key, kind, bnwt.PMT)
                if feats is not None and not self._good(key, layer, dict(_layer_arrays(feats), provenance="null")):
                    feats = None        # (a long road cut short: from the tiles, followed on)
            followed = False
            if self._pmt(layer) and feats is None:
                try:
                    feats, sources = self.pmtiles.query(layer, key, kind)
                    followed = layer == "roads" and pmtiles.follows()
                except Exception as e:      # (any: the parquet files have the same layer, slower)
                    if refusal_raises(e, kind):
                        if osm is not None:
                            osm.cancel()
                        raise               # (a prefetch the hosts had no room for: as the parquet path's)
                    fell = e
                    _fell.on = True         # (layer_arrays: what follows is the fallback's, kept STAND_IN_S)
                    log.warning("mapdata %s %s: Overture's tiles failed (%s: %s): from its parquet files", key, layer,
                                type(e).__name__, e)
            if fell is not None:
                # what is built from the parquet cell is not kept (revisit) and the cell is stored with the parquet
                # ones (layer_arrays): the two sources never share a file or a cache key. (A pre-download builds
                # nothing: its fault, in a thread no build's scope covers, would fault every build running now)
                if kind != "predownload":
                    revisit.fault()
                got = self._load(self.path(key, layer, parquet=True))
                if got is not None:
                    if osm is not None:
                        osm.cancel()
                    got["_fallback"] = np.array(True)
                    return got
            if feats is None and fell is None and not self._pmt(layer) and getattr(self, "bnwt", None) is not None \
                    and layer in bnwt.LAYERS:
                feats, sources = self._bnwt_query(layer, key, kind, "parquet")
            if feats is None:
                feats, sources = self.overture.query(layer, key, kind)
            ox, oy = mapcells.owner(feats.attrs.get("cx", np.zeros(0)), feats.attrs.get("cy", np.zeros(0)), key.z)
            feats.own = (ox == key.x) & (oy == key.y)
            if feats.clipped is not None:
                # a polygon cut to the cell is this cell's piece of it: each piece is built where it
                # lies (the pieces of all cells make the whole polygon), not only in the bbox-centre cell
                feats.own |= feats.clipped
            arrays = _layer_arrays(feats)
            prov = overture.sources_provenance(THEME_OF[layer], self.release, sources) if len(feats) else None
            if prov is not None and self._pmt(layer):
                prov["format"] = "parquet" if fell is not None else "pmtiles"
                if followed:
                    prov["follow"] = pmtiles.FOLLOW
            if fell is not None:
                arrays["_fallback"] = np.array(True)
        elif layer == "landcover":
            r = self.rasters.worldcover(key, kind)
            arrays = _layer_arrays(r)
            prov = dict(WORLDCOVER, files=r.files) if r.files else None
        else:
            r = self.rasters.canopy(key, kind)
            r, bc_files = self.rasters.bc_canopy(key, r)
            arrays = _layer_arrays(r)
            prov = dict(CANOPY, files=r.files) if r is not None else None
            if bc_files:
                prov = dict(LIDAR_CANOPY, files=r.files, also=CANOPY["id"])
        arrays["provenance"] = np.array(json.dumps(prov, sort_keys=True))
        return arrays

    def _bnwt_query(self, layer, key, kind, source="parquet"):
        """(Features, sources) of the layer from the prebaked tiles (bnwt.py) as source gives them (Overture's tiles:
        bnwt.PMT, else "parquet"), (None, None) when they cannot say (the source itself then: the same content)."""
        try:
            return self.bnwt.query(layer, key, kind, source)
        except DEFERRED as e:
            if refusal_raises(e, kind):
                raise                       # (a prefetch the hosts had no room for: as the parquet path's)
        except bnwt.Unavailable as e:
            log.debug("mapdata %s %s: no prebaked tile (%s): from the parquet files", key, layer, e)
        except Exception as e:              # (any: the parquet files have the same layer)
            log.warning("mapdata %s %s: prebaked tile failed (%s: %s): from the parquet files", key, layer,
                        type(e).__name__, e)
        self.bnwt.stats["fallbacks"] += 1
        return None, None

    def _osm_pool(self):
        with self._lock:
            if getattr(self, "_osm_ex", None) is None:
                self._osm_ex = ThreadPoolExecutor(OSM_THREADS, thread_name_prefix="osmtags")
            return self._osm_ex

    def _osm_shards(self):
        """The weekly OSM road tag shards (osmtagshards.py), None when off."""
        import osmtagshards
        if not osmtagshards.ON or self.fetcher is None:
            return None
        with self._lock:
            if getattr(self, "osm_shards", None) is None:
                self.osm_shards = osmtagshards.TagShards(self.cache_dir, self.fetcher)
            return self.osm_shards

    def _osm_tile(self, key, kind):
        """The decoded tag shard tile of cell key (osmtagshards.TagShards.tile; None: no tagged highway there), or
        False when the shards cannot answer (off, not published, unreachable, damaged: the Layercake file instead).
        A prefetch the host had no room for is raised (DEFERRED), as the Layercake path's; on demand the Layercake
        file is asked instead."""
        import osmtagshards
        shards = self._osm_shards()
        if shards is None or key.z != mapcells.ZOOM:
            return False
        try:
            return shards.tile(key, kind)
        except osmtagshards.NotInUse:
            return False                # (none published, or off)
        except Exception as e:
            if refusal_raises(e, kind) or executor_closed(e):
                raise
            shards.down(e)
            return False

    def osm_tags_warm(self, kind="prefetch"):
        """Worker thread: the tag shards' manifest and archive head read once at the start (two small reads, kept on
        disk for every process), so a fresh place's first cell waits only for its leaf directory and tile."""
        shards = self._osm_shards()
        got = shards.manifest() if shards is not None else None
        if got is not None:
            for part in got[1].get("_parts", ()):      # (each archive part's head: head() takes a part, not the
                shards.head(got[0], part, kind)        # manifest, which failed with KeyError: 3 at every start)

    def _layercake(self):
        import osmtags
        with self._lock:
            if getattr(self, "osmtags", None) is None:
                self.osmtags = osmtags.OsmTags(self.raw_dir, self.fetcher)
            return self.osmtags

    # --- the OSM road tags joined at the decode (roads 10: the layer file is Overture's alone) ------------------------
    def osm_tags_on_disk(self, key):
        """Is road cell key's OSM tag tile of the run's shards on disk (no network)? True when the run reads no shards
        (off, none published for it: the Layercake file, read by the decode itself), False while that is not known."""
        import osmtagshards
        key = _key(key)
        sh = self._osm_shards()
        if sh is None or key.z != mapcells.ZOOM:
            return True
        built = sh.build_in_use(network=False)
        if built is None:
            return False
        if not built:
            return True
        try:
            return sh.on_disk(built, key)
        except (OSError, KeyError, TypeError) as e:     # (a manifest of another layout: fetched again)
            log.debug("osmtags on disk %s: %s: %s", key, type(e).__name__, e)
            return False

    def osm_tags_predownload(self, key):
        """A saved area's road cell's OSM tag tile (the run's weekly shards: on disk for the roads' decode, offline too)
        fetched at "predownload" (areas.py "osmtags": its own step, as France's measured buildings). Raises its
        source's errors, and RuntimeError when the run's shards cannot be read now (the area counts the cell short
        and asks again later: GitHub #1573 review, a tag host down left the cell done without its tags). Nothing when
        the run reads no shards."""
        import osmtagshards
        key = _key(key)
        sh = self._osm_shards()
        if sh is None or key.z != mapcells.ZOOM:
            return
        built = sh.build_in_use(network=True)
        if not built:
            return
        try:
            sh.tile(key, "predownload")
        except osmtagshards.NotInUse:
            # (a build in use for the run, its shards unreachable a moment ago: no FetchError made here, it would
            # fault every live build of the process from the areas thread)
            raise RuntimeError(f"OpenStreetMap road tags ({sh.LABEL}) not reachable now") from None

    def _osm_warm(self, key, kind):
        """Pool thread (_build): cell key's tag shard tile read into memory and onto disk while Overture's cell is
        fetched (the decode's join then waits on nothing); nothing raised: the join asks again."""
        try:
            self._osm_tile(key, kind)
        except Exception as e:
            log.debug("osmtags warm %s: %s: %s", key, type(e).__name__, e)

    def osm_tags_build(self, network=True):
        """The OSM road tags' build this run joins into the roads (versions()' "osmtags", so in every key made of the
        joined roads): the weekly tag shards' build of the run (pagesdata's session: one build for every process of a
        server run), "layercake" when the run has none (BNE_OSMTAGS_SHARDS=off, none published, a first run that had
        no answer, a manifest this cannot read: the Layercake file then), "none" without a fetcher. None while not
        known yet (network false: not decided, none pinned). With standalone paths on (their lamps follow `lit` way by
        way) the Layercake file is named by its version, "layercake:<etag>", None until one is in use."""
        if self.fetcher is None:
            return "none"
        sh = self._osm_shards()
        built = sh.build_in_use(network) if sh is not None else ""
        if built != "":
            return built
        import standalonepaths
        return self._layercake().known_build() if standalonepaths.enabled() else "layercake"

    def _osm_read(self, key, kind):
        """Read the tags, extra ways, geometry callback and identity from the same source."""
        import osmtags
        empty = ({}, [], lambda need: {}, "none")
        if self.fetcher is None:
            return empty
        bounds = key.bounds()
        t = self._osm_tile(key, kind)
        if t is not False:
            tags, ways = osmtags.from_tile(t, bounds)
            built = self._osm_shards().pages.built
            return tags, ways, lambda need: osmtags.geometry_from_tile(t, bounds, need), built
        try:
            import standalonepaths
            source = self._layercake()
            (tags, ways), etag, remote = source.versioned_cell(bounds, kind)
            return tags, ways, lambda need: source.highway_geometry(bounds, kind, need, remote=remote), \
                "layercake:" + etag if standalonepaths.enabled() else "layercake"
        except Exception as e:
            if refusal_raises(e, kind) or executor_closed(e):
                raise
            log.warning("mapdata: OSM road tags of %s: %s: %s", key, type(e).__name__, e)
            return empty

    def _osm_join(self, key, f, kind, ident=_ASK):
        """(f with cell key's OpenStreetMap road tags joined as the cell's build joined them before roads 10: the
        raceways and busways appended, the tags joined, the one-way ends moved, `own` of the appended ways, the
        columns in the order a cell file's decode gives; ok; geometry moved). ok: the tags are the run's build's
        (ident: osm_tags_build(), asked here when not given); else (the shards unreachable a moment ago, the Layercake
        file standing in or failing too) the layer is a stand-in for the player's view: nothing kept is made of it
        (_decoded_layer marks it). f is changed in place and returned (or the appended copy)."""
        import mapgeom as mg
        import oneway_joins
        import osmtags
        if ident is _ASK:
            ident = self.osm_tags_build()
        deferred = False
        try:
            tags, ways, geometry, src = self._osm_read(key, kind)
        except DEFERRED:
            # (a prefetch's / background read's tile the host had no room for: the layer without tags, a stand-in,
            # decoded again after STAND_IN_S; the file is there, the read is not refused for want of its tags)
            tags, ways, geometry, src = {}, [], (lambda need: {}), "none"
            deferred = True
        if ident is None:
            ident = self.osm_tags_build(network=False)  # first Layercake read established its ETag
        if joinwit.ON and not self.MEASURING:   # (the builder's witness, tq557: what this join reads, before osmtags.join changes it)
            self._osm_witness(key, tags, ways, geometry, src, ident, deferred)
        n0 = len(f)
        # (as _build joined them before roads 10: busways first, "osm-busway-..." sorting before "osm-raceway-...", as
        # mapgeom.concat requires; a way with no highway tag a raceway; then the tags, then the one-way ends)
        for cls, build in (("busway", osmtags.busway_features), ("raceway", osmtags.raceway_features)):
            picked = [w for w in ways if str(w.get("highway") or "raceway") == cls]
            if picked:
                f = mg.concat(f, build(picked))
        osmtags.join(f, tags, geometry, own_ways=not self.MEASURING)
        orig = f.lonlat
        if len(f) == n0 and orig is not None:
            # (oneway_joins moves ends in place: a copy of the caller's lonlat, never its arrays, which a mirror's
            # read-only view may be, or arrays the caller keeps, a CIP section's, the builder's)
            f.lonlat = np.array(orig, np.float64)
        moved = oneway_joins.apply(f) > 0
        if not moved and len(f) == n0:
            f.lonlat = orig                 # (no end moved: the caller's own, a mirror's shared mapping, not a copy)
        moved = moved or len(f) != n0
        key = _key(key)
        if len(f) != n0:                # (raceways / busways appended: their owner as _build's own rule)
            ox, oy = mapcells.owner(f.attrs.get("cx", np.zeros(0)), f.attrs.get("cy", np.zeros(0)), key.z)
            own = (ox == key.x) & (oy == key.y)
            if f.clipped is not None:
                own |= f.clipped
            f.own = own
        f.attrs = {k: f.attrs[k] for k in sorted(f.attrs)}     # (from_arrays' order: a stored file's decode)
        f.rules = {k: f.rules[k] for k in sorted(f.rules)}
        f.__dict__["_osm_built"] = src
        return self._ruled(f), src == ident, moved

    @staticmethod
    def _osm_witness(key, tags, ways, geometry, src, ident, deferred):
        """joinwit's osmtags part of cell key's join: osm_join_digest of the read (as osm_tags_slice takes it), via
        its source; None (not good) when the read was deferred or not the run's build (a stand-in: nothing made from
        it is kept, its line ignored). The run's read whose digest cannot be taken (its geometry unreadable here,
        though the join may never ask for it and be made): the cell's context poisoned, since a plan of that decode
        could be kept with no record of what it read (Codex impl r1 P2-C)."""
        d = None
        if not deferred and src == ident:
            try:
                d = osm_join_digest(tags, ways, geometry(None))
            except Exception as e:
                log.debug("joinwit osmtags %s: %s: %s", key, type(e).__name__, e)
                joinwit.poison("osmtags_witness", key)
        joinwit.note(key, "osmtags", d, src)

    def roads_joined_arrays(self, key, arrays, kind="demand"):
        """(cell key's roads layer file arrays with its OSM road tags joined as the decode joins them, as the file
        held them before roads 10: what the quality counts and the CIP builder's lane slices read; ok: of the run's
        build, _osm_join)."""
        key = _key(key)
        f = mapgeom.Features.from_arrays("roads", {k: v for k, v in arrays.items()
                                                   if k not in ("provenance", "en.local")}, "")
        f, ok, _moved = self._osm_join(key, f, kind)
        out = _layer_arrays(f)
        if "provenance" in arrays:
            out["provenance"] = arrays["provenance"]
        return out, ok

    def osm_tags_source(self):
        """decisions' view of the run's OSM road tags (weekly_sources' "osmtags"): known() and cell_slice()."""
        return _OsmTagsSource(self)

    def osm_tags_slice(self, key, fetch=True):
        """The digest (32 hex) of what a join of cell key reads of the run's OSM road tags (decisions' weekly slices:
        the cell's tags, raceways and busways, and the lane geometry of its motorways, as _osm_read gives them), or
        None: not to be had from the run's build (fetch false: not in this process's memory)."""
        import osmtags
        ident = self.osm_tags_build(network=fetch)
        key = _key(key)
        bounds = key.bounds()
        if fetch:
            try:
                tags, ways, geometry, src = self._osm_read(key, "demand")
            except Exception as e:
                log.debug("osmtags slice %s: %s: %s", key, type(e).__name__, e)
                return None
            if ident is None:
                ident = self.osm_tags_build(network=False)
            if src != ident:
                return None
            geom = geometry(None)
        else:
            if ident is None:
                return None
            sh = self._osm_shards()
            if sh is None or ident != sh.pages.built:
                return None
            found, t = sh.cached_tile(key)
            if not found:
                return None
            tags, ways = osmtags.from_tile(t, bounds)
            geom = osmtags.geometry_from_tile(t, bounds, None)

        return osm_join_digest(tags, ways, geom)

    def osm_fuel_path(self, key):
        return os.path.join(self.raw_dir, "osmfuel_cells", f"v{OSM_POI_VERSION}", f"{_key(key)}.json")

    def osm_fuel_cached(self, key):
        """The cell's OpenStreetMap fuel stations (osmfuel.OsmFuel.cell rows) as fetched by osm_fuel_fetch, or None when
        not fetched yet: the road tiles' workers only read them, never wait for them (the server fetches them in the
        background and sends the tiles again: earthd Server.osm_fuel_want). [] when off."""
        if not OSM_FUEL:
            return []
        try:
            with open(self.osm_fuel_path(key), encoding="utf-8") as f:
                rows = json.load(f)
        except (OSError, ValueError):
            rows = cip.side_json(getattr(self, "cip", None), "f:osmfuel", _key(key))   # (the build's rows: CIP on)
            if rows is None:
                return None
        for r in rows:
            r["bbox"] = tuple(r["bbox"])
        return rows

    def osm_fuel_fetch(self, key, kind="prefetch"):
        """Worker thread: the cell's OpenStreetMap fuel stations fetched (osmfuel.py) and kept on disk (none too: the
        cell is not asked again); [] when off or without a fetcher. The source's errors are raised (asked again)."""
        import osmfuel
        if not OSM_FUEL or self.fetcher is None:
            return []
        with self._lock:
            if getattr(self, "osmfuel", None) is None:
                self.osmfuel = osmfuel.OsmFuel(self.raw_dir, self.fetcher)
        if not osmfuel.budget_ok(self.fetcher):         # (the road tags first: the host's budget is shared)
            raise osmfuel.OverShare(f"OSM fuel: past {osmfuel.OSM_FUEL_SHARE:.0%} of {osmfuel.HOST}'s daily budget")
        rows = self.osmfuel.cell(_key(key).bounds(), kind)
        self._osm_fuel_store(key, rows)
        self._osm_fuel_prune(kind)
        return rows

    def osm_fuel_fetch_many(self, keys, kind="demand"):
        """osm_fuel_fetch of every cell of keys not on disk, in one scan (osmfuel.OsmFuel.cells_many: the same rows;
        tools/build_cip.py's z10 units). Returns the number of cells fetched."""
        import osmfuel
        if not OSM_FUEL or self.fetcher is None:
            return 0
        keys = [_key(k) for k in keys if not os.path.exists(self.osm_fuel_path(k))]
        if not keys:
            return 0
        with self._lock:
            if getattr(self, "osmfuel", None) is None:
                self.osmfuel = osmfuel.OsmFuel(self.raw_dir, self.fetcher)
        if not osmfuel.budget_ok(self.fetcher):
            raise osmfuel.OverShare(f"OSM fuel: past {osmfuel.OSM_FUEL_SHARE:.0%} of {osmfuel.HOST}'s daily budget")
        for k, rows in zip(keys, self.osmfuel.cells_many([k.bounds() for k in keys], kind)):
            self._osm_fuel_store(k, rows)
        self._osm_fuel_prune(kind)
        return len(keys)

    def _osm_fuel_store(self, key, rows):
        path = self.osm_fuel_path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rows, f)
        os.replace(tmp, path)

    def _osm_fuel_prune(self, kind):
        import osmfuel
        now = time.monotonic()
        if now - getattr(self, "_osm_pruned", -1e9) >= osmfuel.PRUNE_EVERY_S and hasattr(self.osmfuel, "version"):
            self._osm_pruned = now                  # (its blocks under a cap)
            _, remote = self.osmfuel.version(kind)
            osmfuel.prune_blocks(remote.cache_dir, remote.size)

    def osm_fuel_warm(self, kind="prefetch"):
        """Worker thread: the OSM fuel file's version and row-group index read once (3 requests, 5 MB, about 1 s the
        first time a version: at the server's start, so no cell waits for it)."""
        import osmfuel
        if not OSM_FUEL or self.fetcher is None:
            return
        with self._lock:
            if getattr(self, "osmfuel", None) is None:
                self.osmfuel = osmfuel.OsmFuel(self.raw_dir, self.fetcher)
        self.osmfuel.warm(kind)

    def layer_arrays(self, key, layer, kind="demand", together=()):
        """(arrays, hit) of one cell's layer: from the cache, or built and cached. A StandIn (a dict) when the tiles
        failed and these are the parquet cell's, stored or built now, with or without a provenance record
        (_decoded_layer marks the layer); that fallback's outcome, its arrays or its error, kept STAND_IN_S
        (_stand_in_get)."""
        if layer not in ALL_LAYERS:
            raise ValueError(f"unknown map layer {layer!r}; choose from {', '.join(ALL_LAYERS)}")
        key = _key(key)
        path = self.path(key, layer)
        arrays = self._mirror_load(path)
        if self._good(key, layer, arrays):
            return arrays, True
        arrays = self._load(path)
        if self._good(key, layer, arrays):
            return self._mirrored(key, layer, path, arrays), True
        if getattr(self, "cip", None) is not None and _cip_layer(layer):
            # (CIP on: the cell's arrays from its CIP cell as they are, ~ms; no cell file, no mirror: the CIP cell is
            # the copy on disk)
            got = cip.layer_arrays(self.cip, key, self.layer_name(layer), kind, together)
            if self._good(key, layer, got):     # (a CIP built with LidarBC's blend: from the sources)
                return got, True
            if got is not None and _mode_ok(layer, got):
                arrays = got
        # (a roads cell with a long road cut short, _placed: what is used where the tiles cannot be read now)
        short = arrays if arrays is not None and _mode_ok(layer, arrays) else None
        # (the tiles failed less than STAND_IN_S ago: the fallback's outcome again, a stand-in still; the tiles' file,
        # once there, is read above before this)

        def kept():
            """_stand_in_get's, and for its kept error the road cut short, as at the first failure (below)."""
            try:
                return self._stand_in_get(path, kind)
            except Exception:
                if short is None:
                    raise
                return short                # (the fault is said there)
        got = kept()
        if got is not None:
            return got, False
        with self._key_lock(key, layer):
            # another thread, or another of the server's processes (xproc), built it meanwhile
            arrays, mine = xproc.once(path + ".lock", lambda: self._if_good(key, layer, self._load(path)), BUILD_WAIT_S, kind)
            if arrays is not None:
                self._stand_in_drop(path)
                return self._mirrored(key, layer, path, arrays), True
            try:
                got = kept()        # (another thread's fallback while this one waited)
                if got is not None:
                    return got, False
                _fell.on = False
                try:
                    arrays = self._build(key, layer, kind)
                except Exception as e:
                    bare = _bare_error(e) if _fell.on and kind in _FALLBACK_KINDS and _keeps(e) else None
                    if bare is not None:
                        self._stand_in_put(path, None, bare, kind)     # (the fallback failed too, lastingly: kept too)
                    if short is not None and not refusal_raises(e, kind):
                        revisit.fault()             # (nothing built from it is kept)
                        return short, False
                    raise
                finally:
                    fell, _fell.on = _fell.on, False
                if isinstance(arrays, _FromCIP):
                    self._stand_in_drop(path)
                    return dict(arrays), True
                if arrays.pop("_fallback", None) is not None:
                    # (the tiles failed: the parquet cell, kept with the parquet ones; asked of the tiles again next
                    # time it is not in memory and STAND_IN_S has passed)
                    ppath = self.path(key, layer, parquet=True)
                    if not os.path.exists(ppath):
                        self._store(ppath, arrays)
                    got = StandIn(self._mirrored(key, layer, ppath, arrays))
                    since = self._stand_in_put(path, got, None, kind) if fell and kind in _FALLBACK_KINDS else None
                    if since is not None:
                        return _fresh(got, since), False    # (the kept arrays never handed out: no caller changes them)
                    return got, False
                self._store(path, arrays)
                self._stand_in_drop(path)
            finally:
                if mine:
                    xproc.release(path + ".lock")
            return self._mirrored(key, layer, path, arrays), False

    def _stand_in_get(self, path, kind):
        """The fallback's kept outcome for the tiles' path (STAND_IN_S): a fresh StandIn of its arrays, or its error
        raised; None when there is none (or it is old, then dropped, or kind would not fall back, or it is an error
        a less urgent read had: this one tries the sources itself). A revisit fault each time, as _build's own when the
        tiles failed: nothing built from it is kept."""
        if kind not in _FALLBACK_KINDS:
            return None
        with self._mem_lock:
            got = self.__dict__.get("_stand_ins", {}).get(path)
            if got is None:
                return None
            if time.monotonic() - got[0] >= STAND_IN_S:     # (>=: as _stand_in_stale, a coarse clock reads 0.0)
                self._stand_ins_bytes -= self._stand_ins.pop(path)[3]
                return None
            if got[2] is not None and xproc.KIND_RANK.get(kind, 1) < xproc.KIND_RANK.get(got[4], 1):
                return None
            self._stand_ins.move_to_end(path)
            self._cell_stats["stand_in_hits"] = self._cell_stats.get("stand_in_hits", 0) + 1
        revisit.fault()
        if got[2] is not None:
            err = _bare_error(got[2])
            raise err if err is not None else got[2].with_traceback(None)    # (copied once already: alike)
        return _fresh(got[1], got[0])

    def _stand_in_put(self, path, arrays, err, kind="demand"):
        """Keep the fallback's outcome for path, of a read of kind: StandIn arrays, or the error it raised (STAND_IN_MB,
        STAND_IN_N).
        The monotonic time it is kept from, None when not kept (larger than STAND_IN_MB alone)."""
        if "_stand_ins" not in self.__dict__:
            return None
        n = _resident(arrays) if arrays is not None else 0
        if n > STAND_IN_MB * 1e6:
            return None
        now = time.monotonic()
        with self._mem_lock:
            old = self._stand_ins.pop(path, None)
            if old is not None:
                self._stand_ins_bytes -= old[3]
            for p in [p for p, v in self._stand_ins.items() if now - v[0] >= STAND_IN_S]:
                self._stand_ins_bytes -= self._stand_ins.pop(p)[3]
            self._stand_ins[path] = (now, arrays, err, n, kind)
            self._stand_ins_bytes += n
            while len(self._stand_ins) > 1 and (self._stand_ins_bytes > STAND_IN_MB * 1e6
                                                or len(self._stand_ins) > STAND_IN_N):
                self._stand_ins_bytes -= self._stand_ins.popitem(last=False)[1][3]
        return now

    def _stand_in_drop(self, path):
        """The tiles' file is there: the fallback's kept outcome for it is not served again."""
        with self._mem_lock:
            got = self.__dict__.get("_stand_ins", {}).pop(path, None)
            if got is not None:
                self._stand_ins_bytes -= got[3]

    # --- the uncompressed mirror (MIRROR_MB) ---------------------------------------------------
    def _mirror_dir(self, path):
        rel = os.path.relpath(path, os.path.join(self.cache_dir, "mapdata"))
        return os.path.join(self.cache_dir, "mapdata-mirror", rel[:-4])

    @staticmethod
    def _stamp(path):
        st = os.stat(path)
        return f"{st.st_size} {st.st_mtime_ns}"

    def _mirror_load(self, path):
        """The mirrored arrays of a layer file (the large ones memory-mapped), or None (none, or not of this file)."""
        if MIRROR_MB <= 0:
            return None
        d = self._mirror_dir(path)
        try:
            with open(os.path.join(d, "ok")) as fh:
                stamp, names = fh.readline().rstrip("\n"), fh.read().split("\n")
            if stamp != self._stamp(path):
                return None
            if names and names[0] == PACK_MARK:
                out = _unpack(os.path.join(d, PACK_FILE), json.loads(names[1]))
                if not str(out.get("provenance", "")):
                    # (a pack of the right size with only zeros in it, beside a whole "ok": a power cut before the data
                    # reached the disk. Every build of the cell failed on its empty provenance record)
                    log.warning("mapdata mirror: %s is empty: made again", d)
                    return None
            else:                   # (a mirror written before the pack: one .npy per array)
                out = {}
                for n in names:
                    if not n:
                        continue
                    f = os.path.join(d, n + ".npy")
                    big = os.path.getsize(f) > MIRROR_SMALL
                    a = np.load(f, mmap_mode="r" if big else None, allow_pickle=False)
                    out[n] = np.asarray(a)      # (a plain view of the mapping: np.memmap's Python hooks ran on every slice)
                if os.name != "nt":     # packed for the next read (Windows: files mapped by another process stay)
                    self._repack(d, stamp, out)
                    return out
            os.utime(os.path.join(d, "ok"))         # (read: the last to go)
            return out
        except (OSError, ValueError, EOFError, KeyError, IndexError, TypeError):
            return None

    def _repack(self, d, stamp, arrays):
        """An old mirror folder (one .npy per array) written again as a pack (PACK_FILE), in place."""
        try:
            with _MirrorTmp(d) as t:    # (the old folder moved aside, never deleted here: _MirrorTmp.publish)
                with t.open(PACK_FILE) as fh:
                    header, size = _pack(fh, arrays)
                with t.open(_MARK, text=True) as fh:
                    fh.write(stamp + "\n" + PACK_MARK + "\n" + json.dumps(header) + "\n")
                published = t.publish()
            if published:               # (the old folder now an aside: its sweep waits on growth, Codex r4 P2)
                self._mirror_note(size)
        except (OSError, ValueError) as e:
            log.debug("mapdata mirror %s: not packed: %s", d, e)

    def _mirrored(self, key, layer, path, arrays):
        """arrays written to the mirror and read back from it (memory-mapped), or as they are when it cannot be."""
        if MIRROR_MB <= 0 or "provenance" not in arrays:
            return arrays
        # Raster NPZs are already local. Avoid publishing another uncompressed
        # copy (especially canopy) on first use. Existing mirrors still load.
        if cip.DIRECT and getattr(self, "cip", None) is not None and (
                layer in RASTER_LAYERS or (layer == "roads" and staging.ADAPTIVE)):
            # The joined roads already have their own cross-process cache.
            # Avoid a second, uncompressed mirror of the raw NPZ as well.
            return arrays
        d = self._mirror_dir(path)
        full = dict(arrays)
        try:
            if layer in VECTOR_LAYERS and "lonlat" in full and "en.local" not in full:
                f = mapgeom.Features.from_arrays(layer, {k: v for k, v in full.items() if k != "provenance"}, "")
                lat_c, lon_c = key.center()
                full["en.local"] = f.localize(geodesy.EnuFrame(lat_c, lon_c, 0.0)).en
            stamp = self._stamp(path)
            # (an old folder there (another file's, or another process's the same) moved aside whole, never deleted by
            # a writer: the root process's pruner sweeps it; refused (a pack still mapped on Windows): the old folder
            # stays whole with its ok, counted, our tmp dropped)
            with _MirrorTmp(d) as t:
                with t.open(PACK_FILE) as fh:
                    header, size = _pack(fh, full)
                with t.open(_MARK, text=True) as fh:
                    fh.write(stamp + "\n" + PACK_MARK + "\n" + json.dumps(header) + "\n")
                published = t.publish()
            if published:
                self._mirror_note(size)
        except (OSError, ValueError) as e:
            log.debug("mapdata mirror %s: %s", d, e)
            return arrays
        got = self._mirror_load(path)
        return got if got is not None else arrays

    def _mirror_note(self, nbytes):
        """Count what this process published to the mirror (tq1660 design 2). A pool worker (a process with a
        parent) only signals it to its root process (_signal: one byte appended to mapdata-mirror/.grew per MiB; a
        worker never walks or deletes in the mirror). A root process (earthd's main, a tool, the CLI) gives it to its
        cache dir's pruner (_Pruner: one daemon thread, the only code that unlinks in the mirror), started here
        when no host started it (AUTO_PRUNE; every pool host calls start_pruner itself: its main may never write)."""
        if MIRROR_MB <= 0:
            return
        import multiprocessing
        if multiprocessing.parent_process() is not None:
            _signal(os.path.join(self.cache_dir, "mapdata-mirror"), nbytes)
            return
        _pruner_note(self.cache_dir, nbytes)

    # --- cells -----------------------------------------------------------------------------------
    def cell_stats(self):
        """Process-wide counters. Durations aggregate overlapping threads, not critical-path/CPU time."""
        with self._mem_lock:
            return dict(self._cell_stats)

    def _decoded_layer(self, key, layer, kind, frame, token=None, remember=True, v0=None, together=()):
        """Load and publish one decoded layer for all its callers. No neighbor discovery is run here:
        hooks are attached only, and no cache lock is held across I/O, decoding or tag joins. v0: the versions() of
        the reader it is decoded for (a roads layer, _cell_submit): one whose join builds (_joins) are not the run's
        when it ends is that reader's stand-in, stamped v0, and is not stored or kept (rule G, tq503)."""
        k = (str(key), layer)
        # (the decode's own memo scope, tq510 S5-b: an answer read in it that holds only for a while (revisit.expires,
        # its pool task's too) sets its until, never the thread's fault count; a roads layer made on one is treated as
        # one made short: not stored (_dec_store), marked a stand-in. local: it covers no thread, revisit._uncovered)
        rd = revisit.begin()
        rd.local = True
        wc = None           # (the builder's witness context of a roads decode, joinwit: closed below or on a raise)
        try:
            t0 = time.perf_counter()
            read_faults, read_lidar = revisit.thread_faults(), revisit.thread_lidar_faults()
            st0 = self.layer_stamp(key, layer) if layer in STAMPED_LAYERS else None
            cip_stamp = None
            if layer == "roads" and getattr(self, "cip", None) is not None:
                import plancache
                if plancache.CIP_PLANS:
                    cip_stamp = self._dec_stamp(layer, str(key))
            # A prepared roads layer carries its source summary. Validate
            # the ordinary join key and neighbours before skipping the raw
            # section. Local files, old packs and misses keep the normal path.
            ready = None
            if staging.ADAPTIVE and cip_stamp and cip_stamp.startswith("cip "):
                import cipfacts
                ready = cipfacts.prejoined(self, key, cip_stamp)
            if ready is not None:
                f, prov, nb = ready
                fallback, hit, since = False, True, None
                t1 = time.perf_counter()
            else:
                if together:
                    arrays, hit = self.layer_arrays(key, layer, kind, together)
                else:
                    arrays, hit = self.layer_arrays(key, layer, kind)
                t1 = time.perf_counter()
                fallback = isinstance(arrays, StandIn)
                since = getattr(arrays, "since", None) if fallback else None
                arrays = dict(arrays)
                prov = json.loads(str(arrays.pop("provenance")))
                en = arrays.pop("en.local", None)
            if layer in VECTOR_LAYERS:
                if ready is None:
                    dec, vers = self._dec_key(key, layer, arrays) if layer == "roads" and not fallback else (None, {})
                    f = self._dec_load(key, layer, dec) if dec is not None else None
                made = f is None
                _note_decode(key, layer, not made)
                osm_ok = True
                if made:
                    f = mapgeom.Features.from_arrays(layer, arrays, "")
                    moved = False
                    if layer == "roads":
                        # (OpenStreetMap's road tags of the run's build: the file is Overture's alone, roads 10)
                        n0 = len(f)
                        if joinwit.ON and not self.MEASURING:
                            wc = joinwit.begin(key, full=True)
                        f, osm_ok, moved = self._osm_join(key, f, kind, vers.get("osm_tags", _ASK))
                        # (tq557 D3-3: the OSM build joined, in the evidence lanesections' KEPT carries to a split
                        # layer; read by the decision archive's lookup only)
                        import railtags
                        railtags._joinev(f, "osm", ("joined", f.__dict__.get("_osm_built")))
                        if not n0 and len(f) and "lane_tags" not in vers:
                            dec = None      # (ways appended to a file without roads: its key asked for no lane tags)
                    if en is not None and len(en) == len(f.lonlat) and not moved:
                        f.en = en
                    else:
                        f = f.localize(frame)
                    # (the versions the key was made with, where it asked: each asked once a decode, as before)
                    self._rails(key, layer, f, **({"built": vers["rail_tags"]} if "rail_tags" in vers else {}))
                    self._lanes(key, layer, f, **({"built": vers["lane_tags"]} if "lane_tags" in vers else {}))
                if made and layer == "roads":
                    f = self._ruled(levelways.promote(f, frame))    # (a street mapped as a footway over a level crossing: a road)
                    # (a merged highway's own lane sections as their own pieces, before the bends are rounded:
                    # lanesections.py, from PR #880)
                    ctx, bad, read = [], [], {}
                    f = self._lane_sections(key, layer, kind, frame, f, ctx, bad, read)
                    osm_ok = osm_ok and not bad
                    f = self._ruled(roadsmooth.smooth(f, frame))    # (bends as arcs, not corners: roadsmooth.py)
                    f.__dict__["_bnge_ctx"] = tuple(ctx)    # (tq557 D3 S4: the lane-section context read, for the archive)
                    if v0 is not None and _joins(self.versions()) != _joins(v0):
                        revisit.fault(here=True)    # (another join build in use since its reader's: not stored)
                    if (dec is not None and osm_ok and revisit.thread_faults() == read_faults
                            and revisit.thread_lidar_faults() == read_lidar and rd.until is None):
                        self._dec_store(key, layer, dec, f, ctx, vers, read)
                if layer == "roads":
                    self._drive(key, layer, f)             # (after the decode is kept: drivefeat's way tags)
                v = self.versions()
                if v0 is not None and _joins(v) != _joins(v0):
                    # (a join build changed since its reader's snapshot: stamped with the generation it was made for,
                    # a stand-in, kept for nobody; a reader of the new one decodes its own: _cell_submit, rule G)
                    v, remember = v0, False
                    revisit.fault(here=True)
                if layer == "buildings":
                    f = mapgeom.drop_huge(f, BUILDING_MAX_M2)
                    # (OpenStreetMap over machine-learned outlines where OSM maps the cell's buildings: osmml.py)
                    f = osmml.apply(f, _key(key))
                if fallback or not osm_ok or (layer == "roads" and (revisit.thread_faults() != read_faults
                                                                    or revisit.thread_lidar_faults() != read_lidar
                                                                    or rd.until is not None)):
                    # (the tiles failed and the parquet cell stood in, a stored one or one built now, empty or not; or
                    # its OSM road tags are not the run's build's, the shards unreachable a moment ago: what is kept
                    # under the tiles' keys is not made from it, roadwidth's walls, widths and clearances; and a build
                    # that takes the layer is not kept: _cell_collect; decoded again after STAND_IN_S)
                    # (when: STAND_IN_S; a kept fallback's from when it ended, so the tiles are asked again
                    # STAND_IN_S after they failed, as before it was kept)
                    f.__dict__["_bnge_fallback"] = since if since is not None else time.monotonic()
                    if jobtrace.ON:     # (BNGE_JOBTRACE, tq457: why it stands in; lanes may hide osm_tags too)
                        jobtrace.standin(key, layer, "fallback" if fallback else "lanes" if locals().get("bad")
                                         else "osm_tags" if not osm_ok else "decode_fault"
                                         if revisit.thread_faults() != read_faults
                                         or revisit.thread_lidar_faults() != read_lidar else "expires")
                if wc is not None:      # (the one stand-in mark covers fallback, OSM, lanes, faults and until)
                    f.__dict__["_bnge_wit"] = joinwit.end(wc, "_bnge_fallback" not in f.__dict__)
                    wc = None
                if layer == "roads":
                    if (cip_stamp and cip_stamp.startswith("cip ") and "_bnge_fallback" not in f.__dict__
                            and cip_stamp == self._dec_stamp(layer, str(key))):
                        f.__dict__["_bnge_cip_stamp"] = cip_stamp
                    f.__dict__["_bnge_gradesep"] = gradesep.hook(self, key)
                    # (the join builds it was decoded with, of the same versions as its cid: never joined again once
                    # published; a reader of others decodes it again: _cell_submit, rule G of tq503)
                    jv = f.__dict__["_bnge_joins"] = _joins(v)
                    f.__dict__["_bnge_neighbours"] = gradesep.neighbours_hook(self, key, jv)
                    if getattr(self, "nvdb_widths", None) is not None:
                        f.__dict__["_nvdb_width_source"] = self.nvdb_widths
                f.__dict__["_bnge_cell"] = (str(key), layer, json.dumps(v, sort_keys=True))
            else:
                f = None if "missing" in arrays else _raster_from(arrays)
                _note_decode(key, layer, False)
            if layer in STAMPED_LAYERS and not fallback:
                # (the file it was decoded from, unchanged across the read: layer_stamp_of; or the file this process
                # built and wrote just now, under the cell's cross-process lock: layer_arrays' last branch, hit False)
                st1 = self.layer_stamp(key, layer)
                st = st1 if st1 is not None and (st1 == st0 or (st0 is None and not hit)) else None
                if f is not None:
                    if st is not None:
                        f.__dict__["_bnge_stamp"] = st
                elif remember:                      # (a "missing" marker: kept with the entry, layer_stamp_read)
                    with self._mem_lock:
                        ns = self.__dict__.setdefault("_none_stamps", {})
                        if st is not None:
                            ns[k] = st
                        else:
                            ns.pop(k, None)
            if ready is None:
                nb = _nbytes(arrays)
                if layer == "roads" and f is not None:
                    nb += sum(getattr(v, "nbytes", 0) for c, v in f.attrs.items() if f"attr.{c}" not in arrays)
            if layer == "roads" and f is not None:
                mapgeom.share_nones(f.attrs)
            entry = (f, prov, nb)
            if remember:
                self._remember(k, entry)
            with self._mem_lock:
                if ready is not None:
                    total = self._cell_stats.get("prejoined", 0) + 1
                    self._cell_stats["prejoined"] = total
                self._cell_stats["load_s"] += t1 - t0
                self._cell_stats["decode_s"] += time.perf_counter() - t1
            if jobtrace.ON:
                jobtrace.ms_decoded(layer, key)
                if ready is not None and total in (1, 32, 128, 512):
                    log.info("CIP prejoined roads: %d raw layer decodes avoided (pid %d)", total, os.getpid())
            return entry, hit, t1 - t0
        finally:
            if wc is not None:
                joinwit.end(wc, False)      # (a raise between: a line not good; the error goes on)
            revisit.end(rd)
            # Errors are shared by current waiters; a later request can retry. An evicted result
            # remains alive in its Future until every admitted caller has consumed it.
            with self._mem_lock:
                cur = self._loading.get(k)
                if cur is not None and cur[2] is token:     # (not a more urgent load that took its place)
                    del self._loading[k]

    def measuring(self):
        """This map data with its roads layers by the measuring rules (roads.MEASURING_LANES_2026_12_28): what the lidar
        bridge heights are measured along, roadz._bridge_parts and _gap_candidates alone. A second decode of the cell and
        of those round it, so only asked when something is measured or a kept file's inputs are checked."""
        m = self.__dict__.get("_measuring")
        return m if m is not None else self.__dict__.setdefault("_measuring", _Measuring(self))

    def _ruled(self, f):
        """Roads layer f, marked as one of the measuring rules' when this is measuring()'s map data."""
        if self.MEASURING and f is not None:
            import roads
            f.__dict__[roads.MEASURING] = True
        return f

    def cell(self, key, layers=LAYERS, kind="demand"):
        """CellData of one cell with the given layers (fetched / built / cached as needed)."""
        return self._cell_collect(self._cell_submit(key, layers, kind))

    def layer_unkept(self, key, layer, kind="background"):
        """One cell's decoded layer (as cell(key, (layer,)).layers[layer]) for a caller that reads many cells once:
        from memory when it is there, else decoded for this call alone and not kept in the MEM_MB cache. The modding
        API's cachedOnly places read up to places.CACHED_CELLS_MAX cells: through cell() they would push the roads
        layers every road tile reads out of MEM_MB (its note above) and be decoded again by the next build."""
        key = _key(key)
        v = self.versions() if layer == "roads" else None
        with self._mem_lock:
            got = self._mem.get((str(key), layer))
        if (got is None or _layer_stale(got[0])
                or (v is not None and getattr(got[0], "__dict__", {}).get("_bnge_joins", _joins(v)) != _joins(v))):
            lat_c, lon_c = key.center()     # (a roads layer of other join builds: decoded for this one, rule G)
            got, _hit, _dt = self._decoded_layer(key, layer, kind, geodesy.EnuFrame(lat_c, lon_c, 0.0), remember=False,
                                                 v0=v)
        if getattr(got[0], "__dict__", {}).get("_bnge_fallback"):
            revisit.fault(here=True)            # (the parquet cell standing in for the tiles': as _cell_collect)
        return got[0]

    def cells(self, keys, layers=LAYERS, kind="demand"):
        """[cell(key, layers, kind) for key in keys], their layers loaded side by side: the loops that asked for a
        list of cells one after another waited for each cell's download and decode before asking for the next (a cold
        place's railway station group, 3 layers of its cells one at a time: ~5 s of a block's last stage at Lawrence
        KS, 2026-11-11). The same CellData in the same order; an error is raised once every cell has finished (the
        first in keys' order)."""
        pending = [self._cell_submit(k, layers, kind) for k in keys]
        out, err = [], None
        for st in pending:
            try:
                out.append(self._cell_collect(st))
            except Exception as e:
                err = err or e
        if err is not None:
            raise err
        return out

    def _cell_submit(self, key, layers, kind):
        """cell()'s first half: the layers not in memory submitted (or joined); (key, cd, mem, futs, layers)."""
        key = _key(key)
        lat_c, lon_c = key.center()
        frame = geodesy.EnuFrame(lat_c, lon_c, 0.0)
        cd = CellData(key, key.bounds(), (lat_c, lon_c), frame, self.versions())
        gen = _joins(cd.versions)
        mem, futs = {}, []
        batch = cip.BATCH and getattr(self, "cip", None) is not None
        if batch:
            layers = tuple(layers)
        with self._mem_lock:
            # Only hint layers requested together and missing in memory. Keep the original
            # per-layer workers, priorities, local file precedence and fallback paths.
            groups = {}
            if batch:
                import plancache
                prepared = staging.ADAPTIVE and plancache.CIP_PLANS
                wanted = [ly for ly in layers if _cip_layer(ly) and (str(key), ly) not in self._mem
                          and ly != "places" and not (prepared and ly == "roads")]
                # A wide places section can expand to >90 MB. Let the road
                # reader check for its prepared join before requesting bytes.
                for i in range(0, len(wanted), 4):
                    group = wanted[i:i+4]
                    if len(group) > 1:
                        names = tuple(f"m:{self.layer_name(ly)}" for ly in group)
                        groups.update(dict.fromkeys(group, names))
            for layer in layers:
                k = (str(key), layer)
                got = self._mem.get(k)
                if (got is not None and layer == "roads"
                        and getattr(got[0], "__dict__", {}).get("_bnge_joins", gen) != gen):
                    # (a roads layer of other join builds than this reader's: a miss for it, decoded for its own and
                    # never joined or copied; rule G of tq503, one tuple compare a hit)
                    self._cell_stats["gen_drops"] = self._cell_stats.get("gen_drops", 0) + 1
                    self._mem_bytes -= self._mem.pop(k)[2]
                    got = None
                if got is not None and _layer_stale(got[0]):
                    if not _stand_in_stale(got[0]):             # (dropped for its short mark alone: age-out's price)
                        self._cell_stats["short_drops"] = self._cell_stats.get("short_drops", 0) + 1
                    self._mem_bytes -= self._mem.pop(k)[2]      # (the tiles asked again)
                    got = None
                if got is not None:
                    self._mem.move_to_end(k)
                    mem[layer] = got
                    self._cell_stats["memory_hits"] += 1
                else:
                    # a load already under way is shared when it is at least as urgent; a more urgent request
                    # loads at its own priority (its downloads' lane: xproc.KIND_RANK, netfetch) and takes its place
                    # for the ones after it: a demand cell waited on a background prefetch's download, its slow
                    # lane, since the loads were shared (PR #676; players: dev.147 "streams very slowly", 2026-11-03)
                    # (a roads load is shared only by readers of its join generation: rule G)
                    rank, g = xproc.KIND_RANK.get(kind, 1), gen if layer == "roads" else None
                    cur = self._loading.get(k)
                    shared = cur is not None and cur[1] <= rank and cur[3] == g
                    if shared:
                        fut = cur[0]
                        self._cell_stats["coalesced"] += 1
                    else:
                        token = object()
                        fut = self.pool.submit(self._decoded_layer, key, layer, kind, frame, token, True,
                                               cd.versions if g is not None else None,
                                               **({"together": groups[layer]} if layer in groups else {}))
                        self._loading[k] = (fut, rank, token, g)
                        self._cell_stats["loads"] += 1
                        if cur is not None:
                            self._cell_stats["urgent_over"] = self._cell_stats.get("urgent_over", 0) + 1
                    futs.append((layer, fut, shared))
        return key, cd, mem, futs, layers

    def neighbour_roads(self, keys):
        """Roads in caller order for grade separation and lane flow. A ring
        of clean hits needs one join snapshot and no per-cell frame or future.
        Let cells() handle mixed rings, invalidation and all fault accounting."""
        keys = tuple(_key(k) for k in keys)
        if not self.MEASURING:
            slots = [(str(k), "roads") for k in keys]
            gen = _joins(self.versions())
            with self._mem_lock:
                layers = []
                for slot in slots:
                    entry = self._mem.get(slot)
                    if entry is None:
                        break
                    layer = entry[0]
                    attrs = getattr(layer, "__dict__", {})
                    if (attrs.get("_bnge_joins") != gen or "_bnge_fallback" in attrs
                            or "_bnge_short" in attrs or attrs.get("_lidar_rule")):
                        break
                    layers.append(layer)
                else:
                    for slot in slots:
                        self._mem.move_to_end(slot)
                    self._cell_stats["memory_hits"] += len(slots)
                    return layers
        # Submit all missing layers before collecting, without a second pool.
        return [c.layers.get("roads") for c in self.cells(keys, layers=("roads",), kind="demand")]

    def _cell_collect(self, state):
        """cell()'s second half: the CellData once its layers are in (an error raised once all have finished)."""
        key, cd, mem, futs, layers = state
        provs = {}
        results = {}
        err = None
        for layer, fut, shared in futs:     # all finish before an error is raised (no stray fetches)
            start = time.perf_counter()
            try:
                results[layer] = jobtrace.fut_result("f_mapdata", fut) if jobtrace.ON else fut.result()
            except Exception as e:
                err = err or e
            finally:
                waited = time.perf_counter() - start
                cd.stats[layer] = {"wait_s": waited, "shared": shared}
                with self._mem_lock:
                    self._cell_stats["wait_s"] += waited
        if err is not None:
            revisit.fault()                 # (a build that goes on without it is not kept)
            raise err
        for layer in layers:                # assembled in the caller's order, whatever finished first
            if layer in mem:                # decoded before: shared (cell layers are never changed after loading)
                cd.layers[layer], prov, _ = mem[layer]
                dt, hit = 0.0, True
            else:
                entry, hit, dt = results[layer]
                cd.layers[layer], prov, _ = entry
            if getattr(cd.layers[layer], "__dict__", {}).get("_bnge_fallback"):
                # (the parquet cell standing in for the tiles': _build's fault was its loader's, in the pool; a build
                # that takes it later, from memory too, is not kept either)
                revisit.fault(here=True)
            if layer == "buildings":
                self._bdtopo(key, layer, cd.layers[layer])
                self._hkbuildings(key, layer, cd.layers[layer])
            elif layer == "roads" and getattr(cd.layers[layer], "__dict__", {}).get("_lidar_rule"):
                # (its ranges made on the lidar rule for want of the lidar: what is made on them is kept on the layer,
                # so whatever takes the layer is not kept either: revisit.fault in the taker's thread)
                revisit.fault(lidar=True)
            if prov:
                pid = prov["id"]
                if pid in provs:            # roads + connectors: one transportation record
                    merged = {(d["dataset"], d["license"]): d["features"] for d in provs[pid]["datasets"]}
                    for d in prov.get("datasets", ()):
                        k = (d["dataset"], d["license"])
                        merged[k] = merged.get(k, 0) + d["features"]
                    provs[pid]["datasets"] = [{"dataset": a, "license": b, "features": n}
                                              for (a, b), n in sorted(merged.items())]
                else:
                    provs[pid] = prov
            cd.stats.setdefault(layer, {"wait_s": 0.0, "shared": False}).update(s=dt, hit=hit)
        cd.provenance = [provs[k] for k in sorted(provs)]
        return cd

    def places_slim(self, key, kind="demand"):
        """Cell key's places layer as the road tiles read it (slim_places), kept (PLACES_SLIM_MB); the whole layer
        decoded for it is not (MEM_MB keeps it only when another caller of cell() asked for it). None: no places.
        Raises as cell() does when the layer cannot be had."""
        key = _key(key)
        k = str(key)
        with self._mem_lock:
            got = self._slim_get(k)
        if got is not None:
            return _slim_taken(got[0])
        with self._slim_locks[hash(k) % len(self._slim_locks)]:
            with self._mem_lock:
                got = self._slim_get(k)
                full = self._mem.get((k, "places")) if got is None else None
            if got is not None:
                return _slim_taken(got[0])
            if full is not None and not _stand_in_stale(full[0]):
                f = full[0]
            else:
                lat_c, lon_c = key.center()
                try:
                    entry, _hit, _dt = self._decoded_layer(key, "places", kind, geodesy.EnuFrame(lat_c, lon_c, 0.0),
                                                           remember=False)
                except Exception:
                    revisit.fault()             # (as cell(): a build that goes on without it is not kept)
                    raise
                f = entry[0]
            slim = slim_places(f)
            n = _slim_nbytes(slim)
            with self._mem_lock:
                self._slim[k] = (slim, n)
                self._slim_bytes += n
                while self._slim_bytes > PLACES_SLIM_MB * 1e6 and len(self._slim) > 1:
                    _, (_, m) = self._slim.popitem(last=False)
                    self._slim_bytes -= m
            return _slim_taken(slim)

    def _slim_get(self, k):
        """places_slim's kept (slim, bytes) of cell k, or None; a stand-in's dropped once it is STAND_IN_S old (the
        tiles asked again, as cell()). Under _mem_lock."""
        got = self._slim.get(k)
        if got is not None and _stand_in_stale(got[0]):
            del self._slim[k]
            self._slim_bytes -= got[1]
            return None
        if got is not None:
            self._slim.move_to_end(k)
        return got

    def clear_memory(self):
        """Drop the decoded layers kept in memory (budget.maybe_shed); the cells load again from disk when asked."""
        if jobtrace.ON:                 # (tq473: the counters as they stand before the drop)
            jobtrace.mapstats("shed")
        with self._mem_lock:
            self._mem.clear()
            self._mem_bytes = 0
            self._slim.clear()
            self._slim_bytes = 0
            self.__dict__.get("_stand_ins", {}).clear()     # (the tiles asked again at the next read)
            self._stand_ins_bytes = 0
        kept = self.__dict__.get("_lane_context")      # (the neighbour cells' raw layers the lane decode keeps)
        if kept is not None:
            with self._lock:
                kept.clear()
        # (the OSM tag shards: ~20 MB each; the station shards too, Codex on #1111, 2026-11-10)
        for tags in (self.rail_tags, self.lane_tags, getattr(self, "station_tags", None),
                     getattr(self, "osm_shards", None)):
            if tags is not None:
                tags.clear_memory()
        m = self.__dict__.get("_measuring")
        if m is not None:
            m.clear_memory()
        # (the archives' tiles as stored and CIP's decoded sections: up to ~130 MB a process stayed after a shed, the
        # sections holding on to the arrays of the layers just dropped)
        for r in (getattr(self, "cip", None), getattr(self, "bnwt", None), getattr(self, "pmtiles", None)):
            if r is not None:
                r.clear_memory()

    def let_go(self):
        """gone(f): is f a decoded layer of this map data's that its memory cache does not keep now? A memo keyed by its
        id can only be hit again by a build that still holds it: the next cell() decodes a new object (sweep_memos)."""
        with self._mem_lock:
            kept = {id(v[0]) for v in self._mem.values()}
        return lambda f: "_bnge_cell" in getattr(f, "__dict__", {}) and id(f) not in kept

    def sweep_memos(self):
        """The memos keyed by the ids of map layers (roads' Placements, roadcorners' entries) let go of the ones made of
        layers the memory cache dropped (budget.register_sweep: any thread, builds running): they were kept by count
        alone (16 each), and an 8 GB machine's server process held 18-20 road layers here past MEM_MB, ~85-98 MB of
        arrays and ~73-82 MB of what is kept on them. Only those nobody asked for in SWEEP_IDLE_S: a build under way
        that still holds the old layers asks about a dozen times, and makes its Placement again (12-79 ms) at most
        once per gap that long. Freed by their reference counts, no collection needed. Returns how many it let go."""
        m = self.__dict__.get("_measuring")
        gone, n = None, m.sweep_memos() if m is not None else 0
        for name, fn in (("roads", "sweep_placements"), ("roadcorners", "sweep")):
            mod = sys.modules.get(name)             # (not imported by anyone: no memo to sweep)
            if mod is not None and hasattr(mod, fn):    # (hasattr: another thread is importing it right now)
                gone = gone or self.let_go()
                n += getattr(mod, fn)(gone, SWEEP_IDLE_S) or 0
        return n

    def _remember(self, k, entry):
        """Keep a decoded layer for the next cell() of it (at most MEM_MB in all, least recently used out)."""
        new = getattr(entry[0], "__dict__", {})
        with self._mem_lock:
            old = self._mem.get(k)
            had = getattr(old[0], "__dict__", {}) if old is not None else None
            if (had is not None and "_bnge_fallback" in new and "_bnge_fallback" not in had
                    and not _layer_stale(old[0]) and had.get("_bnge_joins") == new.get("_bnge_joins")):
                # (a stand-in published late, a background decode whose join raised after a demand read kept the
                # clean layer of its generation: its own reader has it, faulted; memory keeps the clean one. tq503 v1)
                return
            old = self._mem.pop(k, None)
            if old is not None:
                self._mem_bytes -= old[2]
            self._mem[k] = entry
            self._mem_bytes += entry[2]
            while self._mem_bytes > MEM_MB * 1e6 and len(self._mem) > 1:
                _, (_, _, n) = self._mem.popitem(last=False)
                self._mem_bytes -= n

    def warm(self, needs, kind="demand"):
        """Build the (cell, layer)s of needs into the cache ahead of the cell() calls that will ask for them, in their
        order, WARM_THREADS at once; returns at once with how many were queued. Those cached, in memory or already
        queued are skipped. A cell() of one meanwhile waits for its build (the cell's lock) or builds it itself."""
        if WARM_THREADS <= 0:
            return 0
        todo = []
        for key, layer in needs:
            key = _key(key)
            k = (str(key), layer)
            with self._mem_lock:
                if k in self._mem:
                    continue
            with self._lock:
                if k in self._warming:
                    continue
            if self.has(key, layer):
                continue
            with self._lock:
                if k in self._warming:
                    continue
                self._warming.add(k)
                if self._warm_ex is None:
                    self._warm_ex = ThreadPoolExecutor(WARM_THREADS, thread_name_prefix="mapdata-warm")
            todo.append((k, key, layer))

        def run(k, key, layer):
            try:
                self.layer_arrays(key, layer, kind)
            except Exception as e:      # (the caller's own cell() of it raises, or builds it again)
                log.debug("mapdata warm %s %s: %s: %s", key, layer, type(e).__name__, e)
            finally:
                with self._lock:
                    self._warming.discard(k)
        for k, key, layer in todo:
            self._warm_ex.submit(run, k, key, layer)
        return len(todo)

    def tiles_prefetch(self, needs, kind="prefetch"):
        """The map tiles of the (cell, layer)s in needs not on disk yet fetched in batches (pmtiles.Reader.prefetch:
        neighbouring tiles in one range read) before they are built cell by cell. No-op without the tiles source.
        Returns the tiles asked for."""
        n, done = 0, set()
        if getattr(self, "cip", None) is not None:
            # (the ring's CIP cells as the few byte ranges they are; a layer its cell lacks is built from its source)
            try:
                got = self.cip.prefetch({_key(k) for k, ly in needs if not self.has(_key(k), ly)}, kind)
                n += len(got)
                done = {(_key(k), ly) for k, ly in needs if (14, _key(k).x, _key(k).y) in got}
            except Exception as e:
                log.debug("mapdata: CIP prefetch: %s: %s", type(e).__name__, e)
        if getattr(self, "bnwt", None) is not None:
            todo = [(_key(k), ly) for k, ly in needs if ly in bnwt.LAYERS and not self.has(_key(k), ly)
                    and bnwt.ARCHIVES[bnwt.ARCHIVE_OF[ly]]["source"] == bnwt.source_of(ly, MapData._pmt(self, ly))]
            todo = [t for t in todo if t not in done]
            try:
                done = done | (self.bnwt.prefetch(todo, kind) if todo else set())
                n += len(done)
            except Exception as e:          # (the cells' own builds read their sources then)
                log.debug("mapdata: prebaked tiles prefetch: %s: %s", type(e).__name__, e)
        if getattr(self, "pmtiles", None) is None:
            return n
        todo = [(_key(k), ly) for k, ly in needs if MapData._pmt(self, ly) and not self.has(_key(k), ly)
                and (_key(k), ly) not in done]      # (Overture's tiles not fetched where the prebaked tiles answer)
        return n + (self.pmtiles.prefetch(todo, kind) if todo else 0)

    def side_prefetch(self, keys):
        """The side_sources' background reads of these cells (a road tile's own) started now, without waiting; France's
        measured buildings with them (bdtopo: a tile's own cells only, not the two rings of outlines warm() asks for
        roadwidth's walls: 30 downloads for 4 Aix tiles built from 2 cells)."""
        if getattr(self, "bdtopo", None) is not None:
            self.bdtopo.prefetch(keys)
        if getattr(self, "hkbuildings", None) is not None:
            self.hkbuildings.prefetch(keys)
        for src in self.side_sources:
            try:
                src.prefetch(keys)
            except Exception as e:      # (the props' own read later says why)
                log.debug("mapdata side prefetch %s: %s: %s", type(src).__name__, type(e).__name__, e)

    def predownload(self, key, layer):
        """A saved area's cell layer (areas.py): built from its sources at netfetch "predownload" and stored, unless it
        is on disk; not loaded or mirrored (the session's cells keep the mirror). True when built now, False when on
        disk, "fallback" when the source failed and its fallback's cell is stored (or was: the parquet files' for a
        layer from Overture's tiles, as live play's loads keep it; the area asks for the tiles' cell again later).
        Raises the sources' netfetch errors. (France's measured buildings are a step of their own: areas.py "bdtopo".)"""
        key = _key(key)
        path = self.path(key, layer)
        if os.path.exists(path):
            return False
        with self._key_lock(key, layer):
            got, mine = xproc.once(path + ".lock", lambda: path if os.path.exists(path) else None, BUILD_WAIT_S,
                                   "predownload")
            if got is not None:
                return False
            try:
                arrays = self._build(key, layer, "predownload")
                if isinstance(arrays, _FromCIP):
                    self._stand_in_drop(path)
                    return True
                dest = path
                if arrays.pop("_fallback", None) is not None:
                    dest = self.path(key, layer, parquet=True)      # (as layer_arrays: with the parquet cells)
                    if not os.path.exists(dest):
                        self._store(dest, arrays)
                    return "fallback"
                self._store(dest, arrays)
                self._stand_in_drop(path)           # (the tiles' file: read before any kept fallback)
            finally:
                if mine:
                    xproc.release(path + ".lock")
        return True

    def cell_at(self, lat, lon, layers=LAYERS, kind="demand"):
        return self.cell(mapcells.cell_of(lat, lon), layers, kind)

    def prefetch(self, key, layers=LAYERS, kind="prefetch"):
        """Build and cache a cell ahead of need; False when the limiter or a policy refused (the
        layer is then built on demand later)."""
        try:
            for layer in layers:
                self.layer_arrays(key, layer, kind)
            return True
        except DEFERRED:
            return False



# A mirrored layer's arrays in one file (PACK_FILE, each at a PACK_ALIGN offset; the "ok" marker's header: name, dtype,
# shape, offset), mapped once: one .npy per array (~30 a layer) was an open, a stat and a mapping each, ~11 s of a road
# process's 4 Manhattan geotiles (2026-11-02), and ~30x the files for prune_mirror's walk.
PACK_FILE = "pack.bin"
PACK_MARK = "#pack1"
PACK_ALIGN = 64


class _Measuring(MapData):
    """MapData.measuring(): map data base's roads layers decoded by the measuring rules. Files, fetches and tag sources
    are base's; the decoded layers its own, in memory only (no roadlayercache, no facts kept: roads._fact_cell) and under
    their own cell id (versions), so none is ever taken for a layer the world is made of. The last MEASURING_CELLS are
    kept, for the measuring of the cells beside them (a cell reads up to eight round it)."""
    MEASURING = True

    def __init__(self, base):
        self._base = base
        self._locks = {}
        self._lock = threading.Lock()
        self._mem = OrderedDict()
        self._mem_bytes = 0
        self._mem_lock = threading.Lock()
        self._loading = {}
        self._cell_stats = dict(memory_hits=0, loads=0, coalesced=0, wait_s=0.0, load_s=0.0, decode_s=0.0)
        self._slim = OrderedDict()
        self._slim_bytes = 0
        self._lane_context = OrderedDict()
        self._none_stamps = {}
        self._used = 0.0

    def __getattr__(self, name):        # (what is not its own, base's as it is now: dem is set after __init__)
        if name == "_base":
            raise AttributeError(name)
        return getattr(self._base, name)

    def measuring(self):
        return self

    def layer_arrays(self, key, layer, kind="demand", together=()):
        if together:
            return self._base.layer_arrays(key, layer, kind, together)
        return self._base.layer_arrays(key, layer, kind)

    def osm_tags_build(self, network=True):
        return self._base.osm_tags_build(network)

    def _osm_read(self, key, kind):
        return self._base._osm_read(key, kind)

    def versions(self, buildings=False):
        return dict(self._base.versions(buildings), measuring="lanes-2026-12-28")

    def _cell_submit(self, key, layers, kind):
        if tuple(layers) != ("roads",):     # (the other layers know no rules: base's)
            raise ValueError(f"the measuring map data holds roads alone, not {layers}")
        self._used = time.monotonic()
        return super()._cell_submit(key, layers, kind)

    def _remember(self, k, entry):
        super()._remember(k, entry)
        with self._mem_lock:
            while len(self._mem) > MEASURING_CELLS:
                _, (_, _, n) = self._mem.popitem(last=False)
                self._mem_bytes -= n

    def clear_memory(self):
        """Its own layers only (base's clear_memory asks for it too)."""
        with self._mem_lock:
            self._mem.clear()
            self._mem_bytes = 0
        with self._lock:
            self._lane_context.clear()

    def sweep_memos(self):
        """The layers of a measuring that ended SWEEP_IDLE_S ago let go. Returns how many."""
        n = len(self._mem)
        if not n or time.monotonic() - self._used < SWEEP_IDLE_S:
            return 0
        self.clear_memory()
        return n

    def close(self):
        self.clear_memory()                 # (the sources are base's)


def _pack(dst, arrays):
    """arrays written to dst (PACK_*; a path, or a binary file open for writing): (header, bytes of the arrays)."""
    header, off = [], 0
    with (open(dst, "wb") if isinstance(dst, (str, bytes, os.PathLike)) else contextlib.nullcontext(dst)) as fh:
        for n, a in arrays.items():
            a = np.asarray(a)
            if not a.flags.c_contiguous:    # (not ascontiguousarray: it makes a 0-d array 1-d)
                a = a.copy(order="C")
            if a.dtype.hasobject:
                raise ValueError(f"mapdata mirror: {n} holds objects")
            pad = (-off) % PACK_ALIGN
            if pad:
                fh.write(b"\0" * pad)
                off += pad
            header.append([n, np.lib.format.dtype_to_descr(a.dtype), list(a.shape), off])
            fh.write(a.tobytes())
            off += a.nbytes
    return header, off


def _unpack(path, header):
    """{name: array} of a PACK_FILE (its header): views of one read-only mapping, the small ones (MIRROR_SMALL)
    copied into memory as a plain load gave them (writable). Opened with FILE_SHARE_DELETE so held mappings do not
    block unlink where the OS permits."""
    import mmap
    fd = revisitpack._open_read(path)
    try:
        size = os.fstat(fd).st_size
        mm = mmap.mmap(fd, 0, access=mmap.ACCESS_READ) if size else None
    finally:
        os.close(fd)
    out, kept = {}, False
    # (on an error below, no mm.close(): a kept view in out still exports the buffer and close() would raise
    # BufferError instead of the error; the mapping is freed when the last view goes)
    for n, descr, shape, off in header:
        dt = np.lib.format.descr_to_dtype(descr if isinstance(descr, str) else [tuple(x) for x in descr])
        count = int(np.prod(shape)) if shape else 1
        nbytes = count * dt.itemsize
        if off + nbytes > size:
            raise ValueError(f"mapdata mirror: {n} past the end of {path}")
        if nbytes == 0 or mm is None:
            a = np.empty(shape, dt)
        else:
            a = np.frombuffer(mm, dt, count, off).reshape(shape)
            if nbytes <= MIRROR_SMALL:
                a = a.copy()
            else:
                kept = True
        out[n] = a
    if mm is not None and not kept:
        mm.close()
    return out


# --- the mirror's pruning -------------------------------------------------------------------------------------------
# Every eviction (the prune's and a writer's replacement of a folder) unlinks the folder's payload first and its 'ok'
# marker LAST, only once every payload name went: a pack.bin Windows will not delete (a live mapping) keeps its 'ok',
# so the entry stays a counted entry the next prune retries, and an eviction cut short never leaves a payload no walk
# counts again (tq1660 design: the sweep of markerless folders #1660 proposed was dropped, its junction and republish
# races found twice by Codex; folders older versions orphaned are left to "Clear cache").
_ROAD_BLOB = "roads.zst"        # (roadlayercache.BLOB: mapdata imports roadlayercache only where it calls it)
_MARK = "ok"
_EXHAUSTED = (errno.EMFILE, errno.ENFILE, errno.ENOMEM)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
# (descriptors: each folder opened relative to its parent with O_NOFOLLOW, every unlink by name in the opened folder,
# as maptiles._sat_tiles_fd; elsewhere (Windows) paths, checked again before each unlink: _evict_path)
_DIR_FD = (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY") and os.open in os.supports_dir_fd
           and os.unlink in os.supports_dir_fd and os.stat in os.supports_dir_fd and os.rmdir in os.supports_dir_fd
           and os.mkdir in os.supports_dir_fd and os.rename in os.supports_dir_fd and os.listdir in os.supports_fd
           and os.scandir in os.supports_fd)
_mirror_logged = set()


def _log_once(key, msg, *args):
    if key not in _mirror_logged:
        _mirror_logged.add(key)
        log.info(msg, *args)


def _warn_once(key, msg, *args):
    if key not in _mirror_logged:
        _mirror_logged.add(key)
        log.warning(msg, *args)


# --- the mirror's path grammar (tq1660 design 3: tq1660-grammar.md, amended by its review C1-C7) ----------------------
# One positive grammar says what a path under the mirror's root is (child / classify), one rule which names of a unit
# go (payload); the walk, the eviction, the asides' sweep and the writers all use them. A name the grammar does not
# accept is FOREIGN: never descended, counted, opened, unlinked or removed (Codex r4 P1, r5 P1a/P1a'/P1b/P2a: three
# rules for "ours" leaked twice). What the writers make, and so all the grammar accepts (rel under the root):
#   v<VERSION>/<source>/<release>/<layer>[.<N>]/<z>/<x>/<y>[.dec|.lanes]   ENTRY (MapData.path, _dec_dir,
#       roads_product_dir; .dec / .lanes only under roads): its MEMBERs: ok, pack.bin (MIRROR; legacy 086fc28ff:
#       <array>.npy), ok, roads.zst (DEC: roadlayercache), ok (LANES: roadsurf3)
#   ... /<y>[p].<pid>.<thread>.<n>.old   ASIDE (_MirrorTmp.publish: the entry moved aside whole)
#   ... /<y>[p].<pid>.<thread>.<n>.tmp, /<y>[p].<pid>.<thread>.tmp (the base writer's)   TMP (a writer's own)
#   .grew   SIGNAL (_signal)
# sources: overture and overture-pmt<FORMAT> (VECTOR_LAYERS, whatever BNGE_PMT_BASE: review C2), worldcover
# (landcover), chm (canopy; LidarBC's blend: -bc<ident>). The pruner (_Pruner, prune_mirror) is the only UNATTENDED
# code that deletes in the mirror; the others are a person's: cache.py clear() / clear_all() (the player's "Clear
# cache") and tools/portcheck/build.py drop_decoded_roads (a developer's work copies).
_NT = os.name == "nt"           # (Windows' name rules: _canon; a module switch so every OS's tests run them)


@cache
def _mirror_paths():
    import fast
    fast.require(738, "MapData mirror paths")
    fast.require_abi("MIRROR_PATHS_ABI", 1, "MapData mirror paths")
    return fast._ef.MirrorPaths(VECTOR_LAYERS, _MARK, PACK_FILE, _ROAD_BLOB, PACK_MARK)


def _canon(c):
    """A listed name's canonical form, or None (FOREIGN: no grammar rule may match it). Printable ASCII without space,
    1-255 characters (review C7: Unicode look-alikes (fullwidth, the Kelvin sign, NFC/NFD forms), control characters
    and DEL out), never '.' or '..', no separator. Windows (_NT) also refuses a trailing dot (Win32 strips it: an
    unlink of 'ok.' by path would hit 'ok'), a stream's ':', the 8.3 short name's '~', <>"|?* and a device name
    ('con.npy'), and folds case (its readers open d/ok whatever its case); POSIX keeps the exact case (the writers
    write lowercase: a hand-made 'OK' is foreign)."""
    return _mirror_paths().canon(c, _NT)


class G(NamedTuple):
    """What a path under the mirror's root is: tag ROOT PREFIX SIGNAL ENTRY ASIDE TMP MEMBER FOREIGN; kind (ENTRY,
    ASIDE, TMP, MEMBER) MIRROR | DEC | LANES; depth (components); source (from depth 2: overture, overture-pmt,
    worldcover, chm) and base (from depth 4: the layer's name without its version)."""
    tag: str
    kind: object
    depth: int
    source: object
    base: object


ROOT_G = G("ROOT", None, 0, None, None)


class _RX_NPY:
    """Keep the legacy array-name predicate shared with the pruner and its tests."""
    @staticmethod
    def fullmatch(name):
        return _mirror_paths().npy(name)


WRITE_NAMES = {"MIRROR": frozenset([_MARK, "pack.bin"]), "DEC": frozenset([_MARK, _ROAD_BLOB]),
               "LANES": frozenset([_MARK])}
_TMP_STALE_S = 24 * 3600.0      # a writer's tmp untouched this long is a killed writer's (review C3): swept


def child(parent, name, is_dir):
    """What name (is_dir: a real folder by lstat; a link or junction is never one) in the folder parent (a G) is:
    design 3 sec. 2. FOREIGN absorbs (a TMP's and a MEMBER's insides are foreign too)."""
    return G(*_mirror_paths().child(parent, name, is_dir, _NT))


def classify(rel, is_dir):
    """What the path rel (its components under the mirror's root) is: child() folded from ROOT_G, every component but
    the last a folder."""
    return G(*_mirror_paths().classify(tuple(rel), is_dir, _NT))


def payload(kind, members, head):
    """Which names of a unit (an ENTRY or ASIDE of kind) go: (its 'ok' as listed, or None; the payload's listed names,
    or None: cannot say). members: {canonical name: listed name} of the unit's regular, non-link MEMBER files; head:
    its marker's bytes (_read_ok; MIRROR only, b"" for DEC and LANES), None when unreadable. No 'ok': no payload at all (nothing counted or unlinked).
    MIRROR (review C1): pack.bin whatever the marker says (a writer-only name at a writer-only place: a damaged or
    empty 'ok' must not strand it), and the .npy the marker lists when it marks no pack (legacy, 086fc28ff; read by
    lines: '\\r\\n' too): legacy is what the MARKER says, never the listing (Codex r5 P2a), and a listed name is only
    ever looked up, never joined into a path. DEC: roads.zst. LANES: nothing but its 'ok'."""
    return _mirror_paths().payload(kind, members, head, _NT)


def _ambiguous(names):
    """Two listed names with one canonical form (a case-sensitive NTFS folder, WSL): the unit is not counted, nothing
    of it unlinked (design 3 sec. 3)."""
    return _mirror_paths().ambiguous(names, _NT)


def _regular(st):
    return stat.S_ISREG(st.st_mode) and not getattr(st, "st_file_attributes", 0) & _REPARSE_POINT


def _ident(st):
    return st.st_ino, st.st_size, st.st_mtime_ns


_GONE = object()        # (_read_ok: the marker is no longer there)


def _read_ok(name, st, dir_fd=None, content=True):
    """A unit's 'ok' marker (name in the folder dir_fd, or a path) as listed with lstat st: its first 512 bytes, or up
    to 64 KiB when line 2 is not '#pack1' (a legacy marker lists every array: payload() needs the whole list);
    content False (DEC, LANES: their marker is a key and a JSON of any size, up to ~170 KB seen, that payload() never
    reads: tq1660 attack H1): b"" once it is opened and is the file listed, nothing read; _GONE
    when it is no longer there (another pruner's eviction ran to its end: Codex r5 P2b); None when it cannot be read,
    is larger, or is not the file listed (review C6: opened O_NONBLOCK, so a FIFO swapped in never blocks the pruner;
    the descriptor's fstat must be a regular file with the listed identity). Descriptors or memory run out: raised
    (the pass is incomplete, not the marker unreadable: Codex r4 P2)."""
    flags = (os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
             | getattr(os, "O_CLOEXEC", 0))
    try:
        fd = os.open(name, flags, dir_fd=dir_fd) if dir_fd is not None else os.open(name, flags)
    except FileNotFoundError:
        return _GONE
    except OSError as e:
        if e.errno in _EXHAUSTED:
            raise
        return None
    try:
        fs = os.fstat(fd)
        same = (fs.st_size, fs.st_mtime_ns) == (st.st_size, st.st_mtime_ns) and (
            os.name == "nt" or (fs.st_ino, fs.st_dev) == (st.st_ino, st.st_dev))   # (Windows: lstat's inode may differ)
        if not _regular(fs) or not same:
            return None
        if not content:
            return b""
        head = os.read(fd, 512)
        if head.splitlines()[1:2] != [PACK_MARK.encode()]:
            while len(head) <= 65536:
                more = os.read(fd, 65537 - len(head))
                if not more:
                    break
                head += more
            if len(head) > 65536:
                return None
        return head
    except OSError as e:
        if e.errno in _EXHAUSTED:
            raise
        return None
    finally:
        os.close(fd)


_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_link(path, st=None):
    """A symlink, a Windows junction or any other reparse point (maptiles._is_link's test; a junction is not a
    symlink to os.path.islink); st: path's lstat when at hand. A path that cannot be read counts as one (not entered)."""
    try:
        if st is None:
            st = os.lstat(path)
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & _REPARSE_POINT:
        return True
    isjunction = getattr(os.path, "isjunction", None)          # (Python 3.12+)
    return bool(isjunction and isjunction(path))


def _plain(path, top, rel):
    """path is top joined with rel, and nothing on the way is a link (maptiles._sat_tiles_paths' check: the resolved
    path must be the same path)."""
    if _is_link(path):
        return False
    try:
        return os.path.normcase(os.path.realpath(path)) == os.path.normcase(os.path.join(top, *rel))
    except (OSError, ValueError):
        return False


def _pin_dir(path):
    """Windows: a handle on folder path held without FILE_SHARE_DELETE, so that no one renames or removes the folder
    (a writer's publish included) while it is held; None elsewhere, or when it cannot be opened (the eviction goes
    on unpinned, with its identity rechecks); False when a sharing violation refuses it (being removed)."""
    k32 = getattr(revisitpack, "_k32", None) if os.name == "nt" else None
    if k32 is None:
        return None
    import ctypes
    from ctypes import wintypes
    # (FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES, FILE_SHARE_READ | FILE_SHARE_WRITE, OPEN_EXISTING,
    # FILE_FLAG_BACKUP_SEMANTICS (a folder) | FILE_FLAG_OPEN_REPARSE_POINT (a link's own, never its target))
    h = k32.CreateFileW(path, 0x0001 | 0x0080, 0x1 | 0x2, None, 3, 0x02000000 | 0x00200000, None)
    if h is None or h == wintypes.HANDLE(-1).value:
        return False if ctypes.get_last_error() == 32 else None
    return h


def _unpin(h):
    if h:
        from ctypes import wintypes
        revisitpack._k32.CloseHandle(wintypes.HANDLE(h))


def _evict_names(g, names, lst, unlink, check, read, walked_ns, folder_st, verify=None):
    """The eviction's order in one opened unit g (classify: ENTRY, ASIDE or TMP): (bytes freed, "gone" | "absent" |
    "kept" | "skipped" | "failed"). names: its fresh listing; lst/unlink(name), read(name, lstat, content): in that
    folder; check(): the folder is still the one meant; verify(name) (the path fallback): the name really went (a
    delete-pending name on FAT/exFAT or old Windows still lists); folder_st: the folder's own stat.
    ENTRY / ASIDE (design 3 sec. 4, one rule; an aside is only swept whatever the total): members (regular files
    child() calls MEMBER); no 'ok' member: "absent" (the unit has no payload; another pruner's ok-last eviction ran to
    its end: Codex r4 P2); 'ok' with another mtime than walked_ns (None: the walk saw the folder empty): "skipped" (read
    or published again since the walk); its marker opened (_read_ok; its bytes read for MIRROR only, attack H1: gone:
    "absent", r5 P2b; unreadable: "skipped", nothing unlinked, r3 P2); payload() names unlinked, then 'ok' LAST, only once no payload name is left ("kept"
    otherwise: a Windows mapping; counted at the next walk, retried) and only while it is the listed 'ok' (tq1660
    design review R1; on the path fallback a publish landing between that recheck and the unlink, microseconds, still
    loses its new 'ok': K3). TMP (review C3): a killed writer's, swept only when the folder and every file in it are
    older than _TMP_STALE_S and every name is a regular file the writer of its kind writes. Two listed names with one
    canonical form (_ambiguous), or a name that cannot be classified (an lstat error other than ENOENT): "skipped"
    ("failed" when descriptors or memory ran out); never taken for absent (r3 P2, EIO)."""
    if _ambiguous(names):
        return 0, "skipped"
    by = {}
    for nm in names:
        try:
            by[nm] = lst(nm)
        except FileNotFoundError:
            continue
        except OSError as e:
            return 0, "failed" if e.errno in _EXHAUSTED else "skipped"
    if g.tag == "TMP":
        now = time.time()
        allowed = WRITE_NAMES[g.kind]
        for nm, st in by.items():
            c = _canon(nm)
            if (not _regular(st) or c is None or now - st.st_mtime <= _TMP_STALE_S
                    or not (c in allowed or (g.kind == "MIRROR" and _RX_NPY.fullmatch(c)))):
                return 0, "skipped"
        if folder_st is None or now - folder_st.st_mtime <= _TMP_STALE_S:
            return 0, "skipped"
        go = sorted(by, key=lambda nm: (_canon(nm) == _MARK, nm))
    else:
        members = {_canon(nm): nm for nm, st in by.items() if _regular(st) and child(g, nm, False).tag == "MEMBER"}
        ok = members.get(_MARK)
        if ok is None:
            return 0, "absent"
        if by[ok].st_mtime_ns != walked_ns:
            return 0, "skipped"
        try:
            head = read(ok, by[ok], g.kind == "MIRROR")
        except OSError as e:        # (descriptors or memory ran out: the pass is incomplete, Codex r4 P2)
            return 0, "failed" if e.errno in _EXHAUSTED else "skipped"
        if head is _GONE:
            return 0, "absent"
        if head is None:
            return 0, "skipped"
        ok, names_go = payload(g.kind, members, head)
        if names_go is None:
            return 0, "skipped"
        go = sorted(names_go) + [ok]
    freed = 0
    for nm in go:                   # ('ok' last: ENOENT on it too is another pruner's end, "gone")
        try:
            if not check() or _ident(lst(nm)) != _ident(by[nm]):
                return freed, "kept"
            unlink(nm)
        except FileNotFoundError:
            continue
        except OSError:
            return freed, "kept"    # (a Windows mapping, a reader's handle: the rest stays for the next pass)
        freed += by[nm].st_size
        if verify is not None and not verify(nm):
            return freed, "kept"
    return freed, "gone"


def _evict_fd(root, rel, walked_ns, g):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    fds = []
    try:
        try:
            for c in rel:
                fds.append(os.open(c, flags, dir_fd=fds[-1] if fds else root.fd))
            names = os.listdir(fds[-1])
            folder_st = os.fstat(fds[-1])
        except FileNotFoundError:   # (evicted meanwhile by another pruner, or moved aside by a writer)
            return 0, "absent", False
        except OSError as e:        # (a link on the way: ELOOP; no longer a folder: ENOTDIR)
            return 0, "failed" if e.errno in _EXHAUSTED else "skipped", False
        fd = fds[-1]
        freed, state = _evict_names(
            g, names, lambda nm: os.stat(nm, dir_fd=fd, follow_symlinks=False), lambda nm: os.unlink(nm, dir_fd=fd),
            lambda: True, lambda nm, st, c: _read_ok(nm, st, dir_fd=fd, content=c), walked_ns, folder_st)
        removed = False
        if state in ("gone", "absent"):     # (absent: emptied by another pruner; only an empty folder goes)
            try:
                os.rmdir(rel[-1], dir_fd=fds[-2] if len(fds) > 1 else root.fd)
                removed = True
            except FileNotFoundError:
                removed = True
            except OSError:         # (a foreign file or a link left, or a writer's new folder there now)
                pass
        return freed, state, removed
    finally:
        for f in fds:
            os.close(f)


def _evict_path(root, rel, walked_ns, g):
    top = root.top
    d = os.path.join(top, *rel)
    if not _plain(d, top, rel):
        try:
            os.lstat(d)
        except FileNotFoundError:
            return 0, "absent", False
        except OSError as e:
            return 0, "failed" if e.errno in _EXHAUSTED else "skipped", False
        return 0, "skipped", False
    pin = _pin_dir(d)
    if pin is False:                # (a sharing violation: another pruner's pin, or a scanner's handle)
        return 0, "busy", False
    try:
        if pin is not None and not _plain(d, top, rel):
            return 0, "skipped", False
        try:
            names = os.listdir(d)
            folder_st = os.lstat(d)
        except FileNotFoundError:
            return 0, "absent", False
        except OSError as e:
            return 0, "failed" if e.errno in _EXHAUSTED else "skipped", False

        def went(nm):
            try:
                os.lstat(os.path.join(d, nm))
                return False
            except FileNotFoundError:
                return True
            except OSError:
                return False
        freed, state = _evict_names(
            g, names, lambda nm: os.lstat(os.path.join(d, nm)), lambda nm: os.unlink(os.path.join(d, nm)),
            lambda: _plain(d, top, rel), lambda nm, st, c: _read_ok(os.path.join(d, nm), st, content=c), walked_ns, folder_st,
            verify=went)
    finally:
        _unpin(pin)
    removed = False
    if state in ("gone", "absent") and _plain(d, top, rel):
        try:
            os.rmdir(d)
            removed = True
        except FileNotFoundError:
            removed = True
        except OSError:
            pass
    return freed, state, removed


def _evict(root, rel, walked_ns=None):
    """Evict unit rel (its path components under the pinned root, a _Root; classify() must call it an ENTRY, ASIDE or
    TMP, else nothing is done: "skipped"): (bytes freed, state, the folder removed); state "gone" | "absent" (not there:
    another pruner or a writer's aside took it) | "kept" | "skipped" | "busy" (Windows: held by another) | "failed"
    (descriptors or memory ran out). _evict_names' order, through descriptors from the root's own (nothing outside the
    pinned root reached: a folder swapped for a link refused, Codex r2 P1 on our take of #1660), else by paths from
    the root's resolved top, each checked again before its unlink, the folder pinned on Windows. The folder itself is
    removed (rmdir: only when empty) after "gone" or "absent"; no other folder ever is."""
    rel = tuple(rel)
    g = classify(rel, True)
    if g.tag not in ("ENTRY", "ASIDE", "TMP"):
        return 0, "skipped", False
    if root.fd is not None:
        return _evict_fd(root, rel, walked_ns, g)
    return _evict_path(root, rel, walked_ns, g)


_SEQ = itertools.count()       # (a writer's tmp and aside names: '<y>.<pid>.<thread>.<n>.tmp' / '.old')
def _publish_rename(src, dst, dfd):
    """A writer's rename inside one folder: relative to its descriptor dfd (POSIX), else by paths."""
    if dfd is None:
        os.rename(src, dst)
    else:
        os.rename(src, dst, src_dir_fd=dfd, dst_dir_fd=dfd)


def _writer_kind(d):
    """(kind, the G of d's parent or None) of a writer's folder d (_MirrorTmp, review C4): in a mirror, d must be an
    ENTRY of it, else ValueError (logged once at warning); outside any, the kind from d's suffix."""
    comps = [c for c in d.replace(os.altsep or os.sep, os.sep).split(os.sep)]
    mm = [(c.lower() if _NT else c) == "mapdata-mirror" for c in comps]
    if not any(mm):
        y = comps[-1]
        return ("DEC" if y.endswith(".dec") else "LANES" if y.endswith(".lanes") else "MIRROR"), None
    rel = tuple(comps[-7:])
    g = classify(rel, True) if len(comps) >= 8 and mm[-8] else None
    if g is None or g.tag != "ENTRY":
        _warn_once(("refused",) + tuple(comps[-7:-3]), "mapdata mirror: %s is not a folder of the mirror's grammar: "
                   "not mirrored (tq1660 design 3)", d)
        raise ValueError(f"mapdata mirror: {d} is not a folder of the mirror's grammar")
    return g.kind, classify(rel[:-1], True)


class _MirrorTmp:
    """A writer's own tmp folder beside mirror folder d, published by rename only (tq1660 design 2: only the root
    process's pruner deletes in the mirror; a writer deletes nothing but the files it made in its own tmp).
    POSIX (_DIR_FD): d's parent is opened once; the tmp is made there with mkdir, never an existing one (EEXIST: the
    next n), opened O_NOFOLLOW, its files created O_EXCL|O_NOFOLLOW through its descriptor; every rename and unlink is
    relative to those descriptors, so a link planted at a tmp name, or the parent swapped for a link between the steps,
    never sends a write, rename or unlink outside the parent first opened (Opus review of design 2, probe 1).
    Elsewhere (Windows) by paths: mkdir without exist_ok and O_EXCL creates, a parent swapped for a junction between
    the steps not caught (design 2 K3). publish() (design 2 sec. 3a): tmp renamed to d; d there: d first renamed to an
    aside ('<y>.<pid>.<thread>.<n>.old', whole with its ok, swept by the pruner), then tmp to d. False (the tmp
    dropped on exit): the aside refused (Windows: a file in d open or mapped) or another writer published first.
    The grammar (design 3 sec. 4, review C4): a d in a mirror (a component 'mapdata-mirror') must be an ENTRY there
    (that component 8th from the end), else ValueError before anything is made (logged once at warning: the
    caller's except keeps it quiet); its tmp and aside names are the grammar's TMP and ASIDE; open() refuses a name
    its kind's writer does not write (WRITE_NAMES). A d outside any mirror (a tool's or a test's folder) is in no
    pruner's domain: only the names are checked (its kind from its suffix)."""

    def __init__(self, d):
        self.parent, self.y = os.path.split(os.fspath(d))
        self.pfd = self.tfd = None
        self.made, self.done, self.name = [], False, None
        self.kind, self.pg = _writer_kind(os.fspath(d))
        os.makedirs(self.parent, exist_ok=True)
        cloexec = getattr(os, "O_CLOEXEC", 0)
        try:
            if _DIR_FD:
                self.pfd = os.open(self.parent, os.O_RDONLY | os.O_DIRECTORY | cloexec)
            for _ in range(64):
                name = self._leaf_name("tmp")
                try:
                    os.mkdir(self._p(name), 0o755, **self._at())
                    self.name = name    # (ours: made just now)
                    break
                except FileExistsError:     # (a link or a folder there: never used)
                    continue
            else:
                raise FileExistsError(errno.EEXIST, "no free tmp name", self.parent)
            if self.pfd is not None:
                self.tfd = os.open(self.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | cloexec, dir_fd=self.pfd)
        except BaseException:
            self._drop()
            self._close()
            raise

    def _leaf_name(self, suffix):
        """A new tmp ('tmp') or aside ('old') name beside d: '<y>.<pid>.<thread>.<n>.<suffix>', the grammar's."""
        name = f"{self.y}.{os.getpid()}.{threading.get_ident()}.{next(_SEQ)}.{suffix}"
        if self.pg is not None and child(self.pg, name, True).tag != ("TMP" if suffix == "tmp" else "ASIDE"):
            raise ValueError(f"mapdata mirror: {name!r} is not a writer's {suffix} name")
        return name

    def _p(self, name):
        return name if self.pfd is not None else os.path.join(self.parent, name)

    def _at(self):
        return {"dir_fd": self.pfd} if self.pfd is not None else {}

    def open(self, name, text=False):
        """A new file name in the tmp, open for writing (text: UTF-8, '\n' line ends on every OS); a name the writer of
        this kind does not write: ValueError."""
        if _canon(name) not in WRITE_NAMES[self.kind]:
            raise ValueError(f"mapdata mirror: {name!r} is not a {self.kind} writer's name")
        flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | getattr(os, "O_BINARY", 0)
                 | getattr(os, "O_CLOEXEC", 0))
        if self.tfd is not None:
            fd = os.open(name, flags, 0o644, dir_fd=self.tfd)
        else:
            fd = os.open(os.path.join(self.parent, self.name, name), flags, 0o644)
        self.made.append(name)
        return os.fdopen(fd, "w", encoding="utf-8", newline="\n") if text else os.fdopen(fd, "wb")

    def publish(self):
        try:
            _publish_rename(self._p(self.name), self._p(self.y), self.pfd)
            self.done = True
            return True
        except OSError:
            pass
        try:
            os.stat(self._p(self.y), follow_symlinks=False, **self._at())
        except FileNotFoundError:
            return False                # (the tmp's own rename failed, not a folder in the way)
        except OSError:
            pass
        aside = self._leaf_name("old")
        try:
            _publish_rename(self._p(self.y), self._p(aside), self.pfd)
        except FileNotFoundError:
            pass                        # (moved or evicted meanwhile)
        except OSError as e:
            _log_once(("aside", self.parent, self.y), "mapdata mirror %s: not replaced: %s",
                      os.path.join(self.parent, self.y), e)
            return False
        try:
            _publish_rename(self._p(self.name), self._p(self.y), self.pfd)
            self.done = True
            return True
        except OSError:                 # (another writer published first: the same layer; our aside is swept)
            return False

    def _drop(self):
        """Exactly the files this writer made in its tmp unlinked, then the tmp itself: nothing else, never recursing."""
        for n in self.made:
            try:
                if self.tfd is not None:
                    os.unlink(n, dir_fd=self.tfd)
                else:
                    os.unlink(os.path.join(self.parent, self.name, n))
            except OSError:
                pass
        if self.name is not None:
            try:
                os.rmdir(self._p(self.name), **self._at())
            except OSError:
                pass

    def _close(self):
        for fd in (self.tfd, self.pfd):
            if fd is not None:
                os.close(fd)
        self.tfd = self.pfd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            if not self.done:
                self._drop()
        finally:
            self._close()
        return False


class _Root:
    """The mirror's root folder (cache_dir/mapdata-mirror, the path as given) as the pruner holds it. POSIX
    (_DIR_FD): pinned by a descriptor opened once (O_NOFOLLOW; a root that is itself a link, e.g. to an SD card, is
    followed at the first pin only, logged once: base's os.walk followed it too), every walk and eviction relative
    to it; ready() checks that the path still names that folder (a root swapped for a link or renamed away after the
    pin: the pass does nothing; a real folder at the name again: pinned again, the old descriptor closed after). By
    paths elsewhere (Windows): its resolved top, checked the same way. Never creates the root."""

    def __init__(self, cache_dir):
        self.path = os.path.join(cache_dir, "mapdata-mirror")
        self.fd = self.top = self.ident = None
        self.linked = False
        self.missing = self.exhausted = False   # (the last pin: no folder there; descriptors or memory ran out)

    def _pin(self, first):
        self.missing = self.exhausted = False
        try:
            st = os.lstat(self.path)
        except OSError as e:
            self.missing = isinstance(e, FileNotFoundError)
            self.exhausted = e.errno in _EXHAUSTED
            return False
        linked = stat.S_ISLNK(st.st_mode) or _is_link(self.path, st)
        if linked and not first:
            return False
        if not linked and not stat.S_ISDIR(st.st_mode):
            return False
        if linked:
            _log_once(("linked", self.path), "mapdata mirror %s is a link: followed (%s)", self.path,
                      os.path.realpath(self.path))
        try:
            if _DIR_FD:
                flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0) | (0 if linked else os.O_NOFOLLOW)
                fd = os.open(self.path, flags)
                try:
                    ident = os.fstat(fd)[1:3]   # (st_ino, st_dev)
                except OSError:
                    os.close(fd)
                    raise
                old, self.fd, self.top = self.fd, fd, None
                if old is not None:
                    os.close(old)
            else:
                top = os.path.realpath(self.path)
                ident = os.stat(top)[1:3]
                if self.fd is not None:
                    os.close(self.fd)
                self.fd, self.top = None, top
        except OSError as e:
            self.exhausted = e.errno in _EXHAUSTED  # (an incomplete pass, retried: Codex r4 P2)
            self.missing = isinstance(e, FileNotFoundError)
            _log_once(("pin", self.path, getattr(e, "errno", None)), "mapdata mirror %s not pinned: %s", self.path, e)
            return False
        self.ident, self.linked = ident, linked
        return True

    def _check(self):
        try:
            if self.fd is not None:
                st = os.fstat(self.fd)
                return (st[1:3] == self.ident and st.st_nlink > 0
                        and os.stat(self.path, follow_symlinks=self.linked)[1:3] == self.ident)
            if self.linked:
                return os.path.realpath(self.path) == self.top and os.stat(self.top)[1:3] == self.ident
            return not _is_link(self.path) and os.lstat(self.path)[1:3] == self.ident
        except OSError:
            return False

    def ready(self):
        """The root pinned and still the folder at its path (pinned again when a real folder replaced it)."""
        if self.ident is None or (self.fd is None and self.top is None):
            return self._pin(True)
        if self._check():
            return True
        if self._pin(False):
            return True
        _log_once(("moved", self.path), "mapdata mirror %s is no longer the folder pinned: not pruned", self.path)
        return False

    def close(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
        self.fd = self.ident = None


def _walk_mirror(root, stop=None):
    """The mirror under root (a _Root, ready): (entries [(the ok's mtime_ns, bytes, path components)], asides [(bytes,
    path components, the ok's mtime_ns or None)], total bytes, failed). Only what the grammar accepts is walked (design
    3: child()): a folder is entered only when it is a PREFIX, ENTRY or ASIDE, or a TMP older than _TMP_STALE_S, and a
    real folder (no symlink, junction or other reparse point: os.walk descends junctions, Codex r1 P1 on our take of
    #1660); anything else is FOREIGN, never entered or counted. A unit (ENTRY / ASIDE) with its 'ok' marker counts the
    marker and its payload: DEC roads.zst; MIRROR pack.bin, or when none is listed every MEMBER .npy (review C5: an
    upper bound for a legacy folder; the walk opens no file, the eviction reads the marker and is exact). A unit
    without 'ok' is not listed, unless its listing is empty (an aside of 0 bytes, mtime None: its folder removed).
    A stale TMP (review C3: a killed writer's, every name a regular file its kind writes, all older than
    _TMP_STALE_S) is listed as an aside (its files' bytes, mtime None). Two listed names with one canonical form
    (_ambiguous): the unit not listed. failed (the pass is incomplete): the root unreadable, descriptors or memory ran
    out, or stop set. A folder gone or replaced under the walk is skipped silently, one that cannot be read logged
    once."""
    entries, asides = [], []
    acc = {"total": 0, "failed": False}
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW | getattr(os, "O_CLOEXEC", 0)

    def fail_on(e):
        if e.errno in _EXHAUSTED:
            acc["failed"] = True

    def unit(rel, items, g):
        by = {}
        for x in items:
            try:
                by[x.name] = x.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError as e:
                fail_on(e)
                return
        if _ambiguous(by):
            return
        if g.tag == "TMP":
            now = time.time()
            for nm, st in by.items():
                c = _canon(nm)
                if (not _regular(st) or c is None or now - st.st_mtime <= _TMP_STALE_S
                        or not (c in WRITE_NAMES[g.kind] or (g.kind == "MIRROR" and _RX_NPY.fullmatch(c)))):
                    return
            n = sum(st.st_size for st in by.values())
            asides.append((n, rel, None))
            acc["total"] += n
            return
        if not by:
            asides.append((0, rel, None))
            return
        members = {_canon(nm): st for nm, st in by.items() if _regular(st) and child(g, nm, False).tag == "MEMBER"}
        ok = members.get(_MARK)
        if ok is None:
            return
        n = ok.st_size
        if g.kind == "DEC" and _ROAD_BLOB in members:
            n += members[_ROAD_BLOB].st_size
        elif g.kind == "MIRROR":
            if PACK_FILE in members:
                n += members[PACK_FILE].st_size
            else:
                n += sum(st.st_size for c, st in members.items() if _RX_NPY.fullmatch(c))
        if g.tag == "ENTRY":
            entries.append((ok.st_mtime_ns, n, rel))
        else:
            asides.append((n, rel, ok.st_mtime_ns))
        acc["total"] += n

    def visit(rel, fd, g):
        if stop is not None and stop.is_set():
            acc["failed"] = True
            return
        try:
            with os.scandir(fd if fd is not None else os.path.join(root.top, *rel)) as it:
                items = list(it)
        except OSError as e:
            if not rel or e.errno in _EXHAUSTED:
                acc["failed"] = True
            elif e.errno not in (errno.ENOENT, errno.ENOTDIR):
                _log_once(("walk",) + rel, "mapdata mirror: %s not walked: %s", os.path.join(root.path, *rel), e)
            return
        if g.tag in ("ENTRY", "ASIDE", "TMP"):
            unit(rel, items, g)
            return
        for x in items:
            try:
                if not x.is_dir(follow_symlinks=False):
                    continue
                c = child(g, x.name, True)
                if c.tag not in ("PREFIX", "ENTRY", "ASIDE", "TMP"):
                    continue
                st = x.stat(follow_symlinks=False)
            except OSError as e:
                fail_on(e)
                continue
            if not stat.S_ISDIR(st.st_mode) or _is_link(os.path.join(root.path, *rel, x.name), st):
                continue
            if c.tag == "TMP" and time.time() - st.st_mtime <= _TMP_STALE_S:
                continue                # (a live writer's: its own)
            sub = rel + (x.name,)
            sfd = None
            if fd is not None:
                try:
                    sfd = os.open(x.name, flags, dir_fd=fd)
                except OSError as e:
                    if e.errno in _EXHAUSTED:
                        acc["failed"] = True
                    elif e.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                        _log_once(("walk",) + sub, "mapdata mirror: %s not walked: %s",
                                  os.path.join(root.path, *sub), e)
                    continue
            try:
                visit(sub, sfd, c)
            finally:
                if sfd is not None:
                    os.close(sfd)

    visit((), root.fd, ROOT_G)
    return entries, asides, acc["total"], acc["failed"]


def _pass(root, stop=None, walked=None):
    """One pruning pass over the mirror (root: a _Root): (folders evicted, complete). The writers' asides (and stale
    tmps, empty units) are swept first, whatever the total (their 'ok' and payload names only: _evict). Then, over MIRROR_MB, the least recently read
    entries are evicted down to 80 % of it, subtracting only what really went: an entry Windows will not delete
    (kept: a mapping) counts its remaining bytes and turns the goal to the cap from then on (locked entries past the
    target never make a pass evict every other entry, the newest too); one held by another pruner (busy) is counted
    as pending. Incomplete (retried after MIRROR_RETRY_S): the walk failed, descriptors or memory ran out in an
    eviction, or stop was set. Not under a lock: two passes from one snapshot never cut more than one would (an entry
    another took is absent: its bytes subtracted). walked: a walk taken before (tests)."""
    if not root.ready():            # (no mirror, or not the folder pinned: nothing to do; not pinned for want of
        return 0, not root.exhausted    # descriptors or memory: incomplete, retried, Codex r4 P2)
    rpin = _pin_dir(root.top) if root.fd is None else None
    try:
        entries, asides, total, failed = walked if walked is not None else _walk_mirror(root, stop)
        removed = 0
        for n, rel, mt in asides:
            if stop is not None and stop.is_set():
                return removed, False
            freed, state, _ = _evict(root, rel, mt)
            if state == "failed":
                return removed, False
            total -= n if state in ("gone", "absent") else freed
        cap = MIRROR_MB * 1e6
        goal = 0.8 * cap
        pending = 0
        if total > cap:
            for mt, n, rel in sorted(entries):
                if total - pending <= goal:
                    break
                if stop is not None and stop.is_set():
                    return removed, False
                freed, state, _ = _evict(root, rel, mt)
                if state == "gone":
                    total -= n
                    removed += 1
                elif state == "absent":
                    total -= n
                elif state == "kept":
                    total -= freed
                    if goal < cap:
                        goal = cap
                        _log_once("locked", "mapdata mirror: an entry in use: cut to the %.0f MB cap", cap / 1e6)
                elif state == "busy":
                    pending += n
                elif state == "failed":
                    return removed, False
        return removed, not failed and not (stop is not None and stop.is_set())
    finally:
        _unpin(rpin)


_UNSEEN = object()
_UNUSABLE = object()            # (_Pruner._grew: something at .grew that no worker can append to)


class _Pruner:
    """The one pruner of a root process for one cache dir (tq1660 design 2 sec. 4): a daemon thread, the only code
    that deletes in the mirror. Its credit (bytes written since its last complete pass; it starts at the threshold,
    so the thread's first step is the start-time prune) grows by what this process publishes (note) and by its pool
    workers' signals (the growth of <mirror>/.grew, stat'ed only, never opened or read: _look); a pass runs once the
    credit reaches MIRROR_MB / 8, at most once per MIRROR_PRUNE_S (MIRROR_RETRY_S after an incomplete pass, which
    keeps the credit). While .grew is something no worker writes to (a folder, a link, a FIFO, a hard-linked file:
    _signal refuses it), the credit is held at the threshold: a pass per MIRROR_PRUNE_S, the poll without the signal
    (tq1660 attack H21; nothing at .grew is removed for it)."""

    def __init__(self, cache_dir):
        self.cache_dir = cache_dir
        self.root = _Root(cache_dir)
        self.lock = threading.Lock()
        self.credit = MIRROR_MB * 1e6 / 8
        self.wait = MIRROR_PRUNE_S
        self.last_pass = None
        self.clock = time.monotonic
        self.stop = threading.Event()
        self._wake = threading.Event()
        self.thread = None
        self.passes = 0
        self.seen = _UNSEEN
        self.tried = None

    def note(self, n):
        with self.lock:
            self.credit += n

    def _grew(self):
        """(inode, size) of the workers' signal file, None when absent, _UNUSABLE when not a regular file or a
        hard-linked one (never followed; _signal writes to no other)."""
        try:
            if self.root.fd is not None:
                st = os.stat(".grew", dir_fd=self.root.fd, follow_symlinks=False)
            else:
                st = os.lstat(os.path.join(self.root.top, ".grew"))
        except OSError:
            return None
        if not _regular(st) or st.st_nlink > 1:     # (0: a Windows stat that could not open it, no link count)
            _log_once(("grew", self.root.path), "mapdata mirror %s: .grew is not a file: a pass every %d s instead",
                      self.root.path, MIRROR_PRUNE_S)
            return _UNUSABLE
        return st.st_ino, st.st_size

    def _look(self):
        if not self.root.ready():
            if self.seen is _UNSEEN and self.root.missing:
                self.seen = None        # (no mirror yet: every signal of its first workers counts, Codex r4 P2)
            return
        cur = self._grew()
        prev, self.seen = self.seen, cur
        thr = MIRROR_MB * 1e6 / 8
        if cur is _UNUSABLE:            # (the workers cannot signal: a pass whenever the throttle allows)
            with self.lock:
                self.credit = max(self.credit, thr)
            return
        if prev is _UNUSABLE:           # (usable again: what the workers' file holds is new)
            prev = None
        if prev is _UNSEEN:             # (the first look: a baseline; a large leftover from older runs dropped)
            if cur is not None and cur[1] > SIGNAL_UNIT:
                try:
                    if self.root.fd is not None:
                        os.unlink(".grew", dir_fd=self.root.fd)
                    else:
                        os.unlink(os.path.join(self.root.top, ".grew"))
                except OSError:
                    pass
                self.seen = self._grew()
            return
        if cur == prev:
            return
        if prev is None:
            add = cur[1] * SIGNAL_UNIT
        elif cur is None:
            add = thr
        elif cur[0] != prev[0]:
            add = thr + cur[1] * SIGNAL_UNIT
        elif cur[1] > prev[1]:
            add = (cur[1] - prev[1]) * SIGNAL_UNIT
        else:
            add = thr
        self.note(add)

    def step(self):
        """Look at the signal; a pass when the credit and the throttle allow: None, else (removed, complete)."""
        self._look()
        with self.lock:
            taken = self.credit
        if taken < MIRROR_MB * 1e6 / 8 or (self.last_pass is not None and self.clock() - self.last_pass < self.wait):
            return None
        if not self.root.ready() and not self.root.exhausted:
            return None                 # (no mirror yet, or not the folder pinned: credit and throttle kept, Codex r4 P2)
        t0 = time.monotonic()
        removed, complete = _pass(self.root, self.stop)
        self.passes += 1
        self.last_pass = self.clock()
        if complete:
            with self.lock:
                self.credit = max(0.0, self.credit - taken)
            self.wait = MIRROR_PRUNE_S
        else:
            self.wait = MIRROR_RETRY_S
        took = time.monotonic() - t0
        if took > 1.0 and not self.stop.is_set():
            log.info("mapdata mirror: pass took %.1f s (%d evicted%s)", took, removed,
                     "" if complete else ", incomplete")
        return removed, complete

    def _run(self):
        try:
            while not self.stop.is_set():
                try:
                    self.step()
                except Exception as e:  # noqa: BLE001 (a pruner never takes its process down)
                    if not self.stop.is_set():
                        _log_once(("prune", type(e).__name__), "mapdata mirror: pass failed: %r", e)
                if not os.path.isdir(self.cache_dir):     # (the cache gone: a test's temp dir, "Clear cache")
                    with _REG_LOCK:
                        if _pruners.get(self.cache_dir) is self:
                            del _pruners[self.cache_dir]
                    break
                self._wake.wait(POLL_S)
                self._wake.clear()
        finally:
            self.root.close()           # (only the thread closes its descriptor: never under a blocked pass)

    def start(self):
        """Start the thread (once). A failed start (RuntimeError: no thread to be had) is retried at most once a
        second; the credit is kept meanwhile."""
        if self.thread is not None:
            return
        now = time.monotonic()
        if self.tried is not None and now - self.tried < 1.0:
            return
        t = threading.Thread(target=self._run, name="mapdata-mirror-prune", daemon=True)
        try:
            t.start()
        except RuntimeError as e:
            self.tried = now
            _log_once("start", "mapdata mirror: pruner not started: %s", e)
            return
        self.thread = t

    def wake(self):
        self._wake.set()


_pruners = {}                   # cache_dir (as given) -> its _Pruner, in this process
_stopped = set()                # cache dirs whose pruner stop_pruner stopped: no note restarts one (Codex r4 P3)
_REG_LOCK = threading.Lock()
_PASS_LOCK = threading.Lock()   # (prune_mirror: one synchronous pass at a time in this process)


def _pruner_note(cache_dir, n):
    """A root process published n bytes to cache_dir's mirror: its pruner's credit (registered whatever: the credit
    is kept), and the pruner started when no host started it (AUTO_PRUNE). After stop_pruner stopped cache_dir's
    pruner (a shutdown: a late asynchronous writer), nothing: only an explicit start_pruner starts one again."""
    with _REG_LOCK:
        p = _pruners.get(cache_dir)
        if p is None:
            if cache_dir in _stopped:
                return
            p = _pruners[cache_dir] = _Pruner(cache_dir)
        p.note(n)
        if p.thread is None and AUTO_PRUNE:
            p.start()


def start_pruner(cache_dir):
    """Start cache_dir's mirror pruner in this root process (every pool host calls this: its main may never write to
    the mirror, its workers only signal); its first step is the start-time prune. None in a pool worker or without a
    mirror. Idempotent."""
    import multiprocessing
    if MIRROR_MB <= 0 or multiprocessing.parent_process() is not None:
        return None
    with _REG_LOCK:
        _stopped.discard(cache_dir)
        p = _pruners.get(cache_dir)
        if p is None:
            p = _pruners[cache_dir] = _Pruner(cache_dir)
        p.start()
    return p


def stop_pruner(cache_dir=None, timeout=2.0):
    """Stop cache_dir's pruner (every one with None): told to stop and joined for at most timeout seconds in all
    (a pass blocked in the file system is left to finish: the thread is a daemon; its descriptor is closed by the
    thread alone, never under it). A note to a stopped cache dir starts no pruner (_stopped) until start_pruner."""
    with _REG_LOCK:
        ps = list(_pruners.values()) if cache_dir is None else [_pruners.get(cache_dir)]
        if cache_dir is not None:
            _stopped.add(cache_dir)
        for p in ps:
            if p is not None:
                _pruners.pop(p.cache_dir, None)
                _stopped.add(p.cache_dir)
    deadline = time.monotonic() + timeout
    for p in ps:
        if p is None:
            continue
        p.stop.set()
        p._wake.set()
        t = p.thread
        if t is not None and t is not threading.current_thread():
            t.join(max(0.0, deadline - time.monotonic()))


_carry_lock = threading.Lock()
_carry = [0, True]              # (bytes not yet signalled, the first note of this process)


def _signal_reset():
    global _carry_lock, _carry
    _carry_lock = threading.Lock()
    _carry = [0, True]


def _grew_open(path):
    """A descriptor appending to the signal file path, created if absent; never through a link, never blocking (a
    FIFO there: ENXIO). Windows: FILE_APPEND_DATA only, the link's own (OPEN_REPARSE_POINT)."""
    if os.name != "nt":
        return os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
                       | getattr(os, "O_CLOEXEC", 0), 0o644)
    k32 = getattr(revisitpack, "_k32", None)
    if k32 is None:
        raise OSError(errno.ENOSYS, "no kernel32", path)
    import ctypes
    import msvcrt
    from ctypes import wintypes
    # (FILE_APPEND_DATA, FILE_SHARE_READ | WRITE | DELETE, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL |
    # FILE_FLAG_OPEN_REPARSE_POINT)
    h = k32.CreateFileW(path, 0x0004, 0x7, None, 4, 0x80 | 0x00200000, None)
    if h is None or h == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return msvcrt.open_osfhandle(h, os.O_WRONLY | getattr(os, "O_BINARY", 0))
    except OSError:
        k32.CloseHandle(wintypes.HANDLE(h))
        raise


def _signal(root_path, nbytes):
    """A pool worker's note of nbytes published to the mirror at root_path: one byte appended to root_path/.grew per
    SIGNAL_UNIT (the rest carried; the process's first note always one at least: a one-job worker), at most 4096 at
    once. Only to a regular file with one link; every error swallowed, the carry kept for the next note."""
    with _carry_lock:
        _carry[0] += nbytes
        k = _carry[0] // SIGNAL_UNIT
        n = min(4096, max(1, k) if _carry[1] else k)
        if n <= 0:
            return
        try:
            fd = _grew_open(os.path.join(root_path, ".grew"))
        except OSError:
            return
        try:
            st = os.fstat(fd)
            if not _regular(st) or st.st_nlink != 1:
                return
            os.write(fd, b"\0" * int(n))
        except OSError:
            return
        finally:
            os.close(fd)
        _carry[0] = max(0, _carry[0] - n * SIGNAL_UNIT)
        _carry[1] = False


def _after_fork():
    """A forked child (a pool worker): its own carry and locks; the parent's pruners are not its own."""
    global _REG_LOCK, _PASS_LOCK
    _signal_reset()
    _REG_LOCK = threading.Lock()
    _PASS_LOCK = threading.Lock()
    _pruners.clear()
    _stopped.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


def prune_mirror(cache_dir):
    """One synchronous pruning pass over cache_dir's mirror in this process (the CLI, tests): its asides swept, and
    cut back to 80 % of MIRROR_MB when over it, the least recently read entries first. The folders evicted."""
    with _PASS_LOCK:
        r = _Root(cache_dir)
        try:
            return _pass(r)[0]
        finally:
            r.close()


# --- CLI ------------------------------------------------------------------------------------------
LANDCOVER_RGB = {0: (255, 255, 255), 10: (0, 100, 0), 20: (255, 187, 34), 30: (255, 255, 76), 40: (240, 150, 255),
                 50: (250, 0, 0), 60: (180, 180, 180), 70: (240, 240, 240), 80: (0, 100, 200), 90: (0, 150, 160),
                 95: (0, 207, 117), 100: (250, 230, 160)}   # the WorldCover legend's colours
ROAD_STYLE = {  # class -> (width px, rgb)
    "motorway": (6, (200, 60, 40)), "trunk": (5, (220, 110, 40)), "primary": (4, (240, 150, 40)),
    "secondary": (4, (240, 200, 60)), "tertiary": (3, (250, 240, 120)), "residential": (2, (255, 255, 255)),
    "unclassified": (2, (240, 240, 240)), "living_street": (2, (240, 240, 240)), "service": (1, (230, 230, 230)),
    "track": (2, (150, 100, 40)), "unknown": (1, (200, 200, 200))}
PATH_STYLE = (1, (120, 120, 120))
RAIL_STYLE = (2, (60, 60, 60))


def _hist(values, top=12):
    """'a 12, b 3, ...': the most common values (ties by value)."""
    vals, counts = np.unique(np.asarray(values), return_counts=True)
    order = np.lexsort((vals.astype(str), -counts))
    more = f", ... ({len(vals) - top} more)" if len(vals) > top else ""
    return ", ".join(f"{str(vals[i]) or '(none)'} {int(counts[i])}" for i in order[:top]) + more


def summarize(cd):
    """A JSON-able summary of a cell (the --dump output)."""
    out = {"key": str(cd.key), "quadkey": cd.key.quadkey(), "bounds": [round(v, 7) for v in cd.bounds],
           "size_m": [round(v) for v in cd.key.size_m()], "versions": cd.versions, "digest": cd.digest(),
           "layers": {}, "provenance": cd.provenance, "credits": cd.credit_line()}
    for name, obj in cd.layers.items():
        s = {"s": round(cd.stats[name]["s"], 3), "cached": cd.stats[name]["hit"]}
        if obj is None:
            s["missing"] = True
        elif isinstance(obj, maprasters.Raster):
            d = obj.data
            s["shape"] = list(d.shape)
            if name == "landcover":
                tot = d.size
                s["classes_pct"] = {f"{int(v)} {maprasters.CLASSES.get(int(v), '?')}": round(100.0 * c / tot, 1)
                                    for v, c in zip(*np.unique(d, return_counts=True))}
            else:
                valid = d[d != obj.nodata] if obj.nodata is not None else d.ravel()
                s["max_m"] = int(valid.max()) if valid.size else None
                s["pct_over_3m"] = round(100.0 * float((valid > 3).mean()), 1) if valid.size else None
                s["pct_over_10m"] = round(100.0 * float((valid > 10).mean()), 1) if valid.size else None
                s["nodata_px"] = int((d == obj.nodata).sum()) if obj.nodata is not None else 0
        else:
            s["features"] = len(obj)
            s["owned"] = int(obj.own.sum()) if obj.own is not None else None
            s["coords"] = obj.n_coords
            a = obj.attrs
            if name == "roads":
                s["subtype"] = _hist(a["subtype"])
                s["class"] = _hist(a["class"], 20)
                s["subclass"] = _hist(a["subclass"])
                for r in ("surface", "flags", "width", "level", "max_speed_kmh"):
                    rt = obj.rules[r]
                    s[f"rule_{r}"] = {"rows": len(rt), "features": int(len(np.unique(rt.feature)))}
                s["surface_values"] = _hist(obj.rules["surface"].value)
                s["flag_values"] = _hist(obj.rules["flags"].value)
            elif name == "buildings":
                h, nf = ~np.isnan(a["height"]), ~np.isnan(a["num_floors"])
                n = max(1, len(obj))
                s["height_pct"] = round(100.0 * h.sum() / n, 1)
                s["num_floors_pct"] = round(100.0 * nf.sum() / n, 1)
                s["height_or_floors_pct"] = round(100.0 * (h | nf).sum() / n, 1)
                s["roof_shape_pct"] = round(100.0 * (a["roof_shape"] != "").sum() / n, 1)
                s["height_m_median"] = round(float(np.median(a["height"][h])), 1) if h.any() else None
                s["height_m_max"] = round(float(a["height"][h].max()), 1) if h.any() else None
                s["class"] = _hist(a["class"])
                s["source"] = _hist(a["src_dataset"])
                s["height_source"] = _hist(a["height_src"][h]) if h.any() else ""
            elif name in ("water", "land_use", "infrastructure"):
                s["subtype_class"] = _hist(np.char.add(np.char.add(a["subtype"], "/"), a["class"]), 20)
                if obj.clipped is not None:
                    s["clipped"] = int(obj.clipped.sum())
        out["layers"][name] = s
    return out


def _px(lonlat, x0, y0, scale, z):
    x, y = mapcells.tile_xy(lonlat[:, 1], lonlat[:, 0], z)
    return np.stack([(x - x0) * scale, (y - y0) * scale], axis=1)


def preview(cells, path, px_per_cell=1024):
    """A PNG of the cells (a square block, row-major): left land cover + water + land use +
    infrastructure + buildings + roads, right canopy height + building outlines."""
    from PIL import Image, ImageDraw
    xs = sorted({c.key.x for c in cells})
    ys = sorted({c.key.y for c in cells})
    z = cells[0].key.z
    nx, ny = len(xs), len(ys)
    W, H = nx * px_per_cell, ny * px_per_cell
    x0, y0 = xs[0], ys[0]
    scale = px_per_cell
    # pixel centres -> lat/lon / mercator metres
    jj, ii = np.mgrid[0:H, 0:W]
    tx = x0 + (ii + 0.5) / scale
    ty = y0 + (jj + 0.5) / scale
    n = 2.0 ** z
    lon = tx / n * 360.0 - 180.0
    lat = np.degrees(dnp.arctan(dnp.sinh(np.pi * (1 - 2 * ty / n))))
    mx = (tx / n - 0.5) * 2 * maprasters.MERC_HALF
    my = (0.5 - ty / n) * 2 * maprasters.MERC_HALF
    lc_img = np.full((H, W, 3), 255, np.uint8)
    chm_img = np.zeros((H, W), np.float32)
    lut = np.zeros((256, 3), np.uint8)
    for k, rgb in LANDCOVER_RGB.items():
        lut[k] = rgb
    for c in cells:
        cx, cy = (c.key.x - x0) * scale, (c.key.y - y0) * scale
        sl = (slice(cy, cy + scale), slice(cx, cx + scale))
        lc = c.layers.get("landcover")
        if lc is not None:
            lc_img[sl] = lut[lc.sample(lon[sl], lat[sl])]
        ch = c.layers.get("canopy")
        if ch is not None:
            v = ch.sample(mx[sl], my[sl]).astype(np.float32)
            v[v == ch.nodata] = 0
            chm_img[sl] = v
    base = (0.45 * lc_img + 0.55 * 255).astype(np.uint8)          # muted land cover
    left = Image.fromarray(base, "RGB")
    g = np.clip(chm_img / 30.0, 0, 1)
    right_arr = np.stack([(1 - g) * 245, 245 - g * 120, (1 - g) * 235], -1).astype(np.uint8)
    right = Image.fromarray(right_arr, "RGB")
    dl, dr = ImageDraw.Draw(left), ImageDraw.Draw(right)

    def rings_of(f):
        xy = _px(f.lonlat, x0, y0, scale, z)
        return lambda i: f.parts(i, xy)

    for c in cells:
        f = c.layers.get("land_use")
        if f is not None:
            rings = rings_of(f)
            for i in range(len(f)):
                for part in rings(i):
                    dl.line([tuple(p) for p in part[0]], fill=(130, 110, 60), width=1)
        f = c.layers.get("water")
        if f is not None:
            rings = rings_of(f)
            for i in range(len(f)):
                for part in rings(i):
                    if f.kind[i] == mapgeom.POLYGON:
                        dl.polygon([tuple(p) for p in part[0]], fill=(120, 170, 230))
                        for hole in part[1:]:
                            dl.polygon([tuple(p) for p in hole], fill=(240, 240, 240))
                    else:
                        dl.line([tuple(p) for p in part[0]], fill=(60, 120, 220), width=2)
        f = c.layers.get("infrastructure")
        if f is not None:
            rings = rings_of(f)
            for i in range(len(f)):
                for part in rings(i):
                    pts = [tuple(p) for p in part[0]]
                    if f.kind[i] == mapgeom.POINT:
                        x, y = pts[0]
                        dl.rectangle([x - 1, y - 1, x + 1, y + 1], fill=(120, 0, 160))
                    else:
                        dl.line(pts + ([pts[0]] if f.kind[i] == mapgeom.POLYGON else []), fill=(120, 0, 160), width=1)
        f = c.layers.get("buildings")
        if f is not None:
            rings = rings_of(f)
            hgt = f.attrs["height"]
            for i in range(len(f)):
                if not f.own[i]:
                    continue
                h = hgt[i]
                fill = (110, 110, 110) if np.isnan(h) else (int(min(255, 150 + 4 * h)), 90, 40)
                for part in rings(i):
                    pts = [tuple(p) for p in part[0]]
                    if len(pts) >= 3:
                        dl.polygon(pts, fill=fill, outline=(40, 40, 40))
                        dr.polygon(pts, outline=(90, 90, 90))
        f = c.layers.get("roads")
        if f is not None:
            rings = rings_of(f)
            cls, sub = f.attrs["class"], f.attrs["subtype"]
            order = sorted(range(len(f)), key=lambda i: ROAD_STYLE.get(cls[i], PATH_STYLE)[0])
            for i in order:
                if not f.own[i]:
                    continue
                w, rgb = RAIL_STYLE if sub[i] == "rail" else ROAD_STYLE.get(cls[i], PATH_STYLE)
                for part in rings(i):
                    pts = [tuple(p) for p in part[0]]
                    dl.line(pts, fill=(60, 60, 60), width=w + 2)
                    dl.line(pts, fill=rgb, width=w)
                    dr.line(pts, fill=(80, 80, 80), width=1)
    img = Image.new("RGB", (2 * W + 8, H), (0, 0, 0))
    img.paste(left, (0, 0))
    img.paste(right, (W + 8, 0))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    img.save(path)
    return path


def _net_delta(before, after):
    out = {}
    for host, a in after.items():
        b = before.get(host, {})
        req = a.get("requests", 0) - b.get("requests", 0)
        if req:
            out[host] = {"requests": req, "MB": round((a.get("bytes", 0) - b.get("bytes", 0)) / 1e6, 2)}
    return out


def _dir_size(path):
    total = files = 0
    for root, _, names in os.walk(path):
        for n in names:
            try:
                total += os.path.getsize(os.path.join(root, n))
                files += 1
            except OSError:
                pass
    return total, files


def main(argv=None):
    ap = argparse.ArgumentParser(description="BeamNG.Earth map data per cell (development tool)")
    ap.add_argument("--cell", help="lat,lon: the z14 cell containing this point")
    ap.add_argument("--key", help="z/x/y: a cell key")
    ap.add_argument("--around", type=int, default=0, help="also the cells within this many cells (a square block)")
    ap.add_argument("--layers", default=",".join(LAYERS), help=f"comma-separated, from {', '.join(LAYERS)}")
    ap.add_argument("--dump", action="store_true", help="print counts, timings and sizes (JSON)")
    ap.add_argument("--png", help="write a preview PNG of the cell(s) here")
    ap.add_argument("--cache-dir", default=DEFAULT_CACHE)
    ap.add_argument("--release", default=None,
                    help="Overture release (default: overture.effective(): BNGE_OVERTURE_RELEASE, else the pinned one)")
    ap.add_argument("--offline", action="store_true", help="disk cache only")
    ap.add_argument("--latest", action="store_true", help="print the newest Overture release and exit")
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.v else logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    fetcher = netfetch.Fetcher(offline=a.offline, stats_dir=os.path.join(a.cache_dir, "netstats"))
    md = None
    try:
        if a.latest:
            latest = overture.latest_release(fetcher)
            print(json.dumps({"pinned": overture.RELEASE, "latest": latest,
                              "schemas": list(overture.SUPPORTED_SCHEMAS),
                              "update": "the data repo's cdn.json {\"overture\": {\"release\": ...}} once the "
                                        "release's products are built (or overture.RELEASE, the fallback); cells "
                                        "are cached per release"}))
            return 0
        if a.key:
            center = mapcells.parse(a.key)
        elif a.cell:
            lat, lon = (float(v) for v in a.cell.split(","))
            center = mapcells.cell_of(lat, lon)
        else:
            ap.error("--cell or --key is needed")
        layers = tuple(s.strip() for s in a.layers.split(",") if s.strip())
        md = MapData(a.cache_dir, fetcher, a.release)
        r = a.around
        keys = [mapcells.CellKey(center.z, (center.x + dx) % center.n, center.y + dy)
                for dy in range(-r, r + 1) for dx in range(-r, r + 1) if 0 <= center.y + dy < center.n]
        cells, report = [], []
        for k in keys:
            before = fetcher.snapshot()
            t0 = time.perf_counter()
            cd = md.cell(k, layers)
            dt = time.perf_counter() - t0
            cells.append(cd)
            if a.dump:
                s = summarize(cd)
                s["seconds"] = round(dt, 2)
                s["net"] = _net_delta(before, fetcher.snapshot())
                s["cache_bytes"] = {layer: os.path.getsize(md.path(k, layer)) for layer in layers}
                report.append(s)
        if a.dump:
            raw, nraw = _dir_size(md.raw_dir)
            print(json.dumps({"cells": report, "raw_cache": {"MB": round(raw / 1e6, 1), "files": nraw}},
                             indent=1, ensure_ascii=False))
        if a.png:
            t0 = time.perf_counter()
            preview(cells, a.png)
            print(f"preview: {a.png} ({time.perf_counter() - t0:.1f} s)", file=sys.stderr)
        return 0
    except (overture.OvertureError, rangeread.RangeError, netfetch.FetchError) as e:
        print(f"mapdata: {e}", file=sys.stderr)
        return 1
    finally:
        if md is not None:
            md.close()
        fetcher.close()


import smoothroads     # noqa: E402  (the setting smoothRoads: wraps functions of this module while it is on)
smoothroads.attach("mapdata")


if __name__ == "__main__":
    sys.exit(main())
