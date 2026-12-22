"""Spain's cadastre (Direccion General del Catastro, INSPIRE buildings) joined to the map's footprints: storeys, use,
dwellings and year of construction. Opt-in: BNE_CATASTRO=on.

Built on bdtopo.py's source (France): one small record set per z14 map cell, downloaded in the background beside the
cell's Overture download, kept on disk, joined when it is there; a tile waits a bounded time for it.

- What comes down: BU.BUILDINGPART (each volume's outline and its storeys) and BU.BUILDING (use, year, dwellings) of the
  WFS ovc.catastro.meh.es/INSPIRE/wfsBU.aspx, as GML in UTM. The service takes 4 km2 and 5,000 features a request: a
  cell is asked in four squares, a fuller one again in four.
- The join (earthfast.bdtopo_match): the largest part standing inside a map footprint gives its storeys, its parcel's
  building the rest. What the map says itself wins. The year goes to the towers' era and to the Spanish look
  (spainhouses.py: a house of 1990 is seldom adobe).
- Where: all of Spain but Alava, Bizkaia, Gipuzkoa and Navarre, whose cadastres are their own (docs/research:
  2026-12-15-spain-data-sources.md).

The licence (catastro.hacienda.gob.es/webinspire/documentos/Licencia.pdf) lets anyone use the service and publish what
is made with it, and forbids passing the original data on: the records stay on the player's PC and are never packed,
mirrored or sent anywhere.
"""
import gzip
import io
import math
import os
import re
import zipfile

import numpy as np

import bdtopo
import dnp
import fast
import utm

ON = os.environ.get("BNE_CATASTRO", "off").lower() in {"on", "true", "1"}
VERSION = 1
URL = "https://ovc.catastro.meh.es/INSPIRE/wfsBU.aspx"
MAX_FEATURES = 5000
MAX_BYTES = 64 << 20            # an answer unpacked
SPLITS = 3                      # times a square may be asked again in four
FORAL = ("01", "20", "31", "48")
USES = ("", "1_residential", "2_agriculture", "3_industrial", "4_1_office", "4_2_retail", "4_3_publicServices")
CLASSES = {"2_agriculture": "farm_auxiliary", "3_industrial": "industrial", "4_1_office": "office", "4_2_retail": "retail",
           "4_3_publicServices": "public"}
HOUSE_MAX_M2 = 300.
FIELDS_NPZ = ("lon", "lat", "area", "floors", "year", "use", "dwell")

_TAG = r"(?:[\w-]+:)?"
_PART = re.compile(rf"<{_TAG}BuildingPart[\s>](.*?)</{_TAG}BuildingPart>".encode(), re.S)
_BUILDING = re.compile(rf"<{_TAG}Building[\s>](.*?)</{_TAG}Building>".encode(), re.S)
_ID = re.compile(rf"<{_TAG}localId>([^<]+)<".encode())
_SRS = re.compile(rb'srsName="[^"]*?(\d{4,5})"')
_POS = re.compile(rf"<{_TAG}posList[^>]*>([^<]+)<".encode())
_FLOORS = re.compile(rf"<{_TAG}numberOfFloorsAboveGround>(\d+)<".encode())
_USE = re.compile(rf"<{_TAG}currentUse>([^<]+)<".encode())
_DWELL = re.compile(rf"<{_TAG}numberOfDwellings>(\d+)<".encode())
_END = re.compile(rf"<{_TAG}end>(\d{{4}})".encode())


def covers(bounds):
    """Does a cell (lon0, lat0, lon1, lat1) touch the common cadastre's Spain? Pure, no network."""
    import spainhouses
    lon0, lat0, lon1, lat1 = (float(v) for v in bounds)
    codes = {spainhouses.province(la, lo) for la, lo in ((lat0, lon0), (lat0, lon1), (lat1, lon0), (lat1, lon1),
                                                         ((lat0 + lat1) / 2, (lon0 + lon1) / 2))}
    return bool(codes - {None, *FORAL})


def _unpack(body):
    """The answer's GML: the service sends it gzipped (or zipped) whatever it was asked."""
    if body[:2] == b"\x1f\x8b":
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as f:
            body = f.read(MAX_BYTES + 1)
    elif body[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(io.BytesIO(body)) as z, z.open(z.infolist()[0]) as f:
            body = f.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise IOError("catastro: an answer too large")
    if b"ExceptionReport" in body[:4000] or b"<html" in body[:400].lower():
        text = re.sub(rb"<[^>]+>|\s+", b" ", body[:2000]).decode("latin-1").strip()
        # (an empty square is answered with an exception too: no objects found)
        if re.search(r"(?i)no se han encontrado|no .{0,20}found|sin resultados|0 (objects|features)", text):
            return b""
        raise IOError(f"catastro: {text[:200]}")
    return body


def to_lonlat(xy, srs):
    """(n, 2) lon, lat of coordinates in EPSG:srs (UTM or 3857: what is asked for)."""
    zone = utm.zone_of(srs)
    if zone:
        return np.stack(utm.to_lonlat(xy[:, 0], xy[:, 1], zone), 1)
    if srs in (3857, 3785):
        e = dnp.exp(xy[:, 1] / utm.A)
        return np.stack([np.degrees(xy[:, 0] / utm.A), np.degrees(dnp.arctan2(e - 1 / e, np.full(len(e), 2.)))], 1)
    raise IOError(f"catastro: EPSG:{srs} not asked for")


def parse(got):
    """The records (dict of arrays) of (BU.BUILDINGPART answers, BU.BUILDING answers), one per part with a storey over
    the ground. Pure (but for the native points)."""
    fast.require(bdtopo.NATIVE, "bdtopo_points")
    parts, buildings = got
    of = {}                                 # cadastral reference -> (year, use, dwellings)
    for body in buildings:
        for m in _BUILDING.finditer(body):
            b = m[1]
            ref = _ID.search(b)
            if not ref:
                continue
            end, use, dwell = _END.search(b), _USE.search(b), _DWELL.search(b)
            use = use[1].decode("ascii", "replace") if use else ""
            year = int(end[1]) if end else 0
            of[ref[1].strip()] = (year if 1000 <= year <= 2100 else 0, USES.index(use) if use in USES else 0,
                                  min(int(dwell[1]), 32000) if dwell else -1)
    coords, off, floors, rows, seen = [], [0], [], [], set()
    for body in parts:
        for m in _PART.finditer(body):
            b = m[1]
            ref, fl, srs, pos = _ID.search(b), _FLOORS.search(b), _SRS.search(b), _POS.search(b)
            if not (ref and fl and srs and pos) or int(fl[1]) < 1 or ref[1] in seen:
                continue                    # (no storey over the ground: a basement, a court's cover)
            seen.add(ref[1])                # (the squares' shared edges: once)
            try:
                xy = np.array(pos[1].split(), np.float64).reshape(-1, 2)
            except ValueError:
                continue
            if len(xy) < 4 or not np.isfinite(xy).all():
                continue
            coords.append(to_lonlat(xy, int(srs[1])))
            off.append(off[-1] + len(xy))
            floors.append(min(int(fl[1]), 120))
            rows.append(of.get(ref[1].strip().rsplit(b"_part", 1)[0], (0, 0, -1)))
    if coords:
        pts, area = fast._ef.bdtopo_points(np.asarray(off, np.int64), np.ascontiguousarray(np.concatenate(coords)))
    else:
        pts, area = np.zeros((0, 2)), np.zeros(0)
    rows = np.asarray(rows, np.int64).reshape(-1, 3)
    return {"lon": np.asarray(pts[:, 0], np.float64), "lat": np.asarray(pts[:, 1], np.float64),
            "area": np.asarray(area, np.float32), "floors": np.asarray(floors, np.int16),
            "year": rows[:, 0].astype(np.int16), "use": rows[:, 1].astype(np.uint8), "dwell": rows[:, 2].astype(np.int16)}


class Records:
    """A cell's records (FIELDS_NPZ arrays)."""

    def __init__(self, arrays):
        self.lon = np.ascontiguousarray(arrays["lon"], np.float64)
        self.lat = np.ascontiguousarray(arrays["lat"], np.float64)
        self.area = np.ascontiguousarray(arrays["area"], np.float32)
        self.n = len(self.lon)
        self.raw = arrays


EMPTY = Records({k: np.zeros(0) for k in FIELDS_NPZ})


def classes(r):
    """The map class each record gives ("" none)."""
    use, area, dwell, floors = r["use"], r["area"], r["dwell"], r["floors"]
    cls = np.full(len(use), "", dtype=object)
    for name, c in CLASSES.items():
        cls[use == USES.index(name)] = c
    home = use == USES.index("1_residential")
    cls[home & (dwell == 1) & (floors <= 3) & (area < HOUSE_MAX_M2)] = "house"
    cls[home & (dwell > 2) & (floors >= 3)] = "apartments"
    return cls


def join(feats, recs):
    """The attrs of buildings layer feats with what the records add (a new dict), or None when no footprint has one."""
    import mapgeom
    n = len(feats)
    if n == 0 or recs.n == 0:
        return None
    po, ro, co = (np.asarray(a, np.int64) for a in (feats.part_off, feats.ring_off, feats.coord_off))
    has = (po[1:] > po[:-1]) & (np.asarray(feats.kind) == mapgeom.POLYGON)
    first = np.minimum(ro[np.minimum(po[:-1], len(ro) - 1)], len(co) - 2)
    start, end = np.where(has, co[first], 0), np.where(has, co[first + 1], 0)
    idx = np.asarray(fast._ef.bdtopo_match(np.ascontiguousarray(start), np.ascontiguousarray(end),
                                           np.ascontiguousarray(feats.lonlat, np.float64), recs.lon, recs.lat,
                                           recs.area.astype(np.float64)), np.int64)
    rows = np.flatnonzero(idx >= 0)
    if not len(rows):
        return None
    j, r = idx[rows], recs.raw
    a = dict(feats.attrs)
    v = a.get("num_floors")
    floors = np.asarray(v, np.float32).copy() if v is not None else np.full(n, np.nan, np.float32)
    t = ~np.isfinite(floors[rows])
    floors[rows[t]] = r["floors"][j][t]
    a["num_floors"] = floors
    year = np.zeros(n, np.int16)
    year[rows] = r["year"][j]
    a["cadastre_year"] = year
    v = a.get("class")
    col = np.asarray(v).astype(str).astype(object) if v is not None else np.full(n, "", dtype=object)
    rec = classes(r)[j]
    t = np.isin(np.char.lower(col[rows].astype(str)), bdtopo.GENERIC_CLASSES) & (rec != "")
    col[rows[t]] = rec[t]
    a["class"] = mapgeom.text_column(col.tolist())
    return a


class Source(bdtopo.Source):
    NAME = "catastro"
    on = staticmethod(lambda: ON)
    covers = staticmethod(lambda bounds: covers(bounds))
    parse = staticmethod(lambda got: parse(got))
    records = staticmethod(lambda arrays: Records(arrays))
    version = staticmethod(lambda: VERSION)
    fields = FIELDS_NPZ
    empty = EMPTY

    def _features(self, key, kind):
        lon0, lat0, lon1, lat1 = key.bounds()
        if lon0 < -12.:                     # (the Canaries: zone 28 is not among the service's systems)
            srs, r = 3857, utm.A
            x = [r * math.radians(v) for v in (lon0, lon1)]
            y = [float(r * dnp.log(dnp.tan(np.float64(math.pi / 4 + math.radians(v) / 2)))) for v in (lat0, lat1)]
        else:
            zone = min(max(int((lon0 + lon1) / 2 // 6) + 31, 29), 31)
            srs = 25800 + zone
            x, y = utm.from_lonlat([lon0, lon1, lon0, lon1], [lat0, lat0, lat1, lat1], zone)
        box = (float(min(x)), float(min(y)), float(max(x)), float(max(y)))
        return tuple([b for q in _quarters(box) for b in self._square(name, q, srs, kind, SPLITS)]
                     for name in ("BU.BUILDINGPART", "BU.BUILDING"))

    def _square(self, name, box, srs, kind, splits):
        url = (f"{URL}?service=wfs&version=2.0.0&request=getfeature&typenames={name}"
               f"&bbox={','.join(f'{v:.0f}' for v in box)}&SRSNAME=EPSG::{srs}")
        res = self.fetcher.get(url, kind=kind)
        with self._lock:
            self.stats["requests"] += 1
            self.stats["bytes"] += len(res.body)
        body = _unpack(res.body)
        if len(re.findall(rb"<(?:[\w-]+:)?(?:featureMember|member)[\s>]", body)) < MAX_FEATURES:
            return [body]
        if not splits:
            raise IOError(f"catastro {box}: more than {MAX_FEATURES} {name} in a small square")
        return [b for q in _quarters(box) for b in self._square(name, q, srs, kind, splits - 1)]


def _quarters(box):
    x0, y0, x1, y1 = box
    x, y = (x0 + x1) / 2, (y0 + y1) / 2
    return (x0, y0, x, y), (x, y0, x1, y), (x0, y, x, y1), (x, y, x1, y1)



def credited_near(cache_dir, lat, lon, near_m):
    """Is the Catastro join on (BNE_CATASTRO) and lat, lon within near_m of Spain (credits.feature_ids:
    "bld:catastro-es")? Its records stay on this computer: in Spain, what the tiles there were built with."""
    if not ON:
        return False
    import spainhouses
    d = near_m / 110540.0
    dl = near_m / (111320.0 * max(0.05, float(np.cos(np.radians(lat)))))
    la = np.array([lat, lat - d, lat + d, lat, lat], np.float64)
    lo = np.array([lon, lon, lon, lon - dl, lon + dl], np.float64)
    return bool(spainhouses.in_spain(la, lo, any_switch=True).any())
