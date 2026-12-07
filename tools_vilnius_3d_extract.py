"""Extract true 3D photogrammetry .glb meshes for iconic Vilnius landmarks
from Vilnius_mesh_2022 (I3S) and register them in BeamNG.Earth's local_models.json.
"""
import collections
import json
import math
import os
import struct
import sys

import numpy as np
from PIL import Image, ImageDraw
from pyproj import Transformer
from scipy import ndimage

ROOT = r"K:\SteamLibrary\steamapps\common\BeamNG.drive.earth"
SERVER_DIR = os.path.join(ROOT, "BeamNG.Earth", "server")
I3S_DIR = os.path.join(ROOT, "data", "lithuania", "i3s_vilnius")
DEM_DIR = os.path.join(ROOT, "data", "lithuania", "terrarium")
CACHE_DIR = os.path.join(ROOT, "BeamNG.Earth", "cache")
THREEDMR_CACHE = r"K:\SteamLibrary\steamapps\common\beamNG.drive.mods\current\temp\beamngEarth\threedmr_cache"
PREVIEW_PATH = os.path.join(ROOT, "data", "lithuania", "facades_preview", "3d_extract_preview.png")

os.environ.setdefault("BNE_LOCAL_DEM_DIR", DEM_DIR)
sys.path.insert(0, SERVER_DIR)

import buildings
import dem
import geodesy
import mapdata
import roads

# (id_stem, title, seed_lat, seed_lon, buffer_m, merge_touching, min_z_above_dem)
LANDMARKS = [
    ("vilnius_cathedral", "Vilnius Cathedral", 54.685889, 25.287868, 2.5, True, 0.5),
    ("vilnius_bell_tower", "Cathedral Bell Tower", 54.685699, 25.286699, 2.2, True, 0.5),
    ("vilnius_grand_dukes_palace", "Palace of the Grand Dukes", 54.686050, 25.289250, 3.0, True, 0.6),
    ("vilnius_europa_tower", "Europa Tower", 54.696433, 25.277942, 3.0, False, 0.8),
    ("vilnius_municipality", "Vilnius Municipality", 54.696435, 25.275963, 3.0, True, 0.8),
    ("vilnius_radisson_blu", "Radisson Blu Hotel Lietuva", 54.695574, 25.275500, 3.0, True, 0.8),
    ("vilnius_swedbank", "Swedbank Konstitucijos Tower", 54.694506, 25.278115, 3.0, True, 0.8),
]


def point_in_poly(x, y, poly):
    """Ray-casting point-in-polygon for a single (x, y) and (N, 2) array."""
    n = len(poly)
    inside = False
    px, py = poly[:, 0], poly[:, 1]
    j = n - 1
    for i in range(n):
        xi, yi = px[i], py[i]
        xj, yj = px[j], py[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-18) + xi):
            inside = not inside
        j = i
    return inside


def select_landmark_rings(rings, merge_touching):
    """Pick the OSM/Overture footprint(s) belonging to the landmark at local (0, 0)."""
    if not rings:
        return []

    def poly_area(r):
        x, y = r[:, 0], r[:, 1]
        return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))

    # 1. Largest ring containing (0, 0)
    containing = [i for i, r in enumerate(rings) if point_in_poly(0.0, 0.0, r)]
    if containing:
        primary_idx = max(containing, key=lambda i: poly_area(rings[i]))
    else:
        primary_idx = None
        best_d = 15.0
        for i, r in enumerate(rings):
            d = float(np.min(np.hypot(r[:, 0], r[:, 1])))
            if d < best_d:
                best_d = d
                primary_idx = i

    if primary_idx is None:
        return []

    selected = [primary_idx]
    if merge_touching:
        changed = True
        while changed:
            changed = False
            sel_pts = np.vstack([rings[i] for i in selected])
            s_xmin, s_ymin = sel_pts.min(axis=0) - 2.0
            s_xmax, s_ymax = sel_pts.max(axis=0) + 2.0
            for i, r in enumerate(rings):
                if i in selected:
                    continue
                if r[:, 0].max() < s_xmin or r[:, 0].min() > s_xmax or r[:, 1].max() < s_ymin or r[:, 1].min() > s_ymax:
                    continue
                d2 = ((r[:, None, :] - sel_pts[None, :, :]) ** 2).sum(axis=2)
                if float(np.sqrt(d2.min())) <= 2.0:
                    # Guard against swallowing a huge unrelated complex
                    cand_pts = np.vstack([sel_pts, r])
                    if max(float(np.ptp(cand_pts[:, 0])), float(np.ptp(cand_pts[:, 1]))) > 140.0:
                        continue
                    selected.append(i)
                    changed = True

    return [rings[i] for i in selected]


def build_footprint_mask(rings, buffer_m, res=0.25):
    """Rasterize and dilate polygon rings into a 2D boolean mask."""
    all_pts = np.vstack(rings)
    pad = buffer_m + 2.0
    xmin, ymin = float(all_pts[:, 0].min() - pad), float(all_pts[:, 1].min() - pad)
    xmax, ymax = float(all_pts[:, 0].max() + pad), float(all_pts[:, 1].max() + pad)
    w = max(8, int(math.ceil((xmax - xmin) / res)))
    h = max(8, int(math.ceil((ymax - ymin) / res)))
    img = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(img)
    for r in rings:
        pts = [((float(x) - xmin) / res, (float(y) - ymin) / res) for x, y in r]
        draw.polygon(pts, fill=1)
    mask = np.asarray(img, dtype=bool)
    rad_px = max(1, int(round(buffer_m / res)))
    yy, xx = np.ogrid[-rad_px : rad_px + 1, -rad_px : rad_px + 1]
    struct_el = (xx * xx + yy * yy) <= (rad_px * rad_px + 0.5)
    mask = ndimage.binary_dilation(mask, structure=struct_el)
    return mask, xmin, ymin, res


def decode_i3s_buffer0(raw_bytes, obb_center):
    vc, fc = struct.unpack_from("<II", raw_bytes, 0)
    expected = 8 + vc * 32 + fc * 16
    if len(raw_bytes) != expected:
        raise ValueError(f"Unexpected Buffer 0 length {len(raw_bytes)} != {expected}")
    pos = np.frombuffer(raw_bytes, dtype="<f4", count=vc * 3, offset=8).reshape(vc, 3).astype(np.float64)
    norm = np.frombuffer(raw_bytes, dtype="<f4", count=vc * 3, offset=8 + vc * 12).reshape(vc, 3).astype(np.float32)
    uv = np.frombuffer(raw_bytes, dtype="<f4", count=vc * 2, offset=8 + vc * 24).reshape(vc, 2).astype(np.float32)
    pos[:, 0] += float(obb_center[0])
    pos[:, 1] += float(obb_center[1])
    pos[:, 2] += float(obb_center[2])
    return pos, norm, uv


def filter_largest_components(tri_p, min_tris=30, min_area_frac=0.02):
    """Keep main connected mesh component(s) using 0.12 m quantized vertex welding."""
    n = len(tri_p)
    if n == 0:
        return np.zeros(0, dtype=bool)
    q = np.round(tri_p.reshape(-1, 3) / 0.12).astype(np.int64)
    # Map each unique quantized vertex to an integer id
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
        if len(comp) >= min_tris and comp_area >= total_area * min_area_frac:
            keep[comp] = True
    return keep


def export_glb(out_path, groups):
    """Write a binary glTF 2.0 (.glb) with one primitive + JPEG texture per group.
    groups: list of (pos_enu (M,3), norm_enu (M,3), uv (M,2), tris (K,3), jpeg_bytes).
    """
    bin_buf = bytearray()
    buffer_views = []
    accessors = []
    images = []
    textures = []
    materials = []
    primitives = []

    def add_bytes(raw, target=None):
        while len(bin_buf) % 4 != 0:
            bin_buf.append(0)
        offset = len(bin_buf)
        bin_buf.extend(raw)
        bv = {"buffer": 0, "byteOffset": offset, "byteLength": len(raw)}
        if target is not None:
            bv["target"] = target
        idx = len(buffer_views)
        buffer_views.append(bv)
        return idx

    for g_idx, (pos_enu, norm_enu, uv, tris, jpg_bytes) in enumerate(groups):
        # ENU (E, N, U) -> glTF Y-up (E, U, -N)
        pos_gltf = np.column_stack((pos_enu[:, 0], pos_enu[:, 2], -pos_enu[:, 1])).astype("<f4")
        nrm_gltf = np.column_stack((norm_enu[:, 0], norm_enu[:, 2], -norm_enu[:, 1])).astype("<f4")
        # Normalize normals safely
        nlen = np.linalg.norm(nrm_gltf, axis=1, keepdims=True)
        bad_n = nlen[:, 0] < 1e-6
        nrm_gltf[bad_n] = np.array([0.0, 1.0, 0.0], dtype="<f4")
        nlen[bad_n] = 1.0
        nrm_gltf = (nrm_gltf / nlen).astype("<f4")
        uv_gltf = uv.astype("<f4")
        idx_u32 = tris.reshape(-1).astype("<u4")

        bv_pos = add_bytes(pos_gltf.tobytes(), target=34962)
        bv_nrm = add_bytes(nrm_gltf.tobytes(), target=34962)
        bv_uv = add_bytes(uv_gltf.tobytes(), target=34962)
        bv_idx = add_bytes(idx_u32.tobytes(), target=34963)
        bv_img = add_bytes(jpg_bytes)

        acc_pos = len(accessors)
        accessors.append({
            "bufferView": bv_pos,
            "componentType": 5126,
            "count": len(pos_gltf),
            "type": "VEC3",
            "min": [float(v) for v in pos_gltf.min(axis=0)],
            "max": [float(v) for v in pos_gltf.max(axis=0)],
        })
        acc_nrm = len(accessors)
        accessors.append({
            "bufferView": bv_nrm,
            "componentType": 5126,
            "count": len(nrm_gltf),
            "type": "VEC3",
        })
        acc_uv = len(accessors)
        accessors.append({
            "bufferView": bv_uv,
            "componentType": 5126,
            "count": len(uv_gltf),
            "type": "VEC2",
        })
        acc_idx = len(accessors)
        accessors.append({
            "bufferView": bv_idx,
            "componentType": 5125,
            "count": int(idx_u32.size),
            "type": "SCALAR",
        })

        img_idx = len(images)
        images.append({"bufferView": bv_img, "mimeType": "image/jpeg"})
        tex_idx = len(textures)
        textures.append({"source": img_idx})
        mat_idx = len(materials)
        materials.append({
            "name": f"i3s_mat_{g_idx}",
            "pbrMetallicRoughness": {
                "baseColorTexture": {"index": tex_idx},
                "metallicFactor": 0.0,
                "roughnessFactor": 0.85,
            },
            "doubleSided": False,
        })
        primitives.append({
            "attributes": {
                "POSITION": acc_pos,
                "NORMAL": acc_nrm,
                "TEXCOORD_0": acc_uv,
            },
            "indices": acc_idx,
            "material": mat_idx,
            "mode": 4,
        })

    while len(bin_buf) % 4 != 0:
        bin_buf.append(0)

    gltf_json = {
        "asset": {"version": "2.0", "generator": "tools_vilnius_3d_extract.py"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": os.path.splitext(os.path.basename(out_path))[0]}],
        "meshes": [{"primitives": primitives}],
        "materials": materials,
        "textures": textures,
        "images": images,
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(bin_buf)}],
    }
    json_bytes = json.dumps(gltf_json, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_buf)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total_len))
        f.write(struct.pack("<II", len(json_bytes), 0x4E4F534A))
        f.write(json_bytes)
        f.write(struct.pack("<II", len(bin_buf), 0x004E4942))
        f.write(bin_buf)


def main():
    with open(os.path.join(I3S_DIR, "spatial_index.json"), encoding="utf-8") as f:
        spatial_index = json.load(f)
    with open(os.path.join(I3S_DIR, "calibration.json"), encoding="utf-8") as f:
        dz_offset = float(json.load(f)["dz_offset_m"])

    to_3857 = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
    from_3857 = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)
    md = mapdata.MapData(cache_dir=CACHE_DIR)
    d = dem.Dem(cache_dir=CACHE_DIR)
    elev_fn = lambda la, lo: d.sample(la, lo, 15)

    os.makedirs(THREEDMR_CACHE, exist_ok=True)
    local_entries = []
    preview_data = []

    for stem, title, seed_lat, seed_lon, buffer_m, merge_touching, min_z_above in LANDMARKS:
        frame = geodesy.EnuFrame(seed_lat, seed_lon)
        all_rings = []
        for tx in (-1, 0):
            for ty in (-1, 0):
                x0, y0, _, _ = roads.tile_bbox(tx, ty)
                items, _ = buildings.road_tile_items(frame, tx, ty, md, elev_fn)
                for it in items:
                    r = np.asarray(it[0].ring, dtype=np.float64) + np.array([x0, y0])
                    if len(r) >= 3:
                        all_rings.append(r)
        rings = select_landmark_rings(all_rings, merge_touching)
        if not rings:
            print(f"[WARN] {title}: no footprint found!")
            continue

        mask, m_xmin, m_ymin, res = build_footprint_mask(rings, buffer_m, res=0.25)
        mh, mw = mask.shape
        m_xmax = m_xmin + mw * res
        m_ymax = m_ymin + mh * res

        # Bounding box in EPSG:3857 for I3S node query
        corners_e = np.array([m_xmin, m_xmax, m_xmin, m_xmax])
        corners_n = np.array([m_ymin, m_ymin, m_ymax, m_ymax])
        la_c, lo_c, _ = frame.enu_to_geodetic(corners_e, corners_n, np.zeros(4))
        mx_c, my_c = to_3857.transform(lo_c, la_c)
        bx0, by0, bx1, by1 = float(mx_c.min()), float(my_c.min()), float(mx_c.max()), float(my_c.max())

        raw_tris_p = []
        raw_tris_n = []
        raw_tris_uv = []
        raw_tris_tex = []
        tex_bytes_map = {}

        for nd in spatial_index["nodes"]:
            ab = nd["aabb_3857"]
            if ab[3] < bx0 or ab[0] > bx1 or ab[4] < by0 or ab[1] > by1:
                continue
            gpath = os.path.join(I3S_DIR, "geom", f"{nd['geom_resource']}.bin")
            tpath = os.path.join(I3S_DIR, "tex", f"{nd['tex_resource']}.jpg")
            if not (os.path.isfile(gpath) and os.path.isfile(tpath)):
                continue

            with open(gpath, "rb") as f:
                pos_3857, norm_raw, uv_raw = decode_i3s_buffer0(f.read(), nd["obb_center"])

            lo_v, la_v = from_3857.transform(pos_3857[:, 0], pos_3857[:, 1])
            alt_v = pos_3857[:, 2] - dz_offset
            e_v, n_v, u_v = frame.geodetic_to_enu(la_v, lo_v, alt_v)
            p_enu = np.column_stack((e_v, n_v, u_v))

            ntri = len(p_enu) // 3
            p3 = p_enu[: ntri * 3].reshape(ntri, 3, 3)
            n3 = norm_raw[: ntri * 3].reshape(ntri, 3, 3)
            uv3 = uv_raw[: ntri * 3].reshape(ntri, 3, 2)

            cent = p3.mean(axis=1)
            ix = np.floor((cent[:, 0] - m_xmin) / res).astype(np.int64)
            iy = np.floor((cent[:, 1] - m_ymin) / res).astype(np.int64)
            in_bounds = (ix >= 0) & (ix < mw) & (iy >= 0) & (iy < mh)
            hit = np.zeros(ntri, dtype=bool)
            hit[in_bounds] = mask[iy[in_bounds], ix[in_bounds]]
            if not hit.any():
                continue

            p3 = p3[hit]
            n3 = n3[hit]
            uv3 = uv3[hit]

            # Filter out flat ground / street triangles using 1 m LiDAR DEM
            cent_hit = p3.mean(axis=1)
            la_t, lo_t, _ = frame.enu_to_geodetic(cent_hit[:, 0], cent_hit[:, 1], np.zeros(len(cent_hit)))
            gz_t = np.asarray(elev_fn(la_t, lo_t), dtype=np.float64)
            above = p3[:, :, 2].max(axis=1) > (gz_t + min_z_above)
            if not above.any():
                continue

            p3 = p3[above]
            n3 = n3[above]
            uv3 = uv3[above]

            tex_id = nd["tex_resource"]
            if tex_id not in tex_bytes_map:
                with open(tpath, "rb") as tf:
                    tex_bytes_map[tex_id] = tf.read()

            raw_tris_p.append(p3)
            raw_tris_n.append(n3)
            raw_tris_uv.append(uv3)
            raw_tris_tex.extend([tex_id] * len(p3))

        if not raw_tris_p:
            print(f"[WARN] {title}: 0 triangles matched footprint!")
            continue

        all_p3 = np.concatenate(raw_tris_p, axis=0)
        all_n3 = np.concatenate(raw_tris_n, axis=0)
        all_uv3 = np.concatenate(raw_tris_uv, axis=0)
        all_tex = np.array(raw_tris_tex, dtype=object)

        keep = filter_largest_components(all_p3, min_tris=30, min_area_frac=0.02)
        all_p3 = all_p3[keep]
        all_n3 = all_n3[keep]
        all_uv3 = all_uv3[keep]
        all_tex = all_tex[keep]

        # Center XY at exact bbox center and ground Z at DEM center
        flat_p = all_p3.reshape(-1, 3)
        cx_e = 0.5 * float(flat_p[:, 0].min() + flat_p[:, 0].max())
        cy_n = 0.5 * float(flat_p[:, 1].min() + flat_p[:, 1].max())
        lat_c, lon_c, _ = frame.enu_to_geodetic(np.array([cx_e]), np.array([cy_n]), np.zeros(1))
        lat_c, lon_c = float(lat_c[0]), float(lon_c[0])
        gz_c = float(np.asarray(elev_fn(np.array([lat_c]), np.array([lon_c])), dtype=np.float64)[0])

        all_p3[:, :, 0] -= cx_e
        all_p3[:, :, 1] -= cy_n
        all_p3[:, :, 2] -= gz_c

        # Group by texture into glTF primitives
        groups = []
        for tex_id in sorted(set(all_tex.tolist())):
            sel = all_tex == tex_id
            gp = all_p3[sel].reshape(-1, 3)
            gn = all_n3[sel].reshape(-1, 3)
            guv = all_uv3[sel].reshape(-1, 2)
            gtris = np.arange(len(gp), dtype=np.int64).reshape(-1, 3)
            groups.append((gp, gn, guv, gtris, tex_bytes_map[tex_id]))

        glb_name = f"{stem}.glb"
        glb_path = os.path.join(THREEDMR_CACHE, glb_name)
        export_glb(glb_path, groups)

        dx = float(all_p3[:, :, 0].max() - all_p3[:, :, 0].min())
        dy = float(all_p3[:, :, 1].max() - all_p3[:, :, 1].min())
        zmin = float(all_p3[:, :, 2].min())
        zmax = float(all_p3[:, :, 2].max())
        size_mb = os.path.getsize(glb_path) / (1024 * 1024)
        print(
            f"[OK] {title:28s} | {len(all_p3):6d} tris | {len(groups):2d} tex | "
            f"{dx:5.1f}x{dy:5.1f}m | Z=[{zmin:+.1f}, {zmax:+.1f}]m | "
            f"({lat_c:.6f}, {lon_c:.6f}) | {size_mb:.2f} MiB"
        )
        local_entries.append({
            "file": glb_name,
            "lat": round(lat_c, 7),
            "lon": round(lon_c, 7),
            "title": title,
        })
        preview_data.append((title, all_p3))

    lm_path = os.path.join(THREEDMR_CACHE, "local_models.json")
    with open(lm_path, "w", encoding="utf-8") as f:
        json.dump(local_entries, f, indent=2)
    print(f"\nWrote {len(local_entries)} entries to {lm_path}")

    # Render side-elevation silhouette preview using PIL
    if preview_data:
        cw, ch = 420, 320
        cols, rows = 4, 2
        canvas = Image.new("RGB", (cw * cols, ch * rows), (18, 22, 28))
        draw = ImageDraw.Draw(canvas)
        for idx_p, (title, p3) in enumerate(preview_data):
            r_idx, c_idx = divmod(idx_p, cols)
            ox, oy = c_idx * cw, r_idx * ch
            pts = p3.reshape(-1, 3)
            xmin, xmax = float(pts[:, 0].min()), float(pts[:, 0].max())
            zmin, zmax = float(pts[:, 2].min()), float(pts[:, 2].max())
            span = max(xmax - xmin, zmax - zmin, 1.0)
            scale = min((cw - 40) / span, (ch - 55) / span)
            step = max(1, len(pts) // 35000)
            pts_s = pts[::step]
            for pt in pts_s:
                px = int(ox + cw * 0.5 + (pt[0] - 0.5 * (xmin + xmax)) * scale)
                py = int(oy + ch - 25 - (pt[2] - zmin) * scale)
                if ox <= px < ox + cw and oy + 24 <= py < oy + ch:
                    t = min(1.0, max(0.0, (pt[2] - zmin) / max(1.0, zmax - zmin)))
                    col = (int(60 + 180 * t), int(150 + 90 * (1 - abs(t - 0.5))), int(220 - 140 * t))
                    canvas.putpixel((px, py), col)
            draw.text((ox + 10, oy + 6), f"{title} (H={zmax:.1f}m, {len(p3)//1000}k tris)", fill=(235, 240, 245))
        os.makedirs(os.path.dirname(PREVIEW_PATH), exist_ok=True)
        canvas.save(PREVIEW_PATH)
        print(f"Saved preview to {PREVIEW_PATH}")


if __name__ == "__main__":
    main()
