"""Two layers of the 2D world map (EarthMap.vue; GitHub #2236): the shops and other places round the view, and the
border of the city or town at its middle; and the names of the streets on the game's minimap (minimapview.lua, #1464).

  places  the 3D map's own places (maplabels.poi_labels: food, shops, hotels, sights, parks, schools, hospitals,
          stations; the surer and the more notable first), without the gas stations and chargers, which are a layer of
          their own (stationindex.py);
  border  Overture's division areas (mapdata layer "town_areas", the town signs'): of the areas round the point, the
          one named as a town there, else the smallest locality. A big city can have no locality of its own (Munich is
          a county, its districts are the localities), and most counties are no towns (Baltimore County): a county
          counts only when a town has its name. A county's outline is kept to ~200 m (overture.SIMPLIFY_DEG);
  streets the 3D map's names of the streets round the car (maplabels.street_labels).

All read map cells as background jobs, as the 3D map's labels do: what is missing is asked for and the answer says
"partial", so the map asks again. A download that is allowed is waited for here (worker thread): earthd answers "partial"
itself after ANSWER_S and lets it go on."""
import math

import numpy as np

import dmath
import dnp
import maplabels
import netfetch
import revisit
import townentry

PLACES_MIN_Z = maplabels.POI_MIN_Z      # the view's zoom from which places are read (EarthMap.vue: mapshops.js ICON_Z)
PLACES_RADIUS_M = maplabels.POI_RADIUS_M
TOWNS_RADIUS_M = 30000.0                # towns whose names a county may have
TOWN_NEAR_M = 6000.0                    # and the small ones close by, which a dense area's list of the largest leaves out
LAYERS = ("places", "border", "streets")
ANSWER_S = 6.0                          # an ask is answered within this, "partial" where its data is still loading
RING_POINTS_MAX = 1500                  # points sent of an outline's ring at most: ~a point a pixel on the screen
RINGS_MAX = 60                          # rings sent at most, the longest first (a city's islets) ...
POINTS_MAX = 12000                      # ... and points of all of them (the longest ring always)
AREA_KINDS = ("locality", "localadmin", "county")


def places(cells, lat, lon, radius_m):
    """[[name, lat, lon, min zoom, rank, group], ...] of the places in cells (Features of the places layer)."""
    rows = maplabels.poi_labels(cells, lat, lon, max(100.0, min(float(radius_m), PLACES_RADIUS_M)))
    return [[r[1], r[2], r[3], r[4], r[6], r[7]] for r in rows if r[7] != "fuel"]


def streets(cells, lat, lon, zoom, radius_m):
    """[[name, lat, lon, rank, bearing], ...] of the named streets in cells (Features of the roads layer)."""
    return [[r[1], r[2], r[3], r[6], r[8]] for r in maplabels.street_labels(cells, lat, lon, zoom, radius_m)]


def _size(rings):
    """A polygon's area (its outer ring less its holes; degrees squared, longitudes shrunk by the latitude)."""
    out = 0.0
    for k, r in enumerate(rings):
        x, y = r[:, 0] - r[0, 0], r[:, 1] - r[0, 1]
        a = abs(float(dnp.dot(x, np.roll(y, -1)) - dnp.dot(y, np.roll(x, -1)))) / 2.0
        out += a if k == 0 else -a
    return max(0.0, out) * max(0.05, dmath.cos(math.radians(float(rings[0][0, 1]))))


def pick_border(feats, towns, lat, lon):
    """(name, parts, kind) of the city or town at (lat, lon), or None: feats a town_areas cell's Features, towns the names of
    the towns round it; parts: polygons, each its rings (lon, lat), outer first. Pure."""
    if feats is None or not len(feats):
        return None
    names = {" ".join(str(t).split()).casefold() for t in towns}
    here = np.array([[float(lon), float(lat)]])
    best = None
    for i in range(len(feats)):
        sub = str(feats.attrs["subtype"][i])
        name = " ".join(str(feats.attrs["name"][i]).split())
        named = name.casefold() in names
        if sub not in AREA_KINDS or not name or not (named or sub == "locality"):
            continue
        parts = [[np.asarray(r, np.float64) for r in rings if len(r) >= 3] for rings in feats.parts(i)]
        parts = [p for p in parts if p]
        if not parts or not townentry.inside(parts, here)[0]:
            continue
        # (a town's own locality ahead of the county of its name: the whole outline, not the coarser one)
        key = (not named, AREA_KINDS.index(sub), sum(_size(p) for p in parts), str(feats.ids[i]))
        if best is None or key < best[0]:
            best = (key, name, parts, sub)
    return None if best is None else best[1:]


def rings_out(parts):
    """The rings to draw, [[lon, lat, lon, lat, ...], ...]: the longest RINGS_MAX, each thinned to RING_POINTS_MAX
    points (its first and last kept: a closed ring stays closed). Pure."""
    rings = sorted((r for p in parts for r in p), key=len, reverse=True)[:RINGS_MAX]
    out, n = [], 0
    for r in rings:
        if len(r) > RING_POINTS_MAX:
            r = r[np.unique(np.linspace(0, len(r) - 1, RING_POINTS_MAX).round().astype(np.int64))]
        n += len(r)
        if out and n > POINTS_MAX:
            break
        out.append([round(float(v), 5) for v in np.asarray(r).ravel()])
    return out


class Superseded(Exception):
    """The map asked again meanwhile: nobody waits for this answer."""


def _cells(md, keys, layer, stale):
    """(that layer of the cells that are there, whether some are missing): those are asked for as background jobs. One
    that failed (a timeout, no network) is missing too: the others are shown, and the next ask tries it again."""
    out, partial = [], False
    for k in keys:
        if stale():
            raise Superseded
        try:
            out.append(md.cell(k, layers=(layer,), kind="background").layers.get(layer))
        except netfetch.FetchError:
            partial = True
    return out, partial


def _rows(md, layer, lat, lon, r, stale, sofar, make):
    """{"rows": make(cells), "partial"} of the cells within r metres; those already here first, and their rows said to
    sofar() before one that is missing is waited for."""
    keys = maplabels.near_cells(lat, lon, r)
    here = [k for k in keys if md.has(k, layer)]
    rest = [k for k in keys if k not in here]
    cells, partial = _cells(md, here, layer, stale)
    if rest:
        if cells:
            sofar({"rows": make(cells), "partial": True})
        more, late = _cells(md, rest, layer, stale)
        cells, partial = cells + more, partial or late
    return {"rows": make(cells), "partial": partial}


def query(md, names, what, lat, lon, zoom, r_km, stale=lambda: False, sofar=lambda out: None):
    """answer(), in a build scope of its own: what it finds missing is no world build's gap (revisit.fault).
    stale(): has a newer ask come? Then Superseded, before the next cell. sofar(answer): what can be said meanwhile."""
    with revisit.scope():
        return answer(md, names, what, lat, lon, zoom, r_km, stale, sofar)


def answer(md, names, what, lat, lon, zoom, r_km, stale, sofar):
    """The answer's fields for one ask (worker thread): what "places" or "streets" -> {"rows", "partial"}; "border" -> {"name",
    "kind", "rings", "partial"} (kind: its subtype; name "" and no rings where there is no town). md: mapdata.MapData; names: placenames.PlaceNames."""
    lat, lon, zoom = float(lat), float(lon), float(zoom)
    if not (math.isfinite(lat) and math.isfinite(lon) and math.isfinite(zoom) and abs(lat) <= 90.0):
        raise ValueError("not a place")
    if what in ("places", "streets"):
        if md is None or zoom < PLACES_MIN_Z:
            return {"rows": [], "partial": False}
        r = max(0.1, min(float(r_km), PLACES_RADIUS_M / 1000.0)) * 1000.0
        if what == "streets":
            return _rows(md, "roads", lat, lon, r, stale, sofar, lambda c: streets(c, lat, lon, zoom, r))
        return _rows(md, "places", lat, lon, r, stale, sofar, lambda c: places(c, lat, lon, r))
    if what != "border":
        raise ValueError("unknown layer")
    none = {"name": "", "kind": "", "rings": [], "partial": False}
    if md is None:
        return none
    cells, partial = _cells(md, maplabels.near_cells(lat, lon, 1.0)[:1], "town_areas", stale)
    if partial:
        return {**none, "partial": True}
    try:
        towns = {t[0] for r in (TOWNS_RADIUS_M, TOWN_NEAR_M) for t in names.labels(lat, lon, r, fetch=True)}
    except netfetch.FetchError:
        return {**none, "partial": True}
    got = pick_border(cells[0], towns, lat, lon)
    return {"name": got[0], "kind": got[2], "rings": rings_out(got[1]), "partial": False} if got else none
