"""Glue tests (the checks themselves are native/roadscan's cargo tests): python3 -m unittest discover -s tools/roadscan"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import roadscan  # noqa: E402


class Glue(unittest.TestCase):
    def test_polylines(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.json"
            p.write_text(json.dumps([[39.0, -76.0], [39.001, -76.0]]))
            self.assertEqual(roadscan.read_polyline(p), [[39.0, -76.0], [39.001, -76.0]])
            p.write_text(json.dumps({"type": "Feature", "geometry": {"type": "MultiLineString",
                                                                     "coordinates": [[[-76.0, 39.0]], [[-76.0, 39.001]]]}}))
            self.assertEqual(roadscan.read_polyline(p), [[39.0, -76.0], [39.001, -76.0]])
            p.write_text("# a comment\n39.0,-76.0\n39.001,-76.0\n")
            self.assertEqual(roadscan.read_polyline(p), [[39.0, -76.0], [39.001, -76.0]])

    def test_names(self):
        with self.assertRaises(SystemExit):
            roadscan.corridor_dir("../x")


    def test_audit_versions(self):
        import validate
        self.assertEqual(validate.run_audit_versions({}), set())
        tiles = {"a": {"metrics": {"audit_version": 10}}, "b": {"metrics": {}}, "c": {}, "d": {"metrics": {"audit_version": "x"}}}
        self.assertEqual(validate.run_audit_versions(tiles), {10.0, "unversioned"})
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            (out / "issues.json").write_text(json.dumps({"issues": []}))
            self.assertIsNone(validate.scan_audit_version(out))
            (out / "issues.json").write_text(json.dumps({"issues": [], "audit_version": "10"}))
            self.assertEqual(validate.scan_audit_version(out), 10.0)


if __name__ == "__main__":
    unittest.main()
