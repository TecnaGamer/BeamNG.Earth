"""The in-game map's cache view (the user, 2026-10-28: "in the map add a view that shows what's been cached (and at
what detail) in the map"): glue between the download cache (cache.Cache), the revisit cache's sidecar (revisit.py)
and the Rust index (native/earthfast cachemap.rs: CoverIndex), which keeps every cached tile by place and answers the
map's cache_map with a grid of levels.

The index is built once from the cache's in-memory keys after its start-up walk (no disk walk), on a background
thread; after that the cache's on_change hook queues only new and removed keys (never a repeat hit: the hot path
pays nothing), applied before the next query. The revisit items' places come from their sidecar files (read after
the start-up compaction, then only their new lines).

Modes (cache_map's mode): summary (none / some data / far-field data / ready to drive), elevation and imagery (the
detail zoom), map data (some layers / every layer a drive needs), world (what was built for some anchor: by this
version and settings, or an older one; not in the map's UI yet).
"""
import base64
import itertools
import logging
import os
import threading

import numpy as np
from PIL import Image

import cipstore
import fast
import missindex
import revisit

log = logging.getLogger("earthd.covermap")

DEM, IMG = 1, 2                 # CoverIndex classes; map data layers from LAYER0 (ALL_LAYERS order)
LAYER0 = 16
ABSENT0 = 200                   # per source of photos that hold only some places (local): where it has nothing
WORLD0 = 1000                   # world rows: WORLD0 + 2 * group + near
MODES = {"summary": 0, "elevation": 1, "imagery": 2, "mapdata": 3, "world": 4}
GRID_MIN_Z, GRID_MAX_Z = 6, 16  # the map asks at clamp(round(view zoom) + 3, 6, 16)
MAX_CELLS = 16384
DRIVE_LAYERS = ("roads", "buildings", "water", "landcover")     # what a road tile and the ground need of a cell
# the summary's thresholds (zooms): far-field data = the far rings' DEM and photos; ready to drive = the near
# terrain's DEM zoom (dem.FINE_ZOOM where Mapterhorn has lidar, else what it has: dem.coverage_index) and photos
# at least this deep, or as deep as the photo sources in use come at the place (_photo_plan); some data = anything at
# about city scale
FAR_DEM_Z, SOME_DEM_Z = 11, 10
DRIVE_IMG_Z, FAR_IMG_Z, SOME_IMG_Z = 16, 13, 11
IMG_TEXEL_M = 1.0               # the ground photo's texel (areas.IMG_TEXEL_M, earthd BASE_RENDER_PX)
SAMPLES = 4                     # of a cell wider than a coverage probe or an aerial pack: this many a side looked at
PROBE_READ_S = 0.3              # coverage probes decoded (is it blank?) per question at most; the next one goes on
CIP_KEYS = "mapdata/raw/cip/"   # the compact cells (cip.py): one file with many layers of a map data cell
CIP_READ_S = 0.3                # their heads (which layers) read per question at most: the view's own first
ADD_CHUNK = 50000               # keys per call while the index is built (the lock is let go between them)
SIDECAR_EVERY_S = 2.0           # the sidecar files are looked at for new lines at most this often
# The server's worker processes download DEM tiles and build map data cells themselves (blockworker: their own
# producers, without the cache's bookkeeping): those files reach the cache's index at its next start-up walk only. A
# view this close (grid zoom) has its tiles looked up on disk (the folders of its columns), at most every FRESHEN_S
# for the same view and FRESHEN_ANY_S for any, and the files the cache does not know handed to it (cache.wrote: they
# count against the cap from now on, and the hook brings them here).
FRESHEN_MIN_Z = 12
FRESHEN_S, FRESHEN_ANY_S = 15.0, 5.0     # (a city view: 25-70 ms of directory listings, 2026-10-28)
FRESHEN_ZOOMS_UP = 4            # tiles down to this many zooms coarser than the grid
FRESHEN_MAX_FILES = 200000


def rules(mapdata=None):
    """CoverIndex rules: (cache-key prefix, class, fixed zoom 0) for the DEM sources, the imagery chain's sources and,
    with map data, the current version of every layer (an older layer version or release is never read again)."""
    import dem as demmod
    import imagery as imagerymod
    out = [(demmod.mapterhorn_cache_prefix(), DEM, 0), (f"dem/{demmod.AWS['name']}/", DEM, 0)]
    out += [(f"imagery/{name}/", IMG, 0) for name in sorted(imagerymod.SOURCES)]
    if mapdata is not None:
        import mapcells
        import mapdata as mapdatamod
        root = os.path.abspath(mapdata.cache_dir)
        for i, layer in enumerate(mapdatamod.ALL_LAYERS):
            p = os.path.relpath(mapdata.path(mapcells.CellKey(14, 0, 0), layer), root)
            parts = p.replace(os.sep, "/").split("/")[:-3]       # (.../<layer>/14/0/0.npz)
            out.append(("/".join(parts) + "/", LAYER0 + i, 0))
    return out


def local(src):
    """Does an imagery source hold only some places (its box, its coverage probes, a coverage file)? Not the ones that
    draw the whole world (Sentinel-2's)."""
    return bool(src.bounds or src.probe_zooms or src.coverage)


class CoverMap:
    """One per server. query() from any thread (the event loop's executor).

    imagery: a function giving the server's imagery.Imagery (None: photos off), whose chain says how deep the photos
    of a place can be; no function: DRIVE_IMG_Z everywhere."""

    def __init__(self, cache, cache_dir, mapdata=None, signature=None, imagery=None):
        fast.require(101, "CoverIndex")
        import mapdata as mapdatamod
        import dem as demmod
        import imagery as imagerymod
        self.cache = cache
        self.cache_dir = cache_dir
        self.signature = signature or (lambda: {})
        self.layers = [LAYER0 + i for i in range(len(mapdatamod.ALL_LAYERS))] if mapdata is not None else []
        self.drive_mask = sum(1 << mapdatamod.ALL_LAYERS.index(n) for n in DRIVE_LAYERS) if mapdata is not None else 0
        self.rules = rules(mapdata)
        self.mt_prefix = demmod.mapterhorn_cache_prefix()
        # a local source's misses are kept apart from the photos: "nothing there" of one source says nothing of the
        # next one's (a global source's do count as photos: there is no better one)
        own = sorted(n for n, src in imagerymod.SOURCES.items() if local(src)) if imagery is not None else ()
        self.absent = {name: ABSENT0 + i for i, name in enumerate(own)}
        self.idx = fast._ef.CoverIndex(self.rules + [(f"absent/{n}/", c, 0) for n, c in self.absent.items()] +
                                       [(f"cip/{n}/", LAYER0 + i, 0) for i, n in enumerate(mapdatamod.ALL_LAYERS)])
        self.mapdata = mapdata
        self.cips = {}                      # compact cell's key -> the index keys of its layers, None: not read yet
        self.cips_new = set()               # ... those not read yet
        self.imagery = imagery
        self.blanks = {}                    # coverage probe file -> (its mtime, size, is it blank)
        self.fresh = (None, -1e18)          # (the last freshened view, when)
        self.lock = threading.Lock()        # the index (a Rust object: one caller at a time)
        self.pending = []                   # (key, added) from the cache's hook, under the cache's lock
        self.ready = False
        self.gen = 0                        # bumped whenever the index changed (the map redraws)
        self.groups = {}                    # (code, sig) -> group id of the sidecar rows
        self.seen = set()                   # (kind, key) rows counted
        self.offsets = {}                   # sidecar path -> bytes read
        self.sidecar_at = -1e18
        self.caps_id = None
        self.misses = {}                    # column key ("dem/mapterhorn/<release>/16/1") -> (ys of index lines, ys of marker files)
        self.root = os.path.abspath(cache_dir) + os.sep
        self._thread = None

    # --- building ---------------------------------------------------------------------------------
    def start(self):
        self._thread = threading.Thread(target=self._run, name="covermap", daemon=True)
        self._thread.start()
        return self

    def _changed(self, key, added):
        self.pending.append((key, added))   # (under the cache's lock: cache.used / forget / _remove)

    def _cip_event(self, path):
        """cip's listener: a compact cell this process downloaded (or had)."""
        path = os.path.abspath(path)
        if path.startswith(self.root) and self.cache is not None and os.path.exists(path):
            with self.cache._lock:
                self.pending.append((path[len(self.root):].replace(os.sep, "/"), True))

    def _cip_cells(self, z, x0, y0, w, h):
        """The layers of the compact cells not read yet, into the index: a layer the build holds has no file of its own
        (MapData.has, so a pre-cache makes none), and only the cell's head says which ones it holds. Those of the build
        in use, once it is open."""
        import time

        import mapcells
        import mapdata as mapdatamod
        arch = self.mapdata.cip.opened() if self.cips_new and getattr(self.mapdata, "cip", None) is not None else None
        if arch is None:
            return
        pre = os.path.relpath(os.path.join(arch.dir, "tiles"), self.root).replace(os.sep, "/") + "/"
        with self.lock:
            pending = list(self.cips_new)
        todo = {}
        for k in pending:
            if not k.startswith(pre):
                continue
            parts = k[len(pre):].split("/")
            if len(parts) != 3:
                continue
            zs, xs, leaf = parts
            ys, _, ext = leaf.partition(".")
            if not all(v.isdigit() and len(v) <= 5 for v in (zs, xs, ys)):
                continue
            tz, tx, ty = int(zs), int(xs), int(ys)
            if (tz == 14 and ext == "cip") or (tz == cipstore.PARENT and "." + ext == cipstore.SUFFIX
                                               and arch.store is not None):
                todo[k] = tz, tx, ty

        def out_of_view(k):
            tz, tx, ty = todo[k]
            s = tz - z
            x, y = (v >> s if s >= 0 else v << -s for v in (tx, ty))
            r = 1 if s >= 0 else 1 << -s
            return not (x0 - r < x < x0 + w and y0 - r < y < y0 + h)
        layers = [n for n in mapdatamod.ALL_LAYERS if mapdatamod._cip_layer(n)]
        t0, got = time.monotonic(), {}
        for k in sorted(todo, key=out_of_view):
            tz, tx, ty = todo[k]
            cells = [todo[k]] if tz == 14 else arch.store.members(tx, ty)
            got[k] = []
            for xyz in cells:
                cell = mapcells.CellKey(*xyz)
                got[k].extend(f"cip/{n}/14/{cell.x}/{cell.y}.npz" for n in layers
                              if self.mapdata.cip.has_section(cell, f"m:{mapdatamod.MapData.layer_name(n)}"))
            if time.monotonic() - t0 > CIP_READ_S:
                break
        with self.lock:
            for k, keys in got.items():
                if k in self.cips_new:          # (not removed meanwhile, nor read by another question)
                    self.cips_new.discard(k)
                    self.cips[k] = keys
                    self.idx.add(keys)
            if got:
                self.gen += 1

    def _miss_event(self, path, added):
        """missindex's listener: a miss this process recorded, cleared or migrated, as its old marker's key."""
        if not path.startswith(self.root):
            path = os.path.abspath(path)
            if not path.startswith(self.root):
                return
        key = path[len(self.root):].replace(os.sep, "/")
        cache = self.cache
        if cache is None:
            return
        with cache._lock:
            self.pending.append((key, added, True))

    def _ops(self, items):
        """[(key, added)] (cache keys: files, old marker files "<col>/<y>.404" among them, miss index files
        "<col>/_misses") and [(key, added, True)] (missindex's listener: an index line of this process, by its marker
        key) as the index's [(key, added)]: a miss counted once whether it is an old marker file, an index line or
        both; a miss index file's lines read (missindex.column) when it is new or changed, all dropped when it is gone.
        Under self.lock."""
        out = []
        for item in items:
            key, added, line = item[0], item[1], len(item) > 2
            if key.startswith(CIP_KEYS):
                if not added:
                    self.cips_new.discard(key)
                    out += [(k, False) for k in self.cips.pop(key, None) or ()]
                elif key.endswith((".cip", cipstore.SUFFIX)) and key not in self.cips:
                    self.cips[key] = None
                    self.cips_new.add(key)
                continue
            if key.startswith("dem/mapterhorn/") and not key.startswith(self.mt_prefix):
                continue
            col, _, name = key.rpartition("/")
            if name == missindex.NAME:
                lines, files = self.misses.setdefault(col, (set(), set()))
                ys = set(missindex.column(os.path.join(self.root, *col.split("/")))) if added else set()
                out += [(f"{col}/{y}{missindex.SUFFIX}", False) for y in lines - ys if y not in files]
                out += [(f"{col}/{y}{missindex.SUFFIX}", True) for y in ys - lines if y not in files]
                lines.intersection_update(ys)       # (not cleared first: _probed looks at them meanwhile)
                lines.update(ys)
                continue
            d, y = missindex.split(name)
            if d is None:
                out.append((key, added))
                continue
            lines, files = self.misses.setdefault(col, (set(), set()))
            was = y in lines or y in files
            which = lines if line else files
            if added:
                which.add(y)
            else:
                which.discard(y)
            now = y in lines or y in files
            if now != was:
                out.append((key, now))
        return [(self._absent_key(k), added) for k, added in out]

    def _absent_key(self, key):
        """A local photo source's miss under its own name in the index (self.absent); any other key as it is."""
        if key.startswith("imagery/") and key.endswith(missindex.SUFFIX):
            name = key.split("/", 2)[1]
            if name in self.absent:
                return "absent" + key[len("imagery"):-len(missindex.SUFFIX)] + ".none"
        return key

    def _apply(self, ops):
        """The index's adds and removes in order (runs of one kind per call). Under self.lock."""
        run, add = [], None
        for key, added in ops + [(None, None)]:
            if added is not add and run:
                (self.idx.add if add else self.idx.remove)(run)
                run = []
            if key is not None:
                run.append(key)
                add = added

    def _run(self):
        try:
            self.build()
        except Exception:
            log.exception("cache map: index not built (the map's cache view stays empty)")

    def build(self, wait=None):
        """The index from the cache's keys (after its start-up walk) and the sidecar lines (after the compaction)."""
        import time

        import cip
        cache = self.cache
        if cache is not None:
            ev = getattr(cache, "_ready_ev", None)
            while ev is not None and not ev.wait(wait if wait is not None else 60.0):
                if wait is not None:
                    return False
            t0 = time.perf_counter()
            with cache._lock:                   # the hook and the snapshot at one moment: nothing missed or doubled
                cache.on_change = self._changed
                keys = list(cache._entries)
            if self._miss_event not in missindex.listeners:
                missindex.listeners.append(self._miss_event)
            if self._cip_event not in cip.listeners:
                cip.listeners.append(self._cip_event)

            def through_ops(k):
                return k.endswith((missindex.SUFFIX, "/" + missindex.NAME)) or k.startswith(CIP_KEYS)
            special = [k for k in keys if through_ops(k)]
            if special:
                keys = [k for k in keys if not through_ops(k)]
                with self.lock:
                    keys += [k for k, added in self._ops([(k, True) for k in special])]
            n = 0
            for i in range(0, len(keys), ADD_CHUNK):
                with self.lock:
                    n += self.idx.add(keys[i:i + ADD_CHUNK])
            log.info("cache map: %d of %d cached files indexed by place in %.2f s", n, len(keys),
                     time.perf_counter() - t0)
        revisit.COMPACTED.wait(120.0 if wait is None else wait)
        with self.lock:
            self._sidecars(force=True)
        self.ready = True
        self.gen += 1
        return True

    def _drain(self):
        """The keys the cache added or removed since the last call, into the index (in order)."""
        cache = self.cache
        if cache is None:
            return
        with self.lock:                     # (taken and applied in one: two questions at once keep the keys' order)
            with cache._lock:
                got, self.pending = self.pending, []
            if got:
                self._apply(self._ops(got))
                self.gen += 1

    def _sidecars(self, force=False):
        """New lines of the revisit sidecar files into the index's world rows. Under self.lock."""
        import time
        now = time.monotonic()
        if not force and now - self.sidecar_at < SIDECAR_EVERY_S:
            return
        self.sidecar_at = now
        d = os.path.join(self.cache_dir, revisit.SUBDIR, revisit.WHERE_DIR)
        try:
            names = sorted(n for n in os.listdir(d) if n.endswith(".tsv"))
        except OSError:
            return
        rows = []
        for name in names:
            p = os.path.join(d, name)
            pos = self.offsets.get(p, 0)
            try:
                if os.path.getsize(p) <= pos:
                    continue
                with open(p, "rb") as f:
                    f.seek(pos)
                    data = f.read()
            except OSError:
                continue
            end = data.rfind(b"\n") + 1         # whole lines only (one being written stays for the next look)
            self.offsets[p] = pos + end
            for line in data[:end].decode("utf-8", "replace").splitlines():
                r = revisit.parse_where(line)
                if r is None or (r[2], r[3]) in self.seen:
                    continue
                self.seen.add((r[2], r[3]))
                gid = self.groups.setdefault((r[0], r[1]), len(self.groups))
                rows.append((WORLD0 + 2 * gid + (1 if r[2] in revisit.NEAR_KINDS else 0), r[6], r[7], r[8], r[9]))
        if rows:
            self.idx.add_rects(rows, 1)
            self.gen += 1

    def freshen(self, z, x0, y0, w, h):
        """The view's tiles written by other processes (FRESHEN_MIN_Z..): handed to the cache. Returns how many."""
        import time
        cache = self.cache
        if cache is None or z < FRESHEN_MIN_Z or not hasattr(cache, "wrote") or not getattr(cache, "ready", False):
            return 0
        now = time.monotonic()
        view, at = self.fresh
        if now - at < FRESHEN_ANY_S or (view == (z, x0, y0, w, h) and now - at < FRESHEN_S):
            return 0
        self.fresh = ((z, x0, y0, w, h), now)
        known = cache._entries          # (membership only: a dict lookup, no lock)
        seen, new, cols = 0, [], []
        arch = self.mapdata.cip.opened() if getattr(self.mapdata, "cip", None) is not None else None
        cips = [os.path.relpath(os.path.join(arch.dir, "tiles"), cache.root).replace(os.sep, "/") + "/"] if arch else []
        for prefix in [r[0] for r in self.rules] + cips:
            base = os.path.join(cache.root, *prefix.rstrip("/").split("/"))
            try:
                zdirs = os.listdir(base)
            except OSError:
                continue
            for zs in zdirs:
                if not zs.isdigit() or not z - FRESHEN_ZOOMS_UP <= int(zs) <= 20:
                    continue
                tz = int(zs)
                if tz >= z:
                    s = tz - z
                    tx0, tx1, ty0, ty1 = x0 << s, ((x0 + w) << s) - 1, y0 << s, ((y0 + h) << s) - 1
                else:
                    s = z - tz
                    tx0, tx1, ty0, ty1 = x0 >> s, (x0 + w - 1) >> s, y0 >> s, (y0 + h - 1) >> s
                zdir = os.path.join(base, zs)
                try:
                    xdirs = [xs for xs in os.listdir(zdir) if xs.isdigit() and tx0 <= int(xs) <= tx1]
                except OSError:
                    continue
                for xs in xdirs:
                    try:
                        with os.scandir(os.path.join(zdir, xs)) as it:
                            for de in it:
                                if de.name == missindex.NAME:      # (another process's misses: read if changed)
                                    cols.append((f"{prefix}{zs}/{xs}/{de.name}", True))
                                    if f"{prefix}{zs}/{xs}/{de.name}" not in known:
                                        new.append(de.path)
                                    continue
                                stem = de.name.split(".", 1)[0]
                                if not stem.isdigit() or not ty0 <= int(stem) <= ty1 or ".tmp" in de.name:
                                    continue
                                seen += 1
                                if f"{prefix}{zs}/{xs}/{de.name}" not in known:
                                    new.append(de.path)
                    except OSError:
                        continue
                    if seen > FRESHEN_MAX_FILES:
                        break
        for p in new:
            cache.wrote(p)
        if cols:
            with self.lock:
                ops = self._ops(cols)
                self._apply(ops)
                if ops:
                    self.gen += 1
        return len(new)

    def _caps(self):
        """Mapterhorn's deepest zoom per z6 tile into the index (once per new coverage list)."""
        import dem as demmod
        cov = demmod.cached_coverage()
        if cov is None or id(cov) == self.caps_id:
            return
        with self.lock:
            self.idx.set_dem_caps([(int(x), int(y), int(z)) for (x, y), z in cov.items()], demmod.GLOBAL_ZOOM)
        self.caps_id = id(cov)

    def world_classes(self):
        """[(class, near, current)] of the sidecar rows' groups."""
        sig = self.signature()
        codes = revisit.current_codes()     # (the code key, and the format markers of items kept across updates)
        out = []
        for (c, s), gid in list(self.groups.items()):
            cur = c in codes and revisit.sig_current(s, sig)
            out += [(WORLD0 + 2 * gid, False, cur), (WORLD0 + 2 * gid + 1, True, cur)]
        return out

    # --- the map's question -------------------------------------------------------------------------
    def query(self, z, x0, y0, x1, y1, mode="summary"):
        """The cache_map_result fields for the zoom-z cells x0..x1, y0..y1 (inclusive; clipped to the world):
        {z, x0, y0, w, h, cells (base64 of w * h levels, north row first), gen, ready}. ValueError on a bad ask."""
        import math
        if self.cache is not None and hasattr(self.cache, "walk_soon"):
            self.cache.walk_soon()              # (the view needs the cache's walk: it waits WALK_DELAY_S otherwise)
        revisit.COMPACT_SOON.set()              # (and the start-up prune's compaction: back to normal I/O priority)
        if isinstance(z, bool) or not isinstance(z, int) or not GRID_MIN_Z <= z <= GRID_MAX_Z:
            raise ValueError(f"cache map zoom {z!r}: {GRID_MIN_Z}..{GRID_MAX_Z}")
        m = MODES.get(mode or "summary")
        if m is None:
            raise ValueError(f"cache map mode {mode!r}: one of {', '.join(MODES)}")
        n = 1 << z
        vals = []
        for v in (x0, y0, x1, y1):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError("cache map: x0, y0, x1, y1 must be numbers")
            vals.append(int(v))
        x0, y0, x1, y1 = (max(0, min(n - 1, v)) for v in vals)
        if x1 < x0 or y1 < y0:
            raise ValueError("cache map: an empty box")
        w, h = x1 - x0 + 1, y1 - y0 + 1
        if w * h > MAX_CELLS:
            raise ValueError(f"cache map: {w} x {h} cells (at most {MAX_CELLS})")
        out = {"z": z, "x0": x0, "y0": y0, "w": w, "h": h, "ready": self.ready}
        if not self.ready:
            out.update(cells="", gen=self.gen)
            return out
        try:
            self.freshen(z, x0, y0, w, h)
        except Exception as e:          # (the view as the cache knows it)
            log.debug("cache map: freshen: %s", e)
        self._drain()
        self._cip_cells(z, x0, y0, w, h)
        with self.lock:
            self._sidecars()
        self._caps()
        if m == MODES["summary"]:
            cells = self._summary(z, x0, y0, w, h)
        else:
            world = self.world_classes() if m == MODES["world"] else []
            with self.lock:
                cells = self.idx.grid(z, x0, y0, w, h, m, dem=DEM, img=IMG, layers=self.layers,
                                      drive_mask=self.drive_mask, world=world)
        out.update(cells=base64.b64encode(cells).decode("ascii"), gen=self.gen)
        return out

    def _summary(self, z, x0, y0, w, h):
        """The summary's levels (bytes, w * h) of the zoom-z cells from x0, y0. What "ready to drive" asks of a cell
        depends on its latitude (the near terrain's DEM zoom, as the anchor's there: earthd.new_anchor; the photo
        sources' depth), not on the view's: the rows with the same thresholds are one grid (a view crosses very few of
        these limits)."""
        import dem as demmod
        import imagery as imagerymod
        im = self.imagery() if self.imagery is not None else None
        spent = [0.0]                       # s of this question's PROBE_READ_S

        def asks(y):
            lat = imagerymod.tile_lat(z, y + 0.5)
            plan = (DRIVE_IMG_Z, ()) if self.imagery is None else self._photo_plan(im.chain if im else (), lat)
            return demmod.zoom_for(lat, 1.25, demmod.FINE_ZOOM), plan
        out = []
        for (hm, plan), rows in itertools.groupby(range(y0, y0 + h), key=asks):
            rows = list(rows)
            out.append(self._levels(im, z, x0, rows[0], w, len(rows), hm, plan, spent))
        if spent[0]:                        # (more is known than at the last answer)
            with self.lock:
                self.gen += 1
        return b"".join(out)

    @staticmethod
    def _photo_plan(chain, lat):
        """(zoom, ((source, its zoom), ...)): how deep the ground photo's sources come at latitude lat. zoom: that of
        the first source of the chain that draws the whole world (the ones after it are never asked on land; 0 without
        one: --imagery off); the local sources before it, whose photos the ground takes where they have any. As
        imagery.Imagery's own choice for the ground photo's texel: each source's zooms at the latitude (zoom_caps),
        the views it draws (view_ok, min_zoom)."""
        import imagery as imagerymod
        zw = imagerymod.zoom_for(lat, IMG_TEXEL_M)
        base, some = 0, []
        for src in chain:
            mz, mv = imagerymod.zoom_caps(src, lat)
            z = min(zw, mz)
            if z < src.min_zoom or not imagerymod.view_ok(src, zw, mz, mv):
                continue
            if not local(src):
                base = z
                break
            some.append((src, z))
        return min(base, DRIVE_IMG_Z), tuple(s for s in some if min(s[1], DRIVE_IMG_Z) > base)

    def _levels(self, im, z, x0, y0, w, h, hm, plan, spent):
        """The summary's levels (bytes) of a block of cells with one set of thresholds (plan: _photo_plan's). Asked for
        the whole world's photos first; only the cells ready with those are looked at again where a local source's
        deeper ones may be (_better)."""
        base, some = plan
        top = min(DRIVE_IMG_Z, max([base] + [sz for _, sz in some]))
        far = min(FAR_IMG_Z, base or top)

        def grid(img):
            with self.lock:
                return self.idx.grid(z, x0, y0, w, h, MODES["summary"], dem=DEM, img=IMG, layers=self.layers,
                                     drive_mask=self.drive_mask, hm_zoom=hm, far_dem=FAR_DEM_Z, drive_img=img,
                                     far_img=far, some_dem=SOME_DEM_Z, some_img=SOME_IMG_Z)
        cells = grid(base)
        if top == base or 3 not in cells:
            return cells
        out = np.frombuffer(cells, np.uint8).reshape(h, w)
        deep = np.frombuffer(grid(top), np.uint8).reshape(h, w)
        ask = np.nonzero((out == 3) & (deep != 3))
        if not len(ask[0]):
            return cells
        need = self._better(im, z, x0, y0, w, h, ask, base, some, spent)
        out = out.copy()
        for v in np.unique(need[need > base]).tolist():
            lv = deep if v == top else np.frombuffer(grid(v), np.uint8).reshape(h, w)
            at = tuple(i[need == v] for i in ask)
            out[at] = lv[at]
        return out.tobytes()

    def _better(self, im, z, x0, y0, w, h, ask, base, some, spent):
        """The photo zoom to ask of each cell (rows, columns: ask) of a block: the deepest of the local sources that may
        have photos there, base where none has. A source is out of a cell when the cell's middle is outside its box, or
        when it is known to have nothing on at least half of the cell: its misses, a coverage probe that is missing or
        blank, a coverage file that lists no pack there. Not known (never asked there): its box stands in, as in
        imagery.sharp_zoom, so a cell just over a border is "far view" until the source was asked about it (the first
        drive there does); the US sources' box is their credits', and past it a probe that found photos counts."""
        import imagery as imagerymod
        rows, cols = ask
        n = 1 << z
        lat = np.array([imagerymod.tile_lat(z, y0 + j + 0.5) for j in range(h)])[rows]
        lon = (x0 + cols + 0.5) / n * 360.0 - 180.0
        need = np.full(len(rows), base, np.int64)
        for src, sz in some:
            v = min(sz, DRIVE_IMG_Z)
            todo = need < v
            box = src.bounds or imagerymod.US_CREDIT_BOXES.get(src.name)
            boxed = (lat > box[0]) & (lon > box[1]) & (lat < box[2]) & (lon < box[3]) if box else \
                np.zeros(len(rows), bool)
            if src.bounds:
                todo &= boxed
            if not todo.any():
                continue
            probe = imagerymod.SOURCES.get(src.probe_source, src)
            for name, deepest in {(src.name, 99), (probe.name, max(src.probe_zooms, default=0))}:
                if name in self.absent:
                    with self.lock:
                        got = self.idx.grid(z, x0, y0, w, h, MODES["imagery"], img=self.absent[name])
                    got = np.frombuffer(got, np.uint8).reshape(h, w)[ask]
                    todo &= (got == 0) | (got > deepest)       # (over 0x80: on less than half of the cell)
            i = np.nonzero(todo)[0]
            if not len(i):
                continue
            if src.coverage:
                cov = im.aerial()
                has = self._share(z, x0 + cols[i], y0 + rows[i], sz - src.pack, lambda x, y: cov.known(sz, x, y))
            elif src.probe_zooms:
                has = self._share(z, x0 + cols[i], y0 + rows[i], max(src.probe_zooms),
                                  lambda x, y: self._probed(probe, src.probe_zooms, x, y, spent))
            else:
                has = np.zeros((2, len(i)))
            need[i[(has[1] < 0.5) & (boxed[i] | (has[0] > 0))]] = v
        return need

    @staticmethod
    def _share(z, xs, ys, tz, state):
        """The shares (yes, no) of each zoom-z cell (xs, ys) by state(x, y) of the zoom-tz tiles in it, or over it:
        True, False, or None (not known); of a cell with very many of them, SAMPLES a side."""
        n = 2.0 ** (tz - z)
        k = min(SAMPLES, max(1, int(n)))
        d = (np.arange(k) + 0.5) / k
        tx, ty = (((v[:, None] + d) * n).astype(np.int64) for v in (xs, ys))
        at, back = np.unique((tx[:, None, :] << tz) + ty[:, :, None], return_inverse=True)
        got = [state(*divmod(v, 1 << tz)) for v in at.tolist()]
        return [np.array([g is v for g in got], float)[back].reshape(len(xs), -1).mean(axis=1) for v in (True, False)]

    def _probed(self, src, zooms, x, y, spent):
        """What the coverage probes on disk of source src (imagery.Imagery._probe_status) say of the tile (x, y) of the
        finest of the zooms: True photos there, False none (a miss, or a blank tile), None not (all) asked yet. One not
        read yet, with PROBE_READ_S used up, passes for photos: the cell waits, it is never ready too early."""
        for pz in sorted(zooms):
            s = max(zooms) - pz
            col = f"imagery/{src.name}/{pz}/{x >> s}"
            if any(y >> s in ys for ys in self.misses.get(col, ())):
                return False
            blank = self._blank(os.path.join(self.root, *col.split("/"), f"{y >> s}.jpg"), spent)
            if blank is not False:
                return None if blank is None else False
        return True

    def _blank(self, path, spent):
        """Is a photo tile on disk one colour (a service's way to say "nothing here")? None: no such file. Read once;
        False while PROBE_READ_S leaves no time for it (spent: this question's s so far)."""
        import time

        import imagery as imagerymod
        try:
            st = os.stat(path)
        except OSError:
            return None
        got = self.blanks.get(path)
        if got is None or got[:2] != (st.st_mtime_ns, st.st_size):
            if spent[0] > PROBE_READ_S:
                return False
            t0 = time.perf_counter()
            try:
                with Image.open(path) as im:
                    blank = imagerymod.is_uniform(np.asarray(im.convert("RGB")))
            except (OSError, ValueError):       # (not a picture: imagery drops it and asks again)
                return None
            finally:
                spent[0] += time.perf_counter() - t0
            if len(self.blanks) > 20000:
                self.blanks.clear()
            got = self.blanks[path] = (st.st_mtime_ns, st.st_size, blank)
        return got[2]

    def close(self):
        if self._miss_event in missindex.listeners:
            missindex.listeners.remove(self._miss_event)
        import cip
        if self._cip_event in cip.listeners:
            cip.listeners.remove(self._cip_event)
        if self.cache is not None and self.cache.on_change == self._changed:
            with self.cache._lock:
                self.cache.on_change = None
