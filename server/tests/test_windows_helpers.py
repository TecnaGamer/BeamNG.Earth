"""The small Windows programs (native/consent, native/gamequery, native/picker) and what happens without them:
PowerShell does their work, and the permission window never turns a failure into a yes. No program is started here."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "server")]
import apppaths  # noqa: E402
import fast  # noqa: E402,F401  (before sys._MEIPASS names a folder without it)
import launcher  # noqa: E402
from tools import build_app, build_native  # noqa: E402

PATH = "C:\\Games\\\u9053\u8def\u00a0x\\Game.exe"


def done(code=0, out=b""):
    return subprocess.CompletedProcess([], code, stdout=out, stderr=b"")


class Base(unittest.TestCase):
    """A Windows app folder with the programs named in here; PowerShell is on PATH unless ps is None."""
    ps = "ps.exe"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="app folder ")
        self.addCleanup(self.tmp.cleanup)
        for patch in (mock.patch.object(apppaths, "IS_WIN", True), mock.patch.object(launcher, "IS_WIN", True),
                      mock.patch.object(sys, "_MEIPASS", self.tmp.name, create=True),
                      mock.patch.object(apppaths, "_env", return_value={}),
                      mock.patch.object(launcher, "_broken_helpers", set()),
                      mock.patch.object(apppaths.shutil, "which", side_effect=lambda name: self.ps),
                      mock.patch.dict(os.environ, {"WINEPREFIX": ""})):
            patch.start()
            self.addCleanup(patch.stop)

    def put(self, name):
        path = os.path.join(self.tmp.name, name)
        Path(path).touch()
        return path

    def run_with(self, *answers):
        self.run = mock.Mock(side_effect=answers)
        return self.run

    def programs(self):
        return [c.args[0][0] for c in self.run.call_args_list]


class HelperPathTest(Base):
    def test_only_the_apps_own_folder(self):
        self.assertIsNone(apppaths.windows_helper(apppaths.PICKER_EXE))
        exe = self.put(apppaths.PICKER_EXE)
        self.assertEqual(apppaths.windows_helper(apppaths.PICKER_EXE), exe)
        apppaths.shutil.which.assert_not_called()
        with mock.patch.object(sys, "_MEIPASS", None), mock.patch.object(apppaths.os.path, "isfile", return_value=True):
            self.assertEqual(apppaths.windows_helper("x.exe"), str(ROOT / "build" / "winhelpers" / "x.exe"))


class PickTest(Base):
    def pick(self, *answers, want="file"):
        return apppaths.pick(want, "$title", self.tmp.name, "Game.exe", run=self.run_with(*answers))

    def test_the_program(self):
        exe = self.put(apppaths.PICKER_EXE)
        self.assertEqual(self.pick(done(0, PATH.encode())), ("ok", PATH))
        self.assertEqual(self.run.call_args.args, ([exe],))
        kw = self.run.call_args.kwargs
        self.assertEqual(kw["timeout"], apppaths.PICK_S)
        self.assertEqual(kw["env"], {
            "BNGE_PICK_TITLE": "$title", "BNGE_PICK_START": self.tmp.name, "BNGE_PICK_KIND": "file",
            "BNGE_PICK_FILTER": "Game.exe|Game.exe|Programs (*.exe)|*.exe|All files|*.*"})
        self.assertEqual(self.pick(done(1), want="folder"), ("cancel", None))
        self.assertEqual(self.run.call_args.kwargs["env"]["BNGE_PICK_KIND"], "folder")
        self.assertEqual(self.programs(), [exe])

    def test_missing_is_powershell_as_before(self):
        for want in ("file", "folder"):
            self.assertEqual(self.pick(done(0, PATH.encode() + b"\r\n"), want=want), ("ok", PATH))
            self.assertEqual(self.run.call_args.args[0], ["ps.exe", "-NoProfile", "-NonInteractive", "-STA",
                                                          "-EncodedCommand", apppaths._dialog_script(want == "folder")])
        self.assertEqual(self.pick(done(1)), ("cancel", None))
        self.assertEqual(self.pick(done(0)), ("cancel", None), "PowerShell's own cancel")
        for bad in (done(2), OSError(), subprocess.TimeoutExpired("x", 1)):
            self.assertEqual(self.pick(bad), ("none", None))

    def test_failed_or_nonsense_is_powershell(self):
        exe = self.put(apppaths.PICKER_EXE)
        for bad in (done(2), done(101), done(0xC0000005), done(0), done(0, b"\xff\xfe"), done(0, b"relative.exe"),
                    done(0, b"C:\\a\nC:\\b"), done(1, b"C:\\a"), done(2, PATH.encode()), FileNotFoundError(),
                    PermissionError()):
            with self.subTest(bad=bad):
                self.assertEqual(self.pick(bad, done(0, b"D:\\ok")), ("ok", "D:\\ok"))
                self.assertEqual(self.programs(), [exe, "ps.exe"])
        self.ps = None
        self.assertEqual(self.pick(done(2)), ("none", None))

    def test_an_unanswered_window_is_not_opened_twice(self):
        self.put(apppaths.PICKER_EXE)
        self.assertEqual(self.pick(subprocess.TimeoutExpired("x", 1)), ("none", None))

    def test_wine_opens_nothing(self):
        self.put(apppaths.PICKER_EXE)
        with mock.patch.dict(os.environ, {"WINEPREFIX": "/w"}):
            self.assertEqual(self.pick(), ("none", None))


class ConfirmTest(Base):
    def confirm(self, *answers):
        return apppaths.confirm("Title", "A&B\n\u6771\u4eac", "Allow", "No", run=self.run_with(*answers))

    def test_the_program(self):
        exe = self.put(apppaths.CONSENT_EXE)
        for word, want in ((b"Yes", "yes"), (b"No", "no"), (b"Timeout", "timeout")):
            self.assertEqual(self.confirm(done(0, word)), want)
            self.assertEqual(self.run.call_args.args, ([exe],))
        kw = self.run.call_args.kwargs
        self.assertEqual(kw["timeout"], apppaths.CONFIRM_S + 5)
        self.assertEqual(kw["env"], {
            "BNGE_ASK_TITLE": "Title", "BNGE_ASK_TEXT": "A&B\n\u6771\u4eac", "BNGE_ASK_YES": "Allow", "BNGE_ASK_NO": "No",
            "BNGE_ASK_SURE": apppaths.SURE, "BNGE_ASK_HOLD": "3", "BNGE_ASK_LIMIT": "75",
            "BNGE_ASK_SERVER": str(os.getpid())})

    def test_failed_or_nonsense_is_never_a_yes_and_asks_nobody_else(self):
        exe = self.put(apppaths.CONSENT_EXE)
        for bad, want in ((done(1, b"Yes"), "none"), (done(101), "none"), (done(0), "none"), (done(0, b"yes"), "none"),
                          (done(0, b"YesYes"), "none"), (done(0, b"allow"), "none"), (done(0, b"\xffYes"), "none"),
                          (done(0xC0000005, b"Yes"), "none"), (FileNotFoundError(), "none"), (PermissionError(), "none"),
                          (subprocess.TimeoutExpired("x", 1, output=b"Yes"), "timeout")):
            with self.subTest(bad=bad):
                self.assertEqual(self.confirm(bad), want)
                self.assertEqual(self.programs(), [exe], "no second window")

    def test_missing_is_powershell_as_before(self):
        self.assertEqual(self.confirm(done(0, b"Yes")), "yes")
        argv = self.run.call_args.args[0]
        self.assertEqual(argv[:5], ["ps.exe", "-NoProfile", "-NonInteractive", "-STA", "-EncodedCommand"])
        import base64
        self.assertEqual(base64.b64decode(argv[5]).decode("utf-16-le"), apppaths.PS_ASK)
        self.assertEqual(self.confirm(done(0, b"Yes, No")), "none")
        self.ps = None
        self.assertEqual(self.confirm(), "none", "neither: no permission")

    def test_wine_opens_nothing(self):
        self.put(apppaths.CONSENT_EXE)
        with mock.patch.dict(os.environ, {"WINEPREFIX": "/w"}):
            self.assertEqual(self.confirm(), "none")


class GameQueryTest(Base):
    ROWS = b'[{"ProcessId":7,"CommandLine":"game --type=x"},{"ProcessId":8,"CommandLine":"game --types=x"}]'

    def main_pids(self, *answers):
        with mock.patch.object(launcher.subprocess, "run", self.run_with(*answers)):
            return launcher.windows_game_main_pids([8, 7, 9])

    def test_the_program(self):
        exe = self.put(apppaths.GAME_QUERY_EXE)
        self.assertEqual(self.main_pids(done(0, self.ROWS)), [8, 9])
        self.assertEqual(self.run.call_args.args, ([exe],))
        self.assertEqual(self.run.call_args.kwargs["timeout"], launcher.PROCESS_QUERY_S)
        self.assertEqual(self.main_pids(done(0, b"[]")), [8, 7, 9])
        self.assertEqual(self.programs(), [exe])

    def test_missing_is_powershell_as_before(self):
        self.assertEqual(self.main_pids(done(0, self.ROWS)), [8, 9])
        self.assertEqual(self.programs(), ["powershell.exe"])
        for bad in (done(1, self.ROWS), done(0, b"["), OSError(), subprocess.TimeoutExpired("x", 3)):
            self.assertEqual(self.main_pids(bad), [8, 7, 9])

    def test_failed_or_nonsense_is_powershell_from_then_on(self):
        exe = self.put(apppaths.GAME_QUERY_EXE)
        for bad in (done(1, b"[]"), done(0), done(0, b"["), done(0, b"null"), done(0, b"7"), done(0, b"[7]"),
                    done(0, b'[{"ProcessId":"7","CommandLine":"--type=x"}]'), done(0, b'[{"ProcessId":7}]'),
                    FileNotFoundError(), subprocess.TimeoutExpired("x", 3)):
            with self.subTest(bad=bad):
                launcher._broken_helpers.clear()
                self.assertEqual(self.main_pids(bad, done(0, self.ROWS)), [8, 9])
                self.assertEqual(self.programs(), [exe, "powershell.exe"])
                self.assertEqual(self.main_pids(done(0, self.ROWS)), [8, 9])
                self.assertEqual(self.programs(), ["powershell.exe"], "not tried again")

    def test_no_candidates_ask_nobody(self):
        self.put(apppaths.GAME_QUERY_EXE)
        with mock.patch.object(launcher.subprocess, "run", self.run_with()):
            self.assertEqual(launcher.windows_game_main_pids([]), [])

    def test_an_unknown_tasklist_stays_unknown(self):
        self.put(apppaths.GAME_QUERY_EXE)
        with mock.patch.object(launcher.subprocess, "run", self.run_with(subprocess.TimeoutExpired("x", 10))):
            self.assertIsNone(launcher.game_pids())


class PackageTest(unittest.TestCase):
    def test_one_list_of_names(self):
        names = {apppaths.PICKER_EXE, apppaths.CONSENT_EXE, apppaths.GAME_QUERY_EXE}
        self.assertEqual(set(build_native.WIN_HELPERS.values()), names)
        self.assertEqual({os.path.basename(p) for p in build_app.WIN_HELPERS}, names)
        for crate in build_native.WIN_HELPERS:
            self.assertTrue((ROOT / "native" / crate / "Cargo.lock").is_file())

    def test_packed_on_windows_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            exes = [os.path.join(tmp, name) for name in ("a.exe", "b.exe")]
            Path(exes[0]).touch()
            for windows in (True, False):
                with mock.patch.object(build_app, "IS_WIN", windows), mock.patch.object(build_app, "WIN_HELPERS", exes), \
                        mock.patch.object(build_app.subprocess, "run") as run:
                    build_app.pyinstaller(tmp, "icon.ico", onefile=windows, ver="0.0.0")
                cmd = run.call_args.args[0]
                packed = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--add-binary"]
                self.assertEqual([p for p in packed if tmp in p], [f"{exes[0]}{build_app.SEP}."] if windows else [])


if __name__ == "__main__":
    unittest.main()
