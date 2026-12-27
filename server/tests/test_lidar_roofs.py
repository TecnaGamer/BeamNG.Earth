"""tools/build_lidar_roofs.py: the shape, height and roof rise read from a surface model minus a terrain model, on roofs
of known shape; nothing is said where the data cannot say it; and the shards come out in the format lod2roofs reads."""
import math
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "server"))
import build_lidar_roofs as br  # noqa: E402
import lod2roofs as lr  # noqa: E402

H, W = 44, 44
X0, X1, Y0, Y1 = 8, 32, 12, 28           # the footprint: 24 x 16 px (m)


def scene(roof, noise=0.03, seed=1):
    """(dsm, dem, mask): a flat terrain at 0 m and the footprint's roof surface z(x, y) from roof(xx, yy)."""
    yy, xx = np.mgrid[0:H, 0:W].astype(float)
    xx += 0.5
    yy += 0.5
    mask = (xx > X0) & (xx < X1) & (yy > Y0) & (yy < Y1)
    dsm = np.where(mask, roof(xx, yy), 0.0) + np.random.default_rng(seed).normal(0, noise, (H, W))
    return dsm, np.zeros((H, W)), mask


EAVE, PITCH = 5.0, math.radians(25.0)
CY = (Y0 + Y1) / 2.0


def gable(xx, yy):
    return EAVE + math.tan(PITCH) * (8.0 - np.abs(yy - CY))


def hipped(xx, yy):
    return EAVE + math.tan(PITCH) * np.minimum(np.minimum(xx - X0, X1 - xx), np.minimum(yy - Y0, Y1 - yy))


def skillion(xx, yy):
    return EAVE + math.tan(math.radians(15.0)) * (yy - Y0)


def flat(xx, yy):
    z = np.full(xx.shape, 12.0)
    z[(xx > 15) & (xx < 19) & (yy > 17) & (yy < 21)] += 3.0        # a plant room
    return z


class MeasureTest(unittest.TestCase):
    def test_gabled(self):
        rec, why = br.measure(*scene(gable))
        self.assertEqual(why, "ok")
        self.assertEqual((rec["shape"], rec["code"]), ("gabled", 3100))
        self.assertAlmostEqual(rec["height"], EAVE + math.tan(PITCH) * 8.0, delta=0.6)
        self.assertAlmostEqual(rec["roof"], math.tan(PITCH) * 8.0, delta=1.0)
        self.assertAlmostEqual(rec["pitch"], 25.0, delta=3.0)

    def test_hipped(self):
        rec, why = br.measure(*scene(hipped))
        self.assertEqual((why, rec["shape"], rec["code"]), ("ok", "hipped", 3200))
        self.assertGreater(rec["roof"], 2.0)

    def test_skillion(self):
        rec, why = br.measure(*scene(skillion))
        self.assertEqual((why, rec["shape"], rec["code"]), ("ok", "skillion", 2100))

    def test_flat_roof_height_ignores_the_plant_room(self):
        rec, why = br.measure(*scene(flat))
        self.assertEqual((why, rec["shape"], rec["code"], rec["roof"]), ("ok", "flat", 1000, 0.0))
        self.assertAlmostEqual(rec["height"], 12.0, delta=0.4)         # (the plant room is 3 m taller on 4 % of it)

    def test_the_terrain_is_subtracted(self):
        dsm, dem, mask = scene(gable)
        rec, _ = br.measure(dsm + 40.0, dem + 40.0, mask)             # the same building on a hill
        ref, _ = br.measure(dsm, dem, mask)
        self.assertEqual((rec["height"], rec["shape"]), (ref["height"], ref["shape"]))

    def test_trees_over_a_roof_are_not_a_roof(self):
        rng = np.random.default_rng(5)
        noisy = rng.normal(0.0, 1.2, (H, W))
        dsm, dem, mask = scene(lambda x, y: 9.0 + noisy)
        rec, why = br.measure(dsm, dem, mask)
        self.assertEqual(why, "rough")
        self.assertNotIn("code", rec)                                  # (no record: only the roughness, for the report)
        self.assertGreater(rec["rough"], br.ROUGH_HEIGHT_LAP_M)

    def test_a_tall_building_keeps_its_height_but_not_a_pitched_shape(self):
        def tall(xx, yy):
            return 30.0 + math.tan(PITCH) * (8.0 - np.abs(yy - CY))
        rec, why = br.measure(*scene(tall))
        self.assertEqual((why, rec["shape"], rec["code"]), ("ok", "complex", 5000))
        self.assertGreater(rec["height"], 30.0)

    def test_a_rough_roof_keeps_its_height_but_not_its_shape(self):
        rec, why = br.measure(*scene(gable, noise=0.25))
        self.assertEqual(why, "heightonly")
        self.assertEqual((rec["code"], rec["shape"], rec["roof"]), (5000, "complex", 0.0))
        self.assertAlmostEqual(rec["height"], EAVE + math.tan(PITCH) * 4.0, delta=2.5)

    def test_nothing_is_said_where_the_data_cannot_say_it(self):
        dsm, dem, mask = scene(gable)
        small = mask & (np.arange(W)[None, :] <= X0)                  # a 1 px wide sliver (15 px)
        self.assertEqual(br.measure(dsm, dem, small)[1], "small")
        self.assertEqual(br.measure(dsm - 7.5, dem, mask)[1], "low")  # a slab 0..2 m: not a building
        holes = dsm.copy()
        holes[mask & (np.arange(W)[None, :] < 20)] = np.nan            # more than a fifth has no data
        self.assertEqual(br.measure(holes, dem, mask)[1], "nodata")

    def test_a_dormer_does_not_change_a_gable(self):
        dsm, dem, mask = scene(gable)
        dsm[14:16, 18:21] += 1.2
        self.assertEqual(br.measure(dsm, dem, mask)[0]["shape"], "gabled")


def px(rgb, n=60, alpha=255, spread=6, seed=3):
    """n aerial pixels (r, g, b, alpha) around rgb."""
    r = np.random.default_rng(seed)
    a = np.clip(np.array(rgb, float) + r.normal(0, spread, (n, 3)), 0, 255)
    return np.concatenate([a, np.full((n, 1), alpha)], axis=1).astype(np.uint8)


class RoofColourTest(unittest.TestCase):
    def test_a_roof_keeps_its_colour_without_the_shadow_and_the_glare(self):
        a = np.concatenate([px((120, 118, 115)), px((15, 15, 15), 20), px((252, 252, 250), 12)])
        c = br.roof_colour(a)
        for got, want in zip(c, (120, 118, 115)):
            self.assertAlmostEqual(got, want, delta=6)

    def test_a_coloured_roof_is_not_washed_out_by_its_pale_edges(self):
        roof = px((185, 85, 62), n=60)
        pale = px((225, 205, 195), n=45, spread=4)               # ridge caps, gutters, a wall at the rim
        c = br.roof_colour(np.concatenate([roof, pale]))
        self.assertLess(abs(c[1] - 85), 18)
        grey = br.roof_colour(np.concatenate([px((110, 112, 114), n=60), px((200, 200, 200), n=45)]))
        self.assertLess(max(grey) - min(grey), 12)                # (a grey roof stays grey)

    def test_a_terracotta_roof(self):
        c = br.roof_colour(px((190, 100, 70)))
        self.assertGreater(c[0], c[1] + 50)

    def test_pixels_without_data_are_ignored(self):
        self.assertIsNone(br.roof_colour(px((120, 120, 120), alpha=0)))
        self.assertIsNone(br.roof_colour(px((120, 120, 120), n=3)))
        self.assertIsNone(br.roof_colour(np.zeros((0, 4), np.uint8)))

    def test_a_green_roof_is_a_roof_when_the_lidar_says_it_is_clean_and_a_canopy_when_it_does_not(self):
        green = px((70, 110, 70))
        self.assertIsNotNone(br.roof_colour(green, rough=0.2))
        self.assertIsNone(br.roof_colour(green, rough=0.9))
        self.assertIsNotNone(br.roof_colour(px((120, 118, 115)), rough=0.9))     # (grey is grey however rough)


class ShardTest(unittest.TestCase):
    ROWS = [(-41.2810, 174.7759, 3100, 8.7, 3.7), (-41.2790, 174.7770, 1000, 31.4, 0.0), (-41.3, 174.78, 3200, 7.2, 2.4)]

    def test_lod2roofs_reads_what_the_tool_writes(self):
        got = lr.decode(br.shard_bytes(self.ROWS))
        self.assertEqual(len(got["code"]), 3)
        order = np.argsort(got["lat"])
        want = sorted(self.ROWS)
        np.testing.assert_allclose(got["lat"][order], [r[0] for r in want], atol=1e-6)
        np.testing.assert_allclose(got["height"][order], [r[3] for r in want], atol=0.05)
        np.testing.assert_allclose(got["roof"][order], [r[4] for r in want], atol=0.05)
        self.assertEqual(sorted(got["code"].tolist()), [1000, 3100, 3200])
        self.assertEqual([lr.SHAPES.get(c) for c in sorted(got["code"])], ["flat", "gabled", "hipped"])

    def test_the_roof_colour_travels_in_the_shard_and_is_optional(self):
        rows = [(-41.2810, 174.7759, 3100, 8.7, 3.7, (120, 118, 115)), (-41.2790, 174.7770, 1000, 31.4, 0.0, None)]
        got = lr.decode(br.shard_bytes(rows))
        order = np.argsort(got["lat"])
        np.testing.assert_allclose(got["rgb"][order][0], [120 / 255, 118 / 255, 115 / 255], atol=1e-6)
        self.assertTrue(np.isnan(got["rgb"][order][1]).all())                    # (0 0 0 on disk: not known)
        self.assertNotIn("rgb", lr.decode(br.shard_bytes(self.ROWS)))           # (no colours: the format of every other source)

    def test_the_same_rows_give_the_same_bytes(self):
        self.assertEqual(br.shard_bytes(self.ROWS), br.shard_bytes(list(reversed(self.ROWS))))

    def test_tiles_agree_with_the_server(self):
        for lat, lon in ((-41.28, 174.77), (51.5, -0.12), (36.5, -118.3)):
            self.assertEqual(br.tile_of(lat, lon), lr.tile_of(lat, lon))

    def test_shards_go_to_their_z10_tile(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            n = br.write_shards(self.ROWS, d, "lod2-nz")
            x, y = br.tile_of(-41.28, 174.77)
            self.assertEqual(n, 1)
            self.assertTrue((Path(d) / "lod2-nz" / str(x) / f"{y}.npz").is_file())


class ServerTest(unittest.TestCase):
    """The shards the tool writes are found by the server (a local folder, BNE_LOD2_DIR) for a footprint in Wellington."""
    LAT, LON = -41.2810, 174.7759

    def tile(self, rows):
        import tempfile
        import geodesy
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        br.write_shards(rows, d.name, "lod2-nz")
        return lr.Source(None, None, local=d.name).tile(geodesy.EnuFrame(self.LAT, self.LON), -200, -200, 200, 200)

    def test_a_measured_building_fills_what_the_map_leaves_out(self):
        rec = self.tile([(self.LAT, self.LON, 3100, 8.7, 3.7)])
        self.assertIsNotNone(rec)
        e, n = np.array([-6.0, 6.0, 6.0, -6.0]), np.array([-6.0, -6.0, 6.0, 6.0])
        at = rec.fill({"height": float("nan")}, e, n)
        self.assertEqual(at["roof_shape"], "gabled")
        self.assertAlmostEqual(at["height"], 8.7, places=4)
        self.assertAlmostEqual(at["roof_height"], 3.7, places=4)

    def test_a_mapped_value_wins(self):
        rec = self.tile([(self.LAT, self.LON, 3100, 8.7, 3.7)])
        e, n = np.array([-6.0, 6.0, 6.0, -6.0]), np.array([-6.0, -6.0, 6.0, 6.0])
        at = rec.fill({"height": 12.0, "roof_shape": "hipped"}, e, n)
        self.assertEqual((at["roof_shape"], at["height"]), ("hipped", 12.0))

    def test_a_height_only_record_leaves_the_shape_to_the_generator(self):
        rec = self.tile([(self.LAT, self.LON, 5000, 6.1, 0.0)])
        e, n = np.array([-6.0, 6.0, 6.0, -6.0]), np.array([-6.0, -6.0, 6.0, 6.0])
        at = rec.fill({}, e, n)
        self.assertNotIn("roof_shape", at)
        self.assertAlmostEqual(at["height"], 6.1, places=4)

    def look(self, code, rgb, at=None):
        rec = self.tile([(self.LAT, self.LON, code, 8.0, 3.0, rgb)])
        e, n = np.array([-6.0, 6.0, 6.0, -6.0]), np.array([-6.0, -6.0, 6.0, 6.0])
        return rec.fill(dict(at or {}), e, n)

    def test_a_pitched_roof_takes_its_photo_colour_and_a_material_by_the_colour(self):
        grey = self.look(3100, (120, 124, 128))
        self.assertEqual((grey["roof_color"], grey["roof_material"]), ("#787c80", "corrugated_iron"))      # (NZ's steel word)
        clay = self.look(3200, (190, 100, 70))
        self.assertEqual(clay["roof_material"], "tile")
        red_steel = self.look(3200, (150, 40, 40))                              # (a saturated red: painted steel)
        self.assertEqual(red_steel["roof_material"], "corrugated_iron")
        self.assertEqual(lr.roof_material((0.47, 0.49, 0.50)), "metal")                # (a source without its own word)
        self.assertEqual(lr.roof_material((0.47, 0.49, 0.50), "corrugated_iron"), "corrugated_iron")

    def test_a_flat_or_unknown_roof_takes_the_colour_only(self):
        for code in (1000, 5000):
            at = self.look(code, (120, 124, 128))
            self.assertEqual(at["roof_color"], "#787c80")
            self.assertNotIn("roof_material", at)

    def test_what_the_map_says_about_the_roof_wins(self):
        at = self.look(3100, (120, 124, 128), {"roof_color": "#aa0000"})
        self.assertEqual(at["roof_color"], "#aa0000")
        self.assertNotIn("roof_material", at)
        at = self.look(3100, (120, 124, 128), {"roof_material": "tile"})
        self.assertEqual((at["roof_color"], at["roof_material"]), ("#787c80", "tile"))

    def test_a_shard_without_colours_sets_none(self):
        rec = self.tile([(self.LAT, self.LON, 3100, 8.0, 3.0)])
        e, n = np.array([-6.0, 6.0, 6.0, -6.0]), np.array([-6.0, -6.0, 6.0, 6.0])
        self.assertNotIn("roof_color", rec.fill({}, e, n))

    def test_new_zealand_is_asked_for_and_the_credit_is_named(self):
        import credits
        nz = [c for c in lr.SOURCES if c.key == "nz"][0]
        self.assertTrue(nz.box[0] < self.LAT < nz.box[2] and nz.box[1] < self.LON < nz.box[3])
        self.assertIn(nz.credit, credits.FEATURES)
        self.assertIn(nz.credit, credits.LONG)


class BundledTest(unittest.TestCase):
    """The app ships New Zealand's roofs (server/data/lod2): no environment variable, no download."""

    def setUp(self):
        import os
        from unittest import mock
        p = mock.patch.dict(os.environ)
        p.start()
        os.environ.pop("BNE_LOD2_DIR", None)
        self.addCleanup(p.stop)

    SEA = (-40.0, 168.0)                       # the Tasman Sea, inside New Zealand's box: no building, no shard

    def test_waipukurau_and_wellington_have_records_from_the_bundle(self):
        import geodesy
        for lat, lon in ((-39.9948, 176.5548), (-41.2865, 174.7762)):
            rec = lr.Source(None, None).tile(geodesy.EnuFrame(lat, lon), -300, -300, 300, 300)
            self.assertIsNotNone(rec, (lat, lon))
            self.assertGreater(len(rec.e), 100)
            self.assertTrue(np.isfinite(rec.rgb).all(axis=1).mean() > 0.9)       # (their colours travel too)

    def test_a_place_the_bundle_lacks_has_no_records(self):
        import geodesy
        self.assertIsNone(lr.Source(None, None).tile(geodesy.EnuFrame(*self.SEA), -300, -300, 300, 300))

    def test_the_credit_is_named_from_the_bundle(self):
        self.assertEqual(lr.credited_near(None, -39.9948, 176.5548, 500.0), {"roof:lidar-nz"})
        self.assertEqual(lr.credited_near(None, *self.SEA, 500.0), set())

    def test_the_environment_folder_wins(self):
        import os
        import tempfile
        import geodesy
        with tempfile.TemporaryDirectory() as d:
            os.environ["BNE_LOD2_DIR"] = d
            self.assertIsNone(lr.Source(None, None).tile(geodesy.EnuFrame(-39.9948, 176.5548), -300, -300, 300, 300))


class DataSourceTest(unittest.TestCase):
    """The New Zealand data sources: which survey tile a footprint is read from, and which photo it takes its colour from."""
    SURVEYS = [{"p": "hawkes-bay/hawkes-bay_2023/", "start": "2023-09-19", "names": ["BL38_10000_0301", "BL38_10000_0302"]},
               {"p": "hawkes-bay/hawkes-bay_2020-2021/", "start": "2020-11-10", "names": ["BL38_10000_0301"]},
               {"p": "elsewhere/odd_2019/", "start": "2019-01-01", "names": ["not_a_tile", "BL38_77_0101"]}]

    def test_survey_tiles_are_the_ones_under_the_box_in_the_order_given(self):
        # Waipukurau, NZTM: BL38_10000_0301 is (1900000, 5564400) .. (1904800, 5571600)
        got = br.survey_tiles(self.SURVEYS, (1903000.0, 5566000.0, 1903500.0, 5566500.0))
        self.assertEqual([(g[0], g[1]) for g in got], [("hawkes-bay/hawkes-bay_2023/", "BL38_10000_0301"),
                                                       ("hawkes-bay/hawkes-bay_2020-2021/", "BL38_10000_0301")])
        self.assertEqual(got[0][2], (1900000.0, 5564400.0, 1904800.0, 5571600.0))
        self.assertTrue(got[0][3].endswith("hawkes-bay_2023/dsm_1m/2193/BL38_10000_0301.tiff"))
        self.assertTrue(got[0][4].endswith("hawkes-bay_2023/dem_1m/2193/BL38_10000_0301.tiff"))
        self.assertEqual(br.survey_tiles(self.SURVEYS, (0.0, 0.0, 10.0, 10.0)), [])

    def test_photo_tiles_take_the_first_fine_flight_that_has_one(self):
        import nzgrid
        def flight(path, year, gsd, row, col):
            bits = bytearray(313)
            k = (row - 1) * 50 + (col - 1)
            bits[k >> 3] |= 1 << (k & 7)
            return nzgrid.Flight({"p": path, "y": year, "r": gsd, "o": 3, "b": 4, "s": {"BL38_1000": bits.hex()}})
        flights = [flight("new_2024_0.1m", 2024, 0.1, 27, 8), flight("old_2015_0.1m", 2015, 0.1, 27, 8),
                   flight("other_2025_0.1m", 2025, 0.1, 1, 1)]
        e, n = 1903505.0, 5566630.0                       # Waipukurau: BL38_1000_2708
        got = br.photo_tiles([(e, n), (e + 500.0, n)], flights)
        self.assertEqual((got[0][0].path, got[0][1]), ("new_2024_0.1m", "BL38_1000_2708"))
        self.assertIsNone(got[1])                         # (no flight has the tile next door)

    def test_the_bundled_photo_index_loads_fine_flights_first(self):
        fl = br.load_flights()
        self.assertGreater(len(fl), 200)
        tiers = [f.gsd > 0.3 for f in fl]
        self.assertEqual(tiers, sorted(tiers))


if __name__ == "__main__":
    unittest.main()
