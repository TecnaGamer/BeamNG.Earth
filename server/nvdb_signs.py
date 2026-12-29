"""Opt-in surveyed Norwegian name signs from NVDB type 96."""
import hashlib
import json
import math
import os
from pathlib import Path
import time
from urllib.parse import urlencode

import numpy as np

import countrybounds
import dirsigns
import dmath
import exitsigns
import fast
import imagery
import mapcells
import revisit
import staging

ON = os.environ.get("BNE_NVDB_SIGNS") == "on"
ABI = 1             # nvdb_signs.rs' NVDB_SIGNS_ABI
URL = "https://nvdbapiles.atlas.vegvesen.no/vegobjekter/api/v4/vegobjekter/96"
SIGN_FILTER = "egenskap(5530)=7756 OR egenskap(5530)=10684"
ZOOM = 15
PAGE_SIZE = 125
MAX_PAGES = 6
MAX_CELLS = 6
MAX_SIGNS = 20
CACHE_AGE = 14 * 24 * 60 * 60        # the fortnights the tiles' keys count (cache_parts): a cell serves its own only
PX_PER_M = 200.0
CELL_PAD_M = 20.0
COLOURS = {
    "white": ((250, 250, 246), (10, 10, 10)),
    "yellow": ((245, 205, 18), (10, 10, 10)),
    "blue": ((0, 70, 155), (255, 255, 255)),
    "green": ((0, 115, 68), (255, 255, 255)),
    "brown": ((104, 70, 50), (255, 255, 255)),
}


def _fortnight(t):
    return int(t // CACHE_AGE)


def _cell(md, key):
    path = Path(md.cache_dir, "nvdb-signs-v1", f"{key}.json")
    old = None
    try:
        # (by the key's fortnight, not by age: a 13 day old cell in a new fortnight's tile would be kept for 27 days)
        fresh = _fortnight(path.stat().st_mtime) == _fortnight(time.time())
        with path.open(encoding="utf-8") as stream:
            cached = json.load(stream)
        if isinstance(cached, list):
            if fresh:
                return cached
            old = cached
    except (OSError, ValueError):
        pass

    try:
        return _fetch(md, key, path)
    except Exception:
        if old is None:
            raise
        # offline, or NVDB down: the last fortnight's signs, in a tile that is not kept under the new key
        revisit.fault(here=True)
        return old


def _fetch(md, key, path):
    query = {
        "kartutsnitt": ",".join(f"{edge:.7f}" for edge in key.bounds()),
        "srid": "4326",
        "inkluder": "metadata,egenskaper,geometri,lokasjon",
        "inkluderAntall": "false",
        "egenskap": SIGN_FILTER,
        "antall": PAGE_SIZE,
    }
    records, seen = [], set()
    for _ in range(MAX_PAGES):
        response = md.fetcher.get(f"{URL}?{urlencode(query)}", headers={"X-Client": "BeamNG.Earth"},
                                  lane="nvdb-signs", max_bytes=1024 * 1024)
        cursor, page = fast._ef.nvdb_sign_page(response.body)
        records.extend(page)
        if cursor is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with staging.staged_write(str(path)) as tmp:
                with open(tmp, "w", encoding="utf-8") as stream:
                    json.dump(records, stream, separators=(",", ":"), ensure_ascii=False)
            return records
        if cursor in seen:
            raise ValueError("repeated NVDB signs cursor")
        seen.add(cursor)
        query["start"] = cursor
    raise ValueError("NVDB signs page limit")


def _face(out_dir, vfs_dir, colour, name, subtitle):
    bg, ink = COLOURS[colour]
    flat = [*bg, *ink, *ink, 0, 0, 0, 0.19, 0.55, 0.8, 3.4, 0.018, 0.014, 0.03, 0.0, 0.0]
    content = json.dumps([1, flat, name, subtitle, PX_PER_M], ensure_ascii=False).encode("utf-8")
    material = "bne_nvdb_" + hashlib.sha256(content).hexdigest()[:12]
    filename = material + ".color.dds"
    path = os.path.join(out_dir, filename)
    picture, width, height = fast._ef.dirsign_town_face(name, subtitle, False, flat, PX_PER_M)
    if not os.path.isfile(path):
        imagery.write_picture_dds(path, picture)
    return material, f"{vfs_dir}/{filename}", width, height


def _coverage(frame, box):
    if not ON:
        return None
    x0, y0, x1, y1 = box
    xs = np.array([x0, x0, x1, x1, (x0 + x1) / 2])
    ys = np.array([y0, y1, y0, y1, (y0 + y1) / 2])
    lats, lons, _ = frame.enu_to_geodetic(xs, ys, 0.0)
    lat0, lon0 = float(lats.min()), float(lons.min())
    lat1, lon1 = float(lats.max()), float(lons.max())
    if lat1 < 57.5 or lat0 > 72.0 or lon1 < 3.8 or lon0 > 32.6:
        return None
    borders = countrybounds.bundled()
    if "NO" not in borders.codes_at(list(zip(lats, lons))):
        return None
    return borders, (lat0, lon0, lat1, lon1)


def cache_parts(frame, box):
    """An opted-in sign tile in Norway has its own revisit-cache key."""
    if _coverage(frame, box) is None:
        return ()
    return (("nvdb-signs-v1", countrybounds.signature(), _fortnight(time.time())),)


def build_tile(md, frame, box, elev, decks, out_dir, vfs_dir):
    coverage = _coverage(frame, box)
    if coverage is None:
        return None, {}
    borders, bounds = coverage
    lat0, lon0, lat1, lon1 = bounds
    x0, y0, x1, y1 = box
    lat_pad = CELL_PAD_M / 110_000.0
    lon_pad = lat_pad / dmath.cos(math.radians(lat1))
    keys = mapcells.cells_for_bbox(lat0 - lat_pad, lon0 - lon_pad, lat1 + lat_pad, lon1 + lon_pad,
                                 z=ZOOM, max_cells=MAX_CELLS)
    if not keys:
        return None, {}
    fast.require_abi("NVDB_SIGNS_ABI", ABI, "Norwegian NVDB signs")
    rows = {}
    for key in keys:
        for row in _cell(md, key):
            rows.setdefault(row[0], row)
    if not rows:
        return None, {}

    dirsigns._set_fonts()
    signs, faces = [], {}
    materials = [dirsigns.METAL]
    # (by the id alone, which is unique here: a cell read from the disk has lists, a fetched one tuples, and the two do
    # not compare)
    for _, (lat, lon, ref_lat, ref_lon), mode, colour, label, subtitle in sorted(rows.values(), key=lambda r: r[0]):
        if len(signs) >= MAX_SIGNS:
            break
        if not (lat0 <= lat <= lat1 and lon0 <= lon <= lon1):
            continue
        if borders.codes_at([(lat, lon), (ref_lat, ref_lon)]) != ["NO", "NO"]:
            continue
        lats = np.array([lat, ref_lat])
        lons = np.array([lon, ref_lon])
        x, y, _ = frame.geodetic_to_enu(lats, lons, 0.0)
        if not (x0 <= x[0] < x1 and y0 <= y[0] < y1) or exitsigns._on_deck((x[0], y[0]), decks, 1.5):
            continue
        tangent = fast._ef.nvdb_sign_facing([x[0], y[0]], [x[1], y[1]], mode)
        if tangent is None:
            continue
        z = frame.geodetic_to_enu(lats, lons, elev(lats, lons))[2]
        if not np.all(np.isfinite(z)):
            continue
        name, tex, width, height = _face(out_dir, vfs_dir, colour, label, subtitle)
        if name not in faces:
            materials.append(name)
            faces[name] = tex
        signs.append([x[0], y[0], z[0], z[1], *tangent, width, height, materials.index(name), 1.2])
    if not signs:
        return None, {}
    verts, tris, uv, mats = fast._ef.dirsign_mesh(np.ascontiguousarray(signs, np.float64), [x0, y0, 0.0])
    if not len(tris):
        return None, {}
    return (verts, tris, uv, materials, mats), faces
