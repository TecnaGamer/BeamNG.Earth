"""Baked world packs (2026-11-02, the user: "drive through NYC at 500 mph on all devices"; first visits too).

A first visit's heavy, map-only work is baked offline (tools/bake_area.py; a GitHub Actions job of the data repo) and
shipped as one file per region: each map cell's road plans (grading: 10-30 CPU-s a dense cell) and road facts
(roads._cell_ranges / road_specs: ~2 CPU-s). At 500 mph a run down Manhattan needs a cell every ~8 s, more than a
server's four threads could plan.

A pack is valid only for the inputs it was made from (its "meta"): the map data's versions (Overture release, lanes,
rails ...), the plans' signature and frames, and the formats (plancache.PLANS_FORMAT, roads.FACTS_FORMAT: bumped when
their output changes, tests/test_bake_formats.py checks it) instead of the revisit cache's code hash. A pack whose meta
differs is not read.

The file: MAGIC, the index's length (8 bytes, little endian), the index (JSON: {"meta": {...}, "items": {key:
[offset, length]}}, offsets from the end of the index), then the items. Keys: "plans/<sig>/<z>_<x>_<y>" (plancache's
npz bytes) and "facts/<kind>/<extra>/<cell>" (roads' facts JSON). Packs live in <cache>/bake/*.bnge.
"""
import json  # noqa: F401 - host service used by bakepack.rs
import logging
import os  # noqa: F401 - host service used by bakepack.rs
import struct  # noqa: F401 - host service used by bakepack.rs
import sys
import threading
import dmath  # noqa: F401 - host service used by bakepack.rs

log = logging.getLogger("earthd.bakepack")

MAGIC = b"BNGEBAKE1\n"
SUBDIR = "bake"
SUFFIX = ".bnge"
BAKE_FORMAT = 1

_lock = threading.Lock()
_packs = {}             # cache dir -> [Pack]
_seen = {}              # cache dir -> the pack files' (name, size, mtime) when last listed


_bp_api = None
_bp_ctx = None


def _bp_native():
    global _bp_api, _bp_ctx
    import fast
    fast.require(703, "baked road packs")
    if getattr(fast._ef, "BAKE_PACK_ABI", None) != 1:
        raise fast.NativeMissing("Rebuild earthfast for baked road packs. " + fast.REBUILD)
    _bp_ctx = sys.modules[__name__]
    _bp_api = fast._ef
    return _bp_api


def _bp_except(error, callback, *args):
    # Host logging hooks can inspect the active exception.
    try:
        raise error
    except BaseException:
        return callback(*args)


def _bp_exit_error(exit_file, error):
    # The file protocol and any exception it raises must see the active error.
    try:
        raise error
    except BaseException:
        return bool(exit_file(*sys.exc_info()))


class Writer:
    """Items into a pack file (bake_area.py): add(key, bytes), then close(meta)."""

    def __init__(self, path):
        return (_bp_api or _bp_native()).bp_writer_init(_bp_ctx, self, path)

    def add(self, key, data):
        return (_bp_api or _bp_native()).bp_writer_add(_bp_ctx, self, key, data)

    def close(self, meta):
        return (_bp_api or _bp_native()).bp_writer_close(_bp_ctx, self, meta)


class Pack:
    """One pack file, read in place (its index in memory)."""

    def __init__(self, path):
        return (_bp_api or _bp_native()).bp_pack_init(_bp_ctx, self, path)

    def get(self, key):
        return (_bp_api or _bp_native()).bp_pack_get(_bp_ctx, self, key)


def packs(cache_dir):
    """The valid-looking packs of a cache (listed again when the folder changes)."""
    return (_bp_api or _bp_native()).bp_packs(_bp_ctx, cache_dir)


def _matches(pack, expect):
    return (_bp_api or _bp_native()).bp_matches(_bp_ctx, pack, expect)


def find(cache_dir, key, expect):
    """The bytes of item key from a pack whose meta has every (key, value) of expect, or None (always in an endpoint
    session: the packs are made on the pinned heights, round 2 #16)."""
    return (_bp_api or _bp_native()).bp_find(_bp_ctx, cache_dir, key, expect)


def plans_key(signature, cell):
    return (_bp_api or _bp_native()).bp_plans_key(_bp_ctx, signature, cell)


def facts_key(kind, extra, cell):
    return (_bp_api or _bp_native()).bp_facts_key(_bp_ctx, kind, extra, cell)


# --- the data repo's packs (its "bake" release: index.json and one .bnge per region) ------------------------------
RELEASE_URL = "https://github.com/TecnaGamer/BeamNG.Earth-data/releases/download/bake/"
INDEX_TTL_S = 24 * 3600     # index.json read again after this long
CHECK_S = 600.0             # a place's packs looked for at most this often ...
CHECK_RETRY_S = 30.0        # ... sooner while the map data's versions are not all known yet
NEAR_M = 5000.0             # a pack within this of the player is fetched
_sync = {"at": -1e9, "busy": False, "backoff": None}


# Switches whose output is confined to cells that are never baked or shared (roadz.hk_cell: Hong Kong's measured heights
# and terrain stay on the computer that read them): the packs and the BeamMP helper are made with both off
# (sharehelper.py, bake_area), the players' servers with both on; the cells they change are left out by cell instead;
# and Switzerland's (roadz.tlm_tags, from BNE_ROADZ_TLM_DIR too: no pack or archive is made with its cells)
CELL_SCOPED = frozenset({"BNE_ROADZ_HK", "BNE_HKDTM", "BNE_ROADZ_TLM", "BNE_ROADZ_TLM_DIR", "BNGE_ROADZ_TLM_URL"})
_switches = []


def switches():
    """The build switches a pack's (or a BeamMP share's, mpshare.expect_code) items were made with: revisit.switches_key's
    BNE_* that change output, the settings page's Experimental ones among them, without CELL_SCOPED and the switches no
    plan or fact depends on (revisit.PLAN_NEUTRAL: the same key as revisit.plans_switches_key's); in its meta and in
    every expect: a pack made with other switches (the defaults, for a player with an experimental switch on) holds
    other plans and facts. The bridge profile as the roads read it (earthd writes its CLI default into the
    environment, the helper and bake_area do not: the same rule as the decision archives). Once a process."""
    return (_bp_api or _bp_native()).bp_switches(_bp_ctx)


def _expect_for(md, signature):
    return (_bp_api or _bp_native()).bp_expect_for(_bp_ctx, md, signature)


def _get(net, url, path, cap):
    return (_bp_api or _bp_native()).bp_get(_bp_ctx, net, url, path, cap)


def sync(cache_dir, net, md, lat, lon, signature, now=None):
    """The data repo's packs near (lat, lon) that fit this server (_expect_for) into <cache>/bake, once (a background
    thread's job: earthd calls it as the player moves). Returns the names fetched now."""
    return (_bp_api or _bp_native()).bp_sync(_bp_ctx, cache_dir, net, md, lat, lon, signature, now)


def _read_index(ip):
    """The release's index.json on disk (a dict), or None (none, unreadable)."""
    return (_bp_api or _bp_native()).bp_read_index(_bp_ctx, ip)


class _Meta:
    def __init__(self, meta):
        return (_bp_api or _bp_native()).bp_meta_init(_bp_ctx, self, meta)


def index_of(folder):
    """{"packs": [{name, size, bbox, meta}]} of the packs in folder (tools/bake_area.py --index: the release's
    index.json)."""
    return (_bp_api or _bp_native()).bp_index_of(_bp_ctx, folder)
