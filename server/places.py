"""The modding API's places (api.places / api.buildings in the mod's api.lua, docs/ADDONS.md "Modding API v1"):
Overture's places of every kind round a point, and optionally the buildings' footprints, for add-ons that need real
places (a career's jobs, a mission's pick-up and drop-off).

Only what the server has already: the map cells' places and buildings layers (mapdata.py, the same cells the 3D map's
labels read, maplabels.near_cells); a request never adds a source or a download of its own. earthd.Connection.places
answers from the cells on disk at once and, when some were missing, once more after they came (the same way as
map_labels), each answer saying whether it was complete.

Request {type="places", id, lat, lon, radius, categories, limit, cursor, buildings, minConfidence, cachedOnly} ->
places_result {id, places, buildings, complete, pending, next, truncated, error}:
  places     [{id, name, category, lat, lon, confidence, open}, ...]   nearest first; `open` is Overture's
             operating_status ("open", "temporarily_closed", "permanently_closed", "" not known)
  buildings  [{id, lat, lon, height, levels, name, class, outline}, ...] with buildings=true only; outline the
             footprint's outer ring [[lat, lon], ...]
  next       the cursor of the next page (absent on the last)
Rows are sorted by (distance, id), and a cursor is the key of a page's last row, so a page asked again after more
cells came neither repeats nor skips the rows of the pages before it (a nearer place come since is not in them).

cachedOnly asks for no cell it does not already have on disk, and for no second answer: it queues no background job
of its own, so a radius well past RADIUS_MAX_M costs only what is already there (an add-on looking for the few car
dealers of a whole region). It is not a promise that nothing is downloaded: a cell whose stored layer is damaged is
a miss like any other and mapdata rebuilds it from its sources (test_corrupt_layer_files_are_rebuilt). Such a
wide search must name categories and reads at most CACHED_CELLS_MAX cells; truncated says the box round the point
held more than that, so the reach was shortened and cells inside the radius asked for were left unread (a radius
whose box fits is never shortened, however close to the cap it comes). Buildings keep BUILDINGS_RADIUS_MAX_M either
way."""
import fast
import mapcells
import maplabels

fast.require(703, "modding API places")
if getattr(fast._ef, "PLACES_API_ABI", None) != 1:
    raise fast.NativeMissing("modding API places needs PLACES_API_ABI 1: " + fast.REBUILD)
_api = fast._ef.PlacesApi
_EQUATOR_SIDE = mapcells.EARTH_CIRC / (1 << mapcells.ZOOM)

# These public limits are also read by earthd and the API tests.
RADIUS_DEFAULT_M = _api.RADIUS_DEFAULT_M
RADIUS_MAX_M = _api.RADIUS_MAX_M
RADIUS_WIDE_MAX_M = _api.RADIUS_WIDE_MAX_M
CACHED_CELLS_MAX = _api.CACHED_CELLS_MAX
LIMIT_DEFAULT, LIMIT_MAX = _api.LIMIT_DEFAULT, _api.LIMIT_MAX
CATEGORIES_MAX = _api.CATEGORIES_MAX
BUILDINGS_RADIUS_MAX_M = _api.BUILDINGS_RADIUS_MAX_M
BUILDINGS_MAX = _api.BUILDINGS_MAX
OUTLINE_MAX_POINTS = _api.OUTLINE_MAX_POINTS
CURSOR_MAX_LEN = _api.CURSOR_MAX_LEN


def cached_reach(lat, lon, radius_m):
    """(reach, truncated) for cachedOnly, counting the same box as near_cells."""
    return _api.cached_reach(lat, lon, radius_m, maplabels.near_cells, _EQUATOR_SIDE)


def request(msg):
    """The checked request and None, or (None, why) for one that cannot be answered."""
    return _api.request(msg, maplabels.near_cells, _EQUATOR_SIDE)


def matcher(categories):
    """Match an exact category or taxonomy, a trailing '*' prefix, or a map icon group."""
    return _api.matcher(categories, maplabels.poi_group)


def place_rows(cells, lat, lon, radius_m, match=None, min_conf=0.0):
    """Keyed rows, nearest first. Keep the cachedOnly cell stream lazy."""
    return _api.place_rows(cells, lat, lon, radius_m, match, min_conf, maplabels.clean)


def page(keyed, cursor, limit):
    """(rows after cursor, next cursor or None)."""
    return _api.page(keyed, cursor, limit)


def building_rows(cells, lat, lon, radius_m, limit=BUILDINGS_MAX):
    """Nearest building rows with thinned outer rings in [lat, lon] order."""
    return _api.building_rows(cells, lat, lon, radius_m, limit, maplabels.clean)


def near_cells(lat, lon, radius_m):
    """The map cells within radius_m of (lat, lon), shared with the 3D map labels."""
    return maplabels.near_cells(lat, lon, radius_m)
