#!/usr/bin/env python3
"""Phase 2: Bake Vilnius_mesh_2022 I3S photogrammetry textures onto clean
BeamNG.Earth LoD2 building walls & roofs into per-tile texture atlases.

Usage:
    python tools_vilnius_bake.py --preview
"""
import argparse
import json
import math
import os
import sys
import time

import numpy as np
from PIL import Image, ImageDraw
from pyproj import Transformer
from scipy import ndimage

ROOT = r"K:\SteamLibrary\steamapps\common\BeamNG.drive.earth"
SERVER_DIR = os.path.join(ROOT, "BeamNG.Earth", "server")
I3S_DIR = os.path.join(ROOT, "data", "lithuania", "i3s_vilnius")
DEM_DIR = os.path.join(ROOT, "data", "lithuania", "terrarium")
LOD2_DIR = os.path.join(ROOT, "data", "lithuania", "lod2")
CACHE_DIR = os.path.join(ROOT, "cache")
PREVIEW_DIR = os.path.join(ROOT, "data", "lithuania", "facades_preview")

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import tools_vilnius_i3s as i3s_tool

WALL_MATS = {
    "bne_bld_facade", "bne_bld_shop", "bne_bld_office", "bne_bld_siding",
    "bne_bld_stucco", "bne_bld_panel", "bne_bld_metalwall", "bne_bld_stone",
    "bne_bld_marble", "bne_bld_brick", "bne_bld_lobby", "bne_bld_stone_rubble",
    "bne_bld_cinder", "bne_bld_glasshouse", "bne_bld_sky", "bne_bld_skywin",
}
ROOF_MATS = {
    "bne_bld_roof_flat", "bne_bld_roof_slate", "bne_bld_roof_shingle",
    "bne_bld_roof_metal", "bne_bld_roof_tiles", "bne_bld_roof_slate_round",
    "bne_bld_roof_slate_dark", "bne_bld_roof_wood",
}

TEST_TILES = [
    ("cathedral", 54.6859, 25.2877),
    ("naujamiestis", 54.6762, 25.2720),
    ("konstitucijos", 54.6957, 25.2777),
]


def load_i3s_for_box(spatial_index, cal, bx0, by0, bx1, by1, lat0, cx_3857, cy_3857):
    """Load cached I3S nodes overlapping EPSG:3857 box into isotropic physical meters
    centered at (cx_3857, cy_3857) with Z shifted by -dz_offset_m."""
    dz = float(cal.get("dz_offset_m", 0.0))
    cos_lat = math.cos(math.radians(lat0))
    geom_dir = os.path.join(I3S_DIR, "geom")
    tex_dir = os.path.join(I3S_DIR, "tex")

    hit = [n for n in spatial_index["nodes"] if i3s_tool.intersects_2d(n["aabb_3857"], (bx0, by0, bx1, by1))]
    chunks = []
    for nd in hit:
        gpath = os.path.join(geom_dir, f"{nd['geom_resource']}.bin")
        tpath = os.path.join(tex_dir, f"{nd['tex_resource']}.jpg")
        if not (os.path.isfile(gpath) and os.path.isfile(tpath)):
            continue
        with open(gpath, "rb") as f:
            pos, _norm, uv = i3s_tool.decode_i3s_geometry(f.read(), nd["obb_center"])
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


def extract_planar_patches(P, T, M, mats, bake_walls=True, bake_roofs=True):
    """Group coplanar adjacent wall/roof triangles into clean planar rectangular patches."""
    v0 = P[T[:, 0]]
    v1 = P[T[:, 1]]
    v2 = P[T[:, 2]]
    e1 = v1 - v0
    e2 = v2 - v0
    cross = np.cross(e1, e2)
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
        if not ((bake_walls and is_wall) or (bake_roofs and is_roof)):
            continue
        n = normals[ti]
        if n[2] < -0.45:
            continue
        kind = "wall" if abs(n[2]) < 0.55 else "roof"
        if kind == "wall" and not bake_walls:
            continue
        if kind == "roof" and not bake_roofs:
            continue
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
        umin_t = us.min(axis=1)
        umax_t = us.max(axis=1)
        vmin_t = vs.min(axis=1)
        vmax_t = vs.max(axis=1)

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


def bake_patch(patch, i3s_chunks, pw, ph):
    """Orthographically rasterize overlapping I3S triangles onto patch's (ph, pw) grid.
    Returns (rgb uint8 [ph, pw, 3], valid bool [ph, pw], coverage float)."""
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
        return rgb, valid, cov

    if not valid.all():
        _, indices = ndimage.distance_transform_edt(~valid, return_indices=True)
        miss = ~valid
        rgb[miss] = rgb[indices[0][miss], indices[1][miss]]

    f_rgb = rgb.astype(np.float32) / 255.0
    lifted = np.clip(np.power(f_rgb, 0.90) * 1.03, 0.0, 1.0)
    rgb = (lifted * 255.0 + 0.5).astype(np.uint8)
    return rgb, valid, cov


def pack_shelf(sizes, atlas_size, gutter=4):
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


def dilate_into_gutter(atlas, x, y, w, h, gutter=4):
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


def bake_tile_preview(name, center_lat, center_lon, spatial_index, cal, md, d_dem, atlas_size=2048):
    import buildings
    import geodesy
    import roads

    t0 = time.monotonic()
    h0 = float(d_dem.sample(np.array([center_lat]), np.array([center_lon]), 16)[0])
    dlat_half = 128.0 / 111320.0
    dlon_half = 128.0 / (111320.0 * math.cos(math.radians(center_lat)))
    frame = geodesy.EnuFrame(center_lat - dlat_half, center_lon - dlon_half, h0)
    x0, y0, _x1, _y1 = roads.tile_bbox(0, 0)

    def ground(la, lo):
        return d_dem.sample(la, lo, 16)

    items, _custom = buildings.road_tile_items(frame, 0, 0, md, ground, cache_dir=CACHE_DIR)
    meshes = buildings.build_parts(items, with_lod=False)
    if not meshes:
        print(f"[{name}] No buildings found in tile!", flush=True)
        return

    P_list, T_list, M_list = [], [], []
    v_off = 0
    mats = list(meshes[0][4])
    for m in meshes:
        P_list.append(np.asarray(m[0], dtype=np.float64))
        T_list.append(np.asarray(m[2], dtype=np.int64) + v_off)
        M_list.append(np.asarray(m[3], dtype=np.int64))
        v_off += len(m[0])
    P = np.vstack(P_list)
    T = np.vstack(T_list)
    M = np.concatenate(M_list)

    to_3857 = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
    cx_3857, cy_3857 = to_3857.transform(center_lon, center_lat)
    cos_lat = math.cos(math.radians(center_lat))

    la, lo, alt = frame.enu_to_geodetic(P[:, 0] + x0, P[:, 1] + y0, P[:, 2])
    mx, my = to_3857.transform(lo, la)
    P_phys = np.column_stack(((mx - cx_3857) * cos_lat, (my - cy_3857) * cos_lat, alt))

    bx0, by0 = float(mx.min()) - 15.0, float(my.min()) - 15.0
    bx1, by1 = float(mx.max()) + 15.0, float(my.max()) + 15.0
    i3s_chunks = load_i3s_for_box(spatial_index, cal, bx0, by0, bx1, by1, center_lat, cx_3857, cy_3857)
    print(f"\n[{name}] Buildings: {len(items)} | Mesh tris: {len(T):,} | I3S nodes loaded: {len(i3s_chunks)}", flush=True)

    patches = extract_planar_patches(P_phys, T, M, mats, bake_walls=True, bake_roofs=True)
    n_walls = sum(1 for p in patches if p["kind"] == "wall")
    n_roofs = sum(1 for p in patches if p["kind"] == "roof")
    total_area = sum(p["area"] for p in patches)
    print(f"  Planar patches: {len(patches)} ({n_walls} walls, {n_roofs} roofs) | total area: {total_area:,.0f} m^2", flush=True)

    target_px_area = 0.70 * atlas_size * atlas_size
    px_per_m = min(10.0, max(3.0, math.sqrt(target_px_area / max(1.0, total_area))))
    print(f"  Atlas: {atlas_size}x{atlas_size} | scale: {px_per_m:.2f} px/m ({100.0/px_per_m:.1f} cm/px)", flush=True)

    sizes = []
    for idx, p in enumerate(patches):
        pw = int(np.clip(round(p["w_m"] * px_per_m), 16, 512))
        ph = int(np.clip(round(p["h_m"] * px_per_m), 16, 512))
        sizes.append((idx, pw, ph))

    placed = pack_shelf(sizes, atlas_size, gutter=4)
    atlas = np.zeros((atlas_size, atlas_size, 3), dtype=np.uint8)

    baked_walls = baked_roofs = skipped_low_cov = 0
    samples = []
    for idx, (ax, ay, pw, ph) in placed.items():
        p = patches[idx]
        rgb, _valid, cov = bake_patch(p, i3s_chunks, pw, ph)
        if cov < 0.45:
            skipped_low_cov += 1
            continue
        atlas[ay : ay + ph, ax : ax + pw] = rgb
        dilate_into_gutter(atlas, ax, ay, pw, ph, gutter=4)
        if p["kind"] == "wall":
            baked_walls += 1
        else:
            baked_roofs += 1
        if len(samples) < 16 and p["area"] >= 35.0:
            samples.append((p["kind"], p["w_m"], p["h_m"], cov, rgb))

    os.makedirs(PREVIEW_DIR, exist_ok=True)
    atlas_path = os.path.join(PREVIEW_DIR, f"atlas_{name}.png")
    Image.fromarray(atlas, mode="RGB").save(atlas_path)

    cell_w, cell_h = 320, 240
    sheet = Image.new("RGB", (cell_w * 4, cell_h * 4), (24, 24, 28))
    draw = ImageDraw.Draw(sheet)
    for si, (kind, wm, hm, cov, srgb) in enumerate(samples[:16]):
        r, c = divmod(si, 4)
        im_s = Image.fromarray(srgb, mode="RGB")
        im_s.thumbnail((cell_w - 16, cell_h - 36), Image.Resampling.LANCZOS)
        ox = c * cell_w + (cell_w - im_s.width) // 2
        oy = r * cell_h + 26 + (cell_h - 34 - im_s.height) // 2
        sheet.paste(im_s, (ox, oy))
        draw.text((c * cell_w + 8, r * cell_h + 6), f"{kind} {wm:.1f}x{hm:.1f}m cov={cov*100:.0f}%", fill=(235, 235, 235))
    sheet_path = os.path.join(PREVIEW_DIR, f"samples_{name}.png")
    sheet.save(sheet_path)

    elapsed = time.monotonic() - t0
    print(f"  Baked: {baked_walls} walls + {baked_roofs} roofs | fallback (<45% cov): {skipped_low_cov} | unplaced: {len(patches) - len(placed)} | {elapsed:.1f}s", flush=True)
    print(f"  Saved: {atlas_path} & {sheet_path}", flush=True)


def main():
    ap = argparse.ArgumentParser(description="Phase 2 Vilnius I3S Facade & Roof Baker")
    ap.add_argument("--preview", action="store_true", help="Bake 3 preview tiles (Cathedral, Naujamiestis, Konstitucijos)")
    ap.add_argument("--atlas-size", type=int, default=2048)
    args = ap.parse_args()

    os.environ["BNE_LOCAL_DEM_DIR"] = DEM_DIR
    os.environ["BNE_LOD2_DIR"] = LOD2_DIR

    import dem
    import lod2roofs
    import mapdata

    with open(os.path.join(I3S_DIR, "spatial_index.json"), encoding="utf-8") as f:
        spatial_index = json.load(f)
    with open(os.path.join(I3S_DIR, "calibration.json"), encoding="utf-8") as f:
        cal = json.load(f)

    d_dem = dem.Dem(CACHE_DIR)
    md = mapdata.MapData(CACHE_DIR)
    if getattr(md, "lod2_roofs", None) is None and lod2roofs.ON:
        md.lod2_roofs = lod2roofs.Source(CACHE_DIR, md.fetcher)

    if args.preview:
        for name, lat, lon in TEST_TILES:
            bake_tile_preview(name, lat, lon, spatial_index, cal, md, d_dem, atlas_size=args.atlas_size)


if __name__ == "__main__":
    main()
