"""report.py's audit versions: python3 -m unittest discover -s tools/tunnelcorpus"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


class Report(unittest.TestCase):
    def run_report(self, tiles):
        rows = json.loads((HERE / "refs.json").read_text())["mouths"]
        with tempfile.TemporaryDirectory() as d:
            run = Path(d) / "run" / ("tun-" + rows[0]["id"])
            run.mkdir(parents=True)
            (run / "lab.json").write_text(json.dumps({"tiles": tiles}))
            out = Path(d) / "out.json"
            p = subprocess.run([sys.executable, "-I", str(HERE / "report.py"), "lab", "--json", str(out)],
                               env=dict(os.environ, TUNNEL_CORPUS_ROOT=d), capture_output=True, text=True)
            return p, (json.loads(out.read_text()) if out.exists() else None)

    def test_missing_key_is_unversioned(self):
        p, out = self.run_report({"a": {"metrics": {"hole_squares": 1}}})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(out["audit_versions"]["lab"], ["unversioned"])

    def test_versioned_and_unversioned_mix_exits_2(self):
        p, _ = self.run_report({"a": {"metrics": {"audit_version": 10.0}}, "b": {"metrics": {}}})
        self.assertEqual(p.returncode, 2)
        self.assertIn("mixes audit versions", p.stderr)


if __name__ == "__main__":
    unittest.main()
