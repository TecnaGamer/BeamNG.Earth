"""The picker is reached from both the console launcher and server settings."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import apppaths
from tools import build_app


class FilePickerTest(unittest.TestCase):
    def test_windows_request_and_replies(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(apppaths, "IS_WIN", True), \
                mock.patch.object(sys, "_MEIPASS", folder, create=True), \
                mock.patch.dict(os.environ, {"WINEPREFIX": ""}), mock.patch.object(apppaths, "_env", return_value={}):
            path = os.path.join(folder, "道路", "Game.exe")
            run = mock.Mock(return_value=subprocess.CompletedProcess([], 0, path.encode("utf-8")))
            self.assertEqual(apppaths.pick("file", "$title", folder, "Game.exe", run), ("ok", path))
            self.assertEqual(run.call_args.args, ([os.path.join(folder, "earth-picker.exe")],))
            self.assertEqual(run.call_args.kwargs["env"], {
                "BNGE_PICK_TITLE": "$title", "BNGE_PICK_START": folder, "BNGE_PICK_KIND": "file",
                "BNGE_PICK_FILTER": "Game.exe|Game.exe|Programs (*.exe)|*.exe|All files|*.*",
            })
            self.assertEqual(run.call_args.kwargs["timeout"], apppaths.PICK_S)
            run.return_value = subprocess.CompletedProcess([], 1, b"")
            self.assertEqual(apppaths.pick("folder", "", folder, run=run), ("cancel", None))
            self.assertEqual(run.call_args.kwargs["env"]["BNGE_PICK_KIND"], "folder")
            for err in (FileNotFoundError(), subprocess.TimeoutExpired([], apppaths.PICK_S)):
                run.side_effect = err
                self.assertEqual(apppaths.pick("folder", "", run=run), ("none", None))

    def test_wine_never_launches_the_helper(self):
        with mock.patch.dict(os.environ, {"WINEPREFIX": "wine"}), mock.patch.object(apppaths, "IS_WIN", True):
            run = mock.Mock()
            self.assertEqual(apppaths.pick("folder", "Cache", run=run), ("none", None))
            run.assert_not_called()

    def test_windows_package_only(self):
        for windows in (True, False):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_app, "IS_WIN", windows), \
                    mock.patch.object(build_app.subprocess, "run") as run:
                build_app.pyinstaller(tmp, "icon.ico", onefile=windows, ver="0.0.0")
                command = run.call_args.args[0]
                binaries = [command[i + 1] for i, a in enumerate(command) if a == "--add-binary"]
                self.assertEqual(f"{build_app.PICKER}{build_app.SEP}." in binaries, windows)
