import json
import math
import os
import unittest
from unittest import mock

import numpy as np

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import europewalks
import genground
import geodesy
import grading
import mapgeom
import roadwidth
import roads
import sidewalks
import streetfront
import surface
import test_roads

LAT, LON = 53.93463, -1.11081
M_LAT = 111320.
M_LON = M_LAT * math.cos(math.radians(LAT))


def town(lat, lon):
    return np.ones(np.shape(lat), bool)


class EuropeanSidewalksTest(unittest.TestCase):
    def setUp(self):
        flags = mock.patch.dict(os.environ, {"BNE_EU_ROAD_DETAILS": "on", "BNE_MAPPED_FOOTPATHS": "off"})
        flags.start()
        self.addCleanup(flags.stop)
        # (York: the country without the border data, which the tests' regional fixture has only round Alsace)
        country = mock.patch.object(europewalks, "country_for", lambda lon, lat: "GB")
        country.start()
        self.addCleanup(country.stop)
        roads_in = mock.patch.object(europewalks, "road_countries",       # (its batch form: each road's middle point)
                                     lambda feats, mask: ["GB" if m else None for m in mask])
        roads_in.start()
        self.addCleanup(roads_in.stop)

    def features(self, lines, classes, **kwargs):
        with mock.patch.multiple(test_roads, LAT=LAT, LON=LON, M_LAT=M_LAT, M_LON=M_LON):
            return test_roads.features(lines, classes, **kwargs)

    def build(self, feats):
        walks, park, carriageways = [], [], []
        roads.build_tile(geodesy.EnuFrame(LAT, LON), 0, 0, [feats], test_roads.flat, urban_fn=town,
                         walks=walks, park=park, roads_out=carriageways, left_hand=True)
        return walks, park, carriageways

    def test_narrow_street_has_grass_between_two_paths_and_no_parking_lanes(self):
        feats = self.features([[(20, 100), (175, 100)]], ["residential"], widths=[(0, 5.)])
        feats.attrs["osm_sidewalk"] = np.array(["both"])
        walks, park, carriageways = self.build(feats)
        spec = carriageways[0][1]
        self.assertEqual(spec.width, 5.)
        self.assertEqual(roads.lane_layout(spec)[0], 5.)
        self.assertFalse(park)
        self.assertEqual({w["side"] for w in walks}, {1, -1})
        self.assertTrue(all(w["detached"] and w["height"] < .05 for w in walks))

        square = .25
        xs, ys = np.meshgrid(60 + square * np.arange(16), 94 + square * np.arange(48))
        painted = surface.paint_roads(np.full(xs.shape, surface.LAWN), LAT + ys / M_LAT, LON + xs / M_LON,
                                      [feats], square, town)
        self.assertEqual(painted[24, 8], surface.ROAD_MATERIAL["paved"])
        self.assertEqual(painted[37, 8], surface.LAWN)
        self.assertEqual(painted[41, 8], surface.ROAD_MATERIAL["paved"])

    def test_mapped_walk_replaces_one_side_and_keeps_its_surface_and_width(self):
        feats = self.features([[(20, 100), (175, 100)], [(20, 105), (175, 105)], [(60, 88), (60, 112)]],
                              ["secondary", "footway", "footway"],
                              surfaces=[(1, "concrete:plates")], widths=[(0, 7.), (1, 1.2)])
        feats.attrs["subclass"] = np.array(["", "sidewalk", "sidewalk"])
        walks, _, _ = self.build(feats)
        beside = [w for w in walks if w["fid"] == "id001"]
        self.assertTrue(beside)
        self.assertTrue(all(w["surface"] == "slabs" and abs(w["w"] - 1.2) < .001 for w in beside))
        inferred = [w for w in walks if w["fid"] == "id000"]
        self.assertEqual({w["side"] for w in inferred}, {-1})
        crossing = [w for w in walks if w["fid"] == "id002"]
        self.assertTrue(crossing)
        self.assertTrue(all(np.all(np.abs(w["pts"][:, 1] - 100.) > 4.) for w in crossing))

    def test_independent_pavements_build_visual_and_collision_meshes_outside_europe(self):
        feats = self.features([[(20, y), (175, y)] for y in range(100, 170, 10)], ["footway"] * 7,
                              surfaces=[(1, "paving_stones"), (2, "gravel"), (3, "concrete"), (6, "paved")],
                              widths=[(1, 2.2)], levels=[(6, 1)],
                              subclasses=[(0, "sidewalk"), (2, "sidewalk"), (3, "crosswalk")])
        with (mock.patch.dict(os.environ, {"BNE_EU_ROAD_DETAILS": "off"}),
              mock.patch.object(europewalks, "country_for", return_value=None)):
            self.assertEqual(self.build(feats)[0], [])
            before = {fid for _, fid, _, _, _, _ in genground.line_items([feats], [], [])}
            with mock.patch.dict(os.environ, {"BNE_MAPPED_FOOTPATHS": "on"}):
                walks, _, carriageways = self.build(feats)
                xs, ys = np.meshgrid(60 + .25 * np.arange(16), 99 + .25 * np.arange(80))
                painted = surface.paint_roads(np.full(xs.shape, surface.LAWN), LAT + ys / M_LAT,
                                              LON + xs / M_LON, [feats], .25, town)
                after = {fid for _, fid, _, _, _, _ in genground.line_items([feats], [], [])}
        self.assertFalse(carriageways)
        self.assertEqual({w["fid"]: w["surface"] for w in walks}, {"id000": "slabs", "id001": "pavers"})
        self.assertTrue(all(w["mapped"] and w["detached"] and w["height"] < .05 for w in walks))
        self.assertAlmostEqual(next(w["w"] for w in walks if w["fid"] == "id001"), 2.2)
        self.assertTrue(np.all(painted == surface.LAWN))
        self.assertEqual(before - after, {"id000", "id001"})

        builder = sidewalks.Builder((0., 0., 0.), collision=True)
        for walk in walks:
            builder.add_walk(walk, roads.SIDEWALK["w"])
        _, faces, _, materials = builder.arrays()
        pavers = sidewalks.TOWN_PAVERS if sidewalks.V2 else sidewalks.EU_SLAB["pavers"]
        self.assertIn(builder.materials.index("sidewalk1"), materials)
        self.assertIn(builder.materials.index("curbs"), materials)
        self.assertIn(pavers, materials)
        self.assertGreater(len(faces), 0)
        self.assertGreater(len(builder.col.arrays()[1]), 0)

    def test_australian_mapped_sidewalks_use_low_concrete_and_keep_mapped_details(self):
        feats = self.features([[(20, y), (175, y)] for y in (100, 110, 120)], ["footway"] * 3,
                              surfaces=[(1, "paving_stones"), (2, "gravel")], widths=[(1, 2.2)],
                              subclasses=[(i, "sidewalk") for i in range(3)])
        walks = []
        with mock.patch.dict(os.environ, {"BNE_MAPPED_FOOTPATHS": "on"}):
            roads.build_tile(geodesy.EnuFrame(LAT, LON), 0, 0, [feats], test_roads.flat, walks=walks,
                             country="AU", left_hand=True)
        by_id = {w["fid"]: (w["w"], w["height"], w["surface"]) for w in walks}
        self.assertEqual(set(by_id), {"id000", "id001"})
        self.assertEqual(by_id["id000"], (1.5, .02, "concrete"))
        self.assertAlmostEqual(by_id["id001"][0], 2.2)
        self.assertEqual(by_id["id001"][1:], (.02, "pavers"))
        slab = next(w for w in walks if w["fid"] == "id000")
        builder = sidewalks.Builder((0., 0., 0.), collision=True)
        builder.add_walk(slab, roads.SIDEWALK["w"])
        p, triangles, _, mats = builder.arrays()
        faces = p[triangles]
        normals = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
        top = normals[:, 2] > 1e-6
        self.assertTrue(top.any())
        self.assertTrue(np.all(mats[top] == builder.materials.index("sidewalk1")))
        self.assertGreater(len(builder.col.arrays()[1]), 0)

    def test_mapped_slab_clears_a_cross_slope_across_its_width(self):
        pts = np.array([[0., 0., 0.], [20., 0., 0.]])
        for bank, ridge in ((-.18, False), (.18, False), (0., True)):
            width = 4. if ridge else 2.
            def ground(x, y):
                return bank * y + (.25 * np.maximum(0., 1. - np.abs(y + 1.)) if ridge else 0.)

            walk = {"pts": pts, "side": 1, "w": width, "height": .035, "surface": "slabs", "brick": True,
                    "mapped": True, "mapped_slab": True, "europe": True, "caps": (False, False)}
            roads.drape_walks(None, None, [walk], ground)
            builder = sidewalks.Builder((0., 0., 0.), collision=True)
            builder.add_walk(walk, roads.SIDEWALK["w"])
            vertices, faces, _, materials = builder.arrays()
            slab = builder.materials.index("sidewalk1")
            top = vertices[np.unique(faces[materials == slab])]
            self.assertGreater(len(top), 0)
            self.assertTrue(np.all(top[:, 2] > ground(top[:, 0], top[:, 1])))
            collision_vertices = builder.col.arrays()[0]
            self.assertNotIn(sidewalks.BRICK, materials)
            for mesh in (vertices, collision_vertices):
                back = mesh[np.isclose(mesh[:, 1], width / 2)]
                self.assertTrue(len(back))
                error = back[:, 2] - ground(back[:, 0], back[:, 1])
                self.assertAlmostEqual(float(error.min()), -sidewalks.SINK)
                self.assertLessEqual(float(mesh[:, 1].max()), width / 2 + 1e-9)
            boxes = np.asarray([b[:6] for b in roads.collider_boxes([walk], [])["walk"]])
            self.assertLessEqual(boxes[:, 2].min(), collision_vertices[:, 2].min())
            self.assertGreaterEqual(boxes[:, 5].max(), collision_vertices[:, 2].max())

    def test_rail_and_generated_driveway_clear_the_slab_footprint(self):
        feats = self.features([[(20, 100), (175, 100)]], ["footway"],
                              surfaces=[(0, "concrete")], widths=[(0, 2.)])
        rail = np.array([[20., 96.], [105., 98.5], [180., 98.5]])
        with mock.patch.dict(os.environ, {"BNE_MAPPED_FOOTPATHS": "on"}), \
                mock.patch("railways.walk_cut_lines", return_value=[(rail, 2.25)]):
            walks, _, _ = self.build(feats)
        self.assertTrue(walks)
        self.assertLess(max(walk["pts"][:, 0].max() for walk in walks), 70.)
        with mock.patch.dict(os.environ, {"BNE_MAPPED_FOOTPATHS": "on"}):
            walks, _, _ = self.build(feats)
        roads.walk_drive_ranges(walks, [{"n": [[38., 92., 0.], [46., 109., 0.]], "w": 4.}])
        self.assertEqual(len(walks), 2)
        for walk in walks:
            self.assertTrue(all(roads._seg_dist_min(np.array([[38., 92.], [46., 109.]]), p) >= 3.
                                for p in walk["pts"][:, :2]))

    def test_short_mapped_slab_survives_unrelated_driveway(self):
        feats = self.features([[(40, 100), (40.7, 100)]], ["footway"],
                              surfaces=[(0, "concrete")], widths=[(0, 1.5)])
        with mock.patch.dict(os.environ, {"BNE_MAPPED_FOOTPATHS": "on"}):
            walks, _, _ = self.build(feats)
        self.assertEqual(len(walks), 1)
        roads.walk_drive_ranges(walks, [{"n": [[60., 90., 0.], [60., 110., 0.]], "w": 3.}])
        self.assertEqual(len(walks), 1)
        self.assertGreater(roads._length(walks[0]["pts"]), .5)

    def test_wide_mapped_slab_reaches_adjacent_geo_tile_with_v2_off(self):
        from blockworker import _clip_mesh

        feats = self.features([[(260, 20), (260, 100)]], ["footway"],
                              surfaces=[(0, "concrete")], widths=[(0, 12.)])
        with mock.patch.dict(os.environ, {"BNE_MAPPED_FOOTPATHS": "on"}), mock.patch.object(sidewalks, "V2", False):
            walks = []
            roads.build_tile(geodesy.EnuFrame(LAT, LON), 0, 0, [feats], test_roads.flat, walks=walks, skin_margin=3.)
            self.assertTrue(walks)
            builder = sidewalks.Builder((0., 0., 0.), collision=True)
            for walk in walks:
                builder.add_walk(walk, roads.SIDEWALK["w"])
            for mesh in (builder, builder.col):
                p, t, uv, m = mesh.arrays()
                clipped = _clip_mesh((p, t, uv, [], m), (0., 0., 0.), [(0, 0), (256, 0), (256, 256), (0, 256)])
                self.assertIsNotNone(clipped)
                self.assertAlmostEqual(float(clipped[0][:, 0].max()), 256.)
                self.assertLess(float(clipped[0][:, 0].min()), 255.)

    def test_village_layout_and_backward_compatible_spec_encoding(self):
        spec = roads.Spec(10.8, "paved", True, "tertiary", False, lanes=2)
        with mock.patch.object(europewalks, "_locality", return_value=("Șerbănești", "village")):
            open_verges = europewalks.plan(spec, "RO", 24.69767, 44.32470, "", "", None, (.5, .5), True)
            known_path = europewalks.plan(spec, "RO", 24.69767, 44.32470, "", "right", 5.6, (.5, .5), True)
        self.assertEqual(open_verges.width, 5.2)
        self.assertFalse(open_verges.street.walks())
        self.assertEqual(known_path.width, 5.6)
        self.assertIsNone(known_path.street.left)
        self.assertGreater(known_path.street.right.setback, 0.)
        xy = np.c_[np.arange(8.) * grading.PROFILE_STEP, np.zeros(8)]
        grade = grading._plan(xy, np.zeros(len(xy)), open_verges)
        self.assertEqual(grade.road_half, 2.6)
        self.assertEqual(grade.half, 2.6 + grading.SHOULDER_M)

        data = json.loads(json.dumps(roads._spec_json(known_path)))
        self.assertEqual(roads.spec_from_json(data), known_path)
        del data["street"]
        self.assertEqual(roads.spec_from_json(data), known_path._replace(street=None))

    def test_parking_uses_extra_width_only_when_the_road_already_has_it(self):
        feats = self.features([[(20, 100), (175, 100)], [(20, 150), (175, 150)]],
                              ["secondary", "secondary"], widths=[(1, 12.)])
        feats.attrs["osm_lanes"] = np.array([2., 2.])
        estimated, mapped = roads.road_specs(feats, urban_fn=town)
        self.assertAlmostEqual(estimated.width, 6.6)
        self.assertEqual(estimated.street.parking, 0.)
        self.assertEqual(mapped.width, 12.)
        self.assertEqual(mapped.street.parking, 2.5)
        self.assertEqual(roads.lane_layout(mapped), (7., 2))

    def test_village_facades_choose_sides_and_profiles_independently(self):
        spec = roads.Spec(5.8, "paved", True, "secondary", False, lanes=2)
        centre = np.array([[0., 0.], [60., 0.]])
        walls = roadwidth.Walls([[0., 5., 60., 5.], [0., -10., 60., -10.]])
        frontage = roadwidth.verge_frontage(centre, walls, spec.width)
        raised, flush = europewalks.village_walks(spec, "FR", "", buildings=frontage)
        self.assertEqual((raised.setback, flush.setback), (0., 0.))
        self.assertGreater(raised.height, flush.height)
        self.assertEqual(flush.height, europewalks.LOW_EDGE_HEIGHT)
        spec = spec._replace(street=europewalks.Street(raised, flush, 0., True))
        extras = roads.extras(spec, np.c_[centre, np.zeros(2)], 7.8, country="FR")
        self.assertEqual([look["side"] for look, _, _ in extras if look["m"] == roads.LOW_GUTTER["m"]], [-1])
        self.assertEqual(europewalks.village_walks(spec, "FR", "no", buildings=frontage), (None, None))
        left, right = europewalks.village_walks(spec, "FR", "right", buildings=frontage)
        self.assertIsNone(left)
        self.assertEqual(right, flush)

    def test_romanian_through_road_needs_more_than_developed_land_cover(self):
        spec = roads.Spec(5.8, "paved", True, "secondary", False, lanes=2)
        open_verges = ((.03, .23, .55), (.10, .35, .46))
        built_side = ((.10, .58, .68), (0., .26, .42))
        self.assertEqual(europewalks.village_walks(spec, "RO", "", (1., 1.), True, open_verges), (None, None))
        left, right = europewalks.village_walks(spec, "RO", "", buildings=built_side)
        self.assertGreater(left.setback, 0.)
        self.assertIsNone(right)

    def test_measured_village_keeps_separately_mapped_sidewalk_out(self):
        class Widths:
            def frontage(self, ll, width):
                return ((.8, .8, .8), (.8, .8, .8))

            def widths(self, fid, ll):
                return None

        for country in ("FR", "RO"):
            for separate in (1, -1):
                with self.subTest(country=country, separate=separate):
                    feats = self.features([[(20, 100), (175, 100)]], ["residential"])
                    feats.attrs["osm_sidewalk"] = np.array(["both"])
                    feats.attrs["osm_sidewalk_" + ("left" if separate == 1 else "right")] = np.array(["separate"])
                    spec = roads.Spec(5.8, "paved", True, "residential", False, lanes=2)
                    left, right = europewalks.village_walks(spec, country, "both", buildings=Widths().frontage(None, 0))
                    self.assertIsNotNone(left)
                    self.assertIsNotNone(right)
                    spec = spec._replace(street=europewalks.Street(left, right, 0., True))
                    with mock.patch.object(europewalks, "country_for", return_value=country):
                        measured = roads._measured_widths(feats, [spec], Widths().widths)[0]
                    self.assertEqual([side for side, _ in measured.street.walks()], [-separate])
                    self.assertEqual(roads._separate_walk_sides(feats, 0)[1], (separate,))
                    self.assertEqual(measured.width, spec.width)

    def test_parallel_pieces_of_a_tertiary_street_need_oneway_evidence(self):
        feats = self.features([[(20, 100), (90, 100)], [(20, 111), (90, 111)]], ["tertiary"] * 2)
        feats.attrs["name"] = np.array(["Village road"] * 2)
        specs = [roads.Spec(5.2, "paved", True, "tertiary")] * 2
        self.assertEqual(roads.dual_carriageways(feats, specs), specs)
        paired = roads.dual_carriageways(feats, [spec._replace(oneway=True, dir=1) for spec in specs])
        self.assertTrue(all(sp.median is not None for sp in paired))

    def test_spanish_living_streets_are_one_level(self):
        spec = roads.Spec(6.5, "paved", True, "living_street", True)

        def walks(country, name="Calle Mayor", **kw):
            got = europewalks.plan(spec._replace(**kw), country, 2.17, 41.387, name, "both", None, (.8, .8), True)
            return [w for _, w in got.street.walks()]
        for k in range(12):             # (every surface the palette draws)
            es = walks("ES", f"Calle {k}")
            self.assertEqual(len(es), 2)
            for w in es:
                self.assertLessEqual(w.height, europewalks.LOW_EDGE_HEIGHT)
                self.assertNotIn(w.surface, europewalks.SINGLE_LEVEL_SURFACE)
        self.assertTrue(all(w.height > europewalks.LOW_EDGE_HEIGHT for w in walks("FR") + walks("ES", cls="residential")))

    def test_belgian_sidewalks_are_paved_with_slabs_pavers_or_sett(self):
        got = [europewalks.street_surface("BE", f"Straat {n}", "residential", 4.35, 50.85, "Brussel")
               for n in range(400)]
        self.assertEqual(set(got), {"slabs", "pavers", "stone"}, "never the fallback's asphalt")
        self.assertLess(got.count("stone"), 100, "sett is the exception")
        self.assertEqual(got, [europewalks.street_surface("BE", f"Straat {n}", "residential", 4.35, 50.85, "Brussel")
                               for n in range(400)], "stable per street")
        spec = roads.Spec(5.8, "paved", False, "secondary", False)
        walks = europewalks.village_walks(spec, "BE", "both")
        self.assertEqual({w.surface for w in walks}, {"pavers"})

    def test_divided_street_keeps_its_curbs_and_receives_the_surface_palette(self):
        feats = self.features([[(20, 100), (180, 100)], [(180, 130), (20, 130)]], ["secondary"] * 2)
        feats.attrs["name"] = np.array(["Divided street"] * 2)
        with mock.patch.object(europewalks, "street_surface", return_value="pavers"):
            walks, _, carriageways = self.build(feats)
        self.assertTrue(all(sp.median is not None and sp.street is None for _, sp, _, _ in carriageways))
        ordinary = [w for w in walks if "pts" in w and not w.get("median")]
        self.assertTrue(ordinary)
        self.assertTrue(all(w["surface"] == "pavers" and w["europe"] for w in ordinary))

    def test_frontage_paves_setbacks_but_avoids_a_drive_and_a_planted_island(self):
        frame = geodesy.EnuFrame(49.02, 7.8)
        walk = {"pts": np.array([[0., 3.75, 0.], [36., 3.75, 0.]]),
                "side": 1, "w": 1.5, "surface": "pavers", "mapped": True}
        house = np.array([[0., 5.7], [12., 5.7], [12., 8.], [0., 8.]])
        set_back = house + [24., 4.]
        # The little flowerbed is fully inside one connector quad.
        coords = np.array([[15., 5.8], [24., 5.8], [24., 8.], [15., 8.], [15., 5.8],
                           [19.8, 4.95], [20.1, 4.95], [20.1, 5.10], [19.8, 5.10], [19.8, 4.95]])
        lat, lon, _ = frame.enu_to_geodetic(coords[:, 0], coords[:, 1], 0.)
        lots = mapgeom.Features("land_use", np.array(["a", "b"]), np.full(2, mapgeom.POLYGON, np.uint8),
                               np.arange(3), np.arange(3), np.array([0, 5, 10]), np.c_[lon, lat],
                               attrs={"class": np.array(["parking", "flowerbed"])})
        road = [("r", roads.Spec(6., "paved", True, "residential"), np.array([[0., 0., 0.], [40., 0., 0.]]), 7.8)]
        drive = {"n": [[4.5, 0., 0.], [4.5, 8., 0.]], "w": 1.}
        chunks = streetfront.chunks(frame, [walk], [house, set_back], [lots], road, [drive], (-10, -10, 50, 20))
        # The shallow frontage joins the parking lot and the deeper frontage on
        # the same sidewalk, while the drive, sidewalk and flowerbed stay clear.
        import polygon
        points = np.array([[2., 4.75], [14.1, 5.1], [19.6, 5.025], [34., 9.5],
                           [4.5, 4.8], [19.95, 5.025], [5., 4.2], [18., 6.5]])
        hits = [(c["m"], polygon.contains_points(np.asarray(c["poly"]), points)) for c in chunks]
        np.testing.assert_array_equal(np.sum([mask for _, mask in hits], axis=0), [1, 1, 1, 1, 0, 0, 0, 0])
        self.assertEqual({m for m, mask in hits if mask.any()}, {"bne_eu_walk_pavers"})

        service = ("a", roads.Spec(2.5, "paved", True, "service"), np.array([[22., 0., 0.], [22., 7., 0.]]), 7.8)
        with mock.patch.object(roads, "ROADS_IN_GROUND", True):
            chunks = streetfront.chunks(frame, [walk], [house, set_back], [lots], road + [service], [],
                                        (-10, -10, 50, 20))
        access, = [c for c in chunks if "poly" not in c]
        self.assertEqual(access["w"], service[1].width)
        np.testing.assert_array_equal(np.asarray(access["n"])[:, 0], 22.)
        self.assertGreaterEqual(access["n"][0][1], 3.)
        self.assertGreaterEqual(access["n"][-1][1], 5.8)
