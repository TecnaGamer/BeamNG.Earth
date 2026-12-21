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
    same block fetch it once. One in-memory LRU for all RemoteFiles of the process (MEM_BYTES)
    serves re-reads of hot blocks (a parquet footer is read once per query); everything else
    comes from the disk (and the OS page cache): a long drive passes dozens of source files.
  * NetfetchFS: an fsspec filesystem over RemoteFiles for DuckDB (duckdb.register_filesystem). The
    request kind is the protocol (nfdemand://, nfprefetch://, nfbackground://, nfpredownload://),
    because DuckDB reads from its own threads; paths are resolved to RemoteFiles by a callable.

Content-addressing: a block's bytes are a pure function of (file, block index) for the immutable
release files this is used with (an Overture release, WorldCover v200, CHMv2), so the cache never
needs revalidating; the caller puts the release id into cache_dir.
"""
import datetime
import functools
import logging
import os
import re
import sys
import threading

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


@functools.cache
def _kernel():
    import fast
    fast.require(703, "remote range reader")
    if getattr(fast._ef, "RANGE_READER_ABI", None) != 1:
        raise fast.NativeMissing(f"remote range reader needs RANGE_READER_ABI 1: {fast.REBUILD}")
    return fast._ef


def _run_pool():
    global _pool
    with _pool_lock:
        if _pool is None:
            from concurrent.futures import ThreadPoolExecutor
            _pool = ThreadPoolExecutor(RUN_THREADS, thread_name_prefix="range-run")
        return _pool


def _quiet_call(quiet, fn, *a):
    """fn(*a) on a pool thread with the caller's netfetch "quiet" state (a predownload's errors are no build's)."""
    prev = getattr(netfetch._quiet, "on", False)
    netfetch._quiet.on = quiet
    try:
        return fn(*a)
    finally:
        netfetch._quiet.on = prev
BLOCK_WAIT_S = 60.0         # a block another process is fetching is waited for this long (xproc.once)
MEM_BYTES = 64 * 1024 * 1024    # in-memory block LRU shared by every RemoteFile of the process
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
    import time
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
        wait = _kernel().range_retry_delay(ttl_s, retry_s, min(fails - 1, 30)) if etag is not None else retry_s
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
        wait = _kernel().range_retry_delay(ttl_s, retry_s, min(fails, 30))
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
_mem = None
_mem_lock = threading.Lock()


def _memory():
    global _mem
    if _mem is None:
        native = _kernel()
        with _mem_lock:
            if _mem is None:
                _mem = native.RangeMemory()
    return _mem


def mem_bytes():
    """Bytes of blocks held in memory (at most MEM_BYTES)."""
    return _mem.used if _mem is not None else 0


def clear_memory():
    if _mem is not None:
        _mem.clear()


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
        self._key = os.fsencode(os.path.abspath(cache_dir))
        self._memory = _memory()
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
        b = self._memory.get(self._key, i)
        if b is not None:
            with self._lock:
                self.stats["mem_blocks"] += 1
            return b
        try:
            with open(self._path(i), "rb") as f:
                b = f.read()
        except OSError:
            return None
        # a damaged block (a crash after os.replace but before the data reached the disk leaves it
        # short or empty): refetched. Without the file's size only a full block can be checked.
        if len(b) != (self._block_len(i) if self.size is not None else self.block):
            return None
        with self._lock:
            self.stats["disk_blocks"] += 1
        self._remember(i, b)
        return b

    def _remember(self, i, b):
        self._memory.put(self._key, i, b, MEM_BYTES)

    def _block_len(self, i):
        return max(0, min(self.block, self.size - i * self.block))

    def _store(self, i, b):
        self._write(self._path(i), b)
        self._remember(i, b)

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
        futs = [_run_pool().submit(_quiet_call, quiet, self._fetch_run, i0, i1, kind) for i0, i1 in runs]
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

    def _mark_missing(self, marker):
        os.makedirs(self.cache_dir, exist_ok=True)
        open(marker, "wb").close()

    def _fetch_run(self, i0, i1, kind):
        """Blocks i0..i1-1 in one Range request (mirrors in turn); stores and returns them."""
        native = _kernel()
        body, learned_size = native.range_request(sys.modules[__name__], self, i0, i1, kind,
                                                  os.path.join(self.cache_dir, "404"))
        if learned_size is not None:
            self._learn_size(learned_size)    # only after the entire answer is validated
        with self._lock:
            self.stats["requests"] += 1
            self.stats["net_bytes"] += len(body)
        return native.range_store(self, i0, i1, body)

    def blocks(self, i0, i1, kind="demand"):
        """{i: bytes} for blocks i0..i1-1 (beyond the end of the file: absent)."""
        native = _kernel()
        out, missing = native.range_cached(self, i0, i1, kind)
        if not missing:
            return out
        with self._lock:
            mine, theirs = native.range_claim(self._inflight, missing, threading.Event)
        try:
            held = []
            try:
                runs, later = native.range_runs(sys.modules[__name__], self, mine, out, kind, held)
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
        if theirs:
            native.range_wait(self, out, kind, theirs)
        return out

    def read(self, start, end, kind="demand"):
        """Bytes [start, end) of the file (cut at its end)."""
        return _kernel().range_read(sys.modules[__name__], self, start, end, kind)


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
