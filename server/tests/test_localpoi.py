"""Local points of interest outside the parks (localpoi.py)."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import furniture
import localpoi
import mapgeom
import picnicsource
from test_picnic import PlaceTest as _PicnicBase, _square


class FakeClearance:
    """RoadClearance stand-in: a rectangle x < 'wall' is the carriageway."""

    def __init__(self, wall):
        self.wall = wall
        self.calls = 0

    def clear(self, row):
        self.calls += 1
        return row[1] > self.wall


class FakeRoad:
    """RoadClearance stand-in with one carriageway: the segment a-b (its a / b arrays are what face_road reads)."""

    def __init__(self, a, b):
        self.a = np.array([[a[0], a[1], 0.0]])
        self.b = np.array([[b[0], b[1], 0.0]])

    def clear(self, row):
        return True


@mock.patch.dict(os.environ, {"BNE_LOCALPOI": "on"})
class LocalPoiTest(_PicnicBase):
    def lp(self, land=None, infra=None, osm=None, bld=None, box=(0.0, 0.0, 100.0, 100.0), clearance=None, country=None):
        return localpoi.rows(self.frame, (lambda key: infra) if infra is not None else None,
                             (lambda key: land) if land is not None else None, box,
                             lambda la, lo: np.full(np.shape(la), 5.0),
                             (lambda keys: [osm]) if osm is not None else None,
                             (lambda key: bld) if bld is not None else None, clearance=clearance, country=country)

    def osm_rows(self, *spots):
        """spots: (osm id, leisure, amenity, tourism, x, y[, historic])."""
        return picnicsource.features_of([(sp[0], sp[1], sp[2], sp[3], self._wkb(sp[4], sp[5]), *(tuple(sp[6:]) + (None, None))[:2])
                                         for sp in spots])

    def groups(self, rows):
        return [r[0] for r in rows]

    def test_a_forest_table_outside_a_park_is_drawn(self):
        osm = self.osm_rows((1, "picnic_table", None, None, 40.0, 40.0))
        got = self.lp(osm=osm)
        self.assertEqual(self.groups(got), ["lp_table"])
        self.assertAlmostEqual(got[0][1], 40.0, delta=0.05)
        self.assertEqual(got[0][6], localpoi.HEIGHT["lp_table"])
        self.assertAlmostEqual(got[0][3], 5.0, delta=0.02)

    def test_a_table_in_a_park_is_picnic_pys(self):
        park = self.feats([("park-1", mapgeom.POLYGON, [_square(0, 0, 80, 80)], "park", {"leisure": "park"})])
        osm = self.osm_rows((1, "picnic_table", None, None, 40.0, 40.0))
        self.assertEqual(self.lp(land=park, osm=osm), [])
        self.assertEqual(self.groups(self.rows(park, osm=osm)), ["picnictable", "picnicgrill"])

    def test_a_picnic_site_point_gets_one_table_unless_a_mapped_one_is_near(self):
        site = self.osm_rows((1, None, None, "picnic_site", 40.0, 40.0))
        self.assertEqual(self.groups(self.lp(osm=site)), ["lp_table"])
        both = self.osm_rows((1, None, None, "picnic_site", 40.0, 40.0), (2, "picnic_table", None, None, 50.0, 40.0))
        got = self.lp(osm=both)
        self.assertEqual(self.groups(got), ["lp_table"])
        self.assertAlmostEqual(got[0][1], 50.0, delta=0.05)         # the mapped one, not the site's

    def test_a_picnic_area_polygon_gets_a_few_tables(self):
        site = self.feats([("site-1", mapgeom.POLYGON, [_square(10, 10, 60, 60)], "land", {"tourism": "picnic_site"})])
        got = self.lp(land=site)
        self.assertGreaterEqual(len(got), 1)
        self.assertLessEqual(len(got), localpoi.SITE_MAX)
        self.assertTrue(all(r[0] == "lp_table" and 10.0 < r[1] < 60.0 and 10.0 < r[2] < 60.0 for r in got))

    def test_two_points_of_one_table_are_one_table(self):
        osm = self.osm_rows((1, "picnic_table", None, None, 40.0, 40.0), (2, "picnic_table", None, None, 41.5, 40.0))
        self.assertEqual(self.groups(self.lp(osm=osm)), ["lp_table"])

    def test_a_shelter_is_a_hut_and_swallows_its_table(self):
        osm = self.osm_rows((1, None, "shelter", None, 40.0, 40.0), (2, "picnic_table", None, None, 41.0, 40.0))
        self.assertEqual(self.groups(self.lp(osm=osm)), ["lp_altan"])

    def test_a_shelter_at_a_bus_stop_is_the_stops(self):
        osm = self.osm_rows((1, None, "shelter", None, 40.0, 40.0))
        stop = self.feats([("stop-1", mapgeom.POINT, [[[50.0, 40.0]]], "bus_stop", None)])
        self.assertEqual(self.lp(osm=osm, infra=stop), [])
        far = self.feats([("stop-1", mapgeom.POINT, [[[90.0, 40.0]]], "bus_stop", None)])
        self.assertEqual(self.groups(self.lp(osm=osm, infra=far)), ["lp_altan"])

    def test_a_huge_shelter_polygon_is_not_a_hut(self):
        big = self.feats([("sh-1", mapgeom.POLYGON, [_square(10, 10, 40, 40)], "shelter", {"amenity": "shelter"})])
        self.assertEqual(self.lp(infra=big), [])

    def test_a_fire_pit_and_an_outside_grill(self):
        osm = self.osm_rows((1, "firepit", None, None, 30.0, 30.0), (2, None, "bbq", None, 60.0, 60.0))
        got = self.lp(osm=osm)
        self.assertEqual(sorted(self.groups(got)), ["lp_firepit", "picnicgrill"])

    def test_a_spot_inside_a_building_is_left_out(self):
        osm = self.osm_rows((1, "firepit", None, None, 40.0, 40.0))
        bld = self.footprint("house-1", [_square(30, 30, 50, 50)])
        self.assertEqual(self.lp(osm=osm, bld=bld), [])

    def test_a_spot_on_the_carriageway_is_moved_off_it_or_dropped(self):
        osm = self.osm_rows((1, "picnic_table", None, None, 40.0, 40.0))
        moved = self.lp(osm=osm, clearance=FakeClearance(41.5))
        self.assertEqual(self.groups(moved), ["lp_table"])
        self.assertGreater(moved[0][1], 41.5)
        self.assertLessEqual(np.hypot(moved[0][1] - 40.0, moved[0][2] - 40.0), localpoi.SHIFT_MAX_M + 1e-6)
        self.assertEqual(self.lp(osm=osm, clearance=FakeClearance(60.0)), [])

    def test_a_clear_spot_stays_put(self):
        osm = self.osm_rows((1, "picnic_table", None, None, 40.0, 40.0))
        got = self.lp(osm=osm, clearance=FakeClearance(0.0))
        self.assertEqual((got[0][1], got[0][2]), (40.0, 40.0))

    def test_a_spot_past_the_tile_is_left_to_its_own_tile(self):
        osm = self.osm_rows((1, "picnic_table", None, None, 140.0, 40.0))
        self.assertEqual(self.lp(osm=osm), [])

    def test_a_roadside_cross_faces_the_road_and_a_shrine_is_a_column(self):
        osm = self.osm_rows((1, None, None, None, 40.0, 40.0, "wayside_cross"),
                            (2, None, None, None, 70.0, 40.0, "wayside_shrine"))
        road = FakeRoad((0.0, 30.0), (100.0, 30.0))              # south of the cross: it looks towards -Y
        got = self.lp(osm=osm, clearance=road, country="CZ")
        self.assertEqual(len(got), 2)
        cross = [r for r in got if r[0] in localpoi.CROSS_GROUPS]
        shrine = [r for r in got if r[0] == localpoi.G_SHRINE]
        self.assertEqual(len(cross), 1)
        self.assertEqual(len(shrine), 1)
        self.assertAlmostEqual(cross[0][4] % 360.0, 0.0, delta=0.2)
        north = FakeRoad((0.0, 60.0), (100.0, 60.0))               # north: the front must turn to +Y
        again = self.lp(osm=osm, clearance=north, country="CZ")
        self.assertAlmostEqual([r for r in again if r[0] in localpoi.CROSS_GROUPS][0][4], 180.0, delta=0.2)
        east = FakeRoad((60.0, 0.0), (60.0, 100.0))               # to the east: local -Y must point to +X (yaw 90)
        right = self.lp(osm=osm, clearance=east, country="CZ")
        self.assertAlmostEqual([r for r in right if r[0] in localpoi.CROSS_GROUPS][0][4], 90.0, delta=0.2)

    def test_a_cross_in_a_park_is_still_drawn_and_two_close_crosses_are_one(self):
        park = self.feats([("park-1", mapgeom.POLYGON, [_square(0, 0, 80, 80)], "park", {"leisure": "park"})])
        osm = self.osm_rows((1, None, None, None, 40.0, 40.0, "wayside_cross"),
                            (2, None, None, None, 41.5, 40.0, "wayside_cross"))
        got = self.lp(land=park, osm=osm)
        self.assertEqual(len(got), 1)

    def test_a_cross_with_no_road_near_still_gets_a_yaw(self):
        osm = self.osm_rows((1, None, None, None, 40.0, 40.0, "wayside_cross"))
        got = self.lp(osm=osm, clearance=FakeRoad((0.0, 500.0), (100.0, 500.0)))
        self.assertEqual(len(got), 1)
        self.assertTrue(0.0 <= got[0][4] < 360.0)

    def test_off_switch(self):
        osm = self.osm_rows((1, "picnic_table", None, None, 40.0, 40.0))
        for value in ("off", "", "0"):
            with mock.patch.dict(os.environ, {"BNE_LOCALPOI": value}):
                self.assertEqual(self.lp(osm=osm), [])
        with mock.patch.dict(os.environ):
            del os.environ["BNE_LOCALPOI"]
            self.assertFalse(localpoi.enabled())            # (experimental: off unless asked for)
            self.assertEqual(self.lp(osm=osm), [])

    def test_a_neighbour_past_the_tiles_edge_counts(self):
        """A picnic site beside the edge with its mapped table in the next tile gets none of its own."""
        osm = self.osm_rows((1, None, None, "picnic_site", 95.0, 50.0), (2, "picnic_table", None, None, 105.0, 50.0))
        self.assertEqual(self.lp(osm=osm), [])
        self.assertEqual(len(self.lp(osm=osm, box=(100.0, 0.0, 200.0, 100.0))), 1)

    def test_the_order_of_the_rows_does_not_choose(self):
        spots = [(k, "picnic_table", None, None, 40.0 + k, 40.0) for k in (1, 2, 3)]
        self.assertEqual(self.lp(osm=self.osm_rows(*spots)), self.lp(osm=self.osm_rows(*spots[::-1])))

    def test_an_outside_grill_keeps_off_the_road(self):
        osm = self.osm_rows((5, None, "bbq", None, 40.0, 40.0))
        self.assertEqual(len(self.lp(osm=osm, clearance=FakeClearance(30.0))), 1)
        self.assertEqual(self.lp(osm=osm, clearance=FakeClearance(60.0)), [])

    def test_a_moved_spot_stands_on_the_ground_where_it_went(self):
        osm = self.osm_rows((1, "picnic_table", None, None, 40.0, 40.0))
        found = localpoi.candidates(self.frame, None, None, (0.0, 0.0, 100.0, 100.0), lambda keys: [osm])
        spots = localpoi.plan(*found[:3], (0.0, 0.0, 100.0, 100.0))

        def slope(la, lo):          # the ground rises 1 m a metre eastwards
            return np.asarray(self.frame.geodetic_to_enu(la, lo, np.zeros(np.shape(la)))[0], np.float64)
        (_, x, _, z, *_), = localpoi.settle(spots, slope, self.frame, FakeClearance(41.5))
        self.assertGreater(x, 41.5)
        self.assertAlmostEqual(z, x, delta=0.05)


class SourceAndCatalogTest(unittest.TestCase):
    def test_osm_marks_of_the_new_classes(self):
        self.assertEqual(picnicsource._mark(None, "shelter", None, wide=True)[0], "shelter")
        self.assertEqual(picnicsource._mark("firepit", None, None, wide=True)[0], "firepit")
        self.assertIsNone(picnicsource._mark("bench", "bench", None, wide=True))
        for row in (("firepit", None, None), (None, "shelter", None)):      # (picnic.py's own rows: as ever)
            self.assertIsNone(picnicsource._mark(*row))
        # picnic.py must not take them: it only draws tables, sites and grills
        import picnic

        class F:
            attrs = {"class": np.array(["shelter"]), "tags": np.array(['{"amenity": "shelter"}'])}
        self.assertIsNone(picnic.marked(F(), 0))

    def test_wayside_marks_of_the_osm_rows(self):
        self.assertEqual(picnicsource._mark(None, None, None, "wayside_cross", wide=True)[0], "wayside_cross")
        self.assertEqual(picnicsource._mark(None, None, None, "Wayside_Shrine", wide=True)[0], "wayside_shrine")
        self.assertEqual(picnicsource._mark(None, None, None, "memorial", "Pomník padlým", wide=True)[1],
                         {"historic": "memorial", "description": "Pomník padlým"})
        self.assertEqual(picnicsource._mark(None, None, None, "monument", wide=True)[0], "monument")
        self.assertIsNone(picnicsource._mark(None, None, None, "ruins", wide=True))
        import picnic

        class F:
            attrs = {"class": np.array(["wayside_cross"]), "tags": np.array(['{"historic": "wayside_cross"}'])}
        self.assertIsNone(picnic.marked(F(), 0))
        self.assertEqual(localpoi._kind(F(), 0), "wayside_cross")

    def test_the_cross_a_country_puts_up(self):
        counts = {g: 0 for g in localpoi.CROSS_GROUPS}
        for i in range(3000):
            counts[localpoi.cross_group(f"id{i}", "CZ")] += 1
        self.assertGreater(counts[localpoi.G_CROSS_STONE], 0.6 * 3000)
        self.assertEqual(localpoi.cross_group("w123", "CZ"), localpoi.cross_group("w123", "cz"))
        pl = {g: 0 for g in localpoi.CROSS_GROUPS}
        for i in range(3000):
            pl[localpoi.cross_group(f"id{i}", "PL")] += 1
        self.assertGreater(pl[localpoi.G_CROSS_WOOD], pl[localpoi.G_CROSS_STONE])
        self.assertIn(localpoi.cross_group("x", None), localpoi.CROSS_GROUPS)

    def test_collision_boxes_are_registered(self):
        for group in (localpoi.G_TABLE, localpoi.G_ALTAN, localpoi.G_FIREPIT, *localpoi.CROSS_GROUPS, localpoi.G_SHRINE):
            self.assertIn(group, furniture.COLLISION_BOXES)
            self.assertEqual(furniture.COLLISION_BOXES[group][0], localpoi.HEIGHT[group])

    def test_catalog_and_models(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        lua = os.path.join(root, "mod", "beamng_earth", "lua", "ge", "extensions", "beamngEarth", "trees.lua")
        with open(lua, encoding="utf-8") as f:
            source = f.read()
        shapes = os.path.join(root, "mod", "beamng_earth", "levels", "beamng_earth", "art", "shapes", "beamngEarth",
                              "localpoi")
        for group, model in (("lp_table", "bne_lp_table_forest"), ("lp_altan", "bne_lp_altan"),
                             ("lp_firepit", "bne_lp_firepit"), ("lp_cross_stone", "bne_lp_cross_stone"),
                             ("lp_cross_wood", "bne_lp_cross_wood"), ("lp_cross_metal", "bne_lp_cross_metal"),
                             ("lp_shrine", "bne_lp_shrine_column")):
            self.assertIn(f"M.CATALOG.{group} = {{ {{ LP .. '{model}', {localpoi.HEIGHT[group]} }} }}", source)
            self.assertTrue(os.path.exists(os.path.join(shapes, model + ".dae")), model)
        with open(os.path.join(shapes, "main.materials.json"), encoding="utf-8") as f:
            materials = json.load(f)
        # no picture of our own: the game's textures by their path (DDS: a PNG would go through the engine's cooker)
        maps = [v for m in materials.values() for v in m["Stages"][0].values() if isinstance(v, str)]
        self.assertEqual(len([m for m in materials.values() if "baseColorMap" in m["Stages"][0]]), 7)
        for path in maps:
            self.assertTrue(path.startswith("/assets/materials/tileable/") and path.endswith(".dds"), path)
        self.assertEqual([f for f in os.listdir(shapes) if not f.endswith((".dae", ".materials.json"))], [])
        sys.path.insert(0, os.path.join(root, "tools"))
        import make_localpoi_models
        self.assertEqual(materials, make_localpoi_models.materials_json())


class WideRowsTest(unittest.TestCase):
    """The source's wide rows (Source(wide=True)) and the narrow ones beside them."""
    ROW = (7, None, None, None, b"\x01", "memorial", "Pomn\u00edk padl\u00fdm")

    class Remote:
        def __init__(self, d):
            self.cache_dir = d

    class Key:
        z, x, y = 14, 1, 2

    def test_the_kept_rows_hold_history_and_description(self):
        with tempfile.TemporaryDirectory() as d:
            remote, key = self.Remote(d), self.Key()
            picnicsource._rows_save(remote, key, [self.ROW], True)
            self.assertEqual(picnicsource._rows_load(remote, key, True), [self.ROW])
            self.assertIsNone(picnicsource._rows_load(remote, key))         # (picnic.py's rows are another file)
            picnicsource._rows_save(remote, key, [self.ROW[:5]])
            self.assertEqual(picnicsource._rows_load(remote, key), [self.ROW[:5]])
            self.assertEqual(picnicsource._rows_load(remote, key, True), [self.ROW])

    def source(self, wide):
        reader = mock.Mock(raw_dir="/nowhere")
        return picnicsource.Source(reader, None, wide=wide)

    def test_a_published_cell_never_answers_for_the_wide_rows(self):
        """The published f:picnic rows have no historic column: taken, every cross and memorial there was missing."""
        import cip
        with mock.patch.object(cip, "any_reader", return_value=object()), \
                mock.patch.object(cip, "side_json", return_value=[]) as side:
            self.assertEqual(len(self.source(False)._cell(self.Key(), "demand")), 0)
            self.assertEqual(side.call_count, 1)
            wide = self.source(True)
            wide._down = True
            self.assertIsNone(wide._cell(self.Key(), "demand"))
            self.assertEqual(side.call_count, 1)

    def test_a_file_without_the_columns_reads_as_empty_ones(self):
        import duckdb
        groups = {0: {"cols": {c: [] for c in ("id", "leisure", "amenity", "tourism", "bbox", "geometry")}}}
        for have, crosses in ((False, 0), (True, 1)):
            if have:
                groups[0]["cols"].update(historic=[], description=[], building=[])
            _want, extra, mark = self.source(True)._select(groups)
            con = duckdb.connect()
            con.execute("CREATE TABLE t (id BIGINT, leisure VARCHAR, amenity VARCHAR, tourism VARCHAR"
                        + (", historic VARCHAR, description VARCHAR, building VARCHAR" if have else "") + ")")
            pad = ", NULL, NULL, NULL" if have else ""
            con.execute(f"INSERT INTO t VALUES (1, 'picnic_table', NULL, NULL{pad}), (2, NULL, 'shelter', NULL{pad})")
            if have:
                con.execute("INSERT INTO t VALUES (3, NULL, NULL, NULL, 'wayside_cross', 'x', NULL), "
                            "(4, NULL, 'shelter', NULL, NULL, NULL, 'yes')")
            rows = con.execute(f"SELECT id, leisure, amenity, tourism{extra} FROM t WHERE {mark} ORDER BY id").fetchall()
            self.assertEqual([r[0] for r in rows], [1, 2] + [3] * crosses)
            self.assertTrue(all(len(r) == 6 for r in rows))
        want, extra, mark = self.source(False)._select(groups)
        self.assertEqual((want, extra), ({"id", "leisure", "amenity", "tourism", "bbox"}, ""))
        self.assertNotIn("historic", mark)

    def test_the_switch_decides_the_width(self):
        for value, wide in (("on", True), ("off", False)):
            with mock.patch.dict(os.environ, {"BNE_LOCALPOI": value}):
                self.assertIs(self.source(None).wide, wide)


if __name__ == "__main__":
    unittest.main()
