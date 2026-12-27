"""The building tiles' use of the open3dEarth instruction files (server/o3i.py) at its hooks in buildings.py,
blockworker.py and revisit.py, against a stand-in of o3i's functions (RealModuleTest: against o3i.py): nothing changes
with BNE_O3I_DIR unset or the files far away, the tile keys hold the cells near a tile and never the folder, every
building has one drawer near and far (across a tile seam too), none is left out for a tile's four shapes, and a tile
short of an object is not kept."""
import contextlib
import math
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import blockworker  # noqa: E402
import buildings as bld  # noqa: E402
import geodesy  # noqa: E402
import geotiles  # noqa: E402
import landmarks  # noqa: E402
import mapgeom  # noqa: E402
import o3i  # noqa: E402
import o3i_fake  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
import test_roads  # noqa: E402

LAT, LON = test_roads.LAT, test_roads.LON
FRAME = geodesy.EnuFrame(LAT, LON)
CELL = 128.0                                    # m: the stand-in's cells, a grid round (LAT, LON)
ENV = ("BNE_O3I_DIR", "BNE_O3I_PIN", "BNE_O3I_PLACE", "BNE_O3I_VERTS")
RED = (200, 10, 10, 255)


class Rec:
    """One building of the stand-in: its roof's top (m, the map's up), and the vertices its mesh has."""

    def __init__(self, top=22.0, verts=40):
        self.top, self.verts, self.ground = top, verts, None


class Files(types.ModuleType):
    """o3i.py's functions over records {OSM way: Rec} and cells {(x, y): root}."""

    def __init__(self, records=None, cells=None):
        super().__init__("o3i")
        self.records, self.cells = records or {}, {(0, 0): "aa"} if cells is None else cells
        self.missing, self.drawn, self.roads, self.no_mesh = False, [], [], False
        self.finished = []
        self.unread = 0             # (so many key_part calls find the folder not readable)

    def key_part(self, frame, box):
        if self.unread:
            self.unread -= 1
            revisit.fault()
            return None
        x0, y0, x1, y1 = (float(v) for v in tuple(box)[:4])
        la, lo, _ = frame.enu_to_geodetic(np.array([x0, x1]), np.array([y0, y1]), np.zeros(2))
        e, n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(2))
        i0, i1, j0, j1 = (int(math.floor(v / CELL)) for v in (e[0], e[1], n[0], n[1]))
        near = tuple((x, y, r) for (x, y), r in sorted(self.cells.items())
                     if i0 - 1 <= x <= i1 + 1 and j0 - 1 <= y <= j1 + 1)
        return ("o3i", near) if near else None

    def match_layer(self, f, frame, rows, *, x0, y0, elev, carriageways=None):
        self.roads.append((x0, y0, carriageways))
        if self.missing:            # (an object that could not be read)
            revisit.fault()
            return {}
        out = {}
        for i in rows:
            m = re.match(r"w(\d+)@", str(f.attrs["src_record"][i]))
            if m and int(m.group(1)) in self.records:
                rec = out[i] = self.records[int(m.group(1))]
                ll = np.asarray(f.parts(i)[0][0])
                rec.ground = float(np.max(elev(ll[:, 1], ll[:, 0])))
        return out

    def attrs(self, at, rec):
        return dict(at, height=rec.top - rec.ground, num_floors=3, roof_shape="flat", _o3i=rec)

    def finish(self, spec, rec):
        self.finished.append(spec)
        spec.o3i, spec.height = rec, rec.top - rec.ground
        spec.tank = spec.sign = spec.stoop = spec.porch = spec.steeple = spec.door = None

    def draw(self, mesh, spec):
        if self.no_mesh:
            return False
        self.drawn.append(spec)
        mat = (bld.MATERIALS.index("bne_bld_brick"), RED)
        c, z = spec.ring.mean(0), spec.o3i.top
        zero = (0.0, 0.0)
        for k in range(spec.o3i.verts // 4):
            d = 0.5 + (k % 50) * 0.01
            mesh.quad((c[0], c[1], z - d), (c[0] + 1, c[1], z - d), (c[0] + 1, c[1], z), (c[0], c[1], z), zero, zero,
                      zero, zero, mat)

    def shape_verts(self, counts, slots):
        limit = 60000
        while True:
            used, n = 0, 0
            for c in counts:
                if not n or used + c > limit:
                    n, used = n + 1, 0
                used += c
            if n <= slots:
                return limit
            limit += 10000

    def stats(self):
        return {"file": len(self.drawn)}


def ll(e, n, frame):
    la, lo, _ = frame.enu_to_geodetic(np.asarray(e, np.float64), np.asarray(n, np.float64), np.zeros(len(e)))
    return np.stack([np.asarray(lo), np.asarray(la)], 1)


def rect(x, y, w, d):
    return np.array([(x, y), (x + w, y), (x + w, y + d), (x, y + d), (x, y)], np.float64)


def layer(rows, name="buildings", frame=FRAME, **more):
    """A map layer of [(OSM way, closed ring in frame)], ids b<way>."""
    f = mapgeom.build(name, np.array([f"b{w}" for w, _r in rows]),
                      [(mapgeom.POLYGON, [[ll(r[:, 0], r[:, 1], frame)]]) for _w, r in rows])
    n = len(rows)
    a = {"class": ["house"] * n, "height": [9.0] * n, "num_floors": [np.nan] * n, "src_dataset": ["OpenStreetMap"] * n,
         "src_record": [f"w{w}@4" for w, _r in rows], **more}
    for k, v in a.items():
        f.attrs[k] = np.array(v, object if isinstance(v[0], str) or v[0] is None else np.float64)
    return f


def flat(la, lo):
    return np.full(np.shape(la), 10.0)


def slope(la, lo):
    """5 % up to the east: a long footprint of ours stands in pieces on it."""
    return 10.0 + 0.05 * (np.asarray(lo) - LON) * 86000.0


class MD:
    """One map cell with these layers."""
    cache_dir = None

    def __init__(self, **layers):
        self.cells = types.SimpleNamespace(layers=layers)

    def cell(self, key, layers=(), kind=None):
        return self.cells

    def has(self, key, layer_):
        return True

    def versions(self, buildings=False):
        return {"map": 1}


def meshes_equal(a, b):
    return len(a) == len(b) and all(
        (p is None and q is None) or (isinstance(p, tuple) and meshes_equal(p, q))
        or (np.array_equal(p, q) if isinstance(p, np.ndarray) else p == q)
        for m, n in zip(a, b) for p, q in zip(m, n))


class Base(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(roads, "cells_of_tile", return_value=[0]),
                  mock.patch.object(bld, "district_town", return_value=False),
                  mock.patch("mapcells.load_cells", side_effect=lambda md, keys, layers: [md.cells]),
                  mock.patch.dict(os.environ)):
            p.start()
            self.addCleanup(p.stop)
        for k in ENV:
            os.environ.pop(k, None)

    @contextlib.contextmanager
    def files(self, stub, folder="/site/a"):
        with mock.patch.dict(os.environ, {"BNE_O3I_DIR": folder}), mock.patch.dict(sys.modules, {"o3i": stub}):
            yield stub

    def tile(self, dx=0, dy=0, z=geotiles.Z):
        gx, gy = geotiles.tile_of(LAT, LON, z)
        return geotiles.geobox(gx + dx, gy + dy, z)

    def at_centre(self, *rows, **more):
        """A buildings layer of [(way, ring round the middle of tile (0, 0))]."""
        t = self.tile()
        e, n, _ = FRAME.geodetic_to_enu(t.frame.lat0, t.frame.lon0, 0.0)
        return layer([(w, r + [float(e), float(n)]) for w, r in rows], **more)

    def near(self, md, elev=flat, t=None, lines=None, props=None):
        """(items, road_tile's (meshes, boxes, collision mesh)) of a road geotile."""
        t = t or self.tile()
        items, _custom = bld.road_tile_items(t.frame, t, None, md, elev)
        got, _entries = bld.road_tile(t.frame, t, None, md, elev, lines, props, items, custom=[])
        return items, got

    def far(self, md, elev=flat, t=None):
        t = t or self.tile()
        items = bld.far_items(t.frame, t, None, md, elev)[0]
        return items, bld.build_parts(items, lite=True), bld.pack_meshes(items, "sky")


class OffTest(Base):
    """Off, or far from the files: today's output, today's keys, nothing read."""

    def outputs(self):
        parts = layer([(1, rect(-40, -30, 10, 10))], "building_parts", building_id=["b1"])
        md = MD(buildings=self.at_centre((1, rect(-40, -30, 20, 12)), (2, rect(0, -30, 7, 14)),
                                         (3, rect(7, -30, 7, 14)), (4, rect(-90, 40, 180, 20))),
                building_parts=parts, roads=test_roads.features([[(-300, 0), (300, 0)]], ["service"]))
        t = self.tile()
        props, line = [], np.array([(-200.0, -45.0), (200.0, -45.0)])
        items, near = self.near(md, slope, lines=[(line, 4.0, "residential", True)], props=props)
        far_items, far, pack = self.far(md, slope)
        with mock.patch.object(blockworker, "_s", types.SimpleNamespace(md=md, cache_dir=None, airports=None)):
            keys = [blockworker._nyc_key(t.frame, t.box), blockworker._nyc_key(t.frame, t.box, "/nowhere")]
        self.assertGreater(len(items), 4, "the long building in its pieces")
        self.assertTrue(props)
        return near[0] + [near[2]], far, pack, props, near[1], keys

    def same(self, a, b):
        for i in range(3):
            self.assertTrue(meshes_equal(a[i], b[i]), f"meshes {i}")
        self.assertEqual(a[3:], b[3:])

    def test_unset_loads_nothing(self):
        """BNE_O3I_DIR unset (or empty): o3i.py is not even imported, whatever the other two settings say."""
        opened = []
        want = self.outputs()
        with mock.patch.dict(sys.modules, {"o3i": None}), \
                mock.patch.dict(os.environ, {"BNE_O3I_DIR": "", "BNE_O3I_PIN": "x:1", "BNE_O3I_VERTS": "0"}), \
                mock.patch("builtins.open", side_effect=lambda p, *a, **k: opened.append(p)):
            got = self.outputs()
        self.same(want, got)
        self.assertEqual(opened, [])
        self.assertEqual(got[5], [None, None])

    def test_far_from_the_files(self):
        """On, the tile 5 km from the files: the same meshes, props and keys, and no building is looked up there."""
        want = self.outputs()
        with self.files(Files({1: Rec(), 4: Rec()}, {(40, 0): "aa"})) as stub:
            got = self.outputs()
        self.same(want, got)
        self.assertEqual((stub.roads, stub.drawn), ([], []))

    def test_slots_change_nothing_without_a_file_building(self):
        """build_parts' slots: byte for byte the meshes without it, past the four shapes too."""
        items = [(bld.plan(rect(i * 20.0, 0, 15, 12)[:-1], {"class": "house", "height": 9.0}), 0.0, 0.0)
                 for i in range(12)]
        with mock.patch.dict(sys.modules, {"o3i": None}):
            a = bld.build_parts(items, with_lod=True, max_verts=300)
            b = bld.build_parts(items, with_lod=True, max_verts=300, slots=2)
        self.assertGreater(len(a), 2)
        self.assertTrue(meshes_equal(a, b))


class KeyTest(Base):
    def keys(self):
        """{(dx, dy): the keys of a road geotile, a far one} round the files, and the pack's over them."""
        seen = {}
        md = types.SimpleNamespace(cache_dir=None, versions=lambda buildings=False: {"map": 1})
        with mock.patch.object(blockworker, "_s", types.SimpleNamespace(md=md, cache_dir=None, airports=None)), \
                mock.patch.object(blockworker, "_far_geo_build", return_value=None), \
                mock.patch.object(revisit, "_code", ["code"]), \
                mock.patch.object(revisit, "load", side_effect=lambda _c, kind, k: got.append(k) or None):
            for dx in range(-4, 5):
                for dy in range(-4, 5):
                    t, got = self.tile(dx, dy), []
                    blockworker.far_geo("bldfar", t.gx, t.gy, 15, "/tmp", "/x")
                    seen[dx, dy] = (blockworker._geo_content_key(t.key, 15, True, False, True, True, 0.0, None, "US",
                                                                 rules=()), got[0])
            t, got = self.tile(z=geotiles.SKY_Z), []
            for kind in ("bldpack", "bldsky"):
                blockworker.far_geo(kind, t.gx, t.gy, 15, "/tmp", "/x")
            seen["pack"], seen["sky"] = got
        return seen

    def switches(self):
        revisit._switches.clear()
        self.addCleanup(revisit._switches.clear)
        return revisit.switches_key()

    def test_only_tiles_near_a_changed_cell(self):
        off = self.keys()
        cells = {(x, y): f"r{x}.{y}" for x in range(-8, 9) for y in range(-8, 9)}
        with self.files(Files(cells=cells)) as stub:
            a = self.keys()
            stub.cells = {**cells, (2, 1): "other"}
            b = self.keys()
        with self.files(Files(cells=cells), folder="/moved/elsewhere"), \
                mock.patch.dict(os.environ, {"BNE_O3I_PIN": "area:1234"}):
            moved = self.keys()
        self.assertEqual(moved, a, "neither the folder nor the site's pin is in a key")
        self.assertEqual(a["sky"], off["sky"], "the skyline draws none of the files' buildings")
        self.assertNotEqual(a["pack"], b["pack"])
        x, y = 2.5 * CELL, 1.5 * CELL           # the changed cell's middle: tiles whose cells reach its neighbours
        for (dx, dy) in [k for k in a if isinstance(k, tuple)]:
            t = self.tile(dx, dy)
            e, n, _ = FRAME.geodetic_to_enu(t.frame.lat0, t.frame.lon0, 0.0)
            gap = max(abs(float(e) - x), abs(float(n) - y)) - (t.box[2] - t.box[0]) / 2 - CELL / 2
            if gap <= 0 or gap > CELL + 1.0:
                self.assertEqual([p != q for p, q in zip(a[dx, dy], b[dx, dy])], [gap <= 0] * 2, (dx, dy, gap))

    def test_far_tiles_keep_todays_keys(self):
        off = self.keys()
        with self.files(Files(cells={(0, 0): "aa"})):
            on = self.keys()
        self.assertNotEqual(on[0, 0], off[0, 0])
        self.assertEqual([on[k] for k in ((4, 4), (-4, 0), (0, 4))], [off[k] for k in ((4, 4), (-4, 0), (0, 4))])

    def test_settings_are_no_build_switches(self):
        want = self.switches()
        with mock.patch.dict(os.environ, {"BNE_O3I_DIR": "/a/folder", "BNE_O3I_PIN": "x:1", "BNE_O3I_PLACE": "1 2",
                                          "BNE_O3I_VERTS": "7"}):
            self.assertEqual(self.switches(), want)
        for k in ENV:
            self.assertIn(k, revisit.NOT_SWITCHES)


def top(meshes):
    return max(float(np.asarray(m[0])[:, 2].max()) for m in meshes)


class DrawerTest(Base):
    """A building of the files: one drawer at every distance, whole."""

    def test_near_and_far(self):
        """Near the files' mesh alone, no door prop, no map part; far, in the packs and for the car ours in the files'
        height; the house beside it is ours everywhere."""
        b = self.at_centre((1, rect(0, 0, 7, 14)), (2, rect(40, 0, 7, 14)))
        t = self.tile()
        e, n, _ = FRAME.geodetic_to_enu(t.frame.lat0, t.frame.lon0, 0.0)
        parts = layer([(9, rect(float(e), float(n), 7, 7))], "building_parts", building_id=["b1"], height=[30.0])
        line = [(np.array([(-100.0, -8.0), (100.0, -8.0)]), 4.0, "residential", True)]
        md, doors, ours = MD(buildings=b, building_parts=parts), [], []
        self.near(MD(buildings=b), lines=line, props=ours)
        rec = Rec(top=22.0)
        with self.files(Files({1: rec})) as stub:
            items, (meshes, _boxes, col) = self.near(md, lines=line, props=doors)
            far, lite, pack = self.far(md)
        self.assertEqual([s.o3i for s, _a, _b in items], [rec, None])
        self.assertEqual([s.o3i for s, _a, _b in far], [rec, None])
        self.assertEqual(stub.drawn, [items[0][0]], "drawn once, near only")
        self.assertEqual(stub.finished, [items[0][0], far[0][0]])
        P, C = meshes[0][0], meshes[0][5]
        self.assertEqual(int((np.asarray(C) == RED).all(1).sum()), rec.verts)
        west = np.asarray(P)[:, 0] < (t.box[2] - t.box[0]) / 2 + 20
        self.assertEqual(int(west.sum()), rec.verts, "nothing of ours there")
        self.assertAlmostEqual(top(meshes), 22.0, places=2)
        for m in ([meshes[0][6]], lite, pack, [col]):       # (the shape's coarse detail, far, pack, collision)
            self.assertAlmostEqual(top(m), 22.0, delta=0.02)
        at = [[round(d[1]) for d in got if d[0] == bld.G_DOOR] for got in (ours, doors)]
        self.assertEqual([len(at[0]), at[1]], [2, at[0][1:]], "the other house's alone")

    def test_collision_stays_lean(self):
        """The car hits our walls and lid of the footprint, not the files' mesh."""
        md = MD(buildings=self.at_centre((1, rect(0, 0, 7, 14)), (2, rect(40, 0, 7, 14))))
        base = len(self.near(md)[1][2][2])
        with self.files(Files({1: Rec(verts=20000), 2: Rec(verts=20000)})):
            got = self.near(md)[1]
        self.assertGreater(len(got[0][0][2]), 15000)
        self.assertLessEqual(abs(len(got[2][2]) - base), 0.1 * base)

    def test_seam(self):
        """A long building over a tile's edge: whole, in the tile its centre is in (ours stands in pieces there)."""
        f = layer([(1, rect(186, 100, 180, 20))])
        got = []
        for on in (False, True):
            with self.files(Files({1: Rec()} if on else {})):
                got.append([bld.tile_buildings(FRAME, x, 0, x + 256, 256, [f], slope) for x in (0, 256)])
        self.assertTrue(all(len(items) > 1 for items in got[0]), "ours: pieces in both tiles")
        a, b = got[1]
        self.assertEqual([len(a), len(b)], [0, 1])
        spec = b[0][0]
        self.assertIsNotNone(spec.o3i)
        self.assertAlmostEqual(abs(bld._area2(spec.ring)) / 2, 180 * 20, delta=1.0)

    def test_not_cut_by_roads_or_twins(self):
        """No cut at a road's edge, no passage, and a second outline of the same building gives way to it."""
        f = layer([(1, rect(100, 100, 20, 20)), (2, rect(100, 100, 20, 20))], height=[9.0, 30.0])
        road = (np.array([(80.0, 101.0, 140.0, 101.0)]), np.array([3.0]))
        way = [np.array([(80.0, 110.0), (140.0, 110.0)])]
        deck = [(np.array([(80.0, 108.0), (140.0, 108.0)]), np.array([13.0, 13.0]), 6.0)]

        def run():
            return bld.tile_buildings(FRAME, 0, 0, 256, 256, [f], flat, carriageways=road, passage_xy=way, decks=deck)
        ours = run()
        self.assertGreater(len(ours), 1)
        with self.files(Files({1: Rec()})):
            (spec, _a, _b), = run()
        self.assertEqual(spec.seed, bld._hash01("b1", "plan"))
        self.assertAlmostEqual(abs(bld._area2(spec.ring)) / 2, 400.0, delta=0.5)

    def test_landmark_first(self):
        way = next(i for kind, i in landmarks.WAYS if kind == "w")
        f = layer([(way, rect(100, 100, 20, 20))])
        with self.files(Files({way: Rec()})):
            (spec, _a, _b), = bld.tile_buildings(FRAME, 0, 0, 256, 256, [f], flat)
        self.assertEqual((spec.cls, spec.o3i), (landmarks.LANDMARK, None))

    def test_the_map_says_what_stands(self):
        """A footprint ours leaves out (a mapped area, on a railway's bed) is not drawn from the files either."""
        rail = [np.array([(90.0, 110.0), (130.0, 110.0)])]
        with self.files(Files({1: Rec()})):
            for kw, more in (({}, {"height": [0.01]}), ({"rails_xy": rail}, {})):
                f = layer([(1, rect(100, 100, 20, 20))], **more)
                self.assertEqual(bld.tile_buildings(FRAME, 0, 0, 256, 256, [f], flat, **kw), [])

    def test_closed_for_the_car(self):
        """A car park or an open roof the files draw with walls is closed for the car too, not driven into."""
        f = layer([(1, rect(60, 60, 60, 40)), (2, rect(160, 60, 20, 20))],
                  **{"class": ["parking", "roof"], "height": [12.0, 6.0]})
        ours = bld.tile_buildings(FRAME, 0, 0, 256, 256, [f], flat)
        self.assertEqual([bool(ours[0][0].deck), ours[1][0].cls], [True, "roof"])
        with self.files(Files({1: Rec(), 2: Rec()})):
            items = bld.tile_buildings(FRAME, 0, 0, 256, 256, [f], flat)
        self.assertEqual(len(bld.collider_boxes(items, 0, 0)), 2)
        self.assertEqual(len(bld.collision_mesh(items)[2]), 2 * (4 * 2 + 2))

    def test_no_mesh_now(self):
        """The files' mesh not had while the tile is drawn (o3i.draw: False): our building, never a gap."""
        md = MD(buildings=self.at_centre((1, rect(0, 0, 7, 14))))
        with self.files(Files({1: Rec()})) as stub:
            stub.no_mesh = True
            _items, (meshes, _boxes, _col) = self.near(md)
        self.assertGreater(len(meshes[0][0]), 20)
        self.assertGreaterEqual(top(meshes), 22.0)

    def test_roads_the_match_sees(self):
        """A road through a building decides who draws it, so a near and a far tile hand o3i.match_layer the same ways:
        the carriageways (with our own clearance off too), the bridges and the tunnels."""
        r = test_roads.features([[(-200, 5), (200, 5)], [(-200, 30), (200, 30)], [(-200, 60), (200, 60)]],
                                ["service", "residential", "residential"], flags=[(1, "is_bridge", 0.0, 1.0),
                                                                                  (2, "is_tunnel", 0.0, 1.0)])
        md = MD(buildings=self.at_centre((1, rect(0, 0, 7, 14))), roads=r)
        t = self.tile()
        with self.files(Files({1: Rec()})) as stub:
            for clear in (True, False):
                with mock.patch.object(bld, "ROAD_CLEAR_ON", clear):
                    self.near(md)
                    self.far(md)
        _x, _y, got = stub.roads[0]
        ys = {round(float(FRAME.geodetic_to_enu(*t.frame.enu_to_geodetic(s[0] + t.box[0], s[1] + t.box[1], 0.0))[1]))
              for s in got[0]}
        self.assertEqual(ys, {5, 30, 60})
        half = {round(float(FRAME.geodetic_to_enu(*t.frame.enu_to_geodetic(s[0] + t.box[0], s[1] + t.box[1], 0.0))[1])): h
                for s, h in zip(got[0], got[1].tolist())}
        self.assertEqual((half[30], half[60]), (0.0, 0.0), "a bridge or a tunnel beside a building is not in it")
        self.assertGreater(max(got[1]), 1.0, "a carriageway has its width")
        for _x, _y, other in stub.roads[1:]:
            np.testing.assert_array_equal(got[0], other[0])
            np.testing.assert_array_equal(got[1], other[1])


class ShapesTest(Base):
    def test_every_building_in_four_shapes(self):
        """Nine buildings of 60,000 vertices: the tile's four shapes hold them all, each with its coarse detail."""
        md = MD(buildings=self.at_centre(*[(k + 1, rect(-100 + 22 * k, 0, 8, 8)) for k in range(9)]))
        with self.files(Files({k + 1: Rec(verts=60000) for k in range(9)})):
            items, (meshes, _boxes, _col) = self.near(md)
        self.assertEqual(len(items), 9)
        self.assertLessEqual(len(meshes), roads.BLD_PARTS_MAX)
        self.assertEqual(sum(len(m[0]) for m in meshes[:roads.BLD_PARTS_MAX]), 9 * 60000)
        self.assertTrue(all(len(m) == 7 and m[6] is not None for m in meshes))
        self.assertEqual(sum(len(np.unique(np.asarray(m[0])[:, 0].round() // 10)) for m in meshes), 9)


class KeptTest(Base):
    @contextlib.contextmanager
    def far_tile(self):
        """build(), one far geotile with a building of the files through blockworker.far_geo; counts(), [built, from the
        cache] so far."""
        md, t = MD(buildings=self.at_centre((1, rect(0, 0, 7, 14)))), self.tile()
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(blockworker, "ground", side_effect=lambda _f, la, lo, _z: flat(la, lo)), \
                mock.patch.object(blockworker, "_far_cells_ready", return_value=True), \
                mock.patch.object(blockworker, "_airport_area", return_value=()), \
                mock.patch.object(blockworker, "_s", types.SimpleNamespace(
                    md=md, cache_dir=d, airports=None, widths=None, surface=None,
                    dem=types.SimpleNamespace(sample=lambda la, lo, z: flat(la, lo)))):
            out = os.path.join(d, "out")
            os.mkdir(out)
            before = dict(blockworker._far_geo_stats)
            yield (lambda: blockworker.far_geo("bldfar", t.gx, t.gy, 15, out, "/x"),
                   lambda: [blockworker._far_geo_stats[k] - before[k] for k in ("built", "hits")])

    def test_a_missing_object_is_not_kept(self):
        """An object that cannot be read: our building is shown and the tile is not kept; with the object back the next
        visit has the files' building, and that tile is kept."""
        stub = Files({1: Rec(top=40.0)})
        with self.files(stub), self.far_tile() as (build, counts):
            stub.missing = True
            self.assertEqual(build()[1], 1, "our building")
            build()
            self.assertEqual(counts(), [2, 0], "built again, not taken from the cache")
            stub.missing = False
            self.assertEqual(build()[1], 1)
            build()
            self.assertEqual(counts(), [3, 1], "whole now: kept")

    def test_readable_again_between_key_and_build(self):
        """The folder not readable as the tile's key is made, readable as its buildings are: that tile is not kept as
        the one without the files, which a run with them off would get."""
        stub = Files({1: Rec(top=40.0)})
        with self.far_tile() as (build, counts):
            with self.files(stub):
                stub.unread = 1
                build()
                self.assertEqual((counts(), len(stub.roads)), ([1, 0], 1), "drawn from the files")
            build()
            self.assertEqual(counts(), [2, 0])


class RealModuleTest(Base):
    def test_a_tile(self):
        """o3i.py itself over the stand-in library's site: every building of the files that has its centre in a tile is
        drawn from them near and stands as high far off and for the car, no door props, the keys as above; its cell's
        object gone, the tile is ours and at fault."""
        with tempfile.TemporaryDirectory() as d, mock.patch.object(revisit, "CACHE_DIR", d), \
                o3i_fake.installed(o3i_fake.write_site(os.path.join(d, "site"))), \
                mock.patch.object(blockworker, "_s", None):
            site = o3i.site()
            listed = {k: v[0] for k, v in o3i._listed(site, site.box).items() if len(v) == 1 and not v[0]["reason"]}
            rows = []
            for k, b in sorted(listed.items()):
                if k[0] == "w":
                    foot = np.asarray(b["foot"])[:, :2]
                    rows.append((int(k[1:]), np.concatenate([foot, foot[:1]])))
            md, drawn = MD(buildings=layer(rows, frame=site.level)), 0
            ground = lambda la, lo: np.full(np.shape(la), 12.0)     # noqa: E731
            gx, gy = geotiles.tile_of(site.level.lat0, site.level.lon0, geotiles.Z)
            for t in [geotiles.geobox(gx + i, gy + j, geotiles.Z) for i in (-1, 0, 1) for j in (-1, 0, 1)]:
                props, line = [], [(np.array([(-200.0, 0.0), (200.0, 0.0)]), 4.0, "residential", True)]
                items, near = self.near(md, ground, t, line, props)
                far, lite, _pack = self.far(md, ground, t)
                self.assertEqual([(s.o3i.item, s.o3i.top) for s, _a, _b in items],
                                 [(s.o3i.item, s.o3i.top) for s, _a, _b in far])
                if not items:
                    continue
                drawn += len(items)
                self.assertEqual(props, [])
                high = max(s.o3i.top for s, _a, _b in items)
                self.assertAlmostEqual(top(lite), high, delta=0.02)
                self.assertLessEqual(top([near[2]]), high + 0.02, "a flat lid at the walls' top")
                self.assertGreaterEqual(top(near[0]), high - 0.02)
                self.assertEqual(blockworker._nyc_key(t.frame, t.box), (None, o3i.key_part(t.frame, t.box)))
                last = t
            self.assertGreaterEqual(drawn, 2)
            t = geotiles.geobox(gx + 21, gy, geotiles.Z)
            self.assertIsNone(blockworker._nyc_key(t.frame, t.box), "5 km away: today's key")
            for x, y, root in o3i.key_part(last.frame, last.box)[-1]:
                os.remove(o3i_fake.object_path(site.folder, x, y, root))
            site._memo.clear()
            with revisit.scope() as b:
                items, near = self.near(md, ground, last)
            self.assertEqual([s.o3i for s, _a, _b in items], [None] * len(items))
            self.assertTrue(near[0] and not b.complete)


if __name__ == "__main__":
    unittest.main()
