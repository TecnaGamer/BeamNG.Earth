"""The game's terrain texture cache, pre-filled by the server (detail near-visual mode, 2026-10-12).

A TerrainMaterial's textures reach the GPU as BC7 texture arrays. The game packs each source map it has not
seen before into BC7 on its main thread and keeps the result in <user>/temp/art/terrainMaterialCache/
<KEY>.dds: 1.5 s for a 1024² photo, a stall at every terrain move in detail mode, where every block has a new
photo. Its log names the cases: "Texture added for packing, because cache not found / cache outdated / size
differs from cache". A cache file that exists, is newer than its sources and has their size is used as it is.

The key, from the 0.39.4 binary (the function formatting "art/terrainMaterialCache/%s.png"; its hasher's
constants are XXH64's, seed 0) and checked against a cache miss in the game's log: XXH64 of the four
source paths of the packed texture, concatenated. The base-colour texture packs RGB from baseColorBaseTex
and A from aoBaseTex, so its key is xxh64(base + base + base + ao) (paths exactly as the material's fields,
VFS form), printed as 16 hex digits; the files on disk are lower case.

The same rule keys every packed texture (2026-11-14, 36 of the game's own files matched): a slot's colour is
xxh64(colour * 3 + ao), its pack xxh64(roughness + height + normal + normal); terrainprefill.py writes those of every
ground material at the server's start.

base_entry(user_dir, base_vfs, ao_vfs, rgb, ao_value) writes that cache file for a photo (BC7 sRGB with its
mips, as the game's own: DXGI 99, bc7.py), after the photo itself exists. Returns its path.
"""
import os

import numpy as np
import staging

import bc7
import fast


def _key_kernel():
    fast.require(703, "terrain cache keys")
    if getattr(fast._ef, "TERRAIN_KEY_ABI", None) != 1:
        raise fast.NativeMissing(f"terrain cache keys need TERRAIN_KEY_ABI 1: {fast.REBUILD}")
    return fast._ef


def xxh64(data, seed=0):
    """Unsigned XXH64 of a byte buffer, with a seed modulo 2**64."""
    if not isinstance(data, bytes):
        data = memoryview(data).tobytes()
    return _key_kernel().terrain_xxh64(data, seed & 0xffffffffffffffff)


def pack_key(sources):
    """The game's cache filename stem for a material's VFS paths in channel order."""
    return _key_kernel().terrain_pack_key(tuple(sources))


def base_key(base_vfs, ao_vfs):
    """The cache file name (without .dds) of a base-colour texture: 16 lower-case hex digits."""
    return _key_kernel().terrain_base_key(base_vfs, ao_vfs)


def cache_dir(user_dir):
    return os.path.join(user_dir, "temp", "art", "terrainmaterialcache")


def stored_png(rgb):
    """PNG bytes of an RGB image (uint8 [h, w, 3]): rows unfiltered, deflate level 0 (stored). The base photo's file,
    which the game reads only when its packed cache entry is stale: Pillow at level 0 still filtered every row (0.43 s
    for a 4096² photo, this 0.10 s; 2026-10-28)."""
    import struct
    import zlib
    rgb = np.ascontiguousarray(rgb, np.uint8)
    h, w = rgb.shape[:2]
    raw = np.empty((h, w * 3 + 1), np.uint8)
    raw[:, 0] = 0
    raw[:, 1:] = rgb.reshape(h, -1)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw.tobytes(), 0)) + chunk(b"IEND", b""))


# The base photo's own file: a JPEG (4:4:4, PHOTO_QUALITY), the game's packed cache entry made from the exact pixels
# (base_entry). A stored PNG was 12.6 MB a 2048² photo, two or three a block (the stand-in, the photo, a refresh): ~3.4 GB
# of a warm 8 min drive at 150 mph; this ~1.2 MB in 19 ms (the PNG 13 ms). BNGE_PHOTO_PNG=1: the PNG (A/B)
PHOTO_PNG = os.environ.get("BNGE_PHOTO_PNG") == "1"
PHOTO_QUALITY = 92
PHOTO_EXT = ".png" if PHOTO_PNG else ".jpg"
# (tests: BNGE_NO_BASE_PACK=1 writes no cache entry, so the game packs the photo file itself)
NO_PACK = os.environ.get("BNGE_NO_BASE_PACK") == "1"


def stored_photo(rgb):
    """The base photo's file bytes (PHOTO_EXT): a JPEG, or stored_png with BNGE_PHOTO_PNG=1."""
    if PHOTO_PNG:
        return stored_png(rgb)
    return fast.photo_jpeg(rgb, PHOTO_QUALITY, True)


def base_entry(user_dir, base_vfs, ao_vfs, rgb, ao_value, fade=None):
    """Write the packed base texture (RGB = the photo, A = the flat AO value) into the game's cache, atomically.
    Call after the photo file itself is written (the cache must be the newer one). fade (canopy rgb, texel m): the
    generated ground's forest floor faded out through the mips (bc7.dds fade; None: as before)."""
    if NO_PACK:
        return None
    d = cache_dir(user_dir)
    os.makedirs(d, exist_ok=True)
    rgb = np.asarray(rgb, np.uint8)
    fast.require(564, "terrain base channels")
    rgba = fast._ef.block_rgba(rgb, ao_value)
    path = os.path.join(d, base_key(base_vfs, ao_vfs) + ".dds")
    tmp = staging.tmp_for(path)
    with open(tmp, "wb") as f:
        f.write(bc7.dds(rgba, fade) if fade is not None else bc7.dds(rgba))
    staging.replace(tmp, path)
    return path
