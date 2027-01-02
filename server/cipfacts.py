"""Road level ranges and specifications for a particular compact source build.
Use only the ordinary facts cache's complete results and compatibility keys.
"""
from functools import lru_cache
import hashlib
import json
import logging
import os
import struct

import bakepack
import fast
import mapcells
import revisit

FILE = "cip-facts.cipf"
META = {"cip_facts": 1}
MAX_INDEX = 8 << 20
MAX_FACT = 16 << 20
SIZE = struct.Struct("<I")
log = logging.getLogger("earthd.cipfacts")


def allowed(cell):
    import roadz
    import roadsurf
    return not (revisit.endpoint_session() or revisit.namespace()[:1] == ("dec",)
                or roadz.hk_cell(cell) or roadz.tlm_tags(cell) or roadsurf.cell_tags(cell))


def walls_key(md, cell, stamp):
    import roadwidth
    if stamp and stamp.startswith("cip ") and allowed(cell):
        source = f"{roadwidth.walls_folder()}/{roadwidth._source(md)}"
        return hashlib.sha256(f"walls1/{source}/{stamp}".encode()).hexdigest()


def layer_key(want):
    return hashlib.sha256(f"layer1/{want}".encode()).hexdigest()


def identity(feats, key):
    """The normal key includes the layer, joins, versions and format.
    Also require an unchanged CIP source stamp. Exclude local overlays."""
    stamp = getattr(feats, "_bnge_cip_stamp", None)
    if not key or not stamp:
        return None
    cell = mapcells.parse(feats._bnge_cell[0])
    if not allowed(cell):
        return None
    return hashlib.sha256(f"facts1/{stamp}/{key}".encode()).hexdigest()


def encode(key, data, level):
    if not 0 < len(data) <= MAX_FACT:
        raise ValueError("bad fact size")
    body = SIZE.pack(len(data)) + fast._ef.zstd_pack(data, level)
    return hashlib.sha256(key.encode("ascii") + body).digest() + body


def decode(key, record):
    if not record or not 36 < len(record) <= MAX_FACT + 36:
        raise ValueError("invalid fact record")
    n, = SIZE.unpack_from(record, 32)
    if not 0 < n <= MAX_FACT or hashlib.sha256(key.encode("ascii") + record[32:]).digest() != record[:32]:
        raise ValueError("invalid fact size or digest")
    return fast._ef.zstd_unpack(record[36:], n)


@lru_cache(maxsize=4)
def _index(path, inode, size, mtime):
    pack = bakepack.Pack(path, max_index=MAX_INDEX, regional=True)
    if pack.meta != META or not isinstance(pack.items, dict):
        raise ValueError("invalid road facts pack")
    return pack


def read(cache_dir, k):
    path = os.path.join(cache_dir, bakepack.SUBDIR, FILE)
    try:
        st = os.stat(path)
        pack = _index(path, st.st_ino, st.st_size, st.st_mtime_ns)
        if k is None or k not in pack.items:
            return None
        off, n = pack.items[k]
        if (type(off) is not int or type(n) is not int or off < 0 or not 36 < n <= MAX_FACT + 36
                or not pack.contains(off, n, st.st_size)):
            return None
        return decode(k, pack.get(k))
    except (OSError, TypeError, ValueError, OverflowError, KeyError, IndexError, RuntimeError, RecursionError):
        return None


def lookup(cache_dir, feats, key):
    data = read(cache_dir, identity(feats, key))
    if data is not None:
        try:
            return json.loads(data)
        except (ValueError, RecursionError):
            return None


def layer(md, key, want):
    """As roadlayercache.load, with the exact normal key and neighbour checks.
    Never use a neighbouring layer whose source has changed since the bake."""
    import roadlayercache
    try:
        data = read(md.cache_dir, layer_key(want))
        if data is None or not allowed(key):
            return None
        size, = SIZE.unpack_from(data)
        if not 0 < size <= len(data) - SIZE.size:
            return None
        head = json.loads(data[4:4 + size])
        for cell, stamp in head["meta"]["ctx"]:
            if md._dec_stamp("roads", cell) != stamp:
                return None
        raw = data[4 + size:]
        if head["size"] != len(raw):
            return None
        result = roadlayercache.decode(roadlayercache._unblob(head["arrays"], raw), head["meta"])
        log.debug("CIP layer hit %s", key)
        return result
    except Exception as exc:  # as for a damaged local layer
        log.debug("CIP layer %s: %s", key, exc)
        return None


def source_key(stamp):
    return hashlib.sha256(f"road-source1/{stamp}".encode()).hexdigest()


def prejoined(md, key, stamp):
    """Read an immutable layer without inflating its unjoined copy first.
    The source summary supplies the same two queries as MapData._dec_key.
    The reader selects the layer using its own settings and versions."""
    try:
        if not allowed(key):
            return None
        data = read(md.cache_dir, source_key(stamp))
        if not data or len(data) > 65536:
            return None
        h = json.loads(data)
        n, rail, size, prov = h["count"], h["rail"], h["bytes"], h["provenance"]
        if (type(n) is not int or n <= 0 or type(rail) is not bool or type(size) is not int
                or not 0 < size <= 1 << 30 or not isinstance(prov, dict) or h["stamp"] != stamp):
            return None
        want, _ = md._dec_key(key, "roads", None, source=(n, rail))
        if not want or json.loads(want)[2] != stamp:
            return None
        f = layer(md, key, want)
        if f is not None and md._dec_stamp("roads", str(key)) == stamp:
            log.debug("CIP prejoined roads %s", key)
            return f, prov, size
    except (OSError, ValueError, KeyError, TypeError, IndexError, RecursionError, RuntimeError):
        pass
    return None
