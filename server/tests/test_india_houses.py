"""Indian house models: border gate, per-house decisions, real opaque meshes, LODs, slots and assets."""
import os
os.environ.setdefault("BNE_REGIONAL_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "regional"))
import json
from pathlib import Path
import pickle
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
        np.testing.assert_allclose(b.LOOKS[s.facade][1], np.array([192, 176, 160]) / 255.)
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
        self.assertLessEqual(np.mean(hi), 3000)
        self.assertLess(np.mean(lo), 700)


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
            self.assertLess(np.mean(hi_all), 3800, fam)

    def test_family_weights_shift_with_the_tier(self):
        metro, town = self.sample(DELHI), self.sample(self.TOWN)
        self.assertEqual({s.in_house["tier"] for s in metro}, {"metro"})
        self.assertEqual({s.in_house["tier"] for s in town}, {"town"})
        share = lambda specs, fam: sum(s.in_house["family"] == fam for s in specs) / len(specs)
        self.assertGreater(share(metro, "modern"), share(town, "modern") + .1)
        self.assertGreater(share(town, "decorated"), share(metro, "decorated") + .1)
        self.assertGreater(share(town, "decorated"), .45)
        self.assertGreater(share(metro, "kothi"), .03)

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

    def street(self, gap_to_road, depth_x=0.):
        """A house whose front wall is gap_to_road m from the road's edge (road centreline y = -3.5 - gap, half width 3.5)."""
        spec = b.plan(rect(x=0, y=0, w=14, d=12), {"class": "house", "seed_id": "yard", "num_floors": 2}, 0, DELHI[0], DELHI[1])
        spec.in_house["family"] = "plain"
        spec.shop = False
        spec.in_house["shop"] = False
        lines = [(np.array([[-30., -3.5 - gap_to_road], [30., -3.5 - gap_to_road]]), 3.5, "residential", True)]
        rows = b.doors([(spec, 0., 0.)], lines, 0., 0.)
        return spec, rows

    def test_setback_house_gets_a_yard_and_a_house_on_the_road_line_does_not(self):
        back, rows = self.street(9.)
        near, rows2 = self.street(1.5)
        self.assertGreater(back.in_house.get("yard", 0), 4.)
        trees = [r for r in rows if r[0] == "deciduous"]
        self.assertTrue(1 <= len(trees) <= 3)
        self.assertFalse(any(r[0] == "deciduous" for r in rows2))
        self.assertIsNone(near.in_house.get("yard"))
        self.assertGreater(len(b.build([(back, 0., 0.)])[0]), len(b.build([(near, 0., 0.)])[0]))
        for r in trees:             # (between the wall and the road, clear of the door's path)
            self.assertTrue(-9. - 3.5 < r[2] < 0.)
            self.assertGreater(abs(r[1] - back.door[1]), 1.5)


class ShopfrontTest(unittest.TestCase):
    def tile(self, cls, urban, neighbours, n=30, loc=DELHI):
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
        lines = [(np.array([[-20., -8.], [n * 40. + 20, -8.]]), 3.5, cls, urban)]
        b.doors(items, lines, 0., 0.)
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
        for cls, urban, nb in (("trunk", True, 6), ("motorway", True, 6), ("tertiary", False, 0), ("primary", False, 1)):
            with self.subTest(cls=cls):
                self.assertFalse(any(s.in_house["shop"] for s in self.tile(cls, urban, nb)))
        with patch.object(countrybounds, "bundled", lambda: Fixed("PK")):
            specs = self.tile("tertiary", True, 6)
        self.assertTrue(all(s.in_house is None and not s.shop for s in specs))

    def test_dense_colony_lanes_have_a_few_shops(self):
        n = sum(bool(s.in_house["shop"]) for s in self.tile("residential", True, 9, n=60))
        self.assertTrue(3 <= n <= 25, n)
        self.assertEqual(sum(bool(s.in_house["shop"]) for s in self.tile("residential", True, 2, n=20)), 0)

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


if __name__ == "__main__":
    unittest.main()
