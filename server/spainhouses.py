"""Spain's regional look (opt-in: BNE_ES_HOUSES=on), for every building there, not only the houses.

- server/data/es_styles.json: the architectural zones (walls, plinths, carpentry, roofs, what hangs on the fronts) and
  the rules that pick one from the province, the height and the position. New zones and colours go there, not here.
- server/data/es_provinces.bin: the provinces' outlines (tools/build_spain_regions.py), shipped: no request.
- style(): a buildings.Style per zone: every building plan() draws takes its zone's brick share, plaster colours, flat
  roofs, stone and church towers instead of one "mediterranean" for all of southern Europe.
- adapt(): the houses (the footprints francehouses.eligible takes) become models of their own, drawn by
  spainhouse_mesh.py: whitewash over an indigo plinth, galleries, solanas, timber frames, flat cubes ...

The shares are visual presets, not housing statistics. What the map says of a building (height, storeys, roof shape,
materials, colours) always wins. All random choices are hashes of the building's own seed.
"""
from functools import lru_cache
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import stat
import threading

import numpy as np

import countrybounds
import dmath
import francehouses

log = logging.getLogger("spainhouses")

ON = os.environ.get("BNE_ES_HOUSES", "off").lower() in {"on", "true", "1"}
VERSION = "es-houses-v3"      # 3: a place just off an outline is Spain only by the fine borders (_fine)
DATA = Path(__file__).with_name("data")
MATERIALS = tuple("bne_es_house_" + k for k in ("adobe", "ashlar", "slatewall", "azulejo", "lime"))
BOXES = ((-9.6, 35.1, 4.6, 43.95), (-18.4, 27.4, -13.2, 29.6))      # (lon0, lat0, lon1, lat1): the mainland, the Canaries
COAST_DEG = 0.0065              # the outlines are on a ~200 m grid: a place in Spain (by the fine borders) this far off one
                                # still takes it: the sea fronts, the land borders
OLD_YEAR = 1965                 # houses built from this year on rarely have a traditional wall ...
MODERN_SHARE = 0.85             # ... this share takes the zone's modern one
TRADITIONAL = {"adobe", "frame", "slatewall", "ashlar", "granite", "stone"}
WALL_MATERIAL = {"lime": "es_house_lime", "render": "fr_house_stucco", "frame": "fr_house_stucco",
                 "stone": "fr_house_stone", "granite": "es_house_ashlar", "ashlar": "es_house_ashlar",
                 "slatewall": "es_house_slatewall", "adobe": "es_house_adobe", "brick": "fr_house_brick"}
ADOBE = ((.80, .63, .44), (.74, .57, .39), (.84, .68, .50))
BRICK = ((.72, .42, .28), (.66, .37, .25))
ROOFS = {"canal": ((.78, .50, .35), (.70, .43, .30), (.82, .58, .42), (.66, .45, .34)),
         "tile": ((.72, .38, .26), (.62, .32, .23)), "slate": ((.30, .33, .36), (.25, .27, .30), (.36, .37, .38))}
FLOOR_M = 2.8
STOREY_MAX_M = 4.2              # a house's storey at most: a mapped height that gives more says more storeys
RISE_MAX_M = 3.4


def rgb(text):
    """"#rrggbb" -> (r, g, b) in 0..1."""
    return tuple(int(text[i:i + 2], 16) / 255. for i in (1, 3, 5))


@lru_cache(maxsize=1)
def table():
    return json.loads(data_bytes("es_styles.json").decode("utf-8"))


DATA_FILES = ("es_styles.json", "es_provinces.bin")
MAX_FILE_BYTES = 16 << 20       # a data file at most this big (the largest bundled one is under 2 MB): a damaged or
                                # swapped file stops the look with its name instead of filling the memory


def _reparse(st):
    return bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


@lru_cache(maxsize=None)
def data_bytes(name):
    """A data file's bytes, read once a process: the bytes signature() hashes are the bytes the look loads. Only a
    regular file straight in server/data (no link, no junction, no other reparse point), at most MAX_FILE_BYTES;
    None when it is absent. Anything else raises ValueError naming the file."""
    if name not in DATA_FILES:
        raise ValueError(f"{name}: not one of the Spanish look's data files")
    p = DATA / name
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or _reparse(st):
        raise ValueError(f"{p}: not a regular file (a link or a junction is not read)")
    if st.st_size > MAX_FILE_BYTES:
        raise ValueError(f"{p}: {st.st_size} bytes, more than {MAX_FILE_BYTES}")
    with open(p, "rb") as f:
        b = f.read(MAX_FILE_BYTES + 1)
    if len(b) > MAX_FILE_BYTES:
        raise ValueError(f"{p}: more than {MAX_FILE_BYTES} bytes")
    return b


def data_path(name):
    """The path of a data file for a reader that takes a path (the band files, read by the Rust module), once its
    bytes now are the ones signature() hashed (data_bytes): ValueError if the file changed in between."""
    b = data_bytes(name)
    if b is None:
        raise FileNotFoundError(str(DATA / name))
    with open(DATA / name, "rb") as f:
        if hashlib.sha1(f.read(MAX_FILE_BYTES + 1)).digest() != hashlib.sha1(b).digest():
            raise ValueError(f"{DATA / name}: changed since the server read it; restart the server")
    return DATA / name


# The fine borders (countrybounds: the project's border file, fetched on demand) tell what lies just off the rough
# outlines. The whole run goes by one decision, whether it has them and of which build: earthd makes it before its first
# key and hands it to its workers (BORDERS_ENV, start_run), so a file that arrives or goes during a run changes neither
# an answer nor a key, whichever tile or process asks first. A process without it (tools, tests) decides once itself.
BORDERS_ENV = "BNGE_ES_BORDERS"
ABSENT = ":absent"              # the decision's mark for a run without them
NO_BORDERS = countrybounds.ALGORITHM + ABSENT       # (one value whatever the reason: the outlines alone, the same look)
BORDERS_WAIT_S = 20.0           # s the start waits for them at most: the game cannot connect meanwhile, and a request's
                                # own timeout is per read, no limit for the whole 11 MB (20 s: a line of ~4.5 Mbit/s). A
                                # slower one has the file for the next start: the download goes on
_borders = []                   # [the decision in use]
_borders_lock = threading.Lock()


def _read_borders(out):
    """countrybounds.signature() appended to out where its border file can be read (fetched when it is not on the disk:
    whole and checked against its manifest's sha256, regionaldata.file), nothing where not. Its failure is no
    build's: the run then goes without."""
    try:
        import netfetch
        with netfetch.stale_ok(True):
            if not isinstance(countrybounds.bundled(), countrybounds.Absent):
                out.append(countrybounds.signature())
    except Exception as e:
        log.warning("the fine borders: %s: %s", type(e).__name__, e)


def borders():
    """The fine borders this run goes by: countrybounds.signature() as decided for the run, or NO_BORDERS (the outlines
    alone). Asked only with the look on: it may fetch the border file."""
    with _borders_lock:
        if not _borders:
            got = [os.environ[BORDERS_ENV]] if os.environ.get(BORDERS_ENV) else []
            if not got:
                _read_borders(got)
            _borders.append(got[0] if got else NO_BORDERS)
        return _borders[0]


def start_run():
    """earthd's main process, before its first cache key and its workers: the run's decision made and put in the
    environment they inherit, BORDERS_WAIT_S at most: a border file that comes later is the next start's. Off: nothing
    asked, and no name of another run's left there."""
    os.environ.pop(BORDERS_ENV, None)
    if not ON:
        return
    import blockcache
    import revisit
    if revisit._code or revisit._switches or blockcache._code:
        # (never in earthd's order: a key made before this holds a decision already, and the workers' must be the same)
        log.error("Spain's houses: a cache key was made before the run's borders were decided: that key's kept")
        os.environ[BORDERS_ENV] = borders()
    else:
        got = []
        t = threading.Thread(target=_read_borders, args=(got,), daemon=True, name="es-borders")
        t.start()
        t.join(BORDERS_WAIT_S)
        late = t.is_alive()
        got = got[:1] or [NO_BORDERS]       # (a copy: what the thread still adds is not this run's)
        if got[0] == NO_BORDERS:
            log.warning("Spain's houses: no fine borders this run (%s): places just off a province's rough outline keep "
                        "the stock look", f"not here after {BORDERS_WAIT_S:.0f} s, for the next start" if late
                        else "not to be had")
        with _borders_lock:
            _borders[:] = got
        signature.cache_clear()
        os.environ[BORDERS_ENV] = got[0]


def _fine(lat, lon):
    """The country code of a point by the fine borders; None: no hit there, or none this run (borders). Where the run
    has them and they cannot be read now (or this process reads another build of them), None too, and the build asking is not kept (revisit.fault: its key names
    them), with germany's back-off after a lookup that raised."""
    import germany
    if borders().endswith(ABSENT):
        return None
    idx = germany._index()
    if idx is not None and not isinstance(idx, countrybounds.Absent) and countrybounds.signature() == borders():
        try:
            code = idx.codes_at([(lat, lon)])[0]        # (not at(): it takes a ValueError, a damaged file's, as no hit)
        except Exception as e:
            germany._fail(e)
            return None
        germany._failed[1] = 0
        return code
    import revisit
    revisit.fault()
    return None


@lru_cache(maxsize=1)
def signature():
    """The data this look is built from, the fine borders' state included (the cached tiles' keys: revisit.code_key and
    switches_key)."""
    h = hashlib.sha1(VERSION.encode())
    h.update(borders().encode())
    for name in DATA_FILES:
        b = data_bytes(name)
        h.update(b"-" if b is None else b)
    return h.hexdigest()


@lru_cache(maxsize=1)
def _provinces():
    return countrybounds.BandIndex(data_path("es_provinces.bin"))


@lru_cache(maxsize=65536)
def _province(lat, lon, near_too):
    """The province whose outline holds the point; near_too: else one at most COAST_DEG off."""
    ix = _provinces()
    code = ix.at(lat, lon)
    if code is None and near_too:       # (a sea front just off the simplified coast)
        d = COAST_DEG
        near = ix.codes_at([(lat + a * d, lon + b * d) for a, b in
                            ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (1, -1), (-1, 1), (-1, -1))])
        code = next((c for c in near if c), None)
    return code


def province(lat, lon):
    """The INE code ("28") of the province at a point, or None outside Spain."""
    if lat is None or lon is None or not (math.isfinite(lat) and math.isfinite(lon)) \
            or not any(b[0] <= lon <= b[2] and b[1] <= lat <= b[3] for b in BOXES):
        return None
    code = _fine(float(lat), float(lon))
    if code not in (None, "ES"):
        return None
    # (without the fine borders' word a place just off an outline can as well be in France or Gibraltar: not Spain)
    return _province(round(float(lat), 4), round(float(lon), 4), code == "ES")


def zone(lat, lon, altitude=None):
    """The zone's name (es_styles.json) at a point, or None outside Spain. altitude (m) None: the rules that need one
    do not apply."""
    prov = province(lat, lon)
    if prov is None:
        return None
    value = {"lat": float(lat), "lon": float(lon), "alt": altitude}
    for rule in table()["rules"]:
        if prov not in rule["prov"]:
            continue
        for k, v in value.items():
            lo, hi = rule.get("min_" + k), rule.get("max_" + k)
            if (lo is not None or hi is not None) and (
                    v is None or (lo is not None and v < lo) or (hi is not None and v > hi)):
                break
        else:
            return rule["region"]
    return None


@lru_cache(maxsize=64)
def _style(name):
    """The buildings.Style of a zone, with its plaster colours, rubble share and church tower in buildings' tables."""
    import buildings as b
    z = table()["regions"][name]
    u = z["urban"]
    white = z["families"].get("lime", 0) >= 60
    slate = z["roofs"].get("slate", 0) >= 50
    key = "es_" + name
    b.REGION_FACADE_TINTS[key] = tuple(b.custom_look(b.FACADE, rgb(c)) for c in z["walls"])
    b.STEEPLE_KIND[key], b.STEEPLE_SHARE[key] = z["tower"], .8
    b.RUBBLE_STYLES[key] = 0. if z["families"].get("ashlar", 0) + z["families"].get("granite", 0) >= 30 else .7
    return b.Style(key, u["brick"], ((b.STUCCO, 1.),), 0., u["flat"], u["hipped"],
                   ((b.ROOF_SLATE_DARK, (0, 1, 2)),) if slate else ((b.ROOF_TILES, (0, 1, 2, 3, 4)),),
                   pitch=float(z["pitch"]), paint=0., wall_tints=(0, 3) if white else (0, 1, 2, 3, 4),
                   attached=u["attached"], stone=u["stone"])


def style(lat, lon, altitude=None):
    """The buildings.Style round a point in Spain (None: not there, or off)."""
    if not ON:
        return None
    name = zone(lat, lon, altitude)
    return _style(name) if name else None


# Built-up land in Spain (WorldCover 50): its towns are paved from wall to wall, the pavements, the squares, the yards
# and the block interiors; surface.LAWN_SHARE_* (mown yards, from US street photos) drew them as lawn with grass tufts.
# Gardens and parks are mapped (land use, their own lawns); the share left as lawn here is the unmapped verge and the
# odd garden: a visual preset, no statistic.
URBAN_LAWN_SHARE = 0.12
URBAN_GRID_DEG = 0.002          # the provinces' outlines are on a ~200 m grid: a point's own lookup on this one


def in_spain(lat, lon):
    """Bool array: the points (arrays of the same shape) in Spain, by its provinces (province()); all False when this
    is off or no point is in the boxes. Looked up once per URBAN_GRID_DEG square."""
    lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
    out = np.zeros(lat.shape, bool)
    if not ON or not lat.size:
        return out
    box = np.zeros(lat.shape, bool)
    for lo0, la0, lo1, la1 in BOXES:
        box |= (lon >= lo0) & (lon <= lo1) & (lat >= la0) & (lat <= la1)
    if not box.any():
        return out
    qa = np.round(lat[box] / URBAN_GRID_DEG).astype(np.int64)
    qo = np.round(lon[box] / URBAN_GRID_DEG).astype(np.int64)
    keys, inv = np.unique(qa * 1_000_000 + qo, return_inverse=True)
    a, o = np.divmod(keys + 500_000, 1_000_000)             # (qo is within +-10 000: the key splits back)
    o = o - 500_000
    hit = np.array([province(round(float(x) * URBAN_GRID_DEG, 6), round(float(y) * URBAN_GRID_DEG, 6)) is not None
                    for x, y in zip(a, o)], bool)
    out[box] = hit[np.asarray(inv).ravel()]
    return out


def urban_lawns(lat, lon):
    """Bool array: which of Spain's built-up points are lawn (surface.lawns' patches at URBAN_LAWN_SHARE)."""
    import fast
    import surface
    lat, lon = np.asarray(lat, np.float64).ravel(), np.asarray(lon, np.float64).ravel()
    fast.require(564, "land-cover lawns")
    return fast._ef.landcover_lawns(lat, lon, (surface.LAWN_PATCH_M, URBAN_LAWN_SHARE, URBAN_LAWN_SHARE))


def touches(frame, box):
    """Does a tile's box (anchor frame, m) touch Spain (and is this on)?"""
    if not ON:
        return False
    x0, y0, x1, y1 = box
    return any(province(*(float(v) for v in frame.enu_to_geodetic(x, y, 0.)[:2])) is not None
               for x, y in ((x0, y0), (x0, y1), (x1, y0), (x1, y1), ((x0 + x1) / 2, (y0 + y1) / 2)))


def needs_residential_land(frame, box):
    """Does a tile's box touch Spain: its untyped houses need the mapped residential land."""
    return francehouses.INFER and touches(frame, box)


def _pick(weights, u):
    """The key of {key: weight} at u in [0, 1), in the table's order."""
    u *= sum(weights.values())
    for k, w in weights.items():
        u -= w
        if u < 0:
            return k
    return k


def _year(attrs):
    try:
        y = int(attrs.get("_year") or attrs.get("_osm_year") or 0)
    except (TypeError, ValueError):
        return None
    return y if 1000 <= y <= 2100 else None


def family_of(z, attrs, h):
    """The wall of a house in zone z: the mapped material, else a draw among the zone's (a recent house: mostly its
    modern one)."""
    import buildings as b
    fm = str(attrs.get("facade_material") or "").lower()
    if fm in {"brick", "bricks"}:
        return "brick"
    if fm in {"adobe", "mud", "rammed_earth"}:
        return "adobe"
    if fm in b.STONE_FACADES:
        return next((f for f in ("granite", "slatewall", "stone", "ashlar") if f in z["families"]), "stone")
    family = _pick(z["families"], h("family"))
    if fm in {"plaster", "stucco", "concrete", "cement"} and family in TRADITIONAL:
        return "lime" if "lime" in z["families"] else "render"
    year = _year(attrs)
    if year is not None and year >= OLD_YEAR and family in TRADITIONAL and h("modern") < MODERN_SHARE:
        return z["modern"]
    return family


def adapt(spec, attrs, lat, lon):
    """spec as its zone's house model (spec.fr_house, drawn by
    spainhouse_mesh), or as it is: also when the look raises (counted and logged, spainhouse_mesh.note), so one
    building's fault never costs the tile (_adapt changes spec only once all is worked out)."""
    if not ON or spec.fr_house:
        return spec
    before = spec.fr_house
    try:
        return _adapt(spec, attrs, lat, lon)
    except Exception as ex:
        import spainhouse_mesh
        spainhouse_mesh.note("plan", ex, spec.seed, "kept the stock look")
        spec.fr_house = before
        return spec


def _adapt(spec, attrs, lat, lon):
    if not francehouses.eligible(spec, attrs):
        return spec
    import buildings as b
    lat, lon = attrs.get("_fr_location", (lat, lon))
    name = zone(lat, lon, attrs.get("_fr_altitude"))
    if name is None:
        return spec
    z = table()["regions"][name]
    number = francehouses._number
    h = lambda key: b._hash01(spec.seed, "es-house-v1", key)            # noqa: E731
    pick = lambda values, key: values[min(int(h(key) * len(values)), len(values) - 1)]      # noqa: E731
    year = _year(attrs)
    modern = year is not None and year >= OLD_YEAR
    family = family_of(z, attrs, h)
    floors = number(attrs.get("num_floors"))
    total = number(attrs.get("height"))
    known = floors is not None and floors >= 1     # (OSM's building:levels=0, a roof on posts: not a count)
    if floors is None:
        floors = 1 if attrs.get("class") == "bungalow" or h("floors") < z["one_floor"] else 2
    floors = max(1, min(3, int(round(floors))))
    attached = int(attrs.get("_fr_neighbours") or 0) >= 1

    _, _, hl, hw = b.oriented_box(spec.ring)
    given = str(attrs.get("roof_shape") or "").lower().replace("_", "-")
    if given:
        roof = "hipped" if given == "pyramidal" else "gabled" if given == "half-hipped" else given
    elif h("flat") < z["flat"]:
        roof = "flat"
    else:
        roof = "hipped" if not attached and h("hip") < z.get("hipped", .22) else "gabled"
    if b._area2(spec.ring) / (8 * hl * hw) < .86:
        roof = "flat"                           # (its box would stand well out of the outline)
    # a row house's eaves face the street: its ridge runs across its depth; a wide gabled farmhouse shows its gable
    across = roof == "gabled" and hl > 1.12 * hw and (attached != bool(z.get("wide")))
    half = hl if across else hw
    rise = 0. if roof == "flat" else min(RISE_MAX_M if z["pitch"] < 30 else 5.5,
                                         half * dmath.tan(math.radians(float(z["pitch"]))))
    mapped_rise = number(attrs.get("roof_height"))
    if mapped_rise is not None and mapped_rise > 8.:
        return spec                             # (no plain house)
    if mapped_rise is not None and mapped_rise > 0 and roof != "flat":
        rise = mapped_rise
    if total is not None:
        # (3 storeys mapped in 4 m drew 1.3 m storeys, 1 in 13 m a 12 m one: the height wins, at most 3 storeys)
        if not known or total < 2.3 * floors or total - rise > STOREY_MAX_M * floors:
            floors = max(1, min(3, int(round(max(2.5, total - rise) / FLOOR_M))))
        rise = min(rise, max(0., total - 2.3 * floors))
        wall_h = total - rise
    else:
        wall_h = floors * FLOOR_M + (.1 if modern else .25)
    if roof != "flat" and rise < .25:
        roof, rise = "flat", 0.
    if floors == 1 and family == "frame":
        family = "render"

    color = {"stone": lambda: rgb(pick(z["stone"], "stone")), "granite": lambda: rgb(pick(z["stone"], "stone")),
             "ashlar": lambda: rgb(pick(z["stone"], "stone")), "slatewall": lambda: rgb(pick(z["stone"], "stone")),
             "adobe": lambda: pick(ADOBE, "adobe"), "lime": lambda: (.985, .98, .96),
             "brick": lambda: rgb(pick(z["brick"], "brick")) if "brick" in z else pick(BRICK, "brick"),
             }.get(family, lambda: rgb(pick(z["walls"], "wall")))()
    color = b.parse_color(attrs.get("facade_color")) or color
    if family == "slatewall":                   # (its texture is darker than the plain walls')
        color = tuple(min(1., c * 1.25) for c in color)
    wall = b.custom_look("bne_" + WALL_MATERIAL[family], color)
    plain = family in {"lime", "render", "frame"}

    kind = _pick(z["roofs"], h("roof kind"))
    given_mat = str(attrs.get("roof_material") or "").lower()
    if given_mat in {"slate", "stone"}:
        kind = "slate"
    elif given_mat in {"tiles", "tile", "clay", "roof_tiles", "terracotta"} and kind == "slate":
        kind = "canal"
    roof_rgb = b.parse_color(attrs.get("roof_color")) or pick(ROOFS[kind], "roof")
    if roof == "flat":
        terrace = rgb(z["terrace"]) if "terrace" in z else pick(((.72, .42, .32), (.80, .78, .74), (.70, .68, .65)), "deck")
        roof_look = b.custom_look("bne_fr_house_stucco", b.parse_color(attrs.get("roof_color")) or terrace)
    else:
        roof_look = b.custom_look("bne_fr_house_" + kind, roof_rgb)
    if given_mat in {"metal", "zinc", "steel", "copper", "glass", "concrete", "bitumen", "asphalt"}:
        roof_look = spec.roof_mat               # (a mapped special material stays)

    plinth = z.get("plinth")
    plinth_look = None
    if plinth and plain and h("plinth") < plinth["share"]:
        mat = plinth.get("mat", "stucco")
        plinth_look = b.custom_look("bne_es_house_" + mat if mat in {"azulejo", "ashlar"} else "bne_fr_house_" + mat,
                                    rgb(pick(plinth["rgb"], "plinth colour")))
    carpentry = rgb(pick(z["carpentry"], "carpentry"))
    shade = h("shutters")
    roller = shade < z["shutters"]["roller"] + (.25 if modern else 0.)
    shutters = "roller" if roller else "wood" if shade < z["shutters"]["roller"] + z["shutters"]["wood"] else ""
    front, u = "", h("front")
    if floors >= 2:
        for k, share in z["front"].items():     # (one thing on a front: a gallery, a solana, balconies ...)
            u -= share
            if u < 0:
                front = k
                break
    around = z.get("surround")
    surround = rgb(around["rgb"]) if around and plain and h("surround") < around["share"] else None
    spec.fr_house = {
        "kit": "es", "region": name, "family": family, "wall": wall, "plinth": plinth_look,
        "plinth_h": plinth["h"] if plinth else 0., "carpentry": b.custom_look("bne_fr_house_wood", carpentry),
        "trim": b.custom_look("bne_fr_house_trim", surround or ((.93, .92, .88) if plain else (.80, .77, .70))),
        "surround": surround is not None, "shutters": shutters, "front": front, "balcony": bool(front),
        "timber": b.custom_look("bne_fr_house_wood", carpentry if name == "vasco" else (.30, .21, .15)),
        "grille": h("grille") < z["grille"], "arch": h("arch") < z.get("arch", 0.) and not modern,
        "across": across, "attached": attached, "rise": rise, "chimney": h("chimney") < z["chimney"] * (.6 if modern else 1.),
        "round_chimney": h("round chimney") < z.get("chimney_round", 0.), "parapet": z.get("parapet", .95),
        "eave": 0. if roof == "flat" else 1.05 if front in {"gallery", "solana", "wood"} else .12 if attached and family in {"brick", "render"} else .55
        if family in {"frame", "stone", "granite"} else .32}
    spec.floors, spec.height, spec.floor_h = floors, wall_h, wall_h / floors
    spec.roof, spec.roof_mat = roof, roof_look
    spec.pitch = math.degrees(dmath.atan2(rise, half)) if roof != "flat" else 0.
    spec.facade = spec.wall = wall
    # (plain False, as a house with a wall of its own: doors() then finds the wall on the street, spec.door)
    spec.band, spec.plain, spec.porch, spec.stoop, spec.shop = None, False, False, None, False
    spec.hf = spec.skel = False
    return spec


def credited_near(cache_dir, lat, lon, near_m):
    """Is the Spanish look on and a point within near_m of lat, lon in Spain (credits.feature_ids: "bld:spain-es")?
    Its tables are bundled: no disk to look at. cache_dir is the credits' common argument, unused."""
    if not ON:
        return False
    d = near_m / 110540.0
    dl = near_m / (111320.0 * max(0.05, dmath.cos(math.radians(lat))))
    la = np.array([lat, lat - d, lat + d, lat, lat], np.float64)
    lo = np.array([lon, lon, lon, lon - dl, lon + dl], np.float64)
    return bool(in_spain(la, lo).any())
