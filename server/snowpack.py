"""The session's immutable S1 pack. Rust validates the HTTPS index and checks
the manifest and shard digests before decoding their contents.
"""
from collections import OrderedDict
from functools import cache
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit

import fast
import netfetch
import pagesdata

log = logging.getLogger("earthd.snowpack")

VERSION = "v1"
NATIVE = 681     # earthfast 681: SnowShard.point / road_levels (the dev 679 binary lacks them)
INDEX_MAX = 64 << 10
HOLD_HOURS = 24
GET_S = 5.0
RETRY_S = 30.0
DECODED_MAX = 48
DECODED_BYTES_MAX = 128 << 20
SHARD_BYTES_PER_S = 100_000
STEP_BACK_S = 300.0         # a clock set back by no more than this stands still until it has caught up


class NativePanic(RuntimeError):
    pass


class ShardIntegrityError(ValueError):
    pass


class ShardSchemaError(ValueError):
    pass


@cache
def _session():
    fast.require(728, "snow pack session policy")
    fast.require_abi("SNOW_SESSION_ABI", 1, "snow pack session policy")
    return fast._ef.SnowSession


class SteadyClock:
    """The clock everything of a pack goes by (Pack.clock: its hour, the snow at the player, the road state). One set
    back a little (a time sync) stands still until the time is past again, STEP_BACK_S at most: an hour begun does not
    end. One set back further was wrong before: it is followed at once, as is any step forward."""

    def __init__(self, clock):
        self.clock, self.last, self.lock = clock, -float("inf"), threading.Lock()

    def __call__(self):
        with self.lock:
            self.last = _session().tick(self.last, self.clock(), STEP_BACK_S)
            return self.last


def native_call(fn, *args):
    try:
        return fn(*args)
    except BaseException as e:
        # PyO3 panics bypass Exception. Let cancellation, interrupts and exits propagate.
        if any(cls.__name__ == "PanicException" and cls.__module__ == "pyo3_runtime" for cls in type(e).__mro__):
            raise NativePanic(str(e)) from e
        raise


def _read(path, limit):
    with path.open("rb") as fh:
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise ValueError("file over its size cap")
    return data


def _pin_text(entry):
    build, _, hours, size, digest = entry
    return json.dumps({"format": "bsnp", "version": 1, "builds": [{
        "build": build, "h0": build[:10], "hours": hours, "manifest_size": size, "manifest_sha256": digest,
    }]})


def open_pack(net, cache_dir, *, clock=time.time):
    """Select a configured pack before workers start. A local directory contains index.json."""
    import cdn

    override = os.environ.get("BNGE_SNOWPACK", "").strip()
    local = None
    if override.lower() == "off":
        return None
    try:
        if override and not re.fullmatch(r"v[0-9]+", override):
            local = Path(override).expanduser()
            if override.lower() in ("on", "1", "true") or not (local / "index.json").is_file():
                raise ValueError(f"BNGE_SNOWPACK={override!r} needs a version or a directory containing index.json")
            local = local.resolve()
            version = VERSION
        else:
            version = override or cdn.snowpack_version(net, cache_dir)
        if version is None:
            return None
        if version != VERSION:
            raise ValueError("unsupported configured version")
        fast.require(NATIVE, "the snow pack")
        shard_type = getattr(fast._ef, "SnowShard", None)
        if getattr(fast._ef, "SNOWPACK_FORMAT", None) != 1 or not all(
                hasattr(shard_type, name) for name in ("point", "road_levels")):
            raise ValueError("missing v1 replay bindings")
        pack = Pack(net, cache_dir, local, cdn.CDN_BASE, clock)
        return pack if pack.pin(cache_dir) else None
    except (OSError, ValueError, RuntimeError) as e:
        log.warning("snow pack: %s", e)
        return None


class Pack:
    def __init__(self, net, cache_dir, local, base, clock):
        self.net, self.local, self.clock = net, local, SteadyClock(clock)
        self.base = base.rstrip("/") + "/snowpack/" + VERSION
        if local is None and urlsplit(self.base).scheme != "https":
            raise ValueError("the index host must use HTTPS")
        self.ef = fast._ef
        self.namespace, folder = _session().namespace(str(local if local is not None else self.base).encode())
        # (short names: a player's folder may be deep, and Windows takes no path of 260 characters. The digests' first
        # digits only tell files apart; what is read is checked against the whole ones)
        self.cache = Path(cache_dir) / "snowpack" / VERSION / folder
        self.lock = threading.Lock()
        self.decoded = OrderedDict()
        self.decoded_bytes = 0
        self.home = None
        self.failed = {}
        self.inflight = {}
        self.warned = set()

    def _warn(self, file, error):
        with self.lock:
            if file in self.warned:
                return
            self.warned.add(file)
        log.warning("snow pack %s: %s", file, error)

    def _get(self, rel, limit, kind, *, timeout=GET_S):
        if self.local is not None:
            return _read(self.local / rel, limit)
        with netfetch.stale_ok(), netfetch.request_window(time.monotonic() + timeout, threading.Event()):
            return self.net.get(f"{self.base}/{rel}", kind=kind, lane="snowpack", max_bytes=limit).body

    def _save(self, path, data):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            pagesdata.write_atomic(path, data)
        except OSError as e:
            self._warn("cache", e)

    def _path(self, build, name, digest, suffix):
        """A build's file in the cache."""
        return self.cache / build / _session().filename(name, digest, suffix)

    def _index(self, cached=False):
        try:
            data = _read(self.cache / "index.json", INDEX_MAX) if cached else self._get("index.json", INDEX_MAX, "demand")
            return data, native_call(self.ef.snowpack_index, data)
        except (FileNotFoundError, netfetch.Offline):
            pass
        except (OSError, ValueError, NativePanic, netfetch.RequestCancelled) as e:
            self._warn("index.json", e)
        return None, ()

    def _manifest(self, entry, cache_only=False):
        build, _, _, size, digest = entry
        rel = f"{build}/manifest.json"
        path = self._path(build, "manifest", digest, "json")
        if self.local is None:
            try:
                data = _read(path, size)
                return native_call(self.ef.snowpack_manifest, data, entry)
            except FileNotFoundError:
                pass
            except (OSError, ValueError, NativePanic) as e:
                self._warn(rel, e)
        if cache_only:
            return None
        try:
            data = self._get(rel, size, "demand")
            manifest = native_call(self.ef.snowpack_manifest, data, entry)
            if self.local is None:
                self._save(path, data)
            return manifest
        except (OSError, ValueError, NativePanic, netfetch.RequestCancelled) as e:
            self._warn(rel, e)
            return None

    def pin(self, cache_dir):
        verified = {}
        offline = self.local is None and getattr(self.net, "offline_flag", False)

        def decide():
            now = int(self.clock() // 3600)
            data, entries = (None, ()) if offline else self._index()
            if self.local is None:
                if data is None:
                    _, entries = self._index(cached=True)
                else:
                    self._save(self.cache / "index.json", data)
            for position in _session().candidates(entries, now, HOLD_HOURS):
                candidate = entries[position]
                manifest = self._manifest(candidate, cache_only=offline)
                if manifest is not None:
                    verified[candidate] = manifest
                    return _pin_text(candidate)
            return None

        body, _ = pagesdata.session_take(cache_dir, f"snowpack|{self.namespace}", decide, who="snowpack")
        if body is None:
            return False
        (entry,) = native_call(self.ef.snowpack_index, body.encode("utf-8"))
        manifest = verified.get(entry)
        if manifest is None:
            manifest = self._manifest(entry, cache_only=offline)
        if manifest is None:
            return False
        self.build, self.h0, self.hours, _, digest = entry
        self.identity = (self.namespace, self.build, digest)
        self.refs = {ref[:2]: ref for ref in manifest[4]}
        return True

    def hour(self, now=None):
        return _session().hour(self.clock() if now is None else now, self.h0, self.hours, HOLD_HOURS)

    def shard_of(self, ci, cj):
        return self.ef.snowpack_shard_of(ci, cj)

    def retryable(self, key):
        with self.lock:
            return self.failed.get(key, 0) != float("inf")

    def fail_shard(self, key, error):
        """Discard a bad shard and suppress further loads for this pack."""
        with self.lock:
            cached = self.decoded.pop(key, None)
            if cached is not None:
                self.decoded_bytes -= cached[1]
            self.failed[key] = float("inf")
        self._warn(key, error)

    def pin_home(self, key):
        with self.lock:
            self.home = key

    def _remember(self, key, shard):
        size = getattr(shard, "decoded_bytes", None)
        if size is None:
            # Earlier 679 builds lack the allocation count. Charge a conservative per-cell maximum.
            size = 1024 + len(shard.cells()) * (4096 + 40 * (576 + 42 * 6))
        if size > DECODED_BYTES_MAX:
            return
        self.decoded[key] = shard, size
        self.decoded_bytes += size
        while len(self.decoded) > DECODED_MAX or self.decoded_bytes > DECODED_BYTES_MAX:
            evict = next((k for k in self.decoded if k != self.home), None)
            if evict is None:
                break
            _, size = self.decoded.pop(evict)
            self.decoded_bytes -= size

    def shard(self, key, kind="demand"):
        ref = self.refs.get(key)
        if ref is None:
            return None
        while True:
            with self.lock:
                if key in self.decoded:
                    self.decoded.move_to_end(key)
                    return self.decoded[key][0]
                if self.failed.get(key, 0) > time.monotonic():
                    return None
                event = self.inflight.get(key)
                if event is None:
                    self.inflight[key] = threading.Event()
                    break
            event.wait()
        shard = None
        try:
            shard = self._load_shard(ref, kind)
        except (ShardSchemaError, NativePanic) as e:
            self.fail_shard(key, e)
        except (OSError, ValueError, netfetch.RequestCancelled) as e:
            self._warn(key, e)
        finally:
            with self.lock:
                try:
                    if self.failed.get(key) == float("inf"):
                        shard = None
                    elif shard is None:
                        self.failed[key] = time.monotonic() + RETRY_S
                    else:
                        self.failed.pop(key, None)
                        self._remember(key, shard)
                finally:
                    self.inflight.pop(key).set()
        return shard

    def _load_shard(self, ref, kind):
        x, y, size, digest = ref
        rel = f"{self.build}/{x}/{y}.bsp"
        path = self._path(self.build, f"{x}-{y}", digest, "bsp")

        def decode(data):
            if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                raise ShardIntegrityError("shard SHA-256 or size not the manifest's")
            try:
                return native_call(self.ef.snowpack_shard, data, *ref, self.h0, self.hours)
            except ValueError as e:
                raise ShardSchemaError(str(e)) from e

        if self.local is None:
            try:
                return decode(_read(path, size))
            except FileNotFoundError:
                pass
            except ShardSchemaError:
                raise
            except (ValueError, OSError):
                if getattr(self.net, "offline_flag", False):
                    raise
            if getattr(self.net, "offline_flag", False):
                return None
        for attempt in range(2):
            try:
                data = self._get(rel, size, kind, timeout=GET_S + size / SHARD_BYTES_PER_S)
                shard = decode(data)
            except ShardIntegrityError:
                if attempt == 0:
                    continue
                raise
            if self.local is None:
                self._save(path, data)
            return shard
