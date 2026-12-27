#!/usr/bin/env python3
"""Measured roofs from airborne lidar: the shards server/lod2roofs.py reads, for countries that publish a surface
model (DSM) and a terrain model (DEM) but no 3D building model (the owner, 2026-11-20: "reconstruct heights and roofs
from lidar"; research: docs/research/2026-11-19-nz-building-data.md section 5).

For each building outline in a region the height of the building (the top of its roof above the ground) and the shape
of its roof (flat, skillion, gabled, hipped) are read from DSM - DEM under the outline: the 95th percentile of the
difference is the top, the slope and aspect of the roof pixels say the shape and the pitch, and the pitch with the
roof's width gives the height of the roof itself. One record per building, in the same shard format as the LoD2 sources
(position, AdV roofType code, height, roof height), so the server needs nothing new but the source's entry
(lod2roofs.SOURCES) and its credit.

    python3 tools/build_lidar_roofs.py --region NAME:LAT,LON,KM [--region ...] --out DIR [--report DIR]
    python3 tools/build_lidar_roofs.py --bbox SOUTH,WEST,NORTH,EAST --out DIR

  --out DIR     <DIR>/lod2-nz/<x>/<y>.npz, z10 tiles like every LoD2 source; test it with BNE_LOD2_DIR=DIR
  --report DIR  records.csv (one row per outline: what was measured, or why not) and summary.json

New Zealand (the only source so far): the outlines are LINZ's NZ Building Outlines (CC BY 4.0: drawn from LINZ's own aerial
photos, so they stand on the roofs, which the map's outlines often do not: Waipukurau's OpenStreetMap ones are 4 m out),
the surfaces LINZ's 1 m lidar models on AWS (s3://nz-elevation, 106 surveys; where two cover a place the newest is
used), and the colours its aerial photos (s3://nz-imagery, the flights nzortho.py serves). A record stands inside its
outline, and the server joins it to the map's footprint it stands in.

An outline under 60 m2, or a building of 25 m and more with a pitched roof, keeps its height but not its shape (5000:
predicted). An outline gets no record when its roof is under 12 pixels, its data has holes, its top is under 2 m (a slab,
a car park), or its roof is very rough (over 1.3: trees, or noise); a rough roof (0.6-1.3) gets its height and no shape.
Mapped values always win: lod2roofs.Records.fill only adds what the map leaves out.

Roof colour (on by default; --no-aerial): the colour of each roof is read from the aerial photos over the roof's own
lidar pixels (shadows and the sun's glare left out), one colour per building, kept in the shard as an optional `rgb`
array. The server turns it into the roof's colour, and for pitched roofs into its material (terracotta stays clay tile,
the rest is steel). A greenish roof that the lidar says is rough is a canopy, not a green roof: no colour.

Needs numpy and pillow (the server's venv) and pyproj and rasterio (a venv of its own: `pip install pyproj rasterio`;
build time only, rasterio's GDAL reads the LERC and WebP files). Reads public data over HTTP; writes only under --out,
--report and --cache.
"""
import argparse
import csv
import io
import json
import math
import os
import sys
import re
import threading
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
try:        # (first: numpy's AVX-512 kernels held back before anything imports numpy, tools/npyfirst.py)
    import npyfirst  # noqa: E402,F401
except ImportError:     # (loaded by its path into another process, a test: that process's entry point guards)
    pass
import numpy as np  # noqa: E402
import nzgrid  # noqa: E402     (numpy only: no native modules, so this runs in the build venv)

ZOOM = 10
MIN_AREA_PX = 25            # footprints under 25 m2 (sheds, garages: a 1 m surface has too few roof pixels)
MIN_ROOF_PX = 12            # roof pixels needed to say anything
TALL_NO_SHAPE_M = 25.0      # a pitched shape on a building this tall is nearly always plant and crowns read as slopes (Wellington's
                            # towers: a third came out hipped): the height is kept, the shape is the generator's
MIN_SHAPE_AREA_PX = 60      # under this the height is kept but the shape is left to the generator (sheds, garages, kiosks)
MIN_TOP_M = 2.0             # a footprint whose top is lower is not a building (a slab, a car park deck)
ROOF_BAND_M = 6.0           # roof pixels: within this of the top (drops yards, low annexes, parapet shadows)
FLAT_DEG = 7.0              # a pixel flatter than this is flat
FLAT_SHARE = 0.60           # a roof whose pixels are this share flat is flat
STEEP_DEG = 12.0            # a pixel steeper than this belongs to a roof facet
FACET_SHARE = 0.12          # a facet (a direction the roof slopes to) needs this share of the steep pixels
# The roughness of a roof: the median |laplacian| of its pixels. Calibrated on Wellington against the 7.5 cm aerial photos
# (2026-11-20, sampled sheets of every 0.15 band): it does NOT tell trees from roofs: narrow, steep and busy roofs (terrace
# houses, plant, skylights) read rough too, and at 1.05-1.2 nine in twelve were roofs. So it only grades how far the shape
# is trusted: up to SHAPE: height and shape; up to HEIGHT: the height alone (a lower percentile, to damp a canopy);
# over: nothing.
ROUGH_SHAPE_LAP_M = 0.6
ROUGH_HEIGHT_LAP_M = 1.3
AREA_NODATA_SHARE = 0.80    # the footprint's pixels that must have data
ERODED_PX = 2               # the roof pixels are the footprint eroded twice (inner, core): px a side

AERIAL_OVERVIEW = 8         # the aerial photo is read at 1/8 of its resolution (7.5 cm -> 0.6 m): a roof is a few dozen pixels
COLOUR_MIN_PX = 6           # aerial pixels needed for a roof's colour
SHADOW_Y, GLARE_Y = 28.0, 235.0     # luminance (0..255) under / over this is shadow / glare: not the roof's colour
GREEN_ROUGH_M = 0.45        # a greenish roof rougher than this is a canopy (no colour)
CHROMA_ROOF = 30.0          # max - min of r, g, b (0..255) above which a roof counts as coloured, not grey

# AdV roofType (lod2roofs.SHAPES): 5000 "mixed" says nothing about the shape, so it is predicted, the height still used
CODE = {"flat": 1000, "skillion": 2100, "gabled": 3100, "hipped": 3200, "complex": 5000}


# ---------------------------------------------------------------------------------------------- pure measuring
def erode(m, n=1):
    """m with its n outermost pixel rings (4-neighbourhood) removed."""
    for _ in range(n):
        p = np.pad(m, 1, constant_values=False)
        m = m & p[:-2, 1:-1] & p[2:, 1:-1] & p[1:-1, :-2] & p[1:-1, 2:]
    return m


def rasterize(ring, shape):
    """Boolean mask of a polygon ring [(col, row)] (pixel units, continuous: a pixel's centre is col + 0.5)."""
    from PIL import Image, ImageDraw
    img = Image.new("1", (shape[1], shape[0]), 0)
    ImageDraw.Draw(img).polygon([(float(x) - 0.5, float(y) - 0.5) for x, y in ring], fill=1)
    return np.array(img, dtype=bool)


def laplacian(a):
    """|4 z - its four neighbours| (m): ~0 on a plane, big where the surface is rough (a tree) or at a ridge."""
    out = np.full(a.shape, np.nan)
    out[1:-1, 1:-1] = np.abs(4 * a[1:-1, 1:-1] - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:])
    return out


def facets(aspects, bins=36):
    """The directions (degrees) a roof slopes to and the share of the steep pixels each takes: the peaks of the
    smoothed circular histogram of the pixels' aspects, peaks within 40 degrees merged."""
    h, _ = np.histogram(aspects % 360.0, bins=bins, range=(0.0, 360.0))
    h = h / max(1, h.sum())
    k = np.array([1, 2, 3, 2, 1], float) / 9.0
    sm = sum(k[i] * np.roll(h, i - 2) for i in range(5))
    peaks = [i for i in range(bins) if sm[i] >= sm[i - 1] and sm[i] > sm[(i + 1) % bins] and sm[i] >= 0.02]
    out = []
    for i in sorted(peaks, key=lambda j: -sm[j]):
        d = (i + 0.5) * 360.0 / bins
        if any(min(abs(d - o), 360 - abs(d - o)) < 40.0 for o, _ in out):
            continue
        share = float(sum(h[(i + j) % bins] for j in range(-3, 4)))
        out.append((d, share))
    return [(d, s) for d, s in out if s >= FACET_SHARE]


def classify(slope, aspect, sel):
    """(shape, pitch degrees, facets) from the slope and aspect (degrees) of the roof pixels `sel`: shape is flat /
    skillion / gabled / hipped / complex, None when there are too few pixels; facets: [(direction, share)]."""
    s = slope[sel]
    if s.size < MIN_ROOF_PX:
        return None, 0.0, []
    flat_share = float((s < FLAT_DEG).mean())
    if flat_share >= FLAT_SHARE:
        return "flat", float(np.median(s)), []
    steep = sel & (slope >= STEEP_DEG)
    if steep.sum() < 8:
        return ("flat" if flat_share > 0.4 else "complex"), float(np.median(s)), []
    fs = facets(aspect[steep])
    pitch = float(np.median(slope[steep]))
    if not fs:
        return "complex", pitch, fs
    if len(fs) == 1 or fs[0][1] >= 0.70:
        return "skillion", pitch, fs[:1]
    if len(fs) == 2:
        d = abs(fs[0][0] - fs[1][0])
        d = min(d, 360.0 - d)
        return ("gabled" if d >= 140.0 else "complex"), pitch, fs
    if len(fs) <= 4:
        return "hipped", pitch, fs
    return "complex", pitch, fs


def roof_rise(shape, pitch, fs, core):
    """The height of the roof itself (ridge above the eaves, m) from its pitch and its width across the slope: a
    slope rises tan(pitch) per metre, a skillion over its whole width, a gable or a hip over half of the narrowest
    one. (The eaves cannot be read at the footprint's edge: the pixels there are already up the slope, and the
    footprint is the walls or the roof's edge as the mapper drew it.) `core`: the roof pixels, eroded twice from the
    footprint: 2 px a side are put back."""
    if shape == "flat" or not fs:
        return 0.0
    yy, xx = np.nonzero(core)
    spans = []
    for d, _ in fs:
        u = (math.sin(math.radians(d)), -math.cos(math.radians(d)))     # east = +col, north = -row
        p = xx * u[0] + yy * u[1]
        spans.append(float(p.max() - p.min()) + 1.0 + 2.0 * ERODED_PX)
    span = spans[0] if shape == "skillion" else min(spans) / 2.0
    return math.tan(math.radians(pitch)) * span


def measure(dsm, dem, mask, with_core=False):
    """What the lidar says of one footprint: (record, reason). mask: the footprint's pixels (bool); dsm, dem: float
    arrays of the window (NaN: no data). reason "ok": record {"code", "height", "roof", "shape", "pitch", "rough"} (m,
    m, degrees); any other reason (a short word) means nothing reliable can be said, and the record is None (or, for
    "rough", just the roughness measured)."""
    inner = erode(mask)
    if mask.sum() < MIN_AREA_PX:
        return None, "small"
    if inner.sum() < MIN_ROOF_PX:
        return None, "thin"
    nd = dsm - dem
    ok = inner & np.isfinite(nd)
    if ok.sum() < AREA_NODATA_SHARE * inner.sum() or ok.sum() < MIN_ROOF_PX:
        return None, "nodata"
    top = float(np.percentile(nd[ok], 95))
    if top < MIN_TOP_M:
        return None, "low"
    roof = ok & (nd >= top - ROOF_BAND_M)
    core = erode(roof)
    if core.sum() < MIN_ROOF_PX:
        return None, "thin"
    lap = laplacian(np.where(roof, dsm, np.nan))
    lv = lap[core & np.isfinite(lap)]
    rough = float(np.median(lv)) if lv.size else 0.0
    if rough > ROUGH_HEIGHT_LAP_M:
        return {"rough": round(rough, 3)}, "rough"          # (no record; the value is kept for the report: calibration)
    if rough > ROUGH_SHAPE_LAP_M:                           # a rough roof: its height, not its shape
        out = {"code": CODE["complex"], "height": round(float(np.percentile(nd[roof], 70)), 1), "roof": 0.0,
               "shape": "complex", "pitch": 0.0, "rough": round(rough, 3)}
        if with_core:
            out["_core"] = core
        return out, "heightonly"
    gy, gx = np.gradient(np.where(roof, dsm, np.nan), 1.0)
    slope = np.degrees(np.arctan(np.hypot(gx, gy)))
    aspect = (np.degrees(np.arctan2(-gx, gy)) + 360.0) % 360.0
    sel = core & np.isfinite(slope)
    shape, pitch, fs = classify(slope, aspect, sel)
    if shape is None:
        return None, "thin"
    if mask.sum() < MIN_SHAPE_AREA_PX:
        shape, fs = "complex", []                        # (the roof of a shed is a few pixels: its shape is a guess)
    if top >= TALL_NO_SHAPE_M and shape in ("gabled", "hipped", "skillion"):
        shape, fs = "complex", []
    if shape == "flat":
        height = float(np.percentile(nd[roof], 75))
        rise = 0.0
    else:
        height = top
        rise = min(roof_rise(shape, pitch, fs, core), 0.8 * top)
    out = {"code": CODE[shape], "height": round(height, 1), "roof": round(rise, 1), "shape": shape,
           "pitch": round(pitch, 1), "rough": round(rough, 3)}
    if with_core:
        out["_core"] = core
    return out, "ok"


def roof_colour(px, rough=0.0):
    """The colour (r, g, b ints) of a roof from its sampled aerial pixels px (k, 4) uint8 (r, g, b, alpha), or None. Pixels
    without data, in shadow or in the sun's glare are left out; of the rest the middle 70 % by luminance (a roof's lit and
    shaded slopes both stay, the extremes go), per channel the median. A greenish result on a rough roof (rough: the lidar
    roughness) is a canopy: None."""
    px = np.asarray(px)
    if px.size == 0:
        return None
    px = px[px[:, 3] > 0]
    y = px[:, :3] @ np.array([0.299, 0.587, 0.114])
    px, y = px[(y >= SHADOW_Y) & (y <= GLARE_Y)], y[(y >= SHADOW_Y) & (y <= GLARE_Y)]
    if len(px) < COLOUR_MIN_PX:
        return None
    lo, hi = np.percentile(y, [15, 85])
    mid = px[(y >= lo) & (y <= hi)][:, :3]
    if len(mid) < 3:
        return None
    # a coloured roof's edges, ridges and gutters are pale and the footprint's rim catches walls and ground: the median of
    # all pixels comes out washed out (2026-11-20: terracotta read as salmon). So of a coloured roof the more saturated
    # half speaks; a grey roof (little chroma anywhere) keeps the plain median.
    chroma = mid.max(axis=1).astype(float) - mid.min(axis=1)
    top = mid[chroma >= np.median(chroma)]
    if len(top) >= 3 and np.median(chroma[chroma >= np.median(chroma)]) > CHROMA_ROOF:
        mid = top
    c = tuple(int(round(v)) for v in np.median(mid, axis=0))
    if c[1] > c[0] + 8 and c[1] > c[2] + 8 and rough > GREEN_ROUGH_M:
        return None
    return c


def tile_of(lat, lon, zoom=ZOOM):
    """(x, y) of the web-mercator tile at lat, lon (lod2roofs.tile_of)."""
    n = 1 << zoom
    r = math.radians(lat)
    return int((lon + 180.0) / 360.0 * n), int((1.0 - math.asinh(math.tan(r)) / math.pi) / 2.0 * n)


def shard_bytes(rows):
    """npz bytes of [(lat, lon, code, height m, roof m[, (r, g, b) or None])]: the format lod2roofs.decode reads; rows
    sorted, so the same input gives the same bytes. `rgb` (uint8, n x 3, 0 0 0: not known) is written only when a row has a
    colour: a shard without one is the format of every other LoD2 source."""
    rows = sorted(rows, key=lambda r: (r[0], r[1]))
    a = np.array([r[:5] for r in rows], np.float64)
    out = dict(lat=np.round(a[:, 0] * 1e6).astype(np.int32), lon=np.round(a[:, 1] * 1e6).astype(np.int32),
               code=a[:, 2].astype(np.int16), height=np.round(np.minimum(a[:, 3], 6500) * 10).astype(np.uint16),
               roof=np.round(np.minimum(a[:, 4], 6500) * 10).astype(np.uint16))
    if any(len(r) > 5 and r[5] for r in rows):
        out["rgb"] = np.array([r[5] if len(r) > 5 and r[5] else (0, 0, 0) for r in rows], np.uint8)
    buf = io.BytesIO()
    np.savez_compressed(buf, **out)
    return buf.getvalue()


def write_shards(records, out, folder):
    """records: [(lat, lon, code, height, roof)] -> <out>/<folder>/<x>/<y>.npz; the number of files."""
    by = {}
    for r in records:
        by.setdefault(tile_of(r[0], r[1]), []).append(r)
    for (x, y), rows in by.items():
        d = os.path.join(out, folder, str(x))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{y}.npz"), "wb") as fh:
            fh.write(shard_bytes(rows))
    return len(by)




# ---------------------------------------------------------------------------------------------- data sources (New Zealand)
FOLDER = "lod2-nz"                                      # lod2roofs.SOURCES' folder
ELEVATION = "https://nz-elevation.s3-ap-southeast-2.amazonaws.com/"
IMAGERY = "https://nz-imagery.s3-ap-southeast-2.amazonaws.com/"
OUTLINES = ("https://services.arcgis.com/xdsHIIxuCWByZiCB/ArcGIS/rest/services/LINZ_NZ_Building_Outlines/FeatureServer/0/"
            "query")
OUTLINE_BLOCK_M = 4000.0                                # outlines asked for a block at a time (2000 a page)
CELL_M = 1000.0                                         # lidar and photos are read in windows of this grid: a farm's shed
#                                                         costs its own square, not the 4.8 x 7.2 km tile it stands in
GDAL_ENV = dict(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tiff", GDAL_CACHEMAX=256,
                CPL_VSIL_CURL_CACHE_SIZE=134217728, GDAL_HTTP_MAX_RETRY=4, GDAL_HTTP_RETRY_DELAY=2,
                GDAL_HTTP_TIMEOUT=60)


THREADS = 8                                             # squares read at once in a process (the reads wait on the network)


def say(*a):
    print(*a, flush=True)
INDEX_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server", "nzortho_index.json.gz")


def fetch(url, tries=6):
    import time
    err = None
    for k in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=90) as r:
                return r.read()
        except Exception as e:      # noqa: BLE001 (retried)
            err = e
            time.sleep(1 + k)
    raise RuntimeError(f"cannot read {url}: {err}")


def listing(base, prefix):
    out, tok = [], None
    while True:
        q = {"list-type": "2", "prefix": prefix, "delimiter": "/"}
        if tok:
            q["continuation-token"] = tok
        x = fetch(base.rstrip("/") + "/?" + urllib.parse.urlencode(q)).decode()
        out += [p for p in re.findall(r"<Prefix>([^<]*)</Prefix>", x) if p != prefix]
        m = re.search(r"<NextContinuationToken>([^<]*)", x)
        if not m:
            return out
        tok = m.group(1)


def lidar_surveys(cache_dir, log=print):
    """[{"p": folder, "start": date, "names": [tile names]}] of every LINZ survey that has both a 1 m surface (dsm_1m) and
    terrain (dem_1m) model, newest first (kept in cache_dir: the index is a few hundred small requests; delete the file to
    read it again)."""
    import concurrent.futures as cf
    path = os.path.join(cache_dir, "nz_lidar_surveys_v1.json") if cache_dir else None
    if path and os.path.exists(path):
        with open(path) as fh:
            return json.load(fh)
    folders = [s for r in listing(ELEVATION, "") for s in listing(ELEVATION, r)]
    log(f"{len(folders)} lidar surveys listed")

    def names(p, prod):
        try:
            j = json.loads(fetch(f"{ELEVATION}{p}{prod}/2193/collection.json"))
        except RuntimeError:
            return None, None
        return ([l["href"].split("/")[-1][:-5] for l in j["links"] if l.get("rel") == "item"],
                (j["extent"]["temporal"]["interval"][0] or [""])[0])

    def one(p):
        dsm, start = names(p, "dsm_1m")
        dem, _ = names(p, "dem_1m")
        if not dsm or not dem:
            return None
        both = sorted(set(dsm) & set(dem))
        return {"p": p, "start": (start or "")[:10], "names": both} if both else None
    with cf.ThreadPoolExecutor(8) as ex:
        out = [o for o in ex.map(one, folders) if o]
    out.sort(key=lambda o: (o["start"], o["p"]), reverse=True)
    if path:
        os.makedirs(cache_dir, exist_ok=True)
        with open(path, "w") as fh:
            json.dump(out, fh)
    return out


def survey_tiles(surveys, box):
    """[(survey, name, (xmin, ymin, xmax, ymax), dsm url, dem url)] of the surveys' tiles over the NZTM box, newest survey first.
    A name is a tile of a sheet ("BL38_10000_0301"), or a whole sheet ("AS21": the national 2010-2026 mosaic's)."""
    out = []
    for sv in surveys:
        for name in sv["names"]:
            m = re.match(r"^([A-Z]{2}\d{2})_(\d+)_(\d+)$", name)
            if m and int(m.group(2)) in nzgrid.SCALES:
                digits = len(m.group(3)) // 2
                b = nzgrid.tile_box(m.group(1), int(m.group(2)), int(m.group(3)[:digits]), int(m.group(3)[digits:]))
            elif re.match(r"^[A-Z]{2}\d{2}$", name):
                b = nzgrid.sheet_box(name)
            else:
                continue
            if b[0] < box[2] and b[2] > box[0] and b[1] < box[3] and b[3] > box[1]:
                out.append((sv["p"], name, b, f"{ELEVATION}{sv['p']}dsm_1m/2193/{name}.tiff",
                            f"{ELEVATION}{sv['p']}dem_1m/2193/{name}.tiff"))
    return out


def linz_outlines(box, log=print):
    """{id: outer ring [(E, N)] in NZTM} of LINZ's NZ Building Outlines in the NZTM box (xmin, ymin, xmax, ymax)."""
    out = {}
    x0, y0, x1, y1 = box
    for bx in np.arange(x0, x1, OUTLINE_BLOCK_M):
        for by in np.arange(y0, y1, OUTLINE_BLOCK_M):
            off = 0
            while True:
                q = {"where": "1=1", "geometry": f"{bx},{by},{min(bx + OUTLINE_BLOCK_M, x1)},{min(by + OUTLINE_BLOCK_M, y1)}",
                     "geometryType": "esriGeometryEnvelope", "inSR": "2193", "outSR": "2193", "outFields": "building_id",
                     "returnGeometry": "true", "f": "json", "resultRecordCount": "2000", "resultOffset": str(off),
                     "orderByFields": "OBJECTID"}
                d = json.loads(fetch(OUTLINES + "?" + urllib.parse.urlencode(q)))
                fs = d.get("features", [])
                for f in fs:
                    g = f.get("geometry")
                    if g and g.get("rings"):
                        out[f["attributes"]["building_id"]] = [tuple(p) for p in g["rings"][0]]
                off += len(fs)
                if len(fs) < 2000:
                    break
    log(f"{len(out)} building outlines")
    return out


def photo_tiles(points, flights):
    """[(flight, name) or None] for NZTM points: the first flight (fine and newest first, as nzortho.py serves them) with a
    tile there."""
    out = []
    for e, n in points:
        at = {sc: nzgrid.tile_at(sc, e, n) for sc in nzgrid.SCALES}
        hit = None
        for f in flights:
            for sc, t in at.items():
                if t and f.has(t[0], sc, t[1], t[2]):
                    hit = (f, nzgrid.tile_name(t[0], sc, t[1], t[2]))
                    break
            if hit:
                break
        out.append(hit)
    return out


def load_flights(path=INDEX_PATH):
    import gzip
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        fl = [nzgrid.Flight(d) for d in json.load(fh)["flights"]]
    fl.sort(key=lambda f: (f.gsd > 0.3, -f.year, f.gsd, f.path))
    return fl


def add_colours(records, items, log=say, index_path=INDEX_PATH):
    """{record index: (r, g, b)} read from the aerial photos. items: [(record index, E, N, rough)]: each record's roof
    pixels (the lidar's, NZTM) and its roughness. A photo tile is opened once and each roof's 1 km square of it read once,
    at about 0.7 m a pixel (an overview), the roofs of the square sampled from it."""
    import concurrent.futures as cf
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.env import Env
    from rasterio.windows import Window
    if not items:
        return {}
    flights = load_flights(index_path)
    hits = photo_tiles([(float(np.mean(E)), float(np.mean(N))) for _, E, N, _ in items], flights)
    by_tile = {}
    for item, hit in zip(items, hits):
        if hit:
            by_tile.setdefault((hit[0].path, hit[1]), (hit[0], []))[1].append(item)
    log(f"aerial colours: {len(items)} roofs on {len(by_tile)} photo tiles")

    def one(key):
        flight, its = by_tile[key]
        url = f"{IMAGERY}{flight.path}/rgb/2193/{key[1]}.tiff"
        got, last = {}, None
        cells = {}
        for it in its:
            cells.setdefault((int(np.mean(it[1]) // CELL_M), int(np.mean(it[2]) // CELL_M)), []).append(it)
        for _ in range(3):
            got = {}
            try:
                with Env(**GDAL_ENV):
                    with rasterio.open(url) as ds:
                        rx, ry = ds.res
                        f = 2 ** max(0, int(round(math.log2(0.7 / max(flight.gsd, 0.01)))))
                        for cell in cells.values():
                            e0 = min(float(np.min(E)) for _, E, _, _ in cell) - 8.0
                            e1 = max(float(np.max(E)) for _, E, _, _ in cell) + 8.0
                            n0 = min(float(np.min(N)) for _, _, N, _ in cell) - 8.0
                            n1 = max(float(np.max(N)) for _, _, N, _ in cell) + 8.0
                            c0 = max(0, int(math.floor((e0 - ds.bounds.left) / rx / f)) * f)
                            r0 = max(0, int(math.floor((ds.bounds.top - n1) / ry / f)) * f)
                            c1 = min(ds.width, int(math.ceil((e1 - ds.bounds.left) / rx / f)) * f)
                            r1 = min(ds.height, int(math.ceil((ds.bounds.top - n0) / ry / f)) * f)
                            w, h = (c1 - c0) // f * f, (r1 - r0) // f * f
                            if w < f or h < f:
                                continue
                            data = ds.read(window=Window(c0, r0, w, h), out_shape=(ds.count, h // f, w // f),
                                           resampling=Resampling.average)
                            if data.shape[0] == 3:
                                data = np.concatenate([data, np.full((1,) + data.shape[1:], 255, np.uint8)])
                            for idx, E, N, rough in cell:
                                c = ((np.asarray(E) - ds.bounds.left - c0 * rx) / (rx * f)).astype(int)
                                r = ((ds.bounds.top - np.asarray(N) - r0 * ry) / (ry * f)).astype(int)
                                ok = (c >= 0) & (c < w // f) & (r >= 0) & (r < h // f)
                                if ok.sum():
                                    col = roof_colour(data[:, r[ok], c[ok]].T, rough)
                                    if col:
                                        got[idx] = col
                return got
            except Exception as e:      # noqa: BLE001 (retried, then logged)
                last = e
        log(f"  photo {key[1]}: {type(last).__name__}: {last}")
        return got
    colours = {}
    with cf.ThreadPoolExecutor(THREADS) as ex:
        for n, got in enumerate(ex.map(one, sorted(by_tile))):
            colours.update(got)
            if (n + 1) % 500 == 0:
                log(f"  {n + 1} / {len(by_tile)} photo tiles")
    return colours


def measure_outlines(outlines, surveys, tiles, log=say, aerial=True):
    """(records, rows) for {id: ring (NZTM)} outlines: each read from the newest of `tiles` (survey_tiles' order) that has
    data under it, in 1 km windows."""
    import concurrent.futures as cf
    import rasterio
    from pyproj import Transformer
    from rasterio.env import Env
    from rasterio.errors import WindowError
    from rasterio.windows import Window, from_bounds
    inv = Transformer.from_crs("EPSG:2193", "EPSG:4326", always_xy=True)
    ids = list(outlines)
    cent = np.array([[sum(p[0] for p in outlines[i]) / len(outlines[i]), sum(p[1] for p in outlines[i]) / len(outlines[i])]
                     for i in ids]) if ids else np.zeros((0, 2))
    records, result, seen, items, rowof = [], {}, np.zeros(len(ids), bool), [], {}
    with Env(**GDAL_ENV):
        for survey, tname, tbox, dsm_url, dem_url in tiles:
            sel = np.nonzero(~seen & (cent[:, 0] >= tbox[0]) & (cent[:, 0] < tbox[2]) & (cent[:, 1] > tbox[1])
                             & (cent[:, 1] <= tbox[3]))[0] if len(ids) else []
            if not len(sel):
                continue
            cells = {}
            for k in sel:
                cells.setdefault((int(cent[k, 0] // CELL_M), int(cent[k, 1] // CELL_M)), []).append(int(k))
            log(f"  {survey}{tname}: {len(sel)} outlines in {len(cells)} squares")
            tl, opened, lock, bad = threading.local(), [], threading.Lock(), []

            def pair():
                if getattr(tl, "pair", None) is None:
                    tl.pair = (rasterio.open(dsm_url), rasterio.open(dem_url))
                    with lock:
                        opened.extend(tl.pair)
                return tl.pair

            def square(ks):
                rings = [outlines[ids[k]] for k in ks]
                x0 = min(p[0] for r in rings for p in r) - 5
                x1 = max(p[0] for r in rings for p in r) + 5
                y0 = min(p[1] for r in rings for p in r) - 5
                y1 = max(p[1] for r in rings for p in r) + 5
                try:
                    with Env(**GDAL_ENV):       # (rasterio's environment is per thread)
                        ds, dm = pair()
                        win = from_bounds(x0, y0, x1, y1, ds.transform).round_offsets().round_lengths()
                        # (clipped to the raster: a window reaching past its edge is read short but placed by its own
                        # origin: every pixel shifted)
                        win = win.intersection(Window(0, 0, ds.width, ds.height))
                        dsm = ds.read(1, window=win, masked=True).astype("float64").filled(np.nan)
                        dem = dm.read(1, window=win, masked=True).astype("float64").filled(np.nan)
                        tr = ds.window_transform(win)
                except WindowError:
                    return
                except rasterio.errors.RasterioIOError as e:
                    with lock:
                        bad.append(str(e))
                    return
                got = []
                for k, ring in zip(ks, rings):
                    bid = ids[k]
                    cols = (np.array([p[0] for p in ring]) - tr.c) / tr.a
                    rws = (np.array([p[1] for p in ring]) - tr.f) / tr.e
                    c0, c1 = int(max(0, math.floor(cols.min()) - 1)), int(min(dsm.shape[1], math.ceil(cols.max()) + 2))
                    r0, r1 = int(max(0, math.floor(rws.min()) - 1)), int(min(dsm.shape[0], math.ceil(rws.max()) + 2))
                    if c1 - c0 < 3 or r1 - r0 < 3:
                        got.append((k, bid, {"id": bid, "reason": "outside"}, None, None, False))
                        continue
                    mask = rasterize(list(zip(cols - c0, rws - r0)), (r1 - r0, c1 - c0))
                    rec, why = measure(dsm[r0:r1, c0:c1], dem[r0:r1, c0:c1], mask, with_core=aerial)
                    core = rec.pop("_core", None) if rec else None
                    row = {"id": bid, "reason": why, "area_m2": int(mask.sum()), "survey": survey.rstrip("/").split("/")[-1]}
                    if rec and why not in ("ok", "heightonly"):
                        row.update(rec)
                    point = item = None
                    if why in ("ok", "heightonly"):
                        inner = erode(mask) & np.isfinite(dsm[r0:r1, c0:c1])
                        yy, xx = np.nonzero(inner)
                        j = int(np.argmin((yy - yy.mean()) ** 2 + (xx - xx.mean()) ** 2))
                        e = tr.c + (c0 + xx[j] + 0.5) * tr.a
                        n = tr.f + (r0 + yy[j] + 0.5) * tr.e
                        lo, la = inv.transform(e, n)
                        point = (la, lo, rec["code"], rec["height"], rec["roof"])
                        row.update(rec, lat=round(la, 6), lon=round(lo, 6))
                        if core is not None:
                            rr, cc = np.nonzero(core)
                            item = (tr.c + (c0 + cc + 0.5) * tr.a, tr.f + (r0 + rr + 0.5) * tr.e, rec["rough"])
                    got.append((k, bid, row, point, item, why != "nodata"))
                with lock:              # (what a square found goes in together: the records' order does not matter)
                    for k, bid, row, point, item, final in got:
                        if row["reason"] != "outside" or bid not in result:
                            result[bid] = row
                        if final:
                            seen[k] = True
                        if point is not None:
                            records.append(point)
                            rowof[len(records) - 1] = row
                            if item is not None:
                                items.append((len(records) - 1,) + item)

            with cf.ThreadPoolExecutor(THREADS) as ex:
                list(ex.map(square, cells.values()))
            for ds_ in opened:
                ds_.close()
            if bad:
                log(f"  {survey}{tname}: {len(bad)} unreadable squares, e.g. {bad[0]}")
    rows = list(result.values())
    if aerial and items:
        colours = add_colours(records, items, log)
        records = [r + (colours.get(i),) for i, r in enumerate(records)]
        for i, c in colours.items():            # (the report: which roofs got a colour)
            rowof[i]["rgb"] = "#%02x%02x%02x" % c
        log(f"aerial colours: {len(colours)} of {len(records)} roofs coloured")
    return records, rows


def build(boxes, cache_dir=None, log=say, aerial=True):
    """(records, rows) for the NZTM boxes [(name, xmin, ymin, xmax, ymax)]: every outline in them."""
    surveys = lidar_surveys(cache_dir, log)
    outlines, tiles = {}, []
    for name, *box in boxes:
        got = linz_outlines(box, log)
        log(f"{name}: {len(got)} outlines")
        outlines.update(got)
        for t in survey_tiles(surveys, box):
            if t[:2] not in [u[:2] for u in tiles]:
                tiles.append(t)
    order = {sv["p"]: i for i, sv in enumerate(surveys)}        # (newest survey first, as lidar_surveys ordered them)
    tiles.sort(key=lambda t: (order[t[0]], t[1]))
    return measure_outlines(outlines, surveys, tiles, log, aerial)


# ---------------------------------------------------------------------------------------------- the whole country
NZ_BOX = (-47.5, 166.3, -34.3, 178.7)                   # lod2roofs.SOURCES' "nz" box (south, west, north, east)


def z10_chunks():
    """[(x, y)] of the z10 tiles over New Zealand's box."""
    x0, y0 = tile_of(NZ_BOX[2], NZ_BOX[1])
    x1, y1 = tile_of(NZ_BOX[0], NZ_BOX[3])
    return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def z10_bounds(x, y):
    """(south, west, north, east) of a z10 tile."""
    n = 1 << ZOOM
    lat = lambda yy: math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * yy / n))))      # noqa: E731
    return lat(y + 1), x / n * 360.0 - 180.0, lat(y), (x + 1) / n * 360.0 - 180.0


def outline_count(box):
    q = {"where": "1=1", "geometry": f"{box[0]},{box[1]},{box[2]},{box[3]}", "geometryType": "esriGeometryEnvelope",
         "inSR": "2193", "returnCountOnly": "true", "f": "json"}
    return int(json.loads(fetch(OUTLINES + "?" + urllib.parse.urlencode(q))).get("count", 0))


def do_chunk(args):
    """Build one z10 tile's roofs into <stage>/<x>_<y>/ (resumable: a done.json says it is finished). Returns its summary."""
    x, y, stage, cache, aerial = args
    from pyproj import Transformer
    d = os.path.join(stage, f"{x}_{y}")
    done = os.path.join(d, "done.json")
    if os.path.exists(done):
        with open(done) as fh:
            return json.load(fh)
    import time
    t0 = time.time()
    s_, w_, n_, e_ = z10_bounds(x, y)
    _, *box = nztm_box("chunk", s_, w_, n_, e_)
    box = [box[0] - 300, box[1] - 300, box[2] + 300, box[3] + 300]
    lines = []

    def log(*a):
        lines.append(" ".join(str(v) for v in a))
    summary = {"chunk": [x, y], "outlines": 0, "records": 0}
    if outline_count(box) > 0:
        outlines = linz_outlines(box, log)
        inv = Transformer.from_crs("EPSG:2193", "EPSG:4326", always_xy=True)
        ids = list(outlines)
        cx = np.array([sum(p[0] for p in outlines[i]) / len(outlines[i]) for i in ids])
        cy = np.array([sum(p[1] for p in outlines[i]) / len(outlines[i]) for i in ids])
        lo, la = inv.transform(cx, cy)
        lo, la = np.asarray(lo), np.asarray(la)
        keep = (la >= s_) & (la < n_) & (lo >= w_) & (lo < e_)          # (each outline belongs to exactly one chunk)
        outlines = {ids[k]: outlines[ids[k]] for k in np.nonzero(keep)[0]}
        if outlines:
            surveys = lidar_surveys(cache, log)
            tiles = []
            for t in survey_tiles(surveys, (min(r[0] for ring in outlines.values() for r in ring) - 10,
                                            min(r[1] for ring in outlines.values() for r in ring) - 10,
                                            max(r[0] for ring in outlines.values() for r in ring) + 10,
                                            max(r[1] for ring in outlines.values() for r in ring) + 10)):
                tiles.append(t)
            order = {sv["p"]: i for i, sv in enumerate(surveys)}
            tiles.sort(key=lambda t: (order[t[0]], t[1]))
            records, rows = measure_outlines(outlines, surveys, tiles, log, aerial)
            if records:
                write_shards(records, d, FOLDER)
            summary.update(summarize(rows))
            summary["records"] = len(records)
    os.makedirs(d, exist_ok=True)
    summary["secs"] = round(time.time() - t0)
    with open(os.path.join(d, "log.txt"), "w") as fh:
        fh.write("\n".join(lines))
    with open(done, "w") as fh:
        json.dump(summary, fh)
    return summary


def merge_stage(stage, out):
    """The shards of every finished chunk under <stage> merged into <out>/<FOLDER>/<x>/<y>.npz (a record may stand in the
    next z10 tile to the chunk whose outline it is: those files are joined). Returns (records, files)."""
    parts = {}
    for chunk in sorted(os.listdir(stage)):
        root = os.path.join(stage, chunk, FOLDER)
        if not os.path.isdir(root):
            continue
        for xs in os.listdir(root):
            for fn in os.listdir(os.path.join(root, xs)):
                parts.setdefault((xs, fn), []).append(os.path.join(root, xs, fn))
    total = 0
    for (xs, fn), paths in sorted(parts.items()):
        arrs = []
        for p in paths:
            with np.load(p, allow_pickle=False) as z:
                n = len(z["lat"])
                arrs.append({k: z[k] for k in ("lat", "lon", "code", "height", "roof")} |
                            {"rgb": z["rgb"] if "rgb" in z.files else np.zeros((n, 3), np.uint8)})
        cat = {k: np.concatenate([a[k] for a in arrs]) for k in arrs[0]}
        order = np.lexsort((cat["lon"], cat["lat"]))
        cat = {k: v[order] for k, v in cat.items()}
        if not cat["rgb"].any():
            del cat["rgb"]
        os.makedirs(os.path.join(out, FOLDER, xs), exist_ok=True)
        buf = io.BytesIO()
        np.savez_compressed(buf, **cat)
        with open(os.path.join(out, FOLDER, xs, fn), "wb") as fh:
            fh.write(buf.getvalue())
        total += len(cat["lat"])
    return total, len(parts)


def summarize(rows):
    reasons, shapes = {}, {}
    for r in rows:
        reasons[r["reason"]] = reasons.get(r["reason"], 0) + 1
        if r.get("shape"):
            shapes[r["shape"]] = shapes.get(r["shape"], 0) + 1
    return {"outlines": len(rows), "reasons": reasons, "shapes": shapes}


def nztm_box(name, south, west, north, east):
    from pyproj import Transformer
    fwd = Transformer.from_crs("EPSG:4326", "EPSG:2193", always_xy=True)
    xs, ys = fwd.transform([west, east, west, east], [south, south, north, north])
    return (name, min(xs), min(ys), max(xs), max(ys))


def national(a):
    """--nz: every z10 chunk over New Zealand, a.jobs at a time, then merged into --out."""
    import multiprocessing as mp
    import time
    stage = a.stage or os.path.join(a.out, "_stage")
    os.makedirs(stage, exist_ok=True)
    lidar_surveys(a.cache, say)                         # (listed once here: the workers read the cache file)
    chunks = z10_chunks()
    if a.only:
        chunks = [tuple(int(v) for v in c.split(",")) for c in a.only]
    todo = [c for c in chunks if not os.path.exists(os.path.join(stage, f"{c[0]}_{c[1]}", "done.json"))]
    say(f"{len(chunks)} chunks, {len(chunks) - len(todo)} done, {len(todo)} to do, {a.jobs} at a time")
    t0, n_done, failed, totals = time.time(), 0, [], {"outlines": 0, "records": 0}
    ctx = mp.get_context("spawn")
    with ctx.Pool(a.jobs) as pool:
        for res in pool.imap_unordered(_chunk_safe, [(x, y, stage, a.cache, not a.no_aerial) for x, y in todo]):
            n_done += 1
            if "error" in res:
                failed.append(res["chunk"])
                say(f"[{n_done}/{len(todo)}] chunk {res['chunk']} FAILED: {res['error']}")
                continue
            totals["outlines"] += res.get("outlines", 0)
            totals["records"] += res.get("records", 0)
            say(f"[{n_done}/{len(todo)}] chunk {res['chunk']}: {res.get('outlines', 0)} outlines, {res.get('records', 0)} "
                f"records, {res.get('secs', 0)} s; elapsed {round((time.time() - t0) / 60)} min")
    n, files = merge_stage(stage, a.out)
    say(f"merged: {n} records in {files} shard(s) under {os.path.join(a.out, FOLDER)}; this run: {totals}; "
        f"failed chunks (run again to retry): {failed}")
    return 1 if failed else 0


def _chunk_safe(args):
    try:
        return do_chunk(args)
    except Exception as e:      # noqa: BLE001 (reported; the chunk is retried by a later run)
        import traceback
        traceback.print_exc()
        return {"chunk": [args[0], args[1]], "error": f"{type(e).__name__}: {e}"}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Measured roofs from lidar surface and terrain models (New Zealand).")
    ap.add_argument("--region", action="append", default=[], metavar="NAME:LAT,LON,KM",
                    help="a square of 2 x KM around LAT, LON (repeat for more)")
    ap.add_argument("--bbox", action="append", default=[], metavar="SOUTH,WEST,NORTH,EAST", help="a box in degrees")
    ap.add_argument("--nz", action="store_true", help="the whole country, z10 tile by tile (resumable)")
    ap.add_argument("--jobs", type=int, default=6, help="--nz: chunks built at once")
    ap.add_argument("--stage", help="--nz: where the chunks are kept until merged (default <out>/_stage)")
    ap.add_argument("--only", action="append", metavar="X,Y", help="--nz: just this z10 tile (repeat for more)")
    ap.add_argument("--out", required=True, help="shard folder root (BNE_LOD2_DIR for a local test)")
    ap.add_argument("--report", help="folder for records.csv and summary.json (not with --nz)")
    ap.add_argument("--no-aerial", action="store_true", help="no roof colours from the aerial photos")
    ap.add_argument("--cache", default=os.path.expanduser("~/.cache/beamng-earth/lidar-roofs"),
                    help="where the survey index is kept")
    a = ap.parse_args(argv)
    if a.nz:
        return national(a)
    boxes = []
    for spec in a.region:
        name, rest = spec.split(":", 1)
        lat, lon, km = (float(v) for v in rest.split(","))
        dlat = km * 1000.0 / 110540.0
        dlon = km * 1000.0 / (111320.0 * math.cos(math.radians(lat)))
        boxes.append(nztm_box(name, lat - dlat, lon - dlon, lat + dlat, lon + dlon))
    for i, spec in enumerate(a.bbox):
        boxes.append(nztm_box(f"box{i + 1}", *(float(v) for v in spec.split(","))))
    if not boxes:
        ap.error("give --region, --bbox or --nz")
    records, rows = build(boxes, cache_dir=a.cache, aerial=not a.no_aerial)
    n = write_shards(records, a.out, FOLDER) if records else 0
    s = summarize(rows)
    print(f"{len(records)} records in {n} shard(s) under {os.path.join(a.out, FOLDER)}")
    print(json.dumps(s))
    if a.report:
        os.makedirs(a.report, exist_ok=True)
        keys = ["id", "reason", "area_m2", "survey", "shape", "code", "height", "roof", "pitch", "rough", "rgb", "lat", "lon"]
        with open(os.path.join(a.report, "records.csv"), "w", newline="") as fh:
            w = csv.DictWriter(fh, keys, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        with open(os.path.join(a.report, "summary.json"), "w") as fh:
            json.dump(s, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
