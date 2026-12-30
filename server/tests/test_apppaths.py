"""apppaths.py: the paths the player chooses (the game, the download cache, the BeamMP launcher), from the system's
file window or typed (the user, 2026-10-25: "Open the explorer for that operating system but have a text input for
the path as fallback")."""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import apppaths  # noqa: E402


class CacheDirTest(unittest.TestCase):
    def test_kept_made_and_forgotten(self):
        with tempfile.TemporaryDirectory() as dd:
            where = os.path.join(dd, "other drive", "cache")
            d, err = apppaths.set_cache_dir(f' "{where}" ', dd)
            self.assertEqual((d, err), (where, None))
            self.assertTrue(os.path.isdir(where), "the folder is made")
            self.assertEqual(apppaths.saved_cache_dir(dd), where, "kept for the next start")
            self.assertEqual(apppaths.set_cache_dir("default", dd), (None, None))
            self.assertIsNone(apppaths.saved_cache_dir(dd), "back to the default")

    def test_probe_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as dd:
            cache = Path(dd) / "cache"
            cache.mkdir()
            previous = cache / ".bnge-write-test"
            previous.write_bytes(b"keep")
            self.assertEqual(apppaths.set_cache_dir(str(cache), dd), (str(cache), None))
            self.assertEqual(list(cache.iterdir()), [previous])
            self.assertEqual(previous.read_bytes(), b"keep")
            self.assertEqual(apppaths.saved_cache_dir(dd), str(cache))

    def test_probe_does_not_follow_a_link(self):
        with tempfile.TemporaryDirectory() as dd:
            cache = Path(dd) / "cache"
            cache.mkdir()
            previous = cache / ".bnge-write-test"
            target = Path(dd) / "other-file"
            target.write_bytes(b"other")
            try:
                previous.symlink_to(target)
            except (NotImplementedError, OSError) as e:
                self.skipTest(f"file links unavailable: {e}")
            self.assertEqual(apppaths.set_cache_dir(str(cache), dd), (str(cache), None))
            self.assertEqual(target.read_bytes(), b"other")
            self.assertTrue(previous.is_symlink())
            self.assertEqual(list(cache.iterdir()), [previous])

    def test_invalid_cache_leaves_previous_settings_intact(self):
        with tempfile.TemporaryDirectory() as dd:
            apppaths.save_app_settings(dd, launchMode="direct", cacheDir="saved")
            settings = Path(dd) / apppaths.APP_SETTINGS
            before = settings.read_bytes()
            where = str(settings / "cache")
            path, message = apppaths.set_cache_dir(where, dd)
            self.assertIsNone(path)
            self.assertIn("cannot use", message)
            self.assertEqual(settings.read_bytes(), before)

    def test_unusable_folder_is_an_error(self):
        with tempfile.TemporaryDirectory() as dd:
            blocker = os.path.join(dd, "a file")
            Path(blocker).write_text("x")
            d, err = apppaths.set_cache_dir(os.path.join(blocker, "cache"), dd)
            self.assertIsNone(d)
            self.assertIn("cannot use", err)
            self.assertIsNone(apppaths.saved_cache_dir(dd), "nothing kept")

    def test_drive_relative_path_refused(self):
        """GitHub #895: c:\\games\\beamng-cache with its backslashes dropped by the shell is c:gamesbeamng-cache,
        a folder under the current one (the home folder): refused, with how to write it."""
        for p in ("c:gamesbeamng-cache", '"C:games"', "d:"):
            self.assertTrue(apppaths.drive_relative(p), p)
        for p in (r"c:\games\beamng-cache", "c:/games/beamng-cache", r"\\server\share\cache", "/home/x/cache",
                  "cache", "", None, "~/cache"):
            self.assertFalse(apppaths.drive_relative(p), p)
        self.assertIn("c:/games/beamng-cache", apppaths.drive_relative_problem("c:gamesbeamng-cache"))
        with tempfile.TemporaryDirectory() as dd:
            d, err = apppaths.set_cache_dir("c:gamesbeamng-cache", dd)
            self.assertIsNone(d)
            self.assertIn("drive letter", err)
            self.assertIsNone(apppaths.saved_cache_dir(dd), "nothing kept")
        sys.path.insert(0, str(ROOT))
        import launcher
        with tempfile.TemporaryDirectory() as dd:
            with self.assertRaises(OSError):
                launcher.cache_dir_arg("c:gamesbeamng-cache", dd)
            self.assertIsNone(apppaths.saved_cache_dir(dd))
            where = os.path.join(dd, "games", "beamng-cache")
            self.assertEqual(launcher.cache_dir_arg(where, dd), where, "a full path with backslashes is kept")


class GameDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dd = os.path.join(self.tmp.name, "data")
        self.game = os.path.join(self.tmp.name, "Games", "BeamNG.drive")
        exe = os.path.join(self.game, apppaths.GAME_WIN if apppaths.IS_WIN else apppaths.GAME_LINUX)
        os.makedirs(os.path.dirname(exe))
        Path(exe).write_text("")
        self.exe = exe

    def tearDown(self):
        self.tmp.cleanup()

    def test_folder_program_or_its_bin_folder(self):
        for given in (self.game, self.exe, os.path.dirname(self.exe)):
            self.assertEqual(apppaths.game_folder(given), self.game, given)
        self.assertIsNone(apppaths.game_folder(self.tmp.name))
        self.assertIsNone(apppaths.game_folder(""))

    def test_kept_only_when_the_game_is_there(self):
        self.assertIsNone(apppaths.set_game_dir(self.tmp.name, self.dd))
        self.assertIsNone(apppaths.saved_game_dir(self.dd))
        self.assertEqual(apppaths.set_game_dir(self.exe, self.dd), self.game)
        self.assertEqual(apppaths.saved_game_dir(self.dd), self.game)
        apppaths.set_game_dir("default", self.dd)
        self.assertIsNone(apppaths.saved_game_dir(self.dd))

    def test_steam_library(self):
        self.assertTrue(apppaths.in_steam_library(os.path.join("x", "steamapps", "common", "BeamNG.drive")))
        self.assertFalse(apppaths.in_steam_library(self.game))


@unittest.skipIf(apppaths.IS_WIN, "Linux dialog programs")
class PickTest(unittest.TestCase):
    def test_commands(self):
        z = apppaths.pick_command("folder", "T", "/nonexistent", tool="zenity")[0]
        self.assertEqual(z[:2], ["zenity", "--file-selection"])
        self.assertIn("--directory", z)
        self.assertEqual(z[z.index("--filename") + 1], os.path.expanduser("~").rstrip("/") + "/", "home: no such start")
        k = apppaths.pick_command("file", "T", "/tmp", tool="kdialog")[0]
        self.assertEqual(k[:3], ["kdialog", "--getopenfilename", "/tmp"])

    def test_no_desktop_no_window(self):
        with mock.patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}):
            self.assertEqual(apppaths.pick("folder", "T"), ("none", None))
        with mock.patch.dict(os.environ, {"DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "gamescope"}):
            self.assertEqual(apppaths.pick("folder", "T"), ("none", None), "Steam's Game Mode")

    def test_answers(self):
        def run(out, code):
            return lambda *a, **k: subprocess.CompletedProcess(a, code, stdout=out)
        with mock.patch.object(apppaths, "pick_command", return_value=(["x"], {})):
            self.assertEqual(apppaths.pick("folder", "T", run=run(b"/d/cache\n", 0)), ("ok", "/d/cache"))
            self.assertEqual(apppaths.pick("folder", "T", run=run(b"", 1)), ("cancel", None))
            self.assertEqual(apppaths.pick("folder", "T", run=run(b"", 255)), ("none", None))


class InsideTest(unittest.TestCase):
    def test_inside(self):
        with tempfile.TemporaryDirectory() as d:
            folder = os.path.join(d, "game")
            os.makedirs(os.path.join(folder, "current", "mods"))
            os.makedirs(os.path.join(d, "game2"))
            for path, want in ((folder, True), (os.path.join(folder, "new", "x"), True), (folder + "2", False), (d, False),
                               (os.path.join(folder, "..", "game2"), False), ("", False)):
                self.assertIs(apppaths.inside(path, folder), want, path)
            current = os.path.join(folder, "current")
            self.assertTrue(apppaths.in_user_folder(os.path.join(folder, "x"), current), "beside the version folder")
            self.assertFalse(apppaths.in_user_folder(folder + "2", current))
            for path, want in ((current, False), (os.path.join(folder, "0.41"), False), (folder, True), (d, False),
                               (os.path.join(current, "x"), True), (os.path.join(current, "x", "current"), True)):
                self.assertIs(apppaths.other_user_folder(path, current), want, path)
            own = folder + "2"              # (a user folder that is no version folder)
            self.assertFalse(apppaths.other_user_folder(os.path.join(own, "current"), own))
            self.assertTrue(apppaths.other_user_folder(os.path.join(own, "x"), own))

    def test_on_a_drive(self):
        for windows, path, want in ((True, "C:\\x", True), (True, "d:/x", True), (True, "\\\\host\\share", False),
                                    (True, "//host/share", False), (True, "\\\\?\\UNC\\host\\x", False),
                                    (True, "\\??\\UNC\\host\\x", False), (True, "C:x", False),
                                    (False, "/home/x", True), (False, "//host/share", False)):
            with mock.patch.object(apppaths, "IS_WIN", windows):
                self.assertIs(apppaths.on_a_drive(path), want, path)

    @unittest.skipIf(apppaths.IS_WIN, "links need rights there")
    def test_through_a_link(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "game"))
            os.symlink(os.path.join(d, "game"), os.path.join(d, "link"))
            self.assertTrue(apppaths.inside(os.path.join(d, "link", "x"), os.path.join(d, "game")))


class ConfirmTest(unittest.TestCase):
    """apppaths.confirm: only the deliberate answer is a yes."""

    def ask(self, answers, tools=("zenity", "kdialog"), windows=False, text="a\\n <b>"):
        """confirm() with {tool: (exit code, stdout, stderr) or an exception}; self.argv: the commands run."""
        self.argv = []

        def run(argv, **kw):
            self.argv.append(argv)
            self.env = kw["env"]
            got = answers["powershell" if windows else argv[2] if argv[0] == "timeout" else argv[0]]
            if isinstance(got, Exception):
                raise got
            return subprocess.CompletedProcess(argv, got[0], stdout=got[1], stderr=got[2])
        with mock.patch.object(apppaths, "IS_WIN", windows), \
                mock.patch.object(apppaths, "windows_helper", return_value=None), \
                mock.patch.object(apppaths.shutil, "which", side_effect=lambda n: n if windows or n in tools else None), \
                mock.patch.dict(os.environ, {"DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "KDE", "WINEPREFIX": "",
                                             "GAMESCOPE_WAYLAND_DISPLAY": ""}):
            return apppaths.confirm("T", text, "Allow", "Don't allow", run=run)

    def test_zenity(self):
        for got, want in (((0, b"allow\n", b""), "yes"), ((0, b"\n", b""), "no"), ((0, b"", b""), "no"),
                          ((1, b"allow", b""), "no"), ((5, b"allow\n", b""), "timeout")):
            self.assertEqual(self.ask({"zenity": got}, text="a\\n <b> & c_d"), want, got)
        self.assertEqual(len(self.argv), 1)
        argv = self.argv[0]
        self.assertEqual(argv[:2], ["zenity", "--entry"])
        self.assertNotIn("--entry-text", argv, "the box is empty at first")
        self.assertEqual(argv[argv.index("--timeout") + 1:], [str(apppaths.CONFIRM_S)])
        shown = argv[argv.index("--text") + 1]
        self.assertTrue(shown.startswith("a\\\\n <b> & c__d\n\n"), "shown as written: " + shown)
        self.assertIn("type the word allow", shown)
        self.assertEqual(self.ask({"zenity": subprocess.TimeoutExpired("zenity", 1)}), "timeout")

    def test_only_the_word_typed_is_a_yes(self):
        for tool in ("zenity", "kdialog"):
            for typed, want in (("allow", "yes"), (" Allow ", "yes"), ("ALLOW", "yes"), ("", "no"), ("yes", "no"),
                                ("wasd", "no"), ("aw", "no"), ("   ", "no"), ("allow it", "no"), ("don't allow", "no")):
                with self.subTest(tool=tool, typed=typed):
                    self.assertEqual(self.ask({tool: (0, typed.encode() + b"\n", b"")}, tools=(tool,)), want)
        self.assertFalse(set(apppaths.ALLOW_WORD) <= set("wasd "), "more than the driving keys")

    def test_the_next_tool_when_one_does_not_start(self):
        for broken in ((1, b"", b"zenity: error while loading shared libraries: x"),
                       (1, b"", b"Gtk-WARNING **: cannot open display: :0"),
                       (1, b"", b"(zenity:7): Gtk-WARNING **: 10:00:00.000: Failed to open display"),
                       (255, b"", b"unknown option"), (-11, b"", b""), OSError()):
            self.assertEqual(self.ask({"zenity": broken, "kdialog": (0, b"allow\n", b"")}), "yes")
            self.assertEqual(self.ask({"zenity": broken}, tools=("zenity",)), "none")

    def test_kdialog(self):
        for got, want in (((0, b"allow\n", b""), "yes"), ((0, b"\n", b""), "no"), ((0, b"", b""), "no"),
                          ((1, b"allow", b""), "no"), ((254, b"allow", b""), "none")):
            self.assertEqual(self.ask({"kdialog": got}, tools=("kdialog",), text="a\\n <b> & c_d"), want, got)
        argv = self.argv[0]
        shown, *start = argv[argv.index("--inputbox") + 1:]
        self.assertEqual(start, [""], "the box is empty at first")
        self.assertTrue(shown.startswith("a\\\\n \u2039b> && c_d\n\n"), "shown as written: " + shown)
        self.assertIn("type the word allow", shown)
        self.assertEqual(self.ask({"kdialog": (124, b"", b"")}, tools=("kdialog", "timeout")), "timeout")
        self.assertEqual(self.argv[0][:3], ["timeout", str(apppaths.CONFIRM_S), "kdialog"])

    def test_windows(self):
        for got, want in (((0, b"Yes", b""), "yes"), ((0, b"No", b""), "no"), ((0, b"", b""), "none"),
                          ((0, b"Timeout", b""), "timeout"), ((0, b"Yes, No", b""), "none"),
                          ((1, b"Yes", b""), "none")):
            self.assertEqual(self.ask({"powershell": got}, windows=True), want, got)
        self.assertEqual([self.env["BNGE_ASK_" + k] for k in ("TEXT", "YES", "NO", "SERVER")],
                         ["a\\n <b>", "Allow", "Don't allow", str(os.getpid())])
        for name in set(re.findall(r"\$env:(BNGE_ASK_\w+)", apppaths.PS_ASK)):
            self.assertIn(name, self.env)

    def test_no_window_here(self):
        self.assertEqual(self.ask({}, tools=()), "none")
        for env in ({"DISPLAY": "", "WAYLAND_DISPLAY": ""}, {"DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "gamescope"}):
            with mock.patch.object(apppaths, "IS_WIN", False), mock.patch.dict(os.environ, env):
                self.assertEqual(apppaths.confirm("T", "t", "y", "n", run=mock.Mock(side_effect=AssertionError)), "none")
        with mock.patch.object(apppaths, "IS_WIN", True), mock.patch.dict(os.environ, {"WINEPREFIX": "/w"}):
            self.assertEqual(apppaths.confirm("T", "t", "y", "n", run=mock.Mock(side_effect=AssertionError)), "none")


class ApprovalsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dd = os.path.join(self.tmp.name, "data")
        self.asked = 0

    def make(self, *answers, run="1"):
        it = iter(answers)

        def confirm(*a):
            self.asked += 1
            return next(it)
        return apppaths.Approvals(self.dd, confirm=confirm, run=run)

    def test_a_yes_is_kept(self):
        self.assertEqual(self.make("yes").ask("a", "t"), "yes")
        b = self.make()
        self.assertTrue(b.allowed("a") and not b.allowed("b") and not b.allowed(None))
        self.assertEqual((b.ask("a", "t"), self.asked), ("yes", 1))
        b.forget("a")
        self.assertFalse(self.make().allowed("a"))
        self.assertEqual(self.make("yes").ask("p", "t", keep=False), "yes")
        self.assertFalse(b.allowed("p"), "keep=False: for this once")

    def test_forget_says_when_it_could_not(self):
        a = self.make("yes")
        a.forget("a")                   # (no file yet: nothing to take back)
        a.ask("a", "t")
        with mock.patch.object(a, "_write", side_effect=OSError("disk full")), self.assertRaises(OSError):
            a.forget("a")
        self.assertTrue(a.allowed("a"))
        a.forget("a")
        self.assertFalse(a.allowed("a"))
        os.remove(a.path)
        os.makedirs(a.path)             # (a file that cannot be opened)
        with self.assertRaises(OSError):
            a.forget("a")

    def test_forgotten_while_the_question_is_open(self):
        for full in (False, True):
            with self.subTest(full=full):
                def confirm(*args):
                    if full:
                        with mock.patch.object(a, "_read", side_effect=OSError("disk")), self.assertRaises(OSError):
                            a.forget("a")
                    else:
                        a.forget("a")
                    return "yes"
                a = apppaths.Approvals(self.dd, confirm=confirm, run="1")
                self.assertEqual(a.ask("a", "t"), "removed")
                self.assertFalse(a.allowed("a"))
                a.confirm = lambda *args: "yes"
                since = a.forgets("a")
                a.forget("b")
                self.assertEqual(a.ask("a", "t", since=since), "yes", "asked again; another key's does not matter")
                a.forget("a")
                a.confirm = mock.Mock(side_effect=AssertionError)
                self.assertEqual(a.ask("a", "t", since=since), "removed", "forgotten before the window: none opens")
        self.assertIn("Remove was pressed", apppaths.answer_text("removed", "--x"))

    def test_a_no_holds_for_the_run(self):
        self.assertEqual(self.make("no").ask("a", "t"), "no")
        self.assertEqual((self.make().ask("a", "t"), self.asked), ("no", 1), "a restarted server is the same run")
        self.assertEqual(self.make("yes", run="2").ask("a", "t"), "yes")

    def test_a_timeout_is_asked_once_more(self):
        a = self.make("timeout", "timeout")
        self.assertEqual([a.ask("a", "t") for _ in range(3)], ["timeout", "limit", "limit"])
        self.assertEqual(self.asked, 2)

    def test_at_most_four(self):
        a = self.make(*["no"] * 9)
        self.assertEqual([a.ask(k, "t") for k in "abcdef"], ["no"] * 4 + ["limit"] * 2)
        self.assertEqual(self.asked, 4)

    def test_no_window_is_no_refusal(self):
        a = self.make("none", "none", "none", "none", "none", "yes")
        self.assertEqual([a.ask("a", "t") for _ in range(6)], ["none"] * 5 + ["yes"])

    def test_an_option_clears_a_refusal(self):
        a = self.make("no")
        a.ask("a", "t")
        apppaths.Approvals(self.dd, run="1").allow("a")
        self.assertEqual(a.ask("a", "t"), "yes")

    def test_one_question_at_a_time(self):
        opened, go, got = threading.Event(), threading.Event(), []

        def confirm(*a):
            opened.set()
            go.wait(20)
            return "yes"
        a = apppaths.Approvals(self.dd, confirm=confirm, run="1")
        t = threading.Thread(target=lambda: got.append(a.ask("a", "t")))
        t.start()
        self.assertTrue(opened.wait(20))
        self.assertEqual(self.make().ask("b", "t"), "busy")
        go.set()
        t.join(20)
        self.assertEqual(got, ["yes"])

    def test_two_processes_keep_all_answers(self):
        """The launcher and the world server write the same file."""
        code = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport apppaths\n"
                "a = apppaths.Approvals(sys.argv[2], run='1')\nprint('ready', flush=True)\nsys.stdin.readline()\n"
                "for i in range(60):\n    a.allow(f'{sys.argv[3]}{i}')\n"
                "a._refuse(sys.argv[3], 'no')\n")
        ps = [subprocess.Popen([sys.executable, "-c", code, str(ROOT), self.dd, name], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, text=True) for name in "ab"]
        try:
            for p in ps:
                self.assertEqual(p.stdout.readline().strip(), "ready")
            for p in ps:
                p.stdin.write("go\n")
                p.stdin.flush()
            for p in ps:
                self.assertEqual(p.wait(60), 0)
        finally:
            for p in ps:
                p.kill()
                p.wait()
                p.stdin.close()
                p.stdout.close()
        got = json.loads(Path(self.dd, apppaths.APPROVALS).read_text(encoding="utf-8"))
        self.assertEqual(set(got["allowed"]), {f"{n}{i}" for n in "ab" for i in range(60)})
        self.assertEqual(got["refused"]["items"], {"a": ["no"], "b": ["no"]})
        self.assertEqual([n for n in os.listdir(self.dd) if n.endswith(".tmp")], [])

    def test_a_broken_file_allows_nothing(self):
        os.makedirs(self.dd)
        for text in ("{", "[]", '{"allowed": ["a"], "refused": 3}', json.dumps({"allowed": "a"})):
            Path(self.dd, apppaths.APPROVALS).write_text(text)
            self.assertFalse(self.make().allowed("a"), text)
        self.assertEqual(self.make("yes").ask("a", "t"), "yes")

    def test_not_saved(self):
        Path(self.dd).write_text("a file where the folder should be")
        a = self.make("yes", "no")
        self.assertEqual([a.ask("a", "t"), a.ask("b", "t"), a.ask("b", "t")], ["unsaved", "no", "no"])
        self.assertEqual(self.asked, 2, "the refusal held although it could not be written")

    def test_keys(self):
        self.assertEqual(apppaths.addon_key("Some-One/Tool.x"), "addon:some-one/tool.x")
        for bad in ("a", "a/b/c", "a/..", "", None, "a/b\n", "a b/c"):
            self.assertIsNone(apppaths.addon_key(bad), bad)


class SetAppPathTest(unittest.TestCase):
    """earthd.set_app_path: the settings page's typed and picked paths."""

    def setUp(self):
        sys.path.insert(0, str(ROOT / "server"))
        import earthd
        self.earthd = earthd
        self.bm = earthd._app_modules()[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dd = os.path.join(self.tmp.name, "data")
        self.user = os.path.join(self.tmp.name, "user", "current")
        os.makedirs(self.user)
        p = mock.patch.object(apppaths, "data_dir", return_value=self.dd)
        p.start()
        self.addCleanup(p.stop)
        self.exe = self.program(self.tmp.name, "tools")
        self.cache = os.path.join(self.tmp.name, "new", "cache")
        self.texts = []

    def program(self, *parts):
        p = os.path.join(*parts, self.bm.EXE)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        Path(p).write_bytes(b"x")
        os.chmod(p, 0o755)
        return p

    def set(self, what, path, answer="no", picked=False, run="1"):
        def confirm(title, text, yes, no):
            self.texts.append(text)
            return answer
        return self.earthd.set_app_path(what, path, self.user, apppaths.Approvals(self.dd, confirm=confirm, run=run),
                                        picked)

    def test_typed_is_asked(self):
        self.assertFalse(self.set("beammp", os.path.dirname(self.exe))["ok"])
        self.assertFalse(self.set("cache", self.cache)["ok"])
        self.assertIsNone(self.bm.remembered(self.dd))
        self.assertIsNone(apppaths.saved_cache_dir())
        self.assertFalse(os.path.exists(os.path.dirname(self.cache)), "a No makes no folder")
        self.assertIn(self.exe, self.texts[0], "the program itself is named, not its folder")
        self.assertTrue(self.set("beammp", self.exe, "yes", run="2")["ok"])
        self.assertTrue(self.set("cache", self.cache, "yes", run="2")["ok"])
        self.assertEqual((self.bm.remembered(self.dd), apppaths.saved_cache_dir()), (self.exe, self.cache))
        self.assertEqual(len(self.texts), 4)

    def test_picked_and_default_are_not(self):
        self.assertTrue(self.set("beammp", self.exe, picked=True)["ok"])
        self.assertTrue(self.set("cache", self.cache, picked=True)["ok"])
        self.assertTrue(self.set("cache", "default")["ok"])
        self.assertIsNone(apppaths.saved_cache_dir())
        self.assertEqual(self.texts, [])

    def test_never_in_the_games_user_folder(self):
        for picked in (False, True):
            self.assertIn("user folder", self.set("beammp", self.program(self.user, "mods"), "yes", picked)["text"])
            self.assertIn("user folder", self.set("cache", os.path.join(self.user, "..", "c"), "yes", picked)["text"])
        self.assertIn("characters", self.set("cache", self.cache + "\u202e", "yes")["text"])
        self.assertIn("too long", self.set("cache", os.path.join(self.cache, "x" * apppaths.SHOWN_MAX), "yes")["text"])
        self.assertEqual(self.texts, [])

    def test_a_typed_network_path_is_not_looked_up(self):
        with mock.patch.object(self.bm, "launcher_at", side_effect=AssertionError), \
                mock.patch.object(apppaths, "in_user_folder", side_effect=AssertionError):
            for what in ("beammp", "cache"):
                self.assertIn("network", self.set(what, "//host/share/x", "yes")["text"])
        self.assertEqual(self.texts, [])

    def test_picked_is_the_windows_path(self):
        """app_path with pick: the path is the one the system's window gave."""
        import asyncio
        seen, sent = [], []

        async def go():
            c = mock.Mock(loop=asyncio.get_running_loop(), send=sent.append)
            c.s = mock.Mock(picking=None, cache_dir=self.dd, user_dir=self.user)
            for m in ({"what": "beammp", "path": self.exe, "picked": True}, {"what": "beammp", "path": self.exe, "pick": 1},
                      {"what": "beammp", "path": self.exe, "pick": True}):
                await self.earthd.Connection.app_path(c, m)
        with mock.patch.object(self.earthd, "set_app_path", side_effect=lambda *a: seen.append((a[1], a[4])) or {}), \
                mock.patch.object(self.earthd, "pick_app_path", return_value=("ok", "/from/window")):
            asyncio.run(go())
        self.assertEqual(seen, [(self.exe, False), (self.exe, False), ("/from/window", True)])


class LauncherTest(unittest.TestCase):
    """The launcher's side: a BeamMP launcher saved by an older version, and --allow-addon."""

    def setUp(self):
        import bmplaunch
        import launcher
        self.bm, self.launcher = bmplaunch, launcher
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dd = os.path.join(self.tmp.name, "data")
        self.user = os.path.join(self.tmp.name, "user", "current")
        self.said = []
        p = mock.patch.object(launcher, "say", side_effect=self.said.append)
        p.start()
        self.addCleanup(p.stop)
        self.home = os.path.join(self.tmp.name, "home")         # (where bmplaunch.find looks: not this PC's own)
        p = mock.patch.dict(os.environ, {"HOME": self.home, "USERPROFILE": self.home, "BEAMMP_LAUNCHER": "", "PATH": "",
                                         "APPDATA": os.path.join(self.home, "AppData", "Roaming")})
        p.start()
        self.addCleanup(p.stop)

    def confirm(self, answer, *where, typed=None):
        exe = os.path.join(self.tmp.name, *(where or ("tools",)), self.bm.EXE)
        os.makedirs(os.path.dirname(exe), exist_ok=True)
        Path(exe).write_bytes(b"x")
        self.bm.save_settings(self.dd, launcher=exe, confirmed=None)
        approvals = apppaths.Approvals(self.dd, confirm=lambda *a: answer, run=answer)
        with mock.patch.object(self.launcher.sys, "stdin", mock.Mock(isatty=lambda: typed is not None)):
            self.launcher.confirm_beammp(self.dd, self.user, ask=lambda q: typed, approvals=approvals)
        return {self.bm.remembered(self.dd): "used", self.bm.unconfirmed(self.dd): "waits"}.get(exe, "forgotten")

    def test_an_older_versions_launcher(self):
        self.assertEqual(self.confirm("yes"), "used")
        self.assertEqual(self.confirm("no"), "forgotten")
        self.assertEqual(self.confirm("none"), "waits")
        self.assertIn("--beammp-launcher", self.said[-1])
        self.assertEqual(self.confirm("none", typed="y"), "used")
        self.assertEqual(self.confirm("none", typed=""), "forgotten", "Enter is no")
        self.assertEqual(self.confirm("yes", "user", "x"), "forgotten", "in the game's user folder")

    def program(self, *parts, age=0):
        exe = os.path.join(*parts, self.bm.EXE)
        os.makedirs(os.path.dirname(exe), exist_ok=True)
        Path(exe).write_bytes(b"x")
        os.chmod(exe, 0o755)
        os.utime(exe, (2_000_000 - age, 2_000_000 - age))
        return exe

    def test_a_saved_one_in_a_place_that_is_looked_in(self):
        """Found there without the saved path: nothing to ask. Not the one found: asked, and a No holds."""
        saved = self.program(self.dd, "beammp", age=1000)
        self.bm.save_settings(self.dd, launcher=saved)
        asked = []

        def window(*a):
            asked.append(a)
            return "no"
        approvals = apppaths.Approvals(self.dd, confirm=window, run="1")
        self.launcher.confirm_beammp(self.dd, self.user, approvals=approvals)
        self.assertEqual((asked, self.bm.find(self.dd, user_dir=self.user)), ([], saved))
        other = self.program(self.home, *(("AppData", "Roaming", "BeamMP-Launcher") if apppaths.IS_WIN else
                                          (".local", "bin")))
        self.launcher.confirm_beammp(self.dd, self.user, approvals=approvals)
        self.assertEqual((len(asked), self.bm.find(self.dd, user_dir=self.user)), (1, other))
        os.remove(other)
        self.assertIsNone(self.bm.find(self.dd, user_dir=self.user), "the No holds")
        self.launcher.confirm_beammp(self.dd, self.user, approvals=approvals)
        self.assertEqual(len(asked), 1)

    def test_allow_addon(self):
        self.launcher.allow_addon("Some/Tool", self.dd)
        self.assertTrue(apppaths.Approvals(self.dd).allowed("addon:some/tool"))
        self.launcher.allow_addon("nonsense", self.dd)
        self.assertIn("not a GitHub repository", self.said[-1])


class AskPathTest(unittest.TestCase):
    def answers(self, *texts):
        it = iter(texts)
        return lambda prompt: next(it)

    def test_typed(self):
        said = []
        got = apppaths.ask_path("Where?", "folder", lambda p: p if p.endswith("ok") else None,
                                ask=self.answers("/nope", "/x/ok"), say=said.append)
        self.assertEqual(got, "/x/ok")
        self.assertTrue(any("Not found" in s for s in said))

    def test_window_then_text_when_there_is_none(self):
        with mock.patch.object(apppaths, "pick", return_value=("none", None)):
            got = apppaths.ask_path("Where?", "folder", lambda p: p, ask=self.answers("", "/typed"), say=lambda m: None)
        self.assertEqual(got, "/typed")     # (as typed: accept, the caller's, makes it a path of this system)

    def test_window_choice(self):
        with mock.patch.object(apppaths, "pick", return_value=("ok", "/picked")):
            self.assertEqual(apppaths.ask_path("Where?", "file", lambda p: p, ask=self.answers(""), say=lambda m: None),
                             "/picked")

    def test_skip(self):
        self.assertIsNone(apppaths.ask_path("Where?", "folder", lambda p: p, ask=self.answers("s"), say=lambda m: None))


if __name__ == "__main__":
    unittest.main()
