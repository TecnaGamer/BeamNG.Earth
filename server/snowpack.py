"""The session's immutable S1 pack. Rust validates the HTTPS index and checks
the manifest and shard digests before decoding their contents.
"""
from collections import OrderedDict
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
NATIVE = 679
INDEX_MAX = 64 << 10
HOLD_HOURS = 24
GET_S = 5.0
RETRY_S = 30.0
DECODED_MAX = 8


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
            local = Path(override).expanduser().resolve()
            version = VERSION
        else:
            version = override or cdn.snowpack_version(cache_dir)
        if version is None:
            return None
        if version != VERSION:
            raise ValueError("unsupported configured version")
        fast.require(NATIVE, "the snow pack")
        if getattr(fast._ef, "SNOWPACK_FORMAT", None) != 1 or not hasattr(getattr(fast._ef, "SnowShard", None),
                                                                         "road_levels"):
            raise ValueError("missing v1 replay bindings")
        pack = Pack(net, cache_dir, local, cdn.CDN_BASE, clock)
        return pack if pack.pin(cache_dir) else None
    except (OSError, ValueError, RuntimeError) as e:
        log.warning("snow pack: %s", e)
        return None


class Pack:
    def __init__(self, net, cache_dir, local, base, clock):
        self.net, self.local, self.clock = net, local, clock
        self.base = base.rstrip("/") + "/snowpack/" + VERSION
        if local is None and urlsplit(self.base).scheme != "https":
            raise ValueError("the index host must use HTTPS")
        self.ef = fast._ef
        self.namespace = hashlib.sha256(str(local if local is not None else self.base).encode()).hexdigest()
        self.cache = Path(cache_dir) / "snowpack" / VERSION / self.namespace
        self.lock = threading.Lock()
        self.decoded = OrderedDict()
        self.failed = {}
        self.inflight = {}
        self.warned = set()

    def _warn(self, file, error):
        with self.lock:
            if file in self.warned:
                return
            self.warned.add(file)
        log.warning("snow pack %s: %s", file, error)

    def _get(self, rel, limit, kind):
        if self.local is not None:
            return _read(self.local / rel, limit)
        with netfetch.stale_ok(), netfetch.request_window(time.monotonic() + GET_S, threading.Event()):
            return self.net.get(f"{self.base}/{rel}", kind=kind, lane="snowpack", max_bytes=limit).body

    def _save(self, path, data):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            pagesdata.write_atomic(path, data)
        except OSError as e:
            self._warn("cache", e)

    def _index(self, cached=False):
        try:
            data = _read(self.cache / "index.json", INDEX_MAX) if cached else self._get("index.json", INDEX_MAX, "demand")
            return data, self.ef.snowpack_index(data)
        except (FileNotFoundError, netfetch.Offline):
            pass
        except (OSError, ValueError, netfetch.RequestCancelled) as e:
            self._warn("index.json", e)
        return None, ()

    def _manifest(self, entry, cache_only=False):
        build, _, _, size, digest = entry
        rel = f"{build}/manifest.json"
        path = self.cache / build / f"{digest}.json"
        if self.local is None:
            try:
                data = _read(path, size)
                return self.ef.snowpack_manifest(data, entry)
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as e:
                self._warn(rel, e)
        if cache_only:
            return None
        try:
            data = self._get(rel, size, "demand")
            manifest = self.ef.snowpack_manifest(data, entry)
            if self.local is None:
                self._save(path, data)
            return manifest
        except (OSError, ValueError, netfetch.RequestCancelled) as e:
            self._warn(rel, e)
            return None

    def pin(self, cache_dir):
        verified = {}
        offline = self.local is None and getattr(self.net, "offline_flag", False)

        def decide():
            now = int(self.clock() // 3600)
            data, fresh = (None, ()) if offline else self._index()
            entry = next((e for e in reversed(fresh) if e[1] <= now < e[1] + e[2]), None)
            if entry is not None:
                manifest = self._manifest(entry)
                if manifest is not None:
                    verified[entry] = manifest
                    if self.local is None:
                        self._save(self.cache / "index.json", data)
                    return _pin_text(entry)
            # A local export is already on disk. For HTTPS, an older build must already be cached.
            _, cached = (None, fresh) if self.local is not None else self._index(cached=True)
            eligible = (e for e in cached if e != entry and e[1] <= now < e[1] + e[2] + HOLD_HOURS)
            for candidate in sorted(eligible, key=lambda e: (now < e[1] + e[2], e[1]), reverse=True):
                manifest = self._manifest(candidate, cache_only=self.local is None)
                if manifest is not None:
                    verified[candidate] = manifest
                    return _pin_text(candidate)
            return None

        body, _ = pagesdata.session_take(cache_dir, f"snowpack|{self.namespace}", decide, who="snowpack")
        if body is None:
            return False
        (entry,) = self.ef.snowpack_index(body.encode("utf-8"))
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
        dt = int((self.clock() if now is None else now) // 3600) - self.h0
        return min(dt, self.hours - 1) if 0 <= dt < self.hours + HOLD_HOURS else None

    def shard_of(self, ci, cj):
        return self.ef.snowpack_shard_of(ci, cj)

    def retryable(self, key):
        with self.lock:
            return self.failed.get(key, 0) != float("inf")

    def shard(self, key, kind="demand"):
        ref = self.refs.get(key)
        if ref is None:
            return None
        while True:
            with self.lock:
                if key in self.decoded:
                    self.decoded.move_to_end(key)
                    return self.decoded[key]
                if self.failed.get(key, 0) > time.monotonic():
                    return None
                event = self.inflight.get(key)
                if event is None:
                    self.inflight[key] = threading.Event()
                    break
            event.wait()
        shard = None
        retry = RETRY_S
        try:
            shard = self._load_shard(ref, kind)
            return shard
        except (ValueError, netfetch.TooLarge) as e:
            retry = float("inf")
            self._warn(key, e)
        except (OSError, netfetch.RequestCancelled) as e:
            self._warn(key, e)
        finally:
            with self.lock:
                if shard is None:
                    self.failed[key] = time.monotonic() + retry
                else:
                    self.failed.pop(key, None)
                    self.decoded[key] = shard
                    while len(self.decoded) > DECODED_MAX:
                        self.decoded.popitem(last=False)
                self.inflight.pop(key).set()
        return None

    def _load_shard(self, ref, kind):
        x, y, size, digest = ref
        rel = f"{self.build}/{x}/{y}.bsp"
        path = self.cache / self.build / str(x) / f"{y}-{digest}.bsp"
        if self.local is None:
            try:
                return self.ef.snowpack_shard(_read(path, size), *ref, self.h0, self.hours)
            except FileNotFoundError:
                pass
            except (ValueError, OSError) as e:
                self._warn((x, y), e)
            if getattr(self.net, "offline_flag", False):
                return None
        data = self._get(rel, size, kind)
        shard = self.ef.snowpack_shard(data, *ref, self.h0, self.hours)
        if self.local is None:
            self._save(path, data)
        return shard
