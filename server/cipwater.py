"""Read-only regional sea cells. Keys mirror the full provenance in SeaCarver._path."""
from functools import lru_cache
import os
import struct

import bakepack

FILE = "cip-water.cipw"
META = {"cip_water": 1}
MAX_INDEX = 8 << 20
MAX_RECORD = 16 << 20
ERRORS = (OSError, TypeError, RuntimeError, ValueError, OverflowError, IndexError, KeyError,
          RecursionError, struct.error)


def identity(path):
    return "/".join(os.path.normpath(path).split(os.sep)[-5:])


@lru_cache(maxsize=4)
def _index(path, inode, size, mtime):
    pack = bakepack.Pack(path, max_index=MAX_INDEX)
    if pack.meta != META or not isinstance(pack.items, dict):
        raise ValueError("not a water pack")
    return pack


def find(cache, path, *, probe=False):
    """No data extraction. Return a range only under its exact cache identity."""
    if not cache or not path:
        return None
    key = identity(path)
    if "-ep" in key:
        return None
    src = os.path.join(cache, bakepack.SUBDIR, FILE)
    try:
        st = os.stat(src)
        pack = _index(src, st.st_ino, st.st_size, st.st_mtime_ns)
        if key in pack.items:
            off, n = pack.items[key]
            if (type(off) is int and type(n) is int and off >= 0 and 36 < n <= MAX_RECORD
                    and pack.base + off + n <= st.st_size):
                return True if probe else pack.get(key)
    except ERRORS:
        pass
    return None
