"""PR #1545's species maps (slice A): each shipped file is the one SOURCES.md's rebuild table names (SHA-256), goes into
the frozen app, and is credited; the ESA CCI leaf type map is a builder only (CCI Land Cover v2.0.7, 2015, from CEDA),
neither shipped nor listed until it is built."""
import hashlib
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))

import credits  # noqa: E402
import ecoregion  # noqa: E402
import leaftype  # noqa: E402
import treegenus  # noqa: E402
from tools import build_app  # noqa: E402

FILES = ("ecoregions_2017_0p05.png", "ecoregions_2017.json", "leaftype_2019.png", "treegenus_2020.npz")


def _bundled():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_app.subprocess, "run") as run:
        build_app.pyinstaller(tmp, "icon.ico", onefile=True, ver="0.0.0")
    command = run.call_args.args[0]
    return [os.path.realpath(command[i + 1].split(build_app.SEP, 1)[0])
            for i, a in enumerate(command[:-1]) if a == "--add-data"]


class SourcesTest(unittest.TestCase):
    def table(self):
        text = (ROOT / "SOURCES.md").read_text(encoding="utf-8")
        return {m.group(1): m.group(2) for m in
                re.finditer(r"^\s*\| `server/([^`]+)` \| `([0-9a-f]{64})` \|", text, re.M)}, text

    def test_sha256_as_listed(self):
        table, _ = self.table()
        for name in FILES:
            with self.subTest(name):
                self.assertIn(name, table, "a row in SOURCES.md's rebuild table")
                digest = hashlib.sha256((ROOT / "server" / name).read_bytes()).hexdigest()
                self.assertEqual(digest, table[name])

    def test_cci_is_a_recipe_only(self):
        table, text = self.table()
        self.assertFalse([n for n in table if "cci" in n], "no CCI map in the table of shipped files")
        self.assertNotIn("leaftype_cci_2020", text)
        self.assertNotIn("v2.1.1", text)
        row = [line for line in text.splitlines() if "leaftype_cci_2015.png" in line]
        self.assertTrue(row, "the v2.0.7 recipe")
        self.assertIn("not built or shipped", row[0])
        self.assertIn("build_leaftype_cci.py", row[0])

    def test_loaders_read_the_listed_files(self):
        self.assertEqual({os.path.basename(p) for p in (ecoregion.PATH, ecoregion.META_PATH, treegenus.PATH)
                          + leaftype.PATHS}, set(FILES))


class PackagedTest(unittest.TestCase):
    def test_shipped_and_no_cci(self):
        sources = _bundled()
        for name in FILES:
            self.assertIn(os.path.realpath(ROOT / "server" / name), sources, name)
        for p in leaftype.PATHS:
            self.assertIn(os.path.realpath(p), sources, "every map leaftype lists is packaged")
        self.assertFalse([s for s in sources if "leaftype_cci" in s])


class CreditsTest(unittest.TestCase):
    def test_credits_md(self):
        text = (ROOT / "CREDITS.md").read_text(encoding="utf-8")
        self.assertNotIn("leaftype_cci_2020", text)
        self.assertNotIn("v2.1.1", text)
        for why, needles in (("RESOLVE", ("RESOLVE Ecoregions 2017", "ecoregions_2017_0p05.png", "CC BY 4.0")),
                             ("LC100", ("Land Cover 100 m", "3939050", "leaftype_2019.png")),
                             ("ForestPaths", ("ForestPaths", "13341104", "treegenus_2020.npz"))):
            with self.subTest(why):
                row = [line for line in text.splitlines() if needles[0] in line and needles[1] in line]
                self.assertTrue(row, needles)
                for n in needles[2:]:
                    self.assertIn(n, row[0])
        row = [line for line in text.splitlines() if "build_leaftype_cci.py" in line]
        self.assertEqual(len(row), 1, "one CCI v2.0.7 builder row")
        for n in ("v2.0.7", "2015", "CEDA", "any purpose", "b382ebe6679d44b8b0e68ea4ef4b701c", "not built or shipped"):
            self.assertIn(n, row[0])

    def test_feature_ids(self):
        for i in ("eco:resolve", "leaf:lc100", "genus:forestpaths"):
            self.assertIn(i, credits.FEATURES)
        self.assertNotIn("leaf:cci", credits.FEATURES)

    def test_lc100_modified_product_wording(self):
        """(Codex r1 P2 on slice A) leaftype_2019.png is a modified LC100 product (the forest types counted into two
        shares): the LC100 manual's attribution for that is "Contains modified Copernicus Service information 2020",
        in the full credit and CREDITS.md; the overlay's short label stays."""
        wording = "Contains modified Copernicus Service information 2020"
        self.assertEqual(credits.FEATURES["leaf:lc100"], "Copernicus Land Cover 100 m")
        self.assertTrue(credits.full_label("leaf:lc100").startswith(wording), credits.full_label("leaf:lc100"))
        text = (ROOT / "CREDITS.md").read_text(encoding="utf-8")
        row = [line for line in text.splitlines() if "3939050" in line and "leaftype_2019.png" in line]
        self.assertEqual(len(row), 1)
        self.assertIn(f'"{credits.full_label("leaf:lc100")}"', row[0])
        bare = row[0].replace(wording, "")
        self.assertNotIn("Copernicus Service information 2020", bare, "no unmodified-product wording left")


if __name__ == "__main__":
    unittest.main()
