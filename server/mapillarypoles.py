"""Read triangulated utility poles from Mapillary's zoom-14 point-feature tiles."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import hashlib
import struct
import tempfile
import threading
import time
import os
import json
import re
from pathlib import Path

import mapcells
import netfetch
import revisit


@lru_cache(maxsize=1)
def token():
    user = os.environ.get("BNGE_USER_DIR")
    if not user:
        return ""
    try:
        value = json.loads((Path(user) / "settings" / "beamngearth-mapillary.json").read_bytes())["token"]
    except (OSError, ValueError, TypeError, KeyError):
        return ""
    return value if isinstance(value, str) and re.fullmatch(r"[!-~]{1,4096}", value) else ""


def enabled():
    return bool(token())


def _tile(cell):
    import mapbox_vector_tile
    from google.protobuf.message import DecodeError
    url = f"https://tiles.mapillary.com/maps/vtp/mly_map_feature_point/2/{cell.z}/{cell.x}/{cell.y}"
    headers = {"Authorization": "OAuth " + token()}
    response = netfetch.default_fetcher().get(url, headers=headers, max_bytes=4 << 20)
    if not response.body:
        return ()
    try:
        layers = mapbox_vector_tile.decode(response.body, default_options={"y_coord_down": True})
    except (DecodeError, ValueError) as error:
        raise OSError("Unreadable Mapillary vector tile") from error
    n = 1 << cell.z
    points = []
    for layer in layers.values():
        extent = layer["extent"]
        for feature in layer["features"]:
            geom = feature["geometry"]
            if geom["type"] == "Point" and feature["properties"].get("value") == "object--support--utility-pole":
                x, y = geom["coordinates"]
                points.append((mapcells._lon_of(cell.x + x / extent, n), mapcells._lat_of(cell.y + y / extent, n)))
    return tuple(points)


# Pin the inputs of nested content and skin builds together. Cache probes can
# refresh expired observations in the background. Road workers also fetch misses.
_job = ContextVar("mapillary_pole_cells", default=None)
MAX_AGE = 7 * 86400
COORD = struct.Struct("<dd")


@contextmanager
def build_inputs():
    if _job.get() is not None:
        yield
        return
    reset = _job.set({})
    try:
        yield
    finally:
        _job.reset(reset)


# Optional live observations never hold up a road worker. The road cache key
# includes the pinned observations, so a later build sees newly downloaded poles.
_refresh_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mapillary-poles")
_lock = threading.Lock()
_pending = set()
_memory = OrderedDict()
_retry_after = 0.
RETRY_SECONDS = 60


def _refresh(cell, path):
    global _retry_after
    try:
        with _lock:
            if time.monotonic() < _retry_after:
                return
        # A failed optional fetch is local to this background task.
        with revisit.scope():
            rows = tuple(sorted(set(_tile(cell))))
        if path is None:
            with _lock:
                _memory[cell] = time.time(), rows
                _memory.move_to_end(cell)
                if len(_memory) > 128:
                    _memory.popitem(last=False)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            name = Path(f.name)
        try:
            name.write_bytes(b"".join(COORD.pack(*point) for point in rows))
            os.replace(name, path)
        finally:
            name.unlink(missing_ok=True)
    except OSError as error:
        with _lock:
            delay = max(RETRY_SECONDS, getattr(error, "retry_after", 0.) or 0.)
            _retry_after = time.monotonic() + delay
    finally:
        with _lock:
            _pending.discard((cell, path))


def _cell_points(cell, fetch_missing):
    root = netfetch.SHARED_DIR
    path = Path(root) / "mapillary-poles-v1" / str(cell.x) / f"{cell.y}.bin" if root else None
    cached = None
    if path is None:
        with _lock:
            cached = _memory.get(cell)
    else:
        try:
            with path.open("rb") as stream:
                cached = os.fstat(stream.fileno()).st_mtime, tuple(COORD.iter_unpack(stream.read()))
        except (OSError, struct.error):
            pass
    if cached is not None and time.time() - cached[0] < MAX_AGE:
        return cached[1]
    if cached is not None or fetch_missing:
        key = cell, path
        with _lock:
            if key not in _pending and len(_pending) < 32 and time.monotonic() >= _retry_after:
                _pending.add(key)
                try:
                    _refresh_pool.submit(_refresh, cell, path)
                except RuntimeError:  # worker shutting down
                    _pending.discard(key)
    # Age schedules a refresh; only a successful decode replaces the snapshot.
    return cached[1] if cached is not None else None


def observations(extent, *, fetch):
    """Use the latest decoded cells and schedule stale refreshes. fetch also allows cold misses."""
    south, west, north, east = extent
    positions = set()
    complete = True
    pinned = _job.get()
    for cell in mapcells.cells_for_bbox(*extent, z=14):
        if pinned is not None:
            if cell not in pinned:
                pinned[cell] = _cell_points(cell, fetch)
            rows = pinned[cell]
        else:
            rows = _cell_points(cell, fetch)
        if rows is None:
            complete = False
        else:
            positions.update((lon, lat) for lon, lat in rows if west <= lon <= east and south <= lat <= north)
    return sorted(positions), complete


def signature(extent):
    rows, complete = observations(extent, fetch=_job.get() is not None)
    digest = hashlib.sha256()
    for point in rows:
        digest.update(COORD.pack(*point))
    return ("mapillary-poles-v2", complete, digest.hexdigest())


def points(extent):
    rows, complete = observations(extent, fetch=True)
    if not complete and revisit.depth():
        revisit.expires(time.time() + RETRY_SECONDS)
    return rows
