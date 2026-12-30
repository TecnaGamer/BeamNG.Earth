"""The ground of open3dEarth's terrain files: measured heights for the places whose files are in a local folder.

BNE_O3I_TERRAIN_DIR names an open3dEarth site; every area under its terrain/ folder is used. dem.Dem puts the heights
into its own tiles (_instructions), as it does with Canada's and Hong Kong's lidar, so that everything that asks for the
ground (blocks, roads, buildings, water, trees, the distance) gets the same one. The native library (native/o3i) checks
the files against their digests and decodes them, with open3dEarth's own code. The files are the only source: nothing is
downloaded, and the only copies are the decoded tiles and results BNE keeps in its cache anyway.

    BNE_O3I_TERRAIN_DIR    the site's folder (unset: nothing here is loaded, every tile and key as without it)
    BNE_O3I_TERRAIN_PIN    set by the server itself (freeze): "<RULES>-<the library's digest>;<area>:<sha256>,...",
                           what this run reads

The pin is a build switch (revisit.keyed_env): heights are in everything that is built, so with other files, or none,
nothing kept under these is found, and the other way round. What is kept outside those keys carries tag().

At the border of an area its heights fade into the usual ones over FADE_M. A sea of exactly 0 m stays: BNE knows the sea by
that. A failure that may pass (a file missing or cut short) leaves the usual heights and marks the tile as not to be
kept (dem._partial).
"""
import functools
import hashlib
import logging
import math
import os
import re
import threading
import time

import numpy as np

import o3ilib
from o3ilib import Refused, Unread

log = logging.getLogger("earthd.o3iground")

DIR, PIN = "BNE_O3I_TERRAIN_DIR", "BNE_O3I_TERRAIN_PIN"
RULES = 1               # raised when this module gives other heights for the same files
TILE = 512              # dem.TILE
MIN_ZOOM = 12           # coarser tiles (the far field past ~4 km) keep the usual heights
FADE_M = 60.0           # as dem.HRDEM_FEATHER_M; at most a quarter of the area's shorter side
KEY_PAD_M = 150.0       # m round an area its tiles are kept apart: a tile made from a coarser one reads past its edge
MAX_AREAS = 64
MAX_POSTS = 1 << 25     # heights one tile may ask for (the library's own cap)
RETRY_S = 30.0          # s before an area that could not be read is tried again
EARTH_M = 40075016.686
AREA_RE = re.compile("[a-z0-9][a-z0-9_-]{0,63}")


def _zone(crs):
    """(UTM zone, false northing) of a coordinate system's name; Refused: not one of these (all taken as WGS84, as
    bcproj does: NAD83 is ~1-2 m off it)."""
    m = re.fullmatch(r"EPSG:(\d{4,5})", crs)
    n = int(m.group(1)) if m else 0
    for first, last, zone, north in ((26901, 26923, 1, 0.0),            # NAD83
                                     (6330, 6348, 1, 0.0),              # NAD83(2011)
                                     (25828, 25838, 28, 0.0),           # ETRS89
                                     (32601, 32660, 1, 0.0),            # WGS84, north ...
                                     (32701, 32760, 1, 10000000.0)):    # ... and south
        if first <= n <= last:
            return n - first + zone, north
    raise Refused(f"the coordinate system {crs[:40]} is not known here (UTM zones only)")


def _halve(a):
    """Every second height in both directions, each the mean of its neighbourhood (1 2 1): a coarser grid that shows no
    single post by chance."""
    for _ in range(2):
        p = np.concatenate([a[:1], a, a[-1:]])
        a = ((p[:-2] + 2 * p[1:-1] + p[2:]) / 4)[::2].T
    return a


class Area(o3ilib.Opened):
    """The ground of one area at a pinned build."""

    def __init__(self, folder, area, sha=None):
        super().__init__(o3ilib._load(), {"dir": folder, "area": area, "pin": sha, "ground": True})
        h, _ = self.call("info", {})
        self.name, self.sha = h["area"], h["pin"]
        self.source, self.licence, self.vertical = h["source"], h["licence"], h["vertical"]
        self.measured = h["evidence"] == "measured"
        self.zone, self.north0 = _zone(h["crs"])
        self.spacing, self.levels = h["spacing_mm"] / 1000, h["levels"]
        self.posts = tuple(h[k] * h["cells"] << self.levels for k in ("roots_x", "roots_y"))        # (cells a side)
        e, n = h["east_mm"] / 1000, h["north_mm"] / 1000
        self.box = (e, n, e + self.posts[0] * self.spacing, n + self.posts[1] * self.spacing)
        self.fade = min(FADE_M, min(self.posts) * self.spacing / 4)

    def project(self, lat, lon):
        """Easting and northing; NaN far from the zone, where the projection means nothing."""
        import bcproj
        lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
        off = np.abs((lon - (self.zone * 6 - 183) + 180.0) % 360.0 - 180.0) < 10.0
        e, n = bcproj.utm(lat, lon, self.zone, fn=self.north0)
        return np.where(off, e, np.nan), np.where(off, n, np.nan)

    def meets(self, z, x, y, pad):
        """Whether DEM tile (z, x, y) comes within pad metres of the area."""
        import hrdem
        s, w, n, e = hrdem.tile_bounds(z, x, y)
        t = np.linspace(0.0, 1.0, 9)
        lat, lon = np.meshgrid(s + (n - s) * t, w + (e - w) * t)
        east, north = self.project(lat, lon)
        if not np.isfinite(east).all():
            return False
        pad += 2.0          # (an edge between two of the points bows out by less than this from MIN_ZOOM on)
        return bool(east.min() - pad < self.box[2] and east.max() + pad > self.box[0]
                    and north.min() - pad < self.box[3] and north.max() + pad > self.box[1])

    def grid(self, px, east, north):
        """(heights in m, spacing) of the posts under the box of east and north, clipped to the area, with the place of
        the first: from the level whose posts are just closer than px metres, averaged where even the first are."""
        level = min(max(self.levels - max(math.frexp(px / self.spacing)[1] - 1, 0), 0), self.levels)
        gap = self.spacing * 2 ** (self.levels - level)
        halve = max(math.frexp(px / gap)[1] - 1, 0) if level == 0 else 0
        every = 2 ** halve
        lo, count = [], []
        for v, first, cells in ((east, self.box[0], self.posts[0]), (north, self.box[1], self.posts[1])):
            cells >>= self.levels - level
            # (whole coarse posts counted from the area's first, one more on each side: every tile averages the same)
            a = max((math.floor((v.min() - first) / gap / every) - 1) * every, 0)
            b = min((math.ceil((v.max() - first) / gap / every) + 1) * every, cells)
            lo.append(a)
            count.append(b - a + 1)
        if min(count) < 2 or count[0] * count[1] > MAX_POSTS:
            return None
        _, got = self.call("heights", {"level": level, "box": [*lo, *count]})
        h = got["mm"].reshape(count[1], count[0]) / 1000.0
        for _ in range(halve):
            if min(h.shape) < 3:
                return None
            h = _halve(h)
        return h, gap * every, self.box[0] + lo[0] * gap, self.box[1] + lo[1] * gap

    def tile(self, z, x, y):
        """(heights, weights 0 .. 1) of DEM tile (z, x, y), float64 [TILE, TILE]; None: the area is not in it."""
        import dmath
        import hrdem
        if not self.meets(z, x, y, 0.0):
            return None
        lat, lon = hrdem.tile_lat_lon(z, x, y)
        e, n = self.project(lat, lon)
        e0, n0, e1, n1 = self.box
        deep = np.minimum(np.minimum(e - e0, e1 - e), np.minimum(n - n0, n1 - n))
        inside = deep > 0
        if not inside.any():
            return None
        weight = np.clip(deep / self.fade, 0.0, 1.0)
        px = EARTH_M * dmath.cos(math.radians(float(lat[TILE // 2, 0]))) / (TILE * 2 ** z)
        got = self.grid(px, e[inside], n[inside])
        if got is None:
            return None
        h, gap, first_e, first_n = got
        c, r = (e[inside] - first_e) / gap, (n[inside] - first_n) / gap
        i = np.clip(np.floor(c).astype(np.int64), 0, h.shape[1] - 2)
        j = np.clip(np.floor(r).astype(np.int64), 0, h.shape[0] - 2)
        a, b = c - i, r - j
        out = np.zeros(e.shape)
        out[inside] = ((h[j, i] * (1 - a) + h[j, i + 1] * a) * (1 - b) + (h[j + 1, i] * (1 - a) + h[j + 1, i + 1] * a) * b)
        return out, weight


# ------------------------------------------------------------------------------------------------- this run's areas

_lock = threading.Lock()
_open = {}              # (folder, area, sha) -> an Area, or the time it could not be read


def freeze(out=log):
    """Once in the server, before a key is made and before its workers start: decides the areas and builds this run
    reads (PIN, which the workers inherit). One that cannot be used is left out, with a warning."""
    os.environ.pop(PIN, None)
    folder = os.environ.get(DIR)
    if not folder:
        return
    try:
        names = sorted(d for d in os.listdir(os.path.join(folder, "terrain"))
                       if AREA_RE.fullmatch(d) and os.path.isfile(os.path.join(folder, "terrain", d, "latest.json")))
    except OSError as e:
        names, why = [], type(e).__name__
    else:
        why = "no area in its terrain folder"
    if len(names) > MAX_AREAS:
        out.warning("terrain files: only the first %d of %d areas are used", MAX_AREAS, len(names))
    took = []
    for name in names[:MAX_AREAS]:
        try:
            took.append(Area(folder, name))
        except (Refused, Unread) as e:
            why = f"area {name}: {e}"
            out.warning("terrain files: %s: not used in this run", why)
    if not took:
        out.warning("terrain files: off for this run, the usual heights everywhere: %s", why)
        return
    os.environ[PIN] = f"{RULES}-{took[0].library};" + ",".join(f"{a.name}:{a.sha}" for a in took)
    with _lock:
        _open.update({(folder, a.name, a.sha): a for a in took})
    for a in took:
        out.info("terrain files: area %s, build %s, posts every %g m, heights %s, source %s (%s)", a.name, a.sha[:16],
                 a.spacing, a.vertical, a.source, a.licence)
    out.info("terrain files: what is built with them is kept apart, so places load as on a first visit")
    _credit(took)


def _credit(took):
    import credits as creditsmod
    said = sorted({f"{a.source} ({a.licence})" if a.licence else a.source for a in took if a.source})
    creditsmod.ELEVATION["o3i"] = creditsmod.SHORT["dem:o3i"] = "open3dEarth terrain files: " + ("; ".join(said) or "own")


def active():
    return bool(os.environ.get(PIN))


def tag():
    """The files' part of the name of what is kept outside the build switches' keys; "" without them."""
    pin = os.environ.get(PIN)
    return "o3g" + hashlib.sha256(pin.encode()).hexdigest()[:16] if pin else ""


def _areas():
    """This run's areas, each opened at exactly its build; Unread while one is not to be had."""
    folder, pin = os.environ.get(DIR), os.environ.get(PIN)
    if not folder or not pin:
        return []
    out = []
    rules, _, names = pin.partition(";")
    for one in names.split(","):
        name, _, sha = one.rpartition(":")
        key = (folder, name, sha)
        with _lock:
            got = _open.get(key)
            if not isinstance(got, Area):
                if got is not None and time.monotonic() - got < RETRY_S:
                    raise Unread(f"area {name}")
                try:
                    got = _open[key] = Area(*key)
                except (Refused, Unread) as e:
                    _open[key] = time.monotonic()
                    log.warning("terrain files: area %s not readable now, the usual heights instead: %s", name, e)
                    raise Unread(f"area {name}") from None
        if rules != f"{RULES}-{got.library}":       # (a worker that started after a new build of the library)
            raise Unread("the native library is another one than when the server started")
        out.append(got)
    return out


@functools.lru_cache(maxsize=4096)
def _meets(pin, key, pad):
    return any(a.meets(*key, pad) for a in _areas())


def drawn(key):
    """Whether DEM tile key itself has some of these files' heights in it (put_in)."""
    pin = os.environ.get(PIN)
    if not pin or key[0] < MIN_ZOOM:
        return False
    try:
        return _meets(pin, key, 0.0)
    except Unread:
        return False


def meets(key):
    """Whether DEM tile key may hold these files' heights, its own or those of a coarser tile it was made from. While an
    area cannot be read: every tile (kept apart, not wrong)."""
    pin = os.environ.get(PIN)
    if not pin or key[0] < MIN_ZOOM:
        return False
    try:
        return _meets(pin, key, KEY_PAD_M)
    except Unread:
        return True


def put_in(key, a):
    """DEM tile key's heights a with these files' put in: a new array, or a itself where they have none. Refused or
    Unread: they cannot be read."""
    if not active() or key[0] < MIN_ZOOM:
        return a
    out = None
    for area in _areas():
        got = area.tile(*key)
        if got is None:
            continue
        h, w = got
        old = np.asarray(a if out is None else out, np.float64)
        out = np.where((w > 0) & (old != 0), old * (1 - w) + h * w, old)
    return a if out is None else out.astype(np.float32)


def measured_at(lat, lon):
    """Per point: do measured heights of these files lie there? (dem.Dem's questions for national lidar)"""
    lat, lon = np.broadcast_arrays(np.asarray(lat, np.float64), np.asarray(lon, np.float64))
    out = np.zeros(lat.shape, bool)
    for area in _areas():
        if area.measured:
            e, n = area.project(lat, lon)
            out |= (e > area.box[0]) & (e < area.box[2]) & (n > area.box[1]) & (n < area.box[3])
    return out
