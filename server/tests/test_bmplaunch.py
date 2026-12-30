"""bmplaunch.py: the official BeamMP launcher found or (Windows) downloaded with its published SHA-256, the game's user
folder for it, a launcher already running."""
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import bmplaunch  # noqa: E402

RELEASE = {"tag_name": "v2.8.1", "assets": [
    {"name": "BeamMP-Launcher.exe", "browser_download_url": "https://example.invalid/BeamMP-Launcher.exe"},
    {"name": "BeamMP-Launcher.exe.sha256", "browser_download_url": "https://example.invalid/BeamMP-Launcher.exe.sha256"},
]}


class Assets(unittest.TestCase):
    def test_pick_and_parse(self):
        self.assertEqual(bmplaunch.pick_assets(RELEASE)[2], "v2.8.1")
        self.assertIsNone(bmplaunch.pick_assets({"assets": [RELEASE["assets"][0]]}), "no checksum: no download")
        h = "ab" * 32
        self.assertEqual(bmplaunch.parse_sha256(h.upper() + "  BeamMP-Launcher.exe\n"), h)
        self.assertEqual(bmplaunch.parse_sha256(h), h)
        self.assertIsNone(bmplaunch.parse_sha256("not a hash"))

    def test_user_path(self):
        self.assertEqual(bmplaunch.game_user_path("/home/u/.local/share/BeamNG/BeamNG.drive/current"),
                         os.path.normpath("/home/u/.local/share/BeamNG/BeamNG.drive"))
        self.assertEqual(bmplaunch.game_user_path("/x/BeamNG.drive/0.40"), os.path.normpath("/x/BeamNG.drive"))
        self.assertEqual(bmplaunch.game_user_path("/x/BeamNG.drive"), os.path.normpath("/x/BeamNG.drive"))


class Download(unittest.TestCase):
    def fake_get(self, blob, published):
        def get(url, ua, timeout=60):
            self.assertNotIn("@", ua, "no e-mail in the User-Agent")
            if url == bmplaunch.RELEASES:
                return json.dumps(RELEASE).encode()
            if url.endswith(".sha256"):
                return (published + "  BeamMP-Launcher.exe").encode()
            return blob
        return get

    def test_checksum_matches(self):
        blob = b"MZ fake launcher"
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(bmplaunch, "_get", self.fake_get(blob, hashlib.sha256(blob).hexdigest())):
            p = bmplaunch.download(d, "BeamNG.Earth/test", say=lambda m: None)
            self.assertEqual(p, os.path.join(d, "beammp", bmplaunch.EXE))
            self.assertEqual(Path(p).read_bytes(), blob)
            bmplaunch.refuse_launcher(d, p)
            with mock.patch.object(bmplaunch, "candidates", return_value=[p]), \
                    mock.patch.object(bmplaunch, "IS_WIN", True):       # (its download is Windows' only)
                self.assertIsNone(bmplaunch.find(d, env={}))
                bmplaunch.download(d, "BeamNG.Earth/test", say=lambda m: None)
                self.assertEqual(bmplaunch.find(d, env={}), p, "a new one put there is used again")

    def test_checksum_mismatch_keeps_nothing(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(bmplaunch, "_get", self.fake_get(b"x", "0" * 64)):
            self.assertIsNone(bmplaunch.download(d, "BeamNG.Earth/test", say=lambda m: None))
            self.assertFalse(os.path.exists(os.path.join(d, "beammp", bmplaunch.EXE)))

    def test_no_network(self):
        def boom(*a, **k):
            raise OSError("offline")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(bmplaunch, "_get", boom):
            self.assertIsNone(bmplaunch.download(d, "BeamNG.Earth/test", say=lambda m: None))


class LinuxBuild(unittest.TestCase):
    """Linux: BeamMP's launcher built here from its source, at its newest passing master commit, in a container."""
    SHA = "8a7d63e175911ed00c7d46a6101c24f9b68f2b55"

    def tgz(self):
        import io
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            data = b"cmake_minimum_required(VERSION 3.10)"
            info = tarfile.TarInfo(f"BeamMP-Launcher-{self.SHA}/CMakeLists.txt")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def fake_get(self, urls):
        def get(url, ua, timeout=60):
            urls.append(url)
            self.assertNotIn("@", ua)
            if url == bmplaunch.PASSING_RUNS:
                return json.dumps({"workflow_runs": [{"head_sha": self.SHA}]}).encode()
            if url == bmplaunch.SOURCE_TGZ.format(sha=self.SHA):
                return self.tgz()
            raise AssertionError(url)
        return get

    def test_built_from_the_passing_commit(self):
        urls, cmds = [], []

        def run(cmd, **kw):
            cmds.append(cmd)
            # Strip the known mount suffix, preserving a Windows drive letter.
            out = [v.removesuffix(":/out:Z") for v in cmd if v.endswith(":/out:Z")][0]
            src = [v.removesuffix(":/src:ro,Z") for v in cmd if v.endswith(":/src:ro,Z")][0]
            self.assertTrue(os.path.isfile(os.path.join(src, "CMakeLists.txt")), "BeamMP's source in the container")
            Path(out, "BeamMP-Launcher").write_bytes(b"\x7fELF built")

            class R:
                returncode, stdout, stderr = 0, "", ""
            return R()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(bmplaunch, "_get", self.fake_get(urls)):
            p = bmplaunch.build_linux(d, "BeamNG.Earth/test", say=lambda m: None, run=run, tool="/usr/bin/podman")
            self.assertEqual(Path(p).read_bytes(), b"\x7fELF built")
            self.assertTrue(os.access(p, os.X_OK))
            self.assertEqual(cmds[0][:3], ["/usr/bin/podman", "run", "--rm"])
            self.assertIn(bmplaunch.BUILD_IMAGE, cmds[0])
            self.assertEqual(urls[0], bmplaunch.PASSING_RUNS, "the commit from BeamMP's passing master builds")
            self.assertEqual(bmplaunch._settings(d).get("builtFrom"), self.SHA)
            self.assertFalse(bmplaunch.rebuild_due(d))

    def test_failed_build_keeps_nothing_new(self):
        def run(cmd, **kw):
            class R:
                returncode, stdout, stderr = 2, "", "gmake: *** Error 1"
            return R()
        said = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(bmplaunch, "_get", self.fake_get([])):
            self.assertIsNone(bmplaunch.build_linux(d, "BeamNG.Earth/test", say=said.append, run=run, tool="podman"))
            self.assertFalse(os.path.exists(os.path.join(d, "beammp", bmplaunch.EXE)))
            self.assertIn("Error 1", said[-1])

    def test_no_container_tool(self):
        said = []
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(bmplaunch, "container_tool", lambda: None):
                self.assertIsNone(bmplaunch.build_linux(d, "BeamNG.Earth/test", say=said.append))
        self.assertIn("podman or docker", said[0])

    @unittest.skipIf(bmplaunch.IS_WIN, "Linux launcher discovery")
    def test_system_too_old(self):
        class R:
            stdout = ""
            stderr = "./BeamMP-Launcher: /lib/x86_64-linux-gnu/libc.so.6: version `GLIBC_2.38' not found"
        self.assertIn("GLIBC_2.38", bmplaunch.system_too_old("x", run=lambda *a, **k: R()))
        R.stderr = "Usage: BeamMP-Launcher [options]"
        self.assertIsNone(bmplaunch.system_too_old("x", run=lambda *a, **k: R()))


class RenamedAside(unittest.TestCase):
    @unittest.skipIf(bmplaunch.IS_WIN, "Linux launcher discovery")
    def test_backup_folders_ignored(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as data:
            for d in ("BeamMP-Launcher.bak-165632", "BeamMP-Launcher-2.8.1", "BeamMP-Launcher-old"):
                os.makedirs(os.path.join(home, d, "bin"))
            c = bmplaunch.candidates(data, env={}, home=home)
            self.assertIn(os.path.join(home, "BeamMP-Launcher-2.8.1", "bin", bmplaunch.EXE), c)
            self.assertFalse([p for p in c if ".bak" in p or "-old" in p], c)


class ElsewhereInHome(unittest.TestCase):
    """A player's own launcher in a folder of their own (Discord, 2026-10-24: the AppImage did not find it)."""
    def exe(self, *parts):
        p = os.path.join(*parts, bmplaunch.EXE)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        Path(p).write_bytes(b"x")
        os.chmod(p, 0o755)
        return p

    @unittest.skipIf(bmplaunch.IS_WIN, "Linux launcher discovery")
    def test_one_folder_down(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as data:
            games = self.exe(home, "Games", "BeamMP-Launcher")
            share = self.exe(home, ".local", "share", "beammp-launcher", "build")
            c = bmplaunch.candidates(data, env={}, home=home)
            self.assertIn(games, c)
            self.assertIn(share, c)
            self.assertEqual(len(c), len(set(c)), "each place once")

    def test_remembered_path_wins(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as data:
            mine = self.exe(home, "somewhere", "odd")
            newer = self.exe(data, "beammp")
            os.utime(mine, (1_000_000, 1_000_000))
            self.assertIsNone(bmplaunch.remember(data, os.path.join(home, "nothing-here")))
            self.assertEqual(bmplaunch.remember(data, ' "' + os.path.dirname(mine) + '" '), mine, "a folder: its launcher")
            with mock.patch.object(bmplaunch.shutil, "which", return_value=None):
                self.assertEqual(bmplaunch.find(data, env={}), mine, "the player's choice over a newer one")
            os.remove(mine)
            with mock.patch.object(bmplaunch.shutil, "which", return_value=None):
                self.assertEqual(bmplaunch.find(data, env={}), newer, "gone: the others again")


    def test_none_from_the_games_user_folder(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as data:
            user = os.path.join(home, "BeamNG.drive", "current")
            there = self.exe(home, "BeamNG.drive", "BeamMP-Launcher")
            ours = self.exe(data, "beammp")
            os.utime(ours, (1_000_000, 1_000_000))
            with mock.patch.object(bmplaunch, "candidates", return_value=[there, ours]):
                self.assertEqual(bmplaunch.find(data, env={}), there)
                self.assertEqual(bmplaunch.find(data, env={}, user_dir=user), ours)
                self.assertEqual(bmplaunch.find(data, env={"BEAMMP_LAUNCHER": there}, user_dir=user), ours)

    def test_a_refused_one_is_not_found_again(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as data:
            newer, older = self.exe(home, "a"), self.exe(home, "b")
            os.utime(older, (1_000_000, 1_000_000))
            bmplaunch.save_settings(data, launcher=newer)
            with mock.patch.object(bmplaunch, "candidates", return_value=[newer, older]):
                self.assertEqual(bmplaunch.find(data, env={}), newer)
                bmplaunch.refuse_launcher(data, newer)
                self.assertIsNone(bmplaunch.unconfirmed(data))
                self.assertEqual(bmplaunch.find(data, env={}), older)
                self.assertEqual(bmplaunch.find(data, env={"BEAMMP_LAUNCHER": newer}), newer)
                bmplaunch.refuse_launcher(data, older)
                self.assertIsNone(bmplaunch.find(data, env={}))
                self.assertEqual(bmplaunch.remember(data, newer), newer)
                self.assertEqual(bmplaunch.find(data, env={}), newer, "chosen by the player: used again")
                bmplaunch.forget_launcher(data)
                self.assertEqual(bmplaunch.find(data, env={}), newer)

    def test_unconfirmed_path_is_not_used(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as data:
            mine = self.exe(home, "somewhere", "odd")
            bmplaunch.save_settings(data, launcher=mine)            # (as an older version saved it)
            self.assertIsNone(bmplaunch.remembered(data))
            self.assertEqual(bmplaunch.unconfirmed(data), mine)
            self.assertNotIn(mine, bmplaunch.candidates(data, env={}, home=home))
            bmplaunch.save_settings(data, confirmed=mine + "x")
            self.assertIsNone(bmplaunch.remembered(data), "another path's confirmation")
            bmplaunch.keep_launcher(data, mine)
            self.assertEqual((bmplaunch.remembered(data), bmplaunch.unconfirmed(data)), (mine, None))
            bmplaunch.forget_launcher(data)
            self.assertEqual((bmplaunch.remembered(data), bmplaunch.unconfirmed(data)), (None, None))
            self.assertEqual(bmplaunch.launcher_at(os.path.dirname(mine)), mine)
            self.assertIsNone(bmplaunch.remembered(data), "launcher_at keeps nothing")

    def test_invalid_stored_filename_does_not_block_fallback(self):
        """A stored name no file can have (a lone surrogate) is passed over: the launcher in our folder is found."""
        invalid = "\ud800bad"
        with tempfile.TemporaryDirectory() as data, mock.patch("os.path.expanduser", return_value=data), \
                mock.patch.object(bmplaunch.shutil, "which", return_value=None):
            ours = self.exe(data, "beammp")
            bmplaunch.save_settings(data, launcher=invalid, confirmed=invalid)
            self.assertEqual(bmplaunch.remembered(data), invalid)
            self.assertEqual(bmplaunch.candidates(data, {}, data)[0], invalid)
            self.assertEqual(bmplaunch.find(data, {}), ours)
            bmplaunch.save_settings(data, launcher=None, confirmed=None, refused=[invalid])
            self.assertEqual(bmplaunch.find(data, {}), ours, "refused: no obstacle either")


class ChildEnv(unittest.TestCase):
    def test_app_library_path_left_out(self):
        env = {"LD_LIBRARY_PATH": "/tmp/_MEI123", "LD_LIBRARY_PATH_ORIG": "/opt/lib", "APPDIR": "/tmp/.mount", "HOME": "/h"}
        self.assertEqual(bmplaunch.child_env(env, frozen=True), {"LD_LIBRARY_PATH": "/opt/lib", "HOME": "/h"})
        env = {"LD_LIBRARY_PATH": "/tmp/_MEI123", "APPIMAGE": "/x.AppImage"}
        self.assertEqual(bmplaunch.child_env(env, frozen=True), {})
        self.assertEqual(bmplaunch.child_env({"LD_LIBRARY_PATH": "/mine"}, frozen=False), {"LD_LIBRARY_PATH": "/mine"},
                         "not packaged: the player's own path kept")


class OnLaunch(unittest.TestCase):
    """The mod's setting "Start BeamMP with BeamNG.Earth" (beammpOnLaunch in settings/beamngEarth.json)."""
    def test_setting(self):
        with tempfile.TemporaryDirectory() as user, tempfile.TemporaryDirectory() as data:
            self.assertTrue(bmplaunch.on_launch(user, data), "on by default")
            bmplaunch.save_settings(data, declined=True)
            self.assertFalse(bmplaunch.on_launch(user, data), "an older app's 'never ask' counts as off")
            bmplaunch.set_on_launch(user, True)
            self.assertTrue(bmplaunch.on_launch(user, data), "the setting decides once written")
            with open(os.path.join(user, "settings", "beamngEarth.json"), "w") as f:
                json.dump({"clouds": False, "beammpOnLaunch": True}, f)
            bmplaunch.set_on_launch(user, False)
            with open(os.path.join(user, "settings", "beamngEarth.json")) as f:
                d = json.load(f)
            self.assertEqual(d, {"clouds": False, "beammpOnLaunch": False}, "the mod's other settings kept")
            self.assertFalse(bmplaunch.on_launch(user, data))

    def test_lower_case_file(self):
        """Linux: the game writes settings/beamngearth.json in lower case."""
        with tempfile.TemporaryDirectory() as user:
            os.makedirs(os.path.join(user, "settings"))
            with open(os.path.join(user, "settings", "beamngearth.json"), "w") as f:
                json.dump({"beammpOnLaunch": False, "skyMode": "real"}, f)
            self.assertFalse(bmplaunch.on_launch(user))
            bmplaunch.set_on_launch(user, True)
            self.assertEqual(os.listdir(os.path.join(user, "settings")), ["beamngearth.json"], "the same file written")
            self.assertTrue(bmplaunch.on_launch(user))

    def test_explicit_boolean_only_and_legacy_recovery(self):
        """Only true or false decides (1 leaves the app's older "never ask"); a settings file of the app that cannot be
        read counts as empty; keys this version does not know stay in it."""
        with tempfile.TemporaryDirectory() as root:
            data, user = Path(root, "app"), Path(root, "user")
            bmplaunch.save_settings(data, declined=True, other={"unknown": 42})
            path = user / "settings" / "BeamNgEarth.json"
            path.parent.mkdir(parents=True)
            path.write_text('{"beammpOnLaunch": 1, "clouds": false}', encoding="utf-8")
            self.assertFalse(bmplaunch.on_launch(user, data))
            bmplaunch.set_on_launch(user, True)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"beammpOnLaunch": True, "clouds": False})
            self.assertTrue(bmplaunch.on_launch(user, data))
            bmplaunch.save_settings(data, rebuild=True)
            self.assertEqual(bmplaunch._settings(data)["other"], {"unknown": 42})
            self.assertTrue(bmplaunch.rebuild_due(data))
            self.assertTrue(bmplaunch.declined(data))
            (data / bmplaunch.SETTINGS).write_bytes(b"\xff")
            self.assertFalse(bmplaunch.declined(data))
            self.assertFalse(bmplaunch.rebuild_due(data))


class Finding(unittest.TestCase):
    def test_env_first_and_declined(self):
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "mine", bmplaunch.EXE)
            os.makedirs(os.path.dirname(exe))
            Path(exe).write_bytes(b"x")
            os.chmod(exe, 0o755)
            self.assertEqual(bmplaunch.candidates(d, env={"BEAMMP_LAUNCHER": exe}, home=d)[0], exe)
            self.assertFalse(bmplaunch.declined(d))
            bmplaunch.save_settings(d, declined=True)
            self.assertTrue(bmplaunch.declined(d))

    def test_newest_found_unless_named(self):
        with tempfile.TemporaryDirectory() as d:
            old_ = os.path.join(d, "BeamMP-Launcher", "bin", bmplaunch.EXE)
            new_ = os.path.join(d, "BeamMP-Launcher-2.8.1", "bin", bmplaunch.EXE)
            for p, t in ((old_, 1_000_000), (new_, 2_000_000)):
                os.makedirs(os.path.dirname(p))
                Path(p).write_bytes(b"x")
                os.chmod(p, 0o755)
                os.utime(p, (t, t))
            with mock.patch("os.path.expanduser", return_value=d), mock.patch.object(bmplaunch.shutil, "which",
                                                                                     return_value=None):
                if os.name != "nt":
                    self.assertEqual(bmplaunch.find(os.path.join(d, "data"), env={}), new_, "the newest build")
                    self.assertEqual(bmplaunch.find(os.path.join(d, "data"), env={"BEAMMP_LAUNCHER": old_}), old_,
                                     "the one named in BEAMMP_LAUNCHER")

    def test_log_reading(self):
        log = "[INFO] BeamMP Launcher v2.7.0\n" + "[ERROR] (Core) Invalid lua communication\n" * 3
        self.assertEqual(bmplaunch.log_version(log), "2.7.0")
        self.assertTrue(bmplaunch.log_too_old(log))
        self.assertFalse(bmplaunch.log_too_old("[INFO] Game Connected!"))

    def test_first_log_version_and_utf8_tail_boundary(self):
        """The first line that names a version, past odd white space; a log's last 64 KiB may start inside a letter."""
        text = "Launcher Version:wrong\nLauncher Version\x1c:\u20072.8.1\nBeamMP Launcher v3"
        self.assertEqual(bmplaunch.log_version(text), "2.8.1")
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "out.log")
            path.write_bytes(b"old" + "\u00a3".encode() + b"x" * 65535)
            self.assertEqual(bmplaunch.read_log(path), "\ufffd" + "x" * 65535)

    def test_native_windows_log_is_current_and_bounded(self):
        with tempfile.TemporaryDirectory() as d:
            redirected = Path(d, "stdout.log")
            native = Path(d, "Launcher.log")
            exe = Path(d, "BeamMP-Launcher.exe")
            redirected.write_text("")
            native.write_text("old failure")
            os.utime(native, (100, 100))
            os.utime(redirected, (200, 200))
            self.assertNotIn("old failure", bmplaunch.read_log(redirected, exe))
            native.write_text("x" * 100000 + "\n[DEBUG] Launcher Version : 2.8.1\n")
            os.utime(native, (201, 201))
            text = bmplaunch.read_log(redirected, exe)
            self.assertLessEqual(len(text), 65537)
            self.assertEqual(bmplaunch.log_version(text), "2.8.1")

    def test_running(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        try:
            self.assertTrue(bmplaunch.running(s.getsockname()[1]))
        finally:
            s.close()


class ProcessCleanup(unittest.TestCase):
    def test_spawn_closes_parent_log_even_on_failure(self):
        for failed in (False, True):
            with self.subTest(failed=failed), tempfile.TemporaryDirectory() as d:
                handles = []

                def spawn(*args, **kw):
                    handles.append(kw["stdout"])
                    self.assertFalse(handles[-1].closed)
                    if failed:
                        raise OSError("could not spawn")
                    return mock.sentinel.child

                with mock.patch.object(bmplaunch.subprocess, "Popen", side_effect=spawn):
                    if failed:
                        with self.assertRaises(OSError):
                            bmplaunch.start(os.path.join(d, bmplaunch.EXE), d, os.path.join(d, "output.log"))
                    else:
                        self.assertIs(bmplaunch.start(os.path.join(d, bmplaunch.EXE), d,
                                                     os.path.join(d, "output.log")), mock.sentinel.child)
                self.assertTrue(handles[0].closed)

    def test_read_only_launcher_folder_runs_in_the_log_folder(self):
        # (tie_to_app too: on Windows it hands the mocked process's handle to the job object API, and the test run
        # stopped there on the CI's Windows runner, 2026-11-05)
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(bmplaunch.os, "access", return_value=False), \
                mock.patch.object(bmplaunch, "tie_to_app"), \
                mock.patch.object(bmplaunch.subprocess, "Popen") as popen:
            log = os.path.join(d, "logs", "output.log")
            bmplaunch.start(os.path.join("/usr/bin", bmplaunch.EXE), d, log)
        self.assertEqual(popen.call_args.kwargs["cwd"], os.path.dirname(log))

    def test_forced_stop_reaps_owned_child(self):
        child = mock.Mock()
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired("fixture", 10), 0]
        with mock.patch.object(bmplaunch, "IS_WIN", False):     # (Windows ends the tree: StopTiedTest)
            bmplaunch.stop(child)
        child.terminate.assert_called_once_with()
        child.kill.assert_called_once_with()
        self.assertEqual(child.wait.call_args_list, [mock.call(timeout=10), mock.call(timeout=5)])

    def test_completed_process_is_not_signaled(self):
        child = mock.Mock()
        child.poll.return_value = 0
        bmplaunch.stop(child)
        child.terminate.assert_not_called()
        child.kill.assert_not_called()

    def test_readiness_deadline_uses_monotonic_clock(self):
        child = mock.Mock()
        child.poll.return_value = None
        with mock.patch.object(bmplaunch.time, "monotonic", side_effect=[1, 1.1, 2.1]), \
                mock.patch.object(bmplaunch.time, "time", side_effect=AssertionError("wall clock")), \
                mock.patch.object(bmplaunch.time, "sleep"), \
                mock.patch.object(bmplaunch, "running", return_value=False):
            self.assertFalse(bmplaunch.wait_ready(child, timeout=1))



class StopTiedTest(unittest.TestCase):
    """GitHub #727: BeamMP's launcher kept running after BeamNG.Earth closed. Windows: stopped with its process tree
    (taskkill /T), and tied to the app by a job object; a job that can't be made never stops the start."""

    def test_windows_stop_kills_the_tree(self):
        proc = mock.Mock(pid=4242)
        proc.poll.return_value = None
        with mock.patch.object(bmplaunch, "IS_WIN", True), mock.patch.object(bmplaunch.subprocess, "Popen") as popen:
            popen.return_value.wait.return_value = 0
            bmplaunch.stop(proc)
        self.assertEqual(popen.call_args[0][0], ["taskkill", "/T", "/F", "/PID", "4242"])
        self.assertEqual({k: popen.call_args[1][k] for k in ("stdin", "stdout", "stderr")},
                         dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.DEVNULL))   # (round 16: no PIPE)
        popen.return_value.wait.assert_called_once_with(timeout=10)
        proc.terminate.assert_not_called()
        proc.wait.assert_called()

    def test_other_systems_terminate(self):
        proc = mock.Mock(pid=4242)
        proc.poll.return_value = None
        with mock.patch.object(bmplaunch, "IS_WIN", False), mock.patch.object(bmplaunch.subprocess, "Popen") as run:
            bmplaunch.stop(proc)
        run.assert_not_called()
        proc.terminate.assert_called_once()

    def test_tie_without_windows_is_false(self):
        if os.name == "nt":
            self.skipTest("Windows: the real job object")
        self.assertFalse(bmplaunch.tie_to_app(mock.Mock(pid=1)))      # (no kernel32: never raises)

    def test_start_ties_on_windows(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(bmplaunch, "IS_WIN", True), \
                mock.patch.object(bmplaunch.subprocess, "Popen") as popen, \
                mock.patch.object(bmplaunch, "tie_to_app") as tie, \
                mock.patch.object(bmplaunch.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
            p = bmplaunch.start(os.path.join(d, "BeamMP-Launcher.exe"), d, os.path.join(d, "logs", "l.log"))
        tie.assert_called_once_with(popen.return_value)
        self.assertIs(p, popen.return_value)

if __name__ == "__main__":
    unittest.main()
