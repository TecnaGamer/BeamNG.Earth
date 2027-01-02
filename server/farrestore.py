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
        import cliffcolors      # (the photo of the rock's colour)
        return revisit.key(KIND, base_key, int(px), int(name_len), "projected-far-v8", cliffcolors.rock_source())
    return revisit.key(KIND, base_key, int(px), int(name_len), *SETTINGS.cache_parts, *((photo,) if SETTINGS.natural else ()))


def photo_identity(path):
    """Colors baked into global cliff shapes belong to these exact DDS bytes."""
    import hashlib
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def keep(cache_dir, k, built, px, name_len, sides=None, extra=None,
         *, cliff_frame=None, cliff_surface=None, cliff_texture=None, texture_faults=None, where=None):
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
        return revisit.store(cache_dir, KIND, k, blobs, meta, until=until, where=where)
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


# The temporary Python host owns executor waits, cache I/O and loop callbacks.
# In particular these functions must be called directly, never from a PyO3 worker.
_Plan = None
if getattr(fast._ef, "FAR_RESTORE_ABI", None) == 1:
    fast.require(743, "far restore batches")
    _Plan = fast._ef.FarRestorePlan


def require_plan():
    if _Plan is None:
        raise fast.NativeMissing(f"bulk far restore needs FAR_RESTORE_ABI 1: {fast.REBUILD}")
    return _Plan


def _entry(server, name, args, count):
    # As in host/restore.rs, reject a mixed installation before touching any lease,
    # even if the old caller also supplied arguments of the wrong shape.
    try:
        import operator
        have = operator.index(server.FAR_LEASE_ABI)
        if not 0 <= have <= 0xffffffff:
            have = None
    except Exception:
        have = None
    if have != fast.FAR_LEASE_ABI:
        raise RuntimeError(f"earthfast speaks the far slot lease interface {fast.FAR_LEASE_ABI}, "
                           f"the server's Python {have if have is not None else 'none'}: "
                           "install the server and its native module of one release")
    if len(args) != count:
        raise TypeError(f"{name}() takes {count + 1} positional arguments but {len(args) + 1} were given")
    return args


def _wake(server, error):
    """Every connection's stream woken; the first error of all (error: the one so far), never raised here."""
    try:
        for connection in server.connections:
            try:
                connection.wake.set()
            except BaseException as exc:
                if error is None:
                    error = exc
    except BaseException as exc:    # (the connections themselves: the caller still logs and raises its first error)
        if error is None:
            error = exc
    return error


def restore_finished(server, /, *args):
    leases, future, log = _entry(server, "restore_finished", args, 3)
    if not isinstance(leases, dict):
        raise TypeError("expected a dictionary of leases")
    error = None
    released = False
    for lease in list(leases.values()):
        try:
            released |= bool(server._far_release(lease))
        except BaseException as exc:
            if error is None:
                error = exc
    if released or error is not None:
        error = _wake(server, error)
    try:
        if not future.cancelled():
            failure = future.exception()
            if failure is not None:
                log.warning("far restore failed: %r", failure)
    except BaseException:
        if error is None:
            raise
    if error is not None:
        raise error


def restore_publish(server, /, *args):
    keys, infos, leases = _entry(server, "restore_publish", args, 3)
    if not isinstance(leases, dict) or not isinstance(infos, dict):
        raise TypeError("expected dictionaries of tiles and leases")
    import asyncio
    error = None
    try:
        loop = asyncio.get_running_loop()
        for key in keys:
            try:
                if key not in leases:
                    continue
                lease = leases[key]
                info = infos.get(key)
                if info is None:
                    server._far_release(lease)
                else:
                    future = loop.create_future()
                    future.set_result(info)
                    server._tile_done(key, future, lease)
            except BaseException as exc:
                if error is None:
                    error = exc
                # Release by identity. _tile_done may already have released this lease.
                try:
                    if key in leases:
                        server._far_release(leases[key])
                except BaseException:
                    pass  # report the first failure after handling the remaining slots
    except BaseException as exc:
        if error is None:
            error = exc
    error = _wake(server, error)
    if error is not None:
        raise error


def _miss(why, reason):
    why[reason] = why.get(reason, 0) + 1


def _prepare(s, anchor, batch, g, length, fin):
    import cliffsettings
    im, layout, ff = s.imagery, s.layout, g["farfield"]
    cache, out = s.cache_dir, s.out_dir
    maximum = g["farpvsmod"].UP_PX_MAX
    natural = cliffsettings.SETTINGS.natural
    specs, prep, why = [], [], {}
    plan = require_plan()
    for tile in batch:
        ck = s.far_ck(anchor.id, tile.key)
        px = s.tile_tex_px(anchor, tile)
        sizes = plan.sizes(px, MIN_PX, maximum)
        rev = s.tex_rev.get(ck, 0)
        snow = s.far_snow(anchor, tile)
        texture = s.texture_name(ck[0], ck[1], rev)
        kept = None
        if isinstance(tile, ff.GTile):
            zoom = ff.global_dem_zoom(tile.z, layout.cells)
            ref = ff.global_dem_zoom(tile.z + 1, layout.cells)
            for size in sizes:
                key = s.tex_key(anchor, tile, size, snow)
                kept = revisit.load(cache, "fartex", key)
                if kept is not None and isinstance(kept[0].get("tex.dds"), revisit.Side):
                    break
            else:
                _miss(why, "global texture")
                continue
            spec = ("global", tile.z, tile.x, tile.y, zoom, ref, layout, [size], length)
            if natural:
                path = kept[0]["tex.dds"].path
                try:
                    spec += (photo_identity(path),)
                except Exception:
                    _miss(why, "global texture")  # file gone since lookup
                    continue
            specs.append(spec)
        else:
            index, finer = plan.zoom_indices(tile.level)
            zoom = anchor.zooms[index]
            q = s.anchor_q(anchor) if finer is None else None
            ref = anchor.zooms[finer] if finer is not None else None
            mask = None
            if s.road_masks:
                mask = (os.path.join(out, plan.prepare(texture)), s.road_mask_px(tile.level))
            tex = dict(path=os.path.join(out, texture), px=px, mask=mask, chain=[src.name for src in im.chain],
                       tone=s.tone, leaf_on=im.leaf_on, season_mode=im.season_mode, snow=snow, keep_fin=length)
            tex.update(s.gen_far_tex())
            if fin is not None:
                tex["fin"] = fin
            specs.append(("tile", tile, zoom, q, ref, s.near_visual in g["BLOCK_DRAWN"], layout, tex, sizes))
        prep.append((tile, ck, texture, zoom, kept))
    return specs, prep, why


def _write(s, anchor, g, length, prep, found, why, started):
    import time
    staging = g["staging"]
    tmp = staging.tmp_for
    stamp_name = placeholder(length)
    out = s.out_dir
    items, metadata = [], []
    plan = require_plan()
    for entry, got in zip(prep, found):
        tile, ck, texture, zoom, kept = entry
        if got is None:
            _miss(why, "global shape" if kept is not None else f"L{tile.level} shape")
            continue
        sides = {"tex.dds": kept[0]["tex.dds"].path} if kept is not None else got[1]
        if not isinstance(sides, dict):
            raise TypeError("expected a side dictionary")
        has_tex, mask = plan.write(kept is not None, kept is None and bool(s.road_masks), list(sides))
        if not has_tex:
            continue
        material = s.matslots.take(ck)
        if len(material) != length:
            continue
        path = os.path.join(out, texture)
        files = [(sides["tex.dds"], tmp(path), path)]
        if mask and s.road_mask_px(tile.level):
            path = os.path.join(out, plan.prepare(texture))
            files.append((sides[mask], tmp(path), path))
        shape = os.path.join(out, s.tile_name(ck[0], ck[1]))
        slot_name = s.matslots.file(material)
        slot = os.path.join(out, slot_name)
        items.append((got[0], stamp_name, material, (tmp(shape), shape, tmp(slot), slot), files))
        metadata.append((entry, got[2], material, slot_name, sides))
    results = restore(items, staging.WARM_READ) if items else []
    written = time.perf_counter()
    infos = {}
    for ((tile, ck, texture, zoom, kept), px, material, slot_name, sides), result in zip(metadata, results):
        if isinstance(result, str):
            g["log"].debug("far restore: %s: %s", tile.key, result)
            continue
        size, extra, grid = result
        required = extra.get("sides")
        if required and not plan.complete(list(required), list(sides)):
            continue
        kw = {}
        photo = extra
        if kept is not None:
            photo = kept[1]
            if s.colormatch is not None or s.deshadow is not None:
                kw["cm_pending"] = frozenset(g["kept_pending"](photo))
            kw["frame"] = g["farfield"].global_frame_ll(tile.z, tile.x, tile.y)
        if s.credits is not None:
            loc = s.tile_where(anchor, tile)
            x, y, width = float(loc[1]), float(loc[2]), float(loc[3])
            kw["credits"] = g["creditsmod"].tile_sources(loc[0], (x, y, x+width, y+width), s.dem, zoom, photo["used"])
        info = g["TileInfo"](list(extra["pos"]), float(extra["err"]), extra["sink"], float(extra["skirt"]),
                             grid, size, written - started, material, texture, int(photo["tex_bytes"]), 0.,
                             tile=tile, cliff_colors=extra.get("cliff_colors", False), tex_px=px, shape=slot_name,
                             rev=s.tex_rev.get(ck, 0), err_n=extra.get("err_n"), **kw)
        s.degraded.discard(ck)
        infos[ck] = info
    return infos, written


def restore_batches(server, /, *args):
    anchor, tiles, loop, g, first, chunk, publish = _entry(server, "restore_batches", args, 7)
    if not isinstance(tiles, list) or not isinstance(g, dict):
        raise TypeError("expected a tile list and server globals")
    import time
    plan = require_plan()(len(tiles), first, chunk)
    length = server.fin_name_len()
    if not length or not tiles:
        return
    im = server.imagery
    fin = None
    if server.colormatch is not None or server.deshadow is not None:
        fin = {src.name: im._fin_sigs.setdefault(src.name, im._fin_sig(src)) for src in im.chain}
    aid = anchor.id
    find = g["blockworker"].far_restore_find

    def keys(batch):
        return [server.far_ck(aid, tile.key) for tile in batch]

    def submit(start, end):
        t0 = time.perf_counter()
        batch = tiles[start:end]
        specs, prep, why = _prepare(server, anchor, batch, g, length, fin)
        future = server.far_pool.submit(find, aid, anchor.lat, anchor.lon, specs) if specs else None
        return batch, prep, why, future, t0

    job = submit(0, plan.first_end)
    stats = server.restore_stats
    while True:
        batch, prep, why, future, t0 = job
        found = future.result() if future is not None else []
        t1 = time.perf_counter()
        # Only the first lookup can stop the search. Later chunks may have many misses.
        bounds = plan.advance(any(item is not None for item in found))
        job = submit(*bounds) if bounds is not None else None
        infos, t2 = _write(server, anchor, g, length, prep, found, why, t0)
        stats["batches"] += 1
        stats["asked"] += len(batch)
        stats["restored"] += len(infos)
        stats["seconds"] += time.perf_counter() - t0
        g["log"].info("far restore: %d of %d tiles in %.0f ms (find %.0f, write %.0f); not kept: %s",
                      len(infos), len(batch), 1000 * (time.perf_counter() - t0), 1000 * (t1 - t0),
                      1000 * (t2 - t1), dict(sorted(why.items())) if why else "-")
        loop.call_soon_threadsafe(publish, keys(batch), infos)
        if job is None:
            start, end = plan.untried()
            if start < end:
                loop.call_soon_threadsafe(publish, keys(tiles[start:end]), {})
            return


def _register_host(executor):
    # Install only the host entries. The shared native module also serves
    # road planning, which has no dependency on imagery or restore policy.
    executor.restore_batches = restore_batches
    executor.restore_publish = restore_publish
    executor.restore_finished = restore_finished


if _Plan is not None:
    _register_host(fast._ef)
