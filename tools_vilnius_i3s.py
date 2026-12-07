#!/usr/bin/env python3
"""Phase 1 I3S tool for Vilnius_mesh_2022: index, fetch, and calibrate against 1m Vilnius DEM.

Usage:
    python tools_vilnius_i3s.py index --lod 1
    python tools_vilnius_i3s.py fetch --sample-patches --workers 6
    python tools_vilnius_i3s.py calibrate
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import os
import struct
import threading
import time
import urllib.request

import numpy as np
from PIL import Image
from pyproj import Transformer

ROOT = r"K:\SteamLibrary\steamapps\common\BeamNG.drive.earth"
I3S_DIR = os.path.join(ROOT, "data", "lithuania", "i3s_vilnius")
DEM_DIR = os.path.join(ROOT, "data", "lithuania", "terrarium")
SCENE_BASE = "https://opencity.idvilnius.lt/server/rest/services/3D/Vilnius_mesh_2022/SceneServer/layers/0"

# Hero zone: Naujamiestis (Mindaugo/Kauno/Svitrigailos), Old Town (Gedimino pr./Cathedral/Pilies), Konstitucijos pr.
DEFAULT_BBOX = (54.670, 25.258, 54.702, 25.298)  # (south, west, north, east)

SAMPLE_PATCHES = [
    ("cathedral", 54.6848, 25.2858, 54.6870, 25.2896),
    ("naujamiestis", 54.6751, 25.2701, 54.6773, 25.2739),
    ("konstitucijos", 54.6946, 25.2758, 54.6968, 25.2796),
]

HALF_MERC = 20037508.342789244
WORLD_MERC = 2.0 * HALF_MERC
DEM_TILE_PX = 512

_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) BeamNG.Earth-Vilnius/1.0"}


def http_get(url, retries=4):
    delays = (1.0, 3.0, 7.0, 15.0)
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=_HEADERS)
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read()
        except Exception:
            if attempt >= retries:
                raise
            time.sleep(delays[attempt])


def quat_to_rot(q):
    """Quaternion [x, y, z, w] -> 3x3 rotation matrix."""
    x, y, z, w = q
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return np.array([
        [1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy)],
        [2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx)],
        [2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy)],
    ], dtype=np.float64)


def obb_aabb_3857(obb):
    """Conservative EPSG:3857 AABB (xmin, ymin, zmin, xmax, ymax, zmax) of an I3S OBB."""
    c = np.asarray(obb["center"], dtype=np.float64)
    hs = np.asarray(obb["halfSize"], dtype=np.float64)
    q = obb.get("quaternion")
    if q is not None:
        R = quat_to_rot(q)
        ext = np.abs(R) @ hs
    else:
        ext = hs
    return (
        float(c[0] - ext[0]), float(c[1] - ext[1]), float(c[2] - ext[2]),
        float(c[0] + ext[0]), float(c[1] + ext[1]), float(c[2] + ext[2]),
    )


def intersects_2d(aabb, box_2d):
    xmin, ymin, _, xmax, ymax, _ = aabb
    bx0, by0, bx1, by1 = box_2d
    return (xmax >= bx0) and (xmin <= bx1) and (ymax >= by0) and (ymin <= by1)


def bbox_wgs84_to_3857(s, w, n, e, pad=0.0):
    to_3857 = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
    x0, y0 = to_3857.transform(w, s)
    x1, y1 = to_3857.transform(e, n)
    return (min(x0, x1) - pad, min(y0, y1) - pad, max(x0, x1) + pad, max(y0, y1) + pad)


def cmd_index(args):
    os.makedirs(I3S_DIR, exist_ok=True)
    pages_dir = os.path.join(I3S_DIR, "nodepages")
    os.makedirs(pages_dir, exist_ok=True)

    meta_cache = os.path.join(I3S_DIR, "layer_meta.json")
    if os.path.isfile(meta_cache):
        with open(meta_cache, encoding="utf-8") as f:
            meta = json.load(f)
    else:
        raw_meta = http_get(f"{SCENE_BASE}?f=json").decode("utf-8")
        meta = json.loads(raw_meta)
        with open(meta_cache, "w", encoding="utf-8") as f:
            f.write(raw_meta)

    npp = int(meta["nodePages"]["nodesPerPage"])
    print(f"Layer: {meta.get('name')} | type={meta.get('layerType')} | nodesPerPage={npp} | target_lod=L-{args.lod}", flush=True)

    box_2d = bbox_wgs84_to_3857(*args.bbox, pad=80.0)
    print(f"Hero 3857 bbox: ({box_2d[0]:.1f}, {box_2d[1]:.1f}) .. ({box_2d[2]:.1f}, {box_2d[3]:.1f})", flush=True)

    page_cache = {}
    page_lock = threading.Lock()

    def get_page(page_id):
        with page_lock:
            if page_id in page_cache:
                return page_cache[page_id]
        cache_file = os.path.join(pages_dir, f"{page_id}.json")
        if os.path.isfile(cache_file):
            with open(cache_file, encoding="utf-8") as f:
                data = json.load(f)
        else:
            raw = http_get(f"{SCENE_BASE}/nodepages/{page_id}?f=json")
            data = json.loads(raw.decode("utf-8"))
            tmp = cache_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(raw.decode("utf-8"))
            os.replace(tmp, cache_file)
        nodes_by_idx = {int(nd["index"]): nd for nd in data.get("nodes", [])}
        with page_lock:
            page_cache[page_id] = nodes_by_idx
        return nodes_by_idx

    def get_node(idx):
        return get_page(idx // npp)[idx]

    # BFS level-by-level to find all leaves in hero bbox
    root = get_node(0)
    queue = [root]
    leaves = []
    visited_nodes = 0

    while queue:
        next_indices = []
        current_level = queue
        queue = []
        for nd in current_level:
            visited_nodes += 1
            aabb = obb_aabb_3857(nd["obb"])
            if not intersects_2d(aabb, box_2d):
                continue
            children = nd.get("children") or []
            if children:
                next_indices.extend(int(c) for c in children)
            elif nd.get("mesh") and nd["mesh"].get("geometry", {}).get("vertexCount", 0) > 0:
                leaves.append(nd)

        if next_indices:
            needed_pages = sorted({idx // npp for idx in next_indices if (idx // npp) not in page_cache})
            if needed_pages:
                with ThreadPoolExecutor(max_workers=8) as pool:
                    list(pool.map(get_page, needed_pages))
            for idx in next_indices:
                queue.append(get_node(idx))

    # Walk up args.lod levels via parentIndex if requested
    selected = leaves
    for _ in range(args.lod):
        parent_ids = []
        seen_p = set()
        for nd in selected:
            pid = nd.get("parentIndex")
            if pid is None:
                continue
            pid = int(pid)
            if pid not in seen_p:
                seen_p.add(pid)
                parent_ids.append(pid)
        needed_pages = sorted({pid // npp for pid in parent_ids if (pid // npp) not in page_cache})
        if needed_pages:
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(get_page, needed_pages))
        next_sel = []
        for pid in parent_ids:
            pnd = get_node(pid)
            if pnd.get("mesh") and pnd["mesh"].get("geometry", {}).get("vertexCount", 0) > 0:
                next_sel.append(pnd)
        selected = next_sel

    # Deduplicate by geometry resource
    seen_geom = set()
    manifest = []
    total_verts = 0
    total_tris = 0
    for nd in selected:
        mesh = nd["mesh"]
        geom_res = int(mesh["geometry"]["resource"])
        if geom_res in seen_geom:
            continue
        seen_geom.add(geom_res)
        tex_res = int(mesh["material"]["resource"])
        vc = int(mesh["geometry"]["vertexCount"])
        fc = int(mesh["geometry"].get("featureCount", 1))
        total_verts += vc
        total_tris += vc // 3
        manifest.append({
            "node_index": int(nd["index"]),
            "geom_resource": geom_res,
            "tex_resource": tex_res,
            "vertex_count": vc,
            "feature_count": fc,
            "obb": nd["obb"],
            "aabb_3857": obb_aabb_3857(nd["obb"]),
        })

    est_geom_mb = sum(8 + m["vertex_count"] * 32 + m["feature_count"] * 16 for m in manifest) / (1024 * 1024)
    out = {
        "scene": SCENE_BASE,
        "lod": args.lod,
        "bbox_wgs84": list(args.bbox),
        "bbox_3857": list(box_2d),
        "leaf_count": len(manifest),
        "total_vertices": total_verts,
        "total_triangles": total_tris,
        "est_geom_mb": round(est_geom_mb, 2),
        "nodes": manifest,
    }
    manifest_path = os.path.join(I3S_DIR, "manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print(f"Visited {visited_nodes} nodes across {len(page_cache)} pages.", flush=True)
    print(f"L-{args.lod} nodes: {len(manifest)} | tris: {total_tris:,} | est geom: {est_geom_mb:.1f} MiB", flush=True)
    print(f"Saved: {manifest_path}", flush=True)


def decode_i3s_geometry(raw_bytes, obb_center):
    vc, fc = struct.unpack_from("<II", raw_bytes, 0)
    expected = 8 + vc * 32 + fc * 16
    if len(raw_bytes) != expected:
        raise ValueError(f"Unexpected Buffer 0 length {len(raw_bytes)} != expected {expected} (vc={vc}, fc={fc})")
    pos_off = 8
    norm_off = pos_off + vc * 12
    uv_off = norm_off + vc * 12
    pos = np.frombuffer(raw_bytes, dtype="<f4", count=vc * 3, offset=pos_off).reshape(vc, 3).astype(np.float64)
    norm = np.frombuffer(raw_bytes, dtype="<f4", count=vc * 3, offset=norm_off).reshape(vc, 3).astype(np.float32)
    uv = np.frombuffer(raw_bytes, dtype="<f4", count=vc * 2, offset=uv_off).reshape(vc, 2).astype(np.float32)
    pos[:, 0] += float(obb_center[0])
    pos[:, 1] += float(obb_center[1])
    pos[:, 2] += float(obb_center[2])
    return pos, norm, uv


def cmd_fetch(args):
    manifest_path = os.path.join(I3S_DIR, "manifest.json")
    with open(manifest_path, encoding="utf-8") as f:
        man = json.load(f)

    nodes = man["nodes"]
    if args.sample_patches:
        patch_boxes = [bbox_wgs84_to_3857(s, w, n, e, pad=40.0) for _, s, w, n, e in SAMPLE_PATCHES]
        nodes = [nd for nd in nodes if any(intersects_2d(nd["aabb_3857"], pb) for pb in patch_boxes)]
        print(f"Filtered to {len(nodes)} nodes across {len(SAMPLE_PATCHES)} calibration patches.", flush=True)
    elif args.bbox:
        fb = bbox_wgs84_to_3857(*args.bbox, pad=40.0)
        nodes = [nd for nd in nodes if intersects_2d(nd["aabb_3857"], fb)]
        print(f"Filtered to {len(nodes)} nodes inside bbox.", flush=True)

    if args.max_nodes and len(nodes) > args.max_nodes:
        raise RuntimeError(f"Node count {len(nodes)} exceeds --max-nodes {args.max_nodes}")

    geom_dir = os.path.join(I3S_DIR, "geom")
    tex_dir = os.path.join(I3S_DIR, "tex")
    os.makedirs(geom_dir, exist_ok=True)
    os.makedirs(tex_dir, exist_ok=True)

    print(f"Fetching {len(nodes)} nodes (geom + tex)...", flush=True)

    def fetch_one(entry):
        gid = entry["geom_resource"]
        tid = entry["tex_resource"]
        gpath = os.path.join(geom_dir, f"{gid}.bin")
        tpath = os.path.join(tex_dir, f"{tid}.jpg")

        if not os.path.isfile(gpath):
            raw_g = http_get(f"{SCENE_BASE}/nodes/{gid}/geometries/0")
            tmp = gpath + ".tmp"
            with open(tmp, "wb") as f:
                f.write(raw_g)
            os.replace(tmp, gpath)
        else:
            with open(gpath, "rb") as f:
                raw_g = f.read()

        if not os.path.isfile(tpath):
            raw_t = http_get(f"{SCENE_BASE}/nodes/{tid}/textures/0")
            tmp = tpath + ".tmp"
            with open(tmp, "wb") as f:
                f.write(raw_t)
            os.replace(tmp, tpath)

        pos, _, _ = decode_i3s_geometry(raw_g, entry["obb"]["center"])
        tight = [
            float(pos[:, 0].min()), float(pos[:, 1].min()), float(pos[:, 2].min()),
            float(pos[:, 0].max()), float(pos[:, 1].max()), float(pos[:, 2].max()),
        ]
        return {
            "node_index": entry["node_index"],
            "geom_resource": gid,
            "tex_resource": tid,
            "vertex_count": entry["vertex_count"],
            "obb_center": entry["obb"]["center"],
            "obb_quaternion": entry["obb"].get("quaternion"),
            "aabb_3857": tight,
            "geom_bytes": len(raw_g),
            "tex_bytes": os.path.getsize(tpath),
        }

    indexed = []
    done = 0
    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(fetch_one, e) for e in nodes]
        for fut in as_completed(futs):
            indexed.append(fut.result())
            done += 1
            if done % 50 == 0 or done == len(nodes):
                elapsed = max(0.1, time.monotonic() - t0)
                print(f"  {done}/{len(nodes)} nodes ({elapsed:.1f}s)", flush=True)

    indexed.sort(key=lambda r: r["node_index"])
    total_mb = sum(r["geom_bytes"] + r["tex_bytes"] for r in indexed) / (1024**2)
    idx_out = {
        "scene": SCENE_BASE,
        "lod": man.get("lod", 0),
        "bbox_wgs84": man["bbox_wgs84"],
        "bbox_3857": man["bbox_3857"],
        "node_count": len(indexed),
        "total_mb": round(total_mb, 2),
        "nodes": indexed,
    }
    idx_path = os.path.join(I3S_DIR, "spatial_index.json")
    with open(idx_path, "w", encoding="utf-8") as f:
        json.dump(idx_out, f, indent=2)
    print(f"Fetched & verified {len(indexed)} nodes ({total_mb:.1f} MiB total). Saved {idx_path}", flush=True)


def sample_local_dem_3857(mx, my, z=16):
    """Vectorized bilinear sample of elevation (m) from 1m local Terrarium tiles at EPSG:3857 coords."""
    mx = np.asarray(mx, dtype=np.float64)
    my = np.asarray(my, dtype=np.float64)
    out = np.full(mx.shape, np.nan, dtype=np.float64)
    n = 1 << z
    span = WORLD_MERC / n
    px_step = span / DEM_TILE_PX

    txs = np.floor((mx + HALF_MERC) / span).astype(np.int64)
    tys = np.floor((HALF_MERC - my) / span).astype(np.int64)
    unique_tiles = set(zip(txs.tolist(), tys.tolist()))

    for tx, ty in unique_tiles:
        p = os.path.join(DEM_DIR, str(z), str(tx), f"{ty}.webp")
        if not os.path.isfile(p):
            continue
        im = Image.open(p).convert("RGB")
        arr = np.asarray(im, dtype=np.float64)
        grid = (arr[:, :, 0] * 256.0 + arr[:, :, 1] + arr[:, :, 2] / 256.0) - 32768.0
        grid[grid <= -1000.0] = np.nan

        mask = (txs == tx) & (tys == ty)
        mx0 = -HALF_MERC + tx * span
        my1 = HALF_MERC - ty * span
        fc = (mx[mask] - mx0) / px_step - 0.5
        fr = (my1 - my[mask]) / px_step - 0.5
        r0 = np.floor(fr).astype(np.int64)
        c0 = np.floor(fc).astype(np.int64)
        ok = (r0 >= 0) & (r0 < DEM_TILE_PX - 1) & (c0 >= 0) & (c0 < DEM_TILE_PX - 1)
        vals = np.full(fc.shape, np.nan, dtype=np.float64)
        if ok.any():
            rr, cc = r0[ok], c0[ok]
            dr, dc = fr[ok] - rr, fc[ok] - cc
            vals[ok] = (
                grid[rr, cc] * (1.0 - dr) * (1.0 - dc)
                + grid[rr, cc + 1] * (1.0 - dr) * dc
                + grid[rr + 1, cc] * dr * (1.0 - dc)
                + grid[rr + 1, cc + 1] * dr * dc
            )
        out[mask] = vals
    return out


def render_topdown_preview(nodes, center_lat, center_lon, radius_m_phys, out_png, z_shift=0.0):
    """Render a top-down z-buffered textured RGB preview around (center_lat, center_lon)."""
    to_3857 = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
    cx, cy = to_3857.transform(center_lon, center_lat)
    merc_scale = 1.0 / math.cos(math.radians(center_lat))
    half_m = radius_m_phys * merc_scale
    bx0, by0, bx1, by1 = cx - half_m, cy - half_m, cx + half_m, cy + half_m

    size = 600
    px_m = (2.0 * half_m) / size
    img_rgb = np.zeros((size, size, 3), dtype=np.uint8)
    zbuf = np.full((size, size), -1e9, dtype=np.float32)

    geom_dir = os.path.join(I3S_DIR, "geom")
    tex_dir = os.path.join(I3S_DIR, "tex")

    hit_nodes = [n for n in nodes if intersects_2d(n["aabb_3857"], (bx0, by0, bx1, by1))]
    print(f"  Rendering preview ({len(hit_nodes)} nodes) -> {os.path.basename(out_png)}", flush=True)

    for nd in hit_nodes:
        with open(os.path.join(geom_dir, f"{nd['geom_resource']}.bin"), "rb") as f:
            pos, _, uv = decode_i3s_geometry(f.read(), nd["obb_center"])
        tex = np.asarray(Image.open(os.path.join(tex_dir, f"{nd['tex_resource']}.jpg")).convert("RGB"))
        th, tw = tex.shape[:2]

        ntri = len(pos) // 3
        p = pos[: ntri * 3].reshape(ntri, 3, 3)
        tuv = uv[: ntri * 3].reshape(ntri, 3, 2)

        txmin = p[:, :, 0].min(axis=1)
        txmax = p[:, :, 0].max(axis=1)
        tymin = p[:, :, 1].min(axis=1)
        tymax = p[:, :, 1].max(axis=1)
        keep = (txmax >= bx0) & (txmin <= bx1) & (tymax >= by0) & (tymin <= by1)
        p = p[keep]
        tuv = tuv[keep]

        sx = (p[:, :, 0] - bx0) / px_m
        sy = (by1 - p[:, :, 1]) / px_m
        sz = p[:, :, 2] + z_shift

        for i in range(len(p)):
            x0, x1, x2 = sx[i]
            y0, y1, y2 = sy[i]
            area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
            if abs(area) < 0.05:
                continue
            cmin = max(0, int(math.floor(min(x0, x1, x2))))
            cmax = min(size - 1, int(math.ceil(max(x0, x1, x2))))
            rmin = max(0, int(math.floor(min(y0, y1, y2))))
            rmax = min(size - 1, int(math.ceil(max(y0, y1, y2))))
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

            z_vals = w0[inside] * sz[i, 0] + w1[inside] * sz[i, 1] + w2[inside] * sz[i, 2]
            nz_r, nz_c = np.nonzero(inside)
            rr_idx = nz_r + rmin
            cc_idx = nz_c + cmin
            front = z_vals > zbuf[rr_idx, cc_idx]
            if not front.any():
                continue

            rr_f = rr_idx[front]
            cc_f = cc_idx[front]
            zbuf[rr_f, cc_f] = z_vals[front]

            u_vals = w0[inside][front] * tuv[i, 0, 0] + w1[inside][front] * tuv[i, 1, 0] + w2[inside][front] * tuv[i, 2, 0]
            v_vals = w0[inside][front] * tuv[i, 0, 1] + w1[inside][front] * tuv[i, 1, 1] + w2[inside][front] * tuv[i, 2, 1]
            tu = np.clip((u_vals * (tw - 1)).astype(np.int32), 0, tw - 1)
            tv = np.clip((v_vals * (th - 1)).astype(np.int32), 0, th - 1)
            img_rgb[rr_f, cc_f] = tex[tv, tu]

    Image.fromarray(img_rgb, mode="RGB").save(out_png)


def cmd_calibrate(args):
    idx_path = os.path.join(I3S_DIR, "spatial_index.json")
    with open(idx_path, encoding="utf-8") as f:
        idx = json.load(f)
    nodes = idx["nodes"]
    geom_dir = os.path.join(I3S_DIR, "geom")
    to_3857 = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)

    step = 1 if len(nodes) <= 150 else max(1, len(nodes) // 100)
    sample_nodes = nodes[::step]
    all_ground_x, all_ground_y, all_ground_z = [], [], []

    for nd in sample_nodes:
        with open(os.path.join(geom_dir, f"{nd['geom_resource']}.bin"), "rb") as f:
            pos, norm, _ = decode_i3s_geometry(f.read(), nd["obb_center"])
        up = norm[:, 2] > 0.90
        if not up.any():
            continue
        p_up = pos[up]
        bx = np.floor(p_up[:, 0] / 10.0).astype(np.int64)
        by = np.floor(p_up[:, 1] / 10.0).astype(np.int64)
        keys = bx * 10_000_000 + by
        order = np.argsort(keys)
        ks = keys[order]
        ps = p_up[order]
        _, start_idx, counts = np.unique(ks, return_index=True, return_counts=True)
        for s_i, cnt in zip(start_idx, counts):
            if cnt < 5:
                continue
            seg = ps[s_i : s_i + cnt]
            k_idx = max(0, int(0.10 * cnt))
            med_pt = seg[np.argsort(seg[:, 2])[k_idx]]
            all_ground_x.append(med_pt[0])
            all_ground_y.append(med_pt[1])
            all_ground_z.append(med_pt[2])

    gx = np.asarray(all_ground_x)
    gy = np.asarray(all_ground_y)
    gz = np.asarray(all_ground_z)
    dem_z = sample_local_dem_3857(gx, gy, z=16)
    valid = np.isfinite(dem_z)
    if not valid.any():
        raise RuntimeError("No calibration ground points overlapped local 1m DEM tiles!")
    raw_diffs = gz[valid] - dem_z[valid]

    med0 = float(np.median(raw_diffs))
    clean = raw_diffs[np.abs(raw_diffs - med0) < 5.0]
    dz = float(np.median(clean))
    q25, q75 = np.percentile(clean, [25, 75])
    iqr = float(q75 - q25)
    std = float(np.std(clean))
    print(f"Ground points compared (1m DEM overlap): {len(clean)} / {len(raw_diffs)} valid (total cells: {len(gx)})", flush=True)
    print(f"Vertical offset (I3S_Z - DEM_Z): median={dz:+.3f} m | IQR={iqr:.3f} m | std={std:.3f} m", flush=True)

    # Check Europa Tower (54.69595, 25.27840) peak height
    ex, ey = to_3857.transform(25.27840, 54.69595)
    europa_max_z = -1e9
    for nd in nodes:
        if intersects_2d(nd["aabb_3857"], (ex - 60, ey - 60, ex + 60, ey + 60)):
            with open(os.path.join(geom_dir, f"{nd['geom_resource']}.bin"), "rb") as f:
                pos, _, _ = decode_i3s_geometry(f.read(), nd["obb_center"])
            near = (np.abs(pos[:, 0] - ex) < 55.0) & (np.abs(pos[:, 1] - ey) < 55.0)
            if near.any():
                europa_max_z = max(europa_max_z, float(pos[near, 2].max()))
    europa_dem = float(sample_local_dem_3857(np.array([ex]), np.array([ey]), z=16)[0])
    europa_agl = (europa_max_z - dz) - europa_dem if np.isfinite(europa_dem) and europa_max_z > -1e8 else float("nan")
    print(f"Europa Tower check: I3S_Z_max={europa_max_z:.2f} m | DEM={europa_dem:.2f} m | height AGL={europa_agl:.2f} m (real ~148 m)", flush=True)

    render_topdown_preview(nodes, 54.6859, 25.2877, 120.0, os.path.join(I3S_DIR, "preview_cathedral.png"), z_shift=-dz)
    render_topdown_preview(nodes, 54.6762, 25.2720, 120.0, os.path.join(I3S_DIR, "preview_naujamiestis.png"), z_shift=-dz)
    render_topdown_preview(nodes, 54.6957, 25.2777, 120.0, os.path.join(I3S_DIR, "preview_konstitucijos.png"), z_shift=-dz)

    cal = {
        "lod": idx.get("lod", 0),
        "dz_offset_m": round(dz, 4),
        "z_scale": 1.0,
        "apply_obb_quaternion_to_vertices": False,
        "ground_samples_used": int(len(clean)),
        "ground_samples_dem_overlap": int(len(raw_diffs)),
        "median_residual_m": round(float(np.median(np.abs(clean - dz))), 4),
        "iqr_residual_m": round(iqr, 4),
        "std_residual_m": round(std, 4),
        "europa_tower_i3s_z_max": round(europa_max_z, 2) if europa_max_z > -1e8 else None,
        "europa_tower_dem_z": round(europa_dem, 2) if np.isfinite(europa_dem) else None,
        "europa_tower_height_agl_m": round(europa_agl, 2) if np.isfinite(europa_agl) else None,
    }
    cal_path = os.path.join(I3S_DIR, "calibration.json")
    with open(cal_path, "w", encoding="utf-8") as f:
        json.dump(cal, f, indent=2)
    print(f"Saved calibration: {cal_path}", flush=True)


def main():
    ap = argparse.ArgumentParser(description="Vilnius_mesh_2022 I3S tool (Phase 1)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_idx = sub.add_parser("index", help="Traverse I3S nodepages and build manifest")
    p_idx.add_argument("--bbox", nargs=4, type=float, default=list(DEFAULT_BBOX), metavar=("S", "W", "N", "E"))
    p_idx.add_argument("--lod", type=int, default=1, help="LOD steps above leaf (0=leaf, 1=parent w/ 2048x2048 tex)")

    p_fet = sub.add_parser("fetch", help="Download geometries and JPEG textures")
    p_fet.add_argument("--workers", type=int, default=6)
    p_fet.add_argument("--sample-patches", action="store_true", help="Fetch only the 3 calibration patches")
    p_fet.add_argument("--bbox", nargs=4, type=float, metavar=("S", "W", "N", "E"))
    p_fet.add_argument("--max-nodes", type=int, default=600, help="Safety cap on node count")

    sub.add_parser("calibrate", help="Calibrate Z offset/scale vs 1m DEM and render preview PNGs")

    args = ap.parse_args()
    if args.cmd == "index":
        cmd_index(args)
    elif args.cmd == "fetch":
        cmd_fetch(args)
    elif args.cmd == "calibrate":
        cmd_calibrate(args)


if __name__ == "__main__":
    main()
