import os
import sys
import tempfile
import threading
import unittest
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import furniture
import mapgeom
import pathlayout
import pedestrianlighting as lighting
from test_roads import FRAME, LAT, LON, features, flat
from test_worldprops import FakeMD, box


class PathLightingTest(unittest.TestCase):
    def setUp(self):
        switch = patch.dict(os.environ, BNE_STANDALONE_PATHS="on")
        switch.start()
        self.addCleanup(switch.stop)

    def route(self, cls="cycleway", tag="yes"):
        f = features([[(-100, 20), (100, 20), (100, 100)]], [cls], widths=[(0, 4.0)])
        f.attrs["osm_way_lit"] = np.array([tag])
        return f

    def rows(self, f, bounds=(-110, -10, 130, 120), **overrides):
        kwargs = dict(
            parts=pathlayout.parts(FRAME, bounds, [f]),
            cells=[f],
            frame=FRAME,
            box=bounds,
            md=FakeMD({}),
            elev=flat,
            props=[],
            mapped=[],
            rings=[],
            clearance=None,
            road_rows=[],
            country_at=lambda *args: None,
        )
        kwargs.update(overrides)
        return lighting.tile_rows(**kwargs)

    def test_clipping_a_path_does_not_restart_its_lamp_spacing_at_a_tile_edge(self):
        west, east, whole = (-210, -20, 0, 60), (0, -20, 210, 60), (-210, -20, 210, 60)
        f = features([[(-205, 20), (80, 20), (205, 48)], [(-155, 22), (-90, 22)]], ["footway", "residential"])
        f.attrs["osm_way_lit"] = np.array(["yes", "no"])
        rows = self.rows(f, whole)
        xs = [r[1] for r in rows if r[0] == furniture.G_LAMP]
        self.assertTrue(any(x < -155 for x in xs) and any(x > 0 for x in xs))
        self.assertFalse(any(-155 <= x <= -90 for x in xs))
        self.assertCountEqual(rows, self.rows(f, west) + self.rows(f, east))

    def test_layercake_revision_refreshes_path_lighting_in_memory(self):
        import mapcells
        import mapdata
        import osmtagshards

        key = mapcells.cell_of(LAT, LON)
        path = features([[(-100, 20), (100, 20)]], ["footway"])
        path.attrs["src_record"] = np.array(["w42@1"])
        arrays = dict(path.to_arrays(""), provenance="{}")
        with tempfile.TemporaryDirectory() as cache, patch.object(osmtagshards, "ON", False):
            md = mapdata.MapData(cache, fetcher=object())
            self.addCleanup(md.close)
            md.rail_tags = md.lane_tags = md.drive_tags = None
            md.layer_arrays = lambda *args: (arrays, True)
            source = md._layercake()
            with patch.object(source, "known_build", return_value="layercake:v1") as build, \
                    patch.object(source, "versioned_cell", return_value=(({42: {"lit": "no"}}, []), "v1", None)) as read:
                old = md.cell(key, ("roads",)).layers["roads"]
                self.assertEqual(self.rows(old), [])
                self.assertIs(md.layer_unkept(key, "roads"), old)
                build.return_value = "layercake:v2"
                read.return_value = (({42: {"lit": "yes"}}, []), "v2", None)
                self.assertTrue(self.rows(md.layer_unkept(key, "roads")))
                new = md.cell(key, ("roads",)).layers["roads"]
                self.assertTrue(self.rows(new))
                self.assertIs(md.cell(key, ("roads",)).layers["roads"], new)
                self.assertEqual(self.rows(old), [])

                # A pin that changes during the read must not publish v3 as v4.
                def repin(*args):
                    build.return_value = "layercake:v4"
                    return (({42: {"lit": "yes"}}, []), "v3", None)

                build.return_value = "layercake:v3"
                read.side_effect = repin
                provisional = md.cell(key, ("roads",)).layers["roads"]
                self.assertIn("_bnge_fallback", vars(provisional))
                read.side_effect = None
                read.return_value = (({42: {"lit": "no"}}, []), "v4", None)
                self.assertEqual(self.rows(md.cell(key, ("roads",)).layers["roads"]), [])

    def test_vegetation_cache_follows_the_lighting_tag_at_a_post(self):
        import geodesy
        import vegetation
        import mapdata
        import osmtagshards
        import osmtags
        import time
        from test_vegetation import FakeMapData, KEY

        md = FakeMapData()
        md.cd.layers["roads"] = None
        trees = vegetation.Vegetation(md).cell(KEY)
        trees = trees.take(trees.kind == vegetation.KIND_TREE)
        lon, lat = md.lonlat(100, 100)
        tree = np.argmin(np.hypot(trees.lon - lon, trees.lat - lat))
        frame = geodesy.EnuFrame(trees.lat[tree], trees.lon[tree])
        # Put a lamp on the trunk, with the path itself clear of it.
        phase = (0.25 + 0.5 * furniture._h01("walk", "lighting")) * 20.0
        la, lo, _ = frame.enu_to_geodetic(np.array([-phase - 20.0, 100.0]), np.full(2, -1.45), 0.0)
        path = mapgeom.build("roads", np.array(["walk"]), [(mapgeom.LINE, [[np.column_stack((lo, la))]])])
        path.attrs["class"] = np.array(["footway"])
        md.cd.layers["roads"] = path
        path.attrs["src_record"] = np.array(["w42@1"])
        with tempfile.TemporaryDirectory() as cache, patch.object(osmtagshards, "ON", False):
            counts = []
            for revision, tag in [("week1", "no"), ("week2", "yes"), ("week1", "no")]:
                source = mapdata.MapData(cache, fetcher=object(), release=md.release)
                self.addCleanup(source.close)
                pin = Path(source.raw_dir, osmtags.OsmTags.DIR, "pinned")
                pin.parent.mkdir(parents=True, exist_ok=True)
                pin.write_text(f'"{revision}"\n100\n{time.time()}\n')
                # Only the map features and Parquet rows are synthetic. Version selection,
                # tag joining and the vegetation cache all use their production paths.
                with patch.object(source._layercake(), "_cell", return_value=({42: {"lit": tag}}, [])):
                    source._osm_join(KEY, path, "demand")
                reader = vegetation.Vegetation(source, cache)
                self.assertEqual(reader.ready(KEY), len(counts) == 2)
                with patch.object(source, "cell", side_effect=md.cell), patch.object(source, "cells", None):
                    warm = reader.cell(KEY)
                    cold = vegetation.Vegetation(source).cell(KEY)
                for field in fields(cold):
                    np.testing.assert_array_equal(getattr(warm, field.name), getattr(cold, field.name))
                self.assertEqual(warm.rs, cold.rs)
                counts.append(np.count_nonzero(warm.kind == vegetation.KIND_TREE))
            self.assertEqual(counts[0], counts[1] + 1)
            self.assertEqual(counts[0], counts[2])

    def test_existing_lamps_and_buildings_take_priority(self):
        f = self.route()
        bounds = (-110, -10, 130, 120)
        rows = self.rows(f, bounds)
        posts = [r for r in rows if r[0] == furniture.G_LAMP]
        self.assertGreater(len(posts), 4)
        split = self.rows(f, (-110, -10, 0, 120)) + self.rows(f, (0, -10, 130, 120))
        self.assertCountEqual(rows, split)
        a, b, c = posts[:3]
        filtered = self.rows(f, mapped=[a], props=[b], rings=[np.array(box(*c[1:3], 4, 4))])
        self.assertGreater(len(filtered), 0)
        for post in (a, b, c):
            self.assertNotIn(post, filtered)

    def test_failed_shore_lookup_keeps_default_verge_and_retries(self):
        import revisit
        f = self.route()
        expected = self.rows(f)
        self.assertTrue(expected)
        md = FakeMD({})
        with patch.object(md, "cell", side_effect=OSError("water unavailable")), revisit.scope() as attempt:
            self.assertEqual(self.rows(f, md=md), expected)
        self.assertFalse(attempt.complete)

    def test_unknown_negative_and_conditional_tags(self):
        for value in ("no", "", "automatic", "yes;no"):
            f = self.route(tag=value)
            f.attrs["osm_lit"] = np.array(["yes"])
            self.assertEqual(self.rows(f), [])

    def test_merged_ways_use_their_own_light_tags_after_cell_round_trip(self):
        import osmtags

        f = features([[(0, 0), (100, 0), (100, 100)]], ["pedestrian"])
        f.attrs["src_record"] = np.array(["w337675417@5"])
        f.rules["src_ways"] = mapgeom.rule_table(
            [
                (0, "w1@1", [0.0, 0.22289]),
                (0, "w276088773@11", [0.22289, 0.59205]),
                (0, "w337675417@5", [0.59205, 1.0]),
            ]
        )
        osmtags.join(f, {276088773: {"lit": "yes"}, 1: {"lit": "no"}})
        f = mapgeom.Features.from_arrays("roads", f.to_arrays(""), "")
        rows = self.rows(f, (-5, -5, 120, 110))
        posts = [r for r in rows if r[0] == furniture.G_LAMP]
        self.assertGreaterEqual(len(posts), 3)
        for _, x, y, *_ in posts:
            station = x if y < 5 else 100 + y
            self.assertTrue(0.22289 * 200 <= station < 0.59205 * 200)
        # Reversing the tags on the longest and middle ways must not flood the segment.
        osmtags.join(f, {337675417: {"lit": "yes"}, 276088773: {"lit": "no"}})
        rows = self.rows(f, (-5, -5, 120, 110))
        self.assertTrue(rows)
        self.assertTrue(all(r[2] > 18 for r in rows if r[0] == furniture.G_LAMP))

    def test_shore_side_is_dry_and_faces_the_path_in_either_direction(self):
        points = box(0, -30, 300, 40)
        ring = np.array([[lon, lat] for x, y in points for lat, lon, _ in [FRAME.enu_to_geodetic(x, y, 0)]])
        lake = mapgeom.build("water", np.array(["lake"]), [(mapgeom.POLYGON, [[ring]])])
        lake.attrs["subtype"] = np.array(["lake"])
        md = FakeMD({"water": lake})
        bounds = (-110, -60, 110, 30)
        for start, end in [(-100, 100), (100, -100)]:
            f = features([[(start, 0), (end, 0)]], ["pedestrian"], widths=[(0, 4.0)])
            f.attrs["osm_way_lit"] = np.array(["yes"])
            rows = self.rows(f, bounds, md=md)
            self.assertTrue(rows)
            for post in (row for row in rows if row[0] == furniture.G_LAMP):
                lens = furniture.lamp_lenses([post])[0]
                self.assertAlmostEqual(post[2], -2.75, delta=0.05)
                self.assertGreater(lens[2], post[2])
            split = self.rows(f, (-110, -60, 0, 30), md=md) + self.rows(f, (0, -60, 110, 30), md=md)
            self.assertCountEqual(rows, split)

    def test_road_builders_emit_the_same_lamps_only_for_enabled_lit_paths(self):
        import blockworker
        import earthd
        import osmtags
        import roads
        from test_blockworker import FakeMapData, FakeDem, GermanRoutesTest

        with tempfile.TemporaryDirectory() as directory:
            for cls in pathlayout.WIDTH:
                f = features([[(10, 64), (220, 64)]], [cls], widths=[(0, 4.0)])
                f.attrs["src_record"] = np.array(["w100@1"])
                osmtags.join(f, {100: {"lit": "yes"}})
                xy = pathlayout.parts(FRAME, (0, 0, 256, 256), [f])[0].xy
                md = FakeMapData(f, roads.cells_of_tile(FRAME, 0, 0)[0])
                state = SimpleNamespace(
                    md=md,
                    dem=FakeDem(),
                    widths=None,
                    surface=None,
                    airports=None,
                    sea=None,
                    lock=threading.Lock(),
                    cache_dir=directory,
                    bridges={},
                    anchor=lambda *args: (None, None),
                )
                ns = GermanRoutesTest().server((LAT, LON), directory, False, "off")
                ns.mapdata, ns.buildings, ns.towns_on = md, True, False
                ns.ground = lambda frame, lat, lon, heights, grader=None: heights
                ns.country = lambda a: None
                for setting in ("off", "on"):
                    with (
                        self.subTest(cls=cls, setting=setting),
                        patch.dict(os.environ, BNE_STANDALONE_PATHS=setting),
                        patch.object(blockworker, "_s", state),
                    ):
                        result = blockworker._tile_parts(
                            lambda *a: None,
                            FRAME,
                            (0, 0),
                            15,
                            None,
                            buildings=True,
                            left_hand=False,
                            mph=False,
                            gas_stations=False,
                            buried=0.0,
                            lamp_region=None,
                            country=None,
                            q=None,
                            rkey=("test",),
                            centre=(LAT, LON),
                        )
                        with patch.object(roads, "write_tile", return_value=(None, 0)) as write:
                            earthd.Server.build_roads_tile(ns, 1, 0, 0)

                        def lamps(rows):
                            return [
                                r for r in rows if r[0] in (furniture.G_LAMP, furniture.G_LENS, furniture.G_GLOW)
                            ]

                        output = lamps(result.props)
                        self.assertEqual(lamps(write.call_args.args[10]), output)
                        self.assertEqual(bool(output), setting == "on")
                        for post in (row for row in output if row[0] == furniture.G_LAMP):
                            self.assertAlmostEqual(post[2] - xy[0, 1], 2.75, delta=0.05)
                            self.assertAlmostEqual(post[4], 270.0, delta=0.1)
                            self.assertEqual(post[6], lighting.PROFILES[cls][1])
