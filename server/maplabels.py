"""The 3D map's labels (mod map3d.lua; the user, 2026-11-07: "handle labels similar how modern map apps like Apple Maps
dose it. As you zoom in more and more info appears and try to make it as clean as this").

Every label carries the web-map zoom it starts at (min zoom) and stops at (max zoom) and a rank (lower first): the
map screen (EarthMap3d.vue) shows those its zoom allows, the most important first, none overlapping, fading in and out.
Sources, by zoom:
  world   continents, oceans and seas, countries, states and provinces, cities, mountain ranges and deserts from
          Natural Earth (server/data/world_labels.json.gz, tools/build_world_labels.py; public domain): its own
          min / max label zooms;
  towns   Overture's localities round the view (placenames.labels), from zoom ~9; a town Natural Earth has already
          (the same name within TOWN_SAME_M) is left out;
  streets the named roads of the map cells round the view (zoom STREET_MIN_Z+): points along each every few hundred
          metres with the road's bearing (earthfast.polyline_label_points), names shortened and in capitals as map
          apps write them on the photo ("E FAYETTE ST");
  places  Overture places of a few kinds people look for (food, shops, hotels, sights, parks, schools, hospitals,
          stations), from zoom POI_MIN_Z: the surer and the more notable first.
Rows: [kind, text, lat, lon, min zoom, max zoom, rank, extra, bearing]."""
import gzip
import json
import os
import re
import threading

import numpy as np

import fast
import mapcells

WORLD_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "world_labels.json.gz")
fast.require(726, "3D map labels")
if getattr(fast._ef, "MAP_LABELS_ABI", None) != 1:
    raise fast.NativeMissing("3D map labels need MAP_LABELS_ABI 1: " + fast.REBUILD)
_api = fast._ef.MapLabels

WORLD_RADIUS_MAX_M = _api.WORLD_RADIUS_MAX_M
TOWN_SAME_M = _api.TOWN_SAME_M
TOWN_MIN_Z_DEFAULT = _api.TOWN_MIN_Z_DEFAULT
STREET_MIN_Z = _api.STREET_MIN_Z
STREET_RADIUS_M = _api.STREET_RADIUS_M
POI_MIN_Z = _api.POI_MIN_Z
POI_RADIUS_M = _api.POI_RADIUS_M
POI_MAX = _api.POI_MAX
POI_MIN_CONFIDENCE = _api.POI_MIN_CONFIDENCE
HOOD_MIN_Z = _api.HOOD_MIN_Z
HOOD_RADIUS_M = _api.HOOD_RADIUS_M
(TOWN_MIN_Z, STREET_CLASS_Z, STREET_CLASS_RANK, HOOD_Z, HOOD_RANK,
 POI_EXACT, POI_SUFFIX, POI_GROUP_RANK) = _api.tables()
HOOD_SKIP = re.compile(r"\b(association|homeowners|hoa|condominium|condo|council|improvement)\b", re.I)


_world = None
_world_lock = threading.Lock()


def world():
    """Natural Earth's labels as arrays (loaded once)."""
    global _world
    with _world_lock:
        if _world is None:
            with gzip.open(WORLD_FILE, "rt", encoding="utf-8") as fh:
                rows = json.load(fh)["rows"]
            _world = {"rows": rows, "lat": np.array([r[2] for r in rows], np.float64),
                      "lon": np.array([r[3] for r in rows], np.float64),
                      "minz": np.array([r[4] for r in rows], np.float64),
                      "maxz": np.array([r[5] for r in rows], np.float64)}
        return _world


def _dist_m(lat, lon, lats, lons):
    return _api.distances(lat, lon, np.asarray(lats, np.float64), np.asarray(lons, np.float64))


def world_labels(lat, lon, zoom, radius_m):
    return _api.world(world(), lat, lon, zoom, float(radius_m))


CAPS_KINDS = frozenset(("continent", "country", "state", "land", "district"))     # drawn in capitals, as streets are


def written(rows):
    """Label rows with the texts of CAPS_KINDS in capitals (changed in place; streets come so from street_text)."""
    for r in rows:
        if r[0] in CAPS_KINDS:
            r[1] = capitals(r[1])
    return rows


def town_labels(towns, world_rows):
    return _api.towns(towns, world_rows)


clean = _api.clean
capitals = _api.capitals        # (map_labels.rs: NFC, Georgian as it is written)
street_text = _api.street_text
street_spacing = _api.street_spacing
poi_group = _api.poi_group


def street_labels(cells, lat, lon, zoom, radius_m=STREET_RADIUS_M):
    return _api.streets(cells, lat, lon, zoom, radius_m)


def hood_labels(cells, lat, lon, radius_m=HOOD_RADIUS_M):
    return _api.hoods(cells, lat, lon, radius_m, HOOD_SKIP.search)


def poi_labels(cells, lat, lon, radius_m=POI_RADIUS_M, limit=POI_MAX):
    return _api.pois(cells, lat, lon, radius_m, limit)


def near_cells(lat, lon, radius_m):
    """The map cells within radius_m of (lat, lon), used by the 3D map and modding API."""
    return mapcells.cells_for_bbox(*_api.bounds(lat, lon, radius_m))
