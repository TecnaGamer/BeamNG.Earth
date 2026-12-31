"""Map tiles for the in-game world map (mod ui/ui-vue/mods/beamngEarth/EarthMap.vue).

The game's UI (CEF) may not reach the internet, so the companion serves 256 px Web Mercator tiles
z/x/y over a small HTTP endpoint bound to 127.0.0.1 only (its port goes in hello.mapPort). The
tiles come from the server's own imagery chain (imagery.py: the same sources, the same disk cache
and network limits, and the same attribution the mod already shows):

  - z <= EOX_FIRST_MAX_Z: the global Sentinel-2 layers first (GLOBAL_FIRST: the project's packs, bngs2, then EOX's
    2016 mosaic at sea and without them): one consistent global picture, and no USGS coverage probes for the world
    view (EOX's 2023 mosaic until 2026-11-23: CC BY-NC-SA, never fetched since);
  - above: the chain's order (USGS first in the US, z <= 16; the packs enlarged elsewhere), each source only for the
    views it draws (imagery.view_ok: bngs2 to its own zoom, bngs2fine above it);
  - a pack source's tile with "no data" texels (black: the packs' open sea, and bright spots the composite dropped) has
    them filled from the next sources; what no source had is filled from the land round it (fill_bright), the sea left
    black;
  - above a source's max zoom the ancestor tile at that zoom is cropped and scaled up (overzoom),
    so the map zooms to MAX_Z everywhere.

A source with no data there (404, outside its coverage probe, a blank tile) passes to the next one.

Layers (the map's Layers panel): "sat" (the imagery above), "map" (EOX terrain-light, a street / terrain map,
JPEG) and "labels" (EOX overlay_bright: roads and names on transparent PNG, drawn over either). Both EOX layers are
native to z14 (checked 2026-10-16: terrain-light answers above but only scaled up, overlay_bright 404s at z15) and
are overzoomed above like the imagery. They are fetched like imagery tiles (Imagery.raw: the same netfetch host
limits, disk cache and 404 markers), never prefetched. No Google / Esri / OSM tile servers.

As files (TileFiles, the map_tiles message): the game's UI browser cancels every http request, so the server
writes each tile into the game's temp folder (tile_path) and says so (map_tiles_ready) tile by tile, building
FILE_WORKERS at a time; each request replaces the queue (the newest view first; tiles the map no longer asks
for are dropped before they start).

HTTP (GET only, one request per connection):
  /tiles/{z}/{x}/{y}.jpg   -> image/jpeg; 404 no imagery anywhere; 503 fetch failed (retry later)
  /attribution             -> application/json {"attribution": "..."}
  /health                  -> "ok"
No Google or Cesium tiles; every source is credited by imagery.attribution().
"""
import asyncio
import dataclasses
import errno
import hashlib
import io
import json
import logging
import os
import re
import stat
import threading
import time
from collections import OrderedDict
from runtimeprofiler import ThreadPoolExecutor

import numpy as np
from PIL import Image, ImageFilter

import fast
import imagery as imagerymod
import staging

log = logging.getLogger("earthd.maptiles")

MAX_Z = 18                  # the deepest zoom served (overzoomed above the sources' own)
EOX_FIRST_MAX_Z = 12        # up to here the global layers go before the rest of the chain
GLOBAL_FIRST = ("bngs2", "eox2016")
JPEG_QUALITY = 85
# netfetch kind: "demand", what the player is looking at (2026-10-15: as "prefetch" the map's tiles were dropped
# while the terrain streamed after a teleport, "bucket low", and the map stayed blank squares for a minute; the
# UI asks for at most 48 at a time, so the terrain still gets most of the budget)
FETCH_KIND = "demand"
MAX_REQUEST = 8192          # bytes of request head accepted
READ_TIMEOUT_S = 10


FILE_WORKERS = 12           # map tile files built at once (network-bound; netfetch caps each host: USGS 12, EOX 6)
RETRY_S = 4.0               # a tile that failed or has no imagery is asked again only after this
# The tile files kept (2026-10-16: ~8k files in ~1.2k folders after a night of map use, every layer, never removed;
# the game watches its user folder): beyond MAX_FILES the oldest go, one at a time PRUNE_GAP_S apart (the game's file
# watcher never sees a burst), when the server starts and after every PRUNE_EVERY new tiles. The map asks again for a
# tile it shows whose file is gone.
MAX_FILES = 4000
PRUNE_EVERY = 500
PRUNE_GAP_S = 0.01


def prune(root, keep=MAX_FILES, gap_s=PRUNE_GAP_S, sleep=time.sleep):
    """The oldest (by mtime) tile files under root deleted down to `keep`, then the emptied folders; the number
    deleted. Errors (a file the map just rewrote, a folder gone) are skipped. A root that is a symlink, junction or
    other reparse point (or cannot be read) is refused: nothing under it deleted (Codex r2 P1 on slice M of #1613)."""
    if _is_link(root):
        return 0
    files = []
    for d, _, names in os.walk(root):
        for n in names:
            if n.startswith("."):           # (FORMAT_FILE)
                continue
            p = os.path.join(d, n)
            try:
                files.append((os.stat(p).st_mtime, p))
            except OSError:
                pass
    if len(files) <= keep:
        return 0
    files.sort()
    n = 0
    for _, p in files[:len(files) - keep]:
        try:
            os.remove(p)
            n += 1
        except OSError:
            pass
        if gap_s:
            sleep(gap_s)
    for d, _, _ in os.walk(root, topdown=False):       # children first: a parent is empty once they are gone
        if d != root:
            try:
                if not os.listdir(d):
                    os.rmdir(d)
            except OSError:
                pass
    return n
MAX_FILES_REQUEST = 128     # tiles per map_tiles request (two layers over a 2560 x 1440 view)
EOX_MAP_CREDIT = "EOX IT Services GmbH (maps.eox.at), data © OpenStreetMap contributors and others"
# The map's other layers: XYZ sources outside the imagery chain (so never among --imagery's choices)
LAYER_SOURCES = {
    "map": imagerymod.Source(
        "eoxmap", "https://tiles.maps.eox.at/wmts/1.0.0/terrain-light_3857/default/g/{z}/{y}/{x}.jpg", 14,
        "Terrain Light by " + EOX_MAP_CREDIT),
    "labels": imagerymod.Source(
        "eoxlabels", "https://tiles.maps.eox.at/wmts/1.0.0/overlay_bright_3857/default/g/{z}/{y}/{x}.png", 14,
        "Overlay by " + EOX_MAP_CREDIT),
}
# "Dark" in the map's Layers panel is not a tile source of its own: the mod shows the "map" tiles (terrain-light,
# which already has hillshaded relief baked in) through a CSS invert+hue-rotate filter (EarthMap.vue's .tile-dark),
# the usual trick for a dark map without a dark-themed tile set of its own (checked, 2026-10-27: a colour-inverted
# terrain-light tile over the Alps keeps the relief, the user wanted mountains to still show, not a flat dark colour).
LAYERS = {"sat": "jpg", "map": "jpg", "labels": "png"}     # layer id -> file extension


def tile_path(root, layer, z, x, y):
    """A map tile's file: <root>/z/x/y.jpg for "sat" (where it always was), else <root>/<layer>/z/x/y.<ext>."""
    ext = LAYERS[layer]
    if layer == "sat":
        return os.path.join(root, str(z), str(x), f"{y}.{ext}")
    return os.path.join(root, layer, str(z), str(x), f"{y}.{ext}")


# A "sat" tile built from a stand-in (MapTiles.tile's final False: a better source could not be read yet) goes to
# <root>/prov/z/x/y.jpg, never to its own path: the mod shows it there while it keeps asking for the real one (it asks
# only for tiles whose own file is missing: settings.mapTiles), and the real one's new path makes the screens load it.
PROV_DIR = "prov"
# A stand-in is built again only after PROV_RETRY_S[tries] (the last for every later try): the mod asks for it every
# few seconds while it shows one.
PROV_RETRY_S = (10.0, 30.0, 60.0, 120.0, 300.0)
# The "sat" files' format: 2 since stand-ins are kept apart (PROV_DIR). Files of an older one (no FORMAT_FILE, or a
# smaller number) may be stand-ins written as the tile for good: deleted once, a file at a time (sweep_sat), and the
# map asks for them again. 3 (2026-11-23): every older file may hold EOX 2023 pixels (CC BY-NC-SA): deleted the same way.
# The file also names the map's chain ("3 <chain_digest>", since 2026-12-14): a "sat" tile is final for the chain it was
# built from, and neither the mod (it asks only for missing files) nor the server (TileFiles._build) builds a file that
# is there again, so a source that joined the chain later (a new regional row, a changed --imagery) never showed where
# a tile was cached (Codex r1 finding 5 on #1613). Another digest, or none (a bare "3" written before), sweeps the same
# way, once. 4 (2026-12-27): older files may hold the packs' black holes in snow and sand (black_holes, fill_bright).
SAT_FORMAT = 4
FORMAT_FILE = ".format"
# The folder the tiles are written to, under the game's temp folder (the mod's settings.MAP_TILES_DIR and the map's
# TILE_DIR name it too). "maptiles2" since 2026-11-28 (report 4): with the generated ground on, "sat" tiles were made
# from Sentinel-2 alone and kept as final; a file there is shown as ready and never built again, so the old folder's
# blur would have stayed for good. A new folder starts without them; the old one is removed (remove_old_dirs).
MAP_DIR = "maptiles2"
OLD_MAP_DIRS = ("maptiles",)


def remove_old_dirs(base, gap_s=PRUNE_GAP_S, sleep=time.sleep):
    """The files of the earlier tile folders under base (OLD_MAP_DIRS) deleted a file at a time (prune: the game's file
    watcher never sees a burst), then the folders; the number of files deleted. A folder that is a link is left."""
    n = 0
    for name in OLD_MAP_DIRS:
        d = os.path.join(base, name)
        if _is_link(d) or not os.path.isdir(d):
            continue
        n += prune(d, keep=0, gap_s=gap_s, sleep=sleep)
        for sub, _, _ in os.walk(d, topdown=False):
            try:
                os.rmdir(sub)
            except OSError:
                pass
    return n


def prov_path(root, z, x, y):
    """A stand-in "sat" tile's file (PROV_DIR)."""
    return os.path.join(root, PROV_DIR, str(z), str(x), f"{y}.jpg")


_TILE_FILE = re.compile(r"[0-9]+\.jpg\Z")
_DIR_FD = (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY") and os.unlink in os.supports_dir_fd
           and os.stat in os.supports_dir_fd and os.listdir in os.supports_fd)


# (errors that mean "not ours to visit": a link (ELOOP; EMLINK on some BSDs), a file where a folder was (ENOTDIR), gone)
_SKIP_ERRNO = {errno.ELOOP, errno.ENOTDIR, errno.ENOENT, getattr(errno, "EMLINK", errno.ELOOP)}


def _sat_tiles_fd(root, visit, fail=None):
    """visit(name, stat, dir_fd, (z, x) as named) for every <root>/<z>/<x>/<y>.jpg regular file (z, x, y digits), each
    level opened relative to its parent's descriptor with O_NOFOLLOW: a symlinked root, zoom or column folder is never
    entered and a folder swapped for a link meanwhile is not followed (review of a9a978a9). fail(): a folder or file of
    ours that could not be read (not a link, not gone), so the walk did not see everything."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def subdirs(fd):
        for name in os.listdir(fd):
            if name.isdigit():
                try:
                    yield name, os.open(name, flags, dir_fd=fd)
                except OSError as e:        # (a link: ELOOP; a file: ENOTDIR)
                    if e.errno not in _SKIP_ERRNO and fail is not None:
                        fail()
                    continue

    rfd = os.open(root, flags)
    try:
        for zn, zfd in subdirs(rfd):
            try:
                for xn, xfd in subdirs(zfd):
                    try:
                        for name in os.listdir(xfd):
                            if not _TILE_FILE.match(name):
                                continue
                            try:
                                st = os.stat(name, dir_fd=xfd, follow_symlinks=False)
                            except OSError as e:
                                if e.errno not in _SKIP_ERRNO and fail is not None:
                                    fail()
                                continue
                            if stat.S_ISREG(st.st_mode):
                                visit(name, st, xfd, (zn, xn))
                    finally:
                        os.close(xfd)
            finally:
                os.close(zfd)
    finally:
        os.close(rfd)


_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _link_state(path, st=None):
    """True: a symlink, a Windows junction or any other reparse point; False: not one; None: unknown (its lstat
    failed: a folder of ours that cannot be read now is not a link, and a walk that met one did not see everything)."""
    try:
        if st is None:
            st = os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & _REPARSE_POINT:
        return True
    isjunction = getattr(os.path, "isjunction", None)          # (Python 3.12+)
    return bool(isjunction and isjunction(path))


def _is_link(path, st=None):
    """A symlink, a Windows junction or any other reparse point (a junction is not a symlink to os.path.islink: review
    of 3a43adcc); st: path's lstat when at hand. A path that cannot be read counts as one (not entered)."""
    return _link_state(path, st) is not False


def _sat_tiles_paths(root, visit, fail=None):
    """_sat_tiles_fd where descriptors cannot do it (Windows): no symlink, junction or other reparse point entered at
    any level, and each path's resolved form must be root's (only its parents resolved: root's own path is the one
    trusted, never a target it points to) joined with the same relative path, so nothing on the way is a link."""
    base = os.path.realpath(os.path.dirname(os.path.abspath(root)))
    top = os.path.join(base, os.path.basename(os.path.abspath(root)))

    def failed():
        if fail is not None:
            fail()
        return False

    def plain(path, rel):
        ls = _link_state(path)
        if ls is None:                  # (not read: not known to be a link; the walk is incomplete)
            return failed()
        if ls:
            return False
        try:
            return os.path.normcase(os.path.realpath(path)) == os.path.normcase(os.path.join(top, rel) if rel else top)
        except (OSError, ValueError):
            return failed()

    def kind(e, want_dir):
        try:
            if e.is_symlink():
                return False
            return e.is_dir(follow_symlinks=False) if want_dir else e.is_file(follow_symlinks=False)
        except OSError:
            return failed()

    def subdirs(path, rel):
        with os.scandir(path) as it:
            for e in it:
                r = os.path.join(rel, e.name)
                if e.name.isdigit() and kind(e, True) and plain(e.path, r):
                    yield e.path, r

    if not plain(root, ""):
        return
    for zp, zr in subdirs(root, ""):
        for xp, xr in subdirs(zp, zr):
            with os.scandir(xp) as it:
                for e in it:
                    if _TILE_FILE.match(e.name) and kind(e, False) and plain(e.path, os.path.join(xr, e.name)):
                        try:
                            st = e.stat(follow_symlinks=False)
                        except OSError as err:
                            if err.errno not in _SKIP_ERRNO and fail is not None:
                                fail()
                            continue
                        visit(e.path, st, None, os.path.split(xr))


def chain_digest(names):
    """The map chain's digest in the format file: sha1 of its source names in chain order, 12 hex digits. The names of
    imagery.PLACE_KEYED are not in it but after it, each with the number of digested names before it ("0123456789ab
    nzortho@31"), so one that joins, moves or leaves sweeps only its own place (_changed_places). Without one it is what
    released versions wrote; with one, three words, which they read as garbled: a downgrade sweeps everything."""
    base, places = [], []
    for name in names:
        if name in imagerymod.PLACE_KEYED:
            places.append(f"{name}@{len(base)}")
        else:
            base.append(name)
    return " ".join([hashlib.sha1("\n".join(base).encode("utf-8")).hexdigest()[:12], *places])


_DIGEST = re.compile(r"[0-9a-f]{12}\Z")
_PLACE = re.compile(r"[a-z0-9]+@([0-9]+|-)\Z")       # (chain_digest's; "-": a sweep of its place under way, _begin)


def _changed_places(have, want):
    """The PLACE_KEYED names in whose bounds "sat" tiles of the chain `have` may differ from those of `want` (both
    chain_digest's); None: any tile may (another chain, two such names swapped, a name not known here)."""
    (base, *old), (want_base, *new) = have.split(), want.split()
    if base != want_base or [p for p in old if p in new] != [p for p in new if p in old]:
        return None
    names = {p.split("@")[0] for p in set(old) ^ set(new)}
    return names if names <= set(imagerymod.PLACE_KEYED) else None


def _drawn_by(names, z, x, y):
    """Whether a source of `names` can have drawn map tile z/x/y (as in its path): the tile, or the source's tile it is
    enlarged from (MapTiles.tile), overlaps or touches its bounds. True for what is no tile of the map."""
    try:
        z, x, y = check_tile(z, x, y)
    except BadTile:
        return True
    for name in names:
        src = imagerymod.SOURCES[name]
        if not src.bounds:
            return True
        s, w, n, e = src.bounds
        near = dataclasses.replace(src, bounds=(s - 1e-6, w - 1e-6, n + 1e-6, e + 1e-6))
        sz = min(z, imagerymod.zoom_caps(src, imagerymod.tile_lat(z, y + 0.5))[0])
        if imagerymod.in_bounds(near, sz, x >> z - sz, y >> z - sz):
            return True
    return False


def _read_marker(marker):
    """(number, chain_digest or None) in a format marker file ("4 <digest>", or a bare number written before); (0, None)
    when it is missing, unreadable, garbled or not a regular file (so it is swept: never kept as if it matched): opened
    without following a link or blocking on a FIFO (O_NOFOLLOW | O_NONBLOCK where the system has them), then checked on
    the open descriptor, so a file swapped in between is never followed or waited on."""
    if not hasattr(os, "O_NOFOLLOW") and _is_link(marker):
        return 0, None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(marker, flags)
    except OSError:
        return 0, None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return 0, None
        raw = os.read(fd, 65)
        if len(raw) > 64:               # (a matching start padded out, then anything: garbled)
            return 0, None
        parts = raw.decode("ascii").split()
        if len(parts) == 1:
            return int(parts[0]), None
        if len(parts) >= 2 and _DIGEST.match(parts[1]) and all(_PLACE.match(p) for p in parts[2:]):
            return int(parts[0]), " ".join(parts[1:])
        return 0, None
    except (OSError, ValueError):       # (UnicodeDecodeError is a ValueError)
        return 0, None
    finally:
        os.close(fd)


def _marker_format(marker):
    """The number in a format marker file (_read_marker), 0 when it is missing or unreadable."""
    return _read_marker(marker)[0]


def _write_marker(marker, text):
    """FORMAT_FILE replaced by text at once (a temporary file, then os.replace); False when it could not be."""
    try:
        tmp = f"{marker}.{threading.get_ident()}.tmp"
        with open(tmp, "w") as f:
            f.write(text)
        os.replace(tmp, marker)
        return True
    except OSError as e:
        log.debug("map tiles format file: %s", e)
        return False


# A sweep under way: FORMAT_FILE says "migrating <digest>" (no number: every reader takes it as garbled, 0) from before
# the first file is deleted until every older file is gone, and only then the final "4 <digest>". So a sweep stopped
# half way (the server closed, a crash) or one that could not delete a file (Windows: a file held open elsewhere)
# leaves no marker valid for any chain: the next sweep (the next start, or this process's next prune) sweeps every file
# written before its own start again, whichever chain wrote it (Codex r1 P2-3 and P2-4 on slice M of #1613). One file
# for both states: never a final marker beside a pending one.
# Where only a PLACE_KEYED source joined, moved or left, the sweep under way is "4 <digest> nzortho@-" instead: the
# tiles elsewhere stay certified, and as no chain has "@-" the next sweep, whatever its chain, does that place again.
PENDING = "migrating"


def plain_root(root):
    """Whether root may be kept (swept, pruned, marked): a folder, not a symlink, junction or other reparse point. A
    root not there yet is made (its first tiles are then marked, not swept by the next start)."""
    if not os.path.lexists(root):
        try:
            os.makedirs(root, exist_ok=True)
        except OSError:
            return False
    return not _is_link(root) and os.path.isdir(root)


def begin_sweep(root, digest=None):
    """The state of root's "sat" files for the map chain's `digest` (chain_digest; None: the format number alone):
    None: a refused root (plain_root), nothing under it opened; "clean": FORMAT_FILE certifies them already;
    "pending": due a sweep (sweep_sat), and FORMAT_FILE says PENDING before this returns, so no tile written from now on
    can sit under the old chain's marker; "unmarked": due a sweep, but FORMAT_FILE could not be replaced (an older
    marker may still be valid: no final "sat" tile may be written, TileFiles._certify)."""
    return _begin(root, digest)[0]


def _begin(root, digest):
    """(begin_sweep's state, the PLACE_KEYED names whose places alone are due the sweep, or None: every tile)."""
    # (the root checked before anything under it is opened: a linked root's marker is outside it, and a FIFO there
    # would block the read)
    if not plain_root(root):
        return None, None
    marker = os.path.join(root, FORMAT_FILE)
    have, have_digest = _read_marker(marker)
    places = None
    if have >= SAT_FORMAT:
        if digest is None:
            places = None if "@-" in (have_digest or "") else set()
        elif have_digest is not None:
            places = _changed_places(have_digest, digest)
        if places is not None and not places:
            return "clean", places
    text = f"{PENDING} {digest or '-'}"
    if places:
        base, *new = digest.split()
        kept = [p for p in new if p in have_digest.split()]
        text = " ".join([str(SAT_FORMAT), base, *kept, *(f"{name}@-" for name in sorted(places))])
    return "pending" if _write_marker(marker, text) else "unmarked", places


def sweep_sat(root, before, gap_s=PRUNE_GAP_S, sleep=time.sleep, digest=None):
    """The "sat" tile files under root (<root>/<z>/<x>/<y>.jpg, digits: not the other layers' or PROV_DIR's) last
    written before `before` (unix s) deleted, a file at a time gap_s apart (the game's file watcher never sees a burst),
    when begin_sweep says so (the marker then PENDING), only those a PLACE_KEYED source can have drawn (_drawn_by) when
    no more than its part in the chain changed; FORMAT_FILE says SAT_FORMAT and the digest only once every such
    file was deleted (one that could not be, or a folder that could not be read: left PENDING, swept again next time).
    The number deleted. Nothing outside root: a root that is a symlink, junction or other reparse point is refused, such
    a folder or file inside is skipped (_sat_tiles_fd, _sat_tiles_paths)."""
    state, places = _begin(root, digest)
    if state in (None, "clean"):
        return 0
    marker = os.path.join(root, FORMAT_FILE)
    n, failed = 0, []

    def visit(name, st, dir_fd, zx):
        nonlocal n
        if st.st_mtime >= before or (places and not _drawn_by(places, *zx, os.path.basename(name)[:-len(".jpg")])):
            return
        try:
            if dir_fd is None:
                os.remove(name)
            else:
                os.unlink(name, dir_fd=dir_fd)
            n += 1
        except FileNotFoundError:
            return
        except OSError:
            failed.append(name)
            return
        if gap_s:
            sleep(gap_s)
    try:
        (_sat_tiles_fd if _DIR_FD else _sat_tiles_paths)(root, visit, lambda: failed.append(None))
    except OSError as e:
        log.debug("map tiles sweep: %s", e)
        return n
    if failed:
        log.info("map tiles: %d old files or folders could not be removed; tried again next time", len(failed))
        return n
    _write_marker(marker, f"{SAT_FORMAT} {digest}" if digest else str(SAT_FORMAT))
    return n


class BadTile(ValueError):
    pass


def check_tile(z, x, y):
    """Validated ints (z, x, y) or BadTile."""
    try:
        z, x, y = int(z), int(x), int(y)
    except (TypeError, ValueError):
        raise BadTile("not a tile") from None
    if not 0 <= z <= MAX_Z:
        raise BadTile(f"zoom must be 0..{MAX_Z}")
    n = 1 << z
    if not (0 <= x < n and 0 <= y < n):
        raise BadTile("tile outside the world")
    return z, x, y


def parse_path(path):
    """'/tiles/z/x/y.jpg' (or .png / no extension, a query string ignored) -> (z, x, y);
    BadTile for anything else."""
    path = path.split("?", 1)[0]
    parts = path.strip("/").split("/")
    if len(parts) != 4 or parts[0] != "tiles":
        raise BadTile("not a tile path")
    y = parts[3].rsplit(".", 1)[0] if "." in parts[3] else parts[3]
    return check_tile(parts[1], parts[2], y)


def crop_up(rgb, dz, x, y):
    """The part of an ancestor tile (dz levels up) covering tile x, y, scaled back to 256 px."""
    if dz <= 0:
        return rgb
    n = 1 << dz
    span = rgb.shape[0] // n
    if span < 1:                # deeper than one source pixel: take the pixel
        span = 1
    ox, oy = (x % n) * rgb.shape[1] // n, (y % n) * rgb.shape[0] // n
    part = rgb[oy:oy + span, ox:ox + span]
    im = Image.fromarray(np.ascontiguousarray(part)).resize((imagerymod.TILE, imagerymod.TILE), Image.BILINEAR)
    return np.asarray(im)


# The packs' black in bright land (GitHub #1224): their Sentinel-2 composite has no data where snow, white sand or a
# bright roof was dropped (13 % of a z13 pack in New Zealand's Southern Alps, 5 % at White Sands), often in narrow or
# small pieces, and the JPEG packs' black is noisy (up to ~20), so imagery.nodata_mask (8 x 8 texels of pure black)
# missed a good part of it. Numbers from real packs (snow, desert, cities, temperate, muddy and icy coasts):
# a texel whose 3 x 3 mean is black (NODATA_MAX) is in a hole, and HOLE_EDGE texels round it.
HOLE_EDGE = 3
# Texels this black outside a hole (a line one or two wide at its edge) are no colour to fill it with: smears in snow.
BLACK_MAX = 20
# The packs' open sea is missing in cells of about 10 km (7.4 to 7.8 where two overlap); holes in bright land are up
# to 7.9 km wide at zoom 11 (Guliya's ice, salt at Lop Nur, the Aral, in the Atacama), and 23 km in the white sand of
# the Bodele (Chad). The widest square in a hole (without its HOLE_EDGE) and its border tell them apart: the sea is
# one with a square of SEA_M and at most SEA_SHARE of its border bright (warm seas: 0.04 at most in 390 holes looked
# at; that land 0.39 and more), and from ICE_LAT on, where the sea's border can be white ice, any with a square of
# SEA_ICE_M (so the narrow cells in ice are filled as snow is). A tile and the eight round it show at least a tile's
# width of a hole past the tile, so where SEA_ICE_M is more than SEA_MAX texels (zoom 12 and 13 everywhere, 11 from 60
# degrees, 10 from 76) a coarser zoom of the packs, which shows it whole, says what is sea.
SEA_ICE_M, SEA_M, SEA_SHARE, SEA_MAX = 9000.0, 7000.0, 0.2, 240
ICE_LAT = 50.0
# In bright land the texels of a hole with a square this size (texels) round them, all of it hole, take that coarser zoom's
# filled picture (a hole can be wider than the 3 x 3 tiles, and neighbouring tiles agree on them), blended to the hole's
# border by the fill.
FAR_IN = 64
# Any other hole is in bright land with BRIGHT_SHARE of its border this bright, in every channel (snow) or in red (sand,
# salt): the border of a cut in the sea is water all round (at most ~170 there, red ~210, off muddy deltas).
BRIGHT_MIN, BRIGHT_RED, BRIGHT_SHARE = 180, 220, 0.05
# ... and so is one that ends inside the 3 x 3 tiles looked at (a white roof's in a city). Neither where most of the
# border is this dark in red: deep water, the shadow of a mountain (black in the picture itself). A small black lake in
# light land cannot be told from a hole, and is filled too.
DARK_RED = 40
# Filled pack tiles kept in memory (MapTiles._filled: 2.4 MB each): the 64 tiles of zoom 16 in one of zoom 13 share it.
FILLS_KEPT = 8


def black_holes(rgb):
    """The "no data" texels of a pack tile (above), or None when there are none."""
    v = np.maximum(np.maximum(rgb[..., 0], rgb[..., 1]), rgb[..., 2])
    if np.count_nonzero(v <= imagerymod.NODATA_MAX) < 9:
        return None
    m = np.asarray(Image.fromarray(v).filter(ImageFilter.BoxBlur(1))) <= imagerymod.NODATA_MAX
    return imagerymod._dilate(m, HOLE_EDGE) if m.any() else None


FILLED, SEA, LEFT = 1, 2, 3         # fill_bright's state of a hole's texel (0: no hole)


def fill_bright(rgb, hole, res, far=None, ice=True):
    """(rgb with its holes (black_holes) that lie in bright land filled smoothly from the texels round them, the state
    of each texel): the others (the open sea past a coast, dark water) as they were. res: metres per texel; far: this
    same pair of a coarser zoom, enlarged to rgb's size, where the open sea is wider than rgb shows (SEA_MAX);
    ice: the sea there can have ice on it (ICE_LAT). Display only: nothing but the map's picture uses it."""
    fast.require(742, "the map's hole fill")
    fast.require_abi("COLOUR_BATCH_ABI", 1, "the map's hole fill")
    ys, xs, root = fast._ef.seam_components(hole)
    lab = np.full(hole.shape, -1, np.int64)
    lab[ys, xs] = root
    bright, red = (rgb.min(axis=2) >= BRIGHT_MIN) | (rgb[..., 0] >= BRIGHT_RED), rgb[..., 0] >= DARK_RED
    n = np.zeros((3, len(ys)))          # per hole: its border texels, the bright ones, the ones not dark
    up, down, left, right = np.s_[:-1], np.s_[1:], np.s_[:, :-1], np.s_[:, 1:]
    for a, b in ((up, down), (down, up), (left, right), (right, left)):
        k = hole[a] & ~hole[b]
        for i, w in enumerate((1.0, bright[b][k], red[b][k])):
            n[i] += np.bincount(lab[a][k], np.broadcast_to(w, int(k.sum())), len(ys))
    closed = np.ones(len(ys), bool)
    for e in (lab[0], lab[-1], lab[:, 0], lab[:, -1]):
        closed[e[e >= 0]] = False
    lit = n[2] >= 0.5 * n[0]            # (one that fills rgb has no border: 0 of 0)
    of = np.where(lit & (closed | (n[1] > BRIGHT_SHARE * n[0])), FILLED, LEFT)      # per hole: its state
    if far is None:
        for m, share in ((SEA_M, SEA_SHARE), (SEA_ICE_M, 2.0 if ice else SEA_SHARE)):
            k = lab[imagerymod._box_any(hole, int(min(SEA_MAX, m / res + 2 * HOLE_EDGE)))]
            of[k[n[1][k] <= share * n[0][k]]] = SEA      # (one that fills rgb has no border: 0 of 0)
    else:
        k = lab[hole & (far[1] == FILLED)]
        of[k[lit[k] & ~closed[k]]] = FILLED         # (it goes on past rgb: its bright border may be there)
        of[lab[imagerymod._box_any(hole & (far[1] == FILLED), FAR_IN)]] = FILLED    # (whatever border rgb shows)
        of[lab[hole & (far[1] == SEA)]] = SEA
    out = np.zeros(hole.shape, np.uint8)
    out[ys, xs] = of[root]
    fill = out == FILLED
    if not fill.any():
        return rgb, out
    if far is not None:
        inner = ~imagerymod._dilate(~(fill & (far[1] <= FILLED)), FAR_IN // 2)
        rgb, hole = np.where(inner[..., None], far[0], rgb), hole & ~inner
    got = fast._ef.fill_photo(rgb, hole | (rgb.max(axis=2) <= BLACK_MAX), 2.0)
    return np.where((fill & hole)[..., None], got, rgb), out


def encode_jpeg(rgb):
    buf = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(rgb, dtype=np.uint8)).save(buf, "JPEG", quality=JPEG_QUALITY)
    return buf.getvalue()


def encode_png(rgba):
    buf = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(rgba, dtype=np.uint8)).save(buf, "PNG", compress_level=3)
    return buf.getvalue()


def layer_image(data, layer, dz, x, y):
    """A layer's file bytes from its source tile's bytes, dz levels up (cropped and scaled up): the source's own
    bytes when they are already the file's format at 256 px."""
    png = LAYERS[layer] == "png"
    try:
        im = Image.open(io.BytesIO(data))
        if dz <= 0 and im.size == (imagerymod.TILE, imagerymod.TILE) and im.format == ("PNG" if png else "JPEG"):
            return data
        im = im.convert("RGBA" if png else "RGB")
    except (OSError, ValueError) as e:
        raise imagerymod.ImageryError(f"undecodable map layer tile: {e}") from None
    if im.size != (imagerymod.TILE, imagerymod.TILE):
        im = im.resize((imagerymod.TILE, imagerymod.TILE), Image.BILINEAR)
    a = crop_up(np.asarray(im), dz, x, y)
    return encode_png(a) if png else encode_jpeg(a)


class MapTiles:
    """Map tiles from an imagery.Imagery (or anything with .chain, .tiles(keys, kind) and
    .attribution())."""

    def __init__(self, imagery, kind=FETCH_KIND):
        self.imagery = imagery
        self.kind = kind
        self.stats = {"served": 0, "missing": 0, "failed": 0, "bad": 0}
        self._fills = OrderedDict()         # _filled's last FILLS_KEPT results, by pack tile (its Source in the key)
        self._fills_lock = threading.Lock()

    def chain_digest(self):
        """The digest of the chain the "sat" tiles are built from (the format file's: sweep_sat)."""
        return chain_digest([s.name for s in self.imagery.chain])

    def order(self, z):
        chain = list(self.imagery.chain)
        if z <= EOX_FIRST_MAX_Z:
            chain.sort(key=lambda s: 0 if s.name in GLOBAL_FIRST else 1)     # stable: chain order kept
        return chain

    def tile(self, z, x, y):
        """(jpeg bytes, source name, final, until), or None where no source has imagery. Raises
        imagery.ImageryError when a fetch failed (and no later source had the tile).

        final: False when a source before the one used could hold the tile but could not be read now: a fetch
        failed, or a lazy source's tile (the regional six-inch photos, NAIP: lazy_tile_state) is still undecided
        after asking for it, or it is known to hold nothing there only until a time (an expiring miss, an expired one
        reused while its host cannot be asked, a probe's "outside": until, unix s, the earliest such; None when only
        failures or undecided tiles made it a stand-in). Such a tile is a stand-in (TileFiles keeps it apart and builds
        it again, at that time at the latest): before, it was written as the tile for good, and the car screen's map
        kept a blur of Sentinel-2 enlarged 8 times beside sharp MD iMAP tiles (Fells Point, 2026-11-13: tiles built
        two days earlier, never asked for again)."""
        z, x, y = check_tile(z, x, y)
        err = None
        final, until = True, None
        lat = imagerymod.tile_lat(z, y + 0.5)
        acc = hole = name = None            # (a pack tile's "no data" texels filled from the next sources)
        pack, mixed = None, False           # (the last s2 tile with holes, or blank; whether acc has more than it)
        for src in self.order(z):
            if z < src.min_zoom:
                continue
            mz, mv = imagerymod.zoom_caps(src, lat)
            if not imagerymod.view_ok(src, z, mz, mv):
                continue
            sz = min(z, mz)
            dz = z - sz
            key = (src, sz, x >> dz, y >> dz)
            if not imagerymod.in_bounds(*key):
                continue                    # a regional source elsewhere
            try:
                t = self.imagery.tiles([key], self.kind).get(key)
                if t is None and src.lazy:
                    state, exp = self._lazy_state(key)
                    if state == "todo":
                        # (tiles() reads a lazy source only from disk: fetched here, else the next source would stand in)
                        self.imagery.fetch_lazy_tile(key)
                        t = self.imagery.tiles([key], self.kind).get(key)
                        if t is None:
                            state, exp = self._lazy_state(key)
                    if t is None and state == "todo":
                        final = False
                    elif t is None and state == "none" and exp is not None:
                        final, until = False, exp if until is None else min(until, exp)
            except imagerymod.ImageryError as e:
                err = e
                final = False
                continue
            s2 = src.pack and not src.coverage          # (the 1 m aerial packs: narrow black there is a shadow)
            if t is None or t.uniform:
                if t is not None and s2 and (acc is None or pack is None):
                    pack = key              # (one colour: whole inside a hole, or snow; for when no source has more)
                continue
            rgb = crop_up(t.rgb, dz, x, y)
            if s2 or (pack is not None and hole is not None):       # (a later source's own black too)
                m = black_holes(t.rgb)
                if m is not None and dz:    # (found before the enlarging, whose blend left a dark outline round them)
                    m = crop_up(m.astype(np.uint8) * 255, dz, x, y) > 0
                if m is not None and s2:
                    pack = key
            else:
                m = imagerymod.nodata_mask(rgb) if src.pack else None
            if acc is None:
                acc, hole, name, mixed = rgb.copy(), m, imagerymod.store_of(src), not s2
            else:
                acc[hole] = rgb[hole]
                hole = hole & m if m is not None else None
                mixed = True
            if hole is None or not hole.any():
                return encode_jpeg(acc), name, final, until
        if pack is not None:
            # No source had the rest: filled from the land round it in bright land, black as before in a coast's packs.
            # (final as it was: with every source heard there is nothing better to come, so building it again and
            # again would only cost; after a failure it is a stand-in, and the source's own picture replaces it)
            rgb, whole = self._bright_filled(pack)
            rgb = crop_up(rgb, z - pack[1], x, y)
            if mixed:
                acc[hole] = rgb[hole]
            elif acc is not None or rgb.max() > imagerymod.NODATA_MAX:      # (all black still: the open sea, no tile)
                acc, name = rgb, imagerymod.store_of(pack[0])
            final = final and whole
        if acc is not None:
            return encode_jpeg(acc), name, final, until
        if err is not None:
            raise err
        return None

    def _bright_filled(self, key):
        """(a pack tile's RGB with its holes in bright land filled (fill_bright), whether all it looked at was read)."""
        rgb, _, whole = self._filled(key)
        T = imagerymod.TILE
        return (rgb[T:2 * T, T:2 * T] if len(rgb) > T else rgb), whole

    def _filled(self, key):
        """fill_bright's (RGB, state) of a pack tile and the eight round it, and whether all it looked at was read (the
        last few of those kept). Judged and filled together, so neighbouring tiles agree on a hole across their edge;
        the tile by itself where a neighbour could not be read."""
        with self._fills_lock:
            if key in self._fills:
                self._fills.move_to_end(key)
                return self._fills[key]
        src, z, x, y = key
        n, T = 1 << z, imagerymod.TILE
        keys = {(i, j): (src, z, (x + i - 1) % n, y + j - 1) for j in range(3) for i in range(3) if 0 < y + j <= n}
        whole = True
        try:
            got = self.imagery.tiles(list(keys.values()), self.kind)
        except imagerymod.ImageryError:     # (a neighbouring pack unreachable: the tile by itself, a stand-in)
            keys, whole = {(1, 1): key}, False
            got = self.imagery.tiles([key], self.kind)
        win = np.zeros((3 * T, 3 * T, 3), np.uint8)
        for (i, j), k in keys.items():
            if got.get(k) is not None:
                win[j * T:(j + 1) * T, i * T:(i + 1) * T] = got[k].rgb
        if not whole:
            win = win[T:2 * T, T:2 * T]
        hole = black_holes(win)
        state = np.zeros(win.shape[:2], np.uint8)
        if hole is not None:
            lat = imagerymod.tile_lat(z, y + 0.5)
            res = imagerymod.ground_res(lat, z)
            far = None
            if whole:
                far, whole = self._far_fill(key, res)
            win, state = fill_bright(win, hole, res, far, abs(lat) >= ICE_LAT)
        out = win, state, whole
        if whole:
            with self._fills_lock:
                self._fills[key] = out
                while len(self._fills) > FILLS_KEPT:
                    self._fills.popitem(last=False)
        return out

    def _far_fill(self, key, res):
        """(fill_bright's `far` for a pack tile and the eight round it, whether it could be read): _filled of the finest
        coarser zoom whose tiles show the open sea's cells whole (SEA_MAX), enlarged. None where the tile's own zoom
        does, and where the packs have no such tile: judged by the 3 x 3 tiles alone then (SEA_MAX: a wide hole is left
        black as the sea)."""
        src, z, x, y = key
        d = 0
        while SEA_ICE_M / (res * (1 << d)) + 2 * HOLE_EDGE > SEA_MAX:
            d += 1
        up = (src, z - d, x >> d, y >> d)
        if d == 0 or up[1] < src.min_zoom:
            return None, True
        try:
            if self.imagery.tiles([up], self.kind).get(up) is None:
                return None, True
            rgb, state, whole = self._filled(up)
        except imagerymod.ImageryError:
            whole = False
        if not whole:                       # (unreachable now: a stand-in)
            return None, False
        T = imagerymod.TILE
        x0, y0 = (((v - 1 - ((v >> d) - 1 << d)) * T) / (1 << d) for v in (x, y))
        box = (x0, y0, x0 + 3 * T / (1 << d), y0 + 3 * T / (1 << d))
        return tuple(np.asarray(Image.fromarray(a).resize((3 * T, 3 * T), how, box=box))
                     for a, how in ((rgb, Image.BILINEAR), (state, Image.NEAREST))), True

    def _lazy_state(self, key):
        """A lazy source tile's (state, until): imagery.lazy_tile_state; (None, None) for an imagery without it."""
        state = getattr(self.imagery, "lazy_tile_state", None)
        return state(key) if state is not None else (None, None)

    def layer_tile(self, layer, z, x, y):
        """(file bytes, final, until) of a layer's tile (JPEG; PNG for "labels"), or None where it has none (final,
        until: tile's; the other layers have one source, always final). Raises imagery.ImageryError when a fetch
        failed."""
        z, x, y = check_tile(z, x, y)
        if layer == "sat":
            r = self.tile(z, x, y)
            return (r[0], r[2], r[3]) if r is not None else None
        src = LAYER_SOURCES[layer]
        sz = min(z, src.max_zoom)
        dz = z - sz
        data = self.imagery.raw(src, sz, x >> dz, y >> dz, self.kind)
        if data is None:
            return None
        return layer_image(data, layer, dz, x, y), True, None

    def attribution(self):
        return self.imagery.attribution()

    # --- HTTP ------------------------------------------------------------------------------
    def respond(self, method, path):
        """(status, content type, body) for one request; runs in a worker thread (fetches block)."""
        if method not in ("GET", "HEAD"):
            return 405, "text/plain", b"GET only"
        p = path.split("?", 1)[0]
        if p == "/health":
            return 200, "text/plain", b"ok"
        if p == "/attribution":
            return 200, "application/json", json.dumps({"attribution": self.attribution()}).encode()
        try:
            z, x, y = parse_path(p)
        except BadTile as e:
            self.stats["bad"] += 1
            return 404, "text/plain", str(e).encode()
        try:
            got = self.tile(z, x, y)
        except imagerymod.ImageryError as e:
            self.stats["failed"] += 1
            return 503, "text/plain", str(e).encode()
        except Exception as e:                  # never take the server down for a map tile
            log.exception("map tile %s/%s/%s failed", z, x, y)
            self.stats["failed"] += 1
            return 500, "text/plain", str(e).encode()
        if got is None:
            self.stats["missing"] += 1
            return 404, "text/plain", b"no imagery here"
        self.stats["served"] += 1
        return 200, "image/jpeg", got[0]

    async def handle(self, reader, writer):
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), READ_TIMEOUT_S)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            writer.close()
            return
        try:
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            method, path, _ = line.split(" ", 2)
        except ValueError:
            method, path = "", ""
        if method and path.startswith("/"):
            status, ctype, body = await asyncio.get_running_loop().run_in_executor(
                None, self.respond, method, path)
        else:
            status, ctype, body = 400, "text/plain", b"bad request"
        reason = {200: "OK", 400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed",
                  500: "Internal Server Error", 503: "Service Unavailable"}.get(status, "")
        hdr = (f"HTTP/1.1 {status} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
               "Access-Control-Allow-Origin: *\r\n"
               f"Cache-Control: {'max-age=86400' if status == 200 else 'no-store'}\r\n"
               "Connection: close\r\n\r\n")
        try:
            writer.write(hdr.encode("latin-1") + (b"" if method == "HEAD" else body))
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    async def start(self, port=0, host="127.0.0.1"):
        """The HTTP server on host:port (0: any free port); returns (asyncio server, port)."""
        srv = await asyncio.start_server(self.handle, host, port, limit=MAX_REQUEST)
        return srv, srv.sockets[0].getsockname()[1]


class TileFiles:
    """The map's tiles as files (the game's UI cannot fetch http): request() takes the tiles the map wants, newest
    request first; `workers` threads build them (MapTiles.layer_tile), write each to tile_path(root, ...) and call
    on_ready(key, ok) for it as soon as it is done (key = (layer, z, x, y); ok: its file is there).

    Each request replaces the queue: tiles of older requests the newest one does not ask for are dropped before they
    start (the map moved on); tiles being built finish. A tile that failed or had no imagery is skipped by requests
    for retry_s (the map asks again every few seconds while it misses one)."""

    def __init__(self, maptiles, root, on_ready=None, workers=FILE_WORKERS, retry_s=RETRY_S, clock=time.monotonic,
                 wall=time.time):
        self.maptiles = maptiles
        self.root = root
        self.on_ready = on_ready
        self.workers = workers
        self.retry_s = retry_s
        self.clock = clock
        self.wall = wall                    # (unix s: a stand-in's until)
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="map-tiles")
        self._lock = threading.Lock()
        self._want = []             # keys still to build, in order (the newest request's)
        self._running = set()       # keys being built
        self._failed = {}           # key -> clock() of its failure / "no imagery"
        self._prov = {}             # key -> (stand-ins built, clock() when it may be built again): PROV_DIR
        self._active = 0            # worker loops running
        self.stats = {"built": 0, "had": 0, "missing": 0, "failed": 0, "dropped": 0, "stand_in": 0}
        self._since_prune = PRUNE_EVERY             # a prune at the first request (old files of earlier sessions)
        self.started = time.time() - 0.05                  # (sweep_sat: files written before this)
        # (0.05 s earlier: Linux stamps a file with the last kernel tick, up to 10 ms before the exact clock, and the sweep
        # took a tile written right after the start for an old one)
        self._cert_lock = threading.Lock()
        self._certified = None                      # (_certify: whether final "sat" tiles may be written, once a run)
        self._pruning = False

    def request(self, keys):
        """keys: [(layer, z, x, y)], the most wanted first. Never blocks (no file access here)."""
        now = self.clock()
        with self._lock:
            self._failed = {k: t for k, t in self._failed.items() if now - t < self.retry_s}
            want = [k for k in dict.fromkeys(keys) if k not in self._running and k not in self._failed
                    and not (k in self._prov and now < self._prov[k][1])]
            ws = set(want)
            self.stats["dropped"] += sum(1 for k in self._want if k not in ws)
            self._want = want
            n = min(self.workers - self._active, len(want))
            self._active += n
        for _ in range(n):
            self.pool.submit(self._work)
        self._maybe_prune()

    def _digest(self):
        cd = getattr(self.maptiles, "chain_digest", None)
        return cd() if cd is not None else None

    def _certify(self):
        """Whether this run may write final "sat" tiles (the tile's own file) here. The invariant: a final FORMAT_FILE
        ("4 <digest>") certifies every "sat" tile file under the folder as built from that chain. So the first final
        "sat" tile waits for begin_sweep (once a run): "clean" (the marker names this chain) or "pending" (the older one
        withdrawn, for a changed PLACE_KEYED source's place at least) allow them;
        "unmarked" (the marker could not be replaced: Windows, held open) or a refused root (a
        link) do not, and this run's "sat" tiles are stand-ins (PROV_DIR, never certified; Codex r2 P2 on slice M of
        #1613). The other layers do not depend on the chain."""
        with self._cert_lock:
            if self._certified is None:
                try:
                    state = begin_sweep(self.root, self._digest())
                except Exception as e:      # (never the map's business)
                    log.debug("map tiles sweep: %s", e)
                    state = None
                self._certified = state in ("clean", "pending")
                if not self._certified:
                    log.info("map tiles: the satellite tile folder could not be marked for this imagery chain (%s); its"
                             " tiles are kept as stand-ins this run", state or "refused")
            return self._certified

    def start_sweep(self):
        """At the server's start, before any tile is asked for (Codex r1 P2-1 on slice M of #1613: a view whose files
        were all there asked for none, so the sweep never ran and the old chain's tiles stayed): the format file checked
        now and, for another chain, made PENDING before this returns (_certify); the old files deleted on the prune
        thread. A refused root (a link: plain_root) is left alone: no sweep, no prune (Codex r2 P1). Two servers at once
        on one folder with different chains are not told apart: the last to sweep publishes its marker, and tiles the
        other one writes after that one's start stay until the next sweep."""
        self._certify()
        if plain_root(self.root):
            self._maybe_prune(force=True)

    def _maybe_prune(self, force=False):
        with self._lock:
            if self._pruning or (self._since_prune < PRUNE_EVERY and not force):
                return
            self._pruning, self._since_prune = True, 0

        def run():
            try:
                if not plain_root(self.root):   # (a link: nothing under it deleted, Codex r2 P1)
                    return
                k = sweep_sat(self.root, self.started, digest=self._digest())
                if k:
                    log.info("map tiles: %d files of an older format or imagery chain removed (built again when shown)",
                             k)
                k = prune(self.root)
                if k:
                    log.info("map tiles: %d old files removed (at most %d kept)", k, MAX_FILES)
            except Exception as e:      # (never the map's business)
                log.debug("map tile prune: %s", e)
            finally:
                self._pruning = False
        threading.Thread(target=run, name="map-prune", daemon=True).start()

    def pending(self):
        """(queued, being built) counts."""
        with self._lock:
            return len(self._want), len(self._running)

    def _work(self):
        while True:
            with self._lock:
                if not self._want:
                    self._active -= 1
                    return
                key = self._want.pop(0)
                self._running.add(key)
            ok = False
            try:
                ok = self._build(key)
            except Exception:                   # never lose a worker over one tile
                log.exception("map tile %s failed", key)
            finally:
                with self._lock:
                    self._running.discard(key)
                    if not ok:
                        self._failed[key] = self.clock()
            cb = self.on_ready
            if cb is not None:
                try:
                    cb(key, ok)
                except Exception as e:          # (the connection closed meanwhile)
                    log.debug("map tile ready %s: %s", key, e)

    def _build(self, key):
        layer, z, x, y = key
        path = tile_path(self.root, layer, z, x, y)
        prov = prov_path(self.root, z, x, y) if layer == "sat" else None
        if os.path.exists(path):
            self.stats["had"] += 1
            self._drop_prov(key, prov)
            return True
        try:
            got = self.maptiles.layer_tile(layer, z, x, y)
        except imagerymod.ImageryError as e:    # an unreachable source: the map asks again later
            log.debug("map tile %s: %s", key, e)
            self.stats["failed"] += 1
            return False
        if got is None:
            self.stats["missing"] += 1
            return False
        data, final, until = got
        if prov is not None and final and not self._certify():
            final, until = False, None          # (the folder's marker does not name this chain: a stand-in)
        if prov is not None and not final:
            # a stand-in: kept apart, built again later (the mod keeps asking while it shows one), at the latest when
            # the better source's "nothing there" ends (until)
            with self._lock:
                tries = self._prov.get(key, (0, 0.0))[0]
                wait = PROV_RETRY_S[min(tries, len(PROV_RETRY_S) - 1)]
                if until is not None:
                    wait = min(wait, max(1.0, until - self.wall()))
                self._prov[key] = (tries + 1, self.clock() + wait)
            self.stats["stand_in"] += 1
            return self._write(key, prov, data)
        ok = self._write(key, path, data)
        if ok:
            self.stats["built"] += 1
            self._drop_prov(key, prov)
        return ok

    def _drop_prov(self, key, prov):
        """The real tile is there: its stand-in's file and retry go."""
        with self._lock:
            self._prov.pop(key, None)
        if prov is not None:
            try:
                os.remove(prov)
            except OSError:
                pass

    def _write(self, key, path, data):
        """data written to path (atomically); whether the file is there."""
        # a temporary name of this thread's own: two writers of the same tile renamed each other's file away
        # (blank map squares, Paris 2026-10-15)
        tmp = f"{path}.{threading.get_ident()}.tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "wb") as f:
                f.write(data)
            staging.replace_cached(tmp, path)
        except OSError as e:
            log.debug("map tile %s: %s", key, e)
        ok = os.path.exists(path)
        if ok:
            self._since_prune += 1
        return ok

    def close(self):
        with self._lock:
            self._want = []
        self.pool.shutdown(wait=False)
