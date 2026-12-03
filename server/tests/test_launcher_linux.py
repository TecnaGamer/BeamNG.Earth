"""launcher.py on Linux: the user folder and start path with a Flatpak Steam, the game-closed grace period."""
import io
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import install  # noqa: E402
import launcher  # noqa: E402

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

            def fake_sleep(s):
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


def flags(argv, start=0):
    """Indexes of standalone flags in argv[start:] read as the game reads its options (a value option takes the next
    word)."""
    out, i = [], start
    while i < len(argv):
        if argv[i] == F:
            out.append(i)
        i += 2 if argv[i].lower() in launcher.VALUE_OPTIONS else 1
    return out


class NativeGameArgvTest(unittest.TestCase):
    """tq262 (Codex d262): the one rule for the flag in a native Linux game argv: exactly one standalone,
    case-sensitive -noLoadShaderCache right after the game's program; the prefix (wrapper, runtime), the program and
    option values untouched, every other option kept in its order."""

    def test_cases(self):
        g = launcher.native_game_argv
        self.assertEqual(g([], EXE, []), [EXE, F])
        self.assertEqual(g([], EXE, ["-userpath", "/u", F, "-console", F]), [EXE, F, "-userpath", "/u", "-console"])
        # an option's value is never the flag: a folder named -noLoadShaderCache stays the folder
        self.assertEqual(g([], EXE, ["-userpath", F]), [EXE, F, "-userpath", F])
        self.assertEqual(g([], EXE, ["-USERPATH", F, F]), [EXE, F, "-USERPATH", F])
        self.assertEqual(g([], EXE, ["-gfx", "vk", "-shaderCacheDir", F, "-bngetest", F, F]),
                         [EXE, F, "-gfx", "vk", "-shaderCacheDir", F, "-bngetest", F])
        # the value of a value option is taken once: a second -userpath is the first one's value
        self.assertEqual(g([], EXE, ["-userpath", "-userpath", F]), [EXE, F, "-userpath", "-userpath"])
        # exact and standalone only: other spellings are the player's and stay
        for t in ("-noloadshadercache", "-NoLoadShaderCache", F + "=1", "x" + F, F + " ", '"' + F + '"', "--" + F[1:]):
            self.assertEqual(g([], EXE, [t]), [EXE, F, t], t)
        # -noShaderCache (no cache reads or writes) is the player's own and kept where it was
        self.assertEqual(g([], EXE, ["-a", "-noShaderCache", F, "-b"]), [EXE, F, "-a", "-noShaderCache", "-b"])
        # the wrapper's and runtime's own words are never looked at
        self.assertEqual(g(["gamemoderun", F, "/rt/_v2-entry-point", "--verb=waitforexitandrun", "--"], EXE, [F]),
                         ["gamemoderun", F, "/rt/_v2-entry-point", "--verb=waitforexitandrun", "--", EXE, F])
        # a dangling value option at the end cannot take the flag (ours comes first)
        self.assertEqual(g([], EXE, ["-userpath"]), [EXE, F, "-userpath"])

    def test_property_exactly_one_standalone(self):
        import random
        rnd = random.Random(262)
        words = [F, "-userpath", "-gfx", "-x", "/p", "-noShaderCache", "-NOLOADSHADERCACHE", "-level", "v"]
        for _ in range(2000):
            opts = [rnd.choice(words) for _ in range(rnd.randrange(0, 8))]
            got = launcher.native_game_argv(["w"], EXE, opts)
            self.assertEqual(got[:3], ["w", EXE, F])
            rest, i, kept = got[3:], 0, []
            # walking the result as the game would (a value option takes the next word): no standalone flag left
            while i < len(rest):
                self.assertNotEqual(rest[i], F, (opts, got))
                i += 2 if rest[i].lower() in launcher.VALUE_OPTIONS else 1
            # and nothing but standalone flags removed, the rest in order
            j, exp = 0, []
            while j < len(opts):
                if opts[j].lower() in launcher.VALUE_OPTIONS:
                    exp += opts[j:j + 2]
                    j += 2
                    continue
                if opts[j] != F:
                    exp.append(opts[j])
                j += 1
            self.assertEqual(rest, exp, opts)


class StartSpy:
    """Every process the launcher asks for during one start: Popen argv (the game's or anything else), Steam
    hand-offs (steam_launch's arguments), os.startfile links. alive: the first Popen's process keeps running
    (else it 'ends at once', the launcher's fallback); fail: the first Popen raises OSError."""

    def __init__(self, alive=True, fail=False):
        self.popens, self.steam, self.links, self.alive, self.fail = [], [], [], alive, fail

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
                mock.patch.object(launcher, "steam_launch", side_effect=lambda a=(): spy.steam.append(list(a))), \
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
            return launcher.start_game(False, build=build, user_dir=user_dir,
                                       steam_args=({}, list(wrapper), list(steam_opts)), launch=launch)

    def assert_flagged(self, argv, exe=EXE):
        i = argv.index(exe)         # (the wrapper's and runtime's words before it are not the game's)
        self.assertEqual(flags(argv, i + 1), [i + 1], argv)

    def test_native_routes_flag_once(self):
        cases = {
            "steam running": {},
            "own folder, Steam down": {"steam_running": False, "own": "/g/BeamNG"},
            "game mode": {"gamescope": True},
            "runtime and wrapper": {"runtime": "/rt/_v2-entry-point", "wrapper": ["gamemoderun", F]},
            "copies everywhere": {"steam_opts": [F, "-console", F], "game_args": f"{F} -bngetest car {F}"},
            "folder named like the flag": {"steam_opts": ["-userpath", F]},
        }
        for name, kw in cases.items():
            with self.subTest(name):
                spy = StartSpy()
                proc = self.start(spy, **kw)
                self.assertEqual(len(spy.popens), 1)
                self.assert_flagged(spy.popens[0])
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
                self.assertEqual(spy.popens, [])
                self.assertEqual(spy.steam, [want])
                self.assertIsNone(proc)
                self.assertFalse(launcher.started_with_shader_flag(proc))

    def test_fallback_after_a_flagged_attempt_is_unflagged(self):
        for name, spy in (("ended at once", StartSpy(alive=False)), ("could not start", StartSpy(fail=True))):
            with self.subTest(name):
                proc = self.start(spy)
                self.assertEqual(len(spy.popens), 1)
                self.assert_flagged(spy.popens[0])
                self.assertEqual(spy.steam, [[]], "Steam gets no flag from the launcher")
                self.assertIsNone(proc)
                self.assertFalse(launcher.started_with_shader_flag(proc))

    def launch(self, mode="direct", root="/g/BeamNG", exe=EXE, store="steam"):
        inst = launcher.gameinstall.Install(root, store, "steam")
        return launcher.gameinstall.Launch(inst, "native", "/u/BeamNG.drive", mode, mode, exe)

    def test_direct_mode(self):
        spy = StartSpy()
        proc = self.start(spy, launch=self.launch(), runtime="/rt/_v2-entry-point", wrapper=["mangohud"],
                          steam_opts=[F, "-console"], game_args=F)
        self.assertEqual(spy.popens, [["mangohud", "/rt/_v2-entry-point", "--verb=waitforexitandrun", "--", EXE, F,
                                       "-nosteam", "-userpath", "/u/BeamNG.drive", "-console"]])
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


class LaunchQuotingTest(unittest.TestCase):
    """tq262 step B (Codex d262 1): one tokenizer for Steam's line and BNGE_GAME_ARGS on Linux (shell quoting:
    ASSUMPTION Steam runs the line through a shell), the same words for the profile (steam_user_path) and the argv;
    Windows keeps whitespace splitting (backslashes)."""

    def test_quoted_words(self):
        self.assertEqual(launcher.split_launch_options('%command% -userpath "/a b/c" -gfx vk', posix=True),
                         ({}, [], ["-userpath", "/a b/c", "-gfx", "vk"]))
        self.assertEqual(launcher.split_launch_options('FOO="x y" gamemoderun %command%', posix=True),
                         ({"FOO": "x y"}, ["gamemoderun"], []))
        # a NAME=VALUE after the wrapper's first word is the wrapper's argument, not the game's variable (a shell)
        self.assertEqual(launcher.split_launch_options("mangohud BAR=1 %command%", posix=True),
                         ({}, ["mangohud", "BAR=1"], []))

    def test_quoted_duplicate_flag_is_one_flag(self):
        opts = launcher.split_launch_options(f'%command% "{F}" \'{F}\'', posix=True)[2]
        self.assertEqual(opts, [F, F])
        argv = launcher.native_game_argv([], EXE, opts)
        self.assertEqual(argv, [EXE, F])

    def test_unclosed_quote_splits_at_whitespace(self):
        self.assertEqual(launcher.split_launch_options('%command% -userpath "/a b', posix=True),
                         ({}, [], ["-userpath", '"/a', "b"]))
        self.assertEqual(launcher.launch_words("-x 'y", posix=True), ["-x", "'y"])

    def test_windows_keeps_backslashes(self):
        self.assertEqual(launcher.split_launch_options(r"%command% -userpath C:\Games\BeamNG", posix=False),
                         ({}, [], ["-userpath", r"C:\Games\BeamNG"]))
        self.assertEqual(launcher.launch_words(r"-userpath C:\a\b", posix=False), ["-userpath", r"C:\a\b"])

    @unittest.skipIf(os.name == "nt", "POSIX paths")
    def test_user_path_same_words_as_the_argv(self):
        with tempfile.TemporaryDirectory() as d:
            base = os.path.join(d, "My Games", "BeamNG.drive")
            os.makedirs(os.path.join(base, "current"))
            want = os.path.join(base, "current")
            self.assertEqual(launcher.steam_user_path(f'%command% -userpath "{base}"', posix=True), want)
            self.assertEqual(launcher.steam_user_path(f'-gfx vk -userpath "{base}"', posix=True), want)
            # before %command%: the wrapper's word, not the game's option
            self.assertIsNone(launcher.steam_user_path(f'-userpath "{base}" %command% -gfx vk', posix=True))
            # another option's value is never a -userpath
            self.assertIsNone(launcher.steam_user_path(f'%command% -lua -userpath "{base}"', posix=True))
            # unclosed quote: whitespace words, a folder that is not there
            self.assertIsNone(launcher.steam_user_path(f'%command% -userpath "{base}', posix=True))
            # Windows: the old rule (anywhere in the line, quoted or not)
            self.assertEqual(launcher.steam_user_path(f'-userpath "{base}" -gfx dx11', posix=False), want)

    @unittest.skipIf(os.name == "nt", "the Linux start: POSIX paths")
    def test_game_args_quoted_on_linux(self):
        spy = StartSpy()
        ShaderFlagRoutesTest().start(spy, game_args=f'-bngetest "car, damage" "{F}"')
        self.assertEqual(spy.popens[0], [EXE, F, "-userpath", "/u/BeamNG.drive", "-bngetest", "car, damage"])

    def test_summary_never_says_the_line(self):
        line = 'SECRET=hunter2 mangohud %command% -userpath "/home/x/private"'
        text = launcher.options_summary(launcher.split_launch_options(line, posix=True))
        for word in ("hunter2", "SECRET", "mangohud", "private", "-userpath"):
            self.assertNotIn(word, text)
        self.assertIn("1 variable", text)


class LocalConfigTest(unittest.TestCase):
    """tq262 step B (Codex d262 5): the active account's userdata/<id>/config/localconfig.vdf first (MostRecent "1"
    in config/loginusers.vdf, exactly one), a set empty line there honoured; bounded regular-file reads; braces that
    do not match are no config (never an exception). Never the real ~/.local/share/Steam: each test its own folder."""
    SID = "76561198000000042"
    ACCT = str(int(SID) - launcher.STEAMID64_BASE)

    def login(self, d, users):
        os.makedirs(os.path.join(d, "config"), exist_ok=True)
        body = "".join(f'\t"{sid}"\n\t{{\n\t\t"AccountName" "a{sid[-2:]}"\n\t\t"MostRecent" "{mr}"\n\t}}\n'
                       for sid, mr in users)
        with open(os.path.join(d, "config", "loginusers.vdf"), "w") as f:
            f.write('"users"\n{\n' + body + '}\n')

    def local(self, d, acct, options=None, raw=None):
        p = os.path.join(d, "userdata", acct, "config")
        os.makedirs(p, exist_ok=True)
        app = "" if options is None else f'\t\t\t\t\t"{launcher.APP_ID}"\n\t\t\t\t\t{{\n\t\t\t\t\t\t"LaunchOptions" "{options}"\n\t\t\t\t\t}}\n'
        with open(os.path.join(p, "localconfig.vdf"), "w") as f:
            f.write(raw if raw is not None else
                    '"UserLocalConfigStore"\n{\n\t"Software"\n\t{\n\t\t"Valve"\n\t\t{\n\t\t\t"Steam"\n\t\t\t{\n'
                    '\t\t\t\t"apps"\n\t\t\t\t{\n' + app + '\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n')

    def registry(self, d, line="-gfx dx11"):
        with open(os.path.join(d, "registry.vdf"), "w") as f:
            f.write(SteamLaunchOptionsTest.REGISTRY.replace("DRI_PRIME=1 gamemoderun %command% -gfx dx11", line))

    def test_active_account(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(launcher.steam_active_account(d))
            self.login(d, [(self.SID, "1"), ("76561198000000043", "0")])
            self.assertEqual(launcher.steam_active_account(d), self.ACCT)
            self.login(d, [(self.SID, "1"), ("76561198000000043", "1")])
            self.assertIsNone(launcher.steam_active_account(d), "several most recent: none")
            self.login(d, [(self.SID, "0")])
            self.assertIsNone(launcher.steam_active_account(d), "none most recent")
            self.login(d, [("123", "1")])
            self.assertIsNone(launcher.steam_active_account(d), "not a steamid64")
            with open(os.path.join(d, "config", "loginusers.vdf"), "w") as f:
                f.write('"users"\n{\n}\n}\n}')
            self.assertIsNone(launcher.steam_active_account(d), "unmatched braces")
            with open(os.path.join(d, "config", "loginusers.vdf"), "w") as f:
                f.write('"Users"\n{\n\t"' + self.SID + '"\n\t{\n\t\t"mostrecent" "1"\n\t}\n}\n')
            self.assertEqual(launcher.steam_active_account(d), self.ACCT, "keys in any case")

    def test_localconfig_first(self):
        with tempfile.TemporaryDirectory() as d:
            self.login(d, [(self.SID, "1")])
            self.local(d, self.ACCT, "mangohud %command% -console")
            self.registry(d)
            self.assertEqual(launcher.steam_launch_options([d]), "mangohud %command% -console")

    def test_explicit_empty_honoured(self):
        with tempfile.TemporaryDirectory() as d:
            self.login(d, [(self.SID, "1")])
            self.local(d, self.ACCT, "")
            self.registry(d)
            self.assertEqual(launcher.steam_launch_options([d]), "", "the player cleared it")

    def test_absent_app_falls_through(self):
        with tempfile.TemporaryDirectory() as d:
            self.login(d, [(self.SID, "1")])
            self.local(d, self.ACCT, None)
            self.registry(d)
            self.assertEqual(launcher.steam_launch_options([d]), "-gfx dx11")

    def test_other_account_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            self.login(d, [(self.SID, "0"), ("76561198000000043", "1")])
            self.local(d, self.ACCT, "-console")
            self.assertEqual(launcher.steam_launch_options([d]), None, "only the active account's file")
            self.registry(d)
            self.assertEqual(launcher.steam_launch_options([d]), "-gfx dx11")

    def test_bad_files_are_no_config(self):
        with tempfile.TemporaryDirectory() as d:
            self.login(d, [(self.SID, "1")])
            self.local(d, self.ACCT, raw='"UserLocalConfigStore"\n{\n}\n}\n')
            self.registry(d)
            self.assertEqual(launcher.steam_launch_options([d]), "-gfx dx11", "unmatched braces: skipped")
            with open(os.path.join(d, "registry.vdf"), "w") as f:
                f.write("}")
            self.assertIsNone(launcher.steam_launch_options([d]))
            p = os.path.join(d, "userdata", self.ACCT, "config", "localconfig.vdf")
            os.remove(p)
            os.mkdir(p)
            self.assertIsNone(launcher.steam_launch_options([d]), "a folder in its place")

    def test_deep_nesting_never_raises(self):
        # (own pass F: a localconfig nested deeper than Python's recursion limit, well under VDF_MAX, raised
        # RecursionError out of the tree walk and stopped the start)
        with tempfile.TemporaryDirectory() as d:
            self.login(d, [(self.SID, "1")])
            depth = 5000
            self.local(d, self.ACCT, raw='"a" {' * depth + f'"{launcher.APP_ID}" {{ "LaunchOptions" "-console" }}' +
                       "}" * depth)
            self.assertEqual(launcher.steam_launch_options([d]), "-console")

    @unittest.skipIf(os.name == "nt", "FIFOs")
    def test_fifo_and_oversize_never_read(self):
        with tempfile.TemporaryDirectory() as d:
            self.login(d, [(self.SID, "1")])
            p = os.path.join(d, "userdata", self.ACCT, "config")
            os.makedirs(p)
            os.mkfifo(os.path.join(p, "localconfig.vdf"))
            self.registry(d)
            self.assertEqual(launcher.steam_launch_options([d]), "-gfx dx11", "a FIFO: never waited on")
            os.remove(os.path.join(p, "localconfig.vdf"))
            self.local(d, self.ACCT, "-console")
            with mock.patch.object(install, "VDF_MAX", 16):
                self.assertIsNone(launcher.steam_launch_options([d]), "over the bound: none read")


def game_log(user_path, skip=True, start=True):
    """A beamng.log head as the game writes it (0.40.6, tq260 game test's beamng.1.log)."""
    return ((("  0.00023|D|logging| -- Log started - v 0.40.6.0 - x64 - build 312033 -----\n" if start else "") +
             "  0.00024|D|logging| -- buildbot 312033 on GitLab\n"
             f"  0.21020|I|engine| Virtual Filesystem: user path: {user_path}/ (Command line argument (-userpath))\n"
             "  0.58163|D|gfx| GFX Init:\n") +
            ("  0.58182|I|shaderCache| -noLoadShaderCache: skipping shader cache load, all shaders will be recompiled\n"
             if skip else "") + "  0.58186|D|fmod| FMOD API version: 2.03.14\n")


@unittest.skipIf(os.name == "nt", "the Linux start: POSIX files")
class ShaderLogWatchTest(unittest.TestCase):
    """tq262 step C (Codex d262 3): the log is positive evidence of THIS start only: a pre-spawn (dev, ino, size)
    baseline, rotation and truncation handled, complete lines only, the launcher's user folder, bounded reads of a
    regular file opened without following links or waiting on a FIFO."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.user = os.path.join(self._d.name, "BeamNG.drive", "current")
        os.makedirs(self.user)
        self.log = os.path.join(self.user, "beamng.log")

    def tearDown(self):
        self._d.cleanup()

    def write(self, text, mode="w", path=None):
        with open(path or self.log, mode) as f:
            f.write(text)

    def ok(self, base):
        return launcher.shader_flag_confirmed(self.user, base)

    def test_old_log_ignored(self):
        self.write(game_log(self.user))
        base = launcher.shader_log_baseline(self.user)
        self.assertFalse(self.ok(base), "the last start's log (even a flagged one)")
        self.write("  9.0|I|x| more\n", "a")
        self.assertFalse(self.ok(base), "the same file grown: not provably this start's")

    def test_rotation(self):
        self.write(game_log(self.user, skip=False) + "x" * 5000 + "\n")
        base = launcher.shader_log_baseline(self.user)
        os.rename(self.log, os.path.join(self.user, "beamng.1.log"))
        self.assertFalse(self.ok(base), "no log yet")
        self.write(game_log(self.user))
        self.assertTrue(self.ok(base))

    def test_truncation(self):
        self.write(game_log(self.user, skip=False) + "x" * 5000 + "\n")
        base = launcher.shader_log_baseline(self.user)
        with open(self.log, "r+") as f:
            f.truncate(0)
            f.write(game_log(self.user))
        self.assertEqual(os.stat(self.log).st_ino, base[1])
        self.assertTrue(self.ok(base), "the same file cut shorter: this start's")

    def test_no_log_before(self):
        base = launcher.shader_log_baseline(self.user)
        self.assertIsNone(base)
        self.assertFalse(self.ok(base))
        self.write(game_log(self.user))
        self.assertTrue(self.ok(base))
        self.assertFalse(launcher.shader_flag_confirmed(None, None))

    def test_missing_lines(self):
        base = None
        for name, text in (("no skip line", game_log(self.user, skip=False)),
                           ("start line not first", game_log(self.user, start=False)),
                           ("start line second", "  0.0|D|x| junk\n" + game_log(self.user)),
                           ("renamed skip line", game_log(self.user).replace("-noLoadShaderCache:", "-noLoad:")),
                           ("empty", "")):
            with self.subTest(name):
                self.write(text)
                self.assertFalse(self.ok(base))

    def test_split_line(self):
        text = game_log(self.user)
        cut = text.index("skipping shader cache load") + 10
        self.write(text[:cut])
        self.assertFalse(self.ok(None), "half a line is not the line")
        self.write(text[cut:], "a")
        self.assertTrue(self.ok(None))
        self.write(text.replace(f"{self.user}/ (", f"{self.user}"), "w")
        self.assertFalse(self.ok(None), "a user path line without its end")

    def test_user_path(self):
        self.write(game_log(os.path.join(self._d.name, "other", "current")))
        self.assertFalse(self.ok(None), "another user folder")
        link = os.path.join(self._d.name, "link")
        os.symlink(os.path.dirname(self.user), link)
        self.write(game_log(os.path.join(link, "current")))
        self.assertTrue(self.ok(None), "the same folder through a link (realpath)")
        odd = os.path.join(self._d.name, "a (b)", "current")
        os.makedirs(odd)
        with open(os.path.join(odd, "beamng.log"), "w") as f:
            f.write(game_log(odd))
        self.assertTrue(launcher.shader_flag_confirmed(odd, None), "a folder name with ' (' in it")

    def test_fifo_and_link_log(self):
        os.mkfifo(self.log)
        done = []
        t = launcher.threading.Thread(target=lambda: done.append(self.ok(None)), daemon=True)
        t.start()
        t.join(5)
        if t.is_alive():
            os.close(os.open(self.log, os.O_WRONLY | os.O_NONBLOCK))
            self.fail("waited on a FIFO")
        self.assertEqual(done, [False])
        os.remove(self.log)
        real = os.path.join(self._d.name, "real.log")
        self.write(game_log(self.user), path=real)
        os.symlink(real, self.log)
        self.assertFalse(self.ok(None), "a link: never followed")
        os.remove(self.log)
        os.mkdir(self.log)
        self.assertFalse(self.ok(None), "a folder")

    def test_byte_bound(self):
        self.write(game_log(self.user, skip=False) + ("  1.0|I|filler| " + "x" * 100 + "\n") * 4000 +
                   "  9.0|I|shaderCache| -noLoadShaderCache: skipping shader cache load\n")
        real, taken = os.read, []

        def spy(fd, n):
            b = real(fd, n)
            taken.append(len(b))
            return b
        with mock.patch.object(launcher.os, "read", spy):
            self.assertFalse(launcher.shader_flag_confirmed(self.user, None, limit=64 << 10))
        self.assertLessEqual(sum(taken), 64 << 10)
        self.assertTrue(launcher.shader_flag_confirmed(self.user, None, limit=1 << 20))

    def test_unchanged_log_read_once(self):
        # (own pass F: the watcher read the same unconfirming head every second for 120 s; now a look whose lstat
        # (device, inode, size, mtime) is the last look's reads nothing)
        self.write(game_log(self.user, skip=False))
        real, heads = launcher._log_head, []

        def head(path, limit):
            heads.append(path)
            return real(path, limit)
        got = []
        with mock.patch.object(launcher, "_log_head", head):
            launcher.watch_shader_flag(self.user, None, deadline_s=0.3, poll_s=0.01, report=got.append).join(5)
        self.assertEqual(len(heads), 1, "the same file unchanged: read once")
        self.assertEqual(got, ["flag passed; the game's log did not confirm the cache bypass (cache freshness unknown)"])
        heads.clear()
        got.clear()
        with mock.patch.object(launcher, "_log_head", head):
            t = launcher.watch_shader_flag(self.user, None, deadline_s=5, poll_s=0.01, report=got.append)
            time.sleep(0.1)
            self.write(game_log(self.user))      # (rewritten: another size, read again and confirmed)
            t.join(5)
        self.assertEqual(got, ["the game's log says it skipped loading its shader cache (this start)"])
        self.assertGreaterEqual(len(heads), 2)

    def test_watcher_rows(self):
        got = []
        launcher.watch_shader_flag(self.user, None, deadline_s=0, poll_s=0, report=got.append).join(5)
        self.assertEqual(got, ["flag passed; the game's log did not confirm the cache bypass (cache freshness unknown)"])
        got.clear()
        self.write(game_log(self.user))
        launcher.watch_shader_flag(self.user, None, deadline_s=5, poll_s=0.01, report=got.append).join(5)
        self.assertEqual(got, ["the game's log says it skipped loading its shader cache (this start)"])
        got.clear()
        base = launcher.shader_log_baseline(self.user)
        t = launcher.watch_shader_flag(self.user, base, deadline_s=5, poll_s=0.01, report=got.append)
        time.sleep(0.05)
        os.rename(self.log, os.path.join(self.user, "beamng.1.log"))
        self.write(game_log(self.user))
        t.join(5)
        self.assertEqual(got, ["the game's log says it skipped loading its shader cache (this start)"])
        self.assertTrue(t.daemon)
