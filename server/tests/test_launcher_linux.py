"""launcher.py on Linux: the user folder and start path with a Flatpak Steam, the game-closed grace period."""
import ctypes
import functools
import io
import operator
import os
import shutil
import signal
import sys
import tempfile
import time
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import install  # noqa: E402
import launcher  # noqa: E402
import skypatch  # noqa: E402

FP = (".var", "app", "com.valvesoftware.Steam")


def touch(path, mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").close()
    if mtime is not None:
        os.utime(path, (mtime, mtime))


@unittest.skipIf(os.name == "nt", "Linux: the launcher's Windows paths (LOCALAPPDATA, USERPROFILE) ignore HOME")
class ContainerHome(unittest.TestCase):
    """GitHub #709 (Bazzite, distrobox --home): the app ran with ~ = <real home>/distrobox/ubuntu and put the mod in a
    user folder there, while Steam and the game, on the host, use the real home's: the game never had the mod."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.real = self.tmp.name
        self.home = os.path.join(self.real, "distrobox", "ubuntu")
        self.env = mock.patch.dict(os.environ, {"HOME": self.home})
        self.env.start()
        self.mine = os.path.join(self.home, ".local", "share", "BeamNG", "BeamNG.drive", "current")
        os.makedirs(os.path.join(self.mine, "mods"))            # (made by the app's first run, no game in it)
        self.game = os.path.join(self.real, ".local", "share", "BeamNG", "BeamNG.drive", "current")
        touch(os.path.join(self.game, "beamng.log"))
        touch(os.path.join(self.real, ".local", "share", "Steam", "steamapps", "common", "BeamNG.drive", "BinLinux",
                           "BeamNG.drive.x64"))

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_the_real_homes_folder_the_game_ran_from(self):
        self.assertEqual(install.homes(), [self.home, self.real])
        self.assertEqual(install.candidate_user_dirs()[0], self.game)
        with mock.patch.object(launcher, "steam_compat_tool", return_value=""):
            self.assertEqual(launcher.linux_build(), ("native", self.game))

    def test_a_plain_home_is_alone(self):
        os.environ["HOME"] = self.real
        self.assertEqual(install.homes(), [self.real])


@unittest.skipIf(os.name == "nt", "Linux: the launcher's Windows paths (LOCALAPPDATA, USERPROFILE) ignore HOME")
class FlatpakSteam(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.env = mock.patch.dict(os.environ, {"HOME": self.home})
        self.env.start()
        # the player's report (2026-10-17): Debian, Steam as a Flatpak; an earlier launcher made ~/.local/share's
        # folder (the mod in it), the game itself writes inside the Flatpak's home
        self.host = os.path.join(self.home, ".local", "share", "BeamNG", "BeamNG.drive", "current")
        os.makedirs(os.path.join(self.host, "mods"))
        self.flat = os.path.join(self.home, *FP, ".local", "share", "BeamNG", "BeamNG.drive", "current")
        self.exe = os.path.join(self.home, *FP, ".local", "share", "Steam", "steamapps", "common", "BeamNG.drive",
                                "BinLinux", "BeamNG.drive.x64")
        touch(self.exe)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_folder_the_game_wrote_in(self):
        touch(os.path.join(self.flat, "beamng.log"))
        with mock.patch.object(launcher, "steam_compat_tool", return_value=""):
            self.assertEqual(launcher.linux_build(), ("native", self.flat))

    def test_steam_linux_runtime_is_the_native_build(self):
        # GitHub #56: Steam set to steamlinuxruntime_4 (a container for the native build), a stale Proton prefix
        # from 2024 with a log in it: the native folder, not the prefix
        pfx = os.path.join(self.home, *FP, ".local", "share", "Steam", "steamapps", "compatdata", str(launcher.APP_ID),
                           "pfx", "drive_c", "users", "steamuser", "AppData", "Local", "BeamNG.drive", "0.32")
        touch(os.path.join(pfx, "beamng.log"), time.time() - 3e7)
        touch(os.path.join(self.flat, "beamng.log"))
        for tool in ("steamlinuxruntime_4", "steamlinuxruntime_sniper"):
            with mock.patch.object(launcher, "steam_compat_tool", return_value=tool):
                self.assertEqual(launcher.linux_build(), ("native", self.flat), tool)
        self.assertTrue(launcher.is_proton("proton_9") and launcher.is_proton("GE-Proton9-20")
                        and launcher.is_proton("proton_experimental"))
        self.assertFalse(launcher.is_proton("steamlinuxruntime_4") or launcher.is_proton("") or launcher.is_proton(None))

    def test_game_mode_overlay(self):
        # a Steam Deck's Game Mode shows only windows Steam's overlay tags as the game: found in the Steam root
        lib = os.path.join(self.home, *FP, ".local", "share", "Steam", "ubuntu12_64", "gameoverlayrenderer.so")
        touch(lib)
        self.assertEqual(launcher.steam_overlay_lib(), lib)
        with mock.patch.dict(os.environ, {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}):
            self.assertTrue(launcher.under_gamescope())
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}):
            os.environ.pop("GAMESCOPE_WAYLAND_DISPLAY", None)
            self.assertFalse(launcher.under_gamescope())

    def test_flatpak_folder_before_the_first_start(self):
        import shutil
        shutil.rmtree(os.path.join(self.home, ".local"))
        self.assertEqual(launcher.native_folder(), self.flat)

    def test_host_steam_keeps_local_share(self):
        os.makedirs(os.path.join(self.home, ".local", "share", "Steam"))
        self.assertEqual(launcher.native_folder(), self.host)

    def test_newest_log_wins(self):
        touch(os.path.join(self.flat, "beamng.log"), time.time() - 1000)
        touch(os.path.join(self.host, "beamng.log"))
        self.assertEqual(launcher.native_folder(), self.host)

    def test_flatpak_game_through_steam(self):
        self.assertEqual(install._steam_roots()[0], os.path.join(self.home, *FP, ".local", "share", "Steam"))
        self.assertEqual(launcher.linux_game_exe(), self.exe)
        self.assertTrue(launcher.sandboxed_game(self.exe))
        self.assertFalse(launcher.sandboxed_game("/usr/games/steam/BeamNG.drive.x64"))

    def test_flatpak_steam_pid(self):
        touch(os.path.join(self.home, *FP, ".steam", "steam.pid"))
        with open(os.path.join(self.home, *FP, ".steam", "steam.pid"), "w") as f:
            f.write("4242")
        real_open, real_listdir = open, os.listdir
        comm = ["steam\n"]
        def fake_open(path, *args, **kwargs):
            if str(path) == "/proc/4242/comm":
                return io.StringIO(comm[0])
            return real_open(path, *args, **kwargs)
        def fake_listdir(path):
            return ["4242"] if str(path) == "/proc" else real_listdir(path)
        with mock.patch("builtins.open", side_effect=fake_open), \
                mock.patch.object(launcher.os, "listdir", side_effect=fake_listdir):
            self.assertTrue(launcher.steam_running())
            comm[0] = "python\n"
            self.assertFalse(launcher.steam_running(), "a reused PID belonging to another program is not Steam")


class GameClosed(unittest.TestCase):
    def test_a_restart_during_the_start_is_not_a_close(self):
        seen = iter([[1], [], [], [2], [2], []] + [[]] * 100)
        clock = [0.0]

        def sleep(s):
            clock[0] += s
        with mock.patch.object(launcher, "game_pids", lambda: next(seen)), \
                mock.patch.object(launcher, "IS_WIN", False), \
                mock.patch.object(launcher, "game_connected", lambda: False), \
                mock.patch.object(launcher.time, "sleep", sleep), \
                mock.patch.object(launcher.time, "monotonic", lambda: clock[0]):
            launcher.wait_for_game(None)
        # [1] found; gone twice (6 s), back ([2] x2, 6 s), then gone for good: closed after GAME_GONE_S of absence
        self.assertGreaterEqual(clock[0], 12 + launcher.GAME_GONE_S)


@unittest.skipIf(os.name == "nt", "Linux: ensure_ca_certs leaves Windows alone")
class CaCerts(unittest.TestCase):
    """The packaged app's OpenSSL looks in /usr/lib/ssl (Ubuntu's): elsewhere SSL_CERT_FILE points at a bundle."""
    # OpenSSL's defaults that find nothing: not /usr/lib/ssl/cert.pem, which exists on Ubuntu (the mini PC test lane
    # and GitHub's runner) and so made ensure_ca_certs keep the defaults there
    NONE = mock.Mock(cafile="/nonexistent/ssl/cert.pem", capath="/nonexistent/certs")

    def run_it(self, bundles, env=None):
        with mock.patch.dict(os.environ, env or {}, clear=False), \
                mock.patch("ssl.get_default_verify_paths", return_value=self.NONE), \
                mock.patch.object(launcher, "CA_BUNDLES", bundles):
            if not env:
                os.environ.pop("SSL_CERT_FILE", None)
            launcher.ensure_ca_certs()
            return os.environ.get("SSL_CERT_FILE")

    def test_system_bundle(self):
        with tempfile.NamedTemporaryFile() as f:
            self.assertEqual(self.run_it(("/nonexistent/a.crt", f.name)), f.name)

    def test_certifi_fallback(self):
        import certifi
        self.assertEqual(self.run_it(("/nonexistent/a.crt",)), certifi.where())

    def test_kept_when_set(self):
        self.assertEqual(self.run_it((), {"SSL_CERT_FILE": "/mine.pem"}), "/mine.pem")



class CacheDirTest(unittest.TestCase):
    """--cache-dir: the download cache on another drive, remembered (GitHub #254)."""
    def test_remembered_and_forgotten(self):
        with tempfile.TemporaryDirectory() as dd:
            self.assertIsNone(launcher.cache_dir_arg(None, dd), "the server's default")
            where = os.path.join(dd, "other drive", "cache")
            self.assertEqual(launcher.cache_dir_arg(f' "{where}" ', dd), where)
            self.assertTrue(os.path.isdir(where), "made")
            self.assertEqual(launcher.cache_dir_arg(None, dd), where, "kept for the next start")
            self.assertIsNone(launcher.cache_dir_arg("default", dd))
            self.assertIsNone(launcher.cache_dir_arg(None, dd), "forgotten")


class GpuPlan(unittest.TestCase):
    """gpu_plan: the hybrid-graphics steering (the user's report, 2026-10-26: the game started directly rendered on
    the integrated GPU where Steam's start used the dedicated one)."""

    def test_nvidia_offload(self):
        env, note = launcher.gpu_plan("auto", scan=[("intel", True, 0), ("nvidia", False, 0, "nvidia")])
        self.assertEqual(env, {"__NV_PRIME_RENDER_OFFLOAD": "1", "__GLX_VENDOR_LIBRARY_NAME": "nvidia"})
        self.assertIn("NVIDIA", note)

    def test_nvidia_is_the_default_already(self):
        env, note = launcher.gpu_plan("auto", scan=[("nvidia", True, 0, "nvidia"), ("intel", False, 0, "")])
        self.assertIsNone(env)
        self.assertIn("already", note)

    def test_driverless_nvidia_goes_by_vram(self):
        # a nouveau-bound NVIDIA card: Mesa's offload only, and only while it reports the more VRAM
        env, note = launcher.gpu_plan("auto", scan=[("intel", True, 0), ("nvidia", False, 8 << 30, "nouveau")])
        self.assertEqual(env, {"DRI_PRIME": "1"})
        self.assertIn("nvidia", note)

    def test_mesa_pair(self):
        env, note = launcher.gpu_plan("auto", scan=[("amd", True, 512 << 20), ("amd", False, 8 << 30, "amdgpu")])
        self.assertEqual(env, {"DRI_PRIME": "1"})
        self.assertIn("DRI_PRIME=1", note)

    def test_mesa_pair_default_is_the_bigger_one(self):
        env, note = launcher.gpu_plan("auto", scan=[("amd", True, 12 << 30, "amdgpu"), ("amd", False, 512 << 20, "amdgpu")])
        self.assertIsNone(env)
        self.assertIn("most VRAM", note)

    def test_vram_unknown_gives_up(self):
        env, note = launcher.gpu_plan("auto", scan=[("intel", True, 0, "i915"), ("amd", False, 0, "amdgpu")])
        self.assertIsNone(env)
        self.assertIn("cannot tell", note)

    def test_discrete_guesses_when_unknown(self):
        env, note = launcher.gpu_plan("discrete", scan=[("intel", True, 0, "i915"), ("amd", False, 0, "amdgpu")])
        self.assertEqual(env, {"DRI_PRIME": "1"})

    def test_one_gpu_off_and_no_gpu(self):
        self.assertIsNone(launcher.gpu_plan("auto", scan=[("amd", True, 4 << 30, "amdgpu")])[0])
        self.assertIsNone(launcher.gpu_plan("off", scan=[("intel", True, 0, ""), ("nvidia", False, 0, "nvidia")])[0])
        self.assertIsNone(launcher.gpu_plan("off", scan=[])[0])
        self.assertIsNone(launcher.gpu_plan("auto", scan=[])[0])

    def test_no_boot_flag_takes_the_first_card(self):
        env, note = launcher.gpu_plan("auto", scan=[("other", False, 0, ""), ("other", False, 0, "")])
        self.assertIsNone(env)

    def test_player_vars_win(self):
        scan = [("intel", True, 0, "i915"), ("nvidia", False, 0, "nvidia")]
        for var, value in (("DRI_PRIME", "1"), ("__NV_PRIME_RENDER_OFFLOAD", "0"),
                           ("MESA_VK_DEVICE_SELECT", "1002:744c"), ("VK_DRIVER_FILES", "/mine.json")):
            env, note = launcher.gpu_plan("auto", environ={var: value}, scan=scan)
            self.assertIsNone(env)
            self.assertIn(var, note)


class VdfTest(unittest.TestCase):
    def test_tree(self):
        self.assertEqual(launcher._vdf('"a" "1" "b" { "c" { "d" "2" } "e" "3" } // a comment'),
                         {"a": "1", "b": {"c": {"d": "2"}, "e": "3"}})

    def test_escapes(self):
        self.assertEqual(launcher._vdf('"a" "x\\"y\\\\z"'), {"a": 'x"y\\z'})


class SteamLaunchOptionsTest(unittest.TestCase):
    """steam_launch_options: the game's line in Steam's config.vdf (this client's per-game settings) and
    registry.vdf (an older one's)."""
    APPS = ('"SteamPath" "/home/u/.local/share/Steam"\n'
            f'\t"apps"\n\t{{\n\t\t"{launcher.APP_ID}"\n\t\t{{\n'
            '\t\t\t"LaunchOptions" "DRI_PRIME=1 gamemoderun %command% -gfx dx11"\n'
            '\t\t}\n\t}\n')
    CONFIG = ('"InstallConfigStore"\n{\n\t"Software"\n\t{\n\t\t"Valve"\n\t\t{\n\t\t\t"Steam"\n\t\t\t{\n\t\t\t\t'
              + APPS + '\t\t\t}\n\t\t}\n\t}\n}\n')
    REGISTRY = ('"registry.vdf"\n{\n\t"HKCU"\n\t{\n\t\t"Software"\n\t\t{\n\t\t\t"Valve"\n\t\t\t{\n'
                '\t\t\t\t"Steam"\n\t\t\t\t{\n\t\t\t\t\t' + APPS + '\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n')

    def test_found(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(launcher.steam_launch_options([d]), "no Steam config here")
            with open(os.path.join(d, "registry.vdf"), "w") as f:
                f.write(self.REGISTRY)
            self.assertEqual(launcher.steam_launch_options([d]), "DRI_PRIME=1 gamemoderun %command% -gfx dx11")

    def test_config_vdf_first(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "config"))
            with open(os.path.join(d, "config", "config.vdf"), "w") as f:
                f.write(self.CONFIG)
            self.assertEqual(launcher.steam_launch_options([d]), "DRI_PRIME=1 gamemoderun %command% -gfx dx11")

    def test_this_machines_partial_registry(self):
        # a registry.vdf without the game's apps at all (a ~/.steam one): config read, no options
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "registry.vdf"), "w") as f:
                f.write('"Registry"\n{\n\t"HKCU"\n\t{\n\t\t"Software"\n\t\t{\n\t\t\t"Valve"\n\t\t\t{\n'
                        '\t\t\t\t"Steam"\n\t\t\t\t{\n\t\t\t\t\t"SteamPID" "0"\n\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n')
            self.assertEqual(launcher.steam_launch_options([d]), "")
            self.assertIsNone(launcher.steam_launch_options([os.path.join(d, "config")]))


class SplitLaunchOptionsTest(unittest.TestCase):
    def test_env_wrapper_options(self):
        self.assertEqual(launcher.split_launch_options("DRI_PRIME=1 gamemoderun %command% -gfx dx11"),
                         ({"DRI_PRIME": "1"}, ["gamemoderun"], ["-gfx", "dx11"]))

    def test_env_only(self):
        self.assertEqual(
            launcher.split_launch_options("__NV_PRIME_RENDER_OFFLOAD=1 __GLX_VENDOR_LIBRARY_NAME=nvidia %command%"),
            ({"__NV_PRIME_RENDER_OFFLOAD": "1", "__GLX_VENDOR_LIBRARY_NAME": "nvidia"}, [], []))

    def test_wrappers_only(self):
        self.assertEqual(launcher.split_launch_options("gamemoderun mangohud %command%"),
                         ({}, ["gamemoderun", "mangohud"], []))

    def test_no_command_means_game_options(self):
        self.assertEqual(launcher.split_launch_options("-gfx dx11"), ({}, [], ["-gfx", "dx11"]))

    def test_empty(self):
        self.assertEqual(launcher.split_launch_options(""), ({}, [], []))

    def test_quoted_values_as_the_shell_gives_them(self):
        # (r290) Steam runs the line in a shell: the README's quoted LD_PRELOAD is one variable without its quotes
        line = 'LD_PRELOAD="/p/tools/gcpatch/build/libbngearth_gcpatch.so:$LD_PRELOAD" MANGOHUD_CONFIG="a b" %command% -x'
        self.assertEqual(launcher.split_launch_options(line),
                         ({"LD_PRELOAD": "/p/tools/gcpatch/build/libbngearth_gcpatch.so:$LD_PRELOAD",
                           "MANGOHUD_CONFIG": "a b"}, [], ["-x"]))
        self.assertEqual(launcher.launch_env({"LD_PRELOAD": "/a.so"}, {"P": "$LD_PRELOAD:${HOME}x", "Q": "$UNSET"}),
                         {"P": "/a.so:x", "Q": ""})

    def test_unbalanced_quote_as_before(self):
        self.assertEqual(launcher.split_launch_options('A="b %command%'), ({"A": '"b'}, [], []))

    def test_options_after_the_command_split_at_spaces(self):
        # (the Windows start reads them too: a shell's backslash rules would eat C:\ paths)
        self.assertEqual(launcher.split_launch_options('X=1 %command% -userpath C:\\u')[2], ["-userpath", "C:\\u"])


class SteamRunningTest(unittest.TestCase):
    """steam_running sees a Flatpak Steam although its steam.pid names a pid inside its own PID namespace (the
    user's report, 2026-10-26: the app then started the game through Steam, where the GPU choice is lost)."""

    def fake_proc(self, comms):
        """comms: {pid: comm text}"""
        real_open, real_listdir = open, os.listdir

        def listdir(p):
            return [str(k) for k in comms] if p == "/proc" else real_listdir(p)

        def fopen(p, *a, **k):
            parts = str(p).split("/")
            if len(parts) == 4 and parts[1] == "proc" and parts[3] == "comm" and int(parts[2]) in comms:
                import io
                return io.StringIO(comms[int(parts[2])])
            return real_open(p, *a, **k)

        return mock.patch.multiple(launcher.os, listdir=listdir), mock.patch("builtins.open", fopen)

    def run_it(self, home_files, comms):
        with tempfile.TemporaryDirectory() as d:
            for name, text in home_files.items():
                p = os.path.join(d, name)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w") as f:
                    f.write(text)
            p1, p2 = self.fake_proc(comms)
            with mock.patch.dict(os.environ, {"HOME": d}), p1, p2:
                return launcher.steam_running()

    def test_flatpak_pid_namespace(self):
        self.assertTrue(self.run_it({".var/app/com.valvesoftware.Steam/.steam/steam.pid": "1252\n"}, {500: "steam"}))

    def test_pidfile_pid_alive(self):
        self.assertTrue(self.run_it({".steam/steam.pid": "500\n"}, {500: "steam"}))

    def test_pidfile_pid_is_not_steam(self):
        self.assertFalse(self.run_it({".steam/steam.pid": "500\n"}, {500: "bash"}))

    def test_nothing_running(self):
        self.assertFalse(self.run_it({}, {500: "steamwebhelper", 501: "kwin"}))


class DirectStartAdoptsOptionsTest(unittest.TestCase):
    """The direct start applies the launch options' variables to the game's environment and appends their options
    (through Steam, Steam applies them itself: nothing passed on)."""

    def run_start(self, steam_args, user_dir=None):
        calls = []

        def popen(argv, **kw):
            if not calls:
                calls.append((argv, kw["env"]))   # the game's spawn; a later one is the through-Steam fallback
            return mock.Mock(poll=lambda: 0)      # "ended at once": the launcher then goes through Steam instead

        with mock.patch.object(launcher, "IS_WIN", False), \
                mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=None), \
                mock.patch.object(launcher, "steam_launch"), \
                mock.patch.object(launcher, "linux_game_exe", return_value="/g/BeamNG/BinLinux/BeamNG.drive.x64"), \
                mock.patch.object(launcher, "sandboxed_game", return_value=False), \
                mock.patch.object(launcher, "steam_running", return_value=True), \
                mock.patch.object(launcher, "gcpatch_lib", return_value=None), \
                mock.patch.object(launcher, "steam_runtime", return_value=None), \
                mock.patch.object(launcher.subprocess, "Popen", popen), \
                mock.patch.dict(os.environ, {"BNGE_GAME_ARGS": ""}):
            launcher.start_game(False, user_dir=user_dir, steam_args=steam_args)
        argv, env = calls[0]
        return argv, env

    def test_env_and_options_reach_the_game(self):
        argv, env = self.run_start(({"DRI_PRIME": "1"}, [], ["-forcecloud"]))
        self.assertEqual(argv, ["/g/BeamNG/BinLinux/BeamNG.drive.x64", "-noLoadShaderCache", "-forcecloud"])
        self.assertEqual(env["DRI_PRIME"], "1")
        self.assertEqual(env["SteamAppId"], launcher.APP_ID)

    def test_wrapper_wraps_the_game(self):
        argv, env = self.run_start(({}, ["gamemoderun"], []))
        self.assertEqual(argv, ["gamemoderun", "/g/BeamNG/BinLinux/BeamNG.drive.x64", "-noLoadShaderCache"])

    @unittest.skipIf(os.name == "nt", "the Linux start: POSIX paths (Windows CI turns /u into \\u)")
    def test_userpath_reaches_the_game(self):
        # the mod and the settings live in the user folder the launcher chose: the game is told the folder its
        # version folder sits in (a Flatpak Steam's folder, the user's report 2026-10-26)
        argv, env = self.run_start(({}, [], []), user_dir="/u/flatpak/BeamNG.drive/current")
        self.assertEqual(argv[:4], ["/g/BeamNG/BinLinux/BeamNG.drive.x64", "-noLoadShaderCache", "-userpath",
                                    "/u/flatpak/BeamNG.drive"])
        argv, env = self.run_start(({}, [], []), user_dir="/u/own/folder")
        self.assertEqual(argv[2:4], ["-userpath", "/u/own/folder"])


if __name__ == "__main__":
    unittest.main()


class WindowsTasklist(unittest.TestCase):
    """game_pids on Windows: tasklist's output in the console's code page (a German Windows, 2026-10-17: byte 0x81
    stopped the launcher with UnicodeDecodeError)."""

    def run_with(self, stdout):
        res = mock.Mock(stdout=stdout, returncode=0)
        with mock.patch.object(launcher, "IS_WIN", True), mock.patch.object(launcher.subprocess, "run", return_value=res):
            return launcher.game_pids()

    def test_localised_no_tasks_message(self):
        msg = "INFORMATION: Es werden keine Aufgaben mit den angegebenen Kriterien ausgeführt.\r\n".encode("cp850")
        self.assertIn(b"\x81", msg)
        self.assertEqual(self.run_with(msg), [])

    def test_game_found(self):
        exe = launcher.GAME_EXE_WIN
        out = f'"{exe}","4242","Console","1","1.234.567 K"\r\n'.encode("cp850")
        self.assertEqual(self.run_with(out), [4242])

    def test_no_output(self):
        self.assertEqual(self.run_with(None), [])


class FlatpakGameProcess(unittest.TestCase):
    """game_pids / game_alive on Linux when argv[0] does not name the game (a Flatpak Steam's container, a player's
    video 2026-10-17: the server stopped ~30 s after the game started)."""

    def fake_proc(self, procs):
        """procs: {pid: (argv list of bytes, exe path or None)}"""
        real_open, real_listdir, real_readlink = open, os.listdir, os.readlink

        def listdir(p):
            return [str(k) for k in procs] + ["self"] if p == "/proc" else real_listdir(p)

        def fopen(p, *a, **k):
            parts = str(p).split("/")
            if len(parts) == 4 and parts[1] == "proc" and parts[3] == "cmdline":
                import io
                return io.BytesIO(b"\0".join(procs[int(parts[2])][0]))
            return real_open(p, *a, **k)

        def readlink(p):
            parts = str(p).split("/")
            if len(parts) == 4 and parts[1] == "proc" and parts[3] == "exe":
                exe = procs[int(parts[2])][1]
                if exe is None:
                    raise PermissionError(p)
                return exe
            return real_readlink(p)
        return mock.patch.multiple(launcher.os, listdir=listdir, readlink=readlink), \
            mock.patch("builtins.open", fopen)

    def test_game_found_by_its_executable(self):
        game = "/home/u/.var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/common/BeamNG.drive/BinLinux/" + \
            os.path.basename(launcher.GAME_EXE_LINUX)
        procs = {
            10: ([b"/usr/lib/pressure-vessel/from-host/lib/ld-linux-x86-64.so.2", game.encode(), b"-forcecloud"], game),
            11: ([game.encode() + b" --type=renderer --enable-crash-reporter"], game),       # a CEF helper
            12: ([b"/usr/bin/bash", b"-c", b"x"], "/usr/bin/bash"),
            13: ([b"/usr/bin/other"], None),                                                     # not ours
        }
        p1, p2 = self.fake_proc(procs)
        with mock.patch.object(launcher, "IS_WIN", False), p1, p2:
            self.assertEqual(launcher.game_pids(), [10])

    def test_alive_while_the_mod_is_connected(self):
        port = format(launcher.SERVER_PORT, "04X")
        tcp = ("  sl  local_address rem_address   st\n"
               f"   0: 0100007F:{port} 0100007F:8A3C 01 00000000:00000000\n")
        with mock.patch.object(launcher, "IS_WIN", False), mock.patch.object(launcher, "game_pids", lambda: []), \
                mock.patch("builtins.open", mock.mock_open(read_data=tcp)):
            self.assertTrue(launcher.game_alive())
        listen = tcp.replace(" 01 ", " 0A ")
        with mock.patch.object(launcher, "IS_WIN", False), mock.patch.object(launcher, "game_pids", lambda: []), \
                mock.patch("builtins.open", mock.mock_open(read_data=listen)):
            self.assertFalse(launcher.game_alive())


class ConsoleEcho(unittest.TestCase):
    def test_only_warnings_errors_tracebacks_and_connected(self):
        log = ["2026-10-17 07:04:50,488 INFO earthd: session 1 kept\n",
               "earthd listening on 127.0.0.1:47613 session x\n",
               "2026-10-17 07:04:55,466 INFO earthd: client connected ('127.0.0.1', 34278)\n",
               "2026-10-17 07:05:01,000 WARNING earthd.net: net: host: circuit open for 60 s\n",
               "2026-10-17 07:05:02,000 ERROR earthd: tile failed\n",
               "Traceback (most recent call last):\n", '  File "dem.py", line 236\n', "dem.DemUnavailable: x\n",
               "2026-10-17 07:05:03,000 INFO earthd: anchor 1: land cover wait 3.11 s\n",
               "2026-10-17 07:05:04,000 INFO earthd: client connected ('127.0.0.1', 1)\n"]
        state = {}
        out = launcher.echo_lines(log[:4], state) + launcher.echo_lines(log[4:], state)
        self.assertEqual(out[0], "  Game          connected to the world server")
        self.assertTrue(out[1].startswith("  server: ") and "WARNING" in out[1])
        self.assertIn("ERROR", out[2])
        self.assertEqual([o.strip() for o in out[3:6]], ["server: Traceback (most recent call last):",
                                                         'server:   File "dem.py", line 236', "server: dem.DemUnavailable: x"])
        self.assertEqual(len(out), 6, "no INFO lines, 'connected' once")


class ModsOffAfterUpdateTest(unittest.TestCase):
    """A game update turns every mod off until the player turns them back on (BeamNG 0.40, 2026-10-19): the
    launcher reads the game's log and says what to do."""

    def test_the_line_is_reported(self):
        got = []
        old = launcher.problem
        launcher.problem = lambda msg, hint=None: got.append((msg, hint))
        self.addCleanup(setattr, launcher, "problem", old)
        with tempfile.TemporaryDirectory() as d:
            since = time.time() - 1
            launcher.watch_game_log(d, since)
            with open(os.path.join(d, "beamng.log"), "w") as f:
                f.write(" 1.2|I|getModsDisabledAfterUpdate| Mods will be disabled after updating from version: '0.39.4'\n")
            for _ in range(20):
                if got:
                    break
                time.sleep(0.25)
        self.assertEqual(len(got), 1)
        self.assertIn("turned all mods off", got[0][0])

    def test_last_runs_log_is_ignored(self):
        got = []
        old = launcher.problem
        launcher.problem = lambda msg, hint=None: got.append(msg)
        self.addCleanup(setattr, launcher, "problem", old)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "beamng.log")
            with open(p, "w") as f:
                f.write("Mods will be disabled after updating from version: '0.39.4'\n")
            os.utime(p, (time.time() - 3600, time.time() - 3600))      # an old run's log
            launcher.watch_game_log(d, time.time())
            time.sleep(3)
        self.assertEqual(got, [])


class GfxArgTest(unittest.TestCase):
    def test_dx12_is_d3d12(self):
        """The game knows -gfx dx11 / vk but not dx12 ("no valid rendering device"): DirectX 12 is d3d12."""
        self.assertEqual(launcher.GFX_ARG, {"dx11": "dx11", "dx12": "d3d12", "vk": "vk"})


class WindowsStartTest(unittest.TestCase):
    """On Windows the game starts through Steam (Steam Input, GitHub #218) unless start options are needed or the app
    runs under Wine; then BeamNG.drive.exe directly."""

    def test_through_steam_without_options(self):
        with mock.patch.object(launcher, "IS_WIN", True), mock.patch.object(launcher, "under_wine", return_value=False), \
                mock.patch.object(launcher.os, "startfile", create=True) as sf, \
                mock.patch.object(launcher, "windows_steam_running", return_value=True), \
                mock.patch.object(launcher, "game_pids", return_value=[42]), \
                mock.patch.object(launcher.subprocess, "Popen") as po, mock.patch.dict(os.environ, {"BNGE_GAME_ARGS": ""}):
            self.assertIsNone(launcher.start_game(False))
            sf.assert_called_once_with("steam://rungameid/284160")
            po.assert_not_called()

    def test_direct_with_options_or_wine(self):
        for gfx, wine in (("dx12", False), ("", True)):
            with mock.patch.object(launcher, "IS_WIN", True), mock.patch.object(launcher, "under_wine", return_value=wine), \
                    mock.patch.object(launcher, "windows_game_dir", return_value="C:/BeamNG"), \
                    mock.patch.object(launcher.os, "startfile", create=True) as sf, \
                    mock.patch.object(launcher.subprocess, "Popen") as po, \
                    mock.patch.dict(os.environ, {"BNGE_GAME_ARGS": ""}):
                launcher.start_game(False, gfx=gfx)
                sf.assert_not_called()
                args = po.call_args[0][0]
                self.assertTrue(args[0].endswith("BeamNG.drive.exe"))
                self.assertEqual(args[1:], ["-gfx", "d3d12"] if gfx else [])


class WaitForGameTest(unittest.TestCase):
    def test_a_late_game_is_still_followed(self):
        """Started through Steam: no game for longer than GAME_START_S (the launch options window open), then the game
        runs and closes: wait_for_game returns once it is gone (it used to wait for good)."""
        clock = [0.0]
        def fake_sleep(s):
            clock[0] += max(s, 100)
        with mock.patch.object(launcher, "IS_WIN", True), \
                mock.patch.object(launcher.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(launcher.time, "sleep", side_effect=fake_sleep), \
                mock.patch.object(launcher, "game_alive", side_effect=lambda: 500 <= clock[0] < 700), \
                mock.patch.object(launcher, "game_launcher_running", side_effect=lambda: clock[0] < 500), \
                mock.patch.object(launcher, "say") as say:
            self.assertTrue(launcher.wait_for_game(None))
            self.assertGreaterEqual(clock[0], 700 + launcher.WINDOWS_GAME_GONE_S)
            say.assert_not_called()

    def test_windows_a_failed_query_is_not_a_closed_game(self):
        """A player's launcher (1.8.1, Windows, i5-8600K) closed and stopped the world server minutes in with the game
        still running: a tasklist that failed or timed out under load read as "no game" for the 3 s grace. Now an
        unknown answer (None) neither starts nor ends the wait; the game closes only after WINDOWS_GAME_GONE_S of
        answers that do not find it."""
        clock = [0.0]

        def fake_sleep(s):
            clock[0] += 1.0

        def alive():                    # running, its queries failing for 60 s, running, then really closed
            t = clock[0]
            if t < 10 or 70 <= t < 100:
                return True
            if t < 70:
                return None
            return False
        with mock.patch.object(launcher, "IS_WIN", True), \
                mock.patch.object(launcher.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(launcher.time, "sleep", side_effect=fake_sleep), \
                mock.patch.object(launcher, "game_alive", side_effect=alive), \
                mock.patch.object(launcher, "game_launcher_running", return_value=False), \
                mock.patch.object(launcher, "say"):
            self.assertTrue(launcher.wait_for_game(None))
            self.assertGreaterEqual(clock[0], 100 + launcher.WINDOWS_GAME_GONE_S, "only once really gone")

    def test_windows_tasklist_timeout_is_unknown(self):
        import subprocess
        with mock.patch.object(launcher, "IS_WIN", True), \
                mock.patch.object(launcher.subprocess, "run", side_effect=subprocess.TimeoutExpired("tasklist", 10)), \
                mock.patch.object(launcher, "game_connected", return_value=False):
            self.assertIsNone(launcher.game_pids())
            self.assertIsNone(launcher.game_alive())

    def test_linux_close_after_a_while_is_quick(self):
        """Linux: a game gone during its start gets GAME_GONE_S (Steam's container restarts it); one that ran past
        GAME_RESTART_WINDOW_S and is gone was closed: GAME_CLOSED_S (the launcher sat 30 s after the player closed)."""
        for runs, want in ((10, launcher.GAME_GONE_S), (600, launcher.GAME_CLOSED_S)):
            clock = [0.0]
            me = threading.get_ident()

            def fake_sleep(s):
                # (time.sleep is patched for the whole process: only this thread's sleeps move the clock, not a
                # stray thread an earlier test left running, the train-8 gate's 261 s)
                if threading.get_ident() == me:
                    clock[0] += 1.0
            with self.subTest(runs=runs), mock.patch.object(launcher, "IS_WIN", False), \
                    mock.patch.object(launcher.time, "monotonic", side_effect=lambda: clock[0]), \
                    mock.patch.object(launcher.time, "sleep", side_effect=fake_sleep), \
                    mock.patch.object(launcher, "game_alive", side_effect=lambda r=runs: clock[0] < r), \
                    mock.patch.object(launcher, "game_launcher_running", return_value=False), \
                    mock.patch.object(launcher, "say"):
                self.assertTrue(launcher.wait_for_game(None))
                self.assertLessEqual(clock[0] - runs, want + 1)
                self.assertGreaterEqual(clock[0] - runs, want)



F = "-noLoadShaderCache"
EXE = "/g/BeamNG/BinLinux/BeamNG.drive.x64"
WIN_ROOT = "C:/BeamNG"
STEAM = "/usr/bin/steam"


def flags(argv, start=0):
    """Indexes of the exact word -noLoadShaderCache in argv[start:]."""
    return [i for i in range(start, len(argv)) if argv[i] == F]


class NativeGameArgvTest(unittest.TestCase):
    """tq262 r262 cut: the one rule for the flag in a native Linux game argv: prefix, the game's program,
    -noLoadShaderCache, then the merged options exactly as given (no dedupe, nothing looked at: a player's own copy
    and every option's value stay). Oracle: plain list concatenation, independent of the code."""

    def test_cases(self):
        g = launcher.native_game_argv
        self.assertEqual(g([], EXE, []), [EXE, F])
        # values are never touched, whatever option takes them (r262: -vehicleConfig, -luafile, -levelOffset x y z
        # lost or shifted a value under the old dedupe)
        for opts in (["-vehicleConfig", F], ["-luafile", F, "-userpath", "/u"], ["-levelOffset", "1", F, "3"],
                     ["-userpath", F], ["-USERPATH", F, F], [F, "-console", F], ["-noShaderCache", F]):
            self.assertEqual(g([], EXE, opts), [EXE, F] + opts, opts)
        self.assertEqual(g(["gamemoderun", F, "/rt/_v2-entry-point", "--verb=waitforexitandrun", "--"], EXE, [F]),
                         ["gamemoderun", F, "/rt/_v2-entry-point", "--verb=waitforexitandrun", "--", EXE, F, F])

    def test_property_concatenation(self):
        import random
        rnd = random.Random(262)
        words = [F, "-userpath", "-gfx", "-x", "/p", "-noShaderCache", "-NOLOADSHADERCACHE", "-vehicleConfig",
                 "-levelOffset", "1", "-luafile", ""]
        for _ in range(2000):
            pre = [rnd.choice(words) for _ in range(rnd.randrange(0, 3))]
            opts = [rnd.choice(words) for _ in range(rnd.randrange(0, 8))]
            got = launcher.native_game_argv(list(pre), EXE, list(opts))
            self.assertEqual(got, pre + [EXE, F] + opts)


class StartSpy:
    """Every process the launcher asks for during one start: Popen argv (the game's or anything else), Steam
    hand-offs (steam_launch's arguments), os.startfile links. alive: the first Popen's process keeps running
    (else it 'ends at once', the launcher's fallback); fail: the first Popen raises OSError."""

    def __init__(self, alive=True, fail=False):
        self.popens, self.links, self.alive, self.fail = [], [], alive, fail

    @property
    def steam(self):
        """The game arguments of each Steam hand-off, seen at the real Popen boundary (steam_launch not mocked)."""
        return [a[3:] for a in self.popens if a[:3] == [STEAM, "-applaunch", launcher.APP_ID]]

    def popen(self, argv, **kw):
        self.popens.append(list(argv))
        if self.fail and len(self.popens) == 1:
            raise OSError(2, "No such file")
        alive = self.alive and len(self.popens) == 1
        return mock.Mock(spec=["poll", "returncode", "pid"], poll=lambda: None if alive else 1, returncode=1, pid=7)

    def game_argvs(self, exe=EXE):
        return [a for a in self.popens if exe in a]


@unittest.skipIf(os.name == "nt", "the Linux start: POSIX paths")
class ShaderFlagRoutesTest(unittest.TestCase):
    """tq262 whole invariant on every start route: each native Linux game argv the launcher spawns carries exactly
    one -noLoadShaderCache right after the program (with wrappers, the Steam runtime, Steam's launch options and
    BNGE_GAME_ARGS carrying their own copies); Steam, Proton, Flatpak/snap and every Windows route get none from the
    launcher (only what the player put there); the start's result says which happened."""

    def start(self, spy, steam_running=True, own=None, sandboxed=False, build="native", runtime=None, wrapper=(),
              steam_opts=(), game_args="", gamescope=False, launch=None, exe=EXE, user_dir="/u/BeamNG.drive/current"):
        with mock.patch.object(launcher, "IS_WIN", False), \
                mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=own), \
                mock.patch.object(launcher.apppaths, "in_steam_library", return_value=False), \
                mock.patch.object(launcher.shutil, "which", side_effect=lambda n, *a, **k: STEAM if n == "steam"
                                  else None), \
                mock.patch.object(launcher, "linux_game_exe", return_value=exe), \
                mock.patch.object(launcher, "sandboxed_game", return_value=sandboxed), \
                mock.patch.object(launcher, "steam_running", return_value=steam_running), \
                mock.patch.object(launcher, "gcpatch_lib", return_value=None), \
                mock.patch.object(launcher, "steam_runtime", return_value=runtime), \
                mock.patch.object(launcher, "under_gamescope", return_value=gamescope), \
                mock.patch.object(launcher, "steam_overlay_lib", return_value="/s/overlay.so"), \
                mock.patch.object(launcher, "DIRECT_FAIL_S", 0.01), \
                mock.patch.object(launcher.time, "sleep"), \
                mock.patch.object(launcher, "row"), mock.patch.object(launcher, "say"), \
                mock.patch.object(launcher, "problem"), \
                mock.patch.object(launcher.os.path, "isfile", return_value=True), \
                mock.patch.object(launcher.subprocess, "Popen", spy.popen), \
                mock.patch.dict(os.environ, {"BNGE_GAME_ARGS": game_args, "BNGE_GAME_WRAPPER": ""}):
            proc = launcher.start_game(False, build=build, user_dir=user_dir,
                                       steam_args=({}, list(wrapper), list(steam_opts)), launch=launch)
        # every process the start asked for is the game or a Steam hand-off (the real Popen boundary)
        self.assertEqual(len(spy.game_argvs(exe)) + len(spy.steam), len(spy.popens), spy.popens)
        return proc

    def assert_flagged(self, argv, exe=EXE):
        i = argv.index(exe)         # (the wrapper's and runtime's words before it are not the game's)
        self.assertEqual(argv[i + 1], F, argv)

    def test_native_routes_flag_once(self):
        cases = {
            "steam running": {},
            "own folder, Steam down": {"steam_running": False, "own": "/g/BeamNG"},
            "game mode": {"gamescope": True},
            "runtime and wrapper": {"runtime": "/rt/_v2-entry-point", "wrapper": ["gamemoderun", F]},
            "copies everywhere": {"steam_opts": [F, "-console", F], "game_args": f"{F} -bngetest car {F}"},
            "folder named like the flag": {"steam_opts": ["-userpath", F]},
            "a value that is the flag": {"steam_opts": ["-vehicleConfig", F]},
        }
        for name, kw in cases.items():
            with self.subTest(name):
                spy = StartSpy()
                proc = self.start(spy, **kw)
                self.assertEqual(len(spy.popens), 1)
                self.assert_flagged(spy.popens[0])
                # the player's words after ours exactly as given (BNGE_GAME_ARGS, then Steam's options)
                i = spy.popens[0].index(EXE)
                self.assertEqual(spy.popens[0][i + 2:], ["-userpath", "/u/BeamNG.drive"] +
                                 kw.get("game_args", "").split() + list(kw.get("steam_opts", ())))
                self.assertEqual(spy.steam, [])
                self.assertTrue(launcher.started_with_shader_flag(proc))
        spy = StartSpy()
        self.start(spy, runtime="/rt/_v2-entry-point", wrapper=["gamemoderun"], steam_opts=["-console"],
                   game_args="-bngetest car")
        self.assertEqual(spy.popens[0], ["gamemoderun", "/rt/_v2-entry-point", "--verb=waitforexitandrun", "--", EXE,
                                         F, "-userpath", "/u/BeamNG.drive", "-bngetest", "car", "-console"])

    def test_steam_routes_never_get_it(self):
        cases = {
            "Steam down": ({"steam_running": False}, []),
            "Flatpak or snap Steam": ({"sandboxed": True}, []),
            "Proton": ({"build": "proton", "game_args": "-bngetest car"}, ["-bngetest", "car"]),
            "Proton, the player's own copy": ({"build": "proton", "game_args": F}, [F]),
            "no native program": ({"exe": None}, []),
        }
        for name, (kw, want) in cases.items():
            with self.subTest(name):
                spy = StartSpy()
                proc = self.start(spy, **kw)
                self.assertEqual(spy.popens, [[STEAM, "-applaunch", launcher.APP_ID] + want])
                self.assertIsNone(proc)
                self.assertFalse(launcher.started_with_shader_flag(proc))

    def test_fallback_after_a_flagged_attempt_is_unflagged(self):
        spy = StartSpy(alive=False)
        proc = self.start(spy)
        self.assertEqual(len(spy.popens), 2)
        self.assert_flagged(spy.popens[0])
        self.assertEqual(spy.popens[1], [STEAM, "-applaunch", launcher.APP_ID], "Steam gets no flag from the launcher")
        self.assertIsNone(proc)
        self.assertFalse(launcher.started_with_shader_flag(proc))

    def test_spawn_error_stops_the_start(self):
        # (Codex r262b P2 #5: OSError from the native spawn (a missing wrapper, a runtime gone) went to Steam's app id
        # after the selected copy was patched. Dev's behaviour again: the original error, no Steam hand-off; for the
        # player's own folder too)
        for name, kw in (("Steam library copy", {}), ("own folder", {"steam_running": False, "own": "/g/BeamNG"}),
                         ("folder mode", {"launch": self.launch(mode="folder", store="other")})):
            with self.subTest(name):
                spy = StartSpy(fail=True)
                with self.assertRaises(OSError):
                    self.start(spy, **kw)
                self.assertEqual(len(spy.popens), 1)
                self.assert_flagged(spy.popens[0])

    def launch(self, mode="direct", root="/g/BeamNG", exe=EXE, store="steam"):
        inst = launcher.gameinstall.Install(root, store, "steam")
        return launcher.gameinstall.Launch(inst, "native", "/u/BeamNG.drive", mode, mode, exe)

    def test_direct_mode(self):
        spy = StartSpy()
        proc = self.start(spy, launch=self.launch(), runtime="/rt/_v2-entry-point", wrapper=["mangohud"],
                          steam_opts=[F, "-console"], game_args=F)
        self.assertEqual(spy.popens, [["mangohud", "/rt/_v2-entry-point", "--verb=waitforexitandrun", "--", EXE, F,
                                       "-nosteam", "-userpath", "/u/BeamNG.drive", F, F, "-console"]])
        self.assertTrue(launcher.started_with_shader_flag(proc))
        spy = StartSpy(alive=False)
        with self.assertRaises(SystemExit):
            self.start(spy, launch=self.launch())
        self.assertEqual(len(spy.popens), 1)
        self.assert_flagged(spy.popens[0])
        self.assertEqual(spy.steam, [], "a failed direct start never goes through Steam")

    def test_folder_mode(self):
        spy = StartSpy()
        proc = self.start(spy, launch=self.launch(mode="folder", store="other"), steam_running=False)
        self.assert_flagged(spy.popens[0])
        self.assertTrue(launcher.started_with_shader_flag(proc))


class ShaderStoreWatchTest(unittest.TestCase):
    """The wait looks once a second on Windows, each query there is a tasklist and a powershell: never more than before."""

    def test_one_query_of_the_processes_a_look(self):
        def run(argv, **kw):
            asked.append(argv[0])
            return mock.Mock(returncode=0, stdout=b'"BeamNG.drive.x64.exe","7","Console","1","1 K"\r\n'
                             if argv[0] == "tasklist" else b'{"ProcessId":7,"CommandLine":"x"}')

        def listdir(path):
            asked.append(path)
            return []

        # (only a native Linux start is ever recorded)
        for windows, recorded in ((True, False), (False, False), (False, True)):
            asked = []
            shaders = launcher.ShaderStore("/nowhere")
            if recorded:
                shaders._record, shaders._proc = mock.Mock(), mock.Mock(pid=7, poll=lambda: None)
            with self.subTest(windows=windows, recorded=recorded), \
                    mock.patch.object(launcher, "IS_WIN", windows), \
                    mock.patch.object(launcher, "game_connected", return_value=False), \
                    mock.patch.object(launcher.subprocess, "run", run), \
                    mock.patch.object(launcher.os, "listdir", listdir):
                seen, before = launcher.game_alive(), asked[:]
                self.assertTrue(before)
                asked.clear()
                self.assertEqual(shaders.alive(), seen)
                self.assertEqual(asked, before)

    def test_nothing_to_record_is_the_plain_question(self):
        """Windows, Proton, Steam's start, a start that failed or ended at once."""
        for proc in (None, mock.Mock(poll=lambda: 1)):
            shaders = launcher.ShaderStore("/nowhere")
            shaders._record = mock.Mock(side_effect=AssertionError)
            with mock.patch.object(launcher, "game_alive", return_value=None) as asked, \
                    mock.patch.object(launcher, "game_pids", side_effect=AssertionError):
                shaders.started(proc)
                self.assertIsNone(shaders.alive())
            asked.assert_called_once_with()

    def test_an_error_of_the_watch_ends_only_the_record(self):
        shaders = launcher.ShaderStore("/nowhere")
        shaders._record, shaders._proc = mock.Mock(), mock.Mock(pid=7, poll=lambda: None)
        shaders._record.look.side_effect = OverflowError("x")
        with mock.patch.object(launcher, "game_pids", return_value=[7]), mock.patch.object(launcher, "say") as say, \
                mock.patch.object(launcher, "game_connected", return_value=False):
            self.assertIs(shaders.alive(), True)
            self.assertIn("OverflowError", say.call_args[0][0])
            self.assertIs(shaders.alive(), True)
            say.assert_called_once()


@unittest.skipIf(os.name == "nt", "the native Linux start only")
class ShaderStoreTest(unittest.TestCase):
    """tq 781: the flag is left out only for a start whose shader store is proven good. Whole starts (start_game's own
    route, the native rule, the end) in made-up game and user folders; the game is a stand-in that writes what the
    real one was seen to write (beamng.log and its predecessor, mods/db.json, the store). Every way a stale build could
    slip in ends with the flag."""

    SKY = "float4 RenderCameraVolumePS(GeometryOutput Input)\n{\n" + ("  " + skypatch.OLD + "\n") * 2 + "\n}\n"
    READY = 9.5             # s after its start the stand-in has loaded its mods

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.game = os.path.join(self.root, "lib", "steamapps", "common", "BeamNG.drive")
        self.user = os.path.join(self.root, "BeamNG", "BeamNG.drive", "current")
        for rel, text in {"BinLinux/BeamNG.drive.x64": "program 1", "integrity.json": "{}", "content/a.zip": "a",
                          "lua/ge/main.lua": "x", skypatch.SHADER: self.SKY, skypatch.MAIN: "main\n",
                          skypatch.SKY: skypatch.SKY_OLD + "\n", "shaders/common/other.hlsl": "other"}.items():
            self.put(self.game, rel, text)
        for rel, text in {"settings/settings.json": '{"GraphicOverallQuality":"High"}', "mods/player.zip": "p1",
                          "mods/repo/r.zip": "r1", "mods/unpacked/theirs/shaders/t.hlsl": "t1",
                          "mods/multiplayer/BeamMP.zip": "b1", "mods/unpacked/beamng_earth/lua/a.lua": "a",
                          "mods/unpacked/beamng_earth/shaders/beamngEarth/precipP.hlsl": "drops 1"}.items():
            self.put(self.user, rel, text)
        self.off = []
        self.sessions = 0
        self.said = []
        self.proc_dir = os.path.join(self.root, "proc")
        # The launcher spawned 5, the game in it is 7, and 9 is somebody else's.
        for pid, parent in ((5, 2), (7, 5), (9, 1)):
            self.process(pid, parent)

    def put(self, base, rel, text):
        path = os.path.join(base, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def process(self, pid, parent):
        self.put(self.proc_dir, f"{pid}/stat", f"{pid} (BeamNG (x) 1) S {parent} 5 5 0")

    def mod(self, rel, text="changed"):
        return self.put(self.user, "mods/" + rel, text)

    @property
    def store(self):
        return os.path.join(self.user, "temp", "shaders", "shaders.vk.db")

    @property
    def stamp(self):
        return self.store + ".bnge-stamp"

    def write_list(self):
        """The game's mods/db.json."""
        self.mod("db.json", '{"header":{"version":1.1},"mods":{%s}}' % ",".join(
            f'"{m}":{{"active":{"false" if m in self.off else "true"}}}' for m in ("player", "r", "theirs")))

    def session(self, argv, during=None, seconds=222.5, end=True, store=True, ready=True, ago=READY):
        """What a game started with argv does in the user folder. ago: s since it started, by its log, when it writes
        all this (a file's change time cannot be made up)."""
        for old, new in (("beamng.2.log", "beamng.3.log"), ("beamng.1.log", "beamng.2.log"),
                         ("beamng.log", "beamng.1.log")):
            if os.path.exists(os.path.join(self.user, old)):
                os.replace(os.path.join(self.user, old), os.path.join(self.user, new))
        self.sessions += 1          # (in the build's number: two of these starts lie within one second)
        when = time.strftime("%Y-%m-%d %H:%M:%S +0000", time.gmtime(time.time() - ago))
        with open(os.path.join(self.user, "beamng.log"), "w") as log:       # (a second game renames it, we write on)
            log.write(f"  0.00008|D|logging| -- Log started - v 0.41.0.0 - x64 - build {self.sessions} - {when} -----\n")
            if F in argv:
                log.write(f"  0.56893|I|shaderCache| {F}: skipping shader cache load, all shaders will be recompiled\n")
            if ready:
                log.write(f"  {self.READY}|D|GELua.core_modmanager.initDB| Notification : took 0.3ms to callback\n")
            self.write_list()
            self.put(self.user, "temp/art/x.json", str(self.sessions))      # (its own output, no input)
            self.mod("unpacked/beamng_earth/art/three_dmr.materials.json", str(self.sessions))
            log.flush()
            if during:
                during()
            if store:
                self.put(self.user, "temp/shaders/shaders.vk.db", f"built {self.sessions}")
            log.write(f"{seconds:10.5f}|" + ("I|shutdown| This part of shutdown procedure took 1.33 seconds.\n" if end else
                                            "D|GELua.main| the last line before it broke off\n"))

    OURS = ((True, [7]), (True, [7]), (False, []))

    def start(self, code=0, seen=True, alive=False, options=(), direct=False, user=None, game=None, env=None,
              polls=OURS, **session):
        """One whole start and end. -> the flag was passed. alive: a game runs before the spawn. polls: what the
        launcher sees once the start is known to run and in its wait: (our process runs, the games' ids), in turn."""
        user, exe = user or self.user, os.path.join(game or self.game, "BinLinux", "BeamNG.drive.x64")
        time.sleep(0.01)        # (a file's time moves in steps of a few ms)
        argvs, running = [], [True]
        proc = mock.Mock(spec=["poll", "pid"], pid=5, poll=lambda: None if running[0] else code)
        store = os.path.join(user, "temp", "shaders", "shaders.vk.db")
        before = os.stat(store).st_ino if os.path.isfile(store) else None

        def popen(argv, **kw):
            argvs.append(list(argv))
            return proc

        def look(ask, pids):
            with mock.patch.object(launcher, "game_pids", return_value=pids), \
                    mock.patch.object(launcher, "game_connected", return_value=False):
                return ask()

        launch = launcher.gameinstall.Launch(launcher.gameinstall.Install(game or self.game, "steam", "steam"), "native",
                                             os.path.dirname(user), "direct", "direct", exe) if direct else None
        self.shaders, self.proc = launcher.ShaderStore(user), proc
        with mock.patch.object(launcher, "IS_WIN", False), \
                mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=None), \
                mock.patch.object(launcher, "linux_game_exe", return_value=exe), \
                mock.patch.object(launcher, "sandboxed_game", return_value=False), \
                mock.patch.object(launcher, "steam_running", return_value=True), \
                mock.patch.object(launcher, "steam_runtime", return_value=None), \
                mock.patch.object(launcher, "under_gamescope", return_value=False), \
                mock.patch.object(launcher, "DIRECT_FAIL_S", 0), \
                mock.patch.object(launcher, "row"), \
                mock.patch.object(launcher, "say", side_effect=self.said.append), \
                mock.patch.object(launcher, "game_alive", side_effect=[alive]), \
                mock.patch.object(launcher, "_PROC_DIRECTORY", self.proc_dir), \
                mock.patch.object(launcher.subprocess, "Popen", popen), \
                mock.patch.dict(os.environ, {"BNGE_GAME_ARGS": "", "BNGE_GAME_WRAPPER": "", "LD_PRELOAD": "",
                                             **(env or {})}):
            got = launcher.start_game(False, user_dir=user, steam_args=({}, [], list(options)), launch=launch,
                                      shaders=self.shaders)
            self.assertIs(got, proc)
            self.assertEqual(os.stat(store).st_ino if os.path.isfile(store) else None, before, "not touched yet")
            look(lambda: self.shaders.started(proc), polls[0][1])
            self.session(argvs[0], **session)
            time.sleep(0.01)
            if self.shaders._record is not None:
                for running[0], pids in polls[1:]:
                    self.assertEqual(look(self.shaders.alive, pids), bool(pids))
            running[0] = False
            if seen:
                self.shaders.ended(proc)
        self.assertEqual(len(argvs), 1)
        flagged = argvs[0][argvs[0].index(exe) + 1] == F
        self.assertEqual(launcher.started_with_shader_flag(got), flagged)
        self.assertNotEqual(self.shaders.left_out, flagged)
        self.assertEqual(argvs[0].count(F), flagged + list(options).count(F))
        return flagged

    def good(self, **kw):
        """A flagged start that ends well: the next one is proven (checked at the stamp, so a case below cannot pass
        because nothing was ever recorded)."""
        self.start(**kw)
        self.assertTrue(os.path.isfile(self.stamp), self.said)

    # --- the one way without the flag

    def test_the_plain_second_start_has_no_flag(self):
        self.assertTrue(self.start())
        self.assertIn("no earlier start", self.shaders.why)
        for _ in range(3):
            self.assertFalse(self.start(), self.shaders.why)
            self.assertIn("nothing that feeds", self.shaders.why)
        self.assertEqual(self.said, [])

    def test_direct_start_and_a_players_own_flag(self):
        own = [F, "-console"]
        self.good(direct=True, options=own)
        self.assertFalse(self.start(direct=True, options=own), "ours is left out, the player's own copy stays")

    # --- changed between two starts

    def test_a_change_between_two_starts(self):
        j = os.path.join
        own = "unpacked/beamng_earth/shaders/beamngEarth/"
        cases = {
            "our shader, same name and size": lambda: self.mod(own + "precipP.hlsl", "drops 2"),
            "a new shader of ours": lambda: self.mod(own + "new.h.hlsl"),
            "our shader gone": lambda: os.remove(j(self.user, "mods", *own.split("/"), "new.h.hlsl")),
            "a game shader": lambda: self.put(self.game, "shaders/common/other.hlsl", "OTHER"),
            "the sky main file": lambda: self.put(self.game, skypatch.MAIN, "MAIN\n"),
            "the game's program": lambda: self.put(self.game, "BinLinux/BeamNG.drive.x64", "program 2"),
            "the game's content": lambda: self.put(self.game, "content/a.zip", "b"),
            "the game's file list": lambda: self.put(self.game, "integrity.json", "[]"),
            "a loose shader added": lambda: self.put(self.user, "shaders/common/loose.hlsl", "l"),
            "a loose shader removed": lambda: os.remove(j(self.user, "shaders", "common", "loose.hlsl")),
            "a shader among the game's Lua": lambda: self.put(self.game, "lua/ge/s.hlsl", "l"),
            "a shader among our tiles": lambda: self.put(self.user, "temp/beamngEarth/s/s.hlsl", "l"),
            "a loose shader in a level": lambda: self.put(self.user, "levels/x/s.hlsl", "l"),
            "a mod added": lambda: self.mod("new.zip"),
            "a mod removed": lambda: os.remove(j(self.user, "mods", "new.zip")),
            "a mod changed in place": lambda: self.mod("player.zip", "p2"),
            "mods/repo": lambda: self.mod("repo/r.zip", "r2"),
            "mods/multiplayer": lambda: self.mod("multiplayer/BeamMP.zip", "b2"),
            "mods/unpacked": lambda: self.mod("unpacked/theirs/shaders/t.hlsl", "t2"),
            "an old file time": lambda: os.utime(j(self.user, "mods", "player.zip"), (1, 1)),
            "a mod switched off": lambda: (self.off.append("player"), self.write_list()),
            "a mod switched on": lambda: (self.off.clear(), self.write_list()),
            "all mods off": lambda: self.put(self.user, "settings/settings.json", '{"disableModsAfterUpdate":true}'),
            "settings half written": lambda: self.put(self.user, "settings/settings.json", '{"disable'),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.put(self.user, "settings/settings.json", "{}")
                self.start()
                self.assertFalse(self.start(), f"{self.shaders.why} {self.said}")
                change()
                self.assertTrue(self.start(), self.shaders.why)

    def test_the_sky_patch_on_and_off(self):
        mod, kept = os.path.join(self.user, "mods", "unpacked", "beamng_earth"), os.path.join(self.root, "kept")
        for name, change in (("on", lambda u: skypatch.apply(self.game, mod, kept, u)),
                             ("off", lambda u: skypatch.restore(self.game, mod, u))):
            for user in (self.user, None):      # (None: the stores not set aside, as for a second profile)
                with self.subTest(name, set_aside=user is not None):
                    self.good()
                    self.assertIn(change(user), ("patched", "restored"))
                    self.assertTrue(self.start(), self.shaders.why)
                    if user:
                        (skypatch.restore if name == "on" else
                         lambda g, m, u: skypatch.apply(g, m, kept, u))(self.game, mod, user)

    def test_the_sky_patched_while_a_game_is_open(self):
        """A game open, the sky patched by a start of ours meanwhile (its stores set aside), then that game closes and
        writes the old sky into its store: our next start has the flag, whoever started that game."""
        mod, kept = os.path.join(self.user, "mods", "unpacked", "beamng_earth"), os.path.join(self.root, "kept")

        def patch():
            self.assertEqual(skypatch.apply(self.game, mod, kept, self.user), "patched")
            self.assertFalse(os.path.exists(self.store))

        for name, play in (("Steam's", lambda: self.session([], during=patch)),
                           ("ours, proven", lambda: self.assertFalse(self.start(during=patch))),
                           ("ours, with the flag", lambda: (os.remove(self.stamp),
                                                            self.assertTrue(self.start(during=patch))))):
            with self.subTest(name):
                skypatch.restore(self.game, mod, self.user)
                self.good()
                play()
                self.assertTrue(os.path.exists(self.store), "the old sky is back")
                self.assertTrue(self.start(), self.shaders.why)
                self.assertFalse(self.start(), f"{self.shaders.why} {self.said}")

    def test_our_own_preparation(self):
        """What run() does before every start (the mod put in place, the sky patch) is no change by itself, also when
        the game wrote into our mod's folder and it is put in place anew."""
        src, kept = os.path.join(self.root, "src", "beamng_earth"), os.path.join(self.root, "kept")
        for rel in ("lua/a.lua", "shaders/beamngEarth/precipP.hlsl", "art/three_dmr.materials.json"):
            self.put(src, rel, "{}")

        def prepare():
            with mock.patch.object(install, "MOD_SRC", src), \
                    mock.patch.object(install.modtextures, "plan", return_value={}):
                status = install.install_mod(self.user, True, False, quiet=True)
            return status, skypatch.apply(self.game, os.path.join(self.user, "mods", "unpacked", "beamng_earth"), kept,
                                          self.user)

        self.assertEqual(prepare(), ("updated", "patched"))
        self.good()
        for _ in range(2):
            self.assertEqual(prepare(), ("updated", "current"))     # (the session wrote three_dmr.materials.json)
            self.assertFalse(self.start(), f"{self.shaders.why} {self.said}")
        self.put(src, "lua/a.lua", "an update without shaders")
        self.assertEqual(prepare(), ("updated", "current"))
        self.assertFalse(self.start(), f"{self.shaders.why} {self.said}")
        self.put(src, "shaders/beamngEarth/precipP.hlsl", "[]")
        self.assertEqual(prepare(), ("updated", "current"))
        self.assertTrue(self.start(), "an update with a shader changed under the same name")

    def test_another_game_folder_profile_or_api(self):
        other_game, other_user = os.path.join(self.root, "game2"), os.path.join(self.root, "P2", "BeamNG.drive", "current")
        shutil.copytree(self.game, other_game)
        self.good()
        self.assertTrue(self.start(game=other_game), "the second install")
        self.good()
        shutil.copytree(self.user, other_user)
        self.assertTrue(self.start(user=other_user), "a copied profile, its stamp too")
        for name, kw in (("-gfx", {"options": ["-gfx", "dx11"]}), ("direct", {"direct": True}),
                         ("a library", {"env": {"LD_PRELOAD": "/x/other.so"}}),
                         ("a library folder", {"env": {"LD_LIBRARY_PATH": "/x"}}),
                         ("another GPU", {"env": {"DRI_PRIME": "1"}}),
                         ("a Vulkan variable", {"env": {"VK_INSTANCE_LAYERS": "x"}}),
                         ("a wrapper", {"env": {"BNGE_GAME_WRAPPER": "gamemoderun"}})):
            with self.subTest(name):
                self.good()
                self.assertTrue(self.start(**kw), self.shaders.why)

    # --- changed while the game runs

    def test_a_change_while_the_game_runs(self):
        def there_and_back(rel):
            self.mod(rel)
            os.remove(os.path.join(self.user, "mods", *rel.split("/")))

        def root_there_and_back():
            time.sleep(1.1)     # (later than the mod list, which is written beside it)
            there_and_back("dropped.zip")

        cases = {
            "our shader": lambda: self.mod("unpacked/beamng_earth/shaders/beamngEarth/precipP.hlsl", "drops 3"),
            "the sky patch": lambda: skypatch.apply(self.game, os.path.join(self.root, "m"),
                                                    os.path.join(self.root, "kept"), None),
            "a server's mod stays": lambda: self.mod("multiplayer/server.zip"),
            "a server's mod came and went": lambda: there_and_back("multiplayer/other.zip"),
            "a mod dropped in and taken out": root_there_and_back,
            "a mod off and on again": self.write_list,
            "a mod switched off": lambda: (self.off.append("player"), self.write_list()),
        }
        for proven in (False, True):
            for name, change in cases.items():
                with self.subTest(name, proven=proven):
                    self.off.clear()
                    self.write_list()                   # (the last case's mod is on again before this one begins)
                    skypatch.restore(self.game, None, None)
                    self.good()
                    if not proven:
                        os.remove(self.stamp)
                    ago = 100 if change == self.write_list else self.READY
                    self.assertNotEqual(self.start(during=change, ago=ago), proven, self.shaders.why)
                    self.assertFalse(os.path.exists(self.stamp))
                    self.assertTrue(self.start(), self.shaders.why)

    # --- how a start ends, and who else starts the game

    def test_an_end_that_proves_nothing(self):
        def second_game():
            self.session([])

        def empty():
            self.put(self.user, "temp/shaders/shaders.vk.db", "")

        cases = {
            "crashed": ("with code 1", {"code": 1, "end": False}),
            "killed": ("with code -9", {"code": -9, "end": False, "store": False}),
            "killed in the runtime": ("with code 137", {"code": 137}),
            "exit code unknown": ("not known", {"code": None}),
            "crashed with code 0": ("does not end with its own shutdown", {"end": False}),
            "the store not written": ("left no shader store", {"store": False}),
            "an empty store": ("left no shader store", {"store": False, "during": empty}),
            "a wrapper outlives ours, another profile's game writes the same store": (
                "another game ran meanwhile", {"polls": [(True, [7]), (True, []), (True, [9]), (True, [9]), (True, []),
                                                         (False, []), (False, [])]}),
            "... after both": ("another game ran meanwhile", {"polls": [(True, [7]), (False, [9]), (False, [])]}),
            "... beside ours": ("another game ran meanwhile", {"polls": [(True, [7]), (True, [7, 9]), (False, [])]}),
            "... already when ours is known to run": ("another game ran meanwhile", {
                "polls": [(True, [9, 7]), (True, [7]), (False, [])]}),
            "no game was ever seen": ("no process of the game", {"polls": [(True, []), (True, []), (False, [])]}),
            "no mod start-up in the log": ("does not show its mods", {"ready": False}),
            "a second game ran meanwhile": ("another game was started", {"during": second_game}),
            # (nothing is said at the end: the start's own line did)
            "the launcher ended first": (None, {"seen": False}),
            "a game ran before": (None, {"alive": True}),
            "nobody could tell before": (None, {"alive": None}),
        }
        for name, (why, kw) in cases.items():
            with self.subTest(name):
                self.good()
                self.mod("player.zip", name)        # (so this start has the flag)
                self.said.clear()
                self.assertTrue(self.start(**kw))
                self.assertEqual(len(self.said), why is not None, self.said)
                self.assertIn(why or "", "".join(self.said))
                self.assertFalse(os.path.exists(self.stamp), "no record of it")
                self.assertTrue(self.start(), self.shaders.why)

    def test_two_launchers_begun_one_right_after_the_other(self):
        """Neither game to be seen yet when the other launcher asks: both starts are watched, both see the other's game,
        neither is recorded."""
        exe = os.path.join(self.game, "BinLinux", "BeamNG.drive.x64")
        self.process(6, 2)
        ends = [None, None]
        procs = [mock.Mock(pid=pid, poll=lambda i=i: ends[i]) for i, pid in enumerate((5, 6))]
        for seen_at_once in (True, False):
            with self.subTest(seen_at_once), mock.patch.object(launcher, "say", side_effect=self.said.append), \
                    mock.patch.object(launcher, "game_alive", return_value=False), \
                    mock.patch.object(launcher, "game_connected", return_value=False), \
                    mock.patch.object(launcher, "_PROC_DIRECTORY", self.proc_dir), \
                    mock.patch.object(launcher, "game_pids") as pids:
                self.good()
                self.said.clear()
                ends[:] = [None, None]
                both = [launcher.ShaderStore(self.user) for _ in procs]
                self.assertEqual([s.may_load([], exe, ["-userpath", os.path.dirname(self.user)]) for s in both],
                                 [True, False], "the stamp counts once")
                pids.return_value = [5, 6] if seen_at_once else [5]
                both[0].started(procs[0])
                self.assertEqual(os.path.exists(self.store), seen_at_once, "a store another game may use stays")
                pids.return_value = [5, 6]
                both[1].started(procs[1])
                both[0].alive()
                self.session([])
                ends[:] = [0, 0]
                pids.return_value = []
                for shaders, proc in zip(both, procs):
                    shaders.alive()
                    shaders.ended(proc)
                self.assertFalse(os.path.exists(self.stamp))
                self.assertEqual(["another game ran" in s for s in self.said], [True, True], self.said)

    def test_what_the_wait_sees_of_a_plain_start(self):
        """The container puts another process in the first one's place, one splits off for a moment."""
        self.process(8, 5)
        self.good(polls=[(True, []), (True, [7]), (True, []), (True, [8]), (True, [8, 7]), (True, [5]), (False, []),
                         (False, [])])
        self.assertFalse(self.start())

    def test_a_hole_in_the_watch(self):
        """The launcher stopped (Ctrl+Z) or starved: a game could have come and gone meanwhile."""
        for gap, good in ((3, True), (9, False)):
            clock = iter(range(1000, 100_000, gap))
            with self.subTest(gap), mock.patch.object(launcher.time, "monotonic", side_effect=lambda: next(clock) / 2):
                self.start()        # (each look asks the clock twice)
                self.assertEqual(os.path.exists(self.stamp), good, self.said)

    def test_the_old_store_is_gone_once_the_game_runs(self):
        """So nothing has to be argued from file times or names: a store there at the end was written after that."""
        def look():
            self.assertFalse(os.path.exists(self.store))
            self.assertTrue(os.path.exists(os.path.join(self.user, "temp", "shaders", "pipelinecache.vk.db")))

        self.put(self.user, "temp/shaders/pipelinecache.vk.db", "pipelines")
        for proven in (False, True):
            self.good()
            if not proven:
                self.mod("player.zip", "p2")
            self.assertNotEqual(self.start(during=look, store=False), proven)
            self.assertIn("left no shader store", self.said[-1])
            self.assertFalse(os.path.exists(self.stamp))

    def test_a_second_name_of_the_old_store(self):
        """A hard link (outside review, F9): the name in the store's place goes, the other one is nobody's business."""
        for name in (".bnge-aside", ".copy"):
            with self.subTest(name):
                self.put(self.user, "temp/shaders/shaders.vk.db", "an old build")
                os.link(self.store, self.store + name)
                self.assertTrue(self.start(store=False))
                self.assertFalse(os.path.exists(self.stamp))
                self.assertIn("left no shader store", self.said[-1])
                self.assertEqual(Path(self.store + name).read_text(), "an old build")
                os.remove(self.store + name)

    def test_the_folder_swapped_for_another_profiles(self):
        """While the check looks at everything (outside review, F10): that profile's store stays where it is."""
        ours = os.path.dirname(self.store)
        theirs = self.put(self.root, "other/shaders.vk.db", "another profile's")
        before = os.stat(theirs)

        def swap():
            os.rename(ours, ours + "-was")
            os.symlink(os.path.dirname(theirs), ours)
            return False

        self.good()
        self.mod("player.zip", "p2")
        shaders, proc = launcher.ShaderStore(self.user), mock.Mock(pid=5, poll=lambda: None)
        with mock.patch.object(launcher, "game_alive", side_effect=swap), \
                mock.patch.object(launcher, "game_pids", return_value=[7]), \
                mock.patch.object(launcher, "game_connected", return_value=False), \
                mock.patch.object(launcher, "_PROC_DIRECTORY", self.proc_dir), \
                mock.patch.object(launcher, "say", side_effect=self.said.append):
            shaders.may_load([], os.path.join(self.game, "BinLinux", "BeamNG.drive.x64"),
                             ["-userpath", os.path.dirname(self.user)])
            shaders.started(proc)
            self.assertFalse(os.path.exists(ours + "-was/shaders.vk.db"))
            self.session([], store=False)
            proc.poll = lambda: 0
            with mock.patch.object(launcher, "game_pids", return_value=[]):
                shaders.alive()
            shaders.ended(proc)
        self.assertEqual(os.listdir(os.path.dirname(theirs)), ["shaders.vk.db"])
        after = os.stat(theirs)
        self.assertEqual((before.st_ino, before.st_mtime_ns, before.st_ctime_ns),
                         (after.st_ino, after.st_mtime_ns, after.st_ctime_ns))

    def test_a_start_that_fails_leaves_steams_store_alone(self):
        """The direct start ends at once and Steam starts the game instead, at every start of some players: it finds
        its store as it was, not even moved for a moment (outside review, F11)."""
        exe = os.path.join(self.game, "BinLinux", "BeamNG.drive.x64")
        inst = launcher.gameinstall.Install(self.game, "steam", "steam")
        direct = launcher.gameinstall.Launch(inst, "native", os.path.dirname(self.user), "direct", "direct", exe)
        there = []

        def steam(*a):
            there.append(os.stat(self.store))

        for popen in (mock.Mock(return_value=mock.Mock(poll=lambda: 1, returncode=1)), mock.Mock(side_effect=OSError("x"))):
            for launch in (None, direct):
                self.put(self.user, "temp/shaders/shaders.vk.db", "Steam's")
                before = os.stat(self.store)
                with self.subTest(popen=popen, launch=launch), \
                        mock.patch.object(launcher, "IS_WIN", False), \
                        mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=None), \
                        mock.patch.object(launcher, "linux_game_exe", return_value=exe), \
                        mock.patch.object(launcher, "sandboxed_game", return_value=False), \
                        mock.patch.object(launcher, "steam_running", return_value=True), \
                        mock.patch.object(launcher, "steam_runtime", return_value=None), \
                        mock.patch.object(launcher, "under_gamescope", return_value=False), \
                        mock.patch.object(launcher, "DIRECT_FAIL_S", 1), \
                        mock.patch.object(launcher, "row"), mock.patch.object(launcher, "say"), \
                        mock.patch.object(launcher, "problem"), \
                        mock.patch.object(launcher, "game_alive", return_value=False), \
                        mock.patch.object(launcher, "steam_launch", side_effect=steam), \
                        mock.patch.object(launcher.subprocess, "Popen", popen):
                    there.clear()
                    try:
                        launcher.start_game(False, user_dir=self.user, launch=launch,
                                            shaders=launcher.ShaderStore(self.user), meanwhile=steam)
                    except (OSError, SystemExit):
                        pass
                    self.assertEqual(len(there), 0 if popen.side_effect else 1 if launch else 2)
                    for now in (*there, os.stat(self.store)):
                        self.assertEqual((now.st_ino, now.st_ctime_ns), (before.st_ino, before.st_ctime_ns))
                    self.assertEqual(os.listdir(os.path.dirname(self.store)), ["shaders.vk.db"])

    def test_a_stop_during_the_check_is_no_failed_check(self):
        """Ctrl+C, SIGTERM and a closed window are a KeyboardInterrupt here: no game may start after one, and the old
        store is where it was."""
        exe = os.path.join(self.game, "BinLinux", "BeamNG.drive.x64")
        inst = launcher.gameinstall.Install(self.game, "steam", "steam")
        direct = launcher.gameinstall.Launch(inst, "native", os.path.dirname(self.user), "direct", "direct", exe)
        stop = KeyboardInterrupt()
        for case, alive, popen, asked in (("in the check", stop, None, 0), ("at the spawn", [False], stop, 1)):
            for launch in (None, direct):
                self.put(self.user, "temp/shaders/shaders.vk.db", "the old one")
                popen_mock, steam = mock.Mock(side_effect=popen), mock.Mock()
                with self.subTest(case, launch=launch), \
                        mock.patch.object(launcher, "IS_WIN", False), \
                        mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=None), \
                        mock.patch.object(launcher, "linux_game_exe", return_value=exe), \
                        mock.patch.object(launcher, "sandboxed_game", return_value=False), \
                        mock.patch.object(launcher, "steam_running", return_value=True), \
                        mock.patch.object(launcher, "steam_runtime", return_value=None), \
                        mock.patch.object(launcher, "under_gamescope", return_value=False), \
                        mock.patch.object(launcher, "DIRECT_FAIL_S", 0), \
                        mock.patch.object(launcher, "row"), mock.patch.object(launcher, "say"), \
                        mock.patch.object(launcher, "game_alive", side_effect=alive), \
                        mock.patch.object(launcher, "steam_launch", steam), \
                        mock.patch.object(launcher.subprocess, "Popen", popen_mock):
                    with self.assertRaises(KeyboardInterrupt):
                        launcher.start_game(False, user_dir=self.user, launch=launch,
                                            shaders=launcher.ShaderStore(self.user))
                    self.assertEqual(popen_mock.call_count, asked)
                    steam.assert_not_called()
                    self.assertEqual(Path(self.store).read_text(), "the old one")

    def test_a_stop_after_the_last_question(self):
        """The signal comes when no Python code runs before the native check returns: raised as soon as it does."""
        def stop(*_):
            raise KeyboardInterrupt

        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, stop))
        self.put(self.user, "temp/shaders/shaders.vk.db", "the old one")
        # (the C library's raise() by way of built-ins only: Python looks for signals in its own code and nowhere here)
        raised = map(ctypes.CDLL(None)["raise"], iter([int(signal.SIGTERM)]))
        what = (self.game, self.user, "beamng_earth", [], ["x", "-userpath", os.path.dirname(self.user)], [])
        with self.assertRaises(KeyboardInterrupt):
            launcher.ShaderStore._native().shader_stamp_begin(
                what, functools.partial(next, map(operator.not_, raised)), 5.0)
        self.assertEqual(Path(self.store).read_text(), "the old one")

    def test_a_stop_at_the_end_is_no_reason(self):
        shaders = launcher.ShaderStore(self.user)
        shaders._record = mock.Mock(end=mock.Mock(side_effect=KeyboardInterrupt))
        with mock.patch.object(launcher, "say") as say:
            with self.assertRaises(KeyboardInterrupt):
                shaders.ended(mock.Mock(poll=lambda: 0))
            say.assert_not_called()

    def test_the_folder_the_game_really_uses(self):
        """-userpath names the parent, the game takes "current" in it: a link there, a folder of an older version, or a
        -userpath in Steam's launch options."""
        base, real = os.path.dirname(self.user), os.path.join(self.root, "disk", "profile")
        other = os.path.join(self.root, "disk", "other")
        shutil.copytree(self.user, other)
        os.renames(self.user, real)
        os.makedirs(base)
        os.symlink(real, self.user)
        self.good()
        self.assertFalse(self.start(), f"{self.shaders.why} {self.said}")
        # (the player gave the real folder itself; "current" points to another profile now)
        old = os.path.join(base, "0.41")
        os.symlink(real, old)
        self.assertFalse(self.start(user=old), "still the same folder")
        os.remove(self.user)
        os.symlink(other, self.user)
        files = [os.path.join(real, "temp", "shaders", "shaders.vk.db" + x) for x in ("", ".bnge-stamp")]
        kept = [Path(p).read_text() for p in files]
        self.assertTrue(self.start(user=old, store=False))
        self.assertIn("another user folder", self.shaders.why)
        self.assertEqual([Path(p).read_text() for p in files], kept, "nothing touched: not this game's folder")
        os.remove(self.user)
        os.symlink(real, self.user)
        self.good()
        elsewhere = os.path.join(self.root, "elsewhere", "current")
        shutil.copytree(other, elsewhere)
        self.assertTrue(self.start(options=["-userpath", os.path.dirname(elsewhere)]))
        self.assertIn("another user folder", self.shaders.why)

    def test_a_linked_store_folder(self):
        """Two profiles with one temp/shaders between them: always the flag, nothing touched there."""
        shared = os.path.join(self.root, "shared")
        self.good()
        os.rename(os.path.dirname(self.store), shared)
        os.symlink(shared, os.path.dirname(self.store))
        before = sorted(os.listdir(shared))
        for _ in range(2):
            self.assertTrue(self.start(store=False))
            self.assertIn("shaders is a link", self.shaders.why)
            self.assertEqual(sorted(os.listdir(shared)), before)

    def test_an_end_counts_once(self):
        self.good()
        os.remove(self.stamp)
        self.shaders.ended(self.proc)
        self.assertFalse(os.path.exists(self.stamp))

    def test_a_game_there_before_an_otherwise_proven_start(self):
        for alive in (True, None):
            with self.subTest(alive):
                self.good()
                self.assertTrue(self.start(alive=alive), "the store may be written any moment")

    def test_a_proven_start_that_ends_badly(self):
        for kw in ({"code": -11, "end": False}, {"end": False}, {"seen": False}, {"code": 1, "store": False},
                   {"during": lambda: self.session([])}):       # (a second game, begun and ended meanwhile)
            with self.subTest(kw):
                self.good()
                self.assertFalse(self.start(**kw))
                self.assertTrue(self.start(), self.shaders.why)

    def test_a_start_that_was_not_ours(self):
        self.good()
        self.session([])                            # (Steam or Proton: the game writes its store at the end)
        self.assertTrue(self.start())
        self.assertIn("store changed", self.shaders.why)

    # --- the store and the stamp

    def test_store_and_stamp_not_as_they_were(self):
        def text(change):
            with open(self.stamp) as f:
                old = f.read()
            with open(self.stamp, "w") as f:
                f.write(change(old))

        cases = {
            "store missing": lambda: os.remove(self.store),
            "store empty": lambda: open(self.store, "w").close(),
            "store set aside": lambda: skypatch.refresh_cache(self.user),
            "store changed": lambda: self.put(self.user, "temp/shaders/shaders.vk.db", "x"),
            "store with an old time": lambda: os.utime(self.store, (1, 1)),
            "stamp missing": lambda: os.remove(self.stamp),
            "stamp empty": lambda: text(lambda t: ""),
            "stamp half written": lambda: text(lambda t: t[:len(t) // 2]),
            "stamp without its last letter": lambda: text(lambda t: t[:-1]),
            "another version": lambda: text(lambda t: t.replace("stamp 3", "stamp 2")),
            "stamp not text": lambda: text(lambda t: "\0" * 4000),
            "stamp is a folder": lambda: (os.remove(self.stamp), os.mkdir(self.stamp)),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.good()
                change()
                self.assertTrue(self.start(), self.shaders.why)
                if os.path.isdir(self.stamp):
                    os.rmdir(self.stamp)

    def test_a_clock_set_back(self):
        path = os.path.join(self.user, "mods", "player.zip")
        os.utime(path, (time.time() + 50_000,) * 2)
        self.good()
        self.assertFalse(self.start(), "a file from the future, unchanged: only equality counts")
        old = os.stat(path)
        self.mod("player.zip", "p9")
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertTrue(self.start(), "the same size and time, other bytes")
        self.good()
        self.assertFalse(self.start(ago=-3600))
        self.assertTrue(self.start(), "the clock was set back while the game ran")

    # --- the switch and errors

    def test_switch_off(self):
        self.good()
        with mock.patch.object(launcher, "SHADER_STAMP", False):
            self.assertTrue(self.start())
            self.assertIn("BNGE_SHADER_STAMP", self.shaders.why)
        self.assertFalse(os.path.exists(self.stamp))
        self.assertTrue(self.start(), "nothing recorded while it was off")

    def test_every_error_passes_the_flag(self):
        self.good()
        with mock.patch.object(launcher, "SHADER_WALK_S", 0.0):
            self.assertTrue(self.start())
        for what in (launcher.apppaths.native_missing()("too old"), OSError("disk"), ValueError("x")):
            self.good()
            with mock.patch.object(launcher.ShaderStore, "_native", side_effect=what):
                self.assertTrue(self.start())
                self.assertIn("the check failed", self.shaders.why)

    def test_the_walk_is_quick(self):
        for i in range(400):
            self.mod(f"repo/{i}.zip")
        for i in range(2000):
            self.mod(f"unpacked/big/vehicles/{i % 50}/{i}.jbeam")
        self.good()
        t0 = time.perf_counter()
        self.assertFalse(self.start())
        self.assertLess(time.perf_counter() - t0, 2.0)      # (generous: a loaded test machine)


@unittest.skipIf(os.name == "nt", "the Linux start: POSIX paths")
class GamePreloadRoutesTest(unittest.TestCase):
    """r290 whole invariant on every native Linux start the launcher spawns (start_game's, direct_start's): the game's
    LD_PRELOAD holds exactly the library the launcher selected (first) and no other copy of the gcpatch library, none
    with --no-gcpatch, whatever the inherited environment and Steam's launch options (the README's quoted line among
    them) say; every other library of the winning list stays, in order, unquoted and expanded; "with the grass patch"
    is printed exactly when the library is passed."""

    LIB = "/d/gcpatch/libbngearth_gcpatch.so"
    OLD = "/src/tools/gcpatch/build/libbngearth_gcpatch.so"
    INHERITED = {"none": None, "other": "/i/other.so", "old copy": OLD, "old copy and other": f"/i/other.so {OLD}",
                 "the selected one": LIB}
    OPTIONS = {
        "none": "",
        "README line": f'LD_PRELOAD="{OLD}:$LD_PRELOAD" %command%',
        "README braces": f'LD_PRELOAD="{OLD}:${{LD_PRELOAD}}" gamemoderun %command% -console',
        "another library": "LD_PRELOAD=/o/mangohud.so %command%",
        "empty": "LD_PRELOAD= %command%",
        "unquoted copy and more": f"LD_PRELOAD={OLD}:/o/x.so DRI_PRIME=1 %command%",
    }
    ROUTES = {"steam running": {}, "own folder": {"steam_running": False, "own": "/g/BeamNG"},
              "game mode": {"gamescope": True}, "direct": {"direct": True}}

    def start(self, use_gcpatch, inherited, line, steam_running=True, own=None, gamescope=False, direct=False):
        spy, envs, rows, says = StartSpy(), [], [], []

        def popen(argv, **kw):
            envs.append(dict(kw.get("env") or {}))
            return spy.popen(argv, **kw)

        environ = {"BNGE_GAME_ARGS": "", "BNGE_GAME_WRAPPER": ""}
        launch = None
        if direct:
            inst = launcher.gameinstall.Install("/g/BeamNG", "steam", "steam")
            launch = launcher.gameinstall.Launch(inst, "native", "/u/BeamNG.drive", "direct", "direct", EXE)
        with mock.patch.object(launcher, "IS_WIN", False), \
                mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=own), \
                mock.patch.object(launcher.apppaths, "in_steam_library", return_value=False), \
                mock.patch.object(launcher, "linux_game_exe", return_value=EXE), \
                mock.patch.object(launcher, "sandboxed_game", return_value=False), \
                mock.patch.object(launcher, "steam_running", return_value=steam_running), \
                mock.patch.object(launcher, "gcpatch_lib", return_value=self.LIB), \
                mock.patch.object(launcher, "steam_runtime", return_value=None), \
                mock.patch.object(launcher, "under_gamescope", return_value=gamescope), \
                mock.patch.object(launcher, "steam_overlay_lib", return_value="/s/overlay.so"), \
                mock.patch.object(launcher, "DIRECT_FAIL_S", 0.01), \
                mock.patch.object(launcher.time, "sleep"), \
                mock.patch.object(launcher, "row", side_effect=lambda *a: rows.append(" ".join(map(str, a)))), \
                mock.patch.object(launcher, "say", side_effect=lambda *a: says.append(" ".join(map(str, a)))), \
                mock.patch.object(launcher, "problem"), \
                mock.patch.object(launcher.os.path, "isfile", return_value=True), \
                mock.patch.object(launcher.subprocess, "Popen", popen), \
                mock.patch.dict(os.environ, environ):
            os.environ.pop("LD_PRELOAD", None)
            if inherited is not None:
                os.environ["LD_PRELOAD"] = inherited
            launcher.start_game(use_gcpatch, user_dir="/u/BeamNG.drive/current",
                                steam_args=launcher.split_launch_options(line), launch=launch)
        self.assertEqual(len(envs), 1, spy.popens)
        return envs[0], rows, says

    def test_whole_invariant(self):
        for route, kw in self.ROUTES.items():
            for iname, inherited in self.INHERITED.items():
                for oname, line in self.OPTIONS.items():
                    for use in (True, False):
                        with self.subTest(route=route, inherited=iname, options=oname, gcpatch=use):
                            env, rows, says = self.start(use, inherited, line, **kw)
                            got = env["LD_PRELOAD"].split(":") if "LD_PRELOAD" in env else []
                            self.assertNotIn("", got, env.get("LD_PRELOAD"))
                            copies = [e for e in got if os.path.basename(e) == launcher.GCPATCH_NAME]
                            self.assertEqual(copies, [self.LIB] if use else [])
                            if use:
                                self.assertEqual(got[0], self.LIB)
                                self.assertEqual(env.get("BNGEARTH_USER_DIR"), "/u/BeamNG.drive/current")
                            for e in got:
                                self.assertFalse(set(e) & set("\"'$ "), e)
                            # every other library of the winning list (the launch options' when they set it), in order
                            raw = launcher.launch_env({"LD_PRELOAD": inherited or ""},
                                                      launcher.split_launch_options(line)[0]).get(
                                "LD_PRELOAD", inherited or "")
                            listed = [e for e in raw.replace(" ", ":").split(":") if e]
                            want = [e for e in listed if os.path.basename(e) != launcher.GCPATCH_NAME]
                            if kw.get("gamescope"):
                                want = ["/s/overlay.so"] + [e for e in want if e != "/s/overlay.so"]
                            self.assertEqual([e for e in got if e not in copies], want)
                            patched = any("with the grass patch" in r for r in rows)
                            self.assertEqual(patched, use, rows)
                            dropped = [x for x in says if "another copy of the engine patch library" in x]
                            # each copy that is not passed is said (the selected one too, with --no-gcpatch)
                            self.assertEqual(len(dropped), len([e for e in listed if os.path.basename(e) ==
                                                                launcher.GCPATCH_NAME and not (use and e == self.LIB)]),
                                             says)

    def test_readme_line_reaches_the_game_as_the_selected_library(self):
        env, rows, _ = self.start(True, "/i/other.so", self.OPTIONS["README line"])
        self.assertEqual(env["LD_PRELOAD"], f"{self.LIB}:/i/other.so")
        self.assertIn("Game starting  (with the grass patch)", rows)

    def test_no_gcpatch_passes_no_copy(self):
        env, rows, says = self.start(False, self.OLD, self.OPTIONS["README line"])
        self.assertIsNone(env.get("LD_PRELOAD"))      # (not the whole env in a failure message)
        self.assertFalse(any("grass patch" in r for r in rows))
        self.assertTrue(any("--no-gcpatch: it gets none" in x for x in says), says)


class WindowsRoutesUnflaggedTest(unittest.TestCase):
    """tq262 phase 1: no Windows route gets the flag from the launcher (Steam first, GitHub #218; the bootstrapper's
    forwarding untested); a Windows direct start (the user's decision 2026-12-02) waits for a Windows test-PC run."""

    def run_win(self, gfx="", wine=False, launch=None, game_args=""):
        spy = StartSpy()
        with mock.patch.object(launcher, "IS_WIN", True), mock.patch.object(launcher, "under_wine", return_value=wine), \
                mock.patch.object(launcher, "windows_game_dir", return_value=WIN_ROOT), \
                mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=None), \
                mock.patch.object(launcher.os, "startfile", create=True, side_effect=spy.links.append), \
                mock.patch.object(launcher, "windows_steam_running", return_value=True), \
                mock.patch.object(launcher, "game_pids", return_value=[42]), \
                mock.patch.object(launcher, "row"), mock.patch.object(launcher, "say"), \
                mock.patch.object(launcher.os.path, "isfile", return_value=True), \
                mock.patch.object(launcher, "DIRECT_FAIL_S", 0.01), mock.patch.object(launcher.time, "sleep"), \
                mock.patch.object(launcher.subprocess, "Popen", spy.popen), \
                mock.patch.dict(os.environ, {"BNGE_GAME_ARGS": game_args}):
            proc = launcher.start_game(False, gfx=gfx, launch=launch)
        return spy, proc

    def test_no_route_flagged(self):
        inst = launcher.gameinstall.Install(WIN_ROOT, "steam", "steam")
        direct = launcher.gameinstall.Launch(inst, "windows", "C:/u", "direct", "direct",
                                             WIN_ROOT + "/Bin64/BeamNG.drive.x64.exe")
        for name, kw in (("Steam", {}), ("renderer", {"gfx": "dx12"}), ("Wine", {"wine": True}),
                         ("direct", {"launch": direct}), ("test options", {"game_args": "-bngetest car"})):
            with self.subTest(name):
                spy, proc = self.run_win(**kw)
                for argv in spy.popens:
                    self.assertEqual(flags(argv), [], argv)
                for link in spy.links:
                    self.assertNotIn(F, link)
                self.assertFalse(launcher.started_with_shader_flag(proc))




class SteamReadsAreDevsTest(unittest.TestCase):
    """tq262 r13, Codex r262c P2 (read limits, carried from the tq259 base): the base's bounded Steam reads (config.vdf
    and registry.vdf over 16 MiB, libraryfolders.vdf over 1 MiB, skipped like an unreadable file) changed which
    profile, options line and library won compared with dev. The cut reads them whole, as dev: a big file in the FIRST
    root still decides (dev's first non-empty line; its libraries listed). Fails at 145b592fc (the big file skipped,
    the second root's line or no library)."""

    BIG = 16 << 20

    def write(self, path, text, pad):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("\n" * pad + text)      # (whitespace before the content: a valid file over the old bound)

    def test_big_config_files_read_whole(self):
        reg = SteamLaunchOptionsTest.REGISTRY.replace("DRI_PRIME=1 gamemoderun %command% -gfx dx11", "%command% @OPT@")
        cfg = SteamLaunchOptionsTest.CONFIG.replace("DRI_PRIME=1 gamemoderun %command% -gfx dx11", "%command% @OPT@")
        for name, text in ((os.path.join("config", "config.vdf"), cfg), ("registry.vdf", reg)):
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                first, second = os.path.join(d, "s1"), os.path.join(d, "s2")
                self.write(os.path.join(first, name), text.replace("@OPT@", "-first"), self.BIG + 1)
                self.write(os.path.join(second, "registry.vdf"), reg.replace("@OPT@", "-second"), 0)
                self.assertEqual(launcher.steam_launch_options([first, second]), "%command% -first")

    @unittest.skipIf(os.name == "nt", "game_install_dir: Windows asks windows_game_dir")
    def test_big_library_list_read_whole(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(install, "homes", return_value=[os.path.join(d, "home")]):
            root = os.path.join(d, "home", ".steam", "steam")
            lib = os.path.join(d, "lib2")
            os.makedirs(os.path.join(lib, "steamapps", "common", "BeamNG.drive", "shaders"))
            self.write(os.path.join(root, "steamapps", "libraryfolders.vdf"),
                       '"libraryfolders"\n{\n\t"1"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n}\n' % lib, (1 << 20) + 1)
            self.assertIn(lib, install._steam_roots())
            with mock.patch.object(launcher, "IS_WIN", False), \
                    mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=None):
                self.assertEqual(launcher.game_install_dir(), os.path.join(lib, "steamapps", "common", "BeamNG.drive"))
