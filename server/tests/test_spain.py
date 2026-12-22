"""Spain's regional look (spainhouses, spainhouse_mesh), its traditional buildings (traditional, tools/
build_traditional_es) and the cadastre (catastro): zones, models, places, records. No network."""
import gzip
import json
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "tools"), str(Path(__file__).parent)]
import buildings as b  # noqa: E402
import build_traditional_es as places  # noqa: E402
import catastro  # noqa: E402
import francehouses as fr  # noqa: E402
import geodesy  # noqa: E402
import landmarks  # noqa: E402
import mapcells  # noqa: E402
import spainhouses as es  # noqa: E402
import traditional  # noqa: E402
import utm  # noqa: E402
from test_bdtopo import layer, square  # noqa: E402

ZONES = [(43.37, -8.40, 30, "galicia_costa"), (43.01, -7.56, 480, "galicia_interior"), (43.36, -5.85, 280, "cantabrico"),
         (43.26, -2.93, 60, "vasco"), (42.82, -1.64, 500, "ebro"), (43.16, -1.60, 250, "vasco"),
         (42.63, .55, 1300, "pirineo"), (41.65, -.89, 250, "ebro"), (40.41, -1.44, 1200, "maestrazgo"),
         (42.01, -4.75, 780, "tierra_de_campos"), (42.46, -6.06, 920, "tierra_de_campos"),
         (42.55, -6.59, 590, "montana_leonesa"), (40.96, -5.66, 850, "castilla_piedra"), (40.74, -4.06, 1230, "sierra_central"),
         (41.15, -3.40, 1250, "arquitectura_negra"), (40.42, -3.70, 700, "madrid_sagra"), (39.45, -3.61, 750, "mancha"),
         (41.39, 2.17, 60, "cataluna"), (39.47, -.376, 65, "levante"), (37.98, -1.13, 90, "sureste"),
         (36.95, -3.36, 1480, "alpujarra"), (37.18, -3.60, 730, "andalucia"), (36.53, -6.29, 60, "andalucia"),
         (38.88, -6.97, 230, "extremadura"), (40.12, -5.56, 560, "entramado_vera"), (39.57, 2.65, 70, "mallorca_menorca"),
         (38.91, 1.43, 60, "pitiusas"), (28.96, -13.55, 80, "lanzarote_fuerteventura"), (28.47, -16.25, 60, "canarias"),
         (35.89, -5.31, 60, "ceuta_melilla")]


def on():
    return (patch.object(es, "ON", True), patch.object(traditional, "ON", True), patch.object(fr, "INFER", True))


def rect(w=11., d=8.):
    return np.array([[0, 0], [w, 0], [w, d], [0, d]], float)


class On(unittest.TestCase):
    def setUp(self):
        for p in on():
            p.start()
            self.addCleanup(p.stop)

    def house(self, lat, lon, alt, seed="1", w=11., d=8., **at):
        return b.plan(rect(w, d), {"class": "house", "num_floors": 2, "seed_id": seed, "_fr_altitude": alt, **at},
                      neighbours=int(at.get("_fr_neighbours", 0)), lat=lat, lon=lon)


class ZoneTest(On):
    def test_places(self):
        for la, lo, alt, want in ZONES:
            self.assertEqual(es.zone(la, lo, alt), want, (la, lo))

    def test_outside_spain(self):
        for la, lo in ((38.72, -9.14), (41.15, -8.61), (43.48, -1.55), (48.85, 2.35), (42.51, 1.52), (36.14, -5.35),
                       (35.17, -3.93), (40., -74.), (float("nan"), 1.)):
            self.assertIsNone(es.zone(la, lo, 100.), (la, lo))

    def test_every_zone_is_complete_and_reachable(self):
        t = es.table()
        self.assertEqual({r["region"] for r in t["rules"]}, set(t["regions"]))
        for name, z in t["regions"].items():
            self.assertTrue(set(z["families"]) <= set(es.WALL_MATERIAL), name)
            self.assertIn(z["modern"], es.WALL_MATERIAL)
            self.assertTrue(set(z["roofs"]) <= set(es.ROOFS), name)
            self.assertTrue(set(z["front"]) <= {"iron", "wood", "solana", "gallery", "canary"}, name)
            self.assertEqual(es._style(name).name, "es_" + name)
            self.assertIn(b.STEEPLE_KIND["es_" + name], {"campanile", "espadana", "spire"})
        provs = {p for r in t["rules"] for p in r["prov"]}
        self.assertEqual(provs, {f"{k:02d}" for k in range(1, 53)})
        for p in provs:         # (no height, no luck with a box: still a zone for every province)
            self.assertTrue(any(p in r["prov"] for r in t["rules"]))

    def test_off_is_the_stock_look(self):
        with patch.object(es, "ON", False):
            self.assertIsNone(self.house(39.45, -3.61, 750).fr_house)
            self.assertEqual(b.region_style(39.45, -3.61).name, "mediterranean")
        self.assertEqual(b.region_style(39.45, -3.61).name, "es_mancha")
        self.assertEqual(b.region_style(38.72, -9.14).name, "mediterranean")
        self.assertEqual(b.region_style(48.85, 2.35).name, "europe_north")


class HouseTest(On):
    def test_every_zone_builds_near_far_and_solid(self):
        for la, lo, alt, _ in ZONES:
            for seed in range(6):
                s = self.house(la, lo, alt, str(seed), _fr_neighbours=seed % 2)
                self.assertEqual(s.fr_house["kit"], "es")
                near, far, solid = b.build([(s, 0., 0.)]), b.build([(s, 0., 0.)], True), b.collision_mesh([(s, 0., 0.)])
                for mesh in (near, far, solid):
                    self.assertTrue(np.isfinite(mesh[0]).all())
                    self.assertLess(int(mesh[2].max()), len(mesh[0]))
                self.assertLess(len(far[2]), len(near[2]))
                self.assertLess(len(solid[2]), 40)
                self.assertLess(len(near[2]), 3000)

    def test_the_same_seed_the_same_house(self):
        a, c = (b.build([(self.house(37.38, -5.5, 80, "x"), 0., 0.)]) for _ in range(2))
        self.assertTrue(all(np.array_equal(p, q) for i, (p, q) in enumerate(zip(a, c)) if i != 4))

    def test_the_map_wins(self):
        s = self.house(39.45, -3.61, 750, facade_material="brick", roof_shape="flat", height=6.4)
        self.assertEqual((s.fr_house["family"], s.roof), ("brick", "flat"))
        self.assertAlmostEqual(s.height, 6.4)
        s = self.house(39.45, -3.61, 750, facade_color="#804020")
        self.assertIn("0.502_0.251_0.125", s.fr_house["wall"])

    def test_a_height_too_low_for_its_storeys(self):
        s = self.house(39.45, -3.61, 750, num_floors=3, height=4.)     # (3 storeys mapped in 4 m)
        self.assertGreaterEqual(s.height / s.floors, 2.3)

    def test_a_recent_house_is_seldom_adobe(self):
        share = lambda year: np.mean([self.house(42.01, -4.75, 780, str(k), _osm_year=year).fr_house["family"] == "adobe"
                                      for k in range(200)])
        self.assertGreater(share(1900), .3)
        self.assertLess(share(1995), .15)

    def test_other_buildings_keep_the_stock_generator(self):
        for cls in ("apartments", "school", "church", "industrial"):
            self.assertIsNone(self.house(39.45, -3.61, 750, **{"class": cls}).fr_house)

    def test_a_row_house_turns_its_eaves_to_the_street(self):
        s = self.house(37.38, -5.5, 80, "r", w=6., d=13., _fr_neighbours=2, roof_shape="gabled")
        self.assertTrue(s.fr_house["across"])
        import spainhouse_mesh
        s.door = (0, 1.5)
        ring = b.drawn_ring(s)
        e = ring[1] - ring[0]
        _, u, _, _, _ = spainhouse_mesh.axes(s, ring)
        self.assertGreater(abs(float(u @ e)) / float(np.hypot(*e)), .99)

    def test_doors_finds_the_street_and_adds_no_fence(self):
        s = self.house(37.38, -5.5, 80, "r", w=6., d=13., _fr_neighbours=2)
        road = [(np.array([[-30., -6.], [40., -6.]]), 2.5, "residential", True)]
        rows = b.doors([(s, 0., 0.)], road, 0., 0., drives=(drives := []))
        self.assertEqual((rows, drives), ([], []))
        ring = b.drawn_ring(s)
        i = s.door[0]
        self.assertLess(float((ring[i] + ring[(i + 1) % 4])[1]) / 2, .1)

    def test_a_bell_gable(self):
        seen = set()
        for k in range(12):
            s = b.plan(rect(18., 8.), {"class": "church", "seed_id": str(k), "_fr_altitude": 80}, lat=37.38, lon=-5.5)
            seen.add(s.steeple)
            if s.steeple:
                self.assertTrue(np.isfinite(b.build([(s, 0., 0.)])[0]).all())
        self.assertIn("espadana", seen)

    def test_materials_ship(self):
        art = ROOT / "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/es_houses/main.materials.json"
        self.assertEqual(set(json.loads(art.read_text())), set(es.MATERIALS))
        self.assertTrue(set(es.MATERIALS) <= set(b.MATERIALS))

    def test_the_tables_are_in_the_cache_key(self):
        code = "import revisit; print(revisit.code_key())"
        run = lambda env: subprocess.check_output([sys.executable, "-c", code], cwd=ROOT / "server", text=True,
                                                  env={**os.environ, "BNE_ES_HOUSES": env}).strip()
        self.assertNotEqual(run("on"), run("off"))
        es.data_bytes.cache_clear()
        self.addCleanup(es.data_bytes.cache_clear)
        a = es.signature.__wrapped__()
        with tempfile.TemporaryDirectory() as d:
            for p in ("es_styles.json", "es_provinces.bin"):
                (Path(d) / p).write_bytes((es.DATA / p).read_bytes() + (b" " if "styles" in p else b""))
            with patch.object(es, "DATA", Path(d)):
                es.data_bytes.cache_clear()
                self.assertNotEqual(es.signature.__wrapped__(), a)


def gpkg(path, table, srs, rows):
    """A small GeoPackage of polygons [(type code, ring)]."""
    db = sqlite3.connect(path)
    db.execute("create table if not exists gpkg_geometry_columns (table_name, column_name)")
    db.execute("insert into gpkg_geometry_columns values (?, 'geom')", (table,))
    db.execute(f"create table {table} (id integer primary key, geom blob, TIPO_{table[4:8]} text)")
    for t, ring in rows:
        wkb = struct.pack("<BIII", 1, 1003, 1, len(ring)) + b"".join(struct.pack("<3d", x, y, 0.) for x, y in ring)
        multi = struct.pack("<BII", 1, 1006, 1) + wkb
        db.execute(f"insert into {table} (geom, TIPO_{table[4:8]}) values (?, ?)",
                   (b"GP\0\x01" + struct.pack("<i", srs) + multi, t))
    db.commit()
    db.close()


def circle(x, y, r, n=16):
    a = np.linspace(0, 2 * np.pi, n + 1)
    return [(x + r * np.cos(t), y + r * np.sin(t)) for t in a[:-1]] + [(x + r, y)]


class GroundTest(On):
    """Spain's built-up land paved (surface.spain_paving, genground.base_kinds): there only, and only on."""

    def grid(self, lat, lon, n=64):
        la, lo = np.meshgrid(np.linspace(lat, lat + .002, n), np.linspace(lon, lon + .0025, n), indexing="ij")
        return np.full(la.shape, 50, np.uint8), la, lo

    def test_only_in_spain(self):
        for lat, lon, inside in ((41.3918, 2.1658, True), (40.42, -3.70, True), (28.10, -15.41, True),
                                 (42.70, 2.90, False), (38.71, -9.14, False), (36.14, -5.35, False),
                                 (42.51, 1.52, False), (48.85, 2.35, False), (40.71, -74.0, False)):
            self.assertEqual(bool(es.in_spain(np.array([lat]), np.array([lon]))[0]), inside, (lat, lon))

    def test_built_up_land_is_paved(self):
        import genground
        import surface
        cls, la, lo = self.grid(41.3918, 2.1658)
        out = surface.classify(cls, np.zeros(cls.shape), 1.0, la, lo)
        self.assertEqual(set(np.unique(out).tolist()), {surface.LAWN, surface.PAVERS})
        self.assertGreater((out == surface.PAVERS).mean(), .7)
        kinds = genground.base_kinds(cls, la, lo)
        self.assertTrue(np.array_equal(kinds == genground.LAWN, out == surface.LAWN))     # (the same patches)
        self.assertTrue(((kinds == genground.CONCRETE) | (kinds == genground.LAWN)).all())

    def test_other_classes_and_places_unchanged(self):
        import genground
        import surface
        for lat, lon in ((41.3918, 2.1658), (48.85, 2.35)):
            cls, la, lo = self.grid(lat, lon)
            cls[: cls.shape[0] // 2] = 10
            with patch.object(es, "ON", False):
                off = surface.classify(cls, np.zeros(cls.shape), 1.0, la, lo)
                off_k = genground.base_kinds(cls, la, lo)
            on = surface.classify(cls, np.zeros(cls.shape), 1.0, la, lo)
            on_k = genground.base_kinds(cls, la, lo)
            self.assertTrue(np.array_equal(on[cls == 10], off[cls == 10]))
            self.assertTrue(np.array_equal(on_k[cls == 10], off_k[cls == 10]))
            if lat > 45:                                    # (Paris: nothing changes)
                self.assertTrue(np.array_equal(on, off) and np.array_equal(on_k, off_k))


    def test_paved_texels_lightened_in_spain_only(self):
        import genground
        rgb = np.full((8, 8, 3), 60, np.uint8)
        kind = np.full((8, 8), genground.CONCRETE, np.uint8)
        kind[:4] = genground.TREE
        seville = genground.spain_pavement(rgb, kind, geodesy.EnuFrame(37.39, -5.993), -100., -100., 200.)
        self.assertTrue((seville[4:] > 110).all() and (seville[:4] == 60).all())
        for lat, lon in ((48.85, 2.35), (38.71, -9.14)):
            self.assertIs(genground.spain_pavement(rgb, kind, geodesy.EnuFrame(lat, lon), -100., -100., 200.), rgb)
        with patch.object(es, "ON", False):
            self.assertIs(genground.spain_pavement(rgb, kind, geodesy.EnuFrame(37.39, -5.993), -100., -100., 200.), rgb)


class StreetsTest(unittest.TestCase):
    def test_spanish_living_streets_are_one_level(self):
        import europewalks
        import roads
        spec = roads.Spec(6.5, "paved", True, "living_street", True)
        es = europewalks.plan(spec, "ES", 2.1765, 41.3821, "Carrer de Ferran", "both", None, (.8, .8), True)
        fr = europewalks.plan(spec, "FR", 2.35, 48.85, "Rue X", "both", None, (.8, .8), True)
        for _, walk in es.street.walks():
            self.assertLessEqual(walk.height, europewalks.LOW_EDGE_HEIGHT)
            self.assertNotIn(walk.surface, ("asphalt", "light_asphalt"))
        self.assertTrue(all(w.height > europewalks.LOW_EDGE_HEIGHT for _, w in fr.street.walks()))
        res = europewalks.plan(spec._replace(cls="residential"), "ES", 2.1765, 41.3821, "C", "both", None, (.8, .8), True)
        self.assertTrue(all(w.height > europewalks.LOW_EDGE_HEIGHT for _, w in res.street.walks()))

    def test_a_low_water_tower_building_is_a_tank(self):
        import json
        import types
        import worldprops
        def feats(tags):
            return types.SimpleNamespace(attrs={"tags": [json.dumps(tags)], "height": [float("nan")]})
        low = feats({"building": "industrial", "building:levels": "1", "man_made": "water_tower"})
        with patch.object(es, "ON", True):
            self.assertTrue(worldprops.spain_ground_tank(low, 0, 41.4191, 2.1612))
            self.assertFalse(worldprops.spain_ground_tank(low, 0, 48.85, 2.35))           # (France: the tower)
            self.assertFalse(worldprops.spain_ground_tank(feats({"man_made": "water_tower"}), 0, 41.4191, 2.1612))
        with patch.object(es, "ON", False):
            self.assertFalse(worldprops.spain_ground_tank(low, 0, 41.4191, 2.1612))

    def test_a_part_keeps_its_inner_ring(self):
        import buildings
        sq = lambda a: np.array([[0, 0], [a, 0], [a, a], [0, a], [0, 0]], np.float64)
        got = buildings.part_holes({"_inner": [sq(40.0) + 100]}, 50.0, 50.0)
        self.assertEqual(len(got), 1)
        self.assertLess(buildings._area2(got[0]), 0)                    # (clockwise: its walls face the pitch)
        self.assertAlmostEqual(float(np.min(got[0][:, 0])), 50.0)
        self.assertIsNone(buildings.part_holes({"_inner": [sq(1.0)]}, 0.0, 0.0))     # (a slip: left covered)
        self.assertIsNone(buildings.part_holes({}, 0.0, 0.0))

    def test_the_lawns_in_a_spanish_square_stay_green(self):
        import plazas

        class F:
            def __init__(self, rings, cls):
                self.rings, self.kind = rings, np.full(len(rings), 3)
                self.attrs = {"class": np.array(cls, object)}

            def __len__(self):
                return len(self.rings)

            def parts(self, i):
                return [[self.rings[i]]]

        def sq(lo, la, d):
            return np.array([[lo, la], [lo + d, la], [lo + d, la + d], [lo, la + d], [lo, la]], np.float64)
        square = sq(2.1690, 41.3860, 0.002)                     # (Plaça de Catalunya)
        lawn, away = sq(2.1700, 41.3870, 0.0003), sq(2.1800, 41.3870, 0.0003)
        f = F([lawn, away, sq(2.1000, 41.3000, 0.5)], ["grass", "garden", "park"])
        with patch.object(es, "ON", True):
            got = plazas.lawn_holes(square, plazas.spain_lawns([f]))
            self.assertEqual(len(got), 1)                       # (the lawn in it; not the one away, not the big park)
            self.assertIs(got[0], f.rings[0])
            self.assertEqual(plazas.spain_lawns([F([sq(2.35, 48.85, 0.001)], ["grass"])]), [])     # (Paris)
        with patch.object(es, "ON", False):
            self.assertEqual(plazas.spain_lawns([f]), [])

    def test_the_ground_draws_lawns_over_a_spanish_square(self):
        import genground
        import geodesy

        class F:
            attrs = {"class": np.array(["pedestrian", "grass", "grass"], object)}
        sq = np.array([[0, 0], [100, 0], [100, 100], [0, 100]], np.float64)
        lawn, away = sq / 10 + 40, sq / 10 + 300
        items = [(1, -1e4, "a", 0, genground.PAVERS, [sq], ("land_use", F, 0, None)),
                 (0, -100., "b", 0, genground.LAWN, [lawn], ("land_use", F, 1, None)),
                 (0, -100., "c", 0, genground.GRASS, [away], ("land_use", F, 2, None))]
        box = (-100., -100., 100., 100.)
        with patch.object(es, "ON", True):
            got = genground.lawns_over_squares(items, geodesy.EnuFrame(41.387, 2.17), box)
            self.assertEqual([it[0] for it in got], [1, 1, 0])     # (the lawn in the square over it; not the other)
            self.assertIs(genground.lawns_over_squares(items, geodesy.EnuFrame(48.85, 2.35), box), items)
        with patch.object(es, "ON", False):
            self.assertIs(genground.lawns_over_squares(items, geodesy.EnuFrame(41.387, 2.17), box), items)

    def test_lines_skip_tunnel_and_bridge_ranges(self):
        import genground
        r = np.array([[0., 0.], [10., 0.], [20., 0.]])
        self.assertEqual([p.tolist() for p in genground.on_ground(r, ((.25, .5),))],
                         [[[0., 0.], [5., 0.]], [[10., 0.], [20., 0.]]])
        self.assertEqual(genground.on_ground(r, ((0., 1.),)), [])
        self.assertIs(genground.on_ground(r, ())[0], r)


class TraditionalTest(On):
    LAT, LON = 39.4500, -3.6100

    def index(self, sites):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = Path(d.name) / "traditional_es.npz"
        places.write(places.join(sites), path, ["test"])
        p = patch.object(traditional, "PATH", path)
        p.start()
        q = patch.object(es, "DATA", Path(d.name))     # (the look reads its files from DATA, once: spainhouses.data_bytes)
        q.start()
        self.addCleanup(q.stop)
        es.data_bytes.cache_clear()
        self.addCleanup(es.data_bytes.cache_clear)
        traditional.index.cache_clear()
        self.addCleanup(traditional.index.cache_clear)
        self.addCleanup(p.stop)

    def tile(self, layers=()):
        frame = geodesy.EnuFrame(self.LAT, self.LON)
        return b.tile_buildings(frame, -128., -128., 128., 128., list(layers), lambda la, lo: np.full(np.shape(la), 700.))

    def test_models_build(self):
        for kind, (name, size, _) in traditional.KINDS.items():
            s = b.landmark_spec(rect(*size), name)
            near, far, solid = b.build([(s, -1., 0.)]), b.build([(s, -1., 0.)], True), b.collision_mesh([(s, -1., 0.)])
            for mesh in (near, far, solid):
                self.assertTrue(np.isfinite(mesh[0]).all() and len(mesh[2]), kind)
            self.assertLess(len(near[2]), 3000)
            self.assertLessEqual(len(far[2]), len(near[2]))
            self.assertLess(abs(float(near[0][:, 2].max()) - landmarks.height(name)), 5.5, kind)

    def test_a_point_gets_an_outline_of_its_own(self):
        self.index([("molino", self.LAT + .0003, self.LON, 0., 0., 0., 1)])
        got = self.tile()
        self.assertEqual([s.facade for s, _, _ in got], ["es_molino"])
        self.assertAlmostEqual(float(got[0][0].ring.mean(0)[1]) - 128., .0003 * 110950, delta=.5)

    def test_a_mapped_building_lends_its_outline(self):
        self.index([("horreo", self.LAT, self.LON, 5.5, 5.5, 0., 1)])
        f = layer([square(self.LON - .00003, self.LAT - .000025, .00006, .00005)], **{"class": ["barn"]})
        got = self.tile([f])
        self.assertEqual([s.facade for s, _, _ in got], ["es_horreo"])
        f = layer([square(self.LON - .0002, self.LAT - .0002, .0004, .0004)], **{"class": ["barn"]})
        got = self.tile([f])                # (inside a 1,500 m2 barn: the barn stays, no horreo in it)
        self.assertEqual([s.cls for s, _, _ in got], ["barn"])

    def test_nothing_without_the_file_or_off(self):
        with patch.object(traditional, "PATH", Path("/nonexistent")):
            traditional.index.cache_clear()
            self.assertEqual(self.tile(), [])
        traditional.index.cache_clear()

    def test_btn_and_osm_join(self):
        with tempfile.TemporaryDirectory() as d:
            x, y = (float(v[0]) for v in utm.from_lonlat([self.LON], [self.LAT], 30))
            gpkg(f"{d}/btn.gpkg", "BTN_0519S", 25830, [("01", circle(x, y, 3.6)), ("02", circle(x + 900, y, 3.6))])
            gpkg(f"{d}/btn.gpkg", "BTN_0513S", 25830, [
                ("09", [(x, y + 500), (x + 7, y + 500), (x + 7, y + 501.8), (x, y + 501.8), (x, y + 500)]),
                ("05", circle(x + 300, y, 8.)),             # a farm's round silo: not the national network's
                ("05", [(x, y + 800), (x + 25, y + 800), (x + 25, y + 812), (x, y + 812), (x, y + 800)])])
            got = places.from_btn([d])
            self.assertEqual(sorted(s[0] for s in got), ["horreo_gallego", "molino", "silo"])
            osm = places.from_osm({"elements": [
                {"type": "node", "lat": self.LAT, "lon": self.LON + .00002, "tags": {"man_made": "windmill"}},
                {"type": "node", "lat": self.LAT + .01, "lon": self.LON, "tags": {"man_made": "windmill", "ruins": "yes"}},
                {"type": "node", "lat": 43.38, "lon": -8.41, "tags": {"man_made": "lighthouse"}},
                {"type": "node", "lat": 43.1, "lon": -8.5, "tags": {"building": "hórreo"}}]})
            all_ = places.join(got + osm)
        self.assertEqual(sorted(s[0] for s in all_), ["faro", "horreo", "horreo_gallego", "molino", "silo"])
        mill = next(s for s in all_ if s[0] == "molino")
        self.assertAlmostEqual(mill[1], self.LAT, places=6)
        self.assertAlmostEqual(mill[3], 7.2, delta=.3)
        silo = next(s for s in all_ if s[0] == "silo")
        self.assertAlmostEqual(silo[5], 90., delta=1.)      # (its long side runs east)


def cadastre(x=440000., y=4474000., srs=25830):
    """(BU.BUILDINGPART, BU.BUILDING) answers in the service's form, made up: a 1994 house (two storeys and a cellar) and
    a 2007 block of 37 flats on two volumes."""
    def part(ref, k, floors, w, d, x0):
        ring = ((0, 0), (0, d), (w, d), (w, 0), (0, 0))
        pos = " ".join(f"{x + x0 + a} {y + b}" for a, b in ring)
        return (f'<gml:featureMember><bu-ext2d:BuildingPart gml:id="ES.SDGC.BU.{ref}_part{k}"><bu-core2d:inspireId>'
                f"<base:Identifier><base:localId>{ref}_part{k}</base:localId></base:Identifier></bu-core2d:inspireId>"
                f'<gml:Surface srsName="urn:ogc:def:crs:EPSG::{srs}"><gml:exterior><gml:LinearRing>'
                f'<gml:posList srsDimension="2" count="5"> {pos}</gml:posList></gml:LinearRing></gml:exterior></gml:Surface>'
                f"<bu-ext2d:numberOfFloorsAboveGround>{floors}</bu-ext2d:numberOfFloorsAboveGround>"
                "<bu-ext2d:numberOfFloorsBelowGround>1</bu-ext2d:numberOfFloorsBelowGround>"
                "</bu-ext2d:BuildingPart></gml:featureMember>")

    def building(ref, year, dwellings):
        return (f'<gml:featureMember><bu-ext2d:Building gml:id="ES.SDGC.BU.{ref}"><bu-core2d:DateOfEvent>'
                f"<bu-core2d:beginning>1970-01-01T00:00:00</bu-core2d:beginning><bu-core2d:end>{year}-01-01T00:00:00"
                f"</bu-core2d:end></bu-core2d:DateOfEvent><base:localId>{ref}</base:localId>"
                "<bu-ext2d:currentUse>1_residential</bu-ext2d:currentUse>"
                f"<bu-ext2d:numberOfDwellings>{dwellings}</bu-ext2d:numberOfDwellings></bu-ext2d:Building></gml:featureMember>")
    a, c = "0000001AA0000A", "0000002AA0000A"
    parts = part(a, 1, 2, 10, 12, 0) + part(a, 2, 0, 5, 5, 12) + part(c, 1, 4, 30, 15, 100) + part(c, 2, 1, 10, 15, 131)
    wrap = lambda body: gzip.compress(("<gml:FeatureCollection>" + body + "</gml:FeatureCollection>").encode("latin-1"))
    return wrap(parts), wrap(building(a, 1994, 1) + building(c, 2007, 37))


class CatastroTest(unittest.TestCase):
    def test_answers_to_records(self):
        r = catastro.parse(tuple([catastro._unpack(x)] for x in cadastre()))
        self.assertEqual(r["floors"].tolist(), [2, 4, 1])       # (not the part with no storey over the ground)
        self.assertEqual((r["year"].tolist(), r["dwell"].tolist()), ([1994, 2007, 2007], [1, 37, 37]))
        self.assertAlmostEqual(float(r["area"][0]), 120., delta=.5)
        self.assertEqual(catastro.classes(r).tolist(), ["house", "apartments", ""])
        rec = catastro.Records(r)
        lon, lat = float(rec.lon[0]), float(rec.lat[0])
        x, y = utm.from_lonlat([lon], [lat], 30)
        self.assertLess(float(np.hypot(x[0] - 440005., y[0] - 4474006.)), .2)
        f = layer([square(lon - .0001, lat - .0001, .0002, .0002), square(lon + .01, lat)], **{"class": ["", ""]})
        a = catastro.join(f, rec)
        self.assertEqual((float(a["num_floors"][0]), int(a["cadastre_year"][0]), str(a["class"][0])), (2., 1994, "house"))
        self.assertTrue(np.isnan(a["num_floors"][1]) and a["cadastre_year"][1] == 0)
        f = layer([square(lon - .0001, lat - .0001, .0002, .0002)], num_floors=[5.], **{"class": ["school"]})
        a = catastro.join(f, rec)                           # (the map's own stay)
        self.assertEqual((float(a["num_floors"][0]), str(a["class"][0])), (5., "school"))

    def test_web_mercator_answers(self):                    # (the Canaries are asked in it)
        x, y = -16.25 * np.pi / 180 * utm.A, utm.A * np.log(np.tan(np.pi / 4 + np.radians(28.47) / 2))
        got = catastro.to_lonlat(np.array([[x, y]]), 3857)
        self.assertTrue(np.allclose(got, [[-16.25, 28.47]], atol=1e-9))

    def test_where(self):
        cell = lambda la, lo: mapcells.cell_of(la, lo).bounds()
        for la, lo in ((40.42, -3.70), (28.47, -16.25), (39.57, 2.65), (42.88, -8.54)):
            self.assertTrue(catastro.covers(cell(la, lo)), (la, lo))
        for la, lo in ((43.26, -2.93), (42.82, -1.64), (43.32, -1.98), (42.85, -2.67), (38.72, -9.14), (43.6, 1.44)):
            self.assertFalse(catastro.covers(cell(la, lo)), (la, lo))

    def test_a_cell_is_asked_in_small_squares(self):
        part, whole = cadastre()
        asked = []

        class Fetcher:
            def get(self, url, kind="demand", **_):
                asked.append(url)
                body = part if "BUILDINGPART" in url else whole
                if len(asked) == 1:                         # (the first square is full: asked again in four)
                    body = gzip.compress(b"<gml:featureMember></gml:featureMember>" * catastro.MAX_FEATURES)
                return type("R", (), {"body": body})()
        for la, lo, n in ((40.42, -3.70, 12), (28.47, -16.25, 8)):
            asked.clear() if n == 12 else asked.append("")
            with tempfile.TemporaryDirectory() as d, patch.object(catastro, "ON", True):
                src = catastro.Source(d, Fetcher())
                key = mapcells.cell_of(la, lo)
                self.assertEqual(src.load(key, raise_errors=True).n, 3)
                urls = [u for u in asked if u]
                self.assertTrue(src.on_disk(key))
                self.assertEqual(catastro.Source(d, None).cached(key).n, 3)
            self.assertEqual(len(urls), n)
            for u in urls:
                x0, y0, x1, y1 = (float(v) for v in u.split("bbox=")[1].split("&")[0].split(","))
                self.assertTrue(0 < (x1 - x0) * (y1 - y0) < 4e6)
            asked.clear()

    def test_errors_are_not_kept(self):
        with self.assertRaises(IOError):
            catastro._unpack(b"<html><body>Servicio no disponible</body></html>")
        self.assertEqual(catastro._unpack(b"<ows:ExceptionReport><ows:ExceptionText>No se han encontrado objetos"
                                          b"</ows:ExceptionText></ows:ExceptionReport>"), b"")


class DeterminismTest(unittest.TestCase):
    def test_no_float_powers(self):
        """CONTRIBUTING: the same bits on every machine: products, not ** (pow is the platform's)."""
        import re
        for name in ("spainhouses", "spainhouse_mesh", "spaintown", "spaintown_mesh", "traditional", "catastro", "utm"):
            code = re.sub(r"#.*|\"\"\"[\s\S]*?\"\"\"", "", (ROOT / "server" / f"{name}.py").read_text("utf-8"))
            self.assertNotRegex(code, r"[^*]\*\*[^*]", name)



class DataCacheTest(unittest.TestCase):
    """The look's tables: one read a process, bounded, and in every key that can hand out an older build (#1633's
    review: a stale revisit under the same switches served buildings of older tables; a link read past the key)."""

    def setUp(self):
        import spainhouses
        self.sh = spainhouses
        spainhouses.data_bytes.cache_clear()
        spainhouses.signature.cache_clear()
        self.addCleanup(spainhouses.data_bytes.cache_clear)
        self.addCleanup(spainhouses.signature.cache_clear)

    def test_switches_key_follows_the_tables(self):
        import revisit
        from unittest import mock
        keys = []
        for sig in ("tables-a", "tables-b"):
            with mock.patch.object(self.sh, "ON", True), mock.patch.object(self.sh, "signature", lambda s=sig: s), \
                    mock.patch.object(revisit, "_switches", []):
                keys.append((revisit.switches_key(), revisit.plans_switches_key()))
        self.assertNotEqual(keys[0][0], keys[1][0])     # an older generation of other tables is no stand-in
        self.assertEqual(keys[0][1], keys[1][1])        # the road plans do not depend on them
        with mock.patch.object(self.sh, "ON", False), mock.patch.object(revisit, "_switches", []):
            off = revisit.switches_key()
        with mock.patch.object(self.sh, "ON", False), mock.patch.object(self.sh, "signature", lambda: "x"), \
                mock.patch.object(revisit, "_switches", []):
            self.assertEqual(revisit.switches_key(), off)   # off: the key as without the look

    def test_files_are_bounded_and_read_once(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "es_styles.json").write_bytes(b"{}")
            (d / "es_typology.json").write_bytes(b"x" * 200)
            with mock.patch.object(self.sh, "DATA", d), mock.patch.object(self.sh, "MAX_FILE_BYTES", 100):
                self.assertEqual(self.sh.data_bytes("es_styles.json"), b"{}")
                self.assertIsNone(self.sh.data_bytes("es_barrios.json"))            # absent
                with self.assertRaises(ValueError):
                    self.sh.data_bytes("es_typology.json")                          # too big
                with self.assertRaises(ValueError):
                    self.sh.data_bytes("../secrets.json")                           # not one of its files
                (d / "es_styles.json").write_bytes(b"{\"changed\": 1}")
                self.assertEqual(self.sh.data_bytes("es_styles.json"), b"{}")       # the bytes first read stay
                with self.assertRaises(ValueError):
                    self.sh.data_path("es_styles.json")                             # and a reader by path is stopped

    def test_a_link_is_not_read(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "real.json").write_bytes(b"{}")
            try:
                os.symlink(d / "real.json", d / "es_styles.json")
            except (OSError, NotImplementedError):
                self.skipTest("no symbolic links here")
            with mock.patch.object(self.sh, "DATA", d), self.assertRaises(ValueError):
                self.sh.data_bytes("es_styles.json")

class UtmTest(unittest.TestCase):
    def test_round_trip_and_a_known_point(self):
        x, y = utm.from_lonlat([-3.7038], [40.4168], 30)    # (PROJ's EPSG:25830)
        self.assertAlmostEqual(float(x[0]), 440290.458, places=2)
        self.assertAlmostEqual(float(y[0]), 4474257.382, places=2)
        lon, lat = utm.to_lonlat(x, y, 30)
        self.assertAlmostEqual(float(lon[0]), -3.7038, places=10)
        self.assertAlmostEqual(float(lat[0]), 40.4168, places=10)


class CreditsTest(unittest.TestCase):
    """The overlay's credits (credits.FEATURES, through the native host's credited_near calls): the Spanish look and
    the Catastro join named in Spain only, and only with their switch on."""

    def test_the_look_is_credited_in_spain_only(self):
        with patch.object(es, "ON", True):
            self.assertTrue(es.credited_near(None, 41.4553, 2.2090, 1000))      # Santa Coloma de Gramenet
            self.assertFalse(es.credited_near(None, 48.8566, 2.3522, 1000))     # Paris
        with patch.object(es, "ON", False):
            self.assertFalse(es.credited_near(None, 41.4553, 2.2090, 1000))

    def test_the_catastro_is_credited_with_its_switch_alone(self):
        with patch.object(es, "ON", False):
            with patch.object(catastro, "ON", True):
                self.assertTrue(catastro.credited_near(None, 40.4168, -3.7038, 1000))   # Madrid
                self.assertFalse(catastro.credited_near(None, 38.7223, -9.1393, 1000))  # Lisbon
            with patch.object(catastro, "ON", False):
                self.assertFalse(catastro.credited_near(None, 40.4168, -3.7038, 1000))

    def test_the_ids_have_their_credit(self):
        import credits
        for k in ("bld:spain-es", "bld:catastro-es"):
            self.assertIn(k, credits.FEATURES)
            self.assertIn(k, credits.LONG)


class RampExcessTest(unittest.TestCase):
    """grading.RAMP_EXCESS "es": the ramps by a junction's excess only in Spain's cells, with the Spanish look on."""

    def test_spain_only(self):
        import grading
        import mapcells as mc
        p = grading._Planner.__new__(grading._Planner)
        here, there = mc.cell_of(41.4580, 2.2097), mc.cell_of(48.8566, 2.3522)     # Santa Coloma, Paris
        with patch.object(grading, "RAMP_EXCESS", "es"):
            with patch.object(es, "ON", True):
                self.assertTrue(p._ramp_excess(here))
                self.assertFalse(p._ramp_excess(there))
            with patch.object(es, "ON", False):
                self.assertFalse(p._ramp_excess(here))
        with patch.object(grading, "RAMP_EXCESS", "off"), patch.object(es, "ON", True):
            self.assertFalse(p._ramp_excess(here))


if __name__ == "__main__":
    unittest.main()
