"""Spain's buildings, checked where the player is and at the points to look at in the game (docs/SPAIN.md, "Checking it
in the game"): the switches, the data files, the zone, city and neighbourhood, and a block of flats and a house built
there the way a tile builds them, with their triangles, materials, time and any model that failed. The in-game check
(beamngEarth_esselftest, the es_status message) and tools/check_spain.py (before starting the game) read it. Nothing
here runs unless asked."""
from collections import Counter
import time

import numpy as np

import spainhouses as es

# The places to look at in the game: (lat, lon, what to look at, the profile's city, the types expected to lead there)
POINTS = {
    "eixample": (41.3935, 2.1650, "ensanche, chamfered corners, glazed bays", "barcelona", {"ensanche"}),
    "raval": (41.3800, 2.1690, "old town, narrow streets, shutters", "barcelona", {"casco"}),
    "hospitalet": (41.3620, 2.1070, "the metropolitan profile, no neighbourhood", "barcelona", None),
    "salamanca": (40.4262, -3.6800, "continuous balconies, tiles, attics", "madrid", None),
    "lavapies": (40.4090, -3.7015, "the busiest tile", "madrid", {"casco", "ensanche", "popular"}),
    "aluche": (40.3910, -3.7560, "1960s slabs, green awnings", "madrid", {"bloque"}),
    "sanchinarro": (40.4920, -3.6600, "new district (PAU)", "madrid", {"pau"}),
    "valencia_gran_via": (39.4640, -.3680, "bay windows, colour", "valencia", None),
    "cabanyal": (39.4690, -.3270, "tiles (azulejo), low houses", "valencia", None),
    "zaragoza": (41.6520, -.8800, "old town without a city profile (old_towns), Aragon's brick", None, {"casco"}),
    "sevilla": (37.3900, -5.9930, "old town: whitewash, albero, iron balconies", None, {"casco"}),
    "a_coruna": (43.3693, -8.3990, "La Marina: glazed galleries", None, {"casco"}),
    "bilbao": (43.2630, -2.9350, "Abando, the ensanche: bay windows, ashlar ground floors", None, None),
    "las_palmas": (28.1000, -15.4140, "Vegueta: colour, wooden balconies", None, {"casco"}),
    "melilla": (35.2930, -2.9410, "the modernist ensanche", None, None),
    "benidorm": (38.5370, -.1240, "tourist coast (resorts): towers, terraces, glass rails", None,
                 {"bloque", "pau", "torre"}),
    "albacete": (38.9943, -1.8585, "control: no city profile, no old town", None, None),
}
SAMPLE = 24                     # flats planned at a point: the neighbourhood's mix of periods
NEAR_TRIS_MAX = 2600            # a building's near mesh at most (test_spain_towns' budget, the tower's)


def _lot(w, d, x=0., y=0.):
    return np.array([[x, y], [x + w, y], [x + w, y + d], [x, y + d]], float)


def place(lat, lon):
    """{zone, province, city, barrio, barrio_name}: what decides the look at a point (None outside Spain)."""
    import spaintown
    city, code = spaintown.place(lat, lon)
    names = spaintown.barrios()["barrios"]
    return {"zone": es.zone(lat, lon), "province": es.province(lat, lon), "city": city, "barrio": code,
            "barrio_name": (names.get(code) or [None])[0] if code is not None else None}


def data():
    """Each of Spain's data files: loaded (True) or why not."""
    import spaintown
    import traditional
    out = {}
    for name, load in (("es_styles.json", es.table), ("es_provinces.bin", es._provinces),
                       ("es_typology.json", spaintown.typology), ("es_barrios.bin", spaintown.barrios),
                       ("es_towns.bin", spaintown._towns)):
        try:
            load()
            out[name] = True
        except Exception as ex:          # (a damaged or missing file: the check says which)
            out[name] = f"{type(ex).__name__}: {ex}"[:160]
    out["traditional_es.npz"] = True if traditional.PATH.exists() else "not built (tools/build_traditional_es.py)"
    return out


def sample(lat, lon, n=SAMPLE):
    """A street of n flats and a house planned at lat, lon and built as a tile builds them (near and far meshes, the
    solid one): {types, house, buildings, parts, near_tris, far_tris, solid_tris, max_near_tris, ms, materials,
    failed, plain}. Run with es.ON."""
    import buildings as b
    import spainhouse_mesh
    failed0 = sum(spainhouse_mesh.FAILED.values())      # (from the plans on: a look that raised there counts too)
    items = []
    for k in range(n):
        attrs = {"class": "apartments", "num_floors": 4 + k % 6, "seed_id": f"check{k}", "_fr_neighbours": 2,
                 "_es_party": {1: True, 3: True}}
        spec = b.plan(_lot(14., 18.), attrs, neighbours=2, lat=lat, lon=lon)
        spec.ring = spec.ring + [15. * k, 0.]
        spec.street, spec.door = (0,), (0, 7.)
        items.append((spec, 0., 0.))
    house = b.plan(_lot(9., 11.), {"class": "house", "num_floors": 2, "seed_id": "check-house"}, neighbours=0,
                   lat=lat, lon=lon)
    house.ring = house.ring + [0., 40.]
    items.append((house, 0., 0.))
    t0 = time.perf_counter()
    parts = b.build_parts(items, with_lod=True)
    solid = b.collision_mesh(items)
    ms = (time.perf_counter() - t0) * 1e3
    one = [b.build([it]) for it in items]
    used = set()
    for p in parts:
        used.update(p[4][int(i)] for i in np.unique(p[3]))
    types = Counter((s.fr_house or {}).get("town") or "-" for s, _, _ in items[:-1])
    return {"types": dict(types), "house": (house.fr_house or {}).get("region"),
            "buildings": len(items), "parts": len(parts),
            "near_tris": int(sum(len(p[2]) for p in parts)), "far_tris": int(sum(len(p[6][2]) for p in parts if p[6])),
            "solid_tris": int(len(solid[2])) if solid else 0,
            "max_near_tris": int(max(len(o[2]) for o in one if o is not None)), "ms": round(ms, 1),
            "materials": sorted(m for m in used if m.startswith("bne_es_house_")),
            "failed": sum(spainhouse_mesh.FAILED.values()) - failed0,
            "plain": sum(bool((s.fr_house or {}).get("broken")) for s, _, _ in items)}


def problems(name, got):
    """What is wrong with a point's status(), as sentences ([]: nothing)."""
    lat, lon, _, city, lead = POINTS[name]
    out = []
    if got["place"]["city"] != city:
        out.append(f"city {got['place']['city']!r}, expected {city!r}")
    if got["place"]["zone"] is None:
        out.append("no zone: outside Spain?")
    s = got.get("sample")
    if s is None:
        return out + ["not built (BNE_ES_HOUSES off)"]
    if s["failed"] or s["plain"]:
        out.append(f"{s['failed']} models failed, {s['plain']} drawn plain (the server's log names them)")
    if "-" in s["types"] and city is not None:
        out.append(f"{s['types']['-']} flats kept the stock generator")
    if lead and max(s["types"], key=s["types"].get) not in lead:
        out.append(f"types {s['types']}, expected mostly {sorted(lead)}")
    import roads
    if s["parts"] > roads.BLD_PARTS_MAX:
        out.append(f"{s['parts']} meshes, more than the tile's {roads.BLD_PARTS_MAX}")
    if s["max_near_tris"] > NEAR_TRIS_MAX:
        out.append(f"a building of {s['max_near_tris']} triangles (at most {NEAR_TRIS_MAX})")
    if not s["materials"]:
        out.append("no bne_es_house_* material used")
    return out


def status(lat, lon, build=True, point=None):
    """Everything above at a point, as JSON-able values: the es_status message's answer. point: one of POINTS, whose
    expectations are checked too ("problems")."""
    import catastro
    import spainhouse_mesh
    out = {"on": bool(es.ON), "catastro": bool(catastro.ON), "version": es.VERSION, "signature": es.signature(),
           "data": data(), "place": place(lat, lon), "failed_total": dict(spainhouse_mesh.FAILED)}
    if build and es.ON and out["place"]["zone"] is not None:
        try:
            out["sample"] = sample(lat, lon)
        except Exception as ex:             # (the check reports it; the tiles are guarded on their own)
            out["sample_error"] = f"{type(ex).__name__}: {ex}"[:300]
    if point in POINTS:
        out["problems"] = problems(point, out) + ([out["sample_error"]] if "sample_error" in out else [])
    return out
