"""City packs' buildings (opt-in: BNE_CITY_PACKS=<pack ids>; off by default).

A city pack is a folder of tables, server/data/citypacks/<id>/ (pack.json: its id, name, materials and the choices the
kernel reads; then its area, zones, rules, archetypes, facade-sheet atlas and what else it knows, see
native/earthfast/src/citypack/tables.rs; NOTICE.md: their sources and licences). Inside an enabled pack's area a
footprint gets one of the pack's archetypes (its zone, floors, area, class, use and facade material, the hand-drawn
neighbourhoods, parks, known stores, open heights) and its walls and roof are drawn from the archetype's facade sheets,
one quad per wall floor. All of it is the kernel's (native/earthfast/src/citypack, earthfast.citypack_*); here only the
switch, the packs' identity for the cache keys, and the glue to plan() and build(). Off, or outside every enabled
pack's area, nothing changes.

The switch: BNE_CITY_PACKS lists pack ids, separated by commas (or semicolons), case ignored: "a,b" turns on packs a and
b. A pack id is its folder's name: lowercase letters, digits and underscores; "off", "0", "false" and "no" are not ids
(they mean none). Where enabled packs' areas overlap, the pack listed first wins. An enabled pack is loaded and checked
when this module is imported (the server's start): a missing or broken pack stops the server with an error naming the
pack and the file. A pack that is shipped but not enabled is never loaded; a broken pack.json there is only reported.

A long footprint cut into pieces by its ground (buildings.ground_pieces) gets one design, from the whole of it
(whole). Where road clearance changes a building, its design follows (cleared).

Left to the stock generator: landmarks, building parts, steeples, decks, ships, open roofs (canopies) and footprints
split round a road's passage. Not drawn yet: shop signs, front walls and night windows.
"""
from functools import lru_cache
import hashlib
import json
import math
import os
import re
import sys

import numpy as np

import dmath
import fast

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "citypacks")
KERNEL = 700
VERSION = "citypack-v1"
RESERVED = frozenset({"off", "0", "false", "no"})
ID = re.compile(r"[a-z0-9_]+")
# one data file and all of a pack's, so a damaged or oversized pack stops with an error instead of filling memory (the
# first pack: 1.6 MB and 3.3 MB; what a .gz expands to and the rows are the kernel's to bound, tables.rs Limits)
MAX_FILE_BYTES = 8 << 20
MAX_PACK_BYTES = 32 << 20


def _ids(value):
    """The pack ids a BNE_CITY_PACKS value names, in its order, without repeats ("", "off", "0", "false", "no": none)."""
    ids = [p.strip() for p in (value or "").lower().replace(";", ",").split(",")]
    return tuple(dict.fromkeys(p for p in ids if p and p not in RESERVED))


def _where(pack, name):
    return f"server/data/citypacks/{pack}/{name}"


def _files(d):
    """The data files under d, as (path relative to d with '/', absolute path), sorted; dotfiles, dot folders and the
    NOTICE (documentation, not data: *.md) left out. A symlink or junction, a folder named as a table, or anything that
    is not a regular file raises, its message starting with the relative path: nothing outside d is a pack's data."""
    real = os.path.realpath(d)
    out = []
    for dp, dn, fn in os.walk(d):
        dn[:] = sorted(x for x in dn if not x.startswith("."))
        for name in dn + [x for x in fn if not x.startswith(".") and not x.endswith(".md")]:
            p = os.path.join(dp, name)
            rel = os.path.relpath(p, d).replace(os.sep, "/")
            if os.path.normcase(os.path.realpath(p)) != os.path.normcase(os.path.join(real, rel)):
                raise ValueError(f"{rel}: a link, not a file or folder of the pack's own")
            if name in dn:
                if name.endswith((".json", ".json.gz")):
                    raise ValueError(f"{rel}: a folder, not a file")
            elif not os.path.isfile(p):
                raise ValueError(f"{rel}: not a regular file")
            else:
                out.append((rel, p))
    return sorted(out)


def _read(path, rel):
    """The file's bytes, MAX_FILE_BYTES at most; an error starts with rel."""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_FILE_BYTES + 1)
    except OSError as e:
        raise ValueError(f"{rel}: {e.strerror}") from e
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"{rel}: over {MAX_FILE_BYTES} bytes")
    return data


@lru_cache(maxsize=None)
def _snapshot(pack):
    """{relative path: bytes} of an enabled pack's data files (_files), in path order, read once a process: data_key
    hashes these bytes and the loaders parse these, so the key is always of the tables in use."""
    out, total = {}, 0
    try:
        for rel, p in _files(os.path.join(ROOT, pack)):
            out[rel] = _read(p, rel)
            total += len(out[rel])
            if total > MAX_PACK_BYTES:
                raise ValueError(f"{rel}: the pack's data files are over {MAX_PACK_BYTES} bytes together")
        return out
    except ValueError as e:
        raise ValueError(_where(pack, e)) from e


def _manifest(pack):
    """pack.json of a pack, its id checked against the folder's name."""
    files = _snapshot(pack) if pack in PACKS else None       # (a pack not enabled: pack.json alone is read)
    try:
        m = json.loads(files["pack.json"] if files else _read(os.path.join(ROOT, pack, "pack.json"), "pack.json"))
    except ValueError as e:
        raise ValueError(f"{_where(pack, 'pack.json')}: {e}") from e
    if not isinstance(m, dict) or m.get("id") != pack:
        raise ValueError(f"{_where(pack, 'pack.json')}: id {m.get('id') if isinstance(m, dict) else None!r}, not {pack!r}")
    if not isinstance(m.get("materials"), list) or not all(isinstance(x, str) for x in m["materials"]):
        raise ValueError(f"{_where(pack, 'pack.json')}: materials is not a list of names")
    return m


# every pack shipped: a folder named as an id, with a pack.json; in id order
AVAILABLE = tuple(sorted(p for p in os.listdir(ROOT) if ID.fullmatch(p) and p not in RESERVED
                         and os.path.isfile(os.path.join(ROOT, p, "pack.json")))) if os.path.isdir(ROOT) else ()
PACKS = _ids(os.environ.get("BNE_CITY_PACKS", ""))
if set(PACKS) - set(AVAILABLE):
    raise ValueError(f"BNE_CITY_PACKS names {sorted(set(PACKS) - set(AVAILABLE))}: no such pack in "
                     f"server/data/citypacks (there are {list(AVAILABLE)})")
ON = bool(PACKS)


def _materials():
    """Every material the shipped packs' buildings can name, pack by pack in id order. The list does not depend on the
    switch (it is appended to buildings.MATERIALS whether a pack is on or not), so no material index moves when a pack
    is turned on or off; it changes only when the shipped packs change, and data_key() holds it. A broken pack.json:
    an error when the pack is enabled, else the pack is left out and reported."""
    out = []
    for p in AVAILABLE:
        try:
            out += _manifest(p)["materials"]
        except ValueError as e:
            if p in PACKS:
                raise ValueError(f"city pack {p!r}: {e}") from e
            print(f"citypackbuildings: pack {p!r} left out (not enabled): {e}", file=sys.stderr)
    return tuple(out)


# each pack's mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/citypacks/<id>/main.materials.json defines them
MATERIALS = _materials()


def enabled_materials():
    """The materials of the enabled packs only (prewarm.materials: with every pack off, the prewarm shape is dev's)."""
    return tuple(m for p in PACKS for m in _manifest(p)["materials"])


@lru_cache(maxsize=1)
def data_key():
    """The enabled packs' identity (revisit.code_key, when ON): VERSION, their ids, the material list (MATERIALS) and
    a hash of every data file of their folders (_snapshot)."""
    h = hashlib.sha256(VERSION.encode())
    h.update("\0".join(MATERIALS).encode() + b"\1")
    for pack in PACKS:
        h.update(pack.encode() + b"\0")
        for rel, data in _snapshot(pack).items():
            h.update(rel.encode() + b"\0" + data)
    return VERSION + ":" + ",".join(PACKS) + ":" + h.hexdigest()[:16]


def _rings(g):
    return g["coordinates"] if g["type"] == "Polygon" else [r for poly in g["coordinates"] for r in poly]


@lru_cache(maxsize=None)
def _box(pack):
    """(lon0, lat0, lon1, lat1) of the pack's area outline (area.json; an altitude after a position is ignored): the
    cheap test before the kernel's."""
    files = _snapshot(pack)
    try:
        xy = np.array([p[:2] for ft in json.loads(files["area.json"])["features"] for ring in _rings(ft["geometry"])
                       for p in ring], np.float64)
        if xy.ndim != 2 or len(xy) < 3 or not np.isfinite(xy).all():
            raise ValueError("no polygon, or a position that is not two numbers")
    except (ValueError, KeyError, TypeError, IndexError) as e:
        raise ValueError(f"city pack {pack!r}: {_where(pack, 'area.json')}: {e}") from e
    return (*xy.min(0), *xy.max(0))


@lru_cache(maxsize=None)
def _kernel(pack):
    """The native module with the pack's tables loaded and checked (a broken pack raises, naming the file)."""
    fast.require(KERNEL, "city packs' buildings (BNE_CITY_PACKS)")
    fast._ef.citypack_load(pack, _snapshot(pack))
    return fast._ef


for _p in PACKS:                    # (an enabled pack is read and checked at the server's start, not on a footprint)
    _box(_p)
    _kernel(_p)


def pack_at(lat, lon):
    """The first enabled pack (in BNE_CITY_PACKS' order) whose area holds (lat, lon), or None (always None when off)."""
    for pack in PACKS:
        x0, y0, x1, y1 = _box(pack)
        if x0 <= lon <= x1 and y0 <= lat <= y1 and _kernel(pack).citypack_in_area(pack, float(lat), float(lon)):
            return pack
    return None


def credited_near(_cache_dir, lat, lon, near_m):
    """Is an enabled pack with Open Buildings floors (open_heights.json.gz) within near_m of lat, lon, by its area's
    box (credits.feature_ids)? Always False when off."""
    dlat = near_m / 110540.0
    dlon = near_m / (111320.0 * max(0.05, float(dmath.cos(math.radians(lat)))))
    for pack in PACKS:
        if "open_heights.json.gz" in _snapshot(pack):
            x0, y0, x1, y1 = _box(pack)
            if x0 - dlon <= lon <= x1 + dlon and y0 - dlat <= lat <= y1 + dlat:
                return True
    return False


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if np.isfinite(f) and f > 0 else None


def whole(attrs, frame, e, n):
    """attrs of a long footprint cut into ground pieces, with what adapt() classifies every piece from: the whole
    outline (from its first corner), then its centre's lat, lon. e, n: the outline in the frame, not a tile's."""
    import buildings as b
    ring = b.clean_ring(np.stack([e, n], 1))
    lat, lon, _ = frame.enu_to_geodetic(ring[:, 0], ring[:, 1], np.zeros(len(ring)))
    return dict(attrs, _citypack_whole=(ring - ring[0], float(np.mean(lat)), float(np.mean(lon))))


def adapt(spec, attrs):
    """spec with spec.citypack (the pack id and the kernel's Design, JSON) and the walls, roof and height it gives, where
    the footprint is a pack's (plan() stamped _citypack = (pack, lat, lon) on it), else spec as it was."""
    at = attrs.get("_citypack")
    # (left to the stock generator: France's houses, steeples, parking decks, portals and ships, landmarks, parts off
    # the ground, and blocks round a courtyard: tile_buildings gives those their holes after plan(), which the kernel
    # does not draw)
    import buildings as b
    if at is None or spec.cls in b.CANOPY_CLASSES or spec.fr_house or spec.steeple or spec.deck \
            or attrs.get("portal") or attrs.get("ship") or attrs.get("landmark") or attrs.get("_holes") \
            or (_num(attrs.get("min_height")) or 0.0) > 0.5:
        return spec
    pack, lat, lon = at
    cut = attrs.get("_citypack_whole")      # (a ground piece: classified as the whole footprint, flat-roofed)
    floors, height = _num(attrs.get("num_floors")), _num(attrs.get("height"))
    rgb = b.parse_color(attrs.get("facade_color"))
    got = _kernel(pack).citypack_classify(pack, json.dumps({
        "ring": (cut[0] if cut else np.asarray(spec.ring, np.float64)[:, :2]).tolist(),
        "lat": float(lat), "lon": float(lon),
        "seed": float(spec.seed), "cls": str(attrs.get("class") or "").lower(), "name": str(attrs.get("name") or ""),
        "facade_material": str(attrs.get("facade_material") or ""),
        "floors": int(floors) if floors else None, "height": height,
        "year": b._year_of(attrs.get("_year") or attrs.get("_osm_year")),
        "facade_rgb": list(rgb) if rgb else None,
        "roof_shape": "flat" if cut else str(attrs.get("roof_shape") or "").lower()}))
    if got is None:
        return spec
    design, h = got
    spec.citypack = (pack, design)
    d = json.loads(design)
    spec.floors, spec.height, spec.floor_h = d["floors"], h, h / d["floors"]
    spec.roof, spec.pitch = d["roof"], d["pitch"] if d["roof"] != "flat" else spec.pitch
    spec.facade = spec.wall = b.custom_look(d["wall"][0], tuple(d["wall"][1]))
    spec.roof_mat = b.custom_look(d["roof_look"][0], tuple(d["roof_look"][1]))
    spec.band, spec.plain, spec.porch, spec.stoop, spec.shop, spec.sign = None, True, False, None, False, None
    # (the kernel draws the roof and the windows: none of the stock roof's skeleton, heightfield or mapped roof height)
    spec.skel, spec.skel_cap, spec.hf, spec.roof_h, spec.windows = None, None, False, None, False
    return spec


def cleared(spec):
    """Road clearance changed spec's ring, height or roof (buildings._clear_roads, _spec_copy): its design follows,
    with nothing standing out from the walls (balconies and cornices would hang over the carriageway)."""
    if not spec.citypack:
        return
    pack, design = spec.citypack
    d = json.loads(design)
    d["balcony"] = d["cornice"] = 0.0
    span = (spec.min_h or 0.0) > 0.5
    if abs(d["ground_h"] + (d["floors"] - 1) * d["floor_h"] - spec.height) > 1e-6:
        floors = max(1, round(spec.height / d["floor_h"]))
        d["floors"], d["ground_h"], d["floor_h"] = floors, spec.height / floors, spec.height / floors
        if not span:                        # (a piece under the span: it ends where the span starts)
            d["parapet"], d["setback_top"] = 0.0, 0
    if span:
        d["ground_band"] = d["upper_band"]  # (no doors or shopfronts over the road)
    if spec.roof == "flat" and d["roof"] != "flat":
        d["roof"], d["pitch"] = "flat", 0.0
        flat = _manifest(pack).get("flat_roof")
        if flat and d["roof_look"][0] in flat["instead_of"]:
            d["roof_look"] = flat["look"]
    spec.floors, spec.floor_h = d["floors"], spec.height / d["floors"]
    spec.citypack = (pack, json.dumps(d))


def draw(m, spec, gmin, gmax, mats, lite=False, collision=False):
    """spec's building (adapt) on m as the kernel draws it: the same quad / tri / poly calls, replayed in order."""
    import buildings as b
    pack, design = spec.citypack
    d = json.loads(design)
    if spec.street:                 # (doors(): the footprint's walls facing a street near them)
        d["extras"]["fronts"] = [int(e) for e in spec.street]
    mh = float(spec.min_h or 0.0)           # (over a road: from there up, as build()'s stock walls)
    base = float(b.base_z(spec, gmin, gmax)) + mh
    bottom = base if mh > 0.5 else gmin - (b.FOUNDATION_M if collision else b.SKIRT_LITE_M if lite else b.SKIRT_M)
    lod = "collision" if collision else "lite" if lite else "full"
    looks, ops, P, UV = _kernel(pack).citypack_draw(pack, json.dumps(d),
                                                    np.asarray(spec.ring, np.float64)[:, :2].ravel().tolist(),
                                                    base, float(bottom), lod)
    tok = [mats[b.custom_look(name, (r, g, bl))] for name, r, g, bl in looks]
    i = 0
    for k in range(0, len(ops), 3):
        kind, n, lk = ops[k:k + 3]
        pts = [tuple(P[3 * j:3 * j + 3]) for j in range(i, i + n)]
        uv = [tuple(UV[2 * j:2 * j + 2]) for j in range(i, i + n)]
        if kind == 0:
            m.quad(*pts, *uv, tok[lk])
        elif kind == 1:
            m.tri(*pts, *uv, tok[lk])
        else:
            m.poly(pts, uv, tok[lk])
        i += n
    if mh > 0.5:                            # its underside (the kernel draws none)
        b._bld.bld_lid(m, np.asarray(b.drawn_ring(spec), np.float64), base, None, True, mats[spec.facade])
