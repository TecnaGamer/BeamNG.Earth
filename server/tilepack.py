"""Tile packs: many Web-Mercator image tiles of one zoom in one file, so the project's own tile host (Cloudflare R2
behind its CDN, the user 2026-11-07: "sure lets setup the r2 stuff") serves a whole neighbourhood of tiles in one
request (R2 bills per request; .claude/work/infra_research.md).

A pack holds the (2^k)^2 tiles of zoom z under the tile (z - k, px, py), row by row from its north-west tile:

    b"BNGP", version (u8, 1), k (u8), z (u8), 0 (u8), px (u32), py (u32), then (2^k)^2 x (offset u32, length u32) from
    the start of the data that follows the table, then the tiles' bytes (JPEG). Little-endian. Length 0: no tile there
    (no data: open sea, outside the source).

Its path under a source's base: {z}/{px}/{py}.bngp (px, py: the pack's own tile at z - k).

A source's index (index.bin next to its zoom folders; the DEM packs, dem.MT_CDN_*) says which packs exist, so a pack it
does not list is known to be empty without a request (open sea):

    b"BNGI", version (u8, 1), k (u8), max zoom (u8), 0 (u8), then per zoom z = 0 .. max zoom a bitmap of its packs'
    grid (2^(z - k) x 2^(z - k), one pack for z <= k), row by row from the north-west, bit (py * n + px) at byte >> 3,
    bit & 7 (least significant first), each zoom's bitmap starting on a byte.
"""
import struct
import dnp  # noqa: F401  (host API for tilepacks.rs)

MAGIC = b"BNGP"
VERSION = 1
HEAD = struct.Struct("<4sBBBBII")
INDEX_MAGIC = b"BNGI"
INDEX_HEAD = struct.Struct("<4sBBBB")


class PackError(ValueError):
    pass


_tp_api = None
_tp_ctx = None


def _tp_native():
    global _tp_api, _tp_ctx
    import fast
    import sys
    fast.require(703, "tile packs and dataset selection")
    if getattr(fast._ef, "TILE_PACKS_ABI", None) != 1:
        raise fast.NativeMissing("Rebuild earthfast for tile packs. " + fast.REBUILD)
    _tp_ctx = sys.modules[__name__]
    _tp_api = fast._ef
    return _tp_api


def pack_of(z, x, y, k):
    """(z, px, py) of the pack holding tile (z, x, y), and the tile's index in it."""
    return (_tp_api or _tp_native()).tp_pack_of(_tp_ctx, z, x, y, k)


def tile_at(z, px, py, k, i):
    """The tile (z, x, y) at index i of pack (z, px, py)."""
    return (_tp_api or _tp_native()).tp_tile_at(_tp_ctx, z, px, py, k, i)


def path(z, px, py):
    return (_tp_api or _tp_native()).tp_path(_tp_ctx, z, px, py)


def build(z, px, py, k, tiles):
    """A pack's bytes from tiles: {index: bytes} (missing indices: no tile)."""
    return (_tp_api or _tp_native()).tp_build(_tp_ctx, z, px, py, k, tiles)


def parse(data):
    """(z, px, py, k, {index: bytes}) of a pack's bytes. Raises PackError on anything else."""
    return (_tp_api or _tp_native()).tp_parse(_tp_ctx, data)


def _index_layout(k, max_zoom):
    """[(byte offset, grid side)] per zoom 0 .. max_zoom of an index's bitmaps, and its whole size."""
    return (_tp_api or _tp_native()).tp_index_layout(_tp_ctx, k, max_zoom)


def index_build(k, max_zoom, packs):
    """An index's bytes from packs: an iterable of (z, px, py) that exist."""
    return (_tp_api or _tp_native()).tp_index_build(_tp_ctx, k, max_zoom, packs)


def index_check(data):
    """(k, max zoom) of an index's bytes; PackError when it is none (or cut short)."""
    return (_tp_api or _tp_native()).tp_index_check(_tp_ctx, data)


def index_has(data, z, px, py):
    """Does the index list pack (z, px, py)? False beyond its zooms or grid."""
    return (_tp_api or _tp_native()).tp_index_has(_tp_ctx, data, z, px, py)
