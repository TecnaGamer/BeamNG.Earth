"""The two startup checks have deliberately different absence and failure rules."""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import launcher


class LauncherTaskTest(unittest.TestCase):
    def test_quoted_images_even_on_nonzero_exit(self):
        rows = b'\x81"STEAM.EXE","11"\r\n"BeamNG.drive.exe","24"\r\n'
        with patch.object(launcher, "IS_WIN", True), patch.object(subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, rows)
            self.assertIs(launcher.windows_steam_running(), True)
            self.assertIs(launcher.game_launcher_running(), True)
            self.assertEqual(run.call_args_list, [
                call(["tasklist", "/FI", "IMAGENAME eq " + image, "/FO", "CSV", "/NH"],
                     capture_output=True, timeout=launcher.PROCESS_QUERY_S)
                for image in ("steam.exe", "BeamNG.drive.exe")])
            run.return_value = subprocess.CompletedProcess([], 0, rows.lower())
            self.assertIs(launcher.windows_steam_running(), True)
            self.assertIs(launcher.game_launcher_running(), False)

    def test_unknown_and_not_running(self):
        with patch.object(launcher, "IS_WIN", True), patch.object(subprocess, "run") as run:
            for error in (FileNotFoundError(), subprocess.TimeoutExpired("tasklist", 3)):
                run.side_effect = error
                self.assertIsNone(launcher.windows_steam_running())
                self.assertIs(launcher.game_launcher_running(), False)
            run.side_effect = None
            run.return_value = subprocess.CompletedProcess([], 0, b"")
            self.assertIs(launcher.windows_steam_running(), False)
            self.assertIs(launcher.game_launcher_running(), False)

    def test_no_renderer_dialog_query_on_linux(self):
        with patch.object(launcher, "IS_WIN", False), patch.object(subprocess, "run") as run:
            self.assertIs(launcher.game_launcher_running(), False)
            run.assert_not_called()
