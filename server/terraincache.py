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
from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import os
import stat
import struct
import threading
import uuid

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
    import zlib
    fast.require(703, "terrain photo PNG")
    if getattr(fast._ef, "PHOTO_PNG_ABI", None) != 1:
        raise fast.NativeMissing(f"terrain photo PNG needs PHOTO_PNG_ABI 1: {fast.REBUILD}")
    return fast._ef.terrain_png(np.ascontiguousarray(rgb, np.uint8), zlib.compress)


# The base photo's own file: a JPEG (4:4:4, PHOTO_QUALITY), the game's packed cache entry made from the exact pixels
# (base_entry). A stored PNG was 12.6 MB a 2048² photo, two or three a block (the stand-in, the photo, a refresh): ~3.4 GB
# of a warm 8 min drive at 150 mph; this ~1.2 MB in 19 ms (the PNG 13 ms). BNGE_PHOTO_PNG=1: the PNG (A/B)
PHOTO_PNG = os.environ.get("BNGE_PHOTO_PNG") == "1"
PHOTO_QUALITY = 92
# Opt-in also on servers where the map source falls back from CIP.
COMPACT_OUTPUT = os.environ.get("BNGE_CIP_OUTPUT") == "1"
PHOTO_EXT = ".png" if PHOTO_PNG else ".jpg"
# (tests: BNGE_NO_BASE_PACK=1 writes no cache entry, so the game packs the photo file itself)
NO_PACK = os.environ.get("BNGE_NO_BASE_PACK") == "1"


def stored_photo(rgb):
    """The base photo's file bytes (PHOTO_EXT): a JPEG, or stored_png with BNGE_PHOTO_PNG=1."""
    if PHOTO_PNG:
        return stored_png(rgb)
    return fast.photo_jpeg(rgb, PHOTO_QUALITY, True)


def write_photo(f, rgb):
    """Store the four edge scanlines with the photo so the mod never decodes a full image for the rim.
    JPEG APP15 after JFIF, or a private ancillary PNG chunk after IHDR. Both travel with a cache hit,
    a quick photo and a refresh. Ordinary decoders still see the original image. See rimskirt.readPhoto.
    """
    photo = stored_photo(rgb)
    h, w = rgb.shape[:2]
    if h != w or w not in (1024, 2048, 4096):
        f.write(photo)
        return
    # 1024 RGB samples per edge, S/N west to east, W/E south to north (image row zero is north).
    # Take the middle of each run. The game scales these to its 512, 1024 or 2048 terrain squares.
    stride = w // 1024
    start = stride // 2
    edge = b"BNERIM01" + b"".join(line[start::stride].tobytes() for line in
                                 (rgb[-1], rgb[0], rgb[::-1, 0], rgb[::-1, -1]))
    if PHOTO_PNG:
        import zlib
        at = 33  # signature and 13-byte IHDR
        chunk = b"bnER" + edge
        marker = struct.pack(">I", len(edge)) + chunk + struct.pack(">I", zlib.crc32(chunk))
    else:
        at = 20 if photo.startswith(b"\xff\xd8\xff\xe0\x00\x10JFIF") else 2
        marker = b"\xff\xef" + struct.pack(">H", len(edge) + 2) + edge
    # The caller already writes atomically. Keep the large compressed payload in place.
    f.write(photo[:at])
    f.write(marker)
    f.write(memoryview(photo)[at:])


def _bc7_bytes(px):
    # DX10 DDS, one 16-byte block per 4x4 pixels, including the two smallest mips.
    sides = (max(1, (px >> i) // 4) for i in range(px.bit_length()))
    return 148 + 16 * sum(side * side for side in sides)


def keep_side(blobs, path, px, cache_dir):
    """Keep a reusable DDS on the same volume."""
    import revisit
    if px not in (1024, 2048) or not staging.staging_dir(path):
        return False
    try:
        with open(path, "rb") as f:
            st = os.fstat(f.fileno())
            if st.st_size != _bc7_bytes(px) or st.st_dev != os.stat(cache_dir).st_dev:
                return False
            header = f.read(88)
            if not header.startswith(b"DDS ") or header[84:] != b"DX10":
                return False
            f.seek(0)
            digest = hashlib.file_digest(f, "sha256").digest()
    except OSError:
        return False
    blobs["base.dds"] = revisit.Side(path)
    blobs["dds.sha256"] = digest
    return True


def keep_photo(blobs, path):
    """Only paired adaptive JPEGs can share a game inode. Revisit never touches .photo."""
    import revisit
    if staging.REUSE and staging.staging_dir(path):
        blobs["photo.sha256"] = hashlib.sha256(blobs["photo"]).digest()
        blobs["photo"] = revisit.Side(path)


@contextmanager
def restore_photo(blob, digest, path):
    """Decode and verify the same inode we publish. Older records stay private."""
    import revisit
    tmp = None
    try:
        if (digest is not None and staging.ADAPTIVE and staging.REUSE
                and isinstance(blob, revisit.Side) and staging.staging_dir(path)):
            # Never leave a cache link at a reusable writer's path after a crash.
            candidate = os.path.join(os.path.dirname(staging.tmp_for(path)), "photo_" + uuid.uuid4().hex + ".tmp")
            try:
                os.link(blob.path, candidate, follow_symlinks=False)
            except (OSError, NotImplementedError):
                pass
            else:
                tmp = candidate
                if not stat.S_ISREG(os.lstat(tmp).st_mode):
                    raise ValueError("invalid terrain photo")
                blob = revisit.Side(tmp)
        data = blob.read() if isinstance(blob, revisit.Side) else blob
        if digest is not None and hashlib.sha256(data).digest() != digest:
            raise ValueError("changed terrain photo")
        yield data
        if tmp is None:
            revisit.place(data, path)
        else:
            staging.replace(tmp, path)
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass


def restore_side(side, digest, path, photo, px, photo_data):
    """Check the staged inode, including on copy fallback. The engine may
    have replaced or modified a linked file since the previous visit."""
    import shutil
    if px not in (1024, 2048):
        raise ValueError("invalid DDS size")
    with staging.staged_write(path) as tmp:
        linked = False
        if tmp != path + ".tmp":
            try:
                os.link(side.path, tmp)
                linked = True
            except OSError:
                pass
        if not linked:
            # Never truncate a stale temporary link.
            with open(side.path, "rb") as src, open(tmp, "xb") as dst:
                if os.fstat(src.fileno()).st_size != _bc7_bytes(px):
                    raise ValueError("invalid DDS size")
                shutil.copyfileobj(src, dst)
        with open(tmp, "rb") as f:
            if (os.fstat(f.fileno()).st_size != _bc7_bytes(px)
                    or hashlib.file_digest(f, "sha256").digest() != digest):
                raise ValueError("changed terrain DDS")
        os.utime(tmp, None)
        packed = os.stat(tmp).st_mtime_ns
        if packed <= os.stat(photo).st_mtime_ns:
            # Coarse clocks or a future source. Backdate a private copy only.
            with staging.staged_write(photo) as private:
                with open(private, "xb") as f:
                    f.write(photo_data)
                os.utime(private, ns=(packed, packed - 2_000_000_000))


def keep_pack(blobs, data, px):
    """Group equal byte positions of BC7 blocks for the revisit pack's existing zstd pass.
    The game always gets its own normal DDS. Bound the extra working set at 2048 px."""
    if (COMPACT_OUTPUT and px in (1024, 2048) and len(data) == _bc7_bytes(px)
            and data.startswith(b"DDS ") and data[84:88] == b"DX10"):
        blocks = np.frombuffer(data, np.uint8, offset=148).reshape(-1, 16)
        blobs["base.bc7x16"] = data[:148] + np.ascontiguousarray(blocks.T).tobytes()
    else:
        blobs["base.dds"] = data


def unpack_base(data, px):
    """Read a compact base even after the output switch has been turned off."""
    if (px not in (1024, 2048) or len(data) != _bc7_bytes(px)
            or not data.startswith(b"DDS ") or data[84:88] != b"DX10"):
        raise ValueError("invalid compact terrain texture")
    lanes = np.frombuffer(data, np.uint8, offset=148).reshape(16, -1)
    return data[:148] + np.ascontiguousarray(lanes.T).tobytes()


# A refreshed photo can have the same pixels under a new VFS name.
# Hold only digests and paths, never the RGBA grids or a second cache.
_recent = OrderedDict()
_recent_lock = threading.Lock()


def _texture_key(directory, rgba, fade):
    import imagery
    h = hashlib.sha256(memoryview(np.ascontiguousarray(rgba)))
    h.update(struct.pack("<IId", *rgba.shape[:2], imagery.MIP_SHARPEN))
    if fade is not None:
        import genground
        can = np.ascontiguousarray(fade[0], np.uint8)
        h.update(struct.pack("<IIIddd", *can.shape, fade[1], genground.FADE_NEAR_M, genground.FADE_FAR_M))
        h.update(memoryview(can))
    return directory, h.digest()


def _reuse_texture(key, path, px):
    with _recent_lock:
        prev = _recent.get(key)
    if not prev or prev[0] == path:
        return False
    src, digest = prev
    folder = staging.staging_dir(path)
    if not folder:
        return False
    tmp = os.path.join(folder, "bc7_" + uuid.uuid4().hex + ".tmp")
    try:
        os.link(src, tmp, follow_symlinks=False)
        try:
            if not stat.S_ISREG(os.lstat(tmp).st_mode):
                return False
            with open(tmp, "rb") as f:
                if (os.fstat(f.fileno()).st_size != _bc7_bytes(px)
                        or hashlib.file_digest(f, "sha256").digest() != digest):
                    return False
            # Only the packed DDS can get a newer timestamp, never the photo.
            os.utime(tmp, None)
            staging.replace(tmp, path)
            return True
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
    except (OSError, NotImplementedError):
        return False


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
    key = None
    px = rgba.shape[0]
    if staging.REUSE and staging.ADAPTIVE and px in (512, 1024, 2048) and staging.staging_dir(path):
        key = _texture_key(d, rgba, fade)
        if _reuse_texture(key, path, px):
            return path
    data = bc7.dds(rgba, fade) if fade is not None else bc7.dds(rgba)
    with staging.staged_write(path) as tmp:
        with open(tmp, "wb") as f:
            f.write(data)
    if key is not None:
        digest = hashlib.sha256(data).digest()
        with _recent_lock:
            _recent[key] = path, digest
            _recent.move_to_end(key)
            while len(_recent) > 32:
                _recent.popitem(last=False)
    return path
