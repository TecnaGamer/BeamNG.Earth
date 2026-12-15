"""The towns' data of Spain's regional look (server/spaintown.py): which municipality and neighbourhood a building is in,
and when the neighbourhood was built.

    npm pack es-atlas@0.6.0 && tar xzf es-atlas-0.6.0.tgz
    git clone https://github.com/paezha/idealista18
    pip install rdata
    python3 tools/build_spain_towns.py package/es/municipalities.json idealista18/data

- server/data/es_towns.bin: the municipalities the profiles of server/data/es_typology.json name (es-atlas, MIT, from the
  IGN's limits, CC BY 4.0).
- server/data/es_barrios.bin + .json: Barcelona's, Madrid's and Valencia's neighbourhoods, their shares of buildings by
  construction period, and each city's storeys by period. From idealista18 (ODbL 1.0: Rey-Blanco, Arbues, Lopez, Paez,
  2018's listings with the cadastre's year and storeys of their buildings): counts only, no listing is shipped. The
  .json and the .bin are under the same ODbL. Listings are not a census: a building with no flat for sale in 2018
  is missing. Deterministic.
"""
import hashlib
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_regional_data as brd  # noqa: E402
from build_spain_regions import polygons  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "server/data"
ERAS = (1900, 1940, 1960, 1980, 2000)           # the periods' first years (but the first period's)
FLOORS = (4, 5, 6, 7, 8, 10, 13)                # the storey classes' first storeys (but the first class's)
CITIES = {"barcelona": "Barcelona", "madrid": "Madrid", "valencia": "Valencia"}
SMOOTH = 12.                                    # buildings of the city's own mix added to each neighbourhood's


def rings(geometry):
    """[ring (n, 2)] of an sf polygon as rdata reads it (lists of matrices)."""
    if not isinstance(geometry, list):
        a = np.asarray(geometry, np.float64)
        return [a[:, :2]]
    return [r for g in geometry for r in rings(g)]


def inside(ring, x, y):
    out = np.zeros(len(x), bool)
    for (x0, y0), (x1, y1) in zip(ring[:-1], ring[1:]):
        if y0 != y1:
            out ^= ((y0 > y) != (y1 > y)) & (x < (x1 - x0) * (y - y0) / (y1 - y0) + x0)
    return out


def load(path):
    import rdata
    return next(iter(rdata.conversion.convert(rdata.parser.parse_file(path), default_encoding="utf8").values()))


def buildings(sale):
    """(lon, lat, year, storeys, dwellings) of the listings with a plausible year and storeys."""
    cols = ("LONGITUDE", "LATITUDE", "CADCONSTRUCTIONYEAR", "CADMAXBUILDINGFLOOR", "CADDWELLINGCOUNT")
    a = np.stack([sale[c].to_numpy(np.float64) for c in cols], 1)
    return a[(a[:, 2] >= 1600) & (a[:, 2] <= 2018) & (a[:, 3] >= 1) & (a[:, 3] <= 40)]


def permille(v):
    """Integers adding up to 1000 (largest remainders, first ones first)."""
    v = np.asarray(v, np.float64) / np.sum(v) * 1000
    out = np.floor(v).astype(int)
    for i in np.argsort(-(v - out), kind="stable")[:1000 - int(out.sum())]:
        out[i] += 1
    return out.tolist()


def main(towns, ideal, out=OUT):
    raw = Path(towns).read_bytes()
    want = {c for p in json.loads((Path(out) / "es_typology.json").read_text(encoding="utf-8"))["cities"].values()
            for c in p["codes"]}
    parts = [(code, [r for r in rs if len(r) >= 4]) for code, _, rs in polygons(json.loads(raw), "municipalities")
             if code in want]
    if want - {c for c, _ in parts}:
        raise SystemExit(f"no such municipality: {sorted(want - {c for c, _ in parts})}")
    data = brd.band_file(parts, sorted(want))
    (Path(out) / "es_towns.bin").write_bytes(data)

    parts, barrios, cities, sources = [], {}, {}, {}
    for city, name in CITIES.items():
        files = [Path(ideal) / f"{name}_{k}.rda" for k in ("Polygons", "Sale")]
        sources.update({f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files})
        zones, b = load(files[0]), buildings(load(files[1]))
        found = []
        for zid, label, geometry in sorted(zip(zones["LOCATIONID"], zones["LOCATIONNAME"], zones["geometry"])):
            rs = rings(geometry)
            at = np.zeros(len(b), bool)
            for r in rs:
                at ^= inside(r, b[:, 0], b[:, 1])
            found.append((str(label), rs, np.unique(b[at][:, 2:], axis=0)))     # (a building per year, storeys, flats)
        every = np.concatenate([f[2] for f in found])
        era = np.searchsorted(ERAS, every[:, 0], side="right")
        storeys = np.searchsorted(FLOORS, every[:, 1], side="right")
        mix = np.bincount(era, minlength=len(ERAS) + 1) / len(every)
        table = np.zeros((len(ERAS) + 1, len(FLOORS) + 1))
        np.add.at(table, (era, storeys), 1)
        table += 8. * np.bincount(storeys, minlength=len(FLOORS) + 1) / len(every)
        cities[city] = {"buildings": len(every), "era": permille(mix), "floors": [permille(r) for r in table]}
        for k, (label, rs, rows) in enumerate(found, 1):
            code = f"{city[0]}{k:03d}"
            n = np.bincount(np.searchsorted(ERAS, rows[:, 0], side="right"), minlength=len(ERAS) + 1)
            barrios[code] = [label, city, len(rows), permille(n + SMOOTH * mix)]
            parts += [(code, [r.tolist()]) for r in rs]
    data2 = brd.band_file(parts, sorted(barrios))
    (Path(out) / "es_barrios.bin").write_bytes(data2)
    head = {"source": "idealista18 0.1.2 (Rey-Blanco, Arbues, Lopez, Paez), neighbourhood counts of its buildings",
            "licence": "ODbL 1.0", "sha256": sources, "eras": ERAS, "floor_classes": FLOORS,
            "columns": ["name", "city", "buildings", "permille by period"]}
    text = json.dumps(head, ensure_ascii=False, indent=1)[:-2]
    text += ',\n "cities": {\n' + ",\n".join(f"  {json.dumps(k)}: {json.dumps(v)}" for k, v in cities.items()) + "\n },"
    text += '\n "barrios": {\n' + ",\n".join(f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}"
                                             for k, v in sorted(barrios.items())) + "\n }\n}\n"
    json.loads(text)
    (Path(out) / "es_barrios.json").write_text(text, encoding="utf-8")
    print(len(want), "municipalities", len(data) // 1000, "kB;", len(barrios), "neighbourhoods", len(data2) // 1000, "kB")


if __name__ == "__main__":
    main(*sys.argv[1:3])
