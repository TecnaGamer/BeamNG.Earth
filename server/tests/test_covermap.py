"""The map's cache view (covermap.py, native cachemap.rs): cache keys by place, the detail levels from coverage at
every grid zoom (children covering part of a cell, parents covering it whole), map data layers, the summary's
readiness, the world rows of the revisit sidecar (current vs built by an older version / settings), and the
query's checks. No network, no game."""
import base64
import glob
import io
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import areas  # noqa: E402
import cip  # noqa: E402
import covermap  # noqa: E402
import dem as demmod  # noqa: E402
import imagery  # noqa: E402
import mapcells  # noqa: E402
import mapdata as mapdatamod  # noqa: E402
import netfetch  # noqa: E402
import revisit  # noqa: E402
import tilepack  # noqa: E402

REL = "2026-09-23.1"


class FakeCache:
    """The parts of cache.Cache the view uses: its keys, lock and ready event."""

    def __init__(self, keys):
        self._lock = threading.Lock()
        self._entries = dict.fromkeys(keys)
        self._ready_ev = threading.Event()
        self._ready_ev.set()
        self.on_change = None


class FakeMapData:
    def __init__(self, root):
        self.cache_dir = root
        self.release = REL

    def path(self, key, layer):
        return mapdatamod.MapData.path(self, key, layer)


def levels(cm, z, x0, y0, x1, y1, mode):
    r = cm.query(z, x0, y0, x1, y1, mode)
    return list(base64.b64decode(r["cells"])), r


def layer_key(layer, x, y):
    lv = mapdatamod.LAYER_VERSIONS.get(layer)
    name = layer if lv is None else f"{layer}.{lv}"
    src = "worldcover/v200-2021" if layer == "landcover" else f"overture/{REL}"
    if layer == "canopy":
        src = "chm/v2-ml3"
    return f"mapdata/v{mapdatamod.VERSION}/{src}/{name}/14/{x}/{y}.npz"


class CoverMapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        revisit.COMPACTED.set()

    def make(self, keys, mapdata=True, signature=None):
        cm = covermap.CoverMap(FakeCache(keys), self.tmp.name, FakeMapData(self.tmp.name) if mapdata else None,
                               signature)
        self.assertTrue(cm.build(wait=1.0))
        return cm

    def test_keys_by_class(self):
        cm = self.make(["dem/mapterhorn/0.0.13/15/100/200.webp", "dem/aws-terrarium/15/100/200.png",   # one tile, two sources
                        "dem/mapterhorn/16/1/3.webp", "dem/mapterhorn/0.0.14/16/1/4.webp",
                        "dem/mapterhorn/0.0.13/16/1/2.404", "imagery/usgs/17/5/6.jpg", "imagery/eoxmap/10/1/1.jpg",
                        "imagery/usgs-ds1-full/16/1/1.png", "dem/decoded/v4/g1/12/1/1.npy", "mapdata/raw/x.blk",
                        layer_key("roads", 4700, 6250), "mapdata/v2/overture/2026-01-01.0/roads.7/14/1/1.npz",
                        "mapdata/v2/overture/" + REL + "/roads.6/14/1/1.npz", "gravity/egm.npz"])
        self.assertEqual(cm.idx.count(covermap.DEM), (1, 1), "the same tile from two sources counts once")
        self.assertEqual(cm.idx.count(covermap.IMG), (1, 0), "the map's own layers and derived folders are not imagery")
        roads = covermap.LAYER0 + mapdatamod.ALL_LAYERS.index("roads")
        self.assertEqual(cm.idx.count(roads), (1, 0), "only the current release and layer version")

    def test_detail_from_children_and_parents(self):
        """A z12 parent covers its z14 cell whole; z16 children over a quarter of it are a partial z16; over half,
        the cell's detail is z16. Coarser grids see the same tiles as parts of their cells."""
        keys = ["dem/mapterhorn/0.0.13/12/1000/1500.webp"]
        keys += [f"dem/mapterhorn/0.0.13/16/{16000 + i}/{24000 + j}.webp" for i in range(2) for j in range(4)]   # half of 4000/6000
        keys += [f"dem/mapterhorn/0.0.13/16/{16004 + i}/{24000 + j}.webp" for i in range(2) for j in range(2)]  # a quarter of 4001
        cm = self.make(keys, mapdata=False)
        cells, r = levels(cm, 14, 4000, 6000, 4002, 6000, "elevation")
        self.assertEqual((r["w"], r["h"]), (3, 1))
        self.assertEqual(cells, [16, 12, 12])
        # (the quarter-covered cell: its z12 parent covers it whole, so z12 is the detail met on half of it)
        cm2 = self.make(keys[1:], mapdata=False)
        cells, _ = levels(cm2, 14, 4000, 6000, 4002, 6000, "elevation")
        self.assertEqual(cells, [16, 16 | 0x80, 0])
        # a z16 grid: the z16 tiles themselves, the z12 parent under the rest
        cells, _ = levels(cm, 16, 16000, 24000, 16003, 24000, "elevation")
        self.assertEqual(cells, [16, 16, 12, 12])
        # a z12 grid: one cell, the parent itself
        cells, _ = levels(cm, 12, 1000, 1500, 1000, 1500, "elevation")
        self.assertEqual(cells, [12])

    def test_misses_count_for_the_summary_not_the_detail(self):
        """404 markers: the source has nothing finer there; the summary counts the cell as resolved, the elevation
        view shows only real data."""
        x, y = 4680, 6260                          # a z14 cell near Baltimore
        keys = [f"dem/mapterhorn/0.0.13/12/{x >> 2}/{y >> 2}.webp"]
        keys += [f"dem/mapterhorn/0.0.13/16/{(x << 2) + i}/{(y << 2) + j}.404" for i in range(4) for j in range(4)]
        keys += [f"imagery/usgs/16/{(x << 2) + i}/{(y << 2) + j}.jpg" for i in range(4) for j in range(4)]
        keys += [layer_key(n, x, y) for n in covermap.DRIVE_LAYERS]
        cm = self.make(keys)
        self.assertEqual(levels(cm, 14, x, y, x, y, "elevation")[0], [12])
        cm.idx.set_dem_caps([(x >> 8, y >> 8, 16)], 12)     # (lidar to z16 there)
        cm.caps_id = "fixed"
        self.assertEqual(levels(cm, 14, x, y, x, y, "summary")[0], [3], "z16 resolved (its misses), photos, map data")
        cm2 = self.make([k for k in keys if not k.endswith(".404")])
        cm2.idx.set_dem_caps([], 12)
        cm2.caps_id = "fixed"
        self.assertEqual(levels(cm2, 14, x, y, x, y, "summary")[0], [3], "no lidar there: z12 is ready")
        cm2.idx.set_dem_caps([(x >> 8, y >> 8, 16)], 12)
        self.assertEqual(levels(cm2, 14, x, y, x, y, "summary")[0], [2], "lidar there: z12 is only the far view")
        cm3 = self.make([k for k in keys if not k.startswith("mapdata")])
        self.assertEqual(levels(cm3, 14, x, y, x, y, "summary")[0], [2], "no map data: far view only")
        self.assertEqual(levels(self.make([]), 14, x, y, x, y, "summary")[0], [0])

    def test_dem_zoom_by_each_rows_latitude(self):
        """The near terrain's DEM zoom is the cell's latitude's, not the view centre's: from ~58.45 deg the ~1 m
        pixels are z15's, and a place there has no z16 tiles; a view centred farther south (a wide one shows the
        whole of Scotland) must not ask for them, nor one centred farther north be content with z15 in the south."""
        z, x = 14, 7950
        north, south = mapcells.cell_of(58.6, 0.0, z).y, mapcells.cell_of(57.0, 0.0, z).y
        keys = []
        for y in (north, south):
            keys += [f"dem/mapterhorn/0.0.13/15/{2 * x + i}/{2 * y + j}.webp" for i in range(2) for j in range(2)]
            keys += [f"imagery/usgs/16/{4 * x + i}/{4 * y + j}.jpg" for i in range(4) for j in range(4)]
            keys += [layer_key(n, x, y) for n in covermap.DRIVE_LAYERS]
        cm = self.make(keys)
        cm.idx.set_dem_caps([(x >> 8, y >> 8, 17) for y in (north, south)], 12)
        cm.caps_id = "fixed"
        with mock.patch.object(demmod, "cached_coverage", return_value=None):
            for y0, y1 in ((north, north), (north, south), (north - 100, south), (north, south + 100), (south, south)):
                cells, _ = levels(cm, z, x, y0, x, y1, "summary")
                got = [cells[y - y0] for y in (north, south) if y0 <= y <= y1]
                self.assertEqual(got, [v for y, v in ((north, 3), (south, 2)) if y0 <= y <= y1], (y0, y1))

    def test_map_data_layers(self):
        x, y = 4680, 6260
        some = [layer_key("buildings", x, y)]
        every = [layer_key(n, x + 1, y) for n in covermap.DRIVE_LAYERS]
        cm = self.make(some + every)
        self.assertEqual(levels(cm, 14, x, y, x + 2, y, "mapdata")[0], [1, 2, 0])
        self.assertEqual(levels(cm, 16, x << 2, y << 2, (x << 2) + 4, y << 2, "mapdata")[0], [1, 1, 1, 1, 2],
                         "a finer grid: the cell's layers in each of its children")
        z12 = levels(cm, 12, x >> 2, y >> 2, x >> 2, y >> 2, "mapdata")[0]
        self.assertEqual(z12, [1], "a coarser grid: every layer on less than half of it")

    def test_world_rows_current_and_old(self):
        """The revisit sidecar's rows: near (roads, plans) and far kinds, current when the code and every named
        setting match world_signature(), else built by an older version or settings."""
        d = self.tmp.name
        cur = {"sidewalks": True, "md": {"overture": REL}}
        wd = os.path.join(d, revisit.SUBDIR, revisit.WHERE_DIR)
        os.makedirs(wd)
        code = revisit.code_key()
        good, stale = revisit.sig(sidewalks=True, md={"overture": REL}), revisit.sig(sidewalks=False)
        rows = [(code, good, "roads", "k1", 39.30, -76.60), (code, stale, "roads", "k2", 39.30, -76.50),
                ("0" * 16, good, "far", "k3", 39.20, -76.60), (code, good, "far", "k4", 39.20, -76.50)]
        with open(os.path.join(wd, "1_1.tsv"), "w") as f:
            for c, s, kind, k, lat, lon in rows:
                f.write(f"{c}\t{s}\t{kind}\t{k}\t{lat}\t{lon}\t{lat:.6f}\t{lon:.6f}\t{lat + 0.002:.6f}\t{lon + 0.002:.6f}\n")
            f.write("half a line without its end")
        cm = self.make([], signature=lambda: cur)
        z = 14

        def cell(lat, lon):
            k = mapcells.cell_of(lat + 0.001, lon + 0.001, z)
            return levels(cm, z, k.x, k.y, k.x, k.y, "world")[0][0]
        self.assertEqual(cell(39.30, -76.60), 4, "near, current")
        self.assertEqual(cell(39.30, -76.50), 3, "near, older settings")
        self.assertEqual(cell(39.20, -76.60), 1, "far, older code")
        self.assertEqual(cell(39.20, -76.50), 2, "far, current")
        cur["sidewalks"] = False                       # the settings changed: the old row is the current one now
        self.assertEqual(cell(39.30, -76.60), 3)
        self.assertEqual(cell(39.30, -76.50), 4)
        # the line being written comes in once it is whole; a row seen before is not counted twice
        with open(os.path.join(wd, "1_1.tsv"), "a") as f:
            f.write("\n")
            f.write(f"{code}\t{good}\troads\tk1\t39.3\t-76.6\t39.3\t-76.6\t39.302\t-76.598\n")
        cm._sidecars(force=True)
        self.assertEqual(len(cm.seen), 4)

    def test_rect_tiles(self):
        import fast
        tiles = fast._ef.cover_rect_tiles(39.28, -76.62, 39.29, -76.61)
        self.assertTrue(1 <= len(tiles) <= 4)
        self.assertTrue(all(t[0] == 15 for t in tiles))
        self.assertEqual(fast._ef.cover_rect_tiles(1.0, 0.0, 0.0, 1.0), [], "an upside-down box")
        self.assertLessEqual(len(fast._ef.cover_rect_tiles(-60, -170, 60, 170)), 64)

    def test_query_checks(self):
        cm = self.make([], mapdata=False)
        for bad in ((5, 0, 0, 1, 1, "summary"), (17, 0, 0, 1, 1, "summary"), (14, 0, 0, 1, 1, "terrain"),
                    (14, 0, 0, 200, 200, "summary"), (14, 5, 5, 4, 5, "summary"), (14, "a", 0, 1, 1, "summary"),
                    (True, 0, 0, 1, 1, "summary")):
            with self.assertRaises(ValueError, msg=bad):
                cm.query(*bad)
        r = cm.query(6, -10, -10, 3, 70, "summary")
        self.assertEqual((r["x0"], r["y0"], r["w"], r["h"]), (0, 0, 4, 64), "clipped to the world")
        self.assertEqual(len(base64.b64decode(r["cells"])), 4 * 64)
        notyet = covermap.CoverMap(None, self.tmp.name)
        self.assertEqual(notyet.query(14, 0, 0, 1, 1)["ready"], False)

    def test_query_wants_the_prune_soon(self):
        """The view waits for the start-up prune's compaction (build: COMPACTED): a query takes the prune out of
        Windows' background mode (revisit.COMPACT_SOON, earthd.prune_own_caches)."""
        revisit.COMPACT_SOON.clear()
        self.addCleanup(revisit.COMPACT_SOON.clear)
        covermap.CoverMap(None, self.tmp.name).query(14, 0, 0, 1, 1)
        self.assertTrue(revisit.COMPACT_SOON.is_set())

    def test_files_from_other_processes_are_found_in_the_view(self):
        """A worker process's DEM tile (no bookkeeping there): a close view finds it on disk, hands it to the cache
        (tracked from now on) and shows it; a far view does not look."""
        import cache as cachemod
        root = self.tmp.name
        c = cachemod.Cache(root, 0, start=False)
        c.scan()
        cm = covermap.CoverMap(c, root)
        self.assertTrue(cm.build(wait=1.0))
        p = os.path.join(root, "dem", "mapterhorn", "0.0.13", "16", "18740", "25070.webp")
        os.makedirs(os.path.dirname(p))
        with open(p, "wb") as f:
            f.write(b"x" * 100)
        with open(p + ".123.456.tmp", "wb") as f:     # (being written: left alone)
            f.write(b"x")
        self.assertEqual(levels(cm, 11, 585, 783, 585, 783, "elevation")[0], [0], "too far out to look")
        cells, _ = levels(cm, 14, 4685, 6267, 4685, 6267, "elevation")
        self.assertEqual(cells, [16 | 0x80])
        self.assertEqual(c.usage(), (100, 1))
        self.assertEqual(cm.freshen(14, 4685, 6267, 1, 1), 0, "the same view again: not before FRESHEN_S")
        c.close()

    def test_hook_queues_until_the_next_query(self):
        cache = FakeCache(["imagery/usgs/16/1/1.jpg"])
        cm = covermap.CoverMap(cache, self.tmp.name)
        cm.build(wait=1.0)
        with cache._lock:
            cache.on_change("imagery/usgs/16/1/2.jpg", True)
            cache.on_change("imagery/usgs/16/1/1.jpg", False)
            cache.on_change("imagery/usgs/16/1/3.jpg", True)
        self.assertEqual(cm.idx.count(covermap.IMG), (1, 0), "queued, not applied in the hook")
        g = cm.gen
        cm.query(14, 0, 0, 1, 1)
        self.assertEqual(cm.idx.count(covermap.IMG), (2, 0))
        self.assertGreater(cm.gen, g)
        cm.close()
        self.assertIsNone(cache.on_change)

    def test_questions_at_once_keep_the_order_of_the_keys(self):
        """A file added and removed again, each taken in by another question: gone, whichever gets the index first."""
        cm = self.make([])
        key, lock = "imagery/usgs/16/1/2.jpg", cm.lock

        class Second:                       # (the second question, the moment the first one asks for the index)
            def __enter__(self):
                cm.lock = lock
                cm.cache.on_change(key, False)
                cm._drain()
                lock.acquire()

            def __exit__(self, *exc):
                lock.release()
        cm.cache.on_change(key, True)
        cm.lock = Second()
        cm._drain()
        self.assertEqual(cm.idx.count(covermap.IMG), (0, 0))


class HeldIndex:
    """The view's index (cm.idx) that takes a call only under the view's lock: the Rust object refuses a second caller
    ("Already mutably borrowed"), and the map asks again without waiting for an answer."""

    def __init__(self, cm):
        self.idx, self.lock, self.calls = cm.idx, cm.lock, []

    def __getattr__(self, name):
        def call(*a, **kw):
            assert self.lock.locked(), f"CoverIndex.{name} without the lock"
            self.calls.append(name)
            return getattr(self.idx, name)(*a, **kw)
        return call


def picture(colour=None):
    """A photo tile's bytes (JPEG): one colour (a service's blank tile), else a pattern."""
    a = np.zeros((256, 256, 3), np.uint8)
    a[:] = colour or 90
    if colour is None:
        a[::2, ::3] = 160
    buf = io.BytesIO()
    Image.fromarray(a).save(buf, "JPEG", quality=85)
    return buf.getvalue()


PHOTO, WHITE = picture(), picture((255, 255, 255))


class PhotoNet(netfetch.Fetcher):
    """The photo hosts of a chain: has(source, z, x, y) -> a tile's bytes, or None (404: nothing there). An export is
    asked as its parent tile."""

    def __init__(self, has):
        super().__init__()
        self.has, self.asked = has, []

    @staticmethod
    def pattern(url):
        seen = set()

        def field(m):
            first = m[1] not in seen
            seen.add(m[1])
            return f"(?P<{m[1]}>[^/&]+)" if first else "[^/&]+"
        return re.sub(r"\\{(\w+)\\}", field, re.escape(url))

    def get(self, url, *a, **kw):
        src, m = next((s, m) for s in imagery.SOURCES.values() if not s.store
                      for m in [re.fullmatch(self.pattern(s.url), url)] if m)
        g = m.groupdict()
        if src.pack:
            z, px, py = int(g["z"]), int(g["px"]), int(g["py"])
            tiles = {i: self.has(src.name, *tilepack.tile_at(z, px, py, src.pack, i)) for i in range(4 ** src.pack)}
            tiles = {i: b for i, b in tiles.items() if b is not None}
            body = tilepack.build(z, px, py, src.pack, tiles) if tiles else None
            at = (z, px, py)
        else:
            if src.export:
                x0, y0, x1, y1 = (float(v) for v in g["bbox"].split(","))
                z = src.max_zoom - src.export
                size = imagery.EARTH_CIRC / 2 ** z
                x, y = int(((x0 + x1) / 2) // size) + 2 ** (z - 1), 2 ** (z - 1) - 1 - int(((y0 + y1) / 2) // size)
            else:
                z, x, y = int(g["z"]), int(g["x"]), int(g["y"])
            at = z, x, y
            body = self.has(src.name, z, x, y)
        self.asked.append((src.name, *at))
        if body is None:
            raise netfetch.NotFound(url)
        return netfetch.Response(200, body)


def generated(names):
    """A chain as the server runs it with the generated ground (the default Ground setting)."""
    import genground
    return genground.chain(names)


S2 = ("bngs2", "usgs", "bngs2fine", "eox2016")          # (cdn.chain's places for the packs)
PHOTOS = imagery.DEFAULT_CHAIN[:-2] + S2                # ... the whole chain: the Ground setting "Aerial photos"


class ReadyToDriveTest(unittest.TestCase):
    """The summary's "ready to drive" asks for photos as deep as the sources in use can give at the place (GitHub
    #1215: a pre-cached Scotland stayed "far view"). What a pre-cache leaves on disk is made by its own plan
    (areas.plan_steps) and downloads (areas.Areas._fetch, imagery): photo hosts of this test, the real cache."""

    SCOTLAND = (56.19, -4.92, 56.26, -4.79)              # (round the report's place, ~60 km2)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        revisit.COMPACTED.set()
        self.lidar = 16                                 # Mapterhorn's deepest zoom under the place's z6 tile
        # (what files say is read for so long per question at most: on a busy machine an answer would be a part)
        for obj, name, v in ((demmod, "cached_coverage", lambda: self.coverage),
                             (covermap, "PROBE_READ_S", 1e9), (covermap, "CIP_READ_S", 1e9)):
            p = mock.patch.object(obj, name, v)
            p.start()
            self.addCleanup(p.stop)
        self.coverage = None
        old = {k: imagery.SOURCES[k] for k in ("bngs2", "bngs2fine")}
        self.addCleanup(imagery.SOURCES.update, old)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        imagery.set_s2_max_zoom(13, {14: 50.0})         # (cdn.json's: docs/HOSTING.md)

    def imagery(self, chain, has=None):
        """An Imagery of this chain in the test's cache; has: PhotoNet's (default: every global source everywhere)."""
        everywhere = lambda name, z, x, y: PHOTO if name in ("bngs2", "eox2016") else None          # noqa: E731
        im = imagery.Imagery(os.path.join(self.tmp.name, "imagery"), chain, fetcher=PhotoNet(has or everywhere))
        self.addCleanup(im.close)
        return im

    def photos(self, im, box):
        """The photos' part of a pre-cache of box, downloaded."""
        srv = mock.Mock(imagery=im, cache=None, live_busy=None, driving=None)
        ar = areas.Areas(self.tmp.name, srv)
        a = {"id": "a1", "paused": False}
        ar.areas.append(a)
        for st in areas.plan_steps(box, lambda x, y: 16, ar._img_zoom(box), ()):
            if st[0] == "img":
                ar._fetch(a, st)

    def others(self, box):
        """The keys of the rest of it: the map data cells, and the elevation (where the lidar ends inside the z6
        tile: "nothing there" at z16, every third column)."""
        lat = (box[0] + box[2]) / 2
        hm = min(demmod.zoom_for(lat, 1.25, demmod.FINE_ZOOM), self.lidar)
        self.coverage = dict(self.coverage or {})
        for x, y in areas.box_tiles(box)(6, 0):
            self.coverage[(x, y)] = self.lidar
        out = []
        for st in areas.plan_steps(box, lambda x, y: hm, 16, areas.area_layers()):
            if st[0] == "cell":
                out.append(layer_key(st[4], st[2], st[3]))
            elif st[0] == "dem":
                ext = "404" if st[1] == 16 and st[2] % 3 == 0 else "webp"
                out.append(f"dem/mapterhorn/0.0.13/{st[1]}/{st[2]}/{st[3]}.{ext}")
        return out

    def view(self, im, other):
        """A cache view of what is on disk now, and other keys."""
        keys = []
        for d, _, names in os.walk(os.path.join(self.tmp.name, "imagery")):
            keys += [os.path.relpath(os.path.join(d, n), self.tmp.name).replace(os.sep, "/") for n in names]
        cm = covermap.CoverMap(FakeCache(keys + list(other)), self.tmp.name, FakeMapData(self.tmp.name),
                               imagery=lambda: im)
        self.assertTrue(cm.build(wait=1.0))
        self.addCleanup(cm.close)
        cm.idx = HeldIndex(cm)
        return cm

    def at(self, cm, lat, lon, z=14):
        k = mapcells.cell_of(lat, lon, z)
        return levels(cm, z, k.x, k.y, k.x, k.y, "summary")[0][0]

    def inside(self, cm, box, z=14):
        """The levels of the zoom-z cells whose middle is in box."""
        s, w, n, e = box
        a, b = mapcells.cell_of(n, w, z), mapcells.cell_of(s, e, z)
        cells, r = levels(cm, z, a.x, a.y, b.x, b.y, "summary")
        out = [cells[(y - a.y) * r["w"] + x - a.x] for y in range(a.y, b.y + 1) for x in range(a.x, b.x + 1)
               if s < imagery.tile_lat(z, y + 0.5) < n and w < (x + 0.5) / 2 ** z * 360 - 180 < e]
        self.assertTrue(out)
        return out

    def drive(self, im, name, box):
        """A source's z17 photos over box, asked as the ground photo's render does (its coverage probes first)."""
        src = imagery.SOURCES[name]
        for x, y in areas.box_tiles(box)(17 - src.export, 0):
            key = (src, 17, x << src.export, y << src.export)
            if src.lazy:
                im.raw(*key)            # (warm's)
            else:
                im.tiles([key])

    def test_a_precached_place_without_aerial_photos(self):
        """The report: Scotland, pre-cached whole. The deepest photos any source in use has there are z13's packs."""
        for chain in (generated(S2), PHOTOS):
            im = self.imagery(chain)
            self.photos(im, self.SCOTLAND)
            self.assertLessEqual({k[0] for k in im.fetcher.asked}, {"bngs2", "usgs"})
            cm = self.view(im, self.others(self.SCOTLAND))
            for z in (12, 13):
                self.assertEqual(self.at(cm, 56.2258, -4.856, z), 3, (len(chain), z))
            for z in (14, 15, 16):
                self.assertEqual(set(self.inside(cm, self.SCOTLAND, z)), {3}, (len(chain), z))

    def test_without_the_packs(self):
        """The switch off, or at zoom 12 (the JPEG packs), or the photos off: EOX's z14, the packs' z12, none."""
        box = (56.2158, -4.8760, 56.2358, -4.8360)
        im = self.imagery(generated(("usgs", "eox2016")))
        self.photos(im, box)
        self.assertEqual({k[:2] for k in im.fetcher.asked}, {("eox2016", 14), ("eox2016", 12)})
        self.assertEqual(set(self.inside(self.view(im, self.others(box)), box)), {3})
        self.tmp.cleanup()
        imagery.set_s2_max_zoom(12)
        im = self.imagery(generated(S2))
        self.photos(im, box)
        cm = self.view(im, self.others(box))
        self.assertEqual(set(self.inside(cm, box)), {3})
        self.tmp.cleanup()
        cm = self.view(im, self.others(box))
        self.assertEqual(set(self.inside(cm, box)), {1}, "no photos on disk")
        cm.imagery = lambda: None               # (--imagery off: none asked)
        self.assertEqual(set(self.inside(cm, box)), {3})

    def test_map_data_of_compact_cells(self):
        """With the compact cells on (cdn.json's "cip") a cell's layers come in one file: a pre-cache makes no file of
        its own for a layer that file holds (MapData.has), and the place is ready all the same. A layer it lacks, or a
        build not in use, stays missing."""
        key = mapcells.cell_of(56.2258, -4.856)
        near = mapcells.CellKey(14, key.x + 1, key.y)
        held = {f"m:{mapdatamod.MapData.layer_name(n)}": {"a": np.zeros(3)}
                for n in covermap.DRIVE_LAYERS if n != "landcover"}
        few = {k: v for k, v in held.items() if k != "m:water"}
        release, build = test_cip.Archive._build(mock.Mock(tmp=self.tmp.name), {key: held, near: few})
        md = mapdatamod.MapData(self.tmp.name, fetcher=netfetch.Fetcher(offline=True), release=release)
        md.cip = cip.Reader(os.path.join(self.tmp.name, "mapdata", "raw"), md.fetcher, release,
                            base=os.path.join(self.tmp.name, "out"))
        z, x, y = key.z, key.x, key.y
        keys = [f"dem/mapterhorn/0.0.13/16/{4 * x + i}/{4 * y + j}.webp" for i in range(8) for j in range(4)]
        keys += [f"imagery/bngs2/13/{(x + i) >> 1}/{y >> 1}.jpg" for i in range(2)]
        keys += ["mapdata/raw/cip/2020-01-01.0/feed/cells/tiles/14/%d/%d.cip" % (x + 1, y)]
        cm = covermap.CoverMap(FakeCache(keys), self.tmp.name, md, imagery=lambda: im)
        im = self.imagery(generated(S2))
        self.assertTrue(cm.build(wait=1.0))
        self.addCleanup(cm.close)
        ask = (z, x, y, x + 1, y)
        self.assertEqual(levels(cm, *ask, "mapdata")[0], [0, 0])
        for k in (key, near):               # (areas.Areas._fetch's steps, with _present's question)
            for layer in covermap.DRIVE_LAYERS:
                if layer == "landcover":    # (the planet build has no rasters: its own file, from its source)
                    cm.cache.on_change(os.path.relpath(md.path(k, layer), self.tmp.name).replace(os.sep, "/"), True)
                elif not md.has(k, layer) and not (k == near and layer == "water"):
                    self.assertTrue(md.predownload(k, layer))
                    cm.cache.on_change(os.path.relpath(md.path(k, layer), self.tmp.name).replace(os.sep, "/"), True)
        self.assertFalse(os.path.exists(md.path(key, "buildings")), "no file of its own")
        self.assertEqual(levels(cm, *ask, "mapdata")[0], [2, 1])
        self.assertEqual(levels(cm, *ask, "summary")[0], [3, 2])
        self.assertEqual(levels(cm, *ask, "mapdata")[0], [2, 1])
        # the next start: found by the cache's walk, read once the build is open
        files = [os.path.relpath(os.path.join(d, n), self.tmp.name).replace(os.sep, "/")
                 for d, _, names in os.walk(os.path.join(self.tmp.name, "mapdata")) for n in names]
        files += [os.path.relpath(md.path(k, "landcover"), self.tmp.name).replace(os.sep, "/") for k in (key, near)]
        again = covermap.CoverMap(FakeCache(keys + files), self.tmp.name, md, imagery=lambda: im)
        self.assertTrue(again.build(wait=1.0))
        self.addCleanup(again.close)
        arch, md.cip._arch = md.cip._arch, {}
        self.assertEqual(levels(again, *ask, "summary")[0], [2, 2])
        md.cip._arch = arch
        self.assertEqual(levels(again, *ask, "summary")[0], [3, 2])
        gone = f"mapdata/raw/cip/{release}/{build}/cells/tiles/14/{x}/{y}.cip"
        self.assertIn(gone, files)
        again.cache.on_change(gone, False)
        self.assertEqual(levels(again, *ask, "mapdata")[0], [1, 1])
        # one a worker process downloaded (no word of it here): found on disk in a close view, as its other files
        import cache as cachemod
        c = cachemod.Cache(self.tmp.name, 0, start=False)
        self.addCleanup(c.close)
        shutil.move(os.path.join(self.tmp.name, gone), os.path.join(self.tmp.name, "aside"))
        c.scan()
        last = covermap.CoverMap(c, self.tmp.name, md, imagery=lambda: im)
        self.assertTrue(last.build(wait=1.0))
        self.addCleanup(last.close)
        shutil.move(os.path.join(self.tmp.name, "aside"), os.path.join(self.tmp.name, gone))
        buildings = covermap.LAYER0 + mapdatamod.ALL_LAYERS.index("buildings")
        self.assertEqual(last.idx.count(buildings)[0], 0)
        levels(last, *ask, "mapdata")
        self.assertEqual(last.idx.count(buildings)[0], 2, "both cells' buildings")

    def test_not_ready_stays_not_ready(self):
        box = (56.2158, -4.8760, 56.2358, -4.8360)
        im = self.imagery(generated(S2))
        self.photos(im, box)
        rest = self.others(box)
        self.assertEqual(set(self.inside(self.view(im, rest), box)), {3})
        for what, keep in (("roads", lambda k: "/roads." not in k), ("landcover", lambda k: "/landcover/" not in k),
                           ("z16 elevation", lambda k: "/0.0.13/16/" not in k)):
            self.assertEqual(set(self.inside(self.view(im, [k for k in rest if keep(k)]), box)), {2}, what)
        # the z13 packs not there, their coarser ones: the far rings' z13 is not either
        cm = self.view(im, rest)
        for k in [k for k in cm.cache._entries if k.startswith("imagery/bngs2/13/")]:
            cm.cache.on_change(k, False)
        self.assertEqual(set(self.inside(cm, box)), {1})
        self.assertEqual(self.at(cm, 55.0, -4.0), 0)

    def test_aerial_country(self):
        """France: IGN's photos, never fetched ahead (its host takes no pre-download). With them as the ground (the
        Ground setting "Aerial photos") a pre-cached place waits for them; the generated ground never reads them."""
        box = (45.53, 2.96, 45.55, 2.99)
        has = lambda name, z, x, y: PHOTO if name in ("bngs2", "france", "eox2016") else None       # noqa: E731
        im = self.imagery(PHOTOS, has)
        self.photos(im, box)
        rest = self.others(box)
        self.assertNotIn("france", {k[0] for k in im.fetcher.asked})
        cm = self.view(im, rest)
        self.assertEqual(set(self.inside(cm, box)), {2})
        cm.imagery = lambda ground=self.imagery(generated(S2)): ground
        self.assertEqual(set(self.inside(cm, box)), {3})
        # part of it driven: the cells with the photos, and those alone
        c = mapcells.cell_of(45.54, 2.965, 14)
        w, s, e, n = c.bounds()
        self.drive(im, "france", (s + 1e-5, w + 1e-5, n - 1e-5, e - 1e-5))
        cm = self.view(im, rest)
        self.assertEqual(levels(cm, 14, c.x, c.y, c.x + 1, c.y, "summary")[0], [3, 2])

    def test_united_states(self):
        """USGS and NAIP have no box: their coverage probes say where they hold photos (a pre-cache asks them too)."""
        box = (39.29, -76.62, 39.30, -76.61)
        for found in (True, False):             # (False: a place in their credits' box they have nothing for)
            us = ("naip", "naipusda", "usgs", "bngs2") if found else ("bngs2",)
            im = self.imagery(("naipusda", "naip") + S2, lambda name, z, x, y: PHOTO if name in us else WHITE)
            self.photos(im, box)
            rest = self.others(box)
            cm = self.view(im, rest)
            self.assertEqual({k[0] for k in im.fetcher.asked}, {"usgs", "bngs2"} | ({"naipusda"} if found else set()))
            self.assertEqual(set(self.inside(cm, box, 16)), {3}, found)
            if found:                           # (its photos gone, the packs' there: deeper ones exist)
                shutil.rmtree(os.path.join(self.tmp.name, "imagery", "naipusda"))
                self.assertEqual(set(self.inside(self.view(im, rest), box, 16)), {2})
            self.tmp.cleanup()

    def test_high_latitude(self):
        """65 N: z15 elevation, the packs' z13. z14 packs end at 50 degrees: z14 asked south of it, z13 north."""
        box = (65.00, 25.40, 65.01, 25.43)
        im = self.imagery(generated(S2))
        self.photos(im, box)
        rest = self.others(box)
        self.assertFalse([k for k in rest if "/0.0.13/16/" in k])
        self.assertEqual(set(self.inside(self.view(im, rest), box)), {3})
        self.tmp.cleanup()
        imagery.set_s2_max_zoom(14, {14: 50.0})
        im = self.imagery(generated(S2))
        z = 14
        x, edge = mapcells.cell_of(50.0, 14.0, z)[1:]       # (the row that holds 50 N)
        keys = []
        for y in range(edge - 3, edge + 4):
            keys += [layer_key(n, x, y) for n in covermap.DRIVE_LAYERS] + [f"dem/mapterhorn/0.0.13/14/{x}/{y}.webp"]
        keys += [f"imagery/bngs2/13/{x >> 1}/{y}.jpg" for y in range((edge - 4) >> 1, ((edge + 4) >> 1) + 1)]
        cm = self.view(im, keys)
        cells, _ = levels(cm, z, x, edge - 3, x, edge + 3, "summary")
        self.assertEqual(cells, [3 if imagery.tile_lat(z, y + 0.5) > 50.0 else 2 for y in range(edge - 3, edge + 4)])
        self.assertEqual(set(cells), {2, 3})
        for y in range(edge - 3, edge + 4):
            cm.cache.on_change(f"imagery/bngs2/14/{x}/{y}.jpg", True)
        self.assertEqual(set(levels(cm, z, x, edge - 3, x, edge + 3, "summary")[0]), {3})

    def test_border_with_coverage_probes(self):
        """A tile service whose box reaches into a neighbour country (IGN's over the south of England; the border of
        this test: 0 degrees). Pre-cached both sides: its side waits for its photos; the other side too until the
        service was asked about it, then it is ready with the packs' photos: a missing or a blank probe alike."""
        box = (50.80, -0.05, 50.83, 0.05)
        for beyond in (None, WHITE):
            def has(name, z, x, y):
                return PHOTO if name == "bngs2" else beyond if name != "france" or x < 2 ** z / 2 else PHOTO
            im = self.imagery(PHOTOS, has)
            self.photos(im, box)
            rest = self.others(box)
            c = mapcells.cell_of(50.815, 0.0, 14)
            view = (14, c.x - 2, c.y, c.x + 1, c.y, "summary")
            self.assertEqual(levels(self.view(im, rest), *view)[0], [2, 2, 2, 2])
            for lon in (-0.03, 0.03):           # (one render each side: its z12 probes, and a photo)
                im.tiles([(imagery.SOURCES["france"], 17, *mapcells.cell_of(50.815, lon, 17)[1:])])
            cm = self.view(im, rest)
            self.assertEqual(levels(cm, *view)[0], [3, 3, 2, 2])
            self.assertEqual(levels(cm, *view)[0], [3, 3, 2, 2], "asked again")
            self.assertEqual(self.at(cm, 50.815, -0.02, 13), 3, "wider than a cell, narrower than a probe")
            self.drive(im, "france", (50.80, 0.0001, 50.83, 0.05))
            self.assertEqual(levels(self.view(im, rest), *view)[0], [3, 3, 3, 3])
            self.tmp.cleanup()

    def test_index_calls_hold_the_lock(self):
        """Every call of a question into the index, a local source's misses among them, with new keys, a new coverage
        list and new world rows to take in."""
        box = (50.80, -0.05, 50.83, 0.05)
        im = self.imagery(PHOTOS, lambda name, z, x, y: PHOTO if name == "bngs2" else None)
        self.photos(im, box)
        rest = self.others(box)
        for lon in (-0.03, 0.03):
            im.tiles([(imagery.SOURCES["france"], 17, *mapcells.cell_of(50.815, lon, 17)[1:])])
        cm = self.view(im, rest)
        self.assertTrue([k for k in cm.cache._entries if k.startswith("imagery/france/") and "_misses" in k])
        cm.cache.on_change("imagery/france/17/1/1.jpg", True)
        cm.cache.on_change("imagery/france/17/1/1.jpg", False)
        wd = os.path.join(self.tmp.name, revisit.SUBDIR, revisit.WHERE_DIR)
        os.makedirs(wd)
        with open(os.path.join(wd, "1_1.tsv"), "w") as f:
            f.write("c\ts\troads\tk\t50.8\t0\t50.8\t0\t50.81\t0.01\n")
        cm.sidecar_at = -1e18
        c = mapcells.cell_of(50.815, 0.0, 14)
        with mock.patch.object(cm.idx, "grid", side_effect=cm.idx.grid, create=True) as grid:
            self.assertEqual(levels(cm, 14, c.x - 2, c.y, c.x + 1, c.y, "summary")[0], [3, 3, 3, 3])
        self.assertIn(cm.absent["france"], [call.kwargs["img"] for call in grid.call_args_list])
        for mode in covermap.MODES:
            levels(cm, 14, c.x - 2, c.y, c.x + 1, c.y, mode)
        self.assertLessEqual({"add", "remove", "add_rects", "set_dem_caps", "grid"}, set(cm.idx.calls))

    def test_coverage_probes_are_read_in_parts(self):
        """A view with many coverage probes on disk: only so long is spent on them per question. A cell with one not
        read yet waits (also where only probes that found photos count: past the US credits' box), and the next
        questions go on until the view is as it would have been at once."""
        for box in ((39.0, -77.4, 39.5, -76.6), (56.0, -5.2, 56.5, -4.4)):
            im = self.imagery(("usgs",) + S2, lambda name, z, x, y: PHOTO if name == "bngs2" or z == 10 else WHITE)
            self.photos(im, box)
            probes = sorted(glob.glob(os.path.join(self.tmp.name, "imagery", "usgs", "12", "*", "*.jpg")))
            for p in probes[::2]:
                with open(p, "wb") as f:
                    f.write(PHOTO)
            cm = self.view(im, self.others(box))
            decoded = []
            uniform = imagery.is_uniform
            with mock.patch.object(imagery, "is_uniform", lambda a: decoded.append(1) or uniform(a)):
                whole = self.inside(cm, box, 13)
                self.assertEqual(set(whole), {2, 3})
                probes, cm = len(decoded), self.view(im, cm.cache._entries)
                self.assertGreater(probes, 3)
                gens, states = [cm.gen], []
                with mock.patch.object(covermap, "PROBE_READ_S", 0.0):       # (one a question)
                    for i in range(probes + 1):
                        states.append(self.inside(cm, box, 13))
                        gens.append(cm.gen)
                        self.assertEqual(len(decoded), min(2 * probes, probes + i + 1))
            self.assertNotEqual(states[0], whole)
            for got in states:
                self.assertFalse([1 for a, b in zip(got, whole) if a > b], "never ready before it is known")
            self.assertEqual(states[-1], whole)
            self.assertEqual([b > a for a, b in zip(gens, gens[1:])], [True] * probes + [False], "gen: more to see")
            self.tmp.cleanup()

    def test_border_of_two_exports(self):
        """Sources without probes: a parent image with nothing in it is remembered per tile. South Tyrol's box over
        Trentino, Italy's under it: nothing from the first does not make the place ready while the second's photos
        are not there; nothing from either does (the packs' then)."""
        w, s, e, n = mapcells.cell_of(46.26, 11.12, 14).bounds()
        box = (s + 1e-5, w + 1e-5, n - 1e-5, e - 1e-5)      # (a map cell)
        chain = ("it_bolzano", "it_pcn") + S2
        for pcn in (PHOTO, WHITE):
            im = self.imagery(chain, lambda name, z, x, y: {"bngs2": PHOTO, "it_pcn": pcn}.get(name, WHITE))
            self.photos(im, box)
            rest = self.others(box)
            self.assertEqual(set(self.inside(self.view(im, rest), box)), {2})
            self.drive(im, "it_bolzano", box)
            self.assertEqual(set(self.inside(self.view(im, rest), box)), {2})
            self.drive(im, "it_pcn", box)
            self.assertEqual(set(self.inside(self.view(im, rest), box)), {3})
            self.tmp.cleanup()

    def test_a_coverage_file(self):
        """The aerial packs: asked for where their coverage file on hand lists them, not where it does not, nor while
        it was never read."""
        box = (56.2158, -4.8760, 56.2358, -4.8360)
        im = self.imagery(("bngaer",) + S2, lambda name, z, x, y: PHOTO if name == "bngs2" else None)
        im.aerial = lambda: cov
        cov = mock.Mock(known=lambda z, px, py: listed)
        cov.state.return_value = None
        self.photos(im, box)
        cm = self.view(im, self.others(box))
        for listed, want in ((None, 3), (False, 3), (True, 2)):
            for z in (14, 15):
                self.assertEqual(set(self.inside(cm, box, z)), {want}, (listed, z))

    def test_a_changed_setting_is_followed(self):
        """The same view after the server's imagery changed: the packs' deeper zoom, another Ground setting."""
        box = (45.53, 2.96, 45.55, 2.99)
        now = self.imagery(generated(S2))
        self.photos(now, box)
        cm = self.view(now, self.others(box))
        cm.imagery = lambda: now
        self.assertEqual(set(self.inside(cm, box)), {3})
        imagery.set_s2_max_zoom(14, {14: 50.0})
        self.assertEqual(set(self.inside(cm, box)), {3}, "the imagery in use keeps its zoom until the next start")
        now = self.imagery(generated(S2))
        self.assertEqual(set(self.inside(cm, box)), {2}, "z14 packs now")
        now = self.imagery(generated(("eox2016",)))
        self.assertEqual(set(self.inside(cm, box)), {2}, "EOX's z14")
        imagery.set_s2_max_zoom(13)
        now = self.imagery(generated(S2))
        self.assertEqual(set(self.inside(cm, box)), {3})
        now = self.imagery(PHOTOS)
        self.assertEqual(set(self.inside(cm, box)), {2}, "the aerial photos (France's not asked yet)")


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_cip  # noqa: E402
import test_server  # noqa: E402


class CacheMapMessageTest(test_server.ServerHarness):
    """cache_map through a session: answered with cache_map_result (its id, the clipped box, base64 levels), an error
    for a bad ask, and one without a cache view."""

    def test_cache_map_session(self):
        self.hello()
        self.c.send({"type": "cache_map", "id": 3, "z": 14, "x0": 4680, "y0": 6260, "x1": 4681, "y1": 6260})
        m, _ = self.c.until(lambda m: m["type"] == "cache_map_result", timeout=10)
        self.assertEqual((m["id"], m.get("error")), (3, "no cache view (no download cache)"))
        self.server.covermap = covermap.CoverMap(FakeCache(["imagery/usgs/16/18720/25040.jpg"]), self.tmp.name)
        self.server.covermap.build(wait=1.0)
        self.c.send({"type": "cache_map", "id": 4, "z": 14, "x0": 4680, "y0": 6260, "x1": 4681, "y1": 6260,
                     "mode": "imagery"})
        m, _ = self.c.until(lambda m: m["type"] == "cache_map_result" and m["id"] == 4, timeout=10)
        self.assertEqual((m["z"], m["x0"], m["y0"], m["w"], m["h"], m["ready"]), (14, 4680, 6260, 2, 1, True))
        self.assertEqual(list(base64.b64decode(m["cells"])), [16 | 0x80, 0])
        self.c.send({"type": "cache_map", "id": 5, "z": 3, "x0": 0, "y0": 0, "x1": 1, "y1": 1})
        m, _ = self.c.until(lambda m: m["type"] == "cache_map_result" and m["id"] == 5, timeout=10)
        self.assertIn("zoom", m["error"])


if __name__ == "__main__":
    unittest.main()
