"""Cache keys follow every input that changes output (the road revamp's R1, 2026-11-16).

- The elevation's identity (mapdata.dem_identity: dem.ELEVATION_ID pinned per app release, the decoding, the measured
  road heights' version) is in MapData.versions(), so in the road plans' and cell facts' keys, the road tiles' and the
  shared decisions' version key: plans made on another elevation are never found under the same key.
- The BNGE_* reads of the road output modules either change no output (NO_OUTPUT: each with its reason) or are keyed
  like the build switches (revisit.OUTPUT_ENV); a new read fails here until it is one or the other.
- A helper's per-client roads-in-the-ground setting is in the road tile's key.
- Every BNGE_* read of the server, the native module and the launcher is keyed or route-only in the terrain blocks'
  and chunks' env_key (ENV_INVENTORY, each with its reason); route-only is 1.11.0's set plus NEW_ROUTE.
"""
import os
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import decisions  # noqa: E402
import dem  # noqa: E402
import mapdata  # noqa: E402
import plancache  # noqa: E402
import revisit  # noqa: E402

# The modules whose output is road plans, cell facts, road tiles, paint or the elevation under them.
OUTPUT_MODULES = (
    "roads", "grading", "roadmesh", "surface", "mapdata", "overture", "osmtags", "oneway_joins", "lanesections",
    "levelways", "roadsmooth", "railways", "railtags", "markings", "rampmerges", "gradesep", "roadz", "dem",
    "footbridges", "bridgetypes", "carriageways", "crossings", "roadlanes", "roadwidth", "navgraph", "plancache",
    "decisions", "l0roads", "sidewalks", "guardrails", "tunnellids", "subsea", "deckspans", "railroadseam",
    "junctions", "roadcorners", "medians", "medianbarriers", "railprofile", "railbridges", "portals", "germanroads",
    "franceroads", "europewalks", "roadsurf", "lidarz", "pmtiles", "hrdem", "lidarbc", "mtarchive", "polardem",
    "bdtopo", "hkbuildings", "hklamps", "blockworker", "specs", "tapers", "experimental")

# BNGE_* reads of those modules that change no output, and why.
NO_OUTPUT = {
    "BNGE_FULL_SPEED": "whether Windows may throttle the server's processes (budget.full_speed; experimental names it)",
    "BNGE_CIP_PLANS": "complete plan arrays restored byte for byte under the same planning inputs",
    "BNGE_FACTS_LOG": "a log line per cell's facts",
    "BNGE_DEC_STATS": "tq557 D3 S10: the decision archive's counters as a log line (decisions, mapdata's decode "
                      "counts, railtags' token counts); nothing made, kept or keyed reads it",
    "BNGE_RAIL_JOIN_MEMO": "railprofile's memo of the pure rail_join_beds kernel, keyed by every argument byte: "
                           "the same bytes on or off",
    "BNGE_HANDOVER_DUMP": "a probe's JSON of the deck ends' hand-over beside the exact deck (BNE_ROADSYS=structures)",
    "BNGE_PLAN_RUN": "the run's shared plan folder (where, not what)",
    "BNGE_ENU_AHEAD": "when the ENU frames are made (scheduling)",
    "BNGE_BNWT_URL": "where the prebaked input tiles are read (the same Overture rows)",
    "BNGE_MAP_SOURCE": "keyed by MapData.versions()['mapsrc'] (pmtiles.source_key)",
    "BNGE_OSM_FUEL": "keyed by MapData.versions()['osmfuel']",
    "BNGE_DUCKDB_THREADS": "DuckDB's threads per query",
    "BNGE_OVERTURE_RELEASE": "keyed by MapData.versions()['overture'] (overture.effective: the release every reader "
                             "of the process uses, frozen at its first ask; tests/test_overture_release.py)",
    "BNGE_OVERTURE_DEDUP_ALWAYS": "the dedup by id runs where an id repeats either way: the same rows",
    "BNGE_LIDAR_CLAIMS": "which process reads the lidar (scheduling)",
    "BNGE_LIDAR_PREFETCH": "lidar read ahead (scheduling)",
    "BNGE_LIDAR_PREFETCH_CELLS": "lidar read ahead (scheduling)",
    "BNGE_LIDAR_PREFETCH_WAIT": "lidar read ahead (scheduling)",
    "BNGE_LIDAR_THREADS": "lidar reader threads",
    "BNGE_LIDARZ": "the project's signed copy of the same lidar answers (lidarz.lkey_doc holds roadz.VERSION)",
    "BNGE_LIDARZ_URL": "where that copy is read",
    "BNGE_LIDARZ_WAIT": "how long it is waited for (a miss reads the point clouds: the same answer)",
    "BNGE_NET_MBPS": "the network's speed estimate",
    "BNGE_PRECACHE_LIDAR_WAIT": "a wait (an incomplete read is a revisit fault, never kept)",
    "BNGE_ROADZ_SESSION": "the run's session folder",
    "BNGE_DEM_ARCHIVES": "archive access; the unversioned endpoint faults every build that uses it",
    "BNGE_DEM_CDN": "effective Mapterhorn release and mode keyed by dem.SOURCE_ID and dem.source_cache_id()",
    "BNGE_DEM_MIRROR_MB": "the decoded tiles' disk budget",
    "BNGE_MT_START_BINDINGS": "the run's snapshot of the archives' binding (which copy of the file on disk, as unkeyed "
                              "as that file)",
    "BNGE_MT_START_LIST": "the run's snapshot of Mapterhorn's file list (which copy of the file on disk, as unkeyed as "
                          "that file)",
    "BNGE_DEM_MIRROR_ZSTD": "the decoded tiles' on-disk packing (lossless)",
    "BNGE_SHAREDMEM": "one copy of a decoded tile in memory for all processes, or one each: the same bytes",
    "BNGE_MIRROR_AUTO_PRUNE": "the map-data mirror's background pruner started or not (tq1660; tools/run_tests.py sets "
                              "0): which files stay on disk, never what a read returns",
    "BNGE_DEM_SINGLE_FLIGHT": "one download per tile on the machine (scheduling)",
    "BNGE_PLANCACHE": "the within-run plan cache on or off (the same plans)",
    "BNGE_DECISIONS": "the shared archives on or off (their items are this server's own keys' plans)",
    "BNGE_DECISIONS_PUBKEY": "the builder keys accepted",
    "BNGE_DECISIONS_REQUEST": "asking for an archive to be built",
    "BNGE_DECISIONS_REQUEST_URL": "where",
    "BNGE_DECISIONS_URL": "where the archives are read",
    "BNGE_L0_ROADS": "the teleport's provisional block only (replaced by the graded block; blockcache keys every "
                     "BNGE_*)",
    "BNGE_L0_GROUND": "the provisional block's stand-in photo (likewise)",
    "BNGE_L0_BLEND_POW": "the provisional block only (likewise)",
    "BNGE_L0_BLUR_M": "the provisional block only (likewise)",
    "BNGE_CACHE_DIR": "the cache folder",
    "BNGE_ROADSURF_T0": "the server's start time handed to its processes",
    "BNGE_PMT_BASE": "where Overture's tiles are read",
    "BNGE_MT_BINDINGS": "where Mapterhorn's archive list is read",
    "BNGE_BDTOPO_WAIT": "a wait (when a tile is built, not what)",
    "BNGE_HK_LAMPS_WAIT": "a wait (when a tile is built, not what)",
    "BNGE_HK_BUILDINGS_WAIT": "a wait (when a tile is built, not what)",
    "BNGE_DEM_STATS": "statistics",
    "BNGE_FARTRACE": "a trace",
    "BNGE_JOBTRACE": "tq384's opt-in job trace (jobtrace.py): records only; no argument, order, lock or output "
                     "reads it",
    "BNGE_MEMATTR_S": "memory attribution",
    "BNGE_SAMPLE": "a sampling profiler",
    "BNGE_STACK_DUMP_S": "stack dumps",
    "BNGE_TRACEMALLOC": "memory tracing",
    "BNGE_BRIDGE_LANE": "the bridge-ahead lane: which road tile starts first and the plans-ahead order (scheduling, "
                        "deckspans.LANE_ON; tq304)",
    "BNGE_SHORT_CLIMB": "tq408's opt-in short-retry climb (roads.SHORT_CLIMB): when a short road tile is built again, "
                        "never what a build makes or sends",
}

NAME = re.compile(r"BNGE_[A-Z0-9_]*[A-Z0-9]")


def reads():
    """{BNGE_* name: [modules]} of the output modules."""
    out = {}
    for m in OUTPUT_MODULES:
        p = HERE / f"{m}.py"
        if not p.exists():
            continue
        for name in set(NAME.findall(p.read_text(encoding="utf-8"))):
            out.setdefault(name, []).append(m)
    return out


class EnvReadTest(unittest.TestCase):
    def test_every_read_is_keyed_or_changes_nothing(self):
        got = reads()
        self.assertIn("BNGE_ROADS_IN_GROUND", got, "the scan sees the modules")
        unknown = {k: v for k, v in got.items() if k not in NO_OUTPUT and k not in revisit.OUTPUT_ENV}
        self.assertEqual(unknown, {}, "a BNGE_* read of an output module: key it (revisit.OUTPUT_ENV, or a BNE_* "
                                      "switch) or list it in NO_OUTPUT with the reason it changes nothing")

    def test_output_settings_are_keyed(self):
        for name in revisit.OUTPUT_ENV:
            revisit._switches.clear()
            base = revisit.switches_key()
            with mock.patch.dict(os.environ, {name: "0"}):
                revisit._switches.clear()
                self.assertNotEqual(revisit.switches_key(), base, name)
                self.assertTrue(revisit.keyed_env(name))
            revisit._switches.clear()

    def test_not_switches_stay_out(self):
        self.assertFalse(revisit.keyed_env("BNGE_DEM_CDN"))
        self.assertFalse(revisit.keyed_env("BNE_TELEMETRY"))
        self.assertFalse(revisit.keyed_env("BNE_LANGUAGE"), "the launcher's interface language builds no different world")
        self.assertFalse(revisit.keyed_env("BNE_START_PRELOAD"), "a test tool without it finds a player's kept items")
        self.assertTrue(revisit.keyed_env("BNE_ROADSURF"))

    def test_retired_tunnels_switch_keys_as_unset(self):
        """BNE_ROADSYS_TUNNELS is retired (tq259 round 14: the record-built tunnels are removed from the server): any
        leftover value, on or off or garbage, keys exactly as the variable unset (a server or a developer's shell with
        the 2026-11-26 playtest's =1 still set builds and finds the default's items), it is no build switch, it has no
        version, and nothing reads it as an on-only switch. (Was test_on_only_switch: on at 1 / true / yes / on keyed
        apart; that requirement went with the switch.)"""
        name = "BNE_ROADSYS_TUNNELS"
        env = {k: v for k, v in os.environ.items() if k != name}

        def key(v):
            e = dict(env) if v is None else dict(env, **{name: v})
            with mock.patch.dict(os.environ, e, clear=True):
                revisit._switches.clear()
                try:
                    return revisit.switches_key()
                finally:
                    revisit._switches.clear()
        unset = key(None)
        for v in ("on", "1", "true", "YES", " On ", "off", "0", "", "onn", "7"):
            self.assertEqual(key(v), unset, v)
        self.assertFalse(revisit.keyed_env(name))
        self.assertIn(name, revisit.NOT_SWITCHES)
        self.assertNotIn(name, revisit.ON_ONLY)
        self.assertNotIn(name, revisit.SWITCH_VERSIONS)
        self.assertNotIn(name, revisit.UNKEYED_VALUES)

    def test_the_launchers_notes_are_no_switches(self):
        """What the launcher tells the server of the packaged app (selfupdate: the AppImage's path and file, a copy an
        update restarted) is in no key: the Linux app keeps in its first session after an update, and before its
        file is replaced, what later sessions find."""
        import selfupdate
        notes = {selfupdate.APP_PATH_ENV: "/d/BeamNG.Earth.AppImage", selfupdate.APP_ID_ENV: "1:2",
                 selfupdate.RESTARTED_ENV: "1"}

        def keys(more):
            env = {k: v for k, v in os.environ.items() if k not in notes}
            with mock.patch.dict(os.environ, dict(env, **more), clear=True), \
                    mock.patch.object(revisit, "_switches", []), mock.patch.object(revisit, "_code", []):
                return revisit.code_key(), revisit.switches_key(), revisit.plans_switches_key()
        self.assertEqual(keys(notes), keys({}))
        self.assertNotEqual(keys({"BNE_ANOTHER": "1"}), keys({}))

    def test_the_ice_near_the_car_is_no_switch(self):
        """BNE_NEAR_ICE (seaice.py): a live message only, as the winter's own switches."""
        def keys(more):
            env = {k: v for k, v in os.environ.items() if k != "BNE_NEAR_ICE"}
            with mock.patch.dict(os.environ, dict(env, **more), clear=True), \
                    mock.patch.object(revisit, "_switches", []), mock.patch.object(revisit, "_code", []):
                return revisit.code_key(), revisit.switches_key(), revisit.plans_switches_key()
        for v in ("on", "off"):
            self.assertEqual(keys({"BNE_NEAR_ICE": v}), keys({}), v)

    def test_on_only_switch(self):
        """BNE_MT_ENDPOINT, BNE_MAPPED_FOOTPATHS (PR #1614) and Norway's two of PR #1622: keyed only when on (one spelling
        for every on value)."""
        self.assertEqual(revisit.ON_ONLY, ("BNE_MT_ENDPOINT", "BNE_MAPPED_FOOTPATHS", "BNE_NVDB_WIDTHS",
                                           "BNE_NORWAY_ROCK_PORTALS"))

# Every BNGE_* name the server (server/**/*.py but its tests), the native module (native/earthfast/src/**/*.rs) and
# launcher.py read, as the terrain blocks' and chunks' base key (blockcache.env_key) treats it: KEYED (in the key: any
# value, '' included, is its own key) or ROUTE (blockcache._ENV_IGNORED: where, when or how fast, never what). A name
# is route-only only when shown to change no kept byte; the rest stay keyed, whatever they look like. A new read fails
# here until it is classified with its reason (Codex r294b-livelate P1: 55d328b91 ignored LIDARZ, DECISIONS,
# PLANCACHE, ... that change output). The route-only set is 1.11.0's (v1.11.0-beta, a335e9730) plus NEW_ROUTE: a
# default install's env_key and place-note filenames (_latest_path) stay 1.11.0's (Codex r294b-livelate P2).
KEYED, ROUTE = "keyed", "route-only"
_KEPT = "keyed as in 1.11.0 (Codex r294b-livelate P1: output or accepted-answer identity not shown unchanged)"
ENV_INVENTORY = {
    # --- route-only: 1.11.0's own (a335e9730's _ENV_IGNORED) ---
    "BNGE_AHEAD_BATCH": (ROUTE, "earthd: a round's map tiles fetched in batches first (fetch order)"),
    "BNGE_BAKE_FETCH": (ROUTE, "earthd: the data repo's packs fetched or not (where inputs come from, keyed by them)"),
    "BNGE_BLOCKCACHE": (ROUTE, "this cache itself on or off"),
    "BNGE_BLOCKCACHE_MB": (ROUTE, "this cache's disk budget (set by earthd from the cache cap)"),
    "BNGE_BLOCK_NOTE_LOG": (ROUTE, "a log line of what a place's note is keyed by"),
    "BNGE_BUDGET": (ROUTE, "budget: the memory tier forced (process counts and caches)"),
    "BNGE_CACHE_DIR": (ROUTE, "the cache folder (launcher sets it)"),
    "BNGE_CACHE_WALK_BACKGROUND": (ROUTE, "cache: the I/O priority of the start-up walk and prunes on Windows (when, not what)"),
    "BNGE_CACHE_WALK_DELAY_S": (ROUTE, "cache: when the eviction walk starts"),
    "BNGE_CATCHUP_LEND": (ROUTE, "earthd: the game's cores lent while catching up (scheduling)"),
    "BNGE_CATCHUP_LEND_NORMAL": (ROUTE, "earthd: ... also at normal priority (scheduling)"),
    "BNGE_CDAE_PLAIN": (ROUTE, "cdae: the model files' packing on disk"),
    "BNGE_CDN_BASE": (ROUTE, "imagery: where the tile host is"),
    "BNGE_CDN_SWITCH": (ROUTE, "overturepick: where the CDN switch is read"),
    "BNGE_CGROUP_MEM": (ROUTE, "budget: the cgroup's memory limit read or not"),
    "BNGE_DEM_MEM_TILES": (ROUTE, "budget: decoded DEM tiles kept per process (memory)"),
    "BNGE_MAPDATA_MB": (ROUTE, "budget: decoded map-data layers MB kept per process (memory)"),
    "BNGE_DEM_MIRROR_MB": (ROUTE, "dem: the decoded tiles' disk budget"),
    "BNGE_DEM_MIRROR_ZSTD": (ROUTE, "dem: the decoded tiles' on-disk packing (lossless)"),
    "BNGE_SHAREDMEM": (ROUTE, "sharedmem: one copy of a decoded tile for all processes, or one each"),
    "BNGE_DEM_STATS": (ROUTE, "blockworker: DEM statistics in the log"),
    "BNGE_DUCKDB_THREADS": (ROUTE, "overture: DuckDB's threads per query"),
    "BNGE_EMERGENCY_TRIM": (ROUTE, "earthd: memory trimmed at an emergency"),
    "BNGE_FACTS_LOG": (ROUTE, "roads: a log line per cell's facts"),
    "BNGE_DEC_STATS": (ROUTE, "decisions (tq557 D3 S10): the archive's counters in the log at exit; records only"),
    "BNGE_DEC_NS": (KEYED, "revisit (tq557 D3 S7): earthd's archive namespace handed to its workers; keyed but "
                           "\"off\" keys as unset (blockcache._ENV_UNSET_AT): archive-off keys stay db446ba51's, "
                           "\"dec:N\" / \"decseen:N\" keep keys of their own (DecNamespaceEnvKeyTest)"),
    "BNGE_ES_BORDERS": (KEYED, "spainhouses: the border data the Spanish look goes by this run (earthd sets it with "
                               "BNE_ES_HOUSES on only, and it keys then only; in revisit.code_key too)"),
    "BNGE_FARTRACE": (ROUTE, "blockworker: a trace"),
    "BNGE_FAST_BASE_V": (ROUTE, "earthd: the fast base speed for scheduling (A/B)"),
    "BNGE_FIN_WORKER": (ROUTE, "earthd: which process renders the finishes (A/B)"),
    "BNGE_FULL_PIN_GAME": (ROUTE, "earthd: the game's CPU pinning"),
    "BNGE_HELPER_RADIUS_M": (ROUTE, "sharehelper: which cells a helper plans (where, not what)"),
    "BNGE_FULL_SPEED": (ROUTE, "budget.full_speed: whether Windows may throttle the server's processes"),
    "BNGE_HUNG_DUMP_S": (ROUTE, "pools: when a hung job's stacks are dumped"),
    "BNGE_IDLE_SHED_S": (ROUTE, "budget: when an idle server sheds memory"),
    "BNGE_IGN_RATE": (ROUTE, "netfetch: IGN's request rate"),
    "BNGE_IMG_HOST_POOLS": (ROUTE, "imagery: connection pools per host"),
    "BNGE_LEAN": (ROUTE, "budget: the lean tier on or off (process counts)"),
    "BNGE_LEAN_POOLS": (ROUTE, "earthd: lean pools (process counts)"),
    "BNGE_LEAN_PROCS": (ROUTE, "earthd: lean process count"),
    "BNGE_LIDAR_CLAIMS": (ROUTE, "roadz: which process reads the lidar (scheduling)"),
    "BNGE_LIDAR_THREADS": (ROUTE, "roadz: lidar reader threads"),
    "BNGE_LOW_FREE_GB": (ROUTE, "budget: the free memory threshold (A/B)"),
    "BNGE_MAX_RAM_GB": (ROUTE, "cpupin/budget: the RAM cap (set by cpupin)"),
    "BNGE_MEMATTR_S": (ROUTE, "memory attribution in the log"),
    "BNGE_MEMTABLE": (ROUTE, "budget: the run's shared memory table name"),
    "BNGE_MEMWATCH": (ROUTE, "memwatch on or off"),
    "BNGE_MEMWATCH_S": (ROUTE, "memwatch's check cadence"),
    "BNGE_MT_START_BINDINGS": (ROUTE, "mtarchive: the run's snapshot of the archives' binding (copy on disk)"),
    "BNGE_MT_START_LIST": (ROUTE, "mtarchive: the run's snapshot of Mapterhorn's file list (copy on disk)"),
    "BNGE_NETLOG": (ROUTE, "netfetch: a log line per request"),
    "BNGE_NETLOG_STACK": (ROUTE, "netfetch: ... with its caller"),
    "BNGE_NETSTATE": (ROUTE, "netstate: the run's shared network-state name"),
    "BNGE_NET_LATENCY_MS": (ROUTE, "netfetch: a test's added latency"),
    "BNGE_NET_MBPS": (ROUTE, "netfetch: a test's speed limit"),
    "BNGE_NO_BASE_PACK": (ROUTE, "terraincache: base photos not packed (on-disk form)"),
    "BNGE_PHOTO_PNG": (ROUTE, "terraincache: photos kept as PNG (on-disk form)"),
    "BNGE_PHOTO_PROCESS": (ROUTE, "earthd: which process makes photos"),
    "BNGE_PLAN_RUN": (ROUTE, "roads: the run's shared plan folder (where, not what)"),
    "BNGE_POOL_EXTRA_IDLE_S": (ROUTE, "pools: when extra processes stop"),
    "BNGE_PRECACHE_LIDAR_WAIT": (ROUTE, "roadz: a wait (an incomplete read is a revisit fault, never kept)"),
    "BNGE_PREFETCH_SPARE": (ROUTE, "earthd: spare imagery prefetch slots"),
    "BNGE_PROVISIONAL_FOLLOW_S": (ROUTE, "earthd: when a provisional block is followed by the real one"),
    "BNGE_PROV_HERE": (ROUTE, "earthd: which process builds a teleport's first block"),
    "BNGE_RANGE_PAR_BLOCKS": (ROUTE, "rangeread: parallel range reads"),
    "BNGE_REPORT_URL": (ROUTE, "reportsend: where player reports go"),
    "BNGE_ROADSURF_T0": (ROUTE, "roadsurf: the run's start time (the verdicts' digests are in the keys)"),
    "BNGE_ROADZ_SESSION": (ROUTE, "earthd: the run's roadz session folder (per run)"),
    "BNGE_ROAD_TILE_TIMEOUT": (ROUTE, "earthd: a road job's timeout"),
    "BNGE_ROTATE_MB": (ROUTE, "budget: the pools' rotation ceiling (A/B)"),
    "BNGE_SAMPLE": (ROUTE, "sampler: a sampling profiler"),
    "BNGE_SERVER_CORES": (ROUTE, "cpupin: the server's cores (set by cpupin)"),
    "BNGE_SERVER_CORE_CLASS": (ROUTE, "cpupin: the core type (set by cpupin)"),
    "BNGE_SERVER_LOG": (ROUTE, "reportsend: the server log's path"),
    "BNGE_SHADER_STAMP": (ROUTE, "launcher: whether the native game gets -noLoadShaderCache (Linux direct start)"),
    "BNGE_SHARE_BPS": (ROUTE, "mpshare: send rate"),
    "BNGE_SHARE_PREFETCH_M": (ROUTE, "mpshare: which cells are asked for"),
    "BNGE_SHARE_WAIT_S": (ROUTE, "mpshare: a wait for a cell coming"),
    "BNGE_SHED_MB": (ROUTE, "budget: the shed ceiling (A/B)"),
    "BNGE_SOURCE_ID": (ROUTE, "revisit.SOURCE_ENV: the source fingerprint the code id is made of, for the workers"),
    "BNGE_SIM_BUMP": (ROUTE, "revisit.SIM_BUMP: in the code id; an older generation's blocks must still be found"),
    "BNGE_SMALL_COMPACT": (ROUTE, "earthd: the small machine's compact pools (process layout)"),
    "BNGE_STACK_DUMP_S": (ROUTE, "blockworker: when a slow tile's stacks are logged"),
    "BNGE_STALE_ANY_SWITCHES": (ROUTE, "revisit: stale mode across switch sets (debugging)"),
    "BNGE_SWITCH_MS": (ROUTE, "earthd: the GIL switch interval"),
    "BNGE_TASKS_PER_CHILD": (ROUTE, "budget: jobs per process before it is replaced"),
    "BNGE_TELEPORT_FULL": (ROUTE, "cpupin: all cores at a teleport (scheduling)"),
    "BNGE_TOTAL_GB": (ROUTE, "budget: the machine's memory (A/B)"),
    "BNGE_TRACEMALLOC": (ROUTE, "memory tracing"),
    "BNGE_TREE": (ROUTE, "budget: the memory tree on or off"),
    "BNGE_TREE_MB": (ROUTE, "budget: the whole server's budget (A/B)"),
    "BNGE_VIEW_PENALTY": (ROUTE, "farfield: the far tiles' order (experiments)"),
    "BNGE_WARM_READ": (ROUTE, "staging: files read ahead to warm the OS cache"),
    "BNGE_WIN_TRIM": (ROUTE, "budget: Windows working-set trim"),
    # --- route-only: new on this branch (NEW_ROUTE); none is set by any server start ---
    "BNGE_CIP_BATCH": (ROUTE, "cip: grouping reads of the same compressed sections"),
    "BNGE_CIP_PACKS": (ROUTE, "cip: grouping local files containing original records"),
    "BNGE_CIP_DIRECT": (ROUTE, "cip: read original sections in place instead of writing mirrors"),
    "BNGE_CIP_OUTPUT": (ROUTE, "terraincache: lossless storage and publication after the block is built"),
    "BNGE_CIP_REUSE": (ROUTE, "staging: matching delivered bytes, retry and repaint scheduling"),
    "BNGE_CIP_GROUND": (ROUTE, "staging: ordered road reads and photo correction after block caching"),
    "BNGE_CIP_DEFER_PHOTO": (ROUTE, "staging: scheduling the initial full photo"),
    "BNGE_CIP_PLANS": (ROUTE, "plancache: restore the identical complete planning inputs"),
    "BNGE_CIP_ELEVATION": (ROUTE, "dem: use complete, lossless packed DEM mirror records"),
    "BNGE_CIP_ADAPTIVE": (ROUTE, "staging: cache admission and final photo material replay"),
    "BNGE_CIP_DRIVE": (ROUTE, "staging: distant mesh retention and retry timing only"),
    "BNGE_RANGE_MAP": (ROUTE, "rangeread: a worker keeps its blocks as their files' mappings or as copies, the same bytes"),
    "BNGE_LIVE_LATE": (ROUTE, "earthd build_roads_geo: which pool runs a live road rebuild (same job, same args)"),
    "BNGE_LATE_PROCS": (ROUTE, "latework.processes: the late pool's process count (which process runs a job)"),
    "BNGE_ROAD_SLOTS": (ROUTE, "earthd: the road pool as n 1-process pools or one n-process executor (same jobs)"),
    "BNGE_BRIDGE_LANE": (ROUTE, "deckspans.LANE_ON (set by no start): earthd Connection.bridge_lane's pose deckWait (deck_first rank) and warm_roads' first= order of the same cells; no job argument or key reads it (argued, not proven, for block bytes)"),
    "BNGE_JOBTRACE": (ROUTE, "jobtrace.py (tq384 stage 0, set by no start): the opt-in job trace's directory; records only, no job argument, order or output reads it; stripped from BNGE_SERVER_ENV's key too"),
    "BNGE_JOBTRACE_RUN": (ROUTE, "jobtrace.py: the trace's run id, made by its first process and inherited by its workers; records only"),
    "BNGE_SHORT_CLIMB": (ROUTE, "roads.py (tq408, set by no start): GeoTracker's short-retry climb; only when a short road tile is built again, never what; stripped from BNGE_SERVER_ENV's key too"),
    "BNGE_DEM_LEDGER_KEY": (ROUTE, "demledger.py (tq334): the session answer ledger's loopback port and per-start secret, set by earthd's start only with a token (whose keys are per start already) and inherited by its workers; which process answers, never what is kept; masked in reports by its name"),
    "BNGE_LOCKS_LOCAL": (ROUTE, "xproc.local_locks: the switch for where the lock and claim files go (auto/on/off); which file a lock is, never what is made; stripped from BNGE_SERVER_ENV's key too"),
    "BNGE_XPROC_LOCAL": (ROUTE, "xproc: the run's folder for lock and claim files, set by earthd (where, not what); stripped from BNGE_SERVER_ENV's key too"),
    "BNGE_XPROC_ROOT": (ROUTE, "xproc: the cache folder whose locks go to that folder, set by earthd (where, not what); stripped from BNGE_SERVER_ENV's key too"),
    "BNGE_XPROC_WAITS": (ROUTE, "xproc.py / pools.py: per-run external lock wait folder; watchdog scheduling only, changes no kept byte"),
    # --- keyed ---
    "BNGE_ROAD_ORDER": (KEYED, "earthd (tq528 D6, set by no start, default off): the default tier's road pool order (roads first, trees after a grace); not shown to change no kept byte (trees batch composition, who plans), and ROUTE would need blockcache._ENV_IGNORED, inside the closure"),
    "BNGE_3DMR_KEEP_WEDGES": (KEYED, "threedmr: skips the wedge clean-up (model geometry)"),
    "BNGE_3DMR_NO_REPOSITION": (KEYED, "threedmr: skips the model's repositioning (model placement)"),
    "BNGE_3DMR_NO_YAW": (KEYED, "threedmr: skips the model's yaw (model placement)"),
    "BNGE_AERIAL": (KEYED, "cdn: the aerial packs on or off (photo source)"),
    "BNGE_AERIAL_BASE": (KEYED, "imagery: the aerial packs' base (which photos)"),
    "BNGE_AERIAL_REQUEST_URL": (KEYED, "aerialpacks: where packs are requested (set by cdn.py); keyed as in 1.11.0"),
    "BNGE_BDTOPO_WAIT": (KEYED, _KEPT),
    "BNGE_BNWT_URL": (KEYED, "bnwt: the prebaked input tiles' source"),
    "BNGE_COARSE_EOX": (KEYED, "earthd: the first photo ramp's sources (photos)"),
    "BNGE_DECISIONS": (KEYED, _KEPT + ": shared plan archives used or not"),
    "BNGE_DECISIONS_PUBKEY": (KEYED, _KEPT + ": which builder keys' archives are accepted"),
    "BNGE_DECISIONS_REQUEST": (KEYED, _KEPT),
    "BNGE_DECISIONS_REQUEST_URL": (KEYED, _KEPT),
    "BNGE_DECISIONS_URL": (KEYED, _KEPT + ": which archives are read"),
    "BNGE_DEM_ARCHIVES": (KEYED, "mtarchive: elevation archive access"),
    "BNGE_DEM_CDN": (KEYED, "dem: the elevation source"),
    "BNGE_DEM_SINGLE_FLIGHT": (KEYED, _KEPT),
    "BNGE_ENU_AHEAD": (KEYED, _KEPT),
    "BNGE_FAR_ADAPT": (KEYED, "farfield: far mesh simplification tolerance"),
    "BNGE_FAR_ELASTIC": (KEYED, "earthd: far pools grow while used; keyed as in 1.11.0"),
    "BNGE_FAR_LAZY": (KEYED, "imagery: far photos made lazily; keyed as in 1.11.0"),
    "BNGE_FAR_PVS": (KEYED, "farpvs: hidden far tiles' textures"),
    "BNGE_FAR_PVS_PX": (KEYED, "farpvs: a hidden tile's texture size"),
    "BNGE_FAR_PX_MAX": (KEYED, "farpvs: the largest far texture"),
    "BNGE_FAR_PX_UP": (KEYED, "farpvs: far textures sized up"),
    "BNGE_FAR_RESTORE": (KEYED, "farrestore: far tiles restored; keyed as in 1.11.0"),
    "BNGE_FAR_SLOPE_FLOOR": (KEYED, "farpvs: slope sizing"),
    "BNGE_FAR_SLOPE_OVERSAMPLE": (KEYED, "farpvs: slope sizing"),
    "BNGE_FAR_SLOPE_PX": (KEYED, "farpvs: slope sizing on or off"),
    "BNGE_FAR_SLOPE_Q": (KEYED, "farpvs: slope sizing"),
    "BNGE_FAR_SLOPE_RELIEF": (KEYED, "farpvs: slope sizing"),
    "BNGE_FAR_SLOPE_SAFETY": (KEYED, "farpvs: slope sizing"),
    "BNGE_FIRST_RAMP": (KEYED, "earthd: the first photo ramp on or off"),
    "BNGE_FIRST_RAMP_PX": (KEYED, "earthd: the first ramp's texture size"),
    "BNGE_GAME_ARGS": (KEYED, "launcher: the game's arguments; keyed as in 1.11.0 (reaches the server env if set)"),
    "BNGE_GAME_FIRST": (KEYED, "launcher: start order; keyed as in 1.11.0 (reaches the server env if set)"),
    "BNGE_GAME_WRAPPER": (KEYED, "launcher: the game's wrapper; keyed as in 1.11.0 (reaches the server env if set)"),
    "BNGE_GATE_LOG": (KEYED, _KEPT),
    "BNGE_GPU": (KEYED, "gpu.rs: GPU kernels on or off (CPU/GPU bit identity not shown here)"),
    "BNGE_GPU_DECK": (KEYED, "gpu.rs: the Deck's GPU policy (GPU or CPU kernels)"),
    "BNGE_GPU_DRIVING": (KEYED, "gpu.rs: GPU while driving on the Deck (GPU or CPU kernels)"),
    "BNGE_GPU_LOG": (KEYED, "fast: GPU log lines; keyed as in 1.11.0"),
    "BNGE_GPU_OWNER": (ROUTE, "the server's process id (fast.gpu_owner): which process may use the graphics card, never "
                              "what a block holds"),
    "BNGE_GPU_PARK_S": (KEYED, "gpu.rs: when the GPU is parked (GPU or CPU kernels)"),
    "BNGE_GRADED_SHARE": (KEYED, _KEPT),
    "BNGE_GRAVITY_NMAX": (KEYED, "gravity: the EGM2008 degree (heights)"),
    "BNGE_GROUND_SQUARE": (KEYED, "heightmap: the ground square's size (block geometry)"),
    "BNGE_GUTTER_FETCH": (KEYED, "imagery: photo gutters fetched (photo pixels)"),
    "BNGE_HANDOVER_DUMP": (KEYED, "blockworker: a probe's dump; keyed as in 1.11.0"),
    "BNGE_HK_BUILDINGS_WAIT": (KEYED, _KEPT),
    "BNGE_HK_LAMPS_WAIT": (KEYED, _KEPT),
    "BNGE_HOST": (KEYED, "protocol: the native host on or off; keyed as in 1.11.0"),
    "BNGE_HOST_MERGE": (KEYED, _KEPT),
    "BNGE_HOST_RECORD": (KEYED, "protocol: a session recording; keyed as in 1.11.0"),
    "BNGE_HOST_RECORD_OUT": (KEYED, "protocol: ... with the answers; keyed as in 1.11.0"),
    "BNGE_JOIN_WITNESS": (KEYED, "joinwit (tq557, the decisions builder only, set by no start): the join witness on, the roads decode cache off; witness runs get their own block keys"),
    "BNGE_L0_BLEND_POW": (KEYED, "l0roads: the provisional block's road blend"),
    "BNGE_L0_BLUR_M": (KEYED, "l0roads: the provisional block's road blur"),
    "BNGE_L0_GROUND": (KEYED, "l0roads: the provisional block's stand-in photo"),
    "BNGE_L0_REFRESH": (KEYED, "earthd: provisional blocks refreshed; keyed as in 1.11.0"),
    "BNGE_L0_ROADS": (KEYED, "l0roads: the provisional block's roads"),
    "BNGE_LATE": (KEYED, _KEPT + ": the late pool there or not (what gets kept)"),
    "BNGE_LATE_GROUND": (KEYED, _KEPT + ": late ground published into the session (lateground.ON)"),
    "BNGE_LEAFTYPE": (KEYED, "winterpacks: the leaf-type pack version (output)"),
    "BNGE_LIDARZ": (KEYED, _KEPT + ": CDN lidar answers or local point clouds"),
    "BNGE_LIDARZ_URL": (KEYED, _KEPT + ": which published lidar answers"),
    "BNGE_LIDARZ_WAIT": (KEYED, _KEPT),
    "BNGE_LIDAR_PREFETCH": (KEYED, _KEPT),
    "BNGE_LIDAR_PREFETCH_CELLS": (KEYED, _KEPT),
    "BNGE_LIDAR_PREFETCH_WAIT": (KEYED, _KEPT),
    "BNGE_LOD": (KEYED, "farselect.rs: far LOD selection"),
    "BNGE_LOOP_RAISE": (KEYED, _KEPT),
    "BNGE_MAP_SOURCE": (KEYED, "mapdata: the map data's source"),
    "BNGE_MIRROR_AUTO_PRUNE": (KEYED, "mapdata (tq1660): the mirror's background pruner started or not (tools/run_tests.py sets 0); keyed as any unclassified name is, not shown route-only"),
    "BNGE_MEMWATCH_LOG_S": (KEYED, _KEPT),
    "BNGE_MT_BINDINGS": (KEYED, "mtarchive: where the archive list is read; keyed as in 1.11.0"),
    "BNGE_NATIVE_THREADS": (KEYED, _KEPT + " (earthd sets it from the core split)"),
    "BNGE_NBISKEW": (KEYED, "nbiskew: the pack version (output)"),
    "BNGE_NBISKEW_DIR": (KEYED, "nbiskew: a local build (output)"),
    "BNGE_NEAR_FINE": (KEYED, "farfield: near mesh fineness"),
    "BNGE_NET_SHARED": (KEYED, _KEPT + " (earthd sets it per run)"),
    "BNGE_NPYGUARD_FORCE": (KEYED, "npyguard: forced AVX-512 path (tests); keyed as in 1.11.0"),
    "BNGE_ONEWAY_JOINS": (KEYED, "oneway_joins: on or off (road plans)"),
    "BNGE_OSM_FUEL": (KEYED, "mapdata: OSM fuel stations (map content)"),
    "BNGE_OVERTURE_DEDUP_ALWAYS": (KEYED, "overture: dedup policy; keyed as in 1.11.0"),
    "BNGE_OVERTURE_RELEASE": (KEYED, "overture: the map data release (launcher sets it)"),
    "BNGE_PADS_REFRESH": (KEYED, "earthd: pads refreshed while in use; keyed as in 1.11.0"),
    "BNGE_PAGES_SESSION": (ROUTE, "the run's folder of its weekly builds' names (pagesdata.start_session): the builds "
                                  "are in the keys themselves (MapData.versions, else blockcache._own_run)"),
    "BNGE_PAINT_STATS": (KEYED, _KEPT),
    "BNGE_PAINT_WORKER": (KEYED, "earthd: which process paints; keyed as in 1.11.0"),
    "BNGE_PLANCACHE": (KEYED, _KEPT + ": also bypasses persisted and baked plans"),
    "BNGE_PMT_BASE": (KEYED, "pmtiles: the Overture tiles' source"),
    "BNGE_POWERPLANTS": (KEYED, "powerplants: the pack version (output)"),
    "BNGE_POWERPLANTS_DIR": (KEYED, "powerplants: a local build (output)"),
    "BNGE_PREFETCH_PAST_REGIONAL": (KEYED, "imagery: prefetch past regional photos; keyed as in 1.11.0"),
    "BNGE_PROVISIONAL": (KEYED, "earthd: provisional first blocks on or off"),
    "BNGE_RAIL_JOIN_MEMO": (KEYED, "railprofile: a memo; keyed as in 1.11.0"),
    "BNGE_REACH": (KEYED, _KEPT),
    "BNGE_REVISIT_SITES": (KEYED, _KEPT),
    "BNGE_ROADS_IN_GROUND": (KEYED, "roads: roads in the ground (block geometry)"),
    "BNGE_ROADZ_TLM_URL": (KEYED, "roadz: the cut TLM cells' source (road heights)"),
    "BNGE_S2_FINE": (KEYED, "cdn: fine Sentinel-2 photos (photo source)"),
    "BNGE_S2_MAX_LAT": (KEYED, "imagery: Sentinel-2 latitude limits (photo source)"),
    "BNGE_S2_MAX_ZOOM": (KEYED, "cdn: Sentinel-2 max zoom (photo source)"),
    "BNGE_SERVER_ENV": (KEYED, "launcher: hand-set server environment; keyed as its items (whitespace-split, the job trace's dropped, one space)"),
    "BNGE_SERVER_LIST_URL": (KEYED, "earthd: the server list's URL; keyed as in 1.11.0"),
    "BNGE_SHARP_PROBE_ALL": (KEYED, "imagery: sharp photo probes everywhere (photo source)"),
    "BNGE_SNOWPACK": (KEYED, "snowpack: the snow override (output)"),
    "BNGE_TERRAINTEX": (KEYED, "terraintex: terrain textures on or off (output)"),
    "BNGE_TERRAIN_PREFILL": (KEYED, "terrainprefill: on or off; keyed as in 1.11.0"),
    "BNGE_TEST_ECCODES_API": (KEYED, "eccodes.rs tests only; keyed as in 1.11.0"),
    "BNGE_TEST_ECCODES_LIB": (KEYED, "eccodes.rs tests only; keyed as in 1.11.0"),
    "BNGE_TEST_ECCODES_SHA256": (KEYED, "eccodes.rs tests only; keyed as in 1.11.0"),
    "BNGE_TEST_GFS_CYCLE": (KEYED, "gfs tests only; keyed as in 1.11.0"),
    "BNGE_TEST_GFS_DIR": (KEYED, "gfs tests only; keyed as in 1.11.0"),
    "BNGE_TEST_GFS_LEAD": (KEYED, "gfs tests only; keyed as in 1.11.0"),
    "BNGE_TEST_GFS_SEQ_DIR": (KEYED, "gfs tests only; keyed as in 1.11.0"),
    "BNGE_USER_DIR": (KEYED, "the game's user folder (installed content read from it); keyed as in 1.11.0"),
    "BNGE_WATERSHARE": (KEYED, "winterpacks: the water-share pack version (output)"),
    "BNGE_WINTERPACKS_DIR": (KEYED, "winterpacks: a local build (output)"),
}
# In _ENV_IGNORED (1.11.0's set: removing one would move every key of a user who sets it) but read by nothing scanned.
IGNORED_UNREAD = {
    "BNGE_PEERS": "retired (no reader left)",
    "BNGE_SHARE_PORT": "retired (no reader left)",
    "BNGE_MCP_URL": "read by tools/mcp.py only (a dev tool, not the server)",
}
# (BNGE_XPROC_LOCAL and BNGE_XPROC_ROOT are the exception to "set by no start": earthd sets them for its own workers,
# from BNGE_LOCKS_LOCAL; where lock files go, never what is made.)
# Route-only on this branch, keyed in 1.11.0 (a user who set one by hand gets new keys once). The server start sets
# only these: BNGE_XPROC_LOCAL and BNGE_XPROC_ROOT for its own workers (above), BNGE_DEM_LEDGER_KEY in a tokened
# session, and BNGE_PAGES_SESSION and BNGE_GPU_OWNER, whose values are new at every start (keyed, no start found a
# block of an earlier one); none of the others.
NEW_ROUTE = frozenset({"BNGE_CIP_BATCH", "BNGE_CIP_PACKS", "BNGE_CIP_DIRECT", "BNGE_CIP_OUTPUT",
                       "BNGE_CIP_REUSE", "BNGE_CIP_GROUND", "BNGE_CIP_DEFER_PHOTO", "BNGE_CIP_PLANS", "BNGE_CIP_DRIVE",
                       "BNGE_CIP_ADAPTIVE", "BNGE_CIP_ELEVATION",
                       "BNGE_LIVE_LATE", "BNGE_LATE_PROCS", "BNGE_ROAD_SLOTS", "BNGE_BRIDGE_LANE", "BNGE_JOBTRACE",
                       "BNGE_JOBTRACE_RUN", "BNGE_SHORT_CLIMB", "BNGE_MAPDATA_MB", "BNGE_DEM_LEDGER_KEY",
                       "BNGE_LOCKS_LOCAL", "BNGE_XPROC_LOCAL", "BNGE_XPROC_ROOT", "BNGE_XPROC_WAITS",
                       "BNGE_DEC_STATS", "BNGE_CACHE_WALK_BACKGROUND", "BNGE_PAGES_SESSION", "BNGE_GPU_OWNER",
                       "BNGE_RANGE_MAP", "BNGE_SHADER_STAMP", "BNGE_SOURCE_ID", "BNGE_SHAREDMEM",
                       "BNGE_FULL_SPEED"})
# 1.11.0's _ENV_IGNORED (v1.11.0-beta, a335e9730), frozen: the rest of the set must stay exactly this.
A335_IGNORED = frozenset({
    "BNGE_AHEAD_BATCH", "BNGE_BAKE_FETCH", "BNGE_BLOCKCACHE", "BNGE_BLOCKCACHE_MB", "BNGE_BLOCK_NOTE_LOG", "BNGE_BUDGET",
    "BNGE_CACHE_DIR", "BNGE_CACHE_WALK_DELAY_S", "BNGE_CATCHUP_LEND", "BNGE_CATCHUP_LEND_NORMAL", "BNGE_CDAE_PLAIN",
    "BNGE_CDN_BASE", "BNGE_CDN_SWITCH", "BNGE_CGROUP_MEM", "BNGE_DEM_MEM_TILES", "BNGE_DEM_MIRROR_MB",
    "BNGE_DEM_MIRROR_ZSTD", "BNGE_DEM_STATS", "BNGE_DUCKDB_THREADS", "BNGE_EMERGENCY_TRIM", "BNGE_FACTS_LOG",
    "BNGE_FARTRACE", "BNGE_FAST_BASE_V", "BNGE_FIN_WORKER", "BNGE_FULL_PIN_GAME", "BNGE_HELPER_RADIUS_M",
    "BNGE_HUNG_DUMP_S", "BNGE_IDLE_SHED_S", "BNGE_IGN_RATE", "BNGE_IMG_HOST_POOLS", "BNGE_LEAN", "BNGE_LEAN_POOLS",
    "BNGE_LEAN_PROCS", "BNGE_LIDAR_CLAIMS", "BNGE_LIDAR_THREADS", "BNGE_LOW_FREE_GB", "BNGE_MAX_RAM_GB", "BNGE_MCP_URL",
    "BNGE_MEMATTR_S", "BNGE_MEMTABLE", "BNGE_MEMWATCH", "BNGE_MEMWATCH_S", "BNGE_MT_START_BINDINGS",
    "BNGE_MT_START_LIST", "BNGE_NETLOG", "BNGE_NETLOG_STACK", "BNGE_NETSTATE", "BNGE_NET_LATENCY_MS", "BNGE_NET_MBPS",
    "BNGE_NO_BASE_PACK", "BNGE_PEERS", "BNGE_PHOTO_PNG", "BNGE_PHOTO_PROCESS", "BNGE_PLAN_RUN",
    "BNGE_POOL_EXTRA_IDLE_S", "BNGE_PRECACHE_LIDAR_WAIT", "BNGE_PREFETCH_SPARE", "BNGE_PROVISIONAL_FOLLOW_S",
    "BNGE_PROV_HERE", "BNGE_RANGE_PAR_BLOCKS", "BNGE_REPORT_URL", "BNGE_ROADSURF_T0", "BNGE_ROADZ_SESSION",
    "BNGE_ROAD_TILE_TIMEOUT", "BNGE_ROTATE_MB", "BNGE_SAMPLE", "BNGE_SERVER_CORES", "BNGE_SERVER_CORE_CLASS",
    "BNGE_SERVER_LOG", "BNGE_SHARE_BPS", "BNGE_SHARE_PORT", "BNGE_SHARE_PREFETCH_M", "BNGE_SHARE_WAIT_S",
    "BNGE_SHED_MB", "BNGE_SIM_BUMP", "BNGE_SMALL_COMPACT", "BNGE_STACK_DUMP_S", "BNGE_STALE_ANY_SWITCHES",
    "BNGE_SWITCH_MS", "BNGE_TASKS_PER_CHILD", "BNGE_TELEPORT_FULL", "BNGE_TOTAL_GB", "BNGE_TRACEMALLOC", "BNGE_TREE",
    "BNGE_TREE_MB", "BNGE_VIEW_PENALTY", "BNGE_WARM_READ", "BNGE_WIN_TRIM",
})
ROUTE_VALUES = ("", "0", "1", "on", "off")
SERVER_NAME = re.compile(r"\bBNGE_[A-Z0-9_]*[A-Z0-9]\b")


def server_reads():
    """{BNGE_* name: [files]} named in the server's own code (server/**/*.py but its tests, with blockcache's
    _ENV_IGNORED literal left out: a name only listed there is no read), the native module's sources and launcher.py."""
    root = HERE.parent
    files = [p for p in HERE.rglob("*.py") if "tests" not in p.relative_to(HERE).parts]
    files += sorted((root / "native" / "earthfast" / "src").rglob("*.rs")) + [root / "launcher.py"]
    out = {}
    for p in sorted(files):
        text = p.read_text(encoding="utf-8")
        if p == HERE / "blockcache.py":
            i = text.index("_ENV_IGNORED = frozenset({")
            text = text[:i] + text[text.index("})", i):]
        for name in set(SERVER_NAME.findall(text)):
            out.setdefault(name, []).append(str(p.relative_to(root)))
    return out


class BlockEnvKeyTest(unittest.TestCase):
    """blockcache.env_key(): the terrain blocks' and chunks' base key, and through _latest_path the place notes'
    filenames (Codex r294b-livelate P1 / P2)."""

    @staticmethod
    def _clean():
        return {k: v for k, v in os.environ.items() if not k.startswith("BNGE_")}

    def test_every_read_is_classified(self):
        got = server_reads()
        self.assertIn("BNGE_ROADS_IN_GROUND", got, "the scan sees the server")
        self.assertIn("BNGE_NATIVE_THREADS", got, "... and the native module")
        self.assertIn("BNGE_GAME_ARGS", got, "... and the launcher")
        self.assertEqual({k: v for k, v in got.items() if k not in ENV_INVENTORY}, {},
                         "a new BNGE_* read: add it to ENV_INVENTORY, keyed unless shown to change no kept byte")
        self.assertEqual(sorted(n for n in ENV_INVENTORY if n not in got), [],
                         "a classified name is no longer read: drop it (or IGNORED_UNREAD if it stays ignored)")
        self.assertEqual(sorted(n for n in IGNORED_UNREAD if n in got), [],
                         "an IGNORED_UNREAD name is read again: classify it in ENV_INVENTORY")
        for name, (kind, reason) in ENV_INVENTORY.items():
            self.assertIn(kind, (KEYED, ROUTE), name)
            self.assertTrue(reason.strip() and "\n" not in reason, name)

    def test_ignored_set_is_the_inventory(self):
        import blockcache
        route = {n for n, (kind, _) in ENV_INVENTORY.items() if kind == ROUTE}
        self.assertEqual(sorted(route - blockcache._ENV_IGNORED), [], "route-only but keyed")
        keyed_ignored = sorted(n for n, (kind, _) in ENV_INVENTORY.items()
                               if kind == KEYED and n in blockcache._ENV_IGNORED)
        self.assertEqual(keyed_ignored, [], "keyed but in _ENV_IGNORED")
        self.assertEqual(blockcache._ENV_IGNORED, frozenset(route) | frozenset(IGNORED_UNREAD))
        self.assertEqual(blockcache._ENV_IGNORED - NEW_ROUTE, A335_IGNORED, "the rest must stay 1.11.0's")
        self.assertEqual(len(A335_IGNORED), 88)
        self.assertTrue(NEW_ROUTE <= route)

    def test_keyed_names_move_the_key(self):
        """Each keyed name set, to '' too, gives its own env_key (from an environment with no BNGE_* at all)."""
        import blockcache
        import spainhouses
        with mock.patch.dict(os.environ, self._clean(), clear=True), mock.patch.object(spainhouses, "ON", True):
            # (BNGE_ES_BORDERS: keyed with the look on only, test_spains_borders_key_only_with_the_look_on)
            base = blockcache.env_key()
            self.assertEqual(base, ())
            for name, (kind, _) in sorted(ENV_INVENTORY.items()):
                if kind != KEYED:
                    continue
                seen = {base}
                for v in ("1", "0", ""):
                    with self.subTest(name=name, value=v), mock.patch.dict(os.environ, {name: v}):
                        k = blockcache.env_key()
                        if name == "BNGE_SERVER_ENV" and v == "":
                            # (the launcher applies "" as unset, childenv.overlay(os.environ.get(.., "")), and the
                            # trace flag alone must key as unset: "" keys as unset, Codex r384 P1 #1 round 2)
                            self.assertEqual(k, base)
                            continue
                        self.assertNotIn(k, seen)
                        seen.add(k)

    def test_spains_borders_key_only_with_the_look_on(self):
        """BNGE_ES_BORDERS left by another run, or set by hand, with BNE_ES_HOUSES off: the key as without it."""
        import blockcache
        import spainhouses
        with mock.patch.dict(os.environ, self._clean(), clear=True):
            base = blockcache.env_key()
            with mock.patch.dict(os.environ, {"BNGE_ES_BORDERS": "x"}):
                with mock.patch.object(spainhouses, "ON", False):
                    self.assertEqual(blockcache.env_key(), base)
                with mock.patch.object(spainhouses, "ON", True):
                    self.assertNotEqual(blockcache.env_key(), base)

    def test_route_only_names_leave_the_key(self):
        """Each route-only (and ignored-unread) name, for every value, alone and all at once, keys as unset; set beside
        a keyed name, the key is the keyed name's alone."""
        import blockcache
        names = sorted(blockcache._ENV_IGNORED)
        with mock.patch.dict(os.environ, self._clean(), clear=True):
            base = blockcache.env_key()
            for name in names:
                for v in ROUTE_VALUES:
                    with self.subTest(name=name, value=v), mock.patch.dict(os.environ, {name: v}):
                        self.assertEqual(blockcache.env_key(), base)
            for v in ROUTE_VALUES:
                with mock.patch.dict(os.environ, {n: v for n in names}):
                    self.assertEqual(blockcache.env_key(), base, v)
            with mock.patch.dict(os.environ, {"BNGE_LIDARZ": "off"}):
                lz = blockcache.env_key()
            with mock.patch.dict(os.environ, {"BNGE_LIDARZ": "off", **{n: "1" for n in NEW_ROUTE}}):
                self.assertEqual(blockcache.env_key(), lz)


class MapdataMbKeyTest(unittest.TestCase):
    def test_mapdata_mb_leaves_the_key(self):
        """tq473 commit 2: BNGE_MAPDATA_MB (an A/B memory knob, like BNGE_DEM_MEM_TILES) is not in the block key."""
        import blockcache
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("BNGE_", "BNE_"))}
        with mock.patch.dict(os.environ, clean, clear=True):
            base = blockcache.env_key()
            for v in ("160", "384", "", "0"):
                with mock.patch.dict(os.environ, {"BNGE_MAPDATA_MB": v}):
                    self.assertEqual(blockcache.env_key(), base, v)
                    self.assertEqual(blockcache.env_key(), blockcache.env_key())
            with mock.patch.dict(os.environ, {"BNGE_LIDARZ": "off"}):
                lz = blockcache.env_key()
            with mock.patch.dict(os.environ, {"BNGE_LIDARZ": "off", "BNGE_MAPDATA_MB": "384"}):
                self.assertEqual(blockcache.env_key(), lz)


class MapdataMbServerEnvTest(unittest.TestCase):
    def test_inside_server_env_keys_as_unset(self):
        """tq473 fix 1 (Codex P1): BNGE_MAPDATA_MB through the launcher's BNGE_SERVER_ENV keys as unset too; another
        item there still keys."""
        import blockcache
        base = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_")}
        with mock.patch.dict(os.environ, base, clear=True):
            unset = blockcache.env_key()
            for text in ("BNGE_MAPDATA_MB=384", "  bnge_mapdata_mb=384 ", "BNGE_MAPDATA_MB=1 BNGE_SHORT_CLIMB=1"):
                with self.subTest(text=text), mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": text}):
                    self.assertEqual(blockcache.env_key(), unset)
            with mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": "MALLOC_CONF=prof:true"}):
                other = blockcache.env_key()
            self.assertNotEqual(other, unset)
            with mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": "BNGE_MAPDATA_MB=384 MALLOC_CONF=prof:true"}):
                self.assertEqual(blockcache.env_key(), other)


class CipSwitchesServerEnvTest(unittest.TestCase):
    def test_inside_server_env_key_as_unset(self):
        """PR #2544: the CIP local store's switches through BNGE_SERVER_ENV key as unset, as when set directly."""
        import blockcache
        names = sorted(n for n in blockcache._ENV_IGNORED if n.startswith("BNGE_CIP_"))
        self.assertEqual(len(names), 11)
        base = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_")}
        with mock.patch.dict(os.environ, base, clear=True):
            unset = blockcache.env_key()
            for text in [n + "=1" for n in names] + [" ".join(n + "=1" for n in names)]:
                with self.subTest(text=text), mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": text}):
                    self.assertEqual(blockcache.env_key(), unset)
            with mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": "BNGE_CIP_PLANS=1 MALLOC_CONF=prof:true"}):
                self.assertNotEqual(blockcache.env_key(), unset)


class JobTraceKeyTest(unittest.TestCase):
    """BNGE_JOBTRACE (tq384 stage 0's opt-in trace) keys as unset: set directly, and set through the launcher's
    BNGE_SERVER_ENV (keyed as its items otherwise: Codex r366 P1 #2), whose other items still key. Only env_key is
    called: the trace itself is not started (jobtrace._start reads the flag at import; this process's import was
    without it)."""

    def test_trace_flag_keys_as_unset(self):
        import blockcache
        base = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_")}
        with mock.patch.dict(os.environ, base, clear=True):
            unset = blockcache.env_key()
            for env in ({"BNGE_JOBTRACE": "/x/trace"}, {"BNGE_JOBTRACE": "/x/trace", "BNGE_JOBTRACE_RUN": "1-2"},
                        {"BNGE_SERVER_ENV": "BNGE_JOBTRACE=/x/trace"},
                        {"BNGE_SERVER_ENV": "BNGE_JOBTRACE=/x/trace BNGE_JOBTRACE_RUN=1-2"},
                        {"BNGE_SERVER_ENV": "  bnge_jobtrace=/x  "}):
                with self.subTest(env=env), mock.patch.dict(os.environ, env):
                    self.assertEqual(blockcache.env_key(), unset)
            with mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": "MALLOC_CONF=prof:true"}):
                other = blockcache.env_key()
            self.assertNotEqual(other, unset, "another item of BNGE_SERVER_ENV still keys")
            for text in ("BNGE_JOBTRACE=/x/trace MALLOC_CONF=prof:true", "MALLOC_CONF=prof:true BNGE_JOBTRACE=/y"):
                with self.subTest(text=text), mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": text}):
                    self.assertEqual(blockcache.env_key(), other)
            for text in ("", "   ", "BNGE_JOBTRACE=/x", " \t"):
                with self.subTest(text=text), mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": text}):
                    self.assertEqual(blockcache.env_key(), unset, "an empty BNGE_SERVER_ENV keys as unset")

    def test_other_text_keys_verbatim_with_the_trace_added(self):
        """Codex r384 P1 #1 (and round 2): the items around a trace item key exactly as without it, wherever it goes
        and whatever whitespace is around it (childenv.overlay splits on whitespace: the same items, the same env)."""
        import blockcache
        base = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_")}
        with mock.patch.dict(os.environ, base, clear=True):
            for plain, traced in (("A=1  B=2", "A=1  B=2 BNGE_JOBTRACE=/tmp/trace"),     # (the reviewer's case)
                                  ("A=1  B=2", "BNGE_JOBTRACE=/tmp/trace A=1  B=2"),
                                  ("A=1 B=2", "A=1 BNGE_JOBTRACE=/x B=2"),
                                  ("A=1  B=2", "A=1 BNGE_JOBTRACE=/x  B=2"),
                                  ("  A=1 ", "  A=1   BNGE_JOBTRACE=/x BNGE_JOBTRACE_RUN=1-2 "),
                                  ("A=1  B=2", "A=1  B=2  BNGE_JOBTRACE=/x  BNGE_JOBTRACE_RUN=1-2"),
                                  ("A=1  B=2", "A=1  BNGE_JOBTRACE=/tmp/trace B=2"),       # (round 2's case)
                                  ("A=1\tB=2", "A=1\nBNGE_JOBTRACE=/x\tB=2"),
                                  ("", "BNGE_JOBTRACE=/x"), ("", "  BNGE_JOBTRACE=/x  ")):
                with self.subTest(traced=traced):
                    with mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": plain}):
                        want = blockcache.env_key()
                    with mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": traced}):
                        self.assertEqual(blockcache.env_key(), want)

    def test_report_names_only_that_it_is_set(self):
        import reportsend
        with mock.patch.dict(os.environ, {"BNGE_JOBTRACE": "/home/someone/trace", "BNGE_JOBTRACE_RUN": "1-2",
                                          "BNGE_SERVER_ENV": "BNGE_JOBTRACE=/home/someone/trace A=1"}):
            got = reportsend.env_overrides()
        self.assertEqual(got["BNGE_JOBTRACE"], "<set>")
        self.assertEqual(got["BNGE_JOBTRACE_RUN"], "<set>")
        self.assertEqual(got["BNGE_SERVER_ENV"], "A=1")
        self.assertNotIn("someone", repr(got))


def _md():
    """A MapData's attributes versions() reads, nothing loaded."""
    return types.SimpleNamespace(release="2026-test", osm_tags_build=lambda network=True: "layercake")   # (versions() asks it)


class BridgeLaneKeyTest(unittest.TestCase):
    """BNGE_BRIDGE_LANE (deckspans.LANE_ON: which road tile starts first) enters no terrain block or chunk key: unset,
    0, 1 and '' give one blockcache.env_key(); another BNGE_ setting still moves it (Codex r304 P1)."""

    def test_route_only_switch_keys_as_unset(self):
        import blockcache
        base = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_")}
        with mock.patch.dict(os.environ, base, clear=True):
            unset = blockcache.env_key()
        for value in ("0", "1", "", "off"):
            with mock.patch.dict(os.environ, dict(base, BNGE_BRIDGE_LANE=value), clear=True):
                self.assertEqual(blockcache.env_key(), unset, value)
        with mock.patch.dict(os.environ, dict(base, BNGE_BRIDGE_LANE="0", BNGE_SOME_OUTPUT_SETTING="1"), clear=True):
            self.assertNotEqual(blockcache.env_key(), unset, "another BNGE_ setting still keyed")


class DemLedgerKeyTest(unittest.TestCase):
    """tq334's ledger variable (demledger.ENV, "port:secret", new each start) enters no terrain block or chunk key and no
    place note's name: set or unset, one blockcache.env_key(), so a tokened start's notes are not a new set per start
    and the secret is never in a key (design check P2-1)."""

    def test_ledger_env_keys_as_unset(self):
        import blockcache
        import demledger
        base = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_")}
        with mock.patch.dict(os.environ, base, clear=True):
            unset = blockcache.env_key()
        for value in ("40000:" + "ab" * 32, "1:" + "00" * 32, ""):
            with mock.patch.dict(os.environ, dict(base, **{demledger.ENV: value}), clear=True):
                self.assertEqual(blockcache.env_key(), unset, value)
                self.assertNotIn(demledger.ENV, repr(blockcache.env_key()))
        self.assertIn(demledger.ENV, blockcache._ENV_IGNORED)


class DecNamespaceEnvKeyTest(unittest.TestCase):
    """tq557 D3-5: earthd exports BNGE_DEC_NS in every run since D3-1; "off" (archive off, a cache that never had it
    on: every default player) keys as unset, so their block keys and place notes are db446ba51's byte for byte;
    "dec:N" (archive on) and "decseen:N" (archive off on a cache that had it on) move them, as the revisit keys move;
    epoch 2 (tq557 iso-C) keys apart from epoch 1's (fc0e80793's "dec:1" / "decseen:1")."""

    # blockcache.env_key() of db446ba51 (D1 fix, before D3), run in a scratch copy for each environment below
    GOLDEN_446 = (
        ({}, ()),
        ({"BNGE_DECISIONS": "off"}, (("BNGE_DECISIONS", "off"),)),
        ({"BNGE_DECISIONS": "off", "BNGE_ROADS_IN_GROUND": "1", "BNGE_SERVER_ENV": "BNGE_X=1"},
         (("BNGE_DECISIONS", "off"), ("BNGE_ROADS_IN_GROUND", "1"), ("BNGE_SERVER_ENV", "BNGE_X=1"))),
    )

    def _clean(self):
        return {k: v for k, v in os.environ.items() if not k.startswith("BNGE_")}

    def test_archive_off_keys_are_db446ba51s(self):
        import blockcache
        for env, want in self.GOLDEN_446:
            for ns in ("off", " off ", None):
                extra = {} if ns is None else {revisit.NS_ENV: ns}
                with self.subTest(env=env, ns=ns), mock.patch.dict(os.environ, dict(self._clean(), **env, **extra),
                                                                   clear=True):
                    self.assertEqual(blockcache.env_key(), want)
                    self.assertEqual(revisit._ns_parse(ns or "off"), (), "\"off\" is the plain namespace")

    def test_earthds_export_keys_as_unset_when_off(self):
        """earthd's own export (namespace_value of the namespace it decides) on a cache without decisions/."""
        import blockcache
        import tempfile
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, dict(self._clean(), BNGE_DECISIONS="off"), clear=True):
            unset = blockcache.env_key()
            revisit._NS_MEMO.clear()
            try:
                os.environ[revisit.NS_ENV] = revisit.namespace_value(revisit.namespace(d))
            finally:
                revisit._NS_MEMO.clear()
            self.assertEqual(os.environ[revisit.NS_ENV], "off")
            self.assertEqual(blockcache.env_key(), unset)

    def test_archive_on_and_seen_keep_keys_of_their_own(self):
        import blockcache
        with mock.patch.dict(os.environ, dict(self._clean(), BNGE_DECISIONS="off"), clear=True):
            seen = {blockcache.env_key()}
            self.assertEqual(revisit.DEC_EPOCH, 2, "tq557 iso-C")
            for ns in (("dec", 1), ("decseen", 1), ("dec", revisit.DEC_EPOCH), ("decseen", revisit.DEC_EPOCH),
                       ("dec", revisit.DEC_EPOCH + 1)):
                v = revisit.namespace_value(ns)
                with self.subTest(ns=v), mock.patch.dict(os.environ, {revisit.NS_ENV: v}):
                    k = blockcache.env_key()
                    self.assertIn((revisit.NS_ENV, v), k)
                    self.assertNotIn(k, seen)
                    seen.add(k)
        self.assertNotIn(revisit.NS_ENV, blockcache._ENV_IGNORED, "keyed, but \"off\" as unset")
        self.assertEqual(blockcache._ENV_UNSET_AT, {revisit.NS_ENV: revisit.namespace_value(())})


class ElevationKeyTest(unittest.TestCase):
    def test_mapterhorn_release_in_plan_and_cip_inputs(self):
        import cip
        import roadz
        default = [dem.ELEVATION_ID, dem.DECODED_VERSION, roadz.VERSION]
        pc = plancache.PlanCache.__new__(plancache.PlanCache)
        def plan_key(versions):
            pc.persist = ("/nonexistent", (plancache.FRAMES, "w1s0", versions))
            return pc._revisit_key((14, 1, 2))

        import lidarz
        import mapcells
        plan_keys, cip_ids, lidar_keys, lidar_paths = set(), set(), set(), set()
        reader = roadz.RoadZ.__new__(roadz.RoadZ)
        reader.dir = "/nonexistent"
        for pin in (None, "0.0.13", "0.0.14"):
            with self.subTest(pin=pin), mock.patch.object(dem.mtrelease, "MT_CDN_RELEASE", pin):
                versions, inputs = mapdata.MapData.versions(_md()), cip.code_inputs("test")
                source = [f"mt:{pin or dem.MT_RELEASE}", dem.source_cache_id()]
                self.assertEqual(versions["dem"], default + source)
                self.assertEqual(inputs["dem"], [dem.ELEVATION_ID] + source)
                plan_keys.add(plan_key(versions))
                cip_ids.add(cip.build_id(inputs))
                lidar_keys.add(lidarz.lkey())
                lidar_paths.add(reader._path("lidar", mapcells.CellKey(14, 1, 2)))
        self.assertEqual(len(plan_keys), 3)
        self.assertEqual(len(cip_ids), 3)
        self.assertEqual(len(lidar_keys), 3)
        self.assertEqual(len(lidar_paths), 3)

        with mock.patch.object(dem, "SOURCE_ID", "base:fixture"):
            versions = mapdata.MapData.versions(_md())
            self.assertEqual(versions["dem"][3], "base:fixture")
            self.assertNotIn(plan_key(versions), plan_keys)

    def test_versions_carry_the_elevation(self):
        v = mapdata.MapData.versions(_md())
        self.assertEqual(v["dem"], mapdata.dem_identity())
        with mock.patch.object(dem, "ELEVATION_ID", dem.ELEVATION_ID + 1):
            self.assertNotEqual(mapdata.MapData.versions(_md())["dem"], v["dem"], "a release's new elevation")
        with mock.patch.object(dem, "DECODED_VERSION", dem.DECODED_VERSION + 1):
            self.assertNotEqual(mapdata.MapData.versions(_md())["dem"], v["dem"], "a new decoding")

    def test_decisions_and_plans_follow_it(self):
        a = decisions.vkey(mapdata.MapData.versions(_md()))
        pc = plancache.PlanCache.__new__(plancache.PlanCache)
        pc.persist = ("/nonexistent", (plancache.FRAMES, "w1s0", mapdata.MapData.versions(_md())))
        k = pc._revisit_key((14, 1, 2))
        with mock.patch.object(dem, "ELEVATION_ID", dem.ELEVATION_ID + 1):
            self.assertNotEqual(decisions.vkey(mapdata.MapData.versions(_md())), a, "the shared archives' key")
            pc.persist = ("/nonexistent", (plancache.FRAMES, "w1s0", mapdata.MapData.versions(_md())))
            self.assertNotEqual(pc._revisit_key((14, 1, 2)), k, "the plans' key")


class RoadTileKeyTest(unittest.TestCase):
    def test_roads_in_the_ground_in_the_tile_key(self):
        import blockworker
        import roads
        keys = []

        def capture(kind, *parts):
            keys.append(parts)
            raise StopIteration

        for on in (True, False):
            with mock.patch.object(roads, "ROADS_IN_GROUND", on), mock.patch.object(revisit, "key", capture), \
                    mock.patch.object(blockworker, "_s", types.SimpleNamespace(md=None)):
                with self.assertRaises(StopIteration):
                    blockworker._roads_tile_cached("a", 39.28, -76.6, 14, 0, 0, "/nonexistent", None, True, 0.0,
                                                   False, False, True, None, False, 0.0, None)
        self.assertEqual(len(keys), 2)
        self.assertNotEqual(keys[0], keys[1], "a helper serving both settings keeps their tiles apart")


if __name__ == "__main__":
    unittest.main()
