"""The licence texts and notices CREDITS.md names are in every download: the source zip (tools/package.py) and the .exe and
the AppImage (tools/build_app.py). Until 2026-12-29 the two apps had CREDITS.md and nothing of docs/licenses."""
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools import build_app, package  # noqa: E402

# Names CREDITS.md gives in short, beside the full path of what they belong to.
SHORT = {
    "NOTICE.md": "server/data/shields/NOTICE.md",
    "SOURCES.md": "mod/beamng_earth/levels/beamng_earth/art/sound/weather/SOURCES.md",
    "de_autobahn/OFL.txt": "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/de_autobahn/OFL.txt",
}
# Named, and no text that goes with a download.
ELSEWHERE = {
    "dedecks/ATTRIBUTION.md": "a file of the project's data host, beside the data it is about",
    "docs/HOSTING.md": "how the project's own servers are run: in the repository",
}


def named():
    """The text files CREDITS.md names (in backticks or as a link of this repository): .md, .txt, and a licence's
    without an extension. (The code and data files it names are what the credits are for, not texts.)"""
    text = (ROOT / "CREDITS.md").read_text("utf-8")
    names = re.findall(r"`([\w./-]+)`", text) + re.findall(r"\]\(([\w./-]+)\)", text)
    return {n for n in names if n.endswith((".md", ".txt")) or re.search(r"(LICEN[SC]E|COPYING|NOTICE)$", n)}


def app_files():
    """{path in the app: source} of the files the .exe and the AppImage get through --add-data."""
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_app.subprocess, "run") as run:
        build_app.pyinstaller(tmp, "icon.ico", onefile=True, ver="0.0.0")
    command, out = run.call_args.args[0], {}
    for i, a in enumerate(command[:-1]):
        if a != "--add-data":
            continue
        source, dest = command[i + 1].rsplit(build_app.SEP, 1)
        source = Path(source)
        for f in ([p for p in source.rglob("*") if p.is_file()] if source.is_dir() else [source]):
            rel = f.relative_to(source) if source.is_dir() else Path(f.name)
            out[os.path.normpath(os.path.join(dest, rel)).replace(os.sep, "/")] = f.resolve()
    return out


class LicenceTextsTest(unittest.TestCase):
    def test_every_text_credits_names_is_in_every_download(self):
        names = named()
        self.assertGreater(len(names), 20)
        self.assertEqual(set(SHORT) | set(ELSEWHERE), {n for n in names if n in SHORT or n in ELSEWHERE}, "no longer named")
        zipped, app = set(package.collect()), set(app_files().values())
        for n in sorted(names - set(ELSEWHERE)):
            rel = SHORT.get(n, n)
            self.assertTrue((ROOT / rel).is_file(), f"CREDITS.md names {n}: no such file")
            self.assertTrue(rel in zipped, f"{rel} is not in the zip (tools/package.py)")
            self.assertTrue((ROOT / rel).resolve() in app, f"{rel} is not in the apps (tools/build_app.py)")

    def test_the_whole_licence_folder_goes_in(self):
        texts = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "docs/licenses").iterdir())
        self.assertIn("docs/licenses/Clarabel-LICENSE.txt", texts)
        zipped, app = package.collect(), app_files()
        for rel in texts:
            self.assertEqual(zipped.count(rel), 1, rel)
            self.assertEqual(app.get(rel), (ROOT / rel).resolve(), "at the path CREDITS.md gives")

    def test_a_new_text_needs_no_list(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "docs/licenses").mkdir(parents=True)
            (Path(d) / "docs/licenses/next-LICENSE.txt").write_text("x")
            with mock.patch.object(package, "ROOT", d):
                self.assertIn("docs/licenses/next-LICENSE.txt", package.licence_texts())


if __name__ == "__main__":
    unittest.main()
