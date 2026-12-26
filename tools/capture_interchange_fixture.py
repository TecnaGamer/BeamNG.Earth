"""Capture an offline replay of a reported place (an interchange, a bad road): its roads cells and the elevation round it.

    python tools/capture_interchange_fixture.py NAME LAT LON CACHE_DIR [--cells-m M] [--prefix PREFIX]
    python tools/capture_interchange_fixture.py --repack FILE.npz     (an older capture in this format)
    python tools/capture_interchange_fixture.py --repack FILE.npz --keep-m M    (and only the roads within M of the place)
    python tools/capture_interchange_fixture.py --add-water FILE.npz CACHE_DIR  (an older capture: its water, see below)

Fetches what is missing into CACHE_DIR (a cache of its own: the map data and DEM tiles go there, nothing else is
written) and writes server/tests/fixtures/PREFIX_NAME.npz (PREFIX: interchange, tests/interchanges.py; drive,
tests/drivability.py):
  * the "roads" layer of every z14 cell within --cells-m (default 1200 m) of the point (Overture, as the server reads
    it: mapgeom.Features arrays, prefix cell<i>.),
  * the "water" layer of those cells and of the cells round them (water_cells; prefix water<i>.): the sea as the server
    reads it (seacarve.SeaCarver: a cell's raster reads its eight neighbours' water too),
  * the elevation the server's Dem.sample gives at zoom dem.FINE_ZOOM on two grids in the point's ENU frame: FINE_STEP_M
    within FINE_M, COARSE_STEP_M within COARSE_M (the planner plans whole cells: it asks far from the point too).
These are inputs (raw elevation, before road grading), not solved heights. tests/interchanges.py (load) replays them.
Stored compactly: the heights as whole centimetres, each row's steps (int16 unless one does not fit); the features
without their cell-frame ENU copy (Features.localize makes it again) and with "" for a missing text value (no
pickled object arrays).
"""
import argparse
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import dem as demmod  # noqa: E402
import geodesy  # noqa: E402
import mapcells  # noqa: E402
import mapdata as mapdatamod  # noqa: E402
import netfetch  # noqa: E402

FINE_M, FINE_STEP_M = 500.0, 2.0
COARSE_M, COARSE_STEP_M = 3200.0, 16.0


def plain(data):
    """data's object arrays as text ("" for None), its cells' ENU copies left out."""
    out = {}
    for k, v in data.items():
        if k.endswith(".en"):
            continue
        if getattr(v, "dtype", None) == object:
            v = np.array(["" if x is None else str(x) for x in v])
        out[k] = v
    return out


def pack_heights(z):
    """(first column cm (int32), row steps cm (int16 / int32)) of a height grid (m)."""
    q = np.rint(np.asarray(z, np.float64) * 100.0).astype(np.int64)
    steps = np.diff(q, axis=1)
    dt = np.int16 if (np.abs(steps).max() if steps.size else 0) < 32000 else np.int32
    return q[:, 0].astype(np.int32), steps.astype(dt)


def unpack_heights(first, steps):
    """pack_heights' grid back (m, float64)."""
    q = np.concatenate([np.asarray(first, np.int64)[:, None], np.asarray(steps, np.int64)], axis=1)
    return np.cumsum(q, axis=1) / 100.0


def save(out, data):
    data = plain(data)
    for g in ("fine", "coarse"):
        if f"{g}_z" in data:
            data[f"{g}_first"], data[f"{g}_steps"] = pack_heights(data.pop(f"{g}_z"))
    np.savez_compressed(out, **data)


def water_keys(keys):
    """The cells keys and their eight neighbours (seacarve.SeaCarver._build_cell's), sorted as text."""
    out = {mapcells.CellKey(k.z, k.x + dx, k.y + dy) for k in keys for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
    return sorted(out, key=str)


def add_water(data, md):
    """data with the water layer of its cells and their neighbours (water_keys) from md (MapData at data's release)."""
    keys = water_keys([mapcells.CellKey(*(int(v) for v in str(k).split("/"))) for k in data["cells"]])
    data = {k: v for k, v in data.items() if not (k.startswith("water") and (k == "water_cells" or "." in k))}
    data["water_cells"] = np.array([str(k) for k in keys])
    for i, key in enumerate(keys):
        f = md.cell(key, layers=("water",)).layers.get("water")
        n = 0 if f is None else len(f)
        print(f"cell {key}: {n} water features", flush=True)
        if f is not None and n:
            data.update(f.to_arrays(f"water{i}."))
    return data


def grid(frame, sample, half, step):
    axis = np.arange(-half, half + 1e-9, step)
    x, y = np.meshgrid(axis, axis)
    la, lo, _ = frame.enu_to_geodetic(x.ravel(), y.ravel(), 0.0)
    z = np.asarray(sample(la, lo), np.float64).reshape(x.shape)
    return axis, z.astype(np.float32)


def main():
    if len(sys.argv) in (3, 5) and sys.argv[1] == "--repack":
        with np.load(sys.argv[2], allow_pickle=True) as a:
            data = {k: a[k] for k in a.files}
        if len(sys.argv) == 5 and sys.argv[3] == "--keep-m":     # (a replay measured near its place: the cells' far
            sys.path.insert(0, str(ROOT / "server" / "tests"))    # roads left out of the file, tests/interchanges.py's
            import interchanges                                    # own cut)
            frame = geodesy.EnuFrame(*(float(v) for v in data["origin"]))
            for i in range(len(data["cells"])):
                if f"cell{i}.ids" in data:
                    data = interchanges._keep_near(data, f"cell{i}.", frame, float(sys.argv[4]))
        save(sys.argv[2], data)
        print(f"{sys.argv[2]}: {Path(sys.argv[2]).stat().st_size / 1e6:.2f} MB")
        return
    if len(sys.argv) == 4 and sys.argv[1] == "--add-water":    # (the capture's own release: roads and DEM kept as they are)
        with np.load(sys.argv[2], allow_pickle=True) as a:
            data = {k: a[k] for k in a.files}
        cache = str(Path(sys.argv[3]).resolve())
        md = mapdatamod.MapData(cache, fetcher=netfetch.Fetcher(), release=str(data["release"]))
        save(sys.argv[2], add_water(data, md))
        print(f"{sys.argv[2]}: {Path(sys.argv[2]).stat().st_size / 1e6:.2f} MB")
        return
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("lat", type=float)
    ap.add_argument("lon", type=float)
    ap.add_argument("cache")
    ap.add_argument("--cells-m", type=float, default=1200.0)
    ap.add_argument("--prefix", default="interchange")
    a = ap.parse_args()
    cache = str(Path(a.cache).resolve())
    net = netfetch.Fetcher()
    md = mapdatamod.MapData(cache, fetcher=net)
    dem = demmod.Dem(str(Path(cache) / "dem"), fetcher=net)
    pad = a.cells_m / 111320.0
    keys = sorted(mapcells.cells_for_points(np.array([a.lat]), np.array([a.lon]), pad,
                                            pad / np.cos(np.radians(a.lat))), key=str)
    data = {"origin": np.array([a.lat, a.lon]), "cells": np.array([str(k) for k in keys]),
            "release": np.array(md.release), "dem_zoom": np.array(demmod.FINE_ZOOM)}
    for i, key in enumerate(keys):
        f = md.cell(key, layers=("roads",)).layers.get("roads")
        n = 0 if f is None else len(f)
        print(f"cell {key}: {n} roads", flush=True)
        if f is not None and n:
            data.update(f.to_arrays(f"cell{i}."))
    data = add_water(data, md)
    frame = geodesy.EnuFrame(a.lat, a.lon)

    def sample(la, lo):
        return dem.sample(la, lo, demmod.FINE_ZOOM)
    data["fine_axis"], data["fine_z"] = grid(frame, sample, FINE_M, FINE_STEP_M)
    data["coarse_axis"], data["coarse_z"] = grid(frame, sample, COARSE_M, COARSE_STEP_M)
    out = ROOT / "server" / "tests" / "fixtures" / f"{a.prefix}_{a.name}.npz"
    n = data["fine_z"].size + data["coarse_z"].size
    save(out, data)
    print(f"{out}: {len(keys)} cells, {n} elevation samples, "
          f"{out.stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
