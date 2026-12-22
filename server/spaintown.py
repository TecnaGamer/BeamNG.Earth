"""Spain's town buildings (opt-in: BNE_ES_HOUSES=on): blocks of flats as the type they are, not one generic block.

- server/data/es_typology.json: the types (casco, ensanche, popular, posguerra, bloque, pau, torre), the rules that tell them
  apart from the year, the storeys, the street front and the neighbours, and what each city changes of them. A new city
  is a new entry there: no code.
- server/data/es_barrios.bin/.json, es_towns.bin (tools/build_spain_towns.py): the neighbourhood and the municipality
  a building is in. Where nothing says when it was built, its period is drawn from its neighbourhood's own:
  P(period | neighbourhood, storeys) ~ P(period | neighbourhood) P(storeys | period, city).
- adapt(): a building plan() drew, as its type's model (spec.fr_house, drawn by spaintown_mesh.py).

Cities without an entry take the national types in their architectural zone's colours (spainhouses.zone). What the map
says of a building (year, storeys, height, materials, colours, roof) always wins. All choices are hashes of its seed.
"""
from functools import lru_cache
import json
import math

import numpy as np

import countrybounds
import dmath
import francehouses
import spainhouses
from spainhouses import DATA, _pick, _year, rgb

HOMES = francehouses.UNTYPED | francehouses.HOUSE_CLASSES | {"apartments", "terrace", "dormitory"}
OLD_USES = {"hotel", "office", "commercial", "retail"}      # in an old building of flats: its type, before OLD_USE_YEAR
OLD_USE_YEAR = 1960
DETACHED = {"detached", "villa", "bungalow", "farm", "cabin", "chalet"}
ROOFS = {"", "flat", "gabled", "hipped", "half-hipped", "pyramidal", "mansard", "skillion"}
AREA_M2 = (45., 2500., 7000.)   # the smallest, the largest untyped, the largest known to be flats
VERTS_MAX = 80
ERA_YEARS = (1885, 1920, 1950, 1970, 1990, 2010)    # a period's year where only the period is drawn
FLOOR_CLASS = (3, 4, 5, 6, 7, 8, 11, 14)            # a storey class's storeys where only the class is drawn
PARTY_OUT_M = .4                # a neighbour this far off a wall shares it
PARTY_TALLER_M = 1.5            # ... and hides it, unless the wall stands higher than the neighbour by more
GRID_MAX = 400                  # grid cells (32 m) a neighbour may span: a longer thin one (a station's shed) is none
STOREY_M = (2.55, 4.8)          # the storeys a mapped height may give: outside, the mapped storeys win, at the nearest


@lru_cache(maxsize=1)
def typology():
    return json.loads(spainhouses.data_bytes("es_typology.json").decode("utf-8"))


@lru_cache(maxsize=1)
def barrios():
    return json.loads(spainhouses.data_bytes("es_barrios.json").decode("utf-8"))


@lru_cache(maxsize=1)
def _indexes():
    return (countrybounds.BandIndex(spainhouses.data_path("es_barrios.bin")),
            countrybounds.BandIndex(spainhouses.data_path("es_towns.bin")))


@lru_cache(maxsize=1)
def _towns():
    return {code: city for city, c in typology()["cities"].items() for code in c["codes"]}


@lru_cache(maxsize=65536)
def _place(lat, lon):
    near, town = _indexes()
    code = near.at(lat, lon)
    if code is not None:
        return barrios()["barrios"][code][1], code
    return _towns().get(town.at(lat, lon)), None


def place(lat, lon):
    """(the profile's city, the neighbourhood's code) at a point: either may be None."""
    return _place(round(float(lat), 4), round(float(lon), 4))


M_PER_DEG = 111195.             # a degree of latitude (the mean Earth's), m


# es_typology.json's districts, the first that holds: (list, its kind: <kind>_era its periods, <kind>_look its look)
DISTRICTS = (("old_towns", "old_town"), ("ensanches", "ensanche"), ("resorts", "resort"))


@lru_cache(maxsize=4)
def _areas(key):
    rows = typology().get(key, ())
    return [r["name"] for r in rows], np.array([r["at"] for r in rows], np.float64).reshape(-1, 3)


@lru_cache(maxsize=65536)
def _district_at(lat, lon):
    for key, kind in DISTRICTS:
        names, at = _areas(key)
        if not names:
            continue
        dy = (at[:, 0] - lat) * M_PER_DEG
        dx = (at[:, 1] - lon) * (M_PER_DEG * dmath.cos(math.radians(lat)))
        d2 = dx * dx + dy * dy
        k = int(np.argmin(d2 - at[:, 2] * at[:, 2]))
        if d2[k] <= at[k, 2] * at[k, 2]:
            return kind, names[k]
    return None


def district_at(lat, lon):
    """(kind, name) of the district (es_typology.json's old_towns, ensanches, resorts) a point is in, or None."""
    return _district_at(round(float(lat), 4), round(float(lon), 4))


def old_town_at(lat, lon):
    """The name of the historic centre (es_typology.json's old_towns) a point is in, or None."""
    d = district_at(lat, lon)
    return d[1] if d and d[0] == "old_town" else None


@lru_cache(maxsize=4096)
def era_weights(city, barrio, floors, area=None):
    """The weight of each construction period for a building of so many storeys (None: not known) there. area: the
    kind of district_at's district it is in (its own periods, <kind>_era: an old town's mostly before 1940)."""
    d = barrios()
    prior = d["barrios"][barrio][3] if barrio else typology()[area + "_era"] if area \
        else d["cities"][city]["era"] if city in d["cities"] else typology()["default_era"]
    if floors is None:
        return tuple(float(p) for p in prior)
    k = sum(floors >= f for f in d["floor_classes"])
    tables = [d["cities"][city]] if city in d["cities"] else list(d["cities"].values())
    return tuple(p * sum(t["floors"][e][k] for t in tables) / len(tables) for e, p in enumerate(prior))


def floor_weights(city, barrio):
    """The weight of each storey class in a neighbourhood (a block of flats whose height nothing says)."""
    prior = era_weights(city, barrio, None)
    table = barrios()["cities"][city]["floors"]
    return [sum(p * table[e][k] for e, p in enumerate(prior)) for k in range(len(FLOOR_CLASS))]


def classify(year, floors, frontage, attached, old_town=False):
    """The type of a building (es_typology.json's first rule that holds), or None."""
    value = {"year": year, "floors": floors, "frontage": frontage}
    for rule in typology()["rules"]:
        if rule.get("attached", attached) != attached or rule.get("old_town", old_town) != old_town:
            continue
        if all(rule.get("min_" + k, v) <= v <= rule.get("max_" + k, v) for k, v in value.items()):
            return rule["type"]
    return None


@lru_cache(maxsize=512)
def preset(kind, city, zone, area=None):
    """The type's numbers there: the national ones, the zone's walls and brick, where no city has a profile the zone's
    town look (es_typology.json's zones: "*" then the type), a district's (area: <kind>_look, the resorts'), then the
    city's own."""
    z = spainhouses.table()["regions"][zone]
    t = typology()
    out = dict(t["types"][kind])
    own = t["cities"].get(city, {})
    if not own:
        looks = t.get("zones", {}).get(zone, {})
        out.update(looks.get("*", {}))
        out.update(looks.get(kind, {}))
    if area:
        looks = t.get(area + "_look", {})
        out.update(looks.get("*", {}))
        out.update(looks.get(kind, {}))
    out.update(own.get("types", {}).get(kind, {}))
    out.setdefault("brick", min(.95, out["brick_k"] * z["urban"]["brick"]))
    out.setdefault("brick_rgb", z.get("brick", ["#b8704c", "#a9623f", "#c47a55"]))
    out["walls"] = out["walls"] or z["walls"]
    out["stone_rgb"] = z["stone"]
    out["carpentry"] = z["carpentry"]
    out["terrace"] = own.get("terrace") or ([z["terrace"]] if "terrace" in z else ["#b9a48c", "#a9a59b", "#b0745c"])
    if city is None:            # (Galicia's and the north's glazed galleries hang on their towns' fronts too)
        out["tribuna"] = max(out["tribuna"], .8 * z["front"].get("gallery", 0.) if out["front"] == "old" else 0.)
    return out


def party_walls(rings, tops, groups=None, skip=()):
    """Per ring, its walls that stand against another's: {edge: True}. tops: each one's height (m); a wall much higher
    than a neighbour of its own building (groups: the same key) has windows over it and is left out. Pure."""
    import fast
    n = len(rings)
    out = [{} for _ in range(n)]
    if n < 2:
        return out
    rings = [np.ascontiguousarray(np.asarray(r, np.float64)[:, :2]) for r in rings]
    lo, hi = np.array([r.min(0) for r in rings]) - PARTY_OUT_M, np.array([r.max(0) for r in rings]) + PARTY_OUT_M
    cell = 32.
    grid = {}
    for j in range(n):
        if j in skip:
            continue
        (x0, y0), (x1, y1) = np.floor(lo[j] / cell).astype(int).tolist(), np.floor(hi[j] / cell).astype(int).tolist()
        if (x1 - x0 + 1) * (y1 - y0 + 1) > GRID_MAX:
            continue                            # (a station, a mall: no party wall of a block of flats)
        for gx in range(x0, x1 + 1):
            for gy in range(y0, y1 + 1):
                grid.setdefault((gx, gy), []).append(j)
    inside = fast._ef.point_inside
    lo, hi = lo.tolist(), hi.tolist()
    for i, r in enumerate(rings):
        pts = r.tolist()
        for e, (a, b) in enumerate(zip(pts, pts[1:] + pts[:1])):
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = math.sqrt(dx * dx + dy * dy)
            if length < .8:
                continue
            ox, oy = dy / length * PARTY_OUT_M, -dx / length * PARTY_OUT_M
            probes = [(a[0] + dx * t + ox, a[1] + dy * t + oy) for t in (.18, .5, .82)]
            mx, my = probes[1]
            for j in grid.get((math.floor(mx / cell), math.floor(my / cell)), ()):
                if j == i or not (lo[j][0] <= mx <= hi[j][0] and lo[j][1] <= my <= hi[j][1]):
                    continue
                if sum(bool(inside(rings[j], x, y)) for x, y in probes) >= 2:
                    same = groups is not None and groups[i] is not None and groups[i] == groups[j]
                    if not same or tops[j] >= tops[i] - PARTY_TALLER_M:
                        out[i][e] = True
                    break
    return out


def adapt(spec, attrs, lat, lon):
    """spec as its type's model (spec.fr_house with a "town" key), or None: not a town building, or not known enough."""
    import buildings as b
    cls = str(attrs.get("class") or "").lower()
    shape = str(attrs.get("roof_shape") or "").lower().replace("_", "-")
    fm = str(attrs.get("facade_material") or "").lower()
    if (cls not in HOMES and cls not in OLD_USES) or cls in DETACHED or shape not in ROOFS or spec.steeple or spec.deck \
            or spec.ship or spec.portal or (attrs.get("min_height") or 0) > .5 or attrs.get("_part_min", 0.) > .5 \
            or fm in {"glass", "metal", "steel", "aluminium", "copper"} or attrs.get("bridge_part") \
            or attrs.get("bridge_masonry") or attrs.get("_land") == "industrial" or len(spec.ring) > VERTS_MAX \
            or any(k in str(attrs.get("name") or "").lower() for k in francehouses.NONHOUSE_NAMES):
        return None
    area = abs(b._area2(spec.ring)) / 2
    if not AREA_M2[0] <= area <= (AREA_M2[2] if cls == "apartments" else AREA_M2[1]):
        return None
    number = francehouses._number
    floors, total = number(attrs.get("num_floors")), number(attrs.get("height"))
    if floors is not None and floors < 1:       # (OSM's building:levels=0, a roof on posts: no count; it passed the
        floors = None                           # storeys' test below as 9 and drew a one-storey block)
    part = attrs.get("building_height") is not None
    attached = int(attrs.get("_fr_neighbours") or 0) >= 1
    lat, lon = attrs.get("_fr_location", (lat, lon))
    # (an untyped building between others, its height unknown, is a block of flats as much as one mapped as such: in
    # Madrid's centre a sixth of them were, and drew the stock block; a lone one may be a garage or a shed. A hotel or a
    # shop between others too: OLD_USES below keeps the recent ones the stock block)
    if floors is None and total is None and not (cls == "apartments" or (cls in francehouses.UNTYPED or cls in OLD_USES)
                                                 and attached):
        return None
    if max(floors or 0, (total or 0) / 3.6) > 45 or (floors or 9) < (2 if attached else 4) \
            or (floors is None and total is not None and total < (5.2 if attached else 10.5)):
        return None
    name = spainhouses.zone(lat, lon, attrs.get("_fr_altitude"))
    if name is None:
        return None
    city, barrio = place(lat, lon)
    district = (district_at(lat, lon) or (None,))[0] if barrio is None else None     # (old town, ensanche, resort)
    old_area = district == "old_town"
    h = lambda key: b._hash01(spec.seed, "es-town-v1", key)             # noqa: E731
    pick = lambda values, key: values[min(int(h(key) * len(values)), len(values) - 1)]      # noqa: E731
    if floors is None and total is None:
        # (no neighbourhood: an old town's, an ensanche's or a resort's own storeys, es_typology.json's <kind>_floors;
        # Seville's old town drew two thirds of its buildings as the stock block without them)
        weights = floor_weights(city, barrio) if barrio is not None else typology().get(f"{district}_floors")
        if not weights:
            return None
        floors = FLOOR_CLASS[_pick(dict(enumerate(weights)), h("floors"))]
    # (a part of a building: its type goes by the whole building's storeys)
    guess = max(1, int(round(floors if floors is not None else (total - 4.) / 3.05 + 1)))
    whole = max(guess, int(round((number(attrs["building_height"]) or 0.) / 3.15))) if part else guess
    year = _year(attrs)
    known = year is not None
    if cls in OLD_USES and known and year >= OLD_USE_YEAR:
        return None
    own = typology()["cities"].get(city, {})
    old_town = old_area or barrio is not None and barrios()["barrios"][barrio][0] in own.get("old_town", ())
    if not known:
        weights = era_weights(city, barrio, whole, district)
        if old_town and not old_area:       # (a city's old-town barrio: its listings' periods, and an old town's own)
            weights = tuple(w * o for w, o in zip(weights, typology()["old_town_era"]))
        year = ERA_YEARS[_pick(dict(enumerate(weights)), h("period"))]
        # (a hotel, an office, a shop of unknown age: its neighbourhood's period; a recent one stays the stock block)
        if cls in OLD_USES and year >= OLD_USE_YEAR:
            return None
    _, _, hl, hw = b.oriented_box(spec.ring)
    kind = classify(year, whole, 2 * hw, attached, old_town)
    if kind is None or (guess <= 3 and not part and city is None and francehouses.eligible(spec, attrs)):
        return None                             # (a low house outside the profiled cities: spainhouses' own)
    p = preset(kind, city, name, district)

    family = "brick" if h("brick") < p["brick"] else _pick(
        {"sgraffito": p["sgraffito"], "stone": p["stone"], "azulejo": p["azulejo"],
         "render": max(0., 1. - p["sgraffito"] - p["stone"] - p["azulejo"])}, h("family"))
    if fm in {"brick", "bricks"}:
        family = "brick"
    elif fm in b.STONE_FACADES:
        family = "stone"
    elif fm in {"plaster", "stucco", "render", "concrete", "cement"} and family in {"brick", "stone"}:
        family = "render"
    elif fm in {"tiles", "tile", "ceramic"}:
        family = "azulejo"
    color = b.parse_color(attrs.get("facade_color")) or rgb(pick(
        p["brick_rgb"] if family == "brick" else p["stone_rgb"] if family == "stone" else p["walls"], "wall"))
    tint = b.custom_look
    if family == "azulejo":
        color = tuple(.45 + .55 * c for c in color)
    wall = tint({"brick": "bne_fr_house_brick", "stone": "bne_es_house_ashlar", "sgraffito": "bne_es_house_esgrafiado",
                 "azulejo": "bne_es_house_azulejo"}.get(family, "bne_fr_house_stucco"), color)
    if family == "brick":
        sheet, band = b.BRICK_TINTS[1 if sum(color) < 1.35 else 2], b.BAND_BRICK
    else:
        sheet, band = tint(b.FACADE, color), b.BAND_PANEL
    blind = tuple(.55 * c + .45 * g for c, g in zip(color if family != "brick" else (.72, .56, .46), (.74, .68, .60)))

    gh, fh = p["ground_h"], p["floor_h"]
    if floors is None:
        floors = max(1, int(round((total - gh) / fh)) + 1)
    floors = max(1, int(round(floors)))
    plain_h = gh + (floors - 1) * fh
    # (a height and storeys that disagree, 10 storeys in 10 m, drew 0.9 m storeys: the storeys win, at the nearest
    # height they can have)
    fit = total / plain_h if total is not None else 1.
    k = min(max(fit, STOREY_M[0] / fh), STOREY_M[1] / fh)
    height = total if total is not None and k == fit else plain_h * k
    gh, fh = (gh * k, (height - gh * k) / (floors - 1)) if floors > 1 else (height, height)
    old = p["front"] == "old"
    attic = floors >= (5 if old else 4) and h("attic") < p["attic"] and area >= 90 and not part
    tiles = not attic and (shape in {"gabled", "hipped", "half-hipped", "pyramidal", "mansard"}
                           or shape == "" and h("tiles") < p["tiles"]) and not part
    balcony = _pick(p["balcony"], h("balcony")) if floors > 1 else "none"
    rail = _pick(p["rail"], h("rail"))
    iron = rgb(pick(p["iron_rgb"], "iron")) if p.get("iron_rgb") else (.11, .12, .13) if old else pick(
        ((.12, .13, .14), (.88, .88, .86), (.25, .33, .28)), "iron")
    shutters = _pick(p["shutters"], h("shutters"))
    pale = tuple(min(1., .42 + .58 * c + .06) for c in color)
    base = _pick(p["base"], h("base"))
    stone = rgb(pick(p["stone_rgb"], "base stone"))
    given = str(attrs.get("roof_material") or "").lower()
    if attrs.get("_roof_photo") is None and not attrs.get("roof_color") and given in {"", "tiles", "tile", "clay"}:
        roof_mat = tint("bne_fr_house_stucco", rgb(pick(p["terrace"], "terrace")))
    else:
        roof_mat = spec.roof_mat
    spec.fr_house = {
        "kit": "es", "town": kind, "old": old, "grand": bool(p.get("grand")), "private": bool(p.get("private")),
        "region": name, "city": city, "barrio": barrio, "year": year, "year_known": known,
        "family": family, "wall": wall, "blind": tint("bne_fr_house_stucco", blind), "sheet": sheet, "band": band,
        "gh": gh, "fh": fh, "bay": p["bay"], "win": p["win"], "depth": p["depth"], "balcony": balcony != "none",
        "hang": balcony, "principal": bool(p.get("grand")) and balcony == "each" and h("principal") < .55,
        "rail": rail, "iron": iron, "tribuna": h("tribuna") < p["tribuna"] and floors >= 4,
        "shutters": shutters, "shutter": rgb(pick(p["shutter_rgb"], "shutter")),
        "carpentry": tint("bne_fr_house_wood", rgb(pick(p["carpentry"], "carpentry"))),
        "trim": tint("bne_fr_house_trim", pale if family != "brick" or old else (.86, .84, .79)),
        "surround": h("surround") < p["surround"],
        "base": tint("bne_es_house_ashlar", stone) if base == "ashlar" else tint(
            "bne_fr_house_stucco", tuple(c * .86 for c in (color if family != "brick" else (.80, .74, .64)))),
        "shop": h("shop") < p["shop"], "crown": _pick(p["crown"], h("crown")) if old else "plain", "attic": attic,
        "awning": rgb(pick(p["awning_rgb"], "awning")) if h("awning") < p["awning"] else None, "ac": p["ac"],
        "tiles": tint("bne_fr_house_canal", pick(spainhouses.ROOFS["canal"], "tile")) if tiles else None,
        "party": attrs.get("_es_party") or {}, "across": False, "attached": attached, "rise": 0., "eave": 0., "front": ""}
    spec.floors, spec.height, spec.floor_h = floors, height, height / floors
    spec.roof, spec.roof_mat, spec.pitch = "flat", roof_mat, 0.
    spec.facade, spec.band, spec.wall = sheet, band, None
    spec.plain = spec.porch = spec.shop = False
    spec.stoop = spec.windows = None
    spec.hf = spec.skel = False
    return spec
