"""tools/check_player_reports.py: a pulled report's files and report ids are found, ordinary text is not."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import check_player_reports as check  # noqa: E402

A, B = "Z9" + "XK", "4T" + "PQ"             # (made up, and split: this file is checked too)
DASHED, PLAIN = f"{A}-{B}", A + B


class CheckPlayerReportsTest(unittest.TestCase):
    def found(self, files):
        with tempfile.TemporaryDirectory() as d:
            for n, text in files.items():
                p = Path(d, n)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(text if isinstance(text, bytes) else text.encode())
            return check.problems(d, list(files))

    def test_ids_near_report_wording(self):
        for text in (f"# fixes player report {DASHED}", f"x = 1  # {DASHED}\n# (a player's report)", f"see /reports/{DASHED}/",
                     f"the report {PLAIN}'s bridge", f"the player's report\n# {PLAIN}, two lamps", f"report id: `{PLAIN}`",
                     f"Report ({PLAIN})"):
            hits = self.found({"a.py": text})
            self.assertTrue(hits, text)
            self.assertNotIn(DASHED, " ".join(hits), "the id is not printed")
            self.assertNotIn(PLAIN, " ".join(hits))

    def test_ordinary_text(self):
        for text in (f"part number {DASHED}", "a report on 2010-2014", "report REAL-TEST", "the report ABCDEFGH", "see report 12345678",
                     f"report in AA{DASHED}", "report (like `K7QD-3M9X`)", "bug report 9f3c21ab", "report GLO-30 WGS84 EPSG4326"):
            self.assertEqual(self.found({"a.md": text}), [], text)

    def test_report_files(self):
        meta = json.dumps({"id": PLAIN, "install": "0" * 32, "receivedAt": "x", "kind": "bug"})
        self.assertTrue(self.found({"notes/one.json": meta}))
        self.assertTrue(self.found({"list.json": f'{{"reports": [{meta}]}}'}))
        self.assertTrue(self.found({"x/report.json": "{}", "x/screenshot.jpg": b"\xff\xd8\xff"}))
        self.assertEqual(self.found({"x/report.json": "{}", "y/screenshot.jpg": b"\xff\xd8\xff", "z.json": "[1]"}), [])


if __name__ == "__main__":
    unittest.main()
