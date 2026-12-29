"""France's measured buildings: IGN BD TOPO `batiment` (Etalab Licence Ouverte 2.0) joined to the map's footprints.

Ported from Madderose's PR #456 (ign_fr.py: the WFS request, the material codes, the idea of joining BD TOPO's heights,
storeys, roof / wall materials and use to the map's buildings), rebuilt the way the German LoD2 roofs (lod2roofs.py)
and the IGN road heights (roadz.py) flow: nothing on a tile's path waits serially on IGN.

- What comes down: per z14 map cell, the cell's `batiment` objects from the Geoplateforme WFS (data.geopf.fr, the
  "ign_wfs" lane of netfetch: its rate limit, User-Agent and host policy; gzip; 5 000 a page, a central Paris cell is
  ~5 400 buildings, ~0.6 MB gzipped a page). Kept on disk as one small record per building (BDTOPO_DIR/<z>/<x>/<y>.npz:
  a point inside its outline, its area, eave height, roof rise, storeys, dwellings, wall / roof material codes, use,
  nature, its id and its outer outline; earthfast.bdtopo_points). A cell with no French building is kept as an empty record
  set; a failed request is not kept (asked again after RETRY_S), so the predicted buildings are never cached for good.
- When: MapData.warm / prefetch of a cell's buildings layer starts the cell's download in the background (THREADS at
  once, one process per cell: xproc lock), so it runs beside the Overture download of the same cell. A road or far
  building tile waits for its cells' records together (wait(), at most WAIT_S, SLOW_WAIT_S for a while after one did
  not come); MapData.cell() joins the records into a decoded buildings layer as soon as they are there and never waits.
  A French buildings layer handed out without its records is a revisit fault (the tile built from it is not kept).
- The join (earthfast.bdtopo_match): the record whose point stands inside a footprint, the largest when several do.
  What the map says itself wins (a mapped height, storeys, roof shape, materials or class are kept); a machine-learned
  height (buildings.ML_HEIGHT_SOURCES) gives way to the measured one.

- The buildings the map lacks (PR #1422, Madderose; extras(), BNE_BDTOPO_EXTRA): the records that touch no footprint of
  the map become a buildings layer of their own beside the map's (earthfast.bdtopo_unmatched). The map's layer is never
  changed: only who waits for the records reads them (the building tiles, wait() before; the trees' masks,
  vegetation.py), so the road walls and all else made from the map's outlines cannot depend on when a download ended.

BD TOPO's `hauteur` is the height from the lowest ground to the lowest point of the roof (the eaves: checked against
altitude_minimale_toit - altitude_minimale_sol on 500 Aix-en-Provence buildings, 2026-11-10); the roof's rise is
altitude_maximale_toit - altitude_minimale_toit (none in central Paris). The material codes are the DGFiP's (MAJIC):
walls 1 stone, 2 millstone, 3 concrete, 4 brick, 5 concrete block, 6 wood, 9 other; roofs 1 tiles, 2 slate, 3 zinc /
aluminium, 4 concrete, 9 other; two digits, the first the main material (Paris: roofs "30", zinc; Aix: "10", tiles).

Off: BNE_BDTOPO=off. Outside France (FRANCE: a coarse outline of the mainland and Corsica, the overseas departments'
boxes) nothing is asked and nothing changes.
"""
import gzip
import logging
import math
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import fast
import dmath
import mapcells

log = logging.getLogger("earthd.bdtopo")

ON = os.environ.get("BNE_BDTOPO", "on") != "off"
NATIVE = 183                    # earthfast.VERSION of bdtopo_points / bdtopo_match
# the buildings the map lacks (extras). BNE_: what is built changes with it, so it is in the revisit cache's code key
EXTRA_ON = ON and os.environ.get("BNE_BDTOPO_EXTRA", "on") != "off"
VERSION = 2                     # the records' layout on disk (BDTOPO_DIR: v2 adds id, coord_off, ring_lonlat)
WFS_URL = "https://data.geopf.fr/wfs/ows"
LANE = "ign_wfs"                # (roadz's lane: one bucket for IGN's WFS)
PAGE = 5000                     # the Geoplateforme's most features a request
PAGES = 12
FIELDS = ("geometrie,cleabs,nature,usage_1,construction_legere,nombre_d_etages,nombre_de_logements,"
          "materiaux_des_murs,materiaux_de_la_toiture,hauteur,altitude_minimale_toit,altitude_maximale_toit")
THREADS = 4                     # background cell downloads at once per process (the host allows 12, roadz shares it)
# (BNGE_: not part of the revisit cache's code key; the wait changes when a tile is built, not what)
WAIT_S = float(os.environ.get("BNGE_BDTOPO_WAIT", "4"))
SLOW_WAIT_S = 0.5               # a tile's wait for a while after one did not come in WAIT_S (a slow line, IGN busy)
SLOW_FOR_S = 60.0
RETRY_S = 600.0                 # a cell whose download failed is asked again after this
LOCK_WAIT_S = 90.0              # another process downloading the same cell: waited for this long at most
MEM_CELLS = 128
RISE_FLAT_M = 0.8               # a measured roof rise below this: a flat roof (Aix's pitched roofs: 1.2-4.5 m; the
                                # same as buildings.RISE_FLAT_M)
RISE_MAX_M = 15.0               # above: a tower's spire or a bad survey point, no roof rise known

# metropolitan France (lon, lat), a coarse outline a few km outside the land borders and off the coast: a cell is
# French when it overlaps it. Monaco, Andorra and a strip of the neighbours' border towns fall inside: their cells ask
# once and keep an empty record set (the WFS has no buildings there).
_MAINLAND = np.array([
    (2.50, 51.12), (2.95, 50.82), (3.30, 50.82), (3.75, 50.56), (4.25, 50.38), (4.72, 50.21), (4.90, 50.20),
    (4.95, 49.82), (5.45, 49.62), (5.85, 49.58), (6.40, 49.50), (6.75, 49.25), (7.10, 49.18), (7.65, 49.10),
    (8.27, 49.01), (7.95, 48.62), (7.70, 48.30), (7.65, 47.95), (7.62, 47.60), (7.20, 47.52), (6.98, 47.52),
    (6.50, 47.12), (6.20, 46.75), (6.15, 46.42), (6.00, 46.30), (6.25, 46.32), (6.55, 46.47), (6.85, 46.45),
    (6.85, 46.12), (7.08, 45.85), (7.20, 45.48), (6.90, 45.12), (7.10, 44.85), (6.95, 44.45), (7.12, 44.20),
    (7.72, 44.12), (7.60, 43.70), (7.10, 43.38), (6.20, 42.95), (5.00, 43.10), (4.20, 43.35), (3.40, 43.10),
    (3.10, 42.40), (2.55, 42.30), (1.95, 42.32), (1.40, 42.40), (0.70, 42.78), (0.00, 42.62), (-0.75, 42.88),
    (-1.40, 42.98), (-1.85, 43.30), (-1.95, 43.55), (-1.55, 44.60), (-1.50, 45.40), (-2.45, 46.55), (-2.85, 47.15),
    (-3.60, 47.55), (-4.85, 47.70), (-5.25, 48.40), (-4.80, 48.80), (-3.00, 49.00), (-1.95, 48.75), (-2.05, 49.75),
    (-1.20, 49.80), (-0.20, 49.45), (0.05, 49.75), (1.40, 50.15), (1.50, 51.00)], np.float64)
# Corsica, and the overseas departments (lon0, lat0, lon1, lat1): Guadeloupe, Martinique, Guyane, La Reunion, Mayotte
_BOXES = ((8.50, 41.33, 9.62, 43.05), (-61.90, 15.80, -60.95, 16.55), (-61.25, 14.35, -60.75, 14.90),
          (-54.70, 2.05, -51.55, 5.85), (55.15, -21.42, 55.88, -20.85), (44.95, -13.05, 45.35, -12.60))

# what the records' codes become (the map's own value always wins): use (usage_1) and nature, in USES / NATURES order
USES = ("", "Résidentiel", "Commercial et services", "Industriel", "Agricole", "Religieux", "Sportif", "Annexe")
NATURES = ("", "Eglise", "Chapelle", "Serre", "Silo", "Industriel, agricole ou commercial")
WALLS = {1: "stone", 2: "stone", 3: "concrete", 4: "brick", 5: "plaster", 6: "wood"}
ROOFS = {1: "tile", 2: "slate", 3: "zinc", 4: "concrete"}
HOUSE_MAX_M2 = 300.0            # one dwelling, at most 3 storeys, at most this big: a house
SHED_MAX_M2 = 100.0             # an annex or a light construction this small: a shed
GENERIC_CLASSES = ("", "yes", "building")


def _in_ring(ring, x, y):
    c = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[i - 1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            c = not c
    return c


def covers(bounds):
    """Does a cell (lon0, lat0, lon1, lat1) overlap France (FRANCE's outline or boxes)? Pure, no network."""
    lon0, lat0, lon1, lat1 = (float(v) for v in bounds)
    for b in _BOXES:
        if lon1 >= b[0] and lon0 <= b[2] and lat1 >= b[1] and lat0 <= b[3]:
            return True
    if lon1 < -5.3 or lon0 > 8.3 or lat1 < 42.2 or lat0 > 51.2:
        return False
    for x, y in ((lon0, lat0), (lon1, lat0), (lon0, lat1), (lon1, lat1), ((lon0 + lon1) / 2, (lat0 + lat1) / 2)):
        if _in_ring(_MAINLAND, x, y):
            return True
    m = _MAINLAND
    return bool(((m[:, 0] >= lon0) & (m[:, 0] <= lon1) & (m[:, 1] >= lat0) & (m[:, 1] <= lat1)).any())


def _key(key):
    return mapcells.CellKey(int(key[0]), int(key[1]), int(key[2]))


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return math.nan
    return f if math.isfinite(f) else math.nan


def _code(v):
    s = str(v or "").strip()
    return int(s) if s.isdigit() and len(s) <= 2 else 255


def parse(features):
    """The records (dict of arrays) of BD TOPO `batiment` GeoJSON features (CRS:84): one per building with an outline
    of 3 points or more. Pure (but for the native points)."""
    import mapgeom
    fast.require(NATIVE, "bdtopo_points")
    coords, off, ids = [], [0], []
    h, rise, floors, dwell, wall, roof, use, nat, light = [], [], [], [], [], [], [], [], []
    for f in features or ():
        if not isinstance(f, dict):
            continue
        g = f.get("geometry") or {}
        cs = g.get("coordinates") if isinstance(g, dict) else None
        if not isinstance(cs, list) or not cs:
            continue
        multi = g.get("type") == "MultiPolygon"
        ring = cs[0] if g.get("type") == "Polygon" else (cs[0][0] if multi and cs[0] else None)
        try:
            ring = np.asarray([(float(p[0]), float(p[1])) for p in ring], np.float64)
        except (TypeError, ValueError, IndexError):
            continue
        if len(ring) < 4 or not np.isfinite(ring).all():
            continue
        p = f.get("properties") or {}
        fid = str(p.get("cleabs") or f.get("id") or f"b{len(ids)}").strip()
        ids.append(fid or f"b{len(ids)}")
        coords.append(ring)
        off.append(off[-1] + len(ring))
        eave = _num(p.get("hauteur"))
        h.append(eave if eave > 0 else math.nan)
        r = _num(p.get("altitude_maximale_toit")) - _num(p.get("altitude_minimale_toit"))
        rise.append(r if 0.0 <= r <= RISE_MAX_M else math.nan)
        nf = _num(p.get("nombre_d_etages"))
        floors.append(int(nf) if nf > 0 else 0)
        nd = _num(p.get("nombre_de_logements"))
        dwell.append(int(nd) if nd >= 0 else -1)
        wall.append(_code(p.get("materiaux_des_murs")))
        roof.append(_code(p.get("materiaux_de_la_toiture")))
        u = str(p.get("usage_1") or "")
        use.append(USES.index(u) if u in USES else 0)
        n_ = str(p.get("nature") or "")
        nat.append(NATURES.index(n_) if n_ in NATURES else 0)
        light.append(bool(p.get("construction_legere")))
    if coords:
        ring_lonlat = np.ascontiguousarray(np.concatenate(coords), np.float64)
        coord_off = np.asarray(off, np.int64)
        pts, area = fast._ef.bdtopo_points(coord_off, ring_lonlat)
    else:
        ring_lonlat = np.zeros((0, 2), np.float64)
        coord_off = np.zeros(1, np.int64)
        pts, area = np.zeros((0, 2)), np.zeros(0)
    return {"lon": np.asarray(pts[:, 0], np.float64), "lat": np.asarray(pts[:, 1], np.float64),
            "area": np.asarray(area, np.float32), "h": np.asarray(h, np.float32),
            "rise": np.asarray(rise, np.float32), "floors": np.asarray(floors, np.int16),
            "dwell": np.asarray(dwell, np.int16), "wall": np.asarray(wall, np.uint8),
            "roof": np.asarray(roof, np.uint8), "use": np.asarray(use, np.uint8), "nature": np.asarray(nat, np.uint8),
            "light": np.asarray(light, bool),
            "id": mapgeom.text_column(ids) if ids else np.zeros(0, "<U1"),
            "coord_off": coord_off, "ring_lonlat": ring_lonlat}


FIELDS_NPZ = ("lon", "lat", "area", "h", "rise", "floors", "dwell", "wall", "roof", "use", "nature", "light",
              "id", "coord_off", "ring_lonlat")


def interpret(r):
    """The map attributes each record gives (arrays over the records): height (m, total: eaves + roof rise; NaN none),
    eave_only (the height is the eaves' alone: no rise measured), roof_rise (m, NaN none), num_floors (NaN none),
    facade_material / roof_material / class (str, "" none). Pure."""
    n = len(r["lon"])
    h = r["h"].astype(np.float64)
    rise = r["rise"].astype(np.float64)
    out = {"height": np.where(np.isfinite(rise) & (rise >= RISE_FLAT_M), h + rise, h),
           "eave_only": ~np.isfinite(rise), "roof_rise": rise,
           "num_floors": np.where(r["floors"] > 0, r["floors"], np.nan)}
    use, nat, area = r["use"], r["nature"], r["area"].astype(np.float64)
    cls = np.full(n, "", dtype=object)
    cls[use == USES.index("Commercial et services")] = "commercial"
    cls[use == USES.index("Industriel")] = "industrial"
    cls[use == USES.index("Agricole")] = "farm_auxiliary"
    cls[((use == USES.index("Annexe")) | r["light"]) & (area < SHED_MAX_M2)] = "shed"
    cls[(use == USES.index("Résidentiel")) & (r["dwell"] == 1) & (r["floors"] <= 3) & (area < HOUSE_MAX_M2)] = "house"
    cls[nat == NATURES.index("Serre")] = "greenhouse"
    cls[nat == NATURES.index("Silo")] = "silo"
    cls[nat == NATURES.index("Eglise")] = "church"
    cls[nat == NATURES.index("Chapelle")] = "chapel"
    w1 = r["wall"].astype(np.int64) // 10
    w1 = np.where(r["wall"] < 10, r["wall"], w1)            # (a one-digit code: that digit)
    wall = np.array([WALLS.get(int(c), "") for c in w1], dtype=object)
    # (concrete walls of a house or a block of flats are rendered in France: plaster; bare on a shed or a works)
    housing = np.isin(use, (USES.index("Résidentiel"), USES.index("Commercial et services"), 0))
    wall[(wall == "concrete") & housing] = "plaster"
    r1 = np.where(r["roof"] < 10, r["roof"], r["roof"].astype(np.int64) // 10)
    roof = np.array([ROOFS.get(int(c), "") for c in r1], dtype=object)
    out.update(cls=cls, facade_material=wall, roof_material=roof)
    return out


def join(feats, recs):
    """The attrs of buildings layer feats with what the records add (a new dict: the layer is shared, it is swapped
    whole), or None when no footprint has a record. The map's own values stay. recs: Records."""
    import mapgeom
    n = len(feats)
    if n == 0 or recs.n == 0:
        return None
    po, ro, co = (np.asarray(a, np.int64) for a in (feats.part_off, feats.ring_off, feats.coord_off))
    has = (po[1:] > po[:-1]) & (np.asarray(feats.kind) == mapgeom.POLYGON)
    first = ro[np.minimum(po[:-1], len(ro) - 1)]
    first = np.minimum(first, len(co) - 2)
    start = np.where(has, co[first], 0)
    end = np.where(has, co[first + 1], 0)
    idx = np.asarray(fast._ef.bdtopo_match(np.ascontiguousarray(start), np.ascontiguousarray(end),
                                           np.ascontiguousarray(feats.lonlat, np.float64), recs.lon, recs.lat,
                                           recs.area.astype(np.float64)), np.int64)
    m = idx >= 0
    if not m.any():
        return None
    j = idx[m]
    a = dict(feats.attrs)
    it = recs.attrs

    def num_col(name):
        v = a.get(name)
        return np.asarray(v, np.float32).copy() if v is not None else np.full(n, np.nan, np.float32)

    def text(name):
        v = a.get(name)
        return np.asarray(v).astype(str).astype(object) if v is not None else np.full(n, "", dtype=object)

    import buildings
    src = text("height_src")
    height = num_col("height")
    ml = np.isin(src, list(buildings.ML_HEIGHT_SOURCES))
    rec_h = it["height"][j]
    take = ~np.isfinite(height[m]) | ml[m]
    take &= np.isfinite(rec_h)
    rows = np.flatnonzero(m)[take]
    height[rows] = rec_h[take]
    src[rows] = np.where(it["eave_only"][j][take], "ign_bdtopo_eave", "ign_bdtopo")
    a["height"], a["height_src"] = height, mapgeom.text_column(src.tolist())
    floors = num_col("num_floors")
    rec_f = it["num_floors"][j]
    t = ~np.isfinite(floors[m]) & np.isfinite(rec_f)
    floors[np.flatnonzero(m)[t]] = rec_f[t]
    a["num_floors"] = floors
    # the measured rise (plan: a pitched or flat roof where the map names none), and the roof's own height
    rise = np.full(n, np.nan, np.float32)
    rise[m] = it["roof_rise"][j]
    a["roof_rise"] = rise
    rh = num_col("roof_height")
    rec_r = it["roof_rise"][j]
    t = ~np.isfinite(rh[m]) & np.isfinite(rec_r) & (rec_r >= RISE_FLAT_M)
    rh[np.flatnonzero(m)[t]] = rec_r[t]
    a["roof_height"] = rh
    for name, key in (("facade_material", "facade_material"), ("roof_material", "roof_material"), ("class", "cls")):
        col = text(name)
        rec_v = it[key][j]
        t = np.isin(np.char.lower(col[m].astype(str)), GENERIC_CLASSES if name == "class" else ("",)) & (rec_v != "")
        col[np.flatnonzero(m)[t]] = rec_v[t]
        a[name] = mapgeom.text_column(col.tolist())
    return a


def native(name):
    """earthfast's function name, or RuntimeError with what to do (a binary older than this source)."""
    f = getattr(fast._ef, name, None)
    if f is None:
        raise RuntimeError(f"earthfast has no {name}: rebuild it (tools/build_native.py)")
    return f


def _outlines(layers):
    """(start, end, lonlat) of the first outer rings of buildings layers' polygons, one after another."""
    import mapgeom
    starts, ends, lls, at = [], [], [], 0
    for f in layers:
        if f is None or not len(f):
            continue
        po, ro, co = (np.asarray(a, np.int64) for a in (f.part_off, f.ring_off, f.coord_off))
        has = (po[1:] > po[:-1]) & (np.asarray(f.kind) == mapgeom.POLYGON)
        first = np.minimum(ro[np.minimum(po[:-1], len(ro) - 1)], len(co) - 2)
        starts.append(np.where(has, co[first] + at, 0))
        ends.append(np.where(has, co[first + 1] + at, 0))
        lls.append(np.asarray(f.lonlat, np.float64).reshape(-1, 2))
        at += len(lls[-1])
    if not lls:
        return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros((0, 2), np.float64)
    return (np.ascontiguousarray(np.concatenate(starts), np.int64),
            np.ascontiguousarray(np.concatenate(ends), np.int64), np.ascontiguousarray(np.concatenate(lls), np.float64))


def unmatched(layers, recs, bounds=None):
    """A buildings Features of the records in recs that touch no footprint of layers (the map's buildings layers) and
    whose point lies in bounds ((lon0, lat0, lon1, lat1); None: any), sorted by their '~ign:<id>' key, or None when
    there are none. Pure."""
    import buildings
    import mapgeom
    if recs.n == 0 or not len(recs.ring_lonlat):
        return None
    start, end, ll = _outlines(layers)
    b = tuple(float(v) for v in bounds) if bounds is not None else (-180.0, -90.0, 180.0, 90.0)
    idx, ids, coord_off, ring_ll = native("bdtopo_unmatched")(
        start, end, ll, recs.lon, recs.lat, recs.area.astype(np.float64),
        recs.coord_off, recs.ring_lonlat, list(recs.ids), b, float(buildings.MIN_AREA_M2))
    idx = np.asarray(idx, np.int64)
    if len(idx) == 0:
        return None
    m = len(idx)
    it = recs.attrs
    rec_h = it["height"][idx].astype(np.float32)
    rec_r = it["roof_rise"][idx].astype(np.float32)
    rec_f = it["num_floors"][idx].astype(np.float32)
    has_h = np.isfinite(rec_h)
    h_src = np.where(~has_h, "", np.where(it["eave_only"][idx], "ign_bdtopo_eave", "ign_bdtopo"))
    rh = np.where(np.isfinite(rec_r) & (rec_r >= RISE_FLAT_M), rec_r, np.nan).astype(np.float32)
    step = np.arange(m + 1, dtype=np.int64)
    id_col = mapgeom.text_column(ids)
    empty_txt = mapgeom.text_column([""] * m)
    nan_col = np.full(m, np.nan, np.float32)
    false_col = np.zeros(m, bool)
    attrs = {
        "subtype": mapgeom.text_column(["building"] * m),
        "class": mapgeom.text_column(it["cls"][idx].tolist()),
        "name": empty_txt,
        "src_dataset": mapgeom.text_column(["IGN_BDTOPO"] * m),
        "src_record": empty_txt,         # (OpenStreetMap's ways are looked up by it: osmyears, landmarks)
        "roof_shape": empty_txt,
        "roof_orientation": empty_txt,
        "roof_material": mapgeom.text_column(it["roof_material"][idx].tolist()),
        "roof_color": empty_txt,
        "facade_material": mapgeom.text_column(it["facade_material"][idx].tolist()),
        "facade_color": empty_txt,
        "height_src": mapgeom.text_column(h_src.tolist()),
        "height": rec_h,
        "min_height": nan_col.copy(),
        "num_floors": rec_f,
        "num_floors_underground": nan_col.copy(),
        "min_floor": nan_col.copy(),
        "level": nan_col.copy(),
        "roof_rise": rec_r,
        "roof_height": rh,
        "roof_direction": nan_col.copy(),
        "is_underground": false_col.copy(),
        "has_parts": false_col.copy(),
    }
    return mapgeom.Features(
        layer="buildings", ids=id_col, kind=np.full(m, mapgeom.POLYGON, np.uint8),
        part_off=step, ring_off=step.copy(), coord_off=np.asarray(coord_off, np.int64),
        lonlat=np.ascontiguousarray(ring_ll, np.float64),
        own=np.ones(m, bool), clipped=np.zeros(m, bool), attrs=attrs)


def extras(md, keys, kind="demand"):
    """[Features] of the buildings the map lacks in the French ones of the map cells keys (one layer a cell: a building
    belongs to the cell its point lies in). For a caller that waited for the records (Source.wait): a cell whose
    records are not here is a revisit fault and gives none. md: mapdata.MapData."""
    src = getattr(md, "bdtopo", None)
    out = []
    if src is None or not EXTRA_ON:
        return out
    import revisit
    for key in keys:
        key = _key(key)
        if not covers(key.bounds()):
            continue
        recs = src.cached(key)
        if recs is None:
            revisit.fault(here=True)
            continue
        if recs.n:
            try:
                got = _extra(md, key, recs, kind)
            except Exception as e:      # (the map's buildings alone; not kept)
                log.warning("bdtopo extras %s: %s: %s", key, type(e).__name__, e)
                revisit.fault(here=True)
                continue
            if got is not None:
                out.append(got)
    return out


def _extra(md, key, recs, kind):
    """extras() of one cell: its records against its own footprints and, for an outline over the cell's edge, those of
    the cells it reaches into (a building mapped wholly on the other side of the seam was doubled). Kept on recs for as
    long as the footprints read are the same objects."""
    import weakref

    def layer(k):
        return md.cell(k, layers=("buildings",), kind=kind).layers.get("buildings")

    memo = recs.__dict__.get("_extra")
    if memo is not None and all(layer(k) is ref() for k, ref in memo[0]):
        return memo[1]
    bounds = key.bounds()
    read = [(key, layer(key))]
    got = unmatched([read[0][1]], recs, bounds)
    if got is not None:
        lon0, lat0, lon1, lat1 = bounds
        a = got.coord_off[:-1]
        lo, hi = np.minimum.reduceat(got.lonlat, a), np.maximum.reduceat(got.lonlat, a)
        near = set()
        for i in np.flatnonzero((lo[:, 0] < lon0) | (lo[:, 1] < lat0) | (hi[:, 0] >= lon1) | (hi[:, 1] >= lat1)):
            near.update(mapcells.cells_for_bbox(float(lo[i, 1]), float(lo[i, 0]), float(hi[i, 1]), float(hi[i, 0])))
        near.discard(key)
        if near:
            read += [(k, layer(k)) for k in sorted(near)]
            got = unmatched([f for _k, f in read], recs, bounds)
    if all(f is not None for _k, f in read):
        recs.__dict__["_extra"] = ([(k, weakref.ref(f)) for k, f in read], got)
    return got


def tree_mask(recs, layers):
    """The buildings a cell's trees keep off that the map lacks: its records (the outlines reaching into the cell from
    outside too) that touch no footprint of layers (the 3 x 3 cells' buildings), or None."""
    return unmatched(layers, recs) if EXTRA_ON and recs is not None and recs.n else None


class Records:
    """A cell's records (FIELDS_NPZ arrays) and what they give (interpret)."""

    def __init__(self, arrays):
        self.lon = np.ascontiguousarray(arrays["lon"], np.float64)
        self.lat = np.ascontiguousarray(arrays["lat"], np.float64)
        self.area = np.ascontiguousarray(arrays["area"], np.float32)
        self.n = len(self.lon)
        self.ids = ([str(x) for x in arrays["id"].tolist()] if "id" in arrays
                    else [f"b{i}" for i in range(self.n)])
        self.coord_off = (np.ascontiguousarray(arrays["coord_off"], np.int64) if "coord_off" in arrays
                          else np.zeros(self.n + 1, np.int64))
        self.ring_lonlat = (np.ascontiguousarray(arrays["ring_lonlat"], np.float64) if "ring_lonlat" in arrays
                            else np.zeros((0, 2), np.float64))
        self.raw = arrays
        self.attrs = interpret(arrays) if self.n else {}


EMPTY = Records({**{k: np.zeros(0) for k in FIELDS_NPZ},
                 "id": np.zeros(0, "<U1"),
                 "coord_off": np.zeros(1, np.int64),
                 "ring_lonlat": np.zeros((0, 2), np.float64)})


class Source:
    """The cells' records: fetched in the background, kept on disk and in memory (see the module docstring)."""

    # (what a layer of the same WFS sets for itself: hedgerows.py, cropland.py)
    NAME, FOLDER, FIELDS_NPZ, EMPTY = "bdtopo", ("bdtopo", f"v{VERSION}"), FIELDS_NPZ, EMPTY
    TYPENAME, FIELDS, SORTBY = "BDTOPO_V3:batiment", FIELDS, "cleabs"

    @staticmethod
    def on():
        return ON

    @staticmethod
    def parse(features):
        return parse(features)

    @staticmethod
    def records(arrays):
        return Records(arrays)

    def __init__(self, cache_dir, fetcher):
        self.dir = os.path.join(cache_dir, *self.FOLDER) if cache_dir else None
        self.fetcher = fetcher
        self._lock = threading.Lock()
        self._mem = OrderedDict()           # (z, x, y) -> Records
        self._pending = {}                  # (z, x, y) -> threading.Event of its background download
        self._failed = {}                   # (z, x, y) -> time its download failed
        self._ex = None
        self._slow_until = 0.0
        self.stats = {"cells": 0, "requests": 0, "bytes": 0, "seconds": 0.0, "waits": 0, "missed": 0,
                      "wait_s": 0.0}

    def path(self, key):
        return os.path.join(self.dir, str(key.z), str(key.x), f"{key.y}.npz") if self.dir else None

    def wanted(self, key):
        return self.on() and covers(_key(key).bounds())

    def on_disk(self, key):
        """Are the cell's records on disk (an empty record set too; not read)?"""
        p = self.path(_key(key))
        return bool(p) and os.path.exists(p)

    # ---- what is here ----
    def cached(self, key):
        """The cell's Records in memory or on disk, or None (never the network)."""
        key = _key(key)
        k = (key.z, key.x, key.y)
        with self._lock:
            got = self._mem.get(k)
            if got is not None:
                self._mem.move_to_end(k)
                return got
        p = self.path(key)
        if not p or not os.path.exists(p):
            return None
        try:
            with np.load(p, allow_pickle=False) as z:
                got = (self.records({f: z[f] for f in self.FIELDS_NPZ}) if self.FIELDS_NPZ[0] in z.files
                       else self.EMPTY)
        except Exception as e:          # (cut short, an older layout: fetched again)
            log.debug("%s read %s: %s", self.NAME, p, e)
            return None
        self._keep(k, got)
        return got

    def _keep(self, k, got):
        with self._lock:
            self._mem[k] = got
            self._mem.move_to_end(k)
            while len(self._mem) > MEM_CELLS:
                self._mem.popitem(last=False)

    # ---- the background downloads ----
    def prefetch(self, keys):
        """Start the downloads of these cells' records (French ones not here yet) without waiting; [Event] of theirs."""
        evs = []
        if not self.on() or self.fetcher is None:
            return evs
        for key in keys or ():
            key = _key(key)
            if not covers(key.bounds()):
                continue
            k = (key.z, key.x, key.y)
            with self._lock:
                if k in self._mem:
                    continue
            p = self.path(key)
            if p and os.path.exists(p) and self.cached(key) is not None:     # (on disk: read here, ~1 ms)
                continue
            with self._lock:
                ev = self._pending.get(k)
                if ev is None:
                    if time.time() - self._failed.get(k, -1e18) < RETRY_S:
                        continue
                    ev = self._pending[k] = threading.Event()
                    if self._ex is None:
                        self._ex = ThreadPoolExecutor(THREADS, thread_name_prefix=self.NAME)
                    self._ex.submit(self._run, key, ev)
            evs.append(ev)
        return evs

    def _run(self, key, ev):
        k = (key.z, key.x, key.y)
        try:
            if self.cached(key) is None:
                self.load(key)
        except Exception as e:
            log.debug("%s %s: %s: %s", self.NAME, key, type(e).__name__, e)
        finally:
            with self._lock:
                self._pending.pop(k, None)
            ev.set()

    def load(self, key, kind="demand", raise_errors=False):
        """The cell's Records, downloaded now when not here (one process at a time: an xproc lock), or None when the
        download failed (asked again after RETRY_S; raise_errors: its error raised instead, a saved area's step,
        areas.py, says why). Blocks: the background threads and saved-area downloads only."""
        import xproc
        key = _key(key)
        got = self.cached(key)
        if got is not None:
            return got
        if not covers(key.bounds()):
            return self.EMPTY
        k = (key.z, key.x, key.y)
        p = self.path(key)
        mine = False
        if p:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            got, mine = xproc.once(p + ".lock", lambda: self.cached(key), LOCK_WAIT_S, kind)
            if got is not None:
                return got
        try:
            t0 = time.monotonic()
            try:
                arrays = self.parse(self._features(key, kind))
            except Exception as e:      # (offline, IGN down, a bad answer: the predicted buildings meanwhile)
                log.debug("%s fetch %s: %s: %s", self.NAME, key, type(e).__name__, e)
                with self._lock:
                    self._failed[k] = time.time()
                if raise_errors:
                    raise
                return None
            got = self.records(arrays)
            got = got if got.n else self.EMPTY
            if p:
                import staging
                tmp = staging.tmp_for(p)
                with open(tmp, "wb") as fh:
                    np.savez_compressed(fh, **({f: arrays[f] for f in self.FIELDS_NPZ} if got.n else {"empty": np.zeros(0)}))
                staging.replace_cached(tmp, p)
            with self._lock:
                self.stats["cells"] += 1
                self.stats["seconds"] += time.monotonic() - t0
                self._failed.pop(k, None)
            self._keep(k, got)
            return got
        finally:
            if mine:
                xproc.release(p + ".lock")

    def _where(self, key):
        """The request's part that says where (and, for a layer that asks for some features only, which)."""
        lon0, lat0, lon1, lat1 = key.bounds()
        return f"&BBOX={lon0:.6f},{lat0:.6f},{lon1:.6f},{lat1:.6f},CRS:84"

    def _features(self, key, kind):
        import json
        from roadz import wfs_done, wfs_matched, wfs_page
        feats = []
        nm = None
        for page in range(PAGES):
            url = (f"{WFS_URL}?SERVICE=WFS&VERSION=2.0.0&REQUEST=GetFeature&TYPENAMES={self.TYPENAME}"
                   f"&PROPERTYNAME={self.FIELDS}{self._where(key)}&SRSNAME=CRS:84"
                   f"&OUTPUTFORMAT=application/json&COUNT={PAGE}&STARTINDEX={page * PAGE}&SORTBY={self.SORTBY}")
            # (roadz's lane and rule: a retry that answers counts for nothing; a page that is not a whole one
            # (roadz.wfs_page) fails the cell: nothing saved, asked again after RETRY_S; tq457)
            res = self.fetcher.get(url, kind=kind, lane=LANE, headers={"Accept-Encoding": "gzip"}, retry_fault="final")
            body = res.body
            if body[:2] == b"\x1f\x8b":
                body = gzip.decompress(body)
            with self._lock:
                self.stats["requests"] += 1
                self.stats["bytes"] += len(res.body)
            got, n = wfs_page(json.loads(body.decode("utf-8")), page * PAGE, PAGE)
            feats += got
            nm = wfs_matched(nm, n, len(feats))
            if len(got) < PAGE:
                wfs_done(nm, len(feats))
                return feats
        raise IOError(f"{self.NAME} {key}: more than {PAGES * PAGE} features")

    def retry_in(self, key):
        """Seconds until a cell whose download failed is asked for again; 0.0: it did not fail, or is being asked."""
        key = _key(key)
        k = (key.z, key.x, key.y)
        with self._lock:
            at = self._failed.get(k)
            if at is None or k in self._pending:
                return 0.0
            return min(max(RETRY_S - (time.time() - at), 0.0), RETRY_S)

    # ---- a tile's wait ----
    def wait(self, keys):
        """Wait for these cells' records together (their downloads started now if not yet), at most WAIT_S (SLOW_WAIT_S
        for SLOW_FOR_S after one did not come). True when all French ones are here."""
        if not self.on():
            return True
        evs = self.prefetch(keys)
        if not evs:
            return all(self.cached(k) is not None for k in keys if covers(_key(k).bounds()))
        t0 = time.monotonic()
        budget = SLOW_WAIT_S if t0 < self._slow_until else WAIT_S
        t_end = t0 + budget
        try:
            for ev in evs:
                if not ev.wait(max(0.0, t_end - time.monotonic())):
                    with self._lock:
                        self.stats["missed"] += 1
                    self._slow_until = time.monotonic() + SLOW_FOR_S
                    return False
            return all(self.cached(k) is not None for k in keys if covers(_key(k).bounds()))
        finally:
            with self._lock:
                self.stats["waits"] += 1
                self.stats["wait_s"] += time.monotonic() - t0


def credited_near(cache_dir, lat, lon, near_m, source=Source):
    """Did records of source (BD TOPO's buildings; hedgerows, cropland) come to this computer for the cells within
    near_m of lat, lon (credits: the Etalab licence asks for the source)? On-disk records only, never a download."""
    if not source.on() or not cache_dir:
        return False
    d = os.path.join(cache_dir, *source.FOLDER)
    dlat = near_m / 110540.0
    dlon = near_m / (111320.0 * max(0.1, dmath.cos(math.radians(lat))))
    try:
        keys = mapcells.cells_for_bbox(lat - dlat, lon - dlon, lat + dlat, lon + dlon, max_cells=64)
    except ValueError:
        return False
    for k in keys:
        try:
            if os.path.getsize(os.path.join(d, str(k.z), str(k.x), f"{k.y}.npz")) > 400:   # (an empty set: ~250 B)
                return True
        except OSError:
            pass
    return False
