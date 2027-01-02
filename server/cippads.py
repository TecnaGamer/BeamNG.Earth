"""Optional forecourt paint from completed regional road tiles, before their meshes arrive."""
from functools import lru_cache
import json
import math
import os
import struct

import bakepack
import cipfacts
import dmath
import geotiles

FILE = "cip-forecourts.cipf"
META = {"forecourts": 1}
LIMIT = 512 * 1024


def checked(tile, pads):
    """Only small, local fuel polygons. Never import bus yard height changes or frontage."""
    z, gx, gy = geotiles.parse(tile)
    lat, _, south, west, north, east = geotiles.info(gx, gy, z)
    lon_pad = 0.005 / max(0.05, dmath.cos(math.radians(lat)))
    if not isinstance(pads, list) or not 0 < len(pads) <= 128:
        raise ValueError("bad forecourt count")
    import surface
    seen = set()
    for sid, rings in pads:
        if (not isinstance(sid, str) or not 0 < len(sid) <= 256 or sid in seen
                or sid.startswith("bus:") or not isinstance(rings, list) or not 0 < len(rings) <= 64):
            raise ValueError("bad forecourt")
        if sid.startswith(surface.FRONTAGE_PAD_PREFIX):
            raise ValueError("unexpected frontage")
        seen.add(sid)
        for la, lo in rings:
            if (not isinstance(la, list) or not isinstance(lo, list) or not 3 <= len(la) == len(lo) <= 2048
                    or not all(type(v) in (float, int) and south - 0.005 <= v <= north + 0.005
                               and -90 <= v <= 90 for v in la)
                    or not all(type(v) in (float, int) and west - lon_pad <= v <= east + lon_pad
                               and -180 <= v <= 180 for v in lo)):
                raise ValueError("invalid forecourt coordinates")
    return pads


def encode(tile, key, pads):
    data = json.dumps(checked(tile, pads), separators=(",", ":"), allow_nan=False).encode()
    if len(data) > LIMIT:
        raise ValueError("oversize forecourt data")
    return cipfacts.encode(f"forecourt1/{tile}/{key}", data, 5)


@lru_cache(maxsize=4)
def _index(path, inode, size, mtime):
    pack = bakepack.Pack(path, max_index=4 << 20)
    if pack.meta != META or not isinstance(pack.items, dict):
        raise ValueError("not a forecourt pack")
    return pack


def read(pack, size, tile, key):
    off, n = pack.items[tile]
    if (type(off) is not int or type(n) is not int or off < 0 or not 36 < n <= LIMIT + 4096
            or pack.base + off + n > size):
        raise ValueError("bad forecourt range")
    data = pack.get(tile)
    if not data or len(data) != n or cipfacts.SIZE.unpack_from(data, 32)[0] > LIMIT:
        raise ValueError("bad forecourt size")
    return checked(tile, json.loads(cipfacts.decode(f"forecourt1/{tile}/{key}", data)))


def nearby(cache, frame, cx, cy, half, content_key):
    """Read only tiles by this block. A changed key, a partial install or a bad
    record leaves that tile's ordinary road delivery responsible for paint.
    """
    path = os.path.join(cache, bakepack.SUBDIR, FILE)
    errors = (OSError, ValueError, TypeError, IndexError, KeyError, OverflowError, RuntimeError,
              RecursionError, struct.error)
    try:
        st = os.stat(path)
        pack = _index(path, st.st_ino, st.st_size, st.st_mtime_ns)
    except errors:
        return []
    result = []
    for gx, gy, _ in geotiles.tiles_near(frame, cx, cy, math.sqrt(2) * half + 160, exact=True):
        tile = geotiles.key(gx, gy)
        if tile in pack.items:
            try:
                key = content_key(gx, gy)
                if key:
                    result.extend(read(pack, st.st_size, tile, key))
            except errors:
                continue
    return result
