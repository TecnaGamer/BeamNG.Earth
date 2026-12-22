"""Bounded reuse of source layouts across tiles; no elevation or tile results cached."""
from collections import OrderedDict
from functools import cache
import threading


@cache
def _ef():
    import fast
    fast.require(703, "road layout cache")
    if getattr(fast._ef, 'ROAD_LAYOUT_ABI', None) != 1:
        raise fast.NativeMissing(f"road layout cache needs ROAD_LAYOUT_ABI 1. {fast.REBUILD}")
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
        return _ef().road_layout_get(self, frame, cells, variant, build, size_of)


layouts = LayoutCache()
