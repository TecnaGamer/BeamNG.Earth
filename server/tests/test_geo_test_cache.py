import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))     # (server/: mtrelease; the gate sets no PYTHONPATH)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import geo_test_cache
import mtrelease


class AdoptLegacyMapterhornTest(unittest.TestCase):
    def setUp(self):
        if mtrelease.pinned_release() != "0.0.13":
            self.skipTest("legacy layout is only adopted under the 0.0.13 pin")

    def put(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_merge_per_file(self):
        with tempfile.TemporaryDirectory() as t:
            dem = Path(t)
            mh = dem / "mapterhorn"
            rel = mh / mtrelease.release_dir("0.0.13")
            self.put(mh / "15/9409/1.webp", "legacy1")
            self.put(mh / "15/9409/2.webp", "legacy2")
            self.put(rel / "15/9410/3.webp", "other")
            self.put(rel / "15/9409/2.webp", "kept")
            self.put(mh / "9/1/1.webp", "absent-target")
            for _ in range(2):  # idempotent
                geo_test_cache._adopt_legacy_mapterhorn(dem)
                self.assertEqual((rel / "15/9409/1.webp").read_text(), "legacy1")
                self.assertEqual((rel / "15/9409/2.webp").read_text(), "kept")
                self.assertEqual((rel / "15/9410/3.webp").read_text(), "other")
                self.assertEqual((rel / "9/1/1.webp").read_text(), "absent-target")


if __name__ == "__main__":
    unittest.main()
