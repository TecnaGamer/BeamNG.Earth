"""Linux consent command contract, including path bytes and desktop probes."""
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import apppaths  # noqa: E402


class LinuxQuestionTest(unittest.TestCase):
    def commands(self, env, message, available):
        with mock.patch.object(apppaths, "IS_WIN", False), mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(apppaths.shutil, "which", side_effect=available) as which:
            result = apppaths._confirm_commands("T", message, "Allow", "No")
            return result, [call.args[0] for call in which.call_args_list]

    def test_order_and_path_bytes(self):
        prompt = "a" * 86 + " ab-cd\n\udc80\\a&_<b>"
        cmds, probes = self.commands({"WAYLAND_DISPLAY": "wayland", "XDG_CURRENT_DESKTOP": "KDE"},
                                     prompt, lambda name: name)
        self.assertEqual(probes, ["timeout", "zenity", "kdialog"])
        (first, zen, env1), (second, kde, env2) = cmds
        self.assertEqual((first, second, env1, env2), ("zenity", "kdialog", {}, {}))
        self.assertEqual(zen[:5], ["zenity", "--entry", "--title", "T", "--text"])
        self.assertTrue(zen[5].startswith("a" * 86 + " ab-\ncd\n\udc80\\\\a&__<b>\n\n"))
        self.assertEqual(kde[:6], ["timeout", "75", "kdialog", "--title", "T", "--inputbox"])
        self.assertTrue(kde[6].startswith("a" * 86 + " ab-\ncd\n\udc80\\\\a&&_‹b>\n\n"))
        self.assertEqual(kde[-1], "")

    def test_incomplete_utf32_is_refused(self):
        kernel = apppaths.launcher_kernel("APP_LINUX_QUESTION_ABI", "Linux permission prompt", version=2)
        for bad in (b"a", b"a\0\0\0b"):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "incomplete UTF-32"):
                    kernel.app_question_text(bad)
                with self.assertRaisesRegex(ValueError, "incomplete UTF-32"):
                    kernel.app_linux_question("T", bad, "75", False, [])

    def test_no_window_or_timer(self):
        for env in ({}, {"DISPLAY": "x", "GAMESCOPE_WAYLAND_DISPLAY": "1"}):
            self.assertEqual(self.commands(env, "question", lambda name: name), ([], ["timeout"]))
        commands, _ = self.commands({"DISPLAY": ":0"}, "question", lambda name: name == "kdialog")
        self.assertEqual(commands[0][1][0], "kdialog")
