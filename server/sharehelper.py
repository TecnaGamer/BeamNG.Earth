#!/usr/bin/env python3
"""The BeamMP server's helper (shared world generation v2, .claude/work/mp_share_v2.md; the user, 2026-11-02: "also let
the server itself help generate terrain"): our world server's planning, headless, next to a BeamMP server with the
BeamNG.Earth plugin. It reads the plugin's spool (Resources/Server/BeamNGEarth/spool: players.json, misses.json),
plans the map cells round the players (nearest first, ahead of their headings) and the ones they asked for and the
store did not have, and writes each into the plugin's store (store/<id[:2]>/<id>: a header line, then base64 chunks
in the plugin's alphabet, zlib-compressed), where the plugin serves it to every player who asks.

Only for the players whose expect is this helper's own (the same release's formats, settings and map data versions):
their items have the same keys. Workers are set up as the world server's road processes are (blockworker.init, as
tools/bake_area.py does).

  python3 server/sharehelper.py --share-dir ~/BeamMP-Earth-Server/Resources/Server/BeamNGEarth --cache ~/.cache/bnge-helper --procs 4
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import npyguard  # noqa: E402,F401  (first: numpy's AVX-512 kernels held back before anything imports numpy)
import argparse  # noqa: E402
import json  # noqa: E402,F401  (host API for sharehelper.rs)
import logging  # noqa: E402
import serverlog  # noqa: E402
import math  # noqa: E402,F401  (host API for sharehelper.rs)
import dmath  # noqa: E402,F401  (host API for sharehelper.rs)
import multiprocessing  # noqa: E402
import time  # noqa: E402
import zlib  # noqa: E402,F401  (host API for sharehelper.rs)

log = logging.getLogger("earthd.sharehelper")

RADIUS_M = float(os.environ.get("BNGE_HELPER_RADIUS_M", 2500.0))  # the cells this near a player are planned
AHEAD_S = 30.0                  # ... and those this many seconds ahead along its heading (at an assumed speed)
AHEAD_V = 25.0                  # m/s for that (the spool has headings, not speeds)
POLL_S = 3.0
SIG = "w1s1"                    # the plans' usual signature (road widths and the sea on; the workers give the real one)

_w = {}
_ctx = sys.modules[__name__]


def _native():
    """sharehelper.rs: the cells to plan and the plugin's store and spool files. (The helper's loop and its workers are
    here: they wait for downloads and for each other, which no Rust frame may do.)"""
    import fast
    fast.require(714, "BeamMP planning helper")
    if getattr(fast._ef, "SHARE_HELPER_ABI", None) != 2:
        raise fast.NativeMissing(f"BeamMP planning helper needs SHARE_HELPER_ABI 2: {fast.REBUILD}")
    return fast._ef


def _sh_exit_error(exit_file, error):
    # The file protocol and any exception it raises must see the active error.
    try:
        raise error
    except BaseException:
        return bool(exit_file(*sys.exc_info()))


def _init_worker(cache):
    """A planning process: blockworker set up as the server's road processes are (as bake_area does)."""
    import blockworker as bw
    import earthd
    earthd.raise_open_files()
    bw.init(cache, False, True, True, True, True, None, logging.WARNING, bw.AIRPORTS_POINTER, True, 0, None, False)
    _w["bw"] = bw
    _warm_versions()


def _warm_versions():
    """The weekly rail / lane builds' versions asked for (the map data's versions() knows them only once asked: a grader
    made before would key its plans by versions with None in them, not the players')."""
    md = getattr(_w["bw"]._s, "md", None)
    for t in (getattr(md, "rail_tags", None), getattr(md, "lane_tags", None)):
        if t is not None and hasattr(t, "version"):
            try:
                t.version()
            except Exception as ex:
                log.info("helper: %s version: %s: %s", type(t).__name__, type(ex).__name__, ex)
    import roadz
    if roadz.ON and roadz.DE_ON:        # (Germany's measured decks: their build in versions() too, decided here)
        try:
            import dedom
            dedom.identity()
        except Exception as ex:
            log.info("helper: dedecks: %s: %s", type(ex).__name__, ex)


def _expect(lat, lon):
    """(signature, map data versions) of this worker's plans (its grader's PlanCache: the players' road processes make
    theirs the same way), or None."""
    _warm_versions()
    g, _ = _w["bw"]._s.anchor(1, lat, lon)
    pc = getattr(g, "shared", None) if g is not None else None
    if pc is None or pc.persist is None:
        return None
    return pc.signature, pc.persist[1][2]        # (as it is: the revisit key is its repr, a tuple must stay one)


def _plan(args):
    """Plan cell (z, x, y) (its plans and every neighbour's they read), kept in this helper's revisit cache. -> (cell,
    seconds, ok)."""
    z, x, y = args
    import numpy as np
    import mapcells
    bw = _w["bw"]
    t0 = time.perf_counter()
    try:
        k = mapcells.CellKey(z, x, y)
        w, s, e, n = k.bounds()
        la, lo = k.center()
        g, _ = bw._s.anchor(1, la, lo)
        LA, LO = np.meshgrid(np.linspace(s, n, 3), np.linspace(w, e, 3))
        g.prepare(LA.ravel(), LO.ravel())
        return (z, x, y), time.perf_counter() - t0, True
    except Exception as ex:
        log.warning("helper: cell %s: %s: %s", (z, x, y), type(ex).__name__, ex)
        return (z, x, y), time.perf_counter() - t0, False


def b64(data):
    """The plugin's base64 ("-" for "Z": BeamMP's launcher aborts on "Zp")."""
    import mpshare
    return mpshare.b64e(data)


def store_put(share_dir, iid, key, code, data, chunk):
    """Item key (its plans npz bytes) into the plugin's store as an upload would be."""
    return _native().sh_store_put(_ctx, share_dir, iid, key, code, data, chunk)


def _read(path):
    return _native().sh_read(_ctx, path)


def wanted_cells(players, misses, code, have, sig=SIG):
    """[(distance m, cell)] to plan for the players of expect code: the cells within RADIUS_M of each and AHEAD_S ahead
    of its heading, and the missed ones; nearest to any of those players first. have(cell): already there."""
    return _native().sh_wanted_cells(_ctx, players, misses, code, have, sig)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--share-dir", required=True, help="the plugin's folder (Resources/Server/BeamNGEarth)")
    ap.add_argument("--cache", required=True, help="this helper's own cache folder (the map data, DEM, its plans)")
    ap.add_argument("--procs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    a = ap.parse_args()
    serverlog.configure(logging.INFO)
    try:
        run(a)
    finally:
        serverlog.shutdown()


def prepare_env(environ=None):
    """The run's switches, put into environ (os.environ) at the run's start (Codex r279-flip3 #5: at import they leaked
    into every test process that imports this module, turning the build switches on for the tests after it): what it
    plans goes to other players, so never with Hong Kong's measured heights or terrain (roadz.hk_cell) nor
    Switzerland's cut cells (roadz.tlm_tags); and the Experimental switches on by default as a default player's
    launcher gives them (experimental.DEFAULT_ON, one set by hand kept). Called before any planning module is imported
    (they read the switches at import) and before the pool starts (its spawned workers inherit the environment)."""
    import experimental
    environ = os.environ if environ is None else environ
    environ["BNE_ROADZ_HK"] = "off"
    environ["BNE_HKDTM"] = "off"
    environ["BNE_ROADZ_TLM"] = "off"
    experimental.apply_defaults(environ)
    return environ


def set_namespace(cache):
    """The revisit keys' namespace of this helper's run (revisit.namespace: "dec" with the decision archive on, decseen
    off on a cache whose decisions/ folder exists, else ()), decided ONCE here for its cache as earthd decides a
    player's, before the pool starts: exported in revisit.NS_ENV (one inherited from elsewhere not taken) for the
    workers (spawned: they inherit the environment) and this process, revisit.CACHE_DIR set as the workers set it.
    tq557 iso-E (Codex r7 P1-1): only the workers set CACHE_DIR and nobody exported it, so on a cache with decisions/
    the workers planned decseen and this process read () keys: a plan kept there before (possibly an archive answer)
    published under the new sharing code, and the workers' own never found (and this process's plan keys took
    roadsurf's verdicts from the default cache, not this one). -> the namespace."""
    import revisit
    revisit.CACHE_DIR = cache
    os.environ.pop(revisit.NS_ENV, None)
    ns = revisit.namespace(cache)
    os.environ[revisit.NS_ENV] = revisit.namespace_value(ns)
    return ns


def run(a):
    prepare_env()                   # (first: before the planning imports below and the pool)
    os.makedirs(a.cache, exist_ok=True)
    ns = set_namespace(a.cache)     # (before anything keys a plan and before the pool)
    import mpshare
    import plancache
    import revisit
    if mpshare.out_dir(a.cache, ns) is None:
        # (an archive-on run: its plans are made from the archive's facts and never shared, tq557 D3 S7; a hub of
        # such a session has no upload queue either: nothing to plan for the players)
        log.error("helper: the decision archive is on (%s %s): its plans are never shared; not planning",
                  revisit.NS_ENV, revisit.namespace_value(ns))
        return
    # (the map data's Overture release, decided once as a player's app decides it, before the pool starts and before
    # anything reads map data: its plans' expect is of it, and players of another release have another code: never
    # mixed, overturepick.choose_for_process)
    import overturepick
    log.info("helper: Overture release %s", overturepick.choose_for_process(a.cache))
    plancache.start_run(a.cache)
    import pagesdata                # (the server's weekly builds when it started this helper, else one of its own)
    pagesdata.ensure_session(a.cache)
    # (a cell whose lidar answer is late keeps the rule and its plans are not kept: wait for it, as bake_area does; the
    # items' codes are the bake expect's, without the build switches, so the players still match)
    os.environ.setdefault("BNE_LIDAR_GAPS_WAIT", "120")
    import earthd
    earthd.raise_open_files()
    import mapdata
    mapdata.start_pruner(a.cache)   # (the workers write the mirror and only signal; this process prunes it)
    pool = multiprocessing.get_context("spawn").Pool(a.procs, initializer=_init_worker, initargs=(a.cache,))
    chunk = mpshare.CHUNK
    pending = {}                    # cell -> AsyncResult
    done = set()
    stats = {"planned": 0, "stored": 0, "failed": 0, "s": 0.0}
    log.info("helper: %d planning processes, share dir %s", a.procs, a.share_dir)
    last_log = 0.0
    while True:
        players = (_read(os.path.join(a.share_dir, "spool", "players.json")) or {}).get("players") or []
        misses = (_read(os.path.join(a.share_dir, "spool", "misses.json")) or {}).get("misses") or []
        here = next(((p["lat"], p["lon"]) for p in players if isinstance(p, dict)
                     and isinstance(p.get("lat"), (int, float)) and isinstance(p.get("lon"), (int, float))), None)
        got = pool.apply(_expect, here) if here else None
        if not got or any(v is None for v in (got[1] or {}).values() if not isinstance(v, (list, dict))):
            time.sleep(POLL_S)          # (nobody there, or the map data's weekly versions not known yet)
            continue
        sig, versions = got
        pc = plancache.PlanCache(os.path.join(a.cache, "plans", os.environ.get(plancache.RUN_ENV) or "helper"), sig,
                                 versions=versions)
        pc.persist = (a.cache, (plancache.FRAMES, sig, versions))
        code = mpshare.plans_code(pc._bake_expect())   # (the players' sharing code, tq557 iso-D)
        if revisit.namespace() != ns:   # (the run's one namespace, set_namespace: never another's plans published)
            raise RuntimeError(f"helper: revisit namespace {revisit.namespace()} is not the run's {ns}")

        def have(cell, code=code, sig=sig):
            key = f"plans/{sig}/{cell[0]}_{cell[1]}_{cell[2]}"
            iid = mpshare.item_id(code, key)
            return cell in done or cell in pending or os.path.exists(
                os.path.join(a.share_dir, "store", iid[:2], iid))
        todo = wanted_cells(players, misses, code, have, sig)
        free = a.procs * 2 - len(pending)
        for _d, cell in todo[:max(0, free)]:
            pending[cell] = pool.apply_async(_plan, (cell,))
        for cell in [c for c, r in pending.items() if r.ready()]:
            r = pending.pop(cell)
            _cell, sec, ok = r.get()
            stats["s"] += sec
            got = pc._kept(cell) if ok else None
            if got is None:
                stats["failed"] += 1        # (short of something: planned again when asked again)
                continue
            key = f"plans/{sig}/{cell[0]}_{cell[1]}_{cell[2]}"
            store_put(a.share_dir, mpshare.item_id(code, key), key, code, got.read(), chunk)
            done.add(cell)
            stats["planned"] += 1
            stats["stored"] += 1
        now = time.monotonic()
        if now - last_log > 30:
            last_log = now
            n_mine = sum(1 for p in players if (p.get("codes") or {}).get("plans") == code)
            log.info("helper: %d players (%d with our code %s), %d cells to plan, %d planning, %d stored (%.0f CPU-s), "
                     "%d failed", len(players), n_mine, code, len(todo), len(pending), stats["stored"], stats["s"],
                     stats["failed"])
        time.sleep(POLL_S)


if __name__ == "__main__":
    main()
