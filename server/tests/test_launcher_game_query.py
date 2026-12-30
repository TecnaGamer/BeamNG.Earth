"""Windows game query and its package contract."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import launcher
from tools import build_app


class GameQueryTest(unittest.TestCase):
    def test_fixed_application_path_and_filter(self):
        rows = b'[{"ProcessId":7,"CommandLine":"game --type=x"},{"ProcessId":8,"CommandLine":"game --types=x"}]'
        for frozen in (False, True):
            with tempfile.TemporaryDirectory(prefix="game folder ") as root, mock.patch.object(launcher, "ROOT", root), \
                    mock.patch.object(launcher, "FROZEN", frozen), mock.patch.object(subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, rows)
                self.assertEqual(launcher.windows_game_main_pids([8, 7, 8]), [8, 8])
                folder = Path(root) if frozen else Path(root, "build", "gamequery")
                run.assert_called_once_with([str(folder / "earth-game-query.exe")], capture_output=True,
                                            timeout=3, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_unknown_empty_and_incomplete_are_distinct(self):
        timeout = subprocess.TimeoutExpired("query", 3)
        found = subprocess.CompletedProcess([], 0, b'"BeamNG.drive.x64.exe","9","Console"')
        with mock.patch.object(launcher, "IS_WIN", True), mock.patch.object(subprocess, "run") as run:
            run.side_effect = [timeout, subprocess.CompletedProcess([], 0, b"\x81"), found, timeout,
                               found, FileNotFoundError(), found, subprocess.CompletedProcess([], 0, b"[")]
            self.assertIsNone(launcher.game_pids())
            self.assertEqual(launcher.game_pids(), [])
            for _ in range(3):
                self.assertEqual(launcher.game_pids(), [9])
            self.assertEqual(run.call_count, 8)

    def test_windows_package_only(self):
        for windows in (True, False):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_app, "IS_WIN", windows), \
                    mock.patch.object(build_app.subprocess, "run") as run:
                build_app.pyinstaller(tmp, "icon.ico", onefile=windows, ver="0.0.0")
                command = run.call_args.args[0]
                binaries = [command[i + 1] for i, a in enumerate(command) if a == "--add-binary"]
                self.assertEqual(f"{build_app.GAME_QUERY}{build_app.SEP}." in binaries, windows)
