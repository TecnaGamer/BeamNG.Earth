"""Measured roof shards that carry a colour (New Zealand's): what lod2roofs reads of them."""
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lod2roofs as lr  # noqa: E402


def write_shards(rows, out, folder):
    """[(lat, lon, code, height m, roof m[, (r, g, b)])] as the shards the build tool writes."""
    by = {}
    for r in rows:
        by.setdefault(lr.tile_of(r[0], r[1]), []).append(r)
    for (x, y), got in by.items():
        a = np.array([r[:5] for r in got], np.float64)
        arrays = dict(lat=np.round(a[:, 0] * 1e6).astype(np.int32), lon=np.round(a[:, 1] * 1e6).astype(np.int32),
                      code=a[:, 2].astype(np.int16), height=np.round(a[:, 3] * 10).astype(np.uint16),
                      roof=np.round(a[:, 4] * 10).astype(np.uint16))
        if any(len(r) > 5 for r in got):
            arrays["rgb"] = np.array([r[5] if len(r) > 5 else (0, 0, 0) for r in got], np.uint8)
        os.makedirs(os.path.join(out, folder, str(x)), exist_ok=True)
        buf = io.BytesIO()
        np.savez_compressed(buf, **arrays)
        with open(os.path.join(out, folder, str(x), f"{y}.npz"), "wb") as fh:
            fh.write(buf.getvalue())


class ServerTest(unittest.TestCase):
    """Shards in the tool's format are found by the server (a local folder, BNE_LOD2_DIR) for a footprint in Wellington."""
    LAT, LON = -41.2810, 174.7759

    def setUp(self):
        # (as BNE_LOD2_DIR set when the server starts: New Zealand's shards are not published)
        p = mock.patch.object(lr, "SOURCES", tuple(c for c in lr.SOURCES if c not in lr.UNPUBLISHED) + lr.UNPUBLISHED)
        p.start()
        self.addCleanup(p.stop)

    def tile(self, rows):
        import geodesy
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        write_shards(rows, d.name, "lod2-nz")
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

    def test_a_shard_whose_colours_do_not_match_its_records_is_unreadable(self):
        buf = io.BytesIO()
        np.savez_compressed(buf, lat=np.zeros(2, np.int32), lon=np.zeros(2, np.int32), code=np.zeros(2, np.int16),
                            height=np.zeros(2, np.uint16), roof=np.zeros(2, np.uint16), rgb=np.zeros((1, 3), np.uint8))
        self.assertEqual(lr.decode(buf.getvalue(), False), {})


class UnpublishedTest(unittest.TestCase):
    @unittest.skipIf(os.environ.get("BNE_LOD2_DIR"), "a local folder's shards")
    def test_an_unpublished_country_is_not_asked_for(self):
        self.assertFalse({c.folder for c in lr.SOURCES} & {c.folder for c in lr.UNPUBLISHED})


if __name__ == "__main__":
    unittest.main()
