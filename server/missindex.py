"""Remembered 404s ("this source has no tile there") kept as one small index file per tile column (GitHub #1081: a
player waited a very long time deleting the cache; 28 % of the developer's 734k cache files were empty <y>.404
markers, 203k of them in 16k folders).

A tile source's 404 at <base>/<src>/<z>/<x>/<y> is a line "<y> <unix s>\\n" appended to <base>/<src>/<z>/<x>/_misses;
a tile whose data arrived later is a tombstone line "<y> 0" (the last line of a y wins). The callers still name a miss
by its old marker path ("<dir>/<y>.404": record / clear / when): only the storage changed, and netfetch's miss TTL
(Fetcher.miss_alive) reads the line's time where it read the marker's mtime.

Several processes (the server's main one and its workers) write the same columns: a line goes in with one O_APPEND
write (on Windows under a byte-range lock: its C runtime's append is a seek and a write), so another process's lines
are never lost; nothing is ever rewritten in place. A line cut short (a process killed mid-write) is ended by the next
writer (a newline first) and skipped by the readers, as are damaged lines. Readers keep each column's lines in memory,
keyed by the file's (inode, size, mtime): one stat per lookup, as the marker's exists() was; any change is read
again whole (the files are small: 8 lines median, 136 at most in the developer's cache).

Old caches: <y>.404 files still count until the column is migrated (migrate(): their lines appended with the files'
mtimes as times, then the files deleted). cache.Cache migrates every marker it finds in its start-up walk (a thread of
its own) and then leaves a <src>/_misses_migrated flag in every source folder: lookups under a flagged source skip the
old-marker stat (a source without the flag pays one stat more per lookup, the cost of the marker check before).

Listeners (covermap: the map's cache view counts misses as "resolved"): fn(marker_path, added) for every miss this
process records, clears or migrates.
"""
import logging
import os
import sys
import threading
import time

log = logging.getLogger("earthd.missindex")

NAME = "_misses"                    # the column's index file
SUFFIX = ".404"                     # the old per-tile marker (and the name the callers use for a miss)
MIGRATED = "_misses_migrated"       # in a source folder: no old markers left under it
MEMO_COLUMNS = 8192                 # columns kept in memory per process (the oldest read dropped first)
FLAG_RECHECK_S = 60.0               # a source without the flag looks for it again this often
LOCK_AT = 1 << 30                   # Windows: the byte locked around an append (beyond any real size)
MAX_T = 1e11                        # (a time past this is a damaged line)
IS_WIN = os.name == "nt"

listeners = []

_lock = threading.Lock()
_memo = {}                          # index path -> ((ino, size, mtime_ns), {y: t}), oldest first
_flags = {}                         # source folder -> (flagged, checked at monotonic s)
_colflag = {}                       # column folder -> True: its source is flagged
_EMPTY = {}


_mi_api = _mi_ctx = None


def _mi_native():
    global _mi_api, _mi_ctx
    import fast
    fast.require(703, "tile miss index")
    if getattr(fast._ef, "MISS_INDEX_ABI", None) != 1:
        raise fast.NativeMissing("tile miss index requires MISS_INDEX_ABI 1. Rebuild the native module.")
    _mi_ctx = sys.modules[__name__]
    _mi_api = fast._ef
    return _mi_api


def _mi_read(path):
    with open(path, "rb") as fh:
        return fh.read()


def _mi_call_listener(fn, path, added):
    # Keep Python's active exception and traceback when logging a failed callback.
    try:
        fn(path, added)
    except Exception:
        log.debug("missindex listener failed", exc_info=True)


# --- names ----------------------------------------------------------------------------------------
def split(path):
    """(column folder, y) of a marker path "<dir>/<y>.404"; (None, None) for anything else (rangeread's "<dir>/404")."""
    return (_mi_api or _mi_native()).mi_split(_mi_ctx, path)


def marker(d, y):
    return (_mi_api or _mi_native()).mi_marker(_mi_ctx, d, y)


def index_path(d):
    return os.path.join(d, NAME)


# --- reading --------------------------------------------------------------------------------------
def parse(data):
    """{y: t} of an index file's bytes: whole lines only, the last line of a y wins, a "y 0" clears it; damaged lines
    (a cut-short write, noise) skipped."""
    return (_mi_api or _mi_native()).mi_parse(_mi_ctx, data)


def column(d):
    """{y: t} of the misses remembered in column folder d (the index file only; a copy is not made: don't change it).
    The hot path takes no lock (a dict read); the memo drops its oldest columns past MEMO_COLUMNS."""
    return (_mi_api or _mi_native()).mi_column(_mi_ctx, d)


def _source_of(d):
    """The source folder of column folder d (<src>/<z>/<x> -> <src>)."""
    return (_mi_api or _mi_native()).mi_source_of(_mi_ctx, d)


def migrated(d):
    """Is the source of column d flagged as having no old markers left (MIGRATED)? (A yes is kept per column.)"""
    return (_mi_api or _mi_native()).mi_migrated(_mi_ctx, d)


def _yes(d):
    return (_mi_api or _mi_native()).mi_yes(_mi_ctx, d)


def when(path):
    """The time (unix s) of the 404 remembered for marker path, or None. A path that names no tile (rangeread's
    "<dir>/404") is a marker file of its own: its mtime."""
    return (_mi_api or _mi_native()).mi_when(_mi_ctx, path)


def known(path):
    """A 404 is remembered for marker path (whatever its age)."""
    return (_mi_api or _mi_native()).mi_known(_mi_ctx, path)


# --- writing --------------------------------------------------------------------------------------
def _append(p, data):
    """data appended to file p in one write (made with its folder if missing); a line cut short before it is ended
    first. Windows: under a byte-range lock (LOCK_AT) so two processes' appends never land on the same offset."""
    return (_mi_api or _mi_native()).mi_append(_mi_ctx, p, data)


def _notify(path, added):
    return (_mi_api or _mi_native()).mi_notify(_mi_ctx, path, added)


def _group(paths):
    return (_mi_api or _mi_native()).mi_group(_mi_ctx, paths)


def record(paths, disk=None, t=None):
    """Remember 404s at marker paths (one path or a list; one append per column), at time t (default: now: the miss
    TTL starts). disk: the cache's bookkeeping (cache.Cache / NoCache: wrote() of the index file)."""
    return (_mi_api or _mi_native()).mi_record(_mi_ctx, paths, disk, t)


def clear(path, disk=None):
    """Data arrived for marker path's tile: its remembered 404 (index line, or an old marker file) is cleared. True when
    there was one."""
    return (_mi_api or _mi_native()).mi_clear(_mi_ctx, path, disk)


# --- old markers ----------------------------------------------------------------------------------
def legacy(d):
    """[(y, mtime)] of the old <y>.404 marker files in column folder d."""
    return (_mi_api or _mi_native()).mi_legacy(_mi_ctx, d)


def migrate(d, disk=None, found=None):
    """Column folder d's old marker files into its index (their mtimes as the times; a y the index already has keeps
    its line), then deleted. found: [(y, mtime)] already listed (else listed now). -> markers migrated, or None when
    they could not be (an append that failed: the files stay)."""
    return (_mi_api or _mi_native()).mi_migrate(_mi_ctx, d, disk, found)


def flag_sources(base, skip=()):
    """MIGRATED written in every source folder under base (<root>/imagery, <root>/dem: a folder with zoom folders) that
    lacks it, but the ones in skip (old markers left there). -> flags written."""
    return (_mi_api or _mi_native()).mi_flag_sources(_mi_ctx, base, skip)


def reset_memo():
    """Forget the memo and the flags (tests)."""
    with _lock:
        _memo.clear()
        _flags.clear()
        _colflag.clear()
