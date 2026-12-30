"""Byte ranges of large remote files (GeoParquet, Cloud-Optimised GeoTIFF) through netfetch, cached on
disk in fixed blocks (docs/ARCHITECTURE.md "Map data").

The map-data pipeline (mapdata.py) never downloads a whole Overture parquet file (0.1-0.5 GB) or a
WorldCover / canopy-height COG (0.1-0.3 GB): it reads the parts a cell needs with HTTP Range
requests. Every request goes through the server's netfetch.Fetcher (the host's rate limit, slots,
retries, circuit breaker, request kind), so DuckDB never opens a socket of its own: DuckDB reads the
parquet through the fsspec filesystem below, whose reads land here.

  * RemoteFile(urls, size, cache_dir, fetcher): the file at the first URL (later URLs are mirrors of
    the same bytes, asked in turn when a host cannot deliver: Overture's AWS bucket, then Azure).
    read(start, end, kind) returns bytes [start, end). The file is split into BLOCK-byte blocks; a
    read fetches the blocks it lacks, consecutive ones in one Range request (at most MAX_RUN
    blocks), and keeps each block as its own file <cache_dir>/<block index>.blk (written atomically,
    so a crash or the cache cap's LRU eviction only costs a re-fetch). Two threads that need the
    same block fetch it once. One LRU for all RemoteFiles of the process (MEM_BYTES) serves re-reads
    of hot blocks (a parquet footer is read once per query): in the pools' workers it holds each block's
    file memory-mapped, so the bytes are the system's file cache, one copy for all of them (MAP_MIN);
    everything else comes from the disk: a long drive passes dozens of source files.
  * NetfetchFS: an fsspec filesystem over RemoteFiles for DuckDB (duckdb.register_filesystem). The
    request kind is the protocol (nfdemand://, nfprefetch://, nfbackground://, nfpredownload://),
    because DuckDB reads from its own threads; paths are resolved to RemoteFiles by a callable.

Content-addressing: a block's bytes are a pure function of (file, block index) for the immutable
release files this is used with (an Overture release, WorldCover v200, CHMv2), so the cache never
needs revalidating; the caller puts the release id into cache_dir.
"""
import datetime
import logging
import mmap
import os
import re
import threading
import time
from collections import OrderedDict

import netfetch
import staging
import xproc

log = logging.getLogger("earthd.mapdata")

BLOCK = 256 * 1024          # bytes per cached block
MAX_RUN = 64                # blocks per Range request (16 MiB) ...
# ... but a read of more than PAR_BLOCKS blocks goes out as PAR_BLOCKS-block requests at once (RUN_THREADS, the mirrors
# taking turns): a far host's single connection can be slow while the line is not (a player's large downloads at
# ~1 MB/s each, 2026-11-04): a 10 MB row group was one 10 s request, its buildings' road tiles waited ~1 min.
PAR_BLOCKS = int(os.environ.get("BNGE_RANGE_PAR_BLOCKS") or 8)
RUN_THREADS = 8
_pool = None
_pool_lock = threading.Lock()


def _run_pool():
    global _pool
    with _pool_lock:
        if _pool is None:
            from concurrent.futures import ThreadPoolExecutor
            _pool = ThreadPoolExecutor(RUN_THREADS, thread_name_prefix="range-run")
        return _pool


def quiet_call(quiet, fn, *a):
    """fn(*a) on a pool thread with the caller's netfetch "quiet" state (a predownload's errors are no build's)."""
    prev = getattr(netfetch._quiet, "on", False)
    netfetch._quiet.on = quiet
    try:
        return fn(*a)
    finally:
        netfetch._quiet.on = prev
BLOCK_WAIT_S = 60.0         # a block another process is fetching is waited for this long (xproc.once)
MEM_BYTES = 64 * 1024 * 1024    # in-memory block LRU shared by every RemoteFile of the process
# A block's file at least this long is kept in that LRU memory-mapped (read-only), not as a copy of its bytes: every
# server process that read remote files held its own 64 MiB of them for good (the last blocks of the last place:
# Windows, 2026-11-12, 67 MB in each of 10 processes two teleports into Manhattan), the same blocks in most of them.
# Mapped, they are the system's file cache: one copy whatever the number of processes, and the system's to drop when
# memory is short. Measured there from a first visit's state (three teleports, the raw blocks on disk, the cells
# built again): 7 processes with 67 MB of blocks each, 469 MB of copies -> 2 MB (467 MB mapped); a block's first
# read from disk 290 -> 180 us, a 4 KB read of a held block 1.7 -> 2.4 us, a 2 MiB read the same (rrbench, scratch).
# Shorter ones (the lidar bias's 16 KB blocks, a file's short last block) stay copies: a mapping
# costs a descriptor (CPython's mmap keeps its own; earthd.raise_open_files) and an address range, 512 of them at
# most this way. BNGE_RANGE_MAP=0: copies, as before (A/B).
# Only the pools' worker processes map (map_blocks, blockworker.init): a mapped block's pages come from the disk on page
# faults with the GIL held, and in the server's own process the event loop would wait for them. That one keeps copies.
# A mapped file cannot be deleted or replaced on Windows: a second write of the same block keeps the copy there
# (staging.replace_cached), and a block not used for MAP_KEEP_S is let go (drop_idle), long before "Clear cache" would
# delete its file (cache.CLEAR_KEEP_S): an idle worker holds none.
MAP_MIN = 128 * 1024 if os.environ.get("BNGE_RANGE_MAP", "1") != "0" else None
MAP_KEEP_S = 120.0
MAP_SWEEP_S = 30.0
# Where the system takes the advice (Linux, macOS, the BSDs; not Windows), a block is asked for whole when it is mapped:
# the system reads it ahead in the background, in one request instead of one per faulted window, and the call does not
# wait for it. A read that follows at once still faults on the pages not in yet (a Steam Deck's microSD), and pages the
# system drops later from a block held here come back on faults; the worker's other threads wait for those.
_WILLNEED = getattr(mmap, "MADV_WILLNEED", None)
CONTENT_RANGE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)")
# Errors after which the next mirror is asked (the same bytes from another host); NotFound is not
# one of them: a release file that is missing on one mirror is missing.
_FAILOVER = (netfetch.HostUnavailable, netfetch.RateLimited, netfetch.FetchFailed)


class RangeError(IOError):
    """A remote range could not be read (no mirror could deliver, or a bad answer)."""


class Changed(RangeError):
    """A file pinned to an ETag (RemoteFile if_match) changed on the server: the cached blocks are of the old version
    (osmtags.py: a file rewritten in place)."""


class Missing(RangeError):
    """The file does not exist (404 / 410; remembered by a marker <cache_dir>/404 for the host's
    miss_ttl, as dem.py and imagery.py remember missing tiles)."""


# --- a file rewritten in place, pinned by its ETag ----------------------------------------------
def pinned_version(fetcher, url, folder, kind, ttl_s, retry_s, what):
    """(etag, size, fresh_for s) of the version of url in use: the one pinned in <folder>/pinned while younger than
    ttl_s, else the server's (a 16-byte range read), pinned. (osmtags.OsmTags, picnicsource.Source: Layercake files.)

    A pin past ttl_s stays in use when that ask fails (offline, a host down, an HTTP error, no ETag): stale-if-error,
    the failure faults no build (netfetch.stale_ok), the blocks kept under its ETag are still read, and the server is
    asked again after retry_s, doubling per failure in a row up to ttl_s (the count kept in <folder>/unreachable, for
    every process). Without a pin a failure raises, and the next retry_s raise RangeError at once, as before."""
    pin = os.path.join(folder, "pinned")
    down = os.path.join(folder, "unreachable")
    now = time.time()
    etag = size = None
    try:
        with open(pin) as f:
            etag, size, when = f.read().split("\n")[:3]
            size, when = int(size), float(when)
        if not etag:
            raise ValueError("no ETag")
    except (OSError, ValueError):
        etag = None
    if etag is not None and now - when <= ttl_s:
        return etag, size, ttl_s - (now - when)
    try:
        with open(down) as f:
            fails = max(1, int(f.read().strip() or 1))
        wait = min(ttl_s, retry_s * 2 ** min(fails - 1, 30)) if etag is not None else retry_s
        left = wait - (now - os.path.getmtime(down))
    except (OSError, ValueError):
        fails, left = 0, 0.0
    if left > 0:
        if etag is None:
            raise RangeError(f"{url}: unreachable at the last try")
        return etag, size, left
    try:
        with netfetch.stale_ok(etag is not None):
            r = fetcher.get(url, kind=kind, headers={"Range": "bytes=0-15"})
        got = r.headers.get("etag", "").strip()
        m = CONTENT_RANGE.match(r.headers.get("content-range", ""))
        if not got or not m or m.group(3) == "*":
            raise RangeError(f"{url}: no ETag or size")
    except Exception as e:
        os.makedirs(folder, exist_ok=True)
        _write_small(down, f"{fails + 1}\n")
        if etag is None:
            raise
        wait = min(ttl_s, retry_s * 2 ** min(fails, 30))
        log.log(logging.INFO if fails == 0 else logging.DEBUG,
                "%s: version check failed (%s: %s); the pinned %s stays in use, asked again in %.0f s",
                what, type(e).__name__, e, etag, wait)
        return etag, size, wait
    os.makedirs(folder, exist_ok=True)
    _write_small(pin, f"{got}\n{int(m.group(3))}\n{time.time()}\n")
    try:
        os.remove(down)
    except OSError:
        pass
    return got, int(m.group(3)), ttl_s


def _write_small(path, text):
    """text to path whole (a writer-unique temporary name, renamed over it)."""
    tmp = f"{path}.{os.getpid()}-{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


# --- the process-wide in-memory block LRU -------------------------------------------------------
_mem = OrderedDict()            # (cache_dir, block index) -> bytes, or its file's mmap (MAP_MIN)
_mem_lock = threading.Lock()
_mem_used = 0
_mem_at = {}                    # the mapped ones' last use (time.monotonic)
_sweeper = None                 # drop_idle's thread; made by map_blocks, so None: this process keeps copies


def _mem_get(k):
    with _mem_lock:
        b = _mem.get(k)
        if b is not None:
            _mem.move_to_end(k)
            if k in _mem_at:
                _mem_at[k] = time.monotonic()
        return b


def _mem_put(k, b):
    global _mem_used
    with _mem_lock:
        old = _mem.pop(k, None)
        if old is not None:
            _mem_used -= len(old)
        _mem[k] = b
        _mem_used += len(b)
        _mem_at.pop(k, None)
        if isinstance(b, mmap.mmap):
            _mem_at[k] = time.monotonic()
        while _mem_used > MEM_BYTES and _mem:
            k, b = _mem.popitem(last=False)
            _mem_at.pop(k, None)
            _mem_used -= len(b)


def map_blocks():
    """From now on this process keeps its blocks as their files' mappings (MAP_MIN): a pool's worker (blockworker.init),
    not a process with an event loop."""
    global _sweeper
    if MAP_MIN is None or _sweeper is not None:
        return
    _sweeper = threading.Thread(target=_sweep, name="mapped blocks", daemon=True)
    _sweeper.start()


def _sweep():
    while True:
        time.sleep(MAP_SWEEP_S)
        drop_idle()


def drop_idle():
    """Let go the mapped blocks not used for MAP_KEEP_S -> how many. (A read under way keeps its own hold on them.)"""
    global _mem_used
    with _mem_lock:
        old = time.monotonic() - MAP_KEEP_S
        gone = [k for k, at in _mem_at.items() if at <= old]
        for k in gone:
            del _mem_at[k]
            _mem_used -= len(_mem.pop(k))
    return len(gone)


def mem_bytes():
    """Bytes of blocks held in memory (at most MEM_BYTES), the mapped ones (mem_mapped) among them."""
    with _mem_lock:
        return _mem_used


def mem_mapped():
    """(blocks, bytes) of them held as their files' mappings: the system's file cache, not this process's own."""
    with _mem_lock:
        m = [len(b) for b in _mem.values() if isinstance(b, mmap.mmap)]
    return len(m), sum(m)


def _map_file(path, want):
    """The block file at path memory-mapped read-only when it is want bytes long and worth a mapping (MAP_MIN), else
    None (the caller reads it)."""
    if _sweeper is None or MAP_MIN is None or want < MAP_MIN:
        return None
    try:
        with open(path, "rb") as f:
            if os.fstat(f.fileno()).st_size != want:
                return None
            m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    except (OSError, ValueError):       # (no such file, or a file system that cannot map: read as before)
        return None
    if _WILLNEED is not None:
        try:
            m.madvise(_WILLNEED)
        except (OSError, ValueError):   # (advice only: the block is read on its faults)
            pass
    return m


def clear_memory():
    global _mem_used
    with _mem_lock:
        _mem.clear()
        _mem_at.clear()
        _mem_used = 0


class RemoteFile:
    """See the module docstring. size: the file's length in bytes (from an index, e.g. the STAC
    item's file:size), or None to learn it from the first answer's Content-Range (then kept in
    <cache_dir>/size, so a later session can check the length of every cached block too). cache_dir
    is the file's own directory (it also keys its blocks in the shared memory LRU). if_match: the ETag of the
    version the blocks must come from (a file that is rewritten in place: put the ETag into cache_dir too); a request
    the server answers for another version raises Changed."""

    def __init__(self, urls, size, cache_dir, fetcher, if_match=None, block=None):
        self.if_match = if_match
        self.block = block or BLOCK         # bytes per cached block (smaller for many small reads of many files)
        self.urls = (urls,) if isinstance(urls, str) else tuple(urls)
        self.cache_dir = cache_dir
        self.fetcher = fetcher
        self._key = os.path.abspath(cache_dir)
        self.size = self._saved_size() if size is None else int(size)
        self._inflight = {}                 # block index -> threading.Event
        self._lock = threading.Lock()
        self.stats = {"requests": 0, "net_bytes": 0, "disk_blocks": 0, "mem_blocks": 0}

    # --- blocks ----------------------------------------------------------------------------------
    def _path(self, i):
        return os.path.join(self.cache_dir, f"{i}.blk")

    def _lock_path(self, i):
        return os.path.join(self.cache_dir, f"{i}.blk.lock")

    def _saved_size(self):
        try:
            with open(os.path.join(self.cache_dir, "size"), "rb") as f:
                n = int(f.read().strip())
            return n if n > 0 else None
        except (OSError, ValueError):
            return None

    def _learn_size(self, total):
        self.size = total
        self._write(os.path.join(self.cache_dir, "size"), str(total).encode())

    def _write(self, path, b):
        os.makedirs(self.cache_dir, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "wb") as f:
            f.write(b)
        staging.replace_cached(tmp, path)

    def _block_from_cache(self, i):
        b = _mem_get((self._key, i))
        if b is not None:
            with self._lock:
                self.stats["mem_blocks"] += 1
            return b
        # a damaged block (a crash after os.replace but before the data reached the disk leaves it
        # short or empty): refetched. Without the file's size only a full block can be checked.
        want = self._block_len(i) if self.size is not None else self.block
        b = _map_file(self._path(i), want)
        if b is None:
            try:
                with open(self._path(i), "rb") as f:
                    b = f.read()
            except OSError:
                return None
            if len(b) != want:
                return None
        # (or at its full length with only zeros in it, NTFS after a power cut. A block that is all zeros at its source
        # is fetched again whenever it is not in memory: the files read here are compressed, so there is hardly one)
        if b and not any(b[:64]) and b[:].count(0) == len(b):       # (b[:]: a mapping has no count)
            return None
        with self._lock:
            self.stats["disk_blocks"] += 1
        self._remember(i, b)
        return b

    def _remember(self, i, b):
        _mem_put((self._key, i), b)

    def forget(self):
        """The cached blocks and size deleted (a damaged file: a new RemoteFile fetches it again; this one is done with)."""
        global _mem_used
        with _mem_lock:
            for k in [k for k in _mem if k[0] == self._key]:
                _mem_used -= len(_mem.pop(k))
                _mem_at.pop(k, None)
        try:
            names = os.listdir(self.cache_dir)
        except OSError:
            return
        for n in names:
            if n == "size" or n.endswith(".blk"):
                try:
                    os.remove(os.path.join(self.cache_dir, n))
                except OSError:         # (Windows, still mapped by another process: tried again by the next one)
                    pass

    def _block_len(self, i):
        return max(0, min(self.block, self.size - i * self.block))

    def _store(self, i, b):
        self._write(self._path(i), b)
        # (kept as the file's mapping, not the downloaded bytes: on a first visit every block comes this way)
        m = _map_file(self._path(i), len(b))
        self._remember(i, b if m is None else m)

    def _fetch_runs(self, runs, kind):
        """{i: bytes} of the runs [(i0, i1)]: one alone here, several at once (PAR_BLOCKS). A failed one's error is
        raised here once all are back, and counted a fault of this thread too (revisit: what was built from a
        read that failed is not kept)."""
        if len(runs) <= 1:
            out = {}
            for i0, i1 in runs:
                out.update(self._fetch_run(i0, i1, kind))
            return out
        quiet = getattr(netfetch._quiet, "on", False)
        futs = [_run_pool().submit(quiet_call, quiet, self._fetch_run, i0, i1, kind) for i0, i1 in runs]
        out, err = {}, None
        for f in futs:
            try:
                out.update(f.result())
            except Exception as e:
                err = err or e
        if err is not None:
            if not quiet and isinstance(err, netfetch.FetchError) and \
                    not isinstance(err, (netfetch.NotFound, netfetch.Deferred)):
                import revisit
                revisit.fault()
            raise err
        return out

    def _fetch_run(self, i0, i1, kind):
        """Blocks i0..i1-1 in one Range request (mirrors in turn); stores and returns them."""
        start = i0 * self.block
        end = i1 * self.block if self.size is None else min(self.size, i1 * self.block)
        marker = os.path.join(self.cache_dir, "404")
        if self.fetcher.miss_alive(marker, self.urls[0]):
            raise Missing(f"{self.urls[0]}: not found (remembered)")
        err = None
        # the mirrors take turns by block (Overture's AWS and Azure copies: twice the connections the hosts allow one
        # client), each one's failure asking the next
        k = (i0 // MAX_RUN + i0) % len(self.urls)
        for url in self.urls[k:] + self.urls[:k]:
            hd = {"Range": f"bytes={start}-{end - 1}"}
            if self.if_match:
                hd["If-Match"] = self.if_match
            try:
                r = self.fetcher.get(url, kind=kind, headers=hd)
            except netfetch.FetchFailed as e:
                if self.if_match and getattr(e, "status", None) == 412:
                    raise Changed(f"{url}: no longer {self.if_match}") from e
                err = e
                continue
            except netfetch.NotFound as e:
                os.makedirs(self.cache_dir, exist_ok=True)
                open(marker, "wb").close()
                raise Missing(f"{url}: not found") from e
            except _FAILOVER as e:
                err = e
                continue
            body = r.body
            learned_size = None
            if self.if_match and r.headers.get("etag", self.if_match).strip() != self.if_match:
                raise Changed(f"{url}: {r.headers.get('etag')} is not {self.if_match}")
            if r.status == 206:
                m = CONTENT_RANGE.fullmatch(r.headers.get("content-range", "").strip())
                if not m or int(m.group(1)) != start or int(m.group(2)) < start:
                    raise RangeError(f"{url}: bad Content-Range {r.headers.get('content-range')!r}")
                if m.group(3) != "*":
                    total = int(m.group(3))
                    if int(m.group(2)) >= total:
                        raise RangeError(f"{url}: Content-Range extends beyond file size {total}")
                    if self.size is None:
                        learned_size = total
                        end = min(end, total)
                    elif total != self.size:
                        raise RangeError(f"{url}: size {total} differs from the index's {self.size}")
                if int(m.group(2)) != end - 1:
                    raise RangeError(f"{url}: Content-Range does not cover {start}-{end - 1}")
            elif not (r.status == 200 and start == 0 and self.size is not None and len(body) == self.size):
                raise RangeError(f"{url}: HTTP {r.status} without the range")
            else:
                body = body[:end]
            if len(body) != end - start:
                raise RangeError(f"{url}: {len(body)} bytes for range {start}-{end - 1}")
            if learned_size is not None:
                self._learn_size(learned_size)    # persist only after the entire answer is validated
            with self._lock:
                self.stats["requests"] += 1
                self.stats["net_bytes"] += len(body)
            out = {}
            for i in range(i0, i1):
                b = body[(i - i0) * self.block:(i - i0 + 1) * self.block]
                if not b:
                    break
                self._store(i, b)
                out[i] = b
            return out
        if isinstance(err, netfetch.FetchError):
            raise err
        raise RangeError(f"no mirror of {self.urls[0]} could deliver")

    def blocks(self, i0, i1, kind="demand"):
        """{i: bytes} for blocks i0..i1-1 (beyond the end of the file: absent)."""
        if self.size is not None:
            i1 = min(i1, -(-self.size // self.block))
        out, missing = {}, []
        for i in range(i0, i1):
            b = self._block_from_cache(i)
            if b is not None:
                out[i] = b
            else:
                missing.append(i)
        if not missing or kind == "cached_only":
            return out
        mine, theirs = [], []
        with self._lock:
            for i in missing:
                ev = self._inflight.get(i)
                if ev is None:
                    self._inflight[i] = threading.Event()
                    mine.append(i)
                else:
                    theirs.append((i, ev))
        try:
            # a thread that fetched one of them between our cache look and the lock has stored it and
            # left _inflight (it stores before it lets go): look again, never fetch a block twice
            need = []
            for i in mine:
                b = self._block_from_cache(i)
                if b is not None:
                    out[i] = b
                else:
                    need.append(i)
            # the blocks another of the server's processes is fetching are waited for (xproc): every process starts
            # on a new place at once and reads the same footers and row groups
            held = [i for i in need if xproc.take(self._lock_path(i), kind)]
            later = sorted(set(need) - set(held))
            try:
                # A different process may have stored the block after our cache look and released its
                # lock just before take(). Check while holding the lock, as xproc.once() does.
                pending = []
                for i in held:
                    b = self._block_from_cache(i)
                    if b is not None:
                        out[i] = b
                    else:
                        pending.append(i)
                runs, run = [], []
                # (split only with the file's size known: a first read learns it, its runs must not pass the end)
                cap = MAX_RUN if (self.size is None or len(pending) <= PAR_BLOCKS) else PAR_BLOCKS
                for i in pending + [None]:
                    if run and (i is None or i != run[-1] + 1 or len(run) >= cap):
                        runs.append((run[0], run[-1] + 1))
                        run = []
                    if i is not None:
                        run.append(i)
                out.update(self._fetch_runs(runs, kind))
            finally:
                for i in held:
                    xproc.release(self._lock_path(i))
            for i in later:
                b, lk = xproc.once(self._lock_path(i), lambda i=i: self._block_from_cache(i), BLOCK_WAIT_S, kind)
                if b is None:
                    try:
                        b = self._fetch_run(i, i + 1, kind).get(i)
                    finally:
                        if lk:
                            xproc.release(self._lock_path(i))
                if b is not None:
                    out[i] = b
        finally:
            with self._lock:
                for i in mine:
                    self._inflight.pop(i).set()
        for i, ev in theirs:
            ev.wait()
            b = self._block_from_cache(i)
            if b is None:                   # the other thread failed: ask ourselves
                b = self._fetch_run(i, i + 1, kind).get(i)
            if b is not None:
                out[i] = b
        return out

    def read(self, start, end, kind="demand"):
        """Bytes [start, end) of the file (cut at its end)."""
        if self.size is not None:
            end = min(end, self.size)
        if end <= start:
            return b""
        i0, i1 = start // self.block, (end - 1) // self.block + 1
        got = self.blocks(i0, i1, kind)
        # An unknown size can become known during blocks(); a genuine EOF is a valid short read.
        if self.size is not None:
            end = min(end, self.size)
            if end <= start:
                return b""
            i1 = (end - 1) // self.block + 1
        missing = [i for i in range(i0, i1) if i not in got]
        if missing:
            raise RangeError(f"missing blocks {missing} for range {start}-{end - 1}")
        # (each block's part of the range, copied once, from views: a mapped block gives only the pages read, and a
        # block shorter than it should be leaves the range short, below)
        out = b"".join([memoryview(got[i])[max(start - i * self.block, 0):end - i * self.block]
                        for i in range(i0, i1)])
        # (a block left out mid-range would shift every byte after it: a corrupt page for DuckDB, not an error)
        if len(out) != end - start:
            raise RangeError(f"short read for range {start}-{end - 1}: {len(out)} bytes")
        return out


# --- fsspec filesystem for DuckDB ----------------------------------------------------------------
PROTOCOLS = {"demand": "nfdemand", "prefetch": "nfprefetch", "background": "nfbackground",
             "predownload": "nfpredownload"}

try:
    import fsspec
    from fsspec.spec import AbstractBufferedFile
except ImportError:                         # mapdata reports it when Overture is asked for
    fsspec = None


if fsspec is not None:
    class _RangeBufferedFile(AbstractBufferedFile):
        def __init__(self, fs, path, remote, kind):
            self.remote, self.kind = remote, kind
            super().__init__(fs, path, mode="rb", block_size=BLOCK, cache_type="none", size=remote.size)

        def _fetch_range(self, start, end):
            return self.remote.read(start, end, self.kind)

    class NetfetchFS(fsspec.AbstractFileSystem):
        """Read-only fsspec filesystem: `<protocol>://<name>` -> resolve(name) -> RemoteFile, read
        with the protocol's request kind. One instance per kind (see PROTOCOLS)."""
        cachable = False

        def __init__(self, resolve, kind="demand", **kw):
            self.protocol = PROTOCOLS[kind]
            super().__init__(skip_instance_cache=True, **kw)
            self.resolve, self.kind = resolve, kind

        def _strip(self, path):
            path = str(path)
            p = self.protocol + "://"
            return path[len(p):] if path.startswith(p) else path

        def _remote(self, path):
            r = self.resolve(self._strip(path))
            if r is None:
                raise FileNotFoundError(path)
            if r.size is None:              # learn the size from the first block's Content-Range
                r.blocks(0, 1, self.kind)
            return r

        def info(self, path, **kw):
            r = self._remote(path)
            return {"name": self._strip(path), "size": r.size, "type": "file"}

        def modified(self, path):
            """DuckDB asks for it (its cache key); release files never change, so a fixed time."""
            return datetime.datetime(2000, 1, 1, tzinfo=datetime.timezone.utc)

        def ls(self, path, detail=True, **kw):
            i = self.info(path)
            return [i] if detail else [i["name"]]

        def glob(self, path, **kw):
            return [self._strip(path)]

        def exists(self, path, **kw):
            try:
                self._remote(path)
                return True
            except FileNotFoundError:
                return False

        def _open(self, path, mode="rb", **kw):
            if mode != "rb":
                raise PermissionError("read-only")
            return _RangeBufferedFile(self, self._strip(path), self._remote(path), self.kind)
else:
    NetfetchFS = None


class MemoryRange:
    """A RemoteFile stand-in over bytes in memory (tests and local fixture files)."""

    def __init__(self, data):
        self.data = bytes(data)
        self.size = len(self.data)
        self.reads = []

    def read(self, start, end, kind="demand"):
        self.reads.append((start, end, kind))
        return self.data[start:min(end, self.size)]

    def blocks(self, i0, i1, kind="demand"):
        return {}
