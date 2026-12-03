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


class SpawnedChildTest(unittest.TestCase):
    """tq248: a worker process spawned as its server process was ended cannot copy the server's pipe handle in
    spawn_main (Windows: OSError, winerror 5): one line and exit code ORPHAN_EXIT, not a traceback. Only that case
    (Codex r248a P2-5): winerror 5, raised by the handle copy, the parent process gone. Everything else is raised."""

    ARGV = ["BeamNG.Earth.exe", "--multiprocessing-fork", "parent_pid=4242", "pipe_handle=2"]

    @staticmethod
    def denied(winerror=5):
        e = PermissionError(13, "Access is denied")
        e.winerror = winerror           # (settable everywhere; the constructor takes it on Windows only)
        return e

    @staticmethod
    def raiser(filename, func, exc):
        """A function named func in a file named filename that raises exc: its frame is the traceback's innermost."""
        scope = {"exc": exc}
        exec(compile(f"def {func}(*a, **k):\n    raise exc\n", filename, "exec"), scope)
        return scope[func]

    def handle_copy(self, exc):
        """freeze_support as it fails in a worker whose parent is gone: spawn_main -> reduction.duplicate raising."""
        import multiprocessing.reduction as red
        return self.raiser(red.__file__, "duplicate", exc)

    def call(self, freeze_support, gone=True, argv=None):
        import io
        out = io.StringIO()
        with mock.patch.object(launcher.multiprocessing, "freeze_support", side_effect=freeze_support), \
                mock.patch.object(launcher, "_process_gone", return_value=gone) as probe, \
                mock.patch.object(sys, "argv", argv or self.ARGV), mock.patch.object(sys, "stderr", out):
            try:
                launcher.spawned_child()
            finally:
                self.probe, self.err = probe, out.getvalue()

    def test_parent_gone_exits_with_one_line(self):
        with self.assertRaises(SystemExit) as cm:
            self.call(self.handle_copy(self.denied()))
        self.assertEqual(cm.exception.code, launcher.ORPHAN_EXIT)
        self.assertNotIn(launcher.ORPHAN_EXIT, (0, 1), "not success, not Python's own traceback code")
        self.assertEqual(self.err.count("\n"), 1, self.err)
        self.assertIn("server process ended", self.err)
        self.probe.assert_called_once_with(4242)
        import multiprocessing.spawn as spawn
        with self.assertRaises(SystemExit):
            self.call(self.raiser(spawn.__file__, "spawn_main", self.denied()))     # (OpenProcess / the C calls there)

    def test_parent_alive_raises(self):
        with self.assertRaises(PermissionError):
            self.call(self.handle_copy(self.denied()), gone=False)
        self.assertEqual(self.err, "")

    def test_another_error_code_raises(self):
        for winerror in (None, 6, 87):
            with self.assertRaises(PermissionError):
                self.call(self.handle_copy(self.denied(winerror)))
        self.probe.assert_not_called()

    def test_an_error_from_elsewhere_in_the_start_raises(self):
        """winerror 5 with the parent gone, but not from the handle copy: the worker's preparation, its unpickling,
        its job, a file of the same name outside multiprocessing."""
        import multiprocessing.spawn as spawn
        for filename, func in ((spawn.__file__, "_main"), (spawn.__file__, "prepare"),
                               (os.path.join(os.sep, "app", "blockworker.py"), "init"),
                               (os.path.join(os.sep, "app", "reduction.py"), "duplicate")):
            with self.assertRaises(PermissionError, msg=f"{filename} {func}"):
                self.call(self.raiser(filename, func, self.denied()))
        with self.assertRaises(PermissionError):
            self.call(self.denied())            # (no traceback at all: raised by the mock itself)

    def test_not_a_worker_raises(self):
        with self.assertRaises(PermissionError):
            self.call(self.handle_copy(self.denied()), argv=["BeamNG.Earth.exe"])
        with self.assertRaises(PermissionError):
            self.call(self.handle_copy(self.denied()), gone=False,
                      argv=["BeamNG.Earth.exe", "--multiprocessing-fork", "pipe_handle=2"])
        with mock.patch.object(launcher.multiprocessing, "freeze_support") as fs, \
                mock.patch.object(sys, "argv", ["BeamNG.Earth.exe"]):
            launcher.spawned_child()
        fs.assert_called_once()

    def test_fork_parent_pid(self):
        self.assertEqual(launcher._fork_parent_pid(self.ARGV), 4242)
        self.assertIsNone(launcher._fork_parent_pid(["BeamNG.Earth.exe"]))
        self.assertIsNone(launcher._fork_parent_pid(["x", "--multiprocessing-fork", "pipe_handle=2"]))
        self.assertIsNone(launcher._fork_parent_pid(["x", "--multiprocessing-fork", "parent_pid=abc"]))
        self.assertIsNone(launcher._fork_parent_pid(["x", "--multiprocessing-fork", "parent_pid=0"]))

    @unittest.skipIf(sys.platform == "win32", "os.kill's probe: not Windows (the handle wait there)")
    def test_process_gone_probe(self):
        import subprocess
        self.assertFalse(launcher._process_gone(os.getpid()), "this process runs")
        self.assertFalse(launcher._process_gone(None))
        self.assertFalse(launcher._process_gone(0), "never signal 0's process group")
        self.assertFalse(launcher._process_gone(-1))
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.assertTrue(launcher._process_gone(p.pid), "ended and reaped")
        with mock.patch.object(launcher.os, "kill", side_effect=PermissionError(1, "not permitted")):
            self.assertFalse(launcher._process_gone(4242), "cannot tell: taken for alive")


F262 = "-noLoadShaderCache"
STEAM262 = "/usr/bin/steam"


def _steam_library(root, native=False, windows_stub=False, manifest=False):
    """A Steam root/library at root: steamapps/common/BeamNG.drive with shaders/ (a leftover too), the native program
    (native), the Windows build's launcher (windows_stub), the game's appmanifest (manifest). -> the game folder."""
    game = os.path.join(root, "steamapps", "common", "BeamNG.drive")
    os.makedirs(os.path.join(game, "shaders"), exist_ok=True)
    if native:
        os.makedirs(os.path.join(game, "BinLinux"), exist_ok=True)
        Path(game, "BinLinux", "BeamNG.drive.x64").write_text("x")
    if windows_stub:
        Path(game, "BeamNG.drive.exe").write_text("x")
    if manifest:
        Path(root, "steamapps", f"appmanifest_{launcher.APP_ID}.acf").write_text(
            '"AppState"\n{\n\t"appid"\t\t"284160"\n\t"installdir"\t\t"BeamNG.drive"\n}\n')
    return game


@unittest.skipIf(os.name == "nt", "the Linux start: POSIX paths")
class RunFlagTest(unittest.TestCase):
    """tq262 r13 (the cut: dev + the flag only): the real run() and the real start_game on every Linux branch. Each
    native game argv the launcher spawns has exactly one -noLoadShaderCache, right after the program (Steam's options
    here carry no copy); a Steam hand-off (seen at the real Popen boundary: steam_launch is not mocked) gets none; the
    'Shader cache' row says only that the launcher passed it, and there is no such row otherwise (r13: the hint rows
    were tq259 base code)."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.user = os.path.join(self._d.name, "BeamNG.drive", "current")
        os.makedirs(self.user)
        self.exe = _steam_library(os.path.join(self._d.name, "lib"), native=True)
        self.exe = os.path.join(self.exe, launcher.GAME_EXE_LINUX)

    def tearDown(self):
        self._d.cleanup()

    def run_launcher(self, keep_mod=False, no_game=False, running=False, update=False, steam_running=True,
                     alive=True, fail=False, mode=None, start=None, options="%command% -console", beammp=None,
                     flags=1):
        popens, rows = [], []

        def popen(argv, **kw):
            popens.append(list(argv))
            if fail and len(popens) == 1:
                raise OSError(2, "No such file")
            up = alive and len(popens) == 1
            return mock.Mock(spec=["poll", "returncode", "pid"], poll=lambda: None if up else 1, returncode=1, pid=7)

        game_root = os.path.dirname(os.path.dirname(self.exe))
        launch = None if mode is None else launcher.gameinstall.Launch(
            launcher.gameinstall.Install(game_root, "steam", "steam"), "native", os.path.dirname(self.user), mode,
            mode, self.exe)
        args = argparse.Namespace(user_dir=self.user, build="native", keep_mod=keep_mod, game_dir=None,
                                  no_game=no_game, extra=[], cache_dir=None, clear_cache=False, no_gcpatch=True,
                                  gfx="", gpu="off", no_update_check=True, no_beammp=True)
        server = mock.Mock()
        server.poll.return_value = None
        self.raised = None
        with ExitStack() as st:
            p = lambda name, **kw: st.enter_context(mock.patch.object(launcher, name, **kw))
            p("IS_WIN", new=False)
            for name in ("title", "support_notice", "memory_notice", "say", "watch_game_log", "problem",
                         "watch_patch_status"):
                p(name)
            p("row", side_effect=lambda label, value: rows.append((label, value)))
            p("overture_pick", return_value=None)
            p("telemetry_on", return_value=False)
            p("update_at_start", return_value=update)
            p("under_wine", return_value=False)
            p("steam_compat_tool", return_value=None)
            p("linux_build", return_value=("native", self.user))
            p("steam_launch_options", return_value=options)
            p("gpu_plan", return_value=({}, None))
            p("game_still_running", return_value=running)
            p("resolve_launch", return_value=launch)
            p("game_install_dir", return_value=game_root)
            p("linux_game_exe", return_value=self.exe)
            p("sandboxed_game", return_value=False)
            p("steam_running", return_value=steam_running)
            p("steam_runtime", return_value=None)
            p("under_gamescope", return_value=False)
            p("gcpatch_lib", return_value=None)
            p("DIRECT_FAIL_S", new=0.01)
            if start is not None:       # (a start_game stand-in: a route this harness cannot reach, e.g. Windows)
                p("start_game", new=start)
            st.enter_context(mock.patch.object(launcher.shutil, "which",
                                               side_effect=lambda n, *a, **k: STEAM262 if n == "steam" else None))
            p("cache_dir_arg", return_value=None)
            p("server_port_busy", return_value=False)
            p("data_dir", return_value=self._d.name)
            p("start_server", return_value=server)
            p("wait_server_ready", return_value=True)
            p("beammp_up", return_value=beammp)
            p("wait_for_game", return_value=True)
            p("stop_server")
            st.enter_context(mock.patch.object(bmplaunch, "stop"))
            st.enter_context(mock.patch.object(launcher.time, "sleep"))
            st.enter_context(mock.patch.object(launcher.subprocess, "Popen", popen))
            st.enter_context(mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=None))
            st.enter_context(mock.patch.dict(os.environ, {"BNGE_GAME_ARGS": "", "BNGE_GAME_WRAPPER": ""}))
            st.enter_context(mock.patch("install.clear_reload_files"))
            st.enter_context(mock.patch("install.install_mod", return_value="current"))
            st.enter_context(mock.patch("install.reload_running_game", return_value=True))
            st.enter_context(mock.patch("skypatch.apply", return_value="patched"))
            try:
                launcher.run(args)
            except (OSError, SystemExit) as e:
                self.raised = e
        game = [a for a in popens if self.exe in a]
        steam = [a[3:] for a in popens if a[:3] == [STEAM262, "-applaunch", launcher.APP_ID]]
        self.assertEqual(len(game) + len(steam), len(popens), popens)        # (every spawn is one of the two)
        for argv in game:
            i = argv.index(self.exe)
            self.assertEqual(argv[i + 1], F262, argv)
            self.assertEqual(argv.count(F262), flags, argv)
        for a in steam:
            self.assertNotIn(F262, a, "Steam gets no flag from the launcher")
        return game, steam, [v for k, v in rows if k == "Shader cache"]

    PASSED = ["the launcher passed -noLoadShaderCache"]

    def test_first_start(self):
        game, steam, shader = self.run_launcher()
        self.assertEqual((len(game), steam, shader), (1, [], self.PASSED))
        self.assertEqual(game[0][game[0].index(self.exe) + 1:],
                         [F262, "-userpath", os.path.dirname(self.user), "-console"])

    def test_keep_mod(self):
        game, steam, shader = self.run_launcher(keep_mod=True)
        self.assertEqual((len(game), steam, shader), (1, [], self.PASSED))

    def test_launch_modes(self):
        for mode in ("steam", "folder"):
            with self.subTest(mode):
                game, steam, shader = self.run_launcher(mode=mode)
                self.assertEqual((len(game), steam, shader), (1, [], self.PASSED))

    def test_direct_start(self):
        game, steam, shader = self.run_launcher(mode="direct")
        self.assertEqual((len(game), steam, shader), (1, [], self.PASSED))
        self.assertEqual(game[0][game[0].index(self.exe) + 1:][:2], [F262, "-nosteam"])
        game, steam, shader = self.run_launcher(mode="direct", alive=False)
        self.assertIsInstance(self.raised, SystemExit, "a failed direct start stops, never Steam")
        self.assertEqual((len(game), steam, shader), (1, [], []))

    def test_steam_handoff_after_a_flagged_attempt(self):
        game, steam, shader = self.run_launcher(alive=False)
        self.assertIsNone(self.raised)
        self.assertEqual((len(game), steam, shader), (1, [[]], []))

    def test_steam_down(self):
        game, steam, shader = self.run_launcher(steam_running=False)
        self.assertEqual((game, steam, shader), ([], [[]], []))

    def test_spawn_error_stops_the_start(self):
        game, steam, shader = self.run_launcher(fail=True)
        self.assertIsInstance(self.raised, OSError, "dev: the native spawn's own error, never Steam")
        self.assertEqual((len(game), steam, shader), (1, [], []))

    def test_no_game_spawn(self):
        for name, kw in (("--no-game", {"no_game": True}), ("already running", {"running": True}),
                         ("update re-entry", {"update": True})):
            with self.subTest(name):
                self.assertEqual(self.run_launcher(**kw), ([], [], []))

    def test_beammp_start(self):
        # (own pass r13: BeamMP's launcher runs with --no-launch beside the game; the game itself is still the
        # launcher's own native start, so it gets the flag once)
        bmp = mock.Mock(spec=["poll", "pid"])
        game, steam, shader = self.run_launcher(beammp=bmp)
        self.assertEqual((len(game), steam, shader), (1, [], self.PASSED))

    def test_flag_twice_when_in_steam_options(self):
        # (own pass r13: a player's own -noLoadShaderCache in Steam's options stays where it was, after ours: the
        # game sees it twice; how the game treats that is not tested in game, documented in README / docstring)
        game, steam, shader = self.run_launcher(options="%command% -noLoadShaderCache -console", flags=2)
        self.assertEqual((len(game), steam, shader), (1, [], self.PASSED))
        self.assertEqual(game[0][game[0].index(self.exe) + 1:],
                         [F262, "-userpath", os.path.dirname(self.user), F262, "-console"])

    def test_unflagged_child(self):
        # (a child the launcher spawned without the flag - a Windows start - gets no row: the row says only what the
        # launcher did)
        game, steam, shader = self.run_launcher(start=mock.Mock(return_value=mock.Mock(spec=["poll"])))
        self.assertEqual((game, steam, shader), ([], [], []))


@unittest.skipIf(os.name == "nt", "the Linux start: POSIX paths")
class InstallIdentityTest(unittest.TestCase):
    """tq262 r13, Codex r262c P2 (install identity, NEW in the tq259 base): in one start, the game folder the sky patch
    writes, the world server's BNGEARTH_GAME_DIR on its first start AND on a restart (the settings page's "Restart
    world server": run's start() closure again), and cliffstock's game folder are ONE folder: dev's
    game_install_dir() over the Steam roots (the first library with steamapps/common/BeamNG.drive/shaders). Real run(),
    real start_server, real game_install_dir over temp Steam roots: a native copy B and a leftover Windows stub A in
    another library, in both orders, on every route (first start, Steam hand-off, Steam down, direct start, folder
    mode, Proton). At 145b592fc the patch went to the started copy B and the server to the stub A.
    PRE-EXISTING (dev, kept by the cut): that one folder can be the stub while the game runs B - the sky patch then
    misses the started copy; the flag is in the started copy's argv either way."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.user = os.path.join(self._d.name, "BeamNG.drive", "current")
        os.makedirs(self.user)

    def tearDown(self):
        self._d.cleanup()

    @staticmethod
    def dev_game_dir(roots):
        """Oracle (dev's rule, written independently): the first root whose game folder has shaders/."""
        for r in roots:
            d = os.path.join(r, "steamapps", "common", "BeamNG.drive")
            if os.path.isdir(os.path.join(d, "shaders")):
                return d
        return None

    def run_launcher(self, roots, native_root, mode=None, alive=True, steam_running=True, build="native"):
        exe = os.path.join(native_root, "steamapps", "common", "BeamNG.drive", launcher.GAME_EXE_LINUX)
        launch = None if mode is None else launcher.gameinstall.Launch(
            launcher.gameinstall.Install(os.path.dirname(os.path.dirname(exe)), "steam", "steam"), "native",
            os.path.dirname(self.user), mode, mode, exe)
        seen = {"sky": [], "server": [], "cliffs": [], "game": []}

        def popen(argv, **kw):
            if "--server" in argv:
                seen["server"].append(kw["env"].get("BNGEARTH_GAME_DIR"))
            elif exe in argv:
                seen["game"].append(list(argv))
            up = alive or "--server" in argv
            return mock.Mock(spec=["poll", "returncode", "pid", "wait"], poll=lambda: None if up else 1,
                             returncode=1, pid=7)

        real_init = launcher.RestartingServer.__init__

        def init(srv, start, *a, **k):          # (the first start, then one restart: start() again)
            real_init(srv, start, *a, **k)
            srv.proc = srv.start()

        args = argparse.Namespace(user_dir=self.user, build=build, keep_mod=False, game_dir=None, no_game=False,
                                  extra=[], cache_dir=None, clear_cache=False, no_gcpatch=True, gfx="", gpu="off",
                                  no_update_check=True, no_beammp=True)
        with ExitStack() as st:
            p = lambda name, **kw: st.enter_context(mock.patch.object(launcher, name, **kw))
            p("IS_WIN", new=False)
            for name in ("title", "support_notice", "memory_notice", "say", "row", "watch_game_log", "problem",
                         "watch_patch_status", "echo_server_log", "keep_previous_log", "restart_env",
                         "experimental_env", "ground_source_env"):
                p(name)
            p("overture_pick", return_value=None)
            p("telemetry_on", return_value=False)
            p("update_at_start", return_value=False)
            p("under_wine", return_value=False)
            p("steam_compat_tool", return_value=None)
            p("linux_build", return_value=(build, self.user))
            p("steam_launch_options", return_value="")
            p("gpu_plan", return_value=({}, None))
            p("game_still_running", return_value=False)
            p("resolve_launch", return_value=launch)
            p("linux_game_exe", return_value=exe)
            p("sandboxed_game", return_value=False)
            p("steam_running", return_value=steam_running)
            p("steam_runtime", return_value=None)
            p("under_gamescope", return_value=False)
            p("gcpatch_lib", return_value=None)
            p("ground_square_setting", return_value=None)
            p("DIRECT_FAIL_S", new=0.01)
            st.enter_context(mock.patch.object(launcher.shutil, "which",
                                               side_effect=lambda n, *a, **k: STEAM262 if n == "steam" else None))
            p("cache_dir_arg", return_value=None)
            p("server_port_busy", return_value=False)
            p("data_dir", return_value=self._d.name)
            p("wait_server_ready", return_value=True)
            p("beammp_up", return_value=None)
            p("wait_for_game", return_value=True)
            p("stop_server")
            st.enter_context(mock.patch.object(launcher.RestartingServer, "__init__", init))
            st.enter_context(mock.patch.object(launcher.time, "sleep"))
            st.enter_context(mock.patch.object(launcher.subprocess, "Popen", popen))
            st.enter_context(mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=None))
            st.enter_context(mock.patch.dict(os.environ, {"BNGE_GAME_ARGS": "", "BNGE_GAME_WRAPPER": "",
                                                          "BNE_CLIFFS": "off"}))
            st.enter_context(mock.patch("install._steam_roots", return_value=list(roots)))
            st.enter_context(mock.patch("install.clear_reload_files"))
            st.enter_context(mock.patch("install.install_mod", return_value="current"))
            st.enter_context(mock.patch("install.reload_running_game", return_value=True))
            st.enter_context(mock.patch("skypatch.apply", side_effect=lambda g, *a, **k: seen["sky"].append(g)
                                        or "current"))
            st.enter_context(mock.patch("cliffstock.prepare_enabled", side_effect=lambda gd, *a, **k:
                                        seen["cliffs"].append(gd())))
            try:
                launcher.run(args)
            except SystemExit:
                pass
        return seen

    def test_one_folder_on_every_route(self):
        a, b = os.path.join(self._d.name, "libA"), os.path.join(self._d.name, "libB")
        _steam_library(a, windows_stub=True, manifest=True)        # (a leftover Windows stub with shaders/)
        _steam_library(b, native=True)
        routes = {
            "first start": {}, "Steam mode": {"mode": "steam"}, "Steam hand-off": {"alive": False},
            "Steam down": {"steam_running": False}, "direct start": {"mode": "direct"},
            "folder mode": {"mode": "folder"}, "Proton": {"build": "proton"},
        }
        for roots in ([a, b], [b, a]):
            want = self.dev_game_dir(roots)
            for name, kw in routes.items():
                with self.subTest(roots=[os.path.basename(r) for r in roots], route=name):
                    seen = self.run_launcher(roots, b, **kw)
                    self.assertEqual(seen["sky"], [want], "the patched folder is dev's game_install_dir()")
                    self.assertEqual(seen["server"], [want, want], "first start and restart")
                    self.assertEqual(seen["cliffs"], [want, want])
                    for argv in seen["game"]:       # (the flag in the started copy's argv, whichever folder that is)
                        self.assertEqual(argv[1], F262, argv)


class SpawnSitesTest(unittest.TestCase):
    """tq262 (ported unchanged from skypatch-delete-r12 in the r13 own pass; dev 6de4fa08e has the same spawn sites,
    so KNOWN needed no change): a source-level inventory beside the Popen-boundary route tests. Every process spawn
    in the launcher's modules, by enclosing function, is one we know (a new one fails here until it is checked for
    being a game start); only start_game and direct_start build a native game's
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
        ("launcher.py", "_fork_parent_pid", "from multiprocessing import"): (1, "multiprocessing.spawn.is_forking: reads argv, starts nothing (ram-report-v2's spawned_child, met at the friday merge)"),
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
