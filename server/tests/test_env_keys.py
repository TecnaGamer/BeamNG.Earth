"""Cache keys follow every input that changes output (the road revamp's R1, 2026-11-16).

- The elevation's identity (mapdata.dem_identity: dem.ELEVATION_ID pinned per app release, the decoding, the measured
  road heights' version) is in MapData.versions(), so in the road plans' and cell facts' keys, the road tiles' and the
  shared decisions' version key: plans made on another elevation are never found under the same key.
- The BNGE_* reads of the road output modules either change no output (NO_OUTPUT: each with its reason) or are keyed
  like the build switches (revisit.OUTPUT_ENV); a new read fails here until it is one or the other.
- A helper's per-client roads-in-the-ground setting is in the road tile's key.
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
    "bdtopo", "blockworker", "specs", "tapers", "experimental")

# BNGE_* reads of those modules that change no output, and why.
NO_OUTPUT = {
    "BNGE_FACTS_LOG": "a log line per cell's facts",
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
    "BNGE_DEM_STATS": "statistics",
    "BNGE_FARTRACE": "a trace",
    "BNGE_MEMATTR_S": "memory attribution",
    "BNGE_SAMPLE": "a sampling profiler",
    "BNGE_STACK_DUMP_S": "stack dumps",
    "BNGE_TRACEMALLOC": "memory tracing",
    "BNGE_BRIDGE_LANE": "the bridge-ahead lane: which road tile starts first and the plans-ahead order (scheduling, "
                        "deckspans.LANE_ON; tq304)",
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

    def test_on_only_switch(self):
        """BNE_MT_ENDPOINT, the one on-only name left: keyed only when on (one spelling for every on value)."""
        self.assertEqual(revisit.ON_ONLY, ("BNE_MT_ENDPOINT",))

# BNGE_* settings that only choose where, when or how fast something is built (or with which copy of the same
# answers), never what: in no terrain block's or chunk's key (blockcache._ENV_IGNORED). Each was read at its site: an
# A/B run or a rollback with one set, or a start that sets one itself (earthd: BNGE_DECISIONS / BNGE_LIDARZ from the
# CDN switch and the network, BNGE_NATIVE_THREADS from the core split), must find the same warm terrain (Codex
# r294-livelate P2). value lists: what a run may set, unset / '' / 0 included.
BLOCK_ROUTE_ONLY = {
    "BNGE_LIVE_LATE": ("", "0", "1", "on"),             # earthd: which pool runs a live road rebuild
    "BNGE_LATE": ("on", "off", ""),                     # latework.ON: the late pool there or not
    "BNGE_LATE_PROCS": ("1", "3", ""),                  # its processes
    "BNGE_ROAD_SLOTS": ("off", "on", "0"),              # the road pool's executor shape
    "BNGE_REACH": ("off", "on"),                        # the order things ahead are built in
    "BNGE_GRADED_SHARE": ("1", "0.25"),                 # the far workers' share for graded tiles
    "BNGE_NATIVE_THREADS": ("1", "4", ""),              # par.rs threads (same bits on any count: test_native_threads)
    "BNGE_LOOP_RAISE": ("0", "1"),                      # the event loop thread's priority
    "BNGE_HOST_MERGE": ("off", "on"),                   # poses merged while the loop is busy
    "BNGE_ENU_AHEAD": ("on", "off"),                    # when the ENU frames are made
    "BNGE_DEM_SINGLE_FLIGHT": ("0", "1"),               # one download per tile on the machine
    "BNGE_LIDAR_PREFETCH": ("off", "on"),               # lidar read ahead
    "BNGE_LIDAR_PREFETCH_CELLS": ("1", "8"),
    "BNGE_LIDAR_PREFETCH_WAIT": ("0", "2"),
    "BNGE_PLANCACHE": ("off", "on"),                    # the within-run plan cache (the same plans)
    "BNGE_NET_SHARED": ("/x/netgate", ""),              # the network gates' folder
    "BNGE_DECISIONS": ("on", "off"),                    # the shared archives of this server's own keys' plans
    "BNGE_DECISIONS_PUBKEY": ("k",),
    "BNGE_DECISIONS_REQUEST": ("1", "0"),
    "BNGE_DECISIONS_REQUEST_URL": ("https://x",),
    "BNGE_DECISIONS_URL": ("https://x",),
    "BNGE_LIDARZ": ("on", "off"),                       # the signed copy of the same lidar answers
    "BNGE_LIDARZ_URL": ("https://x",),
    "BNGE_LIDARZ_WAIT": ("0", "30"),                    # a wait (a miss reads the point clouds: the same answer)
    "BNGE_BDTOPO_WAIT": ("0", "30"),                    # a wait (a short read is a revisit fault, never kept)
    "BNGE_REVISIT_SITES": ("1", ""),                    # where faults came from (diagnostics)
    "BNGE_MEMWATCH_LOG_S": ("5",),                      # log cadence
    "BNGE_PAINT_STATS": ("1",),
    "BNGE_GATE_LOG": ("/x/gate.log",),
    "BNGE_BRIDGE_LANE": ("", "0", "1", "off"),         # deckspans.LANE_ON: which road tile starts first (tq304)
}


class BlockEnvKeyTest(unittest.TestCase):
    def test_route_only_settings_enter_no_block_key(self):
        """blockcache.env_key() (the terrain blocks' and chunks' base key) is the same for every value of every
        route-only setting, unset included, alone and all set at once; any other BNGE_* setting is still keyed."""
        import blockcache
        clean = {k: v for k, v in os.environ.items() if k not in BLOCK_ROUTE_ONLY}
        with mock.patch.dict(os.environ, clean, clear=True):
            base = blockcache.env_key()
            for name, values in sorted(BLOCK_ROUTE_ONLY.items()):
                for v in values:
                    with self.subTest(name=name, value=v), mock.patch.dict(os.environ, {name: v}):
                        self.assertEqual(blockcache.env_key(), base)
            with mock.patch.dict(os.environ, {n: vs[0] for n, vs in BLOCK_ROUTE_ONLY.items()}):
                self.assertEqual(blockcache.env_key(), base)
            with mock.patch.dict(os.environ, {"BNGE_SOMETHING_ELSE": "1"}):
                self.assertNotEqual(blockcache.env_key(), base)     # (any other setting still keyed)

    def test_route_only_names_are_read(self):
        """Each listed name is a real read of the server (a typo would make the test above vacuous)."""
        srcs = "".join(p.read_text(encoding="utf-8") for p in HERE.glob("*.py"))
        srcs += (HERE.parent / "native" / "earthfast" / "src" / "par.rs").read_text(encoding="utf-8")
        for name in BLOCK_ROUTE_ONLY:
            self.assertIn(name, srcs, name)


def _md():
    """A MapData's attributes versions() reads, nothing loaded."""
    return types.SimpleNamespace(release="2026-test", osm_tags_build=lambda network=True: "layercake")   # (versions() asks it)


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


# blockcache.env_key() keys every BNGE_* variable not in blockcache._ENV_IGNORED (a denylist): a new switch that only
# schedules entered every terrain block and chunk key unseen, so an A/B run or a rollback found no warm terrain (Codex
# r294-livelate P2 #3, r304-bridgelane P1). The inventory below makes each name a decision: every BNGE_* name in the
# server's code (server/**/*.py but its tests, native/earthfast/src/**/*.rs, launcher.py; a superset of the
# os.environ reads, names in comments included) is either in _ENV_IGNORED (it changes no block) or in BLOCK_KEYED
# (kept in the keys). BLOCK_KEYED is what was keyed on 2026-12-05 (1.11.0 + the r294 sweep), unchanged: keyed is the
# safe side (a stray value costs a cold cache, never a wrong world); taking a name out of it is its own change, with
# its reason, into _ENV_IGNORED and BLOCK_ROUTE_ONLY.
BLOCK_KEYED = frozenset({
    "BNGE_3DMR_KEEP_WEDGES", "BNGE_3DMR_NO", "BNGE_3DMR_NO_REPOSITION", "BNGE_3DMR_NO_YAW", "BNGE_AERIAL",
    "BNGE_AERIAL_BASE", "BNGE_AERIAL_REQUEST_URL", "BNGE_BNWT_URL", "BNGE_COARSE_EOX", "BNGE_DEM_ARCHIVES",
    "BNGE_DEM_CDN", "BNGE_FAR_ADAPT", "BNGE_FAR_ELASTIC", "BNGE_FAR_LAZY", "BNGE_FAR_PVS", "BNGE_FAR_PVS_PX",
    "BNGE_FAR_PX_MAX", "BNGE_FAR_PX_UP", "BNGE_FAR_RESTORE", "BNGE_FAR_SLOPE_FLOOR", "BNGE_FAR_SLOPE_OVERSAMPLE",
    "BNGE_FAR_SLOPE_PX", "BNGE_FAR_SLOPE_Q", "BNGE_FAR_SLOPE_RELIEF", "BNGE_FAR_SLOPE_SAFETY", "BNGE_FIRST_RAMP",
    "BNGE_FIRST_RAMP_PX", "BNGE_GAME_ARGS", "BNGE_GAME_FIRST", "BNGE_GAME_WRAPPER", "BNGE_GPU", "BNGE_GPU_DECK",
    "BNGE_GPU_DRIVING", "BNGE_GPU_LOG", "BNGE_GPU_OWNER", "BNGE_GPU_PARK_S", "BNGE_GRAVITY_NMAX", "BNGE_GROUND_SQUARE",
    "BNGE_GUTTER_FETCH", "BNGE_HANDOVER_DUMP", "BNGE_HOST", "BNGE_HOST_RECORD", "BNGE_HOST_RECORD_OUT",
    "BNGE_L0_BLEND_POW", "BNGE_L0_BLUR_M", "BNGE_L0_GROUND", "BNGE_L0_REFRESH", "BNGE_L0_ROADS", "BNGE_LEAFTYPE",
    "BNGE_LOD", "BNGE_MAP_SOURCE", "BNGE_MT_BINDINGS", "BNGE_MT_START", "BNGE_NBISKEW", "BNGE_NBISKEW_DIR",
    "BNGE_NEAR_FINE", "BNGE_NPYGUARD_FORCE", "BNGE_ONEWAY_JOINS", "BNGE_OSM_FUEL", "BNGE_OVERTURE_DEDUP_ALWAYS",
    "BNGE_OVERTURE_RELEASE", "BNGE_PADS_REFRESH", "BNGE_PAGES_SESSION", "BNGE_PAINT_WORKER", "BNGE_PMT_BASE",
    "BNGE_POWERPLANTS", "BNGE_POWERPLANTS_DIR", "BNGE_PREFETCH_PAST_REGIONAL", "BNGE_PROVISIONAL",
    "BNGE_RAIL_JOIN_MEMO", "BNGE_ROADS_IN_GROUND", "BNGE_ROADZ_TLM_URL", "BNGE_S2_FINE", "BNGE_S2_MAX_LAT",
    "BNGE_S2_MAX_ZOOM", "BNGE_SERVER_ENV", "BNGE_SERVER_LIST_URL", "BNGE_SHARP_PROBE_ALL", "BNGE_SNOWPACK",
    "BNGE_TERRAINTEX", "BNGE_TERRAIN_PREFILL", "BNGE_TEST_ECCODES", "BNGE_TEST_ECCODES_API", "BNGE_TEST_ECCODES_LIB",
    "BNGE_TEST_ECCODES_SHA256", "BNGE_TEST_GFS_CYCLE", "BNGE_TEST_GFS_DIR", "BNGE_TEST_GFS_LEAD",
    "BNGE_TEST_GFS_SEQ_DIR", "BNGE_USER_DIR", "BNGE_WATERSHARE", "BNGE_WINTERPACKS_DIR",
})


def code_names():
    """{BNGE_* name: [files]} named anywhere in the server's code (tests left out)."""
    root = HERE.parent
    files = [p for p in sorted(HERE.rglob("*.py")) if "tests" not in p.relative_to(HERE).parts]
    files += sorted((root / "native" / "earthfast" / "src").rglob("*.rs"))
    files += [p for p in (root / "launcher.py",) if p.exists()]
    out = {}
    for p in files:
        for name in sorted(set(NAME.findall(p.read_text(encoding="utf-8", errors="replace")))):
            out.setdefault(name, []).append(str(p.relative_to(root)))
    return out


class BlockEnvInventoryTest(unittest.TestCase):
    def test_every_name_is_keyed_or_ignored(self):
        """A BNGE_* name new to the code fails here until it is decided: _ENV_IGNORED (changes no block) or BLOCK_KEYED."""
        import blockcache
        got = code_names()
        self.assertIn("BNGE_BRIDGE_LANE", got, "the scan sees the server")
        self.assertIn("BNGE_NATIVE_THREADS", got, "the scan sees the native code")
        undecided = {k: v for k, v in got.items() if k not in blockcache._ENV_IGNORED and k not in BLOCK_KEYED}
        self.assertEqual(undecided, {}, "a BNGE_* name neither in blockcache._ENV_IGNORED nor in BLOCK_KEYED: a setting "
                                        "that changes no block goes in _ENV_IGNORED (and BLOCK_ROUTE_ONLY, its reason), "
                                        "one that may goes in BLOCK_KEYED")

    def test_keyed_names_are_keyed_and_read(self):
        """BLOCK_KEYED and _ENV_IGNORED never overlap, each BLOCK_KEYED name moves env_key() when set (to '' too) and is
        still named in the code (a stale entry would hide nothing, but the list must stay the decision it records)."""
        import blockcache
        self.assertEqual(sorted(BLOCK_KEYED & blockcache._ENV_IGNORED), [])
        got = code_names()
        clean = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_")}
        with mock.patch.dict(os.environ, clean, clear=True):
            base = blockcache.env_key()
            for name in sorted(BLOCK_KEYED):
                with self.subTest(name=name):
                    self.assertIn(name, got)
                    for v in ("1", ""):
                        with mock.patch.dict(os.environ, {name: v}):
                            self.assertNotEqual(blockcache.env_key(), base)


if __name__ == "__main__":
    unittest.main()
