"""Indian house models: border gate, per-house decisions, real opaque meshes, LODs, slots and assets."""
import os
os.environ.setdefault("BNE_REGIONAL_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "regional"))
import importlib.util
import json
from pathlib import Path
import pickle
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "tools"), str(Path(__file__).parent)]
import buildings as b
import cdae
import countrybounds
import fast
import geodesy
import indiahouses as ih
import roads
import build_india_houses as assets
import mod_textures_dds
import test_france_houses as fr_tests

DELHI = (28.6, 77.2)        # inside India in the bundled test border bands
LAHORE = (31.55, 74.34)
PARIS = (48.77, 7.85)
rect = fr_tests.rect


def same_spec(test, old, new):
    for field in b.Spec.__slots__:
        a, c = getattr(old, field), getattr(new, field)
        if isinstance(a, np.ndarray):
            np.testing.assert_array_equal(a, c)
        else:
            test.assertEqual(a, c, field)
    for a, c in zip(b.build([(old, 0, 0)]), b.build([(new, 0, 0)])):
        np.testing.assert_array_equal(a, c)


class Fixed:
    def __init__(self, code):
        self.code = code

    def at(self, lat, lon):
        return self.code


class HouseTest(unittest.TestCase):
    def plan(self, loc=DELHI, **attrs):
        return b.plan(rect(), {"class": "house", "num_floors": 2, "seed_id": "h-1", **attrs}, lat=loc[0], lon=loc[1])

    def test_indian_house_gets_a_model_with_all_decisions(self):
        s = self.plan()
        self.assertTrue(s.in_house)
        self.assertEqual(s.roof, "flat")
        self.assertEqual(s.floors, 2)
        for key in ("kind", "wall", "floors", "parapet", "mumty", "tank", "balcony", "chhajja", "grills", "stubs",
                    "shop", "shared"):
            self.assertIn(key, s.in_house)
        self.assertTrue(s.in_house["wall"].startswith("bne_in_house_"))
        self.assertAlmostEqual(s.height, ih.PLINTH_M + 2 * s.floor_h)

    def test_other_countries_and_flag_off_keep_the_stock_spec_and_mesh(self):
        for loc, code in ((LAHORE, "PK"), (PARIS, "FR"), ((27.7, 85.3), "NP"), ((23.8, 90.4), "BD")):
            with self.subTest(loc=loc), patch.object(countrybounds, "bundled", lambda code=code: Fixed(code)):
                new = self.plan(loc)
                self.assertIsNone(new.in_house)
                with patch.object(ih, "ON", False):
                    old = self.plan(loc)
                same_spec(self, old, new)
        self.assertIsNone(self.plan(LAHORE).in_house)       # (no border data there in the fixture: unknown is no)
        with patch.object(ih, "ON", False):
            old = self.plan()
        self.assertIsNone(old.in_house)
        new = self.plan()
        self.assertTrue(new.in_house)
        self.assertNotEqual(len(b.build([(old, 0, 0)])[0]), len(b.build([(new, 0, 0)])[0]))

    def test_box_rejects_before_any_border_lookup(self):
        with patch.object(countrybounds, "bundled", side_effect=AssertionError("looked up")):
            self.assertIsNone(self.plan(PARIS).in_house)
            self.assertFalse(ih.in_india(float("nan"), 77.))

    def test_non_houses_keep_upstream(self):
        cases = ({"class": "school"}, {"class": "hospital"}, {"name": "Shiv Mandir"}, {"building_height": 12.},
                 {"min_height": 3.}, {"roof_shape": "gabled"}, {"facade_material": "glass"}, {"num_floors": 7},
                 {"height": 30.}, {"height": .5}, {"class": "industrial"})
        for attrs in cases:
            with self.subTest(attrs=attrs):
                self.assertIsNone(self.plan(**attrs).in_house)
        big = b.plan(rect(w=40, d=30), {"class": "house"}, lat=DELHI[0], lon=DELHI[1])
        self.assertIsNone(big.in_house)
        self.assertTrue(self.plan(**{"class": ""}).in_house["inferred"])
        self.assertTrue(self.plan(**{"class": "retail"}).in_house["shop"])

    def test_mapped_tags_win(self):
        s = self.plan(height=12., facade_material="brick", facade_color="#c0b0a0", num_floors=None)
        self.assertEqual(s.in_house["kind"], "brick")
        np.testing.assert_allclose(b.LOOKS[s.facade][1], np.array([192, 176, 160]) / 255., atol=1e-3)
        self.assertAlmostEqual(s.height + ih.PARAPET_M, 12., delta=.01)
        self.assertEqual(self.plan(num_floors=4).floors, 4)
        self.assertEqual(self.plan(facade_material="concrete").in_house["kind"], "cement")

    def test_deterministic_and_varied(self):
        a = [self.plan(seed_id=str(i)) for i in range(150)]
        c = [self.plan(seed_id=str(i)) for i in range(150)]
        self.assertEqual([x.in_house for x in a], [x.in_house for x in c])
        self.assertEqual(pickle.loads(pickle.dumps(a[3])).in_house, a[3].in_house)
        self.assertTrue({"plaster", "cement", "brick"} <= {x.in_house["kind"] for x in a})
        self.assertGreater(len({x.facade for x in a}), 8)
        self.assertTrue(any(x.in_house["mumty"] for x in a) and any(x.in_house["tank"] for x in a))
        self.assertTrue(any(x.in_house["balcony"] for x in a) and any(x.in_house["stubs"] for x in a))
        np.testing.assert_array_equal(b.build([(a[5], 0, 0)])[0], b.build([(c[5], 0, 0)])[0])

    def test_neighbours_make_shared_sides_without_windows(self):
        free = b.plan(rect(), {"class": "house", "seed_id": "n"}, 0, DELHI[0], DELHI[1])
        row = b.plan(rect(), {"class": "house", "seed_id": "n"}, 2, DELHI[0], DELHI[1])
        self.assertEqual(free.in_house["shared"], ())
        self.assertEqual(row.in_house["shared"], ("L", "R"))
        self.assertLess(len(b.build([(row, 0, 0)])[0]), len(b.build([(free, 0, 0)])[0]))

    def variants(self):
        found = {}
        for i in range(400):
            for kls in ("house", "retail"):
                s = b.plan(rect(w=7 + i % 6, d=8 + i % 5), {"class": kls, "seed_id": str(i)}, i % 3, DELHI[0], DELHI[1])
                st = s.in_house
                key = (st["kind"], s.floors, st["shop"], bool(st["mumty"]), (st["tank"] or ("none",))[0],
                       bool(st["balcony"]), bool(st["shared"]), st["stubs"])
                found.setdefault(key, s)
        return list(found.values())

    def test_every_variant_exports_opaque_geometry_and_reduced_lods(self):
        specs = self.variants()
        self.assertGreater(len(specs), 30)
        material = json.loads((assets.OUT / "main.materials.json").read_text())
        for s in specs:
            s.door = (0, 3.0)
            with self.subTest(floors=s.floors, kind=s.in_house["kind"]):
                high, low = b.build([(s, -1., 0.)]), b.build([(s, -1., 0.)], lite=True)
                self.assertGreater(len(high[2]), len(low[2]) * 2)
                self.assertLess(len(high[0]), 12000)
                self.assertTrue(np.isfinite(high[0]).all() and np.isfinite(low[0]).all())
                for P, T in ((high[0], high[2]), (low[0], low[2])):
                    cross = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
                    self.assertTrue((np.linalg.norm(cross, axis=1) > 1e-9).all())
                self.assertLess(high[3].max(), len(high[4]))
                self.assertGreater(high[0][:, 2].max(), s.height + .8)
                names = {high[4][k] for k in set(high[3].tolist())}
                self.assertTrue(names and all(n.startswith("bne_in_house_") for n in names), names)
                self.assertTrue(all(not material[n]["translucent"] for n in names))

    @patch("shells.close", lambda P, T, TM=None, per_vertex=(), **k: (P, T, TM, list(per_vertex)))
    def test_collision_mesh_is_solid_and_wound(self):
        for s in self.variants()[:12]:
            out = b.collision_mesh([(s, 0., 0.)])
            p, t = out[0], out[2]
            normal = np.cross(p[t[:, 1]] - p[t[:, 0]], p[t[:, 2]] - p[t[:, 0]])
            self.assertTrue((np.linalg.norm(normal, axis=1) > 1e-9).all())
            self.assertTrue((normal[np.abs(normal[:, 2]) > 1e-9, 2] > 0).all())
            self.assertLess(len(p), 400)

    def test_dense_house_tile_keeps_all_buildings_within_native_mesh_slots(self):
        items = [(self.plan(seed_id=str(i)), 0., 0.) for i in range(150)]
        for i, (spec, _, _) in enumerate(items):
            spec.ring += [i * 20., 0.]
        parts = b.build_parts(items, with_lod=True)
        self.assertLessEqual(len(parts), roads.BLD_PARTS_MAX)
        self.assertTrue(all(len(p[0]) <= b.MAX_MESH_VERTS for p in parts))
        points = np.concatenate([p[0] for p in parts])
        for i in range(150):
            self.assertTrue(np.any((np.abs(points[:, 0] - i * 20.) < .01) & (points[:, 2] > 1.)))

    def test_native_cdae_contains_model_and_coarse_lod(self):
        parts = b.build_parts([(self.plan(), 0., 0.)], with_lod=True)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "house.cdae"
            b.write(str(path), parts[0])
            shape = cdae.read(path)
            self.assertGreaterEqual(len(shape["meshes"]), 2)
            self.assertTrue(any(m["name"].startswith("bne_in_house_") for m in shape["materials"]))

    def test_each_building_uses_its_own_position_not_the_tile_centre(self):
        frame = geodesy.EnuFrame(*DELHI)
        records = []
        for name, lon in (("west", 77.12), ("east", 77.28)):
            x, y, _ = frame.geodetic_to_enu(DELHI[0], lon, 0.)
            records.append((name, rect(float(x), float(y)), {"class": "house", "num_floors": 2}))
        f = fr_tests.features(frame, "buildings", records)
        stub = Fixed(None)
        stub.at = lambda lat, lon: "IN" if lon >= 77.2 else "PK"
        with patch.object(countrybounds, "bundled", lambda: stub):
            items = b.tile_buildings(frame, -20000., -20000., 20000., 20000., [f],
                                     lambda la, lo: np.full(np.shape(la), 200.), structures=({}, []))
        self.assertEqual(len(items), 2)
        self.assertEqual(sorted(bool(s.in_house) for s, _, _ in items), [False, True])
        east = next(s for s, _, _ in items if s.in_house)
        self.assertGreater(east.ring[:, 0].mean(), 0.)

    def test_original_textures_and_material_registration_are_reproducible(self):
        with tempfile.TemporaryDirectory() as td:
            assets.build(td)
            names = {p.name for p in Path(td).iterdir()}
            self.assertEqual(mod_textures_dds.shipped_names(assets.OUT), {mod_textures_dds.shipped(n) for n in names})
            for name in names:
                with self.subTest(asset=name):
                    if name.endswith(".png"):
                        self.assertGreater(mod_textures_dds.texture_psnr(Path(td) / name,
                                                                         assets.OUT / mod_textures_dds.shipped(name)), 40.0)
                    else:
                        self.assertEqual(json.loads((assets.OUT / name).read_text()),
                                         mod_textures_dds.shipped(json.loads((Path(td) / name).read_text())))
        material = json.loads((assets.OUT / "main.materials.json").read_text())
        self.assertEqual(set(material), set(ih.MATERIALS))
        lua = ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth"
        self.assertIn("in_houses/main.materials.json", (lua / "roads.lua").read_text())

    def test_tinted_materials_resolve_without_the_process_dictionary(self):
        s = self.plan()
        expected = b.build([(s, 0., 0.)])[5]
        dynamic = {k: v for k, v in b.LOOKS.items() if k.startswith("bne_in_house_")}
        for k in dynamic:
            del b.LOOKS[k]
        try:
            np.testing.assert_array_equal(b.build([(s, 0., 0.)])[5], expected)
        finally:
            b.LOOKS.update(dynamic)


class ReviewFixesTest(unittest.TestCase):
    def plan(self, ring=None, **attrs):
        return b.plan(rect() if ring is None else ring, {"class": "house", "seed_id": "r", **attrs}, 0, DELHI[0], DELHI[1])

    def test_roof_stand_never_overlaps_the_mumty(self):
        import francehouse_mesh as fm
        checked = 0
        for w in (4.5, 5, 5.5, 6, 7, 8, 10, 12):
            for d in (4, 4.5, 5, 5.5, 6, 7, 9, 12):
                for seed in range(40):
                    s = self.plan(rect(w=w, d=d), seed_id=str(seed))
                    st = s.in_house
                    if not st or not st["mumty"] or not st["tank"] or st["tank"][0] != "stand":
                        continue
                    _, _, hl, hw = fm.model_box(s.ring)
                    mx, my = st["mumty"][0] * (hl - 2.35), st["mumty"][1] * (hw - 2.2)
                    tx, ty = st["tank"][1] * (hl - 1.7), st["tank"][2] * (hw - 1.7)
                    checked += 1
                    self.assertTrue(abs(mx - tx) >= 1.5 + .72 or abs(my - ty) >= 1.35 + .72, (w, d, seed))
        self.assertGreater(checked, 50)

    def test_no_driveway_for_indian_houses(self):
        for on in (True, False):
            with patch.object(ih, "ON", on):
                s = self.plan(rect(w=12, d=9))
            s.shop = False
            drives = []
            lines = [(np.array([[-20., -8.], [30., -8.]]), 3.5, "residential", False)]
            b.doors([(s, 0., 0.)], lines, 0., 0., drives=drives)
            self.assertIsNotNone(s.door)
            if on:
                self.assertTrue(s.in_house)
                self.assertEqual(drives, [])

    def test_shared_walls_come_from_the_neighbours_geometry(self):
        mine = rect()
        east = rect(x=12.2, w=10)
        self.assertEqual(ih.touched_edges(mine, [east]), (1,))
        self.assertEqual(ih.touched_edges(mine, [rect(x=40)]), ())
        frame = geodesy.EnuFrame(*DELHI)
        recs = [("a", rect(0, 0), {"class": "house", "num_floors": 2}), ("b", rect(12.2, 0, w=10), {"class": "house", "num_floors": 2})]
        f = fr_tests.features(frame, "buildings", recs)
        items = b.tile_buildings(frame, -200., -200., 200., 200., [f], lambda la, lo: np.full(np.shape(la), 200.),
                                 structures=({}, []))
        edges = sorted(s.in_house["shared_edges"] for s, _, _ in items if s.in_house)
        self.assertEqual(len(edges), 2)
        self.assertTrue(all(len(e) == 1 for e in edges), edges)

    def test_front_is_a_wall_no_neighbour_touches(self):
        s = self.plan(rect(w=14, d=8))
        s.in_house["shared_edges"] = (0,)            # the long south wall is the party wall
        s.in_house["shared"] = ("L", "R")
        s.door = None
        P = b.build([(s, 0., 0.)])[0]
        # (the door's leaf stands on the front: the long north wall, y = 8)
        self.assertTrue(np.any(np.abs(P[:, 1] - 8.) < .2))
        self.assertGreater(len(P), 100)

    def test_lite_windows_keep_off_the_default_door(self):
        s = self.plan(rect(w=9, d=9))
        s.door = None
        low = b.build([(s, 0., 0.)], lite=True)
        high = b.build([(s, 0., 0.)])
        self.assertGreater(len(high[0]), len(low[0]))

    def test_holes_and_big_untyped_footprints_are_not_houses(self):
        self.assertIsNone(self.plan(_holes=[[(1, 1), (2, 1), (2, 2)]]).in_house)
        big = rect(w=20, d=15)
        self.assertIsNone(self.plan(big, **{"class": ""}).in_house)
        self.assertTrue(self.plan(big, **{"class": "house"}).in_house)

    def test_mapped_height_fits_floors_and_total(self):
        for height, floors in ((7., None), (7., 5), (7., 1), (10., 3), (4., 1), (15., 2), (18., 4)):
            s = self.plan(height=height, **({} if floors is None else {"num_floors": floors}))
            st = s.in_house
            self.assertAlmostEqual(s.height + st["parapet"], height, 5)
            self.assertLessEqual(s.height + st["parapet"], height + .5)
            self.assertTrue(2.4 <= s.floor_h <= 3.6, (height, floors, s.floor_h))
        self.assertEqual(self.plan(height=10., num_floors=3).floors, 3)

    def test_ml_height_is_not_a_houses_height_but_a_mapped_one_is(self):
        ml = {"class": "", "height": 25., "height_src": "Google Open Buildings", "num_floors": None}
        narrow = rect(w=6., d=9.)
        s = self.plan(narrow, **ml)
        self.assertTrue(s.in_house)
        self.assertLessEqual(s.floors, ih.HOUSE_FLOORS)
        self.assertLessEqual(s.height, ih.SLENDER_K * 6. + .01)
        for seed in range(30):      # (any footprint and seed: at most four storeys, and none on a sliver over 2.2 widths)
            t = self.plan(rect(w=4., d=7.), seed_id="s%d" % seed, **ml)
            self.assertLessEqual(t.floors, 2)
        # a guessed count on a small untyped footprint is capped too, house or stock
        for seed in range(30):
            u = self.plan(rect(w=3., d=7.), seed_id="u%d" % seed, **{"class": "", "num_floors": None})
            self.assertLessEqual(u.height, ih.SLENDER_K * 3. + 1.)
        # the same in France: the stock spec, the ML height still its height
        with patch.object(countrybounds, "bundled", lambda: Fixed("FR")):
            fr = lambda: b.plan(narrow, {"class": "", "seed_id": "r", **{k: v for k, v in ml.items() if k != "class"}}, 0,
                                PARIS[0], PARIS[1])
            new = fr()
            with patch.object(ih, "ON", False):
                old = fr()
        self.assertIsNone(new.in_house)
        same_spec(self, old, new)
        # an OSM height is kept as mapped, however slender
        m = self.plan(narrow, height=15., height_src="OpenStreetMap", num_floors=None)
        self.assertTrue(m.in_house)
        self.assertAlmostEqual(m.height + m.in_house["parapet"], 15., 5)

    def test_stubs_stay_off_the_parapet_face(self):
        import indiahouse_mesh as im
        ring = rect(w=6, d=6)
        m = b.Mesh()
        st = {"rust": b.custom_look("bne_in_house_grill", (.3, .2, .1)), "concrete": b.custom_look("bne_in_house_concrete", (.6, .6, .6))}
        mats = b._Looks("s")
        im.stubs(m, ring, 3., mats, st)
        P = np.asarray(m.arrays()[0])
        inner = np.minimum(np.minimum(P[:, 0], 6 - P[:, 0]), np.minimum(P[:, 1], 6 - P[:, 1]))
        self.assertGreater(inner.min(), .2 + .02)

    def test_vertex_budget_of_a_three_floor_house(self):
        hi, lo = [], []
        for i in range(40):
            s = self.plan(rect(w=12, d=10), seed_id=str(i), num_floors=3)
            s.door = (0, 3.6)
            hi.append(len(b.build([(s, 0., 0.)])[0]))
            lo.append(len(b.build([(s, 0., 0.)], lite=True)[0]))
        self.assertLessEqual(np.mean(hi), 1500)
        self.assertLess(np.mean(lo), 400)


class FamilyTest(unittest.TestCase):
    TOWN = (27.88, 79.91)                   # Shahjahanpur: a small town in the gazetteer

    def sample(self, loc, n=240, w=15, d=13):
        with patch.object(countrybounds, "bundled", lambda: Fixed("IN")):
            return [b.plan(rect(w=w, d=d), {"class": "house", "seed_id": str(i), "num_floors": 3}, 0, loc[0], loc[1])
                    for i in range(n)]

    def test_every_family_builds_with_lods_and_collision(self):
        seen = {}
        for s in self.sample(DELHI, 300) + self.sample(self.TOWN, 300):
            seen.setdefault(s.in_house["family"], []).append(s)
        self.assertEqual(set(seen), {"plain", "decorated", "kothi", "modern"})
        for fam, specs in sorted(seen.items()):
            hi_all = []
            for s in specs[:12]:
                s.door = (0, 4.0) if s.in_house["family"] != "kothi" else (0, 7.5)
                with self.subTest(family=fam):
                    high, low = b.build([(s, 0., 0.)]), b.build([(s, 0., 0.)], lite=True)
                    coll = b.collision_mesh([(s, 0., 0.)])
                    self.assertGreater(len(high[2]), len(low[2]) * 2)
                    self.assertTrue(np.isfinite(high[0]).all() and len(coll[0]) < 400)
                    cross = np.cross(high[0][high[2][:, 1]] - high[0][high[2][:, 0]],
                                     high[0][high[2][:, 2]] - high[0][high[2][:, 0]])
                    self.assertTrue((np.linalg.norm(cross, axis=1) > 1e-9).all())
                    names = {high[4][k] for k in set(high[3].tolist())}
                    self.assertTrue(all(n.startswith("bne_in_house_") for n in names), names)
                    hi_all.append(len(high[0]))
                    again = b.build([(s, 0., 0.)])
                    np.testing.assert_array_equal(high[0], again[0])
            self.assertLess(np.mean(hi_all), 2400, fam)

    def test_family_weights_shift_with_the_tier(self):
        metro, town = self.sample(DELHI), self.sample(self.TOWN)
        self.assertEqual({s.in_house["tier"] for s in metro}, {"metro"})
        self.assertEqual({s.in_house["tier"] for s in town}, {"town"})
        share = lambda specs, fam: sum(s.in_house["family"] == fam for s in specs) / len(specs)
        self.assertGreater(share(metro, "modern"), share(town, "modern") + .1)
        self.assertGreater(share(town, "decorated"), share(metro, "decorated") + .1)
        self.assertGreater(share(town, "decorated"), .45)
        self.assertGreater(share(metro, "kothi"), .03)

    def test_tier_of_known_places(self):
        prof = ih.REGIONS["indo_gangetic"]
        for name, (la, lo), tier in (("Delhi", (28.61, 77.21), "metro"), ("Gurgaon", (28.4595, 77.0266), "metro"),
                                     ("Lucknow", (26.8467, 80.9462), "metro"), ("Kanpur", (26.4499, 80.3319), "metro"),
                                     ("Mysuru", (12.2958, 76.6394), "metro"), ("Bareilly", (28.367, 79.4304), "town"),
                                     ("Shahjahanpur", (27.88, 79.91), "town"), ("Shillong", (25.5788, 91.8933), "town"),
                                     ("village 13 km from Lucknow", (26.8467 + 13 / 111.2, 80.9462), "town")):
            with self.subTest(place=name):
                self.assertEqual(ih.tier_of(la, lo, prof), tier)

    def test_region_table_is_complete_and_chosen_in_one_place(self):
        keys = set(ih.REGIONS["indo_gangetic"])
        self.assertTrue(ih.REGIONS)
        for name, prof in ih.REGIONS.items():
            with self.subTest(region=name):
                self.assertEqual(set(prof), keys)
                for tier in ("town", "metro"):
                    self.assertEqual({f for f, _ in prof["families"][tier]}, {"plain", "decorated", "kothi", "modern"})
                self.assertEqual(prof["roofs"][0][0], "flat")
        self.assertEqual(ih.region_of(*DELHI), "indo_gangetic")
        self.assertEqual(ih.region_of(8.5, 77.0), "indo_gangetic")
        src = (ROOT / "server/indiahouses.py").read_text()
        self.assertEqual(src.count('"indo_gangetic"'), 2)           # (its REGIONS key and region_of's return)

    def street(self, gap_to_road, others=(), angle=0., ground=None, near=None, seed="yard"):
        """A 14 x 12 m house whose front wall is gap_to_road m from the road's edge (a 7 m wide road, turned by angle
        degrees about the wall's middle), others: rects of other buildings."""
        spec = b.plan(rect(x=0, y=0, w=14, d=12), {"class": "house", "seed_id": seed, "num_floors": 2}, 0, DELHI[0], DELHI[1])
        spec.in_house["family"] = "plain"
        spec.shop = False
        spec.in_house["shop"] = False
        c, sn = np.cos(np.radians(angle)), np.sin(np.radians(angle))
        mid = np.array([7., -3.5 - gap_to_road])
        pts = np.array([[-40., 0.], [40., 0.]])
        pts = mid + np.column_stack((pts[:, 0] * c - pts[:, 1] * sn, pts[:, 0] * sn + pts[:, 1] * c))
        items = [(spec, 0., 0.)] + [(b.plan(r, {"class": "house", "seed_id": f"o{i}"}, 0, DELHI[0], DELHI[1]), 0., 0.)
                                    for i, r in enumerate(others)]
        rows = b.doors(items, [(pts, 3.5, "residential", True)], 0., 0., ground=ground, near=near)
        return spec, rows, pts

    def test_setback_house_gets_a_yard_and_a_house_on_the_road_line_does_not(self):
        back, rows, _ = self.street(9.)
        near, rows2, _ = self.street(1.5)
        self.assertGreater(back.in_house.get("yard", 0), 4.)
        trees = [r for r in rows if r[0] == "deciduous"]
        self.assertTrue(1 <= len(trees) <= 3)
        self.assertFalse(any(r[0] == "deciduous" for r in rows2))
        self.assertIsNone(near.in_house.get("yard"))
        self.assertGreater(len(b.build([(back, 0., 0.)])[0]), len(b.build([(near, 0., 0.)])[0]))
        for r in trees:             # (between the wall and the road, clear of the door's path)
            self.assertTrue(-9. - 3.5 < r[2] < 0.)
            self.assertGreater(abs(r[1] - back.door[1]), 1.5)

    def test_yard_keeps_clear_of_other_buildings(self):
        blocker = rect(x=-1., y=-7., w=9., d=3.)                    # in the yard of the 12 m wide gap
        spec, rows, _ = self.street(12., others=[blocker])
        depth = spec.in_house.get("yard")
        self.assertTrue(depth is None or depth <= 5.5, depth)
        for r in rows:
            if r[0] == "deciduous":
                x, y = r[1], r[2]
                self.assertFalse(-1. - 1.5 < x < 8. + 1.5 and -7. - 1.5 < y < -4. + 1.5, (x, y))
        tight, rows2, _ = self.street(12., others=[rect(x=-3., y=-3.5, w=20., d=2.)])   # no 3 m of clear depth
        self.assertIsNone(tight.in_house.get("yard"))
        self.assertFalse(any(r[0] == "deciduous" for r in rows2))

    def test_yard_stays_off_a_slanted_road(self):
        for angle in (-15., 15.):
            spec, rows, pts = self.street(9., angle=angle)
            depth = spec.in_house.get("yard")
            self.assertIsNotNone(depth)
            e = spec.door[0]
            ring = b.drawn_ring(spec)
            a, bb = ring[e], ring[(e + 1) % len(ring)]
            length = float(np.hypot(*(bb - a)))
            d = (bb - a) / length
            out = np.array([d[1], -d[0]])
            n = (pts[1] - pts[0]) / np.hypot(*(pts[1] - pts[0]))
            for s_ in (-.8, length + .8):
                for t in (depth, depth + .3):
                    p = a + d * s_ + out * t
                    dist = abs(float(n[0] * (p - pts[0])[1] - n[1] * (p - pts[0])[0]))
                    self.assertGreater(dist - 3.5, .4, (angle, s_, t, dist))

    def test_yard_on_sloping_ground_has_no_lawn_but_trees_on_their_own_ground(self):
        flat, rows, _ = self.street(9., ground=lambda xs, ys: np.zeros(len(xs)))
        self.assertGreater(flat.in_house.get("yard", 0), 4.)
        hill, rows2, _ = self.street(9., ground=lambda xs, ys: np.asarray(ys, float) * .2)
        self.assertIsNone(hill.in_house.get("yard"))
        trees = [r for r in rows2 if r[0] == "deciduous"]
        self.assertTrue(trees)
        for r in trees:
            self.assertAlmostEqual(r[3], r[2] * .2, 2)

    def test_lawn_and_path_follow_uneven_ground(self):
        """Ground that bulges up to 9 cm between the house and the road (the corners level): the flat slab at 3 cm lay
        under it. Clipped by a wall or not, lawn and path stay over the ground and under the door's sill."""
        bulge = lambda xs, ys: .09 * np.sin(np.clip(-np.asarray(ys, float) / 8., 0., 1.) * np.pi)
        spec, _, _ = self.street(9., ground=bulge)
        st = spec.in_house
        self.assertEqual(st["yard"], 8.)
        self.assertIn("yard_z", st)
        level, _, _ = self.street(9., ground=lambda xs, ys: np.zeros(len(xs)))
        self.assertNotIn("yard_z", level.in_house)          # (level ground: the flat slab)
        none, _, _ = self.street(9.)
        self.assertNotIn("yard_z", none.in_house)
        np.testing.assert_array_equal(b.build([(level, 0., 0.)])[0], b.build([(none, 0., 0.)])[0])

        def lawn(depth):
            """The yard's own vertices."""
            st["yard"] = depth
            import indiahouse_mesh as im
            got, real = [], im.face
            with patch.object(im, "face", lambda m, pts, mat, *a: (got.append((mat, np.array(pts))), real(m, pts, mat, *a))):
                P = b.build([(spec, 0., 0.)])
            mats = {}
            for mat, pts in got:
                if len(pts) == 4 and pts[:, 1].max() < -.3 and np.ptp(pts[:, 2]) < .1 and np.ptp(pts[:, 1]) > .3 \
                        and np.ptp(pts[:, 0]) > .3 and pts[:, 2].max() < .4:
                    mats.setdefault(mat, []).append(pts)
            return P, mats
        for depth in (8., 5.5):
            _, mats = lawn(depth)
            self.assertEqual(len(mats), 2, "a lawn and a path")
            P = np.concatenate([p for q in mats.values() for p in q])
            self.assertAlmostEqual(float(P[:, 1].min()), -depth, 6)
            self.assertAlmostEqual(float(P[:, 1].max()), -.35, 6)
            for quad in (q for m in mats.values() for q in m):      # (the corners and the middle, over the ground)
                for p in (*quad, quad.mean(0)):
                    self.assertGreater(p[2], float(bulge(0., p[1])) + .015)
                    self.assertLess(p[2], float(bulge(0., p[1])) + .09)
            self.assertLess(float(P[:, 2].max()), st["plinth_h"] - .04)
            self.assertAlmostEqual(sum(float(np.ptp(q[:, 0]) * np.ptp(q[:, 1])) for m in mats.values() for q in m),
                                   14. * (depth - .35), 5)          # (one layer, the front's width, no hole)
            self.assertLessEqual(len(P), 4 * 8 * 6)

    def test_gate_pillars_stand_on_the_ground(self):
        spec, _, _ = self.street(9., ground=lambda xs, ys: np.asarray(ys, float) * .01)    # (8 cm down at the gate)
        self.assertIn("yard_z", spec.in_house)
        z = b.build([(spec, 0., 0.)])[0][:, 2]
        self.assertTrue(np.any(np.abs(z - (1.68 - .08)) < 1e-3))
        self.assertFalse(np.any(np.abs(z - 1.68) < 1e-3))
        spec.in_house["walled"] = True
        z = b.build([(spec, 0., 0.)])[0][:, 2]
        self.assertFalse(np.any(np.abs(z - (1.68 - .08)) < 1e-3))

    def yard_mesh(self, spec):
        """(the mesh, the lawn's vertices, the vertices a gate pillar owns) of the house drawn at ground 0: the lawn is
        the quad at .03 m, the pillars the boxes with the stone cap's top at 1.68 m."""
        P = b.build([(spec, 0., 0.)])
        return P, P[0][np.abs(P[0][:, 2] - .03) < 1e-6], P[0][np.abs(P[0][:, 2] - 1.68) < 1e-6]

    def test_walled_yard_has_no_gate_pillars_and_the_lawn_ends_at_the_clipped_depth(self):
        spec, _, _ = self.street(9.)
        st = spec.in_house
        self.assertEqual(st["yard"], 8.)
        P1, lawn1, caps1 = self.yard_mesh(spec)
        self.assertAlmostEqual(float(lawn1[:, 1].min()), -8., 3)
        self.assertTrue(len(caps1) and np.all(np.abs(caps1[:, 1] + 8.) < .3))      # (the pillars stand at the yard's end)
        st["walled"] = False
        np.testing.assert_array_equal(P1[0], self.yard_mesh(spec)[0][0])     # (unwalled: as before, bit for bit)
        st["walled"], st["yard"] = True, 5.5                    # (indiascenery's wall stands 5.5 m out: the clipped yard)
        P2, lawn2, caps2 = self.yard_mesh(spec)
        self.assertEqual(len(caps2), 0)
        self.assertAlmostEqual(float(lawn2[:, 1].min()), -5.5, 3)
        self.assertGreater(len(lawn2), 3)
        have = {tuple(np.round(p, 4)) for p in P1[0]}
        gone = have - {tuple(np.round(p, 4)) for p in P2[0]}
        self.assertTrue(gone)
        self.assertLess(len(P2[0]), len(P1[0]))
        del st["yard"]                                          # (a yard the wall left under 1 m: none, no lawn at all)
        self.assertEqual(len(self.yard_mesh(spec)[1]), 0)

    def test_yard_trees_keep_3_m_from_the_roads_edge(self):
        seen = 0
        for gap in (6., 6.5, 7., 9., 12., 20.):
            for seed in range(25):
                spec, rows, _ = self.street(gap, seed=f"t{seed}")
                trees = tuple(r for r in rows if r[0] == "deciduous")
                self.assertEqual(spec.in_house.get("trees", ()), trees)     # (kept for indiascenery's wall to take back)
                for r in rows:
                    if r[0] == "deciduous":
                        seen += 1
                        self.assertGreaterEqual(r[2], -(gap - ih.TREE_ROAD_M) - 1e-6, (gap, seed, r))
        self.assertGreater(seen, 100)
        rows = ih.add_yard(self.street(9.)[0], np.array([0., 0.]), np.array([1., 0.]), np.array([0., -1.]), 14., 3., 8., 0.)
        self.assertTrue(rows)
        self.assertEqual(ih.add_yard(self.street(9.)[0], np.array([0., 0.]), np.array([1., 0.]), np.array([0., -1.]), 14., 3.,
                                     8., 0., gap=3.5), [])      # (a wall 3.5 m from the road: no room for a trunk)

    @unittest.skipUnless(importlib.util.find_spec("indiascenery"), "India scenery (PR #1803) is not merged yet")
    def test_compound_wall_stands_clear_of_the_lawn_and_takes_the_pillars(self):
        import fences
        import indiascenery
        for gap in (6.5, 8., 9.):
            spec, _, pts = self.street(gap)
            st = spec.in_house
            self.assertEqual(st["yard"], gap - 1.)
            _, _, caps = self.yard_mesh(spec)
            self.assertTrue(len(caps))                                   # (no wall yet: the yard has its pillars)
            line = np.column_stack((pts, np.zeros(len(pts))))
            streets = [("street", roads.Spec(7., "paved", True, "residential"), line, 7.78)]
            ring = b.drawn_ring(spec)
            with patch("furniture._h01", return_value=.3):             # (no plot left open: PLOT_SKIP)
                walls = fences.indian_rows(geodesy.EnuFrame(*DELHI), [(spec, ring)], [ring], [], streets, [], [], [],
                                           lambda x, y: np.zeros(len(x)))
            wall_y = -gap + indiascenery.FRONT_SETBACK_M                  # (the front line's centre; the house faces -y)
            self.assertTrue([r for r in walls if abs(r[2] - wall_y) < 1e-6], gap)
            inner = wall_y + indiascenery.WALL_HALF_M + indiascenery.YARD_GAP_M
            self.assertTrue(st.get("walled"), gap)
            P, lawn, caps = self.yard_mesh(spec)
            self.assertEqual(len(caps), 0, gap)                          # (the wall has its own gate)
            self.assertGreater(len(lawn), 3)
            self.assertGreaterEqual(float(lawn[:, 1].min()), inner - 1e-6, gap)
            path = P[0][np.abs(P[0][:, 2] - .05) < 1e-6]
            self.assertGreaterEqual(float(path[:, 1].min()), inner - 1e-6, gap)

    @unittest.skipUnless(importlib.util.find_spec("indiascenery"), "India scenery (PR #1803) is not merged yet")
    def test_a_wall_behind_a_wide_footway_takes_back_the_trees_on_its_street_side(self):
        import fences
        import indiascenery
        taken = 0
        for seed in range(25):
            spec, rows, pts = self.street(9., seed=f"t{seed}")
            streets = [("street", roads.Spec(7., "paved", True, "residential"), np.column_stack((pts, np.zeros(len(pts)))), 7.78)]
            walk = {"pts": np.array([[-40., -7.5, 0.], [40., -7.5, 0.]]), "side": 1, "caps": (True, True), "ramps": [], "w": 3.}
            ring = b.drawn_ring(spec)
            with patch("furniture._h01", return_value=.3):
                walls = fences.indian_rows(geodesy.EnuFrame(*DELHI), [(spec, ring)], [ring], [walk], streets, [], [], [],
                                           lambda x, y: np.zeros(len(x)))
            self.assertTrue(walls)
            line = min(r[2] for r in walls)
            self.assertGreater(line, -9. + indiascenery.FRONT_SETBACK_M + 1., "behind the footway")
            out = spec.in_house.get("trees_out", ())
            for r in rows:
                if r[0] == "deciduous" and abs(r[2] - line - 1.25) > .02:     # (the rows are rounded to a cm)
                    self.assertEqual(r in out, r[2] < line + 1.25, (seed, r))
            taken += len(out)
        self.assertGreater(taken, 0)


class CutRingTest(unittest.TestCase):
    """road_clearance cuts a house's outline after plan(): the decisions bound to the old ring follow the new one."""
    CUT = unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 243, "earthfast 243")

    def row(self, road_y=198.5, h=None, w=12.):
        """Two houses side by side (the first one's east wall is the party wall) in a tile whose origin is (-200, -200),
        a 7 m road along y = road_y - 200 (tile-relative road_y) over their front (south) walls."""
        frame = geodesy.EnuFrame(*DELHI)
        attrs = {"class": "house", "num_floors": 2, **({} if h is None else {"height": h})}
        f = fr_tests.features(frame, "buildings", [("a", rect(0, 0, w), attrs), ("b", rect(w + .2, 0, w=10), attrs)])
        cw = (np.array([[-100., road_y, 600., road_y]]), np.array([3.5]))
        stats = {}
        items = b.tile_buildings(frame, -200., -200., 200., 200., [f], lambda la, lo: np.full(np.shape(la), 200.),
                                 structures=({}, []), carriageways=cw, clear_stats=stats)
        return items, stats, np.array([[-100., road_y], [600., road_y]])

    @staticmethod
    def window_points(P, spec):
        mats = list(P[4])
        mine = [i for i, m in enumerate(mats) if m.startswith("bne_in_house_window")]
        tri = P[2][np.isin(np.asarray(P[3]), mine)]
        return P[0][np.unique(tri)]

    @CUT
    def test_cut_row_house_keeps_its_party_wall_blank_and_its_street_side_windowed(self):
        items, stats, road = self.row()
        self.assertEqual(stats, {"osm_trimmed": 2})
        spec = items[0][0]
        st = spec.in_house
        self.assertEqual(len(st["shared_edges"]), 1)
        i = st["shared_edges"][0]
        p, q = spec.ring[i], spec.ring[(i + 1) % len(spec.ring)]
        self.assertTrue(abs(p[0] - 212.) < .01 and abs(q[0] - 212.) < .01, (p, q))      # (still the east wall)
        b.doors(items, [(road, 3.5, "residential", True)], 0., 0.)
        front = spec.door[0]
        self.assertNotIn(front, st["shared_edges"])
        self.assertAlmostEqual(float(spec.ring[front][1]), 202.25, 2)                   # (the cut edge faces the road)
        w = self.window_points(b.build([(spec, 0., 0.)])[:6], spec)
        self.assertTrue(np.any(np.abs(w[:, 1] - 202.25) < .5))                           # (windows on the street side)
        self.assertFalse(np.any((np.abs(w[:, 0] - 212.) < .1) & (w[:, 1] > 203.)))       # (none in the party wall)

    def test_recut_never_mutates_a_dict_another_spec_shares(self):
        old = rect(0, 0, 12, 9)
        spec = b.plan(old, {"class": "house", "num_floors": 2, "seed_id": "cut"}, 2, DELHI[0], DELHI[1])
        spec.in_house["shared_edges"] = (1,)
        other = b._spec_copy(spec)
        before = pickle.dumps(other.in_house)
        spec.ring = np.array([[12., 2.], [12., 9.], [0., 9.], [0., 2.]])
        ih.recut(spec, old)
        self.assertEqual(pickle.dumps(other.in_house), before)
        self.assertIsNot(spec.in_house, other.in_house)
        self.assertEqual(spec.in_house["shared_edges"], (0,))
        self.assertEqual(other.in_house["shared_edges"], (1,))

    def test_shared_edges_follow_the_walls_geometry(self):
        old = rect(0, 0, 12, 9)         # edges: 0 south, 1 east, 2 north, 3 west
        shared = (1,)
        new = np.array([[12., 2.], [12., 9.], [0., 9.], [0., 2.]])       # a road cut the south end off: east is 0 now
        self.assertEqual(ih.remap_edges(new, old, shared), (0,))
        self.assertEqual(ih.remap_edges(new, old, (1, 3)), (0, 2))      # (west likewise)
        self.assertEqual(ih.remap_edges(new, old, ()), ())
        self.assertIsNone(ih.remap_edges(new, old, None))
        self.assertEqual(ih.remap_edges(new, old, (0,)), ())            # (the cut's own edge lies along no old wall)
        self.assertEqual(ih.remap_edges(old, old, (1, 2)), (1, 2))      # (uncut: the same)
        off = np.array([[13., 2.], [13., 9.], [0., 9.], [0., 2.]])      # a wall 1 m off the party wall is not it
        self.assertEqual(ih.remap_edges(off, old, shared), ())
        slant = np.array([[12., 2.], [14., 9.], [0., 9.], [0., 2.]])
        self.assertEqual(ih.remap_edges(slant, old, shared), ())

    def roofed(self, want_tank):
        """A 12 x 9 m house with a mumty (and, per want_tank, a tank on a stand or on the mumty)."""
        for seed in range(300):
            s = b.plan(rect(0, 0, 12, 9), {"class": "house", "num_floors": 3, "seed_id": f"roof{seed}"}, 0, DELHI[0], DELHI[1])
            st = s.in_house
            if st["mumty"] and st["tank"] and st["tank"][0] == want_tank:
                return s
        self.fail("no such house")

    def test_mumty_and_tank_are_checked_against_the_cut_ring(self):
        for want in ("stand", "mumty"):
            s = self.roofed(want)
            st = s.in_house
            old, mumty, tank = s.ring, st["mumty"], st["tank"]
            ih.recut(s, old)                                            # (uncut: nothing moves)
            self.assertEqual((s.in_house["mumty"], s.in_house["tank"], s.in_house["shared_edges"]),
                             (mumty, tank, st["shared_edges"]))
            s.ring = np.array([[0., 0.], [12., 0.], [12., 8.], [0., 8.]])      # a 1 m cut off the back: all still fits
            ih.recut(s, old)
            self.assertEqual((s.in_house["mumty"], s.in_house["tank"]), (mumty, tank), want)
            s.ring = np.array([[0., 0.], [12., 0.], [12., 4.6], [0., 4.6]])    # 4.6 m deep: no room for the stair headroom
            ih.recut(s, old)
            self.assertIsNone(s.in_house["mumty"], want)
            if want == "mumty":
                self.assertNotEqual(s.in_house["tank"], ("mumty",))            # (nothing to stand on: a stand now)
                self.assertEqual(s.in_house["tank"][0], "stand")
            s.ring = np.array([[0., 0.], [12., 0.], [12., 3.2], [0., 3.2]])    # 3.2 m deep: not even the stand
            ih.recut(s, old)
            self.assertEqual((s.in_house["mumty"], s.in_house["tank"]), (None, None), want)
            self.assertEqual(st["mumty"], mumty)                                # (the original dict was never touched)

    def test_recut_drops_the_front_wall_and_yard_doors_decided(self):
        old = rect(0, 0, 12, 9)
        s = b.plan(old, {"class": "house", "num_floors": 2, "seed_id": "front"}, 0, DELHI[0], DELHI[1])
        s.in_house["front"], s.in_house["yard"], s.in_house["yard_z"] = 2, 3., (3., ((0., 0.), (0., 0.)))
        s.ring = np.array([[12., 2.], [12., 9.], [0., 9.], [0., 2.]])
        ih.recut(s, old)
        self.assertNotIn("front", s.in_house)
        self.assertNotIn("yard", s.in_house)
        self.assertNotIn("yard_z", s.in_house)

    @CUT
    def test_a_raised_passage_house_is_stock_and_stands_over_the_road(self):
        frame = geodesy.EnuFrame(*DELHI)
        f = fr_tests.features(frame, "buildings", [("a", rect(0, -4.5, 12, 9), {"class": "house", "height": 13., "num_floors": 4})])
        cw = (np.array([[-100., 200., 600., 200.]]), np.array([3.5]))
        stats = {}
        items = b.tile_buildings(frame, -200., -200., 200., 200., [f], lambda la, lo: np.full(np.shape(la), 200.),
                                 structures=({}, []), carriageways=cw, clear_stats=stats)
        self.assertEqual(stats, {"osm_passage": 1})
        raised = [s for s, _, _ in items if s.min_h > .5]
        self.assertEqual(len(raised), 1)
        self.assertEqual([bool(s.in_house) for s, _, _ in items], [False] * 3)      # (pieces and the raised part: stock)
        P = b.build([(raised[0], 0., 0.)])
        self.assertGreater(float(P[0][:, 2].min()), raised[0].min_h - .5)           # (the clearance underneath, no skirt to the ground)


class ShopfrontTest(unittest.TestCase):
    def tile(self, cls, urban, neighbours, n=30, loc=DELHI, extra=(), near=None):
        """n houses (one per row, 40 m apart) fronting a road at y = -8, each with `neighbours` houses behind it."""
        items, specs = [], []
        for i in range(n):
            ox = i * 40.
            for k in range(neighbours + 1):
                r = rect(x=ox + (k % 3) * 13., y=(k // 3) * 12., w=12, d=9)
                s = b.plan(r, {"class": "house", "seed_id": f"{i}-{k}", "num_floors": 2}, 0, loc[0], loc[1])
                items.append((s, 0., 0.))
                if k == 0:
                    specs.append(s)
        lines = [(np.array([[-20., -8.], [n * 40. + 20, -8.]]), 3.5, cls, urban)] + list(extra)
        b.doors(items, lines, 0., 0., near=near)
        return specs

    def test_market_street_in_a_built_up_block_gets_shop_houses(self):
        specs = self.tile("tertiary", True, 6)
        shops = [s for s in specs if s.in_house and s.in_house["shop"]]
        self.assertGreater(len(shops), 18)
        st = shops[0].in_house
        self.assertTrue(shops[0].shop and st["fascia"] and 3.3 <= st["ground_extra"] + shops[0].floor_h <= 3.61)
        self.assertEqual(st["front"], 0)
        for s in shops[:3]:
            high, low = b.build([(s, 0., 0.)]), b.build([(s, 0., 0.)], lite=True)
            self.assertGreater(len(high[0]), len(low[0]))
        again = self.tile("tertiary", True, 6)
        self.assertEqual([x.in_house["shop"] for x in specs], [x.in_house["shop"] for x in again])

    def test_highways_open_country_and_other_countries_get_none(self):
        for cls, urban, nb in (("motorway", True, 6), ("trunk", False, 6), ("tertiary", False, 0), ("primary", False, 1)):
            with self.subTest(cls=cls):
                self.assertFalse(any(s.in_house["shop"] for s in self.tile(cls, urban, nb)))
        with patch.object(countrybounds, "bundled", lambda: Fixed("PK")):
            specs = self.tile("tertiary", True, 6)
        self.assertTrue(all(s.in_house is None and not s.shop for s in specs))

    def test_shares_by_road_and_urban_flag(self):
        share = lambda *a, **k: sum(bool(s.in_house["shop"]) for s in self.tile(*a, n=80, **k)) / 80
        self.assertTrue(.6 < share("tertiary", True, 6) < .95)
        self.assertTrue(.3 < share("trunk", True, 6) < .65 and share("trunk", True, 6) < share("tertiary", True, 6))
        self.assertTrue(.15 < share("secondary", False, 6) < .6)          # (dense, but the map does not call it urban)

    def test_main_road_wins_over_a_service_lane_behind(self):
        lane = [(np.array([[-20., 13.], [1500., 13.]]), 2.0, "service", True)]      # 4 m behind the houses' back walls
        shops = sum(bool(s.in_house["shop"]) for s in self.tile("tertiary", True, 6, n=60, extra=lane)) / 60
        self.assertTrue(.55 < shops < .95, shops)

    def test_density_counts_the_tiles_margin_rings(self):
        alone = self.tile("tertiary", True, 0, n=40)
        self.assertEqual(sum(bool(s.in_house["shop"]) for s in alone), 0)
        around = [rect(x=i * 40. + k * 13., y=12., w=12, d=9) for i in range(40) for k in range(3)]
        seen = self.tile("tertiary", True, 0, n=40, near=around)
        self.assertGreater(sum(bool(s.in_house["shop"]) for s in seen), 20)

    def test_dense_colony_lanes_have_a_few_shops(self):
        n = sum(bool(s.in_house["shop"]) for s in self.tile("residential", True, 9, n=60))
        self.assertTrue(3 <= n <= 25, n)
        self.assertEqual(sum(bool(s.in_house["shop"]) for s in self.tile("residential", True, 2, n=20)), 0)

    def test_front_decor_has_no_coplanar_overlaps_or_inverted_quads(self):
        import francehouse_mesh as fm
        import indiahouse_mesh as im
        quads = []
        real = fm.face

        def record(m, pts, material, outward, uv=None):
            if len(pts) == 4:
                quads.append(([tuple(map(float, q)) for q in pts], tuple(map(float, outward))))
            return real(m, pts, material, outward, uv)
        found = {}
        with patch.object(fm, "face", record), patch.object(im, "face", record):
            for i in range(300):
                for floors in (1, 2, 3):
                    for shop in (False, True):
                        s = b.plan(rect(w=14, d=11), {"class": "retail" if shop else "house", "seed_id": str(i),
                                                      "num_floors": floors}, 0, DELHI[0], DELHI[1])
                        st = s.in_house
                        key = (st["family"], st["tiles_mode"], floors, shop)
                        if key in found:
                            continue
                        found[key] = s
                        s.door = (0, 4.0)
                        quads.clear()
                        b.build([(s, 0., 0.)])
                        walls = [(p, o) for p, o in quads if abs(o[2]) < 1e-9]
                        for p, o in walls:
                            if abs(p[0][2] - p[1][2]) < 1e-9 and abs(p[2][2] - p[3][2]) < 1e-9:
                                self.assertGreaterEqual(p[2][2], p[0][2] - 1e-9, key)    # (no negative height)
                        planes = {}
                        for p, o in walls:
                            off = round(sum(o[k] * p[0][k] for k in range(2)), 3)
                            planes.setdefault((round(o[0], 3), round(o[1], 3), off), []).append((p, o))
                        for group in planes.values():
                            boxes = []
                            for p, o in group:
                                t = (-o[1], o[0])
                                u = [q[0] * t[0] + q[1] * t[1] for q in p]
                                boxes.append((min(u), max(u), min(q[2] for q in p), max(q[2] for q in p)))
                            for x in range(len(boxes)):
                                for y in range(x + 1, len(boxes)):
                                    a_, b_ = boxes[x], boxes[y]
                                    w_ = min(a_[1], b_[1]) - max(a_[0], b_[0])
                                    h_ = min(a_[3], b_[3]) - max(a_[2], b_[2])
                                    self.assertFalse(w_ > 1e-3 and h_ > 1e-3, (key, a_, b_))
        self.assertTrue(any(k[1] == "piers" and k[0] == "decorated" for k in found))

    def test_low_shop_storey_keeps_the_fascia_above_the_shutters(self):
        import indiahouse_mesh as im
        s = b.plan(rect(w=12, d=9), {"class": "retail", "seed_id": "low", "height": 6.4, "num_floors": 2}, 0, DELHI[0], DELHI[1])
        self.assertTrue(s.in_house["shop"] and s.floor_h < 2.7)
        calls = []
        real = im.panel
        with patch.object(im, "panel", lambda *a, **k: (calls.append(a), real(*a, **k))[1]):
            for lite in (False, True):
                calls.clear()
                im.shutters(b.Mesh(), np.zeros(2), np.array([1., 0.]), np.array([0., -1.]), 12., 0., s.floor_h, s.in_house,
                            b._Looks("s"), lite)
                self.assertTrue(calls and all(c[7] >= c[6] for c in calls), lite)
                fascia = [c for c in calls if c[5] - c[4] > 11.]
                bays = [c for c in calls if 1. < c[5] - c[4] < 5.]
                self.assertTrue(len(fascia) == 1 and bays)
                self.assertGreaterEqual(fascia[0][6], max(c[7] for c in bays) - .04)
                self.assertGreater(fascia[0][7] - fascia[0][6], .2)

    def test_shop_piers_use_the_wall_or_cement_at_wall_scale_and_clear_of_the_fascia(self):
        import indiahouse_mesh as im
        seen = set()
        for i in range(120):
            s = b.plan(rect(w=14, d=11), {"class": "retail", "seed_id": str(i), "num_floors": 2}, 0, DELHI[0], DELHI[1])
            st = s.in_house
            calls = []
            real = im.panel
            mats = b._Looks("s")
            with patch.object(im, "panel", lambda *a, **k: (calls.append((a, k)), real(*a, **k))[1]):
                im.shutters(b.Mesh(), np.zeros(2), np.array([1., 0.]), np.array([0., -1.]), 14., 0., s.floor_h, st, mats, False)
            piers = [c for c in calls if abs(c[0][5] - c[0][4] - .3) < 1e-9]
            fascia = [c for c in calls if c[0][5] - c[0][4] > 13.]
            self.assertTrue(piers and len(fascia) == 1)
            want = mats[st["wall"]] if st["kind"] in ("plaster", "cement") else mats[st["plinth"]]
            tile = im.UV_M[st["kind"]] if st["kind"] in ("plaster", "cement") else im.UV_M["cement"]
            for a, k in piers:
                self.assertEqual(a[8], want)
                self.assertEqual(k["tile"], tile)
                self.assertLessEqual(a[7], fascia[0][0][6] + 1e-9)       # (no overlap with the fascia band)
            seen.add(st["kind"])
        self.assertGreaterEqual(len(seen), 2)

    def test_windows_keep_clear_of_the_door(self):
        im = __import__("indiahouse_mesh")
        self.assertFalse(im.clear_of_door(3.0, 3.0, 1.0))
        self.assertFalse(im.clear_of_door(4.9, 3.0, 1.0))
        self.assertTrue(im.clear_of_door(5.0, 3.0, 1.0))
        s = b.plan(rect(w=9, d=9), {"class": "house", "seed_id": "d", "num_floors": 2}, 0, DELHI[0], DELHI[1])
        s.door = (0, 4.5)
        for lite in (False, True):
            self.assertGreater(len(b.build([(s, 0., 0.)], lite=lite)[0]), 100)

    def test_every_window_has_a_chhajja(self):
        for i in range(30):
            s = b.plan(rect(), {"class": "house", "seed_id": str(i)}, 0, DELHI[0], DELHI[1])
            self.assertEqual(s.in_house["chhajja"], s.in_house["family"] != "modern")


class ReviewRound2Test(unittest.TestCase):
    def plan(self, ring, **attrs):
        return b.plan(ring, {"seed_id": "r2", "height_src": "Google Open Buildings", **attrs}, 0, DELHI[0], DELHI[1])

    def test_big_ml_height_buildings_keep_their_height(self):
        for cls in ("hospital", "apartments", "commercial", "hotel"):
            with self.subTest(cls=cls):
                s = self.plan(rect(w=30, d=25), **{"class": cls, "height": 60.})
                self.assertIsNone(s.in_house)
                self.assertGreater(s.height, 30.)
                with patch.object(ih, "ON", False):
                    self.assertEqual(self.plan(rect(w=30, d=25), **{"class": cls, "height": 60.}).height, s.height)

    def test_slender_ml_house_is_still_capped(self):
        s = self.plan(rect(w=5, d=9), **{"class": "house", "height": 40.})
        self.assertTrue(s.in_house)
        self.assertLessEqual(s.floors, 3)

    def test_names_match_whole_words(self):
        for name, off in (("Bankim Nagar", False), ("Officers Colony", False), ("City Hospital", True), ("Govt School", True),
                          ("Shiv Mandir", True), ("Ram Dharamshala", True)):
            self.assertEqual(ih.named_nonhouse({"name": name}), off, name)
        self.assertTrue(ih.named_nonhouse({"subtype": "education"}))

    def test_yard_lawn_stays_in_the_front_width(self):
        import indiahouse_mesh as im
        with open(im.__file__, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("quad(0., length, .35, depth, z, lawn, 3.)", src)

    def test_ring_margin_is_one_value_for_india_tiles(self):
        frame = geodesy.EnuFrame(*DELHI)
        box = (-100., -100., 100., 100.)
        for m in (2., 8.):
            self.assertEqual(ih.ring_margin(frame, box, m), ih.DENSE_RADIUS_M + 2.)
        with patch.object(countrybounds, "bundled", lambda: Fixed("PK")):
            self.assertEqual(ih.ring_margin(frame, box, 2.), 2.)
        with patch.object(ih, "ON", False):
            self.assertEqual(ih.ring_margin(frame, box, 2.), 2.)


class ReviewRound3Test(unittest.TestCase):
    """The review of PR #1841 and the merge of dev (2026-12-30)."""
    ROAD = (np.array([[-100., 4.5, 100., 4.5]]), np.array([1.5]))       # (through a 12 x 9 m house's middle)
    PASS = unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 243, "earthfast 243")

    def plan(self, ring=None, **attrs):
        return b.plan(rect() if ring is None else ring, {"class": "house", "seed_id": "r3", **attrs}, 0,
                      DELHI[0], DELHI[1])

    def passage(self, spec):
        """road_clearance's split of spec round the road through it: the items it gives."""
        items, drop = [(spec, 0., 0.)], set()
        frame = geodesy.EnuFrame(*DELHI)
        extra = b._split_passages(items, [(0, spec.ring, False)], np.ascontiguousarray(self.ROAD[0]), self.ROAD[1],
                                  frame, 0., 0., lambda la, lo: np.zeros(np.shape(la)), lambda s, what: None, drop)
        return items + extra

    @PASS
    def test_split_french_house_builds(self):
        with patch.object(fr_tests.fr, "ON", True), patch.object(fr_tests.fr, "INFER", True):
            french = b.plan(rect(), {"class": "house", "num_floors": 3, "seed_id": "r3"}, lat=48.77, lon=7.85)
        self.assertTrue(french.fr_house)
        items = self.passage(french)
        self.assertGreater(len(items), 1)
        self.assertTrue(b.build_parts(items))           # (the passage part over the road: a prepared French house)
        for item in items:
            self.assertIsNone(item[0].in_house)

    @PASS
    def test_split_indian_house_gets_stock_looks(self):
        s = self.plan(num_floors=3)
        self.assertTrue(s.in_house)
        items = self.passage(s)
        self.assertGreater(len(items), 1)
        for spec, _g0, _g1 in items:
            self.assertIsNone(spec.in_house)
            for look in (spec.wall, spec.facade, spec.roof_mat):
                self.assertNotIn("bne_in_house_", str(look))
        self.assertTrue(b.build_parts(items))

    def test_ml_height_of_a_large_apartment_block_is_kept(self):
        big = rect(w=25, d=20)          # 500 m2
        s = self.plan(big, **{"class": "apartments", "height": 45., "height_src": "Microsoft ML Buildings"})
        self.assertIsNone(s.in_house)
        self.assertAlmostEqual(s.height, 45.)
        low = self.plan(big, **{"class": "apartments", "height": 12., "height_src": "Microsoft ML Buildings"})
        self.assertAlmostEqual(low.height, 12., delta=1.)
        small = self.plan(**{"height": 25., "height_src": "Google Open Buildings"})
        self.assertTrue(small.in_house)
        self.assertLess(small.height, 13.)

    def test_ml_height_is_kept_where_the_indian_model_cannot_take_the_footprint(self):
        for attrs in ({"_holes": [rect(4, 3, 3, 3)]}, {"roof_shape": "gabled"}, {"facade_material": "glass"}):
            with self.subTest(attrs=list(attrs)):
                attrs = dict(attrs, height=14., height_src="Google Open Buildings")
                new = self.plan(**attrs)
                with patch.object(ih, "ON", False):
                    old = self.plan(**attrs)
                self.assertIsNone(new.in_house)
                self.assertAlmostEqual(new.height, old.height)
                self.assertEqual(new.floors, old.floors)

    def test_retail_front_keeps_the_storefront_building(self):
        self.assertIsNone(self.plan(**{"class": "retail", "_retail_front": True, "num_floors": 1}).in_house)

    def yard_obstacles(self, near):
        return ih.Obstacles([rect()], None, near)

    def test_a_cut_or_recornered_copy_of_an_own_building_is_counted_once(self):
        ell = np.array([[0., 0.], [12., 0.], [12., 3.], [3., 3.], [3., 9.], [0., 9.]])
        for own, mapped in ((rect(0, 4, 12, 5), rect()),                                        # cut back from a road
                            (rect(), np.array([[0., 0.], [3., 0.], [6., 0.], [12., 0.], [12., 9.], [0., 9.]])),
                            (rect(0, 0, 12, 2), rect()),                                        # 4/5 of it cut away
                            (ell, ell + .1), (rect(-.4, -.4, 12.8, 9.8), ell)):                 # an ML outline boxed
            with self.subTest(own=own.tolist()):
                o = ih.Obstacles([own], None, [mapped, rect(20, 0)])
                self.assertEqual(len(o.rings), 2)
                self.assertEqual(o.count_near(own.mean(0), ih.DENSE_RADIUS_M), 1)       # (never itself)
        # (two pieces of one split house: its mapped outline is theirs)
        o = ih.Obstacles([rect(0, 0, 4, 9), rect(8, 0, 4, 9)], None, [rect()])
        self.assertEqual(len(o.rings), 2)

    def test_neighbours_and_an_enclosing_compound_are_no_copies(self):
        o = self.yard_obstacles([rect(12, 0), rect(-12, 0), rect(0, 9), rect(-30, -30, 80, 80)])
        self.assertEqual(len(o.rings), 5)

    def test_a_house_is_not_blocked_by_its_own_mapped_outline(self):
        own = rect(0, 6, 12, 5)                         # cut back 6 m: the mapped outline covers its front yard
        o = ih.Obstacles([own], None, [rect(0, 0, 12, 11)])
        self.assertTrue(o.free((6., 3.), .4, own.mean(0)))

    def test_free_all_is_free_of_every_point(self):
        rings = [rect(), rect(14, 2, 6, 7), np.array([[0., 12.], [9., 12.], [9., 15.], [4., 15.], [4., 20.], [0., 20.]])]

        def gap(p, within=0.):
            return p[:, 1] + 6.

        def one(o, p, clear, own):
            if gap(p[None])[0] < max(clear, .5):
                return False
            for r in o.rings:
                if own is not None and np.hypot(*(r.mean(0) - own)) < 1.:
                    continue
                e = np.roll(r, -1, 0) - r
                t = np.clip(((p - r) * e).sum(1) / (e * e).sum(1), 0., 1.)
                if b._inside(r, tuple(p)) or np.hypot(*(r + t[:, None] * e - p).T).min() < clear:
                    return False
            return True
        o = ih.Obstacles(rings, gap)
        rng = np.random.default_rng(3)
        seen = set()
        for _ in range(600):
            pts = rng.uniform(-8, 26, 2) + rng.uniform(-1.5, 1.5, (5, 2))
            clear = float(rng.choice((.4, 1.5)))
            own = rings[0].mean(0) if rng.random() < .5 else None
            expected = all(one(o, p, clear, own) for p in pts)
            self.assertEqual(o.free_all(pts, clear, own), expected)
            self.assertEqual(o.free(pts[0], clear, own), one(o, pts[0], clear, own))
            seen.add(expected)
        self.assertEqual(seen, {True, False})

    def test_yards_measure_only_the_roads_beside_them(self):
        """doors() on a tile with thousands of far road segments: the same yards, without measuring each of them."""
        def built(far):
            spec = b.plan(rect(x=0, y=0, w=14, d=12), {"class": "house", "seed_id": "yard", "num_floors": 2}, 0, *DELHI)
            spec.in_house["family"] = "plain"
            spec.shop = spec.in_house["shop"] = False
            lines = [(np.array([[-40., -12.5], [40., -12.5]]), 3.5, "residential", True)]
            for k in range(far):
                x, y = 300. + 5. * (k % 50), 200. + k // 50
                lines.append((np.array([[x, y], [x + 4., y]]), 3.5, "residential", True))
            sizes, real = [], b.dnp.hypot

            def counted(x, y):
                sizes.append(np.size(x))
                return real(x, y)
            with patch.object(b.dnp, "hypot", counted):
                rows = b.doors([(spec, 0., 0.)], lines, 0., 0.)
            return repr(rows), repr(spec.in_house), max(sizes)
        near, far = built(0), built(3000)
        self.assertEqual(near[:2], far[:2])
        self.assertIn("'yard'", far[1])
        self.assertLess(far[2], 20000, "points x every segment")

    def test_ring_margin_of_a_tile_on_the_border(self):
        frame = geodesy.EnuFrame(*DELHI)

        class East:             # (India east of the frame's origin only)
            def at(self, lat, lon):
                return "IN" if lon > DELHI[1] + 1e-4 else "PK"
        with patch.object(countrybounds, "bundled", lambda: East()):
            self.assertEqual(ih.ring_margin(frame, (-200., -100., 100., 100.), 2.), ih.DENSE_RADIUS_M + 2.)

    def test_build_switch_moves_the_cache_keys(self):
        codes = {subprocess.check_output([sys.executable, "-c", "import revisit;print(revisit.code_key())"],
                                         cwd=ROOT / "server", env=dict(os.environ, BNE_IN_HOUSES=v), text=True).strip()
                 for v in ("on", "off")}
        self.assertEqual(len(codes), 2)

    def test_doors_keeps_the_neighbours_after_a_brick_stoop(self):
        """dev's stoop rule had a local named like doors()'s `near`: the Indian houses after it met an index array."""
        brick = b.plan(rect(-30., 9., 6., 8.), {"class": "house", "num_floors": 2, "seed_id": "brick"}, 0, 40., -75.)
        brick.band, brick.roof, brick.shop, brick.plain, brick.wall = b.BAND_BRICK, "flat", False, False, None
        brick.floors, brick.windows = 2, True
        house = self.plan(rect(0., 4.), num_floors=2)
        road = np.array([[-100., 0.], [100., 0.]])
        with patch.object(b, "STOOP_SHARE", 1.1):
            b.doors([(brick, 0., 0.), (house, 0., 0.)], [(road, 3.5, "residential", True)], 0., 0.,
                    near=[rect(20, 4), rect(40, 4)])
        self.assertTrue(brick.stoop)
        self.assertIsNotNone(house.door)

    def test_an_indian_house_gets_no_inferred_driveway(self):
        house = self.plan(rect(0., 10.), num_floors=2)
        road = np.array([[-100., 0.], [100., 0.]])
        drives = []
        with patch.dict(os.environ, {"BNE_STANDALONE_PATHS": "on"}):
            b.doors([(house, 0., 0.)], [(road, 3.5, "residential", False)], 0., 0., drives=drives)
        self.assertEqual(drives, [])


if __name__ == "__main__":
    unittest.main()
