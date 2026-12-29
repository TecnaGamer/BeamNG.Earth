"""A cached place's far field put back in bulk (2026-11-12): the glue around earthfast's far_restore (farrestore.rs).

Why: on a warm revisit each far tile still went through the whole per-tile path one at a time: the far gate (3 wide
while driving, 1 while a block builds in the server), a far-tile worker's round trip (its revisit record read, the
geometry unpickled and pickled back, ~470 KB a tile), the shape encoded again in the main interpreter (~6 ms of
numpy and kernels, 12-60 ms under the event loop's other threads) and, for a global tile, its photo rendered raw in
the worker and again finished in the main interpreter. A cached Fells Point far field took 50-75 s on the PC under
load (2026-11-12, ~540 tiles).

Now:
- "farfin" items: a far tile's finished shape (encoded once, in the worker that built it, with PLACEHOLDER as its
  material name: the session's pooled names differ), its height grid and its numbers (pos, err, sink, skirt, err_n,
  for a tile in an anchor's frame its texture's bytes and sources), its texture and road mask kept as files beside
  it (revisit.SIDE_KINDS). Key: the tile's own revisit key (blockworker: the "far" key of an anchor's tile, the
  "fargeo" key of a global one), its texture size and the material name's length. A global tile's texture is the
  finished one the server kept as "fartex" (Server.retexture: keep_texture).
- Server.restore_far (a thread of its own): the far worker finds which of the selection's tiles have one
  (blockworker.far_restore_find: the keys need the worker's map data, as far_tile's do), then one native call reads
  their records from the packs, stamps each tile's pooled material name in, compresses and writes the shapes, links
  the slot paths and the textures, on RESTORE_THREADS threads with the GIL released. The tiles go to the game as
  before (one far_tile each, in the streamer's order; the mod's governor paces the imports).

No Python twin: fast.require(NATIVE)."""
import json
import os

import numpy as np

import fast
import revisit

NATIVE = 270
KIND = "farfin"
ON = os.environ.get("BNGE_FAR_RESTORE", "on") != "off"
RESTORE_THREADS = max(1, min(4, (os.cpu_count() or 2) // 2))
CHUNK = 96              # tiles a native call puts back (the nearest first: the game gets them as each chunk is done)
FIRST_CHUNK = 32        # ... the first call's (a place not kept: 32 tiles' keys looked up before the usual way)
MIN_PX = 32             # the smallest kept texture size a tile is put back with (restore_far: sharpened when sent)
MIN_BATCH = 4           # fewer candidates than this: the usual path


def placeholder(n):
    """The material name a kept shape carries (n characters, the session's pooled names' length): stamped over with
    the tile's own name when put back."""
    base = "bngEarthFIN"
    return (base + "~" * n)[:n] if n >= len(base) else "~" * n


def key(base_key, px, name_len, photo=None, *, global_tile=False):
    """A farfin item's key: the tile's own revisit key (an anchor's tile: its "far" key; a global tile: its "fargeo"
    key), its texture's size (the shape's UV gutter), the material name's length, and
    for satellite-colored global cliffs the exact photo digest."""
    from cliffsettings import SETTINGS
    # Projected rock affects the anchor mesh only. Global horizon shapes
    # can still share the ordinary cache across quality changes.
    if SETTINGS.projected and not global_tile:
        import cliffcolors      # (the rock's colour: the server's photo sources)
        return revisit.key(KIND, base_key, int(px), int(name_len), "projected-far-v8", cliffcolors.photo_chain())
    return revisit.key(KIND, base_key, int(px), int(name_len), *SETTINGS.cache_parts, *((photo,) if SETTINGS.natural else ()))


def photo_identity(path):
    """Colors baked into global cliff shapes belong to these exact DDS bytes."""
    import hashlib
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def keep(cache_dir, k, built, px, name_len, sides=None, extra=None,
         *, cliff_frame=None, cliff_surface=None, cliff_texture=None, texture_faults=None):
    """A worker's far tile kept as a farfin item (its shape encoded here with the placeholder name, plain: the pack
    compresses the record, the restore the shape's body). sides: {"tex.dds" / "mask.dds": revisit.Side} kept beside
    it; extra: more numbers (tex_bytes, used). The plain shape goes back to the server with the tile
    (built.shape_plain: (bytes, name_len, px)): it stamps its name in (stamp) instead of encoding the mesh again.
    texture_faults: the fault record (revisit.Build) of the photo cliff_texture's colors come from: a shape tinted
    from it is kept only when that record is whole (rule K, tq265; None: no record, not kept), though still encoded
    for this visit's file. Never raises; False when not kept."""
    try:
        import farfield
        with revisit.scope() as inputs:
            plain = farfield.built_shape(built, placeholder(name_len), px, packed=False,
                                         cliff_frame=cliff_frame, cliff_surface=cliff_surface, cliff_texture=cliff_texture,
                                         cliff_cache=cache_dir)
        built.shape_plain = (plain, int(name_len), int(px))
        from cliffsettings import SETTINGS
        built.shape_photo = photo_identity(cliff_texture) if SETTINGS.natural and cliff_texture is not None else None
        if cliff_texture is not None and not revisit.saveable(texture_faults):
            return False        # (its colors from a photo whose render was short: rule K)
        # Missing cached land cover may still produce a live fallback, but must
        # not freeze that fallback into subsequent visits once cover arrives.
        complete, until = inputs.kept_until()
        if not complete:
            return False
        grid = b"" if built.grid is None else np.ascontiguousarray(built.grid, np.float32).tobytes()
        gshape = None if built.grid is None else list(np.shape(built.grid))
        meta = {"pos": [float(v) for v in built.pos], "err": float(built.err),
                "sink": None if built.sink is None else float(built.sink), "skirt": float(built.skirt),
                "err_n": None if built.err_n is None else float(built.err_n), "gshape": gshape,
                "sides": sorted((sides or {}).keys()), "cliff_colors": bool(getattr(built, "cliff_colors", False))}
        meta.update(extra or {})
        blobs = {"shape": plain, "grid": grid}
        blobs.update(sides or {})
        return revisit.store(cache_dir, KIND, k, blobs, meta, until=until)
    except Exception:
        return False


def has(cache_dir, k):
    return revisit.has(cache_dir, KIND, k)


def locate(cache_dir, k):
    """revisit.locate of a farfin item: (loc, {side name: kept file}) or None."""
    return revisit.locate(cache_dir, KIND, k)


def restore(items, warm_read=False):
    """Put far tiles back (earthfast far_restore): items [(loc, placeholder, material, (shape tmp, shape path, slot
    tmp, slot path), [(kept file, tmp, path), ...])] -> per item (shape bytes, extra dict, grid float32 array or None)
    or a str: why not (that tile is built the usual way)."""
    fast.require(NATIVE, "the far field's bulk restore (far_restore)")
    out = []
    for ok, size, text, grid in fast._ef.far_restore(items, RESTORE_THREADS, bool(warm_read)):
        if not ok:
            out.append(text)
            continue
        try:
            extra = json.loads(text)
            gshape = extra.get("gshape")
            g = np.frombuffer(grid, np.float32).reshape(gshape).copy() if gshape else None
            out.append((int(size), extra, g))
        except (ValueError, TypeError) as e:
            out.append(f"extra: {e}")
    return out


def stamp(plain, name_len, material):
    """A shape file's bytes from a kept plain shape (its placeholder replaced by material, compressed as written)."""
    fast.require(NATIVE, "far_shape_stamp")
    return fast._ef.far_shape_stamp(plain, placeholder(name_len), material)
