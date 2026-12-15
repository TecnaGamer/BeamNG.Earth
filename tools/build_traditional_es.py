"""The places of Spain's traditional buildings (server/traditional.py): server/data/traditional_es.npz + .json.

    python3 tools/build_traditional_es.py --btn DIR_OR_GPKG ... [--overpass | --osm FILE.json]

--btn       the IGN's Base Topografica Nacional as GeoPackage (CC BY 4.0; centrodedescargas.cnig.es, "BTN": by theme or
            by province; the theme "Poblaciones y construcciones" is enough). Its classes used here (BTN specification,
            theme 05): 0513S type 05 silo, 07 palomar, 09 horreo; 0519S type 01 molino de viento; 0534S type 02
            edificio fortificado (small ones: towers); 0507S type 06 plaza de toros.
--overpass  asks overpass-api.de once for OpenStreetMap's (ODbL): windmills, granaries, dovecotes, the named silos of
            the national network, watchtowers, lighthouses, bullrings. The answer is kept beside the output (--keep).
--osm       the same query's answer from a file (overpass-turbo.eu: Export, raw data), no request.

The two are joined: one place for what both have within 20 m, the BTN's outline kept. Ruins are left out. Sorted by
latitude: the same inputs give the same file.
"""
import argparse
import datetime
import json
import math
from pathlib import Path
import re
import sqlite3
import struct
import sys
import unicodedata
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import numpy as np  # noqa: E402

import buildings  # noqa: E402
import traditional  # noqa: E402
import utm  # noqa: E402

BTN = {("0513", "05"): "silo", ("0513", "07"): "palomar", ("0513", "09"): "horreo", ("0519", "01"): "molino",
       ("0534", "02"): "torre", ("0507", "06"): "plaza_toros"}
BTN_NAMES = {"silo": "silo", "palomar": "palomar", "horreo": "horreo", "molino de viento": "molino",
             "edificio fortificado": "torre", "plaza de toros": "plaza_toros"}
# an outline outside these (m2) is another thing of the same class (a farm's steel silo, a castle's keep)
AREA = {"molino": (12, 160), "horreo": (3, 70), "horreo_gallego": (3, 110), "palomar": (8, 420), "silo": (110, 1600),
        "torre": (9, 200), "faro": (4, 500), "plaza_toros": (500, 12000)}
SAME_M = 20.
QUERY = """[out:json][timeout:600];
area["ISO3166-1"="ES"]["admin_level"="2"]->.es;
(
  nwr(area.es)["man_made"="windmill"]; nwr(area.es)["building"="windmill"];
  nwr(area.es)["building"~"^(granary|horreo|hórreo)$"]; nwr(area.es)["historic"="granary"];
  nwr(area.es)["barn:type"~"horreo"]; nwr(area.es)["granary"~"h[oó]rreo"];
  nwr(area.es)["building"="dovecote"]; nwr(area.es)["man_made"="dovecote"];
  nwr(area.es)["man_made"="silo"]["name"~"SENPA|Nacional|FEGA|Trigo|Silo de ",i];
  nwr(area.es)["man_made"="lighthouse"];
  nwr(area.es)["sport"="bullfighting"]["leisure"~"^(stadium|pitch|sports_centre)$"]; nwr(area.es)["building"="bullring"];
  nwr(area.es)["tower:type"~"^(watchtower|defensive)$"]["historic"];
);
out tags geom;
"""


def plain(text):
    return "".join(c for c in unicodedata.normalize("NFD", str(text or "").lower()) if not unicodedata.combining(c)).strip()


def rings_of_wkb(b, o=0):
    """(outer rings [(n, 2) array], end offset) of a WKB geometry (polygons, their collections, points; Z / M ignored)."""
    end = "<" if b[o] else ">"
    code = struct.unpack_from(end + "I", b, o + 1)[0]
    o += 5
    if code & 0x20000000:
        o += 4
    dims = 2 + bool(code & 0x80000000) + bool(code & 0x40000000)
    code &= 0xffff
    dims = {0: dims, 1: 3, 2: 3, 3: 4}[code // 1000]
    kind = code % 1000
    if kind == 1:
        p = np.frombuffer(b, end + "f8", dims, o)[:2]
        return [p.reshape(1, 2).astype(float)], o + 8 * dims
    n = struct.unpack_from(end + "I", b, o)[0]
    o += 4
    out = []
    if kind == 3:
        for i in range(n):
            k = struct.unpack_from(end + "I", b, o)[0]
            if i == 0:
                out.append(np.frombuffer(b, end + "f8", k * dims, o + 4).reshape(k, dims)[:, :2].astype(float))
            o += 4 + 8 * k * dims
        return out, o
    if kind in (4, 6, 7):
        for _ in range(n):
            got, o = rings_of_wkb(b, o)
            out += got
        return out, o
    return [], len(b)


def gpkg_rings(blob):
    """(srs id, outer rings) of a GeoPackage geometry."""
    if blob is None or blob[:2] != b"GP" or blob[3] & 0x10:
        return None, []
    srs = struct.unpack_from("<i" if blob[3] & 1 else ">i", blob, 4)[0]
    env = (0, 32, 48, 48, 64)[(blob[3] >> 1) & 7]
    return srs, rings_of_wkb(blob, 8 + env)[0]


def lonlat(ring, srs):
    zone = utm.zone_of(srs) if srs else None
    if zone:
        return np.stack(utm.to_lonlat(ring[:, 0], ring[:, 1], zone), 1)
    if srs in (4326, 4258, 4081, 0):
        return ring
    raise SystemExit(f"EPSG:{srs}: not a system this reads (ETRS89 / REGCAN95, geographic or UTM)")


def site(kind, ll, source):
    """(kind, lat, lon, length, width, bearing, source) of an outline (or a point) in degrees, or None."""
    lon, lat = float(ll[:, 0].min() + ll[:, 0].max()) / 2, float(ll[:, 1].min() + ll[:, 1].max()) / 2
    if len(ll) < 4:
        return kind, lat, lon, 0., 0., 0., source
    xy = np.c_[(ll[:, 0] - lon) * 111320. * math.cos(math.radians(lat)), (ll[:, 1] - lat) * 110950.]
    ring = buildings.clean_ring(xy)
    if ring is None:
        return None
    area = buildings._area2(ring) / 2
    c, u, hl, hw = buildings.oriented_box(xy[:-1])      # (clean_ring cuts a small circle's corners)
    if kind == "silo" and len(ring) >= 8 and buildings.circularity(ring) >= buildings.TANK_ROUND:
        return None                     # (a farm's round steel one)
    if not AREA[kind][0] <= area <= AREA[kind][1]:
        return None
    if kind == "horreo" and hl >= traditional.LONG * hw and hw <= 2.2:
        kind = "horreo_gallego"
    return (kind, lat + float(c[1]) / 110950., lon + float(c[0]) / (111320. * math.cos(math.radians(lat))),
            2 * float(hl), 2 * float(hw), (90. - math.degrees(math.atan2(u[1], u[0]))) % 180., source)


def from_btn(paths):
    files = [f for p in map(Path, paths) for f in (sorted(p.rglob("*.gpkg")) if p.is_dir() else [p])]
    if not files:
        raise SystemExit("--btn: no .gpkg there")
    out = []
    for f in files:
        db = sqlite3.connect(f"file:{urllib.parse.quote(str(f.resolve()))}?mode=ro", uri=True)
        for table, geom in db.execute("select table_name, column_name from gpkg_geometry_columns").fetchall():
            cls = re.search(r"(05\d\d)_?[PSL]?", table, re.I)
            if not cls or not any(c == cls[1] for c, _ in BTN):
                continue
            q = '"' + table.replace('"', '""') + '"'
            cols = [r[1] for r in db.execute(f"pragma table_info({q})")]
            kinds = [c for c in cols if c.lower().startswith("tipo")]
            if not kinds:
                continue
            g, t = ('"' + c.replace('"', '""') + '"' for c in (geom, kinds[0]))
            for blob, typ in db.execute(f"select {g}, {t} from {q}"):
                code = str(typ or "").strip()
                kind = BTN.get((cls[1], code[:2].zfill(2))) if code[:1].isdigit() else BTN_NAMES.get(plain(code))
                if kind is None:
                    continue
                srs, rings = gpkg_rings(blob)
                for ring in rings:
                    got = site(kind, lonlat(ring, srs), 0)
                    if got:
                        out.append(got)
        db.close()
    return out


def kind_of_osm(t):
    if t.get("ruins") in ("yes", "ruins") or t.get("building") == "ruins" or t.get("historic") == "ruins" or "ruins:man_made" in t:
        return None
    if "windmill" in (t.get("man_made"), t.get("building")):
        return "molino"
    if t.get("man_made") == "lighthouse":
        return "faro"
    if "dovecote" in (t.get("man_made"), t.get("building")):
        return "palomar"
    if t.get("man_made") == "silo":
        return "silo"
    if t.get("building") == "bullring" or "bullfighting" in t.get("sport", ""):
        return "plaza_toros"
    if plain(t.get("building")) in ("granary", "horreo") or t.get("historic") == "granary" \
            or "horreo" in plain(t.get("barn:type", "") + t.get("granary", "")):
        return "horreo"
    if t.get("tower:type") in ("watchtower", "defensive"):
        return "torre"
    return None


def from_osm(data):
    out = []
    for el in data["elements"]:
        kind = kind_of_osm(el.get("tags") or {})
        if kind is None:
            continue
        if el["type"] == "node":
            ll = np.array([[el["lon"], el["lat"]]])
        else:
            geo = el.get("geometry") or next((m["geometry"] for m in el.get("members", ())
                                              if m.get("role") == "outer" and m.get("geometry")), None)
            if not geo or geo[0] != geo[-1]:
                continue
            ll = np.array([[p["lon"], p["lat"]] for p in geo if p])
        got = site(kind, ll, 1)
        if got:
            out.append(got)
    return out


def join(sites):
    """The sites without their doubles: the BTN's first, then an outline before a point."""
    family = {"horreo_gallego": "horreo"}
    keep, grid = [], {}
    for s in sorted(sites, key=lambda s: (s[6], s[3] == 0., s[1], s[2], s[0])):
        kind, lat, lon = family.get(s[0], s[0]), s[1], s[2]
        gx, gy = int(lon * 2000), int(lat * 2000)
        reach = max(SAME_M if kind not in ("horreo", "molino") else 6., max(s[3], s[4]) / 2)
        if any(math.hypot((lon - o[2]) * 111320. * math.cos(math.radians(lat)), (lat - o[1]) * 110950.)
               < max(reach, max(o[3], o[4]) / 2) for i in (-1, 0, 1) for j in (-1, 0, 1)
               for o in grid.get((kind, gx + i, gy + j), ())):
            continue
        keep.append(s)
        grid.setdefault((kind, gx, gy), []).append(s)
    return sorted(keep, key=lambda s: (s[1], s[2], s[0]))


def write(sites, out, sources):
    out = Path(out)
    codes = {k: i for i, k in enumerate(traditional.CODES)}
    col = lambda i, dt: np.array([s[i] for s in sites], dt)      # noqa: E731
    np.savez_compressed(out, kind=np.array([codes[s[0]] for s in sites], np.uint8), lat=col(1, np.float64),
                        lon=col(2, np.float64), length=col(3, np.float32), width=col(4, np.float32),
                        yaw=col(5, np.float32), source=col(6, np.uint8))
    count = {k: sum(s[0] == k for s in sites) for k in traditional.CODES}
    out.with_suffix(".json").write_text(json.dumps({
        "built": datetime.date.today().isoformat(), "count": count, "sources": sources,
        "licence": "derived database of IGN BTN (CC BY 4.0, (c) Instituto Geografico Nacional) and OpenStreetMap "
                   "(ODbL 1.0, (c) OpenStreetMap contributors)"}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(out, len(sites), "places", {k: v for k, v in count.items() if v}, f"{out.stat().st_size / 1e3:.0f} kB")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--btn", nargs="+", default=[])
    ap.add_argument("--osm", type=Path)
    ap.add_argument("--overpass", action="store_true")
    ap.add_argument("--keep", type=Path, default=Path("traditional_osm.json"))
    ap.add_argument("--out", type=Path, default=traditional.PATH)
    a = ap.parse_args(argv)
    sites, sources = [], []
    if a.btn:
        sites += from_btn(a.btn)
        sources.append("IGN BTN: " + ", ".join(Path(p).name for p in a.btn))
    if a.overpass:
        req = urllib.request.Request("https://overpass-api.de/api/interpreter", urllib.parse.urlencode({"data": QUERY}).encode(),
                                     {"User-Agent": "BeamNG.Earth build_traditional_es.py"})
        with urllib.request.urlopen(req, timeout=660) as r:
            a.keep.write_bytes(r.read())
        a.osm = a.keep
    if a.osm:
        data = json.loads(a.osm.read_text(encoding="utf-8"))
        sites += from_osm(data)
        sources.append("OpenStreetMap " + str((data.get("osm3s") or {}).get("timestamp_osm_base", "")))
    if not sites:
        ap.error("nothing to write: give --btn, --overpass or --osm")
    write(join(sites), a.out, sources)


if __name__ == "__main__":
    main()
