"""The turbine index's files after PR #2433 (hashed, unpacked, mapped and published in Python, the checks and the search
in Rust) against the native code it replaced: which snapshot and index are accepted, their columns bit for bit, the
turbines of a window and of a tile, failed terrain samples, and the cache's uncompressed copy.

RECORDED holds the answers of the old code: windturbines.py and the native module 739 of commit 1967ddd51
(WIND_TURBINE_ABI 2). To make them again, unpack that commit's server folder somewhere and give it to this file:
    python3 -B server/tests/test_windturbines_port.py --recorded OLD/server
It imports only that folder's modules and prints the table. The index is a small made-up one (test_windturbines_global
reads the shipped one); positions are whole 1/1024 degrees and the world is a flat stand-in, so no answer depends on a
system's sine. The answers hold no path, time or text of the system or of NumPy, a NaN is the word "nan", and there is
no network: they are the same on Linux and on Windows. The exit while a thread waits for the index: test_exit_network.

Not recorded: a damaged copy with a good header (it is refused at every start and never repaired, before and after)."""
import gc
import hashlib
import json
import logging
import os
import pprint
import shutil
import sys
import tempfile
import threading
import types
import unittest
import weakref
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve()
OLD = sys.argv[2] if sys.argv[1:2] == ["--recorded"] else None      # (the old code's server folder)
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, OLD or str(HERE.parents[1]))
import fast  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
import staging  # noqa: E402
import windturbines as wt  # noqa: E402
from _plainkernel import refuse_callbacks  # noqa: E402

ABI = 3
NEW = getattr(fast._ef, "WIND_TURBINE_ABI", None) == ABI
NAN, INF = float("nan"), float("inf")


def plain(value):
    """value for the table: no NaN, turbines as rows, arrays as (dtype, shape, digest of the bytes, writeable)."""
    if isinstance(value, float):
        return "nan" if value != value else float(value)
    if isinstance(value, wt.Turbine):
        return (value.id, value.lat, value.lon, plain(value.tags), value.version)
    if isinstance(value, np.ndarray):
        return (value.dtype.str, value.shape, hashlib.sha256(value.tobytes()).hexdigest()[:16], value.flags.writeable)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(plain(v) for v in value)
    return value


def words(error):
    """An exception's type (OSError and TypeError for theirs: the exact one is the system's or NumPy's), and its words
    where they are the project's own."""
    text = str(error)
    kind = next((k for k in (OSError, TypeError) if isinstance(error, k)), type(error)).__name__
    own = ("fingerprint", "selected turbine", "array lengths", "OSM identities", "made up")
    return f"{kind}: {text}" if text.endswith(own) else kind


class World:
    """The module on made-up files: its caches empty, the server's cache folder, log lines and faults noted."""

    def __init__(self, cached=False):
        self.cached = cached

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = self.tmp.name
        self.npz = os.path.join(self.dir, "index.npz")
        self.cache = os.path.join(self.dir, "cache")
        self.lines, self.faults = [], 0
        self.patches = []
        self.set(revisit, "CACHE_DIR", self.cache if self.cached else None)
        self.set(revisit, "fault", self.fault)
        self.set(wt, "INDEX_PATH", self.npz)
        self.handler = logging.Handler()
        self.handler.emit = self.line
        self.level = wt.log.level
        wt.log.addHandler(self.handler)
        wt.log.setLevel(logging.DEBUG)
        self.forget()
        return self

    def __exit__(self, *_error):
        wt.log.removeHandler(self.handler)
        wt.log.setLevel(self.level)
        for patch in reversed(self.patches):
            patch.stop()
        self.forget()
        self.tmp.cleanup()

    def set(self, where, name, value):
        patch = mock.patch.object(where, name, value)
        patch.start()
        self.patches.append(patch)

    def fault(self, *_a, **_k):
        self.faults += 1

    def line(self, record):
        args = tuple(words(a) if isinstance(a, BaseException) else a for a in record.args)
        self.lines.append(f"{record.levelname} {record.msg % args}".replace(UNAVAILABLE, "NO INDEX"))

    def forget(self):
        """Another process: nothing read yet (on Windows the mapped files are closed too)."""
        wt._index.cache_clear()
        wt._load.cache_clear()
        gc.collect()

    def index(self, columns=None, **changes):
        columns = dict(COLUMNS if columns is None else columns, **changes)
        np.savez_compressed(self.npz, **{k: v for k, v in columns.items() if v is not None})
        self.pin()

    def pin(self):
        with open(self.npz, "rb") as fh:
            self.set(wt, "INDEX_SHA256", hashlib.sha256(fh.read()).hexdigest())

    def copy(self, name=""):
        return os.path.join(self.cache, "turbines", wt.INDEX_SHA256[:16], name and name + ".npy")

    def copied(self):
        """The files of the cache's copy."""
        return sorted(os.listdir(self.copy())) if os.path.isdir(self.copy()) else None

    def call(self, function, *args):
        try:
            return plain(function(*args))
        except Exception as error:
            return words(error)


UNAVAILABLE = "global wind turbine index unavailable; retaining verified Happy Jack fallback"
LAT = [-85.0, -33.5, 0.0, 0.0, 10.25, 10.25, 10.5, 41.125, 41.125, 41.25, 55.0, 85.0]
LON = [0.0, 151.0, -180.0, 180.0, 179.5, -179.5, 5.0, -105.0, -104.875, -105.0, 8.5, 0.0]
COLUMNS = {
    "lat": np.array(LAT, np.float64), "lon": np.array(LON, np.float64),
    "osm_id": np.arange(101, 113, dtype=np.int64) * 10 ** 9, "osm_type": np.array([0, 1] * 6, np.uint8),
    "height": np.array([NAN, 120, 0, -5, INF, 99.5, NAN, 140, NAN, 7, 0.1, NAN], np.float32),
    "hub_height": np.array([NAN, 80, NAN, 60, NAN, NAN, 14, 100, NAN, 16, 45, NAN], np.float32),
    "rotor_diameter": np.array([NAN, 77, 9, NAN, 33.3, NAN, NAN, 112, NAN, 20, NAN, 101], np.float32)}


# --- the snapshot ----------------------------------------------------------------------------------------------------

def snapshot(data, sha=None, twice=False):
    """_load's answer for a file of these bytes (None: no file), pinned by the bytes with LF."""
    with World() as w:
        path = os.path.join(w.dir, "phase1.json")
        w.set(wt, "DATA_PATH", path)
        w.set(wt, "DATA_SHA256", sha or hashlib.sha256((data or b"").replace(b"\r\n", b"\n")).hexdigest())
        if data is not None:
            with open(path, "wb") as fh:
                fh.write(data)
        got = w.call(wt._load)
        if twice:
            os.remove(path)
            return got, wt._load() is wt._load(), w.lines
        return got, w.lines


def document(*fids):
    return json.dumps({"elements": [
        {"type": "node", "id": fid, "lat": 41.5 + k, "lon": -105.25, "version": 3,
         "tags": {"power": "generator", "generator:source": "wind", "height": "90"}} for k, fid in enumerate(fids)]}, indent=1).encode()


HAPPY_JACK = int(wt.SELECTED_OSM_ID.rpartition(":")[2])
SNAPSHOTS = {
    "snapshot: good, read once": lambda: snapshot(document(HAPPY_JACK, 5), twice=True),
    "snapshot: CRLF": lambda: snapshot(document(HAPPY_JACK).replace(b"\n", b"\r\n")),
    "snapshot: another hash": lambda: snapshot(document(HAPPY_JACK), "0" * 64),
    "snapshot: missing": lambda: snapshot(None),
    "snapshot: another turbine only": lambda: snapshot(document(5)),
    "snapshot: no JSON": lambda: snapshot(b"<html>"),
    "snapshot: not UTF-8": lambda: snapshot(b'{"elements": "\xff\xfe"}'),
    "snapshot: a list": lambda: snapshot(b"[]"),
}


# --- the index -------------------------------------------------------------------------------------------------------

def others(got, columns=COLUMNS):
    """The columns that are not `columns`' bits, read-only."""
    if not isinstance(got, dict):
        return got
    same = {name: (*plain(a)[:3], False) for name, a in columns.items()}
    return {"others": {k: v for k, v in got.items() if v != same.get(k)}, "missing": sorted(set(same) - set(got))}


def indexed(cached=False, **changes):
    with World(cached) as w:
        w.index(**changes)
        return others(w.call(wt._index)), w.copied(), w.lines


def index_file(data):
    with World() as w:
        if data is not None:
            with open(w.npz, "wb") as fh:
                fh.write(data)
            w.pin()
        return w.call(wt._index), w.lines


def index_hash():
    """One byte more than the pinned file, and the pinned file again."""
    with World(cached=True) as w:
        w.index()
        with open(w.npz, "rb") as fh:
            good = fh.read()
        with open(w.npz, "wb") as fh:
            fh.write(good + b"\0")
        bad = w.call(wt._index), w.copied()
        kept = wt._index()
        w.forget()
        with open(w.npz, "wb") as fh:
            fh.write(good)
        return bad, kept, wt._index() is not None, w.lines


def both_ways():
    """The first process unpacks and writes the copy, the second maps it: the same columns, all read-only."""
    with World(cached=True) as w:
        w.index()
        first = w.call(wt._index)
        files = w.copied()
        copies = {name: plain(np.load(w.copy(name)))[:3] for name in COLUMNS}
        w.forget()

        def poison():
            raise AssertionError("unpacked again")

        with mock.patch.object(wt, "_decompressed", poison):
            second = w.call(wt._index)
            rows = w.call(wt.near, 41, -106, 42, -104)
            mapped = isinstance(wt._index()["lat"].base, np.memmap)
        return first == second, copies == {k: v[:3] for k, v in first.items()}, first, files, mapped, len(rows), w.lines


def copy_with(change, columns=("lat",)):
    """The copy after `change` of some columns' files, and a new process: its columns are the npz's, the files that are
    there stay as they are, a missing one is written."""
    with World(cached=True) as w:
        w.index()
        first = w.call(wt._index)
        w.forget()
        for name in columns:
            change(w.copy(name))
        kept = {name: os.path.exists(w.copy(name)) and Path(w.copy(name)).read_bytes() for name in COLUMNS}
        second = w.call(wt._index)
        after = {name: Path(w.copy(name)).read_bytes() for name in COLUMNS if os.path.exists(w.copy(name))}
        return (first == second, sorted(n for n in after if kept[n] is False), all(after[n] == kept[n] for n in after if kept[n]),
                w.copied(), w.lines)


def cut(path):
    with open(path, "r+b") as fh:
        fh.truncate(150)


def junk(path):
    with open(path, "wb") as fh:
        fh.write(b"junk")


def no_copy(fail):
    """The copy cannot be written: a line at debug, and the columns all the same."""
    with World(cached=True) as w:
        w.index()
        fail(w)
        got = w.call(wt._index)
        return others(got), w.copied(), wt._index_lock.locked(), w.lines


def full_disk(w):
    def replace(tmp, dest):
        if dest.endswith("osm_id.npy"):
            raise OSError("made up")
        shutil.move(tmp, dest)
    w.set(staging, "replace", replace)


def file_in_the_way(w):
    with open(w.cache, "wb"):
        pass


def with_value(name, at, value, dtype=None):
    column = COLUMNS[name].astype(dtype) if dtype else COLUMNS[name].copy()
    column[at] = value
    return {name: column}


VALUES = {
    "unsorted": with_value("lat", 5, 10.0), "a NaN latitude": with_value("lat", 5, NAN), "latitude 86": with_value("lat", 11, 86),
    "latitude -86": with_value("lat", 0, -86), "a NaN longitude": with_value("lon", 5, NAN),
    "an endless longitude": with_value("lon", 5, INF), "longitude 180.5": with_value("lon", 5, 180.5),
    "longitude -181": with_value("lon", 5, -181), "identity 0": with_value("osm_id", 5, 0),
    "a negative identity": with_value("osm_id", 5, -7), "type 2": with_value("osm_type", 5, 2),
    "type -1": with_value("osm_type", 5, -1, np.int8), "identities as floats": {"osm_id": COLUMNS["osm_id"] * 1.0},
    "types as floats": {"osm_type": COLUMNS["osm_type"] * 1.0}, "types as truth values": {"osm_type": COLUMNS["osm_type"] > 0},
    "latitudes as float32": {"lat": COLUMNS["lat"].astype(np.float32)}, "latitudes in big endian": {"lat": COLUMNS["lat"].astype(">f8")},
    "identities as uint64": {"osm_id": COLUMNS["osm_id"].astype(np.uint64)}, "types as int64": {"osm_type": COLUMNS["osm_type"].astype(np.int64)},
    "unsorted, float32": {"lat": COLUMNS["lat"][::-1].astype(np.float32)}, "latitudes as text": {"lat": COLUMNS["lat"].astype("U8")},
    "objects": {"height": COLUMNS["height"].astype(object)}, "one longitude less": {"lon": COLUMNS["lon"][1:]},
    "one height less": {"height": COLUMNS["height"][1:]}, "a column of two dimensions": {"lon": COLUMNS["lon"].reshape(12, 1)},
    "a number for a column": {"lat": np.float64(1)}, "no longitudes": {"lon": None}, "no rotors": {"rotor_diameter": None},
    "good": {}, "a column more": {"other": np.arange(3)},
    "one turbine": {k: v[:1] for k, v in COLUMNS.items()}, "none": {k: v[:0] for k, v in COLUMNS.items()},
    "every second one": {k: np.asfortranarray(v[::2]) for k, v in COLUMNS.items()},
}
INDEX = {
    **{f"index: {name}": lambda change=change: indexed(**change) for name, change in VALUES.items()},
    "index: wrong values, a cache folder": lambda: indexed(cached=True, **VALUES["unsorted"]),
    "index: missing": lambda: index_file(None),
    "index: no npz": lambda: index_file(b"not an npz"),
    "index: an empty file": lambda: index_file(b""),
    "index: another hash": index_hash,
    "index: unpacked, then mapped": both_ways,
}
COPIES = {
    "copy: cut": lambda: copy_with(cut),
    "copy: cut, the last column": lambda: copy_with(cut, ("rotor_diameter",)),
    "copy: no NPY": lambda: copy_with(junk, ("lat", "height")),
    "copy: an empty file": lambda: copy_with(lambda path: open(path, "wb").close()),
    "copy: missing files": lambda: copy_with(os.remove, ("lon", "osm_type")),
    "copy: a full disk": lambda: no_copy(full_disk),
    "copy: a file where the folder goes": lambda: no_copy(file_in_the_way),
}


# --- the turbines of a window ----------------------------------------------------------------------------------------

BOXES = {
    "one degree": (41, -106, 42, -104), "on its corners": (41.125, -105.0, 41.25, -104.875), "just inside": (41.2, -104.99, 41.24, -104.9),
    "one point": (10.5, 5.0, 10.5, 5.0), "over the dateline": (10.0, 179.0, 11.0, -179.0), "over the dateline, narrow": (10.0, 179.75, 11.0, -179.75),
    "from -180": (-1.0, -180.0, 1.0, -179.0), "to 180": (-1.0, 179.0, 1.0, 180.0), "-180 to 180": (-1.0, -180.0, 1.0, 180.0),
    "180 to -180": (-1.0, 180.0, 1.0, -180.0), "180 to 180": (-1.0, 180.0, 1.0, 180.0), "from -180, wrapped": (-1.0, -180, 11, -181),
    "the poles": (-90, -180, 90, 180), "south over north": (42, -106, 41, -104), "empty sea": (20.0, -40.0, 30.0, -20.0),
    "a NaN south": (NAN, -106.0, 42.0, -104.0), "a NaN west": (41.0, NAN, 42.0, -104.0), "a NaN north": (41.0, -106.0, NAN, -104.0),
    "a NaN east": (41.0, -106.0, 42.0, NAN), "endless": (-INF, -INF, INF, INF),
    "NumPy bounds": tuple(np.float64(v) for v in (41, -106, 42, -104)), "NumPy bounds from -180": tuple(np.float64(v) for v in (-1, -180, 1, -179)),
    "NumPy bounds to 180, wrapped": tuple(np.float64(v) for v in (-1, 181, 11, 180)), "float32 bounds": tuple(np.float32(v) for v in (41, -106, 42, -104)),
    "truth values": (False, False, True, True), "words": ("41", "-106", "42", "-104"), "None": (None, -106, 42, -104),
}


def windows(**changes):
    """All twelve turbines, and which of them each window has."""
    with World() as w:
        w.index(**changes)
        every = plain(wt.near(-90, -180, 90, 180))
        found = {name: w.call(wt.near, *box) for name, box in BOXES.items()}
        return every, {name: got if isinstance(got, str) else [every.index(row) for row in got] for name, got in found.items()}


def windows_without_index():
    """The snapshot's turbine instead, asked with the same bounds (no other name for the longitude of +-180 here)."""
    with World() as w:
        path = os.path.join(w.dir, "phase1.json")
        data = document(HAPPY_JACK)
        w.set(wt, "DATA_PATH", path)
        w.set(wt, "DATA_SHA256", hashlib.sha256(data).hexdigest())
        with open(path, "wb") as fh:
            fh.write(data)
        found = {name: w.call(wt.near, *box) for name, box in {
            **BOXES, "on its corner": (41.5, -105.25, 41.5, -105.25), "wrapped, east of it": (41, 170, 42, -105.25),
            "wrapped, west of it": (41, -105.25, 42, -170), "wrapped, beside it": (41, -105, 42, -106)}.items()}
        return ([name for name, got in found.items() if len(got) == 1 and got[0][0] == wt.SELECTED_OSM_ID],
                {name: got for name, got in found.items() if got and isinstance(got, str)}, w.lines)


def made_up_windows():
    """2,000 turbines on a coarse net (many equal latitudes) and 300 windows, a digest."""
    state = [7]

    def dice(n):
        state[0] = (state[0] * 6364136223846793005 + 1442695040888963407) & 0xffffffffffffffff
        return (state[0] >> 33) % n

    def net(half, step):
        return (dice(2 * half // step + 1) * step - half) / 16

    rows = sorted((net(80 * 16, 8), net(180 * 16, 40)) for _ in range(2000))
    n = len(rows)
    sizes = [np.array([dice(1200) / 8 if dice(3) else NAN for _ in rows], np.float32) for _ in range(3)]
    with World() as w:
        w.index({"lat": np.array([r[0] for r in rows]), "lon": np.array([r[1] for r in rows]),
                 "osm_id": np.arange(1, n + 1, dtype=np.int64), "osm_type": np.array([dice(2) for _ in rows], np.uint8),
                 "height": sizes[0], "hub_height": sizes[1], "rotor_diameter": sizes[2]})
        found = []
        for _ in range(300):
            south, west = net(80 * 16, 8), net(180 * 16, 40)
            found.append(w.call(wt.near, south, west, south + dice(20) / 2, (west + dice(200) + 180) % 360 - 180))
        return sum(map(len, found)), hashlib.sha256(repr(found).encode()).hexdigest()[:24]


class Lock:
    """wt._index_lock that says when a thread comes to it."""

    def __init__(self):
        self.lock, self.came = threading.Lock(), threading.Semaphore(0)

    def __enter__(self):
        self.came.release()
        return self.lock.__enter__()

    def __exit__(self, *error):
        return self.lock.__exit__(*error)


def two_threads():
    """The second asks while the first unpacks: the index is read once."""
    lock, go, reads, got, real = Lock(), threading.Event(), [], [], wt._decompressed

    def slow():
        reads.append(1)
        go.wait(20)
        return real()

    with World() as w:
        w.index()
        w.set(wt, "_index_lock", lock)
        w.set(wt, "_decompressed", slow)
        threads = [threading.Thread(target=lambda: got.append(plain(wt.near(41, -106, 42, -104))), daemon=True)
                   for _ in range(2)]
        for t in threads:
            t.start()
        came = [lock.came.acquire(timeout=20) for _ in threads]
        go.set()
        for t in threads:
            t.join(20)
        return came, len(reads), len(got), got[0] == got[1], len(got[0])


def error_in_the_index():
    """An exception _index does not know goes up and leaves the lock free; the next call reads again."""
    with World() as w:
        w.index()

        def broken():
            raise RuntimeError("made up")

        with mock.patch.object(wt, "_decompressed", broken):
            said = w.call(wt.near, 41, -106, 42, -104)
        return said, wt._index_lock.locked(), len(wt.near(41, -106, 42, -104)), w.lines


NEAR = {
    "near: windows": windows,
    "near: windows, other types": lambda: windows(
        lat=COLUMNS["lat"].astype(np.float32), osm_type=COLUMNS["osm_type"].astype(np.int64)) == windows(),
    "near: windows without the index": windows_without_index,
    "near: made-up windows": made_up_windows,
    "near: two threads at once": two_threads,
    "near: an error goes up": error_in_the_index,
}


# --- the rows of a tile ----------------------------------------------------------------------------------------------

class Flat:
    """geotiles for a flat world: 65,536 m a degree, x east and y north of the frame's place."""

    @staticmethod
    def geodetic_to_world(frame, lat, lon, h=0.0):
        x = ((np.asarray(lon) - frame.lon0 + 180.0) % 360.0 - 180.0) * 65536.0
        return x, (np.asarray(lat) - frame.lat0) * 65536.0, np.zeros(np.shape(lat)) + h

    @staticmethod
    def world_to_geodetic(frame, pts):
        pts = np.asarray(pts, np.float64)
        return pts[:, 1] / 65536.0 + frame.lat0, pts[:, 0] / 65536.0 + frame.lon0, pts[:, 2]

    @staticmethod
    def info(x, y, z):
        return y + 0.5, x + 0.5, float(y), float(x), y + 1.0, x + 1.0


def frame_at(lat0, lon0):
    return types.SimpleNamespace(lat0=lat0, lon0=lon0)


FRAME = frame_at(41.0, -105.0)
STEP = 1 / 256                                      # (a road tile of 256 m in Flat's world)


def tile(frame, tx, ty, places, built=None, elev=None):
    """tile_turbines with an index of these places: near's bounds, the places asked for a height, and the rows."""
    places = sorted(places)
    n = len(places)
    asked, bounds, near = [], [], wt.near

    def height(lat, lon):
        asked.append((lat.tolist(), lon.tolist()))
        return 100.0 + np.arange(len(lat)) if elev is None else elev(lat, lon)

    def noted(*box):
        bounds.append(box)
        return near(*box)

    with World() as w:
        w.index({"lat": np.array([p[0] for p in places]), "lon": np.array([p[1] for p in places]),
                 "osm_id": np.arange(1, n + 1, dtype=np.int64), "osm_type": np.zeros(n, np.uint8),
                 **{name: np.full(n, NAN, np.float32) for name in ("height", "hub_height", "rotor_diameter")}})
        w.set(wt, "geotiles", Flat)
        w.set(wt, "near", noted)
        rows = w.call(wt.tile_turbines, frame, tx, ty, height, built)
        return {"bounds": bounds, "asked": asked, "faults": w.faults, "lines": w.lines, "rows": [
            (r["id"], r["x"], r["y"], r["z"], r["collide"]) for r in rows] if isinstance(rows, list) else rows}


CORNER = (41.0, -105.0)
INSIDE = [(41.0 + STEP / 4, -105.0 + STEP / 2), (41.0 + STEP / 2, -105.0 + STEP / 4)]
GEO = types.SimpleNamespace(gx=-105, gy=41, z=11, box=(0.0, 0.0, 512.0, 512.0))


def raises(error):
    def function(*_a):
        raise error
    return function


TILES = {
    "tile: two inside, one beside": lambda: tile(FRAME, 0, 0, INSIDE + [(41.0 + STEP / 2, -105.0 + 1.5 * STEP)]),
    "tile: on a corner, its four tiles": lambda: [tile(FRAME, tx, ty, [CORNER])["rows"] for tx in (-1, 0) for ty in (-1, 0)],
    "tile: on the west and the east border": lambda: [
        tile(FRAME, 0, 0, [(41.0 + STEP / 2, -105.0 + x)])["rows"] for x in (0.0, STEP)],
    "tile: none, no height asked": lambda: tile(FRAME, 3, 3, INSIDE),
    "tile: over the dateline": lambda: tile(frame_at(0.0, 180.0), 0, 0, [(STEP / 2, -180.0 + STEP / 2), (STEP / 2, 180.0)]),
    "tile: before the dateline": lambda: tile(frame_at(0.0, -180.0), -1, 0, [(STEP / 2, 180.0 - STEP / 2), (STEP / 2, 180.0)]),
    "tile: a geotile": lambda: tile(FRAME, GEO, None, INSIDE + [(41.5, -104.5), (41.0, -105.0)]),
    "tile: on built-up land": lambda: tile(FRAME, 0, 0, INSIDE, lambda lat, lon: lat == INSIDE[0][0]),
    "tile: unknown land cover": lambda: tile(FRAME, 0, 0, INSIDE, raises(ValueError("made up"))),
    "tile: no height": lambda: tile(FRAME, 0, 0, INSIDE, elev=raises(OSError("made up"))),
}


FEATURES = tuple(wt.Turbine(f"osm:node:{k}", 41.0 + k * STEP, -105.0, tags, k) for k, tags in enumerate((
    {}, {"height:hub": "50"}, {"rotor:diameter": "3"}, {"height": "90 m", "rotor:diameter": "60"})))


class Stop(BaseException):
    """The player ends the server (as KeyboardInterrupt does)."""


def rows(elev, features=FEATURES, **how):
    with World() as w:
        w.set(wt, "geotiles", Flat)
        try:
            got = w.call(lambda: wt.rows_for_features(FRAME, features, elev, **how))
        except Stop:
            got = "Stop"
        return got, w.faults, w.lines


def heights(*values):
    return rows(lambda _lat, _lon: values[0] if len(values) == 1 else list(values))


ROWS = {
    "rows: good": lambda: heights(10.0, 20.5, 30.0, -4.0),
    "rows: not to collide": lambda: [r["collide"] for r in rows(lambda _la, _lo: 1.0, collide=False)[0]],
    "rows: one height for all": lambda: [r["z"] for r in heights(7)[0]],
    "rows: one NaN": lambda: [heights(*v)[1:] + ([r["id"] for r in heights(*v)[0]],) for v in (
        (10.0, NAN, 30.0, 40.0), (10.0, 20.0, NAN, 40.0), (INF, 20.0, 30.0, 40.0), (NAN,) * 4)],
    "rows: another shape": lambda: [heights(1.0, 2.0), heights([1.0, 2.0, 3.0]), heights([[1.0]] * 2)],
    "rows: words and None": lambda: [heights("sea"), heights(None)],
    "rows: the sample fails": lambda: [rows(raises(error)) for error in (
        ValueError("made up"), OSError("made up"), KeyError("made up"), MemoryError("made up"))],
    "rows: a stop in the sample goes up": lambda: rows(raises(Stop())),
    "rows: no turbines, no height asked": lambda: [rows(raises(AssertionError("asked")), features) for features in ((), [])],
}

GROUPS = {"snapshot": SNAPSHOTS, "index": INDEX, "copy": COPIES, "near": NEAR, "tiles": TILES, "rows": ROWS}

RECORDED = {
    'snapshot: good, read once':
        ((('osm:node:1175681635', 41.5, -105.25, {'power': 'generator', 'generator:source': 'wind', 'height': '90'},
           3),),
         True, []),
    'snapshot: CRLF':
        ((('osm:node:1175681635', 41.5, -105.25, {'power': 'generator', 'generator:source': 'wind', 'height': '90'},
           3),),
         []),
    'snapshot: another hash':
        ((), ['WARNING wind turbine omitted: ValueError: Phase 1 OSM snapshot differs from its pinned fingerprint']),
    'snapshot: missing': ((), ['WARNING wind turbine omitted: OSError']),
    'snapshot: another turbine only':
        ((), ['WARNING wind turbine omitted: ValueError: Phase 1 snapshot must contain the selected turbine']),
    'snapshot: no JSON': ((), ['WARNING wind turbine omitted: JSONDecodeError']),
    'snapshot: not UTF-8': ((), ['WARNING wind turbine omitted: UnicodeDecodeError']),
    'snapshot: a list':
        ((), ['WARNING wind turbine omitted: ValueError: Phase 1 snapshot must contain the selected turbine']),
    'index: unsorted':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: a NaN latitude':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: latitude 86':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: latitude -86':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: a NaN longitude':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: an endless longitude':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: longitude 180.5':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: longitude -181':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: identity 0':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: a negative identity':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: type 2':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: type -1':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: identities as floats':
        (None, None, ['WARNING NO INDEX: ValueError: non-integer OSM identities']),
    'index: types as floats': (None, None, ['WARNING NO INDEX: ValueError: non-integer OSM identities']),
    'index: types as truth values':
        (None, None, ['WARNING NO INDEX: ValueError: non-integer OSM identities']),
    'index: latitudes as float32':
        ({'others': {'lat': ('<f4', (12,), '4fcbfb65c6678e30', False)}, 'missing': []}, None, []),
    'index: latitudes in big endian':
        ({'others': {'lat': ('>f8', (12,), '7ebc8d4b629f58ac', False)}, 'missing': []}, None, []),
    'index: identities as uint64':
        ({'others': {'osm_id': ('<u8', (12,), 'e45aa9f228973997', False)}, 'missing': []}, None, []),
    'index: types as int64':
        ({'others': {'osm_type': ('<i8', (12,), '30a734ff46892b82', False)}, 'missing': []}, None, []),
    'index: unsorted, float32':
        (None, None, ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: latitudes as text': (None, None, ['WARNING NO INDEX: TypeError']),
    'index: objects': (None, None, ['WARNING NO INDEX: ValueError']),
    'index: one longitude less':
        (None, None, ['WARNING NO INDEX: ValueError: invalid global turbine array lengths']),
    'index: one height less':
        (None, None, ['WARNING NO INDEX: ValueError: invalid global turbine array lengths']),
    'index: a column of two dimensions':
        (None, None, ['WARNING NO INDEX: ValueError: invalid global turbine array lengths']),
    'index: a number for a column': (None, None, ['WARNING NO INDEX: TypeError']),
    'index: no longitudes': (None, None, ['WARNING NO INDEX: KeyError']),
    'index: no rotors': (None, None, ['WARNING NO INDEX: KeyError']),
    'index: good': ({'others': {}, 'missing': []}, None, []),
    'index: a column more': ({'others': {}, 'missing': []}, None, []),
    'index: one turbine':
        ({'others': {'lat': ('<f8', (1,), '738acd806167d023', False),
                     'lon': ('<f8', (1,), 'af5570f5a1810b7a', False),
                     'osm_id': ('<i8', (1,), 'd887072fab2f9e64', False),
                     'osm_type': ('|u1', (1,), '6e340b9cffb37a98', False),
                     'height': ('<f4', (1,), 'ef1eaf26cea96eb1', False),
                     'hub_height': ('<f4', (1,), 'ef1eaf26cea96eb1', False),
                     'rotor_diameter': ('<f4', (1,), 'ef1eaf26cea96eb1', False)},
          'missing': []},
         None, []),
    'index: none': (None, None, ['WARNING NO INDEX: ValueError: invalid global turbine array lengths']),
    'index: every second one':
        ({'others': {'lat': ('<f8', (6,), '613baf53c6b1c2a2', False),
                     'lon': ('<f8', (6,), 'a6be9b281947ea37', False),
                     'osm_id': ('<i8', (6,), '0dbe88d1127ee2d4', False),
                     'osm_type': ('|u1', (6,), 'b0f66adc83641586', False),
                     'height': ('<f4', (6,), '2794d6c7f77bdedd', False),
                     'hub_height': ('<f4', (6,), 'de24a2d0819df62d', False),
                     'rotor_diameter': ('<f4', (6,), 'd22366cddbcf2648', False)},
          'missing': []},
         None, []),
    'index: wrong values, a cache folder':
        (None,
         ['height.npy', 'hub_height.npy', 'lat.npy', 'lon.npy', 'osm_id.npy', 'osm_type.npy', 'rotor_diameter.npy'],
         ['WARNING NO INDEX: ValueError: invalid coordinates, order or OSM identities']),
    'index: missing': (None, ['WARNING NO INDEX: OSError']),
    'index: no npz': (None, ['WARNING NO INDEX: ValueError']),
    'index: an empty file': ('EOFError', []),
    'index: another hash':
        ((None, None), None, True,
         ['WARNING NO INDEX: ValueError: global turbine index differs from its source fingerprint']),
    'index: unpacked, then mapped':
        (True, True,
         {'lat': ('<f8', (12,), 'ecd164ff4ba285c5', False),
          'lon': ('<f8', (12,), '113429ab7aebc2ad', False),
          'osm_id': ('<i8', (12,), 'e45aa9f228973997', False),
          'osm_type': ('|u1', (12,), '877bb339b53a0ac2', False),
          'height': ('<f4', (12,), '4d1bf7ede4636ebe', False),
          'hub_height': ('<f4', (12,), '9ec5f63ecc9a5030', False),
          'rotor_diameter': ('<f4', (12,), '1208510c4f7a1d6e', False)},
         ['height.npy', 'hub_height.npy', 'lat.npy', 'lon.npy', 'osm_id.npy', 'osm_type.npy', 'rotor_diameter.npy'],
         True, 3, []),
    'copy: cut':
        (True, [], True,
         ['height.npy', 'hub_height.npy', 'lat.npy', 'lon.npy', 'osm_id.npy', 'osm_type.npy', 'rotor_diameter.npy'],
         []),
    'copy: cut, the last column':
        (True, [], True,
         ['height.npy', 'hub_height.npy', 'lat.npy', 'lon.npy', 'osm_id.npy', 'osm_type.npy', 'rotor_diameter.npy'],
         []),
    'copy: no NPY':
        (True, [], True,
         ['height.npy', 'hub_height.npy', 'lat.npy', 'lon.npy', 'osm_id.npy', 'osm_type.npy', 'rotor_diameter.npy'],
         []),
    'copy: an empty file':
        (True, [], True,
         ['height.npy', 'hub_height.npy', 'lat.npy', 'lon.npy', 'osm_id.npy', 'osm_type.npy', 'rotor_diameter.npy'],
         []),
    'copy: missing files':
        (True, ['lon', 'osm_type'], True,
         ['height.npy', 'hub_height.npy', 'lat.npy', 'lon.npy', 'osm_id.npy', 'osm_type.npy', 'rotor_diameter.npy'],
         []),
    'copy: a full disk':
        ({'others': {}, 'missing': []}, ['lat.npy', 'lon.npy', 'osm_id.npy.tmp'], False,
         ['DEBUG wind turbine index copy not written: OSError: made up']),
    'copy: a file where the folder goes':
        ({'others': {}, 'missing': []}, None, False, ['DEBUG wind turbine index copy not written: OSError']),
    'near: windows':
        ((('osm:node:101000000000', -85.0, 0.0, {}, 0),
          ('osm:way:102000000000', -33.5, 151.0, {'height': '120.0', 'height:hub': '80.0', 'rotor:diameter': '77.0'},
           0),
          ('osm:node:103000000000', 0.0, -180.0, {'rotor:diameter': '9.0'}, 0),
          ('osm:way:104000000000', 0.0, 180.0, {'height:hub': '60.0'}, 0),
          ('osm:node:105000000000', 10.25, 179.5, {'rotor:diameter': '33.29999923706055'}, 0),
          ('osm:way:106000000000', 10.25, -179.5, {'height': '99.5'}, 0),
          ('osm:node:107000000000', 10.5, 5.0, {'height:hub': '14.0'}, 0),
          ('osm:way:108000000000', 41.125, -105.0,
           {'height': '140.0', 'height:hub': '100.0', 'rotor:diameter': '112.0'}, 0),
          ('osm:node:109000000000', 41.125, -104.875, {}, 0),
          ('osm:way:110000000000', 41.25, -105.0, {'height': '7.0', 'height:hub': '16.0', 'rotor:diameter': '20.0'}, 0),
          ('osm:node:111000000000', 55.0, 8.5, {'height': '0.10000000149011612', 'height:hub': '45.0'}, 0),
          ('osm:way:112000000000', 85.0, 0.0, {'rotor:diameter': '101.0'}, 0)),
         {'one degree': [7, 8, 9],
          'on its corners': [7, 8, 9],
          'just inside': [],
          'one point': [6],
          'over the dateline': [4, 5],
          'over the dateline, narrow': [],
          'from -180': [2, 3],
          'to 180': [2, 3],
          '-180 to 180': [2, 3],
          '180 to -180': [2, 3],
          '180 to 180': [2, 3],
          'from -180, wrapped': [2, 3, 4, 5, 6],
          'the poles': [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11],
          'south over north': [],
          'empty sea': [],
          'a NaN south': [],
          'a NaN west': [7, 8, 9],
          'a NaN north': [7, 8, 9],
          'a NaN east': [7, 8, 9],
          'endless': [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11],
          'NumPy bounds': [7, 8, 9],
          'NumPy bounds from -180': [2, 3],
          'NumPy bounds to 180, wrapped': [2, 3, 4, 5, 6],
          'float32 bounds': [7, 8, 9],
          'truth values': [],
          'words': 'TypeError',
          'None': 'TypeError'}),
    'near: windows, other types': True,
    'near: windows without the index':
        (['one degree', 'the poles', 'a NaN west', 'a NaN east', 'endless', 'NumPy bounds', 'float32 bounds',
          'on its corner', 'wrapped, east of it', 'wrapped, west of it'],
         {'words': 'TypeError', 'None': 'TypeError'}, ['WARNING NO INDEX: OSError']),
    'near: made-up windows': (5485, '4e4d9d64e09760a0d5117001'),
    'near: two threads at once': ([True, True], 1, 2, True, 3),
    'near: an error goes up': ('RuntimeError: made up', False, 3, []),
    'tile: two inside, one beside':
        {'bounds': [(40.9999999, -105.0, 41.00390635, -104.99609375)],
         'asked': [([41.0009765625, 41.001953125], [-104.998046875, -104.9990234375])],
         'faults': 0,
         'lines': [],
         'rows': [('osm:node:1', 128.0, 64.0, 100.0, True), ('osm:node:2', 64.0, 128.0, 101.0, True)]},
    'tile: on a corner, its four tiles': [[], [], [], [('osm:node:1', 0.0, 0.0, 100.0, True)]],
    'tile: on the west and the east border': [[('osm:node:1', 0.0, 128.0, 100.0, True)], []],
    'tile: none, no height asked':
        {'bounds': [(41.01171865, -104.98828125, 41.0156251, -104.984375)],
         'asked': [],
         'faults': 0,
         'lines': [],
         'rows': []},
    'tile: over the dateline':
        {'bounds': [(-1e-07, -180.0, 0.00390635, -179.99609375)],
         'asked': [([0.001953125, 0.001953125], [-179.998046875, 180.0])],
         'faults': 0,
         'lines': [],
         'rows': [('osm:node:1', 128.0, 128.0, 100.0, True), ('osm:node:2', 0.0, 128.0, 101.0, True)]},
    'tile: before the dateline':
        {'bounds': [(-1e-07, 179.99609375, 0.00390635, -180.0)],
         'asked': [([0.001953125], [179.998046875])],
         'faults': 0,
         'lines': [],
         'rows': [('osm:node:1', -128.0, 128.0, 100.0, True)]},
    'tile: a geotile':
        {'bounds': [(41.0, -105.0, 42.0, -104.0)],
         'asked': [([41.0, 41.0009765625, 41.001953125], [-105.0, -104.998046875, -104.9990234375])],
         'faults': 0,
         'lines': [],
         'rows': [('osm:node:1', 0.0, 0.0, 100.0, True), ('osm:node:2', 128.0, 64.0, 101.0, True),
                  ('osm:node:3', 64.0, 128.0, 102.0, True)]},
    'tile: on built-up land':
        {'bounds': [(40.9999999, -105.0, 41.00390635, -104.99609375)],
         'asked': [([41.001953125], [-104.9990234375])],
         'faults': 0,
         'lines': [],
         'rows': [('osm:node:2', 64.0, 128.0, 100.0, True)]},
    'tile: unknown land cover':
        {'bounds': [(40.9999999, -105.0, 41.00390635, -104.99609375)],
         'asked': [([41.0009765625, 41.001953125], [-104.998046875, -104.9990234375])],
         'faults': 0,
         'lines': ['DEBUG wind turbine land cover: ValueError: ValueError: made up',
                   'DEBUG wind turbine land cover: ValueError: ValueError: made up'],
         'rows': [('osm:node:1', 128.0, 64.0, 100.0, True), ('osm:node:2', 64.0, 128.0, 101.0, True)]},
    'tile: no height':
        {'bounds': [(40.9999999, -105.0, 41.00390635, -104.99609375)],
         'asked': [([41.0009765625, 41.001953125], [-104.998046875, -104.9990234375])],
         'faults': 1,
         'lines': ['DEBUG wind turbine terrain unavailable: OSError: made up'],
         'rows': []},
    'rows: good':
        ([{'id': 'osm:node:0',
           'lat': 41.0,
           'lon': -105.0,
           'x': 0.0,
           'y': 0.0,
           'z': 10.0,
           'yaw': 0.0,
           'scale': 1.0,
           'dimensions': {'basis': 'model_default',
                          'hub_height_m': 101.410286,
                          'rotor_diameter_m': 69.158482,
                          'tip_height_m': 135.989527,
                          'scale': 1.0},
           'osm_version': 0,
           'collide': True},
          {'id': 'osm:node:1',
           'lat': 41.00390625,
           'lon': -105.0,
           'x': 0.0,
           'y': 256.0,
           'z': 20.5,
           'yaw': 0.0,
           'scale': 0.49304663237021146,
           'dimensions': {'basis': 'osm:height:hub',
                          'hub_height_m': 50.0,
                          'rotor_diameter_m': 34.09835664993589,
                          'tip_height_m': 67.04917832496795,
                          'scale': 0.49304663237021146},
           'osm_version': 1,
           'collide': True},
          {'id': 'osm:node:3',
           'lat': 41.01171875,
           'lon': -105.0,
           'x': 0.0,
           'y': 768.0,
           'z': -4.0,
           'yaw': 0.0,
           'scale': 0.8675725415719795,
           'dimensions': {'basis': 'osm:rotor:diameter',
                          'hub_height_m': 87.98077956656132,
                          'rotor_diameter_m': 60.0,
                          'tip_height_m': 117.98077956656134,
                          'scale': 0.8675725415719795},
           'osm_version': 3,
           'collide': True}],
         0, []),
    'rows: not to collide': [False, False, False],
    'rows: one height for all': [7.0, 7.0, 7.0],
    'rows: one NaN':
        [(1, [], ['osm:node:0', 'osm:node:3']), (1, [], ['osm:node:0', 'osm:node:1', 'osm:node:3']),
         (1, [], ['osm:node:1', 'osm:node:3']), (1, [], [])],
    'rows: another shape':
        [([], 1, ['DEBUG wind turbine terrain unavailable: ValueError']),
         ([], 1, ['DEBUG wind turbine terrain unavailable: ValueError']),
         ([], 1, ['DEBUG wind turbine terrain unavailable: ValueError'])],
    'rows: words and None': [([], 1, ['DEBUG wind turbine terrain unavailable: ValueError']), ([], 1, [])],
    'rows: the sample fails':
        [([], 1, ['DEBUG wind turbine terrain unavailable: ValueError: made up']),
         ([], 1, ['DEBUG wind turbine terrain unavailable: OSError: made up']),
         ([], 1, ['DEBUG wind turbine terrain unavailable: KeyError']),
         ([], 1, ['DEBUG wind turbine terrain unavailable: MemoryError: made up'])],
    'rows: a stop in the sample goes up': ('Stop', 0, []),
    'rows: no turbines, no height asked': [([], 0, []), ([], 0, [])],
}


class Guarded:
    """The real native module; the calls of the files' steps take plain values only: with a file or a lock among them,
    a wait could run under a native call."""
    PLAIN = ("wt_check_digest", "wt_check_selection", "wt_mirror_key", "wt_reusable")

    def __init__(self):
        self.called = set()

    def __getattr__(self, name):
        value = getattr(fast._ef, name)
        if not callable(value):
            return value

        def call(*args):
            if name in self.PLAIN:
                refuse_callbacks(args)
            self.called.add(name)
            # (two_threads' own Lock: there the other thread may hold it)
            if not isinstance(wt._index_lock, Lock) and wt._index_lock.locked() and name not in (*self.PLAIN, "wt_validate"):
                raise AssertionError(f"{name} under the index's lock")
            return value(*args)
        return call


@unittest.skipUnless(NEW, f"needs the native module 742 with WIND_TURBINE_ABI {ABI}")
class PortTest(unittest.TestCase):
    maxDiff = None

    def same(self, group):
        guard = Guarded()
        with mock.patch.object(wt, "_wt_api", guard):
            for name, case in GROUPS[group].items():
                with self.subTest(name):
                    self.assertEqual(case(), RECORDED[name])
        return guard.called

    def test_the_snapshot(self):
        self.assertLessEqual({"wt_check_digest", "wt_check_selection"}, self.same("snapshot"))

    def test_the_index(self):
        self.assertLessEqual({"wt_check_digest", "wt_validate", "wt_reusable", "wt_mirror_key"}, self.same("index"))

    def test_the_caches_copy(self):
        self.same("copy")

    def test_near(self):
        self.assertLessEqual({"wt_near", "wt_snapshot_near"}, self.same("near"))

    def test_the_turbines_of_a_tile(self):
        self.assertLessEqual({"wt_tile_bounds", "wt_tile_owned"}, self.same("tiles"))

    def test_the_rows(self):
        self.assertIn("wt_rows_for_features", self.same("rows"))

    def test_every_answer_is_asked(self):
        self.assertEqual(set(RECORDED), {name for cases in GROUPS.values() for name in cases})

    def test_a_failed_sample_is_freed_at_once(self):
        """Its traceback holds rows_for_features' frame: kept in a local of that frame, the error, the features and the
        elevation function would stay until the garbage collector runs."""
        class Failed(Exception):
            pass

        seen = []

        def elev(_lat, _lon):
            error = Failed("made up")
            seen.append(weakref.ref(error))
            try:
                raise error
            finally:
                del error           # (this frame's own)

        collects = gc.isenabled()
        gc.disable()
        try:
            with World() as w:
                self.assertEqual((wt.rows_for_features(FRAME, FEATURES, elev), w.faults), ([], 1))
                self.assertIsNone(seen[0]())
        finally:
            if collects:
                gc.enable()


class ModuleTest(unittest.TestCase):
    """windturbines.py and its native module from different sources."""

    def test_another_module_is_refused_before_a_file_is_touched(self):
        def poison(*_a, **_k):
            raise AssertionError("asked")

        calls = {"_load": wt._load, "_mirror_dir": wt._mirror_dir, "_decompressed": wt._decompressed, "_index": wt._index,
                 "near": lambda: wt.near(0, 0, 1, 1), "tile_turbines": lambda: wt.tile_turbines(FRAME, 0, 0, poison),
                 "rows_for_features": lambda: wt.rows_for_features(FRAME, FEATURES, poison)}
        with World():
            for have in (None, 1, 2, 4):
                marker = {} if have is None else {"WIND_TURBINE_ABI": have}
                # (the two road_swap names: fast.require asks for them too)
                module = types.SimpleNamespace(VERSION=742, road_swap_snapshot=lambda: None, ROAD_SWAP_SNAPSHOT_VERSION=2,
                                               **marker)
                for name, call in calls.items():
                    with self.subTest(name, have=have), mock.patch.object(fast, "_ef", module), \
                            mock.patch.object(wt, "_wt_api", None), mock.patch("builtins.open", poison), \
                            self.assertRaisesRegex(fast.NativeMissing, f"WIND_TURBINE_ABI {ABI}, .* has {have or 'none'}"):
                        call()

    @unittest.skipIf(getattr(fast._ef, "VERSION", 0) < 742, "needs a native module of 742 or newer")
    def test_module_742_has_the_steps(self):
        """A 742 built before PR #2433 passes the version check: it must not turn the tests above into skips."""
        self.assertEqual(getattr(fast._ef, "WIND_TURBINE_ABI", None), ABI)


if __name__ == "__main__":
    if OLD:
        assert Path(wt.__file__).resolve().parent == Path(OLD).resolve() == Path(fast._ef.__file__).resolve().parent
        print("RECORDED = {")
        for name, case in ((name, case) for cases in GROUPS.values() for name, case in cases.items()):
            text = pprint.pformat(case(), width=112, compact=True, sort_dicts=False)
            print(f"    {name!r}: {text}," if len(name + text) < 100 and "\n" not in text else
                  f"    {name!r}:\n        " + text.replace("\n", "\n        ") + ",")
        print("}")
    else:
        unittest.main()
