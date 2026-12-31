"""Bounded reuse of source layouts across tiles; no elevation or tile results cached."""
from collections import OrderedDict
from functools import cache
import threading
import weakref


@cache
def _ef():
    import fast
    fast.require(738, "road layout cache")
    fast.require_abi("ROAD_LAYOUT_ABI", 1, "road layout cache")
    return fast._ef


def _size(value, seen=None):
    return _ef().road_layout_size(value, seen)


class LayoutCache:
    """Inputs are immutable decoded cells, as in roads' existing source caches.

    Weak identity checks reject replaced/collected cells even if Python reuses an
    id. Settings and the map geometry epoch are part of the caller's variant.
    Compute outside the lock: recursive source layout calls and map fetches must
    never wait behind this cache. Racing misses may compute twice, safely.
    Returned layouts are read-only to callers; copy before changing heights.
    """
    def __init__(self, max_entries=16, max_bytes=64*1024*1024):
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self.entries = OrderedDict()
        self.bytes = 0
        self.lock = threading.Lock()

    def get(self, frame, cells, variant, build, size_of=_size):
        # (no native call round build(): it may wait for the land cover, .agents/skills/port-module/SKILL.md, step 4)
        sources = tuple(f for f in cells if f is not None)
        key = (frame.lat0, frame.lon0, frame.h0, tuple((id(f), getattr(f, "_road_revision", 0)) for f in sources), variant)
        with self.lock:
            got = self.entries.get(key)
            if got is not None and all(ref() is f for ref, f in zip(got[0], sources)):
                self.entries.move_to_end(key)
                return got[1]
        value = build()  # exceptions are not cached; a failed fetch can retry
        size = size_of(value)
        with self.lock:
            old = self.entries.pop(key, None)
            if old is not None:
                self.bytes -= old[2]
            if size <= self.max_bytes and self.max_entries > 0:
                self.entries[key] = (tuple(weakref.ref(f) for f in sources), value, size)
                self.bytes += size
            while self.entries and (len(self.entries) > self.max_entries or self.bytes > self.max_bytes):
                _, old = self.entries.popitem(last=False)
                self.bytes -= old[2]
        return value


layouts = LayoutCache()
