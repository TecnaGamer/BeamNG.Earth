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
import argparse  # noqa: E402,F401  (host API for sharehelper.rs)
import json  # noqa: E402,F401  (host API for sharehelper.rs)
import logging  # noqa: E402
import serverlog  # noqa: E402
import math  # noqa: E402,F401  (host API for sharehelper.rs)
import dmath  # noqa: E402,F401  (host API for sharehelper.rs)
import multiprocessing  # noqa: E402,F401  (host API for sharehelper.rs)
import time  # noqa: E402
import zlib  # noqa: E402,F401  (host API for sharehelper.rs)

log = logging.getLogger("earthd.sharehelper")

RADIUS_M = float(os.environ.get("BNGE_HELPER_RADIUS_M", 2500.0))  # the cells this near a player are planned
AHEAD_S = 30.0                  # ... and those this many seconds ahead along its heading (at an assumed speed)
AHEAD_V = 25.0                  # m/s for that (the spool has headings, not speeds)
POLL_S = 3.0
SIG = "w1s1"                    # the plans' usual signature (road widths and the sea on; the workers give the real one)

_w = {}
_sh_api = None
_sh_ctx = sys.modules[__name__]


def _sh_native():
    global _sh_api
    import fast
    fast.require(703, "BeamMP planning helper")
    if getattr(fast._ef, "SHARE_HELPER_ABI", None) != 1:
        raise fast.NativeMissing("Rebuild earthfast for the BeamMP planning helper. " + fast.REBUILD)
    _sh_api = fast._ef
    return _sh_api


def _sh_shutdown_error(error):
    # Preserve the active exception for host cleanup hooks.
    try:
        raise error
    except BaseException:
        serverlog.shutdown()


def _sh_exit_error(exit_file, error):
    # The file protocol and any exception it raises must see the active error.
    try:
        raise error
    except BaseException:
        return bool(exit_file(*sys.exc_info()))


def _sh_worker_report(error, level, args, *started):
    # Logging and clock hooks can inspect or re-raise the active exception.
    try:
        raise error
    except BaseException:
        getattr(log, level)(*args, type(error).__name__, error)
        if started:
            return time.perf_counter() - started[0]


def _init_worker(cache):
    """A planning process: blockworker set up as the server's road processes are (as bake_area does)."""
    return (_sh_api or _sh_native()).sh_init_worker(_sh_ctx, cache)


def _warm_versions():
    """The weekly rail / lane builds' versions asked for (the map data's versions() knows them only once asked: a grader
    made before would key its plans by versions with None in them, not the players')."""
    return (_sh_api or _sh_native()).sh_warm_versions(_sh_ctx)


def _expect(lat, lon):
    """(signature, map data versions) of this worker's plans (its grader's PlanCache: the players' road processes make
    theirs the same way), or None."""
    return (_sh_api or _sh_native()).sh_expect(_sh_ctx, lat, lon)


def _plan(args):
    """Plan cell (z, x, y) (its plans and every neighbour's they read), kept in this helper's revisit cache. -> (cell,
    seconds, ok)."""
    return (_sh_api or _sh_native()).sh_plan(_sh_ctx, args)


def b64(data):
    """The plugin's base64 ("-" for "Z": BeamMP's launcher aborts on "Zp")."""
    return (_sh_api or _sh_native()).sh_b64(_sh_ctx, data)


def store_put(share_dir, iid, key, code, data, chunk):
    """Item key (its plans npz bytes) into the plugin's store as an upload would be."""
    return (_sh_api or _sh_native()).sh_store_put(_sh_ctx, share_dir, iid, key, code, data, chunk)


def _read(path):
    return (_sh_api or _sh_native()).sh_read(_sh_ctx, path)


def wanted_cells(players, misses, code, have, sig=SIG):
    """[(distance m, cell)] to plan for the players of expect code: the cells within RADIUS_M of each and AHEAD_S ahead
    of its heading, and the missed ones; nearest to any of those players first. have(cell): already there."""
    return (_sh_api or _sh_native()).sh_wanted_cells(_sh_ctx, players, misses, code, have, sig)


def main():
    return (_sh_api or _sh_native()).sh_main(_sh_ctx)


def prepare_env(environ=None):
    """The run's switches, put into environ (os.environ) at the run's start (Codex r279-flip3 #5: at import they leaked
    into every test process that imports this module, turning the build switches on for the tests after it): what it
    plans goes to other players, so never with Hong Kong's measured heights or terrain (roadz.hk_cell) nor
    Switzerland's cut cells (roadz.tlm_tags); and the Experimental switches on by default as a default player's
    launcher gives them (experimental.DEFAULT_ON, one set by hand kept). Called before any planning module is imported
    (they read the switches at import) and before the pool starts (its spawned workers inherit the environment)."""
    return (_sh_api or _sh_native()).sh_prepare_env(_sh_ctx, environ)


def set_namespace(cache):
    """The revisit keys' namespace of this helper's run (revisit.namespace: "dec" with the decision archive on, decseen
    off on a cache whose decisions/ folder exists, else ()), decided ONCE here for its cache as earthd decides a
    player's, before the pool starts: exported in revisit.NS_ENV (one inherited from elsewhere not taken) for the
    workers (spawned: they inherit the environment) and this process, revisit.CACHE_DIR set as the workers set it.
    tq557 iso-E (Codex r7 P1-1): only the workers set CACHE_DIR and nobody exported it, so on a cache with decisions/
    the workers planned decseen and this process read () keys: a plan kept there before (possibly an archive answer)
    published under the new sharing code, and the workers' own never found (and this process's plan keys took
    roadsurf's verdicts from the default cache, not this one). -> the namespace."""
    return (_sh_api or _sh_native()).sh_set_namespace(_sh_ctx, cache)


def run(a):
    def plans_code(mpshare, pc):
        return mpshare.plans_code(pc._bake_expect())

    return (_sh_api or _sh_native()).sh_run(_sh_ctx, a, plans_code)


if __name__ == "__main__":
    main()
