"""BC7 (mode 6) encoding (the Rust kernel earthfast.bc7_encode), for the terrain's base-colour photo (detail near-visual mode).

The TerrainMaterial texture arrays are BC7 (sRGB for colour: DXGI 99, as the engine's own
temp/art/terrainmaterialcache/*.dds). Any other input - PNG, a DXT1 DDS - is encoded to BC7 by the game on
its main thread the first time it is used: 2-8 s for a 2048² photo, a stall at every terrain move. A DDS
that is already BC7 with its mip chain is taken as it is (~30 ms, in-game 2026-10-12). So the server
encodes the photo here, off the game's thread.

Mode 6 only: one RGBA endpoint pair per 4x4 block (7 bits + a shared p-bit per endpoint) and a 4-bit index
per texel. Endpoints: the block's extent along its main axis (the bounding-box diagonal, oriented to the
covariance), indices: the nearest of the 16 interpolated colours. Good for photos; no partitions (sharp
two-colour edges blur a little within a block). ~0.14 s for a 2048² image.

encode(rgb) -> bytes (blocks, row-major), decode(blocks, w, h) -> rgb (tests); dds(rgb) -> a DDS file's bytes
(DX10 header, BC7_UNORM_SRGB, full mip chain, box-filtered mips).
"""
import numpy as np

import fast

DXGI_BC7_UNORM = 98         # (the game's packed data arrays and detail / macro colour: linear)
DXGI_BC7_UNORM_SRGB = 99


def _codec():
    fast.require(703, "terrain BC7 codec")
    if getattr(fast._ef, "BC7_CODEC_ABI", None) != 1:
        raise fast.NativeMissing(f"terrain BC7 needs BC7_CODEC_ABI 1: {fast.REBUILD}")
    return fast._ef


def encode_chain(levels, dds=None, after_band=None):
    """Encode into one buffer. Optional DDS parameters are (width, height, DXGI format)."""
    return _codec().bc7_encode_chain(levels, dds, after_band)


def encode(img):
    """BC7 mode-6 blocks of an (h, w, 3|4) uint8 image, row-major, 16 bytes each (the Rust encoder)."""
    img = np.asarray(img, np.uint8)
    if img.ndim != 3 or img.shape[2] not in (3, 4):
        raise ValueError("bc7.encode needs an (h, w, 3|4) image, got %r" % (img.shape,))
    return _codec().bc7_encode(img)


def decode(data, w, h):
    """RGBA uint8 (h, w, 4) of BC7 mode-6 blocks (the encoder's output; other modes are not decoded)."""
    return _codec().bc7_decode(data if isinstance(data, bytes) else memoryview(data).tobytes(), w, h)


def mips(img):
    """The mip chain of a square power-of-two image down to 1x1, level 0 first: imagery.mip_arrays' linear-light,
    sharpened chain in integers (earthfast 650 mip_levels_fast, bc1fast.rs, as the far textures': within one sRGB step
    of the float chain, its alpha averaged as it is). Integers alone, so the same bytes on every machine, whichever
    of the GPU and the CPU encodes the blocks after; the float chain was 506 CPU-ms of a 4096² photo, 5x its GPU
    encode (research report 2.2). The packed copies' bytes changed with it: earthd.BASE_PHOTO_VERSION 3."""
    import imagery
    img = np.ascontiguousarray(img, np.uint8)
    fast.require(650, "bc7.mips (RGBA integer mips)")
    return [img] + list(fast._ef.mip_levels_fast(img, imagery._TO_LIN, float(imagery.MIP_SHARPEN)))


_GPU_FAILED = False


def gpu_ok():
    """True when this process encodes on the GPU now (fast.gpu_now: a device, not failed yet, and on a Steam Deck the
    car parked or a teleport loading): then a photo's encode costs ~0.05 CPU-s here, and sending it to a busy block
    process only queued it behind that process's block (a stand-in's "cache" stage 3-8 s of its 9, nyc_speed.py
    --cold 2026-11-02)."""
    return not _GPU_FAILED and fast.gpu_now("bc7", count=False)


def _encode_gpu(chain):
    """The chain's BC7 blocks encoded on the GPU (earthfast.bc7_encode_gpu: a 4096² photo's ~0.7 CPU-s on 8 threads ->
    ~0.05 CPU-s, the same quality), or None: no GPU (fast.gpu()), the Deck driving (fast.gpu_now), not RGBA, or it
    failed (then the CPU from there on)."""
    global _GPU_FAILED
    if _GPU_FAILED or any(np.ndim(m) != 3 or np.shape(m)[2] != 4 for m in chain) or not fast.gpu_now("bc7"):
        return None
    import time
    t0, c0 = time.perf_counter(), time.thread_time()
    try:
        out = b"".join(bytes(b) for b in fast._ef.bc7_encode_gpu([np.ascontiguousarray(m, np.uint8) for m in chain]))
        fast.gpu_note("bc7", time.perf_counter() - t0, time.thread_time() - c0)
        return out
    except Exception as e:
        _GPU_FAILED = True
        fast.gpu_fallback("bc7", "failed")
        import logging
        logging.getLogger("earthd").info("bc7: the GPU encoder failed (%s); the CPU's from now on", e)
        return None


def header(w, h, levels, dxgi=None):
    """The 148-byte DDS header of a BC7 texture (DX10 header, `levels` mips; dxgi: DXGI_BC7_UNORM_SRGB by default, or
    DXGI_BC7_UNORM, the game's for its data arrays). Byte for byte the game's own terrain cache files' (2026-11-14)."""
    return _codec().bc7_header(w, h, levels, DXGI_BC7_UNORM_SRGB if dxgi is None else dxgi)


def dds(rgb, fade=None):
    """A BC7_UNORM_SRGB DDS (DX10 header, the full mip chain) of a square power-of-two RGB image.
    fade (canopy, texel m): the generated ground's mip fade (genground; the far tiles' imagery.encode_dds fade): each
    mip of rgb and of the canopy version (an image of rgb's shape: its colour channels; the alpha, AO, stays rgb's
    chain's) blended by genground.fade_weights of that mip's texel on the ground; byte for byte the plain file with
    the canopy version equal to rgb."""
    img = np.asarray(rgb, np.uint8)
    h, w = img.shape[:2]
    chain = mips(img)
    if fade is not None:
        import genground
        can = np.asarray(fade[0], np.uint8)
        if can.shape[:2] != img.shape[:2]:
            raise ValueError(f"bc7.dds: a {can.shape} canopy version for a {img.shape} image")
        if img.shape[2] == 4 and can.shape[2] == 3:
            can = np.concatenate([can, img[:, :, 3:]], 2)
        cchain = mips(can)
        out = []
        for a, c, s in zip(chain, cchain, genground.fade_weights(float(fade[1]), len(chain))):
            m = genground.fade_mix(a, c, s)
            if m is not a and a.shape[2] == 4:      # (the alpha as rgb's own chain)
                m = np.array(m, np.uint8, copy=True)
                m[:, :, 3] = a[:, :, 3]
            out.append(m)
        chain = out
    body = _encode_gpu(chain)
    if body is None:
        return encode_chain(chain, (w, h, DXGI_BC7_UNORM_SRGB))
    return header(w, h, len(chain)) + body
