"""The Windows question is only shown by our installed permission client."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import apppaths  # noqa: E402


class ConsentClientTest(unittest.TestCase):
    def test_only_the_bundled_or_source_client(self):
        for bundle in (None, str(ROOT / "folder with spaces")):
            with self.subTest(bundle=bundle), mock.patch.object(apppaths, "IS_WIN", True), \
                    mock.patch.object(sys, "_MEIPASS", bundle, create=True), \
                    mock.patch.dict(os.environ, {"WINEPREFIX": ""}), \
                    mock.patch.object(apppaths.shutil, "which", side_effect=AssertionError):
                run = mock.Mock(side_effect=FileNotFoundError())
                self.assertEqual(apppaths.confirm("Title", "A&B\n東京", "Yes", "No", run=run), "none")
                run.assert_called_once()
                root = Path(bundle) if bundle else ROOT / "build" / "consent"
                self.assertEqual(run.call_args.args, ([str(root / "earth-consent.exe")],))
                kw = run.call_args.kwargs
                self.assertEqual(kw["timeout"], 80)
                self.assertEqual(kw["stdout"], subprocess.PIPE)
                for key, value in dict(TITLE="Title", TEXT="A&B\n東京", YES="Yes", NO="No", SURE=apppaths.SURE,
                                       HOLD="3", LIMIT="75", SERVER=str(os.getpid())).items():
                    self.assertEqual(kw["env"]["BNGE_ASK_" + key], value)

    def test_wine_does_not_start_a_client(self):
        with mock.patch.object(apppaths, "IS_WIN", True), mock.patch.dict(os.environ, {"WINEPREFIX": "/wine"}):
            run = mock.Mock()
            self.assertEqual(apppaths.confirm("Title", "Text", "Yes", "No", run=run), "none")
            run.assert_not_called()
