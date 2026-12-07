"""Phase 1: Ingest textureless LoD2/LoD3 vector buildings from 3d.vilnius.lt
(Hosted/Pastatai_3D ArcGIS I3S SceneServer) for Central Vilnius.

Writes per-node .obj meshes (with `o bld_<fid>` object groups) and metadata.json
into data/lithuania/pastatai_3d/ without touching data/lithuania/raw or terrarium/.
"""
import argparse
import concurrent.futures
import json
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.request

import numpy as np

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import vilnius_classifier as vc

ROOT_DIR = os.path.dirname(SCRIPT_DIR)
BASE_URL = "https://opencity.idvilnius.lt/server/rest/services/Hosted/Pastatai_3D/SceneServer/layers/0"
FORBIDDEN_LAYERS = ("Vizija_3D", "Projektiniai_pasiulymai", "Techniniai_projektai", "Leidimai_statyti")
DEFAULT_OUT = os.path.join(ROOT_DIR, "data", "lithuania", "pastatai_3d")


def _decode_str_attr(raw, fc):
    """Decode an I3S variable-length UTF-8 string attribute buffer."""
    if not raw or len(raw) < 8 + fc * 4:
        return None
    cnt = struct.unpack_from("<I", raw, 0)[0]
    if cnt < fc:
        return None
    counts = struct.unpack_from(f"<{fc}I", raw, 8)
    off = 8 + cnt * 4
    out = []
    for c in counts:
        out.append(raw[off : off + c].rstrip(b"\x00").decode("utf-8", errors="replace").strip())
        off += c
    return out


def fetch_cached(url, cache_path, retries=4):
    if cache_path and os.path.isfile(cache_path):
        with open(cache_path, "rb") as f:
            return f.read()
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "BeamNG.Earth-Vilnius/1.0"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
            if cache_path:
                os.makedirs(os.path.dirname(cache_path), exist_ok=True)
                tmp = f"{cache_path}.tmp.{os.getpid()}"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, cache_path)
            return data
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            last_err = e
        except Exception as e:
            last_err = e
        time.sleep(1.0 * (2 ** attempt))
    raise RuntimeError(f"Failed to fetch {url}: {last_err}")


def walk_nodepages(np_dir, bbox):
    """Scan nodepages until 404/empty and return leaf nodes intersecting bbox."""
    s, w, n, e = bbox
    margin = 0.002
    leaves = []
    page_idx = 0
    while True:
        cpath = os.path.join(np_dir, f"page_{page_idx:04d}.json")
        raw = fetch_cached(f"{BASE_URL}/nodepages/{page_idx}?f=json", cpath)
        if not raw:
            break
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            if os.path.isfile(cpath):
                os.remove(cpath)
            break
        nodes = data.get("nodes", [])
        if not nodes:
            break
        for nd in nodes:
            if nd.get("children"):
                continue
            geom = nd.get("mesh", {}).get("geometry", {})
            if geom.get("resource") is None or geom.get("vertexCount", 0) == 0:
                continue
            obb = nd.get("obb", {})
            cen = obb.get("center")
            if not cen or len(cen) < 3:
                continue
            lon, lat = float(cen[0]), float(cen[1])
            if (s - margin) <= lat <= (n + margin) and (w - margin) <= lon <= (e + margin):
                leaves.append(nd)
        page_idx += 1
    return leaves, page_idx


def decode_and_write_node(nd, nodes_dir, meshes_dir, bbox):
    """Fetch geometry + attributes for one leaf node and write a local-meter .obj."""
    gid = nd["mesh"]["geometry"]["resource"]
    aid = nd.get("mesh", {}).get("attribute", {}).get("resource", gid)
    nd_dir = os.path.join(nodes_dir, str(gid))

    geom_raw = fetch_cached(f"{BASE_URL}/nodes/{gid}/geometries/0", os.path.join(nd_dir, "geom0.bin"))
    a16_raw = fetch_cached(f"{BASE_URL}/nodes/{aid}/attributes/f_16/0", os.path.join(nd_dir, "f16.bin"))
    a17_raw = fetch_cached(f"{BASE_URL}/nodes/{aid}/attributes/f_17/0", os.path.join(nd_dir, "f17.bin"))
    a8_raw = fetch_cached(f"{BASE_URL}/nodes/{aid}/attributes/f_8/0", os.path.join(nd_dir, "f8.bin"))
    a32_raw = fetch_cached(f"{BASE_URL}/nodes/{aid}/attributes/f_32/0", os.path.join(nd_dir, "f32.bin"))

    if not geom_raw:
        return {}

    v_count, f_count = struct.unpack_from("<II", geom_raw, 0)
    expected = 8 + v_count * 36 + f_count * 16
    if len(geom_raw) != expected or v_count == 0 or f_count == 0:
        return {}

    pos_rel = np.frombuffer(geom_raw, dtype="<f4", count=v_count * 3, offset=8).reshape(v_count, 3)
    off_f = 8 + v_count * 36
    fids = np.frombuffer(geom_raw, dtype="<u8", count=f_count, offset=off_f)
    franges = np.frombuffer(geom_raw, dtype="<u4", count=f_count * 2, offset=off_f + f_count * 8).reshape(f_count, 2)

    yrs = np.frombuffer(a16_raw, dtype="<i2", count=f_count, offset=4) if a16_raw and len(a16_raw) >= 4 + f_count * 2 else None
    rens = np.frombuffer(a17_raw, dtype="<i2", count=f_count, offset=4) if a17_raw and len(a17_raw) >= 4 + f_count * 2 else None
    hs = np.frombuffer(a8_raw, dtype="<f8", count=f_count, offset=len(a8_raw) - f_count * 8) if a8_raw and len(a8_raw) >= f_count * 8 else None
    statuses = _decode_str_attr(a32_raw, f_count)

    obb_lon, obb_lat, obb_z = [float(v) for v in nd["obb"]["center"]]
    lons = obb_lon + pos_rel[:, 0].astype(np.float64)
    lats = obb_lat + pos_rel[:, 1].astype(np.float64)
    zs = obb_z + pos_rel[:, 2].astype(np.float64)

    s, w, n, e = bbox
    meta_out = {}
    obj_lines = []
    v_offset = 1
    n_tris_total = v_count // 3

    for i in range(f_count):
        f0, f1 = int(franges[i, 0]), int(franges[i, 1])
        if f0 > f1 or f1 >= n_tris_total:
            continue
        v0, v1 = f0 * 3, (f1 + 1) * 3
        blat = float(lats[v0:v1].mean())
        blon = float(lons[v0:v1].mean())
        if not (s <= blat <= n and w <= blon <= e):
            continue

        b_zs = zs[v0:v1].copy()
        z_max = float(b_zs.max())
        raw_h = float(hs[i]) if hs is not None else 0.0
        f8_h = raw_h if (np.isfinite(raw_h) and raw_h > 0.0) else None
        if f8_h is not None and (float(b_zs.min()) < (z_max - f8_h - 3.0) or float(b_zs.min()) < 10.0):
            b_zs = np.maximum(b_zs, z_max - f8_h)
        elif float(b_zs.min()) < 10.0:
            valid_z = b_zs[b_zs >= 10.0]
            if len(valid_z) > 0:
                b_zs = np.maximum(b_zs, float(valid_z.min()))

        bh = f8_h if f8_h is not None else float(b_zs.max() - b_zs.min())
        if not (2.5 <= bh <= 350.0):
            continue

        fid = int(fids[i])
        bkey = f"bld_{fid}"
        yr = int(yrs[i]) if yrs is not None and 1200 <= int(yrs[i]) <= 2030 else None
        # Existing buildings only: exclude under-construction (osta_statusas == "22") or future plans
        if statuses is not None and statuses[i] == "22":
            continue
        if yr is not None and yr > 2026:
            continue
        ren = int(rens[i]) if rens is not None and 1900 <= int(rens[i]) <= 2030 else None

        meta_out[bkey] = {
            "id": bkey,
            "lat": round(blat, 7),
            "lon": round(blon, 7),
            "height_m": round(bh, 2),
            "statybos_metai": yr,
            "renovated": ren,
        }

        obj_lines.append(f"o {bkey}\n")
        for idx_k, k in enumerate(range(v0, v1)):
            lx, ly = vc.latlon_to_local_m(float(lats[k]), float(lons[k]))
            obj_lines.append(f"v {lx:.3f} {ly:.3f} {float(b_zs[idx_k]):.3f}\n")
        nt = (v1 - v0) // 3
        for t in range(nt):
            a = v_offset + t * 3
            obj_lines.append(f"f {a} {a+1} {a+2}\n")
        v_offset += (v1 - v0)

    if meta_out:
        os.makedirs(meshes_dir, exist_ok=True)
        obj_path = os.path.join(meshes_dir, f"node_{gid}.obj")
        with open(obj_path, "w", encoding="utf-8") as f:
            f.writelines(obj_lines)
    return meta_out


def main():
    if "Hosted/Pastatai_3D/" not in BASE_URL or any(bad in BASE_URL for bad in FORBIDDEN_LAYERS):
        raise RuntimeError(f"Refusing non-existing-buildings SceneServer URL: {BASE_URL}")
    p = argparse.ArgumentParser(description="Ingest Hosted/Pastatai_3D LoD2 buildings for Vilnius")
    p.add_argument("--bbox", default="54.670,25.258,54.702,25.298", help="south,west,north,east")
    p.add_argument("--out-dir", default=DEFAULT_OUT)
    p.add_argument("--workers", type=int, default=8)
    args = p.parse_args()

    bbox = tuple(float(x) for x in args.bbox.split(","))
    np_dir = os.path.join(args.out_dir, "nodepages")
    nodes_dir = os.path.join(args.out_dir, "nodes")
    meshes_dir = os.path.join(args.out_dir, "meshes")

    print(f"[ingest] Scanning Pastatai_3D nodepages for bbox {bbox}...")
    leaves, total_pages = walk_nodepages(np_dir, bbox)
    print(f"[ingest] Scanned {total_pages} nodepages -> {len(leaves)} leaf nodes in bbox")

    all_meta = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(decode_and_write_node, nd, nodes_dir, meshes_dir, bbox) for nd in leaves]
        for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            m = fut.result()
            all_meta.update(m)
            if idx % 25 == 0 or idx == len(leaves):
                print(f"[ingest]   processed {idx}/{len(leaves)} nodes ({len(all_meta)} buildings)...", flush=True)

    meta_path = os.path.join(args.out_dir, "metadata.json")
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(all_meta, f, indent=2)

    with_year = sum(1 for v in all_meta.values() if v.get("statybos_metai") is not None)
    print(f"[ingest] Done: {len(all_meta)} buildings ({with_year} with STATMETAI year) -> {meta_path}")


if __name__ == "__main__":
    main()
