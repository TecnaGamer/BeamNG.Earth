#!/usr/bin/env python3
"""Fetch Lithuanian GRPK LiDAR building heights from the State Data Agency ArcGIS
FeatureServer (p525_90_pastat) and pack them into BeamNG.Earth z10 LoD2 shards.

Usage:
    python tools_lt_buildings.py --sav 13
    python tools_lt_buildings.py --sav 13,41
    python tools_lt_buildings.py --all
    python tools_lt_buildings.py --bbox 25.10,54.55,25.45,54.80
"""
import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import numpy as np

ROOT = r"K:\SteamLibrary\steamapps\common\BeamNG.drive.earth"
DEFAULT_OUT = os.path.join(ROOT, "data", "lithuania", "lod2", "lod2-lt")
QUERY_URL = (
    "https://services-eu1.arcgis.com/rHAjZpbf6qHK8UCL/arcgis/rest/services/"
    "p525_90_pastat/FeatureServer/0/query"
)
OUT_FIELDS = "OBJECTID,DtmZMedian,BsmZPCT10,BsmZPCT25,BsmZPCT90,BsmZIQR,BhmMedian,BhmMax,CovRatio"
ZOOM = 10
PAGE_SIZE = 2000
RECORD = np.dtype([("lat", "<i4"), ("lon", "<i4"), ("code", "<i2"), ("height", "<u2"), ("roof", "<u2")])


def tile_of(lat_arr, lon_arr, zoom=ZOOM):
    n = 1 << zoom
    r = np.radians(lat_arr)
    tx = ((lon_arr + 180.0) / 360.0 * n).astype(np.int32)
    ty = ((1.0 - np.arcsinh(np.tan(r)) / math.pi) / 2.0 * n).astype(np.int32)
    return tx, ty


def fetch_json(params, retries=5):
    url = QUERY_URL + "?" + urllib.parse.urlencode(params)
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "BeamNG.Earth-Vilnius-Prep/1.0"})
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if "error" in data:
                raise RuntimeError(f"ArcGIS error: {data['error']}")
            return data
        except (urllib.error.URLError, TimeoutError, RuntimeError, ValueError) as e:
            if attempt + 1 == retries:
                raise
            wait = min(30.0, 1.5 * (2 ** attempt))
            print(f"  Retry {attempt + 1}/{retries} after {e} (sleeping {wait:.1f}s)...", flush=True)
            time.sleep(wait)


def build_where(sav_arg, all_flag):
    if all_flag:
        return "1=1"
    codes = [c.strip() for c in sav_arg.split(",") if c.strip()]
    if not codes:
        return "1=1"
    if len(codes) == 1:
        return f"sav_kodas='{codes[0]}'"
    quoted = ",".join(f"'{c}'" for c in codes)
    return f"sav_kodas IN ({quoted})"


def parse_feature(feat, min_cov):
    cent = feat.get("centroid")
    if not cent:
        return None
    lon = cent.get("x")
    lat = cent.get("y")
    if lon is None or lat is None or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None

    a = feat.get("attributes") or {}
    cov = a.get("CovRatio")
    if cov is None or cov < min_cov:
        return None

    dtm_med = a.get("DtmZMedian")
    pct10 = a.get("BsmZPCT10")
    pct25 = a.get("BsmZPCT25")
    pct90 = a.get("BsmZPCT90")
    iqr = a.get("BsmZIQR")
    bhm_med = a.get("BhmMedian")
    bhm_max = a.get("BhmMax")

    h_p90 = (pct90 - dtm_med) if (pct90 is not None and dtm_med is not None) else None
    h_p25 = (pct25 - dtm_med) if (pct25 is not None and dtm_med is not None) else None
    h_base = h_p90 if h_p90 is not None else (bhm_med if bhm_med is not None else bhm_max)
    if h_base is None:
        return None

    is_flat = (
        iqr is not None
        and iqr < 0.45
        and pct90 is not None
        and pct10 is not None
        and (pct90 - pct10) < 1.2
        and h_base >= 3.5
    )

    if is_flat:
        h = h_p90 if h_p90 is not None else bhm_med
    elif h_p90 is not None and bhm_max is not None:
        h = min(bhm_max, h_p90 + 1.2)
    else:
        h = bhm_max if bhm_max is not None else (h_p90 if h_p90 is not None else bhm_med)

    if h is None or not math.isfinite(h) or not (1.5 <= h <= 350.0):
        return None

    code = 1000 if is_flat else 0
    if is_flat or h_p25 is None:
        roof_h = 0.0
    else:
        roof_h = min(max(0.0, h - max(h_p25, 1.5)), 200.0)

    return (
        int(round(lat * 1e6)),
        int(round(lon * 1e6)),
        code,
        int(round(h * 10.0)),
        int(round(roof_h * 10.0)),
    )


def main():
    ap = argparse.ArgumentParser(description="Build lod2-lt .npz shards from Lithuanian GRPK LiDAR building data.")
    ap.add_argument("--sav", default="13", help="Comma-separated sav_kodas filter (default: 13 = Vilnius city)")
    ap.add_argument("--all", action="store_true", help="Fetch all of Lithuania (~2.13M buildings)")
    ap.add_argument("--bbox", help="Optional WGS84 bbox W,S,E,N (e.g. 25.10,54.55,25.45,54.80)")
    ap.add_argument("--out", default=DEFAULT_OUT, help="Output shard folder (e.g. .../lod2/lod2-lt)")
    ap.add_argument("--min-cov", type=float, default=0.4, help="Minimum LiDAR CovRatio (default: 0.4)")
    args = ap.parse_args()

    base_where = build_where(args.sav, args.all)
    count_params = {"where": base_where, "returnCountOnly": "true", "f": "json"}
    if args.bbox:
        count_params.update({
            "geometry": args.bbox,
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
        })
    total_expected = fetch_json(count_params).get("count", 0)
    print(f"Querying where=({base_where}) {('bbox=' + args.bbox) if args.bbox else ''} -> {total_expected:,} source records", flush=True)

    rows = []
    seen_raw = 0
    last_oid = -1
    t0 = time.monotonic()

    while True:
        where_page = f"({base_where}) AND OBJECTID > {last_oid}"
        params = {
            "where": where_page,
            "outFields": OUT_FIELDS,
            "orderByFields": "OBJECTID ASC",
            "resultRecordCount": PAGE_SIZE,
            "returnGeometry": "false",
            "returnCentroid": "true",
            "outSR": "4326",
            "f": "json",
        }
        if args.bbox:
            params.update({
                "geometry": args.bbox,
                "geometryType": "esriGeometryEnvelope",
                "inSR": "4326",
            })

        data = fetch_json(params)
        feats = data.get("features") or []
        if not feats:
            break

        for feat in feats:
            oid = (feat.get("attributes") or {}).get("OBJECTID")
            if oid is not None and oid > last_oid:
                last_oid = oid
            rec = parse_feature(feat, args.min_cov)
            if rec is not None:
                rows.append(rec)

        seen_raw += len(feats)
        if seen_raw % 10000 < PAGE_SIZE or len(feats) < PAGE_SIZE:
            elapsed = max(0.1, time.monotonic() - t0)
            print(f"  Fetched {seen_raw:,}/{total_expected:,} ({len(rows):,} kept, {seen_raw / elapsed:.0f} rec/s)", flush=True)

        if len(feats) < PAGE_SIZE and not data.get("exceededTransferLimit"):
            break

    if not rows:
        print("No valid records kept; nothing written.", flush=True)
        return

    arr = np.array(rows, dtype=RECORD)
    lat_f = arr["lat"].astype(np.float64) / 1e6
    lon_f = arr["lon"].astype(np.float64) / 1e6
    tx, ty = tile_of(lat_f, lon_f, ZOOM)
    tile_keys = tx.astype(np.int64) * (1 << ZOOM) + ty

    os.makedirs(args.out, exist_ok=True)
    total_bytes = 0
    total_records = 0
    flat_count = 0
    shard_count = 0

    order = np.argsort(tile_keys, kind="stable")
    arr = arr[order]
    tile_keys = tile_keys[order]

    for sl in np.split(np.arange(len(tile_keys)), np.flatnonzero(np.diff(tile_keys)) + 1):
        sub = arr[sl]
        # Sort descending by height before deduplicating (lat//5, lon//5) so tallest part wins
        h_order = np.argsort(-sub["height"].astype(np.int32), kind="stable")
        sub = sub[h_order]
        dedup_key = (sub["lat"].astype(np.int64) // 5) * (1 << 32) + (sub["lon"].astype(np.int64) // 5)
        _, keep_idx = np.unique(dedup_key, return_index=True)
        sub = sub[np.sort(keep_idx)]

        x, y = divmod(int(tile_keys[sl[0]]), 1 << ZOOM)
        shard_dir = os.path.join(args.out, str(x))
        os.makedirs(shard_dir, exist_ok=True)
        shard_path = os.path.join(shard_dir, f"{y}.npz")
        tmp_path = f"{shard_path}.{os.getpid()}.tmp.npz"
        np.savez_compressed(tmp_path, **{k: sub[k] for k in RECORD.names})
        os.replace(tmp_path, shard_path)

        total_bytes += os.path.getsize(shard_path)
        total_records += len(sub)
        flat_count += int((sub["code"] == 1000).sum())
        shard_count += 1

    manifest = {
        "built": time.strftime("%Y-%m-%d"),
        "source": "State Data Agency GRPK LiDAR buildings (p525_90_pastat)",
        "where": base_where,
        "bbox": args.bbox,
        "min_cov": args.min_cov,
        "records": total_records,
        "flat_records": flat_count,
        "shards": shard_count,
        "bytes": total_bytes,
    }
    with open(os.path.join(args.out, "manifest.json"), "w", encoding="utf-8") as mf:
        json.dump(manifest, mf, indent=2)

    print(
        f"Done: {total_records:,} records ({flat_count:,} flat) across {shard_count} shard(s), "
        f"{total_bytes / 1e6:.2f} MB in {args.out}",
        flush=True,
    )


if __name__ == "__main__":
    main()
