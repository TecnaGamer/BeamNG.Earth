"""Mapped OSM wind turbines worldwide, from a compact bundled spatial index.

No runtime Overpass requests, farm polygons or inferred turbine layouts. The
verified Happy Jack fixture remains a fallback if the global index is absent.
ETK's installation origin is at grade; its extended lower tower skirt is buried
as in the stock map. Model dimensions below are asset measurements, not claims
about the real Suzlon turbine (the selected OSM node supplies no dimensions).
"""
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import logging
import math  # noqa: F401  (used by turbine bindings)
import os
import sys
import threading

import numpy as np
import dmath  # noqa: F401  (used by turbine bindings)

import geotiles

log = logging.getLogger("earthd.windturbines")
SELECTED_OSM_ID = "osm:node:1175681635"
DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wind_turbine_phase1.json")
# Pin the snapshot in Python as well as the data file: updating it must change
# this source fingerprint, so the existing revisit cache cannot reuse old rows.
DATA_SHA256 = "9b1b4947d983b4b42d7961b47c04a318fb8ed05bf70ab61279a19b65226c627b"
INDEX_PATH = os.path.join(os.path.dirname(DATA_PATH), "wind_turbines.npz")
# Updated with the reproducible export; included in the revisit source fingerprint.
INDEX_SHA256 = "f325ec7bc8ee841da15eaf34cd1b62403b9ad3d0a2326f1dd8d13c497000a3a3"
INDEX_COLUMNS = ("lat", "lon", "osm_id", "osm_type", "height", "hub_height", "rotor_diameter")
_index_lock = threading.Lock()
MODEL_HUB_M = 101.410286
MODEL_ROTOR_M = 69.158482
MODEL_TIP_M = MODEL_HUB_M + MODEL_ROTOR_M / 2.0
MIN_SCALE, MAX_SCALE = 0.005, 5.0     # include explicitly measured small domestic turbines


@dataclass(frozen=True)
class Turbine:
    id: str
    lat: float
    lon: float
    tags: dict
    version: int


_wt_api = None
_wt_ctx = sys.modules[__name__]


def _wt_native():
    global _wt_api
    import fast
    fast.require(711,"wind turbine placement")
    if getattr(fast._ef, "WIND_TURBINE_ABI", None) != 3:
        raise fast.NativeMissing("Rebuild earthfast for wind turbine placement. " + fast.REBUILD)
    _wt_api = fast._ef
    return _wt_api


def _active_tags(tags):
    """Individual operating generators only; a wind farm/plant is never a turbine."""
    return (_wt_api or _wt_native()).wt_active_tags(_wt_ctx, tags)


def _way_ring(element):
    """A small, closed individual-generator footprint, never a farm area or a line."""
    return (_wt_api or _wt_native()).wt_way_ring(_wt_ctx, element)


def is_wind_turbine(element):
    """An active wind-generator node or a small closed, explicitly tagged footprint."""
    return (_wt_api or _wt_native()).wt_is_wind_turbine(_wt_ctx, element)


def features_from_document(document):
    """Normalize a developer OSM export; preserve type/ID and prefer nodes over duplicate footprints.

    Node positions remain exact. A way position is its mapped footprint's area
    centroid; only closed, small, nondegenerate footprints are accepted.
    """
    return (_wt_api or _wt_native()).wt_features_from_document(_wt_ctx, document)


def selected_from_document(document):
    """Read/deduplicate only the allowlisted feature, retaining its exact coordinates and OSM ID."""
    return (_wt_api or _wt_native()).wt_selected_from_document(_wt_ctx, document)


@lru_cache(maxsize=1)
def _load():
    native = _wt_api or _wt_native()
    try:
        with open(DATA_PATH, "rb") as source:
            raw = source.read()
        # Normalize line endings for the digest only.
        digest = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
        native.wt_check_digest(digest, DATA_SHA256, False)
        features = selected_from_document(json.loads(raw))
        native.wt_check_selection(len(features))
        return features
    except (OSError, ValueError, TypeError) as error:
        log.warning("wind turbine omitted: %s", error)
        return ()


def _mirror_dir():
    """The uncompressed copy's folder in the server's cache (revisit.CACHE_DIR, set in every server process), keyed by
    the index's hash, or None outside a server run."""
    native = _wt_api or _wt_native()
    import revisit
    base = getattr(revisit, "CACHE_DIR", None)
    if not base:
        return None
    return os.path.join(base, "turbines", native.wt_mirror_key(INDEX_SHA256))


def _mapped():
    """The index's columns memory-mapped read-only from the cache's uncompressed copy (one copy in the page cache for
    all the server's processes: the bundled npz is deflated, 17.5 MB decompressed in each road process otherwise), or
    None (no cache folder, not written yet, damaged)."""
    folder = _mirror_dir()
    if folder is None:
        return None
    try:
        return {name: np.asarray(np.load(os.path.join(folder, name + ".npy"),
                                         allow_pickle=False, mmap_mode="r")) for name in INDEX_COLUMNS}
    except (OSError, ValueError, EOFError):
        return None


def _publish(folder, arrays):
    import staging
    os.makedirs(folder, exist_ok=True)
    for name, array in arrays.items():
        dest = os.path.join(folder, name + ".npy")
        if not os.path.exists(dest):
            tmp = staging.tmp_for(dest)
            with open(tmp, "wb") as file:
                np.save(file, array, allow_pickle=False)
            staging.replace(tmp, dest)


def _decompressed():
    """The index's columns read from the bundled npz (its hash checked by the caller), written to the cache's copy
    for the next processes (atomically, each column)."""
    native = _wt_api or _wt_native()
    arrays = {}
    with np.load(INDEX_PATH, allow_pickle=False) as archive:
        for name in INDEX_COLUMNS:
            column = archive[name]
            # NpzFile materializes each member separately. Don't copy an
            # independent array again before freezing it.
            reuse = isinstance(column, np.ndarray) and native.wt_reusable(
                type(column) is np.ndarray, column.ndim, column.flags.c_contiguous,
                column.flags.owndata, column.flags.writeable)
            arrays[name] = column if reuse else np.array(column)
    folder = _mirror_dir()
    if folder is not None:
        try:
            _publish(folder, arrays)
        except OSError as error:
            log.debug("wind turbine index copy not written: %s", error)
    return arrays


@lru_cache(maxsize=1)
def _index():
    """Read the global index once per worker, with no pickle or runtime network."""
    native = _wt_api or _wt_native()
    try:
        with open(INDEX_PATH, "rb") as file:
            digest = hashlib.sha256()
            while chunk := file.read(1024 * 1024):
                digest.update(chunk)
            native.wt_check_digest(digest.hexdigest(), INDEX_SHA256, True)
        arrays = _mapped() or _decompressed()
        native.wt_validate(_wt_ctx, arrays)
        return arrays
    except (OSError, ValueError, TypeError, KeyError) as error:
        log.warning("global wind turbine index unavailable; retaining verified Happy Jack fallback: %s", error)
        return None


def near(la0, lo0, la1, lo1):
    """Mapped turbines in a latitude/longitude window; lo0>lo1 wraps the dateline.

    Binary search the latitude index before selecting longitude. Only local
    records become Python objects, even when the database contains hundreds of
    thousands of turbines. Both endpoints are inclusive; tile ownership is
    subsequently resolved by the existing exact half-open geometry test.
    """
    native = _wt_api or _wt_native()
    with _index_lock:
        data = _index()
    if data is None:
        return native.wt_snapshot_near(_load(), la0, lo0, la1, lo1)
    return native.wt_near(_wt_ctx, data, la0, lo0, la1, lo1)


def length_m(value):
    """Positive OSM metres or explicit feet; malformed, unknown and non-finite values are absent."""
    return (_wt_api or _wt_native()).wt_length_m(_wt_ctx, value)


def dimensions(tags):
    """Uniform scale from hub height, else rotor diameter, else overall height; model defaults otherwise.

    Independent hub/rotor proportions are not fabricated. The chosen basis and
    resulting model dimensions are carried with the record for inspection.
    """
    return (_wt_api or _wt_native()).wt_dimensions(_wt_ctx, tags)


# Small turbines are left out: a rotor under SMALL_ROTOR_M or a hub under SMALL_HUB_M is a rooftop, mast or tower-mounted
# one (the Eiffel Tower's two 3.2 m turbines, mapped at height 134 on its second floor, stood under it scaled down to a
# toy of the stock utility turbine, Discord 2026-11-06); the model is a utility-scale turbine standing on the ground.
SMALL_ROTOR_M = 10.0
SMALL_HUB_M = 15.0


def small(tags):
    """Is this a small (rooftop, mast, structure-mounted) turbine by its mapped rotor or hub (SMALL_*)?"""
    return (_wt_api or _wt_native()).wt_small(_wt_ctx, tags)


# An unsized turbine in a city is a small one: a power=generator node with no height, hub height or rotor diameter on
# land WorldCover calls built-up round it (URBAN_PROBE_M, a majority of URBAN_PROBES points) is a rooftop or demo unit,
# not the utility-scale model (a full-size turbine stood in central Tokyo near Tokyo Tower, OSM node 13722999957,
# Discord 2026-11-10). The probes: the point and four URBAN_PROBE_M off it.
SIZE_KEYS = ("height", "height:hub", "rotor:diameter")
URBAN_PROBE_M = 50.0
URBAN_BUILT = 50            # WorldCover's built-up class


def sized(tags):
    """Does the turbine carry any mapped size (SIZE_KEYS)?"""
    return (_wt_api or _wt_native()).wt_sized(_wt_ctx, tags)


def worldcover_built_fn(md):
    """built_fn(lat, lon) -> bool for keep(): WorldCover built-up at most of the probes round the point, from md's
    landcover layer (None: unknown, kept)."""
    import mapcells
    native = _wt_api or _wt_native()

    def built(lat, lon):
        pts = native.wt_probes(_wt_ctx, lat, lon)
        hits = 0
        for la, lo in pts:      # (a cell may wait for a download: not under a native call)
            lc = md.cell(mapcells.cell_of(la, lo), layers=("landcover",), kind="demand").layers.get("landcover")
            if lc is None:
                return None
            hits += native.wt_built_hit(_wt_ctx, lc, la, lo)
        return hits * 2 > len(pts)
    return built


def keep(features, built_fn=None):
    """The features drawn: not small (by their mapped size), nor an unsized one on built-up land (built_fn)."""
    out = []
    for t, ask in (_wt_api or _wt_native()).wt_keep(_wt_ctx, features, built_fn is not None):
        if ask:
            try:
                if built_fn(t.lat, t.lon):
                    continue
            except Exception as ex:     # (unknown land cover: kept)
                log.debug("wind turbine land cover: %s: %s", type(ex).__name__, ex)
        out.append(t)
    return out


def rows_for_features(frame, features, elev, collide=True):
    """One batched terrain sample and coordinate conversion for a set of mapped turbines."""
    native = _wt_api or _wt_native()
    points = native.wt_points(_wt_ctx, features)
    if points is None:
        return []
    lat, lon = points
    try:
        height = elev(lat, lon)     # (may wait for elevation tiles: not under a native call)
    except Exception as error:
        result = error
    else:
        result = native.wt_rows_for_features(_wt_ctx, frame, features, lat, lon, height, collide)
    if isinstance(result, Exception):
        import revisit
        revisit.fault()
        log.debug("wind turbine terrain unavailable: %s", result)
        return []
    return result


def tile_turbines(frame, tx, ty, elev, built_fn=None):
    """Mapped turbine records owned by this existing road tile (legacy square or road geotile).

    x/y use the project's height-zero world convention; z uses the existing
    graded terrain elevation at the exact mapped point. No slope normal tilts
    the tower, and no elevation is requested for tiles that do not own it.
    """
    native = _wt_api or _wt_native()
    import roads
    bbox = roads.tile_bbox(tx, ty)
    bounds = native.wt_tile_bounds(geotiles, frame, tx, bbox)
    # The first lookup may wait for a worker and unpack the global index.
    features = near(*bounds)
    owned = native.wt_tile_owned(_wt_ctx, frame, roads, bbox, features)
    return rows_for_features(frame, keep(owned, built_fn), elev)
