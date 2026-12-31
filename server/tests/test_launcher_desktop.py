"""Launcher desktop edge. No interactive prompts, including on Windows CI."""
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "server")]
import launcher


class DesktopTest(unittest.TestCase):
    def test_console_count_is_lazy(self):
        desktop = mock.Mock()
        desktop.desktop_console_count.return_value = 3
        with mock.patch.object(launcher, "_desktop_kernel", return_value=desktop), \
                mock.patch.object(launcher, "IS_WIN", True), mock.patch.dict(os.environ, BNGEARTH_TERMINAL="1"):
            self.assertIs(launcher.own_window(), True)
            desktop.desktop_console_count.assert_not_called()
            os.environ["BNGEARTH_TERMINAL"] = ""
            self.assertIs(launcher.own_window(), False)
            desktop.desktop_console_count.assert_called_once_with()

    def test_own_window_by_the_console_count(self):
        desktop = mock.Mock()
        with mock.patch.object(launcher, "_desktop_kernel", return_value=desktop), \
                mock.patch.dict(os.environ, BNGEARTH_TERMINAL=""):
            with mock.patch.object(launcher, "IS_WIN", True):
                for count, own in ((1, True), (2, True), (3, False), (None, False)):
                    desktop.desktop_console_count.return_value = count
                    self.assertIs(launcher.own_window(), own, count)
                desktop.desktop_console_count.side_effect = OSError("no console")
                self.assertIs(launcher.own_window(), False)
            desktop.reset_mock()
            with mock.patch.object(launcher, "IS_WIN", False):
                self.assertIs(launcher.own_window(), False)
            desktop.desktop_console_count.assert_not_called()

    def test_a_module_without_the_desktop_part_is_named_at_the_start(self):
        """An older module: the start check says so, and the error path's own_window does not raise over it."""
        import apppaths
        ef = apppaths._fast()._ef
        old = types.SimpleNamespace(**{k: getattr(ef, k) for k in dir(ef)
                                       if not k.startswith("__") and k != "LAUNCH_DESKTOP_ABI"})
        with mock.patch.object(apppaths._fast(), "_ef", old):
            self.assertIn("LAUNCH_DESKTOP_ABI", launcher.native_problem())
        with mock.patch.object(launcher, "_desktop_kernel", side_effect=apppaths.native_missing()("old")), \
                mock.patch.object(launcher, "IS_WIN", False), mock.patch.dict(os.environ, BNGEARTH_TERMINAL="1"):
            self.assertIs(launcher.own_window(), True)

    def test_window_query(self):
        self.assertIsNone(launcher.windows_visible_window([]))
        self.assertIsNone(launcher.windows_visible_window([None]))
        # Neither PID is representable by a DWORD. Exercise enumeration
        # without depending on the runner's interactive session.
        self.assertIs(launcher.windows_visible_window([-1, 2**80]), False if launcher.IS_WIN else None)
        self.assertIs(type(launcher.under_wine()), bool)
        count = launcher._desktop_kernel().desktop_console_count()
        if launcher.IS_WIN:
            self.assertIs(type(count), int)
        else:
            self.assertIsNone(count)
            self.assertIsNone(launcher.update_popup("Update?", windows=True))

    def test_title_and_literal_update_question(self):
        import ctypes
        user32 = mock.Mock()
        user32.MessageBoxW.return_value = 7                 # IDNO
        with mock.patch.object(ctypes, "windll", mock.Mock(user32=user32), create=True), \
                mock.patch.object(launcher, "localized_prompt", return_value="更新"):
            self.assertIsNone(launcher.update_popup("?!", windows=True))
            user32.MessageBoxW.assert_not_called()
            self.assertIs(launcher.update_popup("Install <2.0>?", windows=True), False)
            user32.MessageBoxW.assert_called_once_with(None, "Install <2.0>?", "更新", 0x50024)
            user32.MessageBoxW.return_value = 6             # IDYES
            self.assertIs(launcher.update_popup("Install <2.0>?", windows=True), True)
