#!/usr/bin/env python3
"""build server/data/au_mvg_v7.npz, the Australian vegetation grid vegclass.py reads.

    python tools/build_au_vegetation.py [--cache DIR] [--res 0.01] [--out server/data/au_mvg_v7.npz]

Source: NVIS Version 7.0, Present (extant) Major Vegetation Groups raster, (c) Commonwealth of Australia (Department of
Climate Change, Energy, the Environment and Water), CC BY 4.0 (data.gov.au "Australia - Present Major Vegetation Groups
and Subgroups - NVIS Version 7.0 Rasters Download", hosted at fed.dcceew.gov.au). The zip (about 148 MB, an Esri file
geodatabase holding the 100 m Albers raster NVIS7_0_AUST_EXT_MVG_ALB, GDA2020 / Australian Albers) is downloaded to the
cache directory outside the repository. Reading it needs rasterio (GDAL's OpenFileGDB driver: `pip install rasterio`;
not a runtime dependency of the server).

Resampled to a regular latitude / longitude grid of --res degrees (0.01 = about 1 km), 112 E to 154 E and 9 S to 44.5 S:
each cell holds the most common vegetation group among SUB x SUB source points spread over it (land wins over the
sea). Cells hold the MVG number (LEGEND), 0 the sea, no data and the outside. The file holds grid (uint8, rows from the
north), lat0, lon0 (the grid's north-west corner), res.
"""
import argparse
import hashlib
import os
import shutil
import sys
import zipfile

try:        # (first: numpy's AVX-512 kernels held back before anything imports numpy, tools/npyfirst.py)
    import npyfirst  # noqa: E402,F401
except ImportError:     # (loaded by its path into another process, a test: that process's entry point guards)
    pass
import numpy as np

URL = "https://www.arcgis.com/sharing/rest/content/items/5e70b5afc36a4c458a2cceb313eb3889/data"
ZIP_NAME = "NVIS_V7_0_AUST_RASTERS_EXT_ALL.zip"
GDB_REL = "NVIS_V7_0_AUST_RASTERS_EXT_ALL/NVIS_V7_0_AUST_EXT.gdb"
# the archive pinned: its sha256 and size (a download that differs is refused, never unpacked)
ZIP_SHA256 = "9f5fb97802b10639f5e61e189652a15f02a391bed72c69569451159a9f85fe31"     # (read 2026-12-02)
ZIP_BYTES = 147764807
ZIP_MAX_BYTES = 256 << 20   # the download's cap (wire and decoded)
# the unpacking's limits: members, their total expanded size, and paths kept inside the staging folder
ZIP_MAX_MEMBERS = 2000
ZIP_MAX_EXPANDED = 2 << 30
LAYER = "NVIS7_0_AUST_EXT_MVG_ALB"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server", "data", "au_mvg_v7.npz")
LON0, LON1, LAT0, LAT1 = 112.0, 154.0, -9.0, -44.5      # the grid's west, east, north, south edges
SUB = 5                 # source points per cell side (the mode of SUB * SUB of them)
BAND = 10               # output rows a pass

# The dataset's own legend (the Value Attribute Table VAT_NVIS7_0_AUST_EXT_MVG_ALB of the geodatabase)
LEGEND = {
    1: "Rainforests and Vine Thickets", 2: "Eucalypt Tall Open Forests", 3: "Eucalypt Open Forests",
    4: "Eucalypt Low Open Forests", 5: "Eucalypt Woodlands", 6: "Acacia Forests and Woodlands",
    7: "Callitris Forests and Woodlands", 8: "Casuarina Forests and Woodlands",
    9: "Melaleuca Forests and Woodlands", 10: "Other Forests and Woodlands", 11: "Eucalypt Open Woodlands",
    12: "Tropical Eucalypt Woodlands/Grasslands", 13: "Acacia Open Woodlands", 14: "Mallee Woodlands and Shrublands",
    15: "Low Closed Forests and Tall Closed Shrublands", 16: "Acacia Shrublands", 17: "Other Shrublands",
    18: "Heathlands", 19: "Tussock Grasslands", 20: "Hummock Grasslands",
    21: "Other Grasslands, Herblands, Sedgelands and Rushlands",
    22: "Chenopod Shrublands, Samphire Shrublands and Forblands", 23: "Mangroves",
    24: "Inland aquatic - freshwater, salt lakes, lagoons", 25: "Cleared, non-native vegetation, buildings",
    26: "Unclassified native vegetation", 27: "Naturally bare - sand, rock, claypan, mudflat",
    28: "Sea and estuaries", 29: "Regrowth, modified native vegetation", 31: "Other Open Woodlands",
    32: "Mallee Open Woodlands and Sparse Mallee Shrublands", 99: "Unknown/no data",
}
DROP = (28, 99)         # stored as 0

# GDA2020 / Australian Albers (EPSG:9473): GRS80, standard parallels 18 S and 36 S, centre 0 N 132 E
A, F = 6378137.0, 1 / 298.257222101
LAT1_, LAT2_, LON_C = -18.0, -36.0, 132.0


def albers(lat, lon):
    """Snyder's Albers equal-area conic (ellipsoidal) forward: (x, y) metres of arrays of degrees."""
    e2 = 2 * F - F * F
    e = np.sqrt(e2)

    def q(phi):
        s = np.sin(phi)
        return (1 - e2) * (s / (1 - e2 * s * s) - np.log((1 - e * s) / (1 + e * s)) / (2 * e))

    def m(phi):
        s = np.sin(phi)
        return np.cos(phi) / np.sqrt(1 - e2 * s * s)

    p1, p2 = np.radians(LAT1_), np.radians(LAT2_)
    n = (m(p1) ** 2 - m(p2) ** 2) / (q(p2) - q(p1))
    c = m(p1) ** 2 + n * q(p1)
    rho0 = A * np.sqrt(c - n * q(0.0)) / n
    phi = np.radians(np.asarray(lat, np.float64))
    rho = A * np.sqrt(c - n * q(phi)) / n
    th = n * np.radians(np.asarray(lon, np.float64) - LON_C)
    return rho * np.sin(th), rho0 - rho * np.cos(th)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _download(zp):
    """The zip through netfetch (www.arcgis.com's host policy: rate limited, ZIP_MAX_BYTES at most), written whole."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))
    import netfetch
    print("downloading", URL)
    r = netfetch.Fetcher().get(URL, max_bytes=ZIP_MAX_BYTES)
    with open(zp + ".part", "wb") as f:
        f.write(r.body)
    os.replace(zp + ".part", zp)


def _unpack(zp, dest):
    """Unpack zp into a staging folder beside dest, its members checked (count, expanded size, paths inside), then
    published as dest by one rename once GDB_REL is there: an interrupted run leaves only the staging folder, which
    the next run removes, never a dest the next run takes for a finished one."""
    stage = dest + ".staging"
    shutil.rmtree(stage, ignore_errors=True)
    with zipfile.ZipFile(zp) as z:
        info = z.infolist()
        if len(info) > ZIP_MAX_MEMBERS or sum(i.file_size for i in info) > ZIP_MAX_EXPANDED:
            raise SystemExit(f"{zp}: {len(info)} members, {sum(i.file_size for i in info)} bytes unpacked: past the limits")
        root = os.path.realpath(stage)
        for i in info:
            out = os.path.realpath(os.path.join(stage, i.filename))
            if os.path.commonpath([root, out]) != root:
                raise SystemExit(f"{zp}: member {i.filename!r} outside the archive's folder")
        z.extractall(stage)
    if not os.path.isdir(os.path.join(stage, GDB_REL)):
        shutil.rmtree(stage, ignore_errors=True)
        raise SystemExit(f"{zp}: no {GDB_REL} in the archive")
    shutil.rmtree(dest, ignore_errors=True)
    os.replace(stage, dest)


def fetch(cache, sha256=None):
    """The geodatabase's path: the zip downloaded into cache (netfetch), its digest checked against ZIP_SHA256 (or
    sha256), unpacked there when it is not yet."""
    want = (sha256 or ZIP_SHA256 or "").lower()
    if not want:
        raise SystemExit("no pinned digest for the NVIS zip: pass --sha256 (and pin it as ZIP_SHA256)")
    os.makedirs(cache, exist_ok=True)
    zp = os.path.join(cache, ZIP_NAME)
    dest = os.path.join(cache, "gdb")
    gdb = os.path.join(dest, GDB_REL)
    stamp = os.path.join(dest, ".sha256")
    if os.path.isdir(gdb) and os.path.exists(stamp) and open(stamp).read().strip() == want:
        return gdb
    if not os.path.exists(zp) or _sha256(zp) != want:
        _download(zp)
        got = _sha256(zp)
        if got != want or (want == ZIP_SHA256 and os.path.getsize(zp) != ZIP_BYTES):
            os.replace(zp, zp + ".rejected")
            raise SystemExit(f"{URL}: sha256 {got}, pinned {want}: refused (kept as {zp}.rejected)")
    _unpack(zp, dest)
    with open(stamp, "w") as f:
        f.write(want)
    return gdb


def mode_land(vals):
    """The most common nonzero value along the last axis (0 where all are zero)."""
    counts = np.zeros(vals.shape[:-1] + (256,), np.uint8)
    for k in range(vals.shape[-1]):
        np.add.at(counts, (*np.indices(vals.shape[:-1], sparse=True), vals[..., k]), 1)
    counts[..., 0] = 0
    best = counts.argmax(axis=-1).astype(np.uint8)
    return np.where(counts.max(axis=-1) > 0, best, 0).astype(np.uint8)


def build(gdb, res):
    import rasterio
    from rasterio.windows import Window
    rows, cols = int(round((LAT0 - LAT1) / res)), int(round((LON1 - LON0) / res))
    out = np.zeros((rows, cols), np.uint8)
    lut = np.arange(256, dtype=np.uint8)
    lut[list(DROP)] = 0
    off = (np.arange(SUB) + 0.5) / SUB
    with rasterio.open('OpenFileGDB:"%s":%s' % (gdb, LAYER)) as ds:
        t = ds.transform
        for r0 in range(0, rows, BAND):
            r1 = min(r0 + BAND, rows)
            jj = (r0 + off[None, :] + np.arange(r1 - r0)[:, None]).ravel()          # (BAND * SUB) fractional rows
            ii = (off[None, :] + np.arange(cols)[:, None]).ravel()
            lat = LAT0 - jj * res
            lon = LON0 + ii * res
            x, y = albers(lat[:, None], lon[None, :])
            c = np.floor((x - t.c) / t.a).astype(np.int64)
            r = np.floor((y - t.f) / t.e).astype(np.int64)
            ok = (c >= 0) & (c < ds.width) & (r >= 0) & (r < ds.height)
            v = np.zeros(c.shape, np.uint8)
            if ok.any():
                w0, w1 = int(r[ok].min()), int(r[ok].max()) + 1
                v0, v1 = int(c[ok].min()), int(c[ok].max()) + 1
                blk = lut[ds.read(1, window=Window(v0, w0, v1 - v0, w1 - w0))]
                v[ok] = blk[r[ok] - w0, c[ok] - v0]
            # (rows * SUB, cols * SUB) -> (rows, cols, SUB * SUB)
            v = v.reshape(r1 - r0, SUB, cols, SUB).transpose(0, 2, 1, 3).reshape(r1 - r0, cols, SUB * SUB)
            out[r0:r1] = mode_land(v)
            if r0 % 500 == 0:
                print("rows %d / %d" % (r1, rows), flush=True)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cache", default=os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.cache"),
                                                    "beamng_earth_cache", "nvis"))
    ap.add_argument("--res", type=float, default=0.01)
    ap.add_argument("--sha256", help="the NVIS zip's expected sha256 (default: the pinned ZIP_SHA256)")
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    grid = build(fetch(a.cache, a.sha256), a.res)
    np.savez_compressed(a.out, grid=grid, lat0=LAT0, lon0=LON0, res=a.res)
    print("%s: %s, %.2f MB; cells by group:" % (a.out, grid.shape, os.path.getsize(a.out) / 1e6))
    codes, n = np.unique(grid, return_counts=True)
    for k, v in zip(codes, n):
        print("  %3d %9d  %s" % (k, v, LEGEND.get(int(k), "(sea / none)")))


if __name__ == "__main__":
    sys.exit(main())
