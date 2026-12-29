#!/usr/bin/env python3
"""BeamNG.Earth companion server (protocol 4). See docs/V1_3_SPEC.md, docs/V1_2_DESIGN.md
(and V1_1_SPEC.md).

    python3 server/earthd.py [--port 47613] [--user-dir DIR] [--cache-dir DIR] [--far-format cdae|dae]
                             [--imagery usgs,eox2016|off] [--near-visual mesh|terrain]
                             [--cells 32|64] [--tex 256,256,256,512] [--block 1024|512] [--horizon]
                             [--deshadow off|lambert|full] [--colormatch off|s2]
                             [--weather on|off] [--gravity on|off] [--offline] [--credits on|off]
                             [--cache-cap GB]

Listens on 127.0.0.1 for the mod, builds terrain-block heightmaps (1024² on a world-locked
2 m lattice, 256 m-aligned centres; in mesh near-visual mode the block is physics only) and a
dynamic-LOD tile field (down to 64 m tiles on the physics lattice in mesh mode) with per-tile
satellite textures, streamed as swap groups, and writes them into
<user-dir>/temp/beamngEarth/<sessionId>/.

Tile layout (docs/V1_4_SPEC.md §3.1, M1): --cells 64 (the default in mesh mode since probe P8
passed) makes every tile 64 x 64 cells, FORMAT 4, with the exact level L-1, hello.cells and
far_tile.tex; --cells 32 (and terrain mode) is the v1.3.1 layout, FORMAT 3.

Terrain block (docs/V1_4_SPEC.md §3.5, M4): --block 512 (mesh mode only; the default there since the
in-game probes P2, P7 and P11 passed; Server() keeps 1024) makes the physics block 512² (collidable [c-512, c+510]) on
a 128 m centre grid, sends hello.blockSize and terrain.size 512, and predicts the mod's 512 follow
table (FOLLOW_RULES, with its fast mode above 150 m/s) for the prefetch.

Horizon (docs/V1_4_SPEC.md §3.6 "Radius", M1h): --horizon (mesh mode only; off by default until the
in-game probe P12 passes) replaces the 80 km square by a disc out to the line-of-sight horizon: the
eye's height above sea level from the pose (camera z in the anchor frame, whose h0 is sea level),
zmax from a coarse DEM pass per anchor (farfield.horizon_grid, in its own worker), RADIUS =
clamp(sqrt(2R'h_eye) + sqrt(2R'zmax_region), 80 km, 1500 km), the per-tile horizon cull with
refraction R' = R/(1-0.13), MAX_LEVEL 10, 256/128 px textures from L8, hello.horizon and
status.radius (the mod's visibleDistance follows it).

Network (docs/research/2026-10-10-rate-limits.md §5): every download goes through one
netfetch.Fetcher (per-host rate limits, priorities, retries, circuit breakers with failover along
the source chains, daily budgets in <cache-dir>/netstats/, one summary line a minute in the log).
--offline serves the disk caches only. While a host is unreachable, or tiles fell back to the
palette, every status text carries a note ("Offline - using cached data", "Degraded: ...").

Download cache (cache.py, docs/ROADMAP.md "Caching"): the raw downloads and region caches under
<cache-dir> are capped (--cache-cap GB, default the last cap the mod's settings page set, else 20; 0 =
unlimited); least recently used files go in a background thread, never what this session used within
the hour, never the gravity model or netstats/. The mod's page shows the usage ('cache' message) and
sets the cap or clears the cache ('cache' from the mod).

Sessions (docs/ROADMAP.md "Robustness" 3): a restarted server keeps the folders of earlier runs that
are less than a day old until the game says (hello / pose `sessions`) which ones its far tiles still
use: those are adopted and deleted (rate-limited) once no pose names them any more; the others go
SESSION_ORPHAN_S after nobody claimed them. The mod resyncs at its current origin meanwhile, so the
tiles on screen never lose their files.
"""
import os

# Heavy numpy work must not compete with the game's physics threads (§4.5): one BLAS/OpenMP
# thread per worker. Set before numpy is imported.
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
# numpy's AVX-512 kernels held back (an AVX-512 CPU's sorts of equal keys and SIMD maths are other bits than every
# other player's): read by numpy at its import, inherited by the processes started from here (npyguard.py)
import npyguard  # noqa: E402,F401  (first: numpy's AVX-512 kernels held back before anything imports numpy)

import argparse  # noqa: E402
import earthargs  # noqa: E402
import asyncio  # noqa: E402
import contextlib  # noqa: E402
import errno  # noqa: E402
import glob  # noqa: E402
import functools  # noqa: E402
import itertools  # noqa: E402
import jobtrace  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import math  # noqa: E402
import re  # noqa: E402
import secrets  # noqa: E402
import sys  # noqa: E402
import shutil  # noqa: E402
import collections  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from collections import OrderedDict, deque  # noqa: E402
import concurrent.futures  # noqa: E402
import multiprocessing  # noqa: E402
from runtimeprofiler import ThreadPoolExecutor  # noqa: E402
from dataclasses import dataclass, field, fields, replace  # noqa: E402

import numpy as np  # noqa: E402
import dmath
import dnp
from PIL import Image  # noqa: E402

import blockworker  # noqa: E402
import blockcache as blockcachemod  # noqa: E402
import terraintex as terraintexmod  # noqa: E402
import cache as cachemod  # noqa: E402
import cdae  # noqa: E402
import colormatch as colormatchmod  # noqa: E402
import credits as creditsmod  # noqa: E402
import secrossings  # noqa: E402
import covermap as covermapmod  # noqa: E402
import areas as areasmod  # noqa: E402
import surface as surfacemod  # noqa: E402
import navgraph as navgraphmod  # noqa: E402
import distanttraffic          # noqa: E402
import prewarm as prewarmmod  # noqa: E402
import parking as parkingmod  # noqa: E402
import gasstations as gasstationsmod  # noqa: E402
import genground  # noqa: E402
import roads as roadsmod  # noqa: E402
import roadsurf as roadsurfmod  # noqa: E402
import reach as reachmod  # noqa: E402
import privacyregion as privacyregionmod
import perfstats  # noqa: E402
import rails as railsmod  # noqa: E402
import randomplace as randomplacemod  # noqa: E402
import urgency as urgencymod  # noqa: E402
import firstground as firstgroundmod  # noqa: E402
import placepreview as placepreviewmod  # noqa: E402
import placenames as placenamesmod  # noqa: E402
import maplabels as maplabelsmod  # noqa: E402
import places as placesmod  # noqa: E402
import placedetails as placedetailsmod  # noqa: E402
import placephotos as placephotosmod  # noqa: E402
import runtimeprofiler
import streamleases
import pools as poolsmod  # noqa: E402
import v2host  # noqa: E402
import smallorder as smallordermod  # noqa: E402
import memwatch as memwatchmod  # noqa: E402
import serverlog  # noqa: E402
import srvrestart as srvrestartmod  # noqa: E402
import plancache as plancachemod  # noqa: E402
import grading as gradingmod  # noqa: E402
import roadmesh as roadmeshmod  # noqa: E402
import roadwear  # noqa: E402
import roadwidth as roadwidthmod  # noqa: E402
import revisit as revisitmod  # noqa: E402
import latework  # noqa: E402
import farrestore as farrestoremod  # noqa: E402
import farowner  # noqa: E402
import signstream  # noqa: E402
import roadsigns as roadsignsmod  # noqa: E402
import designs as designsmod  # noqa: E402
import dirsigns as dirsignsmod  # noqa: E402
import mapdata as mapdatamod  # noqa: E402
import dem as demmod  # noqa: E402
import mtrelease  # noqa: E402
import mapcells  # noqa: E402
import pacer  # noqa: E402
import deshadow as deshadowmod  # noqa: E402
import farfield  # noqa: E402
import farpvs as farpvsmod  # noqa: E402
import bc7  # noqa: E402
import terraincache  # noqa: E402
import terrainpacks as terrainpacksmod  # noqa: E402
import terrainprefill  # noqa: E402
import terrainpatch as terrainpatchmod  # noqa: E402
import geodesy  # noqa: E402
from types import SimpleNamespace  # noqa: E402
import gravity as gravitymod  # noqa: E402
import airportgrade as airportgrademod  # noqa: E402
import airports as airportsmod  # noqa: E402
import seacarve as seacarvemod  # noqa: E402
import seatiles as seatilesmod  # noqa: E402
import vegetation as vegetationmod
import buildings as buildingsmod  # noqa: E402
import bldhz as bldhzmod  # noqa: E402
import rockface as rockfacemod  # noqa: E402
import snowcover as snowcovermod  # noqa: E402
import geotiles as geotilesmod  # noqa: E402
import riverlines as riverlinesmod  # noqa: E402
import groundahead as groundaheadmod  # noqa: E402
import deckspans as deckspansmod  # noqa: E402
import routeahead as routeaheadmod  # noqa: E402
import furniture as furnituremod  # noqa: E402
import natural as naturalmod  # noqa: E402
import development as developmentmod  # noqa: E402
import townentry as townentrymod  # noqa: E402     (PR #597's town entry and exit signs)
import heightmap  # noqa: E402
import l0roads  # noqa: E402
import staging  # noqa: E402
import staticmaps  # noqa: E402
import imagery as imagerymod  # noqa: E402
import matslots as matslotsmod  # noqa: E402
import maptiles as maptilesmod  # noqa: E402
import geocode as geocodemod  # noqa: E402
import buslines as buslinesmod  # noqa: E402
import stationindex as stationindexmod  # noqa: E402
import routing as routingmod  # noqa: E402
import updates as updatesmod  # noqa: E402
import cpupin  # noqa: E402
import netstate as netstatemod  # noqa: E402
import netfetch  # noqa: E402
import fast  # noqa: E402
import protocol  # noqa: E402
msgs = protocol.ef  # noqa: E402  (made in Rust: far_tile, far_swap, far_remove, far_done, status, load_progress)
import weather as weathermod  # noqa: E402
import radio as radiomod  # noqa: E402
import airtraffic as airtrafficmod  # noqa: E402
import snow as snowmod  # noqa: E402
import liveaudio as liveaudiomod  # noqa: E402

PROTOCOL = 4
# the modding API calls (api.lua) this server answers since 1.14, in its hello (an optional field, protocol unchanged):
# the mod's api.has() is false for them beside an older server, which ignores their messages
API_CAPS = ("placeDetails", "placePhotos")
# (the mod sends a player's street photo key only to an app that lists this too: not while BNGE_HOST_RECORD writes the
# connection's frames to a file, which happens before a message is read here)
PHOTO_KEY_CAP = "placePhotosToken"
SEND_BUFFER_MAX = 32 * 1024 * 1024  # pending JSON control bytes per transport; reconcile on reconnect (PR #817 had 8 MiB:
                                    # more room for a teleport's burst before a reconnect)
WATERGUARD_VERSION = 1
TELEMETRY_CONSENT = 3           # telemetry.CONSENT_VERSION (the hello tells the welcome page; kept equal by a test)
_NO_PERF = perfstats.Collector()    # (a server object without one: tests' stand-ins)


def _borders(server):
    """Whether the road rules' country (navgraph.country_at) asks the real borders first: where the regional scenery is
    on (--regional-poles, on by default), whose border data the server fetches at its start anyway; off, the nearest
    airport alone as before (no border download)."""
    return getattr(server, "regional_poles", "off") != "off"


def _perf(server):
    return getattr(server, "perf", None) or _NO_PERF


def _catchup_note(conn, on):
    """A connection's catch-up boost came on / went off: counted for the anonymous performance data (perfstats) and told
    to the mod ('catchup'), which tags its slow frames with it (perfsummary.lua: does lending cores cost the game frames?)."""
    _perf(conn.s).catchup(on)
    send = getattr(conn, "send", None)
    if send is not None:
        send({"type": "catchup", "on": bool(on)})


# The BeamNG.Earth server list (native/serverlist behind Caddy on the project's mini PC): server_list()
UPDATE_MOD_TOO_OLD = ("This copy of the BeamNG.Earth mod is older than the app, so it cannot say which version you "
                      "chose. Nothing was downloaded: restart the game so it loads the current mod, or use Open "
                      "releases page.")
SERVER_LIST_URL = os.environ.get("BNGE_SERVER_LIST_URL", "https://earth.tgforever.net/servers")
# Tile/heightmap content format (hello.format) is the layout's: 3 = v1.3.1 (2 m lattice, fixed Q,
# 32-cell tiles), 4 = 64-cell tiles down to L-1 (farfield.CONTENT_FORMAT). A mod's hello.format is
# the newest format it reads (it reads every older one from 3: core.lua FORMATS), so a mod older
# than the server's format gets the mismatch status.
# Server(cells=...) default: the v1.3.1 layout (library and tests; test_v131_default pins it).
# The command line defaults to 64 cells in mesh mode since the in-game gate P8 passed
# (2026-10-10: 64-cell textured imports 4.0 ms at 256 px, 4.2 ms at 512 px; at 90 m/s the exact
# level was under the car 100 % of frames, queue max 35, vs 26 % / 2442 with 32 cells;
# docs/research/m1_d*); terrain mode stays frozen at 32.
CELLS_DEFAULT = 32
CLI_CELLS_MESH = 64


def resolve_block(block, near_visual):
    """The --block value to use: the given one, else CLI_BLOCK_MESH (1 km) in mesh / detail mode and TERRAIN_BLOCK
    (its frozen 2 km block) in terrain mode."""
    if block is not None:
        return block
    return CLI_BLOCK_MESH if near_visual in MESH_LAYOUT else TERRAIN_BLOCK


def resolve_colormatch(mode, chain):
    """--colormatch, else s2 when the imagery chain has USGS (the only source it corrects) and off
    otherwise. Server() keeps "off" (the golden message streams)."""
    if mode is not None:
        return mode
    names = [getattr(s, "name", s) for s in (chain or ())] if chain not in (None, "off") else []
    return "s2" if "usgs" in names else "off"


def map_imagery(server, args):
    """The imagery the world map's "sat" tiles are read from: the server's own, except with the generated ground on
    (its chain is Sentinel-2 alone, genground.chain: no 1 m photo for the ground), where the map would draw Sentinel's
    10 m pixels enlarged 16 times at z18 (the user, 2026-11-28, report 4: "map never or takes a very long time to
    render high quality photos"; the report's chain was bngs2, bngs2fine, eox2016). The map gets an Imagery of the
    whole chain the user chose (args.map_chain), sharing the imagery cache's files and the network's limits; it
    fetches what the map shows, on demand, and nothing else."""
    full = tuple(getattr(args, "map_chain", None) or ())
    have = tuple(s_.name for s_ in server.imagery.chain)
    if not full or full == have:
        return server.imagery
    im = imagerymod.Imagery(os.path.join(server.cache_dir, "imagery"), list(full), tone=server.tone, fetcher=server.net,
                            leaf_on=server.imagery.leaf_on, season_mode=server.imagery.season_mode)
    # (its own registration replaced the server's failover chain: put that back, as coarse_imagery does)
    server.net.register_chain("imagery", [s_.url for s_ in server.imagery.chain])
    log.info("map imagery: the whole chain (%s), the ground's is %s", ",".join(full), ",".join(have))
    return im


def resolve_horizon(horizon, near_visual):
    """--horizon / --no-horizon, else on in mesh mode (the owner's choice, 2026-10-11) and off in
    terrain mode. Server() keeps horizon=False (test_v131_default / test_cli_default)."""
    if horizon is not None:
        return horizon
    return near_visual in MESH_LAYOUT


def resolve_cells(cells, near_visual):
    """The --cells value to use: the given one, else 64 in mesh mode and 32 in terrain mode."""
    if cells is not None:
        return cells
    return CLI_CELLS_MESH if near_visual in MESH_LAYOUT else 32
SERVER_VERSION = netfetch.SERVER_VERSION      # one place: the User-Agent carries it too
NEAR_VISUALS = ("mesh", "terrain", "detail")
# detail (2026-10-12, docs/research/2026-10-12-engine-limits-and-worldgen.md §6-7): the mesh layout
# (64 cells, the 512² block, the horizon) with the physics block drawn as the near ground: aerial photo
# as its base colour, the surface materials' own detail textures; far tiles under it are hidden or sunk
# as in terrain mode. MESH_LAYOUT: the modes on the mesh-mode tile layout; BLOCK_DRAWN: the block is seen.
MESH_LAYOUT = ("mesh", "detail")
BLOCK_DRAWN = ("terrain", "detail")
TUNNEL_NEAR_M = 40.0          # m round a teleport's spot searched for a tunnel's tube (tunnel_floor)
TUNNEL_FLOOR_UNDER_M = 2.0     # a tunnel floor this far under the ground at a teleport's origin: the car goes on the floor
SEA_CHECK_S = 15.0          # sea (--sea on): the water tiles planned again when the player enters another
LOW_ROAD_CELLS = 64             # map cells whose road points (seatiles.road_points) the sea plan keeps per connection
                            # 512 m square, or after this long (cells built meanwhile; seatiles.py)
VIEW_AWAY_M = 50.0              # m: a camera this far from the car centres what is drawn (Conn.camera_away)
PATCH_KEY = re.compile(r"[A-Za-z0-9_-]{1,64}")   # a terrain patch key (terrainpatch.lua)
FOCI_MAX = 16                   # other vehicles' collision foci taken from a pose (the mod's collisionfoci.lua)
FOCI_RANGE_M = 50000.0          # ... within this of the anchor's origin
FOCI_R_MAX_M = 640.0            # ... and radii at most this


def parse_foci(raw):
    """The pose's "foci" ([{x, y, r, trees}], the mod's collisionfoci.lua: other players' cars, traffic) as a tuple of
    (x, y, r, trees), FOCI_MAX at most, bad entries left out."""
    fast.require(557, "pose_foci")
    return fast._ef.pose_foci(raw, FOCI_MAX, FOCI_RANGE_M, FOCI_R_MAX_M)


GROUND_RESEND_M, GROUND_RESEND_S = 1.0, 1.5   # ground_ahead: sent on a change, else this often (the mod's
                                               # follow.GROUND_STALE_S is 3 s)
DETAIL_RING_M = 128.0           # detail mode: L-1 tiles this far beyond the block (forced())
IMG_WARM_MARGIN = 200.0         # m beyond the block's half width that warm_imagery fetches ahead
# The place the game's level start goes to (startplace.py) loaded while the game loads (preload.py "start").
# BNE_START_PRELOAD=off: not
START_PRELOAD = os.environ.get("BNE_START_PRELOAD", "on") != "off"
# The preloads of preload.py (hover, the pick's decision archives, the level start's place and its plans; all of its
# state on the event loop). BNE_PRELOAD=off: a pick's preload_place as before 2026-11-13 (Connection.preload_place_dev),
# a hover nothing
PRELOAD = os.environ.get("BNE_PRELOAD", "on") != "off"
_ANCHOR_ID_LOCK = threading.Lock()      # (Server.alloc_anchor_id)
_ABANDON_LOCK = threading.RLock()       # (Server.set_abandoned: the abandoned anchors and their file)
_ABANDON_SEQ = itertools.count()        # (each write's temporary file its own)
ABANDON_RETRY_S = 0.005                 # s before a failed abandoned-anchors write is tried again ...
ABANDON_RETRY_MAX_S = 1.0               # ... doubling to this, until it lands
ABANDON_RETRY_WARN = 20                 # tries before it is logged as a warning
# download_ahead: the raw data of the terrain blocks and road tiles ahead of a driving player, fetched into the
# disk caches before anything there is built (a block in a new area waited ~0.5-2 s on its elevation tiles,
# 2026-10-15). Points AHEAD_S s ahead on the straight path (at most AHEAD_MAX_M), at netfetch "prefetch"
# priority: only a host's spare tokens, so the builds' own downloads never wait for it
AHEAD_ON = True                 # --download-ahead
AHEAD_S = (10.0, 20.0, 30.0, 45.0, 60.0)
AHEAD_MAX_M = 4000.0
AHEAD_MIN_V = 8.0               # m/s: slower, the blocks around (and surface.prefetch's 3 km) cover it
AHEAD_MOVE_M = 150.0            # m the player moves before the next round
AHEAD_MARGIN_M = 250.0          # m around the block's half width at each point
# the road tiles' cells (landcover: surface.prefetch). With roads (surface.prefetch has them within 3 km, with the land
# cover on) and water, which a road tile otherwise fetched itself when it needed it (from KyzoFox's 1.5.4, PR #64)
AHEAD_CELLS = 4                 # map cells download_ahead fetches at once
AHEAD_FRONTIER_MAX = 4          # the time-to-reach tree's frontier points (its likely branches' data ends) fetched too
AHEAD_BATCH = os.environ.get("BNGE_AHEAD_BATCH", "on") != "off"     # a round's map tiles fetched in batches first
# Streaming by time to reach along the road graph (reach.py; the retro optimization study's section J, 2026-11-11): a
# fast car's road geotiles, prefetched terrain blocks, map cells, road plans and photos ahead follow the roads it is
# likely to take, in order of when it gets there, instead of a straight line by distance. BNGE_REACH=off: as before.
REACH_ON = os.environ.get("BNGE_REACH", "on") != "off"
AHEAD_LAYERS = ("roads", "buildings", "building_parts", "infrastructure", "water", "land_use")
# route_download: like download_ahead, but along the planned GPS route's own geometry (routeahead.py)
# instead of the player's current heading, since a road route can wander off that heading entirely.
ROUTE_AHEAD_ON = True            # --route-prefetch
ROUTE_AHEAD_MAX_M = 20000.0      # --route-prefetch-km * 1000 (15-25 km is sane; the user, 2026-10-22)
# the GPS's "Download along route" setting (the user, 2026-10-29: "options on pre downloading/generating along a gps
# route"): the route message's "download": off, ahead (ROUTE_AHEAD_MAX_M) or the whole route (at most this far)
ROUTE_DOWNLOAD_MODES = ("off", "ahead", "route")
ROUTE_429_TRIES = 3              # a route answered 429 (routing.openstreetmap.de's fair use) is asked again while it is
ROUTE_429_WAIT_S = 3.0           # the latest destination, after the host's Retry-After or this x the try ...
ROUTE_429_MAX_WAIT_S = 20.0      # ... at most this
ROUTE_SAME_DEST_DEG = 1e-5       # destinations this close (about a metre) are the same route planned again: the mod
                                 # re-sends its destination unchanged and a re-plan moves only the start
ROUTE_WHOLE_MAX_M = 500000.0
# A planned route's identity (Connection.route_points_ver: pre-cache's estimate and its confirmation must be of one
# route): drawn from this process-wide counter, never reset per connection, so a confirmation sent before a reconnect
# cannot match the new connection's route. Its start is random per process (a server restart starts elsewhere), under
# 2^40 so the Lua JSON (%.14g) carries it to the page and back exactly.
_ROUTE_VER_LOCK = threading.Lock()
_ROUTE_VER = itertools.count(1 + secrets.randbelow(1 << 40))


def next_route_ver():
    with _ROUTE_VER_LOCK:
        return next(_ROUTE_VER)


ROUTE_IMG_TRIES = 5               # a route download's ground-photo tile the limiter deferred: asked this often
ROUTE_RETRY_S = 2.0               # a deferred tile/cell backs off this long before the next one in the corridor
# (70 m/s until 2026-10-31: at 130-157 mph each block waited 2.5 s for its photo, then its stand-in, the edge guard
# holding the car; the user: "lower it or do whatever you need to do to get high speed driving viable". The stand-in
# has the roads painted in and the last photos' overlap now, so the swap to the photo shows less)
PHOTO_SKIP_V = 55.0             # m/s (123 mph): faster, a requested block goes with its stand-in photo too (make_heightmap)
FAST_BASE_V = 40.0              # m/s (89 mph): faster, a block waits at most BASE_FAST_WAIT_S for its photo after its
SMALL_FAST_BASE_V = 35.0        # m/s (78 mph): FAST_BASE_V on a small machine (budget.small: a Steam Deck)
BASE_FAST_WAIT_S = 0.15         # heights, then goes without it (block_base later): blocks took 0.6-3 s at 600 mph on a
                                # Steam Deck, mostly the photo (heights 0.1-0.4 s), and the game paused 11 times a minute
# A block the game asked for has its photo rendered in the other lane's block process, its own core (_base_process),
# with the imagery analyses on too (de-shadow, colour match: they live in this process; the photo is rendered again
# with them, base_refresh): here, beside the far tiles' and the vegetation's work under this interpreter's lock, its
# road paint (0.3 s alone) took 6-10 s and the blocks were ready 6-12 s after they were asked for, the edge guard
# holding the car at 105-189 mph (2026-10-31, tools/perfmon.py). BNE_URGENT_ELSEWHERE=off: here, as before.
URGENT_ELSEWHERE = os.environ.get("BNE_URGENT_ELSEWHERE", "on") != "off"
# A process of its own for the requested blocks' photos and stand-ins (detail mode) on a machine with this many CPUs:
# in the other lane's block process they queued behind its prefetch heights and photos, a stand-in made beside a
# block 1.6-4 s late at 100-200 mph down Manhattan (nyc_speed.py, 2026-11-02); not on a small machine (memory)
PHOTO_PROCESS_MIN_CPUS = 12


def photo_process(cpus=None, small=None):
    """Whether the requested blocks' photos get their process (PHOTO_PROCESS_MIN_CPUS, not on a small machine: the
    comment above said so, the code only counted CPUs until 2026-11-11, and a 16-thread 16 GB PC ran it at ~0.8-0.9 GB
    beside a ~9.7 GB server; BNGE_PHOTO_PROCESS=on / off overrides)."""
    force = os.environ.get("BNGE_PHOTO_PROCESS", "").lower()
    if force in ("on", "off"):
        return force == "on"
    import budget
    cpus = (os.cpu_count() or 0) if cpus is None else cpus
    small = budget.small() if small is None else small
    return cpus >= PHOTO_PROCESS_MIN_CPUS and not small
# A block waits at most this long for its stand-in photo started beside it (cold: the photo process queued behind
# imagery downloads and a block built in 1.4 s waited 99.5 s for it, nyc_speed.py --cold 2026-11-02)
STANDIN_WAIT_S = 1.0
QUICK_SYNC_MAX_V = 150.0        # m/s (335 mph): slower, a block built ahead gets its stand-in photo before it is ready (224 mph left a player at 230 mph with brown flashes)
RECENT_FULL = 2                 # full ground photos kept for the stand-ins' overlap (write_quick_base)
QUICK_SHARE_WAIT_S = 30.0       # Server._quick_once: a caller waits this long for the stand-in being made
QUICK_MADE_KEPT = 256           # blocks whose stand-in file names _quick_once remembers
QUICK_BASE_PX = 256             # a block's stand-in photo (write_quick_base): the imagery alone, 4 m texels on a 1 km block
# A block's stand-in photo drawn from the far tiles' textures on disk first (write_quick_base, earthfast.far_standin):
# the ground the far field showed there, on the block's own geometry, no imagery tile read or fetched. Made in the photo
# process, the stand-in queued behind full photos waiting on their downloads (a NJ drive 2026-11-21: p50 3.3 s, p90 14 s
# after its block was asked for) and blocks came without one: the level's flat brown base, or with
# PHOTOLESS_FAR_GROUND the far tiles at their own height over the drivable block (the user, 2026-11-21: "im driving
# through the old lod terrain sometimes with the solid ground being under it"). BNE_FAR_STANDIN=off: as before.
FAR_STANDIN = os.environ.get("BNE_FAR_STANDIN", "on") != "off"
FAR_STANDIN_MIN_SHARE = 0.9     # _stand_in takes the far textures alone when they cover this much (the rest filled round)
# A full photo with texels no imagery source covered (the renderer's brown fill, "none") is refused this many times per
# block (base_refresh tries again, the far ground's photo shown meanwhile), then taken as it is: a source with a lasting
# hole (no tile there, ever) would otherwise render the block's 4096² photo again every few seconds for good
BASE_NONE_TRIES = 3
BASE_NO_STANDIN_MAX_S = 8.0     # a block with no stand-in possible waits this long at most for its photo
# A teleport's provisional first block waits this long at most for its photo after its heights, then goes with its
# stand-in (made beside it), the photo swapped in when done (_base_later): the car placed ~1-2 s sooner on a fresh place
PROVISIONAL_BASE_WAIT_S = 0.3
# Queued work the car has left behind while driving is dropped, not built (Server.left_behind; the user, 2026-11-11:
# "use this to improve loading during driving as well"): a spot this far from every player on its anchor and behind
# each (against their velocity), or LEFT_FAR_M from all of them whatever the way. The mod drops road tiles past
# roads.DROP_M (960 m) anyway.
LEFT_BEHIND_M = 2000.0
LEFT_FAR_M = 8000.0
LEFT_MIN_V = 3.0                # m/s: slower, "behind" means nothing (only LEFT_FAR_M counts)
PADS_REFRESH_IN_USE = os.environ.get("BNGE_PADS_REFRESH", "on") != "off"     # (Connection.pads_refresh; A/B runs)
# Full priority loading (the settings page's teleportPriority) squeezes the game onto two cores only with this on
FULL_PIN_GAME = os.environ.get("BNGE_FULL_PIN_GAME", "off") == "on"
REVISIT_BASE_WAIT_S = 2.0       # s a block whose final photo is in the revisit cache waits for it at most (make_heightmap)
BASE_WAIT_S = 2.5               # ... and slower, this long: a slow photo held the heightmap thread and the blocks behind
                                # it (a city's first visit at 127 mph: 4.75 s for one photo, the next block 7.8 s and the
                                # car at the edge of its ground; a 4-core PC's photos took ~26 s, GitHub #496); it then
                                # goes with its stand-in, the photo after it (block_base)
FAST_KEEP_S = 20.0              # ... and this long after it last was: a car the game holds for its ground (the drop
                                # hold, the edge guard) reports no speed, and its next block waited for its photo
                                # again (5-10 s at 500 mph on a first visit, Indianapolis 2026-10-30: held half the time)
TRASH_DIR = "trash"         # in the cache: folders of the game's user folder moved out to be deleted (_rmtree_outside)
FAR_FIRST_HOLD_S = 240.0    # the least urgent far content waits at most this for a place's first far field
PROGRESS_S = 0.5            # load_progress at most this often (Connection.send_progress)
ANCHOR_PROGRESS_S = 2.0     # first ground: phase heartbeat, independent of the worker's optional tile counts
GROUND_WAIT_S = 90.0        # a block's photo still to be drawn again counts as loading this long at most
PERF_LOG_LINES, PERF_LOG_CHARS = 40, 2000   # a perf_log message's lines and characters a line, at most
SLOW_BASE_S = 3.0               # a base photo slower than this is logged with its stages
BASE_RENDER_PX = 1024           # detail mode: the block's base photo as the imagery renders it (the 1 km block: 1 m a
                                # texel; USGS is ~1.9 m, NAIP 0.6 m)
BASE_PX = 2048                  # ... and as the game gets it: enlarged (a plain resize), then the roads, pads and rock
                                # painted in at 0.5 m a texel (at 1 m the asphalt's edges blurred into the ground and
                                # the sand and the trees' green into the road: the user, 2026-10-28)
# The terrain shader samples a block's base colour half a sample on (block-local sample coordinates + 0.5): a photo
# over the block's own square showed every road painted into it a metre south-west of its lines and edge decals
# (painted dots against objects at the same points, in game 2026-10-28; the user: "the decals are still offset").
# The photo is rendered over the square moved back by that much.
BASE_SHIFT_M = heightmap.SQUARE / 2
# A block's base photo made again (Connection.base_refresh) and back with the same pending set, nothing new since: no
# progress (this process says its data is here, base_ready; the block process's render still finds something missing
# there: its own fits, vegetation or road cells). Its next try waits BASE_BACKOFF_S, doubling to BASE_BACKOFF_MAX_S, and
# no longer once something changed (BaseStale marks, base_ready False then True, the snow, the photo size). Before, it
# was rendered again at every pose: 464 renders of the start block in 11 min, the block process busy (tq548, run12).
# Only when the next try is made: never what a render makes. (Capped at a minute: a block process's state that clears
# with nothing this process sees, its own fits or cells, is not tried 5 min late.)
BASE_BACKOFF_S = 5.0
BASE_BACKOFF_MAX_S = 60.0
BASE_PROBE_S = 1.0          # s between looks at a waiting block's data (base_ready) and marks
# (base_ready is sampled there, not watched: a False between two looks (a vegetation cell built short expiring and
# built again within the second) is not seen, and the block waits on to BASE_BACKOFF_MAX_S. Seen exactly, it would need
# a readiness count in vegetation, mapdata and genground (in the revisit code key: every kept item made again) or
# base_ready asked at every pose while it waits (photo_refresh_key skips it then). A cell built short in the block
# process is its own for SHORT_RETRY_S (60 s) anyway: a sooner try there finds it short again. Codex tq548 round 1.)


def _base_clock():
    """(the clock of base_refresh's waits: tests hand in their own)"""
    return time.monotonic()


class BaseStale(set):
    """Server.base_stale: a set that numbers each block's marks (add, update) from one counter, so a block waiting
    after no progress (base_refresh) sees a new reason to be made again (a snow change, the imagery analyses, a new
    size: any of the places that mark it) even while it was stale already. A block's number goes with it (discard).
    add(key, news=False): a render's own re-mark of its block (Server._base_kept: still pending), not news: a block
    marked already keeps its number (a block not marked gets one). The Rust photo_refresh_key only asks `in`."""
    __slots__ = ("marks", "_seq")

    def __init__(self, *a):
        super().__init__(*a)
        self.marks = {}
        self._seq = itertools.count(1)

    def add(self, key, news=True):
        if news or key not in self.marks:
            self.marks[key] = next(self._seq)
        set.add(self, key)

    def update(self, *its):
        for it in its:
            for key in it:
                self.add(key)

    def discard(self, key):
        # (the set first, the mark after; add the other way round: an add and a discard from two threads (the event
        # loop, an executor) can leave a block without its mark (its next mark news), never a mark without its block)
        set.discard(self, key)
        self.marks.pop(key, None)


def _base_procs(s):
    """(base_refresh) The block process a refresh renders in, as (its pool, the pool's processes made again so far,
    generations swapped): another pool or a new process has none of the per-process state (its fits, vegetation and
    road cells, what it gave up on) a render back with the same pending found missing (_base_backoff_probe)."""
    bp = getattr(s, "block_pools", None)
    pool = getattr(s, "photo_pool", None) or (bp[LANE_PREFETCH][0] if bp else None)
    return pool, getattr(pool, "respawns", 0), getattr(pool, "rotations", 0)


def _same_procs(a, b):
    return a[0] is b[0] and a[1:] == b[1:]


def _base_wait_drop(s, key, *infos):
    """(base_refresh) Block key's wait ends: its deadline off its hm entry and off the ones given (a copy of the entry,
    the one in its place now), where it is still this wait's (a copy carries it: dict(old), a version swap)."""
    e = getattr(s, "base_backoff", {}).pop(key, None)
    if e is not None:
        for info in (e["info"],) + infos:
            if info is not None and info.get("baseRetryAt") == e["at"]:
                info.pop("baseRetryAt", None)


def _pending_names(pending):
    """(a base photo's pending set for the log: its markers' names, the analysis regions as they are)"""
    if not pending:
        return "-"
    return ",".join(sorted(str(p[0]) if isinstance(p, tuple) and len(p) == 1 else str(p) for p in pending))


BASE_AO_VFS = "/levels/beamng_earth/art/terrains/bngEarth_base_ao.png"   # every surface layer's aoBaseTex
# The ground photo sizes the mod may choose (its graphics setting groundPhoto, the 'graphics' message's photoPx; the
# user, 2026-10-28: "much more control in the graphics settings"): the level ships the flat base maps of each
# (tools/make_level_assets.py BASE_SIZES: BASE_PX's under the old names, the others with a _<px> suffix), and every
# layer's aoBaseTex is the one of the size in use, so the packed cache entry's key (terraincache.base_key) follows it.
# Measured 2026-10-28 (quality-presets notes): 4096 costs ~1-3 s a block on a PC, 6-12 s on a Steam Deck.
BASE_SIZES = (1024, 2048, 4096)


def base_ao_vfs(px):
    """The level's flat AO map of ground photo size px (every surface layer's aoBaseTex at that size)."""
    return BASE_AO_VFS if px == BASE_PX else f"{BASE_AO_VFS[:-4]}_{px}.png"
# The kept base photos' own version (base_revisit_key): earthd.py is not in the revisit code key (revisit.source_closure
# takes the modules that call revisit.key / load / store, and this one calls them as revisitmod), so a change here to how
# a block's photo is made (write_base, write_quick_base's overlap, _base_in's arguments, BASE_SHIFT_M) bumps it, or a
# place visited before keeps the photo the older code made. blockworker.base_photo and genground.py are in the code key.
# 3 (2026-11-27, earthfast 650): the packed copy's mips in integers (bc7.mips: the far textures' chain, no longer the
# float one; within one sRGB step, other bytes), so a kept photo of the float chain is never shown beside new ones
# 4 (2026-12-04, tq279): one snow spec per photo job (SNOW_LIVE); the older path read the snow again for the render after
# its key's, and could keep a snowy photo under the dry key (Codex P1 on the weather defaults): those entries never taken
# 5: align generated mountain colours with surrounding meshes, including older revisit generations.
BASE_PHOTO_VERSION = 5
# The road paint's compatibility part of a kept base photo's key (tq340, Codex r340dry P2 #3): the ordinary key already
# changes with the code (code_key: surface.py, paintlist.py, the native module), but the opt-in stale revisit
# (BNE_STALE_REVISIT=on) looks up an older generation's photo under its code and the SAME other parts, and could show a
# photo painted before the road tones' green-cast cap (earthfast 699) next to one painted after. A part no older
# generation wrote: their photos are never a stand-in. Of the stale-served kinds (revisit.STALE_KINDS: roadsg, rskin,
# vegg, signs, basephoto) only basephoto holds painted road pixels; far textures and terrain blocks are not stale-served.
# A named part, not a BASE_PHOTO_VERSION bump: two branches bumping the same number would alias each other.
BASE_PAINT_PARTS = (("paint", "road-tone-cast-v1"),)
# (a base photo helper's snow argument not given: read now, Server.base_snow. Every photo job hands its one snapshot on:
# _base_photo, _base_kept_photo, base_refresh; None is a snapshot of no snow)
SNOW_LIVE = object()
BASE_AO = 251                   # its flat value (tools/make_level_assets.py)
GRAPHICS_SCALE = (0.5, 3.0)     # the 'graphics' message's scales are clamped to this (Connection.set_graphics)
# Screen-space LOD (the mod's lodPx setting, the 'graphics' message; Connection.view): tau is clamped to LOD_PX_MAX; the
# pixels per radian are the most of the last LOD_PPR_WINDOW_S seconds (a zoom out does not merge the ground at once)
# and at most LOD_PPR_ZOOM times those of a LOD_BASE_FOV_DEG camera (a zoomed-in camera does not pull in the world)
LOD_PX_MAX = 8.0
LOD_PPR_WINDOW_S = 5.0
LOD_BASE_FOV_DEG = 60.0
LOD_PPR_ZOOM = 2.0
LOD_ERRS_MAX = 400000           # known tile errors kept (Server.lod_errs / glod_errs, oldest dropped first)
VIEW_CAP_MIN_M = 1000.0         # ... and its fixed view distance (viewM, the far field's radius cap) to at least this
                                # (1 km, the settings' least: players asked for under 20 km, 2026-11-14)
DETAIL_ROAD_LIFT = 0.025        # detail mode: road surfaces over the drawn block, within roadmesh.FOLLOW_TOL of it (0.05
                                # before, over a coarser surface it still cut through on hills: the tyres sank into it,
                                # the user 2026-10-20)
TEX_NEAR, TEX_FAR = 256, 256    # 32 cells: texture edge (px) of the two finest levels / of the others (512
                                 # near was 15x finer than USGS: no visible gain for 2x build time and VRAM);
                                 # --tex gives one per level (64 cells: farfield.TEX_DEFAULT)
SESSION_MARKER = ".earthd-session"
SESSION_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")     # Server.sid's form (a session folder's name)
# The engine caches every loaded .dae as a .cdae under <user-dir>/temp/<VFS path, lower-cased>
# (seen in-game: temp/beamngEarth/<sid>/far_*.dae -> temp/temp/beamngearth/<sid>/far_*.cdae,
# 1.8 GB / 24k files after one v1 session). Those caches are deleted along with their sources.
# Server-written .cdae tiles (the default) have no such duplicate.
CDAE_ROOT = ("temp", "temp", "beamngearth")
PLACE_PREVIEWS_MAX = 100     # place pictures made per request (a long list: the rest next time)
# the status bar's place names of a region not on disk yet (where(), placenames.py): fetched as a background job,
# asked again this often while Overture's hosts are busy with the world's downloads, this many times at most
WHERE_PLACE_RETRY_S, WHERE_PLACE_TRIES = 5.0, 60
# the modding API's places (Connection.places): incomplete requests waiting for their cells at a time, and how long
# each waits (tries x WHERE_PLACE_RETRY_S: 2 min, then its last answer says it is still incomplete)
PLACES_FOLLOWUPS, PLACES_TRIES = 4, 24
# the modding API's towns (Connection.towns): the radius and count when the request names none (placenames caps both)
TOWNS_RADIUS_DEFAULT_M, TOWNS_LIMIT_DEFAULT = 20000.0, 50
# The modding API's ground heights (api.groundHeight 1.13, the mod's ground.lua; the 2026-11-27 AWS Tornado study):
# at most this many points a request; each read from the DEM at the zoom whose pixels are about its distance from the
# origin / GROUND_FAR_PX_DIV (the far tiles' own scale), at least GROUND_FAR_PX_MIN m.
GROUND_POINTS_MAX = 512
GROUND_FAR_PX_DIV, GROUND_FAR_PX_MIN = 48.0, 16.0
GROUND_COORD_MAX = 2.0e7        # m from the origin: past half the earth's circumference a coordinate is nonsense
GROUND_TASKS = 4                # ground requests running at once per connection (the ui_pool is shared)

HM_CACHE = 48               # heightmaps kept, the protected ones with them (6 before 2026-10-30: a fast player's
                            # prefetched chain (PREFETCH_CHAIN) was evicted before the mod asked for it and built again;
                            # 16 until 2026-11-19: a lap of a race track (Daytona, 4 km, ~20 blocks asked for and as
                            # many prefetched) evicted every block before the car was back on it, each built again
                            # every lap with a stand-in photo or none. Least recently used first; ~17 MB of files a
                            # block (heights, .ter, masks, photos and their packed copies), ~0.8 GB at 48)
HM_CACHE_TIER = {"small": 32, "lean": 16, "emergency": 16}  # at most this many on a smaller machine's tier (budget.TIER)
TERRAIN_STUCK_S = 90.0      # s: a terrain request still building this long is logged once (prepare_terrain)
HM_KEEP_COMMITTED = 3       # the current terrain and the last two
HM_KEEP_SENT = 2            # terrains handed to the mod but maybe not committed yet
# Generated far-tile files kept per server, by layout: a 64-cell tile is ~3.7x the bytes (348 KB)
# and a pose needs ~300 tiles instead of ~811 (docs/V1_4_SPEC.md §3.1).
TILE_CACHE = {32: 6000, 64: 2500}
# (the far slot leases' native interface is identified by name, not by this counter: fast.require_far_lease)
TILE_EVICT_SLACK = 0.05         # a full far-tile cache is evicted this far under its cap at once (Server._tile_done)
HM_THREADS = 4
HM_REQUEST_THREADS = 2          # Server.hm_req_pool: the request lane's (they wait on its block process)
LAG_TICK_S, LAG_REPORT_S = 0.1, 0.25     # the event-loop stall report (-v)
FIN_WORKER_WINDOW, FIN_WORKER_MIN_TRIES, FIN_WORKER_SHARE, FIN_WORKER_PROBE = 40, 10, 0.3, 5   # (fin_worker_worth)
FIN_WORKER = os.environ.get("BNGE_FIN_WORKER", "1") != "0"     # (A/B: 0 renders them all here, as before)
# A far texture rendered here has its roads painted in a far-tile process (road_faces, blockworker.far_paint), where
# the cells' paint lists are kept (paintlist.py); 0: painted here (the same paint lists, the same pixels)
PAINT_WORKER = os.environ.get("BNGE_PAINT_WORKER", "1") != "0"
NAV_LEAD_S, NAV_LEAD_MAX_M = 12.0, 500.0     # the nav graph's centre ahead of a moving car (navgraph.WINDOW_M 1100)
LAG_STALL_S = 2.0                     # s: a stall this long is logged without -v (its stack, then its length)
LAG_DUMP_S = 300.0                    # s: at most one every-thread stack dump per this long (a stall's)
# The event loop's thread a step above the server's other threads (budget.raise_thread, Windows): a block built 17 s
# earlier held the car at the edge until the loop answered its request (A13 at 200 mph, 2 server cores, 2026-11-04;
# GitHub #725). BNGE_LOOP_RAISE=0: as the others, as before
LOOP_RAISE = os.environ.get("BNGE_LOOP_RAISE", "1") != "0"
# ms the interpreter lock is held before a waiting thread is let in (Python's own: 5): the event loop waits up to this
# long behind each busy thread. BNGE_SWITCH_MS=0: Python's own, as before
SWITCH_MS = float(os.environ.get("BNGE_SWITCH_MS", "2") or 0)
ROAD_PROCESSES = 2              # road-tile processes (--block-process on, --roads on)
# s a road tile may take in its worker before it is given up and its workers restarted (build_roads_tile): a first
# visit's slowest tiles take ~1 min on a busy 6-core laptop and several times that on a Steam Deck, where a tile given
# up at 2 min would be built and given up again for good; BNGE_ROAD_TILE_TIMEOUT=<s> to change it
ROAD_GEO_SLOW_S = 3.0           # a road geotile slower than this is logged (queue and build)
VEG_GEO_BATCH = 32              # trees geotiles one road-process job builds at most (_veg_geo_job): its nearest wait
                                # for the rest of it
VEG_GEO_PER_POSE = 64           # trees geotiles asked for at once when the road processes build them: two jobs' worth
SLOW_SELECT_S = 0.25            # a far-tile selection (update_far, on the event loop) slower than this is logged
SELECT_SLACK_EPS = 1e-3          # m: a pose skips the far selection only when it moved less than its slack by this much
WORLD_WARM_Z = 7                # the rough earth's tiles (Server.start_world_warm): 16,384, ~260 km at the equator
WORLD_WARM_CONC = 2
EYE_LOD_MIN_M = 3000.0          # an eye above this: the far tiles' detail by the 3D distance (eye_clearance)
MAP_HIGH_EYE_M = 40000.0        # an eye above this (the 3D map): the finest global tiles are leaves (farfield.select_global)
MAP_RAMP_START = 0.125           # the 3D map at a new anchor: K x this first (Conn.commit_anchor) ...
MAP_RAMP_STEP = 2.0              # ... times this each time that far field is done, up to 1
MAP_OUT_OF_VIEW_K = 3.0          # the 3D map: tiles off the screen chosen as if this many times as far (map_cone)
# A teleport's far field coarse first (the user's goal 2026-11-11, "sub-second world gen even with a clear cache": the
# whole horizon within seconds, then refined). A cold Missoula took 20-35 s to its first far tile (the nearest tiles
# are graded like the block and waited for the road plans of a place never seen, every worker on them; the next ones,
# L1-L2, carve the sea floor and waited for the water's map data) and 45-90 s to the horizon, built last (nearest
# first). Now the first selection is the coarse one: K x FIRST_RAMP_K and nothing finer than the global far tiles
# (farfield.select_global's anchor_nodes off; FIRST_RAMP_MIN_LEVEL without them): no map data waited for, no forced
# block ring, no screen-space split; ~80 tiles about two levels coarser than the final ones at each distance, the same
# for every anchor, built while the first block is (Connection.prebuild_coarse). Once they are all shown (or after
# FIRST_RAMP_MAX_S) the full selection, its swap groups each a coarse tile and the finer ones under it. The block
# (1 km) covers the ground round the car meanwhile (the coarse tile under it sinks: farfield.lua 'partial'). Cold
# Missoula / Rock Springs / Laramie / Cody / Sheridan (tools/farprobe.py): half the horizon shown 1.8-3.4 s after
# the request, 90 % 3.3-5.9 s (31-62 s and 42-77 s before); a revisit 1.3 s / 1.6 s (5.8 / 8.0 s); far_done and CPU
# about the same (the full far field's photos: USGS's ~1900 requests at our 50 a second).
FIRST_RAMP = os.environ.get("BNGE_FIRST_RAMP", "1") != "0"
FIRST_RAMP_K = 0.25
FIRST_RAMP_MIN_LEVEL = 3        # (= farfield.GLOBAL_MIN_LEVEL: the anchor's own levels, sea-carved and graded, below)
# ... their textures at most this many px (FIRST_RAMP_NEAR_PX at level 3, the nearest; their photos two zooms coarser
# than at 512 px: a sixteenth of the requests). EOX allows ~40 requests a second (eox-rate-limit): at 256 px the
# coarse cover's ~300 photo tiles were most of its 7 s at a cold Powell, 2026-11-11. A coarse tile the full selection
# keeps is rendered again at its own size (Connection._stream: stale when sent after the coarse step).
FIRST_RAMP_TEX_PX = int(os.environ.get("BNGE_FIRST_RAMP_PX", "128"))
FIRST_RAMP_NEAR_PX = 256
# ... from these photos alone (Server.coarse_texture): the project's own Sentinel-2 packs first where the CDN switch has
# them in the chain (one request for 8 x 8 tiles; the full texture takes them at those zooms anyway, so the coarse step
# now looks like what replaces it), EOX for the finer zooms (z13+) and without them. EOX's own throttling hits every
# player (the user, 2026-11-11): its coarse-cover tiles (~60-100 a cold French teleport, z7-z12) were fetched only for
# a step the full texture replaces. BNGE_COARSE_EOX=1: EOX alone, as before. EOX is its 2016 mosaic (CC BY 4.0) since
# 2026-11-23: its 2018+ ones are CC BY-NC-SA.
FIRST_RAMP_CHAIN = (("eox2016",) if os.environ.get("BNGE_COARSE_EOX") == "1" else ("bngs2", "eox2016"))
FIRST_RAMP_MAX_S = 12.0
# Far tiles that wait for the place's map data (Connection.graded: graded under the roads like the block at levels
# <= 0, the sea floor carved to L2) in flight at most this share of the far workers (at least one): at a place never
# seen their road plans and water take 6-25 s (the map data's first download) and the nearest ten held every worker
# meanwhile, nothing else built (Missoula, Twin Falls 2026-11-11). Once the data is in they take ~100 ms; with nothing
# else left to build they take every worker (the cap orders, it never leaves a worker idle).
GRADED_SHARE = float(os.environ.get("BNGE_GRADED_SHARE", "0.5"))     # (1: no cap, A/B runs)
MAP_ZOOM_RAMP_K = 8.0            # the 3D map's eye this many times lower than before: coarse first again (on_pose)
MAP_FOCUS_MAX_M = 1200000.0      # a map_focus farther from the anchor than this is ignored (mod map3d REBASE_M)
FAR_TRACE = os.environ.get("BNGE_FARTRACE") == "1"     # (tools: every far tile sent, logged)
MAP_TEX_PX = 512                # the 3D map's far textures at least this (Server.tex_size) ...
MAP_TEX_MAX_LEVEL = 2           # ... up to this level (coarser ones: 4x the photo tiles each, and EOX answered 403 to
                                # ~135 requests/s with every level at 512 px and no cap, 2026-11-07)
MAP_TEX_OFF_PX = 128            # the 3D map: a far tile's texture off the screen (Server.tile_tex_px) ...
MAP_TEX_MIN_PX = 128            # ... never under this on it ...
MAP_TEX_OVERSAMPLE = 1.5        # ... and at most this many texels per screen pixel of its edge
MAP_SCREEN_H = 1440.0           # ... for a screen this many pixels high
FAR_LAZY_EVERY_S = 2.0          # Connection.far_lazy_tick: the larger far tiles' best photos queued this often at most
FLY_TEX_EYE_M = 300.0           # flying higher than this over the ground: textures as fine as on screen too
MAP_TEX_UPGRADE_S = 1.0         # shown tiles checked this often for a larger texture as the camera turns
MAP_LOD_SCALE = 1.25            # ... and their detail reaching this much farther (Connection.kfun)
MAP_DETAIL_EYE_M = 3000.0       # the 3D map's view frame: roads, trees round its target only below this eye ...
MAP_BUILDINGS_EYE_M = 10000.0   # ... the buildings below this one (the user, 2026-11-07: "make buildings start rendering
MAP_BLD_FAR_EYE = 1.0           # further out"), the far ones to this many times the eye's height ...
MAP_BLD_FAR_MAX_M = 6000.0      # ... at most this far,
MAP_BLD_SKY_EYE = 3.0           # the skyline to this many times it ...
MAP_BLD_SKY_MAX_M = 20000.0     # ... at most this far (Connection.building_reach)
VIEW_ANCHOR_Q = 1 / 32          # the 3D map's view-only anchors' height quantum (m): no survey, no block driven on
# s a road tile's job may run before it counts as hung and its processes are restarted, unless they still use CPU
# (busy: waited for on, up to pools.HUNG_CEILING_X times this; central London's first visit, 2026-11-13)
ROAD_TILE_TIMEOUT_S = float(os.environ.get("BNGE_ROAD_TILE_TIMEOUT", "") or 300.0)
# BNGE_LIVE_LATE=1: a live road geotile's rebuild after a short build goes to the late pool (retry_live: its lidar
# waited for, a fresh planning state), as 1.11.0 did. Off by default (tq294): there it queued behind late jobs of up to
# LATE_TIMEOUT_S and held one of the tracker's BUILD_PER_POSE slots meanwhile, four such waits starving every tile the
# mod lacked (the loading line stuck at 94-97 %); a swap's rebuilds keep that route (build_roads_geo). Scheduling only:
# the road pool runs the same job with the same arguments as a first build; its content is LateWork's kept copy once
# there (blockworker._geo_content reads the revisit cache first), and a short result is never kept, so which pool runs
# it enters no key and no kept byte.
LIVE_LATE = os.environ.get("BNGE_LIVE_LATE") == "1"
# s past ROAD_TILE_TIMEOUT_S a road process's job may run before its pool's watchdog restarts the processes (pools
# hung_s): the road tiles' own wait recycles first; this catches jobs whose waiters have no timeout (GitHub #1058)
ROAD_HUNG_EXTRA_S = 60.0
WORKERS = 3                     # far-tile workers (--workers): while driving (FAR_DRIVE)
FAR_DRIVE = 3
FAR_MAX_DESKTOP = 10            # ... up to this many with the 3D map open / the loading boost (desktops, budget.py)
# The lean memory tiers (budget.tier: an 8 GB machine, a 4-6 GB one): their pools by LEAN_PROCS (main_async), the far
# buildings in the road-tile process, the process counts machine_profile sets. BNGE_LEAN_POOLS=off: the small
# profile's pools (a process per block lane, the far tiles' and the far buildings' own) with the lean caches and counts
LEAN_POOLS = os.environ.get("BNGE_LEAN_POOLS", "on") != "off"
# How many processes the lean tiers' server runs in all (BNGE_LEAN_PROCS): 4 = the server, one block process for both
# lanes, one road-tile process (the far buildings in it), one far-tile process; 2 = the server and one road-tile
# process (the blocks and the far tiles in the server's threads: one copy of the map data instead of three); 1 =
# everything in the server's process (--block-process off). Measured 2026-11-12 (drive_mem: a cold Baltimore at 30 mph
# then I-95 at 60 mph, the Low preset's graphics, the server in a 2.5 GB scope with 2 GB of swap): 4 processes peaked
# at 4.2 GB (swap full), 2 at 3.1 GB (swap ~1 GB), both with every terrain block in time (p90 1.1-1.2 s) and ~400 road
# tiles; 1 peaked at 3.1 GB too but had 10 of 17 blocks late (p50 5.8 s, p90 20 s), a quarter of the road tiles and a
# tenth of the far tiles (everything under one interpreter lock). The small profile's eight processes were killed by
# the scope's memory limit in a minute. The emergency tier (a 0.9 GB scope, 2 GB of swap, its extras off: EMERGENCY_OFF)
# with 2: 6 of 32 blocks late (p50 1.6 s, p90 4.5 s), ~300 road tiles; with 1: 24 of 29 late (p50 7.6 s), 209.
LEAN_PROCS = {"lean": 2, "emergency": 2}
# The small tier (a Steam Deck, a 16 GB PC: a RAM limit of ~4.8-6.5 GB by Auto) in the compact layout too: one block
# process for both lanes, the far buildings in the road-tile processes (SMALL_ROAD_PROCESSES of them, each replaced
# after budget.tasks_per_child() jobs once over budget.tasks_keep_mb()), one far-tile process;
# 5 processes instead of 8-9. Measured 2026-11-12: the
# small layout's server held 8-9.7 GB on a Steam Deck (swap full, the edge guard holding the car 18-23 % of a 40 mph
# drive) and 11.6 GB private on a 16 GB Windows PC (the game's working set trimmed to 1.2 GB); with its RAM limit
# (memwatch.py) a game-less cold Baltimore stayed at 6.4-8.1 GB against 5 GB in eight processes: a fresh worker alone
# holds ~0.4-0.5 GB and the server's own ~2 GB. BNGE_SMALL_COMPACT=off: the small layout.
SMALL_COMPACT = os.environ.get("BNGE_SMALL_COMPACT", "on").lower() not in ("off", "0", "false", "no")
# The emergency tier's server arguments turned off (machine_profile): the trees, the gas stations, the airports' runway
# grading. BNGE_EMERGENCY_TRIM=off keeps them.
EMERGENCY_TRIM = os.environ.get("BNGE_EMERGENCY_TRIM", "on") != "off"
EMERGENCY_OFF = ("trees", "gas_stations", "airports")


def lean_processes(tier):
    """The lean tier's process count (LEAN_PROCS; BNGE_LEAN_PROCS 4, 2 or 1 overrides)."""
    v = os.environ.get("BNGE_LEAN_PROCS", "")
    if v in ("1", "2", "4"):
        return int(v)
    return LEAN_PROCS.get(tier, 4)


FAR_ELASTIC = os.environ.get("BNGE_FAR_ELASTIC", "on") != "off"     # ... those past FAR_DRIVE only while used (pools.py)


class DynGate:
    """A semaphore whose limit is read at each acquire (limit(): an int >= 1)."""

    def __init__(self, limit):
        self.limit = limit
        self.busy = 0
        self.cv = threading.Condition()

    def __enter__(self):
        with self.cv:
            while self.busy >= max(1, int(self.limit())):
                self.cv.wait(0.25)          # (the limit can rise meanwhile: the map opened)
            self.busy += 1
        return self

    def __exit__(self, *exc):
        with self.cv:
            self.busy -= 1
            self.cv.notify_all()
        return False
TRACE_S = 60.0                  # BNGE_TRACEMALLOC: seconds between the memory reports ...
TRACE_TOP = 15                  # ... and the allocation sites in each
PROVISIONAL_ELSEWHERE = os.environ.get("BNGE_PROV_HERE") != "1"   # a teleport's first block in a block process
# The road plans this process's own work asks for (its far tiles' ground, lakes, tunnels) are made by the prefetch
# lane's block process, not on this process's threads (Server.plan_elsewhere; BNE_PLAN_ELSEWHERE=off: here, as before)
PLAN_ELSEWHERE = os.environ.get("BNE_PLAN_ELSEWHERE", "on") != "off"
FIRST_FANOUT = os.environ.get("BNE_FIRST_FANOUT", "on") != "off"   # (Server.plan_first; off: the block's process plans them)
FIRST_FANOUT_CPUS = 8       # threads the server's processes may run on (server_threads) for plan_first to hand cells out
WARM_SPLIT = os.environ.get("BNE_WARM_SPLIT", "on") != "off"     # (Server.warm_roads; off: both lanes plan ahead)
PLAN_ELSEWHERE_S = 120.0    # s a cell's plans are waited for from there before they are made here after all
LANE_REQUEST, LANE_PREFETCH = 0, 1     # Server.block_pools: the blocks the mod asks for / the prefetch
# A block whose deck seat was built from stand-in inputs (seatComplete False) is built again later (Server._hm_done,
# Connection.roads_refresh): SEAT_RETRY_S after the first such build, 2 ** SEAT_RETRY_SHIFT (4) times longer after each
# further one, at most SEAT_RETRY_MAX_S; sooner (SEAT_INPUT_MIN_S after the last build) once a new input is in
# (Server.seat_input). tq187: retried every 3 s for good, one block was built 23 times in 30 min, each queued 38-72 s in
# the late pool ahead of the next block the mod asked for. Scheduling only: what a build makes does not depend on it.
# Whole seconds and integer shifts (no pow: the project's no-platform-maths rule, test_determinism).
SEAT_RETRY_S = 3
SEAT_RETRY_SHIFT = 2
SEAT_RETRY_MAX_S = 600
SEAT_INPUT_MIN_S = 30.0
# a repaint of the block in use (Connection.roads_refresh / pads_refresh) that failed or was abandoned: its mark back, asked
# again after REPAINT_RETRY_S, doubling to REPAINT_RETRY_MAX_S (Server.repaint_failed; Codex stallfix #7: the old short
# revision stayed for good)
REPAINT_RETRY_S = 5           # (whole seconds, doubled by an integer shift: repaint_retry_s)
REPAINT_RETRY_MAX_S = 120


def seat_retry_s(n):
    """s (an int) before a block whose deck seat was short n builds in a row is built again (Server._hm_done)."""
    return min(SEAT_RETRY_MAX_S, SEAT_RETRY_S << (SEAT_RETRY_SHIFT * min(max(int(n), 1) - 1, 16)))


def repaint_retry_s(n):
    """s (an int) before a repaint that failed n times in a row is asked again (Server.repaint_failed)."""
    return min(REPAINT_RETRY_MAX_S, REPAINT_RETRY_S << min(max(int(n), 1) - 1, 16))


FAR_SPARE_THREADS = 32      # far threads beyond the far workers (Server.tile_pool; compute sharing v1's helper slots before)
HM_BUSY_TILE_WORKERS = 1    # far tiles built at once while a physics block is building in the server process (an
                            # anchor's first, or every one with --block-process off; the block processes' blocks do
                            # not share its interpreter: far tiles one at a time behind them were most of a Steam
                            # Deck's far field time, blocks building nearly all the time while driving, 2026-10-20)
WARM_STEPS_S = (0.0, 10.0, 20.0, 30.0)   # s ahead on the player's straight path whose road cells are planned early
# ... and at least this far (m, each step's): at city speeds 30 s was 540 m, inside the cell the car was in, and the
# next cell along its way came among the WARM_AROUND ones in the grid's order (2026-11-13)
WARM_STEPS_MIN_M = (0.0, 400.0, 800.0, 1200.0)
WARM_AROUND = 2000.0        # m: and every cell this close to the player (any heading), nearest first, behind later
WARM_BEHIND_K = 2.0         # a cell behind the car counts this many times as far (warm_roads)
PREFETCH_START = 200.0      # m (Chebyshev) from the block centre before prefetching
# A fast player (FAST_BASE_V) gets the chain of its next PREFETCH_CHAIN blocks prefetched, PREFETCH_PARALLEL at once: at
# 500 mph the next block was asked for ~1.3 s before it was needed and took 0.5-3 s, so the game held its car for its
# ground half the time (Indianapolis 2026-10-30); one predicted block was not enough
PREFETCH_CHAIN = 4
READY_STEPS = 2             # grid steps a built block may be from the mod's target and still be taken (follow.lua)
PREFETCH_PARALLEL = 2
# The prefetch lane's block processes: two on a machine with the cores and memory for them (PREFETCH_PARALLEL's two
# blocks then build at once; with one process they took turns and a third of the blocks asked at 140-165 mph were not
# built yet, 4.4 s each, while the server used ~3 of 16 cores, 2026-11-08), one on a small one (a Steam Deck's memory).
# BNE_PREFETCH_PROCS sets it.
PREFETCH_PROCS_CPUS = 12
PREFETCH_PROCS_GB = 24.0


def server_threads():
    """The CPU threads this process (and the workers it starts) may run on now: the machine's, or fewer when the
    launcher pinned the server beside the game (cpupin; the loading boost widens it)."""
    n = os.cpu_count() or 4
    try:
        return min(n, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):       # (Windows: no affinity call here; the machine's)
        return n


def sharing_machine():
    """Is this a machine where the first block's cells are handed out and the road stages shared (plan_first,
    plancache's stage_*): PREFETCH_PROCS_CPUS threads or more and not a small one (budget.small), unless
    BNE_STAGE_SHARE / BNE_FIRST_FANOUT say "on". Measured on a 16-thread PC (the graded first block 1.3-2.6x sooner);
    on a Steam Deck (8 threads, the small tier) neither showed a gain in four rounds of cold first visits and each
    made some run later (the provisional block +1.1 s with cells handed out, a graded block +10 s once with the
    stages shared, 2026-11-13): there, and on machines between not measured yet, everything is as before."""
    if "on" in (os.environ.get("BNE_STAGE_SHARE"), os.environ.get("BNE_FIRST_FANOUT")):
        return True
    # Off by default for now (2026-11-13): reviews found a shared stage can carry another process's fallback deck
    # corrections into kept plans; on again once that fix (share-fix) is in. BNE_STAGE_SHARE=on turns it on.
    return False


def _first_fanout_closed(anchor, gate, cpus=None, lanes=None):
    """(Server.plan_first) 0, its cells left to the block's process, and one line saying which gate kept them: switch_off
    (BNE_FIRST_FANOUT=off), no_grading, no_run (no run plan cache), no_lanes (no other worker process), few_cpus
    (server_threads under FIRST_FANOUT_CPUS), sharing_off (sharing_machine false: the default since 2026-11-13).
    A log line only (tq420 S0): nothing about the gate changes."""
    log.info("anchor %s: first block's cells not handed out: gate %s (cpus %s, lanes %s)", getattr(anchor, "id", "?"),
             gate, "?" if cpus is None else cpus, "?" if lanes is None else lanes)
    return 0


def v2_warm_dir():
    """BNE_V2_HOST: this server's folder for the block lanes' WarmBoard files (system temp, removed at exit)."""
    global _V2_WARM_DIR
    if _V2_WARM_DIR is None:
        import atexit
        import tempfile
        _V2_WARM_DIR = tempfile.mkdtemp(prefix="bnge-warm-")
        atexit.register(shutil.rmtree, _V2_WARM_DIR, True)
    return _V2_WARM_DIR


_V2_WARM_DIR = None


# The road tiles' pool as one process a slot (pools.SlotPool without the v2 scheduler) while the v2 host is off: the
# memory watchdog replaces its biggest process alone, its jobs never stranded behind a replaced executor. Its four
# processes were never replaced (a pool with a backlog is not: a road pool while driving), so they grew to 3-4 GB each
# and the watchdog replaced the block and far processes instead, ten times in 25 minutes (Baltimore 2026-11-26).
# BNGE_ROAD_SLOTS=off: one executor of n processes, as before.
ROAD_SLOTS = os.environ.get("BNGE_ROAD_SLOTS", "on").lower() not in ("off", "0", "false", "no")
# roads-first (tq528 D6, smallorder.RoadsFirstSlotPool): the default tier's road pool starts the road tiles before a
# trees batch queued with them (a 0.5 s grace). Default off (unset: a plain SlotPool, as before); set by no start, to
# be measured with tq529 D1 before its default changes. Read once here; keyed in the terrain blocks' env_key when set.
ROAD_ORDER = os.environ.get("BNGE_ROAD_ORDER", "").strip().lower()


def v2_pool(name, n, cls, lane=None, slots=False, classed=False, **kwargs):
    """A worker process pool of n processes: pools.RespawningPool (slots: a pools.SlotPool of n single-process pools,
    its jobs in order; classed too: smallorder.ClassedSlotPool, its jobs by class; classed smallorder.ROADS_FIRST:
    smallorder.RoadsFirstSlotPool), or with BNE_V2_HOST (v2host.py) a pools.SlotPool whose jobs the Rust scheduler
    starts by class and deadline (cls: its lane's own class; lane: the lane's name)."""
    if not v2host.ON:
        if slots:
            if not classed:
                return poolsmod.SlotPool(None, name, n, **kwargs)
            return (smallordermod.RoadsFirstSlotPool if classed == smallordermod.ROADS_FIRST
                    else smallordermod.ClassedSlotPool)(None, name, n, **kwargs)
        return poolsmod.RespawningPool(name, n, **kwargs)
    return poolsmod.SlotPool(v2host.sched(), name, n, cls=cls, lane=lane or name, **kwargs)


def prefetch_procs():
    """Block processes for the prefetch lane on this machine (PREFETCH_PROCS_*; BNE_PREFETCH_PROCS overrides)."""
    if os.environ.get("BNE_PREFETCH_PROCS"):
        try:
            return max(1, min(4, int(os.environ["BNE_PREFETCH_PROCS"])))
        except ValueError:
            pass
    import budget
    gb = budget.total_gb() or 0.0
    return 2 if (os.cpu_count() or 0) >= PREFETCH_PROCS_CPUS and gb >= PREFETCH_PROCS_GB and not budget.small() else 1
READY_SET_M = 3000.0        # m: the built blocks round the player the mod is told of (terrain_ready_set)
# The mod's terrain-follow rule (mod follow.lua): it asks once the player is more than
# FOLLOW_PREPARE (Chebyshev) from the block centre, for snap256(player + v * FOLLOW_LEAD),
# clamped so the player stays within FOLLOW_REACH of the new centre on both axes
# (1020 - 600 m margin, §1.2; with the 2046 m collidable width of §12 P1 the N/E edge is at
# +1022, so this keeps >= 602 m there). tests/test_protocol_agreement.py checks these
# against follow.lua.
FOLLOW_PREPARE = 300.0
FOLLOW_LEAD = 4.0
FOLLOW_REACH = 420.0
FRAME_S = 0.05              # the mod decides per frame, so it asks just past the threshold


@dataclass(frozen=True)
class FollowRule:
    """The mod's terrain-follow table for one block size (follow.lua, its flat *_1024 / *_512
    constants; tests/test_protocol_agreement.py checks both sides): centre grid, prepare distance
    (Chebyshev from the centre), target lead (s) and reach (max |centre - player| per axis), the
    prefetch start, and the fast mode (|v| > fast_v: lead fast_lead, reach fast_reach, the prepare
    test at player + v * fast_ahead). 1024² has no fast mode (fast_v infinite)."""
    grid: float
    prepare: float
    lead: float
    reach: float
    prefetch_start: float
    fast_v: float = math.inf
    fast_lead: float = 0.0
    fast_reach: float = 0.0
    fast_ahead: float = 0.0
    min_lead: float = 0.0           # the target at least this far ahead of a moving player (follow.lua MIN_LEAD)
    min_lead_v: float = 2.0         # (moving: faster than this, m/s; follow.lua MIN_LEAD_V)

    def mode(self, vx, vy):
        """(lead, reach, prepare-test ahead s) for this velocity."""
        fast.require(578, "terrain follow mode")
        return fast._ef.follow_mode(self, (vx, vy))


# By the block's width in metres (heightmap.grid): docs/V1_4_SPEC.md §3.5 (M4): the 1 km block (collidable
# [c-512, c+510] at 2 m, c+511 at 1 m) on a 128 m grid: prepare at 128 m, lead 5 s (was 2: 2026-10-15, fewer moves),
# reach 510 - 250 = 260 m; fast mode above 150 m/s: lead 3 s, reach 510 - 90 = 420 m, prepare test 0.75 s ahead; the
# prefetch starts 28 m before the prepare distance. 2 km: the v1.3.1 block.
FOLLOW_RULES = {
    2048.0: FollowRule(heightmap.GRID_BY_M[2048.0], FOLLOW_PREPARE, FOLLOW_LEAD, FOLLOW_REACH, PREFETCH_START),
    1024.0: FollowRule(heightmap.GRID_BY_M[1024.0], 128.0, 5.0, 260.0, 100.0,
                       fast_v=150.0, fast_lead=3.0, fast_reach=420.0, fast_ahead=0.75, min_lead=256.0),
}
BLOCK_SIZES = tuple(int(m / heightmap.SQUARE) for m in sorted(FOLLOW_RULES))    # samples per edge (1024, 2048)
TERRAIN_BLOCK = farfield.TERRAIN_BLOCK     # terrain mode's frozen 2 km block
BLOCK_DEFAULT = heightmap.SIZE  # Server()'s block (1 km) (test_v131_default.py pins the library default)
# The command line's block in mesh mode: 1 km (M4: in-game 2026-10-10, the 512² block at 2 m; since 2026-11-01 the
# same kilometre at 1 m, 1024² samples: the stock maps' resolution, a .ter swap of ~29 ms on the Stelvio)
CLI_BLOCK_MESH = heightmap.SIZE     # (512² at 2 m: BNGE_GROUND_SQUARE, the lighter ground)
# |cx|,|cy| of an anchor's first terrain. A rebase hint stays within ~512 m of the new origin, but
# a resync (same origin, after a server restart) asks for the block around the player, which can be
# up to the mod's maximum rebase distance (16 km) away, plus however far the player got past it.
# Clamping that to ±768 m made the mod reject every answer as stale and re-request forever.
ANCHOR_CENTRE_MAX = 21000.0
# A superseded anchor's files are deleted this long after the new anchor's far_done: the mod
# still shows (and deletes, time-sliced) old tiles after far_done, and the engine watches
# loaded files (ge/main.lua onFileChanged), so a shape must not vanish under a live TSStatic.
FAR_MISSING_MAX = 256       # keys taken from one far_missing message (Connection.far_missing)
PRUNE_DELAY = 30.0
# A tile the server swapped out (retired) keeps its files this long: the mod shows it until the swap
# has run there, and with an import backlog (in-game 2026-10-10, ball drive at ~38 m/s: ~1000 swap
# groups waiting) that took minutes; evicting at 30 s deleted shapes under shown tiles, which then
# rendered as nothing (the world went invisible, collision stayed). v1.4 replaces this guess with
# the mod reporting its deletes.
RETIRED_KEEP = 600.0
PRUNE_RECHECK = 2.0          # s; a prune waiting for the mod to let go of an anchor's tiles re-checks this often
# The game watches /temp: deleting ~400 tile files in one burst stalled it for 200-340 ms
# (in-game 2026-10-10, ~30 s after every rebase). Old files are deleted gradually instead.
DELETE_INTERVAL = 0.2           # seconds between file deletions (5 files/s)
# Mesh mode with imagery writes ~5x as many files per km (64/128 m tiles and a texture per tile:
# ~400 tiles = 800 files per km; a 10 km anchor leaves ~11k), more than 5 files/s can ever delete.
# There the queue drains faster when it is long, still one file at a time and evenly spaced:
# rate = backlog / DELETE_DRAIN_S, between 5 and DELETE_MAX_RATE files/s.
DELETE_DRAIN_S = 60.0
DELETE_MAX_RATE = 40.0
# Horizon mode (M1h): the eye is quantised so a car on a slope does not re-select every pose: it moves
# when it changed by more than max(EYE_STEP, EYE_STEP_REL * eye). Without a camera in the pose the eye
# is EYE_ABOVE_PLAYER over the player's z. The radius is re-sent (status.radius) when it changed by
# more than RADIUS_REPORT_REL; a failed coarse DEM pass is retried after HORIZON_RETRY s.
EYE_STEP = 10.0
EYE_STEP_REL = 0.05
EYE_ABOVE_PLAYER = 1.5
RADIUS_REPORT_REL = 0.02
HORIZON_RETRY = 30.0
HORIZON_BLOCK_CACHE = 1024      # DEM tiles' block maxima kept between anchors (16 KB each)
# Anchor height quantum: relief survey of +-SURVEY_HALF around the anchor at DEM zoom SURVEY_ZOOM.
SURVEY_HALF = 15000.0
SURVEY_N = 241                      # 125 m apart (the same z10 tiles as 500 m: ~58k samples)
SURVEY_WINDOW = 1.0                 # blocks: the windows survey_q takes the relief of (at most: whole survey steps)
SURVEY_PERCENTILE = 95.0            # of the windows' relief the anchor's quantum must hold (the rest: their own, coarser)
BLOCK_SURVEY_M = 2048.0             # m: the largest block (1024² at 2 m); Server passes its own
SURVEY_ZOOM = 10
DELTA_MARGIN = 0.1          # m added to measured swap-group deltas (crossings between vertices)
NICE = 10                   # default niceness of the server process (§4.5)
NICE_ROADS = 3              # the road tile workers' niceness on top of it (blockworker.init: the terrain blocks first)
NICE_FAR = 6                # the far field's (the scenery far away last)
NICE_FAR_BUILDINGS = 9      # the far buildings': after the far field (on a Steam Deck's four cores a teleport's far
                            # buildings took ~23 s of CPU, next to the road tiles and the far field)
NICE_LATE = 10              # the late pool's (latework.py: road content built short built again, for later): last of all
IMAGERY_PREFETCH = 40       # queued tiles whose imagery is fetched ahead of their build (only spare request tokens)
PREFETCH_AGAIN_S = 2.0      # s before a queued tile's imagery prefetch is asked for again
# ... and the tiles after those, with a host's spare request tokens alone (netfetch "prefetch": dropped while its bucket is
# below half), asked again less often: the next 40 of a cold French teleport were IGN's (the near rings, z16-17), its
# 50/s full for a minute while EOX's tiles further down the queue were not asked yet; EOX then did its ~1,300 after IGN
# (Lille, Caen, Brest, 2026-11-11: EOX ~5-15/s for the first 60 s, then 30-50/s). That was with IGN's tiles
# prefetched too (imagery BNGE_PREFETCH_PAST_REGIONAL=1), which is off by default; BNGE_PREFETCH_SPARE=200 with it
IMAGERY_PREFETCH_SPARE = int(os.environ.get("BNGE_PREFETCH_SPARE", "0"))
PREFETCH_SPARE_AGAIN_S = 5.0
PREFETCH_SPARE_PER_PASS = 40    # (at most this many of them a pass of the loop: its time on the event loop)
PREFETCHED_MAX = 8192       # tiles remembered as prefetched (a connection's record starts again past this)
# status.backlog (docs/V1_4_SPEC.md §3.0, §4): every status message carries the number of desired
# tiles of the current anchor not shown yet. Status messages only go out on events (v1.3.1); with
# --status-interval S > 0 the last status is also re-sent from on_pose at most every S seconds
# while the backlog changed, so tools/drive.py can sample it (M0 harness runs use 1).
STATUS_INTERVAL = 0.0
NET_TICK_S = 60.0           # the network summary line in the log and the netstats file
# Session folders of earlier runs (docs/ROADMAP.md "Robustness" 3). The game may still show a dead
# server's tiles (the engine watches loaded files: a deleted shape under a live TSStatic renders as
# nothing), so a restarted server deletes at start only folders whose marker is untouched for
# SESSION_STALE_S; younger ones wait for a game to claim them (hello / pose `sessions`). Unclaimed,
# one goes once SESSION_ORPHAN_S passed since the server found it AND since its marker was last
# touched (a live server touches its own, and its adopted ones, every SESSION_HEARTBEAT_S).
SESSION_STALE_S = 86400.0
SCRATCH_SWEEP_S = 600.0        # s between two sweeps of ended road processes' scratch (Server._sweep_scratch)
SCRATCH_DIRS = ("late_scratch", "areas_scratch", "stale_scratch")   # the scratch folders builds share, in Server.root
SESSION_ORPHAN_S = 600.0
# A geotile every game dropped (roads_drop, bldfar_drop, ...): its session files deleted this long after, unless one
# is sent it again meanwhile (geo_dropped). Before (GitHub #599, 2026-10-31) they stayed until the server stopped: the
# geotiles are anchor-free, so prune never took them, and two days' driving left 9 GB in the session folder.
GEO_FILES_GRACE_S = 120.0
GEO_LIST_BATCH_S = 1.0          # geo_dropped: tiles whose grace ends within this share one listing of the folder
GEO_TRACKERS = {"roads": "roads", "bldfar": "bldfar", "bldsky": "bldsky", "brfar": "brfar", "bldpack": "bldpack", "bldhz": "bldhz"}  # kind -> Connection attr
SESSION_HEARTBEAT_S = 60.0
SESSION_SWEEP_S = 30.0      # main_async: how often sweep_sessions runs
LEASE_GRACE_S = 900.0       # a disconnected game's stream lease (PR #817) kept this long for it to reconnect
# Live retexture (--colormatch / --deshadow): when a region a shown tile was rendered without becomes
# ready, the tile's texture is rendered again under its next revision's name and the mod is told
# (far_retex) to point the tile's material at it. At most RETEX_INFLIGHT such renders on the tile pool
# at once (the other workers keep building), started at most RETEX_RATE per second, nearest the player
# first. A tile is re-rendered once per region of it that turns ready (a coarse L5 / L6 texture spans up
# to 3 x 3 / 4 x 4 z12 regions, as many de-shadow ones); the guard against a loop is RETEX_REPEAT re-renders
# in a row that came back still waiting for a region already ready: past that it waits to be re-sent.
# --retex-rate 0: no live swap (a stale tile is re-rendered when it is sent again, as before).
RETEX_RATE = 8.0
MAP_RETEX_BOOST = 4         # the 3D map open: RETEX_INFLIGHT and RETEX_RATE times this (retexture: in workers)
RETEX_INFLIGHT = 2         # (2: the 3D map's quick textures sharpen as their photos come, 2026-11-07)
RETEX_REPEAT = 3
# A refused dispatch (a shut tile pool, no thread to start; Codex r259c S1, S2): asked again after a bounded wait.
RENEW_REFUSED_S = 1.0       # s; a refused restamp waits this, doubling, before collect renews again
RENEW_REFUSED_MAX = 3       # refusals of one slot's restamp in a row: its record dropped, the tile failed (one ERROR)
CM_READY_KEEP = 64          # region ready reports kept before the first prune (Server._cm_ready)
RETEX_REFUSED_S = 1.0       # s; a refused live re-render: the pump woken after this, doubling
RETEX_REFUSED_MAX_S = 30.0
SNOW_HIST_MAX = 64          # snow generations whose fields are kept (Server._snow_since; older: made again)
# Shown in the mod's UI (V1_3_SPEC §C), after the imagery credits.
ELEVATION_CREDIT = "Elevation: Mapterhorn (https://mapterhorn.com/attribution), AWS Terrain Tiles / Mapzen"

log = logging.getLogger("earthd")


@dataclass
class Anchor:
    id: int
    lat: float
    lon: float
    frame: geodesy.EnuFrame
    hm_zoom: int = 15
    zooms: dict = field(default_factory=dict)      # far level -> DEM zoom (L0 = hm_zoom)
    first_terrain: tuple = None                    # (cx, cy) of the anchor_ready terrain
    q: float = None                                # height quantum, from the relief survey
    q_lock: threading.Lock = field(default_factory=threading.Lock)
    grader: object = None                          # grading.Grader (--grading on), made on first use
    chunks: object = field(default_factory=heightmap.ChunkCache)   # the physics blocks' heights per 128 m
    bridges: object = None                         # roads.BridgeProfiles: deck heights per chain
    tunnels: object = None                         # roads.TunnelProfiles: floor heights per chain
    first_base: tuple = None                       # ((cx, cy), Future): a provisional first block's photo, reused
    zf: int = 14                                   # far level 3's Web-Mercator zoom here (farfield.global_zoom)
    # an older version shown while this one is built (revisit.stale; Server.stale_probe, Connection.stale_run):
    stale: tuple = ()                              # (the generation it is shown from,), or () (the current one)
    stale_fut: object = None                       # the probe's Future (Server.stale_of waits for it)
    stale_closed: bool = False                     # the verdict is in (or was given up): it does not change after
    short_geo: dict = field(default_factory=OrderedDict)  # pending live retries that need a fresh lidar decision
    stale_missing: set = field(default_factory=set)    # road geotiles the older version lacks (built behind, held)
    stale_why: str = None                          # what ends the stale mode early (a block the older version lacks)
    stale_fresh: set = field(default_factory=set)  # block keys the swap builds as this version's while still stale
    stale_terminal: str = None                     # a publication exceeds a hard limit for this generation
    stale_held: bool = False                       # a swap was given up: the older version stays for this anchor
    swap_gate: object = None                       # an asyncio.Event while a swap runs: block requests wait for it
    ramp: bool = False                             # a teleport's: its far field coarse first (FIRST_RAMP)


class CanopyLater:
    """The canopy version of a kept photo (Server._canopy_blob), decoded when a stand-in first pastes that photo: most
    photos of a road driven before are never pasted, and decoding each with its photo made that one wait."""

    def __init__(self, rgb, blobs):
        self.rgb, self.blobs, self.made = rgb, blobs, None

    @classmethod
    def of(cls, rgb, blobs):
        """That of the kept photo rgb from its blobs (read now: the store may drop them later), or None without one."""
        got = {}
        for name in ("canopy.mask", "canopy.jpg"):
            b = blobs.get(name)
            if b is None:
                return None
            try:
                got[name] = b.read() if isinstance(b, revisitmod.Side) else b
            except Exception as e:      # (as _canopy_blob: its stand-ins unfaded then)
                log.debug("revisit: canopy version: %s: %s", type(e).__name__, e)
                return None
        return cls(rgb, got)

    def get(self):
        if self.made is None:
            self.made = (Server._canopy_blob(self.rgb, self.blobs),)
        return self.made[0]


def canopy_now(entry, aid, cx, cy, size):
    """Entry (aid, cx, cy, rgb, canopy) of Server.recent_full with its canopy version decoded where the block at
    (cx, cy) may paste it, else without one (BlockPhotoOverlap leaves out another anchor's and one without overlap)."""
    canopy = entry[4] if len(entry) > 4 else None
    if not isinstance(canopy, CanopyLater):
        return entry
    beside = entry[0] != aid or max(abs(cx - entry[1]), abs(cy - entry[2])) > size
    return entry[:4] + (None if beside else canopy.get(),)


PIECE_PARTS = 24            # nodes whose geometry and texture the server keeps for their other pieces (Server.piece_parts)
# The far tiles' server key of a global tile (farfield.GTile, geotiles phase 3b): (GLOBAL_AID, key), the same under
# every anchor (anchor ids start at 1)
GLOBAL_AID = 0


def kept_pending(extra):
    """The correction regions a kept far texture was rendered without (Server.keep_texture's extra "pending"), as
    the pending set holds them: (rx, ry) or (imagery.DS_PENDING, rx, ry)."""
    return {tuple(rk) for rk in (extra or {}).get("pending") or ()}


@dataclass
class TileInfo:
    """A built far tile (server-wide cache entry)."""
    pos: list
    err: float
    sink: float | None
    skirt: float
    grid: np.ndarray            # (cells + 1)² absolute vertex heights (float32), for swap deltas
    bytes: int
    seconds: float
    material: str | None = None     # per-tile imagery material (None: the static palette material)
    texture: str | None = None      # file name of its texture (next to the shape)
    tex_bytes: int = 0
    tex_seconds: float = 0.0
    # --colormatch / --deshadow: regions whose correction was not ready when the texture was rendered
    # (left raw there; de-shadow ones as (imagery.DS_PENDING, rx, ry)), whether one of them has turned
    # out to change it (the texture is then rendered again under a new file name: live for a tile on
    # screen, far_retex, else the next time the tile is sent), and the texture's revision
    cm_pending: frozenset = frozenset()
    stale: bool = False
    rev: int = 0
    # live retexture: re-renders in a row that came back stale at once (still waiting for a region
    # whose status is ready: the loop guard, RETEX_REPEAT)
    retex_repeat: int = 0
    credits: frozenset = frozenset()    # data-credit source ids (credits.tile_sources; --credits on only)
    tex_px: int = 0                     # its texture's size (Server.tile_tex_px; 0: tex_size of its level)
    shape: str | None = None    # its shape file when not tile_name(): a copy under a new material name (reslot)
    cliff_colors: bool = False  # only these tiles need a mesh refresh when their photo changes
    mesh_rev: int = 0           # latest immutable cliff-color mesh; survives material reslotting
    tile: object = None         # the farfield tile it was built for (Tile, GTile, Piece)
    coarse: bool = False        # a coarse cover's texture (Server.coarse_texture: rendered again when sent after it)
    frame: tuple | None = None  # a global tile's frame (lat, lon): its geometry is in that frame's world
    err_n: float | None = None  # its error along the normal (farfield.Built.lod_err: the screen-space LOD's)
    grid_faults: tuple | None = None    # grid's fault record (revisit.record; None: none): a retexture takes it (rule K)
    # (the bulk restore's tiles, native restore_tiles.rs, have none: their grids are kept whole, but a retexture of one
    # is not kept, rendered once more next visit: speed only)
    tex_faults: tuple | None = None     # its texture's fault record (revisit.record) when a retexture made it (_retexture):
    # retexture keeps the cliff shape tinted from that texture only with it, whole (rule K; None: none, not kept)


def warm_cell_key(frame, key, x, y, vx, vy):
    """warm_roads' order of the cells round the car (m): the distance to the cell's middle, WARM_BEHIND_K times as far
    behind the car (moving)."""
    cla, clo = key.center()
    cx, cy, _ = frame.geodetic_to_enu(cla, clo, 0.0)
    dx, dy = float(cx) - x, float(cy) - y
    d = math.hypot(dx, dy)
    v = math.hypot(vx, vy)
    if v > 1.0 and dx * vx + dy * vy < 0:
        d *= WARM_BEHIND_K
    return d


def warm_first(keys, n_own, first):
    """keys (warm_roads' cells in order) with those of first (the bridge-ahead lane's cells, (z, x, y)) that are listed
    after the car's own n_own cells moved up to just after them, in first's order; the same cells, nothing added."""
    want = []
    for c in first:
        c = tuple(int(v) for v in c)
        if c not in want:
            want.append(c)
    rest = keys[n_own:]
    up = [k for c in want for k in rest if tuple(k) == c]
    if not up:
        return keys
    return keys[:n_own] + up + [k for k in rest if k not in up]


def ahead_points(x, y, vx, vy, tree=None):
    """download_ahead's points (anchor frame): AHEAD_S s ahead on the straight path (AHEAD_MAX_M at most); with the
    car's time-to-reach tree (reach.Tree) at those times along its most probable path (straight on past its end), then
    where the map data of its likely branches (reach.P_WANT) ends (its frontier: the next data the tree needs), the
    soonest first."""
    v = math.hypot(vx, vy)
    if v <= 0.0:
        return []
    k = min(1.0, AHEAD_MAX_M / (v * AHEAD_S[-1]))
    times = [t * k for t in AHEAD_S]
    if tree is None:
        return [(x + vx * t, y + vy * t) for t in times]
    import reach as reachmod
    pts = tree.points_at(times)
    fr = tree.frontier
    if len(fr):
        fr = fr[(fr[:, 3] >= reachmod.P_WANT) & (fr[:, 2] <= times[-1])]
        for fx, fy, _e, _p in sorted(fr.tolist(), key=lambda r: r[2])[:AHEAD_FRONTIER_MAX]:
            if all(math.hypot(fx - px, fy - py) > AHEAD_MARGIN_M for px, py in pts):
                pts.append((fx, fy))
    return pts


def predict_centre(px, py, vx, vy, lead, reach=FOLLOW_REACH, grid=heightmap.GRID_BY_M[2048.0], min_lead=0.0,
                   min_lead_v=2.0):
    """snap256(p + v*lead) (M4: the block's grid), the lead at least min_lead metres while moving (follow.lua's
    MIN_LEAD), clamped so p stays within `reach` of the centre on both axes."""
    fast.require(578, "terrain follow centre")
    return fast._ef.follow_centre((px, py), (vx, vy), lead, reach, grid, min_lead, min_lead_v)


def predict_request(px, py, vx, vy, cx, cy, rule=FOLLOW_RULES[2048.0], at=None):
    """The centre the mod will ask for (V1_1_SPEC 4 prefetch): where a player moving
    straight at (vx, vy) leaves the FOLLOW_PREPARE box around the block centre, then the
    mod's own target rule there. (Spec 4 suggests snap256(p + v*6 s); predicting the mod's
    exact request instead avoids builds that are never asked for.) rule: the block size's
    follow table; in its fast mode the box test is on the point v * fast_ahead ahead."""
    fast.require(578, "terrain follow request")
    return fast._ef.follow_request(rule, (px, py), (vx, vy), (cx, cy), FRAME_S, at)


def predict_chain(px, py, vx, vy, cx, cy, rule, n, at=None):
    """The next n centres the mod will ask for (predict_request, chained): after each, the player where its path passes
    nearest that centre, the next request from there. Fewer when the chain stops (no move, a repeat). at: a dict
    filled with each centre's request point (the player where it asks)."""
    fast.require(578, "terrain follow chain")
    return fast._ef.follow_chain(rule, (px, py), (vx, vy), (cx, cy), n, FRAME_S, at)


# A fast player on their GPS route: the blocks ahead predicted along it, not along a straight line (predict_chain): at
# each turn of a route through Manhattan at 150 mph the straight chain's blocks were never asked for, ~40 % of the
# blocks built, and the ones asked for after the turn queued behind them (nyc_speed.py 2026-11-02).
ROUTE_NEAR_M = 40.0         # m: the player this near the route's line ...
ROUTE_ALIGN = 0.7           # ... and heading along it (cos of the angle) is on it
ROUTE_STEP_M = 16.0         # m between the route points the mod's follow rule is tried at
ROUTE_AHEAD_S = 20.0        # s of driving along the route looked at, at most ...
ROUTE_AHEAD_MAX_M = 3000.0  # ... and this far


def predict_route_chain(xy, px, py, vx, vy, cx, cy, rule, n, at=None):
    """The next n centres the mod will ask for while the player at (px, py) moving (vx, vy) drives along the route
    polyline xy ((k, 2) in the anchor frame), or None when the player is not on it (ROUTE_NEAR_M, ROUTE_ALIGN). The
    mod's rule (predict_request) tried every ROUTE_STEP_M along the route with the route's own heading there."""
    fast.require(578, "terrain route prediction")
    route = None if xy is None or len(xy) < 2 else np.asarray(xy, np.float64)
    return fast._ef.follow_route(rule, route, (px, py), (vx, vy), (cx, cy), n, FRAME_S,
                                 (ROUTE_NEAR_M, ROUTE_ALIGN, ROUTE_STEP_M, ROUTE_AHEAD_S, ROUTE_AHEAD_MAX_M), at)


def _num(msg, name, default=None):
    v = msg.get(name, default)
    if v is None:
        return default
    v = float(v)
    if not math.isfinite(v):
        raise ValueError(f"{name} is not finite")
    return v


def survey_q(frame, dem, block_m=BLOCK_SURVEY_M):
    """Height quantum of an anchor (§1.3): the smallest ladder step whose block range holds the SURVEY_PERCENTILE
    relief of the block-sized windows (SURVEY_WINDOW blocks of block_m m, at most) of a +-15 km survey at DEM z10, by
    the blocks' own rule (heightmap.block_q). A block only has to hold its own relief (its zBase is its own; one that
    does not fit takes the next coarser step, heightmap.block_params). The whole survey's relief made every mountain
    anchor 1/16 m: 6 cm steps on the runways and roads (Courchevel, in-game 2026-10-13); so did its one worst window of
    1.5 blocks (the Stelvio's and Courchevel's, whose 2 km blocks within 6 km all hold 1/32 m): its 2 m samples rounded
    to 6 cm steps were bumps on every steep road, twice the time over 0.2 g of 1/32 m in a quarter car (the user,
    2026-11-01: "Fix the bumps"). On the 1 m ground the rounding is 4x the curvature again (it goes as Q / square²):
    windows of a block and a 500 m survey step, plus 10 %, still made the Stelvio, Tyrol and Zermatt 1/32 m where 97-99 %
    of their real 1 km blocks hold 1/64, and the Brazilian and Japanese hills 1/64 where 95-100 % hold 1/128 (bumpscan
    2026-11-12: the Stelvio's roads IRI 13.5 m/km at 1/32 m against 6.8 unrounded)."""
    xs = np.linspace(-SURVEY_HALF, SURVEY_HALF, SURVEY_N)
    u = heightmap.surface_u(frame, lambda la, lo: dem.sample(la, lo, SURVEY_ZOOM), xs, xs)
    k = max(2, min(len(xs), int(math.floor(SURVEY_WINDOW * block_m / (xs[1] - xs[0]) + 1e-9)) + 1))
    win = np.lib.stride_tricks.sliding_window_view(u, (k, k))
    return heightmap.block_q(float(np.percentile(win.max(axis=(2, 3)) - win.min(axis=(2, 3)), SURVEY_PERCENTILE)))


def game_running(at_start=True):
    """Was BeamNG.drive running when this server started? The launcher says (BNGEARTH_GAME_AT_START: it starts the game
    right after the server, a new game that holds none of the earlier sessions); else whether one runs now: its Linux
    build (cpupin.game_pids), its Windows build on Windows or under Wine / Proton (a process whose command line names
    BeamNG.drive.x64.exe). Unsure (an error): True, the careful answer (_scan_sessions then keeps earlier sessions for
    the game to claim)."""
    said = os.environ.get("BNGEARTH_GAME_AT_START") if at_start else None
    if said in ("0", "1"):
        return said == "1"
    try:
        import cpupin
        if cpupin.game_pids():
            return True
        if os.name == "nt" or not os.path.isdir("/proc"):
            return False
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                with open(f"/proc/{d}/cmdline", "rb") as f:
                    if b"beamng.drive.x64.exe" in f.read().lower():
                        return True
            except OSError:
                continue
        return False
    except Exception:
        return True


def road_tracker(conn):
    """A connection's road tiles' tracker: geotiles (roads.GeoTracker) when its mod places them (Connection.road_geo),
    else the anchor's."""
    return roadsmod.GeoTracker() if getattr(conn, "road_geo", False) else roadsmod.Tracker()


def _graphics_kernel():
    fast.require(703, "world graphics settings")
    if getattr(fast._ef, "WORLD_GRAPHICS_ABI", None) != 1:
        raise fast.NativeMissing(f"world graphics settings need WORLD_GRAPHICS_ABI 1: {fast.REBUILD}")
    return fast._ef


OSM_FUEL_THREADS = 2     # OpenStreetMap fuel cells fetched at once (Server.osm_fuel_want)
OSM_FUEL_WARM_TRIES = 10    # the start's index read tried this often (Server._osm_fuel_warm) ...
OSM_FUEL_WARM_WAIT_S = 30.0  # ... this far apart


def osm_fuel_cells(frame, tile, geo=False):
    """The map cells whose OpenStreetMap fuel stations a road tile's layouts read (gasstations.station_cells): tile
    (tx, ty) of anchor frame, or geotile (gx, gy) with geo (its own frame; frame unused)."""
    if geo:
        import geotiles
        return gasstationsmod.station_cells(geotiles.frame(*tile), geotiles.geobox(*tile), None)
    return gasstationsmod.station_cells(frame, tile[0], tile[1])


def osm_fuel_tiles(frame, key, tiles, geo=False):
    """The road tiles among tiles whose stations reach map cell key (osm_fuel_cells)."""
    k = str(key)
    return {t for t in tiles if any(str(c) == k for c in osm_fuel_cells(frame, t, geo))}


TURBINE_GEO = 1
TURBINE_Z = 15             # about 1 km cells at mid-latitudes; existing far-content tracker
TURBINE_SEND_M = 4000.0
TURBINE_DROP_M = 5000.0
TURBINE_PER_POSE = 2       # bounded batches: only populated cells request terrain elevations
# Power plants (powerplants.py; the mod's plantstream.lua / plumes.lua, hello.plantGeo with the "Power plants" setting
# on): geotiles of PLANT_Z (~10-20 km) within PLANT_SEND_M of the view carry each plant's plume sources, stand-ins for
# its mapped towers and its generic kit; the plumes read from far away (a nuclear plant's from 40 km and more)
PLANT_GEO = 1
PLANT_Z = 11
PLANT_SEND_M = float(os.environ.get("BNE_PLANT_SEND_M", "40000"))
PLANT_DROP_M = PLANT_SEND_M + 8000.0
PLANT_PER_POSE = 2


class _SentLog(deque):
    """hm_sent: the last terrains handed to the mod (a deque), and every one ever handed to it while still in hm (ever):
    evict_heightmaps drops the blocks the mod never had (prefetched guesses) before the ones it used."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.ever = set()

    def append(self, key):
        self.ever.add(key)
        super().append(key)


_MODELS_LOCK = threading.Lock()         # Server.models_prefetch: the place wanted next, whether its thread runs


def models_asked(server):
    """May the server ask for the 3dmr models ahead of the tiles (Server.models_prefetch, threedmr.Ahead)? Not with
    --offline (threedmr asks past netfetch, so it is stopped here) nor with the buildings or the roads off (buildings
    is on with both only): no tile places a model then. The start's settings; read at each place all the same."""
    return bool(server.buildings) and not getattr(server.net, "offline_flag", False)


def make_models_ahead(server):
    """The server's threedmr.Ahead, None with the 3dmr models off. Made with models_asked false too: it asks nothing
    then, and keeps the road tiles from asking OpenStreetMap themselves."""
    import threedmr
    if not threedmr.enabled():
        return None
    # (server.root: the folder the road tiles keep the models in)
    return threedmr.Ahead(server.root, on=lambda: models_asked(server))


class Server:
    FAR_LEASE_ABI = farowner.FAR_LEASE_ABI      # (native restore / renewal check it: the far lease interface)
    host = None                 # the game connection's protocol.HostServer (BNGE_HOST=on, main_async), else None

    def __init__(self, user_dir, cache_dir, tile_workers=3, kfun=None,
                 hysteresis=farfield.HYSTERESIS, radius=farfield.RADIUS, far_format="cdae",
                 imagery=imagerymod.DEFAULT_CHAIN, near_visual="mesh", tex_near=TEX_NEAR, tex_far=TEX_FAR,
                 tone=1.0, near_radii=None, status_interval=STATUS_INTERVAL, cells=CELLS_DEFAULT, tex=None,
                 block=None, horizon=False, deshadow="off", weather=None, gravity=None, net=None,
                 colormatch="off", credits=None, cache=None, retex_rate=RETEX_RATE, surface=None,
                 mapdata=None, grading=False, road_widths=False, block_pools=(), sidewalks=True, buildings=False, traffic=False, far_pool=None,
                 road_pool=None, airports_db=None, sea=None, vegetation=None, leaf_on=True, season_mode="off",
                 far_bld_pool=None, gas_stations=False, regional_poles="off"):
        """kfun: K(L) for every level (default: the layout's K table); near_radii: the min-level
        radii (default: the layout's); cells: 32 (v1.3.1) or 64 (M1, mesh mode only); tex: texture
        px per level from the finest (default: tex_near, tex_near, tex_far with 32 cells,
        farfield.TEX_DEFAULT[64] with 64); block: terrain block samples per edge, 1024 (v1.3.1) or
        512 (M4, mesh mode only: a 128 m centre grid and the 512 follow table); horizon: M1h, the
        far field out to the line-of-sight horizon (mesh mode only; `radius` is then unused); net:
        the netfetch.Fetcher every download goes through (main_async passes the command line's; None =
        one of its own, no statistics file); colormatch: --colormatch (off, or s2: the colour-seam
        feather on the USGS tiles); cache: the download cache's cache.Cache (last use per file, the
        size cap, the page's 'cache' messages; None = no bookkeeping and no 'cache' message, Server()'s
        default); retex_rate: --retex-rate (live retextures per second, 0 = none)."""
        self.sid = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
        self.user_dir = user_dir           # the game's user folder (detail mode fills its terrain texture cache)
        self.cache_dir = cache_dir         # (here already: _scan_sessions moves old sessions into its trash)
        root = self.root = os.path.join(user_dir, "temp", "beamngEarth")
        self.cdae_root = os.path.join(user_dir, *CDAE_ROOT)
        # earlier runs' session folders a game may still show: sid -> monotonic time found / released
        # by a connection (docs/ROADMAP.md "Robustness" 3; claim_sessions, sweep_sessions)
        self.orphans = {}
        self.orphan_s = SESSION_ORPHAN_S
        self.heartbeat_at = time.monotonic()
        self._scan_sessions()
        # the squares' layer textures as PNG (the terrain packing reads no DDS: terraintex.py), then every ground
        # material's packed textures in the game's terrain cache (terrainprefill.py: the game packs a missing one on its
        # main thread, ~3 s a texture, mid-drive), off the start's path, one paced thread
        # (the wet look's packs at the ground photo size in use first: the mod keeps the terrain dry until they are
        # on disk, the 'wet_packs' message / hello.wetPacks; the 2026-11-28 lag hunt: the game packing them itself at
        # the first damp and wet steps froze it 12.4 s on a Steam Deck)
        self.wet_ready = {}                 # ground photo size -> the paved layers ready (None: all, no gate)
        self.wet_version = 0                # (bumped at each change: a connection that missed one gets it at a pose)
        self.wet_lock = threading.Lock()
        self.ground_dirs = (user_dir, os.environ.get("BNGEARTH_GAME_DIR"))
        self.base_px = BASE_PX
        threading.Thread(target=self._ground_textures, args=self.ground_dirs, name="terraintex", daemon=True).start()
        self.out_dir = os.path.join(root, self.sid)
        self.cdae_dir = os.path.join(user_dir, *CDAE_ROOT, self.sid.lower())
        self.vfs_dir = f"/temp/beamngEarth/{self.sid}"
        self.prewarm_vfs = None             # the materials' prewarm shape (prewarm.py), written at the first hello
        self.matslots = matslotsmod.MatSlots(self.sid[-4:], held=self.slot_held)    # pooled names and shape files
        self.reslot_serial = itertools.count(1)
        self.slot_serial = itertools.count(1)      # far_tile slotSerial (matslots.py)
        self.base_px = BASE_PX              # detail mode: the ground photo's size (px), the mod's graphics.photoPx
        self.lod_px = farfield.SSE_TAU_PX   # screen-space LOD: the largest split pop allowed on screen (px; 0: off;
                                            # --lod-px; a mod's lodPx setting overrides it for its connection)
        # the built far tiles' errors along the normal (m), what the screen-space LOD knows (Connection.view): anchor
        # nodes {(anchorId, (L, i, j)): e} (a piece's: its node's) and global tiles {(z, x, y): e}; kept past the tile
        # cache (a node's error is the same each time it is built), the oldest dropped past LOD_ERRS_MAX
        self.lod_errs = {}
        self.glod_errs = {}
        self.update_check = False       # ask GitHub for a newer version after a hello (main_async turns it on; tests
                                        # never reach GitHub: its small daily budget ran out over a day of test runs)
        os.makedirs(self.out_dir, exist_ok=True)
        open(os.path.join(self.out_dir, SESSION_MARKER), "w").close()
        if far_format not in farfield.FORMATS:
            raise ValueError(f"unknown far-tile format {far_format!r}")
        self.far_format = far_format
        if near_visual not in NEAR_VISUALS:
            raise ValueError(f"unknown near-visual mode {near_visual!r}")
        # mesh: the TerrainBlock is physics only, the ground is drawn by the finest tiles (§B)
        self.near_visual = near_visual
        # the near tiles' asphalt layer (mesh mode: the tiles are the ground seen; surface.road_mask)
        self.road_masks = roadsmod.ROADS_IN_GROUND and near_visual not in BLOCK_DRAWN
        if tex is None and cells == 32:
            tex = (tex_near, tex_near, tex_far)         # the v1.3.1 rule: the two finest levels are near
        # Every layout-dependent rule reads self.layout (terrain mode: frozen at 32 cells)
        if block is None:               # BLOCK_DEFAULT; terrain mode: its frozen 2 km block
            block = BLOCK_DEFAULT if near_visual in MESH_LAYOUT else TERRAIN_BLOCK
        self.layout = farfield.Layout(cells, block, near_visual in MESH_LAYOUT, tex)
        self.follow = FOLLOW_RULES[self.layout.block * heightmap.SQUARE]     # the mod's terrain-follow table for its block
        self.min_level = self.layout.min_level
        # the finest level under a drawn block's forced box (detail: L-1, whose 128 m edges meet the 512²
        # block's 128 m-grid edges; terrain: L0 under the 256 m-grid 1024² block)
        self.forced_level = max(self.min_level, -1) if near_visual == "detail" else 0
        self.near_radii = dict(self.layout.near_radii if near_radii is None else near_radii)
        self.tile_cache = TILE_CACHE[cells]
        self.net = net if net is not None else netfetch.Fetcher()
        if snowcovermod.ON:     # (winter: the leaf type and water share packs for the snow's crowns and water)
            import winterpacks
            snowcovermod.set_packs(winterpacks.packs(cache_dir, self.net))
        self.dem = demmod.Dem(os.path.join(cache_dir, "dem"), fetcher=self.net)
        import railways as _railways    # (coarse elevation: rail decks raised over the roads under them)
        _railways.COARSE_AT = self.dem.coarse_at
        # (and no separation in the ground under a rail bridge: railways.flat_rail_crossing)
        _railways.RAW_ELEV = lambda la, lo, _d=self.dem: _d.sample(la, lo, gradingmod.PROFILE_ZOOM)
        # runways graded in (--airports on: main() loads the OurAirports copy before the worker processes)
        self.airports = airportgrademod.AirportGrader(airports_db, self.dem) if airports_db is not None else None
        self.airports_db = airports_db  # (also the road rules' country where no border says: navgraph.country_at)
        self.regional_poles = regional_poles
        if regional_poles != "off":
            import countrybounds
            if isinstance(countrybounds.bundled(), countrybounds.Absent):    # (fetched from BeamNG.Earth-data once)
                log.warning("regional poles: no border data reachable yet: the stock scenery until it is")
            if regional_poles in ("fr-varied", "europe"):
                import townsigns
                import directionsigns
                townsigns.bundled()
                directionsigns.bundled()    # fail visibly before generating tiles if the bundle is missing/corrupt
            log.info("regional poles: %s (country polygons at each pole; data %s; other/unknown countries keep stock)",
                     regional_poles, countrybounds.signature())
        self.sea = sea              # seacarve.SeaCarver (--sea on): the sea floor carved, the water tiles
        self.veg = vegetation       # vegetation.Vegetation (--trees on): trees, bushes, rocks per cell
        if sea is not None and sea.dem is None:
            sea.dem = self.dem      # the lakes' levels
        if vegetation is not None and vegetation.dem is None:
            vegetation.dem = self.dem   # rocks on bare ground by its slope (vegetation.ROCK_SLOPE)
        # Satellite imagery (§A); None = --imagery off (v3-style palette tiles).
        # De-shadowing of the USGS tiles (--deshadow lambert|full; off = the imagery as served).
        self.deshadow = None
        if deshadow != "off" and imagery and deshadowmod.SOURCE in [getattr(s, "name", s) for s in imagery]:
            self.deshadow = deshadowmod.Deshadow(cache_dir, self.dem, deshadow)
            self.deshadow.add_listener(self._ds_listener)
        # Colour seams of the USGS mosaic (--colormatch s2; off = no object, textures as before).
        self.tex_modes = (deshadow, colormatch)     # (the revisit cache's key of a far texture: tex_key)
        self.colormatch = None
        if colormatch != "off" and imagery and colormatchmod.SOURCE in [getattr(s, "name", s) for s in imagery]:
            self.colormatch = colormatchmod.ColorMatch(cache_dir, colormatch)
            self.colormatch.add_listener(self._cm_listener)
        self.loop = None                    # the event loop (set by tile()), for the colormatch listener
        self.cm_waiting = {}                # region -> {(anchorId, key)} rendered without its correction
        self.cm_seq = 0                     # region ready reports so far (_cm_ready); farowner Lease.cm_seq reads it
        self.cm_ready_seq = {}              # region -> the number of its latest ready report (one int per region)
        self.tex_rev = {}                   # (anchorId, key) -> texture revision of its next build
        # live retexture (far_retex): stale tiles to re-render while shown, the renders running, the
        # earliest start of the next one, its timer, and the counts for the log / tests
        self.retex_rate = retex_rate
        self.retex_inflight = RETEX_INFLIGHT
        self.retex_todo = set()
        self.snow_gen = 0               # snow state changes so far (snow_changed) and their (fields, uniform) ...
        self.snow_hist = {}
        # (... a far tile render in flight reads the snow generation of its lease's admission: farowner.Lease.snow_gen)
        self.retex_busy = 0
        self._retex_next = 0.0
        self._retex_timer = None
        self._retex_refused_n = 0      # refused live re-renders in a row (the wake after one: RETEX_REFUSED_S doubling)
        self.renew_refused = {}        # ck -> refused restamps in a row (_renew_refused)
        self.renew_waits = {}          # ck -> the slot's ONE pending backoff after a refused restamp (_renew_refused)
        self.retex_want = {}           # ck -> the largest texture px its viewers need, for its running re-render
        self.tile_refused = 0          # refused far builds (the first few warned)
        self.retex_stats = {"started": 0, "sent": 0, "dropped": 0}
        self.tone = tone
        self.season_mode = season_mode     # trees and grass also work with --imagery off
        self.imagery = (imagerymod.Imagery(os.path.join(cache_dir, "imagery"), imagery, tone=tone,
                                           deshadow=self.deshadow, colormatch=self.colormatch, fetcher=self.net,
                                           leaf_on=leaf_on, season_mode=season_mode)
                        if imagery else None)
        if self.imagery is not None:        # (a quick texture's photos downloaded: its live re-render, _cm_ready)
            self.imagery.add_img_listener(self._cm_listener)
        self.imagery_failures = 0           # tiles that fell back to the palette (network trouble)
        self.imagery_worker = 0             # far textures the far-tile processes rendered (blockworker.far_tile)
        self.fin_worker_hits = deque(maxlen=FIN_WORKER_WINDOW)     # (fin_worker_worth: recent tries found them?)
        self.fin_worker_tries = 0
        self.base_worker = 0                # base photos the block processes rendered (blockworker.base_photo)
        self.map_port = None                # the in-game map's tile endpoint (maptiles.py), hello.mapPort
        self.feed = None                    # the companion feed (companionfeed.py), when on
        self.map_tiles = None               # its MapTiles: also written as files on request (map_tiles message)
        self.map_files = None               # the maptiles.TileFiles writing them (made at the start: main)
        # (anchorId, key) of cached tiles built with the palette because the imagery failed; shown in
        # the status note (re-texturing them once the host is back is a ROADMAP follow-up)
        self.degraded = set()
        self.degraded_fails = {}            # ck -> consecutive failure count (for per-tile backoff)
        self.degraded_retry = {}            # ck -> next monotonic time to retry retexturing
        if self.net is not None:
            self.net.on_circuit_closed = self._on_circuit_closed
        # Heightmap workers: with the block processes they mostly wait on a process, and with two a
        # request queued behind a prefetch and an earlier request (3.5 s at 90 m/s, 2026-10-12)
        self.hm_pool = ThreadPoolExecutor(HM_THREADS, thread_name_prefix="heightmap")
        self.hm_proc = {}               # (aid, cx, cy) -> its build's future in a block process (provisional_follow)
        # the blocks the mod asks for (the request lane): their own threads, never behind the prefetch's and the
        # rebuilds' (a first visit's requested blocks waited 20-38 s for a heightmap thread, nyc_speed.py --cold
        # down Uptown at 100 mph, 2026-11-02)
        self.hm_req_pool = ThreadPoolExecutor(HM_REQUEST_THREADS, thread_name_prefix="heightmap-req")
        self.hm_here, self.hm_here_lock = 0, threading.Lock()  # blocks building in this process (far tiles wait)
        # a block's base photo rendered beside its heights (they do not depend on each other): after them it added
        # 2.3 s to a 12 s Baltimore block on a Steam Deck (2026-10-20)
        self.base_pool = ThreadPoolExecutor(HM_THREADS, thread_name_prefix="base-photo")
        # the photos a player waits for (a teleport's first block, the request lane's): never queued behind the other
        # blocks' (each holds a base-photo thread until its block process renders it; a teleport's photo waited
        # ~20 s behind the old place's on a Deck, 2026-10-23)
        self.urgent_base_pool = ThreadPoolExecutor(2, thread_name_prefix="base-urgent")
        self.geo_list_pool = None           # (geo_dropped: the session folder listed off the event loop)
        self.prov_pool = ThreadPoolExecutor(2, thread_name_prefix="provisional")    # follow blocks sent provisional
        self.prov_info = {}             # (aid, cx, cy) -> a provisional follow block's info (until the graded one)
        self.base_shown = OrderedDict()  # (aid, cx, cy) -> the base photo name last sent for that block (note_base)
        self.ground_bases = {}          # (aid, cx, cy) -> its ground stand-in photos (write_ground_base), until graded
        self.ground_pool = ThreadPoolExecutor(1, thread_name_prefix="ground-ahead")   # groundahead.py
        # the bridges round each car for the mod's deck guard (deckspans.py; reads map cells: not behind the ground ahead)
        self.deck_pool = ThreadPoolExecutor(1, thread_name_prefix="deck-spans")
        # the water plans (Connection.sea_tiles) apart: a plan takes seconds and holds while a teleport's block is
        # built (pacer.hold), and the ground ahead (a few ms) queued behind them: 2.2 s at 275 km/h (2026-11-07)
        self.sea_pool = ThreadPoolExecutor(1, thread_name_prefix="sea-plan")
        # the world map's requests (GPS route, address search, map tiles): their own threads, so a teleport's tile
        # builds on the default pool do not hold them back (a route took 30 s after one, 2026-10-14)
        self.ui_pool = ThreadPoolExecutor(2, thread_name_prefix="map-ui")
        # the search box's own: a search can take seconds, and must not hold up a route or the map's tiles
        self.search_pool = ThreadPoolExecutor(4, thread_name_prefix="map-search")
        # the status bar's place names (placenames.py): a thread of their own, a region's first fetch takes seconds
        self.place_pool = ThreadPoolExecutor(1, thread_name_prefix="place-names")
        # the modding API's places (places.py): their own thread, so an add-on asking often never holds up the status
        # bar's names or the 3D map's labels on place_pool
        self.api_pool = ThreadPoolExecutor(1, thread_name_prefix="api-places")
        # place details (placedetails.py): disk reads only, a thread of their own so a places follow-up's tile fetch on
        # api_pool never holds up an answer that is already on disk
        self.details_pool = ThreadPoolExecutor(1, thread_name_prefix="place-details")
        # place photos (placephotos.py): lookups of seconds on the internet, a thread of their own, both made by the
        # first request the player's settings allow (off by default: nothing at all then)
        self.photo_lookups = None           # (placephotos.Photos, its ThreadPoolExecutor)
        self.photo_jobs = placephotosmod.Jobs()
        self._place_names_lock = threading.Lock()
        # (a thread per helper slot too: a far thread waits for its tile's builder, here or on a helper)
        self.cache_dir = cache_dir
        self.picking = None          # the settings page's file window open (apppaths.pick): for which path
        revisitmod.CACHE_DIR = cache_dir
        staticmaps.CACHE_DIR = cache_dir
        self.refetched = 0              # far textures whose missing photo tiles were fetched here (make_tile)
        try:                            # (BeamMP sharing v2: a session's mark left by an earlier run; share_hub sets it)
            os.remove(os.path.join(cache_dir, "share", "active"))
        except (OSError, TypeError):
            pass
        # (FAR_SPARE_THREADS beyond the far workers whenever there is a far pool, as when compute sharing's helper
        # slots were added to it: the far pool's own queue orders what they submit)
        self.tile_pool = ThreadPoolExecutor(tile_workers + (FAR_SPARE_THREADS if far_pool is not None else 0),
                                            thread_name_prefix="far")
        # (the 3D map's big leap, the user 2026-11-07: "big leaps in world gen speed": every far worker while the map
        # is open, FAR_DRIVE of them while driving: tile_workers is the pool's whole size, main() sizes it)
        self.far_max = tile_workers
        self.far_drive = min(tile_workers, FAR_DRIVE)
        # a cached place's far tiles put back in bulk (farrestore.py: restore_far), in a thread of its own; the tiles a
        # batch has under way (the streamers pass over them meanwhile: Connection._next_tile) and those tried once
        self.restore_pool = ThreadPoolExecutor(1, thread_name_prefix="far-restore")
        self.restoring, self.restore_tried = set(), set()
        self.restore_stats = {"batches": 0, "asked": 0, "restored": 0, "seconds": 0.0}
        self.far_gate = DynGate(lambda: self.far_limit())
        # Road plans (grading) of the map cells ahead of the player, made before a block needs them: a
        # cell's first plans (and street widths) take 2-10 s, more than a block move allows at speed
        # One thread takes the most urgent cell of the latest pose's list each time (not a FIFO: cells
        # queued while parked must not hold up the ones on the path once the player drives off)
        self.warm_want = []             # (grader, cell key), most urgent first (replaced every pose)
        # The follow / prefetch blocks build in processes of their own (blockworker.py: cores of their own,
        # not this interpreter's lock): (ProcessPoolExecutor of one, its queue of the road cells ahead) per
        # lane, LANE_REQUEST and LANE_PREFETCH, so a block the mod asks for never waits behind a prefetch
        # (one shared process: answers up to 4 s at 90 m/s, 2026-10-12). Empty: built in hm_pool's threads.
        self.block_pools = list(block_pools)
        # Far-tile geometry in worker processes too (blockworker.far_geometry; the texture stays here): a
        # ProcessPoolExecutor of tile_workers, or None (built in tile_pool's threads)
        self.far_pool = far_pool
        self.road_pool = road_pool          # road tiles in processes (blockworker.roads_tile), else threads
        self._veg_jobs, self._veg_job_lock = {}, threading.Lock()      # (_veg_geo_job)
        # the highway signs (signstream.py) in the same processes: no process of their own, their map cells warm there
        # (at most signstream.WORKERS a connection, only for road tiles sent)
        self.sign_pool = road_pool
        # far building tiles in a process of their own: in the road pool (first come, first served) a teleport's
        # hundreds of them queued ahead of the road tiles under the car, which drove on bare ground for minutes
        # (Sinaia 2026-10-15); falls back to the road pool
        self.far_bld_pool = far_bld_pool or road_pool
        self.warm_cv = threading.Condition()
        self.warm_thread = None
        self.tile_workers = tile_workers
        self.delta_pool = msgs.PyJobs(1, "deltas")      # swap group deltas (emit_groups): a PyJob (Rust's threads)
        self.kfun, self.hysteresis, self.radius = kfun or self.layout.k, hysteresis, radius
        self.status_interval = status_interval
        # M1h: the line-of-sight far field. One worker builds the anchors' zmax grids (coarse DEM
        # passes) so neither a heightmap nor a tile ever waits behind one.
        if horizon and near_visual not in MESH_LAYOUT:
            raise ValueError("horizon mode needs the mesh (or detail) near-visual mode")
        self.horizon = bool(horizon)
        self.horizon_pool = ThreadPoolExecutor(1, thread_name_prefix="horizon") if self.horizon else None
        self.ahead_pool = ThreadPoolExecutor(1, thread_name_prefix="download-ahead")   # download_ahead
        self.reach_pool = ThreadPoolExecutor(1, thread_name_prefix="reach-cells")    # Connection.reach_tree's cells
        # ... and its trees, grown here, never on the event loop: a tree's grow rebuilds the graph's index when cells came
        # since (reach.rs grow_impl), seconds in a dense city on a busy CPU (a player's Tokyo session, dev.431: 52 event
        # loop stalls in reach.grow, 725 s in all, the longest 51 s, every game message waiting)
        self.reach_grow_pool = ThreadPoolExecutor(1, thread_name_prefix="reach-grow")
        self.ahead_busy = False
        self.ahead_last = None          # (anchor id, x, y) of the last round
        self.ahead_stats = {"dem": 0, "cells": 0, "deferred": 0}
        self.route_pool = ThreadPoolExecutor(1, thread_name_prefix="route-download")   # Connection.route_download
        self.horizon_grids = {}             # anchorId -> farfield.HorizonGrid
        # the far field's potentially visible set (farpvs.py): far tiles hidden behind terrain from where the player
        # can be soon get a small texture; per anchor its elevation rings and viewpoints (one worker), per connection
        # its set (Connection.pvs_tick)
        self.pvs_on = farpvsmod.available() and self.horizon      # (the camera's height: horizon mode's update_eye)
        self.pvs_pool = ThreadPoolExecutor(1, thread_name_prefix="far-pvs") if self.pvs_on else None
        self.pvs_fields = {}                # anchorId -> farpvs.Field
        self.pvs_building = {}              # anchorId -> (future, radius)
        self.pvs_failed = {}                # anchorId -> monotonic time of a failed ring build
        self.pvs_stats = {"hidden": 0, "screen": 0, "texels_saved_M": 0.0, "revealed": 0, "sets": 0, "viewpoints": 0,
                          "set_s": 0.0, "rings_s": 0.0}
        self.anchors_preparing = {}     # id -> Anchor whose first block is building (prepare_anchor: its grid early)
        self.coarse_keys = set()        # global far tiles of a teleport's coarse cover: FIRST_RAMP_TEX_PX (tile_tex_px)
        # (BNE_FIRST_GROUND: a cover's tile queued and not built yet, tile key -> the anchor whose prebuild alone asked
        # for it, None once a selection waits for it. As in coarse_keys until built, whatever the ramp does: tile())
        self.cover_jobs = {}
        self.horizon_inflight = {}          # anchorId -> (future, half-size)
        self.horizon_failed = {}            # anchorId -> monotonic time of the last failed build
        self.horizon_blocks = OrderedDict()     # (zoom, x, y, block) -> block maxima, LRU
        self.anchors = {}
        self._next_anchor = 1
        self.connections = set()
        self.stream_leases = streamleases.Registry()
        # Heightmaps: (anchorId, cx, cy) -> info, LRU order.
        self.hm = OrderedDict()
        self.hm_inflight = {}
        self.hm_removing = {}           # key -> the removal of its evicted files (evict_heightmaps; terrain waits)
        self.hm_stage = {}              # terrain key -> what its build waits on now (the stuck log, prepare_terrain)
        self.block_files = fast.native(569, "terrain file ownership").BlockFiles()
        self.ter_serial = itertools.count()
        self.base_stale = BaseStale()   # blocks whose base photo lacks lazy imagery (NAIP) still to come
        self.base_backoff = {}          # block -> its wait after no progress (Connection.base_refresh, BASE_BACKOFF_S)
        self.base_skipped = set()      # blocks built without their photo (a fast player's prefetch: base_refresh)
        self.base_none = {}             # block -> its full photos refused for missing imagery (BASE_NONE_TRIES)
        self.quick_pool = ThreadPoolExecutor(1, thread_name_prefix="quick-base")   # stand-in photos (_quick_later)
        self.quick_early = ThreadPoolExecutor(2, thread_name_prefix="quick-early")   # ... started with a block (fast)
        self.quick_lock = threading.Lock()  # (_quick_once: a block's stand-in made once)
        self.quick_made, self.quick_running = {}, {}
        self.quick_futs = {}            # (aid, cx, cy) -> a requested block's stand-in photo started with it (fast)
        if v2host.ON:                   # (architecture v2 V1: the build threads as lanes of the Rust scheduler)
            Server._v2_lanes(self)
        self.photo_pool = None          # requested blocks' photos and stand-ins (main(): PHOTO_PROCESS_MIN_CPUS)
        self.recent_full = collections.deque(maxlen=RECENT_FULL)  # (aid, cx, cy, rgb, canopy or None): last photos
        self.base_lock = threading.Lock()
        self.pads_rebuild = set()       # blocks built without gas station pads that lie on them (pads_stale)
        self.roads_rebuild = set()      # blocks built before every road cell under them was on disk (roads_refresh)
        self.roads_need = {}            # ... and what each waits for: "roads" (its roads painted) or "landcover"
        self.seat_tries = {}            # block -> [incomplete-seat builds in a row, last build's start, its end] (_hm_done)
        self.repaint_retry = {}         # block -> (failed repaints in a row, time.monotonic it may be tried again)
        self.hm_repainting = {}         # block -> repaints under way: its cached revision kept (evict_heightmaps)
        self.seat_input_at = float("-inf")  # (time.monotonic) the latest input a short seat may have lacked (seat_input)
        self.pads_changed_at = 0.0      # (time.monotonic) the last new pad: Connection.pads_refresh waits a little
        self.fast = False               # the player faster than FAST_BASE_V (the latest pose): photos follow blocks
        self.base_pending = {}          # block -> the analysis regions its base photo was rendered without
        self.base_rev = itertools.count(1)
        self.hm_committed = deque(maxlen=HM_KEEP_COMMITTED)
        # anchors a teleport left (Connection._prepare_anchor): their queued road / sign tiles and terrain blocks are
        # dropped, not built (the user, 2026-11-11: "if the server is still building one city but initiates a
        # teleport, stop generating the old city"; a fresh Albuquerque waited behind the Newark it left, its graded
        # first block and road tiles still building 46 s later); back when the teleport is never committed
        self.abandoned = set()
        self.hm_sent = _SentLog(maxlen=HM_KEEP_SENT)
        # Far tiles: (anchorId, key) -> TileInfo, LRU order; files are far_<anchorId>_<key>.<fmt>.
        self.tiles = OrderedDict()
        # Who writes a far tile slot: ONE lease table (farowner.py); tile_inflight / restoring / renewing are its views
        # (restoring also written by the restore reservation: farowner's docstring).
        self.renewing = set()
        self.tile_inflight = {}
        farowner.init(self)
        # A node across the global tiles' region edge is a piece per global tile it overlaps (farfield.Piece), each
        # its node's geometry and texture cut: (anchorId, node key) -> {"built", "tex": (DDS bytes, bytes, sources,
        # pending regions)} of the last few, so the node's other pieces build neither again
        self.piece_parts = OrderedDict()
        self.build_stats = deque(maxlen=500)   # seconds per built tile, for the log
        self.level_stats = {}                  # level -> deque of (build s, texture s, shape B, texture B)
        self.prune_delay = PRUNE_DELAY
        self.prune_recheck = PRUNE_RECHECK
        self.retired_keep = RETIRED_KEEP
        self.delete_interval = DELETE_INTERVAL
        self.delete_max_rate = DELETE_MAX_RATE if near_visual in MESH_LAYOUT else 1.0 / DELETE_INTERVAL
        self.delete_queue = deque()     # (path, tile key or None) waiting for a rate-limited delete
        self._deleting = False
        self._prune_scheduled = set()   # keep_from values waiting out prune_delay (schedule_prune)
        # keep_from values past prune_delay, waiting for a held or busy anchor: ONE recheck timer for all (_prune_pass;
        # Codex r259c S5: a timer chain per keep_from behind one pinned anchor grew with every far_done)
        self._prune_ready = set()
        self._prune_timer = None
        # Real weather at the player (weather.py): a weathermod.Service, or None (--weather off)
        self.weather = weather
        # Live air traffic (airtraffic.py): asked by the mod only while the player turned it on; the answers shared by
        # every connection per cell and slot, the routes in memory only
        self.radio_directory = None   # created on the first consenting connection
        self.airtraffic = airtrafficmod.Service(net=self.net)
        self.airroutes = airtrafficmod.Routes(net=self.net)
        # Winter W1 (snow.py): a snowmod.Service when BNE_WINTER is set (main), else None: no snowstate at all
        self.snow = None
        self.roadstate = None       # (the local road state, roadstate.py: BNE_ROAD_STATE=local with winter's roads)
        # Live weather sounds (liveaudio.py): the weathersynth child, started by a 'weather_audio' with mode 'live'
        self.liveaudio = liveaudiomod.LiveAudio()
        # Real gravity at the player (gravity.py): a gravitymod.Provider, or None (--gravity off)
        self.gravity = gravity
        if gravity is not None:
            gravity.busy = self.live_busy   # (its one large download waits for the world to load)
        # On-screen data credits (credits.py): a creditsmod.Credits, or None (--credits off; Server()'s default)
        self.credits = credits
        self.surface = surface      # surface.Surface: ground models under the physics block (--surface on)
        if surface is not None and self.airports is not None:      # the runways painted in (GitHub #337)
            surface.extra_pads = self.airports.runway_pads
        if surface is not None and hasattr(surface, "bus_pads"):    # the bus stations' yards painted in as well (task 020)
            import busstations
            surface.bus_pads = busstations.ON           # (the road tiles keep the yards' pads)
        self.mapdata = mapdata      # mapdata.MapData for the roads (--roads on), else None
        if mapdata is not None and getattr(mapdata, "dem", 0) is None:
            mapdata.dem = self.dem  # (gradesep's ground)
        self.grading = bool(grading) and mapdata is not None   # ground graded under roads (grading.py)
        # the lids a bare-earth DEM leaves out over a tunnel under a ground road (tunnellids.py, GitHub #1083)
        import tunnellids
        self.lids = (tunnellids.Lids(mapdata, lambda la, lo: self.dem.sample(la, lo, gradingmod.PROFILE_ZOOM))
                     if self.grading and tunnellids.ON else None)
        # street widths measured between the buildings (roadwidth.py), decided once per road per run
        self.sidewalks = sidewalks  # raised sidewalk meshes with the road tiles (sidewalks.py)
        self.buildings = buildings  # building meshes with the road tiles (buildings.py)
        # gas stations with refuelling with the road tiles (gasstations.py; the user, 2026-10-23)
        # (the settings page's switch turns them off and on again: set_gas_stations; never on without the flag)
        self.gas_allowed = bool(gas_stations) and mapdata is not None
        self.gas_stations = self.gas_allowed
        # the station finder's index (stationindex.py: the map's gas station / EV charger layers, Nearest, the low fuel
        # prompt; the user, 2026-11-09), beside the map data's cache; None without map data
        raw = getattr(mapdata, "raw_dir", None)
        self.stations = stationindexmod.StationIndex(os.path.join(raw, "stationindex"), mapdata) if raw else None
        # OpenStreetMap's fuel stations (osmfuel.py, the OSM test: the user, 2026-10-28, "lets test OSM if it is too laggy
        # we will revert"): fetched in the background per cell around the road tiles the car wants, never waited for; a
        # cell with stations that came after its tiles were sent sends them again (osm_fuel_want)
        if hasattr(mapdata, "osm_tags_warm"):       # (the OSM road tag shards' manifest and head: osmtagshards.py)
            threading.Thread(target=self._osm_tags_warm, name="osmtags-warm", daemon=True).start()
        self.osm_fuel = None
        if self.gas_allowed and mapdatamod.OSM_FUEL and hasattr(mapdata, "osm_fuel_fetch"):
            self.osm_fuel = ThreadPoolExecutor(OSM_FUEL_THREADS, thread_name_prefix="osm-fuel")
            self.osm_fuel_done, self.osm_fuel_wait = set(), {}
            self.osm_fuel.submit(self._osm_fuel_warm)
        self.rsigns_on = True       # the settings page's Road signs (roadsigns.enabled, with BNE_ROADSIGNS=on)
        self.dej_on = False         # the settings page's German junction signs (designs.enabled; BNE_DEJUNCTIONS forces it;
                                    # off by default until its in-game performance check)
        self.dirs_on = False        # the settings page's Direction signs (dirsigns.enabled; BNE_DIRSIGNS=on forces it)
        self.towns_on = True        # the settings page's Town signs (townentry.enabled; BNE_TOWNSIGNS=on / off forces it;
                                    # on by default since 2026-11-10, the user's call)
        self.road_wear = None       # the settings page's Road detail (roadwear.tier_of: 'off' / 'basic' / 'full', the
                                    # quality presets'; None: roadwear.DEFAULT_TIER; BNE_ROAD_WEAR forces it)
        if self.gas_stations and surface is not None and hasattr(surface, "gas_pads"):
            surface.gas_pads = True     # their forecourts painted asphalt (surface.Surface.fuel_pads)
        self.traffic = bool(traffic) and mapdata is not None   # the AI road graph around the player (navgraph.py)
        self.road_widths = (roadwidthmod.RoadWidths(
            lambda key: mapdata.cell(key, layers=("buildings",), kind="demand").layers.get("buildings"),
            roadwidthmod.store_dir(cache_dir, mapdata)).get
            if road_widths and mapdata is not None else None)
        if vegetation is not None:      # trees kept off the roads' drawn widths (vegetation._mask_roads)
            vegetation.surface, vegetation.widths = surface, self.road_widths
        self.grader_lock = threading.Lock()
        # (the hooks blockworker installs in every process, grading.PROFILE_PINS and roadsys.GROUND / DISK_FN, read this
        # server's map data, DEM, ground rules and plan store when this process grades a block itself: the first block
        # of an anchor while driving failed without them under BNE_ROADSYS=surface, 2026-11-26)
        blockworker.attach_main(self)
        # The download cache's bookkeeping (cache.py): every producer reports its disk hits and writes
        self.cache = cache
        self.covermap = None            # the map's cache view (covermap.CoverMap; main_async, with a Cache)
        self.perf = perfstats.Collector()   # the anonymous performance data of the reports (telemetry.py, perfstats.py)
        self.areas = None               # saved areas downloaded ahead (areas.Areas; main_async, with a Cache)
        self.fast_pool = None           # the saved areas' fast mode: its own road processes (fast_precache)
        self.make_fast_pool = None      # n -> such a pool (main_async: the road pool's initializer), or None
        self.models_ahead = None        # threedmr.Ahead (main: the 3dmr models' outlines asked for ahead of the tiles)
        self.models_looked = -math.inf  # time.monotonic() of models_look's last look
        self.late = None                # latework.LateWork (start_late: road content built short, built again later)
        self.late_pool = None
        # the settings page's "Restart world server" (srvrestart.py): the start-time values of the settings read only
        # at a start (hello.startSettings; main), whether a supervisor starts this server again (hello.restartable), and
        # main_async's stop (set by request_restart)
        self.start_settings = None
        self.start_fixed = []           # (ids set by hand: the page cannot change them, hello.startFixed)
        self.restartable = False
        self.restart_key = None         # (the capability in the game's folder: srvrestart.write_key)
        self.stop_future = None
        self.restart_wanted = False
        self._fast_lock = threading.Lock()
        if cache is not None:
            for producer in (self.dem, self.imagery, self.deshadow, self.colormatch):
                if producer is not None:
                    producer.disk = cache

    def _empty_trash(self):
        """What earlier runs left in the cache's trash (_rmtree_outside): a server ended with the game while it was
        deleting a session moved there (the game closing ends the server's processes) left the rest of it for good, GBs
        of tiles that no later run looked at (GitHub #599: 9 GB of old sessions). Deleted in a background thread (a
        whole session is thousands of files; the start does not wait). An entry whose server still runs (its pid in its
        name, xproc.alive) is that server's own delete under way and is left to it (a rename keeps the folder's old
        time, so its age says nothing). Returns the thread, or None (nothing there)."""
        cache = getattr(self, "cache_dir", None)
        trash = os.path.join(cache, TRASH_DIR) if cache else None
        try:
            names = os.listdir(trash) if trash else []
        except OSError:
            return None
        import xproc
        old = []
        for n in names:
            parts = n.rsplit("_", 2)
            pid = int(parts[1]) if len(parts) == 3 and parts[1].isdigit() else None
            if pid is not None and pid != os.getpid() and xproc.alive(pid):
                continue
            old.append(os.path.join(trash, n))
        if not old:
            return None
        log.info("trash: deleting %d folders earlier runs left in %s", len(old), trash)

        def run():
            for p in old:
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    self._remove(p)
        t = threading.Thread(target=run, name="trash", daemon=True)
        t.start()
        return t

    def _scan_sessions(self):
        """Session folders left by earlier runs (only ones we marked): one whose marker is untouched
        for SESSION_STALE_S goes now, with the engine's .cdae caches of its shapes; a younger one is
        kept as an orphan until a game claims it or sweep_sessions deletes it. With no game running (the usual start:
        the launcher starts the server first) every earlier session goes now: no game can claim it, and no file
        watcher sees it go, where the sweep's later move of four sessions out of the user folder froze the game for
        2 x 8.6 s ("FileWatchers", 2026-11-02). Then the trash earlier runs left and these moves (_empty_trash)."""
        wall, now = time.time(), time.monotonic()
        no_game = not game_running()
        for d in glob.glob(os.path.join(self.root, "*", SESSION_MARKER)):
            sid = os.path.basename(os.path.dirname(d))
            if sid == self.sid:     # a restart in the same second with the same suffix: ours now, never released
                continue
            try:
                age = wall - os.path.getmtime(d)
            except OSError:
                continue
            if age > SESSION_STALE_S or no_game:
                self._rmtree_session(sid, later=True)
            else:
                self.orphans[sid] = now
                log.info("session %s of an earlier run (%.0f min old) kept until the game says whether it still "
                         "shows its tiles", sid, age / 60)
        # a session folder of ours that lost its marker (one of 2026-11-13 stayed on the dev PC for 12 days, 240 MB): by
        # its name, untouched for SESSION_STALE_S (or no game running), never one a game claims (no marker: none can)
        for d in glob.glob(os.path.join(self.root, "*")):
            sid = os.path.basename(d)
            if sid == self.sid or not SESSION_ID.fullmatch(sid) or not os.path.isdir(d) or \
                    os.path.exists(os.path.join(d, SESSION_MARKER)):
                continue
            try:
                age = wall - os.path.getmtime(d)
            except OSError:
                continue
            if age > SESSION_STALE_S or no_game:
                log.info("session folder %s without its marker (%.1f days old): deleted", sid, age / 86400)
                self._rmtree_session(sid, later=True)
        if no_game:
            self._wipe_leaked_packs_once()
            self._prune_packs()
        self._sweep_scratch(later=True)
        self.trash_thread = self._empty_trash()

    def _sweep_scratch(self, later=False):
        """What killed road processes left of their scratch (scratchdir): private folders no process holds any more,
        beside the sessions and in the staging folder, and old files in the shared scratch folders. Any thread."""
        import scratchdir
        import staging
        n = scratchdir.sweep(self.root, lambda d: self._rmtree_outside(d, later=later))
        stage = staging.staging_dir(os.path.join(self.root, "x"))
        if stage:
            n += scratchdir.sweep(stage)
        files = sum(scratchdir.sweep_files(os.path.join(self.root, d)) for d in SCRATCH_DIRS)
        if n or files:
            log.info("scratch of ended road processes removed: %d folders, %d files", n, files)

    def _pack_ledger(self):
        """The packs we write into the game's terrain texture cache (terrainpacks.Ledger, in the server's cache)."""
        led = self.__dict__.get("_ledger")
        if led is None:
            led = self._ledger = terrainpacksmod.Ledger(getattr(self, "cache_dir", None))
        return led

    def _record_pack(self, name):
        """Base photo `name` of this session gets its packed copy now (written here or in a block process): recorded
        first, so it goes with the session whatever happens to the photo (terrainpacks.py)."""
        try:
            Server._pack_ledger(self).record(
                terraincache.base_key(f"{self.vfs_dir}/{name}", base_ao_vfs(self.base_px)), self.sid)
        except Exception as e:          # (never in the photo's way)
            log.debug("terrain pack ledger: %s", e)

    def _photo_pack_keys(self):
        """The pack keys of every base photo on disk in any session folder (whichever photo size it was made at)."""
        keys = set()
        for path in glob.glob(os.path.join(self.root, "*", "*_base*.jpg")) + \
                glob.glob(os.path.join(self.root, "*", "*_base*.png")):
            vfs = f"/temp/beamngEarth/{os.path.basename(os.path.dirname(path))}/{os.path.basename(path)}"
            for px in BASE_SIZES:
                keys.add(terraincache.base_key(vfs, base_ao_vfs(px)))
        return keys

    def _prune_packs(self):
        """No game running (the start): the recorded packs of sessions gone deleted, the rest capped, then once the
        packs earlier builds leaked (terrainpacks.py). Every count and size logged."""
        try:
            pdir = terraincache.cache_dir(self.user_dir)
            led = self._pack_ledger()
            live = {self.sid, *self.orphans} | {os.path.basename(d) for d in glob.glob(os.path.join(self.root, "*"))
                                                if SESSION_ID.fullmatch(os.path.basename(d))}
            n, b = terrainpacksmod.prune(led, pdir, live)
            if n:
                log.info("terrain texture cache: %d packs of sessions gone deleted (%.2f GB)", n, b / 1e9)
            n, b = terrainpacksmod.cap(led, pdir, protect=set(led.keys_of(self.sid)))
            if n:
                log.info("terrain texture cache: %d oldest packs over the %.0f GB cap deleted (%.2f GB)", n,
                         terrainpacksmod.CAP_BYTES / 1024 ** 3, b / 1e9)
            if getattr(self, "cache_dir", None):
                keep = self._photo_pack_keys() | set(led.entries())
                terrainpacksmod.wipe_v2(pdir, keep, os.path.join(self.cache_dir, terrainpacksmod.WIPE_MARK))
        except Exception as e:          # (a cache clean-up never stops the start)
            log.warning("terrain texture cache clean-up: %s: %s", type(e).__name__, e)

    def _base_cache_files(self, sid):
        """Detail mode's packed copies of session sid's base photos in the game's terrain texture cache (terraincache.py):
        they go with it (blocks evicted during a run took theirs, prune; whatever a run left behind stayed for good,
        ~1.4 MB a block, 3.9 GB of them by 2026-10-18)."""
        out = []
        for path in glob.glob(os.path.join(self.root, sid, "*_base*.png")) + \
                glob.glob(os.path.join(self.root, sid, "*_base*.jpg")):       # (.png: before 2026-11-04)
            for px in BASE_SIZES:           # (whichever size it was made at)
                key = terraincache.base_key(f"/temp/beamngEarth/{sid}/{os.path.basename(path)}", base_ao_vfs(px))
                p = os.path.join(terraincache.cache_dir(self.user_dir), key + ".dds")
                if os.path.exists(p):
                    out.append(p)
        # ... and every pack recorded for it, its photo there or not (terrainpacks.py: photos deleted on their own left
        # their packs for good, 965 of them on the dev PC by 2026-11-25)
        for key in Server._pack_ledger(self).keys_of(sid):
            p = os.path.join(terraincache.cache_dir(self.user_dir), key + ".dds")
            if p not in out and os.path.exists(p):
                out.append(p)
        return out

    def _remove_base(self, name):
        """A base photo name in out_dir gone with its packed copies in the game's terrain texture cache (whichever size it
        was made at). A replaced stand-in or earlier refresh lost only its photo, its 5.6-22 MB pack stayed for good:
        one a block at speed, 165 GB in the cache of a test PC by 2026-11-03."""
        for p in self._base_paths(name):
            self._remove(p)

    def _base_paths(self, name):
        """_remove_base's files: the packed copies first, then the photo (a delete queue cut short leaves a photo, which
        the session's clean-up finds, never a pack without one)."""
        return [os.path.join(terraincache.cache_dir(self.user_dir),
                             terraincache.base_key(f"{self.vfs_dir}/{name}", base_ao_vfs(px)) + ".dds")
                for px in BASE_SIZES] + [os.path.join(self.out_dir, name)]

    PACK_WIPE_MARK = "terrainpacks_wiped_v1"   # in the cache dir: the one wipe of the leaked packs done
    PACK_WIPE_MIN_BYTES = 5 * 1024 ** 3

    def _wipe_leaked_packs_once(self):
        """Once (no game running): the game's terrain texture cache moved to the trash when it holds over
        PACK_WIPE_MIN_BYTES, the base photo packs earlier builds leaked (_remove_base). It is a cache: the game packs
        what it needs again (a few seconds at the next level load, stock maps' materials at their next use)."""
        mark = os.path.join(self.cache_dir, self.PACK_WIPE_MARK)
        if os.path.exists(mark):
            return
        d = terraincache.cache_dir(self.user_dir)
        total = 0
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        total += e.stat().st_size
                    except OSError:
                        pass
                    if total > self.PACK_WIPE_MIN_BYTES:
                        break
        except OSError:
            pass
        if total > self.PACK_WIPE_MIN_BYTES:
            log.info("terrain texture cache over %.0f GB (leaked base photo packs): moved out, deleted in the background",
                     self.PACK_WIPE_MIN_BYTES / 1024 ** 3)
            self._rmtree_outside(d, later=True)
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            open(mark, "w").close()
        except OSError:
            pass

    def _rmtree_session(self, sid, later=False):
        """Session sid's folders (and its base photos' terrain cache copies) removed at once: moved out of the user
        folder and deleted (later: only moved, the trash thread deletes them). For when no game watches the folder
        (the start); a running game's sessions go file by file (_session_paths, queue_delete)."""
        for path in self._base_cache_files(sid):
            self._remove(path)
        for d in (os.path.join(self.root, sid), os.path.join(self.cdae_root, sid.lower())):
            self._rmtree_outside(d, later=later)

    def _session_paths(self, sid):
        """Session sid's files for the rate-limited delete queue, in order: its base photos' terrain cache copies, the
        session's and its .cdae cache's files, the marker, the folders. (Blocking: a whole session is ~11k files.)"""
        d = os.path.join(self.root, sid)
        cd = os.path.join(self.cdae_root, sid.lower())
        marker = os.path.join(d, SESSION_MARKER)
        files = sorted(p for p in glob.glob(os.path.join(d, "*")) + glob.glob(os.path.join(cd, "*")) if p != marker)
        return self._base_cache_files(sid) + files + [marker, d, cd]

    def _rmtree_outside(self, d, later=False):
        """Remove folder d of the game's user folder: moved out of it first (into the cache's trash, one rename) and
        deleted there (later: left there for _empty_trash). Deleted in place, a whole session's thousands of files were
        as many notifications for the game's file watcher, on its main thread: a 4 s frame at Utrecht 2026-10-30
        ("FileWatchers 1501.7"); the move alone of four sessions froze it too (2 x 8.6 s, 2026-11-02), so a running
        game's sessions go file by file instead (_session_paths). In place when the move cannot be made (the cache on
        another drive)."""
        if not os.path.isdir(d):
            return
        cache = getattr(self, "cache_dir", None)
        if cache:
            trash = os.path.join(cache, TRASH_DIR, f"{os.path.basename(d)}_{os.getpid()}_{time.monotonic_ns()}")
            try:
                os.makedirs(os.path.dirname(trash), exist_ok=True)
                os.replace(d, trash)
                if later:
                    return
                d = trash
            except OSError:
                pass
        shutil.rmtree(d, ignore_errors=True)

    def _touch(self, sid):
        try:
            os.utime(os.path.join(self.root, sid, SESSION_MARKER))
        except OSError:
            pass

    def claimed_sessions(self):
        """Earlier runs' sessions still owned by connected or reconnecting games."""
        out = self.stream_leases.sessions()
        for c in self.connections:
            if getattr(c, "lease", None) is None:
                out |= c.sessions
        return out

    def _ground_textures(self, user_dir, game_dir):
        """(a thread) the wet look's packs at the photo size in use (terrainprefill.prefill only_wet: level files only),
        then terraintex.ensure and the rest: the squares' PNGs exist before their packs."""
        px = getattr(self, "base_px", BASE_PX)
        terrainprefill.prefill(user_dir, game_dir, active_px=px, on_wet_ready=self.wet_packs_ready, only_wet=True)
        terraintexmod.ensure(user_dir, game_dir)
        terrainprefill.prefill(user_dir, game_dir, active_px=getattr(self, "base_px", px))

    def wet_packs_ready(self, px, layers=None):
        """(any thread) The wet look's packs of ground photo size px are done: layers = the paved layers whose packs
        are all on disk (the others stay dry in the mod), None = no gate (no prefill: the game packs them as before).
        Every connection is told: at once through the loop when there is one, else (or if that is missed) at its next
        pose (Connection.wet_packs_due)."""
        lock = getattr(self, "wet_lock", None)
        if lock is None:
            return
        val = None if layers is None else sorted(layers)
        with lock:
            if self.wet_ready.get(int(px), False) == val:
                return
            self.wet_ready[int(px)] = val
            self.wet_version += 1
        log.info("terrain prefill: the wet look's packs at %d px ready (%s)", px,
                 "no gate" if val is None else ", ".join(val) or "no paved layer verified: they stay dry")
        loop = getattr(self, "loop", None)
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._send_wet_ready)

    def wet_packs_msg(self):
        """(version, the 'wet_packs' message) of the readiness now: ready = {photo size: [layers] or "all"}."""
        with self.wet_lock:
            ready = {str(px): ("all" if v is None else list(v)) for px, v in sorted(self.wet_ready.items())}
            return self.wet_version, {"type": "wet_packs", "ready": ready}

    def _send_wet_ready(self):
        for c in list(getattr(self, "connections", ()) or ()):
            due = getattr(c, "wet_packs_due", None)
            if callable(due):
                due()

    def check_user_dir(self, conn, game_path):
        """The game's own user folder (hello.userPath) against the one this server writes into: a game whose user
        folder is elsewhere (moved in BeamNG's launcher, its own -userpath, a folder name the launcher misread) never
        finds our tiles: the car on a flat plane, "loading terrain" for good (GitHub #770). Told to the player, and
        saved for the launcher's next start (apppaths.set_user_dir) when it is one the game has run in (its log is
        there), is apart from the app's own folder and is no other folder inside the present one. The message's "kept"
        says whether it was: only then does a new start put it right (the mod's text)."""
        if not isinstance(game_path, str) or not game_path.strip():
            return
        game = os.path.normpath(game_path.strip())
        apppaths = None
        try:
            apppaths, _ = _app_modules()
            network = not apppaths.on_a_drive(game)     # (a network path: compared as text, never looked up or kept)
        except Exception:           # (no apppaths: compared as text below)
            network = False
        if not network and not os.path.isdir(game):     # (a path we cannot see: Proton's C:/users/steamuser/..., a
            return                                      # Flatpak sandbox's home: not ours to judge)
        same = apppaths.same_dir(game, self.user_dir) if apppaths is not None and not network else \
            os.path.normcase(game) == os.path.normcase(os.path.normpath(self.user_dir))
        if same:
            return
        keep = False
        if apppaths is not None and not network:
            dd = apppaths.data_dir()
            keep = (os.path.isfile(os.path.join(game, "beamng.log")) and not apppaths.inside(game, dd)
                    and not apppaths.in_user_folder(dd, game)
                    and not apppaths.other_user_folder(game, self.user_dir))
        log.error("the game's user folder is %s, but this server writes into %s: the game cannot find the world's "
                  "files (GitHub #770)%s", game, self.user_dir,
                  "; the next start uses the game's folder" if keep else
                  "; not kept (a network folder, no game log there, the app's folder, or a folder inside this one): start with "
                  "--user-dir and that folder to use it")
        if keep:
            try:
                apppaths.set_user_dir(game)
            except OSError as e:
                keep = False
                log.warning("could not save the game's user folder: %s", e)
        conn.send({"type": "user_dir_mismatch", "game": game, "server": self.user_dir, "kept": keep})

    def claim_sessions(self, conn, sessions):
        """hello / pose `sessions` of a connection: the session folders whose files the game's objects
        still use. Earlier runs' folders among them are adopted (kept, their markers touched); one this
        game named before and names no longer is released (release_session) unless another game
        claims it. Our own session and unknown names are ignored."""
        streamleases.claim_sessions(self, conn, sessions, log)

    def drop_claims(self, conn):
        """A connection closed: the sessions it claimed are orphans again (the game may come back,
        perhaps to yet another server), their grace starting now. Called once the connection left
        self.connections."""
        if getattr(conn, "lease", None) is not None:
            return                      # TCP EOF does not mean that the game's objects disappeared
        others = self.claimed_sessions()
        now = time.monotonic()
        for sid in conn.sessions - others:
            if sid in self.orphans:
                self._restart_grace(sid, now)
        conn.sessions = set()

    def _restart_grace(self, sid, now):
        """A session's grace starts again at `now`. The stored value always changes, so a sweep that read the old one
        sees the restart (_finish_session_sweep compares them): Windows' monotonic clock ticks every ~15.6 ms, and a
        restart in the same tick as the sweep's snapshot left the value equal and the folder was deleted
        (test_sweep_rechecks_ownership_after_listing, Windows CI, gate 297)."""
        prev = self.orphans.get(sid)
        self.orphans[sid] = now if prev is None or now > prev else math.nextafter(prev, math.inf)

    def release_session(self, sid):
        """An adopted session the game no longer uses: its files go through the rate-limited delete
        queue (the game loaded them, P9), the marker and the folders last."""
        if self.orphans.pop(sid, None) is None:
            return
        # (_session_paths: its base photos' packed copies first; this listed the folders alone, and every released
        # session left all its packs in the game's terrain texture cache, 2026-11-25)
        paths = self._session_paths(sid)
        log.info("session %s released by the game: deleting its %d files", sid, len(paths) - 3)
        self.queue_delete(paths)

    def _session_sweep_snapshot(self):
        now = time.monotonic()
        claimed = self.claimed_sessions()
        heartbeat = []
        if now - self.heartbeat_at >= SESSION_HEARTBEAT_S:
            self.heartbeat_at = now
            heartbeat = [self.sid, *sorted(claimed)]
        candidates = [(sid, since) for sid, since in sorted(self.orphans.items())
                      if sid not in claimed and now - since >= self.orphan_s]
        return heartbeat, candidates, self.orphan_s

    def _session_sweep_files(self, heartbeat, candidates, grace, list_files=True):
        """Touch heartbeats before checking orphan markers. The caller owns the claim state."""
        for sid in heartbeat:
            self._touch(sid)

        def idle(sid):
            marker = os.path.join(self.root, sid, SESSION_MARKER)
            try:
                return time.time() - os.path.getmtime(marker) >= grace
            except OSError:
                return True

        expired = []
        for sid, since in candidates:
            if idle(sid):
                paths = self._session_paths(sid) if list_files else None
                expired.append((sid, since, paths))
        if list_files:
            # A different server can renew any marker while a large folder is being listed.
            expired = [entry for entry in expired if idle(entry[0])]
        return expired

    def _finish_session_sweep(self, expired):
        # A game can reconnect or disconnect during the I/O. A new claim or a new grace
        # invalidates that scan. Transfer ownership to the paced queue in the same loop turn.
        claimed = self.claimed_sessions()
        gone = []
        for sid, since, paths in expired:
            if sid in claimed or self.orphans.get(sid) != since:
                continue
            del self.orphans[sid]
            log.info("session %s of an earlier run: no game claimed it, deleting it file by file", sid)
            if paths is not None:
                self.queue_delete(paths)
            gone.append(sid)
        return gone

    def sweep_sessions(self, remove=True):
        """Sweep synchronously for offline callers. With remove=False the caller removes the folders."""
        expired = self._session_sweep_files(*self._session_sweep_snapshot(), list_files=remove)
        return self._finish_session_sweep(expired)

    async def sweep_sessions_async(self):
        """Scan the filesystem off the event loop and enqueue expired sessions in order on the loop."""
        # A lost socket may belong to a minimized or paused game. Only a complete reconnect
        # snapshot or an exited game releases its terrain. The launch-time process hint is stale here.
        cutoff = time.monotonic() - LEASE_GRACE_S
        detached = [l for l in self.stream_leases.entries.values() if l.terrain_pinned
                    and l.connection is None and l.detached_at <= cutoff]
        if detached and not await asyncio.to_thread(game_running, False):
            for lease in detached:
                if lease.connection is None and lease.detached_at <= cutoff:
                    self.remove_revision_files(self.block_files.close(lease.token))
                    lease.terrain_pinned = False
        self.expire_leases()
        now_m = time.monotonic()
        if now_m - self.__dict__.setdefault("_scratch_swept_at", now_m) >= SCRATCH_SWEEP_S:     # (swept at the start)
            self._scratch_swept_at = now_m
            await asyncio.to_thread(self._sweep_scratch)
        heartbeat, candidates, grace = self._session_sweep_snapshot()
        if not heartbeat and not candidates:
            return []
        expired = await asyncio.to_thread(self._session_sweep_files, heartbeat, candidates, grace)
        return self._finish_session_sweep(expired)

    def expire_leases(self, now=None):
        """Release the stream leases of games gone longer than LEASE_GRACE_S (event loop, sweep_sessions_async):
        their pooled slots go back to the pool, their anchors' files and their sessions' folders follow the usual
        rules (the sessions' grace starts now, as drop_claims's)."""
        now = time.monotonic() if now is None else now
        gone = self.stream_leases.expire(now, LEASE_GRACE_S)
        if not gone:
            return 0
        others = self.claimed_sessions()
        for lease in gone:
            log.info("stream lease %s: its game gone %.0f s: released (%d slots, %d anchors, %d sessions)",
                     lease.token[:8], now - lease.detached_at, len(lease.slots), len(lease.anchors), len(lease.sessions))
            self.slots_let_go(set(lease.slots))
            for sid in lease.sessions - others:
                if sid in self.orphans:
                    self._restart_grace(sid, now)
        return len(gone)

    def snap(self, v):
        """Nearest block centre coordinate on the layout's grid (256 m; M4 512²: 128 m)."""
        return heightmap.snap(v, self.layout.grid)

    def alloc_anchor_id(self):
        """A new anchor id, reserved at once under one lock (new_anchor, a preload's plans: preplan, a thread of its
        own): the worker processes keep graders and frames by the id alone, so no two places may ever share one."""
        with _ANCHOR_ID_LOCK:
            aid = self._next_anchor
            self._next_anchor = aid + 1
        return aid

    def new_anchor(self, lat, lon):
        a = Anchor(Server.alloc_anchor_id(self), lat, lon, geodesy.EnuFrame(lat, lon))
        a.hm_zoom = demmod.zoom_for(lat, 1.25, demmod.FINE_ZOOM)    # ~1 m pixels where the data exists (dem.FINE_ZOOM)
        a.zooms = {lvl: self.layout.dem_zoom(lat, lvl) for lvl in range(1, farfield.HORIZON_MAX_LEVEL + 1)}
        a.zooms[0] = a.hm_zoom                      # L0 shares the terrain's DEM (§1.4)
        a.zf = farfield.global_zoom(lat)            # the global far tiles' finest zoom (geotiles phase 3b)
        if self.deshadow is not None:
            self.deshadow.prepare(lat, lon)         # the regions around it, in the background
        if self.colormatch is not None:
            self.colormatch.prepare(lat, lon)
        return a

    def unbound_place(self, lat, lon):
        """The names of Mapterhorn's regional archives the place (lat, lon) needs that this pinned session cannot read
        (dem.unreadable_at: what the start's choice asks of its own place, tq205b), logged once each; [] in an endpoint
        session and while unknown. A place a pinned session reaches after its start (another pick in the level select,
        a teleport, a long drive): its roads stay provisional there for the whole run (tq205c: the mode is never changed
        in a run, no restart is asked), until a start whose start place is there. Never raises; no network (the list
        and the binding in memory, else the start's copies on disk: run on ui_pool, never on the loop)."""
        try:
            names = demmod.unreadable_at(self.dem, lat, lon)
        except Exception as e:
            log.debug("elevation: unbound place: %s: %s", type(e).__name__, e)
            return []
        seen = self.__dict__.setdefault("_unbound_warned", set())
        new = [n for n in names if n not in seen]
        if new:
            seen.update(new)
            log.warning("elevation: %.5f, %.5f needs Mapterhorn's regional archive%s %s, which this session cannot read "
                        "(no bound copy): roads and ground stay provisional there for this session. The session's "
                        "elevation source is chosen once at the server's start, by its start place (the level "
                        "select's place, else where the car was last): a start at this place reads the tile endpoint "
                        "for the whole session", lat, lon,
                        "s" if len(new) > 1 else "", ", ".join(new))
        return names

    def anchor_q(self, anchor):
        """The anchor's height quantum, surveyed once (worker threads)."""
        with anchor.q_lock:
            if anchor.q is None:
                anchor.q = survey_q(anchor.frame, self.dem, self.layout.block * heightmap.SQUARE)
                log.info("anchor %d height quantum 1/%d m", anchor.id, round(1 / anchor.q))
            return anchor.q

    @staticmethod
    def _remove(path):
        removed = True
        for p in (path, path + ".tmp"):
            try:
                os.remove(p)
            except FileNotFoundError:
                pass
            except OSError:
                removed = False
        return removed

    def delete_gap(self):
        """Seconds until the next queued delete: delete_interval, or shorter for a long queue
        (up to delete_max_rate files/s, see DELETE_DRAIN_S)."""
        rate = min(self.delete_max_rate, len(self.delete_queue) / DELETE_DRAIN_S)
        return min(self.delete_interval, 1.0 / rate) if rate > 0 else self.delete_interval

    def _delete_pick(self, loop=None):
        """The next queued delete as a call doing the file work (None: the file stays). The decision is the event loop's
        (the tile caches); the file work need not be: _remove alone held the loop 2.8 and 5.0 s after a teleport
        (2026-11-09, os.remove under a busy disk), every game message waiting."""
        path, ck = self.delete_queue.popleft()

        # ck callable (a geotile's files): kept while it says so (asked again in the worker right before the file goes)
        if callable(ck):
            if ck():
                return None

            def work():
                if not ck():
                    self._remove(path)
            return work
        if ck is not None:
            # a far tile slot's file (an evicted tile's; built again since under the same name: it stays): only while
            # nothing caches or writes the slot, and the slot admits no writer until this unlink is done (farowner O4:
            # Server.tile waits for it; the worker's own re-check it replaces raced a writer admitted between that
            # check and the unlink)
            if ck in self.tiles or ck in self.far_owner:
                return None
            farowner.deleting(self, ck)

            def work():
                try:
                    self._remove(path)
                finally:
                    if loop is None:            # (_delete_one: no loop, on its caller's thread)
                        farowner.deleted(self, ck)
                    else:
                        try:
                            loop.call_soon_threadsafe(farowner.deleted, self, ck)
                        except RuntimeError:    # (the loop closed: nothing waits on it any more)
                            farowner.deleted(self, ck)
            return work

        def work():
            if os.path.isdir(path):     # a released session's folder, queued after its files
                shutil.rmtree(path, ignore_errors=True)
                if loop is not None and os.path.isdir(path):
                    if os.path.dirname(path) == self.root:
                        # If this process exits before the retry, _scan_sessions must still find it.
                        try:
                            open(os.path.join(path, SESSION_MARKER), "ab").close()
                        except OSError:
                            pass
                    loop.call_soon_threadsafe(loop.call_later, BLOCK_DELETE_RETRY_S,
                                              self._retry_session_folder, path)
            else:
                self._remove(path)
        return work

    def flush_pack_deletes(self, budget_s=5.0):
        """A clean exit: the queued deletes of packed photo copies in the game's terrain texture cache done now (the
        paced queue dies with the process; the photos and the rest wait for the next start's session clean-up, which
        finds them, where a pack whose photo had gone was found by nothing). Returns how many went."""
        pdir = os.path.normcase(os.path.normpath(terraincache.cache_dir(self.user_dir)))
        t0, n = time.monotonic(), 0
        for path, ck in list(self.delete_queue):
            if time.monotonic() - t0 > budget_s:
                break
            if ck is None and os.path.normcase(os.path.dirname(os.path.normpath(path))) == pdir:
                if os.path.exists(path) and self._remove(path):
                    n += 1
        if n:
            log.info("exit: %d queued terrain pack deletes done", n)
        return n

    def _retry_session_folder(self, path):
        # Its individual files and the final rmtree both ran, but an open Windows handle kept a
        # file in this released session. Retry the remaining folder through the paced queue.
        if os.path.basename(path) not in self.claimed_sessions():
            self.queue_delete([path])

    def _delete_one(self):
        work = self._delete_pick()
        if work is not None:
            work()

    def geo_held(self, kind, k):
        """Does some connection's tracker of kind (GEO_TRACKERS) have geotile k (gx, gy) sent or building?"""
        attr = GEO_TRACKERS.get(kind)
        for c in list(self.connections):
            t = getattr(c, attr, None) if attr else None
            if t is not None and getattr(t, "geo", False) and (k in t.sent or k in t.building
                    or (kind == "roads" and k in getattr(t, "info", ()))):
                return True
        return False

    def geo_files_many(self, wanted):
        """geo_files of several (kind, key) at once: the session folder listed once. [files] in their order."""
        try:
            names = os.listdir(self.out_dir)
        except OSError:
            return [[] for _ in wanted]
        return [self.geo_files(kind, key, names) for kind, key in wanted]

    def geo_files(self, kind, key, names=None):
        """The session files of geotile key (geotiles.key) of kind: a road geotile's content (rg_), every anchor's skin
        (rs_) and exact variants (rx_); a far geotile's json, shape and pieces (blockworker.FAR_GEO prefixes)."""
        if kind == "roads":
            pat = re.compile(rf"(rg_{re.escape(key)}([._].*)?|r[sx]_\d+_{re.escape(key)}([._].*)?)")
            stems = ("rg_", "rs_", "rx_")
        else:
            pre = blockworker.FAR_GEO.get(kind)
            if pre is None:
                return []
            pat = re.compile(rf"{pre}_{re.escape(key)}([._].*)?")
            stems = (f"{pre}_",)
        # (one listing, filtered by the key first: glob listed the session folder once per stem in Python, ~52 ms a
        # call over 16k files, 89 s of the event loop in a 10 min first visit, 2026-11-04; this ~10 ms, off the loop)
        if names is None:
            try:
                names = os.listdir(self.out_dir)
            except OSError:
                return []
        return sorted(os.path.join(self.out_dir, n) for n in names
                      if key in n and n.startswith(stems) and pat.fullmatch(n))

    def geo_dropped(self, kind, k, key, grace=None):
        """A connection dropped geotile k (gx, gy; key its geotiles.key) of kind: its session files are deleted after
        GEO_FILES_GRACE_S unless some connection has it (sent or building) by then or when each file's turn comes
        (geo_held: one built again writes the same names). Event loop (the trackers' on_pose)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        def run():
            if self.geo_held(kind, k):
                return
            # (the tiles whose grace ran out together share one listing of the session folder, on a thread of its
            # own: 32 road tiles expiring at once listed ~27k entries 32 times; GitHub #758 measured the old
            # per-tile globs on the event loop at 8.5 s for 32 tiles)
            batch = self.__dict__.setdefault("geo_expired", [])
            batch.append((kind, k, key))
            if len(batch) > 1:
                return
            loop.call_later(GEO_LIST_BATCH_S, flush)

        def flush():
            items, self.geo_expired = self.geo_expired, []
            items = [it for it in items if not self.geo_held(it[0], it[1])]
            if not items:
                return
            if self.geo_list_pool is None:
                self.geo_list_pool = ThreadPoolExecutor(1, thread_name_prefix="geo-files")

            def listed(fut):
                try:
                    found = fut.result()
                except Exception as e:
                    log.debug("geotile files: %s", e)
                    return
                for (kd, kk, _key), files in zip(items, found):
                    if files and not self.geo_held(kd, kk):
                        self.queue_delete(files, (lambda kd=kd, kk=kk: self.geo_held(kd, kk)))
            loop.run_in_executor(self.geo_list_pool, self.geo_files_many, [(kd, ky) for kd, _kk, ky in items]
                                 ).add_done_callback(listed)
        loop.call_later(GEO_FILES_GRACE_S if grace is None else grace, run)

    def queue_delete(self, paths, ck=None):
        """Delete files gradually (one at a time, delete_gap() apart) so the game's file watcher
        never sees a burst. ck: the far tile (anchorId, key) the files belong to, if it may be
        built again meanwhile (LRU eviction): then they are left alone. Needs a running event
        loop; falls back to deleting at once."""
        self.delete_queue.extend((p, ck) for p in paths)
        if self._deleting:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            while self.delete_queue:
                self._delete_one()
            return
        self._deleting = True
        due = [loop.time() + self.delete_gap()]
        if getattr(self, "_delete_pool", None) is None:
            # (one thread: the deletes stay in order and paced, off the event loop)
            self._delete_pool = ThreadPoolExecutor(1, thread_name_prefix="delete")

        def step():
            work = self._delete_pick(loop) if self.delete_queue else None
            if work is None:
                after()
                return
            try:
                fut = farowner.dispatch(loop, self._delete_pool, work)
            except Exception:               # (refused, so never run by the pool: at exit; the one run is this one)
                work()
                after()
                return
            fut.add_done_callback(lambda _f: after())

        def after():
            if self.delete_queue:
                # a gap after the last one was due, not after it ran: Windows' loop wakes up to ~16 ms late at every
                # timer (a 25 ms gap took 33, 40 files/s became 30); behind by more than a gap (a stall): afresh,
                # no burst to catch up
                now = loop.time()
                due[0] += self.delete_gap()
                if due[0] < now:
                    due[0] = now + self.delete_gap()
                loop.call_later(due[0] - now, step)
            else:
                self._deleting = False
        loop.call_later(due[0] - loop.time(), step)

    # --- heightmaps ------------------------------------------------------
    def hm_stem(self, key):
        aid, cx, cy = key
        return f"hm_{aid}_{int(cx)}_{int(cy)}"

    def block_names(self, key):
        """Allocate one revision before the build starts. Its masks use the PNG stem too."""
        stem = f"{self.hm_stem(key)}_{next(self.ter_serial)}"
        return stem + ".png", stem + ".ter"

    @contextlib.contextmanager
    def writing_block(self, key):
        names = self.block_names(key)
        try:
            yield names
        except Exception:
            # A worker can fail after it published the height PNG or some masks. It has now
            # stopped writing, and this private revision was never handed to the cache or game.
            masks = surfacemod.mask_names(os.path.splitext(names[0])[0])
            self.remove_revision_files(os.path.join(self.out_dir, n) for n in (*names, *masks))
            raise

    def build_veg_tile(self, aid, tx, ty, flat=False):
        """vegetation.py: one vegetation tile of anchor aid written to the session folder: (vfs path, n) or
        None; flat: as one flat array (a mod that reads it, hello.vegFlat). Worker threads (builds the map cells it
        lacks, ~3.5 s each the first time)."""
        anchor = self.anchors.get(aid)
        if anchor is None or self.veg is None:
            return None
        zoom = anchor.zooms[0]
        g = self.grader_for(anchor)

        def raw(la, lo):
            return self.ground(anchor.frame, la, lo, self.dem.sample(la, lo, zoom), g)

        def elev(la, lo):
            z = raw(la, lo)
            # graded under the roads as the block is: a rock beside a track cut into a slope floated 1.9 m over the cut
            # (Stelvio pass, the user's report 2026-10-17)
            return g.apply(la, lo, z, gradingmod.ROAD_LIFT) if g is not None else z
        rows = vegetationmod.tile_items(anchor.frame, tx, ty, self.veg, lambda k: True, elev, self.sea, as_json=True,
                                        raw=raw if g is not None else None)
        if rows is None:
            return None
        return vegetationmod.write_tile(self.out_dir, self.vfs_dir, aid, tx, ty, rows, flat=flat)

    global_far = True       # --global-far: far levels >= 3 as global tiles (geotiles phase 3b; the mod must place them)
    geo_tiles = True        # --geo-tiles: content in the global tiles' frames, kept by the mod across rebases (geotiles.py)

    @firstgroundmod.held(firstgroundmod.NEAR, lambda self, gx, gy, flat=False, aid=None: aid)
    def build_veg_geo(self, gx, gy, flat=False, aid=None):
        """vegetation.geo_tile_items: geotile (gx, gy)'s trees, bushes and rocks in its own frame, written to the
        session folder: (vfs path, n, frame (lat, lon), pivot) or None. No anchor in it: the ground is the graded one
        (the plans are the planning regions', whatever the anchor) at the active anchor's DEM zoom."""
        if self.veg is None:
            return None
        urgencymod.wait_turn()          # (a block the game waits for first: urgency.py)
        import geotiles
        if aid is not None and getattr(getattr(self, "road_pool", None), "submit_soon_lazy", None) is not None:
            # (the classed road processes: the captured anchor looked up once; pruned meanwhile, nothing: never under
            # the newest's tag, which a prune between two reads would give, tq435 H2)
            anchor = self.anchors.get(aid)
        else:
            anchor = self.anchors.get(aid) or (self.anchors[max(self.anchors)] if self.anchors else None)
        if anchor is None:
            return None
        zoom = anchor.zooms[0]
        if self.road_pool is not None and self.mapdata is not None:
            # (in a road tile process: here they took the server's one interpreter from the far textures and plans)
            t0, waited = time.perf_counter(), []
            fut, i = self._veg_geo_job(anchor, zoom, gx, gy, flat)
            try:
                got = poolsmod.result_running(fut, None, waited)
            except concurrent.futures.CancelledError:
                return None             # (a teleport dropped its batch queued, smallorder.py: asked for again if wanted)
            n = len(got)
            got = got[i]
            if time.perf_counter() - t0 > ROAD_GEO_SLOW_S:
                log.info("trees geotile %d_%d in %.1f s (queue %.1f, %d in its job)", gx, gy,
                         time.perf_counter() - t0, waited[0] if waited else 0.0, n)
            if isinstance(got, Exception):
                raise got
            return got
        g = self.grader_for(anchor)

        def raw(la, lo):
            return self.ground(None, la, lo, self.dem.sample(la, lo, zoom), g)

        def elev(la, lo):
            z = raw(la, lo)
            return g.apply(la, lo, z, gradingmod.ROAD_LIFT) if g is not None else z
        got = vegetationmod.geo_tile_items(gx, gy, self.veg, lambda k: True, elev, self.sea, as_json=True,
                                           raw=raw if g is not None else None)
        if got is None:
            return None
        rows, pivot = got
        frame = geotiles.centre(gx, gy)
        path, n = vegetationmod.write_tile(self.out_dir, self.vfs_dir, None, gx, gy, rows, flat=flat,
                                           geo={"key": geotiles.key(gx, gy), "frame": frame, "pivot": pivot})
        return path, n, frame, pivot

    def _veg_geo_job(self, anchor, zoom, gx, gy, flat):
        """(future, index): the road processes' job (blockworker.veg_geo_many) that builds geotile (gx, gy), its result
        the index'th of the job's list. The tiles asked for while a job waits for its turn join it (VEG_GEO_BATCH at
        most): one at a time, after the road tiles (RespawningPool.submit_low), each waited out the whole queue of
        road tiles for its ~10 ms of work, and the trees fell behind the car (533 tree tiles pending, 22 s each,
        2026-11-08)."""
        submit = getattr(self.road_pool, "submit_low_lazy", None)
        soon = getattr(self.road_pool, "submit_soon_lazy", None)
        if soon is not None:                # (the small tier's road processes: the trees' bounded lane, smallorder.py)
            submit = functools.partial(soon, tag=anchor.id)
        st = Server.stale_of(self, anchor)      # (an older version's trees with its ground, where there are)
        vfn = revisitmod.StaleJob(blockworker.veg_geo_many, st) if st else blockworker.veg_geo_many
        if submit is None:                  # (a plain executor: one tile a job)
            return self.road_pool.submit(vfn, anchor.id, anchor.lat, anchor.lon, zoom,
                                         [(gx, gy)], self.out_dir, self.vfs_dir, flat), 0
        key = (anchor.id, zoom, bool(flat), bool(st))
        with self._veg_job_lock:
            job = self._veg_jobs.get(key)
            if job is None or len(job[1]) >= VEG_GEO_BATCH or job[0].done():
                tiles = []

                def make_args(key=key, tiles=tiles, a=anchor):
                    with self._veg_job_lock:            # (no more joins: the job is on its way)
                        if self._veg_jobs.get(key, (None, None))[1] is tiles:
                            del self._veg_jobs[key]
                        return (a.id, a.lat, a.lon, zoom, list(tiles), self.out_dir, self.vfs_dir, flat), {}
                job = (submit(vfn, make_args), tiles)
                if job[0].cancelled():      # (a late submit for an anchor a teleport left, smallorder: no joins)
                    return job[0], 0
                self._veg_jobs[key] = job
            job[1].append((gx, gy))
            return job[0], len(job[1]) - 1

    def forget_left_veg_jobs(self, aid):
        """A teleport left anchor aid (Connection.abandon_old, the classed road processes): its trees batches dropped
        while queued (cancelled) leave _veg_jobs (they never reached make_args, which removes a batch's record)."""
        jobs = getattr(self, "_veg_jobs", None)
        if not jobs:
            return
        with self._veg_job_lock:
            for key in [k for k, job in jobs.items() if k[0] == aid and job[0].cancelled()]:
                del jobs[key]

    def place_names(self):
        """The status bar's town / state / country lookup (placenames.PlaceNames), made at its first use: it shares the
        map data's Overture reader (footers and row groups read once) when there is one."""
        with self._place_names_lock:
            pn = getattr(self, "_place_names", None)
            if pn is None:
                md = getattr(self, "mapdata", None)
                pn = self._place_names = placenamesmod.PlaceNames(
                    md.cache_dir if md is not None else self.cache_dir, self.net,
                    reader=md.overture if md is not None else None)
            return pn

    def build_turbines_geo(self, gx, gy):
        """Mapped wind turbines through the existing geotile tracker, without building distant roads.

        Empty cells do no DEM work. Populated cells sample their exact mapped points in one batch, with the
        existing airport/sea ground rules; nearby road-owned records provide the graded installation height.
        The tracker limits simultaneous batches, and this session memo keeps delivered heights stable.
        """
        import geotiles
        import windturbines
        memo = self.__dict__.setdefault("_turbines_geo_done", {})
        key = geotiles.key(gx, gy, TURBINE_Z)
        filename = "turbines_" + key + ".json"
        path = os.path.join(self.out_dir, filename)
        cached = memo.get(key)
        if cached is not None and os.path.exists(path):
            return cached
        clat, clon, south, west, north, east = geotiles.info(gx, gy, TURBINE_Z)
        frame = geotiles.frame(gx, gy, TURBINE_Z)
        # (the drawn ones only: rows_for_features leaves a small one out, and a count short of the features below was
        # taken for missing heights, so a tile holding one was never kept and asked again each time)
        features = tuple(windturbines.keep(
            [f for f in windturbines.near(south, west, north, east)
             if geotiles.tile_of(f.lat, f.lon, TURBINE_Z) == (gx, gy)],
            windturbines.worldcover_built_fn(getattr(self, "mapdata", None))
            if getattr(self, "mapdata", None) is not None else None))
        rows = []
        if features:
            zoom = demmod.zoom_for(clat, 1.25, demmod.FINE_ZOOM)

            def elev(la, lo):
                return self.ground(frame, la, lo, self.dem.sample(la, lo, zoom))
            rows = windturbines.rows_for_features(frame, features, elev, collide=False)
            if len(rows) != len(features):     # unavailable heights retry; never memoize a partial farm
                return None
        pivot = float(np.mean([r["z"] for r in rows])) if rows else 0.0
        data = {"key": key, "sid": self.sid, "frame": [clat, clon], "pivot": pivot, "turbines": rows}
        tmp = staging.tmp_for(path)
        with open(tmp, "w", encoding="utf-8") as target:
            json.dump(data, target, separators=(",", ":"))
        staging.replace(tmp, path)
        result = (f"{self.vfs_dir}/{filename}", len(rows), (clat, clon), pivot)
        if len(memo) >= 4096:
            memo.clear()
        memo[key] = result
        return result

    def build_plants_geo(self, gx, gy):
        """The power plants of geotile (gx, gy) at PLANT_Z (powerplants.geotile_rows: plume sources, stand-ins for the
        mapped towers, the generic kit of a plant nothing of which is mapped), their ground from the DEM at a coarse
        zoom (a plant's point and its mapped structures'; the kit's pieces reach 60 m under it). An empty tile does no
        DEM work."""
        import geotiles
        import powerplants
        memo = self.__dict__.setdefault("_plants_geo_done", {})
        key = geotiles.key(gx, gy, PLANT_Z)
        filename = "plants_" + key + ".json"
        path = os.path.join(self.out_dir, filename)
        cached = memo.get(key)
        if cached is not None and os.path.exists(path):
            return cached
        clat, clon, south, west, north, east = geotiles.info(gx, gy, PLANT_Z)
        frame = geotiles.frame(gx, gy, PLANT_Z)
        plants = powerplants.stream_plants(south, west, north, east,
                                           owns=lambda la, lo: geotiles.tile_of(la, lo, PLANT_Z) == (gx, gy))
        rows = []
        if plants:
            zoom = demmod.zoom_for(clat, 30.0, demmod.FINE_ZOOM)

            def elev(la, lo):
                return self.ground(frame, la, lo, self.dem.sample(la, lo, zoom))
            rows = powerplants.geotile_rows(frame, plants, elev)
            if rows is None:                    # (heights not there yet: asked again, never kept partial)
                return None
        pivot = float(np.mean([r["z"] for r in rows])) if rows else 0.0
        data = {"key": key, "sid": self.sid, "frame": [clat, clon], "pivot": pivot, "plants": rows}
        tmp = staging.tmp_for(path)
        with open(tmp, "w", encoding="utf-8") as target:
            json.dump(data, target, separators=(",", ":"))
        staging.replace(tmp, path)
        result = (f"{self.vfs_dir}/{filename}", len(rows), (clat, clon), pivot)
        if len(memo) >= 4096:
            memo.clear()
        memo[key] = result
        return result

    def country_at(self, lat, lon):
        """The ISO country code at (lat, lon) (its border's, else its nearest airport's: navgraph.country_at), or None."""
        try:
            return navgraphmod.country_at(self.airports_db, float(lat), float(lon), _borders(self))
        except (TypeError, ValueError):
            return None

    def left_hand(self, anchor):
        """Whether traffic drives on the left at the anchor (its country's road rules, navgraph.road_rules)."""
        lh = getattr(anchor, "_left_hand", None)
        if lh is None:
            lh = navgraphmod.road_rules(navgraphmod.country_at(self.airports_db, anchor.lat, anchor.lon, _borders(self)))["rightHandDrive"]
            anchor._left_hand = lh
        return lh

    def buried(self, anchor):
        """The share of low-voltage lines underground in the anchor's country (furniture.buried_share: fewer utility
        poles)."""
        v = getattr(anchor, "_buried", None)
        if v is None:
            v = furnituremod.buried_share(navgraphmod.country_at(self.airports_db, anchor.lat, anchor.lon, _borders(self)))
            anchor._buried = v
        return v

    def country(self, anchor):
        """The anchor's country (ISO alpha-2, its border's, else its nearest airport's: navgraph.country_at), or None: the road
        markings' style (markings.style)."""
        v = getattr(anchor, "_country", "")
        if v == "":
            v = navgraphmod.country_at(self.airports_db, anchor.lat, anchor.lon, _borders(self))
            anchor._country = v
        return v

    def lamp_region(self, anchor):
        """The anchor's street lamp rules (furniture.lamp_region: their spacing)."""
        v = getattr(anchor, "_lamp_region", "")
        if v == "":
            v = furnituremod.lamp_region(navgraphmod.country_at(self.airports_db, anchor.lat, anchor.lon, _borders(self)),
                                         navgraphmod.region_at(self.airports_db, anchor.lat, anchor.lon, _borders(self)))
            anchor._lamp_region = v
        return v

    def pole_profile(self, anchor=None):
        """Mode/data token only; roads resolve country at each pole, not at the anchor."""
        import poleprofiles
        return poleprofiles.geographic_profile(getattr(self, "regional_poles", "off"))

    def mph(self, anchor):
        """Whether speed limits are posted in mph at the anchor (its country, navgraph.road_rules)."""
        v = getattr(anchor, "_mph", None)
        if v is None:
            v = navgraphmod.road_rules(navgraphmod.country_at(self.airports_db, anchor.lat, anchor.lon, _borders(self)))["mph"]
            anchor._mph = v
        return v

    def build_navgraph(self, aid, x, y, serial):
        """navgraph.py: the AI road graph around (x, y) of anchor aid, written to the session folder (the
        anchor's earlier graphs deleted): (vfs path, nodes, edges) or None. Worker threads."""
        anchor = self.anchors.get(aid)
        if anchor is None or self.mapdata is None:
            return None
        if self.road_pool is not None:      # in a road process, with its bridges (blockworker.navgraph)
            t0 = time.perf_counter()
            cla, clo, _ = anchor.frame.enu_to_geodetic(x, y, 0.0)
            rules = navgraphmod.road_rules(navgraphmod.country_at(self.airports_db, float(cla), float(clo), _borders(self)))
            rules["de_junctions"] = designsmod.enabled(self.dej_on)
            path, n_nodes, n_edges = self.road_pool.submit(
                blockworker.navgraph, aid, anchor.lat, anchor.lon, anchor.zooms[0], x, y, self.out_dir,
                self.vfs_dir, serial, self.left_hand(anchor), self.mph(anchor), rules).result()
            log.debug("navgraph %d of anchor %d: %d nodes in %.2f s (queue + build)", serial, aid, n_nodes,
                     time.perf_counter() - t0)
            keep = os.path.join(self.out_dir, os.path.basename(path))
            for old in glob.glob(os.path.join(self.out_dir, f"navgraph_{aid}_*.json")):    # one file at a time
                if old != keep:
                    try:
                        os.remove(old)
                    except OSError:
                        pass
            return path, n_nodes, n_edges
        t0 = time.perf_counter()
        w = navgraphmod.WINDOW_M + 200.0
        la, lo, _ = anchor.frame.enu_to_geodetic(np.array([x - w, x + w]), np.array([y - w, y + w]), 0.0)
        keys = mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max()))
        feats = [cd.layers.get("roads") for cd in mapcells.load_cells(self.mapdata, keys, ("roads",))]
        zoom = anchor.zooms[0]
        urban = self.surface.urban if self.surface is not None else None
        g = self.grader_for(anchor)

        def elev(la_, lo_):         # the physics ground, lifted under roads (as the road tiles')
            z = self.ground(anchor.frame, la_, lo_, self.dem.sample(la_, lo_, zoom), g)
            return g.apply(la_, lo_, z, gradingmod.ROAD_LIFT) if g is not None else z
        decks = {}
        try:            # the bridges' deck heights (the road tiles' BridgeProfiles, one per anchor)
            with self.grader_lock:
                if anchor.bridges is None:
                    anchor.bridges = self.chain_view(anchor, "bridges", elev)
            for fid, _spec, xy, z, _lon in anchor.bridges.parts(feats, (x - w, y - w, x + w, y + w)):
                decks.setdefault(fid, []).append((np.asarray(xy, np.float64)[:, :2], np.asarray(z, np.float64),
                                                  anchor.bridges.depth_of(fid)))
        except Exception as e:          # no decks: the graph follows the ground under bridges
            log.debug("navgraph decks: %s: %s", type(e).__name__, e)
        # (Germany's mapped nodes too: its junction signs on, the graph's window in Germany)
        de_nodes = designsmod.reads_here(designsmod.enabled(self.dej_on), anchor.frame, (x - w, y - w, x + w, y + w))
        nodes = secrossings.read(self.mapdata, anchor.frame, keys) \
            if secrossings.wanted(self.country(anchor), de_nodes) else None
        # (and the cells' road_routes for the German junctions' ref ranks, as blockworker.navgraph reads them)
        de_routes = blockworker._de_routes(self.mapdata, keys) if de_nodes else ()
        tun, open_tun = {}, {}
        try:
            with self.grader_lock:
                if anchor.tunnels is None:
                    anchor.tunnels = self.chain_view(anchor, "tunnels", elev, g)
            tun, open_tun = navgraphmod.tunnel_floors(anchor.tunnels, feats, (x - w, y - w, x + w, y + w))
        except Exception as e:
            log.debug("navgraph tunnels: %s: %s", type(e).__name__, e)
        graph = navgraphmod.build(anchor.frame, feats, elev, (x, y), urban, decks=decks, tunnels=tun, open_tunnels=open_tun,
                                  widths=self.road_widths,
                                  left_hand=self.left_hand(anchor), mph=self.mph(anchor),
                                  signals=furnituremod.signals_for(self.mapdata, anchor.frame, keys),
                                  country=self.country(anchor), priority=None if nodes is None else nodes["priority"],
                                  de_on=designsmod.enabled(self.dej_on), de_routes=de_routes)
        cla, clo, _ = anchor.frame.enu_to_geodetic(x, y, 0.0)
        graph["rules"] = navgraphmod.road_rules(navgraphmod.country_at(self.airports_db, float(cla), float(clo), _borders(self)))
        graph["rules"]["de_junctions"] = designsmod.enabled(self.dej_on)
        for old in glob.glob(os.path.join(self.out_dir, f"navgraph_{aid}_*.json")):    # one file at a time
            try:
                os.remove(old)
            except OSError:
                pass
        path = navgraphmod.write(self.out_dir, self.vfs_dir, aid, serial, graph)
        log.debug("navgraph %d of anchor %d: %d nodes in %.2f s", serial, aid, len(graph["nodes"]),
                 time.perf_counter() - t0)
        return path, len(graph["nodes"]), len(graph["edges"])

    boost_on = False
    boost_cpus = server_cpus = None

    boost_full = False

    def load_boost(self, on, why="", full_only=False, half_only=False):
        """The loading boost (cpupin.boosted): the server's processes also on half of the game's cores while the
        player waits after a teleport, back on their own when it moves or the far field is done. With the settings
        page's teleportPriority (cpupin.full_split): the server on every core and the game on two, until the far field
        and the roads round the car are done (moving does not end it); full_only: that alone (joining the world)."""
        if on and not self.boost_on:
            full = cpupin.full_split(self.server_cpus, getattr(self, "game_cpus", None)) \
                if not half_only and cpupin.player_settings(self.user_dir).get("teleport_full") else None
            if full:
                try:
                    n = cpupin.pin_tree(full[0])
                    # (the game left on its own cores unless BNGE_FULL_PIN_GAME=on: its threads squeezed onto two and
                    # spread back at the end, three of six cold teleports froze the game for good in its
                    # TextureCooker within a second of the spread, a texture import under way; 2026-11-11)
                    g = cpupin.pin_game(full[1]) if FULL_PIN_GAME else 0
                except OSError as e:
                    log.warning("full priority loading: %s", e)
                else:
                    self.boost_on = self.boost_full = True
                    log.info("full priority loading on (%s): %d server threads on CPUs %s, the game's %d on %s", why, n,
                             ",".join(map(str, sorted(full[0]))), g, ",".join(map(str, sorted(full[1]))))
                    return
            if full_only:
                return                  # (the half boost only after a teleport)
        if not on and self.boost_full:
            try:
                cpupin.pin_tree(self.server_cpus)
                if FULL_PIN_GAME:
                    cpupin.pin_game(getattr(self, "game_cpus", None))
            except OSError as e:
                log.warning("full priority loading: %s", e)
            self.boost_on = self.boost_full = False
            log.info("full priority loading off (%s)", why)
            return
        if on and not self.boost_cpus:
            log.debug("load boost (%s): no cores to lend (--pin / --load-boost off, or too few cores)", why)
        on = bool(on) and bool(self.boost_cpus)
        if on == self.boost_on:
            return
        if getattr(self, "split_on", False):
            self.boost_on = on          # (an edge hold's split in force: its end pins by this, split_boost)
            log.info("load boost %s (%s) after the edge hold", "on" if on else "off", why)
            return
        cpus = ((getattr(self, "catchup_cpus", None) or self.boost_cpus) if half_only else self.boost_cpus) if on \
            else self.server_cpus
        if not cpus:
            return
        try:
            n = cpupin.pin_tree(cpus)
        except OSError as e:
            log.warning("load boost: %s", e)
            return
        self.boost_on = on
        log.info("load boost %s (%s): %d threads on CPUs %s", "on" if on else "off", why, n,
                 ",".join(map(str, sorted(cpus))))

    def split_boost(self, on, why):
        """The full priority split (cpupin.full_split: the server on every CPU, the game on its first cores) on, or off
        back to the boost in force before (Server.load_boost's state is left as it was). True when on. Not over full
        priority loading (boost_full: that is the same split already)."""
        if on:
            if self.boost_full or getattr(self, "split_on", False):
                return False
            full = cpupin.full_split(self.server_cpus, getattr(self, "game_cpus", None))
            if not full:
                return False
            try:
                n = cpupin.pin_tree(full[0])
                g = cpupin.pin_game(full[1]) if FULL_PIN_GAME else 0      # (load_boost's FULL_PIN_GAME)
            except OSError as e:
                log.warning("%s boost: %s", why, e)
                return False
            self.split_on = True
            log.info("%s: every core (%d server threads on CPUs %s, the game's %d on %s)", why, n,
                     ",".join(map(str, sorted(full[0]))), g, ",".join(map(str, sorted(full[1]))))
            return True
        if not getattr(self, "split_on", False):
            return False
        self.split_on = False
        if self.boost_full:
            return False                # (full priority loading came meanwhile: its split stays)
        try:
            cpupin.pin_tree(self.boost_cpus if self.boost_on and self.boost_cpus else self.server_cpus)
            if FULL_PIN_GAME:
                cpupin.pin_game(getattr(self, "game_cpus", None))
        except OSError as e:
            log.warning("%s: %s", why, e)
        log.info("%s: the cores back as before", why)
        return False

    def build_far_bld_tile(self, aid, tx, ty):
        """buildings.far_tile: a far (render-only) building tile of anchor aid, or None. Worker threads."""
        anchor = self.anchors.get(aid)
        if anchor is None or self.mapdata is None or not self.buildings:
            return None
        zoom = anchor.zooms[0]
        if self.far_bld_pool is not None:
            t0 = time.perf_counter()
            fut = self.far_bld_pool.submit(blockworker.far_buildings_tile, aid, anchor.lat, anchor.lon, zoom, tx, ty,
                                           self.out_dir, self.vfs_dir, self.lamp_region(anchor), self.left_hand(anchor))
            res = fut.result()
            log.debug("far buildings tile %d_%d: %.2f s (queue + build)", tx, ty, time.perf_counter() - t0)
            return res
        return buildingsmod.far_tile(anchor.frame, tx, ty, self.mapdata,
                                     lambda la, lo: self.ground(anchor.frame, la, lo, self.dem.sample(la, lo, zoom)),
                                     self.out_dir, self.vfs_dir, aid, self.lamp_region(anchor),
                                     urban_fn=self.surface.urban if getattr(self.surface, "urban", None) else None,
                                     widths=self.road_widths, left_hand=self.left_hand(anchor))

    def build_signs_tile(self, aid, tx, ty):
        """signstream.build_tile: the highway signs of road tile (tx, ty) of anchor aid (its roads are with the mod
        already), or None. Worker threads (signstream.Tracker)."""
        anchor = self.anchors.get(aid)
        source = getattr(self.mapdata, "highway_signs", None)
        if anchor is None or source is None:
            return None
        source.version()            # (the sign data's build, learnt here off the event loop: Connection.on_pose)
        source.fetch_routes(anchor.frame, tx, ty)       # (a US tile: the weekly route memberships, once a run)
        if Server.is_abandoned(self, aid):      # (through the class: the tests' stand-in servers)
            return None
        if self.sign_pool is not None:
            try:
                return Server._signs_in_pool(self, aid, anchor, tx, ty)
            except poolsmod.Abandoned:
                return None                     # (a teleport left its anchor)
        return Server._signs_here(self, aid, anchor, tx, ty)

    def _signs_in_pool(self, aid, anchor, tx, ty):
        """build_signs_tile in the sign process (pools.Abandoned when a teleport leaves aid while it is queued)."""
        st = Server.stale_of(self, anchor)      # (an older version's signs with its roads, where there are)
        return poolsmod.result_running(self.sign_pool.submit(
            revisitmod.StaleJob(blockworker.signs_tile, st) if st else blockworker.signs_tile,
            aid, anchor.lat, anchor.lon, anchor.zooms[0], tx, ty, self.out_dir,
            self.vfs_dir, self.left_hand(anchor), self.mph(anchor), self.country(anchor), dirsignsmod.enabled(self),
            roadsignsmod.enabled(self), designsmod.enabled(self.dej_on), Server.towns_enabled(self)),
            ROAD_TILE_TIMEOUT_S, abandon=lambda: Server.is_abandoned(self, aid))

    def _signs_here(self, aid, anchor, tx, ty):
        """build_signs_tile in this process (no sign process)."""
        g = self.grader_for(anchor)
        zoom = anchor.zooms[0]

        def elev(la, lo):
            z = self.ground(anchor.frame, la, lo, self.dem.sample(la, lo, zoom), g)
            return g.apply(la, lo, z, gradingmod.ROAD_LIFT) if g is not None else z
        urban = self.surface.urban if self.surface is not None and hasattr(self.surface, "urban") else None
        towns = None
        if Server.towns_enabled(self) and self.mapdata is not None and self.surface is not None:
            if getattr(self, "towns", None) is None:
                self.towns = townentrymod.Towns(self.mapdata, self.surface)
            towns = self.towns.town_state(anchor.frame, roadsmod.cells_of_tile(anchor.frame, tx, ty,
                                                                               blockworker.TOWNS_MARGIN_M))
        return signstream.build_tile(self.mapdata, anchor.frame, aid, tx, ty, elev, self.out_dir, self.vfs_dir,
                                     urban, self.road_widths, self.left_hand(anchor), self.mph(anchor),
                                     self.country(anchor), dirsignsmod.enabled(self), roadsignsmod.enabled(self),
                                     designsmod.enabled(self.dej_on), towns)

    def build_sky_tile(self, aid, ux, uy):
        """buildings.skyline_tile: a skyline (render-only) tile of anchor aid, or None (its cells not at hand: asked
        again later). Worker threads."""
        anchor = self.anchors.get(aid)
        if anchor is None or self.mapdata is None or not self.buildings:
            return None
        zoom = anchor.zooms[0]
        if self.far_bld_pool is not None:
            return self.far_bld_pool.submit(blockworker.skyline_tile, aid, anchor.lat, anchor.lon, zoom, ux, uy,
                                            self.out_dir, self.vfs_dir, self.lamp_region(anchor)).result()
        return buildingsmod.skyline_tile(anchor.frame, ux, uy, self.mapdata,
                                         lambda la, lo: self.ground(anchor.frame, la, lo, self.dem.sample(la, lo, zoom)),
                                         self.out_dir, self.vfs_dir, aid, self.lamp_region(anchor))

    def build_far_bridge_tile(self, aid, tx, ty):
        """buildings.far_bridge_tile: a far bridge (render-only) tile of anchor aid, or None (its road cells not at
        hand, or no worker processes: none then). Worker threads."""
        anchor = self.anchors.get(aid)
        if anchor is None or self.mapdata is None or self.far_bld_pool is None:
            return None
        return self.far_bld_pool.submit(blockworker.far_bridge_tile, aid, anchor.lat, anchor.lon, anchor.zooms[0],
                                        tx, ty, self.out_dir, self.vfs_dir).result()

    def build_terrain_patch(self, aid, key, box):
        """terrainpatch.py: the collision patch of the ground under a collision island off the terrain block (the
        mod's terrainpatch.lua), written to the session folder in pieces. ([(vfs path, (cx, cy))], triangles) or None
        if the anchor is gone. Worker threads."""
        anchor = self.anchors.get(aid)
        if anchor is None:
            return None
        box = terrainpatchmod.snap_box(*box)
        path = os.path.join(self.out_dir, f"patch_{aid}")      # (+ _<cell>.cdae a piece: shared by patches)
        if self.road_pool is not None:
            parts, n = self.road_pool.submit(blockworker.terrain_patch, aid, anchor.lat, anchor.lon,
                                             anchor.zooms[0], box, path).result()
        else:
            zoom, g = anchor.zooms[0], self.grader_for(anchor)

            def elev(la, lo):
                z = self.ground(anchor.frame, la, lo, self.dem.sample(la, lo, zoom), g)
                return g.apply(la, lo, z, gradingmod.ROAD_LIFT) if g is not None else z
            parts, n = terrainpatchmod.build(anchor.frame, elev, box, path)
        return [(f"{self.vfs_dir}/{os.path.basename(p)}", c) for p, c in parts], n

    WARM_ORDER = {"roads": 0, "infrastructure": 1, "town_areas": 1, "buildings": 2, "building_parts": 3, "water": 4}
    WARM_PLACE_LAYERS = ("roads", "infrastructure")

    def warm_place(self, anchor, x, y, radius=None, kind="demand"):
        """The roads and bridges (WARM_PLACE_LAYERS) of the road tiles the mod will want around (x, y) (roads.SEND_M,
        or radius), fetched at once, nearest first: the first block's grading and the road tiles wait for them, and on a
        fresh place they came one after another as each part of the work asked (GitHub #241). kind: the fetches'
        priority (netfetch; a hover's preload: "prefetch"). Returns how many were queued."""
        if self.mapdata is None:
            return 0
        water = 1 + seacarvemod.LINE_CELLS if self.sea is not None else 0
        needs = set()
        for tx, ty in roadsmod.tiles_near(x, y, roadsmod.SEND_M if radius is None else radius):
            needs.update(roadsmod.tile_needs(anchor.frame, tx, ty, self.buildings, self.road_widths is not None, water))

        def where(k):
            la, lo = k.center()
            e, n, _ = anchor.frame.geodetic_to_enu(la, lo, 0.0)
            return math.hypot(float(e) - x, float(n) - y)
        # (only what the first block's grading and the bridges wait for: each road tile asks for its own buildings and
        # water when it starts; all of it at once kept a Steam Deck's 4 cores from the road tiles themselves)
        # (and the town signs' communes of the cells under the car: the first road tile waited ~2-5 s for their
        # division areas after the block, ~40 MB of a French place's row groups that its neighbours' cells share;
        # fetched now they come beside the block's heights. The same cells the tile asks for, no more)
        towns = {(k, "town_areas") for tx, ty in roadsmod.tiles_near(x, y, 1.0)
                 for k in roadsmod.cells_of_tile(anchor.frame, tx, ty)}
        order = sorted([kl for kl in needs if kl[1] in self.WARM_PLACE_LAYERS] + sorted(towns, key=str),
                       key=lambda kl: (self.WARM_ORDER.get(kl[1], 9), where(kl[0]), str(kl[0]), kl[1]))
        n = self.mapdata.warm(order, kind)
        if kind != "demand":            # (a hover's preload: the cells alone)
            return n
        if getattr(self.sea, "prefetch_full", None) is not None:   # (the coast's sea floors: NOAA's slow requests
                                                                   # from now, not when a deck asks)
            own = {(k.x, k.y): where(k) for tx, ty in roadsmod.tiles_near(x, y, roadsmod.SEND_M)
                   for k in roadsmod.cells_of_tile(anchor.frame, tx, ty)}
            self.sea.prefetch_full(sorted(own, key=lambda k: (own[k], k)))
        import roadz        # (the measured road heights of the same cells, kept on disk for the road processes)
        if roadz.PROVIDER is not None:
            # (nearest the player first from now on: the prefetch, roadz.PREFETCH_ON; a preload's spot is no anchor)
            near = Server.late_focus(self, anchor, x, y) if hasattr(anchor, "id") else None
            roadz.PROVIDER.warm(sorted({kl[0] for kl in order if kl[1] == "roads"}, key=lambda k: (where(k), str(k))),
                                near)
        return n

    def preloader(self):
        """The server's preload.Preloader (event loop only): places the player is likely to go to, loaded ahead."""
        pl = self.__dict__.get("_preloader")
        if pl is None:
            import preload
            pl = self._preloader = preload.Preloader(
                self, sharing=sharing_machine, render_px=(QUICK_BASE_PX, BASE_PX),
                dem_zoom=lambda la: demmod.zoom_for(la, 1.25, demmod.FINE_ZOOM),
                dem_reach=self.layout.block * heightmap.SQUARE / 2 + AHEAD_MARGIN_M,
                block_m=self.layout.block * heightmap.SQUARE)
        return pl

    def roads_geo_ok(self):
        """Road tiles as geotiles (--geo-tiles on, road tiles in worker processes): content kept across rebases."""
        return bool(self.geo_tiles) and self.road_pool is not None and self.mapdata is not None

    def geo_rules(self, gx, gy, z=None):
        """(left_hand, mph, buried share, lamp region, country, DEM zoom) at geotile (gx, gy)'s centre (zoom z, the
        road geotiles' by default): its content's own place's rules (an anchor's were the anchor's), kept per tile."""
        import geotiles
        z = geotiles.Z if z is None else int(z)
        cache = self.__dict__.setdefault("_geo_rules", {})
        got = cache.get((gx, gy, z))
        if got is None:
            la, lo = geotiles.centre(gx, gy, z)
            c = navgraphmod.country_at(self.airports_db, la, lo, _borders(self))
            got = (bool(navgraphmod.road_rules(c)["rightHandDrive"]), bool(navgraphmod.road_rules(c)["mph"]),
                   furnituremod.buried_share(c),
                   furnituremod.lamp_region(c, navgraphmod.region_at(self.airports_db, la, lo, _borders(self))),
                   c, demmod.zoom_for(la, 1.25, demmod.FINE_ZOOM))
            if len(cache) > 20000:
                cache.clear()
            cache[(gx, gy, z)] = got
        return got

    def far_geo_ok(self):
        """Far buildings, the skyline and far bridges as geotiles (--geo-tiles on, their worker process): built once
        per tile, kept by the mod across rebases."""
        return bool(self.geo_tiles) and self.far_bld_pool is not None and self.mapdata is not None and self.buildings

    FAR_GEO_KEPT = 20000        # far geotiles of this session remembered (build_far_geo: sent again from the files)

    def build_far_geo(self, kind, gx, gy, owner=None):
        """blockworker.far_geo in the far buildings' process: far geotile (gx, gy) of kind ("bldfar", "bldsky",
        "brfar"), anchor-free (its own place's rules and DEM zoom); one built before in this session comes from its
        files. (vfs path, n, frame, pivot, shapes) or None (its cells not at hand yet). Worker threads
        (vegetation.Tracker geo). owner: the anchor whose pose asked for it (the small tier's classed road processes
        drop it when a teleport leaves that anchor; never in the job's arguments)."""
        if self.far_bld_pool is None or self.mapdata is None:
            return None
        import geotiles
        z = blockworker.far_geo_zoom(kind)
        memo = self.__dict__.setdefault("_far_geo_done", {})
        got = memo.get((kind, gx, gy))
        if got is not None and all(os.path.exists(os.path.join(self.out_dir, n))
                                   for n in [os.path.basename(got[0])] + list(got[4].values())):
            return got
        _lh, _mph, _buried, lamps, _country, gzoom = self.geo_rules(gx, gy, z)
        t0 = time.perf_counter()
        # (the small tier's road processes (smallorder.py): after the road tiles, dropped at a teleport; else as ever)
        far = getattr(self.far_bld_pool, "submit_far", None)
        submit = functools.partial(far, owner) if far is not None else self.far_bld_pool.submit
        try:
            got = submit(blockworker.far_geo, kind, gx, gy, gzoom, self.out_dir, self.vfs_dir, lamps).result()
        except concurrent.futures.CancelledError:
            return None                 # (a teleport dropped it queued: asked for again on a later pose if wanted)
        dt = time.perf_counter() - t0
        st = self.__dict__.setdefault("_far_geo_time", {})      # kind -> [n, s] (far_geo_summary)
        e = st.setdefault(kind, [0, 0.0])
        e[0], e[1] = e[0] + 1, e[1] + dt
        (log.info if kind == "bldpack" else log.debug)("far geotile %s %s: %.2f s (queue + build)", kind,
                                                       geotiles.key(gx, gy, z), dt)
        if got is not None:
            if len(memo) > self.FAR_GEO_KEPT:
                memo.clear()
            memo[(kind, gx, gy)] = got
        return got

    def build_traffic_geo(self, gx, gy, far=False):
        """One visual-road geotile, on the existing worker pool; session files survive anchor changes."""
        if self.far_bld_pool is None or self.mapdata is None:
            return None
        memo = self.__dict__.setdefault("_traffic_geo_done", {})
        got = memo.get((gx, gy, far))
        if got is not None and os.path.exists(os.path.join(self.out_dir, os.path.basename(got[0]))):
            return got
        lh, mph, _buried, _lamps, _country, gzoom = self.geo_rules(gx, gy, distanttraffic.Z)
        got = self.far_bld_pool.submit(blockworker.traffic_geo, gx, gy, gzoom, self.out_dir, self.vfs_dir, lh, mph, far).result()
        if got is not None:
            if len(memo) >= 512:
                memo.clear()
            memo[(gx, gy, far)] = got
        return got

    # --- an older version shown while the current one is built (2026-11-13; revisit.stale) ----------------------------
    # After an update or a format bump a place visited before was a first visit again. Now the server shows its last
    # version from the caches at once and builds the current one behind it. What is shown together is ONE generation:
    #   the near group of an anchor = its terrain blocks, its road geotiles' content and skins (the roads, sidewalks,
    #   street furniture, lamps, parking, buildings), all read from the one older generation the probe found the first
    #   block in (Anchor.stale), never the current one beside them (revisit.stale only=True): a road tile of other
    #   plans never meets that block. The trees, the signs and the block's photo carry no seam: the older ones are
    #   shown where there are, built where not.
    # Behind it (Connection.stale_run) the current generation's content and skin of every road geotile shown or wanted
    # are built into the cache (blockworker.prebuild_geo_skin: a scratch folder, nothing sent, the road pool's low
    # queue). The swap, once they all are (Connection.stale_swap), is ATOMIC in the game: the blocks in use are built
    # again, and the ground that changed (those blocks, every skin that differs) is staged in the mod under a token
    # (swap_begin; terrain_refresh / roads_skin {swap}) and committed there in one frame once all of it is made
    # (swap_end -> swap_done): never an older road surface or sidewalk collision on this version's terrain, nor the
    # reverse. What did not change is not sent at all (digests). The swap comes early when the older version lacks
    # something the car needs now (a block ahead, a road tile within STALE_NEAR_M): the same barrier, the block asked
    # for waiting behind it. A swap that fails (a build, the mod's commit) is given up whole (swap_abort): the older
    # version stays for that anchor; nothing is released on a timeout. Only for a mod with the barrier (hello.swapGen)
    # and geotiles; never in a BeamMP session (the players would stand on different ground) or with
    # BNE_STALE_REVISIT=off.
    STALE_NEAR_M = 250.0            # a road geotile the older version lacks this near the car: the swap begins
    STALE_SWAP_WAIT_S = 600.0       # a block the older version lacks waits this long for a swap, then its request fails
    STALE_RETRY_S = 20.0            # a swap that failed is tried again this much later (times its tries, 120 s at most)
    STALE_RETRIES = 3               # ... this often when nothing waits for it (a block that does: as long as it waits)
    STALE_JOBS = 2                  # road geotiles built behind at once
    STALE_TRIES = 2                 # a geotile that cannot be kept (short builds) is left to the swap after this many
    _stale_lock = threading.Lock()  # the anchors' verdicts (stale_probe, stale_of)

    def stale_older(self):
        """The generations this server may show in place of its own (revisit.older), read once."""
        got = getattr(self, "_stale_older", None)
        if got is None:
            try:
                got = tuple(revisitmod.older(self.cache_dir))
            except Exception as e:
                log.warning("older versions: %s: %s", type(e).__name__, e)
                got = ()
            self._stale_older = got
        return got

    def stale_allowed(self):
        """May an anchor be shown from an older generation (not in a BeamMP session: _share_hub)?"""
        return bool(revisitmod.STALE_ON and revisitmod.ON and getattr(self, "grading", False)
                    and getattr(self, "mapdata", None) is not None and getattr(self, "road_pool", None) is not None
                    and getattr(self, "_share_hub", None) is None and Server.stale_older(self))

    def stale_probe(self, anchor, cx, cy):
        """Worker thread, at a teleport: is the last block kept at anchor's first block place (cx, cy) an older
        generation's, and not this one's? Then anchor.stale = (that generation,), unless the verdict was given up
        meanwhile (stale_of's wait: road tiles of this version may be on their way). Asked in the block process that
        will build it (its keys: blockworker.stale_probe), here without one. Nothing built; () on any doubt."""
        t0 = time.perf_counter()
        found = ()
        try:
            gens = Server.stale_older(self) if Server.stale_allowed(self) else ()
            if gens:
                q = self.anchor_q(anchor)
                if self.block_pools:
                    gid = self.block_pools[LANE_REQUEST][0].submit(
                        blockworker.stale_probe, anchor.id, anchor.lat, anchor.lon, anchor.hm_zoom, q, cx, cy,
                        self.layout.block, gens,
                        self.block_fuel_pads(anchor, cx, cy, self.layout.block * heightmap.SQUARE)).result(timeout=30.0)
                    found = tuple(g for g in gens if g["id"] == gid)[:1]
                else:
                    g = self.grader_for(anchor)
                    depth = revisitmod.depth()
                    try:
                        bc = blockcachemod.begin(self.cache_dir, anchor.frame, anchor.hm_zoom, cx, cy,
                                                 self.layout.block, q,
                                                 blockcachemod.settings(g is not None, self.mapdata, self.road_widths,
                                                                        self.surface, self.sea, self.airports,
                                                                        getattr(self, "lids", None)),
                                                 self.mapdata, self.surface, heightmap.ChunkCache(), probe=True)
                        ws = self.surface is not None
                        if bc is not None and not bc.latest_is_current() \
                                and bc._read(bc.block_key, None, bc.disk, ws) is None:
                            found = tuple(gen for gen in gens if bc.stale_hit(gen, ws) is not None)[:1]
                    finally:
                        revisitmod.unwind(depth)
        except Exception as e:
            log.warning("anchor %d: older versions not looked for: %s: %s", anchor.id, type(e).__name__, e)
            found = ()
        with self._stale_lock:
            if anchor.stale_closed:
                if found:
                    log.info("anchor %d: an older version has its first block, but the verdict came too late (%.1f s): "
                             "built as a first visit", anchor.id, time.perf_counter() - t0)
                return ()
            anchor.stale_closed = True
            anchor.stale = found
        if found:
            log.info("anchor %d: its first block is kept by the older version %s (plans %s), not by this one: shown "
                     "from it while this one is built (probe %.2f s)", anchor.id, found[0]["id"], found[0]["plans"],
                     time.perf_counter() - t0)
        return found

    def stale_of(self, anchor, wait=10.0):
        """The generation(s) anchor is shown from now ((): the current one), the probe waited for. Worker threads."""
        fut = getattr(anchor, "stale_fut", None)
        if fut is not None and not fut.done():
            try:
                fut.result(timeout=wait)
            except Exception:
                pass
            if wait > 0 and not fut.done():     # (given up: this version from now on, whatever the probe finds)
                with self._stale_lock:
                    anchor.stale_closed = True
        return getattr(anchor, "stale", ()) or ()

    def stale_wait_swap(self, anchor, cx, cy, gone=None):
        """Worker thread: the older version has no block (cx, cy) of anchor. Its swap is asked for (stale_why:
        Connection.stale_run, which tries again after one that failed) and waited for: this version's block is built
        ONLY once a swap is committed, never under the older version's road skins. No swap in STALE_SWAP_WAIT_S (or
        the anchor left): the request fails (pools.Abandoned / RuntimeError: a terrain_error for the mod, whose edge
        guard holds the car; it asks again), nothing is built."""
        anchor.stale_why = f"block ({cx:.0f}, {cy:.0f}) is not in the older version"
        end = time.monotonic() + Server.STALE_SWAP_WAIT_S
        while getattr(anchor, "stale", ()):
            if getattr(anchor, "stale_terminal", None):
                raise RuntimeError(anchor.stale_terminal)
            if gone is not None and gone():
                raise poolsmod.Abandoned()
            if time.monotonic() > end:
                raise RuntimeError(f"block ({cx:.0f}, {cy:.0f}) of anchor {anchor.id}: not in the older version shown, "
                                   f"and the swap to this version did not come")
            time.sleep(0.25)

    def stale_exec(self):
        ex = getattr(self, "_stale_exec", None)
        if ex is None:
            ex = self._stale_exec = ThreadPoolExecutor(Server.STALE_JOBS, thread_name_prefix="stale-behind")
        return ex

    def stale_prebuild(self, anchor, gx, gy, low=True, local_skin=True):
        """Worker thread: the current generation's content and skin of road geotile (gx, gy) for anchor built into the
        revisit cache in a road process (blockworker.prebuild_geo_skin; low: behind the live tiles), the game sent
        nothing. -> are both there now?"""
        lh, mph, buried, lamps, country, gzoom = self.geo_rules(gx, gy)
        scratch = os.path.join(self.root, "stale_scratch")
        submit = getattr(self.road_pool, "submit_low", self.road_pool.submit) if low else self.road_pool.submit
        got = poolsmod.result_running(submit(
            blockworker.prebuild_geo_skin, anchor.id, anchor.lat, anchor.lon, anchor.zooms[0], gx, gy, gzoom, scratch,
            "/temp/beamngEarth/stale_scratch", self.sidewalks, DETAIL_ROAD_LIFT if self.near_visual == "detail" else 0.0,
            self.buildings, lh, mph, self.anchor_q(anchor), self.gas_stations, buried, lamps, country,
            Server.pole_profile(self), designsmod.enabled(self.dej_on), Server.towns_enabled(self),
            Server.wear_arg(self, (gx, gy), local_skin=local_skin)), ROAD_TILE_TIMEOUT_S, abandon=lambda: Server.is_abandoned(self, anchor.id))
        return bool(got and got.get("content") and got.get("skin"))

    @firstgroundmod.held(firstgroundmod.NEAR, lambda self, aid, *a, **k: aid)
    def build_roads_geo(self, aid, gx, gy, content=True, skin=True, exact=None, local_skin=True, deck_follow=None):
        """blockworker.roads_geo in a road process: geotile (gx, gy)'s content (once: kept by the mod across
        rebases), anchor aid's skin and exact variants. Its gas station pads kept for the ground's painters. None
        when the anchor is gone. Worker threads (roads.GeoTracker)."""
        anchor = self.anchors.get(aid)
        if anchor is None or self.mapdata is None or self.road_pool is None or Server.is_abandoned(self, aid):
            return None
        # (an anchor shown from an older version: that version's content and skin, or nothing yet (None: asked again),
        # never the current one's beside it: Connection.stale_run)
        st = Server.stale_of(self, anchor)
        jst = jobtrace.ON and bool(st)      # (BNGE_JOBTRACE: st is the stage sums past a slow tile, below)
        job = revisitmod.StaleJob(blockworker.roads_geo, st, only=True) if st else blockworker.roads_geo
        lh, mph, buried, lamps, country, gzoom = self.geo_rules(gx, gy)
        pending = getattr(anchor, "short_geo", None)
        if pending is None:
            pending = anchor.short_geo = OrderedDict()
        pool = getattr(self, "late_pool", None) if (gx, gy) in pending and not st else None
        if not LIVE_LATE and getattr(anchor, "swap_gate", None) is None:
            # (tq294: never waits behind the late work; LIVE_LATE. Inside a swap (swap_gate: set before the barrier
            # clears anchor.stale, cleared once the mod committed or the swap was given up) 1.11.0's route: a road
            # process's memory replays a short plan for the skin and exact deck, which a swap withholds, so the swap
            # could only time out and roll back; a late process starts each job from the disk (late_job). Codex
            # r294-livelate P2 #1)
            pool = None
        if pool is not None:
            job = functools.partial(blockworker.retry_live, job)
        pool = pool or self.road_pool
        fut = pool.submit(
            job, aid, anchor.lat, anchor.lon, anchor.zooms[0], gx, gy, gzoom, self.out_dir,
            self.vfs_dir, self.sidewalks, DETAIL_ROAD_LIFT if self.near_visual == "detail" else 0.0,
            self.buildings, lh, mph, self.anchor_q(anchor) if skin else None, self.gas_stations, buried, lamps,
            country, content, skin, exact, Server.pole_profile(self), designsmod.enabled(self.dej_on),
            Server.towns_enabled(self), Server.wear_arg(self, (gx, gy), local_skin=local_skin, delivery=True),
            *((deck_follow,) if deck_follow else ()))
        t0, waited = time.perf_counter(), []
        try:
            res = poolsmod.result_running(fut, ROAD_TILE_TIMEOUT_S, waited, abandon=lambda: Server.is_abandoned(self, aid)
                                          or Server.geo_cancel_queued(self, aid, gx, gy),
                                          pool=pool, what=f"road geotile {gx}_{gy}")
            took = time.perf_counter() - t0
            if took > ROAD_GEO_SLOW_S:      # (nyc_speed.py's road lead: queue against build)
                st = {}
                for part in ((res or {}).get("stages") or {}).values():
                    for k, v in (part or {}).items():
                        st[k] = st.get(k, 0.0) + v
                top = " ".join(f"{k} {v:.1f}" for k, v in sorted(st.items(), key=lambda kv: -kv[1])[:5])
                tm = (res or {}).get("time") or {}
                log.info("road geotile %d_%d in %.1f s (queue %.1f; content %.1f s %.1f cpu, skin %.1f s %.1f cpu, "
                         "exact %.1f s): %s",
                         gx, gy, took, waited[0] if waited else 0.0, tm.get("content_s", 0.0),
                         tm.get("content_cpu", 0.0), tm.get("skin_s", 0.0), tm.get("skin_cpu", 0.0),
                         tm.get("exact_s", 0.0), top)
        except poolsmod.Abandoned:
            return None                         # (a teleport left its anchor: not built)
        except concurrent.futures.TimeoutError as e:
            why = str(e) or f"no answer in {ROAD_TILE_TIMEOUT_S:.0f} s"     # (busy processes waited for on: pools)
            log.warning("road geotile %d_%d: no answer from its worker (%s): built again", gx, gy, why)
            # (recycled on this job, before it is cancelled: a cancelled future is done, and recycle(fut=) refuses a
            # done one (the processes would be its successors'); a job that cannot be cancelled is the hung one)
            if hasattr(pool, "recycle"):
                pool.recycle(f"road geotile {gx}_{gy} hung: {why}", fut=fut)
            fut.cancel()
            raise
        if res is None and st and (content or skin):
            anchor.stale_missing.add((gx, gy))      # (built behind, shown at the swap)
        if res is not None and res.get("content") is not None:
            self.keep_fuel_pads(res["content"][3])
            Server.keep_fuel_tried(self, (res["content"][2] or {}).get("fuel_tried"))
            late = getattr(self, "late", None)
            if content and late is not None:    # (built again later if it was not kept: latework.py)
                late.note(gx, gy)
        if res is not None:
            short = (res.get("exact_short") or (res.get("content") and (res["content"][2] or {}).get("complete") is False) or
                     (res.get("skin") and res["skin"][1].get("complete") is False))
            if short:
                pending[gx, gy] = True
                if len(pending) > latework.LATE_MAX:
                    pending.popitem(last=False)
            else:
                pending.pop((gx, gy), None)
        if jobtrace.ON:     # (BNGE_JOBTRACE: this tile's result, its passes' digests)
            jobtrace.roadgeo(res, aid, gx, gy, stale=jst, swap=getattr(anchor, "swap_gate", None) is not None,
                             late=pool is not self.road_pool, content=content, skin=skin, exact=exact,
                             queue=waited[0] if waited else 0.0, wall=time.perf_counter() - t0,
                             vfs_dir=self.vfs_dir, out_dir=self.out_dir)
        return res

    def geo_content_key(self, gx, gy):
        """The revisit key geotile (gx, gy)'s road content has with this server's settings (blockworker._geo_content_key,
        its own place's rules), or None (no map data). Near Germany with its junction signs on the key names the border
        data in use (designs.cache_parts): the first such key fetches it here once (regionaldata, then on disk)."""
        if self.mapdata is None:
            return None
        import geotiles
        lh, mph, buried, lamps, country, gzoom = self.geo_rules(gx, gy)
        return blockworker._geo_content_key(geotiles.geobox(gx, gy).key, gzoom, self.buildings, lh, mph,
                                            self.gas_stations, buried, lamps, country,
                                            md=self.mapdata.versions(buildings=bool(self.buildings)),
                                            models_dir=self.root, pole_profile=Server.pole_profile(self),
                                            de_junctions=designsmod.enabled(self.dej_on),
                                            towns_on=Server.towns_enabled(self), wear=Server.wear_arg(self),
                                            rules=Server.ground_rules(self),
                                            cache_dir=getattr(self.mapdata, "cache_dir", None))

    def ground_rules(self):
        """This server's ground rules fingerprint (blockcache.ground_rules), as its road processes make it
        (blockworker._ground_rules): in the keys of what stands on the ground."""
        return blockcachemod.ground_rules(bool(getattr(self, "grading", False)), getattr(self, "mapdata", None),
                                          getattr(self, "road_widths", None), getattr(self, "surface", None),
                                          getattr(self, "sea", None), getattr(self, "airports", None),
                                          getattr(self, "lids", None))

    def geo_prebuilt(self, gx, gy):
        """Is geotile (gx, gy)'s road content in the revisit cache (no worker; no network but Germany's border data
        once, geo_content_key)? -> its key or None."""
        k = self.geo_content_key(gx, gy)
        return k if k is not None and revisitmod.has(self.cache_dir, "roadsg", k) else None

    def fast_precache(self, on):
        """The saved areas' fast mode (areas.py; the mod pauses the game meanwhile): road processes of its own for the
        world phase (FAST_POOL_*) and the full priority split (every core for the server, the game on its first
        ones), or both back. Any thread."""
        with self._fast_lock:
            if on:
                if self.fast_pool is None and self.make_fast_pool is not None:
                    n = fast_pool_size()
                    try:
                        self.fast_pool = self.make_fast_pool(n)
                        log.info("fast pre-cache: %d road processes of its own", n)
                    except Exception as e:      # (no processes: the road pool builds the world phase)
                        log.warning("fast pre-cache: no road processes of its own: %s: %s", type(e).__name__, e)
                self.split_boost(True, "fast pre-cache")
                return
            pool, self.fast_pool = self.fast_pool, None
            if pool is not None:
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                log.info("fast pre-cache: its road processes closed")
            self.split_boost(False, "fast pre-cache")

    def prebuild_geo(self, gx, gy):
        """Saved areas' world phase: geotile (gx, gy)'s road content built into the revisit cache in a road process
        (blockworker.prebuild_geo), the game sent nothing. -> its revisit key, or None (not complete: tried later)."""
        if self.mapdata is None or self.road_pool is None or not revisitmod.ON:
            return None
        import roadz
        lh, mph, buried, lamps, country, gzoom = self.geo_rules(gx, gy)
        # (beside the session folders, as a session's: a 3dmr.eu model baked there finds the models' cache, its textures'
        # game path and the mod's materials file where the game's own tiles do: buildings._custom_tile_entries, PR #626)
        scratch = os.path.join(self.root, "areas_scratch")
        fast = self.fast_pool           # (fast mode: its own processes, the game paused: no need to stand back)
        submit = fast.submit if fast is not None else getattr(self.road_pool, "submit_low", self.road_pool.submit)
        # (the fast mode's own processes may wait for a cell's lidar; the live pool keeps its short wait)
        timeout = (max(ROAD_TILE_TIMEOUT_S, roadz.PRECACHE_LIDAR_WAIT_S + 120.0) if fast is not None
                   else ROAD_TILE_TIMEOUT_S)
        return poolsmod.result_running(submit(
            blockworker.prebuild_geo, gx, gy, gzoom, scratch, self.buildings, lh, mph, self.gas_stations, buried,
            lamps, country, "/temp/beamngEarth/areas_scratch", pole_profile=Server.pole_profile(self),
            wait_gaps=fast is not None, de_junctions=designsmod.enabled(self.dej_on),
            towns_on=Server.towns_enabled(self), wear=Server.wear_arg(self)), timeout)

    LATE_TIMEOUT_S = 1200.0         # s a late build may take (its process waits for the lidar it lacks itself)

    def start_late(self, pool):
        """What a session built short (road geotiles' content, map cells' plans) built again in pool once its lidar is
        in (latework.py)."""
        import roadz
        self.late_pool = pool
        self.late = latework.LateWork(self.late_build, self.late_kept, Server.late_cells, roadz.PROVIDER,
                                      getattr(pool, "workers", 1), self.late_scan, self.late_idle)
        self.late.start()

    def late_idle(self):
        """Room for the late work: no anchor's first block building, the road processes not all busy (a cold visit's
        36 road tiles round the car took 129 -> 171 s with the late builds beside them, Manhattan 2026-11-13)."""
        if self.anchors_preparing:
            return False
        rp = self.road_pool
        return rp is None or getattr(rp, "inflight", 0) < getattr(rp, "workers", 1)

    @staticmethod
    def late_cells(item):
        """The map cells whose lidar a late item reads: its box's, LATE_PAD_M round it."""
        import geotiles
        if item[0] == "g":
            _la, _lo, s, w, n, e = geotiles.info(item[1], item[2])
        else:
            w, s, e, n = mapcells.CellKey(*item[1:4]).bounds()
        pad = latework.LATE_PAD_M / 111320.0
        padx = pad / max(0.05, dmath.cos(math.radians((s + n) / 2)))
        return mapcells.cells_for_bbox(s - pad, w - padx, n + pad, e + padx)

    def late_kept(self, item):
        """Is a late item kept already? A geotile's content in the revisit cache; a cell's plans: the late job reads
        a kept copy at once, so asked there."""
        return item[0] == "g" and self.geo_prebuilt(item[1], item[2]) is not None

    def late_scan(self):
        """The cells this run's plan cache holds plans of made short (their ".short" markers: plancache.store)."""
        run = os.environ.get(plancachemod.RUN_ENV)
        if not run:
            return []
        out = []
        for p in glob.glob(os.path.join(plancachemod.frames_dir(os.path.join(self.cache_dir, "plans", run)), "*",
                                       "*.npz.short")):
            try:
                z, x, y = (int(v) for v in os.path.basename(p)[:-len(".npz.short")].split("_"))
            except ValueError:
                continue
            out.append(("c", z, x, y))
        return out

    def late_build(self, item):
        """latework's build of an item in the late pool (its own plan and lidar-decision run, the lidar waited for):
        True when kept, False when still short, None when it could not run."""
        if self.late_pool is None or self.mapdata is None:
            return None
        if item[0] == "g":
            gx, gy = item[1], item[2]
            lh, mph, buried, lamps, country, gzoom = self.geo_rules(gx, gy)
            fut = self.late_pool.submit(
                blockworker.prebuild_geo, gx, gy, gzoom, os.path.join(self.root, "late_scratch"), self.buildings, lh,
                mph, self.gas_stations, buried, lamps, country, "/temp/beamngEarth/late_scratch",
                pole_profile=Server.pole_profile(self), wait_gaps=True, de_junctions=designsmod.enabled(self.dej_on),
                towns_on=Server.towns_enabled(self), wear=Server.wear_arg(self))
        else:
            fut = self.late_pool.submit(blockworker.late_plan, *item[1:4])
        try:
            got = poolsmod.result_running(fut, self.LATE_TIMEOUT_S)
        except concurrent.futures.TimeoutError:
            log.warning("late work: %s: no answer in %.0f s", latework._name(item), self.LATE_TIMEOUT_S)
            if hasattr(self.late_pool, "recycle"):
                self.late_pool.recycle(f"late {latework._name(item)} hung", fut=fut)
            return None
        except Exception as e:
            log.info("late work: %s: %s: %s", latework._name(item), type(e).__name__, e)
            return None
        if got:
            self.seat_input()           # (kept: a short deck seat may read it now)
        return None if got is None and item[0] == "c" else bool(got)

    def late_focus(self, anchor, x, y):
        """The player's place (anchor frame x, y) for the lidar prefetch and the late work: nearest first. Returns
        the prefetch's cell -> m."""
        import geotiles
        frame = anchor.frame

        def cell_m(k, frame=frame, x=x, y=y):
            la, lo = k.center()
            e, n, _ = frame.geodetic_to_enu(la, lo, 0.0)
            return math.hypot(float(e) - x, float(n) - y)

        def item_m(item):
            if item[0] == "g":
                la, lo = geotiles.centre(item[1], item[2])
                e, n, _ = frame.geodetic_to_enu(la, lo, 0.0)
                return math.hypot(float(e) - x, float(n) - y)
            return cell_m(mapcells.CellKey(*item[1:4]))
        if self.late is not None:
            self.late.where = item_m
        return cell_m

    def build_roads_tile(self, aid, tx, ty):
        """roads.py: one road tile of anchor aid, written to the session folder. Returns (vfs path,
        chunks) or None if the anchor is gone. Worker threads (fetches the map cells it lacks)."""
        import poleprofiles
        anchor = self.anchors.get(aid)
        if anchor is None or self.mapdata is None:
            return None
        if self.road_pool is not None:
            t0 = time.perf_counter()
            fut = self.road_pool.submit(
                blockworker.roads_tile, aid, anchor.lat, anchor.lon, anchor.zooms[0], tx, ty, self.out_dir,
                self.vfs_dir, self.sidewalks, DETAIL_ROAD_LIFT if self.near_visual == "detail" else 0.0,
                self.buildings, self.left_hand(anchor), self.mph(anchor), self.anchor_q(anchor),
                self.gas_stations, self.buried(anchor), self.lamp_region(anchor), self.country(anchor), Server.pole_profile(self, anchor),
                designsmod.enabled(self.dej_on), Server.towns_enabled(self), Server.wear_arg(self))
            try:
                # bounded: a worker that never answered held this thread and its roads.Tracker slot for good (4
                # slots: four hung tiles and no road tile ever again, the loading line at "roads & buildings 0/26")
                res = poolsmod.result_running(fut, ROAD_TILE_TIMEOUT_S, pool=self.road_pool,
                                              what=f"road tile {tx}_{ty}")
            except concurrent.futures.TimeoutError as e:
                why = str(e) or f"no answer in {ROAD_TILE_TIMEOUT_S:.0f} s"     # (busy processes waited for on: pools)
                log.warning("road tile %d_%d of anchor %d: no answer from its worker (%s): built again",
                            tx, ty, aid, why)
                # (recycled on this job before it is cancelled: recycle(fut=) refuses a done future, tq259)
                if hasattr(self.road_pool, "recycle"):
                    self.road_pool.recycle(f"road tile {tx}_{ty} hung: {why}", fut=fut)
                fut.cancel()
                raise
            log.debug("road tile %d_%d: %.2f s (queue + build)", tx, ty, time.perf_counter() - t0)
            self.keep_fuel_pads(res[2])
            if len(res) > 3:            # (a revisit cache hit has no report: nothing marked)
                Server.keep_fuel_tried(self, res[3])
            return res[:2]
        # (in a revisit scope of its own, as the road processes' roads/roadsg builds: a fault met here - a cold 3dmr.eu
        # search that failed, a model whose info failed - is this tile's, not the process's, which held back keeping
        # every build running in the other threads; the tile itself is not kept in this mode, Codex round 1 tq515)
        with revisitmod.scope():
            return Server._roads_tile_here(self, aid, anchor, tx, ty)

    def _roads_tile_here(self, aid, anchor, tx, ty):
        """build_roads_tile without a road process pool: the tile built in this thread (its revisit scope there)."""
        import poleprofiles
        self.mapdata.warm(roadsmod.tile_needs(anchor.frame, tx, ty, self.buildings, self.road_widths is not None,
                                              1 + seacarvemod.LINE_CELLS if self.sea is not None else 0))
        import standalonepaths
        standalone_enabled = self.buildings and standalonepaths.enabled()
        road_margin = roadsmod.NEAR_M if standalone_enabled else roadsmod.OVERLAP
        cells = [self.mapdata.cell(k, layers=("roads",), kind="demand").layers.get("roads")
                 for k in roadsmod.cells_of_tile(anchor.frame, tx, ty, 200 if poleprofiles.kit_enabled(Server.pole_profile(self, anchor)) else road_margin)]
        zoom = anchor.zooms[0]
        urban = self.surface.urban if self.surface is not None and hasattr(self.surface, "urban") else None
        g = self.grader_for(anchor)

        def elev(la, lo):           # the physics ground (lifted under roads: grading.ROAD_LIFT)
            z = self.ground(anchor.frame, la, lo, self.dem.sample(la, lo, zoom), g)
            return g.apply(la, lo, z, gradingmod.ROAD_LIFT) if g is not None else z
        walks = []
        with self.grader_lock:
            if anchor.bridges is None:
                anchor.bridges = self.chain_view(anchor, "bridges", elev)
            if anchor.tunnels is None:
                anchor.tunnels = self.chain_view(anchor, "tunnels", elev, g)
        fuel, skip, fuel_cuts, fuel_pads, fuel_tried = [], frozenset(), [], [], []
        if self.gas_stations:       # pumps and refuel areas; their canopy outlines left out of the buildings
            fuel, skip = gasstationsmod.tile_sites(anchor.frame, tx, ty, self.mapdata, elev, cuts=fuel_cuts,
                                                   pads=fuel_pads, tried=fuel_tried)
            Server.keep_fuel_tried(self, fuel_tried)
        if self.buildings:          # bus stations draw their own roofs: the sheds the map data makes of them are left out
            import busstations
            import busyard
            skip = frozenset(skip) | busstations.tile_skip(anchor.frame, tx, ty, self.mapdata)
            import railstations
            skip = skip | railstations.tile_skip(anchor.frame, tx, ty, self.mapdata)
            busyard.tile_pads(anchor.frame, tx, ty, self.mapdata, fuel_pads)      # ... and their yards are painted in
        self.keep_fuel_pads(fuel_pads)
        props = [] if self.buildings else None
        lines = [] if self.buildings else None
        wires = [] if self.buildings else None
        park = [] if self.buildings else None
        signs = [] if self.buildings and poleprofiles.kit_enabled(Server.pole_profile(self, anchor)) else None
        items = town = None
        wrows, mapped_lamps = [], None
        path_parts = None
        _bridge_fps, _bridge_ends = [], {}      # 3dmr model bridges over the tile (as blockworker._tile_parts)
        if self.buildings:
            # stock towers, containers, billboards and barns; a replaced barn's id is left out of the buildings
            try:
                import worldprops
                mapped_lamps = [] if worldprops.MAPPED_LAMPS else None     # (furniture.place draws them)
                wrows, barn_ids = worldprops.tile_props(anchor.frame, tx, ty, self.mapdata, elev, lamps=mapped_lamps,
                                                        spec_args=(urban, self.road_widths, self.left_hand(anchor)))
                skip = frozenset(skip) | frozenset(barn_ids)
            except Exception as ex:
                log.warning("world props: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
                wrows, mapped_lamps = [], None
            # (on the graded ground, as blockworker.roads_tile)
            items, _custom = buildingsmod.road_tile_items(anchor.frame, tx, ty, self.mapdata, elev,
                                                 decks=blockworker._tile_decks(anchor.bridges, cells, tx, ty)
                                                 + blockworker._tile_decks(anchor.tunnels, cells, tx, ty), skip=skip,
                                                 cache_dir=os.path.dirname(self.out_dir), urban_fn=urban,
                                                 widths=self.road_widths, left_hand=self.left_hand(anchor))
            _bridge_fps = buildingsmod.bridge_footprints(     # (each laid onto its mapped bridge, baked there)
                anchor.frame, tx, ty, os.path.dirname(self.out_dir),
                cell_fn=lambda key: self.mapdata.cell(key, layers=("roads",), kind="demand").layers.get("roads"))
            _custom = buildingsmod.place_bridge_models(_custom, _bridge_fps)
            if anchor.bridges is not None and any(m in {c["id"] for c in _custom} for _fp, _c, m in _bridge_fps):
                try:
                    _bridge_ends = buildingsmod.bridge_road_ends(
                        _bridge_fps, anchor.bridges, cells, anchor.frame,
                        lambda x, y: elev(*anchor.frame.enu_to_geodetic(x, y, np.zeros(len(x)))[:2]))
                except Exception as ex:
                    log.warning("3dmr: mapped bridge ends: %s: %s", type(ex).__name__, ex)
            if wrows:
                props.extend(wrows)
            town = buildingsmod.coverage(items) < buildingsmod.POLES_COVERAGE
        rwalls = []
        ctx = []
        box = roadsmod.tile_bbox(tx, ty)
        de_routes = ()      # (the German junction signs' ref ranks near Germany: blockworker._tile_parts' cells, gate)
        if designsmod.enabled(self.dej_on) and designsmod.near(anchor.frame, box):
            reach = 200 if poleprofiles.kit_enabled(Server.pole_profile(self, anchor)) else roadsmod.OVERLAP
            de_routes = blockworker._de_routes(self.mapdata, roadsmod.cells_of_tile(anchor.frame, tx, ty, reach))
        if props is not None:                       # (the props' side sources, read while the tile is built)
            self.mapdata.side_prefetch(roadsmod.cells_of_tile(anchor.frame, tx, ty))
        import streetfront
        frontage_country = streetfront.country_at_tile(anchor.frame, box) if items is not None else None
        if frontage_country == "FR" and signs is None:
            signs = []
        cell_fn = lambda key: self.mapdata.cell(key, layers=("roads",), kind="demand").layers.get("roads")  # noqa: E731

        def drawn(la, lo):      # the block's ground: raised over the low arches as the terrain is (_make_heightmap_here)
            return roadsmod.block_arch_raise(anchor.tunnels, cell_fn, anchor.frame, la, lo, elev(la, lo),
                                             (box[0] - 8, box[1] - 8, box[2] + 8, box[3] + 8), elev)
        elev.seat = self.seat_for(anchor, cell_fn, anchor.tunnels, elev, (box[0] - 8, box[1] - 8, box[2] + 8, box[3] + 8),
                                  self.anchor_q(anchor))     # (666: the abutment's seat, as the terrain has it)
        cover = []                      # the ground carriageways for the decks' parapets (roadmesh.deck ground=)
        marks = []                  # stall lines along parking aisles (parking.finish_markings adds the lot polygons')
        near_roads = []             # the ground carriageways near the tile (the median barriers': medians.tile_rows)
        nkeys = roadsmod.cells_of_tile(anchor.frame, tx, ty, blockworker.SIGNALS_MARGIN_M)
        # (Germany's mapped nodes too: its junction signs on, the junctions it decides reach into Germany)
        de_nodes = designsmod.reads_here(designsmod.enabled(self.dej_on), anchor.frame, designsmod.tile_reach(box))
        sign_nodes = secrossings.tile_nodes(self.mapdata, anchor.frame, nkeys, self.country(anchor), de_nodes)
        clearance = [] if self.buildings else None     # (build_tile's RoadClearance, PR #629: the powerlines' too)
        roadside_jobs = []
        drives = []
        mapped_drives = [] if frontage_country else None
        import euguardrails
        sign_obstacles=None
        if self.buildings and euguardrails.enabled():
            import signplacement
            sign_obstacles=signplacement.for_tile(anchor.frame,tx,ty,self.mapdata,items,skip)
        town_faces = {}                 # the town signs' faces the tile's props use (townentry.enabled)
        towns = None
        if (props is not None and Server.towns_enabled(self) and self.mapdata is not None
                and self.surface is not None):
            if getattr(self, "towns", None) is None:
                self.towns = townentrymod.Towns(self.mapdata, self.surface)
            towns = self.towns.maker(anchor.frame, roadsmod.cells_of_tile(anchor.frame, tx, ty,
                                                                          blockworker.TOWNS_MARGIN_M),
                                     self.out_dir, self.vfs_dir, town_faces)
        sheet_marks = []        # (BNE_ROADSHAPE=sheet: the forks' nodes, deck_pads' skip: roads._sheet_marks)
        import roadsurf3
        import nvdb_markings
        survey = nvdb_markings.Source(self.mapdata) if nvdb_markings.enabled(self.country(anchor)) else None
        chunks = roadsmod.build_tile(anchor.frame, tx, ty, cells, elev, urban, walks=walks, deck_context=ctx, bridges=anchor.bridges,
                                     survey_markings=survey,
                                     sign_obstacles=sign_obstacles, sheet_marks=sheet_marks,
                                     v3=({"cell_fn": lambda key: self.mapdata.cell(key, layers=("roads",), kind="demand")
                                          .layers.get("roads")} if roadsurf3.ON and self.mapdata is not None else None),
                                     walk_cuts=fuel_cuts,    # (the stations' made-up driveways: no sidewalk across them)
                                     widths=self.road_widths, props=props, lines=lines, wires=wires, town=town, park=park,
                                     left_hand=self.left_hand(anchor), mph=self.mph(anchor), buried=self.buried(anchor),
                                     lamp_region=self.lamp_region(anchor), country=self.country(anchor), pole_profile=Server.pole_profile(self, anchor), signs=signs,
                                     structures=buildingsmod.centres(items, tx, ty) if items else (),
                                     tunnels=anchor.tunnels, walls=rwalls,
                                     ground=lambda x, y: roadmeshmod.drawn_ground(anchor.frame, drawn, np.c_[x, y],
                                                                                  self.anchor_q(anchor)),
                                     terrain_paint=self.surface is not None, cover_out=cover, marks=marks,
                                     roads_out=near_roads, roadside_jobs=roadside_jobs, signals=furnituremod.signals_for(self.mapdata, anchor.frame, nkeys),
                                     driveways_out=mapped_drives,
                                     nodes=sign_nodes, clearance_out=clearance,
                                     development=developmentmod.for_tile(self.mapdata, anchor.frame, tx, ty), towns=towns,
                                     de_on=designsmod.enabled(self.dej_on), de_routes=de_routes, mapped_lamps=mapped_lamps,
                                     wear=Server.wear_arg(self),
                                     cover_fn=getattr(self.surface, "classes", None))
        # (railway and tram tracks on the ground; BNE_RAIL_ROAD_FIT: one record of the level crossings for the decks here
        # and the 3D track below)
        import railways
        rail_rec = rail_early = None    # (the track made first from the records, the decks for the parts it drew)
        if railways.RAIL_ROAD_FIT:
            _rcells = [cell_fn(k) for k in roadsmod.cells_of_tile(anchor.frame, tx, ty, railways.REACH_M)]
            _rground = railways.point_ground(anchor.frame, elev, (aid, anchor.lat, anchor.lon))
            _rfar = railways.point_ground(
                anchor.frame, lambda la, lo: self.ground(anchor.frame, la, lo, self.dem.sample(la, lo, zoom)),
                ("raw", aid, anchor.lat, anchor.lon))
            _rbed = getattr(getattr(self, "plan_store", None), "elev", None)
            rail_rec = railways.crossing_records(anchor.frame, tx, ty, _rcells, _rground, far_ground=_rfar,
                                                 load=cell_fn, bed_elev=_rbed)
            rail_early_props = []
            rail_early = railways.tile_mesh(anchor.frame, tx, ty, _rcells, _rground, far_ground=_rfar,
                                            return_decks=True, load=cell_fn, bed_elev=_rbed,
                                            furniture=rail_early_props,
                                            under=((lambda xy: buildingsmod._under_bridges(_bridge_fps, xy))
                                                   if _bridge_fps else None), records=rail_rec)
        chunks += railsmod.tile_chunks(anchor.frame, tx, ty, cells, self.country(anchor), urban, records=rail_rec)
        if self.airports is not None:   # runway markings, drawn by the road mesh like the lane lines
            chunks += self.airports.tile_chunks(anchor.frame, tx, ty, elev, roadsmod.tile_bbox)
        x0, y0, _, _ = roadsmod.tile_bbox(tx, ty)
        if items is not None:           # front doors and shopfronts, driveways into the road mesh
            # (no street tree in a house: its own or the next tile's)
            margin = streetfront.BUILT_FRONT_M + 2. if frontage_country else 2.
            rings = buildingsmod.near_rings(anchor.frame, tx, ty, self.mapdata, margin=margin, skip=skip)
            props[:] = furnituremod.off_buildings(props, rings)
            if naturalmod.TREES:        # (nor a made-up one by a mapped tree, natural.py)
                props[:] = naturalmod.off_mapped(props, anchor.frame, tx, ty, self.mapdata,
                                                 (furnituremod.G_STREET_TREE,))
            drive_rings = (buildingsmod.neighbour_drive_rings(anchor.frame, tx, ty, self.mapdata, skip)
                           if standalone_enabled and items else ())
            props.extend(buildingsmod.doors(items, lines, x0, y0, drives, drive_rings=drive_rings,
                                          infer_fences=frontage_country != "FR"))
            props.extend(buildingsmod.toll_booth_rows(items, x0, y0))
            drives.extend(buildingsmod.garage_drives(items, lines, x0, y0))
            if drives and walks is not None and any(walk.get("mapped_slab") for walk in walks):
                roadsmod.walk_drive_ranges(walks, drives, mapped_only=True)
                roadsmod.drape_walks(anchor.frame, elev, [walk for walk in walks if walk.get("mapped_slab")],
                                     lambda x, y: roadmeshmod.drawn_ground(anchor.frame, drawn, np.c_[x, y],
                                                                          self.anchor_q(anchor)))
            chunks += drives
            park = parkingmod.clear_of(park, props, drives)
            park = parkingmod.tile_lot_spots(anchor.frame, tx, ty, self.mapdata, elev, items, park,
                                             separate_bays=bool(frontage_country))
            front_grass = [] if self.surface is not None else None
            paving, spots = streetfront.finish(anchor.frame, tx, ty, self.mapdata, walks, rings, items, near_roads,
                                               mapped_drives, drives, lambda x, y: roadmeshmod.drawn_ground(
                                                   anchor.frame, drawn, np.c_[x, y], self.anchor_q(anchor)),
                                               frontage_country, self.left_hand(anchor), redrape=True, props=props,
                                               grass=front_grass)
            chunks += paving
            if frontage_country and front_grass is not None:
                key = f"{anchor.frame.lat0:.8f}:{anchor.frame.lon0:.8f}:{tx}:{ty}"
                self.keep_fuel_pads(streetfront.pad_items(anchor.frame, box, key, paving, front_grass))
            park += spots
            park = parkingmod.clear_ways(park, near_roads)
            park = gasstationsmod.clear_park(park, fuel)
            if park is not None:
                import busstationpark
                park = park + busstationpark.rows(anchor.frame, self.mapdata, box, elev)
            buildingsmod.brick_walks(walks, items, anchor.lat, anchor.lon)
        chunks += parkingmod.finish_markings(anchor.frame, tx, ty, self.mapdata, elev, items, marks,
                                             separate_bays=bool(frontage_country))
        chunks += blockworker._bay_lines(anchor.frame, tx, ty, self.mapdata)
        chunks += blockworker._pitch_lines(anchor.frame, tx, ty, self.mapdata)
        if _bridge_fps:                 # (the model bridge is the road there: its deck slab)
            chunks = buildingsmod.bridge_stub_chunks(_bridge_fps, chunks)
            ctx[:] = buildingsmod.bridge_stub_chunks(_bridge_fps, ctx)
            if props is not None:
                props[:] = buildingsmod.bridge_stub_props(_bridge_fps, props)

        # Share the bridge mesh's exact parapet geometry with the tile builder.
        # Mapped rails on a deck are replaced by guardrails.bridge_rows(); the parapet runs also feed the fallback matching.
        pads_near = []
        if anchor.bridges is not None:  # (the junction pads round the tile: roads.deck_pads)
            try:
                pad_parts = list(anchor.bridges.parts(cells, (box[0] - 40, box[1] - 40, box[2] + 40, box[3] + 40)))
                pad_parts = roadsmod.shifted_parts(pad_parts, roadsmod.deck_shift_fn(
                    anchor.frame, cells, urban, self.road_widths, self.left_hand(anchor)))
                pad_parts = buildingsmod.bridge_stub_parts(_bridge_fps, pad_parts)
                pads_near = roadsmod.deck_pads([(f, sp, xy, z) for f, sp, xy, z, _lon in pad_parts], near_roads, box,
                                               anchor.bridges._ground, own=False,
                                               skip=sheet_marks)     # (P2b: roads.deck_pads)
            except Exception as ex:
                log.warning("deck pads: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        pads = [p for p in pads_near if roadsmod.box_owns(box, float(p[1][0]), float(p[1][1]))]
        import guardrails as guardrailsmod
        import bridgerailings
        parapets = roadmeshmod.parapet_runs(chunks, ctx, ground=cover, pads=pads_near,
                                            per_bridge=bridgerailings.applies(anchor.frame, designsmod.tile_reach(box)))
        infra_fn = lambda key: self.mapdata.cell(key, layers=("infrastructure",), kind="demand").layers.get("infrastructure")
        low_parapet_decks = set()
        deck_parts = []                 # the bridges' parts near the tile (the median barriers' on joined decks too)
        guardrail_decks = []
        rail_decks = []                 # railways.tile_mesh fills these in below (fences.py stands walls on them)
        try:
            deck_parts = list(anchor.bridges.parts(cells, (box[0]-10, box[1]-10, box[2]+10, box[3]+10)))
            deck_parts = buildingsmod.bridge_stub_parts(_bridge_fps, deck_parts)
            guardrail_decks = [{"n": np.column_stack((xy, z)), "w": spec.width}
                               for _fid, spec, xy, z, _lon in deck_parts]
            guardrail_rows = guardrailsmod.forest_rows(anchor.frame, infra_fn, box, elev,
                                                       decks=guardrail_decks, parapets=parapets,
                                                       bridge_rails=roadmeshmod.BRIDGE_RAILS,
                                                       supported_decks_out=low_parapet_decks, roads=near_roads)
        except Exception as ex:
            log.warning("mapped guardrails: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
            # A failed mapped-data pass cannot establish that a bridge needs rails.
            low_parapet_decks.clear()
            guardrail_rows = []
        import medianbarriers
        barrier_mesh, barrier_chunks = medianbarriers.tile(
            self.mapdata, anchor.frame, tx, ty, elev, urban, self.road_widths, self.left_hand(anchor))
        guardrail_rows = medianbarriers.mapped_rows(guardrail_rows, barrier_chunks)
        guardrail_rows = guardrail_rows + blockworker._median_rows(
            anchor.frame, near_roads, box, elev, self.left_hand(anchor), self.country(anchor), guardrail_rows, tx, ty,
            deck_parts, barrier_chunks)
        guardrail_rows = guardrail_rows + blockworker._drop_rows(
            anchor.frame, near_roads, box, elev, guardrail_rows, tx, ty, guardrail_decks)
        wide = {}                       # (the wider cells' ways, both of these want the same)
        guardrail_rows = guardrail_rows + blockworker._motesfri_rows(
            anchor.frame, cell_fn, near_roads, box, elev, urban, self.road_widths, self.left_hand(anchor),
            self.country(anchor), guardrail_rows, tx, ty, chunks, wide)
        guardrail_rows = guardrail_rows + blockworker._kantstolpe_rows(
            anchor.frame, near_roads, box, elev, self.country(anchor), guardrail_rows, tx, ty)
        guardrail_rows = guardrail_rows + blockworker._sign_rows(
            anchor.frame, cell_fn, near_roads, sign_nodes, box, elev, urban, self.road_widths, self.left_hand(anchor),
            self.country(anchor), tx, ty, wide)
        for finish in roadside_jobs:
            finish(guardrail_rows, [(np.asarray(ch['n']), ch['w'] / 2) for ch in drives if 'n' in ch and 'w' in ch])
        import roadsys
        mesh = roadmeshmod.build(anchor.frame, chunks, elev, (x0, y0, 0.0),
                                 DETAIL_ROAD_LIFT if self.near_visual == "detail" else 0.0,
                                 clip=box, follow=True, q=self.anchor_q(anchor), drawn=drawn,
                                 context=() if roadsys.STRUCTURES else ctx)
        if self.near_visual != "detail":        # (detail mode: the drawn block paints the squares)
            mesh = blockworker._with_plazas(mesh, anchor.frame, roadsmod.tile_bbox(tx, ty), elev, (x0, y0, 0.0),
                                            self.surface)
        _piers, _beams = buildingsmod.bridge_stub_piers(
            _bridge_fps,
            anchor.bridges.piers_in(roadsmod.tile_bbox(tx, ty)) if anchor.bridges is not None else (),
            anchor.bridges.beams_in(roadsmod.tile_bbox(tx, ty)) if anchor.bridges is not None else ())
        dmesh = roadmeshmod.deck(chunks, (x0, y0, 0.0), _piers, ctx, _beams,
                                 ground=cover, parapets=parapets,
                                 low_parapet_decks=low_parapet_decks, pads=pads,
                                 railing_decks=bridgerailings.railing_decks(
                                     anchor.frame, parapets, low_parapet_decks,
                                     towns=lambda runs: bridgerailings.tile_towns(
                                         anchor.frame, runs, cell_fn,
                                         lambda f: roadsmod.road_specs(f, urban, self.road_widths,
                                                                       self.left_hand(anchor)))))
        import fences
        import barriers
        # (PR #1129's mapped fences, walls and hedges, off by default: before the stone walls, whose sources it may own)
        bounds = barriers.for_tile(anchor.frame, tx, ty, self.mapdata, infra_fn, box, elev, lines,
                                   props, near_roads, frontage_country)
        try:                            # the mapped stone walls (GitHub #938), in the retaining walls' stone
            rwalls = rwalls + fences.stone_walls(anchor.frame, infra_fn, box, elev, roads=near_roads,
                                                 exclude_fids=bounds.wall_ids)
        except Exception as ex:
            log.warning("stone walls: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        tmesh = roadmeshmod.tunnel(chunks, (x0, y0, 0.0), rwalls)
        import railways
        rail_props = []                 # (buffer stops and the walk signs at footway crossings: railways.tile_mesh's furniture)
        if rail_early is not None:      # (made above, before the decks: BNE_RAIL_ROAD_FIT)
            (rmesh, rail_decks), rail_props = rail_early, rail_early_props
        else:
            rmesh, rail_decks = railways.tile_mesh(anchor.frame, tx, ty,
                                     [cell_fn(k) for k in roadsmod.cells_of_tile(anchor.frame, tx, ty, railways.REACH_M)],
                                     railways.point_ground(anchor.frame, elev, (aid, anchor.lat, anchor.lon)),
                                     far_ground=railways.point_ground(
                                         anchor.frame,
                                         lambda la, lo: self.ground(anchor.frame, la, lo, self.dem.sample(la, lo, zoom)),
                                         ("raw", aid, anchor.lat, anchor.lon)),
                                     return_decks=True, load=cell_fn,
                                     bed_elev=getattr(getattr(self, "plan_store", None), "elev", None), furniture=rail_props,
                                     under=((lambda xy: buildingsmod._under_bridges(_bridge_fps, xy))
                                            if _bridge_fps else None), records=rail_rec)
        if rail_props:
            props = (props or []) + rail_props
        bld = None
        garage_sound = ()
        oil_wells = []
        custom_entries = []             # the tile's baked 3dmr.eu / local models (roads.write_tile's "b3dmr")
        if self.buildings:
            import oilwells
            _baked_entries, _baked_radii = [], []
            if _custom and self.out_dir and self.vfs_dir:
                _baked_entries, _baked_radii, _boxes = buildingsmod.custom_models(
                    anchor.frame, _custom, elev, self.out_dir, self.vfs_dir, road_ends=_bridge_ends,
                    items=items, origin=(x0, y0),
                    roads=buildingsmod.model_roads(anchor.frame, self.mapdata, elev, urban, self.road_widths,
                                                   self.left_hand(anchor)))
                custom_entries = _baked_entries
            bld, _ = buildingsmod.road_tile(anchor.frame, tx, ty, self.mapdata, elev, None, None,
                                            items, entries=_baked_entries, radii=_baked_radii)
            garage_sound = buildingsmod.garage_sound_boxes(items, *roadsmod.tile_bbox(tx, ty)[:2],
                                                           roadsmod.SOUND_GARAGE)
            oil_wells = oilwells.tile_wells(anchor.frame, tx, ty, elev)     # (the mod's pump jacks)
            import powerlines
            powerlines.tile_lines(anchor.frame, tx, ty, self.mapdata, elev, props, wires,
                                  clearance=clearance[0] if clearance else None)    # high-voltage lines
            import fences
            try:
                props.extend(fences.rows(anchor.frame, infra_fn, box, elev, decks=[
                    {"n": np.column_stack((xy, z)), "w": spec.width} for _f, spec, xy, z, _l in deck_parts] + rail_decks,
                    roads=near_roads, french=frontage_country == "FR", gate_clearance=bounds.clearance,
                    french_data=bounds.french))
            except Exception as ex:
                log.warning("fences: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
            import picnic
            land_fn = lambda key: self.mapdata.cell(key, layers=("land_use",), kind="demand").layers.get("land_use")
            bld_fn = lambda key: self.mapdata.cell(key, layers=("buildings",), kind="demand").layers.get("buildings")
            osm, pend = getattr(self.mapdata, "picnic_osm", None), []
            try:
                props.extend(picnic.rows(anchor.frame, infra_fn, land_fn, box, elev, picnic.osm_fn(osm, pend),
                                         bld_fn))
            except Exception as ex:
                log.warning("picnic: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
            import localpoi
            if localpoi.enabled():
                try:
                    props.extend(localpoi.rows(
                        anchor.frame, infra_fn, land_fn, box, elev, picnic.osm_fn(osm, pend), bld_fn,
                        clearance=clearance[0] if clearance else None, country=self.country(anchor),
                        roads_fn=lambda key: self.mapdata.cell(key, layers=("roads",), kind="demand").layers.get("roads"),
                        urban=urban, widths=self.road_widths, left_hand=self.left_hand(anchor)))
                except Exception as ex:
                    log.warning("local pois: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
            picnic.pending_fault(pend)      # (cells still being read: the tile's scope short, tq532)
            import busfurniture
            import shelters
            try:                        # (not under a bus station's roof, nor in its bays: it has its own)
                props.extend(busfurniture.clear_of_stations(
                    shelters.rows(anchor.frame, infra_fn, box, elev, near_roads, lambda k: self.mapdata.cell(
                        k, layers=("roads",), kind="demand").layers.get("roads"), country=self.country(anchor)),
                    anchor.frame, self.mapdata, box))
            except Exception as ex:
                log.warning("shelters: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
            import fast
            import areaprops as places
            try:       # (mapped benches, bins, hydrants ...: furniture.place's guessed ones give way to them)
                mapped = {}
                srows = places.street_rows(anchor.frame, box, self.mapdata, elev, near_roads, self.country(anchor),
                                           mapped_out=mapped)
                props[:] = places.drop_inferred(props, mapped)
                props.extend(srows)
            except fast.NativeMissing:
                raise
            except Exception as ex:
                log.warning("street furniture: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
            try:       # (tall buildings' obstruction lights, long tunnels' jet fans)
                props.extend(places.warning_rows(items, x0, y0))
                props.extend(places.tunnel_fan_rows(chunks))
            except fast.NativeMissing:
                raise
            except Exception as ex:
                log.warning("lights and fans: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
            try:       # (solar farms, container terminals, marinas, trailer parks, construction sites)
                props.extend(places.tile_rows(anchor.frame, box, self.mapdata, elev, near_roads, self.country(anchor),
                                              clearance=clearance[0] if clearance else None))
            except fast.NativeMissing:
                raise
            except Exception as ex:
                log.warning("places: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
            try:
                props[:] = busfurniture.drop_stock_lamps(props, anchor.frame, self.mapdata, box, wires)
                props.extend(busfurniture.rows(anchor.frame, self.mapdata, box, elev, poleprofiles.lamp_country_selector(
                    Server.pole_profile(self, anchor), anchor.frame), props))   # benches, bins, lamps at bus stations
            except Exception as ex:
                log.warning("bus station furniture: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
            try:
                import railstationprops
                props.extend(railstationprops.rows(anchor.frame, self.mapdata, box, elev, poleprofiles.lamp_country_selector(
                    Server.pole_profile(self, anchor), anchor.frame)))
            except Exception as ex:
                log.warning("rail station furniture: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
            import industry
            garage_sound = (garage_sound + industry.refinery_sound_rows(anchor.frame, tx, ty, self.mapdata, elev)
                            + industry.power_plant_sound_rows(anchor.frame, tx, ty, self.mapdata, elev))
        import windturbines
        turbine_rows = windturbines.tile_turbines(
            anchor.frame, tx, ty, elev,
            windturbines.worldcover_built_fn(self.mapdata) if self.mapdata is not None else None)
        if self.mapdata is not None:
            import golf
            try:
                land_fn = lambda key: self.mapdata.cell(key, layers=("land_use",), kind="demand").layers.get("land_use")
                flag_rows = golf.rows(anchor.frame, land_fn, box, elev)
                if flag_rows:
                    props = (props or []) + flag_rows
            except Exception as ex:
                log.warning("golf: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        import radars
        radar_props, speed_traps = radars.tile_rows(anchor.frame, box, self.mapdata, elev, self.road_widths, urban)
        if radar_props:
            props = (props or []) + radar_props
        if items is not None and standalone_enabled:
            import pathlayout
            import pedestrianlighting
            layout = pathlayout.parts(anchor.frame, box, cells, urban, self.road_widths)
            path_parts = standalonepaths.surface_parts(layout)
            props.extend(pedestrianlighting.tile_rows(layout, cells, anchor.frame, box, self.mapdata, drawn,
                props, mapped_lamps, rings, clearance[0] if clearance else None, near_roads,
                poleprofiles.lamp_country_selector(Server.pole_profile(self, anchor), anchor.frame)))
        import racedig              # (BNE_RACEWAY_DIG: no prop, pole or wire end on a racetrack's band)
        racedig.tile_clear(anchor.frame, cells, props, wires, elev, self.mapdata)
        return roadsmod.write_tile(self.out_dir, self.vfs_dir, aid, tx, ty, chunks, walks if self.sidewalks else None,
                                   mesh, dmesh, bld, standalonepaths.finish_props(
                                       props, anchor.frame, box, cells, urban, self.road_widths, path_parts=path_parts),
                                   wires, park, tunnel_mesh=tmesh, fuel=fuel,
                                   rail_mesh=rmesh, guardrail_rows=guardrail_rows, garage_sound=garage_sound,
                                   custom_entries=custom_entries, signs=signs, wells=oil_wells, bld_none=bool(self.buildings),
                                   barrier_mesh=barrier_mesh, barrier_chunks=barrier_chunks,
                                   bus_col=blockworker._station_collision(anchor.frame, box, elev, self.mapdata)
                                   if self.buildings else None,
                                   turbines=turbine_rows, towns=town_faces,
                                   walk_ground=lambda x, y: roadmeshmod.drawn_ground(
                                       anchor.frame, drawn, np.c_[x, y], self.anchor_q(anchor)),
                                   speed_traps=speed_traps, boundary_meshes=bounds.meshes, hedge_props=bounds.hedges)

    def set_dej(self, on):
        """The settings page's German junction signs switch (message german_junctions): True when it changed (the road
        tiles and the sign tiles are then sent again, as the gas stations' and the direction signs' are)."""
        on = bool(on)
        changed = on != self.dej_on
        self.dej_on = on
        if changed:
            log.info("German junction signs %s (settings)", "on" if on else "off")
        return changed

    def towns_enabled(self):
        """Whether the town signs are built (townentry.enabled: the settings page's Town signs, BNE_TOWNSIGNS), and
        with them the speed-limit signs without Germany's general limits: only with the buildings, the road tiles'
        props that carry the signs (Codex on PR #892: with --buildings off neither the Ortstafel nor the 50 stood).
        Called as Server.towns_enabled(self), as pole_profile (the tests' servers are namespaces)."""
        return townentrymod.enabled(self.towns_on) and bool(self.buildings)

    def wear_tier(self):
        """The road wear's tier the road tiles are built with (roadwear.tier_of of the settings page's Road detail).
        Called as Server.wear_tier(self) (the tests' servers are namespaces)."""
        return roadwear.tier_of(getattr(self, "road_wear", None))

    def wear_arg(self, tile=None, local_skin=True, delivery=False):
        """The road tiles' wear argument (roadwear.py): the tier and the season mode of the imagery (the fallen leaves:
        roadwear.fall_of). Called as Server.wear_arg(self). tile: the road geotile (gx, gy) a skin is built for (the
        local road state, roadstate.py: its own winter part; without a tile, none)."""
        im = getattr(self, "imagery", None)
        season = getattr(im, "season_mode", getattr(self, "season_mode", "off"))
        out = {"tier": Server.wear_tier(self), "season": season or "off"}
        # (winter W3: the road skins' winter part, snowroad.skin_key; roadwear.wear_key never reads it)
        rstate = getattr(self, "roadstate", None)
        if rstate is not None and tile is not None:
            out["isolate_skin"] = True
        if rstate is not None and local_skin:
            if tile is not None:
                part, shown, complete = rstate.skin_parts(*tile)
                out["local_skin"] = True
                if part:
                    out["snow"] = part
                if not complete:
                    out["road_state_complete"] = False
                if not complete or (delivery and shown != part):
                    out["display_snow"] = shown
            return out
        svc = getattr(self, "snow", None)
        rs = getattr(svc, "road_snow", None) if svc is not None else None
        if rs:
            out["snow"] = dict(rs)
        return out

    def set_road_wear(self, value):
        """The settings page's Road detail (message road_wear {value: 'off' / 'basic' / 'full'}): True when the tier
        changed (the road tiles are then sent again)."""
        before = Server.wear_tier(self)
        self.road_wear = value
        changed = Server.wear_tier(self) != before
        if changed:
            log.info("road wear tier %d (settings)", Server.wear_tier(self))
        return changed

    def set_towns(self, on):
        """The settings page's Town signs switch (message town_signs): True when it changed (the road tiles and the
        sign tiles are then sent again, as the gas stations' and the direction signs' are)."""
        on = bool(on)
        changed = on != self.towns_on
        self.towns_on = on
        if changed:
            log.info("town signs %s (settings)", "on" if on else "off")
        return changed

    def set_dirs(self, on):
        """The settings page's Direction signs switch (message direction_signs): True when it changed."""
        on = bool(on)
        changed = on != self.dirs_on
        self.dirs_on = on
        return changed

    def set_rsigns(self, on):
        """The settings page's Road signs switch (message road_signs): True when it changed."""
        on = bool(on)
        changed = on != self.rsigns_on
        self.rsigns_on = on
        return changed

    def set_gas_stations(self, on):
        """The settings page's "Gas stations" switch (the mod's gas_stations; the user, 2026-10-23: off saves their
        cost on a small machine): stations laid out, pads painted and the region's shapes named only while on, never
        on without --gas-stations on. Returns whether it changed (the road tiles are then sent again)."""
        on = bool(on) and self.gas_allowed
        if on == self.gas_stations:
            return False
        self.gas_stations = on
        if self.surface is not None and hasattr(self.surface, "gas_pads"):
            self.surface.gas_pads = on
            self.surface.clear_fuel_pads()
        self.pads_stale()               # (the blocks' photos again: with or without their forecourts)
        log.info("gas stations %s (settings)", "on" if on else "off")
        return True

    def live_busy(self):
        """The live world has work in flight: a worker pool's jobs (blocks, far tiles, road tiles, far buildings), or
        a player's loading line not full. The saved areas' downloads (areas.py) wait meanwhile."""
        pools = [self.road_pool, self.far_bld_pool, getattr(self.far_pool, "local", self.far_pool)]
        pools += [bp for bp, _ in self.block_pools]
        if poolsmod.busy(pools):        # (every pool's count in one step: pools.py rule 1)
            return True
        for c in list(self.connections):
            counts = getattr(c, "progress_sent", None)
            # (the (done, wanted) pairs only: send_progress's counts end with the downloads [in flight, MB, MB/s]
            # since the loading line shows them, and unpacking that as a pair raised ValueError here, every minute,
            # so the saved areas never downloaded)
            if counts and any(len(p) == 2 and p[0] < p[1] for p in counts):
                return True
        return False

    def driving(self):
        """A player is moving (faster than a walk): the saved areas' downloads run at areas.DUTY_DRIVE."""
        return any(math.hypot(*getattr(c, "vel", (0.0, 0.0))) > 2.0 for c in list(self.connections))

    def areas_message(self, result=None):
        """The 'areas' message (areas.Areas.message; result: the answer to an area_add)."""
        m = {"type": "areas", **self.areas.message()}
        if result is not None:
            m["result"] = result
        return m

    def world_signature(self):
        """The settings the revisit cache's items are built with ({name: value}; the parts of the revisit keys that
        are the player's settings or the data's versions, not the place): a sidecar row (revisit.sig, written where
        the item is kept: blockworker, plancache) is "current" when its code_key is this server's and each setting
        it names has the value given here (the map's cache view, covermap.py). One function: a new setting that
        changes what is built goes into its revisit key, its store site's revisit.sig and here, under the same name.
        Per-anchor parts (the height quantum, country, lamp rules, driving side) are the place's, not settings."""
        from cliffsettings import SETTINGS as cliff_settings
        im = self.imagery
        md = self.mapdata.versions() if self.mapdata is not None and hasattr(self.mapdata, "versions") else None
        return {
            # road tiles (blockworker._roads_tile_cached)
            "sidewalks": bool(self.sidewalks),
            "lift": float(DETAIL_ROAD_LIFT if self.near_visual == "detail" else 0.0),
            "buildings": bool(self.buildings),
            **cliff_settings.cache_options,
            "gas_stations": bool(self.gas_stations),
            "pole_profile": Server.pole_profile(self),
            "de_junctions": designsmod.enabled(self.dej_on),
            "towns_on": Server.towns_enabled(self),
            "road_wear": Server.wear_tier(self),
            # every kind: the map data's versions (Overture release, layer versions, the weekly rail / lane builds)
            "md": md,
            # far tiles' geometry and texture (blockworker._far_key, far_tile): the layout (quality: cells, texture px)
            "layout": repr(self.layout),
            "chain": tuple(s.name for s in im.chain) if im is not None else None,
            "tone": self.tone,
            "leaf_on": getattr(im, "leaf_on", None),
            "season_mode": getattr(im, "season_mode", None),
            **({"winter": True} if snowcovermod.ON else {}),     # (BNE_WINTER; the snow itself: a spec in each key)
            # road plans (plancache.for_grader's signature)
            "plans": f"w{int(self.road_widths is not None)}s{int(self.sea is not None)}",
        }

    def set_base_px(self, px):
        """The ground photo's size (px) the mod's terrain texture set has (its graphics setting groundPhoto, applied at
        a level's start: the 'graphics' message's photoPx); one of BASE_SIZES, else nothing changes. The blocks built
        at another size get their photo again (base_stale: base_refresh sends it), the next ones are made at it.
        Returns whether it changed."""
        try:
            px = int(px)
        except (TypeError, ValueError):
            return False
        if px not in BASE_SIZES or px == self.base_px:
            return False
        self.base_px = px
        if getattr(self, "wet_lock", None) is not None and px not in self.wet_ready:
            # (the wet look's packs at this size, off the event loop; the mod keeps the terrain dry until then)
            threading.Thread(target=terrainprefill.prefill, args=self.ground_dirs, daemon=True, name="wetpacks",
                             kwargs=dict(active_px=px, on_wet_ready=self.wet_packs_ready, only_wet=True)).start()
        if self.near_visual == "detail":
            self.base_stale.update(k for k in self.hm if k[0] in self.anchors)
        log.info("ground photo %d px (settings)", px)
        return True

    def _osm_tags_warm(self):
        """Thread: the OSM road tag shards' manifest and archive head read at the start (MapData.osm_tags_warm)."""
        try:
            self.mapdata.osm_tags_warm()
        except Exception as e:      # (the first cell reads them, or the Layercake file stands in)
            log.info("osm tags: the shards' head: %s: %s", type(e).__name__, e)

    def _osm_fuel_warm(self, sleep=time.sleep):
        """Worker thread: the OSM fuel file's index read at the start, tried again every OSM_FUEL_WARM_WAIT_S when the
        host turns it away (in game, 2026-10-29: "busy, prefetch dropped", "bucket low" while the start's road tags
        took both slots), up to OSM_FUEL_WARM_TRIES times (then the first cell reads it)."""
        for i in range(OSM_FUEL_WARM_TRIES):
            try:
                t0 = time.perf_counter()
                self.mapdata.osm_fuel_warm()
                log.info("osm fuel: the file's index read in %.1f s", time.perf_counter() - t0)
                return
            except Exception as e:
                log.info("osm fuel: the file's index (try %d): %s: %s", i + 1, type(e).__name__, e)
                if i + 1 < OSM_FUEL_WARM_TRIES:
                    sleep(OSM_FUEL_WARM_WAIT_S)

    def osm_fuel_want(self, conn, aid, tiles):
        """The OpenStreetMap fuel cells of road tiles of anchor aid (tx, ty), or of road geotiles (gx, gy) when conn's
        tracker is roads.GeoTracker (their stations' reach: osm_fuel_cells), fetched in the background, each once; one
        with stations that comes after conn sent a tile it reaches has that tile built again (osm_fuel_tiles,
        roads.Tracker.again / GeoTracker.again)."""
        anchor = self.anchors.get(aid)
        if self.osm_fuel is None or anchor is None or not self.gas_stations:
            return
        geo = getattr(getattr(conn, "roads", None), "geo", False)
        loop = asyncio.get_running_loop()
        for t in tiles:
            for key in self.fuel_cells(aid, anchor.frame, t, geo):
                k = str(key)
                if k in self.osm_fuel_done:
                    continue
                waiting = self.osm_fuel_wait.get(k)
                if waiting is not None:
                    waiting.add((conn, aid))
                    continue
                self.osm_fuel_wait[k] = {(conn, aid)}
                fut = self.osm_fuel.submit(self._osm_fuel_cell, key)
                fut.add_done_callback(lambda f, k=k, key=key: loop.call_soon_threadsafe(self._osm_fuel_got, k, key, f))

    def _osm_fuel_cell(self, key):
        """Worker thread: the cell's OSM fuel stations, from the disk when fetched before."""
        rows = self.mapdata.osm_fuel_cached(key)
        if rows is not None:
            return rows, False
        t0 = time.perf_counter()
        rows = self.mapdata.osm_fuel_fetch(key)
        log.debug("osm fuel: cell %s, %d stations in %.2f s", key, len(rows), time.perf_counter() - t0)
        return rows, True

    FUEL_CELLS_MAX = 20000

    def fuel_cells(self, aid, frame, tile, geo):
        """osm_fuel_cells of a road tile, memoised: every pose asked them for all the tiles round the car, each a
        conversion to lat/lon on the event loop (a 4.1 s 'event loop stalled' in geotiles.enu_to_geodetic < ...
        osm_fuel_want < on_pose, 2026-11-14). A geotile's cells are the same for every anchor; an anchor tile's are its
        anchor's."""
        memo = self.__dict__.setdefault("_fuel_cells", {})
        mk = (bool(geo), None if geo else aid, tuple(tile))
        got = memo.get(mk)
        if got is None:
            if len(memo) >= self.FUEL_CELLS_MAX:
                memo.clear()
            got = memo[mk] = tuple(osm_fuel_cells(frame, tile, geo))
        return got

    def _osm_fuel_got(self, k, key, fut):
        waiting = self.osm_fuel_wait.pop(k, set())
        try:
            rows, fetched = fut.result()
        except Exception as e:          # (asked again with the next pose that wants it)
            log.debug("osm fuel: cell %s: %s: %s", k, type(e).__name__, e)
            return
        self.osm_fuel_done.add(k)
        if not rows or not fetched:     # (a cell from the disk was there when its tiles were built)
            return
        for conn, aid in waiting:
            anchor = self.anchors.get(aid)
            roads = getattr(conn, "roads", None)
            geo = getattr(roads, "geo", False)
            # (a geotile's content is the connection's, whatever the anchor: dev's geotiles, kept by the mod across
            # anchors; an anchor's road tiles only while it is the tracker's)
            if anchor is not None and roads is not None and (geo or roads.aid == aid):
                k_ = str(key)
                candidates = roads.sent | roads.building if geo else roads.sent
                again = {t for t in candidates if any(str(c) == k_ for c in self.fuel_cells(aid, anchor.frame, t, geo))}
                if again:
                    log.info("osm fuel: cell %s brought %d stations: road tiles %s again", k, len(rows), sorted(again))
                    roads.again(again)
                    if jobtrace.ON:     # (BNGE_JOBTRACE: tiles built again, and why)
                        jobtrace.emit("invalidate", cause="fuel", n=len(again), geo=bool(geo))

    def keep_fuel_pads(self, pads):
        """Keep the road tile's pads and refresh the material layers of the affected blocks."""
        if pads and self.surface is not None and hasattr(self.surface, "add_fuel_pads"):
            new = self.surface.add_fuel_pads(pads)
            if new:
                self.pads_stale(new)

    def keep_fuel_tried(self, tried):
        """A road tile's report of which stations it laid out (gasstations.tile_sites tried) into the station finder's
        index: a listing the world built nothing for leaves the map (the user, 2026-11-09). Worker threads."""
        idx = getattr(self, "stations", None)
        if tried and idx is not None:
            try:
                idx.mark(tried)
            except Exception as e:      # (the finder's bookkeeping never costs a tile)
                log.debug("station index: %s: %s", type(e).__name__, e)

    def pads_stale(self, items=None):
        """The built blocks whose photo was painted without these pads [(id, rings)] (every built block: None)
        marked stale, so base_refresh renders it again and sends it (block_base): the ground under the car is built
        before its road tiles bring their stations' pads (a teleport to a station showed its forecourt bare: the
        user, 2026-10-24, "No asphalt at the station"); in detail mode (the block photo) only. The same blocks are
        marked for building again (pads_rebuild: their surface layers, the asphalt and no grass, come with the block;
        Connection.pads_refresh). A block still being built (hm_stage) is marked too: its build took the pads of its
        start (after a teleport, a station's pad came 0.1 s before the block under the car was done and its lot stayed
        dirt: the user, 2026-10-27, "the gasstation lot never gets painted")."""
        self.pads_changed_at = time.monotonic()
        why = self.__dict__.setdefault("pads_why", {})      # block key -> what came (its rebuild's log line)
        h = self.layout.block * heightmap.SQUARE / 2
        for key in list(self.hm) + list(self.hm_stage):
            anchor = self.anchors.get(key[0])
            if anchor is None:
                continue
            _, cx, cy = key
            affected = None if items is None else [
                sid for sid, rings in items
                if any(self._ring_meets(anchor, ring, cx - h, cy - h, cx + h, cy + h) for ring in rings)]
            if affected is None or affected:
                self.pads_rebuild.add(key)
                why.setdefault(key, set()).update(["the pad switches changed"] if affected is None else
                                                  [Server.pad_kind(sid) for sid in affected])
                if self.near_visual == "detail" and (affected is None or any(
                        not sid.startswith(surfacemod.FRONTAGE_PAD_PREFIX) for sid in affected)):
                    self.base_stale.add(key)

    @staticmethod
    def pad_kind(sid):
        """What pad sid is, for a rebuild's log line: a bus station's yard levels the ground, the others are paint."""
        return ("bus station yard" if sid.startswith("bus:") else
                "paved frontage" if sid.startswith(surfacemod.FRONTAGE_PAD_PREFIX) else "gas station pad")

    @staticmethod
    def _ring_meets(anchor, ring, x0, y0, x1, y1):
        la, lo = ring
        e, n, _ = anchor.frame.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(len(la)))
        e, n = np.asarray(e), np.asarray(n)
        return bool(e.max() >= x0 and e.min() <= x1 and n.max() >= y0 and n.min() <= y1)

    def block_fuel_pads(self, anchor, cx, cy, size):
        """Fuel and frontage footprints around a block, for the worker's material layers."""
        if self.surface is None or not hasattr(self.surface, "frontage_pad_items"):
            return []
        h = size / 2 + 64.0
        la, lo, _ = anchor.frame.enu_to_geodetic(np.array([cx - h, cx + h]), np.array([cy - h, cy + h]), np.zeros(2))
        return self.surface.fuel_pad_items(la, lo) + self.surface.frontage_pad_items(la, lo)

    def ground_z_at(self, anchor, e, n):
        """The ground's height (the frame's up) at (e, n) of anchor's frame, from the elevation data (not graded: the
        mod sets the car down on the collision there)."""
        la, lo, _ = anchor.frame.enu_to_geodetic(e, n, 0.0)
        la, lo = float(la), float(lo)
        z = self.ground(anchor.frame, la, lo, float(self.dem.sample(la, lo, anchor.hm_zoom)))
        return round(float(anchor.frame.geodetic_to_enu(la, lo, z)[2]), 3)

    def _plan_elev(self, la, lo):
        """The road plans' ground: the DEM at grading.PROFILE_ZOOM with the tunnels' lids (tunnellids)."""
        z = self.dem.sample(la, lo, gradingmod.PROFILE_ZOOM)
        import embankfield
        emb = embankfield.of(self)        # (M5 round 8: a road's embankment, blockworker.plan_elev's)
        if emb is not None:
            z = emb.apply(la, lo, z)
        return self.lids.apply(la, lo, z) if getattr(self, "lids", None) is not None else z

    def ground(self, frame, la, lo, z, grader=None, yards=True, airports=True):
        """blockworker.ground here: runways graded in, the sea floor carved, the land off the roads roughened (off the
        built roads' sides with grader, the Grader that grades it after this); yards=False, airports=False: the bus
        stations' yards and the airports left out (the tunnels' raw ground, as blockworker.ground's)."""
        z = np.asarray(z, np.float64) + gradingmod.terrain_bumps(np.asarray(la, np.float64), np.asarray(lo, np.float64),
                                                                 grader)
        air = blockworker.airports_of(self) if airports else None     # (none inside blockworker.airport_free)
        if air is not None:
            z = air.apply(la, lo, z)
        if getattr(self, "lids", None) is not None:
            z = self.lids.apply(la, lo, z)
        if yards:
            z = blockworker._level_yards_of(self, z, la, lo)
        if self.sea is not None:
            z = self.sea.carve(la, lo, z)
        return z

    def grader_for(self, anchor):
        """The anchor's grading.Grader (--grading on), else None."""
        if not self.grading:
            return None
        with self.grader_lock:
            if anchor.grader is None:
                # (every anchor's view of one store: the plans are the planning regions', whatever the anchor)
                if getattr(self, "plan_store", None) is None:
                    self.plan_store = gradingmod.PlanStore(
                        self.mapdata, self._plan_elev if getattr(self, "lids", None) is not None
                        else (lambda la, lo: self.dem.sample(la, lo, gradingmod.PROFILE_ZOOM)), self.road_widths)
                    if PLAN_ELSEWHERE and getattr(self, "plan_elsewhere", None) is not None:
                        self.plan_store.delegate = self.plan_elsewhere
                # (plan_elsewhere: an anchor for the worker's store settings)
                self._plan_anchor = tuple(getattr(anchor, n, None) for n in ("id", "lat", "lon"))
                grader = gradingmod.Grader(anchor.frame, self.mapdata, self.plan_store.elev, self.road_widths,
                                          store=self.plan_store)
                grader.wet = self.sea.depth if self.sea is not None else None    # (no dams: underwater tunnels)
                grader.water = self.sea.water if self.sea is not None else None
                grader.tunnel_raw = lambda la, lo: self.ground(None, la, lo,
                    self.dem.sample(la, lo, gradingmod.PROFILE_ZOOM), yards=False, airports=False)
                grader.dem = self.dem                # (its urgent lane: _plan_missing)
                grader.shared = plancachemod.for_grader(self.cache_dir, grader, self.road_widths, grader.wet)
                anchor.grader = grader       # publish only after a pinned bundle passed compatibility checks
            return anchor.grader

    def plan_elsewhere(self, key):
        """grading.PlanStore.delegate of this process: cell key's plans made by the prefetch lane's block process
        (blockworker.plan_cell; its own interpreter, the plans read back from the run's plan cache), waited for here.
        False when there is no such process (a lean tier's one block process builds the requested blocks: the cell is
        planned here as before) or it could not."""
        bp = getattr(self, "block_pools", None) or ()
        at = getattr(self, "_plan_anchor", None)
        if at is None or at[0] is None or len(bp) <= LANE_PREFETCH or bp[LANE_PREFETCH][0] is bp[LANE_REQUEST][0]:
            return False
        fut = bp[LANE_PREFETCH][0].submit(blockworker.plan_cell, at[0], at[1], at[2],
                                          (int(key[0]), int(key[1]), int(key[2])))
        sched = v2host.active()
        if sched is not None:       # (BNE_V2_HOST: no slot held meanwhile; the plan inherits this job's urgency)
            return bool(sched.wait(fut, PLAN_ELSEWHERE_S))
        return bool(fut.result(timeout=PLAN_ELSEWHERE_S))

    def plan_first(self, anchor, cx, cy):
        """A teleport's first block's map cells planned from the request on, each in a worker process of its own
        (blockworker.plan_first): the prefetch lane's block processes first, then the road tiles' (idle until the
        anchor is committed, and their first tiles wait for these plans anyway). The graded block's process planned
        all of them itself, once the provisional block was out, on one interpreter lock: 4 cells' 23 CPU-s took it
        20 s of a cold Fells Point visit's 30 s while the other processes waited for them (2026-11-13). It and the
        road tiles read the plans from the run's plan cache (plancache claim: they wait for the cell's planner). A
        cell no process is free for is planned by the block's process as before. BNE_FIRST_FANOUT=off: none.
        Returns the cells tried (as before); logs once a call which gate kept them (_first_fanout_closed), or how many
        were submitted (tq420 S0: the gate was silent, and is closed by default since sharing_machine went off)."""
        if not FIRST_FANOUT:
            return _first_fanout_closed(anchor, "switch_off")
        if not self.grading:
            return _first_fanout_closed(anchor, "no_grading")
        if not os.environ.get(plancachemod.RUN_ENV):
            return _first_fanout_closed(anchor, "no_run")
        bp = self.block_pools
        lanes = []                  # (pool, processes)
        if len(bp) > LANE_PREFETCH and bp[LANE_PREFETCH][0] is not bp[LANE_REQUEST][0]:
            lanes.append((bp[LANE_PREFETCH][0], int(getattr(bp[LANE_PREFETCH][0], "workers", 1) or 1)))
        if self.road_pool is not None:
            lanes.append((self.road_pool, int(getattr(self.road_pool, "workers", 1) or 1)))
        if not lanes:
            return _first_fanout_closed(anchor, "no_lanes")
        # (not on a machine whose server has few threads: the cells' planners would only take them from the provisional
        # block, which starts now too. A Steam Deck's server on 4 threads: the provisional block 1.1 s later
        # (9.4 for 8.3 s) in two pairs, the graded one no sooner, 2026-11-13. Its road stages are shared all the same)
        cpus = server_threads()
        if cpus < FIRST_FANOUT_CPUS:
            return _first_fanout_closed(anchor, "few_cpus", cpus, len(lanes))
        if not sharing_machine():
            return _first_fanout_closed(anchor, "sharing_off", cpus, len(lanes))
        half = self.layout.block * heightmap.SQUARE / 2
        keys = blockworker.first_cells(anchor.lat, anchor.lon, cx, cy, half)
        # (not more at once than half of those threads: the provisional block and the far field start now too)
        room = max(1, cpus // 2)
        n = sent = 0
        for pool, procs in lanes:
            for _ in range(procs):
                if n >= len(keys) or n >= room:
                    break
                k = keys[n]
                n += 1
                try:
                    fut = pool.submit(blockworker.plan_first, anchor.id, anchor.lat, anchor.lon,
                                      (int(k[0]), int(k[1]), int(k[2])), self.out_dir)
                    fut.add_done_callback(lambda f: f.cancelled() or f.exception())    # (its plans are read from disk)
                    sent += 1
                except Exception as e:      # (the block's process plans it)
                    log.debug("first block's cell %s not handed out: %s: %s", k, type(e).__name__, e)
        # (n: the cells tried, the return as before; sent: the submissions that went through. A worker can still skip a
        # cell another process planned or is planning: blockworker.plan_first)
        log.info("anchor %d: first block's cells: %d of %d attempted, %d handed to worker processes (gate open, cpus %d, "
                 "lanes %d)", anchor.id, n, len(keys), sent, cpus, len(lanes))
        return n

    def first_ground_begin(self, anchor, cx, cy):
        """A teleport's first block asked for: the near and far jobs yield to its graded block from now on
        (firstground.py; BNE_FIRST_GROUND). With other players here only this anchor's own jobs do."""
        if not firstgroundmod.ON:
            return
        try:
            cells = blockworker.first_cells(anchor.lat, anchor.lon, cx, cy, self.layout.block * heightmap.SQUARE / 2)
        except Exception as e:      # (the cells ahead are not narrowed then)
            log.debug("first ground: cells: %s: %s", type(e).__name__, e)
            cells = None
        # (solo asked at every look: a player joining in the middle of the hold is not held by it)
        firstgroundmod.GATE.begin(anchor.id, solo=lambda: len(self.connections) <= 1, cells=cells)
        log.info("anchor %s: first ground first (threads %d)", anchor.id, server_threads())

    def warm_roads(self, anchor, x, y, vx, vy, tree=None, first=None):
        """Queue the road plans of the cells the physics block will cover along the player's straight path
        (WARM_STEPS_S; the block's half width + the grading pad), then those within WARM_AROUND. tree: the car's
        time-to-reach tree (reach.Tree): along its most probable path instead. first: map cells (z, x, y) of the
        bridge-ahead lane's tiles (Connection.bridge_lane): those of them already listed move up to just after the car's
        own (the first point's) cells; none is added (only the order of the same plans changes)."""
        g = self.grader_for(anchor)
        if g is None:
            return
        reach = self.layout.block * heightmap.SQUARE / 2 + gradingmod.T_MAX + 40.0
        keys = []
        v = math.hypot(vx, vy)
        steps = [max(t, m / v) if v > 1.0 else t for t, m in zip(WARM_STEPS_S, WARM_STEPS_MIN_M)]
        ahead = tree.points_at(steps) if tree is not None else \
            [(x + vx * t, y + vy * t) for t in steps]
        n_own = None                    # (keys of the first point: the car's own cells)
        for (px, py), r in [(p, reach) for p in ahead] + [((x, y), WARM_AROUND)]:
            la, lo, _ = anchor.frame.enu_to_geodetic(px, py, 0.0)
            la, lo = float(la), float(lo)
            dlat = r / 111320.0
            dlon = r / (111320.0 * max(0.05, dmath.cos(math.radians(la))))
            near = mapcells.cells_for_bbox(la - dlat, lo - dlon, la + dlat, lo + dlon)
            if r == WARM_AROUND:        # (the ring: nearest first, behind the car later; not the grid's order)
                near = sorted(near, key=lambda k: warm_cell_key(anchor.frame, k, x, y, vx, vy))
            for k in near:
                if k not in keys:
                    keys.append(k)
            if n_own is None:
                n_own = len(keys)
        if first and n_own is not None:
            keys = warm_first(keys, n_own, first)
        import roadz        # (their lidar read ahead, nearest the player first: no plan waits for it, roadz.prefetch)
        prov = roadz.PROVIDER
        if prov is not None and roadz.PREFETCH_ON:
            try:
                prov.prefetch([k for k in keys if prov.lidar_wanted(k)], Server.late_focus(self, anchor, x, y))
            except Exception as e:      # (only the head start is lost)
                log.debug("lidar prefetch: %s: %s", type(e).__name__, e)
        # (the prefetch lane's process plans them; the requested blocks' process, while it builds a block, only reads
        # the planned ones into its memory, WARM_SPLIT: its own warm thread planned every cell round the player beside a first visit's
        # graded block, under one interpreter lock: 21 cells' plans, ~30 CPU-s, in the process whose block and whose
        # road tiles waited for 4 of them, the prefetch lane's process beside it planning none; York PA, 2026-11-12)
        # (first ground first: while the anchor's graded first block is awaited, that block's own cells only)
        keys = firstgroundmod.GATE.warm_keys(anchor.id, keys)
        bp = self.block_pools
        split = WARM_SPLIT and len(bp) > LANE_PREFETCH and bp[LANE_PREFETCH][0] is not bp[LANE_REQUEST][0]
        for lane, (_, q) in {id(q_): (n_, (p_, q_)) for n_, (p_, q_) in enumerate(self.block_pools)}.values():
            try:
                q.put_nowait((anchor.id, anchor.lat, anchor.lon, keys, split and lane == LANE_REQUEST))
            except Exception as e:      # a full / closed queue only costs the lookahead
                log.debug("road plans ahead: %s", e)
        if self.road_pool is not None:      # road tiles plan in their processes: this one needs none ahead
            return
        with self.warm_cv:
            self.warm_want = [(g, k) for k in keys]
            if self.warm_thread is None:
                self.warm_thread = threading.Thread(target=self._warm_loop, name="roads-ahead", daemon=True)
                self.warm_thread.start()
            self.warm_cv.notify()

    def decisions_prefetch(self, lat, lon):
        """The shared decision archives' blocks round a new place (decisions.py: road plans and cell facts built and
        signed by the project's builder for this version) downloaded while its first block starts."""
        import decisions
        if not decisions.enabled() or self.mapdata is None or not self.grading:
            return
        t0 = time.perf_counter()
        try:
            n = decisions.prefetch_near(self.cache_dir, self.mapdata.versions(), lat, lon)
        except Exception as e:
            log.info("decisions: prefetch: %s: %s", type(e).__name__, e)
            return
        if n:
            log.info("decisions: %d blocks round %.4f, %.4f on hand in %.2f s", n, lat, lon, time.perf_counter() - t0)

    def models_prefetch(self, lat, lon):
        """The 3dmr.eu models' positions for a new place's region (threedmr.prefetch_near) asked for in a thread of their own
        while its first block is planned: the first road tiles wait on nothing but the rest of it. (Not in ui_pool:
        two threads, and a server that hangs would hold one.) One at a time: the newest place waits for the running one,
        which leaves its remaining models, and replaces any waiting before it."""
        if not models_asked(self):
            return
        with _MODELS_LOCK:
            self._models_want = (lat, lon)
            if self.__dict__.get("_models_busy"):
                return
            self._models_busy = True
        try:
            threading.Thread(target=self._models_ahead, name="3dmr-place", daemon=True).start()
        except RuntimeError as ex:          # (no thread to be had: only the head start is lost)
            self._models_busy = False
            log.info("3dmr: ahead: %s", ex)

    def _models_ahead(self):
        """models_prefetch's thread: the place wanted last, until none is."""
        cache_dir = os.path.dirname(self.out_dir)       # (the road tiles' own: blockworker, models_dir)
        while True:
            with _MODELS_LOCK:
                at, self._models_want = self._models_want, None
                if at is None:
                    self._models_busy = False
                    return
            t0 = time.perf_counter()
            try:
                import threedmr             # (here: not on the event loop)

                def wanted(at=at):
                    want = self._models_want
                    return want is None or threedmr.same_region(want, at)
                n = threedmr.prefetch_near(*at, cache_dir, wanted=wanted) if threedmr.enabled() else 0
            except Exception as ex:
                log.info("3dmr: ahead: %s: %s", type(ex).__name__, ex)
                continue
            if n and wanted():
                log.info("3dmr: %d models round %.2f, %.2f on hand in %.2f s", n, *at, time.perf_counter() - t0)

    def bake_sync(self, anchor, x, y):
        """The data repo's baked packs near the player (bakepack.sync: road plans and cell facts made offline) fetched
        in a thread of their own, as the player moves (at most every bakepack.CHECK_S)."""
        if not BAKE_FETCH or self.mapdata is None or not self.grading or self.net is None:
            return
        import bakepack
        now = time.monotonic()
        if bakepack._sync["busy"] or now - bakepack._sync["at"] < bakepack.CHECK_S:
            return
        la, lo, _ = anchor.frame.enu_to_geodetic(x, y, 0.0)
        sig = f"w{int(self.road_widths is not None)}s{int(self.sea is not None)}"
        pool = self.__dict__.setdefault("bake_pool", ThreadPoolExecutor(1, thread_name_prefix="bake-packs"))
        pool.submit(bakepack.sync, self.cache_dir, self.net, self.mapdata, float(la), float(lo), sig)

    MODELS_LOOK_S = 2.0     # s between models_look's looks

    def models_look(self, anchor, x, y):
        """The outlines of the 3dmr models near the player asked for as they move, and again where a look ended early
        (threedmr.Ahead, a thread of its own: no road tile waits for OpenStreetMap)."""
        now = time.monotonic()
        if getattr(self, "models_ahead", None) is None or now - self.models_looked < self.MODELS_LOOK_S:
            return
        self.models_looked = now
        la, lo, _ = anchor.frame.enu_to_geodetic(x, y, 0.0)
        self.models_ahead.look(float(la), float(lo))

    def download_ahead(self, anchor, x, y, vx, vy, tree=None):
        """Fetch the elevation tiles (the blocks' zoom) and the road tiles' map cells along the player's straight
        path AHEAD_S s ahead into the disk caches (one round at a time, again every AHEAD_MOVE_M); with the car's
        time-to-reach tree (reach.Tree) along its most probable path and where its likely branches' data ends
        (ahead_points)."""
        v = math.hypot(vx, vy)
        if not AHEAD_ON or v < AHEAD_MIN_V or self.ahead_busy or self.dem is None:
            return
        last = self.ahead_last
        if last is not None and last[0] == anchor.id and math.hypot(x - last[1], y - last[2]) < AHEAD_MOVE_M:
            return
        self.ahead_last = (anchor.id, x, y)
        pts = []
        for px, py in ahead_points(x, y, vx, vy, tree):
            la, lo, _ = anchor.frame.enu_to_geodetic(px, py, 0.0)
            pts.append((float(la), float(lo)))
        reach = self.layout.block * heightmap.SQUARE / 2 + AHEAD_MARGIN_M
        zoom = anchor.hm_zoom
        layers = (AHEAD_LAYERS if self.buildings else ("roads",)) if self.mapdata is not None else ()
        self.ahead_busy = True

        def run():
            try:
                dem_n = cells_n = 0
                for la, lo in pts:
                    got, deferred = self.dem.prefetch(self.dem.keys_around(la, lo, reach, zoom))
                    dem_n += got
                    if deferred:
                        self.ahead_stats["deferred"] += 1
                        break
                jobs = []
                for la, lo in pts if layers else ():
                    dlat = reach / 111320.0
                    dlon = reach / (111320.0 * max(0.05, dmath.cos(math.radians(la))))
                    for key in mapcells.cells_for_bbox(la - dlat, lo - dlon, la + dlat, lo + dlon):
                        todo = tuple(ly for ly in layers if not self.mapdata.has(key, ly))
                        if todo and all(key != j[0] for j in jobs):
                            jobs.append((key, todo))
                # (AHEAD_CELLS cells at once, nearest first: one after another, a slow connection's round fell behind
                # the car, 48 cells in a 20 km first visit while its road tiles waited for theirs, 2026-11-04)
                if jobs and AHEAD_BATCH:
                    # (their map tiles first, in batches: neighbours' in one range read; mapdata.tiles_prefetch)
                    try:
                        self.mapdata.tiles_prefetch([(k, ly) for k, todo in jobs for ly in todo], kind="prefetch")
                    except Exception as e:      # (the cells' own reads go on without it)
                        log.debug("download ahead: tiles batch: %s: %s", type(e).__name__, e)
                if jobs:
                    from concurrent.futures import ThreadPoolExecutor
                    with ThreadPoolExecutor(AHEAD_CELLS, thread_name_prefix="download-ahead-cell") as pool:
                        for _ in pool.map(lambda j: self.mapdata.cell(j[0], layers=j[1], kind="prefetch"), jobs):
                            cells_n += 1
                self.ahead_stats["dem"] += dem_n
                self.ahead_stats["cells"] += cells_n
                if dem_n or cells_n:
                    log.info("download ahead: %d elevation tiles, %d map cells (%.0f m/s; session: %s)", dem_n,
                             cells_n, v, self.ahead_stats)
            except Exception as e:      # a refused / failed fetch only costs the lookahead
                log.debug("download ahead: %s: %s", type(e).__name__, e)
            finally:
                self.ahead_busy = False
        self.ahead_pool.submit(run)

    def warm_imagery(self, anchor, x, y, vx, vy, tree=None):
        """The lazy imagery sources (NAIP) along the player's straight path (WARM_STEPS_S), over the block's
        footprint and a margin, at the base photo's texel size: fetched before the blocks there are built. tree: the
        car's time-to-reach tree: along its most probable path instead."""
        if self.imagery is None:
            return
        reach = self.layout.block * heightmap.SQUARE / 2 + IMG_WARM_MARGIN
        pts = tree.points_at(WARM_STEPS_S) if tree is not None else [(x + vx * t, y + vy * t) for t in WARM_STEPS_S]
        self.imagery.warm(anchor.frame, pts, reach, self.layout.block * heightmap.SQUARE / BASE_RENDER_PX)

    def _warm_loop(self):
        while True:
            pacer.hold()                # (a teleport's first block first)
            with self.warm_cv:
                job = None
                while job is None:
                    job = next(((g, k) for g, k in self.warm_want if not g.planned(k)), None)
                    if job is None:
                        self.warm_cv.wait()
            try:
                t0 = time.perf_counter()
                job[0].warm(job[1])
                log.debug("road plans ahead: %s in %.2f s (%d wanted)", job[1], time.perf_counter() - t0,
                          len(self.warm_want))
            except Exception:
                log.exception("road plans ahead for %s", job[1])
                with self.warm_cv:      # not again for this pose list
                    self.warm_want = [w for w in self.warm_want if w[1] != job[1]]

    def set_abandoned(self, add=(), remove=()):
        """Anchors abandoned (add) or not any more (remove), and the file the worker processes read written (the one
        writer: a teleport's on the event loop and a preload's alike, under one lock). True when the file has them now;
        False when its publication waits for a retry (write_abandoned: it lands, never dropped)."""
        with _ABANDON_LOCK:
            self.abandoned.update(add)
            self.abandoned.difference_update(remove)
            io = getattr(self, "v2_io", None)
            if io is not None:
                # (BNE_V2_HOST: the anchors' scheduler jobs dropped or stopped at once, wanted again once removed;
                # the file written by a scheduler job, never on the event loop)
                sched = v2host.active()
                for a in add:
                    self.__dict__["v2_cancelled"] = sched.cancel_place(int(a))
                for a in remove:
                    sched.uncancel_place(int(a))
                io.submit(Server.write_abandoned, self)
                return True
            return self.write_abandoned()      # (the lock is re-entrant)

    def write_abandoned(self):
        """The abandoned anchors written for the worker processes (set_abandoned's file, under its lock). A write that
        fails (Windows: a worker reading the file holds the rename off, a sharing violation) leaves the list dirty and a
        retry thread publishes the latest list until it lands (ABANDON_RETRY_S, doubling to ABANDON_RETRY_MAX_S).
        True when written now."""
        with _ABANDON_LOCK:
            if Server._write_abandoned(self):
                self.__dict__["_abandon_dirty"] = False
                return True
            self.__dict__["_abandon_dirty"] = True
            if not self.__dict__.get("_abandon_retrying"):
                self.__dict__["_abandon_retrying"] = True
                threading.Thread(target=Server._abandon_retry, args=(self,), name="abandoned-retry",
                                 daemon=True).start()
            return False

    def _abandon_retry(self):
        """(write_abandoned's thread) the latest list published again until it lands."""
        wait, tries = ABANDON_RETRY_S, 0
        while True:
            time.sleep(wait)
            tries += 1
            with _ABANDON_LOCK:
                if not self.__dict__.get("_abandon_dirty"):
                    self.__dict__["_abandon_retrying"] = False
                    return
                if Server._write_abandoned(self):
                    self.__dict__["_abandon_dirty"] = False
                    self.__dict__["_abandon_retrying"] = False
                    if tries >= ABANDON_RETRY_WARN:
                        log.info("abandoned anchors file written after %d tries", tries + 1)
                    return
            if tries == ABANDON_RETRY_WARN:
                log.warning("abandoned anchors file: not written after %d tries (still trying)", tries + 1)
            wait = min(ABANDON_RETRY_MAX_S, wait * 2)

    def _write_abandoned(self):
        """(_ABANDON_LOCK held) blockworker.ABANDONED_FILE in out_dir: the worker processes' running blocks and road
        tiles of those anchors give up at their next road-plan wait or stage. Through a temporary file of its own per
        write, renamed over it: a reader sees the old list or the new one, never a part. True when it landed."""
        p = os.path.join(self.out_dir, blockworker.ABANDONED_FILE)
        tmp = f"{p}.{os.getpid()}-{threading.get_ident()}-{next(_ABANDON_SEQ)}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(sorted(int(a) for a in self.abandoned), f)
            os.replace(tmp, p)
            return True
        except OSError as e:
            log.debug("abandoned anchors file: %s (tried again)", e)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False

    def is_abandoned(self, aid):
        """Did a teleport leave anchor aid (abandoned: its queued work is not wanted)?"""
        return aid in getattr(self, "abandoned", ())

    def left_behind(self, aid, x, y, margin=0.0):
        """Is (x, y) of anchor aid's frame left behind by every player on it (LEFT_BEHIND_M + margin away and behind
        each, or LEFT_FAR_M + margin away)? False when nobody is on aid (a teleport's own: is_abandoned) or a player's
        place is unknown."""
        on = [c for c in list(getattr(self, "connections", ())) if getattr(c, "active", None) == aid]
        if not on:
            return False
        for c in on:
            f, v = getattr(c, "focus", None), getattr(c, "vel", None) or (0.0, 0.0)
            if f is None or getattr(c, "view_at", None) is not None or getattr(c, "map_open", False) \
                    or getattr(c, "map_view", False):
                return False            # (the 3D map's view, or a camera away from the car: its work follows that)
            # (the other cars it streams round: collisionfoci.lua's foci)
            if any(math.hypot(x - fx, y - fy) < LEFT_BEHIND_M + margin + fr for fx, fy, fr, *_ in getattr(c, "foci", ())):
                return False
            dx, dy = x - f[0], y - f[1]
            d = math.hypot(dx, dy)
            if d > LEFT_FAR_M + margin:
                continue
            if d > LEFT_BEHIND_M + margin and math.hypot(*v) >= LEFT_MIN_V and dx * v[0] + dy * v[1] < 0:
                continue
            return False
        return True

    def geo_unwanted(self, aid, gx, gy):
        """Is road geotile (gx, gy), queued for anchor aid, wanted by no player on it any more (roads.GeoTracker.unwanted:
        off every fast car's time-to-reach tree and out of reach round it, for a while)? False when nobody is on aid."""
        on = [c for c in list(getattr(self, "connections", ())) if getattr(c, "active", None) == aid]
        if not on:
            return False
        for c in on:
            tr = getattr(c, "roads", None)
            if tr is None or not callable(getattr(tr, "unwanted", None)) or not tr.unwanted((gx, gy)):
                return False
        return True

    def block_unwanted(self, aid, cx, cy):
        """Is the prefetched block (aid, cx, cy) predicted by no player on aid any more (each one's prediction led by its
        time-to-reach tree, the block neither its own nor the one it asked for, and not among its predicted blocks for
        reach.UNWANTED_GRACE_S: the car took another way)? False when nobody is on aid."""
        on = [c for c in list(getattr(self, "connections", ())) if getattr(c, "active", None) == aid]
        if not on:
            return False
        now = time.monotonic()
        for c in on:
            if not getattr(c, "tree_led", False):
                return False
            if any(b is not None and (b.cx, b.cy) == (cx, cy) for b in (getattr(c, "block", None),
                                                                        getattr(c, "pending_block", None))):
                return False
            if now - getattr(c, "chain_wanted_at", {}).get((cx, cy), -1e9) <= reachmod.UNWANTED_GRACE_S:
                return False
        return True

    def geo_cancel_queued(self, aid, gx, gy):
        key = (gx, gy)
        if any(getattr(c, "active", None) == aid and key in getattr(getattr(c, "roads", None), "swap_required", ())
               for c in list(getattr(self, "connections", ()))):
            return False
        return Server.geo_left_behind(self, aid, gx, gy) or Server.geo_unwanted(self, aid, gx, gy)

    def geo_left_behind(self, aid, gx, gy):
        """left_behind of road geotile (gx, gy)'s middle in anchor aid's frame (half its size of margin)."""
        anchor = getattr(self, "anchors", {}).get(aid)
        frame = getattr(anchor, "frame", None)
        if frame is None:
            return False
        import geotiles
        la, lo = geotiles.centre(gx, gy)
        x, y, _ = frame.geodetic_to_enu(la, lo, 0.0)
        return Server.left_behind(self, aid, float(x), float(y), 150.0)

    def _v2_lanes(self):
        """BNE_V2_HOST (v2host.py): the server's own build pools as executors of the Rust scheduler's lanes, each at
        its class (P0: requested blocks, an anchor's first block, provisional ground; P1: prefetched blocks and the
        urgent photos; P2: the other photos), the job's anchor its first argument (a teleport drops its queued jobs
        and stops its running ones). A heightmap thread waiting on its block process holds no slot (result_running)."""
        s = v2host.sched()
        s.reset_places()                # (this server's anchor ids start at 1: none of them left yet)
        hm, req = s.lane("heightmap", HM_THREADS), s.lane("heightmap-req", HM_REQUEST_THREADS)
        self.hm_pool = s.executor(hm, v2host.P1, None, 0)
        self.hm_req_pool = s.executor(req, v2host.P0, None, 0)
        self.hm_first_pool = s.executor(req, v2host.P0, None, 0)       # (an anchor's first block: terrain(progress))
        self.base_pool = s.executor(s.lane("base-photo", HM_THREADS, True), v2host.P2, None, 0)
        self.urgent_base_pool = s.executor(s.lane("base-urgent", 2), v2host.P1, None, 0)
        self.prov_pool = s.executor(s.lane("provisional", 2), v2host.P0, None, 0)
        # (each pool its own lane, as its own threads were: a job waiting for another's never takes that one's slot)
        self.quick_pool = s.executor(s.lane("quick-base", 1, True), v2host.P2, None, 0)
        self.quick_early = s.executor(s.lane("quick-early", 2, True), v2host.P1, None, 0)
        self.v2_io = s.executor(s.lane("server-io", 1), v2host.P0)    # (file writes never on the event loop)

    def block_pool(self, key, lane, progress):
        """The process pool block key's build goes to (None: built in this process). A short seat's replacement goes
        to the late pool, its lidar waited for; never a block the mod asks for, which waited 38-72 s there behind the
        late work (tq187). Decided on the cached block itself (a short seat in hm now), not on roads_need, which outlives
        the block (eviction, an anchor's pruning, a swap's pops): a first build or a swap's rebuild of a block once short
        went to the late pool, and a request for it then waited there (Codex r294-livelate P2 #2)."""
        cached = getattr(self, "hm", {}).get(key) if lane != LANE_REQUEST and progress is None else None
        if (cached is not None and cached.get("seatComplete") is False
                and getattr(self, "late_pool", None) is not None):
            return self.late_pool
        return self.block_pools[lane][0] if self.block_pools and progress is None else None

    def make_heightmap(self, anchor, cx, cy, progress, lane=LANE_REQUEST, queued_at=None):
        """Worker thread: build and write one 1024² terrain. The follow / prefetch blocks (no progress
        callback) build in the block process when there is one; the anchor's first block here, so its
        DEM download reports progress."""
        t0 = time.perf_counter()
        if queued_at is not None and t0 - queued_at > 0.5:
            log.info("terrain %s waited %.2f s for a heightmap worker", (anchor.id, cx, cy), t0 - queued_at)
        half = self.layout.block * heightmap.SQUARE / 2
        # (a teleport left its place while it waited: is_abandoned; or a prefetched block the car has passed: left_behind,
        # or one its time-to-reach tree no longer leads to: block_unwanted)
        gone = lambda: Server.is_abandoned(self, anchor.id) or (     # noqa: E731
            lane == LANE_PREFETCH and progress is None and (Server.left_behind(self, anchor.id, cx, cy, half)
                                                            or Server.block_unwanted(self, anchor.id, cx, cy)))
        if gone():
            raise poolsmod.Abandoned()
        q = self.anchor_q(anchor)
        fb, base, kept = anchor.first_base, None, False
        if fb is not None and fb[0] == (cx, cy):        # the provisional first block's photo (make_provisional)
            anchor.first_base, base = None, fb[1]
        elif self.near_visual == "detail" and self.imagery is not None and self.fast \
                and (anchor.id, cx, cy) not in self.hm_committed and not Server.stale_of(self, anchor, 0.0) \
                and Server.base_kept(self, anchor, cx, cy):
            # (its final photo in the revisit cache: taken from there beside the heights, on its own threads (never
            # queued behind the photos being painted), and the block waits for it (REVISIT_BASE_WAIT_S at most). Skipped
            # as below, a block built again (evicted, then asked for once more: every lap of a race track) went with
            # a stand-in, or none (the level's brown base), and its photo was painted again each time; Daytona with
            # the generated ground, 2026-11-19: 3-5 times a block in 10 min, the ground brown meanwhile)
            kept = True
            base = self._revisit_base_pool().submit(self._base_kept_photo, anchor, cx, cy)
            base.kept = True
        elif self.near_visual == "detail" and self.imagery is not None and self.fast \
                and (lane == LANE_PREFETCH or (progress is None and getattr(self, "speed", 0.0) >= PHOTO_SKIP_V)) \
                and (anchor.id, cx, cy) not in self.hm_committed:     # (a rebuild of the block in use keeps its photo)
            # (and faster than PHOTO_SKIP_V a requested one too: in use 2-3 s at 150 mph, its 3-7 s photo came after
            # the car had left it, 36 photos for 28 blocks of a 3 mile drive, two of the server's four CPUs;
            # base_refresh draws the block in use's, one at a time, and the stand-ins after it take its overlap)
            # Refine only an imminent block on the predicted path or one the mod has taken. A
            # 3-8 s photo for every guessed block, half of them never asked for, took the CPU the road tiles needed
            # (500 mph, 2026-10-30)
            self.base_stale.add((anchor.id, cx, cy))
            self.base_skipped.add((anchor.id, cx, cy))
            if getattr(self, "speed", 0.0) < QUICK_SYNC_MAX_V:
                # (its stand-in beside the heights too: made after them it was 2-8 s more of every prefetched block,
                # which a request for it then waited out; nyc_speed.py 2026-11-02)
                self.quick_futs[(anchor.id, cx, cy)] = self.quick_early.submit(self._stand_in, anchor, cx, cy)
        elif self.near_visual == "detail" and self.imagery is not None:
            base = (self.urgent_base_pool if lane == LANE_REQUEST else self.base_pool).submit(
                self._base_photo, anchor, cx, cy, self._base_process(lane), lane == LANE_REQUEST)
            if lane == LANE_REQUEST and self.fast and getattr(self, "speed", 0.0) < QUICK_SYNC_MAX_V:
                # (its stand-in photo now, beside the heights, in the other lane's process: made after them it took
                # 1.3-5 s more of every block at 100-200 mph down Manhattan, nyc_speed.py 2026-11-02)
                self.quick_futs[(anchor.id, cx, cy)] = self.quick_early.submit(self._stand_in, anchor, cx, cy)
        key = (anchor.id, cx, cy)
        pool = Server.block_pool(self, key, lane, progress)
        try:
            while pool is not None:
                self.hm_stage[key] = "the block process"
                submitted, submitted_pc = time.time(), time.perf_counter()
                # (one block process for both lanes, a lean tier: a prefetched block waits for the requested ones)
                submit = getattr(pool, "submit_low", pool.submit) if lane == LANE_PREFETCH and self.block_shared() else pool.submit
                # (an anchor shown from an older version: that version's block, alone; when it has none the stale mode
                # ends, Connection.stale_run, and this one is built)
                st = () if key in getattr(anchor, "stale_fresh", ()) else Server.stale_of(self, anchor)
                info = None
                # (a short seat's rebuild in the late pool (block_pool): waited for ROAD_TILE_TIMEOUT_S at most, its
                # processes recycled past it, and given up on while queued once the short block it replaces left hm
                # (a swap's pops: a request for the block would join this build, terrain()); then built once in the
                # block process. Unbounded before: a request joined it behind late jobs of up to LATE_TIMEOUT_S, Codex
                # r294-livelate P2 #2)
                late = pool is getattr(self, "late_pool", None)
                # (built again: the last build's deck seat, taken only where the ground is unchanged, blockworker._build)
                kept = (getattr(self, "hm", {}).get(key) or {}).get("seatKept")
                again = {"seat_kept": kept} if kept is not None and not st else {}
                try:
                    for job in ((revisitmod.StaleJob(blockworker.build, st, only=True),) if st else ()) + (blockworker.build,):
                        if late:
                            job = functools.partial(blockworker.retry_live, job)
                        with self.writing_block(key) as names:
                            pfut = self.hm_proc[key] = submit(
                                job, anchor.id, anchor.lat, anchor.lon, anchor.hm_zoom, q, cx, cy,
                                self.layout.block, self.out_dir, *names,
                                fuel_pads=self.block_fuel_pads(anchor, cx, cy, self.layout.block * heightmap.SQUARE), **again)
                            try:
                                if late:
                                    info = poolsmod.result_running(
                                        pfut, ROAD_TILE_TIMEOUT_S, abandon=lambda: gone() or key not in self.hm,
                                        pool=pool, what=f"block {key}'s seat rebuild")
                                else:
                                    info = poolsmod.result_running(pfut, None, abandon=gone)
                            except concurrent.futures.TimeoutError as e:
                                # (recycled on this job before it is cancelled: build_roads_geo's order)
                                if hasattr(pool, "recycle"):
                                    pool.recycle(f"block {key}'s seat rebuild hung: {str(e) or 'no answer'}", fut=pfut)
                                pfut.cancel()
                                raise
                            finally:
                                self.hm_proc.pop(key, None)
                        if info is not None:
                            break
                        Server.stale_wait_swap(self, anchor, cx, cy, gone)
                        submitted, submitted_pc = time.time(), time.perf_counter()
                except (poolsmod.Abandoned, concurrent.futures.TimeoutError, poolsmod.BrokenProcessPool) as e:
                    if not late or gone():
                        raise
                    why = str(e) or ("its short block left the cache" if isinstance(e, poolsmod.Abandoned) else "no answer")
                    log.warning("block %s: its seat rebuild in the late pool given up on (%s: %s): built in the block "
                                "process", key, type(e).__name__, why)
                    pool = self.block_pools[lane][0] if self.block_pools else None
                    continue
                if "started" in info:   # (waiting for the lane's process: a block before it, its road plans ahead)
                    started, finished = info.pop("started"), info.pop("finished", None)
                    info["stages"] = {"pre": submitted_pc - t0, "queue": max(0.0, started - submitted),
                                      **({"work": finished - started, "back": max(0.0, time.time() - finished)}
                                         if finished else {}),
                                      **info.get("stages", {})}
                self.hm_stage[key] = "its base photo"
                try:
                    return self._finish_heightmap(anchor, cx, cy, info, t0, base, urgent=lane == LANE_REQUEST, lane=lane,
                                                  base_wait=REVISIT_BASE_WAIT_S if kept else None)
                except Exception:
                    self.retire_terrain(block_files(info))
                    raise
            self.hm_stage[key] = "the build in the server's process"
            urgent = getattr(self.dem, "urgent", None)     # (test DEMs have no lane)
            with urgent() if urgent is not None else contextlib.nullcontext():     # the player waits for it (teleport,
                # resync): ahead of every other download
                st = () if key in getattr(anchor, "stale_fresh", ()) else Server.stale_of(self, anchor)
                if st:
                    try:
                        with revisitmod.stale(st, only=True):
                            return self._make_heightmap_here(anchor, cx, cy, progress, t0, q, base)
                    except revisitmod.StaleMiss:
                        Server.stale_wait_swap(self, anchor, cx, cy, gone)
                return self._make_heightmap_here(anchor, cx, cy, progress, t0, q, base)
        finally:
            self.hm_stage.pop(key, None)

    def _base_kept_photo(self, anchor, cx, cy):
        """_base_photo's result for a block whose final photo base_kept found: taken from the revisit cache, never
        painted here (a load that fails is (None, [], s): _finish_heightmap_now then marks it skipped, as the fast
        path's skip does, and it gets its stand-in and base_refresh; the Codex review: a failed load painted the photo on
        these two threads, the next blocks' kept photos behind it)."""
        t1 = time.perf_counter()
        photo = []
        gen0 = getattr(self, "snow_gen", 0)
        snow = Server.base_snow(self, anchor, cx, cy)       # (its key's snow, handed on: _base_photo)
        name, _bk = Server._base_from_revisit(self, anchor, cx, cy, photo, snow=snow)
        if name is not None:
            Server._base_snow_note(self, name, gen0)
        return name, photo, time.perf_counter() - t1, snow

    def _revisit_base_pool(self):
        """The threads that take blocks' final photos from the revisit cache (base_kept; a file read and a JPEG decode,
        ~0.1 s): their own, never behind the photos the base pools paint (seconds each)."""
        pool = getattr(self, "_rv_base_pool", None)
        if pool is None:
            with self.base_lock:
                pool = getattr(self, "_rv_base_pool", None)
                if pool is None:
                    pool = self._rv_base_pool = ThreadPoolExecutor(2, thread_name_prefix="base-revisit")
        return pool

    def block_shared(self):
        """Do both block lanes share one process (a lean tier: main_async)?"""
        bp = self.block_pools
        return len(bp) > LANE_PREFETCH and bp[LANE_PREFETCH][0] is bp[LANE_REQUEST][0]

    def block_planned(self, anchor, cx, cy):
        """Are the road plans of every map cell under block (cx, cy) made (here, or on disk: this run's plan cache, the
        revisit cache)? Then its graded build is quick and a provisional block only doubles the work."""
        g = self.grader_for(anchor)
        if g is None or not hasattr(g, "store"):
            return True
        half = self.layout.block * heightmap.SQUARE / 2
        X, Y = np.meshgrid(cx + np.linspace(-half, half, 5), cy + np.linspace(-half, half, 5))
        la, lo, _ = anchor.frame.enu_to_geodetic(X.ravel(), Y.ravel(), 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        for pl, idx in g.store.planners_of(la, lo):
            for k in pl._keys(la[idx], lo[idx]):
                sh = getattr(pl, "shared", None)
                if not (pl.planned(k) or (sh is not None and sh.has(k))):
                    return False
        return True

    def note_base(self, key, name):
        """The base photo name last sent to the mod for block key (terrain messages, block_base): a provisional block
        built again (Connection.prov_refresh) is sent with it, not without one (the level's flat base)."""
        if not name:
            return
        self.base_shown[key] = name
        self.base_shown.move_to_end(key)
        while len(self.base_shown) > 64:
            self.base_shown.popitem(last=False)

    def remake_provisional(self, anchor, cx, cy):
        """A provisional block built again (Connection.prov_refresh: its road cells came after it): blockworker.build
        provisional in the photo process (the lane make_provisional uses), no photo of its own (the one shown stays);
        its info. Without block processes, here."""
        fast.require(578, "provisional terrain repaint")
        return fast._ef.provisional_rebuild(self, anchor, (cx, cy), LANE_PREFETCH, blockworker.build, log)

    def make_provisional_follow(self, anchor, cx, cy):
        """A follow block's provisional stand-in (Connection.provisional_follow) in a worker process (blockworker.build
        provisional: the DEM's ground, no road plans, sea floor or tunnels, the cached roads painted), its stand-in
        photo started beside it (at most STANDIN_WAIT_S; else none, the photo later). Built here (make_provisional) it
        took 11-33 s of a first visit beside the rest of this process's work (nyc_speed.py --cold, 2026-11-02)."""
        fast.require(578, "provisional block worker")
        return fast._ef.provisional_build(self, anchor, (cx, cy), LANE_PREFETCH, blockworker.build, STANDIN_WAIT_S, log)

    def make_provisional(self, anchor, cx, cy, progress, ground_at=(0.0, 0.0)):
        """Worker thread: a teleport's first block before its road plans (the user, 2026-10-22: "place the car as
        soon as possible"): the DEM's ground with the runways (no road grading, tunnels, arches or sea floor, which
        all wait on the map data of the cells around: 15-60 s of a fresh place's first block, ~5 s without), the
        cached land cover and the photo. The graded block replaces it when it is built (Connection.refine_first:
        terrain_refresh). Not kept in hm (the graded one is the block of its key), nor in anchor.chunks. ground_at: the
        point its groundZ is for (the car's spot)."""
        fast.require(578, "first provisional block")
        def urgent():
            lane = getattr(self.dem, "urgent", None)
            return lane() if lane is not None else contextlib.nullcontext()

        def quantum():
            with urgent():
                return self.anchor_q(anchor)

        def local(t0, q, base):
            with urgent():
                return self._make_heightmap_here(anchor, cx, cy, progress, t0, q, base, provisional=True,
                                                 ground_at=ground_at, ground=True)

        return fast._ef.provisional_first(
            self, anchor, (cx, cy), ground_at, quantum, local, lambda: self.write_quick_base(anchor, cx, cy),
            blockworker.build, LANE_PREFETCH, (PROVISIONAL_ELSEWHERE, QUICK_SYNC_MAX_V, PROVISIONAL_BASE_WAIT_S), log)

    def _make_heightmap_here(self, anchor, cx, cy, progress, t0, q, base=None, provisional=False, ground_at=(0.0, 0.0),
                             ground=False):
        with self.hm_here_lock:
            self.hm_here += 1
        try:
            with self.writing_block((anchor.id, cx, cy)) as names:
                return self._make_heightmap_here_(names, anchor, cx, cy, progress, t0, q, base, provisional, ground_at, ground)
        finally:
            with self.hm_here_lock:
                self.hm_here -= 1

    def _make_heightmap_here_(self, names, anchor, cx, cy, progress, t0, q, base=None, provisional=False, ground_at=(0.0, 0.0),
                              ground=False):
        name, ter_name = names
        keep = {}
        g = None if provisional else self.grader_for(anchor)
        c0 = time.thread_time()
        grade_s = [0.0, 0.0]            # wall, this thread's CPU (the rest: waiting for map data, the interpreter)
        part_s = {"dem": 0.0, "sea": 0.0, "tunnels": 0.0}  # (the rest of "heights": the stages' log, 2026-10-30)

        def elev(la, lo):
            t1 = time.perf_counter()
            z = self.dem.sample(la, lo, anchor.hm_zoom, progress)
            part_s["dem"] += time.perf_counter() - t1
            if provisional:             # the runways only (the sea floor waits on the water cells)
                air = blockworker.airports_of(self)
                return air.apply(la, lo, z) if air is not None else z
            t1 = time.perf_counter()
            z = self.ground(anchor.frame, la, lo, z, g)
            part_s["sea"] += time.perf_counter() - t1
            if g is None:
                return z
            t1, c1 = time.perf_counter(), time.thread_time()
            z = g.apply(la, lo, z, gradingmod.ROAD_LIFT)
            grade_s[0] += time.perf_counter() - t1
            grade_s[1] += time.thread_time() - c1
            return z
        import deckseat
        seat = tun = None
        chunks = None if provisional else anchor.chunks
        import roadsys
        missed0 = roadsys.MISSED[0]
        if self.mapdata is not None and not provisional and deckseat.active():
            seat_start = time.perf_counter()
            tun = self.tunnels_of(anchor, elev, g)
            half = self.layout.block * heightmap.SQUARE / 2
            seat = self.seat_for(anchor, blockworker._roads_cell, tun, elev, (cx - half, cy - half, cx + half, cy + half), q)
            if seat is not None and seat.key is None:
                chunks = None
            part_s["seat"] = time.perf_counter() - seat_start
        bc = None
        if not provisional:     # (the disk's copy of a graded block: blockcache.py)
            t1 = time.perf_counter()
            bc = blockcachemod.begin(self.cache_dir, anchor.frame, anchor.hm_zoom, cx, cy, self.layout.block, q,
                                     blockcachemod.settings(g is not None, self.mapdata, self.road_widths, self.surface,
                                                            self.sea, self.airports, getattr(self, "lids", None)),
                                     self.mapdata, self.surface, chunks, seat)
            got = (bc.hit(self.out_dir, name, ter_name,
                          ground_at, self.surface is not None) if bc is not None else None)
            if bc is None and revisitmod.stale_only():      # (an older version's block alone was asked for)
                raise revisitmod.StaleMiss("block")
            if got is not None:
                got["stages"] = {"heights": time.perf_counter() - t0, "blockCache": time.perf_counter() - t1,
                                 "newShare": 0.0}
                return self._finish_heightmap(anchor, cx, cy, got, t0, base, urgent=True, ground=ground)
        gen = elev
        if not provisional:
            blockworker.plan_ahead(g, anchor.frame, cx, cy, self.layout.block * heightmap.SQUARE / 2)
        if self.mapdata is not None and not provisional:
            # (made here when not yet: an anchor's first block was built before any road tile made them, without
            # its arches' raise and flat mouths, 2026-10-17)
            t1 = time.perf_counter()
            if tun is None:
                tun = self.tunnels_of(anchor, elev, g)
            part_s["tunnels"] += time.perf_counter() - t1
            half = self.layout.block * heightmap.SQUARE / 2
            cell_fn = lambda key: self.mapdata.cell(key, layers=("roads",), kind="demand").layers.get("roads")  # noqa: E731

            def gen(la, lo):        # the ground over the low arches raised over their vaults (roads.arch_raise)
                return roadsmod.block_arch_raise(tun, cell_fn, anchor.frame, la, lo, elev(la, lo),
                                                 (cx - half, cy - half, cx + half, cy + half), elev)
        l0_st = {}              # (a provisional block's L0 roads: its painted roads' corridors flattened, l0roads.py)

        def seat_post(u, keep_):
            t1 = time.perf_counter()
            half_ = self.layout.block * heightmap.SQUARE / 2
            u = seat.apply_grid(u, heightmap.lattice_index(cx, self.layout.block),
                                heightmap.lattice_index(cy, self.layout.block), (cx - half_, cy - half_, cx + half_, cy + half_))
            part_s["seat"] += time.perf_counter() - t1
            return u

        def heights():
            info = heightmap.generate(anchor.frame, gen,
                                      os.path.join(self.out_dir, name), cx, cy, q=q,
                                      size=self.layout.block, keep=keep, chunks=chunks,
                                      ground_at=ground_at,
                                      post=(l0roads.post_for(anchor.frame, self.surface, cx, cy, self.layout.block, l0_st)
                                            if provisional else seat_post if seat is not None else None),
                                      disk=bc.disk if bc is not None else None)
            stages = {"heights": time.perf_counter() - t0, "grading": grade_s[0], "gradingCpu": grade_s[1],
                      "heightsCpu": time.thread_time() - c0, **part_s, **l0_st}
            return info, stages

        def paint(idx, road_feats):
            if (naturalmod.GROUND or naturalmod.CLIFFS) and hasattr(self.surface, "natural_land"):
                land = self.surface.natural_land(keep["lat"], keep["lon"])     # (mapped rock, sand ...: natural.py)
                if land:
                    idx = surfacemod.paint_natural(idx, keep["lat"], keep["lon"], land)
            lots = (self.surface.lots(keep["lat"], keep["lon"]) if hasattr(self.surface, "lots") else None)
            if lots:                    # farmland under the carriageways (a field does not cover the asphalt)
                idx = surfacemod.paint_fields(idx, keep["lat"], keep["lon"], lots)
                idx = surfacemod.paint_grass(idx, keep["lat"], keep["lon"], lots)  # (PR #505's mapped lawns)
                idx = surfacemod.paint_golf(idx, keep["lat"], keep["lon"], lots)   # (golf over it: courses win)
            if road_feats:              # (provisional: the widths' guesses, not measured between the buildings)
                idx = surfacemod.paint_roads(idx, keep["lat"], keep["lon"], road_feats, heightmap.SQUARE,
                                             self.surface.urban, None if provisional else self.road_widths,
                                             blockworker._open_tunnels(g, keep), quick=provisional,
                                             v3=(anchor.frame, self.surface))
            idx = surfacemod.paint_lots(idx, keep["lat"], keep["lon"], lots,
                                        blockworker._us_square_looks(anchor.frame)) if lots else idx
            if hasattr(self.surface, "paint_ground_pads"):
                idx = self.surface.paint_ground_pads(idx, keep["lat"], keep["lon"])
            return idx

        def holes(idx, info):
            return self._tunnel_holes(anchor, elev, keep, cx, cy, idx, info)

        fast.require(564, "terrain block build")
        info = fast._ef.build_block(heights, paint, None if provisional else holes, anchor.frame, (cx, cy),
                                    self.surface, None if provisional else self.sea, bc, g, keep, self.out_dir,
                                    name, ter_name, heightmap.SQUARE, blockworker.WATER_BED_M,
                                    False)
        if seat is not None and seat.key is None:
            info["seatComplete"] = False
        if not provisional:
            blockworker.heights_whole(info, missed0, chunks, cx, cy, self.layout.block)
        else:
            info["provisional"] = True      # (told to the mod: terrain_message)
        return self._finish_heightmap(anchor, cx, cy, info, t0, base, urgent=True,       # (a teleport's, a first block:
                                      ground=ground)                                    # waited for)

    def tunnels_of(self, anchor, elev, g):
        """anchor.tunnels (roads.TunnelProfiles), made now if not yet (elev: the caller's ground; g: the anchor's
        Grader or None, taken before: grader_for takes grader_lock)."""
        with self.grader_lock:
            if anchor.tunnels is None:
                anchor.tunnels = self.chain_view(anchor, "tunnels", elev, g)
            return anchor.tunnels

    def tunnel_floor(self, anchor, e=0.0, n=0.0):
        """The floor of a tunnel tube at (e, n) of the anchor's frame (roads.tunnel_floor_at), or None: a teleport into a
        park arch set the car down on the soil over it, where it hung on the arch's top (2026-10-17). No tunnel in the
        map data within TUNNEL_NEAR_M: None at once (no tunnel profiles made)."""
        if self.mapdata is None:
            return None
        cell_fn = lambda key: self.mapdata.cell(key, layers=("roads",), kind="demand").layers.get("roads")   # noqa: E731
        try:
            r = TUNNEL_NEAR_M
            la, lo, _ = anchor.frame.enu_to_geodetic(np.array([e - r, e + r]), np.array([n - r, n + r]), np.zeros(2))
            cells = [cell_fn(k) for k in mapcells.cells_for_bbox(float(la.min()), float(lo.min()),
                                                                float(la.max()), float(lo.max()))]
            if not any(c is not None and any(s is not None for s in roadsmod.tunnel_specs(c)) for c in cells):
                return None
            g = self.grader_for(anchor)

            def elev(la, lo):
                z = self.ground(anchor.frame, la, lo, self.dem.sample(la, lo, gradingmod.PROFILE_ZOOM), g)
                return g.apply(la, lo, z, gradingmod.ROAD_LIFT) if g is not None else z
            self.tunnels_of(anchor, elev, g)
            box = (e - r, n - r, e + r, n + r)
            return roadsmod.tunnel_floor_at(anchor.tunnels.parts(cells, box), e, n)
        except Exception:
            log.exception("tunnel floor at anchor %s", anchor.id)
            return None

    def seat_for(self, anchor, cell_fn, tunnels, elev, box, q):
        if self.mapdata is None:
            return None
        return blockworker._seat_for(anchor.frame, cell_fn, tunnels, elev, box, q)

    def chain_view(self, anchor, kind, elev, g=None):
        """anchor's roads.ChainView of the server's bridge ("bridges") or tunnel ("tunnels") chains: one
        roads.ChainStore each for every anchor (its ground elev's values are the same whatever the anchor; the tunnels'
        raw / ends at grading.PROFILE_ZOOM, as in the block workers; g: a Grader or None). Under grader_lock."""
        stores = self.__dict__.setdefault("chain_stores", {})
        cs = stores.get(kind)
        if cs is None:
            cell_fn = lambda key: self.mapdata.cell(key, layers=("roads",), kind="demand").layers.get("roads")  # noqa: E731
            if kind == "bridges":
                def setup(p):
                    p.wet = self.sea.depth if self.sea is not None else None    # (decks clear the water)
                    p.infra_fn = lambda key: self.mapdata.cell(
                        key, layers=("infrastructure",), kind="demand").layers.get("infrastructure")
                    p.water_fn = lambda key: self.mapdata.cell(
                        key, layers=("water",), kind="demand").layers.get("water")
                cls = roadsmod.BridgeProfiles
            else:
                def setup(t):
                    t.elev = blockworker.airport_free(t.elev)     # (its own _ground; Codex r2 #5)
                    t.wet = self.sea.depth if self.sea is not None else None
                    t.water = self.sea.water if self.sea is not None else None
                    t.raw = lambda la, lo: self.ground(None, la, lo, self.dem.sample(la, lo, gradingmod.PROFILE_ZOOM),
                                                       yards=False, airports=False)
                    if g is not None:
                        t.ends = lambda la, lo: g.apply(la, lo, t.raw(la, lo), gradingmod.ROAD_LIFT, roads_only=True)
                        t.stage = lambda la, lo: gradingmod.roads_ground_points(  # noqa: E731
                            g, la, lo, t.raw(la, lo))   # (the safety net's road stage, as the grading's store reads it)
                cls = roadsmod.TunnelProfiles
            cs = stores[kind] = roadsmod.ChainStore(cls, cell_fn, elev, setup)
        return roadsmod.ChainView(cs, anchor.frame)

    def _tunnel_holes(self, anchor, elev, keep, cx, cy, idx, info):
        """idx with the block's tunnel portals as holes (roads.block_tunnel_holes; blockworker._tunnel_holes)."""
        g = self.grader_for(anchor)       # (before grader_lock: it takes it)
        if self.mapdata is None:
            return idx
        cell_fn = lambda key: self.mapdata.cell(key, layers=("roads",), kind="demand").layers.get("roads")   # noqa: E731
        try:
            self.tunnels_of(anchor, elev, g)
            import railways
            holes = roadsmod.block_tunnel_holes(
                anchor.tunnels, cell_fn, anchor.frame, keep, cx, cy, heightmap.SQUARE,
                rail_parts=((lambda box: railways.tunnel_hole_parts(anchor.frame, cell_fn, self.plan_store.elev, box))
                            if railways.TUNNELS_ON and getattr(self, "plan_store", None) is not None else None))
        except Exception:
            log.exception("tunnel holes of block (%s, %s)", cx, cy)
            revisitmod.fault()          # (one without them is not kept: blockcache.py)
            return idx
        import railunderpass            # (the railway stations' underpasses: their passages and pits are open where the ground was)
        under = railunderpass.holes(self.mapdata, anchor.frame, keep, cx, cy, heightmap.SQUARE, elev)
        if under is not None:
            holes = under if holes is None else (holes | under)
        if holes is None or not holes.any():
            return idx
        idx = np.zeros(holes.shape, np.uint8) if idx is None else idx
        idx[holes] = heightmap.TER_HOLE
        info["tunnelHoles"] = int(holes.sum())
        return idx

    def _base_process(self, lane):
        """The block process that renders the base photo of a block built in lane (blockworker.base_photo): the
        other lane's, usually idle while this one builds the heights; None (rendered here) without block processes.
        With the imagery analyses on (they live in this process) it renders from this process's finished tiles on
        disk (_base_elsewhere), else it is rendered here."""
        if not self.block_pools or self.imagery is None:
            return None
        photo = getattr(self, "photo_pool", None)
        if photo is not None and (lane != LANE_REQUEST or not getattr(self, "fast", False)):
            # (fast: the photo process makes a requested block's stand-in first, _stand_in.) A prefetched block's photo
            # there too: in the request lane's process it held the next block the game asked for, 0.2-1.8 s each
            # (a cold Chicago drive at 100 mph: requested blocks queued 2-4 s, the edge warning on, 2026-11-05)
            return photo
        return self.block_pools[LANE_PREFETCH if lane == LANE_REQUEST else LANE_REQUEST][0]

    def _base_photo(self, anchor, cx, cy, pool=None, urgent=False, quick=False):
        """base_pool: the block's base photo (write_base; in the block process pool when given and its imagery
        tiles are on disk) while its heights are built: (file name or None, [rgb] or [], seconds). urgent: the
        player waits on this block (a teleport's first, or one the mod asked for): its missing photo tiles are
        fetched ahead of the far field's (Imagery.urgent, netfetch "urgent"). quick: write_base's."""
        t1 = time.perf_counter()
        photo = []
        canopies = []                       # (its canopy version, for the revisit cache: _base_keep)
        plain = URGENT_ELSEWHERE and urgent       # (analyses on: its photo without them at once, then refreshed)
        # (a block in use built again (gas station pads, a refresh): its photo under a new name, as base_refresh's. The
        # engine watches the photo it shows: written over in place, it reloaded it and froze for good in its
        # TextureCooker (Billings and Fargo, 2026-11-11, both right after "built again with its gas station pads")
        aid = getattr(anchor, "id", None)
        rev = next(self.base_rev) if aid is not None and (aid, cx, cy) in getattr(self, "hm_committed", ()) else 0
        kw = {"rev": rev} if rev else {}
        # (an anchor shown from an older version: that version's photo where this one has none yet, painted again
        # behind it as a stale one, base_refresh)
        # ONE snow snapshot for the whole job: its revisit key, its render (here or in the block process), the store
        # and the .ter's snow layer (the 4th of the result, _snow_layers). The generation first: a change published
        # after it leaves the photo stale (_snow_block_since). Read again for the render, a field update between the
        # lookup and the render kept a snowy photo under the dry key (Codex P1, tq279)
        gen0 = getattr(self, "snow_gen", 0)
        snow = Server.base_snow(self, anchor, cx, cy)
        bk = None
        if not rev:
            name, bk = Server._base_from_revisit(self, anchor, cx, cy, photo, snow=snow)
            if name is not None:
                Server._base_snow_note(self, name, gen0)
                return name, photo, time.perf_counter() - t1, snow
        f0 = revisitmod.begin()             # (this photo's own faults: revisit.scope)
        try:
            ck = {"canopy_out": canopies} if genground.ON else {}
            name = self._base_elsewhere(anchor, cx, cy, pool, photo, plain, **ck, **kw, snow=snow) \
                if pool is not None else None
            if name is None:
                del canopies[:]
                with self.imagery.urgent() if urgent and hasattr(self.imagery, "urgent") else contextlib.nullcontext():
                    name = self.write_base(anchor, cx, cy, photo=photo, quick=quick, **ck, **kw, snow=snow)
        finally:
            revisitmod.end(f0)
        if name is not None and aid is not None and Server._snow_block_since(self, gen0, (aid, cx, cy)):
            self.base_stale.add((aid, cx, cy))      # (its snow changed since the snapshot: not kept, base_refresh)
        if name is not None:
            Server._base_snow_note(self, name, gen0)
        if bk is not None and name is not None:
            self._base_keep(anchor, cx, cy, bk, name, (f0,),
                            (photo[-1], canopies[-1]) if canopies and canopies[-1] is not None and photo else None)
        return name, photo, time.perf_counter() - t1, snow

    # A block's finished base photo kept in the revisit cache (kind "basephoto": the photo file and the game's packed
    # copy, linked in): a place loaded again in a fresh server process took it from there instead of painting it again.
    # Its first block waited 12.7 s (Windows) / 12.6-47.6 s (Steam Deck) for the roofs' mask alone (the buildings
    # stage: the map cells read cold), 14-58 s for the whole photo, and the BC7 pack of a Deck's CPU after it (game perf
    # report 2026-11-12, #6). Kept only when final: nothing still to come (base_pending), not stale, every map cell
    # under it on disk and nothing read short meanwhile (revisit.faults).
    def base_revisit_key(self, anchor, cx, cy, snow=SNOW_LIVE):
        """The revisit key of the block's finished base photo, or None (revisit off, no imagery). snow: the photo job's
        snapshot (base_snow; SNOW_LIVE: read now)."""
        import season as seasonmod
        im = self.imagery
        if not revisitmod.ON or im is None or not hasattr(im, "chain") or not hasattr(anchor, "lat"):
            return None
        try:
            return revisitmod.key("basephoto", *revisitmod.frame_parts(anchor.lat, anchor.lon), float(cx),
                                  float(cy), ("v", BASE_PHOTO_VERSION, BASE_SHIFT_M), self.layout.block,
                                  heightmap.SQUARE, BASE_RENDER_PX, self.base_px,
                                  BASE_AO, [s.name for s in im.chain], self.tone, im.leaf_on,
                                  seasonmod.season_key(im.season_mode, float(anchor.lat)),
                                  *snowcovermod.key_parts(Server.base_snow(self, anchor, cx, cy)
                                                          if snow is SNOW_LIVE else snow),
                                  self.tex_modes, roadsmod.ROADS_IN_GROUND, bool(self.buildings),
                                  self.mapdata.versions() if self.mapdata is not None else None,
                                  self.road_widths is not None, self.surface is not None, anchor.zooms[0],
                                  terraincache.PHOTO_EXT, terraincache.NO_PACK, ("rules", Server.ground_rules(self)),
                                  ("pads", Server._base_pad_digest(self, anchor, cx, cy)),
                                  *BASE_PAINT_PARTS,
                                  *((("genground", vegetationmod.VERSION, getattr(self, "veg", None) is not None,
                                      ("local-shadows", genground.SHADE_VERSION, rockfacemod.COLOUR_STEP_M),
                                      genground.block_fade_key(), ("paint", genground.PAINT_VERSION)),)
                                    if genground.ON else ()))
        except Exception as e:          # (no cache rather than no photo)
            log.debug("revisit: base photo key: %s: %s", type(e).__name__, e)
            return None

    def base_snow(self, anchor, cx, cy):
        """The snow block (cx, cy)'s base photo is made with (snowcover.spec_for_square over write_base's square; None
        while winter is off or no snow can lie there): its revisit key's part and the photo's, from one spec.
        Called as Server.base_snow(self, ...) (the tests' servers are namespaces)."""
        if not snowcovermod.ON or not hasattr(anchor, "frame"):
            return None
        size = self.layout.block * heightmap.SQUARE
        return snowcovermod.spec_for_square(anchor.frame, cx - size / 2 - BASE_SHIFT_M, cy - size / 2 - BASE_SHIFT_M,
                                            size)

    def snow_changed(self, fields=None, cells=None):
        """(event loop) The snow state changed (W1's state, a preset set live: snow_mode): the far tiles with a texture
        whose snow look changed marked stale and re-rendered at the live retexture's pace, nearest a player first (each
        takes its new spec: far_snow), the blocks' photos whose look changed at their next base refresh (base_stale).
        A committed block's snow layer follows with its next build (its .ter is the engine's). Returns the far tiles
        marked.
        fields: (old, new) snowcover Fields of a W1 state change (snow.Service: the shared table before and after,
        None for no snow; or the local weather snow field's before and after a ring's update); a texture changes only
        where its look does (_snow_tile_changed: the tables round its square; the road shares only under texels fine
        enough for the roads, _snow_roads_of). None (a mode set live): every texture. Only tiles some connection shows
        or holds are queued (the others are stale: rendered again when sent).
        cells: the snow field's cells (snowfield.py (ci, cj)) whose tables changed, a pre-filter: a texture farther than
        a cell's pad from all of them (snowcover.FIELD_PAD_CELLS) cannot have changed, its look not compared (S-7: a
        ring of ~1,000 cells' tables, one valley's change).
        Each change is a new snow generation (snow_gen, its fields kept in snow_hist): a render submitted before it,
        a first build too, is checked when it is in (_tile_done, _snow_since) and made again where its look changed.
        Stelvio, 2026-11-28: a road share moving in one plow class re-rendered all 1,403 far tiles, twice in two
        minutes."""
        hint = None
        if cells is not None and fields is not None:
            import snowfield
            pad = (snowcovermod.FIELD_PAD_CELLS + 1) * snowfield.CELL_DEG
            boxes = [snowfield.cell_box(ci, cj) for ci, cj in cells]

            def hint(box):          # (a texture's box within a pad of a changed cell)
                s_, w_, n_, e_ = box
                return any(s_ <= b[2] + pad and n_ >= b[0] - pad and w_ <= b[3] + pad and e_ >= b[1] - pad
                           for b in boxes)

        uni = snowcovermod.uniform_changes(*fields) if fields is not None else None
        gen = self.snow_gen = getattr(self, "snow_gen", 0) + 1
        hist = getattr(self, "snow_hist", None)
        if hist is None:
            hist = self.snow_hist = {}
        hist[gen] = (fields, uni)
        for g in [g for g in hist if g <= gen - SNOW_HIST_MAX]:
            del hist[g]
        n = queued = 0
        viewers = getattr(self, "_retex_viewers", None)
        for ck, info in list(self.tiles.items()):
            if getattr(info, "material", None) is None or getattr(info, "texture", None) is None:
                continue
            if hint is not None:
                try:
                    tile = info.tile if getattr(info, "tile", None) is not None else farfield.tile_of(ck[1])
                    if not hint(Server._snow_tile_box(self, ck, tile)):
                        continue
                except Exception:       # (no box for it: compared as dev's change)
                    pass
            if not Server._snow_tile_changed(self, fields, uni, ck, getattr(info, "tile", None), info):
                continue
            info.stale, info.retex_repeat = True, 0     # (a new input: the RETEX_REPEAT count starts over, Codex r259b #3)
            n += 1
            if callable(viewers) and not viewers(ck):
                continue                # (nobody shows it: re-rendered when sent again)
            self.retex_request(ck, pump=False)
            queued += 1
        if queued:
            self._retex_pump()
        blocks = 0
        if self.near_visual == "detail":
            for k in self.hm:
                if k[0] in self.anchors and k not in self.base_stale and \
                        (hint is None or Server._snow_block_near(self, hint, k)) and \
                        Server._snow_block_changed(self, fields, uni, k):
                    self.base_stale.add(k)
                    blocks += 1
        self.snow_changes = getattr(self, "snow_changes", 0) + 1
        log.info("snow state changed (%s): %d far tiles to texture again (%d shown), %d block photos",
                 snowcovermod.MODE, n, queued, blocks)
        return n

    def _snow_tile_changed(self, fields, uni, ck, tile, info):
        """Does far tile ck's snow look differ between a change's (old, new) fields (None: every texture changes; uni:
        snowcover.uniform_changes of them)? Called as Server._snow_tile_changed(self, ...)."""
        if fields is None:
            return True
        try:
            if tile is None:
                tile = farfield.tile_of(ck[1])
            roads = Server._snow_roads_of(self, tile, info)
            if uni is not None:
                return uni[0] if roads else uni[1]
            return snowcovermod.look_changes(fields[0], fields[1], Server._snow_tile_box(self, ck, tile), roads)
        except Exception as e:          # (no frame for it: as before, made again)
            log.debug("snow change: %s: %s", type(e).__name__, e)
            return True

    def _snow_block_near(self, hint, key):
        """snow_changed's cells pre-filter for a block's photo (True when no box: compared as usual)."""
        try:
            return hint(Server._snow_block_box(self, key))
        except Exception:
            return True

    def _snow_block_changed(self, fields, uni, key):
        """Does block key's photo look differ between a change's fields (its texels always fine enough for roads)?"""
        if fields is None:
            return True
        if uni is not None:
            return uni[0]
        try:
            return snowcovermod.look_changes(fields[0], fields[1], Server._snow_block_box(self, key), True)
        except Exception as e:
            log.debug("snow change: %s: %s", type(e).__name__, e)
            return True

    def _base_snow_note(self, name, gen0):
        """Photo name was made with the snow of generation gen0 (any thread): the terrain publication (_hm_done, on the
        event loop, where snow_changed runs) checks it again (_base_snow_recheck). A change published after the photo's
        own last check but before the block is in hm (snow_changed walks hm only) was lost (Codex r279-round2 P2)."""
        gens = getattr(self, "base_snow_gens", None)
        if gens is None:
            gens = self.base_snow_gens = {}
        gens[name] = int(gen0)
        while len(gens) > 4096:                     # (names never published: the oldest dropped)
            gens.pop(next(iter(gens)))

    def _base_snow_recheck(self, key, info):
        """(event loop) Block key enters hm with info: its photo stale (base_stale) when the snow changed for it after the
        generation the photo was made with (_base_snow_note). Called as Server._base_snow_recheck(self, ...)."""
        gens = getattr(self, "base_snow_gens", None)
        name = info.get("base") if isinstance(info, dict) else None
        if not gens or not name:
            return
        g = gens.pop(name, None)
        if g is not None and Server._snow_block_since(self, g, key):
            self.base_stale.add(key)

    def _snow_block_since(self, gen0, key):
        """Did block key's photo look change after snow generation gen0 (read before the photo job's snapshot)? A
        generation no longer kept counts as a change. Called as Server._snow_block_since(self, ...)."""
        hist = getattr(self, "snow_hist", None) or {}
        for g in range(int(gen0) + 1, int(getattr(self, "snow_gen", 0)) + 1):
            h = hist.get(g)
            if h is None or Server._snow_block_changed(self, h[0], h[1], key):
                return True
        return False

    def _snow_since(self, gen0, ck, info):
        """Did far tile ck's snow look change after snow generation gen0 (its render's, submitted then: it read that
        state or a later one)? A generation no longer kept counts as a change."""
        hist = getattr(self, "snow_hist", None) or {}
        for g in range(int(gen0) + 1, int(getattr(self, "snow_gen", 0)) + 1):
            h = hist.get(g)
            if h is None or Server._snow_tile_changed(self, h[0], h[1], ck, getattr(info, "tile", None), info):
                return True
        return False

    def _snow_roads_of(self, tile, info):
        """Do the road shares change far tile info's snow (_snow_draws_roads at the size its texture was rendered at; not
        known: its level's)? A render under way at another size (the 3D map's follow the screen) is judged by its own
        record when it is in (_tile_done, by its lease's generation). Called as Server._snow_roads_of(self, ...)."""
        try:
            node = tile.base if isinstance(tile, farfield.Piece) else tile
            px = int(getattr(info, "tex_px", 0) or 0) or int(self.tex_size(node.level))
            return Server._snow_draws_roads(tile, px)
        except Exception:
            return True

    def _snow_tile_box(self, ck, tile):
        """(south, west, north, east) of a far tile's texture square (tile_where), for snowcover.look_changes."""
        anchor = self.anchors.get(ck[0])
        if anchor is None:
            anchor = next(iter(self.anchors.values()))
        return snowcovermod.box_of(*self.tile_where(anchor, tile))

    def _snow_block_box(self, key):
        """(south, west, north, east) of block key's base photo square (base_snow's)."""
        anchor = self.anchors[key[0]]
        size = self.layout.block * heightmap.SQUARE
        return snowcovermod.box_of(anchor.frame, key[1] - size / 2 - BASE_SHIFT_M, key[2] - size / 2 - BASE_SHIFT_M,
                                   size)

    def snow_roads_changed(self):
        """(event loop) Winter W3: the road skins' winter part changed (snow.Service._commit_roads: snow on the roads
        or none any more, a bank bin moving): every connection's road geotile SKINS built and sent again under the new
        key (roads.GeoTracker.reskin; the mod swaps each in place, its old parts shown until the new ones are made).
        The content (buildings, bridges, props) never reads the winter part (roadwear.wear_key): not sent again, and
        the anchor road tiles (roads.Tracker) do not read it either. Before (Baltimore, 2026-11-28) every connection
        got a new tracker: every tile's content again, the builds running dropped, eight times in 13 min."""
        n = 0
        for c in list(getattr(self, "connections", ()) or ()):
            if getattr(c, "road_patch", False):
                continue
            reskin = getattr(getattr(c, "roads", None), "reskin", None)
            if not callable(reskin):
                continue
            reskin()
            n += 1
        log.info("snowy roads changed: road skins again for %d connections", n)
        return n

    def snow_masks(self, anchor, tile, px, snow, pads):
        """A near far tile's paved ground (plow classes) and mapped water for its snow (snowcover.masks over its
        texture's square, gutter included): (None, None) with no snow, a global tile, texels too coarse. pads: the
        render's pad rings (_pad_rings of its tile_pads snapshot), never the pads kept since (tq276)."""
        if snow is None or isinstance(tile, farfield.GTile):
            return None, None
        node = tile.base if isinstance(tile, farfield.Piece) else tile
        if not surfacemod.far_photo_roads(node.size, px):
            return None, None
        x, y, _, _ = node.bbox
        return snowcovermod.masks(anchor.frame, *imagerymod.gutter_square(x, y, node.size, px), px,
                                  self.surface if roadsmod.ROADS_IN_GROUND else None, self.road_widths, self.mapdata,
                                  pads=list(pads or ()))

    @staticmethod
    def _snow_draws_roads(tile, px):
        """Does a far tile's render at px give its snow a road mask (snow_masks, blockworker._far_tile_: the masks' own
        rule, surface.far_snow_roads)? A global tile's never (blockworker.far_global_tile)."""
        if isinstance(tile, farfield.GTile):
            return False
        node = tile.base if isinstance(tile, farfield.Piece) else tile
        return bool(surfacemod.far_snow_roads(node.size, px))

    def far_snow(self, anchor, tile, px=None):
        """The snow a far tile's texture of px texels is made with (snowcover.spec_for_square over tile_where's square;
        None while winter is off): one spec per render, handed to its revisit key (tex_key, blockworker._far_tile_key)
        and to the texture (finish_tile_texture, tex["snow"]). Its road shares only where the render draws roads: a
        coarser texture's key does not move with them. px None: no one size, the shares kept (the bulk restore,
        restore_tiles.rs, which looks for several: blockworker.far_restore_find takes each size's own; a global tile
        never has any)."""
        if not snowcovermod.ON:
            return None
        frame, x0, y0, size = self.tile_where(anchor, tile)
        roads = not isinstance(tile, farfield.GTile) if px is None else Server._snow_draws_roads(tile, px)
        return snowcovermod.spec_for_square(frame, x0, y0, size, roads=roads)

    def _base_pad_digest(self, anchor, cx, cy):
        """The gas station / frontage pads a block's photo is painted with (block_fuel_pads' box: surface.pad_digest,
        in the order kept), for its revisit key: one painted before a road tile brought a pad near it is another photo
        (pads_stale paints it again; the Codex review of the Daytona fix: base_refresh took the one without them)."""
        surf = getattr(self, "surface", None)
        if surf is None or not hasattr(surf, "pad_digest"):
            return None
        h = self.layout.block * heightmap.SQUARE / 2 + 64.0
        la, lo, _ = anchor.frame.enu_to_geodetic(np.array([cx - h, cx + h]), np.array([cy - h, cy + h]), np.zeros(2))
        return surf.pad_digest(float(min(la)), float(max(la)), float(min(lo)), float(max(lo))).hex()

    def _base_from_revisit(self, anchor, cx, cy, photo, rev=0, stale=True, snow=SNOW_LIVE):
        """The block's final photo from the revisit cache (_base_revisited; rev: under base_name's rev name, for a block
        in use whose photo the engine watches), in this anchor's stale scope (an older version's marks it stale, as
        _base_photo did; stale False: the current version's alone, base_refresh): (file name or None, its revisit key
        or None). snow: the job's snapshot (the key's; the check after the read takes the live one)."""
        aid = getattr(anchor, "id", None)
        with revisitmod.stale(Server.stale_of(self, anchor, 0.0) if stale else ()):
            revisitmod.take_stale_hit()
            bk = self.base_revisit_key(anchor, cx, cy, snow=snow)
            if bk is None:
                return None, None
            name = self._base_revisited(anchor, cx, cy, bk, photo, rev)
            if name is not None and revisitmod.take_stale_hit() is not None and aid is not None:
                self.base_stale.add((aid, cx, cy))
            if name is not None and aid is not None and self.base_revisit_key(anchor, cx, cy) != bk:
                # (its inputs changed while it was read: a road tile brought a pad near it, pads_stale's mark cleared
                # by _base_revisited; painted again, base_refresh. The Codex review, round 2)
                self.base_stale.add((aid, cx, cy))
            return name, bk

    def base_kept(self, anchor, cx, cy):
        """Is the block's final photo in the revisit cache (its key in this anchor's stale scope; nothing read)? A block
        built again (evicted from hm, then asked for once more: a lap of a race track, Daytona 2026-11-19) takes it from
        there instead of going with a stand-in photo, or none, and painted again (make_heightmap)."""
        if not revisitmod.ON or self.near_visual != "detail" or self.imagery is None:
            return False
        try:
            with revisitmod.stale(Server.stale_of(self, anchor, 0.0)):
                bk = self.base_revisit_key(anchor, cx, cy)
                return bk is not None and revisitmod.has(self.cache_dir, "basephoto", bk)
        except Exception as e:          # (rendered as before)
            log.debug("revisit: base photo of %s: %s: %s", (getattr(anchor, "id", None), cx, cy), type(e).__name__, e)
            return False

    def _base_pack_path(self, name):
        return os.path.join(terraincache.cache_dir(self.user_dir),
                            terraincache.base_key(f"{self.vfs_dir}/{name}", base_ao_vfs(self.base_px)) + ".dds")

    def _base_revisited(self, anchor, cx, cy, bk, photo, rev=0):
        """The block's photo from the revisit cache under this session's name (base_name, rev), then its packed copy
        (the newer file, as write_base orders them), its rgb into photo: the file name, or None."""
        try:
            hit = revisitmod.load(self.cache_dir, "basephoto", bk)
            if hit is None:
                return None
            blobs, _extra = hit
            if "photo" not in blobs or (not terraincache.NO_PACK and "base.dds" not in blobs):
                return None
            name = self.base_name((anchor.id, cx, cy), rev)
            path = os.path.join(self.out_dir, name)
            ph = blobs["photo"]
            data = ph.read() if isinstance(ph, revisitmod.Side) else ph
            with Image.open(io.BytesIO(data)) as im:
                rgb = np.asarray(im.convert("RGB"), np.uint8)
            if rgb.shape[:2] != (self.base_px, self.base_px):
                return None
            revisitmod.place(ph, path)              # (a Side hard-linked: the game only reads it)
            canopy = CanopyLater.of(rgb, blobs)
            if "base.dds" in blobs:         # (after the photo: the cache entry must be the newer file; its own copy)
                b = blobs["base.dds"]
                os.makedirs(terraincache.cache_dir(self.user_dir), exist_ok=True)
                Server._record_pack(self, name)
                revisitmod.place(b.read() if isinstance(b, revisitmod.Side) else b, self._base_pack_path(name))
        except Exception as e:          # (painted again rather than no photo)
            log.info("revisit: base photo %s not taken: %s: %s", (anchor.id, cx, cy), type(e).__name__, e)
            return None
        key = (anchor.id, cx, cy)           # (final when kept: nothing to render again, base_refresh)
        self.base_pending[key] = frozenset()
        self.base_stale.discard(key)
        photo.append(rgb)
        with self.base_lock:    # (the stand-ins of the blocks after it take its overlap, as write_base's)
            self.recent_full.append((anchor.id, cx, cy, rgb, canopy))
        log.info("base photo %s from the revisit cache", (anchor.id, cx, cy))
        return name

    # (the generated ground's canopy version of a kept photo, for the stand-ins pasted from it, which write_quick_base
    # fades as the photo's packed copy is: where it differs from the photo, a bit mask, and the canopy version there, a
    # JPEG as the photo's; restored over the photo's own decoded texels)
    @staticmethod
    def _canopy_blobs(rgb, canopy):
        """{blob name: bytes} of the canopy version of photo rgb (both exact, as write_base made them)."""
        import zlib
        rgb, canopy = np.asarray(rgb, np.uint8), np.asarray(canopy, np.uint8)
        d = canopy != rgb
        diff = d[..., 0] | d[..., 1] | d[..., 2]
        return {"canopy.mask": zlib.compress(np.packbits(diff).tobytes(), 6),
                "canopy.jpg": terraincache.stored_photo(canopy)}

    @staticmethod
    def _canopy_blob(rgb, blobs):
        """The canopy version of the kept photo rgb (as decoded) from its blobs (_canopy_blobs), or None."""
        import zlib
        if "canopy.mask" not in blobs or "canopy.jpg" not in blobs:
            return None
        try:
            m, j = blobs["canopy.mask"], blobs["canopy.jpg"]
            m = m.read() if isinstance(m, revisitmod.Side) else m
            j = j.read() if isinstance(j, revisitmod.Side) else j
            n = rgb.shape[0] * rgb.shape[1]
            diff = np.unpackbits(np.frombuffer(zlib.decompress(m), np.uint8))[:n]
            with Image.open(io.BytesIO(j)) as im:
                c = np.asarray(im.convert("RGB"), np.uint8)
            if c.shape != rgb.shape or diff.size != n:
                return None
            return np.where(diff.reshape(rgb.shape[:2])[..., None].astype(bool), c, rgb)
        except Exception as e:          # (its stand-ins unfaded then; the photo and its packed copy as kept)
            log.debug("revisit: canopy version: %s: %s", type(e).__name__, e)
            return None

    def _base_keep(self, anchor, cx, cy, bk, name, f0, canopy=None):
        """The block's photo just made kept in the revisit cache when it is final (see base_revisit_key); canopy:
        (its rgb, its canopy version) (write_base canopy_out), kept with it."""
        key = (anchor.id, cx, cy)
        if self.base_pending.get(key) or key in self.base_stale or not revisitmod.all_complete(f0):
            return
        size = self.layout.block * heightmap.SQUARE
        if not self._photo_data_cached(anchor, cx - size / 2 - BASE_SHIFT_M, cy - size / 2 - BASE_SHIFT_M, size):
            return
        path = os.path.join(self.out_dir, name)
        blobs = {"photo": revisitmod.Side(path)}
        if not terraincache.NO_PACK:
            pack = self._base_pack_path(name)
            if not os.path.exists(pack):
                return
            with open(pack, "rb") as f:     # (bytes: a file of its own in the revisit cache, not a link)
                blobs["base.dds"] = f.read()
        if canopy is not None and np.shape(canopy[0]) == np.shape(canopy[1]):
            try:
                blobs.update(Server._canopy_blobs(*canopy))
            except Exception as e:      # (kept without it: its stand-ins unfaded)
                log.debug("revisit: canopy version of %s: %s: %s", key, type(e).__name__, e)
        if os.path.exists(path):
            revisitmod.store(self.cache_dir, "basephoto", bk, blobs)

    def _base_elsewhere(self, anchor, cx, cy, pool, photo, plain=False, rev=0, canopy_out=None, snow=SNOW_LIVE):
        """write_base in a block process (blockworker.base_photo): the file name, or None when it lacked an imagery
        tile on disk or failed (then rendered here). With the imagery analyses on, from this process's finished tiles
        on disk (tex["fin"], Imagery.finished_only: as write_base here would render it); one not finished yet fails
        it, and then plain (a block the player waits for) renders it there without them, refreshed later
        (base_stale). Every block's photo was rendered twice before (there without them, here with them: 2 x 12 MB
        of PNG and 2 x 5.6 MB of the game's packed copy a block, 2026-11-04)."""
        im = self.imagery
        ck = {"canopy_out": canopy_out} if canopy_out is not None else {}
        if snow is SNOW_LIVE:
            snow = Server.base_snow(self, anchor, cx, cy)
        if self.deshadow is not None or self.colormatch is not None:
            name = self._base_in(anchor, cx, cy, pool, photo,
                                 {s.name: im._fin_sigs.setdefault(s.name, im._fin_sig(s)) for s in im.chain}, rev,
                                 **ck, snow=snow)
            if name is not None or not plain:
                return name
        return self._base_in(anchor, cx, cy, pool, photo, None, rev, **ck, snow=snow)

    def _base_in(self, anchor, cx, cy, pool, photo, fin, rev=0, canopy_out=None, *, snow):
        size = self.layout.block * heightmap.SQUARE
        key = (anchor.id, cx, cy)
        name = self.base_name(key, rev)
        im = self.imagery
        tex = {"chain": [s.name for s in im.chain], "tone": self.tone, "leaf_on": im.leaf_on,
               "season_mode": im.season_mode, "snow": snow}
        if fin:
            tex["fin"] = fin
        Server._record_pack(self, name)        # (the block process writes its pack, or this one: pack_here)
        pack_here = bc7.gpu_ok()        # (this process's GPU, the server's one device: the block process has none)
        try:
            got = pool.submit(blockworker.base_photo, anchor.lat, anchor.lon, cx - size / 2 - BASE_SHIFT_M,
                              cy - size / 2 - BASE_SHIFT_M, size,
                              BASE_RENDER_PX, tex, bool(self.buildings and self.mapdata is not None), anchor.zooms[0],
                              os.path.join(self.out_dir, name),
                              (self.user_dir, f"{self.vfs_dir}/{name}", base_ao_vfs(self.base_px), BASE_AO),
                              fuel_pads=self.block_fuel_pads(anchor, cx, cy, size), out_px=self.base_px,
                              allow_none=Server._none_ok(self, key), pack=not pack_here,
                              **({"trees": getattr(self, "veg", None) is not None, "canopy": canopy_out is not None}
                                 if genground.ON else {})).result()
        except Exception as e:
            log.info("base photo %s in the block process: %s", key, e)
            return None
        if got == "none":               # (texels no imagery covered: refused, BASE_NONE_TRIES)
            Server._refuse_none(self, key)
            return None
        if got is None:
            return None
        revisitmod.received(got)        # (the block process's faults, in the scope that keeps the photo: rule K)
        rgb, _, pending = got[:3]
        if pack_here:
            Server._base_pack(self, name, rgb, got[3] if len(got) > 3 else None, size)
        if canopy_out is not None:      # (its canopy version: the revisit cache's, _base_keep)
            canopy_out.append(got[3] if len(got) > 3 else None)
        self._base_kept(anchor, cx, cy, pending)
        if not fin and (self.deshadow is not None or self.colormatch is not None):
            # (rendered without the imagery analyses, which live in this process: rendered again here with them,
            # base_refresh, as a photo rendered before they were done)
            self.base_stale.add(key)
        photo.append(rgb)
        self.base_worker += 1
        return name

    def _base_kept(self, anchor, cx, cy, pending):
        """A base photo was rendered with these (imagery.render pending) still to come: base_refresh renders it
        again once they are here."""
        key = (anchor.id, cx, cy)
        was, self.base_pending[key] = self.base_pending.get(key), frozenset(pending)
        if surfacemod.PHOTO_ROADS_PENDING not in pending and genground.GEN_PENDING not in pending \
                and self.base_ready(anchor, cx, cy):
            self.base_stale.discard(key)
        elif isinstance(self.base_stale, BaseStale):
            # (the render's own re-mark, its block still pending as it was: not news for the block's wait,
            # base_refresh; another pending set, another photo of it (a rebuild's) meanwhile: news)
            self.base_stale.add(key, news=was != self.base_pending[key])
        else:
            self.base_stale.add(key)
        area = getattr(self, "_roadsurf_area", None)     # (tests hand in a stand-in server)
        if area is not None:
            area(anchor, cx, cy)

    ROADSURF_RESEND_S = 60.0        # s before a cell is handed to roadsurf again (another photo of it: more tiles here)

    def _roadsurf_area(self, anchor, cx, cy):
        """A block's photo was rendered (its z17 tiles fetched, or some of them): the untagged minor roads of the cells
        under it judged from the tiles on the disk (roadsurf.py) in a road process, nothing waiting on it (their
        verdicts are used from the next start). A cell is handed over again after ROADSURF_RESEND_S with a later photo
        of it (the road process measures it once its tiles are there, roadsurf.measure_area)."""
        if not roadsurfmod.ON or self.road_pool is None or self.mapdata is None:
            return
        size = self.layout.block * heightmap.SQUARE
        la, lo, _ = anchor.frame.enu_to_geodetic(np.array([cx - size / 2, cx + size / 2]),
                                                 np.array([cy - size / 2, cy + size / 2]), np.zeros(2))
        lat0, lat1 = float(min(la)), float(max(la))
        lon0, lon1 = float(min(lo)), float(max(lo))
        try:
            cells = {str(mapcells.cell_of(a, b)) for a in (lat0, lat1) for b in (lon0, lon1)}
        except ValueError:
            return
        sent = self.__dict__.setdefault("_roadsurf_sent", {})
        now = time.monotonic()
        if all(now - sent.get(c, -1e9) < self.ROADSURF_RESEND_S for c in cells):
            return
        for c in cells:
            sent[c] = now
        try:
            self.road_pool.submit(blockworker.roadsurf_area, lat0, lon0, lat1, lon1)
        except Exception as e:      # (a refinement for the next start: never this one's failure)
            log.debug("road surfaces of the block %s: %s", (anchor.id, cx, cy), e)

    def _finish_heightmap(self, anchor, cx, cy, info, t0, base=None, urgent=False, lane=None, base_wait=None, ground=False):
        """_finish_heightmap_now; a block the game asked for (urgent) waiting for its photo: urgent work (urgency.py),
        the background jobs in this process wait to start meanwhile (its stand-in photo, 0.2 s of work, took 5 s and
        more beside the far tiles' and the vegetation's, the edge guard holding the car at 130-175 mph, 2026-10-31)."""
        if urgent and base is not None and not base.done():
            with urgencymod.urgent():
                return self._finish_heightmap_now(anchor, cx, cy, info, t0, base, lane, base_wait, ground)
        return self._finish_heightmap_now(anchor, cx, cy, info, t0, base, lane, base_wait, ground)

    def _finish_heightmap_now(self, anchor, cx, cy, info, t0, base=None, lane=None, base_wait=None, ground=False):
        """The base photo (detail mode; rendered here: the imagery corrections live in this process; base: its
        future from _base_photo, started with the heights), the timings. base_wait: s it waits for the photo at most
        (default by speed: BASE_FAST_WAIT_S / BASE_WAIT_S)."""
        if getattr(base, "kept", False):
            # (a kept photo from the revisit cache, make_heightmap: one that could not be read after all goes the fast
            # path's skip way, its stand-in now and its photo painted once the mod has it, base_refresh)
            key = (anchor.id, cx, cy)
            concurrent.futures.wait([base], timeout=base_wait)

            def missed(f):
                try:
                    return not f.result()[0]
                except Exception:
                    return True
            def skip(f):
                if missed(f):
                    self.base_stale.add(key)
                    self.base_skipped.add(key)
            if base.done():                 # (one decision: a miss after it is the done callback's and the guard below)
                if missed(base):
                    skip(base)
                    base = None
            else:
                base.add_done_callback(skip)
            base_wait = 0.0                 # (waited for already: the rest below at once)
        if base is not None:
            t1 = time.perf_counter()
            if not base.done():
                # below FAST_BASE_V it waits for its own photo (BASE_WAIT_S at most): sent before it, each block's
                # ground swapped twice (stand-in, then the photo) and flashed at each (the user at 57-124 mph, 2026-10-30)
                concurrent.futures.wait([base], timeout=base_wait if base_wait is not None
                                        else BASE_FAST_WAIT_S if self.fast else BASE_WAIT_S)
            quick = None
            early = self.quick_futs.pop((anchor.id, cx, cy), None)
            if not base.done() and early is not None:
                try:
                    quick = early.result(timeout=STANDIN_WAIT_S)
                except concurrent.futures.TimeoutError:
                    quick = None        # (the block goes without it: _quick_later / the photo when done)
                except Exception as e:
                    log.info("stand-in photo %s: %s", (anchor.id, cx, cy), e)
                info["stages"]["baseQuick"] = time.perf_counter() - t1
            if not base.done() and not quick and early is None and getattr(self, "speed", 0.0) < QUICK_SYNC_MAX_V \
                    and self.imagery is not None:     # (an early one tried: not again here, _quick_later)
                quick = self._quick_once(anchor, cx, cy, lambda: self._far_quick(anchor, cx, cy) or (
                    self._quick_elsewhere(anchor, cx, cy, lane) if lane == LANE_REQUEST else None)
                    or self.write_quick_base(anchor, cx, cy))
                info["stages"]["baseQuick"] = time.perf_counter() - t1
            if not quick and ground and not base.done():
                # (a teleport's first block, no imagery stand-in (its imagery not on disk, or the early one late): the
                # stand-in from its own ground layers, l0roads.py; the car is placed now and the photo comes as
                # block_base)
                quick = self.write_ground_base(anchor, cx, cy, info)
                info["stages"]["baseGround"] = time.perf_counter() - t1
            if not base.done() and not quick and early is None and getattr(self, "speed", 0.0) < QUICK_SYNC_MAX_V \
                    and self.imagery is not None:
                if not quick and not self.fast:
                    # (no stand-in to show: slower, the photo is waited for, BASE_NO_STANDIN_MAX_S at most: without a
                    # limit an imagery host that kept failing held the block and the car at the edge for good,
                    # "paused until the server answers terrain requests", a player in Nova Scotia, 2026-11-03)
                    concurrent.futures.wait([base], timeout=BASE_NO_STANDIN_MAX_S)
            if not base.done():
                # the block goes now with a stand-in photo (below QUICK_SYNC_MAX_V made first: sent without one, the
                # ground the last blocks had already shown went to the flat base until it came, "it flashes already
                # painted ground", the user at 230 mph, 2026-10-30; faster, right after it) and its own when done
                info["base"] = quick
                if not quick:
                    self.quick_pool.submit(self._quick_later, anchor, cx, cy)
                info["stages"]["baseWait"] = time.perf_counter() - t1
                info["stages"]["baseLater"] = 1.0
                base.add_done_callback(lambda f, key=(anchor.id, cx, cy): self._base_later(key, f))
                info["seconds"] = time.perf_counter() - t0
                info["zoom"] = anchor.hm_zoom
                return info
            got = base.result()
            info["base"], photo, info["stages"]["baseRender"] = got[:3]
            info["stages"]["baseWait"] = time.perf_counter() - t1
            if not info["base"] and getattr(base, "kept", False):
                # (a kept photo that could not be read, done between the checks above: its stand-in, as a skipped one's)
                self.base_stale.add((anchor.id, cx, cy))
                self.base_skipped.add((anchor.id, cx, cy))
                self.quick_pool.submit(self._quick_later, anchor, cx, cy)
            if photo and info.get("layers") and info.get("ter"):
                try:                # lawns only where the photo is green (before the game reads the block)
                    surfacemod.photo_lawns(self.out_dir, info["ter"], info["layers"], photo[0])
                except Exception as e:
                    log.info("photo lawns %s: %s", (anchor.id, cx, cy), e)
                Server._snow_layers(self, anchor, cx, cy, info, got[3] if len(got) > 3 else None)
        elif (anchor.id, cx, cy) in self.base_skipped and self.near_visual == "detail" and self.imagery is not None:
            # a block built ahead (a fast player's prefetch, not waited on yet) gets its stand-in before it is ready:
            # made after it, the mod could take the block first and show the level's green base until it came (a
            # player at 170 mph: road, brown, green, road again; 2026-10-30). Its own photo: base_refresh. Faster than
            # QUICK_SYNC_MAX_V: after it (on its own thread): made before it, the prefetch fell behind at 500 mph (the car
            # held 40 s of 90 against none); at 170 mph no hold, roads 1.2 km ahead.
            early = self.quick_futs.pop((anchor.id, cx, cy), None)
            if early is not None:
                t1 = time.perf_counter()
                try:
                    info["base"] = early.result(timeout=STANDIN_WAIT_S)
                except concurrent.futures.TimeoutError:
                    self.quick_pool.submit(self._quick_later, anchor, cx, cy)
                except Exception as e:
                    log.info("stand-in photo %s: %s", (anchor.id, cx, cy), e)
                info.setdefault("stages", {})["standIn"] = time.perf_counter() - t1
            elif getattr(self, "speed", 0.0) < QUICK_SYNC_MAX_V:
                # (in the block's own process when it can: just done with its heights; here it took 2-6 s, 2026-10-31)
                info["base"] = self._quick_once(anchor, cx, cy, lambda: self._far_quick(anchor, cx, cy) or (
                    self._quick_elsewhere(anchor, cx, cy, lane) if lane is not None else None)
                    or self.write_quick_base(anchor, cx, cy))
            else:
                self.quick_pool.submit(self._quick_later, anchor, cx, cy)
        info["seconds"] = time.perf_counter() - t0
        info["zoom"] = anchor.hm_zoom
        return info

    def _photo_lawns(self, key, ter, layers, rgb, info=None, snow=None):
        if key in self.hm_committed:            # (in use since it was asked for: its .ter is the engine's, _base_later)
            return
        try:
            surfacemod.photo_lawns(self.out_dir, ter, layers, rgb)
        except Exception as e:
            log.info("photo lawns %s: %s", key, e)
        anchor = self.anchors.get(key[0]) if info is not None else None
        if anchor is not None and key not in self.hm_committed:
            Server._snow_layers(self, anchor, key[1], key[2], info, snow)

    def _snow_layers(self, anchor, cx, cy, info, spec):
        """Winter: the block's samples under deep snow to the snow layer (surface.snow_layers), from the snow its photo
        was made with (spec: the photo job's snapshot, _base_photo's 4th; never a sample of its own) at the block's own
        heights (its .ter). Before the game reads the block, as the lawns. Called as Server._snow_layers(self, ...)."""
        if spec is None or not info.get("ter") or not info.get("layers") or info.get("zBase") is None:
            return 0
        try:
            sq = heightmap.SQUARE
            size = self.layout.block * sq
            x0, y0 = cx - size / 2 - BASE_SHIFT_M, cy - size / 2 - BASE_SHIFT_M
            step = 16
            U, _n, _idx = surfacemod.ter_heights(self.out_dir, info["ter"], info["zBase"], info["maxHeight"], step)
            look = snowcovermod.look(spec, anchor.frame, x0, y0, size, U, x0 + 0.5 * sq, y0 + 0.5 * sq, step * sq)
            return surfacemod.snow_layers(self.out_dir, info["ter"], info["layers"], look, x0, y0, sq) if look else 0
        except Exception as e:
            log.info("snow layers %s: %s", (anchor.id, cx, cy), e)
            return 0

    def _quick_later(self, anchor, cx, cy):
        """quick_pool: a block sent without its photo gets its stand-in (write_quick_base) onto its entry and to the mod
        (block_base) unless its own photo came first. Off the block's thread: made there it held each block ~1.5 s,
        and at 500 mph the car waited 12.5 s a run for ground instead of none (2026-10-30)."""
        key = (anchor.id, cx, cy)
        info = self.hm.get(key)
        if info is not None and info.get("base"):
            return                              # (its own photo came while this waited its turn)
        name = self._quick_once(anchor, cx, cy, lambda: self._far_quick(anchor, cx, cy)
                                or self._quick_elsewhere(anchor, cx, cy, LANE_PREFETCH)
                                or self.write_quick_base(anchor, cx, cy))
        conns = [c for c in list(self.connections) if getattr(c, "loop", None) is not None]
        if not name or not conns:
            return
        size = self.layout.block * heightmap.SQUARE

        def apply(left=8):
            info = self.hm.get(key)
            if info is None and left > 0:       # (the block's entry is stored just after it is built)
                conns[0].loop.call_later(0.25, apply, left - 1)
                return
            if info is None or info.get("base"):
                return                          # (gone, or its own photo is here already)
            info["base"] = name
            self.note_base(key, name)
            for c in list(self.connections):
                c.send({"type": "block_base", "anchorId": key[0], "cx": key[1], "cy": key[2],
                        "base": f"{self.vfs_dir}/{name}", "baseSize": size})
        try:
            conns[0].loop.call_soon_threadsafe(apply)
        except RuntimeError:
            pass                                # (the loop has closed)

    def _base_later(self, key, fut, tries=4):
        """A block sent without its photo (not done BASE_WAIT_S after its heights): the photo, once rendered, onto the block's entry (later
        terrain_ready answers) and to the mod (block_base: the block in use takes it now, a ready one at its commit)."""
        try:
            got = fut.result()
            name, photo = got[0], got[1]
            snow = got[3] if len(got) > 3 else None     # (the photo's snow: its .ter's snow layer, _snow_layers)
        except Exception:
            return
        conns = [c for c in list(self.connections) if getattr(c, "loop", None) is not None]
        if not name or not conns:
            return
        size = self.layout.block * heightmap.SQUARE
        loop = conns[0].loop

        def apply(left=tries):
            info = self.hm.get(key)
            if info is None and left > 0:       # (the block's entry is stored just after it is built)
                loop.call_later(0.25, apply, left - 1)
                return
            self.note_base(key, name)
            if info is not None and (not info.get("base") or info["base"] == self.quick_base_name(key)):
                info["base"] = name
                Server._base_snow_recheck(self, key, info)      # (a late photo: the same re-check, on the loop)
                if photo and info.get("layers") and info.get("ter") and key not in self.hm_committed:
                    # lawns only where the photo is green (_finish_heightmap), in time for a block not committed
                    # yet (the mod reads its .ter at the commit); off the event loop (7.6 s of a Steam Deck's loop in
                    # a drive). Never a block in use: the engine watches its .ter, reloaded it when patched here and
                    # froze in its TextureCooker (a pads refresh's block whose photo came a second after it, Billings
                    # 2026-11-11: "File changed [hm_2_0_384_5.ter]", the game hung)
                    self.quick_pool.submit(self._photo_lawns, key, info["ter"], info["layers"], photo[0], info, snow)
            for c in list(self.connections):    # (the mod drops another anchor's)
                c.send({"type": "block_base", "anchorId": key[0], "cx": key[1], "cy": key[2],
                        "base": f"{self.vfs_dir}/{name}", "baseSize": size})
        try:
            loop.call_soon_threadsafe(apply)
        except RuntimeError:
            pass                                # (the loop has closed)

    def base_name(self, key, rev=0):
        ext = terraincache.PHOTO_EXT
        return self.hm_stem(key) + (f"_base{ext}" if not rev else f"_base_r{rev}{ext}")

    def quick_base_name(self, key):
        return self.hm_stem(key) + "_base_q" + terraincache.PHOTO_EXT

    def _stand_in(self, anchor, cx, cy):
        """A requested block's stand-in photo made beside its heights (fast): from the far tiles' textures here when
        they cover the block (_far_quick), else in the prefetch lane's process, else here; its file name or None."""
        return self._quick_once(anchor, cx, cy, lambda: self._far_quick(anchor, cx, cy)
                                or self._quick_elsewhere(anchor, cx, cy, LANE_PREFETCH, self.photo_pool)
                                or self.write_quick_base(anchor, cx, cy))

    def _far_quick(self, anchor, cx, cy):
        """write_quick_base from the last photos' overlap and the far tiles' textures alone (no imagery tile read or
        fetched: ~0.2-1 s here), or None when they cover less than FAR_STANDIN_MIN_SHARE of the block."""
        if not FAR_STANDIN or self.near_visual != "detail" or self.imagery is None:
            return None
        return self.write_quick_base(anchor, cx, cy, far_only=True)

    def far_standin_tiles(self, anchor, x0, y0, size):
        """The far tiles' textures over the square [x0, x0 + size]² of anchor's frame, coarsest first (the finer drawn
        over them): [(DDS path, footprint x0, y0, size)] for earthfast.far_standin. The anchor's own tiles (a global
        tile's texture is a Mercator square of another frame)."""
        x1, y1 = x0 + size, y0 + size
        items, tiles = [], getattr(self, "tiles", None) or {}     # (a test's stand-in server may have none)
        for _ in range(3):              # (the event loop adds and evicts tiles meanwhile)
            try:
                items = list(tiles.items())
                break
            except RuntimeError:
                continue
        rows = []
        for ck, info in items:
            t = getattr(info, "tile", None)
            if ck[0] != anchor.id or not getattr(info, "texture", None) or t is None or isinstance(t, farfield.GTile):
                continue
            node = t.base if isinstance(t, farfield.Piece) else t
            bx0, by0, bx1, by1 = node.bbox
            if bx1 <= x0 or bx0 >= x1 or by1 <= y0 or by0 >= y1:
                continue
            rows.append((-node.size, str(ck[1]), os.path.join(self.out_dir, info.texture), float(bx0), float(by0),
                         float(node.size)))
        rows.sort()
        return [r[2:] for r in rows]

    def _quick_once(self, anchor, cx, cy, make):
        """make() (a block's stand-in photo: its file name or None) once per block: a caller while it is being made
        waits for it (QUICK_SHARE_WAIT_S at most), one after takes the file made. The early stand-in, the provisional
        block's, the finished block's and _quick_later each made their own: up to 5 of one block, two at once, ~100
        stand-ins at 2-9 s for 26 blocks of a 6 min drive (nyc_speed.py --cold, 2026-11-02)."""
        fast.require(578, "shared stand-in photo")
        return fast._ef.standin_once(self, (anchor.id, cx, cy), make, QUICK_SHARE_WAIT_S, QUICK_MADE_KEPT)

    def _quick_elsewhere(self, anchor, cx, cy, lane, pool=None):
        """write_quick_base in the block's own lane process (idle once its heights are built: blockworker.base_photo
        quick), at FAST_BASE_V and over or when no recent full photo overlaps it (those pasted in need this process;
        at speed every block overlaps the last and the stand-in here took 5-7 s): the file name, or None
        (then here). Its road paint, 0.1 s alone, took 3.7 s here at 185 mph beside the rest (2026-10-31)."""
        if not URGENT_ELSEWHERE or not self.block_pools or self.imagery is None:
            return None
        size = self.layout.block * heightmap.SQUARE
        with self.base_lock:
            recent = list(self.recent_full)
        if getattr(self, "speed", 0.0) < FAST_BASE_V and any(
                aid == anchor.id and abs(ocx - cx) < size and abs(ocy - cy) < size for aid, ocx, ocy, *_ in recent):
            return None                 # (slower: the overlap pasted in here; faster, every block overlaps the last)
        key = (anchor.id, cx, cy)
        name = self.quick_base_name(key)
        im = self.imagery
        tex = {"chain": [s_.name for s_ in im.chain], "tone": self.tone, "leaf_on": im.leaf_on,
               "season_mode": im.season_mode}
        t0 = time.perf_counter()
        Server._record_pack(self, name)        # (the block process writes its pack, or this one: pack_here)
        pack_here = bc7.gpu_ok()        # (this process's GPU, the server's one device: _base_in)
        try:
            got = (pool or self.block_pools[lane][0]).submit(
                blockworker.base_photo, anchor.lat, anchor.lon, cx - size / 2 - BASE_SHIFT_M,
                cy - size / 2 - BASE_SHIFT_M, size, QUICK_BASE_PX, tex, False, anchor.zooms[0],
                os.path.join(self.out_dir, name), (self.user_dir, f"{self.vfs_dir}/{name}", base_ao_vfs(self.base_px),
                                                   BASE_AO), out_px=self.base_px, quick=True,
                pack=not pack_here).result()
        except Exception as e:
            log.info("quick base photo %s in the block process: %s", key, e)
            return None
        if got is None:
            log.info("quick base photo %s: not in the block process (an imagery tile not on disk)", key)
            return None
        if pack_here:
            Server._base_pack(self, name, got[0], None, size)
        log.info("quick base photo %s in the block process in %.2f s", key, time.perf_counter() - t0)
        return name

    def _base_pack(self, name, rgb, canopy, size):
        """The packed copy (terraincache.base_entry) of base photo `name`, which a block process rendered and wrote
        without one (blockworker.base_photo pack=False): encoded here on this process's GPU, the server's one device
        (fast.gpu_owner; on a Steam Deck driving, bc7.dds then encodes it on the CPU here). canopy: its canopy version
        (the generated ground's mip fade) or None. Raises as base_entry does but for OSError (logged: as write_base)."""
        args = (self.user_dir, f"{self.vfs_dir}/{name}", base_ao_vfs(self.base_px), rgb, BASE_AO)
        if canopy is not None:
            args += ((canopy, size / np.shape(rgb)[0]),)
        try:
            terraincache.base_entry(*args)
        except OSError as e:
            log.info("terrain cache for %s: %s", name, e)

    def write_ground_base(self, anchor, cx, cy, info):
        """L0 ground: a block's stand-in photo from its own ground layers (l0roads.ground_photo: the materials' colours,
        slope-shaded), packed for the game like the photo, under a new name each time (a file the game has read is
        never written again); the file name, or None. For a teleport's first block on a cold place: its imagery
        stand-in could not be made (not on disk), and the car waited up to BASE_NO_STANDIN_MAX_S for the photo (11-13 s
        teleports in Pittsburgh, Genoa, Woodland Park, 2026-11-11). Its own photo follows (block_base)."""
        key = (anchor.id, cx, cy)
        ter = info.get("ter")
        if not l0roads.GROUND_ON or not ter or self.near_visual != "detail":
            return None
        t0 = time.perf_counter()
        try:
            rgb = l0roads.ground_photo(os.path.join(self.out_dir, ter), info["q"], anchor.lat, anchor.lon,
                                       info.get("surfaceComplete") is not False, self.base_px, heightmap.SQUARE)
            name = f"{self.hm_stem(key)}_base_g{next(self.ter_serial)}{terraincache.PHOTO_EXT}"
            path = os.path.join(self.out_dir, name)
            tmp = staging.tmp_for(path)
            with open(tmp, "wb") as f:
                f.write(terraincache.stored_photo(rgb))
            staging.replace(tmp, path)
            Server._record_pack(self, name)
            args = (self.user_dir, f"{self.vfs_dir}/{name}", base_ao_vfs(self.base_px), rgb, BASE_AO)
            pool = self.block_pools[LANE_PREFETCH][0] if (URGENT_ELSEWHERE and self.block_pools and
                                                          not bc7.gpu_ok()) else None
            if pool is not None:        # (the CPU's BC7 encode on a block process's core, as write_quick_base)
                pool.submit(blockworker.base_entry, *args).result()
            else:
                terraincache.base_entry(*args)
        except Exception as e:          # (waited for the photo then, as before)
            log.info("ground stand-in %s: %s: %s", key, type(e).__name__, e)
            return None
        with self.base_lock:
            self.ground_bases.setdefault(key, []).append(name)
        log.info("ground stand-in photo %s in %.2f s (its imagery not on disk)", key, time.perf_counter() - t0)
        return name

    def write_quick_base(self, anchor, cx, cy, far_only=False):
        """A block's stand-in photo while its own is drawn: the last full photos' overlap, then the far tiles' textures
        on disk (far_standin_tiles: what the far field showed there, often sharper than the imagery pass), then the
        aerial imagery alone at QUICK_BASE_PX (no roofs, painted roads or rock) where they have none, packed for the
        game like the photo. A block sent without its photo showed the level's flat green base until the photo came
        (GitHub #548: at ~155 mph the outback flashed between red desert and green). far_only: no imagery pass (no
        imagery read or download); None unless the overlap and the far textures cover FAR_STANDIN_MIN_SHARE of it.
        The file name, or None. Never final: a stand-in's name (quick_base_name), its own photo comes after it."""
        size = self.layout.block * heightmap.SQUARE
        x0, y0 = cx - size / 2 - BASE_SHIFT_M, cy - size / 2 - BASE_SHIFT_M
        key = (anchor.id, cx, cy)
        try:
            # the last full photos' overlap first: the block moves on every 128 m, and ground already shown with its
            # photo turned to the stand-in (or the flat base) with each new block (the user, 2026-10-30: "it flashes
            # already painted/loaded terrain instead of new terrain")
            n = self.base_px
            sc = n / size
            tq = [("start", time.perf_counter())]
            with self.base_lock:
                recent = list(self.recent_full)
            recent = [canopy_now(r, anchor.id, cx, cy, size) for r in recent]
            fast.require(564, "terrain base overlap")
            overlap = fast._ef.BlockPhotoOverlap(recent, anchor.id, cx, cy, n, sc)
            fill = None
            if not overlap.complete:
                tq.append(("overlap", time.perf_counter()))
                far, far_n, tiles = None, 0, []
                if FAR_STANDIN:
                    fast.require(597, "far tile stand-in")
                    tiles = self.far_standin_tiles(anchor, x0, y0, size)
                    if tiles:
                        # (at the photo's own size: the engine refuses another, "dont have required size of 4096-4096")
                        far, far_n = fast._ef.far_standin(tiles, x0, y0, size, n)
                    tq.append((f"far({len(tiles)} tiles, {far_n / (n * n):.0%})", time.perf_counter()))
                # (the share of the block neither the overlap nor the far textures cover)
                bare = (1.0 - overlap.share) * (1.0 - far_n / (n * n))
                if far_n == n * n or (far_only and far_n and bare <= 1.0 - FAR_STANDIN_MIN_SHARE):
                    fill = far              # (holes filled from round them: far_standin)
                elif far_only:
                    return None
                else:
                    with (self.deshadow.no_wait() if self.deshadow is not None else contextlib.nullcontext()):
                        small, used = self.imagery.render(anchor.frame, x0, y0, size, QUICK_BASE_PX, set())
                    tq.append(("imagery", time.perf_counter()))
                    if not used or used.get("none"):
                        # Missing source pixels are the renderer's brown fill: the far textures' alone then (their
                        # holes filled from round them), else none
                        if not far_n:
                            return None
                        fill = far
                    else:
                        small = np.asarray(small, np.uint8)
                        fill = surfacemod.enlarge(small, n)
                        tq.append(("enlarge", time.perf_counter()))
                        if far_n:           # (the far textures' texels over the imagery pass where they have them)
                            fill, _ = fast._ef.far_standin(tiles, x0, y0, size, n, np.ascontiguousarray(fill, np.uint8))
            rgb, canopy = overlap.paste(fill)
            tq.append(("paste", time.perf_counter()))
            name = self.quick_base_name(key)
            path = os.path.join(self.out_dir, name)
            tmp = staging.tmp_for(path)
            with open(tmp, "wb") as f:
                f.write(terraincache.stored_photo(rgb))
            staging.replace(tmp, path)
            tq.append(("png", time.perf_counter()))
            Server._record_pack(self, name)
            args = (self.user_dir, f"{self.vfs_dir}/{name}", base_ao_vfs(self.base_px), rgb, BASE_AO)
            if canopy is not None and genground.ON:
                args += ((canopy, size / n),)
            # (the CPU's BC7 encode on a block process's core: ~1 s here beside the rest; not an early stand-in, which
            # its block waits for: there it queued behind that process's blocks)
            pool = self.block_pools[LANE_PREFETCH][0] if (URGENT_ELSEWHERE and self.block_pools and
                                                          not bc7.gpu_ok() and not far_only) else None
            if pool is not None:
                pool.submit(blockworker.base_entry, *args).result()
            else:
                terraincache.base_entry(*args)
            tq.append(("cache", time.perf_counter()))
            if tq[-1][1] - tq[0][1] > 1.0 or far_only:
                log.info("quick base photo %s in %.2f s: %s (%d px)%s", key, tq[-1][1] - tq[0][1],
                         " ".join(f"{k} {b - a:.2f}" for (_, a), (k, b) in zip(tq, tq[1:])), n,
                         " from the far tiles" if far_only else "")
            return name
        except Exception as e:      # the flat base then, as before
            log.info("quick base photo %s: %s", key, e)
            return None

    def _none_tries(self):
        d = getattr(self, "base_none", None)
        if d is None:                   # (tests hand in a stand-in server)
            d = self.base_none = {}
        return d

    def _none_ok(self, key):
        """May block key's full photo be taken with texels no imagery covered (refused BASE_NONE_TRIES times)?"""
        return Server._none_tries(self).get(key, 0) >= BASE_NONE_TRIES

    def _refuse_none(self, key):
        """A full photo of block key came with uncovered texels: True (refused, rendered again later: base_stale) or False
        (refused BASE_NONE_TRIES times already: taken as it is)."""
        if Server._none_ok(self, key):
            return False
        tries = Server._none_tries(self)
        tries[key] = tries.get(key, 0) + 1
        self.base_stale.add(key)
        return True

    def write_base(self, anchor, cx, cy, pool=None, rev=0, photo=None, quick=False, canopy_out=None, snow=SNOW_LIVE):
        """Detail mode: the block footprint's aerial photo (base_px² PNG, row 0 = north, the same imagery
        chain and corrections as the far tiles), the drawn block's base colour. The game would pack it into
        BC7 on its main thread (1.5 s for a new 1024² photo); terraincache writes that packed texture into
        the game's cache first (~0.4 s here), so the game takes it as it is. Returns the file name, or None
        when no imagery could be rendered (the block keeps the level's neutral base).
        quick (a teleport's provisional first block): without the roofs' mask and the painted roads when the place's
        buildings and roads are not on disk yet (their downloads, and the road widths measured from them, were 20 s
        of a fresh place's 22 s photo on a Deck, before the car could be placed; 2026-10-23); rendered again in full
        once the graded block is in (base_refresh), as for a lazy imagery source.
        With the generated ground on, its canopy version (the forest floor's fade through the packed texture's mips,
        genground.fade_weights) goes into canopy_out (None: there is none). snow: the photo job's snapshot (SNOW_LIVE:
        read now)."""
        size = self.layout.block * heightmap.SQUARE
        x0, y0 = cx - size / 2 - BASE_SHIFT_M, cy - size / 2 - BASE_SHIFT_M
        quick = quick and not self._photo_data_cached(anchor, x0, y0, size)
        if snow is SNOW_LIVE:
            snow = Server.base_snow(self, anchor, cx, cy)
        t0 = time.perf_counter()
        try:
            pending = set()
            rgb = canopy = None
            if genground.ON and not quick:  # the generated ground: Sentinel-2 and the map's regions (genground.py)
                try:
                    cout = []       # (its canopy version: the mip fade, bc7.dds)
                    rgb, used = genground.render(self.imagery, anchor.frame, x0, y0, size, BASE_RENDER_PX,
                                                 self.mapdata, self.surface, self.road_widths, pending,
                                                 getattr(self, "veg", None), canopy_out=cout)
                    canopy = genground.canopy_if_differs(rgb, cout)
                except Exception as e:      # (the Sentinel-2 photo alone then: not kept, rule K)
                    log.info("base photo %s: generated ground: %s: %s", (anchor.id, cx, cy), type(e).__name__, e)
                    revisitmod.fault(here=True)
                    rgb = canopy = None
                    pending.discard(genground.GEN_PENDING)
            if rgb is None:
                with (self.deshadow.no_wait() if self.deshadow is not None else contextlib.nullcontext()):
                    rgb, used = self.imagery.render(anchor.frame, x0, y0, size, BASE_RENDER_PX, pending)
            if used.get("none") and Server._refuse_none(self, (anchor.id, cx, cy)):
                return None
            log.debug("base photo %s r%d: %s", (anchor.id, cx, cy), rev,
                      {k: round(v / (BASE_RENDER_PX * BASE_RENDER_PX), 3) for k, v in used.items()})
        except Exception as e:      # an imagery failure must not cost the terrain
            log.info("base photo %s: %s", (anchor.id, cx, cy), e)
            return None
        name = self.base_name((anchor.id, cx, cy), rev)
        path = os.path.join(self.out_dir, name)
        rgb = np.asarray(rgb, np.uint8)
        stamps = [("imagery", time.perf_counter())]

        def prepare(rgb):
            if self.buildings and self.mapdata is not None and not quick:   # no roofs beside the 3D buildings
                try:
                    mask = buildingsmod.photo_mask(anchor.frame, x0, y0, size, BASE_RENDER_PX, self.mapdata)
                    if mask is not None:
                        rgb = buildingsmod.fill_photo(rgb, mask, size, BASE_RENDER_PX)
                except Exception as e:      # the photo stays as it is (not kept: rule K)
                    log.info("base photo %s: building mask: %s", (anchor.id, cx, cy), e)
                    revisitmod.fault(here=True)
            if roadsmod.ROADS_IN_GROUND and not quick:      # the photo's own pavement beside the drawn roads
                try:
                    rgb = surfacemod.unghost_square(rgb, anchor.frame, x0, y0, size, self.surface, self.road_widths)
                except Exception as e:      # the photo stays as it is (not kept: rule K)
                    log.info("base photo %s: road ghosts: %s", (anchor.id, cx, cy), e)
                    revisitmod.fault(here=True)
            return rgb

        def detail(rgb):
            stamps.append(("buildings", time.perf_counter()))
            if roadsmod.ROADS_IN_GROUND and not quick:      # the carriageways in the ground (surface.photo_roads)
                try:
                    rgb = surfacemod.paint_square(rgb, anchor.frame, x0, y0, size, self.surface, self.road_widths,
                                                  pending=pending)
                except Exception as e:      # the photo stays as it is (not kept: rule K)
                    log.info("base photo %s: roads: %s", (anchor.id, cx, cy), e)
                    revisitmod.fault(here=True)
            stamps.append(("roads", time.perf_counter()))
            xs, ys, step = rockfacemod.block_axes(x0, y0, size, genground.ON)
            try:
                zoom = anchor.zooms[0]
                _, U = heightmap.surface(anchor.frame, lambda la, lo: self.dem.sample(la, lo, zoom), xs, ys)
                rgb = rockfacemod.rock(rgb, anchor.frame, x0, y0, size, U, xs[0], ys[0], step)
            except Exception as e:      # the photo stays as it is (not kept: rule K)
                log.debug("base photo %s: rock faces: %s", (anchor.id, cx, cy), e)
                revisitmod.fault(here=True)
                U = None
            if snow is not None:        # (winter: the far tiles' snow term, after the roads and rock as theirs)
                road = water = None
                if not quick:       # (the paved ground plowed, the mapped water: snowcover.masks)
                    road, water = snowcovermod.masks(anchor.frame, x0, y0, size, rgb.shape[0],
                                                     self.surface if roadsmod.ROADS_IN_GROUND else None,
                                                     self.road_widths, self.mapdata)
                rgb = snowcovermod.apply_kept(snow, rgb, anchor.frame, x0, y0, size, U, xs[0], ys[0], step, road,
                                              water)
            return rgb

        fast.require(564, "terrain base rendering")
        rgb, canopy = fast._ef.block_base_photo(rgb, canopy, self.base_px, prepare, detail)
        # a lazy source (NAIP) not fetched yet for all of it: rendered again once it is (base_refresh)
        # ... and the analyses (de-shadow, colour match) it was rendered without (never waited for)
        key = (anchor.id, cx, cy)
        self._base_kept(anchor, cx, cy, pending)
        if quick:
            self.base_stale.add(key)
        if photo is not None:
            photo.append(rgb)
        with self.base_lock:    # (the stand-ins of the blocks after it take its overlap: write_quick_base)
            self.recent_full.append((anchor.id, cx, cy, rgb, canopy))
        if canopy_out is not None:      # (kept with it in the revisit cache, _base_keep)
            canopy_out.append(canopy)
        t1 = time.perf_counter()
        tmp = staging.tmp_for(path)
        # (terraincache.stored_photo: the game reads the packed cache entry, this file only if that is stale)
        with open(tmp, "wb") as f:
            f.write(terraincache.stored_photo(rgb))
        staging.replace(tmp, path)
        t2 = time.perf_counter()
        try:            # after the photo: the cache entry must be the newer file
            Server._record_pack(self, name)
            args = (self.user_dir, f"{self.vfs_dir}/{name}", base_ao_vfs(self.base_px), rgb, BASE_AO)
            if canopy is not None:      # (the forest floor faded out through the mips, as the far tiles')
                args += ((canopy, size / self.base_px),)
            if pool is not None and not bc7.gpu_ok():   # the CPU's BC7 encode on the block process's core
                pool.submit(blockworker.base_entry, *args).result()
            else:
                terraincache.base_entry(*args)
        except OSError as e:
            log.info("terrain cache for %s: %s", name, e)
        stamps.append(("rock", t1))
        parts = " ".join(f"{k} {b - a:.2f}" for (_, a), (k, b) in zip([("", t0)] + stamps, stamps))
        log.log(logging.INFO if time.perf_counter() - t0 > SLOW_BASE_S else logging.DEBUG,
                "base photo %s r%d in %.2f s: %s, png %.2f, cache %.2f", key, rev, time.perf_counter() - t0, parts,
                t2 - t1, time.perf_counter() - t2)
        return name

    def _photo_data_cached(self, anchor, x0, y0, size):
        """Whether the buildings and roads of every map cell under the square are on disk (never fetches)."""
        if self.mapdata is None:
            return True
        la, lo, _ = anchor.frame.enu_to_geodetic(np.array([x0, x0 + size]), np.array([y0, y0 + size]), 0.0)
        keys = mapcells.cells_for_bbox(float(np.min(la)), float(np.min(lo)), float(np.max(la)), float(np.max(lo)))
        return all(self.mapdata.has(k, "buildings") and self.mapdata.has(k, "roads") for k in keys)

    def base_ready(self, anchor, cx, cy):
        """Rendering the block's base photo again would not change it: every lazy imagery tile is here and
        the regions it was rendered without (base_pending) are done."""
        size = self.layout.block * heightmap.SQUARE
        x0, y0 = cx - size / 2 - BASE_SHIFT_M, cy - size / 2 - BASE_SHIFT_M
        pending = self.base_pending.get((anchor.id, cx, cy), ())
        gen = genground.GEN_PENDING in pending
        # (the generated ground's map data first: data_ready also asks again for what is missing, with its backoff, and
        # an early return below would hold those retries, and their give-up, for good: Codex round 3)
        gen_ok = genground.data_ready(self.mapdata, anchor.frame, x0, y0, size, self.surface,
                                      getattr(self, "veg", None)) if gen else True
        if not self.imagery.lazy_ready(anchor.frame, x0, y0, size, BASE_RENDER_PX):
            return False
        road_data = surfacemod.PHOTO_ROADS_PENDING
        if road_data in pending and self.mapdata is not None:
            la, lo = surfacemod._square_pts(anchor.frame, x0, y0, size)
            # (with the generated ground's mark, a cell whose roads it gave up on counts as done, as for its own data)
            if not all(self.mapdata.has(k, "roads") or (gen and genground.gave_up(k, "roads"))
                       for k in mapcells.cells_for_points(la, lo)):
                return False
        if not gen_ok:
            return False            # (the generated ground's map data: made again once it is on disk)
        return all(rk in (road_data, genground.GEN_PENDING) or self._region_status(rk) is not None for rk in pending)

    def terrain_cached(self, key):
        return key in self.hm or key in self.hm_inflight

    async def terrain(self, anchor, cx, cy, progress=None, lane=LANE_REQUEST, force=False, why=None):
        """Info of the (anchorId, cx, cy) terrain, generating it once (deduplicated). lane: the block
        process that builds it (LANE_PREFETCH for the prefetch). force: built again even when cached (repaint_terrain:
        the cached revision stays for every other caller until the new one replaces it in _hm_done). why: the reason it
        is built again, for the log."""
        key = (anchor.id, cx, cy)
        cached = self.hm.get(key)
        # (a block built with a short deck seat: kept until its retry is due (seat_retry_due), and always for a block
        # the mod asks for, which never waits behind a rebuild in the late pool; the block in use is built again by
        # roads_refresh, tq187)
        if cached is not None and not force and (cached.get("seatComplete") is not False or lane == LANE_REQUEST
                                                 or not Server.seat_retry_due(self, key, cached)):
            self.hm.move_to_end(key)
            return cached
        fut = self.hm_inflight.get(key)
        if cached is not None or (force and fut is not None):   # (one line for each block built again, and why)
            log.info("block %s: built again%s: %s", key, "" if fut is None else " asked, the build under way taken",
                     why or Server.rebuild_why(self, key))
        if fut is None:
            loop = asyncio.get_running_loop()
            pool = self.hm_req_pool if lane == LANE_REQUEST and progress is None and self.block_pools else self.hm_pool
            if progress is not None and getattr(self, "hm_first_pool", None) is not None:
                pool = self.hm_first_pool       # (BNE_V2_HOST: an anchor's first block at P0)
            removing = self.hm_removing.pop(key, None)
            if removing is not None and not removing.done():
                # (its evicted files still being removed, under the names this build writes: after them; in the
                # build's thread, the event loop never waits)
                def make(*args, _rm=removing):
                    try:
                        _rm.result()
                    except Exception as e:
                        log.debug("terrain %s: its earlier files' removal: %s", key, e)
                    return self.make_heightmap(*args)
            else:
                make = self.make_heightmap
            fut = self.hm_inflight[key] = loop.run_in_executor(
                pool, make, anchor, cx, cy, progress, lane, time.perf_counter())
            fut.add_done_callback(lambda f, t=time.monotonic(): self._hm_done(key, f, t))
        return await asyncio.shield(fut)

    def rebuild_why(self, key):
        """Why block key, built short, is built again, for the log."""
        info = self.hm.get(key) or {}
        if info.get("heightsMissed"):
            return f"{info['heightsMissed']} reads of its roads' terrain targets failed"
        if info.get("seatComplete") is False:
            return "its bridges' ends were seated without all of their inputs"
        if info.get("roadsComplete") is False:
            return "its road cells came after it"
        return "its land cover came after it" if info.get("surfaceComplete") is False else "asked for"

    def seat_retry_due(self, key, info=None, now=None):
        """May block key, built with a short deck seat (seatComplete False), be built again now? Once its backoff is
        over (seatRetryAt: _hm_done), or SEAT_INPUT_MIN_S after its last build when an input came after that build
        started (seat_input)."""
        info = self.hm.get(key) if info is None else info
        if not info or info.get("seatComplete") is not False:
            return True
        now = time.monotonic() if now is None else now
        if now >= info.get("seatRetryAt", 0.):
            return True
        tries = getattr(self, "seat_tries", {}).get(key)
        return (tries is not None and getattr(self, "seat_input_at", float("-inf")) > tries[1]
                and now >= tries[2] + SEAT_INPUT_MIN_S)

    def seat_input(self):
        """An input a short deck seat may have lacked is in (a late build kept: latework): short seats retried sooner
        (seat_retry_due). Any thread."""
        self.seat_input_at = time.monotonic()

    def _hm_done(self, key, fut, started=None):
        self.hm_inflight.pop(key, None)
        if fut.cancelled() or fut.exception() is not None:
            return
        info = fut.result()
        log.info("terrain %s z%d in %.2f s (%s): zBase %.0f maxHeight %.0f (Q 1/%d)", key, info["zoom"],
                 info["seconds"], " ".join(f"{k} {v:.2f}" for k, v in info.get("stages", {}).items()),
                 info["zBase"], info["maxHeight"], round(1 / info["q"]))
        old = self.hm.get(key)
        self.hm[key] = info
        Server._base_snow_recheck(self, key, info)  # (a snow change between the photo's check and now: Codex r279-round2)
        if old and old.get("ter") != info.get("ter"):
            self.retire_terrain(block_files(old))
        tries = getattr(self, "seat_tries", None)
        if tries is None:               # (tests hand in a stand-in server)
            tries = self.seat_tries = {}
        if info.get("seatComplete") is False:
            now = time.monotonic()
            n = tries[key][0] + 1 if key in tries else 1
            tries[key] = [n, now if started is None else started, now]
            info["seatRetryAt"] = now + seat_retry_s(n)
            if n > 1:
                log.info("block %s: its deck seat still short after %d builds, built again in %.0f s at the latest",
                         key, n, seat_retry_s(n))
        else:
            tries.pop(key, None)
        # (its roads and land cover painted once their cells are here: Connection.roads_refresh. A first visit's blocks
        # came before the land cover and kept bare dirt for good, no grass, Harz 2026-10-27, GitHub #316)
        if any(info.get(k) is False for k in ("roadsComplete", "surfaceComplete", "seatComplete")):
            if key not in self.roads_rebuild:
                log.info("block %s built before its map cells were here (roads %s, surface %s): painted again later",
                         key, info.get("roadsComplete"), info.get("surfaceComplete"))
            self.roads_rebuild.add(key)
            # (a block without its roads is painted again once they are here, not once the land cover is too: a cell
            # whose land cover was slow or never came kept the roads of the block grass and dirt under their markings
            # for good, Discord 2026-11-09, the Tomei at Kaisei; the land cover then repaints it again when it comes)
            self.roads_need[key] = ("seat" if info.get("seatComplete") is False else
                                    "roads" if info.get("roadsComplete") is False else "landcover")
        else:
            self.roads_rebuild.discard(key)
            self.roads_need.pop(key, None)
        self.evict_heightmaps(fresh=key)

    def repaint_failed(self, key, marks):
        """A repaint of block key (roads_refresh / pads_refresh) failed or was abandoned: the old revision stays, and so
        does its mark (marks: roads_rebuild or pads_rebuild), tried again after a bounded cooldown (repaint_due). The
        mark was dropped before: the old short revision was kept and never painted again (Codex stallfix #7)."""
        if key not in self.hm:          # (its anchor pruned, the block evicted: nothing to repaint, nothing kept; round 2 #14)
            return
        retry = self.__dict__.setdefault("repaint_retry", {})
        n = retry[key][0] + 1 if key in retry else 1
        retry[key] = (n, time.monotonic() + repaint_retry_s(n))
        if marks is not None:
            marks.add(key)

    def repaint_due(self, key, now=None):
        """Is block key's cooldown after a failed repaint over (repaint_failed)?"""
        r = getattr(self, "repaint_retry", {}).get(key)
        return r is None or (time.monotonic() if now is None else now) >= r[1]

    def repainting(self, key):
        """Is a repaint of block key under way (repaint_terrain)? Then roads_refresh / pads_refresh leave their marks
        for after it: one repaint a block at a time, each finalized once and sent once (round 2 #13: roads and pads
        joined one build, sent it twice and backed off twice on its one failure)."""
        return key in getattr(self, "hm_repainting", {})

    def current_revision(self, key, info):
        """The revision of block key to deliver now: the cached one (hm) when there is one, else info. At delivery, in
        the same event loop step as the claim on its files (Connection.terrain_msg): a request that captured the old
        revision before a repaint swapped it in and retired its files (_hm_done) is answered with the new one, never
        with retired files (round 2 #8); so the game never gets a refresh newer than the answer that follows it."""
        cur = getattr(self, "hm", {}).get(key)
        return info if cur is None else cur

    async def repaint_terrain(self, anchor, key, marks=None, why=None):
        """Build block key again (roads_refresh / pads_refresh), finishing the cache replacement even if the connection
        awaiting its refresh disconnects. Its cached revision stays in hm, pinned against eviction, while the new one
        builds: a request for that centre meanwhile is answered with it at once, not made to wait on the late pool's
        build (Codex stallfix #8; it was popped first). _hm_done swaps the new one in and retires the old one, whose
        files a delivery's ticket keeps until the game releases them (BlockFiles). marks (roads_rebuild / pads_rebuild):
        the mark given back on a failure, here in the server's task (shielded), so a connection gone meanwhile loses
        neither the mark nor the cooldown (round 2 #7)."""
        pins = self.__dict__.setdefault("hm_repainting", {})
        pins[key] = pins.get(key, 0) + 1
        try:
            info = await self.terrain(anchor, key[1], key[2], lane=LANE_PREFETCH, force=True, why=why)
            getattr(self, "repaint_retry", {}).pop(key, None)
            return info
        except poolsmod.Abandoned:      # (a teleport left it: the old one stays, quietly; asked again later)
            Server.repaint_failed(self, key, marks)
            raise
        except Exception:
            log.exception("block %s built again (the old one stays)", key)
            Server.repaint_failed(self, key, marks)
            raise
        finally:
            if pins.get(key, 0) > 1:
                pins[key] -= 1
            else:
                pins.pop(key, None)

    def evict_heightmaps(self, fresh=None):
        """Keep at most HM_CACHE entries (HM_CACHE_TIER's on a smaller machine; the least recently used go first), never
        deleting the current terrain, the
        last two committed ones, the last two handed to the mod, or `fresh` (the terrain
        just built: a request about to be answered, or the prefetch the mod asks for next)."""
        keep = set(self.hm_committed) | set(self.hm_sent) | set(getattr(self, "hm_repainting", ()))
        # (and a block being built again (a short seat's retry): its cached revision stays until the new one replaces it
        # in _hm_done, as a repaint's does; evicted, a request for it joined the rebuild, in the late pool for a short
        # seat, Codex r294-livelate P2 #2)
        keep |= set(getattr(self, "hm_inflight", ()))
        if fresh is not None:
            keep.add(fresh)
        # The first terrain of an anchor no connection has committed yet: anchor_ready
        # handed it out and the rebase may commit it only after more terrain-follow requests
        # in the old frame. (Once committed it is in hm_committed while it matters; keeping
        # every anchor's first terrain made the protected set larger than HM_CACHE after a
        # rebase, so each new prefetch was deleted as soon as it was built, and rebuilt on
        # every pose.)
        newest = max((c.active for c in self.connections if c.active is not None), default=None)
        keep |= {(aid, *a.first_terrain) for aid, a in sorted(self.anchors.items())[-2:]
                 if a.first_terrain is not None and (newest is None or aid > newest)}
        import budget
        cap = min(HM_CACHE, HM_CACHE_TIER.get(budget.TIER, HM_CACHE))
        # (the blocks the mod never had first, then the ones it did, each least recently used first: a lap of Daytona
        # built ~30 blocks the mod never asked for beside its ~10, and those pushed out the ones it would ask for again
        # on the next lap, 2026-11-19)
        used = getattr(self.hm_sent, "ever", ())
        cands = [k for k in self.hm if k not in keep]
        cands = [k for k in cands if k not in used] + [k for k in cands if k in used]
        for key in cands[:max(0, len(self.hm) - cap)]:
            info = self.hm.pop(key)
            if used:
                used.discard(key)
            private = [os.path.join(self.out_dir, n) for n in block_files(info)]
            reusable = []
            self.base_stale.discard(key)
            self.base_pending.pop(key, None)
            Server._none_tries(self).pop(key, None)
            getattr(self, "seat_tries", {}).pop(key, None)
            getattr(self, "repaint_retry", {}).pop(key, None)
            # its photos (the base, a refreshed one, the stand-in) with their packed copies in the game's terrain
            # texture cache
            for name in sorted({self.base_name(key), info.get("base") or self.base_name(key), self.quick_base_name(key),
                                *info.get("old_bases", ())}):
                paths = private if GROUND_STANDIN.fullmatch(name) else reusable
                paths.extend(self._base_paths(name))
            # (off the event loop: ~20-40 removals a block, each up to tens of ms on a busy btrfs disk. A build of the
            # same block (its base photos can reuse names) waits for it: terrain(); Codex review: a check before the
            # removals let a rebuild start under them and lose its files)
            if len(self.hm_removing) > 256:
                self.hm_removing = {k: f for k, f in self.hm_removing.items() if not f.done()}
            self.remove_revision_files(private)
            self.hm_removing[key] = self.remove_off_loop(reusable)

    def retire_terrain(self, names):
        self.remove_revision_files(os.path.join(self.out_dir, n) for n in names)

    def remove_revision_files(self, paths):
        """These paths belong exclusively to retired revisions, including a stand-in's packed copies."""
        return self.remove_off_loop(paths, retry_locked=True)

    def remove_off_loop(self, paths, keep=None, retry_locked=False):
        """Remove files (and their .tmp) in the "remove" thread, at once (not the paced delete queue: these went at
        once before, on the event loop). keep: asked right before, in that thread; true: they stay. Returns the
        removal's concurrent future (done at once when there is nothing to remove)."""
        paths = self.block_files.retire(list(paths))
        done = concurrent.futures.Future()
        if not paths:
            done.set_result(None)
            return done

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = getattr(self, "loop", None)

        def work():
            if keep is not None and keep():
                return
            retry = []
            for p in paths:
                if self._remove(p) is False and (retry_locked or BLOCK_REVISION.fullmatch(os.path.basename(p))):
                    retry.append(p)
            if retry and loop is not None and not loop.is_closed():
                # An engine or scanner handle may outlive the game's acknowledgement on Windows.
                # Only immutable revision names are safe to retry after a new build has started.
                loop.call_soon_threadsafe(loop.call_later, BLOCK_DELETE_RETRY_S, self.remove_revision_files, retry)
        pool = getattr(self, "_remove_pool", None)
        if pool is None:
            pool = self._remove_pool = ThreadPoolExecutor(1, thread_name_prefix="remove")
        try:
            return pool.submit(work)
        except RuntimeError:                # (the pool shut down: at exit)
            work()
            done.set_result(None)
            return done

    def removes_flush(self):
        """Wait until the removals remove_off_loop queued so far are done (tests, shutdown)."""
        pool = getattr(self, "_remove_pool", None)
        if pool is not None:
            try:
                pool.submit(lambda: None).result()
            except RuntimeError:
                pass

    # --- far tiles -------------------------------------------------------
    def tile_name(self, aid, key):
        return f"far_{aid}_{key}.{self.far_format}"

    def fin_worker_worth(self):
        """With the imagery analyses on: try this far tile's texture in its far-tile process (from the finished tiles
        on disk)? While most recent tries found them (a place seen before) yes; on a first visit (none finished yet:
        the try fails and the texture is rendered here after the geometry, not beside it) only every
        FIN_WORKER_PROBE-th tile, to notice when they are there."""
        if not FIN_WORKER:
            return False
        h = self.fin_worker_hits
        self.fin_worker_tries += 1
        if len(h) < FIN_WORKER_MIN_TRIES:
            return True
        return sum(h) >= FIN_WORKER_SHARE * len(h) or self.fin_worker_tries % FIN_WORKER_PROBE == 0

    def attribution_rest(self):
        """The credit line's sources other than imagery (weather, local snow, forest type, elevation)."""
        parts = [weathermod.CREDIT] if self.weather is not None else []
        if getattr(self.snow, "field", None) is not None:
            parts.append(creditsmod.full_label(creditsmod.IMS_ID))
        if getattr(self, "veg", None) is not None:
            parts.append(creditsmod.full_label("leaf:lc100"))
        return "; ".join(parts + [ELEVATION_CREDIT])

    def restart_refusal(self, conn, msg):
        """Why the settings page's "Restart world server" asked on connection conn with message msg cannot be done now
        (srvrestart.py), or None. Only the game asks: the connection that said its hello (it holds the game's stream
        lease) with the key this server wrote in the game's own folder (a stray local client knows neither); never when
        the supervisor's limit is reached (the server would stay stopped: the request is refused instead)."""
        if not self.restartable:
            return ("this world server was not started by the BeamNG.Earth app (its launcher or start.py), so it "
                    "cannot start itself again: stop it and start it again by hand")
        lease = getattr(conn, "lease", None)
        if lease is None or lease.connection is not conn:
            return "only the game's own connection may restart the world server (no hello on this one)"
        if not srvrestartmod.key_ok(self.restart_key, msg.get("key")):
            return ("the request did not carry this world server's restart key (the game reads it from its "
                    "temp/beamngEarth folder: does the server write to another user folder?)")
        if self.stop_future is None:
            return "the world server is still starting"
        return srvrestartmod.budget_refusal()

    def request_restart(self, delay_s=0.5):
        """Stop serving (main_async's stop) after delay_s, so the answers sent before go out first; main() then exits
        with srvrestart.EXIT_CODE and the supervisor starts this server again. Idempotent."""
        if self.restart_wanted:
            return
        self.restart_wanted = True
        fut = self.stop_future
        if fut is not None and not fut.done():
            asyncio.get_running_loop().call_later(delay_s, lambda: fut.done() or fut.set_result("restart"))

    def attribution(self):
        """The full credit line shown in the mod's settings."""
        parts = [self.imagery.attribution()] if self.imagery is not None else []
        return "; ".join(parts + [self.attribution_rest()])

    def net_note(self):
        """The network state for the status text: "" when all is well, "Offline - using cached data"
        (--offline, or every imagery / DEM host unreachable), else the unreachable hosts and the
        tiles drawn without imagery. Hosts the world builds without (gravity, weather, search, routing, the update
        check) are not named: a player in a country that blocks SourceForge saw "Degraded" for good (GitHub #23)."""
        if self.net.offline:
            return netfetch.OFFLINE_TEXT
        parts = []
        down = self.net.unavailable_hosts(optional=False)
        if down:            # each with what it affects (netfetch.ROLES: the user, 2026-10-27)
            parts.append("; ".join(f"{h} unreachable ({netfetch.role_of(h)})" if netfetch.role_of(h)
                                   else f"{h} unreachable" for h in down))
        if self.degraded:
            parts.append(f"{len(self.degraded)} tiles without imagery")
        if self.net.slow() is not None:     # (map data at a crawl: a new place's roads take minutes: GitHub #241;
            # no number in it: the note is re-sent whenever its text changes)
            parts.append("slow internet connection: new places take a few minutes to load")
        disk = getattr(self, "disk_cache", None)
        if disk is not None and disk.managed and disk.disk_short() > 0:
            # (a full drive fails far tiles, blocks and caches with "No space left on device": the first week's most
            # frequent errors; the cache is cut back to its reserve, but other files may fill the drive)
            parts.append("your drive is nearly full: free some space (the download cache is cut back)")
        mem = memwatchmod.too_low()     # (the server over its Max RAM for minutes: memwatch.TOO_LOW_S)
        if mem:
            parts.append(mem)
        return "Degraded: " + "; ".join(parts) if parts else ""

    def level_summary(self):
        """'L<level> <geometry ms>/<texture ms> <shape KB>/<texture KB>' medians, for the log."""
        out = []
        for lvl, st in sorted(self.level_stats.items()):
            # list() copies the deque in one step: tile workers append to it meanwhile, and a
            # Python-level iteration over it could raise "deque mutated during iteration" here
            # (in the connection's streamer, which would stop streaming).
            st = list(st)
            med = [sorted(v[k] for v in st)[len(st) // 2] for k in range(4)]
            out.append(f"L{lvl} {1000 * med[0]:.1f}/{1000 * med[1]:.1f} {med[2] / 1024:.0f}/{med[3] / 1024:.0f}")
        return ", ".join(out)

    def texture_name(self, aid, key, rev=0):
        """A tile's texture file; one rendered again (--colormatch, rev > 0) gets a new name: the engine
        caches textures by path, and the mod points the tile's material at the new file."""
        return f"far_{aid}_{key}.dds" if rev == 0 else f"far_{aid}_{key}_r{rev}.dds"

    def tile_files(self, name, texture=None, rev=0):
        """A far tile's files: the shape, its texture (`texture`: a re-rendered one's name), every
        earlier revision's texture up to `rev` (a tile retextured live left them behind) and the
        engine's .cdae cache of it (DAE tiles)."""
        stem = os.path.splitext(name)[0]
        out = [os.path.join(self.out_dir, name), os.path.join(self.out_dir, stem + ".dds"),
               os.path.join(self.out_dir, stem + "_road.dds")]
        out += [os.path.join(self.out_dir, f"{stem}_r{r}{x}.dds") for r in range(1, rev + 1) for x in ("", "_road")]
        import cliffsettings
        if cliffsettings.SETTINGS.natural:  # (a cliff-coloured shape's photo revisions: Server.retexture, BNE_CLIFFS)
            out += [os.path.join(self.out_dir, f"{stem}_r{r}.cdae") for r in range(1, rev + 1)]
        if texture is not None and os.path.join(self.out_dir, texture) not in out:
            out.append(os.path.join(self.out_dir, texture))
        if name.endswith(".dae"):
            out.append(os.path.join(self.cdae_dir, os.path.splitext(name)[0].lower() + ".cdae"))
        return out

    def tex_size(self, level):
        """Texture edge of a level (the layout's per-level table: with 32 cells the two finest
        levels of the mode get tex_near, the others tex_far; horizon mode: farfield.HORIZON_TEX from L8). With the 3D
        map open, at least MAP_TEX_PX (the user, 2026-11-07: "i want the ground to look high res at every zoom level":
        256 px tiles were 4-8 m texels under ~2.4 m screen pixels from 3 mi up)."""
        if self.horizon and level in farfield.HORIZON_TEX:
            px = farfield.HORIZON_TEX[level]
        else:
            px = self.layout.tex_size(level)
        if level <= MAP_TEX_MAX_LEVEL and any(getattr(c, "map_view", False) or getattr(c, "map_open", False)
                                              for c in self.connections):
            px = max(px, MAP_TEX_PX)
        return px

    def tile_tex_px(self, anchor, tile):
        """A far tile's texture size: tex_size(level), but with the 3D map open as fine as the tile is on screen (the
        user, 2026-11-07, "photo detail matched to the screen": the photo zoom goes by it, each halving 4x fewer photo
        tiles): one off the screen (behind the camera, outside its view cone) MAP_TEX_OFF_PX, else at most
        MAP_TEX_OVERSAMPLE x its edge in screen pixels (at MAP_SCREEN_H px for the field of view), never under
        MAP_TEX_MIN_PX. Retextured as the camera turns (a texture's size may change, its UVs go by its own)."""
        return self.tile_tex_px_many(anchor, [tile])[0]

    def tile_tex_px_many(self, anchor, tiles):
        """tile_tex_px of many tiles (the far PVS's sizes in one native call per connection: pvs_px_many)."""
        bases = [t.base if isinstance(t, farfield.Piece) else t for t in tiles]    # (a piece: its node's texture)
        pxs = []
        for tile in bases:
            px = self.tex_size(tile.level)
            if isinstance(tile, farfield.GTile) and (
                    tile.key in self.coarse_keys or (firstgroundmod.ON and tile.key in self.cover_jobs)):
                # (a teleport's coarse cover: a few photos, sharpened later)
                px = min(px, FIRST_RAMP_NEAR_PX if tile.level <= farfield.GLOBAL_MIN_LEVEL else FIRST_RAMP_TEX_PX)
            pxs.append(px)
        # (the far PVS, farpvs.py: behind terrain from everywhere the player can be soon, a few photos until it is not;
        # in sight, what the screen resolves of it from there)
        pxs = self.pvs_px_many(anchor, tiles, pxs)
        conn = None
        for c in self.connections:
            if c.active != anchor.id or not isinstance(getattr(c, "cam", None), dict):
                continue
            if (getattr(c, "map_view", False) or getattr(c, "map_open", False)) and c.cam.get("tx") is not None:
                conn = c
                break
            # (flying high too, a plane or a free camera: the same rule; driving keeps every texture its level's, the
            # camera turns round there in a moment)
            if c.cam.get("fz") is not None and c.eye_clearance() > FLY_TEX_EYE_M:
                conn = c
                break
        if conn is None:
            return pxs
        cam = conn.cam
        try:
            x, y, z = float(cam["x"]), float(cam["y"]), float(cam["z"])
            fx, fy, fz = float(cam["fx"]), float(cam["fy"]), float(cam["fz"])
            gz = float(cam["tz"]) if cam.get("tz") is not None else z - conn.eye_clearance()
            fov = float(cam.get("fovDeg") or 60.0)
        except (KeyError, TypeError, ValueError):
            return pxs
        n = math.sqrt(fx * fx + fy * fy + fz * fz) or 1.0
        tv = dmath.tan(math.radians(fov) / 2)
        half = dmath.atan(math.hypot(tv, tv * farfield.ASPECT))
        out = []
        for tile, px in zip(bases, pxs):
            x0, y0, x1, y1 = tile.bbox
            s = max(x1 - x0, y1 - y0)
            dx, dy, dz = (x0 + x1) / 2 - x, (y0 + y1) / 2 - y, gz - z
            d = math.sqrt(dx * dx + dy * dy + dz * dz)
            if d < s:
                out.append(px)              # (under the camera)
                continue
            slack = dmath.asin(min(1.0, s * 0.7071 / d))
            ang = dmath.acos(max(-1.0, min(1.0, (dx * fx + dy * fy + dz * fz) / (d * n))))
            if ang - slack > half:
                out.append(min(px, MAP_TEX_OFF_PX))
                continue
            on_screen = s * (MAP_SCREEN_H / (2 * tv)) / d
            want = 2 ** math.ceil(dmath.log2(max(1.0, on_screen * MAP_TEX_OVERSAMPLE)))
            out.append(int(max(MAP_TEX_MIN_PX, min(px, want))))
        return out

    @property
    def max_level(self):
        """The quadtree's root level: L9 (v1.3.1), L10 in horizon mode."""
        return farfield.HORIZON_MAX_LEVEL if self.horizon else farfield.MAX_LEVEL

    # --- horizon (M1h) -------------------------------------------------------
    def make_horizon_grid(self, anchor, half):
        """Worker thread: the anchor's zmax grid over [-half, half]² (a coarse DEM pass)."""
        t0 = time.perf_counter()
        cache = _BoundedLru(self.horizon_blocks, HORIZON_BLOCK_CACHE)
        grid = farfield.horizon_grid(anchor.frame, self.dem, half, cache=cache)
        log.info("anchor %d horizon grid: %.0f km half-size, DEM z%d, %d cells, highest %.0f m, in %.2f s",
                 anchor.id, half / 1000, grid.zoom, grid.base.size, float(grid.base.max()), time.perf_counter() - t0)
        return grid

    def horizon_grid(self, anchor, h_eye):
        """The anchor's zmax grid, or None before its first one is built. Starts a build (on the event
        loop's executor) when there is none, or when the one it has is smaller than an eye at h_eye
        needs (an aircraft climbing); a finished build re-selects every connection on the anchor."""
        half = farfield.horizon_extent(h_eye, ANCHOR_CENTRE_MAX)
        have = self.horizon_grids.get(anchor.id)
        busy = self.horizon_inflight.get(anchor.id)
        failed = self.horizon_failed.get(anchor.id)
        if ((have is None or have.half < half) and (busy is None or busy[1] < half)
                and (failed is None or time.monotonic() - failed > HORIZON_RETRY)):
            if busy is not None:
                busy[0].cancel()            # a smaller build that has not started yet
            fut = asyncio.get_running_loop().run_in_executor(self.horizon_pool, self.make_horizon_grid, anchor, half)
            self.horizon_inflight[anchor.id] = (fut, half)
            fut.add_done_callback(lambda f, aid=anchor.id: self._horizon_done(aid, f))
        return have

    def _horizon_done(self, aid, fut):
        cur = self.horizon_inflight.get(aid)
        if cur is not None and cur[0] is fut:
            del self.horizon_inflight[aid]
        if fut.cancelled():
            return
        if fut.exception() is not None:
            self.horizon_failed[aid] = time.monotonic()
            log.warning("anchor %d: horizon grid failed (%r), retrying in %.0f s", aid, fut.exception(), HORIZON_RETRY)
            return
        grid = fut.result()
        if aid not in self.anchors and aid not in self.anchors_preparing:
            return                          # pruned meanwhile
        have = self.horizon_grids.get(aid)
        if have is None or have.half < grid.half:
            self.horizon_grids[aid] = grid
            self.horizon_failed.pop(aid, None)
            for c in list(self.connections):
                if c.active == aid:
                    c.update_far()
                elif getattr(self.anchors_preparing.get(aid), "prep_req", (None,))[0] == id(c):
                    c.prebuild_coarse(self.anchors_preparing[aid])  # (its first block still building: to the horizon)

    # --- the far field's potentially visible set (farpvs.py) -----------------------------------------------------------
    def pvs_field(self, anchor, radius):
        """The anchor's PVS rings and viewpoints (farpvs.Field) when built and reaching `radius`, else None; starts a
        build (its worker: the coarse DEM's rings) when there is none, or the one there is too small."""
        if not self.pvs_on or self.dem is None:
            return None
        have = self.pvs_fields.get(anchor.id)
        if have is not None and have.rings.radius >= radius:
            return have
        busy = self.pvs_building.get(anchor.id)
        failed = self.pvs_failed.get(anchor.id)
        if (busy is None or busy[1] < radius) and (failed is None or time.monotonic() - failed > HORIZON_RETRY):
            # (with room: the radius follows the eye's height in steps, the rings are not made again for each)
            r = max(radius * farpvsmod.RADIUS_ROOM, have.rings.radius * 1.25 if have is not None else 0.0)

            def build():
                t0 = time.perf_counter()
                rings = farpvsmod.Rings(anchor.frame, self.dem, r)
                self.pvs_stats["rings_s"] += time.perf_counter() - t0
                log.info("anchor %d far PVS rings: radius %.0f km in %.2f s", anchor.id, r / 1000,
                         time.perf_counter() - t0)
                return farpvsmod.Field(anchor.id, anchor.frame, rings)
            fut = asyncio.get_running_loop().run_in_executor(self.pvs_pool, build)
            self.pvs_building[anchor.id] = (fut, r)
            fut.add_done_callback(lambda f, aid=anchor.id: self._pvs_field_done(aid, f))
        return have

    def _pvs_field_done(self, aid, fut):
        cur = self.pvs_building.get(aid)
        if cur is not None and cur[0] is fut:
            del self.pvs_building[aid]
        if fut.cancelled():
            return
        if fut.exception() is not None:
            self.pvs_failed[aid] = time.monotonic()
            log.warning("anchor %d: far PVS rings failed (%r)", aid, fut.exception())
            return
        if aid not in self.anchors and aid not in self.anchors_preparing:
            return                          # pruned meanwhile
        field = fut.result()
        have = self.pvs_fields.get(aid)
        if have is None or have.rings.radius < field.rings.radius:
            self.pvs_fields[aid] = field
            self.pvs_failed.pop(aid, None)
            for c in list(self.connections):
                if c.active == aid:
                    c.pvs_tick()

    def pvs_px(self, anchor, tile, full):
        """The texture px far tile `tile` (shown under `anchor`) needs for the connections that want it (each one's far
        PVS, farpvs.Set.tex_px: hidden behind terrain, or what its screen resolves of the tile from where its player can
        be soon; the most any of them needs), `full` at most; `full` when one of them has no set. A piece goes by its
        node."""
        return self.pvs_px_many(anchor, [tile], [full])[0]

    def pvs_px_many(self, anchor, tiles, fulls):
        """pvs_px of many tiles (fulls: each one's `full`), each connection's set asked once for all of them
        (farpvs.Set.tex_px_many: one native call; tile by tile, a set coming in held the event loop ~15 ms per 700 far
        tiles, several times that while the server's threads competed for the interpreter)."""
        if not self.pvs_on or not self.pvs_fields or not tiles:
            return list(fulls)
        n = len(tiles)
        ups = self.up_px_many(anchor, tiles, fulls)
        glob = [isinstance(t, farfield.GTile) for t in tiles]
        best, done = [None] * n, [None] * n
        for c in self.connections:
            if c.active is None:
                continue
            desired = c.desired
            idx = [q for q in range(n) if done[q] is None and (glob[q] or c.active == anchor.id)
                   and tiles[q].key in desired]
            if not idx:
                continue                    # (not this connection's: no say)
            s = getattr(c, "pvs", None)
            if s is None or s.aid != c.active:
                for q in idx:
                    done[q] = fulls[q]
                continue
            rows = []
            for q in idx:
                key = tiles[q].key
                t = desired[key]
                node = t.base if isinstance(t, farfield.Piece) else t
                rows.append((key, node.bbox, t.level, node.size, fulls[q], ups[q]))
            for q, px in zip(idx, s.tex_px_many(rows)):
                best[q] = px if best[q] is None else max(best[q], px)
                if best[q] >= ups[q]:
                    done[q] = ups[q]
        return [done[q] if done[q] is not None else fulls[q] if best[q] is None else best[q] for q in range(n)]

    def up_px(self, anchor, tile, full):
        """The most texture px far tile `tile` may get where the screen resolves more of it than its level's `full`
        (farpvs.UP_ON, pvs_px): farpvs.UP_PX_MAX at most, and texels no finer than the sharpest photos at its middle
        (Imagery.sharp_zoom: USGS's z16 in the US, Sentinel-2's z14 elsewhere: larger would only enlarge them)."""
        return self.up_px_many(anchor, [tile], [full])[0]

    def up_px_many(self, anchor, tiles, fulls):
        """up_px of many tiles, their middles' latitudes and longitudes in one call."""
        if not farpvsmod.UP_ON or self.imagery is None or getattr(anchor, "frame", None) is None:
            return list(fulls)
        nodes = [t.base if isinstance(t, farfield.Piece) else t for t in tiles]
        bbs = [node.bbox for node in nodes]
        try:
            lat, lon, _ = anchor.frame.enu_to_geodetic(np.array([(b[0] + b[2]) / 2 for b in bbs], np.float64),
                                                       np.array([(b[1] + b[3]) / 2 for b in bbs], np.float64), 0.0)
            lat, lon = np.atleast_1d(lat).tolist(), np.atleast_1d(lon).tolist()
        except Exception as e:
            log.debug("far texture caps: %s", e)
            return list(fulls)
        out = []
        for node, full, la, lo, t in zip(nodes, fulls, lat, lon, tiles):
            try:
                reach = imagerymod.zoom_for(la, node.size / farpvsmod.UP_PX_MAX)
                texel = imagerymod.ground_res(la, self.imagery.sharp_zoom(la, lo, reach))
            except Exception as e:              # (no imagery chain to ask: the level's own)
                log.debug("far texture cap %s: %s", t.key, e)
                out.append(full)
                continue
            px = full
            while px * 2 <= farpvsmod.UP_PX_MAX and node.size / (px * 2) >= texel * 0.9:   # (a z14 tile at 1024 px
                # over USGS's z16 is 1.885 m against 1.88: the same photos, not enlarged)
                px *= 2
            out.append(px)
        return out

    def pvs_hidden(self, anchor, tile):
        """Is far tile `tile` (shown under `anchor`) hidden behind terrain for every connection that wants it (each
        one's PVS, farpvs.Set, valid and hiding it; at least one)? A piece goes by its node."""
        if not self.pvs_on or not self.pvs_fields:
            return False
        key = tile.key
        glob = isinstance(tile, farfield.GTile)
        judged = False
        for c in self.connections:
            if c.active is None or (not glob and c.active != anchor.id):
                continue
            t = c.desired.get(key)
            if t is None:
                continue                    # (not this connection's: no say)
            s = getattr(c, "pvs", None)
            if s is None or s.aid != c.active:
                return False
            node = t.base if isinstance(t, farfield.Piece) else t
            if not s.hidden(key, node.bbox, t.level):
                return False
            judged = True
        return judged

    def prefetch_imagery(self, anchor, tile, soon=True):
        """Start downloading a queued tile's imagery (fire and forget), so tile workers rarely
        wait on the network. Only the first source of the chain; errors surface at build time. soon: the next tiles
        (a host that takes no prefetch now still gets them, as demand); else spare request tokens only."""
        if self.imagery is not None:
            frame, x0, y0, size = self.tile_where(anchor, tile)
            px = self.tile_tex_px(anchor, tile)
            # (the photo tiles it needs worked out in the "img-plan" thread, in order: the Mercator grid and its maths
            # were the event loop's, imagery._ll in the stall reports of a BeamMP drive, 2026-11-15)
            pool = getattr(self, "_img_plan_pool", None)
            if pool is None:
                pool = self._img_plan_pool = ThreadPoolExecutor(1, thread_name_prefix="img-plan")
            args = (frame, *imagerymod.gutter_square(x0, y0, size, px), px)
            im = self.imagery

            def run():
                try:
                    im.prefetch(*args, soon=soon, gutter=True)
                except Exception as e:      # (fire and forget: render meets any error)
                    log.debug("imagery prefetch: %s: %s", type(e).__name__, e)
            try:
                pool.submit(run)
            except RuntimeError:            # (the pool shut down: at exit)
                pass

    # --- BeamMP shared world generation v2 (mpshare.py, .claude/work/mp_share_v2.md) --------------------------------
    def share_parts(self):
        """What the shared items' keys are made of (plans: their format, the signature's widths / sea; cell facts: theirs;
        the build switches; the map data's versions): equal for two apps, their items have the same keys."""
        md = self.mapdata.versions() if self.mapdata is not None and hasattr(self.mapdata, "versions") else None
        return {"plans": plancachemod.plans_format(), "facts": roadsmod.FACTS_FORMAT,
                "sw": revisitmod.plans_switches_key(), "md": md, "widths": self.road_widths is not None,
                "sea": self.sea is not None}

    def share_store(self):
        """A PlanCache of this server's plans signature and map data (the hub's has / _kept / _revisit_key / expect: the
        road processes' own, plancache.for_grader)."""
        sig = f"w{int(self.road_widths is not None)}s{int(self.sea is not None)}"
        md = self.mapdata.versions() if self.mapdata is not None and hasattr(self.mapdata, "versions") else None
        pc = plancachemod.PlanCache(os.path.join(self.cache_dir, "plans",
                                                 os.environ.get(plancachemod.RUN_ENV) or "share"), sig, versions=md)
        pc.persist = (self.cache_dir, (plancachemod.FRAMES, sig, md))
        return pc

    def addons(self):
        """The Add-ons page's service (addons.py: the registry, GitHub's pages for it, the installed add-ons), made at
        its first use."""
        if getattr(self, "_addons", None) is None:
            import addons as addonsmod
            feed = getattr(self, "feed", None)
            data_dir = _app_modules()[0].data_dir()     # (the app's own folder, not the cache's)
            self._addons = addonsmod.Addons(self.user_dir, self.cache_dir, self.net,
                                            version=updatesmod.local_version() or "", data_dir=data_dir,
                                            feed_url=f"http://127.0.0.1:{feed.port}" if feed is not None and
                                            getattr(feed, "port", None) else "",
                                            game_dir=os.environ.get("BNGEARTH_GAME_DIR") or None,
                                            approvals=self.approvals())
        return self._addons

    def approvals(self):
        """The player's answers given outside the game (apppaths.Approvals), in the app's own folder."""
        if getattr(self, "_approvals", None) is None:
            self._approvals = _app_modules()[0].Approvals()
        return self._approvals

    def share_hub(self, send):
        """The BeamMP sharing hub (one per server: the session's mod connection sends through it; a new connection takes
        it over). -> (hub, created now)."""
        import mpshare
        hub = getattr(self, "_share_hub", None)
        if hub is None:
            hub = self._share_hub = mpshare.Hub(send, self.cache_dir, self.share_store)
            log.info("share: hub up (BeamMP session: plans shared through the server)")
            return hub, True
        hub.send_mod = send
        return hub, False

    def far_ck(self, aid, key):
        """The server's key of far tile `key` shown under anchor aid: (GLOBAL_AID, key) for a global tile (the same
        for every anchor), else (aid, key)."""
        return (GLOBAL_AID, key) if farfield.is_global_key(key) else (aid, key)

    def tile_where(self, anchor, tile):
        """(frame, x0, y0, size) of the square a tile's texture is rendered over in that frame: the node's for a piece;
        a global tile's own frame and its (Mercator) square, about [-s/2, s/2]^2 there."""
        if isinstance(tile, farfield.GTile):
            f = geotilesmod.frame(tile.x, tile.y, tile.z)
            f.merc = (tile.z, tile.x, tile.y)   # (imagery: its exact Mercator square for a gutter's fetches, Imagery.square)
            return f, -tile.size / 2, -tile.size / 2, tile.size
        node = tile.base if isinstance(tile, farfield.Piece) else tile
        x0, y0, _, _ = node.bbox
        return anchor.frame, x0, y0, node.size

    def gen_far_tex(self):
        """A far tile job's generated-ground part (blockworker.far_tile: render_far's trees, its revisit key)."""
        return {"gen_trees": getattr(self, "veg", None) is not None} if genground.ON else {}

    def render_tile(self, anchor, tile, px, pending):
        """Return the guttered FarPhoto or RGB and its source counts. Global tiles use the Mercator renderer.
        With generated ground on, the near rings take their cut from the block's ground squares."""
        genground.clear_fade()
        if isinstance(tile, farfield.GTile):
            return imagerymod.render_far(self.imagery.render_merc, tile.z, tile.x, tile.y, px, pending=pending)
        frame, x0, y0, size = self.tile_where(anchor, tile)
        sq = imagerymod.gutter_square(x0, y0, size, px)
        if genground.ON:
            node = tile.base if isinstance(tile, farfield.Piece) else tile
            got = genground.render_far(self.imagery, frame, *sq, px, self.mapdata, self.surface, self.road_widths,
                                       pending, getattr(self, "veg", None), level=node.level)
            if got is not None:
                return got
        return imagerymod.render_far(self.imagery.render, frame, *sq, px, pending=pending, gutter=True)

    def cover_waited(self, tile):
        """Worker thread (BNE_FIRST_GROUND): does somebody wait for this far tile's build? Always, but for a coarse
        cover's tile only its anchor's prebuild asked for (cover_jobs) once no connection prepares that anchor or
        stands on it without teleporting away: a second teleport's cover is not built behind the first one's."""
        own = self.cover_jobs.get(tile.key)
        if own is None:
            return True
        return any(getattr(c, "preparing_aid", None) == own
                   or (getattr(c, "active", None) == own and not getattr(c, "teleport_pending", False))
                   for c in list(self.connections))

    # (a coarse cover's tile, as tile_tex_px tells it: the cover's own slot while a first ground is awaited; one queued
    # as the cover's stays it after the ramp's end (cover_jobs), one of a cover left is not built: cover_waited)
    @firstgroundmod.held(lambda self, anchor, tile, prev=None: (
        firstgroundmod.COARSE if isinstance(tile, farfield.GTile) and (
            tile.key in self.coarse_keys or tile.key in self.cover_jobs)      # (held: the switch is on)
        else firstgroundmod.FAR), lambda self, anchor, tile, prev=None: (
        None if isinstance(tile, farfield.GTile) else getattr(anchor, "id", None)),
        lambda self, anchor, tile, prev=None: self.cover_waited(tile))
    def make_tile(self, anchor, tile, prev=None):
        urgencymod.wait_turn()          # (a block the game waits for first: urgency.py)
        with self.far_gate:
            return self._make_tile(anchor, tile, prev)

    def map_on(self):
        """Some connection has the 3D map open (its view frame or near the car)."""
        return any(getattr(c, "map_view", False) or getattr(c, "map_open", False) for c in self.connections)

    def worker_retex(self):
        """Re-render textures in the far-tile processes (raw photos): the 3D map open, or a camera flying high (the
        textures there upgraded as the view turns: tile_tex_px)."""
        return self.map_on() or any(c.eye_clearance() > FLY_TEX_EYE_M for c in self.connections
                                    if hasattr(c, "eye_clearance"))

    def far_limit(self):
        """Far tiles built at once (far_gate): far_drive while driving (the game needs its cores), every worker with
        the 3D map open (the game paused) or while the loading boost is on (the player waits)."""
        if any(getattr(c, "map_view", False) or getattr(c, "map_open", False) for c in self.connections) \
                or getattr(self, "boost_on", False):
            return self.far_max
        return self.far_drive

    def coarse_imagery(self):
        """The coarse cover's photos (FIRST_RAMP_CHAIN alone: one host, the whole world, raw), or None (not in this
        server's chain). Shares the imagery cache's files with the server's Imagery."""
        im = getattr(self, "_coarse_im", None)
        if im is None:
            have = {s_.name for s_ in self.imagery.chain}
            names = [n for n in FIRST_RAMP_CHAIN if n in have]
            if not names:
                self._coarse_im = False
                return None
            im = imagerymod.Imagery(os.path.join(self.cache_dir, "imagery"), names, tone=self.tone, fetcher=self.net,
                                    leaf_on=self.imagery.leaf_on, season_mode=self.imagery.season_mode)
            # (its own registration replaced the server's failover chain: put that back, the offline test reads it)
            self.net.register_chain("imagery", [s_.url for s_ in self.imagery.chain])
            self._coarse_im = im
        return im or None

    def coarse_texture(self, anchor, tile, ck, zoom, gref, px):
        """Worker thread: a coarse cover's global tile (FIRST_RAMP) with its texture from the coarse imagery alone
        (coarse_imagery: its few satellite tiles fetched here while the far-tile process builds the geometry, then
        rendered there, raw): (Built, (texture file, bytes, sources used)), or None (the usual way then). The
        server's whole chain (aerial photos first: their coverage probes, a de-shadow region's analysis in this
        interpreter, a host deferring at its rate) held the coarse step 10-15 s at a cold Elko (2026-11-11); the
        full chain's texture comes with the full selection (TileInfo.coarse: stale there)."""
        im = self.coarse_imagery()
        if im is None:
            return None
        texture = self.texture_name(*ck, self.tex_rev.get(ck, 0))
        frame_q, x0q, y0q, size_q = self.tile_where(anchor, tile)
        sq = imagerymod.gutter_square(x0q, y0q, size_q, px)
        tex = {"path": os.path.join(self.out_dir, texture), "px": px, "mask": None,
               "chain": [s_.name for s_ in im.chain], "tone": self.tone, "leaf_on": im.leaf_on,
               "season_mode": im.season_mode, "quick": False, "snow": self.far_snow(anchor, tile, px)}
        args = (blockworker.far_global_tile, tile.z, tile.x, tile.y, zoom, gref, self.layout, tex)
        fut = self.far_pool.submit(*args)           # (its geometry meanwhile: kept, a second call reads it back)
        try:
            ok = im.fetch_needed(frame_q, *sq, px, gutter=True)
        except Exception as e:      # (the geometry's call still ends; the usual way after it)
            log.debug("coarse texture %s: %s: %s", tile.key, type(e).__name__, e)
            ok = False
        built, got = fut.result()
        if got is None and ok:
            built, got = self.far_pool.submit(*args).result()
        if got is None:
            return None
        done = revisitmod.Stamped((texture, got[0], got[1]))
        done.revisit_faults = getattr(got, "revisit_faults", None)     # (the worker's record: rule K)
        return built, done

    def _make_tile(self, anchor, tile, prev=None):
        """Worker thread: build and write one far tile (and its texture). Returns its TileInfo.
        prev: the tile's stale TileInfo (--colormatch): only its texture is rendered again.
        A global tile (farfield.GTile) is built in its own frame, the same for every anchor (ck (GLOBAL_AID, key));
        a piece (farfield.Piece) is its node's tile cut to its global tile's quad."""
        # (the 3D map open: quick textures, what is on disk at once and the slow hosts' photos later: Imagery.quick)
        quick = self.imagery is not None and any(getattr(c, "map_view", False) or getattr(c, "map_open", False)
                                                 for c in self.connections)
        later = []
        if prev is not None:
            return self.retexture(anchor, tile, prev)
        t0 = time.perf_counter()
        lvl = tile.level
        px_t = self.tile_tex_px(anchor, tile)       # (the 3D map: as fine as it is on screen)
        full_px = self.tex_size(lvl)
        cover = tile.key in self.coarse_keys or (firstgroundmod.ON and tile.key in self.cover_jobs)
        if self.pvs_fields and px_t < full_px and not cover and not self.map_on():
            # (a smaller texture by the far PVS, farpvs.py: behind terrain, or all the screen resolves of it)
            self.pvs_stats["hidden" if self.pvs_hidden(anchor, tile) else "screen"] += 1
            self.pvs_stats["texels_saved_M"] += (full_px * full_px - px_t * px_t) / 1e6
        is_global = isinstance(tile, farfield.GTile)
        node = tile.base if isinstance(tile, farfield.Piece) else tile
        ck = self.far_ck(anchor.id, tile.key)
        path = os.path.join(self.out_dir, self.tile_name(*ck))
        snow = self.far_snow(anchor, tile, px_t)   # (one spec: the texture's key and its render, here or in the worker)
        pads_snap = []          # (the pads round the node's square, taken once when a render needs them: tile_pads)

        def tile_pads():        # (one snapshot per render, here and in the worker alike: its keys and paint, tq276)
            if not pads_snap:
                pads_snap.append(self.tile_pads(anchor, node, px_t))
            return pads_snap[0]
        done = None             # (texture file, bytes, sources used) when the worker rendered it (blockworker.far_tile)
        geo = None              # the geometry's future while this thread renders the texture
        coarse = None           # (Built, done) of a coarse cover's tile (coarse_texture)
        tex_b = None            # the texture's fault record (revisit.Build; None: none): a cliff shape tinted from it
        #                         is kept only with it whole (farrestore.keep's texture_faults, rule K)
        if is_global:
            zoom = farfield.global_dem_zoom(tile.z, self.layout.cells)
            gref = farfield.global_dem_zoom(tile.z + 1, self.layout.cells)
            if self.far_pool is not None and self.imagery is not None and cover and not quick:
                coarse = self.coarse_texture(anchor, tile, ck, zoom, gref, px_t)
            if coarse is not None:
                built, done = coarse
                tex_b = revisitmod.received(done)       # (the worker's faults: rule K)
            elif self.far_pool is not None and self.imagery is not None:
                # the 3D map: the quick texture in the far-tile process too (raw, what is on disk; the rest downloads
                # meanwhile and re-renders it): the global tiles are most of a map view (2026-11-07, Spokane: 26 s each
                # here, waiting on their photos one interpreter at a time)
                im = self.imagery
                px = px_t
                texture = self.texture_name(*ck, self.tex_rev.get(ck, 0))
                frame_q, x0q, y0q, size_q = self.tile_where(anchor, tile)
                later = im.fetch_later(frame_q, *imagerymod.gutter_square(x0q, y0q, size_q, px), px,
                                       gutter=True) if quick else []
                if not later and (self.deshadow is not None or self.colormatch is not None):
                    later = [im.done_token()]
                tex = {"path": os.path.join(self.out_dir, texture), "px": px, "mask": None,
                       "chain": [s_.name for s_ in im.chain], "tone": self.tone, "leaf_on": im.leaf_on,
                       "season_mode": im.season_mode, "quick": quick and bool(later), "snow": snow}
                fin_n = self.fin_name_len()
                if fin_n:                   # (its shape kept for the bulk restore: farrestore.py)
                    tex["keep_fin"] = fin_n
                args = (blockworker.far_global_tile, tile.z, tile.x, tile.y, zoom, gref, self.layout, tex)
                built, got = self.far_pool.submit(*args).result()
                if got is None and im.fetch_needed(frame_q, *imagerymod.gutter_square(x0q, y0q, size_q, px), px,
                                                   last_only=bool(tex["quick"]), gutter=True):
                    built, got = self.far_pool.submit(*args).result()
                if got is not None:
                    done = (texture, got[0], got[1])
                    tex_b = revisitmod.received(got)    # (the worker's faults: rule K)
                    if fin_n and not later:     # (final as rendered: no analyses to come; the restore's texture)
                        self.keep_texture(self.tex_key(anchor, tile, px, snow), texture, got[0], got[1], (), tex_b)
                else:
                    later = []
            elif self.far_pool is not None:
                geo = self.far_pool.submit(blockworker.far_global_geometry, tile.z, tile.x, tile.y, zoom, gref,
                                           self.layout)
                built = None
            else:
                built = self._tile_geometry(anchor, tile)
        else:
            q = self.anchor_q(anchor) if lvl <= 0 else None
            ref_zoom = anchor.zooms[lvl - 1] if lvl > 0 else None
            zoom = anchor.zooms[max(lvl, 0)]
            part = self.piece_parts.get((anchor.id, node.key)) if node is not tile else None
            analyses = self.deshadow is not None or self.colormatch is not None
            if quick and analyses and self.far_pool is not None and self.imagery is not None and node is tile:
                # the 3D map at a place not seen yet (photos still to come): the quick texture from the raw photos in
                # the far-tile process (all cores), not the finished pyramid (de-shadow, colour match) in this one
                # interpreter, which held a fresh city's first tiles 12 s (2026-11-07); the background download's
                # token re-renders it finished here once the photos are in (far_retex)
                x0q, y0q, _, _ = tile.bbox
                later = self.imagery.fetch_later(anchor.frame, *imagerymod.gutter_square(
                    x0q, y0q, tile.size, px_t), px_t, gutter=True)
            use_fin = analyses and self.far_pool is not None and node is tile and self.fin_worker_worth()
            if analyses and not later and not use_fin and self.far_pool is not None and node is tile:
                # (no finished tiles here yet: a first visit; raw now in the worker, finished re-rendered right after.
                # Driving too, not only the 3D map (the user, 2026-11-07: "apply what we learned and optimized for the 3d
                # map into driving and flying"): this interpreter rendered them one at a time beside the event loop)
                later = [self.imagery.done_token()]
            raw_quick = bool(later) and analyses
            if FAR_TRACE:
                log.info("fartrace path L%d %s quick %s analyses %s later %d use_fin %s raw %s pool %s", lvl, tile.key,
                         quick, analyses, len(later), use_fin, raw_quick, self.far_pool is not None)
            if self.far_pool is not None and self.imagery is not None and node is tile and \
                    (not analyses or raw_quick or use_fin):
                # the texture in the far-tile process too, from the imagery on disk; with the analyses on (de-shadow,
                # colour match) from this process's finished tiles on disk alone (tex["fin"]: their directories), a
                # tile not finished yet (or with a correction to come) rendered here. They were all rendered here:
                # 81 s of one interpreter's time in a 10 min first visit beside the event loop (2026-11-04)
                texture = self.texture_name(anchor.id, tile.key, self.tex_rev.get(ck, 0))
                im = self.imagery
                tex = {"path": os.path.join(self.out_dir, texture), "px": px_t,
                       "mask": (os.path.join(self.out_dir, surfacemod.road_mask_name(texture)),
                                self.road_mask_px(lvl)) if self.road_masks else None,
                       "chain": [s.name for s in im.chain], "tone": self.tone, "leaf_on": im.leaf_on,
                       "season_mode": im.season_mode, "pads": tile_pads(), **self.gen_far_tex(),
                       "snow": snow}
                if analyses and not raw_quick:
                    tex["fin"] = {s.name: im._fin_sigs.setdefault(s.name, im._fin_sig(s)) for s in im.chain}
                if not raw_quick and self.fin_name_len():   # (a final texture: kept for the bulk restore)
                    tex["keep_fin"] = self.fin_name_len()
                if raw_quick:
                    tex["quick"] = quick        # (driving: every photo, fetched first if missing; the map: what is there)
                elif quick:     # (the 3D map: what is on disk now, the slow hosts' photos downloaded meanwhile)
                    x0q, y0q, _, _ = tile.bbox
                    later = im.fetch_later(anchor.frame, *imagerymod.gutter_square(x0q, y0q, tile.size, tex["px"]),
                                           tex["px"], gutter=True)
                    if later:
                        tex["quick"] = True
                args = (blockworker.far_tile, anchor.id, anchor.lat, anchor.lon, tile, zoom, q,
                        ref_zoom, self.near_visual in BLOCK_DRAWN, self.layout, tex)
                built, got = self.far_pool.submit(*args).result()
                if analyses and not raw_quick:
                    self.fin_worker_hits.append(got is not None)
                if got is None and analyses and not raw_quick:
                    # the 3D map, the finished tiles not on disk (a first visit whose photos the prefetch brought
                    # already): raw in the worker too, finished right after it is shown, not in this interpreter
                    # (Tulsa 2026-11-07: ten first tiles 7 s each here, all at once)
                    later = later or [im.done_token()]
                    raw_quick = True
                    tex.pop("fin", None)
                    tex.pop("keep_fin", None)
                    tex["quick"] = quick
                    args = args[:-1] + (tex,)
                    built, got = self.far_pool.submit(*args).result()
                if got is None and (not analyses or raw_quick):
                    # a photo tile was not on disk (its prefetch dropped: a host at its daily budget, GitHub #116, or a
                    # fast drive): fetched here, the render goes back to the workers (rendered in this process, one
                    # interpreter for every far thread, the far field waited on it); here only if that fails too
                    x0, y0, _, _ = tile.bbox
                    sq_t = imagerymod.gutter_square(x0, y0, tile.size, tex["px"])
                    if genground.ON and not tex.get("quick"):   # (the generated ground's squares: render_far)
                        for a in genground.far_fetch(*sq_t, tex["px"], tile.level):
                            im.fetch_needed(anchor.frame, *a)
                    if im.fetch_needed(anchor.frame, *sq_t, tex["px"], last_only=bool(tex.get("quick")), gutter=True):
                        built, got = self.far_pool.submit(*args).result()
                        self.refetched += 1
                if got is not None:
                    done = (texture, got[0], got[1])
            elif part is not None:          # (another piece of this node built it)
                built = part["built"]
            elif self.far_pool is not None:
                # the geometry in a far-tile process while this thread warps the texture from the finished imagery (no
                # analysis waits there any more: imagery.Imagery.finished); the steps that need both after it
                geo = self.far_pool.submit(blockworker.far_geometry, anchor.id, anchor.lat, anchor.lon, node,
                                           zoom, q, ref_zoom, self.near_visual in BLOCK_DRAWN, self.layout)
                built = None
            else:
                built = self._tile_geometry(anchor, node)
        t1 = time.perf_counter()
        geo_wait = 0.0
        material = texture = used = None
        tex_bytes = 0
        tex_whole = False       # (the texture kept or rendered here with a complete fault record: the piece memo's, rule K)
        tk = mask_here = None   # (its fartex key and this render's road mask: the piece memo's, Codex r276a P2b)
        pending = set() if self.colormatch is not None or self.deshadow is not None else None
        part = self.piece_parts.get((anchor.id, node.key)) if node is not tile else None
        if done is not None:
            texture, tex_bytes, used = done
            if later:
                pending = set(pending or ()) | set(later)
            material = self.matslots.take(ck)
            self.degraded.discard(ck)
            self.imagery_worker += 1
        elif part is not None and part.get("tex") is not None and \
                part["tex"][4] == self.tex_key(anchor, tile, px_t, snow, pads=tile_pads()):
            # the node's texture, another piece's, when it is this one's now too: its key (the pad snapshot, Codex
            # r276a P2b) and its road mask with it (put_road_mask: its own or none)
            texture = self.texture_name(*ck, self.tex_rev.get(ck, 0))
            data, tex_bytes, used, was, _tk, mask_data = part["tex"]
            surfacemod.put_road_mask(os.path.join(self.out_dir, texture), mask_data)
            self.write_file(os.path.join(self.out_dir, texture), data)
            if was:             # (the photos it waits for: the sibling's too, analyses off as well)
                pending = set(pending or ()) | set(was)
            material = self.matslots.take(ck)
            self.degraded.discard(ck)
        elif self.imagery is not None:
            try:
                px = px_t
                texture = self.texture_name(*ck, self.tex_rev.get(ck, 0))
                pads = None if is_global else tile_pads()
                tk = self.tex_key(anchor, tile, px, snow, pads=pads)
                hit = revisitmod.load(self.cache_dir, "fartex", tk)
                if hit is not None:         # (rendered in this place before: the revisit cache)
                    blobs, extra = hit
                    # (kept files: hard-linked, nothing written; the entry's mask or none, never a file left before)
                    mask_here = surfacemod.put_road_mask(os.path.join(self.out_dir, texture), blobs.get("mask.dds"))
                    revisitmod.place(blobs["tex.dds"], os.path.join(self.out_dir, texture))
                    tex_bytes, used = int(extra["tex_bytes"]), extra["used"]
                    tex_whole = True            # (kept: whole)
                    tex_b = revisitmod.taken((0, 0, None))
                    if pending is not None:     # (kept with corrections still to come: their regions, as rendered)
                        pending |= kept_pending(extra)
                else:
                    f0 = revisitmod.begin()         # (this render's faults alone: revisit.scope)
                    try:
                        if quick and not is_global and not later:
                            frame_q, x0q, y0q, size_q = self.tile_where(anchor, tile)
                            later = self.imagery.fetch_later(frame_q, *imagerymod.gutter_square(x0q, y0q, size_q, px),
                                                             px, gutter=True)
                        if later:
                            pending = set(pending or ()) | set(later)
                            with self.imagery.quick():
                                rgb, used = self.render_tile(anchor, tile, px, pending)
                        else:
                            rgb, used = self.render_tile(anchor, tile, px, pending)
                        if geo is not None:
                            w0 = time.perf_counter()
                            built, geo = geo.result(), None
                            geo_wait = time.perf_counter() - w0
                        # (its grid's faults, wherever it was made: the rock and snow drawn from it, rule K)
                        revisitmod.received(built)
                        masks = []
                        tex_bytes = self.finish_tile_texture(anchor, tile, px, rgb, built.grid, texture, snow,
                                                             pads=pads, masks=masks)
                        mask_here = masks[0] if masks else None
                    finally:
                        revisitmod.end(f0)
                    tex_whole = revisitmod.saveable(f0)
                    tex_b = f0
                    self.keep_texture(tk, texture, tex_bytes, used, pending, f0, mask=mask_here)
                material = self.matslots.take(ck)
                self.degraded.discard(ck)
            except imagerymod.ImageryError as e:
                # Network trouble: this tile keeps the palette look (the mod's static material).
                self.degraded.add(ck)
                self.imagery_failures += 1
                if self.imagery_failures % 100 == 1:
                    log.warning("tile %s of anchor %d: no imagery (%s), palette material (%d tiles so far)",
                                tile.key, anchor.id, e, self.imagery_failures)
                if not (self.net is not None and getattr(self.net, "offline_flag", False)):
                    if geo is not None:
                        w0 = time.perf_counter()
                        built, geo = geo.result(), None
                        geo_wait += time.perf_counter() - w0
                    material = self.matslots.take(ck)
                    texture = self.texture_name(*ck, self.tex_rev.get(ck, 0))
                    fallback_rgb = farfield.palette_fallback_rgb(getattr(built, "grid", None))
                    surfacemod.put_road_mask(os.path.join(self.out_dir, texture), None)     # (no mask)
                    tex_bytes = imagerymod.write_dds(os.path.join(self.out_dir, texture), fallback_rgb,
                                                     imagerymod.FAR_SRGB)
        if geo is not None:             # (a revisit hit, or no imagery)
            w0 = time.perf_counter()
            built = geo.result()
            geo_wait += time.perf_counter() - w0
        grid_rec = getattr(built, "revisit_faults", None)     # (its grid's record: a retexture's, rule K)
        if node is not tile:            # a piece: its node cut to its global tile
            if part is None:
                tex = None
                if material is not None and ck not in self.degraded and tex_whole and tk is not None:
                    with open(os.path.join(self.out_dir, texture), "rb") as fh:
                        data = fh.read()
                    mask_data = None
                    if mask_here is not None:       # (this render's mask: handed on with the photo)
                        with open(mask_here, "rb") as fh:
                            mask_data = fh.read()
                    tex = (data, tex_bytes, used, frozenset(pending or ()), tk, mask_data)
                self.piece_parts[(anchor.id, node.key)] = {"built": built, "tex": tex}
                while len(self.piece_parts) > PIECE_PARTS:
                    self.piece_parts.popitem(last=False)
            built = farfield.clip_built(built, tile.quad)
        from cliffsettings import SETTINGS as cliff_settings
        cliff_context = {}
        photo = None
        if cliff_settings.natural:
            cliff_texture = os.path.join(self.out_dir, texture) if material is not None else None
            cliff_context = dict(cliff_frame=self.tile_where(anchor, tile)[0], cliff_surface=self.surface,
                                 cliff_texture=cliff_texture)
            photo = farrestoremod.photo_identity(cliff_texture) if cliff_texture is not None else None
            # Global worker photos may have been corrected here. Cache the shape
            # against the final bytes, never pair its earlier colors with a new photo.
            base_key = getattr(built, "fin_base_key", None)
            if is_global and base_key is not None and material is not None and self.fin_name_len() and \
                    getattr(built, "shape_photo", None) != photo:
                farrestoremod.keep(self.cache_dir, farrestoremod.key(base_key, px_t, len(material), photo),
                                   built, px_t, len(material), texture_faults=tex_b, **cliff_context)
        t2 = time.perf_counter()
        sp = getattr(built, "shape_plain", None) if node is tile else None
        if cliff_settings.natural and getattr(built, "shape_photo", None) != photo:
            sp = None
        if sp is not None and material is not None and self.far_format == "cdae" and cdae.PACKED and \
                sp[1] == len(material) and sp[2] == px_t:
            # (the worker encoded it, kept for the bulk restore: only the name stamped in here; farrestore.py)
            data = farrestoremod.stamp(sp[0], sp[1], material)
            self.write_file(path, data)
            size = len(data)
        else:
            size = farfield.write_built(path, built, self.far_format, material or farfield.MATERIAL,
                                        textured=material is not None, tex_px=px_t, **cliff_context)
        dt = time.perf_counter() - t0
        self.build_stats.append(dt)
        tex_s = t2 - t1 - geo_wait
        self.level_stats.setdefault(lvl, deque(maxlen=200)).append((dt - tex_s, tex_s, size, tex_bytes))
        sources = frozenset()
        if self.credits is not None:        # the tile's imagery and DEM sources (data credits)
            frame, x0, y0, s = self.tile_where(anchor, tile)
            sources = creditsmod.tile_sources(frame, (x0, y0, x0 + s, y0 + s), self.dem, zoom,
                                              used if material is not None else None)
            if material is not None:        # (the winter packs its snow read)
                sources |= snowcovermod.credit_ids(snow)
        info = TileInfo(built.pos, built.err, built.sink, built.skirt, built.grid, size, dt,
                        material, texture, tex_bytes, tex_s, credits=sources, err_n=built.lod_err,
                        grid_faults=grid_rec)
        info.tile = tile
        info.cliff_colors = bool(getattr(built, "cliff_colors", False))
        info.tex_px = px_t
        info.coarse = coarse is not None
        if is_global:
            info.frame = farfield.global_frame_ll(tile.z, tile.x, tile.y)
        if material is not None and self.far_format == "cdae":    # the pooled shape path (matslots.py)
            info.shape = matslotsmod.MatSlots.file(material)
            matslotsmod.place(path, os.path.join(self.out_dir, info.shape))
        if material is not None:
            info.rev = self.tex_rev.get(ck, 0)
            info.cm_pending = frozenset(pending or ())
            if ck in self.degraded:
                info.stale = True
        return info

    def tex_key(self, anchor, tile, px, snow=None, pads=None):
        """The revisit cache's key of a far tile's texture rendered here (revisit.py): a global tile's names no anchor
        (any anchor's, any session's); a piece's is its node's (the same texture). snow: the spec it is rendered with
        (far_snow; None: no snow, no key part). pads: the render's pad snapshot (tile_pads; None: none, the same part
        as []; a global tile paints none, no part), tq276."""
        import season as seasonmod
        im = self.imagery
        sn = snowcovermod.key_parts(snow)
        if isinstance(tile, farfield.GTile):
            # (the season's week, season_key, as the far and base photo keys: "auto" alone served October's fall
            # colours in late November; a global tile's grade is its own latitude's)
            sk = seasonmod.season_key(im.season_mode, farfield.global_frame_ll(tile.z, tile.x, tile.y)[0])
            return revisitmod.key("fartex", "m", farfield.GLOBAL_GEO_VERSION, tile.key, px, [s.name for s in im.chain],
                                  self.tone, im.leaf_on, sk, self.tex_modes, self.layout.cells,
                                  farfield.global_dem_zoom(tile.z, self.layout.cells), *sn,
                                  *self._far_tex_tag(anchor, tile))
        if isinstance(tile, farfield.Piece):
            tile = tile.base
        # (the generated ground's near rings, render_far: its trees and map data, as blockworker._far_tile_key's; the
        # Codex review of a3c7895f)
        gsize = imagerymod.gutter_square(0.0, 0.0, tile.size, px)[2]
        gen = (genground.far_key(self.mapdata, getattr(self, "veg", None) is not None),) \
            if genground.far_enabled(tile.level, gsize, px) else ()
        return revisitmod.key("fartex", *revisitmod.frame_parts(anchor.lat, anchor.lon), tile.key, px,
                              self.road_mask_px(tile.level) if self.road_masks else 0, [s.name for s in im.chain],
                              self.tone, im.leaf_on, seasonmod.season_key(im.season_mode, float(anchor.lat)),
                              self.tex_modes, roadsmod.ROADS_IN_GROUND,
                              self.mapdata.versions() if self.mapdata is not None else None,
                              self.road_widths is not None, self.surface is not None, self.layout.cells,
                              anchor.zooms[max(tile.level, 0)], *gen, *sn, ("pads", surfacemod.pads_key(pads)),
                              *self._far_tex_tag(anchor, tile))

    def _far_tex_tag(self, anchor, tile):
        """Codex r2 #4: a far texture's rock and snow come from its geometry's grid, so its key takes the geometry's
        airport tag (blockworker.far_tag / far_global_tag) where that is an area tag; () off, beyond reach and at a
        coarse level (dev's key there). farfin inherits it through its base key. Codex r5 #3: at an anchor level <= 0
        with grading and joint bridge profiles on (blockworker.far_policy_r) the geometry's ("rules", ...): this
        server's ground rules, the whole snapshot."""
        ag = getattr(self, "airports", None)
        if isinstance(tile, farfield.GTile):
            tag = blockworker.far_global_tag(ag, tile.z, tile.x, tile.y)
        else:
            tag = blockworker.far_tag(ag, anchor.lat, anchor.lon, tile,
                                      grading=bool(getattr(self, "grading", False)),
                                      rules=lambda: Server.ground_rules(self))
        return (tag,) if isinstance(tag, tuple) else ()

    def keep_texture(self, tk, texture, tex_bytes, used, pending, f0, mask=None):
        """A far texture rendered here kept in the revisit cache when it is final: no colour-match or de-shadow region
        still to come (pending), nothing it read failed (f0: its revisit.Build, the render's scope or a far-tile
        process's, revisit.received; None, no fault record: not kept, rule K). One whose only corrections to come are colour-match / de-shadow regions
        is kept with them (extra "pending": kept_pending gives them back; the tile is then rendered again when they
        are ready, as one rendered now): the global far tiles waited on regions that were still queued at every
        visit, and their textures were rendered twice each time (2026-11-12). mask: the render's road mask file
        (finish_tile_texture's masks, surface.put_road_mask; None: it has none), kept beside it (Codex r276a P1)."""
        if not revisitmod.ON or not revisitmod.saveable(f0):
            return
        regions = []
        for rk in pending or ():
            if not isinstance(rk, tuple) or not rk or rk[0] == imagerymod.IMG_PENDING or \
                    not all(isinstance(v, (str, int, np.integer)) for v in rk):
                return                  # (a quick render's photos still to come: not kept)
            regions.append([v if isinstance(v, str) else int(v) for v in rk])
        try:
            blobs = {"tex.dds": revisitmod.Side(os.path.join(self.out_dir, texture))}     # (linked in, not copied)
            if mask is not None:        # (the render's own road mask, put_road_mask's path: none, no side)
                blobs["mask.dds"] = revisitmod.Side(mask)
            extra = {"tex_bytes": int(tex_bytes), "used": {str(n): int(c) for n, c in (used or {}).items()}}
            if regions:
                extra["pending"] = sorted(regions, key=str)
            revisitmod.store(self.cache_dir, "fartex", tk, blobs, extra)
        except Exception as e:          # (not kept rather than no tile)
            log.debug("revisit: far texture %s not kept: %s: %s", texture, type(e).__name__, e)

    def fin_name_len(self):
        """The pooled material names' length while far tiles are kept for the bulk restore (farrestore.py: the
        workers keep each finished shape with a placeholder name that long), else 0."""
        if not farrestoremod.ON or not revisitmod.ON or self.far_format != "cdae" or not cdae.PACKED or \
                self.far_pool is None or self.imagery is None:
            return 0
        return len(self.matslots.name(0))

    def maybe_restore(self, conn, anchor):
        """Event loop (Connection._stream): the connection's queued far tiles that the revisit cache may hold finished
        put back in bulk (restore_far) when there are MIN_BATCH or more not tried yet; once per queue. Not with the
        3D map open (its textures follow the screen) nor for a coarse cover's or a piece's tiles."""
        fast.require_far_lease("bulk far restore")
        reservation = conn.far.reserve_restore(conn, self, anchor, farrestoremod.MIN_BATCH)
        if reservation is None:
            return
        # each slot under a restore lease of its own, all admitted in this loop turn (farowner O1); a slot owned or
        # being deleted since the reservation's checks is left to the usual build, to be tried again later
        leases, kept = {}, []
        for t, ck in zip(*reservation):
            lease = farowner.admit(self, ck, "restore")
            if lease is None:
                if getattr(self.far_owner.get(ck), "kind", None) != "restore":
                    self.restoring.discard(ck)
                self.restore_tried.discard(ck)
                continue
            leases[ck] = lease
            kept.append(t)
        if not leases:
            return
        loop = asyncio.get_running_loop()
        try:
            fut = farowner.dispatch(loop, self.restore_pool, self.restore_far, anchor, kept, loop, leases)
        except Exception as e:          # (refused, never runs: the slots go to the usual builds, the stream goes on)
            for lease in leases.values():
                farowner.release(self, lease)
            self.restore_tried.difference_update(leases)
            log.warning("far restore not started: %r", e)
            return
        fut.add_done_callback(lambda f: fast._ef.restore_finished(self, leases, f, log))

    def restore_far(self, anchor, tiles, loop, leases):
        """Restore executor: the batch's tiles found and written, each chunk published on the loop by _restored."""
        fast.require_far_lease("restore_batches")
        publish = functools.partial(self._restored, leases)
        tiles, padded = self.restore_padless(anchor, tiles)
        if padded:          # (their leases released on the loop, as a chunk's tiles not found: the usual build)
            loop.call_soon_threadsafe(publish, padded, {})
        fast._ef.restore_batches(self, anchor, tiles, loop, globals(), farrestoremod.FIRST_CHUNK, farrestoremod.CHUNK,
                                 publish)

    def restore_padless(self, anchor, tiles):
        """Restore executor: (the tiles the bulk restore may put back, the slots (far_ck) of the rest). Its spec
        (native restore_tiles.rs) carries no pads, so it finds only renders made with none (surface.pads_key: None
        as []); a tile with pads round it now is left to the usual build, which keys and paints the pads it has now
        (Codex r276a P2: a restored no-pad tile stood beside a fresh one with pads). The pads are looked for over the
        widest square of the sizes the restore may publish (restore_tiles.rs prepare's: a coarser texture's gutter
        reaches farther, ~8.5 m at 256 px of a 256 m tile, ~2 m at 1024; the squares nest), the coarsest size whose
        texels draw pads (tile_pads not None; Codex r276b P2). A global tile paints none.
        A kept tile's road mask at the revision it is restored to (a failed render's, never published: a cliff
        shape write that failed after the mask) is removed first, so the restore's photo stands with the entry's
        own mask or none (Codex r276b P2); one not removed goes to the usual build too."""
        keep, padded = [], []
        empty = surfacemod.pads_key(None)
        for t in tiles:
            if not isinstance(t, farfield.GTile):
                ck = self.far_ck(anchor.id, t.key)
                base = self.tile_tex_px(anchor, t)
                pxs = sorted([base] + [base << k for k in (1, 2) if base << k <= farpvsmod.UP_PX_MAX]
                             + [base >> k for k in (1, 2, 3) if base >> k >= farrestoremod.MIN_PX])
                snap = None
                for px in pxs:          # (coarsest first: its square holds the finer ones')
                    snap = self.tile_pads(anchor, t, px)
                    if snap is not None:
                        break
                if surfacemod.pads_key(snap) != empty:
                    padded.append(ck)
                    continue
                if self.road_masks:
                    try:
                        surfacemod.put_road_mask(os.path.join(
                            self.out_dir, self.texture_name(*ck, self.tex_rev.get(ck, 0))), None)
                    except OSError as e:
                        log.debug("far restore: %s: mask not removed: %s", t.key, e)
                        padded.append(ck)
                        continue
            keep.append(t)
        return keep, padded

    def _restored(self, leases, cks, infos):
        """Event loop: a restore chunk's tiles: the ones put back into the tile cache (as a build's: _tile_done) while
        their restore lease still holds the slot, the rest left to the usual build; the streamers woken."""
        fast._ef.restore_publish(self, cks, infos, leases)

    @staticmethod
    def write_file(path, data):
        """path written atomically (staging: the game sees only finished files)."""
        tmp = staging.tmp_for(path)
        with open(tmp, "wb") as f:
            f.write(data)
        staging.replace(tmp, path)

    def finish_tile_texture(self, anchor, tile, px, photo, grid, texture, snow=None, pads=None, masks=None):
        """snow: the spec the texture is made with (far_snow, the one its tex_key holds; None: none). pads: the
        render's pad snapshot (tile_pads, the one its tex_key holds; None: none): painted into the photo and its road
        mask, never the pads kept since (tq276). masks: a list given gets the road mask's path (write_road_mask:
        None, none), what keep_texture keeps beside it."""
        masks = [] if masks is None else masks
        path = os.path.join(self.out_dir, texture)
        pads = self._pad_rings(pads)
        if isinstance(photo, imagerymod.FarPhoto):
            frame, x0, y0, size = self.tile_where(anchor, tile)
            rock = rockfacemod.tile_inputs(frame, x0, y0, size, px, grid)
            sl = snowcovermod.look_from_rock(snow, frame, rock, *self.snow_masks(anchor, tile, px, snow, pads))
            if isinstance(tile, farfield.GTile):
                return photo.write(path, rock, imagerymod.FAR_SRGB, snow=sl)
            if not surfacemod.far_photo_roads(size, px):
                node = tile.base if isinstance(tile, farfield.Piece) else tile
                masks.append(self.write_road_mask(anchor, node, px, texture, pads))
                return photo.write(path, rock, imagerymod.FAR_SRGB, snow=sl)
            if not (PAINT_WORKER and self.far_pool is not None and self.surface is not None):
                node = tile.base if isinstance(tile, farfield.Piece) else tile
                x, y, _, _ = node.bbox
                sq = imagerymod.gutter_square(x, y, node.size, px)
                layers = None
                try:
                    layers = surfacemod.square_paint_layers(anchor.frame, *sq, px, px, self.surface, self.road_widths,
                                                            pads=pads)
                except Exception as e:      # (no roads painted: not kept, rule K)
                    log.debug("road faces of %s: %s", node.key, e)
                    revisitmod.fault(here=True)
                masks.append(self.write_road_mask(anchor, node, px, texture, pads))
                return photo.write(path, rock, imagerymod.FAR_SRGB, paint=layers, snow=sl)
            rgb = photo.shade(rock)
        else:
            rgb = self.rock_faces(anchor, tile, px, photo, grid)
        if not isinstance(tile, farfield.GTile):
            node = tile.base if isinstance(tile, farfield.Piece) else tile
            rgb = self.road_faces(anchor, node, px, rgb, pads)
            masks.append(self.write_road_mask(anchor, node, px, texture, pads))
        if snow is not None:        # (winter: after the roads, as the FarPhoto paths and the blocks)
            frame, x0, y0, size = self.tile_where(anchor, tile)
            sq = imagerymod.gutter_square(x0, y0, size, px)
            generated = not isinstance(tile, farfield.GTile) and genground.far_enabled(tile.level, sq[2], px)
            g = None if grid is None else rockfacemod.tile_grid(grid, size, generated)
            rgb = snowcovermod.apply_kept(snow, rgb, frame, *sq, g, x0, y0,
                                          size / (g.shape[1] - 1) if g is not None and g.ndim == 2 else 1.0,
                                          *self.snow_masks(anchor, tile, px, snow, pads))
        return genground.write_far_dds(path, rgb, imagerymod.FAR_SRGB)

    def rock_faces(self, anchor, tile, px, rgb, grid):
        """The far tile's photo with its steep ground drawn as rock (rockface.py: cliffs were the photo's top
        stretched down the wall); as it was if that fails."""
        if grid is None:
            return rgb
        try:
            frame, x0, y0, size = self.tile_where(anchor, tile)
            sq = imagerymod.gutter_square(x0, y0, size, px)
            generated = not isinstance(tile, farfield.GTile) and genground.far_enabled(tile.level, sq[2], px)
            return rockfacemod.tile_rock(rgb, frame, sq, grid, x0, y0, size, generated)
        except Exception as e:          # the photo as it is (not kept: rule K)
            log.debug("rock faces of %s: %s", tile.key, e)
            revisitmod.fault(here=True)
            return rgb

    def tile_pads(self, anchor, tile, px):
        """The gas station and runway pads round a far tile's photo square (surface._square_pads) for the far-tile
        process that paints its roads (blockworker._far_tile_), or None where its texels are too coarse for roads
        and no road mask is drawn; blockworker.PADS_SHORT if they failed, (PADS_SHORT, the others) if only the runways
        did. One snapshot per far-tile render (tq276): the render (here or in the far-tile process, its road mask
        too) paints it and both texture keys hold it (tex_key, blockworker._far_tile_key: surface.pads_key), so a
        render made before a station's road tile published its pads is not kept as the one made after."""
        if not roadsmod.ROADS_IN_GROUND or self.surface is None:
            return None
        try:
            x0, y0, _, _ = tile.bbox
            sq = imagerymod.gutter_square(x0, y0, tile.size, px)
            if sq[2] / max(px, 1) > surfacemod.PHOTO_ROADS_MAX_TEXEL and \
                    not (self.road_masks and self.road_mask_px(tile.level)):
                return None
            return surfacemod._square_pads(anchor.frame, *sq, self.surface, strict=True)
        except surfacemod.PadsShort as e:   # (the runways failed: the others painted, the render not kept, rule K)
            log.debug("pads of %s: %s", tile.key, e)
            revisitmod.fault(here=True)
            return blockworker.PADS_SHORT, e.rings
        except Exception as e:          # (painted without them: the far-tile process keeps nothing of it, rule K)
            log.debug("pads of %s: %s: %s", tile.key, type(e).__name__, e)
            revisitmod.fault(here=True)
            return blockworker.PADS_SHORT

    @staticmethod
    def _pad_rings(pads):
        """A tile_pads snapshot as the rings painted ([]: none); a short one (blockworker.PADS_SHORT, alone or with
        the rings collected before the runways failed) is a fault of this render's scope (rule K)."""
        if isinstance(pads, str):
            revisitmod.fault(here=True)
            return []
        if isinstance(pads, tuple) and pads and pads[0] == blockworker.PADS_SHORT:
            revisitmod.fault(here=True)
            return list(pads[1] or ())
        return list(pads or ())

    def road_faces(self, anchor, tile, px, rgb, pads=None):
        """The far tile's photo with the carriageways painted in (roads.ROADS_IN_GROUND, surface.paint_square: the
        near ring the drawn block does not cover); as it was otherwise or if that fails. pads: the render's snapshot
        (tile_pads; None: none), never the pads kept since (tq276)."""
        if not roadsmod.ROADS_IN_GROUND:
            return rgb
        try:
            rings = self._pad_rings(pads)
            x0, y0, _, _ = tile.bbox
            sq = imagerymod.gutter_square(x0, y0, tile.size, px)
            if PAINT_WORKER and self.far_pool is not None and self.surface is not None and \
                    sq[2] / max(rgb.shape[1], 1) <= surfacemod.PHOTO_ROADS_MAX_TEXEL:
                # in a far-tile process (blockworker.far_paint: the cells' paint lists are kept there), with this
                # server's gas station and runway pads; here only if that fails. In this interpreter the paint's Python
                # was 44-153 sample-s a visit beside the event loop (expo-baseline 2026-11-12)
                try:
                    out, n, lidar = self.far_pool.submit(blockworker.far_paint, anchor.lat, anchor.lon, *sq, rgb,
                                                         rings).result()
                    revisitmod.carry(n, lidar)          # (what the paint read short: this texture is not kept)
                    return out
                except Exception as e:      # (a pool in trouble: painted here)
                    log.debug("road faces of %s in a far-tile process: %s: %s", tile.key, type(e).__name__, e)
            return surfacemod.paint_square(rgb, anchor.frame, *sq, self.surface, self.road_widths, pads=rings)
        except Exception as e:          # the photo as it is (not kept: rule K)
            log.debug("road faces of %s: %s", tile.key, e)
            revisitmod.fault(here=True)
            return rgb

    def road_mask_px(self, level):
        """The road mask's edge for a near level (farfield.NEAR_MASK_PX), or 0 (none)."""
        return farfield.NEAR_MASK_PX.get(level - self.layout.exact_level, 0)

    def write_road_mask(self, anchor, tile, px, texture, pads=None):
        """The near tile's road mask beside its texture (self.road_masks: mesh mode; surface.road_mask, over the
        photo's square with its gutter, at road_mask_px), written before the texture (the mod looks for it when it
        sets the texture). pads: the render's snapshot (tile_pads; None: none), as its texture's (tq276). The mask's
        path, or None: none (surface.put_road_mask removes an earlier render's: Codex r276a P1)."""
        mpx = self.road_mask_px(tile.level)
        if not self.road_masks or not mpx:      # (none ever at this level: road_masks and its px are the server's)
            return None
        mask = None
        try:
            x0, y0, _, _ = tile.bbox
            mask = surfacemod.road_mask(anchor.frame, *imagerymod.gutter_square(x0, y0, tile.size, px), mpx,
                                        self.surface, self.road_widths, pads=self._pad_rings(pads))
        except Exception as e:          # the tile without its asphalt layer (not kept: rule K)
            log.debug("road mask of %s: %s", tile.key, e)
            revisitmod.fault(here=True)
        try:
            return surfacemod.put_road_mask(os.path.join(self.out_dir, texture), mask)
        except Exception as e:          # (not written or not removed: not kept, rule K)
            log.debug("road mask of %s: %s: %s", tile.key, type(e).__name__, e)
            revisitmod.fault(here=True)
            return None

    def _tile_geometry(self, anchor, tile):
        """Geometry for direct builds and photo-driven cliff refreshes, without retaining meshes in RAM. The Built
        carries its fault record (revisit.stamp: the far-tile process's, or this build's own scope here), taken by
        the texture rendered on its grid (rule K)."""
        def base_for(graded):           # (airportgrade's integer level rule, as blockworker._far_dem)
            return self.airports.wrap(self.dem) if self.airports is not None and graded else self.dem
        if isinstance(tile, farfield.GTile):
            base = base_for(airportgrademod.graded_zoom(tile.z))
            zoom = farfield.global_dem_zoom(tile.z, self.layout.cells)
            ref = farfield.global_dem_zoom(tile.z + 1, self.layout.cells)
            if self.far_pool is not None:
                return self.far_pool.submit(blockworker.far_global_geometry, tile.z, tile.x, tile.y,
                                            zoom, ref, self.layout).result()
            with revisitmod.scope() as b:
                if self.sea is not None:
                    base = seacarvemod.SeaDem(base, None)
                built = farfield.build_global(base, tile.z, tile.x, tile.y, zoom, ref, self.layout)
            return revisitmod.stamp(built, b)
        node = tile.base if isinstance(tile, farfield.Piece) else tile
        lvl = node.level
        zoom = anchor.zooms[max(lvl, 0)]
        ref = anchor.zooms[lvl - 1] if lvl > 0 else None
        q = self.anchor_q(anchor) if lvl <= 0 else None
        base = base_for(airportgrademod.graded_level(lvl))
        if self.far_pool is not None:
            built = self.far_pool.submit(blockworker.far_geometry, anchor.id, anchor.lat, anchor.lon, node,
                                        zoom, q, ref, self.near_visual in BLOCK_DRAWN, self.layout).result()
        else:
            with revisitmod.scope() as b:
                if self.sea is not None:
                    base = seacarvemod.SeaDem(base, self.sea if lvl <= seacarvemod.CARVE_MAX_LEVEL else None)
                grader = self.grader_for(anchor)
                src = (gradingmod.GradedDem(base, grader) if lvl <= 0 else gradingmod.DeckGroundDem(base, grader)) \
                    if grader is not None else base
                built = farfield.build_tile(anchor.frame, src, node, zoom, q, ref,
                                            with_sink=self.near_visual in BLOCK_DRAWN, layout=self.layout)
            revisitmod.stamp(built, b)
        if node is tile:
            return built
        out = farfield.clip_built(built, tile.quad)
        out.revisit_faults = getattr(built, "revisit_faults", None)     # (the node's record: its piece's grid)
        return out

    def retexture(self, anchor, tile, prev):
        """Refresh the photo and, when enabled, its baked cliff colors at a new immutable shape path."""
        info = self._retexture(anchor, tile, prev)
        from cliffsettings import SETTINGS
        if not SETTINGS.natural or not prev.cliff_colors or self.far_format != "cdae" or \
                info.rev == prev.rev or info.material is None:
            return info
        built = self._tile_geometry(anchor, tile)
        ck = self.far_ck(anchor.id, tile.key)
        name = f"{os.path.splitext(self.tile_name(*ck))[0]}_r{info.rev}.cdae"
        texture = os.path.join(self.out_dir, info.texture)
        context = dict(cliff_frame=self.tile_where(anchor, tile)[0], cliff_surface=self.surface,
                       cliff_texture=texture)
        base_key = getattr(built, "fin_base_key", None)
        if isinstance(tile, farfield.GTile) and base_key is not None and self.fin_name_len():
            photo = farrestoremod.photo_identity(texture)
            farrestoremod.keep(self.cache_dir, farrestoremod.key(base_key, info.tex_px, len(info.material), photo),
                               built, info.tex_px, len(info.material),
                               texture_faults=revisitmod.taken(info.tex_faults), **context)   # (rule K)
        plain = getattr(built, "shape_plain", None)
        path = os.path.join(self.out_dir, name)
        if plain is not None and cdae.PACKED:
            data = farrestoremod.stamp(plain[0], plain[1], info.material)
            self.write_file(path, data)
            size = len(data)
        else:
            size = farfield.write_built(path, built, "cdae", info.material,
                                        textured=True, tex_px=info.tex_px, **context)
        return replace(info, shape=name, mesh_rev=info.rev, bytes=size,
                       cliff_colors=bool(getattr(built, "cliff_colors", False)))

    def _retexture(self, anchor, tile, prev):
        """Worker thread: render a stale tile's texture again (its colour-match regions are ready now)
        under the next revision's file name; the shape and its material name stay. Network trouble:
        the previous TileInfo, still stale."""
        t0 = time.perf_counter()
        # (at the largest size its viewers need: a global tile two games show from different anchors rendered at the
        # first viewer's size was short for the other, whose size check asked again after every render, Codex r259h S4)
        px = max(self.tile_tex_px(anchor, tile), self.__dict__.get("retex_want", {}).get(
            self.far_ck(anchor.id, tile.key), 0))
        pending = set()
        snow = self.far_snow(anchor, tile, px)     # (one spec: the texture and its key)
        # (one pad snapshot for the render, wherever it is made, and its key: tq276; a global tile paints none)
        pads = None if isinstance(tile, farfield.GTile) else \
            self.tile_pads(anchor, tile.base if isinstance(tile, farfield.Piece) else tile, px)
        # (a global tile sharpened from a small texture, the coarse cover's or a hidden one's (farpvs.py): in a far-tile
        # process like its first build, not in this interpreter)
        upgrade = isinstance(tile, farfield.GTile) and (prev.coarse or 0 < (prev.tex_px or 0) < px)
        if (self.worker_retex() or upgrade) and self.far_pool is not None and self.imagery is not None and \
                isinstance(tile, farfield.GTile):
            ck = self.far_ck(anchor.id, tile.key)
            texture = self.texture_name(*ck, prev.rev + 1)
            im = self.imagery
            tex = {"path": os.path.join(self.out_dir, texture), "px": px, "mask": None,
                   "chain": [s_.name for s_ in im.chain], "tone": self.tone, "leaf_on": im.leaf_on,
                   "season_mode": im.season_mode, "snow": snow}
            args = (blockworker.far_global_tile, tile.z, tile.x, tile.y,
                    farfield.global_dem_zoom(tile.z, self.layout.cells),
                    farfield.global_dem_zoom(tile.z + 1, self.layout.cells), self.layout, tex)
            got = self.far_pool.submit(*args).result()[1]
            if got is None and upgrade and not self.worker_retex():
                # (its photos not on disk yet: fetched here, rendered there, as its first build: _make_tile)
                frame_q, x0q, y0q, size_q = self.tile_where(anchor, tile)
                if im.fetch_needed(frame_q, *imagerymod.gutter_square(x0q, y0q, size_q, px), px, gutter=True):
                    got = self.far_pool.submit(*args).result()[1]
            if got is not None:
                return replace(prev, texture=texture, tex_bytes=got[0], tex_seconds=time.perf_counter() - t0,
                               cm_pending=frozenset(), stale=False, rev=prev.rev + 1, tex_px=px, coarse=False,
                               tex_faults=getattr(got, "revisit_faults", None))     # (the worker's record)
        if self.worker_retex() and self.far_pool is not None and self.imagery is not None and \
                type(tile) is farfield.Tile and tile.level > 0:
            # the 3D map: the sharper texture (its photos in now) from the raw photos in a far-tile process, many at
            # once, not the finished pyramid in this one interpreter (2026-11-07: a landed city's ground stayed blurry
            # for half a minute, two re-renders at a time here; its corrections changed nothing there anyway)
            ck = self.far_ck(anchor.id, tile.key)
            texture = self.texture_name(*ck, prev.rev + 1)
            im = self.imagery
            tex = {"path": os.path.join(self.out_dir, texture), "px": px,
                   "mask": (os.path.join(self.out_dir, surfacemod.road_mask_name(texture)),
                            self.road_mask_px(tile.level)) if self.road_masks else None,
                   "chain": [s_.name for s_ in im.chain], "tone": self.tone, "leaf_on": im.leaf_on,
                   "season_mode": im.season_mode, "pads": pads, **self.gen_far_tex(),
                   "snow": snow}
            lvl = tile.level
            got = self.far_pool.submit(blockworker.far_tile, anchor.id, anchor.lat, anchor.lon, tile,
                                       anchor.zooms[lvl], None, anchor.zooms[lvl - 1], self.near_visual in BLOCK_DRAWN,
                                       self.layout, tex).result()[1]
            if got is not None:
                return replace(prev, texture=texture, tex_bytes=got[0], tex_seconds=time.perf_counter() - t0,
                               cm_pending=frozenset(), stale=False, rev=prev.rev + 1, tex_px=px, coarse=False,
                               tex_faults=None)     # (no record carried back: none, not prev's)
        with revisitmod.scope() as f0:      # (this render's faults: kept only when whole, rule K)
            try:
                rgb, used = self.render_tile(anchor, tile, px, pending)
            except imagerymod.ImageryError as e:
                log.debug("tile %s of anchor %d: texture not rendered again (%s)", tile.key, anchor.id, e)
                return replace(prev, retex_repeat=prev.retex_repeat + 1)
            ck = self.far_ck(anchor.id, tile.key)
            texture = self.texture_name(*ck, prev.rev + 1)
            revisitmod.taken(prev.grid_faults)      # (the grid's record: the rock and snow drawn from it)
            masks = []
            tex_bytes = self.finish_tile_texture(anchor, tile, px, rgb, prev.grid, texture, snow, pads=pads,
                                                 masks=masks)
        self.keep_texture(self.tex_key(anchor, tile, px, snow, pads=pads), texture, tex_bytes, used, pending, f0,
                          mask=masks[0] if masks else None)
        sources = prev.credits
        if self.credits is not None:        # the new texture's sources (the corrected one names S2 too)
            frame, x0, y0, s = self.tile_where(anchor, tile)
            zoom = (farfield.global_dem_zoom(tile.z, self.layout.cells) if isinstance(tile, farfield.GTile)
                    else anchor.zooms[max(tile.level, 0)])
            sources = creditsmod.tile_sources(frame, (x0, y0, x0 + s, y0 + s), self.dem, zoom, used) \
                | snowcovermod.credit_ids(snow)
        return replace(prev, texture=texture, tex_bytes=tex_bytes, tex_seconds=time.perf_counter() - t0,
                       cm_pending=frozenset(pending), stale=False, rev=prev.rev + 1, credits=sources, tex_px=px,
                       coarse=False, tex_faults=revisitmod.record(f0))

    def start_world_warm(self, anchor):
        """The rough earth (the user, 2026-11-07: "keep a very rough version of earth that we can easaly load at all times
        ready in storage"): once per server, the first time the 3D map's camera is high (Conn.update_far), every
        WORLD_WARM_Z global far tile (L10 for the usual anchor zoom: ~260 km, a 128 px photo) built into the revisit
        cache, nearest the view first, WORLD_WARM_CONC at a time and only while no far tile of a view waits (a tile
        already in the cache is skipped: from then on a far-out view loads from disk)."""
        if getattr(self, "_world_warm", None) is not None or not revisitmod.ON:
            return
        self._world_warm = asyncio.get_running_loop().create_task(self._warm_world(anchor))

    async def _warm_world(self, anchor):
        z = WORLD_WARM_Z
        n = 1 << z
        lat0, lon0 = float(anchor.lat), float(anchor.lon)
        cands = []
        for y in range(n):
            la, _ = farfield.global_frame_ll(z, 0, y)
            if abs(la) > farfield.GLOBAL_MAX_LAT:
                continue
            for x in range(n):
                la, lo = farfield.global_frame_ll(z, x, y)
                d = math.hypot((la - lat0), (((lo - lon0 + 180.0) % 360.0) - 180.0) * dmath.cos(math.radians(lat0)))
                cands.append((d, x, y))
        cands.sort()
        level = farfield.GLOBAL_MIN_LEVEL + int(anchor.zf) - z
        px = self.tex_size(level)
        done = skipped = 0
        t0 = time.monotonic()
        sem = asyncio.Semaphore(WORLD_WARM_CONC)

        async def one(x, y):
            nonlocal done, skipped
            async with sem:
                while len(self.tile_inflight) > WORLD_WARM_CONC:      # (a view's tiles first)
                    await asyncio.sleep(0.5)
                q = tuple(float(v) for v in geotilesmod.quad(anchor.frame, x, y, z).ravel())
                edge = sum(math.hypot(q[(2 * k + 2) % 8] - q[2 * k], q[(2 * k + 3) % 8] - q[2 * k + 1])
                           for k in range(4)) / 4
                t = farfield.GTile(z, x, y, level, q, float(edge))
                if revisitmod.has(self.cache_dir, "fartex", self.tex_key(anchor, t, px, self.far_snow(anchor, t, px))):
                    skipped += 1
                    return
                try:
                    await self.tile(anchor, t)
                    done += 1
                except Exception as e:          # (offline, a source down: the next start tries again)
                    log.debug("world warm %s/%s/%s: %s", z, x, y, e)
                if (done + skipped) % 500 == 0:
                    log.info("world warm: %d built, %d cached, of %d (%.0f s)", done, skipped, len(cands),
                             time.monotonic() - t0)

        await asyncio.gather(*(one(x, y) for _, x, y in cands))
        log.info("world warm: done, %d built, %d already cached, in %.0f s", done, skipped, time.monotonic() - t0)

    def tile(self, anchor, tile, shield=True):
        """asyncio future for the tile's TileInfo; generated at most once per (anchorId, key) (a global tile's: once
        for every anchor, far_ck). shield False: the build's own future (a build started ahead, nobody waits on it:
        Connection.prebuild_coarse)."""
        ck = self.far_ck(anchor.id, tile.key)
        loop = self.loop = asyncio.get_running_loop()
        if not self.far_live(ck):
            # its anchor was pruned (farowner O5: no writer for it; prune has queued its files' deletes untagged)
            f = loop.create_future()
            f.set_exception(farowner.AnchorGone(f"far tile {tile.key} of anchor {anchor.id}: the anchor is gone"))
            return f
        holder = self.far_owner.get(ck)
        if holder is not None and holder.kind == "renew":
            fut = holder.fut
            return asyncio.shield(fut) if shield else fut
        prev = None
        if ck in self.tiles:
            self.tiles.move_to_end(ck)
            if not self.tiles[ck].stale:
                f = loop.create_future()
                f.set_result(self.tiles[ck])
                return f
            prev = self.tiles[ck]           # --colormatch: its texture is rendered again
        if holder is not None and holder.kind != "restore":
            fut = holder.fut                # (its one writer: joined)
            if firstgroundmod.ON and tile.key in self.cover_jobs:
                # (a cover's queued tile: this anchor's prebuild's now, or a selection waits for it: cover_waited)
                self.cover_jobs[tile.key] = anchor.id if anchor.id in self.anchors_preparing else None
        elif holder is not None or ck in self.far_deleting:
            # a restore writes the slot, or a delete of its old files runs: asked again once that is done (the
            # restored record then serves it, else a build starts), never a second writer meanwhile (farowner O3)
            fut = farowner.after(self, ck, lambda: self.tile(anchor, tile, shield=False))
        else:
            cover = firstgroundmod.ON and prev is None and isinstance(tile, farfield.GTile) and \
                tile.key in self.coarse_keys
            if cover:
                # (queued as the cover's: built as it, whatever the ramp does meanwhile; cover_jobs)
                self.cover_jobs[tile.key] = anchor.id if anchor.id in self.anchors_preparing else None
            try:
                lease = farowner.start(self, ck, "build", loop, self.tile_pool, self.make_tile, anchor, tile, prev)
            except Exception as e:
                if cover:
                    self.cover_jobs.pop(tile.key, None)
                # refused (a shut tile pool, no thread to start): fn never runs, ck stays free. A failed future, not a
                # raise: native FarState.pump calls this with `?`, so the raise ended the game's far stream
                # (Connection.stream); a failed tile is marked failed (asked again after a regroup or rebase)
                # (retrieved at once: the native coarse prebuild drops the futures it builds ahead, and each logged
                # "Future exception was never retrieved"; collect and awaiters still read the error; Codex r259c nit)
                f = loop.create_future()
                f.set_exception(e)
                f.exception()
                self.tile_refused = getattr(self, "tile_refused", 0) + 1
                if self.tile_refused <= 3:
                    log.warning("far tile build not started: %r", e)
                return f
            fut = lease.fut
            if cover:       # (before _tile_done: a build that one starts anew is listed after this)
                fut.add_done_callback(lambda _f, k=tile.key: self.cover_jobs.pop(k, None))
            fut.add_done_callback(lambda f: self._tile_done(ck, f, lease))
        if not shield:
            return fut
        # A connection may stop waiting at a rebase or disconnect. Cancelling the
        # executor Future does not stop a running thread: it can still write its
        # pooled shape. Keep that producer tracked until its writes have finished,
        # so reclaim_names cannot give its slot to another tile in the meantime.
        return asyncio.shield(fut)

    def in_use(self):
        """(anchorId, key) of every tile a connection shows or holds, or let go of less than
        prune_delay ago: after a far_swap / far_remove the mod still shows the tile until the
        swap has run (its adds load within the governor budget, then a 0.5 s crossover) and
        deletes it time-sliced, and a shape file must not vanish under a live TSStatic."""
        out = self.matslots.held_owners() | set(self.far_owner)     # (a slot's writer: never evicted under it)
        now = time.monotonic()
        for c in self.connections:
            # (shown, sent, retired, in flight and desired: built for the active anchor but not sent yet, evicting
            # these deleted the files of tiles about to be sent (in-game 2026-10-10, after a 200 mph run had left
            # thousands of held previous-anchor tiles in the cache: 150 tiles failed with "No Mesh")
            out |= c.far.in_use(c.active, now, self.retired_keep)
        held = self.held_anchors()
        if held:
            out |= {ck for ck in self.tiles if ck[0] in held}
        return out

    def names_in_use(self):
        """(anchorId, key) of the tiles a connection is about to send or build (desired, sent, in flight): they
        keep their names. Whether a game still draws a name is slot_held()."""
        out = set()
        for c in self.connections:
            out |= c.far.names_in_use(c.active)
        return out

    def slot_held(self, n):
        """Does some game still hold pooled slot n (a far_tile with it not reported gone)?"""
        return streamleases.slot_held(self, n)

    def attach_stream(self, conn, msg):
        """Reconcile a game's complete resource snapshot before sending it new pooled files."""
        return streamleases.attach_stream(self, conn, msg, log)

    def slots_let_go(self, slots):
        """Event loop: these slots were reported gone or excluded by a complete reconnect snapshot."""
        streamleases.slots_let_go(self, slots)

    def held_anchors(self):
        """Previous anchors whose tile objects some mod still has (pose.held): their files stay."""
        return streamleases.held_anchors(self, GLOBAL_AID)

    def note_lod_err(self, ck, info):
        """Keep a built far tile's normal error for the screen-space LOD (lod_errs / glod_errs)."""
        e = getattr(info, "err_n", None)
        if e is None:
            e = info.err
        if e is None:
            return
        g = farfield.parse_global(ck[1])
        if g is not None:
            d, k = self.glod_errs, g
        else:
            t = getattr(info, "tile", None)
            node = t.node if t is not None else farfield.tile_of(ck[1]).node if not farfield.is_piece_key(ck[1]) \
                else None
            if node is None:
                return
            d, k = self.lod_errs, (ck[0], node)
        d.pop(k, None)
        d[k] = float(e)
        self.lod_errs_gen = getattr(self, "lod_errs_gen", 0) + 1     # (Connection._far_unchanged)
        if len(d) > LOD_ERRS_MAX:
            for old in list(itertools.islice(d, len(d) - LOD_ERRS_MAX * 3 // 4)):
                del d[old]

    def _tile_done(self, ck, fut, lease):
        """Event loop: a write of slot ck under lease done (fut: its TileInfo). Released first, and only a lease that
        still holds the slot publishes (farowner O2): a finished writer whose lease went changes nothing."""
        held = farowner.release(self, lease)
        cur = self.far_owner.get(ck)
        if lease.kind == "retex" and (cur is None or cur.kind != "retex"):
            # (its size need, read by that render only (_retex_pump); a newer re-render's own need is kept for it, any
            # other holder's slot drops it: a later Server.tile retexture must not render at a stale viewer's size)
            self.__dict__.get("retex_want", {}).pop(ck, None)
        if not held:
            if not fut.cancelled():
                fut.exception()             # (retrieved: no "never retrieved" warning)
            return
        gen0 = lease.snow_gen
        moved = gen0 != getattr(self, "snow_gen", 0)
        if fut.cancelled() or fut.exception() is not None:
            prev = self.tiles.get(ck)
            if lease.kind == "retex" and prev is not None:
                # (a re-render that raised or was cancelled is an attempt: the RETEX_REPEAT cap counts it, or a periodic
                # size check marking the lease asked again forever, Codex r259h S4; an event still starts it over)
                prev.retex_repeat += 1
            if moved and prev is not None and prev.stale:   # (its last texture, marked stale meanwhile: queued now)
                self.retex_request(ck)
            self._far_redo(lease)
            return
        before = self.tiles.get(ck)
        info = self.tiles[ck] = fut.result()
        if before is not None and before is not info:
            # (the replaced record's waits: the new one's regions are subscribed below as they stand now; a record
            # replaced by a re-render stayed in cm_waiting for a region whose report may never come, Codex r259p S3)
            self._cm_unwait(ck, before.cm_pending)
        self.__dict__.get("renew_refused", {}).pop(ck, None)   # (a published write ends a run of refused restamps)
        self.note_lod_err(ck, info)
        recovered = False                   # (a degraded tile's new texture: its stale re-render count starts over)
        if before is not None and info.texture != before.texture:
            recovered = ck in self.degraded
            self._send_retex(ck, info)      # a re-rendered texture: the mods showing the tile switch to it
            self.degraded.discard(ck)
            self.degraded_fails.pop(ck, None)
            self.degraded_retry.pop(ck, None)
            info.retex_repeat = 0
        elif before is not None and info.texture == before.texture and ck in self.degraded:
            fails = self.degraded_fails.get(ck, 0) + 1
            self.degraded_fails[ck] = fails
            backoff = min(300.0, 15.0 * (2 ** min(fails - 1, 5)))
            self.degraded_retry[ck] = time.monotonic() + backoff
        # Regions it was rendered without, before the repeat count (which reads info.stale). Only a region's ready
        # REPORT is a new input (_cm_ready): one numbered above this attempt's admission came while it rendered, an
        # event, settled after the count so its reset is final (counted after the settle, the new record went back to
        # the cap and never rendered, Codex r259h S3). A ready status with no such report is no input: a status that
        # cannot be trusted (a render that keeps reporting the region pending looped forever when each settle restarted
        # the count) or its report still queued behind this callback: the record is stale under the cap and the slot
        # keeps waiting for the report (cm_waiting), which then settles it as the event.
        events, seen, since = [], self.__dict__.get("cm_ready_seq", {}), getattr(lease, "cm_seq", 0)
        marked = False
        for rk in sorted(info.cm_pending, key=str):
            st = self._region_status(rk)
            if st is not None and seen.get(rk, 0) > since:
                events.append((rk, st))     # reported ready while it rendered
                continue
            if st:
                info.stale = marked = True
            if st is None or st:
                self.cm_waiting.setdefault(rk, set()).add(ck)
            else:                           # (ready, changes nothing: nothing to wait for)
                info.cm_pending = info.cm_pending - {rk}
        if before is not None and info is not before:     # a re-render: stale at once again, or not
            info.retex_repeat = (0 if recovered else before.retex_repeat) + 1 if info.stale else 0
        if marked and ck not in self.degraded:
            # (asked under the cap: _retex_pick drops it at RETEX_REPEAT; a degraded slot has no cap, its retries go by
            # retex_degraded's backoff: a failed render's copy still lists the region, asked here it looped)
            self.retex_request(ck, pump=False)
        for rk, st in events:
            self._cm_settle(ck, rk, st, pump=False)
        if moved and info.material is not None and info.texture is not None and \
                Server._snow_since(self, gen0, ck, info):
            # (submitted before a snow change that changes its look, a first build or a restore too: it may have read
            # the old state; stale before the far stream sends it, which then asks for its re-render: farstate.rs. One
            # stale for a region's correction too: at the RETEX_REPEAT cap _retex_pick dropped it and the old snow
            # stayed. The count starts over once a change: the next render is admitted under the new generation)
            info.stale, info.retex_repeat = True, 0
            self.retex_request(ck, pump=False)
        self._far_redo(lease, pump=False)
        if info.stale:
            self._retex_pump()
        if self.matslots.short():
            self.reclaim_names()
        if len(self.tiles) > self.tile_cache and len(self.tiles) >= getattr(self, "_evict_next", 0):
            # (down to TILE_EVICT_SLACK under the cap, the next pass that many tiles later: a pass is O(tiles) (in_use,
            # the scan), and once the cache was full every finished tile made one on the event loop)
            used = self.in_use()
            target = int(self.tile_cache * (1.0 - TILE_EVICT_SLACK))
            for old in [k for k in self.tiles if k not in used][:max(0, len(self.tiles) - target)]:
                self._evict_tile(old)
            self._evict_next = len(self.tiles) + max(1, int(self.tile_cache * TILE_EVICT_SLACK))

    def reclaim_names(self):
        """Event loop: the pooled names (and shape files) of tiles about to be neither sent nor built back to the
        pool (matslots; one a game still holds waits for its report): names left by builds that never finished
        first, then idle cached tiles, least recently used first."""
        n = self.matslots.reclaim_server(self)
        log.debug("material names: %d reclaimed, %s", n, self.matslots.stats())

    def pool_shapes(self, conn, files):
        """Event loop: the road / building tile's shape files ({what: file name in the session folder}) as pooled ones
        (matslots.py; the far tiles' slots): each a hard link at a slot path, held by conn until the mod reports it
        gone (pose.slotsGone). Returns {what: [vfs path, serial]} for the message's `slots` (files that do not exist
        are left out; a slot that cannot be placed too: the mod then loads the tile's own file)."""
        lease = getattr(conn, "lease", None)
        if getattr(conn, "closing", False) or (lease is not None and lease.connection is not conn):
            return {}
        fast.require(557, "prepare_shape_files")
        return staging.prepare_shape_files(self, files).claim(conn, files)

    def _write_reslot(self, ck, info):
        return matslotsmod.write_renewal(self, ck, info, cdae.PACKED)

    def reslot(self, ck, info):
        """A cached tile's shape restamped with a new name now (on the loop); a slot with a writer is left to it."""
        if ck in self.far_owner or ck in self.far_deleting:
            return info
        return matslotsmod.reslot_sync(self, ck, info)

    def renew_slot(self, ck, info, anchor, tile):
        """One producer holds the slot through I/O and publication, even across a disconnect."""
        fast.require_far_lease("far tile renewal")
        wait = self.__dict__.get("renew_waits", {}).get(ck)
        if wait is not None and not wait.done():
            # (the slot's restamp was refused and its ONE backoff is running: every streamer waits for it, none admits
            # a new renewal that would be refused and counted on its own, Codex r259h S1)
            return asyncio.shield(wait)
        return matslotsmod.start_renewal(self, ck, info, anchor, tile)

    def far_live(self, ck):
        """May slot ck get a writer (farowner O5)? A local slot while its anchor is kept; a global one always (it is
        shared by every anchor and prune never deletes its files)."""
        return ck[0] == GLOBAL_AID or ck[0] in self.anchors

    def _far_redo(self, lease, pump=True):
        """After lease's release (farowner O6): a re-render asked while it held the slot (it may have read the input
        that changed before the change) asked again for the slot's record now."""
        if not lease.dirty:
            return
        event, lease.dirty, lease.event = lease.event, False, False
        info = self.tiles.get(lease.ck)
        if info is None or info.material is None:
            return              # (nothing published: the next writer reads the changed input)
        info.stale = True
        if event:
            # (a new input, not a loop: the RETEX_REPEAT count starts over; a repeated observation (the periodic size
            # check) is no input, or its count restarted at every release and the cap never held: Codex r259c S3)
            info.retex_repeat = 0
        self.retex_request(lease.ck, pump)

    def _far_dispatch(self, loop, fn, *args):
        """(native rebuild_renewal) fn(*args) on the tile pool through farowner.dispatch: run exactly once, or refused
        (a raise) and never run."""
        return farowner.dispatch(loop, self.tile_pool, fn, *args)

    def _far_admit(self, ck, kind):
        """(native start_renewal) farowner.admit."""
        return farowner.admit(self, ck, kind)

    def _far_bind(self, lease, fut):
        farowner.bind(self, lease, fut)

    def _far_release(self, lease):
        """(native restore_publish / restore_finished) farowner.release: True when lease held its slot."""
        return farowner.release(self, lease)

    def _far_join(self, ck, anchor, tile):
        """(native start_renewal, slot not free) the holder's future, or Server.tile's answer (a restore or a delete
        under way: it waits for it)."""
        fut = farowner.join(self, ck)
        return asyncio.shield(fut) if fut is not None else self.tile(anchor, tile)

    @staticmethod
    def _restamped(live, snap, renewed):
        """The renewal's record to publish: live (the slot's record as it is now) with the fields the restamp wrote
        (renewed's that are not snap's, the copy it was given: material and shape). A restamped record carries every
        field the old record has at publication (Codex r259u S3: the worker's older copy republished a region wait the
        loop had settled meanwhile, its waiter gone)."""
        wrote = {f.name: getattr(renewed, f.name) for f in fields(renewed)
                 if getattr(renewed, f.name) is not getattr(snap, f.name)}
        return replace(live, **wrote)

    async def _renew_slot(self, loop, lease, info, anchor, tile):
        """The renewal under lease (start_renewal admitted it): restamp, or rebuild as a new attempt of the same lease.
        It publishes only while it holds the slot and releases only its own lease (a re-render its rebuild's record
        queued keeps its own: farowner O2); a running write keeps the lease until it is done, even if this task is
        cancelled."""
        ck = lease.ck
        # The worker restamps a frozen copy (snap), never the live record: the loop changes info meanwhile (a region's
        # report settles cm_pending and drops its waiter, a stale mark, the repeat count), and the restamp's result
        # is merged onto info as it is at publication (_restamped; Codex r259u S3).
        snap = replace(info)
        try:
            work = farowner.dispatch(loop, self.tile_pool, self._write_reslot, ck, snap)
        except Exception as exc:        # (refused: it never runs, the lease goes)
            farowner.release(self, lease)
            return await self._renew_refused(ck, exc)
        except BaseException:
            farowner.release(self, lease)
            raise
        self.__dict__.get("renew_refused", {}).pop(ck, None)
        try:
            try:
                renewed = await asyncio.shield(work)
            except (OSError, ValueError) as exc:
                log.warning("tile %s of anchor %d: material name not renewed (%s)", ck[1], ck[0], exc)
                attempt = farowner.regen(self, lease)
                work = matslotsmod.rebuild_renewal(self, ck, anchor, tile, loop)
                work.add_done_callback(lambda f: self._tile_done(ck, f, lease) if lease.attempt == attempt else None)
                return await asyncio.shield(work)
            if not farowner.holds(self, lease):
                return self.tiles.get(ck, self._restamped(info, snap, renewed))     # (unpublished: the same merge)
            # (marked stale during the restamp (a region's correction, best photos, snow) after the worker's copy:
            # kept, as every other field the loop changed meanwhile)
            out = matslotsmod.finish_renewal(self, ck, info, self._restamped(info, snap, renewed))
            if out.stale:
                # a stale record's re-render request made before or while the renewal held the slot was passed over
                # (_retex_pick: busy): asked again once the lease is released (farowner O6, _far_redo below)
                lease.dirty = True
            return out
        finally:
            if work.done():
                if farowner.release(self, lease):
                    self._far_redo(lease)
            else:
                work.add_done_callback(lambda f: (f.cancelled() or f.exception(),
                                                  farowner.release(self, lease) and self._far_redo(lease)))

    async def _renew_refused(self, ck, exc):
        """A restamp refused (Codex r259c S1): the renewal's future failed with the record cached, so collect logged
        "the cached record sent" and renewed again at once, forever. Now it waits RENEW_REFUSED_S doubling and resolves
        (collect sees the name still not owned and renews again); the RENEW_REFUSED_MAX-th refusal in a row drops the
        record (as native rebuild_renewal does) and fails: collect's ONE error, the key failed (asked again after a
        regroup or rebase)."""
        counts = self.__dict__.setdefault("renew_refused", {})
        n = counts.get(ck, 0) + 1
        if n < RENEW_REFUSED_MAX:
            counts[ck] = n
            wait = RENEW_REFUSED_S * 2 ** (n - 1)
            if n == 1:
                log.warning("far tile %s of anchor %d: material name renewal not started (%r), again in %.1f s",
                            ck[1], ck[0], exc, wait)
            # ONE backoff per slot (Codex r259h S1): renew_slot hands every streamer this future while it is pending
            # (a sleep per task let each streamer's renewal admit a new task and count its own refusal), resolved by
            # one timer to the record cached then (collect renews again if its name is still not owned)
            loop = asyncio.get_running_loop()
            waits = self.__dict__.setdefault("renew_waits", {})
            w = waits[ck] = loop.create_future()

            def resolve():
                if waits.get(ck) is w:
                    del waits[ck]
                if not w.done():
                    w.set_result(self.tiles.get(ck))
            loop.call_later(wait, resolve)
            return await asyncio.shield(w)
        counts.pop(ck, None)
        rec = self.tiles.get(ck)
        if rec is not None and not farowner.busy(self, ck) and \
                (rec.material is None or not self.matslots.owns(ck, rec.material)):
            self._drop_record(ck)
        raise RuntimeError(f"far tile renewal refused {n} times ({exc!r}): its record dropped, built again when asked")

    def _drop_record(self, ck):
        """A slot's record dropped as an eviction does (its texture revision counted, files queued for the paced delete,
        degraded bookkeeping cleared); with no record cached only its pooled name goes. (the renewal's terminal refusal
        and native rebuild_renewal: a bare tiles.pop let a later build reuse a texture name the game cached, Codex r259h
        S2)"""
        if ck in self.tiles:
            self._evict_tile(ck)
        else:
            self.matslots.release(ck)

    def _evict_tile(self, ck):
        info = self.tiles.pop(ck)
        self.__dict__.get("renew_refused", {}).pop(ck, None)   # (its refusal run: of a record that is gone)
        self.degraded.discard(ck)
        self.degraded_fails.pop(ck, None)
        self.degraded_retry.pop(ck, None)
        self.matslots.release(ck)
        self._cm_unwait(ck, info.cm_pending)    # (gone: nothing waits for its regions; Codex r259p S3)
        # A later build never reuses its texture's name, whatever the record: the game may have cached that path, and
        # the next build can write other bytes there (a re-render, a region finished meanwhile, restore choosing
        # another size from the cache, a renewal rebuild at another size: Codex r259p S2, the revision-zero case).
        # (anchor-scoped names: prune drops the anchor's tex_rev entries with it)
        # Never backwards (Codex r259u S2): a palette-only record (material None) keeps rev 0, so rev + 1 alone moved
        # a slot whose textured r1 was evicted (next 2) back to 1, and its next textured build reused r1's path. (the
        # ONLY writer of tex_rev; readers: _make_tile's names, prune deletes the anchor's entries whole)
        self.tex_rev[ck] = max(self.tex_rev.get(ck, 0), info.rev + 1)
        # through the rate-limited queue: the mod loaded most of these files once (P9)
        files = self.tile_files(self.tile_name(*ck), info.texture if info.rev else None, info.rev)
        if info.shape is not None and not info.shape.startswith("slot_"):   # pooled files stay (re-used)
            files.append(os.path.join(self.out_dir, info.shape))
        self.queue_delete((p for p in files if os.path.exists(p)), ck)

    def _cm_unwait(self, ck, pending):
        """Slot ck no longer waits for the regions `pending` (its record replaced or evicted): cm_waiting[rk] holds ck
        only while the slot's cached record lists rk pending (Codex r259p S3)."""
        for rk in pending:
            waiting = self.cm_waiting.get(rk)
            if waiting is not None:
                waiting.discard(ck)
                if not waiting:
                    del self.cm_waiting[rk]

    def _cm_listener(self, rk, changed):
        """ColorMatch worker thread: a region's correction is ready."""
        loop = self.loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._cm_ready, rk, changed)

    def _ds_listener(self, rk, changed):
        """Deshadow worker thread: a region's relight values are ready (changed: it relights)."""
        self._cm_listener((imagerymod.DS_PENDING,) + tuple(rk), changed)

    def imagery_hosts(self):
        """Host names of the satellite imagery failover chain."""
        if self.imagery is None:
            return ()
        if self.net is not None:
            hosts = self.net.chain_hosts("imagery")
            if hosts:
                return hosts
        return tuple(dict.fromkeys(netfetch.host_of(s.url) if "/" in s.url else s.url
                                   for s in self.imagery.chain))

    def imagery_down(self):
        """Is every host in the satellite imagery chain currently unreachable? A host whose breaker is due a probe
        counts as reachable: only a request closes an open breaker, so waiting for it to close stalled the recovery
        of degraded tiles for ever after a full outage (Codex review of PR #1260)."""
        if self.net is None or getattr(self.net, "offline_flag", False):
            return True
        hosts = self.imagery_hosts()
        may = getattr(self.net, "may_try", None) or self.net.available
        return bool(hosts) and all(not may(h) for h in hosts)

    def _on_circuit_closed(self, host_name):
        """Netfetch callback: an imagery circuit breaker closed after a host became available again."""
        if host_name in self.imagery_hosts():
            loop = self.loop
            if loop is not None and not loop.is_closed():
                loop.call_soon_threadsafe(self.retex_degraded, True)

    def retex_degraded(self, reset_backoff=False):
        """(event loop) Enqueue live retexture for tiles built without imagery due to network trouble."""
        if not self.degraded or self.imagery is None or self.imagery_down():
            return
        now = time.monotonic()
        if reset_backoff:
            self.degraded_retry.clear()
            self.degraded_fails.clear()
        for ck in list(self.degraded):
            if not reset_backoff and now < self.degraded_retry.get(ck, 0.0):
                continue
            info = self.tiles.get(ck)
            if info is not None and info.material is not None:
                info.stale = True
                if reset_backoff:
                    info.retex_repeat = 0
                self.retex_request(ck, pump=False, event=reset_backoff)
        self._retex_pump()

    def _region_status(self, rk):
        """None (not ready), False (ready, changes nothing) or True of a pending region: a colour-match
        (rx, ry) or a de-shadow (DS_PENDING, rx, ry) one (event loop: memory and stat calls only)."""
        if len(rk) == 3 and rk[0] == imagerymod.DS_PENDING:
            return None if self.deshadow is None else self.deshadow.status(tuple(rk[1:]))
        if len(rk) == 2 and rk[0] == imagerymod.IMG_PENDING:      # (a quick texture's photos: Imagery.fetch_later)
            return None if self.imagery is None else self.imagery.img_status(rk)
        return None if self.colormatch is None else self.colormatch.status(rk)

    def _cm_ready(self, rk, changed):
        """The far tiles whose textures were rendered without the region's correction (colour match or
        de-shadow): if it changes them they are stale. tile() renders the texture again (only the
        texture, under the next revision's name) whenever the tile is sent again, and a tile some mod
        shows (or holds, sent) is re-rendered live and swapped with far_retex (_retex_pump).
        The report is numbered (cm_ready_seq): a render admitted before it settles the region as an event too
        (_tile_done), a ready status without a report does not restart the RETEX_REPEAT count."""
        seqs = self.__dict__.setdefault("cm_ready_seq", {})
        if len(seqs) >= self.__dict__.get("_cm_ready_cap", CM_READY_KEEP):
            # A report is kept only while a lease admitted before it can still finish (_tile_done reads it as
            # seen[rk] > lease.cm_seq, the lease still held; leases go inside _tile_done, synchronously): amortised,
            # the cap doubles over what stays (every fetch_later batch is a region of its own, Codex r259p S3).
            floor = min((getattr(lease, "cm_seq", 0) for lease in getattr(self, "far_owner", {}).values()),
                        default=getattr(self, "cm_seq", 0))
            for k in [k for k, n in seqs.items() if n <= floor]:
                del seqs[k]
            self._cm_ready_cap = max(CM_READY_KEEP, 2 * len(seqs) + 1)
        self.cm_seq = getattr(self, "cm_seq", 0) + 1
        seqs[rk] = self.cm_seq
        for ck in sorted(self.cm_waiting.pop(rk, ())):
            self._cm_settle(ck, rk, changed, pump=False)
        self._retex_pump()                  # once all are queued: the nearest goes first

    def _cm_settle(self, ck, rk, changed, pump=True):
        info = self.tiles.get(ck)
        if info is None or rk not in info.cm_pending:
            return
        info.cm_pending = info.cm_pending - {rk}
        if changed:
            info.stale = True
            self.retex_request(ck, pump, event=True)

    # --- live retexture (far_retex) ---------------------------------------------------------
    def _retex_viewers(self, ck):
        """The connections that show the tile, or hold it (sent, not swapped in yet), under their
        active anchor (a previous anchor's tiles are on their way out)."""
        aid, key = ck
        return [c for c in self.connections if c.active is not None and self.far_ck(c.active, key) == ck
                and (c.far.is_shown(ck) or c.far.is_sent(key))]

    def far_lazy_done(self, ck):
        """(event loop) A far tile's best photos are in (Connection.far_lazy_tick): rendered again with them. A new input
        (event): recorded with no cached record too (on the writer's lease) and asked again for a record stale already
        (Codex r259b #3: the early return without a record and the stale dedupe dropped it)."""
        if self.far_stale(ck, None, event=True):
            self.far_lazy_stats = getattr(self, "far_lazy_stats", 0) + 1

    def far_stale(self, ck, info=None, pump=True, event=False):
        """(event loop) An input of far slot ck's look changed; True when its cached record was fresh (now stale).
        A writer holding ck has its lease marked (farowner O6) even when no record is cached (a renewal's rebuild popped
        it, a first build has none yet): its release marks the record it publishes and asks again (_far_redo).
        A cached record (info: it, or None to look it up) is marked stale and its re-render asked; one stale already is
        asked again when a writer holds the slot (it may have read the old input), and for an event (a new input that
        happens once: best photos in) always, its RETEX_REPEAT count started over (that cap stops re-renders that come
        back stale at once, not new inputs; retex_todo is a set: asking twice is one re-render). The periodic checks (the
        view-size upgrade, the PVS reveal) are not events: they re-ask a stale record only while a writer holds it, or
        each check would restart the count and defeat the cap."""
        lease = self.far_owner.get(ck)
        if lease is not None:
            lease.dirty = True
            if event:
                lease.event = True
        if info is None:
            info = self.tiles.get(ck)
        if info is None or info.material is None:
            return False
        fresh = not info.stale
        if fresh or event:
            info.stale = True
            if event:
                info.retex_repeat = 0
            self.retex_request(ck, pump)
        elif lease is not None:
            self.retex_request(ck, pump)
        return fresh

    def retex_request(self, ck, pump=True, event=False):
        """A stale tile to re-render live if some mod shows it (event loop). Asked while a writer holds the slot: that
        lease is marked (farowner O6), the record it publishes is asked again after it; for an event (a new input) its
        RETEX_REPEAT count starts over then too (_far_redo)."""
        lease = self.far_owner.get(ck)
        if lease is not None:
            lease.dirty = True
            if event:
                lease.event = True
        if event:
            # (the cached record's count too, idle or leased: an idle record at the cap whose region turned ready and
            # changed was dropped by _retex_pick, the reset only reached a lease, Codex r259h S3)
            info = self.tiles.get(ck)
            if info is not None:
                info.retex_repeat = 0
        if self.retex_rate <= 0 or self.imagery is None:
            return
        self.retex_todo.add(ck)
        if pump:
            self._retex_pump()

    def _retex_pick(self):
        """The stale tile to re-render next: shown (or held) by a connection, nearest its player
        first. Drops the ones nobody shows (re-rendered when sent again), already re-rendering, or
        past RETEX_REPEAT re-renders in a row that came back stale at once."""
        best, bd = None, math.inf
        for ck in list(self.retex_todo):
            info = self.tiles.get(ck)
            viewers = self._retex_viewers(ck) if info is not None and info.stale else []
            if not viewers or farowner.busy(self, ck) or (ck[0] not in self.anchors and ck[0] != GLOBAL_AID) \
                    or (ck not in self.degraded and info.retex_repeat >= RETEX_REPEAT):
                lease = self.far_owner.get(ck)
                if viewers and lease is not None and lease.kind in ("renew", "restore"):
                    lease.dirty = True      # (it writes no new texture: asked again after it, farowner O6)
                self.retex_todo.discard(ck)
                if info is not None and info.stale and not farowner.busy(self, ck):
                    self.retex_stats["dropped"] += 1
                continue
            if ck in self.degraded and self.imagery_down():
                continue
            t = info.tile if info.tile is not None else farfield.tile_of(ck[1])
            d = min(t.distance(*c.view_focus) for c in viewers)
            if best is None or (d, ck) < (bd, best):
                best, bd = ck, d
        return best

    def _retex_pump(self):
        """Start live re-renders within the rate and in-flight bounds (event loop; never waits)."""
        if self._retex_timer is not None or self.loop is None or self.loop.is_closed():
            return
        if any(getattr(c, "lod_ramp", 1.0) < 1.0 and (c.map_view or c.map_open) for c in self.connections):
            return          # (the 3D map's coarse steps: their tiles go at the next step; sharpened once at full detail)
        boost = MAP_RETEX_BOOST if self.map_on() else 1      # (the 3D map: re-renders in the far-tile processes)
        while self.retex_todo and self.retex_busy < self.retex_inflight * boost:
            # (the 3D map: only into far-tile slots no build of a tile not shown yet needs; Tucson 2026-11-07: eight
            # re-renders held the gate and the far field built 110 tiles a minute; Conn._stream pumps again)
            if boost > 1 and self.retex_busy >= self.retex_inflight and \
                    sum(c.far.busy() for c in self.connections) + \
                    self.retex_busy >= self.far_limit():
                return
            wait = self._retex_next - time.monotonic()
            if wait > 0:
                self._retex_timer = self.loop.call_later(wait, self._retex_wake)
                return
            ck = self._retex_pick()
            if ck is None:
                return
            self.retex_todo.discard(ck)
            self._retex_next = time.monotonic() + 1.0 / (self.retex_rate * boost)
            prev = self.tiles[ck]
            tile = prev.tile if prev.tile is not None else farfield.tile_of(ck[1])
            viewers = self._retex_viewers(ck)
            anchor = self.anchors.get(ck[0]) or self.anchors.get(viewers[0].active if viewers else None)
            if anchor is None:
                continue
            loop = self.loop
            # (rendered at the largest size any viewer's active anchor needs, not the first viewer's: _retexture reads
            # it, this lease's _tile_done pops it; Codex r259h S4)
            wants = self.__dict__.setdefault("retex_want", {})
            try:
                wants[ck] = max((self.tile_tex_px(self.anchors[c.active], tile) for c in viewers
                                 if c.active in self.anchors), default=0)
            except Exception as e:          # (a size bug must not end the pump's caller, a game's far stream)
                log.debug("tile %s: viewer texture sizes not read (%r)", ck[1], e)
                wants[ck] = 0
            try:
                lease = farowner.start(self, ck, "retex", loop, self.tile_pool, self.make_tile, anchor, tile, prev)
            except Exception as e:          # refused (a shut pool, no thread to start): fn never runs, ck stays free
                wants.pop(ck, None)
                # (the raise went to retex_request, the done callbacks and Connection._stream's pump: it ended that
                # game's far stream); asked again at the next pump, rate-bounded by _retex_next above
                # (and ONE wake armed, RETEX_REFUSED_S doubling: outside the map nothing pumped it again, Codex r259c S2)
                self.retex_todo.add(ck)
                self.retex_stats["refused"] = self.retex_stats.get("refused", 0) + 1
                if self.retex_stats["refused"] <= 3:
                    log.warning("live retexture not started: %r", e)
                n = self._retex_refused_n = getattr(self, "_retex_refused_n", 0) + 1
                self._retex_timer = loop.call_later(min(RETEX_REFUSED_MAX_S, RETEX_REFUSED_S * 2 ** min(n - 1, 16)),
                                                    self._retex_wake)
                return
            if lease is None:               # (_retex_pick passed over busy slots: not reached)
                wants.pop(ck, None)
                continue
            self._retex_refused_n = 0
            fut = lease.fut
            fut.add_done_callback(lambda f, ck=ck, lease=lease: self._tile_done(ck, f, lease))
            fut.add_done_callback(self._retex_done)
            self.retex_busy += 1
            self.retex_stats["started"] += 1

    def _retex_wake(self):
        self._retex_timer = None
        self._retex_pump()

    def _retex_done(self, fut):
        self.retex_busy -= 1
        if not fut.cancelled() and fut.exception() is not None:    # not the network (still stale): a bug, the disk
            self.retex_stats["failed"] = self.retex_stats.get("failed", 0) + 1
            if self.retex_stats["failed"] <= 3:
                log.warning("live retexture failed: %r", fut.exception())
        self._retex_pump()

    def _send_retex(self, ck, info):
        """far_retex to every connection showing (or holding) the tile: its new texture."""
        for c in self._retex_viewers(ck):
            aid = c.active if ck[0] == GLOBAL_AID else ck[0]
            message = {"type": "far_retex", "anchorId": aid, "key": ck[1],
                       "texture": f"{self.vfs_dir}/{info.texture}"}
            if info.mesh_rev:
                tile = info.tile
                replacement = dict(type="far_tile", anchorId=aid, key=ck[1], level=tile.level,
                                   shape=f"{self.vfs_dir}/{info.shape}", pos=list(info.pos), err=info.err,
                                   skirt=info.skirt, state="group", material=info.material,
                                   texture=message["texture"], detail=True, tex=info.tex_px)
                if info.sink is not None:
                    replacement["sink"] = info.sink
                if isinstance(tile, farfield.GTile):
                    replacement.update(frame=list(info.frame), pos=[0, 0, info.pos[2]], poly=list(tile.quad))
                elif isinstance(tile, farfield.Piece):
                    replacement["poly"] = list(tile.poly)
                if info.shape.startswith("slot_"):
                    replacement["slotSerial"] = serial = next(self.slot_serial)
                    c.slot_holds[matslotsmod.MatSlots.number(info.material)] = serial
                message["replacement"] = replacement
            if c.send(message) is not False:    # (refused: closing or over its buffer, not sent; Codex r259p nit)
                self.retex_stats["sent"] += 1
            c.credits.poke(c)               # the new texture's sources (the corrected one names S2 too)

    def schedule_prune(self, keep_from):
        """prune(keep_from) after prune_delay seconds (once per keep_from), then whenever no held anchor is older
        (_prune_pass)."""
        if keep_from in self._prune_scheduled or keep_from in self._prune_ready or \
                not any(a < keep_from for a in self._known_anchor_ids()):
            return
        self._prune_scheduled.add(keep_from)

        def due():
            self._prune_scheduled.discard(keep_from)
            self._prune_ready.add(keep_from)
            self._prune_pass()
        asyncio.get_running_loop().call_later(self.prune_delay, due)

    def _known_anchor_ids(self):
        """The anchors retirement must know of: s.anchors and every connection's prepare pins (a ground prepare pins its
        anchor at new_anchor and inserts it only after its terrain: a far_done of a newer anchor meanwhile saw nothing
        older and never came back for it, Codex r259h S5)."""
        ids = set(self.anchors)
        for c in list(self.connections):
            ids.update(getattr(c, "anchor_pins", ()))
        return ids

    def _prune_again(self, keep_from):
        """prune(keep_from) kept a busy anchor: asked again at the next recheck (one timer for every keep_from)."""
        self._prune_ready.add(keep_from)
        if self._prune_timer is None:
            self._prune_timer = asyncio.get_running_loop().call_later(self.prune_recheck, self._prune_pass)

    def _prune_pass(self):
        """The ready keep_from values that no held anchor blocks run as ONE prune (the largest: it forgets every anchor
        the smaller ones would); the blocked ones wait for one recheck timer. The mod may still show a previous anchor's
        tiles long after far_done (it applies far_removes only once every tile received before them is shown; a rebase
        reload can take minutes at speed): a file deleted under a live TSStatic gets reloaded."""
        if self._prune_timer is not None:
            self._prune_timer.cancel()
            self._prune_timer = None
        held = set(self.held_anchors())
        floor = min(held) if held else None
        runnable = [k for k in self._prune_ready if floor is None or k <= floor]
        if runnable:
            self._prune_ready.difference_update(runnable)
            self.prune(max(runnable))       # (a busy anchor: _prune_again adds it back)
        # (of two blocked values with no anchor and no held anchor between them, the larger one does all the smaller
        # one would, as soon as it may: the set stays as small as the distinct anchors behind the held ones)
        known = self._known_anchor_ids()
        points = sorted(known | held)
        keep = []
        for k in sorted(self._prune_ready):
            if not any(a < k for a in known):
                continue                    # (nothing older left to forget, nor being prepared)
            if keep and not any(keep[-1] <= a < k for a in points):
                keep.pop()
            keep.append(k)
        self._prune_ready = set(keep)
        if self._prune_ready and self._prune_timer is None:
            self._prune_timer = asyncio.get_running_loop().call_later(self.prune_recheck, self._prune_pass)

    def prune(self, keep_from):
        """Forget anchors older than keep_from and delete their files."""
        # (farowner O5: a lease, a dispatched delete or a waiting request of a local slot holds its anchor; global
        # slots' anchor id GLOBAL_AID is never an anchor's)
        busy = {k[0] for k in self.far_owner} | {k[0] for k in self.far_deleting} | {k[0] for k in self.far_waiters}
        busy.update(k[0] for k in self.hm_inflight)
        busy.update(k[0] for k in self.prov_info)
        busy.update(aid for aid, anchor in self.anchors.items() if getattr(anchor, "swap_gate", None) is not None)
        # every connection's active anchor and the ones its prepare requests pin (Codex r259b #5, r259c S4): keep_from
        # is one connection's far field done, and the mod's held report leaves out its own current anchor, so B's done
        # pruned A's active anchor (A's stream then stopped serving its queue and its pose code met a missing anchor);
        # and A's view anchor between its anchor_ready and the commit (the commit was then ignored as unknown)
        for c in list(self.connections):
            a = getattr(c, "active", None)
            if a is not None:
                busy.add(a)
            busy.update(getattr(c, "anchor_pins", ()))
        # (an older anchor still being prepared, pinned but not in s.anchors yet: this keep_from comes back for it once
        # it can go, Codex r259h S5)
        retry = any(a < keep_from for a in self._known_anchor_ids() - set(self.anchors))
        # (the session folders listed once: a glob per anchor and file kind, ~10 each, scanned folders of thousands of
        # files on the event loop, 2 s stalls when the 3D map's view moved the origin often, 2026-11-07)
        # (and indexed once by "<kind>_<anchor id>_": a scan of every name for each anchor and kind was ~10 x anchors x
        # thousands of names, still 2-3 s on the loop after many origin moves, 2026-11-07; every kind is one word)
        listing = {}

        def names(d):
            if d not in listing:
                try:
                    found = os.listdir(d)
                except OSError:
                    found = []
                idx = {}
                for n in found:
                    parts = n.split("_", 2)
                    if len(parts) == 3:
                        idx.setdefault((parts[0], parts[1]), []).append(n)
                listing[d] = (set(found), idx)
            return listing[d]

        def starting(d, kind, aid):
            return [os.path.join(d, n) for n in names(d)[1].get((kind, str(aid)), ())]

        def listed(p):
            return os.path.basename(p) in names(os.path.dirname(p))[0]
        for aid in [a for a in self.anchors if a < keep_from]:
            if aid in busy:
                # A running worker still owns its files and pooled shape slot.
                # Its asyncio Future must not be cancelled to hurry pruning.
                retry = True
                continue
            del self.anchors[aid]
            self.horizon_grids.pop(aid, None)
            self.horizon_failed.pop(aid, None)
            self.pvs_fields.pop(aid, None)      # (its rings and viewpoints: ~15 MB)
            self.pvs_failed.pop(aid, None)
            for ck in [k for k in self.tiles if k[0] == aid]:
                del self.tiles[ck]
            for k in [k for k in self.lod_errs if k[0] == aid]:
                del self.lod_errs[k]
            self.lod_errs_gen = getattr(self, "lod_errs_gen", 0) + 1
            for ck in [k for k in self.matslots.holders() if k[0] == aid]:
                self.matslots.release(ck)
            for ck in [ck for ck in list(self.degraded) if ck[0] == aid]:     # list(): workers add meanwhile
                self.degraded.discard(ck)
            for ck in [k for k in self.tex_rev if k[0] == aid]:
                del self.tex_rev[ck]
            self.retex_todo = {ck for ck in self.retex_todo if ck[0] != aid}
            refused = self.__dict__.get("renew_refused", {})
            for ck in [k for k in refused if k[0] == aid]:
                del refused[ck]
            for rk in list(self.cm_waiting):    # (a teleport: regions far from the new anchor never finish)
                self.cm_waiting[rk] = {ck for ck in self.cm_waiting[rk] if ck[0] != aid}
                if not self.cm_waiting[rk]:
                    del self.cm_waiting[rk]
            for key in [k for k in self.hm if k[0] == aid]:
                if key not in self.hm_committed and key not in self.hm_sent:
                    del self.hm[key]
                    getattr(self.hm_sent, "ever", set()).discard(key)
                    # (its anchor gone: its base_refresh wait and mark too; the block stays in base_stale, as before)
                    getattr(self, "base_backoff", {}).pop(key, None)
                    getattr(self.base_stale, "marks", {}).pop(key, None)
            repaint = getattr(self, "repaint_retry", {})    # (the blocks gone with it: no retry state; round 2 #14)
            for key in [k for k in repaint if k[0] == aid and k not in self.hm]:
                del repaint[key]
            keep = {name for info in self.hm.values() for name in block_files(info)}
            doomed = []
            for p in starting(self.out_dir, "far", aid):
                name = os.path.basename(p)
                doomed.append(p)
                if name.endswith(".dae"):
                    doomed.append(os.path.join(self.cdae_dir, os.path.splitext(name)[0].lower() + ".cdae"))
            doomed += starting(self.cdae_dir, "far", aid)  # caches whose source went earlier
            # Cache eviction, a stale swap and anchor pruning all respect the same game ownership.
            hm_doomed = [p for p in starting(self.out_dir, "hm", aid) if os.path.basename(p) not in keep]
            private = []
            for p in hm_doomed:
                name = os.path.basename(p)
                if GROUND_STANDIN.fullmatch(name):
                    private.extend(self._base_paths(name))
                elif BLOCK_REVISION.fullmatch(name):
                    private.append(p)
                elif BASE_PHOTO.fullmatch(name):
                    # a base photo (final, refreshed or stand-in) with its packed copies, those first: the photo alone
                    # went here and left its 5.6-22 MB pack for good at every anchor dropped (a teleport away), the
                    # most of the 965 leaked packs on the dev PC (2026-11-25)
                    doomed.extend(self._base_paths(name))
                else:
                    doomed.append(p)
            self.remove_revision_files(private)
            # the road / building / tree tiles too (2026-10-14: a night of teleports left 13k files in the
            # session folder, and the game's file watchers cost 4.5 ms a frame)
            for stem in ANCHOR_TILE_FILES:
                doomed += starting(self.out_dir, stem, aid)
            self.queue_delete(p for p in dict.fromkeys(doomed) if listed(p))     # (there when listed: no stat each)
        if retry:
            self._prune_again(keep_from)


def discard_private_block(server, future):
    """A cancelled waiter does not stop its worker. Retire the unpublished set only after its last write."""
    if not future.cancelled() and future.exception() is None:
        server.remove_off_loop(os.path.join(server.out_dir, name) for name in block_files(future.result()))


async def await_private_block(server, future):
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        future.add_done_callback(lambda f: discard_private_block(server, f))
        raise


def terrain_tickets(value):
    """Lua numbers may arrive as doubles and an empty Lua array as an object. Reject a partial snapshot."""
    if value == {}:
        return []
    if isinstance(value, list) and all(streamleases.integer(n) and 0 < n < 2**53 for n in value):
        return [int(n) for n in value]
    return None


def provisional_cells_ready(s, anchor, key):
    """Whether the map provider has the road and surface layers underneath this block."""
    half = s.layout.block * heightmap.SQUARE / 2
    la, lo, _ = anchor.frame.enu_to_geodetic(np.array([key[1] - half, key[1] + half]),
                                             np.array([key[2] - half, key[2] + half]), 0.0)
    cells = mapcells.cells_for_bbox(float(np.min(la)), float(np.min(lo)), float(np.max(la)),
                                    float(np.max(lo)))
    return all(s.mapdata.has(k, "roads") and (s.surface is None or s.mapdata.has(k, "landcover"))
               for k in cells)


def block_files(info):
    """The height, terrain and all mask files owned exclusively by this build. Photos have a separate lifetime."""
    return [n for n in (info.get("heightmap"), info.get("ter"), *(info.get("layers") or ())) if n]


# Per-anchor tile files (besides far_ / hm_) that prune() deletes with their anchor
# A teleport's first block is built first without the road grading (make_provisional: the car is placed in ~5 s
# instead of 15-60 s on a fresh place) and replaced by the graded one when that is built (terrain_refresh)
GROUND_STANDIN = re.compile(r"hm_\d+_-?\d+_-?\d+_base_g\d+\.(?:jpg|png)")
BASE_PHOTO = re.compile(r"hm_\d+_-?\d+_-?\d+_base(?:_q|_r\d+)?\.(?:jpg|png)")     # base_name, quick_base_name
BLOCK_REVISION = re.compile(r"hm_\d+_-?\d+_-?\d+_\d+(?:\.ter|(?:_m\d+)?\.png)")
PROVISIONAL_FIRST = os.environ.get("BNGE_PROVISIONAL", "1") != "0"
PROVISIONAL_KEEP_S = 60.0   # existing grace for the separately updated ground stand-in photo
BLOCK_DELETE_RETRY_S = 5.0
# A follow block the mod asked for whose road plans are not made yet (a first visit's cells, 15-120 s: requests queued
# 72-80 s in Chicago, the edge guard holding the car, 2026-11-01): sent provisional at once (make_provisional, its own
# threads) and the graded one as terrain_refresh when built (refine_follow); BNGE_PROVISIONAL_FOLLOW_S=0: never
PROVISIONAL_FOLLOW_S = float(os.environ.get("BNGE_PROVISIONAL_FOLLOW_S", "2.5"))
PROVISIONAL_RUNNING_S = 7.0     # s: a planned block already building in its process gets this long before a provisional
# A provisional block sent before its road map cells were on disk (a cold teleport's first block: the roads layer of a
# fresh place takes 10-60 s, its road plans 20-120 s more) is built again, still provisional, once they are: the roads
# painted in and their corridors flattened (l0roads.py), sent as terrain_refresh unless the graded block went first
# (Connection.prov_refresh; the user, 2026-11-11: "Fake it until it loads"). BNGE_L0_REFRESH=0: never
L0_REFRESH = os.environ.get("BNGE_L0_REFRESH", "1") != "0"
L0_REFRESH_MAX_S = 600.0        # s after its provisional block a refresh is still made (the graded one is long due then)

PADS_REFRESH_MS = 5.0       # the block in use built again with its gas station pads only below this speed (m/s) ...
PADS_SETTLE_S = 3.0         # ... and this long after the last new pad (Connection.pads_refresh)
NAV_WAIT_S = 30.0           # s an anchor's first AI graph waits at most for the road tiles round the car (nav_may_start)
TELEPORT_PAUSE_M = 20000.0  # an anchor asked this far from the player is a teleport: the old place's work pauses
TELEPORT_PAUSE_MAX_S = 120.0  # ... at most this long (the mod may never commit it)
BOOST_MOVE_MS = 3.0         # the loading boost ends when the player moves faster than this (m/s) ...
BOOST_MAX_S = 120.0         # ... or this long after the teleport
BOOST_GRACE_S = 5.0         # (the car dropped into place moves a little at first)
# While driving: the loading boost again when the world falls behind (the user's Manhattan drive 2026-11-01: the server
# saturated its 2 cores (4 CPUs) with the PC half idle, blocks queued 5-16 s and the edge guard held the car): the next
# block asked this long ago and not committed yet (still building, or its far tiles not live: the mod's gate), or the
# roads round the car not built; off once caught up for CATCHUP_CALM_S
CATCHUP_AFTER_S = 1.5
# ... the road tiles counted: those within this of the car (all of SEND_M's 640 m were never done while driving into
# new streets: the boost on all drive long at 20-60 mph, Fells Point 2026-11-07)
CATCHUP_ROADS_M = 300.0
CATCHUP_CALM_S = 3.0
BAKE_FETCH = os.environ.get("BNGE_BAKE_FETCH", "off") == "on"   # the data repo's packs (Server.bake_sync): off until
# there are any (the user, 2026-11-02: no cloud baking while world gen changes daily; local packs, BeamMP servers, later)
CATCHUP_MORE_S = 10.0       # s behind all along before the catch-up boost lends half the game's cores
HOLD_BOOST_CALM_S = 2.0     # s after an edge hold ends before its boost does (Connection.hold_boost)


def _catchup_lend_share(environ):
    """The catch-up's share of the game's cores (cpupin.boosted) by BNGE_CATCHUP_LEND (0: none; the settings page's
    "Borrow game cores when behind" off sets it, cpupin.apply_player_settings)."""
    return float(environ.get("BNGE_CATCHUP_LEND", "0.25"))


CATCHUP_LEND_SHARE = _catchup_lend_share(os.environ)  # (read again at the start: start_cores, after the page's choice)
CATCHUP_LEND_AT_NORMAL = os.environ.get("BNGE_CATCHUP_LEND_NORMAL", "0") == "1"   # ... also at normal priority
BELOW_GAME = True               # (main: the server below the game's priority, --nice > 0; tests: as by default)
CATCHUP_MIN_MS = 8.0        # m/s: only while driving (a parked player's work waits as before)
BOOST_FULL_MAX_S = 300.0    # full priority loading (Server.load_boost's teleportPriority) ends this long after at most

# (rs / rx: the road geotiles' skins and exact variants of the anchor; rail / railcol / tunnel: its road tiles' rail and
# tunnel shapes. Left out until 2026-11-02: kept until the server stopped, GitHub #599's 9 GB session folder)
ANCHOR_TILE_FILES = ("roads", "road", "walks", "walkcol", "deck", "bld", "bldcol", "bldfar", "wire", "veg", "navgraph",
                     "rs", "rx", "rail", "railcol", "tunnel", "buscol")


def _far_cfg():
    """earthfast.FarState's constants and callables (Connection.far)."""
    return {"log": log, "monotonic": lambda: time.monotonic(), "tile_of": farfield.tile_of,
            "group_deltas": farfield.group_deltas, "slot_number": matslotsmod.MatSlots.number,
            "delta_margin": DELTA_MARGIN, "global_aid": GLOBAL_AID, "imagery_prefetch": IMAGERY_PREFETCH,
            "prefetch_spare": IMAGERY_PREFETCH_SPARE, "prefetch_again": PREFETCH_AGAIN_S,
            "spare_again": PREFETCH_SPARE_AGAIN_S, "spare_per_pass": PREFETCH_SPARE_PER_PASS,
            "prefetched_max": PREFETCHED_MAX, "view_penalty": farfield.VIEW_PENALTY, "far_trace": FAR_TRACE,
            "min_area": farfield.GLOBAL_MIN_AREA, "overlap_rel": farfield.GLOBAL_OVERLAP_REL,
            "horizon_max_level": farfield.HORIZON_MAX_LEVEL, "g": globals(), "send_fn": Connection.send}


class _BoundedLru:
    """The dict interface farfield.horizon_grid() uses for its block-maximum cache, over the server's
    OrderedDict: LRU order, at most `size` entries (only the one horizon worker reads and writes it)."""

    def __init__(self, od, size):
        self.od, self.size = od, size

    def get(self, key):
        v = self.od.get(key)
        if v is not None:
            self.od.move_to_end(key)
        return v

    def __contains__(self, key):
        return key in self.od

    def __setitem__(self, key, value):
        self.od[key] = value
        while len(self.od) > self.size:
            self.od.popitem(last=False)


def route_profile_smooth(z):
    """A route's elevation samples (even steps) as the road climbs them: a running median of 5 (the ground under a
    bridge, a dip or bump of one or two samples where the road crosses a valley or an embankment, drew spikes: the
    user, 2026-10-27, "way to spikey even for a short drive"), then a running mean of 3. Pure."""
    z = np.asarray(z, np.float64)
    n = len(z)
    if n < 5:
        return z
    p = np.r_[z[:1], z[:1], z, z[-1:], z[-1:]]
    med = np.median(np.stack([p[k:k + n] for k in range(5)]), axis=0)
    q = np.r_[med[:1], med, med[-1:]]
    return (q[:-2] + q[1:-1] + q[2:]) / 3.0


def same_route_dest(dest, msg):
    """Is route request msg bound for dest ((lat, lon): the saved route's destination, or None)? Within
    ROUTE_SAME_DEST_DEG: a re-plan of the saved route (off route, a retried 429) moves only its start. Pure."""
    if dest is None:
        return False
    try:
        lat, lon = float(msg["lat1"]), float(msg["lon1"])
    except (KeyError, TypeError, ValueError):
        return False
    return abs(lat - dest[0]) <= ROUTE_SAME_DEST_DEG and abs(lon - dest[1]) <= ROUTE_SAME_DEST_DEG


class Connection:
    """One mod connection. Far-field state for the active anchor A:
        desired  D: the selected tiles (farfield.select)
        shown    C: tiles of executed swaps, (anchorId, key) -> bbox in A's frame; also holds
                    previous anchors' tiles after a rebase until they are covered
        sent     S: far_tile sent but not yet part of a far_swap (the mod keeps them hidden)
        groups:     farfield.swap_groups(C, D), recomputed whenever D changes
    A group is emitted (far_swap) once all its adds are sent; C then becomes C - remove + add.
    Sent tiles that no group needs any more are evicted with far_remove."""

    # The Rust pose handler reads this tuple directly, without a Python callback on every pose.
    _building_config = (buildingsmod, MAP_BLD_FAR_EYE, MAP_BLD_FAR_MAX_M, MAP_BLD_SKY_EYE, MAP_BLD_SKY_MAX_M)
    first_ramp = None               # (the coarse cover's start, set per connection: __init__ / commit_anchor)
    teleport_pending = False
    pvs = None                      # the far PVS in effect (farpvs.Set), or None: every far tile visible (pvs_tick)
    pvs_key = None                  # ... what it was made for (anchor, centre, half-size, eye class, ground step)
    pvs_job = None                  # ... the next one being made (its future)

    def __init__(self, server, reader, writer):
        self.s = server
        self.waterguard_ok = getattr(server, "sea", None) is None
        self.reader, self.writer = reader, writer
        self.radio = None
        self.loop = asyncio.get_running_loop()
        self.peer = writer.get_extra_info("peername")
        self.tasks = set()
        self.lease = None
        self.closing = False
        # anchors this game's prepare requests pin against prune: {anchor id: request seq} (Codex r259c S4); a pin goes
        # at its commit, when its prepare fails or is cancelled, once a newer request is made (the mod keeps ONE
        # pending request: an older reply is never committed) and at the disconnect
        self.anchor_pins = {}
        self._prep_seq = 0
        self._prep_running = set()
        self.active = None              # committed anchor id
        self.block = None               # farfield.Block of the committed terrain
        self.confirmed_terrain = None   # last commit_terrain on this transport (commit_anchor can be view-only)
        self.pending_block = None       # the last prepare_terrain of the active anchor
        self.terrain_wait = 0           # prepare_terrain requests being built (roads.Tracker: the ground first)
        self.pending_at = None          # when the pending block was asked (on_pose: the catch-up boost)
        self.pending_answered = False   # ... and whether its terrain_ready went (then the wait is the mod's, not ours)
        self.catchup = False            # the loading boost is on to catch up while driving (CATCHUP_*)
        self.caught_up_at = None
        self.predicted_block = None     # the terrain the prefetch expects next
        self.predicted_chain = []       # ... and after it, a fast player's (PREFETCH_CHAIN; blocks)
        self.focus = (0.0, 0.0)         # player x, y in the active frame
        self.view_at = None             # the camera's x, y there when it is VIEW_AWAY_M or more from the car, else None
        self.foci = ()                  # other vehicles' collision foci there ((x, y, r, trees), parse_foci)
        self.vel = (0.0, 0.0)
        self.cam = None                 # pose.cam (protocol 3), kept for diagnostics
        self.far = msgs.FarState(_far_cfg())   # the far state machine (shown, sent, groups, the build queue)
        self.desired = {}               # key -> Tile (active anchor)
        self.refined = set()            # nodes refined by the last selection (hysteresis)
        self.first_ramp = None          # monotonic start of a teleport's coarse first selection (FIRST_RAMP), or None
        self.node_changed = {}          # node -> monotonic time of its last state change
        self.held = set()               # pose.held: previous anchors whose tile objects the mod still has
        self.slot_holds = {}            # pooled slot -> serial of its latest far_tile the mod has not reported gone
        # a teleport's anchor is being built (prepare_anchor > TELEPORT_PAUSE_M away): no new work for the old place
        # (its far tiles, road / tree / building tiles, prefetch) until it commits or fails (2026-10-16: the anchor's
        # first block waited 30 s for the CPU after a level load, 3.6 s alone)
        self.teleport_pending = False
        self.sessions = set()           # hello / pose `sessions`: earlier runs' folders the mod still uses
        self.prefetching = False
        self.wake = asyncio.Event()
        self.streamer = None
        self.last_status = ""           # text of the last status message (re-sent with a new backlog)
        self.note_sent = ""             # the network note (Server.net_note) the last status carried
        self.status_sent = (0.0, None)  # (monotonic time, backlog) of the last status message
        # M1h (horizon mode): the eye in m above sea level (quantised, see EYE_STEP; frame
        # independent, so it survives a rebase; None before the first pose), the far-field radius of
        # the last selection, the radius the last status carried, the region's highest visible terrain
        self.eye = None
        self.radius = farfield.HORIZON_MIN if server.horizon else server.radius
        self.radius_sent = None
        self.zmax_region = None
        self.weather = weathermod.Tracker()     # real weather: fetch rule, last message sent
        self.snow = snowmod.Tracker()           # winter W1 (BNE_WINTER): the snow state's rule, last message sent
        self.deck_pieces = False                # hello.deckPieces, including anchor road tiles
        self.road_geo = False                   # road tiles as geotiles (hello.geoTiles, Server.roads_geo_ok)
        self.roads = roadsmod.Tracker()         # road tiles sent to the mod (--roads on)
        self.signs = signstream.Tracker()       # their highway signs (key "s<tx>_<ty>")
        self.signs_on = True                    # the mod's highwaySigns setting (message highway_signs)
        self.refining = set()                   # graded first blocks on their way (refine_first; send_progress)
        self.ground_wait = {}                   # block key -> when its photo was first seen waiting (ground_progress)
        self.veg = vegetationmod.Tracker()      # vegetation tiles sent to the mod (--trees on)
        self.veg_flat = False                   # ... as one flat array each (the mod's hello.vegFlat; trees.lua)
        # far buildings (--buildings on); none under the road tiles (they carry the buildings themselves)
        # the far (lite) buildings under the road tiles too, nearest first: they come in seconds after a teleport and the
        # mod hides each as its road tile's full buildings are made (roads.lua updateFar), the town round the car
        # drawn simply first and in detail after (the user, 2026-10-25: "load simpler versions first then higher detail
        # version later"); without them the far ones came first and the car's surroundings last
        # past them the skyline (buildings.skyline_tile): the far buildings then come as whole skyline squares
        # (group), the skyline tiles where none of theirs are (inner)
        self.far_geo = False                    # ... as geotiles (hello.farGeo, Server.far_geo_ok): kept across rebases
        self.global_far = False                 # far levels >= 3 as global tiles (hello.globalFar, --global-far)
        self.prev_horizon = None                # (frame, HorizonGrid) of the anchor before the active one (horizon_select)
        self.building_scale = 1.0
        self.bldfar = self.bldsky = self.brfar = self.bldpack = self.bldhz = None
        self.far_hz = False                     # the horizon ring's tall buildings (hello.farHz, bldhz.py)
        self.far_pack = False                   # far building packs past PACK_INNER_M (hello.farPack, buildings.PACK_*)
        self.make_far_trackers(False)
        self.turbine_geo = False               # separate capability; no road/building radius increase
        self.turbines = vegetationmod.Tracker(TURBINE_SEND_M, TURBINE_DROP_M, TURBINE_PER_POSE, "turbines",
                                              geo=True, z=TURBINE_Z)
        self.plant_geo = False                  # the power plants' geotiles (hello.plantGeo: the setting on)
        self.plants = vegetationmod.Tracker(PLANT_SEND_M, PLANT_DROP_M, PLANT_PER_POSE, "plants", geo=True, z=PLANT_Z)
        self.nav = navgraphmod.Tracker()        # the AI road graph around the player (--traffic on)
        self.traffic_visuals = False            # negotiated visual routes, requested only at night with traffic on
        self.traffic_on = False
        self.distant_traffic = vegetationmod.Tracker(distanttraffic.SEND_M, distanttraffic.DROP_M, 1, "traffic",
                                                     geo=True, z=distanttraffic.Z, rebuild_history=False)
        self.distant_traffic_far = vegetationmod.Tracker(distanttraffic.FAR_SEND_M, distanttraffic.FAR_DROP_M, 1,
                                                         "traffic_far", inner=(distanttraffic.FAR_SKIP_M, 1),
                                                         geo=True, z=distanttraffic.Z, rebuild_history=False)
        self.nav_wait = {}                      # anchor id -> monotonic time its first AI graph was wanted
        self.gravity = gravitymod.Tracker()     # real gravity: recompute rule, last message sent
        self.credits = creditsmod.Tracker()     # data credits: throttle, last message sent (--credits on)
        self.ground_busy = False                # a groundahead job is running (one at a time)
        self.deck_guard = False                 # the mod has a deck guard (hello.deckGuard: deck_spans sent)
        self.decks = None                       # ... its deckspans.Spans (made at the first pose)
        self.route_dl_version = 0               # bumped by every route(): supersedes a running route_download job
        self.route_points = []                  # the last planned route's points ([lat, lon]: a saved route's)
        self.route_dest = None                  # that route's asked destination (lat, lon): a failed re-plan toward
                                                # it keeps route_points (the mod keeps drawing the route it has)
        self.route_points_ver = 0               # the next_route_ver() of the route() that set route_points (pre-cache's
                                                # estimate and its confirmation must be of one route: area_plan /
                                                # area_add); 0: none on this connection
        self.sea_busy = False                   # a water-tile plan is running (sea_tiles)
        self.sea_checked = None                 # (anchor id, 512 m square, monotonic, complete) of the last plan
        self.sea_sent = None                    # (anchor id, tiles) of the last "sea" message
        self.base_busy = False                  # a base photo refresh is running (base_refresh)
        self.pads_busy = False                  # a block is being built again with its new pads (pads_refresh)
        self.roads_busy = False                 # ... with the roads of map cells that came after it (roads_refresh)
        self.swap_gen = False                   # the mod has the generation swap's commit barrier (hello.swapGen)
        self.swap_token = None                  # the swap running (stale_swap), its 'swap_done' future
        self.swap_done = None
        self.prov_live = {}                     # key -> a provisional block sent before its road cells (prov_refresh)
        self.prov_busy = False                  # ... one being built again
        self.prov_last = None                   # ... the last provisional block sent (the mod's next commit)
        self.ground_sent = None                 # (anchor id, z, monotonic) of the last ground_ahead sent
        self.following = True                   # the mod moves its block (pose "follow"; false high up)
        self.map_view = False                   # the 3D map's view frame (pose "view": on_pose)
        self.map_open = False                   # the 3D map open (pose "map")
        # the mod's graphics settings (message 'graphics', after every hello and on a change; set_graphics): the far
        # field's detail (lodScale times the layout's K: the distance a level splits at), the tree tiles' reach
        # (treeScale) and the far buildings', skyline's and far bridges' (buildingScale); 1 = the defaults
        self.lod_scale = self.tree_scale = self.building_scale = 1.0
        self.view_cap = None                    # the far field's radius at most (m): the mod's fixed view distance
        # the mod's screen-space LOD (lodPx: the largest pop allowed on screen, px; 0: the distance rule alone; None:
        # not sent, the server's --lod-px) and the recent pixels per radian [(time, ppr)] (view)
        self.lod_px = None

    async def map_tiles(self, msg):
        """The world map's tiles {"tiles": [[z, x, y, layer?], ...]} (layer "sat" by default, "map", "labels"; the
        most wanted first): each written once under <user>/temp/beamngEarth/maptiles/ (maptiles.tile_path; the
        game's UI loads it from there: its browser cancels every http request, even to 127.0.0.1) and said as soon
        as it is there, map_tiles_ready {"tiles": [[z, x, y, ok, layer]]}. Built maptiles.FILE_WORKERS at a time
        (one by one, a 48-tile view took ~10 s and was said only at the end, 2026-10-16); each request replaces
        the last one's queue (maptiles.TileFiles; an empty list cancels)."""
        mt = getattr(self.s, "map_tiles", None)
        if mt is None:
            return
        want = []
        tiles = msg.get("tiles")
        if not isinstance(tiles, list):         # (an empty Lua table may arrive as {})
            tiles = []
        for t in tiles[:maptilesmod.MAX_FILES_REQUEST]:
            try:
                z, x, y = maptilesmod.check_tile(*t[:3])
                layer = t[3] if len(t) > 3 else "sat"
            except (TypeError, ValueError, IndexError):
                continue
            if isinstance(layer, str) and layer in maptilesmod.LAYERS:
                want.append((layer, z, x, y))
        files = self.s.map_files
        if files is None:
            files = self.s.map_files = maptilesmod.TileFiles(mt, os.path.join(self.s.root, maptilesmod.MAP_DIR))
            threading.Thread(target=maptilesmod.remove_old_dirs, args=(self.s.root,), daemon=True,
                             name="map-old-tiles").start()
        loop, send = self.loop, self.send

        def ready(key, ok):                     # (a worker thread) the connection that asked last hears of it
            layer, z, x, y = key
            loop.call_soon_threadsafe(send, {"type": "map_tiles_ready", "tiles": [[z, x, y, ok, layer]]})
        files.on_ready = ready
        files.request(want)

    async def route(self, msg):
        """{"id", "lat0", "lon0", "lat1", "lon1", "via"?, "download"?} -> route_result {"id", "points": [[lat, lon]...],
        "dist", "dur", "legs": [[dist_m, dur_s], ...]?, "steps": [maneuver, ...]?, "elev": [[dist_m, elev_m], ...]?, "error"?} (via: [[lat, lon],
        ...] the route passes through in order, routing.MAX_VIA at most; legs: with via, each leg's). Also (re)starts this route's corridor prefetch
        (route_download, routeahead.py; download: "off", "ahead" (ROUTE_AHEAD_MAX_M, the default) or "route" (the
        whole route, up to ROUTE_WHOLE_MAX_M)). A failed plan toward the saved route's destination (a re-plan)
        keeps the saved points; toward a new destination it drops them (same_route_dest)."""
        self.route_dl_version += 1
        version, route_ver = self.route_dl_version, next_route_ver()
        out = {"type": "route_result", "id": msg.get("id"), "points": [], "dist": 0.0, "dur": 0.0}
        for attempt in range(ROUTE_429_TRIES):
            try:
                r = await asyncio.get_running_loop().run_in_executor(
                    self.s.ui_pool, routingmod.plan, float(msg["lat0"]), float(msg["lon0"]), float(msg["lat1"]),
                    float(msg["lon1"]), self.s.net, msg.get("bearing"), routingmod.via_points(msg.get("via")), msg.get("avoid") is True,
                    "bus" if msg.get("profile") == "bus" else None)
                out.update(r)
                out.pop("error", None)
                break
            except Exception as e:      # offline, no route, rate limited: the mod falls back to steering
                out["error"] = f"{type(e).__name__}: {e}"[:200]
                if isinstance(e, netfetch.BudgetExceeded):
                    if e.retry_at is not None:
                        out["retryAt"] = e.retry_at     # (the refusing day's end, not today's: it may be past midnight)
                    break
                if not isinstance(e, netfetch.RateLimited) or attempt + 1 >= ROUTE_429_TRIES:
                    break
                # (rate limited: the latest destination asked again after the host's wait; a destination changed
                # twice in 2 s got a 429 and no route until it was set again, GitHub #1027)
                wait = getattr(e, "retry_after", None) or ROUTE_429_WAIT_S * (attempt + 1)
                log.info("route %s: rate limited, again in %.0f s", msg.get("id"), wait)
                await asyncio.sleep(min(float(wait), ROUTE_429_MAX_WAIT_S))
                if version != self.route_dl_version:
                    log.info("route %s: superseded while waiting", msg.get("id"))
                    return              # (a newer destination's request answers)
        if "error" not in out and self.s.dem is not None and out["points"]:
            try:                        # the map's elevation profile: a nice-to-have, the route works without it
                out["elev"] = await asyncio.get_running_loop().run_in_executor(
                    self.s.ui_pool, self._route_elevation, out["points"])
            except Exception as e:
                log.debug("route elevation: %s: %s", type(e).__name__, e)
        log.info("route %d (%s, %s -> %s, %s): %d points, %.1f km%s%s", int(msg.get("id") or 0), msg.get("lat0"),
                 msg.get("lon0"), msg.get("lat1"), msg.get("lon1"), len(out["points"]), out["dist"] / 1000,
                 {True: ", highways avoided", False: ", highways not avoided"}.get(out.get("avoided"), "") +
                 (", bus" if out.get("profile") == "bus" else ", bus asked, car route" if msg.get("profile") == "bus" else ""),
                 (" (" + out["error"] + ")") if "error" in out else "")
        self.send(out)
        if version != self.route_dl_version:
            return                      # (a newer route() came meanwhile: a late answer does not replace its route)
        if "error" not in out or not same_route_dest(self.route_dest, msg):
            self.route_points_ver = route_ver   # (a failed re-plan keeps the points, and with them their identity)
        if "error" not in out:
            self.route_points, self.route_dest = out["points"], (float(msg["lat1"]), float(msg["lon1"]))
        elif not same_route_dest(self.route_dest, msg):
            # a failed plan toward a NEW destination: the mod draws no route (gps.lua setDestination dropped its
            # own), so pre-cache must see none either; a failed RE-plan of the saved destination keeps the points
            # instead (the mod keeps drawing the route it has, and "Pre-cache route" answered "no route: plan one
            # with the GPS first" while the map drew one, every rate-limited off-route re-plan having wiped them)
            self.route_points, self.route_dest = [], None
        mode = msg.get("download")
        self.route_download(version, self.route_points, mode if mode in ROUTE_DOWNLOAD_MODES else "ahead")

    def _route_elevation(self, points):
        """The route's elevation profile for the map (routing.resample onto even steps, dem.sample): [[dist_m,
        elev_m], ...]. Blocking (run_in_executor): called from route() only."""
        aid = self.active
        zoom = self.s.anchors[aid].hm_zoom if aid in self.s.anchors else demmod.FINE_ZOOM
        pts = routingmod.resample([(p[0], p[1]) for p in points])
        lats = np.array([p[0] for p in pts])
        lons = np.array([p[1] for p in pts])
        # (tiles about 4 steps wide, no finer than the terrain's: at the terrain's zoom a long route's ~120 points
        # each fetched their own tile before the route reached the map; a 220 px chart needs no more)
        step = pts[-1][2] / max(len(pts) - 1, 1) if len(pts) > 1 else 0.0
        if step > 0:
            tile_m = 40075016.7 * max(dmath.cos(math.radians(float(np.mean(lats)))), 0.05)
            zoom = int(min(zoom, max(8, math.floor(dmath.log2(tile_m / (4 * step))))))
        elev = route_profile_smooth(self.s.dem.sample(lats, lons, zoom))
        return [[round(p[2], 1), round(float(e), 1)] for p, e in zip(pts, elev)]

    def route_download(self, version, points, mode="ahead"):
        """Prefetch the route's corridor (elevation tiles and road/building map cells) up to
        ROUTE_AHEAD_MAX_M ahead (mode "ahead"; "route": ROUTE_WHOLE_MAX_M, "off": none), at "prefetch" priority,
        pushing route_download {total, done, active} (throttled like Server._progress) until it finishes or a newer
        route() supersedes it (checked by version, since self.route_pool's single worker already serializes a newer
        job behind this one)."""
        empty = {"type": "route_download", "total": 0, "done": 0, "active": False}
        if not ROUTE_AHEAD_ON or mode == "off" or self.s.dem is None or len(points) < 2:
            self.send(empty)
            return
        aid = self.active
        zoom = self.s.anchors[aid].hm_zoom if aid in self.s.anchors else demmod.FINE_ZOOM
        reach = self.s.layout.block * heightmap.SQUARE / 2 + AHEAD_MARGIN_M
        layers = (AHEAD_LAYERS if self.s.buildings else ("roads",)) if self.s.mapdata is not None else ()
        pts = routeaheadmod.arc_length_points(points, ROUTE_WHOLE_MAX_M if mode == "route" else ROUTE_AHEAD_MAX_M)
        dem_keys, cell_layer_pairs = routeaheadmod.need(self.s.dem, self.s.mapdata, pts, reach, zoom, layers)
        imagery = getattr(self.s, "imagery", None)
        if len(dem_keys) + len(cell_layer_pairs) == 0 and imagery is None:
            self.send(empty)
            return
        dem, mapdata = self.s.dem, self.s.mapdata
        texel = self.s.layout.block * heightmap.SQUARE / BASE_RENDER_PX

        def run():
            # the ground photo's high-resolution tiles along the corridor too (Imagery.route_keys, the blocks' base
            # photo zoom): the pre-cache fetched only heights and map cells, and a pre-cached long drive still
            # stopped to download every few km at 40-55 mph (GitHub #755); listed here, off the event loop
            img_keys = []
            if imagery is not None and pts:
                try:
                    img_keys = imagery.route_keys(np.array([p[0] for p in pts]), np.array([p[1] for p in pts]), reach,
                                                  texel)
                except Exception as e:
                    log.debug("route download: imagery keys: %s: %s", type(e).__name__, e)
            total = len(dem_keys) + len(cell_layer_pairs) + len(img_keys)
            if total == 0:
                self.loop.call_soon_threadsafe(self.send, empty)
                return
            # counted once, up front: an already-cached key is skipped below (has() is re-checked only to
            # decide what to fetch), never re-counted, or a route with nothing left to do would inflate past
            # total and spam a push every iteration (push's own throttle only skips while done < total)
            done = routeaheadmod.done_count(dem, mapdata, dem_keys, cell_layer_pairs)
            done += sum(1 for k in img_keys if imagery.key_done(k))
            last_push = [0.0]

            def push(active):
                now = time.monotonic()
                if active and done < total and now - last_push[0] < 0.25:
                    return
                last_push[0] = now
                self.loop.call_soon_threadsafe(
                    self.send, {"type": "route_download", "total": total, "done": done, "active": active})
            if done >= total:           # the whole corridor is already cached: nothing to show a bar for
                push(False)
                return
            push(True)
            for z, x, y in dem_keys:
                if self.route_dl_version != version:
                    return
                if dem.has(z, x, y):
                    continue
                try:
                    got, deferred = dem.prefetch([(z, x, y)])
                except Exception as e:
                    log.debug("route download: %s: %s", type(e).__name__, e)
                    continue
                if deferred:             # no spare tokens now: wait rather than give up on the corridor
                    time.sleep(ROUTE_RETRY_S)
                    continue
                done += got
                push(True)
            for key, layer in cell_layer_pairs:
                if self.route_dl_version != version:
                    return
                if mapdata.has(key, layer):
                    continue
                try:
                    mapdata.cell(key, layers=(layer,), kind="prefetch")
                    done += 1
                    push(True)
                except mapdatamod.DEFERRED:
                    time.sleep(ROUTE_RETRY_S)
                except Exception as e:
                    log.debug("route download: %s: %s", type(e).__name__, e)
            for key in img_keys:
                for _try in range(ROUTE_IMG_TRIES):     # (a deferred one asked again: an overnight pre-cache left no holes)
                    if self.route_dl_version != version:
                        return
                    try:
                        if imagery.fetch_key(key):
                            done += 1
                            push(True)
                        break
                    except imagerymod.ImageryError as e:
                        if not e.deferred:
                            break
                        time.sleep(ROUTE_RETRY_S)
                    except Exception as e:
                        log.debug("route download: imagery: %s: %s", type(e).__name__, e)
                        break
            push(False)
        self.s.route_pool.submit(run)

    async def server_list(self):
        """The BeamNG.Earth server list (native/serverlist, SERVER_LIST_URL) for the mod's tab in BeamMP's server browser
        (serverlist.lua): fetched here, as the game's Lua may only open connections to local addresses ("connect
        restricted"). A 'server_list' message with the servers, or with an error."""
        def get():
            return json.loads(self.s.net.get(SERVER_LIST_URL, kind="demand").body.decode("utf-8", "replace"))
        try:
            servers = await asyncio.get_running_loop().run_in_executor(self.s.ui_pool, get)
        except Exception as e:          # offline, the list down: said in the tab
            log.info("server list: %s: %s", type(e).__name__, e)
            self.send({"type": "server_list", "error": "the server list did not answer"})
            return
        self.send({"type": "server_list", "servers": servers if isinstance(servers, list) else []})

    async def check_update(self):
        """The update check after a hello: an 'update' message when GitHub has a newer version (updates.py); offline or
        up to date: nothing."""
        try:
            r = await asyncio.get_running_loop().run_in_executor(
                self.s.ui_pool, updatesmod.check, updatesmod.local_version(), self.s.net)
        except Exception as e:          # never a reason to drop the connection
            log.debug("update check: %s: %s", type(e).__name__, e)
            return
        if r:
            import selfupdate
            b = selfupdate.blocked()
            if b and not updatesmod.newer(r["latest"], b["version"]):
                # (Windows would not start that version: offered again, it would be downloaded and blocked again)
                log.info("update %s not offered: Windows blocked it (%s)", r["latest"], b["by"] or "?")
                return
            log.info("update available: %s -> %s (%s)", r["current"], r["latest"], r["url"])
            self.send({"type": "update", **r, "checkedDownload": True})

    async def update_now(self, expected_version):
        """The update notice's "Update now": the version the notice showed (expected_version, from the mod's update_now)
        downloaded beside this app and checked (selfupdate.download), with update_status {state: progress | ready |
        error, text, done, total, offerVersion}. A release that is no longer that version downloads nothing
        (reason offer_changed, and the notice is offered the current one); a request without a version (a mod older
        than this app: the launcher's --keep-mod, or a game that kept its old Lua) downloads nothing either: the
        player was shown a version this server cannot know (Codex r1 P2-7 on #1484)."""
        import selfupdate
        if expected_version is None:
            self.send({"type": "update_status", "state": "error", "text": UPDATE_MOD_TOO_OLD, "reason": "mod_too_old"})
            return
        if not isinstance(expected_version, str) or not updatesmod.parse(expected_version):
            self.send({"type": "update_status", "state": "error", "text": selfupdate.OFFER_CHANGED,
                       "reason": "offer_changed",
                       **({"offerVersion": expected_version} if isinstance(expected_version, str) else {})})
            await self.check_update()
            return
        loop = asyncio.get_running_loop()
        last = [0.0]

        def status(state, text, **fields):
            self.send({"type": "update_status", "state": state, "text": text, "offerVersion": expected_version,
                       **fields})

        def progress(done, total):
            now = time.monotonic()
            if now - last[0] >= 0.5:
                last[0] = now
                loop.call_soon_threadsafe(self.send, {"type": "update_status", "state": "progress", "done": done,
                                                      "total": total, "text": "Downloading the update...",
                                                      "offerVersion": expected_version})
        status("progress", "Asking GitHub...", done=0, total=0)
        try:
            version, path = await loop.run_in_executor(
                self.s.ui_pool, lambda: selfupdate.download(self.s.net, updatesmod.local_version(), None, progress,
                                                            expected_version=expected_version))
        except selfupdate.UpdateOfferChanged as e:
            log.info("update now: %s is no longer the latest release", expected_version)
            status("error", str(e), reason="offer_changed")
            await self.check_update()
            return
        except selfupdate.UpdateError as e:
            log.info("update now: %s", e)
            status("error", str(e))
            return
        except Exception as e:          # never a reason to drop the connection
            log.warning("update now: %s: %s", type(e).__name__, e)
            status("error", f"{type(e).__name__}: {e}"[:200])
            return
        log.info("update now: %s downloaded to %s", version, path)
        mine = selfupdate.packaged_path()
        if mine and os.path.realpath(mine) == os.path.realpath(path):    # (Linux: the AppImage itself was replaced)
            text = (f"BeamNG.Earth {version} is installed in {os.path.basename(path)}. Close the game and start "
                    f"BeamNG.Earth again to use it.")
        else:
            text = (f"BeamNG.Earth {version} is downloaded. Close the game: the next time you start "
                    f"BeamNG.Earth it starts {os.path.basename(path)}.")
        status("ready", text, version=version)

    async def addons_list(self, refresh=False):
        """The Add-ons page's list: 'addons' {addons: [card...], error?} (addons.Addons.cards)."""
        try:
            # (the loop's own pool, not ui_pool: GitHub can take seconds, the map's tiles must not wait behind it)
            cards = await asyncio.get_running_loop().run_in_executor(None, self.s.addons().cards, refresh)
            self.send({"type": "addons", "addons": cards})
        except Exception as e:          # never a reason to drop the connection
            log.warning("add-ons: list: %s: %s", type(e).__name__, e)
            self.send({"type": "addons", "addons": [], "error": f"{type(e).__name__}: {e}"[:200]})

    async def addon_detail(self, aid, refresh=False):
        """One add-on's page: 'addon_detail' {id, card, readme, readmeLinks, releases, error} (addons.Addons.detail)."""
        if not isinstance(aid, str):
            return
        try:
            d = await asyncio.get_running_loop().run_in_executor(None, self.s.addons().detail, aid, refresh)
        except Exception as e:
            log.info("add-ons: detail %r: %s: %s", aid, type(e).__name__, e)
            d = {"id": aid, "readme": "", "readmeLinks": [], "releases": [], "error": str(e)[:200]}
        self.send({"type": "addon_detail", **d})

    async def addon_install(self, aid, consent, mp, offer=None):
        """Install / Update: the release downloaded into the mods folder and checked (addons.Addons.stage), with
        addon_status {id, state: progress | ready | error, text, done, total}; then addon_apply for the mod, which hands
        it to the game's mod manager."""
        if not isinstance(aid, str):
            return
        loop = asyncio.get_running_loop()
        last = [0.0]

        def progress(done, total, text=None):
            now = time.monotonic()
            if text:                    # (a question's window opens: said at once)
                loop.call_soon_threadsafe(self.send, {"type": "addon_status", "id": aid, "state": "progress",
                                                      "done": 0, "total": 0, "text": text})
            elif now - last[0] >= 0.5:
                last[0] = now
                loop.call_soon_threadsafe(self.send, {"type": "addon_status", "id": aid, "state": "progress",
                                                      "done": done, "total": total, "text": "Downloading..."})
        self.send({"type": "addon_status", "id": aid, "state": "progress", "done": 0, "total": 0,
                   "text": "Asking GitHub..."})
        import addons as addonsmod
        try:
            apply = await loop.run_in_executor(None, lambda: self.s.addons().stage(aid, consent, mp, progress, offer))
        except addonsmod.AddonError as e:
            log.info("add-ons: install %s: %s", aid, e)
            self.send({"type": "addon_status", "id": aid, "state": "error", "text": str(e)})
            if isinstance(e, addonsmod.OfferError):
                await self.addons_list()        # (the page shows what is offered now)
            return
        except Exception as e:
            log.warning("add-ons: install %s: %s: %s", aid, type(e).__name__, e)
            self.send({"type": "addon_status", "id": aid, "state": "error", "text": f"{type(e).__name__}: {e}"[:200]})
            return
        if apply is None:               # (a program beside the game: installed by the server itself)
            self.send({"type": "addon_status", "id": aid, "state": "done", "text": "Installed. Press Start to run it."})
            await self.addons_list()
            return
        self.send({"type": "addon_status", "id": aid, "state": "ready", "text": "Downloaded and checked: installing..."})
        self.send(apply)

    async def addon_add(self, text):
        """Add from GitHub: the pasted repository put on the local list (addons.Addons.add_repo), with
        addon_added {ok, id | error}, then the list again."""
        import addons as addonsmod
        try:
            aid = await asyncio.get_running_loop().run_in_executor(None, self.s.addons().add_repo, text)
            self.send({"type": "addon_added", "ok": True, "id": aid})
        except addonsmod.AddonError as e:
            self.send({"type": "addon_added", "ok": False, "error": str(e)})
        except Exception as e:
            log.warning("add-ons: add %r: %s: %s", text, type(e).__name__, e)
            self.send({"type": "addon_added", "ok": False, "error": f"{type(e).__name__}: {e}"[:200]})
        await self.addons_list()

    async def addon_options(self, aid, values):
        """An add-on's Options tab saved (addons.Addons.set_options: checked, kept; a running program restarted with
        them), with addon_status, then the list again."""
        import addons as addonsmod
        if not isinstance(aid, str):
            return
        try:
            again = await asyncio.get_running_loop().run_in_executor(None, self.s.addons().set_options, aid, values)
            self.send({"type": "addon_status", "id": aid, "state": "done",
                       "text": "Saved; restarted with them." if again else "Saved."})
        except addonsmod.AddonError as e:
            self.send({"type": "addon_status", "id": aid, "state": "error", "text": str(e)})
        except Exception as e:
            log.warning("add-ons: options %s: %s: %s", aid, type(e).__name__, e)
            self.send({"type": "addon_status", "id": aid, "state": "error", "text": f"{type(e).__name__}: {e}"[:200]})
        await self.addons_list()

    async def addon_forget(self, aid):
        """An add-on the player added taken off the list (addons.Addons.forget)."""
        import addons as addonsmod
        if not isinstance(aid, str):
            return
        try:
            await asyncio.get_running_loop().run_in_executor(None, self.s.addons().forget, aid)
        except addonsmod.AddonError as e:
            self.send({"type": "addon_status", "id": aid, "state": "error", "text": str(e)})
        await self.addons_list()

    async def addon_run(self, aid, op):
        """A program beside the game (kind companion): Start / Stop / Remove / autostart_on / autostart_off
        (addons.Addons.run_op), with addon_status, then the list again."""
        if not isinstance(aid, str) or op not in ("start", "stop", "uninstall", "autostart_on", "autostart_off"):
            return
        import addons as addonsmod
        loop = asyncio.get_running_loop()

        def progress(done, total, text):    # (Start: a question's window opens)
            loop.call_soon_threadsafe(self.send, {"type": "addon_status", "id": aid, "state": "progress",
                                                  "done": done, "total": total, "text": text})
        try:
            await loop.run_in_executor(None, self.s.addons().run_op, aid, op, progress)
            text = {"start": "Running.", "stop": "Stopped.", "uninstall": "Removed.", "autostart_on":
                    "Starts with BeamNG.Earth.", "autostart_off": "Starts only when you press Start."}[op]
            self.send({"type": "addon_status", "id": aid, "state": "done", "text": text})
        except addonsmod.AddonError as e:
            self.send({"type": "addon_status", "id": aid, "state": "error", "text": str(e)})
        except Exception as e:
            log.warning("add-ons: %s %s: %s: %s", op, aid, type(e).__name__, e)
            self.send({"type": "addon_status", "id": aid, "state": "error", "text": f"{type(e).__name__}: {e}"[:200]})
        await self.addons_list()

    async def addon_applied(self, aid, op, ok, error):
        """The mod's answer after the game's mod manager installed / updated / enabled / disabled / removed the add-on:
        logged (addons.Addons.applied), then the list again."""
        if not isinstance(aid, str) or op not in ("install", "update", "uninstall", "enable", "disable"):
            return
        try:
            self.s.addons().applied(aid, op, ok, error if isinstance(error, str) else "")
        except Exception as e:
            log.info("add-ons: applied %r: %s", aid, e)
        await self.addons_list()

    async def place_previews(self, msg):
        """{"places": [{"key", "lat", "lon"}]} -> place_previews_ready {"keys"}: each place's picture for the level
        select, written into the game's user folder (placepreview.write) when the server has imagery."""
        items = [(p.get("key"), p.get("lat"), p.get("lon")) for p in (msg.get("places") or []) if isinstance(p, dict)]
        if not items or self.s.imagery is None:
            return
        try:
            keys = await asyncio.get_running_loop().run_in_executor(
                self.s.ui_pool, placepreviewmod.write, self.s.imagery, self.s.user_dir, items[:PLACE_PREVIEWS_MAX])
        except Exception as e:
            log.warning("place previews: %s: %s", type(e).__name__, e)
            return
        self.send({"type": "place_previews_ready", "keys": keys})

    async def random_place(self, msg):
        """{"id"} -> random_place_result {"id", "lat", "lon", "name"} on a road near a random town (randomplace.pick),
        or without lat / lon when none was found (the mod then starts where it would have)."""
        out = {"type": "random_place_result", "id": msg.get("id")}
        md = getattr(self.s, "mapdata", None)
        if md is not None:
            try:
                got = await asyncio.get_running_loop().run_in_executor(self.s.ui_pool, randomplacemod.pick, md)
            except Exception as e:
                log.warning("random place: %s: %s", type(e).__name__, e)
                got = None
            if got is not None:
                out["lat"], out["lon"], out["name"] = got
                log.info("random place: %s (%.5f, %.5f)", got[2], got[0], got[1])
        self.send(out)

    async def report_context(self, msg):
        """report_context: reportsend.context in a thread; report_context_done {folder, ok} tells the mod."""
        import reportsend
        loop = asyncio.get_running_loop()
        try:
            ok = await loop.run_in_executor(None, reportsend.context, self.s, self, msg,
                                            updatesmod.local_version() or SERVER_VERSION, SERVER_VERSION)
        except Exception as e:          # (a report without the server's part; never a reason for the server to fail)
            log.warning("report context: %s: %s", type(e).__name__, e)
            ok = False
        self.send({"type": "report_context_done", "folder": msg.get("folder"), "ok": bool(ok)})

    async def report_saved(self, msg):
        import reportsend
        path = reportsend.folder(self.s.user_dir, msg.get("folder"))
        if path is None:
            return
        try:
            await asyncio.get_running_loop().run_in_executor(None, reportsend.scrub_saved, path,
                                                             reportsend.user_names())
        except Exception as e:
            log.warning("report scrub: %s: %s", type(e).__name__, e)

    async def where(self, msg):
        """The status bar's location {"id", "lat", "lon", "online"} -> where_result {"id", "street", "place", "region",
        "country"}: the street from the cached map cells (never waits for a download), the town, state and country from
        our own copy of Overture's divisions (placenames.py; GitHub #602: no outside geocoder is asked), only when
        "online" (the mod's setting, and the place due: moved ~1.5 km or 2 min). A region not on disk yet is fetched at
        low priority after the answer: its place parts come in a second where_result once they are there."""
        try:
            lat, lon = float(msg["lat"]), float(msg["lon"])
        except (KeyError, TypeError, ValueError):
            return
        out = {"type": "where_result", "id": msg.get("id"), "street": ""}
        loop = asyncio.get_running_loop()
        if self.s.surface is not None:
            def street():
                layers, _ = self.s.surface.roads(lat, lon)
                return geocodemod.nearest_street(layers, lat, lon, routes=self.s.surface.road_routes(lat, lon))
            try:
                out["street"] = await loop.run_in_executor(self.s.ui_pool, street)
            except Exception as e:      # a cell being written, an odd feature: no street this time
                log.debug("where: street: %s: %s", type(e).__name__, e)
        if msg.get("online"):
            self._where_seq = seq = getattr(self, "_where_seq", 0) + 1
            pn = self.s.place_names()
            try:
                if await loop.run_in_executor(self.s.place_pool, pn.ready, lat, lon):
                    out.update(await loop.run_in_executor(self.s.place_pool, pn.lookup, lat, lon))
                else:
                    self.spawn(self._where_place_later(dict(out), lat, lon, seq))
            except Exception as e:      # a damaged cell file, odd data: the bar shows the street alone
                log.debug("where: place: %s: %s", type(e).__name__, e)
        self.send(out)

    def on_map_focus(self, msg):
        """map_focus {anchorId, x, y, eye, seconds}: the 3D map's flight ends at (x, y) with the eye that high; until
        then the far field is built there (on_pose) and at once now."""
        try:
            aid, x, y = int(msg["anchorId"]), float(msg["x"]), float(msg["y"])
            eye, secs = float(msg.get("eye") or 2000.0), min(10.0, float(msg.get("seconds") or 5.0))
        except (KeyError, TypeError, ValueError):
            return
        if not all(math.isfinite(v) for v in (x, y, eye, secs)) or math.hypot(x, y) > MAP_FOCUS_MAX_M:
            return          # (far from the origin: a rebase there is on its way, its own anchor's hint follows)
        self.focus_hint = (aid, x, y, max(0.0, eye), time.monotonic() + max(0.5, secs))
        if aid == self.active:
            self.view_at, self.eye = (x, y), max(0.0, eye)
            self.update_far()

    def _map_label_rows(self, lat, lon, zoom, radius, fetch):
        """maplabels' rows for the view (worker thread): (rows, complete). Without fetch only the cells on disk;
        complete is False when some were missing (fetch=True then asks for them as background jobs)."""
        rows = maplabelsmod.world_labels(lat, lon, zoom, radius)
        complete = True
        if zoom >= 7.5:
            towns = self.s.place_names().labels(lat, lon, min(radius, placenamesmod.LABELS_RADIUS_MAX_M),
                                                fetch=fetch)
            rows += maplabelsmod.town_labels(towns, rows)
        md = self.s.mapdata
        for layer, z0, r in (("hoods", maplabelsmod.HOOD_MIN_Z, maplabelsmod.HOOD_RADIUS_M),
                             ("roads", maplabelsmod.STREET_MIN_Z, maplabelsmod.STREET_RADIUS_M),
                             ("places", maplabelsmod.POI_MIN_Z, maplabelsmod.POI_RADIUS_M)):
            if md is None or zoom < z0:
                continue
            cells = []
            for k in maplabelsmod.near_cells(lat, lon, min(r, radius)):
                if md.has(k, layer) or fetch:
                    try:
                        cells.append(md.cell(k, layers=(layer,), kind="background").layers.get(layer))
                    except mapdatamod.DEFERRED:
                        complete = False
                else:
                    complete = False
            r = min(r, radius)
            rows += (maplabelsmod.street_labels(cells, lat, lon, zoom, r) if layer == "roads"
                     else maplabelsmod.hood_labels(cells, lat, lon, r) if layer == "hoods"
                     else maplabelsmod.poi_labels(cells, lat, lon, r))
        return maplabelsmod.written(rows), complete

    async def map_labels(self, msg):
        """The 3D map's labels {"id", "lat", "lon", "zoom", "radius"} -> map_labels_result {"id", "rows": [[kind, text,
        lat, lon, min zoom, max zoom, rank, extra, bearing], ...]} (maplabels.py). The cells on disk answer at once;
        when some are missing they are fetched as background jobs and a second answer follows, unless a newer request
        came meanwhile."""
        try:
            lat, lon = float(msg["lat"]), float(msg["lon"])
            zoom, radius = float(msg.get("zoom") or 10.0), float(msg.get("radius") or 20000.0)
        except (KeyError, TypeError, ValueError):
            return
        if not (math.isfinite(lat) and math.isfinite(lon) and math.isfinite(zoom) and math.isfinite(radius)):
            return
        self._map_labels_seq = seq = getattr(self, "_map_labels_seq", 0) + 1
        loop = asyncio.get_running_loop()
        try:
            rows, complete = await loop.run_in_executor(self.s.place_pool, self._map_label_rows, lat, lon, zoom,
                                                        radius, False)
        except Exception as e:
            log.info("map labels: %s: %s", type(e).__name__, e)
            return
        self.send({"type": "map_labels_result", "id": msg.get("id"), "rows": rows})
        for _ in range(WHERE_PLACE_TRIES):
            if complete or getattr(self, "_map_labels_seq", 0) != seq:
                return
            try:
                rows, complete = await loop.run_in_executor(self.s.place_pool, self._map_label_rows, lat, lon, zoom,
                                                            radius, True)
            except mapdatamod.DEFERRED:
                await asyncio.sleep(WHERE_PLACE_RETRY_S)
                continue
            except Exception as e:
                (log.debug if isinstance(e, netfetch.FetchError) else log.info)("map labels: %s: %s",
                                                                                  type(e).__name__, e)
                return
            if getattr(self, "_map_labels_seq", 0) == seq:
                self.send({"type": "map_labels_result", "id": msg.get("id"), "rows": rows})
            if not complete:
                await asyncio.sleep(WHERE_PLACE_RETRY_S)

    def _place_rows(self, req, fetch):
        """places.py's rows for an API request (worker thread): (places keyed, buildings, complete). Without fetch only
        the cells on disk; complete is False when some were missing (fetch=True then asks for them as background jobs,
        as _map_label_rows does). A cachedOnly request never fetches, whatever it is asked for, and starts incomplete
        where its reach was cut back to placesmod.CACHED_CELLS_MAX cells (the cells past it were not read either)."""
        md = self.s.mapdata
        lat, lon = req["lat"], req["lon"]
        fetch = fetch and not req["cached_only"]
        complete = not req["truncated"]
        layers = (("places", req["radius"]),)
        if req["buildings"]:
            layers += (("buildings", min(req["radius"], placesmod.BUILDINGS_RADIUS_MAX_M)),)
        got = {}
        state = {"complete": True}         # (the unkept reads' own: set as place_rows walks them)
        if req["cached_only"]:
            # (up to CACHED_CELLS_MAX cells: each read when place_rows comes to it and dropped after, none kept in
            # mapdata's MEM_MB, so a wide search neither holds every layer at once nor pushes the road tiles' layers
            # out: MapData.layer_unkept)
            def unkept(keys):
                for k in keys:
                    if not md.has(k, "places"):
                        state["complete"] = False
                        continue
                    try:
                        yield md.layer_unkept(k, "places")
                    except mapdatamod.DEFERRED:
                        state["complete"] = False
            got["places"] = unkept(placesmod.near_cells(lat, lon, req["radius"]))
            layers = layers[1:]
        for layer, r in layers:
            cells = []
            for k in placesmod.near_cells(lat, lon, r):
                if md.has(k, layer) or fetch:
                    try:
                        cells.append(md.cell(k, layers=(layer,), kind="background").layers.get(layer))
                    except mapdatamod.DEFERRED:
                        complete = False
                else:
                    complete = False
            got[layer] = cells
        keyed = placesmod.place_rows(got["places"], lat, lon, req["radius"], placesmod.matcher(req["categories"]),
                                     req["min_conf"])
        blds = placesmod.building_rows(got["buildings"], lat, lon, req["radius"]) if req["buildings"] else None
        return keyed, blds, complete and state["complete"]

    async def places(self, msg):
        """The modding API's places {"id", "lat", "lon", "radius", "categories", "limit", "cursor", "buildings",
        "minConfidence", "cachedOnly"} -> places_result {"id", "places", "buildings", "complete", "pending", "next",
        "truncated", "error"}
        (places.py; api.places in the mod). The cells on disk answer at once; when some are missing they are fetched
        as background jobs (never ahead of the world's own downloads) and one more answer follows once they came
        (or after PLACES_TRIES, still incomplete); "pending" says whether another answer is still to come. Its own
        count of follow-ups, never _map_labels_seq (an add-on's request must not cancel the map's labels, nor the
        other way round), and no request cancels another's (two add-ons may ask at once); at most PLACES_FOLLOWUPS
        at a time, past them an incomplete answer is the last. A cachedOnly request has none of that: one answer from
        the cells on disk, complete or not, nothing fetched for it and nothing pending."""
        rid = msg.get("id")
        req, why = placesmod.request(msg)
        if req is None:
            self.send({"type": "places_result", "id": rid, "places": [], "complete": False, "pending": False,
                       "error": why})
            return
        if self.s.mapdata is None:
            self.send({"type": "places_result", "id": rid, "places": [], "complete": False, "pending": False,
                       "error": "no map data (BeamNG.Earth's roads are off)"})
            return
        loop = asyncio.get_running_loop()
        pool = self.s.api_pool

        def answer(keyed, blds, complete, pending, error=None):
            rows, nxt = placesmod.page(keyed, req["cursor"], req["limit"])
            out = {"type": "places_result", "id": rid, "places": rows, "complete": complete, "pending": pending}
            if blds is not None:
                out["buildings"] = blds
            if nxt is not None:
                out["next"] = nxt
            if req["truncated"]:
                out["truncated"] = True
            if error:
                out["error"] = error
            self.send(out)

        try:
            keyed, blds, complete = await loop.run_in_executor(pool, self._place_rows, req, False)
        except Exception as e:
            log.info("places: %s: %s", type(e).__name__, e)
            self.send({"type": "places_result", "id": rid, "places": [], "complete": False, "pending": False,
                       "error": f"{type(e).__name__}"})
            return
        busy = getattr(self, "_places_followups", 0)
        # (a cachedOnly answer is the last one either way: nothing is fetched for it, so nothing would come)
        follow = not complete and not req["cached_only"] and busy < PLACES_FOLLOWUPS
        answer(keyed, blds, complete, follow)
        if not follow:
            return
        self._places_followups = busy + 1
        try:
            for attempt in range(PLACES_TRIES):
                last = attempt == PLACES_TRIES - 1
                try:
                    keyed, blds, complete = await loop.run_in_executor(pool, self._place_rows, req, True)
                except mapdatamod.DEFERRED:
                    if last:
                        answer(keyed, blds, False, False)
                        return
                    await asyncio.sleep(WHERE_PLACE_RETRY_S)
                    continue
                except Exception as e:
                    (log.debug if isinstance(e, netfetch.FetchError) else log.info)("places: %s: %s",
                                                                                    type(e).__name__, e)
                    answer(keyed, blds, False, False, type(e).__name__)
                    return
                if complete or last:
                    answer(keyed, blds, complete, False)
                    return
                await asyncio.sleep(WHERE_PLACE_RETRY_S)
        finally:
            self._places_followups = getattr(self, "_places_followups", 1) - 1

    def _town_rows(self, lat, lon, radius, limit):
        """api.towns' rows (worker thread): ([[name, lat, lon, class, population, dist m], ...] the largest first,
        complete). Only the regions on disk or in memory (placenames.labels without fetch: the status bar fetches the
        player's own); complete is False when some were missing."""
        pn = self.s.place_names()
        rows = pn.labels(lat, lon, radius, limit=limit)
        complete = all(os.path.exists(pn.path(k)) for k in placenamesmod.cells_for(lat, lon, radius))
        if not rows:
            return [], complete
        d = placenamesmod._dist_km(lat, lon, [r[1] for r in rows], [r[2] for r in rows]) * 1000.0
        return [[r[0], round(r[1], 6), round(r[2], 6), r[3], int(r[4]) if math.isfinite(r[4]) else 0,
                 round(float(m), 1)] for r, m in zip(rows, d)], complete

    async def towns(self, msg):
        """The modding API's towns {"id", "lat", "lon", "radius", "limit"} -> towns_result {"id", "towns": [[name,
        lat, lon, class, population, dist m], ...], "complete", "error"?} (placenames.labels, the 3D map's town
        labels; api.towns in the mod). One answer from the regions the app has; it fetches none for this."""
        rid = msg.get("id")
        try:
            lat, lon = float(msg["lat"]), float(msg["lon"])
            radius = float(msg.get("radius") or TOWNS_RADIUS_DEFAULT_M)
            limit = int(msg.get("limit") or TOWNS_LIMIT_DEFAULT)
        except (KeyError, TypeError, ValueError):
            self.send({"type": "towns_result", "id": rid, "towns": [], "complete": False, "error": "bad request"})
            return
        if not (math.isfinite(lat) and math.isfinite(lon) and math.isfinite(radius)
                and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            self.send({"type": "towns_result", "id": rid, "towns": [], "complete": False, "error": "bad coordinates"})
            return
        radius = max(1000.0, min(radius, placenamesmod.LABELS_RADIUS_MAX_M))
        limit = max(1, min(limit, placenamesmod.LABELS_MAX))
        try:
            rows, complete = await asyncio.get_running_loop().run_in_executor(
                self.s.place_pool, self._town_rows, lat, lon, radius, limit)
        except Exception as e:          # a damaged cell file, odd data: none, and why
            log.info("towns: %s: %s", type(e).__name__, e)
            self.send({"type": "towns_result", "id": rid, "towns": [], "complete": False, "error": type(e).__name__})
            return
        self.send({"type": "towns_result", "id": rid, "towns": rows, "complete": complete})

    def _place_lookup(self):
        """The place details' lookup over the places archive's tiles on disk (placedetails.py), made once; None
        without map data or when the cells come from parquet (no tiles to read the details back from)."""
        md = self.s.mapdata
        pmt = getattr(md, "pmtiles", None) if md is not None else None
        if pmt is None:
            return None
        lk = getattr(self.s, "_place_lookup", None)
        if lk is None or lk[0] is not pmt:      # (a new reader: a new release; the lookup keys its tiles by it too)
            arch = pmt.archive("places")
            lk = self.s._place_lookup = (pmt, placedetailsmod.Lookup(
                functools.partial(placedetailsmod.tile_on_disk, arch), release=lambda: getattr(pmt, "release", "")))
        return lk[1]

    async def place_details(self, msg):
        """The modding API's place details {"id", "places": [{"id", "lat", "lon"}]} -> place_details_result {"id",
        "details", "missing", "error"} (placedetails.py; api.placeDetails in the mod): the address, phones,
        websites, socials, brand and category path of places an add-on got from api.places, read back from the
        place tiles on disk. One answer, nothing fetched for it."""
        rid = placedetailsmod.request_id(msg)
        if rid is None:                 # no integer id to answer to: the protocol's reply could not be matched
            log.info("place_details: no integer request id: dropped")
            return
        wanted, why = placedetailsmod.request(msg)
        if wanted is None:
            self.send({"type": "place_details_result", "id": rid, "details": [], "missing": [], "error": why})
            return
        lookup = self._place_lookup()
        if lookup is None:
            self.send({"type": "place_details_result", "id": rid, "details": [], "missing": [w[0] for w in wanted],
                       "error": "no place tiles (BeamNG.Earth's roads are off, or BNGE_MAP_SOURCE=parquet)"})
            return
        try:
            found, missing = await asyncio.get_running_loop().run_in_executor(self.s.details_pool, lookup.find, wanted)
        except Exception as e:
            log.info("place_details: %s: %s", type(e).__name__, e)
            self.send({"type": "place_details_result", "id": rid, "details": [], "missing": [w[0] for w in wanted],
                       "error": f"{type(e).__name__}"})
            return
        self.send({"type": "place_details_result", "id": rid, "details": found, "missing": missing})

    async def place_photos(self, msg):
        """The modding API's place photos {"id", "places": [{"id", "lat", "lon", "name"}], "mapillaryToken"} ->
        place_photos_result {"id", "photos", "missing", "error"} (placephotos.py; api.placePhotos in the mod): a photo
        of each place (Wikimedia Commons by name, else Mapillary's street-level one with the player's token) as a
        JPEG under the session root's photos/ (the UI shows it by its /temp path), with its credit. Nothing while the
        player's saved settings do not allow photos (checked here, and again before every request to a photo
        service); at most placephotos.JOBS_MAX batches at once. The token goes into Mapillary's request header, and
        nowhere else."""
        wanted, token = placephotosmod.request(msg)
        msg.pop("mapillaryToken", None)         # (not kept in the message)
        rid = placedetailsmod.request_id(msg)
        if rid is None:
            log.info("place_photos: no integer request id: dropped")
            return

        def answer(photos, missing, error=None):
            self.send({"type": "place_photos_result", "id": rid, "photos": photos, "missing": missing,
                       **({"error": error} if error else {})})

        def allow():
            return placephotosmod.allowed(self.s.user_dir)
        if wanted is None:
            answer([], [], token)
            return
        ids = [w[0] for w in wanted]
        if not allow():
            answer([], ids, placephotosmod.PHOTOS_OFF)
            return
        if not self.s.photo_jobs.take(self):
            answer([], ids, placephotosmod.BUSY)
            return
        job = placephotosmod.Job(allow)
        try:
            if self.s.photo_lookups is None:
                net = placephotosmod.PhotoNet(offline=self.s.net.offline_flag)
                self.s.photo_lookups = (placephotosmod.Photos(net, self.s.root),
                                        ThreadPoolExecutor(1, thread_name_prefix="api-photos"))
            photos, pool = self.s.photo_lookups
            try:
                found, missing, error = await asyncio.get_running_loop().run_in_executor(
                    pool, photos.find, wanted, token, job)
            except Exception as e:
                log.info("place_photos: %s", type(e).__name__)
                answer([], ids, type(e).__name__)
                return
            answer(found, missing, error)
        finally:
            job.stop()                  # (the connection closed: spawn's task is cancelled, and the thread stops too)
            self.s.photo_jobs.give(self)

    async def ground(self, msg):
        """The modding API's ground heights {"id", "anchorId", "pts": [x, y, ...]} (game coordinates of that anchor's
        frame) -> ground_result {"id", "anchorId", "z": [m or false, ...], "error"?}: the land's height there in the
        same frame (false for a point with no elevation or a bad coordinate: not finite, or GROUND_COORD_MAX or more
        from the origin), from the DEM at a zoom set by the point's distance from the origin alone, so a point's
        height does not depend on which far tiles happen to be loaded. The mod's ground.lua asks for the 16 m lattice
        corners a mod's getTerrainHeight / getSurfaceHeightBelow / api.groundHeight needs past the terrain block.
        At most GROUND_TASKS of these run at once per connection (the rest wait here, not in the shared pool)."""
        rid, aid = msg.get("id"), msg.get("anchorId")
        pts = msg.get("pts")
        if not isinstance(pts, list) or len(pts) % 2 or len(pts) > 2 * GROUND_POINTS_MAX:
            self.send({"type": "ground_result", "id": rid, "anchorId": aid, "z": [],
                       "error": "bad request" if not isinstance(pts, list) else "bad points"})
            return
        anchor = self.s.anchors.get(aid) if isinstance(aid, int) else None
        if anchor is None or self.s.dem is None:
            self.send({"type": "ground_result", "id": rid, "anchorId": aid, "z": [],
                       "error": "no such anchor" if anchor is None else "no elevation data"})
            return
        vals = []
        for v in pts:                   # (a bad coordinate spoils its own point only)
            f = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else math.nan
            vals.append(f if math.isfinite(f) and abs(f) < GROUND_COORD_MAX else math.nan)
        sem = getattr(self, "_ground_sem", None)
        if sem is None:
            sem = self._ground_sem = asyncio.Semaphore(GROUND_TASKS)
        async with sem:
            try:
                z = await asyncio.get_running_loop().run_in_executor(self.s.ui_pool, self._ground_heights, anchor,
                                                                     vals[0::2], vals[1::2])
            except Exception as e:      # a damaged DEM tile, offline for an uncached one: none, and why
                log.info("ground heights: %s: %s", type(e).__name__, e)
                self.send({"type": "ground_result", "id": rid, "anchorId": aid, "z": [], "error": type(e).__name__})
                return
        self.send({"type": "ground_result", "id": rid, "anchorId": aid, "z": z})

    def _ground_heights(self, anchor, xs, ys):
        """(ground) z in anchor's frame at the plane points (xs, ys; NaN: a bad one): [m or False]. The DEM zoom is
        the one whose pixels are about the point's distance from the origin / GROUND_FAR_PX_DIV (at least
        GROUND_FAR_PX_MIN m, no finer than the anchor's terrain zoom): the far tiles' own scale. Blocking."""
        xs, ys = np.asarray(xs, np.float64), np.asarray(ys, np.float64)
        good = np.isfinite(xs) & np.isfinite(ys)
        out = [False] * len(xs)
        if not good.any():
            return out
        gx, gy = xs[good], ys[good]
        lat, lon, _ = anchor.frame.enu_to_geodetic(gx, gy, 0.0)
        lat, lon = np.atleast_1d(np.asarray(lat, np.float64)), np.atleast_1d(np.asarray(lon, np.float64))
        zooms = np.array([min(anchor.hm_zoom, demmod.zoom_for(
            float(la), max(GROUND_FAR_PX_MIN, math.hypot(x, y) / GROUND_FAR_PX_DIV))) for la, x, y in zip(lat, gx, gy)],
            np.int64)
        h = np.full(len(gx), np.nan)
        for zoom in sorted(set(zooms.tolist())):
            m = zooms == zoom
            h[m] = np.asarray(self.s.dem.sample(lat[m], lon[m], int(zoom)), np.float64)
        _, _, z = anchor.frame.geodetic_to_enu(lat, lon, np.where(np.isfinite(h), h, 0.0))
        z = np.atleast_1d(np.asarray(z, np.float64))
        for k, idx in enumerate(np.flatnonzero(good)):      # (false, not null: JSON arrays keep it in place)
            out[int(idx)] = round(float(z[k]), 2) if math.isfinite(h[k]) else False
        return out

    async def _where_place_later(self, out, lat, lon, seq):
        """where()'s place parts for a region not on disk yet: fetched as a background job (netfetch "background":
        never ahead of the world's own downloads), asked again every WHERE_PLACE_RETRY_S while Overture's hosts are
        busy, sent in a where_result of their own unless the player asked for another place meanwhile."""
        loop = asyncio.get_running_loop()
        pn = self.s.place_names()
        for _ in range(WHERE_PLACE_TRIES):
            if getattr(self, "_where_seq", 0) != seq:
                return
            try:
                place = await loop.run_in_executor(self.s.place_pool, pn.lookup, lat, lon, "background")
            except mapdatamod.DEFERRED as e:     # busy (the world's downloads first), rate limited: later
                log.debug("where: place names deferred: %s: %s", type(e).__name__, e)
                await asyncio.sleep(WHERE_PLACE_RETRY_S)
                continue
            except Exception as e:      # offline, the data unreadable: the bar shows the street alone
                (log.debug if isinstance(e, netfetch.FetchError) else log.info)(
                    "where: place names: %s: %s", type(e).__name__, e)
                return
            if getattr(self, "_where_seq", 0) == seq:
                out.update(place)
                self.send(out)
            return

    async def geocode(self, msg):
        """The map's search {"id", "q", "lat"?, "lon"?, "full"?} -> geocode_result {"id", "results": [...], "error"?}."""
        q = str(msg.get("q") or "")[:200]
        lat, lon = msg.get("lat"), msg.get("lon")
        out = {"type": "geocode_result", "id": msg.get("id"), "results": []}
        try:
            out["results"] = await asyncio.get_running_loop().run_in_executor(
                self.s.search_pool, geocodemod.search, q, lat, lon, self.s.net,
                self.s.country_at(lat, lon) if lat is not None and lon is not None else None, bool(msg.get("full")))
        except Exception as e:          # offline, rate limited, refused, a bad answer: the map says which (GitHub #602)
            out["error"] = f"{type(e).__name__}: {e}"[:200]
            out["text"] = geocodemod.error_text(e)
            if out["text"] != getattr(self.s, "_geocode_said", None):     # once per change, not per keystroke
                self.s._geocode_said = out["text"]
                log.warning("address search: %s (%s)", out["text"], out["error"])
        else:
            self.s._geocode_said = None
        log.debug("geocode %r: %d results%s", q, len(out["results"]), (" (" + out["error"] + ")") if "error" in out else "")
        self.send(out)

    async def air_traffic(self, msg):
        """Live air traffic {"id", "lat", "lon", "rangeNm", "routes"} -> air_traffic_result {"id", "ok", "src",
        "credit", "srvNow", "ac": [rows], "error"?} (airtraffic.answer in its own small pool: network waits there never
        hold a build's or the search's threads). Only the mod's own switch sends these."""
        try:
            out = await asyncio.get_running_loop().run_in_executor(
                airtrafficmod.POOL, airtrafficmod.answer, self.s.airtraffic, self.s.airroutes, msg)
        except Exception as e:          # (answer catches the network's errors; anything else is a bug: said once)
            out = {"type": "air_traffic_result", "id": msg.get("id"), "ok": False,
                   "error": f"{type(e).__name__}: {e}"[:200]}
        err = None if out.get("ok") else out.get("error")
        if err != getattr(self.s, "_airtraffic_said", None):     # once per change, not every 15 s
            self.s._airtraffic_said = err
            if err:
                log.info("air traffic: %s", err)
        self.send(out)

    async def bus_lines(self, msg):
        """The bus lines near the player, when they press Find lines here {"id", "lat", "lon"} -> bus_lines_result {"id",
        "lines": [...], "attribution", "error"?, "reason"?} (buslines.near: at most one Overpass request, in the search
        pool; reason: buslines.LookupFailed's, for the player's language)."""
        out = {"type": "bus_lines_result", "id": msg.get("id"), "lines": [], "attribution": buslinesmod.ATTRIBUTION}
        try:
            out["lines"] = await asyncio.get_running_loop().run_in_executor(
                self.s.search_pool, buslinesmod.near, float(msg["lat"]), float(msg["lon"]), self.s.net,
                self.s.cache_dir, self.s.cache)
        except Exception as e:          # offline, asked too often, Overpass down, a bad answer: the window says so
            out["error"], out["reason"] = buslinesmod.error_text(e)[:300], getattr(e, "reason", "failed")
        self.send(out)

    async def stations(self, msg):
        """The station finder {"id", "lat", "lon", "r_km", "kinds", "mode"} -> stations_result {"id", "items": [{"lat",
        "lon", "name", "brand", "kind", "km"}], "partial", "error"?} (stationindex.StationIndex.query, in the search
        pool: it reads, builds and may download cells)."""
        out = {"type": "stations_result", "id": msg.get("id"), "items": [], "partial": False}
        idx = getattr(self.s, "stations", None)
        if idx is None or not self.s.gas_stations:
            out["error"] = "no stations"
        else:
            try:
                kinds = [k for k in (msg.get("kinds") or ()) if k in ("fuel", "ev")]
                out["items"], out["partial"] = await asyncio.get_running_loop().run_in_executor(
                    self.s.search_pool, idx.query, float(msg["lat"]), float(msg["lon"]),
                    float(msg.get("r_km") or stationindexmod.R_KM_MAX), kinds,
                    "near" if msg.get("mode") == "near" else "map")
            except Exception as e:      # a bad ask, an unreadable cell: an empty answer that says why
                out["error"] = f"{type(e).__name__}: {e}"[:200]
                log.debug("stations: %s", out["error"])
        self.send(out)

    async def plants_query(self, msg):
        """The map's power plant layer {"id", "lat", "lon", "r_km"} -> plants_result {"id", "items": [{"id", "lat",
        "lon", "name", "fuel", "mw", "closed", "closedYear", "km"}], "error"?} (powerplants.map_items: the bundled
        index, no network)."""
        out = {"type": "plants_result", "id": msg.get("id"), "items": []}
        try:
            import powerplants
            if not powerplants.available():
                out["error"] = "no power plant data"
            else:
                out["items"] = await asyncio.get_running_loop().run_in_executor(
                    self.s.search_pool, powerplants.map_items, float(msg["lat"]), float(msg["lon"]),
                    float(msg.get("r_km") or 50.0))
        except Exception as e:      # a bad ask: an empty answer that says why
            out["error"] = f"{type(e).__name__}: {e}"[:200]
            log.debug("plants: %s", out["error"])
        self.send(out)

    async def debug_map(self, msg):
        """Bounded, read-only placement overlays; never starts world generation."""
        out = {"type": "debug_map_result", "id": msg.get("id")}
        import cliffsettings
        if not (cliffsettings.available() or cliffsettings.DEBUG):     # (the overlay is BNE_CLIFFS / BNE_CLIFFS_DEBUG only)
            out["error"] = "Debug overlays are off on this server"
            self.send(out)
            return
        import debuglayers
        try:
            if getattr(self, "_debug_map_busy", False):
                out["error"] = "Debug layer busy; retrying"
            else:
                self._debug_map_busy = True
                try:
                    out.update(await asyncio.get_running_loop().run_in_executor(self.s.place_pool, debuglayers.query, self, msg))
                finally:
                    self._debug_map_busy = False
        except (ValueError, OSError) as e:
            out["error"] = str(e)[:200]
        self.send(out)

    async def cache_map(self, msg):
        """The map's cache view {"id", "z", "x0", "y0", "x1", "y1", "mode"?} -> cache_map_result {"id", "z", "x0",
        "y0", "w", "h", "cells" (base64, a level per cell), "gen", "ready", "error"?} (covermap.CoverMap.query)."""
        out = {"type": "cache_map_result", "id": msg.get("id"), "z": 0, "x0": 0, "y0": 0, "w": 0, "h": 0, "cells": "",
               "gen": 0}
        cm = self.s.covermap
        if cm is None:
            out["error"] = "no cache view (no download cache)"
        else:
            try:
                out.update(await asyncio.get_running_loop().run_in_executor(
                    None, cm.query, msg.get("z"), msg.get("x0"), msg.get("y0"), msg.get("x1"),
                    msg.get("y1"), msg.get("mode") or "summary"))
            except ValueError as e:
                out["error"] = str(e)[:200]
        self.send(out)

    def _area_route(self, msg):
        """A saved route's points (area_plan / area_add with "route": "current": the last planned GPS route) as
        (lats, lons), or None (a box). Its identity: route_points_ver (area_plan's routeVer, area_add's to match)."""
        if msg.get("route") != "current":
            return None
        pts = self.route_points or []
        return [p[0] for p in pts], [p[1] for p in pts]

    async def area_plan(self, msg):
        """{"id", "s", "w", "n", "e"} or {"id", "route": "current", "half"} -> area_plan_result {"id", "ok", km2, items,
        missing, downloadBytes, diskBytes, seconds, days, hosts, excluded, km? (a route's length), "error"?}
        (areas.Areas.plan / plan_route, in an executor thread: no network, but a box near Germany fetches Germany's
        border data once, geo_content_key)."""
        out = {"type": "area_plan_result", "id": msg.get("id"), "ok": False}
        if self.s.areas is None:
            out["error"] = "saved areas need the download cache"
        else:
            try:
                route = self._area_route(msg)
                mode = msg.get("mode") if isinstance(msg.get("mode"), str) else areasmod.DEFAULT_MODE
                if route is not None:
                    out["routeVer"] = getattr(self, "route_points_ver", 0)    # (area_add sends it back)
                    out.update(await asyncio.get_running_loop().run_in_executor(
                        None, self.s.areas.plan_route, route[0], route[1], msg.get("half"), mode))
                else:
                    out.update(await asyncio.get_running_loop().run_in_executor(
                        None, self.s.areas.plan, msg.get("s"), msg.get("w"), msg.get("n"), msg.get("e"), mode))
            except Exception as e:      # (the box stays without an estimate)
                out.update(ok=False, error=f"{type(e).__name__}: {e}"[:200])
        self.send(out)

    async def area_add(self, msg):
        """{"id", "s", "w", "n", "e", "name"?} or {"id", "route": "current", "half", "name"?} -> areas {..., "result":
        {"id", "ok", "area" or "error"}}."""
        if self.s.areas is None:
            self.send({"type": "areas", "areas": [], "result": {"id": msg.get("id"), "ok": False,
                                                                "error": "saved areas need the download cache"}})
            return
        name = msg.get("name")
        name = name if isinstance(name, str) else ""
        mode = msg.get("mode") if isinstance(msg.get("mode"), str) else areasmod.DEFAULT_MODE
        fast = msg.get("fast") is True      # (fast mode: areas.py; the mod pauses the game while it runs)
        route = self._area_route(msg)
        ver = msg.get("routeVer")
        if route is not None and ver is not None and ver != getattr(self, "route_points_ver", 0):
            # (the GPS planned another route since the estimate, the next stop's leg say: not saved under it)
            self.send(self.s.areas_message({"id": msg.get("id"), "ok": False, "stale": True,
                                            "error": "The route changed since the estimate: estimate again"}))
            return
        if route is not None:
            ok, info = await asyncio.get_running_loop().run_in_executor(
                None, self.s.areas.add_route, route[0], route[1], msg.get("half"), name, mode, fast)
        else:
            ok, info = await asyncio.get_running_loop().run_in_executor(
                None, self.s.areas.add, msg.get("s"), msg.get("w"), msg.get("n"), msg.get("e"), name, mode, fast)
        res = {"id": msg.get("id"), "ok": ok, ("area" if ok else "error"): info}
        self.send(self.s.areas_message(res))

    async def area_cmd(self, msg):
        """{"id", "area", "op": pause | resume | delete | fast | slow} -> areas {..., "result": {"id", "ok"}}."""
        if self.s.areas is None:
            return
        area, op = msg.get("area"), msg.get("op")
        ok = isinstance(area, str) and isinstance(op, str) and await asyncio.get_running_loop().run_in_executor(
            None, self.s.areas.command, area, op)
        self.send(self.s.areas_message({"id": msg.get("id"), "ok": bool(ok)}))

    def _far(self):
        """The far state machine (made on first use by a Connection made without __init__: the tests)."""
        f = self.__dict__.get("far")
        if f is None:
            f = self.__dict__["far"] = msgs.FarState(_far_cfg())
        return f

    def _set_desired(self, d):
        self.__dict__["_desired"] = d
        self._far().set_desired(d)

    # (the far state as Python reads it: Server.in_use, credits, the tests; FarState keeps it)
    desired = property(lambda self: self.__dict__.get("_desired", {}), _set_desired)     # key -> Tile (active anchor)
    shown = property(lambda self: self._far().shown, lambda self, d: self._far().set_shown(d))
    sent = property(lambda self: self._far().sent, lambda self, d: self._far().set_sent(d))
    inflight = property(lambda self: self._far().inflight, lambda self, d: self._far().set_inflight(d))
    queue = property(lambda self: self._far().queue, lambda self, q: self._far().set_queue(q))
    dirty = property(lambda self: self._far().dirty, lambda self, v: setattr(self._far(), "dirty", v))
    groups = property(lambda self: self._far().groups)
    retired = property(lambda self: self._far().retired)
    failed = property(lambda self: self._far().failed)
    refined = property(lambda self: self._far().refined, lambda self, v: self._far().set_refined(v))   # (hysteresis)
    node_changed = property(lambda self: self._far().node_changed, lambda self, d: self._far().set_node_changed(d))

    def _delta_waker(self):
        """The swap deltas' done callback (FarState: from the delta pool's thread): the streamer woken."""
        loop = asyncio.get_running_loop()
        return lambda _f: loop.is_closed() or loop.call_soon_threadsafe(self.wake.set)

    def _fartrace(self, t, info):
        log.info("fartrace %.2f s L%d %s build %.0f ms tex %.0f ms quick %s", time.perf_counter() - self.far.batch[0],
                 t.level, t.key, 1000 * info.seconds, 1000 * info.tex_seconds,
                 any(isinstance(p, tuple) and p[:1] == (imagerymod.IMG_PENDING,) for p in info.cm_pending))

    def send(self, msg):
        """The message to the game: nothing once closing, without the lease (a reconnect's new connection has it) or the
        writer closing; past SEND_BUFFER_MAX bytes waiting the connection is aborted (earthfast conn_send; the far
        state machine's messages go the same way from Rust)."""
        return msgs.conn_send(self, msg, SEND_BUFFER_MAX)

    def abort_stream(self, reason):
        """Close this transport, preserving ownership until the game's next complete snapshot."""
        if self.closing:
            return
        self.closing = True
        log.info("client %s: %s", self.peer, reason)
        self.writer.close()
        transport = getattr(self.writer, "transport", None)
        if transport is not None:
            transport.abort()            # a blocked peer must not keep a closing connection alive indefinitely
        if self.streamer is not None:
            self.streamer.cancel()
        for task in tuple(self.tasks):
            task.cancel()

    def backlog(self):
        """status.backlog: desired tiles of the current anchor that are not shown yet (V1_4_SPEC §4)."""
        return self._far().backlog(self.active)

    def status(self, text):
        n = self.backlog()
        self.last_status, self.status_sent = text, (time.monotonic(), n)
        self.note_sent = self.s.net_note()  # (offline / degraded: after the text; --horizon: the far field's radius)
        if self.s.horizon:
            self.radius_sent = self.radius
        self.send(msgs.msg_status(text, self.note_sent, n, self.radius if self.s.horizon else None))

    def send_progress(self, aid):
        """The loading line's counts (the mod's loadprogress.lua): (done, wanted) of the road tiles, the tree tiles and
        the far tiles round the player, sent when they change, at most every PROGRESS_S."""
        roads = self.roads.progress() if self.s.mapdata is not None else (0, 0)
        trees = self.veg.progress() if self.s.veg is not None else (0, 0)
        want = len(self.desired)
        far = (want - self.backlog(), want)
        meter = self.__dict__.setdefault("net_meter", netstatemod.Meter())
        act, mb, rate = meter.read()
        # (the downloads the world waits on, across the server's processes: the loading line's and the edge hold's
        # "downloading" part; the user, 2026-11-04)
        # ... plus what most of them are and whether our own per-host limit holds them (the user, 2026-11-11: players
        # with gigabit lines read "1 MB/s" as their connection; it is the photo hosts' request limits)
        top = getattr(meter, "top", None)
        what = (netfetch.ROLES.get(top) or "").split(";")[0].strip() if top else ""
        net = [int(act), round(mb, 1), round(rate, 2), what, bool(getattr(meter, "waiting", 0))]
        counts = (self.ground_progress(aid), roads, trees, far, tuple(net))
        now = time.monotonic()
        if counts == getattr(self, "progress_sent", None) or now - getattr(self, "progress_at", 0.0) < PROGRESS_S:
            return
        self.progress_sent, self.progress_at = counts, now
        self.send(msgs.msg_load_progress(aid, *counts))

    def ground_progress(self, aid):
        """(1, 1) once the ground under the player is final, else (0, 1): a teleport's graded first block still on its
        way (refine_first), or the block in use waiting to be drawn again with its full photo (a quick one without the
        painted roads, or one without all its imagery: base_refresh), for GROUND_WAIT_S at most (an imagery source
        that does not come back must not hold the loading line)."""
        if any(k[0] == aid for k in self.refining):
            return 0, 1
        s = self.s
        key = next((k for k in reversed(s.hm_committed) if k[0] == aid), None)
        if key is None or s.near_visual != "detail" or not (key in s.base_stale or self.base_busy):
            return 1, 1
        since = self.ground_wait.setdefault(key, time.monotonic())
        return (1, 1) if time.monotonic() - since > GROUND_WAIT_S else (0, 1)

    def refresh_status(self):
        """Re-send the last status when the network note changed (a host went down or came back);
        --status-interval: also when the backlog changed, at most every status_interval seconds
        (off by default: v1.3.1 sends status on events only)."""
        if self.s.net_note() != self.note_sent:
            self.status(self.last_status)
            return
        iv = self.s.status_interval
        if iv <= 0 or time.monotonic() - self.status_sent[0] < iv:
            return
        if self.backlog() != self.status_sent[1]:
            self.status(self.last_status)

    async def run(self):
        log.info("client connected %s", self.peer)
        self.s.connections.add(self)
        self.streamer = asyncio.create_task(self.stream())
        try:
            while True:
                msg = await protocol.read_message(self.reader)
                if msg is None:
                    break
                try:
                    self.dispatch(msg)
                except (KeyError, TypeError, ValueError) as e:  # a malformed field must not drop the connection
                    log.warning("client %s: bad %r message: %s: %s", self.peer, msg.get("type"), type(e).__name__, e)
                except Exception:
                    log.exception("client %s: message %r failed", self.peer, msg.get("type"))
                await self.writer.drain()
        except (protocol.ProtocolError, ConnectionError) as e:
            log.warning("client %s: %s", self.peer, e)
        finally:
            self.closing = True
            self.route_dl_version += 1          # (a running route_download stops: no one to show its bar to)
            self.s.connections.discard(self)
            self.__dict__.get("anchor_pins", {}).clear()    # (its prepare requests' anchors: no reply is committed now)
            if getattr(self.s, "roadstate", None) is not None:
                self.s.roadstate.drop_connection(self)
            if self.radio is not None:
                self.radio.stop()
            self.s.liveaudio.on_close(self)     # (the live weather sounds stop with their game)
            if not self.s.stream_leases.detach(self):
                self.s.slots_let_go(list(self.slot_holds))
            self.slot_holds = {}
            for tr in (self.roads, self.signs, self.veg, self.bldfar, self.bldsky, self.brfar, getattr(self, "bldpack", None),
                       getattr(self, "bldhz", None), getattr(self, "turbines", None), getattr(self, "plants", None),
                       self.nav, self.distant_traffic, self.distant_traffic_far):
                if tr is not None:
                    tr.close()
            self.s.drop_claims(self)
            self.streamer.cancel()
            self.credits.close()
            pending_tasks = list(self.tasks)
            for t in pending_tasks:
                t.cancel()
            self.writer.close()
            # The streamer owns a separate Event.wait task; let its finally
            # finish before this connection (including a readiness probe) goes.
            await asyncio.gather(self.streamer, return_exceptions=True)
            self._far().close()         # (its jobs' callbacks hold this connection: a cycle Python's GC cannot see)
            await asyncio.gather(*pending_tasks, return_exceptions=True)
            log.info("client disconnected %s", self.peer)

    def build_veg_tile(self, aid, tx, ty):
        """Server.build_veg_tile in this mod's format (veg_flat). The vegetation tracker's worker threads."""
        return self.s.build_veg_tile(aid, tx, ty, flat=self.veg_flat)

    def make_far_trackers(self, geo):
        """The far buildings', skyline's and far bridges' trackers (closing the old ones): the anchor's tiles, or
        geotiles (geo: far buildings in the road geotiles' grid sent as whole skyline squares, the skyline's and far
        bridges' squares at geotiles.SKY_Z / BRIDGE_Z), each at the building scale's reach (set_graphics)."""
        import geotiles
        for tr in (self.bldfar, self.bldsky, self.brfar, getattr(self, "bldpack", None), getattr(self, "bldhz", None)):
            if tr is not None:
                tr.close()
        self.bldpack = self.bldhz = None
        self.far_geo = bool(geo)
        bld = self.building_scale
        far_m = buildingsmod.FAR_SEND_M * bld
        sky_m = buildingsmod.SKY_SEND_M * bld
        br_m = buildingsmod.BRIDGE_FAR_SEND_M * bld
        far_drop = far_m + (buildingsmod.FAR_DROP_M - buildingsmod.FAR_SEND_M)
        sky_drop = sky_m + (buildingsmod.SKY_DROP_M - buildingsmod.SKY_SEND_M)
        br_drop = br_m + (buildingsmod.BRIDGE_FAR_DROP_M - buildingsmod.BRIDGE_FAR_SEND_M)
        # far buildings (--buildings on); none under the road tiles (they carry the buildings themselves)
        # the far (lite) buildings under the road tiles too, nearest first: they come in seconds after a teleport and
        # the mod hides each as its road tile's full buildings are made (roads.lua updateFar), the town round the car
        # drawn simply first and in detail after (the user, 2026-10-25: "load simpler versions first then higher
        # detail version later"); without them the far ones came first and the car's surroundings last
        # past them the skyline (buildings.skyline_tile): the far buildings then come as whole skyline squares
        # (group), the skyline tiles where none of theirs are (inner)
        sky = buildingsmod.SKY_SEND_M > buildingsmod.FAR_SEND_M
        bridges = buildingsmod.BRIDGE_FAR_SEND_M > roadsmod.SEND_M
        if geo:
            # (packs: the road geotiles' far tiles only within PACK_INNER_M, whole squares; past it a pack a square,
            # dropped only beyond far_drop: the mod hides a pack while its square's far tiles show)
            pack = getattr(self, "far_pack", False) and sky
            inner_m = min(far_m, buildingsmod.PACK_INNER_M) if pack else far_m
            self.bldfar = vegetationmod.Tracker(inner_m, inner_m + (far_drop - far_m), buildingsmod.FAR_PER_POSE,
                                                "bldfar", geo=True, z=geotiles.FAR_Z,
                                                group_z=geotiles.SKY_Z if sky else None)
            if pack:
                self.bldpack = vegetationmod.Tracker(far_m, far_drop, buildingsmod.PACK_PER_POSE, "bldpack", geo=True,
                                                     z=geotiles.SKY_Z, inner=(inner_m, 1))
            self.bldsky = (vegetationmod.Tracker(sky_m, sky_drop, buildingsmod.SKY_PER_POSE, "bldsky", geo=True,
                                                 z=geotiles.SKY_Z, inner=(far_m, buildingsmod.SKY_UNIT))
                           if sky else None)
            # (the far bridges' squares under the road tiles too: a square's pieces past their reach are wanted, the
            # mod hides each piece where its road geotile shows its own deck)
            self.brfar = (vegetationmod.Tracker(br_m, br_drop, buildingsmod.BRIDGE_FAR_PER_POSE, "brfar", geo=True,
                                                z=geotiles.BRIDGE_Z) if bridges else None)
            # (the horizon ring past the skyline: the tall buildings' index, bldhz.py; its pieces hidden by the mod
            # where a skyline square, a pack or far tiles show)
            if getattr(self, "far_hz", False) and sky:
                hz_m = bldhzmod.reach(bld, getattr(self, "view_cap", None))
                self.bldhz = vegetationmod.Tracker(hz_m, hz_m + bldhzmod.DROP_EXTRA_M, bldhzmod.PER_POSE, "bldhz",
                                                   geo=True, z=bldhzmod.Z)
            return
        self.bldfar = vegetationmod.Tracker(far_m, far_drop, buildingsmod.FAR_PER_POSE, "bldfar",
                                            group=buildingsmod.SKY_UNIT if sky else None)
        self.bldsky = (vegetationmod.Tracker(sky_m, sky_drop, buildingsmod.SKY_PER_POSE, "bldsky",
                                             unit=buildingsmod.SKY_UNIT, inner=(far_m, buildingsmod.SKY_UNIT))
                       if sky else None)
        # the bridges past the road tiles (buildings.far_bridge_tile): none built under the road tiles' own reach
        self.brfar = (vegetationmod.Tracker(br_m, br_drop, buildingsmod.BRIDGE_FAR_PER_POSE, "brfar",
                                            skip_m=roadsmod.SEND_M - roadsmod.TILE) if bridges else None)

    def forget_world(self):
        """The mod's level started again in the same game after another level (message world_reset): the level took
        every object, so the mod has none of the tiles this connection sent. The geotile trackers keep what they sent
        across anchors (the mod re-places it) and the far field keeps its global tiles at a commit: after a stock map
        and back, the road and building tiles stayed missing until a teleport (game perf report 2026-11-12, #10). Every
        tracker forgets what it sent, and the next commit starts with no previous frame (as after a server restart)."""
        self.roads.close()
        self.roads = road_tracker(self)
        self.signs.close()
        self.signs = signstream.Tracker()
        for tr in (self.veg, self.bldfar, self.bldsky, self.brfar, getattr(self, "bldpack", None), getattr(self, "bldhz", None),
                   getattr(self, "turbines", None), getattr(self, "plants", None),
                   self.distant_traffic, self.distant_traffic_far):
            if tr is not None:
                tr.forget()
        self.nav.close()
        self.nav = navgraphmod.Tracker()
        self.active = None              # (far tiles in flight land unwanted: not desired, skipped)
        self.confirmed_terrain = None
        self.far.forget()
        self.desired = {}
        self.refined, self.node_changed = set(), {}
        log.info("world reset: the mod's level started again, every tile sent anew")

    def far_missing(self, msg):
        """far_missing {anchorId, keys}: the adds of far_swap groups the mod never had (neither loading nor shown there
        when the group was due; farfield.lua groupReady). The group waits for them, its old tiles still shown, instead of
        opening a hole to the sky where they should be (the user's report #1, 2026-11-28, the Stelvio: 536 such adds in
        one session's game log, each a hole until the place was selected again). They are forgotten as shown here, so
        the next regroup sends each again. Keys of another anchor, or no longer shown, change nothing."""
        aid, keys = msg.get("anchorId"), msg.get("keys")
        if aid is None or aid != self.active or not isinstance(keys, (list, tuple)):
            return
        keys = [str(k) for k in keys[:FAR_MISSING_MAX]]
        n = self._far().forget_shown(aid, keys)
        if n:
            log.warning("far tiles the mod never had, sent again: %d of %d (%s%s)", n, len(keys),
                        ", ".join(keys[:6]), " ..." if len(keys) > 6 else "")
            self._regroup()
            self.wake.set()

    def build_far_geo(self, kind):
        """The far geotile tracker's build(gx, gy) of kind (Server.build_far_geo), its jobs owned by this pose's anchor
        (the small tier's classed road processes drop them when a teleport leaves it)."""
        a = self.active         # (the pose's anchor, made per pose: not the one when the tracker's thread runs)
        return lambda gx, gy: self.s.build_far_geo(kind, gx, gy, owner=a)

    @property
    def build_veg_geo(self):
        """The trees geotile tracker's build(gx, gy) (earthfast pose.rs reads this per pose). On the small tier's
        classed road processes: for the anchor of the pose that asked, read now, not when the tracker's thread runs
        (after a teleport's commit that would be the new place's; they drop a left anchor's batches, tq435 G2). Every
        other route: build_veg_geo_at_run, as before (tq435 H1)."""
        if getattr(getattr(self.s, "road_pool", None), "submit_soon_lazy", None) is None:
            return self.build_veg_geo_at_run
        a = self.active
        return lambda gx, gy: self.s.build_veg_geo(gx, gy, flat=self.veg_flat, aid=a)

    def build_veg_geo_at_run(self, gx, gy):
        """Server.build_veg_geo in this mod's format (veg_flat): the geotile tracker's worker threads, at the anchor
        active when the thread runs."""
        return self.s.build_veg_geo(gx, gy, flat=self.veg_flat, aid=self.active)

    SHARE_TICK_S = 2.0

    async def share_pump(self, hub):
        """The sharing hub's paced sending (mpshare.Hub.pump) and, every SHARE_TICK_S, its hello / uploads / prefetch
        around our player (Hub.tick, in the UI pool: it stats files), for the server's life."""
        tick_at = 0.0
        loop = asyncio.get_running_loop()
        while True:
            try:
                now = time.monotonic()
                if now >= tick_at:
                    tick_at = now + self.SHARE_TICK_S
                    ll = getattr(self, "pose_ll", None)
                    vx, vy = getattr(self, "vel", (0.0, 0.0))
                    await loop.run_in_executor(self.s.ui_pool, hub.tick, ll[0] if ll else None,
                                               ll[1] if ll else None, vx, vy)
                wait = hub.pump()
            except Exception as e:          # (never the connection's loop)
                log.warning("share: %s: %s", type(e).__name__, e)
                wait = 1.0
            await asyncio.sleep(min(wait if wait is not None else 0.05, max(0.005, tick_at - time.monotonic())))

    def spawn(self, coro):
        if self.closing:
            coro.close()
            return None
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    def version_note(self, msg):
        """Tell the player when the mod in their game is not this app's own (a BeamMP server sends its own copy of the
        mod and turns the player's off): an older one has none of the faster tile paths the hello negotiates (before
        1.7.2: no geotiles, every rebase rebuilt the world round the car: 'severe performance issues', players'
        reports 2026-11-07). hello.release (release.lua, packaged with the mod) names its release when it has one."""
        if not isinstance(msg.get("modVersion"), str) or "vegFlat" not in msg:
            return                      # (not a BeamNG.Earth mod's hello: every one since 1.7.0 names these)
        mine = updatesmod.local_version() or ""
        theirs = msg.get("release") if isinstance(msg.get("release"), str) else ""
        import geotiles
        old_paths = msg.get("geoTiles") != geotiles.Z or msg.get("roadGeo") != roadsmod.ROAD_GEO
        if theirs and mine and theirs != mine:
            log.warning("hello: the mod is BeamNG.Earth %s, this app %s", theirs, mine)
            self.status(f"The BeamNG.Earth mod in your game is {theirs}, your app is {mine}. On a BeamMP server its owner "
                        "should run the same version as the players (the server's mod replaces yours): mismatched "
                        "versions load the world slower.")
        elif old_paths:
            log.warning("hello: the mod is BeamNG.Earth 1.7.1 or older (no geotiles): the slow tile paths")
            self.status("The BeamNG.Earth mod in your game is much older than your app (1.7.1 or older), so the world "
                        "loads the slow way. On a BeamMP server: ask its owner to update the server's BeamNG.Earth mod.")
        elif not getattr(self, "waterguard_ok", True):
            self.status("The BeamNG.Earth mod in your game is older than your app: the world loads, but its underwater "
                        "tunnels may flood. On a BeamMP server: ask its owner to update the server's BeamNG.Earth mod.")

    def dispatch(self, msg):
        if getattr(self, "closing", False):
            return
        kind = msg["type"]
        if kind == "hello":
            # (an older mod without the water guard: its world still loads, only an underwater tunnel's water may come
            # in. Refusing every world job left a BeamMP server's players, whose mod is the server's own copy, in an
            # empty world whenever that copy was older than their app, 2026-11-07)
            self.waterguard_ok = self.s.sea is None or msg.get("waterguard") == WATERGUARD_VERSION
            if not self.waterguard_ok:
                log.warning("hello: the mod has no water guard (older than this server): underwater tunnels may flood")
        if getattr(self, "lease", None) is None and kind in ("prepare_anchor", "commit_anchor", "prepare_terrain", "commit_terrain", "pose"):
            # (a client that skipped hello: a fresh lease, not resumable, and the request goes on as before PR #817;
            # the mod always says hello first on its connection, so its reconnect still resumes before any request)
            self.s.attach_stream(self, {})
        if kind == "traffic_visuals":
            self.traffic_on = self.traffic_visuals and msg.get("enabled") is True
            if self.traffic_on and msg.get("reset") is True:
                # The connection outlives levels; a reloaded client discarded its route cache.
                self.distant_traffic.sent.clear()
                self.distant_traffic_far.sent.clear()
        elif kind == "terrain_release":
            if getattr(self, "terrain_files", False) and self.lease.connection is self:
                if msg.get("unloaded") is True:
                    # The extension destroyed its TerrainBlock and will consume no more replies on this socket.
                    self.terrain_unloaded = True
                    self.s.remove_revision_files(self.s.block_files.close(self.lease.token))
                else:
                    tickets = terrain_tickets(msg.get("tickets"))
                    if tickets is not None:
                        self.s.remove_revision_files(self.s.block_files.release(self.lease.token, tickets))
                self.lease.terrain_pinned = self.s.block_files.holds(self.lease.token)
        elif kind == "hello":
            first = getattr(self, "lease", None) is None
            lease_id = self.s.attach_stream(self, msg)
            if first:
                self.terrain_files = msg.get("terrainFiles") == 1 and self.lease.resumable
                if self.terrain_files and msg.get("leaseId") == lease_id:
                    # A fresh transport's complete snapshot also releases replies lost in flight.
                    held = terrain_tickets(msg.get("terrainHeld"))
                    if held is not None:
                        self.s.remove_revision_files(self.s.block_files.resume(lease_id, held))
                        self.lease.terrain_pinned = self.s.block_files.holds(lease_id)
            self.s.check_user_dir(self, msg.get("userPath"))
            lay = self.s.layout
            fmt = msg.get("format", lay.format)
            if msg.get("protocol") != PROTOCOL:
                self.status(f"protocol mismatch: mod {msg.get('protocol')}, server {PROTOCOL}")
            elif not isinstance(fmt, (int, float)) or fmt < lay.format:
                # the mod's format is the newest it reads (a FORMAT 4 mod reads 3 too)
                self.status(f"format mismatch: mod {msg.get('format')}, server {lay.format}")
            m = {"type": "hello", "protocol": PROTOCOL, "format": lay.format, "serverVersion": SERVER_VERSION,
                 # the welcome page's telemetry defaults for this computer's region (privacyregion.py: its own time
                 # zone, nothing asked of a server) and the consent version it asks for (telemetry.CONSENT_VERSION)
                 "privacyRegion": privacyregionmod.region()[0], "telemetryConsent": TELEMETRY_CONSENT,
                 "runtimeProfiler": 2, "appVersion": updatesmod.local_version() or "",     # the release (VERSION): the players' reports
                 "sessionId": self.s.sid, "streamLease": 1, "leaseId": lease_id,
                 # the map data's release this server reads (its supervisor's pick for the app session, frozen: the
                 # mod pins its level's world to its live connection's and holds on another, releasepin.lua)
                 "overtureRelease": _overture_release(),
                 "farFormat": self.s.far_format, "material": farfield.MATERIAL,
                 "nearVisual": self.s.near_visual, "attribution": self.s.attribution(),
                 "apiCaps": list(API_CAPS) + ([] if protocol.RECORD else [PHOTO_KEY_CAP])}
            self.cloudctl = msg.get("cloudCtl") == 1
            if self.cloudctl:
                m["clouds"] = self.clouds_flag()
            if getattr(self, "terrain_files", False):
                m["terrainFiles"] = 1
            if radiomod.TEST in ("on", "fixture"):
                m["radioTest"] = radiomod.TEST
            if airtrafficmod.TEST_ON:           # (BNE_AIRTRAFFIC_TEST=on: test runs see the aircraft without the page)
                m["airTrafficTest"] = True
            if getattr(self.s, "wet_lock", None) is not None:
                # (the paved layers whose wet terrain packs are ready, per photo size: the mod keeps the others dry; a
                # server without the key: no wait, as before)
                self.wet_sent, wm = Server.wet_packs_msg(self.s)
                m["wetPacks"] = wm["ready"]
            import budget
            from cliffsettings import SETTINGS as cliff_settings
            from cliffsettings import available as cliffs_available
            from cliffsettings import DEBUG as cliffs_debug
            if cliffs_available() or cliffs_debug:     # (PR #1412's cliffs: hello without them when off, as before)
                m["cliffs"] = {"available": cliffs_available(), "natural": cliff_settings.natural,
                               "roadCuts": cliff_settings.road_cuts, "debug": cliffs_debug}
            import fences
            if fences.MAPPED_BOUNDARIES_ON:             # (PR #1129's mapped boundaries: hello without them when off)
                m["boundaries"] = True
            if budget.TIER in ("lean", "emergency"):    # (a low-memory machine: the mod warns on the emergency tier)
                m["memoryTier"] = budget.TIER
                note = budget.memory_notice(tier_=budget.TIER)
                if note:
                    m["memoryNote"] = note[1]
            if self.s.imagery is not None:      # the world map credits the sources its view shows
                # (from the map's own chain, map_imagery: with the generated ground on the ground's is Sentinel-2 alone
                # while the map draws the whole chain; Codex r1 finding 6 on #1613. "attribution": the ground's.)
                im = self.s.map_tiles.imagery if self.s.map_tiles is not None else self.s.imagery
                m["imageryCredits"] = im.credits_by_area()
                m["otherCredits"] = self.s.attribution_rest()
            if msg.get("waterguard") == WATERGUARD_VERSION:
                m["waterguard"] = WATERGUARD_VERSION
            if lay.format >= 4:         # M1: the tiles' cell count (crossover.defaultErr, the exact level)
                m["cells"] = lay.cells
            # the terrain block: samples per edge and their spacing (the mod's lattice / follow table, by its width in
            # metres: 1024 x 1 m since 2026-11-01)
            m["blockSize"], m["squareSize"] = lay.block, heightmap.SQUARE
            if self.s.horizon:                  # M1h: status.radius follows; the mod sets its sky and view distance
                m["horizon"] = True
            if self.s.deshadow is not None:     # --deshadow lambert|full: shown on the mod's settings page
                m["deshadow"] = self.s.deshadow.mode
            if self.s.colormatch is not None:   # --colormatch s2: likewise
                m["colormatch"] = self.s.colormatch.mode
            season_mode = getattr(self.s.imagery, "season_mode", self.s.season_mode)
            if season_mode not in (None, "off"):    # --season: the mod tints the trees' leaves to match (seasonlook.lua)
                # The mod reads the date in startSettings. Keep the usual latitude-based mode on the wire.
                m["season"] = "auto" if srvrestartmod.season_date(season_mode) else season_mode
            if snowcovermod.ON:                 # BNE_WINTER: the snow layer's look, the grass under snow (winterlook.lua)
                m["snow"] = snowcovermod.hello()
            if self.s.map_port:                 # the world map's tiles (maptiles.py; --map-tiles on)
                m["mapPort"] = self.s.map_port
            # the start-time values of the settings read only at a start, and whether a supervisor starts this server
            # again: the settings page's "Restart world server" (srvrestart.py, srvrestart.lua)
            if self.s.start_settings is not None:
                m["startSettings"] = self.s.start_settings
                if self.s.start_fixed:
                    m["startFixed"] = list(self.s.start_fixed)
            if self.s.restartable:
                m["restartable"] = True
            if self.s.mapdata is not None:      # our shapes' materials, set up by the mod now (prewarm.py)
                if self.s.prewarm_vfs is None:
                    try:
                        self.s.prewarm_vfs = prewarmmod.write(self.s.out_dir, self.s.vfs_dir)
                    except Exception as e:      # (nothing to prewarm: the first tiles set them up)
                        log.info("prewarm shape: %s", e)
                        self.s.prewarm_vfs = ""
                if self.s.prewarm_vfs:
                    m["prewarm"] = self.s.prewarm_vfs
            # a game that outlived its server: keep the session folders its tiles still use
            self.s.claim_sessions(self, msg.get("sessions"))
            _note_overture_session(self.s.cache_dir, self.s.net)
            # a mod that reads a vegetation tile as one flat array of numbers (no table per item in its Lua: trees.lua);
            # an older one gets the rows
            self.veg_flat = msg.get("vegFlat") is True
            # a mod that places geotiles itself (hello.geoTiles: geotile.lua's zoom) gets the vegetation in them, kept
            # across rebases (--geo-tiles on); an older one, or --geo-tiles off, the anchor's tiles
            import geotiles
            geo = bool(self.s.geo_tiles) and msg.get("geoTiles") == geotiles.Z
            if geo != self.veg.geo:
                old = self.veg
                old.close()
                # (in the road processes the waiting tiles share a job, so more may wait: _veg_geo_job)
                per = VEG_GEO_PER_POSE if geo and self.s.road_pool is not None else vegetationmod.BUILD_PER_POSE
                self.veg = vegetationmod.Tracker(old.send_m, old.drop_m, per_pose=per, geo=geo)
            if geo:
                m["geoTiles"] = geotiles.Z
            self.traffic_visuals = (geo and msg.get("trafficVisuals") == distanttraffic.PROTO and self.s.traffic
                                    and self.s.mapdata is not None and self.s.far_bld_pool is not None)
            self.traffic_on = False
            if self.traffic_visuals:
                m["trafficVisuals"] = distanttraffic.PROTO
            # ... and the road tiles too when it places those (hello.roadGeo: roads.lua's ROAD_GEO; content kept across
            # rebases, a skin per anchor: roads.GeoTracker)
            # (the commit barrier of a generation swap, roads.lua swapCommit: without it no older version is shown)
            deck_pieces = type(msg.get("deckPieces")) is int and msg["deckPieces"] == 1
            self.swap_gen = msg.get("swapGen") == 1
            road_geo = geo and msg.get("roadGeo") == roadsmod.ROAD_GEO and self.s.roads_geo_ok()
            if getattr(self.s, "roadstate", None) is not None:
                old_patch = getattr(self, "road_patch", False)
                self.road_patch = road_geo and type(msg.get("roadPatch")) is int and msg["roadPatch"] == 1
                if self.road_geo and road_geo and self.road_patch != old_patch:
                    self.roads.reskin()
                if self.road_patch:
                    m["roadPatch"] = 1
                else:
                    self.s.roadstate.drop_connection(self)
            if road_geo != self.road_geo or deck_pieces != self.deck_pieces:
                self.deck_pieces = deck_pieces
                self.road_geo = road_geo
                self.roads.close()
                self.roads = road_tracker(self)
            if road_geo:
                m["roadGeo"] = roadsmod.ROAD_GEO
            # ... and the far buildings, skyline and far bridges when it places those too (hello.farGeo: roads.lua's
            # FAR_GEO; a far tile and the road geotile of the same key hold the same buildings: one shows them)
            far_geo = road_geo and msg.get("farGeo") == buildingsmod.FAR_GEO and self.s.far_geo_ok()
            far_pack = bool(far_geo and msg.get("farPack") == buildingsmod.FAR_PACK and buildingsmod.PACK_ON)
            far_hz = bool(far_geo and msg.get("farHz") == bldhzmod.PROTO and bldhzmod.on(self.s.mapdata))
            if far_geo != self.far_geo or far_pack != self.far_pack or far_hz != self.far_hz:
                self.far_pack, self.far_hz = far_pack, far_hz
                self.make_far_trackers(far_geo)
            if far_geo:
                m["farGeo"] = buildingsmod.FAR_GEO
            if far_pack:
                m["farPack"] = buildingsmod.FAR_PACK
            if far_hz:
                m["farHz"] = bldhzmod.PROTO
            self.turbine_geo = msg.get("turbineGeo") == TURBINE_GEO
            if self.turbine_geo:
                m["turbineGeo"] = TURBINE_GEO
            import powerplants
            self.plant_geo = msg.get("plantGeo") == PLANT_GEO and powerplants.available()
            if self.plant_geo:
                m["plantGeo"] = PLANT_GEO
            # ... and the far field's levels from 3 up as global tiles when it places those (hello.globalFar:
            # farfield.lua's GLOBAL_FAR; geotiles phase 3b, --global-far): built once, kept across rebases
            self.ready_set = msg.get("readySet") == 1      # (the mod takes 'terrain_ready_set': follow.preferReady)
            # (the mod slows the car before a bridge whose road tile has not come: deckguard.lua, deck_spans)
            self.deck_guard = msg.get("deckGuard") == deckspansmod.PROTO
            self.global_far = (geo and msg.get("globalFar") == farfield.GLOBAL_PROTO and bool(self.s.global_far)
                               and self.s.layout.mesh)
            if self.global_far:
                m["globalFar"] = farfield.GLOBAL_PROTO
            self.send(m)
            self.version_note(msg)          # (after the hello and its protocol / format notes)
            if self.weather.msg is not None:        # a reconnected mod gets the weather again
                self.send(self.weather.msg)
            if self.gravity.msg is not None:        # ... and its gravity
                self.send(self.gravity.msg)
            if self.snow.msg is not None:           # ... and its snow (BNE_WINTER)
                self.send(self.snow.msg)
            if self.credits.msg is not None:        # ... and the data credits
                self.send(self.credits.msg)
            if self.s.net_note():                   # --offline / hosts down: say so at once
                self.status(self.last_status)
            if self.s.cache is not None:            # the download cache's usage (the settings page)
                self.send(self.s.cache.message())
            if self.s.areas is not None:            # the saved areas (the map's Places panel)
                self.send(self.s.areas_message())
            if self.s.update_check:
                self.spawn(self.check_update())     # a newer version on GitHub: the mod says so (updates.py)
            if getattr(self.s, "game_cpus", None):  # the game off the server's cores (cpupin.py)
                n = cpupin.pin_game(self.s.game_cpus)
                log.info("the game's %d %s on CPUs %s", n, "processes" if sys.platform == "win32" else "threads",
                         ",".join(map(str, sorted(self.s.game_cpus))))
        elif kind == "prepare_anchor":
            self.spawn(self.prepare_anchor(msg))
        elif kind == "server_list":             # the BeamNG.Earth servers for the tab in BeamMP's browser
            self.spawn(self.server_list())
        elif kind == "share_hello":             # a BeamMP session (mpsession): our share code and weight for the plugin
            import mpshare
            hub, new = self.s.share_hub(self.send)
            self.send({"type": "share_info", "code": mpshare.share_code(self.s.share_parts()),
                       "weight": mpshare.share_weight(), "overtureRelease": _overture_release()})
            if new:
                self.spawn(self.share_pump(hub))
        elif kind == "share_group":             # the plugin's bngeGroup: the players near us that share our code
            hub = getattr(self.s, "_share_hub", None)
            if hub is not None:
                try:
                    hub.set_group(json.loads(msg.get("d") or "{}"))
                except ValueError:
                    pass
        elif kind == "share_in":                # a member's message through the plugin ("<from>|<json>")
            hub = getattr(self.s, "_share_hub", None)
            if hub is not None:
                hub.on_data(msg.get("d"))
        elif kind == "prepare_terrain":
            self.spawn(self.prepare_terrain(msg))
        elif kind == "commit_anchor":
            self.commit_anchor(msg.get("anchorId"))
        elif kind == "swap_done":               # the mod committed (or could not) a generation swap (stale_swap)
            fut = self.swap_done
            if fut is not None and not fut.done() and msg.get("gen") == self.swap_token:
                fut.set_result(bool(msg.get("ok")))
        elif kind == "commit_terrain":
            self.commit_terrain(msg)
        elif kind == "pose":
            if getattr(self, "cloudctl", False) and time.monotonic() >= self.clouds_check_at:
                was = self.clouds_on
                if self.clouds_flag() != was:
                    self.send({"type": "cdn_clouds", "on": self.clouds_on})
            sched = v2host.active()
            if sched is not None:       # (BNE_V2_HOST: the CPU target follows the game's frame time)
                sched.note_frame(msg.get("frameMs"), msg.get("frameMaxMs"), bool(msg.get("guardHold")))
            self.on_pose(msg)
            if self.radio is not None and self.radio.on:
                self.radio.fix(msg)
        elif kind == "map_tiles":               # the in-game map's tiles, as files (the UI cannot fetch http)
            self.spawn(self.map_tiles(msg))
        elif kind == "geocode":                 # the map's search box: addresses and places (geocode.py)
            self.spawn(self.geocode(msg))
        elif kind == "radio_setup":
            if self.radio is None and msg.get("on") is True:
                if self.s.radio_directory is None:
                    self.s.radio_directory = radiomod.Directory(self.s)
                self.radio = radiomod.RadioService(self, self.s.radio_directory)
            if self.radio is not None:
                self.radio.setup(msg)
        elif kind == "radio_ctl":
            if self.radio is not None:
                self.radio.control(msg)
        elif kind == "radio_cmd":
            if self.radio is not None:
                self.radio.command(msg)
        elif kind == "radio_list":
            if self.radio is not None:
                self.radio.list(msg)
        elif kind == "air_traffic":             # live air traffic (airtraffic.py): the player's switch is on
            self.spawn(self.air_traffic(msg))
        elif kind == "debug_map":
            self.spawn(self.debug_map(msg))
        elif kind == "bus_lines":               # the bus lines near the player (buslines.py, busline.lua)
            self.spawn(self.bus_lines(msg))
        elif kind == "cache_map":               # the map's cache view: what is cached where (covermap.py)
            self.spawn(self.cache_map(msg))
        elif kind == "area_plan":               # the map's picked area: the estimate for its confirm box (areas.py)
            self.spawn(self.area_plan(msg))
        elif kind == "area_add":                # ... downloaded ahead
            self.spawn(self.area_add(msg))
        elif kind == "area_cmd":                # a saved area paused, resumed or deleted
            self.spawn(self.area_cmd(msg))
        elif kind == "preload_place":           # a destination picked on the map: loaded before the teleport
            self.preload_place(msg)
        elif kind == "stations":                # the station finder: the map's layers, Nearest (stationindex.py)
            self.spawn(self.stations(msg))
        elif kind == "plants":                  # the map's power plant layer (powerplants.py)
            self.spawn(self.plants_query(msg))
        elif kind == "plant_geo":               # the "Power plants" setting turned on / off in play
            import powerplants
            on = bool(msg.get("on")) and powerplants.available()
            if on != self.plant_geo:
                self.plant_geo = on
                if not on:              # (the mod drops its plants itself; what was sent is forgotten)
                    self.plants.close()
                    self.plants = vegetationmod.Tracker(PLANT_SEND_M, PLANT_DROP_M, PLANT_PER_POSE, "plants", geo=True,
                                                        z=PLANT_Z)
        elif kind == "route":                   # the GPS: the whole road route (routing.py)
            self.spawn(self.route(msg))
        elif kind == "where":                   # the status bar's street, town and country (geocode.py)
            self.spawn(self.where(msg))
        elif kind == "map_labels":              # the 3D map's labels, every kind by zoom (maplabels.py)
            self.spawn(self.map_labels(msg))
        elif kind == "places":                  # the modding API's places round a point (places.py; api.places)
            self.spawn(self.places(msg))
        elif kind == "towns":                   # the modding API's towns round a point (placenames.py; api.towns)
            self.spawn(self.towns(msg))
        elif kind == "place_details":           # the modding API's place details (placedetails.py; api.placeDetails)
            self.spawn(self.place_details(msg))
        elif kind == "place_photos":            # the modding API's place photos (placephotos.py; api.placePhotos)
            self.spawn(self.place_photos(msg))
        elif kind == "ground":                  # the modding API's ground heights past the block (ground.lua)
            self.spawn(self.ground(msg))
        elif kind == "map_focus":              # the 3D map flying: where the view will end (map3d.flyHint)
            self.on_map_focus(msg)
        elif kind == "random_place":            # the level select's "Random location" (randomplace.py)
            self.spawn(self.random_place(msg))
        elif kind == "place_previews":          # the level select's place pictures (placepreview.py)
            self.spawn(self.place_previews(msg))
        elif kind == "update_now":              # the update notice's "Update now" (selfupdate.py)
            self.spawn(self.update_now(msg.get("version")))
        elif kind == "open_page":               # the update notice's button: the releases page (updates.open_page)
            # (and the Add-ons page's links: an add-on's own text or repo, addons.Addons.openable)
            allow = self.s._addons.openable if getattr(self.s, "_addons", None) is not None else None
            if not updatesmod.open_page(msg.get("url"), allow=allow):
                log.info("open_page: refused %r", msg.get("url"))
        elif kind == "globe_req":               # the 3D map's whole-earth globe for an anchor (globe.py)
            self.spawn(self.globe(msg))
        elif kind == "space_clouds_req":        # the camera above the clouds: today's clouds round it (spaceclouds.py)
            self.spawn(self.space_clouds(msg))
        elif kind == "addons_list":             # the Add-ons page: the list (addons.py)
            self.spawn(self.addons_list(msg.get("refresh") is True))
        elif kind == "addon_detail":            # ... one add-on's README and changelog
            self.spawn(self.addon_detail(msg.get("id"), msg.get("refresh") is True))
        elif kind == "addon_install":           # ... Install / Update: downloaded and checked, then addon_apply
            self.spawn(self.addon_install(msg.get("id"), msg.get("consent") is True, msg.get("mp") is True,
                                          msg.get("offer")))
        elif kind == "addon_add":               # ... Add from GitHub: a pasted repository put on the local list
            self.spawn(self.addon_add(msg.get("repo")))
        elif kind == "addon_options":           # ... its Options tab saved
            self.spawn(self.addon_options(msg.get("id"), msg.get("values")))
        elif kind == "addon_forget":            # ... one the player added taken off the list
            self.spawn(self.addon_forget(msg.get("id")))
        elif kind == "addon_run":               # ... a program beside the game: start / stop / remove / autostart
            self.spawn(self.addon_run(msg.get("id"), msg.get("op")))
        elif kind == "addon_applied":           # ... the game's mod manager did it (or not): logged, the list again
            self.spawn(self.addon_applied(msg.get("id"), msg.get("op"), msg.get("ok") is True, msg.get("error")))
        elif kind == "terrain_patch":           # ground under another vehicle's collision island (terrainpatch.lua)
            self.spawn(self.terrain_patch(msg))
        elif kind == "cache":
            self.on_cache(msg)
        elif kind == "memory":                  # the settings page's Max RAM: the limit (limitGb, 0 Auto) and the usage
            if "limitGb" in msg:
                memwatchmod.set_setting(msg.get("limitGb"))
            self.send(dict(memwatchmod.status(), type="memory"))
        elif kind == "server_restart":          # the settings page's "Restart world server" (srvrestart.py)
            why = self.s.restart_refusal(self, msg)
            if why:
                log.info("restart: refused (%s)", why)
                self.send({"type": "server_restart", "ok": False, "error": why})
            else:
                log.warning("restart: asked from the game's settings page; the server stops cleanly and its launcher "
                            "starts it again")
                self.send({"type": "server_restart", "ok": True})
                self.s.request_restart()
        elif kind == "app_path":                # the settings page's folders: the cache's, the BeamMP launcher's
            self.spawn(self.app_path(msg))
        elif kind == "runtime_profiler":
            mode = msg.get("mode", "full")
            if mode not in ("essential", "full"):
                raise ValueError("invalid profiler mode")
            self.profile_mode = mode
            self.profile_until = time.monotonic() + 3 if msg.get("enabled") is True else 0
            probe = msg.get("probe")
            if msg.get("enabled") is True and type(probe) is int and 0 <= probe <= 2147483647:
                self.send({"type": "runtime_profiler_pong", "probe": probe})
        elif kind == "report_context":          # the reporter's moment (report.lua): the server's state and logs into the
            self.spawn(self.report_context(msg))    # report folder (reportsend.py)
        elif kind == "report_saved":            # ... the mod's own files written: scrubbed in place
            self.spawn(self.report_saved(msg))
        elif kind == "report_send":             # ... "Send to the developers" clicked (the player's choice; reportsend.py)
            rs = getattr(self.s, "reports", None)
            if rs is not None:
                self.spawn(rs.send(msg.get("folder")))
            else:
                self.send({"type": "report_status", "folder": msg.get("folder"), "state": "failed",
                           "text": "this server cannot send reports"})
        elif kind == "perf_log":                # the mod's performance log (perflog.lua): its hitches, frame-rate drops,
            # minute lines and the machine, into this log beside the blocks' own timings (the file players send)
            lines = msg.get("lines")
            for line in (lines if isinstance(lines, list) else [])[:PERF_LOG_LINES]:
                if isinstance(line, str):
                    log.info("game: %s", line[:PERF_LOG_CHARS].replace("\n", " "))
        elif kind == "perf_setup":              # the anonymous performance data (perfsummary.lua; perfstats.py checks it):
            _perf(self.s).on_setup(msg.get("setup"))      # the machine and settings, once a connection
        elif kind == "perf_summary":            # ... and a 5-minute window of frame times, scene and world generation
            _perf(self.s).on_summary(msg.get("summary"))
        elif kind == "world_reset":             # the mod's level started again after another one (the level took
            self.release_legacy_terrain()
            self.forget_world()                 # every tile): all sent again
        elif kind == "far_missing":             # far tiles a far_swap named that the mod never had: sent again
            self.far_missing(msg)
        elif kind == "roads_reset":             # the mod dropped its roads (settings): send them all again
            self.roads.close()
            self.roads = road_tracker(self)
            self.signs.close()
            self.signs = signstream.Tracker()
        elif kind == "highway_signs":           # the settings page's switch: no sign tiles built while it is off
            self.signs_on = bool(msg.get("on", True))
        elif kind == "direction_signs":         # the settings page's switch: the sign tiles again, with or without
            if self.s.set_dirs(msg.get("on")):
                self.signs.refresh()
        elif kind == "road_signs":              # the settings page's switch: the sign tiles again, with or without
            if self.s.set_rsigns(msg.get("on")):
                self.signs.refresh()
        elif kind == "town_signs":              # the settings page's switch: the road and sign tiles again, with or without
            if self.s.set_towns(msg.get("on")):
                self.roads.close()
                self.roads = road_tracker(self)
                self.signs.refresh()
        elif kind == "weather_audio":           # the Weather page's Weather sounds: live (weathersynth) or pre-recorded
            self.s.liveaudio.on_message(self, msg)
        elif kind == "snow_mode":               # winter (BNE_WINTER): another snow state live (a preset; dev / tests)
            if snowcovermod.set_mode(msg.get("mode")):
                self.s.snow_changed()
                for c in list(self.s.connections):
                    c.send({"type": "snow", "snow": snowcovermod.hello()})
        elif kind == "road_wear":               # the settings page's Road detail: the road tiles again, worn or not
            if self.s.set_road_wear(msg.get("value")):
                self.roads.close()
                self.roads = road_tracker(self)
        elif kind == "graphics":                # the settings page's graphics knobs (set_graphics)
            self.set_graphics(msg)
        elif kind == "german_junctions":        # the settings page's switch: the road and sign tiles again, with or without
            if self.s.set_dej(msg.get("on")):   # (and the AI's graph: its stops, give-ways and zone speeds)
                self.roads.close()
                self.roads = road_tracker(self)
                self.signs.refresh()
                self.nav.refresh()
        elif kind == "gas_stations":            # the settings page's switch: the road tiles again, with or without
            if self.s.set_gas_stations(msg.get("on")):
                self.roads.close()
                self.roads = road_tracker(self)
        else:
            log.debug("ignoring message type %r", kind)

    def set_graphics(self, msg):
        """The settings page's graphics (the user, 2026-10-28: "give player much more control in the graphics settings
        (view distance, LOD quality, ETC."), message 'graphics' {lodScale, treeScale, buildingScale, photoPx}, each
        optional (viewM: the fixed view distance in m, the far field's radius at most; 0 = the real horizon; lodPx:
        the screen-space LOD's largest pop on screen, px, 0 = the distance rule alone, clamped to LOD_PX_MAX):
        lodScale times the K table (the far field's terrain detail: >1 splits each level farther out, finer
        ground to the horizon; Baltimore's first selection, 64 cells: 0.75 -> 0.78x the tiles, 1.3 -> ~1.3x, 2 ->
        2.1x), treeScale the tree tiles' reach (vegetation.SEND_M times it), buildingScale the far buildings', the
        skyline's and the far bridges' (buildings.FAR_SEND_M / SKY_SEND_M / BRIDGE_FAR_SEND_M times it), photoPx the
        ground photo's size (Server.set_base_px). Scales are clamped to GRAPHICS_SCALE; the far field is selected
        again at once, the trackers send and drop by their new reach at the next pose."""
        far = _graphics_kernel().world_graphics(self, msg, vegetationmod, buildingsmod, GRAPHICS_SCALE,
                                                LOD_PX_MAX, VIEW_CAP_MIN_M)
        log.info("graphics: terrain detail x%.2f, trees to %.0f m, far buildings to %.0f m, ground photo %d px, view %s, "
                 "pixel error %s", self.lod_scale, self.veg.send_m, self.bldfar.send_m, self.s.base_px,
                 "to the horizon" if self.view_cap is None else f"{self.view_cap / 1000:.0f} km",
                 f"{self.lod_px_now():g} px" if self.lod_px_now() > 0 else "off")
        if far and self.active is not None:
            self.update_far()

    async def globe(self, msg):
        """The mod's globe.lua (the 3D map far out): the whole earth as one sphere in anchorId's frame, its world texture
        made once and cached (globe.py); answered with its files, or nothing (no world texture could be had)."""
        aid = msg.get("anchorId")
        if aid not in self.s.anchors:
            return
        import globe as globemod
        frame = self.s.anchors[aid].frame
        im = self.s.imagery
        s2 = im is not None and any(getattr(src, "name", None) == "bngs2" for src in getattr(im, "chain", ()))
        try:
            res = await asyncio.get_running_loop().run_in_executor(
                None, globemod.build, self.s.out_dir, self.s.vfs_dir, frame, aid, self.s.cache_dir, self.s.net, s2)
        except Exception as e:
            log.warning("globe: %s: %s", type(e).__name__, e)
            return
        if res is not None:
            self.send(dict(res, type="globe", anchorId=aid))

    async def space_clouds(self, msg):
        """The mod's spaceclouds.lua: the cloud shell round the point under a camera far above the clouds (lat, lon,
        alt m above sea level), in anchorId's frame; answered with its files (or nothing: no tile could be had)."""
        aid = msg.get("anchorId")
        try:
            lat, lon, alt = float(msg["lat"]), float(msg["lon"]), float(msg["alt"])
        except (KeyError, TypeError, ValueError):
            return
        if (aid not in self.s.anchors or not all(math.isfinite(v) for v in (lat, lon, alt))
                or abs(lat) > 90 or abs(lon) > 180 or not 0 <= alt <= 2_000_000):
            return
        import spaceclouds as spacecloudsmod
        frame = self.s.anchors[aid].frame
        sun = None                              # (the game's sun seen from there: its night side's lights follow it)
        try:
            az, el = float(msg["sunAz"]), float(msg["sunEl"])
            if math.isfinite(az) and math.isfinite(el) and -90 <= el <= 90:
                sun = spacecloudsmod.subsolar_from(lat, lon, az, el)
        except (KeyError, TypeError, ValueError):
            pass
        try:
            res = await asyncio.get_running_loop().run_in_executor(
                None, spacecloudsmod.build, self.s.out_dir, self.s.vfs_dir, frame, lat, lon, alt, self.s.net, sun)
        except Exception as e:
            log.warning("space clouds: %s: %s", type(e).__name__, e)
            return
        if res is not None:
            self.send(dict(res, type="space_clouds", anchorId=aid))

    async def terrain_patch(self, msg):
        """The mod's terrainpatch.lua: the ground's collision patch over box (x0, y0, x1, y1, the active anchor's
        frame) under a collision island off the terrain block (collisionfoci.lua); answered with its path and centre
        (or an error)."""
        aid, key = msg.get("anchorId"), msg.get("key")
        try:
            box = tuple(float(msg[k]) for k in ("x0", "y0", "x1", "y1"))
        except (KeyError, TypeError, ValueError):
            return
        if (aid not in self.s.anchors or not isinstance(key, str) or not PATCH_KEY.fullmatch(key)
                or not all(math.isfinite(v) for v in box) or box[2] <= box[0] or box[3] <= box[1]
                or max(abs(v) for v in box) > FOCI_RANGE_M):
            return
        try:
            res = await asyncio.get_running_loop().run_in_executor(None, self.s.build_terrain_patch, aid, key, box)
        except Exception as e:      # the ground not at hand (offline): the mod asks again later
            log.warning("terrain patch %s: %s: %s", key, type(e).__name__, e)
            self.send({"type": "terrain_patch", "anchorId": aid, "key": key, "error": f"{type(e).__name__}: {e}"[:200]})
            return
        if res is not None:
            parts, n = res
            self.send({"type": "terrain_patch", "anchorId": aid, "key": key, "tris": n,
                       "parts": [{"path": p, "x": c[0], "y": c[1]} for p, c in parts]})

    async def app_path(self, msg):
        """The settings page's "Cache folder" and "BeamMP launcher" (apppaths.py, the user 2026-10-25: "Open the
        explorer for that operating system but have a text input for the path as fallback"): what ('cache' or
        'beammp') chosen in the system's window (pick: true) or typed (path), kept for the next start of the app;
        always answered with app_paths (the paths now, and how the choice went). Without what: the paths only. A
        typed path is confirmed in a window outside the game (set_app_path); the system's own window is that already."""
        what = msg.get("what")
        pick, path = msg.get("pick") is True, msg.get("path")
        if what not in ("cache", "beammp") or not (pick or isinstance(path, str)):
            self.send(await self.loop.run_in_executor(None, app_paths_message, self.s.cache_dir, None))
            return
        if pick:
            if self.s.picking:
                self.send(await self.loop.run_in_executor(None, app_paths_message, self.s.cache_dir,
                                                          {"what": what, "ok": False, "text": "a window is already open"}))
                return
            self.s.picking = what
            try:
                self.send(await self.loop.run_in_executor(None, app_paths_message, self.s.cache_dir, None))
                state, path = await self.loop.run_in_executor(None, pick_app_path, what)
            finally:
                self.s.picking = None
            if state != "ok":
                result = {"what": what, "ok": False, "window": state != "none",
                          "text": "nothing chosen" if state == "cancel" else "no file window here: type the path"}
                self.send(await self.loop.run_in_executor(None, app_paths_message, self.s.cache_dir, result))
                return
        # (picked: only for the path the system's window gave just now, never one of the message's)
        result = await self.loop.run_in_executor(None, set_app_path, what, path[:1000], self.s.user_dir,
                                                 self.s.approvals(), pick)
        log.info("app path %s: %s", what, result.get("text"))
        self.send(await self.loop.run_in_executor(None, app_paths_message, self.s.cache_dir, result))

    def on_cache(self, msg):
        """The settings page: capGb sets the cap (0 = unlimited), clear: true empties the cache (but this
        session's files and the gravity model) on an executor; every 'cache' gets the usage back (after a
        clear, with clearedBytes). Without a Cache (Server()'s default): ignored."""
        cache = self.s.cache
        if cache is None:
            return
        cap = msg.get("capGb")
        if cap is not None:
            if isinstance(cap, bool) or not isinstance(cap, (int, float)):
                raise ValueError(f"capGb {cap!r}: a number")
            if cache.set_cap(cap):
                log.info("cache: cap %s (from the mod)", f"{cap:g} GB" if cap else "unlimited")
        if msg.get("clear") is True:
            async def run():
                _, freed = await self.loop.run_in_executor(None, cache.clear)
                self.send(cache.message(cleared=freed))
            self.spawn(run())
        else:
            self.send(cache.message())

    # --- anchors and terrain ------------------------------------------------
    def _progress(self):
        last = [0.0]

        def progress(done, total):      # called from DEM worker threads
            now = time.monotonic()
            if done == total or now - last[0] > 0.25:
                last[0] = now
                self.loop.call_soon_threadsafe(self.status, f"Elevation tiles {done}/{total}")
        return progress

    def far_cover(self, key, info):
        """{far key: m} for the terrain message's `cover`: the exact sink (farfield.cover_sink) of every far tile sent
        under this anchor that lies across the block's edge, against this block's own heights, which the mod uses
        whenever it installs the block (farfield.lua 'partial'; without one it sinks such a tile by its error bound).
        A hard commit does not wait for the far field to split them, and a coarse tile sunk by its error stood through
        the block's road cuts (the user, 2026-11-21: "im driving through the old lod terrain sometimes with the solid
        ground being under it"). Empty in mesh mode (the block is not drawn) and without such tiles (the usual case:
        the commit gate waits for their split). The block's heights come from its .ter, else its PNG (~5 / ~20 ms)."""
        if getattr(self.s, "near_visual", None) not in BLOCK_DRAWN or key[0] != getattr(self, "active", None):
            return {}
        try:
            return self._far_cover(key, info)
        except Exception:               # (never the block's delivery: the mod falls back to the error bound)
            log.exception("far cover of block %s", key)
            return {}

    def _far_cover(self, key, info):
        aid, cx, cy = key[0], float(key[1]), float(key[2])
        half = heightmap.half_extent(self.s.layout.block)
        bx0, by0, bx1, by1 = cx - half, cy - half, cx + half, cy + half
        e = 0.01
        cands = []
        for k, t in self.sent.items():
            if not isinstance(t, farfield.Tile):
                continue
            x0, y0, x1, y1 = t.bbox
            if not (x0 < bx1 - e and bx0 + e < x1 and y0 < by1 - e and by0 + e < y1):
                continue        # (not over the block)
            if x0 >= bx0 - e and y0 >= by0 - e and x1 <= bx1 + e and y1 <= by1 + e:
                continue        # (inside it: hidden or under its floor, the mod's own rule)
            ti = self.s.tiles.get(self.s.far_ck(aid, k))
            if ti is not None and ti.grid is not None:
                cands.append((k, t.bbox, ti.grid))
        if not cands:
            return {}
        n = self.s.layout.block
        hm = None
        try:
            ter = info.get("ter")
            if ter:
                q = np.memmap(os.path.join(self.s.out_dir, ter), dtype="<u2", mode="r", offset=5, shape=(n, n))
            else:
                with Image.open(os.path.join(self.s.out_dir, info["heightmap"])) as im:
                    q = np.asarray(im).astype(np.uint16)[::-1]
            hm = float(info["zBase"]) + q * (float(info["maxHeight"]) / 65536)
        except (OSError, KeyError, ValueError) as ex:
            log.warning("far cover of block %s: no heights (%s)", key, ex)
            return {}
        out = {}
        for k, bb, grid in cands:
            s = farfield.cover_sink(grid, bb, hm, bx0, by0, heightmap.SQUARE)
            if s is not None:
                out[k] = math.ceil(s * 100) / 100
        return out

    def terrain_msg(self, key, info):
        fast.require(578, "terrain message")
        out = fast._ef.terrain_message(self, key, info, heightmap.SQUARE,
                                       surfacemod.message_materials(info.get("layers")))
        cover = self.far_cover(key, info)
        if cover:
            out["cover"] = cover

        lease = getattr(self, "lease", None)
        if lease is not None and not self.closing and not getattr(self, "terrain_unloaded", False) and lease.connection is self:
            paths = [os.path.join(self.s.out_dir, n) for n in block_files(info)]
            if info.get("base") and GROUND_STANDIN.fullmatch(info["base"]):
                paths.extend(self.s._base_paths(info["base"]))
            if getattr(self, "terrain_files", False):
                out["terrainTicket"] = self.s.block_files.hold(lease.token, paths)
            else:
                # An older mod commits a centre, without identifying which same-centre revision
                # it managed to load. Keep every distinct set it might be using until it moves on.
                self.s.block_files.hold_legacy(lease.token, (key[0], int(key[1]), int(key[2])), paths)
            lease.terrain_pinned = True
        return out

    def preload_place(self, msg):
        """A destination picked or pointed at on the world map (mod core.preloadPlace): loaded before the teleport is
        asked for (preload.Preloader, on this event loop). hover: a search result, saved or recent place the pointer
        rests on (the light part only)."""
        try:
            lat, lon = float(msg["lat"]), float(msg["lon"])
        except (KeyError, TypeError, ValueError):
            return
        if not (math.isfinite(lat) and math.isfinite(lon) and -90.0 <= lat <= 90.0):
            return
        if not PRELOAD:                 # (off: a pick as before, a hover nothing)
            if msg.get("hover") is not True:
                Connection.preload_place_dev(self, msg)
            return
        self.s.preloader().request(lat, (lon + 180.0) % 360.0 - 180.0, "hover" if msg.get("hover") is True else "pick")

    def preload_place_dev(self, msg):
        """(BNE_PRELOAD off: as before the preload redesign.) A destination picked on the world map (its "Teleport
        here?" box, a search result; mod core.preloadPlace): its first block's elevation tiles and the road tiles' map cells (Server.warm_place's, in a frame at the place)
        fetched in the background before the teleport is asked for (the fastest world generators load the destination
        ahead; the user, 2026-11-11: "sub second world gen, even with clear cashe"). One at a time; a newer pick
        replaces a waiting one. Never waits, never builds."""
        try:
            lat, lon = float(msg["lat"]), float(msg["lon"])
        except (KeyError, TypeError, ValueError):
            return
        if not (math.isfinite(lat) and math.isfinite(lon) and -90.0 <= lat <= 90.0):
            return
        lon = (lon + 180.0) % 360.0 - 180.0
        st = self.__dict__.setdefault("_preload", {"next": None, "busy": False, "last": None})
        st["next"] = (lat, lon)
        if st["busy"]:
            return
        st["busy"] = True
        s = self.s

        def run():
            try:
                while st["next"] is not None:
                    la, lo = st["next"]
                    st["next"] = None
                    last = st["last"]
                    if last is not None and abs(last[0] - la) < 1e-3 and abs(last[1] - lo) < 1e-3:
                        continue
                    st["last"] = (la, lo)
                    t0 = time.monotonic()
                    dem_n = cells_n = 0
                    if s.dem is not None:
                        zoom = demmod.zoom_for(la, 1.25, demmod.FINE_ZOOM)
                        reach = s.layout.block * heightmap.SQUARE / 2 + AHEAD_MARGIN_M
                        dem_n, _ = s.dem.prefetch(s.dem.keys_around(la, lo, reach, zoom))
                    spot = SimpleNamespace(frame=geodesy.EnuFrame(la, lo))
                    if s.mapdata is not None:
                        cells_n = s.warm_place(spot, 0.0, 0.0)
                    photo = 0
                    if s.imagery is not None and s.near_visual == "detail":
                        # (the first block's photos: the stand-in's, then its own, so their aerial tiles are on disk
                        # when the teleport asks: a cold Paducah block waited 2.7 s for its stand-in, 2026-11-11)
                        size = s.layout.block * heightmap.SQUARE
                        for px in (QUICK_BASE_PX, BASE_PX):
                            if st["next"] is not None:
                                break           # (a newer pick: that one now)
                            s.imagery.render(spot.frame, -size / 2, -size / 2, size, px, set())
                            photo += 1
                    log.info("preload %.5f, %.5f: %d elevation tiles, %d map cells queued, %d photos (%.1f s)", la,
                             lo, dem_n, cells_n, photo, time.monotonic() - t0)
            except Exception as e:          # (only the head start is lost)
                log.info("preload: %s: %s", type(e).__name__, e)
            finally:
                st["busy"] = False
        threading.Thread(target=run, name="preload-place", daemon=True).start()

    def abandon_old(self, aid, seq=None):
        """A teleport leaves anchor aid: its queued work is dropped (Server.abandoned), unless another connection is
        on it (BeamMP: a player still there); the road plans warmed ahead for it are dropped too. seq: the prepare
        request that departs it (its rollback, unabandon_old; None: the newest). On the small tier's classed road
        processes the queued far geotiles and trees batches of aid go, and those of the anchors this connection left by
        an ordinary rebase that no connection is on, pins or prepares (their in-flight tracker requests outlive the
        rebase: note_rebase; tq435)."""
        if seq is None:
            seq = getattr(self, "_prep_seq", 0)
        guarded = any(c is not self and (getattr(c, "active", None) == aid or aid in getattr(c, "anchor_pins", ()))
                      for c in list(self.s.connections))
        left = getattr(getattr(self.s, "road_pool", None), "place_left", None)
        stale = []
        if left is not None:
            held = set()
            for c in list(self.s.connections):
                held.add(getattr(c, "active", None))
                held.add(getattr(c, "preparing_aid", None))
                held.update(getattr(c, "anchor_pins", ()))
            rebased = self.__dict__.get("rebased_from", set())
            stale = sorted(a for a in rebased if a != aid and a not in held)
            rebased.difference_update(stale)
        gone = {} if self.__dict__.get("abandoned_from") is None else self.abandoned_from
        for a in stale:                 # (the pool only: their other work was never paused)
            gone[a] = (seq, False)
        if not guarded:
            Server.set_abandoned(self.s, add=[aid])
            gone[aid] = (seq, True)
            with self.s.warm_cv:
                self.s.warm_want = []
        if gone:
            self.abandoned_from = gone
        drop = stale + ([] if guarded else [aid])
        if left is not None and drop:   # (the small tier's road processes: queued far geotiles and trees, smallorder)
            n = left(drop)
            for a in drop:
                Server.forget_left_veg_jobs(self.s, a)
            if n:
                log.info("teleport: anchors %s: %d queued far geotile and trees jobs dropped", drop, n)
        if guarded:
            return
        got = self.s.__dict__.pop("v2_cancelled", None)
        if got is not None:             # (BNE_V2_HOST: its scheduler jobs, set_abandoned)
            log.info("teleport: anchor %d's queued work dropped (scheduler: %d queued jobs dropped, %d running "
                     "stopped)", aid, *got)
            return
        log.info("teleport: anchor %d's queued work dropped", aid)

    def unabandon_old(self, seq=None):
        """The teleport did not happen (never committed, failed): the old place's work goes on. seq: the prepare
        request that failed. The newest one (or None) puts back every place left (the mod stays where it is); an
        older, superseded one only the places it departed and no later request departed again (A->B, then A->C
        before B is ready: B failing must not reopen A while C is pending; Codex tq435 round 2). True when nothing
        stays departed."""
        gone = self.__dict__.get("abandoned_from")
        if not gone:
            return True
        if isinstance(gone, (list, tuple, set)):
            gone = {a: (None, True) for a in gone}
        if seq is None or seq == getattr(self, "_prep_seq", 0):
            back = dict(gone)
        else:
            back = {a: v for a, v in gone.items() if v[0] == seq}
        if back:
            server = [a for a, v in back.items() if v[1]]
            if server:
                Server.set_abandoned(self.s, remove=server)
            pool_back = getattr(getattr(self.s, "road_pool", None), "place_back", None)
            if pool_back is not None:   # (the small tier's road processes take the old places' submits again)
                pool_back(list(back))
            rebased = [a for a, v in back.items() if not v[1]]
            if rebased:                 # (still left by a rebase: the next teleport's sweep again)
                self.__dict__.setdefault("rebased_from", set()).update(rebased)
        rest = {a: v for a, v in gone.items() if a not in back}
        self.abandoned_from = rest or None
        return not rest

    def note_rebase(self, old_aid, aid):
        """commit_anchor: this connection moves from old_aid to aid. old_aid is remembered for the next teleport's
        sweep (abandon_old: its far geotiles and trees still queued there); aid, live again, takes its submits on the
        classed road processes (place_back: a swept anchor committed again, the 3D map's car frame)."""
        rebased = self.__dict__.setdefault("rebased_from", set())
        rebased.discard(aid)
        if old_aid is not None and old_aid != aid and old_aid not in getattr(self.s, "abandoned", ()):
            rebased.add(old_aid)        # (not a teleport's departure: that one was dropped and stays left)
        back = getattr(getattr(self.s, "road_pool", None), "place_back", None)
        if back is not None:
            back([aid])

    async def prepare_anchor(self, msg):
        """Every first-ground preparation has progress and a terminal reply, including setup/finalization errors."""
        req = msg.get("requestId")
        progress = {"stage": "preparing", "done": False}
        started = time.monotonic()

        def report():
            self.send({"type": "anchor_progress", "requestId": req, "stage": progress["stage"],
                       "elapsed": round(time.monotonic() - started, 1)})

        async def heartbeat():
            while True:
                await asyncio.sleep(ANCHOR_PROGRESS_S)
                report()

        report()
        tick = asyncio.create_task(heartbeat())
        # (taken right before the try: its _prep_end in the finally then runs on every exit; a raise from report() or
        # create_task above left a running seq behind)
        progress["seq"] = self._prep_begin(req, msg.get("prevId"))
        try:
            await self._prepare_anchor(msg, progress)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("anchor request %s failed during %s", req, progress["stage"])
            if not progress["done"]:
                # (a superseded request's failure keeps the departures a later one holds, and its pause: G3)
                if self.unabandon_old(progress.get("seq")) or progress.get("seq") == getattr(self, "_prep_seq", 0):
                    self.teleport_pending = False
                self.wake.set()
                self.send({"type": "anchor_error", "requestId": req, "stage": progress["stage"],
                           "error": f"{type(e).__name__}: {e}"})
        finally:
            self._prep_end(progress)
            tick.cancel()
            try:
                await tick
            except asyncio.CancelledError:
                pass
            for aid in [aid for aid, a in self.s.anchors_preparing.items() if aid not in self.s.anchors
                        and getattr(a, "prep_req", None) == (id(self), req)]:
                self.s.anchors_preparing.pop(aid, None)     # (a failed one: its grid and tiles are not kept for it)

    def _prep_begin(self, req=None, prev_id=None):
        """A prepare request starts: its seq. The mod keeps ONE pending request (core.lua), so the anchors of the
        finished older requests (replied, never to be committed) are let go now; a running one's at its end. prev_id:
        a request before it still unanswered, asked again by this one as it was late (a rebase, core.lua _resendLateRebase): the
        mod commits whichever answer comes, so that one's anchor is kept as the newest's is."""
        ids = self.__dict__.get("_prep_ids") or {}             # {request id: seq} of the newest and the kept one
        self._prep_seq = getattr(self, "_prep_seq", 0) + 1     # (getattr / setdefault: tests' bare connections)
        prev_id = prev_id if isinstance(prev_id, (int, float, str)) else None
        self._prep_kept = ids.get(prev_id)
        self._prep_ids = {r: q for r, q in ((prev_id, self._prep_kept), (req, self._prep_seq))
                          if q is not None and isinstance(r, (int, float, str))}
        self.__dict__.setdefault("_prep_running", set()).add(self._prep_seq)
        self._unpin_stale()
        return self._prep_seq

    def _prep_end(self, progress):
        """A prepare request's every exit: its anchor's pin goes unless it replied anchor_ready and is still the
        newest request, or the late one that asks again for (then it goes at the commit, at the next request or at the
        disconnect)."""
        firstgroundmod.settle(progress)     # (a first-ground hold no graded block's task took: nothing waits for it)
        seq = progress.get("seq")
        self.__dict__.setdefault("_prep_running", set()).discard(seq)
        aid = progress.get("aid")
        pins = self.__dict__.setdefault("anchor_pins", {})
        if aid is not None and (not progress["done"] or not self._prep_wanted(seq)) and pins.get(aid) == seq:
            del pins[aid]

    def _prep_wanted(self, seq):
        """May the mod still commit the anchor of prepare request seq (the newest, or the one it asks again for)?"""
        return seq == getattr(self, "_prep_seq", 0) or (seq is not None and seq == self.__dict__.get("_prep_kept"))

    def _pin_anchor(self, aid, progress):
        """The anchor a prepare request made: kept from prune until that request's pin goes (_prep_end)."""
        progress["aid"] = aid
        if not getattr(self, "closing", False):
            self.__dict__.setdefault("anchor_pins", {})[aid] = progress.get("seq")

    def _commit_unpin(self, aid):
        """A commit's handoff done (aid active from here on, or unknown): its pin and the finished older ones go."""
        self.__dict__.setdefault("anchor_pins", {}).pop(aid, None)
        self._prep_kept = None              # (one of the two answers is in use: the other's not wanted)
        self._unpin_stale()

    def _unpin_stale(self):
        pins, running = self.__dict__.setdefault("anchor_pins", {}), self.__dict__.get("_prep_running", ())
        for aid in [aid for aid, seq in pins.items() if seq not in running and not self._prep_wanted(seq)]:
            del pins[aid]

    async def _prepare_anchor(self, msg, progress):
        req = msg.get("requestId")
        try:
            lat, lon = float(msg["lat"]), float(msg["lon"])
            if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90):
                raise ValueError
            lim = ANCHOR_CENTRE_MAX
            # the player's spot in the new frame when it is not the origin (BeamMP: a teleport onto another player's
            # anchor, mpsession.adoptAnchor): its ground height is sent instead of the origin's
            place = None
            if msg.get("px") is not None:
                place = (min(max(float(msg["px"]), -lim), lim), min(max(float(msg["py"]), -lim), lim))
            cx = min(max(self.s.snap(_num(msg, "cx", 0.0)), -lim), lim)
            cy = min(max(self.s.snap(_num(msg, "cy", 0.0)), -lim), lim)
        except (KeyError, TypeError, ValueError):
            self.send({"type": "anchor_error", "requestId": req, "error": "invalid lat/lon/cx/cy"})
            return
        lon = (lon + 180.0) % 360.0 - 180.0
        snow = self.s.snow
        old = self.s.anchors.get(self.active)
        if msg.get("purpose") == "view" and old is not None:
            # the 3D map's origin at the view (mod map3d.lua; the user, 2026-11-07: zooming into a spot far from the
            # car "the screen stays black"): the frame only. The car and its block stay in their own frame, hidden,
            # until the map closes; a first block here was built at the clamped car spot, neither the car's nor the
            # view's ground, and took 13 s of a fresh place (Milan) before anything could be drawn
            t0 = time.perf_counter()
            anchor = self.s.new_anchor(lat, lon)
            self._pin_anchor(anchor.id, progress)
            # (its height quantum without the survey: no block is ever driven on in this frame (the car goes back to
            # its own, 'carback'; Drive here is a teleport, a new anchor), and every far tile waited on the survey's
            # DEM, queued behind the last view's road and tree work: Turin's far field started 35 s late, 2026-11-07)
            anchor.q = VIEW_ANCHOR_Q
            self.s.anchors[anchor.id] = anchor
            if self.s.horizon:
                self.s.horizon_grid(anchor, self.eye if self.eye is not None else 0.0)
            log.info("anchor %d (%.5f, %.5f) for the map's view in %.2f s (no block)", anchor.id, lat, lon,
                     time.perf_counter() - t0)
            # (done, the pin handed to the commit, only once the transport took the reply: conn_send is False when it
            # did not, and a raise leaves done False; Codex r259h nit)
            progress["done"] = self.send({"type": "anchor_ready", "requestId": req, "anchorId": anchor.id, "lat": lat,
                                          "lon": lon, "groundZ": None, "floorZ": None, "terrain": None,
                                          "provisional": False, "view": True}) is not False
            return
        # (a session's first place, or a jump: the provisional first block; the mod says so since 1.6.3, a teleport
        # under TELEPORT_PAUSE_M away waited 26 s for a graded first block in Manhattan, 2026-10-25)
        declared = msg.get("purpose") == "teleport"
        teleport = old is None or declared
        pl = self.s.__dict__.get("_preloader")
        if teleport and pl is not None:     # (a preload of another place stops: preload.Preloader.teleport)
            pl.teleport(lat, lon)
        if old is None and not self.s.boost_on:
            # (joining the world: full priority loading as after a teleport, when the player chose it; the user,
            # 2026-10-31: "setting should trigger on joining the world too")
            self.boost_t0 = time.monotonic()
            self.s.load_boost(True, "joining", full_only=True)
        if old is not None:
            la, lo, _ = old.frame.enu_to_geodetic(*self.focus, 0.0)
            if declared or geodesy.haversine_m(float(la), float(lo), lat, lon) > TELEPORT_PAUSE_M:
                teleport = True
                self.teleport_pending, self.teleport_t0 = True, time.monotonic()
                log.debug("teleport to %.5f, %.5f: the old place's work paused", lat, lon)
                self.abandon_old(old.id, progress.get("seq"))
                # the cores lent from the request on, not from the first block's arrival: that block is most of
                # the wait (16.9 s in Baltimore on a Steam Deck, the server on its own 4 CPUs, 2026-10-20)
                self.boost_t0 = time.monotonic()
                self.s.load_boost(True, "teleport")
        # (and a place this connection was still preparing, never committed: a teleport on before the last one came
        # left Wichita Falls's graded first block building 67 s on, Abilene's waiting 61 s behind it, 2026-11-11)
        prev = getattr(self, "preparing_aid", None)
        if prev is not None and prev != self.active and teleport:
            self.abandon_old(prev, progress.get("seq"))
        anchor = self.s.new_anchor(lat, lon)
        self._pin_anchor(anchor.id, progress)
        anchor.ramp = teleport
        if teleport:
            # (a log line only, on a thread: it may read the start's file list from disk; the mode is the start's)
            pool = getattr(self.s, "ui_pool", None)
            if pool is not None:
                try:
                    pool.submit(Server.unbound_place, self.s, lat, lon)
                except RuntimeError:        # (the pool shut down: the server is closing)
                    pass
        self.preparing_aid = anchor.id
        if msg.get("purpose") != "view" and snow is not None and snow.pack is not None:
            await snow.prepare_pack(self, lat, lon)
        if getattr(self, "road_geo", False) and getattr(self, "swap_gen", False) and Server.stale_allowed(self.s):
            # (its last version shown while this one is built, when this one has no first block yet: stale_run)
            self.veg.digests = True
            loop_ = asyncio.get_running_loop()
            anchor.stale_fut = self.s.ui_pool.submit(self.s.stale_probe, anchor, cx, cy)
            anchor.stale_fut.add_done_callback(
                lambda f, a=anchor: loop_.call_soon_threadsafe(self.stale_start, a))
        # a teleport's first block without its road plans, the graded one sent when built (make_provisional)
        provisional = teleport and PROVISIONAL_FIRST and self.s.grading
        if firstgroundmod.wanted(provisional, msg.get("purpose")):
            # (first ground first, before the coarse cover's builds start: they are counted as the cover's from their
            # start. The hold is this request's until its graded block's task has it: _prep_end drops it otherwise)
            self.s.first_ground_begin(anchor, cx, cy)
            firstgroundmod.claim(progress, anchor.id)
        if teleport and FIRST_RAMP and not (self.map_view or self.map_open):
            # the coarse cover to the horizon built while the first block is (FIRST_RAMP: the global tiles, the same for
            # any anchor; they were only asked for at the commit, 4-11 s later), its horizon grid now too (it was asked
            # for after the block: the far field's first 4 s were the 80 km disc)
            anchor.prebuild_focus = tuple(float(v) for v in (place or (cx, cy)))
            anchor.prep_req = (id(self), msg.get("requestId"))
            self.s.anchors_preparing[anchor.id] = anchor
            try:
                if self.s.horizon:
                    self.s.horizon_grid(anchor, self.eye if self.eye is not None else 0.0)
                self.prebuild_coarse(anchor)
            except Exception as e:      # (the commit selects and builds them as before)
                log.warning("anchor %d: coarse far field ahead: %s: %s", anchor.id, type(e).__name__, e)
        # (the map data the first block's grading and the road tiles will ask for, fetched meanwhile)
        asyncio.get_running_loop().run_in_executor(self.s.ui_pool, self.s.warm_place, anchor, cx, cy)
        if teleport:        # (and the shared decision archives' blocks there: the planning reads them from the disk)
            asyncio.get_running_loop().run_in_executor(self.s.ui_pool, self.s.decisions_prefetch, lat, lon)
            if getattr(self.s, "models_ahead", None) is not None:       # (and the 3dmr models' outlines: its own thread)
                self.s.models_ahead.look(lat, lon)
            # (after it: the records of all the region's models, and the outlines of those further off)
            self.s.models_prefetch(lat, lon)
        self.status(f"Building terrain at {lat:.5f}, {lon:.5f}...")
        t0 = time.perf_counter()
        if provisional:     # (the graded one's cells planned meanwhile, a process each: Server.plan_first)
            try:
                self.s.plan_first(anchor, cx, cy)
            except Exception as e:
                log.warning("anchor %d: first block's cells not handed out: %s: %s", anchor.id, type(e).__name__, e)
        if self.s.surface is not None and not provisional:
            # the anchor's first block is built once and kept while the player stands still: give the
            # land cover around it a moment to arrive (blocks built while driving never wait)
            # (on the map's threads: the default pool is full of the old place's road / vegetation builds after a
            # teleport, and this 2 s wait queued behind them for ~25 s, 2026-10-14)
            tw = time.perf_counter()
            progress["stage"] = "land_cover"
            await asyncio.get_running_loop().run_in_executor(self.s.ui_pool, self.s.surface.ready, lat, lon)
            log.info("anchor %s: land cover wait %.2f s", anchor.id, time.perf_counter() - tw)
        progress["stage"] = "terrain"
        pacer.foreground_begin()        # the player waits for this block: the background loops hold (pacer.hold)
        try:
            if provisional:
                info = await await_private_block(self.s, asyncio.get_running_loop().run_in_executor(
                    self.s.hm_pool, self.s.make_provisional, anchor, cx, cy, self._progress(), place or (0.0, 0.0)))
            else:
                info = await self.s.terrain(anchor, cx, cy, self._progress())
        finally:
            pacer.foreground_end()
        progress["stage"] = "finalizing"
        key = (anchor.id, cx, cy)
        anchor.first_terrain = (cx, cy)
        self.s.anchors[anchor.id] = anchor
        self.s.anchors_preparing.pop(anchor.id, None)
        if self.s.horizon:
            # its zmax grid now, before the commit (a far field selected without it is the HORIZON_MIN disc, uncut)
            self.s.horizon_grid(anchor, self.eye if self.eye is not None else 0.0)
        self.s.hm_sent.append(key)
        # groundZ is None when (0, 0) lies outside the block (a resync around a distant player)
        gz = info["groundZ"]
        if place is not None and (not provisional or gz is None):
            # (a provisional block's groundZ is at the place already: ground_z_at carves the sea floor, which waits on
            # the water cells: 30 s of a fresh place's teleport, 2026-10-25)
            gz = await asyncio.get_running_loop().run_in_executor(self.s.ui_pool, self.s.ground_z_at, anchor, *place)
        # in a tunnel: its floor under the ground, sent after (tunnel_floor_late: the mod moves the car down onto it once
        # the tube's collision is there). It was asked only at the origin of a full block, and since snapped anchors and
        # provisional first blocks (2026-10-25) a teleport into a tunnel left the car on the hill over it.
        floor_z = None
        log.info("anchor %d (%.5f, %.5f) ready in %.2f s, terrain at (%.0f, %.0f), groundZ %s; dem %s",
                 anchor.id, lat, lon, time.perf_counter() - t0, cx, cy,
                 "n/a" if gz is None else f"{gz:.1f}",
                 self.s.dem.stats_snapshot())
        ready = {"type": "anchor_ready", "requestId": req, "anchorId": anchor.id, "lat": lat, "lon": lon,
                 "groundZ": gz, "floorZ": floor_z, "terrain": self.terrain_msg(key, info), "provisional": provisional}
        if place is not None:           # (the player's spot off the origin, echoed: core places the car there)
            ready["px"], ready["py"] = place
        try:                            # the place's Koppen-Geiger class: the trees' leaf cycle (seasonlook.lua)
            import climate
            ready["koppen"] = int(climate.koppen_at(lat, lon))
        except Exception as e:          # (no class: the mod keeps the full cycle)
            log.warning("koppen at the anchor: %s", e)
        import leafcycle
        if leafcycle.enabled():         # BNE_LEAF_CYCLE with Winter: the place's leaf calendar (baretrees.lua: each tree's dates)
            try:
                ready["leaf"] = leafcycle.anchor_leaf(lat, gz, ready.get("koppen"))
            except Exception as e:      # (none: the bare trees by the season's amount)
                log.warning("leaf calendar at the anchor: %s", e)
        if self.s.gas_stations:         # the shapes of the region's gas stations, preloaded (only that region's)
            ready["fuelShapes"] = gasstationsmod.style_shapes(gasstationsmod.style_of(lat, lon))
        progress["done"] = self.send(ready) is not False     # (see the view reply: only a reply the transport took)
        self.status(f"Terrain ready ({time.perf_counter() - t0:.1f} s)")
        if gz is not None and declared:     # (a player's teleport: not a rebase while driving, nor the level start)
            self.spawn(self.tunnel_floor_late(anchor, place or (0.0, 0.0), gz))
        if provisional:
            # The first block is never in the follow cache. Its delivery already owns the files,
            # even if this connection disconnects before its refinement task gets its first turn.
            self.s.retire_terrain(block_files(info))
            self.note_provisional(anchor, key, info)
            task = self.spawn(self.refine_first(anchor, cx, cy, info, t0))
            if task is not None:        # (the hold is its task's from here: firstground.settle)
                firstgroundmod.settle(progress, task)

    async def tunnel_floor_late(self, anchor, place, gz):
        """A teleport's spot in a tunnel: its floor (more than TUNNEL_FLOOR_UNDER_M under the ground gz there) sent as
        'tunnel_floor' (core.floorCheck sets the car down on it once the tube collides); nothing when none."""
        e, n = float(place[0]), float(place[1])
        fl = await asyncio.get_running_loop().run_in_executor(self.s.ui_pool, self.s.tunnel_floor, anchor, e, n)
        if fl is None or fl >= gz - TUNNEL_FLOOR_UNDER_M:
            return
        z = round(fl + gradingmod.ROAD_LIFT, 3)
        log.info("anchor %d: in a tunnel at (%.0f, %.0f), its floor %.1f under the ground %.1f", anchor.id, e, n, z, gz)
        self.send({"type": "tunnel_floor", "anchorId": anchor.id, "floorZ": z, "x": round(e, 3), "y": round(n, 3)})

    async def refine_first(self, anchor, cx, cy, provisional, t0):
        """The graded first block (roads levelled, tunnels, the sea floor) in place of the provisional one: built as
        any block, sent as terrain_refresh (the mod swaps it in while that block is still its own). The provisional
        files are deleted a while later (the game may still be reading them)."""
        key = (anchor.id, cx, cy)
        info = None
        self.refining.add(key)              # (the loading line's ground: send_progress)
        try:
            info = await self.s.terrain(anchor, cx, cy)
            firstgroundmod.GATE.ground(anchor.id)       # (out: the near jobs first now, then the far tiles)
        except poolsmod.Abandoned:
            log.info("graded first block %s dropped: a teleport left it", key)
            return
        except Exception:
            log.exception("graded first block %s failed (the provisional one stays)", key)
            return
        finally:
            self.refining.discard(key)
            if info is None:
                firstgroundmod.GATE.drop(anchor.id)     # (failed or left: nothing waits for it)
                self.retire_provisional(key, provisional)
        self.s.hm_sent.append(key)
        log.info("anchor %d: graded first block in %.2f s after the request", anchor.id, time.perf_counter() - t0)
        self.send({"type": "terrain_refresh", "anchorId": anchor.id, **self.terrain_msg(key, info)})
        self.retire_provisional(key, provisional, info)

    def retire_provisional(self, key, provisional, info=None):
        """Retire every issued paint of this provisional. A game still using one holds its ticket."""
        self.s.retire_terrain(sorted(set(block_files(provisional) + self.graded_sent(key))))
        grounds = self.s.ground_bases.pop(key, [])
        base = info.get("base") if info is not None else None
        paths = [p for g in grounds if g != base for p in self.s._base_paths(g)]
        if paths:
            asyncio.get_running_loop().call_later(PROVISIONAL_KEEP_S, self.s.remove_revision_files, paths)

    async def prepare_terrain(self, msg):
        fast.require(578, "terrain preparation")
        req = msg.get("requestId")
        request = fast._ef.terrain_start(self, msg, _num, log)
        if request is None:
            return
        aid, anchor, cx, cy = request
        gate = getattr(anchor, "swap_gate", None)
        if gate is not None:            # (a generation swap is being staged: no other block until it is committed)
            await gate.wait()
        t0 = time.perf_counter()
        self.terrain_wait += 1
        try:
            job = asyncio.ensure_future(self.s.terrain(anchor, cx, cy))
            prov = await self.provisional_follow(anchor, cx, cy, job)
            if prov is not None:
                fast._ef.terrain_ready(self, req, aid, (cx, cy), prov, True, log, t0)
                self.note_provisional(anchor, (aid, cx, cy), prov)
                return
            try:
                info = await asyncio.wait_for(asyncio.shield(job), TERRAIN_STUCK_S)
            except asyncio.TimeoutError:
                # (a game waited 5 min for one block with nothing in the log, GitHub #263)
                log.warning("terrain request %s still building after %.0f s (waiting on %s): it may be stuck",
                            (aid, cx, cy), time.perf_counter() - t0,
                            self.s.hm_stage.get((aid, cx, cy), "a heightmap worker"))
                info = await job
        except Exception as e:
            fast._ef.terrain_failed(self, req, aid, (cx, cy), e, log)
            return
        info = Server.current_revision(self.s, (aid, cx, cy), info)     # (claimed in this step: round 2 #8)
        fast._ef.terrain_ready(self, req, aid, (cx, cy), info, False, log, t0)

    def _send_terrain_ready(self, req, key, info):
        fast.require(578, "terrain ready delivery")
        fast._ef.terrain_deliver(self, req, key, info)

    async def provisional_follow(self, anchor, cx, cy, job):
        """A follow block's provisional stand-in (PROVISIONAL_FOLLOW_S): None when the graded block came in time (or
        provisional blocks are off), else the provisional block's info, the graded one sent as terrain_refresh when
        built (refine_follow). One provisional build per block (Server.prov_info)."""
        s = self.s
        fast.require(578, "provisional follow")
        if not fast._ef.provisional_eligible(self, anchor, PROVISIONAL_FOLLOW_S, PROVISIONAL_FIRST):
            return None
        key = (anchor.id, cx, cy)
        info = s.prov_info.get(key)     # (asked again: its provisional block at once)
        wait, planned, t_check = 0.0, False, time.perf_counter()
        if info is None:
            # at once where the block's road plans are not made yet (a first visit's cells: 15-120 s of planning);
            # planned, after PROVISIONAL_FOLLOW_S: the graded block is usually quick then, but a first visit's map data
            # (its roads round the block, read on demand) still held one 84 s (nyc_speed.py --cold, 2026-11-02).
            # Raced with the block itself: one built already (the prefetch) goes at once. The check runs on
            # prov_pool and may wait for a planner's lock while a cell is planned: blocks built 15-34 s before their
            # request were answered 2.6-8.8 s after it, each an edge hold at 68 mph (GitHub #725; 11 and 65 s here
            # under load, 2026-11-04). The check gets PROVISIONAL_FOLLOW_S at most: past that it counts as planned,
            # the wait spent.
            pf = asyncio.get_running_loop().run_in_executor(s.prov_pool, s.block_planned, anchor, cx, cy)
            done, _ = await asyncio.wait({job, pf}, timeout=PROVISIONAL_FOLLOW_S, return_when=asyncio.FIRST_COMPLETED)
            if job in done:
                return None
            planned, wait = fast._ef.provisional_wait(pf, pf in done, PROVISIONAL_FOLLOW_S, time.perf_counter() - t_check)
            if pf not in done:
                def slow_check(f, key=key, t=t_check):
                    log.info("block %s: its plan check took %.1f s (a planner busy)", key, time.perf_counter() - t)
                pf.add_done_callback(slow_check)
        done, _ = await asyncio.wait({job}, timeout=wait)
        if done:
            return None
        left = fast._ef.provisional_running(s, key, info, planned, PROVISIONAL_RUNNING_S, time.perf_counter() - t_check)
        if left > 0:
            # (planned and building already: a provisional block beside it took the CPU it needed, finished after it,
            # 150 mph down Midtown on a warm cache 2026-11-02; only if it runs long, a first visit's map data)
            done, _ = await asyncio.wait({job}, timeout=left)
            if done:
                return None
        if info is None:
            prov = asyncio.get_running_loop().run_in_executor(s.prov_pool, s.make_provisional_follow, anchor, cx, cy)
            def discard(fut):
                discard_private_block(s, fut)

            try:
                done, _ = await asyncio.wait({job, prov}, return_when=asyncio.FIRST_COMPLETED)
            except asyncio.CancelledError:
                prov.add_done_callback(discard)
                raise
            if job in done or key in s.prov_info:
                prov.add_done_callback(discard)
                return None if job in done else s.prov_info[key]
            try:
                info = prov.result()
            except Exception:
                log.exception("provisional block %s failed (the graded one is waited for)", key)
                return None
            s.prov_info[key] = info
            refinement = self.spawn(self.refine_follow(anchor, cx, cy, job, info))
            if refinement is not None:
                def cancelled(fut):
                    # Cancellation before the coroutine starts never reaches refine_follow's finally.
                    if fut.cancelled() and s.prov_info.get(key) is info:
                        s.prov_info.pop(key)
                        self.retire_provisional(key, info)
                refinement.add_done_callback(cancelled)
        # A repaint can replace the cached provisional while this request awaits the graded future.
        return s.prov_info.get(key)

    async def refine_follow(self, anchor, cx, cy, job, provisional):
        """The graded follow block in place of its provisional one (as refine_first): sent as terrain_refresh, which the
        mod takes for its committed block or the one it is about to commit."""
        key = (anchor.id, cx, cy)
        info = None
        try:
            info = await asyncio.shield(job)
        except Exception:
            log.exception("graded block %s failed (the provisional one stays)", key)
            return
        finally:
            latest = self.s.prov_info.pop(key, None)
            if latest is not None and latest is not provisional:
                self.s.retire_terrain(block_files(latest))
            if info is None:
                self.retire_provisional(key, provisional)
        self.s.hm_sent.append(key)
        log.info("graded block %s sent in place of its provisional one", key)
        self.send({"type": "terrain_refresh", "anchorId": anchor.id, **self.terrain_msg(key, info)})
        self.retire_provisional(key, provisional, info)

    def commit_anchor(self, aid):
        if aid == self.active:
            return
        if self.teleport_pending:
            self.teleport_pending = False
            self.wake.set()
        self.abandoned_from = None          # (committed: the places left stay left)
        anchor = self.s.anchors.get(aid)
        if anchor is None:
            if getattr(self, "preparing_aid", None) == aid:
                self.preparing_aid = None
            log.warning("commit of unknown anchor %r ignored", aid)
            self._commit_unpin(aid)
            return
        old = self.s.anchors.get(self.active)
        Connection.note_rebase(self, old.id if old is not None else None, aid)     # (tq435: the classed road processes)
        if old is not None:
            # Tiles of the old anchor stay visible (the mod moves them); track their
            # footprints in the new frame so they are removed once covered.
            self.shown = {k: farfield.transform_bbox(old.frame, anchor.frame, bb) for k, bb in self.shown.items()}
            fx, fy, _ = anchor.frame.ecef_to_enu(*old.frame.enu_to_ecef(*self.focus, 0.0))
            self.focus = (float(fx), float(fy))
            if self.view_at is not None:
                # the camera away from the car too (the far field's centre until the next pose: left in the old
                # frame, the far field was selected that far off at the commit and global tiles went and came back,
                # Pikes Peak 2026-10-29)
                vx, vy, _ = anchor.frame.ecef_to_enu(*old.frame.enu_to_ecef(*self.view_at, 0.0))
                self.view_at = (float(vx), float(vy))
            log.debug("commit anchor %d: player at (%.0f, %.0f) in its frame, first terrain %s", aid, fx, fy,
                      anchor.first_terrain)
            if anchor.first_terrain is not None:
                bx0, by0, bx1, by1 = self.s.layout.block_at(*anchor.first_terrain).bbox
                if not (bx0 <= fx <= bx1 and by0 <= fy <= by1):
                    # Not a rebase but a teleport: the mod places the player on the new
                    # anchor's first terrain, and its next pose may come only after that.
                    self.focus, self.vel = (float(anchor.first_terrain[0]), float(anchor.first_terrain[1])), (0.0, 0.0)
                    self.view_at = None
                    self.boost_t0 = time.monotonic()
                    self.s.load_boost(True, "teleport")
                    self.anchor_at = time.monotonic()   # (a new place's first far field: far_first_pending)
        else:
            self.anchor_at = time.monotonic()           # (the session's first place: far_first_pending)
            self.shown = {k: bb for k, bb in self.shown.items() if k[0] in self.s.anchors}
            # No previous frame to map the player from (first anchor, or a resync after a server
            # restart, whose terrain is around the player): start at the anchor's first terrain.
            self.focus = tuple(float(v) for v in anchor.first_terrain) if anchor.first_terrain else (0.0, 0.0)
            self.vel = (0.0, 0.0)
            self.view_at = None
        self.far.cancel(except_aid=aid)  # this connection's waiters; the producers keep their slots until they finish
        # Tiles sent but not swapped in are dropped by the mod at the anchor switch, but for the global ones (any
        # anchor's: the mod keeps them loading, placed into the new anchor; not after a resync, old is None)
        self.far.commit(self.active, old is not None)
        self.active = aid
        # (after `active`: a cover tile's thread that looked in between found nobody waiting for it, Server.cover_waited)
        if getattr(self, "preparing_aid", None) == aid:
            self.preparing_aid = None
        self._commit_unpin(aid)             # (after `active`: a raise before it left the anchor neither pinned nor active)
        self.desired = {}
        old_grid = self.s.horizon_grids.get(old.id) if old is not None else None
        self.prev_horizon = (old.frame, old_grid) if old_grid is not None and old_grid.merc is not None else None
        # (the global far tiles' split state is any anchor's: kept, so their hysteresis holds across the rebase)
        self.refined = {n for n in self.refined if len(n) == 4}
        self.node_changed = {n: t for n, t in self.node_changed.items() if len(n) == 4}
        self.block = self.pending_block = self.predicted_block = None
        if anchor.first_terrain is not None:
            self._set_block(aid, *anchor.first_terrain)
        log.info("commit anchor %d", aid)
        if self.map_view or self.map_open:
            # the 3D map at a new place: coarse first, then finer in steps as each is done (Conn._stream), as map apps
            # load; the finest first left the screen empty for seconds round the first tiles (2026-11-07)
            self.lod_ramp = MAP_RAMP_START
            self.zoom_ref = self.eye        # (the zoom rule's reference: this anchor's own ramp, not a second one)
            self.first_ramp = None
        else:
            # a teleport (driving, not the map's own ramp): the coarse cover of the whole horizon first (FIRST_RAMP)
            # (with global far tiles only: the cover is made of them; an older mod, past Web Mercator or terrain mode
            # load as before)
            self.first_ramp = time.monotonic() if FIRST_RAMP and anchor.ramp and self.global_far else None
        if self.first_ramp is None and not any(getattr(c, "first_ramp", None) is not None for c in self.s.connections
                                               if c is not self) and not self.s.anchors_preparing:
            self.s.coarse_keys.clear()      # (no coarse cover under way: every global tile at its own size)
        if getattr(self, "road_patch", False) and anchor.ramp:
            self.road_cover_aid = aid
        anchor.ramp = False                 # (once: another connection's commit of it, a reconnect, builds as usual)
        self.update_far()

    def _set_block(self, aid, cx, cy):
        self.block = self.s.layout.block_at(cx, cy)
        if self.pending_block == self.block:
            self.pending_block = None
        key = (aid, cx, cy)
        if key in self.s.hm_committed:
            self.s.hm_committed.remove(key)
        self.s.hm_committed.append(key)
        self.s.evict_heightmaps()

    def behind(self):
        """Is the world behind the driving player? The next block asked CATCHUP_AFTER_S ago and not answered yet (still
        building here), or the road tiles round the car not all built. A block answered but not committed is not:
        the mod commits it when the player reaches its commit distance (and its far tiles are live), which more cores
        here do not hasten. Counting it lent half the game's cores to the server again and again in town: blocks
        answered 0-4 s after their request, the boost on 13-22 s after it, at 20-60 mph (Fells Point, 2026-11-07)."""
        if self.pending_block is not None and self.pending_block != self.block and self.pending_at is not None \
                and not getattr(self, "pending_answered", False) \
                and time.monotonic() - self.pending_at > CATCHUP_AFTER_S:
            return True
        if self.s.mapdata is not None:
            try:
                done, want = self.roads.progress(near_m=CATCHUP_ROADS_M)
            except TypeError:           # (a tracker without the radius)
                done, want = self.roads.progress()
            return done < want
        return False

    def hold_boost(self, holding):
        """While the edge guard holds the car for its ground (pose.guardHold), the server on every core and the game on
        its few (Server.split_boost, the full priority split): the game is paused then, and the block it waits for
        came 36 s after a first visit's start at 100 mph with the server's own cores, ~8 s with every core
        (nyc_speed.py --cold 2026-11-02). Back as before HOLD_BOOST_CALM_S after the hold ends."""
        now = time.monotonic()
        if holding:
            self.hold_seen = now
            if not getattr(self, "hold_split", False):
                self.hold_split = self.s.split_boost(True, "edge hold")
        elif getattr(self, "hold_split", False) and now - getattr(self, "hold_seen", 0.0) > HOLD_BOOST_CALM_S:
            self.s.split_boost(False, "hold over")
            self.hold_split = False

    def catch_up(self, speed):
        """The loading boost (Server.load_boost: half of the game's cores lent) while the world is behind a driving
        player, off CATCHUP_CALM_S after it caught up. Not over a teleport's own boost."""
        if CATCHUP_LEND_SHARE <= 0:         # (BNGE_CATCHUP_LEND=0: none)
            return
        if not getattr(self.s, "below_game", BELOW_GAME) and not CATCHUP_LEND_AT_NORMAL:
            # (the server at the game's own priority, "World server priority: normal": its workers on lent game cores
            # took the game's own time; a 6-core player's logs, 1% lows 30-38 fps, 37-44 with "low", Discord
            # 2026-11-06; the user, 2026-11-11: consistency over speed)
            return
        if self.catchup and not self.s.boost_on:
            self.catchup = False            # (ended elsewhere: free to start again)
            _catchup_note(self, False)
        if self.s.boost_on and not self.catchup:
            return
        behind = speed > CATCHUP_MIN_MS and self.behind()
        now = time.monotonic()
        if behind:
            self.caught_up_at = None
            if not self.catchup:
                self.s.load_boost(True, "catching up", half_only=True)
                self.catchup = self.s.boost_on
                self.catchup_since, self.catchup_more = now, False
                if self.catchup:
                    _catchup_note(self, True)
                    log.info("catch-up boost on (%.0f mph; next block asked %.1f s ago)", speed * 2.237,
                             now - self.pending_at if self.pending_at else -1)
            elif not getattr(self, "catchup_more", False) and now - getattr(self, "catchup_since", now) > CATCHUP_MORE_S \
                    and self.s.boost_cpus and not getattr(self.s, "split_on", False):
                # (behind all along: the larger lend, cpupin.boosted's half. A first visit at 100 mph on one core more:
                # the road tiles were never ahead of the car, 216 of 232 polls, nyc_speed.py 2026-11-02)
                try:
                    cpupin.pin_tree(self.s.boost_cpus)
                    self.catchup_more = True
                    log.info("catch-up boost: more cores (behind for %.0f s): CPUs %s", now - self.catchup_since,
                             ",".join(map(str, sorted(self.s.boost_cpus))))
                except OSError as e:
                    log.warning("catch-up boost: %s", e)
                    self.catchup_more = True
        elif self.catchup:
            if self.caught_up_at is None:
                self.caught_up_at = now
            elif now - self.caught_up_at > CATCHUP_CALM_S:
                self.s.load_boost(False, "caught up")
                self.catchup, self.catchup_more = False, False
                _catchup_note(self, False)
                log.info("catch-up boost off (caught up)")

    def release_legacy_terrain(self, current=None):
        lease = getattr(self, "lease", None)
        if lease is None or lease.connection is not self or not lease.terrain_pinned:
            return
        if current is not None and self.swap_token is not None:
            return
        pending = self.pending_block if current else None
        pending_key = (current[0], int(pending.cx), int(pending.cy)) if pending else None
        ready = self.s.block_files.leave_legacy(lease.token, current, pending_key)
        if ready:
            self.s.remove_revision_files(ready)
        lease.terrain_pinned = self.s.block_files.holds(lease.token)

    def commit_terrain(self, msg):
        fast.require(578, "terrain commit")
        fast._ef.terrain_commit(self, msg, _num, log)

    def slots_gone(self, gone):
        """pose.slotsGone [[slot, serial], ...]: the mod's objects (or never-spawned instances) of those far_tile
        messages are gone; a slot whose latest send is among them is no longer held by this game."""
        streamleases.slots_gone(self, gone)

    def far_first_pending(self):
        """Is the far field of the place teleported to last (or the session's first) still to be done, for at most
        FAR_FIRST_HOLD_S? (Not after a rebase: the geotiles are kept across anchors, and a driving far field is
        rarely done.) The least urgent far content (the far building packs, the skyline, the far bridges) waits
        meanwhile: on a cold first visit their map cells for 5 km round the car were fetched and built beside the far
        field's own, which then took 160 s instead of 97 s at Fells Point (2026-11-13, expo O: with the packs the
        far buildings' own tiles were done early, and the skyline and bridges they gated started at once)."""
        at = getattr(self, "anchor_at", None)
        if at is None:
            return False
        return getattr(self, "far_done_at", 0.0) <= at and time.monotonic() - at < FAR_FIRST_HOLD_S

    def far_loading(self):
        """Is the far field round the active anchor still being built or sent (far_done not owed yet)?"""
        return self.far.dirty or self.far.has_inflight()

    def clouds_flag(self):
        from cdn import clouds_on
        self.clouds_check_at = time.monotonic() + 15
        # (the server's own fetcher: a copy of the switch past its TTL is refreshed in the background, cdn.clouds_on)
        self.clouds_on = clouds_on(getattr(self.s, "cache_dir", None), getattr(self.s, "net", None))
        return self.clouds_on

    def on_pose(self, msg):
        fast.require(557, "connection_pose")
        fast._ef.connection_pose(self, msg, globals())

    def wet_packs_due(self):
        """(event loop) The wet packs' readiness to this connection when it changed since what it was sent (hello,
        the last 'wet_packs'): a change the loop could not deliver (before Server.loop was set, a send lost) comes at the
        next pose (Codex round 2 on b6ac08398: otherwise the terrain stayed dry for the whole connection)."""
        if getattr(self.s, "wet_lock", None) is None:
            return
        if getattr(self, "wet_sent", None) == self.s.wet_version:
            return
        self.wet_sent, msg = Server.wet_packs_msg(self.s)
        self.send(msg)

    def _pose_ground(self, aid, x, y, vx, vy, msg):
        self._lane_msg = msg            # (this pose's message: bridge_lane, in _pose_refresh of the same pose)
        self.wet_packs_due()
        self.gravity.on_pose(self, self.s.anchors[aid].frame, x, y, _num(msg, "z", 0.0))
        if self.s.snow is not None:         # (BNE_WINTER only)
            self.snow.on_pose(self, self.s.anchors[aid].frame, x, y, _num(msg, "z", 0.0), aid)
        rstate = getattr(self.s, "roadstate", None)
        if rstate is not None and getattr(self, "road_patch", False):
            rstate.on_pose(self, self.s.anchors[aid].frame, x, y, _num(msg, "z", 0.0), aid)
        self.ground_ahead(aid, x, y, vx, vy)
        self.deck_spans(aid, x, y)
        if self.s.sea is not None:
            self.sea_tiles(aid, x, y)

    def _pose_blocks(self, aid):
        fast.require(588, "terrain pose prediction")
        return fast._ef.follow_pose(self, aid, FRAME_S, FAST_BASE_V, PREFETCH_CHAIN,
                                    (ROUTE_NEAR_M, ROUTE_ALIGN, ROUTE_STEP_M, ROUTE_AHEAD_S, ROUTE_AHEAD_MAX_M))

    def _pose_refresh(self, aid, tree):
        self.maybe_prefetch()
        self.send_ready_set()
        first = self.bridge_lane(aid, tree)
        if aid == self.active and self.following:
            self.s.warm_roads(self.s.anchors[aid], *self.focus, *self.vel, tree=tree, first=first)
            self.s.warm_imagery(self.s.anchors[aid], *self.focus, *self.vel, tree=tree)
            self.s.download_ahead(self.s.anchors[aid], *self.focus, *self.vel, tree=tree)
            self.s.bake_sync(self.s.anchors[aid], *self.focus)
            self.s.models_look(self.s.anchors[aid], *self.focus)
            self.base_refresh(aid)
            self.pads_refresh(aid)
            self.roads_refresh(aid)
            self.prov_refresh(aid)

    def _pose_nav(self, aid):
        if self.s.traffic and aid == self.active and not self.map_view and self.nav_may_start(aid):
            # (centred ahead of a moving car: the minimap's roads, the AI's and the GPS's graph, ran out in front at
            # speed, a graph built round where the car was when it started; the user, 2026-11-04)
            vx, vy = getattr(self, "vel", (0.0, 0.0))
            lead = min(NAV_LEAD_S * math.hypot(vx, vy), NAV_LEAD_MAX_M)
            sp = max(math.hypot(vx, vy), 1e-6)
            cx, cy = self.focus[0] + vx / sp * lead, self.focus[1] + vy / sp * lead
            self.nav.on_pose(self, aid, cx, cy, asyncio.get_running_loop(), self.s.build_navgraph)

    def reach_tree(self, aid):
        """The car's time-to-reach tree for this pose (reach.Tree), or None: the switch off (REACH_ON), no map data or
        native kernel, slower than reach.MIN_V, the block not following the car, the 3D map open, or no road under the
        car. The cells of the graph round the car come in the reach thread (one round at a time)."""
        sp = math.hypot(*self.vel)
        if not REACH_ON or self.s.mapdata is None or sp < reachmod.MIN_V or not self.following or self.map_view \
                or self.map_open or not reachmod.available():
            return None
        anchor = self.s.anchors.get(aid)
        if anchor is None:
            return None
        r = getattr(self, "reach", None)
        if r is None or r.aid != aid:
            r = self.reach = reachmod.Reach(self.s.mapdata, anchor.frame, aid)
        if not r.busy:
            r.busy = True
            x, y, (vx, vy) = self.focus[0], self.focus[1], self.vel

            def run():
                try:
                    r.update_cells(x, y, vx, vy)
                except Exception:
                    log.exception("reach: the road graph's cells")
                finally:
                    r.busy = False
            self.s.reach_pool.submit(run)
        if not getattr(r, "growing", False):
            it = self.__dict__.get("intent")
            pose = (*self.focus, *self.vel)
            route, intent = self.route_xy(aid), (it.value() if it is not None else None)
            at = time.monotonic()           # (the pose's time: the tree's age counts the queue too)
            r.growing = True

            def grow():
                try:
                    if time.monotonic() - at <= reachmod.TREE_MAX_AGE_S:     # (a pose queued too long: not grown)
                        r.grow(*pose, route_xy=route, intent=intent, now=at)   # (its own GROW_EVERY_S check)
                except Exception:
                    log.exception("reach: the time-to-reach tree")
                finally:
                    r.growing = False
            self.s.reach_grow_pool.submit(grow)
        # the latest tree while fresh (TREE_MAX_AGE_S) and grown near where the car is now, else None (distance order)
        return r.current(x=self.focus[0], y=self.focus[1], speed=sp)

    def nav_may_start(self, aid):
        """May the AI graph of anchor aid be built now? Its first one waits until half the road tiles round the car are
        made (or NAV_WAIT_S): it takes a road process for its whole build, and on a teleport the road tiles under the
        car came after it (a Windows PC's two road processes, 2026-10-25)."""
        if self.nav.aid == aid:
            return True                     # (a rebuild as the car moves on: the tiles round it are there)
        t0 = self.nav_wait.get(aid)
        if t0 is None:
            t0 = self.nav_wait[aid] = time.monotonic()
            for k in [k for k in self.nav_wait if k != aid]:
                del self.nav_wait[k]
        done, wanted = self.roads.progress() if self.roads is not None else (0, 0)
        return (wanted > 0 and done * 2 >= wanted) or time.monotonic() - t0 >= NAV_WAIT_S

    def route_xy(self, aid):
        """The last planned GPS route's line in anchor aid's frame ((k, 2), kept per route and anchor), or None."""
        pts = self.route_points
        anchor = self.s.anchors.get(aid)
        if not pts or anchor is None or len(pts) < 2:
            return None
        got = getattr(self, "_route_xy", None)
        if got is not None and got[0] == aid and got[1] is pts:
            return got[2]
        ll = np.asarray(pts, np.float64)
        e, n_, _ = anchor.frame.geodetic_to_enu(ll[:, 0], ll[:, 1], 0.0)
        xy = np.stack([np.asarray(e, np.float64), np.asarray(n_, np.float64)], 1)
        self._route_xy = (aid, pts, xy)
        return xy

    def camera_away(self, cam):
        """The point a pose's cam is about when it is more than VIEW_AWAY_M from the car, else None: the 3D map's
        orbit target (tx / ty) when the pose carries one, otherwise the camera's own (x, y) (a free camera, a far
        chase camera). What is drawn follows it: the far field, and the road, tree and far building tiles
        round it as well as round the car; what collides stays round the car (the terrain block, the road and
        building colliders in the tiles round the car, the nav graph). The user, 2026-10-20: "All collision ...
        should be following the car while visual stuff should follow the camera"."""
        fast.require(557, "pose_camera")
        return fast._ef.pose_camera(cam, self.focus, VIEW_AWAY_M)

    @property
    def view_focus(self):
        """Where the far field is centred: the camera when it is away from the car (camera_away), else the car."""
        return self.view_at or self.focus

    def base_refresh(self, aid):
        """Detail mode: the block in use and the one handed out last, if their base photo was rendered before
        all its NAIP tiles were fetched (Server.base_stale) and they are all here now: rendered again (a new
        file name) and sent as block_base. One at a time."""
        s = self.s
        if self.base_busy or not s.base_stale or s.imagery is None or s.near_visual != "detail":
            return
        anchor = s.anchors.get(aid)
        size = s.layout.block * heightmap.SQUARE
        now = _base_clock()
        if getattr(s, "base_backoff", None):        # (a block waits after no progress: its wait ends early on news)
            Connection._base_backoff_probe(self, aid, now)
        fast.require(588, "terrain photo prediction")
        key = fast._ef.photo_refresh_key(self, aid, anchor, now)
        if key is None:
            return
        self.base_busy = True
        # (what it was rendered with last and whether this process said its data is here: photo_refresh_key takes a
        # block whose photo was skipped without asking base_ready; the same pending back from a ready one is no
        # progress, _base_backoff_after. Its mark, the photo size and the block process as at the pick: one changed
        # during the render is news, not taken in as the state the block then waits with)
        before, ready = s.base_pending.get(key), key not in s.base_skipped
        pick = {"mark": getattr(s.base_stale, "marks", {}).get(key), "px": getattr(s, "base_px", None),
                "procs": _base_procs(s), "info": s.hm.get(key)}

        async def run():
            try:
                # its BC7 encode: in the photo process when there is one (in the prefetch lane's, a block ahead waited
                # behind it and came late, 2026-11-05)
                pool = pick["procs"][0]
                rev = next(s.base_rev)
                # (one snow snapshot for the refresh: its key, its render and its store, as _base_photo's; the
                # generation first)
                gen0, snow = getattr(s, "snow_gen", 0), Server.base_snow(s, anchor, key[1], key[2])
                # (its final photo kept in the revisit cache, this version's: taken, not painted again; a block built
                # again whose photo was skipped (a fast player's prefetch) had it painted again every time)
                name, _bk = await self.loop.run_in_executor(s.hm_pool, functools.partial(
                    s._base_from_revisit, anchor, key[1], key[2], [], rev, False, snow=snow))
                kept = name is not None
                # (each step's own faults, in the thread it runs in: revisit.scoped_call)
                bk, f0 = (s.base_revisit_key(anchor, key[1], key[2], snow=snow) if not kept else None), []
                if pool is not None and not kept:
                    # (in the block process: from the finished tiles with the analyses on; they were all rendered
                    # here, 121 of a warm 8 min drive at 150 mph, beside the event loop, 2026-11-04)
                    name, b = await self.loop.run_in_executor(s.hm_pool, functools.partial(
                        revisitmod.scoped_call, s._base_elsewhere, anchor, key[1], key[2], pool, [], False, rev,
                        snow=snow))
                    f0.append(b)
                if name is None and not kept:
                    name, b = await self.loop.run_in_executor(s.hm_pool, functools.partial(
                        revisitmod.scoped_call, s.write_base, anchor, key[1], key[2], pool, rev, snow=snow))
                    f0.append(b)
                snowed = False
                if name is not None and not kept and Server._snow_block_since(s, gen0, key):
                    s.base_stale.add(key)       # (its snow changed since the snapshot: not kept, painted again)
                    bk, snowed = None, True
                info = s.hm.get(key)
                if info is None:
                    return
                if name is None:
                    # A provider has no pixels here yet. Leave other oncoming blocks eligible. (Not a render back with
                    # its pending: a wait after no progress ends, its next one from BASE_BACKOFF_S)
                    getattr(s, "base_backoff", {}).pop(key, None)
                    info["baseRetryAt"] = _base_clock() + 5.0
                    return
                info.pop("baseRetryAt", None)
                old, info["base"] = info.get("base"), name
                if old and old != name and old != s.base_name(key):
                    # (kept until the block goes, prune_hm, with its pack: the mod may still show it a while, its
                    # refresh deferred at speed (core BASE_LATER_MS), and a material rebuild then needs the pack;
                    # deleted here, the game packed the photo again on its main thread, ~0.75 s frames, 2026-11-03)
                    info.setdefault("old_bases", []).append(old)
                after = s.base_pending.get(key)
                if not kept:
                    log.info("base photo of %s rendered again with its NAIP (%s), pending %s (before: %s)", key, name,
                             _pending_names(after), _pending_names(before))
                Connection._base_backoff_after(self, key, anchor, info, not kept and ready and not snowed
                                               and after is not None and after == before, gen0, pick)
                if bk is not None:          # (the place's final photo: a later visit's first takes it, revisit)
                    await self.loop.run_in_executor(s.hm_pool, s._base_keep, anchor, key[1], key[2], bk, name, f0)
                # A predicted block still on the server carries this photo in its first terrain message.
                if key in getattr(s.hm_sent, "ever", s.hm_sent) or key in s.hm_committed:
                    s.note_base(key, name)
                    self.send({"type": "block_base", "anchorId": key[0], "cx": key[1], "cy": key[2],
                               "base": f"{s.vfs_dir}/{name}", "baseSize": size})
                s.base_skipped.discard(key)
            except Exception:
                log.exception("base photo refresh %s", key)
                s.base_stale.discard(key)
                s.base_skipped.discard(key)
                getattr(s, "base_backoff", {}).pop(key, None)
            finally:
                self.base_busy = False
        self.spawn(run())

    def _base_backoff_after(self, key, anchor, info, same, gen0, pick):
        """(base_refresh, its render done) A block still stale after a render back with the pending set it had (same:
        this process said its data is here, nothing new came: no progress) waits before its next try: BASE_BACKOFF_S,
        doubled at each such render to BASE_BACKOFF_MAX_S (info["baseRetryAt"], photo_refresh_key). Anything else
        (progress, another pending set, final, news during the render: a new mark, another photo size or block
        process than at the pick) ends its wait for good. The wait is kept with the block's state as at the pick
        (pick: its mark, the size, the block process) and its hm entry (a block built again starts from
        BASE_BACKOFF_S). Schedules only: the photo is the render's."""
        s = self.s
        bo = getattr(s, "base_backoff", None)
        if bo is None:
            bo = s.base_backoff = {}
        if not same or key not in s.base_stale or info is not pick["info"] \
                or getattr(s.base_stale, "marks", {}).get(key) != pick["mark"] \
                or getattr(s, "base_px", None) != pick["px"] or not _same_procs(_base_procs(s), pick["procs"]):
            bo.pop(key, None)       # (news during the render, the block built again during it too: no wait)
            return
        e = bo.get(key)
        if e is not None and (e["info"] is not info or e["mark"] != pick["mark"] or e["px"] != pick["px"]
                              or e["snow"] != gen0 or not _same_procs(e["procs"], pick["procs"]) or e["unready"]):
            # (its block built again since, or news since its last render the probe did not see: the wait ran out
            # first, the probe looks at waiting blocks only; not its wait)
            e = None
        delay = BASE_BACKOFF_S if e is None else min(e["delay"] * 2, BASE_BACKOFF_MAX_S)
        at = _base_clock() + delay
        bo[key] = {"delay": delay, "anchor": anchor, "info": info, "mark": pick["mark"], "snow": gen0,
                   "px": pick["px"], "procs": pick["procs"], "unready": False, "at": at}
        info["baseRetryAt"] = at
        log.info("base photo of %s: back with the same pending (%s) and nothing new: next try in %.0f s", key,
                 _pending_names(s.base_pending.get(key)), delay)

    def _base_backoff_probe(self, aid, now):
        """(base_refresh, at most every BASE_PROBE_S while a block waits) A waiting block's wait ends early when
        something changed for it: a new mark (BaseStale: the snow, the analyses, another size, its data here),
        the snow or the photo size, or this process's base_ready False and then True (its data came). A block gone (not
        in hm or built again: another hm entry, not stale, its anchor replaced) or no longer in use (this anchor's,
        neither the last committed nor the last handed out) is dropped, its wait too. Every block's wait ends when the
        block process was made again or replaced (_base_procs: a new process has none of the state the renders found
        missing). base_ready asked for this anchor's blocks in use only."""
        s = self.s
        if now < getattr(self, "base_probe_at", 0.0):
            return
        self.base_probe_at = now + BASE_PROBE_S
        bo = s.base_backoff
        marks = getattr(s.base_stale, "marks", None)
        procs = _base_procs(s)
        # (the blocks photo_refresh_key looks at for this anchor: the last committed and the last handed out)
        cur = {h[-1] for h in (s.hm_committed, s.hm_sent) if len(h)}
        for key, e in list(bo.items()):
            info = s.hm.get(key)
            anchor = s.anchors.get(key[0])
            respawned = not _same_procs(procs, e["procs"])
            if info is not e["info"] or anchor is not e["anchor"] or key not in s.base_stale or respawned or \
                    (key[0] == aid and key not in cur):
                # (gone, built again, or no longer looked at: its wait dropped, so a block come back to is tried at
                # once, as before; the dict holds the blocks in use alone. The block process made again: tried at once.
                # Its deadline off the entry in its place too where that is a copy carrying it: a version swap's)
                _base_wait_drop(s, key, info)
                if respawned:
                    log.info("base photo of %s: its block process was made again, its wait ended", key)
                continue
            if key[0] != aid or info.get("baseRetryAt", 0.0) <= now:
                continue            # (another anchor's: its own poses; due: photo_refresh_key takes it)
            news = (marks is not None and marks.get(key) != e["mark"]) or getattr(s, "snow_gen", 0) != e["snow"] \
                or getattr(s, "base_px", None) != e["px"]
            if not news:
                if not s.base_ready(anchor, key[1], key[2]):
                    e["unready"] = True
                    continue
                news = e["unready"]
            if news:
                bo.pop(key, None)
                info.pop("baseRetryAt", None)
                log.info("base photo of %s: something new, its wait ended", key)

    # --- an older version shown while the current one is built (Server.stale_probe) -----------------------------------
    def stale_start(self, anchor):
        if anchor.stale and not self.closing:
            self.spawn(self.stale_run(anchor))

    def stale_keys(self, anchor, quads):
        """[(m from the car, road geotile)] the current version must have before the swap: those sent, those the older
        version lacks and those wanted round the car, nearest first."""
        import geotiles
        tr = self.roads
        ks = set(getattr(tr, "sent", ())) | set(anchor.stale_missing) | set(getattr(tr, "car", ()))
        x, y = self.focus
        out = []
        for k in ks:
            q = quads.get(k)
            if q is None:
                q = quads[k] = geotiles.quad(anchor.frame, *k)
            out.append((float(geotiles.quad_dist(q, x, y)), k))
        out.sort()
        return out

    async def stale_run(self, anchor):
        """An anchor shown from an older version (anchor.stale): the current one's road geotiles built behind it, then
        the swap behind the mod's commit barrier (Server's notes above stale_older; stale_swap). Ends with the anchor
        (a teleport away: nothing swapped)."""
        s, loop = self.s, asyncio.get_running_loop()
        gen = anchor.stale[0]
        t0 = time.monotonic()
        done, flying, tries, later, quads = set(), {}, {}, {}, {}
        why, built = None, [0]
        fails, retry_at = 0, 0.0

        def finish(k, f):
            flying.pop(k, None)
            try:
                ok = (not f.cancelled()) and f.result()
            except Exception as e:
                log.debug("built behind: road geotile %s: %s: %s", k, type(e).__name__, e)
                later[k] = time.monotonic() + 10.0
                ok = False
            if ok:
                done.add(k)
                built[0] += 1
            else:
                tries[k] = tries.get(k, 0) + 1
                if tries[k] >= Server.STALE_TRIES:      # (a build that cannot be kept: built live at the swap)
                    done.add(k)
        while not self.closing:
            await asyncio.sleep(1.0)
            if s.is_abandoned(anchor.id) or anchor.id not in (self.active, getattr(self, "preparing_aid", None)):
                anchor.stale = ()                           # (left: nothing swapped)
                log.info("anchor %d: left while shown from the older version %s", anchor.id, gen["id"])
                return
            if not anchor.stale:
                return
            now = time.monotonic()
            if why is None:
                if getattr(s, "_share_hub", None) is not None:
                    why = "a BeamMP session began"
                elif anchor.stale_why:
                    why = anchor.stale_why
            keys = self.stale_keys(anchor, quads) if getattr(self.roads, "geo", False) else []
            if why is None:
                near = [k for d, k in keys if k in anchor.stale_missing and k not in done and d <= Server.STALE_NEAR_M]
                if near:
                    why = f"road geotile {near[0]} near the car is not in the older version"
            # (all of the older version shown first: once the anchor is the player's and its road tracker has asked
            # for every geotile round the car, sent from the older version or noted missing. Building behind before
            # that took the road processes from the older tiles themselves: 6-18 s for what a warm place has in 4-6)
            tr = self.roads
            settled = (anchor.id == self.active and getattr(tr, "aid", None) == anchor.id and bool(keys)
                       and all(k in tr.sent or k in anchor.stale_missing for k in getattr(tr, "car", ())))
            for _d, k in keys if (settled or why is not None) else ():
                if len(flying) >= Server.STALE_JOBS:
                    break
                if k in done or k in flying or later.get(k, 0.0) > now:
                    continue
                fut = flying[k] = loop.run_in_executor(s.stale_exec(), s.stale_prebuild, anchor, k[0], k[1],
                                                       why is None, *((getattr(self, "road_patch", False),)
                                                       if getattr(s, "roadstate", None) is not None else ()))
                fut.add_done_callback(lambda f, kk=k: finish(kk, f))
            if why is None and (not settled or flying or not all(k in done for _d, k in keys)):
                continue
            if anchor.id != self.active:
                continue                                    # (not committed yet: nothing of it is shown)
            log.info("anchor %d: the swap to the current version begins %.1f s after the older one was shown (%s; "
                     "%d road geotiles built behind, %d of %d ready)", anchor.id, time.monotonic() - t0,
                     why or "all of it is built", built[0], sum(1 for _d, k in keys if k in done), len(keys))
            if time.monotonic() < retry_at:
                continue
            ok = await self.stale_swap(anchor, gen, t0)
            if ok:
                break
            # (the older version stays, whole; never released by a timeout. Tried again as a full swap: later, and
            # only so often unless a block the older version lacks waits for it, Server.stale_wait_swap)
            anchor.stale_held = True
            if getattr(anchor, "stale_terminal", None):
                break
            fails += 1
            retry_at = time.monotonic() + min(120.0, Server.STALE_RETRY_S * fails)
            why = None
            if fails >= Server.STALE_RETRIES and not anchor.stale_why:
                log.info("anchor %d: the swap to the current version failed %d times: the older version stays for "
                         "this anchor", anchor.id, fails)
                break
        import shutil
        if not flying:
            shutil.rmtree(os.path.join(s.root, "stale_scratch"), ignore_errors=True)

    SWAP_BUILD_S = 600.0        # s the swap's own builds (its blocks, the tiles asked again) may take
    SWAP_COMMIT_S = 150.0       # s the mod may take to stage and commit them (its own limits: swapgen.lua MAX_MS)

    def _block_digest(self, info):
        import hashlib
        h = hashlib.sha1()
        for name in (info["heightmap"], info["ter"]):
            try:
                with open(os.path.join(self.s.out_dir, name), "rb") as f:
                    h.update(f.read())
            except (OSError, TypeError):
                h.update(b"?")
        return h.digest()

    async def stale_swap(self, anchor, gen, t0):
        """The swap of an anchor from the older version to the current one, behind the mod's commit barrier: nothing of
        the current version replaces anything shown until ALL of it is staged in the game, then the mod commits it in
        one frame (core.lua 'swap_begin' ... 'swap_done'; roads.lua swapCommit):
          1. the blocks in use are built again (this version's), not sent; one that comes out the same is not part
             of the swap;
          2. 'swap_begin' {gen}; from here every block the mod asks for waits (swap_gate), the anchor's lookups are
             this version's, and the road tracker (GeoTracker.swap) tags the skins it sends (staged hidden by the mod)
             and holds back the content of tiles the mod already has;
          3. the changed blocks sent as terrain_refresh {swap: gen} (held by the mod), every geotile sent asked for
             again (redo_all: only what changed is sent);
          4. 'swap_end' {gen, skins}; the mod answers 'swap_done' {gen, ok} once every staged skin and exact deck
             is made, it has committed them with the terrain in one frame with the car held, and their collision is in
             effect (swapgen.lua); ok false when anything of it failed: it has put the old ground back then;
          5. then the held content (a tile each, replaced as any tile), the trees and the signs again.
        Any failure (a block that cannot be built, the tracker or the mod not done in time, ok false): 'swap_abort',
        the mod drops what it staged, the anchor is the older version's again, whole. -> swapped?"""
        s = self.s
        tr = self.roads
        token = self.swap_serial = getattr(self, "swap_serial", 0) + 1
        keys = []
        for k in list(s.hm_committed)[-1:] + list(s.hm_sent)[-1:]:
            if k[0] == anchor.id and k not in keys and (s.hm.get(k) or {}).get("stale"):
                keys.append(k)
        fresh, olds = {}, {}
        deadline = time.monotonic() + self.SWAP_BUILD_S

        def drop(info):
            s.remove_off_loop(os.path.join(s.out_dir, name) for name in block_files(info))
        gate = anchor.swap_gate = asyncio.Event()
        try:
            # 1. this version's blocks, beside the ones shown
            for key in keys:
                old = s.hm.get(key)
                if not old or not old.get("stale"):
                    continue
                olds[key] = old
                d0 = await self.loop.run_in_executor(s.ui_pool, self._block_digest, old)
                # (built beside the one shown, under names of its own: the shown block's files stay as they are, the
                # mod's rollback installs them again)
                del s.hm[key]
                anchor.stale_fresh.add(key)
                try:
                    build = asyncio.create_task(s.terrain(anchor, key[1], key[2], lane=LANE_PREFETCH))
                    try:
                        info = await asyncio.wait_for(asyncio.shield(build), max(1.0, deadline - time.monotonic()))
                    except (asyncio.CancelledError, asyncio.TimeoutError):
                        # The worker still owns its files. Undo its cache publication and retire just
                        # that candidate when it finishes, even if the swap's connection is gone.
                        def discard(fut, key=key, old=old):
                            if fut.cancelled() or fut.exception() is not None:
                                return
                            result = fut.result()
                            if s.hm.get(key) is result:
                                s.hm[key] = old
                            if result.get("ter") != old.get("ter"):
                                drop(result)
                        build.add_done_callback(discard)
                        raise
                finally:
                    anchor.stale_fresh.discard(key)
                    s.hm.pop(key, None)
                    if old is not None:
                        s.hm[key] = old             # (still the one shown)
                if info.get("stale"):
                    if info.get("ter") != old.get("ter"):
                        drop(info)
                    raise RuntimeError(f"block {key} came from the older version again")
                fresh[key] = (info, False)
                d1 = await self.loop.run_in_executor(s.ui_pool, self._block_digest, info)
                fresh[key] = (info, d0 == d1)
            if self.closing or s.is_abandoned(anchor.id) or anchor.id != self.active:
                raise RuntimeError("the anchor was left")
            # 2. the barrier
            self.swap_done = asyncio.get_running_loop().create_future()
            self.swap_token = token
            anchor.stale = ()
            if hasattr(tr, "swap_begin"):
                if getattr(self, "road_patch", False):
                    tr.swap_begin(token, local=True)
                else:
                    tr.swap_begin(token)
            self.send({"type": "swap_begin", "anchorId": anchor.id, "gen": token})
            # 3. what changed, staged
            blocks = 0
            for key, (info, same) in fresh.items():
                if not same:
                    blocks += 1
                    self.send({"type": "terrain_refresh", "anchorId": key[0], "swap": token,
                               **self.terrain_msg(key, info)})
            if getattr(tr, "geo", False) and hasattr(tr, "redo_all"):
                tr.redo_all()
                local_swap = getattr(self, "road_patch", False)
                while tr.redo or tr.building or (local_swap and not tr.swap_ready()):
                    if tr.swap_error:
                        raise roadsmod.SwapManifestLimit(tr.swap_error)
                    if time.monotonic() > deadline:
                        raise TimeoutError("the road tiles of this version were not all built in time")
                    if self.closing or s.is_abandoned(anchor.id) or anchor.id != self.active:
                        raise RuntimeError("the anchor was left")
                    await asyncio.sleep(0.25)
                if tr.swap_error:
                    raise roadsmod.SwapManifestLimit(tr.swap_error)
                tr.seal_swap()
            staged = getattr(tr, "swap_staged", 0)
            # 4. the mod's commit
            # The count includes staged exact decks. Lua verifies each object before committing.
            self.send({"type": "swap_end", "anchorId": anchor.id, "gen": token, "skins": int(staged)})
            ok = await asyncio.wait_for(self.swap_done, self.SWAP_COMMIT_S)
            if not ok:
                raise RuntimeError("the game could not commit the swap")
        except (Exception, asyncio.CancelledError) as e:
            log.warning("anchor %d: the swap to the current version was given up (%s: %s): the older version stays, "
                        "whole", anchor.id, type(e).__name__, e)
            if isinstance(e, roadsmod.SwapManifestLimit):
                anchor.stale_terminal = str(e)
            self.send({"type": "swap_abort", "anchorId": anchor.id, "gen": token})
            if hasattr(tr, "swap_end"):
                tr.swap_end(False)
            anchor.stale = (gen,)
            for info, _same in fresh.values():
                drop(info)
            if isinstance(e, asyncio.CancelledError):
                raise
            return False
        finally:
            self.swap_token = None
            anchor.swap_gate = None
            gate.set()
        # 5. committed: this version is the anchor's
        for key, (info, same) in fresh.items():
            old = olds.get(key) or {}
            if same:                    # (the mod keeps the block it has: its info without the mark)
                kept = dict(old)
                kept.pop("stale", None)
                _base_wait_drop(s, key, kept)   # (a wait after no progress, base_refresh: the old entry's, not the copy's)
                s.hm[key] = kept
                drop(info)
            else:
                s.hm[key] = info
                s.hm_sent.append(key)
                # (the older block's own files: once the mod no longer needs them for a rollback)
                s.retire_terrain(block_files(old))
        for k in [k for k, info in list(s.hm.items()) if k[0] == anchor.id and info.get("stale")]:
            if k not in s.hm_committed and k not in list(s.hm_sent)[-2:]:
                info = s.hm.pop(k)       # (older blocks nobody shows: built again when asked for)
                s.retire_terrain(block_files(info))
        held = tr.swap_end(True) if hasattr(tr, "swap_end") else 0
        if hasattr(self.veg, "redo_all"):
            self.veg.redo_all()
        self.signs.refresh()
        log.info("anchor %d: the current version swapped in %.1f s after the older one was shown: %d blocks and %d "
                 "skins committed together, %d tiles' content after them; trees and signs sent again where they "
                 "changed", anchor.id, time.monotonic() - t0, blocks, staged, held)
        return True

    def roads_refresh(self, aid):
        """The block in use built again (terrain_refresh) when it was built before every road cell under it was on disk
        (Server.roads_rebuild: surface.Surface.roads leaves a missing cell's roads out and fetches it; the block kept
        grass and gravel on those roads, and their grip, until it was built again: a fast first visit's mountain roads,
        Discord 2026-10-26), once those cells are here. One at a time, at any speed (the car is on it)."""
        s = self.s
        if self.roads_busy or not s.roads_rebuild or s.mapdata is None:
            return
        key = next((k for k in list(s.hm_committed)[-1:] if k in s.roads_rebuild and k[0] == aid), None)
        anchor = s.anchors.get(aid)
        if key is None or anchor is None:
            return
        if getattr(anchor, "stale", ()) or getattr(anchor, "swap_gate", None) is not None:
            return                          # (an older version's block, or a swap under way: only the swap replaces it)
        half = s.layout.block * heightmap.SQUARE / 2
        la, lo, _ = anchor.frame.enu_to_geodetic(np.array([key[1] - half, key[1] + half]),
                                                 np.array([key[2] - half, key[2] + half]), 0.0)
        cells = mapcells.cells_for_bbox(float(np.min(la)), float(np.min(lo)), float(np.max(la)), float(np.max(lo)))
        if (not Server.repaint_due(s, key) or Server.repainting(s, key)
                or (getattr(self, "pads_busy", False) and getattr(self, "pads_key", None) == key)):
            return                          # (its last repaint failed: cooling down, repaint_failed; or one under way)
        need = s.roads_need.get(key, "landcover")
        if need == "seat" and not Server.seat_retry_due(s, key):
            return                          # (backing off: _hm_done)
        if need != "seat" and not all(s.mapdata.has(k, "roads") and (need == "roads" or s.surface is None or s.mapdata.has(k, "landcover"))
                   for k in cells):
            return                          # (not here yet: asked again at the next pose)
        self.roads_busy, self.roads_key = True, key
        s.roads_rebuild.discard(key)

        async def run():
            try:
                # (the prefetch lane's process: a correction of the block in use must not hold up the next one the
                # mod asks for, a first visit's rebuilds queued the follow requests, 2026-11-01)
                info = await asyncio.shield(s.repaint_terrain(anchor, key, s.roads_rebuild))
            except Exception:                   # (its mark back and its cooldown: repaint_terrain, logged there)
                return
            finally:
                self.roads_busy = False
            info = Server.current_revision(s, key, info)
            s.hm_sent.append(key)
            log.info("block %s built again with its roads (their map cells came after it was built)", key)
            self.send({"type": "terrain_refresh", "anchorId": key[0], **self.terrain_msg(key, info)})
        self.spawn(run())

    def note_provisional(self, anchor, key, info):
        """A provisional block sent (the first after a teleport, or a follow block): kept for prov_refresh when it was
        built before its road or land cover cells were on disk."""
        fast.require(578, "provisional terrain sent")
        fast._ef.provisional_sent(self, key, info, L0_REFRESH, block_files, log)

    def graded_sent(self, key):
        """The graded block went for key: no provisional refresh after it (one being built is dropped); the files
        its provisional builds wrote, for deletion after the game has had time to switch."""
        fast.require(578, "graded terrain sent")
        return fast._ef.provisional_graded(self, key)

    def prov_refresh(self, aid, now=None):
        """A provisional block sent before its road / land cover cells were on disk (note_provisional), the graded
        block not sent yet: built again, provisional (blockworker.build: the cached roads painted in and laid flat,
        l0roads.py), once those cells are here, and sent as terrain_refresh (the mod swaps it in while that block is
        its own or pending). Once per block, one at a time; a cold teleport's first block had bare ground under its
        roads until the graded block 60-120 s later (Pittsburgh, 2026-11-11)."""
        fast.require(578, "provisional refresh readiness")
        fast._ef.provisional_refresh(self, aid, now, L0_REFRESH_MAX_S, block_files, provisional_cells_ready)

    async def _prov_refresh_run(self, anchor, key, e):
        s = self.s
        try:
            info = await await_private_block(s, self.loop.run_in_executor(
                s.prov_pool, s.remake_provisional, anchor, key[1], key[2]))
        except Exception:
            log.exception("provisional block %s again with its roads (the old one stays)", key)
            return
        finally:
            self.prov_busy = False
        base = s.base_shown.get(key)
        painted = None

        def discard_paint(future):
            s.remove_off_loop(os.path.join(s.out_dir, n) for n in block_files(info))
            if future is not None and not future.cancelled() and future.exception() is None and future.result():
                name = future.result()       # exclusively this repaint's stand-in and packed copies
                with s.base_lock:
                    grounds = s.ground_bases.get(key, [])
                    if name in grounds:
                        grounds.remove(name)
                        if not grounds:
                            s.ground_bases.pop(key)
                s.remove_revision_files(s._base_paths(name))

        if base and base in s.ground_bases.get(key, ()) and self.prov_live.get(key) is e:
            # (the ground stand-in shown: made again with the roads and land cover now in its layers)
            painted = self.loop.run_in_executor(s.prov_pool, s.write_ground_base, anchor, key[1], key[2], info)
            try:
                base = await asyncio.shield(painted) or base
            except asyncio.CancelledError:
                painted.add_done_callback(discard_paint)
                raise
            except Exception:
                discard_paint(painted)
                raise
        if self.prov_live.get(key) is not e or (base and not os.path.exists(os.path.join(s.out_dir, base))):
            # (the graded block went meanwhile: it is the better one; or the photo shown is gone: not without one)
            discard_paint(painted)
            log.info("provisional block %s built again but not sent (%s)", key,
                     "no longer current" if self.prov_live.get(key) is not e else "its photo is gone")
            return
        fast.require(578, "provisional refresh delivery")
        fast._ef.provisional_publish(self, key, e, info, base, block_files, log)

    def pads_refresh(self, aid, now=None):
        """The block in use built again (terrain_refresh, as refine_first) when gas station pads came in after it was
        built (Server.pads_rebuild: its surface layers then have the forecourt's asphalt, no grass on it; the user,
        2026-10-24: "looks like we painted it but it is still dirt"). Only with the car slower than PADS_REFRESH_MS
        (driving on, the next blocks are built with them) and PADS_SETTLE_S after the last new pad (a tile burst
        brings several); one at a time."""
        s = self.s
        now = time.monotonic() if now is None else now
        if not PADS_REFRESH_IN_USE:
            return
        if (self.pads_busy or not s.pads_rebuild or math.hypot(*self.vel) > PADS_REFRESH_MS
                or now - s.pads_changed_at < PADS_SETTLE_S):
            return
        key = next((k for k in list(s.hm_committed)[-1:] if k in s.pads_rebuild and k[0] == aid), None)
        anchor = s.anchors.get(aid)
        if key is None or anchor is None:
            return
        if getattr(anchor, "stale", ()) or getattr(anchor, "swap_gate", None) is not None:
            return                          # (an older version's block, or a swap under way: only the swap replaces it)
        if (not Server.repaint_due(s, key, now) or Server.repainting(s, key)
                or (getattr(self, "roads_busy", False) and getattr(self, "roads_key", None) == key)):
            return                          # (its last repaint failed: cooling down, repaint_failed; or one under way)
        self.pads_busy, self.pads_key = True, key
        s.pads_rebuild.discard(key)
        why = "new pads on it (%s)" % (", ".join(sorted(getattr(s, "pads_why", {}).pop(key, ()))) or "kind unknown")

        async def run():
            try:
                # (the prefetch lane's process: a correction of the block in use must not hold up the next one the
                # mod asks for, a first visit's rebuilds queued the follow requests, 2026-11-01)
                info = await asyncio.shield(s.repaint_terrain(anchor, key, s.pads_rebuild, why=why))
            except Exception:                   # (its mark back and its cooldown: repaint_terrain, logged there)
                return
            finally:
                self.pads_busy = False
            info = Server.current_revision(s, key, info)
            # (its photo, built with them too, set or cleared its own mark: _base_kept, _base_snow_recheck)
            s.hm_sent.append(key)
            log.info("block %s built again with its gas station pads", key)
            self.send({"type": "terrain_refresh", "anchorId": key[0], **self.terrain_msg(key, info)})
        self.spawn(run())

    def ground_ahead(self, aid, x, y, vx, vy):
        """Send the mod the highest ground near its straight path (groundahead.py; its altitude rule), one
        job at a time; a pose that arrives meanwhile is skipped (the next one comes in 0.5 s)."""
        if self.ground_busy:
            return
        self.ground_busy = True
        frame = self.s.anchors[aid].frame

        async def run():
            try:
                z = await self.loop.run_in_executor(self.s.ground_pool, groundaheadmod.highest, self.s.dem, frame,
                                                    x, y, vx, vy)
                now, last = time.monotonic(), self.ground_sent
                if math.isfinite(z) and (last is None or last[0] != aid or abs(z - last[1]) > GROUND_RESEND_M
                                         or now - last[2] >= GROUND_RESEND_S):
                    self.ground_sent = (aid, z, now)
                    self.send({"type": "ground_ahead", "anchorId": aid, "z": round(z, 1)})
            except Exception as e:      # offline, a DEM failure: the mod keeps following
                log.debug("ground ahead: %s: %s", type(e).__name__, e)
            finally:
                self.ground_busy = False
        self.spawn(run())

    def deck_spans(self, aid, x, y):
        """Send the mod the bridges round the car (deckspans.py; its deck guard, deckguard.lua: the car slowed before a
        deck whose road tile has not come), made again as the car moves on (deckspans.MOVE_M / EVERY_S), one job at a
        time in its own thread; sent only when they changed. Only to a mod that has the guard (hello.deckGuard), with
        map data, for the active anchor while the block follows the car."""
        if not self.deck_guard or self.s.mapdata is None or aid != self.active or not self.following \
                or self.map_view or self.map_open or getattr(self, "teleport_pending", False):
            return
        anchor = self.s.anchors.get(aid)
        if anchor is None:
            return
        d = self.decks
        if d is None:
            d = self.decks = deckspansmod.Spans(self.s.mapdata)
        x, y = self.focus
        if not d.due(aid, x, y):
            return
        d.busy = True
        frame = anchor.frame

        async def run():
            try:
                msg = await self.loop.run_in_executor(self.s.deck_pool, d.make, aid, frame, x, y)
                if msg is not None and aid == self.active:
                    self.send(msg)
            except Exception as e:      # (no spans: the guard does nothing, as before it)
                log.debug("deck spans: %s: %s", type(e).__name__, e)
            finally:
                d.busy = False
        self.spawn(run())

    def bridge_lane(self, aid, tree):
        """The bridge-ahead lane (deckspans.lane_pick, tq304): a bridge's road tile on the car's predicted path within
        deckspans.LANE_S, not yet sent, named in this pose's deckWait when the mod's guard waits on nothing, so the road
        tracker (tracker_pose, right after this in the same pose: host/pose.rs connection_pose) starts it before older
        queued tiles (its deck_first rank); returns the map cells of the first LANE_MAX such tiles for warm_roads'
        order, or None. Called from _pose_refresh, after the reach tree is grown (_pose_blocks). The route it picks from
        is this pose's own: roads.geo_wanted on the frame, focus, velocity and tree road_geo gets right after (the tree
        dropped below reach.MIN_V as there; its tile keys are kept per tree, so road_geo's ask is then a lookup); the
        rule of what it may start is deckspans' (LANE_ON's comment). Scheduling only: the message's other fields, the
        tracker and every job argument are as without it; off (None, the message untouched) by BNGE_BRIDGE_LANE=0, with
        no deck guard / map data / snapshot, for another anchor, while not following, on the map, during a teleport,
        in any generation swap or stale state (deckspans.swap_busy on the tracker, this anchor and this connection:
        from stale_swap's terrain staging on, Codex r304b), while the guard waits on a tile or while the ground is
        built."""
        msg = self.__dict__.pop("_lane_msg", None)
        d = getattr(self, "decks", None)
        lane = getattr(d, "lane", None)
        if msg is None or lane is None or not deckspansmod.LANE_ON or not self.deck_guard \
                or self.s.mapdata is None or aid != self.active or not self.following or self.map_view \
                or self.map_open or getattr(self, "teleport_pending", False):
            return None
        tr = self.roads
        if not getattr(tr, "geo", False):
            return None
        try:
            jobs = self.__dict__.get("lane_jobs")
            if jobs is None:
                jobs = self.lane_jobs = deckspansmod.LaneJobs()
            inflight = jobs.inflight(tr)
            guard = bool(deckspansmod.wait_keys(msg.get("deckWait")))
            x, y = self.focus
            vx, vy = self.vel
            v = math.hypot(vx, vy)
            frame = self.s.anchors[aid].frame
            route_tree = tree if v >= reachmod.MIN_V else None      # (road_geo's own rule)

            def car():
                return roadsmod.geo_wanted(frame, x, y, vx, vy, route_tree)
            path = deckspansmod.lane_path(tree, x, y, vx, vy, deckspansmod.LANE_S * v)
            clock = getattr(tr, "clock", None) or time.monotonic
            key, plan = deckspansmod.lane_pick(tr, aid, x, y, vx, vy, lane, path, car, guard, self.terrain_wait > 0,
                                               clock(), inflight, anchor=self.s.anchors[aid], conn=self)
        except Exception as e:          # (no lane: today's order)
            log.debug("bridge lane: %s: %s", type(e).__name__, e)
            return None
        if key is not None:
            msg["deckWait"] = [geotilesmod.key(*key)]
            jobs.named(key)
            d.stats["lane"] = d.stats.get("lane", 0) + 1
        return [geotilesmod.tile_cell(*k) for k in plan] or None

    def sea_tiles(self, aid, x, y):
        """Send the mod the water tiles around the player (seatiles.plan and plan_lakes; its sea.lua),
        planned again in another 512 m square or after SEA_CHECK_S, sent when the set changed."""
        last, now = self.sea_checked, time.monotonic()
        sq = seatilesmod.square_of(x, y)        # the plan is the same anywhere in this square
        # again after SEA_CHECK_S only when the last plan lacked map data (built meanwhile): a complete one stays
        # (re-planned every 15 s, the rivers' probes were a Steam Deck server's busiest thread, 64 s of a drive)
        if self.sea_busy or (last is not None and last[0] == aid and last[1] == sq
                             and (last[3] or now - last[2] < SEA_CHECK_S)):
            return
        self.sea_busy = True
        self.sea_checked = (aid, sq, now, False)
        missing = [False]               # a cell's map data not at hand for this plan
        frame = self.s.anchors[aid].frame
        sea, dem = self.s.sea, self.s.dem

        async def run():
            try:
                def cell_water(key):    # a cell's water lines if its map data is at hand (else built meanwhile)
                    md = sea.md
                    if not md.has(mapdatamod._key(key), "water"):       # (its file, or its CIP cell, at hand)
                        missing[0] = True
                        sea.warm([(key.x, key.y)])
                        return None
                    return md.cell(key, layers=("water",)).layers.get("water")

                def tiled(la, lo):      # already water as tiles (the sea, lakes; not rivers)
                    d, lv, _ = sea.water(la, lo, wait=False)
                    return np.where(np.isfinite(lv) & ~sea.outline_at(la, lo), d, 0.0)

                def road_clear():   # the roads of the cells at hand around: the rivers keep off them
                    md = sea.md
                    r = riverlinesmod.RADIUS_M + riverlinesmod.PIECE_M
                    la0, lo0, _ = frame.enu_to_geodetic(x - r, y - r, 0.0)
                    la1, lo1, _ = frame.enu_to_geodetic(x + r, y + r, 0.0)
                    try:
                        every = mapcells.cells_for_bbox(float(la0), float(lo0), float(la1), float(lo1), max_cells=256)
                        keys = tuple(key for key in every if md.has(mapdatamod._key(key), "roads"))
                        if len(keys) < len(every):
                            missing[0] = True
                        memo = getattr(self, "_river_clear", None)   # (anchor, cells) -> clearance: built once
                        if memo is not None and memo[0] == (aid, keys):
                            return memo[1]
                        feats = [md.cell(key, layers=("roads",)).layers.get("roads") for key in keys]
                        rc = riverlinesmod.RoadClearance.from_features(frame, feats)
                        self._river_clear = ((aid, keys), rc)
                        return rc
                    except Exception as e:      # no clearance: the widths as measured
                        log.debug("river road clearance: %s", e)
                        return None

                grader = self.s.grader_for(self.s.anchors[aid])

                def lake_ground(la, lo):
                    # the ground as graded under the roads (the terrain block's): a reservoir's tile kept over the
                    # raw DEM flooded Central Park's sunken transverse, graded 1.6 m under its water (2026-10-17)
                    z = dem.sample(la, lo, seatilesmod.LAKE_DEM_ZOOM)
                    return grader.apply(la, lo, z) if grader is not None else z

                def sea_ground(la, lo, size):
                    # the ground under a sea tile at about its samples' spacing (seatiles.plan: land under the sea,
                    # the polders, splits it)
                    n = min(max(size / 32.0, seatilesmod.SEA_SPLIT_SAMPLES[0]), seatilesmod.SEA_SPLIT_SAMPLES[1])
                    z = demmod.zoom_for(float(np.mean(la)), size / n)
                    z = min(max(z, getattr(demmod, "MIN_ZOOM", 0)), demmod.MAX_ZOOM)
                    return dem.sample(la, lo, z)

                def low_roads():    # the roads under the sea round the player (seatiles.low_points): their tiles split
                    md = sea.md
                    r = seatilesmod.LOW_ROAD_RADIUS_M
                    la0, lo0, _ = frame.enu_to_geodetic(x - r, y - r, 0.0)
                    la1, lo1, _ = frame.enu_to_geodetic(x + r, y + r, 0.0)
                    try:
                        every = mapcells.cells_for_bbox(float(la0), float(lo0), float(la1), float(lo1), max_cells=256)
                        keys = tuple(key for key in every if md.has(mapdatamod._key(key), "roads"))
                        if len(keys) < len(every):
                            missing[0] = True
                        # a cell's road points every LOW_ROAD_STEP_M and the raw DEM there, made once per cell for the
                        # anchor (lower Manhattan's 9 cells: 15,000 lines, 162,000 points, ~3.5 s to read and sample)
                        memo = getattr(self, "_sea_low_cells", None)
                        if memo is None or memo[0] != aid:
                            memo = self._sea_low_cells = (aid, {})
                        cells = memo[1]
                        for key in keys:
                            if key in cells:
                                continue
                            lines, bores = [], []
                            f = md.cell(key, layers=("roads",)).layers.get("roads")
                            sub = None if f is None else f.attrs.get("subtype")
                            for i in range(0 if f is None else len(f)):
                                if sub is not None and str(sub[i]) != "road":
                                    continue
                                lines += roadsmod.ground_parts(f, i)
                                bores += roadsmod.tunnel_parts(f, i)
                            pts = seatilesmod.road_points(frame, lines)
                            under = seatilesmod.road_points(frame, bores)
                            bore = np.r_[np.zeros(len(pts), bool), np.ones(len(under), bool)]
                            pts = np.concatenate([pts, under])
                            la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], np.zeros(len(pts)))
                            raw = np.asarray(dem.sample(np.asarray(la, np.float64).reshape(-1),
                                                        np.asarray(lo, np.float64).reshape(-1),
                                                        seatilesmod.LAKE_DEM_ZOOM), np.float64).reshape(-1)
                            if np.isfinite(raw).all():      # (a DEM tile missing: read again next time)
                                cells[key] = (pts, raw, bore)
                        for key in [k for k in cells if k not in keys][:max(0, len(cells) - LOW_ROAD_CELLS)]:
                            del cells[key]
                        got = [cells[key] for key in keys if key in cells]
                        pts = np.concatenate([c[0] for c in got]) if got else np.zeros((0, 2))
                        raw = np.concatenate([c[1] for c in got]) if got else np.zeros(0)
                        bore = np.concatenate([c[2] for c in got]) if got else np.zeros(0, bool)

                        def sea_at(la, lo):
                            return sea.sea_at(dem, la, lo, seatilesmod.SEA_TILE_FLOOR, False)

                        def low_ground(la, lo):
                            # graded under the roads where the road processes have planned already (planned_only:
                            # this thread plans no cells itself: lower Manhattan's 2 km round the player, every cell
                            # planned for it, held it 46 s on a first visit)
                            z = dem.sample(la, lo, seatilesmod.LAKE_DEM_ZOOM)
                            return grader.apply(la, lo, z, planned_only=True) if grader is not None else z
                        return seatilesmod.low_points(frame, x, y, pts, low_ground, sea_at, raw, tunnel=bore)
                    except Exception as e:      # none: the tiles as before
                        log.debug("sea tiles' low roads: %s", e)
                        return None

                def plan():
                    pacer.hold()        # (a teleport's first block first)
                    asked = sea.warm_asked
                    # with the cells at hand (the others are built in the background and used by the
                    # next plan, SEA_CHECK_S later): water appears at once at a new place
                    tiles = (seatilesmod.plan(frame, x, y, lambda la, lo, size: sea.sea_at(dem, la, lo, size, False),
                                              ground_at=sea_ground,
                                              low_roads_xy=low_roads if seatilesmod.LOW_ROADS_ON else None)
                             + seatilesmod.plan_lakes(frame, x, y, lambda la, lo: sea.lake_at(la, lo, False),
                                                      lake_ground))
                    def carved(la, lo):     # the river beds' level (seacarve), NaN elsewhere
                        lv = sea.water(la, lo, wait=False)[1]
                        return np.where(sea.outline_at(la, lo), lv, np.nan)
                    rivers = riverlinesmod.plan(frame, x, y, cell_water, tiled,
                                                lambda la, lo: dem.sample(la, lo, riverlinesmod.DEM_ZOOM),
                                                sea.outline_at, level_at=carved, road_clear=road_clear())
                    import drivefeat        # (BNE_UNPAVED: the mapped fords' water over their dipped roads)
                    if drivefeat.UNPAVED:
                        try:
                            rivers = list(rivers) + drivefeat.ford_rivers(
                                sea.md, frame, x, y,
                                lambda la, lo: (grader.apply(la, lo, dem.sample(la, lo, riverlinesmod.DEM_ZOOM),
                                                             planned_only=True) if grader is not None
                                                else dem.sample(la, lo, riverlinesmod.DEM_ZOOM)),
                                lambda la, lo: dem.sample(la, lo, riverlinesmod.DEM_ZOOM))
                        except Exception as e:      # (no fords' water rather than no rivers)
                            log.debug("ford water: %s: %s", type(e).__name__, e)
                    shores = seacarvemod.shore_plan(frame, x, y, sea)     # (the mod's shore sound)
                    return tiles, rivers, shores, not missing[0] and sea.warm_asked == asked
                tiles, rivers, shores, complete = await self.loop.run_in_executor(self.s.sea_pool, plan)
                if complete and self.sea_checked is not None and self.sea_checked[:2] == (aid, sq):
                    self.sea_checked = (aid, sq, self.sea_checked[2], True)
                msg = ([t.to_msg() for t in tiles], [r.to_msg() for r in rivers], shores)
                if self.sea_sent is None or self.sea_sent[0] != aid or self.sea_sent[1] != msg:
                    self.sea_sent = (aid, msg)
                    self.send({"type": "sea", "anchorId": aid, "tiles": msg[0], "rivers": msg[1], "shores": msg[2]})
            except Exception as e:      # offline, no map data: no water tiles
                log.debug("sea tiles: %s: %s", type(e).__name__, e)
            finally:
                self.sea_busy = False
        self.spawn(run())

    def update_eye(self, frame, x, y, msg):
        """M1h: the eye's height above sea level from a pose in `frame` (the pose's anchor): the camera's
        z, else EYE_ABOVE_PLAYER over the player's. The frame's z is the height above the anchor's
        tangent plane, whose origin is at sea level, so the exact geodetic height adds the d²/2R the
        plane lies above the ellipsoid at the player (17.7 m at 15 km). Quantised (EYE_STEP)."""
        fast.require(557, "pose_eye")
        fast._ef.pose_eye(self, frame, x, y, msg, globals())

    def send_ready_set(self):
        """'terrain_ready_set' {anchorId, centres}: the blocks of the active anchor built already, within READY_SET_M of
        the player (the mod asks for one of them instead of its own target when it is close: follow.preferReady), when
        that set changed."""
        fast.require(578, "terrain ready set")
        fast._ef.terrain_ready_set(self, READY_SET_M)

    def maybe_prefetch(self):
        """Speculatively build the terrain the mod is about to ask for: the predicted block, and a fast player's chain
        after it (PREFETCH_CHAIN), in order, PREFETCH_PARALLEL at once."""
        anchor = self.s.anchors.get(self.active)
        if anchor is None:
            return
        want = [b for b in [self.predicted_block] + list(getattr(self, "predicted_chain", ())) if b is not None]
        busy = getattr(self, "prefetch_busy", None)
        if busy is None:
            busy = self.prefetch_busy = set()
        at = getattr(self, "predicted_at", {})
        now = time.monotonic()
        wat = self.__dict__.setdefault("chain_wanted_at", {})
        for b in want:                  # (Server.block_unwanted)
            wat[(b.cx, b.cy)] = now
        if len(wat) > 256:
            self.chain_wanted_at = {k: t for k, t in wat.items() if now - t <= 60.0}
        for b in want:
            if len(busy) >= PREFETCH_PARALLEL:
                return
            key = (anchor.id, b.cx, b.cy)
            if key in busy or self.s.terrain_cached(key):
                continue
            if self.ready_will_do(anchor, b, at.get((b.cx, b.cy)), busy):
                continue
            busy.add(key)
            self.prefetching = True

            async def run(cx=b.cx, cy=b.cy, key=key):
                try:
                    await self.s.terrain(anchor, cx, cy, lane=LANE_PREFETCH)
                    log.debug("prefetched terrain (%d, %.0f, %.0f)", anchor.id, cx, cy)
                except poolsmod.Abandoned:
                    pass                        # (a teleport left it, or the car went on: not wanted any more)
                except Exception:
                    log.exception("terrain prefetch failed")
                finally:
                    busy.discard(key)
                    self.prefetching = bool(busy)
            self.spawn(run())

    def ready_will_do(self, anchor, b, where, busy):
        """Would the mod take a block built (or being built) already instead of predicted block b (follow.lua
        preferReady: within READY_STEPS grid steps of its target, the player within reach of it where it asks)? Then b
        is not built: each pose's prediction a grid step off the last built another block, 55 built for 24 asked for
        at 150 mph down Midtown (nyc_speed.py 2026-11-02)."""
        fast.require(578, "terrain ready block selection")
        return fast._ef.terrain_ready_near(self, anchor, b, where, busy, READY_STEPS)

    # --- far field ----------------------------------------------------------

    def prebuild_coarse(self, anchor):
        """A teleport's coarse cover built ahead while its first block is (FIRST_RAMP; earthfast FarState): the builds
        started."""
        return self._far().prebuild_coarse(self, self.s, anchor)

    def update_far(self, gate=False):
        """Recompute the desired set, the swap groups and the build queue; wake the streamer. gate (a pose): not when
        nothing the selection goes by has changed (earthfast FarState.update_far, host/farselect.rs)."""
        self._far().update_far(self, self.s, gate)

    def set_hz_reach(self):
        """The horizon ring's reach for the building distance and the fixed view distance now (bldhz.reach); turned off
        (Near), every horizon tile the mod has is dropped and the builds in flight left unwanted (Codex review: the
        poses stop at reach 0, and the drops happen in them)."""
        tr = getattr(self, "bldhz", None)
        if tr is None:
            return
        tr.send_m = bldhzmod.reach(self.building_scale, getattr(self, "view_cap", None))
        tr.drop_m = tr.send_m + bldhzmod.DROP_EXTRA_M
        if tr.send_m <= 0:
            tr.drop_all(self)

    def building_reach(self):
        """The far buildings' and the skyline's send distances: the graphics setting's, farther with the 3D map open as
        the eye rises (the user, 2026-11-07: "make buildings start rendering further out"), at most MAP_BLD_*_MAX_M."""
        _graphics_kernel().world_building_reach(self)

    def far_reach(self):
        """The far buildings' send distance (the packs' with packs on: buildings.PACK_*)."""
        return (self.bldpack or self.bldfar).send_m

    def set_far_reach(self, far):
        """The far buildings out to far m: the road geotiles' own far tiles within PACK_INNER_M (all of it without
        packs), the packs past it."""
        extra = buildingsmod.FAR_DROP_M - buildingsmod.FAR_SEND_M
        inner = min(far, buildingsmod.PACK_INNER_M) if self.bldpack is not None else far
        self.bldfar.send_m, self.bldfar.drop_m = inner, inner + extra
        if self.bldpack is not None:
            self.bldpack.send_m, self.bldpack.drop_m = far, far + extra
            self.bldpack.inner = (inner, 1)

    # --- the far PVS (farpvs.py) ------------------------------------------------------------------------------------
    def tex_short(self, info, t):
        """A built far tile's texture is less than it should have now: smaller than tile_tex_px, or the coarse cover's
        few photos (FIRST_RAMP) where the tile is not hidden behind terrain (pvs_hidden: those may keep them)."""
        return self.tex_short_many([(info, t)])[0]

    def tex_short_many(self, pairs):
        """tex_short of many (info, tile) pairs, their sizes asked at once (Server.tile_tex_px_many)."""
        anchor = self.s.anchors.get(self.active)
        out = [bool(info.coarse) for info, _t in pairs]
        if anchor is None:
            return out
        idx = [q for q, (info, _t) in enumerate(pairs) if info.tex_px]
        needs = self.s.tile_tex_px_many(anchor, [pairs[q][1] for q in idx]) if idx else []
        for q, need in zip(idx, needs):
            info, t = pairs[q]
            out[q] = info.tex_px < need or (bool(info.coarse) and not self.s.pvs_hidden(anchor, t))
        return out

    def far_lazy_tick(self):
        """The far tiles shown larger than their level's texture get their best photos (the lazy sources) after the near
        ones, nearest first, every FAR_LAZY_EVERY_S at most (earthfast FarState.far_lazy_tick)."""
        self._far().far_lazy_tick(self, self.s)

    def pvs_tick(self):
        """Keep this connection's far PVS (farpvs.Set) current (every pose): drop it when it no longer holds (the
        player out of its square, the camera too high, the 3D map, another anchor), and make the next one in its worker
        when the player's square, eye class or ground step changed. Every change that un-hides tiles re-renders theirs
        (pvs_reveal)."""
        s = self.s
        anchor = s.anchors.get(self.active) if self.active is not None else None
        if not s.pvs_on or anchor is None or self.map_view or self.map_open or s.imagery is None \
                or getattr(self, "eye_now", None) is None:
            self._pvs_drop()
            return
        if s.horizon and anchor.id not in s.horizon_grids and anchor.id not in s.pvs_fields:
            return                          # (its far radius not known yet: rings for the 80 km disc made twice)
        if self.first_ramp is not None and anchor.id not in s.pvs_fields:
            return                          # (a teleport's coarse cover first: the rings' DEM and CPU after it)
        field = s.pvs_field(anchor, self.radius or s.radius)
        if field is None:
            self._pvs_drop()
            return
        x, y = self.view_focus              # (the camera's place when it is away from the car)
        g = field.rings.ground_hi(x, y)
        eye = self.eye_now
        cls = farpvsmod.eye_class_for(eye - g) if g is not None else None
        if cls is None:
            self._pvs_drop()                # (flying, or past the rings: everything visible)
            return
        p = self.pvs
        if p is not None and p.aid == anchor.id and p.eye_class > cls and \
                eye - g > farpvsmod.EYE_CLASSES[cls] / 2:
            cls = p.eye_class               # (down a class only well under it: a camera bobbing at the line)
        if self.pvs is not None and not self.pvs.valid_at(anchor.id, x, y, eye):
            self._pvs_drop()
        cx, cy, half = farpvsmod.region(x, y, *self.vel)
        ppr = self.pvs_ppr()
        key = (anchor.id, cx, cy, half, cls, int(round(g / farpvsmod.GROUND_STEP_M)), ppr)
        if key == self.pvs_key or self.pvs_job is not None:
            return
        self.pvs_key = key

        def make():
            t0 = time.perf_counter()
            n0 = field.computed
            got = farpvsmod.Set(field, cx, cy, half, cls, x, y, g, ppr=ppr)
            s.pvs_stats["sets"] += 1
            s.pvs_stats["viewpoints"] += field.computed - n0
            s.pvs_stats["set_s"] += time.perf_counter() - t0
            return got
        fut = self.pvs_job = asyncio.get_running_loop().run_in_executor(s.pvs_pool, make)

        def done(f):
            if self.pvs_job is f:
                self.pvs_job = None
            if f.cancelled() or f.exception() is not None:
                if not f.cancelled():
                    log.warning("far PVS failed: %r", f.exception())
                self.pvs_key = None
                return
            new = f.result()
            if self.active != new.aid or self.map_view or self.map_open:
                self.pvs_key = None
                return
            old, self.pvs = self.pvs, new
            if FAR_TRACE or old is None:
                hid = sum(1 for k, t in self.desired.items() if s.pvs_hidden(anchor, t))
                log.info("far PVS: square %.0f, %.0f +- %.0f m, eye class %d, %d viewpoints; %d of %d far tiles hidden",
                         new.cx, new.cy, new.half, new.eye_class, new.viewpoints, hid, len(self.desired))
            self.pvs_reveal()
            self.pvs_tick()                 # (the player may have moved on meanwhile)
        fut.add_done_callback(done)

    def pvs_ppr(self):
        """The screen's pixels per radian for the far PVS's texture sizes (pose.cam h / fovDeg), up to the next half
        power of two (a set is made again when it grows past it: a zoomed-in camera), at least farpvs.PPR_MIN."""
        c = self.cam if isinstance(self.cam, dict) else {}
        try:
            h, fov = float(c.get("h") or 0.0), float(c.get("fovDeg") or 60.0)
        except (TypeError, ValueError):
            h, fov = 0.0, 60.0
        ppr = h / (2 * dmath.tan(math.radians(fov) / 2)) if h > 0 and 1.0 < fov < 170.0 else 0.0
        ppr = max(ppr, farpvsmod.PPR_MIN)
        return 2.0 ** (math.ceil(dmath.log2(ppr) * 2) / 2)

    def _pvs_drop(self):
        if self.pvs is not None:
            self.pvs = None
            self.pvs_reveal()
        self.pvs_key = None

    def pvs_reveal(self):
        """Far tiles shown (or sent) with less texture than they should have now (a PVS that no longer hides them):
        stale, re-rendered live nearest first (earthfast FarState.pvs_reveal)."""
        self._far().pvs_reveal(self, self.s)

    def ck(self, key):
        """The server's key of far tile `key` under the active anchor (Server.far_ck: a global tile's names none)."""
        return (GLOBAL_AID, key) if farfield.is_global_key(key) else (self.active, key)

    def eye_clearance(self):
        """The camera's height over the ground under the view (0 below EYE_LOD_MIN_M; earthfast FarState)."""
        return self._far().eye_clearance(self, self.s)

    def lod_px_now(self):
        """This connection's screen-space LOD tau (px; 0: off): the mod's lodPx, else the server's --lod-px."""
        v = getattr(self, "lod_px", None)
        return self.s.lod_px if v is None else v

    def _regroup(self):
        """The swap groups, the sent tiles no group needs (far_remove) and the build order (FarState.regroup)."""
        aid = self.active
        cone = (farfield.view_cone(self.cam)
                if isinstance(self.cam, dict) and getattr(self, "cam_aid", None) == aid else None)
        gate = [b.bbox for b in (self.block, self.pending_block) if b is not None and self.s.near_visual in BLOCK_DRAWN]
        a = self.s.anchors.get(aid)
        self.far.regroup(self, aid, *self.view_focus, None if cone is None else list(cone), gate, self.s.forced_level,
                         None if a is None else (float(a.frame.lat0), float(a.frame.lon0)))

    def graded_top(self):
        """The far levels whose tiles wait for the place's map data (blockworker._far_geometry: graded under the roads
        at levels <= 0, the sea floor carved to seacarve.CARVE_MAX_LEVEL with --sea on); never a global tile."""
        return seacarvemod.CARVE_MAX_LEVEL if getattr(self.s, "sea", None) is not None else 0

    async def stream(self):
        self._stream_waker = None
        try:
            await self._stream()
        except ConnectionError:
            pass
        except asyncio.CancelledError:
            self.far.cancel()
            raise
        except Exception as e:
            # the far field stops for this game (a mixed install: Python and native module of different releases, whose
            # NativeMissing a forced start without main()'s check only meets here; or a bug): logged and told to the
            # game, never only gathered (return_exceptions) at the disconnect, as before (Codex r259b #2)
            log.error("client %s: the far tile stream stopped: %s: %s", self.peer, type(e).__name__, e, exc_info=e)
            try:
                self.status(f"world server error, far tiles stopped: {type(e).__name__}: {e}")
            except Exception:
                pass
            raise
        finally:
            if self._stream_waker is not None:
                self._stream_waker.cancel()
                await asyncio.gather(self._stream_waker, return_exceptions=True)
                self._stream_waker = None

    async def _stream(self):
        """Build the needed tiles by priority, send them, emit swap groups as they complete (the far state machine,
        earthfast.FarState); one task per connection."""
        far = self.far
        while True:
            # Clear before reading the state, so an update from here on wakes us again.
            self.wake.clear()
            anchor = self.s.anchors.get(self.active)
            # While a physics block builds in this process, one far tile at a time: they share the interpreter
            # (GIL), and three far workers made a block build 3-10x slower (landcover 1.4 s vs 0.1 s), too slow
            # to follow a car at 58 m/s (2026-10-12). The far tile finishing next refills the workers.
            workers = HM_BUSY_TILE_WORKERS if self.s.hm_here else self.s.tile_workers
            # (graded tiles: at most GRADED_SHARE of the workers, the rest go on to the ungraded ones meanwhile)
            g_cap = max(1, int(workers * GRADED_SHARE)) if getattr(self.s, "grading", False) else workers
            if anchor is not None and not self.teleport_pending and self.first_ramp is None and \
                    hasattr(self.s, "maybe_restore"):
                self.s.maybe_restore(self, anchor)      # (a cached place's tiles in bulk: farrestore.py)
            # (the coarse cover fetches its few satellite photos itself: no imagery prefetch)
            far.pump(self, self.s, anchor, self.active, self.teleport_pending, workers, g_cap, self.graded_top(),
                     getattr(self.s, "restoring", ()), anchor is not None and self.s.imagery is not None
                     and not self.teleport_pending and self.first_ramp is None)
            whole = anchor is not None and far.whole()
            if whole and getattr(self, "lod_ramp", 1.0) < 1.0 and (self.map_view or self.map_open):
                # (only once a step is whole: stepping on a timer instead left the coarse tiles not built yet out of
                # the next selection, holes in the view for 15 s, Bozeman 2026-11-07)
                self.lod_ramp = min(1.0, self.lod_ramp * MAP_RAMP_STEP)     # (the next, finer step: commit_anchor)
                self.zoom_ref = self.eye    # (each step: what is shown is this eye's; a zoom from here starts over)
                log.info("anchor %d: 3D map detail step x%.2f after %.2f s", anchor.id, self.lod_ramp,
                         time.perf_counter() - far.batch[0])
                self.update_far()
                continue
            # (the full selection does not wait for the first far PVS: built nearest first, its far tiles come after the
            # set is there; held for it, a cold Zermatt's whole horizon was 10 s later, 2026-11-11)
            if anchor is not None and self.first_ramp is not None and (
                    whole or time.monotonic() - self.first_ramp > FIRST_RAMP_MAX_S):
                # (the coarse cover is shown, or it took too long: the full selection now, refined group by group)
                n = far.shown_count(self.active)
                log.info("anchor %d: coarse far field %s in %.2f s (%d of %d tiles shown), the full one next",
                         anchor.id, "whole" if n == len(self.desired) else "given up",
                         time.monotonic() - self.first_ramp, n, len(self.desired))
                self.first_ramp = None
                # (the full selection as an anchor's first: neither the coarse step's changes nor its own hold
                # anything for HOLD_S; held, the next pose's selection kept some nodes of this one, its far_done came
                # before the tiles of the selection that followed, and a rebase sent global tiles again)
                self.s.coarse_keys.clear()      # (their own size from here on: those kept are rendered again)
                self.node_changed, self.desired = {}, {}
                self.update_far()
                self.pvs_reveal()               # (coarse tiles the full selection keeps, in sight: sharpened)
                continue
            if whole:
                far.dirty = False
                n = far.shown_count(self.active)
                self.send(msgs.msg_far_done(anchor.id, n))
                self.far_done_at = time.monotonic()
                if self.map_view or self.map_open:
                    self.zoom_ref = self.eye    # (all shown at this eye's detail: the zoom rule's reference)
                # (full priority: the roads too, on_pose; a catch-up boost is ended by catch_up only: ended here, it
                # stayed off for the rest of a 150 mph drive, its flag still on, 2026-11-02)
                if not self.s.boost_full and not self.catchup:
                    self.s.load_boost(False, "far field done")
                self.status(f"Far field ready ({n} tiles)")
                bs = sorted(self.s.build_stats)
                t0, n_sent, n_swaps = far.batch
                log.info("anchor %d far field done: %d tiles (%d sent, %d swaps in %.2f s; build median %.1f ms)",
                         anchor.id, n, n_sent, n_swaps, time.perf_counter() - t0,
                         1000 * bs[len(bs) // 2] if bs else 0.0)
                log.info("tile build ms (geometry+write / texture) and KB (shape / texture) by level: %s",
                         self.s.level_summary())
                fg = getattr(self.s, "_far_geo_time", None)
                if fg:          # (the far geotiles so far this session: n, s of queue + build by kind)
                    log.info("far geotiles: %s", {k: (v[0], round(v[1], 1)) for k, v in sorted(fg.items())})
                if self.s.imagery is not None:
                    log.info("imagery: %s", self.s.imagery.summary())
                    if self.s.imagery_worker or self.s.base_worker:
                        log.info("imagery in the worker processes: %d far textures (%d after a fetch here), "
                                 "%d base photos", self.s.imagery_worker, self.s.refetched, self.s.base_worker)
                if self.s.retex_stats["started"]:
                    log.info("live retexture: %s, %d waiting", self.s.retex_stats, len(self.s.retex_todo))
                if self.s.pvs_stats["sets"]:
                    log.info("far PVS: %s", {k: round(v, 2) if isinstance(v, float) else v
                                             for k, v in self.s.pvs_stats.items()})
                if not any(ck[0] != anchor.id and ck[0] != GLOBAL_AID for ck in far.shown):
                    self.s.schedule_prune(anchor.id)
            await self.writer.drain()
            if self._stream_waker is None:
                self._stream_waker = asyncio.ensure_future(self.wake.wait())
            done, _ = await asyncio.wait(far.futures() + [self._stream_waker], return_when=asyncio.FIRST_COMPLETED)
            if self._stream_waker in done:
                self._stream_waker = None
            if (self.map_view or self.map_open or self.eye_clearance() > FLY_TEX_EYE_M) and anchor is not None and \
                    time.monotonic() - getattr(self, "_texup_at", 0.0) > MAP_TEX_UPGRADE_S:
                # (the camera turned: tiles shown with a smaller texture than they now need on screen, sharper)
                self._texup_at = time.monotonic()
                cands = []
                for ck in far.shown_cks(anchor.id):
                    info = self.s.tiles.get(ck)
                    if info is None or info.material is None or not info.tex_px or info.tile is None:
                        continue
                    cands.append((ck, info))
                needs = self.s.tile_tex_px_many(anchor, [info.tile for _ck, info in cands]) if cands else []
                for (ck, info), need in zip(cands, needs):
                    if need > info.tex_px:
                        self.s.far_stale(ck, info, pump=False)
            if self.s.retex_todo and (self.map_view or self.map_open):
                self.s._retex_pump()        # (re-renders into the far slots builds left free)
            far.collect(self, self.s, self.active, self.first_ramp is not None, self.s.vfs_dir,
                        self.s.layout.format >= 4)


async def serve(srv, server, restart=None):
    """The game's connections served (srv: the listening asyncio server) until the settings page's "Restart world
    server" resolves server.stop_future (Server.request_restart): then the listener and every connection are closed (the
    game reconnects to the next server), True is appended to restart and this returns, for main_async's clean-up and
    main's exit for the supervisor (srvrestart.py)."""
    server.stop_future = asyncio.get_running_loop().create_future()
    async with srv:
        serving = asyncio.ensure_future(srv.serve_forever())
        try:
            await asyncio.wait((serving, server.stop_future), return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not serving.done():
                serving.cancel()
        if serving.done() and not serving.cancelled() and serving.exception() is not None:
            raise serving.exception()
        if server.stop_future.done():
            if restart is not None:
                restart.append(True)
            srvrestartmod.finish_soon()     # (a stop that hangs still ends, with the restart's exit code)
            log.warning("restart: closing %d connections, the network and the download cache", len(server.connections))
            srv.close()
            for c in list(server.connections):
                c.abort_stream("the world server restarts")
            await asyncio.sleep(0.2)


async def main_async(args, restart=None):
    """The server's run. restart: a list main() reads after it returns: True appended when it stopped for the settings
    page's "Restart world server" (srvrestart.py)."""
    log.info("startup: initializing data services")
    fmt = args.far_format
    if fmt == "cdae":
        v = cdae.engine_version(args.user_dir)
        if v is not None and v != cdae.VERSION_WORD:
            log.warning("the game writes shape version 0x%08x, this server 0x%08x: using DAE far tiles",
                        v, cdae.VERSION_WORD)
            fmt = "dae"
    kfun = None if args.lod_k is None else (lambda lvl: args.lod_k)
    radii = None
    if args.near_radii is not None:
        ml = farfield.MESH_MIN_LEVEL[args.cells]
        radii = {ml: args.near_radii[0], ml + 1: args.near_radii[1]}
    net = netfetch.Fetcher(stats_dir=os.path.join(args.cache_dir, "netstats"), offline=args.offline)
    # (the run's one build of each weekly dataset, decided here and read by every worker process: pagesdata's session,
    # its folder in the environment they inherit; before any manifest is read)
    import pagesdata
    pagesdata.start_session(args.cache_dir)
    # map data (mapdata.py): land cover for the surfaces, roads; one instance shares its cache locks
    mapdata = None
    manifests_wait = None
    try:
        mapdata = (mapdatamod.MapData(args.cache_dir, fetcher=net, use_switch=True)
                   if "on" in (args.surface, args.roads, args.sea, args.trees) else None)
        if mapdata is not None:
            # (versions()' weekly builds decided before the first builds are keyed on them, and before the workers)
            manifests_wait = mapdata.freeze_manifests()
    except BaseException:
        try:
            if mapdata is not None:
                mapdata.close()
        finally:
            net.close()
        raise
    log.info("startup: opening the download cache")
    disk = cachemod.Cache(args.cache_dir, args.cache_cap)
    blockcachemod.configure(disk.cap)       # (the block cache's share of the cap, for the workers too: before they start)
    blockcachemod.warm()
    # (this run's generation in the revisit cache's list: a later version shows this one's places while it builds its own)
    threading.Thread(target=revisitmod.register, args=(args.cache_dir,), daemon=True, name="revisit-generation").start()
    threading.Thread(target=prune_own_caches, args=(args.cache_dir, time.time()), daemon=True,
                     name="cache-prune").start()
    pacer.DUTY = args.background_duty
    global DETAIL_RING_M, AHEAD_ON, ROUTE_AHEAD_ON, ROUTE_AHEAD_MAX_M
    DETAIL_RING_M = args.detail_ring
    AHEAD_ON = args.download_ahead == "on"
    ROUTE_AHEAD_ON = args.route_prefetch == "on" and args.route_prefetch_km > 0
    ROUTE_AHEAD_MAX_M = args.route_prefetch_km * 1000.0
    # (before any worker process starts: they find the downloads' shared counters by name, netstate.ENV)
    if netstatemod.init():
        import atexit
        atexit.register(netstatemod.close)
    import budget
    # (the whole server's memory table and the watchdog's requests: budget.TREE_MB, memwatch.py; workers inherit it)
    if (budget.TREE_MB or budget.LIMIT_MB) and budget.tree_init():
        import atexit
        atexit.register(budget.tree_close)
    if budget.TREE_MB or budget.LOW_FREE_GB:    # (this process's own caches too: budget.tree_publisher)
        budget.tree_publisher()
    log.info("memory: a worker's ceiling %s, caches dropped below %.1f GB free, the whole server's budget %s",
             f"{budget.SHED_MB} MB" if budget.SHED_MB else "none", budget.LOW_FREE_GB,
             f"{budget.TREE_MB} MB" if budget.TREE_MB else "off")
    # (telemetry: every process's per-host download counts, summed by telemetry.Reporter; set before the workers start
    # so they inherit it)
    telemetry_on = earthargs.reports_allowed(args.telemetry, args.offline, os.environ)  # (start_cores published it)
    if telemetry_on:
        import telemetry
        # (this run's own folder: a restart's telemetry never counts the files an older run left again)
        try:
            proc_dir = telemetry.run_proc_dir(os.path.join(args.cache_dir, "netstats", "proc"))
        except OSError:
            proc_dir = os.path.join(args.cache_dir, "netstats", "proc", f"r{os.getpid()}")
        os.environ["BNE_NETSTATS_PROC"] = proc_dir
        netfetch._PROC_DIR = proc_dir
    # (the one-at-a-time export hosts admitted across every process of the server, netfetch.SharedGate: set before the
    # workers start so they inherit it)
    if not os.environ.get(netfetch.SHARED_ENV):
        os.environ[netfetch.SHARED_ENV] = os.path.join(args.cache_dir, "netgate")
    netfetch.SHARED_DIR = os.environ[netfetch.SHARED_ENV]
    log.info("startup: preparing worker processes")
    block_pools, far_pool, photo_pool = [], None, None
    if manifests_wait is not None:              # (the weekly builds decided before any worker can ask: freeze_manifests)
        await asyncio.get_running_loop().run_in_executor(None, manifests_wait)
    snow_pack = None
    if snowmod.WINTER and snowmod.MODE == "real":
        snow_pack = await asyncio.get_running_loop().run_in_executor(None, snowmod.load_pack, net, args.cache_dir)
    plancachemod.start_run(args.cache_dir)      # (before the workers: they inherit the run's id)
    if not sharing_machine() and not os.environ.get("BNE_STAGE_SHARE"):
        # (likewise: no shared road stages on a small machine, here and in the workers; sharing_machine)
        os.environ["BNE_STAGE_SHARE"] = "off"
        plancachemod.STAGE_ON = False
    import roadz as roadzmod
    if roadzmod.PREFETCH_ON:                    # (likewise: the lidar read ahead here, taken by them when on disk)
        os.environ[roadzmod.PREFETCH_ENV] = "1"
    try:                                        # (other versions' shared decision blocks: decisions.py)
        import decisions as decisionsmod
        decisionsmod.prune(args.cache_dir)
    except Exception as e:
        log.info("decisions: prune: %s: %s", type(e).__name__, e)
    try:                                        # (and other lkeys' lidar road heights: lidarz.py)
        import lidarz as lidarzmod
        lidarzmod.prune(args.cache_dir)
    except Exception as e:
        log.info("lidarz: prune: %s: %s", type(e).__name__, e)
    roadsurfmod.mark_run_start()                # (likewise: the photo's road surfaces made before it are this run's)
    airports_db, airports_run = None, False
    if args.airports == "on":       # before any worker pool is made: they grade on exactly these rows (#1588 G design3)
        # (airports_run: the workers' airports init arg, the run file of main's rows; past airportsmod.RUN_LOAD_S or on
        # any failure (None, False): no airports for the whole run, dev's airports-off keys)
        airports_db, airports_run = airportsmod.load_for_run(args.cache_dir, net)
        if airports_db is not None:
            log.info("airports: %s (run file %s)", airports_db.summary(), os.path.basename(airports_run[0]))
    lean = getattr(args, "tier", None) in ("lean", "emergency") and LEAN_POOLS
    # (the compact layout: the lean tiers', and the small tier's (SMALL_COMPACT): a block process for both lanes, the far
    # buildings in the road processes, those replaced after budget.tasks_per_child() jobs once over
    # budget.tasks_keep_mb())
    compact = lean or (getattr(args, "tier", None) == "small" and SMALL_COMPACT)
    procs = lean_processes(getattr(args, "tier", None)) if lean else 4
    if lean:
        log.info("worker processes: %s (a low-memory machine; BNGE_LEAN_PROCS 4, 2 or 1)",
                 {4: "one each for the blocks, the road tiles and the far tiles",
                  2: "one for the road tiles; the blocks and the far tiles in the server's own"}.get(
                      procs, "none: everything in the server's own process"))
    ctx = multiprocessing.get_context("spawn") if args.block_process == "on" and procs > 1 else None
    if ctx is not None and procs > 2:
        for lane in (LANE_REQUEST, LANE_PREFETCH):
            if compact and block_pools:
                # (a lean tier: the prefetch lane in the request lane's process, its blocks after the requested ones:
                # Server.block_shared, submit_low)
                block_pools.append(block_pools[0])
                continue
            if v2host.ON:           # (BNE_V2_HOST: a file of the latest list, no lock a preempted process could hold)
                warm_q = v2host.WarmBoard(os.path.join(v2_warm_dir(), f"warm-{lane}.json"))
            else:
                warm_q = ctx.Queue(maxsize=64)
                # its feeder thread started now, not at the first warm_roads on the event loop: Thread.start waits for
                # the new thread to run, and a loaded machine stalled the loop 3.4 s there at a first visit's first pose
                # (2026-11-04; blockworker._read_warm skips the empty list)
                warm_q.put_nowait((None, 0.0, 0.0, []))
            block_pools.append((v2_pool(
                "block", prefetch_procs() if lane == LANE_PREFETCH else 1,
                v2host.P1 if lane == LANE_PREFETCH else v2host.P0, "block-ahead" if lane == LANE_PREFETCH else "block-req",
                mp_context=ctx, initializer=blockworker.init,
                initargs=(args.cache_dir, args.offline, args.roads == "on",
                          args.grading == "on" and args.roads == "on",
                          args.road_widths == "on" and args.roads == "on", args.surface == "on",
                          warm_q.path if isinstance(warm_q, v2host.WarmBoard) else warm_q,
                          logging.getLogger().level, airports_run, args.sea == "on", 0,
                          roadsmod.ROADS_IN_GROUND, args.gas_stations == "on" and args.roads == "on",
                          args.regional_poles)), warm_q))
        if args.near_visual == "detail" and photo_process():
            # requested blocks' photos and stand-ins in a process of their own (Server._base_process / _stand_in)
            photo_pool = poolsmod.RespawningPool(
                "photo", 1, mp_context=ctx, initializer=blockworker.init,
                initargs=(args.cache_dir, args.offline, args.roads == "on",
                          args.grading == "on" and args.roads == "on",
                          args.road_widths == "on" and args.roads == "on", args.surface == "on", None,
                          logging.getLogger().level, airports_run, args.sea == "on", 0,
                          roadsmod.ROADS_IN_GROUND, args.gas_stations == "on" and args.roads == "on"))
        far_n = max(args.workers, getattr(args, "far_max", args.workers))
        far_base = min(args.workers, FAR_DRIVE)
        # (over_limit_gate, here and for the far buildings: the background pools take one job at a time while the
        # server is over its memory limit, pools.RespawningPool._admit. Never the block lanes, the road tiles, the
        # photos or the late pool: the player's own blocks and the roads under the car wait for those (the late pool:
        # a short-seat block's rebuild a request can join, a live road geotile's retry; Codex r248b P1-3))
        far_kw = dict(mp_context=ctx, initializer=blockworker.init, over_limit_gate=True,
                      initargs=(args.cache_dir, args.offline, args.roads == "on",
                                args.grading == "on" and args.roads == "on",
                                args.road_widths == "on" and args.roads == "on", False, None,
                                logging.getLogger().level, airports_run, args.sea == "on", NICE_FAR,
                                roadsmod.ROADS_IN_GROUND))
        # the processes beyond the driving ones (the 3D map, the loading boost: Server.far_limit) only while used
        # (pools.ElasticPool; BNGE_FAR_ELASTIC=off: all of them for the session, as from 1.9.0 to 1.9.1)
        far_pool = (poolsmod.ElasticPool("far tile", far_base, far_n - far_base, **far_kw)
                    if FAR_ELASTIC and far_n > far_base else poolsmod.RespawningPool("far tile", far_n, **far_kw))
    road_pool = None
    # (bound once: the small tier's compact layout on the local SlotPool route takes its jobs by class; ROAD_ORDER
    # roads-first: the other layouts' road pool on that route, smallorder.py)
    small_order = smallordermod.wanted(getattr(args, "tier", None), compact, v2host.ON, ROAD_SLOTS, ROAD_ORDER)
    if ctx is not None and args.roads == "on" and args.road_processes > 0:
        if small_order == "small":
            log.info("road processes: road tiles first, a trees batch soon, far geotiles after (the small tier)")
        elif small_order:
            log.info("road processes: road tiles first, then trees batches after a %.1f s grace (roads-first order)",
                     smallordermod.GRACE_S)
        road_pool = v2_pool(      # road tiles (blockworker.roads_tile)
            "road tile", args.road_processes, v2host.P1, slots=ROAD_SLOTS, classed=small_order, mp_context=ctx,
            initializer=blockworker.init,
            hung_s=ROAD_TILE_TIMEOUT_S + ROAD_HUNG_EXTRA_S,
            initargs=(args.cache_dir, args.offline, True, args.grading == "on", args.road_widths == "on",
                      args.surface == "on", None, logging.getLogger().level,
                      airports_run, args.sea == "on", NICE_ROADS, roadsmod.ROADS_IN_GROUND,
                      False, args.regional_poles),
            **poolsmod.tasks_per_child_kw(budget.tasks_per_child() if compact else 0, budget.tasks_keep_mb()))
    make_fast_pool = None
    if road_pool is not None:
        def make_fast_pool(n):          # (the saved areas' fast mode: Server.fast_precache)
            return poolsmod.RespawningPool(
                "fast pre-cache", n, mp_context=ctx, initializer=blockworker.init,
                initargs=(args.cache_dir, args.offline, True, args.grading == "on", args.road_widths == "on",
                          args.surface == "on", None, logging.getLogger().level,
                          airports_run, args.sea == "on", NICE_ROADS, roadsmod.ROADS_IN_GROUND,
                          False, args.regional_poles))
    far_bld_pool = None
    if road_pool is not None and args.buildings == "on" and not compact:     # (compact: in the road processes)
        far_bld_pool = poolsmod.RespawningPool(   # far building tiles (blockworker.far_buildings_tile)
            "far building", 1, mp_context=ctx, initializer=blockworker.init, over_limit_gate=True,
            initargs=(args.cache_dir, args.offline, True, args.grading == "on", args.road_widths == "on",
                      args.surface == "on", None, logging.getLogger().level,
                      airports_run, args.sea == "on", NICE_FAR_BUILDINGS, roadsmod.ROADS_IN_GROUND))
    late_pool = None
    if road_pool is not None and not compact and latework.ON and revisitmod.ON:
        # road content built short, built again once its lidar is in (latework.py): the lowest priority
        late_pool = poolsmod.RespawningPool(
            "late", latework.processes(), mp_context=ctx, initializer=blockworker.init_late,
            initargs=(args.cache_dir, args.offline, True, args.grading == "on", args.road_widths == "on",
                      args.surface == "on", None, logging.getLogger().level,
                      airports_run, args.sea == "on", NICE_LATE, roadsmod.ROADS_IN_GROUND,
                      args.gas_stations == "on", args.regional_poles))
    log.info("startup: preparing world folders and services")
    server = Server(args.user_dir, args.cache_dir, max(args.workers, getattr(args, "far_max", args.workers)), kfun, args.hysteresis,
                    args.far_radius, fmt,
                    imagery=args.imagery, near_visual=args.near_visual, tex_near=args.tex_near,
                    tex_far=args.tex_far, tone=args.tone, near_radii=radii,
                    leaf_on=args.leaf_on == "on",
                    season_mode=srvrestartmod.season_mode(args.season, getattr(args, "start_settings", None)),
                    status_interval=args.status_interval, cells=args.cells, tex=args.tex, block=args.block,
                    horizon=args.horizon, deshadow=args.deshadow, colormatch=args.colormatch,
                    weather=(weathermod.Service(fetch=lambda lat, lon: weathermod.fetch(lat, lon, net=net))
                             if args.weather == "on" else None),
                    gravity=(gravitymod.Provider(os.path.join(args.cache_dir, "gravity"), net=net)
                             if args.gravity == "on" else None), net=net,
                    credits=creditsmod.Credits() if args.credits == "on" else None, cache=disk,
                    retex_rate=args.retex_rate,
                    surface=(surfacemod.Surface(mapdata) if args.surface == "on" else None),
                    mapdata=mapdata if args.roads == "on" else None,
                    grading=args.grading == "on" and args.roads == "on",
                    road_widths=args.road_widths == "on" and args.roads == "on",
                    sidewalks=args.sidewalks == "on",
                    buildings=args.buildings == "on" and args.roads == "on",
                    gas_stations=args.gas_stations == "on" and args.roads == "on",
                    regional_poles=args.regional_poles,
                    traffic=args.traffic == "on" and args.roads == "on",
                    block_pools=block_pools, far_pool=far_pool, road_pool=road_pool, airports_db=airports_db,
                    far_bld_pool=far_bld_pool,
                    sea=seacarvemod.SeaCarver(mapdata, args.cache_dir) if args.sea == "on" else None,
                    vegetation=(vegetationmod.Vegetation(mapdata, args.cache_dir) if args.trees == "on" else None))
    server.models_ahead = make_models_ahead(server)
    server.make_fast_pool = make_fast_pool
    if snowmod.ON:
        server.snow = snowmod.make(server.dem, net, args.cache_dir, snow_pack)
    if server.snow is not None:
        log.info("road surface state %s (winter %s, wet roads %s)", snowmod.MODE, snowmod.WINTER, snowmod.WET_ROADS)
        import roadstate as roadstatemod
        if roadstatemod.enabled():      # (the local road state L1: the road skins' snow and wet look per road geotile)
            server.roadstate = roadstatemod.RoadState(server.snow, server.dem, surface=server.surface)
            log.info("local road state on (field %s)", roadstatemod.FIELD or "real")
    if late_pool is not None:
        server.start_late(late_pool)
    if budget.TREE_MB or budget.LOW_FREE_GB:    # (this process's own caches: dropped by the free memory / the budget)
        import rangeread
        budget.register_shed(server.dem.clear_memory)
        if mapdata is not None:
            budget.register_shed(mapdata.clear_memory)
        budget.register_shed(rangeread.clear_memory)
        import roadcorners          # (its entries pin road cells the map data let go: 645 MB at the floor, tq444)
        budget.register_shed(roadcorners.clear_memory)
    if hasattr(getattr(server.far_pool, "local", server.far_pool), "want"):
        getattr(server.far_pool, "local", server.far_pool).want = server.far_limit     # (ElasticPool: extras on a boost)
    server.update_check = args.update_check == "on"
    server.geo_tiles = args.geo_tiles == "on"
    server.global_far = args.global_far == "on"
    server.lod_px = args.lod_px
    loop = asyncio.get_running_loop()
    server.loop = loop          # (before any connection: the threads' notices, the wet packs' readiness, have a loop)

    def areas_changed():            # (any thread) every connection gets the saved areas' progress
        def send():
            if server.areas is not None:
                m = server.areas_message()
                for c in list(server.connections):
                    c.send(m)
        loop.call_soon_threadsafe(send)
    try:            # saved areas downloaded ahead (areas.py): the list, its pins, the download thread
        server.areas = areasmod.Areas(args.cache_dir, server, notify=areas_changed).start()
    except Exception as e:      # (no saved areas; never the server)
        log.warning("saved areas: %s", e)
    try:            # the map's cache view: its index built in the background from the cache's keys (covermap.py)
        server.disk_cache = disk            # (net_note: a drive short of its free reserve, cache.disk_short)
        server.covermap = covermapmod.CoverMap(disk, args.cache_dir, mapdata if args.roads == "on" else None,
                                               server.world_signature, imagery=lambda: server.imagery).start()
    except Exception as e:      # (the map's view stays empty; never the server)
        log.warning("cache map: %s", e)

    server.game_cpus = getattr(args, "game_cpus", None)    # (cpupin.py: the game pinned at each hello)
    server.server_cpus = getattr(args, "server_cpus", None)
    # (the settings page's "Restart world server", srvrestart.py: main's start-time view, the supervisor's mark)
    server.start_settings = getattr(args, "start_settings", None)
    server.start_fixed = getattr(args, "start_fixed", None) or []
    server.restartable = srvrestartmod.restartable()
    if server.restartable:          # (the capability only the game can read: its own temp/beamngEarth folder)
        server.restart_key = srvrestartmod.write_key(server.root)
        if server.restart_key is None:
            log.warning("restart: the restart key could not be written in %s: the settings page cannot restart this "
                        "server", server.root)
    server.photo_pool = photo_pool
    # the whole server held to its RAM limit (memwatch.py: caches dropped, a pool's processes replaced)
    memwatchmod.register(*[m for p in [p for p, _q in block_pools] + [photo_pool, far_pool, road_pool, far_bld_pool]
                           for m in (poolsmod.members(p) if isinstance(p, poolsmod.SlotPool) else [p])])
    memwatchmod.start()
    if jobtrace.ON:     # (BNGE_JOBTRACE: this process's memory census, a "mem" record every jobtrace.CENSUS_S)
        jobtrace.census_start(server)
    server.boost_cpus, server.catchup_cpus = lend_sets(getattr(args, "load_boost", "on"), server.server_cpus,
                                                       server.game_cpus)

    async def net_log():
        while True:
            await asyncio.sleep(NET_TICK_S)
            line = await asyncio.get_running_loop().run_in_executor(None, net.tick)
            if line:
                rate = net.throughput()     # (a slow connection shows here: GitHub #241's stuck-looking roads)
                log.info("net: %s%s", line, "" if rate is None else f"; large downloads at {rate:.2f} MB/s")
            if server.host is not None:     # (the game connection in Rust: its traffic and the lane's waits)
                hl = server.host.summary()
                if hl:
                    log.info("%s", hl)
            sl = v2host.summary()           # (BNE_V2_HOST: the scheduler's lateness per class, its CPU target)
            if sl:
                log.info("%s", sl)
            for c in list(server.connections):     # a host that came back while nobody posed
                c.refresh_status()
            if server.degraded and not server.imagery_down():
                server.retex_degraded()
    ticker = asyncio.create_task(net_log())
    profile_task = asyncio.create_task(runtimeprofiler.stream(server))

    # Debug: event-loop stalls (every message the game sends waits for them). The loop beats; a thread
    # logs the main thread's stack when a beat is late, so the stall names its cause.
    beat = [time.perf_counter()]
    main_ident = threading.get_ident()
    if LOOP_RAISE:          # (this thread: the event loop's)
        import budget
        try:
            how = budget.raise_thread()
            if how:
                log.info("event loop priority: %s", how)
        except (OSError, AttributeError) as e:
            log.warning("could not raise the event loop's priority: %s", e)
    if SWITCH_MS:
        sys.setswitchinterval(SWITCH_MS / 1000.0)

    async def loop_beat():
        while True:
            beat[0] = time.perf_counter()
            await asyncio.sleep(LAG_TICK_S)
    lagger = asyncio.create_task(loop_beat())

    def main_stack():
        f = sys._current_frames().get(main_ident)
        stack = []
        while f is not None and len(stack) < 12:
            stack.append(f"{os.path.basename(f.f_code.co_filename)}:{f.f_code.co_name}:{f.f_lineno}")
            f = f.f_back
        return " < ".join(stack)

    def watch_lag():
        # (long stalls always: GitHub #725's server.log had 19 s with no line right after a block was built, the
        # block's terrain_ready 25 s late and the car held at the edge; nothing said what the loop was doing)
        reported, long_at, dumped = None, None, [-LAG_DUMP_S]
        import demledger as demledgermod
        while True:
            time.sleep(LAG_TICK_S)
            demledgermod.check(log)     # (tq334: a dead ledger listener warns once; throttled inside, none here: free)
            b = beat[0]
            lag = time.perf_counter() - b - LAG_TICK_S
            if long_at is not None and long_at != b:
                log.warning("event loop: the stall above lasted %.1f s", beat[0] - long_at - LAG_TICK_S)
                long_at = None
            if lag > LAG_STALL_S and long_at is None:
                long_at = b
                log.warning("event loop stalled > %.1f s (every game message waits) in %s", lag, main_stack())
                # ... and every thread's stack, at most every LAG_DUMP_S: stalls landing on trivial lines (a hypot, a
                # min, an os.remove: the user's BeamMP session 2026-11-15, 2-7 s each) mean the main thread waits
                # for something else (another thread holding the GIL in a native call, the disk); the main
                # thread's own stack can't say what (py-spy can't attach to the AppImage's process)
                if time.monotonic() - dumped[0] >= LAG_DUMP_S:
                    dumped[0] = time.monotonic()
                    import stackdump
                    stackdump.dump("event loop stall: every thread")
            elif lag > LAG_REPORT_S and reported != b and log.isEnabledFor(logging.DEBUG):
                reported = b
                log.debug("event loop stalled > %.2f s in %s", lag, main_stack())
    threading.Thread(target=watch_lag, daemon=True, name="lag-watch").start()

    # Debug: where this process's memory is (BNGE_TRACEMALLOC=1; numpy arrays included): the top allocation sites every
    # TRACE_S, for the small-machine budget (a Steam Deck: the main process at 2.3 GB, 2026-10-20)
    if os.environ.get("BNGE_TRACEMALLOC"):
        import tracemalloc

        def trace_mem():
            while True:
                time.sleep(TRACE_S)
                snap = tracemalloc.take_snapshot()
                top = snap.statistics("lineno")[:TRACE_TOP]
                total = sum(st.size for st in snap.statistics("filename"))
                log.info("memory: rss %.0f MB, held %.0f MB (%.0f the tracer's), %.0f MB traced; top: %s",
                         blockworker._rss_mb(), blockworker._held_mb(), tracemalloc.get_tracemalloc_memory() / 1e6,
                         total / 1e6, "; ".join(
                    f"{os.path.basename(st.traceback[0].filename)}:{st.traceback[0].lineno} {st.size / 1e6:.0f} MB"
                    for st in top))
        threading.Thread(target=trace_mem, daemon=True, name="trace-mem").start()
    if os.environ.get("BNGE_MEMATTR_S"):        # debug: which of the Server's attributes hold this process's arrays
        blockworker._memattr_loop(float(os.environ["BNGE_MEMATTR_S"]),
                                  lambda: [(f"server.{k}", v) for k, v in list(vars(server).items())],
                                  exclude=(server,))

    async def sessions():
        while True:
            await asyncio.sleep(SESSION_SWEEP_S)
            try:
                await server.sweep_sessions_async()
            except Exception:           # a file-system error must not stop the sweeps (or the server)
                log.exception("session sweep failed")
    sweeper = asyncio.create_task(sessions())
    map_srv = None
    if getattr(args, "map_tiles", "on") == "on" and server.imagery is not None:
        try:                        # the world map's tiles, 127.0.0.1 only (a failure only loses the map)
            server.map_tiles = maptilesmod.MapTiles(map_imagery(server, args))
            map_srv, server.map_port = await server.map_tiles.start(getattr(args, "map_port", 0))
            log.info("map tiles on http://127.0.0.1:%d/tiles/{z}/{x}/{y}.jpg", server.map_port)
        except OSError as e:
            log.warning("map tiles off: %s", e)
    if server.map_tiles is not None:
        # the map's tile files now, not at the first request: their folder is swept of an older format or another
        # chain's "sat" tiles from the start (TileFiles.start_sweep), also where every tile the map shows is cached
        # and it never asks for one (Codex r1 P2-1 on slice M of #1613)
        server.map_files = maptilesmod.TileFiles(server.map_tiles, os.path.join(server.root, maptilesmod.MAP_DIR))
        server.map_files.start_sweep()
        threading.Thread(target=maptilesmod.remove_old_dirs, args=(server.root,), daemon=True,
                         name="map-old-tiles").start()
    if telemetry_on:            # anonymous player count and data-source load (telemetry.py; BNE_TELEMETRY=off)
        import telemetry
        server.telemetry = telemetry.Reporter(
            args.cache_dir, updatesmod.local_version() or SERVER_VERSION,
            lambda: (bool(server.connections), getattr(server, "_share_hub", None) is not None),
            proc_dir=os.environ.get("BNE_NETSTATS_PROC"),
            # (the welcome page's choice and the settings page's switches: nothing before the choice; TELEMETRY.md)
            allowed=lambda: telemetry.choices(cpupin.player_settings(args.user_dir)),
            keep_id=not privacyregionmod.region()[1], perf=server.perf.take).start()
        serverlog.add_sink(server.perf.errors)    # (error fingerprints: perfstats.ErrorPrints)
        log.info("telemetry: on, as the player chose on the welcome page (TELEMETRY.md; nothing before the choice; "
                 "BNE_TELEMETRY=off turns it off)")
    # the in-game reports' sends (reportsend.py): only what the player clicked "Send to the developers" for, so not
    # under the telemetry switches; reports a stopped server left queued are sent now
    try:
        import reportsend
        server.reports = reportsend.Sender(
            args.user_dir, args.cache_dir, updatesmod.local_version() or SERVER_VERSION,
            reportsend.install_id(args.cache_dir, keep=not privacyregionmod.region()[1]),
            lambda m: [c.send(m) for c in list(server.connections)], offline=bool(args.offline))
        asyncio.create_task(server.reports.resume())
    except Exception as e:
        log.warning("reports: sends off: %s: %s", type(e).__name__, e)
    feed_srv = None
    if getattr(args, "companion_feed", "off") != "off":
        # the player's position for programs beside the game (companionfeed.py; docs/ADDONS.md), read-only
        import addons as addonsmod
        import companionfeed
        server.feed = companionfeed.Feed(updatesmod.local_version() or "", addonsmod.feed_origins(), args.companion_feed)
        try:
            feed_srv, fport = await server.feed.start(args.companion_port)
            log.info("companion feed on %s:%d/v1/ (read-only)",
                     "0.0.0.0" if args.companion_feed == "lan" else "127.0.0.1", fport)
        except OSError as e:
            server.feed = None
            # (its port taken: another BeamNG.Earth server runs, a test's beside the player's own, or a second app; the
            # feed is optional, the first one keeps it)
            if getattr(e, "errno", None) in (errno.EADDRINUSE, 10048):
                log.info("companion feed off: port %s is taken (another BeamNG.Earth server has it)", args.companion_port)
            else:
                log.warning("companion feed off: %s", e)
    # the programs beside the game set to start with BeamNG.Earth (addons.py, addonrun.py); ended with the server
    import atexit
    atexit.register(lambda: getattr(server, "_addons", None) is not None and server._addons.runner.stop_all())
    try:
        # (only a server the launcher started: a test's or a tool's own server never starts the player's add-ons; the
        # 2026-11-08 drive test started the real Live GPS add-on from the player's folder)
        own_addons = await asyncio.get_running_loop().run_in_executor(None, server.addons) \
            if os.environ.get("BNGEARTH_PARENT") else None
    except Exception as e:      # (an add-on that does not start never stops the server)
        log.warning("add-ons: autostart: %s: %s", type(e).__name__, e)
        own_addons = None
    log.info("startup: opening the local connection%s", " (in Rust: BNGE_HOST=on)" if protocol.HOST else "")
    # (asyncio's server, or with BNGE_HOST=on earthfast's host: the socket, the framing and the writes in Rust, the
    # handlers on this loop as before; the Rust port's phase 1)
    srv = await protocol.start_server(lambda r, w: Connection(server, r, w).run(), "127.0.0.1", args.port)
    server.host = srv if isinstance(srv, protocol.HostServer) else None
    port = protocol.listen_port(srv)
    if own_addons is not None:  # (once the game can connect: a question to the player may stay open for a while)
        autostart_addons(own_addons)
    await asyncio.to_thread(
        print, f"earthd listening on 127.0.0.1:{port} session {server.sid} -> {server.out_dir} "
               f"(far tiles: {fmt}, near visual: {server.near_visual}, cells: {server.layout.cells} "
               f"(format {server.layout.format}), block: {server.layout.block}, "
               f"horizon: {'on' if server.horizon else 'off'}, "
               f"imagery: {','.join(args.imagery) if args.imagery else 'off'}"
               f"{'' if server.deshadow is None else ', deshadow: ' + server.deshadow.mode}"
               f"{'' if server.colormatch is None else ', colormatch: ' + server.colormatch.mode}, "
               f"weather: {args.weather}, gravity: {args.gravity}, credits: {args.credits}, "
               f"cache cap: {f'{disk.cap / cachemod.GB:g} GB' if disk.cap else 'unlimited'}"
               f"{', OFFLINE' if args.offline else ''})",
        flush=True)
    if PRELOAD and START_PRELOAD and args.roads == "on" and args.user_dir:
        # (the place the game's level start teleports to, loaded while the game loads: preload.Preloader.start_place,
        # its files read on the preloader's thread once the server listens)
        asyncio.get_running_loop().create_task(server.preloader().start_place(args.user_dir))
    try:
        await serve(srv, server, restart)
    finally:
        if server.host is not None:     # (the host's threads ended before anything they could reach closes)
            server.host.shutdown()
        try:        # (the mirror's pruner told to stop; its join off the loop: up to 2 s)
            await asyncio.to_thread(mapdatamod.stop_pruner, None, 2.0)
        except Exception as e:
            log.info("mapdata-mirror pruner stop: %s", e)
        # (the swap deltas' Rust threads joined while the interpreter is whole, as concurrent.futures joined its own)
        server.delta_pool.shutdown(wait=True, cancel_futures=True)
        pl = server.__dict__.get("_preloader")
        if pl is not None:          # (before the network and the disk cache close: its running part ends first)
            await pl.shutdown()
        profile_task.cancel()
        try:
            await profile_task
        except asyncio.CancelledError:
            pass
        runtimeprofiler.collector.close()
        ticker.cancel()
        lagger.cancel()
        sweeper.cancel()
        if map_srv is not None:
            map_srv.close()
        if server.areas is not None:
            server.areas.close()
        net.close()                 # today's request counters
        disk.close()                # the cache's last uses
        try:
            server.flush_pack_deletes()
        except Exception as e:      # (the next start's clean-up finds them)
            log.debug("exit: terrain pack deletes: %s", e)


def parse_cache_cap(text):
    """--cache-cap: GB >= 0 (0 = unlimited)."""
    try:
        cachemod.cap_bytes(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None
    return float(text)


from earthargs import parse_radii, parse_tex_list, parse_tex_px  # noqa: E402,F401  (earthd's option converters)


def parser_spec():
    """earthargs.build_parser's data from this server's own modules (earthargs.LIGHT is the supervisors' copy of it:
    test_earthargs compares the two)."""
    return earthargs.SimpleNamespace(
        block_sizes=BLOCK_SIZES, colormatch_modes=colormatchmod.MODES, deshadow_modes=deshadowmod.MODES,
        cell_counts=farfield.CELL_COUNTS, far_formats=farfield.FORMATS, near_visuals=NEAR_VISUALS,
        detail_ring_m=DETAIL_RING_M, hysteresis=farfield.HYSTERESIS, radius=farfield.RADIUS,
        sse_tau_px=farfield.SSE_TAU_PX, default_chain=imagerymod.DEFAULT_CHAIN, nice=NICE, cli_duty=pacer.CLI_DUTY,
        retex_rate=RETEX_RATE, road_processes=ROAD_PROCESSES, route_ahead_max_m=ROUTE_AHEAD_MAX_M,
        cache_dir=saved_cache_dir(), status_interval=STATUS_INTERVAL, tex_far=TEX_FAR, tex_near=TEX_NEAR,
        workers=WORKERS, default_cap_gb=cachemod.DEFAULT_CAP_GB, mesh_layout=MESH_LAYOUT, terrain_block=TERRAIN_BLOCK,
        parse_chain=imagerymod.parse_chain,
        parse_cache_cap=parse_cache_cap)


OPEN_FILES = 65536      # raise_open_files: the soft limit wanted


def _overture_release():
    """The Overture release this process reads (overture.effective: RELEASE_ENV from its supervisor, frozen)."""
    import overture
    return overture.effective()


def _note_overture_session(cache_dir, net):
    """Once a process, at the first game's hello of a server its supervisor handed a release (overturepick
    RELEASE_ENV): in the background (overture.start_session_prep: one job a process, a later hello starts nothing;
    deferrals and failures asked again within a bound), the release's whole STAC index kept here when it is not the
    shipped one, then the release noted as this machine's last session's (overturepick.LAST_FILE: a later start whose
    pick gets no answer in time takes it, overturepick.fallback). Never waits."""
    import overturepick
    if overturepick.from_env() is None or getattr(net, "offline_flag", False):
        return
    import overture

    def done(schema, err):
        if err is not None:
            log.info("Overture release %s not noted: %s: %s", overture.effective(), type(err).__name__, err)
        else:
            log.info("Overture release %s: %s", overture.effective(),
                     "noted for this machine's next starts" if schema else "not noted (its STAC index not kept)")
    overture.start_session_prep(cache_dir, net, done)


def raise_open_files():
    """Unix: the soft limit on open files raised to the hard one (at most OPEN_FILES), before any worker starts (they
    inherit it). Every decoded DEM tile a process keeps is a memory-mapped file (dem.py's mirror), and CPython's mmap
    keeps its own descriptor: a few hundred per worker soon after a start, and the default soft limit of 1024 ran out
    on a drive (GitHub #99: "Too many open files": far tiles and map cells failed)."""
    try:
        import resource
    except ImportError:             # (Windows: no such limit)
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        want = OPEN_FILES if hard == resource.RLIM_INFINITY else min(hard, OPEN_FILES)
        if soft != resource.RLIM_INFINITY and soft < want:
            resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
            log.info("open files limit: %d -> %d", soft, want)
    except (ValueError, OSError) as e:
        log.warning("open files limit not raised: %s", e)


def prune_own_caches(cache_dir, started=None):
    """The caches outside the cap's MANAGED folders, each cut back to its own limit at start (cache.prune_dir): the map
    data and DEM mirrors, sea carving's raw rasters, compute sharing's kept replies, the road widths' walls. Each grew run after run past its
    limit (35 GB on a Steam Deck under a 20 GB cap, 2026-10-23: players' C: drives filled). Then the older versions'
    folders of the per-cell caches (cache.prune_versions: never read again, never deleted before: 8 GB of
    vegetation/v1..v17 here, 2026-10-28) and the revisit sidecar's compaction (revisit.compact: the files written
    before `started`, without the lines whose item the prune removed). Run on a thread of its own at start, on
    Windows with very low I/O priority (cache.BackgroundIO: its deletes behind the join's reads on a slow disk) until the map's cache view
    waits for the compaction (revisit.COMPACT_SOON, covermap's query): from the next step on at normal priority."""
    bg = cachemod.BackgroundIO(revisitmod.COMPACT_SOON)
    try:
        _prune_own_caches(cache_dir, started, bg)
    finally:
        bg.end()


def _prune_own_caches(cache_dir, started, bg):
    """prune_own_caches' steps; bg (cache.BackgroundIO) polled between them."""
    try:
        # (the one pruner thread of this process: its first pass is the start-time prune, then it follows the workers'
        # signals; the pool's workers only write and signal, tq1660 design 2)
        mapdatamod.start_pruner(cache_dir)
    except Exception as e:
        log.warning("cache: mapdata-mirror pruner not started: %s", e)
    for sub, mb, match in (("seacarve", seacarvemod.RAW_MB, lambda n: n.endswith(".rawb.npy")),
                           ("seacarve", 0, lambda n: n.endswith(".raw.npy")),  # (whole rasters, before 2026-11-05)
                           (os.path.join("dem", "decoded"), demmod.MIRROR_MB,
                            lambda n: n.endswith((".npy", ".f32z"))),
                           ("peercache", 0, None),     # (compute sharing v1's kept replies: gone, 2026-11-16)
                           ("roadwidth", roadwidthmod.STORE_MB, lambda n: n.endswith(".npy"))):
        bg.poll()
        try:
            n, left = cachemod.prune_dir(os.path.join(cache_dir, sub), mb * 1e6, match=match)
            if n:
                log.info("cache: %s cut back: %d files removed, %.2f GB left", sub, n, left / 1e9)
        except Exception as e:      # a cache's trim must never stop the server
            log.warning("cache: %s not cut back: %s", sub, e)
    bg.poll()
    try:        # (its packs whole, the zips of before and the files kept beside the items; saved areas' items kept)
        with bg.normal():       # (it writes under the pack store's lock, which this process's readers wait on)
            n, merged, left = revisitmod.prune(cache_dir, areasmod.pinned_world(cache_dir), started)
        if n or merged:
            log.info("cache: revisit cut back: %d packs / files removed, %d small packs merged, %.2f GB left", n,
                     merged, left / 1e9)
    except Exception as e:
        log.warning("cache: revisit not cut back: %s", e)
    bg.poll()
    try:
        n, left = blockcachemod.prune(cache_dir)     # (the terrain blocks kept on disk: BNGE_BLOCKCACHE_MB)
        if n:
            log.info("cache: %s cut back: %d files removed, %.2f GB left", blockcachemod.SUBDIR, n, left / 1e9)
    except Exception as e:
        log.warning("cache: %s not cut back: %s", blockcachemod.SUBDIR, e)
    for sub, version in (("vegetation", vegetationmod.VERSION), ("seacarve", seacarvemod.VERSION),
                         ("roadwidth", roadwidthmod.WALLS_VERSION)):
        bg.poll()
        try:
            n, freed = cachemod.prune_versions(os.path.join(cache_dir, sub), f"v{version}")
            if n:
                log.info("cache: %s: %d older version folders removed (%.2f GB)", sub, n, freed / 1e9)
        except Exception as e:
            log.warning("cache: %s's older versions not removed: %s", sub, e)
    bg.poll()
    try:        # (past endpoint sessions' lake cells, lidar fits and tree cells: each start keys its own; round 2 #17)
        n, freed = cachemod.prune_endpoint_namespaces([os.path.join(cache_dir, "seacarve"),
                                                       os.path.join(cache_dir, "roadz"),
                                                       os.path.join(cache_dir, "vegetation")],
                                                      revisitmod.endpoint_token())
        if n:
            log.info("cache: %d past endpoint sessions' folders removed (%.2f GB)", n, freed / 1e9)
    except Exception as e:
        log.warning("cache: past endpoint sessions' folders not removed: %s", e)
    bg.poll()
    try:
        kept = revisitmod.compact(cache_dir, started)
        if kept:
            log.info("cache: revisit sidecar compacted: %d items", kept)
    except Exception as e:
        log.warning("cache: revisit sidecar not compacted: %s", e)
    finally:
        revisitmod.COMPACTED.set()


def _app_modules():
    """apppaths and bmplaunch: beside launcher.py, one folder up (the packaged app: in the bundle)."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.append(root)
    import apppaths
    import bmplaunch
    return apppaths, bmplaunch


def saved_cache_dir():
    """The cache folder chosen on the settings page or with the app's --cache-dir (apppaths), or None."""
    try:
        return _app_modules()[0].saved_cache_dir()
    except Exception:
        return None


def app_paths_message(cache_dir, result):
    """app_paths for the settings page: the cache folder in use and the one kept for the next start, the BeamMP
    launcher (the player's choice, else the one found), whether a window is open (picking), and result: the answer to
    the last choice ({what, ok, text})."""
    try:
        ap, bm = _app_modules()
        dd = ap.data_dir()
        saved = ap.saved_cache_dir(dd) or ap.default_cache_dir()
        launcher = bm.remembered(dd) or bm.find(dd) or ""
    except Exception as e:          # (a source copy without them: the page shows the folder in use only)
        log.debug("app paths: %s: %s", type(e).__name__, e)
        saved, launcher = cache_dir, ""
    m = {"type": "app_paths", "cacheDir": os.path.abspath(cache_dir), "cacheNext": os.path.abspath(saved),
         "beammp": launcher}
    if result:
        m["result"] = result
    return m


def autostart_addons(service):
    """The programs set to start with BeamNG.Earth (addons.Addons.autostart) started in a thread of their own, which is
    returned: the server never waits for it."""
    def run():
        try:
            service.autostart()
        except Exception as e:      # (an add-on that does not start never stops the server)
            log.warning("add-ons: autostart: %s: %s", type(e).__name__, e)
    t = threading.Thread(target=run, daemon=True, name="addons-autostart")
    t.start()
    return t


def pick_app_path(what):
    """The system's window for the cache folder or the BeamMP launcher: apppaths.pick's (state, path)."""
    ap, bm = _app_modules()
    if what == "cache":
        return ap.pick("folder", "BeamNG.Earth: the folder for the download cache",
                       start=ap.saved_cache_dir() or ap.default_cache_dir())
    cur = bm.remembered(ap.data_dir()) or bm.find(ap.data_dir())
    return ap.pick("file", f"BeamNG.Earth: your BeamMP launcher ({bm.EXE})",
                   start=os.path.dirname(cur) if cur else None, name=bm.EXE)


def set_app_path(what, path, user_dir, approvals, picked=False):
    """Keep a typed or chosen path for the next start: {what, ok, text}. Never one in the game's user folder (user_dir);
    a typed one (not picked: chosen in the system's window) only after the player's Yes outside the game (approvals),
    before anything is made or saved."""
    ap, bm = _app_modules()

    def answer(ok, text):
        return {"what": what, "ok": ok, "text": text}
    cache = what == "cache"
    default = cache and path.strip().strip('"').lower() in ("", "default")      # (set_cache_dir's)
    full = typed = ap.clean(path)
    if not default:
        bad = ap.drive_relative_problem(path) if cache else None
        if bad:
            return answer(False, bad)
        if not (picked or ap.on_a_drive(typed)):    # (before anything is looked up there)
            return answer(False, "a network path cannot be typed here: choose it in your system's window")
        if not picked and len(typed) > ap.SHOWN_MAX:
            return answer(False, "this path is too long to type here: choose it in your system's window")
        if not cache:
            full = bm.launcher_at(typed)
        if not full:
            return answer(False, f"no {bm.EXE} in {typed}")
        # (a path the window cannot show as it is, or that would be read as another one when it is saved)
        if not full.isprintable() or ap.clean(full) != full:
            return answer(False, "this path has characters that cannot be used here")
        if ap.in_user_folder(full, user_dir):
            return answer(False, f"{full} is in the game's user folder: choose a place outside it")
        if not picked:
            got = approvals.ask(f"{what}:{full}", (ap.ASK_CACHE if cache else ap.ASK_BEAMMP).format(path=full), keep=False)
            if got != "yes":
                return answer(False, ap.answer_text(got, "--cache-dir PATH" if cache else "--beammp-launcher PATH"))
    if cache:
        d, err = ap.set_cache_dir("default" if default else full)
        if err:
            return answer(False, err)
        return answer(True, f"{d or ap.default_cache_dir()}: used from the next start of BeamNG.Earth")
    bm.keep_launcher(ap.data_dir(), full)
    return answer(True, f"{full}: used from the next start of BeamNG.Earth")



def machine_profile(args, small):
    """The worker processes and analyses for the machine (budget.small): a small one (a Steam Deck, a 16 GB PC) fewer
    worker processes, each with smaller caches (budget.py), the imagery analyses off, where the player left the
    defaults; a desktop its road-tile processes by threads and memory. From 1.7.3 to 1.8.1 the small branch sat under
    the BNGE_FAST_BASE_V override (an A/B switch put in the middle of it), so small machines ran a desktop's processes
    and analyses: a Steam Deck's server at ~7 GB with 6 GB of swap (2026-11-04)."""
    import budget
    global FAST_BASE_V
    if small:
        # ... and "fast" (FAST_BASE_V: prefetched blocks without their photo until used, the chain ahead) from a lower
        # speed: at 87 mph a Steam Deck's server drew a full ground photo for every block (several CPU-s each) and the
        # road collision fell behind the car (2026-10-30)
        FAST_BASE_V = SMALL_FAST_BASE_V
        if args.road_processes == ROAD_PROCESSES:
            args.road_processes = budget.SMALL_ROAD_PROCESSES
        if args.workers == WORKERS:
            args.workers = budget.SMALL_FAR_WORKERS
        if budget.SMALL_ANALYSES_OFF:
            args.deshadow, args.colormatch = "off", "off"
        args.tier = budget.tier()
        if args.tier == "small" and SMALL_COMPACT and args.workers in (WORKERS, budget.SMALL_FAR_WORKERS):
            args.workers = budget.LEAN_FAR_WORKERS      # (the compact layout's one far-tile process: main_async)
        if args.tier in ("lean", "emergency"):
            # (the lean tiers: one road-tile process and, with LEAN_PROCS 4, one far-tile process; main_async)
            if args.road_processes in (ROAD_PROCESSES, budget.SMALL_ROAD_PROCESSES):
                args.road_processes = budget.LEAN_ROAD_PROCESSES
            if args.workers in (WORKERS, budget.SMALL_FAR_WORKERS):
                args.workers = budget.LEAN_FAR_WORKERS
        if args.tier == "emergency" and EMERGENCY_TRIM:
            # (4-6 GB, below what the game itself needs: the world's extras off, its ground and roads kept. In a 0.9 GB
            # scope with 2 GB of swap the untrimmed server was killed after 14.5 minutes of a cold Baltimore and I-95,
            # 2.9 GB at its peak; trimmed it lasted the drive at 2.6 GB, its teleports 40 s instead of 90: drive_mem
            # 2026-11-12)
            off = [n for n in EMERGENCY_OFF if getattr(args, n, "off") == "on"]
            for n in off:
                setattr(args, n, "off")
            if off:
                log.info("very low memory: %s off (BNGE_EMERGENCY_TRIM=off keeps them)",
                         ", ".join(n.replace("_", " ") for n in off))
        log.info("%s machine (%.1f GB): %d far-tile and %d road-tile processes, smaller caches, imagery analyses "
                 "off (budget.py; BNGE_BUDGET=desktop for the desktop sizes)",
                 {"lean": "low-memory", "emergency": "very low memory"}.get(args.tier, "small"),
                 budget.total_gb() or 0, args.workers, args.road_processes)
    elif args.road_processes == ROAD_PROCESSES:
        # (by the threads, and at most what the RAM limit holds: budget.desktop_sizes, ~1.2 GB a road process)
        sizes = budget.desktop_sizes()
        args.road_processes = min(budget.road_processes(), sizes[4]) if sizes else budget.road_processes()
        log.info("road-tile processes: %d (%d threads, %.0f GB of RAM, the server's limit %.1f GB)",
                 args.road_processes, os.cpu_count() or 0, budget.total_gb() or 0, budget.LIMIT_MB / 1024)
    # more far-tile processes on a big machine, used while the 3D map is open (Server.far_limit), at most what the RAM
    # limit holds (budget.desktop_sizes: ~0.8 GB a far-tile process) and, where the player chose the server's cores
    # (settings page; BNGE_SERVER_CORES, cpupin.split), two per core: a server set to a few cores still had the far-tile
    # processes of all the machine's CPUs (2026-12-02)
    args.far_max = args.workers
    if not small and (budget.total_gb() or 0) >= 24:
        sizes = budget.desktop_sizes()
        args.far_max = max(args.workers, min((os.cpu_count() or 4) - 4, FAR_MAX_DESKTOP, sizes[5] if sizes else 99,
                                             FAR_PER_CORE * _chosen_cores() or 99))
        log.info("far-tile processes: %d (%d at once while driving)", args.far_max, min(args.workers, FAR_DRIVE))

FAR_PER_CORE = 2            # far-tile processes per server core the player chose (machine_profile's far_max)


def _chosen_cores():
    """The server's cores the player chose (BNGE_SERVER_CORES: the settings page, cpupin.apply_player_settings), 0 for
    Auto or unreadable."""
    try:
        return max(0, int(os.environ.get("BNGE_SERVER_CORES", "") or 0))
    except ValueError:
        return 0


FAST_POOL_KEEP = 2          # the saved areas' fast mode: its road processes, one per CPU thread but these ...
FAST_POOL_GB = 2.0          # ... and at most one per this much memory (a road process holds ~1-1.5 GB at work) ...
FAST_POOL_MAX = 24          # ... and at most this many
FAST_POOL_FREE_GB = 1.5     # ... and one per this much of the memory free when it starts (the game, paused, keeps its
                            # own; sized from the total alone, a 32 GB PC with the game and the normal road pool running
                            # could be pushed into swap: PR #773's merge review, 2026-11-06)


def fast_pool_size(cpus=None, gb=None, free=None):
    """The road processes of the saved areas' fast mode on this computer (FAST_POOL_*): by its CPU threads, its memory
    and the memory free now. Pure given its arguments."""
    import budget
    cpus = (os.cpu_count() or 2) if cpus is None else cpus
    gb = (budget.total_gb() or 8.0) if gb is None else gb
    free = budget.free_gb() if free is None else free
    by_free = int(free / FAST_POOL_FREE_GB) if free is not None else FAST_POOL_MAX
    return max(2, min(FAST_POOL_MAX, cpus - FAST_POOL_KEEP, int(gb / FAST_POOL_GB), by_free))


def lend_sets(load_boost, server_cpus, game_cpus):
    """(the teleport's boost set, the catch-up's set) of the game's cores the server may borrow (cpupin.boosted), both
    None with --load-boost off (also the settings page's "Borrow game cores when behind" off: start_cores) or nothing
    to lend. The catch-up lends less (CATCHUP_LEND_SHARE): half the game's cores for the whole of a 150 mph drive
    took its frame rate from ~52 to ~40 fps, nyc_speed.py 2026-11-02."""
    boost = cpupin.boosted(server_cpus, game_cpus) if load_boost == "on" else None
    catchup = (cpupin.boosted(server_cpus, game_cpus, CATCHUP_LEND_SHARE) if boost else None) or boost
    return boost, catchup


def START_GUARD():
    """Started right after start_cores (launcher.run_server sets it: the packaged app's parent watch, a thread)."""


def served_dir(path):
    """path as an absolute folder naming the same file as path does now: on POSIX joined to the cwd with no '..'
    collapsing (abspath('/bin/..') is '/', the kernel opens /usr through the link); Windows resolves '..' lexically,
    so abspath is its own meaning there."""
    if sys.platform == "win32":
        return os.path.abspath(path)
    return path if os.path.isabs(path) else os.path.join(os.getcwd(), path)


def start_cores(args):
    """The settings page's server choices and the cores' split, at the server process's start while it has one thread
    (tq259: cpupin.start_split puts the split on the whole process; a thread already running would keep every CPU).
    Logs nothing (the log is not set up yet): run() says what was chosen (args.chosen, args.settings_error,
    args.cpu_split and cpupin.describe())."""
    global CATCHUP_LEND_SHARE
    # (--load-boost as given, None when not: given, it beats the page's "Borrow game cores when behind"; until the
    # page's choice is read, and when that read fails, the default on)
    given_boost = getattr(args, "load_boost", None)
    args.load_boost = given_boost or "on"
    if args.max_ram_gb is not None:     # (the settings page's choice otherwise: cpupin.apply_player_settings)
        import budget as _b
        os.environ[_b.SETTING_ENV] = str(args.max_ram_gb) if args.max_ram_gb > 0 else "auto"
    # (settings_file {} before the read: a read that raises leaves the defaults' snapshot, never None, which let the
    # restart page's start_view read a newer file than the split saw, tq259 round 4 #3)
    args.hand, args.chosen, args.settings_error, args.settings_file = [], [], None, {}
    # (whether this start sends anything at all, for every process: aerialpacks.consent in the block workers asks no
    # build of a server started --offline or without --telemetry on, as no usage report goes: tq259 round 8, r259j #8)
    os.environ[earthargs.UPLOADS_ENV] = "on" if earthargs.reports_allowed(
        getattr(args, "telemetry", None), getattr(args, "offline", False), os.environ) else "off"
    try:                            # the settings page's Performance choices (GitHub #529): before the priority and
        # (aerialpacks.consent in every process: the player's statistics choice) the folder this server serves,
        # always: an inherited BNGE_USER_DIR of another profile gave the workers that profile's consent (tq259 round 7,
        # Codex r259f #3); no folder, none inherited either
        if args.user_dir:       # (anchored to this start's cwd, its components kept: "link/.." is the folder the
            os.environ["BNGE_USER_DIR"] = served_dir(args.user_dir)  # kernel opens, design review r259g F3)
        else:
            os.environ.pop("BNGE_USER_DIR", None)
        # (set by hand, so the page's value cannot change them: the restart button leaves them out, srvrestart.py)
        lend_hand = cpupin.lend_by_hand(os.environ, given_boost)    # (before apply_player_settings sets it)
        args.hand = [k for k, on in (("serverCores", os.environ.get("BNGE_SERVER_CORES")),
                                     ("serverCoreClass", os.environ.get(cpupin.CORE_CLASS_ENV)),
                                     ("models3dmr", os.environ.get("BNE_3DMR")), ("serverPriority", args.nice != NICE),
                                     (cpupin.LEND_KEY, lend_hand))
                     if on]
        # (the file read once: the split and the restart page's start-time view, srvrestart.start_view, see one read;
        # under a supervisor its read, passed in cpupin.SNAPSHOT_ENV ({} of a failed one too), and no read here: one
        # start, one view, round 5 Codex r259d #3)
        snap = cpupin.start_snapshot()
        os.environ.pop(cpupin.SNAPSHOT_ENV, None)       # (this start's alone: never inherited by what it starts)
        args.settings_file = cpupin.settings_file(args.user_dir) if snap is None else snap
        args.nice, args.chosen = cpupin.apply_player_settings(args.user_dir, args.nice, NICE, d=args.settings_file,
                                                              load_boost=given_boost)
        # ("Borrow game cores when behind" off, GitHub #1643: no teleport boost either, as --load-boost off, and
        # LEND_ENV=0 from apply_player_settings; a lend set by hand, either of them, and the page changes nothing)
        if not lend_hand and not cpupin.lends(args.settings_file):
            args.load_boost = "off"
        CATCHUP_LEND_SHARE = _catchup_lend_share(os.environ)
    except Exception as e:          # (the defaults then)
        args.settings_error = e
    args.cpu_split = cpupin.NO_SPLIT
    if args.pin == "on" and (sys.platform.startswith("linux") or sys.platform == "win32"):   # (Windows: KyzoFox, PR #112)
        try:
            import budget
            args.cpu_split = cpupin.start_split(budget.SMALL_SERVER_SHARE if budget.small_machine()
                                                else cpupin.SERVER_SHARE)
        except Exception as e:      # (no split then, said in run())
            args.cpu_split = cpupin.Split(None, None, None, e)


def main():
    # (the GPU kernels' Vulkan instance without gamescope's WSI layer: the server draws nothing, and in a Steam Deck's
    # Game Mode the layer failed an assert in vkCreateInstance and aborted the whole server, the game with it (Mesa
    # 26.2-devel, 2026-11-07). Its implicit layer's own off switch; this process and its workers only, not the game)
    if sys.platform.startswith("linux"):
        os.environ.setdefault("DISABLE_GAMESCOPE_WSI", "1")
    # (one GPU device in the server, this process's: the block, far-tile and road processes started from here inherit
    # BNGE_GPU_OWNER and keep their CPU paths; this process encodes their photos' packed copies, _base_pack)
    fast.gpu_owner()
    # (this run's id, inherited by its worker processes: roadz keeps one lidar decision per map cell and run in it)
    os.environ.setdefault("BNGE_ROADZ_SESSION", f"{os.getpid()}.{int(time.time())}")
    home = os.path.expanduser("~")
    ap = earthargs.build_parser(parser_spec(), home)     # (the option table the supervisors parse with too)
    args = ap.parse_args()
    if args.sidewalks == "off" and revisitmod.switch_on("BNE_MAPPED_FOOTPATHS"):
        # Ground paint and the slab workers must use the same effective switch.
        os.environ["BNE_MAPPED_FOOTPATHS"] = "off"
    start_cores(args)       # (before the first thread: the log listener next, the packaged launcher's parent watch)
    START_GUARD()
    serverlog.configure(logging.DEBUG if args.verbose else logging.INFO)
    try:
        return run(ap, args)
    finally:
        serverlog.shutdown()


def _local_locks(ap, cache_dir):
    """The cross-process lock and claim files off a cache on a hard disk of its own (xproc.local_locks), said once
    in the log; the ones dead processes left there pruned in the background. Where the cache's other servers keep
    theirs cannot be told: beside their work, said in a warning (xproc._fall_back). A running server seen keeping
    theirs where this one cannot use them (xproc.Refused): this server does not start, rather than split every claim."""
    import xproc
    try:
        d = xproc.local_locks(cache_dir)
    except xproc.Refused as e:
        log.error("lock files: %s", e)
        ap.error(f"lock files: {e}")
    except Exception as e:          # (beside their work then, as before)
        log.warning("lock files: kept in the cache (%s)", e)
        return
    if d:
        log.info("lock files: in %s (the cache's drive is a hard disk of its own, or another server on this cache "
                 "keeps them there; %s=off on every server of the cache keeps them in the cache)", d, xproc.SWITCH_ENV)
        threading.Thread(target=xproc.prune_local, name="xproc-prune", daemon=True).start()

def run(ap, args):
    try:            # first, before any startup work (the CDN lookups below fetch): a mixed install never serves
        fast.require_far_lease("the world server")      # (with fast.require(MIN_VERSION): every kernel it calls)
    except fast.NativeMissing as ex:
        log.error("startup refused: %s", ex)            # (the launcher's "Last error": server_start_diagnostic)
        raise SystemExit(str(ex))
    try:
        bad = _app_modules()[0].drive_relative_problem(args.cache_dir)
    except Exception:
        bad = None
    if bad:                     # (GitHub #895: c:\games\x with its backslashes dropped went to the current folder;
        ap.error(f"--cache-dir: {bad}")     # checked before anything writes there: cdn.chain's cdn.json)
    lay = earthargs.layout_problem(args, earthargs.SimpleNamespace(mesh_layout=MESH_LAYOUT,
                                                                   terrain_block=TERRAIN_BLOCK))
    if lay:             # (before any fetch; raw options: the supervisors' parse refuses the same with this text)
        ap.error(lay)
    args.cache_dir = os.path.abspath(os.path.expanduser(args.cache_dir))
    _local_locks(ap, args.cache_dir)    # (before any worker starts: they inherit where the lock files go)
    os.environ["BNE_BRIDGE_PROFILE"] = args.bridge_profile     # read by roads.py here and in the block workers
    args.cells = resolve_cells(args.cells, args.near_visual)
    args.block = resolve_block(args.block, args.near_visual)
    args.horizon = resolve_horizon(args.horizon, args.near_visual)
    args.colormatch = resolve_colormatch(args.colormatch, args.imagery)
    if args.imagery:                # (the project's tile host where its switch turns it on: cdn.py)
        import cdn as cdnmod
        try:
            args.imagery = cdnmod.chain(args.imagery, netfetch.Fetcher(offline=args.offline), args.cache_dir)
        except Exception as e:
            log.warning("cdn: %s: %s", type(e).__name__, e)
        args.map_chain = tuple(args.imagery)        # (the world map's photos keep the whole chain: map_imagery)
        if genground.ON:            # (the generated ground: Sentinel-2 alone, no 1 m photo fetched anywhere)
            args.imagery = genground.chain(args.imagery)
            log.info("generated ground on: imagery chain %s", ",".join(args.imagery))
    if "BNGE_DEM_CDN" not in os.environ:     # (Mapterhorn's z0-12 from the tile host where the switch says: dem.py)
        import cdn as cdnmod
        try:
            rel = cdnmod.dem_release(netfetch.Fetcher(offline=args.offline), args.cache_dir)
        except Exception as e:
            log.warning("cdn: %s: %s", type(e).__name__, e)
            rel = None
        os.environ["BNGE_DEM_CDN"] = rel or "off"   # (the block workers read it at their import of dem)
        mtrelease.MT_CDN_RELEASE = rel
    import mtarchive as mtarchivemod   # (a run's metadata snapshot is this start's own: none inherited from another)
    os.environ.pop(mtarchivemod.START_BINDINGS_ENV, None)
    os.environ.pop(mtarchivemod.START_LIST_ENV, None)
    if revisitmod.ENDPOINT_ENV not in os.environ:  # (tq187: the archives' binding absent: an endpoint session, its items
        # keyed apart; before the workers start and any key is made. tq205b: also when the place this start will
        # load (startplace.start_point: the preloader's) lies in an archive with no readable copy, where a pinned
        # session's deeper reads fault for good (tq204's 94 % loop). One mode per run, chosen here, never again)
        try:
            import startplace
            try:
                start = startplace.start_point(args.user_dir)
            except Exception as e:  # (only the place's part of the choice is lost)
                log.info("elevation: the start place not read (%s: %s)", type(e).__name__, e)
                start = None
            # (env: the binding and file list it read become the run's snapshot, read by every worker for the whole
            # run and never refreshed: Codex r205h P1-1)
            ep, why = demmod.start_endpoint_session(os.path.join(args.cache_dir, "dem"),
                                                    netfetch.Fetcher(offline=args.offline), args.offline, start,
                                                    env=os.environ)
        except Exception as e:
            log.warning("mtarchive: %s: %s", type(e).__name__, e)
            ep, why = False, None
        if ep:
            os.environ[revisitmod.ENDPOINT_ENV] = revisitmod.new_endpoint_session_value()  # (session-local keys)
            log.info("elevation: %s: an endpoint session (the live tile endpoint's heights are complete, everything "
                     "built is kept under keys of its own)", why)
    elif revisitmod.mint_endpoint_token():     # (BNE_MT_ENDPOINT=on given: per start too, round 2 #4)
        log.info("elevation: endpoint session asked for: keys of this start's own")
    # (tq334: a start's token gets its session answer ledger, before any worker starts: they inherit its port; no
    # token, no ledger, and a BNGE_DEM_LEDGER_KEY inherited from elsewhere removed)
    import demledger as demledgermod
    demledgermod.start_for_env(log)
    if "BNGE_DECISIONS" not in os.environ:   # (the shared decision archives where the switch says: decisions.py)
        import cdn as cdnmod
        try:
            on = not args.offline and cdnmod.decisions_on(netfetch.Fetcher(offline=args.offline), args.cache_dir)
        except Exception as e:
            log.warning("cdn: %s: %s", type(e).__name__, e)
            on = False
        os.environ["BNGE_DECISIONS"] = "on" if on else "off"    # (before the workers start: they inherit it)
    # (tq557 D3 S7: the revisit keys' namespace of this run, decided once here from the switch and the cache's
    # decisions/ folder, before any worker starts: they inherit it; one inherited from elsewhere is not taken)
    os.environ.pop(revisitmod.NS_ENV, None)
    os.environ[revisitmod.NS_ENV] = revisitmod.namespace_value(revisitmod.namespace(args.cache_dir))
    if "BNGE_LIDARZ" not in os.environ:      # (the lidar road heights from the CDN where the switch says: lidarz.py)
        import cdn as cdnmod
        try:
            on = not args.offline and cdnmod.lidarz_on(netfetch.Fetcher(offline=args.offline), args.cache_dir)
        except Exception as e:
            log.warning("cdn: %s: %s", type(e).__name__, e)
            on = False
        os.environ["BNGE_LIDARZ"] = "on" if on else "off"       # (before the workers start: they inherit it)
    log.info("download cache: %s", args.cache_dir)
    import overture as overturemod     # (frozen here, before any worker starts: every process of this start reads it)
    log.info("Overture release %s (this build's own: %s)", overturemod.effective(), overturemod.RELEASE)
    try:                # (the settings page's Experimental switches, put in this environment before the start)
        import experimental
        on = sorted({k for _sid, env, _n in experimental.FEATURES for k in env if os.environ.get(k)})
        if on:
            log.info("experimental switches: %s", ", ".join(f"{k}={os.environ[k]}" for k in on))
    except Exception:
        pass
    raise_open_files()
    try:                # (npyguard at this file's top: an AVX-512 CPU's numpy kernels held back)
        on512 = npyguard.avx512_active()
        if on512:
            log.warning("numpy dispatches AVX-512 kernels (%s; %s=%r): this machine's plans may differ in the last "
                        "bits from other players'", " ".join(on512), npyguard.ENV, os.environ.get(npyguard.ENV))
        elif os.environ.get(npyguard.ENV):
            log.info("numpy's AVX-512 kernels held back (%s=%s)", npyguard.ENV, os.environ[npyguard.ENV])
    except Exception:
        pass
    import sampler
    sampler.maybe_start()           # BNGE_SAMPLE=<path>: a sampling profile of this process's threads (debugging)
    import budget
    hand = args.hand                # (read and applied at the start: start_cores)
    if args.settings_error is not None:
        log.warning("could not read the settings page's server choices: %s", args.settings_error)
    elif args.chosen:
        log.info("the settings page: the server on %s", ", ".join(args.chosen))
    import cliffsettings
    cliffsettings.capture_startup(settings=args.settings_file)   # (the start's one read: tq259 round 6, Codex r259e #2)
    if args.season != "auto":
        hand.append("seasonDate")       # a forced --season wins over the World page
    try:            # (the same moment's start-time values for the settings page's restart button: srvrestart.py)
        args.start_settings, args.start_fixed = (srvrestartmod.start_view(
            args.user_dir, square=heightmap.SQUARE, hand=hand, settings=getattr(args, "settings_file", None))
            if args.user_dir else (None, []))
    except Exception as e:
        log.warning("could not read the settings for the restart button: %s", e)
        args.start_settings, args.start_fixed = None, []
    global BELOW_GAME
    BELOW_GAME = bool(args.nice and args.nice > 0)     # (Connection.catch_up: no game cores lent at the game's priority)
    if args.nice:
        try:
            # all threads: below the game's main and physics threads (Windows: the "below normal" class)
            how = budget.lower_priority(args.nice)
            if how:
                log.info("server priority: %s", how)
        except (OSError, AttributeError) as e:
            log.warning("could not lower the process priority: %s", e)
    if args.sched == "auto":
        # Idle scheduling keeps the server off the game's CPU time when they share cores; with cores of its own (the
        # split below) it only made every server process equal: the workers' niceness (the ground under the car
        # first, NICE_ROADS / NICE_FAR) counts for nothing between idle-class tasks, and on a Steam Deck a teleport's
        # block took 105-170 s behind the far field and the road tiles (2026-10-20; 1.6 s on a desktop)
        # (the split made at the start, start_cores: no second plan)
        args.sched = "normal" if args.cpu_split.server else "idle"
    if args.sched == "idle" and hasattr(os, "sched_setscheduler") and hasattr(os, "SCHED_IDLE"):
        # Linux: CPU time only when a core would idle otherwise (the worker processes and threads made after this
        # inherit it). A recorded session (2026-10-15): with the server over 3 cores the game's physics fell behind
        # real time in 22 % of seconds (5 % under 1 core) and frame spikes nearly tripled; niceness alone still
        # gives it slices of the game's cores
        try:
            os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
        except OSError as e:
            log.warning("could not set idle scheduling: %s", e)
    if os.environ.get("BNGE_TRACEMALLOC"):      # (before the caches are made: main_async's trace_mem reports them)
        import tracemalloc
        tracemalloc.start(1)
    game_cpus = server_cpus = None
    small = budget.apply()
    machine_profile(args, small)
    if os.environ.get("BNGE_FAST_BASE_V"):     # (A/B: FAST_BASE_V in m/s)
        globals()["FAST_BASE_V"] = float(os.environ["BNGE_FAST_BASE_V"])
    if args.pin == "on" and (sys.platform.startswith("linux") or sys.platform == "win32"):   # (Windows: KyzoFox, PR #112)
        # (planned and put on this process at its start: start_cores, cpupin.start_split)
        server_cpus, game_cpus, cap, err = args.cpu_split
        # (the native kernels' threads per call, earthfast par.rs: inherited by the worker processes; the CPU set
        # caps them anyway, this only on a machine of few cores: counted before the pin, which narrows what it counts)
        if cap and not os.environ.get("BNGE_NATIVE_THREADS"):
            os.environ["BNGE_NATIVE_THREADS"] = str(cap)
        if err is not None:
            log.warning("could not split the cores: %s", err)
            game_cpus = None
        elif server_cpus:
            # (tools/session_report.py reads the start of this line; tq256: the core classes and choice after it)
            log.info("cores: the server on CPUs %s, the game on %s (cpupin.py; --pin off); %s",
                     ",".join(map(str, sorted(server_cpus))), ",".join(map(str, sorted(game_cpus))),
                     cpupin.describe())
        elif cpupin.INFO.get("slow") or "not applied" in cpupin.INFO.get("how", ""):    # (no split: why)
            log.info("cores: not split; %s", cpupin.describe())
    args.game_cpus = game_cpus
    args.server_cpus = server_cpus if game_cpus else None
    restart = []
    try:
        asyncio.run(main_async(args, restart))
    except KeyboardInterrupt:
        pass
    except Exception:
        if not restart:
            raise
        log.exception("restart: the clean stop failed part way; the server is started again all the same")
    if restart:         # the settings page's "Restart world server": the workers stopped, exit for the supervisor
        srvrestartmod.finish(log)


if __name__ == "__main__":
    main()
