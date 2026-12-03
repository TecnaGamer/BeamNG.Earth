"""Bounded launcher lifecycle tests; no game launch or live process termination."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import launcher
import bmplaunch


class Clock:
    now = 0.0

    def sleep(self, seconds):
        self.now += seconds
        if self.now > 1000:
            raise AssertionError("unbounded launcher wait")


class GameLifecycleTest(unittest.TestCase):
    def follow(self, windows=True, alive=None, dialog=None, server_exit=None, proc=None):
        clock = Clock()
        server = mock.Mock()
        server.poll.side_effect = lambda: 1 if server_exit is not None and clock.now >= server_exit else None
        with mock.patch.object(launcher, "IS_WIN", windows), \
                mock.patch.object(launcher.time, "monotonic", side_effect=lambda: clock.now), \
                mock.patch.object(launcher.time, "sleep", side_effect=clock.sleep), \
                mock.patch.object(launcher, "game_alive", side_effect=lambda: bool(alive and alive(clock.now))), \
                mock.patch.object(launcher, "game_launcher_running", side_effect=lambda: bool(dialog and dialog(clock.now))), \
                mock.patch.object(launcher, "say"):
            result = launcher.wait_for_game(proc, server)
        return result, clock.now

    def test_windows_closes_promptly_after_game_exit(self):
        result, elapsed = self.follow(alive=lambda t: t < 1)
        self.assertTrue(result)
        self.assertEqual(elapsed, 1 + launcher.WINDOWS_GAME_GONE_S)

    def test_linux_preserves_restart_grace(self):
        result, elapsed = self.follow(windows=False, alive=lambda t: t < 3 or 9 <= t < 12)
        self.assertTrue(result)
        self.assertGreaterEqual(elapsed, 12 + launcher.GAME_GONE_S)

    def test_slow_steam_start_keeps_the_server_waiting(self):
        # (no game yet after GAME_START_S: said once, and the server keeps waiting for it, 2026-10-24)
        for windows in (True, False):
            with self.subTest(windows=windows):
                result, elapsed = self.follow(windows=windows, alive=lambda t: 400 <= t < 405)
                self.assertTrue(result)
                self.assertGreaterEqual(elapsed, 405)

    def test_cancelled_launch_dialog_stops_services(self):
        result, elapsed = self.follow(dialog=lambda t: t < 5)
        self.assertFalse(result)
        self.assertEqual(elapsed, 5 + launcher.WINDOWS_GAME_GONE_S)

    def test_open_dialog_may_outlive_startup_budget(self):
        result, elapsed = self.follow(dialog=lambda t: t < 210, alive=lambda t: 210 <= t < 215)
        self.assertTrue(result)
        self.assertEqual(elapsed, 215 + launcher.WINDOWS_GAME_GONE_S)

    def test_server_exit_interrupts_startup_and_active_game_wait(self):
        for alive in (None, lambda t: True):
            with self.subTest(alive=bool(alive)):
                result, elapsed = self.follow(alive=alive, server_exit=2)
                self.assertFalse(result)
                self.assertEqual(elapsed, 2)

    def test_lingering_windows_bootstrap_does_not_extend_actual_game_lifetime(self):
        proc = mock.Mock()
        proc.poll.return_value = None
        result, elapsed = self.follow(alive=lambda t: t < 1, proc=proc)
        self.assertTrue(result)
        self.assertEqual(elapsed, 1 + launcher.WINDOWS_GAME_GONE_S)
        proc.wait.assert_not_called()


class GroundSourceEnvTest(unittest.TestCase):
    """The settings page's Ground into the server's environment (launcher.ground_source_env): the photos' variable,
    nothing for the default, a variable set by hand kept; an unreadable settings file says the state in force."""

    def env_after(self, settings, env, fail=False):
        import experimental
        said = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(launcher, "say", said.append):
            os.makedirs(os.path.join(d, "settings"))
            with open(os.path.join(d, "settings", "beamngEarth.json"), "w", encoding="utf-8") as f:
                json.dump(settings, f)
            with mock.patch.object(experimental, "read_settings", side_effect=OSError("locked")) if fail \
                    else mock.patch.object(experimental, "read_settings", experimental.read_settings):
                launcher.ground_source_env(d, env)
        return env, said

    def test_ground_source(self):
        launcher.experimental_env(None, {})         # (the server folder on the path)
        self.assertEqual(self.env_after({"version": 4, "groundSource": "photos"}, {})[0], {"BNE_GEN_GROUND": "off"})
        self.assertEqual(self.env_after({"version": 4, "groundSource": "generated"}, {})[0], {})
        self.assertEqual(self.env_after({"version": 3, "groundSource": "photos"}, {})[0], {}, "older file: generated")
        self.assertEqual(self.env_after({"version": 4, "groundSource": "photos"}, {"BNE_GEN_GROUND": "on"})[0],
                         {"BNE_GEN_GROUND": "on"}, "set by hand: kept")
        _env, said = self.env_after({}, {"BNE_GEN_GROUND": "off"}, fail=True)
        self.assertIn("aerial photos", said[-1], "the state in force, not the default's")
        _env, said = self.env_after({}, {}, fail=True)
        self.assertTrue(said[-1].endswith("generated."))


class WindowsGameHelpersTest(unittest.TestCase):
    def query(self, entries, pids=(10, 11), exception=None):
        result = mock.Mock(returncode=0, stdout=json.dumps(entries).encode())
        with mock.patch.object(launcher.subprocess, "run", return_value=result, side_effect=exception) as run:
            got = launcher.windows_game_main_pids(list(pids))
        self.assertLessEqual(run.call_args.kwargs["timeout"], 3)
        return got

    def test_filters_only_explicit_cef_helpers(self):
        rows = [{"ProcessId": 10, "CommandLine": '"C:\\Game\\BeamNG.drive.x64.exe" -gfx d3d12'},
                {"ProcessId": 11, "CommandLine": 'BeamNG.drive.x64.exe --type=renderer'}]
        self.assertEqual(self.query(rows), [10])
        self.assertEqual(self.query(rows[1], pids=(11,)), [])

    def test_missing_command_line_or_failed_query_retains_candidates(self):
        self.assertEqual(self.query([{"ProcessId": 10, "CommandLine": None}]), [10, 11])
        self.assertEqual(self.query(None), [10, 11])
        self.assertEqual(self.query(None, exception=subprocess.TimeoutExpired("powershell", 3)), [10, 11])


class ServerReadinessTest(unittest.TestCase):
    def test_windows_server_gets_time_to_flush_before_forced_stop(self):
        with mock.patch.object(launcher, "IS_WIN", True), mock.patch.object(launcher, "row"), \
                mock.patch.object(launcher._srvrestart(), "request_stop", return_value=True) as stop, \
                mock.patch.object(launcher.subprocess, "run") as taskkill:
            proc = mock.Mock(pid=1234)
            proc.poll.return_value = None
            launcher.stop_server(proc)
            stop.assert_called_once_with(1234)
            proc.wait.assert_called_once_with(15)
            taskkill.assert_not_called()

            proc.wait.side_effect = [subprocess.TimeoutExpired("earthd", 15), 0]
            launcher.stop_server(proc)
            taskkill.assert_called_once_with(["taskkill", "/T", "/F", "/PID", "1234"],
                                            capture_output=True, timeout=10)

    def test_os_selected_port_accepts_only_a_valid_bound_port(self):
        import tempfile
        proc = mock.Mock()
        proc.poll.return_value = None
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "server.log")
            path.write_text("earthd listening on 127.0.0.1:49123 session fixture\n")
            self.assertTrue(launcher.wait_server_ready(proc, path, port=0, timeout=1))

    def test_waits_for_listener_and_fails_when_child_exits(self):
        for dies in (False, True):
            clock = Clock()
            proc = mock.Mock()
            proc.poll.side_effect = lambda: 2 if dies and clock.now >= 0.5 else None
            with tempfile.TemporaryDirectory() as folder:
                log = Path(folder) / "server.log"
                log.write_text("starting\n")
                def advance(seconds):
                    clock.sleep(seconds)
                    if clock.now >= 1:
                        with log.open("a") as f:
                            f.write("earthd listening on 127.0.0.1:47699 session test -> cache\n")
                with mock.patch.object(launcher.time, "monotonic", side_effect=lambda: clock.now), \
                        mock.patch.object(launcher.time, "sleep", side_effect=advance), \
                        mock.patch.object(launcher, "server_port_busy") as probe:
                    self.assertEqual(launcher.wait_server_ready(proc, log, 47699, timeout=2), not dies)
                    probe.assert_not_called()
            self.assertLessEqual(clock.now, 1)

    def test_missing_or_wrong_port_marker_times_out(self):
        for contents in (None, "starting\n", "earthd listening on 127.0.0.1:476130 session wrong\n"):
            clock = Clock()
            proc = mock.Mock()
            proc.poll.return_value = None
            with tempfile.TemporaryDirectory() as folder:
                log = Path(folder) / "server.log"
                if contents is not None:
                    log.write_text(contents)
                with mock.patch.object(launcher.time, "monotonic", side_effect=lambda: clock.now), \
                        mock.patch.object(launcher.time, "sleep", side_effect=clock.sleep), \
                        mock.patch.object(launcher, "server_port_busy") as probe:
                    self.assertFalse(launcher.wait_server_ready(proc, log, timeout=1))
                    probe.assert_not_called()
            self.assertEqual(clock.now, 1)

    def test_marker_at_end_of_large_log_and_dead_child(self):
        proc = mock.Mock()
        proc.poll.return_value = None
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "server.log"
            log.write_bytes(b"startup data\n" * 200000 + b"earthd listening on 127.0.0.1:47613 session ready\n")
            real_open = open
            reads = []
            def tracked_open(*args, **kwargs):
                stream = real_open(*args, **kwargs)
                original_read = stream.read
                def read(size=-1):
                    reads.append(size)
                    return original_read(size)
                stream.read = read
                return stream
            with mock.patch("builtins.open", side_effect=tracked_open):
                self.assertTrue(launcher.wait_server_ready(proc, log, timeout=1))
            self.assertEqual(reads, [65536])
            proc.poll.return_value = 1
            self.assertFalse(launcher.wait_server_ready(proc, log, timeout=1))

    def test_new_child_truncates_old_marker_before_waiting(self):
        clock = Clock()
        proc = mock.Mock()
        proc.poll.return_value = None
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "server.log"
            log.write_text("earthd listening on 127.0.0.1:47613 session old\n")
            with mock.patch.object(launcher.subprocess, "Popen", return_value=proc), \
                    mock.patch.object(launcher.threading, "Thread"):
                launcher.start_server("game-user", [], str(log))
            self.assertEqual(log.read_bytes(), b"")
            with mock.patch.object(launcher.time, "monotonic", side_effect=lambda: clock.now), \
                    mock.patch.object(launcher.time, "sleep", side_effect=clock.sleep):
                self.assertFalse(launcher.wait_server_ready(proc, log, timeout=1))
        self.assertEqual(clock.now, 1)

    def test_ground_grid_reaches_the_server(self):
        # the settings page's ground grid (the Low / Medium presets: 2 m, GitHub #943) as BNGE_GROUND_SQUARE
        for grid, want in (("2", "2"), ("1", None), (None, None)):
            with self.subTest(grid=grid), tempfile.TemporaryDirectory() as folder:
                os.makedirs(os.path.join(folder, "settings"))
                with open(os.path.join(folder, "settings", "beamngEarth.json"), "w") as f:
                    json.dump({} if grid is None else {"groundGrid": grid}, f)
                proc = mock.Mock()
                with mock.patch.object(launcher.subprocess, "Popen", return_value=proc) as popen, \
                        mock.patch.object(launcher.threading, "Thread"), \
                        mock.patch.dict(launcher.os.environ, {}, clear=False) as env:
                    env.pop("BNGE_GROUND_SQUARE", None)
                    launcher.start_server(folder, [], os.path.join(folder, "server.log"))
                self.assertEqual(popen.call_args.kwargs["env"].get("BNGE_GROUND_SQUARE"), want)


class BeammpStartupTest(unittest.TestCase):
    def run_startup(self, ready=True, failure=None, timeout=30):
        proc = mock.Mock()
        args = argparse.Namespace(no_beammp=False, beammp_wait=timeout)
        with ExitStack() as stack:
            for owner, name, value in ((launcher, "IS_WIN", True),):
                stack.enter_context(mock.patch.object(owner, name, value))
            for owner, name, value in ((launcher, "under_wine", False), (launcher, "data_dir", "test-data"),
                                       (launcher.apppaths, "saved_game_dir", None), (bmplaunch, "running", False),
                                       (bmplaunch, "on_launch", True), (bmplaunch, "find", "test/BeamMP-Launcher.exe"),
                                       (bmplaunch, "start", proc)):
                stack.enter_context(mock.patch.object(owner, name, return_value=value))
            wait = stack.enter_context(mock.patch.object(bmplaunch, "wait_ready", return_value=ready, side_effect=failure))
            stop = stack.enter_context(mock.patch.object(bmplaunch, "stop"))
            stack.enter_context(mock.patch.object(launcher, "row"))
            if failure:
                with self.assertRaises(type(failure)):
                    launcher.beammp_up("game-user", "native", args)
            else:
                self.assertIsNone(launcher.beammp_up("game-user", "native", args))
            wait.assert_called_once_with(proc, timeout=timeout)
            stop.assert_called_once_with(proc)

    def test_timeout_falls_back_and_stops_only_owned_process(self):
        self.run_startup(ready=False, timeout=7)

    def test_interrupted_or_failed_wait_cleans_up_owned_process(self):
        for failure in (KeyboardInterrupt(), OSError("readiness failed")):
            with self.subTest(failure=type(failure).__name__):
                self.run_startup(failure=failure)

    def test_wait_setting_is_finite_and_bounded(self):
        for bad in ("0", "-1", "nan", "inf", "601", "bad"):
            with self.assertRaises(argparse.ArgumentTypeError):
                launcher.beammp_wait_seconds(bad)
        self.assertEqual(launcher.beammp_wait_seconds("12.5"), 12.5)



class KeepPreviousLogTest(unittest.TestCase):
    """GitHub #687: the next start overwrote a crashed session's server.log."""

    def test_rotates_two(self):
        import importlib
        import os
        import tempfile
        launcher = importlib.import_module("launcher")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "server.log")
            for run in ("a", "b", "c"):
                launcher.keep_previous_log(p)
                with open(p, "w") as f:
                    f.write(run)
            got = {n: open(os.path.join(d, n)).read() for n in os.listdir(d)}
            self.assertEqual(got, {"server.log": "c", "server.log.1": "b", "server.log.2": "a"})

    def test_empty_log_not_kept(self):
        import importlib
        import os
        import tempfile
        launcher = importlib.import_module("launcher")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "server.log")
            open(p, "w").close()
            launcher.keep_previous_log(p)
            self.assertEqual(os.listdir(d), ["server.log"])


    def test_stale_level_flag_cleared(self):
        # (a game killed on our map leaves the engine patches' flag behind; a fresh start removes it)
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "temp"))
            flag = os.path.join(d, "temp", "beamngearth_gcpatch_on")
            open(flag, "w").write("1")
            launcher.clear_level_flag(d)
            self.assertFalse(os.path.exists(flag))
            launcher.clear_level_flag(d)      # (none there: quiet)
            launcher.clear_level_flag(None)


class MemoryNoticeTest(unittest.TestCase):
    """The start's low-memory notice (8 GB / 4 GB machines: server/budget.py memory_notice): set apart, wrapped,
    never stopping the start; nothing on a machine with enough."""

    def lines(self, notice=None, gb=None):
        out = []
        env = {"BNGE_TOTAL_GB": str(gb)} if gb is not None else {}
        with mock.patch.object(launcher, "_out", side_effect=out.append), mock.patch.dict(os.environ, env):
            shown = launcher.memory_notice(notice)
        return shown, out

    def test_emergency(self):
        shown, out = self.lines(gb=4.1)
        self.assertTrue(shown)
        self.assertIn("Not enough memory:", "\n".join(out))
        self.assertTrue(all(len(line) <= 80 for line in out), out)

    def test_lean(self):
        shown, out = self.lines(gb=8.3)
        self.assertTrue(shown)
        self.assertIn("Low memory:", "\n".join(out))

    def test_enough(self):
        self.assertEqual(self.lines(gb=32.0), (False, []))

    def test_given(self):
        shown, out = self.lines(("Head", "text " * 40))
        self.assertTrue(shown and out[2] == "  Head:")


if __name__ == "__main__":
    unittest.main()


class FakeSteamLog:
    """SteamLog stand-in: lines that appear at given times (clock.now)."""

    def __init__(self, clock, timed):
        self.clock, self.timed = clock, sorted(timed)

    def read(self):
        out = [line for t, line in self.timed if t <= self.clock.now]
        self.timed = [(t, line) for t, line in self.timed if t > self.clock.now]
        return out


def steam_line(text):
    return "[2026-11-12 16:34:25] GameAction [AppID 284160, ActionID 3] : " + text


class SteamHandoffTest(unittest.TestCase):
    """The Windows start through Steam is watched (a player's dev 401 start stopped at "starting through Steam" with no
    game, four times, Discord 2026-11-12): Steam silent -> asked again -> the game started directly; Steam working on the
    start -> never overtaken."""

    def handoff(self, alive_at=None, lines=(), steam_up=True, direct_proc="proc"):
        clock = Clock()
        calls, said = [], []
        result = launcher.steam_handoff(
            ask=lambda: calls.append(("ask", clock.now)), retry=lambda: calls.append(("retry", clock.now)),
            direct=lambda: calls.append(("direct", clock.now)) or direct_proc,
            alive=lambda: alive_at is not None and clock.now >= alive_at,
            steam_log=FakeSteamLog(clock, lines), steam_up=lambda: steam_up,
            clock=lambda: clock.now, sleep=clock.sleep, report=said.append)
        return result, calls, said, clock.now

    def test_game_appears(self):
        (how, proc), calls, said, _ = self.handoff(alive_at=4)
        self.assertEqual((how, proc), ("started", None))
        self.assertEqual([c[0] for c in calls], ["ask"])
        self.assertEqual(said, [])

    def test_silent_steam_is_asked_again_then_the_game_starts_directly(self):
        with mock.patch.object(launcher, "say"):
            (how, proc), calls, said, now = self.handoff()
        self.assertEqual((how, proc), ("direct", "proc"))
        self.assertEqual([c[0] for c in calls], ["ask", "retry", "direct"])
        self.assertAlmostEqual(calls[1][1], launcher.STEAM_RETRY_S, delta=0.6)
        self.assertAlmostEqual(calls[2][1], launcher.STEAM_DIRECT_S, delta=0.6)
        self.assertTrue(any("directly" in s for s in said))

    def test_the_retry_works(self):
        (how, _), calls, _, _ = self.handoff(alive_at=launcher.STEAM_RETRY_S + 3)
        self.assertEqual(how, "started")
        self.assertEqual([c[0] for c in calls], ["ask", "retry"])

    def test_steam_starting_itself_gets_longer(self):
        with mock.patch.object(launcher, "say"):
            (how, _), calls, _, _ = self.handoff(steam_up=False)
        self.assertEqual(how, "direct")
        self.assertGreaterEqual(calls[1][1], launcher.STEAM_RETRY_S + launcher.STEAM_COLD_S - 0.6)

    def test_steam_working_on_it_is_not_overtaken(self):
        lines = [(1, steam_line('LaunchApp changed task to SynchronizingCloud with ""')),
                 (2, steam_line('LaunchApp waiting for user response to ShowEula ""'))]
        (how, proc), calls, said, now = self.handoff(lines=lines)
        self.assertEqual((how, proc), ("steam", None))
        self.assertEqual([c[0] for c in calls], ["ask"])
        self.assertTrue(any("Steam's window (ShowEula)" in s for s in said))
        self.assertLess(now, launcher.STEAM_RETRY_S)

    def test_quick_answers_are_not_said(self):
        lines = [(1, steam_line('LaunchApp waiting for user response to CreatingProcess ""')),
                 (1, steam_line('LaunchApp continues with user response "CreatingProcess"')),
                 (2, "[2026-11-12 16:34:26] Game process added : AppID 284160 \"C:\\BeamNG.drive.exe\", ProcID 1")]
        (how, _), calls, said, _ = self.handoff(lines=lines)
        self.assertEqual(how, "started")
        self.assertEqual(said, [])

    def test_no_game_folder(self):
        with mock.patch.object(launcher, "say"):
            (how, proc), _, _, _ = self.handoff(direct_proc=None)
        self.assertEqual((how, proc), ("none", None))

    def test_news_and_words(self):
        news = launcher.steam_news([
            '[2026-11-12 00:22:00] ExecuteSteamURL: "steam://rungameid/284160"',
            steam_line('LaunchApp changed task to UpdatingApp with ""'),
            '[2026-11-12 00:22:01] Game process added : AppID 284160 "x", ProcID 8228, IP 0.0.0.0:0',
            '[2026-11-12 00:22:01] GameAction [AppID 999, ActionID 1] : LaunchApp changed task to Completed with ""'])
        self.assertEqual([k for k, _ in news], ["asked", "step", "started"])
        self.assertIn("updating", launcher.steam_step_text(news[1][1]))
        self.assertIsNone(launcher.steam_step_text('LaunchApp changed task to Completed with ""'))

    def test_steam_log_reads_only_new_complete_lines(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "console_log.txt")
            Path(path).write_bytes(b"old line\n")
            log = launcher.SteamLog(path)
            with open(path, "ab") as f:
                f.write(b"new one\nhalf")
            self.assertEqual(log.read(), ["new one"])
            with open(path, "ab") as f:
                f.write(b" done\n")
            self.assertEqual(log.read(), ["half done"])
            self.assertEqual(launcher.SteamLog(None).read(), [])


class WindowsListeningTest(unittest.TestCase):
    def table(self, ports):
        import socket
        import struct
        rows = b"".join(struct.pack("<6I", 2, 0x0100007F, socket.htons(p), 0, 0, 1234) for p in ports)
        return struct.pack("<I", len(ports)) + rows

    def test_port_in_the_table(self):
        self.assertTrue(bmplaunch.windows_listening(47613, table=self.table([135, 47613])))
        self.assertFalse(bmplaunch.windows_listening(4444, table=self.table([135, 47613])))
        self.assertFalse(bmplaunch.windows_listening(4444, table=self.table([])))
        self.assertIsNone(bmplaunch.windows_listening(4444, table=b"\x05\x00\x00\x00"))

    def test_not_windows_asks_by_connecting(self):
        self.assertIsNone(bmplaunch.windows_listening(4444) if not bmplaunch.IS_WIN else None)
        with mock.patch.object(bmplaunch.socket, "create_connection", side_effect=OSError):
            self.assertFalse(bmplaunch.listening(4444))


class StartOrderTest(unittest.TestCase):
    """The game starts before the world server is waited for (a ten-second Windows start, Discord 2026-11-12); BeamMP
    before the game; a game already running waits for the server first."""

    def run_launcher(self, running=False, server_ok=True, game_first=True, watched=False):
        order = []
        args = argparse.Namespace(user_dir="/u", build="native", keep_mod=True, game_dir=None, no_game=False, extra=[],
                                  cache_dir=None, clear_cache=False, no_gcpatch=True, gfx="", gpu="off",
                                  no_update_check=True, no_beammp=False)
        server = mock.Mock()
        server.poll.return_value = None
        with ExitStack() as st:
            p = lambda name, **kw: st.enter_context(mock.patch.object(launcher, name, **kw))
            p("IS_WIN", new=False)
            p("GAME_FIRST", new=game_first)
            for name in ("title", "support_notice", "memory_notice", "row", "say", "watch_game_log",
                         "clear_level_flag", "problem"):
                p(name)
            p("update_at_start", return_value=False)
            p("under_wine", return_value=False)
            p("steam_compat_tool", return_value=None)
            p("steam_launch_options", return_value="")
            p("gpu_plan", return_value=({}, None))
            p("game_still_running", return_value=running)
            p("linux_game_exe", return_value="/g/BinLinux/BeamNG.drive.x64")
            p("resolve_launch", return_value=None)      # (gameinstall: tests/test_gameinstall.py)
            p("cache_dir_arg", return_value=None)
            p("server_port_busy", return_value=False)
            p("data_dir", return_value="/d")
            p("start_server", side_effect=lambda *a, **k: order.append("server spawned") or server)
            p("wait_server_ready", side_effect=lambda *a, **k: order.append("server waited") or server_ok)
            p("beammp_up", side_effect=lambda *a, **k: order.append("beammp") or None)
            def start_game(*a, meanwhile=None, **k):
                order.append("game")
                if watched and meanwhile:       # (the start watched: the server followed meanwhile, once)
                    meanwhile()
                    order.append("watching")
            p("start_game", side_effect=start_game)
            p("wait_for_game", side_effect=lambda *a, **k: order.append("follow") or True)
            p("stop_server")
            st.enter_context(mock.patch("install.clear_reload_files"))
            st.enter_context(mock.patch("install.reload_running_game", return_value=True))
            if server_ok:
                launcher.run(args)
            else:
                with self.assertRaises(SystemExit):
                    launcher.run(args)
        return order

    def test_game_first(self):
        self.assertEqual(self.run_launcher(), ["server spawned", "beammp", "game", "server waited", "follow"])

    def test_server_followed_while_the_start_is_watched(self):
        self.assertEqual(self.run_launcher(watched=True),
                         ["server spawned", "beammp", "game", "server waited", "watching", "follow"])

    def test_off_waits_for_the_server_first(self):
        self.assertEqual(self.run_launcher(game_first=False),
                         ["server spawned", "server waited", "beammp", "game", "follow"])

    def test_game_already_running(self):
        self.assertEqual(self.run_launcher(running=True), ["server spawned", "server waited", "beammp", "follow"])

    def test_server_failing_after_the_game_started(self):
        self.assertEqual(self.run_launcher(server_ok=False), ["server spawned", "beammp", "game", "server waited"])


def _skypatch_tests():
    """test_skypatch's FileCallSpy, snapshot and under (one copy of the spy: the same rules as the skypatch tests)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_t262_skypatch", Path(__file__).with_name("test_skypatch.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


EXE262 = "/g/BeamNG/BinLinux/BeamNG.drive.x64"
F262 = "-noLoadShaderCache"
STEAM262 = "/usr/bin/steam"


@unittest.skipUnless(os.path.isdir("/proc/self/fd"), "resolves descriptors through /proc (Linux)")
class RunShaderFlagTest(unittest.TestCase):
    """tq262 step D (Codex d262 'Before approval' 1, 2): the real run() and start_game on every branch: each game argv
    the launcher spawns carries -noLoadShaderCache exactly once; the row says what the launcher did (it passed the
    flag; no claim about the cache) or the static hint saying who started the game (cache freshness unknown); nothing
    at all is opened, created, written, renamed or removed under the user folder's temp/shaders (every file call
    spied, the tree compared). The shader feature has no reader of the game's log after the spawn (r262 cut 3 deleted its
    watcher); dev's mods-off watcher (watch_game_log) still opens the log after the spawn: it is mocked here, and
    test_mods_off_watcher_kept says it is still started (Codex r262b P3: the old wording claimed no open at all)."""

    def setUp(self):
        self.sp = _skypatch_tests()
        self._d = tempfile.TemporaryDirectory()
        self.user = os.path.join(self._d.name, "BeamNG.drive", "current")
        self.shaders = os.path.join(self.user, "temp", "shaders")
        os.makedirs(self.shaders)
        for n in ("shaders.vk.db", "pipelinecache.vk.db", "shaders.d3d12.db"):
            with open(os.path.join(self.shaders, n), "w") as f:
                f.write("old")
        with open(os.path.join(self.user, "beamng.log"), "w") as f:
            f.write("  0.1|D|logging| -- Log started (the last start)\n")

    def tearDown(self):
        self._d.cleanup()

    def run_launcher(self, keep_mod=False, no_game=False, running=False, update=False, steam_running=True,
                     alive=True, fail=False, sky="patched", options="%command% -noLoadShaderCache -console",
                     user_arg=True, roots=None, start=None):
        """One real run(); roots: Steam roots for the REAL steam_launch_options (else options is its answer). Steam
        hand-offs are seen at the real Popen boundary (steam_launch not mocked: `steam -applaunch 284160 ...`).
        self.raised: an OSError run() let through (r12: a native spawn's own error stops the start, never Steam)."""
        popens, steam, rows, holder = [], [], [], {}

        def popen(argv, **kw):
            popens.append(list(argv))
            holder.setdefault("opens_before_spawn", len(holder["spy"].opens))
            if fail and len(popens) == 1:
                raise OSError(2, "No such file")
            up = alive and len(popens) == 1
            return mock.Mock(spec=["poll", "returncode", "pid"], poll=lambda: None if up else 1, returncode=1, pid=7)

        args = argparse.Namespace(user_dir=self.user if user_arg else None, build="native", keep_mod=keep_mod, game_dir=None,
                                  no_game=no_game, extra=[], cache_dir=None, clear_cache=False, no_gcpatch=True,
                                  gfx="", gpu="off", no_update_check=True, no_beammp=True)
        server = mock.Mock()
        server.poll.return_value = None
        before = self.sp.snapshot(self.shaders)
        self.mocked = {}
        with ExitStack() as st:
            p = lambda name, **kw: st.enter_context(mock.patch.object(launcher, name, **kw))
            p("IS_WIN", new=False)
            for name in ("title", "support_notice", "memory_notice", "say", "watch_game_log", "problem",
                         "watch_patch_status"):
                self.mocked[name] = p(name)
            p("row", side_effect=lambda label, value: rows.append((label, value)))
            p("overture_pick", return_value=None)
            p("telemetry_on", return_value=False)
            p("update_at_start", return_value=update)
            p("under_wine", return_value=False)
            p("steam_compat_tool", return_value=None)
            p("linux_build", return_value=("native", self.user))
            if roots is None:
                p("steam_launch_options", **({"side_effect": options} if callable(options) else
                                             {"return_value": options}))
            else:
                st.enter_context(mock.patch("install._steam_roots", return_value=list(roots)))
            p("gpu_plan", return_value=({}, None))
            p("game_still_running", return_value=running)
            p("resolve_launch", return_value=None)
            p("sky_game_dir", return_value=None)
            p("linux_game_exe", return_value=EXE262)
            p("sandboxed_game", return_value=False)
            p("steam_running", return_value=steam_running)
            p("steam_runtime", return_value=None)
            p("under_gamescope", return_value=False)
            p("gcpatch_lib", return_value=None)
            p("DIRECT_FAIL_S", new=0.01)
            if start is not None:        # (a start_game stand-in: a route this harness cannot reach, e.g. Windows)
                p("start_game", new=start)
            st.enter_context(mock.patch.object(launcher.shutil, "which",
                                               side_effect=lambda n, *a, **k: STEAM262 if n == "steam" else None))
            p("cache_dir_arg", return_value=None)
            p("server_port_busy", return_value=False)
            p("data_dir", return_value=self._d.name)
            self.start_server = p("start_server", return_value=server)
            p("wait_server_ready", return_value=True)
            p("beammp_up", return_value=None)
            p("wait_for_game", return_value=True)
            p("stop_server")
            st.enter_context(mock.patch.object(launcher.RestartingServer, "wait", create=True))
            st.enter_context(mock.patch.object(launcher.time, "sleep"))
            st.enter_context(mock.patch.object(launcher.subprocess, "Popen", popen))
            st.enter_context(mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=None))
            st.enter_context(mock.patch.dict(os.environ, {"BNGE_GAME_ARGS": "", "BNGE_GAME_WRAPPER": ""}))
            st.enter_context(mock.patch("install.clear_reload_files"))
            self.install_mod = st.enter_context(mock.patch("install.install_mod", return_value="current"))
            st.enter_context(mock.patch("install.reload_running_game", return_value=True))
            st.enter_context(mock.patch("skypatch.apply", return_value=sky))
            looked = []         # (listing and stat calls too: "never looks at temp/shaders", not only "never writes")
            for name in ("stat", "lstat", "scandir", "listdir", "access"):
                real = getattr(os, name)

                def look(path=".", *a, _real=real, **k):
                    if isinstance(path, (str, bytes, os.PathLike)):
                        looked.append(os.path.abspath(os.fsdecode(path)))
                    return _real(path, *a, **k)
                st.enter_context(mock.patch.object(os, name, look))
            spy = holder["spy"] = st.enter_context(self.sp.FileCallSpy())
            self.raised = None
            try:
                launcher.run(args)
            except OSError as e:
                self.raised = e
        self.assertEqual([x for x in looked if self.sp.under(x, self.shaders)], [])
        log = os.path.join(self.user, "beamng.log")
        # (before the start the diagnostics row reads the last log for its renderer (skypatch.graphics_api); after
        # the spawn nothing of the shader feature opens it (r262 cut 3); watch_game_log, dev's mods-off watcher, is
        # mocked in this harness and does open it later)
        after = spy.opens[holder.get("opens_before_spawn", len(spy.opens)):]
        self.assertEqual([x for x in after if x == log], [], "no shader-feature read of the log after the spawn")
        if not update and not keep_mod:     # (--keep-mod: with the log watcher gone nothing looks at the user folder)
            self.assertTrue(any(self.sp.under(x, self.user) for x in looked + spy.opens), "the spies saw the run")
        for what, path in spy.mutations:
            self.assertFalse(self.sp.under(path, self.shaders), (what, path))
        self.assertEqual([o for o in spy.opens if self.sp.under(o, self.shaders)], [])
        self.assertEqual(self.sp.snapshot(self.shaders), before)
        game = [a for a in popens if EXE262 in a]
        steam = [a[3:] for a in popens if a[:3] == [STEAM262, "-applaunch", launcher.APP_ID]]
        self.assertEqual(len(game) + len(steam), len(popens), popens)        # (no other process: every spawn seen)
        for argv in game:
            i = argv.index(EXE262)
            self.assertEqual(argv[i + 1], F262, argv)
            # (r262 cut: no dedupe; the player's own copies pass as given, ours is the one after the program)
            line = options if isinstance(options, str) and roots is None else ""    # (roots: no player copy)
            self.assertEqual(argv[i + 2:].count(F262), line.split().count(F262), argv)
        for a in steam:
            self.assertNotIn(F262, a, "Steam gets no flag from the launcher")
        return game, steam, [v for k, v in rows if k == "Shader cache"]

    def test_default(self):
        game, steam, shader_rows = self.run_launcher()
        self.assertEqual(len(game), 1)
        self.assertIn("-console", game[0])
        self.assertEqual(steam, [])
        self.assertEqual(shader_rows, ["the launcher passed -noLoadShaderCache"], "what we did; no cache claim")
        for gone in ("watch_shader_flag", "shader_flag_confirmed", "shader_log_baseline", "_log_head", "SHADER_LOG_SKIP"):
            self.assertFalse(hasattr(launcher, gone), gone)

    def test_keep_mod(self):
        game, _, shader_rows = self.run_launcher(keep_mod=True)
        self.assertEqual(len(game), 1)
        self.assertEqual(shader_rows, ["the launcher passed -noLoadShaderCache"])

    def test_no_game(self):
        game, steam, shader_rows = self.run_launcher(no_game=True)
        self.assertEqual((game, steam), ([], []))
        self.assertEqual(len(shader_rows), 1)
        self.assertIn("you start BeamNG.drive yourself", shader_rows[0])
        self.assertIn("freshness unknown", shader_rows[0])

    def test_already_running(self):
        game, steam, shader_rows = self.run_launcher(running=True)
        self.assertEqual((game, steam), ([], []))
        self.assertEqual(len(shader_rows), 1)
        self.assertIn("already running", shader_rows[0])

    def test_update_re_entry(self):
        game, steam, shader_rows = self.run_launcher(update=True)
        self.assertEqual((game, steam, shader_rows), ([], [], []))

    def test_steam_fallback(self):
        game, steam, shader_rows = self.run_launcher(alive=False)
        self.assertIsNone(self.raised)
        self.assertEqual(len(game), 1, "the flagged attempt")
        self.assertEqual(steam, [[]])
        self.assertEqual(len(shader_rows), 1)
        self.assertTrue(shader_rows[0].startswith("the launcher handed the start to Steam: shader-cache "
                                                  "freshness unknown"), shader_rows[0])
        self.assertNotIn("Steam started the game", shader_rows[0], "not known: Steam may not start it")

    def test_spawn_error_stops_the_start(self):
        # (Codex r262b P2 #5: an OSError from the native spawn (a missing wrapper or runtime) went to Steam's app id
        # after the selected copy was patched. Dev's behaviour again: the original error stops the start, no Steam)
        game, steam, shader_rows = self.run_launcher(fail=True)
        self.assertIsInstance(self.raised, OSError)
        self.assertEqual((len(game), steam, shader_rows), (1, [], []))

    def test_unflagged_child_row(self):
        # (a Windows start returns its own child without the launcher's flag; the player's own copy in the options may
        # still reach it, so the row says the launcher did not add it, never that the game started without it: Codex
        # r262b P3)
        game, steam, shader_rows = self.run_launcher(start=mock.Mock(return_value=mock.Mock(spec=["poll"])))
        self.assertEqual((game, steam), ([], []))
        self.assertEqual(len(shader_rows), 1)
        self.assertTrue(shader_rows[0].startswith("the launcher did not add -noLoadShaderCache: shader-cache freshness "
                                                  "unknown"), shader_rows[0])
        self.assertNotIn("without", shader_rows[0])

    def test_mods_off_watcher_kept(self):
        # (dev's watch_game_log, the mods-off message: still started for a launcher-made start; it reads the log
        # after the spawn. Only the shader feature's own log reader is gone)
        self.run_launcher()
        self.assertTrue(self.mocked["watch_game_log"].called)

    def test_steam_down(self):
        game, steam, shader_rows = self.run_launcher(steam_running=False)
        self.assertEqual((game, steam), ([], [[]]))
        self.assertTrue(shader_rows[0].startswith("the launcher handed the start to Steam: "), shader_rows[0])

    def test_unpatched_sky_no_hint(self):
        for sky in ("skipped", None):
            with self.subTest(sky):
                _, _, shader_rows = self.run_launcher(running=True, sky=sky)
                self.assertEqual(shader_rows, [])
                game, _, shader_rows = self.run_launcher(sky=sky)
                self.assertEqual(len(game), 1, "the flag is passed whatever the patch did")
                self.assertIn("passed", shader_rows[0])

    def test_partial_patch_gets_the_hint(self):
        # (own pass F: 'failed' can come after a game shader file was written (the camera volume patched, the sky's
        # colour file not): the cache may be stale there too, so an unflagged start says so)
        _, _, shader_rows = self.run_launcher(running=True, sky="failed")
        self.assertEqual(len(shader_rows), 1)
        self.assertIn("freshness unknown", shader_rows[0])
        game, _, shader_rows = self.run_launcher(sky="failed")
        self.assertEqual(len(game), 1)
        self.assertIn("passed", shader_rows[0])

    def profile_roots(self, lines):
        """Steam roots, one registry.vdf each with the given LaunchOptions line ({A}, {B}: two profiles)."""
        from server.tests.test_launcher_linux import SteamLaunchOptionsTest
        prof = {"A": os.path.join(self._d.name, "profA"), "B": os.path.join(self._d.name, "profB")}
        for v in prof.values():
            os.makedirs(os.path.join(v, "current"), exist_ok=True)
        roots = []
        for i, line in enumerate(lines):
            root = os.path.join(self._d.name, f"steam{len(os.listdir(self._d.name))}_{i}")
            os.makedirs(root)
            with open(os.path.join(root, "registry.vdf"), "w") as f:
                f.write(SteamLaunchOptionsTest.REGISTRY.replace("DRI_PRIME=1 gamemoderun %command% -gfx dx11",
                                                                line.format(**prof)))
            roots.append(root)
        return roots, prof

    def test_profile_binding(self):
        # (Codex r262b P2 #1: the mod, the server and the game must name ONE profile. Real run(), real
        # steam_launch_options over temp Steam roots (dev's rule: the first non-empty line). For each case the
        # folder install_mod writes, start_server's folder and the spawned game's -userpath agree)
        cases = {
            "agree on A, differ otherwise": (["%command% -userpath {A} -console", "%command% -userpath {A}"], "A"),
            "disagree: the first wins (dev)": (["%command% -userpath {A}", "%command% -userpath {B}"], "A"),
            "first without -userpath (dev)": (["%command% -console", "%command% -userpath {B}"], None),
            "first empty, a stale line after (CARRIED, dev)": (["", "%command% -userpath {B}"], "B"),
            "none": ([""], None),
        }
        for name, (lines, want) in cases.items():
            with self.subTest(name):
                roots, prof = self.profile_roots(lines)
                game, _, _ = self.run_launcher(user_arg=False, roots=roots)
                folder = os.path.join(prof[want], "current") if want else self.user
                self.assertEqual(self.install_mod.call_args[0][0], folder)
                self.assertEqual(self.start_server.call_args[0][0], folder)
                argv = game[0][game[0].index(EXE262) + 1:]
                self.assertEqual(argv[:3], [F262, "-userpath", os.path.dirname(folder)])
                for i, w in enumerate(argv):        # (a -userpath of the player's own after ours: the same folder)
                    if w == "-userpath":
                        self.assertTrue(launcher.apppaths.same_dir(argv[i + 1], os.path.dirname(folder)) or
                                        launcher.apppaths.same_dir(argv[i + 1], folder), argv)

    def test_launch_options_read_once(self):
        # (own pass F, Codex d262 5 "the same parsed options for profile selection and argv construction": run read
        # Steam's config twice (the profile's -userpath, then the argv's words), so a save by Steam between the two
        # reads gave the profile one line and the game another)
        other = os.path.join(self._d.name, "other")
        os.makedirs(os.path.join(other, "current"))
        lines = iter(["%command% -console", f"%command% -userpath {other} -console"])
        calls = []

        def options(*a):
            calls.append(a)
            return next(lines)
        game, _, _ = self.run_launcher(options=options, user_arg=False)
        self.assertEqual(len(calls), 1, "one read of Steam's launch options per start")
        self.assertEqual(game[0][game[0].index(EXE262) + 1:], [F262, "-userpath", os.path.dirname(self.user),
                                                               "-console"])


class SpawnSitesTest(unittest.TestCase):
    """tq262 step D: every process spawn in the launcher's modules, by enclosing function, is one we know (a new one
    fails here until it is checked for being a game start); only start_game and direct_start build a native game's
    argv (native_game_argv) and spawn it (_spawn_native_game), and nothing else calls those. Own pass F: every
    REFERENCE to a spawn function counts, not only a direct call (`run = run or subprocess.run` then `run([...])`
    hid three spawns), and every top-level module of the app plus the server modules the launcher imports. r262 cut 5:
    EACH reference is counted per function (a second Popen beside a known one fails), not (function, API) pairs. Not
    covered: a second call through an alias (`run = run or subprocess.run; run(a); run(b)` is one reference)."""
    FILES = tuple(sorted(p.name for p in Path(launcher.__file__).parent.glob("*.py"))) + \
        tuple(f"server/{m}.py" for m in ("selfupdate", "srvrestart", "updates", "experimental", "overturepick",
                                          "netfetch", "npyguard"))
    SPAWN = ({("subprocess", n) for n in ("Popen", "run", "call", "check_call", "check_output", "getoutput",
                                          "getstatusoutput")} |
             {("os", n) for n in ("startfile", "system", "popen", "execv", "execve", "execvp", "execvpe", "execl",
                                  "execlp", "execle", "execlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe", "spawnl",
                                  "spawnle", "spawnlp", "spawnlpe", "posix_spawn", "posix_spawnp", "fork",
                                  "forkpty")})
    KNOWN = {   # (file, function, call): (how many references, what it starts)
        ("launcher.py", "watch_parent.run", "subprocess.run"): (1, "tasklist (Windows parent check)"),
        ("launcher.py", "start_server", "subprocess.Popen"): (1, "the world server"),
        ("launcher.py", "stop_server", "subprocess.run"): (1, "taskkill"),
        ("launcher.py", "windows_game_main_pids", "subprocess.run"): (1, "PowerShell process list"),
        ("launcher.py", "game_pids", "subprocess.run"): (1, "pgrep / tasklist"),
        ("launcher.py", "steam_launch", "os.startfile"): (1, "Steam link (Windows)"),
        ("launcher.py", "steam_launch", "subprocess.Popen"): (1, "steam -applaunch / xdg-open (Steam)"),
        ("launcher.py", "windows_steam_running", "subprocess.run"): (1, "tasklist"),
        ("launcher.py", "windows_direct_start", "subprocess.Popen"): (1, "Windows BeamNG.drive.exe (phase 1: unflagged)"),
        ("launcher.py", "windows_steam_start.ask", "os.startfile"): (1, "Steam link (Windows)"),
        ("launcher.py", "windows_steam_start.retry", "subprocess.Popen"): (1, "steam.exe -applaunch"),
        ("launcher.py", "windows_steam_start.retry", "os.startfile"): (1, "Steam link (Windows)"),
        ("launcher.py", "_spawn_native_game", "subprocess.Popen"): (1, "THE native Linux game spawn (flagged argv)"),
        ("launcher.py", "start_game", "subprocess.Popen"): (1, "Windows own-folder BeamNG.drive.exe (phase 1: unflagged)"),
        ("launcher.py", "start_game", "_spawn_native_game"): (1, "native Linux game (flagged)"),
        ("launcher.py", "direct_start", "subprocess.Popen"): (1, "Windows direct (phase 1: unflagged)"),
        ("launcher.py", "direct_start", "_spawn_native_game"): (1, "native Linux game, --launch direct (flagged)"),
        ("launcher.py", "game_launcher_running", "subprocess.run"): (1, "process list"),
        ("launcher.py", "open_terminal", "subprocess.Popen"): (1, "a terminal running the launcher again"),
        ("launcher.py", "hand_over", "subprocess.Popen"): (1, "the updated launcher"),
        ("launcher.py", "start_replaced", "subprocess.Popen"): (1, "the replaced launcher"),
        ("bmplaunch.py", "start", "subprocess.Popen"): (1, "BeamMP's launcher (--no-launch: it never starts the game)"),
        ("bmplaunch.py", "stop", "subprocess.run"): (1, "taskkill"),
        ("start.py", "server_flags", "subprocess.run"): (1, "python -c (server flags)"),
        ("start.py", "run_logged", "subprocess.call"): (2, "the world server (source run)"),
        ("start.py", "run_logged", "subprocess.Popen"): (1, "the world server (source run)"),
        ("install.py", "setup_venv", "subprocess.run"): (3, "python -m venv / pip"),
        # (own pass F: spawns reached through an alias, and the other modules)
        ("launcher.py", "update_popup", "subprocess.run"): (1, "zenity / kdialog / message box (alias)"),
        ("bmplaunch.py", "build_linux", "subprocess.run"): (1, "podman / docker building BeamMP's launcher (alias)"),
        ("bmplaunch.py", "system_too_old", "subprocess.run"): (1, "BeamMP's launcher --help (alias; never the game)"),
        ("apppaths.py", "pick", "subprocess.run"): (1, "a folder picker (zenity / kdialog / PowerShell; alias)"),
        ("server/npyguard.py", "_child", "subprocess.run"): (1, "python -I -c (numpy check)"),
        ("server/npyguard.py", "has_avx512", "subprocess.run"): (1, "sysctl (macOS)"),
        ("server/updates.py", "open_page", "os.startfile"): (1, "the default browser (Windows)"),
        ("server/updates.py", "open_page", "subprocess.Popen"): (1, "xdg-open / open (the default browser; alias)"),
    }

    def sites(self, texts=None):
        """{(file, function, name): [line of each reference]} over FILES (or texts: {file: source})."""
        import ast
        out = {}
        texts = texts or {fn: (Path(launcher.__file__).parent / fn).read_text(encoding="utf-8") for fn in self.FILES}
        for fn, text in texts.items():
            tree = ast.parse(text)

            def walk(node, stack):
                for ch in ast.iter_child_nodes(node):
                    st = stack + [ch.name] if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                               ast.ClassDef)) else stack
                    name = None
                    if isinstance(ch, ast.Attribute) and isinstance(ch.value, ast.Name) and \
                            (ch.value.id, ch.attr) in self.SPAWN:
                        name = f"{ch.value.id}.{ch.attr}"           # (called or not: an alias spawns too)
                    elif isinstance(ch, ast.Name) and ch.id in ("Popen", "startfile", "_spawn_native_game",
                                                                 "native_game_argv", "system", "execv", "spawnv"):
                        name = ch.id
                    elif isinstance(ch, ast.Attribute) and ch.attr in ("_spawn_native_game", "native_game_argv"):
                        name = ch.attr
                    elif isinstance(ch, ast.ImportFrom) and ch.module in ("subprocess", "os", "pty", "asyncio",
                                                                          "multiprocessing"):
                        name = f"from {ch.module} import"           # (a bare name would hide from the above)
                    elif isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)) and \
                            ch.name in ("_spawn_native_game", "native_game_argv"):
                        name = None                                 # (their own definitions)
                    if name:
                        out.setdefault((fn, ".".join(stack) or "<module>", name), []).append(ch.lineno)
                    walk(ch, st)
            walk(tree, [])
        return out

    @staticmethod
    def unknown(found, known):
        """[(site, references found, references known)] that differ: a new site, a gone one, or another count."""
        got = {k: len(v) for k, v in found.items() if k[2] != "native_game_argv"}
        return sorted((k, got.get(k, 0), known[k][0] if k in known else 0) for k in set(got) | set(known)
                      if got.get(k, 0) != (known[k][0] if k in known else 0))

    def test_every_spawn_site_known(self):
        self.assertEqual(self.unknown(self.sites(), self.KNOWN), [],
                         "a new process spawn, a gone one, or another count in a function: is it a game start? (tq262)")

    def test_each_spawn_counted(self):
        # (Codex r262 P3, INTRODUCED: (function, API) pairs were compared, so a second Popen in a function that had
        # one already passed; each reference counts now)
        one = "import subprocess\ndef f(a):\n    return subprocess.Popen(a)\n"
        two = one + "def g(a):\n    subprocess.Popen(a)\n    return subprocess.Popen(a + ['-x'])\n"
        known = {("m.py", "f", "subprocess.Popen"): (1, "f"), ("m.py", "g", "subprocess.Popen"): (1, "g")}
        self.assertEqual(self.unknown(self.sites({"m.py": two}), known), [(("m.py", "g", "subprocess.Popen"), 2, 1)])
        self.assertEqual(self.unknown(self.sites({"m.py": one}), known), [(("m.py", "g", "subprocess.Popen"), 0, 1)])
        self.assertEqual(self.unknown(self.sites({"m.py": one}), {("m.py", "f", "subprocess.Popen"): (1, "f")}), [])

    def test_only_two_native_game_builders(self):
        s = self.sites()
        self.assertEqual(sorted(k[1] for k in s if k[2] == "native_game_argv"), ["direct_start", "start_game"])
        self.assertEqual(sorted(k[1] for k in s if k[2] == "_spawn_native_game"), ["direct_start", "start_game"])
        self.assertEqual(len(s[("launcher.py", "start_game", "_spawn_native_game")]), 1)
        self.assertEqual(len(s[("launcher.py", "direct_start", "_spawn_native_game")]), 1)
