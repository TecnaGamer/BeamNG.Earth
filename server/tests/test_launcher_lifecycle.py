"""Bounded launcher lifecycle tests; no game launch or live process termination."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))     # (server/: fast, also when one class runs alone)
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
        self.assertIn("generated textures", said[-1])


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
                mock.patch.object(launcher.subprocess, "Popen", side_effect=taskkill_double(log := [])):
            proc = mock.Mock(pid=1234)
            proc.poll.return_value = None
            launcher.stop_server(proc)
            stop.assert_called_once_with(1234)
            proc.wait.assert_called_once_with(15)
            self.assertEqual(log, [], "no taskkill")

            proc.wait.side_effect = [subprocess.TimeoutExpired("earthd", 15), 0]
            launcher.stop_server(proc)
            check_taskkill(self, log, 1234)     # (bounded, threadless: round 16, Codex r259t P2-1)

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


class RunServerWatchTest(unittest.TestCase):
    """tq259: the packaged server's parent watch. Windows: before `import earthd`, as dev; Linux: by earthd.main right
    after the cores' split (START_GUARD: the split wants one thread), and a launcher already gone then is seen at once."""

    def run_server(self, win, armed=True, disarmed=True):
        import builtins
        order = []
        fake = mock.Mock()
        fake.main.side_effect = lambda: order.append("main")
        real_import = builtins.__import__

        def imp(name, *a, **k):
            if name == "earthd":
                order.append("import earthd")
                return fake
            return real_import(name, *a, **k)
        with mock.patch.object(launcher, "IS_WIN", win), \
                mock.patch.object(launcher, "watch_parent", side_effect=lambda **k: order.append(("watch", k))), \
                mock.patch.object(launcher, "arm_parent_death", side_effect=lambda: order.append("arm") or armed), \
                mock.patch.object(launcher, "disarm_parent_death",
                                  side_effect=lambda: order.append("disarm") or disarmed), \
                mock.patch.object(launcher, "ensure_ca_certs", side_effect=lambda: order.append("ca")), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: order.append("print")), \
                mock.patch.object(sys, "argv", list(sys.argv)), mock.patch.object(sys, "path", list(sys.path)), \
                mock.patch("builtins.__import__", side_effect=imp):
            launcher.run_server(["--port", "1"])
            if not isinstance(fake.START_GUARD, mock.Mock):
                fake.START_GUARD()
                order.append("guard called")
        return order

    def test_windows_watch_before_the_import(self):
        self.assertEqual(self.run_server(True), [("watch", {"world_server": True}), "ca", "import earthd", "main"])

    def test_linux_watch_from_the_guard(self):
        """Linux: the kernel's parent-death signal from the first line (no thread), the watch thread at the guard,
        then the signal off (round 4, Codex r259c #2)."""
        self.assertEqual(self.run_server(False), ["arm", "ca", "import earthd", "main",
                                                  ("watch", {"world_server": True}), "disarm", "guard called"])

    def test_linux_arm_failure_starts_the_watch_before_anything(self):
        """Round 5 (Codex r259d #2): a signal that cannot be armed went straight to `import earthd` with no guard;
        now dev's watch thread starts first (the split is then dev's one class), and the guard adds nothing."""
        self.assertEqual(self.run_server(False, armed=False),
                         ["arm", ("watch", {"world_server": True}), "ca", "import earthd", "main"])

    def test_linux_arm_raising_starts_the_watch(self):
        def boom():
            raise RuntimeError("surprise")
        order = []
        import builtins
        real_import = builtins.__import__
        fake = mock.Mock()

        def imp(name, *a, **k):
            if name == "earthd":
                order.append("import earthd")
                return fake
            return real_import(name, *a, **k)
        with mock.patch.object(launcher, "IS_WIN", False), mock.patch.object(launcher, "arm_parent_death", boom), \
                mock.patch.object(launcher, "watch_parent", side_effect=lambda **k: order.append("watch")), \
                mock.patch.object(launcher, "ensure_ca_certs"), \
                mock.patch.object(sys, "argv", list(sys.argv)), mock.patch.object(sys, "path", list(sys.path)), \
                mock.patch("builtins.__import__", side_effect=imp):
            launcher.run_server([])
        self.assertEqual(order, ["watch", "import earthd"])

    def test_linux_disarm_failure_is_said(self):
        self.assertEqual(self.run_server(False, disarmed=False),
                         ["arm", "ca", "import earthd", "main", ("watch", {"world_server": True}), "disarm", "print",
                          "guard called"])

    def test_linux_parent_gone_before_the_watch_kills_at_once(self):
        seen = []

        class Now:
            def __init__(self, target, name=None, **k):
                self.target, self.name = target, name

            def start(self):
                if self.name != "watch-parent-log":     # (the aside channel's drain waits for lines: not run here)
                    self.target()
        with mock.patch.object(launcher, "IS_WIN", False), \
                mock.patch.dict(os.environ, {"BNGEARTH_PARENT": "424242"}), \
                mock.patch.object(launcher.os, "getppid", return_value=1), \
                mock.patch.object(launcher.os, "getpgid", return_value=77, create=True), \
                mock.patch.object(launcher.os, "killpg", side_effect=lambda g, s: seen.append(("kill", g)),
                                  create=True), \
                mock.patch.object(launcher.time, "sleep", side_effect=lambda t: seen.append(("sleep", t))), \
                mock.patch.object(launcher.os, "_exit", side_effect=lambda c: seen.append(("exit", c))), \
                mock.patch("threading.Thread", Now), mock.patch("builtins.print"):
            launcher.watch_parent(world_server=True)
        self.assertEqual(seen, [("kill", 77), ("sleep", 10), ("exit", 1)], "no wait before the kill")



class WatchParentStopTest(unittest.TestCase):
    """tq259 round 6 (Codex r259e #1): the parent watcher's line is said aside; a print that blocks or raises never
    holds back (or ends) the stop: killpg and _exit are reached whatever the console does."""

    def stop_with(self, say, release=lambda: None, kill=None):
        """watch_parent with the launcher gone and the stop faked; every thread it started is let go (release) and
        joined while the fakes are still in place, so no real killpg can run after the test (a watcher held in its
        print reaches the stop only once released)."""
        import threading
        import time as _time
        sleep = _time.sleep
        calls = []
        with mock.patch.object(launcher, "IS_WIN", False), \
                mock.patch.dict(os.environ, {"BNGEARTH_PARENT": "4242"}), \
                mock.patch.object(launcher.os, "getppid", return_value=1), \
                mock.patch.object(launcher.os, "getpgid", return_value=77, create=True), \
                mock.patch.object(launcher.os, "killpg", create=True,
                                  side_effect=kill or (lambda *a: calls.append("killpg"))), \
                mock.patch.object(launcher.os, "_exit", side_effect=lambda *a: calls.append("exit")), \
                mock.patch.object(launcher.time, "sleep"), \
                mock.patch.object(launcher, "print", side_effect=say, create=True):
            before = set(threading.enumerate())
            launcher.watch_parent()
            deadline = _time.monotonic() + 3
            while "exit" not in calls and _time.monotonic() < deadline:
                sleep(0.01)
            got = list(calls)
            release()
            for t in set(threading.enumerate()) - before:
                t.join(5)
                self.assertFalse(t.is_alive(), f"{t.name} still running after the test")
        return got

    def test_blocked_print_does_not_hold_the_stop(self):
        import threading
        gate = threading.Event()
        try:
            calls = self.stop_with(lambda *a, **k: gate.wait(30), release=gate.set)
        finally:
            gate.set()
        self.assertEqual(calls, ["killpg", "exit"])

    def test_failing_print_does_not_end_the_watcher(self):
        def broken(*a, **k):
            raise OSError("stdout gone")
        self.assertEqual(self.stop_with(broken), ["killpg", "exit"])

    def test_failing_kill_still_exits(self):
        """own pass: a stop of the tree that raises (killpg, taskkill) ended the watch thread before its _exit."""
        def refused(*a):
            raise PermissionError("no")
        self.assertEqual(self.stop_with(lambda *a, **k: None, kill=refused), ["exit"])


class Round7StopOrderTest(unittest.TestCase):
    """tq259 round 7 (Codex r259f #4, design review r259g: helper guard cut): the watcher's stop sends the group's
    signal (Linux) or the bounded taskkill (Windows) before any thread start or print of its own; _exit always."""

    def run_stop(self, win, taskkill=None):
        import threading
        order = []
        real_start = threading.Thread.start

        def start(t):
            order.append("thread:" + t.name)
            if t.name == "watch-parent":
                real_start(t)
        with mock.patch.object(launcher, "IS_WIN", win), \
                mock.patch.dict(os.environ, {"BNGEARTH_PARENT": "4242"}), \
                mock.patch.object(launcher.os, "getppid", return_value=1), \
                mock.patch.object(launcher.os, "getpgid", return_value=77, create=True), \
                mock.patch.object(launcher.os, "killpg", create=True, side_effect=lambda *a: order.append("killpg")), \
                mock.patch.object(launcher.subprocess, "Popen", side_effect=taskkill_as_popen(
                    taskkill or (lambda *a, **k: order.append(("taskkill", k.get("timeout")))))), \
                mock.patch.object(launcher.os, "_exit", side_effect=lambda *a: order.append("exit")), \
                mock.patch.object(launcher.time, "sleep"), \
                mock.patch.object(threading.Thread, "start", start), \
                mock.patch.object(launcher, "print", create=True):
            if win:     # (the Windows gone(): the launcher's pid no longer opens)
                gone_k32 = mock.MagicMock()
                gone_k32.OpenProcess.return_value = 0
                with mock.patch("ctypes.WinDLL", create=True, return_value=gone_k32), \
                        mock.patch("ctypes.get_last_error", create=True, return_value=87):
                    self._go(order)
            else:
                self._go(order)
        return order

    def _go(self, order):
        import time as _t
        launcher.watch_parent()
        end = _t.monotonic() + 3
        while "exit" not in order and _t.monotonic() < end:
            _t.sleep(0.01)
        for t in threading_threads("watch-parent"):
            t.join(3)

    def test_linux_kill_before_any_thread_or_line(self):
        order = self.run_stop(False)
        # (the aside channel's drain is started by watch_parent before the watcher, round 9: Codex r259n P2 #3)
        self.assertEqual(order[:2], ["thread:watch-parent-log", "thread:watch-parent"], order)
        self.assertEqual(order[2], "killpg", order)
        self.assertEqual(order[-1], "exit")
        self.assertFalse([o for o in order[2:] if str(o).startswith("thread:")], "no thread after the watcher's")

    def test_windows_taskkill_bounded_and_first(self):
        order = self.run_stop(True)
        self.assertEqual(order[2], ("taskkill", 10), order)
        self.assertEqual(order[-1], "exit")

    def test_windows_taskkill_timeout_still_exits(self):
        import subprocess as sp

        def hung(*a, **k):
            raise sp.TimeoutExpired("taskkill", k.get("timeout"))
        self.assertEqual(self.run_stop(True, taskkill=hung)[-1], "exit")

    def test_no_sweep_after_reap(self):
        """design review r259g F4: _clear_leftovers sends no killpg (the reaped server's pid may name another group)."""
        rs = launcher.RestartingServer.__new__(launcher.RestartingServer)
        rs.proc = mock.Mock(pid=4321)
        with mock.patch.object(launcher, "IS_WIN", False), \
                mock.patch.object(launcher.os, "killpg", create=True) as kp:
            rs._clear_leftovers()
        kp.assert_not_called()


class Round8WindowsParentDeathTest(Round7StopOrderTest):
    """tq259 round 8 (Codex r259j #2): the PACKAGED Windows server (world_server=True) on a confirmed parent death sends
    the bounded taskkill first: no drain thread (a Thread.start that stalls skipped both), nothing before it. The
    drain stays on the explicit stop request (gone() False), as dev. (Round7's other cases rerun in this branch.)"""

    def _go(self, order):
        import time as _t
        launcher.watch_parent(world_server=True)
        end = _t.monotonic() + 3
        while "exit" not in order and _t.monotonic() < end:
            _t.sleep(0.01)
        for t in threading_threads("watch-parent"):
            t.join(3)

    def test_windows_taskkill_bounded_and_first(self):
        order = self.run_stop(True)
        self.assertEqual(order[2], ("taskkill", 10), order)
        self.assertNotIn("thread:server-stop", order, "no drain thread on the parent-death path")
        self.assertEqual(order[-1], "exit")

    def test_explicit_stop_drains_then_taskkill(self):
        """gone() False (the launcher asked for the stop: wait_parent_or_stop 1): dev's drain, then the taskkill."""
        import threading
        order = []
        real_start = threading.Thread.start

        def start(t):
            order.append("thread:" + t.name)
            if t.name == "watch-parent":
                real_start(t)
        k32 = mock.MagicMock()
        k32.OpenProcess.return_value = 5
        sr = mock.Mock()
        sr.wait_parent_or_stop.return_value = 1
        with mock.patch.object(launcher, "IS_WIN", True), \
                mock.patch.dict(os.environ, {"BNGEARTH_PARENT": "4242"}), \
                mock.patch("ctypes.WinDLL", create=True, return_value=k32), \
                mock.patch.object(launcher, "_srvrestart", return_value=sr), \
                mock.patch.object(launcher.subprocess, "Popen", side_effect=taskkill_as_popen(
                    lambda *a, **k: order.append(("taskkill", k.get("timeout"))))), \
                mock.patch.object(launcher.os, "_exit", side_effect=lambda *a: order.append("exit")), \
                mock.patch.object(launcher.time, "sleep"), \
                mock.patch.object(threading.Thread, "start", start), \
                mock.patch.object(launcher, "print", create=True):
            self._go(order)
        self.assertLess(order.index("thread:server-stop"), order.index(("taskkill", 10)), order)
        self.assertEqual(order[-1], "exit")


class Round9RestartClaimTest(unittest.TestCase):
    """tq259 round 9 (Codex r259n P3 #4): one server generation's exit is decided once, by the first observer to claim
    it (poll or wait, any thread): at most one start() for it, one refusal notice; every other observer of that
    generation sees the decision (the published successor, or the end) and never starts or publishes another."""

    def server(self, allow=True, start_gate=None):
        import threading
        old = mock.Mock(pid=1)
        old.poll.return_value = 3
        old.wait.return_value = 3
        made = []

        def start():
            if made:                # (the replacements: started after the first)
                if start_gate is not None:
                    start_gate.wait(5)
                new = mock.Mock(pid=10 + len(made))
                new.poll.return_value = None
                made.append(new)
                return new
            made.append(old)
            return old
        sr = mock.Mock(EXIT_CODE=3, MAX_RESTARTS=3, WINDOW_S=600)
        sr.wants_restart.side_effect = lambda c: c == 3
        sr.Limiter.return_value = mock.Mock(allow=mock.Mock(return_value=allow))
        self.patches = [mock.patch.object(launcher, "_srvrestart", return_value=sr),
                        mock.patch.object(launcher, "row"),
                        mock.patch.object(launcher, "problem"),
                        mock.patch.object(launcher, "server_port_busy", return_value=False)]
        self.mocks = [p.start() for p in self.patches]
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])
        rs = launcher.RestartingServer(start)
        return rs, made, threading

    def observe(self, rs, threading, calls):
        out = []
        ts = [threading.Thread(target=lambda c=c: out.append(c(rs))) for c in calls]
        for t in ts:
            t.start()
        return ts, out

    def test_two_polls_one_restart(self):
        import threading as th
        gate = th.Event()
        rs, made, threading = self.server(start_gate=gate)
        ts, out = self.observe(rs, threading, [lambda r: r.poll(), lambda r: r.poll()])
        import time as _t
        _t.sleep(0.2)               # (both observers saw the exit; the first is inside start())
        gate.set()
        for t in ts:
            t.join(5)
        self.assertEqual(len(made), 2, f"one replacement for one exit: {len(made) - 1} started")
        self.assertIs(rs.proc, made[1])
        self.assertEqual(out, [None, None])
        self.assertEqual(rs.restarts, 1)

    def test_poll_and_wait_one_restart(self):
        import threading as th
        gate = th.Event()
        rs, made, threading = self.server(start_gate=gate)
        ts, out = self.observe(rs, threading, [lambda r: r.poll(), lambda r: r.wait()])
        import time as _t
        _t.sleep(0.2)
        for m in made[1:]:
            m.wait.return_value = 0
        gate.set()
        for t in ts:
            t.join(5)
        self.assertEqual(len(made), 2, f"one replacement for one exit: {len(made) - 1} started")

    def test_refused_restart_said_once(self):
        rs, made, threading = self.server(allow=False)
        ts, out = self.observe(rs, threading, [lambda r: r.poll(), lambda r: r.poll()])
        for t in ts:
            t.join(5)
        self.assertTrue(set(out) <= {3, None}, out)   # (None: a poll while the other observer decided: not ended yet)
        self.assertEqual(rs.poll(), 3, "the end, decided once")
        self.assertEqual(len(made), 1)
        self.assertEqual(self.mocks[2].call_count, 1, "the refusal said once for one exit")
        self.assertEqual(rs.limiter.allow.call_count, 1, "the budget asked once for one exit")

    def test_poll_during_another_observers_restart_returns_at_once(self):
        # (own pass, round 9: a poll from the game loop or wait_server_ready while another thread restarts this
        # generation waited for the claim: the port wait PORT_FREE_S and the whole start_server; a restart in progress
        # is a server not ended: None at once, nothing started)
        import threading as th
        gate = th.Event()
        rs, made, threading = self.server(start_gate=gate)
        first, _ = self.observe(rs, threading, [lambda r: r.poll()])
        import time as _t
        _t.sleep(0.2)               # (the first observer is inside start())
        second, out = self.observe(rs, threading, [lambda r: r.poll()])
        second[0].join(2)
        alive = second[0].is_alive()
        gate.set()
        for t in first + second:
            t.join(5)
        self.assertFalse(alive, "the second poll waited for the first observer's restart")
        self.assertEqual(out, [None])
        self.assertEqual(len(made), 2, "one replacement")
        self.assertEqual(rs.poll(), None, "the successor runs")


class Round9WatcherNoThreadTest(unittest.TestCase):
    """tq259 round 9 (Codex r259n P2 #3): the parent watcher creates no thread on any path from its start to _exit
    (Linux after the group's SIGTERM, Windows after a failed or timed-out taskkill, the Windows access-denied retry);
    its lines go through a channel made before the watcher started (a queue drained by a thread started then), and
    every line still reaches the console."""

    def watch(self, win, taskkill=None, open_errors=(87,)):
        import threading
        import time as _t
        made = []                       # (thread that called start, thread started)
        real_start = threading.Thread.start
        lines = []

        def start(t):
            made.append((threading.current_thread().name, t.name))
            real_start(t)
        errors = list(open_errors)
        done = []
        k32 = mock.MagicMock()
        k32.OpenProcess.return_value = 0
        with mock.patch.object(launcher, "IS_WIN", win), \
                mock.patch.dict(os.environ, {"BNGEARTH_PARENT": "4242"}), \
                mock.patch.object(launcher.os, "getppid", return_value=1), \
                mock.patch.object(launcher.os, "getpgid", return_value=77, create=True), \
                mock.patch.object(launcher.os, "killpg", create=True), \
                mock.patch.object(launcher.subprocess, "Popen",
                                  side_effect=taskkill_as_popen(taskkill or (lambda *a, **k: None))), \
                mock.patch.object(launcher.os, "_exit", side_effect=lambda *a: done.append("exit")), \
                mock.patch.object(launcher.time, "sleep"), \
                mock.patch.object(threading.Thread, "start", start), \
                mock.patch.object(launcher, "print", create=True, side_effect=lambda *a, **k: lines.append(a[0])), \
                mock.patch("ctypes.WinDLL", create=True, return_value=k32), \
                mock.patch("ctypes.get_last_error", create=True,
                           side_effect=lambda: errors.pop(0) if len(errors) > 1 else errors[0]):
            before = set(threading.enumerate())
            launcher.watch_parent()
            end = _t.monotonic() + 3
            while not done and _t.monotonic() < end:
                _t.sleep(0.01)
            for t in set(threading.enumerate()) - before:
                t.join(3)
                self.assertFalse(t.is_alive(), f"{t.name} still running")
        self.assertEqual(done, ["exit"])
        return made, lines

    def check(self, made, lines, want):
        self.assertEqual([m for m in made if m[0] == "watch-parent"], [], "no thread started by the watcher")
        for w in want:
            self.assertTrue(any(w in line for line in lines), (w, lines))

    def test_linux_after_sigterm(self):
        self.check(*self.watch(False), ["the launcher is gone"])

    def test_windows_failed_taskkill(self):
        def refused(*a, **k):
            raise OSError("no taskkill")
        self.check(*self.watch(True, taskkill=refused), ["the launcher is gone"])

    def test_windows_taskkill_timeout(self):
        def hung(*a, **k):
            raise subprocess.TimeoutExpired("taskkill", k.get("timeout"))
        self.check(*self.watch(True, taskkill=hung), ["the launcher is gone"])

    def test_windows_access_denied_retry(self):
        self.check(*self.watch(True, open_errors=(5, 87)), ["cannot confirm launcher state (Windows error 5)",
                                                            "the launcher is gone"])


def taskkill_double(log, wait=None, spawn=None):
    """A subprocess.Popen double for the Windows taskkill (tq259 round 16, Codex r259t P2-1). subprocess.run itself is
    NOT replaced: a run(capture_output=True) shows here as its stdout/stderr PIPEs and its communicate() (the reader
    threads CPython 3.12 starts on Windows, and the deadline-free communicate() after a timeout)."""
    def make(args, *a, **kw):
        log.append(("popen", list(args), dict(kw)))
        if spawn:
            spawn(args, kw)
        p = mock.MagicMock(pid=999, returncode=None, stdin=None, stdout=None, stderr=None)
        p.__enter__.return_value = p
        p.__exit__.return_value = False

        def w(timeout=None):
            log.append(("wait", timeout))
            return wait(timeout) if wait else 0
        p.wait.side_effect = w
        p.communicate.side_effect = lambda *a, **k: (log.append(("communicate", k.get("timeout"))), (None, None))[1]
        p.kill.side_effect = lambda: log.append(("kill",))
        p.poll.side_effect = lambda: 0
        return p
    return make


def taskkill_as_popen(fn):
    """The older tests' taskkill fakes, fn(args, timeout=...) as they were for subprocess.run, behind a Popen double
    (round 16: the taskkill is a Popen and a bounded wait): fn runs at the first wait with that wait's timeout, so
    what it raises (OSError, TimeoutExpired) comes from there; the wait after the kill returns."""
    def make(args, *a, **kw):
        waits = []

        def wait(timeout):
            waits.append(timeout)
            if len(waits) == 1:
                fn(args, timeout=timeout)
            return 1
        return taskkill_double([], wait)(args, *a, **kw)
    return make


def check_taskkill(case, log, pid, timed_out=False):
    """One threadless, bounded taskkill: Popen with stdin/stdout/stderr DEVNULL (no capture_output, no PIPE), never
    communicate(), every wait with a timeout of at most 10 s; after a timeout, kill and one more bounded wait."""
    popens = [e for e in log if e[0] == "popen"]
    case.assertEqual(len(popens), 1, log)
    _, args, kw = popens[0]
    case.assertEqual(args, ["taskkill", "/T", "/F", "/PID", str(pid)])
    for name in ("stdin", "stdout", "stderr"):
        case.assertIs(kw.get(name), subprocess.DEVNULL, (name, kw))
    case.assertNotIn("capture_output", kw)
    case.assertNotIn(subprocess.PIPE, kw.values(), kw)
    case.assertFalse([e for e in log if e[0] == "communicate"], log)
    waits = [e[1] for e in log if e[0] == "wait"]
    case.assertTrue(waits, log)
    for t in waits:
        case.assertIsNotNone(t, log)
        case.assertTrue(0 < t <= 10, log)
    if timed_out:
        case.assertIn(("kill",), log)
        case.assertEqual(len(waits), 2, log)


class Round16TaskkillTest(unittest.TestCase):
    """tq259 round 16 (Codex r259t P2-1): nothing on the parent-death path starts a thread or blocks unbounded. The
    Windows taskkill (the watcher's, the launcher's stop, BeamMP's stop) is one Popen with stdin/stdout/stderr DEVNULL
    and a bounded wait: no capture_output (CPython 3.12 starts a reader thread per PIPE on Windows before it checks
    the timeout, and run()'s communicate() after a timeout has no deadline)."""

    def watch(self, wait=None, spawn=None, world_server=False):
        import threading
        import time as _t
        log, done, made = [], [], []
        real_start = threading.Thread.start

        def start(t):
            made.append((threading.current_thread().name, t.name))
            real_start(t)
        k32 = mock.MagicMock()
        k32.OpenProcess.return_value = 0
        with mock.patch.object(launcher, "IS_WIN", True), \
                mock.patch.dict(os.environ, {"BNGEARTH_PARENT": "4242"}), \
                mock.patch.object(launcher.subprocess, "Popen", side_effect=taskkill_double(log, wait, spawn)), \
                mock.patch.object(launcher.os, "_exit", side_effect=lambda *a: done.append("exit")), \
                mock.patch.object(launcher.time, "sleep"), \
                mock.patch.object(threading.Thread, "start", start), \
                mock.patch.object(launcher, "print", create=True), \
                mock.patch("ctypes.WinDLL", create=True, return_value=k32), \
                mock.patch("ctypes.get_last_error", create=True, return_value=87):
            launcher.watch_parent(world_server=world_server)
            end = _t.monotonic() + 3
            while not done and _t.monotonic() < end:
                _t.sleep(0.01)
            for t in threading_threads("watch-parent"):
                t.join(3)
        self.assertEqual(done, ["exit"])
        self.assertEqual([m for m in made if m[0] == "watch-parent"], [], "no thread started by the watcher")
        return log

    def test_parent_death_taskkill(self):
        for ws in (False, True):
            check_taskkill(self, self.watch(world_server=ws), os.getpid())

    def test_parent_death_taskkill_timeout(self):
        calls = []

        def wait(timeout):
            calls.append(timeout)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired("taskkill", timeout)
            return 1
        check_taskkill(self, self.watch(wait=wait), os.getpid(), timed_out=True)

    def test_parent_death_kill_wait_that_times_out_too(self):
        def wait(timeout):
            raise subprocess.TimeoutExpired("taskkill", timeout)
        check_taskkill(self, self.watch(wait=wait), os.getpid(), timed_out=True)

    def test_parent_death_taskkill_not_started(self):
        def spawn(args, kw):
            raise OSError("no taskkill")
        log = self.watch(spawn=spawn)
        self.assertEqual([e[0] for e in log], ["popen"], log)

    def test_launcher_stop(self):
        log = []
        with mock.patch.object(launcher, "IS_WIN", True), mock.patch.object(launcher, "row"), \
                mock.patch.object(launcher._srvrestart(), "request_stop", return_value=False), \
                mock.patch.object(launcher.subprocess, "Popen", side_effect=taskkill_double(log)):
            proc = mock.Mock(pid=1234)
            proc.poll.return_value = None
            launcher.stop_server(proc)
        check_taskkill(self, log, 1234)
        proc.wait.assert_called_once_with(15)

    def test_bmp_stop(self):
        import bmplaunch
        log = []
        with mock.patch.object(bmplaunch, "IS_WIN", True), \
                mock.patch.object(bmplaunch.subprocess, "Popen", side_effect=taskkill_double(log)):
            proc = mock.Mock(pid=4242)
            proc.poll.return_value = None
            bmplaunch.stop(proc)
        check_taskkill(self, log, 4242)
        proc.wait.assert_called_once_with(timeout=10)

    def test_real_child_bounded_and_threadless(self):
        """The helper with a REAL child (a sleeper in taskkill's place; subprocess itself not replaced): the bounded
        wait times out, the child is killed and reaped within a bound, and no thread is started."""
        import threading
        import time as _t
        import bmplaunch
        real_popen = subprocess.Popen
        children, made = [], []

        def sleeper(args, **kw):
            p = real_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kw)
            children.append(p)
            return p
        real_start = threading.Thread.start

        def start(t):
            made.append(t.name)
            real_start(t)
        for mod in (launcher, bmplaunch):
            with self.subTest(mod=mod.__name__), \
                    mock.patch.object(mod.subprocess, "Popen", side_effect=sleeper), \
                    mock.patch.object(threading.Thread, "start", start):
                t0 = _t.monotonic()
                mod.taskkill_tree(1234, timeout=0.3)
                self.assertLess(_t.monotonic() - t0, 5)
            self.assertEqual(made, [], "no thread started")
            self.assertIsNotNone(children[-1].poll(), "the child was killed and reaped")


class Round16PathSweepTest(unittest.TestCase):
    """tq259 round 16 (Codex r259t P2-1), a source sweep of the parent-death and stop paths (launcher.watch_parent with
    its nested functions, _aside_channel, stop_server, taskkill_tree; bmplaunch.stop, taskkill_tree): no
    subprocess.run/call/check_output (their timeout path waits without a deadline), no PIPE or capture_output, every
    Popen with stdin/stdout/stderr DEVNULL, no communicate(), no wait()/join() without a timeout; and the literal
    taskkill command only inside taskkill_tree in both modules (no site bypasses the helper)."""

    PATHS = {"launcher.py": ("watch_parent", "_aside_channel", "stop_server", "taskkill_tree"),
             "bmplaunch.py": ("stop", "taskkill_tree")}

    def funcs(self, name):
        import ast
        src = Path(__file__).resolve().parents[2].joinpath(name).read_text(encoding="utf-8")
        tree = ast.parse(src)
        return tree, {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}

    def test_no_pipe_or_unbounded_call_on_the_path(self):
        import ast
        for name, wanted in self.PATHS.items():
            _, fs = self.funcs(name)
            for fn in wanted:
                self.assertIn(fn, fs, (name, fn))
                for node in ast.walk(fs[fn]):
                    if isinstance(node, ast.Attribute) and node.attr in ("PIPE", "capture_output"):
                        self.fail(f"{name}:{node.lineno} {fn} uses {node.attr}")
                    if not isinstance(node, ast.Call):
                        continue
                    f = node.func
                    attr = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                    kws = {k.arg: k.value for k in node.keywords}
                    where = f"{name}:{node.lineno} {fn}"
                    self.assertNotIn("capture_output", kws, where)
                    if attr in ("run", "call", "check_call", "check_output", "getoutput", "getstatusoutput") and \
                            isinstance(f, ast.Attribute) and getattr(f.value, "id", "") == "subprocess":
                        self.fail(f"{where}: subprocess.{attr}")
                    if attr == "communicate":
                        self.fail(f"{where}: communicate()")
                    if attr == "Popen":
                        for std in ("stdin", "stdout", "stderr"):
                            v = kws.get(std)
                            self.assertTrue(isinstance(v, ast.Attribute) and v.attr == "DEVNULL", (where, std))
                    if attr in ("wait", "join") and not node.args and "timeout" not in kws:
                        self.fail(f"{where}: {attr}() without a timeout")

    def test_taskkill_only_in_the_helper(self):
        import ast
        for name in self.PATHS:
            tree, fs = self.funcs(name)
            self.assertIn("taskkill_tree", fs, name)
            inside = {id(n) for n in ast.walk(fs["taskkill_tree"])}
            for node in ast.walk(tree):     # (a command list naming taskkill; TimeoutExpired("taskkill") is a label)
                if isinstance(node, ast.List) and node.elts and isinstance(node.elts[0], ast.Constant) and \
                        node.elts[0].value == "taskkill":
                    self.assertIn(id(node), inside, f"{name}:{node.lineno} taskkill outside taskkill_tree")
        # the command itself is native now: in lifetime.rs only life_taskkill_tree names it
        root = Path(__file__).resolve().parents[2]
        rust = (root / "native" / "earthfast" / "src" / "lifetime.rs").read_text(encoding="utf-8")
        start = rust.index("fn life_taskkill_tree")
        end = rust.index("\n}\n", start)
        found = [m.start() for m in re.finditer(r'"taskkill",', rust)]
        self.assertTrue(found, "no taskkill command in lifetime.rs")
        for at in found:
            self.assertTrue(start < at < end, "taskkill outside life_taskkill_tree")


class Round17TaskkillTimeoutTest(unittest.TestCase):
    """tq259 round 17 (Codex r259w P3-1). Invariant: taskkill_tree returns an exit code only when taskkill finished on
    its own within its deadline; after a timeout it is None, whatever the cleanup kill and wait then did, so every
    caller takes its own kill fallback at once (not another 15 s / 10 s wait for a target taskkill never stopped)."""

    # (first wait, cleanup) -> expected; "kill" raises OSError from kill(), "late" times out the cleanup wait too
    CASES = (("ok", None, 0), ("code", None, 128), ("timeout", "reaped", None), ("timeout", "late", None),
             ("timeout", "kill", None))

    def double(self, first, cleanup, log):
        def make(args, *a, **kw):
            log.append(("popen", list(args)))
            p = mock.MagicMock(pid=999)
            waits = []

            def wait(timeout=None):
                waits.append(timeout)
                log.append(("wait", timeout))
                if len(waits) == 1:
                    if first == "timeout":
                        raise subprocess.TimeoutExpired("taskkill", timeout)
                    return 128 if first == "code" else 0
                if cleanup == "late":
                    raise subprocess.TimeoutExpired("taskkill", timeout)
                return 1                    # (the killed taskkill's own exit code)

            def kill():
                log.append(("kill",))
                if cleanup == "kill":
                    raise OSError("access denied")
            p.wait.side_effect = wait
            p.kill.side_effect = kill
            return p
        return make

    def test_helper_result(self):
        import bmplaunch
        for mod in (launcher, bmplaunch):
            for first, cleanup, want in self.CASES:
                with self.subTest(mod=mod.__name__, first=first, cleanup=cleanup):
                    log = []
                    with mock.patch.object(mod.subprocess, "Popen", side_effect=self.double(first, cleanup, log)):
                        self.assertEqual(mod.taskkill_tree(1234, timeout=10), want, log)

    def test_real_child_timeout_is_none(self):
        """A REAL sleeper in taskkill's place: the wait times out, the sleeper is killed and reaped (its exit code is
        there to be had) and the helper still says None."""
        import bmplaunch
        real_popen = subprocess.Popen
        for mod in (launcher, bmplaunch):
            kids = []

            def sleeper(args, **kw):
                kids.append(real_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kw))
                return kids[-1]
            with self.subTest(mod=mod.__name__), mock.patch.object(mod.subprocess, "Popen", side_effect=sleeper):
                self.assertIsNone(mod.taskkill_tree(1234, timeout=0.3))
                self.assertIsNotNone(kids[-1].poll())

    def target(self):
        proc = mock.Mock(pid=4321)
        proc.poll.return_value = None
        return proc

    def test_launcher_stop_kills_at_once(self):
        for first, cleanup, want in self.CASES:
            with self.subTest(first=first, cleanup=cleanup):
                log = []
                proc = self.target()
                with mock.patch.object(launcher, "IS_WIN", True), mock.patch.object(launcher, "row"), \
                        mock.patch.object(launcher._srvrestart(), "request_stop", return_value=False), \
                        mock.patch.object(launcher.subprocess, "Popen", side_effect=self.double(first, cleanup, log)):
                    launcher.stop_server(proc)
                if want is None:            # (no wait on the target before its kill)
                    proc.kill.assert_called_once_with()
                    self.assertEqual(proc.wait.call_args_list, [mock.call(timeout=5)], log)
                else:
                    proc.kill.assert_not_called()
                    self.assertEqual(proc.wait.call_args_list, [mock.call(15)], log)

    def test_bmp_stop_kills_at_once(self):
        import bmplaunch
        for first, cleanup, want in self.CASES:
            with self.subTest(first=first, cleanup=cleanup):
                log = []
                proc = self.target()
                with mock.patch.object(bmplaunch, "IS_WIN", True), \
                        mock.patch.object(bmplaunch.subprocess, "Popen", side_effect=self.double(first, cleanup, log)):
                    bmplaunch.stop(proc)
                if want is None:
                    proc.kill.assert_called_once_with()
                    self.assertEqual(proc.wait.call_args_list, [mock.call(timeout=5)], log)
                else:
                    proc.kill.assert_not_called()
                    self.assertEqual(proc.wait.call_args_list, [mock.call(timeout=10)], log)


@unittest.skipIf(os.name == "nt", "POSIX process groups")
class Round8ReapRaceTest(unittest.TestCase):
    """tq259 round 8 (Codex r259j #1): stop_server signals the server's group only while that Popen is unreaped: under
    its reap lock (every Popen reap happens under it) with returncode None. A follower thread (echo_server_log,
    RestartingServer._follow) polling the same Popen during stop_server's row() reaped it first, and the killpg then
    named a group number that may have been reused. Real short child in its own session; killpg checked, then real."""

    def spawn(self, seconds, private_lock=True):
        p = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"], start_new_session=True)
        self.addCleanup(lambda: p.poll() is None and (p.kill(), p.wait()))
        if not private_lock:    # (another Python's Popen: its reap lock is no _thread.LockType or not there at all)
            import threading
            p._waitpid_lock = threading.RLock()
        wrap = getattr(launcher, "ServerProc", None)     # (start_server's own handle: the launcher's reap lock)
        return wrap(p) if wrap else p

    def stop_with_follower(self, proc, row_s):
        import threading
        import time as _t
        bad, sent, done = [], [], threading.Event()
        real_killpg = os.killpg

        def checked(pgid, sig):
            lock = getattr(proc, "_reap_lock", None)     # (the launcher's own lock, never CPython's private one)
            if proc.returncode is not None or lock is None or not lock.locked():
                bad.append((pgid, sig, proc.returncode))
                return              # (never a real signal to a reaped group)
            sent.append(sig)
            real_killpg(pgid, sig)

        def follow():
            while not done.is_set() and proc.poll() is None:
                _t.sleep(0.005)
        t = threading.Thread(target=follow, daemon=True)
        t.start()
        with mock.patch.object(launcher, "IS_WIN", False), \
                mock.patch.object(launcher, "row", side_effect=lambda *a, **k: _t.sleep(row_s)), \
                mock.patch.object(launcher.os, "killpg", side_effect=checked):
            launcher.stop_server(proc)
        done.set()
        t.join(3)
        return bad, sent

    def test_reaped_during_row_gets_no_signal(self):
        proc = self.spawn(0.2)
        bad, sent = self.stop_with_follower(proc, 0.8)
        self.assertEqual(bad, [], "a group signal after the follower reaped the server")
        self.assertEqual(sent, [])
        self.assertIsNotNone(proc.returncode)

    def test_live_server_signalled_under_its_reap_lock(self):
        proc = self.spawn(30)
        bad, sent = self.stop_with_follower(proc, 0.0)
        self.assertEqual(bad, [])
        self.assertEqual(sent[:1], [launcher.signal.SIGTERM])
        self.assertIsNotNone(proc.returncode)

    def test_no_private_popen_lock_needed(self):
        """tq259 round 8 own pass: the guarantee is the launcher's own reap lock (ServerProc), not CPython's private
        Popen._waitpid_lock: on a Python without it the signal is still sent only under a lock every reap takes."""
        proc = self.spawn(30, private_lock=False)
        bad, sent = self.stop_with_follower(proc, 0.0)
        self.assertEqual(bad, [])
        self.assertEqual(sent[:1], [launcher.signal.SIGTERM])
        self.assertIsNotNone(proc.returncode)

    def test_follower_poll_waits_for_the_signal(self):
        """A follower's poll() during the group signal waits until the signal was sent (it cannot reap in between)."""
        import signal
        import threading
        proc = self.spawn(30)
        seen = []

        def checked(pgid, sig):
            t = threading.Thread(target=lambda: seen.append(proc.poll()), daemon=True)
            t.start()
            t.join(0.3)
            seen.append(("follower done before the signal", not t.is_alive()))
            os.kill(proc.pid, signal.SIGKILL)       # (the test's own child, unreaped: its pid is still its own)
        with mock.patch.object(launcher.os, "killpg", side_effect=checked):
            self.assertTrue(launcher.signal_group(proc, signal.SIGTERM))
        self.assertEqual(seen[0], ("follower done before the signal", False))
        self.assertIsNotNone(proc.wait(5))

    def test_server_proc_wait_polls_and_times_out(self):
        """ServerProc.wait never holds the reap lock across a blocking waitpid; a timeout raises TimeoutExpired."""
        proc = self.spawn(30)
        with self.assertRaises(subprocess.TimeoutExpired):
            proc.wait(0.2)
        self.assertFalse(proc._reap_lock.locked())
        proc.kill()
        self.assertIsNotNone(proc.wait(5))

    def test_start_server_returns_its_own_handle(self):
        raw = mock.Mock(pid=77)
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(launcher.subprocess, "Popen", return_value=raw), \
                mock.patch.object(launcher.threading, "Thread"):
            got = launcher.start_server(folder, [], os.path.join(folder, "server.log"))
        self.assertIsInstance(got, launcher.ServerProc)
        self.assertEqual(got.pid, 77)

    def test_restart_published_during_a_stop_is_stopped(self):
        """RestartingServer: a stop arriving while a restart starts the next server stops that server (stop_server
        read the old proc; the new one was published after)."""
        old, new = mock.Mock(pid=1), mock.Mock(pid=2)
        rs = launcher.RestartingServer.__new__(launcher.RestartingServer)
        rs.port, rs.log_path, rs.restarts, rs.stopping, rs.proc = 1, None, 0, False, old
        rs._claim, rs._ended = __import__("threading").RLock(), None
        rs.limiter = mock.Mock(allow=mock.Mock(return_value=True))

        def start():
            rs.stopping = True          # (stop_server ran meanwhile, on the old proc)
            return new
        rs.start = start
        sr = mock.Mock(wants_restart=mock.Mock(return_value=True))
        with mock.patch.object(launcher, "_srvrestart", return_value=sr), mock.patch.object(launcher, "row"), \
                mock.patch.object(launcher, "server_port_busy", return_value=False), \
                mock.patch.object(launcher, "stop_server") as stop:
            rs._again(sr.EXIT_CODE)
        stop.assert_called_once_with(new)

    def test_no_game_wait_holds_no_reap_lock(self):
        """--no-game waits by polling (wait_server): no thread holds the reap lock across a blocking waitpid, so
        stop_server never waits for it."""
        server = mock.Mock()
        server.poll.side_effect = [None, None, 0]
        with mock.patch.object(launcher.time, "sleep"):
            launcher.wait_server(server)
        server.wait.assert_not_called()


def threading_threads(name):
    import threading
    return [t for t in threading.enumerate() if t.name == name]


class ParentDeathTest(unittest.TestCase):
    """tq259 round 4 (Codex r259c #2): Linux, arm_parent_death covers the server from its first line to START_GUARD
    with the kernel's parent-death signal. The kernel sends it when the launcher's THREAD that started the server ends
    too (a restart from a short-lived thread), so the handler stops only when the parent pid is not the launcher."""

    def arm(self, ppid, prctl=True, parent="4242", prev="PREV", inherited=(), disarm_prctl=None):
        if launcher.PDEATH_SIG is None or not hasattr(launcher.signal, "pthread_sigmask"):
            # (Windows: arm_parent_death returns False at its first line there (IS_WIN; PDEATH_SIG is None, no
            # SIGUSR2), and signal has no pthread_sigmask / SIG_UNBLOCK for this fake: test_windows_arms_nothing)
            self.skipTest("arm_parent_death is Linux only (PR_SET_PDEATHSIG, SIGUSR2, pthread_sigmask)")
        seen = []
        printed = []
        handlers = {}

        def sig(n, h):
            old = handlers.get(n, prev)
            handlers[n] = h
            seen.append(("signal", n, h if not callable(h) else "handler"))
            return old
        ppids = iter(ppid) if isinstance(ppid, list) else None
        env = {"BNGEARTH_PARENT": parent} if parent is not None else {}
        launcher._PDEATH.clear()
        stack = ExitStack()
        stack.enter_context(mock.patch.object(launcher, "IS_WIN", False))
        stack.enter_context(mock.patch.object(launcher.sys, "platform", "linux"))
        stack.enter_context(mock.patch.dict(os.environ, env, clear=False))
        if parent is None:
            os.environ.pop("BNGEARTH_PARENT", None)
        stack.enter_context(mock.patch.object(launcher.os, "getppid",
                                              side_effect=lambda: next(ppids) if ppids else ppid))
        stack.enter_context(mock.patch.object(launcher.signal, "signal", side_effect=sig))
        names = {launcher.signal.SIG_UNBLOCK: "unblock", launcher.signal.SIG_BLOCK: "block"}
        stack.enter_context(mock.patch.object(launcher.signal, "pthread_sigmask", create=True,
                                              side_effect=lambda how, s: seen.append((names[how], sorted(s))) or
                                              set(inherited)))
        stack.enter_context(mock.patch.object(launcher, "_set_pdeathsig", side_effect=lambda n: seen.append(
            ("prctl", n)) or (disarm_prctl if n == 0 and disarm_prctl is not None else prctl)))
        stack.enter_context(mock.patch.object(launcher.os, "getpgid", return_value=77, create=True))
        stack.enter_context(mock.patch.object(launcher.os, "killpg", create=True,
                                              side_effect=lambda g, s: seen.append(("kill", g))))
        stack.enter_context(mock.patch.object(launcher.os, "_exit", side_effect=lambda c: seen.append(("exit", c))))
        stack.enter_context(mock.patch("builtins.print", side_effect=lambda *a, **k: printed.append(a)))
        stack.enter_context(mock.patch.object(launcher.sys.stdout, "flush",
                                              side_effect=lambda: printed.append("flush")))
        with stack:
            armed = launcher.arm_parent_death()
            handler = handlers.get(launcher.PDEATH_SIG)
            calls = {"armed": armed, "seen": list(seen), "handler": handler}
            if callable(handler):
                del seen[:]
                handler(launcher.PDEATH_SIG, None)
                calls["on_signal"] = list(seen)
                calls["printed"] = list(printed)
                del seen[:]
                calls["disarmed"] = launcher.disarm_parent_death()
                calls["disarm"] = list(seen)
                calls["left"] = dict(launcher._PDEATH)
        launcher._PDEATH.clear()
        return calls

    def test_launcher_thread_ending_is_not_the_launcher(self):
        c = self.arm(4242)
        self.assertTrue(c["armed"])
        self.assertEqual(c["seen"], [("signal", launcher.PDEATH_SIG, "handler"),
                                     ("unblock", [launcher.PDEATH_SIG]), ("prctl", launcher.PDEATH_SIG)],
                         "the handler before the kernel's signal (a signal in between would kill the server); the "
                         "signal unblocked (an inherited mask)")
        self.assertEqual(c["on_signal"], [], "the parent is still the launcher: a thread of it ended")

    def test_launcher_gone_stops_the_group(self):
        c = self.arm([4242, 1])         # at arming the launcher; at the signal init (or a subreaper)
        self.assertEqual(c["on_signal"], [("kill", 77), ("exit", 1)])
        self.assertEqual(c["printed"], [], "no print or flush in the death path (round 5, Codex r259d #2)")

    def test_inherited_blocked_mask_is_put_back(self):
        c = self.arm(4242, inherited={launcher.PDEATH_SIG})
        self.assertTrue(c["disarmed"])
        self.assertEqual(c["disarm"], [("prctl", 0), ("block", [launcher.PDEATH_SIG]),
                                       ("signal", launcher.PDEATH_SIG, "PREV")],
                         "the signal off, then the inherited mask back (the worker processes inherit dev's mask)")

    def test_disarm_failure_keeps_the_handler_and_says_so(self):
        c = self.arm(4242, inherited={launcher.PDEATH_SIG}, disarm_prctl=False)
        self.assertFalse(c["disarmed"], "an error, never a silent hand-over")
        self.assertEqual(c["disarm"], [("prctl", 0)], "the launcher check and the unblocked signal stay: the default "
                                                      "SIGUSR2 action would end the server at a launcher thread's end")
        self.assertIn("prev", c["left"])

    def test_launcher_gone_before_arming_stops_at_once(self):
        c = self.arm(1)
        self.assertEqual(c["seen"][-2:], [("kill", 77), ("exit", 1)], "the kernel sends nothing for a parent "
                                                                       "already gone")

    def test_disarm_turns_the_signal_off_before_the_handler_goes(self):
        c = self.arm(4242)
        self.assertTrue(c["disarmed"])
        self.assertEqual(c["disarm"], [("prctl", 0), ("signal", launcher.PDEATH_SIG, "PREV")],
                         "the signal off first: the default SIGUSR2 action would end the server; a mask that did not "
                         "block it is left as is")

    def test_prctl_refused_puts_the_handler_back(self):
        c = self.arm(4242, prctl=False)
        self.assertFalse(c["armed"])
        self.assertEqual(c["seen"], [("signal", launcher.PDEATH_SIG, "handler"), ("unblock", [launcher.PDEATH_SIG]),
                                     ("prctl", launcher.PDEATH_SIG), ("signal", launcher.PDEATH_SIG, "PREV")],
                         "never armed: nothing to turn off, the handler back")

    def test_no_launcher_pid_arms_nothing(self):
        for parent in (None, "", "0", "x"):
            c = self.arm(4242, parent=parent)
            self.assertFalse(c["armed"])
            self.assertEqual(c["seen"], [])

    def test_windows_arms_nothing(self):
        with mock.patch.object(launcher, "IS_WIN", True), mock.patch.dict(os.environ, {"BNGEARTH_PARENT": "5"}), \
                mock.patch.object(launcher, "_set_pdeathsig") as prctl:
            self.assertFalse(launcher.arm_parent_death())
        prctl.assert_not_called()


# B: the server's first lines (arm, then block on opening a FIFO, as a settings path that blocks on open would).
# Its handler is wrapped to write "sig" so the test sees the kernel's signal arrive.
_SERVER = r"""
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import launcher
out = open(sys.argv[2], "a", buffering=1)
if not launcher.arm_parent_death():
    out.write("not armed\n"); sys.exit(3)
inner = signal.getsignal(launcher.PDEATH_SIG)
def wrapped(n, f):
    out.write("sig %d\n" % os.getppid())
    inner(n, f)
signal.signal(launcher.PDEATH_SIG, wrapped)
out.write("armed\n")
open(sys.argv[3]).read()
out.write("unblocked\n")
"""

# A: the launcher. mode "thread": B started from a thread that ends once B is armed; A lives on and reports whether
# B is still running. mode "exit": A prints B's pid once armed and exits.
_LAUNCHER = r"""
import os, subprocess, sys, threading, time
root, out, fifo, mode = sys.argv[1:5]
env = dict(os.environ, BNGEARTH_PARENT=str(os.getpid()))
box = {}
def armed():
    end = time.monotonic() + 20
    while time.monotonic() < end:
        try:
            if "armed" in open(out).read():
                return True
        except OSError:
            pass
        time.sleep(0.02)
    return False
def start():
    if mode == "thread":        # (this thread forks with the signal blocked: an inherited mask, arm unblocks it)
        import signal
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR2})
    box["p"] = subprocess.Popen([sys.executable, "-I", "-c", sys.argv[5], root, out, fifo], env=env,
                                start_new_session=True)
    box["armed"] = armed()
if mode == "thread":
    t = threading.Thread(target=start); t.start(); t.join()
    time.sleep(1.0)
    alive = box["p"].poll() is None
    print("pid", box["p"].pid, "armed", box["armed"], "alive", alive, flush=True)
    box["p"].kill(); box["p"].wait()
else:
    start()
    print("pid", box["p"].pid, "armed", box["armed"], flush=True)
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux PR_SET_PDEATHSIG")
class ParentDeathSpawnTest(unittest.TestCase):
    """Real processes: the launcher (A) starts the server (B, its own session as start_server does, so its group
    kill cannot reach this test runner)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "out")
        self.fifo = os.path.join(self.tmp.name, "fifo")
        os.mkfifo(self.fifo)
        self.pids = []

    def tearDown(self):
        # B is not this runner's child (A started it; A, or init once A is gone, reaps it), so its pid may name another
        # process by now: no signal to it (tq259 round 7 own pass). A B still blocked in open() of the FIFO is let go
        # through the FIFO instead (it reads end-of-file and exits); none waiting: ENXIO, nothing to do.
        try:
            os.close(os.open(self.fifo, os.O_WRONLY | os.O_NONBLOCK))
        except OSError:
            pass
        self.tmp.cleanup()

    def test_teardown_signals_no_pid(self):
        """own pass: tearDown sent SIGKILL to B's pid, which this runner never started and cannot know is unreaped."""
        self.pids.append(os.getpid())
        with mock.patch.object(os, "kill") as kill, mock.patch.object(os, "killpg", create=True) as killpg:
            self.tearDown()
            self.setUp()            # (the real tearDown after this test has a folder to clean)
        kill.assert_not_called()
        killpg.assert_not_called()

    def launcher(self, mode):
        root = str(Path(launcher.__file__).resolve().parent)
        r = subprocess.run([sys.executable, "-I", "-c", _LAUNCHER, root, self.out, self.fifo, mode, _SERVER],
                           capture_output=True, text=True, timeout=60)
        words = r.stdout.split()
        self.assertIn("pid", words, r.stdout + r.stderr)
        self.pids.append(int(words[words.index("pid") + 1]))
        return dict(zip(words[::2], words[1::2])), Path(self.out).read_text()

    @staticmethod
    def running(pid):
        try:
            with open(f"/proc/{pid}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
        except OSError:
            return False

    def test_launcher_thread_ending_keeps_the_server(self):
        got, out = self.launcher("thread")
        self.assertEqual(got.get("armed"), "True", out)
        self.assertIn("sig ", out, "the kernel sent the signal for the launcher thread's end (the pitfall is real)")
        self.assertEqual(got.get("alive"), "True", out)
        self.assertNotIn("unblocked", out)

    def test_launcher_gone_stops_the_server_inside_a_blocked_open(self):
        import time
        got, _ = self.launcher("exit")
        self.assertEqual(got.get("armed"), "True")
        pid = self.pids[-1]
        end = time.monotonic() + 5
        while self.running(pid) and time.monotonic() < end:
            time.sleep(0.05)
        out = Path(self.out).read_text()
        self.assertFalse(self.running(pid), out)
        self.assertIn("sig ", out)
        self.assertNotIn("unblocked", out)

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


class SteamEchoTest(unittest.TestCase):
    """The background thread keeps its loop and its sleep in Python: inside the native module it held the exit up."""

    def test_one_native_call_per_poll(self):
        polls, said, slept = [], [], []

        class Echo:
            def __init__(self, app, times):
                pass

            def poll(self, now, lines):
                polls.append((now, lines))
                return [f"text {len(polls)}"], False

        class Now:                              # (the thread's work done at once, on this thread)
            def __init__(self, target, **kw):
                self.start = target

        kernel = mock.Mock(SteamEcho=Echo)
        log = mock.Mock(read=mock.Mock(return_value=["line"]))
        with mock.patch.object(launcher, "_steam_watch_kernel", return_value=kernel), \
                mock.patch.object(launcher.threading, "Thread", Now):
            launcher.steam_echo(log, lambda: False, until_s=5, clock=lambda: 10.0 + sum(slept), sleep=slept.append,
                                report=said.append)
        self.assertEqual(polls, [(0.0, ["line"]), (2.0, ["line"]), (4.0, ["line"])])
        self.assertEqual(said, ["text 1", "text 2", "text 3"])
        kernel.SteamWatch.assert_not_called()

    def test_the_echo_ends_when_steam_adds_the_game_process(self):
        """The real kernel: what came before that line is said, nothing after it is read."""
        class Now:
            def __init__(self, target, **kw):
                self.start = target

        clock, said = Clock(), []
        log = FakeSteamLog(clock, [
            (1, steam_line('LaunchApp changed task to UpdatingApp with ""')),
            (3, steam_line('LaunchApp changed task to SynchronizingCloud with ""')),
            (3, '[2026-11-12 16:34:26] Game process added : AppID 284160 "C:\\BeamNG.drive.exe", ProcID 1'),
            (5, steam_line("LaunchApp failed"))])
        with mock.patch.object(launcher.threading, "Thread", Now):
            launcher.steam_echo(log, lambda: False, until_s=60, clock=lambda: clock.now, sleep=clock.sleep,
                                report=said.append)
        self.assertEqual(clock.now, 4.0)
        self.assertEqual(len(said), 2)
        self.assertIn("updating", said[0])
        self.assertIn("synchronizing", said[1])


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

    def run_launcher(self, running=False, server_ok=True, game_first=True, watched=False, extra=(), clear=False,
                     cleared=None, rows=None, telemetry=False):
        order = []
        args = argparse.Namespace(user_dir="/u", build="native", keep_mod=True, game_dir=None, no_game=False,
                                  extra=list(extra), cache_dir=None, clear_cache=clear, no_gcpatch=True, gfx="", gpu="off",
                                  no_update_check=True, no_beammp=False)
        server = mock.Mock()
        server.poll.return_value = None
        with ExitStack() as st:
            p = lambda name, **kw: st.enter_context(mock.patch.object(launcher, name, **kw))
            p("IS_WIN", new=False)
            p("GAME_FIRST", new=game_first)
            for name in ("title", "support_notice", "memory_notice", "row", "say", "watch_game_log",
                         "clear_level_flag", "problem"):
                if name == "row" and rows is not None:
                    p(name, side_effect=lambda *a, **k: rows.append(a))
                else:
                    p(name)
            p("telemetry_on", return_value=telemetry)
            p("overture_pick", return_value=None)   # (no Pick threads: they fetch and write cdn/ in the cache folder)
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
            if cleared is not None:
                st.enter_context(mock.patch("cache.clear_all", side_effect=lambda root: cleared.append(root) or []))
            if server_ok:
                launcher.run(args)
            else:
                with self.assertRaises(SystemExit):
                    launcher.run(args)
        return order

    def test_game_first(self):
        self.assertEqual(self.run_launcher(), ["server spawned", "beammp", "game", "server waited", "follow"])

    def test_telemetry_line_says_what_the_server_gets(self):
        """tq259 round 7 own pass: the Telemetry line said on whenever BNE_TELEMETRY allowed it, also when the player's
        own "--telemetry off" (or "--offline") turned the server's reports off (the line now follows earthd's parse of
        the final argv, as the server does)."""
        for extra, telemetry, want in (([], True, "anonymous"), (["--telemetry", "off"], True, "off"),
                                       (["--tel", "off"], True, "off"), (["--offline"], True, "off"),
                                       ([], False, "off"), (["--telemetry", "on"], False, "anonymous")):
            rows = []
            with mock.patch.dict(os.environ, {}):   # (earthd's rule: no CI, BNE_TELEMETRY not off; round 8 #8)
                for k in ("CI", "BNE_TELEMETRY", "BNGE_SERVER_ENV"):
                    os.environ.pop(k, None)
                self.run_launcher(extra=extra, rows=rows, telemetry=telemetry)
            line = [r[1] for r in rows if r and r[0] == "Telemetry"]
            self.assertEqual(len(line), 1, rows)
            self.assertTrue(line[0].startswith(want), (extra, telemetry, line))
        import start
        import inspect
        self.assertIn("reports_on(", inspect.getsource(start.main), "start.py's line from the same parse")

    def test_clear_cache_clears_the_folder_earthd_parses(self):
        """tq259 round 7 own pass: --clear-cache cleared the folder a scan of the options' text found ("--cache-dir"
        literally, joined to the launcher's cwd, no home expansion), not the one earthd's parse serves: an abbreviation
        cleared the default cache, "~" and a relative folder another folder."""
        here = os.path.join(launcher.ROOT, "server")
        if here not in sys.path:
            sys.path.insert(0, here)
        for extra, want in ((["--cache-d", "abbr"], os.path.join(launcher.ROOT, "abbr")),
                            (["--cache-dir=~/tilde"], os.path.expanduser("~/tilde")),
                            (["--cache-dir", "rel"], os.path.join(launcher.ROOT, "rel")),
                            (["--cache-dir", "a", "--cache-dir=b"], os.path.join(launcher.ROOT, "b"))):
            cleared = []
            self.run_launcher(extra=extra, clear=True, cleared=cleared)
            self.assertEqual(cleared, [os.path.abspath(want)], extra)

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
                     flags=1, session=None, closed=True, cache_areas=None, held=None, areas_done=True,
                     busy=False):
        """session: what the game does until it has ended well (its process then gives code 0); then the launcher sees
        its end. flags: how many copies of the flag the game's argv has (0: a proven start's, ours left out)."""
        popens, rows, ended = [], [], []
        self.order = []         # (what is stopped and recorded at the end)
        self.modes = []         # (each server's --cache-areas)

        def wait_for_game(proc, server):
            if session is not None:
                self.assertFalse(os.path.exists(os.path.join(self.user, "temp", "shaders", "shaders.vk.db")))
                session(popens[0])
                ended.append(True)
            return closed

        def popen(argv, **kw):
            popens.append(list(argv))
            if fail and len(popens) == 1:
                raise OSError(2, "No such file")
            up = alive and len(popens) == 1
            return mock.Mock(spec=["poll", "returncode", "pid"],
                             poll=lambda: 0 if ended else None if up else 1, returncode=1, pid=7)

        game_root = os.path.dirname(os.path.dirname(self.exe))
        launch = None if mode is None else launcher.gameinstall.Launch(
            launcher.gameinstall.Install(game_root, "steam", "steam"), "native", os.path.dirname(self.user), mode,
            mode, self.exe)
        args = argparse.Namespace(user_dir=self.user, build="native", keep_mod=keep_mod, game_dir=None,
                                  no_game=no_game, cache_areas=cache_areas, extra=[], cache_dir=None,
                                  clear_cache=False, no_gcpatch=True,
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
            self.problem = launcher.problem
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
            p("game_alive", return_value=False)     # (not this machine's own processes)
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
            p("server_port_busy", return_value=busy)
            p("data_dir", return_value=self._d.name)
            p("start_server", side_effect=lambda *a, **k: self.modes.append(os.environ.get("BNGEARTH_CACHE_AREAS")) or server)
            p("wait_server_ready", return_value=True)
            p("follow_areas", side_effect=lambda s: self.order.append("areas") or areas_done)
            p("held_areas", return_value=["Harbour"] if held else [])
            p("offer_held", return_value=held)
            p("beammp_up", return_value=beammp)
            p("wait_for_game", side_effect=wait_for_game)
            p("stop_server", side_effect=lambda s: self.order.append("server"))
            p("wait_server")    # (ecore-server-pin's --no-game wait polls server.poll() under the mocked sleep: the
            #                    mock server never ends, so the real one spins; it stands in for server.wait() here)
            st.enter_context(mock.patch.object(bmplaunch, "stop", side_effect=lambda p: self.order.append("BeamMP")))
            st.enter_context(mock.patch.object(launcher.time, "sleep"))
            st.enter_context(mock.patch.object(launcher.subprocess, "Popen", popen))
            st.enter_context(mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=None))
            st.enter_context(mock.patch.dict(os.environ, {"BNGE_GAME_ARGS": "", "BNGE_GAME_WRAPPER": ""}))
            st.enter_context(mock.patch("install.clear_reload_files"))
            st.enter_context(mock.patch("install.install_mod", return_value="current"))
            st.enter_context(mock.patch("install.reload_running_game", return_value=True))
            self.sky = st.enter_context(mock.patch("skypatch.apply", return_value="patched"))
            try:
                launcher.run(args)
            except (OSError, SystemExit) as e:
                self.raised = e
        game = [a for a in popens if self.exe in a]
        steam = [a[3:] for a in popens if a[:3] == [STEAM262, "-applaunch", launcher.APP_ID]]
        self.assertEqual(len(game) + len(steam), len(popens), popens)        # (every spawn is one of the two)
        for argv in game:
            i = argv.index(self.exe)
            (self.assertEqual if flags else self.assertNotEqual)(argv[i + 1], F262, argv)
            self.assertEqual(argv.count(F262), flags, argv)
        for a in steam:
            self.assertNotIn(F262, a, "Steam gets no flag from the launcher")
        return game, steam, [v for k, v in rows if k == "Shader cache"]

    PASSED = ["the launcher passed -noLoadShaderCache: no earlier start that ended well is on record"]

    def test_first_start(self):
        game, steam, shader = self.run_launcher()
        self.assertEqual((len(game), steam, shader), (1, [], self.PASSED))
        self.assertEqual(game[0][game[0].index(self.exe) + 1:],
                         [F262, "-userpath", os.path.dirname(self.user), "-console"])

    def test_hybrid_traffic_prepared_only_when_saved_on(self):
        """PR #2335: off (the default, a missing or broken file) the conversion's module is not even imported."""
        saved = Path(self.user, "settings", "beamngEarth.json")
        saved.parent.mkdir(exist_ok=True)
        for text in (None, "{}", '{"ghostTraffic": false}', '{"ghostTraffic": "yes"}', '{"ghostTraffic": tr'):
            with self.subTest(text), mock.patch.dict(sys.modules, {"ambientstock": None}):    # (its import would raise)
                saved.unlink(missing_ok=True)
                if text is not None:
                    saved.write_text(text, encoding="utf-8")
                self.assertEqual(len(self.run_launcher()[0]), 1)
        saved.write_text('{"ghostTraffic": true}', encoding="utf-8")
        stock = mock.Mock()
        with mock.patch.dict(sys.modules, {"ambientstock": stock}):
            self.run_launcher()
            stock.prepare.assert_called_once()
            self.run_launcher(running=True)
            stock.prepare.assert_called_once()      # (never under a running game)

    def test_second_start_after_a_good_one(self):
        """tq 781: the one start without the flag, and the row says so and why (every doubt: ShaderStoreTest in
        test_launcher_linux.py)."""
        def session(argv):
            log = os.path.join(self.user, "beamng.log")
            if os.path.exists(log):
                os.replace(log, os.path.join(self.user, "beamng.1.log"))
            self.n = getattr(self, "n", 0) + 1
            when = time.strftime("%Y-%m-%d %H:%M:%S +0000", time.gmtime(time.time() - 10))
            db = Path(self.user, "mods", "db.json")
            db.parent.mkdir(exist_ok=True)
            db.write_text('{"mods":{}}')
            Path(self.user, "temp", "shaders").mkdir(parents=True, exist_ok=True)
            Path(self.user, "temp", "shaders", "shaders.vk.db").write_text(f"built {self.n}")
            Path(self.user, "beamng.log").write_text(
                f"0.1|D|logging| -- Log started - v 0.41.0.0 - x64 - build {self.n} - {when} -----\n"
                + (f"0.5|I|shaderCache| {F262}: skipping shader cache load\n" if F262 in argv else "")
                + "9.5|D|GELua.core_modmanager.initDB| Notification : took 1ms to callback\n"
                "9.5|D|shutdown| *** shutdown ***\n"
                "10.8|I|shutdown| This part of shutdown procedure took 1.3 seconds.\n")

        self.assertEqual(self.run_launcher(session=session)[2], self.PASSED)
        game, steam, shader = self.run_launcher(session=session, flags=0)
        self.assertEqual((len(game), steam), (1, []))
        self.assertEqual(shader, ["the launcher left -noLoadShaderCache out: nothing that feeds the game's shader "
                                  "store changed since the last start that ended well"])
        self.assertEqual(self.run_launcher(session=session, flags=0)[2], shader, "and again")
        # a player's own copy stays (another command line, so ours is passed once more)
        shader = self.run_launcher(session=session, options="%command% -noLoadShaderCache", flags=2)[2]
        self.assertEqual(shader, ["the launcher passed -noLoadShaderCache: the game, a mod or a start option changed "
                                  "since the last start that ended well"])

    def test_a_command_in_front_of_the_game(self):
        """Steam's launch options start the game through another command: the flag, and the row says why."""
        game, steam, shader = self.run_launcher(options="gamemoderun %command% -console")
        self.assertEqual((len(game), steam, game[0][:2]), (1, [], ["gamemoderun", self.exe]))
        self.assertEqual(shader, ["the launcher passed -noLoadShaderCache: the game is started through another command "
                                  "(gamemoderun), and what that starts, and when, cannot be checked"])

    def test_a_start_that_fails_leaves_steams_store_alone(self):
        """The game ends with code 1 while its start is watched, Steam starts it instead: the same store."""
        folder = Path(self.user, "temp", "shaders")
        folder.mkdir(parents=True)
        (folder / "shaders.vk.db").write_text("Steam's")
        before = os.stat(folder / "shaders.vk.db")
        game, steam, shader = self.run_launcher(alive=False)
        self.assertEqual((len(game), len(steam), shader), (1, 1, []))
        after = os.stat(folder / "shaders.vk.db")
        self.assertEqual((after.st_ino, after.st_ctime_ns), (before.st_ino, before.st_ctime_ns))
        self.assertEqual(os.listdir(folder), ["shaders.vk.db"])

    def test_the_sky_is_patched_while_a_game_runs_too(self):
        """As it always was: the old sky that game writes back is not trusted at the next start of ours (ShaderStoreTest
        in test_launcher_linux.py, test_the_sky_patched_while_a_game_is_open)."""
        self.run_launcher()
        alone = self.sky.call_args
        self.run_launcher(running=True)
        self.assertEqual(self.sky.call_args, alone)

    def test_all_of_ours_is_stopped_before_the_start_is_recorded(self):
        """The second walk and the store's flush can take seconds after the game has closed."""
        with mock.patch.object(launcher.ShaderStore, "ended", side_effect=lambda p: self.order.append("recorded")):
            self.run_launcher(beammp=mock.Mock(), session=lambda argv: None)
            self.assertEqual(self.order, ["BeamMP", "server", "recorded"])
            self.run_launcher(session=lambda argv: None, closed=False)
            self.assertEqual(self.order, ["server"], "the server ended first: how the game ended is not known")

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

    def test_cache_areas(self):
        for mode in ("full", "half"):
            self.assertEqual(self.run_launcher(cache_areas=mode), ([], [], []), "no game, no BeamMP")
            self.assertEqual((self.modes, self.order), ([mode], ["areas", "server"]))
        self.run_launcher()
        self.assertEqual((self.modes, self.order[0]), ([None], "server"), "the next start: a server as ever")

    def test_cache_areas_not_done(self):
        self.run_launcher(cache_areas="full", areas_done=False)
        self.assertEqual((getattr(self.raised, "code", None), self.order), (1, ["areas", "server"]))
        self.run_launcher(cache_areas="full")
        self.assertIsNone(self.raised)

    def test_started_while_the_areas_are_made(self):
        for running, want in ((True, "saved areas"), (False, "another BeamNG.Earth world server")):
            with mock.patch("areasonly.running", return_value=running):
                self.run_launcher(busy=True)
            self.assertEqual((self.raised.code, self.modes), (1, []))
            self.assertIn(want, self.problem.call_args[0][0])

    def test_held_areas_after_the_game(self):
        self.run_launcher(held="half")
        self.assertEqual(self.modes, [None, "held:half"])
        self.assertEqual(self.order[0], "server", "the game's server is stopped first")
        self.assertEqual(self.order[-2:], ["areas", "server"])
        self.assertNotIn("BNGEARTH_CACHE_AREAS", os.environ)
        with mock.patch.object(launcher, "own_window", return_value=True), mock.patch.object(launcher, "pause") as p:
            self.run_launcher(held="full")
            self.run_launcher(cache_areas="full")
        self.assertEqual(p.call_count, 2, "a window of our own stays until its lines are read")
        self.run_launcher(held="full", closed=False)
        self.assertEqual(self.modes, [None], "the server ended, not the game: nothing is made")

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


class NativeModuleMissingTest(unittest.TestCase):
    """The launcher's texts and folders come from the native module: without it the start ends with a plain message."""

    def test_message_without_the_module(self):
        import fast
        with tempfile.TemporaryDirectory() as d, mock.patch.object(fast, "_ef", None), \
                mock.patch.object(launcher, "data_dir", return_value=d), \
                mock.patch.object(launcher, "windows_console"), mock.patch.object(launcher, "pause"), \
                mock.patch.object(launcher.shutil, "which", return_value=None), \
                mock.patch.object(launcher, "configure_locale") as locale, \
                mock.patch.object(launcher, "tee_log"), mock.patch.object(launcher, "run") as run, \
                mock.patch.object(launcher, "_out") as out, mock.patch.object(sys, "argv", ["launcher.py"]):
            with self.assertRaises(SystemExit) as stop:
                launcher.main()
            with open(os.path.join(d, "logs", "launcher.log"), encoding="utf-8") as f:
                log = f.read()
        self.assertEqual(stop.exception.code, 1)
        locale.assert_not_called()
        run.assert_not_called()
        for text in (out.call_args[0][0], log):
            self.assertIn("install BeamNG.Earth again", text)
            self.assertIn("could not be loaded", text)

    def test_no_problem_with_it(self):
        self.assertIsNone(launcher.native_problem())

    def test_a_failed_update_is_said_without_the_module(self):
        import fast
        import selfupdate
        with mock.patch.object(fast, "_ef", None), mock.patch.object(launcher, "FROZEN", True), \
                mock.patch.object(launcher, "smart_app_control_on", return_value=False), \
                mock.patch.object(selfupdate, "staged", return_value="/new/BeamNG.Earth"), \
                mock.patch.object(selfupdate, "packaged_path", return_value=None), \
                mock.patch.object(selfupdate, "drop_staged") as drop, \
                mock.patch.object(launcher.subprocess, "Popen", side_effect=OSError("blocked")), \
                mock.patch.object(launcher, "_out") as out:
            self.assertFalse(launcher.hand_over())
        self.assertIn("closed right after starting (blocked)", out.call_args[0][0])
        drop.assert_called_once()

    def test_a_newer_copy_beside_it_starts_without_the_module(self):
        """A packaged copy whose module is damaged still hands over: the newer copy beside it is the way out."""
        import fast
        import selfupdate
        env = {"HOME": "/h", "APPIMAGE": "/old.AppImage", "LD_LIBRARY_PATH": "/app/lib", "LD_LIBRARY_PATH_ORIG": "/sys"}
        proc = mock.Mock()
        proc.wait.side_effect = launcher.subprocess.TimeoutExpired("x", 5)
        with mock.patch.object(fast, "_ef", None), mock.patch.object(launcher, "FROZEN", True), \
                mock.patch.object(os, "environ", env), \
                mock.patch.object(selfupdate, "staged", return_value="/new/BeamNG.Earth"), \
                mock.patch.object(selfupdate, "packaged_path", return_value=None), \
                mock.patch.object(launcher.subprocess, "Popen", return_value=proc) as popen:
            self.assertTrue(launcher.hand_over())
        self.assertEqual(popen.call_args[1]["env"], {"HOME": "/h", "LD_LIBRARY_PATH": "/sys"})

    def test_the_window_that_says_so_opens_without_the_module(self):
        import fast
        with tempfile.TemporaryDirectory() as d, mock.patch.object(fast, "_ef", None), \
                mock.patch.object(launcher, "IS_WIN", False), mock.patch.object(launcher, "FROZEN", True), \
                mock.patch.object(launcher, "data_dir", return_value=d), mock.patch.object(launcher, "_out"), \
                mock.patch.object(sys, "stdout", None), \
                mock.patch.object(launcher.shutil, "which", lambda name: name if name == "zenity" else None), \
                mock.patch.object(launcher.subprocess, "run") as run:
            with self.assertRaises(SystemExit):
                launcher.stop_without_native("why")
        self.assertEqual(run.call_args[0][0][0], "zenity")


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
        ("launcher.py", "start_server", "subprocess.Popen"): (1, "the world server"),
        ("launcher.py", "taskkill_tree", "subprocess.Popen"): (1, "taskkill /T /F, bounded (ecore-server-pin round 16; was stop_server's subprocess.run)"),
        ("launcher.py", "windows_game_main_pids", "subprocess.run"): (1, "earth-game-query.exe / PowerShell process list"),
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
        ("launcher.py", "stop_without_native", "subprocess.run"): (1, "kdialog / zenity: the native module is missing"),
        ("launcher.py", "hand_over", "subprocess.Popen"): (1, "the updated launcher"),
        ("launcher.py", "start_replaced", "subprocess.Popen"): (1, "the replaced launcher"),
        ("launcher.py", "_fork_parent_pid", "from multiprocessing import"): (1, "multiprocessing.spawn.is_forking: reads argv, starts nothing (ram-report-v2's spawned_child, met at the friday merge)"),
        ("bmplaunch.py", "start", "subprocess.Popen"): (1, "BeamMP's launcher (--no-launch: it never starts the game)"),
        ("bmplaunch.py", "taskkill_tree", "subprocess.Popen"): (1, "taskkill /T /F, bounded (ecore-server-pin round 16; was stop's subprocess.run)"),
        ("start.py", "server_flags", "subprocess.run"): (1, "python -c (server flags)"),
        ("start.py", "run_logged", "subprocess.call"): (2, "the world server (source run)"),
        ("start.py", "run_logged", "subprocess.Popen"): (1, "the world server (source run)"),
        ("install.py", "setup_venv", "subprocess.run"): (3, "python -m venv / pip"),
        # (own pass F: spawns reached through an alias, and the other modules)
        ("launcher.py", "update_popup", "subprocess.run"): (1, "zenity / kdialog / message box (alias)"),
        ("bmplaunch.py", "build_linux", "subprocess.run"): (1, "podman / docker building BeamMP's launcher (alias)"),
        ("bmplaunch.py", "system_too_old", "subprocess.run"): (1, "BeamMP's launcher --help (alias; never the game)"),
        ("apppaths.py", "pick", "subprocess.run"): (1, "a folder picker (zenity / kdialog / earth-picker.exe / PowerShell; alias)"),
        ("apppaths.py", "confirm", "subprocess.run"): (1, "a yes / no question (zenity / kdialog / earth-consent.exe / PowerShell; alias)"),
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


class ServerStoppedMessageTest(unittest.TestCase):
    """The stop line names a crash kind from a fixed table; the log's own text (player names, paths, places,
    addresses, ids) is never shown."""
    TAIL = " See its log for details; restart BeamNG.Earth to reconnect."
    MAX = 260

    def say_for(self, code, log_text, path=None):
        with tempfile.TemporaryDirectory() as d:
            if path is None:
                path = os.path.join(d, "server.log")
                with open(path, "wb") as f:
                    f.write(log_text)
            elif path != "":
                path = os.path.join(d, path)
            server = mock.Mock(returncode=code, log_path=path or None)
            server.poll.return_value = code
            with mock.patch.object(launcher, "say") as say, mock.patch.object(launcher, "game_alive", return_value=True):
                self.assertFalse(launcher.wait_for_game(None, server))
        text = say.call_args[0][0]
        self.assertLessEqual(len(text), self.MAX, text)
        return text

    def sign(self, log_text, code=1):
        text = self.say_for(code, log_text)
        self.assertTrue(text.endswith(self.TAIL), text)
        return text[:-len(self.TAIL)].split(". ", 1)[1]

    def test_windows_access_violation(self):
        log = (b"2026-12-05 18:00:00,000 INFO server: ok\nWindows fatal exception: access violation\n\n"
               b"Thread 0x00001a2c (most recent call first):\n  File \"C:\\Users\\Bob\\server\\x.py\", line 3 in run\n")
        self.assertEqual(self.say_for(3221225477, log),
                         "The world server stopped (exit code 3221225477: access violation (Windows)). Its log's last "
                         "crash sign: access violation (Windows)." + self.TAIL)

    def test_kinds_from_the_table(self):
        cases = [
            (b"Windows fatal exception: stack overflow\n", "stack overflow (Windows)"),
            (b"Windows fatal exception: code 0xc0000409\n", "fast fail (Windows)"),
            (b"Windows fatal exception: code 0xDEADBEEF\n", "unrecognised Windows exception"),
            (b"Windows fatal exception: Bob was here\n", "unrecognised Windows exception"),
            (b"Fatal Python error: Segmentation fault\n\nCurrent thread 0x7f (most recent call first):\n",
             "Python fatal error: Segmentation fault"),
            (b"Fatal Python error: Alice's save at /home/alice\n", "Python fatal error"),
            (b"thread 'tile-worker-alice' panicked at src/lib.rs:10:5:\nindex out of bounds\n", "Rust panic"),
            (b"memory allocation of 1048576 bytes failed\n", "out of memory (Rust allocation failed)"),
            (b"fatal runtime error: stack overflow\n", "Rust fatal runtime error"),
            (b"Traceback (most recent call last):\n  File \"/home/alice/s.py\", line 1, in <module>\n    f()\n"
             b"ValueError: player Alice at 40.7128,-74.0060\n", "Python traceback (ValueError)"),
            (b"Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n"
             b"sqlite3.OperationalError: database /home/alice/cache.db is locked\n",
             "Python traceback (sqlite3.OperationalError)"),
            (b"Traceback (most recent call last):\n  File \"x.py\", line 1\nMemoryError\n", "out of memory (Python MemoryError)"),
            (b"Traceback (most recent call last):\n  File \"x.py\", line 1\nAliceSmithError: hi\n",
             "Python traceback (exception not named)"),
            (b"Traceback (most recent call last):\n  File \"x.py\", line 1\n", "Python traceback (exception not named)"),
            (b"Traceback (most recent call last):\n  File \"x.py\", line 1\n" + b"A" * 70 + b"Error: x\n",
             "Python traceback (exception not named)"),
            (b"Traceback (most recent call last):\n  File \"x.py\", line 1\nstruct.error: unpack requires 4 bytes\n",
             "Python traceback (struct.error)"),
            (b"Traceback (most recent call last):\n  File \"x.py\", line 1\nException: Alice\n",
             "Python traceback (Exception)"),
        ]
        for log, label in cases:
            with self.subTest(label=label, log=log[:40]):
                self.assertEqual(self.sign(b"INFO start\n" + log), f"Its log's last crash sign: {label}.")

    def test_unknown_windows_codes_never_shown(self):
        """Only fixed labels: a code from the log not in the table is never echoed (the exit code is the OS's own)."""
        for code_text in (b"0xDEADBEEF", b"0xdeadbeef", b"0x12345678", b"0xC0000005 Bob"):
            with self.subTest(code=code_text):
                text = self.say_for(1, b"INFO start\nWindows fatal exception: code " + code_text + b"\n")
                for s in ("DEADBEEF", "deadbeef", "12345678", "0x", "Bob"):
                    self.assertNotIn(s, text)
                self.assertIn("Its log's last crash sign: unrecognised Windows exception.", text)
        text = self.say_for(3735928559, b"Windows fatal exception: code 0xDEADBEEF\n")
        self.assertTrue(text.startswith("The world server stopped (exit code 3735928559). "), text)
        self.assertNotIn("DEADBEEF", text.upper())

    def test_clipped_first_line_of_the_tail_is_skipped(self):
        """The 64 KB tail starting inside a line: that line's end is not a crash header (here it would read as one)."""
        head = b"x" * 100 + b" Windows fatal exception: access violation"
        log = head + b"\n" + b"y" * (launcher._LOG_TAIL - len(b"Windows fatal exception: access violation") - 1)
        self.assertEqual(self.sign(log), "No crash sign recognised in its log.")
        body = (b"Windows fatal exception: access violation\n" + b"w" * launcher._LOG_TAIL)[:launcher._LOG_TAIL - 1]
        log = b"z" * 1000 + b"\n" + body + b"\n"            # (the tail starts right at a line's start: it counts)
        self.assertEqual(self.sign(log), "Its log's last crash sign: access violation (Windows).")

    def test_the_last_sign_counts(self):
        log = (b"thread 'main' panicked at src/a.rs:1:1:\nboom\nTraceback (most recent call last):\n  File \"x\"\n"
               b"KeyError: 'Alice'\nDuring handling of the above exception, another exception occurred:\n\n"
               b"Traceback (most recent call last):\n  File \"y\"\nOSError: [Errno 28] /home/alice\n")
        self.assertEqual(self.sign(log), "Its log's last crash sign: Python traceback (OSError).")

    def test_private_text_never_shown(self):
        secrets = ["Alice", "alice", "Bob", "Carol", "3f2b8c1e-9d4a-4b7e-8f00-123456789abc", "192.168.1.23", "10.0.0.7",
                   "secret.example", "tok3n", "/home/", "C:\\Users", "Users", "40.7128", "74.0060", "51.5", "-0.12",
                   "fe80::1", "Elm Street"]
        lines = [
            "Windows fatal exception: access violation at C:\\Users\\Bob\\x 192.168.1.23",
            "Fatal Python error: Alice 3f2b8c1e-9d4a-4b7e-8f00-123456789abc 40.7128,-74.0060",
            "thread 'Carol-https://secret.example/?k=tok3n' panicked at /home/alice/src/x.rs:1:1:",
            "memory allocation of 99 bytes failed for Bob at 10.0.0.7",
            "fatal runtime error: Carol at 51.5,-0.12 fe80::1",
            "fatal error: player Alice on Elm Street",
            "Traceback (most recent call last):",
            '  File "/home/alice/server/x.py", line 3, in run',
            "RuntimeError: player Alice uuid=3f2b8c1e-9d4a-4b7e-8f00-123456789abc ip 192.168.1.23 https://secret.example",
            "2026-12-05 18:00:00,000 INFO server.addons: add-ons: install Alice in the game: failed (Fatal Python error: "
            "Carol 40.7128 Windows fatal exception: access violation C:\\Users\\Bob)",
        ]
        log = "\n".join(lines).encode()
        for code in (1, 3221225477, -11):
            text = self.say_for(code, log)
            for s in secrets:
                self.assertNotIn(s, text, (code, s))
        self.assertEqual(self.sign(log), "Its log's last crash sign: Python traceback (RuntimeError).")

    def test_log_records_are_not_crash_signs(self):
        log = (b"2026-12-05 18:00:00,000 INFO server.addons: add-ons: install x in the game: failed (Traceback (most recent "
               b"call last): Fatal Python error: Aborted)\n"
               b"2026-12-05 18:00:01,000 ERROR server: Windows fatal exception: access violation\n"
               b"2026-12-05 18:00:02,000 WARNING tiles: thread 'x' panicked at y\n"
               b"  Traceback (most recent call last):\n    ValueError: indented, not a traceback's own line\n")
        self.assertEqual(self.sign(log), "No crash sign recognised in its log.")
        self.assertEqual(self.say_for(1, b"INFO fine\n"),
                         "The world server stopped (exit code 1). No crash sign recognised in its log." + self.TAIL)

    def test_signal_exit(self):
        text = self.say_for(-9, b"INFO fine\n")
        self.assertTrue(text.startswith("The world server stopped (exit code -9: killed by signal 9"), text)

    def test_malformed_bytes(self):
        log = (b"\xff\xfe\x00\x80garbage\n\xc3(Windows fatal exception: access violation\n\x00\x00\n"
               b"Windows fatal exception: access violation\n\xed\xa0\x80\xf8\x88\x80\x80\x80\n\x1b[31m\r\n")
        self.assertEqual(self.sign(log), "Its log's last crash sign: access violation (Windows).")
        self.assertEqual(self.sign(bytes(range(256)) * 300), "No crash sign recognised in its log.")

    def test_missing_or_unreadable_log(self):
        want = "The world server stopped (exit code 2). Its log could not be read." + self.TAIL
        self.assertEqual(self.say_for(2, b"", path="no-such.log"), want)
        self.assertEqual(self.say_for(2, b"", path=""), want)                  # (no log path at all)
        self.assertEqual(self.say_for(2, b"", path="."), want)                 # (a directory)
        self.assertEqual(launcher.server_stopped_text(mock.Mock(log_path=None), None),
                         "The world server stopped. Its log could not be read." + self.TAIL)

    def test_tail_read_only_and_bounded(self):
        big = b"Windows fatal exception: access violation\n" + b"x" * 200000 + b"\n"
        self.assertEqual(self.sign(big), "No crash sign recognised in its log.")  # (beyond the 64 KB tail)
        one_line = b"x" * 100000 + b"\nTraceback (most recent call last):\n" + b"Z" * 60000     # (no newline at the end)
        self.assertEqual(self.sign(one_line), "Its log's last crash sign: Python traceback (exception not named).")
        self.say_for(10 ** 30, b"Fatal Python error: " + b"y" * 100000)       # (say_for asserts the length bound)
