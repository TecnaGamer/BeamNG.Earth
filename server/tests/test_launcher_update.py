"""The launcher's update question before the game starts (launcher.update_at_start)."""
import argparse
import json
from tempfile import TemporaryDirectory
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))       # (server/: selfupdate)
import launcher
import localization

NEWER = {"current": "1.0.0", "latest": "1.1.0", "url": "https://github.com/TecnaGamer/BeamNG.Earth/releases/tag/v1.1.0"}


class UpdateAtStart(unittest.TestCase):
    def setUp(self):
        tty = mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: True))
        tty.start()
        self.addCleanup(tty.stop)
        self.started, self.downloads = [], []

    def go(self, answer="", got=NEWER, packaged=True, args=None, fail=None, popup=None):
        def download(net, current, path, progress, expected_version=None):
            if fail:
                raise fail
            self.assertEqual(expected_version, got["latest"])    # (the version the player said yes to, pinned)
            self.downloads.append(current)
            progress(50, 100)
            return got["latest"], "/x/BeamNG.Earth-new.exe"
        asked = []

        def ask(q):
            asked.append(q)
            return answer
        r = launcher.update_at_start(args or argparse.Namespace(no_update_check=False), ask=ask, popup=popup or (lambda text: None),
                                     packaged=packaged,
                                     check=lambda current, net: got, download=download,
                                     start=lambda: self.started.append(1) or True)
        return r, asked

    def test_yes_or_enter_downloads_it_and_starts_the_new_copy(self):
        for answer in ("", "y", "YES"):
            self.started.clear()
            r, asked = self.go(answer)
            self.assertTrue(r)
            self.assertEqual(len(asked), 1)
            self.assertEqual(self.started, [1])

    def test_startup_preserves_the_approved_update_version(self):
        import selfupdate
        with mock.patch.object(selfupdate, "download", side_effect=selfupdate.UpdateOfferChanged(selfupdate.OFFER_CHANGED)) as download:
            handover = mock.Mock()
            self.assertFalse(launcher.update_at_start(argparse.Namespace(no_update_check=False), packaged=True,
                                                       check=lambda current, net: NEWER, popup=lambda _: True, start=handover))
        self.assertEqual(download.call_args.kwargs["expected_version"], NEWER["latest"])
        handover.assert_not_called()

    def test_an_injected_download_gets_the_approved_version_too(self):
        """The pinned version reaches whichever download runs, not only the default one."""
        seen = []
        self.assertTrue(launcher.update_at_start(
            argparse.Namespace(no_update_check=False), packaged=True, check=lambda current, net: NEWER,
            popup=lambda _: True, start=lambda: True,
            download=lambda net, current, path, progress, **kw: seen.append(kw) or ("1.1.0", "/x/new.exe")))
        self.assertEqual(seen, [{"expected_version": "1.1.0"}])

    def test_unavailable_or_invalid_question_never_reaches_popup_console_or_download(self):
        for english in (None, "{", "{}", json.dumps({
            "launcher.update.question": "Install {latest} now?",
            "launcher.update.prompt": "Install now? [Y/n] ",
        }), json.dumps({
            "launcher.update.question": "—",
            "launcher.update.prompt": "Install now? [Y/n] ",
        }), json.dumps({"launcher.update.question": ["Invalid"]})):
            with self.subTest(english=english), TemporaryDirectory() as work:
                source = Path(work) / "en.json"
                if english is not None:
                    source.write_text(english, encoding="utf-8")
                with mock.patch.object(localization, "_translator", localization.Translator(root=source.parent)):
                    popup = mock.Mock(return_value=True)
                    self.assertEqual(self.go(answer="", popup=popup), (False, []))
                    popup.assert_not_called()
                    self.assertEqual((self.downloads, self.started), ([], []))

    def test_missing_console_prompt_does_not_accept_enter(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            (root / "en.json").write_text(json.dumps({
                "launcher.update.question": "Install {latest} now? You have {current}.",
                "launcher.update.prompt": "—",
            }), encoding="utf-8")
            with mock.patch.object(localization, "_translator", localization.Translator(root=root)):
                self.assertEqual(self.go(answer=""), (False, []))
        self.assertEqual((self.downloads, self.started), ([], []))

    def test_invalid_versions_cannot_authorize_an_update(self):
        for value in (None, "", "—", [], False):
            with self.subTest(value=value):
                popup = mock.Mock(return_value=True)
                self.assertEqual(self.go(got={**NEWER, "latest": value}, popup=popup), (False, []))
                popup.assert_not_called()
        self.assertEqual((self.downloads, self.started), ([], []))

    def test_console_sees_versions_and_the_download_disclosure(self):
        result, asked = self.go("yes")
        self.assertTrue(result)
        self.assertIn("1.1.0 is out (you have 1.0.0)", asked[0])
        self.assertIn("Yes downloads it and starts the new version.", asked[0])

    def test_no_starts_this_version(self):
        r, _ = self.go("n")
        self.assertFalse(r)
        self.assertEqual((self.downloads, self.started), ([], []))

    def test_an_appimage_replaced_in_place_is_started_again(self):
        """Linux: the download replaced the running file: no staged copy to hand over to, the file itself starts."""
        import selfupdate
        started = []
        with mock.patch.object(selfupdate, "packaged_path", lambda: "/d/My.AppImage"), \
                mock.patch.dict(os.environ, {"BNE_APP_PATH": "/d/My.AppImage"}), \
                mock.patch.object(launcher, "asset_is_appimage", lambda: True), \
                mock.patch.object(launcher, "IS_WIN", False):   # (the Linux branch on the Windows CI job too, Codex r1 P2)
            r = launcher.update_at_start(argparse.Namespace(no_update_check=False), ask=lambda q: "y",
                                         popup=lambda text: True, packaged=True,
                                         check=lambda current, net: {"current": "1.0.0", "latest": "1.1.0"},
                                         download=lambda net, cur, p, prog, expected_version: (expected_version, "/d/My.AppImage"),
                                         start=lambda path: started.append(path) or True)
        self.assertTrue(r)
        self.assertEqual(started, ["/d/My.AppImage"])

    def test_a_restarted_copy_does_not_update_again(self):
        with mock.patch.dict(os.environ, {"BNE_UPDATER_RESTARTED": "1"}):
            r, asked = self.go()
        self.assertFalse(r)
        self.assertEqual(asked, [])

    def test_restart_uses_the_absolute_real_path(self):
        import tempfile
        d = tempfile.mkdtemp()
        real = os.path.join(d, "My.AppImage")
        Path(real).write_bytes(b"\x7fELF")
        os.chmod(real, 0o755)
        os.symlink(real, os.path.join(d, "link"))
        proc = mock.Mock()
        proc.wait.side_effect = __import__("subprocess").TimeoutExpired("x", 1)
        with mock.patch("subprocess.Popen", return_value=proc) as popen:
            self.assertTrue(launcher.start_replaced(os.path.join(d, "link")))
        cmd = popen.call_args[0][0]
        self.assertEqual(cmd[0], os.path.realpath(real))
        self.assertTrue(os.path.isabs(cmd[0]))
        self.assertEqual(popen.call_args[1]["env"]["BNE_UPDATER_RESTARTED"], "1")
        with mock.patch("subprocess.Popen") as popen:
            self.assertFalse(launcher.start_replaced("relative/My.AppImage"))
        popen.assert_not_called()

    def test_up_to_date_or_offline_asks_nothing(self):
        r, asked = self.go(got=None)
        self.assertFalse(r)
        self.assertEqual(asked, [])

    def test_a_slow_github_does_not_hold_the_start(self):
        import threading
        gate = threading.Event()
        with mock.patch.object(launcher, "UPDATE_CHECK_S", 0.2):
            r = launcher.update_at_start(argparse.Namespace(no_update_check=False), ask=lambda q: "y",
                                         popup=lambda text: True, packaged=True,
                                         check=lambda current, net: gate.wait(5) and {"current": "1", "latest": "2"},
                                         download=lambda *a: self.fail("asked"), start=lambda: True)
        gate.set()
        self.assertFalse(r)
        self.assertEqual(launcher.bounded(lambda: 7, 1), 7)

    def test_a_source_copy_or_the_switch_asks_nothing(self):
        self.assertEqual(self.go(packaged=False), (False, []))
        self.assertEqual(self.go(args=argparse.Namespace(no_update_check=True)), (False, []))

    def test_a_failed_download_starts_this_version(self):
        r, _ = self.go(fail=RuntimeError("GitHub did not answer"))
        self.assertFalse(r)
        self.assertEqual(self.started, [])

    def test_no_window_to_answer_in_asks_nothing(self):
        with mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: False)):
            self.assertEqual(self.go(), (False, []))

    def test_the_popup_answers_first(self):
        shown = []
        r, asked = self.go(popup=lambda text: shown.append(text) or True)
        self.assertTrue(r)
        self.assertEqual(asked, [])
        self.assertIn("1.1.0 is out (you have 1.0.0)", shown[0])
        self.started.clear()
        r, asked = self.go(popup=lambda text: False)
        self.assertFalse(r)
        self.assertEqual((asked, self.started), ([], []))

    def test_the_popup_works_in_a_window_with_no_console_input(self):
        with mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: False)):
            r, _ = self.go(popup=lambda text: True)
        self.assertTrue(r)


class HandOver(unittest.TestCase):
    """hand_over: the downloaded newer copy starts instead of this one, unless it dies at once (an antivirus, a damaged
    download: every start flashed a window and closed, Discord 2026-11-05)."""

    def go(self, wait=None, popen_error=None, sac=False):
        import subprocess
        import selfupdate
        proc = mock.Mock()
        if isinstance(wait, BaseException):
            proc.wait.side_effect = wait
        else:
            proc.wait.return_value = wait
        dropped = []
        with mock.patch.object(launcher, "FROZEN", True), \
                mock.patch.object(selfupdate, "staged", lambda current: "/x/BeamNG.Earth-new.exe"), \
                mock.patch.object(selfupdate, "packaged_path", lambda: "/x/BeamNG.Earth-old.exe"), \
                mock.patch.object(selfupdate, "drop_staged",
                                  lambda path=None, blocked_by=None: dropped.append(blocked_by or 1)), \
                mock.patch.object(launcher, "smart_app_control_on", lambda: sac), \
                mock.patch.object(subprocess, "Popen", side_effect=popen_error, return_value=proc) as popen, \
                mock.patch.object(launcher, "problem", lambda *a, **k: self.said.append(a)):
            r = launcher.hand_over()
        return r, dropped, popen

    def setUp(self):
        self.said = []

    def test_the_new_copy_running_takes_over(self):
        import subprocess
        r, dropped, popen = self.go(wait=subprocess.TimeoutExpired("x", 5))
        self.assertTrue(r)
        self.assertEqual(dropped, [])
        self.assertEqual(popen.call_args[0][0][0], "/x/BeamNG.Earth-new.exe")
        import selfupdate
        self.assertEqual(popen.call_args[1]["env"].get(selfupdate.HANDED_OVER_FROM), "/x/BeamNG.Earth-old.exe",
                         "the new copy is told which file started it (kept: the player's shortcut, GitHub #900)")

    def test_a_new_copy_that_dies_at_once_is_dropped_and_this_one_runs(self):
        r, dropped, _ = self.go(wait=1)
        self.assertFalse(r)
        self.assertEqual(dropped, [1])

    def test_smart_app_control_block_remembered(self):
        """GitHub #823: Windows 11 Smart App Control blocks an unsigned new copy with no "run anyway": this copy runs,
        the player is told why, and that version is remembered so it is not offered (and blocked) again."""
        r, dropped, _ = self.go(popen_error=OSError("[WinError 4551] An Application Control policy has blocked this file"))
        self.assertFalse(r)
        self.assertEqual(dropped, ["smart_app_control"])
        self.assertIn("Smart App Control", self.said[-1][0])
        r, dropped, _ = self.go(wait=1, sac=True)
        self.assertEqual(dropped, ["smart_app_control"], "Smart App Control on, the new copy closed at once")

    def test_a_new_copy_that_cannot_start(self):
        r, dropped, _ = self.go(popen_error=OSError("blocked"))
        self.assertFalse(r)
        self.assertEqual(dropped, [1])


class ConsoleRoutes(unittest.TestCase):
    def test_relaunch_in_desktop_terminal_once(self):
        env = {"XDG_CURRENT_DESKTOP": "GNOME", "WAYLAND_DISPLAY": "seat", "APPIMAGE": "/image path",
               "TERMINAL": "myterm"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "argv", ["app", "one arg"]), \
                mock.patch.object(launcher, "clean_env", return_value={"LANG": "C"}), \
                mock.patch.object(launcher.shutil, "which", side_effect=lambda exe: "/bin/" + exe), \
                mock.patch.object(launcher.subprocess, "Popen", side_effect=[OSError("closed"), object()]) as spawn:
            self.assertTrue(launcher.open_terminal())
            self.assertEqual([call.args[0] for call in spawn.call_args_list],
                             [["/bin/myterm", "-e", "/image path", "one arg"],
                              ["/bin/kgx", "--", "/image path", "one arg"]])
            self.assertEqual(spawn.call_args.kwargs["env"], {"LANG": "C", "BNGEARTH_TERMINAL": "1"})
            self.assertTrue(spawn.call_args.kwargs["start_new_session"])
            os.environ["BNGEARTH_TERMINAL"] = "1"
            self.assertTrue(launcher.own_window())
            self.assertFalse(launcher.open_terminal())
            self.assertEqual(spawn.call_count, 2)

    def test_closed_log_still_forwards_and_console_can_be_attached(self):
        import io
        with TemporaryDirectory() as dd, mock.patch.object(sys, "stdout", None), \
                mock.patch.object(sys, "stderr", None):
            self.assertIsNotNone(launcher.tee_log(dd, windows=True))
            self.assertEqual(sys.stdout.write("a🚦"), 2)
            sys.stdout._log.close()
            sys.stdout._stream = io.StringIO()
            self.assertEqual(sys.stdout.write("later"), 5)
            self.assertEqual(sys.stdout.getvalue(), "later")
            sys.stdout.flush()


class TeeLog(unittest.TestCase):
    def test_windows_output_also_in_the_log_appended_and_trimmed(self):
        import io
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        out, err = sys.stdout, sys.stderr
        self.addCleanup(setattr, sys, "stdout", out)
        self.addCleanup(setattr, sys, "stderr", err)
        self.assertIsNone(launcher.tee_log(d, windows=False))
        for n in range(2):
            sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
            path = launcher.tee_log(d, windows=True)
            print(f"start {n}")
            self.assertIn(f"start {n}", sys.stdout._stream.getvalue())     # the console still gets it
            sys.stdout._log.close()
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("start 0", text)
        self.assertIn("start 1", text)
        with open(path, "a") as f:
            f.write("x" * (launcher.LOG_KEEP_BYTES + 10))
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        launcher.tee_log(d, windows=True)
        sys.stdout._log.close()
        self.assertLess(os.path.getsize(path), launcher.LOG_KEEP_BYTES)


class GameStillRunning(unittest.TestCase):
    def test_a_closing_game_is_not_already_running(self):
        seq = iter([True, True, False])
        self.assertFalse(launcher.game_still_running(alive=lambda: next(seq), sleep=lambda s: None))

    def test_a_running_game_and_none(self):
        self.assertTrue(launcher.game_still_running(alive=lambda: True, sleep=lambda s: None))
        self.assertFalse(launcher.game_still_running(alive=lambda: False, sleep=lambda s: None))


class WindowlessGame(unittest.TestCase):
    """GitHub #1038: a game process hanging in the background (no window) kept the app saying "already running"."""

    def test_no_window_now_and_later_is_stuck(self):
        self.assertTrue(launcher.windowless_game(pids_fn=lambda: [42], window_fn=lambda p: False, sleep=lambda s: None))

    def test_a_window_or_no_game_is_not(self):
        self.assertFalse(launcher.windowless_game(pids_fn=lambda: [42], window_fn=lambda p: True, sleep=lambda s: None))
        seq = iter([False, True])           # (its window came while it started)
        self.assertFalse(launcher.windowless_game(pids_fn=lambda: [42], window_fn=lambda p: next(seq),
                                                  sleep=lambda s: None))
        self.assertIsNone(launcher.windowless_game(pids_fn=lambda: [], window_fn=lambda p: False, sleep=lambda s: None))
        self.assertFalse(launcher.windowless_game(pids_fn=lambda: [42], window_fn=lambda p: None, sleep=lambda s: None))

    def test_not_windows(self):
        self.assertIsNone(launcher.windows_visible_window([1]) if not launcher.IS_WIN else None)


class Popup(unittest.TestCase):
    def test_linux_zenity_yes_no_and_none_installed(self):
        run = lambda code, err=b"": (lambda cmd, timeout, **kw: mock.Mock(returncode=code, stderr=err))
        self.assertTrue(launcher.update_popup("t", run=run(0), which=lambda n: n == "zenity", windows=False))
        self.assertFalse(launcher.update_popup("t", run=run(1), which=lambda n: n == "kdialog", windows=False))
        self.assertIsNone(launcher.update_popup("t", run=run(0), which=lambda n: None, windows=False))

    def test_the_question_is_shown_literally(self):
        """Zenity reads Pango markup in --text (a <span font_family="{latest} {current}"> hid both versions, Codex r2
        P2 2 on #1484): it is told not to; kdialog reads rich text and has no such switch, so text with a tag goes to
        the console instead (None), and plain text still goes to kdialog."""
        seen = []

        def run(cmd, timeout, **kw):
            seen.append(cmd)
            return mock.Mock(returncode=0, stderr=b"")
        markup = '<span font_family="1.1.0 1.0.0">Continue?</span>'
        self.assertTrue(launcher.update_popup(markup, run=run, which=lambda n: n == "zenity", windows=False))
        self.assertIn("--no-markup", seen[0])
        self.assertEqual(seen[0][seen[0].index("--text") + 1], markup)
        seen.clear()
        self.assertIsNone(launcher.update_popup(markup, run=run, which=lambda n: n == "kdialog", windows=False))
        self.assertEqual(seen, [])
        self.assertTrue(launcher.update_popup("Install 1.1.0 now?", run=run, which=lambda n: n == "kdialog",
                                              windows=False))
        self.assertEqual(seen[0][0], "kdialog")

    def test_a_tool_that_cannot_load_is_not_a_no(self):
        """kdialog under the AppImage's library path: "version `CXXABI_1.3.15' not found", exit 1 (2026-11-07)."""
        err = b"kdialog: /tmp/.mount_x/libstdc++.so.6: version `CXXABI_1.3.15' not found (required by kdialog)"
        self.assertIsNone(launcher.update_popup("t", run=run_err(1, err), which=lambda n: n == "kdialog", windows=False))
        seen = []

        def run(cmd, timeout, **kw):
            seen.append(kw.get("env"))
            return mock.Mock(returncode=0, stderr=b"")
        with mock.patch.object(launcher, "FROZEN", True), \
                mock.patch.dict(os.environ, {"LD_LIBRARY_PATH": "/tmp/.mount_x/_internal", "APPIMAGE": "/a.AppImage"}):
            os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
            self.assertTrue(launcher.update_popup("t", run=run, which=lambda n: n == "zenity", windows=False))
        self.assertNotIn("LD_LIBRARY_PATH", seen[0])     # the tool runs with the system's libraries
        self.assertNotIn("APPIMAGE", seen[0])


def run_err(code, err):
    return lambda cmd, timeout, **kw: mock.Mock(returncode=code, stderr=err)


if __name__ == "__main__":
    unittest.main()
