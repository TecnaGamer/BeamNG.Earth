"""overture.tolerant: a plain column a release dropped is read as NULL AS it (research 2026-11-10: Overture's schema
issue #698 proposes moving level, min_floor and roof_direction out of the core schema)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import overture  # noqa: E402


class TolerantTest(unittest.TestCase):
    def test_dropped_columns_read_as_null(self):
        spec = overture.LAYERS["buildings"]
        present = {c.strip() for c in overture._top_items(spec["cols"]) if c.strip().isidentifier()} | {"names", "sources"}
        self.assertIs(overture.tolerant(spec, present, "buildings"), spec)         # (nothing dropped: as it was)
        with self.assertLogs("earthd.overture" if overture.log.name == "earthd.overture" else overture.log.name,
                             "WARNING"):
            got = overture.tolerant(spec, present - {"level", "roof_direction"}, "buildings_t")
        items = [c.strip() for c in overture._top_items(got["cols"])]
        self.assertIn("NULL AS level", items)
        self.assertIn("NULL AS roof_direction", items)
        self.assertIn("roof_shape", items)
        self.assertTrue(any(c.startswith("COALESCE(") for c in items))          # (an expression left as it is)

    def test_unknown_present_changes_nothing(self):
        spec = overture.LAYERS["buildings"]
        self.assertIs(overture.tolerant(spec, None), spec)

    def test_bbox_field_order_reads_the_same(self):
        """tq555: schema 2.1.0 writes the bbox struct as xmin,ymin,xmax,ymax (2.0.0: xmin,xmax,ymin,ymax). The reads
        are by name (SQL bbox.xmin; _plan keys the row-group stats by the leaf name): the same boxes either way."""
        import tempfile
        try:
            import duckdb
        except ImportError:
            self.skipTest("no duckdb")
        rows = [(1, 10.0, 11.0, 20.0, 21.0), (2, -5.5, -4.5, 30.25, 31.25)]
        orders = {"2.0.0": ("xmin", "xmax", "ymin", "ymax"), "2.1.0": ("xmin", "ymin", "xmax", "ymax")}
        got = {}
        with tempfile.TemporaryDirectory() as d:
            for ver, order in orders.items():
                path = os.path.join(d, f"{ver}.parquet").replace("\\", "/")
                con = duckdb.connect()
                fields = lambda r: ", ".join(f"{n}: {dict(xmin=r[1], xmax=r[2], ymin=r[3], ymax=r[4])[n]}::DOUBLE"
                                             for n in order)
                sel = " UNION ALL ".join(f"SELECT {r[0]} AS id, {{{fields(r)}}} AS bbox" for r in rows)
                con.execute(f"COPY ({sel}) TO '{path}' (FORMAT parquet, ROW_GROUP_SIZE 10)")
                leaves = [r[0] for r in con.execute(
                    f"SELECT path_in_schema FROM parquet_metadata('{path}') WHERE path_in_schema LIKE 'bbox%'").fetchall()]
                self.assertEqual([c.split(", ")[-1] for c in leaves], list(order))
                stats = {}                  # (as _plan: the leaf name keys the row group's min/max)
                for col, lo, hi in con.execute(f"SELECT path_in_schema, stats_min, stats_max FROM "
                                               f"parquet_metadata('{path}') WHERE path_in_schema LIKE 'bbox%'").fetchall():
                    stats[col.split(", ")[-1]] = (float(lo), float(hi))
                sql = con.execute(f"SELECT id, bbox.xmin AS x0, bbox.xmax AS x1, bbox.ymin AS y0, bbox.ymax AS y1 "
                                  f"FROM '{path}' ORDER BY id").fetchall()
                got[ver] = (stats, sql)
        self.assertEqual(got["2.0.0"], got["2.1.0"])
        self.assertEqual(got["2.1.0"][0]["xmin"], (-5.5, 10.0))
        self.assertEqual(got["2.1.0"][0]["ymax"], (21.0, 31.25))


if __name__ == "__main__":
    unittest.main()
