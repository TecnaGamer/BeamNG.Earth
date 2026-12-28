"""overture.Reader._local_rows: a row group's local copy is made once, and again when what is on disk is not a whole file
(a power cut left copies of nothing but zeros, read and failed on every visit)."""
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import overture  # noqa: E402

try:
    import duckdb
except ImportError:
    duckdb = None


class WholeParquetTest(unittest.TestCase):
    def test_what_is_whole(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.parquet")
            self.assertFalse(overture._whole_parquet(path), "absent")
            for data, whole in ((b"", False), (b"PAR1", False), (bytes(64), False), (b"PAR1" + bytes(60), False),
                                (bytes(60) + b"PAR1", False), (b"PAR1" + bytes(56) + b"PAR1", True)):
                with open(path, "wb") as f:
                    f.write(data)
                self.assertEqual(overture._whole_parquet(path), whole, data)


@unittest.skipIf(duckdb is None, "no duckdb")
class LocalRowsTest(unittest.TestCase):
    def test_a_copy_of_zeros_is_made_again(self):
        spec = {"cols": "name", "geometry": False}
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "src.parquet").replace("\\", "/")
            con = duckdb.connect()
            try:
                con.execute(f"""COPY (SELECT 'id' || i AS id, 1 AS version, 'n' || i AS name, 'x' AS sources,
                    {{xmin: i, xmax: i + 1, ymin: i, ymax: i + 1}} AS bbox FROM range(6) t(i)) TO '{src}' (FORMAT parquet)""")
                files = {src: SimpleNamespace(cache_dir=os.path.join(d, "cache"))}

                def names():
                    got = overture.Reader._local_rows(None, con, "towns", spec, [(src, 1, 3)], files, "demand")
                    self.assertEqual(len(got), 1)
                    return got[0], [r[0] for r in con.execute(
                        f"SELECT name FROM read_parquet('{overture._q(got[0])}') ORDER BY name").fetchall()]
                path, first = names()
                self.assertEqual(first, ["n1", "n2", "n3"])
                size, made = os.path.getsize(path), os.stat(path).st_mtime_ns
                self.assertEqual(names(), (path, first))
                self.assertEqual(os.stat(path).st_mtime_ns, made, "a whole copy is kept")
                with open(path, "wb") as f:
                    f.write(bytes(size))
                self.assertEqual(names(), (path, first), "made again")
                self.assertEqual(sorted(os.listdir(os.path.dirname(path))), [os.path.basename(path)], "nothing left over")
            finally:
                con.close()


if __name__ == "__main__":
    unittest.main()
