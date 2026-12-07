"""Runtime/cached baking of Vilnius I3S photogrammetry facades & roofs onto
BeamNG.Earth LoD2 building meshes (activated by BNE_FACADE_I3S_DIR).
"""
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
from PIL import Image
from pyproj import Transformer
from scipy import ndimage

import imagery
import staging

log = logging.getLogger("earthd.facadebake")

ENV_DIR = "BNE_FACADE_I3S_DIR"
MAX_VERTS_16BIT = 65000
CACHE_VERSION = 2

WALL_MATS = frozenset({
    "bne_bld_facade", "bne_bld_shop", "bne_bld_office", "bne_bld_siding",
    "bne_bld_stucco", "bne_bld_panel", "bne_bld_metalwall", "bne_bld_stone",
    "bne_bld_marble", "bne_bld_brick", "bne_bld_lobby", "bne_bld_stone_rubble",
    "bne_bld_cinder", "bne_bld_glasshouse", "bne_bld_sky", "bne_bld_skywin",
})
ROOF_MATS = frozenset({
    "bne_bld_roof_flat", "bne_bld_roof_slate", "bne_bld_roof_shingle",
    "bne_bld_roof_metal", "bne_bld_roof_tiles", "bne_bld_roof_slate_round",
    "bne_bld_roof_slate_dark", "bne_bld_roof_wood",
})

_LOCK = threading.Lock()
_STATE = None
_TO_3857 = None


def enabled():
    return bool(os.environ.get(ENV_DIR, "").strip())


def _get_state():
    global _STATE, _TO_3857
    with _LOCK:
        if _STATE is not None:
            return _STATE
        root = os.environ.get(ENV_DIR, "").strip()
        if not root:
            return None
        idx_path = os.path.join(root, "spatial_index.json")
        cal_path = os.path.join(root, "calibration.json")
        if not (os.path.isfile(idx_path) and os.path.isfile(cal_path)):
            log.warning("facadebake: missing spatial_index.json or calibration.json in %s", root)
            _STATE = False
            return None
        with open(idx_path, encoding="utf-8") as f:
            spatial_index = json.load(f)
        with open(cal_path, encoding="utf-8") as f:
            cal = json.load(f)
        _TO_3857 = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
        _STATE = {
            "root": root,
            "nodes": spatial_index["nodes"],
            "dz": float(cal.get("dz_offset_m", 0.0)),
        }
        return _STATE


def _intersects_2d(aabb, box_2d):
    return (
        aabb[3] >= box_2d[0] and aabb[0] <= box_2d[2]
        and aabb[4] >= box_2d[1] and aabb[1] <= box_2d[3]
    )


def _decode_i3s_geometry(raw_bytes, obb_center):
    vc, fc = struct.unpack_from("<II", raw_bytes, 0)
    expected = 8 + vc * 32 + fc * 16
    if len(raw_bytes) != expected:
        raise ValueError(f"Unexpected Buffer 0 length {len(raw_bytes)} != {expected}")
    pos_off = 8
    norm_off = pos_off + vc * 12
    uv_off = norm_off + vc * 12
    pos = np.frombuffer(raw_bytes, dtype="<f4", count=vc * 3, offset=pos_off).reshape(vc, 3).astype(np.float64)
    uv = np.frombuffer(raw_bytes, dtype="<f4", count=vc * 2, offset=uv_off).reshape(vc, 2).astype(np.float32)
    pos[:, 0] += float(obb_center[0])
    pos[:, 1] += float(obb_center[1])
    pos[:, 2] += float(obb_center[2])
    return pos, uv


def _load_i3s_for_box(state, bx0, by0, bx1, by1, lat0, cx_3857, cy_3857):
    root = state["root"]
    dz = state["dz"]
    cos_lat = math.cos(math.radians(lat0))
    geom_dir = os.path.join(root, "geom")
    tex_dir = os.path.join(root, "tex")

    chunks = []
    for nd in state["nodes"]:
        if not _intersects_2d(nd["aabb_3857"], (bx0, by0, bx1, by1)):
            continue
        gpath = os.path.join(geom_dir, f"{nd['geom_resource']}.bin")
        tpath = os.path.join(tex_dir, f"{nd['tex_resource']}.jpg")
        if not (os.path.isfile(gpath) and os.path.isfile(tpath)):
            continue
        with open(gpath, "rb") as f:
            pos, uv = _decode_i3s_geometry(f.read(), nd["obb_center"])
        tex = np.asarray(Image.open(tpath).convert("RGB"))

        px = (pos[:, 0] - cx_3857) * cos_lat
        py = (pos[:, 1] - cy_3857) * cos_lat
        pz = pos[:, 2] - dz
        p_phys = np.column_stack((px, py, pz)).astype(np.float32)

        ntri = len(p_phys) // 3
        p3 = p_phys[: ntri * 3].reshape(ntri, 3, 3)
        uv3 = uv[: ntri * 3].reshape(ntri, 3, 2)

        e1 = p3[:, 1] - p3[:, 0]
        e2 = p3[:, 2] - p3[:, 0]
        fn = np.cross(e1, e2)
        flen = np.linalg.norm(fn, axis=1, keepdims=True)
        ok = flen[:, 0] > 1e-6
        p3 = p3[ok]
        uv3 = uv3[ok]
        fn = (fn[ok] / flen[ok]).astype(np.float32)

        t_min = p3.min(axis=1)
        t_max = p3.max(axis=1)
        chunks.append({
            "p3": p3,
            "uv3": uv3,
            "fn": fn,
            "t_min": t_min,
            "t_max": t_max,
            "aabb_min": t_min.min(axis=0),
            "aabb_max": t_max.max(axis=0),
            "tex": tex,
        })
    return chunks


def _extract_planar_patches(P, T, M, mats):
    v0 = P[T[:, 0]]
    v1 = P[T[:, 1]]
    v2 = P[T[:, 2]]
    cross = np.cross(v1 - v0, v2 - v0)
    areas = 0.5 * np.linalg.norm(cross, axis=1)
    valid_tri = areas > 0.02
    normals = np.zeros_like(cross, dtype=np.float64)
    normals[valid_tri] = cross[valid_tri] / (2.0 * areas[valid_tri, None])

    mat_names = [mats[int(mi)] for mi in M]
    clusters = {}
    for ti in range(len(T)):
        if not valid_tri[ti]:
            continue
        mname = mat_names[ti]
        is_wall = mname in WALL_MATS
        is_roof = mname in ROOF_MATS
        if not (is_wall or is_roof):
            continue
        n = normals[ti]
        if n[2] < -0.45:
            continue
        kind = "wall" if abs(n[2]) < 0.55 else "roof"
        d = float(np.dot(n, v0[ti]))
        key = (kind, round(float(n[0]), 2), round(float(n[1]), 2), round(float(n[2]), 2), round(d * 2.0) / 2.0)
        clusters.setdefault(key, []).append(ti)

    patches = []
    for (kind, *_), tri_indices in clusters.items():
        tri_arr = np.asarray(tri_indices, dtype=np.int64)
        w = areas[tri_arr]
        n = (normals[tri_arr] * w[:, None]).sum(axis=0)
        nlen = np.linalg.norm(n)
        if nlen < 1e-6:
            continue
        n /= nlen

        if kind == "wall":
            v_ax = np.array([0.0, 0.0, 1.0], dtype=np.float64)
            u_ax = np.cross(v_ax, n)
            ulen = np.linalg.norm(u_ax)
            if ulen < 1e-6:
                continue
            u_ax /= ulen
            v_ax = np.cross(n, u_ax)
        else:
            ref = np.array([1.0, 0.0, 0.0], dtype=np.float64) if abs(n[0]) < 0.9 else np.array([0.0, 1.0, 0.0], dtype=np.float64)
            u_ax = np.cross(ref, n)
            u_ax /= np.linalg.norm(u_ax)
            v_ax = np.cross(n, u_ax)

        pts = P[T[tri_arr]]
        us = pts @ u_ax
        vs = pts @ v_ax
        umin_t, umax_t = us.min(axis=1), us.max(axis=1)
        vmin_t, vmax_t = vs.min(axis=1), vs.max(axis=1)

        k = len(tri_arr)
        parent = list(range(k))

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        margin = 0.6
        for i in range(k):
            for j in range(i + 1, k):
                if (umax_t[i] + margin >= umin_t[j] and umin_t[i] - margin <= umax_t[j]
                        and vmax_t[i] + margin >= vmin_t[j] and vmin_t[i] - margin <= vmax_t[j]):
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[ri] = rj

        comps = {}
        for i in range(k):
            comps.setdefault(find(i), []).append(i)

        for comp_local in comps.values():
            comp_tris = tri_arr[comp_local]
            comp_area = float(areas[comp_tris].sum())
            c_pts = P[T[comp_tris]]
            c_u = c_pts @ u_ax
            c_v = c_pts @ v_ax
            u0, u1 = float(c_u.min()), float(c_u.max())
            v0_p, v1_p = float(c_v.min()), float(c_v.max())
            w_m = u1 - u0
            h_m = v1_p - v0_p
            if w_m < 1.2 or h_m < 1.2 or comp_area < 3.0:
                continue
            d_mean = float(np.mean(c_pts.reshape(-1, 3) @ n))
            p0 = u0 * u_ax + v0_p * v_ax + d_mean * n
            patches.append({
                "kind": kind,
                "tris": comp_tris,
                "area": comp_area,
                "n": n,
                "u_ax": u_ax,
                "v_ax": v_ax,
                "p0": p0,
                "u0": u0,
                "v0": v0_p,
                "w_m": w_m,
                "h_m": h_m,
                "aabb_min": c_pts.reshape(-1, 3).min(axis=0),
                "aabb_max": c_pts.reshape(-1, 3).max(axis=0),
            })

    patches.sort(key=lambda p: -p["area"])
    return patches


def _bake_patch(patch, i3s_chunks, pw, ph):
    n = patch["n"].astype(np.float32)
    u_ax = patch["u_ax"].astype(np.float32)
    v_ax = patch["v_ax"].astype(np.float32)
    p0 = patch["p0"].astype(np.float32)
    w_m = float(patch["w_m"])
    h_m = float(patch["h_m"])
    is_wall = (patch["kind"] == "wall")

    slab_in = -3.2
    slab_out = 3.2 if is_wall else 4.5
    min_dot = 0.30 if is_wall else 0.35

    pad = 4.5
    bmin = patch["aabb_min"] - pad
    bmax = patch["aabb_max"] + pad

    rgb = np.zeros((ph, pw, 3), dtype=np.uint8)
    valid = np.zeros((ph, pw), dtype=bool)
    best_score = np.full((ph, pw), 1e9 if is_wall else -1e9, dtype=np.float32)
    best_d = np.zeros((ph, pw), dtype=np.float32)

    sx_scale = pw / w_m
    sy_scale = ph / h_m

    for ch in i3s_chunks:
        if np.any(ch["aabb_max"] < bmin) or np.any(ch["aabb_min"] > bmax):
            continue
        dot = ch["fn"] @ n
        keep = (
            (dot > min_dot)
            & (ch["t_max"][:, 0] >= bmin[0]) & (ch["t_min"][:, 0] <= bmax[0])
            & (ch["t_max"][:, 1] >= bmin[1]) & (ch["t_min"][:, 1] <= bmax[1])
            & (ch["t_max"][:, 2] >= bmin[2]) & (ch["t_min"][:, 2] <= bmax[2])
        )
        if not keep.any():
            continue

        p3 = ch["p3"][keep]
        uv3 = ch["uv3"][keep]
        tex = ch["tex"]
        th, tw = tex.shape[:2]

        rel = p3 - p0[None, None, :]
        lu = np.einsum("ijk,k->ij", rel, u_ax)
        lv = np.einsum("ijk,k->ij", rel, v_ax)
        ld = np.einsum("ijk,k->ij", rel, n)

        in_slab = (
            (ld.max(axis=1) >= slab_in) & (ld.min(axis=1) <= slab_out)
            & (lu.max(axis=1) >= 0.0) & (lu.min(axis=1) <= w_m)
            & (lv.max(axis=1) >= 0.0) & (lv.min(axis=1) <= h_m)
        )
        if not in_slab.any():
            continue

        lu = lu[in_slab] * sx_scale
        lv = (h_m - lv[in_slab]) * sy_scale
        ld = ld[in_slab]
        uv3 = uv3[in_slab]

        for i in range(len(lu)):
            x0, x1, x2 = lu[i]
            y0, y1, y2 = lv[i]
            area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
            if abs(area) < 0.02:
                continue
            cmin = max(0, int(math.floor(min(x0, x1, x2))))
            cmax = min(pw - 1, int(math.ceil(max(x0, x1, x2))))
            rmin = max(0, int(math.floor(min(y0, y1, y2))))
            rmax = min(ph - 1, int(math.ceil(max(y0, y1, y2))))
            if cmin > cmax or rmin > rmax:
                continue

            cs = np.arange(cmin, cmax + 1, dtype=np.float32) + 0.5
            rs = np.arange(rmin, rmax + 1, dtype=np.float32) + 0.5
            gc, gr = np.meshgrid(cs, rs)

            inv_a = 1.0 / area
            w0 = ((x1 - gc) * (y2 - gr) - (x2 - gc) * (y1 - gr)) * inv_a
            w1 = ((x2 - gc) * (y0 - gr) - (x0 - gc) * (y2 - gr)) * inv_a
            w2 = 1.0 - w0 - w1
            inside = (w0 >= -1e-3) & (w1 >= -1e-3) & (w2 >= -1e-3)
            if not inside.any():
                continue

            d_vals = w0[inside] * ld[i, 0] + w1[inside] * ld[i, 1] + w2[inside] * ld[i, 2]
            ok_d = (d_vals >= slab_in) & (d_vals <= slab_out)
            if not ok_d.any():
                continue

            nz_r, nz_c = np.nonzero(inside)
            rr_idx = nz_r[ok_d] + rmin
            cc_idx = nz_c[ok_d] + cmin
            d_ok = d_vals[ok_d]

            if is_wall:
                score = np.abs(d_ok)
                better = score < best_score[rr_idx, cc_idx]
            else:
                score = d_ok
                better = score > best_score[rr_idx, cc_idx]

            if not better.any():
                continue

            rr_f = rr_idx[better]
            cc_f = cc_idx[better]
            best_score[rr_f, cc_f] = score[better]
            best_d[rr_f, cc_f] = d_ok[better]
            valid[rr_f, cc_f] = True

            w0_f = w0[inside][ok_d][better]
            w1_f = w1[inside][ok_d][better]
            w2_f = w2[inside][ok_d][better]
            u_vals = w0_f * uv3[i, 0, 0] + w1_f * uv3[i, 1, 0] + w2_f * uv3[i, 2, 0]
            v_vals = w0_f * uv3[i, 0, 1] + w1_f * uv3[i, 1, 1] + w2_f * uv3[i, 2, 1]
            tu = np.clip((u_vals * (tw - 1)).astype(np.int32), 0, tw - 1)
            tv = np.clip((v_vals * (th - 1)).astype(np.int32), 0, th - 1)
            rgb[rr_f, cc_f] = tex[tv, tu]

    if is_wall and valid.any():
        r_ch = rgb[:, :, 0].astype(np.int16)
        g_ch = rgb[:, :, 1].astype(np.int16)
        b_ch = rgb[:, :, 2].astype(np.int16)
        low_rows = np.arange(ph)[:, None] >= int(ph * 0.45)
        foliage = valid & low_rows & (best_d > 1.0) & (g_ch > r_ch + 16) & (g_ch > b_ch + 16)
        valid[foliage] = False

    cov = float(valid.mean())
    if cov < 0.45:
        return None, cov

    if not valid.all():
        _, indices = ndimage.distance_transform_edt(~valid, return_indices=True)
        miss = ~valid
        rgb[miss] = rgb[indices[0][miss], indices[1][miss]]

    f_rgb = rgb.astype(np.float32) / 255.0
    lifted = np.clip(np.power(f_rgb, 0.90) * 1.03, 0.0, 1.0)
    rgb = (lifted * 255.0 + 0.5).astype(np.uint8)
    return rgb, cov


def _pack_shelf(sizes, atlas_size, gutter=4):
    order = sorted(sizes, key=lambda item: (-item[2], -item[1]))
    placed = {}
    x = gutter
    y = gutter
    row_h = 0
    for idx, w, h in order:
        if x + w + gutter > atlas_size:
            x = gutter
            y += row_h + gutter * 2
            row_h = 0
        if y + h + gutter > atlas_size:
            continue
        placed[idx] = (x, y, w, h)
        x += w + gutter * 2
        row_h = max(row_h, h)
    return placed


def _dilate_into_gutter(atlas, x, y, w, h, gutter=4):
    asize = atlas.shape[0]
    patch = atlas[y : y + h, x : x + w]
    for g in range(1, gutter + 1):
        if y - g >= 0:
            atlas[y - g, x : x + w] = patch[0, :]
        if y + h - 1 + g < asize:
            atlas[y + h - 1 + g, x : x + w] = patch[-1, :]
        if x - g >= 0:
            atlas[y : y + h, x - g] = patch[:, 0]
        if x + w - 1 + g < asize:
            atlas[y : y + h, x + w - 1 + g] = patch[:, -1]
    y0, y1 = max(0, y - gutter), min(asize, y + h + gutter)
    x0, x1 = max(0, x - gutter), min(asize, x + w + gutter)
    atlas[y0:y, x0:x] = patch[0, 0]
    atlas[y0:y, x + w : x1] = patch[0, -1]
    atlas[y + h : y1, x0:x] = patch[-1, 0]
    atlas[y + h : y1, x + w : x1] = patch[-1, -1]


def _remap_mesh(P, P_phys, UV, T, M, mats, C, placed_patches, atlas_size, mat_name):
    """Rebuild mesh arrays assigning baked patches to mat_name while preserving
    unbaked triangles and keeping vertex count <= MAX_VERTS_16BIT.
    P_phys is used for UV projection; original ENU P is kept for output positions."""
    baked_tri_mask = np.zeros(len(T), dtype=bool)
    app_P, app_UV, app_T, app_C = [], [], [], []
    cur_v = len(P)

    for patch, _rgb, (ax, ay, pw, ph) in placed_patches:
        tris = patch["tris"]
        n_new_v = len(tris) * 3
        if cur_v + n_new_v > MAX_VERTS_16BIT:
            break
        baked_tri_mask[tris] = True

        tri_pts_enu = P[T[tris]]
        tri_pts_phys = P_phys[T[tris]]
        rel = tri_pts_phys - patch["p0"][None, None, :]
        u_loc = np.einsum("ijk,k->ij", rel, patch["u_ax"])
        v_loc = np.einsum("ijk,k->ij", rel, patch["v_ax"])

        uu = (ax + np.clip(u_loc / patch["w_m"], 0.0, 1.0) * pw) / atlas_size
        vv = 1.0 - (ay + np.clip(1.0 - v_loc / patch["h_m"], 0.0, 1.0) * ph) / atlas_size

        app_P.append(tri_pts_enu.reshape(-1, 3))
        app_UV.append(np.column_stack((uu.ravel(), vv.ravel())))
        new_indices = np.arange(cur_v, cur_v + n_new_v, dtype=np.int64).reshape(-1, 3)
        app_T.append(new_indices)
        if C is not None:
            app_C.append(np.full((n_new_v, 4), 255, dtype=C.dtype))
        cur_v += n_new_v

    if not app_T:
        return None

    unbaked = ~baked_tri_mask
    T_keep = T[unbaked]
    M_keep = M[unbaked]

    # Compact unused original vertices so vertex budget stays tight
    used_orig = np.unique(T_keep.ravel())
    remap_orig = np.full(len(P), -1, dtype=np.int64)
    remap_orig[used_orig] = np.arange(len(used_orig), dtype=np.int64)
    T_keep_c = remap_orig[T_keep]
    shift = len(P) - len(used_orig)

    P_out = np.vstack([P[used_orig]] + app_P)
    UV_out = np.vstack([UV[used_orig]] + app_UV)
    T_baked = np.vstack(app_T) - shift
    T_out = np.vstack([T_keep_c, T_baked])

    new_mi = len(mats)
    mats_out = tuple(mats) + (mat_name,)
    M_out = np.concatenate([M_keep, np.full(len(T_baked), new_mi, dtype=M.dtype)])

    if C is not None:
        C_out = np.vstack([C[used_orig]] + app_C)
    else:
        C_out = None

    return P_out, UV_out, T_out, M_out, mats_out, C_out


def apply(frame, x0, y0, meshes, out_dir, vfs_dir, tx, ty, cache_dir=None):
    """Apply Vilnius I3S baked facade & roof textures to matching building mesh parts.
    Returns (updated_meshes, bld_faces_dict_or_None)."""
    state = _get_state()
    if not state or not meshes:
        return meshes, None

    # Quick tile bbox check against cached I3S nodes in EPSG:3857
    import roads
    tx0, ty0, tx1, ty1 = roads.tile_bbox(tx, ty)
    la_c, lo_c, _ = frame.enu_to_geodetic(
        np.array([tx0, tx1, tx0, tx1]),
        np.array([ty0, ty0, ty1, ty1]),
        np.zeros(4),
    )
    mx_c, my_c = _TO_3857.transform(lo_c, la_c)
    box_3857 = (float(mx_c.min()) - 25.0, float(my_c.min()) - 25.0,
                float(mx_c.max()) + 25.0, float(my_c.max()) + 25.0)
    if not any(_intersects_2d(nd["aabb_3857"], box_3857) for nd in state["nodes"]):
        return meshes, None

    clat, clon, _ = frame.enu_to_geodetic((tx0 + tx1) * 0.5, (ty0 + ty1) * 0.5, 0.0)
    cx_3857, cy_3857 = _TO_3857.transform(clon, clat)
    cos_lat = math.cos(math.radians(clat))

    i3s_chunks = None
    out_meshes = []
    bld_faces = {}
    facade_cache_dir = os.path.join(cache_dir, "facades") if cache_dir else None

    for k, mesh in enumerate(meshes):
        lite = mesh[6] if len(mesh) > 6 else None
        P = np.asarray(mesh[0], dtype=np.float64)
        UV = np.asarray(mesh[1], dtype=np.float64)
        T = np.asarray(mesh[2], dtype=np.int64)
        M = np.asarray(mesh[3], dtype=np.int64)
        mats = mesh[4]
        C = np.asarray(mesh[5]) if len(mesh) > 5 and mesh[5] is not None else None

        # Deterministic cache key
        h = hashlib.sha256()
        h.update(f"v{CACHE_VERSION}:{state['dz']:.4f}:{clat:.5f}:{clon:.5f}".encode())
        h.update(np.round(P, 2).tobytes())
        h.update(T.tobytes())
        h.update(M.tobytes())
        key16 = h.hexdigest()[:16]
        tile_tag = re.sub(r"[^A-Za-z0-9_]", "_", f"{tx}" if ty is None else f"{tx}_{ty}")
        mat_name = f"bne_fac_{tile_tag}_{k}_{key16[:8]}"
        dds_name = f"bldfac_{tile_tag}_{k}_{key16[:8]}.dds"
        dds_out = os.path.join(out_dir, dds_name)

        c_dds = os.path.join(facade_cache_dir, f"{key16}.dds") if facade_cache_dir else None
        c_npz = os.path.join(facade_cache_dir, f"{key16}.npz") if facade_cache_dir else None

        if c_dds and c_npz and os.path.isfile(c_dds) and os.path.isfile(c_npz):
            try:
                os.makedirs(out_dir, exist_ok=True)
                shutil.copyfile(c_dds, dds_out)
                z = np.load(c_npz, allow_pickle=False)
                C_c = z["C"] if "C" in z else None
                mats_c = tuple(str(x) for x in z["mats"])
                new_m = (z["P"], z["UV"], z["T"], z["M"], mats_c, C_c)
                out_meshes.append(new_m + (lite,) if len(mesh) > 6 else new_m)
                bld_faces[mat_name] = {"texture": f"{vfs_dir}/{dds_name}"}
                continue
            except Exception as e:
                log.debug("facadebake cache read %s: %s", key16, e)

        # Convert mesh vertices to isotropic physical meters centered at (cx_3857, cy_3857)
        la, lo, alt = frame.enu_to_geodetic(P[:, 0] + x0, P[:, 1] + y0, P[:, 2])
        mx, my = _TO_3857.transform(lo, la)
        P_phys = np.column_stack(((mx - cx_3857) * cos_lat, (my - cy_3857) * cos_lat, alt))

        patches = _extract_planar_patches(P_phys, T, M, mats)
        if not patches:
            out_meshes.append(mesh)
            continue

        if i3s_chunks is None:
            i3s_chunks = _load_i3s_for_box(state, *box_3857, clat, cx_3857, cy_3857)
        if not i3s_chunks:
            out_meshes.append(mesh)
            continue

        total_area = sum(p["area"] for p in patches)
        atlas_size = 2048 if total_area <= 30000.0 else 4096
        px_per_m = min(10.0, max(4.0, math.sqrt(0.72 * atlas_size * atlas_size / max(1.0, total_area))))

        # Bake first, then pack ONLY accepted (>=45% cov) patches so zero atlas space is wasted
        baked_list = []
        sizes = []
        for idx, p in enumerate(patches):
            pw = int(np.clip(round(p["w_m"] * px_per_m), 16, 512))
            ph = int(np.clip(round(p["h_m"] * px_per_m), 16, 512))
            rgb, cov = _bake_patch(p, i3s_chunks, pw, ph)
            if rgb is not None:
                b_idx = len(baked_list)
                baked_list.append((p, rgb, pw, ph))
                sizes.append((b_idx, pw, ph))

        if not sizes:
            out_meshes.append(mesh)
            continue

        placed = _pack_shelf(sizes, atlas_size, gutter=4)
        if not placed:
            out_meshes.append(mesh)
            continue

        atlas = np.zeros((atlas_size, atlas_size, 3), dtype=np.uint8)
        placed_patches = []
        for b_idx, (ax, ay, pw, ph) in placed.items():
            p, rgb, _, _ = baked_list[b_idx]
            atlas[ay : ay + ph, ax : ax + pw] = rgb
            _dilate_into_gutter(atlas, ax, ay, pw, ph, gutter=4)
            placed_patches.append((p, rgb, (ax, ay, pw, ph)))

        remapped = _remap_mesh(P, P_phys, UV, T, M, mats, C, placed_patches, atlas_size, mat_name)
        if remapped is None:
            out_meshes.append(mesh)
            continue

        os.makedirs(out_dir, exist_ok=True)
        imagery.write_dds(dds_out, atlas)
        P_new, UV_new, T_new, M_new, mats_new, C_new = remapped

        if c_dds and c_npz:
            try:
                os.makedirs(facade_cache_dir, exist_ok=True)
                tmp_dds = staging.tmp_for(c_dds)
                shutil.copyfile(dds_out, tmp_dds)
                staging.replace(tmp_dds, c_dds)
                tmp_npz = staging.tmp_for(c_npz) + ".npz"
                save_kw = dict(P=P_new, UV=UV_new, T=T_new, M=M_new, mats=np.array(mats_new))
                if C_new is not None:
                    save_kw["C"] = C_new
                np.savez(tmp_npz, **save_kw)
                staging.replace(tmp_npz, c_npz)
            except OSError as e:
                log.debug("facadebake cache write %s: %s", key16, e)

        out_meshes.append((P_new, UV_new, T_new, M_new, mats_new, C_new) + ((lite,) if len(mesh) > 6 else ()))
        bld_faces[mat_name] = {"texture": f"{vfs_dir}/{dds_name}"}
        log.info("facadebake: %s %s (%d patches, %dx%d)", tx, ty, len(placed_patches), atlas_size, atlas_size)

    return out_meshes, (bld_faces or None)
