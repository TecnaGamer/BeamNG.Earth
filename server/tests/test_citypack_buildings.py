"""City packs' buildings (BNE_CITY_PACKS, citypackbuildings.py, native/earthfast/src/citypack), on the first pack, scl
(Santiago de Chile): off, or outside the pack's area, every Spec and mesh is what it was; inside, the kernel draws them,
the same bits every run; the packs' identity is in the cache key; every shipped pack is complete. The kernel's own
checks against the Python engine it was ported from: cargo test citypack."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "server")]
import buildings as b
import credits
import fast
import geodesy
import mapgeom
import citypackbuildings as cp

PROVIDENCIA = (-33.4265, -70.6100)       # inside pack scl's area (Providencia)
BALTIMORE = (39.2904, -76.6122)
MATERIALS_JSON = "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/citypacks/{}/main.materials.json"


def packs(*ids):
    """The switch as BNE_CITY_PACKS=",".join(ids) sets it."""
    return patch.multiple(cp, PACKS=tuple(ids), ON=bool(ids))


def rect(x, y, w, d):
    return np.array([[x, y], [x + w, y], [x + w, y + d], [x, y + d]], float)


def layer(frame, records):
    """A buildings layer of (id, ring, attrs) records, as the map gives them."""
    coords, off = [], [0]
    columns = set().union(*(r[2] for r in records))
    for _, xy, _ in records:
        xy = np.vstack([xy, xy[:1]])
        lat, lon, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.)
        coords.extend(zip(lon, lat))
        off.append(len(coords))
    n = len(records)
    return mapgeom.Features("buildings", np.array([r[0] for r in records]), np.full(n, 3, np.uint8),
                            np.arange(n + 1), np.arange(n + 1), np.array(off), np.array(coords),
                            attrs={k: np.array([r[2].get(k, np.nan if k in {"height", "num_floors"} else "")
                                                for r in records]) for k in columns})


RECORDS = [("w1", rect(0, 0, 14, 10), {"class": "house"}),
           ("w2", rect(30, 0, 22, 18), {"class": "apartments", "num_floors": 8}),
           ("w3", rect(0, 40, 40, 25), {"class": "commercial", "height": 9.0}),
           ("w4", rect(60, 40, 9, 12), {"class": ""}),
           ("w5", rect(-60, -50, 18, 30), {"class": "residential", "num_floors": 3}),
           ("w6", rect(-40, 60, 30, 30), {"class": "office", "num_floors": 15})]


def tile(at, records=RECORDS):
    frame = geodesy.EnuFrame(*at)
    return b.tile_buildings(frame, -128, -128, 128, 128, [layer(frame, records)], lambda la, lo: np.zeros(np.shape(la)))


def digest(items):
    """sha256 of every Spec field and of build()'s and collision_mesh()'s arrays."""
    h = hashlib.sha256()
    for spec, _gmin, _gmax in items:
        for f in b.Spec.__slots__:
            v = getattr(spec, f)
            h.update(f.encode() + (np.asarray(v).tobytes() if isinstance(v, np.ndarray) else repr(v).encode()))
    for out in (b.build(items), b.build(items, lite=True), b.collision_mesh(items)):
        for a in out or ():
            h.update(np.asarray(a).tobytes() if not isinstance(a, tuple) else repr(a).encode())
    return h.hexdigest()


def kernel():
    return getattr(fast._ef, "VERSION", 0) >= cp.KERNEL


class SwitchTest(unittest.TestCase):
    def test_the_switch_names_packs(self):
        self.assertEqual(cp._ids(""), ())
        self.assertEqual(cp._ids("off"), ())
        self.assertEqual(cp._ids("scl"), ("scl",))
        self.assertEqual(cp._ids(" SCL , xyz;scl "), ("scl", "xyz"))
        self.assertEqual(cp.PACKS, cp._ids(os.environ.get("BNE_CITY_PACKS", "")))

    def test_an_unknown_pack_refuses_to_start(self):
        run = subprocess.run([sys.executable, "-c", "import citypackbuildings"], cwd=ROOT / "server",
                             env=dict(os.environ, BNE_CITY_PACKS="nosuchpack"), capture_output=True, text=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("nosuchpack", run.stderr)


class OffAndOutsideTest(unittest.TestCase):
    def test_off_keeps_stock_in_the_pack_area(self):
        with packs():
            items = tile(PROVIDENCIA)
        self.assertTrue(items)
        self.assertTrue(all(s.citypack is None for s, _, _ in items))

    def test_on_outside_the_area_is_byte_identical(self):
        with packs():
            off = digest(tile(BALTIMORE))
        with packs("scl"):
            on = digest(tile(BALTIMORE))
        self.assertEqual(off, on)

    def test_plan_without_the_stamp_is_stock(self):
        attrs = {"class": "apartments", "num_floors": 6, "seed_id": "x"}
        with packs("scl"):
            self.assertIsNone(b.plan(rect(0, 0, 20, 15), attrs, lat=PROVIDENCIA[0], lon=PROVIDENCIA[1]).citypack)

    def test_off_the_prewarm_shape_lists_no_pack_material(self):
        """prewarm.materials (the shape the mod loads at hello): every pack off, none of the packs' materials (dev's
        list); a pack on, its own."""
        import prewarm
        with packs():
            off = set(prewarm.materials())
        self.assertFalse(off & set(cp.MATERIALS))
        self.assertLessEqual(set(b.MATERIALS) - set(cp.MATERIALS), off)
        with packs("scl"):
            on = set(prewarm.materials())
        self.assertEqual(on - off, set(cp.MATERIALS))

    def test_off_values_share_the_unset_cache_keys(self):
        import revisit
        for value, keyed in (("", False), ("off", False), ("0", False), ("false", False), ("no", False),
                             ("scl", True)):
            with patch.dict(os.environ, {"BNE_CITY_PACKS": value}):
                self.assertEqual(revisit.keyed_env("BNE_CITY_PACKS"), keyed, value)


@unittest.skipUnless(kernel(), "needs earthfast 700 (citypack/): python3 tools/build_native.py")
class InsideTest(unittest.TestCase):
    def test_inside_the_kernel_draws_them_the_same_every_run(self):
        with packs("scl"):
            items = tile(PROVIDENCIA)
            ours = [s for s, _, _ in items if s.citypack]
            self.assertGreaterEqual(len(ours), 4)
            for s in ours:
                pack, design = s.citypack
                d = json.loads(design)
                self.assertEqual(pack, "scl")
                self.assertTrue(d["archetype"])
                self.assertEqual(s.floors, d["floors"])
            P, UV, T, M, mats, C = b.build(items)
            used = {mats[i] for i in np.unique(M)}
            self.assertTrue(used & set(cp.MATERIALS))
            self.assertEqual(digest(items), digest(tile(PROVIDENCIA)))
        with packs():
            self.assertNotEqual(digest(tile(PROVIDENCIA)), digest(items))

    def test_inside_and_outside_the_area(self):
        with packs("scl"):
            self.assertEqual(cp.pack_at(*PROVIDENCIA), "scl")
            self.assertIsNone(cp.pack_at(-33.0472, -71.6127))     # Valparaíso
            self.assertIsNone(cp.pack_at(*BALTIMORE))
        with packs():
            self.assertIsNone(cp.pack_at(*PROVIDENCIA))


@unittest.skipUnless(kernel(), "needs earthfast 700 (citypack/): python3 tools/build_native.py")
class GlueTest(unittest.TestCase):
    """What the stock path does to a footprint after plan() reaches the pack's buildings, or leaves them stock."""

    def plan(self, **extra):
        attrs = dict({"class": "apartments", "num_floors": 6, "seed_id": "x", "_citypack": ("scl", *PROVIDENCIA)},
                     **extra)
        with packs("scl"):
            return b.plan(rect(0, 0, 20, 15), attrs, lat=PROVIDENCIA[0], lon=PROVIDENCIA[1])

    def test_courtyards_portals_and_ships_stay_stock(self):
        self.assertIsNotNone(self.plan().citypack)
        # (a block round a yard: tile_buildings gives it its holes after plan(); the kernel draws no holes)
        self.assertIsNone(self.plan(_holes=[rect(5, 5, 6, 4)]).citypack)
        self.assertIsNone(self.plan(portal=True).citypack)

    def test_the_kernel_replaces_the_stock_roof(self):
        for shape in ("", "hipped", "gabled", "skillion"):
            s = self.plan(roof_shape=shape)
            self.assertIsNotNone(s.citypack, shape)
            self.assertEqual((s.skel, s.skel_cap, s.hf, s.roof_h, s.windows), (None, None, False, None, False), shape)

    def test_the_street_walls_reach_the_kernel(self):
        """doors() gives a pack building its walls facing a street (spec.street, on its own footprint's edges) and no
        door; the kernel draws the facade there, not on the longest wall."""
        with packs("scl"):
            items = tile(PROVIDENCIA)
            item = next(it for it in items if it[0].citypack and len(it[0].ring) == 4)
            spec = item[0]
            ring = np.asarray(spec.ring, float)[:, :2]
            edges = [np.hypot(*(ring[(i + 1) % 4] - ring[i])) for i in range(4)]
            k = int(np.argmin(edges))                       # the short wall: not the facade without a street
            a, e = ring[k], ring[(k + 1) % 4] - ring[k]
            out = np.array([e[1], -e[0]]) / edges[k]         # (ccw: the wall's outside)
            road = np.array([a + 0.2 * e + 8 * out, a + 0.8 * e + 8 * out])
            before = b.build([item])
            b.doors([item], [(road, 3.0, "residential", True)], 0.0, 0.0)
            self.assertEqual(spec.street, (k,))
            self.assertIsNone(spec.door)
            after = b.build([item])
        self.assertFalse(all(np.array_equal(x, y) for x, y in zip(before[:4], after[:4])))


@unittest.skipUnless(kernel(), "needs earthfast 700 (citypack/): python3 tools/build_native.py")
class UseAndMaterialTest(unittest.TestCase):
    """The rules' `use` and `material` rows apply in the game: the map's class and facade material reach the kernel
    and the pack's vocab turns them into the rules' words (scl's rules.json: global rows 2 and 3)."""

    def designs(self, records):
        with packs("scl"):
            items = tile(PROVIDENCIA, records)
        return [json.loads(s.citypack[1]) if s.citypack else None for s, _, _ in items]

    def test_a_class_gives_the_use_rows(self):
        # "warehouse" is the use "industry", whose row picks galpon (and no zone mix of the area is galpon alone)
        recs = [(f"u{i}", rect(-120 + 30 * (i % 8), -120 + 40 * (i // 8), 20, 25), {"class": "warehouse"}) for i in range(24)]
        got = [d["archetype"] for d in self.designs(recs) if d]
        self.assertGreaterEqual(len(got), 20)
        self.assertEqual(set(got), {"galpon"})

    def test_a_facade_material_gives_the_material_rows(self):
        # adobe, at most 2 floors: colonial_row or rowhouse_1900; the same footprints without it are of other types too
        def recs(material):
            return [(f"m{i}", rect(-120 + 30 * (i % 8), -120 + 40 * (i // 8), 12, 20),
                     dict({"class": "house", "num_floors": 1}, **({"facade_material": material} if material else {})))
                    for i in range(24)]
        adobe = [d["archetype"] for d in self.designs(recs("adobe")) if d]
        plain = [d["archetype"] for d in self.designs(recs("")) if d]
        self.assertGreaterEqual(len(adobe), 20)
        self.assertLessEqual(set(adobe), {"colonial_row", "rowhouse_1900"})
        self.assertFalse(set(plain) <= {"colonial_row", "rowhouse_1900"})

    def test_a_broken_pack_names_the_file(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            shutil.copytree(Path(cp.ROOT) / "scl", tmp / "broken")
            rules = json.loads((tmp / "broken" / "rules.json").read_text(encoding="utf-8"))
            rules["global"][0]["pick"] = {"no_such_archetype": 1}
            (tmp / "broken" / "rules.json").write_text(json.dumps(rules), encoding="utf-8")
            with self.assertRaises(ValueError) as e:
                fast._ef.citypack_load("broken_test_pack",
                                       {p.name: p.read_bytes() for p in (tmp / "broken").iterdir()})
            self.assertIn("rules.json", str(e.exception))
            self.assertIn("no_such_archetype", str(e.exception))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def flat(la, lo):
    return np.zeros(np.shape(la))


def enters(mesh, lo, hi):
    """Does any triangle of a build() / collision_mesh() result reach inside the box lo..hi (x, y, z)? Clipped, not
    sampled: a wall across a way has every corner outside it."""
    P, T = np.asarray(mesh[0], float), np.asarray(mesh[2])
    for tri in P[T]:
        poly = list(tri)
        for axis in range(3):
            for sign, edge in ((1.0, lo[axis]), (-1.0, -hi[axis])):
                d = [sign * q[axis] - edge for q in poly]
                out = []
                for i, q in enumerate(poly):
                    j = (i + 1) % len(poly)
                    if d[i] > 0:
                        out.append(q)
                    if (d[i] > 0) != (d[j] > 0):
                        out.append(q + (poly[j] - q) * (d[i] / (d[i] - d[j])))
                poly = out
                if not poly:
                    break
            if not poly:
                break
        if poly:
            return True
    return False


def near_road(rings, attrs, at=PROVIDENCIA, elev=flat, **kw):
    """tile_buildings of tile (0, 0) at `at` (the pack's area), the footprints rings with the attributes attrs."""
    frame = geodesy.EnuFrame(*at)
    records = [(f"c{i}", r, attrs) for i, r in enumerate(rings)]
    return b.tile_buildings(frame, 0, 0, 256, 256, [layer(frame, records)], elev, **kw)


@unittest.skipUnless(kernel(), "needs earthfast 700 (citypack/): python3 tools/build_native.py")
class PassageTest(unittest.TestCase):
    """No pack geometry, drawn or collision, in the way a road takes: STREET runs along y = 100, 8 m wide."""
    STREET = (np.array([[-100.0, 100.0, 400.0, 100.0]]), np.array([4.0]))
    WAY = ((-100.0, 96.5, 0.05), (400.0, 103.5, 4.45))    # (0.5 m in from its edges: a roof's eaves reach that far)
    TOWER = {"class": "apartments", "num_floors": 20}

    def drawn(self, items, way):
        for name, mesh in (("drawn", b.build(items)), ("lite", b.build(items, lite=True)),
                           ("collision", b.collision_mesh(items))):
            self.assertFalse(enters(mesh, *way), f"the {name} mesh is in the way")

    def pack(self, items):
        return [(s, json.loads(s.citypack[1])) for s, _, _ in items if s.citypack]

    def cleared(self, rings, attrs, outcome):
        stats = {}
        with packs("scl"):
            whole = self.pack(near_road(rings, attrs))
            items = near_road(rings, attrs, carriageways=self.STREET, clear_stats=stats)
            self.assertGreaterEqual(stats.get(outcome, 0), 1, stats)
            self.assertTrue(self.pack(items), "the pack's look kept")
            self.drawn(items, self.WAY)
        return whole, items

    def test_a_cut_back_building_hangs_nothing_over_the_road(self):
        whole, _ = self.cleared([rect(x, 102, 30, 15) for x in range(5, 245, 40)], self.TOWER, "osm_trimmed")
        self.assertTrue(any(d["balcony"] > 0 for _, d in whole), "(the case: some have balconies)")

    def test_a_cut_back_house_keeps_clear(self):
        self.cleared([rect(x, 102.5, 12, 9) for x in range(5, 245, 20)], {"class": "house", "num_floors": 1},
                     "osm_trimmed")

    def test_a_tall_building_goes_over_the_road_from_the_passage_up(self):
        _, items = self.cleared([rect(x, 80, 30, 40) for x in range(5, 245, 40)], self.TOWER, "osm_passage")
        over = [s for s, _ in self.pack(items) if s.min_h > 0.5]
        self.assertTrue(over)
        with packs("scl"):
            for s, gmin, gmax in items:
                if s.citypack and s.min_h > 0.5:        # (a span: it ends over the way, closed underneath)
                    top = b.base_z(s, gmin, gmax) + s.min_h
                    for mesh in (b.build([(s, gmin, gmax)]), b.collision_mesh([(s, gmin, gmax)])):
                        P = np.asarray(mesh[0])
                        self.assertTrue(np.isclose(P[np.asarray(mesh[2])][:, :, 2], top, atol=1e-3).all(1).any())

    def test_a_low_building_keeps_pieces_beside_the_road(self):
        self.cleared([rect(x, 80, 20, 40) for x in range(5, 245, 40)], {"class": "house", "num_floors": 2},
                     "osm_pieces")

    def test_a_footprint_crossed_all_over_stands_over_the_road(self):
        class Crossed:                       # (footprint_pieces gives up on every footprint)
            def __init__(self, ef):
                self.ef = ef

            def __getattr__(self, name):
                return getattr(self.ef, name)

            def footprint_pieces(self, xy, off, *args):
                n = len(off) - 1
                return np.zeros((0, 2)), np.zeros(1, np.int64), np.zeros(0, np.int64), np.ones(n, np.uint8)
        with patch.object(fast, "_ef", Crossed(fast._ef)):
            self.cleared([rect(x, 80, 30, 40) for x in range(5, 245, 40)], self.TOWER, "osm_passage")

    def test_an_open_tunnel_stays_open(self):
        tunnel = b.RoadLines([np.array([[-50.0, 100.0], [300.0, 100.0]])])
        tunnel.half.append(4.0)
        with packs("scl"):
            items = near_road([rect(x, 80, 30, 40) for x in range(5, 245, 40)], self.TOWER, tunnels_xy=tunnel)
            self.assertTrue([s for s, _ in self.pack(items) if s.min_h > 0.5])
            self.drawn(items, self.WAY)

    def test_a_footprint_split_round_a_passage_stays_stock(self):
        """A mapped road inside it, or a road bridge's deck through it (the piece under the deck: the kernel would give
        it the map's floors, up through the deck)."""
        road = [np.array([[20.0, 60.0], [20.0, 160.0]])]

        def land(la, lo):                   # (5 m up: at 0 a footprint under a deck counts as over water, left out)
            return np.full(np.shape(la), 5.0)
        for name, kw in (("road", {"passage_xy": road}),
                         ("deck", {"elev": land, "bridges_xy": road,
                                   "decks": [(road[0], np.array([14.0, 14.0]), 6.0)]})):
            def split_and_not(at=PROVIDENCIA):
                items = near_road([rect(5, 85, 30, 30), rect(100, 85, 30, 30)],
                                  {"class": "apartments", "height": 30.0, "num_floors": 10}, at, **kw)
                return ([it for it in items if it[0].ring[:, 0].mean() < 60],
                        [it for it in items if it[0].ring[:, 0].mean() > 60])
            with self.subTest(name):
                with packs():
                    off, outside = digest(split_and_not()[0]), digest(sum(split_and_not(BALTIMORE), []))
                with packs("scl"):
                    split, other = split_and_not()
                    self.assertGreater(len(split), 1)
                    self.assertEqual(digest(split), off)
                    self.assertTrue(other[0][0].citypack, "the one the road misses is ours")
                    self.assertEqual(digest(sum(split_and_not(BALTIMORE), [])), outside)

    def test_bridges_and_open_roofs_stay_stock(self):
        for cls in ("bridge_structure", "shelter", "roof", "carport"):
            with self.subTest(cls):
                with packs():
                    off = digest(near_road([rect(20, 80, 12, 30)], {"class": cls, "height": 20.0}))
                with packs("scl"):
                    self.assertEqual(digest(near_road([rect(20, 80, 12, 30)], {"class": cls, "height": 20.0})), off)


@unittest.skipUnless(kernel(), "needs earthfast 700 (citypack/): python3 tools/build_native.py")
class SeamTest(unittest.TestCase):
    """A long footprint cut into pieces by the ground (ground_pieces), drawn by the two tiles on either side of x = 0:
    one building, one design."""
    # (300 m long, 8 m wide at one end and 28 m at the other: its pieces' areas differ, and from the whole's)
    LONG = np.array([[-150.0, -4.0], [150.0, -14.0], [150.0, 14.0], [-150.0, 4.0]])

    def tiles(self, attrs, elev=flat, at=PROVIDENCIA):
        frame = geodesy.EnuFrame(*at)
        got = []
        for x0 in (-256, 0):
            items = b.tile_buildings(frame, x0, -128, x0 + 256, 128,
                                     [layer(frame, [("long", self.LONG, attrs)])], elev)
            self.assertGreater(len(items), 3)
            got += items
        self.assertEqual(len(got), 12)
        return got

    def test_every_piece_has_the_footprints_design(self):
        asked = []
        real = cp.pack_at
        with packs("scl"), patch.object(cp, "pack_at", lambda la, lo: asked.append((la, lo)) or real(la, lo)):
            for attrs in ({"class": ""}, {"class": "apartments", "num_floors": 5}):
                with self.subTest(**attrs):
                    asked.clear()
                    items = self.tiles(attrs)
                    self.assertEqual(len(set(asked)), 1, "membership and centre: the footprint's, not a piece's")
                    designs = {s.citypack and s.citypack[1] for s, _, _ in items}
                    self.assertEqual(len(designs), 1)
                    self.assertEqual(json.loads(designs.pop())["roof"], "flat")

    def test_outside_the_area_the_pieces_are_stock(self):
        attrs = {"class": "apartments", "height": 24.0}
        with packs():
            off = digest(self.tiles(attrs, at=BALTIMORE))
        with packs("scl"):
            self.assertEqual(digest(self.tiles(attrs, at=BALTIMORE)), off)

    def test_each_piece_stands_its_height_on_its_own_ground(self):
        frame = geodesy.EnuFrame(*PROVIDENCIA)

        def slope(la, lo):
            e = np.asarray(frame.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(np.shape(la)))[0])
            return 0.02 * e
        with packs("scl"):
            items = self.tiles({"class": "apartments", "height": 24.0}, slope)
            self.assertEqual(len({s.citypack[1] for s, _, _ in items}), 1)
            height = items[0][0].height
            self.assertLess(height, 21.0, "the ground's drop taken off, as stock does")
            tops = []
            for s, gmin, gmax in items:
                self.assertEqual(s.height, height)
                top = b.base_z(s, gmin, gmax) + height
                self.assertAlmostEqual(np.asarray(b.collision_mesh([(s, gmin, gmax)])[0])[:, 2].max(), top, places=3)
                drawn = np.asarray(b.build([(s, gmin, gmax)])[0])[:, 2].max()
                self.assertTrue(top - 1e-3 <= drawn <= top + 4.0, (drawn, top))
                tops.append(top)
            self.assertGreater(np.ptp(tops), 4.0, "(the case: the ground does differ)")


class RobustnessTest(unittest.TestCase):
    def test_data_key_hashes_the_data_files_only(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            for rel in ("rules.json", "NOTICE.md", ".hidden", "sub/b.json", "sub/a.json", ".git/x"):
                (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
                (tmp / rel).write_text(rel)
            self.assertEqual([r for r, _ in cp._files(str(tmp))], ["rules.json", "sub/a.json", "sub/b.json"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_a_broken_pack_json_breaks_only_its_own_pack(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            shutil.copytree(Path(cp.ROOT) / "scl", tmp / "scl")
            (tmp / "bad").mkdir()
            (tmp / "bad" / "pack.json").write_text("{not json", encoding="utf-8")
            with patch.multiple(cp, ROOT=str(tmp), AVAILABLE=("bad", "scl"), PACKS=()):
                self.assertEqual(cp._materials(), cp.MATERIALS)        # (left out, the others kept in order)
            with patch.multiple(cp, ROOT=str(tmp), AVAILABLE=("bad", "scl"), PACKS=("bad",)):
                with self.assertRaises(ValueError) as e:
                    cp._materials()
                self.assertIn("bad", str(e.exception))
                self.assertIn("pack.json", str(e.exception))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_the_area_may_carry_an_altitude_and_must_have_a_polygon(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            area = json.loads((Path(cp.ROOT) / "scl" / "area.json").read_text(encoding="utf-8"))
            for ft in area["features"]:
                for ring in cp._rings(ft["geometry"]):
                    for p in ring:
                        p.append(500.0)
            (tmp / "xyz").mkdir()
            (tmp / "xyz" / "area.json").write_text(json.dumps(area), encoding="utf-8")
            (tmp / "none").mkdir()
            (tmp / "none" / "area.json").write_text('{"features": []}', encoding="utf-8")
            want = _box_of(Path(cp.ROOT) / "scl" / "area.json")
            with patch.object(cp, "ROOT", str(tmp)):
                cp._box.cache_clear()
                try:
                    self.assertEqual(cp._box("xyz"), want)
                    with self.assertRaises(ValueError) as e:
                        cp._box("none")
                    self.assertIn("none/area.json", str(e.exception))
                finally:
                    cp._box.cache_clear()
            self.assertEqual(cp._box("scl"), want)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def _box_of(path):
    area = json.loads(path.read_text(encoding="utf-8"))
    xy = np.array([p[:2] for ft in area["features"] for ring in cp._rings(ft["geometry"]) for p in ring])
    return (*xy.min(0), *xy.max(0))


class DataTest(unittest.TestCase):
    def test_switch_and_tables_are_in_the_cache_key(self):
        keys = [subprocess.check_output([sys.executable, "-c", "import revisit;print(revisit.code_key())"],
                                        cwd=ROOT / "server", env=dict(os.environ, BNE_CITY_PACKS=v),
                                        text=True).strip() for v in ("", "scl")]
        self.assertNotEqual(*keys)
        with packs("scl"):
            cp.data_key.cache_clear()
            try:
                self.assertTrue(cp.data_key().startswith(cp.VERSION + ":scl:"))
            finally:
                cp.data_key.cache_clear()

    def test_every_pack_is_complete_and_its_materials_registered(self):
        self.assertIn("scl", cp.AVAILABLE)
        lua = (ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/roads.lua").read_text()
        for pack in cp.AVAILABLE:
            with self.subTest(pack=pack):
                m = cp._manifest(pack)
                self.assertTrue(m["materials"])
                for name in ("NOTICE.md", "area.json", "rules.json", "archetypes.json", "atlas.json"):
                    self.assertTrue((Path(cp.ROOT) / pack / name).is_file(), name)
                mats = json.loads((ROOT / MATERIALS_JSON.format(pack)).read_text())
                self.assertEqual(set(mats), set(m["materials"]))
                self.assertTrue(all(st[k].endswith(".dds") for v in mats.values() for st in v["Stages"] for k in st
                                    if k.endswith("Map")))
                self.assertIn(MATERIALS_JSON.format(pack).split("/levels/beamng_earth")[1], lua)
        self.assertEqual(len(cp.MATERIALS), len(set(cp.MATERIALS)))
        self.assertTrue(set(cp.MATERIALS) <= set(b.MATERIALS))
        self.assertEqual(b.MATERIALS[-len(cp.MATERIALS):], cp.MATERIALS)


def _forget():
    """What a new process reads again."""
    for cached in (cp._snapshot, cp._box, cp._kernel, cp.data_key):
        cached.cache_clear()


class SnapshotTest(unittest.TestCase):
    """An enabled pack's files are read once, checked, and the bytes the cache key hashes are the ones loaded."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.pack = self.tmp / "packs" / "scl"
        shutil.copytree(Path(cp.ROOT) / "scl", self.pack)
        p = patch.multiple(cp, ROOT=str(self.tmp / "packs"), PACKS=("scl",), ON=True)
        p.start()
        self.addCleanup(_forget)
        self.addCleanup(p.stop)
        _forget()

    def refused(self, name):
        """The enabled pack stops with an error naming `name`."""
        _forget()
        with self.assertRaises(ValueError) as e:
            cp.data_key()
        self.assertIn(f"server/data/citypacks/scl/{name}", str(e.exception))

    def test_the_key_hashes_the_bytes_the_loaders_get(self):
        key, before = cp.data_key(), (self.pack / "rules.json").read_bytes()
        (self.pack / "rules.json").write_bytes(before + b" ")        # (replaced between the hash and the load)
        got = {}
        with patch.object(fast, "require"), patch.object(fast, "_ef", types.SimpleNamespace(
                citypack_load=lambda pack, files: got.update(files))):
            cp._kernel("scl")
        self.assertEqual(got["rules.json"], before)
        h = hashlib.sha256(cp.VERSION.encode() + "\0".join(cp.MATERIALS).encode() + b"\1" + b"scl\0")
        for rel in sorted(got):
            h.update(rel.encode() + b"\0" + got[rel])
        self.assertEqual(key, f"{cp.VERSION}:scl:{h.hexdigest()[:16]}")
        _forget()
        self.assertNotEqual(cp.data_key(), key)     # (a new process: the new bytes, a new key)

    def test_an_oversized_file_is_refused(self):
        for name in ("rules.json", "pack.json"):
            with self.subTest(name):
                before = (self.pack / name).read_bytes()
                (self.pack / name).write_bytes(before + b" " * cp.MAX_FILE_BYTES)
                self.refused(name)
                if name == "pack.json":
                    with patch.object(cp, "PACKS", ()), self.assertRaises(ValueError) as e:  # (not enabled: bounded too)
                        cp._manifest("scl")
                    self.assertIn("over", str(e.exception))
                (self.pack / name).write_bytes(before)

    def test_an_oversized_pack_is_refused(self):
        with patch.object(cp, "MAX_PACK_BYTES", 1 << 20), self.assertRaises(ValueError) as e:
            cp.data_key()
        self.assertIn("server/data/citypacks/scl/", str(e.exception))
        self.assertIn("together", str(e.exception))

    def test_a_linked_table_is_refused(self):
        outside = self.tmp / "rules.json"
        (self.pack / "rules.json").replace(outside)
        try:
            os.symlink(outside, self.pack / "rules.json")
        except OSError as e:
            self.skipTest(f"no symlinks here: {e}")
        self.refused("rules.json")

    def test_a_linked_folder_is_refused(self):
        (self.tmp / "outside").mkdir()
        link = self.pack / "more"
        if os.name == "nt":                          # (a junction needs no privilege, and islink() misses it)
            import _winapi
            _winapi.CreateJunction(str(self.tmp / "outside"), str(link))
        else:
            os.symlink(self.tmp / "outside", link)
        self.addCleanup(os.rmdir if os.name == "nt" else os.remove, link)
        self.refused("more")

    def test_a_folder_named_as_a_table_is_refused(self):
        (self.pack / "parks.json").unlink()
        (self.pack / "parks.json").mkdir()
        self.refused("parks.json")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no FIFOs on this system")
    def test_a_file_that_is_not_regular_is_refused(self):
        os.mkfifo(self.pack / "extra.json")
        self.refused("extra.json")


def credit_ids(at):
    """credits.feature_ids for a player at `at` with road tiles shown and no map data of its own."""
    s = types.SimpleNamespace(anchors={1: types.SimpleNamespace(frame=geodesy.EnuFrame(*at))}, mapdata=object(),
                              surface=None, veg=None, airports=None)
    conn = types.SimpleNamespace(s=s, active=1, focus=(0.0, 0.0), roads=types.SimpleNamespace(aid=1, sent={(0, 0)}),
                                 veg=None, sea_sent=None, gravity=None)
    return credits.feature_ids(conn)


class LicenceTest(unittest.TestCase):
    CREDIT = "bld:citypack-openbuildings"

    @unittest.skipUnless(kernel(), "needs earthfast 700 (citypack/): python3 tools/build_native.py")
    def test_open_buildings_is_credited_in_game_only_near_an_enabled_pack(self):
        with packs():
            off = credit_ids(PROVIDENCIA)
        self.assertNotIn(self.CREDIT, off)
        with packs("scl"):
            self.assertEqual(credit_ids(PROVIDENCIA), off | {self.CREDIT})      # (the pack's credit and nothing else)
            self.assertNotIn(self.CREDIT, credit_ids(BALTIMORE))
        self.assertEqual(credits.line({self.CREDIT}), "Buildings: Google Open Buildings 2.5D (CC BY 4.0)")
        text = " ".join((ROOT / "CREDITS.md").read_text(encoding="utf-8").split())
        for wording in (credits.label(self.CREDIT), credits.full_label(self.CREDIT)):
            wording.encode("ascii")
            self.assertIn(f'"{wording}"', text)

    def test_the_notices_travel_with_the_pack(self):
        spec = importlib.util.spec_from_file_location("bne_package", ROOT / "tools/package.py")
        package = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(package)
        rel = MATERIALS_JSON.format("scl").replace("main.materials.json", "NOTICE.md")
        self.assertIn(rel.removeprefix("mod/beamng_earth/"), package.client_files())     # (the BeamMP client zip)
        for p in (ROOT / rel, Path(cp.ROOT) / "scl" / "LICENSES.md"):
            text = p.read_text(encoding="utf-8")
            self.assertIn("Copyright (c) 2026 milkucha", text)
            self.assertIn("Permission is hereby granted", text)
        texts = (Path(cp.ROOT) / "scl" / "LICENSES.md").read_text(encoding="utf-8")
        self.assertIn("Foursquare OS Places Notice", texts)
        self.assertIn("TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION", texts)
        notice = (Path(cp.ROOT) / "scl" / "NOTICE.md").read_text(encoding="utf-8")
        for need in ("https://opendatacommons.org/licenses/odbl/1-0/", "https://creativecommons.org/licenses/by/4.0/",
                     "https://sites.research.google/gr/open-buildings/", "https://www.apache.org/licenses/LICENSE-2.0",
                     "Foursquare Labs", "AllThePlaces", "CC0 1.0"):
            self.assertIn(need, notice)


if __name__ == "__main__":
    unittest.main()
