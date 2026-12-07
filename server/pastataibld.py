"""Real-time 2-tier Vilnius LoD2/LoD3 building streamer (zero Blender, <500 MB RAM):
  - Tier 1 (instant / fallback): Pastatai_3D clean LoD2/LoD3 geometry (existing buildings only,
    Cathedral & Bell Tower included, z=0 clamped) with shared procedural PBR trim sheets.
  - Tier 2 (near street-level <=300m): Pure-Python/NumPy planar projection from Vilnius_mesh_2022
    with road-proximity texel priority, OpenCV TELEA inpaint, S-curve + contrast/sat correction,
    >25% per-building Tier-1 fallback, and BC1_UNORM_SRGB .color.dds via texconv.exe.
"""
import hashlib
import json
import logging
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import threading

import cv2
import numpy as np
from PIL import Image, ImageEnhance
from pyproj import Transformer

import staging

log = logging.getLogger("earthd.pastataibld")

ENV_STREAM = "BNE_VILNIUS_STREAM"
ENV_PASTATAI = "BNE_PASTATAI_DIR"
ENV_I3S = "BNE_FACADE_I3S_DIR"
ENV_TEXCONV = "BNE_TEXCONV_EXE"

CACHE_VERSION = 5
MAX_VERTS_PART = 58000
MAX_PARTS = 4
FLOOR_H_M = 2.9
UV_HORIZ_M = 6.0

_SCRIPTS_DIR = r"K:\SteamLibrary\steamapps\common\BeamNG.drive.earth\scripts"
if _SCRIPTS_DIR not in sys.path and os.path.isdir(_SCRIPTS_DIR):
    sys.path.insert(0, _SCRIPTS_DIR)

_LOCK = threading.Lock()
_STATE = None
_TO_3857 = None
_FROM_3857 = None
_BG_LOCK = threading.Lock()
_BG_EXEC = None
_BG_INFLIGHT = set()


def enabled():
    return os.environ.get(ENV_STREAM, "").strip() == "1"


def _get_state():
    global _STATE, _TO_3857, _FROM_3857
    with _LOCK:
        if _STATE is not None:
            return _STATE or None
        p_dir = os.environ.get(ENV_PASTATAI, r"K:\SteamLibrary\steamapps\common\BeamNG.drive.earth\data\lithuania\pastatai_3d").strip()
        i_dir = os.environ.get(ENV_I3S, r"K:\SteamLibrary\steamapps\common\BeamNG.drive.earth\data\lithuania\i3s_vilnius").strip()
        texconv = os.environ.get(ENV_TEXCONV, r"K:\SteamLibrary\steamapps\common\BeamNG.drive.earth\tools\texconv.exe").strip()

        meta_path = os.path.join(p_dir, "metadata.json")
        meshes_dir = os.path.join(p_dir, "meshes")
        if not (os.path.isfile(meta_path) and os.path.isdir(meshes_dir)):
            log.warning("pastataibld: missing metadata.json or meshes/ in %s", p_dir)
            _STATE = False
            return None

        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)

        # Build fast building -> obj_file map by scanning 'o bld_...' headers once
        bld_to_obj = {}
        for fn in sorted(os.listdir(meshes_dir)):
            if not fn.endswith(".obj"):
                continue
            fp = os.path.join(meshes_dir, fn)
            with open(fp, "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("o "):
                        bld_to_obj[line[2:].strip()] = fp

        blds = []
        for bid, info in meta.items():
            fp = bld_to_obj.get(bid)
            if not fp:
                continue
            blds.append((bid, float(info["lat"]), float(info["lon"]), info, fp))

        lats = np.array([b[1] for b in blds], dtype=np.float64)
        lons = np.array([b[2] for b in blds], dtype=np.float64)

        i3s_aabb = np.zeros((0, 4), dtype=np.float64)
        i3s_center = np.zeros((0, 3), dtype=np.float64)
        i3s_gres = np.zeros(0, dtype=np.int64)
        i3s_tres = np.zeros(0, dtype=np.int64)
        dz_offset = 0.2931
        if os.path.isdir(i_dir):
            man_p = os.path.join(i_dir, "manifest.json")
            sidx_p = os.path.join(i_dir, "spatial_index.json")
            cal_p = os.path.join(i_dir, "calibration.json")
            if os.path.isfile(cal_p):
                with open(cal_p, encoding="utf-8") as f:
                    dz_offset = float(json.load(f).get("dz_offset_m", 0.2931))
            src_nodes = ()
            if os.path.isfile(man_p):
                with open(man_p, encoding="utf-8") as f:
                    src_nodes = json.load(f).get("nodes", ())
            elif os.path.isfile(sidx_p):
                with open(sidx_p, encoding="utf-8") as f:
                    src_nodes = json.load(f).get("nodes", ())
            aabbs, centers, gids, tids = [], [], [], []
            for nd in src_nodes:
                oc = nd.get("obb_center") or (nd.get("obb") or {}).get("center")
                ab = nd.get("aabb_3857")
                if oc is not None and ab is not None:
                    aabbs.append((ab[0], ab[1], ab[3], ab[4]))
                    centers.append(oc)
                    gids.append(int(nd["geom_resource"]))
                    tids.append(int(nd["tex_resource"]))
            if aabbs:
                i3s_aabb = np.asarray(aabbs, dtype=np.float64)
                i3s_center = np.asarray(centers, dtype=np.float64)
                i3s_gres = np.asarray(gids, dtype=np.int64)
                i3s_tres = np.asarray(tids, dtype=np.int64)

        _TO_3857 = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
        _FROM_3857 = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)
        _STATE = {
            "p_dir": p_dir,
            "i_dir": i_dir,
            "texconv": texconv if os.path.isfile(texconv) else None,
            "blds": blds,
            "lats": lats,
            "lons": lons,
            "i3s_count": len(i3s_gres),
            "i3s_aabb": i3s_aabb,
            "i3s_center": i3s_center,
            "i3s_gres": i3s_gres,
            "i3s_tres": i3s_tres,
            "dz": dz_offset,
        }
        log.info("pastataibld: indexed %d Pastatai_3D buildings, %d I3S nodes (compact)", len(blds), len(i3s_gres))
        return _STATE


def _parse_obj_subset(obj_path, want_bids):
    """Parse only requested buildings from one node_*.obj file."""
    all_v = []
    cur_bid = None
    cur_f = []
    out = {}
    with open(obj_path, "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("o "):
                if cur_bid in want_bids and cur_f:
                    out[cur_bid] = cur_f
                cur_bid = line[2:].strip()
                cur_f = [] if cur_bid in want_bids else None
            elif line.startswith("v "):
                p = line.split()
                all_v.append((float(p[1]), float(p[2]), float(p[3])))
            elif cur_f is not None and line.startswith("f "):
                ps = line.split()[1:]
                idx = [int(x.split("/")[0]) - 1 for x in ps]
                if len(idx) == 3:
                    cur_f.append((idx[0], idx[1], idx[2]))
                elif len(idx) > 3:
                    for k in range(1, len(idx) - 1):
                        cur_f.append((idx[0], idx[k], idx[k + 1]))
    if cur_bid in want_bids and cur_f:
        out[cur_bid] = cur_f

    result = {}
    for bid, faces in out.items():
        used = sorted({vi for tri in faces for vi in tri})
        vmap = {vi: i for i, vi in enumerate(used)}
        verts = np.array([all_v[vi] for vi in used], dtype=np.float64)
        tris = np.array([(vmap[a], vmap[b], vmap[c]) for a, b, c in faces], dtype=np.int64)
        result[bid] = (verts, tris)
    return result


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


_I3S_BASE_URL = "https://opencity.idvilnius.lt/server/rest/services/3D/Vilnius_mesh_2022/SceneServer/layers/0/nodes"


def _ensure_i3s_resource(url, out_path):
    if os.path.isfile(out_path):
        return True
    import gzip
    import urllib.request
    import netfetch
    try:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": "BeamNG.Earth/1.0", "Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req, timeout=15, context=netfetch.windows_ssl_context()) as r:
            data = r.read()
            if data[:2] == b"\x1f\x8b":
                data = gzip.decompress(data)
        tmp = staging.tmp_for(out_path)
        with open(tmp, "wb") as f:
            f.write(data)
        staging.replace(tmp, out_path)
        return True
    except Exception as ex:
        log.debug("pastataibld fetch %s failed: %s", url, ex)
        return False


def _load_i3s_chunks(state, frame, x0, y0, box_3857):
    bx0, by0, bx1, by1 = box_3857
    g_dir = os.path.join(state["i_dir"], "geom")
    t_dir = os.path.join(state["i_dir"], "tex")
    dz = state["dz"]
    ab = state["i3s_aabb"]
    if len(ab) == 0:
        return []
    hits = np.flatnonzero((ab[:, 2] >= bx0) & (ab[:, 0] <= bx1) & (ab[:, 3] >= by0) & (ab[:, 1] <= by1))
    chunks = []
    for idx in hits:
        gid = int(state["i3s_gres"][idx])
        tid = int(state["i3s_tres"][idx])
        gp = os.path.join(g_dir, f"{gid}.bin")
        tp = os.path.join(t_dir, f"{tid}.jpg")
        if not _ensure_i3s_resource(f"{_I3S_BASE_URL}/{gid}/geometries/0", gp):
            continue
        if not _ensure_i3s_resource(f"{_I3S_BASE_URL}/{tid}/textures/0", tp):
            continue
        with open(gp, "rb") as f:
            pos_3857, uv_raw = _decode_i3s_buffer0(f.read(), state["i3s_center"][idx])
        lo, la = _FROM_3857.transform(pos_3857[:, 0], pos_3857[:, 1])
        e, n, u = frame.geodetic_to_enu(la, lo, pos_3857[:, 2] - dz)
        p_loc = np.column_stack((e - x0, n - y0, u)).astype(np.float32)
        ntri = len(p_loc) // 3
        p3 = p_loc[: ntri * 3].reshape(ntri, 3, 3)
        uv3 = uv_raw[: ntri * 3].reshape(ntri, 3, 2)
        fn = np.cross(p3[:, 1] - p3[:, 0], p3[:, 2] - p3[:, 0])
        fl = np.linalg.norm(fn, axis=1, keepdims=True)
        ok = fl[:, 0] > 1e-6
        p3, uv3, fn = p3[ok], uv3[ok], (fn[ok] / fl[ok]).astype(np.float32)
        tex = np.asarray(Image.open(tp).convert("RGB"), dtype=np.uint8)
        t_min, t_max = p3.min(axis=1), p3.max(axis=1)
        chunks.append({
            "p3": p3, "uv3": uv3, "fn": fn,
            "t_min": t_min, "t_max": t_max,
            "aabb_min": t_min.min(axis=0), "aabb_max": t_max.max(axis=0),
            "tex": tex,
        })
    return chunks


def _extract_building_patches(P, T, is_street_near):
    """Group co-planar triangles of one building into planar wall & roof patches."""
    v0, v1, v2 = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    cross = np.cross(v1 - v0, v2 - v0)
    areas = 0.5 * np.linalg.norm(cross, axis=1)
    valid = areas > 0.05
    normals = np.zeros_like(cross, dtype=np.float64)
    normals[valid] = cross[valid] / (2.0 * areas[valid, None])

    groups = {}
    for ti in np.where(valid)[0]:
        n = normals[ti]
        if n[2] < -0.5:
            continue  # skip underside floor
        is_roof = n[2] > 0.3
        d = float(np.dot(n, v0[ti]))
        key = (is_roof, round(n[0] * 6), round(n[1] * 6), round(n[2] * 6), round(d * 0.7))
        groups.setdefault(key, []).append(ti)

    patches = []
    for (is_roof, *_), tri_list in groups.items():
        ti_arr = np.array(tri_list, dtype=np.int64)
        area = float(areas[ti_arr].sum())
        if area < 2.0:
            continue
        n = normals[ti_arr].mean(axis=0)
        nl = float(np.linalg.norm(n))
        if nl < 1e-6:
            continue
        n /= nl
        up = np.array([0.0, 0.0, 1.0]) if abs(n[2]) < 0.85 else np.array([0.0, 1.0, 0.0])
        u_ax = np.cross(up, n)
        u_ax /= max(1e-8, float(np.linalg.norm(u_ax)))
        v_ax = np.cross(n, u_ax)
        pts = P[T[ti_arr].reshape(-1)]
        u_c = pts @ u_ax
        v_c = pts @ v_ax
        d_c = float(np.median(pts @ n))
        u_min, u_max = float(u_c.min()), float(u_c.max())
        v_min, v_max = float(v_c.min()), float(v_c.max())
        w_m, h_m = u_max - u_min, v_max - v_min
        if w_m < 0.8 or h_m < 0.8 or area < 1.5:
            continue
        patches.append({
            "tris": ti_arr, "is_roof": is_roof, "area": area,
            "n": n, "u_ax": u_ax, "v_ax": v_ax, "d": d_c,
            "u_min": u_min, "v_min": v_min, "w_m": w_m, "h_m": h_m,
            "px_per_m": (5.0 if is_street_near and not is_roof else 2.5),
        })
    return patches


def _bake_patch(patch, i3s_chunks, pw, ph):
    """Fast barycentric planar rasterizer of I3S triangles onto one patch."""
    n, u_ax, v_ax, d = patch["n"], patch["u_ax"], patch["v_ax"], patch["d"]
    u_min, v_min, w_m, h_m = patch["u_min"], patch["v_min"], patch["w_m"], patch["h_m"]
    depth_tol = 4.0 if patch["is_roof"] else 2.5

    corners = np.array([
        n * d + u_ax * u_min + v_ax * v_min,
        n * d + u_ax * (u_min + w_m) + v_ax * v_min,
        n * d + u_ax * u_min + v_ax * (v_min + h_m),
        n * d + u_ax * (u_min + w_m) + v_ax * (v_min + h_m),
    ], dtype=np.float32)
    pmin = corners.min(axis=0) - depth_tol
    pmax = corners.max(axis=0) + depth_tol

    rgb_buf = np.zeros((ph, pw, 3), dtype=np.uint8)
    best_depth = np.full((ph, pw), 1e9, dtype=np.float32)
    hit_mask = np.zeros((ph, pw), dtype=bool)

    n32 = n.astype(np.float32)
    u32 = u_ax.astype(np.float32)
    v32 = v_ax.astype(np.float32)
    sx = np.float32(pw / w_m)
    sy = np.float32(ph / h_m)
    v_top = np.float32(v_min + h_m)

    for ch in i3s_chunks:
        if np.any(ch["aabb_max"] < pmin) or np.any(ch["aabb_min"] > pmax):
            continue
        sel = np.all(ch["t_max"] >= pmin, axis=1) & np.all(ch["t_min"] <= pmax, axis=1) & ((ch["fn"] @ n32) > 0.15)
        if not sel.any():
            continue
        p3 = ch["p3"][sel]
        uv3 = ch["uv3"][sel]
        tex = ch["tex"]
        th, tw = tex.shape[:2]

        du = (p3 @ u32 - u_min) * sx
        dv = (v_top - (p3 @ v32)) * sy
        dd = np.abs(p3 @ n32 - d)

        ok = (
            (dd.min(axis=1) <= depth_tol)
            & (du.max(axis=1) >= 0.0) & (du.min(axis=1) < pw)
            & (dv.max(axis=1) >= 0.0) & (dv.min(axis=1) < ph)
        )
        if not ok.any():
            continue
        du, dv, dd, uv3 = du[ok], dv[ok], dd[ok], uv3[ok]

        # Rasterize filled triangles via barycentric coordinates over each triangle's clamped pixel bbox
        x0, x1, x2 = du[:, 0], du[:, 1], du[:, 2]
        y0, y1, y2 = dv[:, 0], dv[:, 1], dv[:, 2]
        d0, d1, d2 = dd[:, 0], dd[:, 1], dd[:, 2]
        u0, u1, u2 = uv3[:, 0, 0], uv3[:, 1, 0], uv3[:, 2, 0]
        v0, v1, v2 = uv3[:, 0, 1], uv3[:, 1, 1], uv3[:, 2, 1]

        denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        valid_tri = np.abs(denom) > 1e-4
        if not valid_tri.any():
            continue

        ix_min = np.clip(np.floor(np.minimum(np.minimum(x0, x1), x2)).astype(np.int32), 0, pw - 1)
        ix_max = np.clip(np.ceil(np.maximum(np.maximum(x0, x1), x2)).astype(np.int32), 0, pw - 1)
        iy_min = np.clip(np.floor(np.minimum(np.minimum(y0, y1), y2)).astype(np.int32), 0, ph - 1)
        iy_max = np.clip(np.ceil(np.maximum(np.maximum(y0, y1), y2)).astype(np.int32), 0, ph - 1)

        tw1 = tw - 1
        th1 = th - 1

        # Fast vectorized 7-point splat for small/medium triangles (<= 4x4 px — ~98% of L-1 photogrammetry tris)
        small = valid_tri & ((ix_max - ix_min) <= 4) & ((iy_max - iy_min) <= 4)
        if small.any():
            x0s, x1s, x2s = x0[small], x1[small], x2[small]
            y0s, y1s, y2s = y0[small], y1[small], y2[small]
            d0s, d1s, d2s = d0[small], d1[small], d2[small]
            u0s, u1s, u2s = u0[small], u1[small], u2[small]
            v0s, v1s, v2s = v0[small], v1[small], v2[small]
            px_a = np.concatenate((
                np.clip(np.floor((x0s + x1s + x2s) / 3.0).astype(np.int32), 0, pw - 1),
                np.clip(np.floor(x0s).astype(np.int32), 0, pw - 1),
                np.clip(np.floor(x1s).astype(np.int32), 0, pw - 1),
                np.clip(np.floor(x2s).astype(np.int32), 0, pw - 1),
                np.clip(np.floor((x0s + x1s) * 0.5).astype(np.int32), 0, pw - 1),
                np.clip(np.floor((x1s + x2s) * 0.5).astype(np.int32), 0, pw - 1),
                np.clip(np.floor((x2s + x0s) * 0.5).astype(np.int32), 0, pw - 1),
            ))
            py_a = np.concatenate((
                np.clip(np.floor((y0s + y1s + y2s) / 3.0).astype(np.int32), 0, ph - 1),
                np.clip(np.floor(y0s).astype(np.int32), 0, ph - 1),
                np.clip(np.floor(y1s).astype(np.int32), 0, ph - 1),
                np.clip(np.floor(y2s).astype(np.int32), 0, ph - 1),
                np.clip(np.floor((y0s + y1s) * 0.5).astype(np.int32), 0, ph - 1),
                np.clip(np.floor((y1s + y2s) * 0.5).astype(np.int32), 0, ph - 1),
                np.clip(np.floor((y2s + y0s) * 0.5).astype(np.int32), 0, ph - 1),
            ))
            pd_a = np.concatenate(((d0s + d1s + d2s) / 3.0, d0s, d1s, d2s, (d0s + d1s) * 0.5, (d1s + d2s) * 0.5, (d2s + d0s) * 0.5))
            pu_a = np.concatenate(((u0s + u1s + u2s) / 3.0, u0s, u1s, u2s, (u0s + u1s) * 0.5, (u1s + u2s) * 0.5, (u2s + u0s) * 0.5))
            pv_a = np.concatenate(((v0s + v1s + v2s) / 3.0, v0s, v1s, v2s, (v0s + v1s) * 0.5, (v1s + v2s) * 0.5, (v2s + v0s) * 0.5))
            ok_s = (pd_a <= depth_tol) & (pd_a < best_depth[py_a, px_a])
            if ok_s.any():
                py_s, px_s = py_a[ok_s], px_a[ok_s]
                tx_s = np.clip((pu_a[ok_s] * tw1).astype(np.int32), 0, tw1)
                ty_s = np.clip((pv_a[ok_s] * th1).astype(np.int32), 0, th1)
                best_depth[py_s, px_s] = pd_a[ok_s]
                rgb_buf[py_s, px_s] = tex[ty_s, tx_s]
                hit_mask[py_s, px_s] = True

        # Exact barycentric rasterizer for larger triangles (> 4x4 px)
        idxs = np.flatnonzero(valid_tri & (~small))
        for i in idxs:
            xa, xb = int(ix_min[i]), int(ix_max[i]) + 1
            ya, yb = int(iy_min[i]), int(iy_max[i]) + 1
            if xa >= xb or ya >= yb:
                continue
            px = np.arange(xa, xb, dtype=np.float32)[None, :] + 0.5
            py = np.arange(ya, yb, dtype=np.float32)[:, None] + 0.5
            inv = 1.0 / denom[i]
            w0 = ((y1[i] - y2[i]) * (px - x2[i]) + (x2[i] - x1[i]) * (py - y2[i])) * inv
            w1 = ((y2[i] - y0[i]) * (px - x2[i]) + (x0[i] - x2[i]) * (py - y2[i])) * inv
            w2 = 1.0 - w0 - w1
            inside = (w0 >= -0.02) & (w1 >= -0.02) & (w2 >= -0.02)
            if not inside.any():
                continue
            dep = w0 * d0[i] + w1 * d1[i] + w2 * d2[i]
            sub_best = best_depth[ya:yb, xa:xb]
            better = inside & (dep <= depth_tol) & (dep < sub_best)
            if not better.any():
                continue
            tu = w0[better] * u0[i] + w1[better] * u1[i] + w2[better] * u2[i]
            tv = w0[better] * v0[i] + w1[better] * v1[i] + w2[better] * v2[i]
            tx = np.clip((tu * tw1).astype(np.int32), 0, tw1)
            ty = np.clip((tv * th1).astype(np.int32), 0, th1)
            sub_best[better] = dep[better]
            rgb_buf[ya:yb, xa:xb][better] = tex[ty, tx]
            hit_mask[ya:yb, xa:xb][better] = True

    cov = float(hit_mask.mean())
    if cov < 0.25:
        return None, cov
    # Fill unhit pixels with patch median before TELEA so edges/battlements never bleed pure black
    miss = (~hit_mask).astype(np.uint8) * 255
    if miss.any():
        rgb_buf[~hit_mask] = np.median(rgb_buf[hit_mask], axis=0).astype(np.uint8)
        bgr = cv2.cvtColor(rgb_buf, cv2.COLOR_RGB2BGR)
        bgr = cv2.inpaint(bgr, miss, 6, cv2.INPAINT_TELEA)
        rgb_buf = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    return rgb_buf, cov


def _pack_shelf(sizes, atlas_size, gutter=4):
    order = sorted(sizes, key=lambda s: (-s[2], -s[1]))
    placed = {}
    x, y, row_h = gutter, gutter, 0
    for idx, pw, ph in order:
        if x + pw + gutter > atlas_size:
            x = gutter
            y += row_h + gutter
            row_h = 0
        if y + ph + gutter > atlas_size:
            continue
        placed[idx] = (x, y, pw, ph)
        x += pw + gutter
        row_h = max(row_h, ph)
    return placed


def _postprocess_and_encode_dds(atlas_rgb, color_png, dds_out, texconv_exe):
    x = np.arange(256, dtype=np.float32) / 255.0
    lut = np.clip(np.round((x - 0.045 * np.sin(2.0 * np.pi * x)) * 255.0), 0, 255).astype(np.uint8)
    im = Image.fromarray(lut[atlas_rgb], mode="RGB")
    im = ImageEnhance.Contrast(im).enhance(1.18)
    im = ImageEnhance.Color(im).enhance(1.20)
    im.save(color_png, format="PNG")
    if texconv_exe and os.path.isfile(texconv_exe):
        subprocess.run(
            [texconv_exe, "-f", "BC1_UNORM_SRGB", "-srgb", "-m", "0", "-y", "-o", os.path.dirname(dds_out), color_png],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        os.remove(color_png)
    else:
        import imagery
        imagery.write_dds(dds_out, np.asarray(im, dtype=np.uint8))
        os.remove(color_png)


def _assemble_and_save(bld_geoms, placed, atlas_size, mat_name, x0, y0, c_npz=None, stream_cache=None):
    mats = [mat_name] if placed else []
    mat_idx_map = {m: i for i, m in enumerate(mats)}
    out_P, out_UV, out_M, out_C = [], [], [], []

    for P, tris, cls, baked_patches in bld_geoms:
        tri_to_patch = {}
        for p_id, p in baked_patches:
            if p_id in placed:
                for ti in p["tris"]:
                    tri_to_patch[int(ti)] = (p_id, p)

        v0, v1, v2 = P[tris[:, 0]], P[tris[:, 1]], P[tris[:, 2]]
        fn = np.cross(v1 - v0, v2 - v0)
        fl = np.linalg.norm(fn, axis=1, keepdims=True)
        fl = np.where(fl < 1e-8, 1.0, fl)
        fn = fn / fl

        tint = cls["tint"]
        c_fb = (int(tint[0] * 255), int(tint[1] * 255), int(tint[2] * 255), 255)
        c_wh = (255, 255, 255, 255)

        for ti in range(len(tris)):
            pts = P[tris[ti]]
            if ti in tri_to_patch:
                p_id, p = tri_to_patch[ti]
                ax, ay, pw, ph = placed[p_id]
                u_l = np.clip((pts @ p["u_ax"] - p["u_min"]) / p["w_m"], 0.0, 1.0)
                v_l = np.clip((p["v_min"] + p["h_m"] - (pts @ p["v_ax"])) / p["h_m"], 0.0, 1.0)
                u_a = (ax + 0.5 + u_l * max(1, pw - 1)) / float(atlas_size)
                v_a = 1.0 - (ay + 0.5 + v_l * max(1, ph - 1)) / float(atlas_size)
                out_P.append(pts)
                out_UV.append(np.column_stack((u_a, v_a)))
                out_M.append(mat_idx_map[mat_name])
                out_C.append([c_wh, c_wh, c_wh])
            else:
                is_roof = fn[ti, 2] > 0.3
                mn = cls["roof_mat"] if is_roof else cls["wall_mat"]
                if mn not in mat_idx_map:
                    mat_idx_map[mn] = len(mats)
                    mats.append(mn)
                if is_roof:
                    uv_t = np.column_stack(((pts[:, 0] + x0) / UV_HORIZ_M, (pts[:, 1] + y0) / UV_HORIZ_M))
                else:
                    horiz = (pts[:, 0] + x0) if abs(fn[ti, 1]) >= abs(fn[ti, 0]) else (pts[:, 1] + y0)
                    uv_t = np.column_stack((horiz / UV_HORIZ_M, pts[:, 2] / FLOOR_H_M))
                out_P.append(pts)
                out_UV.append(uv_t)
                out_M.append(mat_idx_map[mn])
                out_C.append([c_fb, c_fb, c_fb])

    if not out_P:
        return None

    P_all = np.vstack(out_P).astype(np.float32)
    UV_all = np.vstack(out_UV).astype(np.float32)
    M_all = np.array(out_M, dtype=np.int64)
    C_all = np.array(out_C, dtype=np.uint8).reshape(-1, 4)
    n_tris = len(M_all)

    tris_per_part = MAX_VERTS_PART // 3
    meshes = []
    for s_i in range(0, n_tris, tris_per_part):
        if len(meshes) >= MAX_PARTS:
            break
        e_i = min(n_tris, s_i + tris_per_part)
        P_p = P_all[s_i * 3 : e_i * 3]
        UV_p = UV_all[s_i * 3 : e_i * 3]
        C_p = C_all[s_i * 3 : e_i * 3]
        M_p = M_all[s_i:e_i]
        T_p = np.arange((e_i - s_i) * 3, dtype=np.int64).reshape(-1, 3)
        meshes.append((P_p, UV_p, T_p, M_p, tuple(mats), C_p))

    if c_npz and stream_cache:
        try:
            os.makedirs(stream_cache, exist_ok=True)
            save_kw = {"n_parts": np.array(len(meshes), dtype=np.int64)}
            for p_i, m in enumerate(meshes):
                save_kw[f"P_{p_i}"] = m[0]
                save_kw[f"UV_{p_i}"] = m[1]
                save_kw[f"T_{p_i}"] = m[2]
                save_kw[f"M_{p_i}"] = m[3]
                save_kw[f"mats_{p_i}"] = np.array(m[4])
                save_kw[f"C_{p_i}"] = m[5]
            tmp_n = staging.tmp_for(c_npz) + ".npz"
            np.savez(tmp_n, **save_kw)
            staging.replace(tmp_n, c_npz)
        except OSError as ex:
            log.debug("pastataibld cache write %s: %s", c_npz, ex)
    return meshes


def _bake_tier2_for_tile(state, frame, x0, y0, la_corners, lo_corners, bld_raw, road_pts, mat_name, tile_tag, key8, key16, stream_cache, c_dds, c_npz, out_dir=None, dds_name=None, vfs_dir=None):
    try:
        mx_c, my_c = _TO_3857.transform(lo_corners, la_corners)
        box_3857 = (float(mx_c.min()) - 25.0, float(my_c.min()) - 25.0, float(mx_c.max()) + 25.0, float(my_c.max()) + 25.0)
        i3s_chunks = _load_i3s_chunks(state, frame, x0, y0, box_3857) if state["i3s_count"] > 0 else []

        bld_geoms = []
        all_baked_patches = []
        sizes = []
        for P_out, P_bake, tris, cls, near_road in bld_raw:
            baked_patches = []
            if i3s_chunks:
                patches = _extract_building_patches(P_bake, tris, near_road)
                tot_a = sum(p["area"] for p in patches)
                hit_a = 0.0
                cand = []
                for p in patches:
                    pw = int(np.clip(round(p["w_m"] * p["px_per_m"]), 16, 256))
                    ph = int(np.clip(round(p["h_m"] * p["px_per_m"]), 16, 256))
                    rgb, cov = _bake_patch(p, i3s_chunks, pw, ph)
                    if rgb is not None and cov >= 0.45:
                        hit_a += p["area"]
                        cand.append((p, rgb, pw, ph))
                if tot_a > 0.0 and (hit_a / tot_a) >= 0.75:
                    for p, rgb, pw, ph in cand:
                        p_id = len(all_baked_patches)
                        all_baked_patches.append((p, rgb, pw, ph))
                        sizes.append((p_id, pw, ph))
                        baked_patches.append((p_id, p))
            bld_geoms.append((P_out, tris, cls, baked_patches))
        if i3s_chunks:
            del i3s_chunks
            import gc
            gc.collect()

        atlas_size = 1024 if len(sizes) <= 45 else 2048
        placed = _pack_shelf(sizes, atlas_size, gutter=4) if sizes else {}

        bld_faces = None
        if placed:
            atlas = np.zeros((atlas_size, atlas_size, 3), dtype=np.uint8)
            for p_id, (ax, ay, pw, ph) in placed.items():
                _, rgb, _, _ = all_baked_patches[p_id]
                atlas[ay : ay + ph, ax : ax + pw] = rgb
                atlas[max(0, ay - 4) : ay, ax : ax + pw] = rgb[0:1]
                atlas[ay + ph : min(atlas_size, ay + ph + 4), ax : ax + pw] = rgb[-1:]
                atlas[ay : ay + ph, max(0, ax - 4) : ax] = rgb[:, 0:1]
                atlas[ay : ay + ph, ax + pw : min(atlas_size, ax + pw + 4)] = rgb[:, -1:]
            work_dir = out_dir or stream_cache
            os.makedirs(work_dir, exist_ok=True)
            dds_target = os.path.join(out_dir, dds_name) if (out_dir and dds_name) else os.path.join(work_dir, f"{key16}.color.dds")
            color_png = os.path.join(work_dir, os.path.splitext(os.path.basename(dds_target))[0] + ".png")
            _postprocess_and_encode_dds(atlas, color_png, dds_target, state["texconv"])
            if out_dir and vfs_dir and dds_name:
                bld_faces = {mat_name: {"texture": f"{vfs_dir}/{dds_name}"}}
            if c_dds and os.path.abspath(dds_target) != os.path.abspath(c_dds):
                os.makedirs(stream_cache, exist_ok=True)
                tmp_d = staging.tmp_for(c_dds)
                shutil.copyfile(dds_target, tmp_d)
                staging.replace(tmp_d, c_dds)

        meshes = _assemble_and_save(bld_geoms, placed, atlas_size, mat_name, x0, y0, c_npz=c_npz, stream_cache=stream_cache)
        log.info("pastataibld: baked %s (%d bldgs, %d patches, %dpx atlas)", tile_tag, len(bld_geoms), len(placed), atlas_size)
        return meshes, bld_faces
    except Exception as ex:
        log.debug("pastataibld bg bake %s failed: %s", tile_tag, ex)
        return None, None
    finally:
        with _BG_LOCK:
            _BG_INFLIGHT.discard(key16)


def _submit_bg_bake(key16, fn, *args):
    global _BG_EXEC
    with _BG_LOCK:
        if key16 in _BG_INFLIGHT:
            return
        _BG_INFLIGHT.add(key16)
        if _BG_EXEC is None:
            from concurrent.futures import ThreadPoolExecutor
            _BG_EXEC = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pastatai_bg")
    _BG_EXEC.submit(fn, *args)


def build_tile(frame, tx, ty, ground, lines, out_dir, vfs_dir, cache_dir=None, sync_bake=None):
    """Build real-time 2-tier Pastatai_3D LoD2/LoD3 meshes for road tile (tx, ty).
    On cold tiles (sync_bake=False), returns instant Tier-1 PBR geometry (<50 ms) so earthd never stalls,
    while baking Tier-2 photomesh textures in a background thread pool into cache/facades_stream.
    """
    state = _get_state()
    if not state:
        return None, None
    if sync_bake is None:
        sync_bake = os.environ.get("BNE_VILNIUS_STREAM_SYNC", "0").strip() == "1"

    import roads
    import vilnius_classifier as vc

    x0, y0, x1, y1 = roads.tile_bbox(tx, ty)
    la_corners, lo_corners, _ = frame.enu_to_geodetic(
        np.array([x0, x1, x0, x1]), np.array([y0, y0, y1, y1]), np.zeros(4)
    )
    s, n = float(la_corners.min()), float(la_corners.max())
    w, e = float(lo_corners.min()), float(lo_corners.max())

    in_tile = np.where(
        (state["lats"] >= s) & (state["lats"] <= n) & (state["lons"] >= w) & (state["lons"] <= e)
    )[0]
    if len(in_tile) == 0:
        return None, None

    tile_tag = re.sub(r"[^A-Za-z0-9_]", "_", f"{tx}" if ty is None else f"{tx}_{ty}")
    h = hashlib.sha256()
    h.update(f"stream_v{CACHE_VERSION}:{tile_tag}:{len(in_tile)}:{state['dz']:.4f}".encode())
    for idx in in_tile[:64]:
        h.update(state["blds"][int(idx)][0].encode())
    key16 = h.hexdigest()[:16]
    key8 = key16[:8]

    mat_name = f"bne_vstr_{tile_tag}_{key8}"
    dds_name = f"bldvstr_{tile_tag}_{key8}.color.dds"
    persist_root = os.environ.get("BNGE_CACHE_DIR") or cache_dir
    stream_cache = os.path.join(persist_root, "facades_stream") if persist_root else None
    c_dds = os.path.join(stream_cache, f"{key16}.color.dds") if stream_cache else None
    c_npz = os.path.join(stream_cache, f"{key16}.npz") if stream_cache else None

    if c_npz and os.path.isfile(c_npz):
        try:
            z = np.load(c_npz, allow_pickle=False)
            bld_faces = None
            if c_dds and os.path.isfile(c_dds):
                os.makedirs(out_dir, exist_ok=True)
                shutil.copyfile(c_dds, os.path.join(out_dir, dds_name))
                bld_faces = {mat_name: {"texture": f"{vfs_dir}/{dds_name}"}}
            n_parts = int(z["n_parts"])
            meshes = []
            for p_i in range(n_parts):
                mats_p = tuple(str(x) for x in z[f"mats_{p_i}"])
                C_p = z[f"C_{p_i}"] if f"C_{p_i}" in z else None
                meshes.append((z[f"P_{p_i}"], z[f"UV_{p_i}"], z[f"T_{p_i}"], z[f"M_{p_i}"], mats_p, C_p))
            return meshes, bld_faces
        except Exception as ex:
            log.debug("pastataibld cache read %s: %s", key16, ex)

    # Group requested buildings by source node_*.obj
    by_obj = {}
    bld_info_map = {}
    for idx in in_tile:
        bid, bla, blo, info, fp = state["blds"][int(idx)]
        by_obj.setdefault(fp, set()).add(bid)
        bld_info_map[bid] = (bla, blo, info)

    road_pts = None
    if lines:
        rlist = [np.asarray(ln, dtype=np.float64)[:, :2] for ln in lines if len(ln)]
        if rlist:
            road_pts = np.vstack(rlist)

    # Build seated tile-local geometry (fast: <50 ms) using exact WGS84 EnuFrame + unshifted bake coords
    import geodesy
    vc_frame = geodesy.EnuFrame(vc.ORIGIN_LAT, vc.ORIGIN_LON, 0.0)
    bld_raw = []
    for fp, want_bids in by_obj.items():
        parsed = _parse_obj_subset(fp, want_bids)
        for bid, (verts_loc, tris) in parsed.items():
            bla, blo, info = bld_info_map[bid]
            la_v, lo_v, _ = vc_frame.enu_to_geodetic(verts_loc[:, 0], verts_loc[:, 1], np.zeros(len(verts_loc)))
            gz_pts = np.asarray(ground(np.array([bla, la_v.min(), la_v.max()]), np.array([blo, lo_v.min(), lo_v.max()])), dtype=np.float64)
            gz = float(gz_pts.min())
            z_min = float(verts_loc[:, 2].min())
            # Bake at true unshifted Pastatai_3D elevation so textures match Vilnius_mesh_2022 on slopes
            eb, nb, ub = frame.geodetic_to_enu(la_v, lo_v, verts_loc[:, 2])
            P_bake = np.column_stack((eb - x0, nb - y0, ub))
            # Seat rendered mesh cleanly onto terrain with -1.5m skirt (clamp small shifts so hills stay aligned)
            dz_seat = gz - z_min
            z_seated = verts_loc[:, 2] + dz_seat
            z_seated = np.where(z_seated <= gz + 0.35, z_seated - 1.5, z_seated)
            e_v, n_v, u_v = frame.geodetic_to_enu(la_v, lo_v, z_seated)
            P_out = np.column_stack((e_v - x0, n_v - y0, u_v))

            near_road = True
            if road_pts is not None and len(road_pts):
                bc = P_out[:, :2].mean(axis=0) + (x0, y0)
                near_road = float(np.min(np.hypot(road_pts[:, 0] - bc[0], road_pts[:, 1] - bc[1]))) <= 65.0

            cls = vc.classify_building(
                bid, bla, blo, float(info.get("height_m", 10.0)),
                year=info.get("statybos_metai"), building_type=info.get("building_type", ""),
            )
            bld_raw.append((P_out, P_bake, tris, cls, near_road))

    if sync_bake:
        with _BG_LOCK:
            _BG_INFLIGHT.add(key16)
        return _bake_tier2_for_tile(
            state, frame, x0, y0, la_corners, lo_corners, bld_raw, road_pts,
            mat_name, tile_tag, key8, key16, stream_cache, c_dds, c_npz,
            out_dir=out_dir, dds_name=dds_name, vfs_dir=vfs_dir,
        )

    # Non-blocking live path: return instant Tier-1 PBR geometry and queue Tier-2 photomesh bake in background
    if stream_cache and state["i3s_count"] > 0:
        _submit_bg_bake(
            key16, _bake_tier2_for_tile,
            state, frame, x0, y0, la_corners, lo_corners, bld_raw, road_pts,
            mat_name, tile_tag, key8, key16, stream_cache, c_dds, c_npz,
        )
        try:
            import revisit
            revisit.fault("pastataibld_tier1")
        except Exception:
            pass

    tier1_geoms = [(P_out, tris, cls, ()) for P_out, _, tris, cls, _ in bld_raw]
    meshes = _assemble_and_save(tier1_geoms, {}, 1024, mat_name, x0, y0)
    return meshes, None
