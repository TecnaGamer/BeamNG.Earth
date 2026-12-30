"""Installer dependency failures: no DuckDB source build on Windows, and a usable recovery path."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import install  # noqa: E402


class UserFolderPlan(unittest.TestCase):
    def test_local_library_name_is_literal_and_versions_follow_current(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(install, "IS_WIN", True):
            local = Path(tmp) / "Local [SSD]"
            current = local / "BeamNG" / "BeamNG.drive" / "current"
            old = local / "BeamNG.drive"
            for d in (current, old / "0.31", old / "0.28", old / "hidden"):
                d.mkdir(parents=True)
            (old / "1").write_text("not a folder")
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}):
                self.assertEqual(install.candidate_user_dirs(),
                                 [str(current), str(old / "0.31"), str(old / "0.28")])

    def test_user_choice_retries_and_eof_keeps_first(self):
        args = mock.Mock(user_dir=None, yes=False, dry_run=False)
        with mock.patch.object(install, "candidate_user_dirs", return_value=["a", "b"]), \
                mock.patch("builtins.input", side_effect=["0", "3", EOFError()]) as read, \
                mock.patch.object(install, "say"):
            self.assertEqual(install.choose_user_dir(args), "a")
            self.assertEqual(read.call_count, 3)

    def test_explicit_dry_run_skips_discovery_and_creation(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(install, "candidate_user_dirs") as discover, \
                mock.patch.object(install, "say"), mock.patch.object(install, "ask") as ask:
            path = os.path.join(tmp, "current")
            args = mock.Mock(user_dir=path, yes=True, dry_run=True)
            self.assertEqual(install.choose_user_dir(args), path)
            self.assertFalse(os.path.exists(path))
            discover.assert_not_called()
            ask.assert_not_called()


class SetupVenv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.venv = os.path.join(self.tmp.name, ".venv")
        self.stamp = os.path.join(self.venv, ".requirements.sha256")
        for name, value in (("VENV", self.venv), ("REQ_STAMP", self.stamp)):
            patch = mock.patch.object(install, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def existing_venv(self, windows):
        py = os.path.join(self.venv, "Scripts", "python.exe") if windows else os.path.join(self.venv, "bin", "python")
        os.makedirs(os.path.dirname(py), exist_ok=True)
        Path(py).touch()
        return py

    def test_success_uses_the_existing_interpreter_and_stamps_requirements(self):
        # The existing environment can differ from the Python running install.py (or start.py).
        for windows in (True, False):
            with self.subTest(windows=windows), mock.patch.object(install, "IS_WIN", windows):
                py = self.existing_venv(windows)
                with mock.patch.object(install.subprocess, "run", side_effect=[
                        mock.Mock(returncode=0), mock.Mock(returncode=0, stdout="numpy / Pillow\n")]) as run:
                    install.setup_venv(dry_run=False)
                cmd = run.call_args_list[0].args[0]
                self.assertEqual(cmd[:4], [py, "-m", "pip", "install"])
                self.assertEqual("--only-binary=duckdb" in cmd, windows)
                self.assertEqual(cmd[-2:], ["-r", install.REQUIREMENTS])
                self.assertEqual(Path(self.stamp).read_text(), install.requirements_hash())

    def test_missing_windows_wheel_explains_how_to_replace_the_existing_venv(self):
        with mock.patch.object(install, "IS_WIN", True):
            py = self.existing_venv(True)
            Path(self.stamp).write_text("old requirements")
            with mock.patch.object(install.subprocess, "run", return_value=mock.Mock(returncode=1)) as run:
                with self.assertRaises(SystemExit) as error:
                    install.setup_venv(dry_run=False)
            self.assertEqual(error.exception.code, 1)
            self.assertEqual(run.call_count, 1)
            self.assertIn("--only-binary=duckdb", run.call_args.args[0])
            self.assertTrue(os.path.isfile(py))
            self.assertEqual(Path(self.stamp).read_text(), "old requirements")
        message = self.output.getvalue()
        for text in ("No matching distribution found", "64-bit Python 3.12", "rename", "unused backup name",
                     "py -3.12 install.py", "does not replace an existing .venv", "standalone Windows .exe"):
            self.assertIn(text, message)

    def test_failed_linux_install_keeps_the_network_hint_without_windows_commands(self):
        with mock.patch.object(install, "IS_WIN", False):
            self.existing_venv(False)
            with mock.patch.object(install.subprocess, "run", return_value=mock.Mock(returncode=1)):
                with self.assertRaises(SystemExit):
                    install.setup_venv(dry_run=False)
        self.assertIn("Check your internet connection", self.output.getvalue())
        self.assertNotIn("py -3.12", self.output.getvalue())
        self.assertFalse(os.path.exists(self.stamp))

    def test_failed_import_does_not_mark_requirements_as_ready(self):
        with mock.patch.object(install, "IS_WIN", True):
            self.existing_venv(True)
            with mock.patch.object(install.subprocess, "run", side_effect=[
                    mock.Mock(returncode=0), mock.Mock(returncode=1, stderr="broken import")]):
                with self.assertRaises(SystemExit):
                    install.setup_venv(dry_run=False)
        self.assertIn("broken import", self.output.getvalue())
        self.assertFalse(os.path.exists(self.stamp))

    def test_dry_run_does_not_create_an_environment_or_run_pip(self):
        with mock.patch.object(install.subprocess, "run") as run:
            install.setup_venv(dry_run=True)
        run.assert_not_called()
        self.assertFalse(os.path.exists(self.venv))


class ModsAfterUpdate(unittest.TestCase):
    """ensure_mods_not_disabled: the game's "mods disabled after an update" setting cleared (Discord 2026-11-05: "the
    mods were disabled by the game itself after the update"), as its main menu's button does; nothing else."""

    def settings(self, d, data=None):
        import json
        p = os.path.join(d, "settings", "settings.json")
        if data is not None:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                json.dump(data, f)
        with open(p, encoding="utf-8") as f:
            return json.load(f)

    def test_cleared_others_kept(self):
        with tempfile.TemporaryDirectory() as d:
            self.settings(d, {"disableModsAfterUpdate": True, "onlineFeatures": "enable", "GraphicDisplayModes": "x"})
            self.assertTrue(install.ensure_mods_not_disabled(d))
            got = self.settings(d)
            self.assertIs(got["disableModsAfterUpdate"], False)
            self.assertEqual((got["onlineFeatures"], got["GraphicDisplayModes"]), ("enable", "x"))
            self.assertFalse(install.ensure_mods_not_disabled(d), "already off: nothing written")

    def test_absent_or_unreadable(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(install.ensure_mods_not_disabled(d), "no settings file")
            self.settings(d, {"onlineFeatures": "enable"})
            self.assertFalse(install.ensure_mods_not_disabled(d), "no setting")
            with open(os.path.join(d, "settings", "settings.json"), "w", encoding="utf-8") as f:
                f.write("{not json")
            self.assertFalse(install.ensure_mods_not_disabled(d), "unreadable: left alone")

    def test_not_while_the_game_runs(self):
        with tempfile.TemporaryDirectory() as d:
            self.settings(d, {"disableModsAfterUpdate": True})
            with unittest.mock.patch.object(install, "MOD_SRC", d), \
                    unittest.mock.patch.object(install.modtextures, "plan", return_value={}), \
                    unittest.mock.patch.object(install, "tree_hash", return_value="same"):
                os.makedirs(os.path.join(d, "mods", "unpacked", install.MOD_NAME), exist_ok=True)
                install.install_mod(d, True, dry_run=False, quiet=True, game_running=True)
                self.assertIs(self.settings(d)["disableModsAfterUpdate"], True, "open game: its settings untouched")
                install.install_mod(d, True, dry_run=False, quiet=True)
                self.assertIs(self.settings(d)["disableModsAfterUpdate"], False)


class ModActive(unittest.TestCase):
    """ensure_mod_active: the mod turned back on in mods/db.json (a BeamMP server turns it off), nothing else."""

    def write(self, d, db):
        os.makedirs(os.path.join(d, "mods"), exist_ok=True)
        with open(os.path.join(d, "mods", "db.json"), "w", encoding="utf-8") as f:
            import json
            json.dump(db, f)

    def read(self, d):
        import json
        with open(os.path.join(d, "mods", "db.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_turned_back_on_others_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(d, {"header": {"version": 1.1}, "mods": {install.MOD_NAME: {"active": False, "modname": "x"},
                                                                "other": {"active": False}}})
            self.assertTrue(install.ensure_mod_active(d))
            db = self.read(d)
            self.assertIs(db["mods"][install.MOD_NAME]["active"], True)
            self.assertEqual(db["mods"][install.MOD_NAME]["modname"], "x")
            self.assertIs(db["mods"]["other"]["active"], False, "another mod stays as it was")
            self.assertEqual(db["header"], {"version": 1.1})
            self.assertFalse(install.ensure_mod_active(d), "already on: nothing written")

    def test_no_list_or_no_entry(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(install.ensure_mod_active(d))
            self.write(d, {"mods": {}})
            self.assertFalse(install.ensure_mod_active(d))
            with open(os.path.join(d, "mods", "db.json"), "w", encoding="utf-8") as f:
                f.write("{broken")
            self.assertFalse(install.ensure_mod_active(d))


class RunningGameReload(unittest.TestCase):
    """reload_running_game: the one-shot script written to the user folder, the reload sent through the game's pipe;
    with no game to take it, the script removed again."""

    def files(self, d):
        return [os.path.join(d, *rel.split("/")) for rel in install.RELOADED_FILES]

    def test_sent_keeps_the_script(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(install, "send_game_command",
                                                                   return_value=True) as send:
            self.assertTrue(install.reload_running_game(d))
            send.assert_called_once_with(install.RELOAD_COMMAND)
            for path in self.files(d):
                self.assertTrue(os.path.isfile(path), path)
            install.clear_reload_files(d)
            for path in self.files(d):
                self.assertFalse(os.path.exists(path), path)
            self.assertFalse(os.path.exists(os.path.join(d, "scripts", "beamng_earth_reload")))

    def test_no_game_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(install, "send_game_command", return_value=False):
            self.assertFalse(install.reload_running_game(d))
            for path in self.files(d):
                self.assertFalse(os.path.exists(path), path)

    @unittest.skipIf(os.name == "nt", "a FIFO")
    def test_pipe_without_a_reader_does_not_block(self):
        with tempfile.TemporaryDirectory() as d:
            fifo = os.path.join(d, "pipe")
            os.mkfifo(fifo)
            with mock.patch.object(install, "GAME_PIPE", fifo):
                self.assertFalse(install.send_game_command(b"v1/x"), "no game reading: refused, not waiting")
                r = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
                try:
                    self.assertTrue(install.send_game_command(b"v1/x"))
                    self.assertEqual(os.read(r, 100), b"v1/x")
                finally:
                    os.close(r)
            with mock.patch.object(install, "GAME_PIPE", os.path.join(d, "none")):
                self.assertFalse(install.send_game_command(b"v1/x"))


class ModUpdateTimes(unittest.TestCase):
    """The game repacks a terrain texture (seconds, on its main thread) when the file is newer than its cache entry:
    an update keeps an unchanged file's time and gives a changed one the current time."""

    def test_unchanged_files_keep_their_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, user = os.path.join(tmp, "src"), os.path.join(tmp, "user")
            dest = os.path.join(user, "mods", "unpacked", install.MOD_NAME)
            os.makedirs(src)
            os.makedirs(dest)
            for root, files in ((src, {"tex.png": b"same", "code.lua": b"new"}),
                                (dest, {"tex.png": b"same", "code.lua": b"old"})):
                for name, data in files.items():
                    with open(os.path.join(root, name), "wb") as f:
                        f.write(data)
            with open(os.path.join(src, "added.png"), "wb") as f:
                f.write(b"added")
            old = 1_600_000_000
            for name in ("tex.png", "code.lua"):
                os.utime(os.path.join(dest, name), (old, old))
            for name in ("tex.png", "code.lua", "added.png"):
                os.utime(os.path.join(src, name), (old + 50, old + 50))
            with mock.patch.object(install, "MOD_SRC", src), contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.object(install.modtextures, "plan", return_value={}):
                self.assertEqual(install.install_mod(user, True, dry_run=False, quiet=True), "updated")
            mtime = lambda name: os.stat(os.path.join(dest, name)).st_mtime     # noqa: E731
            self.assertEqual(mtime("tex.png"), old, "unchanged: the time of the copy it replaced")
            now = __import__("time").time()
            self.assertGreater(mtime("code.lua"), now - 60, "changed: now (newer than any cache of the old content)")
            self.assertGreater(mtime("added.png"), now - 60, "new: now")
            with open(os.path.join(dest, "code.lua"), "rb") as f:
                self.assertEqual(f.read(), b"new")

    def test_sync_in_place_preserves_times_generated_and_prunes_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, user = os.path.join(tmp, "src"), os.path.join(tmp, "user")
            dest = os.path.join(user, "mods", "unpacked", install.MOD_NAME)
            os.makedirs(src)
            os.makedirs(dest)
            # Unchanged file, changed file, new file
            with open(os.path.join(src, "same.json"), "wb") as f:
                f.write(b"{}")
            with open(os.path.join(dest, "same.json"), "wb") as f:
                f.write(b"{}")
            with open(os.path.join(src, "mod.lua"), "wb") as f:
                f.write(b"v2")
            with open(os.path.join(dest, "mod.lua"), "wb") as f:
                f.write(b"v1")
            with open(os.path.join(src, "new.lua"), "wb") as f:
                f.write(b"added")
            # Stale file inside stale directory
            stale_dir = os.path.join(dest, "obsolete", "nested")
            os.makedirs(stale_dir)
            with open(os.path.join(stale_dir, "old.txt"), "wb") as f:
                f.write(b"stale")
            # GENERATED file (only in dest, not in src)
            gen_rel = install.GENERATED[0]
            gen_path = os.path.join(dest, *gen_rel.split("/"))
            os.makedirs(os.path.dirname(gen_path), exist_ok=True)
            with open(gen_path, "wb") as f:
                f.write(b"return true\n")

            old_ns = (1_600_000_000_123_456_000, 1_600_000_000_456_789_000)
            os.utime(os.path.join(dest, "same.json"), ns=old_ns)
            os.utime(os.path.join(dest, "mod.lua"), ns=old_ns)
            os.utime(gen_path, ns=old_ns)
            for name in ("same.json", "mod.lua", "new.lua"):
                os.utime(os.path.join(src, name), (1_600_000_050, 1_600_000_050))

            with mock.patch.object(install, "MOD_SRC", src), contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.object(install.modtextures, "plan", return_value={}):
                self.assertEqual(install.install_mod(user, True, dry_run=False, quiet=True), "updated")

            st_same = os.stat(os.path.join(dest, "same.json"))
            self.assertEqual(st_same.st_mtime_ns, old_ns[1])
            st_gen = os.stat(gen_path)
            self.assertTrue(os.path.isfile(gen_path))
            self.assertEqual((st_gen.st_atime_ns, st_gen.st_mtime_ns), old_ns)
            with open(gen_path, "rb") as f:
                self.assertEqual(f.read(), b"return true\n")

            now = __import__("time").time()
            self.assertGreater(os.stat(os.path.join(dest, "mod.lua")).st_mtime, now - 60)
            with open(os.path.join(dest, "mod.lua"), "rb") as f:
                self.assertEqual(f.read(), b"v2")
            with open(os.path.join(dest, "new.lua"), "rb") as f:
                self.assertEqual(f.read(), b"added")

            self.assertFalse(os.path.exists(os.path.join(dest, "obsolete")))

    def test_recheck_when_content_changed_at_same_size_and_mtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dest = os.path.join(tmp, "src"), os.path.join(tmp, "dest")
            for folder in (dest, src):
                os.makedirs(folder)
                with open(os.path.join(folder, "map"), "wb") as f:
                    f.write(b"x" * 131073)
            old_ns = (1_600_000_000_123_456_000, 1_600_000_000_456_789_000)
            os.utime(os.path.join(dest, "map"), ns=old_ns)
            install._sync_tree_in_place(src, dest)
            st = os.stat(os.path.join(dest, "map"))
            self.assertEqual((st.st_atime_ns, st.st_mtime_ns), old_ns)          # unchanged: kept
            changed = os.path.join(src, "map")
            stamp = os.stat(os.path.join(dest, "map"))
            with open(changed, "wb") as f:
                f.write(b"x" * 131072 + b"y")
            os.utime(changed, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            install._sync_tree_in_place(src, dest)
            with open(os.path.join(dest, "map"), "rb") as f:
                self.assertEqual(f.read(), b"x" * 131072 + b"y")
            self.assertNotEqual(os.stat(os.path.join(dest, "map")).st_mtime_ns, stamp.st_mtime_ns)

    def test_sync_tree_in_place_direct_preserves_atime_and_mtime_ns(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dest = os.path.join(tmp, "src"), os.path.join(tmp, "dest")
            os.makedirs(src)
            os.makedirs(dest)
            with open(os.path.join(src, "keep.txt"), "wb") as f:
                f.write(b"identical")
            with open(os.path.join(dest, "keep.txt"), "wb") as f:
                f.write(b"identical")
            with open(os.path.join(dest, "stale.txt"), "wb") as f:
                f.write(b"remove me")
            old_ns = (1_600_000_000_123_456_000, 1_600_000_000_456_789_000)
            os.utime(os.path.join(dest, "keep.txt"), ns=old_ns)

            install._sync_tree_in_place(src, dest)
            st = os.stat(os.path.join(dest, "keep.txt"))
            self.assertEqual((st.st_atime_ns, st.st_mtime_ns), old_ns)
            self.assertFalse(os.path.exists(os.path.join(dest, "stale.txt")))


if __name__ == "__main__":
    unittest.main()
