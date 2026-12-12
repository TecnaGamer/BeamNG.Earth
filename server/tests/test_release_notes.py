"""tools/release_notes.py: a release's notes end with the launch steps (docs/LAUNCH_STEPS.md) for that version."""
import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load():
    spec = importlib.util.spec_from_file_location("bne_release_notes", os.path.join(ROOT, "tools", "release_notes.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SAMPLE = """# Changelog

## Unreleased

## 2.0.1 beta (2026-12-01)

### Fixed
- Two.

## 2.0.0 beta (2026-11-30)

### New
- One.
"""


class ReleaseNotes(unittest.TestCase):
    def test_section_then_launch_steps(self):
        rn = load()
        out = rn.notes("2.0.1-beta", SAMPLE)
        self.assertTrue(out.startswith("### Fixed\n- Two."))
        self.assertNotIn("One.", out)
        self.assertIn("## How to launch BeamNG.Earth", out)
        self.assertGreater(out.index("How to launch"), out.index("Two."))
        self.assertIn("BeamNG.Earth-2.0.1-beta.exe", out)
        self.assertNotIn("{version}", out)
        self.assertNotIn("<!--", out)

    def test_missing_section(self):
        with self.assertRaises(SystemExit):
            load().notes("9.9.9-beta", SAMPLE)

    def test_release_kind_must_match_exactly(self):
        rn = load()
        for wrong in ("2.0.1", "2.0.1-rc"):  # no kind / another kind must not take the "2.0.1 beta" section
            with self.assertRaises(SystemExit):
                rn.changelog_section(wrong, SAMPLE)
        self.assertIn("Two.", rn.changelog_section("2.0.1-beta", SAMPLE))
        with self.assertRaises(SystemExit):  # a numbered / longer kind is another release
            rn.changelog_section("2.0.1-rc", SAMPLE + "\n## 2.0.1 rc.1 (2026-12-02)\n\n- RC.\n")
        self.assertIn("Plain.", rn.changelog_section("3.0.0", SAMPLE + "\n## 3.0.0 (2026-12-02)\n\n- Plain.\n"))

    def test_undated_heading_keeps_its_first_paragraph(self):
        rn = load()
        t = "## 2.0.2 beta\n(first paragraph in brackets)\n- A.\n\n## 2.0.1 beta (2026-12-01)\n- B.\n"
        self.assertIn("first paragraph", rn.changelog_section("2.0.2-beta", t))
        t2 = "## 2.0.2 beta  \n- A.\n"
        self.assertIn("A.", rn.changelog_section("2.0.2-beta", t2))

    def test_real_changelog_has_current_release(self):
        rn = load()
        out = rn.notes("1.8.1-beta")
        self.assertIn("Multiplayer freezes", out)
        self.assertTrue(out.rstrip().endswith("#install-and-play)."))


if __name__ == "__main__":
    unittest.main()
