"""Power plants (the user, 2026-11-27: devo343's Earth Power Plants add-on built in, with the author's permission):
the world's thermal plants and their mapped cooling towers and chimneys from the bundled power_plants.npz
(tools/build_powerplants.py: OpenStreetMap through GMWID, GPPD, GEM, GeoNuclearData, powerplantmatching and the add-on's
hand-checked list; ODbL, CREDITS.md), and its weekly rebuild published by the data repo (the powerplants workflow:
<tile host>/powerplants/<version>/, named by cdn.json's {"powerplants": {"enabled": true, "version": "vN"}}; winterpacks.Pack
reads it: the manifest decided once per server run, the file checked against its size and SHA-256 and pinned on disk).

Two sources, by what is kept across runs:
- the BUNDLED index (pinned: DATA_SHA256, in the code's fingerprint) for the building tiles, which are cached by the
  code: their mapped towers and chimneys change with an app update, never under a cached tile;
- the PUBLISHED weekly index, when the switch names one and it reads, else the bundled one (the pinned fallback), for
  what lives only for a server run: the map layer and the plant stream (plumes, stand-ins, the generic kit).
  (A tower mapped this week has its plume before its shell: the two meet again at the next app release.)

Used by:
- the world map's "Power plants" layer (earthd plants -> plants_result: map_items);
- the plant stream (earthd build_plants_geo, the mod's plantstream.lua): per geotile, each plant's plume sources (its
  mapped towers and chimneys, else its generic kit's) and, for plants OSM does not map at all, the generic kit's
  shapes (earthfast pp_layout: the add-on's layout, its pylons left out: powerlines.py draws the real lines);
- the building pipeline (buildings.tile_buildings): the mapped chimneys OSM has outside Overture (structures_xy).

Kernels: earthfast 663 (powerplants.rs). The index's hash is pinned here (DATA_SHA256) so a new dataset changes the
code's fingerprint, and with it every cache keyed by the code (road tiles: the chimneys in their buildings)."""
import hashlib
import logging
import math
import os
import threading

import numpy as np

import dmath
import fast

log = logging.getLogger("earthd.powerplants")
PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "power_plants.npz")
DATA_SHA256 = "f195df68a52656338ef5ec21665a804eebc43fe7830cef92ee7e6d4852ae1fc2"
SCALE = 1e6
FUELS = "CNGOBT"
FUEL_NAMES = {"C": "coal", "N": "nuclear", "G": "gas", "O": "oil", "B": "biomass", "T": "geothermal"}
FLAG_TOWERS_GONE, FLAG_OSM_AREA, FLAG_STATUS_LIST, FLAG_EIA = 1, 2, 4, 8
KIND_COOLING, KIND_CHIMNEY, KIND_COOLING_CELLS = 0, 1, 2
KIND_NAMES = {KIND_COOLING: "tower", KIND_CHIMNEY: "stack", KIND_COOLING_CELLS: "cells"}
NEED = 663
MAP_MAX = 300               # the map layer's most plants at once (the largest first)
MAP_R_KM_MAX = 2500.0
# the generic kit (the add-on's thresholds: smaller plants get no kit, only their map icon)
KIT_MIN_MW = {"C": 100, "N": 0, "G": 400, "O": 300, "B": 100, "T": 50}
# (only fuels whose sites have a current status source: GEM for coal, GeoNuclearData for reactors; GPPD alone stopped
# in 2021 and lists retired gas and oil plants as running: Mystic, Porcheville)
KIT_FUELS = ("C", "N")
KIT_FLUE = {"C", "O", "B"}  # chimneys that smoke (gas stacks: vapour only in the cold; nuclear vent stacks: none)
STACK_DEFAULT_D = 8.0       # m: a mapped chimney with no footprint or diameter
STACK_D_PER_H = 1 / 16.0
CELLS_MOUTH_R = 14.0        # m: a mechanical-draft cell bank's plume radius when its size is unknown
CELLS_H = 18.0

ENV = "BNGE_POWERPLANTS"      # "off": the bundled index only; "vN": that published version
LOCAL_ENV = "BNGE_POWERPLANTS_DIR"
FILE = "power_plants.npz"
MAX_PLANTS, MAX_STRUCTS = 200_000, 2_000_000
MAX_FILE = 64 << 20

_data = None
_live = None                # the published index (dict), False: none this run, None: not decided
_live_id = None
_pack = None
_lock = threading.Lock()


def validate(d):
    """d (the npz's arrays) checked: the columns, their lengths and dtypes, sorted by latitude; else ValueError."""
    need = {"p_lat": "i", "p_lon": "i", "p_fuel": "u", "p_state": "u", "p_flags": "u", "p_mw": "f", "p_closed": "i",
            "p_radius": "f", "p_osm": "i", "p_osm_type": "u", "p_name_off": "i", "names": "u", "s_lat": "i",
            "s_lon": "i", "s_kind": "u", "s_height": "f", "s_diam": "f", "s_osm": "i", "s_osm_type": "u",
            "s_building": "u", "s_plant": "i"}
    for k, kind in need.items():
        if k not in d or d[k].dtype.kind != kind or d[k].ndim != 1:
            raise ValueError(f"power plants index: column {k}")
    n, m = len(d["p_lat"]), len(d["s_lat"])
    if not 0 < n <= MAX_PLANTS or not 0 <= m <= MAX_STRUCTS:
        raise ValueError("power plants index: row counts")
    if any(len(d[k]) != n for k in need if k.startswith("p_") and k != "p_name_off") \
            or len(d["p_name_off"]) != n + 1 or any(len(d[k]) != m for k in need if k.startswith("s_")):
        raise ValueError("power plants index: columns of different lengths")
    if (np.diff(d["p_lat"]) < 0).any() or m and (np.diff(d["s_lat"]) < 0).any():
        raise ValueError("power plants index: not sorted by latitude")
    if int(d["p_name_off"][-1]) != len(d["names"]) or (np.diff(d["p_name_off"]) < 0).any() \
            or int(d["p_fuel"].max()) >= len(FUELS) or (d["s_plant"] >= n).any() or (d["s_plant"] < -1).any():
        raise ValueError("power plants index: names, fuels or plant references")
    return d


def _read_npz(body_or_path):
    import io
    src = io.BytesIO(body_or_path) if isinstance(body_or_path, (bytes, bytearray)) else body_or_path
    with np.load(src, allow_pickle=False) as z:
        d = {k: np.array(z[k]) for k in z.files}
    validate(d)
    for a in d.values():
        a.flags.writeable = False
    return d


def check_manifest(m, version=None):
    """m when it is a manifest of the published index (and version) this reader understands, else None."""
    import winterpacks
    if not isinstance(m, dict) or m.get("format") != 1 or m.get("name") != "powerplants":
        return None
    if not winterpacks.VERSION_RE.fullmatch(str(m.get("version"))) or (version and m["version"] != version):
        return None
    if not winterpacks.BUILD_RE.fullmatch(str(m.get("build"))):
        return None
    f = m.get("files")
    if not isinstance(f, list) or len(f) != 1 or not isinstance(f[0], dict) or f[0].get("path") != FILE \
            or not winterpacks._entry_ok(f[0].get("size"), f[0].get("sha256")) or f[0]["size"] > MAX_FILE:
        return None
    for k, top in (("plants", MAX_PLANTS), ("structures", MAX_STRUCTS)):
        v = m.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= top:
            return None
    return m


def configure(cache_dir, fetcher, local=None):
    """The process's reader of the published index (mapdata.MapData: its cache folder and fetcher)."""
    global _pack, _live, _live_id
    import winterpacks

    class _Pack(winterpacks.Pack):
        ROOT = "powerplants"

        def env_value(self):
            return os.environ.get("BNGE_POWERPLANTS", "")

        def check(self, m, version=None):
            return check_manifest(m, version)

    with _lock:
        _pack = _Pack(cache_dir, fetcher, "powerplants", local or os.environ.get(LOCAL_ENV) or None)
        _live, _live_id = None, None


def _published():
    """The published index (dict) in use this run, or None (off, not named, not had, or it does not read)."""
    global _live, _live_id
    with _lock:
        if _live is not None:
            return _live or None
        pack = _pack
    got, ident = False, None
    if pack is not None:
        m = pack.manifest()
        if m is not None:
            f = m["files"][0]
            body = pack.file(FILE, f["size"], f["sha256"])
            try:
                if body is None:
                    raise ValueError("its file not had")
                d = _read_npz(body)
                if len(d["p_lat"]) != m["plants"] or len(d["s_lat"]) != m["structures"]:
                    raise ValueError("row counts differ from the manifest's")
                got, ident = d, pack.version()
            except (ValueError, KeyError, OSError) as e:
                log.info("power plants: the published index is not used this run (%s)", e)
    with _lock:
        if _live is None:       # (a file not had is asked again only at the next run: one source per run)
            _live, _live_id = got, ident
        return _live or None


def identity(live=True):
    """The index in use: "<version>-<build>" of the published one, else "bundled-<16 hex>" (live=False: always the
    bundled one, the building tiles')."""
    if live and _published() is not None:
        return _live_id
    return "bundled-" + DATA_SHA256[:16]


def _src(live):
    return (_published() if live else None) or _load()


def _load():
    """The index's arrays (read-only) or None (missing / damaged / of another hash: no plants, said once)."""
    global _data
    with _lock:
        if _data is None:
            try:
                with open(PATH, "rb") as f:
                    body = f.read()
                digest = hashlib.sha256(body).hexdigest()
                if digest != DATA_SHA256:
                    raise ValueError(f"power_plants.npz differs from its pinned hash ({digest})")
                _data = _read_npz(body)
            except (OSError, ValueError, KeyError) as e:
                log.warning("power plants unavailable: %s", e)
                _data = {}
        return _data or None


def available():
    return _load() is not None


def _box(lat_key, lon_key, la0, lo0, la1, lo1, rank=None, max_n=None, live=False):
    d = _src(live)
    if d is None or not len(d[lat_key]):
        return np.zeros(0, np.int64)
    fast.require(NEED, "pp_box")
    if lo1 - lo0 >= 360.0:
        lo0, lo1 = -180.0, 180.0
    else:                       # (both ends wrapped: lo0 > lo1 is a box across the antimeridian, pp_box's wrap)
        lo0 = (lo0 + 180.0) % 360.0 - 180.0
        lo1 = (lo1 + 180.0) % 360.0 - 180.0
        if lo1 == -180.0 and lo0 > -180.0:
            lo1 = 180.0
    kw = {}
    if rank is not None:
        kw["rank"] = d[rank]
    if max_n is not None:
        kw["max"] = int(max_n)
    got = fast._ef.pp_box(d[lat_key], d[lon_key], int(math.floor(la0 * SCALE)), int(math.floor(lo0 * SCALE)),
                          int(math.ceil(la1 * SCALE)), int(math.ceil(lo1 * SCALE)), **kw)
    return np.asarray(got, np.int64)


def name(i, live=False):
    d = _src(live)
    a, b = int(d["p_name_off"][i]), int(d["p_name_off"][i + 1])
    return bytes(d["names"][a:b]).decode("utf-8", "replace")


def plant(i, live=False):
    """Plant i (of the bundled index, live: of the one in use this run) as a dict: id, lat, lon, fuel (letter), mw
    (None unknown), closed (bool), closedYear, towersGone, osm, radius (m), name."""
    d = _src(live)
    mw = float(d["p_mw"][i])
    return {"id": plant_id(i, live), "lat": int(d["p_lat"][i]) / SCALE, "lon": int(d["p_lon"][i]) / SCALE,
            "fuel": FUELS[int(d["p_fuel"][i])], "mw": None if not math.isfinite(mw) else round(mw),
            "closed": bool(d["p_state"][i]), "closedYear": int(d["p_closed"][i]),
            "towersGone": bool(int(d["p_flags"][i]) & FLAG_TOWERS_GONE),
            "osmArea": bool(int(d["p_flags"][i]) & FLAG_OSM_AREA), "radius": float(d["p_radius"][i]),
            "name": name(i, live)}


def plant_id(i, live=False):
    """A plant's stable id: its OSM element where OSM maps it, else its point (millionths)."""
    d = _src(live)
    osm = int(d["p_osm"][i])
    if osm:
        return "osm:" + "nwr"[int(d["p_osm_type"][i])] + str(osm)
    return f"pp:{int(d['p_lat'][i])}:{int(d['p_lon'][i])}"


def _deg_box(lat, lon, r_m):
    dla = r_m / 110540.0
    dlo = r_m / (111320.0 * max(0.05, dmath.cos(math.radians(min(abs(lat), 89.0)))))
    return lat - dla, lon - dlo, lat + dla, lon + dlo


def _km(lat0, lon0, lat1, lon1):
    r = math.pi / 180
    dla, dlo = (lat1 - lat0) * r, (lon1 - lon0) * r
    # (dmath: the same bits on every platform, test_determinism; x * x for ** 2)
    sa, so = dmath.sin(dla / 2), dmath.sin(dlo / 2)
    h = sa * sa + dmath.cos(lat0 * r) * dmath.cos(lat1 * r) * so * so
    return 2 * 6371.0088 * dmath.asin(min(1.0, math.sqrt(h)))


def map_items(lat, lon, r_km, max_n=MAP_MAX):
    """The map layer's plants within r_km of (lat, lon): the largest max_n (MW; unknown last), each {id, lat, lon,
    name, fuel, mw, closed, closedYear, km}."""
    if _load() is None:
        return []
    r_km = min(max(float(r_km), 0.1), MAP_R_KM_MAX)
    la0, lo0, la1, lo1 = _deg_box(lat, lon, r_km * 1000.0)
    la0, la1 = max(la0, -90.0), min(la1, 90.0)
    idx = _box("p_lat", "p_lon", la0, lo0, la1, lo1, rank="p_mw", max_n=max_n * 4, live=True)
    out = []
    for i in idx.tolist():
        p = plant(i, live=True)
        km = _km(lat, lon, p["lat"], p["lon"])
        if km <= r_km:
            out.append({"id": p["id"], "lat": p["lat"], "lon": p["lon"], "name": p["name"], "fuel": p["fuel"],
                        "mw": p["mw"], "closed": p["closed"], "closedYear": p["closedYear"], "km": round(km, 2)})
        if len(out) >= max_n:
            break
    return out


def structures(la0, lo0, la1, lo1, live=False):
    """The mapped towers and chimneys in the box: [{kind, lat, lon, height (None), diam (None), osm ('w123'), building,
    plant (index or -1)}] (index order; live: of the index in use this run, else the bundled one)."""
    d = _src(live)
    if d is None:
        return []
    out = []
    for i in _box("s_lat", "s_lon", la0, lo0, la1, lo1, live=live).tolist():
        h, dm = float(d["s_height"][i]), float(d["s_diam"][i])
        out.append({"kind": int(d["s_kind"][i]), "lat": int(d["s_lat"][i]) / SCALE, "lon": int(d["s_lon"][i]) / SCALE,
                    "height": h if math.isfinite(h) else None, "diam": dm if math.isfinite(dm) else None,
                    "osm": "nwr"[int(d["s_osm_type"][i])] + str(int(d["s_osm"][i])),
                    "building": bool(d["s_building"][i]), "plant": int(d["s_plant"][i])})
    return out


# --- the building pipeline: mapped chimneys ---------------------------------------------------------------------------
def structures_xy(frame, x0, y0, x1, y1, margin=60.0):
    """The mapped chimneys and cooling towers reaching tile (x0, y0)-(x1, y1) of the anchor frame, for
    buildings.tile_buildings: (records {"w123": (kind, height or None)} of those OSM maps as buildings (Overture has
    their footprints, not what they are: every building tile reads them, the far and skyline tiles too, which read no
    infrastructure layer: Gavin's unmapped-height towers were 6 m blocks past the near tiles, Cattenom's plain 165 m
    drums, in game 2026-11-27), [(x, y, diameter, height or None, key)] of the chimneys no building stands for (OSM's
    nodes and plain ways, drawn from the index)). A plant whose towers were demolished keeps its chimneys."""
    if _load() is None:
        return {}, []
    la, lo, _ = frame.enu_to_geodetic(np.array([x0 - margin, x1 + margin, x0 - margin, x1 + margin], np.float64),
                                      np.array([y0 - margin, y0 - margin, y1 + margin, y1 + margin], np.float64),
                                      np.zeros(4))
    la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
    lo_w, lo_e = float(lo.min()), float(lo.max())
    if lo_e - lo_w > 180.0:     # (a tile across the antimeridian: its east side is the box's start)
        lo_w, lo_e = float(lo[lo > 0].min()), float(lo[lo < 0].max())
    rows = structures(float(la.min()), lo_w, float(la.max()), lo_e)
    records, free = {}, []
    for r in rows:
        if r["kind"] == KIND_COOLING and r["building"] and r["osm"][0] == "w":
            records[r["osm"]] = (KIND_COOLING, r["height"])
    pts = [r for r in rows if r["kind"] == KIND_CHIMNEY]
    if not pts:
        return records, free
    e, n, _ = frame.geodetic_to_enu(np.array([r["lat"] for r in pts]), np.array([r["lon"] for r in pts]), np.zeros(len(pts)))
    for r, x, y in zip(pts, np.asarray(e, np.float64), np.asarray(n, np.float64)):
        if r["building"] and r["osm"][0] == "w":
            records[r["osm"]] = (KIND_CHIMNEY, r["height"])
            continue
        if r["height"] is None and r["plant"] < 0:
            continue            # (a chimney of no plant with no height mapped: a house's, a bakery's; left out)
        d = r["diam"]
        if d is None:
            d = STACK_DEFAULT_D if r["height"] is None else min(max(r["height"] * STACK_D_PER_H, 2.0), 14.0)
        free.append((float(x), float(y), float(d), r["height"], r["osm"]))
    return records, free


# --- the plant stream -------------------------------------------------------------------------------------------------
def kit_eligible(p):
    """Whether a plant gets the generic kit: nothing of it mapped (no OSM area, no mapped towers or chimneys), big
    enough for its fuel (KIT_MIN_MW)."""
    mw = p["mw"] if p["mw"] is not None else 0
    return not p["osmArea"] and p["fuel"] in KIT_FUELS and mw >= KIT_MIN_MW[p["fuel"]]


def kit(p):
    """The generic kit of plant p (a plant() dict): (solids [(shape, x east, y north, z over its ground, yaw deg,
    sx, sy, sz)], sources [(kind, x, y, z mouth, r)], lights [(x, y, z)]) in metres round its point, rotated by the
    site's yaw (earthfast pp_layout; deterministic)."""
    fast.require(NEED, "pp_layout")
    solids, sources, lights, _reach, yaw = fast._ef.pp_layout(fast._ef.pp_seed(p["id"]), p["fuel"],
                                                              float(p["mw"] or 0), bool(p["closed"]),
                                                              bool(p["towersGone"]))
    import dmath
    c, s = dmath.cos(math.radians(yaw)), dmath.sin(math.radians(yaw))

    def rot(x, y):
        return x * c - y * s, x * s + y * c
    out_s = []
    for shape, x, y, z, yw, sx, sy, sz in solids:
        rx, ry = rot(x, y)
        out_s.append((shape, rx, ry, z, (yw + yaw) % 360.0, sx, sy, sz))
    out_src = [(k, *rot(x, y), z, r) for k, x, y, z, r in sources]
    out_l = [(*rot(x, y), z) for x, y, z in lights]
    return out_s, out_src, out_l


def stream_plants(la0, lo0, la1, lo1, owns=None):
    """The plants in the box for the plant stream: [(index, plant dict, [mapped structures of it])], each plant
    once (owns(lat, lon): whether its point is this geotile's)."""
    d = _src(True)
    if d is None:
        return []
    idx = _box("p_lat", "p_lon", la0, lo0, la1, lo1, live=True).tolist()
    out = []
    for i in idx:
        p = plant(i, live=True)
        if owns is not None and not owns(p["lat"], p["lon"]):
            continue
        r = max(p["radius"], 600.0) + 400.0
        b = _deg_box(p["lat"], p["lon"], r)
        st = [s for s in structures(*b, live=True) if s["plant"] == i]
        out.append((i, p, st))
    return out


def plume_source(s, fuel):
    """A mapped structure's plume source (kind, mouth height over its ground, mouth radius[, base radius]) or None (no
    plume: a chimney of a nuclear plant; a gas plant's stack is the plume module's cold-only vapour)."""
    import fast as _f
    kind = s["kind"]
    if kind == KIND_COOLING_CELLS:
        d = s["diam"] or 2 * CELLS_MOUTH_R
        return "cells", (s["height"] or CELLS_H) + 0.5, min(max(d / 2, 6.0), 40.0)
    _f.require(NEED, "pp_structure")
    d = s["diam"]
    if kind == KIND_COOLING:
        got = _f._ef.pp_structure(0, float(d if d is not None else 90.0), 1.0, float(s["height"] or float("nan")))
        if got is None:
            return "cells", (s["height"] or CELLS_H) + 0.5, min(max((d or 28.0) / 2, 6.0), 40.0)
        _k, h, rb, _rt, _zt, rtop = got
        return "tower", h + 1.0, rtop, rb
    if fuel == "N":
        return None
    dd = d if d is not None else (STACK_DEFAULT_D if s["height"] is None else max(s["height"] * STACK_D_PER_H, 2.0))
    got = _f._ef.pp_structure(1, float(min(max(dd, 1.5), 40.0)), 1.0, float(s["height"] or float("nan")))
    if got is None:
        return None
    _k, h, rb, _rt, _zt, rtop = got
    return "stack", h + 1.0, rtop, rb


def geotile_rows(frame, plants, elev):
    """The plant stream's rows for one geotile: [{id, name, fuel, mw, closed, x, y, z (its ground), sources: [{id,
    kind, x, y, z (the mouth), r}], solids: [{shape, x, y, z, yaw, sx, sy, sz}] (the generic kit, frame metres; z the
    ground under each), lights: [[x, y, z]...], stands: [{id, kind, x, y, z, h, r}] (its mapped towers' and
    chimneys' stand-ins for far views)}]. elev(lat_array, lon_array): ground heights (geodetic, metres). Plants whose
    ground is unknown are left out (None: the caller retries)."""
    import geotiles
    out = []
    lat_l, lon_l, tags = [], [], []
    plan = []
    for i, p, st in plants:
        entry = {"p": p, "st": st, "kit": None}
        lat_l.append(p["lat"])
        lon_l.append(p["lon"])
        tags.append(("p", len(plan), None))
        if not st and kit_eligible(p):
            entry["kit"] = kit(p)
        for k, s in enumerate(st):
            lat_l.append(s["lat"])
            lon_l.append(s["lon"])
            tags.append(("s", len(plan), k))
        plan.append(entry)
    if not plan:
        return []
    g = np.asarray(elev(np.array(lat_l, np.float64), np.array(lon_l, np.float64)), np.float64)
    if not np.isfinite(g).all():
        return None
    x, y, z = geotiles.geodetic_to_world(frame, np.array(lat_l), np.array(lon_l), g)
    x, y, z = np.asarray(x, np.float64), np.asarray(y, np.float64), np.asarray(z, np.float64)
    at = {}
    for j, t in enumerate(tags):
        at[t] = (float(x[j]), float(y[j]), float(z[j]))
    for pi, entry in enumerate(plan):
        p = entry["p"]
        px, py, pz = at[("p", pi, None)]
        row = {"id": p["id"], "name": p["name"], "fuel": p["fuel"], "mw": p["mw"], "closed": p["closed"],
               "x": round(px, 2), "y": round(py, 2), "z": round(pz, 2), "sources": [], "solids": [], "lights": [],
               "stands": []}
        for k, s in enumerate(entry["st"]):
            sx, sy, sz = at[("s", pi, k)]
            if p["towersGone"] and s["kind"] != KIND_CHIMNEY:
                continue
            src = plume_source(s, p["fuel"])
            sid = "osm:" + s["osm"]
            if src is not None and not p["closed"]:
                kind, mh, r = src[:3]
                row["sources"].append({"id": sid, "kind": kind, "x": round(sx, 2), "y": round(sy, 2),
                                       "z": round(sz + mh, 2), "r": round(r, 2), "h": round(mh, 2)})
            if src is not None and src[0] in ("tower", "stack"):
                row["stands"].append({"id": sid, "kind": src[0], "x": round(sx, 2), "y": round(sy, 2),
                                      "z": round(sz, 2), "h": round(src[1] - 1.0, 2), "r": round(src[3], 2)})
        if entry["kit"] is not None:
            solids, sources, lights = entry["kit"]
            # (the kit's pieces on the plant's own ground: its point's height; the shapes reach 60 m under it)
            for shape, kx, ky, kz, yaw, a, b, c in solids:
                row["solids"].append({"shape": shape, "x": round(px + kx, 2), "y": round(py + ky, 2),
                                      "z": round(pz + kz, 2), "yaw": round(yaw, 2), "sx": round(a, 4),
                                      "sy": round(b, 4), "sz": round(c, 4)})
            for n_, (kind, kx, ky, kz, r) in enumerate(sources):
                row["sources"].append({"id": f"{p['id']}:k{n_}", "kind": kind, "x": round(px + kx, 2),
                                       "y": round(py + ky, 2), "z": round(pz + kz, 2), "r": round(r, 2),
                                       "h": round(kz, 2)})
            row["lights"] = [[round(px + lx, 2), round(py + ly, 2), round(pz + lz, 2)] for lx, ly, lz in lights]
        out.append(row)
    return out
