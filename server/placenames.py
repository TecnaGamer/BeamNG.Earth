"""The status bar's town, state and country, from map data we download ourselves (no outside geocoder).

Until 1.7.3 the bar asked Photon's reverse geocoding (photon.komoot.io) every time the player crossed a ~1 km cell,
for every player; komoot then answered the app's requests with HTTP 403 (GitHub #602). The user, 2026-11-03: the
town, state and country must come from local data; the map's address search keeps Photon (geocode.py).

Data: Overture Maps' divisions theme (overture.LAYERS "divisions", "division_areas"), read like the other map layers
(range reads of the release's GeoParquet through netfetch, no geometry column: only the bboxes):
  towns  the locality / localadmin divisions' points (the bbox centre), with class (megacity, city, town, village,
         hamlet; none for a city's districts), population, country (ISO 3166-1) and region (ISO 3166-2) codes, and
         their names: primary (the local one) and names.common in overture.DIVISION_LANGS;
  areas  the countries', dependencies' and regions' rows of division_area (codes, names, bbox), so a state's or
         country's name is known however far its own point lies.
Both per Web-Mercator cell at ZOOM (9: ~78 km at the equator, ~60 km at 40 N; coarser towards the poles, zoom_at):
one fetch covers a region, kept on disk forever (a release is immutable; PLACES_FORMAT in the path: bump it when the
stored arrays or the layers' queries change). Fetched as kind "background" (netfetch: only while Overture's hosts have tokens to spare, never
ahead of a road, building or terrain request; a Deferred fetch is asked again later, earthd where()).

Lookup (pick(), pure): the place is the town with the smallest distance / reach, where reach grows with its
population (REACH_*: a city's reach covers its districts and the hamlets beside it, a hamlet's ~1.5 km), among the
classed towns first (a locality without a class is a city's district in Overture, e.g. Köln's "Nippes": only when no
classed town reaches), ties by id; none within reach: no place. Region and country by the chosen town's codes (none
chosen: the region / country whose bbox holds the point, the nearest town's codes deciding between overlapping
boxes; no town in the cells read: nothing, the open sea). Names in geocode.lang_for(country)'s language where Overture has it, else the primary name.
"""
import json
import logging
import os
import threading
from collections import OrderedDict

import numpy as np
import fast

import geocode
import mapcells
import overture
import staging

log = logging.getLogger("earthd.placenames")

fast.require(726, "local place names")
if getattr(fast._ef, "PLACE_NAMES_ABI", None) != 1:
    raise fast.NativeMissing("local place names need PLACE_NAMES_ABI 1: " + fast.REBUILD)
_api = fast._ef.PlaceNames

PLACES_FORMAT = 2               # the cell files' format (bump when what a cell holds or how it is read changes); 2: borders
ZOOM = _api.ZOOM                        # the cells' Web-Mercator zoom up to 60 degrees of latitude (zoom_at)
SEARCH_M = 25000.0              # towns this far around the player are read (the cells under that box)
MEM_CELLS = 64                  # decoded cells kept in memory
LABELS_MAX = 400                # the 3D map's labels: towns per answer (labels())
LABELS_RADIUS_MAX_M = _api.LABELS_RADIUS_MAX_M  # ... and the farthest box asked (a few dozen cells at most)
# reach of a town (km) = clamp(REACH_K * REACH_R_KM * (population / 1000) ** REACH_EXP, REACH_MIN_KM, REACH_MAX_KM):
# REACH_R_KM * (pop / 1000) ** 0.4 is about a town's equivalent radius (Baltimore 585k: 8.7 km, its 238 km2;
# Köln 1.07 M: 11 km, 405 km2; Leverkusen 163k: 5.2 km, 79 km2), REACH_K = 2: its edge with the outskirts
REACH_R_KM, REACH_EXP, REACH_K = _api.REACH_R_KM, _api.REACH_EXP, _api.REACH_K
REACH_MIN_KM, REACH_MAX_KM = _api.REACH_MIN_KM, _api.REACH_MAX_KM
CLASS_POP = _api.class_pop()
UNCLASSED_POP = _api.UNCLASSED_POP
M_PER_DEG = _api.M_PER_DEG
TOWN_COLS = ("subtype", "class", "country", "region", "name") + tuple(f"name_{lang}" for lang in overture.DIVISION_LANGS)
AREA_COLS = ("subtype", "country", "region", "division_id", "name") + tuple(
    f"name_{lang}" for lang in overture.DIVISION_LANGS)
EMPTY = {"place": "", "region": "", "country": ""}
BORDER_MARGIN_DEG = _api.BORDER_MARGIN_DEG


def zoom_at(lat):
    """Coarser cells near the poles keep the physical lookup area manageable."""
    return _api.zoom_at(float(lat), mapcells.MAX_LAT)


def cells_for(lat, lon, search_m=SEARCH_M, z=None):
    """Map cells covering the lookup box, including both sides of the antimeridian."""
    south, west, north, east, zoom = _api.box_for(float(lat), float(lon), search_m, mapcells.MAX_LAT)
    return mapcells.cells_for_bbox(south, west, north, east, zoom if z is None else z)


def _text(a, n):
    return np.asarray(a if a is not None else [""] * n).astype(str)


def reach_km(population, klass):
    """Each town's reach in km. Missing populations use the class default."""
    return _api.reach(np.atleast_1d(np.asarray(population, np.float64)), np.asarray(klass).astype(str))


def _dist_km(lat, lon, lats, lons):
    """Distances used by the modding API's town rows."""
    return _api.distances(lat, lon, np.asarray(lats, np.float64), np.asarray(lons, np.float64))


def pick(towns, areas, lat, lon, borders=None):
    """Select the local town, region and country. Prefer a town on this side of a border when one reaches."""
    return _api.pick([(towns, areas, borders)], float(lat), float(lon), geocode.lang_for)


def _segments_near(feats, key):
    """The border segments within BORDER_MARGIN_DEG of this cell."""
    return _api.segments(feats, key)


class PlaceNames:
    """The lookup with its cell files (one per server; lookup() from any thread, blocking: fetches what is missing)."""

    def __init__(self, cache_dir, fetcher, reader=None, release=None):
        release = release or overture.effective()
        self.cache_dir, self.fetcher, self.release = cache_dir, fetcher, release
        self._reader = reader
        self._lock = threading.Lock()
        self._fetch_lock = threading.Lock()     # one cell fetched at a time (a background job)
        self._mem = OrderedDict()               # CellKey -> (towns, areas)

    def reader(self):
        with self._lock:
            if self._reader is None:
                self._reader = overture.Reader(os.path.join(self.cache_dir, "mapdata", "raw"), self.fetcher,
                                               self.release)
            return self._reader

    def path(self, key):
        return os.path.join(self.cache_dir, "mapdata", "placenames", f"f{PLACES_FORMAT}", self.release,
                            str(key.z), str(key.x), f"{key.y}.npz")

    def ready(self, lat, lon):
        """True when every cell a lookup at (lat, lon) reads is in memory or on disk (lookup() will not fetch)."""
        for k in cells_for(lat, lon):
            with self._lock:
                if k in self._mem:
                    continue
            if not os.path.exists(self.path(k)):
                return False
        return True

    def lookup(self, lat, lon, kind="background"):
        """{"place", "region", "country"} at (lat, lon) (pick()); the cells missing are fetched with kind (netfetch
        errors raised: asked again later)."""
        cells = [self.cell(k, kind) for k in cells_for(lat, lon)]
        return _api.pick(cells, float(lat), float(lon), geocode.lang_for)

    def labels(self, lat, lon, radius_m, limit=LABELS_MAX, fetch=False, kind="background"):
        """The towns within radius_m of (lat, lon) for the 3D map's labels: [(name, lat, lon, class, population)],
        the largest first (classed towns ahead of districts), at most limit; names as lookup()'s (the local language
        where Overture has it). Only the cells on disk / in memory unless fetch (then the missing ones with kind;
        netfetch errors raised). Cells at zoom_at(lat), the box clamped to LABELS_RADIUS_MAX_M."""
        radius_m = _api.label_radius(float(radius_m))
        # (all read before the kernel: a cell may be a download, and no Rust frame may be on this thread then:
        # tests/test_exit_network.py)
        tables = list(self._label_tables(lat, lon, radius_m, fetch, kind))
        return _api.labels(tables, lat, lon, radius_m, limit, geocode.lang_for)

    def _label_tables(self, lat, lon, radius_m, fetch, kind):
        for key in cells_for(lat, lon, radius_m):
            if fetch:
                cell = self.cell(key, kind)
            else:
                with self._lock:
                    cell = self._mem.get(key)
                if cell is None:
                    cell = self._load(self.path(key))
                    if cell is None:
                        continue
                    with self._lock:
                        self._mem[key] = cell
                        while len(self._mem) > MEM_CELLS:
                            self._mem.popitem(last=False)
            yield cell[0]

    def cell(self, key, kind="background"):
        """(towns, areas, borders) of one cell: memory, disk, or fetched and written."""
        with self._lock:
            got = self._mem.get(key)
            if got is not None:
                self._mem.move_to_end(key)
                return got
        path = self.path(key)
        got = self._load(path)
        if got is None:
            with self._fetch_lock:
                got = self._load(path)
                if got is None:
                    towns, areas, borders, prov = self._fetch(key, kind)
                    self._store(path, towns, areas, prov, borders)
                    got = towns, areas, borders
        with self._lock:
            self._mem[key] = got
            while len(self._mem) > MEM_CELLS:
                self._mem.popitem(last=False)
        return got

    def _fetch(self, key, kind):
        r = self.reader()
        towns, ts = r.query("divisions", key, kind)
        areas, as_ = r.query("division_areas", key, kind)
        bounds, bs = r.query("division_boundaries", key, kind)
        borders = _segments_near(bounds, key)
        t = {"lat": np.asarray(towns.attrs["cy"], np.float64), "lon": np.asarray(towns.attrs["cx"], np.float64),
             "population": np.asarray(towns.attrs.get("population", np.zeros(len(towns))), np.float32),
             "id": _text(towns.ids, len(towns))}
        for c in TOWN_COLS:
            t[c] = _text(towns.attrs.get(c), len(towns))
        a = {c: np.asarray(areas.attrs.get(c, np.zeros(len(areas))), np.float64) for c in ("x0", "y0", "x1", "y1")}
        for c in AREA_COLS:
            a[c] = _text(areas.attrs.get(c), len(areas))
        prov = [overture.sources_provenance("divisions", self.release, s) for s in (ts, as_, bs) if s]
        log.info("place names: cell %s: %d towns, %d areas, %d border segments", key, len(towns), len(areas),
                 len(borders))
        return t, a, borders, prov

    @staticmethod
    def _load(path):
        try:
            with np.load(path, allow_pickle=False) as z:
                arrays = {k: z[k] for k in z.files}
        except FileNotFoundError:
            return None
        except Exception as e:          # a damaged file: fetched again
            log.warning("place names: unreadable %s (%s: %s)", path, type(e).__name__, e)
            return None
        towns = {k[2:]: v for k, v in arrays.items() if k.startswith("t_")}
        areas = {k[2:]: v for k, v in arrays.items() if k.startswith("a_")}
        return towns, areas, arrays.get("borders", np.zeros((0, 2, 2)))

    @staticmethod
    def _store(path, towns, areas, prov, borders=None):
        arrays = {f"t_{k}": v for k, v in towns.items()}
        arrays.update({f"a_{k}": v for k, v in areas.items()})
        arrays["borders"] = np.zeros((0, 2, 2)) if borders is None else np.asarray(borders, np.float64)
        arrays["provenance"] = np.array(json.dumps(prov, sort_keys=True))
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp.npz"
            np.savez_compressed(tmp, **arrays)
            staging.replace_cached(tmp, path)
        except OSError as e:            # (a full disk: asked again next time)
            log.warning("place names: %s not written: %s", path, e)
