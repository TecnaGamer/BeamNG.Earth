"""Automatic per-tile true-3D photogrammetry building replacement from
Vilnius_mesh_2022 (I3S), activated by BNE_FACADE_I3S_DIR.
"""
import collections
import hashlib
import json
import logging
import math
import os
import re
import shutil
import struct
import threading

import numpy as np
from PIL import Image, ImageDraw
from pyproj import Transformer
from scipy import ndimage

import imagery
import staging

log = logging.getLogger("earthd.photobld")

ENV_DIR = "BNE_FACADE_I3S_DIR"
ENV_MODE = "BNE_FACADE_MODE"
CACHE_VERSION = 1
MAX_VERTS_PART = 58000
MAX_PARTS = 4

_LOCK = threading.Lock()
_STATE = None
_TO_3857 = None
_FROM_3857 = None


def enabled():
    if not os.environ.get(ENV_DIR, "").strip():
        return False
    return os.environ.get(ENV_MODE, "mesh").strip().lower() != "bake"


def _get_state():
    global _STATE, _TO_3857, _FROM_3857
    with _LOCK:
        if _STATE is not None:
            return _STATE or None
        root = os.environ.get(ENV_DIR, "").strip()
        if not root:
            return None
        idx_path = os.path.join(root, "spatial_index.json")
        cal_path = os.path.join(root, "calibration.json")
        if not (os.path.isfile(idx_path) and os.path.isfile(cal_path)):
            log.warning("photobld: missing spatial_index.json or calibration.json in %s", root)
            _STATE = False
            return None
        with open(idx_path, encoding="utf-8") as f:
            spatial_index = json.load(f)
        with open(cal_path, encoding="utf-8") as f:
            cal = json.load(f)

        geom_dir = os.path.join(root, "geom")
        tex_dir = os.path.join(root, "tex")
        avail_nodes = []
        for nd in spatial_index.get("nodes", ()):
            gp = os.path.join(geom_dir, f"{nd['geom_resource']}.bin")
            tp = os.path.join(tex_dir, f"{nd['tex_resource']}.jpg")
            if os.path.isfile(gp) and os.path.isfile(tp):
                avail_nodes.append(nd)

        _TO_3857 = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
        _FROM_3857 = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)
        _STATE = {
            "root": root,
            "nodes": avail_nodes,
            "dz": float(cal.get("dz_offset_m", 0.0)),
        }
        log.info("photobld: loaded %d available I3S nodes (dz=%.4fm)", len(avail_nodes), _STATE["dz"])
        return _STATE


def _decode_i3s_buffer0(raw_bytes, obb_center):
    vc, fc = struct.unpack_from("<II", raw_bytes, 0)
    expected = 8 + vc * 32 + fc * 16
    if len(raw_bytes) != expected:
        raise ValueError(f"Unexpected Buffer 0 length {len(raw_bytes)} != {expected}")
    pos = np.frombuffer(raw_bytes, dtype="<f4", count=vc * 3, offset=8).reshape(vc, 3).astype(np.float64)
    uv = np.frombuffer(raw_bytes, dtype="<f4", count=vc * 2, offset=8 + vc * 24).reshape(vc, 2).astype(np.float32)
    pos[:, 0] += float(obb_center[0])
    pos[:, 1] += float(obb_center[1])
    pos[:, 2] += float(obb_center[2])
    return pos, uv


def _filter_largest_components(tri_p, min_tris=20, min_area_frac=0.005):
    """Drop tiny detached photogrammetry scraps using a 0.12 m quantized vertex grid."""
    n = len(tri_p)
    if n == 0:
        return np.zeros(0, dtype=bool)
    q = np.round(tri_p.reshape(-1, 3) / 0.12).astype(np.int64)
    _, inv = np.unique(q, axis=0, return_inverse=True)
    tri_v = inv.reshape(n, 3)

    adj = collections.defaultdict(list)
    for t_idx in range(n):
        a, b, c = int(tri_v[t_idx, 0]), int(tri_v[t_idx, 1]), int(tri_v[t_idx, 2])
        adj[a].append(t_idx)
        adj[b].append(t_idx)
        adj[c].append(t_idx)

    areas = 0.5 * np.linalg.norm(np.cross(tri_p[:, 1] - tri_p[:, 0], tri_p[:, 2] - tri_p[:, 0]), axis=1)
    total_area = float(areas.sum())
    visited = np.zeros(n, dtype=bool)
    keep = np.zeros(n, dtype=bool)

    for start in range(n):
        if visited[start]:
            continue
        comp = []
        queue = [start]
        visited[start] = True
        while queue:
            cur = queue.pop()
            comp.append(cur)
            for v in tri_v[cur]:
                for nb in adj[int(v)]:
                    if not visited[nb]:
                        visited[nb] = True
                        queue.append(nb)
        comp_area = float(areas[comp].sum())
        if len(comp) >= min_tris or comp_area >= total_area * min_area_frac:
            keep[comp] = True
    return keep


def _weld_and_split(p3, uv3, mat_idx_arr, mats):
    """Weld identical (pos, uv) vertices per material and split into <= MAX_VERTS_PART mesh parts."""
    n_tris = len(p3)
    if n_tris == 0:
        return []

    # Assign a unique quantized key per corner (pos rounded to 1mm, uv to 1e-4, mat_idx)
    p_flat = p3.reshape(-1, 3)
    uv_flat = uv3.reshape(-1, 2)
    m_flat = np.repeat(mat_idx_arr, 3)

    p_q = np.round(p_flat * 1000.0).astype(np.int64)
    uv_q = np.round(uv_flat * 10000.0).astype(np.int64)
    keys = np.column_stack((p_q, uv_q, m_flat[:, None]))

    _, first_idx, inv = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    P_w = p_flat[first_idx].astype(np.float32)
    UV_w = uv_flat[first_idx].astype(np.float32)
    T_w = inv.reshape(n_tris, 3).astype(np.int64)

    # Split triangles into chunks whose unique vertices fit under MAX_VERTS_PART
    parts = []
    start = 0
    while start < n_tris:
        # Estimate how many tris fit; binary-search or step down if unique verts > MAX_VERTS_PART
        end = min(n_tris, start + MAX_VERTS_PART)
        while end > start + 1:
            used = np.unique(T_w[start:end])
            if len(used) <= MAX_VERTS_PART:
                break
            ratio = MAX_VERTS_PART / max(len(used), 1)
            end = max(start + 1, start + int((end - start) * ratio * 0.92))
        used = np.unique(T_w[start:end])
        remap = np.full(len(P_w), -1, dtype=np.int64)
        remap[used] = np.arange(len(used), dtype=np.int64)
        P_part = P_w[used]
        UV_part = UV_w[used]
        T_part = remap[T_w[start:end]]
        M_part = mat_idx_arr[start:end].astype(np.int64)
        parts.append((P_part, UV_part, T_part, M_part, tuple(mats), None))
        start = end
    return parts


def apply(frame, x0, y0, items, ground, fallback_meshes, out_dir, vfs_dir, tx, ty, cache_dir=None):
    """Replace buildings covered by downloaded Vilnius_mesh_2022 nodes with true 3D
    photogrammetry meshes + compact BC1 .dds atlases.
    Returns (meshes, bld_faces_dict_or_None).
    """
    state = _get_state()
    if not state or not items or not state["nodes"]:
        return fallback_meshes, None

    # Determine which items fall inside available I3S nodes
    centers = np.array([it[0].ring.mean(axis=0) + (x0, y0) for it in items], dtype=np.float64)
    la_c, lo_c, _ = frame.enu_to_geodetic(centers[:, 0], centers[:, 1], np.zeros(len(centers)))
    mx_c, my_c = _TO_3857.transform(lo_c, la_c)

    avail = state["nodes"]
    # Quick tile-level AABB check
    bx0, by0 = float(mx_c.min()) - 40.0, float(my_c.min()) - 40.0
    bx1, by1 = float(mx_c.max()) + 40.0, float(my_c.max()) + 40.0
    cand_nodes = [
        nd for nd in avail
        if nd["aabb_3857"][3] >= bx0 and nd["aabb_3857"][0] <= bx1
        and nd["aabb_3857"][4] >= by0 and nd["aabb_3857"][1] <= by1
    ]
    if not cand_nodes:
        return fallback_meshes, None

    covered = np.zeros(len(items), dtype=bool)
    for nd in cand_nodes:
        ab = nd["aabb_3857"]
        covered |= (mx_c >= ab[0]) & (mx_c <= ab[3]) & (my_c >= ab[1]) & (my_c <= ab[4])

    if not covered.any():
        return fallback_meshes, None

    photo_items = [it for it, c in zip(items, covered) if c]
    fallback_items = [it for it, c in zip(items, covered) if not c]

    tile_tag = re.sub(r"[^A-Za-z0-9_]", "_", f"{tx}" if ty is None else f"{tx}_{ty}")
    h = hashlib.sha256()
    h.update(f"v{CACHE_VERSION}:{state['dz']:.4f}:{tile_tag}:{len(photo_items)}:{len(fallback_items)}".encode())
    for nd in sorted(cand_nodes, key=lambda n: n["node_index"]):
        h.update(f":{nd['node_index']}".encode())
    key16 = h.hexdigest()[:16]
    key8 = key16[:8]

    pho_cache_dir = os.path.join(cache_dir, "photobld") if cache_dir else None
    c_meta = os.path.join(pho_cache_dir, f"{key16}.json") if pho_cache_dir else None
    c_npz = os.path.join(pho_cache_dir, f"{key16}.npz") if pho_cache_dir else None

    if c_meta and c_npz and os.path.isfile(c_meta) and os.path.isfile(c_npz):
        try:
            with open(c_meta, encoding="utf-8") as f:
                meta = json.load(f)
            os.makedirs(out_dir, exist_ok=True)
            bld_faces = {}
            for a_idx, mat_name in enumerate(meta["mats"]):
                dds_name = f"bldpho_{tile_tag}_{a_idx}_{key8}.dds"
                c_dds = os.path.join(pho_cache_dir, f"{key16}_{a_idx}.dds")
                if not os.path.isfile(c_dds):
                    raise FileNotFoundError(c_dds)
                shutil.copyfile(c_dds, os.path.join(out_dir, dds_name))
                bld_faces[mat_name] = {"texture": f"{vfs_dir}/{dds_name}"}
            z = np.load(c_npz, allow_pickle=False)
            out_meshes = []
            for p_idx in range(meta["n_parts"]):
                mats_p = tuple(str(x) for x in z[f"mats_{p_idx}"])
                C_p = z[f"C_{p_idx}"] if f"C_{p_idx}" in z else None
                out_meshes.append((z[f"P_{p_idx}"], z[f"UV_{p_idx}"], z[f"T_{p_idx}"], z[f"M_{p_idx}"], mats_p, C_p))
            return out_meshes, (bld_faces or None)
        except Exception as e:
            log.debug("photobld cache read %s: %s", key16, e)

    # Rasterize photo_items footprints in tile-local (x0, y0) space at 0.25 m/px
    rings = [np.asarray(it[0].ring, dtype=np.float64) for it in photo_items if len(it[0].ring) >= 3]
    if not rings:
        return fallback_meshes, None

    all_pts = np.vstack(rings)
    buf_m = 2.2
    res = 0.25
    pad = buf_m + 2.0
    m_xmin, m_ymin = float(all_pts[:, 0].min() - pad), float(all_pts[:, 1].min() - pad)
    m_xmax, m_ymax = float(all_pts[:, 0].max() + pad), float(all_pts[:, 1].max() + pad)
    mw = max(8, int(math.ceil((m_xmax - m_xmin) / res)))
    mh = max(8, int(math.ceil((m_ymax - m_ymin) / res)))
    img = Image.new("L", (mw, mh), 0)
    draw = ImageDraw.Draw(img)
    for r in rings:
        pts = [((float(x) - m_xmin) / res, (float(y) - m_ymin) / res) for x, y in r]
        draw.polygon(pts, fill=1)
    mask = np.asarray(img, dtype=bool)
    rad_px = max(1, int(round(buf_m / res)))
    yy, xx = np.ogrid[-rad_px : rad_px + 1, -rad_px : rad_px + 1]
    mask = ndimage.binary_dilation(mask, structure=(xx * xx + yy * yy) <= (rad_px * rad_px + 0.5))

    root = state["root"]
    dz = state["dz"]
    geom_dir = os.path.join(root, "geom")
    tex_dir = os.path.join(root, "tex")

    raw_p3 = []
    raw_uv3 = []
    raw_tex = []
    tex_paths = {}

    for nd in cand_nodes:
        gpath = os.path.join(geom_dir, f"{nd['geom_resource']}.bin")
        tpath = os.path.join(tex_dir, f"{nd['tex_resource']}.jpg")
        with open(gpath, "rb") as f:
            pos_3857, uv_raw = _decode_i3s_buffer0(f.read(), nd["obb_center"])

        lo_v, la_v = _FROM_3857.transform(pos_3857[:, 0], pos_3857[:, 1])
        alt_v = pos_3857[:, 2] - dz
        e_v, n_v, u_v = frame.geodetic_to_enu(la_v, lo_v, alt_v)
        p_loc = np.column_stack((e_v - x0, n_v - y0, u_v))

        ntri = len(p_loc) // 3
        p3 = p_loc[: ntri * 3].reshape(ntri, 3, 3)
        uv3 = uv_raw[: ntri * 3].reshape(ntri, 3, 2)

        cent = p3.mean(axis=1)
        ix = np.floor((cent[:, 0] - m_xmin) / res).astype(np.int64)
        iy = np.floor((cent[:, 1] - m_ymin) / res).astype(np.int64)
        in_b = (ix >= 0) & (ix < mw) & (iy >= 0) & (iy < mh)
        hit = np.zeros(ntri, dtype=bool)
        hit[in_b] = mask[iy[in_b], ix[in_b]]
        if not hit.any():
            continue

        p3 = p3[hit]
        uv3 = uv3[hit]

        cent_h = p3.mean(axis=1)
        la_t, lo_t, _ = frame.enu_to_geodetic(cent_h[:, 0] + x0, cent_h[:, 1] + y0, np.zeros(len(cent_h)))
        gz_t = np.asarray(ground(la_t, lo_t), dtype=np.float64)
        above = p3[:, :, 2].max(axis=1) > (gz_t + 0.5)
        if not above.any():
            continue

        p3 = p3[above]
        uv3 = uv3[above]
        tex_id = nd["tex_resource"]
        tex_paths[tex_id] = tpath
        raw_p3.append(p3)
        raw_uv3.append(uv3)
        raw_tex.extend([tex_id] * len(p3))

    if not raw_p3:
        return fallback_meshes, None

    all_p3 = np.concatenate(raw_p3, axis=0)
    all_uv3 = np.concatenate(raw_uv3, axis=0)
    all_tex = np.array(raw_tex, dtype=object)

    keep = _filter_largest_components(all_p3, min_tris=20, min_area_frac=0.005)
    if not keep.any():
        return fallback_meshes, None
    all_p3 = all_p3[keep]
    all_uv3 = all_uv3[keep]
    all_tex = all_tex[keep]

    # Pack contributing textures into 1..2 4096x4096 BC1/DXT1 .dds atlases
    used_tex_ids = sorted(set(all_tex.tolist()))
    # Up to 16 textures per 4096x4096 atlas (2x2 @ 2048px if <=4, else 4x4 @ 1024px)
    chunk_size = 16
    atlas_groups = [used_tex_ids[i : i + chunk_size] for i in range(0, len(used_tex_ids), chunk_size)]
    # Cap at 2 atlases per tile (32 textures) just in case
    if len(atlas_groups) > 2:
        atlas_groups = atlas_groups[:2]
        allowed = set(t for g in atlas_groups for t in g)
        keep2 = np.array([t in allowed for t in all_tex], dtype=bool)
        all_p3 = all_p3[keep2]
        all_uv3 = all_uv3[keep2]
        all_tex = all_tex[keep2]

    atlas_mats = []
    bld_faces = {}
    tex_to_slot = {}
    uv_mapped = np.empty_like(all_uv3, dtype=np.float32)

    os.makedirs(out_dir, exist_ok=True)
    if pho_cache_dir:
        os.makedirs(pho_cache_dir, exist_ok=True)

    for a_idx, grp in enumerate(atlas_groups):
        grid_n = 2 if len(grp) <= 4 else 4
        cell_px = 4096 // grid_n
        atlas = np.zeros((4096, 4096, 3), dtype=np.uint8)
        mat_name = f"bne_pho_{tile_tag}_{a_idx}_{key8}"
        dds_name = f"bldpho_{tile_tag}_{a_idx}_{key8}.dds"
        dds_out = os.path.join(out_dir, dds_name)
        atlas_mats.append(mat_name)
        bld_faces[mat_name] = {"texture": f"{vfs_dir}/{dds_name}"}

        for slot_i, tex_id in enumerate(grp):
            r_i, c_i = divmod(slot_i, grid_n)
            im = Image.open(tex_paths[tex_id]).convert("RGB")
            if im.size != (cell_px, cell_px):
                im = im.resize((cell_px, cell_px), Image.Resampling.LANCZOS)
            arr = np.asarray(im, dtype=np.uint8)
            y0_px, x0_px = r_i * cell_px, c_i * cell_px
            atlas[y0_px : y0_px + cell_px, x0_px : x0_px + cell_px] = arr

            tex_to_slot[tex_id] = a_idx
            sel = all_tex == tex_id
            uv_sub = np.clip(all_uv3[sel], 0.001, 0.999)
            u_new = (c_i + uv_sub[:, :, 0]) / float(grid_n)
            v_img = (r_i + uv_sub[:, :, 1]) / float(grid_n)
            uv_mapped[sel, :, 0] = u_new
            uv_mapped[sel, :, 1] = 1.0 - v_img  # cdae.write flips V

        imagery.write_dds(dds_out, atlas)
        if pho_cache_dir:
            c_dds = os.path.join(pho_cache_dir, f"{key16}_{a_idx}.dds")
            tmp_dds = staging.tmp_for(c_dds)
            shutil.copyfile(dds_out, tmp_dds)
            staging.replace(tmp_dds, c_dds)

    mat_idx_arr = np.array([tex_to_slot[t] for t in all_tex], dtype=np.int64)
    photo_parts = _weld_and_split(all_p3, uv_mapped, mat_idx_arr, atlas_mats)

    # Append LoD2 fallback meshes for any uncovered buildings in the tile
    if fallback_items and len(photo_parts) < MAX_PARTS:
        import buildings as buildingsmod
        fb = buildingsmod.build_parts(fallback_items, with_lod=False)
        for m in fb:
            if len(photo_parts) >= MAX_PARTS:
                break
            photo_parts.append(m[:6])
    elif len(photo_parts) > MAX_PARTS:
        photo_parts = photo_parts[:MAX_PARTS]

    if pho_cache_dir and c_meta and c_npz:
        try:
            save_kw = {}
            for p_idx, m in enumerate(photo_parts):
                save_kw[f"P_{p_idx}"] = m[0]
                save_kw[f"UV_{p_idx}"] = m[1]
                save_kw[f"T_{p_idx}"] = m[2]
                save_kw[f"M_{p_idx}"] = m[3]
                save_kw[f"mats_{p_idx}"] = np.array(m[4])
                if m[5] is not None:
                    save_kw[f"C_{p_idx}"] = m[5]
            tmp_npz = staging.tmp_for(c_npz) + ".npz"
            np.savez(tmp_npz, **save_kw)
            staging.replace(tmp_npz, c_npz)
            tmp_meta = staging.tmp_for(c_meta)
            with open(tmp_meta, "w", encoding="utf-8") as f:
                json.dump({"mats": atlas_mats, "n_parts": len(photo_parts)}, f)
            staging.replace(tmp_meta, c_meta)
        except OSError as e:
            log.debug("photobld cache write %s: %s", key16, e)

    log.info(
        "photobld: %s (%d tris, %d parts, %d atlas(es), %d fallback bldgs)",
        tile_tag, len(all_p3), len(photo_parts), len(atlas_groups), len(fallback_items),
    )
    return photo_parts, (bld_faces or None)
