"""Read-only lossless elevation instructions from a trusted regional bake.
Keys match the decoded Mapterhorn mirror, including the source and filter.
The timestamp belongs to the original tile, never to the downloaded pack.
"""
from functools import lru_cache
import hashlib
import os
import struct
import time

import numpy as np

import bakepack
import fast
import sharedmem

FILE = "cip-elevation.cipe"
META = {"cip_elevation": 1}
MAX_INDEX = 8 << 20
MAX_TILE = 2 << 20
STAMP = struct.Struct("<Q")
ENABLED = os.environ.get("BNGE_CIP_ELEVATION") == "1"


def digest(identity, data):
    h = hashlib.sha256(b"cipe1/" + identity.encode("ascii"))
    h.update(data)
    return h.digest()


def unpack(data, tile):
    # Bound the native decoder to exactly one grid before it allocates.
    if len(data) > MAX_TILE or not data.startswith(struct.pack("<4sQ", b"F32Z", tile * tile)):
        raise ValueError("invalid elevation dimensions")
    return fast._ef.f32_unpack(data).reshape(tile, tile)


def _fresh(data, at, max_age):
    return 0 <= time.time() - STAMP.unpack_from(data, at)[0] / 1e9 <= max_age


@lru_cache(maxsize=4)
def _index(path, inode, size, mtime):
    pack = bakepack.Pack(path, max_index=MAX_INDEX, regional=True)
    if pack.meta != META or not isinstance(pack.items, dict):
        raise ValueError("invalid elevation pack")
    return pack


def lookup(cache_dir, identity, tile, max_age, *, probe=False):
    """A bad range, replaced pack or expired tile is an ordinary miss. probe: True or None from the index and the
    tile's stamp alone (its digest is checked by the read)."""
    path = os.path.join(cache_dir, bakepack.SUBDIR, FILE)
    try:
        st = os.stat(path)
        pack = _index(path, st.st_ino, st.st_size, st.st_mtime_ns)
        entry = pack.items.get(identity)
        if entry is None:
            return None
        off, n = entry
        if (type(off) is not int or type(n) is not int or off < 0
                or not 40 < n <= MAX_TILE + 40
                or not pack.contains(off, n, st.st_size, probe=probe)):
            return None
        if probe:       # (its age too: a tile the read would reject must still be prefetched)
            if pack.overlay:
                # The fresh stamp may be inline, in the original pack or
                # part of a new literal. Never seek a logical offset here.
                head = pack.overlay.get(path, pack.base + off, n, prefix=32 + STAMP.size)
                return _fresh(head, 32, max_age) or None
            with open(path, "rb") as f:
                f.seek(pack.base + off + 32)
                return _fresh(f.read(STAMP.size), 0, max_age) or None
        record = pack.get(identity)
        if record is None or digest(identity, memoryview(record)[32:]) != record[:32]:
            return None
        if not _fresh(record, 32, max_age):
            return None

        def make():
            return unpack(record[40:], tile)

        if sharedmem.blocks():
            shared = sharedmem.take("cipe|" + record[:32].hex(), tile * tile * 4, make)
            if shared is not None:
                return shared.view(np.float32).reshape(tile, tile)
        return make()
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RuntimeError, struct.error):
        return None
