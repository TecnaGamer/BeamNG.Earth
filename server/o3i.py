"""open3dEarth's instruction files: detailed buildings for the places whose files are in a local folder.

open3dEarth (a project of its own) publishes a small area as files of drawing instructions: a building is its walls,
its roof and the list of its windows, doors and trim, a few hundred bytes. BNE_O3I_DIR names a folder with one such
site; the native library (native/o3i, built by tools/build_o3i.py) checks the files against their digests and turns
them into meshes. The files are the only source: nothing made from them is written but the mean colours of their
textures (Colours, in the cache folder).

The map decides which buildings stand, the files how those they know look. match_layer pairs a map building with the
files' one by its OpenStreetMap id and takes it only when everything in LIMITS holds: the same outline, no road in
it, a whole roof, BNE's ground at its foot. Any other stays BNE's own, and stats counts why. A building taken is drawn
from the files near the car (draw); its far mesh is still BNE's own, at the files' height and colours (attrs, finish).

    BNE_O3I_DIR     the site's folder (unset: nothing here is loaded, every tile and key as without it)
    BNE_O3I_VERTS   the vertices the files' buildings of a tile may have before the largest get their plain form
    BNE_O3I_PIN     set by the server itself (freeze): the build this run reads, or "off"
    BNE_O3I_PLACE   set by the server itself (freeze): where that site is

The files' "level" frame is a geotiles.WorldFrame at the site's latitude and longitude, its z BNE's z. Every test of
match_layer is made in it, so a building near a tile's edge gets the same answer from both tiles.

A failure that may pass (a file missing or cut short) draws BNE's building and marks the tile as not to be kept
(revisit.fault). An answer that the same files will always give is kept, also that they hold too much for one call: the
library counts what it unpacks and refuses in time, for running out of memory would end the process.
"""
import ctypes
import functools
import hashlib
import io
import json
import logging
import math
import os
import re
import sys
import threading
import time
from collections import OrderedDict

import numpy as np

import dmath
import fast
import geodesy
import geotiles
import landmarks
import revisit
from polygon import contains_points

log = logging.getLogger("earthd.o3i")

RULES = 2               # raised when this module gives another building, look or place for the same files


def _verts(text, default=560000):
    """BNE_O3I_VERTS as a number: a whole one, 0 or more, else the default, and said so."""
    if text is None:
        return default
    try:
        n = int(text.strip())
        if n >= 0:
            return n
    except ValueError:
        pass
    log.warning("instruction files: BNE_O3I_VERTS is no whole number of 0 or more, %d instead", default)
    return default


VERTS = _verts(os.environ.get("BNE_O3I_VERTS"))     # vertices of the files' buildings of one match at most ...
SHAPE_MIN_VERTS = 60000         # ... and of one shape, unless the tile's buildings do not fit its shapes (shape_verts)
SHAPE_WARN_VERTS = 140000       # a shape over this is said in the log
ABI = 2                         # the library's interface (o3i_abi)
OPS = {"info": 1, "near": 2, "list": 3, "mesh": 4}
MESH_ITEMS = 4096               # buildings of one MESH call at most (the library's own cap)
MEMO_ANSWERS = 64               # answers a Site keeps at most ...
MEMO_BYTES = 32 << 20           # ... and their size together
CELL_M = 128.0                  # the files' cells that hold buildings
FAR_M = 100000.0                # a frame this far from the site is not asked about (the other side of the Earth maps
                                # onto it too: WorldFrame's plane)
RETRY_S = 30.0                  # s before a site or a texture that could not be read is tried again

# When a map building takes the files' one: match_layer tests them in this order, the first that fails is counted
LIMITS = {
    "extent": 200.0,            # m: the outline's box corner to corner (caps; it bounds what a tile reads: KEY_PAD_M)
    "step": 1.0,                # m between the points on the two outlines ...
    "near": 0.5,                # ... each this near the other outline ...
    "share": 0.95,              # ... for this share of either ...
    "off": 1.5,                 # ... and none further from it than this: a wing only one side knows
    "road": 1.0,                # m a road's lanes may reach into the outline
    "closure": 0.010,           # m: the wall's lowest edges close into a ring
    "area": 4.0,                # m2 of footprint at least
    "cover": (0.97, 1.10),      # the roof's plan area / the footprint's
    "seat": 1.0,                # m between BNE's median ground on the outline and the files' ground
    "skirt": 3.0,               # m of BNE's lowest ground on the outline under the files' base: as far down as the near
                                # walls go (native/o3i SKIRT_M)
    "verts": 140000,            # vertices in full form
    "down": 20.0,               # m a mesh may reach under its base ...
    "up": 200.0,                # ... and over it ...
    "out": 5.0,                 # ... and out of its footprint's box
}
CENTRE_M = 50.0                 # a files' building is looked for in the cells this near its map outline's box centre
KEY_PAD_M = LIMITS["extent"] / 2 + 25.0 + CENTRE_M     # m round a tile its key covers: a long building reaching into it
                                # (buildings.PIECE_LEN_M) with its centre outside, and the cells that one is looked for in

FLAT_RISE_M = 0.8               # a roof rising less than this over its eave is drawn flat from afar
OWN_FORMS = {"roof", "carport", "shelter", "bridge", "tower", "chimney", "cooling_tower", "storage_tank", "tank", "silo",
             "grain_silo", "gasometer", "digester", "greenhouse"}    # classes BNE draws as another thing than walls
# the texture of a roof lighter than BNE's dark ones: a vertex colour makes nothing lighter (native/o3i material.rs)
LIGHTER = {"bne_bld_roof_flat": "bne_bld_panel", "bne_bld_roof_slate": "bne_bld_roof_shingle"}
MAP_RE = re.compile(r"materials/([0-9a-f]{32})\.(?:webp|png|jpe?g)")
MAP_BYTES = 16 << 20            # a texture's file at most ...
MAP_PIXELS = 4096 * 4096        # ... and its pixels: a few bytes can hold a picture of gigabytes
MAP_FORMATS = ("WEBP", "PNG", "JPEG")       # (Pillow starts other programs for some it knows)
OSM_RE = re.compile(r"([wr])([1-9][0-9]*)(?:@.*)?")
KEY_RE = re.compile(r"(way|relation)/([1-9][0-9]*)")
SOURCE = "org.osm.overpass"


# --------------------------------------------------------------------------------------------------- the library

class Buf(ctypes.Structure):
    _fields_ = [("ptr", ctypes.POINTER(ctypes.c_uint8)), ("len", ctypes.c_size_t), ("cap", ctypes.c_size_t)]


# (name, result, arguments) of the C interface
C_CALLS = (("o3i_abi", ctypes.c_uint32, ()),
           ("o3i_open", ctypes.c_int32, (ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_uint64),
                                         ctypes.POINTER(Buf))),
           ("o3i_call", ctypes.c_int32, (ctypes.c_uint64, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t,
                                         ctypes.POINTER(Buf))),
           ("o3i_free", None, (ctypes.POINTER(Buf),)),
           ("o3i_close", None, (ctypes.c_uint64,)))


class Refused(Exception):
    """The files (or a request) are no good: the same answer every time."""


class Unread(Exception):
    """Not to be had now: a file missing or not its digest, a panic."""


def _load():
    """The library with the C interface: earthfast when it has it, else native/o3i/o3i_native (a
    checkout's own build: outside server, which tools/package.py packs whole). Refused: none."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (getattr(fast._ef, "__file__", None),
                 os.path.join(os.path.dirname(here), "native", "o3i",
                              "o3i_native" + (".dll" if sys.platform == "win32" else ".so"))):
        if not path or not os.path.isfile(path):
            continue
        try:
            lib = ctypes.CDLL(path)
            for name, result, args in C_CALLS:
                fn = getattr(lib, name)
                fn.restype, fn.argtypes = result, list(args)
        except (OSError, AttributeError):
            continue
        return lib
    raise Refused("its native library is not built (tools/build_o3i.py)")


def _answer(lib, code, buf):
    """The bytes of a call's answer, its buffer given back; Refused / Unread for the codes that are not 0."""
    try:
        got = ctypes.string_at(buf.ptr, buf.len) if buf.ptr and buf.len else b""
    finally:
        lib.o3i_free(ctypes.byref(buf))
    if code == 0:
        return got
    why = got.decode("utf-8", "replace")[:300] or f"code {code}"
    raise (Refused if code in (1, 3) else Unread)(why)


def _parse(blob):
    """(the reply's JSON, {name: array}) of a reply blob; Refused when it is not one."""
    try:
        n = int.from_bytes(blob[4:8], "little")
        if blob[:4] != b"O3IB" or 8 + n > len(blob):
            raise ValueError("not a reply")
        head = json.loads(blob[8:8 + n].decode("utf-8"))
        base = (8 + n + 7) // 8 * 8
        arrays = {}
        for name, (dtype, shape, at) in head.get("arrays", {}).items():
            dt = np.dtype(dtype).newbyteorder("<")
            count = math.prod(int(v) for v in shape)
            arrays[name] = np.frombuffer(blob, dt, count, base + int(at)).reshape(shape) if count \
                else np.zeros(shape, dt)
        return head, arrays
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        raise Refused(f"a reply of the native library is not readable ({type(e).__name__})") from None


class Site:
    """One pinned build of the files, opened in this process."""

    def __init__(self, folder, pin=None):
        """pin: "<area>:<sha256>", or None for the site's latest."""
        self.folder = folder
        self._lib = _load()
        if self._lib.o3i_abi() != ABI:
            raise Refused(f"its native library speaks interface {self._lib.o3i_abi()}, this server {ABI}: build it again "
                          "(tools/build_o3i.py)")
        area, sha = pin.rsplit(":", 1) if pin else (None, None)
        req = json.dumps({"dir": folder, "area": area, "pin": sha}).encode()
        handle, buf = ctypes.c_uint64(0), Buf()
        code = self._lib.o3i_open(req, len(req), ctypes.byref(handle), ctypes.byref(buf))
        _answer(self._lib, code, buf)
        self._handle = handle.value
        head, _ = self.call("info", {})
        try:
            self.pin = f"{head['area']}:{head['pin']}"
            self.ident = (int(head["rules"]), str(head["frame"]), str(head["tables"]), str(head["materials_sha256"]))
            self.level = geotiles.WorldFrame(float(head["lat0"]), float(head["lon0"]))
            self.box = tuple(float(v) for v in head["box"])
            self.materials = {str(n): (m, tuple(float(v) for v in c)) for n, m, c in head["materials"]}
            self.cells = {str(k): tuple(float(v) for v in r) for k, r in head["cells"].items()}
        except (KeyError, TypeError, ValueError) as e:
            raise Refused(f"the native library's description of the site is not complete ({type(e).__name__} {e})") from None
        self.colours = Colours(self)
        self._memo, self._memo_bytes = OrderedDict(), 0     # {(operation, box): (its answer, its size)}
        self._lock = threading.Lock()

    def close(self):
        handle, self._handle = self._handle, None
        if handle is not None:
            self._lib.o3i_close(handle)

    def raw(self, op, req):
        """The reply blob of one operation."""
        body, buf = json.dumps(req, allow_nan=False).encode(), Buf()
        code = self._lib.o3i_call(self._handle, OPS[op], body, len(body), ctypes.byref(buf))
        return _answer(self._lib, code, buf)

    def call(self, op, req):
        """(JSON, arrays) of one operation."""
        return _parse(self.raw(op, req))

    def asked(self, op, box):
        """call for a box (e0, n0, e1, n1) in level metres, the last answers kept (a near and a far tile's, a tile's key
        and its build); a failure is not kept."""
        key = (op, tuple(float(v) for v in box))
        with self._lock:
            if key in self._memo:
                self._memo.move_to_end(key)
                return self._memo[key][0]
        blob = self.raw(op, {"box": list(key[1])})
        got = _parse(blob)
        with self._lock:
            self._memo_bytes += len(blob) - self._memo.pop(key, (None, 0))[1]       # (another thread's, meanwhile)
            self._memo[key] = got, len(blob)
            while len(self._memo) > MEMO_ANSWERS or self._memo_bytes > MEMO_BYTES:
                self._memo_bytes -= self._memo.popitem(last=False)[1][1]
        return got


_site, _site_for, _site_at = None, None, 0.0
_site_lock = threading.Lock()


def freeze(log):
    """Once in the server, before its workers start: opens the site BNE_O3I_DIR names and decides the build this run
    reads (BNE_O3I_PIN, which the workers inherit, with BNE_O3I_PLACE), or "off" with one warning when it cannot be
    used."""
    global _site, _site_for
    folder = os.environ.get("BNE_O3I_DIR")
    if not folder:
        return
    try:
        got = Site(folder)
    except (Refused, Unread) as e:
        os.environ["BNE_O3I_PIN"] = "off"
        os.environ.pop("BNE_O3I_PLACE", None)
        log.warning("instruction files: off for this run, BeamNG.Earth's own buildings everywhere: %s", e)
        return
    os.environ["BNE_O3I_PIN"] = got.pin
    os.environ["BNE_O3I_PLACE"] = " ".join(repr(float(v)) for v in (got.level.lat0, got.level.lon0, *got.box))
    with _site_lock:
        _site, _site_for = got, (folder, got.pin)
    log.info("instruction files: area %s, build %s, at most %d vertices a tile", *got.pin.rsplit(":", 1), VERTS)
    import shells
    if shells.ON:
        log.warning("instruction files: not used while BNE_WATERTIGHT is on, BeamNG.Earth's own buildings everywhere")


def _frozen():
    import shells
    if shells.ON:       # (it would close the walls' window openings, over the panes behind them)
        return None
    folder, pin = os.environ.get("BNE_O3I_DIR"), os.environ.get("BNE_O3I_PIN")
    return (folder, pin) if folder and pin and pin != "off" else None


@functools.lru_cache(maxsize=1)
def _place(text):
    """(level frame, level box) of a BNE_O3I_PLACE."""
    lat0, lon0, *box = (float(v) for v in text.split())
    return geotiles.WorldFrame(lat0, lon0), tuple(box)


def site():
    """This process's Site at exactly the frozen build, opened at the first ask; None: off, or not to be had now (a
    fault then: what is built meanwhile is not kept)."""
    global _site, _site_for, _site_at
    want = _frozen()
    if want is None:
        return None
    with _site_lock:
        if _site_for != want:
            _site, _site_for, _site_at = None, want, -math.inf
        if _site is None and time.monotonic() - _site_at >= RETRY_S:
            try:
                _site = Site(*want)
            except (Refused, Unread) as e:
                log.warning("instruction files: not readable now, BeamNG.Earth's own buildings instead: %s", e)
                _site_at = time.monotonic()
        got = _site
    if got is None:
        revisit.fault()
    return got


# ------------------------------------------------------------------------------------------------- the textures' means

def _linear(v):
    return v / 12.92 if v <= 0.04045 else dmath.pow((v + 0.055) / 1.055, 2.4)


def _srgb(v):
    return v * 12.92 if v <= 0.0031308 else 1.055 * dmath.pow(v, 1 / 2.4) - 0.055


class Colours:
    """The mean colour of each material's texture (tints) and of each cell of the facade sheet (cells), 0..1 as stored
    in the images. Kept in <cache>/o3i, a file that is used only when its own digest and its materials' are right;
    otherwise the images are read again: the colours never depend on it."""

    ATLAS = "o3e_v_gen_detail"

    def __init__(self, site):
        self.site = site
        self._got, self._short, self._at = None, True, -math.inf
        self._lock = threading.Lock()

    def get(self):
        """(tints, cells): name -> [r, g, b]. A texture that cannot be read is left out (needed)."""
        with self._lock:
            if self._got is None or (self._short and time.monotonic() - self._at >= RETRY_S):
                self._got = self._cached()
                self._short = self._got is None
                if self._short:
                    self._got, self._short = self._measured()
                    self._at = time.monotonic()
                    if not self._short:
                        self._keep()
            return self._got

    def needed(self, names, tints):
        """A fault where one of the materials used has a texture that is not in tints. (Another one's does not matter: a
        site has many that no building shows, and every tile near it would be built again at each visit.)"""
        if any(n not in tints and self.site.materials.get(n, (None,))[0] for n in names):
            revisit.fault()

    def shown(self, name):
        """The colour (0..1) material `name` shows: its texture's mean times the files' own colour, which is linear."""
        colour = self.site.materials.get(name, (None, (1.0, 1.0, 1.0)))[1]
        tints = self.get()[0]
        self.needed((name,), tints)
        mean = tints.get(name, (1.0, 1.0, 1.0))
        return tuple(min(max(_srgb(_linear(m) * c), 0.0), 1.0) for m, c in zip(mean, colour))

    def _path(self):
        """The cache file, None without a cache folder."""
        digest = self.site.ident[3].rsplit(":", 1)[-1]
        if not revisit.CACHE_DIR or not re.fullmatch(r"[0-9a-f]{16,64}", digest):
            return None
        return os.path.join(revisit.CACHE_DIR, "o3i", f"colours-{digest}-{RULES}.json")

    def _names(self):
        return ({n for n, (path, _c) in self.site.materials.items() if path},
                set(self.site.cells) if self.site.materials.get(self.ATLAS, (None,))[0] else set())

    def _sum(self, tints, cells):
        """The digest a cache file holds: of its colours and of what they were measured from."""
        return hashlib.sha256(json.dumps([RULES, self.site.ident[2], self.site.ident[3], tints, cells],
                                         sort_keys=True).encode()).hexdigest()

    def _cached(self):
        path = self._path()
        try:
            with open(path, "rb") as f:
                d = json.loads(f.read(1 << 22).decode("utf-8"))
            tints, cells = d["tints"], d["cells"]
            if d["sum"] == self._sum(tints, cells) and (set(tints), set(cells)) == self._names():
                return tints, cells
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return None

    def _keep(self):
        path = self._path()
        if path is None:
            return
        tints, cells = self._got
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"tints": tints, "cells": cells, "sum": self._sum(tints, cells)}, f, sort_keys=True)
            os.replace(tmp, path)
        except OSError as e:
            log.warning("instruction files: the textures' colours were not kept: %s", type(e).__name__)

    def _image(self, path):
        """The (h, w, 3) pixels of a texture whose bytes are the digest in its name; None: not to be had."""
        m = MAP_RE.fullmatch(str(path))
        if m is None:
            return None
        try:
            from PIL import Image
            path = os.path.join(self.site.folder, *str(path).split("/"))
            if not os.path.isfile(path):        # (a named pipe: open() would wait for ever)
                return None
            with open(path, "rb") as f:
                data = f.read(MAP_BYTES + 1)
            if len(data) > MAP_BYTES or hashlib.sha256(data).hexdigest()[:32] != m.group(1):
                return None
            with Image.open(io.BytesIO(data), formats=MAP_FORMATS) as im:
                if im.width * im.height > MAP_PIXELS:
                    return None
                return np.asarray(im.convert("RGB"))
        except Exception:       # (Pillow raises what its decoders raise)
            return None

    def _measured(self):
        """((tints, cells), was any texture not to be had)"""
        mean = lambda px: [round(int(v) / (255 * (px.shape[0] * px.shape[1])), 6)       # noqa: E731
                           for v in px.reshape(-1, 3).sum(0, dtype=np.int64)]
        want, want_cells = self._names()
        by_path, tints, cells = {}, {}, {}
        for name in sorted(want):
            path = self.site.materials[name][0]
            if path not in by_path or name == self.ATLAS:
                px = self._image(path)
                by_path[path] = None if px is None else mean(px)
                if px is not None and name == self.ATLAS:
                    h, w = px.shape[:2]
                    for c in sorted(want_cells):
                        u0, v0, u1, v1 = self.site.cells[c]         # (v up; a plain cell may be a pixel wide)
                        x0, y0 = min(max(int(u0 * w), 0), w - 1), min(max(int((1.0 - v1) * h), 0), h - 1)
                        x1, y1 = min(max(math.ceil(u1 * w), x0 + 1), w), min(max(math.ceil((1.0 - v0) * h), y0 + 1), h)
                        cells[c] = mean(px[y0:y1, x0:x1])
            if by_path[path] is not None:
                tints[name] = by_path[path]
        lost = sum(1 for v in by_path.values() if v is None)
        if lost:
            _count("texture_unread", lost)
            log.warning("instruction files: %d textures not readable, their plain colours instead", lost)
        return (tints, cells), bool(lost)


# ------------------------------------------------------------------------------------------------------ counts

_stats, _seats = {}, []
_stats_lock = threading.Lock()


def _count(what, n=1):
    with _stats_lock:
        _stats[what] = _stats.get(what, 0) + n


def stats():
    """This process's counts so far: a map building near the files counts once per tile asking about it, "taken" or the
    first test it failed; form_full / form_plain: how they were drawn; seat_m: BNE's ground minus the files' under the
    buildings tested for it (5, 50, 95 %). No ids, no places. {} when nothing was asked."""
    with _stats_lock:
        out = {k: _stats[k] for k in sorted(_stats)}
        seats = np.asarray(_seats, np.float64)
    if len(seats):
        out["seat_m"] = [round(float(v), 2) for v in np.percentile(seats, (5, 50, 95))]
    return out


# ------------------------------------------------------------------------------------------------------- the key

def _near_site(level, frame):
    return geodesy.haversine_m(float(frame.lat0), float(frame.lon0), level.lat0, level.lon0) <= FAR_M


def key_part(frame, box):
    """What the files give a tile of ENU box (x0, y0, x1, y1) in frame, for its key: the rules, the budget, the digests
    of what every building shares and those of the cells it may read; None where there are none (the key as without
    them). No folder and no digest of the whole site: another place's change is not this tile's. Whether the tile is
    near is known without the files (BNE_O3I_PLACE): a folder that is gone is a fault there only."""
    if _frozen() is None:
        return None
    level, area = _place(os.environ["BNE_O3I_PLACE"])
    if not _near_site(level, frame):
        return None
    x0, y0, x1, y1 = (float(v) for v in box)
    xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
    xy = geotiles.world_xy_map(frame, level, np.array([(x, y) for x in (x0, xm, x1) for y in (y0, ym, y1)]))
    lo, hi = xy.min(0) - KEY_PAD_M, xy.max(0) + KEY_PAD_M
    if lo[0] > area[2] + 2 * CELL_M or hi[0] < area[0] - 2 * CELL_M \
            or lo[1] > area[3] + 2 * CELL_M or hi[1] < area[1] - 2 * CELL_M:
        return None
    s = site()
    if s is None:
        return None
    try:
        cells = tuple(sorted((int(x), int(y), str(r)) for x, y, r in s.asked("near", (*lo, *hi))[0]["cells"]))
    except (Refused, Unread, KeyError, TypeError, ValueError):
        revisit.fault()
        return None
    if not cells:
        return None
    rules, frame_digest, tables, materials = s.ident
    return ("o3i", RULES, rules, VERTS, frame_digest, tables, materials, cells)


# ----------------------------------------------------------------------------------------------------- the match

class Rec:
    """The files' building one map building of a tile is drawn from."""
    __slots__ = ("match", "item", "box", "base_z", "top", "height", "rise", "floors", "flat", "down", "one_way", "wall",
                 "wall_kind", "roof")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw[k])


class Match:
    """The buildings one match_layer took: the tile's frame and corner, and the meshes, loaded at once."""

    def __init__(self, pin, level, frame, x0, y0):
        self.pin, self.level, self.frame, self.x0, self.y0 = pin, level, frame, x0, y0
        self.wanted, self.meshes = {}, {}       # (cell x, cell y, row): Rec; its mesh, or None: BNE's instead
        self.lock = threading.Lock()

    def __getstate__(self):                     # (a spec going to another process: its meshes are loaded there)
        return {k: v for k, v in self.__dict__.items() if k not in ("lock", "meshes")}

    def __setstate__(self, state):
        self.__dict__.update(state)
        self.meshes, self.lock = {}, threading.Lock()


def _samples(segs):
    """(points (n, 2), weights, segments) on segments (S, 4), one a LIMITS["step"] at most, each weighing the length it
    stands for (a round wall's many short edges are not more than their length)."""
    d = segs[:, 2:] - segs[:, :2]
    ln = np.sqrt(d[:, 0] * d[:, 0] + d[:, 1] * d[:, 1])
    n = np.maximum(np.ceil(ln / LIMITS["step"]), 1.0).astype(np.int64)
    k = np.repeat(np.arange(len(segs)), n)
    t = (np.arange(len(k)) - np.repeat(np.cumsum(n) - n, n) + 0.5) / n[k]
    return segs[k, :2] + d[k] * t[:, None], (ln / n)[k], k


def _dist(pts, segs):
    """m from each point (n, 2) to the nearest of segments (S, 4)."""
    a, d = np.ascontiguousarray(segs[:, :2]), np.ascontiguousarray(segs[:, 2:] - segs[:, :2])
    fast.require(240, "nearest_segments")
    return fast._ef.nearest_segments(np.ascontiguousarray(pts), a, d,
                                     np.maximum(d[:, 0] * d[:, 0] + d[:, 1] * d[:, 1], 1e-12))[1]


def _same_outline(ours, theirs):
    """Do the two outlines (segments) run together: LIMITS' share of the length of either within "near" of the other,
    all of it within "off"?"""
    if not len(theirs) or not np.isfinite(theirs).all():
        return False
    for a, b in ((ours, theirs), (theirs, ours)):
        p, w, _k = _samples(a)
        d = _dist(p, b)
        if not (w[d <= LIMITS["near"]].sum() >= LIMITS["share"] * w.sum() and d.max() <= LIMITS["off"]):
            return False
    return True


def _road_inside(rings, segs, roads, half):
    """Does a road (its centre line's segments, the half width of each) reach more than LIMITS["road"] into the outline
    (rings, their segments)?"""
    if roads is None or not len(roads):
        return False
    lo, hi = segs[:, :2].min(0), segs[:, :2].max(0)
    near = (np.maximum(roads[:, 0], roads[:, 2]) + half >= lo[0]) & (np.minimum(roads[:, 0], roads[:, 2]) - half <= hi[0]) \
        & (np.maximum(roads[:, 1], roads[:, 3]) + half >= lo[1]) & (np.minimum(roads[:, 1], roads[:, 3]) - half <= hi[1])
    if not near.any():
        return False
    p, _w, k = _samples(roads[near])
    half = half[near][k]
    keep = ((p + half[:, None] >= lo) & (p - half[:, None] <= hi)).all(1)
    p, half = p[keep], half[keep]
    if not len(p):
        return False
    inside = np.zeros(len(p), bool)
    for r in rings:
        inside ^= np.asarray(contains_points(r, p), bool)
    d = _dist(p, segs)
    return bool((np.where(inside, d, -d) + half > LIMITS["road"]).any())


def _record_counts(f):
    """{"w<id>" or "r<id>": how many of layer f's buildings are that OpenStreetMap object}, kept on the layer."""
    got = f.__dict__.get("_o3i_records")
    if got is None:
        got = {}
        for rec in f.attrs["src_record"].tolist():
            m = OSM_RE.fullmatch(str(rec))
            if m:
                k = m.group(1) + m.group(2)
                got[k] = got.get(k, 0) + 1
        f.__dict__["_o3i_records"] = got
    return got


def _listed(s, box):
    """{"w<id>" or "r<id>": [the files' buildings of that object]} of the cells touching a level box."""
    head, a = s.asked("list", box)
    col = lambda k: a[k] if k in a else np.asarray(head[k])       # noqa: E731
    out = {}
    try:
        cell, row, foot, off = col("cell").reshape(-1, 2), col("row"), col("foot").reshape(-1, 4), col("foot_off")
        nums = {k: col(k) for k in ("z0", "base_z", "eave_z", "top_z", "closure", "area", "cover", "floors", "flat",
                                    "down", "one_way", "n_full")}
        for i in range(len(row)):
            m = KEY_RE.fullmatch(str(head["key"][i]))
            if m is None or head["source"][i] != SOURCE:
                continue
            b = {k: float(v[i]) for k, v in nums.items()}
            b.update(item=(int(cell[i][0]), int(cell[i][1]), int(row[i])), foot=foot[int(off[i]):int(off[i + 1])],
                     wall=str(head["wall_name"][i]), wall_kind=str(head["wall_kind"][i]),
                     roof=str(head["roof_name"][i]), reason=str(head["reason"][i] or ""))
            out.setdefault(m.group(1)[0] + m.group(2), []).append(b)
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise Refused(f"the native library's list of buildings is not complete ({type(e).__name__})") from None
    return out


def _touches(cell, x, y, r):
    return all(c * CELL_M <= v + r and (c + 1) * CELL_M >= v - r for c, v in zip(cell, (x, y)))


def match_layer(f, frame, rows, *, x0, y0, elev, carriageways=None):
    """{row: Rec} of the rows of a buildings layer (mapgeom.Features) drawn from the files in the tile whose corner is
    (x0, y0) in frame. elev(lat, lon): BNE's ground, asked once for all of them; carriageways: (segments (S, 4) relative
    to the corner, their half widths; 0: only the line counts) of the roads a building may not stand on, or None. LIMITS'
    tests in their order;
    stats counts what each building got."""
    s = site()
    recs = f.attrs.get("src_record") if f is not None else None
    if s is None or recs is None or not len(rows) or not _near_site(s.level, frame):
        return {}
    import buildings
    import mapgeom
    reach, cands = 2 * CELL_M, []
    for i in rows:
        m = OSM_RE.fullmatch(str(recs[i]))
        parts = f.parts(i) if m else None
        if not parts or not parts[0] or len(parts[0][0]) < 4:
            continue
        rings = []
        for r in parts[0]:
            r = np.asarray(r, np.float64)
            e, n, _ = s.level.geodetic_to_enu(r[:, 1], r[:, 0], 0.0)
            rings.append(np.stack([e, n], 1))
        lo, hi = rings[0].min(0), rings[0].max(0)
        cx, cy = (float(v) for v in (lo + hi) / 2)
        if not (s.box[0] - reach <= cx <= s.box[2] + reach and s.box[1] - reach <= cy <= s.box[3] + reach):
            continue
        if landmarks.of(recs[i]) is not None:
            _count("landmark")
            continue
        ex, ey = (float(v) for v in hi - lo)
        if not ex * ex + ey * ey <= LIMITS["extent"] * LIMITS["extent"]:
            _count("caps")
            continue
        cands.append((int(i), m.group(1) + m.group(2), rings, (cx, cy), parts[0][0]))
    if not cands:
        return {}
    c = np.array([k[3] for k in cands])
    try:
        listed = _listed(s, (*(c.min(0) - CENTRE_M).tolist(), *(c.max(0) + CENTRE_M).tolist()))
    except Unread as e:
        log.warning("instruction files: not readable now, BeamNG.Earth's own buildings instead: %s", e)
        _count("unread", len(cands))
        revisit.fault()
        return {}
    except Refused as e:
        log.warning("instruction files: refused, BeamNG.Earth's own buildings instead: %s", e)
        _count("refused", len(cands))
        return {}
    counts = _record_counts(f)
    roads = half = None
    if carriageways is not None and len(carriageways[0]):
        seg = np.asarray(carriageways[0], np.float64)[:, :4] + np.array([x0, y0, x0, y0], np.float64)
        roads = np.concatenate([geotiles.world_xy_map(frame, s.level, seg[:, :2]),
                                geotiles.world_xy_map(frame, s.level, seg[:, 2:])], 1)
        half = np.asarray(carriageways[1], np.float64)
    left, asks = [], []
    for i, osm, rings, centre, outer in cands:
        # (only the cells round its own centre: what else this tile asked for must not matter)
        got = [b for b in listed.get(osm, ()) if _touches(b["item"][:2], *centre, CENTRE_M)]
        if len(got) != 1 or counts.get(osm) != 1:
            _count("id")
            continue
        b = got[0]
        segs = np.concatenate([np.concatenate([r[:-1], r[1:]], 1) for r in rings if len(r) >= 2])
        if not _same_outline(segs, b["foot"]):
            _count("outline")
            continue
        if _road_inside(rings, segs, roads, half):
            _count("road")
            continue
        if not (b["closure"] <= LIMITS["closure"] and b["area"] >= LIMITS["area"]
                and LIMITS["cover"][0] <= b["cover"] <= LIMITS["cover"][1]) or b["reason"] not in ("", "caps"):
            _count("roof")
            continue
        # BNE's ground under the outline, and at the corners it stands its own mesh on (buildings.tile_buildings)
        e, n = mapgeom.enu_xy(f, frame, np.asarray(outer, np.float64))
        ring = buildings.clean_ring(np.stack([e - x0, n - y0], 1))
        if ring is None:
            _count("outline")
            continue
        p = _samples(segs)[0]
        la, lo, _ = s.level.enu_to_geodetic(p[:, 0], p[:, 1], 0.0)
        rla, rlo, _ = frame.enu_to_geodetic(ring[:, 0] + x0, ring[:, 1] + y0, np.zeros(len(ring)))
        left.append((i, b, segs, len(la), len(rla)))
        asks += [(la, lo), (rla, rlo)]
    if not left:
        return {}
    la, lo = (np.concatenate([np.asarray(v[k], np.float64) for v in asks]) for k in (0, 1))
    ground = np.asarray(elev(la, lo), np.float64)
    match = Match(s.pin, s.level, frame, float(x0), float(y0))
    out, at = {}, 0
    for i, b, segs, n_out, n_ring in left:
        mid, end = at + n_out, at + n_out + n_ring
        g = ground[at:end]
        ours = top = None
        if np.isfinite(g).all():
            up = s.level.geodetic_to_enu(la[at:mid], lo[at:mid], ground[at:mid])[2]
            ours, low = float(np.median(up)) - b["z0"], float(np.min(up))
            gmax = float(np.max(frame.geodetic_to_enu(la[mid:end], lo[mid:end], ground[mid:end])[2]))
            with _stats_lock:
                if len(_seats) < 200000:
                    _seats.append(ours)
        at = end
        fx, fy = (float(v) for v in (segs[:, :2].min(0) + segs[:, :2].max(0)) / 2)
        if ours is not None and np.isfinite((b["top_z"], b["eave_z"])).all():
            top = float(geotiles.world_map(s.level, frame, np.array([(fx, fy, b["top_z"])]))[0, 2])
        # (a roof under BNE's highest ground, or walls that end over its lowest: not seated either)
        if ours is None or not abs(ours) <= LIMITS["seat"] or b["base_z"] - low > LIMITS["skirt"] \
                or (top is not None and top - gmax < 1.0):
            _count("seat")
            continue
        if top is None or b["reason"] or not 0 < b["n_full"] <= LIMITS["verts"] \
                or not b["base_z"] - LIMITS["down"] <= b["eave_z"] <= b["top_z"] <= b["base_z"] + LIMITS["up"]:
            _count("caps")
            continue
        foot = b["foot"]
        # (flat on several levels: its top is no roof's rise)
        rise = b["top_z"] - b["eave_z"] if not b["flat"] else 0.0
        flat = not rise > FLAT_RISE_M
        out[i] = Rec(match=match, item=b["item"], base_z=b["base_z"], top=top,
                     box=(float(min(foot[:, 0].min(), foot[:, 2].min())), float(min(foot[:, 1].min(), foot[:, 3].min())),
                          float(max(foot[:, 0].max(), foot[:, 2].max())), float(max(foot[:, 1].max(), foot[:, 3].max()))),
                     height=top - gmax, rise=0.0 if flat else rise, floors=int(b["floors"]), flat=flat, down=b["down"],
                     one_way=bool(b["one_way"]), wall=b["wall"], wall_kind=b["wall_kind"], roof=b["roof"])
        _count("taken")
    return out


# ------------------------------------------------------------------------------------------- BNE's own mesh of it

def _hex(rgb):
    return "#" + "".join(f"{min(max(round(255 * v), 0), 255):02x}" for v in rgb)


def attrs(at, rec):
    """The attributes buildings.plan makes BNE's own mesh of a building from: the map's (at), with the files' height,
    storeys, roof (the form too where the map has none) and colours, and _o3i=rec. A new dict."""
    s = site()
    out = dict(at, _o3i=rec, height=rec.height, min_height=None, height_src=None, roof_rise=None, roof_material=None,
               num_floors=float(rec.floors) if rec.floors > 0 else at.get("num_floors"),
               roof_shape="flat" if rec.flat else at.get("roof_shape"), roof_height=None if rec.flat else rec.rise,
               facade_material=rec.wall_kind)
    if not rec.flat and math.isfinite(rec.down):        # (so its ridge runs, or its one slope falls, as the near one's)
        out.update(roof_direction=rec.down, roof_orientation=None,
                   roof_shape=at.get("roof_shape") or ("skillion" if rec.one_way else "gabled"))
    if s is not None:
        out.update(facade_color=_hex(s.colours.shown(rec.wall)), roof_color=_hex(s.colours.shown(rec.roof)))
    if str(at.get("class") or "").lower() in OWN_FORMS:
        out["class"] = None
    return out


def finish(spec, rec):
    """The plan()ned spec of a building drawn from the files: nothing beside its walls and roof, the files' colours, its
    top exactly at theirs (a mapped roof's pitch is kept in bounds: its walls take the difference)."""
    import buildings
    spec.o3i = rec
    spec.tank = spec.sign = spec.door = None
    spec.stoop = spec.porch = spec.steeple = False
    s = site()
    if s is not None and not spec.fr_house:
        def paint(mat, name):
            over = lambda mat: [c / m for c, m in zip(s.colours.shown(name), buildings.MAT_MEAN[mat])]  # noqa: E731
            if max(over(mat)) > 1.0:
                mat = LIGHTER.get(mat, mat)
            tint = over(mat)
            return buildings.paint_look(mat, tuple(v / max(1.0, *tint) for v in tint))      # (dimmed whole: its hue)

        mat = str(spec.facade or "").split("|")[0]
        if spec.wall is not None and mat in buildings.MAT_MEAN:
            spec.facade = spec.wall = paint(mat, rec.wall)
        spec.roof_mat = paint(buildings.ROOF_FLAT if spec.roof == "flat" else buildings.ROOF_SLATE, rec.roof)
    spec.height = max(rec.height - (0.0 if spec.roof == "flat" else rec.rise), 0.5)
    spec.min_h = 0.0
    got = buildings.build([(spec, 0.0, 0.0)], lite=True)
    if got is not None:
        off = rec.height - float(got[0][:, 2].max())
        if abs(off) > 1e-6:
            spec.height = max(spec.height + off, 0.5)
    rec.match.wanted[rec.item] = rec


# ----------------------------------------------------------------------------------------------------- the near mesh

def _pairs(t, mats):
    """(quads (q, 4), their first triangle, the triangles left) of triangles t (m, 3): two one after the other with an
    edge in common (the same corners, run the other way) and one material are a quad: 4 vertices of the mesh, not 6."""
    if len(t) < 2:
        return np.zeros((0, 4), np.int64), np.zeros(0, np.int64), np.arange(len(t))
    a, b = t[:-1], t[1:]
    edge = np.full(len(a), -1, np.int64)
    for i in range(3):
        for j in range(3):
            hit = (edge < 0) & (a[:, i] == b[:, (j + 1) % 3]) & (a[:, (i + 1) % 3] == b[:, j])
            edge[hit] = 3 * i + j
    ok = (edge >= 0) & (mats[:-1] == mats[1:])
    k = np.arange(len(ok))
    start = np.maximum.accumulate(np.where(ok, -1, k))      # (the last break before each: every second of a run)
    first = np.flatnonzero(ok & ((k - start) % 2 == 1))
    i, j = edge[first] // 3, edge[first] % 3
    q = np.stack([t[first, (i + 1) % 3], t[first, (i + 2) % 3], t[first, i], t[first + 1, (j + 2) % 3]], 1)
    alone = np.ones(len(t), bool)
    alone[first] = alone[first + 1] = False
    return q, first, np.flatnonzero(alone)


def _load_meshes(match, s, todo):
    """The meshes of recs todo into match.meshes, in one call: (positions of the quads, uvs, material per quad, the
    triangles' [(positions, uvs, material)], the materials' tokens); None: that building is BNE's."""
    import buildings
    tints, cells = s.colours.get()
    items = sorted(todo)
    for k in range(0, len(items), MESH_ITEMS):
        part = items[k:k + MESH_ITEMS]
        head, a = s.call("mesh", {"items": [list(v) for v in part], "verts": VERTS * len(part) // len(items),
                                  "tints": tints, "cells": cells})
        s.colours.needed(head.get("painted", ()), tints)
        if head.get("unknown"):
            _count("material_unknown", len(head["unknown"]))        # (drawn as plain stucco in their colour)
        try:
            idx = np.array([buildings.MATERIALS.index(m) for m in head["materials"]], np.int64)
            P, UV, C = a["P"].reshape(-1, 3), a["UV"].reshape(-1, 2).astype(np.float64), a["C"].reshape(-1, 4)
            T, M = a["T"].reshape(-1, 3).astype(np.int64), a["M"].astype(np.int64)
            ranges, form = a["ranges"].reshape(-1, 4).astype(np.int64), a["form"]
            if len(ranges) != len(part) or len(form) != len(part) or len(M) != len(T) or not len(P) == len(UV) == len(C):
                raise ValueError("lengths")
            at = geotiles.world_map(match.level, match.frame, P) - np.array([match.x0, match.y0, 0.0]) if len(P) else P
            for item, (v0, nv, t0, nt), plain in zip(part, ranges.tolist(), form.tolist()):
                rec, p = todo[item], P[v0:v0 + nv]
                t = T[t0:t0 + nt] - v0
                lo = np.array([rec.box[0], rec.box[1], rec.base_z]) - (LIMITS["out"], LIMITS["out"], LIMITS["down"])
                hi = np.array([rec.box[2], rec.box[3], rec.base_z]) + (LIMITS["out"], LIMITS["out"], LIMITS["up"])
                if not nt or t.min() < 0 or t.max() >= nv or not ((p >= lo) & (p <= hi)).all() \
                        or not np.isfinite(UV[v0:v0 + nv]).all():
                    _count("caps_mesh")
                    match.meshes[item] = None
                    continue
                pos, uv = at[v0:v0 + nv], UV[v0:v0 + nv]
                # (a material and a colour a triangle: its first corner's)
                look = idx[M[t0:t0 + nt]]
                for c in C[v0:v0 + nv][t[:, 0]].T:
                    look = look * 256 + c
                kinds, kind = np.unique(look, return_inverse=True)
                kind = kind.reshape(-1).astype(np.int64)
                quads, first, alone = _pairs(t, kind)
                tris = [(pos[t[pick]].reshape(-1, 3), uv[t[pick]].reshape(-1, 2), j)
                        for j in range(len(kinds)) if len(pick := alone[kind[alone] == j])]
                match.meshes[item] = (np.ascontiguousarray(pos[quads].reshape(-1)),
                                      np.ascontiguousarray(uv[quads].reshape(-1)), kind[first], tris,
                                      [(k >> 32, tuple(k.to_bytes(8, "big")[4:])) for k in kinds.tolist()])
                _count("form_plain" if plain else "form_full")
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise Refused(f"the native library's meshes are not complete ({type(e).__name__})") from None


def draw(mesh, spec):
    """The near mesh of spec's building into mesh (buildings.Mesh), relative to its tile's corner. The first call loads
    those of every building finish()ed for its match. False: not to be had, nothing drawn, BNE's own is the caller's
    to draw (a fault when it may be had later)."""
    rec = spec.o3i
    match = rec.match
    with match.lock:
        if rec.item not in match.meshes:
            todo = {k: r for k, r in {**match.wanted, rec.item: rec}.items() if k not in match.meshes}
            s = site()
            try:
                if s is None or s.pin != match.pin:
                    raise Unread("the site is not open")
                _load_meshes(match, s, todo)
            except (Refused, Unread) as e:
                log.warning("instruction files: %d buildings are BeamNG.Earth's own instead: %s", len(todo), e)
                _count("draw_refused" if isinstance(e, Refused) else "draw_unread", len(todo))
                for k in todo:
                    match.meshes[k] = None if isinstance(e, Refused) else False
        got = match.meshes[rec.item]
    if not got:
        if got is False:
            revisit.fault()
        return False
    p, uv, kind, tris, tokens = got
    if len(kind):
        mesh.quads(p, uv, kind, tokens)
    for tp, tuv, j in tris:
        mesh.tris(np.ascontiguousarray(tp), np.ascontiguousarray(tuv), tokens[j])
    return None


def shape_verts(counts, slots):
    """The vertices a shape may have so that buildings of `counts` vertices, in order and none cut, fit `slots` shapes:
    the least that does, SHAPE_MIN_VERTS at least. (One larger than that has a shape of its own: build_parts.)"""
    counts = [int(c) for c in counts if c]

    def shapes(limit):
        n = used = 0
        for c in counts:
            if not used or n + c > limit:
                used, n = used + 1, 0
            n += c
        return used

    lo, hi = SHAPE_MIN_VERTS, max(SHAPE_MIN_VERTS, sum(counts))
    while lo < hi:
        mid = (lo + hi) // 2
        if shapes(mid) <= max(int(slots), 1):
            hi = mid
        else:
            lo = mid + 1
    if lo > SHAPE_WARN_VERTS:
        log.warning("instruction files: a tile's buildings need shapes of %d vertices", lo)
    return lo
