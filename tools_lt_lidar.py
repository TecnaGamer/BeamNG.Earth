#!/usr/bin/env python3
"""Download and convert Geoportal.lt Lidar_DR_LT (.laz in .zip) sheets into
512x512 lossless WebP Terrarium elevation tiles (z13-z16) for BeamNG.Earth.

Usage:
    python tools_lt_lidar.py --sheets 76/32
    python tools_lt_lidar.py --sheets 76/32 75/32 76/31
    python tools_lt_lidar.py --all
"""
import argparse
import csv
import math
import os
import shutil
import sys
import time
import urllib.request
import zipfile

import laspy
import numpy as np
from PIL import Image
from pyproj import Transformer
from scipy import ndimage

ROOT = r"K:\SteamLibrary\steamapps\common\BeamNG.drive.earth"
DEFAULT_CSV = os.path.join(ROOT, "data", "lithuania", "raw", "LiDAR_lapai_URL.csv")
DEFAULT_OUT = os.path.join(ROOT, "data", "lithuania", "terrarium")
DEFAULT_TMP = os.path.join(ROOT, "data", "lithuania", "raw", "tmp")

TILE_PX = 512
HALF_MERC = 20037508.342789244
WORLD_MERC = 2.0 * HALF_MERC
NODATA_THRESH = -1000.0
HOLE_FILL_MAX_M = 40.0


def load_manifest(csv_path):
    rows = []
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            rows.append({
                "index": r["INDEKSAS"].strip(),
                "name": r["PAVAD"].strip(),
                "url": r["LIDAR_LAZ"].strip(),
            })
    return rows


def download_with_resume(url, dest_path):
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    part_path = dest_path + ".part"
    if os.path.isfile(dest_path):
        print(f"  Using existing archive: {dest_path}", flush=True)
        return dest_path

    delays = (15, 30, 60)
    for attempt in range(len(delays) + 1):
        try:
            _download_once(url, dest_path, part_path)
            return dest_path
        except Exception as e:
            if attempt >= len(delays):
                raise
            wait_s = delays[attempt]
            print(f"  Download interrupted ({type(e).__name__}: {e}); retrying in {wait_s}s...", flush=True)
            time.sleep(wait_s)


def _download_once(url, dest_path, part_path):

    existing = os.path.getsize(part_path) if os.path.isfile(part_path) else 0
    headers = {"User-Agent": "BeamNG.Earth-Vilnius-Prep/1.0"}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"
        print(f"  Resuming download from {existing / (1024**3):.2f} GiB...", flush=True)
    else:
        print(f"  Downloading {url} ...", flush=True)

    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=120) as resp:
        status = getattr(resp, "status", 200)
        if existing > 0 and status == 200:
            existing = 0
            mode = "wb"
        elif existing > 0 and status == 206:
            mode = "ab"
        else:
            mode = "wb"

        cl = resp.headers.get("Content-Length")
        total = (existing + int(cl)) if cl is not None else None
        downloaded = existing
        last_log = time.monotonic()
        t0 = last_log

        with open(part_path, mode) as out_f:
            while True:
                buf = resp.read(4 * 1024 * 1024)
                if not buf:
                    break
                out_f.write(buf)
                downloaded += len(buf)
                now = time.monotonic()
                if now - last_log >= 10.0:
                    elapsed = max(0.1, now - t0)
                    speed = (downloaded - existing) / elapsed / (1024 * 1024)
                    if total:
                        pct = 100.0 * downloaded / total
                        print(f"    {downloaded / (1024**3):.2f} / {total / (1024**3):.2f} GiB ({pct:.1f}%, {speed:.1f} MiB/s)", flush=True)
                    else:
                        print(f"    {downloaded / (1024**3):.2f} GiB ({speed:.1f} MiB/s)", flush=True)
                    last_log = now

    os.replace(part_path, dest_path)
    print(f"  Download complete: {os.path.getsize(dest_path) / (1024**3):.2f} GiB", flush=True)
    return dest_path


def encode_terrarium(h):
    """Encode float32 elevation array (NaN = nodata) into uint8 RGB Terrarium array."""
    valid = np.isfinite(h)
    rgb = np.zeros((h.shape[0], h.shape[1], 3), dtype=np.uint8)
    if not valid.any():
        return rgb
    v = np.clip(h[valid].astype(np.float64) + 32768.0, 0.0, 65535.996)
    r = np.floor(v / 256.0)
    rem = v - r * 256.0
    g = np.floor(rem)
    b = np.floor((rem - g) * 256.0)
    rgb[valid, 0] = r.astype(np.uint8)
    rgb[valid, 1] = g.astype(np.uint8)
    rgb[valid, 2] = b.astype(np.uint8)
    return rgb


def decode_terrarium_file(path):
    im = Image.open(path)
    if im.mode != "RGB":
        im = im.convert("RGB")
    arr = np.asarray(im, dtype=np.float32)
    h = (arr[:, :, 0] * 256.0 + arr[:, :, 1] + arr[:, :, 2] / 256.0) - 32768.0
    h[h <= NODATA_THRESH] = np.nan
    return h


def build_sheet_dtm(laz_paths):
    xmin = ymin = float("inf")
    xmax = ymax = float("-inf")
    for lp in laz_paths:
        with laspy.open(lp) as f:
            hdr = f.header
            xmin = min(xmin, float(hdr.mins[0]))
            ymin = min(ymin, float(hdr.mins[1]))
            xmax = max(xmax, float(hdr.maxs[0]))
            ymax = max(ymax, float(hdr.maxs[1]))

    gx0 = int(math.floor(xmin)) - 2
    gy0 = int(math.floor(ymin)) - 2
    gx1 = int(math.ceil(xmax)) + 2
    gy1 = int(math.ceil(ymax)) + 2
    w = gx1 - gx0
    h = gy1 - gy0
    if w <= 0 or h <= 0 or w * h > 250_000_000:
        raise ValueError(f"Unexpected sheet grid dimensions: {w}x{h} for bounds {(xmin, ymin, xmax, ymax)}")

    print(f"  Rasterizing 1m bare-earth grid {w}x{h} (EPSG:3346 [{gx0},{gx1}] x [{gy0},{gy1}])...", flush=True)
    sum_grid = np.zeros((h, w), dtype=np.float64)
    cnt_grid = np.zeros((h, w), dtype=np.uint32)

    total_pts = 0
    ground_pts = 0
    for lp in laz_paths:
        print(f"    Reading {os.path.basename(lp)}...", flush=True)
        with laspy.open(lp) as f:
            for chunk in f.chunk_iterator(2_000_000):
                total_pts += len(chunk)
                cls = np.asarray(chunk.classification)
                mask = (cls == 2)
                if not mask.any():
                    continue
                xs = np.asarray(chunk.x[mask], dtype=np.float64)
                ys = np.asarray(chunk.y[mask], dtype=np.float64)
                zs = np.asarray(chunk.z[mask], dtype=np.float64)
                cols = np.floor(xs - gx0).astype(np.int64)
                rows = np.floor(ys - gy0).astype(np.int64)
                ok = (cols >= 0) & (cols < w) & (rows >= 0) & (rows < h) & np.isfinite(zs)
                if ok.any():
                    r_ok = rows[ok]
                    c_ok = cols[ok]
                    np.add.at(sum_grid, (r_ok, c_ok), zs[ok])
                    np.add.at(cnt_grid, (r_ok, c_ok), 1)
                    ground_pts += int(ok.sum())

    if ground_pts == 0:
        raise RuntimeError("No ground points (classification == 2) found in sheet!")

    valid = cnt_grid > 0
    dtm = np.full((h, w), np.nan, dtype=np.float32)
    dtm[valid] = (sum_grid[valid] / cnt_grid[valid]).astype(np.float32)
    del sum_grid, cnt_grid

    g_min = float(np.nanmin(dtm))
    g_med = float(np.nanmedian(dtm))
    g_max = float(np.nanmax(dtm))
    print(f"  Ground points: {ground_pts:,} / {total_pts:,} total | Elev m: min={g_min:.2f}, med={g_med:.2f}, max={g_max:.2f}", flush=True)

    # Fill interior holes (buildings/water/dense canopy) without extrapolating outside the sheet edge
    print("  Filling interior building/water holes...", flush=True)
    dilated = ndimage.binary_dilation(valid, iterations=6)
    closed = ndimage.binary_fill_holes(dilated)
    hull = ndimage.binary_erosion(closed, iterations=6)
    dist, indices = ndimage.distance_transform_edt(~valid, return_indices=True)
    fill_mask = hull & (~valid) & (dist <= HOLE_FILL_MAX_M)
    if fill_mask.any():
        dtm[fill_mask] = dtm[indices[0][fill_mask], indices[1][fill_mask]]
        # Lightly smooth filled cells so building footprints transition cleanly
        for _ in range(4):
            padded = np.pad(dtm, 1, mode="edge")
            nb_sum = np.zeros_like(dtm, dtype=np.float64)
            nb_cnt = np.zeros_like(dtm, dtype=np.float64)
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                sl = padded[1 + dr : 1 + dr + h, 1 + dc : 1 + dc + w]
                ok_nb = np.isfinite(sl)
                nb_sum[ok_nb] += sl[ok_nb]
                nb_cnt[ok_nb] += 1.0
            upd = fill_mask & (nb_cnt > 0)
            dtm[upd] = (nb_sum[upd] / nb_cnt[upd]).astype(np.float32)

    return dtm, gx0, gy0


def sample_bilinear(dtm, fr, fc):
    h, w = dtm.shape
    r0 = np.floor(fr).astype(np.int64)
    c0 = np.floor(fc).astype(np.int64)
    dr = (fr - r0).astype(np.float32)
    dc = (fc - c0).astype(np.float32)

    in_bounds = (r0 >= 0) & (r0 + 1 < h) & (c0 >= 0) & (c0 + 1 < w)
    out = np.full(fr.shape, np.nan, dtype=np.float32)
    if not in_bounds.any():
        return out

    rr = r0[in_bounds]
    cc = c0[in_bounds]
    ddr = dr[in_bounds]
    ddc = dc[in_bounds]

    v00 = dtm[rr, cc]
    v01 = dtm[rr, cc + 1]
    v10 = dtm[rr + 1, cc]
    v11 = dtm[rr + 1, cc + 1]

    all_ok = np.isfinite(v00) & np.isfinite(v01) & np.isfinite(v10) & np.isfinite(v11)
    vals = np.full(rr.shape, np.nan, dtype=np.float32)
    if all_ok.any():
        a = ddr[all_ok]
        b = ddc[all_ok]
        vals[all_ok] = (
            v00[all_ok] * (1.0 - a) * (1.0 - b)
            + v01[all_ok] * (1.0 - a) * b
            + v10[all_ok] * a * (1.0 - b)
            + v11[all_ok] * a * b
        )
    out[in_bounds] = vals
    return out


def export_terrarium_tiles(dtm, gx0, gy0, out_dir, zooms):
    h, w = dtm.shape
    to_3857 = Transformer.from_crs("EPSG:3346", "EPSG:3857", always_xy=True)
    to_3346 = Transformer.from_crs("EPSG:3857", "EPSG:3346", always_xy=True)

    # Compute EPSG:3857 bounding box from sheet perimeter
    xs_edge = np.linspace(gx0, gx0 + w, 9)
    ys_edge = np.linspace(gy0, gy0 + h, 9)
    pxs = np.concatenate([xs_edge, xs_edge, np.full(9, gx0), np.full(9, gx0 + w)])
    pys = np.concatenate([np.full(9, gy0), np.full(9, gy0 + h), ys_edge, ys_edge])
    mxs, mys = to_3857.transform(pxs, pys)
    mx_min, mx_max = float(np.min(mxs)), float(np.max(mxs))
    my_min, my_max = float(np.min(mys)), float(np.max(mys))

    # Precompute pixel offset grid once
    idx = np.arange(TILE_PX, dtype=np.float64) + 0.5
    cc_grid, rr_grid = np.meshgrid(idx, idx)

    written = 0
    for z in sorted(zooms):
        n = 1 << z
        span = WORLD_MERC / n
        px_step = span / TILE_PX

        tx0 = max(0, int(math.floor((mx_min + HALF_MERC) / span)))
        tx1 = min(n - 1, int(math.floor((mx_max + HALF_MERC) / span)))
        ty0 = max(0, int(math.floor((HALF_MERC - my_max) / span)))
        ty1 = min(n - 1, int(math.floor((HALF_MERC - my_min) / span)))

        z_count = 0
        for tx in range(tx0, tx1 + 1):
            mx0 = -HALF_MERC + tx * span
            px_x = mx0 + cc_grid * px_step
            for ty in range(ty0, ty1 + 1):
                my1 = HALF_MERC - ty * span
                px_y = my1 - rr_grid * px_step

                lx, ly = to_3346.transform(px_x, px_y)
                fc = lx - gx0 - 0.5
                fr = ly - gy0 - 0.5
                tile_h = sample_bilinear(dtm, fr, fc)
                valid_new = np.isfinite(tile_h)
                if not valid_new.any():
                    continue

                tile_path = os.path.join(out_dir, str(z), str(tx), f"{ty}.webp")
                if os.path.isfile(tile_path):
                    old_h = decode_terrarium_file(tile_path)
                    valid_old = np.isfinite(old_h)
                    both = valid_old & valid_new
                    merged = old_h.copy()
                    only_new = valid_new & (~valid_old)
                    merged[only_new] = tile_h[only_new]
                    if both.any():
                        merged[both] = 0.5 * (old_h[both] + tile_h[both])
                    tile_h = merged

                rgb = encode_terrarium(tile_h)
                os.makedirs(os.path.dirname(tile_path), exist_ok=True)
                tmp_path = f"{tile_path}.{os.getpid()}.tmp.webp"
                Image.fromarray(rgb, mode="RGB").save(tmp_path, format="WEBP", lossless=True)
                os.replace(tmp_path, tile_path)
                written += 1
                z_count += 1
        print(f"  Zoom z{z}: wrote/updated {z_count} tiles", flush=True)
    return written


def process_sheet(row, out_dir, tmp_dir, zooms, keep_raw):
    idx_safe = row["index"].replace("/", "_")
    print(f"\n=== Processing sheet {row['index']} ({row['name']}) ===", flush=True)
    zip_path = os.path.join(tmp_dir, f"{idx_safe}.zip")
    extract_dir = os.path.join(tmp_dir, f"extract_{idx_safe}")

    download_with_resume(row["url"], zip_path)
    if os.path.isdir(extract_dir):
        shutil.rmtree(extract_dir)
    os.makedirs(extract_dir, exist_ok=True)

    laz_paths = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        members = [m for m in zf.namelist() if m.lower().endswith((".laz", ".las"))]
        print(f"  Extracting {len(members)} LAZ/LAS file(s)...", flush=True)
        for m in members:
            zf.extract(m, extract_dir)
            laz_paths.append(os.path.join(extract_dir, m))

    if not keep_raw and os.path.isfile(zip_path):
        os.remove(zip_path)

    if not laz_paths:
        raise RuntimeError(f"No .laz/.las files found in {zip_path}")

    dtm, gx0, gy0 = build_sheet_dtm(laz_paths)
    written = export_terrarium_tiles(dtm, gx0, gy0, out_dir, zooms)
    print(f"  Sheet {row['index']} done: {written} Terrarium tiles updated.", flush=True)

    if not keep_raw:
        shutil.rmtree(extract_dir, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="Convert Geoportal.lt Lidar_DR_LT sheets to Terrarium WebP tiles.")
    ap.add_argument("--csv", default=DEFAULT_CSV, help="Path to LiDAR_lapai_URL.csv")
    ap.add_argument("--out", default=DEFAULT_OUT, help="Output Terrarium tile root")
    ap.add_argument("--tmp", default=DEFAULT_TMP, help="Temporary download/extract dir")
    ap.add_argument("--sheets", nargs="*", help="Sheet indices to process (e.g. 76/32 or 76_32)")
    ap.add_argument("--all", action="store_true", help="Process all sheets in CSV")
    ap.add_argument("--zooms", nargs="+", type=int, default=[13, 14, 15, 16], help="Output zoom levels")
    ap.add_argument("--keep-raw", action="store_true", help="Keep downloaded .zip and extracted .laz files")
    ap.add_argument("--force", action="store_true", help="Reprocess sheets already recorded in .done_sheets.txt")
    args = ap.parse_args()

    rows = load_manifest(args.csv)
    if args.all:
        selected = rows
    elif args.sheets:
        wanted = {s.replace("_", "/") for s in args.sheets}
        selected = [r for r in rows if r["index"] in wanted]
        missing = wanted - {r["index"] for r in selected}
        if missing:
            print(f"ERROR: unknown sheet(s): {', '.join(sorted(missing))}", file=sys.stderr)
            sys.exit(1)
    else:
        ap.error("Specify --sheets 76/32 ... or --all")

    os.makedirs(args.out, exist_ok=True)
    os.makedirs(args.tmp, exist_ok=True)
    done_file = os.path.join(args.out, ".done_sheets.txt")
    done_sheets = set()
    if os.path.isfile(done_file):
        with open(done_file, encoding="utf-8") as f:
            done_sheets = {line.strip() for line in f if line.strip()}

    for row in selected:
        if not args.force and row["index"] in done_sheets:
            print(f"Skipping already completed sheet {row['index']} ({row['name']})", flush=True)
            continue
        process_sheet(row, args.out, args.tmp, args.zooms, args.keep_raw)
        done_sheets.add(row["index"])
        with open(done_file, "a", encoding="utf-8") as f:
            f.write(row["index"] + "\n")
    print("\nAll requested sheets processed.", flush=True)


if __name__ == "__main__":
    main()
