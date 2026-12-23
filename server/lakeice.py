"""Frozen standing-lake ice meshes (W6): solid colliding CDAE sheets over lake tiles in winter.

Each lake tile (key 'L...') gets a curved quad grid at the lake's geodetic elevation in the anchor frame,
clipped to the lake's wet surface (lake_at finite) and omitted wherever dry land sits below level - LOW_LAND_M
so ice never overhangs valley drops or spillways. Written atomically via cdae.write using material
'bngEarthLakeIce' (groundType = 'ICE') and its matching Colmesh so BeamNG drives on lakes above the freeze
line instead of sinking into liquid WaterBlocks.
"""
import hashlib
import os

import numpy as np

import cdae
import fast

MATERIAL = "bngEarthLakeIce"
STEP_M = 8.0                # m: grid step (at least 4 quads per side for small tiles)
LOW_LAND_M = 0.3            # m: dry ground more than this below level is excluded (spillways/valleys)
UV_TILE_M = 16.0            # m per UV repeat


def mesh_for_tile(frame, tile, lake_at, ground_at):
    """Return (positions (N, 3) float32, tris (M, 3) int32, uvs (N, 2) float32, digest) for one lake tile,
    or None when no wet quads remain in the tile. Vertex Z is relative to tile.z in the anchor frame."""
    fast.require(46, "lakeice")
    n_side = max(4, int(round(float(tile.size) / STEP_M)))
    half = float(tile.size) / 2.0
    xs = np.linspace(float(tile.x) - half, float(tile.x) + half, n_side + 1)
    ys = np.linspace(float(tile.y) - half, float(tile.y) + half, n_side + 1)
    gx, gy = np.meshgrid(xs, ys)
    cx = 0.5 * (xs[:-1] + xs[1:])
    cy = 0.5 * (ys[:-1] + ys[1:])
    qgx, qgy = np.meshgrid(cx, cy)

    nv = gx.size
    all_x = np.concatenate([gx.ravel(), qgx.ravel()])
    all_y = np.concatenate([gy.ravel(), qgy.ravel()])
    all_la, all_lo, _ = frame.enu_to_geodetic(all_x, all_y, np.zeros_like(all_x))
    all_la = np.asarray(all_la, np.float64).reshape(-1)
    all_lo = np.asarray(all_lo, np.float64).reshape(-1)

    all_lv = np.asarray(lake_at(all_la, all_lo), np.float64).reshape(-1)
    wet_vals = all_lv[np.isfinite(all_lv)]
    if not wet_vals.size:
        return None
    lv_ref = float(np.median(wet_vals))
    all_gr = np.asarray(ground_at(all_la, all_lo), np.float64).reshape(-1)

    lv_v = all_lv[:nv].reshape(gx.shape)
    lv_q = all_lv[nv:].reshape(qgx.shape)
    gr_v = all_gr[:nv].reshape(gx.shape)
    gr_q = all_gr[nv:].reshape(qgx.shape)

    v_wet = np.isfinite(lv_v)
    q_wet = np.isfinite(lv_q)
    has_wet = q_wet | v_wet[:-1, :-1] | v_wet[:-1, 1:] | v_wet[1:, :-1] | v_wet[1:, 1:]

    # Dry low ground outside the water surface stays unbridged so lakes above a drop never jut out into mid-air.
    floor_z = lv_ref - LOW_LAND_M
    v_low = (~v_wet) & np.isfinite(gr_v) & (gr_v < floor_z)
    q_low = (~q_wet) & np.isfinite(gr_q) & (gr_q < floor_z)
    has_low = q_low | v_low[:-1, :-1] | v_low[:-1, 1:] | v_low[1:, :-1] | v_low[1:, 1:]

    keep_quad = has_wet & ~has_low
    if not keep_quad.any():
        return None

    v_lv = np.where(v_wet, lv_v, lv_ref)
    v_z = np.asarray(frame.geodetic_to_enu(all_la[:nv], all_lo[:nv], v_lv.ravel())[2], np.float64).reshape(gx.shape)
    v_z = v_z - float(tile.z)

    pos_raw, tris_raw = fast._ef.grid_mesh(np.ascontiguousarray(xs, np.float64),
                                           np.ascontiguousarray(ys, np.float64),
                                           np.ascontiguousarray(v_z, np.float64),
                                           float(tile.x), float(tile.y))
    pos_raw = np.asarray(pos_raw, np.float32)
    tris_raw = np.asarray(tris_raw, np.int32)

    keep_flat = keep_quad.ravel()
    keep_tris = np.concatenate([keep_flat, keep_flat])
    tris_kept = tris_raw[keep_tris]
    if not len(tris_kept):
        return None

    used = np.unique(tris_kept)
    remap = np.full(len(pos_raw), -1, np.int32)
    remap[used] = np.arange(len(used), dtype=np.int32)
    pos = np.ascontiguousarray(pos_raw[used], np.float32)
    tris = np.ascontiguousarray(remap[tris_kept], np.int32)
    uvs = np.ascontiguousarray(pos[:, :2] / UV_TILE_M, np.float32)
    digest = hashlib.sha256(keep_flat.tobytes() + np.round(v_lv, 2).tobytes()).hexdigest()[:8]
    return pos, tris, uvs, digest


def build(frame, tiles, lake_at, ground_at, out_dir, vfs_dir, aid):
    """Build colliding CDAE ice sheets under out_dir for every 'L...' lake tile; returns {key: vfs_path}."""
    out = {}
    lake_tiles = [t for t in tiles if getattr(t, "key", "").startswith("L")]
    if not lake_tiles:
        return out
    os.makedirs(out_dir, exist_ok=True)
    for t in lake_tiles:
        built = mesh_for_tile(frame, t, lake_at, ground_at)
        if built is None:
            continue
        pos, tris, uvs, digest = built
        name = f"lakeice_{aid}_{t.key}_{digest}.cdae"
        fs_path = os.path.join(out_dir, name)
        vfs_path = f"{vfs_dir}/{name}"
        if not os.path.exists(fs_path):
            cdae.write(fs_path, pos, tris, close=False, uvs=uvs, material=MATERIAL, unaligned=True)
        out[t.key] = vfs_path
    return out
