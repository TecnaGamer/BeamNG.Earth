"""Physics-block builds in a process of their own (2026-10-12).

The server is one Python process: its threads share one interpreter lock, so while three far-tile workers
built, a physics block took 3-10x longer than alone (land cover 1.4 s instead of 0.1 s), too long to follow a
car at 58 m/s, where the 512² block moves every 2.2 s. This process builds the blocks the follow and the
prefetch ask for on a core of its own. It keeps its own DEM reader, road plans (grading.Grader per anchor),
street widths, height chunks and land-cover reader over the same disk caches. All of them are deterministic,
so a block built here is the one the server would build (the far tiles, graded in the server process, agree
with it).

init(...) runs once in the process (ProcessPoolExecutor initializer); build(...), base_entry(...), base_photo(...) and
far_geometry(...) (the far-tile workers, the same state) are its jobs. warm_q (a multiprocessing queue) carries the road cells to plan ahead of the player: (anchor id, lat,
lon, [mapcells.CellKey]), the latest list replacing the earlier one.
"""
from runtimeprofiler import step as profile_step
from contextlib import ExitStack
from pathlib import Path
import tempfile
import collections
import contextlib
import json
import math
import logging
import multiprocessing
import os
import queue
import sys
import threading
import time

import numpy as np
import dmath
import dnp

import secrossings
import streetparking
import blockcache
import dem as demmod
import development as developmentmod
import farfield
import furniture
import natural
import geodesy
import embankfield
import grading as gradingmod
import heightmap
import jobtrace
import l0roads
import mapdata as mapdatamod
import mappedpoles
import netfetch
import plancache
import roadwidth as roadwidthmod
import roadassets
import roadwear
import seacarve as seacarvemod
import serverlog
import staging
import surface as surfacemod
import terraincache
import townentry as townsignsmod      # (PR #597; townsigns.py is PR #505's town boards)
import pools
import xproc

log = logging.getLogger("earthd.blockworker")

_s = None       # this process's state (init)
_main = None    # the server's own process: its stand-in for _s (attach_main), for the reads its own grading makes
_TRACE = os.environ.get("BNGE_FARTRACE") == "1"


class _MainState:
    """The server's own process's stand-in for _State (attach_main): its map data, DEM, ground rules and plan store,
    read live from earthd.Server under _State's names. The server's process grades blocks itself (an anchor's first
    block while driving, a lean tier's blocks, in-process road tiles) through the hooks this module installs at import
    in every process: grading.PROFILE_PINS = _profile_pins, roadsys.GROUND = plan_elev, roadsys.DISK_FN. They read
    _s, which only the pools' initializer (init) sets: in the server's process it was None, and every block it graded
    with a road's profile squares in reach failed (BNE_ROADSYS=surface, a player's log 2026-11-26: the anchor request
    failed "during terrain" every 6 s from Whitehorse on, the world stopped loading). Same sources as a worker's state
    (Server.ground is blockworker.ground over the same attributes, the plan store's elev is plan_elev's): the same
    heights whichever process grades a block."""

    def __init__(self, server):
        import weakref
        self._server = weakref.ref(server)      # (never keeps a server alive: tests make many)
        self.lock = threading.Lock()            # (this module's memos in the server's process: chain stores, parts)

    def _get(name, src=None):
        return property(lambda self: getattr(self._server(), src or name, None))
    md = _get("md", "mapdata")
    widths = _get("widths", "road_widths")
    dem = _get("dem")
    grading = _get("grading")
    sea = _get("sea")
    airports = _get("airports")
    lids = _get("lids")
    regional_poles = _get("regional_poles")
    surface = _get("surface")
    cache_dir = _get("cache_dir")
    plan_store = _get("plan_store")     # (the server's anchors' store, made and set up by Server.grader_for)
    del _get
    # (the bus yards' grader _level_yards_of keeps on its holder: the server's own, not a second one; its lazy make
    # is Server.ground's own, racing as there: two equal graders, the last kept)
    bus_grader = property(lambda self: getattr(self._server(), "bus_grader", None),
                          lambda self, v: self._server() is not None and setattr(self._server(), "bus_grader", v))


def attach_main(server):
    """earthd.Server (its __init__): this process's state for the reads above is the server's own (_MainState)."""
    global _main
    _main = _MainState(server)
    _ground_changed()


def detach_main():
    """No server's own state any more (tests)."""
    global _main
    _main = None
    _ground_changed()


def _ground_changed():
    """(694, tq257, Codex r238b #6) THE one place this process's effective state (_st: a worker's, else the server's own)
    is handed to the road system when it is made, attached or let go (init, attach_main, detach_main): its memos let go
    and keyed by the state's ground inputs. attach_main never did: the server's own process graded with the squares,
    pins, ramps and bridge views of whatever state it had before, keyed () whatever its lids and embankments."""
    st = _st()
    _roadsys.set_ground_state(_ground_state(st) if st is not None else ())


def _st():
    """This process's state: a worker's (_s, init), else the server's own while it lives (_main, attach_main), else
    None."""
    if _s is not None:
        return _s
    m = _main
    return m if m is not None and m._server() is not None else None


_dem_t = threading.local()


class _State:
    def __init__(self, cache_dir, offline, roads, grading, road_widths, surface, airports=False, sea=False,
                 gas_stations=False):
        self.cache_dir = cache_dir
        import revisit
        import staticmaps
        revisit.CACHE_DIR = cache_dir
        staticmaps.CACHE_DIR = cache_dir
        self.image_sources = {}     # imagery settings -> worker's photo cache, usually from disk alone
        net = netfetch.Fetcher(offline=offline)
        self.dem = demmod.Dem(os.path.join(cache_dir, "dem"), fetcher=net)
        if _TRACE:          # (BNGE_FARTRACE: the DEM's share of a far tile's time, _far_tile)
            _orig = self.dem.tiles

            def _timed(keys, progress=None, _o=_orig):
                t0 = time.perf_counter()
                try:
                    return _o(keys, progress)
                finally:
                    _dem_t.v = getattr(_dem_t, "v", 0.0) + time.perf_counter() - t0
            self.dem.tiles = _timed
        import railways as _railways    # (coarse elevation: rail decks raised over the roads under them)
        _railways.COARSE_AT = self.dem.coarse_at
        # (and no separation in the ground under a rail bridge: railways.flat_rail_crossing)
        _railways.RAW_ELEV = lambda la, lo, _d=self.dem: _d.sample(la, lo, gradingmod.PROFILE_ZOOM)
        # runways graded in (--airports on): the rows the server loaded (airports: its run file, or AIRPORTS_POINTER: the
        # pointer's copy, tools), never refreshed here; False: none
        self.airports = load_airports(cache_dir, self.dem, airports) if airports else None
        md = mapdatamod.MapData(cache_dir, fetcher=net, use_switch=True) if (roads or surface or sea) else None
        if md is not None:
            md.dem = self.dem       # (gradesep's ground)
        # the sea's and the lakes' floors carved in (--sea on)
        self.sea = seacarvemod.SeaCarver(md, cache_dir, dem=self.dem) if sea else None
        self.md = md if roads else None
        import fra
        self.fra = fra.Crossings(cache_dir, net) if roads else None     # (the US's level crossings' devices)
        self.grading = bool(grading) and self.md is not None
        # the lids a bare-earth DEM leaves out over a tunnel under a ground road (tunnellids.py, GitHub #1083)
        import tunnellids
        self.lids = (tunnellids.Lids(self.md, lambda la, lo, _d=self.dem: _d.sample(la, lo, gradingmod.PROFILE_ZOOM))
                     if self.grading and tunnellids.ON else None)
        self.widths = (roadwidthmod.RoadWidths(
            lambda key: md.cell(key, layers=("buildings",), kind="demand").layers.get("buildings"),
            roadwidthmod.store_dir(cache_dir, md), md=md).get
            if road_widths and self.md is not None else None)
        self.surface = surfacemod.Surface(md) if surface else None
        if self.surface is not None:    # gas station forecourts painted asphalt (--gas-stations on)
            self.surface.gas_pads = bool(gas_stations)
            if self.airports is not None:   # ... and the runways (GitHub #337)
                self.surface.extra_pads = self.airports.runway_pads
            import busstations              # ... and the bus stations' yards (task 020: the jobs bring them)
            self.surface.bus_pads = busstations.ON          # (the road tiles keep the yards' pads)
        self.graders = {}           # anchor id -> grading.Grader
        self.chunks = {}            # anchor id -> heightmap.ChunkCache
        self.bridges = {}           # (unused since the chain stores: _chain_store)
        self.tunnels = {}           # (unused since the chain stores: _chain_store)
        self.lock = threading.Lock()
        self.want = []              # (grader, cell key) to plan, most urgent first
        self.cv = threading.Condition()
        # the caches a worker over its memory ceiling drops between jobs (budget.maybe_shed: small machines)
        import budget
        budget.register_shed(self.dem.clear_memory)
        if md is not None:
            budget.register_shed(md.clear_memory)
            budget.register_sweep(md.sweep_memos)
        rw = getattr(self.widths, "__self__", None)
        if rw is not None:
            budget.register_shed(rw.clear_memory)
        import roads as _roads
        budget.register_shed(_roads.clear_facts_memory)
        import paintlist            # (the photos' paint lists: they hold their cells' layers)
        budget.register_shed(paintlist.clear)
        budget.register_shed(self._clear_chunks)
        budget.register_shed(self._clear_scene_memory)
        import rangeread            # (the remote files' block LRU, up to rangeread.MEM_BYTES: kept by a shed before)
        budget.register_shed(rangeread.clear_memory)
        # (the memos that hold map features or native objects past the map data's own drop: a shed left a Baltimore
        # road process's floor rising 0.8 -> 1.8 GB over 110 jobs, the playtest's 1.6 -> 3.7 GB in 25 minutes,
        # 2026-11-26: the placements, the road system's tables / ceilings / ends / squares, the rail nodes)
        budget.register_shed(_roads.clear_placements)
        import roadsys
        budget.register_shed(roadsys.clear_memory)
        import railprofile
        budget.register_shed(railprofile.clear_memory)
        import roadcorners          # (its entries pin their road cells: ~65 MB of a road process, tq444)
        budget.register_shed(roadcorners.clear_memory)
        import genground            # (the last block's texel fields, the far tiles' squares: ~90 MB in no list before)
        budget.register_shed(genground.clear_memory)

    def _clear_chunks(self):
        with self.lock:
            for c in self.chunks.values():
                c.clear()

    def _clear_scene_memory(self):
        for im in tuple(self.image_sources.values()):
            im.clear_memory()
        with _geo_lock:
            _geo_inputs.clear()        # reread the skin inputs from their session files on demand
            _geo_graders.clear()       # the PlanStore retains the shared plans

    def late_reset(self):
        """A late process drops its whole planning state (late_job): the plan store with every planner's memory (cells'
        plans, road stages, kept geometry, deck corrections, packs, plan sets, tunnel networks), the chain stores made
        on its plans, the anchors' and the geotile frames' graders with their mapped copies. The next job starts
        from the disk alone."""
        with self.lock:
            store = self.__dict__.pop("plan_store", None)
            if store is not None and gradingmod._ACTIVE_STORE is store:
                gradingmod._ACTIVE_STORE = None     # (it held the store and every plan in it until the next was made)
            self.__dict__.get("chain_stores", {}).clear()
            self.graders.clear()
            self.chunks.clear()
            self.late_resets = self.__dict__.get("late_resets", 0) + 1
        with _geo_lock:
            _geo_graders.clear()
        _forget_short(self.md, every=True)

    def late_refresh(self):
        """What this process planned short let go, between two jobs (late_refresh below): the next one reads the
        complete plans from the disk."""
        with self.lock:
            store = self.__dict__.pop("plan_store", None)
            if store is not None and gradingmod._ACTIVE_STORE is store:
                gradingmod._ACTIVE_STORE = None
            self.__dict__.pop("chain_stores", None)
            self.graders.clear()
            self.chunks = {}
        with _geo_lock:
            _geo_graders.clear()
        _forget_short(self.md)

    def anchor(self, aid, lat, lon):
        """(Grader or None, ChunkCache) of an anchor; only the last few anchors are kept."""
        with self.lock:
            if aid not in self.chunks:
                frame = geodesy.EnuFrame(lat, lon)
                if self.grading and getattr(self, "plan_store", None) is None:
                    # (one store for every anchor: the plans are the planning regions', whatever the anchor)
                    self.plan_store = gradingmod.PlanStore(
                        self.md, plan_elev, self.widths,
                        roadend_urban=getattr(getattr(self, "surface", None), "urban", None))
                    # (its tunnels' drowned question asked of the road tiles' chain store: resolved once for both)
                    self.plan_store.tunnel_store = lambda: self.__dict__.get("chain_stores", {}).get("tunnels")
                grader = (gradingmod.Grader(frame, self.md, self.plan_store.elev, self.widths,
                                           store=self.plan_store) if self.grading else None)
                if grader is not None:
                    grader.wet = self.sea.depth if getattr(self, "sea", None) is not None else None
                    grader.water = self.sea.water if getattr(self, "sea", None) is not None else None
                    grader.tunnel_raw = lambda la, lo: ground(None, la, lo,
                        self.dem.sample(la, lo, gradingmod.PROFILE_ZOOM), yards=False, airports=False)
                    grader.dem = self.dem          # (its urgent lane: _plan_missing)
                    grader.shared = _plan_cache(self.cache_dir, grader, self.widths)
                self.graders[aid] = grader
                self.chunks[aid] = heightmap.ChunkCache()    # no cached unpinned state after a failed setup
                # (never the anchor just set up: a late job of an older anchor, after two newer ones, evicted its own
                # and failed with KeyError, "Future exception was never retrieved" in a BeamMP player's log 2026-11-10)
                for old in [a for a in sorted(self.chunks)[:-ANCHORS_KEPT] if a != aid]:
                    del self.chunks[old], self.graders[old]
            return self.graders[aid], self.chunks[aid]


ANCHORS_KEPT = 2
SIGNALS_MARGIN_M = 60.0         # m around a road tile its junctions' mapped traffic signals are taken from
WATER_BED_M = 0.05           # ground carved deeper than this under the water gets the bed layer (MUD)


AIRPORTS_POINTER = "pointer"     # load_airports' mode for tools: the copy the pointer names (dev's), None without one


def load_airports(cache_dir, dem, airports):
    """An airportgrade.AirportGrader over the run's airport rows (no download). airports: the run file earthd's main
    process wrote, (path, sha256) (airports.write_run, in every pool's init args): exactly those rows, or the worker
    does not start (an ERROR line and the exception: its pool is made again, never ground on other rows than its
    siblings', never an automatic 'off'); or AIRPORTS_POINTER (tools with no run file): the copy the pointer names,
    None with a warning when there is none. Any other value is no mode: ValueError (#1588 unit G design3)."""
    import airportgrade
    import airports as airportsmod
    if isinstance(airports, tuple) and len(airports) == 2 and all(isinstance(v, str) for v in airports):
        try:
            db = airportsmod.read_run(*airports)
        except (OSError, ValueError, TypeError) as e:
            log.error("airports: this worker cannot read the run's runway file %s (%s: %s): it does not start",
                      airports[0], type(e).__name__, e)
            raise
        return airportgrade.AirportGrader(db, dem)          # (main's lean copy: runways only)
    if isinstance(airports, str) and airports == AIRPORTS_POINTER:
        try:
            db = airportsmod.Store(cache_dir, netfetch.Fetcher(offline=True)).load(max_age=float("inf"))
        except (airportsmod.AirportsUnavailable, OSError, ValueError) as e:
            log.warning("airports: no runway grading (%s)", e)
            return None
        return airportgrade.AirportGrader(db.lean(), dem)      # (runways only: the grading's)
    raise ValueError(f"airports: {airports!r} is no mode (a run file (path, sha256) or blockworker.AIRPORTS_POINTER)")


def _rss_mb():
    """This process's memory in RAM, in MB (budget.resident_mb: Windows too, where this read 0)."""
    import budget
    return budget.resident_mb() or 0.0


def _held_mb():
    """... and what the memory ceiling counts (budget.memory_mb: resident + swapped; Windows: private bytes)."""
    import budget
    return budget.memory_mb() or 0.0


def _trace_memory(every_s=60.0, top=10):
    """BNGE_TRACEMALLOC: log this worker's resident size, what Python and numpy hold of it and its top allocation
    sites every every_s (the rest is native: DuckDB, the allocator's free lists). BNGE_TRACEMALLOC=N (N > 1): N frames
    a site, each counted at its innermost frame in the server's own files (numpy's fromnumeric.py:54 named the line of
    ours that made the array); slower, for the PC (on a Steam Deck even 1 frame stalled the drive)."""
    import tracemalloc
    depth = max(1, int(os.environ.get("BNGE_TRACEMALLOC", "1") or 1))
    tracemalloc.start(depth)
    here = os.path.dirname(os.path.abspath(__file__))

    def site(tb):
        for fr in reversed(tb):                 # (most recent call last)
            if os.path.dirname(os.path.abspath(fr.filename)) == here:
                return f"{os.path.basename(fr.filename)}:{fr.lineno}"
        return f"{os.path.basename(tb[-1].filename)}:{tb[-1].lineno}"

    def loop():
        log = logging.getLogger("earthd.worker")
        while True:
            time.sleep(every_s)
            snap = tracemalloc.take_snapshot()
            total = sum(st.size for st in snap.statistics("filename"))
            if depth > 1:
                by = collections.Counter()
                for st in snap.statistics("traceback"):
                    by[site(st.traceback)] += st.size
                top_sites = by.most_common(top)
            else:
                top_sites = [(f"{os.path.basename(st.traceback[0].filename)}:{st.traceback[0].lineno}", st.size)
                             for st in snap.statistics("lineno")[:top]]
            # (held: what the memory ceiling counts, budget.memory_mb; the tracer's own tables are part of it)
            log.info("memory pid %d: rss %.0f MB, held %.0f MB (%.0f the tracer's), traced %.0f MB; top: %s",
                     os.getpid(), _rss_mb(), _held_mb(), tracemalloc.get_tracemalloc_memory() / 1e6, total / 1e6,
                     "; ".join(f"{k} {v / 1e6:.0f} MB" for k, v in top_sites))
    threading.Thread(target=loop, daemon=True, name="trace-mem").start()


def held_memory(roots, min_mb=2.0, exclude=()):
    """[(MB, name)] of the numpy arrays and bytes reachable from each (name, object) of roots, each object counted for
    the first root that reaches it, biggest first, those of at least min_mb (BNGE_MEMATTR_S; also tests). exclude:
    objects never walked into (the server's own: its attributes' bound methods lead back to all of it)."""
    import gc
    import numpy as np
    seen, out = {id(o) for o in exclude}, []
    skip = (str, int, float, bool, type(None))
    for name, root in roots:
        tot, stack = 0, [root]
        while stack:
            o = stack.pop()
            if id(o) in seen:
                continue
            seen.add(id(o))
            if isinstance(o, np.ndarray):
                if o.base is None:
                    tot += o.nbytes
                else:
                    stack.append(o.base)
                continue
            if isinstance(o, (bytes, bytearray)):
                tot += len(o)
                continue
            if isinstance(o, skip) or isinstance(o, type) or callable(o) and not hasattr(o, "__dict__"):
                continue
            if type(o).__name__ == "module":
                continue
            stack.extend(gc.get_referents(o))
        if tot >= min_mb * 2 ** 20:
            out.append((round(tot / 2 ** 20, 1), name))
    return sorted(out, reverse=True)


def _mallinfo():
    """glibc's malloc in this process (Linux; BNGE_MEMATTR_S): "malloc N MB in use, F free, M mmapped", or "": the
    native allocations tracemalloc never sees (the Rust module's, the C libraries') against what Python holds."""
    try:
        import ctypes

        class MI2(ctypes.Structure):
            _fields_ = [(n, ctypes.c_size_t) for n in ("arena", "ordblks", "smblks", "hblks", "hblkhd", "usmblks",
                                                       "fsmblks", "uordblks", "fordblks", "keepcost")]
        libc = ctypes.CDLL("libc.so.6")
        libc.mallinfo2.restype = MI2
        m = libc.mallinfo2()
        return (f"malloc {(m.uordblks + m.hblkhd) / 2 ** 20:.0f} MB in use, {m.fordblks / 2 ** 20:.0f} free, "
                f"{m.hblkhd / 2 ** 20:.0f} mmapped")
    except Exception:
        return ""


def _memattr_loop(every_s, extra_roots=None, exclude=()):
    """BNGE_MEMATTR_S=s (debug, no tracemalloc: cheap enough for a drive): every s this worker's memory and which of
    its state's attributes and its modules' dicts hold the most array memory (held_memory). extra_roots: () -> [(name,
    object)] more roots (the server's own process: its Server's attributes, earthd main_async)."""
    def loop():
        log = logging.getLogger("earthd.worker")
        here = os.path.dirname(os.path.abspath(__file__))
        while True:
            time.sleep(every_s)
            try:
                import budget
                roots = [(f"_s.{k}", v) for k, v in list(vars(_s).items())] if _s is not None else []
                if extra_roots is not None:
                    roots += extra_roots()
                # (objects one level down: "server.dem._lru", not all of server.dem)
                deep = []
                for name, v in roots:
                    d = getattr(v, "__dict__", None)
                    if isinstance(d, dict) and not isinstance(v, type) and type(v).__name__ != "module":
                        deep += [(f"{name}.{k}", x) for k, x in list(d.items())]
                    else:
                        deep.append((name, v))
                roots = deep
                for mname, mod in list(sys.modules.items()):
                    if (getattr(mod, "__file__", "") or "").startswith(here):
                        roots += [(f"{mname}.{k}", v) for k, v in list(vars(mod).items())
                                  if isinstance(v, (dict, list, set, collections.OrderedDict)) and v]
                t0 = time.perf_counter()
                got = held_memory(roots, exclude=exclude)
                log.info("memory pid %d: %.0f MB (%.0f private, %s); held arrays: %s (%.1f s)", os.getpid(),
                         budget.memory_mb() or 0, budget.memory_mb(private=True) or 0, _mallinfo(),
                         "; ".join(f"{n} {mb:.0f}" for mb, n in got[:12]), time.perf_counter() - t0)
            except Exception as e:
                log.info("memory attribution: %s: %s", type(e).__name__, e)
    threading.Thread(target=loop, daemon=True, name="mem-attr").start()


def init(cache_dir, offline, roads, grading, road_widths, surface, warm_q, log_level=logging.INFO, airports=False,
         sea=False, nice=0, roads_in_ground=None, gas_stations=False, regional_poles="off"):
    """nice: this worker's niceness on top of the server's (earthd NICE_*): the terrain blocks' workers keep the
    server's own, the road tiles' and the far field's run below them, so the ground under the car wins the server's
    few cores (2026-10-19: at 180 mph the next block waited 6 s behind the road tiles ahead and a ball fell off the
    block's edge)."""
    global _s
    import terrainlinks
    terrainlinks.configure(cache_dir)
    # A helper may serve clients with different choices. Never use its own launcher
    # preference for a client's job, or mix painted and mesh roads within one world.
    if roads_in_ground is not None:
        import roads as roadsmod
        roadsmod.ROADS_IN_GROUND = roads_in_ground
    import budget
    try:
        budget.lower_priority(nice, worker=True)    # (Windows: the server's class, as inherited)
    except (OSError, AttributeError):
        pass
    serverlog.configure(log_level)
    ppid = _parent_pid()
    if ppid:
        threading.Thread(target=_watch_parent, args=(ppid,), daemon=True, name="parent-watch").start()
    budget.apply()              # (this process's caches: smaller on a small machine)
    if multiprocessing.parent_process() is not None:    # (a worker process, not a test's or a tool's own)
        import rangeread
        rangeread.map_blocks()
    if os.environ.get("BNGE_TRACEMALLOC"):      # debug: this worker's memory (earthd's trace_mem)
        _trace_memory()
    if os.environ.get("BNGE_MEMATTR_S"):        # debug: which caches hold this worker's arrays
        _memattr_loop(float(os.environ["BNGE_MEMATTR_S"]))
    import sampler
    sampler.maybe_start(f".{os.getpid()}")      # BNGE_SAMPLE: this worker's own sampling profile (debugging)
    xproc.PRIORITY = nice
    _s = _State(cache_dir, offline, roads, grading, road_widths, surface, airports, sea, gas_stations)
    _s.regional_poles = regional_poles
    import lateground
    late = late_file(cache_dir) if lateground.ON else None
    if late:                    # (a process started after a late cell came has planned nothing yet)
        plancache.published_look(late)
    pools.BEFORE_JOB = late_refresh if lateground.ON else None
    # (tq255, Codex r238a #4: the road system's squares and pins memos are of the last state's ground: let go, keyed by
    # this one's optional inputs; the disk key carries them too, _square_disk)
    _ground_changed()
    with _geo_lock:
        # (the geotile frames' graders are views of the state's plan store: a state made again (a test harness's next
        # place, tools/widecorpus build.py) never reads the last one's plans through a frame it saw)
        _geo_graders.clear()
    if warm_q is not None:      # (only the block pools plan roads ahead: the far, road and far building pools pass None)
        blockcache.warm()       # (and build blocks: their cache's code id now)
        threading.Thread(target=_read_warm, args=(warm_q,), daemon=True, name="warm-read").start()
        threading.Thread(target=_warm_loop, daemon=True, name="roads-ahead").start()


LATE_RUN = xproc.LATE_RUN
_LATE = [False]             # this is a process of the late pool (init_late)
_LATE_JOB = [0]             # a late job is running in it (late_job; one job at a time in a pool's process)


def _plan_cache(cache_dir, grader, widths):
    """The grader's plan cache (plancache.for_grader); a late process's passes over its run's plans and road stages
    made short of something (PlanCache.fresh: they are what it makes again; complete ones are read)."""
    pc = plancache.for_grader(cache_dir, grader, widths, grader.wet)
    if pc is not None and _LATE[0] and hasattr(pc, "fresh"):
        pc.fresh = True
    return pc


def late_job(kept, fn, *a, **kw):
    """fn(*a, **kw) as a late process's job: in a fault scope of its own, and unless nothing was read short and
    kept() says its result is in the revisit cache, the process's whole planning state is dropped after it
    (_State.late_reset). A first try that read something short left it in the planners' memory (short plans and road
    stages, kept geometry on the lidar rule, deck corrections, mapped copies), and every later try of the cell or
    geotile read it again, also after the cell's plans had been made complete and kept: memory is never read again
    from the disk. Nothing is invalidated piece by piece: a state that saw a fault is not used again."""
    import revisit
    clean = False
    _LATE_JOB[0] += 1
    try:
        with revisit.scope() as b:
            out = fn(*a, **kw)
            clean = not (b.n or b.lidar) and bool(kept())
            return out
    finally:
        _LATE_JOB[0] -= 1
        if not clean:
            _s.late_reset()


def retry_live(fn, *args, **kwargs):
    """Build a live replacement in the late pool. Discard a short job's planning state."""
    import roadz
    with roadz.precache_gaps_wait(roadz.LIDAR_GAPS_WAIT_S):
        return late_job(lambda: True, fn, *args, **kwargs)


def init_late(*initargs):
    """init for the late pool's processes (latework.py: road content a session built short, built again once its lidar
    is in): a plan run and lidar-decision run of their own (plancache.RUN_ENV, xproc.RUN_ENV + LATE_RUN), so they read
    none of the session's rule decisions nor what was planned short on them (its run's plan files, cell facts and
    carriageway regions); what they make complete is kept in the revisit cache, as any process's."""
    late_env()
    _LATE[0] = True
    import revisit          # (why a late build was not kept, logged: blockworker._geo_content's "not kept" line)
    revisit.SITES = True
    init(*initargs)


def _forget_short(md, every=False):
    """This process's memory of the map layers, their facts and the lidar decisions, any of which may hold values made
    on a cell's rule: asked again when next needed (every: roadz.RoadZ.forget_rules)."""
    import roads as roadsmod
    import roadz
    if hasattr(md, "clear_memory"):
        md.clear_memory()
    roadsmod.clear_facts_memory()
    _roadsys.clear_memory()
    if roadz.PROVIDER is not None and hasattr(roadz.PROVIDER, "forget_rules"):
        roadz.PROVIDER.forget_rules(every)


def late_file(cache_dir):
    """The file the server names the cells in that were planned again (Server.late_publish), or None outside a run."""
    run = plancache.run_id()
    return os.path.join(cache_dir, "plans", run, plancache.LATE_CELLS) if run and cache_dir else None


def late_refresh():
    """pools.BEFORE_JOB: has the late file grown since (one stat a job; no file while nothing was late)? Then this
    process reads the cells it names complete from here on (plancache.published: the job sees one state)."""
    if _s is None or _LATE[0]:
        return
    p = late_file(_s.cache_dir)
    if p and plancache.published_look(p):
        _s.late_refresh()


LATE_AID = -2       # (the late pool's planning anchor: the plans are the planning regions', whatever the anchor)


def late_plan(z, x, y):
    """latework: map cell (z, x, y)'s road plans made here (the late pool: its own plan and lidar-decision run, the
    lidar waited for), kept in the revisit cache when complete. When they are kept (made now or before): the ground
    where they differ from the session's short ones, [(south, west, north, east) degrees] ([]: nowhere;
    lateground.changed_boxes), or True with lateground.ON off (not compared); False when still short, None
    when this process does not grade."""
    import mapcells
    import revisit
    import roadz
    k = mapcells.CellKey(int(z), int(x), int(y))
    la, lo = k.center()
    g, _ = _s.anchor(LATE_AID, la, lo)
    if g is None or getattr(g, "store", None) is None or g.shared is None or g.shared.persist is None:
        return None
    rk = g.shared._revisit_key(k)
    if revisit.has(_s.cache_dir, "plans", rk):
        return _late_boxes(g, k)

    def plan():
        with roadz.precache_gaps_wait():
            g.store.planner_of_cell(k)._cell_plans(k)
    # (a job of its own planning state: dropped whole after a try that read anything short, late_job)
    late_job(lambda: revisit.has(_s.cache_dir, "plans", rk), plan)
    return _late_boxes(g, k) if revisit.has(_s.cache_dir, "plans", rk) else False


def _late_boxes(g, k):
    """late_plan's answer for cell k, kept complete: the changed boxes; the whole cell's when either file is not to be
    read. The session's own file is found by its run (without LATE_RUN) and this process's settings and versions."""
    import lateground
    if not lateground.ON:
        return True
    run = plancache.run_id()
    try:
        was = plancache.PlanCache(os.path.join(_s.cache_dir, "plans", run.removesuffix(LATE_RUN)), g.shared.signature,
                                  versions=g.shared.persist[1][2])
        return lateground.changed_boxes(plancache.read_file(was._path(k)), plancache.read_file(g.shared._kept(k)),
                                        g.store.planner_of_cell(k).frame, k)
    except Exception as e:          # (a file gone, damaged or None: all of the cell)
        log.debug("late cell %s: its plans not compared: %s: %s", k, type(e).__name__, e)
        return [lateground.cell_degrees(k)]


def late_env():
    """The late pool's own plan and lidar-decision runs in this process's environment (init_late)."""
    import plancache
    for env in (plancache.RUN_ENV, xproc.RUN_ENV):
        if os.environ.get(env) and not os.environ[env].endswith(LATE_RUN):
            os.environ[env] += LATE_RUN


def _watch_parent(ppid):
    """Exit with the server: a killed server (SIGTERM) left its block processes running. Windows: os.getppid() keeps
    the parent's id after it is gone, so the poll never saw it go (from Madderose's PR #41: orphaned workers held the
    cache's files across server restarts); there the process handle is waited on."""
    if os.name == "nt":
        _wait_process(ppid)
    else:
        while os.getppid() == ppid:
            time.sleep(PARENT_POLL_S)
    serverlog.shutdown()
    os._exit(0)


def _parent_pid():
    """The server's process id, None where it cannot be known: multiprocessing's record of the process that started this
    one (the parent wrote its own id), not os.getppid(). Linux, macOS: where the server died while this worker was still
    starting, that is already init (or a subreaper), and the worker watched it for ever; against the record _watch_parent
    exits at once. Windows: CPython makes it of PssCaptureSnapshot, which Wine does not have, so under Wine / CrossOver
    the call killed the worker at once (GitHub #1389). A process that multiprocessing did not start still asks
    os.getppid(), so its parent guard keeps working there."""
    parent = multiprocessing.parent_process()
    if parent is not None:
        return parent.pid
    # Not a multiprocessing child (a server or test that started this process itself): only os.getppid() knows
    # the parent. Real Windows has PssCaptureSnapshot; under Wine this path is not reached by the block pools.
    return os.getppid()


def _wait_process(pid):
    """Windows: wait for the parent to exit or for its clean restart to request this worker's stop."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    parent = k32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
    if not parent:
        return
    try:
        import srvrestart
        srvrestart.wait_parent_or_stop(parent)
    finally:
        k32.CloseHandle(parent)


PARENT_POLL_S = 2.0


WARM_RECHECK_S = 1.0        # s between _warm_loop's looks at the cells other processes were planning
_BUILDING = [0]             # blocks being built in this process now (build)
_FIRST = [0]                # a first block's cells being planned in this process now (plan_first)


def _read_warm(warm_q):
    if isinstance(warm_q, str):     # (BNE_V2_HOST: the latest list in a file, v2host.WarmBoard)
        return _read_warm_board(warm_q)
    while True:
        try:
            aid, lat, lon, keys, *rest = warm_q.get()
        except (EOFError, OSError):
            return
        try:
            while True:         # only the latest list matters
                aid, lat, lon, keys, *rest = warm_q.get_nowait()
        except queue.Empty:
            pass
        _take_warm(aid, lat, lon, keys, rest)


def _take_warm(aid, lat, lon, keys, rest):
    """The latest list of cells to plan ahead (earthd.Server.warm_roads) for _warm_loop."""
    if not keys:            # (earthd.main's first item: it starts the queue's feeder thread early)
        return
    g, _ = _s.anchor(aid, lat, lon)
    if g is None:
        return
    with _s.cv:
        _s.want = [(g, k) for k in keys]
        # (earthd.Server.warm_roads: this process only reads them while it builds a block, _warm_loop)
        _s.warm_read_only = bool(rest and rest[0])
        _s.cv.notify()


WARM_POLL_S = 0.1           # s between the looks at v2host.WarmBoard's file


def _read_warm_board(path):
    """_read_warm under BNE_V2_HOST: the list read again whenever its file changes. No lock is shared between the
    processes (a multiprocessing queue's reader lock, held by a process waiting in get(), stays held for good when that
    process is killed: pools.SlotPool preempts block processes)."""
    import v2host
    seen = None
    while True:
        time.sleep(WARM_POLL_S)
        got, seen = v2host.read_warm(path, seen)
        if got is not None:
            _take_warm(*got)


def _warm_next(want, read_only, retry=None):
    """The next (grader, cell) of want for _warm_loop, or None. The cells not in this process's memory yet: one whose
    plans are in the run's plan cache is read; one that is not is planned here, unless read_only (the requested
    blocks' process while it builds a block and the prefetch lane's plans them: Server.warm_roads; idle between two
    blocks of a drive it plans ahead as before) or another process is planning it now
    (the next one instead of waiting for that one: plancache.PlanCache.busy). Python, not Rust: a daemon thread runs it,
    and the planner's lock and the caches it asks may wait (test_exit_network: warm_next)."""
    for g, k in want:
        if g.planned(k):
            continue
        sh = getattr(g, "shared", None)
        has = getattr(sh, "has", None)
        busy = getattr(sh, "busy", None)
        # Back off only speculative generation. A plan completed by a different
        # process can still be read immediately, as can a direct block request.
        held = retry and retry.get((id(g), k), 0.) > time.monotonic()
        if has is None or busy is None:     # (no plan cache of a run: planned here, as before)
            if held:
                continue
            return g, k
        try:
            if has(k):
                return g, k
            if not held and not read_only and not busy(k):
                return g, k
        except Exception:
            return g, k
    return None


def _warm_loop():
    # (its own cancel check: the process-wide one is the running job's, of a place a teleport may have left)
    xproc.set_thread_cancel(lambda: False)
    retry = {}
    while True:
        with _s.cv:
            job = None
            while job is None:
                # (none beside a first block's cell being planned in this process, plan_first: the two would share
                # one interpreter lock, and the block waits for that cell)
                job = None if _FIRST[0] > 0 else \
                    _warm_next(_s.want, getattr(_s, "warm_read_only", False) and _BUILDING[0] > 0, retry)
                if job is None:
                    # (the cells other processes are planning now are looked at again: no pose may come to say so)
                    # ... nor that this process's block is built: the cells left are planned here then)
                    _s.cv.wait(WARM_RECHECK_S if _FIRST[0] > 0 or any(not g.planned(k) for g, k in _s.want) else None)
        try:
            t0 = time.perf_counter()
            job[0].warm(job[1])
            log.debug("road plans ahead: %s in %.2f s", job[1], time.perf_counter() - t0)
        except pools.Abandoned:
            log.debug("road plans ahead for %s: abandoned (a teleport left its place)", job[1])
            with _s.cv:
                _s.want = [w for w in _s.want if w[1] != job[1]]
        except Exception as exc:
            if staging.ADAPTIVE and isinstance(exc, demmod.DemUnavailable):
                # A pose can immediately requeue this cell. Keep no failure on disk.
                if len(retry) >= 64:
                    retry.pop(next(iter(retry)))
                retry[id(job[0]), job[1]] = time.monotonic() + 5.
            log.exception("road plans ahead for %s", job[1])
            with _s.cv:
                _s.want = [w for w in _s.want if w[1] != job[1]]



def plan_cell(aid, lat, lon, key):
    """Plan map cell key (z, x, y) for the server's own process (grading.PlanStore.delegate; aid, lat, lon: an anchor,
    for the store's settings): True when its plans are in the run's plan cache after."""
    import mapcells
    g, _ = _s.anchor(aid, lat, lon)
    if g is None or getattr(g, "store", None) is None or g.shared is None:
        return False
    k = mapcells.CellKey(int(key[0]), int(key[1]), int(key[2]))
    g.store.planner_of_cell(k)._cell_plans(k)
    return g.shared.has(k)


def first_cells(lat, lon, cx, cy, half):
    """The map cells a block of anchor (lat, lon) at (cx, cy), half wide, plans before it grades (plan_ahead's points,
    Grader.prepare's cells): earthd.Server.plan_first hands them to the processes."""
    frame = geodesy.EnuFrame(lat, lon)
    xs = cx + np.linspace(-half, half, 5)
    ys = cy + np.linspace(-half, half, 5)
    X, Y = np.meshgrid(xs, ys)
    la, lo, _ = frame.enu_to_geodetic(X.ravel(), Y.ravel(), 0.0)
    return gradingmod.cells_of_points(np.asarray(la), np.asarray(lo))


def plan_first(aid, lat, lon, key, out_dir):
    """One of a teleport's first block's map cells planned in this process (earthd.Server.plan_first: each of the
    block's cells in a process of its own from the request on, instead of all of them on the block process's one
    interpreter lock once its provisional block is out), at the terrain blocks' priority (xproc.favoured, the urgent
    elevation lane); the block and the road tiles read the plans from the run's plan cache as any other process's.
    True when planned here, False when it was planned or being planned already, None when this process does not
    grade. Given up once a teleport leaves the anchor (pools.Abandoned)."""
    import mapcells
    with _abandon_check(out_dir, aid):
        g, _ = _s.anchor(aid, lat, lon)
        if g is None or getattr(g, "store", None) is None or g.shared is None:
            return None
        k = mapcells.CellKey(int(key[0]), int(key[1]), int(key[2]))
        if g.planned(k):
            return False
        try:
            if g.shared.has(k) or g.shared.busy(k):
                return False
        except Exception:       # (planned here: its claim says who makes them)
            pass
        import contextlib
        urgent = getattr(getattr(g, "dem", None), "urgent", None)
        _FIRST[0] += 1
        try:
            with xproc.favoured(), (urgent() if urgent is not None else contextlib.nullcontext()):
                g.store.planner_of_cell(k)._cell_plans(k)
        finally:
            _FIRST[0] -= 1
        return True


@profile_step('Road plans ahead')
def plan_ahead(g, frame, cx, cy, half):
    """A thread planning the block's road cells (grading.Grader.prepare) while the block's builder samples its ground
    and sea floor; None without a grader."""
    if g is None or not hasattr(g, "prepare"):
        return None
    xs = cx + np.linspace(-half, half, 5)
    ys = cy + np.linspace(-half, half, 5)
    X, Y = np.meshgrid(xs, ys)
    la, lo, _ = frame.enu_to_geodetic(X.ravel(), Y.ravel(), 0.0)

    def run():
        try:
            g.prepare(np.asarray(la), np.asarray(lo))
        except Exception as e:      # the builder plans them itself then
            log.debug("plans ahead of block (%s, %s): %s: %s", cx, cy, type(e).__name__, e)
    if jobtrace.ON:     # (BNGE_JOBTRACE: its plan waits count for the job that started it; tq420 S0)
        run = jobtrace.carry(run)
    t = threading.Thread(target=run, daemon=True, name="block-plans")
    t.start()
    return t

def _level_yards_of(holder, z, la, lo):
    """z with the bus stations' yards levelled (busyard.YardGrader: the pads the road tiles kept, no map reads here);
    holder: the worker's state or earthd.Server (its surface and DEM)."""
    surf = getattr(holder, "surface", None)
    if surf is None or not getattr(surf, "bus_pads", False):
        return z
    grader = getattr(holder, "bus_grader", None)
    if grader is None:
        import busyard
        grader = holder.bus_grader = busyard.YardGrader(holder.dem, surf.bus_pad_items)
    return grader.apply(la, lo, z)


def sea_ahead(frame, cx, cy, half):
    """The sea floors of the block's cells built in the background (seacarve.SeaCarver.prefetch_points) beside its road
    plans (plan_ahead), so its heights wait for the slower of the two, not the sum."""
    sea = getattr(_s, "sea", None)
    if sea is None or not hasattr(sea, "prefetch_points"):
        return
    try:
        xs = cx + np.linspace(-half, half, 9)
        X, Y = np.meshgrid(xs, cy + np.linspace(-half, half, 9))
        la, lo, _ = frame.enu_to_geodetic(X.ravel(), Y.ravel(), 0.0)
        sea.prefetch_points(np.asarray(la), np.asarray(lo))
    except Exception as e:      # (the carve builds them itself then)
        log.debug("sea ahead of block (%s, %s): %s: %s", cx, cy, type(e).__name__, e)


_no_airports = threading.local()     # (airport_free: this thread reads its ground without the airports)


def airport_free(elev):
    """elev(la, lo) with the airports left out of every ground it reads (ground, earthd.Server.ground, the provisional
    blocks' ground: airports_of), the rest of it as it was: the tunnel chain stores' own ground (their _ground: a
    portal's end when no grading gives the ends, the bore fit's crossings), as their raw, whatever elev the store's
    first caller handed it (#1588 unit G, Codex r2 #5: no planning path reads the airport ground). Per thread; nests.
    (The grading's plans read no ground() of this module: what elev plans while inside reads what it always reads.)"""
    def free(la, lo):
        was = getattr(_no_airports, "on", False)
        _no_airports.on = True
        try:
            return elev(la, lo)
        finally:
            _no_airports.on = was
    free.tag = ("airport_free", getattr(elev, "tag", getattr(elev, "__name__", "")))
    return free


def airport_aware(elev):
    """elev(la, lo) reading the airport ground whatever the thread's airport_free state: a bridge chain store's ground
    (_chain_store), whose first solve may run nested inside a tunnel's bore fit (a profile pin's solve) and is kept
    for every later reader (Codex r3 #4: tunnel-first gave airport-free bridge heights, bridge-first airport-aware
    ones). Its tag is elev's: the same ground as dev's, the same memo keys."""
    def aware(la, lo):
        was = getattr(_no_airports, "on", False)
        _no_airports.on = False
        try:
            return elev(la, lo)
        finally:
            _no_airports.on = was
    aware.tag = getattr(elev, "tag", getattr(elev, "__name__", ""))
    return aware


def airports_of(holder):
    """holder's airport grader (the worker's state or earthd.Server's), None without one or inside airport_free."""
    return None if getattr(_no_airports, "on", False) else getattr(holder, "airports", None)


def ground(frame, la, lo, z, grader=None, yards=True, airports=True):
    """The DEM heights z at (la, lo) shaped before the road grading: runways graded in (--airports on),
    the sea floor carved in (--sea on), and the land off the roads roughened (grading.terrain_bumps; grader: the
    Grader that grades it after this, which keeps the bumps off the built roads' sides). yards=False: the bus stations'
    yards left out (the tunnels' raw ground, tunnel_raw: their solve must not read the pads this process's road tiles
    happened to stream in first, tq410 A2; the terrain itself keeps them levelled). airports=False: the runways and
    the ground smoothed round them left out (the tunnels' raw ground too: no road plan depends on the airports, so
    their key, packs, archives and sharing are dev's; #1588 unit G, the user 2026-12-14; a covered section under an
    apron is solved on the DEM: test_airportgrade.TunnelCoverClampTest; inside airport_free the same)."""
    import grading
    st = _st()          # (the server's own process too: _profile_pins' first stage, _elev_stage1)
    z = np.asarray(z, np.float64) + grading.terrain_bumps(np.asarray(la, np.float64), np.asarray(lo, np.float64),
                                                          grader)
    air = airports_of(st) if airports else None
    if air is not None:
        z = air.apply(la, lo, z)
    if getattr(st, "lids", None) is not None:
        z = st.lids.apply(la, lo, z)
    if yards:
        z = _level_yards_of(st, z, la, lo)
    if st.sea is not None:
        z = st.sea.carve(la, lo, z)
    return z


def plan_elev(la, lo):
    """The road plans' ground (PlanStore's elev): the DEM at grading.PROFILE_ZOOM with the tunnels' lids
    (tunnellids), as earthd.Server._plan_elev (roadsys.GROUND in every process: the server's own reads its state,
    _st)."""
    st = _st()
    z = st.dem.sample(la, lo, gradingmod.PROFILE_ZOOM)
    emb = embankfield.of(st)          # (M5 round 8: a road's embankment the surface model's filter cut; off by default)
    if emb is not None:
        z = emb.apply(la, lo, z)
    return st.lids.apply(la, lo, z) if getattr(st, "lids", None) is not None else z


def veg_geo(aid, lat, lon, zoom, gx, gy, out_dir, vfs_dir, flat=False):
    """earthd.Server.build_veg_geo in this process (the road tiles' processes): geotile (gx, gy)'s trees, bushes and
    rocks written to out_dir: (vfs path, n, frame (lat, lon), pivot) or None. In the server's process they were ~35
    CPU-s of a Manhattan session's 250 on its one interpreter, beside the far textures, the road plans and the map
    layers (the user, 2026-11-01: "trees, poles, sidewalks struggle to keep up")."""
    import geotiles
    import revisit
    if _s.md is None:
        return None
    # (kept in the revisit cache, kind "vegg", since 2026-11-13: no anchor in a geotile's trees; an older generation's
    # are shown with its block and road tiles, revisit.stale, instead of none until the plans are made again)
    if not revisit.ON or getattr(_s, "cache_dir", None) is None:
        return _veg_geo(aid, lat, lon, zoom, gx, gy, out_dir, vfs_dir, flat)
    tkey = geotiles.key(gx, gy)
    name = f"veg_{tkey}.flat.json" if flat else f"veg_{tkey}.json"
    # (its cell's folder, Vegetation.cell_ident: every input of its trees beyond the map data's versions and the rules,
    # the build switches, the widths, the DEM; none: its cell is not kept, nor is the geotile. The aerial's road surface
    # verdicts its cell was built with are checked as the cell's file is (vegetation.rs_tag). Codex r384-vegkey P1)
    import vegetation as vegetationmod
    ckey = geotiles.tile_cell(gx, gy)
    vid = _veg().cell_ident()
    if vid is None:
        return _veg_geo(aid, lat, lon, zoom, gx, gy, out_dir, vfs_dir, flat)
    k = revisit.key("vegg", str(tkey), int(zoom), bool(flat), _md_versions(), ("rules", _ground_rules()), ("veg", vid))
    got = revisit.load(_s.cache_dir, "vegg", k)
    if got is not None:
        blobs, extra = got
        rs = extra.get("rs")
        if isinstance(rs, list) and len(rs) == 2 and vegetationmod.rs_tag(rs[0]) == rs[1]:
            _write_bytes(os.path.join(out_dir, name), blobs["veg.json"])
            return f"{vfs_dir}/{name}", int(extra["n"]), tuple(extra["frame"]), extra["pivot"]
    with revisit.scope() as f0:
        res = _veg_geo(aid, lat, lon, zoom, gx, gy, out_dir, vfs_dir, flat)
    # (kept under the folder its cell was read under: a map data identity learned during the build, the OSM tags'
    # manifest, moves the cell's and is not this key's. Codex r384-vegkey r2 P1)
    items = _veg().peek(ckey)
    if res is not None and revisit.ON and f0.complete and items is not None and _veg().cell_ident() == vid:
        try:
            with open(os.path.join(out_dir, name), "rb") as f:
                data = f.read()
            cells, tag = vegetationmod.Vegetation.rs_of(items)
            revisit.store(_s.cache_dir, "vegg", k, {"veg.json": data},
                          {"n": int(res[1]), "frame": list(res[2]), "pivot": res[3], "rs": [list(cells), tag]})
        except Exception as ex:          # (not kept rather than no tile)
            log.debug("revisit: trees geotile %s not kept: %s: %s", tkey, type(ex).__name__, ex)
    return res


def _veg():
    """This process's Vegetation (made at its first ask, with the server's settings)."""
    import vegetation as vegetationmod
    if getattr(_s, "veg", None) is None:
        v = vegetationmod.Vegetation(_s.md, _s.cache_dir)
        v.dem = _s.dem
        v.surface, v.widths = _s.surface, _s.widths
        _s.veg = v
    return _s.veg


def _veg_geo(aid, lat, lon, zoom, gx, gy, out_dir, vfs_dir, flat=False):
    """veg_geo's build."""
    import geotiles
    import vegetation as vegetationmod
    _veg()
    g, _ = _s.anchor(aid, lat, lon)

    def raw(la, lo):
        return ground(None, la, lo, _s.dem.sample(la, lo, zoom), g)

    def elev(la, lo):
        z = raw(la, lo)
        return g.apply(la, lo, z, gradingmod.ROAD_LIFT) if g is not None else z
    got = vegetationmod.geo_tile_items(gx, gy, _s.veg, lambda k: True, elev, _s.sea, as_json=True,
                                       raw=raw if g is not None else None)
    if got is None:
        return None
    rows, pivot = got
    frame = geotiles.centre(gx, gy)
    path, n = vegetationmod.write_tile(out_dir, vfs_dir, None, gx, gy, rows, flat=flat,
                                       geo={"key": geotiles.key(gx, gy), "frame": frame, "pivot": pivot})
    return path, n, frame, pivot


def veg_geo_many(aid, lat, lon, zoom, tiles, out_dir, vfs_dir, flat=False):
    """veg_geo of each geotile (gx, gy) of tiles in one job: [its result, or the exception it raised]. A tile whose
    map cell this process has is ~10 ms; one job each, every one waited behind the road tiles in the pool's queue
    (Server.build_veg_geo)."""
    out = []
    for gx, gy in tiles:
        try:
            out.append(veg_geo(aid, lat, lon, zoom, gx, gy, out_dir, vfs_dir, flat))
        except Exception as e:
            import revisit
            out.append(None if isinstance(e, revisit.StaleMiss) else e)
    return out

def _take_pads(fuel_pads):
    """Use only this job's fuel and frontage pads from earthd.Server.block_fuel_pads."""
    if getattr(_s, "surface", None) is not None and hasattr(_s.surface, "clear_fuel_pads"):
        _s.surface.clear_fuel_pads(all_road_pads=True)
        _s.surface.add_fuel_pads(fuel_pads or ())


def build(aid, lat, lon, hm_zoom, q, cx, cy, size, out_dir, name, ter_name=None, fuel_pads=None, provisional=False,
          ground_at=(0.0, 0.0), seat_kept=None, defer_ter=False):
    """_build, given up (pools.Abandoned) once a teleport leaves anchor aid (_abandon_check)."""
    _BUILDING[0] += 1               # (the pool's one job thread: _warm_loop reads it)
    import revisit
    depth = revisit.depth()         # (the block cache's scope, blockcache.Build: closed if the build raised)
    try:
        with _abandon_check(out_dir, aid), (surfacemod.defer_terrain() if defer_ter else contextlib.nullcontext()) as job:
            info = _build(aid, lat, lon, hm_zoom, q, cx, cy, size, out_dir, name, ter_name, fuel_pads, provisional,
                          ground_at, seat_kept)
            if job and info is not None:
                info.update(job)
            return info
    finally:
        revisit.unwind(depth)
        _BUILDING[0] -= 1


def stale_probe(aid, lat, lon, hm_zoom, q, cx, cy, size, gens, fuel_pads=None):
    """earthd.Server.stale_probe in a block process (the one whose keys the blocks are kept and read under): is the
    last block kept at anchor aid's block place (cx, cy) one of the older generations gens', and not this one's? Its
    generation's id, or None. Nothing built."""
    import revisit
    _take_pads(fuel_pads)
    g, _chunks = _s.anchor(aid, lat, lon)
    depth = revisit.depth()
    try:
        bc = blockcache.begin(_s.cache_dir, geodesy.EnuFrame(lat, lon), hm_zoom, cx, cy, size, q,
                              blockcache.settings(g is not None, getattr(_s, "md", None), _s.widths, _s.surface,
                                                  getattr(_s, "sea", None), _s.airports, getattr(_s, "lids", None)),
                              getattr(_s, "md", None), _s.surface, heightmap.ChunkCache(), probe=True)
        if bc is None:
            return None
        ws = _s.surface is not None
        if bc.latest_is_current() or bc._read(bc.block_key, None, bc.disk, ws) is not None:
            return None                 # (this generation has it: nothing older shown)
        for gen in gens:
            if bc.stale_hit(gen, ws) is not None:
                return gen["id"]
        rec = bc.latest()
        log.info("older versions: block (%s, %s) of anchor %d: %s", cx, cy, aid,
                 "none kept at its place" if rec is None else
                 f"the last one kept there is of another version (plans {rec['plans']}) or no longer whole")
        return None
    finally:
        revisit.unwind(depth)


def _build(aid, lat, lon, hm_zoom, q, cx, cy, size, out_dir, name, ter_name=None, fuel_pads=None, provisional=False,
           ground_at=(0.0, 0.0), seat_kept=None):
    """Build and write the block (heightmap PNG name in out_dir, its surface masks beside it, and the
    .ter ter_name if given). fuel_pads: the gas station pads around it (the server's: _take_pads). seat_kept: the
    "seatKept" of this block's last build in this session (its deck seat, _seat_note): taken as it is when nothing the
    ground is made of has changed since (blockcache.ground_guard), so a block built again for its paint alone (a gas
    station's pad) does not solve its bridges again (Fort Pitt with Revamped roads: 121-124 s of 127-129 s, the
    heights the same to the bit, 2026-12-27). Returns the info dict of earthd's make_heightmap (without seconds /
    zoom / base)."""
    _take_pads(fuel_pads)
    _pin_zoom(hm_zoom)
    started = time.time()       # (the server's "queue" stage: from its submit to here, wall clock across processes)
    t0 = time.perf_counter()
    g, chunks = _s.anchor(aid, lat, lon)
    anchor_s = time.perf_counter() - t0
    import roadsys
    missed0 = roadsys.MISSED[0]
    if provisional:             # (earthd.Server.make_provisional's ground: no road plans, tunnels, arches or sea floor)
        g, chunks = None, None
    frame = geodesy.EnuFrame(lat, lon)
    keep = {}
    grade_s = [0.0]
    part_s = {"dem": 0.0, "sea": 0.0, "tunnels": 0.0}  # (the rest of "heights": the stages' log, 2026-10-30)
    def elev(la, lo):
        xproc.check_cancel()        # (a chunk of the block's grid at a time: given up once a teleport leaves aid)
        t1 = time.perf_counter()
        z = _s.dem.sample(la, lo, hm_zoom)
        t2 = time.perf_counter()
        if provisional:
            part_s["dem"] += t2 - t1
            air = airports_of(_s)
            return _level_yards_of(_s, air.apply(la, lo, z) if air is not None else z, la, lo)
        z = ground(frame, la, lo, z, g)
        part_s["dem"] += t2 - t1
        part_s["sea"] += time.perf_counter() - t2
        if g is None:
            return z
        t1 = time.perf_counter()
        z = g.apply(la, lo, z, gradingmod.ROAD_LIFT)
        grade_s[0] += time.perf_counter() - t1
        return z
    import deckseat
    seat = tun = guard = None
    setting = blockcache.settings(g is not None, getattr(_s, "md", None), _s.widths, _s.surface,
                                  getattr(_s, "sea", None), _s.airports, getattr(_s, "lids", None))
    def ground_guard():
        return blockcache.ground_guard(_s.cache_dir, frame, hm_zoom, cx, cy, size, q, setting, getattr(_s, "md", None),
                                       _s.surface, _roads_cell)
    if ter_name is not None and getattr(_s, "md", None) is not None and not provisional and deckseat.active():
        seat_start = time.perf_counter()
        half = size * heightmap.SQUARE / 2
        box = (cx - half, cy - half, cx + half, cy + half)
        guard = ground_guard()
        if seat_kept is not None and guard is not None and seat_kept["guard"] == guard:
            seat = deckseat.Seat.again(frame, _roads_cell, q, box, seat_kept["seat"])
            part_s["seatKept"] = float(seat is not None)
        if seat is None:
            tun = tunnel_profiles(aid, frame, elev, g)
            seat = _seat_for(frame, _roads_cell, tun, elev, box, q)
        if seat is not None and seat.key is None:
            chunks = None  # This build alone consumes the stand-in ground and seat.
        part_s["seat"] = time.perf_counter() - seat_start
    bc = None
    if not provisional and ter_name is not None:     # (the disk's copy of a graded block: blockcache.py)
        t1 = time.perf_counter()
        bc = blockcache.begin(_s.cache_dir, frame, hm_zoom, cx, cy, size, q, setting,
                              getattr(_s, "md", None), _s.surface, chunks, seat)
        got = bc.hit(out_dir, name, ter_name, tuple(ground_at), _s.surface is not None) if bc is not None else None
        if bc is None:
            import revisit
            if revisit.stale_only():        # (an older version's block alone was asked for: none to be had)
                raise revisit.StaleMiss("block")
        if got is not None:
            got["stages"] = {"heights": 0.0, "anchor": anchor_s, "blockCache": time.perf_counter() - t1,
                             "newShare": 0.0}
            _seat_note(got, seat, guard, ground_guard)
            got["started"], got["finished"] = started, time.time()
            return got
    import roads as roadsmod
    t1 = time.perf_counter()
    plan_ahead(g, frame, cx, cy, size * heightmap.SQUARE / 2)
    if not provisional:
        sea_ahead(frame, cx, cy, size * heightmap.SQUARE / 2)
    plan_s = time.perf_counter() - t1
    gen = elev
    if ter_name is not None and getattr(_s, "md", None) is not None and not provisional:
        t1 = time.perf_counter()
        if tun is None:
            tun = tunnel_profiles(aid, frame, elev, g)
        part_s["tunnels"] += time.perf_counter() - t1
        half = size * heightmap.SQUARE / 2
        cell_fn = lambda key: _s.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")   # noqa: E731

        def gen(la, lo):        # the ground over the low arches raised over their vaults (roads.arch_raise)
            z = elev(la, lo)
            t1 = time.perf_counter()
            z = roadsmod.block_arch_raise(tun, cell_fn, frame, la, lo, z, (cx - half, cy - half, cx + half, cy + half),
                                          elev)
            part_s["arch"] = part_s.get("arch", 0.0) + time.perf_counter() - t1
            return z
    l0_st = {}                  # (a provisional block's L0 roads: its painted roads' corridors flattened, l0roads.py)
    def seat_post(u, keep_):
        t1 = time.perf_counter()
        half_ = size * heightmap.SQUARE / 2
        u = seat.apply_grid(u, heightmap.lattice_index(cx, size), heightmap.lattice_index(cy, size),
                            (cx - half_, cy - half_, cx + half_, cy + half_))
        part_s["seat"] += time.perf_counter() - t1
        return u

    def heights():
        info = heightmap.generate(frame, gen, os.path.join(out_dir, name), cx, cy, q=q, size=size, keep=keep,
                                  chunks=chunks, ground_at=tuple(ground_at),
                                  post=(l0roads.post_for(frame, _s.surface, cx, cy, size, l0_st) if provisional
                                        else seat_post if seat is not None else None),
                                  disk=bc.disk if bc is not None else None)
        stages = {"heights": time.perf_counter() - t0, "grading": grade_s[0], **part_s, "anchor": anchor_s, "plan": plan_s,
                  "newShare": float(keep.get("new_share", 1.0)), **l0_st}
        return info, stages

    def paint(idx, road_feats):
        if (natural.GROUND or natural.CLIFFS) and hasattr(_s.surface, "natural_land"):
            land = _s.surface.natural_land(keep["lat"], keep["lon"])   # (mapped rock, sand, ice ...: natural.py)
            if land:
                idx = surfacemod.paint_natural(idx, keep["lat"], keep["lon"], land)
        lots = _s.surface.lots(keep["lat"], keep["lon"]) if hasattr(_s.surface, "lots") else None
        if lots:                        # farmland under the carriageways (a field does not cover the asphalt)
            idx = surfacemod.paint_fields(idx, keep["lat"], keep["lon"], lots)
            idx = surfacemod.paint_grass(idx, keep["lat"], keep["lon"], lots)  # (PR #505's mapped lawns, Europe on)
            idx = surfacemod.paint_golf(idx, keep["lat"], keep["lon"], lots)   # (golf over it: courses win)
        if road_feats:
            before = idx
            idx = surfacemod.paint_roads(idx, keep["lat"], keep["lon"], road_feats, heightmap.SQUARE,
                                         _s.surface.urban, None if provisional else _s.widths, _open_tunnels(g, keep),
                                         quick=provisional, v3=(frame, _s.surface))
            if not (idx != before).any():   # (drawn roads over it, none painted: Discord's gravel mountain roads)
                import roads as roadsmod
                la0, la1 = float(np.min(keep["lat"])), float(np.max(keep["lat"]))
                lo0, lo1 = float(np.min(keep["lon"])), float(np.max(keep["lon"]))
                over = n_ground = 0             # (points of roads with a spec in it; of those, with ground parts)
                for f in road_feats:
                    if f is None or not len(f):
                        continue
                    specs = roadsmod.road_specs(f, _s.surface.urban, _s.widths)
                    for i in range(len(f)):
                        if specs[i] is None:
                            continue            # (paths, tracks ...: never painted)
                        ll = np.concatenate([np.asarray(r)[:, :2] for part in f.parts(i) for r in part])
                        n = int(((ll[:, 0] >= lo0) & (ll[:, 0] <= lo1) & (ll[:, 1] >= la0) & (ll[:, 1] <= la1)).sum())
                        over += n
                        n_ground += n if len(roadsmod.ground_parts(f, i)) else 0
                if over:
                    log.warning("block (%s, %s, %s): %d points of drawn roads in it (%d of them with ground parts) from "
                                "%d cells, none painted", aid, cx, cy, over, n_ground, len(road_feats))
        idx = surfacemod.paint_lots(idx, keep["lat"], keep["lon"], lots, _us_square_looks(frame)) if lots else idx
        if hasattr(_s.surface, "paint_ground_pads"):
            idx = _s.surface.paint_ground_pads(idx, keep["lat"], keep["lon"])
        return idx

    def holes(idx, info):
        return _tunnel_holes(aid, frame, elev, keep, cx, cy, idx, info, g)

    import fast
    fast.require(564, "terrain block build")
    sea = None if provisional else getattr(_s, "sea", None)
    if sea is not None and chunks is not None:
        sea = heightmap.WetGrid(sea, chunks, cx, cy, size, WATER_BED_M)
    info = fast._ef.build_block(heights, paint, None if provisional else holes, frame, (cx, cy), _s.surface,
                                sea, bc, g, keep, out_dir,
                                name, ter_name, heightmap.SQUARE, WATER_BED_M, True)
    if seat is not None and seat.key is None:
        info["seatComplete"] = False
    if not provisional:
        heights_whole(info, missed0, chunks, cx, cy, size)
        if bc is not None and bc.kept and info.get("seatComplete") is not False:
            _seat_note(info, seat, guard, ground_guard)
    else:
        info["provisional"] = True      # (told to the mod: terrain_message)
    info["started"], info["finished"] = started, time.time()
    return info


def _seat_note(info, seat, guard, ground_guard):
    """A whole block's deck seat put in its info ("seatKept", for _build's seat_kept) with the guard of what its ground
    was made of, taken before the seat was solved: only when it still holds now (a verdict or a map data version that
    came meanwhile may be in the seat or not)."""
    kept = seat.snapshot() if seat is not None and guard is not None else None
    if kept is not None and ground_guard() == guard:
        info["seatKept"] = {"guard": guard, "seat": kept}


def heights_whole(info, missed0, chunks, cx, cy, size):
    """A block's info once built, missed0: roadsys.MISSED when its build began. Ground made without all of its terrain
    targets (roadsys.missed: a read failed) is let go: its chunks leave the memory, where the next blocks at this
    anchor took them for good, and the block is built again later as one with a short deck seat is (seatComplete:
    earthd.Server._hm_done). Kept, a road lay at its old ground in front of its bridge, a wall of 1.2 m at Cincinnati
    (GitHub #1744), in one visit and not in the next."""
    import roadsys
    if roadsys.MISSED[0] == missed0:
        return info
    info["seatComplete"] = False
    info["heightsMissed"] = roadsys.MISSED[0] - missed0     # (why it is built again: earthd.Server.rebuild_why)
    if chunks is not None:
        chunks.drop([k for _ci, _cj, k in heightmap.block_chunks(cx, cy, size) or []])
    return info


def _chain_store(name, cls, elev, setup=None):
    """This process's roads.ChainStore `name` (one per purpose: every anchor's tiles share it), made on first use with
    elev (the physics ground: its values are the same whatever the anchor, the plans being the planning regions').
    BNE_ROADSHAPE=profile (P3b): the road bridges' stores take the plans' FIRST stage (_elev_stage1), whoever asks: the
    second stage is pinned from their solves (_profile_pins)."""
    import roads as roadsmod
    free = name == FREE_BRIDGES
    if _joint_built() and name in ("bridges", "nav_bridges") and elev is not None:
        elev = _elev_stage1
    elif free:
        pass        # (_profile_pins' airport-free bridges, Codex r4 #2: their first stage as given, _elev_stage1_free)
    elif _joint_built() and cls is roadsmod.BridgeProfiles:
        # (the far tiles' stores, on the raw ground: today's heights, no joint profile; they take the road tiles'
        # chains where solved, ChainView prefer)
        inner = setup

        def setup(p, inner=inner):
            p.PROFILE_OFF = True
            if inner is not None:
                inner(p)
    # The store's airport mode at its own boundary, whoever asks first (Codex r3 #4): a bridge store's ground airport-
    # aware (FREE_BRIDGES': airport-free, Codex r4 #2). A tunnel ChainStore's elev stays the terrain as given: it is its
    # views' read side (ChainView.elev: portal walls on the terrain, as earthd.Server.chain_view's); its region stores'
    # own ground (the bore fit, an end with no grading) is made airport-free by the setup (tunnel_profiles; Codex r2
    # #5), and on the late path below.
    tunnel = cls is roadsmod.TunnelProfiles
    if elev is not None and not tunnel:
        elev = airport_free(elev) if free else airport_aware(elev)
    ps = _st()          # (the server's own process too: _profile_pins under BNE_ROADSHAPE=profile)
    with ps.lock:
        stores = ps.__dict__.setdefault("chain_stores", {})
        got = stores.get(name)
        if got is None:
            got = stores[name] = roadsmod.ChainStore(
                cls, lambda key: ps.md.cell(key, layers=("roads",), kind="demand").layers.get("roads"), elev, setup)
        elif got.elev is None and elev is not None:     # (made as another's preferred one, reading only)
            got.elev = elev
            for st in list(got.stores.values()):
                st.elev = airport_free(elev) if tunnel else elev
        return got


def _pin_zoom(zoom):
    """(Kept for callers: the first stage's DEM zoom is the point's own, stage_zoom; Codex review of P3b: a process's
    first job choosing it made a chain's heights the worker's history's)"""


def stage_zoom(la):
    """The DEM zoom of the physics ground at latitudes la (an array: one zoom per point), as an anchor there takes its
    terrain's (earthd: dem.zoom_for(lat, 1.25, FINE_ZOOM)): a function of the place alone, whoever asks."""
    la = np.atleast_1d(np.asarray(la, np.float64))
    lo_z = demmod.zoom_for(float(np.abs(la).min()), 1.25, demmod.FINE_ZOOM) if la.size else demmod.FINE_ZOOM
    hi_z = demmod.zoom_for(float(np.abs(la).max()), 1.25, demmod.FINE_ZOOM) if la.size else demmod.FINE_ZOOM
    if lo_z == hi_z:
        return np.full(la.shape, lo_z, np.int64)
    return np.array([demmod.zoom_for(float(v), 1.25, demmod.FINE_ZOOM) for v in la], np.int64)


def sample_at_zoom(la, lo):
    """The DEM at each point's own stage_zoom (BNE_ROADSHAPE=profile's first stage and the probes reading it)."""
    la = np.asarray(la, np.float64)
    lo = np.asarray(lo, np.float64)
    zs = stage_zoom(la.ravel()).reshape(la.shape)
    out = np.zeros(la.shape, np.float64)
    dem = _st().dem
    for zm in sorted(set(zs.ravel().tolist())):
        m = zs == zm
        out[m] = np.asarray(dem.sample(la[m], lo[m], int(zm)), np.float64)
    return out


def _elev_stage1(la, lo):
    """BNE_ROADSHAPE=profile (P3b): the physics ground as the road tiles' elev, lifted under roads, graded by the plans'
    first stage alone (no approach pins): the bridge chains' solves read it, the pins are made from them. The DEM at
    each point's own zoom (stage_zoom). In the server's own process too (_st: its grading's PROFILE_PINS). Airport-
    aware whatever the thread's airport_free state (roadsys.pins_near takes it outside any chain store: Codex r3 #4)."""
    return _stage1(la, lo, False)


def _elev_stage1_free(la, lo):
    """_elev_stage1 with no airports whatever the thread's airport_free state: the first stage under an airport_free
    reader's second stage (a tunnel region store's bore fit, a long building's axis): FREE_BRIDGES' ground and
    roadsys.pins_near's today there (_profile_pins; Codex r4 #2)."""
    return _stage1(la, lo, True)


def _stage1(la, lo, free):
    was = getattr(_no_airports, "on", False)
    _no_airports.on = free
    try:
        z = sample_at_zoom(la, lo)
        g = _frame_grader(_PIN_FRAME) if _st().grading else None
        z = ground(None, la, lo, z, g)
        return g.apply(la, lo, z, gradingmod.ROAD_LIFT, pinned=False) if g is not None else z
    finally:
        _no_airports.on = was


_PIN_FRAME = geodesy.EnuFrame(0.0, 0.0)     # (any frame: a Grader's heights are its planners', anchor-free)
FREE_BRIDGES = "bridges_free"   # the bridge chain store of the pins asked inside airport_free with airports on
                                # (_profile_pins; in process only, as every chain store: no revisit kind)
PIN_PARTS_KEPT = 256        # cells whose bridge parts' end boxes are kept (_cell_bridge_parts)


def _cell_bridge_parts(key):
    """[(part key, feats, i, first point (lat, lon), box (lat0, lon0, lat1, lon1))] of map cell key's bridge parts,
    kept."""
    import roads as roadsmod
    import revisit
    st = _st()          # (the server's own process too: _profile_pins under BNE_ROADSHAPE=profile)
    memo = st.__dict__.setdefault("pin_parts", {})
    with st.lock:
        got = memo.get(str(key))
    if got is not None:
        return got
    out = []
    # (the read and what is made from it in a scope of its own, kept only when complete: a stand-in or fallback layer's
    # parts answer this call alone, its fault the caller's too, BridgeProfiles._cell_entries' rule; Codex review of P3b)
    with revisit.scope() as read:
        try:
            feats = st.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
        except netfetch.FetchError:
            # (a cell not at hand, offline or a slow first visit: graded without its chains' pins and not kept as
            # complete, as a road tile without a neighbour cell)
            revisit.fault()
            feats = None
        if feats is None:
            revisit.fault()
        else:
            out = _bridge_parts_of(feats)
    if not read.complete:
        return out
    with st.lock:
        if len(memo) >= PIN_PARTS_KEPT:
            memo.clear()
        memo[str(key)] = out
    return out


def _bridge_parts_of(feats):
    import roads as roadsmod
    out = []
    if len(feats):
        bp = roadsmod.BridgeProfiles
        bs = bp.specs_of(feats)
        for i in range(len(feats)):
            if bs[i] is None:
                continue
            for j, ring in roadsmod._keyed(bp.keys_of, bp.parts_of, feats, i):
                ring = np.asarray(ring, np.float64)
                # (the box of its two ends, P3c: the pins lie along approaches from deck ends, within
                # roadshape.PIN_REACH_M of one; a long viaduct passing near a block with both ends far brings none.
                # A copy clipped by its cell ends at the cell's edge: its real end is another cell's copy's end)
                e = ring[[0, -1]]
                out.append(((str(feats.ids[i]), j), feats, i, (float(ring[0, 1]), float(ring[0, 0])),
                            (float(e[:, 1].min()), float(e[:, 0].min()), float(e[:, 1].max()), float(e[:, 0].max()))))
    return out


def _joint_built():
    """Do the road bridges' decks take a joint profile built into them, its terrain targets the plans' second stage
    (BNE_ROADSHAPE=profile's P3b, or BNE_ROADSYS=heights: the road rewrite's M2)?"""
    import roadshape
    import roadsys
    return roadshape.PROFILE_BUILT or roadsys.HEIGHTS


def _roads_cell(key):
    """Map cell key's roads layer (the road profile squares' reads: the bridge stores' own cell function's; the server's
    own process's map data there, _st)."""
    return _st().md.cell(key, layers=("roads",), kind="demand").layers.get("roads")


def _profile_pins(planner, la0, lo0, la1, lo1, pad):
    """grading.PROFILE_PINS (BNE_ROADSHAPE=profile, P3b; BNE_ROADSYS=heights, M2): the approach pins of the bridge
    chains whose parts come within pad + roadshape.PIN_REACH_M of the box (heights: roadsys.pins_near), each chain solved (or taken) in this process's bridge
    store on the plans' first stage, the pins within pad of the box (roadshape.pins_near: sorted by content)."""
    import mapcells
    import roads as roadsmod
    import roadshape
    import roadsys
    # (Codex r4 #2: asked inside airport_free with airports on (a tunnel region store's bore fit, a long building's
    # axis), the pins come from the airport-free first stage, the chains solved in a store of their own (FREE_BRIDGES):
    # the "bridges" store's ground is airport-aware (Codex r3 #4) and its kept solves serve every other reader.
    # Airports off: the one "bridges" store, as dev's)
    free = getattr(_no_airports, "on", False) and getattr(_st(), "airports", None) is not None
    stage1 = _elev_stage1_free if free else _elev_stage1
    if roadsys.HEIGHTS and not roadshape.PROFILE_BUILT:
        # (BNE_ROADSYS=heights: the profile squares' terrain targets, by square: no chain is asked)
        try:
            return roadsys.pins_near(la0, lo0, la1, lo1, pad, _roads_cell, stage1)
        except (netfetch.FetchError, demmod.DemUnavailable):     # (short, not kept)
            import revisit
            revisit.fault()
            roadsys.missed()
            return []
    cs = _chain_store(FREE_BRIDGES if free else "bridges", roadsmod.BridgeProfiles, stage1, _bridge_setup)
    reach = pad + roadshape.PIN_REACH_M + 10.0
    dla = reach / 110574.0
    dlo = reach / (111320.0 * max(0.05, dmath.cos(math.radians(max(abs(la0), abs(la1))))))
    keys = mapcells.cells_for_bbox(la0 - dla, lo0 - dlo, la1 + dla, lo1 + dlo)
    by = {}
    seen = set()
    for key in sorted(keys, key=str):
        for k, feats, i, first, bb in _cell_bridge_parts(key):
            if k in seen or bb[2] < la0 - dla or bb[0] > la1 + dla or bb[3] < lo0 - dlo or bb[1] > lo1 + dlo:
                continue
            seen.add(k)
            st = cs.store_at(first[0], first[1])
            by.setdefault(st.region, (st, []))[1].append((k, feats, i))
    recs = {}
    for _r, (st, todo) in sorted(by.items()):
        try:
            st.parts_todo(todo)
        except netfetch.FetchError:     # (as above: short, not kept)
            import revisit
            revisit.fault()
        with st.lock:
            of = st.__dict__.get("profile_of", {})
            profs = st.__dict__.get("profiles", {})
            for k, _f, _i in todo:
                ck = of.get(k)
                if ck is not None and ck in profs:
                    recs.setdefault(str(ck), profs[ck])
    return roadshape.pins_near([recs[k] for k in sorted(recs)], la0, lo0, la1, lo1, pad)


def _bridge_setup(p):
    st = _st()          # (the server's own process too: _profile_pins under BNE_ROADSHAPE=profile)
    p.profile_bed_elev = getattr(getattr(st, "plan_store", None), "elev", None)
    sea = getattr(st, "sea", None)
    p.wet = sea.depth if sea is not None else None        # (decks clear the water: roads.water_clear)
    p.infra_fn = lambda key: st.md.cell(key, layers=("infrastructure",), kind="demand").layers.get(
        "infrastructure")                                   # (bridge:structure tags: bridgetypes)
    p.water_fn = lambda key: st.md.cell(key, layers=("water",), kind="demand").layers.get(
        "water")                                            # (the waterways a deck end crosses: roadshape's skew)


def _bridges(aid, frame, elev):
    """The anchor's view (roads.ChainView) of this process's bridge chains (deck heights of whole chains, each solved
    once whatever the anchor: roads.ChainStore)."""
    import roads as roadsmod
    view = roadsmod.ChainView(_chain_store("bridges", roadsmod.BridgeProfiles, elev, _bridge_setup), frame)
    if elev is not None and _joint_built():
        view.elev = elev        # (its ground: the caller's, the second stage, not its store's first: the abutments')
    return view


NAV_GRADED_M = 900.0        # m (Chebyshev) round the AI graph's centre where its ground is graded in full: the road tiles'
                            # reach (roads.SEND_M + a tile), whose cells they plan anyway; beyond, only planned cells


def _nav_bridge_setup(p):
    """_bridge_setup for the AI graph's own chains: it reads their lines and depths alone, never their piers and trusses
    (navgraph below)."""
    _bridge_setup(p)
    p.MEMBERS = False


def _nav_bridges(aid, frame, elev):
    """The AI graph's view of the bridge chains: the road tiles' decks where solved (one profile per chain), else its
    own chains' (elev grades only the planned cells)."""
    import roads as roadsmod
    return roadsmod.ChainView(_chain_store("nav_bridges", roadsmod.BridgeProfiles, elev, _nav_bridge_setup), frame,
                              prefer=_chain_store("bridges", roadsmod.BridgeProfiles, elev, _bridge_setup))


class _NavBand:
    """The AI graph's grader for grading.terrain_bumps: its road band past NAV_GRADED_M from the graph's centre (x, y)
    only from the cells planned already, as the graph's road lift (Grader.apply planned_only): with BNE_TERRAIN_BUMPS
    on, the band planned every cell of the graph's 2.2 km window (Codex review of PR #1407; that planning held a
    Windows PC's road processes for minutes, 2026-10-25)."""

    def __init__(self, g, frame, x, y):
        self.g, self.frame, self.x, self.y = g, frame, x, y

    def road_band(self, lat, lon, reach):
        lat = np.asarray(lat, np.float64).ravel()
        lon = np.asarray(lon, np.float64).ravel()
        e, n, _ = self.frame.geodetic_to_enu(lat, lon, 0.0)
        near = np.maximum(np.abs(np.asarray(e) - self.x), np.abs(np.asarray(n) - self.y)) <= NAV_GRADED_M
        out = np.zeros(lat.shape, bool)
        if near.any():
            out[near] = self.g.road_band(lat[near], lon[near], reach)
        if (~near).any():
            out[~near] = self.g.road_band(lat[~near], lon[~near], reach, planned_only=True)
        return out


def navgraph(aid, lat, lon, zoom, x, y, out_dir, vfs_dir, serial, left_hand, mph, rules):
    """earthd.Server.build_navgraph here (a road-tile process): the AI road graph around (x, y) written to out_dir;
    returns (vfs path, nodes, edges), in a road process (in the server's interpreter it cost 13 s of its CPU in a
    4-minute drive, 2026-10-20). Past NAV_GRADED_M the ground is graded only under cells planned already."""
    import navgraph as navgraphmod
    _pin_zoom(zoom)
    import mapcells
    g, _ = _s.anchor(aid, lat, lon)
    frame = geodesy.EnuFrame(lat, lon)
    w = navgraphmod.WINDOW_M + 200.0
    la, lo, _ = frame.enu_to_geodetic(np.array([x - w, x + w]), np.array([y - w, y + w]), 0.0)
    keys = mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max()))
    feats = [cd.layers.get("roads") for cd in mapcells.load_cells(_s.md, keys, ("roads",))]

    def elev(la_, lo_):         # the physics ground, lifted under roads (as the road tiles'); past their reach
        # (NAV_GRADED_M) only under cells planned already, the terrain bumps' road band too (_NavBand)
        z = ground(frame, la_, lo_, _s.dem.sample(la_, lo_, zoom), _NavBand(g, frame, x, y) if g is not None else None)
        if g is None:
            return z
        la_, lo_, z = np.asarray(la_, np.float64), np.asarray(lo_, np.float64), np.asarray(z, np.float64)
        e, n, _ = frame.geodetic_to_enu(la_.ravel(), lo_.ravel(), 0.0)
        near = np.maximum(np.abs(np.asarray(e) - x), np.abs(np.asarray(n) - y)).reshape(la_.shape) <= NAV_GRADED_M
        out = np.array(z, np.float64, copy=True)
        if near.any():
            out[near] = g.apply(la_[near], lo_[near], z[near], gradingmod.ROAD_LIFT)
        if (~near).any():
            out[~near] = g.apply(la_[~near], lo_[~near], z[~near], gradingmod.ROAD_LIFT, planned_only=True)
        return out
    decks = {}
    try:
        # (its own deck heights, on that ground: the road tiles' profiles plan every cell they touch, and the graph's
        # 2.2 km window planned ~50 cells, minutes of a road process on a Windows PC, 2026-10-25)
        bridges = _nav_bridges(aid, frame, elev)
        for fid, _spec, xy, z, _lon in bridges.parts(feats, (x - w, y - w, x + w, y + w)):
            decks.setdefault(fid, []).append((np.asarray(xy, np.float64)[:, :2], np.asarray(z, np.float64),
                                             bridges.depth_of(fid)))
    except Exception as e:          # no decks: the graph follows the ground under bridges
        log.debug("navgraph decks: %s: %s", type(e).__name__, e)
    tun, open_tun = {}, {}
    try:
        tun, open_tun = navgraphmod.tunnel_floors(tunnel_profiles(aid, frame, elev, g), feats,
                                               (x - w, y - w, x + w, y + w))
    except Exception as e:          # no tunnels: their stretches stay the minimap's only
        log.debug("navgraph tunnels: %s: %s", type(e).__name__, e)
    urban = _s.surface.urban if _s.surface is not None else None
    de_nodes = False                # (Germany's mapped nodes: its junction signs on, the graph's window in Germany)
    de_routes = ()                  # (and the cells' road_routes for the German junctions' ref ranks, as the tiles')
    if rules.get("de_junctions"):
        import designs
        de_nodes = designs.reads_here(True, frame, (x - w, y - w, x + w, y + w))
        if de_nodes:
            de_routes = _de_routes(_s.md, keys)
    nodes = secrossings.read(_s.md, frame, keys) if secrossings.wanted(rules.get("country"), de_nodes) else None
    graph = navgraphmod.build(frame, feats, elev, (x, y), urban, decks=decks, tunnels=tun, open_tunnels=open_tun, widths=_s.widths,
                              left_hand=left_hand,
                              mph=mph, signals=furniture.signals_for(_s.md, frame, keys), country=rules.get("country"),
                              priority=None if nodes is None else nodes["priority"],
                              de_on=bool(rules.get("de_junctions")), de_routes=de_routes)
    graph["rules"] = rules
    path = navgraphmod.write(out_dir, vfs_dir, aid, serial, graph)
    return path, len(graph["nodes"]), len(graph["edges"])


def terrain_patch(aid, lat, lon, zoom, box, path):
    """earthd.Server.build_terrain_patch here (road-tile pool): the collision patch of the ground over box under a
    collision island off the terrain block (terrainpatch.py), the block's own ground (graded, lifted under roads)."""
    import terrainpatch
    g, _ = _s.anchor(aid, lat, lon)
    frame = geodesy.EnuFrame(lat, lon)

    def elev(la, lo):
        z = ground(frame, la, lo, _s.dem.sample(la, lo, zoom), g)
        return g.apply(la, lo, z, gradingmod.ROAD_LIFT) if g is not None else z
    return terrainpatch.build(frame, elev, box, path)


def roads_tile(aid, lat, lon, zoom, tx, ty, out_dir, vfs_dir, sidewalks, lift, buildings=False, left_hand=False,
               mph=True, q=None, gas_stations=False, buried=0.0, lamp_region=None, country=None, pole_profile=None,
               de_junctions=False, towns_on=False, wear=None):
    """earthd.Server.build_roads_tile here (road-tile pool): the anchor's road tile (tx, ty) built and
    written; returns roads.write_tile's (vfs path, chunks) and its stations' pads (gasstations.tile_sites pads: the
    server keeps them for the ground's painters). In the server's process its Python made up
    ~80 % of the main process's busy threads (in-game profile 2026-10-13): the block photos and far
    textures waited for the GIL. A tile built in this anchor's place before comes from the revisit cache."""
    watch = _stack_watch(f"road tile {tx}_{ty}")
    try:
        return _roads_tile_cached(aid, lat, lon, zoom, tx, ty, out_dir, vfs_dir, sidewalks, lift, buildings,
                                  left_hand, mph, q, gas_stations, buried, lamp_region, country, pole_profile,
                                  de_junctions=de_junctions, towns_on=towns_on, wear=wear)
    finally:
        watch.cancel()


STACK_DUMP_S = float(os.environ.get("BNGE_STACK_DUMP_S", "") or 75.0)   # s before a slow tile's stacks go to the log


def signs_tile(aid, lat, lon, zoom, tx, ty, out_dir, vfs_dir, left_hand=False, mph=True, country=None, dirs=False,
               rsigns=False, dej=False, towns_on=False):
    """signstream.build_tile here: the highway signs of a road tile the mod has (from cody196's PR #363), in a road
    process: its map cells are warm there (and its town signs' towns: towns_on, the speed-limit signs then without
    Germany's general limits). Returns (vfs path of the sign tile's JSON, number of meshes)."""
    import revisit
    # (kept in the revisit cache, kind "signs", since 2026-11-13: a place visited again has its signs at once, and an
    # older generation's are shown with its block and road tiles, revisit.stale)
    src = getattr(_s.md, "highway_signs", None) if _s.md is not None else None
    if src is None:
        return _signs_tile(aid, lat, lon, zoom, tx, ty, out_dir, vfs_dir, left_hand, mph, country, dirs, rsigns, dej,
                           towns_on)
    import designs
    import signstream
    frame = geodesy.EnuFrame(lat, lon)
    route_snapshot = src.prepare_routes(frame, tx, ty) if signstream.uses_us_guides(frame, tx, ty) else None

    def build():
        return _signs_tile(aid, lat, lon, zoom, tx, ty, out_dir, vfs_dir, left_hand, mph, country, dirs, rsigns,
                           dej, towns_on, route_snapshot=route_snapshot)

    # (the run's route build not here yet: signs without it, or with last week's, are not kept)
    if not revisit.ON or getattr(_s, "cache_dir", None) is None or (route_snapshot is not None
                                                                    and route_snapshot.degraded):
        return build()
    reach = designs.tile_reach(roadsmod_tile_bbox(tx, ty))
    de = ()
    if dej:
        de = designs.cache_parts(True, frame, reach)
    import speedsigns
    if speedsigns.law_of(country):          # (the limits by law ask the border data: Belgium's, navgraph._be_kmh)
        import germany
        de = (*de, "law", germany.signature())
    try:
        sv = src.version(route_snapshot)
    except Exception:
        sv = (None, route_snapshot.digest) if route_snapshot is not None else None
    route_key = ()
    if route_snapshot is not None:
        import routefaces
        route_key = (("shields", routefaces.VERSION, routefaces.signature()),)      # (their art is data, not code)
    nvdb = ()
    if dirs and os.environ.get("BNE_NVDB_SIGNS") == "on":       # (Norway's surveyed name signs, PR #1623)
        import nvdb_signs
        try:
            nvdb = nvdb_signs.cache_parts(frame, roadsmod_tile_bbox(tx, ty))
        except Exception:       # (no border data: the builder leaves these signs out by itself, and the tile is not kept)
            return build()
    k = revisit.key("signs", *revisit.frame_parts(lat, lon), zoom, tx, ty, bool(left_hand), bool(mph),
                    country, bool(dirs), bool(rsigns), bool(dej), bool(towns_on), _md_versions(), repr(sv),
                    ("rules", _ground_rules()), *_radar_key(frame, reach), *de, *route_key, *nvdb)
    return _revisit_tile("signs", k, aid, tx, ty, out_dir, vfs_dir, f"signs_{aid}_{tx}_{ty}.json",
                         build, lambda res: {"n": int(res[1])}, lambda path, extra: (path, int(extra.get("n", 0))),
                         files_of=_vfs_files)


def _vfs_files(text, vfs_dir):
    """The names of every file of vfs_dir a tile's JSON names anywhere (a sign tile's shapes and its boards' faces)."""
    import re
    pre = vfs_dir.rstrip("/") + "/"
    return sorted({m for m in re.findall(r'"' + re.escape(pre) + r'([^"/]+)"', text)})


def _signs_tile(aid, lat, lon, zoom, tx, ty, out_dir, vfs_dir, left_hand=False, mph=True, country=None, dirs=False,
                rsigns=False, dej=False, towns_on=False, route_snapshot=None):
    """signs_tile's build."""
    import signstream
    g, _ = _s.anchor(aid, lat, lon)
    frame = geodesy.EnuFrame(lat, lon)

    def elev(la, lo):           # the graded ground, as the road tile's
        z = ground(frame, la, lo, _s.dem.sample(la, lo, zoom), g)
        return g.apply(la, lo, z, gradingmod.ROAD_LIFT) if g is not None else z
    towns = None
    if towns_on and _s.md is not None and _s.surface is not None:
        if getattr(_s, "towns", None) is None:
            _s.towns = townsignsmod.Towns(_s.md, _s.surface)
        import roads as roadsmod
        towns = _s.towns.town_state(frame, roadsmod.cells_of_tile(frame, tx, ty, TOWNS_MARGIN_M))
    return signstream.build_tile(_s.md, frame, aid, tx, ty, elev, out_dir, vfs_dir,
                                 _s.surface.urban if _s.surface is not None else None, _s.widths, left_hand, mph,
                                 country, dirs, rsigns, dej, towns, route_snapshot=route_snapshot)


def _stack_watch(what):
    """A timer that writes every thread's stack of this worker to the server log when what is still running after
    STACK_DUMP_S: where a hung road tile waits (the server's own stuck warning says only that it waits). One log record
    (stackdump: several workers dumping at once had interleaved unreadably)."""
    import stackdump
    return stackdump.watch(STACK_DUMP_S, f"{what} still building after {STACK_DUMP_S:.0f} s")


def _radar_key(frame, box):
    """PR #505's French speed cameras in the road tiles' revisit keys: their catalogue's digest while they are on
    (BNE_FR_ROADS), the drop side's estimated rails' version while they are on (BNE_DROP_RAILS) and the bridge
    railings' (BNE_BRIDGE_RAILINGS, with the border data: only for a tile whose reach `box` in `frame` meets Germany); nothing otherwise
    (the keys of every tile built without them unchanged)."""
    import radars
    sig = radars.signature()
    import droprails
    import bridgerailings
    return (() if sig is None else (sig,)) + droprails.key() + bridgerailings.key(frame, box)


def _roads_tile_cached(aid, lat, lon, zoom, tx, ty, out_dir, vfs_dir, sidewalks, lift, buildings, left_hand, mph, q,
                       gas_stations, buried, lamp_region, country=None, pole_profile=None, de_junctions=False, towns_on=False, wear=None):
    import nvdb_markings
    import revisit
    import roads as roadsmod      # (ROADS_IN_GROUND: a helper's per-client setting, init())
    import lod2roofs
    import threedmr
    from cliffsettings import SETTINGS as cliff_settings
    import designs
    de = ()                         # (the German junction signs on near Germany: the border data in use too)
    if de_junctions:
        de = designs.cache_parts(True, geodesy.EnuFrame(lat, lon), designs.tile_reach(roadsmod_tile_bbox(tx, ty)))
    seat = _tile_seat(aid, lat, lon, zoom, (tx, ty), q)
    lamps = _lamps_key(geodesy.EnuFrame(lat, lon), roadsmod_tile_bbox(tx, ty))

    def near_models():
        return _models_key(geodesy.EnuFrame(lat, lon), roadsmod_tile_bbox(tx, ty), os.path.dirname(out_dir), buildings)
    models = near_models()
    k = revisit.key("roads", *(() if seat is None else (seat.key,)), *revisit.frame_parts(lat, lon), zoom, tx, ty, bool(sidewalks), float(lift),
                    bool(buildings), bool(left_hand), bool(mph), None if q is None else float(q), bool(gas_stations),
                    lod2roofs.tile_versions(_md_versions(bool(buildings)), geodesy.EnuFrame(lat, lon),
                                            roadsmod_tile_bbox(tx, ty)), float(buried), lamp_region, country, *cliff_settings.cache_parts,
                    pole_profile, threedmr.FEATURE_VERSION, threedmr.local_signature(os.path.dirname(out_dir)), *_shops_key(buildings),
                    *_radar_key(geodesy.EnuFrame(lat, lon), designs.tile_reach(roadsmod_tile_bbox(tx, ty))),
                    bool(towns_on), roadwear.wear_key(wear, lat), bool(roadsmod.ROADS_IN_GROUND),
                    *_surf_tags(geodesy.EnuFrame(lat, lon), *roadsmod_tile_bbox(tx, ty)),
                    _nyc_key(geodesy.EnuFrame(lat, lon), roadsmod_tile_bbox(tx, ty)) if buildings else None,
                    ("rules", _ground_rules()),     # (policy R: its bridge chains read airport ground anywhere)
                    *lamps, *models,
                    bool(de_junctions), *de, *nvdb_markings.cache_parts(country),
                    *(_india_key(geodesy.EnuFrame(lat, lon), roadsmod_tile_bbox(tx, ty)) if buildings else ()),
                    *(threedmr.lod_cache_parts() if buildings else ()))
    wh = _where_enu(lat, lon, *roadsmod_tile_bbox(tx, ty),
                    sidewalks=bool(sidewalks), lift=float(lift), buildings=bool(buildings),
                    **cliff_settings.cache_options,
                    gas_stations=bool(gas_stations), de_junctions=bool(de_junctions), towns_on=bool(towns_on), road_wear=roadwear.tier_of(wear),
                    md=_md_versions(),
                    pole_profile=pole_profile)
    return _revisit_tile("roads", k, aid, tx, ty, out_dir, vfs_dir, f"roads_{aid}_{tx}_{ty}.json",
                         lambda: _roads_tile(aid, lat, lon, zoom, tx, ty, out_dir, vfs_dir, sidewalks, lift, buildings,
                                             left_hand, mph, q, gas_stations, buried, lamp_region, country, pole_profile,
                                             de_junctions=de_junctions, towns_on=towns_on, wear=wear, seat=seat),
                         lambda res: {"n": int(res[1]), "pads": [[sid, [[np.asarray(la).tolist(), np.asarray(lo).tolist()]
                                                                       for la, lo in rs]] for sid, rs in res[2]]},
                         lambda path, extra: (path, int(extra.get("n", 0)),
                                              [(sid, [(np.asarray(la), np.asarray(lo)) for la, lo in rs])
                                               for sid, rs in extra.get("pads", [])]), wh,
                         cacheable=seat is None or seat.cacheable,
                         same=lambda: (_lamps_key(geodesy.EnuFrame(lat, lon), roadsmod_tile_bbox(tx, ty)) == lamps
                                       and near_models() == models))


def _md_versions(buildings=False):
    """The map data's versions (revisit keys); buildings: with the building datasets' identities too (the tiles that
    draw buildings), exactly MapData.versions(buildings=True). One source for the key: a copy of its entries here had
    the road processes' geotile key and earthd.Server.geo_content_key part as soon as one side named a dataset the
    other did not (test_regional_geotiles, the review of PR #1577, 2026-12-19)."""
    md = getattr(_st(), "md", None)     # (the server's own process too: _square_disk)
    if md is None:
        return None
    return md.versions(buildings=True) if buildings else md.versions()


def _nyc_key(frame, box, cache_dir=None):
    """New York's shard datasets' identities (nycmassing's setbacks, nyctanks' tanks) for the key of a tile that draws
    buildings over ENU box (x0, y0, x1, y1) in frame: None far from the five boroughs (nycshards.identity_near: the key
    as before), else the builds this process froze ("none" before one is pinned, "off" when off). cache_dir: where
    their manifests are pinned (default the map data's: the Fetches' own)."""
    cd = cache_dir or getattr(_s.md, "cache_dir", None) if _s is not None else cache_dir
    if not cd:
        return None
    import nycshards
    x0, y0, x1, y1 = (float(v) for v in tuple(box)[:4])
    la, lo, _ = frame.enu_to_geodetic(np.array([x0, x1, x0, x1], np.float64), np.array([y0, y0, y1, y1], np.float64),
                                      0.0)
    # (cache_dir given: the main process's guess of a worker's key, earthd.Server.geo_content_key: never deciding the
    # build there, nor waiting for a manifest)
    return nycshards.identity_near(cd, float(np.min(la)), float(np.min(lo)), float(np.max(la)), float(np.max(lo)),
                                   peek=cache_dir is not None)


def _india_key(frame, box):
    """buildings.india_key: the border data in the key of a tile that may hold Indian houses, () elsewhere."""
    import buildings as buildingsmod
    return buildingsmod.india_key(frame, box)


def _lamps_key(frame, box, cache_dir=None):
    """() or ("hklamps", digest): Hong Kong's street lamp records (hklamps.revision) the tile over ENU box (x0, y0, x1,
    y1) in frame reads, in its key: nothing far from Hong Kong, with the lamps off or without a cache folder (the key as
    before). The records as they are on disk now: a build that waited for absent ones is not kept under the key made
    before them (_geo_content, _roads_tile_cached: the part asked again after the build). cache_dir: the folder,
    when it is not the map data's (the server's own guess of a worker's key, earthd.Server.geo_content_key)."""
    import worldprops
    cd = cache_dir or getattr(_s.md, "cache_dir", None) if _s is not None else cache_dir
    if not cd or not worldprops.MAPPED_LAMPS:
        return ()
    import hklamps
    pad = worldprops.LAMP_NEAR_M
    x0, y0, x1, y1 = (float(v) for v in tuple(box)[:4])
    la, lo, _ = frame.enu_to_geodetic(np.array([x0 - pad, x1 + pad, x0 - pad, x1 + pad], np.float64),
                                      np.array([y0 - pad, y0 - pad, y1 + pad, y1 + pad], np.float64), 0.0)
    return hklamps.revision(cd, float(np.min(la)), float(np.min(lo)), float(np.max(la)), float(np.max(lo)))


def _shops_key(buildings):
    """The made-up shop names' part of a road tile's key: they are painted on New Zealand's shops with the storefronts
    off too (buildings.shop_sign), from a data file that no code key covers."""
    import storeidentity
    return ("shops", storeidentity.CATALOG_DIGEST) if buildings else ()


def _models_key(frame, box, models_dir, buildings=True):
    """buildings.models_key for a tile that draws buildings, else ()."""
    if not buildings or not models_dir:
        return ()
    import buildings as buildingsmod
    return buildingsmod.models_key(frame, box, models_dir)


def _ground_rules():
    """This process's ground rules fingerprint (blockcache.ground_rules: what changes the ground and the roads built
    on it), in the key of every item that stands on that ground."""
    return blockcache.ground_rules(bool(getattr(_s, "grading", False)), getattr(_s, "md", None),
                                   getattr(_s, "widths", None), getattr(_s, "surface", None),
                                   getattr(_s, "sea", None), getattr(_s, "airports", None),
                                   getattr(_s, "lids", None))


AIRPORT_AREA_PAD_M = 250.0      # m round an item's box its airport area tag covers (content past the box's edge)


def _airport_area(lat, lon, x0, y0, x1, y1):
    """_airport_area_of this process's grader."""
    return _airport_area_of(getattr(_s, "airports", None), lat, lon, x0, y0, x1, y1)


def _airport_area_of(ag, lat, lon, x0, y0, x1, y1):
    """airportgrade.area_tags of the box x0..x1, y0..y1 (m) of anchor lat / lon grown by AIRPORT_AREA_PAD_M (its edges
    sampled): () with airports off or where no runway group's ground reaches, so the key stays as it was (review F5 on
    #1588 unit G: the items built on ground() but kept apart from the blocks name the airport ground they stand on)."""
    if ag is None:
        return ()
    import airportgrade
    p = AIRPORT_AREA_PAD_M
    t = np.linspace(0.0, 1.0, 9)
    xa, xb, ya, yb = x0 - p, x1 + p, y0 - p, y1 + p
    xs = np.concatenate([xa + (xb - xa) * t, xa + (xb - xa) * t, np.full(9, xa), np.full(9, xb)])
    ys = np.concatenate([np.full(9, ya), np.full(9, yb), ya + (yb - ya) * t, ya + (yb - ya) * t])
    la, lo, _ = geodesy.EnuFrame(lat, lon).enu_to_geodetic(xs, ys, np.zeros_like(xs))
    return airportgrade.area_tags(ag, la, lo)


def _airport_area_cell(z, x, y):
    """_airport_area_cell_of this process's grader."""
    return _airport_area_cell_of(getattr(_s, "airports", None), z, x, y)


def _airport_area_cell_of(ag, z, x, y):
    """_airport_area of a Web-Mercator tile z/x/y (a global far tile), grown by AIRPORT_AREA_PAD_M."""
    if ag is None:
        return ()
    import airportgrade
    import mapcells
    w, s, e, n = mapcells.CellKey(int(z), int(x), int(y)).bounds()
    dla = AIRPORT_AREA_PAD_M / 111000.0
    dlo = dla / max(dmath.cos(math.radians(min(89.0, max(abs(s), abs(n)) + dla))), 1e-6)
    return airportgrade.area_tags(ag, np.array([s - dla, n + dla]), np.array([w - dlo, e + dlo]))


def _surf_tags(frame, x0, y0, x1, y1):
    """() or (tag,): the photo's road surface verdicts this run uses over the box (frame's metres) and round it
    (roadsurf.area_tags): a cached road or far tile made with other road kinds is not this one."""
    import roadsurf
    if not roadsurf.ON:
        return ()
    la, lo, _ = frame.enu_to_geodetic(np.array([x0, x1], np.float64), np.array([y0, y1], np.float64), np.zeros(2))
    return roadsurf.area_tags(float(min(la)), float(min(lo)), float(max(la)), float(max(lo)))


def roadsmod_tile_bbox(tx, ty):
    """A road tile's square (anchor frame, m): roads.tile_bbox."""
    import roads as roadsmod
    return roadsmod.tile_bbox(tx, ty)


def _where_enu(lat, lon, x0, y0, x1, y1, **settings):
    """revisit.where of an item over the box x0..x1, y0..y1 (m) of anchor lat / lon, built with these settings (the
    names earthd.Server.world_signature gives); None when it cannot be had."""
    import revisit
    try:
        f = geodesy.EnuFrame(lat, lon)
        la, lo, _ = f.enu_to_geodetic(np.array([x0, x1, x0, x1], float), np.array([y0, y0, y1, y1], float),
                                      np.zeros(4))
        la, lo = np.asarray(la, float), np.asarray(lo, float)
        return revisit.where(lat, lon, la.min(), lo.min(), la.max(), lo.max(), revisit.sig(**settings))
    except Exception:
        return None


def _revisit_tile(kind, k, aid, tx, ty, out_dir, vfs_dir, name, build, extra_of, result_of, where=None, files_of=None,
                  cacheable=True, same=None):
    """A tile written to out_dir as name (a JSON pointing to its shapes in vfs_dir) from the revisit cache (key k), or
    built (build() -> its result) and kept there when complete (its revisit.scope clean). extra_of(result): JSON data
    kept with it; result_of(vfs path of name, that data): the result again on a hit. The session's names (vfs_dir, the
    anchor id) are taken out of the kept files and put back. same(): asked after the build, False when k no longer names
    what the build read (Hong Kong's lamp records came during it, _lamps_key): not kept."""
    import revisit
    mine = [(f"{vfs_dir}/", "@V@/"), (f"_{aid}_{tx}_{ty}", f"_@A@_{tx}_{ty}")]
    got = revisit.load(_s.cache_dir, kind, k)
    if got is not None:
        blobs, extra = got
        back = [(b, a) for a, b in reversed(mine)]
        for g, data in blobs.items():
            if g.endswith(".json"):
                data = revisit.swap(data.decode("utf-8"), back).encode("utf-8")
            _write_bytes(os.path.join(out_dir, revisit.swap(g, back)), data)
        return result_of(f"{vfs_dir}/{name}", extra or {})
    with revisit.scope() as f0:         # (this build's faults alone: revisit.scope)
        res = build()
    keep, until = f0.kept_until()      # (keep: nothing it read failed or was missing; until: an answer it read expires)
    if res is not None and revisit.ON and keep and cacheable and (same is None or same()):
        try:
            with open(os.path.join(out_dir, name), encoding="utf-8") as f:
                text = f.read()
            blobs = {revisit.swap(name, mine): revisit.swap(text, mine).encode("utf-8")}
            for n in (files_of or revisit.shapes_in)(text, vfs_dir):
                if n == name:
                    continue
                with open(os.path.join(out_dir, n), "rb") as f:
                    blobs[revisit.swap(n, mine)] = f.read()
            revisit.store(_s.cache_dir, kind, k, blobs, extra_of(res), where=where, until=until)
        except Exception as e:          # (not kept rather than no tile)
            log.debug("revisit: %s tile %d_%d not kept: %s: %s", kind, tx, ty, type(e).__name__, e)
    return res


def _publish_road_file(path, data, source=None):
    """Publish an already captured road file. Only consume private, generated files.
    A cache hit has no private source. Published paths can still be held by game slots."""
    if staging.REUSE:
        import stat
        try:
            old = os.lstat(path)
            if stat.S_ISREG(old.st_mode) and old.st_size == len(data):
                with open(path, "rb") as f:
                    if f.read(len(data) + 1) == data:
                        return
        except OSError:
            pass
        if staging.ADAPTIVE and isinstance(data, roadassets.Asset) and data.place(path):
            return
        if source is not None:
            try:
                st = os.lstat(source)
                if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size == len(data):
                    staging.replace(source, path)
                    return
            except OSError:
                pass  # cross-device scratch, Windows sharing violation, etc.
    _write_bytes(path, data)


def _write_bytes(path, data):
    """path written atomically (staging: the game sees only finished files)."""
    tmp = staging.tmp_for(path)
    with open(tmp, "wb") as f:
        f.write(data)
    staging.replace(tmp, path)


# Phase 0 of the origin-independent tiles (geotiles): a road tile's stages timed. "content" stages make what does not
# depend on the anchor but for its placement (buildings, decks, tunnels, walls, wires, rails, props, guardrails,
# parking, fuel, wells, sound); "skin" stages follow the anchor's 2 m lattice and height quantum (the draped road mesh,
# plazas, sidewalks / walk collision in write_tile); "shared" are the stores both read (grading plans, chain profiles).
TILE_STAGE_KIND = {"warm": "shared", "anchor": "shared", "profiles": "shared", "fuel": "content", "items": "content",
                   "build_tile": "content", "rails": "content", "airports": "content", "doors_park": "content",
                   "markings": "content", "guardrails": "content", "medians": "content", "mesh": "skin",
                   "plazas": "skin", "deck_mesh": "content", "tunnel_mesh": "content", "railways": "content",
                   "bld": "content", "powerlines": "content", "model_bridges": "skin", "write": "skin"}
_tile_stages = threading.local()


def last_tile_stages():
    """{stage: s} of the last road tile this thread built (_roads_tile; {} before one or on a revisit hit)."""
    return dict(getattr(_tile_stages, "last", {}))


def _stage_clock():
    """(stages {name: s}, mark(name)): this thread's road tile stage timers, started now (last_tile_stages)."""
    stages = _tile_stages.last = {}
    clock = [time.perf_counter()]

    def mark(name):
        t = time.perf_counter()
        stages[name] = stages.get(name, 0.0) + t - clock[0]
        clock[0] = t
        if xproc._cancelled():          # (a teleport left its place: _abandon_check)
            import pools
            raise pools.Abandoned()
    return stages, mark


ABANDONED_FILE = "abandoned_anchors.json"     # (earthd.Server.write_abandoned: the anchors a teleport left)
_abandoned_seen = {}            # path -> (mtime_ns, set of anchor ids)


def abandoned(out_dir, aid):
    """Did a teleport leave anchor aid (the server's ABANDONED_FILE in out_dir; read again when it changes)?"""
    p = os.path.join(out_dir, ABANDONED_FILE)
    try:
        m = os.stat(p).st_mtime_ns
    except OSError:
        return False
    got = _abandoned_seen.get(p)
    if got is None or got[0] != m:
        ids = _read_abandoned(p)
        if ids is None:         # (unreadable now: the list last read, the file read again next time)
            return got is not None and aid in got[1]
        got = _abandoned_seen[p] = (m, ids)
    return aid in got[1]


ABANDONED_READ_TRIES = 5        # a read the server's rename holds off (Windows: PermissionError) tried this often ...
ABANDONED_READ_WAIT_S = 0.002   # ... this long apart


def _read_abandoned(p):
    """The anchor ids in the file at p, or None: opened, read and closed at once (the server renames a new list over
    it: a long-open reader holds that off on Windows); a sharing violation tried again a few times."""
    for i in range(ABANDONED_READ_TRIES):
        try:
            with open(p, "rb") as f:
                data = f.read()
            return {int(v) for v in json.loads(data.decode("utf-8"))}
        except PermissionError:
            time.sleep(ABANDONED_READ_WAIT_S * (i + 1))
        except (OSError, ValueError, TypeError):
            return None
    return None


class _abandon_check:
    """While a job of anchor aid runs: its waits for other processes' road plans (xproc.once) and its stages
    (_stage_clock's mark) raise pools.Abandoned once a teleport leaves aid (the user, 2026-11-11: "stop generating
    the old city"; a running graded first block and road tiles of the city left took 22-27 s more of the workers)."""

    def __init__(self, out_dir, aid):
        self.out_dir, self.aid = out_dir, aid

    def __enter__(self):
        xproc.set_cancel(lambda: abandoned(self.out_dir, self.aid))

    def __exit__(self, *exc):
        xproc.set_cancel(None)
        return False


class _Parts:
    """What a road tile is built from and made of (_tile_parts): its chunks and their context, its sidewalk pieces,
    the meshes and rows of everything else."""


def _de_routes(md, keys):
    """The road_routes layers of the map cells keys, for the German junction signs' ref ranks (designs.context), read
    as dirsigns._route_rows reads them: a cell whose layer fails or is missing gives none (its roads rank by class)."""
    out = []
    for key in keys:
        try:
            layer = md.cell(key, layers=("road_routes",), kind="demand").layers.get("road_routes")
        except Exception as error:      # (the refs are optional: the junction signs go on by the roads' classes)
            log.debug("road routes of %s: %s", key, error)
            continue
        if layer is not None and len(layer):
            out.append(layer)
    return out


DEM_WARM_MARGIN_M = 250.0   # m round a road tile whose DEM tiles _dem_warm fetches ahead (its roads' overlap, props)
DEM_WARM_MAX = 64           # DEM tiles at most (a coarse zoom's tile covers the box anyway)
_dem_warm_ex = None


def _dem_warm(frame, box, zoom):
    """The DEM tiles of zoom under box (x0, y0, x1, y1 in frame, + DEM_WARM_MARGIN_M), fetched together in the
    background (dem.Dem.tiles: the samples that come for them wait on the same downloads). A fresh tile's buildings
    sampled their bases tile by tile, each a download in turn: 8.6 of a Bologna tile's 9.2 s of buildings, 2026-11-07."""
    global _dem_warm_ex
    import math
    m = DEM_WARM_MARGIN_M
    x0, y0, x1, y1 = box
    try:
        la, lo, _ = frame.enu_to_geodetic(np.array([x0 - m, x1 + m, x0 - m, x1 + m]),
                                          np.array([y0 - m, y0 - m, y1 + m, y1 + m]), 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        if np.abs(la).max() > 84.0 or float(lo.max() - lo.min()) > 180.0:
            return          # (the poles' DEM, the antimeridian: as before, on demand)
        n = 2 ** int(zoom)

        def col(x):
            return int(math.floor((x / 360.0 + 0.5) * n))

        def row(y):
            return int(math.floor((0.5 - dmath.asinh(dmath.tan(math.radians(y))) / (2 * math.pi)) * n))
        r0, r1 = max(0, row(float(la.max()))), min(n - 1, row(float(la.min())))
        keys = [(int(zoom), c % n, r) for r in range(r0, r1 + 1) for c in range(col(float(lo.min())), col(float(lo.max())) + 1)]
    except Exception as e:      # (never in the tile's way: its samples fetch what they need as before)
        log.debug("dem warm: %s: %s", type(e).__name__, e)
        return
    fetch = getattr(getattr(_s, "dem", None), "tiles", None)     # (a test's stand-in DEM may have none)
    if not keys or len(keys) > DEM_WARM_MAX or fetch is None:
        return
    if _dem_warm_ex is None:
        from concurrent.futures import ThreadPoolExecutor
        _dem_warm_ex = ThreadPoolExecutor(2, thread_name_prefix="dem-warm")
    _dem_warm_ex.submit(fetch, keys)


def _model_bridge_roads(frame, cells, cell_keys, load, ends, urban, left_hand, country):
    """The roads the tile's model bridges hand over to (buildings.bridge_approach_roads), with the map cells their
    approaches reach past the tile's own (cells, cell_keys; load: a further cell's roads). ({}, {}), and the tile not
    kept: the standard deck."""
    import buildings as buildingsmod
    import mapcells
    import revisit
    import threedmr
    try:
        if threedmr.bridge_approach_kernel() is None:
            revisit.fault()     # (the standard deck, not kept: made again with a module that has it)
            return {}, {}
        tips = [row for rows in ends.values() for row in rows]
        xy = np.asarray([row[:2] for row in tips])
        reach = threedmr.BRIDGE_APPROACH_MAX_M + max(row[2] for row in tips) / 2
        bound = tuple(np.r_[xy.min(axis=0) - reach, xy.max(axis=0) + reach])
        more = sorted(set(mapcells.cells_for_frame_box(frame, bound)) - set(cell_keys))
        return buildingsmod.bridge_approach_roads(frame, cells + [load(key) for key in more], ends, urban, _s.widths,
                                                  left_hand, country)
    except pools.Abandoned:
        raise
    except Exception:
        revisit.fault()
        log.warning("3dmr bridge approaches unavailable: the standard deck", exc_info=True)
        return {}, {}


@profile_step('Road tile assembly')
def _tile_parts(mark, frame, tile, zoom, g, buildings, left_hand, mph, gas_stations, buried, lamp_region, country,
                q, rkey, centre, skin_margin=0.0, walks_raw=None, cache_dir=None, out_dir=None, vfs_dir=None, pole_profile=None,
                de_junctions=False, towns_on=False, wear=None, seat=None):
    """A road tile's parts in frame: tile (tx, ty) of an anchor, or a geotiles.GeoBox (its own frame, no anchor in
    it). g: the frame's grading.Grader view (None: no grading); q: the height quantum the sidewalks' curbs are put on
    (None: the ground as it is: a geotile's content); rkey: the railways' ground cache key; centre (lat, lon): the
    place's (the brick pavement's region). skin_margin, walks_raw: roads.build_tile's (a geotile's skin pieces).
    out_dir, vfs_dir: where the town signs' faces are written (town_signs; None: no town signs)."""
    import parking as parkingmod
    import rails as railsmod
    import roadmesh as roadmeshmod
    import roads as roadsmod
    import poleprofiles
    import streetfront
    import pools
    tx, ty = (tile, None) if hasattr(tile, "box") else tile
    _pin_zoom(zoom)
    P = _Parts()
    # everything the tile will ask for, fetched at once (one after another, a fresh place's first tile took ~1 min)
    _s.md.warm(roadsmod.tile_needs(frame, tx, ty, buildings, _s.widths is not None,
                                   1 + seacarvemod.LINE_CELLS if _s.sea is not None else 0))
    if getattr(_s, "fra", None) is not None:       # (the US's level crossings' devices, alongside)
        _s.fra.prefetch(roadsmod.cells_of_tile(frame, tx, ty))
    if buildings:                                   # (the props' side sources, read while the tile is built)
        _s.md.side_prefetch(roadsmod.cells_of_tile(frame, tx, ty))
    _dem_warm(frame, roadsmod.tile_bbox(tx, ty), zoom)     # (its ground too: the buildings' bases waited on it)
    mark("warm")
    import standalonepaths
    standalone_enabled = buildings and standalonepaths.enabled()
    road_margin = roadsmod.NEAR_M if standalone_enabled else roadsmod.OVERLAP
    cell_keys = roadsmod.cells_of_tile(frame, tx, ty, 200 if poleprofiles.kit_enabled(pole_profile) else road_margin)
    import mapcells

    def road_cell(key):
        try:
            return _s.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
        except pools.Abandoned:
            raise
        except Exception:
            import revisit
            revisit.fault()
            return None

    try:
        cells = [cd.layers.get("roads") for cd in mapcells.load_cells(_s.md, cell_keys, ("roads",))]
    except pools.Abandoned:
        raise
    except Exception:
        import revisit
        revisit.fault()
        cells = [road_cell(k) for k in cell_keys]
    de_routes = ()
    if de_junctions:                # (the German junction signs' ref ranks: only near Germany)
        import designs
        if designs.near(frame, roadsmod.tile_bbox(tx, ty)):
            de_routes = _de_routes(_s.md, cell_keys)
    mark("anchor")

    import deckseat         # (the physics ground, lifted under roads: the very function the seat's inputs use)
    elev = deckseat.tile_elev(frame, _s.dem.sample, zoom, g, ground)
    bands = deckseat.ContentBands(frame, _roads_cell) if hasattr(tile, "box") and deckseat.active() else None
    if bands is not None and not bands.nearby:
        bands = None
    elev.content_bands = bands
    P.elev = elev
    bridges = _bridges(None, frame, elev)
    tunnels = tunnel_profiles(None, frame, elev, g)
    P.bridges, P.tunnels = bridges, tunnels
    mark("profiles")
    walks = []
    urban = _s.surface.urban if _s.surface is not None else None
    fuel, skip, fuel_cuts, fuel_pads, fuel_tried = [], frozenset(), [], [], []
    if gas_stations:                    # pumps and refuel areas; their canopy outlines left out of the buildings
        import gasstations              # (tried: which stations were laid out, for the station finder's map)
        fuel, skip = gasstations.tile_sites(frame, tx, ty, _s.md, elev, cuts=fuel_cuts, pads=fuel_pads,
                                            tried=fuel_tried)
    if buildings:                       # bus stations draw their own roofs: the sheds the map data makes of them are left out
        import busstations
        import busyard
        skip = frozenset(skip) | busstations.tile_skip(frame, tx, ty, _s.md)
        import railstations
        skip = skip | railstations.tile_skip(frame, tx, ty, _s.md)      # (and the railway stations' roofs over platforms)
        busyard.tile_pads(frame, tx, ty, _s.md, fuel_pads)      # ... and their yards painted in (earthd keeps them)
    mark("fuel")
    props = [] if buildings else None
    lines = [] if buildings else None
    wires = [] if buildings else None
    signs = [] if buildings and poleprofiles.kit_enabled(pole_profile) else None
    park = [] if buildings else None
    items = town = None
    _scene = (0, 0.0) if buildings else None
    wrows = []
    mapped_lamps = None
    path_parts = None
    _custom, _entries = [], []      # the 3dmr.eu / local models in the tile, their baked entries (roads.write_tile)
    _bridge_fps = []                # 3dmr model bridges over the tile: no procedural bridge under them
    _bridge_ends = {}
    _bridge_approaches = {}         # the road bridges' ends under them (buildings.bridge_road_ends)
    P.bridge_inputs, P.models = [], []      # (the skins' approaches, _write_bridge_skin; buildings.models_digest's rows)
    box = roadsmod.tile_bbox(tx, ty)
    frontage_country = streetfront.country_at_tile(frame, box) if buildings else None
    if frontage_country == "FR" and signs is None:
        signs = []
    side = roadsmod.tile_side(tx, ty)
    if buildings:
        import buildings as buildingsmod
        import nyctanks
        # (New York's measured rooftop tanks, asked for on a thread while the buildings are put together)
        # (its manifest pinned where the tile's key reads it: the map data's folder, blockworker._nyc_key)
        _tanks = nyctanks.Fetch(frame, box[0], box[1], box[2], box[3],
                                getattr(_s.md, "cache_dir", None) or cache_dir) if props is not None else None
        # (the tile's 3dmr.eu / local models, then the model bridges reaching it: before the props, whose ground waits
        # on the road plans; neither reads the props, decks, ground or buildings. The same requests in the same order
        # as when road_tile_items found them after the buildings: tq529 D1)
        _custom = buildingsmod.tile_models(frame, tx, ty, cache_dir)
        _solids = []                # (the other models reaching into the tile, baked here or next door)
        _bridge_fps = buildingsmod.bridge_footprints(     # (each laid onto its mapped bridge, baked there)
            frame, tx, ty, cache_dir, solids=_solids, reaching=P.models,
            cell_fn=lambda key: _s.md.cell(key, layers=("roads",), kind="demand").layers.get("roads"))
        mark("3dmr")
        # stock towers, containers, billboards and barns; a replaced barn's id is left out of the buildings
        try:
            import worldprops
            mapped_lamps = [] if worldprops.MAPPED_LAMPS else None     # (furniture.place draws them)
            wrows, barn_ids = worldprops.tile_props(frame, tx, ty, _s.md, elev, lamps=mapped_lamps,
                                                    spec_args=(urban, _s.widths, left_hand))
            skip = frozenset(skip) | frozenset(barn_ids)
        except Exception as ex:
            log.warning("world props: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
            wrows, mapped_lamps = [], None
        # (on the graded ground, the one the terrain is drawn with: on the raw elevation a building beside a road's
        # cutting stood over the cut; hashk014's PR #69)
        items, _custom = buildingsmod.road_tile_items(frame, tx, ty, _s.md, elev,
                                                      decks=_tile_decks(bridges, cells, tx, ty) + _tile_decks(tunnels, cells, tx, ty),
                                                      skip=skip, cache_dir=cache_dir, urban_fn=urban, widths=_s.widths,
                                                      left_hand=left_hand, custom=_custom)
        if bands:
            items = [item for item in items if not bands.intersects(item[0].ring + np.asarray(box[:2]), filled=True)]
            bridge_ids = {model for _, _, model in _bridge_fps}
            _custom = [c for c in _custom if c["id"] in bridge_ids or not bands.intersects(c["xy"])]
            _solids = [s for s in _solids if not bands.intersects(s[1])]
        _here = {c["id"] for c in _custom}      # (what stands under a model baked here: road_tile)
        items = buildingsmod.leave_out_under(items, [s for s in _solids if s[2] not in _here], box[0], box[1])
        _custom = buildingsmod.place_bridge_models(_custom, _bridge_fps)
        if any(m in {c["id"] for c in _custom} for _fp, _c, m in _bridge_fps):
            try:            # (the tile that bakes the model: where the mapped bridge meets the roads)
                _bridge_ends = buildingsmod.bridge_road_ends(
                    _bridge_fps, bridges, cells, frame,
                    lambda x, y: elev(*frame.enu_to_geodetic(x, y, np.zeros(len(x)))[:2]),
                    road_approaches=_bridge_approaches)
            except Exception as ex:
                log.warning("3dmr: mapped bridge ends: %s: %s", type(ex).__name__, ex)
        if wrows:
            props.extend(wrows)
        if props is not None:       # (New York's rooftop water tanks: the stock model, Forest rows; measured: nyctanks)
            props.extend(nyctanks.tile_rows(_tanks, frame, items, box[0], box[1]))
        _cover = buildingsmod.coverage(items, side)
        town = _cover < buildingsmod.POLES_COVERAGE
        # (the tile's buildings and their footprint share: the mod's scene complexity for anonymous performance
        # reports, perfsummary.lua; no place in them)
        _scene = (len(items), round(float(_cover), 3))
    mark("items")
    rwalls = []
    ctx = []
    sheet_marks = []            # (BNE_ROADSHAPE=sheet: the forks' nodes, deck_pads' skip: roads._sheet_marks)
    cell_fn = road_cell

    def drawn(la, lo):          # the block's ground: raised over the low arches as the terrain is (_make_heightmap)
        return roadsmod.block_arch_raise(tunnels, cell_fn, frame, la, lo, elev(la, lo),
                                         (box[0] - 8, box[1] - 8, box[2] + 8, box[3] + 8), elev)
    elev.seat = seat
    P.drawn = drawn
    cover = []                          # the ground carriageways for the decks' parapets (roadmesh.deck ground=)
    marks = []                          # stall lines along parking aisles (parking.finish_markings adds the lot polygons')
    near_roads = []                     # the ground carriageways near the tile (the median barriers': medians.tile_rows)
    near_cells = roadsmod.cells_of_tile(frame, tx, ty, SIGNALS_MARGIN_M)
    de_nodes = False                # (Germany's mapped nodes: its junction signs on, the junctions it decides reach
    if de_junctions:                # into Germany)
        import designs
        de_nodes = designs.reads_here(True, frame, designs.tile_reach(box, skin_margin))
    nodes = secrossings.tile_nodes(_s.md, frame, near_cells, country, de_nodes)
    import drivefeat                    # (the mapped driving features' inputs: None with every switch off)
    drive = drivefeat.tile_inputs(_s.md, frame, near_cells, nodes)
    clearance = [] if buildings else None      # (build_tile's RoadClearance, PR #629: the powerlines' too)
    roadside_jobs = []                  # sign placement after the rendered barriers and driveways
    drives = []
    mapped_drives = [] if frontage_country else None
    import euguardrails
    sign_obstacles=None
    if buildings and euguardrails.enabled():
        import signplacement
        sign_obstacles=signplacement.for_tile(frame,tx,ty,_s.md,items,skip)
    town_faces = {}                     # the town signs' faces the tile's props use (towns_on)
    towns = (town_signs(frame, tx, ty, out_dir, vfs_dir, town_faces)
             if towns_on and props is not None and out_dir is not None else None)
    import roadshape
    if roadshape.SHEET and roadshape.DEBUG:     # (v2 P2a: the cells' fork records beside the build, a debug aid only)
        roadshape.shadow_forks(cell_keys, cell_fn, _s.cache_dir)
    import lanegraph
    if lanegraph.SHADOW and lanegraph.DEBUG:    # (v3 S1: the cells' lane graphs beside the build, a debug aid only)
        lanegraph.shadow_lanes(cell_keys, cell_fn, _s.cache_dir)
    import roadsurf3
    v3 = None
    if roadsurf3.ON:
        cell_fn.lanes_md = _s.md        # (its home cells' lane graphs kept on disk too: roadsurf3.LANES_DISK)
        v3 = {"cell_fn": cell_fn, "signal_fn": lambda keys: furniture.signals_for(_s.md, frame, keys)}
    import nvdb_markings
    survey = nvdb_markings.Source(_s.md) if nvdb_markings.enabled(country) else None
    chunks = roadsmod.build_tile(frame, tx, ty, cells, elev, urban, walks=walks, deck_context=ctx, bridges=bridges, widths=_s.widths,
                                 survey_markings=survey,
                                 sign_obstacles=sign_obstacles, sheet_marks=sheet_marks,
                                 v3=v3,
                                 # (the stations' made-up driveways: no sidewalk across them; nor along a square's
                                 # street-side parking rows, streetparking.plaza_bay_cuts)
                                 walk_cuts=fuel_cuts + (streetparking.plaza_bay_cuts(frame, tx, ty, _s.md)
                                                        if walks is not None and _s.md is not None else []),
                                 props=props, lines=lines, wires=wires, town=town, park=park,
                                 left_hand=left_hand, mph=mph, buried=buried, lamp_region=lamp_region, country=country,
                                 structures=buildingsmod.centres(items, tx, ty) if items else (),
                                 tunnels=tunnels, walls=rwalls,
                                 ground=lambda x, y: roadmeshmod.drawn_ground(frame, drawn, np.c_[x, y], q),
                                 terrain_paint=getattr(_s, "surface", None) is not None, cover_out=cover, marks=marks,
                                 roads_out=near_roads, skin_margin=skin_margin, walks_raw=walks_raw,
                                 pole_profile=pole_profile, signs=signs, roadside_jobs=roadside_jobs,
                                 driveways_out=mapped_drives,
                                 signals=furniture.signals_for(_s.md, frame, near_cells), nodes=nodes, drive=drive,
                                 development=developmentmod.for_tile(_s.md, frame, tx, ty),
                                 clearance_out=clearance, towns=towns, de_on=de_junctions, de_routes=de_routes,
                                 # (the mapped utility poles mappedpoles.tile_poles draws: no guessed ones along them)
                                 mapped_poles=(mappedpoles.road_points(_s.md, frame, tx, ty, pole_profile)
                                               if props is not None else None),
                                 # (the mapped street lamps worldprops.tile_props made: no guessed ones along them)
                                 mapped_lamps=mapped_lamps,
                                 wear=wear if isinstance(wear, dict) else roadwear.tier_of(wear),
                                 cover_fn=getattr(getattr(_s, "surface", None), "classes", None))
    P.surface_short = bool(v3 and v3.get("short"))
    P.town_faces = town_faces
    mark("build_tile")
    import railways
    rail_cells = bands.rail_cells(cells) if bands else cells
    rcells = [road_cell(k) for k in roadsmod.cells_of_tile(frame, tx, ty, railways.REACH_M)]
    if bands:
        rcells = bands.rail_cells(rcells)
    rail_rec = rail_early = None    # (BNE_RAIL_ROAD_FIT: one record of the level crossings, the track made first from it,
    if railways.RAIL_ROAD_FIT:      # the decks here for the parts it drew)
        _rground = railways.point_ground(frame, elev, rkey)
        _rfar = railways.point_ground(frame, lambda la, lo: ground(frame, la, lo, _s.dem.sample(la, lo, zoom)),
                                      ("raw",) + tuple(rkey))
        _rbed = getattr(getattr(_s, "plan_store", None), "elev", None)
        rail_rec = railways.crossing_records(frame, tx, ty, rcells, _rground, far_ground=_rfar, load=road_cell,
                                             bed_elev=_rbed)
        rail_early_props = []
        rail_early = railways.tile_mesh(frame, tx, ty, rcells, _rground, far_ground=_rfar, return_decks=True,
                                        load=road_cell, bed_elev=_rbed, furniture=rail_early_props,
                                        under=((lambda xy: buildingsmod._under_bridges(_bridge_fps, xy))
                                               if _bridge_fps else None), records=rail_rec,
                                        streets=railways.drawn_streets(near_roads))
    chunks += railsmod.tile_chunks(frame, tx, ty, rail_cells, country, urban,      # railway and tram tracks on the ground
                                   records=rail_rec)
    mark("rails")
    if _s.airports is not None:         # runway markings, drawn by the road mesh like the lane lines
        chunks += _s.airports.tile_chunks(frame, tx, ty, elev, roadsmod.tile_bbox)
    mark("airports")
    x0, y0, _, _ = box
    if items is not None:               # front doors and shopfronts, driveways into the road mesh
        frontage_walks = walks if walks_raw is None else walks_raw
        city = frontage_country is None and streetfront.CITY_ON      # (city_frontage: a city's sidewalks to the walls)
        margin = streetfront.BUILT_FRONT_M + 2. if frontage_country else streetfront.CITY_FRONT_M + 2. if city else 2.
        rings = buildingsmod.near_rings(frame, tx, ty, _s.md, margin=margin, skip=skip)
        props[:] = furniture.off_buildings(props, rings)     # (no street tree in a house)
        if natural.TREES:               # (nor a made-up one by a mapped tree, natural.py)
            props[:] = natural.off_mapped(props, frame, tx, ty, _s.md, (furniture.G_STREET_TREE,))
        drive_rings = (buildingsmod.neighbour_drive_rings(frame, tx, ty, _s.md, skip)
                       if standalone_enabled and items else ())
        props.extend(buildingsmod.doors(items, lines, x0, y0, drives, drive_rings=drive_rings,
                                      infer_fences=frontage_country != "FR", bands=bands))
        props[:] = furniture.off_buildings(props, buildingsmod.verandah_rings(items, x0, y0),     # (no street
                                          (furniture.G_STREET_TREE,), 0.5)                  # tree under a verandah)
        props.extend(buildingsmod.toll_booth_rows(items, x0, y0))
        drives.extend(buildingsmod.garage_drives(items, lines, x0, y0))
        chunks += drives
        if drives and walks is not None and (roadsmod._sw_v2() or any(w.get("mapped_slab") for w in walks)):
            roadsmod.walk_drive_ranges(walks, drives)
            slabs = [walk for walk in walks if walk.get("mapped_slab")]
            if slabs and walks_raw is None:
                roadsmod.drape_walks(frame, elev, slabs,
                                     lambda x, y: roadmeshmod.drawn_ground(frame, drawn, np.c_[x, y], q))
            if walks_raw is not None:
                roadsmod.walk_drive_ranges(walks_raw, drives)
        park = parkingmod.clear_of(park, props, drives)
        park = parkingmod.tile_lot_spots(frame, tx, ty, _s.md, elev, items, park, separate_bays=bool(frontage_country))
        front_grass = [] if _s.surface is not None else None
        paving, spots = streetfront.finish(frame, tx, ty, _s.md, frontage_walks, rings, items, near_roads,
                                           mapped_drives, drives, lambda x, y: roadmeshmod.drawn_ground(
                                               frame, drawn, np.c_[x, y], q), frontage_country, left_hand,
                                           redrape=walks_raw is None, props=props, grass=front_grass, bands=bands)
        chunks += paving
        if city:        # (the sidewalks widened to the city's buildings: their slabs, raised, with collision)
            try:
                streetfront.city_frontage(frame, tx, ty, _s.md, frontage_walks, rings, items, near_roads,
                                          _cover >= streetfront.CITY_DENSE_COVER,
                                          z_at=lambda x, y: roadmeshmod.drawn_ground(frame, drawn, np.c_[x, y], q),
                                          redrape=walks_raw is None, drives=drives)
            except Exception as ex:         # (the sidewalks as they are)
                log.warning("city frontage: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        if frontage_country and front_grass is not None:
            key = tx.key if hasattr(tx, "key") else f"{frame.lat0:.8f}:{frame.lon0:.8f}:{tx}:{ty}"
            fuel_pads.extend(streetfront.pad_items(frame, box, key, paving, front_grass))
        park += spots
        park = parkingmod.clear_ways(park, near_roads)
        if fuel:
            import gasstations
            park = gasstations.clear_park(park, fuel)
        if park is not None:
            import busstationpark
            park = park + busstationpark.rows(frame, _s.md, box, elev)
        buildingsmod.brick_walks(walks, items, centre[0], centre[1], side)
        if walks_raw is not None:
            buildingsmod.brick_walks(walks_raw, items, centre[0], centre[1], side)
    if roadsmod._sw_v2():
        import townwalk
        frontage_walks = walks if walks_raw is None else walks_raw
        try:
            area = townwalk.paving(frame, (tx, ty), _s.md, frontage_walks, rings if items is not None else None, near_roads, drives,
                                   skin_margin, getattr(_s, "cache_dir", None), chunks)
        except (OSError, RuntimeError) as exc:
            log.debug("town paving inputs unavailable: %s", exc)
            area = None
        if area is not None:
            frontage_walks.append(area)
            if walks_raw is None:
                roadsmod.drape_walks(frame, elev, [area], ground=lambda x, y: roadmeshmod.drawn_ground(
                    frame, drawn, np.c_[x, y], q), beside=[w for w in walks if w is not area])
    mark("doors_park")
    chunks += parkingmod.finish_markings(frame, tx, ty, _s.md, elev, items, marks, separate_bays=bool(frontage_country))
    chunks += _bay_lines(frame, tx, ty, _s.md)
    chunks += _pitch_lines(frame, tx, ty, _s.md)
    mark("markings")
    if _bridge_fps:                 # (the model bridge is the road there: its deck slab, threedmr.write_bridge_deck)
        _n0 = len(chunks)
        chunks = buildingsmod.bridge_stub_chunks(_bridge_fps, chunks)
        ctx[:] = buildingsmod.bridge_stub_chunks(_bridge_fps, ctx)
        if props is not None:
            props[:] = buildingsmod.bridge_stub_props(_bridge_fps, props)
        log.info("3dmr: %d procedural bridge chunk(s) left out under model bridge(s) %s", _n0 - len(chunks),
                 [m for _fp, _c, m in _bridge_fps])
    # Share the bridge mesh's exact parapet geometry with the tile builder.
    # (the junction pads on the bridges round the tile: their decks' parapets stop at them; the tile draws its own:
    # roads.deck_pads)
    try:
        pad_parts = list(bridges.parts(cells, (box[0] - 40, box[1] - 40, box[2] + 40, box[3] + 40)))
        pad_parts = roadsmod.shifted_parts(pad_parts, roadsmod.deck_shift_fn(frame, cells, urban, _s.widths, left_hand))
        if _bridge_fps:
            pad_parts = buildingsmod.bridge_stub_parts(_bridge_fps, pad_parts)
        pads_near = roadsmod.deck_pads([(f, sp, xy, z) for f, sp, xy, z, _lon in pad_parts], near_roads, box,
                                       bridges._ground, own=False, skip=sheet_marks)
    except Exception as ex:
        log.warning("deck pads: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        pads_near = []
    if any(c.get("rs_face") for c in chunks):     # (BNE_ROADSYS=surface: the decks' junctions are the faces' zones)
        pads_near = []
    pads = [p for p in pads_near if roadsmod.box_owns(box, float(p[1][0]), float(p[1][1]))]
    import guardrails as guardrailsmod
    import bridgerailings
    import designs
    parapets = roadmeshmod.parapet_runs(chunks, ctx, ground=cover, pads=pads_near,
                                        per_bridge=bridgerailings.applies(frame, designs.tile_reach(box, skin_margin)))
    infra_fn = lambda key: _s.md.cell(key, layers=("infrastructure",), kind="demand").layers.get("infrastructure")
    low_parapet_decks = set()
    deck_parts = []                 # the bridges' parts near the tile (the median barriers' on joined decks too)
    guardrail_decks = []
    rail_decks = []                 # railways.tile_mesh fills these in below (fences.py stands walls on them)
    try:
        deck_parts = list(bridges.parts(cells, (box[0]-10, box[1]-10, box[2]+10, box[3]+10)))
        if _bridge_fps:
            deck_parts = buildingsmod.bridge_stub_parts(_bridge_fps, deck_parts)
        guardrail_decks = guardrailsmod.deck_lines(
            deck_parts, roadsmod.deck_shift_fn(frame, cells, urban, _s.widths, left_hand))
        guardrail_rows = guardrailsmod.forest_rows(frame, infra_fn, box, elev,
                                                   decks=guardrail_decks, parapets=parapets,
                                                   bridge_rails=roadmeshmod.BRIDGE_RAILS,
                                                   supported_decks_out=low_parapet_decks, roads=near_roads)
    except Exception as ex:
        log.warning("mapped guardrails: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        low_parapet_decks.clear()
        guardrail_rows = []
    mark("guardrails")
    import laneclear
    barrier_roads = near_roads          # (with the underpasses drawn at street level: the barriers open where one crosses)
    median_roads = near_roads           # (of those, not a divided road's own: no barrier is made along an underpass)
    if guardrail_rows or any(r[1].cls in ("motorway", "trunk") for r in near_roads):
        try:
            under = laneclear.street_tunnels(
                tunnels.open_parts(cells, (box[0] - 60, box[1] - 60, box[2] + 60, box[3] + 60)),
                lambda xy: _ground_at(frame, elev, xy), box)
            median_roads = near_roads + laneclear.crossing_median(under, country)
            barrier_roads = near_roads + under
        except Exception as ex:         # (a barrier may stand across an underpass then: the tile is not kept)
            import revisit
            revisit.fault()
            log.warning("street tunnels: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
    import medianbarriers
    barrier_mesh, barrier_chunks = medianbarriers.tile(_s.md, frame, tx, ty, elev, urban, _s.widths, left_hand)
    guardrail_rows = medianbarriers.mapped_rows(guardrail_rows, barrier_chunks)
    guardrail_rows = guardrail_rows + _median_rows(frame, median_roads, box, elev, left_hand, country, guardrail_rows,
                                                   tx, ty, deck_parts, barrier_chunks)
    guardrail_rows = guardrail_rows + _drop_rows(frame, near_roads, box, elev, guardrail_rows, tx, ty, guardrail_decks)
    wide = {}                           # (the wider cells' ways, both of these want the same)
    guardrail_rows = guardrail_rows + _motesfri_rows(frame, cell_fn, near_roads, box, elev, urban, _s.widths, left_hand,
                                                     country, guardrail_rows, tx, ty, chunks, wide)
    guardrail_rows = guardrail_rows + _kantstolpe_rows(frame, near_roads, box, elev, country, guardrail_rows, tx, ty)
    # (nothing solid in a lane: every barrier here, the lamps and gates below)
    lane_ways = laneclear.ways(barrier_roads, deck_parts) if laneclear.available() else None
    guardrail_rows, _in_lanes = laneclear.clear_barriers(guardrail_rows, lane_ways)
    guardrail_rows = guardrail_rows + _sign_rows(frame, cell_fn, near_roads, nodes, box, elev, urban, _s.widths, left_hand,
                                                 country, tx, ty, wide)
    mark("medians")
    for finish in roadside_jobs:
        finish(guardrail_rows, [(np.asarray(ch['n']), ch['w'] / 2) for ch in drives if 'n' in ch and 'w' in ch])
    mark("roadside_signs")
    _piers, _beams = bridges.piers_in(box), bridges.beams_in(box)
    if _bridge_fps:
        _piers, _beams = buildingsmod.bridge_stub_piers(_bridge_fps, _piers, _beams)
    P.dmesh = roadmeshmod.deck(chunks, (x0, y0, 0.0), _piers, ctx, _beams, ground=cover,
                               parapets=parapets, low_parapet_decks=low_parapet_decks, pads=pads,
                               railing_decks=bridgerailings.railing_decks(
                                   frame, parapets, low_parapet_decks,
                                   towns=lambda runs: bridgerailings.tile_towns(
                                       frame, runs, cell_fn,
                                       lambda f: roadsmod.road_specs(f, urban, _s.widths, left_hand))))
    mark("deck_mesh")
    import fences
    import barriers
    # (PR #1129's mapped fences, walls and hedges, off by default: before the stone walls, whose sources it may own)
    bounds = barriers.for_tile(frame, tx, ty, _s.md, infra_fn, box, elev, lines, props, near_roads, frontage_country)
    try:                            # the mapped stone walls (GitHub #938), in the retaining walls' stone
        rwalls = rwalls + fences.stone_walls(frame, infra_fn, box, elev, roads=near_roads,
                                             exclude_fids=bounds.wall_ids)
    except Exception as ex:
        log.warning("stone walls: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
    P.tmesh = roadmeshmod.tunnel(chunks, (x0, y0, 0.0), rwalls, ctx)
    mark("tunnel_mesh")
    P.boundary_meshes = bounds.meshes
    P.hedge_props = bounds.hedges
    from cliffsettings import SETTINGS as cliff_settings
    P.cliff = None
    if cliff_settings.enabled:
        import cliffrocks
        P.cliff = cliffrocks.tile_mesh(
            frame, box, drawn, _s.surface, cells, _s.widths, cache_dir=_s.cache_dir,
            source_elev=lambda la, lo: ground(frame, la, lo, _s.dem.sample(la, lo, zoom)),
            settings=cliff_settings, defer_strips=hasattr(tile, "box"))
        mark("cliffs")
    if cliff_settings.projected and hasattr(tile, "box"):
        import sheerrock
        waiting, photo_until = [], []
        P.sheer = sheerrock.tile_mesh(tile, _s.dem, zoom, _s.surface, cells, _s.widths, _s.cache_dir, waiting,
                                      photo_until)
        P.photo_until = min(photo_until, default=None)  # (no photo there: the content's end alone, not the skin's)
        P.photo_faults = len(waiting)   # (its photo not on disk yet: not kept, the rest whole, as the picnic cells)
    rground = railways.point_ground(frame, elev, rkey)
    fra_kits = None                 # (the US: the FRA inventory's gates and lamps, else the road classes')
    if getattr(_s, "fra", None) is not None:
        try:
            fra_kits = _s.fra.kits(frame, roadsmod.cells_of_tile(frame, tx, ty))
        except Exception as e:
            log.debug("fra kits: %s: %s", type(e).__name__, e)
    rr_kits = railways.crossing_props(frame, tx, ty, rcells, rground, left_hand, fra_kits, country, urban,
                                      _s.widths)   # level crossings
    if rr_kits:
        props = (props or []) + rr_kits
    import catenary
    if catenary.ENABLED and wires is not None:      # masts and wires along the electrified lines (BNE_CATENARY)
        try:
            # (the graded ground only near the tile, as the track's mesh reads it: the masts' spans reach 130 m out, and
            # asking the graded ground there made the grader plan every cell round the tile first)
            c_ground = railways._mixed(rground, railways.point_ground(
                frame, lambda la, lo: ground(frame, la, lo, _s.dem.sample(la, lo, zoom)), ("raw",) + tuple(rkey)),
                roadsmod.tile_bbox(tx, ty))
            _bx, _by = roadsmod.tile_bbox(tx, ty)[:2]
            c_rows, c_wires = catenary.build(frame, tx, ty, rcells, c_ground,
                                             [np.asarray(sp.ring, np.float64) + [_bx, _by] for sp, _g0, _g1 in (items or [])], country)
            if c_rows:
                props = (props or []) + c_rows
            wires.extend(c_wires)
        except Exception as e:
            log.debug("catenary: %s: %s", type(e).__name__, e)
    rail_props = []                 # (buffer stops and the walk signs at footway crossings: railways.tile_mesh's furniture)
    if rail_early is not None:      # (made above, before the decks: BNE_RAIL_ROAD_FIT)
        (P.rmesh, rail_decks), rail_props = rail_early, rail_early_props
    else:
        P.rmesh, rail_decks = railways.tile_mesh(frame, tx, ty, rcells, rground,
                                   far_ground=railways.point_ground(
                                       frame, lambda la, lo: ground(frame, la, lo, _s.dem.sample(la, lo, zoom)),
                                       ("raw",) + tuple(rkey)),
                                   return_decks=True, load=road_cell,
                                   bed_elev=getattr(getattr(_s, "plan_store", None), "elev", None), furniture=rail_props,
                                   under=((lambda xy: buildingsmod._under_bridges(_bridge_fps, xy))
                                          if _bridge_fps else None), records=rail_rec,
                                   streets=railways.drawn_streets(near_roads))
    if rail_props:
        props = (props or []) + rail_props
    mark("railways")
    bld = None
    garage_sound = ()
    oil_wells = []
    if buildings:
        import buildings as buildingsmod
        import oilwells
        _radii = []
        if _custom and out_dir and vfs_dir:
            approaches, approach_paint = {}, {}
            if _bridge_approaches and hasattr(tile, "box"):     # (an anchor's own tile has no skin: the whole deck)
                approaches, approach_paint = _model_bridge_roads(frame, cells, cell_keys, road_cell, _bridge_approaches,
                                                                 urban, left_hand, country)
            _entries, _radii, _boxes = buildingsmod.custom_models(frame, _custom, elev, out_dir, vfs_dir,
                                                                  road_ends=_bridge_ends, items=items,
                                                                  origin=(x0, y0),
                                                                  roads=buildingsmod.model_roads(
                                                                      frame, _s.md, elev, urban, _s.widths, left_hand),
                                                                  road_approaches=approaches,
                                                                  approach_paint=approach_paint,
                                                                  bridge_inputs=P.bridge_inputs)
        bld, _entries = buildingsmod.road_tile(frame, tx, ty, _s.md, elev, None, None, items, custom=_custom,
                                               out_dir=out_dir, vfs_dir=vfs_dir, entries=_entries, radii=_radii,
                                               solids=_solids)
        mark("bld")
        garage_sound = buildingsmod.garage_sound_boxes(items, *box[:2], roadsmod.SOUND_GARAGE)
        oil_wells = oilwells.tile_wells(frame, tx, ty, elev)     # (the mod's pump jacks)
        import powerlines
        # high-voltage towers and conductors, on the ground as the DEM has it: graded heights at towers up to a span
        # past the tile planned the grading of 12 more map cells per road tile (16 cells planned, 40 roads cells read
        # for one Szeged tile against 1.6.3's 4 and 16; the grading only moves ground near roads, which towers keep off)
        def tower_ground(la, lo):
            return ground(frame, la, lo, _s.dem.sample(la, lo, zoom))
        tower_ground.content_bands = bands
        powerlines.tile_lines(frame, tx, ty, _s.md, tower_ground, props, wires, clearance=clearance[0] if clearance else None)
        mappedpoles.tile_poles(frame, tx, ty, _s.md, elev, props, wires, pole_profile, urban,
                               clearance=clearance[0] if clearance else None)
        import fences
        try:
            props.extend(fences.rows(frame, infra_fn, box, elev, decks=[{"n": np.column_stack((xy, z)), "w": spec.width}
                                                                        for _f, spec, xy, z, _l in deck_parts] + rail_decks,
                                     roads=near_roads, french=frontage_country == "FR", gate_clearance=bounds.clearance,
                                 french_data=bounds.french))
        except Exception as ex:
            log.warning("fences: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        import picnic
        land_fn = lambda key: _s.md.cell(key, layers=("land_use",), kind="demand").layers.get("land_use")
        bld_fn = lambda key: _s.md.cell(key, layers=("buildings",), kind="demand").layers.get("buildings")
        osm, pend = getattr(_s.md, "picnic_osm", None), []
        try:
            props.extend(picnic.rows(frame, infra_fn, land_fn, box, elev, picnic.osm_fn(osm, pend), bld_fn))
        except Exception as ex:
            log.warning("picnic: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        import localpoi
        if localpoi.enabled():
            try:
                props.extend(localpoi.rows(
                    frame, infra_fn, land_fn, box, elev, picnic.osm_fn(osm, pend), bld_fn,
                    clearance=clearance[0] if clearance else None, country=country,
                    roads_fn=lambda key: _s.md.cell(key, layers=("roads",), kind="demand").layers.get("roads"),
                    urban=urban, widths=_s.widths, left_hand=left_hand))
            except Exception as ex:
                log.warning("local pois: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        P.picnic_faults = picnic.pending_fault(pend)    # (cells still being read: not kept, tq532)
        import busfurniture
        import shelters
        try:                            # (not under a bus station's roof, nor in its bays: it has its own)
            props.extend(busfurniture.clear_of_stations(shelters.rows(frame, infra_fn, box, elev, near_roads, lambda k: _s.md.cell(
                k, layers=("roads",), kind="demand").layers.get("roads"), country=country), frame, _s.md, box))
        except Exception as ex:
            log.warning("shelters: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        import fast
        import areaprops as places
        try:           # (mapped benches, bins, hydrants ...: furniture.place's guessed ones give way to them)
            mapped = {}
            srows = places.street_rows(frame, box, _s.md, elev, near_roads, country, mapped_out=mapped)
            props[:] = places.drop_inferred(props, mapped)
            props.extend(srows)
        except fast.NativeMissing:
            raise
        except Exception as ex:
            log.warning("street furniture: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        if drive is not None and drive.get("nodes"):    # (BNE_RAIL_PROPS: the mapped railway signals, points)
            try:
                import drivefeat
                if drivefeat.RAIL_PROPS:
                    rcells = [cell_fn(k) for k in near_cells]
                    props.extend(drivefeat.rail_rows(frame, box, drive["nodes"], drivefeat.rail_lines_of(frame, rcells),
                                                     elev, left_running=bool(left_hand)))
            except fast.NativeMissing:
                raise
            except Exception as ex:
                log.warning("rail props: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        if drive is not None and drive.get("infra"):    # (BNE_ROAD_BARRIERS: the mapped gates, bollards ...)
            try:
                import drivefeat
                rcells = [cell_fn(k) for k in near_cells]
                props.extend(drivefeat.barrier_rows(frame, box, drive["infra"], near_roads, elev,
                                                    drivefeat.routed_of(rcells)))
            except fast.NativeMissing:
                raise
            except Exception as ex:
                log.warning("road barriers: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        try:           # (tall buildings' obstruction lights, long tunnels' jet fans)
            props.extend(places.warning_rows(items, x0, y0))
            props.extend(places.tunnel_fan_rows(chunks))
        except fast.NativeMissing:
            raise
        except Exception as ex:
            log.warning("lights and fans: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        try:           # (solar farms, container terminals, marinas, trailer parks, construction sites)
            props.extend(places.tile_rows(frame, box, _s.md, elev, near_roads, country,
                                          clearance=clearance[0] if clearance else None))
            props[:] = places.clear_of_tubes(props, chunks, box)     # (none stands in a tunnel's lanes)
        except fast.NativeMissing:
            raise
        except Exception as ex:
            log.warning("places: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        try:
            props[:] = busfurniture.drop_stock_lamps(props, frame, _s.md, box, wires)     # (the station lights its own ground)
            props.extend(busfurniture.rows(frame, _s.md, box, elev,
                                          poleprofiles.lamp_country_selector(pole_profile, frame), props))    # benches, bins, lamps at the bus stations
        except Exception as ex:
            log.warning("bus station furniture: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        try:
            import railstationprops
            props.extend(railstationprops.rows(frame, _s.md, box, elev, poleprofiles.lamp_country_selector(pole_profile, frame)))
        except Exception as ex:
            log.warning("rail station furniture: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        import industry
        garage_sound = (garage_sound + industry.refinery_sound_rows(frame, tx, ty, _s.md, elev)
                        + industry.power_plant_sound_rows(frame, tx, ty, _s.md, elev))
        mark("powerlines")
    import windturbines
    turbine_rows = windturbines.tile_turbines(
        frame, tx, ty, elev, windturbines.worldcover_built_fn(_s.md) if getattr(_s, "md", None) is not None else None)
    if getattr(_s, "md", None) is not None:
        import golf
        try:
            land_fn = lambda key: _s.md.cell(key, layers=("land_use",), kind="demand").layers.get("land_use")
            flag_rows = golf.rows(frame, land_fn, box, elev)
            if flag_rows:
                props = (props or []) + flag_rows
        except Exception as ex:
            log.warning("golf: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
    import radars                   # (PR #505's French speed cameras: BNE_FR_ROADS)
    radar_props, P.speed_traps = radars.tile_rows(frame, box, _s.md, elev, _s.widths, urban)
    if radar_props:
        props = (props or []) + radar_props
    if items is not None and standalone_enabled:
        import pathlayout
        import pedestrianlighting
        layout = pathlayout.parts(frame, box, cells, urban, _s.widths)
        path_parts = standalonepaths.surface_parts(layout)
        props.extend(pedestrianlighting.tile_rows(layout, cells, frame, box, _s.md, drawn,
            props, mapped_lamps, rings, clearance[0] if clearance else None, near_roads,
            poleprofiles.lamp_country_selector(pole_profile, frame)))
    import racedig                  # (BNE_RACEWAY_DIG: no prop, pole or wire end on a racetrack's band)
    racedig.tile_clear(frame, cells, props, wires, elev, _s.md)
    props, _moved, _dropped = laneclear.clear_posts(props, lane_ways, rground, laneclear.corners(walks))
    P.signs = signs
    P.chunks, P.ctx, P.walks, P.box, P.origin = chunks, ctx, walks, box, (x0, y0, 0.0)
    P.custom, P.custom_entries = _custom, _entries
    if bands:
        # Wired supports have already been decided with the unowned conductor context.
        racedig.clear_assemblies(props, None, bands.points, keep=bands.kept_supports)
        if park:
            park = [r for r, hit in zip(park, bands.points([r[:2] for r in park], 2.5)) if not hit]
        if oil_wells:
            oil_wells = [r for r, hit in zip(oil_wells, bands.points([r[:2] for r in oil_wells])) if not hit]
        if turbine_rows:
            turbine_rows = [r for r, hit in zip(turbine_rows, bands.points([(r["x"], r["y"]) for r in turbine_rows])) if not hit]
    props = standalonepaths.finish_props(props, frame, box, cells, urban, _s.widths, path_parts=path_parts)
    P.bld, P.props, P.wires, P.park, P.fuel, P.fuel_pads = bld, props, wires, park, fuel, fuel_pads
    P.fuel_tried = fuel_tried
    P.guardrail_rows, P.garage_sound, P.wells = guardrail_rows, garage_sound, oil_wells
    P.barrier_mesh, P.barrier_chunks = barrier_mesh, barrier_chunks     # (PR #471's median barriers)
    P.bus_col = _station_collision(frame, box, elev, getattr(_s, "md", None)) if buildings else None
    if bands is not None and bands.short:
        P.surface_short = True  # Later skins also consume the provisional rail and tram chunks.
    P.turbines = turbine_rows
    P.scene = _scene
    return P


def _roads_tile(aid, lat, lon, zoom, tx, ty, out_dir, vfs_dir, sidewalks, lift, buildings, left_hand, mph, q,
                gas_stations, buried=0.0, lamp_region=None, country=None, pole_profile=None, de_junctions=False, towns_on=False, wear=None, seat=None):
    """An anchor's road tile (tx, ty) built and written (the anchor tiles: --geo-tiles off, an older mod)."""
    import roadmesh as roadmeshmod
    import roads as roadsmod
    _stages, mark = _stage_clock()
    frame = geodesy.EnuFrame(lat, lon)
    g, _ = _s.anchor(aid, lat, lon)
    with _covered():
        P = _tile_parts(mark, frame, (tx, ty), zoom, g, buildings, left_hand, mph, gas_stations, buried, lamp_region,
                        country, q, (aid, lat, lon), (lat, lon),
                        pole_profile=pole_profile, cache_dir=os.path.dirname(out_dir), out_dir=out_dir, vfs_dir=vfs_dir,
                        de_junctions=de_junctions, towns_on=towns_on, wear=wear, seat=seat)
    openings = roadsmod.mouth_openings(P.tunnels, _road_cell, frame, P.drawn, P.box, heightmap.SQUARE, q)
    mesh = roadmeshmod.build(frame, P.chunks, P.elev, P.origin, lift, clip=P.box, follow=True, q=q, drawn=P.drawn,
                             context=P.ctx, openings=openings)
    mark("mesh")
    if not lift:                    # (detail mode, the road lift over the drawn block: the block draws the squares)
        mesh = _with_plazas(mesh, frame, P.box, P.elev, P.origin, getattr(_s, "surface", None))
    mesh = _with_stations(mesh, frame, P.box, P.elev, P.origin, getattr(_s, "md", None),
                          drawn_fn=lambda xy: roadmeshmod.drawn_ground(frame, P.drawn, xy, q), dem=_s.dem)
    mesh = _with_rail_stations(mesh, frame, P.box, P.elev, P.origin, getattr(_s, "md", None),
                               drawn_fn=lambda xy: roadmeshmod.drawn_ground(frame, P.drawn, xy, q))
    mark("plazas")
    out = roadsmod.write_tile(out_dir, vfs_dir, aid, tx, ty, P.chunks, P.walks if sidewalks else None, mesh, P.dmesh,
                              P.bld, P.props, P.wires, P.park, tunnel_mesh=P.tmesh, fuel=P.fuel, rail_mesh=P.rmesh,
                              guardrail_rows=P.guardrail_rows, garage_sound=P.garage_sound,
                              signs=P.signs, custom_entries=P.custom_entries, wells=P.wells, bld_none=bool(buildings),
                               barrier_mesh=P.barrier_mesh, barrier_chunks=P.barrier_chunks, turbines=P.turbines, towns=P.town_faces,
                               walk_ground=lambda x, y: roadmeshmod.drawn_ground(frame, P.drawn, np.c_[x, y], q),
                               speed_traps=P.speed_traps, bus_col=P.bus_col, cliff_mesh=P.cliff,
                               boundary_meshes=P.boundary_meshes, hedge_props=P.hedge_props) + (P.fuel_pads, P.fuel_tried)
    mark("write")
    return out


# --- road geotiles (phase 1c): content once per geotile, a skin per anchor ----------------------------------------

GEO_SKIN_MARGIN_M = 3.0     # m past a geotile's box its content keeps the skin's pieces (roads.build_tile skin_margin)
GEO_FRAMES_KEPT = 64        # geotile frames' grading views kept per process (_frame_grader)
GEO_INPUTS_KEPT = 96        # geotiles' skin inputs kept in memory per process (_skin_inputs)
EXACT_TOL_COL_M = 0.03      # m a colliding part placed rigidly may be off before it gets its exact variant ...
EXACT_TOL_M = 0.10          # ... and a render-only part
GEO_COLLIDING = ("bldcol", "deck", "tunnel", "railcol", "railcol2", "railcol3", "rail", "rail2", "rail3", "barrier", "buscol", "boundary", "boundary2", "boundary3", "boundary4")    # parts the car hits ("bld*" too without a bldcol)
_geo_lock = threading.Lock()
_geo_graders = {}           # (lat0, lon0) -> grading.Grader view of a geotile's frame
_geo_inputs = {}            # geotile key -> (its session file's _file_sig, its skin inputs), the most recently used last


def _frame_grader(frame):
    """A grading.Grader view of frame (a geotile's), sharing the process's PlanStore (heights: the planning regions',
    whatever the frame); None without grading. In the server's own process (_profile_pins' first stage, _elev_stage1):
    a view of the server's own store, as its anchors' graders (Server.grader_for made and set it up: the same ground,
    DEM, water and plan cache as a worker's), nothing of it set again here."""
    main = _st() if _s is None else None
    if main is not None:
        if not main.grading:
            return None
        store = main.plan_store
        if store is None:       # (only a grader's apply asks: grader_for made the store before it)
            raise RuntimeError("the server's plan store is not made yet")
        k = (float(frame.lat0), float(frame.lon0))
        with _geo_lock:
            # (kept on the store itself, not in _geo_graders: the module's memo would hold the server alive through the
            # store's elev, a bound method of it, and a later server's process would find another store's views)
            views = store.__dict__.setdefault("_frame_views", {})
            got = views.get(k)
            if got is None:
                got = views[k] = gradingmod.Grader(frame, store.md, store.elev, store.widths, store=store)
                while len(views) > GEO_FRAMES_KEPT:
                    views.pop(next(iter(views)))
            return got
    if not _s.grading:
        return None
    k = (float(frame.lat0), float(frame.lon0))
    with _geo_lock:
        got = _geo_graders.get(k)
        if got is not None:
            return got
    with _s.lock:
        if getattr(_s, "plan_store", None) is None:     # (one store for every frame: _State.anchor's)
            _s.plan_store = gradingmod.PlanStore(
                _s.md, plan_elev, _s.widths,
                roadend_urban=getattr(getattr(_s, "surface", None), "urban", None))
            _s.plan_store.tunnel_store = lambda: _s.__dict__.get("chain_stores", {}).get("tunnels")
    gr = gradingmod.Grader(frame, _s.md, _s.plan_store.elev, _s.widths, store=_s.plan_store)
    gr.wet = _s.sea.depth if getattr(_s, "sea", None) is not None else None
    gr.water = _s.sea.water if getattr(_s, "sea", None) is not None else None
    gr.tunnel_raw = lambda la, lo: ground(None, la, lo, _s.dem.sample(la, lo, gradingmod.PROFILE_ZOOM), yards=False,
                                          airports=False)
    gr.dem = _s.dem
    if getattr(_s.plan_store, "shared", None) is None:
        gr.shared = _plan_cache(_s.cache_dir, gr, _s.widths)
    with _geo_lock:
        got = _geo_graders.setdefault(k, gr)
        while len(_geo_graders) > GEO_FRAMES_KEPT:
            _geo_graders.pop(next(iter(_geo_graders)))
    return got


def geo_names(key, aid=None):
    """The session files of geotile key: {"json", "skin", what -> shape} of its content (aid None) or of anchor aid's
    skin ("json", "road", "walk", "walkcol"; "bank" with winter's roads)."""
    import roads as roadsmod
    if aid is None:
        out = {"json": f"rg_{key}.json", "inputs": f"rg_{key}.skin.pkl"}
        import cliffsettings
        if cliffsettings.SETTINGS.projected:
            out["cliff"] = f"rg_{key}_cliff.cdae"
        for what in roadsmod.shape_files(0, 0, 0):
            if what not in ("road", "walk", "walkcol") and not what.startswith("cliffStrip"):
                out[what] = f"rg_{key}_{what}.cdae"
        return out
    out = {"json": f"rs_{aid}_{key}.json", "road": f"rs_{aid}_{key}_road.cdae", "walk": f"rs_{aid}_{key}_walk.cdae",
           "walkcol": f"rs_{aid}_{key}_walkcol.cdae", "puddle": f"rs_{aid}_{key}_puddle.cdae",
           "modelRamp": f"rs_{aid}_{key}_modelRamp.cdae", "modelRampCol": f"rs_{aid}_{key}_modelRampCol.cdae"}
    import snowroad
    if snowroad.ON:                         # (winter W3's snowbanks: only with winter's roads on)
        out["bank"] = f"rs_{aid}_{key}_bank.cdae"
    import cliffsettings
    if cliffsettings.SETTINGS.enabled:      # (the cliffs' contact strips: only with BNE_CLIFFS on)
        import cliffscene
        out.update(cliffscene.skin_files(key, aid))
    return out


def _shape_info(path, pos, what, data=None, pivot=None):
    """{shape, pos, pivot, relief, col} of a written content shape (earthfast.cdae_zstats: pivot the median height of
    its vertices in the tile's frame unless supplied, relief the farthest one from that pivot)."""
    import fast
    import geotiles
    fast.require(geotiles.NEED_CONTENT, "cdae_zstats")
    content = data is not None
    if data is None:
        with open(path, "rb") as f:
            data = f.read()
    n, med, lo, hi = fast._ef.cdae_zstats(data)
    oz = float(pos[2])
    piv = pivot if pivot is not None else (oz + float(med) if n else oz)
    rel = max(abs(oz + float(hi) - piv), abs(piv - oz - float(lo))) if n else 0.0
    info = {"pivot": round(piv, 3), "relief": round(rel, 3)}
    if content or what.startswith(("cliff", "hedge")) or what in GEO_COLLIDING:
        # Tint, UV and normal changes can leave the bounds unchanged. Clients
        # must still replace the registered shape when those bytes change.
        import hashlib
        info["meshHash"] = hashlib.sha1(data).hexdigest()[:16]
    return info


def _content_hash(text, vfs_dir):
    import hashlib
    return hashlib.sha1(text.replace(f"{vfs_dir}/", "@V@/").encode("utf-8")).hexdigest()[:16]


def _profiled_deck_slabs():
    import lanegraph
    import shells
    return shells.ON or lanegraph.MODE == "surface"


@profile_step('Geometry serialization')
def _write_geo_content(out_dir, vfs_dir, tile, P, captured=None):
    """A geotile's content written to the session folder: its shapes (rg_<key>_<what>.cdae, each with its pivot and
    relief), its rows (props, guard rails, parking, stations, wells, turbines, sound) and colliders in its own frame, and the
    skin's inputs (rg_<key>.skin.pkl: the chunks, their deck context and the sidewalk pieces). Returns (vfs path of
    the JSON, chunk count, its info for the tracker: {"h", "parts": {what: {pivot, relief, col}}})."""
    import json
    import pickle
    import railways
    import roads as roadsmod
    names = geo_names(tile.key)
    # (written aside in the staging folder, outside the game's user folder: in the session folder each of its files was
    # created, written and deleted under the game's file watcher, "Handle error ... .rg_g17_..." in its log)
    import staging
    aside = staging.staging_dir(os.path.join(out_dir, "x")) or out_dir
    tmpdir = os.path.join(aside, f".rg_{tile.key}_{os.getpid()}_{threading.get_ident()}")
    os.makedirs(tmpdir, exist_ok=True)
    try:
        # (roads.write_tile writes the shapes and the rows; its names are the anchor tile's: written aside, renamed)
        memory = {} if captured is not None else None
        _, n = roadsmod.write_tile(tmpdir, vfs_dir, 0, tile, None, P.chunks, None, None, P.dmesh, P.bld, P.props,
                                   P.wires, P.park, tunnel_mesh=P.tmesh, fuel=P.fuel, rail_mesh=P.rmesh,
                                   guardrail_rows=P.guardrail_rows, garage_sound=P.garage_sound,
                                   signs=getattr(P, "signs", None), custom_entries=getattr(P, "custom_entries", None), wells=P.wells,
                                   decals=False, barrier_mesh=getattr(P, "barrier_mesh", None),
                                   barrier_chunks=getattr(P, "barrier_chunks", ()),
                                   turbines=getattr(P, "turbines", ()), towns=getattr(P, "town_faces", None),
                                   speed_traps=getattr(P, "speed_traps", ()), bus_col=getattr(P, "bus_col", None),
                                   cliff_mesh=getattr(P, "cliff", None),
                                   boundary_meshes=getattr(P, "boundary_meshes", None),
                                   hedge_props=getattr(P, "hedge_props", None), capture=memory)
        document = f"roads_0_{tile}_None.json"
        if memory is not None:
            data = json.loads(memory.pop(document))
        else:
            with open(os.path.join(tmpdir, document), encoding="utf-8") as f:
                data = json.loads(f.read())
        files = roadsmod.shape_files(0, tile, None)
        if getattr(P, "sheer", None) is not None:
            import sheerrock
            files["cliff"] = "cliff.cdae"
            raw, edge = sheerrock.stream_shape(P.sheer)
            _write_bytes(os.path.join(tmpdir, files["cliff"]), raw)
            data["cliff"] = {"pos": [*tile.box[:2], 0.0]}
            if edge:
                data["cliff"]["edge"] = edge
        parts = {}
        for what, fname in files.items():
            e = data.get(what)
            src = os.path.join(tmpdir, fname)
            if not isinstance(e, dict):
                continue
            dst = names[what]
            if memory is not None and fname in memory:
                shape = memory.pop(fname)
                captured[dst] = shape
            elif os.path.exists(src):
                with open(src, "rb") as fh:
                    shape = fh.read()
            else:
                continue
            # Pieces follow the drawn deck's rigid placement. Their own z range
            # determines whether that placement needs an exact variant.
            # (a rail's pieces the mod turns on and off stand in line with the track's own collider)
            pivot = parts["deck"]["pivot"] if what.startswith("deckCol") else (
                parts["railcol"]["pivot"] if what in railways.GATES and "railcol" in parts else None)
            info = _shape_info(src, e["pos"], what, shape, pivot)
            if captured is None or dst not in captured:
                _publish_road_file(os.path.join(out_dir, dst), shape, src)
            e["shape"] = f"{vfs_dir}/{dst}"
            e.update(info)
            parts[what] = dict(info)
        data["chunks"] = []                 # (the draped surfaces are the skin's)
        data.pop("walk", None)
        data.pop("walkcol", None)
        data.pop("road", None)
        cols = data.get("colliders") or {}
        for w in ("walk", "walkcol"):
            cols.pop(w, None)
        if cols:
            data["colliders"] = cols
        else:
            data.pop("colliders", None)
        lean = "bldcol" in parts
        import cliffscene
        for what, info in parts.items():
            info["col"] = (what in GEO_COLLIDING or what in railways.GATES or what.startswith("deckCol") or cliffscene.is_collision(what)
                           or (what.startswith("bld") and not lean))
        import roadsys
        if roadsys.STRUCTURES and "deck" in parts:
            # (its ends hand over to each anchor's own terrain lattice: always its variant for the anchor, never the base
            # shape; earthfast road_exact, roads.geo_exact_auto)
            parts["deck"]["ho"] = True
        data["key"] = tile.key
        _scene = getattr(P, "scene", None)
        if _scene is not None:      # buildings, footprint share (perfsummary.lua; [0, 0] too: known empty, not unknown)
            data["scene"] = [int(_scene[0]), float(_scene[1])]
        data["frame"] = [float(tile.frame.lat0), float(tile.frame.lon0)]
        data["box"] = [round(float(v), 4) for v in tile.box]
        bridge_inputs = getattr(P, "bridge_inputs", None)
        if bridge_inputs:           # (the mod waits for the skin's approaches: roads.lua modelBridgePending)
            data["bridgeInputsHash"] = _bridge_inputs_hash(bridge_inputs)
        text = json.dumps(data, separators=(",", ":"), sort_keys=True)
        h = _content_hash(text, vfs_dir)
        data["h"] = h
        text = json.dumps(data, separators=(",", ":"), sort_keys=True)
        inputs = {"chunks": P.chunks, "ctx": P.ctx, "walks": P.walks_raw, "h": h}
        if bridge_inputs:
            inputs["bridge_inputs"] = bridge_inputs
            inputs["bridge_hash"] = data["bridgeInputsHash"]
        if getattr(P, "cliff", None) is not None:
            inputs["cliff_strips"] = P.cliff.strip_inputs
        if getattr(P, "surface_until", None) is not None:
            inputs["surface_until"] = P.surface_until
        if getattr(P, "surface_short", False):
            # A skin may be built later, in another process. Carry the content fault with its inputs.
            inputs["surface_short"] = True
        for name, blob in ((names["json"], text.encode("utf-8")), (names["inputs"], pickle.dumps(inputs, protocol=4))):
            if captured is not None:
                captured[name] = blob
            else:
                _write_bytes(os.path.join(out_dir, name), blob)
        return f"{vfs_dir}/{names['json']}", n, {"h": h, "parts": parts}
    finally:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)


def _geo_lat(key):
    """The latitude of geotile key's own frame (its content's: roads.build_tile's frame.lat0, roadwear.fall_of)."""
    import geotiles
    z, gx, gy = geotiles.parse(key)
    return float(geotiles.geobox(gx, gy, z).frame.lat0)


def _geo_content_key(key, zoom, buildings, left_hand, mph, gas_stations, buried, lamp_region, country, md=None, pole_profile=None,
                     models_dir=None, de_junctions=False, towns_on=False, wear=None, rules=None, cache_dir=None, models=None):
    """The revisit key of a geotile's content (md: the map data's versions, when not this worker's: the server's own
    check, earthd.Server.geo_prebuilt; models_dir: the folder of the 3dmr.eu models' cache, whose local models are
    built in: threedmr.local_signature; de_junctions: the German junction signs, near Germany with the border data
    in use, designs.cache_parts over the content's reach in its own frame; models: its _models_key, when known)."""
    import nvdb_markings
    import revisit
    import geotiles
    import lod2roofs
    import threedmr
    from cliffsettings import SETTINGS as cliff_settings
    z, gx, gy = geotiles.parse(key)
    tile = geotiles.geobox(gx, gy, z)
    # The stale-generation lookup reuses these same parts with an older code ID. Superseded slab
    # collision must never fill in while the repaired tile is loading. Its skin key also includes this key.
    import deckseat
    deck_key = ("profiled-deck-slab-v1",) if _profiled_deck_slabs() else ()
    deck_key += ("guardrail-deck-lanes-v4",)     # (the rails across a deck's lanes dropped, tq337; v4: along them)
    if deckseat.active():
        import heightmap
        deck_key += (("local-seat-content", deckseat.FORMAT, float(heightmap.SQUARE)),)
    import designs
    de = ()
    if de_junctions:
        de = designs.cache_parts(True, tile.frame, designs.tile_reach(tile.box, GEO_SKIN_MARGIN_M))
    return revisit.key("roadsg", str(key), int(zoom), bool(buildings), bool(left_hand), bool(mph), bool(gas_stations),
                       lod2roofs.tile_versions(_md_versions(bool(buildings)) if md is None else md, tile.frame, tile.box),
                       float(buried), lamp_region, country,
                       GEO_SKIN_MARGIN_M, *cliff_settings.content_parts,
                       pole_profile, threedmr.FEATURE_VERSION, threedmr.local_signature(models_dir), *_shops_key(buildings),
                       *_radar_key(tile.frame, designs.tile_reach(tile.box, GEO_SKIN_MARGIN_M)),
                       bool(towns_on), roadwear.wear_key(wear, _geo_lat(key)), *_surf_tags(tile.frame, *tile.box[:4]),
                       # (the ground rules: rules, the server's own when it asks, earthd.Server.geo_content_key)
                       ("rules", _ground_rules() if rules is None else rules),
                       _nyc_key(tile.frame, tile.box, cache_dir) if buildings else None,
                       *_lamps_key(tile.frame, tile.box, cache_dir),
                       *(_models_key(tile.frame, tile.box, models_dir, buildings) if models is None else models),
                       *deck_key, bool(de_junctions), *de, *nvdb_markings.cache_parts(country),
                       *(_india_key(tile.frame, tile.box) if buildings else ()),
                       *(threedmr.lod_cache_parts() if buildings else ()))


NO_PHOTO = ""        # (prebuild_geo: not kept for its rock's photo alone; false, as None is)


def prebuild_geo(gx, gy, zoom, scratch, buildings, left_hand, mph, gas_stations, buried=0.0, lamp_region=None,
                 country=None, scratch_vfs="/x", pole_profile=None, wait_gaps=False, de_junctions=False, towns_on=False, wear=None):
    """Saved areas' world phase (areas.py, the user 2026-10-29: "pre generate along a route or area"): geotile (gx, gy)'s
    road content (_geo_content: roads, sidewalks, bridges, buildings, street furniture) built into the revisit cache
    ahead of play; nothing for the game (its files written to a folder beside scratch, then removed). The revisit key when the content
    is in the cache after (built now or before), else None (something it read was missing: tried again later), NO_PHOTO
    when that was its rock's photo and nothing else."""
    import geotiles
    import revisit
    res = None
    tile_key = geotiles.geobox(gx, gy).key
    k = _geo_content_key(tile_key, zoom, buildings, left_hand, mph, gas_stations, buried, lamp_region, country,
                         pole_profile=pole_profile, models_dir=os.path.dirname(scratch), de_junctions=de_junctions, towns_on=towns_on, wear=wear)
    if _LATE[0] and not _LATE_JOB[0] and not revisit.has(_s.cache_dir, "roadsg", k):
        # (the late pool's: a job of its own planning state, as late_plan; its geotile builds read the process's
        # planners, whose memory kept a first try's short plans after the cells had been made complete and kept)
        late_job(lambda: revisit.has(_s.cache_dir, "roadsg", k), prebuild_geo, gx, gy, zoom, scratch, buildings,
                 left_hand, mph, gas_stations, buried, lamp_region, country, scratch_vfs, pole_profile, wait_gaps,
                 de_junctions, towns_on, wear)
    elif not revisit.has(_s.cache_dir, "roadsg", k):
        import scratchdir
        parent = os.path.dirname(os.path.abspath(scratch))
        os.makedirs(parent, exist_ok=True)
        import threedmr
        try:
            # (a folder of its own beside the shared one, so models_dir and the revisit key stay the same)
            # (waits: no player's ground, so a 3dmr model's outline is waited for here, threedmr._live)
            with scratchdir.owned(".late-", parent) as tmp_scratch, threedmr.waits():
                if wait_gaps:       # (the fast mode's own road processes, the game paused: no live tile waits on them)
                    import roadz
                    with roadz.precache_gaps_wait():
                        res = _geo_content(gx, gy, zoom, tmp_scratch, scratch_vfs, buildings, left_hand, mph,
                                           gas_stations, buried, lamp_region, country, pole_profile=pole_profile,
                                           de_junctions=de_junctions, towns_on=towns_on, wear=wear)
                else:               # (the live road pool: keep its short lidar wait, live play shares these processes)
                    res = _geo_content(gx, gy, zoom, tmp_scratch, scratch_vfs, buildings, left_hand, mph, gas_stations,
                                       buried, lamp_region, country, pole_profile=pole_profile,
                                       de_junctions=de_junctions, towns_on=towns_on, wear=wear)
        finally:
            with _geo_lock:
                _geo_inputs.pop(tile_key, None)
        # (a model found by this build is in the key now: _geo_content)
        k = _geo_content_key(tile_key, zoom, buildings, left_hand, mph, gas_stations, buried, lamp_region, country,
                             pole_profile=pole_profile, models_dir=os.path.dirname(scratch),
                             de_junctions=de_junctions, towns_on=towns_on, wear=wear)
    if revisit.has(_s.cache_dir, "roadsg", k):
        return k
    info = res[2] if isinstance(res, tuple) and len(res) > 2 and isinstance(res[2], dict) else {}
    return NO_PHOTO if info.get("photo_pending") and not info.get("picnic_pending") else None


def _tile_seat(aid, lat, lon, zoom, tile, q):
    """Snapshot the anchor lattice used to drape a road skin, including its overlap."""
    import deckseat
    import geotiles
    if q is None or not deckseat.active() or getattr(_s, "md", None) is None:
        return None
    if hasattr(tile, "gx"):
        xy = geotiles.quad(geodesy.EnuFrame(lat, lon), tile.gx, tile.gy)
        x0, y0 = np.min(xy, axis=0)
        x1, y1 = np.max(xy, axis=0)
    else:
        x0, y0, x1, y1 = roadsmod_tile_bbox(*tile)
    box = (x0 - 8, y0 - 8, x1 + 8, y1 + 8)
    frame, _, cell_fn, pre, tunnels = _anchor_drawn(aid, lat, lon, zoom, box)
    return _seat_for(frame, cell_fn, tunnels, pre.elev, box, q)


def _skin_key(ckey, lat, lon, zoom, sidewalks, lift, q, wear=None, seat=None):
    """The revisit key of an anchor's skin of the geotile whose content has key ckey (_geo_skin); winter's roads
    (snowroad.skin_key of the wear's "snow": nothing without it) last."""
    import revisit
    import heightmap as heightmapmod
    import snowroad
    return revisit.key("rskin", ckey, *revisit.frame_parts(lat, lon), int(zoom), bool(sidewalks),
                       *(("banks5",) if sidewalks and staging.ADAPTIVE else ()),
                       float(lift), None if q is None else float(q), ("rules", _ground_rules()),
                       float(heightmapmod.SQUARE), *(() if seat is None else (seat.key,)), *snowroad.skin_key(wear))


def prebuild_geo_skin(aid, lat, lon, zoom, gx, gy, gzoom, scratch, scratch_vfs, sidewalks, lift, buildings, left_hand,
                      mph, q, gas_stations, buried=0.0, lamp_region=None, country=None, pole_profile=None,
                      de_junctions=False, towns_on=False, wear=None):
    """An anchor shown from an older version (earthd Connection.stale_run): geotile (gx, gy)'s content and anchor aid's
    skin of THIS version built into the revisit cache behind it (roads_geo into scratch, a folder beside the session's
    as prebuild_geo's; its files removed after), nothing for the game. {"content": kept?, "skin": kept?}."""
    import geotiles
    import revisit
    tile_key = geotiles.geobox(gx, gy).key
    os.makedirs(scratch, exist_ok=True)

    def keys():
        ck = _geo_content_key(tile_key, gzoom, buildings, left_hand, mph, gas_stations, buried, lamp_region, country,
                              pole_profile=pole_profile, models_dir=os.path.dirname(scratch),
                              de_junctions=de_junctions, towns_on=towns_on, wear=wear)
        seat = _tile_seat(aid, lat, lon, zoom, geotiles.geobox(gx, gy), q)
        return ck, _skin_key(ck, lat, lon, zoom, sidewalks, lift, q, wear, seat)
    with revisit.stale(()), ExitStack() as cleanup:
        if isinstance(wear, dict) and wear.get("isolate_skin"):
            import scratchdir
            scratch = cleanup.enter_context(scratchdir.owned(".late-", os.path.dirname(scratch)))
        box = geotiles.geobox(gx, gy)

        def kept(ck, sk):
            """(the content, the skin) kept? A tile with 3dmr models: the skin has the content's bridge approaches, on
            today's ground (_bridge_skin_fits), as _geo_skin asks of it."""
            content, skin = revisit.has(_s.cache_dir, "roadsg", ck), revisit.has(_s.cache_dir, "rskin", sk)
            if content and skin and _models_key(box.frame, box.box, os.path.dirname(os.path.abspath(scratch)), buildings):
                c, k = revisit.load(_s.cache_dir, "roadsg", ck), revisit.load(_s.cache_dir, "rskin", sk)
                skin = c is not None and k is not None and _bridge_skin_fits(
                    (k[1] or {}).get("bridge"), (c[1] or {}).get("bridge"), aid, lat, lon, zoom, q)
            return content, skin
        ck, sk = keys()
        if not all(kept(ck, sk)):
            try:
                roads_geo(aid, lat, lon, zoom, gx, gy, gzoom, scratch, scratch_vfs, sidewalks, lift, buildings,
                          left_hand, mph, q, gas_stations, buried, lamp_region, country, True, True, None,
                          pole_profile, de_junctions, towns_on, wear)
            finally:
                for name in list(geo_names(tile_key).values()) + list(geo_names(tile_key, aid).values()):
                    try:
                        os.remove(os.path.join(scratch, name))
                    except OSError:
                        pass
                with _geo_lock:
                    _geo_inputs.pop(tile_key, None)
            ck, sk = keys()
        content, skin = kept(ck, sk)
        return {"content": content, "skin": skin}


@profile_step('Road geometry')
def _geo_content(gx, gy, zoom, out_dir, vfs_dir, buildings, left_hand, mph, gas_stations, buried, lamp_region,
                 country, pole_profile=None, de_junctions=False, towns_on=False, wear=None, fresh=False, compact_inputs=False):
    """Geotile (gx, gy)'s content (_write_geo_content), from the revisit cache (kind "roadsg": its key, settings and
    code; no anchor, no height quantum, no lift) or built in its own frame (fresh: always built, and kept in the cached
    one's place). (vfs path, chunks, info, fuel pads)."""
    import geotiles
    import revisit
    tile = geotiles.geobox(gx, gy)
    names = geo_names(tile.key)
    lamps = _lamps_key(tile.frame, tile.box)        # (before the key: records that come after it are seen below)
    models = _models_key(tile.frame, tile.box, os.path.dirname(out_dir), buildings)     # (likewise)
    k = _geo_content_key(tile.key, zoom, buildings, left_hand, mph, gas_stations, buried, lamp_region, country,
                         pole_profile=pole_profile, models_dir=os.path.dirname(out_dir), de_junctions=de_junctions, towns_on=towns_on, wear=wear)
    if fresh and revisit.stale_only():      # (nothing is built in that scope)
        raise revisit.StaleMiss("roadsg")
    got = None if fresh else revisit.load(_s.cache_dir, "roadsg", k)
    if got is not None:
        blobs, extra = got
        for name in sorted(blobs, key=lambda name: (name == names["json"], name)):
            data = blobs[name]
            if name.endswith(".json"):
                data = data.decode("utf-8").replace("@V@/", f"{vfs_dir}/").encode("utf-8")
            if compact_inputs and name == names["inputs"]:
                data = _pack_skin_inputs(data)
            _publish_road_file(os.path.join(out_dir, name), data)
        _geo_stats["content_hits"] += 1
        return (f"{vfs_dir}/{names['json']}", int(extra.get("n", 0)), extra.get("info") or {},
                [(sid, [(np.asarray(la), np.asarray(lo)) for la, lo in rs]) for sid, rs in extra.get("pads", [])])
    import scratchdir
    # A sibling keeps custom model caches and material roots at their ordinary locations.
    with scratchdir.owned(".roadsg-", os.path.dirname(os.path.abspath(out_dir))) as private:
        _stages, mark = _stage_clock()
        with revisit.scope() as f0:         # (this build's faults alone: revisit.scope)
            g = _frame_grader(tile.frame)
            walks_raw = []
            with _covered():
                P = _tile_parts(mark, tile.frame, tile, zoom, g, buildings, left_hand, mph, gas_stations, buried, lamp_region,
                                country, None, ("g", tile.key), geotiles.centre(gx, gy), GEO_SKIN_MARGIN_M, walks_raw,
                                pole_profile=pole_profile, cache_dir=os.path.dirname(out_dir), out_dir=private,
                                vfs_dir=vfs_dir, de_junctions=de_junctions, towns_on=towns_on, wear=wear)
            P.walks_raw = walks_raw
            # (a fault of its picnic tables, tq532, or its rock's photo alone leaves the skin whole: it reads neither)
            pf, ph = getattr(P, "picnic_faults", 0), getattr(P, "photo_faults", 0)
            P.surface_short = getattr(P, "surface_short", False) or bool((f0.n - pf - ph) or f0.lidar)
            P.surface_until = f0.until
            # Keep the largest private files in this invocation. The session
            # still gets ordinary file bytes, with its manifest published last.
            captured = {}
            path, n, info = _write_geo_content(private, vfs_dir, tile, P, captured if staging.REUSE else None)
        info = dict(info or {}, fuel_tried=[list(t) for t in getattr(P, "fuel_tried", ())])     # (the station finder)
        mark("write")
        _geo_stats["content_built"] += 1
        keep, until = f0.kept_until()      # (keep: nothing it read failed or was missing; until: an answer it read expires)
        rock_until = getattr(P, "photo_until", None)
        if rock_until is not None:         # (its rock's, which no scope saw)
            until = rock_until if until is None else min(until, rock_until)
        if revisit.ON and not keep and revisit.SITES:
            log.info("revisit: road geotile %s not kept: %s", tile.key, f0.why_not())
        # Every file here belongs to this invocation, including referenced models and town faces.
        # Capture the inputs before publishing any session filename that another build can replace.
        from pathlib import Path
        document = captured.get(names["json"]) or Path(private, names["json"]).read_bytes()
        manifest = {names["inputs"], *revisit.shapes_in(document.decode("utf-8"), vfs_dir)}
        blobs = {}
        for name in sorted(manifest):
            try:
                blobs[name] = captured[name] if name in captured else Path(private, name).read_bytes()
            except FileNotFoundError:
                # An optional model or texture failed to materialize. Keep the live tile retryable.
                keep = False
                info["complete"] = False
        blobs[names["json"]] = document
        # (Hong Kong's lamp records came during the build, _lamps_key: k says they were absent, the content has them.
        # Whole for the game, not kept: under k it would be served for whatever records come after an absence)
        now = _models_key(tile.frame, tile.box, os.path.dirname(out_dir), buildings)
        if now != models and now == _models_found(P):
            # (the models came on disk with this very build and are the ones in it: kept under the key that names them,
            # if nothing else of the key moved meanwhile)
            k0, k1 = (_geo_content_key(tile.key, zoom, buildings, left_hand, mph, gas_stations, buried, lamp_region,
                                       country, pole_profile=pole_profile, models_dir=os.path.dirname(out_dir),
                                       de_junctions=de_junctions, towns_on=towns_on, wear=wear, models=m)
                      for m in (models, now))
            if k0 == k:
                k, models = k1, now
        if revisit.ON and keep and not P.surface_short and _lamps_key(tile.frame, tile.box) == lamps and now == models:
            try:
                packed = dict(blobs)
                packed[names["json"]] = blobs[names["json"]].replace(f"{vfs_dir}/".encode(), b"@V@/")
                s, w, nn, e = geotiles.info(gx, gy)[2:]
                from cliffsettings import SETTINGS as cliff_settings
                wh = revisit.where(*geotiles.centre(gx, gy), s, w, nn, e,
                                   revisit.sig(buildings=bool(buildings), gas_stations=bool(gas_stations),
                                               **cliff_settings.cache_options,
                                               de_junctions=bool(de_junctions), towns_on=bool(towns_on), road_wear=roadwear.tier_of(wear), md=_md_versions(), pole_profile=pole_profile))
                sources = {}
                if staging.REUSE and staging.ADAPTIVE:
                    sources = {n: None if n in captured else os.path.join(private, n)
                               for n in blobs if roadassets.eligible(n)}
                revisit.store(_s.cache_dir, "roadsg", k, packed,
                              {"n": int(n), "info": info,
                               **({"bridge": _bridge_inputs_hash(P.bridge_inputs)}
                                  if getattr(P, "bridge_inputs", None) else {}),
                               "pads": [[sid, [[np.asarray(la).tolist(), np.asarray(lo).tolist()] for la, lo in rs]]
                                        for sid, rs in P.fuel_pads]}, where=wh, until=until, sources=sources)
                for name in sources:
                    blobs[name] = packed[name]
            except Exception as ex:          # (not kept rather than no tile)
                log.debug("revisit: geotile %s not kept: %s: %s", tile.key, type(ex).__name__, ex)
        # The manifest was inserted last. Keep shared models and textures in
        # their original location, even when the tile references them.
        for name, data in blobs.items():
            src = os.path.join(private, name) if name not in captured and name in names.values() else None
            if compact_inputs and name == names["inputs"]:
                data, src = _pack_skin_inputs(data), None
            _publish_road_file(os.path.join(out_dir, name), data, src)
        if pf + ph and f0.n == pf + ph and not f0.lidar and not P.surface_short and info.get("complete") is not False:
            # (short of its picnic cells or its rock's photo alone, tq532 B: not kept (the fault is in f0), but whole for
            # the scheduling: no live rebuild for it, dev's; the late pool builds it again (LATE_TRIES) and keeps only a
            # clean build)
            if pf:
                info["picnic_pending"] = pf
            if ph:
                info["photo_pending"] = ph
        elif P.surface_short or f0.n or f0.lidar:
            info["complete"] = False
    return path, n, info, P.fuel_pads


def _file_sig(path):
    """(mtime ns, size, inode) of path, or None when it is missing."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino


def _picnic_pending_of(res):
    """The picnic (and rock photo) faults a geotile content result (path, n, info, pads) says it was short of alone,
    else 0."""
    info = res[2] if isinstance(res, (tuple, list)) and len(res) > 2 and isinstance(res[2], dict) else {}
    return int(info.get("picnic_pending") or 0) + int(info.get("photo_pending") or 0)


# Only the private session copy crosses this boundary. Revisit records,
# content hashes and files read by the game keep their existing bytes.
_SKIN_MAGIC = b"SKZ1"
_SKIN_LIMIT = 32 << 20


def _pack_skin_inputs(raw):
    if not 16384 <= len(raw) <= _SKIN_LIMIT:
        return raw
    import fast
    import zlib
    body = fast._ef.zstd_pack(raw, 1)
    if len(body) + 12 >= len(raw):
        return raw
    return _SKIN_MAGIC + len(raw).to_bytes(4, "little") + zlib.crc32(raw).to_bytes(4, "little") + body


def _read_skin_inputs(f):
    import plainpickle
    if f.read(4) != _SKIN_MAGIC:
        f.seek(0)
        return plainpickle.load(f)
    import fast
    import io
    import pickle
    import zlib
    size = int.from_bytes(f.read(4), "little")
    crc = int.from_bytes(f.read(4), "little")
    if not 16384 <= size <= _SKIN_LIMIT:
        raise pickle.UnpicklingError("bad skin size")
    body = f.read(size + 1)
    if not body or len(body) >= size:
        raise pickle.UnpicklingError("bad compressed skin")
    try:
        raw = fast._ef.zstd_unpack(body, size)
    except (ValueError, RuntimeError, OSError) as exc:
        raise pickle.UnpicklingError("bad compressed skin") from exc
    if len(raw) != size or zlib.crc32(raw) != crc:
        raise pickle.UnpicklingError("bad skin checksum")
    return plainpickle.load(io.BytesIO(raw))


def _skin_inputs(key, out_dir, content):
    """The skin inputs of geotile key (_write_geo_content): kept in memory while its session file is the one they came
    from (a content restored from the revisit cache or built again, by any road process, replaces it: the German
    junction signs switched back and forth), else its session file, else content() (its content built or loaded
    again, which writes the file). None when there are none. Read as plain data (plainpickle): a file that holds
    anything else is made again too, by content(True) when content() left or restored the same one: built anew, neither
    the result it has already nor the revisit cache's."""
    import pickle
    p = os.path.join(out_dir, geo_names(key)["inputs"])
    unread = []         # the last read(): the file is there and is no skin inputs
    def read():
        unread.clear()
        sig = _file_sig(p)
        if sig is None:
            return None
        with _geo_lock:
            cached = _geo_inputs.get(key)
            if cached is not None and cached[0] == sig:
                _geo_inputs[key] = _geo_inputs.pop(key)
                return cached[1]
        try:
            with open(p, "rb") as f:
                st = os.fstat(f.fileno())
                got = _read_skin_inputs(f)
        except OSError:
            return None
        except (EOFError, pickle.UnpicklingError) as e:
            log.warning("road skin: geotile %s's inputs not read: %s", key, e)
            unread.append(True)
            return None
        if not isinstance(got, dict):
            unread.append(True)
            return None
        with _geo_lock:
            _geo_inputs.pop(key, None)
            _geo_inputs[key] = ((st.st_mtime_ns, st.st_size, st.st_ino), got)
            while len(_geo_inputs) > GEO_INPUTS_KEPT:
                _geo_inputs.pop(next(iter(_geo_inputs)))
        return got

    got = read()
    if got is None or got.get("surface_short") or (got.get("surface_until") or float("inf")) <= time.time():
        import revisit
        # (built in the skin's scope, apart: the content's faults are the skin's too, but for a fault of its picnic
        # tables alone (its info's "picnic_pending", tq532): the skin reads no props; any other says surface_short)
        revisit.apart(content, drop=_picnic_pending_of)
        got = read()
        if unread:
            revisit.apart(lambda: content(True), drop=_picnic_pending_of)
            got = read()
    if got is not None:
        import revisit
        if got.get("surface_short") or (got.get("surface_until") or float("inf")) <= time.time():
            revisit.fault()
        elif got.get("surface_until") is not None:
            revisit.expires(got["surface_until"])
    return got


def _map_chunks(src, dst, chunks):
    """Chunks of src's world in dst's world (geotiles.world_map: their nodes exactly, heights too: a deck's surface;
    a filled polygon's corners)."""
    import geotiles
    if not chunks:
        return []
    pts, idx = [], []
    for k, c in enumerate(chunks):
        jn = c.get('jn')
        if jn is not None and len(jn):
            a = np.asarray(jn, np.float64)
            pts.append(a[:, :3])
            idx.append((k, 'jn', len(a), 3))
        n = c.get("n")
        if n is not None and len(n):
            a = np.asarray(n, np.float64)
            pts.append(np.c_[a[:, :2], a[:, 2] if a.shape[1] > 2 else np.zeros(len(a))])
            idx.append((k, "n", len(a), a.shape[1]))
        pq = c.get("poly")
        if pq is not None and len(pq):
            a = np.asarray(pq, np.float64)
            pts.append(np.c_[a[:, :2], a[:, 2] if a.shape[1] > 2 else np.zeros(len(a))])
            idx.append((k, "poly", len(a), a.shape[1]))
    out = [dict(c) for c in chunks]
    for k, c in enumerate(chunks):
        if "deck_z" in c:
            xyz = geotiles.world_map(src, dst, np.c_[c["xy"], c["deck_z"]])
            out[k]["xy"], out[k]["deck_z"] = xyz[:, :2], xyz[:, 2]
        elif c.get("tri"):
            out[k]["xy"] = geotiles.world_xy_map(src, dst, c["xy"])
    if not pts:
        return out
    m = geotiles.world_map(src, dst, np.concatenate(pts))
    at = 0
    for k, field, ln, cols in idx:
        v = m[at:at + ln, :max(2, min(cols, 3))]
        at += ln
        out[k][field] = v if field == "n" else v.tolist()
    # (roadshape, BNE_ROADSHAPE=decks: a shaped deck's skewed end lines turned with the frames through their end node,
    # its buried ends' overlap lines mapped as its nodes are; Codex review; a deck's cut end lines too: roads._cut_ends)
    for k, c in enumerate(chunks):
        for e, at in ((0, 0), (1, -1)):
            ov = c.get(f"ov{e}")
            lines = [(f"{t}{e}", c.get(f"{t}{e}")) for t in ("sk", "ct") if c.get(f"{t}{e}") is not None]
            if not lines and ov is None:
                continue
            p = np.asarray(c["n"], np.float64)[at]
            for key, d in lines:
                q = geotiles.world_map(src, dst, np.array([[p[0], p[1], 0.0],
                                                           [p[0] + 10.0 * d[0], p[1] + 10.0 * d[1], 0.0]]))
                v = q[1, :2] - q[0, :2]
                ln = float(np.sqrt(v[0] * v[0] + v[1] * v[1]))
                out[k][key] = [round(float(v[0] / ln), 6), round(float(v[1] / ln), 6)] if ln > 1e-12 else d
            if ov is not None:
                o = np.asarray(ov, np.float64)
                out[k][f"ov{e}"] = geotiles.world_map(src, dst, np.c_[o[:, :2], np.zeros(len(o))])[:, :2].tolist()
    # (road revamp v2 P2b, BNE_ROADSHAPE=sheet: an exit's union's outer edge mapped as the nodes are)
    for k, c in enumerate(chunks):
        if c.get("sx"):
            out[k]["sx"] = [[side, geotiles.world_map(src, dst, np.c_[np.asarray(f, np.float64)[:, :2],
                                                                         np.zeros(len(f))])[:, :2].tolist()]
                            for side, f in c["sx"]]
    return out


def _map_walks(src, dst, walks):
    """Sidewalk pieces (roads.build_tile walks, before draping) of src's world in dst's: their points exactly
    (geotiles.world_map), a corner's inward vectors turned with the frames."""
    import geotiles
    if not walks:
        return []
    r, _t, _c = geotiles.placement(src, dst, (0.0, 0.0, 0.0))
    r2 = r[:2, :2]

    def mp(a):
        a = np.asarray(a, np.float64)
        if not len(a):
            return a
        q = np.c_[a[:, :2], a[:, 2] if a.shape[1] > 2 else np.zeros(len(a))]
        w = geotiles.world_map(src, dst, q)
        return w[:, :max(2, min(a.shape[1], 3))]
    out = []
    for wk in walks:
        wk = dict(wk)
        if "town" in wk:
            wk["town"] = {**wk["town"], "pts": mp(wk["town"]["pts"])}
        elif "disc" in wk:
            d = dict(wk["disc"])
            d["ring"] = mp(d["ring"])
            d["apex"] = mp(np.asarray(d["apex"], np.float64).reshape(1, 3))[0]
            wk["disc"] = d
        elif "corner" in wk:
            c = dict(wk["corner"])
            c["arc"] = mp(c["arc"])
            c["outer"] = [tuple(v) for v in mp(np.asarray(c["outer"], np.float64).reshape(-1, 3))]
            inw = dnp.matmul(np.asarray(c["inward"], np.float64).reshape(-1, 2), r2.T)
            c["inward"] = inw / np.maximum(dnp.hypot(*inw.T), 1e-12)[:, None]
            wk["corner"] = c
        else:
            src_pts = np.asarray(wk["pts"], np.float64)
            wk["pts"] = mp(src_pts)
            if wk.get("end_n") is not None:     # (sidewalks v2: a bent end's mitre: at the mapped end, turned)
                ends = []
                for i, e in zip((0, -1), wk["end_n"]):
                    ok = e is not None and float(dnp.hypot(*(src_pts[i, :2] - np.asarray(e[0])[:2]))) < 1e-6
                    ends.append((np.asarray(wk["pts"][i, :2], np.float64).copy(),
                                 dnp.matmul(np.asarray(e[1], np.float64)[:2], r2.T)) if ok else None)
                wk["end_n"] = tuple(ends)
        out.append(wk)
    return out


def _clip_mesh(mesh, origin, quad):
    """A mesh (positions relative to origin, tris, uvs, materials, tri material) cut to quad (4, 2: a geotile's, in the
    mesh's world; earthfast.clip_tris_convex), or None when nothing is left."""
    import fast
    import geotiles
    if mesh is None:
        return None
    P, T, UV, mats, M = mesh
    if not len(T):
        return None
    fast.require(geotiles.NEED_CONTENT, "clip_tris_convex")
    o = np.asarray(origin, np.float64)
    q = np.ascontiguousarray(np.asarray(quad, np.float64)[:, :2] - o[:2])
    P2, UV2, T2, src = fast._ef.clip_tris_convex(np.ascontiguousarray(np.asarray(P, np.float64)[:, :3]),
                                                 np.ascontiguousarray(np.asarray(UV, np.float64)[:, :2]),
                                                 np.ascontiguousarray(np.asarray(T, np.int64)), q)
    if not len(T2):
        return None
    used = np.unique(T2)
    remap = np.full(len(P2), -1, np.int64)
    remap[used] = np.arange(len(used))
    return P2[used], remap[T2], UV2[used], mats, np.asarray(M)[src]


def _covered():
    """A road tile's reads of the land cover wait for the cells a first visit still misses (surface.Surface.covered:
    which streets are a town's, their widths and sidewalks)."""
    wait = getattr(getattr(_s, "surface", None), "covered", None)
    return contextlib.nullcontext() if wait is None else wait()


def _models_found(P):
    """_models_key of the 3dmr models a build found itself (_Parts.models)."""
    import buildings as buildingsmod
    return buildingsmod.models_digest(getattr(P, "models", None) or ())


def _bridge_inputs_hash(bridges):
    import hashlib
    import json
    data = json.dumps(bridges, sort_keys=True, separators=(",", ":"), default=lambda value: value.tolist())
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _bridge_ground_box(tile, frame, bridges):
    """The box (anchor's frame) round every model bridge's ends, as far as their approaches read the ground."""
    import geotiles
    import threedmr
    ends = np.asarray([(x + pos[0], y + pos[1], width) for _mid, pos, _surf, _tilt, approaches, _paint in bridges
                       for x, y, width, _material, _path in approaches], np.float64)
    xy = geotiles.world_xy_map(tile.frame, frame, ends[:, :2])
    m = (threedmr.BRIDGE_APPROACH_MAX_M + threedmr.BRIDGE_APPROACH_END_TOL_M + float(ends[:, 2].max()) / 2 + 8.0)
    return [float(v) for v in np.r_[xy.min(axis=0) - m, xy.max(axis=0) + m]]


def _bridge_ground(aid, lat, lon, zoom, box, q):
    """(drawn, seat) of anchor aid's ground over box with a seat of that box (None: no seats): the bridge approaches'
    own, as the road's is its tile's (_tile_seat)."""
    frame, drawn, cell_fn, pre, tunnels = _anchor_drawn(aid, lat, lon, zoom, tuple(box))
    pre.elev.seat = seat = _seat_for(frame, cell_fn, tunnels, pre.elev, tuple(box), q)
    return drawn, seat


def _seat_mark(seat):
    return None if seat is None or seat.key is None else [str(v) for v in seat.key]


def _bridge_skin_fits(mark, want, aid, lat, lon, zoom, q):
    """May a kept skin be shown? mark: its "bridge" ([bridge inputs' hash, ground box, seat key], None: no approaches);
    want: its content's hash (None: no approaches, False: not asked)."""
    if want is not False and (mark[0] if mark else None) != want:
        return False
    if not mark:
        return True
    _drawn, seat = _bridge_ground(aid, lat, lon, zoom, mark[1], q)
    return (seat is None or seat.key is not None) and _seat_mark(seat) == mark[2]


def _geo_skin(aid, lat, lon, zoom, gx, gy, out_dir, vfs_dir, sidewalks, lift, q, content, ckey=None, wear=None, input_dir=None,
              models=False):
    """_geo_skin_build, kept in the revisit cache (kind "rskin", since 2026-11-13: keyed by its content's key ckey, the
    anchor and the skin's own settings; teleport anchors are snapped, so a place visited again asks for the same
    skins): a revisit no longer drapes every tile again, and an older generation's skin is shown with the content and
    block of that generation (revisit.stale). Its info has "h": the digest of its files (the server sends a skin
    again only when it changed). models: 3dmr models reach into the tile: a kept skin must have the content's bridge
    approaches (_bridge_skin_fits), else it is built again and kept in its place."""
    import hashlib
    import json
    import geotiles
    import revisit
    tile = geotiles.geobox(gx, gy)
    seat = _tile_seat(aid, lat, lon, zoom, tile, q)
    use_cache = (ckey is not None and revisit.ON and getattr(_s, "cache_dir", None) is not None
                 and (seat is None or seat.key is not None))
    names = geo_names(tile.key, aid)
    mine = [(f"{vfs_dir}/", "@V@/"), (f"rs_{aid}_", "rs_@A@_")]
    got = None
    if use_cache:
        k = _skin_key(ckey, lat, lon, zoom, sidewalks, lift, q, wear, seat)
        got = revisit.load(_s.cache_dir, "rskin", k)
        mark = (got[1] or {}).get("bridge") if got is not None else None
        if mark or (got is not None and models):
            want = False
            if not revisit.stale_only():    # (an older generation's: its content is not this session's file)
                with revisit.scope():       # (only asked what it holds: its faults are the content's own)
                    inputs = _skin_inputs(tile.key, input_dir or out_dir, content)
                want = inputs.get("bridge_hash") if inputs is not None else None
            if not _bridge_skin_fits(mark, want, aid, lat, lon, zoom, q):
                got = None
                if revisit.stale_only():
                    raise revisit.StaleMiss("rskin")
    elif revisit.stale_only():
        raise revisit.StaleMiss("rskin")
    if got is not None:
        blobs, extra = got
        back = [(b, a) for a, b in reversed(mine)]
        for g_ in sorted(blobs, key=lambda name: (name.endswith(".json"), name)):
            data = blobs[g_]
            if g_.endswith(".json"):
                d = json.loads(revisit.swap(data.decode("utf-8"), back))
                d["anchorId"] = aid
                data = json.dumps(d, separators=(",", ":")).encode("utf-8")
            _publish_road_file(os.path.join(out_dir, revisit.swap(g_, back)), data)
        _geo_stats["skin_hits"] += 1
        return f"{vfs_dir}/{names['json']}", {"lift": float(lift), "h": (extra or {}).get("h")}
    import scratchdir
    from pathlib import Path
    parent = staging.staging_dir(os.path.join(out_dir, "x")) or out_dir
    os.makedirs(parent, exist_ok=True)
    with scratchdir.owned(".rskin-", parent) as private:
        with revisit.scope() as f0, _covered():
            res = _geo_skin_build(aid, lat, lon, zoom, gx, gy, private, vfs_dir, sidewalks, lift, q, content, wear,
                                  seat=seat, input_dir=input_dir or out_dir)
        if res is None:
            return None
        blobs = {}
        bridge = res[1].pop("bridge", None)
        try:
            with open(os.path.join(private, names["json"]), encoding="utf-8") as f:
                d = json.loads(f.read())
            d["anchorId"] = 0
            blobs = {revisit.swap(names["json"], mine):
                     revisit.swap(json.dumps(d, separators=(",", ":")), mine).encode("utf-8")}
            for what in names:
                if isinstance(d.get(what), dict):
                    with open(os.path.join(private, names[what]), "rb") as f:
                        blobs[revisit.swap(names[what], mine)] = f.read()
            dg = hashlib.sha1()
            for n_ in sorted(blobs):
                dg.update(n_.encode() + b"\0" + blobs[n_])
            res[1]["h"] = dg.hexdigest()[:16]
            keep, until = f0.kept_until()
            if use_cache and keep and (seat is None or seat.cacheable):
                sources = {}
                if staging.REUSE and staging.ADAPTIVE:
                    sources = {revisit.swap(n, mine): os.path.join(private, n)
                               for n in names.values() if roadassets.eligible(n)}
                revisit.store(_s.cache_dir, "rskin", k, blobs,
                              {"h": res[1]["h"], **({"bridge": bridge} if bridge else {})}, until=until,
                              sources=sources)
        except pools.Abandoned:
            raise
        except Exception as ex:
            res[1]["complete"] = False
            log.debug("revisit: skin of geotile %s not kept: %s: %s", tile.key, type(ex).__name__, ex)
        if f0.n or f0.lidar or (seat is not None and seat.key is None):
            res[1]["complete"] = False
        for p in sorted(Path(private).iterdir(), key=lambda p: (p.name == names["json"], p.name)):
            if p.is_file():
                saved = blobs.get(revisit.swap(p.name, mine)) if p.suffix == ".cdae" else None
                data = saved if isinstance(saved, roadassets.Asset) else p.read_bytes()
                _publish_road_file(os.path.join(out_dir, p.name), data, str(p))
    return res


def _snow_lines(frame, bbox, ground_only=False, bridges=False):
    """Winter W3's lane sheet round a skin's box (snowroad.road_lines of the roads layer's cells within
    snowroad.LINE_MARGIN_M, in the anchor's frame): every part (ground_only: the ground parts, the banks'; bridges: the
    bridge parts, the banks' cut lines)."""
    import mapcells
    import snowroad
    m = snowroad.LINE_MARGIN_M
    x0, y0, x1, y1 = bbox
    gx = np.array([x0 - m, x1 + m, x0 - m, x1 + m])
    gy = np.array([y0 - m, y0 - m, y1 + m, y1 + m])
    la, lo, _ = frame.enu_to_geodetic(gx, gy, np.zeros(4))
    la, lo = np.asarray(la), np.asarray(lo)
    feats = []
    for key in mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max())):
        try:
            f = _s.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
        except Exception:
            import revisit
            revisit.fault()
            continue
        if f is not None:
            feats.append(f)
    surf = getattr(_s, "surface", None)
    return snowroad.road_lines(feats, frame, getattr(surf, "urban", None), getattr(_s, "widths", None), ground_only,
                               (x0 - m, y0 - m, x1 + m, y1 + m), bridges, whole=not ground_only or bridges)


def _fit_walk_banks(visual, collision, origin, ground, centers=()):
    """Sample both sweeps together before the geotile cut, in the same frame as the road.

    Leave the usual curb, ramp and crossfall intact. Compress excessive
    offsets smoothly towards a 6 cm sink or 26 cm reveal. A hard clamp
    would collapse vertical faces on a steep bank.
    """
    xy = np.concatenate((visual[:, :2], collision[:, :2], np.asarray(centers).reshape(-1, 2))) + origin[:2]
    z = ground(xy[:, 0], xy[:, 1]) - origin[2]
    for points, base in ((visual, z[:len(visual)]), (collision, z[len(visual):len(visual) + len(collision)])):
        offset = points[:, 2] - base
        excess = offset - np.clip(offset, -.04, .24)
        valid = np.isfinite(excess) & (excess != 0.)
        points[valid, 2] += excess[valid] / (1. + 50. * np.abs(excess[valid])) - excess[valid]
    return z


def _refine_walk_banks(mesh, base, centers=None):
    """Use the native conforming split on each steep material including brick.

    A slab rising 0.9 m can still cut across a bank between vertices.
    Scale the 2 m kernel to split edges above 0.8 m. Carry
    clearance as a vertex channel alongside UVs so new points can follow
    terrain without losing their position in the kerb profile.
    """
    import fast
    p, t, uv, m = mesh
    if not len(t):
        return mesh, np.empty(0)
    step = .8
    steep = np.ptp(p[:, 2]) > step
    families = np.unique(m[np.ptp(p[t, 2], axis=1) > step]) if steep else ()
    # The lean mesh can bridge a hump with nearly level endpoints. Select
    # these long faces for the same native split along each horizontal axis.
    buried = None
    if centers is not None:
        below = p[t, 2].mean(axis=1) < centers - .08
        if np.any(below) and np.any(np.ptp(p[t[below], :2], axis=1) > 2.):
            buried = below
    if not len(families) and buried is None:
        return mesh, np.empty(0)
    pts = np.array(p, dtype=np.float64, copy=True)
    tris = np.ascontiguousarray(t, np.int64)
    mats = np.ascontiguousarray(m, np.int32)
    attrs = np.column_stack((uv, p[:, 2] - base)).astype(np.float64, copy=False)
    if buried is not None:
        # Subdivision copies the face tag to its children, including on
        # neighbouring triangles split for conformity. Keep the material.
        tags = mats * 2 + buried
        selected = np.unique(tags[buried])
        for axis in (0, 1):
            pts[:, [axis, 2]] = pts[:, [2, axis]]
            for tag in selected:
                pts, tris, attrs, tags = fast._ef.cliff_detail_subdivide(pts, tris, attrs, tags, int(tag))
            pts[:, [axis, 2]] = pts[:, [2, axis]]
        mats = tags // 2
    if len(families):
        pts[:, 2] *= 2. / step
        for family in families:
            pts, tris, attrs, mats = fast._ef.cliff_detail_subdivide(pts, tris, attrs, mats, int(family))
        pts[:, 2] *= step / 2.
        pts[:len(p), 2] = p[:, 2]
    return (pts, tris, attrs[:, :2], mats.astype(m.dtype, copy=False)), attrs[len(p):, 2]


def _walk_meshes(builder, origin, ground):
    visual, lean = builder.arrays(), builder.col.arrays()
    if staging.ADAPTIVE:
        centers = lean[0][lean[1], :2].mean(axis=1)
        z = _fit_walk_banks(visual[0], lean[0], origin, ground, centers)
        a, b = len(visual[0]), len(lean[0])
        visual, rise = _refine_walk_banks(visual, z[:a])
        lean, contact = _refine_walk_banks(lean, z[a:a + b], z[a + b:])
        if len(rise) or len(contact):
            # Sample just the new vertices, in one call for both meshes.
            v, c = visual[0][a:], lean[0][b:]
            xy = np.concatenate((v[:, :2], c[:, :2])) + origin[:2]
            updated = ground(xy[:, 0], xy[:, 1]) - origin[2] + np.concatenate((rise, contact))
            for points, h in ((v, updated[:len(v)]), (c, updated[len(v):])):
                np.copyto(points[:, 2], h, where=np.isfinite(h))
    return visual, lean


def _write_bridge_skin(data, names, out_dir, vfs_dir, tile, frame, bridges, origin, drawn, q):
    """The approaches of the tile's model bridges (bridges: _tile_parts' bridge_inputs) on the anchor's ground (drawn):
    their collision and their road with its paint, where the mod places the model itself (roads.lua b3dmr "bridge")."""
    import cdae
    import geotiles
    import revisit
    import roadmesh
    import threedmr

    rotation, translation, _ = geotiles.placement(tile.frame, frame, (0., 0., 0.))
    collisions = []
    vertices, faces, uvs, materials, face_materials = [], [], [], [], []
    visual_base = 0
    for mid, pos, surf, tilt, approaches, paint in bridges:
        def place(xyz):
            return dnp.matmul(xyz + pos, rotation.T) + translation

        def ground(x, y):
            base = place(np.c_[x, y, np.zeros_like(x)])
            height = np.zeros(len(base))
            for _ in range(2):
                xy = base[:, :2] + height[:, None] * rotation[:2, 2]
                z = roadmesh.drawn_ground(frame, drawn, xy, q)
                height = (z - base[:, 2]) / rotation[2, 2]
            return height

        try:
            plate = threedmr.write_bridge_deck(None, mid, surf, tilt, approaches, ground, paint, part="approach")
        except pools.Abandoned:
            raise
        except Exception:
            log.warning("3dmr model %s: fitted bridge approach failed; using its standard deck", mid, exc_info=True)
            revisit.fault()
            plate = None
        if plate is None:
            plate = threedmr.write_bridge_deck(None, mid, surf, tilt, part="approach")
            if plate is None:       # (the content leaves approaches only to a bridge that has the standard ones)
                revisit.fault()
                log.warning("3dmr model %s: no approach to its deck", mid)
                continue
        collisions.append((place(plate["verts"]) - origin, plate["tris"], None))
        if "visual" in plate:
            p, t, uv, mats, tm = plate["visual"]
            for m in mats:
                if m not in materials:
                    materials.append(m)
            remap = np.asarray([materials.index(m) for m in mats])
            vertices.append(place(p) - origin)
            faces.append(t + visual_base)
            uvs.append(uv)
            face_materials.append(remap[tm])
            visual_base += len(p)
    if collisions:
        what = "modelRampCol"
        path = os.path.join(out_dir, names[what])
        if len(collisions) == 1:
            p, t, _ = collisions[0]
            cdae.write(path, p, t, collision_only=True, close=False)
        else:
            # Several model decks can exceed one mesh's 16-bit vertex limit. The drawn detail has zero area.
            p = np.repeat(collisions[0][0][:1], 3, axis=0)
            cdae.write(path, p, np.array([[0, 1, 2]]), collisions=collisions, close=False)
        data[what] = {"shape": f"{vfs_dir}/{names[what]}", "pos": list(origin)}
    if vertices:
        what = "modelRamp"
        cdae.write(os.path.join(out_dir, names[what]), np.concatenate(vertices), np.concatenate(faces),
                   uvs=np.concatenate(uvs), material=materials, tri_materials=np.concatenate(face_materials),
                   close=False, split_drawn=True)
        data[what] = {"shape": f"{vfs_dir}/{names[what]}", "pos": list(origin)}


def _geo_skin_build(aid, lat, lon, zoom, gx, gy, out_dir, vfs_dir, sidewalks, lift, q, content, wear=None, seat=None, input_dir=None):
    """Anchor aid's skin of geotile (gx, gy): the draped road surfaces (the road mesh and plazas: roadmesh.build on the
    anchor's lattice and height quantum q, follow) and the sidewalks (curbs on the drawn ground, their lean collision
    mesh), from the content's skin inputs mapped into the anchor's world, cut exactly at the tile's quad there (its
    corners bit-equal with the neighbours': no overlap, no gap). Written as rs_<aid>_<key>*; returns (vfs path of its
    JSON, {"lift": m}) or None without inputs."""
    import json
    import cdae
    import geotiles
    import roadmesh as roadmeshmod
    import roads as roadsmod
    import sidewalks as sidewalksmod
    _stages, mark = _stage_clock()
    tile = geotiles.geobox(gx, gy)
    inputs = _skin_inputs(tile.key, input_dir or out_dir, content)
    mark("inputs")
    if inputs is None:
        return None
    frame = geodesy.EnuFrame(lat, lon)
    g, _ = _s.anchor(aid, lat, lon)
    quad = np.asarray(geotiles.quad(frame, gx, gy), np.float64)
    qx0, qy0 = float(quad[:, 0].min()), float(quad[:, 1].min())
    qx1, qy1 = float(quad[:, 0].max()), float(quad[:, 1].max())
    bbox = (qx0, qy0, qx1, qy1)
    origin = (qx0, qy0, 0.0)

    def elev(la, lo):
        z = ground(frame, la, lo, _s.dem.sample(la, lo, zoom), g)
        return g.apply(la, lo, z, gradingmod.ROAD_LIFT) if g is not None else z
    tunnels = tunnel_profiles(aid, frame, elev, g)
    cell_fn = lambda key: _s.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")   # noqa: E731

    def drawn(la, lo):
        return roadsmod.block_arch_raise(tunnels, cell_fn, frame, la, lo, elev(la, lo),
                                         (qx0 - 8, qy0 - 8, qx1 + 8, qy1 + 8), elev)
    elev.seat = seat
    chunks = _map_chunks(tile.frame, frame, inputs.get("chunks") or [])
    ctx = _map_chunks(tile.frame, frame, inputs.get("ctx") or [])
    mark("map")
    import snowroad
    snow = snowroad.snow_of(wear)       # (winter W3: the paint, decks and sidewalks on their winter copies, the banks)
    snow_lines = snow_decks = None
    if snow is not None:
        snow_lines, snow_decks = _snow_lines(frame, bbox), _snow_lines(frame, bbox, bridges=True)
        chunks = snowroad.remap_chunks(chunks, snow_lines, snow, snow_decks)
        mark("snow")
    openings = roadsmod.mouth_openings(tunnels, cell_fn, frame, drawn, bbox, heightmap.SQUARE, q)
    mesh = roadmeshmod.build(frame, chunks, elev, origin, lift, clip=bbox, follow=True, q=q, drawn=drawn,
                             context=ctx, clip_poly=quad, openings=openings)
    mark("mesh")
    if not lift:                    # (detail mode, the road lift over the drawn block: the block draws the squares)
        mesh = _with_plazas(mesh, frame, bbox, elev, origin, getattr(_s, "surface", None), quad=quad)
    mesh = _with_rail_stations(mesh, frame, bbox, elev, origin, getattr(_s, "md", None), quad=quad,
                               drawn_fn=lambda xy: roadmeshmod.drawn_ground(frame, drawn, xy, q))
    mark("plazas")
    names = geo_names(tile.key, aid)
    data = {"v": roadsmod.VERSION, "key": tile.key, "anchorId": aid, "lift": round(float(lift), 3),
            "q": float(q) if q else 0.0}
    info = {"lift": float(lift)}
    bridges = inputs.get("bridge_inputs")
    if bridges:
        import revisit
        box = _bridge_ground_box(tile, frame, bridges)
        bridge_drawn, bridge_seat = _bridge_ground(aid, lat, lon, zoom, box, q)
        if bridge_seat is not None and (bridge_seat.key is None or not bridge_seat.cacheable):
            revisit.fault()
        _write_bridge_skin(data, names, out_dir, vfs_dir, tile, frame, bridges, origin, bridge_drawn, q)
        info["bridge"] = [inputs["bridge_hash"], box, _seat_mark(bridge_seat)]
        mark("model_bridges")
    if snow is not None and snowroad.rs_of(snow) is not None:
        data["rs"] = snowroad.RS_VERSION        # (the local road state's level materials: the mod makes them first)
    if snow is not None:
        bm = snowroad.bank_mesh(snow, _snow_lines(frame, bbox, True), snowroad.crossing_cuts(chunks), bbox,
                                lambda xy: roadmeshmod.drawn_ground(frame, drawn, xy, q), origin,
                                snow_decks)
        bm = _clip_mesh(bm, origin, quad) if bm is not None else None
        if bm is not None:
            cdae.write(os.path.join(out_dir, names["bank"]), bm[0], bm[1], uvs=bm[2], material=bm[3],
                       tri_materials=bm[4], object_name="bank")
            data["bank"] = {"shape": f"{vfs_dir}/{names['bank']}", "pos": list(origin)}
        mark("banks")
    # its pivot: the quad's centre at the median height of its road mesh (the mod moves a kept skin there at a rebase)
    pz = float(np.median(np.asarray(mesh[0], np.float64)[:, 2])) if mesh is not None and len(mesh[0]) else 0.0
    data["pivot"] = [round(float(quad[:, 0].mean()), 3), round(float(quad[:, 1].mean()), 3), round(pz, 3)]
    local_materials = set()
    def local_names(mats):
        local_materials.update(m for m in mats if not m.startswith("bne_rs_"))
        return [m if m.startswith("bne_rs_") else "bne_rs_local_" + m for m in mats]

    local = isinstance(wear, dict) and wear.get("local_skin")
    if mesh is not None:
        roadmeshmod.write(os.path.join(out_dir, names["road"]), mesh, materials=local_names(mesh[3]) if local else None)
        data["road"] = {"shape": f"{vfs_dir}/{names['road']}", "pos": list(origin)}
        # the puddles (roadwear.puddle_chunks): a mesh of their own, draped as the road's, which the mod draws only
        # while the ground is wet (roads.lua setPuddles)
        pmesh = roadmeshmod.build(frame, chunks, elev, origin, lift, clip=bbox, follow=True, q=q, drawn=drawn,
                                  clip_poly=quad, puddles=True, openings=openings) if any(c.get("puddle") for c in chunks) else None
        if pmesh is not None:
            roadmeshmod.write(os.path.join(out_dir, names["puddle"]), pmesh)
            # (with the spots the mod's aquaplaning looks the tyres up in: roadwear.puddle_spots)
            data["puddle"] = {"shape": f"{vfs_dir}/{names['puddle']}", "pos": list(origin),
                              "spots": roadwear.puddle_spots(chunks, pmesh, origin)}
        mark("puddles")
    elif chunks:                    # (no mesh: the mod's DecalRoads, as an anchor tile's)
        data["chunks"] = [dict(c, n=np.asarray(c["n"]).tolist()) if c.get("n") is not None else c
                          for c in chunks if not c.get("tube_only") and not c.get("tri") and not c.get("puddle")]
    walks = _map_walks(tile.frame, frame, inputs.get("walks") or []) if sidewalks else []
    if walks:
        def walk_ground(x, y):
            return roadmeshmod.drawn_ground(frame, drawn, np.c_[x, y], q)

        roadsmod.drape_walks(frame, elev, walks, walk_ground, banks=staging.ADAPTIVE)
        mark("drape")
        b = sidewalksmod.Builder(origin, collision=True, ground=walk_ground)
        for wk in walks:
            b.add_walk(wk, roadsmod.SIDEWALK["w"])
        mark("walks")
        if not b.empty():
            (P_, T_, UV_, M_), lean = _walk_meshes(b, origin, walk_ground)
            wm = _clip_mesh((P_, T_, UV_, list(b.materials), M_), origin, quad)
            if wm is not None and snow is not None:
                wm = snowroad.remap_walks(wm, snow_lines, origin, snow)
            if wm is not None:
                sidewalksmod.write_mesh(os.path.join(out_dir, names["walk"]), *wm[:3],
                                        local_names(wm[3]) if local else wm[3], wm[4])
                data["walk"] = {"shape": f"{vfs_dir}/{names['walk']}", "pos": list(origin)}
                if sidewalksmod.V2 and np.any(wm[4] == sidewalksmod.BRICK):
                    data["walk"]["townBrick"] = True
                P_, T_, UV_, M_ = lean
                cm = _clip_mesh((P_, T_, UV_, [sidewalksmod.MATERIALS[0]], M_), origin, quad)
                if cm is not None:
                    sidewalksmod.write_mesh(os.path.join(out_dir, names["walkcol"]), *cm[:3],
                                            sidewalksmod.MATERIALS[0], collision=True)
                    data["walkcol"] = {"shape": f"{vfs_dir}/{names['walkcol']}", "pos": list(origin)}
                boxes = roadsmod.collider_boxes(walks, None)
                if boxes.get("walk"):
                    data["colliders"] = {"walk": boxes["walk"]}
                    if "walkcol" in data:
                        data["colliders"]["walkcol"] = boxes["walk"]
    if local_materials:
        data["localMaterials"] = sorted(local_materials)
    if inputs.get("cliff_strips"):
        import cliffscene
        try:
            cliffscene.write_contacts(data, out_dir, vfs_dir, names, inputs["cliff_strips"], tile, frame, drawn, q)
        except Exception:
            log.exception("cliff contact strips omitted; keeping road skin")
            import revisit
            revisit.fault()
        mark("cliff_strips")
    mark("write")
    _write_bytes(os.path.join(out_dir, names["json"]), json.dumps(data, separators=(",", ":")).encode("utf-8"))
    _geo_stats["skins"] += 1
    return f"{vfs_dir}/{names['json']}", info


_geo_stats = {"content_built": 0, "content_hits": 0, "skins": 0, "skin_hits": 0, "exact": 0}


def geo_stats():
    """This process's road geotile counters (content built / from the revisit cache, skins, exact variants)."""
    return dict(_geo_stats)


def _geo_exact(aid, lat, lon, gx, gy, out_dir, vfs_dir, parts, zoom=None, q=None, follow=None, result=None):
    """Exact variants of geotile (gx, gy)'s parts for anchor aid (parts: {what: {pivot}}): each shape's vertices moved
    by s (z - pivot) (earthfast.cdae_shear; s = R^T c of geotiles.placement at the pivot), so the mod's rigid
    placement there lands them where the exact world map does. {what: vfs path of rx_<aid>_<key>_<what>.cdae}.
    BNE_ROADSYS=structures: the deck's rebuilt round its ground ends on the anchor's terrain lattice (_deck_handover;
    zoom: the anchor's DEM zoom, q its height quantum). follow: a list the deck's drivable tops before and after its
    hand-over are put in (_skin_follow)."""
    import fast
    import geotiles
    fast.require(geotiles.NEED_CONTENT, "cdae_shear")
    tile = geotiles.geobox(gx, gy)
    frame = geodesy.EnuFrame(lat, lon)
    names = geo_names(tile.key)
    out = {}
    import json
    try:
        with open(os.path.join(out_dir, names["json"]), encoding="utf-8") as f:
            data = json.loads(f.read())
    except (OSError, ValueError):
        return out
    for what, info in parts.items():
        e = data.get(what)
        src = os.path.join(out_dir, names.get(what, ""))
        if not isinstance(e, dict) or not os.path.exists(src):
            continue
        piv = float(info.get("pivot", e.get("pivot", 0.0)))
        r, _t, c = geotiles.placement(tile.frame, frame, (0.0, 0.0, piv))
        s = dnp.matmul(r.T, c)
        with open(src, "rb") as f:
            blob = fast._ef.cdae_shear(f.read(), float(e["pos"][2]), float(s[0]), float(s[1]), float(s[2]), piv)
        import roadsys
        if what == "deck" and roadsys.STRUCTURES and zoom is not None and q:
            try:
                blob = _deck_handover(blob, e["pos"], tile, frame, piv, aid, lat, lon, zoom, q, follow) or blob
            except (OSError, ValueError, OverflowError) as ex:
                log.warning("deck hand-over: geotile %s anchor %s: %s: %s", tile.key, aid, type(ex).__name__, ex)
                roadsys.HANDOVER_STATS["zone_errors"] += 1
                if isinstance(ex, OSError):
                    import revisit
                    revisit.fault()
        if what == "deck" and result is not None:
            import hashlib
            result["exact_deck_hash"] = hashlib.sha256(blob).hexdigest()
            result["exact_deck_pose"] = (e["pos"], piv)
        name = f"rx_{aid}_{tile.key}_{what}.cdae"
        _write_bytes(os.path.join(out_dir, name), blob)
        out[what] = f"{vfs_dir}/{name}"
        _geo_stats["exact"] += 1
    return out


def _seat_tops(gx, gy, frame, end_box, features):
    """Draw the selected end using the geotile's coordinates, clipping, ground and style."""
    import deckseat
    import geotiles
    import navgraph
    import roadsys
    st = _st()
    tile = geotiles.geobox(gx, gy)
    la, lo = geotiles.centre(gx, gy)
    country = navgraph.country_at(getattr(st.airports, "db", None), la, lo,
                                  getattr(st, "regional_poles", "off") != "off")
    x0, y0, x1, y1 = end_box
    lat, lon, h = frame.enu_to_geodetic(np.array([x0, x1, x1, x0]), np.array([y0, y0, y1, y1]), 0.)
    x, y, _ = tile.frame.geodetic_to_enu(lat, lon, h)
    local = (float(x.min()), float(y.min()), float(x.max()), float(y.max()))

    def make(layers):
        zoom = demmod.zoom_for(la, 1.25, demmod.FINE_ZOOM)
        elev = deckseat.tile_elev(tile.frame, st.dem.sample, zoom, _frame_grader(tile.frame), ground)
        return roadsys.deck_tops(tile.frame, tile.box, _bridges(None, tile.frame, elev), country, local, features, layers)

    return roadsys.deck_tops_kept((int(gx), int(gy), local, tuple(features), country), _roads_cell, make)


def _seat_for(frame, cell_fn, tunnels, elev, box, q):
    import deckseat
    import roads as roadsmod
    if q is None or not deckseat.active():
        return None

    def ground_for(end_box):
        def pre(la, lo):
            return roadsmod._block_arch_raise(tunnels, cell_fn, frame, la, lo, elev(la, lo), end_box)

        def cut(la, lo, before):
            return roadsmod._block_ground_cut(tunnels, cell_fn, frame, la, lo, before, end_box)
        return pre, cut

    return deckseat.Seat(frame, cell_fn, ground_for, q, _seat_tops, box)


def _anchor_drawn(aid, lat, lon, zoom, box):
    """(frame, drawn, cell_fn, pre, tunnels) of anchor aid: drawn(la, lo) its physics ground (geodetic m) as its terrain blocks and
    skins have it (_build's gen, _geo_skin_build's drawn: the DEM at its zoom, the sea, its grading, the arches' raise
    over the anchor-frame box and the deck ends' drop)."""
    import roads as roadsmod
    frame = geodesy.EnuFrame(lat, lon)
    g, _ = _s.anchor(aid, lat, lon)

    def elev(la, lo):
        z = ground(frame, la, lo, _s.dem.sample(la, lo, zoom), g)
        return g.apply(la, lo, z, gradingmod.ROAD_LIFT) if g is not None else z
    tunnels = tunnel_profiles(aid, frame, elev, g)
    cell_fn = lambda key: _s.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")   # noqa: E731

    def drawn(la, lo):
        return roadsmod.block_arch_raise(tunnels, cell_fn, frame, la, lo, elev(la, lo), box, elev)

    def pre(la, lo):            # (drawn before the road system's cut: the hand-over's lowering is pre - drawn)
        return roadsmod._block_arch_raise(tunnels, cell_fn, frame, la, lo, elev(la, lo), box)
    pre.elev = elev             # (666: the ground the abutment's seat decides by, roadsys.ground_lowering's pre)

    def unseated(la, lo):       # (666: drawn as without the abutment's seat: the hand-over's choices are made on it)
        return roadsmod.block_arch_raise(tunnels, cell_fn, frame, la, lo, elev(la, lo), box)
    pre.unseated = unseated
    return frame, drawn, cell_fn, pre, tunnels


HANDOVER_GRID_MAX = 400_000     # lattice nodes one deck's hand-over may read (beyond: the sheared deck as it was)


def _deck_handover(blob, pos, tile, frame, piv, aid, lat, lon, zoom, q, follow=None):
    """The deck's exact variant (blob: its sheared shape) rebuilt round its ground ends on anchor aid's terrain lattice
    (BNE_ROADSYS=structures, native/roadsys handover.rs zone): the lattice nodes round each end (roadsys.ends_for_box)
    read as the anchor's terrain blocks read them (heightmap.surface over its drawn ground, quantised by q; their drop,
    roadsys.handover_drop, from the same points), the shape placed rigidly in the anchor's world as the mod places it
    (geotiles.placement), rebuilt there and placed back. Returns the new shape's bytes, or None (no ground end near it,
    a shape it does not take). follow: a list (old tops, new tops) is appended to, the drivable tops' up faces (k, 3, 3)
    in the anchor's world before and after (_skin_follow: the road drawn over them follows the rebuilt slab)."""
    import cdae
    import fast
    import geotiles
    import roadmesh as roadmeshmod
    import roads as roadsmod
    import roadsys
    import roadsurf3
    fast.require(roadsys.STRUCTURES_KERNEL, "roadsys_handover_zone")
    shape = cdae.decode(blob)
    meshes = [m for m in shape["meshes"] if m.get("type") == 0]
    names = [m["name"] for m in shape["materials"]]
    # (a tunnel's floor slab is the deck's concrete, DECK_SIDE, its road drawn over it: the box mouths' pass takes that.
    # It has a slot of its own beside a bridge's, roadmesh.floor_slot: each pass is given its own structure alone, the
    # other's triangles stay as they are. The written shape has no unused slots: a floor alone reads back as one DECK_SIDE
    # slot and no DECK_TOP; DECK_TOP with no second slot is a shape without a floor, nothing of it the mouths')
    floor = roadmeshmod.floor_slot(names)
    mouths = roadsmod.MOUTH_HANDOVER and roadmeshmod.DECK_SIDE in names
    tops = (names.index(roadmeshmod.DECK_TOP) if roadmeshmod.DECK_TOP in names else None,
            None if not mouths or (floor is None and roadmeshmod.DECK_TOP in names) else
            floor if floor is not None else names.index(roadmeshmod.DECK_SIDE))
    if not meshes or tops == (None, None):
        return None
    geometry = cdae.drawn_triangles(meshes)
    if geometry is None:
        return None
    P, UV, T, M = geometry
    rot, off, _c = geotiles.placement(tile.frame, frame, (0.0, 0.0, piv))
    W = dnp.matmul(P + np.asarray(pos, np.float64), rot.T) + off
    x0, y0 = float(W[:, 0].min()), float(W[:, 1].min())
    x1, y1 = float(W[:, 0].max()), float(W[:, 1].max())
    fr, drawn, cell_fn, pre, tunnels = _anchor_drawn(aid, lat, lon, zoom, (x0 - 60.0, y0 - 60.0, x1 + 60.0, y1 + 60.0))
    # the decks' ground ends, then (roads.MOUTH_HANDOVER) the underwater boxes' mouths: the floor slab's ends
    box = (x0, y0, x1, y1)
    def deck_ends(bounds):
        return roadsys.ends_for_box(fr, cell_fn, bounds)

    def mouth_ends(bounds):
        return roadsmod.mouth_ends(tunnels, cell_fn, fr, bounds)
    got = None
    W0, T0, M0 = W, T, M
    for top, resolve in zip(tops, (deck_ends, mouth_ends)):
        ends = resolve(box) if top is not None else None
        if ends is None or not ends.count():
            continue
        ref = None
        if top == tops[1] and top != tops[0]:
            # (a box's mouth: the whole floor as the reference top and the tile's quad, so a tile's piece of the slab
            # hands over as the whole slab does and each lattice square's polygon is made once; handover.rs ZoneRef)
            ref = (roadsmod.mouth_tops(tunnels, cell_fn, fr, box),
                   [[float(a), float(b)] for a, b in np.asarray(geotiles.quad(fr, tile.gx, tile.gy, tile.z), np.float64)])
        own = np.ones(len(M), bool) if floor is None else (M == floor) == (top == floor)
        new = _handover_zone(ends, W, UV, T[own], M[own], top, fr, drawn, cell_fn, pre, tunnels, box, q, aid, tile, ref,
                             resolve)
        if new is not None:
            if not own.all():
                new = (np.vstack((new[0], W)), np.vstack((new[1], UV)), np.vstack((new[2], T[~own] + len(new[0]))),
                       np.concatenate((new[3], M[~own])))
            W, UV, T, M = got = new
    if got is None:
        return None
    if follow is not None:
        top_ids = [t for t in tops if t is not None]
        if mouths:                      # (as without a slot of the floors': all the concrete)
            top_ids.append(names.index(roadmeshmod.DECK_SIDE))
        follow.append((_up_faces(W0, T0, M0, top_ids), _up_faces(W, T, M, top_ids)))
    back = dnp.matmul(np.asarray(W, np.float64) - off, rot) - np.asarray(pos, np.float64)
    return cdae.encode(back, np.asarray(T, np.int64), uvs=np.asarray(UV, np.float64), material=names,
                       tri_materials=np.asarray(M, np.int64), object_name="road", unaligned=True,
                       split_drawn=roadmeshmod.SURFACE_V2 or roadsurf3.ON)


def _up_faces(W, T, M, mats):
    """(k, 3, 3) the up-facing triangles of soup (W, T, M) whose material is one of mats."""
    W, T, M = np.asarray(W, np.float64), np.asarray(T, np.int64), np.asarray(M, np.int64)
    t = W[T[np.isin(M, np.asarray(mats, np.int64))]]
    if not len(t):
        return np.zeros((0, 3, 3))
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    # (n_z over 0.45 of |n|, squared: elementwise only, no platform norm)
    return t[(n[:, 2] > 0) & (n[:, 2] * n[:, 2] > 0.2025 * (n[:, 0] * n[:, 0] + n[:, 1] * n[:, 1] + n[:, 2] * n[:, 2]))]


SKIN_RIDE_M = 0.08          # m over a deck's top a vertex of the road drawn on it lies at most (DECK_SKIN, the markings')


def _skin_follow(path, pos, follow):
    """(t1k) The skin's road shape at path (pos: its entry's place in the anchor's world) with every vertex riding a
    deck top the hand-over rebuilt (follow: _deck_handover's (old, new) tops) moved with it: on the rebuilt top at its
    own height over the old one (its skin or marking's lift). The slab's ends at an underwater box's mouth came 2-3 cm
    lower than the road drawn over them (the hand-over's blend of the end's mismatch); the mouth trace rode the drawn
    surface inside and the slab outside, a row jump at six mouths. Only the vertices over a face the hand-over made
    move. Returns whether the file changed."""
    import cdae
    olds = [f[0] for f in follow if len(f[0])]
    news = [f[1] for f in follow if len(f[1])]
    if not olds or not news:
        return False
    old, new = np.concatenate(olds), np.concatenate(news)
    okey = {tuple(np.round(t, 4).ravel()) for t in old}
    nkey = {tuple(np.round(t, 4).ravel()) for t in new}
    made = np.array([tuple(np.round(t, 4).ravel()) not in okey for t in new], bool)
    gone = np.array([tuple(np.round(t, 4).ravel()) not in nkey for t in old], bool)
    if not made.any() and not gone.any():
        return False
    box = np.concatenate([new[made], old[gone]])        # (where the hand-over made faces or took them away)
    bx0, by0 = box[:, :, 0].min(1), box[:, :, 1].min(1)
    bx1, by1 = box[:, :, 0].max(1), box[:, :, 1].max(1)

    def heights(tris, x, y):
        a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
        d = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])
        ok = np.abs(d) > 1e-12
        d = np.where(ok, d, 1.0)
        w1 = ((x - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (y - a[:, 1])) / d
        w2 = ((b[:, 0] - a[:, 0]) * (y - a[:, 1]) - (x - a[:, 0]) * (b[:, 1] - a[:, 1])) / d
        m = ok & (w1 >= -1e-9) & (w2 >= -1e-9) & (w1 + w2 <= 1.0 + 1e-9)
        return (a[:, 2] + w1 * (b[:, 2] - a[:, 2]) + w2 * (c[:, 2] - a[:, 2]))[m]

    def fn(_k, v):
        w = v.astype(np.float64) + np.asarray(pos, np.float64)
        out = v.copy()
        hit = False
        near = np.flatnonzero((w[:, 0] >= bx0.min()) & (w[:, 0] <= bx1.max()) & (w[:, 1] >= by0.min()) & (w[:, 1] <= by1.max()))
        for i in near:
            x, y, z = w[i]
            if not ((bx0 <= x) & (bx1 >= x) & (by0 <= y) & (by1 >= y)).any():
                continue
            so = (old[:, :, 0].min(1) <= x) & (old[:, :, 0].max(1) >= x) & (old[:, :, 1].min(1) <= y) & (old[:, :, 1].max(1) >= y)
            zo = heights(old[so], x, y)
            dz = z - zo
            dz = dz[(dz >= -0.002) & (dz <= SKIN_RIDE_M)]
            if not len(dz):
                continue
            ride = float(dz.min())
            zref = z - ride
            sn = (new[:, :, 0].min(1) <= x) & (new[:, :, 0].max(1) >= x) & (new[:, :, 1].min(1) <= y) & (new[:, :, 1].max(1) >= y)
            zn = heights(new[sn], x, y)
            zn = zn[np.abs(zn - zref) <= 0.5]
            if not len(zn):
                # (the slab cleared there, the squares before a mouth's drop: left as it was. On the lattice's ground
                # its vertices, a triangle apart, sank it 6 cm under the terrain between them at Burnley's Domain
                # tunnel, a mouth jump of the drawn road alone)
                continue
            znew = float(zn[np.argmin(np.abs(zn - zref))])
            if abs(znew - zref) > 1e-5:
                out[i, 2] = np.float32(znew + ride - float(pos[2]))
                hit = True
        return out if hit else None
    try:
        with open(path, "rb") as f:
            b = f.read()
        got = cdae.patch_verts(b, fn)
    except (OSError, ValueError) as ex:
        log.warning("skin follow: %s: %s: %s", path, type(ex).__name__, ex)
        return False
    if got is b:
        return False
    _write_bytes(path, got)
    return True


def _end_groups(boxes, s):
    """Connected end boxes, including the lattice square shared by adjacent boxes."""
    import fast
    fast.require(671, "roadsys_end_groups")
    return [[boxes[i] for i in group] for group in fast._ef.roadsys_end_groups(boxes, s)]


def _group_grid(boxes, s):
    bounds = np.asarray(boxes)
    x0, y0 = bounds[:, :2].min(axis=0)
    x1, y1 = bounds[:, 2:].max(axis=0)
    i, j = int(np.floor(x0 / s)), int(np.floor(y0 / s))
    return (x0, y0, x1, y1), (i, j, int(np.floor(x1 / s)) - i + 2, int(np.floor(y1 / s)) - j + 2)


def _handover_zone(ends, W, UV, T, M, top, fr, drawn, cell_fn, pre, tunnels, box, q, aid, tile, ref=None, resolve=None):
    """_deck_handover's zone for one set of ends (the decks' ground ends; the underwater boxes' mouths): the shape's
    soup (W in the anchor's world, UV, T, M; top: its drivable top's material) rebuilt round them on the anchor's
    lattice, or None (no end's box near it, a lattice too large, no hand-over square)."""
    import heightmap
    s = float(heightmap.SQUARE)
    boxes = sorted(set(map(tuple, ends.boxes(2.0 * s))))
    # Keep overlapping ends in one native call. Only these ends can compete for a lattice
    # square. A distant slab must never change the grid budget or the shape of their grid.
    result = None
    handled = set()
    for group in _end_groups(boxes, s):
        if handled.intersection(group) or not any(
                b[2] >= box[0] and b[0] <= box[2] and b[3] >= box[1] and b[1] <= box[3] for b in group):
            continue
        try:
            local = ends
            # A clipped shape may see only the first members of a connected group.
            # Extend discovery to the entire group's footprint before deciding its budget.
            while resolve is not None:
                extent, (_, _, nx, ny) = _group_grid(group, s)
                if nx * ny > HANDOVER_GRID_MAX:
                    break
                if extent[0] >= box[0] and extent[1] >= box[1] and extent[2] <= box[2] and extent[3] <= box[3]:
                    break
                local = resolve(extent)
                if local is None:
                    break
                seen = set(group)
                candidates = seen.union(map(tuple, local.boxes(2. * s)))
                group = next(g for g in _end_groups(sorted(candidates), s) if seen.intersection(g))
                if len(seen) == len(group):
                    break
            handled.update(group)
            if local is None:
                continue
            new = _handover_group(local, W, UV, T, M, top, fr, drawn, cell_fn, pre, tunnels, sorted(group), q, aid, tile, ref)
        except OSError:
            import revisit
            revisit.fault()
            continue
        except (ValueError, OverflowError) as ex:
            log.warning("invalid deck hand-over on %s: %s", tile.key, ex)
            continue
        if new is not None:
            W, UV, T, M = result = new
    return result


def _handover_group(ends, W, UV, T, M, top, fr, drawn, cell_fn, pre, tunnels, boxes, q, aid, tile, ref):
    import deckseat
    import fast
    import heightmap
    import roadmesh as roadmeshmod
    import roads as roadsmod
    import roadsys
    s = float(heightmap.SQUARE)
    (gx0, gy0, gx1, gy1), (i0, j0, nx, ny) = _group_grid(boxes, s)
    if nx <= 1 or ny <= 1 or nx * ny > HANDOVER_GRID_MAX:
        return None
    zg = np.full((ny, nx), np.nan)
    dg = np.full((ny, nx), np.nan)
    zp = None                   # (666: the unseated lattice where a node is seated, quantised as the terrain is)
    seat = None                 # (666: the seat's plan, the terrain's: deckseat.Seat)
    rais = {}
    if deckseat.active():
        seat = _seat_for(fr, cell_fn, tunnels, pre.elev, (gx0, gy0, gx1, gy1), q)
        rais = seat.raises((gx0, gy0, gx1, gy1))
    for b in boxes:
        a0, a1 = max(int(np.floor(b[0] / s)) - i0, 0), min(int(np.floor(b[2] / s)) + 1 - i0, nx - 1)
        b0, b1 = max(int(np.floor(b[1] / s)) - j0, 0), min(int(np.floor(b[3] / s)) + 1 - j0, ny - 1)
        if a1 < a0 or b1 < b0:
            continue
        keep = {}
        xs = heightmap.lattice_coords(i0 + a0, a1 - a0 + 1)
        ys = heightmap.lattice_coords(j0 + b0, b1 - b0 + 1)
        if roadsys.CEIL:
            # (M5: a node the ceiling lowers is the deck's as a dropped one is; 666: the lattice as without the seat,
            # through the terrain's own path and quantisation, then the seat's raise at its planned nodes, exactly as
            # the terrain block's final pass raises them; the zone decides by the unseated one, zpre)
            el, u = heightmap.surface(fr, pre.unseated, xs, ys, keep)
            u = np.asarray(u, np.float64)
            low = np.asarray(pre(np.asarray(keep["lat"], np.float64), np.asarray(keep["lon"], np.float64)),
                             np.float64).reshape(u.shape) - np.asarray(el, np.float64).reshape(u.shape)
            R = np.zeros(u.shape)
            for (i, j), d in rais.items():
                if a0 <= i - i0 <= a1 and b0 <= j - j0 <= b1:
                    R[j - j0 - b0, i - i0 - a0] = d
            zq = np.rint((u + R) * (1.0 / q)) * q
            dr = low - R
            if (R > 0.0).any():
                if zp is None:
                    zp = np.full((ny, nx), np.nan)
                zp[b0:b1 + 1, a0:a1 + 1] = np.where(R > 0.0, np.rint(u * (1.0 / q)) * q, np.nan)
        else:
            _el, u = heightmap.surface(fr, drawn, xs, ys, keep)
            zq = np.rint(np.asarray(u, np.float64) * (1.0 / q)) * q
            dr = roadsys.handover_drop(fr, cell_fn, keep["lat"], keep["lon"])
            if roadsmod.MOUTH_HANDOVER:     # (a node a box's mouth lowers is its floor slab's, as a dropped one is the deck's)
                md = roadsmod.mouth_drop(tunnels, cell_fn, fr, keep["lat"], keep["lon"], (gx0, gy0, gx1, gy1))
                if md is not None:
                    dr = np.asarray(dr, np.float64).reshape(zq.shape) + np.asarray(md, np.float64).reshape(zq.shape)
        zg[b0:b1 + 1, a0:a1 + 1] = zq
        dg[b0:b1 + 1, a0:a1 + 1] = np.asarray(dr, np.float64).reshape(zq.shape)
    if os.environ.get("BNGE_HANDOVER_DUMP"):    # (probes: the zone's whole input, for `roadsys handover` elsewhere)
        with open(os.path.join(os.environ["BNGE_HANDOVER_DUMP"], f"ho_{aid}_{tile.key}.rsho"), "wb") as f:
            f.write(fast._ef.roadsys_handover_input(
                ends, np.ascontiguousarray(W), np.ascontiguousarray(UV), np.ascontiguousarray(T), np.ascontiguousarray(M),
                top, i0, j0, s, np.ascontiguousarray(zg), np.ascontiguousarray(dg), float(roadmeshmod.DECK_TOP_TILE_M),
                None if zp is None else np.ascontiguousarray(zp)))
    p2, uv2, t2, m2, stats = fast._ef.roadsys_handover_zone(
        ends, np.ascontiguousarray(W), np.ascontiguousarray(UV), np.ascontiguousarray(T), np.ascontiguousarray(M), top,
        i0, j0, s, np.ascontiguousarray(zg), np.ascontiguousarray(dg), float(roadmeshmod.DECK_TOP_TILE_M),
        ref_tops=ref[0] if ref is not None else None, own=ref[1] if ref is not None else None,
        zpre=zp, tops=seat.tops((gx0, gy0, gx1, gy1)) if seat is not None and ref is None else None)
    import json
    st = json.loads(stats)
    roadsys.HANDOVER_STATS["zones"] += int(st.get("squares_h", 0) > 0)
    if not st.get("squares_h"):
        return None
    log.debug("deck hand-over: geotile %s anchor %s: %s", tile.key, aid, stats)
    if os.environ.get("BNGE_HANDOVER_DUMP"):    # (probes: the ends, the lattice's drops and the zone's counts)
        with open(os.path.join(os.environ["BNGE_HANDOVER_DUMP"], f"ho_{aid}_{tile.key}.json"), "w") as f:
            f.write(json.dumps({"ends": ends.points(), "stats": st, "i0": i0, "j0": j0, "s": s,
                                "drop": np.nan_to_num(dg, nan=-1.0).round(3).tolist(),
                                "z": np.nan_to_num(zg, nan=-1.0).round(4).tolist()}))
    return (np.ascontiguousarray(np.asarray(p2, np.float64)), np.ascontiguousarray(np.asarray(uv2, np.float64)),
            np.ascontiguousarray(np.asarray(t2, np.int64)), np.ascontiguousarray(np.asarray(m2, np.int64)))


URGENT_PHOTO_M = 500.0      # a road geotile whose centre is this near its anchor's place: its roof photo fetched urgent


def _geo_near(gx, gy, lat, lon):
    """Is geotile (gx, gy)'s centre within URGENT_PHOTO_M of (lat, lon) (the anchor's place: the car's)?"""
    try:
        import geotiles
        la, lo = geotiles.centre(gx, gy)
        dy = (float(la) - float(lat)) * 111320.0
        dx = (float(lo) - float(lon)) * 111320.0 * dmath.cos(math.radians(float(lat)))
        return math.hypot(dx, dy) <= URGENT_PHOTO_M
    except Exception:           # (no urgency rather than no tile)
        return False


def _publish_skin(private, out_dir, vfs_dir, names, info, follow):
    """Apply the exact deck in private, then stage the bytes and their immutable manifest."""
    data = json.loads((Path(private) / names["json"]).read_bytes())
    if follow and "road" in data:
        _skin_follow(os.path.join(private, names["road"]), data["road"]["pos"], follow)
    if staging.REUSE and staging.ADAPTIVE:
        # The native writer names each immutable shape by SHA-256 and
        # skips an existing one. Seed these names only after deck edits.
        for what, name in names.items():
            entry = data.get(what)
            if isinstance(entry, dict) and "shape" in entry and roadassets.eligible(name):
                roadassets.seed_skin(private, out_dir, name)
    path, digest, files = staging._native.publish_skin(private, out_dir, vfs_dir, data, names, staging.replace)
    return path, dict(info, h=digest, names=files)


def roads_geo(aid, lat, lon, zoom, gx, gy, gzoom, out_dir, vfs_dir, sidewalks, lift, buildings, left_hand, mph, q,
              gas_stations, buried=0.0, lamp_region=None, country=None, content=True, skin=True, exact=None, pole_profile=None,
              de_junctions=False, towns_on=False, wear=None, deck_follow=None):
    """earthd.Server.build_roads_geo here (road-tile pool): geotile (gx, gy)'s content (content: built in its own
    frame, or from the revisit cache; gzoom its DEM zoom, the rules its own place's), anchor aid's skin (skin) and its
    parts' exact variants for that anchor (exact: {what: {pivot}}, or "auto": those of the content built here that its
    rigid placement would leave off, roads.geo_exact_auto). Returns {"content": (vfs path, chunks, info,
    fuel pads) or None, "skin": (vfs path, info) or None, "exact": {what: vfs path}, "stages": {...}}."""
    watch = _stack_watch(f"road geotile {gx}_{gy}")
    chk = _abandon_check(out_dir, aid)      # (given up once a teleport leaves aid: pools.Abandoned)
    chk.__enter__()
    workspace = ExitStack()
    try:
        out = {"content": None, "skin": None, "exact": {}, "stages": {}}
        t0 = time.perf_counter()
        c0 = time.process_time()

        near = _geo_near(gx, gy, lat, lon)

        def build_content(fresh=False):
            if out["content"] is not None and not fresh:
                return out["content"]
            import buildings as buildingsmod
            with buildingsmod.urgent_photos(near):      # (the tiles round the car: their roof photos first)
                got = _geo_content(gx, gy, gzoom, out_dir, vfs_dir, buildings, left_hand, mph, gas_stations, buried,
                                   lamp_region, country, pole_profile, de_junctions=de_junctions, towns_on=towns_on,
                                   wear=wear, fresh=fresh,
                                   compact_inputs=skin and staging.REUSE and staging.ADAPTIVE)
            if out["content"] is not None:      # (built anew for the skin: this one's files are in out_dir now)
                out["content"] = got
            return got
        if content:
            out["content"] = build_content()
            out["stages"]["content"] = last_tile_stages()
            import roadsys
            if roadsys.SHADOW:      # (BNE_ROADSYS=shadow: the new road product built again in the background)
                roadsys.enqueue(gx, gy, _s.md, _s.dem, _s.cache_dir, country)
        t1, c1 = time.perf_counter(), time.process_time()
        isolated = isinstance(wear, dict) and (wear.get("isolate_skin") or wear.get("local_skin"))
        private = workspace.enter_context(tempfile.TemporaryDirectory(prefix="bnge-rskin-")) if isolated and skin else out_dir
        if skin:
            import geotiles
            ckey = _geo_content_key(geotiles.geobox(gx, gy).key, gzoom, buildings, left_hand, mph, gas_stations, buried,
                                    lamp_region, country, pole_profile=pole_profile,
                                    models_dir=os.path.dirname(out_dir), de_junctions=de_junctions, towns_on=towns_on,
                                    wear=wear)
            import revisit
            skin_wear = wear
            if isolated and "display_snow" in wear:
                # An intermediate presentation never enters the persistent cache.
                if revisit.stale_only():
                    raise revisit.StaleMiss("rskin")
                skin_wear, ckey = dict(wear, snow=wear["display_snow"]), None
            out["skin"] = _geo_skin(aid, lat, lon, zoom, gx, gy, private, vfs_dir, sidewalks, lift, q, build_content,
                                    ckey, skin_wear, input_dir=out_dir,
                                    models=bool(_models_key(geotiles.geobox(gx, gy).frame, geotiles.geobox(gx, gy).box,
                                                            os.path.dirname(out_dir), buildings)))
            if out["skin"] is not None and isolated and wear.get("road_state_complete") is False:
                out["skin"][1]["complete"] = False
            out["stages"]["skin"] = last_tile_stages()
        t2, c2 = time.perf_counter(), time.process_time()
        if exact == "auto":             # (a fresh content: the parts its anchor needs exact, roads.geo_exact_auto)
            import geotiles
            import roads as roadsmod
            info = out["content"][2] if out["content"] is not None else {}
            exact = roadsmod.geo_exact_auto(geotiles.frame(gx, gy), geodesy.EnuFrame(lat, lon), info.get("parts"))
        follow = []
        if exact:
            import revisit
            with revisit.scope() as exact_reads:
                out["exact"] = _geo_exact(aid, lat, lon, gx, gy, out_dir, vfs_dir, exact, zoom, q, follow,
                                          result=out if isolated else None)
            if exact_reads.n or exact_reads.lidar:
                out["exact_short"] = True
            if not isolated and follow and skin and out.get("skin") is not None:
                # (t1k: the road drawn over the deck follows its hand-over's rebuilt top: the skin written just now,
                # its digest with the change, so a skin sent before is sent again)
                import geotiles
                import json
                names = geo_names(geotiles.geobox(gx, gy).key, aid)
                try:
                    with open(os.path.join(out_dir, names["json"]), encoding="utf-8") as f:
                        ent = json.loads(f.read()).get("road")
                except (OSError, ValueError):
                    ent = None
                if isinstance(ent, dict) and _skin_follow(os.path.join(out_dir, names["road"]), ent.get("pos", (0, 0, 0)), follow):
                    info = out["skin"][1]
                    if isinstance(info, dict) and info.get("h"):
                        import hashlib
                        with open(os.path.join(out_dir, names["road"]), "rb") as f:
                            info["h"] = hashlib.sha1((info["h"] + "|").encode() + f.read()).hexdigest()[:16]
        if isolated:
            import geotiles
            import roadsys
            names = geo_names(geotiles.key(gx, gy), aid)
            if roadsys.STRUCTURES:
                if exact and "deck" in exact:
                    out["deck_follow"] = None
                    if follow:
                        import io
                        buf = io.BytesIO()
                        np.savez(buf, old=follow[0][0], new=follow[0][1])
                        basename = names["json"].replace(".json", "_follow.npz")
                        out["deck_follow"], _ = staging._native.skin_blob(out_dir, basename, buf.getvalue(), staging.replace)
                elif skin and deck_follow and not out["content"]:
                    with np.load(Path(out_dir) / deck_follow, allow_pickle=False) as saved:
                        follow = [(saved["old"], saved["new"])]
            if out["skin"] is not None:
                out["skin"] = _publish_skin(private, out_dir, vfs_dir, names, out["skin"][1], follow)
        out["time"] = {"content_s": t1 - t0, "content_cpu": c1 - c0, "skin_s": t2 - t1, "skin_cpu": c2 - c1,
                       "exact_s": time.perf_counter() - t2}
        return out
    finally:
        workspace.close()
        chk.__exit__()
        watch.cancel()


TOWNS_MARGIN_M = 400.0      # m around a road tile whose communes its town signs read (a road's state is read along it)


def town_signs(frame, tx, ty, out_dir, vfs_dir, faces):
    """roads.build_tile's towns for a road tile here (townsigns.Towns.maker, the process's own Towns: each commune's
    agglomeration made once), or None when there is no land cover (the caller asks only with the town signs on:
    townentry.enabled)."""
    if _s.md is None or _s.surface is None:
        return None
    if getattr(_s, "towns", None) is None:
        _s.towns = townsignsmod.Towns(_s.md, _s.surface)
    import roads as roadsmod
    return _s.towns.maker(frame, roadsmod.cells_of_tile(frame, tx, ty, TOWNS_MARGIN_M), out_dir, vfs_dir, faces)


def _ground_at(frame, elev, xy):
    """The ground's heights (frame z) at the points xy (n, 2) under elev(lat, lon)."""
    la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], np.zeros(len(xy)))
    return np.asarray(frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))[2], np.float64)


def _median_rows(frame, near_roads, box, elev, left_hand, country, mapped, tx, ty, decks=(), custom=()):
    """The median barriers' Forest rows of a road tile (medians.tile_rows; none where the mapped rows have one; decks:
    the bridges' parts near it), [] if they fail (logged: the tile goes on without them)."""
    import medians
    try:
        rows = medians.tile_rows(frame, near_roads, box, elev, left_hand, country, mapped, decks, custom)
        import euguardrails
        return euguardrails.localize(frame, rows)
    except Exception as ex:
        log.warning("median barriers: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        return []


def _drop_rows(frame, near_roads, box, elev, mapped, tx, ty, decks=()):
    """The estimated rails on a drop's side of a rural road (droprails.tile_rows, BNE_DROP_RAILS), [] if off or they
    fail (logged)."""
    import droprails
    if not droprails.enabled():
        return []
    try:
        import euguardrails
        return euguardrails.localize(frame, droprails.tile_rows(frame, near_roads, box, elev, mapped, decks))
    except Exception as ex:
        log.warning("drop rails: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        return []


def _kantstolpe_rows(frame, near_roads, box, elev, country, mapped, tx, ty):
    """Sweden's roadside posts' Forest rows of a road tile (kantstolpar.tile_rows), [] if they fail (logged)."""
    import kantstolpar
    try:
        return kantstolpar.tile_rows(frame, near_roads, box, elev, country, mapped)
    except Exception as ex:
        log.warning("kantstolpar: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        return []


def _wide_ways(wide, frame, cell_fn, box, urban, widths, left_hand, tx, ty):
    """motesfri._ways of a tile, read once in dict wide."""
    import motesfri
    import roads as roadsmod
    if "ways" not in wide:
        cells = [cell_fn(k) for k in roadsmod.cells_of_tile(frame, tx, ty, motesfri.REACH_M)]
        wide["ways"] = motesfri._ways(frame, cells, box, urban, widths, left_hand)
    return wide["ways"]


def _sign_rows(frame, cell_fn, near_roads, nodes, box, elev, urban, widths, left_hand, country, tx, ty, wide=None):
    """Sweden's signs' Forest rows of a road tile (sesigns.tile_rows; only there are the wider cells read), [] if they
    fail (logged). After every barrier's rows: medians takes all that come before them for barriers."""
    import sesigns
    try:
        if str(country or "").upper() not in sesigns.COUNTRIES:
            return []
        ways = None
        if sesigns.wanted(country, near_roads):
            ways = _wide_ways({} if wide is None else wide, frame, cell_fn, box, urban, widths, left_hand, tx, ty)
        return sesigns.tile_rows(frame, ways, near_roads, nodes, box, elev, country)
    except Exception as ex:
        log.warning("signs: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        return []


def _motesfri_rows(frame, cell_fn, near_roads, box, elev, urban, widths, left_hand, country, mapped, tx, ty, chunks=None,
                   wide=None):
    """The centre barriers' Forest rows of a road tile on Sweden's 2+1 roads (motesfri.tile_rows; only there are the
    wider cells read), [] if they fail (logged: the tile goes on without them). chunks gets the lane drops' arrows and
    its lines bent to them."""
    import motesfri
    try:
        if not motesfri.wanted(country, near_roads):
            return []
        ways = _wide_ways({} if wide is None else wide, frame, cell_fn, box, urban, widths, left_hand, tx, ty)
        if chunks is not None:
            motesfri.bend_lines(chunks, ways)
            chunks.extend(motesfri.drop_marks(ways, box))
        return motesfri.tile_rows(frame, None, box, elev, urban, widths, left_hand, mapped, ways)
    except Exception as ex:
        log.warning("2+1 centre barriers: tile %s_%s: %s: %s", tx, ty, type(ex).__name__, ex)
        return []


PLAZA_GEO_MARGIN_M = 12.0    # m past a geotile's quad its skin's plazas are made (then cut exactly at the quad)


US_LOOK_CELL_M = 256.0      # m: a block's US squares are read from the photo by cells of this size (a road tile's)
# The colour vote reads the photo at the roofs' resolution (buildings.ROOF_PHOTO_PX over a road tile and its margin:
# the zoom on disk; a coarser read asked for tiles never fetched and read nothing), and each square's answer is kept for
# this process (blocks overlap and are rebuilt as the player moves: a WTC block's paint 0.85 s first, 0.37 s again; the
# side agent's note, 2026-11-11, "Picking brick or slabs for US plazas makes the ground take about 0.8 s longer")
US_LOOK_M_PER_PX = (256.0 + 16.0) / 512
US_LOOK_KEEP = 50000
_us_looks_kept = {}         # (outer ring's first point and size) -> brick red (the photo read it)


def _us_square_looks(frame):
    """surface.paint_lots' us_looks for a block in frame: the US squares' red brick or grey pavers by the orthophoto
    already on disk (buildings.roof_photo, never waits; plazas.us_looks), the squares grouped by the US_LOOK_CELL_M
    cell their centre is in (one photo of each cell's squares; an unread square takes its cell's majority, as a road
    tile's mesh did)."""
    def looks(rings):
        import buildings
        import plazas
        brick = plazas.brick_region(frame.lat0, frame.lon0)      # (an old brick town: unread / muted red = brick)
        xys = []
        for ring in rings:
            e, n, _ = frame.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
            xys.append(np.stack([np.asarray(e), np.asarray(n)], 1))
        cells = {}
        for k, xy in enumerate(xys):
            c = np.floor(xy.mean(0) / US_LOOK_CELL_M).astype(np.int64)
            cells.setdefault((int(c[0]), int(c[1])), []).append(k)
        out = [None] * len(xys)
        keys = [(round(float(r[0, 0]), 7), round(float(r[0, 1]), 7), len(r)) for r in rings]
        for ks in cells.values():
            todo = [k for k in ks if keys[k] not in _us_looks_kept]
            if todo:
                allxy = np.concatenate([xys[k] for k in todo])
                x0, y0 = float(allxy[:, 0].min()), float(allxy[:, 1].min())
                x1, y1 = float(allxy[:, 0].max()), float(allxy[:, 1].max())
                px = int(np.clip(np.ceil((max(x1 - x0, y1 - y0) + 16.0) / US_LOOK_M_PER_PX), 32, 1024))
                photo = None
                try:
                    photo = buildings.roof_photo(frame, x0, y0, x1, y1, getattr(_s, "cache_dir", None), online=False,
                                                 px=px)
                except Exception:
                    photo = None
                cols = None
                if photo is not None:
                    try:
                        cols = photo.colours([xys[k] for k in todo])
                    except Exception:
                        cols = None
                if len(_us_looks_kept) > US_LOOK_KEEP:
                    _us_looks_kept.clear()
                for j, k in enumerate(todo):     # (an unread square is not kept: a later build may find its photo)
                    if cols is not None and j < len(cols) and np.all(np.isfinite(cols[j])):
                        _us_looks_kept[keys[k]] = plazas.is_brick_red(cols[j]) or (
                            brick and plazas.weak_brick(cols[j]))
            # (an unread square: the cell's read squares' majority, none read: plazas.us_looks' rule)
            votes = [_us_looks_kept[keys[k]] for k in ks if keys[k] in _us_looks_kept]
            default = (sum(votes) * 2 >= len(votes)) if votes else plazas.US_UNREAD_BRICK
            for k in ks:
                red = _us_looks_kept.get(keys[k], default)
                out[k] = (plazas.BRICK, plazas.BRICK_REPEAT_M) if red else plazas.PAVERS
        return out
    return looks


def _with_plazas(mesh, frame, box, elev, origin, surface, quad=None):
    """The road mesh with the tile's squares and pedestrian areas paved (plazas.py) over box (x0, y0, x1, y1), from the
    cached land use (none when it is not cached yet: surface.Surface.lots never waits). quad (4, 2): a geotile's skin:
    the plazas made PLAZA_GEO_MARGIN_M past the box and cut exactly at the quad (as its road mesh). The mesh
    near-visual mode's: in detail mode the drawn block paints them (surface.paint_lots)."""
    if surface is None or not hasattr(surface, "lots"):
        return mesh
    import plazas
    try:
        if quad is not None:
            m = PLAZA_GEO_MARGIN_M
            box = (box[0] - m, box[1] - m, box[2] + m, box[3] + m)
        la, lo, _ = frame.enu_to_geodetic(np.array([box[0], box[2]]), np.array([box[1], box[3]]), np.zeros(2))
        rings = plazas.polygons(surface.lots(la, lo))
        if not rings:
            return mesh
        cover = None
        if mesh is not None and len(mesh[1]):
            P, T = np.asarray(mesh[0], np.float64), np.asarray(mesh[1], np.int64)
            cover = (P[T][:, :, :2] + np.asarray(origin, np.float64)[:2]).reshape(-1, 6)
        photo = None                    # (US squares' brick or stone by the orthophoto, already on disk: never waits)
        try:
            import buildings as _bld
            photo = _bld.roof_photo(frame, box[0], box[1], box[2], box[3], getattr(_s, "cache_dir", None), online=False)
        except Exception:
            photo = None
        pm = plazas.mesh(frame, tuple(box), rings, elev, origin, cover, photo=photo)
        if quad is not None:
            pm = _clip_mesh(pm, origin, quad)
        return plazas.merge(mesh, pm)
    except Exception:                   # no plazas rather than no road tile
        log.exception("plazas of the tile at %s", tuple(round(float(v), 1) for v in box[:2]))
        return mesh


def _pitch_lines(frame, tx, ty, md):
    """The sports pitches' lines of road tile (tx, ty) as road mesh line chunks (pitches.chunks)."""
    try:
        import pitches
        return pitches.chunks(frame, tx, ty, md)
    except Exception:                   # no lines rather than no road tile (not kept: made again next time)
        import revisit
        log.exception("pitch lines of the tile (%s, %s)", tx, ty)
        revisit.fault(here=True)
        return []


def _bay_lines(frame, tx, ty, md):
    """The bus stations' bay outlines of road tile (tx, ty) as road mesh line chunks (busstationmesh.line_chunks)."""
    import busstations
    if md is None or not busstations.ON:
        return []
    try:
        import busstationmesh
        import roads as roadsmod
        box = roadsmod.tile_bbox(tx, ty)
        found = busstations.stations_near(md, frame, box)
        return (busstationmesh.line_chunks(found, box) + busstationmesh.lane_chunks(found, box)
                + busstationmesh.crossing_chunks(found, box) + busstationmesh.edge_chunks(found, box)
                + busstationmesh.zigzag_chunks(found, box))
    except Exception:                   # no lines rather than no road tile
        log.exception("bus station bay lines of the tile (%s, %s)", tx, ty)
        return []


def _station_collision(frame, box, elev, md):
    """(mesh, boxes) of the bus stations' and the railway stations' lean collision in the tile (busstationmesh.collision,
    railstationmesh.collision), or None."""
    if md is None:
        return None
    import busstations
    import railstations
    got = None
    if busstations.ON:
        try:
            stations = busstations.stations_near(md, frame, box)
            if stations:
                import busstationmesh
                got = busstationmesh.collision(frame, tuple(box), stations, elev, (float(box[0]), float(box[1]), 0.0))
                got = got if got[0] is not None else None
        except Exception:               # no colliders rather than no road tile
            log.exception("bus station collision of the tile at %s", tuple(round(float(v), 1) for v in box[:2]))
            got = None
    if railstations.ON:
        try:
            rail = railstations.stations_near(md, frame, box)
            if rail:
                import plazas
                import railstationmesh
                rc = railstationmesh.collision(frame, tuple(box), rail, elev, (float(box[0]), float(box[1]), 0.0))
                if rc[0] is not None:
                    got = rc if got is None else (plazas.merge(got[0], rc[0]), list(got[1]) + list(rc[1]))
        except Exception:
            log.exception("rail station collision of the tile at %s", tuple(round(float(v), 1) for v in box[:2]))
    return got


def _with_rail_stations(mesh, frame, box, elev, origin, md, quad=None, drawn_fn=None):
    """The road mesh with the railway stations near the tile built into it (railstations.py, railstationmesh.py): the
    platforms with their kerbs and strips, the tile's own triangles only. quad as _with_plazas'."""
    if md is None:
        return mesh
    import railstations
    if not railstations.ON:
        return mesh
    try:
        stations = railstations.stations_near(md, frame, box)
        if not stations:
            return mesh
        import busstationmesh
        import plazas
        import railstationmesh
        sm = railstationmesh.mesh(frame, tuple(box),  stations,
                                  busstationmesh.DrawnGround(drawn_fn) if drawn_fn is not None else elev, origin,
                                  overlap=quad is not None)
        log.info("rail stations: %s in the tile at %s: %d triangles", [s.name or "?" for s in stations],
                 tuple(round(float(v)) for v in box[:2]), 0 if sm is None else len(sm[1]))
        if quad is not None:
            sm = _clip_mesh(sm, origin, quad)
        return plazas.merge(mesh, sm)
    except Exception:                   # no stations rather than no road tile
        log.exception("rail stations of the tile at %s", tuple(round(float(v), 1) for v in box[:2]))
        return mesh


def _with_stations(mesh, frame, box, elev, origin, md, quad=None, drawn_fn=None, dem=None):
    """The road mesh with the bus stations near the tile built into it (busstations.py, busstationmesh.py): the
    platforms, walking zones, open roofs and bay marks, the tile's own triangles only. quad as _with_plazas'. No station: the mesh as it was."""
    if md is None:
        return mesh
    import busstations
    if not busstations.ON:
        return mesh
    try:
        stations = busstations.stations_near(md, frame, box)
        if not stations:
            return mesh
        import busstationmesh
        import plazas
        # on the ground as the road surfaces lie on it (drawn_fn: xy -> z), else the physics ground
        sm = busstationmesh.mesh(frame, tuple(box), stations,
                                 busstationmesh.DrawnGround(drawn_fn) if drawn_fn is not None else elev, origin, dem,
                                 overlap=quad is not None)
        log.info("bus stations: %s in the tile at %s: %d triangles", [s.name or s.fid for s in stations],
                 tuple(round(float(v)) for v in box[:2]), 0 if sm is None else len(sm[1]))
        if quad is not None:
            sm = _clip_mesh(sm, origin, quad)
        return plazas.merge(mesh, sm)
    except Exception:                   # no stations rather than no road tile
        log.exception("bus stations of the tile at %s", tuple(round(float(v), 1) for v in box[:2]))
        return mesh


def _tile_decks(bridges, cells, tx, ty):
    """[(xy (k, 2), z (k,), width m)] of the bridge decks over road tile (tx, ty) (the buildings they run through get a
    way, the ones standing on them their floor on the deck: buildings.road_tile_items), [] without bridge profiles.
    Also the tunnels' floors (tunnel profiles for bridges): a building the tube runs through at its floor's height
    gets the same way (Fort Pitt Tunnel's east portal building, standing on the hill over the mouth, closed the
    tube 20 m before the bridge: its floor was lifted over the ground at the mouth, ~50 m under the road, 2026-11-09);
    one on the hill over the tube stays whole (buildings._passages: over the way)."""
    if bridges is None:
        return []
    import roads as roadsmod
    x0, y0, x1, y1 = roadsmod.tile_bbox(tx, ty)
    try:
        return [(np.asarray(xy, np.float64)[:, :2], np.asarray(z, np.float64), float(spec.width))
                for _, spec, xy, z, _ in bridges.parts(cells, (x0 - 20, y0 - 20, x1 + 20, y1 + 20))]
    except Exception as e:      # no ways cut rather than no buildings
        log.debug("tile decks: %s: %s", type(e).__name__, e)
        return []


def _open_tunnels(g, keep):
    """The tunnels' open sections over a block (grading.Grader.open_tunnels; none without a grader)."""
    if g is None:
        return []
    try:
        return g.open_tunnels(keep["lat"], keep["lon"])
    except Exception:
        log.exception("open tunnel sections")
        import revisit
        revisit.fault()             # (a block painted without them is not kept: blockcache.py)
        return []


def _tunnel_holes(aid, frame, elev, keep, cx, cy, idx, info, g=None):
    """idx with the block's tunnel portals as holes (roads.block_tunnel_holes); info["tunnelHoles"]: how many."""
    import roads as roadsmod
    if getattr(_s, "md", None) is None:     # no map data (roads off): no tunnels
        return idx
    try:
        holes = roadsmod.block_tunnel_holes(
            tunnel_profiles(aid, frame, elev, g),
            lambda key: _s.md.cell(key, layers=("roads",), kind="demand").layers.get("roads"),
            frame, keep, cx, cy, heightmap.SQUARE, rail_parts=_rail_tunnel_parts(frame))
    except Exception:                   # no holes rather than no block
        log.exception("tunnel holes of block (%s, %s)", cx, cy)
        import revisit
        revisit.fault()                 # (one without them is not kept: blockcache.py)
        return idx
    import railunderpass            # (the railway stations' underpasses: their passages and pits are open where the ground was)
    under = railunderpass.holes(_s.md, frame, keep, cx, cy, heightmap.SQUARE, elev)
    if under is not None:
        holes = under if holes is None else (holes | under)
    if holes is None or not holes.any():
        return idx
    idx = np.zeros(holes.shape, np.uint8) if idx is None else idx
    idx[holes] = heightmap.TER_HOLE
    info["tunnelHoles"] = int(holes.sum())
    return idx


def _rail_tunnel_parts(frame):
    """box -> the railway tunnels' floors near it (railways.tunnel_hole_parts), or None unless BNE_RAIL_TUNNELS."""
    import railways
    store = getattr(_s, "plan_store", None)
    if not railways.TUNNELS_ON or store is None:
        return None
    load = lambda key: _s.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")   # noqa: E731
    return lambda box: railways.tunnel_hole_parts(frame, load, store.elev, box)


def _road_cell(key):
    """Map cell key's roads (None: none)."""
    return _s.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")


def tunnel_profiles(aid, frame, elev, g=None):
    """The anchor's view of this process's tunnel chains (road tiles and the blocks' terrain holes share them): their
    ground read at grading.PROFILE_ZOOM (raw; ends: graded), as in every other process."""
    import roads as roadsmod
    if getattr(_s, "tunnels", None) is None:        # (a state made without it: tests)
        _s.tunnels = {}

    def setup(t):
        sea = getattr(_s, "sea", None)
        t.elev = airport_free(t.elev)   # (its own _ground: a portal's end with no grading, the bore fit; Codex r2 #5)
        t.wet = sea.depth if sea is not None else None
        t.water = sea.water if sea is not None else None
        t.raw = lambda la, lo: ground(None, la, lo, _s.dem.sample(la, lo, gradingmod.PROFILE_ZOOM),  # noqa: E731
                                      yards=False, airports=False)
        if g is not None:
            t.ends = lambda la, lo: g.apply(la, lo, t.raw(la, lo), gradingmod.ROAD_LIFT, roads_only=True)    # noqa: E731
            # (the safety net's road stage: point by point, as the grading's own store reads it)
            t.stage = lambda la, lo: gradingmod.roads_ground_points(g, la, lo, t.raw(la, lo))    # noqa: E731
    return roadsmod.ChainView(_chain_store("tunnels", roadsmod.TunnelProfiles, elev, setup), frame)


def _urban_fn():
    """The land cover's town test of this process's Surface (road_specs' urban_fn), or None."""
    return getattr(getattr(_s, "surface", None), "urban", None)


def far_buildings_tile(aid, lat, lon, zoom, tx, ty, out_dir, vfs_dir, lamp_region=None, left_hand=False):
    """earthd.Server.build_far_bld_tile here (road-tile pool): buildings.far_tile (from the revisit cache when built in
    this anchor's place before)."""
    import buildings as buildingsmod
    import lod2roofs
    import revisit
    frame = geodesy.EnuFrame(lat, lon)
    k = revisit.key("bldfar", *revisit.frame_parts(lat, lon), zoom, tx, ty,
                    lod2roofs.tile_versions(_md_versions(True), frame, roadsmod_tile_bbox(tx, ty)), lamp_region,
                    bool(left_hand), _nyc_key(frame, roadsmod_tile_bbox(tx, ty)),
                    *_airport_area(lat, lon, *roadsmod_tile_bbox(tx, ty)),
                    *_india_key(frame, roadsmod_tile_bbox(tx, ty)))
    return _revisit_tile("bldfar", k, aid, tx, ty, out_dir, vfs_dir, f"bldfar_{aid}_{tx}_{ty}.json",
                         lambda: buildingsmod.far_tile(frame, tx, ty, _s.md,
                                                       lambda la, lo: ground(frame, la, lo, _s.dem.sample(la, lo, zoom)),
                                                       out_dir, vfs_dir, aid, lamp_region, _urban_fn(), _s.widths,
                                                       left_hand),
                         lambda res: {"n": int(res[1])},
                         lambda path, extra: (path, int(extra.get("n", 0))),
                         _where_enu(lat, lon, *roadsmod_tile_bbox(tx, ty), md=_md_versions()))


def skyline_tile(aid, lat, lon, zoom, ux, uy, out_dir, vfs_dir, lamp_region=None):
    """earthd.Server.build_sky_tile here (the far buildings' pool): buildings.skyline_tile (from the revisit cache when
    built in this anchor's place before)."""
    import buildings as buildingsmod
    import lod2roofs
    import revisit
    frame = geodesy.EnuFrame(lat, lon)
    u = buildingsmod.SKY_UNIT
    sx0, sy0, _, _ = roadsmod_tile_bbox(ux * u, uy * u)
    _, _, sx1, sy1 = roadsmod_tile_bbox(ux * u + u - 1, uy * u + u - 1)
    k = revisit.key("bldsky", *revisit.frame_parts(lat, lon), zoom, ux, uy,
                    lod2roofs.tile_versions(_md_versions(True), frame, (sx0, sy0, sx1, sy1)), lamp_region,
                    *_airport_area(lat, lon, sx0, sy0, sx1, sy1),
                    *_india_key(frame, (sx0, sy0, sx1, sy1)))
    return _revisit_tile("bldsky", k, aid, ux, uy, out_dir, vfs_dir, f"bldsky_{aid}_{ux}_{uy}.json",
                         lambda: buildingsmod.skyline_tile(frame, ux, uy, _s.md,
                                                           lambda la, lo: ground(frame, la, lo, _s.dem.sample(la, lo, zoom)),
                                                           out_dir, vfs_dir, aid, lamp_region),
                         lambda res: {"n": int(res[1])},
                         lambda path, extra: (path, int(extra.get("n", 0))),
                         _where_enu(lat, lon, sx0, sy0, sx1, sy1, md=_md_versions()))


def far_bridge_tile(aid, lat, lon, zoom, tx, ty, out_dir, vfs_dir):
    """earthd.Server.build_far_bridge_tile here (the far buildings' pool): buildings.far_bridge_tile, its decks from an
    anchor's own roads.BridgeProfiles on the raw ground (grading cells kilometres away for them would cost far more
    than the metre it changes there), kept per anchor in this process; from the revisit cache when seen before."""
    import buildings as buildingsmod
    import revisit
    import roads as roadsmod
    frame = geodesy.EnuFrame(lat, lon)

    def far_setup(p):
        sea = getattr(_s, "sea", None)
        p.wet = sea.depth if sea is not None else None
        p.water_fn = lambda key: _s.md.cell(key, layers=("water",), kind="demand").layers.get("water")
    # (the road tiles' decks where solved: the bridge looks the same near and far; else on the raw ground)
    bridges = roadsmod.ChainView(
        _chain_store(f"far_bridges_{zoom}", roadsmod.BridgeProfiles,
                     lambda la, lo: ground(None, la, lo, _s.dem.sample(la, lo, zoom)), far_setup), frame,
        prefer=_chain_store("bridges", roadsmod.BridgeProfiles, None, _bridge_setup))
    k = revisit.key("brfar", *revisit.frame_parts(lat, lon), zoom, tx, ty,
                    _s.md.versions() if _s.md is not None else None, ("rules", _ground_rules()))   # (policy R: chains)
    return _revisit_tile("brfar", k, aid, tx, ty, out_dir, vfs_dir, f"brfar_{aid}_{tx}_{ty}.json",
                         lambda: buildingsmod.far_bridge_tile(frame, tx, ty, _s.md, bridges, out_dir, vfs_dir, aid),
                         lambda res: {"n": int(res[1])},
                         lambda path, extra: (path, int(extra.get("n", 0))),
                         _where_enu(lat, lon, *roadsmod_tile_bbox(tx, ty), md=_md_versions()))


# --- far geotiles (phase 2): far buildings, the skyline and far bridges once per geotile ---------------------------
# Each built in its own tile's frame (geotiles.FAR_Z / SKY_Z / BRIDGE_Z), with the rules and DEM zoom of its own place,
# cached without an anchor in its key (revisit kinds "bldfar" / "bldsky" / "brfar", the key's first part "g"); the mod
# keeps it across rebases and places it rigidly at its pivot (render-only: no skin, no exact variant).

FAR_GEO = {"bldfar": "bf", "bldsky": "bs", "brfar": "bb", "bldpack": "bp", "bldhz": "bh"}   # kind -> files' prefix (<prefix>_<key>[_<sub>])
FAR_LAMP_ROUND = 1          # decimals of the lamps' coordinates


def far_geo_zoom(kind):
    """The geotile zoom of a far kind."""
    import geotiles
    return {"bldfar": geotiles.FAR_Z, "bldsky": geotiles.SKY_Z, "brfar": geotiles.BRIDGE_Z, "bldpack": geotiles.SKY_Z,
            "bldhz": 12}[kind]


def far_geo_names(kind, key):
    """The session file names of far geotile key: {"json": ..., "shape": ...} (a far buildings or skyline tile's mesh);
    a far bridge tile's pieces are <prefix>_<key>_<road geotile key>.cdae (far_geo_piece)."""
    pre = FAR_GEO[kind]
    return {"json": f"{pre}_{key}.json", "shape": f"{pre}_{key}.cdae"}


def far_geo_piece(key, sub, kind="brfar"):
    return f"{FAR_GEO[kind]}_{key}_{sub}.cdae"


def _lamps_by_geotile(frame, lamps):
    """Far lamps [[x, y, z], ...] of frame's world as {road geotile key: {"pivot": m, "rows": [[x, y, z], ...]}}: each
    in the geotile (geotiles.FAR_Z) its place lies in, in that tile's own frame (the mod's trees.lua places each group
    there and with it at a rebase); pivot the median height of its rows."""
    import geotiles
    if not lamps:
        return {}
    p = np.asarray(lamps, np.float64).reshape(-1, 3)
    la, lo, h = geotiles.world_to_geodetic(frame, p)
    la, lo, h = np.asarray(la, np.float64), np.asarray(lo, np.float64), np.asarray(h, np.float64)
    gx, gy = geotiles.tile_of(la, lo, geotiles.FAR_Z)
    out = {}
    for kx, ky in sorted({(int(a), int(b)) for a, b in zip(gx, gy)}):
        sel = (gx == kx) & (gy == ky)
        x, y, z = geotiles.geodetic_to_world(geotiles.frame(kx, ky, geotiles.FAR_Z), la[sel], lo[sel], h[sel])
        rows = np.round(np.c_[np.asarray(x, np.float64), np.asarray(y, np.float64), np.asarray(z, np.float64)],
                        FAR_LAMP_ROUND)
        out[geotiles.key(kx, ky, geotiles.FAR_Z)] = {"pivot": round(float(np.median(rows[:, 2])), 2),
                                                      "rows": rows.tolist()}
    return out


def _far_bridges(frame, gzoom, raw):
    """The distant road slabs and their visual traffic share the same anchor-free deck profiles."""
    import roads as roadsmod

    def setup(p):
        sea = getattr(_s, "sea", None)
        p.wet = sea.depth if sea is not None else None
        p.water_fn = lambda key: _s.md.cell(key, layers=("water",), kind="demand").layers.get("water")
    return roadsmod.ChainView(_chain_store(f"far_bridges_{gzoom}", roadsmod.BridgeProfiles, raw, setup), frame)


FAR_CELLS_WAIT_S = 30.0     # s a far geotile waits for its cells' downloads before it is built anyway (_far_cells_ready)
_far_cells_miss = {}        # (kind, key) -> monotonic of its first ask with cells missing


def _far_cells_ready(tag, keys, layers):
    """Are all far geotile tag's (cell, layer)s in the map data's cache? If not, their downloads start together (in the
    map data's own threads, MapData.warm) and the tile is asked again later (None to the tracker): the one far
    process goes on with tiles whose cells are here. A blocking download per tile there held every far building
    behind the slowest cell of a first visit (2026-11-07). Past FAR_CELLS_WAIT_S it is built anyway (its cell()
    calls fetch what is still missing, or fail as before)."""
    need = [(k, layer) for k in keys for layer in layers if not _s.md.has(k, layer)]
    # (France's measured buildings, bdtopo, and Hong Kong's, hkbuildings: their downloads started with the cells', the
    # tile asked again until they are here like the cells themselves; a failed one is not waited for: built without, a
    # revisit fault)
    srcs = [getattr(_s.md, n, None) for n in ("bdtopo", "hkbuildings")]
    fr = "buildings" in layers and any([bool(s.prefetch(keys)) for s in srcs if s is not None])
    if not need and not fr:
        _far_cells_miss.pop(tag, None)
        return True
    first = _far_cells_miss.setdefault(tag, time.monotonic())
    if time.monotonic() - first > FAR_CELLS_WAIT_S:
        _far_cells_miss.pop(tag, None)
        return True
    if len(_far_cells_miss) > 4096:
        _far_cells_miss.clear()
    if need:
        _s.md.warm(need, kind="demand")
    return False


def _far_geo_build(kind, tile, gzoom, out_dir, vfs_dir, lamp_region):
    """Far geotile tile's content written to out_dir: (JSON data, {what: file name} of its shapes, count) or None
    when its cells are not at hand (asked again later)."""
    import buildings as buildingsmod
    import geotiles
    import roads as roadsmod
    frame = tile.frame
    x0, y0, x1, y1 = tile.box

    def raw(la, lo):
        return ground(None, la, lo, _s.dem.sample(la, lo, gzoom))
    data = {"v": 1, "key": tile.key, "frame": [float(frame.lat0), float(frame.lon0)]}
    names = far_geo_names(kind, tile.key)
    shapes = {}
    if kind in ("bldfar", "bldpack"):  # (a pack: the far buildings of a whole skyline square, buildings.PACK_*)
        if not _far_cells_ready((kind, tile.key), *buildingsmod.far_needs(frame, tile, None)):
            return None
        items, lamps, _box = buildingsmod.far_items(frame, tile, None, _s.md, raw, lamp_region, _urban_fn(), _s.widths)
        # (meshes under the 16-bit indices, one shape; a pack's in buildings.PACK_STYLE)
        mesh = (buildingsmod.pack_meshes(items) if kind == "bldpack" else buildingsmod.build_parts(items, lite=True)) \
            or None
        n = len(items)
    elif kind == "bldsky":
        keys = roadsmod.cells_of_tile(frame, tile, None, margin=0.0)
        got = buildingsmod.sky_items(frame, (x0, y0, x1, y1), sorted(keys, key=str), _s.md, raw, lamp_region,
                                     own=tile.box)
        if got is None:
            return None
        picked, lamps = got
        mesh = buildingsmod._sky_mesh(picked) if picked else None
        n = len(picked) if mesh is not None else 0
        if mesh is None:
            lamps = []
    elif kind == "bldhz":               # the horizon ring: the tall buildings' index, a piece per skyline square (bldhz)
        import bldhz
        pieces, n = {}, 0
        hz_zoom = min(int(gzoom), bldhz.DEM_ZOOM)

        def hz_ground(la, lo):          # (a coarser DEM: the buildings' feet 5-120 km off, no fine tiles fetched there)
            return ground(None, la, lo, _s.dem.sample(la, lo, hz_zoom))
        sq = bldhz.squares(tile, hz_ground, _s.md)
        if sq is None:                  # (its index tile not had now: asked again later)
            return None
        for sub, picked in sq.items():
            m = buildingsmod._sky_mesh(picked) if picked else None
            if not m:
                continue
            fname = far_geo_piece(tile.key, sub, "bldhz")
            buildingsmod.write(os.path.join(out_dir, fname), m)
            e = {"shape": f"{vfs_dir}/{fname}", "pos": [x0, y0, 0.0]}
            e.update(_shape_info(os.path.join(out_dir, fname), e["pos"], "bldhz"))
            pieces[sub] = e
            shapes[sub] = fname
            n += len(picked)
        if pieces:
            data["parts"] = pieces
        return data, shapes, n
    else:                               # brfar: the slabs in a piece per road geotile under it
        keys = roadsmod.cells_of_tile(frame, tile, None, margin=0.0)
        if not _far_cells_ready((kind, tile.key), keys, ("roads",)):
            return None
        cells = [_s.md.cell(k, layers=("roads",), kind="background").layers.get("roads") for k in keys]

        # (the raw ground's chains of this DEM zoom: the same deck whatever the anchor or the order of the asks)
        bridges = _far_bridges(frame, gzoom, raw)
        parts = [(xy, z, float(spec.width)) for _fid, spec, xy, z, _lon in bridges.parts(cells, (x0, y0, x1, y1))]
        meshes = buildingsmod.bridge_slabs(parts, (x0, y0), owners=(frame, geotiles.FAR_Z, tile.z, tile.gx,
                                                                   tile.gy)) if parts else {}
        pieces = {}
        for (gx, gy), m in sorted(meshes.items()):
            sub = geotiles.key(gx, gy, geotiles.FAR_Z)
            fname = far_geo_piece(tile.key, sub)
            buildingsmod.write(os.path.join(out_dir, fname), m)
            e = {"shape": f"{vfs_dir}/{fname}", "pos": [x0, y0, 0.0]}
            e.update(_shape_info(os.path.join(out_dir, fname), e["pos"], "brfar"))
            pieces[sub] = e
            shapes[sub] = fname
        if pieces:
            data["parts"] = pieces
        return data, shapes, len(parts) if pieces else 0
    if mesh is not None:
        import terrainlinks
        path = os.path.join(out_dir, names["shape"])
        if terrainlinks.enabled(path):
            terrainlinks.building(path, buildingsmod.write(None, mesh))
        else:
            buildingsmod.write(path, mesh)
        data["shape"] = f"{vfs_dir}/{names['shape']}"
        data["pos"] = [x0, y0, 0.0]
        data.update(_shape_info(os.path.join(out_dir, names["shape"]), data["pos"], kind))
        shapes["shape"] = names["shape"]
    by = _lamps_by_geotile(frame, lamps)
    if by:
        data["lamps"] = by
    return data, shapes, n


def _bldhz_key(gx, gy):
    """A horizon tile's inputs for its revisit key: the index's format and its source's identity (bldhz sig: the data
    site's frozen build, or the local tile's SHA-1)."""
    import bldhz
    src = bldhz.source(_s.md)
    return (f"hz={bldhz.FORMAT}",) + (tuple(src.sig(gx, gy)) if src is not None else ("none",))


def traffic_geo(gx, gy, gzoom, out_dir, vfs_dir, left_hand=False, mph=True, far=False):
    """Visual traffic routes, independent of the AI graph and of the far buildings (distanttraffic.py)."""
    import distanttraffic
    if _s.md is None:
        return None
    elev = lambda la, lo: ground(None, la, lo, _s.dem.sample(la, lo, gzoom))
    urban = _s.surface.urban if _s.surface is not None else None
    data = distanttraffic.tile(_s.md, gx, gy, elev, urban, _s.widths, left_hand, mph, major_only=far,
                               bridge_source=lambda frame: _far_bridges(frame, gzoom, elev))
    return distanttraffic.write(out_dir, vfs_dir, data, "traffic_far" if far else "traffic") if data is not None else None


def far_geo(kind, gx, gy, gzoom, out_dir, vfs_dir, lamp_region=None):
    """earthd.Server.build_far_geo here (the far buildings' pool): far geotile (gx, gy) of kind ("bldfar": its far
    buildings, the lite mesh of those road geotile (gx, gy) holds, and their streets' lamps; "bldsky": the skyline of a
    SKY_Z square; "brfar": the bridge decks of a BRIDGE_Z square as a piece per road geotile under it), built in its own
    frame (gzoom its DEM zoom, lamp_region its rules) or from the revisit cache (no anchor in the key). Written as
    <prefix>_<key>.json (+ its shapes); returns (vfs path of the JSON, count, frame (lat, lon), pivot, {what: shape
    file name}) or None when its cells are not at hand yet."""
    import json
    import buildings as buildingsmod
    import geotiles
    import lod2roofs
    import revisit
    z = far_geo_zoom(kind)
    tile = geotiles.geobox(gx, gy, z)
    names = far_geo_names(kind, tile.key)
    style = buildingsmod.PACK_STYLE if kind == "bldpack" else "lite"
    k = revisit.key(kind, "g", tile.key, int(gzoom),
                    lod2roofs.tile_versions(_md_versions(kind != "brfar"), tile.frame, tile.box), lamp_region,
                    _nyc_key(tile.frame, tile.box) if kind in ("bldfar", "bldpack") else None,
                    *((f"style={style}",) if style != "lite" else ()),     # (the lite packs' keys as before)
                    *(_bldhz_key(gx, gy) if kind == "bldhz" else ()),
                    # (brfar: policy R, its decks' chains read airport ground outside the box; the rest: the area tag)
                    *((("rules", _ground_rules()),) if kind == "brfar" else
                      _airport_area(float(tile.frame.lat0), float(tile.frame.lon0), *tile.box)),
                    *(_india_key(tile.frame, tile.box) if kind in ("bldfar", "bldpack", "bldsky") else ()))
    frame_ll = (float(tile.frame.lat0), float(tile.frame.lon0))
    got = revisit.load(_s.cache_dir, kind, k)
    if got is not None:
        blobs, extra = got
        for name, data in blobs.items():
            if name.endswith(".json"):
                data = data.decode("utf-8").replace("@V@/", f"{vfs_dir}/").encode("utf-8")
            elif name == names["shape"] and staging.ADAPTIVE and staging.REUSE:
                import terrainlinks
                path = os.path.join(out_dir, name)
                if terrainlinks.enabled(path):
                    terrainlinks.building(path, data)
                    continue
            _write_bytes(os.path.join(out_dir, name), data)
        _far_geo_stats["hits"] += 1
        return (f"{vfs_dir}/{names['json']}", int(extra.get("n", 0)), frame_ll, float(extra.get("pivot", 0.0)),
                dict(extra.get("shapes") or {}))
    with revisit.scope() as f0:         # (this build's faults alone: revisit.scope)
        res = _far_geo_build(kind, tile, gzoom, out_dir, vfs_dir, lamp_region)
    if res is None:
        return None
    data, shapes, n = res
    text = json.dumps(data, separators=(",", ":"), sort_keys=True)
    data["h"] = _content_hash(text, vfs_dir)
    text = json.dumps(data, separators=(",", ":"), sort_keys=True)
    _write_bytes(os.path.join(out_dir, names["json"]), text.encode("utf-8"))
    _far_geo_stats["built"] += 1
    pivot = float(data.get("pivot", 0.0))
    if revisit.ON and f0.complete:     # (complete: nothing it read failed or was missing)
        try:
            blobs = {names["json"]: text.replace(f"{vfs_dir}/", "@V@/").encode("utf-8")}
            for fname in shapes.values():
                with open(os.path.join(out_dir, fname), "rb") as fh:
                    blobs[fname] = fh.read()
            s, w, nn, e = geotiles.info(gx, gy, z)[2:]
            wh = revisit.where(*frame_ll, s, w, nn, e, revisit.sig(md=_md_versions()))
            revisit.store(_s.cache_dir, kind, k, blobs, {"n": int(n), "pivot": pivot, "shapes": shapes}, where=wh)
        except Exception as ex:          # (not kept rather than no tile)
            log.debug("revisit: far geotile %s %s not kept: %s: %s", kind, tile.key, type(ex).__name__, ex)
    return f"{vfs_dir}/{names['json']}", int(n), frame_ll, pivot, shapes


_far_geo_stats = {"built": 0, "hits": 0}


def far_geo_stats():
    """This process's far geotile counters (built, from the revisit cache)."""
    return dict(_far_geo_stats)


def base_entry(user_dir, base_vfs, ao_vfs, rgb, ao_value, fade=None):
    """terraincache.base_entry here (its BC7 encode is the base photo's main cost)."""
    if fade is None:
        return terraincache.base_entry(user_dir, base_vfs, ao_vfs, rgb, ao_value)
    return terraincache.base_entry(user_dir, base_vfs, ao_vfs, rgb, ao_value, fade)


def far_geometry(aid, lat, lon, tile, zoom, q, ref_zoom, with_sink, layout):
    """farfield.build_tile here (far-tile workers: the geometry, graded at levels <= 0 like the block, is
    most of a far tile's cost; its texture is rendered in the server, where the imagery corrections live).
    Returns the Built; one built in this anchor's place before comes from the revisit cache."""
    import revisit
    k = revisit.key("fargeo", *_far_key(lat, lon, tile, zoom, q, ref_zoom, with_sink, layout))
    got = revisit.load(_s.cache_dir, "fargeo", k)
    if got is not None:
        built = _built_from(got[0]["built.npz"], got[1])
        built.revisit_faults = (0, 0, None)     # (kept: whole; the server's revisit.received)
        return built
    with revisit.scope() as f0:         # (this build's faults alone: revisit.scope)
        built = _far_geometry(aid, lat, lon, tile, zoom, q, ref_zoom, with_sink, layout)
    built.revisit_faults = revisit.record(f0)   # (its rock faces in the server's texture: rule K)
    if revisit.ON and f0.complete:
        blob, meta = _built_blob(built)
        revisit.store(_s.cache_dir, "fargeo", k, {"built.npz": blob}, meta,
                      where=_where_enu(lat, lon, *tile.bbox, layout=repr(layout), md=_md_versions()))
    return built


def far_global_geometry(z, x, y, zoom, ref_zoom, layout):
    """farfield.build_global here (a global far tile, geotiles phase 3b: in its own frame, the same for every anchor);
    one built before (any anchor, any session) comes from the revisit cache."""
    import revisit
    k = revisit.key("fargeo", *_far_global_key(z, x, y, zoom, ref_zoom, layout))
    got = revisit.load(_s.cache_dir, "fargeo", k)
    if got is not None:
        built = _built_from(got[0]["built.npz"], got[1])
        built.fin_base_key = k
        built.revisit_faults = (0, 0, None)     # (kept: whole; the server's revisit.received)
        return built
    with revisit.scope() as f0:         # (this build's faults alone: revisit.scope)
        import airportgrade
        base = _far_dem(airportgrade.graded_zoom(z))
        if _s.sea is not None:
            base = seacarvemod.SeaDem(base, None)       # (carving stops at seacarve.CARVE_MAX_LEVEL < the global levels)
        built = farfield.build_global(base, z, x, y, zoom, ref_zoom, layout)
    built.revisit_faults = revisit.record(f0)
    if revisit.ON and f0.complete:
        built.fin_base_key = k
        blob, meta = _built_blob(built)
        la, lo = farfield.global_frame_ll(z, x, y)
        revisit.store(_s.cache_dir, "fargeo", k, {"built.npz": blob}, meta,
                      where=_where_enu(la, lo, -built.size / 2, -built.size / 2, built.size / 2, built.size / 2,
                                       layout=repr(layout), md=_md_versions()))
    return built


def _far_dem(graded):
    """The far terrain's DEM sampler: the airport ground in (airportgrade.wrap) when the tile's level is graded
    (airportgrade.graded_level / graded_zoom, the integer rule) and airports are on, else the bare DEM (#1588 Codex r2 #1)."""
    return _s.airports.wrap(_s.dem) if _s.airports is not None and graded else _s.dem


def _far_global_key(z, x, y, zoom, ref_zoom, layout):
    """What a global far tile's geometry is built from (no anchor: the revisit key any anchor finds). A tile coarser
    than airportgrade.MIN_GRADED_ZOOM reads the bare DEM: the airports-off key (False)."""
    return ("m", farfield.GLOBAL_GEO_VERSION, int(z), int(x), int(y), zoom, ref_zoom, repr(layout),
            _s.md.versions() if _s.md is not None else None, _s.sea is not None, far_global_tag(_s.airports, z, x, y))


def far_global_tag(ag, z, x, y):
    """The airport part of a global far tile's geometry key (_far_global_key's last): False off or coarser than the
    rule, True on with no group reaching, else the area tag. The texture's key takes it too (earthd _far_tex_tag)."""
    import airportgrade
    on = ag is not None and airportgrade.graded_zoom(z)
    return (_airport_area_cell_of(ag, z, x, y) or True) if on else False


def far_policy_r(ag, grading, level):
    """Does an anchor far tile at this level take policy R (Codex r5 #3 on #1588 unit G)? Airports and grading on, a
    level <= 0 (_far_geometry's GradedDem: the ordinary grading, its bridge approach pins included) and joint bridge
    profiles built (_joint_built: the pins come from airport-aware solves of whole chains, which read airport ground
    anywhere along a bridge, outside every box's area tag)."""
    return ag is not None and bool(grading) and level <= 0 and _joint_built()


def far_tag(ag, lat, lon, tile, *, grading, rules):
    """The airport part of an anchor far tile's geometry key (_far_key's last), as far_global_tag; at far_policy_r
    ("rules", rules()): rules, the ground rules fingerprint of the caller's process (the whole snapshot), asked only
    then. Elsewhere df4a0ee43's: False off or past the graded levels, True with no group reaching, else the area tag."""
    import airportgrade
    if far_policy_r(ag, grading, tile.level):
        return ("rules", rules())
    on = ag is not None and airportgrade.graded_level(tile.level)
    return (_airport_area_of(ag, lat, lon, *tile.bbox) or True) if on else False


def _far_key(lat, lon, tile, zoom, q, ref_zoom, with_sink, layout):
    """What a far tile's geometry is built from (the revisit cache's key): the frame exactly (revisit.frame_parts). A
    level past airportgrade.MAX_GRADED_LEVEL reads the bare DEM: the airports-off key (False)."""
    import revisit
    return (*revisit.frame_parts(lat, lon), (tile.level, tile.i, tile.j), zoom,
            None if q is None else float(q), ref_zoom, bool(with_sink), repr(layout),
            _s.md.versions() if _s.md is not None else None, _s.sea is not None,
            far_tag(_s.airports, lat, lon, tile, grading=bool(getattr(_s, "grading", False)), rules=_ground_rules))


def _built_blob(built):
    """(npz bytes, meta) of a farfield.Built (_built_from reads them back)."""
    import io
    buf = io.BytesIO()
    arrays = {n: getattr(built, n) for n in ("positions", "normals", "uvs", "planar", "tris")}
    if built.grid is not None:
        arrays["grid"] = built.grid
    np.savez(buf, **arrays)
    meta = {"pos": [float(v) for v in built.pos], "err": float(built.err),
            "sink": None if built.sink is None else float(built.sink), "skirt": float(built.skirt),
            "size": float(built.size), "err_n": None if built.err_n is None else float(built.err_n)}
    return buf.getvalue(), meta


def _built_from(blob, meta):
    import io
    with np.load(io.BytesIO(blob)) as z:
        a = {n: z[n] for n in z.files}
    return farfield.Built(pos=list(meta["pos"]), positions=a["positions"], normals=a["normals"], uvs=a["uvs"],
                          planar=a["planar"], tris=a["tris"], grid=a.get("grid"), err=meta["err"], sink=meta["sink"],
                          skirt=meta["skirt"], size=meta["size"], err_n=meta.get("err_n"))


def _far_geometry(aid, lat, lon, tile, zoom, q, ref_zoom, with_sink, layout):
    g, _ = _s.anchor(aid, lat, lon)
    frame = geodesy.EnuFrame(lat, lon)
    import airportgrade
    base = _far_dem(airportgrade.graded_level(tile.level))
    if _s.sea is not None:
        base = seacarvemod.SeaDem(base, _s.sea if tile.level <= seacarvemod.CARVE_MAX_LEVEL else None)
    # (past the graded levels: the bridges the elevation holds under decks taken out where already found, DeckGroundDem)
    src = (gradingmod.GradedDem(base, g) if tile.level <= 0 else gradingmod.DeckGroundDem(base, g)) \
        if g is not None else base
    return farfield.build_tile(frame, src, tile, zoom, q, ref_zoom, with_sink=with_sink,
                               layout=layout)


WORKER_IMAGERY_TILES = 96      # decoded imagery tiles a far-tile worker keeps (imagery.MEM_TILES: 512, the server's)


def far_global_tile(z, x, y, zoom, ref_zoom, layout, tex, shape=None):
    """far_global_geometry and its texture here (the 3D map's quick render of a global far tile: the Mercator square's
    photo from the imagery tiles on disk, raw, rock faces drawn), written to tex["path"]: (Built, (texture bytes,
    sources used)), or (Built, None) when a photo tile it needs is not on disk. In the server's own interpreter these
    waited 26 s each at a fresh city, one at a time (2026-11-07). Run in a scope of its own: the Built carries its
    fault record (revisit.stamp): the Built its geometry's (far_global_geometry: a texture the server renders on its
    grid), the texture the whole call's, read back by the server (revisit.received) before it keeps either (rule K).
    shape: (grid, size) of its Built when the server has the shape already (earthd._retexture: 34 to 63 a drive) and it
    was built whole: only the texture is made, on that grid, and None comes back for the Built."""
    import revisit
    with revisit.scope() as b:
        built, got = _far_global_tile(z, x, y, zoom, ref_zoom, layout, tex, b, shape)
    return built, (None if got is None else revisit.stamp(got, b))


def _far_global_tile(z, x, y, zoom, ref_zoom, layout, tex, b, shape=None):
    import geotiles
    import imagery as imagerymod
    import rockface as rockfacemod
    if _TRACE:
        t0, c0 = time.perf_counter(), time.process_time()
        _dem_t.v = 0.0
    built = far_global_geometry(z, x, y, zoom, ref_zoom, layout) if shape is None else None
    grid, s = shape if shape is not None else (built.grid, built.size)
    if _TRACE:
        log.info("fartrace worker global %s: geometry %.0f ms (cpu %.0f, dem %.0f)", (z, x, y),
                 1000 * (time.perf_counter() - t0), 1000 * (time.process_time() - c0), 1000 * _dem_t.v)
    im = _imagery(tex)
    px = tex["px"]
    try:
        im.quick_all = bool(tex.get("quick"))
        try:
            photo, used = imagerymod.render_far(im.render_merc, z, x, y, px)
        finally:
            im.quick_all = False
    except imagerymod.ImageryError:
        return built, None
    rock = rockfacemod.tile_inputs(geotiles.frame(x, y, z), -s / 2, -s / 2, s, px, grid)
    if not isinstance(photo, imagerymod.FarPhoto):
        photo = imagerymod.FarPhoto(np.asarray(photo, np.uint8), None)  # provider RGB already has its seasonal grade
    import snowcover
    n = photo.write(tex["path"], rock, imagerymod.FAR_SRGB,
                    snow=snowcover.look_from_rock(tex.get("snow"), geotiles.frame(x, y, z), rock,
                                                  heights=snowcover.sampler(_s)))
    if b.complete and built is not None:    # (its shape tinted from this photo: kept only from a whole one, rule K)
        _keep_fin_global(z, x, y, zoom, ref_zoom, layout, built, px, tex.get("keep_fin"), tex["path"], b)
    return built, (n, used)


def _imagery(tex):
    """This process's imagery.Imagery for the server's chain settings (tex: chain, tone, leaf_on, season_mode): the
    imagery tiles on disk alone (strict: a missing tile fails the render), or, with tex["online"], fetched as
    needed."""
    import imagery as imagerymod
    online = bool(tex.get("online"))
    fin = tuple(sorted((tex.get("fin") or {}).items()))
    key = (tuple(tex["chain"]), tex["tone"], tex["leaf_on"], tex["season_mode"], online, fin)
    ims = _s.image_sources
    if key not in ims:
        while len(ims) >= 2:            # (with the analyses on: its finished-only one and a plain one, _base_elsewhere)
            ims.pop(next(iter(ims)))
        im = imagerymod.Imagery(os.path.join(_s.cache_dir, "imagery"), key[0], fetch_workers=4 if online else 1,
                                mem_tiles=WORKER_IMAGERY_TILES, tone=key[1],
                                fetcher=netfetch.Fetcher(offline=not online), leaf_on=key[2], season_mode=key[3])
        im.strict = not online
        if fin:         # (the server's analyses on: its finished tiles alone, Imagery.finished_only)
            im._fin_sigs.update(dict(fin))
            im.finished_only = True
        ims[key] = im
    return ims[key]


def roadsurf_area(lat0, lon0, lat1, lon1):
    """earthd._roadsurf_area here: the photo's verdicts on the untagged minor roads of the cells under the box
    (roadsurf.measure_area, from the z17 tiles on the disk). Returns the cells measured."""
    import roadsurf
    return len(roadsurf.measure_area(getattr(_s, "md", None), lat0, lon0, lat1, lon1))


def _base_veg():
    """This process's Vegetation for the generated ground's tree floor (genground.tree_floor: its cache read, cells never
    built here), as _veg_geo's."""
    import vegetation as vegetationmod
    if getattr(_s, "veg", None) is None and getattr(_s, "md", None) is not None:
        v = vegetationmod.Vegetation(_s.md, _s.cache_dir)
        v.dem = _s.dem
        v.surface, v.widths = _s.surface, _s.widths
        _s.veg = v
    return getattr(_s, "veg", None)


def base_photo(lat, lon, x0, y0, size, px, tex, buildings, rock_zoom, path, cache, fuel_pads=None, out_px=None,
               quick=False, trees=False, canopy=False, allow_none=False, pack=True):
    """_base_photo in a scope of its own (rule K round 2, tq265): a photo returned carries the render's fault record
    (a revisit.Stamped tuple: revisit.stamp), which the server takes (revisit.received) in the scope that keeps it."""
    import revisit
    with revisit.scope() as b:
        got = _base_photo(lat, lon, x0, y0, size, px, tex, buildings, rock_zoom, path, cache, fuel_pads, out_px, quick,
                          trees, canopy, allow_none, pack)
    return revisit.stamp(got, b) if isinstance(got, tuple) else got


def _base_photo(lat, lon, x0, y0, size, px, tex, buildings, rock_zoom, path, cache, fuel_pads=None, out_px=None,
                quick=False, trees=False, canopy=False, allow_none=False, pack=True):
    """earthd.Server.write_base here, for a server without its imagery analyses (a small machine): the block's base
    photo from the imagery tiles on disk, its building footprints filled and its cliffs as rock, written to path
    (PNG) and packed into the game's terrain texture cache (cache: terraincache.base_entry's arguments but the rgb).
    Returns (rgb, sources used, lazy tiles still to come), or None when an imagery tile it needs is not on disk (the
    server renders it, fetching what is missing). In the server process it ran 2 s alone but 8-11 s next to the
    rest of the world's threads on a Steam Deck (one interpreter lock), and the next block waited for it. fuel_pads:
    the gas station pads around it (_take_pads). px: the imagery's render size, out_px: the photo's (enlarged before
    the roads are painted in: earthd.BASE_PX). quick: earthd.Server.write_quick_base's stand-in (imagery alone
    at px, then enlarged). With the generated ground on, the packed copy fades its forest
    floor out through the mips (earthd.Server.write_base); canopy: its canopy version (or None) returned too, a
    fourth element. pack=False: no packed copy here (the server's process encodes it on its GPU, the one device:
    earthd Server._base_pack); the canopy version is returned then too."""
    _take_pads(fuel_pads)
    import imagery as imagerymod
    import revisit
    import roads as roadsmod
    import rockface as rockfacemod
    import staging
    from PIL import Image
    import buildings as buildingsmod
    im = _imagery(tex)
    frame = geodesy.EnuFrame(lat, lon)
    pending = set()
    import genground
    rgb = can = None
    if genground.ON and not quick:      # (earthd.Server.write_base)
        try:
            cout = []
            rgb, used = genground.render(im, frame, x0, y0, size, px, getattr(_s, "md", None),
                                         getattr(_s, "surface", None), _s.widths, pending, _base_veg() if trees else None,
                                         canopy_out=cout)
            can = genground.canopy_if_differs(rgb, cout)
        except imagerymod.ImageryError:
            return None
        except Exception as e:      # (the Sentinel-2 photo alone then: not kept, rule K)
            log.info("base photo: generated ground: %s: %s", type(e).__name__, e)
            revisit.fault(here=True)
            rgb = can = None
            pending.discard(genground.GEN_PENDING)
    try:
        if rgb is None:
            rgb, used = im.render(frame, x0, y0, size, px, pending)
    except imagerymod.ImageryError:
        return None
    if used.get("none") and (quick or not allow_none):
        # (texels no imagery source covered: the renderer's brown fill. No stand-in then (the mod shows the far
        # ground's photo); a full one is refused BASE_NONE_TRIES times, "none" telling the server why)
        return None if quick else "none"
    rgb = np.asarray(rgb, np.uint8)
    if quick:
        import surface as surfacemod
        # The stand-in is a single imagery pass. Road painting follows on the full base.
        rgb = np.array(surfacemod.enlarge(rgb, out_px or px), np.uint8)
        tmp = staging.tmp_for(path)
        with open(tmp, "wb") as f:
            terraincache.write_photo(f, rgb)
        staging.replace(tmp, path)
        if pack:
            user_dir, base_vfs, ao_vfs, ao_value = cache
            terraincache.base_entry(user_dir, base_vfs, ao_vfs, rgb, ao_value)
        return rgb, used, pending
    import fast
    import surface as surfacemod

    def prepare(rgb):
        if buildings and _s.md is not None:
            try:
                mask = buildingsmod.photo_mask(frame, x0, y0, size, px, _s.md)
                if mask is not None:
                    rgb = buildingsmod.fill_photo(rgb, mask, size, px)
            except Exception as e:      # the photo stays as it is (not kept: rule K)
                log.info("base photo: building mask: %s", e)
                revisit.fault(here=True)
        if roadsmod.ROADS_IN_GROUND:          # (earthd.Server.write_base)
            try:
                rgb = surfacemod.unghost_square(rgb, frame, x0, y0, size, getattr(_s, "surface", None), _s.widths)
            except Exception as e:      # the photo stays as it is (not kept: rule K)
                log.info("base photo: road ghosts: %s", e)
                revisit.fault(here=True)
        return rgb

    def detail(rgb):
        if roadsmod.ROADS_IN_GROUND:          # (earthd.Server.write_base)
            try:
                rgb = surfacemod.paint_square(rgb, frame, x0, y0, size, getattr(_s, "surface", None), _s.widths,
                                              pending=pending)
            except Exception as e:      # the photo stays as it is (not kept: rule K)
                log.info("base photo: roads: %s", e)
                revisit.fault(here=True)
        xs, ys, step = rockfacemod.block_axes(x0, y0, size)
        try:            # (earthd.Server.write_base)
            _, U = heightmap.surface(frame, lambda la, lo: _s.dem.sample(la, lo, rock_zoom), xs, ys)
            rgb = rockfacemod.rock(rgb, frame, x0, y0, size, U, xs[0], ys[0], step)
        except Exception as e:      # (no rock: not kept, rule K)
            log.debug("base photo: rock faces: %s", e)
            revisit.fault(here=True)
            U = None
        if tex.get("snow") is not None:     # (earthd.Server.write_base: winter's snow after the roads and rock)
            import snowcover
            road, water = snowcover.masks(frame, x0, y0, size, rgb.shape[0],
                                          getattr(_s, "surface", None) if roadsmod.ROADS_IN_GROUND else None,
                                          _s.widths, getattr(_s, "md", None))
            rgb = snowcover.apply_kept(tex["snow"], rgb, frame, x0, y0, size, U, xs[0], ys[0], step, road, water,
                                       snowcover.sampler(_s))
        return rgb

    fast.require(564, "terrain base rendering")
    rgb, can = fast._ef.block_base_photo(rgb, can, out_px or px, prepare, detail)
    tmp = staging.tmp_for(path)
    # (terraincache.stored_photo: the game reads the packed cache entry, this file only if that is stale)
    with open(tmp, "wb") as f:
        terraincache.write_photo(f, rgb)
    staging.replace(tmp, path)
    user_dir, base_vfs, ao_vfs, ao_value = cache
    if not pack:
        pass
    elif can is not None:         # (the forest floor faded out through the mips, as the far tiles')
        terraincache.base_entry(user_dir, base_vfs, ao_vfs, rgb, ao_value, (can, size / rgb.shape[0]))
    else:
        terraincache.base_entry(user_dir, base_vfs, ao_vfs, rgb, ao_value)
    if canopy or not pack:
        return rgb, used, pending, can
    return rgb, used, pending


# CPU on the rendering thread, excluding time blocked on downloads, other
# workers and the scheduler. Timing affects admission only, never a cache key.
FAR_EXPENSIVE_NS = 30_000_000


def far_tile(aid, lat, lon, tile, zoom, q, ref_zoom, with_sink, layout, tex):
    """far_geometry and the tile's texture here, written to tex["path"] (the server without its imagery analyses:
    de-shadow and colour match off, a small machine). The texture from the imagery tiles on disk alone, the server's
    chain (Imagery.strict): (Built, (texture bytes, sources used)), or (Built, None) when a tile it needs is not on
    disk (the server renders it, fetching what is missing). On a Steam Deck the textures were most of the server
    process's own CPU, one interpreter for every thread (55 s of a drive), and the far field waited on it. A tile
    built in this anchor's place before (and its texture) comes from the revisit cache."""
    import revisit
    import snowcover
    mask = tex.get("mask") if tex.get("mask") and tex["mask"][1] else None
    k = _far_tile_key(lat, lon, tile, zoom, q, ref_zoom, with_sink, layout, tex)
    got = revisit.load(_s.cache_dir, "far", k)
    quick = bool(tex.get("quick"))      # (the 3D map's quick render: never kept, its sharper one comes later)
    # Driving through new cells: still read prebuilt geometry and textures. Only
    # suppress the second, persistent copy of a finished anchor tile. The caller
    # writes the normal full-detail game shape. Global and spawn tiles stay warm.
    moving = tex.get("moving") and tex.get("keep_fin") and getattr(getattr(_s, "md", None), "cip", None) is not None
    if got is not None:
        blobs, extra = got
        # (a kept file: hard-linked, nothing written; the entry's mask or none, never a file left before: r276a P1)
        mask_here = surfacemod.put_road_mask(tex["path"], blobs.get("mask.dds")) if mask else None
        revisit.place(blobs["tex.dds"], tex["path"])
        built, got = _built_from(blobs["built.npz"], extra), (int(extra["tex_bytes"]), extra["used"])
        built.revisit_faults = (0, 0, None)     # (kept: whole; the server's revisit.received)
        if not quick and not moving:
            _keep_fin(k, built, tex, mask_here, got, lat, lon, revisit.taken(built.revisit_faults))
        return built, got
    adaptive = moving and staging.ADAPTIVE and not quick
    started = time.thread_time_ns() if adaptive else 0
    with revisit.scope() as f0:         # (this build's faults alone: revisit.scope)
        built, got = _far_tile(aid, lat, lon, tile, zoom, q, ref_zoom, with_sink, layout, tex, mask)
    mask_here = getattr(built, "road_mask", None)       # (the render's own mask: _far_tile_, put_road_mask)
    if adaptive and (tex.get("returning") or time.thread_time_ns() - started >= FAR_EXPENSIVE_NS):
        moving = False
    if got is not None and revisit.ON and f0.complete and not quick and not moving:
        try:
            import cip
            where = _where_enu(lat, lon, *tile.bbox, layout=repr(layout), md=_md_versions(),
                               chain=tuple(tex["chain"]), tone=tex["tone"], leaf_on=tex["leaf_on"],
                               season_mode=tex["season_mode"], **({"winter": True} if snowcover.ON else {}))
            # On a first visit keep the bulk-restorable shape instead of
            # serializing the same terrain again as a full Built NPZ. If the
            # finished item already existed but bulk restore missed it (e.g.
            # a lone tile), retain the ordinary per-tile cache for next time.
            direct = (cip.DIRECT and tex.get("keep_fin")
                      and getattr(getattr(_s, "md", None), "cip", None) is not None)
            if direct or adaptive:
                try:
                    if _keep_fin(k, built, tex, mask_here, got, lat, lon, f0, where=where):
                        return built, got
                except Exception as e:
                    log.debug("revisit: finished shape unavailable: %s", e)
            if adaptive:
                # A bulk entry may already exist (e.g. a lone tile). Never
                # promote the same tile a second time as a per-tile NPZ.
                return built, got
            blob, meta = _built_blob(built)
            blobs = {"built.npz": blob, "tex.dds": revisit.Side(tex["path"])}
            if mask_here is not None:
                blobs["mask.dds"] = revisit.Side(mask_here)
            meta.update(tex_bytes=int(got[0]), used={str(n): int(c) for n, c in (got[1] or {}).items()})
            revisit.store(_s.cache_dir, "far", k, blobs, meta, where=where)
            if not direct:
                _keep_fin(k, built, tex, mask_here, got, lat, lon, f0)
        except Exception as e:          # (not kept rather than no tile)
            log.debug("revisit: far tile %s not kept: %s: %s", (tile.level, tile.i, tile.j), type(e).__name__, e)
    return built, got


def _far_tile_key(lat, lon, tile, zoom, q, ref_zoom, with_sink, layout, tex):
    """far_tile's revisit key: what the tile and its texture are built from (farrestore's items are keyed on it)."""
    import revisit
    import roadappearance
    import surface as surfacemod
    mask = tex.get("mask") if tex.get("mask") and tex["mask"][1] else None
    surf = ()           # (a near far tile has the roads painted into its photo: the photo's road surfaces in its key)
    if tile.size / max(int(tex["px"]), 1) <= surfacemod.PHOTO_ROADS_MAX_TEXEL:
        surf = _surf_tags(geodesy.EnuFrame(lat, lon), *tile.bbox)
    import genground
    import imagery as imagerymod
    import season as seasonmod
    import snowcover
    _gx, _gy, gsize = imagerymod.gutter_square(0.0, 0.0, tile.size, int(tex["px"]))
    if genground.far_enabled(tile.level, gsize, int(tex["px"])) and not tex.get("quick"):
        surf = (*surf, genground.far_key(getattr(_s, "md", None), tex.get("gen_trees")))
    # (a source that cannot reach the tile is in neither its chain nor its finished tiles' signatures)
    chain = tuple(imagerymod.place_chain(tex["chain"], lat, lon, imagerymod.box_reach_deg(*tile.bbox)))
    away = set(tex["chain"]) - set(chain)
    fin = tuple(sorted((k, v) for k, v in (tex.get("fin") or {}).items() if k not in away))
    return revisit.key("far", *_far_key(lat, lon, tile, zoom, q, ref_zoom, with_sink, layout), tex["px"],
                       mask[1] if mask else 0, chain, tex["tone"], tex["leaf_on"],
                       seasonmod.season_key(tex["season_mode"], lat), *snowcover.key_parts(tex.get("snow")),
                       bool(tex.get("online")), _s.widths is not None, _s.surface is not None,
                       *((fin,) if fin else ()), *surf,
                       # (the gas station / bus yard / runway pads painted: the server's snapshot handed in with the
                       # job, earthd.Server.tile_pads; a render before a station's road tile is another texture, tq276)
                       ("pads", surfacemod.pads_key(tex.get("pads"))),
                       *roadappearance.photo_key(surfacemod.far_photo_roads(tile.size, int(tex["px"]))))


def _keep_fin(k, built, tex, mask_here, got, lat, lon, faults=None, *, where=None):
    """The far tile's finished shape kept for the bulk restore (farrestore.py) when the server asked for it
    (tex["keep_fin"]: its pooled names' length, given only when the texture is final) and none is kept yet.
    faults: the texture's fault record (revisit.Build): a shape tinted from it is kept only with it whole (rule K).
    mask_here: the texture's own road mask file (surface.put_road_mask; None: none, no side)."""
    n = tex.get("keep_fin")
    if not n or got is None:
        return
    import farrestore
    fk = farrestore.key(k, tex["px"], n)
    if farrestore.has(_s.cache_dir, fk):
        return
    import revisit
    sides = {"tex.dds": revisit.Side(tex["path"])}
    if mask_here is not None:
        sides["mask.dds"] = revisit.Side(mask_here)
    from cliffsettings import SETTINGS as cliff_settings
    # This path is used only for finished anchor photos. Tint the cached shape
    # from that exact photo, after both fresh rendering and cache restoration.
    context = {}
    if cliff_settings.natural or cliff_settings.projected:
        context = dict(cliff_frame=geodesy.EnuFrame(lat, lon),
                       cliff_surface=_paint_surface() if cliff_settings.projected else _s.surface,
                       cliff_texture=tex["path"], texture_faults=faults)
    return farrestore.keep(_s.cache_dir, fk, built, tex["px"], n, sides,
                           {"tex_bytes": int(got[0]), "used": {str(a): int(c) for a, c in (got[1] or {}).items()}},
                           where=where, **context)


def _keep_fin_global(z, x, y, zoom, ref_zoom, layout, built, px, n, texture=None, faults=None):
    """A global far tile's shape kept for the bulk restore (its texture is the server's "fartex"): when its geometry
    is kept (complete) and the server asked (n: its pooled names' length). faults: the texture's fault record
    (revisit.Build): a shape tinted from it is kept only with it whole (rule K)."""
    if not n:
        return
    import farrestore
    import revisit
    kg = revisit.key("fargeo", *_far_global_key(z, x, y, zoom, ref_zoom, layout))
    from cliffsettings import SETTINGS
    import geotiles
    if not revisit.has(_s.cache_dir, "fargeo", kg):
        return  # incomplete geometry must not become a persistent colored shape
    built.fin_base_key = kg
    context = {}
    photo = None
    if SETTINGS.natural:
        if texture is None:
            return
        photo = farrestore.photo_identity(texture)
        context = dict(cliff_frame=geotiles.frame(x, y, z), cliff_surface=_s.surface, cliff_texture=texture,
                       texture_faults=faults)
    fk = farrestore.key(kg, px, n, photo, global_tile=True)
    if farrestore.has(_s.cache_dir, fk):
        return
    farrestore.keep(_s.cache_dir, fk, built, px, n, **context)


def far_restore_find(aid, lat, lon, specs):
    """The far tiles of specs that the revisit cache holds finished (farrestore.py): per spec (loc, {side: kept
    file}, texture px) or None. A spec: ("tile", tile, zoom, q, ref_zoom, with_sink, layout, tex, pxs) (far_tile's
    arguments; tex with keep_fin) or ("global", z, x, y, zoom, ref_zoom, layout, pxs, name_len, photo_identity); pxs: the texture
    sizes to look for, the first found, each by its own snow: tex["snow"] has the road shares (earthd.Server.far_snow),
    a size that draws no roads is keyed without them, one without a water mask without_ice. Nothing is read but the
    packs' indexes."""
    import farrestore
    import revisit
    import snowcover
    import surface as surfacemod
    out = []
    for sp in specs:
        got = None
        try:
            if sp[0] == "tile":
                _, tile, zoom, q, ref_zoom, with_sink, layout, tex, pxs = sp
                snow = tex.get("snow")
                bare = snowcover.without_roads(snow)
                for px in pxs:
                    s = snow if surfacemod.far_snow_roads(tile.size, px) else bare
                    if not surfacemod.far_photo_roads(tile.size, px):
                        s = snowcover.without_ice(s)
                    t = dict(tex, px=px, snow=s)
                    k = _far_tile_key(lat, lon, tile, zoom, q, ref_zoom, with_sink, layout, t)
                    got = farrestore.locate(_s.cache_dir, farrestore.key(k, px, tex["keep_fin"]))
                    if got is not None:
                        got = got + (px,)
                        break
            else:
                _, z, x, y, zoom, ref_zoom, layout, pxs, n, *photo = sp
                kg = revisit.key("fargeo", *_far_global_key(z, x, y, zoom, ref_zoom, layout))
                for px in pxs:
                    fk = farrestore.key(kg, px, n, photo[0] if photo else None, global_tile=True)
                    got = farrestore.locate(_s.cache_dir, fk)
                    if got is not None:
                        got = got + (px,)
                        break
        except Exception as e:      # (that tile the usual way)
            log.debug("far restore: %s: %s: %s", sp[:2], type(e).__name__, e)
            got = None
        out.append(got)
    return out


def _far_tile(aid, lat, lon, tile, zoom, q, ref_zoom, with_sink, layout, tex, mask):
    if not _TRACE:
        return _far_tile_(aid, lat, lon, tile, zoom, q, ref_zoom, with_sink, layout, tex, mask)
    t0, c0 = time.perf_counter(), time.process_time()
    _dem_t.v = 0.0
    _geo_t.v = 0.0
    try:
        return _far_tile_(aid, lat, lon, tile, zoom, q, ref_zoom, with_sink, layout, tex, mask)
    finally:
        log.info("fartrace worker L%d %s: %.0f ms (cpu %.0f), geometry %.0f ms (dem %.0f)", tile.level, tile.key,
                 1000 * (time.perf_counter() - t0), 1000 * (time.process_time() - c0), 1000 * _geo_t.v,
                 1000 * _dem_t.v)


_geo_t = threading.local()


# tex["pads"] when the server's pads round the square failed (earthd.Server.tile_pads): the roads painted without them,
# the texture not kept (rule K; a string, unlike a pad list, survives the pickling as itself). (PADS_SHORT, rings): only
# the runways failed, the gas station and bus yard pads collected before them painted, the texture not kept either
PADS_SHORT = "short"


def _far_tile_(aid, lat, lon, tile, zoom, q, ref_zoom, with_sink, layout, tex, mask):
    import imagery as imagerymod
    import revisit
    import rockface as rockfacemod
    tg = time.perf_counter()
    with revisit.scope() as gb:     # (the geometry's own record: a texture the server renders on its grid, rule K)
        built = _far_geometry(aid, lat, lon, tile, zoom, q, ref_zoom, with_sink, layout)    # (its CPU counted here)
    built.revisit_faults = revisit.record(gb)
    _geo_t.v = time.perf_counter() - tg
    pads = tex.get("pads")
    if isinstance(pads, str):       # (PADS_SHORT: the server's pads failed, painted without them: not kept, rule K)
        revisit.fault(here=True)
        pads = None
    elif isinstance(pads, tuple) and pads and pads[0] == PADS_SHORT:     # (the runways short: the others painted)
        revisit.fault(here=True)
        pads = pads[1]
    im = _imagery(tex)
    frame = geodesy.EnuFrame(lat, lon)
    x0, y0, _, _ = tile.bbox
    px = tex["px"]
    sq = imagerymod.gutter_square(x0, y0, tile.size, px)
    import genground
    rgb = None
    genground.clear_fade()
    generated = genground.ON and not tex.get("quick") and genground.far_enabled(tile.level, sq[2], px)
    if generated:  # (the generated ground's near rings: earthd.Server.render_tile)
        try:
            got = genground.render_far(im, frame, *sq, px, getattr(_s, "md", None), _paint_surface(), _s.widths,
                                       None, True if tex.get("gen_trees") else None, level=tile.level)
            if got is not None:
                rgb, used = got
        except imagerymod.ImageryError:     # (a square's photo not on disk: the server fetches it, far_fetch, and asks
            return built, None              # again)
        except Exception as e:      # (the plain photo, not kept: made again)
            log.debug("far tile %s: generated ground: %s: %s", tile.key, type(e).__name__, e)
            revisit.fault(here=True)
            rgb = None
    try:
        if rgb is None:
            im.quick_all = bool(tex.get("quick"))
            try:
                rgb, used = imagerymod.render_far(im.render, frame, *sq, px, gutter=True)
            finally:
                im.quick_all = False
    except imagerymod.ImageryError:
        return built, None
    import surface as surfacemod
    import snowcover
    import roads as roadsmod
    if isinstance(rgb, imagerymod.FarPhoto):
        rock = rockfacemod.tile_inputs(frame, x0, y0, tile.size, px, built.grid)
        paint = None
        if surfacemod.far_photo_roads(tile.size, px):
            try:
                paint = surfacemod.square_paint_layers(frame, *sq, px, px, _paint_surface(), _s.widths,
                                                       pads=pads or ())
            except Exception as e:      # (no roads painted: not kept, rule K)
                log.debug("road faces of %s: %s", tile.key, e)
                revisit.fault(here=True)
        road = water = None
        if tex.get("snow") is not None and surfacemod.far_photo_roads(tile.size, px):     # (earthd.Server.snow_masks)
            road, water = snowcover.masks(frame, *sq, px, _paint_surface() if roadsmod.ROADS_IN_GROUND else None,
                                          _s.widths, getattr(_s, "md", None), pads=pads or ())
        n = rgb.write(tex["path"], rock, imagerymod.FAR_SRGB, paint=paint,
                      snow=snowcover.look_from_rock(tex.get("snow"), frame, rock, road, water,
                                                    snowcover.sampler(_s)))
        rgb = None
    elif built.grid is not None:          # (earthd.Server.rock_faces)
        try:
            rgb = rockfacemod.tile_rock(rgb, frame, sq, built.grid, x0, y0, tile.size, generated)
        except Exception as e:      # (no rock: not kept, rule K)
            log.debug("rock faces of %s: %s", tile.key, e)
            revisit.fault(here=True)
    import roads as roadsmod
    if rgb is not None and roadsmod.ROADS_IN_GROUND:          # (earthd.Server.road_faces)
        try:
            import surface as surfacemod
            # (the server's pads with the job; a helper's: none. The far pool's processes had no Surface, and the
            # textures made here went without their roads painted in)
            rgb = surfacemod.paint_square(rgb, frame, *sq, _paint_surface(), _s.widths, pads=pads or ())
        except Exception as e:      # (no roads painted: not kept, rule K)
            log.debug("road faces of %s: %s", tile.key, e)
            revisit.fault(here=True)
    if mask:                            # (earthd.Server.write_road_mask)
        m = None
        try:
            import surface as surfacemod
            # (the job's pad snapshot, as the photo's: the one in its key, tq276)
            m = surfacemod.road_mask(frame, *sq, mask[1], _paint_surface(), _s.widths, pads=pads or ())
        except Exception as e:      # (no road mask: not kept, rule K)
            log.debug("road mask of %s: %s", tile.key, e)
            revisit.fault(here=True)
        try:        # (this render's mask or none, never an earlier one's; far_tile keeps what it says: r276a P1)
            built.road_mask = surfacemod.put_road_mask(tex["path"], m)
        except Exception as e:      # (not written or not removed: not kept, rule K)
            log.debug("road mask of %s: %s: %s", tile.key, type(e).__name__, e)
            revisit.fault(here=True)
    if rgb is not None:
        if tex.get("snow") is not None:     # (earthd.Server.finish_tile_texture: after the roads)
            g = None if built.grid is None else rockfacemod.tile_grid(built.grid, tile.size, generated)
            road = water = None
            if surfacemod.far_photo_roads(tile.size, px):
                road, water = snowcover.masks(frame, *sq, px, _paint_surface() if roadsmod.ROADS_IN_GROUND else None,
                                              _s.widths, getattr(_s, "md", None), pads=pads or ())
            rgb = snowcover.apply_kept(tex["snow"], rgb, frame, *sq, g, x0, y0,
                                       tile.size / (g.shape[1] - 1) if g is not None and g.ndim == 2 else 1.0, road,
                                       water, snowcover.sampler(_s))
        n = genground.write_far_dds(tex["path"], rgb, imagerymod.FAR_SRGB)
    return built, (n, used)


def _paint_surface():
    """The Surface this process paints roads into photos with: its own, or (the far pool's processes, which make no
    land-cover masks) one made for the paint on first use, its gas station pads handed in with each job."""
    surf = getattr(_s, "surface", None)
    if surf is None and getattr(_s, "md", None) is not None:
        surf = getattr(_s, "paint_surface", None)
        if surf is None:
            import surface as surfacemod
            surf = _s.paint_surface = surfacemod.Surface(_s.md)
    return surf


def far_paint(lat, lon, x0, y0, size, rgb, pads):
    """earthd.Server.road_faces here: the photo rgb over [x0, x0 + size]² of the anchor's frame with its cells' roads
    painted in (surface.paint_square from the paint lists this process keeps, paintlist.py; pads: the server's gas
    station and runway pads there). Returns (rgb, faults, lidar faults): what the paint read short (revisit.fault; at
    least one when its scope is incomplete), for the server's texture build (revisit.carry: not kept then)."""
    import revisit
    import surface as surfacemod
    surf = _paint_surface()
    if surf is None:
        return rgb, 0, 0
    with revisit.scope() as b:
        out = surfacemod.paint_square(rgb, geodesy.EnuFrame(lat, lon), x0, y0, size, surf, _s.widths, pads=pads or ())
    # (incomplete without a count of its own: a fault of a thread no scope covers, this process's Surface fetching in
    # the background meanwhile; told as one)
    return out, b.n if b.complete or b.n or b.lidar else 1, b.lidar


# --- CPU accounting ---------------------------------------------------------------------------------------------------
# Each job's CPU seconds by kind, logged by the process every CPU_LOG_S at debug level ("worker <pid> cpu: ..."), so a
# recorded session says which pool (road tiles, far buildings, far geometry, terrain blocks) the server's CPU went to.
CPU_LOG_S = 30.0
_cpu = {}
_cpu_logged = [time.monotonic()]


def _accounted(fn):
    import functools

    @functools.wraps(fn)
    def run(*a, **kw):
        c0 = time.process_time()
        try:
            return fn(*a, **kw)
        finally:
            n, t = _cpu.get(fn.__name__, (0, 0.0))
            _cpu[fn.__name__] = (n + 1, t + time.process_time() - c0)
            now = time.monotonic()
            if now - _cpu_logged[0] >= CPU_LOG_S:
                _cpu_logged[0] = now
                try:
                    _log_cpu()
                except Exception as e:     # (a log line never fails the job it follows: a test's stand-in state, 2026-11-16)
                    log.debug("worker cpu log: %s", e)
    return run


def _log_cpu():
    """The periodic per-worker CPU line (_accounted)."""
    shared = [g.shared.stats for g in list(getattr(_s, "graders", {}).values())
              if g is not None and g.shared is not None]
    if os.environ.get("BNGE_DEM_STATS") and getattr(_s, "dem", None) is not None:
        # (measuring the decoded DEM mirror: its tiles written here vs the decodes it saved here)
        st = getattr(_s.dem, "stats", {}) or {}
        log.info("worker %d dem: %s", os.getpid(), {k: v for k, v in st.items() if k.startswith("dem:")})
    log.debug("worker %d cpu: %s%s", os.getpid(),
              ", ".join(f"{k} {v[0]} jobs {v[1]:.1f} s" for k, v in sorted(_cpu.items())),
              "; shared road plans " + ", ".join(f"{k} {sum(st[k] for st in shared):.0f}"
                                                 for k in ("read", "written", "waited", "wait_s"))
              if shared else "")


build = _accounted(build)
terrain_patch = _accounted(terrain_patch)
roads_tile = _accounted(roads_tile)
far_buildings_tile = _accounted(far_buildings_tile)
far_geo = _accounted(far_geo)
base_entry = _accounted(base_entry)
far_geometry = _accounted(far_geometry)
far_global_geometry = _accounted(far_global_geometry)
far_tile = _accounted(far_tile)
far_paint = _accounted(far_paint)
base_photo = _accounted(base_photo)
navgraph = _accounted(navgraph)


# (BNE_ROADSHAPE=profile, P3b, or BNE_ROADSYS=heights, M2: the plans' second stage pinned from this process's bridge
# chains; M2's profiles on the plans' own ground, plan_elev)
import roadshape as _roadshape  # noqa: E402
import roadsys as _roadsys  # noqa: E402
if _joint_built():
    gradingmod.PROFILE_PINS = _profile_pins
def _square_disk():
    """roadsys.DISK: the profile squares kept in the revisit cache (kind "rssq", keyed by the code, the switches and
    the map data's versions; the square's own name holds its region, square and cells' revisions). The server's own
    process's too (_st): the squares its grading solves are the workers' (the same name, the same disk)."""
    import revisit
    st = _st()
    if not revisit.ON or getattr(st, "cache_dir", None) is None:
        return None

    def load(name):
        k = revisit.key("rssq", name, _md_versions(), *_ground_state(st))
        got = revisit.load(st.cache_dir, "rssq", k)
        return None if got is None else got[0].get("sq")

    def save(name, data):
        revisit.store(st.cache_dir, "rssq", revisit.key("rssq", name, _md_versions(), *_ground_state(st)), {"sq": data})
    return load, save


def _ground_state(st):
    """(689, tq240 Codex r240c) The optional inputs of plan_elev, the squares' ground, as key parts: the tunnels' lids
    (state.lids: made only where grading is on, so with BNE_TUNNEL_LIDS=on a server grading and one not shared a key
    over different ground) and the embankments (embankfield.of: with the road widths or without). () when neither:
    the keys as before."""
    out = ()
    if getattr(st, "lids", None) is not None:
        out += ("lids",)
    if embankfield.of(st) is not None:
        out += ("embank", "widths" if (getattr(st, "widths", None) or getattr(st, "road_widths", None)) else "")
    return out


if _roadsys.HEIGHTS:
    _roadsys.GROUND = plan_elev
    _roadsys.DISK_FN = _square_disk
if _roadsys.CEIL:
    # (M5: the ground under the decks from the road tiles' own bridge chains: the store every anchor shares, on the
    # plans' first stage as _bridges makes it under the road system, so the ceiling is the drawn decks' whoever asks)
    _roadsys.DECKS_FN = lambda frame: _bridges(None, frame, _elev_stage1) if getattr(_s, "md", None) is not None else None
_roadsys.AREAS_MD_FN = lambda: getattr(_s, "md", None)     # (BNE_ROADSYS_AREAS: the decks' mapped road areas)
